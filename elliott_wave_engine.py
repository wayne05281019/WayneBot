# -*- coding: utf-8 -*-
"""個股情境預估波浪引擎（推論非買訊）。通過鐵律才標浪；否則降級箱型／爆量防線。不准假浪號。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
from matplotlib.patches import Rectangle

ENGINE_VERSION = "ew-v1-20261209"

# 鐵律／標浪參數（非買訊）
_ATR_PERIOD = 14
_ZZ_ATR_MULT = 1.35
_ZZ_MIN_PCT = 0.018
_ZZ_MIN_BARS = 3
_TARGET_PIVOTS_MAIN = 9
_TARGET_PIVOTS_SUB = 7
_IRON_14_SOFT_DEPTH = 0.08
_FIB_LEVELS = (0.236, 0.382, 0.5, 0.618, 0.786, 1.0, 1.272, 1.618)
_CJK_FONT_CACHE: Optional[fm.FontProperties] = None


@dataclass
class Pivot:
    """交替高低轉折點。"""

    index: int
    price: float
    kind: str  # "H" | "L"
    date_str: str = ""


@dataclass
class WaveLegReport:
    """單一段浪報告（標號僅在鐵律通過後才寫入真實浪號）。"""

    label: str
    start: Pivot
    end: Pivot
    length: float
    bars: int
    retrace_pct: Optional[float] = None
    note: str = ""


@dataclass
class WaveAnalysisResult:
    """波浪／箱型分析結果（推論非買訊）。"""

    mode: str  # impulse | corrective | fib_box | vpa_box | insufficient
    direction: str  # up | down | range | unknown
    iron_ok: bool
    confidence: float
    pivots: List[Pivot] = field(default_factory=list)
    legs: List[WaveLegReport] = field(default_factory=list)
    labels: List[str] = field(default_factory=list)
    forecast_levels: Dict[str, float] = field(default_factory=dict)
    box_hi: Optional[float] = None
    box_lo: Optional[float] = None
    vpa_line: Optional[float] = None
    notes: List[str] = field(default_factory=list)
    engine_version: str = ENGINE_VERSION
    title_zh: str = "個股情境預估（推論非買訊）"


Number = Union[int, float]


# ---------------------------------------------------------------------------
# OHLCV helpers
# ---------------------------------------------------------------------------


def ohlcv_from_rows(rows: Sequence[Any]) -> pd.DataFrame:
    """接受 list[dict]（date/open/high/low/close/volume）→ 正規化 DataFrame。"""
    if rows is None:
        return _normalize_ohlcv(pd.DataFrame())
    if isinstance(rows, pd.DataFrame):
        return _normalize_ohlcv(rows)
    records: List[Dict[str, Any]] = []
    for r in rows:
        if r is None:
            continue
        if isinstance(r, dict):
            records.append(dict(r))
        else:
            try:
                records.append(dict(r))
            except Exception:
                continue
    return _normalize_ohlcv(pd.DataFrame(records))


def _normalize_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """欄名統一、排序、去缺；保留 date 字串欄。"""
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])

    out = df.copy()
    rename = {}
    lower_map = {str(c).strip().lower(): c for c in out.columns}
    for want in ("date", "open", "high", "low", "close", "volume"):
        if want in out.columns:
            continue
        for alias in (
            want,
            want.capitalize(),
            want.upper(),
            {"date": "Date", "volume": "vol", "Volume": "volume"}.get(want, want),
        ):
            key = str(alias).strip().lower()
            if key in lower_map:
                rename[lower_map[key]] = want
                break
        if want == "date":
            for alt in ("trade_date", "as_of", "ymd", "dt"):
                if alt in lower_map:
                    rename[lower_map[alt]] = "date"
                    break
        if want == "volume":
            for alt in ("vol", "成交量", "shares"):
                if alt in lower_map:
                    rename[lower_map[alt]] = "volume"
                    break
    if rename:
        out = out.rename(columns=rename)

    need = ["open", "high", "low", "close"]
    for col in need:
        if col not in out.columns:
            out[col] = np.nan
    if "volume" not in out.columns:
        out["volume"] = 0.0
    if "date" not in out.columns:
        out["date"] = [str(i) for i in range(len(out))]

    for col in ("open", "high", "low", "close", "volume"):
        out[col] = pd.to_numeric(out[col], errors="coerce")

    out["date"] = out["date"].map(_fmt_date_str)
    out = out.dropna(subset=["high", "low", "close"]).reset_index(drop=True)
    # 高低自洽
    out["high"] = out[["high", "open", "close"]].max(axis=1)
    out["low"] = out[["low", "open", "close"]].min(axis=1)
    out["volume"] = out["volume"].fillna(0.0)
    return out[["date", "open", "high", "low", "close", "volume"]].reset_index(drop=True)


def _fmt_date_str(v: Any) -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return ""
    if isinstance(v, pd.Timestamp):
        return v.strftime("%Y-%m-%d")
    s = str(v).strip()
    if not s or s.lower() == "nan":
        return ""
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return s[:32]


def _ensure_cjk_font() -> fm.FontProperties:
    """本機／系統 CJK 字型；失敗仍回傳可用 FontProperties。"""
    global _CJK_FONT_CACHE
    if _CJK_FONT_CACHE is not None:
        return _CJK_FONT_CACHE
    candidates = [
        "NotoSansTC-Regular.otf",
        "NotoSansCJKtc-Regular.otf",
        "/workspace/NotoSansTC-Regular.otf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "Noto Sans CJK TC",
        "Noto Serif CJK TC",
        "Source Han Sans TW",
        "WenQuanYi Zen Hei",
        "Microsoft JhengHei",
    ]
    fp: Optional[fm.FontProperties] = None
    for name in candidates:
        try:
            if name.endswith((".otf", ".ttf", ".ttc")) or name.startswith("/"):
                import os

                if os.path.isfile(name):
                    fp = fm.FontProperties(fname=name)
                    break
            else:
                path = fm.findfont(fm.FontProperties(family=name), fallback_to_default=False)
                if path and "DejaVu" not in path:
                    fp = fm.FontProperties(fname=path)
                    break
        except Exception:
            continue
    if fp is None:
        fp = fm.FontProperties()
    _CJK_FONT_CACHE = fp
    try:
        plt.rcParams["font.family"] = fp.get_name()
        plt.rcParams["axes.unicode_minus"] = False
    except Exception:
        plt.rcParams["axes.unicode_minus"] = False
    return fp


def _compute_atr(df: pd.DataFrame, period: int = _ATR_PERIOD) -> pd.Series:
    """平均真實波幅（Wilder 簡化：rolling mean of TR）。"""
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            (high - low).abs(),
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr = tr.rolling(window=max(2, int(period)), min_periods=1).mean()
    return atr


# ---------------------------------------------------------------------------
# ZigZag / pivots
# ---------------------------------------------------------------------------


def extract_adaptive_zigzag(
    df: pd.DataFrame,
    *,
    atr_mult: float = _ZZ_ATR_MULT,
    min_pct: float = _ZZ_MIN_PCT,
    min_bars: int = _ZZ_MIN_BARS,
    atr_period: int = _ATR_PERIOD,
) -> List[Pivot]:
    """ATR 自適應 ZigZag：幅度門檻 = max(min_pct×價, atr_mult×ATR)。"""
    data = _normalize_ohlcv(df)
    n = len(data)
    if n < 5:
        return []

    atr = _compute_atr(data, period=atr_period)
    highs = data["high"].to_numpy(dtype=float)
    lows = data["low"].to_numpy(dtype=float)
    dates = [_fmt_date_str(x) for x in data["date"].tolist()]

    def _thresh(i: int, px: float) -> float:
        a = float(atr.iloc[min(i, len(atr) - 1)])
        if not np.isfinite(a) or a <= 0:
            a = abs(px) * float(min_pct)
        return max(abs(px) * float(min_pct), float(atr_mult) * a)

    pivots: List[Pivot] = []
    # 起點：前幾根內較極端者
    seed_hi = int(np.nanargmax(highs[: min(5, n)]))
    seed_lo = int(np.nanargmin(lows[: min(5, n)]))
    if highs[seed_hi] - lows[seed_lo] < 1e-12:
        mode = "H"
        last_i, last_px = 0, float(highs[0])
    elif seed_hi <= seed_lo:
        mode = "H"
        last_i, last_px = seed_hi, float(highs[seed_hi])
    else:
        mode = "L"
        last_i, last_px = seed_lo, float(lows[seed_lo])
    pivots.append(Pivot(index=last_i, price=last_px, kind=mode, date_str=dates[last_i]))

    for i in range(last_i + 1, n):
        if mode == "H":
            # 追高；跌破門檻 → 確認高點，改找低
            if highs[i] >= last_px:
                last_i, last_px = i, float(highs[i])
                pivots[-1] = Pivot(index=last_i, price=last_px, kind="H", date_str=dates[last_i])
            elif (last_px - lows[i]) >= _thresh(i, last_px) and (i - last_i) >= int(min_bars):
                pivots.append(
                    Pivot(index=i, price=float(lows[i]), kind="L", date_str=dates[i])
                )
                mode = "L"
                last_i, last_px = i, float(lows[i])
        else:
            if lows[i] <= last_px:
                last_i, last_px = i, float(lows[i])
                pivots[-1] = Pivot(index=last_i, price=last_px, kind="L", date_str=dates[last_i])
            elif (highs[i] - last_px) >= _thresh(i, last_px) and (i - last_i) >= int(min_bars):
                pivots.append(
                    Pivot(index=i, price=float(highs[i]), kind="H", date_str=dates[i])
                )
                mode = "H"
                last_i, last_px = i, float(highs[i])

    # 尾端補當下極值（未確認，供情境用；標浪仍靠鐵律）
    if pivots:
        last = pivots[-1]
        if last.kind == "H":
            j = int(np.nanargmin(lows[last.index :])) + last.index
            if j > last.index and (last.price - lows[j]) >= _thresh(j, last.price) * 0.5:
                if pivots[-1].kind != "L" or lows[j] < pivots[-1].price:
                    if pivots[-1].kind == "L":
                        pivots[-1] = Pivot(
                            index=j, price=float(lows[j]), kind="L", date_str=dates[j]
                        )
                    else:
                        pivots.append(
                            Pivot(index=j, price=float(lows[j]), kind="L", date_str=dates[j])
                        )
        else:
            j = int(np.nanargmax(highs[last.index :])) + last.index
            if j > last.index and (highs[j] - last.price) >= _thresh(j, last.price) * 0.5:
                if pivots[-1].kind != "H" or highs[j] > pivots[-1].price:
                    if pivots[-1].kind == "H":
                        pivots[-1] = Pivot(
                            index=j, price=float(highs[j]), kind="H", date_str=dates[j]
                        )
                    else:
                        pivots.append(
                            Pivot(
                                index=j, price=float(highs[j]), kind="H", date_str=dates[j]
                            )
                        )

    return _alt_hl(pivots)


def _alt_hl(pivots: Sequence[Pivot]) -> List[Pivot]:
    out: List[Pivot] = []
    for p in pivots:
        if not out:
            out.append(p)
            continue
        if p.kind == out[-1].kind:
            if p.kind == "H" and p.price >= out[-1].price:
                out[-1] = p
            elif p.kind == "L" and p.price <= out[-1].price:
                out[-1] = p
        else:
            out.append(p)
    return out


def collapse_composite_corrections(
    pivots: Sequence[Pivot],
    *,
    max_inner_ratio: float = 0.618,
) -> List[Pivot]:
    """複合修正（W-X-Y 型）內層小擺動收斂：內段幅度 < 外段×ratio 則併掉。"""
    pts = _alt_hl(list(pivots))
    if len(pts) < 5:
        return pts

    changed = True
    guard = 0
    while changed and guard < 64 and len(pts) >= 5:
        guard += 1
        changed = False
        new: List[Pivot] = [pts[0]]
        i = 1
        while i < len(pts) - 1:
            a, b, c = new[-1], pts[i], pts[i + 1]
            outer = abs(c.price - a.price)
            inner = abs(b.price - a.price)
            if outer > 1e-12 and inner / outer < float(max_inner_ratio):
                # 併掉 b，保留更極端的 a/c 方向
                if a.kind == c.kind:
                    # 不應發生；跳過
                    new.append(b)
                    i += 1
                else:
                    new.append(c)
                    i += 2
                    changed = True
                    continue
            else:
                new.append(b)
                i += 1
        if i == len(pts) - 1:
            new.append(pts[-1])
        pts = _alt_hl(new)
    return pts


def _reduce_pivots_to_target(
    pivots: Sequence[Pivot],
    target: int,
) -> List[Pivot]:
    """把轉折抽稀到約 target 個，優先保留幅度大的擺動。"""
    pts = _alt_hl(list(pivots))
    target = max(3, int(target))
    if len(pts) <= target:
        return pts

    while len(pts) > target:
        if len(pts) < 3:
            break
        # 找最小擺動中段刪掉
        best_i = 1
        best_amp = float("inf")
        for i in range(1, len(pts) - 1):
            amp = abs(pts[i].price - pts[i - 1].price) + abs(
                pts[i + 1].price - pts[i].price
            )
            if amp < best_amp:
                best_amp = amp
                best_i = i
        del pts[best_i]
        pts = _alt_hl(pts)
    return pts


# ---------------------------------------------------------------------------
# Iron rules + decomposition
# ---------------------------------------------------------------------------


def _overlap_depth(a0: float, a1: float, b0: float, b1: float) -> float:
    lo_a, hi_a = (a0, a1) if a0 <= a1 else (a1, a0)
    lo_b, hi_b = (b0, b1) if b0 <= b1 else (b1, b0)
    inter = min(hi_a, hi_b) - max(lo_a, lo_b)
    if inter <= 0:
        return 0.0
    short = min(hi_a - lo_a, hi_b - lo_b)
    if short <= 1e-12:
        return 1.0
    return float(inter / short)


def _impulse_iron_ok(
    nodes: Sequence[Pivot],
    *,
    soft_depth: float = _IRON_14_SOFT_DEPTH,
) -> Tuple[bool, str, str]:
    """六點推進鐵律。nodes: P0..P5（起→1→2→3→4→5）。

    回傳 (ok, direction, reason_zh)。
    """
    if len(nodes) < 6:
        return False, "unknown", "點數不足六點"
    p0, p1, p2, p3, p4, p5 = nodes[:6]
    # 方向：P1 相對 P0
    if p1.price > p0.price and p3.price > p1.price:
        direction = "up"
        # ② 不得低於起點
        if p2.price < p0.price - 1e-12:
            return False, direction, "鐵律：②回撤穿越起點"
        # ③ 須超過 ①
        if p3.price <= p1.price + 1e-12:
            return False, direction, "鐵律：③未創新高"
        # ④ 高於 ① 低區（標準 impulse ①④不重疊）
        depth = _overlap_depth(p0.price, p1.price, p3.price, p4.price)
        if depth > float(soft_depth) and p4.price < p1.price - 1e-12 and p4.price < p0.price:
            return False, direction, f"鐵律：①④重疊過深({depth:.0%})"
        if p4.price <= p0.price - 1e-12:
            return False, direction, "鐵律：④跌破推進起點"
        # ⑤ 常見期待過 ③；失敗⑤允許但標 note（仍過閘需 ⑤≥③×0.9 或過③）
        l1 = abs(p1.price - p0.price)
        l3 = abs(p3.price - p2.price)
        l5 = abs(p5.price - p4.price)
        if min(l1, l3, l5) == l3 and l3 + 1e-12 < l1 and l3 + 1e-12 < l5:
            return False, direction, "鐵律：③為①③⑤最短"
        return True, direction, "鐵律通過（上漲推進）"
    if p1.price < p0.price and p3.price < p1.price:
        direction = "down"
        if p2.price > p0.price + 1e-12:
            return False, direction, "鐵律：②反彈穿越起點"
        if p3.price >= p1.price - 1e-12:
            return False, direction, "鐵律：③未創新低"
        depth = _overlap_depth(p0.price, p1.price, p3.price, p4.price)
        if depth > float(soft_depth) and p4.price > p1.price + 1e-12 and p4.price > p0.price:
            return False, direction, f"鐵律：①④重疊過深({depth:.0%})"
        if p4.price >= p0.price + 1e-12:
            return False, direction, "鐵律：④升破推進起點"
        l1 = abs(p1.price - p0.price)
        l3 = abs(p3.price - p2.price)
        l5 = abs(p5.price - p4.price)
        if min(l1, l3, l5) == l3 and l3 + 1e-12 < l1 and l3 + 1e-12 < l5:
            return False, direction, "鐵律：③為①③⑤最短"
        return True, direction, "鐵律通過（下跌推進）"
    return False, "unknown", "非推進型高低序"


def _leg(
    label: str,
    a: Pivot,
    b: Pivot,
    *,
    prev_len: Optional[float] = None,
    note: str = "",
) -> WaveLegReport:
    length = abs(float(b.price) - float(a.price))
    bars = max(0, int(b.index) - int(a.index))
    retrace = None
    if prev_len is not None and prev_len > 1e-12:
        retrace = float(length / prev_len)
    return WaveLegReport(
        label=label,
        start=a,
        end=b,
        length=float(length),
        bars=bars,
        retrace_pct=retrace,
        note=note,
    )


def decompose_impulse_subwaves(
    pivots: Sequence[Pivot],
) -> Tuple[bool, List[WaveLegReport], List[str], str, str]:
    """嘗試標 1–5。成功才回傳真浪號；失敗不准假浪號。"""
    pts = _alt_hl(list(pivots))
    if len(pts) < 6:
        return False, [], [], "unknown", "轉折不足，不標推進浪"

    # 取最近 6 點為主；若更多，滑窗找第一組過鐵律者
    best: Optional[Tuple[List[Pivot], str, str]] = None
    for start in range(0, len(pts) - 5):
        window = pts[start : start + 6]
        ok, direction, reason = _impulse_iron_ok(window)
        if ok:
            best = (list(window), direction, reason)
            break
    if best is None:
        # 再試：縮成 6 點
        reduced = _reduce_pivots_to_target(pts, 6)
        if len(reduced) >= 6:
            ok, direction, reason = _impulse_iron_ok(reduced[:6])
            if ok:
                best = (list(reduced[:6]), direction, reason)
    if best is None:
        return False, [], [], "unknown", "未過推進鐵律，不准標 1–5"

    nodes, direction, reason = best
    labels = ["0", "1", "2", "3", "4", "5"]
    legs: List[WaveLegReport] = []
    prev = None
    for i, lab in enumerate(("1", "2", "3", "4", "5")):
        legs.append(_leg(lab, nodes[i], nodes[i + 1], prev_len=prev))
        prev = legs[-1].length
    return True, legs, labels, direction, reason


def decompose_corrective_subwaves(
    pivots: Sequence[Pivot],
) -> Tuple[bool, List[WaveLegReport], List[str], str, str]:
    """嘗試標 A-B-C（鋸齒／平坦粗判）。不過閘不准標浪號。"""
    pts = _alt_hl(list(pivots))
    if len(pts) < 4:
        return False, [], [], "unknown", "轉折不足，不標修正浪"

    best: Optional[Tuple[List[Pivot], str, str]] = None
    for start in range(0, len(pts) - 3):
        w = pts[start : start + 4]
        p0, pa, pb, pc = w
        # 鋸齒：A 與 C 同向、B 回撤 A 的 0.146–0.9
        len_a = abs(pa.price - p0.price)
        len_b = abs(pb.price - pa.price)
        len_c = abs(pc.price - pb.price)
        if len_a < 1e-12:
            continue
        same_dir = (pa.price - p0.price) * (pc.price - pb.price) > 0
        b_retrace = len_b / len_a
        if not same_dir:
            continue
        if not (0.146 <= b_retrace <= 0.95):
            continue
        # C 至少達 A 的 0.618（常見）
        if len_c + 1e-12 < 0.5 * len_a:
            continue
        direction = "down" if pa.price < p0.price else "up"
        # 平坦：B 接近 A 起點
        note = "鋸齒ABC候選"
        if abs(pb.price - p0.price) / max(abs(p0.price), 1e-9) < 0.03:
            note = "平坦ABC候選"
        best = (list(w), direction, note)
        break

    if best is None:
        return False, [], [], "unknown", "未過修正結構閘，不准標 A–C"

    nodes, direction, reason = best
    labels = ["0", "A", "B", "C"]
    legs = [
        _leg("A", nodes[0], nodes[1]),
        _leg("B", nodes[1], nodes[2], prev_len=abs(nodes[1].price - nodes[0].price)),
        _leg("C", nodes[2], nodes[3], prev_len=abs(nodes[1].price - nodes[0].price)),
    ]
    return True, legs, labels, direction, reason


# ---------------------------------------------------------------------------
# Fallbacks（箱型／爆量防線）— 不准假浪號
# ---------------------------------------------------------------------------


def _fallback_fib_box(
    df: pd.DataFrame,
    pivots: Sequence[Pivot],
) -> WaveAnalysisResult:
    """降級：高低箱＋Fib 參考位（推論非買訊；無浪號）。"""
    data = _normalize_ohlcv(df)
    notes = ["未過鐵律，降級箱型（不准假浪號）", "推論非買訊"]
    if data.empty:
        return WaveAnalysisResult(
            mode="insufficient",
            direction="unknown",
            iron_ok=False,
            confidence=0.0,
            notes=notes + ["無 OHLCV"],
        )

    if len(pivots) >= 2:
        window = list(pivots[-4:]) if len(pivots) >= 4 else list(pivots)
        prices = [p.price for p in window]
        box_hi = float(max(prices))
        box_lo = float(min(prices))
    else:
        tail = data.tail(60)
        box_hi = float(tail["high"].max())
        box_lo = float(tail["low"].min())

    span = box_hi - box_lo
    levels: Dict[str, float] = {}
    if span > 1e-12:
        for r in _FIB_LEVELS:
            levels[f"fib_{r:g}"] = float(box_lo + r * span)
            levels[f"fib_down_{r:g}"] = float(box_hi - r * span)
    levels["box_hi"] = box_hi
    levels["box_lo"] = box_lo

    last = float(data["close"].iloc[-1])
    if last > box_hi * 1.01:
        direction = "up"
    elif last < box_lo * 0.99:
        direction = "down"
    else:
        direction = "range"

    conf = 0.35
    if span > 0 and abs(last - (box_hi + box_lo) / 2) / span < 0.25:
        conf = 0.45

    return WaveAnalysisResult(
        mode="fib_box",
        direction=direction,
        iron_ok=False,
        confidence=float(conf),
        pivots=list(pivots),
        legs=[],
        labels=[],
        forecast_levels=levels,
        box_hi=box_hi,
        box_lo=box_lo,
        notes=notes + [f"箱上{box_hi:.4g}／箱下{box_lo:.4g}"],
        title_zh="個股情境預估｜箱型Fib（推論非買訊）",
    )


def _fallback_vpa_box(
    df: pd.DataFrame,
    pivots: Sequence[Pivot],
) -> WaveAnalysisResult:
    """降級：爆量防線（近窗放量低／高）＋箱型；無浪號。"""
    data = _normalize_ohlcv(df)
    notes = ["未過鐵律，降級爆量防線（不准假浪號）", "推論非買訊"]
    if data.empty:
        return WaveAnalysisResult(
            mode="insufficient",
            direction="unknown",
            iron_ok=False,
            confidence=0.0,
            notes=notes + ["無 OHLCV"],
        )

    tail_n = min(80, len(data))
    tail = data.tail(tail_n).reset_index(drop=True)
    vol = tail["volume"].astype(float)
    vol_ma = float(vol.rolling(20, min_periods=5).mean().iloc[-1]) if len(vol) >= 5 else float(
        vol.mean() or 0
    )
    # 爆量列：量 ≥ 1.8×均量
    spike = tail[vol >= max(vol_ma * 1.8, 1e-9)]
    if spike.empty:
        spike = tail.loc[[int(vol.idxmax())]]

    # 防線：近窗爆量區的低（偏多防守）／高（偏空天花板）
    vpa_lo = float(spike["low"].min())
    vpa_hi = float(spike["high"].max())
    last = float(data["close"].iloc[-1])
    # 選較接近現價的一側當防線
    if abs(last - vpa_lo) <= abs(last - vpa_hi):
        vpa_line = vpa_lo
        line_note = "爆量區低＝防守線"
    else:
        vpa_line = vpa_hi
        line_note = "爆量區高＝壓力線"

    box = _fallback_fib_box(data, pivots)
    levels = dict(box.forecast_levels)
    levels["vpa_line"] = float(vpa_line)
    levels["vpa_hi"] = float(vpa_hi)
    levels["vpa_lo"] = float(vpa_lo)

    direction = box.direction
    if last >= vpa_line and direction == "range":
        direction = "up"
    elif last < vpa_line and direction == "range":
        direction = "down"

    return WaveAnalysisResult(
        mode="vpa_box",
        direction=direction,
        iron_ok=False,
        confidence=max(0.3, float(box.confidence) * 0.9),
        pivots=list(pivots),
        legs=[],
        labels=[],
        forecast_levels=levels,
        box_hi=box.box_hi,
        box_lo=box.box_lo,
        vpa_line=float(vpa_line),
        notes=notes + [line_note, f"防線{vpa_line:.4g}"],
        title_zh="個股情境預估｜爆量防線（推論非買訊）",
    )


def _fib_forecast_from_impulse(
    nodes: Sequence[Pivot],
    direction: str,
) -> Dict[str, float]:
    """推進過閘後的 Fib 延伸參考（非買訊）。"""
    if len(nodes) < 6:
        return {}
    p0, p1, p2, p3, p4, p5 = nodes[:6]
    out: Dict[str, float] = {
        "w1": float(p1.price),
        "w2": float(p2.price),
        "w3": float(p3.price),
        "w4": float(p4.price),
        "w5": float(p5.price),
    }
    l1 = abs(p1.price - p0.price)
    if direction == "up":
        out["ext_1"] = float(p4.price + l1)
        out["ext_1618"] = float(p4.price + 1.618 * l1)
        out["ext_2618"] = float(p0.price + 2.618 * abs(p3.price - p0.price))
        out["support_w4"] = float(p4.price)
        out["support_w2"] = float(p2.price)
    elif direction == "down":
        out["ext_1"] = float(p4.price - l1)
        out["ext_1618"] = float(p4.price - 1.618 * l1)
        out["ext_2618"] = float(p0.price - 2.618 * abs(p3.price - p0.price))
        out["resist_w4"] = float(p4.price)
        out["resist_w2"] = float(p2.price)
    return out


# ---------------------------------------------------------------------------
# Main analyze
# ---------------------------------------------------------------------------


def analyze_wave_structure(
    df: pd.DataFrame,
    *,
    prefer_vpa_on_fail: bool = True,
) -> WaveAnalysisResult:
    """主入口：ZigZag → 複合修正收斂 → 推進／修正鐵律 → 否則箱型／爆量防線。

    通過鐵律才標浪；否則降級。不准假浪號。推論非買訊。
    """
    data = _normalize_ohlcv(df)
    if len(data) < 20:
        return WaveAnalysisResult(
            mode="insufficient",
            direction="unknown",
            iron_ok=False,
            confidence=0.0,
            notes=["柱數不足", "推論非買訊"],
            title_zh="個股情境預估（推論非買訊）",
        )

    raw = extract_adaptive_zigzag(data)
    collapsed = collapse_composite_corrections(raw)
    main = _reduce_pivots_to_target(collapsed, _TARGET_PIVOTS_MAIN)

    ok_i, legs_i, labels_i, dir_i, reason_i = decompose_impulse_subwaves(main)
    if ok_i:
        nodes = [legs_i[0].start] + [lg.end for lg in legs_i]
        levels = _fib_forecast_from_impulse(nodes, dir_i)
        return WaveAnalysisResult(
            mode="impulse",
            direction=dir_i,
            iron_ok=True,
            confidence=0.72,
            pivots=main,
            legs=legs_i,
            labels=labels_i,
            forecast_levels=levels,
            notes=[reason_i, "推論非買訊", "通過鐵律才標 1–5"],
            title_zh="個股情境預估｜推進浪（推論非買訊）",
        )

    ok_c, legs_c, labels_c, dir_c, reason_c = decompose_corrective_subwaves(main)
    if ok_c:
        p0 = legs_c[0].start
        pc = legs_c[-1].end
        span = abs(pc.price - p0.price)
        levels = {
            "A": float(legs_c[0].end.price),
            "B": float(legs_c[1].end.price),
            "C": float(pc.price),
        }
        if dir_c == "down":
            levels["fib_618"] = float(p0.price - 0.618 * abs(legs_c[0].end.price - p0.price))
            levels["ext_c_1618"] = float(
                legs_c[1].end.price - 1.618 * abs(legs_c[0].end.price - p0.price)
            )
        else:
            levels["fib_618"] = float(p0.price + 0.618 * abs(legs_c[0].end.price - p0.price))
            levels["ext_c_1618"] = float(
                legs_c[1].end.price + 1.618 * abs(legs_c[0].end.price - p0.price)
            )
        _ = span
        return WaveAnalysisResult(
            mode="corrective",
            direction=dir_c,
            iron_ok=True,
            confidence=0.58,
            pivots=main,
            legs=legs_c,
            labels=labels_c,
            forecast_levels=levels,
            notes=[reason_c, "推論非買訊", "通過結構閘才標 A–C"],
            title_zh="個股情境預估｜修正浪（推論非買訊）",
        )

    # 失敗：降級，不准假浪號
    if prefer_vpa_on_fail:
        result = _fallback_vpa_box(data, main)
    else:
        result = _fallback_fib_box(data, main)
    result.notes = list(result.notes) + [f"推進失敗：{reason_i}", f"修正失敗：{reason_c}"]
    return result


# ---------------------------------------------------------------------------
# Chart
# ---------------------------------------------------------------------------


def render_wave_forecast_chart(
    df: pd.DataFrame,
    result: Optional[WaveAnalysisResult] = None,
    *,
    title: Optional[str] = None,
    stock_id: str = "",
    stock_name: str = "",
    out_path: Optional[str] = None,
    figsize: Tuple[float, float] = (11.2, 7.2),
    dpi: int = 144,
) -> Tuple[Optional[str], WaveAnalysisResult]:
    """渲情境預估圖（推論非買訊）。標題不准寫買訊。"""
    data = _normalize_ohlcv(df)
    analysis = result or analyze_wave_structure(data)
    fp = _ensure_cjk_font()

    if data.empty:
        return None, analysis

    n = len(data)
    xs = np.arange(n)
    opens = data["open"].to_numpy(dtype=float)
    highs = data["high"].to_numpy(dtype=float)
    lows = data["low"].to_numpy(dtype=float)
    closes = data["close"].to_numpy(dtype=float)
    vols = data["volume"].to_numpy(dtype=float)

    fig, (ax, axv) = plt.subplots(
        2,
        1,
        figsize=figsize,
        sharex=True,
        gridspec_kw={"height_ratios": [3.2, 1.0]},
    )
    fig.patch.set_facecolor("#f4f5f7")
    ax.set_facecolor("#fafafa")
    axv.set_facecolor("#fafafa")

    # K 線
    width = 0.6
    for i in range(n):
        c = "#c62828" if closes[i] >= opens[i] else "#2e7d32"
        ax.vlines(i, lows[i], highs[i], color=c, linewidth=0.8, zorder=2)
        bottom = min(opens[i], closes[i])
        height = max(abs(closes[i] - opens[i]), (highs[i] - lows[i]) * 0.01)
        ax.add_patch(
            Rectangle(
                (i - width / 2, bottom),
                width,
                height,
                facecolor=c,
                edgecolor=c,
                linewidth=0.4,
                zorder=3,
            )
        )

    # 轉折折線
    piv = analysis.pivots
    if len(piv) >= 2:
        ax.plot(
            [p.index for p in piv],
            [p.price for p in piv],
            color="#1565c0",
            linewidth=1.4,
            alpha=0.85,
            zorder=4,
        )
        ax.scatter(
            [p.index for p in piv],
            [p.price for p in piv],
            s=18,
            color="#0d47a1",
            zorder=5,
        )

    # 浪號（僅 iron_ok）
    if analysis.iron_ok and analysis.legs:
        nodes = [analysis.legs[0].start] + [lg.end for lg in analysis.legs]
        labs = analysis.labels[1:] if analysis.labels[:1] == ["0"] else analysis.labels
        # labels 對應 nodes；若含 0 則全畫
        if len(analysis.labels) == len(nodes):
            draw_labs = analysis.labels
            draw_nodes = nodes
        else:
            draw_labs = labs
            draw_nodes = nodes[1:] if len(nodes) == len(labs) + 1 else nodes
        for lab, node in zip(draw_labs, draw_nodes):
            if str(lab) == "0":
                continue
            ax.annotate(
                str(lab),
                xy=(node.index, node.price),
                xytext=(0, 8 if node.kind == "H" else -12),
                textcoords="offset points",
                ha="center",
                va="center",
                fontsize=11,
                fontproperties=fp,
                color="#b71c1c",
                fontweight="bold",
                zorder=6,
            )

    # 箱型／防線
    if analysis.box_hi is not None and analysis.box_lo is not None:
        ax.axhspan(
            analysis.box_lo,
            analysis.box_hi,
            color="#90caf9",
            alpha=0.15,
            zorder=1,
        )
        ax.axhline(analysis.box_hi, color="#1976d2", ls="--", lw=0.9, alpha=0.7)
        ax.axhline(analysis.box_lo, color="#1976d2", ls="--", lw=0.9, alpha=0.7)
    if analysis.vpa_line is not None:
        ax.axhline(
            analysis.vpa_line,
            color="#ef6c00",
            ls="-.",
            lw=1.3,
            alpha=0.9,
            label="爆量防線",
        )

    # 預估位（細線）
    for key, val in list(analysis.forecast_levels.items())[:8]:
        if key.startswith(("w", "A", "B", "C", "box")):
            continue
        try:
            y = float(val)
        except (TypeError, ValueError):
            continue
        ax.axhline(y, color="#9e9e9e", ls=":", lw=0.7, alpha=0.55)

    # 量
    vmax = float(np.nanmax(vols)) if n else 1.0
    for i in range(n):
        c = "#ef9a9a" if closes[i] >= opens[i] else "#a5d6a7"
        axv.bar(i, vols[i], width=0.7, color=c, alpha=0.85)
    axv.set_ylabel("量", fontproperties=fp, fontsize=9)
    if vmax > 0:
        axv.set_ylim(0, vmax * 1.15)

    # 標題：固定強調非買訊
    head = title or analysis.title_zh or "個股情境預估（推論非買訊）"
    if "買訊" in head and "非買訊" not in head:
        head = "個股情境預估（推論非買訊）"
    if "推論非買訊" not in head:
        head = f"{head}（推論非買訊）"
    name_bit = f"{stock_id} {stock_name}".strip()
    if name_bit:
        head = f"{name_bit}｜{head}"
    ax.set_title(head, fontproperties=fp, fontsize=13, loc="left", pad=8)

    # 註記
    note_txt = "；".join(analysis.notes[:3]) if analysis.notes else "推論非買訊"
    ax.text(
        0.01,
        0.02,
        f"{ENGINE_VERSION}｜{analysis.mode}｜{note_txt}",
        transform=ax.transAxes,
        fontsize=8,
        fontproperties=fp,
        color="#546e7a",
        va="bottom",
    )

    # x 軸日期
    step = max(1, n // 6)
    ticks = list(range(0, n, step))
    if n - 1 not in ticks:
        ticks.append(n - 1)
    axv.set_xticks(ticks)
    axv.set_xticklabels(
        [str(data["date"].iloc[i])[5:] if i < n else "" for i in ticks],
        fontproperties=fp,
        fontsize=8,
    )
    ax.set_ylabel("價", fontproperties=fp, fontsize=9)
    ax.grid(True, alpha=0.25)
    axv.grid(True, alpha=0.2)
    fig.tight_layout()

    path = out_path
    if path:
        fig.savefig(path, dpi=dpi, bbox_inches="tight", facecolor=fig.get_facecolor())
        plt.close(fig)
        return path, analysis
    # 無路徑：關圖回傳分析
    plt.close(fig)
    return None, analysis


__all__ = [
    "ENGINE_VERSION",
    "Pivot",
    "WaveLegReport",
    "WaveAnalysisResult",
    "ohlcv_from_rows",
    "_normalize_ohlcv",
    "_ensure_cjk_font",
    "_compute_atr",
    "extract_adaptive_zigzag",
    "collapse_composite_corrections",
    "_reduce_pivots_to_target",
    "decompose_impulse_subwaves",
    "decompose_corrective_subwaves",
    "analyze_wave_structure",
    "_fallback_fib_box",
    "_fallback_vpa_box",
    "render_wave_forecast_chart",
]
