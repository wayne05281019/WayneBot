"""單一分析快照、盤中優先級狀態機、出圖前 12 條體檢。

圖表與說明只讀這份快照，不再各自重算漲跌、回撤、防守與失效線。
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
    subwave_dates: List[str] = field(default_factory=list)
    y_min: float = 0.0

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
            "subwave_dates": list(self.subwave_dates),
            "y_min": self.y_min,
            "price": self.price,
            "prev_close": self.prev_close,
            "primary_resistance": self.primary_resistance,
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


def _is_bearish(res: Any) -> bool:
    mode = str(getattr(res, "mode", "") or "")
    title = str(getattr(res, "title_badge", "") or "")
    pat = getattr(res, "chart_pattern", None)
    side = str(getattr(pat, "side", "") or "")
    return mode == "IMPULSE_BEAR" or side == "bear" or "空頭" in title


def _subwave_dates(res: Any) -> List[str]:
    out: List[str] = []
    for piv in getattr(res, "active_sub_pivots", None) or []:
        ds = str(getattr(piv, "date_str", "") or getattr(piv, "t", "") or "")
        digits = "".join(ch for ch in ds if ch.isdigit())
        if len(digits) >= 8:
            out.append(digits[:8])
    return out


def _defense(res: Any, price: float, invalidation: float, downside: float) -> float:
    plan = getattr(res, "plan", None)
    trail = _f(getattr(plan, "trail_stop", None)) if plan is not None else 0.0
    if downside and trail and abs(trail - downside) <= max(downside, 1.0) * 0.01:
        trail = 0.0
    if trail and trail <= price * 1.002:
        return trail
    cands: List[float] = []
    for key, val in (getattr(res, "fib_levels", None) or {}).items():
        ks = str(key)
        if any(s in ks for s in ("防守", "箱底", "0.382", "0.500")):
            v = _f(val)
            if 0 < v <= price * 1.002:
                cands.append(v)
    if invalidation and invalidation <= price * 1.002:
        cands.append(invalidation)
    if not cands:
        return trail
    return max(cands)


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


def build_snapshot(res: Any, quote: Any) -> AnalysisSnapshot:
    price = _f(getattr(quote, "price", None) or getattr(quote, "close", None))
    prev = _f(getattr(quote, "ref_price", None) or getattr(quote, "t1_close", None))
    chg = _f(getattr(quote, "chg_pct", None))
    if not chg and prev:
        chg = (price - prev) / prev * 100.0
    market = _market_zh(str(getattr(quote, "market", "") or ""))
    inv = _f(getattr(res, "invalidation_price", None))
    bear = _is_bearish(res)
    down = _downside(res, price) if bear or (inv and price < inv) else _downside(res, price)
    if not bear:
        pat = getattr(res, "chart_pattern", None)
        if not (pat is not None and str(getattr(pat, "side", "")) == "bear"):
            measured = _f(getattr(pat, "target", None)) if pat is not None else 0.0
            if measured and measured < price and str(getattr(pat, "side", "")) != "bear":
                down = 0.0
    defense = _defense(res, price, inv, down if bear else 0.0)
    resist = _resistance(res, price)
    low = _f(getattr(quote, "low", None)) or price
    high = _f(getattr(quote, "high", None)) or price
    lots = _f(getattr(quote, "cum_lots", None) or getattr(quote, "lots", None))
    retr = b_retracement_pct(res, price)
    level, line, verdict = _classify(res, quote, market, price, low, high, chg, inv, defense, resist, bear, lots)
    down_pct = (down - price) / price * 100.0 if down and price else 0.0
    return AnalysisSnapshot(
        prev_close=prev, change_pct=round(chg, 2), b_retracement_pct=retr,
        primary_defense=defense, primary_resistance=resist, invalidation=inv,
        kline_verdict=verdict, market=market, is_bearish=bear, level=level, level_line=line,
        downside_target=down, downside_pct=round(down_pct, 1), price=price, low=low, high=high,
        lots=lots, broke_defense=bool(defense and low < defense), subwave_dates=_subwave_dates(res),
    )


def _classify(res, quote, market, price, low, high, chg, inv, defense, resist, bear, lots) -> Tuple[str, str, str]:
    ref = _f(getattr(quote, "ref_price", None))
    up_lim, dn_lim = _limit_pair(ref, market)
    t1_low = _f(getattr(quote, "t1_low", None))
    opened = bool(dn_lim) and low <= dn_lim * 1.004 and price >= dn_lim * 1.015
    locked_dn = bool(dn_lim) and price <= dn_lim + 1e-6 and low >= dn_lim - 1e-6
    locked_up = bool(up_lim) and price >= up_lim * 0.998
    today_red = chg > 0 or opened
    neck = _f(getattr(getattr(res, "chart_pattern", None), "neck", None))
    t1_close = _f(getattr(quote, "t1_close", None))
    already_under = bool(inv and t1_close and t1_close < inv)
    if inv and price < inv and not already_under:
        return "L1", f"警戒：盤中已跌破結構失效線 {_fmt(inv)}", "破結構失效線"
    if locked_dn and not today_red:
        return "L1", f"警戒：當日跌停鎖死 {_fmt(dn_lim)}", "跌停鎖死"
    under_neck = neck or (inv if already_under else 0.0)
    sat_under = bool(under_neck and price < under_neck and t1_close and t1_close < under_neck)
    if sat_under and 0 <= chg < 3 and lots < 20:
        return "L6", f"續處頸線下方偏空觀察（頸線 {_fmt(neck or under_neck)}）", "頸線下偏空"
    prior_break = bear and t1_low > 0 and low < t1_low and price < t1_low
    if (defense and price < defense and low < defense) or prior_break:
        if prior_break and not (defense and price < defense):
            tail = "｜空頭第 5 浪展開警戒" if str(getattr(res, "mode", "")) == "IMPULSE_BEAR" else ""
            return "L2", f"警戒：盤中跌破前低 {_fmt(t1_low)}{tail}", "破前低"
        return "L2", f"警戒：盤中已跌破原防守 {_fmt(defense)}", "破位防守警戒"
    if opened and lots >= 0:
        return "L3", f"打開跌停爆量換手｜低點曾觸 {_fmt(dn_lim)}，現價 {_fmt(price)}", "打開跌停爆量換手"
    disp = getattr(res, "disposition", None)
    is_disp = disp is not None and getattr(disp, "is_disposition", False)
    if locked_up or (is_disp and chg >= 9):
        word = "處置漲停鎖死表態" if is_disp or "處置" in str(getattr(res, "title_badge", "")) else "漲停鎖死表態"
        return "L3", word, word
    false_break = (not bear) and resist and low < resist <= high and price < resist * 0.998
    if false_break:
        return "L4", f"盤中假突破 {_fmt(resist)} 後殺回 {_fmt(price)}", "假突破殺回"
    if (not bear) and resist and price > resist:
        return "L4", f"盤中突破 {_fmt(resist)}｜待收盤站穩確認", "突破關卡"
    if defense and low < defense and price >= defense:
        return "L5", f"曾破原防守 {_fmt(defense)} 已站回｜防尾盤再破", "曾破站回"
    return "L6", "正常區間", "正常區間"


def _strip_level(text: str, audit: AnalysisSnapshot) -> str:
    if audit.level == "L1":
        for w in _L1_BAN:
            text = text.replace(w, "")
    if audit.level in ("L1", "L2", "L3"):
        text = text.replace("洗盤觀察期", "")
        text = text.replace("守穩上看", "")
        text = text.replace("正常區間", "")
        text = text.replace("防盤中假跌破", "")
    if audit.change_pct > 0:
        text = text.replace("價跌且量縮洗盤", "")
        text = text.replace("價跌且量縮", "")
        text = text.replace("跌停鎖死｜防隔日跳空續殺", "")
        text = text.replace("防隔日跳空續殺", "")
        if audit.level != "L1":
            text = text.replace("跌停鎖死", "")
    if audit.change_pct < 0:
        text = text.replace("多頭控盤健康", "")
    if "箱型" in text:
        text = re.sub(r"4-[abc][^\n。]*", "", text)
    if audit.is_bearish:
        text = text.replace("假突破", "跌破")
        text = text.replace("留長上影", "反轉殺回")
    if "長黑" in audit.kline_verdict:
        text = text.replace("留長上影派發警戒", "反轉長黑殺回")
        text = text.replace("留長上影", "反轉長黑")
    if audit.level in ("L1", "L2") or (audit.is_bearish and audit.price < audit.invalidation):
        text = text.replace("待收盤站穩確認", "待收盤確認跌破")
    if audit.market == "興櫃":
        for w in ("跌停", "漲停", "13:30"):
            text = text.replace(w, "")
        text = text.replace("15:00", "15:00")
        if audit.lots < 20:
            text = text.replace("帶量站回", "站回")
            text = text.replace("帶量", "量能")
    if audit.level == "L5":
        text = text.replace("防盤中假突破／打開", "防尾盤再破")
        text = text.replace("防盤中假跌破", "防尾盤再破")
    if audit.change_pct >= 5:
        text = text.replace("洗盤觀察期", "")
        text = text.replace("區間中段，風險報酬差", "")
        text = text.replace("區間中段", "")
    return text


def _rewrite_numbers(text: str, audit: AnalysisSnapshot) -> str:
    if audit.b_retracement_pct > 0:
        text = _RETRACE_RE.sub(f"回撤 {audit.b_retracement_pct:.1f}%", text)
    else:
        text = _RETRACE_RE.sub(lambda m: "" if float(m.group(1)) > 120 else m.group(0), text)
    if audit.primary_defense:
        d = _fmt(audit.primary_defense)
        text = _DEF_RE.sub(lambda m: f"{m.group(1)} {d}", text)
    if audit.primary_resistance:
        text = text.replace("上方關卡", _fmt(audit.primary_resistance))
    else:
        text = text.replace("上方關卡", "前高")
    text = text.replace("求看", "才看").replace("求解除", "才解除")
    text = text.replace("失效未定", "失效線待收盤確認" if not audit.invalidation else f"失效線 {_fmt(audit.invalidation)}")
    text = text.replace("先看收盤", "待收盤確認")
    text = text.replace("失效線=箱底", f"失效線 {_fmt(audit.primary_defense or audit.invalidation)}")
    text = text.replace("·量價不", "・流動性凍結・量價不判")
    text = text.replace("已失效線", "已跌破失效線")
    if audit.downside_target and audit.downside_pct < 0:
        note = f"下看風險目標 {_fmt(audit.downside_target)}（{audit.downside_pct:.1f}%）"
        text = re.sub(r"回測防守[^\n]{0,24}\+\d+(?:\.\d+)?%", note, text)
        if "下看風險目標" not in text and audit.is_bearish:
            text = text.rstrip() + f"\n{note}"
    if audit.level == "L6" and "頸線下" in audit.level_line:
        text = text.replace("區間內波動，非停損訊號", "")
    return text


def apply_live_snapshot(res: Any, quote: Any) -> AnalysisSnapshot:
    """把快照寫回臉、劇本、箭頭與階段句。呼叫端接著組說明。"""
    audit = build_snapshot(res, quote)
    face = getattr(res, "face", None)
    if face is None:
        res.face = {}
        face = res.face
    face["audit"] = audit.as_meta()
    face["kline_verdict"] = audit.kline_verdict
    if audit.level != "L6" or "頸線下" in audit.level_line:
        face["limit"] = audit.level_line
        face["badge_override"] = (audit.kline_verdict, audit.level_line[:18], "#7F1D1D", "#FECACA")
    if audit.level in ("L1", "L2"):
        face["live_break"] = True
        _force_down_arrow(res, audit)
        px = audit.invalidation if audit.level == "L1" else audit.primary_defense
        face["scripts"] = [
            ("甲〔風險警戒〕", audit.kline_verdict, audit.level_line, "待收盤確認跌破"),
            ("乙〔下檔〕", "下看風險目標", f"{_fmt(audit.downside_target)}（{audit.downside_pct:.1f}%）" if audit.downside_target else "下檔另計", "不放進回測防守"),
            ("丙〔條件〕", "站回才解除", f"收盤站回 {_fmt(px)} 才解除警戒", "未站回不轉多"),
        ]
    elif audit.level == "L3":
        face["scripts"] = [
            ("甲〔表態〕", audit.kline_verdict, audit.level_line, "不印正常區間"),
            ("乙〔量能〕", "量價", f"累計量 {audit.lots:,.0f} 張", "鎖死不追價"),
            ("丙〔條件〕", "收盤確認", "待收盤確認", "打開則改看換手"),
        ]
    elif audit.level == "L5":
        face["badge_override"] = ("曾破防守站回", "防尾盤再破", "#854D0E", "#FDE047")
        face["limit"] = audit.level_line
    if audit.change_pct > 0:
        lines = [ln for ln in (res.stage_lines or []) if "跌停鎖死" not in str(ln)]
        res.stage_lines = lines
        if "跌停" in str((face.get("badge_override") or ("",))[0]) and audit.level not in ("L1",):
            face["badge_override"] = None
    # 長黑殺回
    op = _f(getattr(quote, "open", None))
    rng = audit.high - audit.low
    if rng > 0 and op:
        body = abs(audit.price - op) / rng
        upper = (audit.high - max(op, audit.price)) / rng
        if body >= 0.60 and upper <= 0.25 and audit.price < op:
            verdict = f"盤中衝過 {_fmt(audit.high)} 後反轉長黑殺回"
            audit.kline_verdict = verdict
            face["kline_verdict"] = verdict
            face["limit"] = verdict
            face["badge_override"] = ("反轉長黑殺回", verdict[:18], "#7F1D1D", "#FECACA")
    res.stage_lines = [_strip_level(str(ln), audit) for ln in (res.stage_lines or [])]
    if audit.b_retracement_pct <= 78.6:
        res.stage_lines = [ln for ln in res.stage_lines if "深回" not in ln]
        plan = getattr(res, "plan", None)
        if plan is not None and "深回" in str(getattr(plan, "period", "") or ""):
            plan.period = "結構觀察"
    if audit.primary_defense and getattr(res, "plan", None) is not None:
        if not audit.downside_target or abs(audit.primary_defense - audit.downside_target) > max(audit.price, 1) * 0.01:
            res.plan.trail_stop = audit.primary_defense
    dual = getattr(res, "dual_scenario", None)
    if dual is not None and audit.primary_defense:
        piv = _f(getattr(dual, "pivot_price", None))
        inv = audit.invalidation
        if piv and piv < audit.primary_defense * 0.98 and (not inv or abs(piv - inv) > max(inv, 1) * 0.01):
            dual.pivot_price = audit.primary_defense
            if getattr(dual, "alternate", None) is not None:
                dual.alternate.start_price = audit.primary_defense
    # 劇本丙目標與突破價至少差 1%
    _space_script_c(res, audit)
    cards = list(face.get("scripts") or [])
    if cards:
        face["scripts"] = [tuple(_strip_level(str(x), audit) for x in card) for card in cards]
    if face.get("limit"):
        face["limit"] = _strip_level(str(face["limit"]), audit)
    pivs = list(getattr(res, "active_sub_pivots", None) or [])
    if len(pivs) >= 2:
        pivs.sort(key=lambda p: "".join(ch for ch in str(getattr(p, "date_str", "") or "") if ch.isdigit()))
        res.active_sub_pivots = pivs
        audit.subwave_dates = _subwave_dates(res)
    face["audit"] = audit.as_meta()
    return audit


def _force_down_arrow(res: Any, audit: AnalysisSnapshot) -> None:
    dual = getattr(res, "dual_scenario", None)
    tgt = audit.downside_target or (audit.invalidation if audit.invalidation < audit.price else 0.0)
    if dual is None or not tgt:
        if getattr(res, "targets", None) is not None and tgt:
            res.targets = {"下看風險目標": tgt}
        return
    dual.primary.rising = False
    dual.primary.target_prices = [tgt]
    dual.primary.label = "主劇本 (破位)"
    dual.primary.condition_text = audit.level_line


def _space_script_c(res: Any, audit: AnalysisSnapshot) -> None:
    scripts = list((getattr(res, "face", None) or {}).get("scripts") or [])
    if len(scripts) < 3 or not audit.primary_resistance:
        return
    card = list(scripts[2])
    blob = " ".join(str(x) for x in card)
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", blob)]
    above = [n for n in nums if n >= audit.price * 0.99]
    if len(above) >= 2:
        lo, hi = sorted(above)[:2]
        if lo > 0 and (hi - lo) / lo < 0.01:
            lift = round(lo * 1.012, 2)
            card = [str(x).replace(f"{hi:.2f}", f"{lift:.2f}").replace(str(hi), str(lift)) for x in card]
            scripts[2] = tuple(card)
            res.face["scripts"] = scripts


def reconcile_report(text: str, audit: AnalysisSnapshot) -> str:
    text = _rewrite_numbers(text or "", audit)
    text = _strip_level(text, audit)
    if audit.level in ("L1", "L2", "L3") and audit.level_line and audit.level_line not in text:
        text = audit.level_line + "\n" + text
    # 漲跌幅只留快照那一個：抓「（+1.23%）」型且與快照差超過 0.05 的改掉
    def _chg(m: re.Match) -> str:
        try:
            v = float(m.group(1))
        except ValueError:
            return m.group(0)
        if abs(v) <= 15 and abs(v - audit.change_pct) > 0.05:
            return f"（{audit.change_pct:+.2f}%"
        return m.group(0)
    text = re.sub(r"（([+-]?\d+(?:\.\d+)?)%", _chg, text)
    return text


def validate_chart_and_report(snapshot: AnalysisSnapshot, report_text: str, chart_meta: Optional[Dict[str, Any]] = None) -> None:
    """12 條出圖前斷言。任一失敗拋 ChartAuditError，呼叫端不可出圖。"""
    meta = dict(chart_meta or {})
    blob = f"{report_text or ''}\n{snapshot.level_line}\n{snapshot.kline_verdict}"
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
        if snapshot.b_retracement_pct and any(abs(v - snapshot.b_retracement_pct) > 0.15 for v in vals):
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
        if snapshot.lots < 20 and "帶量" in blob:
            bad.append("興櫃低量寫帶量")
    if snapshot.is_bearish and "假突破" in blob:
        bad.append("空頭寫假突破")
    if snapshot.is_bearish and snapshot.downside_pct > 0:
        bad.append("下檔目標寫成正百分比")
    if snapshot.level == "L1":
        for w in _L1_BAN:
            if w in blob:
                bad.append(f"L1 仍含 {w}")
    if snapshot.change_pct > 0 and "跌停鎖死" in blob and snapshot.level != "L1":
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
    if snapshot.broke_defense and not (snapshot.low < snapshot.primary_defense):
        bad.append("曾破防守不是嚴格小於")
    y_min = float(meta.get("y_min", snapshot.y_min))
    if y_min < 0:
        bad.append("y 軸為負")
    if "反彈結構失效線" in blob and "反彈結構失效線 " in blob:
        pass
    if bad:
        raise ChartAuditError(bad)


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
