# -*- coding: utf-8 -*-
"""個股情境預估波浪引擎（推論非買訊）。
通過鐵律才標浪；浪型重疊／無序時自動降級箱型／爆量防線，不准假浪號。
"""
from __future__ import annotations

import os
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


@dataclass
class Pivot:
    idx: int
    date_str: str
    price: float
    kind: str  # 'H' or 'L'

    @property
    def index(self) -> int:
        return self.idx


@dataclass
class WaveLegReport:
    wave_name: str
    start_piv: Pivot
    end_piv: Pivot
    sub_waves: List[Tuple[str, Pivot]]
    ratio_note: str
    structure_note: str

    # 舊欄相容
    @property
    def label(self) -> str:
        return self.wave_name

    @property
    def start(self) -> Pivot:
        return self.start_piv

    @property
    def end(self) -> Pivot:
        return self.end_piv

    @property
    def note(self) -> str:
        return self.structure_note


@dataclass
class WaveAnalysisResult:
    mode: str  # IMPULSE_BULL / CORRECTIVE_ABC / FALLBACK_FIB_BOX / FALLBACK_VPA
    title_badge: str
    confidence_note: str
    anchor_start: Optional[Pivot] = None
    major_pivots: List[Tuple[str, Pivot]] = field(default_factory=list)
    active_sub_pivots: List[Tuple[str, Pivot]] = field(default_factory=list)
    all_leg_reports: List[WaveLegReport] = field(default_factory=list)
    fib_levels: Dict[str, float] = field(default_factory=dict)
    targets: Dict[str, float] = field(default_factory=dict)
    invalidation_price: Optional[float] = None
    chart_summary_lines: List[str] = field(default_factory=list)
    detailed_report_text: str = ""
    engine_version: str = ENGINE_VERSION
    # 舊欄相容
    direction: str = "unknown"
    iron_ok: bool = False
    confidence: float = 0.0
    pivots: List[Pivot] = field(default_factory=list)
    legs: List[WaveLegReport] = field(default_factory=list)
    labels: List[str] = field(default_factory=list)
    forecast_levels: Dict[str, float] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)
    title_zh: str = ""


def _normalize_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """統一欄位名稱為小寫 date, open, high, low, close, volume。"""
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
    out = out.rename(columns=col_map)
    keep = [c for c in ("date", "open", "high", "low", "close", "volume") if c in out.columns]
    out = out[keep].copy()
    for c in ("open", "high", "low", "close", "volume"):
        if c in out.columns:
            out[c] = pd.to_numeric(out[c], errors="coerce")
    out = out.dropna(subset=[c for c in ("high", "low", "close") if c in out.columns])
    out = out.reset_index(drop=True)
    if "volume" not in out.columns:
        out["volume"] = 0.0
    return out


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
                plt.rcParams["font.sans-serif"] = ["Noto Sans CJK TC", "Noto Sans CJK JP", "DejaVu Sans"]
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
    df: pd.DataFrame, pct_thresh: float = 0.14, atr_mult: float = 1.35, start_idx: int = 0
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
        last_idx, last_price = init_lo, lows[init_lo]
        pivots.append(Pivot(last_idx, dates[last_idx], last_price, "L"))
    else:
        trend = -1
        last_idx, last_price = init_hi, highs[init_hi]
        pivots.append(Pivot(last_idx, dates[last_idx], last_price, "H"))

    for i in range(last_idx + 1, n):
        dyn_thresh = max(pct_thresh, (atr[i] * atr_mult) / max(closes[i], 1e-6))
        if trend == 1:
            if highs[i] > last_price:
                last_idx, last_price = i, highs[i]
                if pivots[-1].kind == "H":
                    pivots[-1] = Pivot(last_idx, dates[last_idx], last_price, "H")
                else:
                    pivots.append(Pivot(last_idx, dates[last_idx], last_price, "H"))
            elif (last_price - lows[i]) / max(last_price, 1e-6) >= dyn_thresh:
                if pivots[-1].kind == "L":
                    pivots.append(Pivot(last_idx, dates[last_idx], last_price, "H"))
                trend = -1
                last_idx, last_price = i, lows[i]
                pivots.append(Pivot(last_idx, dates[last_idx], last_price, "L"))
        else:
            if lows[i] < last_price:
                last_idx, last_price = i, lows[i]
                if pivots[-1].kind == "L":
                    pivots[-1] = Pivot(last_idx, dates[last_idx], last_price, "L")
                else:
                    pivots.append(Pivot(last_idx, dates[last_idx], last_price, "L"))
            elif (highs[i] - last_price) / max(last_price, 1e-6) >= dyn_thresh:
                if pivots[-1].kind == "H":
                    pivots.append(Pivot(last_idx, dates[last_idx], last_price, "L"))
                trend = 1
                last_idx, last_price = i, highs[i]
                pivots.append(Pivot(last_idx, dates[last_idx], last_price, "H"))

    cleaned: List[Pivot] = []
    for p in pivots:
        if not cleaned or cleaned[-1].kind != p.kind:
            cleaned.append(p)
        elif (p.kind == "H" and p.price > cleaned[-1].price) or (
            p.kind == "L" and p.price < cleaned[-1].price
        ):
            cleaned[-1] = p
    return cleaned


