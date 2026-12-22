"""統一測距。回撤、第4浪、擴張平台、等幅延伸、對數座標、共振區都從這裡出。

價位一律先 round_tw_tick。既有 elliott `_w5_targets` 的數字不在這裡重調。
"""
from __future__ import annotations

import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from wave_price_basis import round_tw_tick

RETRACE = (0.382, 0.500, 0.618, 0.707, 0.786)
W4_RETRACE = (0.236, 0.382, 0.500)
FLAT_B = (1.05, 1.382)
EXTENSION = (0.618, 1.000, 1.272, 1.618)
EXTENSION_UNLOCK = (2.000, 2.618)
EXTENSION_HIDDEN = (3.618,)
LOG_MOVE = 0.40


def _tick(px: float, market: str = "") -> float:
    px = float(px)
    if px <= 0:
        return 0.0
    return float(round_tw_tick(px, market=market))


def band_pct(price: float, atr14: Optional[float]) -> float:
    """共振容許帶：min(2%, max(0.8%, 0.5×ATR14/價))。"""
    px = abs(float(price) or 0.0)
    if px <= 0 or atr14 is None or atr14 <= 0:
        return 0.008
    return min(0.02, max(0.008, 0.5 * float(atr14) / px))


def retrace_levels(start: float, end: float, *, kind: str = "retrace") -> Dict[str, float]:
    """從 end 往 start 回撤。kind=w4 只用 0.236/0.382/0.500。"""
    a, b = float(start), float(end)
    span = b - a
    ratios = W4_RETRACE if kind == "w4" else RETRACE
    out: Dict[str, float] = {}
    for r in ratios:
        px = _tick(b - span * r)
        if px > 0:
            out[f"{r:.3f}"] = px
    return out


def retrace_levels_market(start: float, end: float, *, kind: str = "retrace", market: str = "") -> Dict[str, float]:
    a, b = float(start), float(end)
    span = b - a
    ratios = W4_RETRACE if kind == "w4" else RETRACE
    out: Dict[str, float] = {}
    for r in ratios:
        px = _tick(b - span * r, market)
        if px > 0:
            out[f"{r:.3f}"] = px
    return out


def filter_w4_overlap(levels: Dict[str, float], wave1_extreme: Optional[float], *, bull: bool) -> Dict[str, float]:
    """第4浪回撤不得與第1浪重疊。多頭第4低不得低於第1高；空頭相反。"""
    if wave1_extreme is None:
        return dict(levels)
    edge = float(wave1_extreme)
    kept: Dict[str, float] = {}
    for k, px in levels.items():
        if bull and px < edge:
            continue
        if not bull and px > edge:
            continue
        kept[k] = px
    return kept


def flat_b_band(a_extreme: float, b_start: float) -> Tuple[float, float]:
    """擴張平台 B 的監控帶 1.05–1.382 倍 A 段。"""
    span = abs(float(a_extreme) - float(b_start))
    lo = _tick(float(b_start) + span * FLAT_B[0])
    hi = _tick(float(b_start) + span * FLAT_B[1])
    if lo > hi:
        lo, hi = hi, lo
    return lo, hi


