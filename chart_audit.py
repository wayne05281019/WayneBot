"""單一分析快照、盤中優先級狀態機、出圖前 16 條體檢。

原防守與下檔支撐分開只算一次。圖表與說明讀這份快照，不再對成品文案做字串取代。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

_RETRACE_RE = re.compile(r"回撤(?:[^\d%]{0,6})?(\d+(?:\.\d+)?)%")
_DEF_RE = re.compile(r"(原防守|回測防守|移動防守|防守)\s*([0-9]+(?:\.[0-9]+)?)")
_FORBIDDEN = ("上方關卡", "求看", "失效未定", "先看收盤", "失效線=箱底", "·量價不", "已失效線")
_L1_BAN = ("正常區間", "洗盤", "中性整理", "守穩上看")


class ChartAuditError(RuntimeError):
    def __init__(self, failures: Sequence[str]):
        self.failures = list(failures)
        super().__init__("；".join(self.failures))


@dataclass
class AnalysisSnapshot:
    prev_close: float
    change_pct: float
    b_retracement_pct: float
    primary_defense: float
    primary_resistance: float
    invalidation: float
    kline_verdict: str
    market: str
    is_bearish: bool
    level: str
    level_line: str
    downside_target: float = 0.0
    downside_pct: float = 0.0
    price: float = 0.0
    low: float = 0.0
    high: float = 0.0
    lots: float = 0.0
    broke_defense: bool = False
    broken_defense: float = 0.0
    next_defense: float = 0.0
    t1_retracement_pct: float = 0.0
    price_retracement_pct: float = 0.0
    w4_low_pct: float = 0.0
    w4_now_pct: float = 0.0
    badge_title: str = ""
    badge_sub: str = ""
    false_level: float = 0.0
    watch_lines: List[str] = field(default_factory=list)
    subwave_dates: List[str] = field(default_factory=list)
    subwave_labels: List[str] = field(default_factory=list)
    y_min: float = 0.0
    t1_close: float = 0.0
    layer: int = 0
    phase_line: str = ""
    script_probs: Tuple[int, int, int] = (34, 33, 33)

    def as_meta(self) -> Dict[str, Any]:
        return {
            "change_pct": self.change_pct,
            "defense": self.primary_defense,
            "invalidation": self.invalidation,
            "market": self.market,
            "is_bearish": self.is_bearish,
            "level": self.level,
            "level_line": self.level_line,
            "kline_verdict": self.kline_verdict,
            "b_retracement_pct": self.b_retracement_pct,
            "downside_target": self.downside_target,
            "downside_pct": self.downside_pct,
            "lots": self.lots,
            "broke_defense": self.broke_defense,
            "broken_defense": self.broken_defense,
            "next_defense": self.next_defense,
            "badge": self.badge_title,
            "badge_sub": self.badge_sub,
            "false_level": self.false_level,
            "watch_text": "\n".join(self.watch_lines),
            "subwave_dates": list(self.subwave_dates),
            "subwave_labels": list(self.subwave_labels),
            "y_min": self.y_min,
            "t1_close": self.t1_close,
            "layer": self.layer,
            "price": self.price,
            "high": self.high,
            "low": self.low,
            "prev_close": self.prev_close,
            "primary_resistance": self.primary_resistance,
            "script_probs": tuple(self.script_probs),
        }


def _f(v: Any) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return 0.0
    return x if x == x else 0.0


def _fmt(v: float) -> str:
    from elliott_wave_engine import fmt_px

    return fmt_px(v)


def _pivots(res: Any) -> List[Tuple[str, Any]]:
    return [(str(k), p) for k, p in (getattr(res, "major_pivots", None) or [])]


def b_retracement_pct(res: Any, price: float) -> float:
    """B／第2浪回撤只除一次：波段高到起點。超過 120 視為分母錯誤，回 0 讓閘門擋下假數字。"""
    majors = _pivots(res)
    by = {k: p for k, p in majors}
    top = start = None
    if "A" in by:
        a = by["A"]
        lows = [p for k, p in majors if getattr(p, "kind", "") == "L" and int(getattr(p, "idx", 0)) < int(a.idx)]
        if lows:
            top, start = a, lows[-1]
    if top is None:
        highs = [p for _k, p in majors if getattr(p, "kind", "") == "H"]
        lows = [p for _k, p in majors if getattr(p, "kind", "") == "L"]
        if highs and lows:
            top = max(highs, key=lambda p: _f(p.price))
            start = min(lows, key=lambda p: int(getattr(p, "idx", 0)))
            if int(getattr(start, "idx", 0)) > int(getattr(top, "idx", 0)):
                start = min(lows, key=lambda p: _f(p.price))
    if top is None or start is None:
        return 0.0
    leg = _f(top.price) - _f(start.price)
    if leg <= 0:
        return 0.0
    measure = _f(price)
    b = by.get("B")
    if b is not None:
        measure = min(measure, _f(b.price)) if measure else _f(b.price)
    ret = (_f(top.price) - measure) / leg * 100.0
    if ret < 0 or ret > 120.0:
        return 0.0
    return round(ret, 1)


def _market_zh(raw: str) -> str:
    u = str(raw or "")
    if u in ("EM", "興櫃", "EMERGING", "ROTC"):
        return "興櫃"
    if u in ("TWO", "上櫃", "TPEX", "OTC"):
        return "上櫃"
    return "上市"


def _wave3_low(res: Any) -> float:
    """空頭推動浪的破位分界只認主浪 (3) 低點。"""
    for lab, piv in _pivots(res):
        if str(lab).startswith("(3)") and str(getattr(piv, "kind", "")) == "L":
            return _f(getattr(piv, "price", None))
    return 0.0


def _bias_of(res: Any) -> str:
    return "bearish" if _is_bearish(res) else "bullish"


def _is_bearish(res: Any) -> bool:
    mode = str(getattr(res, "mode", "") or "")
    title = str(getattr(res, "title_badge", "") or "")
    pat = getattr(res, "chart_pattern", None)
    side = str(getattr(pat, "side", "") or "")
    if mode in ("BOTTOM_ABC_BOUNCE", "MAJOR_WAVE2_PULLBACK", "IMPULSE_BULL"):
        return side == "bear"
    return mode == "IMPULSE_BEAR" or side == "bear" or ("空頭" in title and "反彈" not in title)


def _sub_pairs(res: Any) -> List[Tuple[str, Any]]:
    out: List[Tuple[str, Any]] = []
    for item in getattr(res, "active_sub_pivots", None) or []:
        if isinstance(item, tuple) and len(item) == 2:
            out.append((str(item[0]), item[1]))
        else:
            out.append(("", item))
    return out


def _piv_date(piv: Any) -> str:
    ds = str(getattr(piv, "date_str", "") or getattr(piv, "t", "") or "")
    digits = "".join(ch for ch in ds if ch.isdigit())
    if len(digits) >= 8:
        return digits[:8]
    if len(digits) == 4:
        return "2026" + digits
    return ""


def _chrono_relabel(pairs: Sequence[Tuple[str, Any]]) -> List[Tuple[str, Any]]:
    """同一前綴的 a/b/c 依日期重排，較早的轉折用較前的字母。"""
    out = list(pairs)
    groups: Dict[str, List[Tuple[str, int]]] = {}
    for i, (lab, piv) in enumerate(out):
        m = re.match(r"^(.*?-)([a-c])$", str(lab).strip(), re.I)
        if not m:
            continue
        groups.setdefault(m.group(1), []).append((_piv_date(piv) or "99999999", i))
    for prefix, rows in groups.items():
        rows = sorted(rows)
        for n, (_d, idx) in enumerate(rows):
            _lab, piv = out[idx]
            out[idx] = (f"{prefix}{chr(ord('a') + n)}", piv)
    return out


def _subwave_dates(res: Any) -> List[str]:
    return [d for _lab, piv in _sub_pairs(res) if (d := _piv_date(piv))]


def _subwave_labels(res: Any) -> List[str]:
    out: List[str] = []
    for lab, piv in _sub_pairs(res):
        d = _piv_date(piv)
        if lab and d:
            out.append(f"{lab}:{d}")
    return out


def _layer_of(res: Any) -> int:
    mode = str(getattr(res, "mode", "") or "")
    blob = " ".join(str(x) for x in (getattr(res, "stage_lines", None) or [])[:8])
    if mode == "BOTTOM_ABC_BOUNCE" or "第2層" in blob or "底部ABC" in blob or "底部 A" in blob:
        return 2
    if mode in ("IMPULSE_BULL", "IMPULSE_BEAR", "MAJOR_WAVE2_PULLBACK") or getattr(res, "wave4_state", None) is not None:
        return 1
    return 0


def _w4_pair(res: Any, price: float) -> Tuple[float, float]:
    """第 4 浪低點回撤、現價回撤，分母用第 3 浪（(2) 低到 (3) 高）。"""
    by = {str(k).strip(): p for k, p in _pivots(res)}
    top = start = None
    for key, piv in by.items():
        if key.startswith("(3)") or key.startswith("（3）"):
            top = piv
        elif key.startswith("(2)") or key.startswith("（2）"):
            start = piv
    if top is None or start is None:
        return 0.0, 0.0
    leg = _f(top.price) - _f(start.price)
    if leg <= 0:
        return 0.0, 0.0
    low_px = _f(price)
    for key, piv in by.items():
        if key.startswith("(4)") or key.startswith("（4）"):
            low_px = min(low_px, _f(piv.price)) if low_px else _f(piv.price)
    deep = (_f(top.price) - low_px) / leg * 100.0
    now = (_f(top.price) - _f(price)) / leg * 100.0
    if deep < 0 or deep > 120 or now < 0 or now > 120:
        return 0.0, 0.0
    return round(deep, 1), round(now, 1)


def _retrace_phrase(res: Any, layer: int) -> str:
    """B 波回撤只留在第 2 層底部 ABC。"""
    if layer == 2:
        return "B 波回撤"
    mode = str(getattr(res, "mode", "") or "")
    title = " ".join([
        str(getattr(res, "title_badge", "") or ""),
        " ".join(str(x) for x in (getattr(res, "stage_lines", None) or [])[:6]),
    ])
    if mode == "IMPULSE_BEAR" or "空頭推動" in title:
        return ""
    if mode == "IMPULSE_BULL" or "第4浪" in title or "第 4 浪" in title or getattr(res, "wave4_state", None) is not None:
        return "W4 回撤 W3"
    if mode == "MAJOR_WAVE2_PULLBACK" or "大浪" in title or "大(2)" in title:
        if "大浪" in title or "(II)" in title or "（II）" in title:
            return "大浪(2)回撤"
        return "大(2)回撤"
    return ""


def _fib_nums(res: Any) -> List[Tuple[str, float]]:
    out: List[Tuple[str, float]] = []
    for key, val in (getattr(res, "fib_levels", None) or {}).items():
        v = _f(val)
        if v > 0:
            out.append((str(key), v))
    return out


def _t1_primary_defense(res: Any, t1_close: float) -> float:
    """T-1 鎖定的單一原防守。必須在 T-1 收盤之下或等於收盤。頸線、B 波反彈壓力、箱型 0.382 不算。"""
    if t1_close <= 0:
        return 0.0
    cap = t1_close * 1.001
    found: List[float] = []
    plan = getattr(res, "plan", None)
    trail = _f(getattr(plan, "trail_stop", None)) if plan is not None else 0.0
    if 0 < trail <= cap:
        found.append(trail)
    if str(getattr(res, "mode", "") or "") == "BOTTOM_ABC_BOUNCE":
        for lab, piv in _pivots(res):
            if lab == "B" and str(getattr(piv, "kind", "")) == "L":
                val = _f(getattr(piv, "price", None))
                if 0 < val <= cap:
                    found.append(val)
    return max(found) if found else 0.0


def _split_defense(
    res: Any, price: float, low: float, invalidation: float, downside: float, t1_close: float,
) -> Tuple[float, float, float]:
    """破原防守只認 t1_primary_defense：現價與低點都嚴格低於它，且它原本 <= T-1 收盤。"""
    primary = _t1_primary_defense(res, t1_close)
    if downside and primary and abs(primary - downside) <= max(downside, 1.0) * 0.012:
        primary = 0.0
    broken = primary if primary and price < primary and low < primary else 0.0
    nxt = primary if primary and primary < price else 0.0
    if broken and invalidation and invalidation < price:
        if not downside or abs(invalidation - downside) > max(downside, 1.0) * 0.012:
            nxt = invalidation
    ref = primary if primary and primary <= price * 1.002 else 0.0
    return broken, nxt, ref or nxt


def _resistance(res: Any, price: float) -> float:
    cands: List[float] = []
    for key, val in (getattr(res, "fib_levels", None) or {}).items():
        if any(s in str(key) for s in ("壓", "箱頂", "前高", "0.618")):
            v = _f(val)
            if v > price:
                cands.append(v)
    for val in (getattr(res, "targets", None) or {}).values():
        v = _f(val)
        if v > price * 1.002:
            cands.append(v)
    pat = getattr(res, "chart_pattern", None)
    neck = _f(getattr(pat, "neck", None)) if pat is not None else 0.0
    if neck > price:
        cands.append(neck)
    return min(cands) if cands else 0.0


def _false_level(res: Any, price: float, low: float, high: float) -> float:
    """被越過後又殺回的結構壓力。結構費波優先於貼著最高價的轉折，不拿今日最高價充數。"""
    fibs: List[float] = []
    others: List[float] = []

    def _hit(v: float) -> bool:
        return bool(v) and low < v <= high and price < v * 0.998 and v < high * 0.997

    for _key, val in list((getattr(res, "fib_levels", None) or {}).items()) + list((getattr(res, "targets", None) or {}).items()):
        v = _f(val)
        if _hit(v):
            fibs.append(v)
    for lab, piv in _pivots(res):
        v = _f(getattr(piv, "price", None))
        if _hit(v) and (str(lab) in ("A", "(3)", "(5)", "(1)") or "前高" in str(lab) or "壓" in str(lab)):
            others.append(v)
    pat = getattr(res, "chart_pattern", None)
    neck = _f(getattr(pat, "neck", None)) if pat is not None else 0.0
    if _hit(neck):
        fibs.append(neck)
    if fibs:
        return min(fibs)
    return max(others) if others else 0.0


def _downside(res: Any, price: float) -> float:
    pat = getattr(res, "chart_pattern", None)
    tgt = _f(getattr(pat, "target", None)) if pat is not None else 0.0
    if tgt and tgt < price * 0.997:
        return tgt
    below = [_f(v) for v in (getattr(res, "targets", None) or {}).values() if 0 < _f(v) < price * 0.997]
    return min(below) if below else 0.0


def _limit_pair(ref: float, market: str) -> Tuple[float, float]:
    if market == "興櫃" or ref <= 0:
        return 0.0, 0.0
    from intraday_dual_track import limit_prices

    return limit_prices(ref)


def _gap_pct(price: float, basis: float) -> float:
    if basis <= 0:
        return 0.0
    return (price - basis) / basis * 100.0


def _short(text: str, n: int = 14) -> str:
    s = str(text or "").strip()
    if len(s) <= n:
        return s
    cut = s[:n]
    for sep in (" ", "｜", "，", "。"):
        i = cut.rfind(sep)
        if i >= 6:
            return cut[:i]
    return cut


def build_snapshot(res: Any, quote: Any) -> AnalysisSnapshot:
    price = _f(getattr(quote, "price", None) or getattr(quote, "close", None))
    prev = _f(getattr(quote, "ref_price", None) or getattr(quote, "t1_close", None))
    chg = _f(getattr(quote, "chg_pct", None))
    if not chg and prev:
        chg = (price - prev) / prev * 100.0
    market = _market_zh(str(getattr(quote, "market", "") or ""))
    inv = _f(getattr(res, "invalidation_price", None))
    bear = _is_bearish(res)
    down = _downside(res, price)
    if not bear:
        pat = getattr(res, "chart_pattern", None)
        if not (pat is not None and str(getattr(pat, "side", "")) == "bear"):
            down = 0.0
    low = _f(getattr(quote, "low", None)) or price
    high = _f(getattr(quote, "high", None)) or price
    t1_close = _f(getattr(quote, "t1_close", None)) or prev
    broken, nxt, ref = _split_defense(res, price, low, inv, down if bear else 0.0, t1_close)
    resist = _resistance(res, price)
    lots = _f(getattr(quote, "cum_lots", None) or getattr(quote, "lots", None))
    retr = b_retracement_pct(res, min(price, low) if low else price)
    price_ret = b_retracement_pct(res, price)
    t1_low = _f(getattr(quote, "t1_low", None))
    t1_ret = b_retracement_pct(res, t1_low) if t1_low else retr
    false_lv = 0.0 if bear else _false_level(res, price, low, high)
    level, line, verdict, title, sub = _classify(
        res, quote, market, price, low, high, chg, inv, broken, ref, resist, bear, lots, false_lv, nxt,
    )
    down_pct = (down - price) / price * 100.0 if down and price else 0.0
    audit = AnalysisSnapshot(
        prev_close=prev, change_pct=round(chg, 2), b_retracement_pct=retr,
        primary_defense=nxt if level in ("L1", "L2") and nxt else (ref or nxt),
        primary_resistance=resist, invalidation=inv,
        kline_verdict=verdict, market=market, is_bearish=bear, level=level, level_line=line,
        downside_target=down if bear else 0.0, downside_pct=round(down_pct, 1) if bear else 0.0,
        price=price, low=low, high=high, lots=lots,
        broke_defense=bool(ref and low < ref),
        broken_defense=broken, next_defense=nxt, t1_retracement_pct=t1_ret,
        price_retracement_pct=price_ret,
        w4_low_pct=(w4p := _w4_pair(res, price))[0],
        w4_now_pct=w4p[1],
        badge_title=title, badge_sub=_short(sub), false_level=false_lv,
        subwave_dates=_subwave_dates(res), subwave_labels=_subwave_labels(res),
        t1_close=t1_close, layer=_layer_of(res),
    )
    audit.floor_word = "箱底" if _is_box_floor(res, inv) else "失效線"
    audit.retrace_phrase = _retrace_phrase(res, audit.layer)
    audit.watch_lines = _watch_lines(audit, quote)
    return audit


def _classify(res, quote, market, price, low, high, chg, inv, broken, ref, resist, bear, lots, false_lv, nxt):
    ref_px = _f(getattr(quote, "ref_price", None))
    up_lim, dn_lim = _limit_pair(ref_px, market)
    t1_low = _f(getattr(quote, "t1_low", None))
    opened = (not market == "興櫃") and bool(dn_lim) and low <= dn_lim * 1.004 and price >= dn_lim * 1.015
    locked_dn = (not market == "興櫃") and bool(dn_lim) and price <= dn_lim + 1e-6 and low >= dn_lim - 1e-6
    locked_up = (not market == "興櫃") and bool(up_lim) and price >= up_lim * 0.998
    today_red = chg > 0.05 or opened
    neck = _f(getattr(getattr(res, "chart_pattern", None), "neck", None))
    t1_close = _f(getattr(quote, "t1_close", None))
    mode = str(getattr(res, "mode", "") or "")
    if bear and inv and price > inv:
        return (
            "L5", f"現價站回失效線 {_fmt(inv)}｜空頭化解觀察", "站回失效線",
            "空頭化解觀察", f"站回 {_fmt(inv)}",
        )
    already_under = bool(inv and t1_close and t1_close < inv)
    if (not bear) and inv and price < inv and not already_under:
        return (
            "L1", f"警戒：盤中已跌破結構失效線 {_fmt(inv)}", "破結構失效線",
            "破結構失效", f"失效 {_fmt(inv)}",
        )
    if locked_dn and not today_red:
        return (
            "L1", f"警戒：當日跌停鎖死 {_fmt(dn_lim)}", "跌停鎖死",
            "當日跌停鎖死", "防尾盤續鎖",
        )
    under_neck = neck or (inv if already_under else 0.0)
    sat_under = bool(under_neck and price < under_neck and t1_close and t1_close < under_neck and lots < 20 and 0 <= chg < 3)
    if mode == "IMPULSE_BEAR":
        w3 = _wave3_low(res)
        prior_break = bool(w3 and low < w3 and price < w3)
        prior_px = w3
    else:
        prior_break = bool(bear and t1_low > 0 and low < t1_low and price < t1_low)
        prior_px = t1_low
    neck_already = bool(under_neck and t1_close and t1_close < under_neck)
    if sat_under and (not broken or (neck_already and under_neck and abs(broken - under_neck) <= max(under_neck, 1) * 0.02)):
        return (
            "L6", f"續處頸線下方偏空觀察（頸線 {_fmt(neck or under_neck)}）", "頸線下偏空",
            "頸線下偏空", "量能不足",
        )
    bear_floor = _wave3_low(res) if mode == "IMPULSE_BEAR" else broken
    broken_ok = bool(broken and price < broken and low < broken and t1_close and broken <= t1_close * 1.001)
    if mode == "IMPULSE_BEAR":
        broken_ok = bool(bear_floor and price < bear_floor and low < bear_floor)
        broken = bear_floor
    if broken_ok:
        gap = (broken - price) / broken * 100.0
        if bear:
            return (
                "L2", f"警戒：空頭結構跌破前低 {_fmt(broken)}（距防守 -{gap:.1f}%）", "破前低",
                "破前低警戒", f"破 {_fmt(broken)}",
            )
        return (
            "L2", f"警戒：盤中已跌破原防守 {_fmt(broken)}（距防守 -{gap:.1f}%）", "破位防守警戒",
            "破原防守警戒", f"破 {_fmt(broken)}",
        )
    if prior_break:
        pat_name = str(getattr(getattr(res, "chart_pattern", None), "name", "") or "")
        if "旗" in pat_name and neck:
            return (
                "L2", f"警戒：空頭旗型跌破頸線 {_fmt(neck)}", "破頸線",
                "旗型破頸線", f"破 {_fmt(neck)}",
            )
        tail = "｜空頭第 5 浪展開警戒" if mode == "IMPULSE_BEAR" else ""
        return (
            "L2", f"警戒：盤中跌破前低 {_fmt(prior_px)}{tail}", "破前低",
            "破前低警戒", f"破 {_fmt(prior_px)}",
        )
    disp = getattr(res, "disposition", None)
    is_disp = disp is not None and getattr(disp, "is_disposition", False)
    if opened:
        return (
            "L3", f"打開跌停爆量換手｜低點曾觸 {_fmt(dn_lim)}，現價 {_fmt(price)}", "打開跌停爆量換手",
            "打開跌停換手", "待收盤確認",
        )
    if locked_up or (is_disp and chg >= 9):
        word = "處置漲停鎖死表態" if is_disp or "處置" in str(getattr(res, "title_badge", "")) else "漲停鎖死表態"
        return "L3", word, word, "處置漲停鎖死" if "處置" in word else "漲停鎖死", "防盤中打開"
    if false_lv and not bear:
        return (
            "L4", f"盤中假突破 {_fmt(false_lv)} 遇壓拉回", "假突破殺回",
            "假突破殺回", f"壓 {_fmt(false_lv)}",
        )
    if (not bear) and resist and price > resist:
        return (
            "L4", f"盤中突破 {_fmt(resist)}｜待收盤站穩確認", "突破關卡",
            "突破關卡", f"過 {_fmt(resist)}",
        )
    if ref and low < ref and price >= ref:
        return (
            "L5", f"曾破原防守 {_fmt(ref)} 已站回｜防尾盤再破", "曾破站回",
            "曾破防守站回", "防尾盤再破",
        )
    return "L6", "正常區間", "正常區間", "", ""


def _watch_lines(audit: AnalysisSnapshot, quote: Any) -> List[str]:
    d = str(getattr(quote, "today", "") or "")
    ts = str(getattr(quote, "quote_ts", "") or "")
    head = ""
    if d and ts:
        head = f"報價 {d[4:6]}/{d[6:8]} {ts}｜現價 {_fmt(audit.price)}（{audit.change_pct:+.2f}%）"
    close_at = "15:00" if audit.market == "興櫃" else "13:30"
    if audit.level == "L3" and "漲停" in audit.kline_verdict:
        tail = "防盤中打開"
    elif audit.level in ("L1", "L2", "L5") or audit.is_bearish:
        tail = "防盤中假跌破／尾盤再破"
    elif audit.level == "L4" and "突破" in audit.kline_verdict and "假" not in audit.kline_verdict:
        tail = "防盤中假突破"
    else:
        tail = "以收盤確認"
    frozen = str(getattr(getattr(quote, "mode", None), "mode", "") or "") == "B"
    if audit.market == "興櫃" or frozen:
        stamp = f"最終以 {close_at} 收盤確認"
    else:
        stamp = f"收盤確認以 {close_at} 為準。{tail}"
    lines: List[str] = [ln for ln in (head, stamp, audit.level_line) if ln]
    if audit.level == "L2" and audit.broken_defense:
        lines.append(f"往上盯緊站回 {_fmt(audit.broken_defense)}")
        lines.append(f"收盤站回 {_fmt(audit.broken_defense)} 才解除警戒")
    reclaim = audit.broken_defense if audit.level == "L2" else 0.0
    if audit.level == "L1" and audit.invalidation and audit.invalidation > audit.price:
        lines.append(f"往上盯緊站回失效線 {_fmt(audit.invalidation)}")
        reclaim = audit.invalidation
    nxt = audit.next_defense if audit.next_defense and audit.next_defense <= audit.price * 1.0001 else audit.primary_defense
    if nxt and nxt <= audit.price * 1.0001 and (not audit.downside_target or abs(nxt - audit.downside_target) > max(nxt, 1) * 0.01):
        if not reclaim or abs(nxt - reclaim) > max(nxt, 1) * 0.004:
            lines.append(f"距下方最近有效防守 {_fmt(nxt)} {_gap_pct(audit.price, nxt):+.1f}%")
    if audit.invalidation and audit.invalidation < audit.price and audit.level == "L2":
        lines.append(f"下檔看失效線 {_fmt(audit.invalidation)}（距失效 {_gap_pct(audit.price, audit.invalidation):+.1f}%）")
    if audit.is_bearish and audit.downside_target and audit.downside_pct < 0:
        lines.append(f"下看風險目標 {_fmt(audit.downside_target)}（{audit.downside_pct:.1f}%）")
    phrase = str(getattr(audit, "retrace_phrase", "") or "")
    if phrase and (audit.t1_retracement_pct or audit.b_retracement_pct):
        t1 = audit.t1_retracement_pct
        live = audit.b_retracement_pct
        base = t1 or live
        deep = max(t1, live)
        now_ret = audit.price_retracement_pct or live
        w4_deep = float(getattr(audit, "w4_low_pct", 0) or 0)
        w4_now = float(getattr(audit, "w4_now_pct", 0) or 0)
        if phrase.startswith("W4") and w4_deep and w4_now and abs(w4_deep - w4_now) > 0.4:
            lines.append(f"W4 低點回撤 {w4_deep:.1f}%（現價回撤 {w4_now:.1f}%）")
        elif phrase.startswith("W4") and deep and now_ret and abs(deep - now_ret) > 0.4:
            lines.append(f"W4 低點回撤 {deep:.1f}%（現價回撤 {now_ret:.1f}%）")
        elif t1 and live and live > t1 + 0.4:
            lines.append(f"{phrase} {t1:.1f}%（盤中即時擴大至 {live:.1f}%）")
        elif base > 78.6:
            shown = max(base, now_ret or 0)
            lines.append(f"{phrase} {base:.1f}% > 78.6%（盤中即時擴大至 {shown:.1f}%）")
        elif base:
            lines.append(f"{phrase} {base:.1f}%")
    if audit.level == "L3" and "漲停" in audit.kline_verdict:
        lines.append("處置漲停鎖死中，不追價待收盤確認" if "處置" in audit.kline_verdict else "漲停鎖死中，不追價待收盤確認")
    overhead = bool(audit.invalidation and audit.t1_close and audit.invalidation > audit.t1_close * 1.001)
    floor_lost = bool(audit.invalidation and audit.price < audit.invalidation and not overhead)
    word = str(getattr(audit, "floor_word", "") or "失效線")
    if floor_lost and audit.level in ("L1", "L2"):
        lines.append(f"已失守{word} {_fmt(audit.invalidation)}，未站回前不接刀")
    elif audit.is_bearish and audit.level in ("L1", "L2") and audit.downside_target:
        lines.append(f"破位偏空續看等幅目標 {_fmt(audit.downside_target)}，嚴禁摸底接刀")
    if audit.level == "L6" and "頸線" in audit.level_line:
        lines.append(f"待 {close_at} 收盤確認跌破")
        neck_m = re.search(r"頸線\s*([0-9]+(?:\.[0-9]+)?)", audit.level_line)
        if neck_m:
            lines.append(f"站回 {neck_m.group(1)} 才解除")
    if "反轉長黑" in audit.kline_verdict:
        lines.append("反轉長黑殺回，不慶祝突破")
        hold = audit.primary_defense if audit.primary_defense and audit.primary_defense < audit.price else 0.0
        if hold:
            lines.append(f"待 {close_at} 收盤確認是否守穩 {_fmt(hold)}")
    # 去重，同句最多一次
    out: List[str] = []
    for ln in lines:
        if ln and ln not in out and _direction_ok(ln, audit.price, audit.is_bearish):
            out.append(ln)
    return out


def _direction_ok(text: str, price: float, bearish: bool) -> bool:
    """往上站回必須高於現價，下看必須低於現價，箱內必須包住現價。空頭不寫跌破失效線。"""
    if price <= 0:
        return True
    if bearish and ("跌破失效" in text or "破結構失效" in text or re.search(r"觸及失效", text)):
        return False
    m = re.search(r"(?:往上盯緊站回(?:失效線)?|收盤站回)\s*([0-9]+(?:\.[0-9]+)?)", text)
    if m and float(m.group(1)) <= price * 1.001:
        return False
    m = re.search(r"下看(?:風險目標)?\s*([0-9]+(?:\.[0-9]+)?)", text)
    if m and float(m.group(1)) >= price * 0.999:
        return False
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*[~～]\s*([0-9]+(?:\.[0-9]+)?)\s*箱內", text)
    if m:
        a, b = float(m.group(1)), float(m.group(2))
        if a >= b or not (a <= price <= b):
            return False
    return True


def _drop_lines(text: str, audit: AnalysisSnapshot) -> str:
    """整行丟棄矛盾句。不對剩下的句子做字串取代。"""
    raw_lines = (text or "").split("\n")
    drop_wave4 = any("箱型" in ln for ln in raw_lines)
    kept: List[str] = []
    for raw in raw_lines:
        ln = raw.strip()
        body = ln[2:].strip() if ln.startswith("· ") else ln
        if not body:
            kept.append(raw)
            continue
        if audit.level_line and (body == audit.level_line or body.endswith(audit.level_line)):
            continue
        if drop_wave4 and re.search(r"4-[abc]", body):
            continue
        if any(w in body for w in ("紀律：不印", "下檔另計", "不放進回測防守", "上方關卡", "求看", "失效未定", "先看收盤", "失效線=箱底", "·量價不", "已失效線")):
            continue
        if body.endswith(("→", "｜", "，", "；", "（）")) or "（）" in body or body.endswith("收盤未解除前") or body.endswith("不看盤中；"):
            continue
        if re.fullmatch(r"第4浪狀態：\s*[|｜]?\s*", body):
            continue
        if re.search(r"(\d+(?:\.\d+)?)%\s*>\s*78\.6%", body):
            val = float(re.search(r"(\d+(?:\.\d+)?)%\s*>\s*78\.6%", body).group(1))
            if val <= 78.6:
                continue
        today_locked = audit.level == "L1" and "跌停" in audit.kline_verdict
        if "跌停鎖死" in body and not today_locked:
            continue
        if audit.change_pct > 0 and "價跌且量縮" in body:
            continue
        if audit.change_pct < 0 and "多頭控盤健康" in body:
            continue
        if "長黑" in audit.kline_verdict and "多頭控盤健康" in body:
            continue
        if audit.level in ("L1", "L2") and "多頭控盤健康" in body:
            continue
        if "假突破" in audit.level_line and "曾破" in body:
            continue
        if "曾破" in audit.level_line and "假突破" in body:
            continue
        if audit.is_bearish and "假突破" in body:
            continue
        if audit.is_bearish and re.search(r"跌破失效|觸及失效|跌破結構失效", body):
            continue
        if audit.level == "L1" and any(w in body for w in _L1_BAN):
            continue
        if audit.level in ("L1", "L2") and "待收盤站穩確認" in body:
            continue
        if audit.layer != 2 and "B 波回撤" in body:
            continue
        if (audit.is_bearish or (audit.invalidation and audit.price < audit.invalidation)) and re.search(r"失效線.{0,16}止穩", body):
            continue
        if "頸線" in audit.level_line and "待收盤站穩確認" in body:
            continue
        if audit.level in ("L1", "L2", "L3") and any(w in body for w in ("洗盤觀察期", "守穩上看", "正常區間")):
            continue
        if audit.change_pct >= 5 and any(w in body for w in ("洗盤觀察期", "區間中段")):
            continue
        if (audit.is_bearish or audit.level in ("L1", "L2")) and "區間內波動，非停損訊號" in body:
            continue
        if body.startswith("回測防守：") and any(tok in body for tok in ("0.382", "0.500", "0.618")):
            if audit.primary_defense and _fmt(audit.primary_defense) not in body:
                continue
        if "回測防守" in body and re.search(r"\+\d+(?:\.\d+)?%", body) and audit.is_bearish:
            continue
        if audit.is_bearish and audit.downside_target and "回測防守" in body:
            toks = {f"{audit.downside_target:.1f}", f"{audit.downside_target:.2f}", _fmt(audit.downside_target)}
            if any(t in body for t in toks):
                continue
        if "跌破" in body and "待收盤站穩確認" in body:
            continue
        if "長黑" in audit.kline_verdict and "留長上影" in body:
            continue
        vals = [float(x) for x in _RETRACE_RE.findall(body)]
        allowed = {v for v in (audit.b_retracement_pct, audit.t1_retracement_pct, audit.price_retracement_pct, audit.w4_low_pct, audit.w4_now_pct) if v}
        if vals and any(v > 120 for v in vals):
            continue
        if vals and allowed and any(all(abs(v - a) > 0.2 for a in allowed) for v in vals):
            continue
        if audit.market == "興櫃" and any(w in body for w in ("跌停", "漲停", "13:30")):
            continue
        if audit.market == "興櫃" and audit.lots < 20 and "帶量" in body:
            continue
        kept.append(raw)
    return "\n".join(kept)


def _lock_probs(a: int, b: int, c: int) -> Tuple[int, int, int]:
    """三個整數鎖在 10～75，加總 100。"""
    vals = [int(a), int(b), int(c)]
    for _ in range(16):
        vals = [min(75, max(10, v)) for v in vals]
        gap = 100 - sum(vals)
        if gap == 0:
            return vals[0], vals[1], vals[2]
        step = 1 if gap > 0 else -1
        order = sorted(range(3), key=lambda i: vals[i], reverse=gap < 0)
        for i in order:
            if gap == 0:
                break
            room = (75 - vals[i]) if gap > 0 else (vals[i] - 10)
            take = min(abs(gap), room)
            vals[i] += step * take
            gap -= step * take
    return vals[0], vals[1], vals[2]


def compute_scenario_probabilities(
    res: Any, audit: AnalysisSnapshot, intent: Any = None, us_pct: float = 0.0,
) -> Tuple[int, int, int]:
    """甲＝風險、乙＝區間、丙＝條件翻多。只讀快照，不改防守、失效線、目標或徽章。"""
    a, b, c = 34, 33, 33
    verdict = str(audit.kline_verdict or "")
    if audit.level in ("L1", "L2") or audit.broke_defense:
        a, b, c = a + 18, b - 6, c - 12
    elif "漲停" in verdict or (audit.level == "L3" and any(w in verdict for w in ("站上", "突破", "鎖"))):
        a, b, c = a - 10, b - 4, c + 14
    elif audit.level in ("L5", "L6"):
        a, b, c = a - 8, b + 14, c - 6
    tag = str(getattr(intent, "tag", "") or "")
    blob = tag + verdict
    if any(k in blob for k in ("低檔承接", "攻擊", "吃貨")):
        a, b, c = a - 4, b - 2, c + 6
    if any(k in blob for k in ("長上影", "遇壓", "空方", "長黑")):
        a, b, c = a + 8, b - 2, c - 6
    price = audit.price or 0.0
    up = audit.primary_resistance or 0.0
    down = audit.primary_defense or audit.invalidation or 0.0
    if price and up > price and 0 < down < price:
        up_r = (up - price) / price
        dn_r = (price - down) / price
        if dn_r > up_r * 1.35:
            a, c = a + 5, c - 5
        elif up_r > dn_r * 1.35:
            c, a = c + 5, a - 5
    if us_pct >= 0.4:
        c, a = c + 4, a - 4
    elif us_pct <= -0.4:
        a, c = a + 4, c - 4
    return _lock_probs(a, b, c)


def _vol_ratio_3(df: Any) -> Optional[float]:
    if df is None or "volume" not in getattr(df, "columns", []):
        return None
    vols = []
    for raw in df["volume"].tolist():
        try:
            v = float(raw)
        except (TypeError, ValueError):
            continue
        if v > 0:
            vols.append(v)
    if len(vols) < 8:
        return None
    near = vols[-3:]
    base = vols[-23:-3] or vols[:-3]
    if not base or sum(base) <= 0:
        return None
    return (sum(near) / len(near)) / (sum(base) / len(base))


_HUANG_NINE = "五波後破底，升級九波空頭延伸警戒，嚴禁左側攤平接刀"
_HUANG_BOX = "區間中段空間受限，僅貼近防守下緣才具風險報酬比，中段不追不摸"


def _long_black_bar(df: Any) -> bool:
    """最後一根實體長黑、上影很短：空方主導，不能當成量縮健康回測。"""
    if df is None or getattr(df, "empty", True):
        return False
    try:
        row = df.iloc[-1]
        o, h, lo, c = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
    except (KeyError, TypeError, ValueError, IndexError):
        return False
    prev = o
    try:
        if len(df) > 1:
            prev = float(df.iloc[-2]["close"])
    except (KeyError, TypeError, ValueError, IndexError):
        prev = o
    return _bar_long_black(o, h, lo, c, prev)


def _bar_long_black(o: float, h: float, lo: float, c: float, prev: float) -> bool:
    rng = h - lo
    if rng <= 0 or c >= o:
        return False
    body = abs(c - o) / rng
    upper = (h - max(o, c)) / rng
    close_pos = (c - lo) / rng
    chg = (c - prev) / prev if prev else 0.0
    from elliott_wave_engine import is_bearish_marubozu

    classic = body >= 0.60 and upper <= 0.25
    return classic or bool(is_bearish_marubozu(c - o, body, close_pos, chg))


def append_huang_notes(res: Any, df: Any, audit: Optional[AnalysisSnapshot]) -> None:
    """量價濾網只補一句。不改防守價、失效線、目標價、徽章。"""
    if audit is None:
        return
    inv = getattr(res, "invalidation_price", None)
    defense = audit.primary_defense
    badge = (audit.badge_title, audit.badge_sub)
    targets = dict(getattr(res, "targets", None) or {})
    notes: List[str] = []
    mode = str(getattr(res, "mode", "") or "")
    price = audit.price or 0.0
    b_low = 0.0
    for lab, piv in _pivots(res):
        if lab == "B":
            b_low = _f(getattr(piv, "price", 0))
    blob = f"{audit.kline_verdict} {audit.badge_title} {audit.level_line}"
    locked = "跌停" in blob
    mf = getattr(res, "main_force", None)
    tag = str(getattr(mf, "tag", "") or "")
    bias = str(getattr(mf, "bias", "") or "")
    bearish_bar = (
        _long_black_bar(df)
        or any(k in tag for k in ("長黑", "空方主導", "跌停", "倒貨", "派發"))
        or bias == "bearish_warn"
        or audit.level in ("L1", "L2")
        or ("空方主導" in blob)
        or ("長黑" in blob)
    )
    if mode == "BOTTOM_ABC_BOUNCE" and price and (not audit.invalidation or price > audit.invalidation):
        vr = _vol_ratio_3(df)
        if vr is not None and vr < 0.85 and not locked and not bearish_bar:
            notes.append(f"B 波量縮回測健康（量比 {vr:.2f}x），非推動下殺，靜待 C 波轉折")
        elif vr is not None and vr >= 1.30 and b_low and price <= b_low * 1.015 and not locked:
            notes.append(f"回測出量下壓（量比 {vr:.2f}x），防演變為新一輪空頭推動")
    above_b = (not b_low) or price > b_low
    above_inv = (not audit.invalidation) or price > float(audit.invalidation)
    if not (above_b and above_inv):
        broke_bounce = (
            audit.layer == 2
            and audit.level == "L1"
            and bool(audit.invalidation)
            and price < float(audit.invalidation)
        )
        wave3_floor = float(audit.broken_defense or audit.invalidation or 0)
        broke_impulse = (
            mode == "IMPULSE_BEAR"
            and audit.level == "L2"
            and wave3_floor > 0
            and price < wave3_floor
        )
        if broke_bounce or broke_impulse:
            notes.append(_HUANG_NINE)
    lines = list(getattr(res, "stage_lines", None) or [])
    for note in notes:
        if note not in lines:
            lines.append(note)
    if bearish_bar or "破原防守" in blob:
        lines = [ln for ln in lines if "量縮回測健康" not in str(ln)]
        notes = [n for n in notes if "量縮回測健康" not in str(n)]
    res.stage_lines = lines
    face = getattr(res, "face", None)
    if isinstance(face, dict):
        watch = list(face.get("watch_lines") or [])
        for note in notes:
            if note not in watch:
                watch.append(note)
        if watch:
            face.setdefault("extra_notes", [])
        extra = [n for n in notes if n not in list(face.get("extra_notes") or [])]
        if extra:
            face["extra_notes"] = list(face.get("extra_notes") or []) + extra
        scripts = list(face.get("scripts") or [])
        if bearish_bar or "破原防守" in blob:
            cleaned = []
            for row in scripts:
                cleaned.append(tuple(
                    "。".join(b for b in re.split(r"[。；]", str(part)) if "量縮回測健康" not in b and b.strip())
                    for part in tuple(row)
                ))
            scripts = cleaned
            face["scripts"] = scripts
        if len(scripts) >= 2 and notes:
            row = list(scripts[1])
            if len(row) >= 4:
                tail = str(row[3])
                add = "。".join(n for n in notes if n not in tail)
                if add:
                    row[3] = tail + "。" + add
                    scripts[1] = tuple(row)
                    face["scripts"] = scripts
        if mode == "FALLBACK_FIB_BOX" and price:
            bot = defense if defense and defense < price else 0.0
            top = 0.0
            for key, val in (getattr(res, "fib_levels", None) or {}).items():
                fv = _f(val)
                if "箱頂" in str(key):
                    top = fv
                elif fv and (not bot or fv < bot) and fv < price:
                    bot = bot or fv
            if bot and (price - bot) / price > 0.05 and top > price:
                up_r = (top - price) / price
                dn_r = (price - bot) / price
                if up_r < dn_r and scripts and len(scripts) >= 2:
                    row = list(scripts[1])
                    if len(row) >= 4 and _HUANG_BOX not in str(row[3]):
                        row[3] = str(row[3]) + "。" + _HUANG_BOX
                        scripts[1] = tuple(row)
                        face["scripts"] = scripts
                    if _HUANG_BOX not in (res.stage_lines or []):
                        res.stage_lines = list(res.stage_lines or []) + [_HUANG_BOX]
    if getattr(res, "invalidation_price", None) != inv:
        res.invalidation_price = inv
    if audit.primary_defense != defense:
        audit.primary_defense = defense
    if (audit.badge_title, audit.badge_sub) != badge:
        audit.badge_title, audit.badge_sub = badge
    if targets:
        res.targets = targets


def apply_live_snapshot(res: Any, quote: Any) -> AnalysisSnapshot:
    """把快照寫回臉、劇本與箭頭。成品句子不再事後取代。"""
    audit = build_snapshot(res, quote)
    audit.script_probs = compute_scenario_probabilities(res, audit, getattr(res, "main_force", None))
    face = getattr(res, "face", None)
    if face is None:
        res.face = {}
        face = res.face
    op = _f(getattr(quote, "open", None))
    rng = audit.high - audit.low
    close_at = "15:00" if audit.market == "興櫃" else "13:30"
    if rng > 0 and op:
        body = abs(audit.price - op) / rng
        if _bar_long_black(op, audit.high, audit.low, audit.price, audit.t1_close or op):
            pct = int(round(body * 100))
            face["live_k"] = f"盤中實體 {pct}% 長黑空方主導"
            if audit.level in ("L4", "L6"):
                lvl = audit.false_level
                verdict = f"盤中衝過 {_fmt(lvl)} 後反轉長黑殺回" if lvl else "反轉長黑殺回"
                audit.kline_verdict = verdict
                audit.level = "L4"
                audit.level_line = verdict
                audit.badge_title = "反轉長黑殺回"
                audit.badge_sub = f"壓 {_fmt(lvl)}" if lvl else "待收盤確認"
                hold = audit.primary_defense or audit.next_defense
                face["scripts"] = [
                    ("甲〔紀律〕", "反轉長黑", verdict, "反轉長黑殺回，不慶祝突破"),
                    ("乙〔防守〕", "守穩確認", f"待 {close_at} 收盤確認是否守穩 {_fmt(hold)}" if hold else f"待 {close_at} 收盤確認", "未守穩維持警戒"),
                    ("丙〔條件〕", "收盤確認", f"待 {close_at} 收盤確認", "不慶祝突破"),
                ]
                audit.watch_lines = _watch_lines(audit, quote)
    face["audit"] = audit.as_meta()
    face["kline_verdict"] = audit.kline_verdict
    if audit.badge_title:
        face["badge_override"] = (audit.badge_title, audit.badge_sub, "#7F1D1D", "#FECACA")
        face["limit"] = audit.level_line
        face["limit_lock"] = audit.level == "L1" and "跌停" in audit.kline_verdict
    elif face.get("badge_override"):
        title = str((face.get("badge_override") or ("",))[0])
        sub = str((face.get("badge_override") or ("", ""))[1] if len(face.get("badge_override") or ()) > 1 else "")
        if "跌停鎖死" in title or "跌停鎖死" in sub:
            face["badge_override"] = None
            face["limit_lock"] = False
    if audit.level in ("L1", "L2"):
        face["live_break"] = True
        _force_down_arrow(res, audit)
        reclaim = audit.broken_defense if audit.level == "L2" and audit.broken_defense else audit.invalidation
        nxt = audit.next_defense if audit.next_defense < audit.price else 0.0
        overhead = bool(audit.invalidation and audit.t1_close and audit.invalidation > audit.t1_close * 1.001)
        lost = bool(audit.invalidation and audit.price < audit.invalidation and not overhead)
        if audit.is_bearish and audit.downside_target and not lost:
            b_txt = f"破位偏空續看等幅目標 {_fmt(audit.downside_target)}，嚴禁摸底接刀"
        elif lost:
            word = "箱底" if _is_box_floor(res, audit.invalidation) else "失效線"
            b_txt = f"已失守{word} {_fmt(audit.invalidation)}，未站回前不接刀"
        elif nxt and audit.invalidation and abs(nxt - audit.invalidation) > max(nxt, 1) * 0.01:
            b_txt = f"{_band(nxt, audit.invalidation)} 觀察，不接刀"
        elif nxt:
            b_txt = f"守 {_fmt(nxt)}，不接刀"
        else:
            b_txt = "下檔觀察，不接刀"
        a_rule = f"往上盯緊站回 {_fmt(reclaim)}" if reclaim and reclaim > audit.price else f"待 {close_at} 收盤確認跌破"
        if audit.is_bearish and "原防守" not in audit.level_line:
            a_rule = f"待 {close_at} 收盤確認跌破"
        face["scripts"] = [
            ("甲〔風險警戒〕", audit.kline_verdict, audit.level_line, a_rule),
            ("乙〔下檔〕", "下檔觀察", b_txt, "嚴禁摸底接刀" if audit.is_bearish or lost else "不接刀"),
            ("丙〔解除〕", "才解除警戒", f"才解除警戒 {_fmt(reclaim)}" if reclaim and reclaim > audit.price else f"待 {close_at} 收盤確認跌破", "未站回維持警戒"),
        ]
    elif audit.level == "L3":
        rule = "防盤中打開" if "漲停" in audit.kline_verdict else "待收盤確認"
        top = audit.primary_resistance
        dfn = audit.primary_defense if audit.primary_defense and audit.primary_defense < audit.price else 0.0
        if "漲停" in audit.kline_verdict:
            vol_b = f"{'處置' if '處置' in audit.kline_verdict else ''}量能觀察｜累計量 {audit.lots:,.0f} 張・防盤中打開"
            c_txt = "｜".join(x for x in (
                f"收盤鎖穩 {_fmt(audit.price)} 續看箱頂 {_fmt(top)}" if top else f"收盤鎖穩 {_fmt(audit.price)}",
                f"打開退守 {_fmt(dfn)}" if dfn else "",
            ) if x)
            face["scripts"] = [
                ("甲〔表態〕", audit.badge_title or audit.kline_verdict, audit.level_line, "不追價待收盤確認"),
                ("乙〔量能〕", "處置量能觀察" if "處置" in audit.kline_verdict else "量能觀察", vol_b, "防盤中打開"),
                ("丙〔條件〕", "收盤鎖穩", c_txt, "打開退守"),
            ]
        else:
            span = "｜".join(x for x in (
                f"箱頂 {_fmt(top)}" if top else "",
                f"防守 {_fmt(dfn)}" if dfn else "",
            ) if x)
            face["scripts"] = [
                ("甲〔表態〕", audit.badge_title or audit.kline_verdict, audit.level_line, rule),
                ("乙〔關卡〕", "箱頂與防守", span or f"累計量 {audit.lots:,.0f} 張", rule),
                ("丙〔條件〕", "收盤確認", f"待 {close_at} 收盤確認", "不與中列重複"),
            ]
    elif audit.level == "L6" and "頸線" in audit.level_line:
        neck = _f(getattr(getattr(res, "chart_pattern", None), "neck", None)) or audit.invalidation
        down = audit.downside_target
        face["scripts"] = [
            ("甲〔紀律〕", "頸線下偏空", audit.level_line, f"待 {close_at} 收盤確認跌破"),
            ("乙〔下檔〕", "下看", f"等幅目標 {_fmt(down)}" if down else "下檔觀察", "嚴禁摸底接刀"),
            ("丙〔解除〕", "才解除警戒", f"才解除警戒 {_fmt(neck)}" if neck else "才解除警戒", "未站回維持偏空"),
        ]
    elif audit.level == "L5":
        face["badge_override"] = ("曾破防守站回", "防尾盤再破", "#854D0E", "#FDE047")
        face["limit"] = audit.level_line
    elif audit.level == "L4" and audit.badge_title:
        face["badge_override"] = (audit.badge_title, audit.badge_sub, "#7F1D1D", "#FECACA")
        face["limit"] = audit.level_line
    if "長黑" in str(audit.kline_verdict) or "長黑" in str(face.get("live_k") or ""):
        if getattr(res, "intent", None) is not None:
            res.intent.lines = [ln for ln in res.intent.lines if "多頭控盤健康" not in str(ln)]
        res.stage_lines = [ln for ln in (res.stage_lines or []) if "多頭控盤健康" not in str(ln)]
    if audit.is_bearish:
        res.stage_lines = [ln for ln in (res.stage_lines or []) if "假突破" not in str(ln)]
        if face.get("scripts"):
            hold = audit.primary_defense if audit.primary_defense and audit.primary_defense < audit.price else 0.0
            up = audit.primary_resistance if audit.primary_resistance and audit.primary_resistance > audit.price else 0.0
            kept = []
            for card in face["scripts"]:
                blob = " ".join(str(x) for x in card)
                if "假突破" not in blob:
                    kept.append(card)
                    continue
                title = str(card[0]) if card else "丙〔結構〕"
                if hold:
                    kept.append((title, "結構", f"守 {_fmt(hold)}", "以收盤確認"))
                elif up:
                    kept.append((title, "結構", f"下看 {_fmt(up)}" if up < audit.price else f"壓 {_fmt(up)}", "以收盤確認"))
                else:
                    kept.append((title, "結構", "結構觀察", "以收盤確認"))
            face["scripts"] = kept
    if audit.change_pct > 0:
        res.stage_lines = [ln for ln in (res.stage_lines or []) if "跌停鎖死" not in str(ln)]
    if audit.b_retracement_pct <= 78.6 and audit.t1_retracement_pct <= 78.6:
        res.stage_lines = [ln for ln in (res.stage_lines or []) if "深回" not in str(ln) and "> 78.6%" not in str(ln)]
        plan = getattr(res, "plan", None)
        if plan is not None and "深回" in str(getattr(plan, "period", "") or ""):
            plan.period = "結構觀察"
    elif audit.b_retracement_pct > 78.6 or audit.t1_retracement_pct > 78.6:
        res.stage_lines = [ln for ln in (res.stage_lines or []) if "> 78.6%" not in str(ln)]
        phrase = str(getattr(audit, "retrace_phrase", "") or "")
        if phrase:
            v = max(audit.b_retracement_pct, audit.t1_retracement_pct)
            live_now = max(v, audit.price_retracement_pct or 0)
            res.stage_lines.append(
                f"{phrase} {v:.1f}% > 78.6%（盤中即時擴大至 {live_now:.1f}%）"
            )
    if audit.change_pct >= 5:
        plan = getattr(res, "plan", None)
        if plan is not None and "洗盤" in str(getattr(plan, "period", "") or ""):
            plan.period = "結構觀察"
        res.stage_lines = [ln for ln in (res.stage_lines or []) if "洗盤觀察期" not in str(ln) and "區間中段" not in str(ln)]
    res.stage_lines = [ln for ln in (res.stage_lines or []) if not re.fullmatch(r"第4浪狀態：\s*[|｜]?\s*", str(ln).strip())]
    relabeled = _chrono_relabel(_sub_pairs(res))
    if relabeled:
        res.active_sub_pivots = relabeled
        for leg in getattr(res, "all_leg_reports", None) or []:
            if "現況" in str(getattr(leg, "wave_name", "")):
                leg.sub_waves = relabeled
        audit.subwave_dates = _subwave_dates(res)
        audit.subwave_labels = _subwave_labels(res)
    _align_single_defense(res, audit)
    mf = getattr(res, "main_force", None)
    locked = audit.level == "L1" and "跌停" in audit.kline_verdict
    if mf is not None and "跌停" in str(getattr(mf, "tag", "") or "") and not locked:
        mf.tag = "量價觀察"
    if audit.change_pct >= 5 and face.get("filters"):
        face["filters"] = [f for f in face["filters"] if "區間中段" not in str(f) and "洗盤" not in str(f)]
    frozen = str(getattr(getattr(quote, "mode", None), "mode", "") or "") == "B"
    if frozen:
        face["dual_track"] = f"最終以 {close_at} 收盤確認"
    else:
        tail = "以收盤確認"
        if audit.watch_lines:
            for ln in audit.watch_lines:
                if ln.startswith("收盤確認"):
                    tail = ln.split("。", 1)[-1]
                    break
        face["dual_track"] = f"即時觸價：盤中即時執行風險控管｜收盤確認：最終以 {close_at} 為準，{tail}"
    ov = face.get("badge_override")
    if audit.is_bearish and ov and re.search(r"假突破|跌破失效|觸及失效", " ".join(str(x) for x in ov[:2])):
        sub = f"防守 {_fmt(audit.primary_defense)}" if audit.primary_defense else "偏空觀察"
        face["badge_override"] = ("空頭結構", sub, "#7F1D1D", "#FECACA")
        audit.badge_title = "空頭結構"
        audit.badge_sub = sub
        face["limit"] = audit.level_line
    if audit.level == "L6" and not face.get("badge_override"):
        d = audit.primary_defense
        sub = f"防守 {_fmt(d)}" if d else "結構觀察"
        blob = " ".join(str(x) for x in (getattr(res, "stage_lines", None) or [])[:8])
        name = str(getattr(getattr(res, "chart_pattern", None), "name", "") or "")
        if "低檔" in blob or "低檔" in name:
            title = "低檔箱型"
        elif "箱" in blob or "箱" in name or "型態" in name:
            title = "型態醞釀"
        else:
            title = "結構觀察"
        face["badge_override"] = (title, sub, "#1E293B", "#E2E8F0")
        audit.badge_title = title
        audit.badge_sub = sub
    _sync_box_tier(res, audit)
    face["arrow_texts"] = _arrow_phrases(res, audit)
    _sync_boundary(res, audit)
    _seal_face(res, audit, quote)
    _ensure_three_scripts(res, audit)
    face["audit"] = audit.as_meta()
    face["watch_lines"] = list(audit.watch_lines)
    return audit


def _seal_face(res: Any, audit: AnalysisSnapshot, quote: Any) -> None:
    """劇本、盯盤、主力心態都讀這份快照。空句補上快照裡的價，方向不對的整句拿掉。"""
    face = res.face
    close_at = "15:00" if audit.market == "興櫃" else "13:30"
    frozen = str(getattr(getattr(quote, "mode", None), "mode", "") or "") == "B"
    px = audit.price
    hold = audit.primary_defense if audit.primary_defense and audit.primary_defense < px else 0.0
    up = audit.primary_resistance if audit.primary_resistance and audit.primary_resistance > px else 0.0
    cards = []
    for card in face.get("scripts") or []:
        title, name, body, rule = (list(card) + ["", "", "", ""])[:4]
        body, rule = str(body), str(rule)
        blob = " ".join((str(title), str(name), body, rule))
        if "求看" in blob or (audit.is_bearish and re.search(r"跌破失效|觸及失效", blob)):
            title, name, body, rule = "甲〔結構〕", "觀察", "結構觀察", "以收盤確認"
            body, rule = str(body), str(rule)
        if re.fullmatch(r"待\s*\d{1,2}:\d{2}\s*收盤確認", body.strip()):
            if hold:
                body = f"待 {close_at} 收盤確認守穩 {_fmt(hold)}"
            elif up:
                body = f"待 {close_at} 收盤確認站回 {_fmt(up)}"
        if not _direction_ok(body, px, audit.is_bearish):
            body = f"守 {_fmt(hold)}" if hold else (f"下看 {_fmt(audit.downside_target)}" if audit.downside_target and audit.downside_target < px else "結構觀察")
        if not _direction_ok(rule, px, audit.is_bearish):
            rule = "以收盤確認"
        cards.append((title, name, body, rule))
    if cards:
        face["scripts"] = cards
    audit.watch_lines = [ln for ln in audit.watch_lines if _direction_ok(ln, px, audit.is_bearish)]
    phase = "主力心態（盤後定格・累計量）" if frozen else "主力心態（盤中暫判・累計量）" if audit.market == "興櫃" else "主力心態（盤中暫判・預估量）"
    if frozen and audit.market != "興櫃":
        phase = "主力心態（盤後定格・累計量）"
    lines = []
    seen_mf = False
    for ln in getattr(res, "stage_lines", None) or []:
        s = str(ln)
        if audit.is_bearish and re.search(r"跌破失效|觸及失效", s):
            continue
        if s.startswith("主力心態"):
            live_mf = (getattr(res, "face", None) or {}).get("live_main_force") if frozen else None
            if live_mf is not None:
                tag = str(getattr(live_mf, "tag", "") or "")
                detail = str(getattr(live_mf, "detail", "") or "")
                rest = tag + (f"｜{detail}" if detail else "")
            else:
                rest = s.split("：", 1)[-1]
            if audit.level in ("L1", "L2") and any(w in rest for w in ("中性整理", "待收盤站穩確認", "正常區間", "洗盤")):
                rest = audit.level_line
            elif "跌破" in rest and "站穩" in rest:
                rest = rest.split("｜")[0]
            elif "長黑" in audit.kline_verdict and "留長上影" in rest:
                rest = audit.level_line or "反轉長黑"
            if frozen and "預估" in rest:
                rest = rest.replace("預估量", "累計量")
            if frozen and "進行中" in rest:
                rest = rest.replace("進行中", "盤後定格")
            if (audit.layer == 2 or str(getattr(res, "mode", "")) == "BOTTOM_ABC_BOUNCE") and "高檔派發／誘多" in rest:
                rest = "反彈遇壓派發疑慮" if rest.strip() in ("高檔派發／誘多",) else rest.replace("高檔派發／誘多", "反彈遇壓派發疑慮")
            elif (audit.layer == 2 or str(getattr(res, "mode", "")) == "BOTTOM_ABC_BOUNCE") and "高檔派發" in rest:
                rest = rest.replace("高檔派發", "反彈遇壓")
            s = f"{phase}：{rest}"
            seen_mf = True
            audit.phase_line = s
        lines.append(s)
    if not seen_mf:
        mf = (getattr(res, "face", None) or {}).get("live_main_force") if frozen else None
        if mf is None:
            mf = getattr(res, "main_force", None)
        tag = str(getattr(mf, "tag", "") or "量價觀察")
        detail = str(getattr(mf, "detail", "") or "")
        audit.phase_line = f"{phase}：{tag}" + (f"｜{detail}" if detail else "")
        lines.append(audit.phase_line)
    res.stage_lines = lines
    if frozen and getattr(res, "intent", None) is not None:
        kept_intent = []
        for ln in res.intent.lines:
            s = str(ln)
            if "預估" in s:
                s = s.replace("預估全日量", "收盤累計量").replace("預估量", "累計量")
            if "進行中" in s:
                s = s.replace("進行中", "盤後定格")
            kept_intent.append(s)
        res.intent.lines = kept_intent


def _asc_ranges(text: str) -> str:
    """價位區間改升冪。日期 12/14～12/18、10/16 不當成價位。"""
    src = text or ""

    def repl(m: re.Match) -> str:
        if m.start(1) > 0 and src[m.start(1) - 1] == "/":
            return m.group(0)
        if m.end(2) < len(src) and src[m.end(2)] == "/":
            return m.group(0)
        a, b = float(m.group(1)), float(m.group(2))
        if a <= b:
            return m.group(0)
        return f"{m.group(2)}～{m.group(1)}"

    return re.sub(r"([0-9]+(?:\.[0-9]+)?)\s*[~～]\s*([0-9]+(?:\.[0-9]+)?)", repl, src)


def _band(a: float, b: float) -> str:
    lo, hi = (a, b) if a <= b else (b, a)
    return f"{_fmt(lo)}～{_fmt(hi)}"


def _is_box_floor(res: Any, invalidation: float) -> bool:
    pat = getattr(res, "chart_pattern", None)
    if pat is not None and "箱" in str(getattr(pat, "name", "") or ""):
        return True
    for key, val in _fib_nums(res):
        if "箱底" in key and abs(val - invalidation) <= max(invalidation, 1.0) * 0.004:
            return True
    return False


def _known_levels(res: Any, audit: AnalysisSnapshot) -> List[float]:
    out: List[float] = []
    for raw in (
        audit.price, audit.primary_defense, audit.primary_resistance, audit.invalidation,
        audit.broken_defense, audit.next_defense, audit.downside_target, audit.t1_close,
        getattr(audit, "t1_low", 0), getattr(audit, "t1_high", 0),
        getattr(audit, "open_px", 0), getattr(audit, "high", 0), getattr(audit, "low", 0),
    ):
        fv = _f(raw)
        if fv:
            out.append(fv)
    for _k, fv in _fib_nums(res):
        out.append(fv)
    for raw in (getattr(res, "targets", None) or {}).values():
        fv = _f(raw)
        if fv:
            out.append(fv)
    inv = _f(getattr(res, "invalidation_price", None))
    if inv:
        out.append(inv)
    cp = getattr(res, "chart_pattern", None)
    neck = _f(getattr(cp, "neck", None)) if cp is not None else 0.0
    if neck:
        out.append(neck)
    for _lab, piv in getattr(res, "major_pivots", None) or []:
        fv = _f(getattr(piv, "price", None))
        if fv:
            out.append(fv)
    active = getattr(res, "active", None)
    if active is not None:
        for piv in (getattr(active, "start_piv", None),):
            fv = _f(getattr(piv, "price", None))
            if fv:
                out.append(fv)
        for _lab, piv in getattr(active, "sub_waves", None) or []:
            fv = _f(getattr(piv, "price", None))
            if fv:
                out.append(fv)
    return out


def _level_hit(px: float, levels: Sequence[float]) -> bool:
    return any(abs(px - lv) <= max(abs(lv), 1.0) * 0.006 for lv in levels)


def _sync_boundary(res: Any, audit: AnalysisSnapshot) -> None:
    face = getattr(res, "face", None)
    if not isinstance(face, dict):
        return
    levels = _known_levels(res, audit)
    d = audit.primary_defense
    bound = _f(face.get("boundary"))
    if d and _level_hit(d, levels) and d < audit.price:
        face["boundary"] = d
    elif bound and not _level_hit(bound, levels):
        face["boundary"] = None


def _ensure_three_scripts(res: Any, audit: AnalysisSnapshot) -> None:
    face = getattr(res, "face", None)
    if not isinstance(face, dict):
        return
    cards = [tuple(c) for c in (face.get("scripts") or []) if c]
    hold = audit.primary_defense if audit.primary_defense and audit.primary_defense < audit.price else 0.0
    up = audit.primary_resistance if audit.primary_resistance and audit.primary_resistance > audit.price else 0.0
    down = audit.downside_target if audit.downside_target and audit.downside_target < audit.price else 0.0
    while len(cards) < 3:
        n = len(cards)
        title = f"{'甲乙丙'[n]}〔結構〕"
        if n == 0 and hold:
            cards.append((title, "防守", f"守 {_fmt(hold)}", "以收盤確認"))
        elif n == 1 and (down or up):
            cards.append((title, "觀察", f"下看 {_fmt(down)}" if down else f"壓 {_fmt(up)}", "以收盤確認"))
        elif n == 2 and up:
            cards.append((title, "條件", f"帶量站回 {_fmt(up)} 再評估", "未站回前維持原劇本"))
        else:
            cards.append((title, "觀察", audit.level_line or "結構觀察", "以收盤確認"))
    face["scripts"] = list(cards[:3])


def assert_painted_canvas(
    texts: Sequence[str],
    boxes: Sequence[Tuple[float, float, float, float]],
    *,
    levels: Sequence[float],
    frozen: bool,
    layer: int,
    limit_locked: bool,
    primary_targets: Sequence[float],
    box_top: float = 0.0,
    axes_box: Optional[Tuple[float, float, float, float]] = None,
    bar_boxes: Sequence[Tuple[float, float, float, float]] = (),
    inset_n: int = 0,
    inset_right_px: float = 0.0,
    require_live_chip: bool = False,
    ytick_boxes: Sequence[Tuple[float, float, float, float]] = (),
    fig_x1: float = 0.0,
    badge_title: str = "",
    badge_bg: str = "",
    badge_fg: str = "",
    bearish: bool = False,
    price: float = 0.0,
) -> List[str]:
    """畫布真斷言。texts 是 fig.texts 與各 ax.texts 的實際字。"""
    bad: List[str] = []
    joined = "\n".join(texts)
    for blob in texts:
        if any(tok in blob for tok in ("前起", "前1", "前2", "前3", "前4")):
            bad.append(f"外行浪標 {blob[:16]}")
    if "30分K細浪放大鏡" in joined and "【近端細微結構：30分K】" not in joined:
        bad.append("表頭副列誤印30分K")
    if ("60分K細浪放大鏡" in joined and "【近端細微結構：30分K】" in joined) or (
        "30分K細浪放大鏡" in joined and "【近端細微結構：60分K】" in joined
    ):
        bad.append("表頭與右欄週期不一致")
    if "破原防守警戒" in joined and "量縮回測健康" in joined:
        bad.append("破原防守仍寫量縮健康")
    if bearish and price > 0:
        for m in re.finditer(r"破\s*([0-9]+(?:\.[0-9]+)?)\s*失效", joined):
            if float(m.group(1)) > price:
                bad.append("空頭高價失效寫成破")
                break
    inset_slice = texts[:inset_n] if inset_n else []
    if require_live_chip and not any(str(t).strip().startswith("現價") for t in inset_slice):
        bad.append("放大鏡缺現價")
    line_hits: Dict[str, int] = {}
    for t in inset_slice:
        raw = str(t).strip()
        if raw.startswith("失效") or raw.startswith("防守"):
            line_hits[raw] = line_hits.get(raw, 0) + 1
    for raw, cnt in line_hits.items():
        if cnt > 1:
            bad.append(f"水平線標重複 {raw[:12]}")
    guide_px: List[float] = []
    for t in inset_slice:
        raw = str(t).strip()
        if not any(k in raw[:6] for k in ("防守", "失效", "分界", "頸線")):
            continue
        nums = re.findall(r"[0-9]+(?:\.[0-9]+)?", raw)
        if nums:
            guide_px.append(float(nums[-1]))
    for i, a in enumerate(guide_px):
        if any(abs(a - b) <= max(abs(a), 1.0) * 0.006 for b in guide_px[i + 1:]):
            bad.append("水平線標重複")
            break
    dirs: List[str] = []
    for t in texts:
        raw = str(t)
        if "主劇本" not in raw and "備用" not in raw:
            continue
        if "下看" in raw:
            dirs.append("down")
        elif "上看" in raw:
            dirs.append("up")
    if len(dirs) >= 2 and len(set(dirs)) == 1:
        bad.append("主備箭頭同向")
    for t in texts[inset_n:]:
        if re.match(r"^\([0-5]\)$", str(t).strip()):
            bad.append("主圖括號殘標")
            break
    if ytick_boxes and inset_n:
        nbox = min(inset_n, len(boxes))
        for i in range(nbox):
            a = boxes[i]
            for b in ytick_boxes:
                ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
                ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
                if ix1 > ix0 and iy1 > iy0:
                    bad.append("放大鏡文字撞Y軸")
                    break
            else:
                continue
            break
        if fig_x1 and any(b[2] > fig_x1 + 1 for b in ytick_boxes):
            bad.append("Y軸刻度超出圖外")
    if badge_bg or badge_fg:
        if not str(badge_title or "").strip():
            bad.append("狀態膠囊空白")
        else:
            from scenario_forecast_chart import _contrast_ratio

            if _contrast_ratio(badge_bg or "#121824", badge_fg or "#F8FAFC") < 4.5:
                bad.append("狀態膠囊對比不足")
    if inset_right_px and inset_n:
        nbox = min(inset_n, len(boxes))
        for i in range(nbox):
            raw = str(texts[i])
            if not any(k in raw for k in ("現價", "過", "破", "距防守", "距前低")):
                continue
            if boxes[i][2] > inset_right_px + 2:
                if fig_x1 and boxes[i][0] >= inset_right_px - 8 and boxes[i][2] <= fig_x1 - 1:
                    continue
                bad.append(f"放大鏡右側越界 {raw[:12]}")
    for mark in ("劇本甲", "劇本乙", "劇本丙"):
        if mark not in joined:
            bad.append(f"實圖缺{mark}")
    if "高檔箱型・低檔箱型" in joined or "高檔箱型・低檔" in joined:
        bad.append("高檔箱型與低檔箱型並寫")
    if "方解除警戒" in joined:
        bad.append("方解除警戒")
    if frozen and "預估量比" in joined:
        bad.append("盤後定格印預估量比")
    for m in re.finditer(r"已站上箱頂\s*([0-9]+(?:\.[0-9]+)?)", joined):
        px = float(m.group(1))
        if box_top and abs(px - box_top) > max(box_top, 1.0) * 0.004:
            bad.append(f"已站上箱頂 {px} 不是箱頂")
    for blob in texts:
        src = re.sub(r"\d{1,2}/\d{1,2}", " ", blob)
        src = re.sub(r"\d{1,2}:\d{2}", " ", src)
        for m in re.finditer(
            r"(?:守回|下看|站回|帶量看|帶量站|防守|失效線|頸線|分界|轉強|箱頂|箱底|壓)\s*([0-9]+(?:\.[0-9]+)?)",
            src,
        ):
            px = float(m.group(1))
            if px < 5 or px > 100000:
                continue
            if levels and not _level_hit(px, levels):
                bad.append(f"幽靈價 {px}")
        for m in re.finditer(r"(?:頂|底)/([0-9]+(?:\.[0-9]+)?)", src):
            px = float(m.group(1))
            if px < 5 or px > 100000:
                continue
            if levels and not _level_hit(px, levels):
                bad.append(f"幽靈價 {px}")
    if layer in (1, 2) and not limit_locked and not list(primary_targets) and "區間觀察" not in joined:
        bad.append("主劇本箭頭空")
    n = min(len(texts), len(boxes))
    for i in range(n):
        x0, y0, x1, y1 = boxes[i]
        if axes_box and (x1 < axes_box[0] or x0 > axes_box[2] or y1 < axes_box[1] or y0 > axes_box[3]):
            if fig_x1 and x0 >= axes_box[2] - 8 and x1 <= fig_x1 - 1:
                continue
            if "現價" in texts[i] or "大(" in texts[i] or texts[i][:1] in "ABC":
                bad.append(f"放大鏡文字超出邊界 {texts[i][:12]}")
        for j in range(i + 1, n):
            a, b = boxes[i], boxes[j]
            ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
            ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
            if ix1 <= ix0 or iy1 <= iy0:
                continue
            inter = (ix1 - ix0) * (iy1 - iy0)
            area_a = max((a[2] - a[0]) * (a[3] - a[1]), 1.0)
            area_b = max((b[2] - b[0]) * (b[3] - b[1]), 1.0)
            if len(texts[i].strip()) < 2 or len(texts[j].strip()) < 2:
                continue
            if inter / min(area_a, area_b) >= 0.55 and len(texts[i]) <= 24 and len(texts[j]) <= 24:
                bad.append(f"放大鏡撞字 {texts[i][:8]}|{texts[j][:8]}")
    for i in range(n):
        tx0, ty0, tx1, ty1 = boxes[i]
        raw = texts[i].strip()
        if len(raw) < 2 or re.fullmatch(r"\d{1,2}/\d{1,2}", raw) or re.fullmatch(r"\d+(?:\.\d+)?", raw):
            continue
        tarea = max((tx1 - tx0) * (ty1 - ty0), 1.0)
        for bx0, by0, bx1, by1 in bar_boxes:
            ix0, iy0 = max(tx0, bx0), max(ty0, by0)
            ix1, iy1 = min(tx1, bx1), min(ty1, by1)
            if ix1 <= ix0 or iy1 <= iy0:
                continue
            if (ix1 - ix0) * (iy1 - iy0) / tarea >= 0.35:
                bad.append(f"縮圖K棒被擋住 {texts[i][:8]}")
                break
    return bad


def _sync_box_tier(res: Any, audit: AnalysisSnapshot) -> None:
    """第 4 層箱型：徽章、位階、防守都讀現價相對 0.500／0.618 的同一份結果。"""
    if str(getattr(res, "mode", "") or "") != "FALLBACK_FIB_BOX":
        return
    from face_guard import box_tier

    tier = box_tier(res, audit.price)
    strong = mid = None
    for key, val in (getattr(res, "fib_levels", None) or {}).items():
        ks = str(key)
        fv = _f(val)
        if "0.618" in ks and strong is None:
            strong = fv
        elif "0.500" in ks and mid is None:
            mid = fv
    defense = audit.primary_defense
    if tier == "高檔箱型" and strong and strong <= audit.price * 1.002:
        defense = strong
    elif tier == "中檔箱型" and mid and mid <= audit.price * 1.002:
        defense = mid
    if defense:
        audit.primary_defense = defense
        plan = getattr(res, "plan", None)
        if plan is not None:
            plan.trail_stop = defense
            plan.trail_name = "強勢關卡" if tier == "高檔箱型" else ("多空分界" if tier == "中檔箱型" else getattr(plan, "trail_name", "") or "箱緣")
    lines = []
    for ln in getattr(res, "stage_lines", None) or []:
        if str(ln).startswith("位階："):
            if tier == "高檔箱型" and strong:
                ln = f"位階：高檔箱型震盪（收在強勢關卡 {_fmt(strong)} 上）"
            elif tier == "中檔箱型" and mid and strong:
                ln = f"位階：中檔箱型整理（多空分界 {_fmt(mid)}～強勢關卡 {_fmt(strong)}）"
            elif mid:
                ln = f"位階：低檔箱型整理（多空分界 {_fmt(mid)} 下）"
        lines.append(ln)
    res.stage_lines = lines
    sub = f"防守 {_fmt(defense)}" if defense else audit.badge_sub
    if audit.level == "L6" or "箱型" in str(audit.badge_title or ""):
        audit.badge_title = tier
        audit.badge_sub = sub
        face = getattr(res, "face", None)
        if isinstance(face, dict):
            face["badge_override"] = (tier, sub, "#1E293B", "#E2E8F0")
            face["limit"] = f"{tier}｜{sub}"


def _align_single_defense(res: Any, audit: AnalysisSnapshot) -> None:
    """沒有破位時，箭頭與移動防守只留 T-1 那一條，不另畫更深的費波。"""
    d = audit.primary_defense
    if not d or d >= audit.price or audit.level in ("L1", "L2"):
        return
    plan = getattr(res, "plan", None)
    trail = _f(getattr(plan, "trail_stop", None)) if plan is not None else 0.0
    if plan is not None and trail and d > trail * 1.004:
        plan.trail_stop = d
    dual = getattr(res, "dual_scenario", None)
    if dual is None:
        return
    piv = _f(getattr(dual, "pivot_price", None))
    if piv and piv < d * 0.996:
        dual.pivot_price = d
    for br in (getattr(dual, "primary", None), getattr(dual, "alternate", None)):
        if br is None:
            continue
        kept = []
        rising = bool(getattr(br, "rising", True))
        for raw in getattr(br, "target_prices", None) or []:
            tv = _f(raw)
            if tv <= 0:
                continue
            if rising and tv < audit.price and abs(tv - d) > max(d, 1.0) * 0.008:
                continue
            kept.append(tv)
        br.target_prices = kept
    face = getattr(res, "face", None)
    if isinstance(face, dict):
        levels = _known_levels(res, audit)
        bound = _f(face.get("boundary"))
        if d and any(abs(d - lv) <= max(d, 1.0) * 0.004 for lv in levels):
            face["boundary"] = d
        elif bound and not any(abs(bound - lv) <= max(bound, 1.0) * 0.004 for lv in levels):
            face["boundary"] = None


def _arrow_phrases(res: Any, audit: AnalysisSnapshot) -> List[str]:
    dual = getattr(res, "dual_scenario", None)
    if dual is None:
        return []
    out: List[str] = []
    head = _f(getattr(dual, "pivot_price", None)) or audit.broken_defense or audit.price
    for br in (getattr(dual, "primary", None), getattr(dual, "alternate", None)):
        if br is None:
            continue
        tgts = [_f(t) for t in (getattr(br, "target_prices", None) or []) if _f(t) > 0]
        if not tgts:
            continue
        if not getattr(br, "rising", True) and not (head > tgts[0]):
            continue
        verb = "上看" if getattr(br, "rising", True) else "下看"
        mark = "壓" if not getattr(br, "rising", True) else "守"
        out.append(f"{mark}{_fmt(head)} {verb} {_fmt(tgts[0])}")
    return out


def _force_down_arrow(res: Any, audit: AnalysisSnapshot) -> None:
    """向下箭頭只在壓力價高於目標價時畫。畫不出來就不改方向。"""
    head = audit.broken_defense if audit.level == "L2" and audit.broken_defense else 0.0
    if not head and audit.level == "L1" and audit.invalidation > audit.price:
        head = audit.invalidation
    tgt = audit.next_defense if audit.next_defense and audit.next_defense < audit.price else 0.0
    if not tgt and audit.downside_target and audit.downside_target < audit.price:
        tgt = audit.downside_target
    if not tgt and audit.invalidation and audit.invalidation < audit.price and audit.invalidation < (head or audit.price):
        tgt = audit.invalidation
    if not head or not tgt or not (head > tgt):
        return
    dual = getattr(res, "dual_scenario", None)
    if dual is None:
        if audit.is_bearish and getattr(res, "targets", None) is not None:
            res.targets = {"下看風險目標": tgt}
        return
    dual.pivot_price = head
    dual.primary.rising = False
    dual.primary.target_prices = [tgt]
    dual.primary.label = "主劇本 (破位)"
    dual.primary.condition_text = audit.level_line
    if audit.level == "L2" and audit.broken_defense:
        from dual_scenario import lift_broke_alternate

        lift_broke_alternate(res, float(audit.broken_defense))


def reconcile_report(text: str, audit: AnalysisSnapshot) -> str:
    """盯盤段整段改寫成快照句子，只出現一次。其餘只丟整行，不做字元取代。"""
    mark = "【盤中即時盯盤與後續關卡注意】"
    src = text or ""
    head = src.split(mark, 1)[0] if mark in src else src
    head = _asc_ranges(_drop_lines(head, audit))
    if audit.phase_line and "主力心態" not in head:
        rows = head.split("\n")
        inserted = False
        for i, row in enumerate(rows):
            if row.startswith("【目前浪級"):
                rows.insert(i + 1, audit.phase_line)
                inserted = True
                break
        head = "\n".join(rows if inserted else [audit.phase_line, *rows])
    if audit.market == "興櫃":
        head = head.replace("13:30", "15:00")
    watch = "\n".join(f"· {ln}" for ln in audit.watch_lines)
    return head.rstrip() + "\n" + mark + "\n" + watch + "\n"


_BROKEN_RE = re.compile(r"已跌破原防守\s*([0-9]+(?:\.[0-9]+)?)")
_RECLAIM_RE = re.compile(r"站回\s*([0-9]+(?:\.[0-9]+)?)\s*才解除")
_NEAR_RE = re.compile(r"距下方最近有效防守\s*([0-9]+(?:\.[0-9]+)?)\s*([+-][0-9]+(?:\.[0-9]+)?)%")
_INEQ_RE = re.compile(r"(\d+(?:\.\d+)?)%\s*>\s*78\.6%")
_LEAK = ("紀律：不印", "下檔另計", "不放進回測防守", "→ \n", "（）", "為準，\n", "收盤未解除前", "裸K｜", "求看", "失效線=箱底", "第4浪狀態：\n")
_BADGE_TAIL = re.compile(r"(殺回\s*\d+\|?|長黑殺|殺回\s*\d$|\d\|$)")


def validate_chart_and_report(snapshot: AnalysisSnapshot, report_text: str, chart_meta: Optional[Dict[str, Any]] = None) -> None:
    """20 條出圖前斷言。任一失敗拋 ChartAuditError，呼叫端不可出圖。"""
    meta = dict(chart_meta or {})
    badge = str(meta.get("badge") or snapshot.badge_title or "")
    badge_sub = str(meta.get("badge_sub") or snapshot.badge_sub or "")
    blob = f"{report_text or ''}\n{snapshot.level_line}\n{snapshot.kline_verdict}\n{badge}\n{badge_sub}"
    bad: List[str] = []
    for w in _FORBIDDEN:
        if w in blob:
            bad.append(f"禁詞 {w}")
    if snapshot.level in ("L1", "L2") and "待收盤站穩確認" in blob:
        bad.append("破位仍寫待收盤站穩確認")
    if not 0.0 <= snapshot.b_retracement_pct <= 120.0:
        bad.append(f"回撤 {snapshot.b_retracement_pct}")
    if _RETRACE_RE.search(blob):
        vals = {float(x) for x in _RETRACE_RE.findall(blob)}
        allowed = {snapshot.b_retracement_pct, snapshot.t1_retracement_pct, snapshot.price_retracement_pct, snapshot.w4_low_pct, snapshot.w4_now_pct}
        allowed = {v for v in allowed if v}
        if allowed and any(all(abs(v - a) > 0.2 for a in allowed) for v in vals):
            bad.append("回撤圖文不一致")
        if any(v > 120 for v in vals):
            bad.append("回撤超過 120")
    chg_meta = meta.get("change_pct", snapshot.change_pct)
    if abs(float(chg_meta) - snapshot.change_pct) > 0.05:
        bad.append("漲跌幅不一致")
    if meta.get("defense") not in (None, 0, 0.0) and snapshot.primary_defense:
        if abs(float(meta["defense"]) - snapshot.primary_defense) > max(snapshot.primary_defense, 1) * 0.001:
            bad.append("防守不一致")
    if meta.get("invalidation") not in (None, 0, 0.0) and snapshot.invalidation:
        if abs(float(meta["invalidation"]) - snapshot.invalidation) > max(snapshot.invalidation, 1) * 0.001:
            bad.append("失效線不一致")
    if snapshot.market == "興櫃":
        for w in ("跌停", "漲停", "13:30"):
            if w in blob:
                bad.append(f"興櫃出現 {w}")
        vol_blob = blob.replace("不判帶量", "").replace("不寫帶量", "").replace("不當帶量", "")
        if snapshot.lots < 20 and "帶量" in vol_blob:
            bad.append("興櫃低量寫帶量")
    if snapshot.is_bearish and "假突破" in blob:
        bad.append("空頭寫假突破")
    if snapshot.is_bearish and snapshot.downside_pct > 0:
        bad.append("下檔目標寫成正百分比")
    if snapshot.is_bearish and snapshot.downside_target:
        toks = {f"{snapshot.downside_target:.1f}", f"{snapshot.downside_target:.2f}", _fmt(snapshot.downside_target)}
        for line in (report_text or "").splitlines():
            if "回測防守" in line and any(t in line for t in toks):
                bad.append("空頭目標寫進回測防守")
                break
    if "長黑" in snapshot.kline_verdict and "留長上影" in (report_text or ""):
        bad.append("長黑仍寫留長上影")
    if any("跌破" in ln and "待收盤站穩確認" in ln for ln in (report_text or "").splitlines()):
        bad.append("跌破仍寫站穩確認")
    if snapshot.level == "L1":
        for w in _L1_BAN:
            if w in blob:
                bad.append(f"L1 仍含 {w}")
    today_locked = snapshot.level == "L1" and "跌停" in snapshot.kline_verdict
    if not today_locked and "跌停鎖死" in f"{badge}\n{badge_sub}":
        bad.append("今日非跌停鎖死仍留徽章")
    if snapshot.change_pct > 0 and "跌停鎖死" in blob and not today_locked:
        bad.append("開紅仍留跌停鎖死")
    if snapshot.change_pct > 0 and "價跌且量縮" in blob:
        bad.append("上漲又寫價跌量縮")
    if snapshot.change_pct < 0 and "多頭控盤健康" in blob:
        bad.append("續跌又寫多頭控盤健康")
    if "4-a" in blob and "箱型" in blob:
        bad.append("4-a 與箱型並存")
    dates = list(meta.get("subwave_dates") or snapshot.subwave_dates)
    if dates and dates != sorted(dates):
        bad.append("細浪日期沒有遞增")
    if snapshot.broke_defense and snapshot.primary_defense and not (snapshot.low < snapshot.primary_defense or (snapshot.broken_defense and snapshot.low < snapshot.broken_defense)):
        bad.append("曾破防守不是嚴格小於")
    y_min = float(meta.get("y_min", snapshot.y_min))
    if y_min < 0:
        bad.append("y 軸為負")
    for m in _INEQ_RE.finditer(blob):
        if float(m.group(1)) <= 78.6:
            bad.append(f"假不等式 {m.group(0)}")
    for m in _BROKEN_RE.finditer(blob):
        if not (snapshot.price < float(m.group(1))):
            bad.append(f"跌破原防守價未高於現價 {m.group(1)}")
    for m in _RECLAIM_RE.finditer(blob):
        p = float(m.group(1))
        if not (p > snapshot.price and p > 0):
            bad.append(f"站回價不合理 {m.group(1)}")
    for phrase in ("紀律：不印", "下檔另計", "不放進回測防守", "（）", "收盤未解除前", "裸K｜", "求看", "失效線=箱底"):
        if phrase in blob:
            bad.append(f"工程筆記 {phrase}")
    if "為準，\n" in blob or "為準，\r" in blob:
        bad.append("行尾砍在逗號")
    if re.search(r"第4浪狀態：\s*(\n|$)", blob):
        bad.append("第4浪狀態空句")
    report_only = report_text or ""
    alert = snapshot.level_line
    if alert and report_only.count(alert) > 2:
        bad.append("警戒句洗版")
    if report_only.count("下看風險目標") > 2:
        bad.append("下看風險目標洗版")
    if badge_sub and (_BADGE_TAIL.search(badge_sub) or (badge_sub[-1].isdigit() and len(badge_sub) >= 14)):
        bad.append(f"徽章副標截斷 {badge_sub}")
    for m in _NEAR_RE.finditer(blob):
        p = float(m.group(1))
        shown = float(m.group(2))
        if p > snapshot.price + max(snapshot.price, 1) * 0.001:
            bad.append("下方防守未低於現價")
        expect = _gap_pct(snapshot.price, p)
        if abs(shown - expect) > 0.15:
            bad.append(f"下方防守百分比不符 {shown} vs {expect:.1f}")
        if snapshot.downside_target and abs(p - snapshot.downside_target) <= max(p, 1) * 0.004:
            bad.append("空頭目標寫進下方防守")
    scripts = str(meta.get("scripts") or "")
    arrows = "\n".join(str(x) for x in (meta.get("arrows") or []))
    blob = blob + "\n" + scripts + "\n" + arrows
    t1 = snapshot.t1_close or snapshot.prev_close
    if snapshot.level == "L2" and snapshot.broken_defense and "原防守" in (snapshot.level_line + badge):
        if not (snapshot.broken_defense <= t1 * 1.001 and snapshot.price < snapshot.broken_defense):
            bad.append("原防守不在 T-1 收盤之下或現價未跌破")
        if "距防守 -" not in snapshot.level_line:
            bad.append("距防守不是負值")
    for m in re.finditer(r"壓\s*([0-9]+(?:\.[0-9]+)?)\s*下看\s*([0-9]+(?:\.[0-9]+)?)", arrows + "\n" + blob):
        if float(m.group(1)) <= float(m.group(2)):
            bad.append(f"向下箭頭壓低看高 {m.group(0)}")
    if re.search(r"失效線.{0,16}止穩", scripts + "\n" + (report_text or "")) and (
        snapshot.is_bearish or (snapshot.invalidation and snapshot.price < snapshot.invalidation)
    ):
        bad.append("失效線止穩寫錯")
    for m in re.finditer(r"([0-9]+(?:\.[0-9]+)?)\s*[~～]\s*([0-9]+(?:\.[0-9]+)?)", blob):
        if m.start(1) > 0 and blob[m.start(1) - 1] == "/":
            continue
        if m.end(2) < len(blob) and blob[m.end(2)] == "/":
            continue
        if float(m.group(1)) > float(m.group(2)) + 1e-9:
            bad.append(f"區間不是升冪 {m.group(0)}")
    painted = str(meta["painted_badge"]) if "painted_badge" in meta else badge
    today_locked_paint = snapshot.level == "L1" and "跌停" in snapshot.kline_verdict
    if "跌停鎖死" in painted and (snapshot.change_pct > 0 or not today_locked_paint):
        bad.append("圖上徽章仍寫跌停鎖死")
    if "header" in meta and "｜" not in str(meta.get("header") or ""):
        bad.append("表頭缺產業分隔")
    labels = list(meta.get("subwave_labels") or snapshot.subwave_labels or [])
    dated = {}
    for item in labels:
        if ":" not in str(item):
            continue
        lab, ds = str(item).split(":", 1)
        dated[lab] = ds
    for left, right in (("2-a", "2-b"), ("b-a", "b-b"), ("b-b", "b-c")):
        if left in dated and right in dated and dated[left] > dated[right]:
            bad.append(f"細浪日期錯位 {left}>{right}")
    if snapshot.layer == 2 and meta.get("inv_label") is not None:
        if not re.search(r"\(\d{2}/\d{2}\)", str(meta.get("inv_label") or "")):
            bad.append("第2層失效線缺日期")
    if snapshot.layer != 2 and "B 波回撤" in blob:
        bad.append("非第2層寫了 B 波回撤")
    header = str(meta.get("header") or "")
    inset = str(meta.get("inset_title") or "")
    if "現況浪" in blob or "現況浪" in inset:
        bad.append("放大鏡寫現況浪")
    if "盤後定格" in header and ("未收盤" in header or "盤中即時" in header):
        bad.append("盤後定格與未收盤並存")
    if "盤後定格" in header and "預估全日量" in blob:
        bad.append("盤後定格仍印預估全日量")
    if snapshot.level == "L6" and "頸線" not in snapshot.level_line and not str(meta.get("painted_badge") or "").strip():
        bad.append("正常區間徽章為空")
    if re.search(r"低\s+\d{2}～", blob):
        bad.append("箱型日期拼壞")
    if re.search(r"(?<!\d)(?:1[3-9]|[2-9]\d)/\d{1,2}(?!\d)", blob):
        bad.append("日期月份超過 12")
    bodies = [str(x) for x in (meta.get("script_bodies") or []) if str(x).strip()]
    if len(bodies) >= 2 and bodies[-1] == bodies[-2]:
        bad.append("劇本乙丙重複")
    if snapshot.is_bearish and re.search(r"跌破失效|觸及失效", blob + scripts):
        bad.append("空頭寫了跌破或觸及失效線")
    if re.search(r"低檔箱型・低檔箱型|高檔箱型・高檔箱型", inset + blob):
        bad.append("標題疊了箱型")
    if "（" in inset and inset.count("（") > inset.count("）"):
        bad.append("放大鏡標題括號沒闔")
    if re.search(r"待\s*\d{1,2}:\d{2}\s*收盤確認(?:\s*$|\s*\|)", scripts):
        bad.append("劇本只有空的收盤確認")
    if snapshot.market == "興櫃" and "為準。以收盤確認" in blob:
        bad.append("興櫃收盤句重複")
    if "盤後定格" in header and any(w in (report_text or "") for w in ("預估全日量", "盤中暫判裸K（進行中）", "預估量）")):
        bad.append("盤後定格仍寫預估或進行中")
    if report_text and "結構路由" in report_text and "主力心態" not in report_text:
        bad.append("說明缺主力心態")
    for m in re.finditer(r"下看(?:風險目標)?\s*([0-9]+(?:\.[0-9]+)?)", blob):
        if float(m.group(1)) >= snapshot.price * 0.999:
            bad.append(f"下看價沒有低於現價 {m.group(1)}")
    if "求看" in (scripts + blob):
        bad.append("劇本寫了求看")
    if "長黑" in snapshot.kline_verdict and "多頭控盤健康" in blob:
        bad.append("長黑仍寫多頭控盤健康")
    if bad:
        raise ChartAuditError(bad)


def _bear_invalid_sub(res: Any, sub: str) -> str:
    """空頭失效線在現價上方時，副標不能寫成跌破那個更高的價。"""
    if not _is_bearish(res):
        return sub
    inv = _f(getattr(res, "invalidation_price", None))
    face = getattr(res, "face", None) or {}
    price = _f((face.get("audit") or {}).get("price"))
    if not inv or not price or not (inv > price):
        return sub
    shown = _fmt(inv)

    def _swap(match: re.Match) -> str:
        try:
            px = float(match.group(1))
        except (TypeError, ValueError):
            return match.group(0)
        if abs(px - inv) <= max(abs(inv), 1.0) * 0.004 or px > price:
            return f"站回 {shown} 失效"
        return match.group(0)

    return re.sub(r"破\s*([0-9]+(?:\.[0-9]+)?)\s*失效", _swap, str(sub or ""))


def _with_bear_sub(res: Any, spec: Tuple[str, ...]) -> Tuple[str, ...]:
    if len(spec) < 2:
        return spec
    sub = _bear_invalid_sub(res, str(spec[1] or ""))
    if sub == spec[1]:
        return spec
    return (spec[0], sub, *spec[2:])


def painted_badge(res: Any) -> Tuple[str, ...]:
    """最終會畫上圖的徽章。今日不是跌停鎖死，就不畫昨日跌停。"""
    face = getattr(res, "face", None) or {}
    audit = face.get("audit") or {}
    chg = _f(audit.get("change_pct"))
    locked = str(audit.get("level") or "") == "L1" and "跌停" in str(audit.get("kline_verdict") or "")
    if int(face.get("stale_days") or 0) > 5:
        return ("資料過期", "日K落後超過 5 日", "#7F1D1D", "#FECACA")
    override = face.get("badge_override")
    if override:
        title = str(override[0] or "")
        sub = str(override[1] or "") if len(override) > 1 else ""
        price = _f(audit.get("price"))
        defense = defense_price(res)
        if "破原防守" in f"{title}{sub}" and defense > 0 and price >= defense:
            override = None
        elif not ("跌停鎖死" in f"{title}{sub}" and (not locked or chg > 0)):
            return _with_bear_sub(res, tuple(override))
    if face.get("zero_volume"):
        return ("無成交・流動性凍結・量價不判", "", "#334155", "#E2E8F0")
    tag = str(getattr(getattr(res, "main_force", None), "tag", "") or "")
    if "跌停" in tag and locked and chg <= 0:
        return (tag, "防隔日跳空續殺", "#7F1D1D", "#FECACA")
    try:
        from wave_plan_v7 import badge_spec

        spec = badge_spec(res)
    except Exception:
        spec = None
    w4s = getattr(res, "wave4_state", None)
    if w4s is not None and getattr(w4s, "state", "") == "STATE_BROKEN":
        boundary = face.get("boundary")
        defense = None
        for key, val in (getattr(res, "fib_levels", None) or {}).items():
            if "0.382" in str(key):
                defense = float(val)
                break
        plan = getattr(res, "plan", None)
        if defense is None and plan is not None and getattr(plan, "trail_stop", None):
            defense = float(plan.trail_stop)
        price = _f(audit.get("price"))
        if defense is not None and price and defense >= price and plan is not None and getattr(plan, "trail_stop", None):
            trail = float(plan.trail_stop)
            defense = trail if trail < price else None
        bits = []
        if boundary:
            bits.append(f"分界 {_fmt(boundary)}")
        if defense:
            bits.append(f"防守 {_fmt(defense)}")
        bg, fg = (spec[2], spec[3]) if spec and len(spec) >= 4 else ("#f59e0b", "#1f1400")
        return _with_bear_sub(res, ("高檔換手・先降風險", " / ".join(bits), bg, fg))
    if spec:
        title, sub = str(spec[0] or ""), str(spec[1] or "") if len(spec) > 1 else ""
        price = _f(audit.get("price"))
        defense = defense_price(res)
        if defense > 0 and price >= defense and any(w in f"{title}{sub}" for w in ("跌破", "破原", "破位")):
            sub = re.sub(r"帶量跌破[・|/]?", "", sub).strip("・ ")
            if any(w in title for w in ("跌破", "破原", "破位")):
                spec = None
            else:
                spec = (title, sub, spec[2], spec[3])
        if spec:
            return _with_bear_sub(res, tuple(spec))
    return ()

_EMPTY_SHELL = re.compile(r"（([^）]*)）")
_PRICE_TAG = re.compile(
    r"(防守|失效|頸線|爆量撐|現價|當前收盤|守穩|型態目標)\s*([0-9]+(?:\.[0-9]+)?)"
)
PRICE_Y_TOL = 0.005
_FUTURE_DATE = re.compile(
    r"(20\d{2})[/-](\d{1,2})[/-](\d{1,2})|(?<!\d)(\d{1,2})/(\d{1,2})(?!\d)"
)
# 公開公告／官方收盤基準上的日期，不是把未來軸索引換算成的假日期。
_OFFICIAL_DATE_NOTE = ("處置", "出關", "分盤", "官方收盤", "觀測基準", "即時報價")
_FORECAST_DATE_NOTE = ("起算第", "交易日約")
_DEFENSE_TAG = re.compile(
    r"(?:距防守|(?<![移動])防守)\s*([0-9]+(?:\.[0-9]+)?)(?!\d)|(?<![突跌])破\s+([0-9]+(?:\.[0-9]+)?)(?!\.?\d)(?!\s*失效)"
)


def defense_price(res: Any) -> float:
    """頂欄、放大鏡、戰術區、右軸共用的那一個防守價。"""
    vm = getattr(res, "scenario_view", None)
    for raw in (
        getattr(vm, "defense", None) if vm is not None else None,
        getattr(getattr(res, "plan", None), "trail_stop", None),
    ):
        try:
            val = float(raw or 0)
        except (TypeError, ValueError):
            val = 0.0
        if val > 0:
            return val
    for key, raw in (getattr(res, "fib_levels", None) or {}).items():
        if "防守" not in str(key):
            continue
        try:
            val = float(raw or 0)
        except (TypeError, ValueError):
            val = 0.0
        if val > 0:
            return val
    try:
        inv = float(getattr(res, "invalidation_price", 0) or 0)
    except (TypeError, ValueError):
        inv = 0.0
    return inv if inv > 0 else 0.0


def assert_portrait_stack(fig) -> List[str]:
    """直式必須是 1200×1800 全寬上下堆疊，近端抬頭不壓圖，非買訊只出現一次。"""
    bad: List[str] = []
    dpi = float(getattr(fig, "dpi", 0) or 0)
    px = (round(float(fig.get_figwidth()) * dpi), round(float(fig.get_figheight()) * dpi))
    if px != (1200, 1800):
        bad.append(f"畫布不是 1200×1800（{px[0]}×{px[1]}）")
    main = next((ax for ax in fig.axes if getattr(ax, "_wayne_role", "") == "main"), None)
    inset = next((ax for ax in fig.axes if getattr(ax, "_wayne_inset", False)), None)
    for ax, name in ((main, "日K"), (inset, "近端")):
        if ax is None:
            bad.append(f"缺{name}繪圖區")
            continue
        box = ax.get_position()
        if abs(float(box.x0) - 0.0300) > 0.008 or abs(float(box.width) - 0.8000) > 0.008:
            bad.append(f"{name}寬度不是畫布 80%")
    if main is not None and inset is not None and abs(float(main.get_position().x0) - float(inset.get_position().x0)) > 0.008:
        bad.append("日K與近端結構 X 範圍不一致")
    title = next((t for t in fig.texts if "近端細微結構" in str(t.get_text() or "")), None)
    gap = next((
        t for t in fig.texts
        if "距防守" in str(t.get_text() or "") and str(t.get_text() or "").startswith("現價")
    ), None)
    if title is None or gap is None or not str(gap.get_text() or "").strip():
        bad.append("近端抬頭缺標題或現價距防守")
    elif inset is not None:
        fig.canvas.draw()
        rend = fig.canvas.get_renderer()
        ib = inset.get_window_extent(rend)
        for text in (title, gap):
            if text.get_window_extent(rend).overlaps(ib):
                bad.append("現價距防守壓到近端繪圖區")
                break
        if getattr(inset, "_wayne_micro", "") == "plot":
            ticks = _visible_ticklabels(inset.yaxis)
            if len(ticks) < 4:
                bad.append("近端刻度少於 4")
    blob = "\n".join(str(t.get_text() or "") for t in fig.texts if t.get_visible())
    if any("_" in str(t.get_text() or "") and float(t.get_position()[1]) >= 0.90 for t in fig.texts):
        bad.append("主題膠囊含底線")
    if blob.count("非買訊") != 1:
        bad.append(f"非買訊出現 {blob.count('非買訊')} 次")
    for phrase in ("未標滿前不補假浪號", "週線只看位階", "垂直高度 H", "執行紀律：進場：", "前段平台待收盤", "W5_", "C波_"):
        if phrase in blob:
            bad.append(f"卡片留了說明書字：{phrase}")
    for text in fig.texts:
        raw = str(text.get_text() or "")
        y = float(text.get_position()[1])
        if 0.86 <= y <= 0.92 and text.get_fontsize() < 10.5 and "非買訊" in raw:
            bad.append("表頭字級低於 10.5pt")
            break
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    limit = 0.975 * float(fig.bbox.width)
    for ax in fig.axes:
        artists = list(getattr(ax, "texts", [])) + _visible_ticklabels(ax.yaxis)
        for text in artists:
            if not text.get_visible():
                continue
            if text.get_window_extent(rend).x1 > limit + 1:
                bad.append("右側座標槽文字溢位")
                return bad
    return bad


def assert_phone_layout(fig) -> List[str]:
    """直式畫布、主圖與放大鏡不被長文蓋住、下半部雙卡字級與三劇本。"""
    bad: List[str] = []
    width, height = fig.get_size_inches()
    if not height > width:
        bad.append("畫布不是直式")
    main = next((ax for ax in fig.axes if getattr(ax, "_wayne_role", "") == "main"), None)
    if main is None:
        bad.append("沒有主K軸")
    else:
        for text in main.texts:
            raw = str(text.get_text() or "")
            if raw.count("\n") >= 2 or raw.count("•") >= 2:
                bad.append("主K軸覆蓋多行說明")
                break
        for artist in getattr(main, "artists", []):
            if artist.__class__.__name__ == "AnnotationBbox":
                bad.append("主K軸覆蓋說明框")
                break
    inset = next((ax for ax in fig.axes if getattr(ax, "_wayne_inset", False)), None)
    if inset is not None:
        top = float(inset.get_position().y1)
        for text in fig.texts:
            raw = str(text.get_text() or "")
            _x, y = text.get_position()
            if top <= float(y) <= top + 0.05 and raw.count("\n") >= 1:
                bad.append("放大鏡上方有多行小字")
                break
    titles = {
        "結構": next((t for t in fig.texts if str(t.get_text() or "").startswith("結構")), None),
        "戰術": next((t for t in fig.texts if str(t.get_text() or "").startswith("戰術")), None),
    }
    if titles["結構"] is None or titles["戰術"] is None:
        bad.append("下半部缺結構卡或戰術卡")
    else:
        if float(titles["結構"].get_fontsize() or 0) < 13 or float(titles["戰術"].get_fontsize() or 0) < 13:
            bad.append("卡片標題小於 13pt")
        if float(titles["結構"].get_position()[0]) > 0.20:
            bad.append("左卡不在左半")
        if float(titles["戰術"].get_position()[0]) < 0.45:
            bad.append("右卡不在右半")
    for text in fig.texts:
        y = float(text.get_position()[1])
        raw = str(text.get_text() or "")
        if y < 0.45 and raw not in ("結構", "戰術") and float(text.get_fontsize() or 0) < 11:
            bad.append("卡片正文小於 11pt")
            break
    blob = "\n".join(str(t.get_text() or "") for t in fig.texts)
    probs = []
    for name in ("劇本甲", "劇本乙", "劇本丙"):
        hit = re.search(name + r"\s*(\d+)%", blob)
        if not hit:
            bad.append(f"右卡缺{name}")
        else:
            probs.append(int(hit.group(1)))
    if len(probs) == 3 and sum(probs) != 100:
        bad.append(f"三劇本機率合計 {sum(probs)}")
    return bad


def _label_price(text: str) -> Optional[float]:
    """標籤最後一個價。倍數 1.382x 與日期 12/16 不算價。"""
    cleaned = re.sub(r"\d{1,2}/\d{1,2}", " ", str(text or ""))
    cleaned = re.sub(r"[0-9]+(?:\.[0-9]+)?x", " ", cleaned, flags=re.IGNORECASE)
    nums = re.findall(r"[0-9]+(?:\.[0-9]+)?", cleaned)
    if not nums:
        return None
    px = float(nums[-1])
    if px < 1:
        return None
    return px


def _price_anchor(text) -> Optional[float]:
    locked = getattr(text, "_wayne_price", None)
    if locked is not None:
        try:
            return float(locked)
        except (TypeError, ValueError):
            pass
    raw = str(text.get_text() or "")
    if text.axes is not None and text.get_transform() == text.axes.transAxes:
        return None
    if raw.startswith("現價") or "距防守" in raw or "～" in raw or "~" in raw or "暫缺" in raw:
        return None
    return _label_price(raw)


def _y_on_price(y: float, px: float) -> bool:
    return abs(float(y) - float(px)) <= max(abs(float(px)), 1.0) * PRICE_Y_TOL


SEAT_STEPS = (
    0.0, -1.5, 1.5, -3.0, 3.0, -4.5, 4.5, -6.0, 6.0, -8.0, 8.0, -10.0, 10.0,
    -13.0, 13.0, -16.0, 16.0, -20.0, 20.0, -24.0, 24.0, -28.0, 28.0,
)
_SEAT_HA = ("left", "center", "right")


def _text_pad_px(text) -> float:
    patch = text.get_bbox_patch()
    pad = 0.0
    if patch is not None:
        try:
            pad = float(getattr(patch.get_boxstyle(), "pad", 0.0) or 0.0)
        except Exception:
            pad = 0.0
    return (pad * float(text.get_fontsize()) + 0.7) * text.figure.dpi / 72.0


def _extent_xyxy(text, rend, pad: float = 0.0) -> Tuple[float, float, float, float]:
    bb = text.get_window_extent(rend)
    if pad:
        bb = bb.padded(pad)
    return (float(bb.x0), float(bb.y0), float(bb.x1), float(bb.y1))


def _xyxy_hits(box: Tuple[float, float, float, float], taken: Sequence[Tuple[float, float, float, float]]) -> bool:
    return any(_box_area(box, other) > 1.0 for other in taken)


def _hide_mark(text) -> None:
    text.set_visible(False)
    text.set_text("")


def seat_x_only(
    ax,
    texts: Sequence[Any],
    *,
    bars: Sequence[Tuple[float, float]] = (),
    hard_ys: Sequence[float] = (),
    soft_ys: Sequence[float] = (),
    obstacles: Sequence[Any] = (),
    steps: Sequence[float] = SEAT_STEPS,
    unit: float = 1.0,
) -> List[Any]:
    """價位標只准橫移（資料座標 X），Y 釘在價上。

    依序入座（texts 由重要到次要）：不准互壓、不准出軸、框不准跨 hard_ys 那條橫線；
    soft_ys 與 K 棒（bars＝每根 (低, 高)，x＝索引）盡量避開。找不到乾淨位置的標直接隱藏，不往上下亂飄。
    左右偏移可切 ha；任何入座都要對已入座可見標做 _box_area > 1.0 檢查。函式結束時不准留下兩顆互壓可見標。
    """
    fig = ax.figure
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    ax_box = ax.get_window_extent(rend)
    taken = [
        _extent_xyxy(o, rend, _text_pad_px(o) + 2)
        for o in obstacles if o.get_visible() and str(o.get_text() or "").strip()
    ]
    hard_px = [float(ax.transData.transform((0.0, y))[1]) for y in hard_ys]
    soft_px = [float(ax.transData.transform((0.0, y))[1]) for y in soft_ys]
    inv = ax.transData.inverted()
    x_lo, x_hi = sorted(ax.get_xlim())
    seated: List[Any] = []

    def _score_box(bb, dx: float) -> Optional[float]:
        if bb.x0 < ax_box.x0 + 1 or bb.x1 > ax_box.x1 - 1 or bb.y0 < ax_box.y0 + 1 or bb.y1 > ax_box.y1 - 1:
            return None
        box = (float(bb.x0), float(bb.y0), float(bb.x1), float(bb.y1))
        if _xyxy_hits(box, taken):
            return None
        if any(bb.y0 - 1 <= hp <= bb.y1 + 1 for hp in hard_px):
            return None
        (dx0, dy0), (dx1, dy1) = inv.transform((bb.x0, bb.y0)), inv.transform((bb.x1, bb.y1))
        k_hits = sum(
            1 for bx, (blo, bhi) in enumerate(bars)
            if dx0 - 0.3 <= bx <= dx1 + 0.3 and blo <= dy1 and bhi >= dy0
        )
        s_hits = sum(1 for sp in soft_px if bb.y0 <= sp <= bb.y1)
        return k_hits * 3.0 + s_hits * 20.0 + abs(float(dx))

    for text in texts:
        if not text.get_visible() or not str(text.get_text() or "").strip():
            continue
        x0 = float(text.get_position()[0])
        y0 = float(text.get_position()[1])
        ha0 = str(text.get_ha() or "center")
        va0 = str(text.get_va() or "center")
        pad_px = _text_pad_px(text)
        best: Optional[Tuple[float, float, str]] = None
        for ha in (ha0, *[h for h in _SEAT_HA if h != ha0]):
            text.set_ha(ha)
            text.set_va(va0)
            text.set_position((x0, y0))
            for dx in steps:
                nx = x0 + float(dx) * unit
                if not x_lo - 0.5 <= nx <= x_hi + 0.5:
                    continue
                text.set_x(nx)
                bb = text.get_window_extent(rend).padded(pad_px)
                score = _score_box(bb, dx)
                if score is None:
                    continue
                if best is None or score < best[0]:
                    best = (score, nx, ha)
                if score == 0:
                    break
            if best is not None and best[0] == 0:
                break
        if best is None:
            _hide_mark(text)
            text.set_x(x0)
            text.set_ha(ha0)
            text.set_va(va0)
            continue
        _score, nx, ha = best
        text.set_visible(True)
        text.set_ha(ha)
        text.set_va(va0)
        text.set_position((nx, y0))
        box = _extent_xyxy(text, rend, pad_px + 2)
        if _xyxy_hits(box, taken):
            _hide_mark(text)
            text.set_x(x0)
            text.set_ha(ha0)
            text.set_va(va0)
            continue
        taken.append(box)
        seated.append(text)

    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    keep: List[Any] = []
    keep_boxes: List[Tuple[float, float, float, float]] = []
    for text in seated:
        if not text.get_visible() or not str(text.get_text() or "").strip():
            continue
        box = _extent_xyxy(text, rend)
        if _xyxy_hits(box, keep_boxes):
            _hide_mark(text)
            continue
        keep.append(text)
        keep_boxes.append(box)
    return keep


def assert_price_labels_match_lines(fig) -> List[str]:
    """右軸與放大鏡價位標的繪製 Y，必須和標籤上的數字差在 0.5% 以內。"""
    bad: List[str] = []
    for ax in fig.axes:
        lines: List[float] = []
        for ln in ax.lines:
            ys = list(ln.get_ydata())
            if len(ys) >= 2 and abs(float(ys[0]) - float(ys[-1])) <= max(abs(float(ys[0])), 1.0) * 1e-6:
                lines.append(float(ys[0]))
        yaxis = ax.get_yaxis_transform()
        inset = bool(getattr(ax, "_wayne_inset", False))
        for text in ax.texts:
            if not text.get_visible() or not str(text.get_text() or "").strip():
                continue
            on_axis = text.get_transform() == yaxis
            if not inset and not on_axis:
                continue
            px = _price_anchor(text)
            if px is None:
                continue
            drawn = float(text.get_position()[1])
            if not _y_on_price(drawn, px):
                bad.append(f"價位標 Y 偏離 {text.get_text()[:24]} @{drawn:.2f}")
            if lines and not any(abs(px - yv) <= max(px, 1.0) * PRICE_Y_TOL for yv in lines):
                if on_axis:
                    bad.append(f"價線與標籤不符 {text.get_text()[:24]}")
    bad.extend(_axis_text_fits(fig))
    return bad


def _axis_text_fits(fig) -> List[str]:
    """右軸與放大鏡文字的右緣必須留在圖內，不能被裁成 1.382x 57...。"""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    limit = float(fig.bbox.width) - 2.0
    bad: List[str] = []
    inset = next((ax for ax in fig.axes if getattr(ax, "_wayne_inset", False)), None)
    inset_box = inset.get_window_extent(renderer) if inset is not None else None
    for ax in fig.axes:
        yaxis = ax.get_yaxis_transform()
        pool = []
        if getattr(ax, "_wayne_role", "") == "main":
            pool = [t for t in ax.texts if t.get_transform() == yaxis and str(t.get_text() or "").strip()]
        elif getattr(ax, "_wayne_inset", False):
            pool = _visible_ticklabels(ax.yaxis)
        for text in pool:
            box = text.get_window_extent(renderer)
            if box.x1 > limit:
                bad.append(f"文字被裁切 {text.get_text()[:24]}")
            if inset_box is not None and getattr(ax, "_wayne_role", "") == "main":
                if _box_area(
                    (box.x0, box.y0, box.x1, box.y1),
                    (inset_box.x0, inset_box.y0, inset_box.x1, inset_box.y1),
                ) > 0:
                    bad.append(f"右軸文字壓到放大鏡 {text.get_text()[:24]}")
    return bad


def assert_no_future_dates(fig, asof_ymd: str) -> List[str]:
    """橫軸與波浪標籤不准把未來的軸索引畫成日期。

    處置窗口、出關日、官方收盤基準是公開日期，整段略過；
    刻度或轉折標上的 12/26 仍算未來日期。
    """
    digits = "".join(ch for ch in str(asof_ymd or "") if ch.isdigit())
    if len(digits) < 8:
        return []
    asof = datetime.strptime(digits[:8], "%Y%m%d").date()
    bad: List[str] = []
    blobs = [t.get_text() for t in fig.texts]
    for ax in fig.axes:
        blobs.extend(t.get_text() for t in ax.texts)
        blobs.extend(t.get_text() for t in ax.get_xticklabels())
    exempt_tokens = set()
    for raw in blobs:
        src = str(raw or "").replace("\n", " ")
        if any(k in src for k in _OFFICIAL_DATE_NOTE):
            exempt_tokens.update(match.group(0) for match in _FUTURE_DATE.finditer(src))
    seen = set()
    for raw in blobs:
        src = str(raw or "").replace("\n", " ")
        if any(k in src for k in _OFFICIAL_DATE_NOTE + _FORECAST_DATE_NOTE):
            continue
        for match in _FUTURE_DATE.finditer(src):
            token = match.group(0)
            if token in seen or token in exempt_tokens:
                continue
            if match.group(1):
                day = datetime(int(match.group(1)), int(match.group(2)), int(match.group(3))).date()
            else:
                month, dom = int(match.group(4)), int(match.group(5))
                year = asof.year + (1 if month < asof.month - 6 else 0)
                try:
                    day = datetime(year, month, dom).date()
                except ValueError:
                    continue
            if day > asof:
                seen.add(token)
                bad.append(f"未來日期 {token}")
    return bad


_DATE_TICK = re.compile(r"^\d{2}/\d{2}$")
_WAVE_WORDS = ("浪", "修正", "推動")


def _visible_ticklabels(axis) -> List[Any]:
    """只算真的畫在視窗內的刻度字（定位器會多給視窗外的刻度）。"""
    lo, hi = sorted(axis.get_view_interval())
    span = (hi - lo) or 1.0
    out = []
    for tick in axis.get_major_ticks():
        lab = tick.label1
        right = getattr(tick, "label2", None)
        if right is not None and right.get_visible() and str(right.get_text() or "").strip():
            lab = right
        if not (tick.get_visible() and lab.get_visible() and str(lab.get_text() or "").strip()):
            continue
        loc = float(tick.get_loc())
        if lo - span * 1e-6 <= loc <= hi + span * 1e-6:
            out.append(lab)
    return out


def assert_portrait_dates_clear(fig) -> List[str]:
    """直式 X 軸日期不得壓進量柱，也不得被下方卡片切到。"""
    if float(fig.get_figheight()) <= float(fig.get_figwidth()):
        return []
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    bad: List[str] = []
    cards = [
        artist.get_window_extent(rend)
        for artist in getattr(fig, "artists", [])
        if artist.__class__.__name__ == "FancyBboxPatch" and artist.get_visible()
    ]

    def _hit(label, boxes, phrase: str) -> None:
        if not label.get_visible() or not str(label.get_text() or "").strip():
            return
        bb = label.get_window_extent(rend)
        for box in boxes:
            overlap_y = min(bb.y1, box.y1) - max(bb.y0, box.y0)
            overlap_x = min(bb.x1, box.x1) - max(bb.x0, box.x0)
            if overlap_y > 3 and overlap_x > 3:
                bad.append(phrase)
                return

    vol = next((ax for ax in fig.axes if getattr(ax, "_wayne_role", "") == "volume"), None)
    if vol is not None:
        bars = [patch.get_window_extent(rend) for patch in vol.patches if patch.get_visible()]
        for lab in vol.get_xticklabels():
            _hit(lab, bars, "成交量日期壓到量柱")
            _hit(lab, cards, "成交量日期壓到卡片")
            if bad:
                return bad
    inset = next((ax for ax in fig.axes if getattr(ax, "_wayne_inset", False)), None)
    if inset is not None:
        for lab in inset.get_xticklabels():
            _hit(lab, cards, "近端日期被卡片切到")
            if bad:
                return bad
    return bad


def assert_portrait_card_lines(fig, res: Any) -> List[str]:
    """左卡寫進去的每一列前綴都要留在畫布上，不准寫到一半被框裁掉。"""
    if float(fig.get_figheight()) <= float(fig.get_figwidth()):
        return []
    from scenario_view_model import portrait_card_rows

    left, _right = portrait_card_rows(res)
    blob = "\n".join(str(text.get_text() or "") for text in fig.texts if text.get_visible())
    bad: List[str] = []
    for line in left:
        prefix = str(line).split("：", 1)[0]
        if prefix and prefix not in blob:
            bad.append(f"左卡缺行 {prefix}")
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    card = [t for t in fig.texts if getattr(t, "_wayne_card", "") == "L" and t.get_visible()]
    boxes = [t.get_window_extent(rend) for t in card]
    for a, b in zip(boxes, boxes[1:]):
        if a.y0 < b.y1 - 1:
            bad.append("左卡行距重疊")
            break
    floor_px = float(fig.bbox.height) * 0.012
    for box in boxes:
        if box.y0 < floor_px - 2 or box.x1 > float(fig.bbox.width) - 2:
            bad.append("左卡文字超出卡片")
            break
    return bad


def assert_date_ticks(fig) -> List[str]:
    """底部 X 軸只寫日期 MM/DD：不准浪名、不准字黏在一起。"""
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    bad: List[str] = []
    for ax in fig.axes:
        ticks = _visible_ticklabels(ax.xaxis)
        for t in ticks:
            raw = str(t.get_text()).strip()
            if any(w in raw for w in _WAVE_WORDS):
                bad.append(f"日期軸寫浪名 {raw[:12]}")
            elif not _DATE_TICK.match(raw):
                bad.append(f"日期軸不是 MM/DD {raw[:12]}")
        boxes = sorted((t.get_window_extent(rend) for t in ticks), key=lambda b: b.x0)
        if any(a.x1 + 1 > b.x0 for a, b in zip(boxes, boxes[1:])):
            bad.append("日期刻度互壓")
    return bad


def assert_axis_ticks_apart(fig) -> List[str]:
    """價刻度（主圖）與量刻度（量圖）分屬兩軸，視窗像素不准重疊、中間要有空帶。"""
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    main = next((ax for ax in fig.axes if getattr(ax, "_wayne_role", "") == "main"), None)
    vol = next((ax for ax in fig.axes if getattr(ax, "_wayne_role", "") == "volume"), None)
    if main is None or vol is None:
        return []
    price = [t.get_window_extent(rend) for t in _visible_ticklabels(main.yaxis)]
    volume = [t.get_window_extent(rend) for t in _visible_ticklabels(vol.yaxis)]
    bad: List[str] = []
    for a in price:
        for b in volume:
            if a.overlaps(b):
                bad.append("價刻度壓到量刻度")
                return bad
    if price and volume and min(a.y0 for a in price) <= max(b.y1 for b in volume) + 2:
        bad.append("價刻度與量刻度沒有空帶")
    return bad


_BEAR_EXHAUST_WORD = "空頭五波已近尾聲"
_BULL_ACCUM_WORD = "低檔吸籌"


def card_side_conflicts(side: str, blob: str, *, bear_impulse: bool = False) -> List[str]:
    """卡片戰術要跟結構同一邊：多頭結構不准寫空頭五波尾聲；空頭主跌不准寫低檔吸籌。"""
    text = str(blob or "")
    bad: List[str] = []
    if side == "bull" and _BEAR_EXHAUST_WORD in text:
        bad.append("多頭結構配空頭五波尾聲")
    if (side == "bear" or bear_impulse) and _BULL_ACCUM_WORD in text:
        bad.append("空頭結構配低檔吸籌")
    return bad


def assert_card_side(fig, res: Any) -> List[str]:
    from scenario_view_model import bear_phase, structure_side

    side = structure_side(res)
    blob = "\n".join(str(t.get_text() or "") for t in fig.texts if t.get_visible())
    try:
        last_c = float((getattr(res, "face", None) or {}).get("live_px") or 0)
    except (TypeError, ValueError):
        last_c = 0.0
    return card_side_conflicts(side, blob, bear_impulse=bear_phase(res, last_c) == "impulse")


def assert_main_marks_clear(fig) -> List[str]:
    """主圖 K 線上的浪點標：框零重疊、不出主圖、不壓收盤橫線。"""
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    bad: List[str] = []
    for ax in fig.axes:
        if getattr(ax, "_wayne_role", "") != "main":
            continue
        box = ax.get_window_extent(rend)
        marks = [
            t for t in ax.texts
            if t.get_visible() and str(t.get_text() or "").strip() and t.get_transform() == ax.transData
        ]
        segments = []
        for ln in ax.lines:
            if not getattr(ln, "_wayne_close_line", False):
                continue
            seg = []
            for xv, yv in zip(ln.get_xdata(), ln.get_ydata()):
                try:
                    fx, fy = float(xv), float(yv)
                except (TypeError, ValueError):
                    seg = []
                    continue
                if fx != fx or fy != fy:
                    if len(seg) >= 2:
                        segments.append(seg)
                    seg = []
                    continue
                seg.append((fx, fy))
            if len(seg) >= 2:
                segments.append(seg)
        boxes = [(t, t.get_window_extent(rend)) for t in marks]
        for t, bb in boxes:
            name = str(t.get_text())[:12]
            if bb.x0 < box.x0 - 1 or bb.x1 > box.x1 + 1 or bb.y0 < box.y0 - 1 or bb.y1 > box.y1 + 1:
                bad.append(f"主圖標出界 {name}")
            struck = False
            if _price_anchor(t) is not None:
                for seg in segments:
                    for (x0, y0), (x1, y1) in zip(seg, seg[1:]):
                        py = float(ax.transData.transform((0.0, y0))[1])
                        if not (bb.y0 + 1 < py < bb.y1 - 1):
                            continue
                        px0 = float(ax.transData.transform((x0, y0))[0])
                        px1 = float(ax.transData.transform((x1, y1))[0])
                        lo, hi = min(px0, px1), max(px0, px1)
                        if min(bb.x1, hi) - max(bb.x0, lo) > 2:
                            struck = True
                            break
                    if struck:
                        break
            if struck:
                bad.append(f"主圖標壓收盤線 {name}")
        for i, (a, ba) in enumerate(boxes):
            for b, bb in boxes[i + 1:]:
                if _box_area((ba.x0, ba.y0, ba.x1, ba.y1), (bb.x0, bb.y0, bb.x1, bb.y1)) > 1.0:
                    bad.append(f"主圖標互壓 {str(a.get_text())[:8]}|{str(b.get_text())[:8]}")
    return bad


def assert_reward_risk(fig) -> List[str]:
    """卡片賺賠比必須等於 (主目標 − 現價) / (現價 − 防守)，不准改用失效價。"""
    from scenario_view_model import shown_rr

    blob = "\n".join(
        str(t.get_text() or "")
        for ax in list(fig.axes) + [fig]
        for t in getattr(ax, "texts", [])
        if t.get_visible()
    )
    rr_hit = re.search(r"賺賠比\s*([0-9]+(?:\.[0-9]+)?)", blob)
    tgt_hit = None
    def_hit = None
    for ax in fig.axes:
        if getattr(ax, "_wayne_role", "") != "main":
            continue
        for text in ax.texts:
            raw = str(text.get_text() or "").strip()
            if tgt_hit is None and raw.startswith("目標"):
                tgt_hit = re.match(r"目標\s*([0-9]+(?:\.[0-9]+)?)", raw)
            if def_hit is None:
                def_hit = re.search(r"防守\s*([0-9]+(?:\.[0-9]+)?)", raw)
    px_hit = re.search(r"收盤\s*([0-9]+(?:\.[0-9]+)?)", blob)
    if px_hit is None:
        px_hit = re.search(r"(?<!昨)收\s*([0-9]+(?:\.[0-9]+)?)", blob)
    if px_hit is None:
        px_hit = re.search(r"現價\s*([0-9]+(?:\.[0-9]+)?)", blob)
    if px_hit is None:
        px_hit = re.search(r"(?<!昨)均\s*([0-9]+(?:\.[0-9]+)?)", blob)
    if not (rr_hit and tgt_hit and def_hit and px_hit):
        return []
    price = float(px_hit.group(1))
    expect = shown_rr(price, float(tgt_hit.group(1)), float(def_hit.group(1)))
    if expect <= 0:
        return []
    shown = float(rr_hit.group(1))
    if abs(shown - expect) > 0.011:
        return [f"賺賠比 {shown:.2f} 不等於 (目標-現價)/(現價-防守) {expect:.2f}"]
    return []


def assert_header_move(fig) -> List[str]:
    """興櫃漲跌跟昨均／均；上市櫃單日漲跌幅落在板別限制內。"""
    texts = [str(t.get_text() or "") for t in fig.texts if t.get_visible()]
    blob = "\n".join(texts)
    move = re.search(r"([▲▼])\s*([0-9]+(?:\.[0-9]+)?)\s*\(([+-][0-9]+(?:\.[0-9]+)?)%\)", blob)
    if not move:
        return []
    sign = -1.0 if move.group(1) == "▼" else 1.0
    points = sign * float(move.group(2))
    pct = float(move.group(3))
    bad: List[str] = []
    em = re.search(r"昨均\s*([0-9]+(?:\.[0-9]+)?).{0,40}?均\s*([0-9]+(?:\.[0-9]+)?)", blob)
    if em:
        prev, last = float(em.group(1)), float(em.group(2))
        if prev > 0:
            expect_pts = last - prev
            expect_pct = expect_pts / prev * 100.0
            if abs(points - expect_pts) > 0.02 or abs(pct - expect_pct) > 0.02:
                bad.append(
                    f"興櫃漲跌 {points:.2f} ({pct:+.2f}%) 不等於均-昨均 {expect_pts:.2f} ({expect_pct:+.2f}%)"
                )
    official = getattr(fig, "_wayne_official_pct", None)
    limit = getattr(fig, "_wayne_limit_pct", None)
    bars = int(getattr(fig, "_wayne_bar_count", 0) or 0)
    # 沒有官方漲跌幅的合成缺口（恢復交易、短樣本）不是單日板別。有官方數才核對。
    if official is not None and em is None and abs(pct - float(official)) > 0.05:
        bad.append(f"漲跌幅 {pct:+.2f}% 不等於官方 {float(official):+.2f}%")
    if (
        official is not None
        and em is None
        and limit is not None
        and bars >= 40
        and abs(float(official)) <= float(limit) * 100.0 + 0.05
        and abs(pct) > float(limit) * 100.0 + 0.05
    ):
        bad.append(f"上市櫃漲跌幅 {pct:+.2f}% 超出板別 ±{float(limit) * 100:.0f}%")
    return bad


def assert_break_below_defense(fig) -> List[str]:
    """破原防守只在收盤／現價低於同一條防守價時出現。"""
    blob = "\n".join(
        str(t.get_text() or "")
        for ax in list(fig.axes) + [fig]
        for t in getattr(ax, "texts", [])
        if t.get_visible()
    )
    if "破原防守" not in blob:
        return []
    price = 0.0
    defense = 0.0
    px_hit = re.search(r"(?:現價|收)\s*([0-9]+(?:\.[0-9]+)?)", blob)
    def_hit = re.search(r"防守\s*([0-9]+(?:\.[0-9]+)?)", blob)
    if px_hit:
        price = float(px_hit.group(1))
    if def_hit:
        defense = float(def_hit.group(1))
    if price > 0 and defense > 0 and price >= defense:
        return [f"未跌破防守 {defense} 卻亮破原防守（現價 {price}）"]
    return []


def assert_no_bare_inset_prices(fig) -> List[str]:
    """放大鏡不准只留沒有名稱的裸數字。"""
    bad: List[str] = []
    for ax in fig.axes:
        if not getattr(ax, "_wayne_inset", False):
            continue
        for text in ax.texts:
            if not text.get_visible():
                continue
            raw = str(text.get_text() or "").strip()
            if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw):
                bad.append(f"放大鏡裸數字 {raw}")
    return bad


def assert_defense_label_box(fig) -> List[str]:
    """放大鏡防守字要有不透明底，蓋住黃色虛線。"""
    bad: List[str] = []
    for ax in fig.axes:
        if not getattr(ax, "_wayne_inset", False):
            continue
        for text in ax.texts:
            raw = str(text.get_text() or "")
            if not text.get_visible() or not re.search(r"防守\s*[0-9]", raw):
                continue
            patch = text.get_bbox_patch()
            alpha = float(patch.get_alpha() or 0) if patch is not None else 0.0
            if patch is None or alpha < 0.99 or float(text.get_zorder() or 0) < 10:
                bad.append(f"防守標沒有不透明底 {str(text.get_text())[:16]}")
    return bad


def assert_header_face(fig) -> List[str]:
    """股名不留 nan；表頭同一產業名只出現一次。"""
    bad: List[str] = []
    head = []
    for text in fig.texts:
        if not text.get_visible():
            continue
        raw = str(text.get_text() or "")
        if re.search(r"(?i)(?<![A-Za-z])nan(?![A-Za-z])", raw):
            bad.append("股名是 nan")
        try:
            if float(text.get_position()[1]) >= 0.90:
                head.append(raw)
        except Exception:
            continue
    tokens: List[str] = []
    for raw in head:
        for part in re.split(r"[｜|\n、,，\s]+", raw.replace("★", " ")):
            part = part.strip()
            if len(part) >= 2 and not re.fullmatch(r"[\d./:：%+-]+", part):
                tokens.append(part)
    for token in set(tokens):
        if tokens.count(token) > 1:
            bad.append(f"產業副標重複 {token}")
    return bad


def _box_area(a, b) -> float:
    x0 = max(a[0], b[0])
    y0 = max(a[1], b[1])
    x1 = min(a[2], b[2])
    y1 = min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    return (x1 - x0) * (y1 - y0)


def _snap_price_ys(targets) -> None:
    for text in targets:
        px = _price_anchor(text)
        if px is None:
            continue
        x, y = text.get_position()
        if not _y_on_price(float(y), px):
            text.set_position((x, float(px)))


def _merge_name(raw: Any) -> str:
    """同價併標時只帶名稱、不重複印價；只剩一個觸發字（破／過／守）就不帶。"""
    name = re.sub(r"\s*[0-9]+(?:\.[0-9]+)?\s*$", "", str(raw or "").strip()).strip(" ／/｜")
    return name if len(name) >= 2 else ""


def _seat_portrait_inset_tags(fig) -> None:
    """直式近端價籤右對齊收進右側槽，左緣讓過刻度，避免撞 Y 軸也避免溢出畫布。"""
    if fig.get_figheight() <= fig.get_figwidth():
        return
    slot_right = float(fig.bbox.width) * 0.968
    for ax in fig.axes:
        if not getattr(ax, "_wayne_inset", False):
            continue
        ax.tick_params(axis="y", labelsize=7, pad=1)
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        ticks = _visible_ticklabels(ax.yaxis)
        tick_right = ax.get_window_extent(renderer).x1 + 4
        if ticks:
            tick_right = max(t.get_window_extent(renderer).x1 for t in ticks) + 3
        yaxis = ax.get_yaxis_transform()
        slot_x = float(yaxis.inverted().transform((slot_right, 0.0))[0])
        tags = []
        for text in ax.texts:
            raw = str(text.get_text() or "")
            if not text.get_visible() or not raw.strip():
                continue
            if text.get_transform() == ax.transAxes or any(k in raw for k in ("爆量", "前壓", "暫缺")):
                continue
            if type(text.get_transform()).__name__ != "BlendedGenericTransform":
                continue
            tags.append(text)
        for text in tags:
            y = text.get_position()[1]
            text.set_transform(yaxis)
            text.set_ha("right")
            text.set_clip_on(False)
            text.set_position((slot_x, y))
            for _ in range(14):
                fig.canvas.draw()
                bb = text.get_window_extent(renderer)
                if bb.x0 >= tick_right - 0.5 and bb.x1 <= slot_right + 1:
                    break
                if text.get_fontsize() <= 6.2:
                    raw = str(text.get_text() or "")
                    if "｜" in raw:
                        text.set_text(raw.split("｜")[0])
                        continue
                    break
                text.set_fontsize(text.get_fontsize() - 0.3)
        fig.canvas.draw()
        visible = _visible_ticklabels(ax.yaxis)
        spare = len(visible) - 4
        if spare <= 0:
            continue
        boxes = [t.get_window_extent(renderer) for t in tags if t.get_visible()]
        for tick in visible:
            if spare <= 0:
                break
            tb = tick.get_window_extent(renderer)
            if any(tb.overlaps(b) for b in boxes):
                tick.set_visible(False)
                spare -= 1


def _nudge_left_foot_off_defense(fig) -> None:
    """左腳底留在自己的 K 棒旁，往左讓到不壓右側槽的防守價籤。"""
    if fig.get_figheight() <= fig.get_figwidth():
        return
    main = next((ax for ax in fig.axes if getattr(ax, "_wayne_role", "") == "main"), None)
    if main is None:
        return
    feet = [
        t for t in main.texts
        if t.get_visible() and "左腳" in str(t.get_text() or "") and "防守" not in str(t.get_text() or "")
    ]
    defs = [t for t in main.texts if t.get_visible() and "防守" in str(t.get_text() or "")]
    if not feet or not defs:
        return
    for foot in feet:
        for _ in range(18):
            fig.canvas.draw()
            renderer = fig.canvas.get_renderer()
            fb = foot.get_window_extent(renderer)
            if not any(fb.overlaps(d.get_window_extent(renderer).padded(2)) for d in defs):
                break
            x, y = foot.get_position()
            px, py = foot.get_transform().transform((x, y))
            nx, _ny = foot.get_transform().inverted().transform((px - 12.0, py))
            anchor = _price_anchor(foot)
            foot.set_position((float(nx), float(anchor if anchor is not None else y)))


def dodge_axis_and_inset_text(fig) -> List[str]:
    """右軸與放大鏡文字框零重疊。鎖價標籤只准橫向退讓，Y 留在 0.5% 內。"""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    targets = []
    for ax in fig.axes:
        if getattr(ax, "_wayne_inset", False):
            targets.extend(t for t in ax.texts if t.get_visible() and str(t.get_text() or "").strip())
        elif getattr(ax, "_wayne_role", "") == "main":
            yaxis = ax.get_yaxis_transform()
            targets.extend(
                t for t in ax.texts
                if t.get_visible() and str(t.get_text() or "").strip() and t.get_transform() == yaxis
            )
    if len(targets) < 2:
        return []
    _snap_price_ys(targets)
    inset = next((ax for ax in fig.axes if getattr(ax, "_wayne_inset", False)), None)

    def boxes():
        fig.canvas.draw()
        out = []
        for text in targets:
            if not text.get_visible() or not str(text.get_text() or "").strip():
                continue
            bb = text.get_window_extent(renderer).expanded(1.0, 1.0).padded(1.5)
            out.append((text, (bb.x0, bb.y0, bb.x1, bb.y1)))
        return out

    def merge_same_price() -> None:
        seen: List[Any] = []
        for text in targets:
            if not text.get_visible():
                continue
            px = _price_anchor(text)
            if px is None:
                continue
            host = None
            line = text.get_transform() == text.axes.get_yaxis_transform()
            for old in seen:
                if old.axes is not text.axes:
                    continue
                old_line = old.get_transform() == old.axes.get_yaxis_transform()
                if line != old_line:
                    continue
                op = _price_anchor(old)
                if op is not None and _y_on_price(px, op):
                    host = old
                    break
            if host is None:
                seen.append(text)
                continue
            extra = _merge_name(text.get_text())
            if extra and extra not in str(host.get_text() or ""):
                host.set_text(str(host.get_text() or "").strip() + "｜" + extra)
            text.set_visible(False)
            text.set_text("")

    merge_same_price()
    portrait = fig.get_figheight() > fig.get_figwidth()
    slot_x = 1.10 if portrait else 0.01
    for text in targets:
        ax = text.axes
        if not getattr(ax, "_wayne_inset", False) or not text.get_visible():
            continue
        lock = getattr(text, "_wayne_lock_y", None)
        if lock is not None and _price_anchor(text) is None:
            if portrait and type(text.get_transform()).__name__ == "BlendedGenericTransform":
                continue
            text.set_y(float(lock))
            continue
        anchor = _price_anchor(text)
        if anchor is None:
            continue
        if text.get_transform() == ax.get_yaxis_transform():
            if portrait:
                continue
            text.set_ha("left")
            text.set_position((slot_x, float(anchor)))
    fig.canvas.draw()
    line_labels = [
        t for t in targets
        if t.get_visible() and getattr(t.axes, "_wayne_inset", False)
        and t.get_transform() == t.axes.get_yaxis_transform() and _price_anchor(t) is not None
    ]
    line_labels.sort(key=lambda t: float(_price_anchor(t) or 0))
    for i, text in enumerate(line_labels):
        bb = text.get_window_extent(renderer)
        if any(
            other is not text and bb.overlaps(other.get_window_extent(renderer).padded(1))
            for other in line_labels[:i]
        ):
            if portrait:
                if text.get_fontsize() > 6.4:
                    text.set_fontsize(text.get_fontsize() - 0.35)
            else:
                text.set_position((0.46, float(_price_anchor(text))))
    pivots = [
        t for t in targets
        if t.get_visible() and getattr(t.axes, "_wayne_inset", False)
        and t.get_transform() != t.axes.get_yaxis_transform() and _price_anchor(t) is not None
    ]
    for piv in pivots:
        pp = _price_anchor(piv)
        host = next((
            line for line in line_labels
            if line.axes is piv.axes and line.get_visible() and _y_on_price(float(_price_anchor(line) or 0), float(pp))
        ), None)
        if host is None:
            continue
        name = _merge_name(piv.get_text())
        if re.fullmatch(r"[0-9]+-[a-e]", name or ""):
            name = ""
        if name and name not in str(host.get_text() or ""):
            host.set_text(f"{host.get_text()}｜{name}")
        piv.set_visible(False)
        piv.set_text("")
    for inset_ax in {id(t.axes): t.axes for t in targets if getattr(t.axes, "_wayne_inset", False)}.values():
        live = [
            t for t in inset_ax.texts
            if t.get_visible() and getattr(t, "_wayne_lock_y", None) is not None and _price_anchor(t) is None
        ]
        live_ys = [float(t._wayne_lock_y) for t in live]
        mine = [t for t in pivots if t.axes is inset_ax and t.get_visible()]
        for piv in mine:
            if any(_y_on_price(float(_price_anchor(piv) or 0), ly) for ly in live_ys):
                piv.set_visible(False)
                piv.set_text("")
        mine = [t for t in mine if t.get_visible()]
        mine.sort(key=lambda t: (
            0 if "目標" in str(t.get_text()) else 1 if re.search(r"[^\d.\s]", str(t.get_text())) else 2,
        ))
        fixed = [
            t for t in inset_ax.texts
            if t.get_visible() and str(t.get_text() or "").strip() and t not in mine
        ]
        bars_in = [(float(b[3]), float(b[2])) for b in (getattr(inset_ax, "_wayne_bars", None) or [])]
        unit = max(1.0, len(bars_in) / 40.0)
        seat_x_only(inset_ax, mine, bars=bars_in, hard_ys=live_ys, obstacles=fixed, unit=unit)

    def hits_inset(text) -> bool:
        if inset is None or text.axes is inset:
            return False
        fig.canvas.draw()
        box = text.get_window_extent(renderer)
        ib = inset.get_window_extent(renderer)
        return _box_area((box.x0, box.y0, box.x1, box.y1), (ib.x0, ib.y0, ib.x1, ib.y1)) > 0

    def y_overlap(a, b) -> bool:
        return min(a[1], b[1]) - max(a[0], b[0]) > 0

    main = next((ax for ax in fig.axes if getattr(ax, "_wayne_role", "") == "main"), None)
    groups: Dict[int, List[Any]] = {}
    bases = {}
    for text in targets:
        if _price_anchor(text) is None:
            continue
        raw = str(text.get_text() or "")
        if main is not None and text.axes is main:
            if fig.get_figheight() > fig.get_figwidth() and "左腳" in raw and "防守" not in raw:
                continue
            text.set_ha("left")
            text.set_position((1.008, float(_price_anchor(text))))
        groups.setdefault(id(text.axes), []).append(text)
    fig.canvas.draw()
    for text in targets:
        if _price_anchor(text) is None:
            continue
        bases[id(text)] = float(text.get_transform().transform(text.get_position())[0])
    # 直式主圖右側到放大鏡之間有空帶：第二欄先往右排（不蓋 K 棒與收盤線），排不下才往左退。
    direction = 1.0 if fig.get_figheight() > fig.get_figwidth() else -1.0
    for _pass in range(4):
        fig.canvas.draw()
        for group in groups.values():
            if main is None or group[0].axes is not main:
                continue
            order = sorted(group, key=lambda t: float(_price_anchor(t) or 0))
            cols: List[List[Tuple[float, float]]] = []
            width = max(text.get_window_extent(renderer).width for text in order)
            step = width + 8.0
            for text in order:
                bb = text.get_window_extent(renderer)
                band = (bb.y0 - 1.5, bb.y1 + 1.5)
                chosen = 0
                for i, col in enumerate(cols):
                    if all(not y_overlap(band, old) for old in col):
                        chosen = i
                        break
                else:
                    chosen = len(cols)
                    cols.append([])
                cols[chosen].append(band)
                anchor = float(_price_anchor(text) or text.get_position()[1])
                origin = bases[id(text)] + direction * chosen * step
                inv = text.get_transform().inverted()
                py = text.get_transform().transform(text.get_position())[1]
                text.set_position((float(inv.transform((origin, py))[0]), anchor))
        fig.canvas.draw()
        overflow = False
        for text in targets:
            if _price_anchor(text) is None or main is None or text.axes is not main:
                continue
            edge = text.get_window_extent(renderer)
            if edge.x0 < 1 or edge.x1 > fig.bbox.width * 0.97 or hits_inset(text):
                overflow = True
                if direction > 0:
                    continue
                if text.get_fontsize() > 7.2:
                    text.set_fontsize(max(7.2, text.get_fontsize() - 0.6))
        if overflow and direction > 0:
            shrunk = False
            for text in targets:
                if main is not None and text.axes is main and text.get_fontsize() > 8.5:
                    text.set_fontsize(max(8.5, text.get_fontsize() - 0.5))
                    shrunk = True
            if shrunk:
                continue
            for text in targets:
                if main is None or text.axes is not main or _price_anchor(text) is None:
                    continue
                text.set_ha("left")
                text.set_position((1.012, float(_price_anchor(text))))
            break
        if not overflow:
            break
    if fig.get_figheight() > fig.get_figwidth() and main is not None:
        for text in targets:
            if text.axes is not main or not text.get_visible() or _price_anchor(text) is None:
                continue
            for _ in range(6):
                fig.canvas.draw()
                if text.get_window_extent(renderer).x1 <= fig.bbox.width * 0.968:
                    break
                if text.get_fontsize() > 6.6:
                    text.set_fontsize(text.get_fontsize() - 0.4)
                    continue
                raw = str(text.get_text() or "")
                if "｜" in raw:
                    text.set_text(raw.split("｜")[0])
                    continue
                break
    for _ in range(8):
        paired = boxes()
        moved = False
        for i in range(len(paired)):
            if _price_anchor(paired[i][0]) is not None:
                continue
            for j in range(len(paired)):
                if i == j or _box_area(paired[i][1], paired[j][1]) <= 0:
                    continue
                text = paired[i][0]
                x, y = text.get_position()
                inv = text.get_transform().inverted()
                overlap_h = min(paired[i][1][3], paired[j][1][3]) - max(paired[i][1][1], paired[j][1][1])
                _x0, y0 = inv.transform((0.0, 0.0))
                _x1, y1 = inv.transform((0.0, max(overlap_h, 1.0) + 3.0))
                text.set_position((x, float(y) + (y1 - y0)))
                moved = True
                break
            if moved:
                break
        if not moved:
            break
    for _ in range(8):
        fig.canvas.draw()
        changed = False
        for text in targets:
            ax = text.axes
            if not getattr(ax, "_wayne_inset", False) or not text.get_visible():
                continue
            ax_box = ax.get_window_extent(renderer)
            bb = text.get_window_extent(renderer)
            portrait_ax = fig.get_figheight() > fig.get_figwidth()
            right_limit = fig.bbox.width - 2 if portrait_ax else ax_box.x1 - 2
            left_limit = ax_box.x0 if portrait_ax else ax_box.x0
            if bb.x1 <= right_limit and bb.x0 >= left_limit:
                continue
            dx = 0.0
            if bb.x1 > right_limit:
                dx = right_limit - bb.x1
            elif bb.x0 < left_limit:
                dx = left_limit - bb.x0
            x, y = text.get_position()
            px, py = text.get_transform().transform((x, y))
            nx, _ny = text.get_transform().inverted().transform((px + dx, py))
            anchor = _price_anchor(text)
            text.set_position((float(nx), float(anchor if anchor is not None else y)))
            changed = True
            if text.get_window_extent(renderer).width > ax_box.width - 4 and text.get_fontsize() > 7.0:
                text.set_fontsize(text.get_fontsize() - 0.4)
        paired = boxes()
        for i in range(len(paired)):
            for j in range(i + 1, len(paired)):
                if paired[i][0].axes is not paired[j][0].axes:
                    continue
                if not getattr(paired[i][0].axes, "_wayne_inset", False):
                    continue
                if _box_area(paired[i][1], paired[j][1]) <= 0:
                    continue
                wide = paired[i][0] if paired[i][1][2] - paired[i][1][0] >= paired[j][1][2] - paired[j][1][0] else paired[j][0]
                if wide.get_fontsize() > 7.0:
                    wide.set_fontsize(wide.get_fontsize() - 0.5)
                    changed = True
        if not changed:
            break
    if fig.get_figheight() > fig.get_figwidth():
        for _ in range(10):
            fig.canvas.draw()
            changed = False
            limit = fig.bbox.width * 0.968
            for ax in fig.axes:
                edge = ax.get_window_extent(renderer).x1 - 10
                for text in ax.texts:
                    if not text.get_visible() or text.get_transform() == ax.transAxes:
                        continue
                    blended = type(text.get_transform()).__name__ == "BlendedGenericTransform"
                    bb = text.get_window_extent(renderer)
                    if blended and bb.x1 > limit:
                        raw = str(text.get_text() or "")
                        if text.get_fontsize() > 8.0:
                            text.set_fontsize(text.get_fontsize() - 0.4)
                        elif "｜" in raw:
                            text.set_text(raw.split("｜")[0])
                        elif " " in raw and raw != (raw[0] + " " + raw.rsplit(" ", 1)[-1]):
                            text.set_text(raw[0] + " " + raw.rsplit(" ", 1)[-1])
                        else:
                            spine = text.axes.get_window_extent(renderer).x1 + 2
                            dx = limit - bb.x1
                            x, y = text.get_position()
                            px, py = text.get_transform().transform((x, y))
                            nx, _ny = text.get_transform().inverted().transform((max(spine, px + dx), py))
                            text.set_position((float(nx), y))
                        changed = True
                        continue
                    if blended or bb.x1 <= edge:
                        continue
                    dx = edge - bb.x1
                    x, y = text.get_position()
                    px, py = text.get_transform().transform((x, y))
                    nx, _ny = text.get_transform().inverted().transform((px + dx, py))
                    text.set_position((nx, y))
                    changed = True
            if not changed:
                break
    _seat_portrait_inset_tags(fig)
    _nudge_left_foot_off_defense(fig)
    if fig.get_figheight() > fig.get_figwidth() and main is not None:
        yaxis = main.get_yaxis_transform()
        pills = [
            t for t in main.texts
            if t.get_visible() and str(t.get_text() or "").strip() and t.get_transform() == yaxis
        ]
        pills.sort(key=lambda t: float(_price_anchor(t) or 0))
        for text in pills:
            fig.canvas.draw()
            bb = text.get_window_extent(renderer)
            for other in pills:
                if other is text:
                    continue
                ob = other.get_window_extent(renderer)
                if not bb.overlaps(ob):
                    continue
                dx = ob.x1 + 6 - bb.x0
                if dx <= 0 or bb.x1 + dx > fig.bbox.width * 0.97:
                    raw = str(text.get_text() or "")
                    short = raw[0] + " " + raw.rsplit(" ", 1)[-1] if " " in raw else raw
                    if short != raw:
                        text.set_text(short)
                        fig.canvas.draw()
                        bb = text.get_window_extent(renderer)
                        dx = ob.x1 + 6 - bb.x0
                if dx > 0 and bb.x1 + dx <= fig.bbox.width * 0.97:
                    x, y = text.get_position()
                    px, py = text.get_transform().transform((x, y))
                    nx, _ny = text.get_transform().inverted().transform((px + dx, py))
                    text.set_position((float(nx), y))
                    fig.canvas.draw()
                    bb = text.get_window_extent(renderer)
    leftover = []
    fig.canvas.draw()
    raw_boxes = []
    for text in targets:
        if not text.get_visible() or not str(text.get_text() or "").strip():
            continue
        bb = text.get_window_extent(renderer)
        raw_boxes.append((text, (bb.x0, bb.y0, bb.x1, bb.y1)))
    for i in range(len(raw_boxes)):
        for j in range(i + 1, len(raw_boxes)):
            a, b = raw_boxes[i][1], raw_boxes[j][1]
            w = min(a[2], b[2]) - max(a[0], b[0])
            h = min(a[3], b[3]) - max(a[1], b[1])
            if w > 2 and h > 2:
                leftover.append(raw_boxes[i][0].get_text()[:16] + "|" + raw_boxes[j][0].get_text()[:16])
    if leftover:
        return ["文字框仍重疊 " + "；".join(leftover[:4])]
    return []


def empty_shell_hits(blob: str) -> List[str]:
    """括號裡的空殼：未計算，或浪區沒有寫進價格。"""
    bad: List[str] = []
    for match in _EMPTY_SHELL.finditer(str(blob or "")):
        inside = match.group(1)
        if "未計算" in inside:
            bad.append(match.group(0))
            continue
        if "浪區" in inside and not re.search(r"\d+\.\d+|\d{3,}", inside):
            bad.append(match.group(0))
    return bad


def assert_one_defense_text(blob: str, price: float) -> List[str]:
    bad: List[str] = []
    if price <= 0:
        return bad
    for left, right in _DEFENSE_TAG.findall(str(blob or "")):
        val = float(left or right)
        if abs(val - price) > max(price, 1.0) * 0.005:
            bad.append(f"防守價不一致 {val} vs {price}")
    return bad


def prev_session_ymd(today: str) -> str:
    d = datetime.strptime(str(today)[:8], "%Y%m%d")
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.strftime("%Y%m%d")


def fill_emerging_t1(rows: Sequence[Dict[str, Any]], today: str, ref_close: float, bars: Sequence[Dict[str, Any]] = ()) -> Tuple[List[Dict[str, Any]], str]:
    """日 K 缺前一交易日時，用官方前日均價與當日分 K 補一根 T-1。已有該日則不動。"""
    out = [dict(r) for r in rows]
    prev = prev_session_ymd(today)
    have = []
    for r in out:
        digits = "".join(ch for ch in str(r.get("date") or "") if ch.isdigit())
        if len(digits) >= 8 and digits[:8] < str(today)[:8]:
            have.append(digits[:8])
    if not have or max(have) >= prev or ref_close <= 0:
        return out, ""
    day = [b for b in bars if str(b.get("t") or "")[:8] == prev]
    o = h = l = c = float(ref_close)
    vol = 1.0
    if day:
        hs = [_f(b.get("h")) for b in day if _f(b.get("h")) > 0]
        ls = [_f(b.get("l")) for b in day if _f(b.get("l")) > 0]
        op = _f(day[0].get("o"))
        if op > 0:
            o = op
        if hs:
            h = max(hs + [c])
        if ls:
            l = min(ls + [c])
        vol = sum(_f(b.get("v") or b.get("volume")) for b in day) or 1.0
    h, l = max(h, o, c), min(l, o, c)
    name = str(out[-1].get("stock_name") or "") if out else ""
    out.append({"date": prev, "stock_name": name, "open": o, "high": h, "low": l, "close": c, "volume": vol})
    out.sort(key=lambda r: "".join(ch for ch in str(r.get("date") or "") if ch.isdigit()))
    return out, f"興櫃 T-1 補齊 {prev[4:6]}/{prev[6:8]} 官方前日均價 {_fmt(c)}"