def collapse_composite_corrections(pivots: List[Pivot]) -> List[Pivot]:
    pts = list(pivots)
    changed = True
    while changed:
        changed = False
        i = 0
        while i <= len(pts) - 4:
            p_h0, p_la, p_hb, p_lc = pts[i], pts[i + 1], pts[i + 2], pts[i + 3]
            if (
                p_h0.kind == "H"
                and p_la.kind == "L"
                and p_hb.kind == "H"
                and p_lc.kind == "L"
                and p_hb.price < p_h0.price
            ):
                prev_low_ok = True
                if i >= 1 and pts[i - 1].kind == "L":
                    if min(p_la.price, p_lc.price) <= pts[i - 1].price:
                        prev_low_ok = False
                if prev_low_ok:
                    is_tail = i + 3 == len(pts) - 1
                    chosen_low = p_lc if (p_lc.price <= p_la.price or is_tail) else p_la
                    pts = pts[: i + 1] + [chosen_low] + pts[i + 4 :]
                    changed = True
                    break
            i += 1

    if len(pts) >= 5 and pts[-3].kind == "H" and pts[-2].kind == "L" and pts[-1].kind == "H":
        if pts[-1].price < pts[-3].price:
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
    df: pd.DataFrame, p_start: Pivot, p_end: Pivot, wave_prefix: str
) -> Tuple[List[Tuple[str, Pivot]], str]:
    bars = p_end.idx - p_start.idx
    if bars < 4:
        return [], "單邊急拉推動（無明顯中繼回檔，呈延伸直線浪）"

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

    if mapped[-1].kind == "H":
        mapped[-1] = p_end
    else:
        mapped.append(p_end)

    if len(mapped) >= 6:
        pts6 = _reduce_pivots_to_target(mapped, 6)
        if len(pts6) == 6 and [p.kind for p in pts6] == ["L", "H", "L", "H", "L", "H"]:
            labels = [
                f"{wave_prefix}-i",
                f"{wave_prefix}-ii",
                f"{wave_prefix}-iii",
                f"{wave_prefix}-iv",
                f"{wave_prefix}-v",
            ]
            labeled = list(zip(labels, pts6[1:]))
            desc = (
                f"五細微推進：{labeled[0][0]}({labeled[0][1].price:.0f}) → "
                f"{labeled[1][0]}({labeled[1][1].price:.0f}) → "
                f"{labeled[2][0]}({labeled[2][1].price:.0f}) → "
                f"{labeled[3][0]}({labeled[3][1].price:.0f}) → "
                f"{labeled[4][0]}({labeled[4][1].price:.0f})"
            )
            return labeled, desc

    if len(mapped) == 4 and [p.kind for p in mapped] == ["L", "H", "L", "H"]:
        labels = [f"{wave_prefix}-i", f"{wave_prefix}-ii", f"{wave_prefix}-iii(延伸)"]
        labeled = list(zip(labels, mapped[1:]))
        desc = (
            f"三段延伸推進：{labeled[0][0]}({labeled[0][1].price:.0f}) → "
            f"{labeled[1][0]}({labeled[1][1].price:.0f}) → "
            f"{labeled[2][0]}({labeled[2][1].price:.0f})"
        )
        return labeled, desc

    return [], "強勢單邊推動結構（內部回檔極淺）"


