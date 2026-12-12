# -*- coding: utf-8 -*-
"""ew-v7：結構波型自動分類＋「位階 × 量價」持股週期與上下雙向防守。

只描述結構、防守線與觀察條件；進場仍只認高低卡買點（AGENTS §4），這裡不產生買訊。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

ENTRY_NOTE = "進場仍看高低卡買點"

PERIOD_TREND = "趨勢續抱期"
PERIOD_WASH = "洗盤／換手觀察期"
PERIOD_RANGE = "區間／短打紀律期"

_PERIOD_NOTE = {
    PERIOD_TREND: "主升推進中，移動防守續抱、不預設高點；高檔爆量長黑或破失效線才降級",
    PERIOD_WASH: "看收盤不看盤中洗盤；守穩下檔支撐不殺低，等帶量實體紅K站上確認線",
    PERIOD_RANGE: "區間紀律：近壓力看量價表態調節，收盤跌破支撐即撤守",
}

_BEAR_MODES = {"BOTTOM_ABC_BOUNCE", "CORRECTIVE_ABC", "IMPULSE_BEAR", "FALLBACK_FIB_BOX", "FALLBACK_VPA"}
_MERGE_PCT = 0.015


@dataclass
class PatternTag:
    code: str
    label: str
    note: str = ""
    upper_line: Optional[Tuple[Tuple[int, float], Tuple[int, float]]] = None
    lower_line: Optional[Tuple[Tuple[int, float], Tuple[int, float]]] = None
    trail_stop: Optional[float] = None


@dataclass
class HoldingPlan:
    period: str
    period_note: str
    trail_stop: Optional[float]
    trail_name: str
    up_lines: List[str] = field(default_factory=list)
    down_lines: List[str] = field(default_factory=list)
    alert: str = ""
    extra: List[str] = field(default_factory=list)


def _px(v: float) -> str:
    from elliott_wave_engine import fmt_px

    return fmt_px(v)


def _bar_ctx(df: pd.DataFrame) -> Dict[str, float]:
    o, h, lo, c = (df[k].astype(float).values for k in ("open", "high", "low", "close"))
    v = df["volume"].astype(float).values if "volume" in df.columns else np.zeros(len(df))
    n = len(df)
    rng = max(h[-1] - lo[-1], 1e-6)
    vol5 = float(v[-6:-1].mean()) if n >= 6 else float(v[:-1].mean() if n > 1 else 0.0)
    ma5 = float(np.mean(c[-5:])) if n >= 5 else float(c[-1])
    ma20 = float(np.mean(c[-20:])) if n >= 20 else float(np.mean(c))
    ma20_prev = float(np.mean(c[-25:-5])) if n >= 25 else ma20
    return {
        "o": float(o[-1]), "h": float(h[-1]), "l": float(lo[-1]), "c": float(c[-1]),
        "pc": float(c[-2]) if n >= 2 else float(o[-1]),
        "po": float(o[-2]) if n >= 2 else float(o[-1]),
        "pl": float(lo[-2]) if n >= 2 else float(lo[-1]),
        "v": float(v[-1]), "vol5": vol5, "vr": float(v[-1] / vol5) if vol5 > 0 else 0.0,
        "body": float(c[-1] - o[-1]), "body_ratio": abs(c[-1] - o[-1]) / rng,
        "upper": (h[-1] - max(o[-1], c[-1])) / rng,
        "ma5": ma5, "ma20": ma20, "ma20_down": float(ma20 < ma20_prev * 0.995),
    }


def _upper_ratio(df: pd.DataFrame, i: int) -> float:
    o, h, lo, c = (float(df[k].iloc[i]) for k in ("open", "high", "low", "close"))
    return (h - max(o, c)) / max(h - lo, 1e-6)


def merge_close_targets(targets: Dict[str, float], pct: float = _MERGE_PCT) -> Dict[str, float]:
    """價差 ≤ pct 的相鄰目標合併成一道重疊關卡（留較近的價），避免 114 / 115 跳序。"""
    items = sorted(((float(v), str(k)) for k, v in (targets or {}).items() if v), key=lambda t: t[0])
    out: List[Tuple[float, str]] = []
    for v, k in items:
        if out and abs(v - out[-1][0]) <= max(out[-1][0], 1e-6) * pct:
            pv, pk = out[-1]
            out[-1] = (pv, pk if pk.endswith("（重疊）") else f"{pk}（重疊）")
            continue
        out.append((v, k))
    return {k: v for v, k in out}


def _base_pattern(res: Any) -> PatternTag:
    mode = str(getattr(res, "mode", ""))
    w4 = getattr(res, "wave4_state", None)
    anchor = str(getattr(res, "anchor_note", "") or "") + "".join(getattr(res, "stage_lines", []) or [])
    if mode == "IMPULSE_BULL":
        if w4 is not None and w4.label == "失敗C確認":
            return PatternTag("IMPULSE_W5", "多頭推動・第5浪推進")
        lab = f"（{w4.label}）" if w4 is not None and w4.state != "PENDING" else ""
        return PatternTag("IMPULSE_W4", f"多頭推動・第4浪修正{lab}")
    if mode == "MAJOR_WAVE2_PULLBACK":
        return PatternTag("MAJOR_W2", "大浪第2浪回測")
    if mode == "IMPULSE_BEAR":
        w5 = "第5浪" in str(getattr(res, "title_badge", ""))
        return PatternTag("IMPULSE_BEAR", "空頭推動・第5浪測底" if w5 else "空頭推動・第4浪反彈壓")
    if mode == "BOTTOM_ABC_BOUNCE":
        return PatternTag("BOTTOM_ABC", "底部ABC反彈")
    if mode == "CORRECTIVE_ABC":
        return PatternTag("CORRECTIVE_ABC", "三波段反彈（A-B-C 觀察）")
    if mode == "DIAGONAL":
        if str(getattr(res, "confidence_note", "")) == "ENDING":
            return PatternTag("DIAGONAL_END", "終結楔形・趨勢竭盡")
        return PatternTag("DIAGONAL_LEAD", "引導楔形・第1浪完成")
    if mode == "CHART_PATTERN":
        cp = getattr(res, "chart_pattern", None)
        name = getattr(cp, "name", "經典型態")
        if cp is None or not cp.confirmed:
            return PatternTag("PATTERN_WATCH", f"{name}醞釀")
        if cp.side == "bear":
            if cp.code.startswith(("HS_TOP", "DOUBLE_TOP", "TRIPLE_TOP")):
                return PatternTag("PATTERN_BEAR", f"{name}跌破頸線")
            return PatternTag("PATTERN_BREAKDOWN", f"{name}跌破")
        return PatternTag("PATTERN_BULL", f"{name}站穩頸線")
    if mode == "FALLBACK_FIB_BOX" and "空頭修正反彈" in anchor:
        return PatternTag("BEAR_REBOUND_BOX", "空頭修正反彈・黃金比例箱型")
    if mode == "FALLBACK_FIB_BOX":
        return PatternTag("FIB_BOX", "黃金比例箱型")
    return PatternTag("VPA_BOX", "量價箱型")


def _new_wave_high(df: pd.DataFrame, look: int = 60) -> bool:
    h = df["high"].astype(float).values
    if len(h) < 10:
        return False
    return float(h[-1]) >= float(np.max(h[-look - 1:-1])) * 0.995


def detect_ending_divergence(
    df: pd.DataFrame, res: Any, base: PatternTag, disp: Any = None
) -> Optional[PatternTag]:
    """第 5 浪推進或創波段新高，但量縮（<5日均量 0.7 倍）或近 3 根 ≥2 根長上影（≥35%）。

    處置分盤期間量縮是撮合制度造成，量縮條件不算，只看長上影。
    """
    if len(df) < 10:
        return None
    if base.code != "IMPULSE_W5" and not _new_wave_high(df):
        return None
    ctx = _bar_ctx(df)
    long_up = sum(1 for i in (-1, -2, -3) if _upper_ratio(df, i) >= 0.35)
    vol_thin = ctx["vr"] < 0.7 and not getattr(disp, "is_disposition", False)
    if not (vol_thin or long_up >= 2):
        return None
    cands = [x for x in (ctx["pl"], ctx["ma5"]) if x < ctx["c"]]
    trail = round(max(cands), 2) if cands else round(ctx["pl"], 2)
    why = f"量僅 5 日均量 {ctx['vr']:.1f} 倍" if vol_thin else f"近 3 根 {long_up} 根長上影"
    return PatternTag(
        "ENDING_DIVERGENCE",
        "高檔量價背離／終結楔形",
        f"{why}：動能鈍化／防末端反轉，移動防守收緊至 {_px(trail)}（前日低／5日線）",
        trail_stop=trail,
    )


def _fit(xs: np.ndarray, ys: np.ndarray) -> Tuple[float, float]:
    k, b = np.polyfit(xs, ys, 1)
    return float(k), float(b)


def detect_consolidation(df: pd.DataFrame, look: int = 12) -> Optional[PatternTag]:
    """高低點收斂或振幅收窄＋量逐日萎縮＝壓縮待變；收盤帶量（≥1.2 倍＋實體紅K）過上緣／跌破下緣才換劇本。"""
    n = len(df)
    if n < look + 6:
        return None
    seg = df.iloc[n - look - 1: n - 1]
    hi = seg["high"].astype(float).values
    lo = seg["low"].astype(float).values
    cl = seg["close"].astype(float).values
    vol = seg["volume"].astype(float).values if "volume" in seg.columns else np.zeros(look)
    xs = np.arange(look, dtype=float)
    k_hi, b_hi = _fit(xs, hi)
    k_lo, b_lo = _fit(xs, lo)
    half = look // 2
    rng_a = float(hi[:half].max() - lo[:half].min())
    rng_b = float(hi[half:].max() - lo[half:].min())
    mid = float(np.mean(cl)) or 1.0
    converge = (k_hi <= mid * 0.0005 and k_lo >= -mid * 0.0005 and k_hi - k_lo < 0) or (rng_b <= 0.6 * rng_a)
    vol_fade = float(vol[half:].mean()) <= 0.8 * float(vol[:half].mean()) if vol[:half].mean() > 0 else False
    drift = abs(float(cl[-1]) - float(cl[0])) / mid
    if not (converge and vol_fade and drift < 0.08 and (rng_b / mid) < 0.15):
        return None
    i0, i1 = n - look - 1, n - 1
    up_at = k_hi * look + b_hi
    lo_at = k_lo * look + b_lo
    upper = ((i0, round(b_hi, 2)), (i1, round(up_at, 2)))
    lower = ((i0, round(b_lo, 2)), (i1, round(lo_at, 2)))
    ctx = _bar_ctx(df)
    if ctx["c"] > up_at and ctx["vr"] >= 1.2 and ctx["body"] > 0:
        return PatternTag(
            "CONSOLIDATION_BREAK_UP", "壓縮盤帶量突破上緣",
            f"收 {_px(ctx['c'])} 帶量 {ctx['vr']:.1f} 倍實體紅K過上緣 {_px(up_at)} → 劇本轉向上",
            upper_line=upper, lower_line=lower,
        )
    if ctx["c"] < lo_at and ctx["vr"] >= 1.2:
        return PatternTag(
            "CONSOLIDATION_BREAK_DOWN", "壓縮盤帶量跌破下緣",
            f"收 {_px(ctx['c'])} 帶量 {ctx['vr']:.1f} 倍跌破下緣 {_px(lo_at)} → 劇本轉向下",
            upper_line=upper, lower_line=lower,
        )
    return PatternTag(
        "CONSOLIDATION_TRIANGLE", "平台整理／收斂三角（壓縮待變盤）",
        f"上緣 {_px(up_at)}／下緣 {_px(lo_at)}，量逐日萎縮；收盤帶量過上緣或破下緣才換劇本，盤中假突破不改判",
        upper_line=upper, lower_line=lower,
    )


def _levels_split(res: Any, c: float) -> Tuple[List[Tuple[float, str]], List[Tuple[float, str]]]:
    lv: Dict[float, str] = {}
    for k, v in list((getattr(res, "fib_levels", None) or {}).items()) + list(
        (getattr(res, "targets", None) or {}).items()
    ):
        if not v:
            continue
        v = round(float(v), 2)
        if not any(abs(v - x) <= max(abs(v), 1e-6) * 0.002 for x in lv):
            lv[v] = str(k)
    above = sorted(((v, k) for v, k in lv.items() if v > c), key=lambda t: t[0])
    below = sorted(((v, k) for v, k in lv.items() if v <= c), key=lambda t: -t[0])
    return above, below


def detect_bear_bounce_resistance(df: pd.DataFrame, res: Any, base: PatternTag) -> Optional[PatternTag]:
    """空頭修正反彈／箱型下，靠近前段末跌高、箱頂或下彎月線，但量未放大或長上影／吞噬黑K。"""
    if str(getattr(res, "mode", "")) not in _BEAR_MODES or len(df) < 21:
        return None
    ctx = _bar_ctx(df)
    c = ctx["c"]
    above, below = _levels_split(res, c)
    res_cands: List[Tuple[float, str]] = list(above)
    anchor = str(getattr(res, "anchor_note", "") or "")
    import re

    m = re.search(r"前段末跌高 ([0-9.]+)", anchor)
    if m:
        res_cands.append((float(m.group(1)), "前段末跌高"))
    if ctx["ma20_down"] and ctx["ma20"] > c * 0.995:
        res_cands.append((round(ctx["ma20"], 2), "下彎月線（MA20）"))
    near = [t for t in res_cands if t[0] >= c * 0.995 and (t[0] <= c * 1.03 or ctx["h"] >= t[0] * 0.995)]
    if not near:
        return None
    r = min(near, key=lambda t: t[0])
    engulf = ctx["body"] < 0 and ctx["o"] >= ctx["pc"] and ctx["c"] <= ctx["po"] and ctx["pc"] > ctx["po"]
    weak = ctx["vr"] < 1.0 or ctx["upper"] >= 0.35 or engulf
    if not weak:
        return None
    why = "吞噬黑K" if engulf else (f"長上影 {ctx['upper'] * 100:.0f}%" if ctx["upper"] >= 0.35 else f"量僅 {ctx['vr']:.1f} 倍")
    ups = sorted({round(v, 2) for v, _ in above if v >= c * 0.995})[:2]
    downs = [round(v, 2) for v, _ in below[:2]]
    return PatternTag(
        "BEAR_BOUNCE_RESISTANCE",
        "反彈壓力測試（非新多頭起點）",
        f"逼近{r[1]} {_px(r[0])} 但{why}"
        + (f"；上方解套壓力 {' / '.join(_px(x) for x in ups)}" if ups else "")
        + (f"，下方回測支撐 {' / '.join(_px(x) for x in downs)}" if downs else ""),
    )


def classify_pattern(df: pd.DataFrame, res: Any, disp: Any = None) -> Tuple[PatternTag, Optional[PatternTag]]:
    """回 (結構底型, 疊加型)。疊加優先序：終結背離 → 壓縮盤（含帶量突破／跌破）→ 反彈遇壓。"""
    base = _base_pattern(res)
    end = detect_ending_divergence(df, res, base, disp)
    if end is not None:
        return base, end
    w4 = getattr(res, "wave4_state", None)
    tri = None if (w4 is not None and w4.state == "STATE_C_TRIANGLE") else detect_consolidation(df)
    if tri is not None:
        return base, tri
    return base, detect_bear_bounce_resistance(df, res, base)


def _period_for(base: PatternTag, over: Optional[PatternTag]) -> str:
    if base.code == "BOTTOM_ABC":
        return PERIOD_WASH
    if over is not None and over.code in ("CONSOLIDATION_TRIANGLE", "BEAR_BOUNCE_RESISTANCE", "CONSOLIDATION_BREAK_DOWN"):
        return PERIOD_RANGE
    if base.code == "IMPULSE_W5":
        return PERIOD_TREND
    if base.code in ("IMPULSE_W4", "MAJOR_W2", "PATTERN_BULL", "DIAGONAL_LEAD"):
        return PERIOD_WASH
    if over is not None and over.code == "CONSOLIDATION_BREAK_UP":
        return PERIOD_WASH
    return PERIOD_RANGE


def _downgrade(df: pd.DataFrame, res: Any, disp: Any) -> str:
    ctx = _bar_ctx(df)
    heavy_black = ctx["body"] < 0 and ctx["body_ratio"] >= 0.55 and ctx["vr"] >= 1.5
    if heavy_black and (ctx["c"] < ctx["pl"] or ctx["c"] < ctx["ma20"]):
        where = "前日低" if ctx["c"] < ctx["pl"] else "月線"
        return f"量價異常降級：放量 {ctx['vr']:.1f} 倍長黑收破{where} → 減碼／停損防守"
    mf = getattr(res, "main_force", None)
    if mf is not None and mf.tag.startswith("出關爆量倒貨"):
        return f"出關警戒：{mf.detail} → 減碼／停損防守"
    if mf is not None and mf.bias == "bearish_warn":
        return f"量價警戒：{mf.tag} → 先以防守看待"
    return ""


def _pct_from(px: float, close: float) -> str:
    if not px or not close:
        return ""
    return f"（{(float(px) / float(close) - 1.0) * 100:+.1f}%）"


def _apply_ma60_guard(df: pd.DataFrame, res: Any, box: Dict[str, Any]) -> None:
    """季線蓋頭時，多頭推動的續抱期降成洗盤觀察。幾何數浪不改。"""
    try:
        from elliott_wave_engine import ma60_umbrella

        flag = ma60_umbrella(df)
    except Exception:
        return
    if flag is None:
        return
    mode = str(getattr(res, "mode", "") or "")
    if flag:
        box["extra"] = ["站穩MA60季線保護傘"]
        return
    if mode != "IMPULSE_BULL":
        return
    warn = "⚠️ 季線MA60蓋頭反壓（暫視反彈，非完整多頭格局）"
    box["extra"] = [warn]
    if box.get("period") == PERIOD_TREND:
        box["period"] = PERIOD_WASH
        box["note"] = "季線未站穩，主升先降為洗盤／換手觀察"
    intent = getattr(res, "intent", None)
    if intent is not None and getattr(intent, "lines", None) is not None:
        intent.lines.append(warn)


def _dual_switch_lines(res: Any, close: float, trail: Any = None) -> List[str]:
    """三道劇本切換價。缺哪一道就略過，不准補假價。"""
    if str(getattr(res, "mode", "") or "") != "IMPULSE_BULL":
        return []
    lines: List[str] = []
    w4 = getattr(res, "wave4_state", None)
    confirm = float(getattr(w4, "confirm_price", 0) or 0) if w4 is not None else 0.0
    if confirm > 0:
        lines.append(f"①向上確認價 {_px(confirm)}{_pct_from(confirm, close)}：帶量突破啟動第5浪主升")
    inv = getattr(res, "invalidation_price", None)
    try:
        inv_px = float(inv) if inv else 0.0
    except (TypeError, ValueError):
        inv_px = 0.0
    cands: List[float] = []
    zone = getattr(res, "vol_zone", None)
    if zone and len(zone) >= 3:
        for raw in (zone[1], zone[2]):
            try:
                cands.append(float(raw))
            except (TypeError, ValueError):
                pass
    dfn = getattr(res, "defense_level", None)
    if dfn:
        try:
            cands.append(float(dfn[0]))
        except (TypeError, ValueError):
            pass
    plan = getattr(res, "plan", None)
    dual = getattr(res, "dual_scenario", None)
    for raw in (
        trail,
        getattr(plan, "trail_stop", None),
        getattr(dual, "pivot_price", None),
    ):
        try:
            if raw:
                cands.append(float(raw))
        except (TypeError, ValueError):
            pass
    eps = max(abs(close) * 0.002, 0.01)
    below = [
        v for v in cands
        if v < close - eps and (inv_px <= 0 or v > inv_px + eps)
    ]
    if below:
        mid = max(below)
        lines.append(
            f"②中線警戒分界價 {_px(mid)}{_pct_from(mid, close)}："
            "跌破但未破失效線 → 主劇本延後，切換備用劇本"
        )
    else:
        lines.append("②中線警戒：現價下方已無高於失效線的中間支撐，緊盯最終失效線防衛")
    inv = getattr(res, "invalidation_price", None)
    if inv:
        lines.append(
            f"③最終失效線 {_px(float(inv))}{_pct_from(float(inv), close)}："
            "跌破(1)高，多頭五浪劇本作廢"
        )
    return lines


def build_plan(df: pd.DataFrame, res: Any, disp: Any = None) -> HoldingPlan:
    base: PatternTag = res.pattern[0]
    over: Optional[PatternTag] = res.pattern[1]
    ctx = _bar_ctx(df)
    c = ctx["c"]
    period = _period_for(base, over)
    above, below = _levels_split(res, c)
    inv = getattr(res, "invalidation_price", None)
    inv = float(inv) if inv else None
    below = [t for t in below if inv is None or abs(t[0] - inv) > max(inv, 1e-6) * 0.002]
    dfn = getattr(res, "defense_level", None)
    if dfn and dfn[0] < c:
        below = [(float(dfn[0]), str(dfn[1]))] + [t for t in below if t[0] < float(dfn[0]) * 0.998]
    trail_v = below[0][0] if below else (inv if inv and inv < c else None)
    trail_n = below[0][1] if below else "失效線"
    extra: List[str] = []
    if over is not None and over.trail_stop and over.trail_stop < c and (trail_v is None or over.trail_stop > trail_v):
        trail_v, trail_n = over.trail_stop, "前日低／5日線"
    alert = _downgrade(df, res, disp)
    note = _PERIOD_NOTE[period]
    if over is not None and over.code == "ENDING_DIVERGENCE":
        note = "動能鈍化：縮短持股週期，移動防守收緊至前日低／5日線"
    if alert and period == PERIOD_TREND:
        period, note = PERIOD_WASH, "量價異常降級：主升暫停，先守下檔支撐"
    if getattr(res, "conf60_conflict", False) and period == PERIOD_TREND:
        period, note = PERIOD_WASH, "日K與60分K矛盾：以修正級別保守看待，先守下檔支撐"
    post = int(getattr(disp, "post_disposition_days", 0) or 0) if disp is not None else 0
    if disp is not None and getattr(disp, "is_disposition", False):
        extra.append("處置分盤疊加：看收盤不看盤中")
        end = str(getattr(disp, "end_ymd", "") or "")
        last = pd.to_datetime(df["date"].iloc[-1]).strftime("%Y%m%d")
        if end and end == last:
            extra.append("處置今日最後一天，下個交易日起出關換手期：放量屬常態、防解禁獲利盤派發、勿追高")
    elif 1 <= post <= 3:
        extra.append(f"出關第{post}日換手期：看收盤＋實體，守支撐算洗盤")

    up: List[str] = []
    if above:
        r1v, r1k = above[0]
        up.append(f"站上 {_px(r1v)}（{r1k}）→ 防守移至 {_px(r1v)}")
        if len(above) >= 2:
            r2v, r2k = above[1]
            up.append(f"越過 {_px(r2v)} → 防守再移至 {_px(r2v)}")
        rest = [_px(v) for v, _ in above[2:4]]
        if rest:
            up.append("再上目標 " + " / ".join(rest))
    else:
        up.append("上方無已知關卡，沿移動防守續觀察")
    inv_above = bool(inv and inv > c)
    if inv_above:
        up.append(f"帶量站回 {_px(inv)}（失效線）→ 空頭結構化解")
    up.append(ENTRY_NOTE)
    down: List[str] = []
    if below:
        s1v, s1k = below[0]
        down.append(f"收破 {_px(s1v)}（{s1k}）→ 減碼防守")
        if len(below) >= 2:
            s2v, s2k = below[1]
            down.append(f"再破 {_px(s2v)} → " + ("停損" if inv_above else "再降部位"))
    if inv and not inv_above:
        down.append(f"破 {_px(inv)} 失效線 → 停損")
    if not down:
        down.append("下方無已知支撐，以前日低防守")
    period_box = {"period": period, "note": note, "extra": []}
    _apply_ma60_guard(df, res, period_box)
    period = period_box["period"]
    note = period_box["note"]
    extra.extend(period_box["extra"])
    extra.extend(_dual_switch_lines(res, c, trail=trail_v))
    return HoldingPlan(
        period=period, period_note=note, trail_stop=round(trail_v, 2) if trail_v else None,
        trail_name=trail_n, up_lines=up, down_lines=down, alert=alert, extra=extra,
    )


def refresh_midline(res: Any, close: float) -> None:
    """雙劇本分界掛上之後，用現價下的最高支撐重寫中線警戒。"""
    plan = getattr(res, "plan", None)
    if plan is None or not getattr(plan, "extra", None):
        return
    lines = _dual_switch_lines(res, close, trail=getattr(plan, "trail_stop", None))
    mid = next((s for s in lines if s.startswith("②")), "")
    if not mid:
        return
    extra = [s for s in plan.extra if not str(s).startswith("②")]
    insert_at = next((i for i, s in enumerate(extra) if str(s).startswith("③")), len(extra))
    extra.insert(insert_at, mid)
    plan.extra = extra


def apply_v7(res: Any, df: pd.DataFrame, disp: Any = None) -> None:
    """合併重疊目標 → 分類波型 → 持股週期／雙向防守；寫回 res（stage／flip 行同步）。"""
    if df is None or len(df) < 6:
        return
    res.targets = merge_close_targets(getattr(res, "targets", None) or {})
    base, over = classify_pattern(df, res, disp)
    res.pattern = (base, over)
    res.plan = build_plan(df, res, disp)
    label = base.label + (f"｜{over.label}" if over is not None else "")
    res.stage_lines.append(f"結構波型：{label}" + (f"（{over.note}）" if over is not None and over.note else ""))
    if over is not None and over.code == "CONSOLIDATION_TRIANGLE" and over.upper_line and over.lower_line:
        res.flip_lines.insert(
            0,
            f"收盤帶量過上緣 {_px(over.upper_line[1][1])} → 轉向上；帶量破下緣 {_px(over.lower_line[1][1])} → 轉向下",
        )


def _strip_names(s: str) -> str:
    import re

    return re.sub(r"（[^（）]*）", "", s)


def _dual_rows(res: Any) -> Optional[List[Tuple[str, str]]]:
    dual = getattr(res, "dual_scenario", None)
    if dual is None:
        return None
    return [("主劇本", dual.primary.condition_text), ("備用", dual.alternate.condition_text)]


def plan_panel_rows(res: Any) -> List[Tuple[str, str]]:
    """圖右欄用：(欄名, 內容) 精簡版；價位名稱括號去掉，避免手機縮圖擠字。"""
    plan: Optional[HoldingPlan] = getattr(res, "plan", None)
    if plan is None:
        return []
    trail = f"｜移動防守 {_px(plan.trail_stop)}（{plan.trail_name}）" if plan.trail_stop else ""
    rows = [("持股", f"{plan.period}{trail}")]
    dual_rows = _dual_rows(res)
    if dual_rows:
        rows.extend(dual_rows)
    else:
        ups = [_strip_names(t) for t in plan.up_lines if t != ENTRY_NOTE]
        rows.append(("往上", "；".join(ups) or "—"))
        rows.append(("往下", "；".join(_strip_names(t) for t in plan.down_lines)))
    if plan.alert:
        rows.append(("警戒", plan.alert))
    for t in plan.extra:
        rows.append(("提醒", t))
    rows.append(("進場", ENTRY_NOTE))
    return rows


BADGE_TREND = ("#00d4aa", "#03221c")
BADGE_WASH = ("#f59e0b", "#1f1400")
BADGE_RANGE = ("#f97316", "#1a0a00")
BADGE_ALERT = ("#ef4444", "#ffffff")
DEFENSE_YELLOW = "#FFE600"

_ALERT_SHORT = (
    ("量價異常降級", "放量長黑降級"),
    ("出關警戒", "出關倒貨警戒"),
    ("量價警戒", "量價警戒"),
    ("主力棄守", "破線殺盤"),
)

_RED_TITLES = {
    "IMPULSE_BEAR": "空頭反彈遇壓期",
    "PATTERN_BEAR": "頭部型態跌破警戒",
    "PATTERN_BREAKDOWN": "型態跌破警戒",
    "DIAGONAL_END": "終結楔形・反轉警戒",
}


def badge_spec(res: Any) -> Optional[Tuple[str, str, str, str]]:
    """圖框右上狀態徽章：(狀態名, 單一防守價或極短警示, 底色, 字色)。只放核心，不放完整條件。"""
    plan: Optional[HoldingPlan] = getattr(res, "plan", None)
    if plan is None:
        return None
    base, over = getattr(res, "pattern", None) or (None, None)
    trail = f"防守 {_px(plan.trail_stop)}" if plan.trail_stop else ""
    inv = getattr(res, "invalidation_price", None)
    if not trail and inv:
        trail = f"破 {_px(float(inv))} 失效"
    warn = ""
    if plan.alert:
        warn = next((short for key, short in _ALERT_SHORT if plan.alert.startswith(key)), "量價警戒")
    elif over is not None and over.code == "ENDING_DIVERGENCE":
        warn = "動能鈍化"
    elif over is not None and over.code == "CONSOLIDATION_BREAK_DOWN":
        warn = "帶量跌破"
    elif over is not None and over.code == "BEAR_BOUNCE_RESISTANCE" and (base is None or base.code != "BOTTOM_ABC"):
        bg, fg = BADGE_ALERT
        return "空頭反彈遇壓期", trail, bg, fg
    if base is not None and base.code in _RED_TITLES:
        bg, fg = BADGE_ALERT
        return _RED_TITLES[base.code], "・".join(x for x in (warn, trail) if x), bg, fg
    sub = "・".join(x for x in (warn, trail) if x)
    title = plan.period
    if base is not None and base.code == "PATTERN_WATCH" and plan.period == PERIOD_RANGE:
        title = "型態醞釀觀察期"
    if plan.period == PERIOD_RANGE and any("高檔箱型震盪" in str(x) for x in getattr(res, "stage_lines", None) or []):
        title = "高檔箱型・短打紀律期"
    if warn:
        bg, fg = BADGE_ALERT
    elif plan.period == PERIOD_RANGE:
        bg, fg = BADGE_RANGE
    elif plan.period == PERIOD_TREND:
        bg, fg = BADGE_TREND
    else:
        bg, fg = BADGE_WASH
    return title, sub, bg, fg


def plan_text_lines(res: Any) -> List[str]:
    plan: Optional[HoldingPlan] = getattr(res, "plan", None)
    if plan is None:
        return []
    out = [f"持股週期：{plan.period}｜{plan.period_note}"]
    if plan.trail_stop:
        out.append(f"移動防守：{_px(plan.trail_stop)}（{plan.trail_name}）")
    dual_rows = _dual_rows(res)
    if dual_rows:
        (_, p_txt), (_, a_txt) = dual_rows
        out.append(f"主劇本：{p_txt}" + (f"；{ENTRY_NOTE}" if ENTRY_NOTE in plan.up_lines else ""))
        out.append(f"備用劇本：{a_txt}")
    else:
        out.append("往上：" + "；".join(plan.up_lines))
        out.append("往下：" + "；".join(plan.down_lines))
    if plan.alert:
        out.append(f"警戒：{plan.alert}")
    out.extend(f"提醒：{t}" for t in plan.extra)
    return out