def measured_targets(
    start: float,
    end: float,
    *,
    bull: bool,
    unlocked: bool = False,
    anchor: Optional[float] = None,
    market: str = "",
    cap_span: Optional[float] = None,
    ratios: Optional[Sequence[float]] = None,
) -> Dict[str, Any]:
    """等幅／延伸。對數式固定為 anchor × (leg_end／leg_start) ** ratio。

    預設到 1.618；帶量站上 1.618 且無背離才解鎖 2.000／2.618。3.618 只進 hidden。
    cap_span：W5／空5 在 W3 短於 W1 時，延伸幅度不得超過 W3 腿長。
    """
    a, b = float(start), float(end)
    span = b - a
    base = float(anchor) if anchor is not None else b
    use_log = abs(span) / max(abs(a), 1e-9) >= LOG_MOVE
    ratios = list(ratios) if ratios is not None else list(EXTENSION) + (list(EXTENSION_UNLOCK) if unlocked else [])
    linear: Dict[str, float] = {}
    log_map: Dict[str, float] = {}
    ratio_used = abs(b / a) if a > 0 and b > 0 else None

    def _cap(raw: float) -> float:
        if cap_span is None or cap_span <= 0:
            return raw
        if bull:
            return min(raw, base + float(cap_span))
        return max(raw, base - float(cap_span))

    for r in ratios:
        raw = base + abs(span) * r if bull else base - abs(span) * r
        raw = _cap(raw)
        px = _tick(raw, market)
        if px <= 0:
            continue
        linear[f"{r:.3f}"] = px
        if use_log and ratio_used and base > 0:
            # 多頭 leg_end>leg_start；空頭 leg_end<leg_start。結果必須維持正價。
            log_raw = base * (ratio_used ** r) if bull else base * ((b / a) ** r)
            log_raw = _cap(log_raw)
            log_px = _tick(log_raw, market)
            if log_px > 0:
                log_map[f"{r:.3f}"] = log_px
    hidden: Dict[str, float] = {}
    for r in EXTENSION_HIDDEN:
        raw = _cap(base + abs(span) * r if bull else base - abs(span) * r)
        px = _tick(raw, market)
        if px > 0:
            hidden[f"{r:.3f}"] = px
    return {
        "linear_target": linear,
        "log_target": log_map if use_log else {},
        "hidden": hidden,
        "log_active": use_log,
        "leg_start": a,
        "leg_end": b,
        "anchor": base,
    }


def target_status(direction: Any, close: Any, target: Any) -> str:
    """多方目標收盤 >= 目標才算達標；空方目標收盤 <= 目標才算達標。方向取目標自身那條腿，不取主判。"""
    try:
        px, tgt = float(close), float(target)
    except (TypeError, ValueError):
        return "open"
    if px <= 0 or tgt <= 0:
        return "open"
    if str(direction or "") == "bear":
        return "reached" if px <= tgt else "open"
    return "reached" if px >= tgt else "open"


def target_direction(row: Dict[str, Any]) -> Optional[str]:
    """目標列自身方向：先看 direction 欄，沒有就看測距腿起訖。"""
    side = str((row or {}).get("direction") or "")
    if side in ("bull", "bear"):
        return side
    try:
        start, end = float(row.get("wave_start_px")), float(row.get("wave_end_px"))
    except (TypeError, ValueError):
        return None
    if start == end:
        return None
    return "bull" if end > start else "bear"