def decompose_corrective_subwaves(
    df: pd.DataFrame, p_high: Pivot, p_low_end: Optional[Pivot], wave_prefix: str
) -> Tuple[List[Tuple[str, Pivot]], str]:
    n = len(df)
    end_idx = p_low_end.idx if p_low_end is not None else n - 1
    if end_idx - p_high.idx < 2:
        return [], "修正剛啟動，尚待觀察首波反彈"

    sub_df = df.iloc[p_high.idx : end_idx + 1].copy().reset_index(drop=True)
    micro = extract_adaptive_zigzag(sub_df, pct_thresh=0.025, atr_mult=0.50)

    mapped: List[Pivot] = [p_high]
    for m in micro:
        g_idx = p_high.idx + m.idx
        if p_high.idx < g_idx <= end_idx:
            if mapped[-1].kind != m.kind:
                mapped.append(Pivot(g_idx, m.date_str, m.price, m.kind))
            elif (m.kind == "H" and m.price > mapped[-1].price) or (
                m.kind == "L" and m.price < mapped[-1].price
            ):
                mapped[-1] = Pivot(g_idx, m.date_str, m.price, m.kind)

    if p_low_end is not None and mapped[-1].idx != p_low_end.idx:
        if mapped[-1].kind == "L":
            if p_low_end.price <= mapped[-1].price:
                mapped[-1] = p_low_end
        else:
            mapped.append(p_low_end)

    if len(mapped) == 6 and [p.kind for p in mapped] == ["H", "L", "H", "L", "H", "L"]:
        if mapped[3].price > mapped[1].price and mapped[4].price < mapped[2].price:
            labels = [
                f"{wave_prefix}-a",
                f"{wave_prefix}-b",
                f"{wave_prefix}-c",
                f"{wave_prefix}-d",
                f"{wave_prefix}-e",
            ]
            labeled = list(zip(labels, mapped[1:]))
            desc = "收斂三角形整理（a-b-c-d-e 逐波壓縮蓄勢）"
            return labeled, desc

    if len(mapped) >= 4:
        pts4 = _reduce_pivots_to_target(mapped, 4)
        if len(pts4) == 4 and [p.kind for p in pts4] == ["H", "L", "H", "L"]:
            pa, pb, pc = pts4[1], pts4[2], pts4[3]
            is_truncated = pc.price > pa.price
            c_tag = f"{wave_prefix}-c(失敗C/強勢縮腳)" if is_truncated else f"{wave_prefix}-c"
            labeled = [(f"{wave_prefix}-a", pa), (f"{wave_prefix}-b", pb), (c_tag, pc)]
            style = (
                "平台型／失敗 C 浪（守穩 a 低點，籌碼惜售）"
                if is_truncated
                else "標準 A-B-C 鋸齒修正"
            )
            desc = (
                f"{style}：{wave_prefix}-a({pa.price:.0f}) → "
                f"{wave_prefix}-b({pb.price:.0f}) → {wave_prefix}-c({pc.price:.0f})"
            )
            return labeled, desc

    if len(mapped) >= 2 and mapped[1].kind == "L":
        pa = mapped[1]
        labeled = [(f"{wave_prefix}-a", pa)]
        if len(mapped) >= 3 and mapped[2].kind == "H":
            pb = mapped[2]
            labeled.append((f"{wave_prefix}-b", pb))
            return (
                labeled,
                f"走完 {wave_prefix}-a({pa.price:.0f}) 與 {wave_prefix}-b({pb.price:.0f})，觀察 {wave_prefix}-c 回測",
            )
        return labeled, f"單波修正 {wave_prefix}-a({pa.price:.0f})"

    return [], "橫向強勢整理"


