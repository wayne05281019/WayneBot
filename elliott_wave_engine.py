# -*- coding: utf-8 -*-
"""個股情境預估波浪引擎（推論非買訊）。

多尺度 ZigZag＋修正浪複合合併。通過鐵律才標浪；
否則降級黃金分割箱型／爆量防線，不准假浪號。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Dict, List, Optional, Sequence, Tuple

import contextvars

import numpy as np
import pandas as pd

_px_digits: contextvars.ContextVar[int] = contextvars.ContextVar("wayne_px_digits", default=0)
_index_px: contextvars.ContextVar[bool] = contextvars.ContextVar("wayne_index_px", default=False)
_INDEX_IDS = {"TWII", "OTC", "INDEX", "TPEX", "^TWII", "TWOII"}

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
from matplotlib.patches import Rectangle

from disposition_status import DispositionInfo

ENGINE_VERSION = "ew-v9-huang-20261226"
FOOTER = "滾動推論・非買訊"
_RETRACE = (0.382, 0.500, 0.618)
_SCALES = ((0.18, 2.0), (0.16, 1.7), (0.14, 1.4), (0.12, 1.2))

WAVE_COLORS = {
    "main_impulse": ("#f5c542", 2.0),
    "main_corrective": ("#38bdf8", 2.0),
    "sub_impulse": ("#fb923c", 1.1),
    "sub_corrective": ("#c084fc", 1.1),
    "invalidation": ("#ef4444", 1.6),
}


@dataclass
class MainForceReadout:
    tag: str
    detail: str
    bias: str  # bullish／bearish_warn／neutral（口語判讀，不是買訊）


@dataclass
class Wave4State:
    state: str  # STATE_A_STANDARD／STATE_B_TRUNCATED_C／STATE_C_TRIANGLE／PENDING
    label: str
    note: str
    confirm_price: Optional[float] = None
    upper_line: Optional[Tuple[Tuple[int, float], Tuple[int, float]]] = None
    lower_line: Optional[Tuple[Tuple[int, float], Tuple[int, float]]] = None
    subs: List[Tuple[str, "Pivot"]] = field(default_factory=list)
    upper60: Optional[Tuple[Tuple[str, float], Tuple[str, float]]] = None
    lower60: Optional[Tuple[Tuple[str, float], Tuple[str, float]]] = None


@dataclass
class Pivot:
    idx: int
    date_str: str
    price: float
    kind: str  # 'H' or 'L'

    @property
    def index(self) -> int:
        return int(self.idx)


@dataclass
class WaveLegReport:
    wave_name: str
    start_piv: Pivot
    end_piv: Pivot
    sub_waves: List[Tuple[str, Pivot]]
    ratio_note: str
    structure_note: str

    @property
    def label(self) -> str:
        return self.wave_name

    @property
    def note(self) -> str:
        return self.structure_note


@dataclass
class WaveAnalysisResult:
    mode: str
    title_badge: str
    confidence_note: str
    anchor_start: Optional[Pivot] = None
    major_pivots: List[Tuple[str, Pivot]] = field(default_factory=list)
    active_sub_pivots: List[Tuple[str, Pivot]] = field(default_factory=list)
    all_leg_reports: List[WaveLegReport] = field(default_factory=list)
    fib_levels: Dict[str, float] = field(default_factory=dict)
    targets: Dict[str, float] = field(default_factory=dict)
    invalidation_price: Optional[float] = None
    vol_zone: Optional[Tuple[str, float, float]] = None
    swing_pivots: List[Pivot] = field(default_factory=list)
    chart_summary_lines: List[str] = field(default_factory=list)
    detailed_report_text: str = ""
    engine_version: str = ENGINE_VERSION
    stage_lines: List[str] = field(default_factory=list)
    flip_lines: List[str] = field(default_factory=list)
    anchor_note: str = ""
    alternation_note: str = ""
    wave4_state: Optional[Wave4State] = None
    main_force: Optional[MainForceReadout] = None
    disposition: Optional[DispositionInfo] = None
    pattern: Optional[Any] = None  # wave_plan_v7.PatternTag
    plan: Optional[Any] = None  # wave_plan_v7.HoldingPlan
    defense_level: Optional[Tuple[float, str]] = None
    conf60_conflict: bool = False
    conf60_conflict_bull: bool = False
    conf60_conflict_bear: bool = False
    mtf_60_dir: str = ""
    w5_divergence_warn: str = ""
    bars60: List[Dict[str, Any]] = field(default_factory=list)
    layer: int = 0
    zz60: List[Dict[str, Any]] = field(default_factory=list)
    zz60_used: List[Dict[str, Any]] = field(default_factory=list)
    bottom_prior: str = ""
    chart_pattern: Optional[Any] = None  # chart_patterns.ChartPattern
    intent: Optional[Any] = None  # main_force_intent.IntentReadout
    dual_scenario: Optional[Any] = None  # dual_scenario.DualScenarioPlan
    reached_marks: Dict[float, str] = field(default_factory=dict)
    face: Dict[str, Any] = field(default_factory=dict)
    tape_note: str = ""
    c_wave_note: str = ""
    extended: bool = False
    trailing_stop: float = 0.0
    wave_rule_tags: List[str] = field(default_factory=list)
    big_mid_small_w1_sub4_zone: Optional[Dict[str, Any]] = None
    is_reference: bool = False

    @property
    def vol_support_price(self) -> Optional[float]:
        """近 60 日最大量 K 棒的低點（只供顯示；FALLBACK_VPA 本身就是量區箱，不另標）。"""
        if not self.vol_zone or self.mode == "FALLBACK_VPA":
            return None
        return float(self.vol_zone[1])

    @property
    def vol_support_date(self) -> str:
        return str(self.vol_zone[0]) if self.vol_support_price is not None else ""

    @property
    def active(self):
        """當前現況腿。圖的未來軸與放大鏡都讀這一段，不另找一套。"""
        for leg in reversed(self.all_leg_reports or []):
            if "現況" in str(getattr(leg, "wave_name", "") or ""):
                return leg
        return None


def _rp(v: float) -> float:
    """價位存值：50 元以下留兩位（0.05 跳動），其餘一位。興櫃與指數鎖兩位。"""
    x = float(v)
    if _px_digits.get() == 2 or _index_px.get():
        return round(x, 2)
    return round(x, 2) if abs(x) < 50 else round(x, 1)


def is_bearish_marubozu(body: float, body_ratio: float, close_pos: float, chg: float) -> bool:
    """實體長黑空方主導。圖表、徽章、持股週期、六大判別共用這一個布林。

    聯集：實體夠長且收在K棒下緣，或重挫長黑。
    """
    if float(body) >= 0:
        return False
    classic = float(body_ratio) >= 0.65 and float(close_pos) <= 0.25
    smash = float(chg) <= -0.07 and float(body_ratio) >= 0.60 and float(close_pos) <= 0.30
    return classic or smash


def fmt_px(v: float) -> str:
    """台股價位顯示：50 元以下保留 0.05 跳動（25.15 不得寫成 25.1）；其餘一位小數。

    興櫃整圖鎖兩位：呼叫端設 `_px_digits` 後，右上、副列、右軸、說明不再混 1 位與 2 位。
    """
    x = float(v)
    if _px_digits.get() == 2:
        return f"{x:.2f}"
    if abs(x) < 50:
        t = f"{x:.2f}"
        return t[:-1] if t.endswith("0") else t
    return f"{x:.1f}"


def fmt_close(v: float) -> str:
    """官方收盤原值：落在跳動上同 fmt_px；興櫃收盤＝官方均價（如 310.05）不准被跳動四捨五入。"""
    s = fmt_px(v)
    return s if abs(float(s) - float(v)) < 1e-6 else f"{float(v):.2f}"


def _normalize_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])
    out = df.copy()
    if "date" not in out.columns and "Date" not in out.columns:
        out = out.reset_index()
    col_map = {}
    for c in out.columns:
        cl = str(c).lower()
        if cl in ("date", "datetime", "trade_date", "index"):
            col_map[c] = "date"
        elif cl in ("open", "high", "low", "close"):
            col_map[c] = cl
        elif cl in ("volume", "vol", "capacity"):
            col_map[c] = "volume"
    out = out.rename(columns=col_map).reset_index(drop=True)
    for c in ("open", "high", "low", "close", "volume"):
        if c in out.columns:
            out[c] = pd.to_numeric(out[c], errors="coerce")
    need = [c for c in ("high", "low", "close") if c in out.columns]
    if need:
        out = out.dropna(subset=need)
    out = out.reset_index(drop=True)
    if "open" not in out.columns and "close" in out.columns:
        out["open"] = out["close"]
    if "volume" not in out.columns:
        out["volume"] = 0.0
    else:
        out["volume"] = out["volume"].fillna(0.0)
    return out


def ohlcv_from_rows(rows: Sequence[Any]) -> pd.DataFrame:
    if rows is None:
        return _normalize_ohlcv(pd.DataFrame())
    if isinstance(rows, pd.DataFrame):
        return _normalize_ohlcv(rows)
    records: List[Dict[str, Any]] = []
    for r in rows:
        if isinstance(r, dict):
            records.append(dict(r))
    return _normalize_ohlcv(pd.DataFrame(records))


def _ensure_cjk_font(font_path: Optional[str] = None) -> None:
    candidates = [
        font_path,
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    ]
    for path in candidates:
        if path and os.path.exists(path):
            try:
                fm.fontManager.addfont(path)
                prop = fm.FontProperties(fname=path)
                plt.rcParams["font.family"] = prop.get_name()
            except Exception:
                plt.rcParams["font.sans-serif"] = ["Noto Sans CJK TC", "DejaVu Sans"]
            break
    else:
        # 沒已知檔路徑（macOS／Windows／其他映像）：改用系統已註冊的中文字型名
        names = (
            "Noto Sans CJK TC", "Noto Sans TC", "WenQuanYi Zen Hei",
            "PingFang TC", "Microsoft JhengHei", "Heiti TC",
        )
        have = {f.name for f in fm.fontManager.ttflist}
        for nm in names:
            if nm in have:
                plt.rcParams["font.family"] = "sans-serif"
                plt.rcParams["font.sans-serif"] = [nm, "DejaVu Sans"]
                break
    plt.rcParams["axes.unicode_minus"] = False


def _compute_atr(df: pd.DataFrame, period: int = 14) -> np.ndarray:
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    prev_close = df["close"].astype(float).shift(1)
    tr = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)
    return tr.rolling(period, min_periods=1).mean().values


def extract_adaptive_zigzag(
    df: pd.DataFrame, pct_thresh: float = 0.14, atr_mult: float = 1.4, start_idx: int = 0
) -> List[Pivot]:
    highs = df["high"].astype(float).values
    lows = df["low"].astype(float).values
    closes = df["close"].astype(float).values
    atr = _compute_atr(df, 14)
    dates = pd.to_datetime(df["date"]).dt.strftime("%m/%d").values
    n = len(df)
    if n - start_idx < 4:
        return []

    pivots: List[Pivot] = []
    scan_end = min(start_idx + 8, n)
    init_hi = start_idx + int(np.argmax(highs[start_idx:scan_end]))
    init_lo = start_idx + int(np.argmin(lows[start_idx:scan_end]))
    if init_lo <= init_hi:
        trend = 1
        last_idx, last_price = init_lo, float(lows[init_lo])
        pivots.append(Pivot(last_idx, str(dates[last_idx]), last_price, "L"))
    else:
        trend = -1
        last_idx, last_price = init_hi, float(highs[init_hi])
        pivots.append(Pivot(last_idx, str(dates[last_idx]), last_price, "H"))

    for i in range(last_idx + 1, n):
        dyn_thresh = max(pct_thresh, (float(atr[i]) * atr_mult) / max(float(closes[i]), 1e-6))
        if trend == 1:
            if highs[i] > last_price:
                last_idx, last_price = i, float(highs[i])
                if pivots[-1].kind == "H":
                    pivots[-1] = Pivot(last_idx, str(dates[last_idx]), last_price, "H")
                else:
                    pivots.append(Pivot(last_idx, str(dates[last_idx]), last_price, "H"))
            elif (last_price - lows[i]) / max(last_price, 1e-6) >= dyn_thresh:
                if pivots[-1].kind == "L":
                    pivots.append(Pivot(last_idx, str(dates[last_idx]), last_price, "H"))
                trend = -1
                last_idx, last_price = i, float(lows[i])
                pivots.append(Pivot(last_idx, str(dates[last_idx]), last_price, "L"))
        else:
            if lows[i] < last_price:
                last_idx, last_price = i, float(lows[i])
                if pivots[-1].kind == "L":
                    pivots[-1] = Pivot(last_idx, str(dates[last_idx]), last_price, "L")
                else:
                    pivots.append(Pivot(last_idx, str(dates[last_idx]), last_price, "L"))
            elif (highs[i] - last_price) / max(last_price, 1e-6) >= dyn_thresh:
                if pivots[-1].kind == "H":
                    pivots.append(Pivot(last_idx, str(dates[last_idx]), last_price, "L"))
                trend = 1
                last_idx, last_price = i, float(highs[i])
                pivots.append(Pivot(last_idx, str(dates[last_idx]), last_price, "H"))

    cleaned: List[Pivot] = []
    for p in pivots:
        if not cleaned or cleaned[-1].kind != p.kind:
            cleaned.append(p)
        elif (p.kind == "H" and p.price > cleaned[-1].price) or (
            p.kind == "L" and p.price < cleaned[-1].price
        ):
            cleaned[-1] = p
    return cleaned


def _shallow_correction(depth: float, prior_leg: float) -> bool:
    """只收斂相對前一段偏淺的中繼修正，深回檔（第2／第4浪候選）保留。"""
    if prior_leg <= 0:
        return depth <= 0
    return depth < 0.382 * prior_leg


def collapse_composite_corrections(pivots: List[Pivot]) -> List[Pivot]:
    """將修正浪內部的 A-B-C 收斂為單一轉折。

    深回檔不併（否則整段多頭會被收成一個高點）。
    趨勢已再破前高／前低的淺層 B 波才合併。
    """
    pts = list(pivots)
    changed = True
    while changed:
        changed = False
        i = 0
        while i <= len(pts) - 4:
            p0, p1, p2, p3 = pts[i], pts[i + 1], pts[i + 2], pts[i + 3]
            nxt = pts[i + 4] if i + 4 < len(pts) else None
            if (
                p0.kind == "H"
                and p1.kind == "L"
                and p2.kind == "H"
                and p3.kind == "L"
                and p2.price < p0.price
            ):
                prev_ok = True
                prior = p0.price * 0.5
                if i >= 1 and pts[i - 1].kind == "L":
                    if min(p1.price, p3.price) <= pts[i - 1].price:
                        prev_ok = False
                    prior = max(p0.price - pts[i - 1].price, 1e-6)
                depth = p0.price - min(p1.price, p3.price)
                resumed = nxt is not None and nxt.kind == "H" and nxt.price > p0.price
                if prev_ok and (resumed or _shallow_correction(depth, prior)):
                    chosen_low = p3 if p3.price <= p1.price else p1
                    pts = pts[: i + 1] + [chosen_low] + pts[i + 4 :]
                    changed = True
                    break
            if (
                p0.kind == "L"
                and p1.kind == "H"
                and p2.kind == "L"
                and p3.kind == "H"
                and p2.price > p0.price
            ):
                prev_ok = True
                prior = p0.price * 0.5
                if i >= 1 and pts[i - 1].kind == "H":
                    if max(p1.price, p3.price) >= pts[i - 1].price:
                        prev_ok = False
                    prior = max(pts[i - 1].price - p0.price, 1e-6)
                depth = max(p1.price, p3.price) - p0.price
                resumed = nxt is not None and nxt.kind == "L" and nxt.price < p0.price
                if prev_ok and (resumed or _shallow_correction(depth, prior)):
                    chosen_high = p3 if p3.price >= p1.price else p1
                    pts = pts[: i + 1] + [chosen_high] + pts[i + 4 :]
                    changed = True
                    break
            i += 1

    if len(pts) >= 5 and pts[-3].kind == "H" and pts[-2].kind == "L" and pts[-1].kind == "H":
        if pts[-1].price < pts[-3].price:
            pts = pts[:-1]
    if len(pts) >= 5 and pts[-3].kind == "L" and pts[-2].kind == "H" and pts[-1].kind == "L":
        if pts[-1].price > pts[-3].price:
            pts = pts[:-1]
    return pts


def _reduce_pivots_to_target(pivots: List[Pivot], target_points: int) -> List[Pivot]:
    pts = list(pivots)
    while len(pts) > target_points and len(pts) >= 4:
        min_span = float("inf")
        remove_idx = -1
        for i in range(1, len(pts) - 2):
            span = abs(pts[i + 1].price - pts[i].price)
            if span < min_span:
                min_span = span
                remove_idx = i
        if remove_idx == -1:
            break
        del pts[remove_idx : remove_idx + 2]
    return pts


def decompose_impulse_subwaves(
    df: pd.DataFrame, p_start: Pivot, p_end: Pivot, wave_prefix: str, bull: bool = True
) -> Tuple[List[Tuple[str, Pivot]], str]:
    bars = p_end.idx - p_start.idx
    if bars < 4:
        return [], ("單邊急拉推動（呈延伸直線浪）" if bull else "單邊急殺推動（呈延伸直線浪）")

    sub_df = df.iloc[p_start.idx : p_end.idx + 1].copy().reset_index(drop=True)
    micro = extract_adaptive_zigzag(sub_df, pct_thresh=0.025, atr_mult=0.50)
    mapped: List[Pivot] = [p_start]
    for m in micro:
        g_idx = p_start.idx + m.idx
        if p_start.idx < g_idx < p_end.idx:
            if mapped[-1].kind != m.kind:
                mapped.append(Pivot(g_idx, m.date_str, m.price, m.kind))
            elif (m.kind == "H" and m.price > mapped[-1].price) or (
                m.kind == "L" and m.price < mapped[-1].price
            ):
                mapped[-1] = Pivot(g_idx, m.date_str, m.price, m.kind)

    end_kind = "H" if bull else "L"
    exp_6 = ["L", "H", "L", "H", "L", "H"] if bull else ["H", "L", "H", "L", "H", "L"]
    exp_4 = ["L", "H", "L", "H"] if bull else ["H", "L", "H", "L"]

    if mapped[-1].kind == end_kind:
        mapped[-1] = p_end
    else:
        mapped.append(p_end)

    if len(mapped) >= 6:
        pts6 = _reduce_pivots_to_target(mapped, 6)
        if len(pts6) == 6 and [p.kind for p in pts6] == exp_6:
            labels = [
                f"{wave_prefix}-i",
                f"{wave_prefix}-ii",
                f"{wave_prefix}-iii",
                f"{wave_prefix}-iv",
                f"{wave_prefix}-v",
            ]
            labeled = list(zip(labels, pts6[1:]))
            head = "五細微推進" if bull else "五細微下殺"
            desc = (
                f"{head}：{labeled[0][0]}({fmt_px(labeled[0][1].price)}) → "
                f"{labeled[1][0]}({fmt_px(labeled[1][1].price)}) → "
                f"{labeled[2][0]}({fmt_px(labeled[2][1].price)}) → "
                f"{labeled[3][0]}({fmt_px(labeled[3][1].price)}) → "
                f"{labeled[4][0]}({fmt_px(labeled[4][1].price)})"
            )
            return labeled, desc

    if len(mapped) == 4 and [p.kind for p in mapped] == exp_4:
        labels = [f"{wave_prefix}-i", f"{wave_prefix}-ii", f"{wave_prefix}-iii(延伸)"]
        labeled = list(zip(labels, mapped[1:]))
        desc = (
            f"三段延伸推進：{labeled[0][0]}({fmt_px(labeled[0][1].price)}) → "
            f"{labeled[1][0]}({fmt_px(labeled[1][1].price)}) → "
            f"{labeled[2][0]}({fmt_px(labeled[2][1].price)})"
        )
        return labeled, desc

    return [], ("單邊急拉推動（延伸直線浪，內部回檔極淺）" if bull else "單邊急殺推動（延伸直線浪，反彈極淺）")


def decompose_corrective_subwaves(
    df: pd.DataFrame,
    p_start: Pivot,
    p_end: Optional[Pivot],
    wave_prefix: str,
    bull_trend: bool = True,
) -> Tuple[List[Tuple[str, Pivot]], str]:
    n = len(df)
    end_idx = p_end.idx if p_end is not None else n - 1
    if end_idx - p_start.idx < 2:
        return [], "修正剛啟動，尚待觀察首波折返"

    sub_df = df.iloc[p_start.idx : end_idx + 1].copy().reset_index(drop=True)
    micro = extract_adaptive_zigzag(sub_df, pct_thresh=0.10, atr_mult=1.35)

    mapped: List[Pivot] = [p_start]
    for m in micro:
        g_idx = p_start.idx + m.idx
        if p_start.idx < g_idx <= end_idx:
            if mapped[-1].kind != m.kind:
                mapped.append(Pivot(g_idx, m.date_str, m.price, m.kind))
            elif (m.kind == "H" and m.price > mapped[-1].price) or (
                m.kind == "L" and m.price < mapped[-1].price
            ):
                mapped[-1] = Pivot(g_idx, m.date_str, m.price, m.kind)

    target_kind = "L" if bull_trend else "H"
    if p_end is not None and mapped[-1].idx != p_end.idx:
        if mapped[-1].kind == target_kind:
            if (bull_trend and p_end.price <= mapped[-1].price) or (
                not bull_trend and p_end.price >= mapped[-1].price
            ):
                mapped[-1] = p_end
        else:
            mapped.append(p_end)

    exp_4 = ["H", "L", "H", "L"] if bull_trend else ["L", "H", "L", "H"]
    if len(mapped) >= 4:
        pts4 = _reduce_pivots_to_target(mapped, 4)
        if len(pts4) == 4 and [p.kind for p in pts4] == exp_4:
            pa, pb, pc = pts4[1], pts4[2], pts4[3]
            is_truncated = (pc.price > pa.price) if bull_trend else (pc.price < pa.price)
            c_tag = f"{wave_prefix}-c(失敗C)" if is_truncated else f"{wave_prefix}-c"
            labeled = [(f"{wave_prefix}-a", pa), (f"{wave_prefix}-b", pb), (c_tag, pc)]
            if bull_trend:
                style = (
                    "平台型／失敗 C 浪（守穩 a 低點，籌碼惜售）"
                    if is_truncated
                    else "標準 A-B-C 鋸齒修正"
                )
            else:
                style = (
                    "弱勢反彈失敗 C 浪（未過 a 高點）"
                    if is_truncated
                    else "標準 A-B-C 反彈修正"
                )
            desc = (
                f"{style}：{wave_prefix}-a({fmt_px(pa.price)}) → "
                f"{wave_prefix}-b({fmt_px(pb.price)}) → {wave_prefix}-c({fmt_px(pc.price)})"
            )
            return labeled, desc

    if len(mapped) >= 2 and mapped[1].kind == target_kind:
        pa = mapped[1]
        labeled = [(f"{wave_prefix}-a", pa)]
        opp_kind = "H" if bull_trend else "L"
        if len(mapped) >= 3 and mapped[2].kind == opp_kind:
            pb = mapped[2]
            labeled.append((f"{wave_prefix}-b", pb))
            return (
                labeled,
                f"走完 {wave_prefix}-a({fmt_px(pa.price)}) 與 {wave_prefix}-b({fmt_px(pb.price)})，觀察 {wave_prefix}-c",
            )
        return labeled, f"單波折返 {wave_prefix}-a({fmt_px(pa.price)})"

    return [], "橫向整理結構"


def _compute_vol_zone(df: pd.DataFrame, lookback: int = 60) -> Optional[Tuple[str, float, float]]:
    if "volume" not in df.columns or len(df) == 0:
        return None
    win = df.tail(min(lookback, len(df)))
    if float(win["volume"].sum() or 0) <= 0:
        return None
    max_idx = int(win["volume"].idxmax())
    d_str = pd.to_datetime(df["date"]).dt.strftime("%m/%d").iloc[max_idx]
    return str(d_str), float(df["low"].iloc[max_idx]), float(df["high"].iloc[max_idx])


@lru_cache(maxsize=8192)
def _ymd8_s(s: str) -> str:
    try:
        return pd.to_datetime(s).strftime("%Y%m%d")
    except Exception:
        return "".join(ch for ch in s if ch.isdigit())[:8]


def _ymd8(v: Any) -> str:
    return _ymd8_s(str(v))


def _disp_live(disp: Optional[DispositionInfo]) -> bool:
    return bool(disp is not None and disp.is_disposition and disp.start_ymd and disp.end_ymd)


def disposition_stage_lines(disp: Optional[DispositionInfo]) -> List[str]:
    """「處置狀態：」說明行（依插入順序；處置中那行最後插、排最前）。"""
    out: List[str] = []
    if disp is not None and disp.post_tag:
        out.append(f"處置狀態：{disp.post_tag}（{disp.period_str} 處置已結束；放量屬常態，以收盤＋實體判讀）")
    if _disp_live(disp):
        out.append(f"處置狀態：{disp.tag}（{disp.measure or '處置'}；量能改比處置期均量，不以量縮判弱）")
    return out


def _in_disp_window(df: pd.DataFrame, i: int, disp: Optional[DispositionInfo]) -> bool:
    if not _disp_live(disp) or not (0 <= i < len(df)):
        return False
    return disp.start_ymd <= _ymd8(df["date"].iloc[i]) <= disp.end_ymd


def naked_k_features(df: pd.DataFrame, i: int = -1) -> Dict[str, float]:
    """單根裸K：實體比、上下影比、跳空％、收盤位置（0＝收最低、1＝收最高）。"""
    n = len(df)
    i = i if i >= 0 else n + i
    o, h, lo, c = (float(df[k].iloc[i]) for k in ("open", "high", "low", "close"))
    h = max(h, o, c)
    lo = min(lo, o, c)
    rng = max(h - lo, 1e-6)
    prev_c = float(df["close"].iloc[i - 1]) if i >= 1 else o
    return {
        "body": c - o,
        "body_ratio": abs(c - o) / rng,
        "upper_wick": (h - max(o, c)) / rng,
        "lower_wick": (min(o, c) - lo) / rng,
        "gap_pct": (o - prev_c) / max(prev_c, 1e-6) * 100.0,
        "close_pos": (c - lo) / rng,
    }


def _w5_targets(
    w4: float, p0: float, p3: float, w1_len: float, w3_len: float, bull: bool = True
) -> List[Tuple[str, float, str, str]]:
    """第 5 浪目標 (key, 價, 短名, 說明)，由近到遠。

    以 W1 幅度推算若沒越過 (3)，改用 (0)→(3) 總幅度 0.382／0.618；仍沒越過的濾掉。
    (3) 不可最短：W3 短於 W1 時 W5 以 W3 長度封頂。
    """
    sign = 1.0 if bull else -1.0
    cap = 0.999 * w3_len if w3_len < w1_len else float("inf")

    def _px(dist: float) -> float:
        raw = w4 + sign * dist
        if raw <= 0:
            return 0.0
        from wave_price_basis import round_tw_tick

        return round_tw_tick(raw)

    def _beyond(v: float) -> bool:
        return v > p3 + 1e-6 if bull else v < p3 - 1e-6

    out = [
        ("W5_0.618x", _px(min(0.618 * w1_len, cap)), "0.618倍", "標準滿足區（0.618 × W1）"),
        ("W5_1.00x", _px(min(1.000 * w1_len, cap)), "等浪", "等浪延伸區（1.000 × W1）"),
    ]
    if not all(_beyond(v) for _, v, _, _ in out):
        span = abs(p3 - p0)
        out = [
            ("W5_0.382×(0→3)", _px(min(0.382 * span, cap)), "0.382×(0→3)",
             "延伸區（0.382 × (0)→(3) 總幅度；W1 推算未越前高）"),
            ("W5_0.618×(0→3)", _px(min(0.618 * span, cap)), "0.618×(0→3)",
             "延伸區（0.618 × (0)→(3) 總幅度；W1 推算未越前高）"),
        ]
    # 由近到遠。W3 封頂讓 0.618x 與 1.00x 落到同一價時，保留較遠理論鍵，
    # 避免價格去重把 W5_1.00x（或 0.618×(0→3)）吃掉。
    _collapse_rank = {
        "W5_1.00x": 0,
        "W5_0.618x": 1,
        "W5_0.618×(0→3)": 0,
        "W5_0.382×(0→3)": 1,
    }
    seen: set = set()
    kept = []
    ordered = sorted(
        out,
        key=lambda r: (r[1] if bull else -r[1], _collapse_rank.get(r[0], 9)),
    )
    for row in ordered:
        if row[1] > 0 and _beyond(row[1]) and row[1] not in seen:
            seen.add(row[1])
            kept.append(row)
    return kept


INDEX_OVERLAP_TOL = 0.03
STOCK_OVERLAP_TOL = 0.10
CHANNEL_SLOPE_MIN_RATIO = 0.5
W4_BAND_MAX_RETRACE = 0.618
BEAR_STOP_REBOUND_MIN = 0.85
SEVEN_STALL_RATIO = 2.0
EQUAL_IMPULSE_TOL = 0.06
BEAR_RAIL_HINT = "剛過下降軌＝進入震盪安全期・剛過軌禁追高"
BEAR_COVER_BARS = 30
W3_INTERNAL_RETRACE_MAX = 0.618


def overlap_tolerance(is_index: bool) -> float:
    """黃培碩有效重疊門檻：指數 1-4 重疊容忍 3%，個股 10%。"""
    return INDEX_OVERLAP_TOL if is_index else STOCK_OVERLAP_TOL


def effective_overlap_ok(
    w1_top: float,
    w4_low: float,
    *,
    last_close: float,
    is_index: bool,
    p0: Optional[Tuple[int, float]] = None,
    p2: Optional[Tuple[int, float]] = None,
    w4: Optional[Tuple[int, float]] = None,
) -> bool:
    """同級數 1-4 不重疊閘。未重疊直接過；重疊時須深度在容忍內、收盤仍在 W1 頂上，
    且 2-4 軌斜率未比 0-2 軌明顯變緩、W4 未跌破 0-2 軌延伸線，才算非有效重疊。"""
    if w1_top <= 0:
        return False
    if w4_low > w1_top:
        return True
    if (w1_top - w4_low) / w1_top > overlap_tolerance(is_index) + 1e-12 or last_close <= w1_top:
        return False
    if p0 is None or p2 is None or w4 is None or p2[0] <= p0[0] or w4[0] <= p2[0]:
        return False
    s02 = (p2[1] - p0[1]) / (p2[0] - p0[0])
    s24 = (w4[1] - p2[1]) / (w4[0] - p2[0])
    if s02 <= 0 or s24 < CHANNEL_SLOPE_MIN_RATIO * s02:
        return False
    return w4[1] >= p2[1] + s02 * (w4[0] - p2[0]) - 1e-9


def _impulse_rel_diff(a: float, b: float) -> float:
    m = max(float(a), float(b))
    return abs(float(a) - float(b)) / m if m > 0 else 0.0


def impulse_leg_tag(w1: float, w3: float, w5: Optional[float] = None, *, w5_pierced: bool = False) -> Optional[str]:
    """鐵律二衍生結構。W3 比 W1、W5 都短＝兩長夾一短（改判第 3 浪擴延）；
    W1 > W3 且 W5 未過 W3 長度＝大中小（W5 以 W3 封頂）。
    相鄰主推浪幅度差 ≤ 6% 視為等長，不誤觸大中小或兩長夾一短。"""
    if w1 <= 0 or w3 <= 0:
        return None
    if w3 >= w1 or _impulse_rel_diff(w1, w3) <= EQUAL_IMPULSE_TOL:
        return None
    w5_clearly_longer = w5_pierced or (
        w5 is not None and w5 > w3 and _impulse_rel_diff(w5, w3) > EQUAL_IMPULSE_TOL
    )
    if w5_clearly_longer:
        return "two_long_one_short_ext"
    return "big_mid_small"


def seven_segment_tag(
    points: Sequence[Tuple[int, float]], *, last_idx: int, last_close: float,
) -> Optional[str]:
    """多頭交替轉折 L0 H1 L2 H3 L4 H5 L6 H7 走完 7 段、尚無第 8 個轉折時標 wave_7_pending_9。
    收盤跌破 L4-L6 上升軌延伸線，或 H7 之後整理比 H5→L6 整理久兩倍，作廢第 9 段預期。"""
    if len(points) != 8:
        return None
    lows = [points[k] for k in (0, 2, 4, 6)]
    highs = [points[k] for k in (1, 3, 5, 7)]
    if not all(a[1] < b[1] for a, b in zip(lows, lows[1:])) or not all(a[1] < b[1] for a, b in zip(highs, highs[1:])):
        return None
    if not all(lo[1] < hi[1] for lo, hi in zip(lows, highs)):
        return None
    (i4, l4), (i6, l6) = points[4], points[6]
    rail = l6 + (l6 - l4) / max(i6 - i4, 1) * (last_idx - i6)
    stall = last_idx - points[7][0]
    prev_corr = max(points[6][0] - points[5][0], 1)
    if last_close < rail or stall > SEVEN_STALL_RATIO * prev_corr:
        return "wave_9_invalidated"
    return "wave_7_pending_9"


def bear_five_stop_unconfirmed(
    points: Sequence[Tuple[int, float]], *, last_idx: int, last_close: float, rebound_high: float,
) -> Optional[str]:
    """空方五小波止跌三防線。H0 L1 H2 L3 H4 L5 依序走低時，須同時站回 L1、
    自 L5 反彈逾 H4→L5 跌段 0.85、收盤越過 H2-H4 下降軌，才算止跌；缺一即 bear_15m_unconfirmed_085。"""
    if len(points) < 6:
        return None
    seq = list(points[-6:])
    h0, l1, h2, l3, h4, l5 = seq
    if not (h0[1] > h2[1] > h4[1] and l1[1] > l3[1] > l5[1] and h0[1] > l1[1] and h4[1] > l5[1]):
        return None
    leg = h4[1] - l5[1]
    rail = h4[1] + (h4[1] - h2[1]) / max(h4[0] - h2[0], 1) * (last_idx - h4[0])
    stopped = (
        last_close > l1[1]
        and leg > 0 and (rebound_high - l5[1]) >= BEAR_STOP_REBOUND_MIN * leg
        and last_close > rail
    )
    return None if stopped else "bear_15m_unconfirmed_085"


def bear_desc_rail_hint(
    points: Sequence[Tuple[int, float]], *, last_idx: int, last_close: float, rebound_high: float,
) -> Optional[str]:
    """剛過下降軌＝進入震盪安全期・剛過軌禁追高；不宣 V 轉直上。
    既有 bear_five_stop_unconfirmed 簽名與回傳值不變。"""
    if len(points) < 6:
        return None
    seq = list(points[-6:])
    h0, l1, h2, l3, h4, l5 = seq
    if not (h0[1] > h2[1] > h4[1] and l1[1] > l3[1] > l5[1] and h0[1] > l1[1] and h4[1] > l5[1]):
        return None
    rail = h4[1] + (h4[1] - h2[1]) / max(h4[0] - h2[0], 1) * (last_idx - h4[0])
    if last_close > rail:
        return BEAR_RAIL_HINT
    return None


def _key_support(df: pd.DataFrame, levels: Any) -> Tuple[float, str]:
    """前一根收盤之下最近的下檔防守位（第4浪回測／失效線／前 5 日低）；只收防守位，不收目標價。"""
    prev_c = float(df["close"].iloc[-2])
    items = list(levels.items()) if isinstance(levels, dict) else [("關鍵支撐", v) for v in (levels or [])]
    cands = [(float(v), str(k)) for k, v in items if v and 0 < float(v) < prev_c]
    if not cands:
        return float(df["low"].iloc[-6:-1].min()), "前5日低"
    v, name = max(cands, key=lambda t: t[0])
    name = name.replace("壓力", "").replace("  ", " ").strip()
    return v, f"{name}支撐" if "支撐" not in name and "低" not in name else name


def _red_k_word(df: pd.DataFrame) -> str:
    """實體紅K但收盤低於昨收＝開低收紅K，避免和負漲跌幅打架。"""
    c, o = float(df["close"].iloc[-1]), float(df["open"].iloc[-1])
    prev_c = float(df["close"].iloc[-2]) if len(df) >= 2 else o
    if c < o:
        return "收黑"
    return "開低收紅K" if c < prev_c else "收紅"


def _breakout_reject_readout(
    df: pd.DataFrame, feat: Dict[str, float], open_is_ref: bool = False
) -> Optional[MainForceReadout]:
    """當日過前高又留上影、收盤沒站穩：用今天的事實，不沿用舊洗盤句。"""
    if open_is_ref:
        return None
    highs = df["high"].astype(float).values
    closes = df["close"].astype(float).values
    if len(highs) < 8:
        return None
    prior = float(highs[-21:-1].max()) if len(highs) > 21 else float(highs[:-1].max())
    hi = float(highs[-1])
    c = float(closes[-1])
    if prior <= 0 or hi <= prior * 1.005:
        return None
    if float(feat.get("upper_wick") or 0) < 0.22:
        return None
    if c >= prior:
        return None
    return MainForceReadout(
        "突破前高留上影遇壓",
        f"今高 {fmt_px(hi)} 過前高 {fmt_px(prior)}，收 {fmt_px(c)} 未站穩，屬突破遇壓震盪",
        "bearish_warn",
    )


def analyze_main_force_and_naked_k(
    df: pd.DataFrame,
    disp: Optional[DispositionInfo] = None,
    support_levels: Optional[Sequence[float]] = None,
    open_is_ref: bool = False,
) -> MainForceReadout:
    """主力心態 × 成交量 × 裸K（最新一根＋近 3 根）。處置期量能改比處置期自身均量／處置前均量。

    出關後 1～3 個交易日：恢復逐筆撮合放量屬常態，不以量判出貨，只看收盤＋實體。
    """
    df = _normalize_ohlcv(df)
    if len(df) < 6:
        return MainForceReadout("資料不足", "日K不足 6 根，不判主力心態", "neutral")
    vols = df["volume"].astype(float).values
    closes = df["close"].astype(float).values
    f = naked_k_features(df, -1)
    post = int(getattr(disp, "post_disposition_days", 0) or 0) if disp is not None else 0
    if 1 <= post <= 3:
        prev5_post = float(vols[-6:-1].mean()) if len(vols) >= 6 else 0.0
        vr_post = float(vols[-1]) / prev5_post if prev5_post else 0.0
        if (
            f["upper_wick"] >= 0.45
            and f["upper_wick"] >= 1.6 * max(f["lower_wick"], 0.01)
            and f["close_pos"] <= 0.5
            and vr_post >= 1.3
        ):
            return MainForceReadout(
                "出關爆量長上影換手遇壓",
                f"出關第{post}日量 {vr_post:.2f} 倍、上影 {f['upper_wick'] * 100:.0f}%。原因：衝高留影收不上去，先降風險看收盤，防解禁獲利盤派發、勿盲目追高",
                "bearish_warn",
            )
        key, key_name = _key_support(df, support_levels or {})
        c = float(closes[-1])
        if f["body"] < 0 and f["body_ratio"] >= 0.55 and c < key:
            return MainForceReadout(
                "出關爆量倒貨警戒",
                f"出關第{post}日收長黑實體 {f['body_ratio'] * 100:.0f}% 且收破{key_name} {fmt_px(key)}，提防主力趁解禁出貨",
                "bearish_warn",
            )
        highs = df["high"].astype(float).values
        prev5 = float(vols[-6:-1].mean())
        surge_wick = (
            f["upper_wick"] >= 0.35
            and f["upper_wick"] >= 1.5 * f["lower_wick"]
            and prev5 > 0
            and float(vols[-1]) >= 1.5 * prev5
            and float(highs[-1]) >= float(highs[-6:-1].max())
        )
        thin_high = c >= float(highs[-21:-1].max()) * 0.995 and float(vols[-1]) < 0.8 * float(vols[-2])
        if surge_wick or thin_high:
            why = (
                f"衝高後爆量留長上影 {f['upper_wick'] * 100:.0f}%"
                if surge_wick
                else f"收 {fmt_px(c)} 創近 20 日高但量縮至前日 {float(vols[-1]) / max(float(vols[-2]), 1e-6):.1f} 倍"
            )
            return MainForceReadout(
                "出關派發警戒",
                f"出關第{post}日{why}，防解禁獲利盤派發、勿盲目追高",
                "bearish_warn",
            )
        rejected = _breakout_reject_readout(df, f, open_is_ref=open_is_ref)
        if rejected is not None:
            return rejected
        held = c >= key
        kept = f["body"] >= 0 or (f["lower_wick"] >= 0.35 and f["lower_wick"] > f["upper_wick"])
        why = (
            f"收盤 {fmt_px(c)} 守住{key_name} {fmt_px(key)}" if held else f"收盤 {fmt_px(c)} 暫在{key_name} {fmt_px(key)} 下但無長黑實體"
        )
        return MainForceReadout(
            "出關換手洗盤觀察",
            f"出關第{post}日恢復逐筆撮合放量震盪，{why}，屬換手洗盤（以收盤為準，不看盤中假跌破）",
            "bullish" if (kept and held) else "neutral",
        )
    from wave_core_guard import get_effective_volume

    live = "is_live" in df.columns and str(df["is_live"].iloc[-1]).lower() in {"true", "1"}
    vol_info = get_effective_volume(
        df, -1, disp_info=disp, is_live=live, market_type="興櫃" if open_is_ref else "TWSE",
    )
    # 不可比時把量比放在 1，放量門檻與縮量門檻都不成立。
    vol_ratio = float(vol_info["vr5"] or 0) if vol_info["vol_reliable"] else 1.0
    ratio_on = bool(vol_info["vol_reliable"])
    v = float(vol_info["effective_vol"] if vol_info["vol_reliable"] else vols[-1])
    feats3 = [naked_k_features(df, -k) for k in (1, 2, 3)]
    upper_run = sum(
        1 for x in feats3 if x["upper_wick"] >= 0.45 and x["upper_wick"] >= 2.0 * x["lower_wick"]
    )
    ma20 = float(pd.Series(closes).tail(20).mean())

    if _in_disp_window(df, len(df) - 1, disp):
        idx_in = [i for i in range(len(df) - 1) if _in_disp_window(df, i, disp)]
        base = vols[idx_in] if len(idx_in) >= 2 else vols[-6:-1]
        disp_avg = float(base.mean()) if len(base) else 0.0
        first = idx_in[0] if idx_in else len(df) - 1
        pre = vols[max(0, first - 20):first]
        pre_avg = float(pre.mean()) if len(pre) >= 5 else 0.0
        dvr = v / disp_avg if disp_avg > 0 else 0.0
        shrink = v / pre_avg if pre_avg > 0 else 0.0
        mins = f"{disp.match_interval_min}分盤" if disp.match_interval_min else "分盤"
        if dvr >= 1.6 and (f["body"] < 0 or f["upper_wick"] >= 0.45):
            return MainForceReadout(
                "處置爆量倒貨警戒",
                f"{mins}處置中量為處置期均量 {dvr:.1f} 倍且{'收黑' if f['body'] < 0 else '留長上影'}，防主力調節",
                "bearish_warn",
            )
        chg = (float(closes[-1]) / float(closes[-2]) - 1.0) * 100.0 if closes[-2] > 0 else 0.0
        if chg >= 3.0 and f["body"] > 0 and f["body_ratio"] >= 0.50 and f["upper_wick"] < 0.30:
            return MainForceReadout(
                "處置實體紅K表態",
                f"{mins}處置中漲 {chg:.2f}%、實體紅K佔 {f['body_ratio'] * 100:.0f}%（上影 {f['upper_wick'] * 100:.0f}%），"
                "分盤下仍有買盤表態",
                "bullish",
            )
        held = f["body"] >= 0 or (f["lower_wick"] >= 0.35 and f["lower_wick"] > f["upper_wick"])
        if held and (shrink == 0.0 or shrink <= 0.8):
            shrink_txt = f"量為處置前均量 {shrink * 100:.0f}%" if shrink else "量縮"
            return MainForceReadout(
                "處置縮量鎖碼",
                f"{mins}處置中{shrink_txt}，{_red_k_word(df) if f['body'] >= 0 else '長下影守住'}，籌碼未鬆",
                "bullish",
            )
        why = "裸K無明確表態"
        if chg >= 3.0 and f["body"] > 0:
            why = (
                f"漲 {chg:.2f}% 但實體僅 {f['body_ratio'] * 100:.0f}%、上影 {f['upper_wick'] * 100:.0f}%，"
                "未達實體紅K表態"
            )
        return MainForceReadout("處置盤整觀望", f"{mins}處置中量為處置期均量 {dvr:.1f} 倍，{why}", "neutral")

    if float(vols[-1]) <= 0:
        return MainForceReadout(
            "零成交・流動性凍結・量價不判",
            "無成交，不標漲跌、不判帶量、不寫無量反彈",
            "neutral",
        )
    prev_c = float(closes[-2]) if len(closes) > 1 else float(closes[-1])
    chg_px = (float(closes[-1]) - prev_c) / prev_c if prev_c else 0.0
    last_o = float(df["open"].iloc[-1])
    last_h = float(df["high"].iloc[-1])
    last_l = float(df["low"].iloc[-1])
    last_c = float(closes[-1])
    one_word = (last_h - last_l) <= max(last_c * 0.004, 0.05)
    locked_dn = (not open_is_ref) and chg_px <= -0.095 and last_c <= last_l * 1.004
    if locked_dn:
        if one_word:
            return MainForceReadout(
                "一字跌停鎖死・流動性凍結警示",
                f"收 {fmt_px(last_c)} 一字鎖死（量 {vol_ratio:.2f} 倍）。原因：全天無換手，防隔日跳空續殺",
                "bearish_warn",
            )
        return MainForceReadout(
            "收盤跌停鎖死",
            f"收盤跌停 {fmt_px(last_c)} 鎖死（量僅 {vol_ratio:.2f} 倍，原因：早盤遇壓殺停未打開，防隔日跳空續殺）",
            "bearish_warn",
        )
    if open_is_ref:
        # 興櫃開盤欄＝前日均價：實體／影線不判，也不寫長上影。
        if float(vols[-1]) < 1:
            return MainForceReadout(
                "零成交・流動性凍結・量價不判",
                "無成交，不標漲跌、不判帶量、不寫無量反彈",
                "neutral",
            )
        if float(vols[-1]) < 20:
            return MainForceReadout("興櫃量能不足", f"量 {float(vols[-1]):.0f} 張 < 20，不判帶量", "neutral")
        if f["body"] > 0 and vol_ratio < 0.6 and closes[-1] < ma20:
            return MainForceReadout(
                "量縮反彈", f"量僅 5 日均量 {vol_ratio * 100:.0f}% 的反彈、仍在 20 日均線下。原因：量能不足", "bearish_warn"
            )
        return MainForceReadout(
            "裸K中性整理", f"興櫃無官方開盤價、影線不判；量為 5 日均量 {vol_ratio:.1f} 倍", "neutral"
        )
    if is_bearish_marubozu(f["body"], f["body_ratio"], f["close_pos"], chg_px):
        return MainForceReadout(
            "實體長黑空方主導",
            f"實體 {f['body_ratio'] * 100:.0f}% 光腳長黑收低（量 {vol_ratio:.2f} 倍）。原因：空方主導，不當中性整理",
            "bearish_warn",
        )
    long_upper = (
        f["upper_wick"] >= 0.45
        and f["upper_wick"] >= 1.6 * max(f["lower_wick"], 0.01)
        and f["close_pos"] <= 0.45
    )
    if long_upper and ratio_on and vol_ratio >= 1.3:
        return MainForceReadout(
            "爆量長上影換手遇壓",
            f"量 {vol_ratio:.2f} 倍、上影 {f['upper_wick'] * 100:.0f}%。原因：衝高留影收不上去，先降風險看收盤",
            "bearish_warn",
        )
    if long_upper:
        return MainForceReadout(
            "長上影遇壓",
            f"上影 {f['upper_wick'] * 100:.0f}%、量 {vol_ratio:.1f} 倍。原因：衝高留影收不上去",
            "bearish_warn",
        )
    if ratio_on and vol_ratio >= 1.5 and f["body"] < 0 and f["body_ratio"] >= 0.55:
        return MainForceReadout(
            "帶量長黑",
            f"量 {vol_ratio:.1f} 倍收長黑。原因：空方主導",
            "bearish_warn",
        )
    if ratio_on and vol_ratio >= 1.3 and f["body"] > 0 and f["body_ratio"] >= 0.55:
        return MainForceReadout(
            "帶量裸K表態",
            f"量增 {vol_ratio:.1f} 倍、實體紅K佔 {f['body_ratio'] * 100:.0f}%，收在高檔 {f['close_pos'] * 100:.0f}%",
            "bullish",
        )
    if upper_run >= 2:
        tag = "長上影遇壓" if ratio_on and vol_ratio >= 0.8 else "無量反彈／上影線出貨"
        return MainForceReadout(tag, f"近 3 根有 {upper_run} 根長上影，上檔賣壓沉重。原因：衝高留影", "bearish_warn")
    if (
        f["lower_wick"] >= 0.45
        and f["lower_wick"] >= 2.0 * f["upper_wick"]
        and closes[-1] >= float(df["open"].iloc[-1]) * 0.99
    ):
        tag = "帶量裸K表態" if ratio_on and vol_ratio >= 1.3 else "裸K長下影承接"
        return MainForceReadout(tag, f"長下影佔 {f['lower_wick'] * 100:.0f}%（量 {vol_ratio:.1f} 倍），低檔有承接", "bullish")
    if ratio_on and f["body"] > 0 and vol_ratio < 0.6 and closes[-1] < ma20:
        return MainForceReadout(
            "無量反彈／上影線出貨", f"量僅 5 日均量 {vol_ratio * 100:.0f}% 的反彈、仍在 20 日均線下", "bearish_warn"
        )
    return MainForceReadout("裸K中性整理", f"量為 5 日均量 {vol_ratio:.1f} 倍，K 棒無明確表態", "neutral")


def extract_confirmed_subwaves(
    df: pd.DataFrame, p_start: Pivot, p_end: Pivot, prefix: str, kind: str, bull: bool = True
) -> Tuple[List[Tuple[str, Pivot]], str]:
    """只拆已走完的大浪：終點必須釘在大浪端點；K 棒不足或規則不合回 []，不畫未來細浪。"""
    if p_end.idx >= len(df) - 1 or p_end.idx - p_start.idx < 4:
        return [], "K 棒不足或尚未走完，不拆細浪"
    if kind == "impulse":
        subs, desc = decompose_impulse_subwaves(df, p_start, p_end, prefix, bull=bull)
    else:
        subs, desc = decompose_corrective_subwaves(df, p_start, p_end, prefix, bull_trend=bull)
        if len(subs) < 3:
            return [], "修正內部不足 a-b-c，不拆細浪"
    if not subs:
        return [], desc
    if subs[-1][1].idx != p_end.idx or abs(subs[-1][1].price - p_end.price) > 1e-6:
        return [], "細浪終點未釘在大浪端點，不拆細浪"
    seq = [p_start] + [p for _, p in subs]
    if any(b.idx <= a.idx for a, b in zip(seq, seq[1:])):
        return [], "細浪時間序不合，不拆細浪"
    if kind == "impulse" and len(subs) == 5:
        i_, ii, iii, iv, v_ = (p.price for _, p in subs)
        s = p_start.price
        if bull:
            ok = ii > s and iv > i_ and (iii - ii) > 0 and not (
                (iii - ii) < (i_ - s) and (iii - ii) < (v_ - iv)
            )
        else:
            ok = ii < s and iv < i_ and (ii - iii) > 0 and not (
                (ii - iii) < (s - i_) and (ii - iii) < (iv - v_)
            )
        if not ok:
            return [], "細浪違反推動鐵律，不拆細浪"
    return subs, desc


def _w1_sub4_zone(w1_subs: Sequence[Tuple[str, Pivot]], leg_tag: Optional[str]) -> Optional[Dict[str, Any]]:
    """大中小且 W1 可拆 5 浪時，附帶 W1 內部次四拉回帶；舊欄位不變。"""
    if leg_tag != "big_mid_small" or len(w1_subs) != 5:
        return None
    lab, piv = w1_subs[3]
    return {"price": float(piv.price), "date": str(piv.date_str), "label": str(lab)}


def evaluate_alternation(w2_retrace: float, w2_bars: int, w1_bars: int) -> str:
    """交替原則：浪2急殺深回測 → 浪4偏橫盤；浪2緩跌橫盤 → 浪4提防急殺。"""
    quick = w2_bars <= max(1, int(round(w1_bars * 0.6)))
    if w2_retrace >= 0.50 and quick:
        return f"浪2急殺深回測（回撤 {w2_retrace * 100:.0f}%、{w2_bars} 根）→ 浪4走橫盤複雜整理"
    if w2_retrace >= 0.50:
        return f"浪2深回測但走得慢（回撤 {w2_retrace * 100:.0f}%、{w2_bars} 根）→ 浪4型態未定，看量價"
    return f"浪2緩跌橫盤（回撤 {w2_retrace * 100:.0f}%、{w2_bars} 根）→ 浪4須提防急殺回測"


def _wave4_later_break(
    df: pd.DataFrame, price: float, idx: int, end: int
) -> Optional[Tuple[int, float]]:
    """標好的低點之後，盤中低或收盤再跌破才算破位。同根的下影不算。"""
    lows = df["low"].astype(float).values
    closes = df["close"].astype(float).values
    tol = max(float(price) * 0.001, 0.05)
    best: Optional[Tuple[int, float]] = None
    for i in range(int(idx) + 1, min(int(end), len(df) - 1) + 1):
        pierced = float(lows[i]) < price - tol or float(closes[i]) < price - tol
        if not pierced:
            continue
        lv = float(min(lows[i], closes[i]))
        if best is None or lv < best[1]:
            best = (i, lv)
    return best


def classify_wave4_state(
    df: pd.DataFrame,
    p1: Pivot,
    p3: Pivot,
    end_idx: Optional[int] = None,
    disp: Optional[DispositionInfo] = None,
) -> Wave4State:
    """多頭第 4 浪內部：A 標準／B 失敗C（c 高於 a 1.5% 以上）／C 收斂三角（c>a 且 d<b）。"""
    n = len(df)
    end = n - 1 if end_idx is None else min(end_idx, n - 1)
    if end > p3.idx and float(df["close"].iloc[end]) > float(p3.price):
        return Wave4State(
            "DONE", "第4浪結束",
            f"收盤已過 (3) {fmt_px(p3.price)}，不寫 4-a 剛啟動，也不再掛 A-B-C 後 X 浪",
        )
    if end - p3.idx < 2:
        return Wave4State("PENDING", "4-a 進行中", "第 4 浪剛啟動，尚待首波折返")
    sub_df = df.iloc[p3.idx: end + 1].reset_index(drop=True)
    micro = extract_adaptive_zigzag(sub_df, pct_thresh=0.025, atr_mult=0.50)
    mapped: List[Pivot] = [p3]
    for m in micro:
        g = p3.idx + m.idx
        if not (p3.idx < g <= end):
            continue
        if mapped[-1].kind != m.kind:
            mapped.append(Pivot(g, m.date_str, m.price, m.kind))
        elif (m.kind == "H" and m.price > mapped[-1].price) or (m.kind == "L" and m.price < mapped[-1].price):
            mapped[-1] = Pivot(g, m.date_str, m.price, m.kind)
    if len(mapped) > 6:
        mapped = _reduce_pivots_to_target(mapped, 6)
    pts = mapped[1:]
    if not pts or pts[0].kind != "L":
        return Wave4State("PENDING", "4-a 進行中", "第 4 浪剛啟動，尚待首波折返")
    letters = "abcde"
    subs = [(f"4-{letters[i]}", p) for i, p in enumerate(pts[:5])]
    pa = pts[0]
    lows_pts = [p for p in pts if p.kind == "L"]
    if len(lows_pts) >= 2 and lows_pts[-1].price < lows_pts[0].price * (1 - 0.006):
        old, new_p = lows_pts[0], lows_pts[-1]
        bounce = [p for p in pts if old.idx < p.idx < new_p.idx]
        relabeled = [(lab, p) for lab, p in zip(("b-a", "b-b", "b-c"), bounce[:3])]
        return Wave4State(
            "STATE_BROKEN",
            "測底已撤",
            (
                f"原 {fmt_px(old.price)} 被 {new_p.date_str} 低 {fmt_px(new_p.price)} 跌破，"
                f"失敗C／測底撤銷，短線分界改 {fmt_px(new_p.price)}；前段反彈改 b-a／b-b／b-c"
            ),
            subs=[("4-a", pa), *relabeled, ("分界", new_p)],
        )
    floor = min(lows_pts, key=lambda p: p.price, default=None)
    if floor is not None:
        hit = _wave4_later_break(df, floor.price, floor.idx, end)
        if hit is not None:
            dates = pd.to_datetime(df["date"]).dt.strftime("%m/%d").values
            new_p = Pivot(hit[0], str(dates[hit[0]]), _rp(hit[1]), "L")
            bounce = [p for p in pts if floor.idx < p.idx < new_p.idx]
            relabeled = [(lab, p) for lab, p in zip(("b-a", "b-b", "b-c"), bounce[:3])]
            return Wave4State(
                "STATE_BROKEN",
                "測底已撤",
                (
                    f"原 {fmt_px(floor.price)} 被 {new_p.date_str} 低 {fmt_px(new_p.price)} 跌破，"
                    f"失敗C／測底撤銷，短線分界改 {fmt_px(new_p.price)}；前段反彈改 b-a／b-b／b-c"
                ),
                subs=[("4-a", pa), *relabeled, ("分界", new_p)],
            )
    if len(pts) == 1:
        return Wave4State("PENDING", "4-a 走完", f"4-a {fmt_px(pa.price)}，觀察 4-b", subs=subs)
    pb = pts[1]
    if len(pts) == 2:
        return Wave4State("PENDING", "4-b 進行中", f"4-a {fmt_px(pa.price)}、4-b {fmt_px(pb.price)}，觀察 4-c", subs=subs)
    pc = pts[2]
    if len(pts) >= 4:
        pd_ = pts[3]
        if pc.price > pa.price and pd_.price < pb.price:
            drop_a = p3.price - pa.price
            reb_b = pb.price - pa.price
            wide_note = ""
            if drop_a > 0 and reb_b / drop_a >= 0.80:
                wide_note = f"；4-b 反彈達 4-a 的 {reb_b / drop_a * 100:.1f}%，改寬幅收斂三角，不再當鋸齒"
            return Wave4State(
                "STATE_C_TRIANGLE",
                "寬幅收斂三角" if wide_note else "收斂三角",
                f"4-c {fmt_px(pc.price)} 墊高、4-d {fmt_px(pd_.price)} 降低：高點 b→d 與低點 a→c 兩線收斂，等突破上緣{wide_note}",
                upper_line=((pb.idx, pb.price), (pd_.idx, pd_.price)),
                lower_line=((pa.idx, pa.price), (pc.idx, pc.price)),
                subs=subs,
            )
    drop_a = p3.price - pa.price
    reb_high = float(df["high"].iloc[pa.idx:end + 1].max())
    reb_b = max(pb.price, reb_high) - pa.price
    wide = drop_a > 0 and reb_b / drop_a >= 0.80
    hit = _wave4_later_break(df, pc.price, pc.idx, end)
    if hit is not None and hit[1] < pc.price:
        dates = pd.to_datetime(df["date"]).dt.strftime("%m/%d").values
        new_p = Pivot(hit[0], str(dates[hit[0]]), _rp(hit[1]), "L")
        extra = f"；4-b 反彈達 4-a 的 {reb_b / drop_a * 100:.1f}%，原段改平台／三角" if wide else ""
        return Wave4State(
            "STATE_BROKEN",
            "測底已撤",
            (
                f"原 {fmt_px(pc.price)} 被 {new_p.date_str} 低 {fmt_px(new_p.price)} 跌破，"
                f"失敗C／測底撤銷，短線分界改 {fmt_px(new_p.price)}；前段反彈改 b-a／b-b／b-c{extra}"
            ),
            subs=[("4-a", pa), ("b-a", pb), ("分界", new_p)],
        )
    if wide and not (len(pts) >= 4 and pc.price > pa.price and pts[3].price < pb.price):
        ratio = reb_b / drop_a * 100
        return Wave4State(
            "STATE_FLAT",
            "3-3-5 平台",
            (
                f"4-b {fmt_px(pb.price)} 反彈達 4-a 跌幅的 {ratio:.1f}%，"
                f"不再當 5-3-5 鋸齒，改 3-3-5 平台整理"
            ),
            subs=subs[:3],
        )
    if pc.price > pa.price * 1.015:
        label = "失敗C"
        note = f"4-c {fmt_px(pc.price)} 高於 4-a {fmt_px(pa.price)}，賣壓衰竭；帶量站上 4-b {fmt_px(pb.price)} 才確認第 5 浪"
        closes = df["close"].astype(float).values
        vols = df["volume"].astype(float).values if "volume" in df.columns else np.zeros(n)
        above = [i for i in range(pc.idx + 1, n) if closes[i] > pb.price]
        if above:
            i = above[0]
            from wave_core_guard import get_effective_volume

            vol_info = get_effective_volume(df, i, disp_info=disp)
            in_win = [k for k in range(i) if _in_disp_window(df, k, disp)] if _in_disp_window(df, i, disp) else []
            base = vols[in_win[-5:]] if len(in_win) >= 2 else vols[max(0, i - 5):i]
            basis = "處置期均量" if len(in_win) >= 2 else "前5日均量"
            if not vol_info["vol_reliable"]:
                ratio = 0.0
                basis = "量能不可比"
            else:
                ratio = float(vol_info["effective_vol"] / base.mean()) if len(base) and base.mean() > 0 else 0.0
            d = pd.to_datetime(df["date"].iloc[i]).strftime("%m/%d")
            if ratio >= 1.2:
                label = "失敗C確認"
                note = (
                    f"4-c {fmt_px(pc.price)} 高於 4-a {fmt_px(pa.price)}；{d} 收 {fmt_px(closes[i])} 帶量（{basis} {ratio:.1f} 倍）"
                    f"站上 4-b {fmt_px(pb.price)} → 第 5 浪啟動"
                )
            elif basis == "量能不可比":
                note = (
                    f"4-c {fmt_px(pc.price)} 高於 4-a {fmt_px(pa.price)}；{d} 收 {fmt_px(closes[i])} 站上 4-b {fmt_px(pb.price)}"
                    f"，量能不可比，不套常規量比"
                )
            else:
                note = (
                    f"4-c {fmt_px(pc.price)} 高於 4-a {fmt_px(pa.price)}；{d} 收 {fmt_px(closes[i])} 站上 4-b {fmt_px(pb.price)}"
                    f"，但量僅{basis} {ratio:.1f} 倍，待帶量確認"
                )
        return Wave4State(
            "STATE_B_TRUNCATED_C",
            label,
            note,
            confirm_price=_rp(pb.price),
            subs=subs[:3],
        )
    return Wave4State(
        "STATE_A_STANDARD",
        "標準 A-B-C",
        f"4-c {fmt_px(pc.price)} 逼近／微破 4-a {fmt_px(pa.price)}，守 (1) {fmt_px(p1.price)} 不重疊",
        subs=subs[:3],
    )


def _break_vol_confirmed(df: pd.DataFrame, level: float, i0: int, i1: int) -> bool:
    """i0～i1 間第一根收盤站上 level 的 K 量 ≥ 前 5 日均量 1.2 倍；沒收上去或無量資料＝未確認。"""
    if "volume" not in df.columns:
        return False
    closes = df["close"].astype(float).values
    vols = df["volume"].astype(float).values
    for i in range(max(i0 + 1, 0), min(i1, len(df) - 1) + 1):
        if closes[i] > level:
            from wave_core_guard import get_effective_volume

            info = get_effective_volume(df, i)
            if not info["vol_reliable"]:
                return False
            base = vols[max(0, i - 5):i]
            return bool(len(base) and base.mean() > 0 and info["effective_vol"] >= 1.2 * base.mean())
    return False


def _bull_start_gate(
    df: pd.DataFrame,
    prior: Sequence[Pivot],
    p0: Pivot,
    p1: Pivot,
    p2: Pivot,
    p3: Pivot,
    disp: Optional[DispositionInfo] = None,
) -> Tuple[bool, List[str], str]:
    """新波段起點三階段升級（不准跳級）。回 (成立, 確認行, 不成立原因)。

    階段一：只有 (0)→(1) 沒回測、沒過高 → 不成立。
    階段二：(2) 高於 (0)，且 (2)→(3) 間有收盤站上 (1) 高、突破窗量 ≥ 前 20 日均量。
    階段三：有前段下跌時，(3) 必須越過前段末跌高；否則視為空頭修正反彈（A-B-C）。
    """
    closes = df["close"].astype(float).values
    vols = df["volume"].astype(float).values if "volume" in df.columns else np.zeros(len(df))
    if p2.price <= p0.price:
        return False, [], "(2) 跌破 (0) 起點"
    brk = next(
        (i for i in range(p2.idx + 1, min(p3.idx, len(df) - 1) + 1) if closes[i] > p1.price),
        None,
    )
    if brk is None:
        return False, [], f"尚未收盤站上 (1) 高 {fmt_px(p1.price)}（只到初期反彈）"
    lines: List[str] = []
    brk_d = pd.to_datetime(df["date"].iloc[brk]).strftime("%m/%d")
    if float(vols.sum()) > 0 and _in_disp_window(df, brk, disp):
        # 處置分盤量能天生萎縮：改比處置期自身均量，或看裸K實體＋收高
        in_win = [i for i in range(brk) if _in_disp_window(df, i, disp)]
        base_avg = float(vols[in_win].mean()) if len(in_win) >= 2 else 0.0
        win_max = float(vols[brk:min(brk + 3, p3.idx + 1)].max())
        f = naked_k_features(df, brk)
        strong_k = f["body"] > 0 and f["body_ratio"] >= 0.5 and f["close_pos"] >= 0.6
        if not ((base_avg > 0 and win_max >= base_avg) or strong_k):
            return False, [], f"處置期突破 (1) 高 {fmt_px(p1.price)} 量未過處置期均量、K 棒無實體"
        why = (
            f"量 {win_max / base_avg:.1f} 倍處置期均量" if base_avg > 0 and win_max >= base_avg
            else f"裸K實體 {f['body_ratio'] * 100:.0f}%、收高 {f['close_pos'] * 100:.0f}%"
        )
        lines.append(
            f"起點確認：(2) {fmt_px(p2.price)} 守穩 (0) {fmt_px(p0.price)}，{brk_d} 處置期收破 (1) {fmt_px(p1.price)}（{why}）"
        )
    elif float(vols.sum()) > 0:
        from wave_core_guard import get_effective_volume

        brk_info = get_effective_volume(df, brk, disp_info=disp)
        base = vols[max(0, brk - 20):brk]
        base_avg = float(base.mean()) if len(base) >= 5 else 0.0
        if not brk_info["vol_reliable"]:
            lines.append(
                f"起點確認：(2) {fmt_px(p2.price)} 守穩 (0) {fmt_px(p0.price)}，{brk_d} 收破 (1) {fmt_px(p1.price)}（量能不可比，不套常規量比）"
            )
        else:
            win_max = float(vols[brk:min(brk + 3, p3.idx + 1)].max())
            if brk_info["is_projected"]:
                win_max = max(win_max, float(brk_info["effective_vol"]))
            if base_avg > 0 and win_max < base_avg:
                return False, [], f"突破 (1) 高 {fmt_px(p1.price)} 未帶量（量縮突破）"
            vr = win_max / base_avg if base_avg > 0 else 0.0
            lines.append(
                f"起點確認：(2) {fmt_px(p2.price)} 守穩 (0) {fmt_px(p0.price)}，{brk_d} 帶量收破 (1) {fmt_px(p1.price)}"
                + (f"（量 {vr:.1f} 倍）" if vr else "")
            )
    else:
        lines.append(f"起點確認：(2) {fmt_px(p2.price)} 守穩 (0) {fmt_px(p0.price)}，已收盤站上 (1) {fmt_px(p1.price)}")
    prior_h = [p for p in prior if p.kind == "H" and p.idx < p0.idx and p.price > p0.price]
    if prior_h:
        last_h = prior_h[-1]
        top_h = max(prior_h[-6:], key=lambda p: p.price)
        drop = top_h.price - p0.price
        if p3.price <= last_h.price:
            band_lo = p0.price + 0.382 * drop
            band_hi = p0.price + 0.618 * drop
            in_band = band_lo <= p3.price <= band_hi
            return False, [], (
                f"(3) {fmt_px(p3.price)} 未越前段末跌高 {fmt_px(last_h.price)}"
                + (f"，受阻跌幅 0.382～0.618 帶 {fmt_px(band_lo)}～{fmt_px(band_hi)}" if in_band else "")
                + "，判空頭修正反彈"
            )
        lines.append(
            f"前空否定：(3) {fmt_px(p3.price)} 越過前段末跌高 {fmt_px(last_h.price)}（{last_h.date_str}）→ 前段空頭結束"
        )
    w1_v = float(vols[p0.idx:p1.idx + 1].mean()) if p1.idx >= p0.idx else 0.0
    w3_v = float(vols[p2.idx:p3.idx + 1].mean()) if p3.idx >= p2.idx else 0.0
    bonus: List[str] = []
    if w1_v > 0 and w3_v >= w1_v:
        bonus.append(f"攻擊量放大（W3 均量為 W1 的 {w3_v / w1_v:.1f} 倍）")
    ma = pd.Series(closes)
    m5, m10, m20 = (float(ma.rolling(k).mean().iloc[p3.idx]) for k in (5, 10, 20))
    if not any(np.isnan(v) for v in (m5, m10, m20)) and m5 > m10 > m20:
        bonus.append("(3) 時 MA5>MA10>MA20 多頭排列")
    if bonus:
        lines.append("加分驗證：" + "；".join(bonus))
    return True, lines, ""


def _try_bull_impulse(
    df: pd.DataFrame,
    seq: List[Pivot],
    stock_id: str,
    stock_name: str,
    prior: Optional[Sequence[Pivot]] = None,
    disp: Optional[DispositionInfo] = None,
    why_out: Optional[List[str]] = None,
) -> Optional[WaveAnalysisResult]:
    n = len(df)
    dates_fmt = pd.to_datetime(df["date"]).dt.strftime("%m/%d").values
    last_close = float(df["close"].iloc[-1])
    last_date = dates_fmt[-1]
    vol_zone = _compute_vol_zone(df, 60)

    if len(seq) < 4 or [p.kind for p in seq[:4]] != ["L", "H", "L", "H"]:
        return None

    p0, p1, p2, p3 = seq[0], seq[1], seq[2], seq[3]
    w1_len = p1.price - p0.price
    if w1_len <= 0:
        return None
    w2_retrace = (p1.price - p2.price) / w1_len
    w3_len = p3.price - p2.price
    w3_ext = w3_len / w1_len

    if not (0.20 <= w2_retrace < 0.99 and p3.price > p1.price and w3_len >= 0.85 * w1_len):
        return None
    gate_ok, gate_lines, gate_why = _bull_start_gate(df, prior or [], p0, p1, p2, p3, disp)
    if not gate_ok:
        if why_out is not None and gate_why:
            why_out.append(gate_why)
        return None
    stage3 = (
        f"(3) {fmt_px(p3.price)} 越前段末跌高"
        if any(s.startswith("前空否定") for s in gate_lines)
        else "前段無空頭待否定"
    )
    anchor_note = f"(0) {p0.date_str} {fmt_px(p0.price)}｜回測守穩 → 站上 (1) {fmt_px(p1.price)} → {stage3}"
    # 即時失效：最新收盤跌破 (0) 起點 → 整段推動浪撤銷
    if last_close < p0.price:
        return None

    five_guard = ""
    extension = False
    if len(seq) >= 6 and seq[4].kind == "L" and seq[5].kind == "H":
        p4_done, p5_done = seq[4], seq[5]
        if p4_done.price > p1.price and p5_done.price > p3.price and p5_done.idx < n - 2:
            tail_after_5 = df.iloc[p5_done.idx + 1 :]
            cur_low = float(tail_after_5["low"].min())
            # 擴張平台陷阱：b 波僅微幅過第 3 浪高（誘多），隨即殺破第 1 浪高點 → 不承認五浪
            w5_over = (p5_done.price - p3.price) / max(w3_len, 1e-6)
            if w5_over < 0.10 and cur_low < p1.price:
                return None
            w5_len = p5_done.price - p4_done.price
            if w3_len < w1_len and w3_len < w5_len:
                flip_px = _rp(p4_done.price + w3_len)
                pierced = last_close > flip_px or float(df["high"].iloc[-1]) > flip_px
                if pierced:
                    extension = True
                    five_guard = (
                        f"兩長夾一短確認：高或收過擴延翻轉線 {fmt_px(flip_px)}，"
                        f"原 3／4／5 改 3-1／3-2／3-3，逢回找 3-4"
                    )
                else:
                    five_guard = (
                        f"大中小上限：W3 {fmt_px(w3_len)} 短於 W1 {fmt_px(w1_len)}，"
                        f"擴延翻轉線 {fmt_px(flip_px)} 未過，逼近勿追"
                    )
            elif w5_over < 0.10 and not _break_vol_confirmed(df, p3.price, p4_done.idx, p5_done.idx):
                five_guard = (
                    f"擴張平台警戒：{p5_done.date_str} 高 {fmt_px(p5_done.price)} 僅微過 (3) {fmt_px(p3.price)} 且未帶量"
                    "→ 不認第 5 浪／五浪完成，防假突破"
                )
            if not five_guard and cur_low < p5_done.price * 0.94 and last_close > p0.price:
                maj_span = p5_done.price - p0.price
                fibs = {
                    "大浪(1)頂點 (1.00)": _rp(p5_done.price),
                    "大浪(2)淺回 (0.382)": _rp(p5_done.price - 0.382 * maj_span),
                    "大浪(2)中回 (0.500)": _rp(p5_done.price - 0.500 * maj_span),
                    "大浪(2)深回 (0.618)": _rp(p5_done.price - 0.618 * maj_span),
                    "大浪(1)起點 (0.00)": _rp(p0.price),
                }
                major = [
                    ("(0)起漲", p0),
                    ("(1)", p1),
                    ("(2)", p2),
                    ("(3)", p3),
                    ("(4)", p4_done),
                    ("(5)=大浪(1)", p5_done),
                ]
                summary = [
                    "情境預估：五浪走完・浪級升級為「大浪 (1) 完成 → 大浪 (2) 回測」",
                    f"大浪 (1) 區間：{p0.date_str} 低 {fmt_px(p0.price)} → {p5_done.date_str} 高 {fmt_px(p5_done.price)}（+{fmt_px(maj_span)} 點）",
                    f"大浪 (2) 承接：0.382位 {fibs['大浪(2)淺回 (0.382)']}｜0.500位 {fibs['大浪(2)中回 (0.500)']}｜0.618位 {fibs['大浪(2)深回 (0.618)']}",
                    f"波段防守線：守穩大浪 (1) 起點 {fmt_px(p0.price)} 之上，醞釀大浪 (3) 主升",
                    FOOTER,
                ]
                return WaveAnalysisResult(
                    mode="MAJOR_WAVE2_PULLBACK",
                    title_badge="五浪完成・大浪(1)→(2)回測觀察",
                    confidence_note="浪級自動升級",
                    anchor_start=p0,
                    anchor_note=anchor_note,
                    major_pivots=major,
                    fib_levels=fibs,
                    targets=dict(fibs),
                    invalidation_price=p0.price,
                    vol_zone=vol_zone,
                    chart_summary_lines=summary,
                    detailed_report_text="\n".join(summary),
                    stage_lines=[
                        "五浪走完・浪級升級：大浪 (1) 完成 → 大浪 (2) 回測",
                        *gate_lines,
                        f"大浪 (1)：{p0.date_str} {fmt_px(p0.price)} → {p5_done.date_str} {fmt_px(p5_done.price)}（+{fmt_px(maj_span)}）",
                    ],
                    flip_lines=[
                        (
                            f"深回已破 0.618 位 {fibs['大浪(2)深回 (0.618)']}，收在其下：瀕臨破底 {fmt_px(p0.price)}，不再寫守穩該位上看更高 fib"
                            if float(df["close"].iloc[-1]) < float(fibs["大浪(2)深回 (0.618)"])
                            else f"守住 0.618 位 {fibs['大浪(2)深回 (0.618)']} 之上 → 醞釀大浪 (3)"
                        ),
                        f"跌破大浪 (1) 起點 {fmt_px(p0.price)} → 大浪結構失效",
                    ],
                    wave_rule_tags=[t for t in (impulse_leg_tag(w1_len, w3_len, w5_len),) if t],
                )

    p4 = seq[4] if (len(seq) >= 5 and seq[4].kind == "L") else None
    if p4 is None and p3.idx + 1 < n:
        tail = df.iloc[p3.idx :]
        min_rel = int(np.argmin(tail["low"].values))
        min_idx = p3.idx + min_rel
        min_val = float(df["low"].iloc[min_idx])
        if min_val < p3.price * 0.96:
            p4 = Pivot(min_idx, str(dates_fmt[min_idx]), min_val, "L")

    if p4 is not None and len(seq) < 6 and p3.idx + 1 < n:
        tail_lo = df["low"].iloc[p3.idx + 1 :].astype(float).values
        lo_rel = int(np.argmin(tail_lo))
        if float(tail_lo[lo_rel]) < p4.price:
            lo_idx = p3.idx + 1 + lo_rel
            p4 = Pivot(lo_idx, str(dates_fmt[lo_idx]), float(tail_lo[lo_rel]), "L")
    is_idx = bool(_index_px.get())

    def _overlap_ok(low: Pivot) -> bool:
        return effective_overlap_ok(
            p1.price, low.price, last_close=last_close, is_index=is_idx,
            p0=(p0.idx, p0.price), p2=(p2.idx, p2.price), w4=(low.idx, low.price),
        )

    if p4 is None or last_close <= p1.price or not _overlap_ok(p4):
        return None

    w1_subs, w1_desc = extract_confirmed_subwaves(df, p0, p1, "1", "impulse", bull=True)
    w2_subs, w2_desc = extract_confirmed_subwaves(df, p1, p2, "2", "corrective", bull=True)
    w3_subs, w3_desc = extract_confirmed_subwaves(df, p2, p3, "3", "impulse", bull=True)
    w4_end_arg = None if (len(seq) < 6) else p4
    w4_state = classify_wave4_state(df, p1, p3, None if w4_end_arg is None else w4_end_arg.idx, disp)
    if w4_state.state != "PENDING" or w4_state.subs:
        w4_subs = list(w4_state.subs)
        w4_desc = f"{w4_state.label}：{w4_state.note}"
    else:
        w4_subs, w4_desc = decompose_corrective_subwaves(df, p3, w4_end_arg, "4", bull_trend=True)
    # 第4浪內部任何點跌破 (1) 高＝違反不重疊，零容忍
    w4_lows = [p for _, p in w4_subs if p.kind == "L"]
    eff_w4 = w4_lows[-1] if w4_lows else p4
    w4_retrace = (p3.price - eff_w4.price) / max(w3_len, 1e-6)
    alternation_note = evaluate_alternation(w2_retrace, p2.idx - p1.idx, p1.idx - p0.idx)
    t_break = _rp(p3.price)
    true_low = float(df["low"].iloc[p3.idx:].min())
    if w3_len < w1_len:
        flip_px = _rp(true_low + w3_len)
        pierced = last_close > flip_px or float(df["high"].iloc[-1]) > flip_px
        if pierced:
            extension = True
            five_guard = (
                f"兩長夾一短確認：高或收過擴延翻轉線 {fmt_px(flip_px)}，"
                f"原 3／4／5 改 3-1／3-2／3-3，逢回找 3-4"
            )
        elif "擴延翻轉線" not in five_guard:
            five_guard = (
                f"大中小上限：W3 {fmt_px(w3_len)} 短於 W1 {fmt_px(w1_len)}，"
                f"擴延翻轉線 {fmt_px(flip_px)} 未過，逼近勿追"
            )
    overlap_lows = [p for _, p in w4_subs if p.price <= p1.price]
    same_degree_break = [p for p in overlap_lows if not _overlap_ok(p)]
    if same_degree_break and not extension:
        if why_out is not None:
            why_out.append(f"第 4 浪內部有效跌破 (1) 高 {fmt_px(p1.price)}（不重疊鐵律）")
        return None
    degree_note = ""
    if same_degree_break and extension:
        degree_note = f"3-2 跌破大 (1) 高 {fmt_px(p1.price)}，主升擴延行進不誤殺大浪"
    overlap_floor = min([p.price for p in overlap_lows] + ([p4.price] if p4.price <= p1.price else []), default=None)
    overlap_note = ""
    if overlap_floor is not None and not same_degree_break:
        overlap_note = (
            f"非有效重疊：(4) 低 {fmt_px(overlap_floor)} 僅刺穿 (1) 高 {fmt_px(p1.price)} "
            f"{(p1.price - overlap_floor) / p1.price * 100:.1f}%（容忍 {overlap_tolerance(is_idx) * 100:.0f}%），2-4 軌斜率未變緩"
        )
    rule_tags: List[str] = []
    leg_tag = impulse_leg_tag(w1_len, w3_len, w5_pierced=extension)
    if leg_tag:
        rule_tags.append(leg_tag)
    if overlap_note:
        rule_tags.append("overlap_tolerated")
    vol_broke_3 = _break_vol_confirmed(df, p3.price, eff_w4.idx, n - 1)
    w5_base = eff_w4.price if vol_broke_3 else true_low
    w5 = _w5_targets(w5_base, p0.price, p3.price, w1_len, w3_len, bull=True)
    w5_wait = "" if vol_broke_3 else f"待帶量破 {fmt_px(t_break)} 確認"
    crit_note = ""
    if eff_w4.price > p1.price and (eff_w4.price - p1.price) / max(p1.price, 1e-6) <= 0.05:
        crit_note = f"臨界價區：距 (1) 高 {fmt_px(p1.price)} 在 5% 內未破，短停損設下方 2%～3%"
    # 第4浪回測 W3 的黃金分割；落在第1浪高之下＝已違反不重疊，不列
    w4_fibs = {
        f"W4回測 {r:.3f}": _rp(p3.price - r * w3_len)
        for r in _RETRACE
        if p3.price - r * w3_len > p1.price
    }
    leg_reports = [
        WaveLegReport("第 1 大浪 (Wave 1)", p0, p1, w1_subs, f"+{fmt_px(w1_len)} 點 (+{w1_len/max(p0.price,1e-6)*100:.1f}%)", w1_desc),
        WaveLegReport("第 2 大浪 (Wave 2)", p1, p2, w2_subs, f"回撤 W1 的 {w2_retrace*100:.1f}%（守穩起點 {fmt_px(p0.price)}）", w2_desc),
        WaveLegReport("第 3 大浪 (Wave 3)", p2, p3, w3_subs, f"+{fmt_px(w3_len)} 點（為 W1 的 {w3_ext:.2f} 倍，主升確認）", w3_desc),
        WaveLegReport(
            "第 4 大浪 (Wave 4・現況)",
            p3,
            eff_w4,
            w4_subs,
            f"回撤 W3 的 {w4_retrace*100:.1f}%（距 W1 頂 {fmt_px(p1.price)} 尚有 {fmt_px(eff_w4.price - p1.price)} 元緩衝）",
            w4_desc,
        ),
    ]
    if extension:
        major = [("(0)起漲", p0), ("(1)", p1), ("(2)", p2), ("(3-1)", p3), ("(3-2)", eff_w4)]
    elif w4_state.state == "STATE_BROKEN":
        major = [("(0)起漲", p0), ("(1)", p1), ("(2)", p2), ("(3)", p3), ("(4)分界", eff_w4)]
    else:
        major = [("(0)起漲", p0), ("(1)", p1), ("(2)", p2), ("(3)", p3), ("(4)測底", eff_w4)]
    w5_live = w4_state.label == "失敗C確認"
    w4_kind = "收斂三角整理中" if w4_state.state == "STATE_C_TRIANGLE" else "整理中"
    if extension:
        phase = "兩長夾一短確認・第 3 浪主升擴延（逢回找 3-4）"
    elif w5_live:
        phase = "第 5 浪啟動（失敗C確認）"
    else:
        phase = f"第 4 浪{w4_kind}（未帶量站穩前高 {fmt_px(p3.price)} 前不提前認第 5 浪）"
    chart_summary = [
        f"情境預估：多頭推動浪（{phase}）",
        f"大浪結構：{p0.date_str}({fmt_px(p0.price)}) → (1){fmt_px(p1.price)} → (2){fmt_px(p2.price)} → (3){fmt_px(p3.price)} → (4){fmt_px(eff_w4.price)}",
        f"當前細微：{w4_desc}",
        f"第 5 浪目標：過前高 {fmt_px(t_break)}"
        + "".join(f" → {short} {fmt_px(v)}" for _, v, short, _ in w5)
        + (f"（{w5_wait}，自低 {fmt_px(w5_base)} 起算）" if w5_wait else "")
        + f"（失效線 {fmt_px(p1.price)}）",
    ]
    report_lines = [
        f"【{stock_id} {stock_name}｜全浪級與細微波結構拆解（基準日 {last_date} 收 {fmt_px(last_close)}）】",
        "■ 總體定性：多頭五浪推動結構（通過艾略特三鐵律），目前處於「" + phase + "」",
        f"■ 浪理檢核：{alternation_note}",
        "",
    ]
    for lr in leg_reports:
        report_lines.append(
            f"• {lr.wave_name}｜{lr.start_piv.date_str}({fmt_px(lr.start_piv.price)}) → {lr.end_piv.date_str}({fmt_px(lr.end_piv.price)})｜{lr.ratio_note}"
        )
        report_lines.append(f"  └ 細微波：{lr.structure_note}")
    report_lines.extend(
        [
            "",
            f"■ 第 5 大浪目標測算（以第 4 浪低點 {fmt_px(eff_w4.price)} 起算）：",
            f"  1. 前高確認關卡：{fmt_px(t_break)} 元（帶量站穩即確認第 5 浪啟動）",
            *(f"  {k}. {desc}：{fmt_px(v)} 元" for k, (_, v, _, desc) in enumerate(w5, start=2)),
            f"■ 浪型失效線（Invalidate）：有效跌破第 1 浪高點 {fmt_px(p1.price)} 元（違反不重疊鐵律，推動浪取消）",
            FOOTER,
        ]
    )
    targets = {"前高確認": t_break, **{key: v for key, v, _, _ in w5}}
    if last_close > p3.price:
        targets.pop("前高確認", None)
    flips = [
        f"守住第 4 浪低 {fmt_px(eff_w4.price)} 且帶量站上前高 {fmt_px(t_break)} → 確認第 5 浪",
        f"跌破第 1 浪高 {fmt_px(p1.price)} → 違反不重疊鐵律，推動浪取消，改看箱型",
    ]
    if w4_state.state == "STATE_B_TRUNCATED_C" and w4_state.confirm_price:
        if w5_live:
            w4_fibs = {"4-b確認": w4_state.confirm_price, **w4_fibs}
        else:
            targets = {"4-b確認": w4_state.confirm_price, **targets}
        if w5_live:
            flips.insert(0, f"已帶量站上 4-b 高 {fmt_px(w4_state.confirm_price)}（失敗C確認）→ 收回 4-b 之下先降回第 4 浪整理")
        else:
            flips.insert(0, f"帶量站上 4-b 高 {fmt_px(w4_state.confirm_price)} → 失敗C 確認、第 5 浪啟動")
    elif w4_state.state == "STATE_C_TRIANGLE" and w4_state.upper_line:
        flips.insert(0, "收斂三角：帶量突破 b→d 上緣 → 第 5 浪啟動；跌破 a→c 下緣 → 三角失效")
    return WaveAnalysisResult(
        mode="IMPULSE_BULL",
        title_badge="推動浪架構成立（第5浪啟動）" if w5_live else "推動浪架構成立（第4浪整理）",
        confidence_note="全浪級＋細微波拆解",
        anchor_start=p0,
        major_pivots=major,
        active_sub_pivots=w4_subs,
        all_leg_reports=leg_reports,
        fib_levels=w4_fibs,
        targets=targets,
        invalidation_price=p1.price if not overlap_note else overlap_floor,
        vol_zone=vol_zone,
        chart_summary_lines=chart_summary,
        detailed_report_text="\n".join(report_lines),
        stage_lines=[
            f"多頭推動浪（通過艾略特三鐵律）・現況{phase}",
            f"交替原則：{alternation_note}",
            f"第4浪狀態：{w4_state.label}｜{w4_state.note}",
            *([five_guard] if five_guard else []),
            *([overlap_note] if overlap_note else []),
            *(["大中小結構：第 5 浪以 W3 長度封頂，滿足後修正恐深測次二區"] if leg_tag == "big_mid_small" else []),
            *([w5_wait] if w5_wait else []),
            *([crit_note] if crit_note else []),
            *([degree_note] if degree_note else []),
            *gate_lines,
        ],
        flip_lines=flips,
        anchor_note=anchor_note,
        alternation_note=alternation_note,
        wave4_state=w4_state,
        wave_rule_tags=rule_tags,
        big_mid_small_w1_sub4_zone=_w1_sub4_zone(w1_subs, leg_tag),
    )


def _b_volume_spring(df: pd.DataFrame, prior_idx: int, a_idx: int, b_idx: int, prior_low: float, b_low: float) -> str:
    """B 相對前低：hold 未破、spring 量縮假跌破（深度≤5% 且 B 均量 < A 的 0.8 倍）、fail 深破。"""
    if prior_low <= 0 or b_low <= 0:
        return "fail"
    if b_low > prior_low:
        return "hold"
    depth = (prior_low - b_low) / prior_low
    if "volume" not in df.columns or depth > 0.05:
        return "fail"
    vol = df["volume"].astype(float)
    a_leg = vol.iloc[int(prior_idx) + 1 : int(a_idx) + 1]
    b_leg = vol.iloc[int(a_idx) + 1 : int(b_idx) + 1]
    if a_leg.empty or b_leg.empty:
        return "fail"
    vol_a = float(a_leg.mean())
    vol_b = float(b_leg.mean())
    if vol_a < 20 or vol_b < 20:
        return "fail"
    if vol_a > 0 and vol_b < 0.8 * vol_a:
        return "spring"
    return "fail"


def _b_volume_upthrust(df: pd.DataFrame, prior_idx: int, a_idx: int, b_idx: int, prior_high: float, b_high: float) -> str:
    """頂部破頭翻：B 高過前高、深度 ≤5%，且 B 均量 < A 的 0.8 倍。薄量 <20 張不判。"""
    if prior_high <= 0 or b_high <= 0:
        return "fail"
    if b_high < prior_high:
        return "hold"
    depth = (b_high - prior_high) / prior_high
    if "volume" not in df.columns or depth > 0.05:
        return "fail"
    vol = df["volume"].astype(float)
    a_leg = vol.iloc[int(prior_idx) + 1 : int(a_idx) + 1]
    b_leg = vol.iloc[int(a_idx) + 1 : int(b_idx) + 1]
    if a_leg.empty or b_leg.empty:
        return "fail"
    vol_a = float(a_leg.mean())
    vol_b = float(b_leg.mean())
    if vol_a < 20 or vol_b < 20:
        return "fail"
    if vol_a > 0 and vol_b < 0.8 * vol_a:
        return "upthrust"
    return "fail"


def _bull_done_abc(df: pd.DataFrame, wave5_idx: int) -> Optional[Dict[str, Any]]:
    """多頭五波走完後的 A下 → B上 → C下。不改既有空頭 `_bear_done_abc` 的回傳。"""
    from headless_core import bull_done_abc

    return bull_done_abc(df, int(wave5_idx))


def _downward_corrective_abc(df: pd.DataFrame) -> Optional[Dict[str, Any]]:
    """自高點 H 的向下 A-B-C，與向上 L-H-L 對稱。"""
    from headless_core import downward_corrective

    return downward_corrective(df)


def classify_wave4_state_bear(
    df: pd.DataFrame,
    p1: Pivot,
    p3: Pivot,
    end_idx: Optional[int] = None,
    disp: Optional[DispositionInfo] = None,
) -> Wave4State:
    """空頭第4浪＝向上修正。價格翻面後沿用多頭第4浪狀態機，多頭函式本身不改。"""
    cap = float(df["high"].astype(float).max()) + float(df["low"].astype(float).min())
    inv = df.copy()
    inv["high"] = cap - df["low"].astype(float)
    inv["low"] = cap - df["high"].astype(float)
    inv["open"] = cap - df["open"].astype(float)
    inv["close"] = cap - df["close"].astype(float)
    p1i = Pivot(p1.idx, p1.date_str, cap - float(p1.price), "L" if p1.kind == "H" else "H")
    p3i = Pivot(p3.idx, p3.date_str, cap - float(p3.price), "L" if p3.kind == "H" else "H")
    return classify_wave4_state(inv, p1i, p3i, end_idx, disp)


def _bear_done_abc(
    df: pd.DataFrame, five: List[Pivot], stock_id: str, stock_name: str
) -> Optional[WaveAnalysisResult]:
    """空頭五浪走完：自第 5 浪低點起算底部 A-B-C 反彈。"""
    n = len(df)
    dates_fmt = pd.to_datetime(df["date"]).dt.strftime("%m/%d").values
    highs = df["high"].astype(float).values
    lows = df["low"].astype(float).values
    p0, p1, p2, p3, p4, p5 = five
    if p5.idx + 1 >= n:
        return None
    a_idx = p5.idx + 1 + int(np.argmax(highs[p5.idx + 1 :]))
    pa = Pivot(a_idx, str(dates_fmt[a_idx]), float(highs[a_idx]), "H")
    leg_a = pa.price - p5.price
    if leg_a <= 0 or pa.price < p5.price * 1.08:
        return None
    pb: Optional[Pivot] = None
    spring_kind = "hold"
    if a_idx + 1 < n:
        b_idx = a_idx + 1 + int(np.argmin(lows[a_idx + 1 :]))
        b_low = float(lows[b_idx])
        spring_kind = _b_volume_spring(df, p5.idx, a_idx, b_idx, float(p5.price), b_low)
        if b_low <= float(p5.price) and spring_kind != "spring":
            return None
        if spring_kind == "spring" or b_low < pa.price * 0.96:
            pb = Pivot(b_idx, str(dates_fmt[b_idx]), b_low, "L")
    last_close = float(df["close"].iloc[-1])
    major = [
        ("空(0)", p0), ("空(1)", p1), ("空(2)", p2), ("空(3)", p3), ("空(4)", p4),
        ("空(5)", p5), ("A", pa),
    ]
    fibs = {
        "B回測 0.382": _rp(pa.price - 0.382 * leg_a),
        "B回測 0.500": _rp(pa.price - 0.500 * leg_a),
        "B回測 0.618": _rp(pa.price - 0.618 * leg_a),
    }
    b_subs, b_desc = decompose_corrective_subwaves(df, pa, pb, "b", bull_trend=True)
    if pb is not None:
        major.append(("B", pb))
        ret_b = (pa.price - pb.price) / leg_a
        near = min(fibs.items(), key=lambda kv: abs(kv[1] - pb.price))
        near_note = f"，貼近 {near[0]}（{fmt_px(near[1])}）" if abs(near[1] - pb.price) <= leg_a * 0.03 else ""
        c_0618 = _rp(pb.price + 0.618 * leg_a)
        c_1000 = _rp(pb.price + 1.000 * leg_a)
        targets = {"A波前高": _rp(pa.price), "C波_0.618x": c_0618, "C波_1.00x": c_1000}
        stage = f"B 波回測 {ret_b*100:.1f}%（{pb.date_str} 低 {fmt_px(pb.price)}{near_note}），觀察 C 波"
        b_end = pb
    else:
        targets = {"A波前高": _rp(pa.price)}
        if pa.price > p0.price:
            stage = (
                f"A 高 {fmt_px(pa.price)} 已突破前段空頭起跌高 {fmt_px(p0.price)}，"
                "不再當普通反彈；B 波尚未展開"
            )
        else:
            stage = "A 波反彈中，尚待 B 波回測"
        b_end = Pivot(n - 1, str(dates_fmt[-1]), float(df["low"].iloc[-1]), "L")
    inv = p5.price
    leg_name = "B 波回測(現況)" if pb is not None else "A 波(現況)"
    leg_reports = [
        WaveLegReport(leg_name, pa, b_end, b_subs, stage, b_desc),
    ]
    summary = [
        "• 空頭五浪：" + f"{fmt_px(p0.price)} → (1){fmt_px(p1.price)} → (2){fmt_px(p2.price)} → (3){fmt_px(p3.price)} → (4){fmt_px(p4.price)} → (5){fmt_px(p5.price)}",
        f"• A 波：(5){fmt_px(p5.price)} → A {fmt_px(pa.price)}（+{fmt_px(leg_a)}）",
        f"• B 波：{b_desc}",
        "• B 承接：" + "｜".join(f"{k.split(' ')[1]} {fmt_px(v)}" for k, v in fibs.items()),
        "• C 目標：" + "｜".join(f"{fmt_px(v)}" for v in targets.values()) + f"（破 {fmt_px(inv)} 失效）",
    ]
    report = [
        f"【{stock_id} {stock_name}｜空頭五浪完成・底部 A-B-C 反彈觀察（基準日 {dates_fmt[-1]} 收 {fmt_px(last_close)}）】",
        f"■ 總體定性：空頭五浪已於 {p5.date_str} 低點 {fmt_px(p5.price)} 走完（第 5 浪破第 3 浪低 {fmt_px(p3.price)}），轉為底部 A-B-C 反彈",
        f"■ 空頭五浪：{p0.date_str}({fmt_px(p0.price)}) → (1){p1.date_str}({fmt_px(p1.price)}) → (2){p2.date_str}({fmt_px(p2.price)}) → (3){p3.date_str}({fmt_px(p3.price)}) → (4){p4.date_str}({fmt_px(p4.price)}) → (5){p5.date_str}({fmt_px(p5.price)})",
        f"■ A 波反彈：{p5.date_str}({fmt_px(p5.price)}) → {pa.date_str}({fmt_px(pa.price)})｜+{fmt_px(leg_a)} 點",
        f"■ B 波現況：{stage}",
        f"  └ 細微波：{b_desc}",
        "■ B 波承接位：" + "｜".join(f"{k} {fmt_px(v)}" for k, v in fibs.items()),
        "■ C 波目標：" + "｜".join(f"{k} {fmt_px(v)}" for k, v in targets.items()),
        f"■ 失效線：跌破 (5) 見底低點 {fmt_px(inv)}，底部反彈結構取消",
    ]
    out = WaveAnalysisResult(
        mode="BOTTOM_ABC_BOUNCE",
        title_badge="空頭五浪完成・底部 A-B-C 反彈觀察",
        confidence_note="反彈觀察",
        anchor_start=p5,
        major_pivots=major,
        active_sub_pivots=b_subs,
        all_leg_reports=leg_reports,
        fib_levels=fibs,
        targets=targets,
        invalidation_price=inv,
        vol_zone=_compute_vol_zone(df, 60),
        chart_summary_lines=summary,
        detailed_report_text="\n".join(report),
        stage_lines=[
            f"現況：底部反彈 A／B／預期C（{p5.date_str} 低 {fmt_px(p5.price)} 為反彈結構失效線；前段空頭五浪已結束，不當現況主波）",
            f"A 波：{p5.date_str} 低 {fmt_px(p5.price)} → {pa.date_str} 高 {fmt_px(pa.price)}（+{fmt_px(leg_a)}）",
        ],
        anchor_note=f"反彈起點 {p5.date_str} 低 {fmt_px(p5.price)}＝反彈結構失效線｜A-B-預期C，非新多頭起點",
        flip_lines=[
            f"B 守住回測位、帶量過 A 波高 {fmt_px(pa.price)} → C 波展開",
            f"跌破反彈結構失效線 {fmt_px(inv)} → 底部反彈結構取消",
        ],
    )
    out.bottom_prior = (
        f"{p0.date_str} 高 {fmt_px(p0.price)} → {p5.date_str} 低 {fmt_px(p5.price)}，空頭五浪下殺完成"
    )
    if spring_kind == "spring":
        out.spring = "confirmed" if last_close > float(p5.price) else "watch"
        if out.spring == "confirmed":
            out.title_badge = "B波假跌破確認，啟動C波強彈穿頭"
            out.targets["C波穿頭"] = _rp(pa.price)
    elif spring_kind == "hold" and pb is not None:
        # B 守住前低仍可把 C 波穿頭列為目標；不要求 B 先跌破 A 浪底。
        out.targets["C波穿頭"] = _rp(pa.price)
    return out


def _try_bear_impulse(
    df: pd.DataFrame, seq: List[Pivot], stock_id: str, stock_name: str
) -> Optional[WaveAnalysisResult]:
    n = len(df)
    dates_fmt = pd.to_datetime(df["date"]).dt.strftime("%m/%d").values
    last_close = float(df["close"].iloc[-1])
    last_date = dates_fmt[-1]
    vol_zone = _compute_vol_zone(df, 60)
    if len(seq) < 4 or [p.kind for p in seq[:4]] != ["H", "L", "H", "L"]:
        return None
    p0, p1, p2, p3 = seq[0], seq[1], seq[2], seq[3]
    w1_drop = p0.price - p1.price
    if w1_drop <= 0:
        return None
    w2_retrace = (p2.price - p1.price) / w1_drop
    w3_drop = p2.price - p3.price
    if not (0.20 <= w2_retrace < 0.99 and p3.price < p1.price and w3_drop >= 0.85 * w1_drop):
        return None
    if len(seq) >= 6 and seq[4].kind == "H" and seq[5].kind == "L":
        p4_done, p5_done = seq[4], seq[5]
        if p4_done.price < p1.price and p5_done.price < p3.price and p5_done.idx < n - 2:
            return _bear_done_abc(df, [p0, p1, p2, p3, p4_done, p5_done], stock_id, stock_name)
    p4 = seq[4] if (len(seq) >= 5 and seq[4].kind == "H") else None
    if p4 is None and p3.idx + 1 < n:
        tail = df.iloc[p3.idx :]
        max_rel = int(np.argmax(tail["high"].values))
        max_idx = p3.idx + max_rel
        max_val = float(df["high"].iloc[max_idx])
        if max_val > p3.price * 1.03:
            p4 = Pivot(max_idx, str(dates_fmt[max_idx]), max_val, "H")
    if p4 is not None and len(seq) < 6 and p3.idx + 1 < n:
        tail_hi = df["high"].iloc[p3.idx + 1 :].astype(float).values
        hi_rel = int(np.argmax(tail_hi))
        if float(tail_hi[hi_rel]) > p4.price:
            hi_idx = p3.idx + 1 + hi_rel
            p4 = Pivot(hi_idx, str(dates_fmt[hi_idx]), float(tail_hi[hi_rel]), "H")
    if p4 is None or p4.price >= p1.price:
        return None
    is_idx = bool(_index_px.get())
    if last_close > p1.price * (1.0 + overlap_tolerance(is_idx)):
        return None
    w1_subs, w1_desc = extract_confirmed_subwaves(df, p0, p1, "1", "impulse", bull=False)
    w2_subs, w2_desc = extract_confirmed_subwaves(df, p1, p2, "2", "corrective", bull=False)
    w3_subs, w3_desc = extract_confirmed_subwaves(df, p2, p3, "3", "impulse", bull=False)
    w4_end_arg = None if (len(seq) < 6) else p4
    w4_subs, w4_desc = decompose_corrective_subwaves(df, p3, w4_end_arg, "4", bull_trend=False)
    eff_w4 = w4_subs[-1][1] if (w4_subs and "4-c" in w4_subs[-1][0]) else p4
    t_low = _rp(p3.price)
    # 空頭第4浪反彈壓：反彈 W3 跌幅的黃金分割；高過第1浪低＝已違反不重疊，不列
    w4_press = {
        f"W4反彈壓 {r:.3f}": _rp(p3.price + r * w3_drop)
        for r in _RETRACE
        if p3.price + r * w3_drop < p1.price
    }
    w5 = _w5_targets(eff_w4.price, p0.price, p3.price, w1_drop, w3_drop, bull=False)
    # 收盤已跌破第 3 浪低＝第 5 浪已在走，不准再停在「第4浪反彈壓」
    w5_live = last_close < p3.price and eff_w4.idx < n - 1
    p5_now: Optional[Pivot] = None
    if w5_live:
        lows_after = df["low"].iloc[eff_w4.idx + 1:].astype(float).values
        i5 = eff_w4.idx + 1 + int(np.argmin(lows_after))
        p5_now = Pivot(i5, str(dates_fmt[i5]), float(lows_after[i5 - eff_w4.idx - 1]), "L")
        legal = [row for row in w5 if row[1] < last_close * 0.997]
        if not legal:
            span03 = abs(p0.price - p3.price)
            ext = [
                ("W5延伸_1.618xW1", _rp(eff_w4.price - 1.618 * w1_drop), "1.618倍W1", "延伸區（1.618 × W1）"),
                ("W5延伸_1.00×(0→3)", _rp(eff_w4.price - span03), "1.00×(0→3)", "延伸區（1.000 × (0)→(3) 總幅度）"),
            ]
            w5 = w5 + sorted((r for r in ext if 0 < r[1] < last_close * 0.997), key=lambda r: -r[1])
    leg_reports = [
        WaveLegReport("空頭第 1 浪", p0, p1, w1_subs, f"-{fmt_px(w1_drop)} 點", w1_desc),
        WaveLegReport("空頭第 2 浪反彈", p1, p2, w2_subs, f"反彈 {w2_retrace*100:.1f}%", w2_desc),
        WaveLegReport("空頭第 3 浪主跌", p2, p3, w3_subs, f"-{fmt_px(w3_drop)} 點", w3_desc),
        WaveLegReport(
            "空頭第 4 浪反彈" + ("" if w5_live else "(現況)"), p3, eff_w4, w4_subs, f"受制 W1 低點 {fmt_px(p1.price)}", w4_desc
        ),
    ]
    major = [("(0)起跌", p0), ("(1)", p1), ("(2)", p2), ("(3)", p3), ("(4)反彈", eff_w4)]
    if w5_live and p5_now is not None:
        w5_subs, w5_desc = extract_confirmed_subwaves(df, eff_w4, p5_now, "5", "impulse", bull=False)
        leg_reports.append(WaveLegReport(
            "空頭第 5 浪延伸(現況)", eff_w4, p5_now, w5_subs,
            f"-{fmt_px(eff_w4.price - p5_now.price)} 點（已收破 W3 低 {fmt_px(p3.price)}）",
            w5_desc or f"自 (4) {fmt_px(eff_w4.price)} 下殺至 {fmt_px(p5_now.price)}，末段測底中",
        ))
        major.append(("(5)測底", p5_now))
    phase = "第 5 浪延伸／末段測底" if w5_live else "第 4 浪反彈壓力區・防第 5 浪"
    chart_summary = [
        f"情境預估：空頭五浪下殺結構（{phase}）",
        f"空頭結構：{p0.date_str}({fmt_px(p0.price)}) → (1){fmt_px(p1.price)} → (2){fmt_px(p2.price)} → (3){fmt_px(p3.price)} → (4){fmt_px(eff_w4.price)}"
        + (f" → (5){fmt_px(p5_now.price)}" if p5_now is not None else ""),
        f"當前細微：{w4_desc}",
        ("下方滿足區：" if w5_live else f"下方風險區：前低 {fmt_px(t_low)}")
        + "".join(f" → {short} {fmt_px(v)}" for _, v, short, _ in (w5 if w5_live else w5[:1]))
        + f"（站回 {fmt_px(p1.price)} 空頭取消）",
    ]
    report_lines = [
        f"【{stock_id} {stock_name}｜空頭五浪結構警示（基準日 {last_date} 收 {fmt_px(last_close)}）】",
        (
            f"■ 總體定性：空頭五浪推動結構，收盤已跌破第 3 浪低 {fmt_px(t_low)}，目前處於「第 5 浪延伸／末段測底」"
            if w5_live
            else f"■ 總體定性：空頭五浪推動結構，目前處於「第 4 浪反彈壓力區」，尚未站回空頭第 1 浪低點 {fmt_px(p1.price)} 前仍防末跌第 5 浪"
        ),
        "",
    ]
    for lr in leg_reports:
        report_lines.append(
            f"• {lr.wave_name}｜{lr.start_piv.date_str}({fmt_px(lr.start_piv.price)}) → {lr.end_piv.date_str}({fmt_px(lr.end_piv.price)})｜{lr.ratio_note}"
        )
        report_lines.append(f"  └ 細微波：{lr.structure_note}")
    report_lines.extend(
        [
            "",
            f"■ 下方支撐與滿足區測算：前低 {fmt_px(t_low)}" + "".join(f" → {short} {fmt_px(v)}" for _, v, short, _ in w5),
            f"■ 空頭失效線：帶量站回 {fmt_px(p1.price)} 元之上，空頭推動浪宣告化解",
            FOOTER,
        ]
    )
    flips = (
        [
            f"反彈站回前低 {fmt_px(t_low)} → 第 5 浪可能已見底，改看 A-B-C 反彈",
            f"帶量站回第 1 浪低 {fmt_px(p1.price)} → 空頭推動浪化解",
        ]
        if w5_live
        else [
            f"反彈受壓、再破前低 {fmt_px(t_low)} → 第 5 浪下殺展開",
            f"帶量站回第 1 浪低 {fmt_px(p1.price)} → 空頭推動浪化解",
        ]
    )
    return WaveAnalysisResult(
        mode="IMPULSE_BEAR",
        title_badge="空頭推動浪警示（第5浪延伸／末段測底）" if w5_live else "空頭推動浪警示（第4浪反彈壓）",
        confidence_note="空頭三鐵律成立",
        anchor_start=p0,
        major_pivots=major,
        active_sub_pivots=leg_reports[-1].sub_waves,
        all_leg_reports=leg_reports,
        fib_levels=w4_press,
        targets={"前低測試": t_low, **{key: v for key, v, _, _ in w5}},
        invalidation_price=p1.price,
        vol_zone=vol_zone,
        chart_summary_lines=chart_summary,
        detailed_report_text="\n".join(report_lines),
        stage_lines=[
            f"空頭推動浪（三鐵律成立）・現況{phase}"
            + (f"（已收破第 3 浪低 {fmt_px(t_low)}）" if w5_live else ""),
        ],
        anchor_note=f"(0) 起跌 {p0.date_str} {fmt_px(p0.price)}｜W3 跌破 W1 低 {fmt_px(p1.price)}",
        flip_lines=flips,
    )


def _anchor_seq(pivs: List[Pivot], n: int, kind: str) -> List[Pivot]:
    recent_cut = max(0, n - 95)
    pool = [p for p in pivs if p.kind == kind and p.idx >= recent_cut] or [
        p for p in pivs if p.kind == kind
    ]
    if not pool:
        return []
    if kind == "L":
        w0 = min(pool, key=lambda p: p.price)
    else:
        w0 = max(pool, key=lambda p: p.price)
    return [p for p in pivs if p.idx >= w0.idx]


def _gentle_trend_broken(df: pd.DataFrame) -> str:
    """最緩和上升切線：近段兩個擺動低點連線，收盤有效跌破就記一筆。"""
    if len(df) < 25:
        return ""
    lows = df["low"].astype(float).values
    closes = df["close"].astype(float).values
    swings: List[Tuple[int, float]] = []
    for i in range(2, len(df) - 2):
        if lows[i] <= min(lows[i - 2:i]) and lows[i] <= min(lows[i + 1:i + 3]):
            swings.append((i, float(lows[i])))
    rising = [(i, p) for i, p in swings[-6:] if not swings or True]
    pairs = []
    for a, b in zip(rising, rising[1:]):
        if b[0] > a[0] and b[1] > a[1]:
            pairs.append((a, b, (b[1] - a[1]) / (b[0] - a[0])))
    if not pairs:
        return ""
    (a, b, slope) = min(pairs, key=lambda t: t[2])
    last = len(df) - 1
    line = b[1] + slope * (last - b[0])
    if closes[last] < line * 0.995 and float(df["high"].iloc[-1]) <= float(df["high"].iloc[-20:].max()) * 1.01:
        return f"最緩和切線 {fmt_px(line)} 已有效跌破，高檔微過高也當失敗第5波／做頭"
    return f"最緩和切線約 {fmt_px(line)}，收盤仍在線上"


def _wave4_soft_band(res: WaveAnalysisResult, fibs: Dict[str, float]) -> Optional[Tuple[float, float]]:
    """次級第 4 浪柔光帶。只收落在 W4 0.382～0.500 的 3-iv；碰不到就用這兩條回測，不抓主浪 (0)。"""
    lo = hi = None
    for key, val in fibs.items():
        ks = str(key)
        if "W4" not in ks:
            continue
        if "0.382" in ks:
            hi = float(val)
        elif "0.500" in ks:
            lo = float(val)
    band = (lo, hi) if lo is not None and hi is not None and hi > lo else None
    for leg in res.all_leg_reports or []:
        subs = list(getattr(leg, "sub_waves", None) or [])
        for i, (lab, piv) in enumerate(subs):
            if not str(lab).endswith("3-iv"):
                continue
            prev = subs[i - 1][1] if i else None
            lo_p = min(float(piv.price), float(prev.price) if prev is not None else float(piv.price))
            hi_p = max(float(piv.price), float(prev.price) if prev is not None else float(piv.price))
            if hi_p <= lo_p:
                continue
            if band is None:
                return (lo_p, hi_p)
            if lo_p >= band[0] * 0.97 and hi_p <= band[1] * 1.03:
                return (lo_p, hi_p)
    return band


def attach_huang_face(res: WaveAnalysisResult, df: pd.DataFrame) -> None:
    """黃培碩模組寫進 res.face，給診斷框與三劇本。沒有數字的項目留空，不准填假價。"""
    if df is None or len(df) < 5:
        return
    hi_i = int(df["high"].astype(float).values.argmax())
    peak = float(df["high"].iloc[hi_i])
    trough = float(df["low"].iloc[hi_i:].min()) if hi_i < len(df) else float(df["low"].min())
    crisis = _rp(trough + 0.8 * (peak - trough)) if peak > trough else None
    close = float(df["close"].iloc[-1])
    tail = df.tail(60)
    lo = float(tail["low"].min())
    hi = float(tail["high"].max())
    pos = (close - lo) / (hi - lo) if hi > lo else 0.5
    filters: List[str] = []
    prev_c = float(df["close"].iloc[-2]) if len(df) > 1 else close
    day_chg = (close - prev_c) / prev_c if prev_c else 0.0
    if 0.40 <= pos <= 0.60 and day_chg > -0.07:
        filters.append("區間中段，風險報酬差")
    w4 = res.wave4_state
    p3 = None
    for lab, piv in res.major_pivots or []:
        if str(lab).startswith("(3"):
            p3 = float(piv.price)
    if w4 is not None and w4.subs:
        lows = [float(p.price) for _, p in w4.subs if getattr(p, "kind", "") == "L"]
        highs = [float(p.price) for _, p in w4.subs if getattr(p, "kind", "") == "H"]
        if lows and highs:
            drop = (p3 if p3 else peak) - min(lows)
            bounce = max(highs) - min(lows)
            if drop > 0 and bounce / drop < 0.382:
                filters.append("A 波弱彈未過 38.2%，防延伸成 9 段")
    weekly = ""
    try:
        w = df.copy()
        w["date"] = pd.to_datetime(w["date"])
        w = w.set_index("date").resample("W-FRI").agg(
            high=("high", "max"), low=("low", "min"), close=("close", "last")
        ).dropna()
        w = w.tail(156)
        if len(w) >= 20:
            weekly = f"週線近 {len(w)} 根（約 {len(w) / 52:.1f} 年）當獨立脈動；五大波加 ABC 結束即斷開歸零"
    except Exception:
        weekly = ""
    soft_tag = "[5浪後僅限搶B彈]" if "五浪完成" in str(res.title_badge) else "[中繼起漲觀察]"
    fibs = res.fib_levels or {}
    soft = _wave4_soft_band(res, fibs)
    boundary = None
    if w4 is not None and w4.subs:
        lows = [p for lab, p in w4.subs if "分界" in lab or p.kind == "L"]
        if lows:
            boundary = float(lows[-1].price if hasattr(lows[-1], "price") else lows[-1][1] if False else lows[-1].price)
    if boundary is None and res.major_pivots:
        for lab, piv in reversed(res.major_pivots):
            if "4" in str(lab):
                boundary = float(piv.price)
                break
    recent_hi = df["high"].astype(float).iloc[-15:]
    under_p3 = recent_hi[recent_hi < (p3 - 1 if p3 else recent_hi.max() + 1)]
    reb_hi = float(under_p3.max()) if len(under_p3) else (float(recent_hi.max()) if len(recent_hi) else None)
    vol_hi = float(res.vol_zone[2]) if res.vol_zone and len(res.vol_zone) >= 3 else None
    down_tgt = []
    for k, v in fibs.items():
        if float(v) < close:
            down_tgt.append(float(v))
    down_tgt = sorted(set(round(v, 1) for v in down_tgt), reverse=True)[:2]
    down_s = " / ".join(fmt_px(v) for v in down_tgt)
    scripts = [
        (
            "甲〔主觀察〕",
            "跌破短線分界" if boundary else "短線分界未定",
            (f"破 {fmt_px(boundary)} 回測 {down_s}｜未止穩不接刀" if boundary and down_s else "未止穩不接刀"),
        ),
        (
            "乙〔次觀察〕",
            "分界之上、上緣未破" if boundary and reb_hi else "區間未定",
            (f"{fmt_px(boundary)}～{fmt_px(reb_hi)} 寬幅三角｜區間內不追價" if boundary and reb_hi else "區間內不追價"),
        ),
        (
            "丙〔條件翻多〕",
            "帶量站回前波高" if (vol_hi or p3) else "上緣未定",
            (
                (
                    "破 " + " / ".join(fmt_px(v) for v in [vol_hi, p3] if v)
                    + (
                        " 才啟動第5浪｜帶量站穩前不提前追價"
                        if str(getattr(res, "mode", "")) in ("IMPULSE_BULL", "IMPULSE_BEAR")
                        else " 有效突破區間上緣確認轉強｜帶量站穩前不提前追價"
                    )
                )
                if (vol_hi or p3)
                else "有效突破區間上緣確認轉強｜帶量站穩前不提前追價"
            ),
        ),
    ]
    lights: List[str] = []
    gentle = _gentle_trend_broken(df)
    if "跌破" in gentle:
        lights.append(gentle)
    if "五浪完成" in res.title_badge and "跌破" in gentle:
        lights.append("五浪走完又破最緩和軌")
    res.face = {
        "crisis": crisis,
        "crisis_from": (peak, trough),
        "weekly": weekly,
        "soft": soft,
        "soft_tag": soft_tag,
        "filters": filters,
        "scripts": scripts,
        "lights": lights,
        "gentle": gentle,
        "pos": pos,
        "boundary": boundary,
        "degree": "大級第4浪" if res.mode == "IMPULSE_BULL" and not str(res.title_badge).startswith("兩") else res.title_badge,
    }


def _wilder_rsi(closes: Sequence[float], period: int = 14) -> List[float]:
    """標準 Wilder 平滑 RSI。第一段用前 period 根漲跌均值當種子，其後遞推。"""
    if len(closes) < period + 1:
        return []
    diffs = [float(closes[i]) - float(closes[i - 1]) for i in range(1, len(closes))]
    gains = [max(d, 0.0) for d in diffs]
    losses = [max(-d, 0.0) for d in diffs]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    def _rsi(gain: float, loss: float) -> float:
        if loss <= 0:
            return 100.0
        return 100.0 - 100.0 / (1.0 + gain / loss)

    out = [_rsi(avg_gain, avg_loss)]
    for i in range(period, len(diffs)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        out.append(_rsi(avg_gain, avg_loss))
    return out


def _no_top_divergence(closes: Sequence[float]) -> bool:
    """價創新高但 Wilder 14 期 RSI 沒跟上，才算頂背離。回 True 代表沒有背離。"""
    if len(closes) < 30:
        return True
    window, older = closes[-12:], closes[-24:-12]
    if max(window) <= max(older):
        return True
    rsis = _wilder_rsi(closes, 14)
    if len(rsis) < 16:
        return True
    rsi_now = max(rsis[-12:])
    rsi_old = max(rsis[-24:-12]) if len(rsis) >= 24 else max(rsis[:-12])
    return not (rsi_now < rsi_old)


def _pivot_prefixed(labeled: Sequence[Tuple[str, Any]], prefixes: Sequence[str]) -> Any:
    """標籤可以帶中文後綴。(3) 不誤吃 (3-2)；(3-2) 只在明確列入時才當分界後備。"""
    for pref in prefixes:
        for lab, piv in labeled:
            text = str(lab).strip()
            if text == pref or (pref.startswith("(") and text.startswith(pref)):
                if pref == "(3)" and text.startswith("(3-"):
                    continue
                return piv
    return None


def apply_extended_wave(res: WaveAnalysisResult, df: pd.DataFrame) -> None:
    """帶量站上 1.618 倍、沒有頂背離、高檔已有次級第 4 小波，才切延伸浪。"""
    if df is None or len(df) < 8 or "volume" not in df.columns:
        return
    close = float(df["close"].iloc[-1])
    vol = float(df["volume"].iloc[-1])
    base = 0.0
    labeled = [(str(lab), piv) for lab, piv in (res.major_pivots or [])]
    p0 = _pivot_prefixed(labeled, ("(0)", "0"))
    p1 = _pivot_prefixed(labeled, ("(1)", "1"))
    p4 = _pivot_prefixed(labeled, ("(4)", "4", "(3-2)"))
    if p0 is not None and p1 is not None and p4 is not None:
        span = float(p1.price) - float(p0.price)
        if span > 0:
            base = float(p4.price)
    hit = 0.0
    for key, val in (res.targets or {}).items():
        if "1.618" in str(key):
            hit = float(val)
            break
    if hit <= 0 and base > 0 and p0 is not None and p1 is not None:
        hit = base + 1.618 * (float(p1.price) - float(p0.price))
    if hit <= 0 or close <= hit or base <= 0:
        return
    mv5 = float(df["volume"].astype(float).iloc[-6:-1].mean())
    live = "is_live" in df.columns and str(df["is_live"].iloc[-1]).lower() == "true"
    if live:
        from main_force_intent import project_session_volume

        vol = project_session_volume(vol)
    if mv5 <= 0 or vol < 1.2 * mv5:
        return
    if not _no_top_divergence([float(x) for x in df["close"].astype(float).tolist()]):
        res.w5_divergence_warn = "第5浪行進中，Wilder RSI 頂背離。移動防守上移，不是賣訊"
        return
    sub4 = 0.0
    upper = base + (close - base) * 0.62
    for lab, piv in res.active_sub_pivots or []:
        if "4" not in str(lab):
            continue
        px = float(getattr(piv, "price", 0) or 0)
        if upper <= px < close:
            sub4 = px
    if sub4 <= 0:
        return
    unit = (hit - base) / 1.618
    if unit <= 0:
        return
    res.extended = True
    res.targets = dict(res.targets or {})
    res.targets["2.000x"] = round(base + 2.0 * unit, 4)
    res.targets["2.618x"] = round(base + 2.618 * unit, 4)
    res.targets["3.618x"] = round(base + 3.618 * unit, 4)
    res.trailing_stop = sub4
    if "延伸浪" not in " ".join(res.stage_lines or []):
        res.stage_lines.append(
            f"延伸浪：帶量站上 1.618 倍 {fmt_px(hit)}，次級第4浪 {fmt_px(sub4)} 為移動停利"
        )


def guard_ex_rights(res: WaveAnalysisResult, df: pd.DataFrame) -> None:
    """除權息跳空在判定層拿掉破防與空頭起跌，不只加註。"""
    if df is None or len(df) < 2:
        return
    prev = float(df["close"].iloc[-2])
    last = float(df["close"].iloc[-1])
    if prev <= 0 or abs(last / prev - 1.0) < 0.02:
        return
    inv = float(res.invalidation_price or 0)
    old_scale = inv > 0 and abs(inv - prev) / prev < 0.12 and last < inv
    bear_gap = res.mode == "IMPULSE_BEAR" and last < prev * 0.9
    if not old_scale and not bear_gap:
        return
    if old_scale or bear_gap:
        res.invalidation_price = None
    if res.mode == "IMPULSE_BEAR":
        res.mode = "EX_RIGHTS_HOLD"
        res.title_badge = "除權息跳空・非破防"
    note = "除權息跳空已在判定層排除破防與空頭起跌"
    if note not in (res.stage_lines or []):
        res.stage_lines.insert(0, note)


def analyze_wave_structure(
    df: pd.DataFrame,
    stock_id: str = "",
    stock_name: str = "",
    disposition: Optional[DispositionInfo] = None,
    **_kwargs,
) -> WaveAnalysisResult:
    df = _normalize_ohlcv(df)
    if _kwargs.get("ex_rights_rows") is not None:
        from wave_price_basis import structure_frame

        as_of = None
        if len(df) and "date" in df.columns:
            as_of = str(df["date"].iloc[-1])
        df = structure_frame(df, _kwargs.get("ex_rights_rows") or [], as_of_date=as_of)
    res_structure = df
    if _kwargs.get("open_is_ref"):
        _px_digits.set(2)
    index_token = _index_px.set(str(stock_id or "").upper() in _INDEX_IDS)
    try:
        return _analyze_wave_structure_body(df, stock_id, stock_name, disposition, _kwargs)
    finally:
        _index_px.reset(index_token)


def _analyze_wave_structure_body(df, stock_id, stock_name, disposition, _kwargs):
    res = _analyze_core(df, stock_id, stock_name, disposition)
    res.open_is_ref = bool(_kwargs.get("open_is_ref"))
    try:
        from wave_pipeline import route_layers

        res = route_layers(res, df, _kwargs.get("bars60"), stock_id, stock_name, disposition)
    except Exception:
        pass
    if _kwargs.get("ex_dividend"):
        guard_ex_rights(res, df)
    try:
        apply_extended_wave(res, df)
    except Exception:
        pass
    res.disposition = disposition
    for ln in disposition_stage_lines(disposition):
        res.stage_lines.insert(1 if res.stage_lines else 0, ln)
    if len(df) >= 6:
        lv: Dict[str, float] = dict(res.fib_levels or {})
        if res.invalidation_price:
            lv["失效線"] = float(res.invalidation_price)
        mf_kw = {"open_is_ref": True} if _kwargs.get("open_is_ref") else {}
        res.main_force = analyze_main_force_and_naked_k(df, disposition, support_levels=lv, **mf_kw)
        mf = res.main_force
        res.stage_lines.append(f"主力心態：{mf.tag}｜{mf.detail}")
        try:
            from main_force_intent import read_tape

            res.tape_note = read_tape(df, ex_dividend=bool(_kwargs.get("ex_dividend")))
            if res.tape_note:
                res.stage_lines.append(res.tape_note)
        except Exception:
            res.tape_note = ""
        if mf.bias == "bearish_warn":
            res.flip_lines.append(f"{mf.tag}未解除前 → 量價先以防守看待")
    res.open_is_ref = bool(_kwargs.get("open_is_ref"))
    try:
        from wave_plan_v7 import apply_v7

        apply_v7(res, df, disposition)
    except Exception:
        pass
    try:
        from main_force_intent import apply_intent

        apply_intent(res, df, disposition, bool(_kwargs.get("open_is_ref")))
    except Exception:
        pass
    try:
        from dual_scenario import build_dual_scenario, reached_marks

        close = float(df["close"].iloc[-1])
        res.dual_scenario = build_dual_scenario(res, close)
        res.reached_marks = reached_marks(res, close)
    except Exception:
        pass
    res.open_is_ref = bool(_kwargs.get("open_is_ref"))
    try:
        from face_guard import apply_structure_guard

        apply_structure_guard(res, df)
    except Exception:
        pass
    if not res.anchor_note:
        res.anchor_note = (
            f"(0) {res.anchor_start.date_str} {fmt_px(res.anchor_start.price)}"
            if res.anchor_start is not None
            else "未過起點三階段，不定 (0)"
        )
    try:
        res.detailed_report_text = compose_report(res, df, stock_id, stock_name)
    except Exception:
        pass
    try:
        backfill_sparse_subwaves(res, df, list(_kwargs.get("bars60") or []))
    except Exception:
        pass
    try:
        attach_huang_face(res, df)
    except Exception:
        pass
    try:
        from face_guard import apply_script_guard

        apply_script_guard(res, df)
        from face_guard import align_lower_rail

        align_lower_rail(res)
    except Exception:
        pass
    res.structure_df = df
    try:
        attach_structure_reference_pivots(res, df)
    except Exception:
        pass
    return res


def _sparse_prefix(name: str) -> str:
    text = str(name or "").replace(" ", "")
    for n in ("5", "4", "3", "2", "1"):
        if f"第{n}" in text:
            return n
    for token, key in (("A波", "a"), ("A浪", "a"), ("B波", "b"), ("B浪", "b"), ("C波", "c"), ("C浪", "c")):
        if token in text:
            return key
    return ""


def _sparse_zz_pct(seg: Sequence[Dict[str, Any]]) -> float:
    """ZigZag 門檻＝max(1.5%, 1.5×ATR14/收)。ATR 不穩就退回 2%。"""
    if len(seg) < 16:
        return 0.02
    prev = float(seg[0].get("c") or seg[0].get("h") or 0)
    trs: List[float] = []
    for bar in seg[1:]:
        high = float(bar.get("h") or 0)
        low = float(bar.get("l") or 0)
        close = float(bar.get("c") or high or prev)
        trs.append(max(high - low, abs(high - prev), abs(low - prev)))
        prev = close
    atr = sum(trs[-14:]) / 14.0
    close = float(seg[-1].get("c") or 0)
    if atr <= 0 or close <= 0:
        return 0.02
    return max(0.015, 1.5 * atr / close)


def _keep_significant_turns(use: List[Tuple[Any, ...]], limit: int = 4) -> List[Tuple[Any, ...]]:
    """轉折太多時留最新一根，其餘依振幅挑，不准直接切掉尾端。再去掉連續同向。"""
    if len(use) <= limit:
        picked = list(use)
    else:
        last = use[-1]
        rest = list(use[:-1])

        def _amp(i: int) -> float:
            prev = rest[i - 1][1] if i else use[0][1]
            return abs(float(rest[i][1]) - float(prev))

        rank = sorted(range(len(rest)), key=lambda i: (_amp(i), rest[i][0]), reverse=True)
        chosen = {i for i in rank[: max(0, limit - 1)]}
        picked = [rest[i] for i in range(len(rest)) if i in chosen]
        picked.append(last)
        picked.sort(key=lambda item: item[0])
    out: List[Tuple[Any, ...]] = []
    for item in picked:
        if out and out[-1][2] == item[2]:
            out[-1] = item
            continue
        out.append(item)
    return out


def backfill_sparse_subwaves(res: WaveAnalysisResult, df: pd.DataFrame, bars60: Sequence[Dict[str, Any]]) -> None:
    """日 K 太短或拆不出子浪時，用涵蓋該段的 60 分 K 補子浪。1～5、空 1～5、A/B/C 都補。直線段不硬畫。"""
    if not bars60 or df is None or len(df) < 5:
        return
    from wave_confirm_60m import zigzag

    dates = pd.to_datetime(df["date"]).dt.strftime("%Y%m%d")
    day_idx = {str(dates.iloc[i]): i for i in range(len(df))}
    for leg in res.all_leg_reports or []:
        name = str(leg.wave_name)
        prefix = _sparse_prefix(name)
        if not prefix:
            continue
        named = {str(lab) for lab, _ in (leg.sub_waves or [])}
        if {"2-a", "2-b", "2-c"} <= named and len(leg.sub_waves or []) == 3:
            continue
        short = int(leg.end_piv.idx) - int(leg.start_piv.idx) <= 9
        if len(leg.sub_waves or []) >= 3 and not short:
            continue
        d0 = str(dates.iloc[int(leg.start_piv.idx)])
        d1 = str(dates.iloc[min(int(leg.end_piv.idx), len(df) - 1)])
        seg = [b for b in bars60 if d0 <= str(b.get("t") or "")[:8] <= d1]
        if len(seg) < 8:
            continue
        turns = zigzag(seg, _sparse_zz_pct(seg))
        if len(turns) < 4:
            continue
        if len(leg.sub_waves or []) >= 3 and len(turns) <= len(leg.sub_waves) + 1:
            continue
        prices = [float(p) for _i, p, _k in turns]
        net = max(abs(prices[-1] - prices[0]), 1e-6)
        bounce = max(abs(b - a) for a, b in zip(prices, prices[1:]))
        if bounce < max(net * 0.12, prices[0] * 0.015):
            continue
        roman = ["a", "b", "c", "d", "e"] if prefix == "2" else ["i", "ii", "iii", "iv", "v"]
        use = _keep_significant_turns(list(turns[1:-1]), 4)
        subs = []
        for ki, px, kd in use:
            t = str(seg[ki].get("t") or "")
            day = t[:8]
            base = day_idx.get(day, int(leg.start_piv.idx))
            minute = (int(t[8:10]) * 60 + int(t[10:12]) - 9 * 60) if len(t) >= 12 else 0
            frac = max(0.0, min(0.8, minute / (4.5 * 60) * 0.8))
            idx = float(base) + frac
            if idx <= float(leg.start_piv.idx) + 0.02 or idx >= float(leg.end_piv.idx) - 0.02:
                continue
            if subs and (idx <= float(subs[-1][1].idx) or kd == subs[-1][1].kind):
                continue
            subs.append((f"{prefix}-{roman[min(len(subs), len(roman) - 2)]}", Pivot(
                idx, f"{day[4:6]}/{day[6:8]}" if len(day) == 8 else "", float(px), kd,
            )))
        while subs and subs[-1][1].kind == leg.end_piv.kind:
            subs.pop()
        end_lab = f"{prefix}-{roman[min(len(subs), len(roman) - 1)]}"
        subs.append((end_lab, leg.end_piv))
        kinds = [p.kind for _lab, p in subs]
        ordered = all(float(b.idx) > float(a.idx) for (_la, a), (_lb, b) in zip(subs, subs[1:]))
        alternate = all(a != b for a, b in zip(kinds, kinds[1:]))
        if len(subs) >= 3 and ordered and alternate:
            leg.sub_waves = subs


def _hl(p: Pivot) -> str:
    return "高" if p.kind == "H" else "低"


def _leg_lines(res: WaveAnalysisResult) -> List[str]:
    out: List[str] = []
    for lr in res.all_leg_reports:
        out.append(
            f"• {lr.wave_name}｜{lr.start_piv.date_str} {_hl(lr.start_piv)} {fmt_px(lr.start_piv.price)} → "
            f"{lr.end_piv.date_str} {_hl(lr.end_piv)} {fmt_px(lr.end_piv.price)}｜{lr.ratio_note}"
        )
        out.append(f"  └ 細微波：{lr.structure_note}")
    return out


def compose_report(
    res: WaveAnalysisResult, df: pd.DataFrame, stock_id: str = "", stock_name: str = ""
) -> str:
    """文字三段：目前浪級與位階／回測防守與上方壓力關卡／結構翻轉條件；結尾一行警語。"""
    if not res.stage_lines:
        return res.detailed_report_text
    df = _normalize_ohlcv(df)
    last_d = pd.to_datetime(df["date"]).dt.strftime("%m/%d").iloc[-1] if len(df) else ""
    last_c = float(df["close"].iloc[-1]) if len(df) else 0.0
    head = f"【{stock_id} {stock_name}｜{last_d} 收 {fmt_close(last_c)}】".replace("  ", " ")
    lines = [head, "【目前浪級與位階】", *res.stage_lines, *_leg_lines(res)]
    intent = getattr(res, "intent", None)
    if intent is not None and intent.lines:
        lines.append("【主力意圖判讀（裸K＋價量）】")
        lines.extend(intent.lines)
    lines.append("【回測防守與上方壓力關卡】")
    # 依最新收盤滾動分上下：上＝壓力／目標，下＝回測防守；同價只列一次
    seen: List[float] = []
    lv: List[Tuple[str, float]] = []
    for k, v in list(res.fib_levels.items()) + list(res.targets.items()):
        if any(abs(v - x) <= max(abs(v), 1e-6) * 0.002 for x in seen):
            continue
        seen.append(v)
        name = str(k)
        inv_px = float(res.invalidation_price or 0)
        if inv_px and abs(float(v) - inv_px) <= max(abs(inv_px), 1.0) * 0.004:
            name = "失效線"
        elif name == "下看風險目標":
            continue
        lv.append((name, float(v)))
    above = sorted((t for t in lv if t[1] > last_c), key=lambda t: t[1])
    below = sorted((t for t in lv if t[1] <= last_c), key=lambda t: -t[1])
    risk = [(k, v) for k, v in below if any(tok in k for tok in ("目標", "1.0x", "等幅"))]
    below = [(k, v) for k, v in below if (k, v) not in risk]
    if any("尚未展開" in str(x) for x in res.stage_lines):
        above = [(k.replace("B回測", "預估回撤"), v) for k, v in above]
        below = [(k.replace("B回測", "預估回撤"), v) for k, v in below]
    if above:
        lines.append("上方壓力：" + " → ".join(f"{k} {fmt_px(v)}" for k, v in above))
    if below:
        lines.append("回測防守：" + " → ".join(f"{k} {fmt_px(v)}" for k, v in below))
    if risk:
        lines.append("下看風險目標 " + "、".join(fmt_px(v) for _k, v in risk))
    if res.vol_zone:
        vd, vlo, vhi = res.vol_zone
        lines.append(f"爆量區（{vd}）：{fmt_px(vlo)}～{fmt_px(vhi)}")
    if res.invalidation_price:
        lines.append(f"失效線：{fmt_px(float(res.invalidation_price))}")
    if res.flip_lines:
        lines.append("【結構翻轉條件】")
        lines.extend(f"· {t}" for t in res.flip_lines)
    try:
        from wave_plan_v7 import plan_text_lines

        plan_lines = plan_text_lines(res)
    except Exception:
        plan_lines = []
    if plan_lines:
        lines.append("【持股週期與上下雙向防守】")
        lines.extend(f"· {t}" for t in plan_lines)
    lines.append(FOOTER)
    return "\n".join(lines)


RECENT_W0_BARS = 95
YEAR_W0_BARS = 250


def _bear_hit_score(res: WaveAnalysisResult, n: int) -> Tuple[float, int, int]:
    """主跌跨度優先（避免後到小高點覆蓋），同分再比近端轉折。"""
    pivs = [p for _, p in (res.major_pivots or [])]
    if not pivs:
        return (0.0, -1, 0)
    last_i = max(p.idx for p in pivs)
    span = max(p.price for p in pivs) - min(p.price for p in pivs)
    if last_i >= n - BEAR_COVER_BARS:
        span *= 1.15
    return (float(span), int(last_i), len(pivs))


def _retain_near_end_pivots(seq: List[Pivot], raw: Sequence[Pivot], n: int) -> List[Pivot]:
    """collapse 若裁掉近端轉折，從原始 ZigZag 補回，讓主跌骨架接到 as_of。"""
    if not seq:
        return list(seq)
    last = seq[-1]
    extra = [p for p in raw if p.idx > last.idx]
    if not extra or last.idx >= n - 5:
        return list(seq)
    out = list(seq)
    for p in extra:
        if p.kind == out[-1].kind:
            if (p.kind == "H" and p.price > out[-1].price) or (p.kind == "L" and p.price < out[-1].price):
                out[-1] = p
        else:
            out.append(p)
    return out


def _skip_bear_w3_internals(seq: List[Pivot]) -> List[Pivot]:
    """W2 之後的 HLHL 若為 W3 內部淺反彈，且中間高點會被誤當成重疊 W1 的 W4，才收成單一主跌低。"""
    if len(seq) < 6 or seq[1].kind != "L":
        return list(seq)
    w1 = seq[1]
    pts = list(seq)
    i = 2
    while i <= len(pts) - 4:
        p0, p1, p2, p3 = pts[i], pts[i + 1], pts[i + 2], pts[i + 3]
        drop = p0.price - p1.price
        retr = (p2.price - p1.price) / drop if drop > 0 else 99.0
        if (
            p0.kind == "H"
            and p1.kind == "L"
            and p2.kind == "H"
            and p3.kind == "L"
            and p3.price < p1.price
            and p2.price < p0.price
            and p2.price >= w1.price
            and retr <= W3_INTERNAL_RETRACE_MAX + 1e-12
        ):
            pts = pts[: i + 1] + [p3] + pts[i + 4 :]
            continue
        i += 1
    return pts


def _tag_seven_segments(res: WaveAnalysisResult, seq: Sequence[Pivot], df: pd.DataFrame) -> None:
    tag = seven_segment_tag(
        [(p.idx, float(p.price)) for p in seq],
        last_idx=len(df) - 1, last_close=float(df["close"].iloc[-1]),
    )
    if tag and tag not in res.wave_rule_tags:
        res.wave_rule_tags = list(res.wave_rule_tags) + [tag]


def _wave4_in_progress(
    df: pd.DataFrame,
    scales: Sequence[Tuple[float, float]],
    stock_id: str,
    stock_name: str,
    disp: Optional[DispositionInfo],
) -> Optional[WaveAnalysisResult]:
    """近窗找不到起點時，52 週內較早的 (0) 也試。只收 (3) 落在近窗、第 5 浪尚未出轉折、
    (4) 仍在 W3 的 0.618 回測帶內的合規多頭推動；其餘照舊退回箱型。"""
    n = len(df)
    year_cut = max(0, n - YEAR_W0_BARS)
    recent_cut = max(0, n - RECENT_W0_BARS)
    for pct_t, atr_m in scales:
        pivs = collapse_composite_corrections(extract_adaptive_zigzag(df, pct_thresh=pct_t, atr_mult=atr_m))
        hit: Optional[WaveAnalysisResult] = None
        for w0 in [p for p in pivs if p.kind == "L" and year_cut <= p.idx < recent_cut]:
            seq = [p for p in pivs if p.idx >= w0.idx]
            if len(seq) >= 6:
                continue
            res = _try_bull_impulse(
                df, seq, stock_id, stock_name, prior=[p for p in pivs if p.idx < w0.idx], disp=disp,
            )
            if res is None or res.mode != "IMPULSE_BULL":
                continue
            p2, p3, p4 = (_major_by_tag(res, tag) for tag in ("(2)", "(3)", "(4)"))
            if p2 is None or p3 is None or p4 is None or p3.idx < recent_cut:
                continue
            w3 = float(p3.price) - float(p2.price)
            if w3 <= 0 or (float(p3.price) - float(p4.price)) / w3 > W4_BAND_MAX_RETRACE + 1e-9:
                continue
            hit = res
        if hit is not None:
            return hit
    return None


def _analyze_core(
    df: pd.DataFrame,
    stock_id: str = "",
    stock_name: str = "",
    disp: Optional[DispositionInfo] = None,
) -> WaveAnalysisResult:
    n = len(df)
    if n == 0:
        empty = pd.DataFrame(
            {"date": ["1970-01-01"], "open": [1], "high": [1], "low": [1], "close": [1], "volume": [0]}
        )
        return _fallback_vpa_box(empty, stock_id, stock_name, reason="無日K")
    vol_s = df["volume"].astype(float) if "volume" in df.columns else pd.Series(np.zeros(n))
    in_disp = [i for i in range(n) if _in_disp_window(df, i, disp)]
    if in_disp:
        # 處置分盤量縮不是沒人要：流動性改看處置前 20 日
        pre = vol_s.iloc[max(0, in_disp[0] - 20):in_disp[0]]
        avg_vol = float(pre.mean()) if len(pre) >= 5 else float(vol_s.tail(20).mean())
    else:
        avg_vol = float(vol_s.tail(20).mean())
    if n < 30 or avg_vol < 35:
        return _fallback_vpa_box(
            df, stock_id, stock_name, reason="近20日均量偏低或波動受限，不強套波浪"
        )

    # 由粗到細。近窗每個低點都試，留下最後一個成立的推動浪（現況第4浪）。
    # 指數鎖低波動階，與 headless SCALES["low"] 同一組。
    scales = _SCALES
    if str(stock_id or "").upper() in {"TWII", "OTC", "TWOII", "^TWII", "INDEX"}:
        scales = ((0.10, 1.8), (0.08, 1.5), (0.06, 1.3), (0.05, 1.1))
    major_hit: Optional[WaveAnalysisResult] = None
    gate_why: List[str] = []
    for pct_t, atr_m in scales:
        raw = extract_adaptive_zigzag(df, pct_thresh=pct_t, atr_mult=atr_m)
        pivs = collapse_composite_corrections(raw)
        recent_cut = max(0, n - 95)
        lows = [p for p in pivs if p.kind == "L" and p.idx >= recent_cut] or [
            p for p in pivs if p.kind == "L"
        ]
        impulse_hit: Optional[WaveAnalysisResult] = None
        for w0 in sorted(lows, key=lambda p: p.idx):
            seq = [p for p in pivs if p.idx >= w0.idx]
            prior = [p for p in pivs if p.idx < w0.idx]
            bull_res = _try_bull_impulse(
                df, seq, stock_id, stock_name, prior=prior, disp=disp, why_out=gate_why
            )
            if bull_res is None:
                continue
            _tag_seven_segments(bull_res, seq, df)
            if bull_res.mode == "IMPULSE_BULL":
                impulse_hit = bull_res
            elif major_hit is None and bull_res.mode == "MAJOR_WAVE2_PULLBACK":
                major_hit = bull_res
        if impulse_hit is not None:
            return impulse_hit
    if major_hit is not None:
        return major_hit

    for pct_t, atr_m in scales:
        raw = extract_adaptive_zigzag(df, pct_thresh=pct_t, atr_mult=atr_m)
        pivs = collapse_composite_corrections(raw)
        # 近窗每個高點都試；選「涵蓋近端且主跌跨度完整」的最佳候選，不准後到的小高點覆蓋主跌骨架。
        recent_cut = max(0, n - 95)
        highs_b = [p for p in pivs if p.kind == "H" and p.idx >= recent_cut] or [
            p for p in pivs if p.kind == "H"
        ]
        bear_hit: Optional[WaveAnalysisResult] = None
        bear_score: Optional[Tuple[float, int, int]] = None
        for h0 in sorted(highs_b, key=lambda p: p.idx):
            seq_b = _retain_near_end_pivots([p for p in pivs if p.idx >= h0.idx], raw, n)
            seen: List[Tuple[int, ...]] = []
            for seq in (seq_b, _skip_bear_w3_internals(seq_b)):
                key = tuple(p.idx for p in seq)
                if key in seen:
                    continue
                seen.append(key)
                bear_res = _try_bear_impulse(df, seq, stock_id, stock_name)
                if bear_res is None:
                    continue
                score = _bear_hit_score(bear_res, n)
                if bear_score is None or score > bear_score:
                    bear_hit, bear_score = bear_res, score
        if bear_hit is not None:
            return bear_hit

    w4_live = _wave4_in_progress(df, scales, stock_id, stock_name, disp)
    if w4_live is not None:
        return w4_live

    raw_mid = extract_adaptive_zigzag(df, pct_thresh=0.14, atr_mult=1.4)
    pivs_mid = collapse_composite_corrections(raw_mid)
    seq = _anchor_seq(pivs_mid, n, "L")
    if len(seq) == 3 and [p.kind for p in seq] == ["L", "H", "L"]:
        pa0, pa1, pa2 = seq[0], seq[1], seq[2]
        leg_a = pa1.price - pa0.price
        if leg_a > 0:
            ret = (pa1.price - pa2.price) / leg_a
            if 0.30 <= ret <= 0.85:
                c_target = _rp(pa2.price + 0.618 * leg_a)
                c_1000 = _rp(pa2.price + 1.000 * leg_a)
                b_fibs = {
                    f"B回測 {r:.3f}": _rp(pa1.price - r * leg_a) for r in _RETRACE
                }
                summary = [
                    "情境預估：三波段反彈結構（A-B 完成／觀察 C 波延伸）",
                    f"波段結構：{pa0.date_str} 低 {fmt_px(pa0.price)} → A頂 {fmt_px(pa1.price)} → B底 {fmt_px(pa2.price)}",
                    f"C波目標區：前高 {fmt_px(pa1.price)} ～ 0.618延伸 {fmt_px(c_target)}（跌破 {fmt_px(pa2.price)} 失效）",
                    FOOTER,
                ]
                return WaveAnalysisResult(
                    mode="CORRECTIVE_ABC",
                    title_badge="三波段結構（A-B-C 觀察）",
                    confidence_note="未達五浪延伸",
                    anchor_start=pa0,
                    major_pivots=[("起點", pa0), ("A", pa1), ("B", pa2)],
                    fib_levels=b_fibs,
                    targets={
                        "前高壓力": _rp(pa1.price),
                        "C波_0.618x": c_target,
                        "C波_1.00x": c_1000,
                    },
                    invalidation_price=pa2.price,
                    vol_zone=_compute_vol_zone(df, 60),
                    chart_summary_lines=summary,
                    detailed_report_text="\n".join(summary),
                    stage_lines=[
                        f"A-B 完成（B 回撤 A 的 {ret*100:.1f}%），觀察 C 波；未達五浪延伸",
                        f"{pa0.date_str} 低 {fmt_px(pa0.price)} → A {fmt_px(pa1.price)} → B {fmt_px(pa2.price)}",
                    ],
                    flip_lines=[
                        f"帶量過 A 頂 {fmt_px(pa1.price)} → C 波延伸確認",
                        f"跌破 B 底 {fmt_px(pa2.price)} → 三波段失效，改看箱型",
                    ],
                )

    bear_why = next((w for w in reversed(gate_why) if "空頭修正反彈" in w), "")
    reason = (
        f"起點未過三階段：{bear_why}" if bear_why
        else "波浪重疊或處於箱型洗盤，改以量價箱型與黃金分割觀察"
    )
    box = _fallback_fib_box(df, stock_id, stock_name, reason=reason)
    if gate_why:
        box.anchor_note = f"未定 (0)：{(bear_why or gate_why[-1])}"
    return box


def _dated_structure_pivot(df: pd.DataFrame, piv: Any) -> Optional[Pivot]:
    if df is None or len(df) < 1 or piv is None:
        return None
    try:
        idx = int(getattr(piv, "idx", 0) or 0)
    except (TypeError, ValueError):
        return None
    idx = max(0, min(idx, len(df) - 1))
    kind_raw = str(getattr(piv, "kind", "") or "").upper()
    kind = "H" if kind_raw[:1] in ("H", "T") else "L"
    try:
        px = float(getattr(piv, "price", 0) or 0)
    except (TypeError, ValueError):
        px = 0.0
    if px <= 0:
        px = float(df["high" if kind == "H" else "low"].iloc[idx])
    ds = str(getattr(piv, "date_str", "") or "")
    if not ds:
        ds = pd.to_datetime(df["date"]).dt.strftime("%m/%d").iloc[idx]
    return Pivot(idx, ds, float(px), kind)


def _reference_labels_for_swings(pivs: List[Pivot]) -> List[Tuple[str, Pivot]]:
    """ZigZag 轉折改成結構參考浪號。空頭骨架從高點起，不准改標成多頭五浪。"""
    use = list(pivs[-8:] if len(pivs) > 8 else pivs)
    if len(use) < 2:
        return []
    if use[0].kind == "H":
        names = ("(0)起跌", "(1)", "(2)", "(3)", "(4)", "(5)", "(6)", "(7)")
    else:
        names = ("(0)", "(1)", "(2)", "(3)", "(4)", "(5)", "(6)", "(7)")
    return [(names[i] if i < len(names) else f"({i})", p) for i, p in enumerate(use)]


def _extend_pivots_after_pattern(df: pd.DataFrame, labeled: List[Tuple[str, Pivot]]) -> List[Tuple[str, Pivot]]:
    """型態點完成後，若後面還有顯著推進，用 ZigZag 銜接到最新一根。"""
    if df is None or len(labeled) < 2 or len(df) < 4:
        return labeled
    _last_lab, last_piv = labeled[-1]
    last_idx = int(last_piv.idx)
    n = len(df)
    if n - 1 - last_idx < 3:
        return labeled
    swings = extract_adaptive_zigzag(df, pct_thresh=0.08, atr_mult=1.0, start_idx=last_idx)
    extra: List[Pivot] = []
    for piv in swings:
        dated = _dated_structure_pivot(df, piv)
        if dated is None or int(dated.idx) <= last_idx:
            continue
        extra.append(dated)
    if extra:
        tail_from = int(extra[-1].idx)
        rest = df.iloc[tail_from + 1 :] if tail_from + 1 < n else df.iloc[0:0]
        if len(rest):
            if extra[-1].kind == "L":
                hi_i = int(rest["high"].idxmax())
                hi_p = float(df["high"].iloc[hi_i])
                if hi_p > extra[-1].price:
                    dated = _dated_structure_pivot(df, Pivot(hi_i, "", hi_p, "H"))
                    if dated is not None:
                        extra.append(dated)
            else:
                lo_i = int(rest["low"].idxmin())
                lo_p = float(df["low"].iloc[lo_i])
                if lo_p < extra[-1].price:
                    dated = _dated_structure_pivot(df, Pivot(lo_i, "", lo_p, "L"))
                    if dated is not None:
                        extra.append(dated)
    elif n - 1 > last_idx:
        last_px = float(last_piv.price or 0.0)
        if last_px > 0:
            if str(last_piv.kind).upper()[:1] == "L":
                hi_i = int(df["high"].iloc[last_idx + 1 :].idxmax())
                hi_p = float(df["high"].iloc[hi_i])
                if (hi_p - last_px) / last_px >= 0.08:
                    dated = _dated_structure_pivot(df, Pivot(hi_i, "", hi_p, "H"))
                    if dated is not None:
                        extra.append(dated)
            else:
                lo_i = int(df["low"].iloc[last_idx + 1 :].idxmin())
                lo_p = float(df["low"].iloc[lo_i])
                if (last_px - lo_p) / last_px >= 0.08:
                    dated = _dated_structure_pivot(df, Pivot(lo_i, "", lo_p, "L"))
                    if dated is not None:
                        extra.append(dated)
    if not extra:
        return labeled
    significant: List[Pivot] = []
    base_px = float(last_piv.price or 0.0)
    for piv in extra:
        if base_px <= 0:
            break
        if abs(float(piv.price) - base_px) / base_px >= 0.08:
            significant.append(piv)
            base_px = float(piv.price)
    extra = significant
    if not extra:
        return labeled
    out = list(labeled)
    n_ext = 0
    for piv in extra:
        prev = out[-1][1]
        if int(piv.idx) <= int(prev.idx):
            continue
        if prev.kind == piv.kind:
            if int(prev.idx) == last_idx:
                continue
            better = (piv.kind == "H" and piv.price > prev.price) or (piv.kind == "L" and piv.price < prev.price)
            if better:
                out[-1] = (out[-1][0], piv)
            continue
        n_ext += 1
        if n_ext == 1:
            lab = "主升" if prev.kind == "L" else "主跌"
        else:
            lab = f"(延{n_ext})"
        out.append((lab, piv))
    return out


def attach_structure_reference_pivots(res: WaveAnalysisResult, df: pd.DataFrame) -> None:
    """主判定已有正式樞紐就不動；箱型／型態／無樞紐時用 ZigZag 補結構參考浪。"""
    if res is None or df is None or len(df) < 2:
        return
    if list(res.major_pivots or []):
        return
    mode = str(res.mode or "")
    if mode in ("FALLBACK_VPA", "EX_RIGHTS_HOLD"):
        return
    labeled: List[Tuple[str, Pivot]] = []
    pattern = getattr(res, "chart_pattern", None)
    if pattern is not None:
        raw_pts: List[Tuple[str, Any]] = []
        for idx, px, lab in list(getattr(pattern, "points", None) or []):
            kind = "H" if str(lab).upper()[:1] in ("H", "T") or "頂" in str(lab) or "高" in str(lab) else "L"
            if str(lab).upper()[:1] in ("L", "B") or "底" in str(lab) or "低" in str(lab):
                kind = "L"
            raw_pts.append((str(lab or kind), Pivot(int(idx), "", float(px), kind)))
        if len(raw_pts) < 2:
            for idx, px, kind in list(getattr(pattern, "context", None) or []):
                k = "H" if str(kind).upper()[:1] in ("H", "T") else "L"
                word = "前高" if k == "H" else "前低"
                raw_pts.append((word, Pivot(int(idx), "", float(px), k)))
        for lab, piv in raw_pts:
            dated = _dated_structure_pivot(df, piv)
            if dated is not None:
                labeled.append((lab, dated))
        if len(labeled) >= 2:
            labeled = _extend_pivots_after_pattern(df, labeled)
    if len(labeled) < 2:
        swings = list(getattr(res, "swing_pivots", None) or [])
        if len(swings) < 2:
            tail_n = min(80, len(df))
            tail = df.tail(tail_n).reset_index(drop=True)
            swings = extract_adaptive_zigzag(tail, pct_thresh=0.08, atr_mult=1.0)
            offset = len(df) - tail_n
            swings = [Pivot(int(p.idx) + offset, p.date_str, float(p.price), p.kind) for p in swings]
        dated_swings: List[Pivot] = []
        for piv in swings:
            dated = _dated_structure_pivot(df, piv)
            if dated is not None:
                dated_swings.append(dated)
        labeled = _reference_labels_for_swings(dated_swings)
    if len(labeled) < 2 and mode == "FALLBACK_FIB_BOX":
        win = df.tail(min(60, len(df)))
        hi_idx = int(win["high"].idxmax())
        lo_idx = int(win["low"].idxmin())
        hi = _dated_structure_pivot(df, Pivot(hi_idx, "", float(df["high"].iloc[hi_idx]), "H"))
        lo = _dated_structure_pivot(df, Pivot(lo_idx, "", float(df["low"].iloc[lo_idx]), "L"))
        if hi is not None and lo is not None and hi.idx != lo.idx:
            labeled = [("箱底", lo), ("箱頂", hi)] if lo.idx < hi.idx else [("箱頂", hi), ("箱底", lo)]
    cleaned: List[Tuple[str, Pivot]] = []
    for lab, piv in labeled:
        if cleaned and cleaned[-1][1].idx == piv.idx and cleaned[-1][1].kind == piv.kind:
            cleaned[-1] = (lab, piv)
            continue
        cleaned.append((lab, piv))
    if len(cleaned) < 2:
        return
    res.major_pivots = cleaned
    res.is_reference = True


def _fallback_fib_box(
    df: pd.DataFrame, stock_id: str, stock_name: str, reason: str
) -> WaveAnalysisResult:
    win = df.tail(min(60, len(df)))
    hi_idx = int(win["high"].idxmax())
    lo_idx = int(win["low"].idxmin())
    hi_p = float(df["high"].iloc[hi_idx])
    lo_p = float(df["low"].iloc[lo_idx])
    n_all = len(df)
    last_close = float(df["close"].iloc[-1])
    box_label = "60日"
    pos = (last_close - lo_p) / max(hi_p - lo_p, 1e-6)
    # 前高已遠離現況波動：改用見底後活躍波段，不足則近 40 日
    if pos < 0.382 and hi_idx < lo_idx:
        if n_all - 1 - lo_idx >= 5:
            seg = df.iloc[lo_idx:]
            box_label = "見底後活躍"
        else:
            seg = df.tail(min(40, n_all))
            box_label = "近40日"
        hi_idx = int(seg["high"].idxmax())
        lo_idx = int(seg["low"].idxmin())
        hi_p = float(df["high"].iloc[hi_idx])
        lo_p = float(df["low"].iloc[lo_idx])
    hi_d = pd.to_datetime(df["date"]).dt.strftime("%m/%d").iloc[hi_idx]
    lo_d = pd.to_datetime(df["date"]).dt.strftime("%m/%d").iloc[lo_idx]
    span = max(hi_p - lo_p, 1e-6)
    fibs = {
        "箱頂壓力 (1.00)": _rp(hi_p),
        "強勢關卡 (0.618)": _rp(lo_p + 0.618 * span),
        "多空分界 (0.500)": _rp(lo_p + 0.500 * span),
        "回測支撐 (0.382)": _rp(lo_p + 0.382 * span),
        "箱底防守 (0.00)": _rp(lo_p),
    }
    vol_zone = _compute_vol_zone(df, 60)
    tail80 = df.tail(80).reset_index(drop=True)
    swings = extract_adaptive_zigzag(tail80, pct_thresh=0.08, atr_mult=1.0)
    offset = len(df) - len(tail80)
    for p in swings:
        p.idx += offset
    vz_txt = (
        f"｜爆量區({vol_zone[0]}) {fmt_px(vol_zone[1])}～{fmt_px(vol_zone[2])}" if vol_zone else ""
    )
    summary = [
        "情境預估：非標準波浪（自動切換：黃金分割箱型＋爆量防線模式）",
        f"判讀說明：{reason}",
        f"{box_label}區間：低點 {lo_d} {fmt_px(lo_p)} ～ 高點 {hi_d} {fmt_px(hi_p)}{vz_txt}",
        f"多空分界：中線 {fibs['多空分界 (0.500)']}｜強勢 {fibs['強勢關卡 (0.618)']}｜支撐 {fibs['回測支撐 (0.382)']}",
    ]
    report_text = "\n".join(
        [
            f"【{stock_id} {stock_name}｜結構重疊・黃金分割箱型與量價防線】",
            f"■ 判讀說明：{reason}（不強行標記 1-2-3-4-5 假浪號）",
            f"■ {box_label}箱型區間：低點 {lo_d} {fmt_px(lo_p)} ～ 高點 {hi_d} {fmt_px(hi_p)}{vz_txt}",
            (
                f"■ 關鍵分界位：箱頂 {fibs['箱頂壓力 (1.00)']}｜強勢 {fibs['強勢關卡 (0.618)']}｜"
                f"中線 {fibs['多空分界 (0.500)']}｜支撐 {fibs['回測支撐 (0.382)']}｜箱底 {fibs['箱底防守 (0.00)']}"
            ),
            FOOTER,
        ]
    )
    c_last = float(df["close"].iloc[-1])
    strong, mid = float(fibs["強勢關卡 (0.618)"]), float(fibs["多空分界 (0.500)"])
    if c_last >= strong:
        zone = f"高檔箱型震盪（收在強勢關卡 {fmt_px(strong)} 上、箱頂 {fmt_px(hi_p)} 下）→ 區間短打紀律：近箱頂看量價調節，收破 {fmt_px(strong)} 先降部位"
    elif c_last >= mid:
        zone = f"箱型中段整理（多空分界 {fmt_px(mid)}～強勢關卡 {fmt_px(strong)}）→ 站穩 {fmt_px(strong)} 前不追價"
    else:
        zone = f"低檔箱型整理（多空分界 {fmt_px(mid)} 下）→ 收回 {fmt_px(mid)} 前偏弱看待"
    return WaveAnalysisResult(
        mode="FALLBACK_FIB_BOX",
        title_badge="結構重疊｜黃金分割箱型＋量價防線",
        confidence_note="不強套波浪・以關鍵價位為準",
        fib_levels=fibs,
        targets=dict(fibs),
        invalidation_price=lo_p,
        vol_zone=vol_zone,
        swing_pivots=swings,
        chart_summary_lines=summary,
        detailed_report_text=report_text,
        stage_lines=[
            f"非標準波浪：{reason}（不強行標記 1-2-3-4-5 假浪號）",
            f"黃金分割箱型・{box_label}：低點 {lo_d} {fmt_px(lo_p)} ～ 高點 {hi_d} {fmt_px(hi_p)}",
            f"位階：{zone}",
        ],
        flip_lines=[
            f"站穩強勢關卡 {fibs['強勢關卡 (0.618)']} → 挑戰箱頂 {fmt_px(hi_p)}",
            f"跌破箱底 {fmt_px(lo_p)} → 箱型失守",
        ],
    )


def _fallback_vpa_box(
    df: pd.DataFrame, stock_id: str, stock_name: str, reason: str
) -> WaveAnalysisResult:
    vol_zone = _compute_vol_zone(df, 30) if len(df) else None
    if vol_zone:
        v_d, v_lo, v_hi = vol_zone
    else:
        v_d = ""
        v_lo = float(df["low"].tail(20).min()) if len(df) else 0.0
        v_hi = float(df["high"].tail(20).max()) if len(df) else 0.0
    fibs = {"爆量上緣壓力": _rp(v_hi), "爆量下緣支撐": _rp(v_lo)}
    summary = [
        f"情境預估：爆量 K 線防線模式（{reason}）",
        f"最大量日：{v_d} 壓力 {fmt_px(v_hi)} ／ 支撐 {fmt_px(v_lo)}",
        FOOTER,
    ]
    return WaveAnalysisResult(
        mode="FALLBACK_VPA",
        title_badge="波動受限｜爆量區間防線模式",
        confidence_note="不強套波浪・觀察量價表態",
        fib_levels=fibs,
        targets=dict(fibs),
        invalidation_price=v_lo,
        vol_zone=vol_zone,
        chart_summary_lines=summary,
        detailed_report_text="\n".join(summary),
        stage_lines=[f"爆量 K 線防線模式（{reason}）"],
        flip_lines=[
            f"站上爆量上緣 {fmt_px(v_hi)} → 量價轉強",
            f"跌破爆量下緣 {fmt_px(v_lo)} → 防線失守",
        ],
    )


def _draw_right_labels(
    ax,
    labels: List[Tuple[float, str, str]],
    *,
    x: float,
    y_lo: float,
    y_hi: float,
) -> None:
    """右側水平線標籤：同一欄、由下往上推開，最小間距約 3.6% 軸高。"""
    if not labels:
        return
    gap = max((y_hi - y_lo) * 0.036, 1e-6)
    items: List[Tuple[float, str, str]] = []
    for y, text, col in sorted(labels, key=lambda t: t[0]):
        # 同價（差 <0.3%）只留一個標，名稱併成一行，避免兩欄互壓
        if items and abs(y - items[-1][0]) <= max(abs(y), 1e-6) * 0.003:
            py, pt, pc = items[-1]
            name = text.rsplit(" ", 1)[0]
            items[-1] = (py, f"{pt.rsplit(' ', 1)[0]}／{name} {pt.rsplit(' ', 1)[-1]}", pc)
            continue
        items.append((y, text, col))
    placed: List[float] = []
    for y, _, _ in items:
        yy = max(y, placed[-1] + gap) if placed else y
        placed.append(yy)
    overflow = placed[-1] - (y_hi - gap * 0.5)
    if overflow > 0:
        placed = [p - overflow for p in placed]
        for i in range(len(placed) - 2, -1, -1):
            placed[i] = min(placed[i], placed[i + 1] - gap)
    for (y, text, col), yy in zip(items, placed):
        ax.text(
            x, yy, text, color=col, fontsize=8.4, fontweight="bold",
            va="center", ha="left", clip_on=False, zorder=11,
            bbox=dict(boxstyle="round,pad=0.18", facecolor="#111827", edgecolor="none", alpha=0.9),
        )


def _major_by_tag(res: WaveAnalysisResult, tag: str) -> Optional[Pivot]:
    for label, piv in res.major_pivots:
        if label.startswith(tag):
            return piv
    return None


def _draw_elliott_channel(ax, res: WaveAnalysisResult, idx_offset: int, n: int, color: str) -> None:
    """(1)-(3) 主趨勢軌，平行平移過 (2)；半透明通道延到右側推演區。"""
    p1, p2, p3 = (_major_by_tag(res, t) for t in ("(1)", "(2)", "(3)"))
    if p1 is None or p2 is None or p3 is None or p3.idx == p1.idx:
        return
    slope = (p3.price - p1.price) / (p3.idx - p1.idx)
    x0 = max(min(p1.idx, p2.idx) - idx_offset, 0)
    xs = np.linspace(x0, n + 1.2, 40)
    g = xs + idx_offset
    rail_13 = p1.price + slope * (g - p1.idx)
    rail_2 = p2.price + slope * (g - p2.idx)
    ax.fill_between(xs, rail_13, rail_2, color=color, alpha=0.08, zorder=1, lw=0)
    ax.plot(xs, rail_13, color=color, lw=1.0, ls="--", alpha=0.6, zorder=2)
    ax.plot(xs, rail_2, color=color, lw=1.0, ls="--", alpha=0.6, zorder=2)


def _draw_dual_paths(
    ax, res: WaveAnalysisResult, x0: float, y0: float, x_end: float, inv: Optional[float]
) -> None:
    """主劇本（金、箭頭）＋失效路徑（紅虛線）兩條分岔推演，起點＝最後一根K。"""
    vals = list(res.targets.values())
    mid = vals[0]
    tgt = vals[1] if len(vals) >= 2 else vals[0]
    xm = x0 + (x_end - x0) * 0.5
    use_mid = len(vals) >= 2 and min(y0, tgt) < mid < max(y0, tgt)
    if use_mid:
        ax.plot([x0, xm], [y0, mid], color=WAVE_COLORS["main_impulse"][0], lw=2.2, ls="--", zorder=7)
        start = (xm, mid)
    else:
        start = (x0, y0)
    ax.annotate(
        "", xy=(x_end, tgt), xytext=start,
        arrowprops=dict(arrowstyle="-|>", color=WAVE_COLORS["main_impulse"][0], lw=2.2, ls="--", mutation_scale=16),
        zorder=7,
    )
    if inv is not None:
        ax.annotate(
            "", xy=(x_end, inv), xytext=(x0, y0),
            arrowprops=dict(arrowstyle="->", color=WAVE_COLORS["invalidation"][0], lw=WAVE_COLORS["invalidation"][1], ls=(0, (3, 2)), mutation_scale=13),
            zorder=7,
        )


def render_wave_forecast_chart(
    df: pd.DataFrame,
    res: Optional[WaveAnalysisResult] = None,
    stock_id: str = "",
    stock_name: str = "",
    out_path: str = "",
    font_path: Optional[str] = None,
    **_kwargs,
) -> str:
    _ensure_cjk_font(font_path)
    df = _normalize_ohlcv(df)
    if res is None:
        res = analyze_wave_structure(df, stock_id, stock_name)
    if not out_path or len(df) < 5:
        return ""

    view_df = df.tail(110).copy().reset_index(drop=True)
    idx_offset = len(df) - len(view_df)
    n = len(view_df)
    x = np.arange(n)

    fig, (ax, ax_vol) = plt.subplots(
        2, 1, figsize=(13.2, 8.0), dpi=180,
        gridspec_kw={"height_ratios": [3.4, 1.0], "hspace": 0.08}, sharex=True,
    )
    fig.patch.set_facecolor("#111827")
    ax.set_facecolor("#182032")
    ax_vol.set_facecolor("#182032")

    price_span = float(view_df["high"].max() - view_df["low"].min()) or 1.0
    min_body = max(price_span * 0.004, 0.5)
    right_labels: List[Tuple[float, str, str]] = []

    for i in range(n):
        o, h, l, c = view_df.loc[i, ["open", "high", "low", "close"]]
        color = "#EF4444" if c >= o else "#10B981"
        ax.plot([i, i], [l, h], color=color, lw=1.0, zorder=3)
        ax.add_patch(
            Rectangle(
                (i - 0.32, min(o, c)), 0.64, max(abs(c - o), min_body),
                facecolor=color, edgecolor=color, zorder=4,
            )
        )
        if "volume" in view_df.columns:
            ax_vol.bar(i, view_df.loc[i, "volume"], width=0.65, color=color + "88", zorder=3)

    if res.vol_zone and res.mode in ("FALLBACK_FIB_BOX", "FALLBACK_VPA"):
        vd, vlo, vhi = res.vol_zone
        ax.axhspan(vlo, vhi, color="#F97316", alpha=0.14, zorder=1)
        ax.axhline(vhi, color="#FB923C", lw=0.9, ls=":", alpha=0.8)
        ax.axhline(vlo, color="#FB923C", lw=0.9, ls=":", alpha=0.8)
        ax.text(
            1.0, (vlo + vhi) * 0.5, f"爆量區({vd}) {fmt_px(vlo)}~{fmt_px(vhi)}",
            color="#FDBA74", fontsize=8.0, fontweight="bold", va="center", ha="left", zorder=9,
            bbox=dict(boxstyle="round,pad=0.2", fc="#0F172A", ec="none", alpha=0.78),
        )

    wave_modes = (
        "IMPULSE_BULL", "IMPULSE_BEAR", "CORRECTIVE_ABC", "MAJOR_WAVE2_PULLBACK", "BOTTOM_ABC_BOUNCE",
    )
    if res.mode in wave_modes and len(res.major_pivots) >= 3:
        is_bear = res.mode == "IMPULSE_BEAR"
        main_col = "#F43F5E" if is_bear else "#FBBF24"
        sub_col = "#FDA4AF" if is_bear else "#93C5FD"
        if res.mode in ("IMPULSE_BULL", "IMPULSE_BEAR"):
            _draw_elliott_channel(ax, res, idx_offset, n, main_col)
        last_mp = res.major_pivots[-1][1]
        # 圖面只畫現況浪級的細微波；走完的 W1～W3 細微波留在摘要框
        for leg in res.all_leg_reports:
            if "現況" not in leg.wave_name or not leg.sub_waves:
                continue
            sx = [leg.start_piv.idx - idx_offset] + [p.idx - idx_offset for _, p in leg.sub_waves]
            sy = [leg.start_piv.price] + [p.price for _, p in leg.sub_waves]
            vis_pairs = [(px, py) for px, py in zip(sx, sy) if 0 <= px < n]
            if len(vis_pairs) >= 2:
                ax.plot(
                    [p[0] for p in vis_pairs], [p[1] for p in vis_pairs],
                    color=sub_col, lw=1.4, ls="--", alpha=0.9, zorder=5,
                )
            for slabel, spiv in leg.sub_waves:
                srx = spiv.idx - idx_offset
                if any(spiv.idx == mp.idx for _, mp in res.major_pivots):
                    continue
                if not 0 <= srx < n:
                    continue
                is_h = spiv.kind == "H"
                if (
                    spiv.kind == last_mp.kind
                    and 0 < last_mp.idx - spiv.idx <= 6
                    and abs(spiv.price - last_mp.price) < price_span * 0.12
                ):
                    is_h = not is_h
                ax.text(
                    srx,
                    spiv.price + (price_span * 0.015 if is_h else -price_span * 0.018),
                    slabel.split("(")[0],
                    fontsize=8.4, fontweight="bold", color="#FDE68A",
                    ha="center", va="bottom" if is_h else "top",
                    bbox=dict(boxstyle="round,pad=0.15", facecolor="#0F172A", edgecolor="none", alpha=0.72),
                    zorder=9,
                )
        wx, wy = [], []
        for label, piv in res.major_pivots:
            rx = piv.idx - idx_offset
            is_last = piv.idx == last_mp.idx
            if 0 <= rx < n:
                wx.append(rx)
                wy.append(piv.price)
                is_hi = piv.kind == "H"
                y_shift = price_span * 0.036 if is_hi else -price_span * 0.052
                ax.scatter([rx], [piv.price], color=main_col, s=58, zorder=7, edgecolors="#111827", lw=1.2)
                ax.annotate(
                    f"{label}\n{fmt_px(piv.price)}",
                    xy=(rx, piv.price),
                    xytext=(rx - (0.8 if is_last else 0.0), piv.price + y_shift),
                    ha="right" if is_last else "center",
                    va="bottom" if is_hi else "top",
                    fontsize=8.4, fontweight="bold",
                    color="#FFFFFF" if is_bear else "#111827",
                    bbox=dict(
                        boxstyle="round,pad=0.24", facecolor=main_col,
                        edgecolor="#E11D48" if is_bear else "#F59E0B", lw=1.0,
                    ),
                    zorder=8,
                )
        if len(wx) >= 2:
            ax.plot(wx, wy, color=main_col, lw=2.4, zorder=6)
        if res.mode == "MAJOR_WAVE2_PULLBACK":
            for (fname, fval), col in zip(
                res.fib_levels.items(), ["#F87171", "#FB923C", "#FBBF24", "#38BDF8", "#34D399"]
            ):
                ax.axhline(fval, color=col, lw=1.1, ls="--", alpha=0.85, zorder=3)
                right_labels.append((fval, f"{fname} {fmt_px(fval)}", col))
        else:
            # 現況修正浪（W4／B）的 0.382／0.5／0.618 回測防守位
            for fname, fval in res.fib_levels.items():
                ax.axhline(fval, color="#38BDF8", lw=0.9, ls="--", alpha=0.6, zorder=2)
                right_labels.append((fval, f"{fname} {fmt_px(fval)}", "#7DD3FC"))
            for (tname, tval), col in zip(res.targets.items(), ["#F87171", "#FB923C", "#FACC15"]):
                ax.axhline(tval, color=col, lw=1.0, ls=":", alpha=0.85, zorder=2)
                right_labels.append((tval, f"{tname} {fmt_px(tval)}", col))
            inv = float(res.invalidation_price) if res.invalidation_price else None
            if inv:
                inv_c, inv_w = WAVE_COLORS["invalidation"]
                ax.axhline(inv, color=inv_c, lw=inv_w, ls="--", alpha=0.9, zorder=3)
                right_labels.append((inv, f"失效線 {fmt_px(inv)}", inv_c))
            if wx and res.targets:
                _draw_dual_paths(ax, res, float(n - 1), float(view_df["close"].iloc[-1]), n + 1.2, inv)
    else:
        for (fname, fval), col in zip(
            res.fib_levels.items(), ["#F87171", "#FB923C", "#FBBF24", "#38BDF8", "#34D399"]
        ):
            ax.axhline(fval, color=col, lw=1.2, ls="--", alpha=0.88, zorder=3)
            right_labels.append((fval, f"{fname} {fmt_px(fval)}", col))
        vis_swings = [p for p in res.swing_pivots if 0 <= (p.idx - idx_offset) < n]
        last_lbl: Dict[str, Tuple[int, float]] = {}
        for sp in vis_swings[-6:]:
            rx = sp.idx - idx_offset
            is_h = sp.kind == "H"
            ax.scatter([rx], [sp.price], color="#E2E8F0", s=26, zorder=6)
            prev = last_lbl.get(sp.kind)
            if prev and rx - prev[0] <= 4 and abs(sp.price - prev[1]) < price_span * 0.04:
                continue
            last_lbl[sp.kind] = (rx, sp.price)
            ax.text(
                rx,
                sp.price + (price_span * 0.018 if is_h else -price_span * 0.022),
                f"{fmt_px(sp.price)}",
                color="#E2E8F0", fontsize=7.8, fontweight="bold", ha="center",
                va="bottom" if is_h else "top", zorder=7,
            )
        last_close = float(view_df["close"].iloc[-1])
        lows_s = [p for p in vis_swings if p.kind == "L"]
        highs_s = [p for p in vis_swings if p.kind == "H"]
        if len(lows_s) >= 2:
            l1, l2 = lows_s[-2], lows_s[-1]
            # 破底中（l2 低於 l1、或收盤已跌破 l1）不畫上升支撐線
            if l2.price > l1.price and last_close >= l1.price:
                ax.plot(
                    [l1.idx - idx_offset, l2.idx - idx_offset], [l1.price, l2.price],
                    color="#34D399", lw=1.3, ls="-.", alpha=0.85, zorder=5,
                )
        if len(highs_s) >= 2:
            h1, h2 = highs_s[-2], highs_s[-1]
            if h2.price < h1.price and last_close <= h1.price:
                ax.plot(
                    [h1.idx - idx_offset, h2.idx - idx_offset], [h1.price, h2.price],
                    color="#F87171", lw=1.3, ls="-.", alpha=0.85, zorder=5,
                )

    step = max(1, n // 6)
    ticks = list(range(0, n, step))
    if not ticks:
        ticks = [0]
    if (n - 1) - ticks[-1] > step // 2:
        ticks.append(n - 1)
    elif ticks[-1] != n - 1 and (n - 1) - ticks[-1] <= step // 2:
        ticks[-1] = n - 1
    ticks = sorted(set(t for t in ticks if 0 <= t < n))[:7]
    ax_vol.set_xticks(ticks)
    ax_vol.set_xticklabels(
        [pd.to_datetime(view_df["date"].iloc[t]).strftime("%Y/%m/%d") for t in ticks],
        fontsize=8.8, color="#CBD5E1", fontweight="bold",
    )
    ax_vol.set_xlim(-1.5, n + 18)
    all_y_max = [float(view_df["high"].max()) * 1.15]
    all_y_min = [float(view_df["low"].min()) * 0.86]
    if res.targets:
        all_y_max.append(max(res.targets.values()) * 1.05)
        all_y_min.append(min(res.targets.values()) * 0.92)
    y_lo, y_hi = min(all_y_min), max(all_y_max)
    ax.set_ylim(y_lo, y_hi)
    _draw_right_labels(ax, right_labels, x=n + 2.5, y_lo=y_lo, y_hi=y_hi)
    ax.set_title(
        f"{stock_id} {stock_name}｜{res.title_badge}"
        + (
            f"（{res.confidence_note}）"
            if res.confidence_note and res.confidence_note not in res.title_badge
            else ""
        ),
        fontsize=12.8, fontweight="bold", color="#F8FAFC", loc="left", pad=12,
    )
    ax.text(
        1.0, 1.01, FOOTER, transform=ax.transAxes, ha="right", va="bottom",
        fontsize=8.6, color="#94A3B8",
    )
    box_lines = []
    for lr in (res.all_leg_reports if res.mode.startswith("IMPULSE") else []):
        parts = lr.wave_name.split(" ")
        short_w = "".join(parts[:2]) if len(parts) >= 2 else lr.wave_name
        box_lines.append(f"• {short_w}：{lr.structure_note}")
    if not box_lines:
        box_lines = res.chart_summary_lines[:4]
    left_n = max(1, int(n * 0.45))
    left_hi = float(view_df["high"].iloc[:left_n].max())
    left_lo = float(view_df["low"].iloc[:left_n].min())
    for _, mp in res.major_pivots:
        if 0 <= mp.idx - idx_offset < left_n:
            left_hi = max(left_hi, mp.price + price_span * 0.09)
            left_lo = min(left_lo, mp.price - price_span * 0.11)
    room_top = (y_hi - left_hi) / max(y_hi - y_lo, 1e-6)
    room_bot = (left_lo - y_lo) / max(y_hi - y_lo, 1e-6)
    box_top = room_top >= room_bot
    ax.text(
        0.012, 0.96 if box_top else 0.03, "\n".join(box_lines[:5]), transform=ax.transAxes,
        va="top" if box_top else "bottom", ha="left", fontsize=8.2, color="#F1F5F9",
        bbox=dict(boxstyle="round,pad=0.45", facecolor="#0F172A", edgecolor="#475569", alpha=0.92),
        zorder=10,
    )
    for a in (ax, ax_vol):
        a.grid(True, color="#334155", lw=0.6, alpha=0.55)
        a.tick_params(axis="y", colors="#CBD5E1", labelsize=9)
        for sp in ("top", "right"):
            a.spines[sp].set_visible(False)
        for sp in ("left", "bottom"):
            a.spines[sp].set_color("#475569")
    ax.set_ylabel("價格 (元)", color="#CBD5E1", fontweight="bold", fontsize=9.5)
    ax_vol.set_ylabel("成交量", color="#CBD5E1", fontweight="bold", fontsize=9.5)
    fig.subplots_adjust(left=0.07, right=0.87, top=0.92, bottom=0.08)
    parent = os.path.dirname(out_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fig.savefig(out_path, dpi=180, facecolor=fig.get_facecolor())
    plt.close(fig)
    return out_path
