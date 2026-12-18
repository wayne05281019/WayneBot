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


def _targets(res) -> list:
    out = []
    for key, val in (getattr(res, "targets", None) or {}).items():
        try:
            price = float(val)
        except (TypeError, ValueError):
            continue
        out.append({"price": price, "source": str(key)})
    return out


def _one(symbol: str, regime: dict) -> dict:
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
    res = analyze_wave_structure(frame, symbol, symbol, bars60=None)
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
    conflict = {
        "bull": bool(getattr(res, "conf60_conflict_bull", False)),
        "bear": bool(getattr(res, "conf60_conflict_bear", False)),
        "any": bool(getattr(res, "conf60_conflict", False)),
    }
    row.update({
        "mode": getattr(res, "mode", None),
        "direction": direction,
        "primary_code": getattr(cp, "code", None) or getattr(res, "mode", None),
        "pattern_confirmed": bool(getattr(cp, "confirmed", False)) if cp is not None else None,
        "defense_px": defense or None,
        "invalidation_px": getattr(res, "invalidation_price", None),
        "targets": _targets(res),
        "subwave_summary": {
            "progress": step or None,
            "done": done,
            "node_count": len(getattr(res, "active_sub_pivots", None) or []),
        },
        "mtf_resonance": getattr(res, "mtf_60_dir", None) or None,
        "conf60_conflict": conflict,
    })
    return row


def main() -> None:
    regime = load_market_regime_context(str(DB))
    payload = {"as_of_cap": AS_OF, "frozen": "daily_close", "symbols": [_one(s, regime) for s in SYMBOLS]}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(OUT)


if __name__ == "__main__":
    main()
