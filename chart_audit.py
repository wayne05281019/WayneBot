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
    badge_title: str = ""
    badge_sub: str = ""
    false_level: float = 0.0
    watch_lines: List[str] = field(default_factory=list)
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
            "broken_defense": self.broken_defense,
            "next_defense": self.next_defense,
            "badge": self.badge_title,
            "badge_sub": self.badge_sub,
            "false_level": self.false_level,
            "watch_text": "\n".join(self.watch_lines),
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
    if mode in ("BOTTOM_ABC_BOUNCE", "MAJOR_WAVE2_PULLBACK", "IMPULSE_BULL"):
        return side == "bear"
    return mode == "IMPULSE_BEAR" or side == "bear" or ("空頭" in title and "反彈" not in title)


def _subwave_dates(res: Any) -> List[str]:
    out: List[str] = []
    for piv in getattr(res, "active_sub_pivots", None) or []:
        ds = str(getattr(piv, "date_str", "") or getattr(piv, "t", "") or "")
        digits = "".join(ch for ch in ds if ch.isdigit())
        if len(digits) >= 8:
            out.append(digits[:8])
    return out


def _fib_nums(res: Any) -> List[Tuple[str, float]]:
    out: List[Tuple[str, float]] = []
    for key, val in (getattr(res, "fib_levels", None) or {}).items():
        v = _f(val)
        if v > 0:
            out.append((str(key), v))
    return out


