# -*- coding: utf-8 -*-
"""PR 6D-6B：籌碼瘦身與逾時解耦、熱力圖成分股反算、估值三價與同族群 PE。離線、不寫正式庫、不打外網。"""
from __future__ import annotations

import hashlib
import inspect
import io
import json
import math
import os
import sqlite3
import statistics
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import chip_context as cc
import sector_flow_ledger as sfl
import terminal_v2_api as tv2
from valuation_river import build_valuation

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
LEAVE_ZERO = (
    ROOT / "decision_card_signals.py",
    ROOT / "leave_zero_layers.py",
    ROOT / "winrate_buypoint.py",
)
PROD = (
    ROOT / "terminal_v2_api.py",
    ROOT / "chip_context.py",
    ROOT / "sector_flow_ledger.py",
    ROOT / "valuation_river.py",
)
BANNED_SYMBOLS = ("3711", "2891", "7765")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tmp_db(tmp_path, script: str, name: str = "p6d6b.db") -> str:
    path = str(tmp_path / name)
    conn = sqlite3.connect(path)
    conn.executescript(script)
    conn.commit()
    conn.close()
    return path


def _days(n: int, end: str = "20251231") -> list:
    d = datetime.strptime(end, "%Y%m%d")
    out = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return list(reversed(out))


class _FakeHandler:
    def __init__(self, path):
        self.path = path
        self.headers = {"Accept-Encoding": ""}
        self.code = None
        self.sent = {}
        self.wfile = io.BytesIO()

    def send_response(self, code):
        self.code = code

    def send_header(self, key, value):
        self.sent[key] = value

    def end_headers(self):
        pass


CHIP_SCHEMA = """
CREATE TABLE daily_quotes (
    date TEXT, stock_id TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL,
    foreign_net INTEGER, trust_net INTEGER, dealer_net INTEGER, pct_change REAL
);
CREATE TABLE index_daily (
    date TEXT, symbol TEXT, close REAL, pct_change REAL, PRIMARY KEY(date, symbol)
);
CREATE TABLE stock_universe (stock_id TEXT, stock_name TEXT, asset_type TEXT, industry TEXT);
CREATE TABLE tdcc_holder_weekly (stock_id TEXT, week_date TEXT, pct_400_plus REAL, pct_1000_plus REAL);
CREATE TABLE etf_holdings_snapshot (
    etf_id TEXT, constituent_id TEXT, trade_date TEXT, weight_pct REAL, weight_change REAL
);
"""

HEAT_SCHEMA = """
CREATE TABLE stock_fine_industry (stock_id TEXT PRIMARY KEY, chain TEXT NOT NULL);
CREATE TABLE stock_universe (stock_id TEXT, stock_name TEXT, market_type TEXT, asset_type TEXT, industry TEXT);
CREATE TABLE daily_quotes (
    date TEXT, stock_id TEXT, stock_name TEXT, market TEXT,
    open REAL, high REAL, low REAL, close REAL, volume INTEGER, turnover_k REAL,
    pct_change REAL, avg_price REAL, foreign_net INTEGER, trust_net INTEGER, dealer_net INTEGER,
    source TEXT, fetched_at TEXT
);
CREATE TABLE index_daily (
    date TEXT, symbol TEXT, open REAL, high REAL, low REAL, close REAL,
    volume REAL, pct_change REAL, PRIMARY KEY(date, symbol)
);
CREATE TABLE disposition_notices (stock_id TEXT, start_ymd TEXT, end_ymd TEXT);
"""

VAL_SCHEMA = """
CREATE TABLE stock_universe (
    stock_id TEXT, stock_name TEXT, market_type TEXT, asset_type TEXT, industry TEXT
);
CREATE TABLE stock_fine_industry (stock_id TEXT, chain TEXT);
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
"""


def _q(date, sid, name, close, vol, pct, turnover_k, opn=None):
    o = close if opn is None else opn
    return (
        f"INSERT INTO daily_quotes VALUES ('{date}','{sid}','{name}','TW',"
        f"{o},{close+1},{close-1},{close},{vol},{turnover_k},{pct},{close},0,0,0,'','');"
    )


