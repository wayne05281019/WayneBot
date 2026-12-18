# -*- coding: utf-8 -*-
"""網頁把情境、板別、估值、微結構合成一份。不把新功能塞進情境終端本體。"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, Optional

from intraday_microstructure import build_micro, compact_micro
from market_board import profile_for
from valuation_river import build_valuation, cached_valuation, compact_valuation, reprice


@dataclass
class TerminalCompositePayload:
    scenario: Dict[str, Any]
    board: Dict[str, Any]
    valuation: Dict[str, Any]
    micro: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "scenario": self.scenario,
            "board": self.board,
            "valuation": self.valuation,
            "micro": self.micro,
            "inference": "滾動推論，非買訊",
        }


def _cap_minutes(scenario: Dict[str, Any]) -> Dict[str, Any]:
    minutes = dict(scenario.get("minutes") or {})
    for key, rows in list(minutes.items()):
        if isinstance(rows, list) and len(rows) > 1500:
            minutes[key] = rows[-1500:]
    scenario = dict(scenario)
    scenario["minutes"] = minutes
    return scenario


def compose(db_path: str, sid: str, scenario: Optional[Dict[str, Any]]) -> TerminalCompositePayload:
    face = _cap_minutes(dict(scenario or {}))
    emerging = bool(face.get("is_emerging"))
    board = dict(face.get("board") or profile_for("興櫃" if emerging else "上市").to_dict())
    try:
        view = build_valuation(db_path, sid, persist=False)
        degree = str(face.get("structure") or face.get("structure_zh") or "")
        view.wave_degree = degree
        valuation = view.to_dict()
    except Exception:
        valuation = {"stock_id": str(sid), "note": "資料不足", "is_etf": False, "wave_degree": ""}
    try:
        ohlc = face.get("observe_ohlc") or {}
        micro = build_micro(
            db_path,
            sid,
            session_day=str(face.get("observe_date") or ""),
            day_low=float(ohlc.get("l") or 0),
            day_high=float(ohlc.get("h") or 0),
            quote={
                "close": ohlc.get("c"),
                "high": ohlc.get("h"),
                "low": ohlc.get("l"),
                "open": ohlc.get("o"),
                "market": "EM" if emerging else "TW",
            },
        ).to_dict()
    except Exception:
        micro = {"stock_id": str(sid)}
    return TerminalCompositePayload(scenario=face, board=board, valuation=valuation, micro=micro)


def stage2_tick_fields(db_path: str, sid: str, tick: Dict[str, Any]) -> Dict[str, Any]:
    """/tick 只用記憶體重算倍數。不寫 sqlite，也不附上整條河流。"""
    out = dict(tick)
    try:
        price = float(tick.get("price") or 0)
    except (TypeError, ValueError):
        price = 0.0
    try:
        view = cached_valuation(db_path, sid)
        if price > 0:
            view = reprice(view, price)
        out["valuation"] = compact_valuation(view)
    except Exception:
        out["valuation"] = {}
    try:
        micro = build_micro(db_path, sid, quote={"close": price, "market": "EM" if tick.get("is_emerging") else "TW"})
        out["micro"] = compact_micro(micro)
    except Exception:
        out["micro"] = {}
    raw = json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) >= 5120:
        out.pop("micro", None)
        raw = json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) >= 5120:
        out.pop("valuation", None)
    return out