def fib_projection_engine(
    leg_start: float,
    leg_end: float,
    *,
    anchor: float,
    bull: bool,
    trigger_px: float,
    invalidation_px: Optional[float],
    market: str = "",
    unlocked: bool = False,
    method_family: str = "extension",
    w1_span: Optional[float] = None,
    w3_span: Optional[float] = None,
    w5_passed_w3: bool = True,
) -> List[Dict[str, Any]]:
    """levels.targets 與 thumbnail 測距的唯一出口。"""
    cap = None
    ratios_force = None
    if w1_span and w3_span and w3_span < w1_span:
        cap = float(w3_span)
    if method_family == "w5_equal" and w5_passed_w3:
        ratios_force = (0.618, 1.000)
    elif method_family == "w5_equal" and not w5_passed_w3:
        # 未過第 3 浪：腿就是 (0→3)，比例 0.382／0.618，不再拿 |W3−W1| 另算一條。
        ratios_force = (0.382, 0.618)
        cap = None
    pack = measured_targets(
        leg_start, leg_end, bull=bull, unlocked=unlocked, anchor=anchor, market=market, cap_span=cap,
        ratios=ratios_force,
    )
    rows = []
    linear_map = pack.get("linear_target") or {}
    log_map = pack.get("log_target") or {}
    if ratios_force:
        items = [(f"{r:.3f}", linear_map[f"{r:.3f}"]) for r in ratios_force if f"{r:.3f}" in linear_map]
    else:
        items = list(linear_map.items())
    for name, lin in items:
        try:
            ratio = float(name)
        except ValueError:
            ratio = None
        target = _tick(lin, market)
        if target <= 0:
            continue
        reached = target_status("bull" if bull else "bear", trigger_px, target) == "reached"
        rr = None
        if not reached and invalidation_px and trigger_px and abs(float(trigger_px) - float(invalidation_px)) > 1e-9:
            risk = abs(float(trigger_px) - float(invalidation_px))
            reward = (target - float(trigger_px)) if bull else (float(trigger_px) - target)
            rr = None if reward <= 0 or risk <= 0 else round(reward / risk, 4)
        rows.append({
            "trigger_px": _tick(trigger_px, market),
            "anchor_px": _tick(anchor, market),
            "method_family": method_family,
            "ratio": ratio,
            "linear_target": target,
            "log_target": log_map.get(name),
            "target_px": target,
            "invalidation_px": None if invalidation_px is None else _tick(invalidation_px, market),
            "rr_ratio": rr,
            "status": "reached" if reached else "open",
            "direction": "bull" if bull else "bear",
            "wave_start_px": float(leg_start),
            "wave_end_px": float(leg_end),
        })
    return rows


def confluence_clusters(
    marks: Sequence[Dict[str, Any]],
    price: float,
    atr14: Optional[float],
) -> List[Dict[str, Any]]:
    """同源去重：同一組高低錨＋同一家族只算一次。至少兩個家族或兩組錨點才標多重共振。"""
    px = float(price)
    tol = band_pct(px, atr14) * px
    rows = []
    for m in marks:
        try:
            level = float(m["price"])
        except (KeyError, TypeError, ValueError):
            continue
        if level <= 0:
            continue
        rows.append({
            "price": level,
            "family": str(m.get("family") or ""),
            "anchor": str(m.get("anchor") or ""),
            "name": str(m.get("name") or m.get("family") or ""),
        })
    rows.sort(key=lambda r: r["price"])
    clusters: List[Dict[str, Any]] = []
    for row in rows:
        if clusters and abs(row["price"] - clusters[-1]["zone_mid"]) <= tol:
            bucket = clusters[-1]
        else:
            bucket = {"members": [], "zone_mid": row["price"]}
            clusters.append(bucket)
        key = (row["family"], row["anchor"])
        if any((m["family"], m["anchor"]) == key for m in bucket["members"]):
            continue
        bucket["members"].append(row)
        prices = [m["price"] for m in bucket["members"]]
        bucket["zone_mid"] = sum(prices) / len(prices)
        bucket["zone_low"] = min(prices)
        bucket["zone_high"] = max(prices)
    out = []
    for bucket in clusters:
        families = {m["family"] for m in bucket["members"]}
        anchors = {m["anchor"] for m in bucket["members"]}
        multi = len(families) >= 2 or len(anchors) >= 2
        out.append({
            "zone_low": _tick(bucket["zone_low"]),
            "zone_high": _tick(bucket["zone_high"]),
            "sources": [m["name"] for m in bucket["members"]],
            "families": sorted(families),
            "multi": multi and len(bucket["members"]) >= 2,
        })
    return out


def conservative_rr(
    close: float,
    zone_low: float,
    zone_high: float,
    invalidation: float,
    *,
    bull: bool,
) -> Optional[float]:
    """多方用區間下緣、空方用區間上緣。目標已穿價或分母 <= 0 回 None。"""
    px = float(close)
    risk = (px - float(invalidation)) if bull else (float(invalidation) - px)
    if risk <= 0:
        return None
    reward = (float(zone_low) - px) if bull else (px - float(zone_high))
    if reward <= 0:
        return None
    return reward / risk
