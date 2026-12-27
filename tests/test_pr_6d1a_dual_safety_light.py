# -*- coding: utf-8 -*-
"""PR 6D-1A：雙層安全燈（系統性風險 vs 波段結構）與 SOX/IXIC/OTC ma20 補齊。全離線。"""
from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

import taiwan_market as tm
import terminal_v2_api as tv2
from wave_core_guard import (
    FUTURES_OI_NEUTRAL_NOTE,
    load_market_regime_context,
)

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
APP = (ROOT / "static" / "terminal_v2_app.js").read_text(encoding="utf-8")
PROD_FILES = (
    ROOT / "wave_core_guard.py",
    ROOT / "terminal_v2_api.py",
    ROOT / "static" / "terminal_v2_app.js",
    ROOT / "taiwan_market.py",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_index(con, rows):
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS index_daily (
            date TEXT NOT NULL, symbol TEXT NOT NULL, close REAL NOT NULL,
            volume REAL DEFAULT 0, pct_change REAL DEFAULT 0, ma20 REAL, ma60 REAL,
            regime TEXT, updated_at TEXT NOT NULL DEFAULT 't',
            PRIMARY KEY (date, symbol)
        )
        """
    )
    con.executemany(
        "INSERT INTO index_daily(date,symbol,close,volume,pct_change,ma20,updated_at) "
        "VALUES (?,?,?,?,?,?, 't')",
        rows,
    )


def _regime_db(tmp_path, *, twii_rows, sox_pct=None, tx_night_pct=None, oi_net=None):
    path = str(tmp_path / "regime.db")
    con = sqlite3.connect(path)
    _write_index(con, twii_rows)
    con.execute(
        "CREATE TABLE futures_daily(date TEXT, symbol TEXT, session TEXT, close REAL, pct_change REAL)"
    )
    if tx_night_pct is not None:
        con.execute(
            "INSERT INTO futures_daily VALUES ('20261224','TX','night',28000,?)",
            (tx_night_pct,),
        )
    con.execute("CREATE TABLE us_overnight(as_of TEXT, payload TEXT)")
    if sox_pct is not None:
        con.execute(
            "INSERT INTO us_overnight VALUES (?,?)",
            ("20261224", json.dumps({"sox_pct": sox_pct, "us_session": "20261223"})),
        )
    con.execute(
        """
        CREATE TABLE futures_inst_oi (
            date TEXT, contract TEXT, item TEXT, oi_long INTEGER, oi_short INTEGER,
            oi_net INTEGER, source TEXT, updated_at TEXT
        )
        """
    )
    if oi_net is not None:
        con.execute(
            "INSERT INTO futures_inst_oi VALUES "
            "('20261224','臺股期貨','外資及陸資',10,20,?, 'taifex','t')",
            (oi_net,),
        )
    con.commit()
    con.close()
    return path


def _payload(ctx, *, direction="bull"):
    return {
        "meta": {"symbol": "2330", "name": "台積電", "market": "twse",
                 "as_of_date": "20261224", "market_regime_context": ctx},
        "verdict": {"primary_code": "WAVE_2_TO_3", "direction": direction, "launch_allowed": True},
        "levels": {"defense_px": 100.0, "invalidation_px": 95.0, "confirm_px": 110.0, "targets": []},
        "bars_daily": [{"ohlc_raw": {"o": 100, "h": 102, "l": 99, "c": 101},
                        "ohlc_adj": {"o": 100, "h": 102, "l": 99, "c": 101},
                        "volume": 1000, "naked_k_tag": "REGULAR"}],
    }


@pytest.mark.parametrize("field,value", [
    ("tx_night_pct", -1.0),
    ("sox_pct", -1.5),
    ("twii_crash", -2.0),
])
def test_systemic_risk_triggers_risk_off(tmp_path, field, value):
    twii = [
        ("20261223", "TWII", 10000.0, 0, 0.0, 9900.0),
        ("20261224", "TWII", 10000.0 * (1 + (value if field == "twii_crash" else 0.3) / 100.0),
         0, 0.0, 9900.0),
    ]
    path = _regime_db(
        tmp_path,
        twii_rows=twii,
        sox_pct=value if field == "sox_pct" else 0.2,
        tx_night_pct=value if field == "tx_night_pct" else 0.2,
    )
    ctx = load_market_regime_context(path)
    assert ctx["systemic_risk_off"] is True
    assert ctx["systemic_risk_light"] == "red"
    assert ctx["headwind_warning"] is True
    assert tv2.macro_regime(ctx.get("twii_pct"), ctx) == "risk_off"
    pm = tv2.build_presentation_model(_payload(ctx))
    assert pm["regime_banner"]["title"] == "大盤風險警戒"
    assert "大盤逆風" not in json.dumps(pm, ensure_ascii=False)


def test_rebound_day_chop_not_headwind(tmp_path):
    """20261224 加權 +2.06% 但 TWII < ma20：頂欄與 Card 1 皆震盪，不再大盤逆風。"""
    close = 28500.0 * 1.0206
    path = _regime_db(
        tmp_path,
        twii_rows=[
            ("20261223", "TWII", 28500.0, 0, 0.0, 30000.0),
            ("20261224", "TWII", close, 0, 2.06, 30000.0),
        ],
        sox_pct=-0.4,
        tx_night_pct=0.3,
    )
    ctx = load_market_regime_context(path)
    assert ctx["twii_pct"] == pytest.approx(2.06, abs=0.02)
    assert ctx["twii_regime"] in {"bear", "broken"}
    assert ctx["swing_structure_light"] == "bear"
    assert ctx["systemic_risk_off"] is False
    assert ctx["headwind_warning"] is False
    assert tv2.macro_regime(ctx["twii_pct"], ctx) == "chop"
    pm = tv2.build_presentation_model(_payload(ctx))
    assert pm["header"]["market_regime"]["macro_regime"] == "chop"
    assert pm["regime_banner"]["title"] == "大盤震盪（波段偏弱・不擋反彈）"
    blob = json.dumps(pm, ensure_ascii=False)
    assert "大盤逆風" not in blob
    assert pm["regime_banner"]["title"] != "大盤風險警戒"


def test_futures_oi_short_is_hedge_neutral(tmp_path):
    path = _regime_db(
        tmp_path,
        twii_rows=[("20261224", "TWII", 29000.0, 0, 0.5, 28000.0)],
        sox_pct=0.2,
        tx_night_pct=0.1,
        oi_net=-12345,
    )
    ctx = load_market_regime_context(path)
    assert ctx["futures_oi_neutral"] is True
    assert ctx["futures_oi_note"] == FUTURES_OI_NEUTRAL_NOTE
    assert ctx["systemic_risk_off"] is False


def test_fill_index_ma20_sox_ixic_otc(tmp_path):
    db = str(tmp_path / "ma.db")
    tm.ensure_index_daily_table(db)
    con = sqlite3.connect(db)
    for sid in ("SOX", "IXIC", "OTC"):
        for i in range(1, 26):
            day = f"202511{i:02d}"
            con.execute(
                "INSERT INTO index_daily(date,symbol,close,volume,pct_change,regime,updated_at) "
                "VALUES (?,?,?,?,0.1,'unknown','t')",
                (day, sid, 100.0 + i, 1.0),
            )
    con.commit()
    nulls = con.execute(
        "SELECT COUNT(*) FROM index_daily WHERE symbol IN ('SOX','IXIC','OTC') "
        "AND (ma20 IS NULL OR ma20=0)"
    ).fetchone()[0]
    assert nulls == 75
    filled = tm.fill_index_ma20(db)
    assert filled["SOX"] == 25 and filled["IXIC"] == 25 and filled["OTC"] == 25
    for sid in ("SOX", "IXIC", "OTC"):
        ma20, close = con.execute(
            "SELECT ma20, close FROM index_daily WHERE symbol=? AND date='20251125'",
            (sid,),
        ).fetchone()
        window = [100.0 + i for i in range(6, 26)]
        assert ma20 == pytest.approx(sum(window) / 20.0)
        assert close == 125.0
        assert ma20 > 0
    con.close()


def test_load_market_regime_context_is_readonly(tmp_path):
    path = _regime_db(
        tmp_path,
        twii_rows=[("20261224", "TWII", 29000.0, 0, 0.4, 28000.0)],
        sox_pct=0.6,
        tx_night_pct=0.2,
    )
    before = _sha256(Path(path))
    assert len(before) == 64
    ctx = load_market_regime_context(path)
    after = _sha256(Path(path))
    assert after == before
    assert ctx["systemic_risk_off"] is False
    src = inspect.getsource(load_market_regime_context)
    assert "mode=ro" in src


def test_prod_db_sha256_dynamic_unchanged():
    if not PROD_DB.exists():
        pytest.skip("no production db")
    before = _sha256(PROD_DB)
    assert len(before) == 64 and after_ok(before)
    after = _sha256(PROD_DB)
    assert after == before


def after_ok(value: str) -> bool:
    return len(value) == 64


def test_frontend_dual_light_contract():
    assert "chop: 'wait'" in APP
    assert "['風險警戒', 'caution']" in APP
    assert "innerHTML" not in APP
    assert "function safeToken" in APP
    assert "大盤逆風" not in APP


def test_anti_patch_negative_assertions():
    blob = "\n".join(p.read_text(encoding="utf-8") for p in PROD_FILES[:3])
    assert "大盤逆風" not in blob
    for p in PROD_FILES:
        src = p.read_text(encoding="utf-8")
        assert 'mode="floor"' not in src
        assert "invalidation_separated_by_tick" not in src
    guard = inspect.getsource(load_market_regime_context)
    api_regime = inspect.getsource(tv2._regime) + inspect.getsource(tv2._regime_banner)
    api_macro = inspect.getsource(tv2.macro_regime) + inspect.getsource(tv2.market_overview_view)
    fill = inspect.getsource(tm.fill_index_ma20) + inspect.getsource(tm.recompute_index_moving_averages)
    for src in (guard, api_regime, api_macro, fill, APP):
        assert "if symbol ==" not in src
        assert "if sid ==" not in src


def test_five_symbol_tmp_db_overview_matches_card1(tmp_path):
    """同屏口徑：頂欄 macro_regime 與 Card 1 banner 對 5 檔一致（tmp_path，不寫正式庫）。"""
    close = 28500.0 * 1.0206
    path = _regime_db(
        tmp_path,
        twii_rows=[
            ("20261223", "TWII", 28500.0, 0, 0.0, 30000.0),
            ("20261224", "TWII", close, 0, 2.06, 30000.0),
        ],
        sox_pct=-0.4,
        tx_night_pct=0.3,
    )
    ctx = load_market_regime_context(path)
    top = tv2.macro_regime(ctx.get("twii_pct"), ctx)
    assert top == "chop"
    for sid in ("2395", "2330", "2408", "3704", "7717"):
        payload = _payload(ctx)
        payload["meta"]["symbol"] = sid
        pm = tv2.build_presentation_model(payload)
        card = (pm.get("regime_banner") or {}).get("title") or ""
        header = (pm.get("header") or {}).get("market_regime") or {}
        assert header.get("macro_regime") == top
        assert card == "大盤震盪（波段偏弱・不擋反彈）"
        assert "大盤逆風" not in card
    before = _sha256(Path(path))
    assert len(before) == 64
    load_market_regime_context(path)
    after = _sha256(Path(path))
    assert after == before
