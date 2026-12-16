# -*- coding: utf-8 -*-
"""波浪、情境圖、終端共用的唯一結構契約。圖與話筒只讀這份，不再各寫一套規則。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

FAMILIES: Tuple[str, ...] = (
    "推動浪",
    "延伸浪",
    "空頭主跌",
    "標準修正",
    "B波破底穿頭",
    "破防雙軌",
    "W底",
    "M頭",
    "頭肩底",
    "頭肩頂",
    "三角收斂",
    "楔形反轉",
    "兩分盤箱型",
)

PATTERN_BOOK: Tuple[str, ...] = (
    "DOUBLE_BOTTOM",
    "TRIPLE_BOTTOM",
    "HNS_BOTTOM",
    "COMPOUND_HNS_B",
    "ROUNDING_BOTTOM",
    "CUP_WITH_HANDLE",
    "V_BOTTOM",
    "ISLAND_BOTTOM",
    "DOUBLE_TOP",
    "TRIPLE_TOP",
    "HNS_TOP",
    "COMPOUND_HNS_T",
    "ROUNDING_TOP",
    "DIAMOND_TOP",
    "INVERTED_V",
    "ISLAND_TOP",
    "TRIANGLE_SYM",
    "TRIANGLE_ASC",
    "TRIANGLE_DESC",
    "RISING_WEDGE",
    "FALLING_WEDGE",
    "BULL_FLAG",
    "BEAR_FLAG",
    "BOX_RANGE",
)

_PATTERN_ALIAS = {
    "DOUBLE_BOTTOM": "DOUBLE_BOTTOM",
    "TRIPLE_BOTTOM": "TRIPLE_BOTTOM",
    "HS_BOTTOM": "HNS_BOTTOM",
    "ROUNDING_BOTTOM": "ROUNDING_BOTTOM",
    "CUP_HANDLE": "CUP_WITH_HANDLE",
    "DOUBLE_TOP": "DOUBLE_TOP",
    "TRIPLE_TOP": "TRIPLE_TOP",
    "HS_TOP": "HNS_TOP",
    "TRI_SYM": "TRIANGLE_SYM",
    "TRI_ASC": "TRIANGLE_ASC",
    "TRI_DESC": "TRIANGLE_DESC",
    "WEDGE_RISING": "RISING_WEDGE",
    "WEDGE_FALLING": "FALLING_WEDGE",
    "FLAG_BULL": "BULL_FLAG",
    "FLAG_BEAR": "BEAR_FLAG",
}

STRUCTURES: Tuple[str, ...] = (
    "5-3-5",
    "3-3-5",
    "5-3-5-3-5-3-5",
    "3-3-3-3-3",
    "5-3-5-3-5",
    "W-X-Y",
    "W-X-Y-X-Z",
)

SPRING_DEPTH = 0.05
SPRING_VOL = 0.8


def leg_mean_volume(df: Any, i0: int, i1: int) -> float:
    if df is None or "volume" not in getattr(df, "columns", []):
        return 0.0
    a, b = int(i0), int(i1)
    if b < a:
        return 0.0
    sl = df["volume"].astype(float).iloc[a : b + 1]
    if getattr(sl, "empty", True):
        return 0.0
    return float(sl.mean())


def b_break_kind(df: Any, prior_idx: int, a_idx: int, b_idx: int, prior_low: float, b_low: float) -> str:
    """B 波相對前低：hold 未破、spring 量縮假跌破、fail 深破或無量縮證據。"""
    if prior_low <= 0 or b_low <= 0:
        return "fail"
    if b_low > prior_low:
        return "hold"
    depth = (prior_low - b_low) / prior_low
    vol_a = leg_mean_volume(df, int(prior_idx) + 1, int(a_idx))
    vol_b = leg_mean_volume(df, int(a_idx) + 1, int(b_idx))
    if depth <= SPRING_DEPTH and vol_a > 0 and vol_b < SPRING_VOL * vol_a:
        return "spring"
    return "fail"


def split_card(pill: str, price: str) -> Tuple[str, str]:
    """標籤與價位各說一件事。價位列不再重複標籤用詞。"""
    pill_s = str(pill or "").strip()
    price_s = str(price or "").strip()
    if pill_s and pill_s in price_s:
        price_s = " ".join(price_s.replace(pill_s, " ").split())
    return pill_s, price_s


def _f(raw: Any) -> float:
    try:
        return float(raw or 0)
    except (TypeError, ValueError):
        return 0.0


def _px(v: float) -> str:
    if v <= 0:
        return "—"
    return f"{v:.2f}" if v < 1000 else f"{v:.1f}"


@dataclass
class UnifiedWaveContract:
    family: str = "兩分盤箱型"
    probability: int = 0
    structure_code: str = ""
    proofs: List[str] = field(default_factory=list)
    up_pct: float = 0.0
    down_pct: float = 0.0
    intent: str = ""
    buy_low: float = 0.0
    buy_high: float = 0.0
    win_rate: int = 0
    wait_days: int = 0
    regime: str = "趨勢推動盤"
    discipline: str = ""
    future_price: float = 0.0
    future_label: str = ""
    spring: str = ""
    alert: str = ""
    pattern_code: str = ""
    midway_plan: str = ""
    sub_progress: str = ""
    pre_exit: bool = False
    extended_wave: bool = False
    trailing_stop: float = 0.0
    rr: float = 0.0
    resonance: str = ""
    bear_note: str = ""
    batches: List[Dict[str, Any]] = field(default_factory=list)
    pattern_points: List[Dict[str, Any]] = field(default_factory=list)
    pattern_lines: List[Dict[str, Any]] = field(default_factory=list)
    vol_anchors: List[Dict[str, Any]] = field(default_factory=list)
    entry: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "family": self.family,
            "probability": int(self.probability),
            "structure_code": self.structure_code,
            "proofs": list(self.proofs),
            "up_pct": round(float(self.up_pct), 2),
            "down_pct": round(float(self.down_pct), 2),
            "intent": self.intent,
            "buy_low": self.buy_low,
            "buy_high": self.buy_high,
            "win_rate": int(self.win_rate),
            "wait_days": int(self.wait_days),
            "regime": self.regime,
            "discipline": self.discipline,
            "future_price": self.future_price,
            "future_label": self.future_label,
            "spring": self.spring,
            "alert": self.alert,
            "pattern_code": self.pattern_code,
            "midway_plan": self.midway_plan,
            "sub_progress": self.sub_progress,
            "pre_exit": self.pre_exit,
            "extended_wave": self.extended_wave,
            "trailing_stop": self.trailing_stop,
            "rr": round(float(self.rr), 2),
            "resonance": self.resonance,
            "bear_note": self.bear_note,
            "batches": list(self.batches),
            "pattern_book": list(PATTERN_BOOK),
            "pattern_points": list(self.pattern_points),
            "pattern_lines": list(self.pattern_lines),
            "vol_anchors": list(self.vol_anchors),
            "entry": self.entry,
            "families": list(FAMILIES),
            "structures": list(STRUCTURES),
        }


def _pattern_name(res: Any) -> str:
    cp = getattr(res, "chart_pattern", None)
    return str(getattr(cp, "name", "") or "")


def _family(res: Any, spring: str) -> str:
    if spring:
        return "B波破底穿頭"
    name = _pattern_name(res)
    mode = str(getattr(res, "mode", "") or "")
    badge = str(getattr(res, "title_badge", "") or "")
    blob = name + badge
    if "楔" in blob:
        return "楔形反轉"
    if "頭肩底" in name:
        return "頭肩底"
    if "頭肩頂" in name:
        return "頭肩頂"
    if "W底" in name or "雙重底" in name or "三重底" in name:
        return "W底"
    if "M頭" in name or "三重頂" in name:
        return "M頭"
    if "三角" in name:
        return "三角收斂"
    if "箱" in name or mode in ("FALLBACK_FIB_BOX", "FALLBACK_VPA"):
        return "兩分盤箱型"
    if mode == "IMPULSE_BEAR":
        return "空頭主跌"
    if "破原防守" in badge or "破防" in badge:
        return "破防雙軌"
    if "延伸" in badge:
        return "延伸浪"
    if mode in ("CORRECTIVE_ABC", "BOTTOM_ABC_BOUNCE", "MAJOR_WAVE2_PULLBACK"):
        return "標準修正"
    if mode == "IMPULSE_BULL":
        return "推動浪"
    return "兩分盤箱型"


def _structure_code(res: Any, family: str) -> str:
    notes = " ".join(
        str(getattr(leg, "structure_note", "") or "")
        for leg in (getattr(res, "all_leg_reports", None) or [])
    )
    notes += " " + " ".join(str(x) for x in (getattr(res, "stage_lines", None) or []))
    for code in ("W-X-Y-X-Z", "5-3-5-3-5-3-5", "5-3-5-3-5", "3-3-3-3-3", "3-3-5", "5-3-5", "W-X-Y"):
        if code in notes:
            return code
    if family == "三角收斂":
        return "3-3-3-3-3"
    if family in ("楔形反轉", "推動浪", "延伸浪", "空頭主跌"):
        return "5-3-5-3-5"
    if family in ("W底", "M頭", "頭肩底", "頭肩頂"):
        return "W-X-Y"
    return "5-3-5"


def _wave3_extended(res: Any) -> bool:
    prices: Dict[str, float] = {}
    for lab, piv in getattr(res, "major_pivots", None) or []:
        key = str(lab)
        for mark in ("(0)", "(1)", "(2)", "(3)"):
            if key.startswith(mark):
                prices[mark] = _f(getattr(piv, "price", 0))
    w1 = prices.get("(1)", 0) - prices.get("(0)", 0)
    w3 = prices.get("(3)", 0) - prices.get("(2)", 0)
    return w1 > 0 and w3 >= 1.618 * w1


def _future_target(res: Any, last_c: float, family: str, spring: str) -> Tuple[float, str]:
    if spring == "confirmed":
        for key, val in (getattr(res, "targets", None) or {}).items():
            if "A波前高" in str(key) or "穿頭" in str(key):
                px = _f(val)
                if px > last_c:
                    return px, "C波穿頭"
    cp = getattr(res, "chart_pattern", None)
    measured = _f(getattr(cp, "target", None)) if cp is not None else 0.0
    classic = family in ("W底", "M頭", "頭肩底", "頭肩頂", "三角收斂", "楔形反轉", "兩分盤箱型")
    if classic and measured > 0:
        return measured, "等幅"
    best = 0.0
    bear = family == "空頭主跌"
    for val in (getattr(res, "targets", None) or {}).values():
        px = _f(val)
        if px <= 0:
            continue
        if bear and (last_c <= 0 or px < last_c) and (best == 0 or px > best):
            best = px
        if not bear and (last_c <= 0 or px > last_c) and (best == 0 or px < best):
            best = px
    if best:
        return best, "主路徑"
    if measured:
        return measured, "等幅"
    return 0.0, ""


def _pattern_geometry(res: Any) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    cp = getattr(res, "chart_pattern", None)
    points: List[Dict[str, Any]] = []
    lines: List[Dict[str, Any]] = []
    if cp is None:
        return points, lines
    for i, y, lab in list(getattr(cp, "points", None) or []):
        points.append({"i": int(i), "price": float(y), "label": str(lab)})
    for item in list(getattr(cp, "lines", None) or []):
        try:
            (x0, y0), (x1, y1) = item[0]
            lines.append({
                "label": str(item[1] if len(item) > 1 else ""),
                "x0": float(x0), "y0": float(y0), "x1": float(x1), "y1": float(y1),
            })
        except (TypeError, ValueError, IndexError):
            continue
    return points, lines


def _vol_anchors(df: Any) -> List[Dict[str, Any]]:
    if df is None or getattr(df, "empty", True) or "volume" not in getattr(df, "columns", []):
        return []
    vol = df["volume"].astype(float)
    if len(vol) < 20:
        return []
    med = float(vol.tail(60).median() or 0)
    if med <= 0:
        return []
    out: List[Dict[str, Any]] = []
    dates = df["date"]
    for i in range(max(0, len(df) - 180), len(df)):
        v = float(vol.iloc[i])
        if v < med * 2.2:
            continue
        digits = "".join(ch for ch in str(dates.iloc[i]) if ch.isdigit())
        out.append({"i": int(i), "date": digits[:8], "volume": v, "close": _f(df["close"].iloc[i])})
    return out[-8:]


def _buy_zone(res: Any, last_c: float, family: str) -> Tuple[float, float, int, int, bool]:
    w4 = 0.0
    done5 = False
    for lab, piv in getattr(res, "major_pivots", None) or []:
        key = str(lab)
        if key.startswith("(4)"):
            w4 = _f(getattr(piv, "price", 0))
        if key.startswith("(5)"):
            done5 = True
    inv = _f(getattr(res, "invalidation_price", None))
    escape = bool(done5 and inv > 0 and last_c and last_c < inv)
    if escape or family in ("空頭主跌", "破防雙軌", "M頭", "頭肩頂"):
        return 0.0, 0.0, 0, 0, True
    if w4 <= 0 or (last_c and w4 >= last_c * 1.02):
        return 0.0, 0.0, 0, 0, False
    return round(w4 * 0.99, 2), round(w4 * 1.01, 2), 54, 8, False


def _regime(res: Any, last_c: float, family: str) -> str:
    inv = _f(getattr(res, "invalidation_price", None))
    if family in ("空頭主跌", "破防雙軌") or (inv and last_c and last_c < inv):
        return "恐慌破防盤"
    if family in ("兩分盤箱型", "三角收斂", "標準修正"):
        return "兩分盤震盪洗盤"
    return "趨勢推動盤"


def _discipline(regime: str, escape: bool) -> str:
    if escape or regime == "恐慌破防盤":
        return "進場：空方／破防架構，嚴守停損與減碼，禁止進場攤平"
    if regime == "兩分盤震盪洗盤":
        return "進場：兩分盤買黑不買紅，過前高不追價，目標縮至區間上緣"
    return ""


def _alert(res: Any, last_c: float, buy_low: float, buy_high: float) -> str:
    badge = str(getattr(res, "title_badge", "") or "")
    if buy_low and last_c and buy_low <= last_c <= buy_high * 1.005:
        return "黃金觀察買區"
    if "假突破" in badge:
        return "假突破殺回"
    inv = _f(getattr(res, "invalidation_price", None))
    if inv and last_c and last_c < inv:
        return "破防警戒"
    cp = getattr(res, "chart_pattern", None)
    neck = _f(getattr(cp, "neck", None)) if cp is not None else 0.0
    notes = " ".join(str(x) for x in (getattr(res, "stage_lines", None) or []))
    if neck and last_c and last_c > neck and ("帶量" in notes or "爆量" in notes):
        return "帶量突破"
    return ""


def _proofs(res: Any, family: str, extended: bool) -> List[str]:
    lines = [f"主導：{family}"]
    lines.append("第3浪已擴延，第5浪測幅收在 0.618x～1.0x" if extended else "第1、3浪未擴延，第5浪測幅含 1.618x")
    alt = str(getattr(res, "alternation_note", "") or "")
    if alt:
        lines.append(alt[:80])
    cp = getattr(res, "chart_pattern", None)
    neck = _f(getattr(cp, "neck", None)) if cp is not None else 0.0
    if neck:
        lines.append(f"突破頸線所需最小成交量 >1.3 倍，頸線 {_px(neck)}")
    inv = _f(getattr(res, "invalidation_price", None))
    if inv:
        lines.append(f"失效線 {_px(inv)}")
    return lines[:5]


def _intent(res: Any) -> str:
    mf = getattr(res, "main_force", None)
    if mf is None:
        return ""
    return "｜".join(x for x in (str(getattr(mf, "tag", "") or ""), str(getattr(mf, "detail", "") or "")) if x)


def _pattern_code(res: Any) -> str:
    cp = getattr(res, "chart_pattern", None)
    code = str(getattr(cp, "code", "") or "")
    if code in _PATTERN_ALIAS:
        return _PATTERN_ALIAS[code]
    mode = str(getattr(res, "mode", "") or "")
    if mode in ("FALLBACK_FIB_BOX", "FALLBACK_VPA"):
        return "BOX_RANGE"
    return ""


def _midway_plan(family: str, res: Any) -> str:
    cp = getattr(res, "chart_pattern", None)
    neck = _f(getattr(cp, "neck", None)) if cp is not None else 0.0
    neck_txt = f"頸線 {_px(neck)}" if neck else "頸線"
    if family in ("W底", "頭肩底") or _pattern_code(res) in ("DOUBLE_BOTTOM", "TRIPLE_BOTTOM", "HNS_BOTTOM", "ROUNDING_BOTTOM", "CUP_WITH_HANDLE"):
        return f"突破{neck_txt}後，中途預判 a-b-c 回測頸線或 3-3-5 橫盤再攻"
    if family in ("M頭", "頭肩頂") or _pattern_code(res) in ("DOUBLE_TOP", "TRIPLE_TOP", "HNS_TOP"):
        return f"跌破{neck_txt}後，中途預判 a-b-c／W-X-Y 弱勢反彈，不過頸線才進空頭浪3"
    if family == "推動浪":
        return "第4浪中途看平台或 3-3-5，守住第1浪高才續第5"
    if family == "B波破底穿頭":
        return "站回前低後，中途預判回測前低再穿 A 波高"
    return ""


def _sub_progress(res: Any) -> str:
    labels = [str(lab) for lab, _ in (getattr(res, "active_sub_pivots", None) or [])]
    if not labels:
        return ""
    last = labels[-1]
    for n in ("5", "4", "3", "2", "1"):
        if n in last:
            if n == "5":
                return "內部 5 小波走滿，背離則全出"
            return f"內部走到第{n}小波；未破前一小波高點前續抱"
    return ""


def _bear_note(res: Any, last_c: float, buy_low: float, buy_high: float) -> str:
    mode = str(getattr(res, "mode", "") or "")
    title = str(getattr(res, "title_badge", "") or "")
    done = mode == "BOTTOM_ABC_BOUNCE" or "五浪完成" in title or str(getattr(res, "spring", "") or "")
    if done:
        zone = f"{_px(buy_low)}～{_px(buy_high)}" if buy_low and buy_high else "前級次級4浪區"
        return (
            f"【禁恐慌殺低】空頭五波已近尾聲，避免市價砍在低點；反彈首要目標看{zone}，抵達再解套或分批減碼。"
            "空手不追高，抵達次級4浪壓力區不進場。"
        )
    if mode == "IMPULSE_BEAR":
        return "空頭主跌初段，嚴守停損與減碼，禁止死抱攤平"
    return ""


def _ops(res: Any, last_c: float, future_price: float, family: str, buy_low: float, buy_high: float, escape: bool) -> Dict[str, Any]:
    inv = _f(getattr(res, "invalidation_price", None))
    risk = (last_c - inv) if inv and last_c and inv < last_c else 0.0
    reward = (future_price - last_c) if future_price and last_c and future_price > last_c else 0.0
    rr = (reward / risk) if risk > 0 else 0.0
    pre_exit = bool(future_price and last_c and 0.025 <= (future_price - last_c) / future_price <= 0.035)
    extended = bool(future_price and last_c and last_c >= future_price * 1.618 and _wave3_extended(res))
    trail = buy_low if extended and buy_low else 0.0
    if rr and rr < 1.5:
        resonance = "C"
    elif rr >= 2.5 and not escape:
        resonance = "A+"
    elif not escape:
        resonance = "B"
    else:
        resonance = "C"
    batches: List[Dict[str, Any]] = []
    if buy_low and buy_high and not escape:
        mid = round((buy_low + buy_high) / 2, 2)
        batches = [
            {"label": "第一批", "price": buy_low, "ratio": 0.4},
            {"label": "第二批", "price": mid, "ratio": 0.3},
            {"label": "第三批", "price": buy_high, "ratio": 0.3},
        ]
    return {
        "pattern_code": _pattern_code(res),
        "midway_plan": _midway_plan(family, res),
        "sub_progress": _sub_progress(res),
        "pre_exit": pre_exit,
        "extended_wave": extended,
        "trailing_stop": trail,
        "rr": rr,
        "resonance": resonance,
        "bear_note": _bear_note(res, last_c, buy_low, buy_high),
        "batches": batches,
    }


def build_contract(res: Any, df: Any, last_c: float = 0.0) -> UnifiedWaveContract:
    if last_c <= 0 and df is not None and not getattr(df, "empty", True):
        last_c = _f(df["close"].iloc[-1])
    spring = str(getattr(res, "spring", "") or "")
    family = _family(res, spring)
    extended = _wave3_extended(res)
    future_price, future_label = _future_target(res, last_c, family, spring)
    points, lines = _pattern_geometry(res)
    buy_low, buy_high, win_rate, wait_days, escape = _buy_zone(res, last_c, family)
    regime = _regime(res, last_c, family)
    up = ((future_price - last_c) / last_c * 100.0) if last_c and future_price else 0.0
    inv = _f(getattr(res, "invalidation_price", None))
    down = ((last_c - inv) / last_c * 100.0) if last_c and inv and inv < last_c else 0.0
    prob = 66 if spring == "confirmed" else (62 if family in ("推動浪", "W底", "頭肩底") else 48)
    if escape:
        win_rate = 0
        wait_days = 0
    ops = _ops(res, last_c, future_price, family, buy_low, buy_high, escape)
    alert = _alert(res, last_c, buy_low, buy_high)
    if ops["pre_exit"]:
        alert = "提前3%停利預警"
    elif ops["bear_note"].startswith("【禁恐慌殺低】"):
        alert = alert or "空頭末段禁殺低"
    disp = getattr(res, "disposition", None)
    if disp is not None and getattr(disp, "is_disposition", False):
        proofs_extra = "處置期間量縮不另扣分"
    else:
        proofs_extra = ""
    proofs = _proofs(res, family, extended)
    if proofs_extra:
        proofs.append(proofs_extra)
    discipline = _discipline(regime, escape)
    if not discipline and ops["rr"] and ops["rr"] < 1.5:
        discipline = "進場：賺賠比不足 1.5，鎖死追高"
    return UnifiedWaveContract(
        family=family,
        probability=prob,
        structure_code=_structure_code(res, family),
        proofs=proofs,
        up_pct=up,
        down_pct=down,
        intent=_intent(res),
        buy_low=buy_low,
        buy_high=buy_high,
        win_rate=win_rate,
        wait_days=wait_days,
        regime=regime,
        discipline=discipline,
        future_price=future_price,
        future_label=future_label,
        spring=spring,
        alert=alert,
        pattern_code=ops["pattern_code"],
        midway_plan=ops["midway_plan"],
        sub_progress=ops["sub_progress"],
        pre_exit=ops["pre_exit"],
        extended_wave=ops["extended_wave"],
        trailing_stop=ops["trailing_stop"],
        rr=ops["rr"],
        resonance=ops["resonance"],
        bear_note=ops["bear_note"],
        batches=ops["batches"],
        pattern_points=points,
        pattern_lines=lines,
        vol_anchors=_vol_anchors(df) if df is not None else [],
        entry=discipline,
    )


def entry_discipline(res: Any, risk: Optional[Dict[str, Any]] = None) -> str:
    """進場句只看模式、徽章與已繪標題。階段日誌裡的前段空頭結束不算現況空方。"""
    risk = risk or {}
    mode = str(getattr(res, "mode", "") or "")
    face = getattr(res, "face", None) or {}
    badge = str((face.get("badge_override") or ("",))[0] or "")
    title = str(getattr(res, "title_badge", "") or "")
    try:
        from chart_audit import painted_badge
        painted = " ".join(str(x) for x in (painted_badge(res) or ()))
    except Exception:
        painted = ""
    head = " ".join((badge, title, painted))
    plan = getattr(res, "plan", None)
    alert = str(getattr(plan, "alert", "") or "")
    audit = face.get("audit") or {}
    level = str(audit.get("level") or "")
    disp = getattr(res, "disposition", None)
    notes = " ".join(str(n) for n in (getattr(res, "stage_lines", None) or []))
    alerts = " ".join(str(x) for x in (risk.get("alerts") or []))
    blob = " ".join((head, alert, notes, alerts))
    bear = mode == "IMPULSE_BEAR" or any(k in head for k in ("空方主導", "空方", "長黑"))
    broken = level in ("L1", "L2") or "破原防守" in head or "破防" in head or bool(audit.get("broken_defense"))
    if bear or broken:
        return "進場：空方／破防架構，嚴守停損與減碼，禁止進場攤平"
    if any(k in blob for k in ("量價警戒", "高風險", "假突破")):
        return "進場：防守，等待回測支撐；禁止追高"
    contract = build_contract(res, None)
    if contract.regime == "兩分盤震盪洗盤" and mode in ("FALLBACK_FIB_BOX", "FALLBACK_VPA"):
        return contract.discipline
    hot = bool(risk.get("hot"))
    disposed = bool(disp is not None and getattr(disp, "is_disposition", False))
    caution = any(k in blob for k in ("留上影", "未站穩", "出關震盪"))
    if hot or disposed or caution or "過熱" in badge or alerts:
        return "進場：減碼／防守，禁止追高"
    if "回測" in blob and not hot and not alerts:
        return "進場：回測支撐可分批觀察；破防守則停"
    wave = str(getattr(getattr(res, "active", None), "wave_name", "") or title or "當下浪")
    return f"進場：依{wave}；破防守則停"


def mark_spring(res: Any, kind: str, last_close: float, prior_low: float, a_high: float) -> None:
    """假跌破確認後主路徑改指 A 波前高，並停用均線空頭追殺。"""
    if kind != "spring":
        return
    res.spring = "confirmed" if last_close > prior_low else "watch"
    res.skip_ma_death = True
    targets = dict(getattr(res, "targets", None) or {})
    targets.setdefault("A波前高", round(float(a_high), 2))
    if res.spring == "confirmed":
        res.title_badge = "B波假跌破確認，啟動C波強彈穿頭"
        targets["C波穿頭"] = round(float(a_high), 2)
        note = "B 波量縮假跌破後帶量站回前低，主路徑指向 A 波前高"
    else:
        note = "B 波量縮假跌破（Spring），尚未站回前低，均線空頭濾網停用"
    res.targets = targets
    stage = list(getattr(res, "stage_lines", None) or [])
    if note not in stage:
        stage.append(note)
    res.stage_lines = stage
