# -*- coding: utf-8 -*-
"""P35D8：興櫃轉上市櫃路由、目標達標多空方向契約、高乖離急漲／轉黑呈現分離。"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from chart_payload_v2 import _market_code
from fib_projection_engine import fib_projection_engine, target_direction, target_status
from structure_readout import build_targets
from terminal_v2_api import _badges, _regime_banner, _targets_view

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "wayne_market.db"
CHANGED = ("chart_payload_v2.py", "fib_projection_engine.py", "structure_readout.py", "terminal_v2_api.py")


def _route_db(tmp_path, *, universe=None, daily=(), emerging=(), daily_market="TW"):
    path = tmp_path / "route.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, market TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL)")
    con.execute("CREATE TABLE emerging_quotes (date TEXT, stock_id TEXT, name TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL)")
    con.execute("CREATE TABLE stock_universe (stock_id TEXT PRIMARY KEY, stock_name TEXT, market_type TEXT, asset_type TEXT, industry TEXT, is_active INTEGER, updated_at TEXT)")
    for day in daily:
        con.execute("INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?)", (day, "9999", daily_market, 10, 11, 9, 10, 500))
    for day in emerging:
        con.execute("INSERT INTO emerging_quotes VALUES (?,?,?,?,?,?,?,?)", (day, "9999", "X", 10, 11, 9, 10, 5))
    if universe:
        con.execute("INSERT INTO stock_universe VALUES ('9999','X',?,'STOCK','',1,'')", (universe,))
    con.commit()
    con.close()
    return str(path)


@pytest.mark.parametrize("universe,daily,emerging,daily_market,expected", [
    ("TW", ("20261218", "20261221"), ("20250910", "20250916"), "TW", "twse"),
    ("TWO", ("20261221",), ("20250925",), "TWO", "tpex"),
    ("TW", ("20250801",), ("20250916",), "TW", "twse"),
    (None, ("20261221",), ("20250916",), "TW", "twse"),
    ("EM", ("20261221",), ("20250916",), "TW", "twse"),
    ("EM", (), ("20261218", "20261221"), "TW", "emerging"),
    ("EM", ("20250101",), ("20261221",), "TW", "emerging"),
    (None, (), ("20261221",), "TW", "emerging"),
    ("TW", (), ("20250916",), "TW", "emerging"),
])
def test_market_code_prefers_listed_after_emerging_transfer(tmp_path, universe, daily, emerging, daily_market, expected):
    db = _route_db(tmp_path, universe=universe, daily=daily, emerging=emerging, daily_market=daily_market)
    assert _market_code("9999", db) == expected


def test_market_code_index_unchanged(tmp_path):
    db = _route_db(tmp_path, universe="TW", daily=("20261221",))
    assert _market_code("TWII", db) == "index"


@pytest.mark.parametrize("direction,close,target,expected", [
    ("bull", 100, 110, "open"),
    ("bull", 110, 110, "reached"),
    ("bull", 120, 110, "reached"),
    ("bear", 100, 90, "open"),
    ("bear", 90, 90, "reached"),
    ("bear", 80, 90, "reached"),
    ("bear", 64, 36.6, "open"),
    ("bull", None, 100, "open"),
])
def test_target_status_direction_contract(direction, close, target, expected):
    assert target_status(direction, close, target) == expected


def test_engine_rows_carry_own_direction_and_bear_rr():
    rows = fib_projection_engine(71.8, 38.0, anchor=38.0, bull=False, trigger_px=64.0, invalidation_px=70.0)
    assert rows and all(r["direction"] == "bear" for r in rows)
    for r in rows:
        assert r["target_px"] < 64.0
        assert r["status"] == "open"
        assert r["rr_ratio"] is not None and r["rr_ratio"] > 0
    reached = fib_projection_engine(71.8, 38.0, anchor=38.0, bull=False, trigger_px=3.0, invalidation_px=10.0)
    assert reached and all(r["status"] == "reached" and r["rr_ratio"] is None for r in reached)
    assert target_direction({"wave_start_px": 71.8, "wave_end_px": 38}) == "bear"
    assert target_direction({"wave_start_px": 41, "wave_end_px": 64}) == "bull"


def _view_payload(direction, targets, close=64.0):
    return {
        "meta": {"symbol": "9999", "market": "twse"},
        "verdict": {"direction": direction, "primary_code": "PARABOLIC_RUN"},
        "levels": {"targets": targets, "invalidation_px": 50.1, "defense_px": 51.3, "entry_ref_px": close},
    }


def test_view_uses_row_direction_not_verdict_direction():
    bear_rows = [
        {"target_px": 36.6, "status": "open", "direction": "bear", "wave_start_px": 71.8, "wave_end_px": 38.0, "ratio": 0.382},
        {"target_px": 28.6, "status": "open", "direction": "bear", "wave_start_px": 71.8, "wave_end_px": 38.0, "ratio": 0.618},
    ]
    view = _targets_view(_view_payload("bull", bear_rows), 64.0)
    assert [r["status"] for r in view["rows"]] == ["open", "open"]
    assert all(r["status_text"] != "已達標" for r in view["rows"])
    legacy = [{k: v for k, v in r.items() if k != "direction"} for r in bear_rows]
    view = _targets_view(_view_payload("both", legacy, close=414.0), 414.0)
    assert all(r["status"] == "open" for r in view["rows"])
    hit = _targets_view(_view_payload("bull", [dict(bear_rows[0], target_px=70.0)], close=64.0), 64.0)
    assert hit["rows"][0]["status"] == "reached" and hit["rows"][0]["rr"] is None


def _piv(px, idx):
    return SimpleNamespace(price=px, idx=idx)


def _trend_frame(n=80, start=40.0, end=64.0):
    days = [d.strftime("%Y%m%d") for d in pd.bdate_range(end="2026-12-22", periods=n)]
    step = (end - start) / (n - 1)
    rows = []
    for i, day in enumerate(days):
        c = start + step * i
        rows.append({"date": day, "open": c - 0.3, "high": c + 0.5, "low": c - 0.6, "close": c, "volume": 1000})
    return pd.DataFrame(rows)


def test_bull_structure_drops_stale_bear_wave_targets():
    df = _trend_frame()
    res = SimpleNamespace(direction="bull", major_pivots=[("(0)", _piv(71.8, 0)), ("(1)", _piv(38.0, 20))])
    pack = build_targets(res, df, close=64.0, invalidation=50.1, market="", frozen=False, direction="bull", defense=51.3)
    assert pack["targets"]
    for row in pack["targets"]:
        assert row["direction"] == "bull"
        assert row["target_px"] >= 51.3
    assert 36.6 not in [r["target_px"] for r in pack["targets"]]


def test_bear_structure_drops_stale_bull_targets():
    df = _trend_frame(start=90.0, end=60.0)
    res = SimpleNamespace(direction="bear", major_pivots=[("(0)", _piv(40.0, 0)), ("(1)", _piv(55.0, 20))])
    pack = build_targets(res, df, close=60.0, invalidation=75.0, market="", frozen=False, direction="bear", defense=70.0)
    assert pack["targets"]
    for row in pack["targets"]:
        assert row["direction"] == "bear"
        assert row["target_px"] <= 70.0


def test_neutral_direction_uses_defense_side():
    df = _trend_frame(start=200.0, end=414.0)
    res = SimpleNamespace(direction="both", major_pivots=[("(0)", _piv(87.4, 0)), ("(1)", _piv(111.0, 20))])
    pack = build_targets(res, df, close=414.0, invalidation=315.0, market="", frozen=False, direction="both", defense=396.5)
    assert pack["targets"]
    assert all(r["target_px"] >= 396.5 and r["direction"] == "bull" for r in pack["targets"])


def test_aligned_wave_leg_is_kept_unchanged():
    df = _trend_frame()
    res = SimpleNamespace(direction="bull", major_pivots=[("(0)", _piv(41.0, 0)), ("(1)", _piv(64.0, 60))])
    pack = build_targets(res, df, close=64.0, invalidation=50.1, market="", frozen=False, direction="bull", defense=51.3)
    raw = fib_projection_engine(41.0, 64.0, anchor=64.0, bull=True, trigger_px=64.0, invalidation_px=50.1)
    assert [r["target_px"] for r in pack["targets"]] == [r["target_px"] for r in raw]


def _parabolic(sub_tag, flags=(), primary="PARABOLIC_RUN", risk=None):
    return {
        "meta": {"symbol": "9999", "market": "twse"},
        "verdict": {"primary_code": primary, "sub_tag": sub_tag, "secondary_flags": list(flags), "risk_note": risk, "direction": "bull"},
        "levels": {},
    }


@pytest.mark.parametrize("sub_tag", ["PARABOLIC_CONTINUATION", None])
def test_parabolic_run_never_shows_black_turn(sub_tag):
    payload = _parabolic(sub_tag, risk="高乖離・勿追高")
    labels = [b["label"] for b in _badges(payload)]
    assert "高乖離急漲" in labels
    assert not any("轉黑" in x for x in labels)
    banner = _regime_banner(payload, {"headwind": False})
    assert banner["title"] == "高乖離急漲警戒"
    assert banner["title"] + "・" + banner["honesty"] == "高乖離急漲警戒・勿追高，等量縮拉回確認支撐"
    assert "轉黑" not in banner["title"] + banner["honesty"]


def test_parabolic_exhaust_keeps_black_turn():
    payload = _parabolic("PARABOLIC_EXHAUST_WARN", risk="高乖離轉黑警戒・防回吐倒貨")
    labels = [b["label"] for b in _badges(payload)]
    assert "高乖離轉黑" in labels and "高乖離急漲" not in labels
    banner = _regime_banner(payload, {"headwind": False})
    assert banner["title"] + "・" + banner["honesty"] == "高乖離轉黑警戒・防回吐倒貨"
    flagged = _parabolic(None, flags=("parabolic_exhaust_warn",), primary="DISPOSITION_RANGE")
    assert "高乖離轉黑" in [b["label"] for b in _badges(flagged)]


def test_non_parabolic_has_no_high_deviation_badge():
    payload = _parabolic(None, primary="IMPULSE_BULL")
    assert not any(b["code"].startswith("high_deviation") for b in _badges(payload))


def test_changed_production_files_have_no_symbol_patches():
    for name in CHANGED:
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "invalidation_separated_by_tick" not in text
        assert 'mode="floor"' not in text
        assert not re.search(r"if\s+(sid|symbol|stock_id)\s*==", text)
        for code in ("7750", "4585", "1260", "2466", "2374", "2049"):
            assert f'"{code}"' not in text and f"'{code}'" not in text


def _max_day(table, sid):
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        return (con.execute(f"SELECT MAX(date) FROM {table} WHERE stock_id=?", (sid,)).fetchone() or [None])[0]
    finally:
        con.close()


@pytest.mark.skipif(not DB.exists(), reason="no quote db")
@pytest.mark.parametrize("sid", ["7750", "4585"])
def test_live_transferred_stocks_route_to_listed(sid):
    from chart_payload_v2 import build_chart_payload_v2

    daily = _max_day("daily_quotes", sid)
    em = _max_day("emerging_quotes", sid)
    if not daily or not em or daily < em:
        pytest.skip("db lacks transferred-stock rows")
    payload = build_chart_payload_v2(sid, daily, db_path=str(DB))
    assert payload["meta"]["market"] in ("twse", "tpex")
    assert payload["verdict"]["primary_code"] != "LIQUIDITY_FROZEN"
    assert not payload["meta"]["is_liquidity_frozen"]
    assert payload["bars_daily"][-1]["trade_date"] == daily
    assert payload["meta"]["as_of_date"] == daily


@pytest.mark.skipif(not DB.exists(), reason="no quote db")
def test_live_true_emerging_stays_frozen():
    from chart_payload_v2 import build_chart_payload_v2

    em = _max_day("emerging_quotes", "1260")
    if not em:
        pytest.skip("db lacks 1260")
    payload = build_chart_payload_v2("1260", em, db_path=str(DB))
    assert payload["meta"]["market"] == "emerging"
    assert payload["verdict"]["primary_code"] == "LIQUIDITY_FROZEN"
    assert payload["levels"]["targets"] == []
