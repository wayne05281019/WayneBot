# -*- coding: utf-8 -*-
"""跨卡風控。只讀已算好的卡與快取，不重跑波浪圖。"""
from __future__ import annotations

from typing import Any, Dict, Optional


def build_cross_card_risk_state(
    card: Optional[Dict[str, Any]],
    *,
    exit_snap: Optional[Dict[str, Any]] = None,
    scenario_audit: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """四道警戒。情境圖只吃呼叫端已讀到的稽核，不准在這裡重繪。"""
    card = card if isinstance(card, dict) else {}
    alerts = []
    try:
        pct = abs(float(card.get("change_pct") or 0))
    except (TypeError, ValueError):
        pct = 0.0
    sell = str(card.get("sell_action") or "")
    if pct > 5 and "減碼" in sell and not str(card.get("ex_gap_label") or "").strip():
        alerts.append("gap_cut")
    stance = str(card.get("stance") or "")
    kind = str(card.get("stance_kind") or "")
    if kind in ("avoid", "cut") or "降溫" in stance:
        alerts.append("cool")
    action = str((exit_snap or {}).get("action") or "")
    if action in ("must_exit", "exit_tighten"):
        alerts.append("exit")
    blob = " ".join(
        str((scenario_audit or {}).get(k) or "")
        for k in ("level", "gate", "label", "status")
    )
    if "L1" in blob or "破失效" in blob:
        alerts.append("scenario_l1")
    elif "L2" in blob or "破原防守" in blob:
        alerts.append("scenario_l2")
    return {"alerts": alerts, "hot": bool(alerts)}