def _split_defense(res: Any, price: float, low: float, invalidation: float, downside: float) -> Tuple[float, float, float]:
    """回傳 (剛破的原防守, 現價下最近支撐, 參照防守)。

    剛破的原防守在現價之上。下檔支撐在現價之下，且不是空頭等幅目標。
    """
    plan = getattr(res, "plan", None)
    trail = _f(getattr(plan, "trail_stop", None)) if plan is not None else 0.0
    if downside and trail and abs(trail - downside) <= max(downside, 1.0) * 0.012:
        trail = 0.0
    above: List[float] = []
    below: List[float] = []
    for key, v in _fib_nums(res):
        if any(s in key for s in ("防守", "箱底", "0.382", "0.500", "前低", "頸線")):
            if v > price * 1.002:
                above.append(v)
            elif v < price * 0.998:
                below.append(v)
    if trail > price * 1.002:
        above.append(trail)
    elif trail and trail < price * 0.998:
        below.append(trail)
    pierced = [v for v in above if low < v]
    broken = min(pierced) if pierced else 0.0
    if downside:
        below = [v for v in below if abs(v - downside) > max(downside, 1.0) * 0.012]
    if invalidation and invalidation < price * 0.998:
        if not downside or abs(invalidation - downside) > max(downside, 1.0) * 0.012:
            below.append(invalidation)
    nxt = max(below) if below else 0.0
    ref = trail if trail and trail <= price * 1.002 else (nxt or (trail if trail < price else 0.0))
    if not ref and trail and abs(trail - price) / max(price, 1) < 0.002:
        ref = trail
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
    """被越過後又殺回的結構壓力。不拿今日最高價充數。"""
    cands: List[float] = []
    for key, val in list((getattr(res, "fib_levels", None) or {}).items()) + list((getattr(res, "targets", None) or {}).items()):
        v = _f(val)
        if low < v <= high and price < v * 0.998 and v < high * 0.997:
            cands.append(v)
    for lab, piv in _pivots(res):
        v = _f(getattr(piv, "price", None))
        if v and low < v <= high and price < v * 0.998 and v < high * 0.997:
            if str(lab) in ("A", "(3)", "(5)", "(1)") or "前高" in str(lab) or "壓" in str(lab):
                cands.append(v)
    pat = getattr(res, "chart_pattern", None)
    neck = _f(getattr(pat, "neck", None)) if pat is not None else 0.0
    if neck and low < neck <= high and price < neck * 0.998 and neck < high * 0.997:
        cands.append(neck)
    return max(cands) if cands else 0.0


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
    broken, nxt, ref = _split_defense(res, price, low, inv, down if bear else 0.0)
    resist = _resistance(res, price)
    lots = _f(getattr(quote, "cum_lots", None) or getattr(quote, "lots", None))
    retr = b_retracement_pct(res, min(price, low) if low else price)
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
        badge_title=title, badge_sub=_short(sub), false_level=false_lv,
        subwave_dates=_subwave_dates(res),
    )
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
    already_under = bool(inv and t1_close and t1_close < inv)
    if inv and price < inv and not already_under:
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
    prior_break = bear and t1_low > 0 and low < t1_low and price < t1_low
    neck_already = bool(under_neck and t1_close and t1_close < under_neck)
    if sat_under and (not broken or (neck_already and under_neck and abs(broken - under_neck) <= max(under_neck, 1) * 0.02)):
        return (
            "L6", f"續處頸線下方偏空觀察（頸線 {_fmt(neck or under_neck)}）", "頸線下偏空",
            "頸線下偏空", "量能不足",
        )
    if broken and price < broken and low < broken:
        gap = (broken - price) / broken * 100.0
        return (
            "L2", f"警戒：盤中已跌破原防守 {_fmt(broken)}（低於防守 -{gap:.1f}%）", "破位防守警戒",
            "破原防守警戒", f"破 {_fmt(broken)}",
        )
    if prior_break:
        tail = "｜空頭第 5 浪展開警戒" if str(getattr(res, "mode", "")) == "IMPULSE_BEAR" else ""
        return (
            "L2", f"警戒：盤中跌破前低 {_fmt(t1_low)}{tail}", "破前低",
            "破前低警戒", f"破 {_fmt(t1_low)}",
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
    elif audit.level in ("L2", "L5") or (audit.is_bearish and audit.level == "L1"):
        tail = "防尾盤再破"
    elif audit.level == "L4" and "突破" in audit.kline_verdict and "假" not in audit.kline_verdict:
        tail = "防盤中假突破"
    else:
        tail = "以收盤確認"
    stamp = f"收盤確認以 {close_at} 為準。{tail}"
    lines: List[str] = [ln for ln in (head, stamp, audit.level_line) if ln]
    if audit.level == "L2" and audit.broken_defense:
        lines.append(f"往上盯緊站回 {_fmt(audit.broken_defense)}")
        lines.append(f"收盤站回 {_fmt(audit.broken_defense)} 才解除警戒")
    reclaim = audit.broken_defense if audit.level == "L2" else 0.0
    if audit.level == "L1" and audit.invalidation:
        lines.append(f"往上盯緊站回失效線 {_fmt(audit.invalidation)}")
        reclaim = audit.invalidation
    nxt = audit.next_defense if audit.next_defense and audit.next_defense < audit.price else audit.primary_defense
    if nxt and nxt < audit.price and (not audit.downside_target or abs(nxt - audit.downside_target) > max(nxt, 1) * 0.01):
        if not reclaim or abs(nxt - reclaim) > max(nxt, 1) * 0.004:
            lines.append(f"距下方最近有效防守 {_fmt(nxt)} {_gap_pct(audit.price, nxt):+.1f}%")
    if audit.invalidation and audit.invalidation < audit.price and audit.level == "L2":
        lines.append(f"下檔看失效線 {_fmt(audit.invalidation)}（距失效 {_gap_pct(audit.price, audit.invalidation):+.1f}%）")
    if audit.is_bearish and audit.downside_target and audit.downside_pct < 0:
        lines.append(f"下看風險目標 {_fmt(audit.downside_target)}（{audit.downside_pct:.1f}%）")
    if audit.t1_retracement_pct or audit.b_retracement_pct:
        t1 = audit.t1_retracement_pct
        live = audit.b_retracement_pct
        if t1 and live and live > t1 + 0.4:
            lines.append(f"B 波回撤 {t1:.1f}%（盤中即時擴大至 {live:.1f}%）")
        elif (live or t1) > 78.6:
            v = live or t1
            lines.append(f"B 波回撤 {v:.1f}% > 78.6%")
        elif live or t1:
            lines.append(f"B 波回撤 {(live or t1):.1f}%")
    if audit.level == "L3" and "漲停" in audit.kline_verdict:
        lines.append("處置漲停鎖死中，不追價待收盤確認" if "處置" in audit.kline_verdict else "漲停鎖死中，不追價待收盤確認")
    if audit.level == "L2" and audit.is_bearish:
        lines.append("破前低後觀察失效線止穩，不接刀")
    # 去重，同句最多一次
    out: List[str] = []
    for ln in lines:
        if ln and ln not in out:
            out.append(ln)
    return out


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
        if audit.level in ("L1", "L2") and "多頭控盤健康" in body:
            continue
        if audit.is_bearish and "假突破" in body:
            continue
        if audit.level == "L1" and any(w in body for w in _L1_BAN):
            continue
        if audit.level in ("L1", "L2") and "待收盤站穩確認" in body:
            continue
        if audit.level in ("L1", "L2", "L3") and any(w in body for w in ("洗盤觀察期", "守穩上看", "正常區間")):
            continue
        if audit.change_pct >= 5 and any(w in body for w in ("洗盤觀察期", "區間中段")):
            continue
        if (audit.is_bearish or audit.level in ("L1", "L2")) and "區間內波動，非停損訊號" in body:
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
        allowed = {v for v in (audit.b_retracement_pct, audit.t1_retracement_pct) if v}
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


def apply_live_snapshot(res: Any, quote: Any) -> AnalysisSnapshot:
    """把快照寫回臉、劇本與箭頭。成品句子不再事後取代。"""
    audit = build_snapshot(res, quote)
    face = getattr(res, "face", None)
    if face is None:
        res.face = {}
        face = res.face
    op = _f(getattr(quote, "open", None))
    rng = audit.high - audit.low
    if audit.level in ("L4", "L6") and rng > 0 and op:
        body = abs(audit.price - op) / rng
        upper = (audit.high - max(op, audit.price)) / rng
        if body >= 0.60 and upper <= 0.25 and audit.price < op:
            lvl = audit.false_level
            verdict = f"盤中衝過 {_fmt(lvl)} 後反轉長黑殺回" if lvl else "反轉長黑殺回"
            audit.kline_verdict = verdict
            audit.level = "L4"
            audit.level_line = verdict
            audit.badge_title = "反轉長黑殺回"
            audit.badge_sub = f"壓 {_fmt(lvl)}" if lvl else "待收盤確認"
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
        b_txt = f"失效線 {_fmt(audit.invalidation)} 止穩，不接刀" if audit.invalidation else "下檔觀察止穩，不接刀"
        if nxt and (not audit.invalidation or abs(nxt - audit.invalidation) > max(nxt, 1) * 0.01):
            b_txt = f"{_fmt(nxt)}～{_fmt(audit.invalidation)} 觀察止穩，不接刀" if audit.invalidation else f"守 {_fmt(nxt)} 止穩，不接刀"
        face["scripts"] = [
            ("甲〔風險警戒〕", audit.kline_verdict, audit.level_line, f"往上盯緊站回 {_fmt(reclaim)}" if reclaim else "待收盤確認跌破"),
            ("乙〔下檔〕", "下檔觀察", b_txt, "不接刀"),
            ("丙〔條件〕", "站回才解除", f"收盤站回 {_fmt(reclaim)} 才解除警戒" if reclaim and reclaim > audit.price else "待收盤確認跌破", "未站回維持警戒"),
        ]
    elif audit.level == "L3":
        rule = "防盤中打開" if "漲停" in audit.kline_verdict else "待收盤確認"
        face["scripts"] = [
            ("甲〔表態〕", audit.badge_title or audit.kline_verdict, audit.level_line, "不追價待收盤確認" if "漲停" in audit.kline_verdict else rule),
            ("乙〔量能〕", "量價", f"累計量 {audit.lots:,.0f} 張", rule),
            ("丙〔條件〕", "收盤確認", "待收盤確認", rule),
        ]
    elif audit.level == "L5":
        face["badge_override"] = ("曾破防守站回", "防尾盤再破", "#854D0E", "#FDE047")
        face["limit"] = audit.level_line
    elif audit.level == "L4" and audit.badge_title:
        face["badge_override"] = (audit.badge_title, audit.badge_sub, "#7F1D1D", "#FECACA")
        face["limit"] = audit.level_line
    if audit.change_pct > 0:
        res.stage_lines = [ln for ln in (res.stage_lines or []) if "跌停鎖死" not in str(ln)]
    if audit.b_retracement_pct <= 78.6 and audit.t1_retracement_pct <= 78.6:
        res.stage_lines = [ln for ln in (res.stage_lines or []) if "深回" not in str(ln) and "> 78.6%" not in str(ln)]
        plan = getattr(res, "plan", None)
        if plan is not None and "深回" in str(getattr(plan, "period", "") or ""):
            plan.period = "結構觀察"
    elif audit.b_retracement_pct > 78.6 or audit.t1_retracement_pct > 78.6:
        res.stage_lines = [ln for ln in (res.stage_lines or []) if "> 78.6%" not in str(ln)]
        v = audit.b_retracement_pct if audit.b_retracement_pct > 78.6 else audit.t1_retracement_pct
        res.stage_lines.append(f"B 波回撤 {v:.1f}% > 78.6%")
    if audit.change_pct >= 5:
        plan = getattr(res, "plan", None)
        if plan is not None and "洗盤" in str(getattr(plan, "period", "") or ""):
            plan.period = "結構觀察"
        res.stage_lines = [ln for ln in (res.stage_lines or []) if "洗盤觀察期" not in str(ln) and "區間中段" not in str(ln)]
    res.stage_lines = [ln for ln in (res.stage_lines or []) if not re.fullmatch(r"第4浪狀態：\s*[|｜]?\s*", str(ln).strip())]
    pivs = list(getattr(res, "active_sub_pivots", None) or [])
    if len(pivs) >= 2:
        pivs.sort(key=lambda p: "".join(ch for ch in str(getattr(p, "date_str", "") or "") if ch.isdigit()))
        res.active_sub_pivots = pivs
        audit.subwave_dates = _subwave_dates(res)
    face["audit"] = audit.as_meta()
    face["watch_lines"] = list(audit.watch_lines)
    return audit


def _force_down_arrow(res: Any, audit: AnalysisSnapshot) -> None:
    dual = getattr(res, "dual_scenario", None)
    tgt = audit.next_defense if audit.next_defense and audit.next_defense < audit.price else 0.0
    if not tgt and audit.invalidation and audit.invalidation < audit.price:
        tgt = audit.invalidation
    if dual is None:
        if getattr(res, "targets", None) is not None and tgt:
            res.targets = {"下看風險目標": tgt}
        return
    dual.primary.rising = False
    dual.primary.target_prices = [tgt] if tgt else []
    dual.primary.label = "主劇本 (破位)"
    dual.primary.condition_text = audit.level_line
    alt = getattr(dual, "alternate", None)
    if alt is not None:
        alt.target_prices = []


def reconcile_report(text: str, audit: AnalysisSnapshot) -> str:
    """盯盤段整段改寫成快照句子，只出現一次。其餘只丟整行，不做字元取代。"""
    mark = "【盤中即時盯盤與後續關卡注意】"
    src = text or ""
    head = src.split(mark, 1)[0] if mark in src else src
    head = _drop_lines(head, audit)
    watch = "\n".join(f"· {ln}" for ln in audit.watch_lines)
    return head.rstrip() + "\n" + mark + "\n" + watch + "\n"


_BROKEN_RE = re.compile(r"已跌破原防守\s*([0-9]+(?:\.[0-9]+)?)")
_RECLAIM_RE = re.compile(r"站回\s*([0-9]+(?:\.[0-9]+)?)\s*才解除")
_NEAR_RE = re.compile(r"距下方最近有效防守\s*([0-9]+(?:\.[0-9]+)?)\s*([+-][0-9]+(?:\.[0-9]+)?)%")
_INEQ_RE = re.compile(r"(\d+(?:\.\d+)?)%\s*>\s*78\.6%")
_LEAK = ("紀律：不印", "下檔另計", "不放進回測防守", "→ \n", "（）", "為準，\n", "收盤未解除前", "裸K｜", "求看", "失效線=箱底", "第4浪狀態：\n")
_BADGE_TAIL = re.compile(r"(殺回\s*\d+\|?|長黑殺|殺回\s*\d$|\d\|$)")


def validate_chart_and_report(snapshot: AnalysisSnapshot, report_text: str, chart_meta: Optional[Dict[str, Any]] = None) -> None:
    """16 條出圖前斷言。任一失敗拋 ChartAuditError，呼叫端不可出圖。"""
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
        allowed = {snapshot.b_retracement_pct, snapshot.t1_retracement_pct}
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
        if snapshot.lots < 20 and "帶量" in blob:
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
        if not (p < snapshot.price):
            bad.append("下方防守未低於現價")
        expect = _gap_pct(snapshot.price, p)
        if abs(shown - expect) > 0.15:
            bad.append(f"下方防守百分比不符 {shown} vs {expect:.1f}")
        if snapshot.downside_target and abs(p - snapshot.downside_target) <= max(p, 1) * 0.004:
            bad.append("空頭目標寫進下方防守")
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
