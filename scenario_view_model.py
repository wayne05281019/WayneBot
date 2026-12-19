# -*- coding: utf-8 -*-
"""情境預估唯一只讀視圖。波浪算完、下筆之前組好，圖與說明只讀這一份。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple


@dataclass(frozen=True)
class ScriptPath:
    name: str
    probability: int
    trigger: str
    prices: str
    discipline: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "probability": int(self.probability),
            "trigger": self.trigger,
            "prices": self.prices,
            "discipline": self.discipline,
        }


@dataclass(frozen=True)
class ScenarioViewModel:
    industry_line: str
    market_zh: str
    official_industry: str
    fine_chain: str
    primary_theme: str
    cause: str
    scripts: Tuple[ScriptPath, ...]
    entry: str
    period: str
    defense: Optional[float]
    invalidation: Optional[float]
    prev_close: float
    last_close: float
    change_pts: float
    change_pct: float
    sub_tf: str
    bars_n: int
    risk_hot: bool
    risk_alerts: Tuple[str, ...] = field(default_factory=tuple)
    structure_code: str = ""
    midway_plan: str = ""
    subwave_progress: str = ""
    pre_exit: bool = False
    trailing_stop: float = 0.0
    bear_note: str = ""
    mtf_resonance: str = ""
    rr_ratio: float = 0.0
    regime: str = ""
    observation: str = ""
    tape_note: str = ""
    c_wave_note: str = ""
    sub4_lo: float = 0.0
    sub4_hi: float = 0.0
    structure_zh: str = ""
    fib_wait_days: int = 0
    ladder: str = ""
    intent_tag: str = ""
    fib_basis: str = ""
    naked_line: str = ""
    week_seat: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "industry_line": self.industry_line,
            "market_zh": self.market_zh,
            "official_industry": self.official_industry,
            "fine_chain": self.fine_chain,
            "primary_theme": self.primary_theme,
            "cause": self.cause,
            "scripts": [s.to_dict() for s in self.scripts],
            "entry": self.entry,
            "period": self.period,
            "defense": self.defense,
            "invalidation": self.invalidation,
            "prev_close": self.prev_close,
            "last_close": self.last_close,
            "change_pts": self.change_pts,
            "change_pct": self.change_pct,
            "sub_tf": self.sub_tf,
            "bars_n": self.bars_n,
            "risk_hot": self.risk_hot,
            "risk_alerts": list(self.risk_alerts),
            "structure_code": self.structure_code,
            "midway_plan": self.midway_plan,
            "subwave_progress": self.subwave_progress,
            "pre_exit": self.pre_exit,
            "trailing_stop": self.trailing_stop,
            "bear_note": self.bear_note,
            "mtf_resonance": self.mtf_resonance,
            "rr_ratio": self.rr_ratio,
            "regime": self.regime,
            "observation": self.observation,
            "tape_note": self.tape_note,
            "c_wave_note": self.c_wave_note,
            "sub4_lo": self.sub4_lo,
            "sub4_hi": self.sub4_hi,
            "structure_zh": self.structure_zh,
            "fib_wait_days": self.fib_wait_days,
            "ladder": self.ladder,
            "intent_tag": self.intent_tag,
            "fib_basis": self.fib_basis,
            "naked_line": self.naked_line,
            "week_seat": self.week_seat,
        }


def _f(raw: Any) -> float:
    try:
        return float(raw or 0)
    except (TypeError, ValueError):
        return 0.0


def _px(v: float) -> str:
    if v <= 0:
        return "—"
    return f"{v:.2f}" if v < 1000 else f"{v:.1f}"


def _spread_probs(a: int, b: int, c: int) -> Tuple[int, int, int]:
    vals = [int(a), int(b), int(c)]
    if sum(vals) == 100 and min(vals) >= 0:
        return vals[0], vals[1], vals[2]
    total = sum(max(v, 0) for v in vals) or 1
    scaled = [int(round(max(v, 0) / total * 100)) for v in vals]
    scaled[0] += 100 - sum(scaled)
    return scaled[0], scaled[1], scaled[2]


_STRUCTURE_CODE = {
    "ZIGZAG": "5-3-5",
    "FLAT_REGULAR": "3-3-5",
    "FLAT_EXPANDED": "3-3-5",
    "FLAT_RUNNING": "3-3-5",
    "DOUBLE_ZIGZAG": "5-3-5-3-5-3-5",
    "DOUBLE_THREE": "W-X-Y",
    "TRIPLE_ZIGZAG": "W-X-Y-X-Z",
    "TRIPLE_THREE": "W-X-Y-X-Z",
    "TRI_SYM": "3-3-3-3-3",
    "TRI_ASC": "3-3-3-3-3",
    "TRI_DESC": "3-3-3-3-3",
    "ENDING": "5-3-5-3-5",
    "LEADING": "5-3-5-3-5",
}

_MODE_CODE = {
    "IMPULSE_BULL": "5-3-5-3-5",
    "IMPULSE_BEAR": "5-3-5-3-5",
    "EXTENDED_WAVE": "5-3-5-3-5",
    "BOTTOM_ABC_BOUNCE": "5-3-5",
    "CORRECTIVE_ABC": "5-3-5",
    "MAJOR_WAVE2_PULLBACK": "5-3-5",
    "B_SPRING_C_BREAKOUT": "5-3-5",
    "FALLBACK_FIB_BOX": "W-X-Y",
    "FALLBACK_VPA": "W-X-Y",
    "CHART_PATTERN": "3-3-5",
}

_INTENT_TAG = (
    ("低檔吸籌", "【低檔吸籌建倉】"),
    ("破底洗盤", "【破底洗盤甩轎】"),
    ("點火突破", "【點火攻擊突破】"),
    ("控盤", "【控盤中繼洗盤（第4浪鎖碼）】"),
    ("誘多假突破", "【誘多假突破】"),
    ("拉高派發", "【拉高派發／出貨】"),
)


def _structure_code(res: Any) -> str:
    blob = " ".join(str(x) for x in (getattr(res, "stage_lines", None) or []))
    for code in ("5-3-5-3-5-3-5", "3-3-3-3-3", "5-3-5-3-5", "W-X-Y-X-Z", "W-X-Y", "5-3-5", "3-3-5"):
        if code in blob:
            return code
    info = getattr(res, "pattern", None)
    key = str(getattr(info, "code", "") or (info[0].code if isinstance(info, tuple) and info else ""))
    found = _STRUCTURE_CODE.get(key, "")
    if found:
        return found
    return _MODE_CODE.get(str(getattr(res, "mode", "") or ""), "5-3-5")


def shown_rr(price: float, target: float, defense: float) -> float:
    """圖上賺賠比：(主目標 − 現價) / (現價 − 防守)。目標與防守必須在現價兩側。"""
    try:
        px, tgt, dfn = float(price), float(target), float(defense)
    except (TypeError, ValueError):
        return 0.0
    if px <= 0 or tgt <= 0 or dfn <= 0 or tgt == px or dfn == px:
        return 0.0
    if (tgt - px) * (px - dfn) <= 0:
        return 0.0
    risk = abs(px - dfn)
    if risk <= 0:
        return 0.0
    return round(abs(tgt - px) / risk, 2)


def _painted_number(v: float, *, close: bool = False) -> float:
    """跟圖上標籤同一套四捨五入，賺賠比不准用沒印出來的尾數。"""
    from elliott_wave_engine import fmt_close, fmt_px

    try:
        text = fmt_close(float(v)) if close else fmt_px(float(v))
        return float(text)
    except (TypeError, ValueError):
        return 0.0


def painted_rr(price: float, target: float, defense: float) -> float:
    """用圖上會印出的現價、目標、防守算賺賠比。"""
    return shown_rr(
        _painted_number(price, close=True),
        _painted_number(target),
        _painted_number(defense),
    )


def thin_volume_locked(res: Any) -> bool:
    """興櫃量能不足、已寫明不判帶量。"""
    mf = getattr(res, "main_force", None)
    blob = f"{getattr(mf, 'tag', '')} {getattr(mf, 'detail', '')}"
    return "量能不足" in blob and ("不判帶量" in blob or "< 20" in blob or "<20" in blob)


def emerging_thin_lots(res: Any, volume_lots: Any = None) -> bool:
    """興櫃成交不足 20 張。沒帶量就不看文字，也不准落到低檔吸籌。"""
    emerging = bool(getattr(res, "open_is_ref", False))
    market = f"{getattr(res, 'quote_basis', '')} {getattr(res, 'market', '')}"
    if not emerging and "emerging" not in market and "興櫃" not in market:
        return False
    if volume_lots is None:
        return False
    try:
        return float(volume_lots) < 20
    except (TypeError, ValueError):
        return False


def resolve_naked_line(
    res: Any,
    *,
    change_pct: float,
    vol_ratio: float,
    lower_wick: float,
    close_pos: float,
) -> str:
    """強勢或帶量長下影收高時，不准再寫中性整理、無明確表態。"""
    mf = getattr(res, "main_force", None)
    tag = str(getattr(mf, "tag", "") or "")
    detail = str(getattr(mf, "detail", "") or "")
    if thin_volume_locked(res):
        return "量能不足，不判帶量"
    strong_day = float(change_pct or 0) >= 5.0
    spring = (
        float(vol_ratio or 0) >= 1.5
        and float(lower_wick or 0) >= 0.35
        and float(close_pos or 0) >= 0.55
        and float(change_pct or 0) > 0
    )
    neutral = "中性整理" in tag or "無明確表態" in f"{tag} {detail}"
    if (strong_day or spring) and neutral:
        if spring:
            return f"帶量長下影拉升收高，下影佔 {float(lower_wick) * 100:.0f}%"
        return f"強勢表態，漲 {float(change_pct):.2f}%"
    if tag and detail:
        return f"{tag}。{detail}"
    return tag or detail or "量價待收盤"


def sync_breakout_badge(res: Any, intent: str, change_pct: float, vol_ratio: float, last_c: float) -> None:
    """爆量漲停、點火突破、已過大(3)頂時，徽章改成攻擊突破，不准留洗盤。"""
    face = getattr(res, "face", None)
    if not isinstance(face, dict):
        return
    limit_up = float(change_pct or 0) >= 9.5 or "漲停" in str(face.get("limit") or "")
    if not (limit_up and float(vol_ratio or 0) >= 1.5):
        return
    if "點火攻擊突破" not in str(intent or ""):
        return
    if not passed_major_three(res, last_c):
        return
    face["badge_override"] = ("攻擊突破期／主升推進期", "", "#14532D", "#BBF7D0")


def defensive_watch_entry(res: Any, intent: str, grade: str, rr: float, defense: float, entry: str) -> str:
    """鎖碼或破底洗盤、賺賠比至少 2、又沒有 60 分矛盾時，紀律是守價觀察，不准寫減碼。

    共振等級不再當這句的開關。沒有 60 分 K 時等級不會是 A+，鎖碼仍要守價。
    """
    mf = getattr(res, "main_force", None)
    blob = " ".join((
        str(intent or ""),
        str(getattr(mf, "tag", "") or ""),
        str(getattr(mf, "detail", "") or ""),
    ))
    locked = any(k in blob for k in ("處置縮量鎖碼", "籌碼未鬆", "破底洗盤"))
    conflict = bool(
        getattr(res, "conf60_conflict", False)
        or getattr(res, "conf60_conflict_bull", False)
        or getattr(res, "conf60_conflict_bear", False)
    )
    if locked and not conflict and float(rr or 0) >= 2.0 and float(defense or 0) > 0:
        from elliott_wave_engine import fmt_px

        return f"守 {fmt_px(defense)} 區間觀察，處置期不追高"
    return entry


def passed_major_three(res: Any, last_c: float) -> bool:
    """現價已站上大(3)頂，第 4 浪與次級 4 浪區間就不是現況。"""
    try:
        px = float(last_c)
    except (TypeError, ValueError):
        return False
    top = 0.0
    for lab, piv in (getattr(res, "major_pivots", None) or []):
        if "(3)" not in str(lab):
            continue
        kind = str(getattr(piv, "kind", "") or "")
        if kind not in ("", "H"):
            continue
        try:
            top = max(top, float(getattr(piv, "price", 0) or 0))
        except (TypeError, ValueError):
            continue
    return bool(top and px > top)


def chart_target_price(res: Any, last_c: float) -> float:
    """主圖會畫出去的那一個目標價。空的主劇本不改去拿隱藏目標。"""
    try:
        price = float(last_c)
    except (TypeError, ValueError):
        return 0.0
    c_above = []
    for key, val in (getattr(res, "targets", None) or {}).items():
        if not str(key).startswith("C波_"):
            continue
        try:
            c_px = float(val)
        except (TypeError, ValueError):
            continue
        if c_px > price:
            c_above.append(c_px)
    if c_above:
        return min(c_above)
    bear = str(getattr(res, "mode", "") or "") == "IMPULSE_BEAR"
    dual = getattr(res, "dual_scenario", None)
    primary = getattr(dual, "primary", None) if dual is not None and getattr(dual, "enabled", False) else None
    if primary is not None and not list(getattr(primary, "target_prices", None) or []):
        return 0.0
    if primary is not None:
        from dual_scenario import live_targets

        picked = [float(v) for v in (live_targets(primary, price) or []) if float(v) > 0]
        if picked:
            return float(picked[0])
    from wave_plan_v7 import merge_close_targets

    raw = {}
    for key, val in (getattr(res, "targets", None) or {}).items():
        try:
            raw[str(key)] = float(val)
        except (TypeError, ValueError):
            continue
    merged = merge_close_targets(raw)
    vals = [float(v) for v in merged.values() if float(v) > 0]
    side = [v for v in vals if v < price] if bear else [v for v in vals if v > price]
    if side:
        return max(side) if bear else min(side)
    cp = getattr(res, "chart_pattern", None)
    try:
        pattern_target = float(getattr(cp, "target", 0) or 0)
    except (TypeError, ValueError):
        pattern_target = 0.0
    return pattern_target if pattern_target > 0 else 0.0


def _first_target(res: Any, last_c: float) -> float:
    best = 0.0
    for val in (getattr(res, "targets", None) or {}).values():
        px = _f(val)
        if px > last_c and (best == 0 or px < best):
            best = px
    cp = getattr(res, "chart_pattern", None)
    if best <= 0 and cp is not None:
        best = _f(getattr(cp, "target", None))
    return best


def structure_side(res: Any) -> str:
    """結構多空以型態編碼優先、其次浪型編碼。bull／bear／both。"""
    from wave_registry import entry

    cp = getattr(res, "chart_pattern", None)
    row = entry(str(getattr(cp, "code", "") or "")) if cp is not None else None
    side = str((row or {}).get("side") or getattr(cp, "side", "") or "")
    if side in ("bull", "bear"):
        return side
    row = entry(str(getattr(res, "mode", "") or ""))
    return str((row or {}).get("side") or "both")


def _bear_wave_no(res: Any) -> int:
    """空頭主跌最後一個大浪號；看不出就回 0。"""
    best = 0
    for lab, _piv in getattr(res, "major_pivots", None) or []:
        hit = re.search(r"\(([0-5])\)", str(lab))
        if hit:
            best = int(hit.group(1))
    return best


def bear_phase(res: Any, last_c: float) -> str:
    """exhaustion＝空頭五波已走到第 4／5 浪；rebound＝空方型態跌破後的反彈；impulse＝主跌初段；其餘空字串。"""
    mode = str(getattr(res, "mode", "") or "")
    if mode == "IMPULSE_BEAR":
        return "exhaustion" if _bear_wave_no(res) >= 4 else "impulse"
    if structure_side(res) != "bear":
        return ""
    cp = getattr(res, "chart_pattern", None)
    neck = _f(getattr(cp, "neck", 0)) if cp is not None else 0.0
    if neck and last_c and last_c < neck:
        return "rebound"
    return ""


_BULL_INTENTS = ("【低檔吸籌建倉】", "【點火攻擊突破】", "【控盤中繼洗盤（第4浪鎖碼）】")


def _structured_subwave(pivots: Sequence[Any]) -> Tuple[str, Any]:
    """只讀子浪序號／方向／完成旗標。日期與 (3-2) 裡的數字不算浪號。"""
    for lab, piv in reversed(list(pivots or [])):
        idx = getattr(piv, "sub_index", None)
        if idx in (1, 2, 3, 4, 5):
            return str(idx), getattr(piv, "done", None)
        if isinstance(idx, str) and idx in {"1", "2", "3", "4", "5"}:
            return idx, getattr(piv, "done", None)
        text = str(lab or "").strip()
        matched = (
            re.fullmatch(r"(?:第\s*)?([1-5])(?:浪|小波)?", text)
            or re.fullmatch(r"([1-5])-[ivx]+", text, re.I)
            or re.fullmatch(r"\(([1-5])\)(?:起漲|分界|測底|高|低)?", text)
        )
        if matched:
            return matched.group(1), getattr(piv, "done", None)
    return "", None


def _readout(res: Any, last_c: float, bars_n: int, *, volume_lots: Any = None) -> Dict[str, Any]:
    from chart_audit import defense_price

    target = chart_target_price(res, last_c) or _first_target(res, last_c)
    inv = _f(getattr(res, "invalidation_price", None))
    defense = defense_price(res)
    rr = painted_rr(last_c, target, defense)
    band = 0.015 if "ETF" in str(getattr(res, "title_badge", "") or "") else 0.025
    pre_exit = bool(target and last_c and band <= (target - last_c) / target <= band + 0.01)
    step, _done = _structured_subwave(getattr(res, "active_sub_pivots", None) or [])
    progress = ""
    if step == "5":
        progress = "內部 5 小波走滿，背離則減碼"
    elif step:
        progress = f"內部走到第{step}小波；未破前一小波高點前續抱"
    if not progress:
        progress = "內部 5 小波進度沿結構碼滾動，未標滿前不補假浪號。非買訊。"
    mode = str(getattr(res, "mode", "") or "")
    sub4_lo, sub4_hi = _sub4_band(res)
    phase = bear_phase(res, last_c)
    zone = f"{_px(sub4_lo)}～{_px(sub4_hi)} 元" if sub4_lo and sub4_hi else ""
    bear = ""
    if phase == "exhaustion" and zone:
        bear = (
            f"【禁恐慌殺低】空頭五波已近尾聲，避免市價砍低。反彈目標 {zone}，到區再解套或分批減碼。"
            f"空手不追高，{zone} 壓力區禁進場。非買訊。"
        )
    elif phase == "rebound" and zone:
        bear = f"空頭型態跌破後的反彈波，不追高。反彈壓力 {zone}，到區減碼。非買訊。"
    elif phase == "exhaustion":
        bear = "空頭五波已近尾聲，避免市價砍低；反彈不追高。非買訊。"
    elif phase == "impulse":
        bear = "空頭第 1／3 浪主跌初段，嚴守停損與減碼，禁止攤平。非買訊。"
    regime = "恐慌破防盤" if "破防" in str(getattr(res, "title_badge", "") or "") else (
        "兩分盤震盪洗盤" if mode in ("FALLBACK_FIB_BOX", "FALLBACK_VPA") else "趨勢推動盤"
    )
    if rr and rr < 1.5:
        discipline = "賺賠比不足 1.5，鎖死追高。結構觀察，非買訊。"
    elif regime == "兩分盤震盪洗盤":
        discipline = "兩分盤：黑K觀察、紅K不追，過前高不追價，目標縮到區間上緣。非買訊。"
    else:
        discipline = ""
    d60 = str(getattr(res, "mtf_60_dir", "") or "")
    conflict_bull = bool(getattr(res, "conf60_conflict_bull", False)) or (d60 == "down" and mode != "IMPULSE_BEAR")
    conflict_bear = bool(getattr(res, "conf60_conflict_bear", False)) or (d60 == "up" and mode == "IMPULSE_BEAR")
    aligned = (d60 == "up" and mode != "IMPULSE_BEAR") or (d60 == "down" and mode == "IMPULSE_BEAR")
    if conflict_bull or conflict_bear or getattr(res, "conf60_conflict", False):
        grade = "B" if bars_n >= 20 else "C"
    elif aligned and bars_n >= 20:
        grade = "A+"
    elif bars_n >= 20 and mode not in ("IMPULSE_BEAR",):
        grade = "B"
    else:
        grade = "C"
    from wave_registry import display_name, midway_for

    cp = getattr(res, "chart_pattern", None)
    midway = str(getattr(res, "midway_subwave_plan", "") or "")
    if not midway and cp is not None:
        neck = _f(getattr(cp, "neck", None))
        side = str(getattr(cp, "side", "") or "")
        code = str(getattr(cp, "code", "") or "")
        base = midway_for(code)
        if side == "bull":
            midway = f"{base}。頸線 {_px(neck)}，終點 {_px(target)}".strip("。")
        elif side == "bear":
            midway = f"{base}。頸線 {_px(neck)}，終點 {_px(target)}".strip("。")
        else:
            midway = base
    if not midway:
        midway = midway_for(mode) or "中途路徑隨收盤滾動，不補未走完的假價。非買訊。"
    trail = _f(getattr(res, "trailing_stop", 0)) if getattr(res, "extended", False) else 0.0
    zone = ""
    if rr >= 2.5 and inv and target:
        zone = f"高賺賠比觀察帶 {_px(inv)}～{_px(target)}，R/R {rr:.2f}。分批觀察與提前減碼，非買訊。"
    code_now = _structure_code(res)
    wait = 13 if "5-3-5-3-5" in code_now else 8
    ladder = "觀察價區 → 緩衝減碼 1/3～1/2 → 收盤破防守則停止。非買訊。"
    blob_intent = " ".join(str(x) for x in (
        getattr(getattr(res, "main_force", None), "tag", ""),
        getattr(getattr(res, "main_force", None), "detail", ""),
        getattr(res, "tape_note", ""),
    ))
    intent = ""
    for needle, tag in _INTENT_TAG:
        if needle in blob_intent:
            intent = tag
            break
    if not intent:
        intent = "【低檔吸籌建倉】" if mode in ("BOTTOM_ABC_BOUNCE", "FALLBACK_VPA", "CHART_PATTERN") else "【控盤中繼洗盤（第4浪鎖碼）】"
    if (phase or structure_side(res) == "bear") and intent in _BULL_INTENTS:
        intent = "【破底洗盤甩轎】" if phase == "exhaustion" else "【拉高派發／出貨】"
    if cp is not None and _f(getattr(cp, "neck", 0)):
        fib_basis = "費波測幅基準：頸線到極值的垂直高度 H，目標用等幅與 0.618 倍 H"
    else:
        fib_basis = "費波測幅基準：第 1 浪起點到極值的垂直高度 H，目標用 0.618 倍與 1.000 倍 H"
    if mode == "FALLBACK_VPA":
        if "第4浪" in intent or "第1浪" in intent:
            intent = "【低檔吸籌建倉】"
        fib_basis = "測幅基準：爆量日高低區間，目標看區間上緣"
        progress = "沿爆量區間觀察，收盤站回上緣再看延伸。非買訊。"
        sub4_lo, sub4_hi = 0.0, 0.0
    elif passed_major_three(res, last_c):
        if "第4小波" in progress:
            progress = "已過大(3)頂，沿第 5 浪目標。非買訊。"
        sub4_lo, sub4_hi = 0.0, 0.0
    if thin_volume_locked(res) or emerging_thin_lots(res, volume_lots):
        intent = "【量縮觀望・暫不判主力】"
        if grade == "A+":
            grade = "B"
    if intent in _BULL_INTENTS and "續抱" in progress:
        progress = progress.replace("未破前一小波高點前續抱", "未破前低防守前續觀察")
    if "未標滿" in progress or "沿結構碼滾動" in progress:
        progress = ""
    if defense and last_c:
        from elliott_wave_engine import fmt_px as _tick_px

        watch = f"守 {_tick_px(defense)} 觀察"
        if target and abs(float(target) - float(last_c)) > max(abs(float(last_c)), 1.0) * 0.004:
            watch += f"，目標 {_tick_px(target)}"
        already = re.search(r"守\s*\d+(?:\.\d+)?\s*觀察", progress or "") or (
            "觀察" in (progress or "") and ("防守" in progress or "守" in progress)
        )
        if watch not in progress and not already:
            progress = (progress.rstrip("。") + "。" + watch) if progress else watch
    zh = display_name(mode, str(getattr(cp, "name", "") or ""))
    if "週線" not in zh:
        zh = f"{zh}｜短線沿日K結構，週線大格局只嵌套位階"
    return {
        "structure_code": code_now,
        "structure_zh": zh,
        "intent_tag": intent,
        "fib_basis": fib_basis,
        "midway_plan": midway,
        "subwave_progress": progress,
        "pre_exit": pre_exit,
        "trailing_stop": trail,
        "bear_note": bear,
        "mtf_resonance": grade,
        "rr_ratio": round(rr, 2),
        "regime": regime,
        "observation": zone or discipline,
        "sub4_lo": sub4_lo,
        "sub4_hi": sub4_hi,
        "fib_wait_days": wait,
        "ladder": ladder,
        "intent_tag": intent,
        "fib_basis": fib_basis,
    }


def attach_rebound_shelf(res: Any, df: Any) -> None:
    """前段下跌裡、最後一腳低點之前的反彈平台。各檔同一套擺動，不看股號。"""
    try:
        high = [float(x) for x in df["high"].tolist()]
        low = [float(x) for x in df["low"].tolist()]
    except Exception:
        return
    if len(low) < 30:
        return
    window = low[-80:]
    rel = window.index(min(window))
    low_i = len(low) - len(window) + rel
    start = max(0, low_i - 60)
    if low_i <= start:
        return
    high_i = start + high[start:low_i].index(max(high[start:low_i]))
    k = 2
    piv: List[Tuple[int, float, str]] = []
    for i in range(max(high_i, k), low_i):
        seg_h = high[i - k:i + k + 1]
        seg_l = low[i - k:i + k + 1]
        if high[i] >= max(seg_h) and high[i] > low[i]:
            piv.append((i, high[i], "H"))
        elif low[i] <= min(seg_l):
            piv.append((i, low[i], "L"))
    highs = [px for _, px, kind in piv if kind == "H"]
    lows = [px for _, px, kind in piv if kind == "L"]
    if not highs or not lows:
        return
    top = highs[-1]
    base = min(lows)
    if top <= base:
        return
    res.rebound_lo = round(base, 2)
    res.rebound_hi = round(top, 2)


def _sub4_band(res: Any) -> Tuple[float, float]:
    lo = _f(getattr(res, "rebound_lo", 0))
    hi = _f(getattr(res, "rebound_hi", 0))
    if lo and hi and hi > lo:
        return lo, hi
    prices: List[float] = []
    for lab, piv in list(getattr(res, "major_pivots", None) or []) + list(getattr(res, "active_sub_pivots", None) or []):
        text = str(lab or "")
        if "(4)" in text or text.startswith("4") or "次級4" in text or "第4" in text:
            px = _f(getattr(piv, "price", 0))
            if px > 0:
                prices.append(px)
    if not prices:
        swing = [
            _f(getattr(piv, "price", 0))
            for _lab, piv in list(getattr(res, "major_pivots", None) or [])[-6:]
        ]
        swing = [px for px in swing if px > 0]
        if len(swing) < 2:
            return 0.0, 0.0
        span = max(swing) - min(swing)
        if span <= 0:
            return 0.0, 0.0
        return min(swing) + span * 0.382, min(swing) + span * 0.618
    lo, hi = min(prices), max(prices)
    if hi <= lo:
        lo, hi = lo * 0.985, hi * 1.015
    return lo, hi


def _period_line(sub_tf: str, n_bars: int) -> str:
    n = max(int(n_bars or 0), 0)
    if sub_tf == "30m" and n:
        return f"週期：日K定大級別 → 30分K近{n}根確認轉折"
    if sub_tf == "60m" and n:
        return f"週期：日K定大級別 → 60分K近{n}根確認轉折"
    if n:
        return f"週期：日K定大級別 → 分K近{n}根確認轉折"
    return "週期：日K定大級別 → 分K未齊，只以日K確認轉折"


def _entry_line(res: Any, risk: Dict[str, Any]) -> str:
    mode = str(getattr(res, "mode", "") or "")
    face = getattr(res, "face", None) or {}
    badge = str((face.get("badge_override") or ("",))[0] or "")
    title = str(getattr(res, "title_badge", "") or "")
    try:
        from chart_audit import painted_badge
        painted = " ".join(str(x) for x in (painted_badge(res) or ()))
    except Exception:
        painted = ""
    plan = getattr(res, "plan", None)
    alert = str(getattr(plan, "alert", "") or "")
    audit = face.get("audit") or {}
    level = str(audit.get("level") or "")
    disp = getattr(res, "disposition", None)
    hot = bool(risk.get("hot"))
    notes = " ".join(str(n) for n in (getattr(res, "stage_lines", None) or []))
    alerts = " ".join(str(x) for x in (risk.get("alerts") or []))
    blob = " ".join((badge, title, painted, alert, notes, alerts))
    head = " ".join((badge, title, painted))
    bear = mode == "IMPULSE_BEAR" or any(
        k in head for k in ("空方主導", "空方", "長黑")
    )
    broken = (
        level in ("L1", "L2")
        or "破原防守" in badge
        or "破防" in badge
        or bool(audit.get("broken_defense"))
    )
    disposed = bool(disp is not None and getattr(disp, "is_disposition", False))
    if bear or broken:
        return "進場：空方／破防架構，嚴守停損與減碼，禁止進場攤平"
    if any(k in blob for k in ("量價警戒", "高風險", "假突破")):
        return "進場：防守，等待回測支撐；禁止追高"
    caution = any(k in blob for k in ("留上影", "未站穩", "出關震盪"))
    if hot or disposed or caution or "過熱" in badge or alerts:
        return "進場：減碼／防守，禁止追高"
    if "回測" in blob and not hot and not alerts:
        return "進場：回測支撐可分批觀察；破防守則停"
    wave = str(getattr(getattr(res, "active", None), "wave_name", "") or getattr(res, "title_badge", "") or "當下浪")
    return f"進場：依{wave}；破防守則停"


def _cause_line(res: Any, last: Dict[str, float]) -> str:
    face = getattr(res, "face", None) or {}
    wave = str(getattr(getattr(res, "active", None), "wave_name", "") or getattr(res, "title_badge", "") or "浪位未定")
    o, h, lo, c = last["open"], last["high"], last["low"], last["close"]
    vol = last.get("volume") or 0
    live = bool(face.get("is_live")) or bool(last.get("is_live"))
    px_word = "現價" if live else "收"
    fact = f"今開{_px(o)} 高{_px(h)} 低{_px(lo)} {px_word}{_px(c)}"
    if vol:
        fact += f" 量{vol:,.0f}張"
    prior = 0.0
    for lab, piv in getattr(res, "major_pivots", None) or []:
        if str(lab).startswith("(3)") or "前高" in str(lab):
            prior = max(prior, _f(getattr(piv, "price", 0)))
    if prior and h > prior and c < prior:
        fact += f"；盤中過前高{_px(prior)}未站穩"
    elif str(face.get("live_k") or ""):
        fact += "；" + str(face.get("live_k"))
    return f"前因：{wave}。{fact}"


def _align_defense(text: str, defense: float) -> str:
    if defense <= 0:
        return text
    return re.sub(
        r"(距防守|防守)\s*[0-9]+(?:\.[0-9]+)?",
        lambda m: f"{m.group(1)} {_px(defense)}",
        str(text or ""),
    )


def _scripts(res: Any, probs: Tuple[int, int, int], defense: float, invalid: float, last_c: float) -> Tuple[ScriptPath, ...]:
    face = getattr(res, "face", None) or {}
    raw = list(face.get("scripts") or [])
    names = ("劇本甲", "劇本乙", "劇本丙")
    dual = getattr(res, "dual_scenario", None)
    primary = getattr(dual, "primary", None) if dual is not None else None
    alt = getattr(dual, "alternate", None) if dual is not None else None
    targets = list(getattr(primary, "target_prices", None) or [])
    alt_tg = list(getattr(alt, "target_prices", None) or [])
    t_main = _f(targets[0]) if targets else 0.0
    t_alt = _f(alt_tg[0]) if alt_tg else 0.0
    defaults = (
        (f"收盤站上{_px(t_main)}" if t_main else "收盤站穩前高", f"目標{_px(t_main)}｜防守{_px(defense)}", "收盤確認才切主路徑"),
        (f"卡在{_px(defense)}與{_px(t_main or last_c)}之間", f"上{_px(t_main or last_c)}｜下守{_px(defense)}", "區間不追，等收盤"),
        (f"收盤跌破{_px(invalid or defense)}", f"失效{_px(invalid)}｜防守{_px(defense)}", "破失效減碼，不摸"),
    )
    out: List[ScriptPath] = []
    for i, name in enumerate(names):
        if i < len(raw) and len(raw[i]) >= 2:
            title = str(raw[i][0] or name)
            trigger = str(raw[i][1] or defaults[i][0])
            prices = str(raw[i][2] if len(raw[i]) > 2 else defaults[i][1])
            rule = str(raw[i][3] if len(raw[i]) > 3 else defaults[i][2])
            if not prices.strip():
                prices = defaults[i][1]
            if not rule.strip():
                rule = defaults[i][2]
            label = title.split("〔")[0]
            if not str(label).startswith("劇本"):
                label = name
        else:
            label = name
            trigger, prices, rule = defaults[i]
        out.append(ScriptPath(
            label, probs[i],
            _align_defense(trigger, defense),
            _align_defense(prices, defense),
            _align_defense(rule, defense),
        ))
    return tuple(out)


def c_wave_split(db_path: str, stock_id: str, res: Any) -> str:
    """C 波用庫內月營收年增與近量分流。沒有營收列就不寫強弱。"""
    blob = " ".join(str(x) for x in (
        getattr(res, "mode", ""),
        getattr(res, "title_badge", ""),
        *(getattr(res, "stage_lines", None) or []),
    ))
    if "C 波" not in blob and "ABC" not in blob:
        return ""
    try:
        from fundamentals import list_monthly_revenue

        rows = list_monthly_revenue(str(db_path or ""), str(stock_id), limit=2)
    except Exception:
        return ""
    if not rows:
        return ""
    try:
        yoy = float(rows[0].get("yoy_pct") or 0)
    except (TypeError, ValueError):
        return ""
    if yoy >= 10:
        return f"C 波強勢路徑：月營收年增 {yoy:.1f}%，量能配合才看延伸。非買訊。"
    if yoy <= 0:
        return f"C 波弱勢路徑：月營收年增 {yoy:.1f}%，反彈不過前高就當修正。非買訊。"
    return f"C 波中性：月營收年增 {yoy:.1f}%，等量能表態。非買訊。"


def build_scenario_view(
    res: Any,
    *,
    db_path: str,
    stock_id: str,
    quote_source: str = "",
    sub_tf: str = "",
    bars_n: int = 0,
    prev_close: float = 0.0,
    last_bar: Optional[Dict[str, float]] = None,
    card: Optional[Dict[str, Any]] = None,
) -> ScenarioViewModel:
    from cross_card_risk import build_cross_card_risk_state
    from industry_fine import resolve_unified_industry_identity, unified_industry_header

    ident = resolve_unified_industry_identity(db_path, stock_id, quote_source=quote_source)
    line = unified_industry_header(ident)
    last = dict(last_bar or {})
    last_c = _f(last.get("close"))
    prev = _f(prev_close)
    chg_pts = last_c - prev if prev and last_c else 0.0
    chg_pct = (chg_pts / prev * 100.0) if prev else 0.0
    from chart_audit import defense_price

    verdict = getattr(res, "single_verdict", None) or {}
    defense = verdict.get("defense_px") if verdict.get("defense_px") else defense_price(res)
    invalid = verdict.get("invalidation_px") if verdict.get("invalidation_px") else _f(getattr(res, "invalidation_price", None))
    face = getattr(res, "face", None) or {}
    audit = face.get("audit") or {}
    risk = build_cross_card_risk_state(card, scenario_audit=audit if isinstance(audit, dict) else None)
    probs_raw = tuple((audit.get("script_probs") or (34, 33, 33))[:3])
    while len(probs_raw) < 3:
        probs_raw = tuple(list(probs_raw) + [0])
    probs = _spread_probs(int(probs_raw[0]), int(probs_raw[1]), int(probs_raw[2]))
    ops = _readout(res, last_c, int(bars_n or 0), volume_lots=last.get("volume"))
    o, h, lo = _f(last.get("open")), _f(last.get("high")), _f(last.get("low"))
    rng = max(h - lo, 1e-9)
    lower_wick = (min(o, last_c) - lo) / rng if h > lo else 0.0
    close_pos = (last_c - lo) / rng if h > lo else 0.0
    vol_ratio = _f(last.get("vol_ratio"))
    naked = resolve_naked_line(
        res, change_pct=chg_pct, vol_ratio=vol_ratio, lower_wick=lower_wick, close_pos=close_pos,
    )
    sync_breakout_badge(res, str(ops.get("intent_tag") or ""), chg_pct, vol_ratio, last_c)
    seat = ""
    if isinstance(face, dict):
        seat = str(face.get("week_seat") or "")
    entry = defensive_watch_entry(
        res, str(ops.get("intent_tag") or ""), str(ops.get("mtf_resonance") or ""),
        float(ops.get("rr_ratio") or 0), defense, _entry_line(res, risk),
    )
    return ScenarioViewModel(
        industry_line=line,
        market_zh=str(ident.get("market_zh") or ""),
        official_industry=str(ident.get("official_industry") or ""),
        fine_chain=str(ident.get("fine_chain") or ""),
        primary_theme=str(ident.get("primary_theme") or ""),
        cause=_cause_line(res, last),
        scripts=_scripts(res, probs, defense, invalid, last_c),
        entry=entry,
        period=_period_line(sub_tf, bars_n),
        defense=defense or None,
        invalidation=invalid or None,
        prev_close=prev,
        last_close=last_c,
        change_pts=chg_pts,
        change_pct=chg_pct,
        sub_tf=str(sub_tf or ""),
        bars_n=int(bars_n or 0),
        risk_hot=bool(risk.get("hot")),
        risk_alerts=tuple(str(x) for x in (risk.get("alerts") or [])),
        structure_code=ops["structure_code"],
        midway_plan=ops["midway_plan"],
        subwave_progress=ops["subwave_progress"],
        pre_exit=bool(ops["pre_exit"]),
        trailing_stop=float(ops["trailing_stop"]),
        bear_note=ops["bear_note"],
        mtf_resonance=ops["mtf_resonance"],
        rr_ratio=float(ops["rr_ratio"]),
        regime=ops["regime"],
        observation=ops["observation"],
        tape_note=str(getattr(res, "tape_note", "") or ""),
        c_wave_note=str(getattr(res, "c_wave_note", "") or "") or c_wave_split(db_path, stock_id, res),
        sub4_lo=float(ops.get("sub4_lo") or 0),
        sub4_hi=float(ops.get("sub4_hi") or 0),
        structure_zh=str(ops.get("structure_zh") or ""),
        fib_wait_days=int(ops.get("fib_wait_days") or 0),
        ladder=str(ops.get("ladder") or ""),
        intent_tag=str(ops.get("intent_tag") or ""),
        fib_basis=str(ops.get("fib_basis") or ""),
        naked_line=naked,
        week_seat=seat,
    )


_CARD_BANNED = (
    "未標滿前不補假浪號",
    "週線只看位階",
    "週線大格局只嵌套位階",
    "垂直高度 H",
    "沿結構碼滾動",
    "非買訊",
)


def _card_clean(text: str) -> str:
    out = str(text or "")
    for phrase in _CARD_BANNED:
        out = out.replace(phrase, "")
    out = re.sub(r"(承接)(?:…|\.{2,}|、)?\1+", r"\1", out)
    out = re.sub(r"：{2,}", "：", out)
    out = out.replace("_", "")
    out = re.sub(r"[。；\s]{2,}", "。", out)
    out = re.sub(r"，。", "。", out)
    return out.strip("。；， ")


def _zh_measure(label: str) -> str:
    text = str(label or "")
    text = text.replace("W5", "第5波").replace("W3", "第3波").replace("W1", "第1波")
    text = re.sub(r"第([0-9])(?!波)", r"第\1波", text)
    text = re.sub(r"0\.382x?", " 0.382倍", text)
    text = re.sub(r"0\.618x?", " 0.618倍", text)
    text = re.sub(r"0\.500x?|0\.50x?", " 0.5倍", text)
    text = re.sub(r"1\.000x?|1\.00x?|1\.0x?", " 等幅", text)
    text = text.replace("_", "")
    text = re.sub(r"(\d+(?:\.\d+)?)x\b", r"\1倍", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text


def _measure_line(res: Any) -> str:
    from elliott_wave_engine import fmt_px

    bits: List[str] = []
    seen: List[float] = []
    pairs = list((getattr(res, "targets", None) or {}).items())
    tokens = ("0.382", "0.500", "0.50", "0.5", "0.618", "1.000", "1.00", "1.0", "等幅")
    for key, val in pairs:
        if any(bad in str(key) for bad in ("1.382", "1.618", "跌破")):
            continue
        if not any(tok in str(key) for tok in tokens):
            continue
        try:
            px = float(val)
        except (TypeError, ValueError):
            continue
        bits.append(f"{_zh_measure(str(key))} {fmt_px(px)}")
        seen.append(px)
    target = 0.0
    try:
        last = float(getattr(res, "last_close", 0) or 0)
        target = float(chart_target_price(res, last) or 0)
    except Exception:
        target = 0.0
    if target > 0 and not any(abs(px - target) <= max(abs(target), 1.0) * 0.004 for px in seen):
        label = "型態目標"
        pool = pairs + list((getattr(res, "fib_levels", None) or {}).items())
        for key, val in pool:
            try:
                if abs(float(val) - target) <= max(abs(target), 1.0) * 0.004:
                    label = _zh_measure(str(key)) or label
                    break
            except (TypeError, ValueError):
                continue
        bits.insert(0, f"{label} {fmt_px(target)}")
    if not bits:
        for key, val in list((getattr(res, "fib_levels", None) or {}).items())[:2]:
            bits.append(f"{_zh_measure(str(key))} {fmt_px(float(val))}")
    return "｜".join(bits[:3])


def _turn_window(res: Any, vm: Any) -> str:
    days = int(getattr(vm, "fib_wait_days", 0) or 0)
    face = getattr(res, "face", None) or {}
    raw = str(face.get("turn_asof") or "") if isinstance(face, dict) else ""
    digits = "".join(ch for ch in raw if ch.isdigit())
    if days <= 0 or len(digits) < 8:
        return ""
    try:
        import pandas as pd

        start = pd.Timestamp(digits[:8])
        end = start + pd.tseries.offsets.BDay(days)
    except Exception:
        return ""
    return f"第{days}交易日"


def portrait_card_rows(res: Any) -> Tuple[List[str], List[str]]:
    """直式底部雙欄。左 6～7 行結構量價，右 6～7 行劇本與紀律。"""
    from elliott_wave_engine import fmt_px

    vm = getattr(res, "scenario_view", None)
    if vm is None:
        return ["結構與位階：結構觀察"], ["核心防守：—"]
    name = str(getattr(vm, "structure_zh", "") or "結構觀察").split("｜")[0].strip() or "結構觀察"
    seat = str(getattr(vm, "week_seat", "") or "")
    seat_bit = f"｜週線{seat}位階" if seat else ""
    progress = _card_clean(str(getattr(vm, "subwave_progress", "") or ""))
    midway = _card_clean(str(getattr(vm, "midway_plan", "") or ""))
    if progress and midway and (progress in midway or midway in progress):
        wave_line = progress or midway
    else:
        wave_line = progress or midway
    if not wave_line or "內部走到第" in wave_line or wave_line == "小波位置隨收盤更新":
        bits = []
        active = getattr(res, "active", None)
        for lab, piv in list(getattr(active, "sub_waves", None) or [])[-4:]:
            try:
                bits.append(f"{lab} {fmt_px(float(getattr(piv, 'price', 0) or 0))}")
            except (TypeError, ValueError):
                continue
        if not bits:
            for lab, piv in list(getattr(res, "major_pivots", None) or [])[-4:]:
                try:
                    bits.append(f"{lab} {fmt_px(float(getattr(piv, 'price', 0) or 0))}")
                except (TypeError, ValueError):
                    continue
        if not bits:
            cp = getattr(res, "chart_pattern", None)
            for item in list(getattr(cp, "points", None) or [])[-4:]:
                if len(item) >= 3 and str(item[2]).strip():
                    bits.append(str(item[2]).strip())
        if bits:
            wave_line = "細微波 " + " → ".join(bits)
    measure = _measure_line(res)
    naked = _card_clean(getattr(vm, "naked_line", "") or "")
    if naked.count("承接") > 1 and "。" in naked:
        head, _, tail = naked.partition("。")
        if "承接" in head:
            tail = re.sub(r"[，、][^，、]*承接[^，、]*$", "", tail).strip("。；， ")
            naked = tail or head
    nums = re.findall(r"\d+\.\d+", wave_line or "")
    if len(wave_line or "") > 18 and len(nums) >= 2:
        wave_line = "→".join(nums[-4:])
    left = [
        f"結構與位階：{name}{seat_bit}",
        f"量價裸K：{naked or '量價待收盤'}",
        "主力判讀："
        + (f"{asof} " if (asof := str(getattr(res, 'main_force_asof', '') or '')) else "")
        + f"{getattr(vm, 'intent_tag', '') or '【控盤中繼洗盤（第4浪鎖碼）】'}",
        f"關鍵測幅：{measure or '測幅價待收盤'}",
        f"波浪進度：{wave_line or '小波位置隨收盤更新'}",
    ]
    window = _turn_window(res, vm)
    if window:
        left.append(f"轉折時間窗：{window}")
    left.append(
        f"共振與賺賠：共振 {getattr(vm, 'mtf_resonance', '') or 'C'}｜賺賠比 {float(getattr(vm, 'rr_ratio', 0) or 0):.2f}"
    )
    scripts = tuple(getattr(vm, "scripts", ()) or ())
    defense = float(getattr(vm, "defense", 0) or 0)
    target = chart_target_price(res, float(getattr(vm, "last_close", 0) or 0))
    lo = float(getattr(vm, "sub4_lo", 0) or 0)
    hi = float(getattr(vm, "sub4_hi", 0) or 0)
    if not (lo and hi and hi > lo):
        lo = float(getattr(res, "rebound_lo", 0) or 0)
        hi = float(getattr(res, "rebound_hi", 0) or 0)
    px_now = float(getattr(vm, "last_close", 0) or 0)
    shelf = bool(lo and hi and hi > lo)
    if lo and hi and px_now > 0 and hi < px_now * 0.97 and defense and defense < px_now:
        lo, hi = defense, px_now
    if px_now > 0 and lo and hi and not (min(lo, hi) <= px_now <= max(lo, hi)):
        bounds = [float(lo), float(hi), px_now]
        if defense and 0 < defense <= px_now:
            bounds.append(defense)
        lo, hi = min(bounds), max(bounds)
    neck = 0.0
    cp = getattr(res, "chart_pattern", None)
    if cp is not None:
        try:
            neck = float(getattr(cp, "neck", 0) or 0)
        except (TypeError, ValueError):
            neck = 0.0
    chg = float(getattr(vm, "change_pct", 0) or 0)
    right: List[str] = []
    names = ("劇本甲", "劇本乙", "劇本丙")
    for i, name_i in enumerate(names):
        prob = int(getattr(scripts[i], "probability", 0) or 0) if i < len(scripts) else 0
        if name_i == "劇本甲":
            brief = "收盤守住"
            right.append(f"劇本甲 {prob}%：守穩 {fmt_px(defense) if defense else '—'}（{brief}）")
        elif name_i == "劇本乙":
            if lo and hi and hi > lo and px_now and min(lo, hi) <= px_now <= max(lo, hi):
                right.append(f"劇本乙 {prob}%：{fmt_px(lo)}～{fmt_px(hi)} 整理消化")
            elif px_now:
                right.append(f"劇本乙 {prob}%：{fmt_px(px_now)} 附近整理消化")
            else:
                right.append(f"劇本乙 {prob}%：區間整理消化")
        else:
            seen = fmt_px(target) if target and target > px_now else ""
            neck_is_defense = bool(defense and abs(neck - defense) <= max(abs(defense) * 0.002, 0.05))
            a_px = 0.0
            for lab, piv in (getattr(res, "major_pivots", None) or []):
                if str(lab).startswith("A"):
                    try:
                        a_px = float(getattr(piv, "price", 0) or 0)
                    except (TypeError, ValueError):
                        a_px = 0.0
                    break
            if neck > px_now > 0 and not neck_is_defense:
                look = f"看 {seen}" if seen and target > neck else "再看延伸"
                right.append(f"劇本丙 {prob}%：突破頸線 {fmt_px(neck)} {look}")
            elif a_px > px_now > 0 and seen and target > a_px:
                right.append(f"劇本丙 {prob}%：突破 A頂 {fmt_px(a_px)} 看 {seen}")
            elif seen and target > px_now > 0:
                right.append(f"劇本丙 {prob}%：突破 {seen} 再看延伸")
            else:
                right.append(f"劇本丙 {prob}%：突破確認待收盤")
    right.append(f"核心防守：{fmt_px(defense) if defense else '—'}（收盤跌破即失效）")
    if shelf and lo and hi and hi > lo:
        right.append(f"前段關鍵區：{fmt_px(lo)}～{fmt_px(hi)}")
    disc = _card_clean(str(getattr(vm, "entry", "") or ""))
    for prefix in ("執行紀律：", "進場："):
        if disc.startswith(prefix):
            disc = disc[len(prefix):].lstrip("：").strip()
    right.append(f"執行紀律：{disc or '守防守觀察，收盤跌破即失效'}")
    trail = float(getattr(vm, "trailing_stop", 0) or 0)
    disp = getattr(res, "disposition", None)
    disp_on = bool(disp is not None and (getattr(disp, "is_disposition", False) or getattr(disp, "tag", "")))
    if trail > 0:
        right.append(f"延伸停利：{fmt_px(trail)}")
    elif disp_on:
        tag = str(getattr(disp, "tag", "") or getattr(disp, "post_tag", "") or "分盤處置")
        right.append(f"分盤處置：{tag}")
    return left, right