def _fallback_fib_box(
    df: pd.DataFrame, stock_id: str, stock_name: str, reason: str
) -> WaveAnalysisResult:
    win = df.tail(min(60, len(df))).copy()
    hi_pos = int(win["high"].values.argmax())
    lo_pos = int(win["low"].values.argmin())
    hi_idx = int(win.index[hi_pos]) if hasattr(win.index, "__getitem__") else hi_pos
    lo_idx = int(win.index[lo_pos]) if hasattr(win.index, "__getitem__") else lo_pos
    # prefer positional into original df after reset
    win2 = df.tail(min(60, len(df))).reset_index(drop=True)
    base = len(df) - len(win2)
    hi_rel = int(win2["high"].values.argmax())
    lo_rel = int(win2["low"].values.argmin())
    hi_idx = base + hi_rel
    lo_idx = base + lo_rel
    hi_p = float(df["high"].iloc[hi_idx])
    lo_p = float(df["low"].iloc[lo_idx])
    dates = pd.to_datetime(df["date"]).dt.strftime("%m/%d")
    hi_d = dates.iloc[hi_idx]
    lo_d = dates.iloc[lo_idx]
    span = max(hi_p - lo_p, 1e-6)
    fibs = {
        "箱頂壓力 (1.00)": round(hi_p, 1),
        "強勢關卡 (0.618)": round(lo_p + 0.618 * span, 1),
        "多空分界 (0.500)": round(lo_p + 0.500 * span, 1),
        "回測支撐 (0.382)": round(lo_p + 0.382 * span, 1),
        "箱底防守 (0.00)": round(lo_p, 1),
    }
    summary = [
        "情境預估：非標準波浪（自動降級：黃金分割箱型模式）",
        f"降級原因：{reason}",
        f"60日區間：{lo_d} 低 {lo_p:.1f} ～ {hi_d} 高 {hi_p:.1f}",
        f"多空分界：中線 {fibs['多空分界 (0.500)']}｜強勢 {fibs['強勢關卡 (0.618)']}｜支撐 {fibs['回測支撐 (0.382)']}",
    ]
    report_text = "\n".join(
        [
            f"【{stock_id} {stock_name}｜結構重疊・自動切換黃金分割箱型模式】",
            f"■ 判讀說明：{reason}（不強行標記 1-2-3-4-5 假浪號）",
            f"■ 60日箱型區間：{lo_d} 低 {lo_p:.1f} ～ {hi_d} 高 {hi_p:.1f}",
            (
                f"■ 關鍵分界位：箱頂 {fibs['箱頂壓力 (1.00)']}｜強勢 {fibs['強勢關卡 (0.618)']}｜"
                f"中線 {fibs['多空分界 (0.500)']}｜支撐 {fibs['回測支撐 (0.382)']}｜箱底 {fibs['箱底防守 (0.00)']}"
            ),
            "■ 推論非買訊",
        ]
    )
    return WaveAnalysisResult(
        mode="FALLBACK_FIB_BOX",
        title_badge="結構重疊｜黃金分割箱型模式",
        confidence_note="不強套波浪・以關鍵價位為準｜推論非買訊",
        fib_levels=fibs,
        targets=dict(fibs),
        forecast_levels=dict(fibs),
        invalidation_price=lo_p,
        chart_summary_lines=summary,
        detailed_report_text=report_text,
        direction="side",
        iron_ok=False,
        notes=[reason, "推論非買訊"],
        title_zh="結構重疊｜黃金分割箱型模式",
    )


def _fallback_vpa_box(
    df: pd.DataFrame, stock_id: str, stock_name: str, reason: str
) -> WaveAnalysisResult:
    win = df.tail(min(30, len(df))).reset_index(drop=True)
    base = len(df) - len(win)
    if "volume" in win.columns and float(win["volume"].sum() or 0) > 0:
        max_rel = int(win["volume"].values.argmax())
    else:
        max_rel = len(win) - 1
    max_vol_idx = base + max_rel
    v_hi = float(df["high"].iloc[max_vol_idx])
    v_lo = float(df["low"].iloc[max_vol_idx])
    v_d = pd.to_datetime(df["date"]).dt.strftime("%m/%d").iloc[max_vol_idx]
    fibs = {"爆量上緣壓力": round(v_hi, 1), "爆量下緣支撐": round(v_lo, 1)}
    summary = [
        f"情境預估：爆量 K 線防線模式（{reason}）",
        f"最大量日：{v_d} 壓力 {v_hi:.1f} ／ 支撐 {v_lo:.1f}",
    ]
    report = "\n".join(summary + ["■ 推論非買訊"])
    return WaveAnalysisResult(
        mode="FALLBACK_VPA",
        title_badge="波動受限｜爆量區間防線模式",
        confidence_note="不強套波浪・觀察量價表態｜推論非買訊",
        fib_levels=fibs,
        targets=dict(fibs),
        forecast_levels=dict(fibs),
        invalidation_price=v_lo,
        chart_summary_lines=summary,
        detailed_report_text=report,
        direction="side",
        iron_ok=False,
        notes=[reason, "推論非買訊"],
        title_zh="波動受限｜爆量區間防線模式",
    )


