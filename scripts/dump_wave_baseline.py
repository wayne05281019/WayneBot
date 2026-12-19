# -*- coding: utf-8 -*-
"""收盤定格基準。只讀已收日 K，不接記憶體分 K。"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chart_audit import defense_price
from elliott_wave_engine import analyze_wave_structure
from headless_core import align_levels, classify_nonwave, mtf_resonance_label
from kline_hop import load_minute_bars
from scenario_view_model import _structured_subwave
from wave_core_guard import get_effective_volume, load_market_regime_context, naked_k_classify

DB = ROOT / "data" / "wayne_market.db"
OUT = ROOT / "artifacts" / "phase2a2_baseline.json"
AS_OF = "20261217"
SYMBOLS = ("2330", "2317", "2408", "7717", "8046", "1260", "TWII")


def _ymd(value) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())[:8]


def _load(symbol: str) -> pd.DataFrame:
    con = sqlite3.connect(str(DB))
    try:
        if symbol == "TWII":
            frame = pd.read_sql_query(
                "SELECT date, open, high, low, close, volume FROM index_daily "
                "WHERE symbol='TWII' AND close>0 ORDER BY date",
                con,
            )
        elif symbol == "1260":
            frame = pd.read_sql_query(
                "SELECT date, open, high, low, close, volume FROM emerging_quotes "
                "WHERE stock_id='1260' ORDER BY date",
                con,
            )
        else:
            frame = pd.read_sql_query(
                "SELECT date, open, high, low, close, volume FROM daily_quotes "
                "WHERE stock_id=? ORDER BY date",
                con,
                params=(symbol,),
            )
    finally:
        con.close()
    if frame.empty:
        return frame
    frame["date"] = frame["date"].map(_ymd)
    frame = frame[frame["date"] <= AS_OF].tail(400).reset_index(drop=True)
    for col in ("open", "high", "low", "close", "volume"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    return frame.dropna(subset=["close"])


def _events(symbol: str) -> list:
    if symbol in ("TWII", "1260"):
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
        {"stock_id": r[0], "ex_date": _ymd(r[1]), "kind": r[2], "close_before": r[3], "ref_price": r[4], "factor": r[5], "source": r[6]}
        for r in rows
        if _ymd(r[1]) <= AS_OF
    ]


def _bars60(symbol: str) -> list:
    rows = load_minute_bars(symbol, "60", str(DB)) or []
    return [bar for bar in rows if _ymd(bar.get("t")) <= AS_OF]


def _targets(res) -> list:
    out = []
    for key, val in (getattr(res, "targets", None) or {}).items():
        try:
            price = float(val)
        except (TypeError, ValueError):
            continue
        out.append({"price": price, "source": str(key)})
    return out


def _one(symbol: str, regime: dict, headless: bool = False) -> dict:
    frame = _load(symbol)
    market = "EM" if symbol == "1260" else "TWSE"
    row = {
        "symbol": symbol,
        "as_of_date": str(frame["date"].iloc[-1]) if len(frame) else None,
        "bar_count": int(len(frame)),
        "close": float(frame["close"].iloc[-1]) if len(frame) else None,
        "mode": None,
        "direction": None,
        "primary_code": None,
        "pattern_confirmed": None,
        "defense_px": None,
        "invalidation_px": None,
        "targets": [],
        "subwave_summary": None,
        "mtf_resonance": None,
        "conf60_conflict": None,
        "vol_reliable": None,
        "naked_k_tag": None,
        "market_regime_context": regime,
    }
    if frame.empty:
        return row
    vol = get_effective_volume(frame, -1, market_type=market)
    naked = naked_k_classify(frame, -1, market_type=market)
    row["vol_reliable"] = bool(vol.get("vol_reliable"))
    row["naked_k_tag"] = naked.get("code")
    bars = _bars60(symbol)
    events = _events(symbol)
    res = analyze_wave_structure(frame, symbol, symbol, bars60=bars, ex_rights_rows=events)
    cp = getattr(res, "chart_pattern", None)
    step, done = _structured_subwave(getattr(res, "active_sub_pivots", None) or [])
    mode = str(getattr(res, "mode", "") or "")
    side = str(getattr(cp, "side", "") or "")
    if mode in ("IMPULSE_BEAR",) or side == "bear":
        direction = "bear"
    elif mode in ("IMPULSE_BULL", "BOTTOM_ABC_BOUNCE") or side == "bull":
        direction = "bull"
    else:
        direction = None
    defense = defense_price(res)
    lots = float(frame["volume"].iloc[-1]) if symbol == "1260" else None
    nonwave = classify_nonwave(
        frame,
        vol_reliable=bool(vol.get("vol_reliable")),
        emerging_lots=lots,
        emerging=symbol == "1260",
    )
    if nonwave == "LIQUIDITY_FROZEN":
        direction = None
    levels = align_levels(
        float(frame["close"].iloc[-1]),
        defense,
        getattr(res, "invalidation_price", None),
        bull=direction != "bear",
    )
    conflict = {
        "bull": bool(getattr(res, "conf60_conflict_bull", False)),
        "bear": bool(getattr(res, "conf60_conflict_bear", False)),
        "any": bool(getattr(res, "conf60_conflict", False)),
    }
    resonance = mtf_resonance_label(direction, getattr(res, "mtf_60_dir", None), bars_present=bool(bars))
    row.update({
        "mode": getattr(res, "mode", None),
        "direction": direction,
        "primary_code": "LIQUIDITY_FROZEN" if nonwave == "LIQUIDITY_FROZEN" else (getattr(cp, "code", None) or getattr(res, "mode", None)),
        "pattern_confirmed": bool(getattr(cp, "confirmed", False)) if cp is not None else None,
        "defense_px": levels.get("defense_px"),
        "invalidation_px": levels.get("invalidation_px"),
        "targets": _targets(res),
        "subwave_summary": {
            "progress": step or None,
            "done": done,
            "node_count": len(getattr(res, "active_sub_pivots", None) or []),
        },
        "mtf_resonance": resonance,
        "conf60_conflict": conflict,
        "nonwave_state": nonwave,
    })
    from headless_core import attach_headless

    market_code = "TWII" if symbol == "TWII" else market
    attach_headless(
        res, frame, minute_bars=bars, market=market_code,
        disposition=False, emerging_lots=lots, ex_rights_rows=events,
    )
    if True:
        verdict = getattr(res, "single_verdict", {}) or {}
        contract = getattr(res, "level_contract", {}) or {}
        matched = getattr(res, "state_match", {}) or {}
        targets = row["targets"]
        row["level_contract"] = contract
        row["defense_px"] = contract.get("defense_px", contract.get("defense_level"))
        row["invalidation_px"] = contract.get("invalidation_px", contract.get("invalidation_level"))
        row["nonwave_state"] = getattr(res, "nonwave_state", None)
        row["primary_code"] = matched.get("primary_code") or row["primary_code"]
        row["direction"] = matched.get("direction")
        row["mtf_resonance"] = matched.get("mtf_resonance")
        row["mtf_reason"] = matched.get("mtf_reason")
        row["alternatives"] = matched.get("alternatives") or []
        row["elim_rows"] = matched.get("elim_rows") or []
        row["in_fill_window"] = bool(verdict.get("in_fill_window"))
        row["dual_basis"] = verdict.get("dual_basis") or {}
        row["structure_role"] = getattr(res, "structure_role", None)
        row["negative_target"] = any(float(t["price"]) <= 0 for t in targets)
        pack = getattr(res, "fib_pack", {}) or {}
        hidden = ((pack.get("extension") or {}).get("linear_target") or {})
        row["negative_projection"] = any(float(v) <= 0 for v in hidden.values())
    return row


def main() -> None:
    phase2b = len(sys.argv) > 1 and sys.argv[1] == "phase2b"
    regime = load_market_regime_context(str(DB))
    payload = {
        "as_of_cap": AS_OF,
        "frozen": "daily_close",
        "symbols": [_one(s, regime, headless=phase2b) for s in SYMBOLS],
    }
    out = ROOT / "artifacts" / "phase2b_snapshot.json" if phase2b else OUT
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
