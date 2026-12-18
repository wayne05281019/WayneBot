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


def _tick(px: float) -> float:
    px = float(px)
    if px <= 0:
        return 0.0
    return float(round_tw_tick(px))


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
) -> Dict[str, Any]:
    """等幅／延伸。預設到 1.618；帶量站上 1.618 且無背離才解鎖 2.000／2.618。3.618 只進 hidden。"""
    a, b = float(start), float(end)
    span = b - a
    use_log = abs(span) / max(abs(a), 1e-9) >= LOG_MOVE
    ratios = list(EXTENSION) + (list(EXTENSION_UNLOCK) if unlocked else [])
    linear: Dict[str, float] = {}
    log_map: Dict[str, float] = {}
    for r in ratios:
        raw = b + span * r if bull else b - abs(span) * r
        px = _tick(raw)
        if not bull and px <= 0:
            continue
        if px > 0:
            linear[f"{r:.3f}"] = px
        if use_log and a > 0 and b > 0:
            log_raw = math.exp(math.log(b) + (math.log(b) - math.log(a)) * r) if bull else math.exp(math.log(b) - abs(math.log(b) - math.log(a)) * r)
            log_px = _tick(log_raw)
            if log_px > 0:
                log_map[f"{r:.3f}"] = log_px
    hidden: Dict[str, float] = {}
    for r in EXTENSION_HIDDEN:
        raw = b + span * r if bull else b - abs(span) * r
        px = _tick(raw)
        if px > 0:
            hidden[f"{r:.3f}"] = px
    return {"linear_target": linear, "log_target": log_map if use_log else {}, "hidden": hidden, "log_active": use_log}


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
