# -*- coding: utf-8 -*-
"""Phase 3.5A：單一真相、點時前復權、共振語意、防抖與即時破防。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd
import pytest

from elliott_wave_engine import analyze_wave_structure
from headless_core import attach_headless
from phase3_eval import launch_allowed
from single_verdict import apply_hysteresis, mtf_decision, resolve_single_verdict
from wave_price_basis import build_pit_adjusted_ohlc, round_tw_tick, structure_frame

DB = Path("data/wayne_market.db")


def _events(symbol: str):
    if not DB.exists() or symbol in ("TWII", "1260"):
        return []
    con = sqlite3.connect(str(DB))
    try:
        rows = con.execute(
            "SELECT stock_id, ex_date, kind, close_before, ref_price, factor, source FROM ex_rights WHERE stock_id=?",
            (symbol,),
        ).fetchall()
    finally:
        con.close()
    return [
        {"stock_id": r[0], "ex_date": str(r[1]).replace("-", "")[:8], "kind": r[2], "close_before": r[3], "ref_price": r[4], "factor": r[5], "source": r[6]}
        for r in rows
    ]


def _load(symbol: str, as_of: str = "20261217") -> pd.DataFrame:
    con = sqlite3.connect(str(DB))
    if symbol == "TWII":
        frame = pd.read_sql_query("SELECT date, open, high, low, close, volume FROM index_daily WHERE symbol='TWII' AND close>0 ORDER BY date", con)
    elif symbol == "1260":
        frame = pd.read_sql_query("SELECT date, open, high, low, close, volume FROM emerging_quotes WHERE stock_id='1260' ORDER BY date", con)
    else:
        frame = pd.read_sql_query("SELECT date, open, high, low, close, volume FROM daily_quotes WHERE stock_id=? ORDER BY date", con, params=(symbol,))
    con.close()
    frame["date"] = frame["date"].map(lambda v: "".join(ch for ch in str(v) if ch.isdigit())[:8])
    frame = frame[frame["date"] <= as_of].tail(400).reset_index(drop=True)
    for col in ("open", "high", "low", "close", "volume"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    return frame.dropna(subset=["close"])


def _verdict(symbol: str, *, anti_flap: bool = True):
    frame = _load(symbol)
    events = [e for e in _events(symbol) if e["ex_date"] <= "20261217"]
    market = "EM" if symbol == "1260" else ("TWII" if symbol == "TWII" else "TWSE")
    lots = float(frame["volume"].iloc[-1]) if symbol == "1260" else None
    res = analyze_wave_structure(frame, symbol, symbol, bars60=None, ex_rights_rows=events)
    attach_headless(res, frame, minute_bars=[{"t": "202612171000", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}] * 40, market=market, emerging_lots=lots, ex_rights_rows=events, anti_flap=anti_flap)
    return res.single_verdict


@pytest.mark.production_db
@pytest.mark.parametrize("symbol", ["2330", "7717"])
def test_native_headless_scanner_share_one_verdict(symbol):
    verdict = _verdict(symbol)
    assert verdict["primary_code"]
    assert verdict["direction"] in ("bull", "bear", "both", None)
    if verdict["direction"] == "bull":
        assert verdict["invalidation_px"] <= verdict["defense_px"]
    if verdict["direction"] == "bear":
        assert verdict["invalidation_px"] >= verdict["defense_px"]
    for alt in verdict["alternatives"]:
        assert alt.get("role")
        assert alt.get("reason")
    for row in verdict["elim_rows"]:
        assert row.get("reject_reasons")
    if symbol == "2330":
        assert verdict["primary_code"] != "BOTTOM_ABC_BOUNCE"
        assert verdict["direction"] == "bear"


def test_pit_gap_does_not_use_future_event_and_keeps_dual_basis():
    rows = []
    for i in range(30):
        close = 100.0 if i < 20 else 50.0
        rows.append({"date": f"202603{i+1:02d}", "open": close, "high": close + 1, "low": close - 1, "close": close, "volume": 1000})
    raw = pd.DataFrame(rows)
    event = {"ex_date": "20260321", "kind": "減資", "close_before": 100, "ref_price": 50, "factor": 0.5, "source": "official"}
    future = {"ex_date": "20260328", "kind": "除息", "close_before": 50, "ref_price": 40, "factor": 0.8, "source": "official"}
    as_of = "20260325"
    cut = raw[raw["date"] <= as_of].reset_index(drop=True)
    adj = structure_frame(cut, [event, future], as_of_date=as_of)
    assert abs(float(adj["close"].iloc[0]) - 50.0) < 1e-6
    assert abs(float(adj["raw_close"].iloc[0]) - 100.0) < 1e-6
    mutated = [event, {**future, "factor": 0.2, "ref_price": 10}]
    again = structure_frame(cut, mutated, as_of_date=as_of)
    assert list(adj["close"]) == list(again["close"])
    window = adj.attrs["ex_rights_window"]
    assert window["in_fill_window"] is True
    assert window["dual_basis_note"]
    built = build_pit_adjusted_ohlc(cut, [event, future], as_of_date=as_of)
    assert float(built["adj_close"].iloc[-1]) == float(built["raw_close"].iloc[-1])


def test_mtf_semantics_for_frozen_blank_and_both():
    assert mtf_decision(None, "up", bars_present=True, nonwave="LIQUIDITY_FROZEN")["mtf_resonance"] == "unavailable"
    assert mtf_decision(None, "flat", bars_present=True, nonwave="BOX_RANGE")["mtf_resonance"] is None
    assert mtf_decision("both", "up", bars_present=True, nonwave="BOX_RANGE")["mtf_resonance"] is None
    assert mtf_decision("bull", "up", bars_present=False, nonwave="TREND_DRIFT")["mtf_resonance"] == "unavailable"
    assert mtf_decision("bull", "up", bars_present=True, nonwave="TREND_DRIFT")["mtf_resonance"] == "aligned"
    assert mtf_decision("bear", "up", bars_present=True, nonwave="TREND_DRIFT")["mtf_resonance"] == "conf60_conflict_bear"


def test_hysteresis_holds_noise_but_releases_on_invalidation_break():
    prev = {"primary_code": "BOX_RANGE", "direction": "bull", "defense_px": 95.0, "invalidation_px": 90.0, "layer": "nonwave"}
    today = {"primary_code": "TREND_DRIFT", "direction": "bull", "layer": "nonwave"}
    calm = pd.DataFrame([{"open": 100, "high": 101, "low": 99, "close": 100, "volume": 1000}])
    held = apply_hysteresis(today, prev, {"primary_code": "BOX_RANGE", "direction": None}, calm, "TREND_DRIFT")
    assert held["held"] is True
    assert held["primary_code"] == "BOX_RANGE"
    broken = pd.DataFrame([{"open": 91, "high": 92, "low": 88, "close": 89, "volume": 1000}])
    released = apply_hysteresis(today, prev, {"primary_code": "BOX_RANGE", "direction": None}, broken, "TREND_DRIFT")
    assert released["held"] is False
    assert released["primary_code"] == "TREND_DRIFT"
    regime = apply_hysteresis(today, prev, None, calm, "LIQUIDITY_FROZEN")
    assert regime["primary_code"] == "TREND_DRIFT"
    abc_prev = {"primary_code": "BOTTOM_ABC_BOUNCE", "direction": "bull", "defense_px": 95.0, "invalidation_px": 90.0, "layer": "abc_candidate"}
    risk_today = {"primary_code": "HS_TOP", "direction": "bear", "layer": "pattern"}
    released = apply_hysteresis(risk_today, abc_prev, {"primary_code": "BOTTOM_ABC_BOUNCE", "direction": "bull"}, calm, "APPROACHING_UP_BREAKDOWN")
    assert released["held"] is False
    assert released["primary_code"] == "HS_TOP"
    bear_hold = {"primary_code": "IMPULSE_BEAR", "direction": "bear", "defense_px": 105.0, "invalidation_px": 110.0, "layer": "wave"}
    bottom = {"primary_code": "HS_BOTTOM", "direction": "bull", "layer": "pattern"}
    lifted = apply_hysteresis(bottom, bear_hold, {"primary_code": "IMPULSE_BEAR", "direction": "bear"}, calm, "TREND_DRIFT")
    assert lifted["held"] is False
    assert lifted["primary_code"] == "HS_BOTTOM"


def test_parabolic_releases_when_today_condition_cools_even_after_large_move():
    prev = {"primary_code": "PARABOLIC_RUN", "direction": "bull", "defense_px": 95.0, "invalidation_px": 90.0, "layer": "extreme"}
    today = {"primary_code": "TREND_DRIFT", "direction": None, "layer": "nonwave"}
    moved = pd.DataFrame([
        {"open": 100, "high": 101, "low": 99, "close": 100, "volume": 1000},
        {"open": 100, "high": 104, "low": 99, "close": 103, "volume": 1000},
    ])
    cooled = apply_hysteresis(today, prev, {"primary_code": "PARABOLIC_RUN", "direction": "bull"}, moved, "TREND_DRIFT")
    assert cooled["held"] is False
    assert cooled["primary_code"] == "TREND_DRIFT"
    assert cooled["hold_reason"] == "parabolic_cooled"


@pytest.mark.production_db
def test_frozen_and_neutral_names_are_not_aligned():
    frozen = _verdict("1260")
    assert frozen["primary_code"] == "LIQUIDITY_FROZEN"
    assert frozen["direction"] is None
    assert frozen["mtf_resonance"] == "unavailable"
    twii = _verdict("TWII", anti_flap=False)
    if twii["direction"] in (None, "both"):
        assert twii["mtf_resonance"] is None
    # 2408 經空頭骨架根修後已是 IMPULSE_BEAR，不再適合作 TRI_SYM(both) 中性對照。
    # 改用 2317 箱型／出貨箱（20261217／18 維持中性、無明確單向）。
    box = _verdict("2317", anti_flap=False)
    assert box["direction"] in (None, "both")
    assert box["primary_code"] != "BOTTOM_ABC_BOUNCE"
    assert box["mtf_resonance"] is None
    if box["direction"] == "both":
        assert box["mtf_reason"] == "neutral_both"
    else:
        assert box["mtf_reason"] in ("no_direction", "neutral_both")


def test_index_tick_keeps_hundredths_and_stocks_keep_brackets():
    assert round_tw_tick(38243.98046875, market="TWII") == 38243.98
    assert round_tw_tick(35442.41015625, market="TWII") == 35442.41
    assert round_tw_tick(38243.98046875, market="OTC") == 38243.98
    assert round_tw_tick(38243.98046875, market="INDEX") == 38243.98
    assert round_tw_tick(38243.98046875) == 38245.0
    assert round_tw_tick(260.5) == 260.5
    assert round_tw_tick(427.5) == 427.5


def _abc_res(**kwargs):
    base = dict(
        mode="BOTTOM_ABC_BOUNCE",
        direction="bull",
        invalidation_price=90.0,
        trailing_stop=95.0,
        major_pivots=[],
        targets={},
        structure_role="CONFIRMED",
        mtf_60_dir="up",
        bars60=[{"c": 1}],
        c_follow="反彈 C 波",
        bull_done_abc={"kind": "BULL_DONE_ABC"},
    )
    base.update(kwargs)
    return type("R", (), base)()


def test_unconfirmed_bottom_abc_cannot_override_bear_or_both_pattern():
    df = pd.DataFrame([{"open": 100, "high": 101, "low": 99, "close": 100, "volume": 1000}] * 5)
    bear = resolve_single_verdict(
        _abc_res(),
        df,
        {"primary": {"code": "HS_TOP", "direction": "bear", "price_confirmed": False}, "alternatives": [], "elim_rows": []},
        "APPROACHING_UP_BREAKDOWN",
        defense=95.0,
        invalidation=105.0,
        minute_bars=[{"c": 1}],
    )
    assert bear["primary_code"] == "HS_TOP"
    assert bear["direction"] == "bear"
    assert any(item.get("code") == "BOTTOM_ABC_BOUNCE" for item in bear["alternatives"])
    both = resolve_single_verdict(
        _abc_res(mode="CHART_PATTERN"),
        df,
        {"primary": {"code": "TRI_SYM", "direction": "both", "price_confirmed": False}, "alternatives": [], "elim_rows": []},
        "BOX_CONTINUATION",
        defense=95.0,
        invalidation=90.0,
        minute_bars=[{"c": 1}],
    )
    assert both["primary_code"] == "TRI_SYM"
    assert both["direction"] == "both"
    assert both["mtf_resonance"] is None
    assert both["mtf_reason"] == "neutral_both"
    index_df = pd.DataFrame([{"open": 37000, "high": 37100, "low": 36900, "close": 37000, "volume": 1000}] * 5)
    breakdown = resolve_single_verdict(
        _abc_res(mode="FALLBACK_FIB_BOX"),
        index_df,
        {"primary": None, "alternatives": [], "elim_rows": []},
        "APPROACHING_UP_BREAKDOWN",
        defense=38243.98046875,
        invalidation=35442.41015625,
        minute_bars=[{"c": 1}],
        market="TWII",
    )
    assert breakdown["primary_code"] == "APPROACHING_UP_BREAKDOWN"
    assert breakdown["direction"] is None
    bull_pattern_breakdown = resolve_single_verdict(
        _abc_res(mode="FALLBACK_FIB_BOX"),
        index_df,
        {"primary": {"code": "BROKEN_BOTTOM", "direction": "bull", "price_confirmed": False}, "alternatives": [], "elim_rows": []},
        "APPROACHING_UP_BREAKDOWN",
        defense=36000.0,
        invalidation=35000.0,
        minute_bars=[{"c": 1}],
        market="TWII",
    )
    assert bull_pattern_breakdown["primary_code"] == "APPROACHING_UP_BREAKDOWN"
    assert bull_pattern_breakdown["direction"] is None
    assert breakdown["defense_px"] == 38243.98
    assert breakdown["invalidation_px"] == 35442.41
    parabolic = type("P", (), {"structure_role": "CONFIRMED", "c_follow": "", "state_match": {"primary_code": "PARABOLIC_RUN", "match_status": "confirmed"}})()
    assert launch_allowed(parabolic) is False
    bounce = type("B", (), {"structure_role": "CONFIRMED", "c_follow": "反彈 C 波", "state_match": {"primary_code": "BOTTOM_ABC_BOUNCE", "match_status": "confirmed"}})()
    assert launch_allowed(bounce) is False
    impulse = resolve_single_verdict(
        _abc_res(mode="IMPULSE_BULL", bull_done_abc=None, major_pivots=[("(4)", None)]),
        df,
        {"primary": {"code": "BROKEN_TOP", "direction": "bear", "price_confirmed": True}, "alternatives": [], "elim_rows": []},
        "CHOP_WHIPSAW",
        defense=95.0,
        invalidation=105.0,
        minute_bars=[{"c": 1}],
    )
    assert impulse["primary_code"] == "BROKEN_TOP"
    assert impulse["direction"] == "bear"
