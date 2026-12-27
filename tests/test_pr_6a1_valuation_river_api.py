# -*- coding: utf-8 -*-
"""PR 6A-1：PE 封頂、PS 千元還原、品質警訊、GET /api/v2/valuation 唯讀。"""
from __future__ import annotations

import hashlib
import inspect
import io
import json
import sqlite3
from pathlib import Path

import pytest

import terminal_v2_api as tv2
from valuation_river import (
    PS_MIN,
    ValuationRiverView,
    _apply_mode,
    build_valuation,
    implied_shares,
    keep_pe,
    keep_ps,
    non_op_inflation_flag,
    rev_drop_flag,
    valuation_notes,
)

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
PROD_FILES = (ROOT / "valuation_river.py", ROOT / "terminal_v2_api.py")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tmp_db(tmp_path, script: str) -> str:
    path = str(tmp_path / "v6a1.db")
    conn = sqlite3.connect(path)
    conn.executescript(script)
    conn.commit()
    conn.close()
    return path


_BASE_SCHEMA = """
CREATE TABLE stock_universe (
    stock_id TEXT, stock_name TEXT, market_type TEXT, asset_type TEXT, industry TEXT
);
CREATE TABLE stocks (stock_id TEXT, capital_twd REAL, shares REAL);
CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, close REAL, volume REAL);
CREATE TABLE quarterly_income (
    stock_id TEXT, year INT, season INT, eps REAL, net_income REAL,
    operating_income REAL, revenue REAL
);
CREATE TABLE monthly_revenue (stock_id TEXT, yyyymm TEXT, revenue REAL, mom_pct REAL);
CREATE TABLE daily_valuation (
    stock_id TEXT, date TEXT, pe REAL, pb REAL, dividend_yield REAL, source TEXT
);
CREATE TABLE undervalue_picks (as_of TEXT, stock_id TEXT, mark TEXT);
"""


class _FakeHandler:
    def __init__(self, path, accept=""):
        self.path = path
        self.headers = {"Accept-Encoding": accept}
        self.code = None
        self.sent = {}
        self.wfile = io.BytesIO()

    def send_response(self, code):
        self.code = code

    def send_header(self, key, value):
        self.sent[key] = value

    def end_headers(self):
        pass


def test_keep_ps_floor_is_opt_in_and_pe_cap_holds():
    assert keep_pe(150) and not keep_pe(150.01) and not keep_pe(0)
    assert keep_ps(30) and not keep_ps(30.01) and not keep_ps(0)
    assert keep_ps(0.025) is True
    assert keep_ps(0.025, floor=PS_MIN) is False
    assert keep_ps(0.05, floor=PS_MIN) is True


def test_implied_shares_scales_thousand_unit_only_at_magnitude():
    assert implied_shares(2200.0, 2.0) == 1100.0
    assert implied_shares(50_000.0, 2.0) == pytest.approx(25_000_000.0)


def test_apply_mode_caps_pe_above_150_to_none():
    view = ValuationRiverView(stock_id="9999", price=20.0, ttm_eps=0.10, pe_sample=(10.0,))
    out = _apply_mode(view, "ttm")
    assert out.pe is None
    assert out.pe_hidden is True
    assert out.pe_anomaly == "pe_out_of_range"
    assert out.to_dict()["shown_pe"] is None


def test_etf_and_loss_api_empty_200(tmp_path, monkeypatch):
    path = _tmp_db(
        tmp_path,
        _BASE_SCHEMA
        + """
        INSERT INTO stock_universe VALUES ('0050', '元大台灣50', '上市', 'ETF_PASSIVE', 'ETF');
        INSERT INTO stock_universe VALUES ('00631L', '元大台灣50正2', '上市', 'ETF_LEVERAGED', 'ETF');
        INSERT INTO stock_universe VALUES ('3001', '虧損樣', '上市', '股票', '電子業');
        INSERT INTO quarterly_income VALUES ('3001', 2024, 1, -1, -100, -80, 50);
        INSERT INTO daily_quotes VALUES ('20261224', '3001', 20, 1000);
        INSERT INTO monthly_revenue VALUES ('3001', '202611', 100, 0);
        """,
    )
    etf = build_valuation(path, "0050", persist=False)
    lev = build_valuation(path, "00631L", persist=False)
    assert etf.is_etf and etf.pe is None and etf.ps is None
    assert lev.is_etf and lev.pe is None
    monkeypatch.setattr(tv2, "_db_path", lambda: path)
    for sid in ("0050", "00631L", "3001"):
        code, payload = tv2.valuation_view(sid, "20261224", db_path=path)
        assert code == 200
        assert payload["pe"] is None and payload["ps"] is None
        assert payload["shown_pe"] is None and payload["shown_ps"] is None
    assert tv2.valuation_view("0050", "20261224", db_path=path)[1]["is_etf"] is True
    assert tv2.valuation_view("3001", "20261224", db_path=path)[1]["loss_making"] is True


