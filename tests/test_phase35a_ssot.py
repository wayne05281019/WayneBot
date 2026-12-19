# -*- coding: utf-8 -*-
"""Phase 3.5A：單一真相、點時前復權、共振語意、防抖與即時破防。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd
import pytest

from elliott_wave_engine import analyze_wave_structure
from headless_core import attach_headless
from single_verdict import apply_hysteresis, mtf_decision
from wave_price_basis import build_pit_adjusted_ohlc, structure_frame

DB = Path("/workspace/data/wayne_market.db")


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


def _verdict(symbol: str):
    frame = _load(symbol)
    events = [e for e in _events(symbol) if e["ex_date"] <= "20261217"]
    market = "EM" if symbol == "1260" else ("TWII" if symbol == "TWII" else "TWSE")
    lots = float(frame["volume"].iloc[-1]) if symbol == "1260" else None
    res = analyze_wave_structure(frame, symbol, symbol, bars60=None, ex_rights_rows=events)
    attach_headless(res, frame, minute_bars=[{"t": "202612171000", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}] * 40, market=market, emerging_lots=lots, ex_rights_rows=events)
    return res.single_verdict


@pytest.mark.skipif(not DB.exists(), reason="no quote db")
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
    if symbol == "2330" and verdict["primary_code"] in ("BOTTOM_ABC_BOUNCE", "IMPULSE_BULL"):
        codes = [alt.get("code") for alt in verdict["alternatives"]]
        assert "HS_TOP" in codes or verdict["raw_primary"] != "HS_TOP"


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


@pytest.mark.skipif(not DB.exists(), reason="no quote db")
def test_frozen_and_neutral_names_are_not_aligned():
    frozen = _verdict("1260")
    assert frozen["primary_code"] == "LIQUIDITY_FROZEN"
    assert frozen["direction"] is None
    assert frozen["mtf_resonance"] == "unavailable"
    twii = _verdict("TWII")
    if twii["direction"] in (None, "both"):
        assert twii["mtf_resonance"] is None
    tri = _verdict("2408")
    if tri["direction"] in (None, "both"):
        assert tri["mtf_resonance"] is None