def analyze_wave_structure(
    df: pd.DataFrame, stock_id: str = "", stock_name: str = "", **_kwargs
) -> WaveAnalysisResult:
    df = _normalize_ohlcv(df)
    n = len(df)
    if n == 0:
        return _fallback_vpa_box(df if len(df) else pd.DataFrame({"date":[],"open":[],"high":[],"low":[],"close":[],"volume":[]}), stock_id, stock_name, reason="無日K")
    dates_fmt = pd.to_datetime(df["date"]).dt.strftime("%m/%d").values
    last_close = float(df["close"].iloc[-1])
    last_date = dates_fmt[-1]

    avg_vol = float(df["volume"].tail(20).mean()) if "volume" in df.columns else 0.0
    if n < 30 or avg_vol < 35:
        return _fallback_vpa_box(
            df, stock_id, stock_name, reason="近20日均量偏低或波動受限，不強套波浪"
        )

    raw_macro = extract_adaptive_zigzag(df, pct_thresh=0.14, atr_mult=1.35)
    macro_pivots = collapse_composite_corrections(raw_macro)
    if len(macro_pivots) < 3:
        return _fallback_fib_box(
            df, stock_id, stock_name, reason="波段轉折不足，改以60日箱型與黃金分割觀察"
        )

    recent_cut = max(0, n - 90)
    recent_lows = [p for p in macro_pivots if p.kind == "L" and p.idx >= recent_cut]
    if not recent_lows:
        recent_lows = [p for p in macro_pivots if p.kind == "L"]
    if not recent_lows:
        return _fallback_fib_box(
            df, stock_id, stock_name, reason="缺乏明確底部起漲錨點，切換黃金分割模式"
        )

    w0 = min(recent_lows, key=lambda p: p.price)
    seq = [p for p in macro_pivots if p.idx >= w0.idx]

    if len(seq) >= 4 and [p.kind for p in seq[:4]] == ["L", "H", "L", "H"]:
        p0, p1, p2, p3 = seq[0], seq[1], seq[2], seq[3]
        w1_len = p1.price - p0.price
        w2_retrace = (p1.price - p2.price) / max(w1_len, 1e-6)
        w3_len = p3.price - p2.price
        w3_ext = w3_len / max(w1_len, 1e-6)

        if 0.20 <= w2_retrace < 0.99 and p3.price > p1.price and w3_len >= 0.85 * w1_len:
            p4 = seq[4] if (len(seq) >= 5 and seq[4].kind == "L") else None
            if p4 is None and p3.idx + 1 < n:
                tail = df.iloc[p3.idx :]
                min_rel = int(np.argmin(tail["low"].values))
                min_idx = p3.idx + min_rel
                min_val = float(df["low"].iloc[min_idx])
                if min_val < p3.price * 0.96:
                    p4 = Pivot(min_idx, dates_fmt[min_idx], min_val, "L")

            if p4 is not None and p4.price > p1.price:
                w1_subs, w1_desc = decompose_impulse_subwaves(df, p0, p1, "1")
                w2_subs, w2_desc = decompose_corrective_subwaves(df, p1, p2, "2")
                w3_subs, w3_desc = decompose_impulse_subwaves(df, p2, p3, "3")
                w4_end_arg = None if (len(seq) < 6) else p4
                w4_subs, w4_desc = decompose_corrective_subwaves(df, p3, w4_end_arg, "4")

                eff_w4 = (
                    w4_subs[-1][1]
                    if (w4_subs and "4-c" in w4_subs[-1][0])
                    else p4
                )
                w4_retrace = (p3.price - eff_w4.price) / max(w3_len, 1e-6)

                w2_deep = w2_retrace >= 0.45
                w4_shallow = w4_retrace <= 0.45
                alternation_note = (
                    f"符合交替原則（第2浪深幅回撤 {w2_retrace*100:.1f}%，第4浪改走淺幅橫盤 {w4_retrace*100:.1f}%）"
                    if (w2_deep and w4_shallow)
                    else f"第2浪回撤 {w2_retrace*100:.1f}%、第4浪回撤 {w4_retrace*100:.1f}%"
                )

                t_break = round(p3.price, 1)
                t_0618 = round(eff_w4.price + 0.618 * w1_len, 1)
                t_1000 = round(eff_w4.price + 1.000 * w1_len, 1)

                leg_reports = [
                    WaveLegReport(
                        "第 1 大浪 (Wave 1)",
                        p0,
                        p1,
                        w1_subs,
                        f"+{w1_len:.1f} 點 (+{w1_len/p0.price*100:.1f}%)",
                        w1_desc,
                    ),
                    WaveLegReport(
                        "第 2 大浪 (Wave 2)",
                        p1,
                        p2,
                        w2_subs,
                        f"回撤 W1 的 {w2_retrace*100:.1f}%（守穩起點 {p0.price:.1f}）",
                        w2_desc,
                    ),
                    WaveLegReport(
                        "第 3 大浪 (Wave 3)",
                        p2,
                        p3,
                        w3_subs,
                        f"+{w3_len:.1f} 點（為 W1 的 {w3_ext:.2f} 倍，主升確認）",
                        w3_desc,
                    ),
                    WaveLegReport(
                        "第 4 大浪 (Wave 4・現況)",
                        p3,
                        eff_w4,
                        w4_subs,
                        f"回撤 W3 的 {w4_retrace*100:.1f}%（距 W1 頂 {p1.price:.1f} 尚有 {eff_w4.price - p1.price:.1f} 元緩衝）",
                        w4_desc,
                    ),
                ]

                major = [
                    ("(0)起漲", p0),
                    ("(1)", p1),
                    ("(2)", p2),
                    ("(3)", p3),
                    ("(4)測底", eff_w4),
                ]

                chart_summary = [
                    "情境預估：多頭推動浪（第 4 浪末端／準備第 5 浪）",
                    f"大浪結構：{p0.date_str}({p0.price:.0f}) → (1){p1.price:.0f} → (2){p2.price:.0f} → (3){p3.price:.0f} → (4){eff_w4.price:.0f}",
                    f"當前細微：{w4_desc}",
                    f"第 5 浪目標：過前高 {t_break:.1f} → 0.618倍 {t_0618:.1f} → 等浪 {t_1000:.1f}（失效線 {p1.price:.1f}）",
                ]

                report_lines = [
                    f"【{stock_id} {stock_name}｜全浪級與細微波結構拆解（基準日 {last_date} 收 {last_close:.1f}）】",
                    "■ 總體定性：多頭五浪推動結構（通過艾略特三鐵律），目前處於「第 4 浪末端／準備發動第 5 浪」",
                    f"■ 浪理檢核：{alternation_note}",
                    "",
                ]
                for lr in leg_reports:
                    report_lines.append(
                        f"• {lr.wave_name}｜{lr.start_piv.date_str}({lr.start_piv.price:.1f}) → {lr.end_piv.date_str}({lr.end_piv.price:.1f})｜{lr.ratio_note}"
                    )
                    report_lines.append(f"  └ 細微波：{lr.structure_note}")
                report_lines.extend(
                    [
                        "",
                        f"■ 第 5 大浪目標測算（以第 4 浪低點 {eff_w4.price:.1f} 起算）：",
                        f"  1. 前高確認關卡：{t_break:.1f} 元（帶量站穩即確認第 5 浪啟動）",
                        f"  2. 標準滿足區（0.618 × W1）：{t_0618:.1f} 元",
                        f"  3. 等浪延伸區（1.000 × W1）：{t_1000:.1f} 元",
                        f"■ 浪型失效線（Invalidate）：有效跌破第 1 浪高點 {p1.price:.1f} 元（違反不重疊鐵律，推動浪取消）",
                        "■ 推論非買訊",
                    ]
                )

                targets = {
                    "前高確認": t_break,
                    "W5_0.618x": t_0618,
                    "W5_1.00x": t_1000,
                }
                return WaveAnalysisResult(
                    mode="IMPULSE_BULL",
                    title_badge="推動浪架構成立（第4浪末端）",
                    confidence_note="全浪級＋細微波拆解｜推論非買訊",
                    anchor_start=p0,
                    major_pivots=major,
                    active_sub_pivots=w4_subs,
                    all_leg_reports=leg_reports,
                    targets=targets,
                    forecast_levels=dict(targets),
                    invalidation_price=p1.price,
                    chart_summary_lines=chart_summary,
                    detailed_report_text="\n".join(report_lines),
                    direction="up",
                    iron_ok=True,
                    confidence=0.72,
                    pivots=[p0, p1, p2, p3, eff_w4],
                    legs=leg_reports,
                    labels=["1", "2", "3", "4"],
                    notes=[alternation_note, "推論非買訊"],
                    title_zh="推動浪架構成立（第4浪末端）",
                )

    return _fallback_fib_box(
        df, stock_id, stock_name, reason="波浪重疊或處於箱型洗盤，不強套浪號"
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
    """產出兼顧大浪骨架與細微波標註的新版情境預估圖。回傳 out_path。"""
    _ensure_cjk_font(font_path)
    df = _normalize_ohlcv(df)
    if res is None:
        res = analyze_wave_structure(df, stock_id, stock_name)
    if not out_path:
        return ""

    view_df = df.tail(110).copy().reset_index(drop=True)
    idx_offset = len(df) - len(view_df)
    n = len(view_df)
    if n < 5:
        return ""
    x = np.arange(n)

    fig, (ax, ax_vol) = plt.subplots(
        2,
        1,
        figsize=(13.2, 8.0),
        dpi=180,
        gridspec_kw={"height_ratios": [3.4, 1.0], "hspace": 0.08},
        sharex=True,
    )
    fig.patch.set_facecolor("#111827")
    ax.set_facecolor("#182032")
    ax_vol.set_facecolor("#182032")

    ema20 = df["close"].ewm(span=20).mean().tail(n).values
    ema60 = df["close"].ewm(span=60).mean().tail(n).values
    ax.plot(x, ema20, color="#38BDF8", lw=1.2, alpha=0.80, zorder=2)
    ax.plot(x, ema60, color="#A78BFA", lw=1.3, alpha=0.75, zorder=2)

    price_span = float(view_df["high"].max() - view_df["low"].min()) or 1.0
    min_body = max(price_span * 0.004, 0.5)

    for i in range(n):
        o, h, l, c = view_df.loc[i, ["open", "high", "low", "close"]]
        color = "#EF4444" if c >= o else "#10B981"
        ax.plot([i, i], [l, h], color=color, lw=1.0, zorder=3)
        ax.add_patch(
            Rectangle(
                (i - 0.32, min(o, c)),
                0.64,
                max(abs(c - o), min_body),
                facecolor=color,
                edgecolor=color,
                zorder=4,
            )
        )
        if "volume" in view_df.columns:
            ax_vol.bar(i, view_df.loc[i, "volume"], width=0.65, color=color + "88", zorder=3)

    if res.mode in ("IMPULSE_BULL", "CORRECTIVE_ABC") and len(res.major_pivots) >= 3:
        for leg in res.all_leg_reports:
            if leg.sub_waves:
                sx = [leg.start_piv.idx - idx_offset] + [
                    p.idx - idx_offset for _, p in leg.sub_waves
                ]
                sy = [leg.start_piv.price] + [p.price for _, p in leg.sub_waves]
                vis_pairs = [(px, py) for px, py in zip(sx, sy) if 0 <= px < n]
                if len(vis_pairs) >= 2:
                    ax.plot(
                        [p[0] for p in vis_pairs],
                        [p[1] for p in vis_pairs],
                        color="#93C5FD",
                        lw=1.3,
                        ls="--",
                        alpha=0.85,
                        zorder=5,
                    )
                is_active_leg = "現況" in leg.wave_name
                for slabel, spiv in leg.sub_waves:
                    srx = spiv.idx - idx_offset
                    if any(spiv.idx == mp.idx for _, mp in res.major_pivots):
                        continue
                    if 0 <= srx < n:
                        is_h = spiv.kind == "H"
                        short_lbl = slabel.split("(")[0]
                        ax.text(
                            srx - (0.6 if "4-c" in slabel else 0.0),
                            spiv.price
                            + (price_span * 0.015 if is_h else -price_span * 0.018),
                            short_lbl,
                            fontsize=8.3 if is_active_leg else 7.4,
                            fontweight="bold",
                            color="#FDE68A" if is_active_leg else "#93C5FD",
                            ha="right" if "4-c" in slabel else "center",
                            va="bottom" if is_h else "top",
                            zorder=9,
                        )

        wx, wy = [], []
        for label, piv in res.major_pivots:
            rx = piv.idx - idx_offset
            if 0 <= rx < n:
                wx.append(rx)
                wy.append(piv.price)
                is_hi = piv.kind == "H"
                y_shift = price_span * 0.036 if is_hi else -price_span * 0.052
                ax.scatter(
                    [rx],
                    [piv.price],
                    color="#FBBF24",
                    s=58,
                    zorder=7,
                    edgecolors="#111827",
                    lw=1.2,
                )
                ax.annotate(
                    f"{label}\n{piv.price:.0f}",
                    xy=(rx, piv.price),
                    xytext=(rx, piv.price + y_shift),
                    ha="center",
                    va="bottom" if is_hi else "top",
                    fontsize=8.6,
                    fontweight="bold",
                    color="#111827",
                    bbox=dict(
                        boxstyle="round,pad=0.24",
                        facecolor="#FBBF24",
                        edgecolor="#F59E0B",
                        lw=1.0,
                    ),
                    zorder=8,
                )
        if len(wx) >= 2:
            ax.plot(wx, wy, color="#FBBF24", lw=2.4, zorder=6)

        if wx:
            t_0618 = res.targets.get("W5_0.618x", wy[-1] * 1.15)
            ax.annotate(
                "",
                xy=(min(n + 5, wx[-1] + 8), t_0618),
                xytext=(wx[-1], wy[-1]),
                arrowprops=dict(arrowstyle="->", color="#F97316", lw=2.3, ls="--"),
                zorder=7,
            )

        for (tname, tval), col in zip(
            res.targets.items(), ["#F87171", "#FB923C", "#FACC15"]
        ):
            ax.axhline(tval, color=col, lw=1.0, ls=":", alpha=0.85, zorder=2)
            ax.text(
                n + 0.8,
                tval,
                f"{tname} {tval:.1f}",
                color=col,
                fontsize=8.4,
                fontweight="bold",
                va="center",
            )

        if res.invalidation_price:
            inv = res.invalidation_price
            ax.axhline(inv, color="#34D399", lw=1.3, ls="-.", alpha=0.9, zorder=3)
            ax.text(
                n + 0.8,
                inv,
                f"失效線 {inv:.1f}",
                color="#34D399",
                fontsize=8.4,
                fontweight="bold",
                va="center",
            )
    else:
        for (fname, fval), col in zip(
            list(res.fib_levels.items()),
            ["#F87171", "#FB923C", "#FBBF24", "#38BDF8", "#34D399"],
        ):
            ax.axhline(fval, color=col, lw=1.2, ls="--", alpha=0.88, zorder=3)
            ax.text(
                n + 0.8,
                fval,
                f"{fname} {fval:.1f}",
                color=col,
                fontsize=8.4,
                fontweight="bold",
                va="center",
            )

    # X 軸固定 6～7 格，避免日期重疊
    step = max(1, n // 6)
    ticks = list(range(0, n, step))
    if not ticks or ticks[-1] != n - 1:
        if ticks and (n - 1) - ticks[-1] <= step // 2:
            ticks[-1] = n - 1
        else:
            ticks.append(n - 1)
    ticks = sorted(set(t for t in ticks if 0 <= t < n))[:7]
    ax_vol.set_xticks(ticks)
    ax_vol.set_xticklabels(
        [pd.to_datetime(view_df["date"].iloc[t]).strftime("%Y/%m/%d") for t in ticks],
        fontsize=8.8,
        color="#CBD5E1",
        fontweight="bold",
    )
    ax_vol.set_xlim(-1.5, n + 15)
    ymax = view_df["high"].max() * 1.15
    if res.targets.get("W5_1.00x"):
        ymax = max(ymax, float(res.targets["W5_1.00x"]) * 1.05)
    ax.set_ylim(view_df["low"].min() * 0.86, ymax)

    ax.set_title(
        f"{stock_id} {stock_name}｜{res.title_badge}（{res.confidence_note}）",
        fontsize=12.8,
        fontweight="bold",
        color="#F8FAFC",
        loc="left",
        pad=12,
    )
    box_lines = []
    for lr in res.all_leg_reports:
        parts = lr.wave_name.split(" ")
        short_w = "".join(parts[:2]) if len(parts) >= 2 else lr.wave_name
        box_lines.append(f"• {short_w}：{lr.structure_note}")
    if not box_lines:
        box_lines = res.chart_summary_lines[:4]
    ax.text(
        0.012,
        0.96,
        "\n".join(box_lines[:5]),
        transform=ax.transAxes,
        va="top",
        ha="left",
        fontsize=8.2,
        color="#F1F5F9",
        bbox=dict(
            boxstyle="round,pad=0.45",
            facecolor="#0F172A",
            edgecolor="#475569",
            alpha=0.92,
        ),
        zorder=10,
    )

    for a in (ax, ax_vol):
        a.grid(True, color="#334155", lw=0.6, alpha=0.55)
        a.tick_params(axis="y", colors="#CBD5E1", labelsize=9)
        for sp in ["top", "right"]:
            a.spines[sp].set_visible(False)
        for sp in ["left", "bottom"]:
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