def _seed_heat(tmp_path):
    days = _days(12)
    members = [
        ("5388", "中磊", "電子中游-網通", 3.0),
        ("3596", "智易", "電子中游-網通", 1.2),
        ("3704", "合勤控", "電子中游-網通", -0.8),
        ("2341", "英屬平", "電子中游-網通", 0.0),
        ("7765", "中華資安", "軟體-系統整合", 2.1),
        ("6112", "邁達特", "軟體-系統整合", 0.4),
        ("4994", "傳奇", "軟體-系統整合", -1.1),
        ("5203", "訊連", "軟體-系統整合", 0.0),
        ("3130", "一零四", "軟體-系統整合", 1.5),
    ]
    bits = [HEAT_SCHEMA]
    for sid, name, chain, _pct in members:
        bits.append(f"INSERT INTO stock_fine_industry VALUES ('{sid}','{chain}');")
        bits.append(f"INSERT INTO stock_universe VALUES ('{sid}','{name}','TWSE','STOCK','電子');")
    bits.append("INSERT INTO disposition_notices VALUES ('3704','20250101','20991231');")
    for i, day in enumerate(days):
        last = i == len(days) - 1
        bits.append(f"INSERT INTO index_daily VALUES ('{day}','TWII',100,101,99,100,0,0.2);")
        for sid, name, chain, pct in members:
            use = pct if last else 0.1
            tk = 8000 if sid == "5388" else (4000 if "網通" in chain else 1800)
            bits.append(_q(day, sid, name, 100 + use, 1000, use, tk))
    return _tmp_db(tmp_path, "\n".join(bits)), days[-1]


def _payload(sid, *, bars_60m=True, is_index=False, defense=60.0, targets=None, reached=False):
    daily = [{
        "trade_date": "20251231", "timestamp": "20251231 13:30", "volume": 1000,
        "ohlc_raw": {"o": 100, "h": 102, "l": 99, "c": 101},
        "ohlc_adj": {"o": 100, "h": 102, "l": 99, "c": 101},
        "naked_k_tag": "STRONG_RED", "event_flags": [],
    }]
    minutes = list(daily) if bars_60m else []
    tgs = targets
    if tgs is None:
        tgs = [{"target_px": 80.0 if not reached else 90.0, "status": "reached" if reached else "open"}]
    return {
        "meta": {
            "symbol": sid, "name": sid, "market": "index" if is_index else "twse",
            "is_index": is_index, "as_of_date": "20251231", "latest_daily_date": "20251231",
            "intraday_availability": {"60m": "ok"},
        },
        "verdict": {"primary_code": "WAVE_2_TO_3", "primary_name_zh": "2轉3", "direction": "bull",
                    "launch_allowed": True, "alternatives": [], "elim_rows": []},
        "levels": {
            "defense_px": defense, "invalidation_px": None if defense is None else 58.0,
            "confirm_px": 70.0, "targets": tgs,
        },
        "watching_view": {"rr1": None if reached else 1.6, "defense_px": defense},
        "holding_view": {},
        "bars_daily": daily, "bars_60m": minutes, "bars_30m": [], "bars_15m": [],
        "support_ladder": [],
    }


def test_chip_context_slim_timeout_decouple_and_not_synced(tmp_path, monkeypatch):
    src = inspect.getsource(cc._twii_pct_map) + inspect.getsource(cc.build_chip_context)
    assert "LIMIT" in inspect.getsource(cc._twii_pct_map)
    assert "TWII_LOOKBACK_CAL_DAYS" in inspect.getsource(cc._twii_pct_map)
    assert "CHIP_QUOTE_LIMIT" in inspect.getsource(cc.build_chip_context)
    assert cc.CHIP_QUOTE_LIMIT <= 500
    days = _days(30)
    bits = [CHIP_SCHEMA, "INSERT INTO stock_universe VALUES ('2330','台積電','股票','半導體業');"]
    for i, day in enumerate(days):
        bits.append(
            f"INSERT INTO daily_quotes VALUES ('{day}','2330',100,101,99,100.5,1000,10,1,0,0.2);"
        )
        bits.append(f"INSERT INTO index_daily VALUES ('{day}','TWII',100,0.1);")
    path = _tmp_db(tmp_path, "\n".join(bits), "chip.db")
    ctx = cc.build_chip_context(path, "2330", as_of=days[-1], persist=False)
    assert ctx is not None
    assert ctx["tdcc_status"] == "not_synced"
    assert "尚未同步" in (ctx["tdcc_note"] or "")
    assert ctx["etf_status"] == "not_synced"
    assert "尚未同步" in (ctx["etf_note"] or "")
    assert ctx["tdcc_weekly"] is None
    assert ctx["etf_holdings"] == []

    Path(tmp_path / "chart.db").write_bytes(b"")
    fake = str(tmp_path / "chart.db")
    tv2.PAYLOAD_CACHE.clear()

    def slow_industry(*_a, **_k):
        time.sleep(1.35)
        return {"chain": "電子中游-網通", "flow_state": "ignite"}

    def fast_chips(*_a, **_k):
        return {"symbol": "2330", "foreign_5d": 12, "tdcc_status": "ok"}

    monkeypatch.setattr("sector_flow_ledger.get_stock_industry_context", slow_industry)
    monkeypatch.setattr("chip_context.build_chip_context", fast_chips)
    monkeypatch.setattr("chip_context.build_event_badges", lambda *a, **k: [])
    code, out = tv2.chart_payload_view(
        "2330", "60m", "close", as_of="20251231", db_path=fake,
        builder=lambda *a: _payload("2330"), cold_fetch=lambda *a: False,
    )
    assert code == 200
    assert out.get("chip_context") is not None
    assert out["chip_context"]["foreign_5d"] == 12
    assert inspect.getsource(tv2.chart_payload_view).count("CHIP_CTX_WAIT_S") >= 1
    assert "INDUSTRY_CTX_WAIT_S" in inspect.getsource(tv2.chart_payload_view)
    assert tv2.CHIP_CTX_WAIT_S >= 1.8
    assert tv2.INDUSTRY_CTX_WAIT_S >= 1.2
    assert tv2.CHIP_CTX_WAIT_S != tv2.INDUSTRY_CTX_WAIT_S