def test_non_op_and_rev_drop_flags_from_ytd_and_month():
    income = [
        {"year": 2026, "season": 1, "operating_income": 10.0, "net_income": 100.0, "revenue": 400.0},
        {"year": 2026, "season": 2, "operating_income": 15.0, "net_income": 200.0, "revenue": 800.0},
        {"year": 2026, "season": 3, "operating_income": 18.0, "net_income": 300.0, "revenue": 1200.0},
        {"year": 2026, "season": 4, "operating_income": 20.0, "net_income": 400.0, "revenue": 1600.0},
    ]
    assert non_op_inflation_flag(income, "20261224") is True
    rescued = [
        {"year": 2026, "season": 1, "operating_income": -10.0, "net_income": 50.0, "revenue": 100.0},
        {"year": 2026, "season": 2, "operating_income": -8.0, "net_income": 80.0, "revenue": 200.0},
    ]
    assert non_op_inflation_flag(rescued, "20261224") is True
    healthy = [
        {"year": 2026, "season": 1, "operating_income": 80.0, "net_income": 100.0, "revenue": 400.0},
        {"year": 2026, "season": 2, "operating_income": 160.0, "net_income": 200.0, "revenue": 800.0},
    ]
    assert non_op_inflation_flag(healthy, "20261224") is False
    months = [
        {"yyyymm": "202611", "revenue": 100.0, "mom_pct": -4.0},
    ]
    assert rev_drop_flag(months, income, "20261224") is True
    mom = [{"yyyymm": "202611", "revenue": 500.0, "mom_pct": -31.0}]
    assert rev_drop_flag(mom, income, "20261224") is True
    ok_m = [{"yyyymm": "202611", "revenue": 500.0, "mom_pct": -4.0}]
    assert rev_drop_flag(ok_m, income, "20261224") is False


def test_http_valuation_readonly_and_persist_false(tmp_path, monkeypatch):
    path = _tmp_db(
        tmp_path,
        _BASE_SCHEMA
        + """
        INSERT INTO stock_universe VALUES ('2330', '台積電', '上市', '股票', '半導體業');
        INSERT INTO quarterly_income VALUES ('2330', 2024, 1, 2, 2000, 1800, 3000);
        INSERT INTO daily_quotes VALUES ('20261224', '2330', 30, 1000);
        INSERT INTO monthly_revenue VALUES ('2330', '202611', 100, 1);
        INSERT INTO daily_valuation VALUES ('2330', '20261224', 21.0, 7.0, 1.0, 'twse');
        INSERT INTO undervalue_picks VALUES ('20261224', '2330', '低估');
        """,
    )
    before = _sha256(Path(path))
    assert len(before) == 64
    monkeypatch.setattr(tv2, "_db_path", lambda: path)
    h = _FakeHandler("/api/v2/valuation?symbol=2330&as_of=20261224")
    tv2.handle_request(h, "/api/v2/valuation")
    after = _sha256(Path(path))
    assert len(before) == 64 and after == before
    assert h.code == 200
    body = json.loads(h.wfile.getvalue().decode("utf-8"))
    assert body["ok"] is True and body["official_valuation"]["pe"] == 21.0
    assert body["in_undervalue_picks"] is True
    src = inspect.getsource(tv2.valuation_view)
    assert "persist=False" in src
    assert "persist=True" not in src
    river_src = inspect.getsource(build_valuation)
    assert "persist: bool = False" in river_src


def test_anti_patch_negative_assertions():
    blob = "\n".join(p.read_text(encoding="utf-8") for p in PROD_FILES)
    assert 'mode="floor"' not in blob
    assert "invalidation_separated_by_tick" not in blob
    view_src = inspect.getsource(tv2.valuation_view)
    apply_src = inspect.getsource(_apply_mode)
    notes_src = inspect.getsource(valuation_notes)
    for src in (view_src, apply_src, notes_src):
        assert "if symbol ==" not in src
        assert "if sid ==" not in src


@pytest.mark.production_db
def test_prod_2330_ps_not_tiny_and_db_sha_unchanged():
    if not PROD_DB.exists():
        pytest.skip("no production db")
    before = _sha256(PROD_DB)
    assert len(before) == 64
    code, payload = tv2.valuation_view("2330", "20261224", db_path=str(PROD_DB))
    after = _sha256(PROD_DB)
    assert len(before) == 64 and after == before
    assert code == 200
    ps = payload.get("shown_ps")
    pe = payload.get("shown_pe")
    official = (payload.get("official_valuation") or {}).get("pe")
    assert ps is not None and ps >= PS_MIN
    assert 0.05 <= float(ps) <= 30.0
    assert pe is not None and 5 < float(pe) < 40
    if official is not None:
        assert abs(float(pe) - float(official)) / max(float(official), 1e-9) < 0.15
    assert payload.get("is_etf") is False
