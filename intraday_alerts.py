# -*- coding: utf-8 -*-
"""盤中高確定性警報與選股快照疊加。純規則、不喊買賣、不編造勝率。"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence

HINT_ONLY = "hint_only"
DEFENSE_BREACH = "DEFENSE_BREACH"
LEADER_DIVERGENCE = "LEADER_DIVERGENCE"
LARGE_ORDER_DISTRIBUTION = "LARGE_ORDER_DISTRIBUTION"
BREAKOUT_VOLUME_CONFIRM = "BREAKOUT_VOLUME_CONFIRM"
GAP_UP_ABORT = "GAP_UP_ABORT"
PULLBACK_ZONE_TOUCH = "PULLBACK_ZONE_TOUCH"
WAVE5_SATISFACTION_ZONE = "WAVE5_SATISFACTION_ZONE"
GAP_ABORT_PCT = 5.0
U_VOL_RATIO_OK = 1.0
LEADER_WEAK_PCT = -1.5
LEADER_LEAD_GAP_PCT = 1.0
WAVE5_ZONE_LO = 0.85
WAVE5_ZONE_HI = 0.90


def _num(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None


def _pct(px: Optional[float], ref: Optional[float]) -> Optional[float]:
    if px is None or ref is None or ref == 0:
        return None
    return round((float(px) / float(ref) - 1.0) * 100.0, 2)


def _sid(row: Dict[str, Any]) -> str:
    return str(row.get("symbol") or "").strip().upper()


def _clock_hm(now_hm: Any) -> Optional[int]:
    if now_hm is None:
        return None
    if isinstance(now_hm, (int, float)):
        return int(now_hm)
    text = str(now_hm).strip().replace(":", "")
    if len(text) >= 4 and text[:4].isdigit():
        return int(text[:2]) * 60 + int(text[2:4])
    return None


def _after_ten(now_hm: Any) -> bool:
    hm = _clock_hm(now_hm)
    return hm is not None and hm >= 10 * 60


def evaluate_defense_breach(row: Dict[str, Any], *, now_hm: Any = None) -> Optional[Dict[str, Any]]:
    px = _num(row.get("price") if row.get("price") is not None else row.get("close"))
    defense = _num(row.get("defense_px") if row.get("defense_px") is not None else row.get("defense"))
    if px is None or defense is None or px >= defense:
        return None
    confirmed = _after_ten(now_hm)
    return {
        "code": DEFENSE_BREACH,
        "symbol": _sid(row),
        "gate": HINT_ONLY,
        "confirmed_after_1000": confirmed,
        "price": px,
        "defense_px": defense,
        "note": "10:00 後破防僅作提示，不是買賣訊號" if confirmed else "盤中跌破短線防守價，待 10:00 後確認",
    }


def evaluate_leader_divergence(row: Dict[str, Any], leader: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    lead = leader or row.get("leader") or {}
    if not isinstance(lead, dict) or not lead:
        return None
    px = _num(row.get("price") if row.get("price") is not None else row.get("close"))
    prev = _num(row.get("yesterday_close") or row.get("prev_close"))
    lead_px = _num(lead.get("price") if lead.get("price") is not None else lead.get("close")
                   or row.get("leader_price"))
    lead_prev = _num(lead.get("yesterday_close") or lead.get("prev_close"))
    lead_def = _num(
        lead.get("defense_px") if lead.get("defense_px") is not None else lead.get("defense")
        or row.get("leader_defense_px")
    )
    if lead_px is not None and lead_def is not None and lead_px < lead_def:
        return {
            "code": LEADER_DIVERGENCE,
            "symbol": _sid(row),
            "leader": str(lead.get("symbol") or row.get("leader_symbol") or ""),
            "gate": HINT_ONLY,
            "leader_price": lead_px,
            "leader_defense_px": lead_def,
            "leader_defense_breach": True,
            "own_chg_pct": _pct(px, prev),
            "leader_chg_pct": _pct(lead_px, lead_prev),
            "note": "同鏈龍頭跌破短線防守價，僅提示照妖鏡，不是買賣訊號",
        }
    own = _pct(px, prev)
    lead_chg = _pct(lead_px, lead_prev)
    if own is None or lead_chg is None:
        return None
    weak = lead_chg <= LEADER_WEAK_PCT
    diverge = (own - lead_chg) >= LEADER_LEAD_GAP_PCT and lead_chg < 0
    if not (weak or diverge):
        return None
    return {
        "code": LEADER_DIVERGENCE,
        "symbol": _sid(row),
        "leader": str(lead.get("symbol") or ""),
        "gate": HINT_ONLY,
        "own_chg_pct": own,
        "leader_chg_pct": lead_chg,
        "note": "同鏈龍頭翻弱或大幅領跌，僅提示背離",
    }


def evaluate_pullback_zone_touch(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    px = _num(row.get("price") if row.get("price") is not None else row.get("close"))
    lo = _num(row.get("pullback_low") if row.get("pullback_low") is not None else row.get("retest_low"))
    hi = _num(row.get("pullback_high") if row.get("pullback_high") is not None else row.get("retest_high"))
    defense = _num(row.get("defense_px") if row.get("defense_px") is not None else row.get("defense"))
    if px is None or lo is None or hi is None or hi < lo:
        return None
    if not (lo <= px <= hi):
        return None
    if defense is not None and px < defense:
        return None
    return {
        "code": PULLBACK_ZONE_TOUCH,
        "symbol": _sid(row),
        "gate": HINT_ONLY,
        "price": px,
        "pullback_low": lo,
        "pullback_high": hi,
        "defense_px": defense,
        "note": "現價回落到左側回測觀察帶且未破短線防守，僅提示結構，不是買賣訊號",
    }


def evaluate_wave5_satisfaction_zone(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    px = _num(row.get("price") if row.get("price") is not None else row.get("close"))
    lo = _num(row.get("wave5_zone_low") or row.get("fish_zone_low"))
    hi = _num(row.get("wave5_zone_high") or row.get("fish_zone_high"))
    target = _num(row.get("wave5_target_px") or row.get("target_px") or row.get("wave5_target"))
    start = _num(row.get("wave5_start_px") or row.get("impulse_start_px"))
    if lo is None and hi is None and target is not None:
        if start is not None:
            span = target - start
            lo = start + span * WAVE5_ZONE_LO
            hi = start + span * WAVE5_ZONE_HI
        else:
            lo = target * WAVE5_ZONE_LO
            hi = target * WAVE5_ZONE_HI
    if px is None or lo is None or hi is None or hi < lo:
        return None
    if not (lo <= px <= hi):
        return None
    wave = str(row.get("wave") or row.get("wave_label") or row.get("impulse_wave") or "").strip()
    is_w5 = bool(row.get("is_wave5")) or wave.upper() in {"5", "W5", "第5", "第5小波"}
    phase = str(row.get("phase") or row.get("wave_phase") or "").strip().upper()
    high20 = _num(row.get("high_20d") if row.get("high_20d") is not None else row.get("high20"))
    session_high = _num(row.get("high") if row.get("high") is not None else row.get("session_high"))
    peak = session_high if session_high is not None else px
    phase_c_hold = phase in {"C", "STAGE_C"} and high20 is not None and peak >= high20
    if not (is_w5 or phase_c_hold):
        return None
    return {
        "code": WAVE5_SATISFACTION_ZONE,
        "symbol": _sid(row),
        "gate": HINT_ONLY,
        "price": px,
        "zone_low": lo,
        "zone_high": hi,
        "takeover_primary_glow": True,
        "phase_c_hold": bool(phase_c_hold),
        "note": "現價踏入魚身滿足帶下緣，僅提示結構，不是買賣訊號",
    }


def evaluate_large_order_distribution(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    high = _num(row.get("high") or row.get("session_high"))
    px = _num(row.get("price") if row.get("price") is not None else row.get("close"))
    vol_ratio = _num(row.get("u_est_vol_ratio") or row.get("vol_ratio"))
    lo = row.get("large_order") if isinstance(row.get("large_order"), dict) else {}
    buy_amt = _num(row.get("large_buy_amt") or lo.get("buy_amt") or lo.get("buy_amt_twd"))
    sell_amt = _num(row.get("large_sell_amt") or lo.get("sell_amt") or lo.get("sell_amt_twd"))
    net = None if buy_amt is None or sell_amt is None else buy_amt - sell_amt
    near_high = high is not None and px is not None and high > 0 and px >= high * 0.985
    heavy = vol_ratio is not None and vol_ratio >= 1.5
    dumping = net is not None and net < 0
    if not (near_high and heavy and dumping):
        return None
    return {
        "code": LARGE_ORDER_DISTRIBUTION,
        "symbol": _sid(row),
        "gate": HINT_ONLY,
        "net_large_amt": net,
        "u_est_vol_ratio": vol_ratio,
        "note": "高檔爆量且百萬大單淨賣轉負，不是賣出指令",
    }


def evaluate_breakout_volume_confirm(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    px = _num(row.get("price") if row.get("price") is not None else row.get("close"))
    confirm = _num(row.get("confirm_px") if row.get("confirm_px") is not None else row.get("confirm"))
    vol_ratio = _num(row.get("u_est_vol_ratio") or row.get("vol_ratio"))
    if px is None or confirm is None or px <= confirm:
        return None
    if vol_ratio is None or vol_ratio < U_VOL_RATIO_OK:
        return None
    return {
        "code": BREAKOUT_VOLUME_CONFIRM,
        "symbol": _sid(row),
        "gate": HINT_ONLY,
        "price": px,
        "confirm_px": confirm,
        "u_est_vol_ratio": vol_ratio,
        "note": "站上確認價且 U 型預估量比達標，不是買進指令",
    }


def evaluate_gap_up_abort(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    px = _num(row.get("open") if row.get("open") is not None else row.get("price") or row.get("close"))
    prev = _num(row.get("yesterday_close") or row.get("prev_close"))
    gap = _pct(px, prev)
    if gap is None or gap < GAP_ABORT_PCT:
        return None
    return {
        "code": GAP_UP_ABORT,
        "symbol": _sid(row),
        "gate": HINT_ONLY,
        "gap_pct": gap,
        "note": "開盤跳空達 +5% 以上，提醒放棄追高，不是賣出指令",
    }


_EVALUATORS = (
    evaluate_defense_breach,
    evaluate_leader_divergence,
    evaluate_large_order_distribution,
    evaluate_breakout_volume_confirm,
    evaluate_gap_up_abort,
    evaluate_pullback_zone_touch,
    evaluate_wave5_satisfaction_zone,
)


def evaluate_alerts(row: Dict[str, Any], *, now_hm: Any = None,
                    leader: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """高確定性警報。輸出結構化列表，gate 一律 hint_only，不附勝率。"""
    payload = dict(row)
    if leader:
        payload["leader"] = leader
    out: List[Dict[str, Any]] = []
    for fn in _EVALUATORS:
        hit = fn(payload, now_hm=now_hm) if fn is evaluate_defense_breach else fn(payload)
        if hit:
            out.append(hit)
    return out


def u_est_vol_ratio(session_volume: Optional[float], typical_volume: Optional[float],
                    now_hm: Any, session_end_hm: int = 810) -> Optional[float]:
    """U 型時間加權預估量比：以已過分鐘佔全日權重放大今日量，再比典型日量。"""
    vol = _num(session_volume)
    typical = _num(typical_volume)
    hm = _clock_hm(now_hm)
    if vol is None or typical is None or typical <= 0 or hm is None:
        return None
    start = 9 * 60
    elapsed = max(1, min(session_end_hm, hm) - start)
    span = max(1, session_end_hm - start)
    weight = elapsed / float(span)
    # 開盤／尾盤權重較高的淺 U：兩端 1.15、中段 0.85，再正規化到已過區間。
    u = 0.85 + 0.30 * abs((elapsed / float(span)) - 0.5) * 2.0
    est = vol / max(0.05, weight * u)
    return round(est / typical, 3)


def overlay_scanner_rows(rows: Sequence[Dict[str, Any]], snapshots: Optional[Dict[str, Any]],
                         *, now_hm: Any = None, session_open: bool = True) -> List[Dict[str, Any]]:
    """3 路快照疊加現價／距確認／距防守／U 型量比／跳空放棄。缺快照或非開市保留官盤價。"""
    snaps = snapshots if isinstance(snapshots, dict) else {}
    out: List[Dict[str, Any]] = []
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        row = dict(raw)
        sid = _sid(row)
        official = _num(row.get("price") if row.get("price") is not None else row.get("close") or row.get("official_close"))
        snap = snaps.get(sid) if session_open else None
        live = None
        if isinstance(snap, dict):
            live = _num(snap.get("close") if snap.get("close") is not None else snap.get("price"))
            if live is not None:
                row["price"] = live
                row["close"] = live
                row["price_source"] = "fugle_snapshot"
                if snap.get("open") is not None:
                    row["open"] = snap.get("open")
                if snap.get("high") is not None:
                    row["high"] = snap.get("high")
                if snap.get("volume") is not None:
                    row["volume"] = snap.get("volume")
                if snap.get("yesterday_close") is not None:
                    row["yesterday_close"] = snap.get("yesterday_close")
            typical = _num(row.get("typical_volume") or row.get("avg_volume"))
            row["u_est_vol_ratio"] = u_est_vol_ratio(
                _num(snap.get("volume") if snap.get("volume") is not None else row.get("volume")),
                typical, now_hm)
        else:
            if official is not None:
                row.setdefault("price", official)
                row.setdefault("close", official)
            row["price_source"] = row.get("price_source") or "official"
            row["u_est_vol_ratio"] = row.get("u_est_vol_ratio")
        px = _num(row.get("price") if row.get("price") is not None else row.get("close"))
        confirm = _num(row.get("confirm_px") if row.get("confirm_px") is not None else row.get("confirm"))
        defense = _num(row.get("defense_px") if row.get("defense_px") is not None else row.get("defense"))
        row["dist_confirm_pct"] = _pct(px, confirm)
        row["dist_defense_pct"] = _pct(px, defense)
        gap = evaluate_gap_up_abort(row)
        row["gap_abort"] = bool(gap)
        out.append(row)
    return out


def assemble_daily_brief(*, phase: str, dual_lamp: Optional[Dict[str, Any]] = None,
                         heatmap_leaders: Optional[Sequence[Any]] = None,
                         watch_defense: Optional[Sequence[Dict[str, Any]]] = None,
                         alerts: Optional[Iterable[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """盤前／盤後一頁簡報純資料組裝。不含買賣訊號與勝率。"""
    stamp = "pre" if str(phase).lower() in {"pre", "premarket", "before"} else "post"
    lamps = dict(dual_lamp or {})
    leaders = list(heatmap_leaders or [])[:8]
    watches = []
    for row in watch_defense or []:
        if not isinstance(row, dict):
            continue
        watches.append({
            "symbol": _sid(row),
            "price": _num(row.get("price") if row.get("price") is not None else row.get("close")),
            "defense_px": _num(row.get("defense_px") if row.get("defense_px") is not None else row.get("defense")),
            "dist_defense_pct": row.get("dist_defense_pct") if row.get("dist_defense_pct") is not None
            else _pct(
                _num(row.get("price") if row.get("price") is not None else row.get("close")),
                _num(row.get("defense_px") if row.get("defense_px") is not None else row.get("defense")),
            ),
        })
    extra_keys = (
        "takeover_primary_glow", "leader_defense_px", "leader_defense_breach",
        "u_est_vol_ratio", "confirmed_after_1000",
    )
    codes = []
    for item in alerts or []:
        if isinstance(item, dict) and item.get("code"):
            row = {
                "code": item.get("code"),
                "symbol": item.get("symbol"),
                "gate": item.get("gate") or HINT_ONLY,
                "note": item.get("note"),
            }
            for key in extra_keys:
                if key in item:
                    row[key] = item.get(key)
            codes.append(row)
    return {
        "phase": stamp,
        "dual_lamp": lamps,
        "heatmap_leaders": leaders,
        "watch_defense": watches,
        "alerts": codes,
        "score_note": "警報是結構提示，不是勝率、不是買賣訊號",
    }