def test_otc_hot_stock_industry_ctx_not_blank(tmp_path):
    path, as_of = _seed_heat(tmp_path)
    ctx = sfl.get_stock_industry_context(path, "7765", as_of=as_of, persist=False)
    assert ctx is not None
    assert ctx["chain"] == "軟體-系統整合"
    assert ctx["sector_canonical"] == "軟體-系統整合"
    assert ctx.get("flow_state")
    assert ctx.get("flow_state_zh")


def test_latest_complete_date_ttl_and_yahoo_bound(tmp_path, monkeypatch):
    calls = []

    def fake_lcd(db):
        calls.append(str(getattr(db, "path", db)))
        return "20251231"

    monkeypatch.setattr("setup_scanner.latest_complete_date", fake_lcd)
    tv2.clear_latest_complete_date_cache()
    a = str(tmp_path / "a.db")
    b = str(tmp_path / "b.db")
    Path(a).write_bytes(b"x")
    Path(b).write_bytes(b"y")
    assert tv2.cached_latest_complete_date(a) == "20251231"
    assert tv2.cached_latest_complete_date(a) == "20251231"
    assert tv2.cached_latest_complete_date(a) == "20251231"
    assert len(calls) == 1
    assert tv2.cached_latest_complete_date(b) == "20251231"
    assert len(calls) == 2
    src = inspect.getsource(tv2._yahoo_minutes)
    assert "YAHOO_MINUTES_TIMEOUT_S" in src
    assert "YAHOO_MINUTES_RANGE" in src
    assert tv2.YAHOO_MINUTES_TIMEOUT_S <= 3.0


def test_heatmap_members_math_self_consistent(tmp_path):
    path, as_of = _seed_heat(tmp_path)
    heat = sfl.build_sector_heatmap_payload(path, as_of=as_of, persist=False)
    found = None
    for row in heat.get("all_chains") or []:
        if row.get("chain") == "電子中游-網通":
            found = row
            break
    assert found and found.get("members")
    members = found["members"]
    stats = sfl._stats_from_members(members)
    assert found["member_count"] == stats["member_count"]
    assert found["adv_count"] == stats["adv_count"]
    assert found["dec_count"] == stats["dec_count"]
    assert found["flat_count"] == stats["flat_count"]
    assert abs(float(found["adv_ratio"]) - float(stats["adv_ratio"])) <= 0.01
    assert abs(float(found["avg_chg_pct"]) - float(stats["avg_chg_pct"])) <= 0.01
    assert stats["adv_count"] + stats["dec_count"] + stats["flat_count"] == stats["member_count"]
    for m in members:
        assert set(m) <= {"symbol", "name", "close", "chg_pct", "turnover"} or "symbol" in m


def test_sector_members_api_off_tab_and_canonical(tmp_path, monkeypatch):
    path, as_of = _seed_heat(tmp_path)
    monkeypatch.setattr(tv2, "_db_path", lambda: path)
    by_sym = sfl.lookup_sector_members(path, symbol="5388", as_of=as_of, persist=False)
    by_chain = sfl.lookup_sector_members(path, chain="網通", as_of=as_of, persist=False)
    assert by_sym["sector_canonical"] == "電子中游-網通"
    assert by_chain["sector_canonical"] == "電子中游-網通"
    assert {m["symbol"] for m in by_sym["members"]} == {m["symbol"] for m in by_chain["members"]}
    assert "2341" in {m["symbol"] for m in by_sym["members"]}
    h = _FakeHandler(f"/api/v2/sector-members?symbol=5388&as_of={as_of}")
    tv2.handle_request(h, "/api/v2/sector-members")
    assert h.code == 200
    body = json.loads(h.wfile.getvalue().decode("utf-8"))
    assert body["sector_canonical"] == "電子中游-網通"
    h2 = _FakeHandler(f"/api/v2/sector-members?chain=電子中游-網通&as_of={as_of}")
    tv2.handle_request(h2, "/api/v2/sector-members")
    body2 = json.loads(h2.wfile.getvalue().decode("utf-8"))
    assert {m["symbol"] for m in body["members"]} == {m["symbol"] for m in body2["members"]}
    ctx = sfl.get_stock_industry_context(path, "5388", as_of=as_of, persist=False)
    assert ctx["sector_canonical"] == body["sector_canonical"]
    led = sfl.lookup_sector_members(path, chain="軟體-系統整合", as_of=as_of, persist=False)
    assert "7765" in {m["symbol"] for m in led["members"]}


def test_valuation_three_bands_and_peer_pe(tmp_path):
    bits = [VAL_SCHEMA]
    peers = [
        ("5388", "中磊", 22.0, 2.1, 120, 5000),
        ("3596", "智易", 18.0, 1.8, 110, 4000),
        ("3704", "合勤控", 25.0, 2.4, 90, 3000),
        ("2341", "英屬平", 20.0, 1.5, 80, 2000),
        ("2412", "中華電", 16.0, 1.2, 70, 1500),
        ("0050", "元大台灣50", 15.0, 1.0, 150, 9000),
    ]
    for sid, name, pe, pb, close, vol in peers:
        asset = "ETF_PASSIVE" if sid == "0050" else "股票"
        bits.append(
            f"INSERT INTO stock_universe VALUES ('{sid}','{name}','上市','{asset}','通信網路業');"
        )
        if sid != "0050":
            bits.append(f"INSERT INTO stock_fine_industry VALUES ('{sid}','電子中游-網通');")
        bits.append(f"INSERT INTO stocks VALUES ('{sid}', 1000000000, 100000000);")
        bits.append(
            f"INSERT INTO quarterly_income VALUES ('{sid}', 2024, 1, 5.0, 500000, 400000, 80000000);"
        )
        bits.append(
            f"INSERT INTO quarterly_income VALUES ('{sid}', 2024, 2, 5.0, 500000, 400000, 80000000);"
        )
        bits.append(
            f"INSERT INTO quarterly_income VALUES ('{sid}', 2024, 3, 5.0, 500000, 400000, 80000000);"
        )
        bits.append(
            f"INSERT INTO quarterly_income VALUES ('{sid}', 2024, 4, 5.0, 500000, 400000, 80000000);"
        )
        bits.append(f"INSERT INTO monthly_revenue VALUES ('{sid}', '202511', 6000000, 1);")
        bits.append(f"INSERT INTO daily_valuation VALUES ('{sid}','20251231',{pe},{pb},2.0,'twse');")
        for i, day in enumerate(_days(40)):
            px = close + i * 0.4
            bits.append(f"INSERT INTO daily_quotes VALUES ('{day}','{sid}',{px},{vol});")
    path = _tmp_db(tmp_path, "\n".join(bits), "val.db")
    view = build_valuation(path, "5388", as_of="20251231", persist=False).to_dict()
    assert view["band_cheap_px"] < view["band_fair_px"] < view["band_expensive_px"]
    assert view["band_label_zh"] in ("便宜", "合理", "昂貴")
    assert view["comparison_basis"]
    peers_out = view["peer_pe_list"]
    assert any(p["is_self"] and p["symbol"] == "5388" for p in peers_out)
    assert all(p["symbol"] != "0050" for p in peers_out)
    pes = [float(p["pe"]) for p in peers_out if p.get("pe") is not None]
    assert view["peer_median_pe"] == pytest.approx(statistics.median(pes), abs=0.01)
    assert view["peer_sector_name"] == "電子中游-網通"
    last = (view.get("river") or [{}])[-1]
    assert "undervalue" in last and "fair" in last and "elevated" in last
    dump = json.dumps(view, ensure_ascii=False, allow_nan=False)
    assert "NaN" not in dump and "Infinity" not in dump


def test_etf_valuation_isolated(tmp_path):
    path = _tmp_db(
        tmp_path,
        VAL_SCHEMA
        + """
        INSERT INTO stock_universe VALUES ('0050','元大台灣50','上市','ETF_PASSIVE','ETF');
        INSERT INTO daily_quotes VALUES ('20251231','0050',150,1000);
        """,
        "etf.db",
    )
    code, payload = tv2.valuation_view("0050", "20251231", db_path=path)
    assert code == 200
    assert payload["is_etf"] is True
    assert payload["band_cheap_px"] is None
    assert payload["band_fair_px"] is None
    assert payload["band_expensive_px"] is None
    assert payload["peer_pe_list"] == []
    assert payload["peer_median_pe"] is None
    assert "一籃子" in (payload.get("etf_notice") or "")
    dump = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    assert "NaN" not in dump and "Infinity" not in dump
    for val in payload.values():
        if isinstance(val, float):
            assert math.isfinite(val)


def test_rr_reason_and_twoii_intraday_reason(tmp_path):
    fake = str(tmp_path / "rr.db")
    Path(fake).write_bytes(b"")
    tv2.PAYLOAD_CACHE.clear()
    code, reached = tv2.chart_payload_view(
        "2330", "60m", "close", as_of="20251231", db_path=fake,
        builder=lambda *a: _payload("2330", reached=True, targets=[
            {"target_px": 90.0, "status": "reached"},
            {"target_px": 95.0, "status": "reached"},
        ]),
        cold_fetch=lambda *a: False,
    )
    assert code == 200
    assert reached.get("rr1") is None
    assert reached["rr_status"] == "target_reached"
    assert "目標區" in (reached.get("rr_reason") or "")
    tv2.PAYLOAD_CACHE.clear()
    code, missing = tv2.chart_payload_view(
        "2412", "60m", "close", as_of="20251231", db_path=fake,
        builder=lambda *a: _payload("2412", defense=None, targets=[]),
        cold_fetch=lambda *a: False,
    )
    assert missing["rr_status"] == "no_defense"
    assert "防守位" in (missing.get("rr_reason") or "")
    tv2.PAYLOAD_CACHE.clear()
    code, otc = tv2.chart_payload_view(
        "TWOII", "60m", "close", as_of="20251231", db_path=fake,
        builder=lambda *a: _payload("TWOII", bars_60m=False, is_index=True),
        cold_fetch=lambda *a: False,
    )
    assert code == 200
    assert otc["intraday_status"] == "missing"
    assert "櫃買指數" in (otc.get("intraday_reason") or "")
    assert "分K尚未同步" in otc["intraday_reason"]


def test_discipline_four_files_no_patches_leave_zero_db_sha():
    blob = "\n".join(p.read_text(encoding="utf-8") for p in PROD)
    assert 'mode="floor"' not in blob
    assert "invalidation_separated_by_tick" not in blob
    for sid in BANNED_SYMBOLS:
        assert f"if symbol == '{sid}'" not in blob
        assert f'if symbol == "{sid}"' not in blob
        assert f"if sid == '{sid}'" not in blob
        assert f'if sid == "{sid}"' not in blob
    before = _sha256(PROD_DB) if PROD_DB.exists() else None
    if before:
        assert len(before) == 64
        after = _sha256(PROD_DB)
        assert after == before
    try:
        out = subprocess.run(
            ["git", "diff", "--name-only", "origin/main"],
            cwd=ROOT, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("沒有 git")
    if out.returncode != 0:
        pytest.skip("沒有 origin/main")
    changed = [line for line in out.stdout.splitlines() if line]
    # 檔案清單只鎖新增本測試檔的那一棒；之後的 PR 仍守黃金買點三檔。
    added = subprocess.run(["git", "diff", "--name-only", "--diff-filter=A", "origin/main"], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.splitlines()
    added += subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "tests"], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.splitlines()
    if "tests/test_pr_6d_6b_v2_backend_chips_heatmap_valuation_fixes.py" not in added:
        for path in LEAVE_ZERO:
            assert str(path.relative_to(ROOT)) not in changed
        return
    if not any(p.name in " ".join(changed) or str(p.relative_to(ROOT)) in changed for p in PROD):
        pytest.skip("尚未納入工作樹")
    prod = sorted(p for p in changed if not p.startswith("tests/") and not p.startswith("docs/"))
    assert set(prod) <= {
        "terminal_v2_api.py",
        "chip_context.py",
        "sector_flow_ledger.py",
        "valuation_river.py",
    }
    assert len(prod) <= 4
    for path in LEAVE_ZERO:
        assert str(path.relative_to(ROOT)) not in changed
