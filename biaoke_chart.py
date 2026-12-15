# -*- coding: utf-8 -*-
"""飆大視窗專用結構圖：個股看官方日 K 量先價行。

只給按了「飆大」之後的對話。不是介紹圖、不是決策卡、不進海選。
個股主圖＝日 K：近窗仍有效爆大量日最高當壓、最低當撐（與大量區專圖同一套）。
15／60 分只拿來看大盤／台指期，不准畫在這張個股圖上。
連點軌道是輔助（兩個更低的高＝下降壓／兩個更高的低或 2–4 低＝上升軌）；不夠兩點就不畫。
通道＝主連點＋平行另一緣（二擇一），升／降軌道破壞才算轉折。
1～5 只准從已確認的錨往前推（大盤＝他自己的第五波高；個股＝下降壓的前高），不准亂數。
不准把「三日底點不破」畫成他的固定公式。
"""
from __future__ import annotations

import logging
import math
import os
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
from matplotlib import patches
from matplotlib.collections import LineCollection, PolyCollection

plt.rcParams["axes.unicode_minus"] = False  # 量軸不准出現「− 0」孤號

from wayne_navigator import (
    _fp,
    _mpl_serial,
    configure_lookup_vol_axis,
    lookup_vol_to_display,
    paint_lookup_ohlc_candles,
    paint_lookup_volume_bars,
)

BIAOKE_CHART_DPI = 200
# 偏好用語＝演化區（圖上連點／壓撐延長空白）；不是保證、不是買訊
EVOLUTION_ZONE_LABEL = "演化區（不是保證・不是買訊）"

logger = logging.getLogger("WayneBot.BiaokeChart")

_BG = "#ffffff"
_PANEL = "#ffffff"
_GRID = "#cfd8dc"
_TEXT = "#1f2933"
_UP = "#e53935"
_DN = "#00897b"
_HALT = "#9e9e9e"
_PRESS = "#ad1457"
# 2026-10-29：撐色加深（與大量區同）；壓維持
_HOLD = "#0a4d1c"
_DOWN_TRACK = "#6a1b9a"
_UP_TRACK = "#0277bd"
_CH_ASC = "#00897b"  # 上升通道雙線（對齊附圖青綠色調，白底可讀）
_CH_DESC = "#00838f"  # 下降通道雙線
_WASH = "#ef6c00"
_SPIKE_VOL = "#f9a825"
# 查股結構橫式：選定 C 後加寬仍擠 → 時間窗改≈八個月（約 168 根）讓每天 K 更清楚
# 大量撐壓近窗不動。官方柱 only；不准造假。未點頭不准合主。
# 固定可視窗滾動（2026-10-20 鎖）：新交易日進來就拿掉最左邊一天，不准窗一直拉長變擠。
_BARS_MAX_MONTHS = 9
_BARS_PER_MONTH = 21  # 台股約月均交易日
_BARS_MAX = int(_BARS_MAX_MONTHS * _BARS_PER_MONTH)  # 189
_BARS = 168  # ≈八個月（v78b：加寬後仍擠才改窗）；必須 ≤ _BARS_MAX
_BARS_MIN = 150  # 備援下限（短資料才縮）
_FUTURE = 10
assert _BARS_MIN <= _BARS <= _BARS_MAX


def structure_visible_bars(
    bars: Optional[Sequence[Dict[str, Any]]],
    *,
    max_bars: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """結構圖可視窗：固定根數尾段；新一日進 → 最左一日出。

    台股開市日柱（Asia/Taipei 日 K）已由官方表給出；這裡只裁可視長度。
    短於窗寬時整段留下（資料不夠不硬補假柱）。不准改買訊／OHLC。
    """
    rows = list(bars or [])
    cap = int(max_bars if max_bars is not None else _BARS)
    if cap < 1:
        return rows
    if len(rows) <= cap:
        return rows
    return rows[-cap:]


_PROJECT = "#e65100"
_FORK = "#5d4037"
_FUTURE_BG = "#fff6e0"
_WINDOW_BG = "#ffe0b2"
_HALO = "#ffffff"
_FRAME = "#90a4ae"
_MUTED = "#607d8b"
# 查股結構圖只留右邊股價／量刻度（左邊拿掉，避免雙軸互壓）
# 主圖左右略拉長：回收左緣空白給 K 區，右溝仍留「最可能」整盒
_FIG_LEFT = 0.028
_FIG_RIGHT = 0.918
# 結構圖右緣：再收讓右軸股價／量刻度完整落在藍框內（v78c）；K 靠八個月窗＋軸內右白
_STRUCTURE_FIG_RIGHT = 0.905
# 直式 4:5：縮圖靠右，左邊留給頭牌，不准今K／日期壓進迷你圖
_LOOKUP_LOCATOR_LEFT = 0.575
_FIG_BOTTOM = 0.055
_FIG_BOTTOM_FB = 0.062
# 舊直式：頭牌帶在圖上方。橫式：介紹帶在上方，下緣＝主圖上緣（不准浮在 K 上壓柱）
_STOCK_MAIN_TOP = 0.658
# 橫式：選定 C 頭欄較緊 → 主圖上緣抬高＝K 區更大（v78）
_STOCK_MAIN_TOP_FULLBLEED = 0.792
_LOCATOR_LEFT = 0.500
_LOCATOR_WIDTH = _FIG_RIGHT - _LOCATOR_LEFT
_STOCK_LOCATOR_BOTTOM = 0.690
_STOCK_LOCATOR_HEIGHT = 0.278
# 橫式頭欄較矮：長窗迷你圖若開會擠 v4；61 預設關 locator，常數仍留直式／備援
_STOCK_LOCATOR_BOTTOM_FB = _STOCK_MAIN_TOP_FULLBLEED + 0.018
_STOCK_LOCATOR_HEIGHT_FB = max(
    0.14,
    0.990 - 0.0135 - _STOCK_LOCATOR_BOTTOM_FB - 0.008,
)
# 縮圖右緣＝主圖右緣，上下一條線。
_STOCK_LOCATOR_RECT = (
    _LOCATOR_LEFT,
    _STOCK_LOCATOR_BOTTOM,
    _LOCATOR_WIDTH,
    _STOCK_LOCATOR_HEIGHT,
)
_STOCK_LOCATOR_RECT_FB = (
    _LOCATOR_LEFT,
    _STOCK_LOCATOR_BOTTOM_FB,
    _STRUCTURE_FIG_RIGHT - _LOCATOR_LEFT,
    _STOCK_LOCATOR_HEIGHT_FB,
)
# 三藍籃筐（頭欄／主圖／成交量）同一左右緣；與 61-support-bluebox 對齊
_STRUCTURE_BOX_X = 1.6
_STRUCTURE_BOX_W = 96.6
_STRUCTURE_BOX_EC = "#90caf9"
_STRUCTURE_BOX_LW = 1.35
# pad 過大＝上邊框被 figure 裁掉；rounding 保留圓角
_STRUCTURE_BOX_STYLE = "round,pad=0.08,rounding_size=0.50"
# 頭欄藍框上緣：上邊框線必須完整入鏡（pad 太小＝上線被裁掉）
_STRUCTURE_TOP_PAD = 0.72
_HEADER_X = 4.60
_HEADER_X_FB = 5.20
# 今K／漲跌：右對齊藍框右內緣；有迷你圖時對齊縮圖左緣
_SPOT_X = _LOCATOR_LEFT * 100.0 - 0.25
# 附圖右欄靠籃筐右內緣（縮小右空白，三行放大後才填得滿）
_SPOT_X_NO_LOCATOR = _STRUCTURE_BOX_X + _STRUCTURE_BOX_W - 1.55
_SPOT_Y = 97.35
# 左上頭牌可佔到縮圖左側空白前（今K已移走）；橫式無迷你圖時拉寬晶片列
_HEADER_CHIP_MAX = 48.5
_HEADER_CHIP_MAX_FB = 82.0
# 查股結構圖橫式 16:9（1600×900）。大量撐壓常數 figsize 不动，查股這張另送。
_STRUCTURE_LOOKUP_FIG = (1600 / 129, 900 / 129)
# 右溝／通道／壓撐／昨收今收／最可能：同一字級＋同一盒 pad（不准忽大忽小）
_STRUCTURE_TAG_SIZE = 11
_STRUCTURE_TAG_PAD = 0.22
# 橫式頭欄（選定 C）：股號／股名／當天股價同大；開高低量／爆大量列同小
# v78b：右上三行再放大填滿，與左欄視覺平衡
_STRUCTURE_TITLE_FS = 32
_STRUCTURE_SPOT_FS = 32
_STRUCTURE_META_FS = 15
_STRUCTURE_SPOT_MOVE_FS = 20
_STRUCTURE_SPOT_STAMP_FS = 17
_STRUCTURE_SPOT_LAB_FS = 15
# 右上三行（今K｜較昨日｜查詢戳）等距；C 緊框內仍要能撐開
_STRUCTURE_SPOT_ROW_GAP = 6.20
# 選定 C：日期數字與後面「開／高」之間的明確空白（不准 08開／02高）
# _ow 低估粗體數字寬 → 乘補償＋硬 gap
_STRUCTURE_DATE_OHLC_GAP = 2.60
_STRUCTURE_DATE_WIDTH_SCALE = 1.22


def _style_frame(ax, *, hide_top=False) -> None:
    for sp in ax.spines.values():
        sp.set_color(_FRAME)
        sp.set_linewidth(0.85)
    if hide_top:
        ax.spines["top"].set_visible(False)


def _bar_is_halt(row: Dict[str, Any]) -> bool:
    if bool(row.get("is_halt")):
        return True
    try:
        vol = float(row.get("volume") or 0)
        hi = float(row.get("high") or 0)
        lo = float(row.get("low") or 0)
        return vol <= 0 and abs(hi - lo) <= 1e-8
    except (TypeError, ValueError):
        return False


def _md(raw: Any) -> str:
    t = str(raw or "").replace("-", "")[:8]
    if len(t) == 8 and t.isdigit():
        return f"{int(t[4:6])}/{int(t[6:8])}"
    return str(raw or "").strip()


def _axis_ticks(n: int, extra: Sequence[int] = ()) -> List[int]:
    """頭尾必留。靠近尾端或爆量日的中間刻度拿掉，避免日期標互壓。

    爆量／下一層日若離最後一根不足標籤縫，只留最後一根（爆量另有豎虛線＋量標），不准日刻互壓。
    3081／1605：鄰距門檻 ≥12（八個月窗 bold MM/DD）；差 8 根仍會黏成「09/1609/30」。
    優先序：頭／尾日 > 爆量／下一層 extra > 一般步進刻。任意相鄰不得 < min_label_gap。
    """
    n = int(n or 0)
    if n <= 0:
        return []
    if n == 1:
        return [0]
    last = n - 1
    # 標籤寬（MM/DD bold）約需 ≥12 根才不互壓；8 根仍會黏成「09/1609/30」（1605）
    min_label_gap = max(12, n // 16)
    # extra 離尾日不足縫＝不進軸（與互壓門檻同一把尺；舊門檻 4／8 會雙留）
    extras = [
        int(x)
        for x in extra
        if 0 <= int(x) < n and int(x) not in (0, last) and abs(int(x) - last) >= min_label_gap
    ]
    extras_set = set(extras)
    step = max(n // 7, 4)
    raw = list(range(0, n, step))
    if last not in raw:
        raw.append(last)
    for x in extras:
        if x not in raw:
            raw.append(x)
    keep: List[int] = []
    for i in sorted(set(raw)):
        if i in (0, last) or i in extras_set:
            keep.append(i)
            continue
        if any(abs(i - e) < min_label_gap for e in extras_set):
            continue
        if abs(i - last) < min_label_gap:
            continue
        keep.append(i)
    # 再掃：任意相鄰不夠縫 → 置換／丟棄（不准尾日與爆量雙留互壓）
    thinned: List[int] = []
    for i in keep:
        if not thinned:
            thinned.append(i)
            continue
        prev = thinned[-1]
        if abs(i - prev) >= min_label_gap:
            thinned.append(i)
            continue
        if prev == 0:
            # 頭日必留；過近的下一刻丟掉（尾日不可能貼頭）
            continue
        if i == last or (i in extras_set and prev not in extras_set):
            thinned[-1] = i
        # else: 丟一般 i（或第二個 extra）
    if last not in thinned:
        thinned.append(last)
    thinned = sorted(set(thinned))
    cleaned: List[int] = []
    for i in thinned:
        if cleaned and abs(i - cleaned[-1]) < min_label_gap:
            prev = cleaned[-1]
            if prev == 0:
                continue
            if i == last or (i in extras_set and prev not in extras_set):
                cleaned[-1] = i
            continue
        cleaned.append(i)
    if last not in cleaned:
        cleaned.append(last)
        cleaned = sorted(set(cleaned))
        # 尾日擠到前一刻 → 置換（含前一刻是 extra）
        fixed: List[int] = []
        for i in cleaned:
            if fixed and abs(i - fixed[-1]) < min_label_gap:
                if i == last and fixed[-1] != 0:
                    fixed[-1] = i
                continue
            fixed.append(i)
        cleaned = fixed
    return cleaned


def _ymd_full(raw: Any) -> str:
    t = str(raw or "").replace("-", "")[:8]
    if len(t) == 8 and t.isdigit():
        return f"{t[:4]}-{t[4:6]}-{t[6:8]}"
    return str(raw or "").strip()


def _twse_tick(price: float) -> float:
    """台股現貨跳動（顯示用）；不准把演算軌價留兩位假小數蓋數字。"""
    p = abs(float(price))
    if p < 10:
        return 0.01
    if p < 50:
        return 0.05
    if p < 100:
        return 0.1
    if p < 500:
        return 0.5
    if p < 1000:
        return 1.0
    return 5.0


def _px(val: Any) -> str:
    try:
        n = float(val)
    except (TypeError, ValueError):
        return "—"
    if n != n:  # NaN
        return "—"
    tick = _twse_tick(n)
    n = round(n / tick) * tick
    # 消浮點尾渣（例 4580.0000002）
    n = float(f"{n:.10f}")
    if abs(n - round(n)) < 1e-9:
        return f"{int(round(n))}"
    if tick >= 0.1:
        return f"{n:.1f}".rstrip("0").rstrip(".")
    return f"{n:.2f}".rstrip("0").rstrip(".")


def _px_quote(val: Any) -> str:
    """官方開高低收／昨收顯示：與高低卡／介紹／大量區同源 ``_fmt_price``。

    不准套現股跳動把 ETF（如 0050 收 114.8）改寫成 115。
    演算軌／插值價仍用 ``_px``。
    """
    from wayne_navigator import _fmt_price

    return _fmt_price(val)


def _fmt_axis_int(v, _p=None) -> str:
    """右軸整數：0 只寫 0，不准 unicode 負號或「- 0」。"""
    try:
        n = float(v)
    except (TypeError, ValueError):
        return ""
    if abs(n) < 0.5:
        return "0"
    return f"{int(round(n)):,}"


def _vol(val: Any) -> str:
    """量標一律「張」。誤存股數（≥500萬）先 ÷1000，不准把股數寫成張。"""
    try:
        raw = float(val or 0)
    except (TypeError, ValueError):
        return "—"
    if raw >= 5_000_000:
        raw = raw / 1000.0
    try:
        n = int(round(raw))
    except (TypeError, ValueError):
        return "—"
    return f"{n:,}張"


def _paint_aligned_kv_row(
    ax,
    x0: float,
    y: float,
    cells: Sequence[Tuple[str, str]],
    *,
    color: str,
    size: float,
    col_xs: Optional[Sequence[float]] = None,
    gap: float = 2.35,
) -> List[float]:
    """頭欄開／高／低／量：同一組欄位 x 對齊，單位（張）跟數字同一欄不互壓。

    cells＝[(標, 值), ...]；col_xs 有給就沿用，否則依本列從 x0 量寬。
    爆大量壓撐列應從 header_x（與最近收盤同左緣）起算，不准對當日「高」欄縮進。
    回傳各欄左緣，供下一列共用。
    """
    bits = [(str(a or "").strip(), str(b or "").strip()) for a, b in (cells or []) if str(a or "").strip()]
    if not bits:
        return list(col_xs or [])
    starts: List[float] = []
    cursor = float(x0)
    for i, (lab, val) in enumerate(bits):
        if col_xs is not None and i < len(col_xs):
            cx = float(col_xs[i])
        else:
            cx = cursor
        starts.append(cx)
        text = f"{lab} {val}".strip() if val else lab
        ax.text(
            cx,
            y,
            text,
            color=color,
            fontproperties=_fp(size, "bold"),
            va="center",
            ha="left",
            zorder=22,
            clip_on=False,
        )
        cursor = cx + _ow(text, size) + float(gap)
    return starts


def _bar_ohlc(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "date": str(row.get("date") or ""),
        "open": row.get("open"),
        "high": row.get("high"),
        "low": row.get("low"),
        "close": row.get("close"),
        "volume": row.get("volume"),
    }


def _pivots(highs: Sequence[float], lows: Sequence[float], *, left: int = 3) -> Tuple[List[int], List[int]]:
    n = len(highs)
    hi_p: List[int] = []
    lo_p: List[int] = []
    if n < left * 2 + 1:
        return hi_p, lo_p
    for i in range(left, n - 1):
        window_h = highs[i - left : i + left + 1]
        window_l = lows[i - left : i + left + 1]
        if highs[i] >= max(window_h) and highs[i] > 0:
            hi_p.append(i)
        if lows[i] <= min(window_l) and lows[i] > 0:
            lo_p.append(i)
    return hi_p, lo_p


def _desc_high_pair(hi_p: Sequence[int], highs: Sequence[float]) -> Optional[Tuple[int, int]]:
    """只連最近兩個樞紐高，而且後高必須更低。中間若有更高的高，不准跳過去畫假下降壓。"""
    if len(hi_p) < 2:
        return None
    i, j = int(hi_p[-2]), int(hi_p[-1])
    if j - i < 3:
        return None
    if highs[j] >= highs[i] * 0.999:
        return None
    mid = highs[i + 1 : j]
    if mid and max(mid) > highs[i] + 1e-9:
        return None
    return i, j


def _asc_low_pair(lo_p: Sequence[int], lows: Sequence[float]) -> Optional[Tuple[int, int]]:
    """只連最近兩個樞紐低，而且後低必須更高。中間若有更低的低，不准跳過去畫假上升撐。"""
    if len(lo_p) < 2:
        return None
    i, j = int(lo_p[-2]), int(lo_p[-1])
    if j - i < 3:
        return None
    if lows[j] <= lows[i] * 1.001:
        return None
    mid = lows[i + 1 : j]
    if mid and min(mid) < lows[i] - 1e-9:
        return None
    return i, j


def _rail_broken(last: float, y_now: float, *, above_is_ok: bool) -> bool:
    """上升撐：收在線下＝壞；下降壓：收在線上＝已過（不算『還壓著』）。"""
    if not y_now:
        return False
    if above_is_ok:
        return float(last) < float(y_now)
    return float(last) > float(y_now)


def _rail_slope_too_steep(
    x1: float, y1: float, x2: float, y2: float, *, span: float, n: int
) -> bool:
    """斜率過陡＝連點不可當有效撐／壓延長（例如兩點價差吃掉整段高低幅）。"""
    dx = float(x2) - float(x1)
    if dx < 3:
        return True
    dy = abs(float(y2) - float(y1))
    if span <= 0:
        return False
    # 每根漲超過全日高低幅 4% 就當過陡（2383 3930→5255 會觸發）
    return (dy / dx) > (span * 0.04)


def _pivot_pairs(
    pivots: Sequence[int],
    values: Sequence[float],
    *,
    ascending: bool,
    min_gap: int = 5,
    look: int = 10,
) -> List[Tuple[int, int]]:
    """從近窗樞紐找可用連點：升＝後低更高；降＝後高更低。中間不准被反向極端打穿。"""
    pts = [int(p) for p in pivots if 0 <= int(p) < len(values)]
    if len(pts) < 2:
        return []
    recent = pts[-look:] if len(pts) > look else pts
    out: List[Tuple[int, int]] = []
    for ai in range(len(recent)):
        for bi in range(ai + 1, len(recent)):
            i, j = recent[ai], recent[bi]
            if j - i < min_gap:
                continue
            yi, yj = float(values[i]), float(values[j])
            if yi <= 0 or yj <= 0:
                continue
            if ascending:
                if yj <= yi * 1.001:
                    continue
                mid = [float(values[k]) for k in range(i + 1, j)]
                if mid and min(mid) < yi - 1e-9:
                    continue
            else:
                if yj >= yi * 0.999:
                    continue
                mid = [float(values[k]) for k in range(i + 1, j)]
                if mid and max(mid) > yi + 1e-9:
                    continue
            out.append((i, j))
    return out


def _channel_width_touch(
    base_i: int,
    base_j: int,
    base_y1: float,
    base_y2: float,
    touch_pivots: Sequence[int],
    highs: Sequence[float],
    lows: Sequence[float],
    *,
    above: bool,
    span: float,
    n: int,
) -> Optional[Tuple[int, float, float]]:
    """以他的主連點為底線，找平行寬度觸點（升軌找高；降壓找低）。用官方高低核對包覆。"""
    best: Optional[Tuple[int, float, float]] = None
    x1, x2 = float(base_i), float(base_j)
    for k in touch_pivots:
        kk = int(k)
        if kk < base_i or kk >= n:
            continue
        # 觸點最好落在兩連點之間或稍後，太遠就不像同一條通道
        if kk > base_j + max(18, (base_j - base_i) * 2):
            continue
        base_at = _line_at(x1, base_y1, x2, base_y2, float(kk))
        tv = float(highs[kk] if above else lows[kk])
        if tv <= 0:
            continue
        width = (tv - base_at) if above else (base_at - tv)
        if width < span * _CHANNEL_WIDTH_MIN or width > span * _CHANNEL_WIDTH_MAX:
            continue
        inside = 0
        total = 0
        breach = 0
        for t in range(base_i, n):
            b = _line_at(x1, base_y1, x2, base_y2, float(t))
            hi = float(highs[t])
            lo = float(lows[t])
            if hi <= 0 or lo <= 0:
                continue
            total += 1
            if above:
                lo_b, hi_b = b, b + width
            else:
                lo_b, hi_b = b - width, b
            # 柱體有重疊通道才算「在裡面」
            if lo <= hi_b + span * 0.01 and hi >= lo_b - span * 0.01:
                inside += 1
            if above and hi > hi_b + span * 0.05:
                breach += 1
            if (not above) and lo < lo_b - span * 0.05:
                breach += 1
        if total < 8:
            continue
        ratio = inside / max(total, 1)
        if ratio < 0.55:
            continue
        freshness = 1.0 - (n - 1 - kk) / max(n, 1)
        score = ratio * 2.0 + freshness * 0.8 - breach * 0.12
        score -= abs(width / span - _CHANNEL_WIDTH_TARGET) * _CHANNEL_WIDTH_PENALTY
        # 觸點靠近第二連點加分（跟他畫法：通道寬度常由近段極端定）
        score += max(0.0, 1.0 - abs(kk - base_j) / max(n * 0.25, 1)) * 0.35
        if best is None or score > best[2]:
            best = (kk, width, score)
    return best


# 他自己寫死「M/D M/D兩天低點來畫」才收（例：上升軌道已改變，(9/16 10/13兩天低點來畫)）
_BIAOKE_RISING_LOW_PAIR_RE = re.compile(
    r"(\d{1,2})\s*[／/]\s*(\d{1,2})\s+(\d{1,2})\s*[／/]\s*(\d{1,2})\s*"
    r"[兩两]?天低點來畫"
)


def _ymd8(raw: Any) -> str:
    t = str(raw or "").replace("-", "")[:8]
    return t if len(t) == 8 and t.isdigit() else ""


def _md_pair_to_ymd(
    m1: int, d1: int, m2: int, d2: int, *, as_of: str
) -> Optional[Tuple[str, str]]:
    """把 M/D×2 對成 YYYYMMDD；年從 as_of（貼文日）推，不准跨到未來。"""
    as_of8 = _ymd8(as_of)
    if not as_of8:
        return None
    y = int(as_of8[:4])
    as_i = int(as_of8)

    def _one(yy: int, m: int, d: int) -> Optional[str]:
        if not (1 <= int(m) <= 12 and 1 <= int(d) <= 31):
            return None
        return f"{int(yy):04d}{int(m):02d}{int(d):02d}"

    a = _one(y, m1, d1)
    b = _one(y, m2, d2)
    if not a or not b:
        return None
    # 貼文在年初、錨點跨年：第一日若晚於 as_of，退一年
    if int(a) > as_i:
        a = _one(y - 1, m1, d1) or a
    if int(b) > as_i:
        b = _one(y - 1, m2, d2) or b
    if not a or not b or int(a) >= int(b):
        return None
    return a, b


def parse_biaoke_rising_rail_low_dates(
    text: str, *, as_of: str = ""
) -> Optional[Tuple[str, str]]:
    """只認他自己寫的「M/D M/D兩天低點來畫」；須同句／近窗帶到上升軌。不准發明。"""
    blob = str(text or "")
    if not blob:
        return None
    if "上升軌" not in blob and "上升軌道" not in blob:
        return None
    m = _BIAOKE_RISING_LOW_PAIR_RE.search(blob)
    if not m:
        return None
    return _md_pair_to_ymd(
        int(m.group(1)),
        int(m.group(2)),
        int(m.group(3)),
        int(m.group(4)),
        as_of=as_of or "",
    )


def latest_biaoke_named_rising_lows(
    db_path: str,
) -> Optional[Tuple[str, str, str]]:
    """最新一則他自己點的加權上升軌兩低日。回 (d1,d2,post_id)；沒有就 None。"""
    path = str(db_path or "").strip()
    if not path or not os.path.isfile(path):
        return None
    try:
        import sqlite3

        con = sqlite3.connect(path)
        try:
            rows = con.execute(
                "SELECT id, date, text FROM biaoke_posts "
                "WHERE text LIKE '%低點來畫%' "
                "ORDER BY date DESC, time DESC LIMIT 40"
            ).fetchall()
        finally:
            con.close()
    except Exception:
        logger.debug("latest_biaoke_named_rising_lows fail", exc_info=True)
        return None
    for pid, pdate, ptext in rows:
        pair = parse_biaoke_rising_rail_low_dates(str(ptext or ""), as_of=str(pdate or ""))
        if pair:
            return pair[0], pair[1], str(pid or "")
    return None


def build_asc_channel_from_low_dates(
    rows: Sequence[Dict[str, Any]],
    d1: str,
    d2: str,
) -> Dict[str, Any]:
    """用他點過的兩天官方低連上升軌＋平行壓。不是買訊、不數 5／9。"""
    rows = list(rows or [])
    n = len(rows)
    # 兩錨＋中間至少幾根；他點的日期對上即可，不准因窗短丟掉
    if n < 6:
        return {}
    key1, key2 = _ymd8(d1), _ymd8(d2)
    if not key1 or not key2 or key1 >= key2:
        return {}
    date_to_i = {
        _ymd8(r.get("date")): i for i, r in enumerate(rows) if _ymd8(r.get("date"))
    }
    if key1 not in date_to_i or key2 not in date_to_i:
        return {}
    i, j = int(date_to_i[key1]), int(date_to_i[key2])
    if j - i < 3:
        return {}
    highs = [float(r.get("high") or 0) for r in rows]
    lows = [float(r.get("low") or 0) for r in rows]
    closes = [float(r.get("close") or 0) for r in rows]
    y1, y2 = float(lows[i]), float(lows[j])
    if y1 <= 0 or y2 <= 0:
        return {}
    last = float(closes[-1] or 0)
    pos_lows = [v for v in lows if v > 0]
    if not pos_lows:
        return {}
    span = max(max(highs) - min(pos_lows), 1.0)
    hi_p, _lo_p = _pivots(highs, lows, left=3)
    touch = _channel_width_touch(
        i, j, y1, y2, hi_p, highs, lows, above=True, span=span, n=n
    )
    if not touch:
        # 他點的兩低仍要畫：寬度用兩點間（含）官方最高當觸點，不准發明假價
        best_k, best_hi = -1, 0.0
        for k in range(i, j + 1):
            hv = float(highs[k] or 0)
            if hv > best_hi:
                best_hi, best_k = hv, k
        if best_k < 0 or best_hi <= 0:
            return {}
        base_at = _line_at(float(i), y1, float(j), y2, float(best_k))
        width = float(best_hi - base_at)
        if width < span * 0.02:
            return {}
        touch = (best_k, width, 1.0)
    tk, width, _sc = touch
    ty = float(highs[int(tk)])
    td = str(rows[int(tk)].get("date") or "")
    base_now = _line_at(float(i), y1, float(j), y2, float(n - 1))
    top_now = base_now + float(width)
    if last < base_now - span * 0.02:
        pos, alive = "破上升軌", False
    elif last > top_now + span * 0.02:
        pos, alive = "過平行壓", True
    elif last >= base_now + float(width) * 0.66:
        pos, alive = "靠近平行壓", True
    elif last <= base_now + float(width) * 0.34:
        pos, alive = "靠近上升軌", True
    else:
        pos, alive = "上升通道中段", True
    # tip 用語跟自動軌同一套；不准特別標「自動／非他點名／他自己點的」
    if alive:
        tip = (
            f"上升軌：{_md(key1)}低{_px(y1)}～{_md(key2)}低{_px(y2)}；"
            f"平行壓貼 {_md(td)}高{_px(ty)}；現況{pos}。"
            f"破上升軌才像轉折。不是買訊。"
        )
        label = f"上升軌通道　{pos}"
    else:
        # 官方收盤破軌＝升通道失效（盤中未收不當收；呼叫端應改判下降）
        tip = (
            f"上升軌：{_md(key1)}低{_px(y1)}～{_md(key2)}低{_px(y2)}；"
            f"平行壓貼 {_md(td)}高{_px(ty)}；官方收盤已破上升軌，舊升通道失效。"
            f"不是買訊。"
        )
        label = "上升軌通道　已失效"
    return {
        "kind": "asc",
        "label": label,
        "tip": tip,
        "pos": pos,
        "alive": bool(alive),
        "width": float(width),
        "base": ((i, y1, key1), (j, y2, key2)),
        "upper": ((i, y1 + float(width), key1), (j, y2 + float(width), key2)),
        "lower": ((i, y1, key1), (j, y2, key2)),
        "touch": (int(tk), float(ty), td),
        "base_now": float(base_now),
        "rail_now": float(top_now),
        "score": 99.0,
        "name_u": "平行壓",
        "name_l": "上升軌",
        "source": "biaoke_named",
    }


def channel_prefer_named_rising_or_infer(
    rows: Sequence[Dict[str, Any]],
    d1: str,
    d2: str,
) -> Dict[str, Any]:
    """具名兩低升軌仍有效就用；官方收盤破軌則舊升失效，改走 infer 改判下降。

    盤中未收不當收（呼叫端必須餵已收／臉柱同源）。不是買訊。
    """
    named = build_asc_channel_from_low_dates(rows, d1, d2) or {}
    if named and named.get("alive"):
        return named
    inferred = infer_parallel_channel(rows) or {}
    if named and not named.get("alive"):
        if inferred.get("kind") == "desc":
            out = dict(inferred)
            out["reclass_from"] = "asc_break_named"
            (a1, ay1, ad1), (a2, ay2, ad2) = named.get("base") or ((0, 0, ""), (0, 0, ""))
            head = (
                f"官方收盤跌破他點的上升軌（{_md(ad1)}低{_px(ay1)}～"
                f"{_md(ad2)}低{_px(ay2)}），舊升通道失效；"
            )
            tip0 = str(out.get("tip") or "").strip()
            out["tip"] = (head + tip0) if tip0 else (head + "改畫下降壓。不是買訊。")
            pos = str(out.get("pos") or "").strip()
            out["label"] = (
                f"下降壓通道　{pos}　升軌已失效" if pos else "下降壓通道　升軌已失效"
            )
            return out
        # 尚無合格下降候選：只標升軌失效＋明說未畫下降壓；alive=False 供畫層降權（灰）
        out = dict(named)
        out["reclass_from"] = "asc_break_named"
        out["alive"] = False
        tip0 = str(out.get("tip") or "").strip()
        note = "尚無合格下降壓，本圖未改畫下降壓。"
        if "未改畫下降壓" not in tip0 and "未畫下降壓" not in tip0:
            out["tip"] = (tip0 + note) if tip0 else (note + "不是買訊。")
        lab = str(out.get("label") or "").strip()
        if "未畫下降壓" not in lab:
            out["label"] = (lab + "　未畫下降壓") if lab else "上升軌通道　已失效　未畫下降壓"
        return out
    return inferred


def _prefer_narrower_channel_candidate(
    best: Dict[str, Any],
    cands: Sequence[Dict[str, Any]],
    *,
    span: float,
) -> Dict[str, Any]:
    """最高分仍過寬時，改採同向較窄且仍合格的候選（分數次佳、寬度優先）。"""
    if span <= 0 or not best or not cands:
        return best
    bw = float(best.get("width") or 0)
    if bw / span <= _CHANNEL_WIDTH_NARROW_PICK:
        return best
    kind = str(best.get("kind") or "")
    pool = [
        c
        for c in cands
        if str(c.get("kind") or "") == kind
        and float(c.get("width") or 0) / span <= _CHANNEL_WIDTH_NARROW_PICK
    ]
    if not pool:
        return best
    return max(pool, key=lambda c: float(c.get("score") or 0))


def infer_parallel_channel(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """依飆大連點長上升／下降通道（二擇一、兩條平行線）。

    桌面規則原文精神：
    - 高連更低高＝下降壓（上軌）；平行下緣貼合理低＝通道下軌
    - 同次級／更高低連點＝上升軌（下軌）；平行上緣貼合理高＝通道上軌
    - 升／降軌道破壞才算轉折；個股不數 5／9 當操作
    - 兩種不准同時畫；不是買訊
    - WB-28：官方收盤跌破上升軌（收 < 升軌延長 − 2% 高低幅）→ 舊升通道失效，
      改判／改畫下降通道；盤中未收不當收。
    若他已點名兩天低點來畫，呼叫端應先走 channel_prefer_named_rising_or_infer。
    """
    rows = list(rows or [])
    n = len(rows)
    if n < 24:
        return {}
    highs = [float(r.get("high") or 0) for r in rows]
    lows = [float(r.get("low") or 0) for r in rows]
    closes = [float(r.get("close") or 0) for r in rows]
    last = float(closes[-1] or 0)
    pos_lows = [v for v in lows if v > 0]
    if not pos_lows:
        return {}
    span = max(max(highs) - min(pos_lows), 1.0)
    hi_p, lo_p = _pivots(highs, lows, left=3)
    cands: List[Dict[str, Any]] = []

    def _pack_desc(
        i: int, j: int, *, bonus: float = 0.0, min_span: int = 10
    ) -> None:
        # 常規主軌至少約兩週；破升改判時可放寬到 ≥5 根（仍要過包覆閘）
        if int(j) - int(i) < int(min_span):
            return
        touch = _channel_width_touch(
            i, j, highs[i], highs[j], lo_p, highs, lows, above=False, span=span, n=n
        )
        if not touch or _rail_slope_too_steep(i, highs[i], j, highs[j], span=span, n=n):
            return
        k, width, score = touch
        top_now = _line_at(i, highs[i], j, highs[j], n - 1)
        base_now = top_now - width
        if last > top_now + span * 0.02:
            pos, alive = "過下降壓", False
        elif last < base_now - span * 0.02:
            pos, alive = "破平行撐", True
        elif last >= base_now + width * 0.66:
            pos, alive = "靠近下降壓", True
        elif last <= base_now + width * 0.34:
            pos, alive = "靠近平行撐", True
        else:
            pos, alive = "下降通道中段", True
        # 較長真連點加分（兩點距離夠才像他畫的軌道）
        span_bonus = min((int(j) - int(i)) / 24.0, 1.0) * 0.45
        cands.append(
            {
                "kind": "desc",
                "score": float(score)
                + bonus
                + span_bonus
                + (0.35 if alive and last < top_now else 0.0),
                "alive": alive,
                "pos": pos,
                "width": width,
                "base": (
                    (i, highs[i], str(rows[i].get("date") or "")),
                    (j, highs[j], str(rows[j].get("date") or "")),
                ),
                "touch": (k, lows[k], str(rows[k].get("date") or "")),
                "base_now": base_now,
                "rail_now": top_now,
            }
        )

    def _pack_asc(i: int, j: int, *, bonus: float = 0.0) -> None:
        if int(j) - int(i) < 10:
            return
        touch = _channel_width_touch(
            i, j, lows[i], lows[j], hi_p, highs, lows, above=True, span=span, n=n
        )
        if not touch or _rail_slope_too_steep(i, lows[i], j, lows[j], span=span, n=n):
            return
        k, width, score = touch
        base_now = _line_at(i, lows[i], j, lows[j], n - 1)
        top_now = base_now + width
        if last < base_now - span * 0.02:
            pos, alive = "破上升軌", False
        elif last > top_now + span * 0.02:
            pos, alive = "過平行壓", True
        elif last >= base_now + width * 0.66:
            pos, alive = "靠近平行壓", True
        elif last <= base_now + width * 0.34:
            pos, alive = "靠近上升軌", True
        else:
            pos, alive = "上升通道中段", True
        span_bonus = min((int(j) - int(i)) / 24.0, 1.0) * 0.45
        cands.append(
            {
                "kind": "asc",
                "score": float(score)
                + bonus
                + span_bonus
                + (0.35 if alive and last > base_now else -0.35),
                "alive": alive,
                "pos": pos,
                "width": width,
                "base": (
                    (i, lows[i], str(rows[i].get("date") or "")),
                    (j, lows[j], str(rows[j].get("date") or "")),
                ),
                "touch": (k, highs[k], str(rows[k].get("date") or "")),
                "base_now": base_now,
                "rail_now": top_now,
            }
        )

    def _score_near() -> None:
        for c in cands:
            j = int(c["base"][1][0])
            c["score"] = float(c["score"]) + (j / max(n, 1)) * 0.4
            if c["kind"] == "desc" and last < float(c["rail_now"]):
                c["score"] += 0.45  # 收在下降壓下＝他還在講「還壓著」
            if c["kind"] == "asc" and last > float(c["base_now"]):
                c["score"] += 0.35

    def _pack_desc_reclass() -> None:
        """破升後補抓下降：主降對可短至 5 根；近窗 look 加寬。"""
        seen = {
            (int(c["base"][0][0]), int(c["base"][1][0]))
            for c in cands
            if c.get("kind") == "desc"
        }
        down_r = _desc_high_pair(hi_p, highs)
        if down_r:
            ij = (int(down_r[0]), int(down_r[1]))
            if ij not in seen:
                _pack_desc(ij[0], ij[1], bonus=0.65, min_span=5)
                seen.add(ij)
        for i, j in _pivot_pairs(hi_p, highs, ascending=False, min_gap=5, look=12):
            if (i, j) in seen:
                continue
            _pack_desc(i, j, bonus=0.15, min_span=5)
            seen.add((i, j))
        # 只給新補的降候選加近端分（舊 cand 已加過）
        for c in cands:
            if c.get("_scored"):
                continue
            j = int(c["base"][1][0])
            c["score"] = float(c["score"]) + (j / max(n, 1)) * 0.4
            if c["kind"] == "desc" and last < float(c["rail_now"]):
                c["score"] += 0.45
            if c["kind"] == "asc" and last > float(c["base_now"]):
                c["score"] += 0.35
            c["_scored"] = True

    # 1) 他的標準下降壓：最近兩樞紐高、後高更低、中間不高過前高
    down = _desc_high_pair(hi_p, highs)
    if down:
        _pack_desc(int(down[0]), int(down[1]), bonus=0.55)
    # 備援：近窗其他合格更低高連點（仍要過包覆閘；min_gap=10＝有長度的兩點）
    for i, j in _pivot_pairs(hi_p, highs, ascending=False, min_gap=10, look=8):
        if down and (i, j) == (int(down[0]), int(down[1])):
            continue
        _pack_desc(i, j, bonus=0.05)

    # 2) 上升軌：優先同段 2 低連 4 低（下降壓確認後）；否則更高低連點
    up = None
    if down:
        up = _impulse_support_pair(rows, int(down[0]))
    if up is None:
        up = _asc_low_pair(lo_p, lows)
    if up:
        _pack_asc(int(up[0]), int(up[1]), bonus=0.55)
    for i, j in _pivot_pairs(lo_p, lows, ascending=True, min_gap=10, look=8):
        if up and (i, j) == (int(up[0]), int(up[1])):
            continue
        _pack_asc(i, j, bonus=0.05)

    if not cands:
        return {}

    # 二擇一：還壓著的下降壓優先於已破的上升軌；兩邊都活就比分＋近端
    _score_near()
    for c in cands:
        c["_scored"] = True

    best = max(cands, key=lambda c: float(c["score"]))
    # 若最佳是升、但同時有明顯還壓著的降，改採降（兩種不准並存）
    if best["kind"] == "asc":
        pressed = [
            c
            for c in cands
            if c["kind"] == "desc" and last < float(c["rail_now"]) and c.get("alive")
        ]
        if pressed:
            best = max(pressed, key=lambda c: float(c["score"]))
    elif best["kind"] == "desc" and last > float(best["rail_now"]):
        held = [
            c
            for c in cands
            if c["kind"] == "asc" and last > float(c["base_now"]) and c.get("alive")
        ]
        if held and float(held[0]["score"]) > float(best["score"]) - 0.2:
            best = max(held, key=lambda c: float(c["score"]))

    reclass_from = ""
    # WB-28：官方收盤破上升軌 → 舊升失效，改判下降（必要時放寬建降）
    # 試渲 before 可設 WAYNE_CHANNEL_NO_RECLASS=1 暫時關掉改判（不准進話筒預設）
    _skip_reclass = str(os.environ.get("WAYNE_CHANNEL_NO_RECLASS") or "").strip() in (
        "1",
        "true",
        "TRUE",
        "yes",
    )

    def _primary_asc_broken() -> bool:
        if not up:
            return False
        ui, uj = int(up[0]), int(up[1])
        y1, y2 = float(lows[ui]), float(lows[uj])
        if y1 <= 0 or y2 <= 0:
            return False
        base_now = _line_at(float(ui), y1, float(uj), y2, float(n - 1))
        return _rail_broken(last, base_now, above_is_ok=True)

    def _reclass_asc_break() -> None:
        nonlocal best, reclass_from
        desc_cands = [c for c in cands if c["kind"] == "desc"]
        if not desc_cands:
            _pack_desc_reclass()
            desc_cands = [c for c in cands if c["kind"] == "desc"]
        if desc_cands:
            best = max(desc_cands, key=lambda c: float(c["score"]))
            reclass_from = "asc_break"

    _primary_broken = _primary_asc_broken()
    if (
        not _skip_reclass
        and best["kind"] == "asc"
        and (not best.get("alive") or _primary_broken)
    ):
        _reclass_asc_break()

    best = _prefer_narrower_channel_candidate(best, cands, span=span)

    if (
        not _skip_reclass
        and best["kind"] == "asc"
        and _primary_broken
    ):
        _reclass_asc_break()

    kind = str(best["kind"])
    (x1, y1, d1), (x2, y2, d2) = best["base"]
    tk, ty, td = best["touch"]
    width = float(best["width"])
    if kind == "asc":
        upper = ((x1, y1 + width, d1), (x2, y2 + width, d2))
        lower = ((x1, y1, d1), (x2, y2, d2))
        if best.get("alive"):
            label = f"上升軌通道　{best['pos']}"
            tip = (
                f"上升軌：{_md(d1)}低{_px(y1)}～{_md(d2)}低{_px(y2)}；"
                f"平行壓貼 {_md(td)}高{_px(ty)}；現況{best['pos']}。"
                f"破上升軌才像轉折。不是買訊。"
            )
        elif _skip_reclass:
            # 試渲 before：還原舊句（破了仍掛升通道）
            label = f"上升軌通道　{best['pos']}"
            tip = (
                f"上升軌：{_md(d1)}低{_px(y1)}～{_md(d2)}低{_px(y2)}；"
                f"平行壓貼 {_md(td)}高{_px(ty)}；現況{best['pos']}。"
                f"破上升軌才像轉折。不是買訊。"
            )
        else:
            label = "上升軌通道　已失效"
            tip = (
                f"上升軌：{_md(d1)}低{_px(y1)}～{_md(d2)}低{_px(y2)}；"
                f"平行壓貼 {_md(td)}高{_px(ty)}；官方收盤已破上升軌，舊升通道失效。"
                f"不是買訊。"
            )
        name_u, name_l = "平行壓", "上升軌"
    else:
        upper = ((x1, y1, d1), (x2, y2, d2))
        lower = ((x1, y1 - width, d1), (x2, y2 - width, d2))
        if reclass_from == "asc_break":
            label = f"下降壓通道　{best['pos']}　升軌已失效"
            tip = (
                f"官方收盤跌破上升軌，舊升通道失效；改畫下降壓："
                f"{_md(d1)}高{_px(y1)}～{_md(d2)}高{_px(y2)}；"
                f"平行撐貼 {_md(td)}低{_px(ty)}；現況{best['pos']}。"
                f"不是買訊。"
            )
        else:
            label = f"下降壓通道　{best['pos']}"
            tip = (
                f"下降壓：{_md(d1)}高{_px(y1)}～{_md(d2)}高{_px(y2)}；"
                f"平行撐貼 {_md(td)}低{_px(ty)}；現況{best['pos']}。"
                f"過下降壓才像準備突破機會，不是保證、不是買訊。"
            )
        name_u, name_l = "下降壓", "平行撐"
    out = {
        "kind": kind,
        "label": label,
        "tip": tip,
        "pos": best["pos"],
        "alive": bool(best["alive"]),
        "width": width,
        "base": best["base"],
        "upper": upper,
        "lower": lower,
        "touch": (tk, ty, td),
        "base_now": float(best["base_now"]),
        "rail_now": float(best["rail_now"]),
        "score": float(best["score"]),
        "name_u": name_u,
        "name_l": name_l,
    }
    if reclass_from:
        out["reclass_from"] = reclass_from
    return out


def _paint_parallel_channel(
    ax,
    ch: Dict[str, Any],
    *,
    seam: float,
    x_lo: float,
    x_hi: float,
    y_lo: float,
    y_hi: float,
    n: int,
    rail_lw: Optional[float] = None,
    rail_dash: Any = None,
    rail_halo: Optional[float] = None,
    rail_color: Optional[str] = None,
    draw_markers: bool = True,
) -> None:
    """畫上升或下降通道兩條平行線；標籤強制落在軸內，不准切一半。

    真連點只標主軌兩點＋平行寬度觸點。平行緣是主軌平移，不准再撒假樞紐點。
    rail_* 只給大盤大量區加粗；省略時結構圖仍是細虛線。
    draw_markers=False：個股大量區淡灰藍趨勢線（不標價、不撒點）。
    """
    if not ch:
        return
    kind = str(ch.get("kind") or "")
    # 顏色跟他用語對齊：下降壓紫、上升軌藍；失效一律降權灰（大盤加粗色也不准當活軌）
    alive = bool(ch.get("alive"))
    if not alive:
        color = "#90a4ae"
    elif rail_color:
        color = str(rail_color)
    else:
        color = _UP_TRACK if kind == "asc" else _DOWN_TRACK
    upper = ch.get("upper") or ()
    lower = ch.get("lower") or ()
    if len(upper) < 2 or len(lower) < 2:
        return
    (ux1, uy1, _ud1), (ux2, uy2, _ud2) = upper
    (lx1, ly1, _ld1), (lx2, ly2, _ld2) = lower
    # 有效才延長進演化區；已壞／已過只畫到最近一根
    # 上升／下降區間兩條平行軌：全程細虛線（不准實線）
    rail_hi = float(x_hi) if alive else float(seam)
    for x1, y1, x2, y2 in (
        (ux1, uy1, ux2, uy2),
        (lx1, ly1, lx2, ly2),
    ):
        _paint_extended_rail(
            ax,
            float(x1),
            float(y1),
            float(x2),
            float(y2),
            seam=float(seam),
            x_lo=float(x_lo),
            x_hi=rail_hi,
            y_lo=float(y_lo),
            y_hi=float(y_hi),
            color=color,
            ls_body=_CHANNEL_RAIL_DASH if rail_dash is None else rail_dash,
            ls_fut=_CHANNEL_RAIL_DASH if rail_dash is None else rail_dash,
            lw=float(_CHANNEL_RAIL_LW if rail_lw is None else rail_lw),
            halo=0.55 if rail_halo is None else float(rail_halo),
        )
    if not draw_markers:
        return
    touch = ch.get("touch")
    if touch:
        ax.scatter(
            [float(touch[0])],
            [float(touch[1])],
            color=color,
            s=36,
            zorder=7,
            edgecolors="white",
            linewidths=0.7,
        )
    # 主軌兩點＝真樞紐；升＝下緣低點、降＝上緣高點。不准把平行緣端點當連點。
    if kind == "asc":
        ax.scatter(
            [float(lx1), float(lx2)],
            [float(ly1), float(ly2)],
            color=color,
            s=28,
            zorder=6,
            edgecolors="white",
            linewidths=0.6,
        )
    else:
        ax.scatter(
            [float(ux1), float(ux2)],
            [float(uy1), float(uy2)],
            color=color,
            s=28,
            zorder=6,
            edgecolors="white",
            linewidths=0.6,
        )
    # 軌價標籤走右溝；通道狀態改上頭牌晶片，不准壓在 K 棒上


def _line_at(x1: float, y1: float, x2: float, y2: float, x: float) -> float:
    if x2 == x1:
        return y2
    return y1 + (y2 - y1) * (x - x1) / (x2 - x1)


def _clip_line(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    x_lo: float,
    x_hi: float,
    y_lo: float,
    y_hi: float,
) -> Optional[Tuple[float, float, float, float]]:
    """兩點連線拉到圖框左右，超出上下就裁。不准另造樞紐。"""
    x1, y1, x2, y2 = float(x1), float(y1), float(x2), float(y2)
    x_lo, x_hi = float(x_lo), float(x_hi)
    y_lo, y_hi = float(y_lo), float(y_hi)
    if x_hi <= x_lo or y_hi <= y_lo:
        return None
    if abs(x2 - x1) < 1e-9:
        if not (x_lo <= x1 <= x_hi):
            return None
        lo, hi = sorted((y1, y2))
        a, b = max(y_lo, lo), min(y_hi, hi)
        if b <= a:
            return None
        return x1, a, x1, b

    def y_at(x: float) -> float:
        return _line_at(x1, y1, x2, y2, x)

    def x_at(y: float) -> float:
        return x1 + (x2 - x1) * (y - y1) / (y2 - y1)

    xl, xr = x_lo, x_hi
    yl, yr = y_at(xl), y_at(xr)

    def _fit(x: float, y: float) -> Optional[Tuple[float, float]]:
        if y_lo <= y <= y_hi:
            return x, y
        if abs(y2 - y1) < 1e-9:
            return None
        yb = y_hi if y > y_hi else y_lo
        xn = x_at(yb)
        if xn < x_lo - 1e-6 or xn > x_hi + 1e-6:
            return None
        return max(x_lo, min(x_hi, xn)), yb

    left = _fit(xl, yl)
    right = _fit(xr, yr)
    if left is None or right is None:
        return None
    xa, ya = left
    xb, yb = right
    if xa > xb:
        xa, ya, xb, yb = xb, yb, xa, ya
    if xb - xa < 0.6:
        return None
    return xa, ya, xb, yb


# 上升／下降區間雙軌：實線段略長、空隙略短＝可讀不花；結構圖線寬仍細、壓撐主線略清楚。
_CHANNEL_RAIL_DASH = (0, (1.55, 1.05))
_CHANNEL_RAIL_LW = 1.15
# 平行通道寬度閘（近窗高低幅比例；專業預設偏窄，避免大寬包覆把軌畫成「太空」）
_CHANNEL_WIDTH_MIN = 0.035
_CHANNEL_WIDTH_MAX = 0.45
_CHANNEL_WIDTH_TARGET = 0.28
_CHANNEL_WIDTH_PENALTY = 0.95
_CHANNEL_WIDTH_NARROW_PICK = 0.35


def _paint_extended_rail(
    ax,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    seam: float,
    x_lo: float,
    x_hi: float,
    y_lo: float,
    y_hi: float,
    color: str,
    ls_body: Any = "-",
    ls_fut: Any = (0, (4, 2.2)),
    lw: float = 1.35,
    halo: float = 0.9,
) -> None:
    """預設：實線拉到最近一根，虛線進演化區。通道可改全程細虛線。"""
    clipped = _clip_line(
        x1, y1, x2, y2, x_lo=x_lo, x_hi=x_hi, y_lo=y_lo, y_hi=y_hi
    )
    if not clipped:
        return
    xa, ya, xb, yb = clipped
    if xa < seam:
        xs = [xa, min(xb, seam)]
        ys = [ya, _line_at(x1, y1, x2, y2, xs[1])]
        _halo_line(ax, xs, ys, color, lw=float(lw), halo=float(halo), ls=ls_body, z=5)
    if xb > seam:
        xs = [max(xa, seam), xb]
        ys = [_line_at(x1, y1, x2, y2, xs[0]), yb]
        _halo_line(ax, xs, ys, color, lw=float(lw), halo=float(halo), ls=ls_fut, z=5)


def analyze_structure(bars: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """從官方日 K 還原他那套：量價高低、連點、破線洗盤。不數段。"""
    from biaoke_brain import volume_first_price

    rows = list(bars or [])
    out: Dict[str, Any] = {"n": len(rows)}
    if len(rows) < 8:
        return out
    highs = [float(r.get("high") or 0) for r in rows]
    lows = [float(r.get("low") or 0) for r in rows]
    closes = [float(r.get("close") or 0) for r in rows]
    vols = [float(r.get("volume") or 0) for r in rows]
    struct = volume_first_price(rows, lookback=min(40, len(rows)))
    out["struct"] = struct
    spike_hi = float(struct.get("spike_high") or 0)
    spike_lo = float(struct.get("spike_low") or 0)
    spike_date = str(struct.get("spike_date") or "")
    spike_i = 0
    want = spike_date.replace("-", "")[:8]
    for i, r in enumerate(rows):
        if str(r.get("date") or "").replace("-", "")[:8] == want:
            spike_i = i
            break
    out["spike_i"] = spike_i
    out["spike_bar"] = _bar_ohlc(rows[spike_i]) if 0 <= spike_i < len(rows) else {}
    out["last_bar"] = _bar_ohlc(rows[-1])
    last = closes[-1] if closes else 0
    broke = False
    reclaim = False
    saw_over = False
    for i in range(spike_i + 1, len(rows)):
        if spike_lo and lows[i] < spike_lo:
            broke = True
        if broke and closes[i] >= spike_lo:
            reclaim = True
        if spike_hi and closes[i] >= spike_hi:
            saw_over = True
    out["wash"] = bool(broke and reclaim and last >= spike_lo)
    out["under_support"] = bool(spike_lo and last < spike_lo)
    out["over_press"] = bool(spike_hi and last >= spike_hi)
    out["distribution"] = bool(saw_over and last < spike_lo and not out["wash"])
    hi_p, lo_p = _pivots(highs, lows)
    down = _desc_high_pair(hi_p, highs)
    up = None
    if down:
        up = _impulse_support_pair(rows, int(down[0]))
    if up is None:
        up = _asc_low_pair(lo_p, lows)
    out["down_track"] = down
    out["up_track"] = up
    # 無上升連點時仍給 bool，避免窗滾後缺鍵讓出圖／測試當 None。
    out["up_broken"] = False
    out["up_steep"] = False
    n = len(rows)
    notes: List[str] = []
    last_bar = out.get("last_bar") or {}
    spike_bar = out.get("spike_bar") or {}
    if last_bar:
        notes.append(
            f"最近收盤日 {_ymd_full(last_bar.get('date'))} "
            f"開 {_px_quote(last_bar.get('open'))} 高 {_px_quote(last_bar.get('high'))} "
            f"低 {_px_quote(last_bar.get('low'))} 收 {_px_quote(last_bar.get('close'))} "
            f"量 {_vol(last_bar.get('volume'))}"
        )
    if spike_hi and spike_lo:
        notes.append(
            f"官方日K（不是15分）量先價行：爆大量那一天 {_ymd_full(spike_date) or spike_date} "
            f"開 {_px_quote(spike_bar.get('open'))} 高 {_px_quote(spike_hi)} 當壓、"
            f"低 {_px_quote(spike_lo)} 當撐、收 {_px_quote(spike_bar.get('close'))} "
            f"量 {_vol(spike_bar.get('volume'))}；站上撐後等價穩量縮才進，否則放棄。"
        )
    if down:
        a, b = down
        y_now = _line_at(a, highs[a], b, highs[b], n - 1)
        out["down_now"] = y_now
        out["down_pts"] = (
            (a, highs[a], str(rows[a].get("date") or "")),
            (b, highs[b], str(rows[b].get("date") or "")),
        )
        if last < y_now:
            notes.append(
                f"下降連點 {_md(rows[a].get('date'))}高{_px(highs[a])}～"
                f"{_md(rows[b].get('date'))}高{_px(highs[b])}，"
                f"延長到最近約 {_px(y_now)}，還壓著；要過這價才像真突破下降壓"
            )
        else:
            notes.append(
                f"下降連點 {_md(rows[a].get('date'))}高{_px(highs[a])}～"
                f"{_md(rows[b].get('date'))}高{_px(highs[b])}，"
                f"延長到最近約 {_px(y_now)}，收在上面；還要量價確認"
            )
    if up:
        a, b = up
        y_now = _line_at(a, lows[a], b, lows[b], n - 1)
        out["up_now"] = y_now
        out["up_pts"] = (
            (a, lows[a], str(rows[a].get("date") or "")),
            (b, lows[b], str(rows[b].get("date") or "")),
        )
        broken = _rail_broken(last, y_now, above_is_ok=True)
        out["up_broken"] = broken
        span_u = max(max(highs) - min(lows), 1.0) if highs and lows else 1.0
        out["up_steep"] = _rail_slope_too_steep(a, lows[a], b, lows[b], span=span_u, n=n)
        if broken:
            notes.append(
                f"上升連點 {_md(rows[a].get('date'))}低{_px(lows[a])}～"
                f"{_md(rows[b].get('date'))}低{_px(lows[b])}，"
                f"延長到最近約 {_px(y_now)}，收在下面，這條上升軌先當壞了；"
                f"壞掉就不往演化區延長當還有效"
            )
        else:
            notes.append(
                f"上升連點 {_md(rows[a].get('date'))}低{_px(lows[a])}～"
                f"{_md(rows[b].get('date'))}低{_px(lows[b])}，"
                f"延長到最近約 {_px(y_now)}，收在上面；破這條才像軌壞掉"
            )
    else:
        out["up_broken"] = False
    if out["wash"]:
        notes.append("破撐之後又站回，比較像破線洗盤，不是保證")
    elif out.get("distribution"):
        notes.append("過壓之後又掉回撐下，比較像出貨，不是洗盤")
    # 大量日高／低判斷句（收在低下／已過高等）全股票都不打進結構圖
    # 上升／下降通道二擇一（平行雙線）；與單軌連點並行記錄，畫圖時通道優先
    ch = infer_parallel_channel(rows)
    if ch:
        out["channel"] = ch
        notes.append(str(ch.get("tip") or ch.get("label") or ""))
    out["highs"] = highs
    out["lows"] = lows
    out["closes"] = closes
    out["vols"] = vols
    proj = project_next(out)
    out["project"] = proj
    if proj.get("label"):
        notes.append("圖上演算：" + str(proj.get("label")))
    out["notes"] = notes
    # 破大量區撐 → NEXT／原文目標（D4／D5-T1）；非買訊、不准假價
    try:
        from biaoke_next_support import attach_next_support

        sid0 = str((out.get("struct") or {}).get("sid") or "")
        if not sid0 and rows:
            sid0 = str(rows[-1].get("stock_id") or rows[-1].get("sid") or "")
        attach_next_support(out, sid=sid0, bars=rows)
    except Exception:
        logger.debug("結構圖下一撐掛載略過", exc_info=True)
    return out


def project_next(info: Dict[str, Any]) -> Dict[str, Any]:
    """用壓撐＋連點＋量縮，演算接下來幾根最可能碰到哪。不是預測保證。

    準度來自他自己的順序，不是等幅測距：
    收在撐下先放棄；出貨往撐下；洗盤／站上撐都要價穩量縮才把攻壓當最可能，
    量沒縮就先整理。過壓先當壓轉撐；下降連點還壓著就不要畫保證續漲。
    """
    n = int(info.get("n") or 0)
    closes = list(info.get("closes") or [])
    if n < 8 or not closes:
        return {}
    last = float(closes[-1])
    st = info.get("struct") or {}
    spike_hi = float(st.get("spike_high") or 0)
    spike_lo = float(st.get("spike_low") or 0)
    shrinking = bool(st.get("shrinking"))
    x_end = float(n - 1 + _FUTURE)
    down_fut = None
    up_fut = None
    down_pts = info.get("down_pts")
    if down_pts:
        (x1, y1, _d1), (x2, y2, _d2) = down_pts
        down_fut = _line_at(x1, y1, x2, y2, x_end)
    up_pts = info.get("up_pts")
    if up_pts and not info.get("up_broken"):
        (x1, y1, _d1), (x2, y2, _d2) = up_pts
        # 過陡的上升連點不拿去演算未來價（會飛出圖外當假支撐）
        if not info.get("up_steep"):
            up_fut = _line_at(x1, y1, x2, y2, x_end)
        else:
            up_fut = None
    elif up_pts:
        up_fut = None
    key = "wait"
    target = last
    label = "量價壓撐不齊，不演算後續。"
    if spike_hi and spike_lo:
        label = (
            f"站上撐但量還沒縮，最可能先整理，不把攻壓 {_px(spike_hi)} 當最可能。不是保證。"
        )
    if info.get("distribution"):
        key = "distribution"
        target = spike_lo if spike_lo else last
        # 有 NEXT 時 attach_next_support 會改寫標籤；這裡先給基線
        label = f"出貨痕跡，演算往撐 {_px(target)}／撐下。不是保證。"
    elif info.get("under_support"):
        key = "abandon"
        target = last
        label = f"收在撐 {_px(spike_lo)} 之下，這次量價先放棄，不把反彈當最可能。不是保證。"
    elif info.get("wash"):
        if shrinking and spike_hi:
            key = "wash"
            target = spike_hi
            label = f"洗盤痕跡且量縮，演算先看壓 {_px(target)}。不是保證。"
        else:
            key = "wait"
            target = last
            press = _px(spike_hi) if spike_hi else "—"
            label = (
                f"洗盤痕跡但量還沒縮，最可能先整理，不把攻壓 {press} 當最可能。不是保證。"
            )
    elif info.get("over_press"):
        down_now = float(info.get("down_now") or 0)
        clearly_over = bool(spike_hi and last > spike_hi * 1.05)
        if down_fut and down_now and last < down_now and clearly_over:
            if float(down_fut) > last * 1.005:
                key = "rail"
                target = float(down_fut)
                label = (
                    f"已明顯過壓，下降連點再 {_FUTURE} 根約 {_px(target)}，要過才像真突破；"
                    "半山腰／長抱另論。不是保證。"
                )
            else:
                key = "rail_cap"
                target = last
                label = (
                    f"已明顯過壓，現價還在下降連點下（現在約 {_px(down_now)}），"
                    f"軌再 {_FUTURE} 根下移到約 {_px(down_fut)}；最可能被軌壓著走，不是保證過軌。"
                    "半山腰／長抱另論。"
                )
        elif spike_hi:
            key = "press_hold"
            target = float(spike_hi)
            label = (
                f"已過壓 {_px(spike_hi)}，演算先把這價當壓轉撐；半山腰／長抱另論。不是保證。"
            )
        else:
            key = "press_hold"
            target = last
            label = "已過壓，半山腰／長抱另論，不畫保證續漲。"
    elif spike_hi and spike_lo and last >= spike_lo:
        if shrinking:
            key = "toward_press"
            target = spike_hi
            label = f"量縮站上撐，演算下一檔量價看壓 {_px(target)}；要價穩量縮才像進。不是保證。"
        else:
            key = "wait"
            target = last
            label = (
                f"站上撐但量還沒縮，最可能先整理，不把攻壓 {_px(spike_hi)} 當最可能。不是保證。"
            )
    path = []
    tgt = float(target)
    for i in range(_FUTURE + 1):
        t = i / float(_FUTURE)
        y = last + (tgt - last) * (1.0 - (1.0 - t) * (1.0 - t))
        path.append((float(n - 1 + i), y))
    forks: List[Dict[str, Any]] = []
    if spike_hi and abs(tgt - spike_hi) / max(abs(last), 1.0) > 0.008:
        forks.append({"name": "過壓", "y": spike_hi})
    if spike_lo and abs(tgt - spike_lo) / max(abs(last), 1.0) > 0.008:
        forks.append({"name": "破撐", "y": spike_lo})
    if down_fut and abs(tgt - float(down_fut)) / max(abs(last), 1.0) > 0.008:
        forks.append({"name": "連點延長", "y": float(down_fut)})
    mark = f"最可能→{_px(tgt)}"
    if key == "rail_cap":
        mark = "最可能＝被軌壓著"
    elif key == "abandon":
        mark = "最可能＝先放棄"
    elif key == "press_hold":
        mark = f"最可能＝壓轉撐 {_px(tgt)}"
    elif key == "distribution":
        mark = f"最可能＝往撐 {_px(tgt)}"
    elif key == "wash":
        mark = f"最可能＝看壓 {_px(tgt)}"
    elif key == "wait":
        mark = "最可能＝先整理"
    elif key == "toward_press":
        mark = f"最可能＝看壓 {_px(tgt)}"
    return {
        "horizon": _FUTURE,
        "key": key,
        "label": label,
        "mark": mark,
        "target": tgt,
        "path": path,
        "down_fut": down_fut,
        "up_fut": up_fut,
        "forks": forks,
        "shrinking": shrinking,
    }


def _price_box(ax, x, y, text, color, *, va="center", ha="left", size=13):
    ax.text(
        x,
        y,
        text,
        color=color,
        fontproperties=_fp(size, "bold"),
        va=va,
        ha=ha,
        zorder=10,
        bbox=dict(boxstyle="round,pad=0.32", facecolor="#ffffff", edgecolor=color, linewidth=1.25, alpha=0.97),
    )


def _circled_letter(ax, x, y, letter, color, *, dx=-1.8, dy=0.0, size=11):
    """線左邊（或指定偏移）寫圈起來的 A／B／C。"""
    ax.text(
        float(x) + float(dx),
        float(y) + float(dy),
        str(letter),
        color=color,
        fontproperties=_fp(size, "bold"),
        ha="center",
        va="center",
        zorder=14,
        bbox=dict(
            boxstyle="circle,pad=0.28",
            facecolor="#ffffff",
            edgecolor=color,
            linewidth=1.45,
            alpha=0.97,
        ),
    )


def _add_ohlc_wicks(
    ax,
    xs: Sequence[float],
    lows: Sequence[float],
    highs: Sequence[float],
    colors: Sequence[str],
    *,
    lw: Any = 0.9,
    z: int = 3,
) -> None:
    """影線一次畫完，不准一根一根 vlines。"""
    segs = [
        ((float(x), float(lo)), (float(x), float(hi)))
        for x, lo, hi in zip(xs, lows, highs)
    ]
    if not segs:
        return
    ax.add_collection(
        LineCollection(
            segs,
            colors=list(colors),
            linewidths=lw,
            capstyle="round",
            zorder=z,
        ),
        autolim=False,
    )


def _add_ohlc_bodies(
    ax,
    xs: Sequence[float],
    opens: Sequence[float],
    closes: Sequence[float],
    colors: Sequence[str],
    *,
    widths: Sequence[float],
    lws: Sequence[float],
    edges: Sequence[str],
    min_h: float,
    z: int = 3,
) -> None:
    """實體一次畫完，不准一根一根 Rectangle。"""
    verts = []
    for x, o, c, w in zip(xs, opens, closes, widths):
        y0 = min(float(o), float(c))
        h = max(abs(float(c) - float(o)), min_h)
        x0 = float(x) - float(w) / 2.0
        x1 = float(x) + float(w) / 2.0
        verts.append([(x0, y0), (x1, y0), (x1, y0 + h), (x0, y0 + h)])
    if not verts:
        return
    ax.add_collection(
        PolyCollection(
            verts,
            facecolors=list(colors),
            edgecolors=list(edges),
            linewidths=list(lws),
            zorder=z,
        ),
        autolim=False,
    )


def _halo_line(ax, xs, ys, color, *, lw=1.4, ls="-", z=6, halo=1.0):
    # 虛線軌：光暈跟同一 dash，不准實線光暈把細虛線洗成實線
    halo_ls = ls if ls not in (None, "-", "solid") else "-"
    if float(halo or 0) > 0:
        ax.plot(
            xs,
            ys,
            color=_HALO,
            linewidth=lw + float(halo),
            linestyle=halo_ls,
            zorder=z,
            solid_capstyle="round",
            solid_joinstyle="round",
            dash_capstyle="butt",
            alpha=0.92,
        )
    ax.plot(
        xs,
        ys,
        color=color,
        linewidth=lw,
        linestyle=ls,
        zorder=z + 1,
        solid_capstyle="round",
        solid_joinstyle="round",
        dash_capstyle="butt",
    )


# 75：最可能引線用短密 dash（點單位）；舊 (7,3) 在演化區看起來像長段實線
_MOST_LIKELY_DASH = (0, (1.35, 1.05))


def _leader_note(
    ax,
    x,
    y,
    text,
    color,
    *,
    tx,
    ty,
    size=11,
    ha="left",
    va="center",
    clip: bool = False,
    shrink_b: float = 4.0,
    ls: Any = "--",
    lw: float = 0.95,
    pad: Optional[float] = None,
) -> None:
    """點釘原位；虛線拉到空白處再寫字，盒子不准蓋 K。

    clip=True：標籤必須落在軸內（演化區右側／最可能），不准跳出底圖。
    ls：引線線型；最可能用短 dash，其餘預設 --。
    pad：盒內邊距；結構圖右溝統一用 _STRUCTURE_TAG_PAD。
    """
    box_pad = float(_STRUCTURE_TAG_PAD if pad is None else pad)
    ax.annotate(
        str(text),
        xy=(float(x), float(y)),
        xytext=(float(tx), float(ty)),
        color=color,
        fontproperties=_fp(size, "bold"),
        ha=ha,
        va=va,
        zorder=12,
        annotation_clip=bool(clip),
        clip_on=bool(clip),
        bbox=dict(
            boxstyle=f"round,pad={box_pad:.2f}",
            facecolor="#ffffff",
            edgecolor=color,
            linewidth=1.05,
            alpha=0.97,
        ),
        arrowprops=dict(
            arrowstyle="-",
            color=color,
            lw=float(lw),
            linestyle=ls,
            shrinkA=0,
            shrinkB=float(shrink_b),
        ),
    )


def _callout(ax, x, y, text, color, *, dx=1.55, dy=0.0, size=11, ha="left", tx=None, ty=None):
    _leader_note(
        ax,
        x,
        y,
        text,
        color,
        tx=x + dx if tx is None else tx,
        ty=y + dy if ty is None else ty,
        size=size,
        ha=ha,
    )


def _place_band_notes(
    ax,
    notes: Sequence[Dict[str, Any]],
    *,
    ty: float,
    x_lo: float,
    x_hi: float,
    min_dx: float,
) -> None:
    """標籤排在圖上／圖下空白帶，虛線只沿自己那一根上去，不橫掃別根 K。"""
    if not notes:
        return
    ordered = sorted(notes, key=lambda n: float(n.get("x") or 0))
    txs: List[float] = []
    for note in ordered:
        tx = float(note.get("x") or 0)
        if txs and tx < txs[-1] + min_dx:
            tx = txs[-1] + min_dx
        txs.append(tx)
    if txs and txs[-1] > x_hi:
        shift = txs[-1] - x_hi
        txs = [max(x_lo, t - shift) for t in txs]
    txs = [min(max(t, x_lo), x_hi) for t in txs]
    kept: List[Tuple[Dict[str, Any], float]] = []
    for note, tx in zip(ordered, txs):
        if kept and tx - kept[-1][1] < min_dx * 0.72:
            continue
        kept.append((note, tx))
    for note, tx in kept:
        _leader_note(
            ax,
            float(note.get("x") or 0),
            float(note.get("y") or 0),
            str(note.get("text") or ""),
            str(note.get("color") or _TEXT),
            tx=tx,
            ty=ty,
            size=int(note.get("size") or 10),
            ha="center",
            va="center",
        )


def _approx_note_width(text: str, size: float = 12) -> float:
    """結構圖右溝標籤約略資料座標寬（含 bbox pad＋邊框）。

    78：略收估寬，讓昨收｜今收並排不再把 xlim 右白撐爆（主圖 K 變瘦）。
    仍偏寬於真盒，整盒必須在畫布內、不准互壓。
    """
    s = str(text or "")
    units = 0.0
    for ch in s:
        units += 1.0 if ord(ch) > 0x2E80 else 0.72
    # 舊 2.35+6.8 並排時 xlim≈235／182 根 → K 過瘦；收回今收空檔
    return units * (float(size) / 12.0) * 2.05 + 5.2


def _is_today_close_note(text: str) -> bool:
    """當日收／現價標籤（今收／現價／舊「收」）；不含昨收。"""
    t = str(text or "")
    if t.startswith("昨收"):
        return False
    return (
        t.startswith("今收 ")
        or t.startswith("今收\u3000")
        or t.startswith("現價 ")
        or t.startswith("現價\u3000")
        or t.startswith("收 ")
        or t.startswith("收\u3000")
    )


def _is_prev_close_note(text: str) -> bool:
    return str(text or "").startswith("昨收")


def _note_true_price(note: Dict[str, Any]) -> float:
    """標籤比對用真價：昨收文案數字（顯示 Y 可能錨在今收）；其餘用 note['y']。"""
    text = str(note.get("text") or "")
    if _is_prev_close_note(text):
        # 「昨收 3140」／「昨收　3140」→ 3140；解析失敗才退回 y
        tail = text.replace("昨收", "", 1).strip().replace(",", "")
        try:
            return float(tail.split()[0])
        except (TypeError, ValueError, IndexError):
            pass
    try:
        return float(note.get("y") or 0)
    except (TypeError, ValueError):
        return 0.0


def _note_priority(text: str) -> int:
    t = str(text or "")
    if "最可能" in t:
        return 0
    if t.startswith("壓") or t.startswith("撐"):
        return 1
    # 71／75：當日收優先於昨收；紅框空位要留今收
    if _is_today_close_note(t):
        return 2
    if _is_prev_close_note(t):
        return 3
    if any(k in t for k in ("下降壓", "上升軌", "平行壓", "平行撐")):
        return 4
    return 5


def _is_rail_note(text: str) -> bool:
    t = str(text or "")
    return any(k in t for k in ("平行壓", "上升軌", "下降壓", "平行撐"))


def _is_level_note(text: str) -> bool:
    """爆大量壓／撐水平線標籤——必須貼線，高價在上。"""
    t = str(text or "")
    return t.startswith("壓") or t.startswith("撐")


def _is_close_note(text: str) -> bool:
    return _is_today_close_note(text) or _is_prev_close_note(text)


def _approx_note_pack_width(text: str, size: float = 12) -> float:
    """並排標籤的前進寬（含 bbox pad＋邊框；須 ≥ 實測盒寬，不准今收蓋昨收）。"""
    # 77：舊係數 1.92+3.6 估太窄（昨收3140 實測≈16.2、估≈13.5）→ 兩盒互壓。
    # 對齊偏寬估再加 8%：話筒縮圖後仍要看得出小縫。
    return _approx_note_width(text, size) * 1.08


# 昨收｜今收並排：相對 184222 再砍一半（SIDE_GAP＋ADVANCE；仍不准互壓）
_CLOSE_PAIR_SIDE_GAP = 0.35
# 主圖 xlim 右白／標籤欄：再收右溝，K 柱加寬（不准改 OHLC／量；v78）
_STRUCTURE_X_RIGHT_PAD = 8.0
_STRUCTURE_LABEL_COL_EXTRA = 0.70
_STRUCTURE_LABEL_FRAC = 0.068
# xlim 硬頂：須容納右軸並排昨收｜今收整盒；不夠時准加寬，不准左移蓋 K
_STRUCTURE_X_RIGHT_CAP_EXTRA = 34.0
# 昨收→今收前進寬係數（≈1＝用足昨收盒寬，中間再加 SIDE_GAP）
_STRUCTURE_CLOSE_PAIR_ADVANCE = 0.92
# 今收盒右緣距軸右界的像素。縮圖後四字＋數字仍要整段落在圖內。
_TODAY_CLOSE_RIGHT_INSET_PX = 18
# 昨收／今收左緣距末日 K（seam）最小資料座標空隙；短影線半寬≈0.45
# 2026-10-28：再加寬，昨收標必須離開末日豎線／尾 K，不准看成當日價
# 2026-10-30：再加寬；3363 盤中昨收仍貼末日 K／觀察◆ → 縮圖被蓋
# 2026-11-06：長陰末日（3595）再加寬，並排昨收｜今收不准貼縮圖 K
_CLOSE_TAG_CANDLE_CLEAR = 18.0


def _dedupe_right_notes(
    notes: Sequence[Dict[str, Any]],
    *,
    span: float,
    near_frac: float = 0.028,
) -> List[Dict[str, Any]]:
    """價位太近只留優先標籤，避免壓／軌／最可能互蓋。

    「今收」紅框必留；昨收 REQUIRED 不准因貼近壓／撐／軌被刪（顯示 Y 再錯開）。
    通道軌標（平行壓／上升軌…）不准被爆大量壓／撐刪掉——改垂直錯開（61 範本）。
    """
    if not notes:
        return []
    ordered = sorted(
        notes,
        key=lambda n: (_note_priority(str(n.get("text") or "")), -float(n.get("y") or 0)),
    )
    kept: List[Dict[str, Any]] = []
    thr = max(float(span) * float(near_frac), 1.0)
    # 收／昨收只跟壓／撐比窄門檻；不准跟「最可能」同價附近被誤刪
    prev_thr = max(float(span) * 0.012, 0.8)
    for note in ordered:
        y = float(note.get("y") or 0)
        text = str(note.get("text") or "")
        is_close = _is_close_note(text)
        is_rail = _is_rail_note(text)
        # 75：昨收顯示 Y 錨今收；跟壓／撐／軌比距離要用文案真價（3081：錨2960近撐2940，真價3140）
        cmp_y = _note_true_price(note) if _is_prev_close_note(text) else y
        hit = False
        for k in kept:
            ky = float(k.get("y") or 0)
            kt = str(k.get("text") or "")
            cmp_ky = _note_true_price(k) if _is_prev_close_note(kt) else ky
            # 最可能釘在現價附近，不准吃掉壓／撐／收（例：撐423 vs 收416）
            if is_close and "最可能" in kt:
                continue
            if (not is_close) and "最可能" in text and _is_close_note(kt):
                continue
            if ("最可能" in kt) and _is_level_note(text):
                continue
            if ("最可能" in text) and _is_level_note(kt):
                continue
            # 壓／撐彼此／vs 軌：保留，後面貼線排
            if _is_level_note(text) and (_is_level_note(kt) or _is_rail_note(kt)):
                continue
            if _is_level_note(kt) and (_is_level_note(text) or is_rail):
                continue
            # 軌標 vs 壓／撐：保留兩者，後面再 nudge
            if is_rail and (_is_level_note(kt) or _is_rail_note(kt)):
                continue
            if _is_rail_note(kt) and _is_level_note(text):
                continue
            # 71／75：當日收不准被壓／撐／昨收刪掉（紅框必留；顯示 Y 再錯開）
            if _is_today_close_note(text):
                if _is_level_note(kt) or _is_close_note(kt) or _is_rail_note(kt):
                    continue
            if _is_today_close_note(kt):
                if _is_level_note(text) or is_close or is_rail:
                    continue
            # REQUIRED：昨收不准因貼近壓／撐／軌被刪（6213 昨收823≈壓818；3033 昨收≈撐）
            if _is_prev_close_note(text) and (
                _is_level_note(kt) or _is_rail_note(kt)
            ):
                continue
            if _is_prev_close_note(kt) and (
                _is_level_note(text) or is_rail
            ):
                continue
            # 75：昨收＋今收同列並排，同價 Y 必須兩標都留
            if _is_prev_close_note(text) and _is_today_close_note(kt):
                continue
            if _is_today_close_note(text) and _is_prev_close_note(kt):
                continue
            if is_close or _is_close_note(kt):
                use_thr = (
                    prev_thr
                    if (
                        _is_level_note(kt)
                        or _is_close_note(kt)
                        or _is_level_note(text)
                        or is_close
                    )
                    else thr
                )
            else:
                use_thr = thr
            if abs(cmp_y - cmp_ky) < use_thr:
                hit = True
                break
        if hit:
            continue
        kept.append(dict(note))
    # 軌標若與「其他軌」太近：只挪顯示 Y，不准刪。
    # v7：不准因靠近壓／撐／收而把下降壓／平行撐擠離紫虛線（分欄繪製）。
    for note in kept:
        if not _is_rail_note(str(note.get("text") or "")):
            continue
        y = float(note.get("y") or 0)
        for other in kept:
            if other is note:
                continue
            ot = str(other.get("text") or "")
            if not _is_rail_note(ot):
                continue
            oy = float(other.get("y") or 0)
            if abs(y - oy) < thr:
                y = oy + thr * 1.15 if y >= oy else oy - thr * 1.15
                note["y"] = y
    kept.sort(key=lambda n: -float(n.get("y") or 0))
    return kept


def _inset_today_close_inside(
    ax, prev_art, today_art, *, min_data_x: Optional[float] = None
) -> None:
    """今收整盒收進軸右緣內。左移不得越過末日 K 空隙；不夠就加寬 xlim，不准蓋 K。"""
    if today_art is None or ax is None:
        return
    try:
        fig = ax.figure
        # clip_on 時 tightbbox 會被軸裁成貼齊右緣，量不到溢出
        saved_clip = []
        for art in (today_art, prev_art):
            if art is None:
                continue
            saved_clip.append((art, bool(art.get_clip_on())))
            art.set_clip_on(False)
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        axbb = ax.get_window_extent(renderer=renderer)
        tb = today_art.get_tightbbox(renderer)
        for art, flag in saved_clip:
            art.set_clip_on(flag)
        if tb is None:
            return
        limit = float(axbb.x1) - float(_TODAY_CLOSE_RIGHT_INSET_PX)
        overflow = float(tb.x1) - limit
        if overflow <= 0.4:
            return
        x0, _y0 = ax.transData.inverted().transform((0.0, 0.0))
        x1, _y1 = ax.transData.inverted().transform((overflow + 1.0, 0.0))
        dx = float(x1 - x0)
        if dx <= 0:
            return
        # 最多左移到 min_data_x；剩餘改加寬右緣（不准昨收／今收蓋最後一根 K）
        leftmost = prev_art if prev_art is not None else today_art
        lx, _ly = leftmost.get_position()
        if min_data_x is not None:
            max_shift = max(0.0, float(lx) - float(min_data_x))
            shift = min(float(dx), max_shift)
        else:
            shift = float(dx)
        if shift > 1e-6:
            tx, ty = today_art.get_position()
            today_art.set_position((float(tx) - shift, float(ty)))
            if prev_art is not None:
                px, py = prev_art.get_position()
                prev_art.set_position((float(px) - shift, float(py)))
        remain = float(dx) - float(shift)
        if remain > 0.05:
            x_lo, x_hi = ax.get_xlim()
            ax.set_xlim(float(x_lo), float(x_hi) + remain)
    except Exception:
        return


def _close_tags_lower_right_y(
    ymin: float,
    ymax: float,
    *,
    avoid_price: float = 0.0,
    tip_high: float = 0.0,
    tip_low: float = 0.0,
) -> float:
    """昨收／今收錨點 Y。

    2026-10-28：相對價窗右下空白（約 12～20% 軸高），不准寫死 550～950
    （中價股如 6213 會落在現價帶，昨收標＋seam 虛線易被看成「最近一天價錢」）。
    必與現價／avoid_price 拉開；軸內無空窗才貼下緣。
    2026-11-06：末日長陰（3595）錨點若落在 tip K 高低內 → 壓到 tip 低下方空帶，
    不准昨收｜今收跟縮圖 K 卡成一團。
    """
    y0 = float(ymin)
    y1 = float(ymax)
    span = max(y1 - y0, 1.0)
    pad = span * 0.035
    # 相對右下：約 14% 軸高（縮圖仍讀得到，又離現價／尾 K 遠）
    ay = float(y0 + span * 0.14)
    ap = float(avoid_price or 0.0)
    # 跟現價拉開至少約 28% 軸高；不夠就再往下沉
    if ap > 0 and abs(ay - ap) < span * 0.28:
        ay = float(min(ay, ap - span * 0.30))
    ay = float(max(ay, y0 + pad))
    ay = float(min(ay, y1 - pad))
    # 高價股舊絕對空窗（550～950）若仍遠低於現價，可再往該帶靠（更空）
    if ap >= 1800.0:
        band_lo, band_hi = 550.0, 950.0
        mid = 750.0
        if (y0 + pad) <= mid <= (y1 - pad) and abs(mid - ap) >= span * 0.28:
            ay = float(mid)
        elif y0 < band_hi and y1 > band_lo:
            a = max(y0 + pad, band_lo)
            b = min(y1 - pad, band_hi)
            if b > a and abs(0.5 * (a + b) - ap) >= span * 0.22:
                ay = float(0.5 * (a + b))
    # 最終再確認離現價
    if ap > 0 and abs(ay - ap) < span * 0.22:
        ay = float(max(y0 + pad, min(ay, ap - span * 0.25)))
    # 末日 K 高低帶：錨點不准落在 tip 影線／實體垂直範圍內（長陰尤甚）
    th = float(tip_high or 0.0)
    tl = float(tip_low or 0.0)
    if th > 0 and tl > 0 and th >= tl:
        tip_pad = max(span * 0.04, abs(th - tl) * 0.10, abs(ap) * 0.012 if ap else 0.0)
        tip_lo_b = float(tl) - tip_pad
        tip_hi_b = float(th) + tip_pad
        below = float(tl) - max(span * 0.07, tip_pad * 1.5)
        above = float(th) + max(span * 0.07, tip_pad * 1.5)
        below_ok = below >= y0 + pad
        above_ok = above <= y1 - pad
        tip_mid = 0.5 * (float(tl) + float(th))
        # tip 在下半（急殺長陰常見）→ 優先尖上大片空白；上半才壓低
        prefer_above = tip_mid <= (y0 + span * 0.55)

        def _pick_away() -> float:
            if prefer_above and above_ok:
                return float(above)
            if (not prefer_above) and below_ok:
                return float(below)
            if above_ok and below_ok:
                # 兩邊都有空：挑離 tip 中點較遠、且離現價夠遠的
                cand = [above, below]
                cand.sort(
                    key=lambda y: (
                        abs(float(y) - tip_mid),
                        abs(float(y) - ap) if ap > 0 else 0.0,
                    ),
                    reverse=True,
                )
                return float(cand[0])
            if above_ok:
                return float(above)
            if below_ok:
                return float(below)
            return float(max(y0 + pad, min(ay, y1 - pad)))

        if tip_lo_b <= ay <= tip_hi_b or (
            ap > 0 and tip_lo_b <= ap <= tip_hi_b and abs(ay - ap) < span * 0.30
        ):
            ay = _pick_away()
        # 再確認離 tip 帶
        if tip_lo_b <= ay <= tip_hi_b:
            ay = _pick_away()
        if ap > 0 and abs(ay - ap) < span * 0.18:
            # 仍貼現價：往尖上空白再推（急殺時現價在 tip 內）
            if above_ok and (prefer_above or not below_ok):
                ay = float(max(above, ap + span * 0.22))
            elif below_ok:
                ay = float(min(below, ap - span * 0.22))
    ay = float(max(y0 + pad, min(ay, y1 - pad)))
    # 最終仍在 tip 帶內＝軸太窄，硬釘尖上緣外（裁不到就貼上緣內邊）
    if th > 0 and tl > 0 and th >= tl:
        tip_pad = max(span * 0.04, abs(th - tl) * 0.10)
        if (float(tl) - tip_pad) <= ay <= (float(th) + tip_pad):
            ay = float(min(y1 - pad, float(th) + tip_pad * 1.6))
    return float(ay)


def _place_right_notes(
    ax,
    notes: Sequence[Dict[str, Any]],
    *,
    x_text: float,
    ymin: float,
    ymax: float,
    min_gap: float,
    span: float = 0.0,
    seam: Optional[float] = None,
    avoid_ys: Sequence[float] = (),
    x_max: Optional[float] = None,
    bottom_pad: float = 0.0,
    close_anchor_y: Optional[float] = None,
) -> None:
    """右溝標籤欄：去重＋垂直錯開；字落在軌線末端右側，不准壓軌／壓 K。

    71／72：壓／撐貼對應水平線（高價在上）；當日收必留；鄰近標籤留縫；
    不准從末日 K 斜拉長虛線。x_text 在演化帶右側；x_max 保「最可能」入軸。
    75：昨收＋今收同列並排（先昨收、右今收）。
    close_anchor_y：有值＝昨收／今收整組釘該價（v11＝右下空白約 1000～1500，離現價）。
    v7：壓／撐貼桃色帶最右（不壓軸刻度）；下降壓／平行撐釘紫虛線旁且不跟收標搶右緣；
    長標整段入軸不准切斷。
    """
    cleaned = _dedupe_right_notes(notes, span=span or min_gap * 8.0)
    if not cleaned:
        return
    # 盒高約 span*0.04；gap 太大會全擠到上下緣互壓
    gap = max(float(min_gap), (ymax - ymin) * 0.045)
    gap = min(gap, (ymax - ymin) * 0.09)
    # 同欄壓／撐實際白底盒高 ≈ span*0.038～0.05；價近時必須 ≥ 整盒高才不互壓
    level_box_h = max(float(gap), (float(ymax) - float(ymin)) * 0.042)
    level_min_sep = max(float(gap) * 0.85, float(level_box_h) * 1.08)
    lo = ymin + max(float(bottom_pad), gap * 1.1)
    hi = ymax - gap * 0.9
    pin_x = float(seam) if seam is not None else None
    tx = float(x_text)
    most = [n for n in cleaned if "最可能" in str(n.get("text") or "")]
    levels = [n for n in cleaned if _is_level_note(str(n.get("text") or ""))]
    rails = [
        n
        for n in cleaned
        if _is_rail_note(str(n.get("text") or ""))
        and not _is_level_note(str(n.get("text") or ""))
        and "最可能" not in str(n.get("text") or "")
    ]
    closes = [
        n
        for n in cleaned
        if _is_close_note(str(n.get("text") or ""))
        and "最可能" not in str(n.get("text") or "")
    ]
    prev_close_notes = [n for n in closes if _is_prev_close_note(str(n.get("text") or ""))]
    today_close_notes = [n for n in closes if _is_today_close_note(str(n.get("text") or ""))]
    # 75：兩標同列——垂直只佔一格；有 close_anchor_y 則釘右下，否則錨今收價
    close_pair = bool(prev_close_notes and today_close_notes)
    if close_anchor_y is not None and closes:
        ay = float(close_anchor_y)
        for n in closes:
            n["y"] = ay
        closes_for_slot = list(today_close_notes) if close_pair else list(closes)
    elif close_pair:
        today_y = float(today_close_notes[0].get("y") or 0)
        for pn in prev_close_notes:
            pn["y"] = today_y
        closes_for_slot = list(today_close_notes)
    else:
        closes_for_slot = list(closes)
    others = [
        n
        for n in cleaned
        if "最可能" not in str(n.get("text") or "")
        and not _is_level_note(str(n.get("text") or ""))
        and not _is_rail_note(str(n.get("text") or ""))
        and not _is_close_note(str(n.get("text") or ""))
    ]
    if x_max is not None:
        singles = [
            _approx_note_width(str(n.get("text") or ""), float(n.get("size") or 12))
            for n in cleaned
            if not (close_pair and _is_close_note(str(n.get("text") or "")))
        ]
        if close_pair:
            # 並排兩盒：前進寬用收緊係數，fit 與繪製同一套，整列必須進軸
            pw = _approx_note_pack_width(
                str(prev_close_notes[0].get("text") or ""),
                float(prev_close_notes[0].get("size") or 11),
            )
            tw = _approx_note_pack_width(
                str(today_close_notes[0].get("text") or ""),
                float(today_close_notes[0].get("size") or 11),
            )
            singles.append(
                pw * float(_STRUCTURE_CLOSE_PAIR_ADVANCE)
                + float(_CLOSE_PAIR_SIDE_GAP)
                + tw
            )
        need = max(singles, default=16.0)
        # 右緣內邊距：整盒含邊框必須落在軸內，不准貼齊／裁掉右邊框
        fit_tx = float(x_max) - need - 4.8
        if pin_x is not None:
            # 左緣離末日 K 仍留縫；不够右溝時優先保左空隙，不准蓋最後幾根
            floor_tx = float(pin_x) + float(_CLOSE_TAG_CANDLE_CLEAR)
            # 若右溝不夠，優先保左空隙（呼叫端應把 x_right 加夠）
            tx = max(floor_tx, min(tx, max(fit_tx, floor_tx)))
        else:
            tx = min(tx, fit_tx)
    # 上緣留給「最可能」；壓／撐／平行撐釘價貼線；其餘錯開
    reserve = gap * 1.35
    hi_others = hi - reserve
    taken: List[float] = []
    placed: List[Tuple[Dict[str, Any], float]] = []
    if most:
        my = hi - gap * 0.2
        placed.append((most[0], my))
        taken.append(my)
    # v7：壓／撐與軌分欄——各自釘價；軌（下降壓／平行撐）必須貼紫虛線，不准被壓撐擠離線
    hard_notes = list(levels) + list(rails)
    level_tys: List[float] = []
    for note in sorted(levels, key=lambda n: -float(n.get("y") or 0)):
        ny = float(note.get("y") or 0)
        ty = min(max(ny, lo), hi_others)
        for prev_ty in level_tys:
            if abs(ty - prev_ty) < float(level_min_sep):
                # 高價壓在上、低價撐往下讓；整盒分離
                if ny >= float(prev_ty):
                    ty = max(prev_ty + float(level_min_sep), ty)
                else:
                    ty = min(prev_ty - float(level_min_sep), ty)
        ty = min(max(ty, lo), hi_others)
        level_tys.append(ty)
        placed.append((note, ty))
        taken.append(ty)
    rail_tys: List[float] = []
    for note in sorted(rails, key=lambda n: -float(n.get("y") or 0)):
        ny = float(note.get("y") or 0)
        # 嚴格貼軌價；同軌互撞才微挪
        ty = min(max(ny, lo), hi_others)
        for prev_ty in rail_tys:
            if abs(ty - prev_ty) < gap * 0.45:
                ty = min(prev_ty - gap * 0.45, ty)
        ty = min(max(ty, lo), hi_others)
        rail_tys.append(ty)
        placed.append((note, ty))
        taken.append(ty)
    # v7：昨收／今收硬釘右下空白錨點，不准進 soft、不准跟軌／現價搶位
    # 2026-11-22：錨點亦須避開壓／撐真價（今收≈撐時框貼框，例 2454）
    if close_anchor_y is not None and closes_for_slot:
        ay = float(close_anchor_y)
        for r in list(rails) + list(levels):
            ry = float(r.get("y") or 0)
            if abs(ay - ry) < gap * 1.35:
                ay = min(ay, ry - gap * 1.45)
        # 仍貼壓／撐 → 再往下沉一格
        for r in levels:
            ry = float(r.get("y") or 0)
            if abs(ay - ry) < gap * 1.1:
                ay = float(lo + gap * 0.35)
                break
        ty = min(max(ay, lo), hi_others)
        for note in closes_for_slot:
            note["y"] = float(ty)
            placed.append((note, float(ty)))
            taken.append(float(ty))
        soft = list(others)
    else:
        soft = others + closes_for_slot
    # avoid 不含壓／撐／軌／錨定收本身；軟標（原文目標）再避開
    avoid_soft = [
        float(y)
        for y in avoid_ys
        if y is not None
        and all(abs(float(y) - float(n.get("y") or 0)) > gap * 0.2 for n in hard_notes)
    ]
    soft_ys = _spread_ys_around(
        [float(n.get("y") or 0) for n in soft],
        taken + avoid_soft,
        gap,
        lo=lo,
        hi=hi_others,
    )
    for note, ty in zip(soft, soft_ys):
        placed.append((note, ty))
        taken.append(ty)
    # 軟標籤由上往下再錯開；壓／撐／軌／最可能／右下昨收今收已定位的不准被這步拖離線
    pinned_ids = {
        id(n)
        for n, _ in placed
        if "最可能" in str(n.get("text") or "")
        or _is_level_note(str(n.get("text") or ""))
        or _is_rail_note(str(n.get("text") or ""))
        or (close_anchor_y is not None and _is_close_note(str(n.get("text") or "")))
    }
    def _pin_family(n: Dict[str, Any]) -> str:
        t = str(n.get("text") or "")
        if _is_level_note(t):
            return "level"
        if _is_rail_note(t):
            return "rail"
        if _is_close_note(t):
            return "close"
        if "最可能" in t:
            return "most"
        return "soft"

    placed.sort(key=lambda p: -float(p[1]))
    enforced: List[Tuple[Dict[str, Any], float]] = []
    for note, ty in placed:
        text = str(note.get("text") or "")
        hard = id(note) in pinned_ids
        fam = _pin_family(note)
        if not hard:
            for prev_note, ty2 in enforced:
                if abs(ty - ty2) < gap:
                    ty = ty2 - gap
            ty = min(max(ty, lo), hi)
        else:
            # 硬釘：只跟「同欄家族」保縫（壓撐／軌／收分欄），軌不准被壓撐擠離紫虛線
            ny = float(note.get("y") or 0)
            fam_sep = float(level_min_sep) if fam == "level" else float(gap) * 0.5
            for prev_note, ty2 in enforced:
                if id(prev_note) not in pinned_ids:
                    continue
                if _pin_family(prev_note) != fam:
                    continue
                if abs(ty - ty2) < fam_sep:
                    if ny >= float(prev_note.get("y") or 0):
                        ty = max(ty2 + fam_sep, ty)
                    else:
                        ty = min(ty2 - fam_sep, ty)
            # 軌／壓撐／收：顯示 Y 鎖回釘點（同欄微挪後仍貼線）
            if fam in ("rail", "level", "close") and abs(ty - ny) < gap * 0.35:
                ty = float(ny)
            ty = min(max(ty, lo), hi)
        enforced.append((note, ty))
    placed = enforced
    # 73／v4：軟標鄰縫；硬釘（壓／撐／軌／右下收）不准被這步拖離對應價
    neighbor = max(gap * 1.55, (ymax - ymin) * 0.062)
    placed.sort(key=lambda p: -float(p[1]))
    spaced: List[Tuple[Dict[str, Any], float]] = []
    for note, ty in placed:
        if id(note) in pinned_ids:
            spaced.append((note, float(ty)))
            continue
        if spaced:
            # 只跟已放軟標比縫；硬釘當固定避讓
            for prev_note, prev_ty in spaced:
                if id(prev_note) in pinned_ids:
                    if abs(ty - prev_ty) < neighbor * 0.85:
                        ty = prev_ty - neighbor if ty <= prev_ty else prev_ty + neighbor
                elif prev_ty - ty < neighbor and prev_ty >= ty:
                    ty = prev_ty - neighbor
        ty = min(max(ty, lo), hi)
        spaced.append((note, ty))
    spaced.sort(key=lambda p: float(p[1]))  # low → high
    fixed_up: List[Tuple[Dict[str, Any], float]] = []
    for note, ty in spaced:
        if id(note) in pinned_ids:
            fixed_up.append((note, float(ty)))
            continue
        if fixed_up:
            for prev_note, prev_ty in fixed_up:
                if id(prev_note) in pinned_ids:
                    if abs(ty - prev_ty) < neighbor * 0.85:
                        ty = prev_ty + neighbor if ty >= prev_ty else prev_ty - neighbor
                elif ty - prev_ty < neighbor and ty >= prev_ty:
                    ty = prev_ty + neighbor
        ty = min(max(ty, lo), hi)
        fixed_up.append((note, ty))
    placed = sorted(fixed_up, key=lambda p: -float(p[1]))
    # v7：壓／撐貼桃色帶最右；下降壓／平行撐釘紫虛線旁（略左於壓撐、不跟收標搶右緣）；
    # 昨收／今收走右下空白（close_anchor_y≈1000～1500）；原文長標完整入軸。
    col_tx = float(tx)
    _AXIS_TICK_CLEAR = 12.0
    level_tx = float(col_tx)
    rail_tx = float(col_tx)
    soft_tx = float(col_tx)
    if x_max is not None:
        level_ws = [
            _approx_note_width(str(n.get("text") or ""), float(n.get("size") or 12))
            for n in levels
        ]
        rail_ws = [
            _approx_note_width(str(n.get("text") or ""), float(n.get("size") or 12))
            for n in rails
        ]
        soft_ws = [
            _approx_note_width(str(n.get("text") or ""), float(n.get("size") or 12))
            for n in others
        ]
        level_w = max(level_ws, default=14.0)
        rail_w = max(rail_ws, default=16.0)
        soft_w = max(soft_ws, default=28.0) * 1.52
        floor_axis = (
            float(pin_x) + float(_CLOSE_TAG_CANDLE_CLEAR) + 0.8
            if pin_x is not None
            else float(col_tx)
        )
        soft_floor = (
            float(pin_x) + 1.6 if pin_x is not None else float(floor_axis)
        )
        # 原文長標：先留足寬，必要時加寬 xlim
        soft_fit = float(x_max) - float(soft_w) - float(_AXIS_TICK_CLEAR)
        soft_tx = max(float(soft_floor), min(float(soft_fit), float(col_tx) - 4.0))
        need_right = float(soft_tx) + float(soft_w) + float(_AXIS_TICK_CLEAR)
        if need_right > float(x_max) + 1e-6:
            x_lo, _ = ax.get_xlim()
            ax.set_xlim(float(x_lo), float(need_right))
            x_max = float(need_right)
        # 壓／撐：桃色帶最右顯示區內側，與軸刻度留縫
        level_tx = float(x_max) - float(level_w) - float(_AXIS_TICK_CLEAR)
        level_tx = max(floor_axis, float(level_tx))
        # 下降壓／平行撐：貼紫虛線旁——在壓撐左側一欄，Y 已釘軌價
        rail_tx = min(float(col_tx) + 2.0, float(level_tx) - max(6.5, float(rail_w) * 0.28))
        rail_tx = max(floor_axis, float(rail_tx))
        soft_tx = min(float(soft_tx), float(rail_tx) - 4.0)
        soft_tx = max(float(soft_floor), float(soft_tx))
        need_right = float(soft_tx) + float(soft_w) + float(_AXIS_TICK_CLEAR)
        if need_right > float(x_max) + 1e-6:
            x_lo, _ = ax.get_xlim()
            ax.set_xlim(float(x_lo), float(need_right))
            x_max = float(need_right)
            level_tx = float(x_max) - float(level_w) - float(_AXIS_TICK_CLEAR)
            level_tx = max(floor_axis, float(level_tx))
            rail_tx = min(float(col_tx) + 2.0, float(level_tx) - max(6.5, float(rail_w) * 0.28))
            rail_tx = max(floor_axis, float(rail_tx))
    stub_x = float(level_tx) - 1.35
    rail_stub_x = float(rail_tx) - 1.35
    soft_stub_x = float(soft_tx) - 1.35
    pair_prev = prev_close_notes[0] if close_pair else None
    pair_today = today_close_notes[0] if close_pair else None
    pair_side_gap = float(_CLOSE_PAIR_SIDE_GAP)
    close_prev_art = None
    close_today_art = None

    def _paint_close_text_only(
        note: Dict[str, Any],
        show_ty: float,
        text_x: float,
        *,
        pad: float = _STRUCTURE_TAG_PAD,
        z: int = 12,
    ) -> None:
        text = str(note.get("text") or "")
        color = str(note.get("color") or _TEXT)
        size = int(note.get("size") or _STRUCTURE_TAG_SIZE)
        return ax.text(
            float(text_x),
            show_ty,
            text,
            color=color,
            fontproperties=_fp(size, "bold"),
            ha="left",
            va="center",
            zorder=int(z),
            clip_on=False,
            bbox=dict(
                boxstyle=f"round,pad={float(pad):.2f}",
                facecolor="#ffffff",
                edgecolor=color,
                linewidth=1.05,
                alpha=0.97,
            ),
        )

    def _paint_one_note(
        note: Dict[str, Any],
        show_ty: float,
        text_x: float,
        *,
        stub: bool,
        note_stub_x: Optional[float] = None,
    ) -> None:
        ny = float(note.get("y") or 0)
        text = str(note.get("text") or "")
        color = str(note.get("color") or _TEXT)
        size = int(note.get("size") or _STRUCTURE_TAG_SIZE)
        use_stub_x = float(note_stub_x) if note_stub_x is not None else float(stub_x)
        # 75：最可能＝短 dash 直連末日 K → 標籤；不准末端空曠橘點、不准長段假虛線。
        # annotate 的 arrowprops 常吃掉自訂 dash → 改 ax.plot 短虛線＋text 盒。
        if "最可能" in text:
            fx = note.get("from_x")
            fy = note.get("from_y")
            if fx is None:
                fx = float(pin_x) if pin_x is not None else use_stub_x
            if fy is None:
                fy = ny
            fx = float(fx)
            fy = float(fy)
            tx = float(text_x)
            # 線停在標籤盒左側一點，不准穿盒、不准再往右畫點
            t_end = 0.90
            x2 = fx + (tx - fx) * t_end
            y2 = fy + (show_ty - fy) * t_end
            ax.plot(
                [fx, x2],
                [fy, y2],
                color=color,
                linewidth=1.25,
                linestyle=_MOST_LIKELY_DASH,
                solid_capstyle="butt",
                dash_capstyle="butt",
                marker=None,
                zorder=11,
                clip_on=False,
            )
            ax.text(
                tx,
                show_ty,
                text,
                color=color,
                fontproperties=_fp(size, "bold"),
                ha="left",
                va="center",
                zorder=12,
                clip_on=False,
                bbox=dict(
                    boxstyle=f"round,pad={float(_STRUCTURE_TAG_PAD):.2f}",
                    facecolor="#ffffff",
                    edgecolor=color,
                    linewidth=1.05,
                    alpha=0.97,
                ),
            )
            return
        note_pad = note.get("pad")
        _leader_note(
            ax,
            use_stub_x,
            show_ty,
            text,
            color,
            tx=float(text_x),
            ty=show_ty,
            size=size,
            ha="left",
            va="center",
            clip=False,
            shrink_b=1.5,
            pad=float(note_pad) if note_pad is not None else _STRUCTURE_TAG_PAD,
        )
        if not stub:
            return
        # 壓／撐／軌：釘點仍在水平線／軌價；收／其他釘在顯示列（短 stub，無長虛線）
        pin_y = (
            float(ny)
            if (_is_level_note(text) or _is_rail_note(text))
            else float(show_ty)
        )
        ax.plot(
            [use_stub_x],
            [pin_y],
            marker="o",
            markersize=4.0,
            color=color,
            markeredgecolor="white",
            markeredgewidth=0.55,
            zorder=13,
            linestyle="None",
            clip_on=True,
        )
        # 僅壓／撐／軌在貼線微偏時畫短垂直點線；收／其餘不准畫
        if (
            (_is_level_note(text) or _is_rail_note(text))
            and abs(show_ty - ny) > neighbor * 0.12
        ):
            ax.plot(
                [use_stub_x, use_stub_x],
                [ny, show_ty],
                color=color,
                linewidth=0.85,
                linestyle=":",
                zorder=11,
                alpha=0.78,
                clip_on=True,
            )

    close_floor_x = (
        float(pin_x) + float(_CLOSE_TAG_CANDLE_CLEAR) if pin_x is not None else None
    )
    for note, ty in placed:
        # 73：顯示 Y 一律用留縫後的 ty（不准再 snap 回 ny 把盒貼死）
        show_ty = float(ty)
        if close_pair and note is pair_today and pair_prev is not None:
            # 同列左昨收右今收：整列貼近右軸；左緣不得進入末日 K 空隙
            prev_text = str(pair_prev.get("text") or "")
            prev_size = float(pair_prev.get("size") or 11)
            today_text = str(pair_today.get("text") or "")
            today_size = float(pair_today.get("size") or 11)
            advance = (
                _approx_note_pack_width(prev_text, prev_size)
                * float(_STRUCTURE_CLOSE_PAIR_ADVANCE)
            )
            today_w = _approx_note_pack_width(today_text, today_size)
            pair_span = (
                float(advance) + float(pair_side_gap) + float(today_w) + 2.2
            )
            floor_x = (
                float(close_floor_x)
                if close_floor_x is not None
                else float(col_tx)
            )
            cur_xmax = float(x_max) if x_max is not None else float(floor_x + pair_span)
            # 右溝不夠整列 → 加寬 xlim（不准把昨收左推去蓋 K）
            need_right = float(floor_x) + float(pair_span)
            if need_right > cur_xmax + 1e-6:
                x_lo, _x_hi = ax.get_xlim()
                ax.set_xlim(float(x_lo), float(need_right))
                cur_xmax = float(need_right)
            # v6：昨收／今收貼次層帶右下；今收右緣與軸刻度留縫，整組不准切斷
            today_tx = float(cur_xmax) - float(today_w) - float(_AXIS_TICK_CLEAR)
            prev_tx = float(today_tx) - float(pair_side_gap) - float(advance)
            if prev_tx < floor_x:
                prev_tx = float(floor_x)
                today_tx = float(prev_tx) + float(advance) + float(pair_side_gap)
                need_pair = float(today_tx) + float(today_w) + float(_AXIS_TICK_CLEAR)
                if need_pair > cur_xmax + 1e-6:
                    x_lo, _x_hi = ax.get_xlim()
                    ax.set_xlim(float(x_lo), float(need_pair))
                    cur_xmax = float(need_pair)
                    today_tx = float(cur_xmax) - float(today_w) - float(_AXIS_TICK_CLEAR)
                    prev_tx = float(today_tx) - float(pair_side_gap) - float(advance)
            pair_stub_x = float(prev_tx) - 1.35
            # 昨收：右溝內短水平虛線釘「真昨收價」（不准豎虛線穿尾 K，避免看成當日價）
            true_prev_y = float(_note_true_price(pair_prev) or show_ty)
            gutter_x0 = (
                float(pin_x) + float(_CLOSE_TAG_CANDLE_CLEAR) * 0.55
                if pin_x is not None
                else float(pair_stub_x) - 2.0
            )
            gutter_x1 = float(prev_tx) - 0.35
            if gutter_x1 > gutter_x0 + 0.8:
                ax.plot(
                    [gutter_x0, gutter_x1],
                    [true_prev_y, true_prev_y],
                    color="#78909c",
                    linewidth=0.95,
                    linestyle=(0, (2.4, 1.8)),
                    zorder=11,
                    alpha=0.88,
                    clip_on=True,
                )
            # 昨收左側短釘點（無引線穿盒）；兩盒皆 text-only，今收不准蓋昨收數字
            ax.plot(
                [pair_stub_x],
                [show_ty],
                marker="o",
                markersize=4.0,
                color=str(pair_prev.get("color") or "#546e7a"),
                markeredgecolor="white",
                markeredgewidth=0.55,
                zorder=13,
                linestyle="None",
                clip_on=False,
            )
            # 昨收用虛線邊框，與今收實線區隔（必要標仍在；不准刪）
            close_prev_art = ax.text(
                float(prev_tx),
                float(show_ty),
                str(pair_prev.get("text") or ""),
                color=str(pair_prev.get("color") or "#546e7a"),
                fontproperties=_fp(
                    int(pair_prev.get("size") or _STRUCTURE_TAG_SIZE), "bold"
                ),
                ha="left",
                va="center",
                zorder=12,
                clip_on=False,
                bbox=dict(
                    boxstyle=f"round,pad={float(_STRUCTURE_TAG_PAD):.2f}",
                    facecolor="#eceff1",
                    edgecolor="#78909c",
                    linewidth=1.05,
                    linestyle=(0, (2.4, 1.6)),
                    alpha=0.97,
                ),
            )
            close_today_art = _paint_close_text_only(
                pair_today, show_ty, today_tx, pad=_STRUCTURE_TAG_PAD, z=13
            )
            continue
        text = str(note.get("text") or "")
        # v6：壓／撐貼桃色帶最右；下降壓／平行撐偏左；原文再左（完整可見）
        if _is_level_note(text):
            _paint_one_note(
                note, show_ty, float(level_tx), stub=True, note_stub_x=float(stub_x)
            )
        elif _is_rail_note(text):
            # 備援：軌道標只准 ax.text 壓在 show_ty（軌價），不准 annotate 引線／灰虛線箭頭
            # 正常路徑已由 paint_vol_zone_parallel_channel 貼線，此處不該再走到
            ax.text(
                float(rail_tx),
                float(show_ty),
                text,
                color=str(note.get("color") or _TEXT),
                fontproperties=_fp(int(note.get("size") or _STRUCTURE_TAG_SIZE), "bold"),
                ha="left",
                va="center",
                zorder=12,
                clip_on=False,
                bbox=dict(
                    boxstyle=f"round,pad={float(_STRUCTURE_TAG_PAD):.2f}",
                    facecolor="#ffffff",
                    edgecolor=str(note.get("color") or _TEXT),
                    linewidth=1.05,
                    alpha=0.97,
                ),
            )
        else:
            _paint_one_note(
                note,
                show_ty,
                float(soft_tx),
                stub=True,
                note_stub_x=float(soft_stub_x),
            )
    _inset_today_close_inside(
        ax, close_prev_art, close_today_art, min_data_x=close_floor_x
    )


def _spread_ys_around(
    movable: Sequence[float],
    fixed: Sequence[float],
    min_gap: float,
    *,
    lo: Optional[float] = None,
    hi: Optional[float] = None,
) -> List[float]:
    """標籤文字錯開：線仍釘原價，字被固定價位／鄰居擠開，避免蓋住數字。"""
    gap = float(min_gap or 0) or 1.0
    taken = [float(v) for v in fixed]
    out: List[float] = []
    for raw in movable:
        y = float(raw)
        for _ in range(12):
            hit = None
            best = gap
            for t in taken:
                d = abs(y - t)
                if d < best:
                    hit = t
                    best = d
            if hit is None:
                break
            y = hit + gap if y >= hit else hit - gap
        if lo is not None:
            y = max(y, float(lo))
        if hi is not None:
            y = min(y, float(hi))
        out.append(y)
        taken.append(y)
    return out


def _ymd8(raw: Any) -> str:
    t = str(raw or "").replace("-", "")[:8]
    return t if len(t) == 8 and t.isdigit() else ""


def locator_positive_rows(bars: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for r in bars or []:
        try:
            if float(r.get("close") or 0) > 0:
                rows.append(r)
        except (TypeError, ValueError):
            continue
    return rows


def locator_window_index(
    rows: Sequence[Dict[str, Any]], win_from: str = "", win_to: str = ""
) -> Tuple[int, int]:
    """縮圖橙底起迄＝大圖第一根／最後一根的日期。找不到才退回尾段。"""
    wf, wt = _ymd8(win_from), _ymd8(win_to)
    i0 = i1 = None
    for i, r in enumerate(rows):
        d = _ymd8(r.get("date"))
        if wf and d >= wf and i0 is None:
            i0 = i
        if wt and d <= wt:
            i1 = i
    n = len(rows)
    if i0 is None:
        i0 = max(0, n - 90)
    if i1 is None:
        i1 = max(0, n - 1)
    if i1 < i0:
        i0, i1 = i1, i0
    return int(i0), int(i1)


def window_forecast_seams(i0: int, i1: int, fut: int) -> Tuple[float, float, float]:
    """橙底／黃底接縫跟大圖同一條：最後一根官方柱右邊 n-0.45。

    回傳 (window_lo, seam, forecast_hi)。seam 就是大圖黃底起點。
    """
    i0, i1 = int(i0), int(i1)
    fut = max(0, int(fut or 0))
    seam = float(i1) + 0.55
    return float(i0) - 0.45, seam, seam + float(fut) + 1.0


def paint_forecast_span(ax, last_i: int, fut: int, *, line: bool = True) -> float:
    _lo, seam, hi = window_forecast_seams(0, int(last_i), fut)
    ax.axvspan(seam, hi, facecolor=_FUTURE_BG, edgecolor="none", alpha=0.95, zorder=0)
    if line:
        ax.axvline(seam, color="#ffcc80", linewidth=1.1, linestyle=":", zorder=2)
    return seam


def _major_swings(
    rows: Sequence[Dict[str, Any]], *, left: int = 0, max_pts: int = 9
) -> List[Tuple[int, float, str]]:
    """長軸實際高低轉折。只連點，不數 5／9。"""
    n = len(rows)
    if left <= 0:
        left = max(4, min(12, n // 22 or 4))
    highs = [float(r.get("high") or r.get("close") or 0) for r in rows]
    lows = [float(r.get("low") or r.get("close") or 0) for r in rows]
    hi_p, lo_p = _pivots(highs, lows, left=left)
    events: List[Tuple[int, float, str]] = []
    events.extend((i, highs[i], "H") for i in hi_p)
    events.extend((i, lows[i], "L") for i in lo_p)
    events.sort(key=lambda x: x[0])
    out: List[Tuple[int, float, str]] = []
    for i, y, k in events:
        if y <= 0:
            continue
        if out and out[-1][2] == k:
            prev_y = out[-1][1]
            if (k == "H" and y >= prev_y) or (k == "L" and y <= prev_y):
                out[-1] = (i, y, k)
            continue
        out.append((i, y, k))
    if len(out) > max_pts:
        mid = out[1:-1]
        mid.sort(key=lambda t: -abs(t[1]))
        keep = {out[0], out[-1], *mid[: max(0, max_pts - 2)]}
        out = [t for t in out if t in keep]
    return out


def infer_impulse_five(
    rows: Sequence[Dict[str, Any]],
    *,
    peak_i: int,
    start_i: Optional[int] = None,
) -> Dict[str, Any]:
    """已確認第 5 高，才把前面升段推成 1～4。推不出來就不畫，不准亂數。

    點必須落在那根官方 K 的高或低：3＝起點到 5 之間真正最高；2／4＝該段真正最低。
    1-4 重疊、3 最短、或 1～2 少於 4 根＝這組不算。第 5 可以失敗（低於第 3）。
    """
    n = len(rows)
    peak_i = int(peak_i)
    if n < 16 or peak_i < 10 or peak_i >= n:
        return {}
    highs = [float(r.get("high") or 0) for r in rows]
    lows = [float(r.get("low") or 0) for r in rows]
    peak_y = highs[peak_i]
    if peak_y <= 0:
        return {}
    if start_i is None:
        lo0 = max(0, peak_i - 220)
        hi0 = peak_i - 8
        if hi0 <= lo0:
            return {}
        start_i = min(range(lo0, hi0), key=lambda i: lows[i] if lows[i] > 0 else 1e18)
    start_i = int(start_i)
    if start_i < 0 or start_i >= peak_i - 8:
        return {}
    start_y = lows[start_i]
    if start_y <= 0 or peak_y <= start_y * 1.02:
        return {}
    i3_hi = peak_i
    if i3_hi <= start_i + 4:
        return {}
    i3 = max(range(start_i + 1, i3_hi), key=lambda i: highs[i] if highs[i] > 0 else -1e18)
    # 5 左邊緊貼的高是同一座山，不能當 3。
    if i3 >= peak_i - 3:
        if start_i + 3 >= i3:
            return {}
        i3 = max(range(start_i + 1, i3), key=lambda i: highs[i] if highs[i] > 0 else -1e18)
    if highs[i3] <= 0 or i3 >= peak_i - 2:
        return {}
    i4 = min(range(i3 + 1, peak_i), key=lambda i: lows[i] if lows[i] > 0 else 1e18)
    if lows[i4] <= 0:
        return {}
    total = max(peak_y, highs[i3]) - start_y
    left = max(2, min(6, (i3 - start_i) // 18 or 2))
    hi_p, _ = _pivots(highs[start_i : i3 + 1], lows[start_i : i3 + 1], left=left)
    hi_abs = [start_i + i for i in hi_p if start_i + i < i3 - 2]
    mid1 = start_i + max(3, (i3 - start_i) // 2)
    if start_i + 1 < min(mid1, i3 - 2):
        alt = max(
            range(start_i + 1, min(mid1, i3 - 2) + 1),
            key=lambda i: highs[i] if highs[i] > 0 else -1e18,
        )
        if highs[alt] > 0 and alt not in hi_abs:
            hi_abs.append(alt)
    if not hi_abs:
        return {}

    def _pack(i1: int, i2: int) -> Optional[Dict[str, Any]]:
        if not (start_i < i1 < i2 < i3 < i4 < peak_i):
            return None
        if i2 - i1 < 4:
            return None
        if lows[i4] < highs[i1] * 0.998:
            return None
        w1 = highs[i1] - start_y
        w3 = highs[i3] - lows[i2]
        w5 = peak_y - lows[i4]
        if min(w1, w3, w5) <= 0:
            return None
        if w3 + 1e-9 < min(w1, w5):
            return None
        if total > 0 and w1 < total * 0.08:
            return None
        return {
            "start": {"i": start_i, "y": start_y, "n": "", "kind": "L"},
            "pts": [
                {"n": "1", "i": i1, "y": highs[i1], "kind": "H"},
                {"n": "2", "i": i2, "y": lows[i2], "kind": "L"},
                {"n": "3", "i": i3, "y": highs[i3], "kind": "H"},
                {"n": "4", "i": i4, "y": lows[i4], "kind": "L"},
                {"n": "5", "i": peak_i, "y": peak_y, "kind": "H"},
            ],
            "score": (w1, i2 - i1),
        }

    best: Optional[Dict[str, Any]] = None
    for i1 in sorted(hi_abs, key=lambda i: -highs[i])[:10]:
        i2 = min(range(i1 + 1, i3), key=lambda i: lows[i] if lows[i] > 0 else 1e18)
        got = _pack(i1, i2)
        if not got:
            continue
        if best is None or got["score"] > best["score"]:
            best = got
    if not best:
        return {}
    best.pop("score", None)
    return best


def _impulse_support_pair(
    rows: Sequence[Dict[str, Any]], peak_i: int
) -> Optional[Tuple[int, int]]:
    """下降壓確認第 5 高之後，上升撐＝同一推動的 2 低連 4 低。沒兩點就不畫。"""
    five = infer_impulse_five(rows, peak_i=int(peak_i))
    pts = {str(p.get("n") or ""): p for p in (five.get("pts") or [])}
    p2, p4 = pts.get("2"), pts.get("4")
    if not p2 or not p4:
        return None
    i2, i4 = int(p2["i"]), int(p4["i"])
    lows = [float(r.get("low") or 0) for r in rows]
    if not (0 <= i2 < i4 < len(lows)):
        return None
    if lows[i4] <= lows[i2] * 1.001:
        return None
    return i2, i4


def _map_five_support(
    work: Sequence[Dict[str, Any]],
    rows: Sequence[Dict[str, Any]],
    five: Dict[str, Any],
) -> Optional[Tuple[Tuple[Any, ...], Tuple[Any, ...]]]:
    """縮圖 1～5 的 2／4 對回大圖座標，上升撐跟小圖同一組。"""
    pts = {str(p.get("n") or ""): p for p in (five.get("pts") or [])}
    p2, p4 = pts.get("2"), pts.get("4")
    if not p2 or not p4:
        return None
    i2r, i4r = int(p2["i"]), int(p4["i"])
    if not (0 <= i2r < len(rows) and 0 <= i4r < len(rows)):
        return None
    d2 = _ymd8(rows[i2r].get("date"))
    d4 = _ymd8(rows[i4r].get("date"))
    i2 = i4 = -1
    for i, r in enumerate(work):
        d = _ymd8(r.get("date"))
        if d == d2:
            i2 = i
        if d == d4:
            i4 = i
    if not (0 <= i2 < i4 < len(work)):
        return None
    return (
        (i2, float(p2["y"]), str(work[i2].get("date") or "")),
        (i4, float(p4["y"]), str(work[i4].get("date") or "")),
    )


def impulse_five_legs(story: Dict[str, Any]) -> List[Dict[str, Any]]:
    """縮圖升段折線。數字另外用 marks，避免跟線疊在一起。"""
    pts = list((story or {}).get("pts") or [])
    start = (story or {}).get("start") or {}
    seq = ([start] if start else []) + pts
    if len(seq) < 2:
        return []
    return [
        {
            "xs": [float(p["i"]) for p in seq],
            "ys": [float(p["y"]) for p in seq],
            "color": "#5d4037",
            "lw": 1.05,
            "lab": "",
            "dots": False,
        }
    ]


def impulse_five_marks(story: Dict[str, Any], *, size: int = 13) -> List[Dict[str, Any]]:
    """1～5 要夠大。高點寫上面、低點寫下面。3／5 左右分開，不准疊在同一顆。"""
    slots = {
        "1": "above-left",
        "2": "below",
        "3": "above-left",
        "4": "below",
        "5": "above-right",
    }
    out: List[Dict[str, Any]] = []
    for p in (story or {}).get("pts") or []:
        n = str(p.get("n") or "").strip()
        if n not in slots:
            continue
        hi = str(p.get("kind") or "") == "H"
        out.append(
            {
                "x": float(p["i"]),
                "y": float(p["y"]),
                "text": n,
                "color": "#4e342e",
                "va": "bottom" if hi else "top",
                "size": size,
                "slot": slots[n],
            }
        )
    return out


def locator_legs_from_swings(
    rows: Sequence[Dict[str, Any]],
    swings: Sequence[Tuple[int, float, str]],
) -> List[Dict[str, Any]]:
    """個股縮圖：高低連成一線，每段標升／回。不是波浪段號。"""
    pts = list(swings or [])
    if len(pts) < 2:
        return []
    legs: List[Dict[str, Any]] = [
        {
            "xs": [p[0] for p in pts],
            "ys": [p[1] for p in pts],
            "color": "#37474f",
            "lab": "",
            "lw": 1.2,
        }
    ]
    for a, b in zip(pts, pts[1:]):
        span_x = abs(b[0] - a[0])
        if span_x < max(10, len(rows) // 16):
            continue
        up = b[1] > a[1]
        legs.append(
            {
                "xs": [a[0], b[0]],
                "ys": [a[1], b[1]],
                "color": "#0277bd" if up else "#6a1b9a",
                "lab": "升" if up else "回",
                "lw": 0.01,
            }
        )
    return legs


def _locator_month_ticks(rows: Sequence[Dict[str, Any]]) -> Tuple[List[int], List[str]]:
    n = len(rows)
    xt: List[int] = []
    xl: List[str] = []
    last_ym = ""
    min_gap = max(16, n // 14)
    for i, r in enumerate(rows):
        d = _ymd8(r.get("date"))
        if len(d) != 8:
            continue
        mon = int(d[4:6])
        edge = i == 0 or i == n - 1
        qtr = mon in (1, 4, 7, 10)
        if not (edge or qtr):
            continue
        ym = d[:6]
        if ym == last_ym and not edge:
            continue
        if xt and i - xt[-1] < min_gap and not edge:
            continue
        if edge and xt and i - xt[-1] < max(10, n // 22):
            xt.pop()
            xl.pop()
        last_ym = ym
        xt.append(i)
        xl.append(f"{d[2:4]}/{mon}")
    if not xt:
        d0 = _ymd8(rows[0].get("date")) if rows else ""
        d1 = _ymd8(rows[-1].get("date")) if rows else ""
        return [0, max(n - 1, 0)], [
            f"{d0[:4]}/{int(d0[4:6])}" if d0 else "",
            f"{d1[:4]}/{int(d1[4:6])}" if d1 else "今",
        ]
    return xt, xl


def paint_locator_inset(
    fig,
    bars: Sequence[Dict[str, Any]],
    *,
    win_from: str = "",
    win_to: str = "",
    rect: Tuple[float, float, float, float] = _STOCK_LOCATOR_RECT,
    title: str = "橙＝大圖區間　黃＝預估",
    ax=None,
    legs: Optional[Sequence[Dict[str, Any]]] = None,
    k_on_top: bool = False,
    forecast_n: int = 0,
    marks: Optional[Sequence[Dict[str, Any]]] = None,
    quote: Optional[Dict[str, Any]] = None,
) -> bool:
    """右上長軸縮圖：橙底＝大圖同一段日期，黃底＝兩邊都是最後一根之後的演算。橫軸月份。不在縮圖裡再套框。"""
    from decision_card_signals import candle_body_up_taiwan

    rows = locator_positive_rows(bars)
    if len(rows) < 24:
        return False
    i0, i1 = locator_window_index(rows, win_from, win_to)
    if ax is None:
        if fig is None:
            return False
        ax = fig.add_axes([rect[0], rect[1], rect[2], rect[3]], zorder=24)
    ax.set_facecolor("#ffffff")
    ax.patch.set_alpha(1.0)
    _style_frame(ax)
    m = len(rows)
    opens = [float(r.get("open") or r.get("close") or 0) for r in rows]
    highs = [float(r.get("high") or r.get("close") or 0) for r in rows]
    lows = [float(r.get("low") or r.get("close") or 0) for r in rows]
    closes = [float(r.get("close") or 0) for r in rows]
    lo_min = min(lows)
    hi_max = max(highs)
    pad = (hi_max - lo_min) * 0.12 or 1.0
    fut = max(0, int(forecast_n or 0))
    win_lo, seam, fut_hi = window_forecast_seams(i0, i1, fut)
    ax.axvspan(
        win_lo,
        seam,
        facecolor=_WINDOW_BG,
        edgecolor="none",
        alpha=0.92,
        zorder=0,
    )
    if fut > 0:
        ax.axvspan(
            seam,
            fut_hi,
            facecolor=_FUTURE_BG,
            edgecolor="none",
            alpha=0.95,
            zorder=1,
        )
        ax.axvline(seam, color="#ffcc80", linewidth=0.9, linestyle=":", zorder=2)
    if k_on_top:
        w = 0.94 if m <= 200 else (0.80 if m <= 400 else 0.66)
        lw = 1.15 if m <= 200 else (0.85 if m <= 400 else 0.70)
    else:
        w = 0.86 if m <= 200 else (0.68 if m <= 400 else 0.52)
        lw = 0.9 if m <= 200 else 0.55
    k_z = 8 if k_on_top else 3
    line_z = 4 if k_on_top else 6
    yspan = hi_max - lo_min

    def _draw_legs() -> None:
        for leg in legs or []:
            xs = [float(x) for x in (leg.get("xs") or [])]
            ys = [float(y) for y in (leg.get("ys") or [])]
            if len(xs) < 2:
                continue
            color = str(leg.get("color") or "#37474f")
            llw = float(leg.get("lw") or 1.15)
            ls = leg.get("ls") or "-"
            if llw >= 0.4:
                ax.plot(
                    xs,
                    ys,
                    color=color,
                    linewidth=llw,
                    linestyle=ls,
                    zorder=line_z,
                    solid_capstyle="round",
                    solid_joinstyle="round",
                    alpha=0.88 if k_on_top else 0.95,
                )
                if (not k_on_top) and leg.get("dots", True):
                    ax.scatter(
                        xs,
                        ys,
                        s=18,
                        color=color,
                        zorder=line_z + 1,
                        edgecolors="#ffffff",
                        linewidths=0.4,
                    )
            lab = str(leg.get("lab") or "").strip()
            if lab:
                mid = len(xs) // 2
                ax.text(
                    xs[mid],
                    ys[mid],
                    lab,
                    color=color,
                    fontproperties=_fp(8, "bold"),
                    ha="center",
                    va="bottom",
                    zorder=12,
                    bbox=dict(
                        boxstyle="round,pad=0.12",
                        facecolor="#ffffff",
                        edgecolor="none",
                        alpha=0.9,
                    ),
                )
            circ = str(leg.get("circle") or "").strip()
            side = str(leg.get("circle_side") or "left")
            if circ:
                if side == "mid-left":
                    mx = (xs[0] + xs[-1]) / 2.0
                    my = (ys[0] + ys[-1]) / 2.0
                    dx = -max(5.5, m * 0.018)
                    dy = yspan * 0.045
                elif side == "right":
                    mx = (xs[0] + xs[-1]) / 2.0
                    my = (ys[0] + ys[-1]) / 2.0
                    dx = max(5.5, m * 0.018)
                    dy = yspan * 0.045
                elif side == "left":
                    mx, my = xs[0], ys[0]
                    dx = -max(6.0, m * 0.022)
                    dy = yspan * 0.05
                    if mx + dx < 1.2:
                        dx = max(4.5, m * 0.012)
                        dy = yspan * 0.12
                else:
                    mid = len(xs) // 2
                    mx, my = xs[mid], ys[mid]
                    dx = 0.0
                    dy = yspan * 0.11
                _circled_letter(ax, mx, my, circ, color, dx=dx, dy=dy, size=11)

    if not k_on_top:
        _draw_legs()
    colors = []
    halt_flags = [_bar_is_halt(rows[i]) for i in range(m)]
    for i in range(m):
        prev_c = closes[i - 1] if i else None
        if halt_flags[i]:
            colors.append(_HALT)
        else:
            colors.append(_UP if candle_body_up_taiwan(closes[i], prev_c, opens[i]) else _DN)
    trade_i = [i for i in range(m) if not halt_flags[i]]
    _add_ohlc_wicks(
        ax,
        [float(i) for i in trade_i],
        [lows[i] for i in trade_i],
        [highs[i] for i in trade_i],
        [colors[i] for i in trade_i],
        lw=lw,
        z=k_z,
    )
    # 長軸縮圖 360 根：影線就看得懂，不逐根畫方塊，出圖比較快。
    if m <= 200 and trade_i:
        _add_ohlc_bodies(
            ax,
            [float(i) for i in trade_i],
            [opens[i] for i in trade_i],
            [closes[i] for i in trade_i],
            [colors[i] for i in trade_i],
            widths=[w] * len(trade_i),
            lws=[0.15] * len(trade_i),
            edges=[colors[i] for i in trade_i],
            min_h=(hi_max - lo_min) * 0.0015,
            z=k_z,
        )
    halt_span = max(hi_max - lo_min, 1.0)
    for i in range(m):
        if not halt_flags[i]:
            continue
        x = float(i)
        cl = float(closes[i])
        ax.plot(
            [x - 0.38, x + 0.38],
            [cl, cl],
            color=_HALT,
            linewidth=1.2,
            zorder=k_z + 1,
            solid_capstyle="round",
        )
    if k_on_top:
        _draw_legs()
    ax.scatter(
        [m - 1],
        [closes[-1]],
        s=26,
        color="#ef6c00",
        zorder=8,
        edgecolors="#ffffff",
        linewidths=0.5,
    )
    taken: List[Tuple[float, float]] = []
    for mk in marks or []:
        tx = float(mk.get("x") or 0)
        ty = float(mk.get("y") or 0)
        va = str(mk.get("va") or "bottom")
        slot = str(mk.get("slot") or "")
        dx = 0.0
        dy = yspan * (0.055 if va == "bottom" else -0.055)
        if slot == "above-left":
            dx = -max(12.0, m * 0.038)
            dy = yspan * 0.08
            va = "bottom"
        elif slot == "above-right":
            dx = max(12.0, m * 0.038)
            dy = yspan * 0.08
            va = "bottom"
        elif slot == "below":
            dx = 0.0
            dy = -yspan * 0.08
            va = "top"
        tx2 = tx + dx
        ty2 = ty + dy
        for _ in range(8):
            hit = False
            for ox, oy in taken:
                if abs(tx2 - ox) < max(10.0, m * 0.032) and abs(ty2 - oy) < yspan * 0.10:
                    ty2 += yspan * (0.055 if va == "bottom" else -0.055)
                    hit = True
                    break
            if not hit:
                break
        if abs(dx) > 0.4 or abs(ty2 - ty) > yspan * 0.02:
            ax.plot(
                [tx, tx2],
                [ty, ty2],
                color="#bcaaa4",
                linewidth=0.7,
                zorder=14,
                solid_capstyle="round",
            )
        taken.append((tx2, ty2))
        ax.text(
            tx2,
            ty2,
            str(mk.get("text") or ""),
            color=str(mk.get("color") or "#4e342e"),
            fontproperties=_fp(float(mk.get("size") or 13), "bold"),
            ha="center",
            va=va,
            zorder=15,
            bbox=dict(
                boxstyle="round,pad=0.12",
                facecolor="#ffffff",
                edgecolor="#efebe9",
                linewidth=0.6,
                alpha=0.94,
            ),
        )
    ax.set_xlim(-0.8, max(m - 0.2 + fut, fut_hi))
    ax.set_ylim(lo_min - pad, hi_max + pad * 1.22)
    ax.set_yticks([])
    ax.tick_params(left=False, labelleft=False, length=2, labelsize=8, colors="#546e7a")
    xt, xl = _locator_month_ticks(rows)
    ax.set_xticks(xt)
    ax.set_xticklabels(xl, fontproperties=_fp(9, "bold"), color=_MUTED)
    ax.set_title("")
    host = fig if fig is not None else getattr(ax, "figure", None)
    if host is not None and title:
        host.text(
            rect[0] + rect[2],
            rect[1] + rect[3] + 0.004,
            title,
            ha="right",
            va="bottom",
            fontproperties=_fp(8, "bold"),
            color=_MUTED,
            zorder=25,
        )
    if quote and host is not None:
        _paint_locator_quote(host, rect, quote)
    return True


def _paint_locator_quote(fig, rect: Tuple[float, float, float, float], quote: Dict[str, Any]) -> None:
    """今K／現價／漲跌：縮圖匡外左手邊，垂直對齊縮圖中線。不進匡內擋 K。"""
    close = quote.get("close")
    if close is None:
        return
    from wayne_navigator import (
        LOOKUP_QUOTE_FLAT,
        _draw_mini_candle,
        quote_limit_chip_colors,
        quote_limit_side,
        quote_move_ink,
    )

    x, y, _w, h = (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))
    prev = quote.get("prev")

    color = quote_move_ink(
        quote.get("change"),
        close=close,
        prev=prev,
        pct=quote.get("pct"),
        up=_UP,
        down=_DN,
        flat=LOOKUP_QUOTE_FLAT,
    )
    chip = quote_limit_chip_colors(quote_limit_side(close, prev, quote.get("pct")))
    label = str(quote.get("label") or "收盤")
    px = _px_quote(close)
    o, hi, lo = quote.get("open"), quote.get("high"), quote.get("low")
    try:
        ohlc_ok = all(float(v) > 0 for v in (o, hi, lo, close))
    except (TypeError, ValueError):
        ohlc_ok = False
    try:
        from tg_layout import format_move_plain

        move = format_move_plain(quote.get("change"), quote.get("pct"))
    except Exception:
        move = ""
    mid_y = y + h * 0.50
    edge = x - 0.008
    pad = dict(
        boxstyle="round,pad=0.18",
        facecolor="#ffffff",
        edgecolor="none",
        alpha=0.92,
    )
    px_pad = pad
    px_color = color
    if chip:
        bg, fg = chip
        px_color = fg
        px_pad = dict(
            boxstyle="square,pad=0.18",
            facecolor=bg,
            edgecolor="none",
            alpha=1.0,
        )
    tx = edge
    if ohlc_ok:
        cax = fig.add_axes([edge - 0.090, mid_y - 0.022, 0.016, 0.054], zorder=29)
        cax.set_xlim(0, 1)
        cax.set_ylim(0, 1)
        cax.axis("off")
        cax.set_facecolor("#ffffff")
        cax.patch.set_alpha(0.92)
        _draw_mini_candle(
            cax, 0.18, 0.08, 0.64, 0.84,
            float(o), float(hi), float(lo), float(close), prev,
        )
    # 縮圖旁時段標也拉開字距（收盤／盤中／現價）
    lab = str(label or "")
    if lab in ("收盤", "盤中", "現價") and len(lab) >= 2:
        lab = "　".join(list(lab))
    fig.text(
        tx,
        mid_y + 0.036,
        "今Ｋ　" + lab,
        transform=fig.transFigure,
        ha="right",
        va="center",
        fontproperties=_fp(8, "bold"),
        color=_MUTED,
        zorder=29,
        bbox=pad,
    )
    fig.text(
        tx,
        mid_y,
        px,
        transform=fig.transFigure,
        ha="right",
        va="center",
        fontproperties=_fp(15, "bold"),
        color=px_color,
        zorder=29,
        bbox=px_pad,
    )
    if move and move != "—":
        fig.text(
            tx,
            mid_y - 0.032,
            "較昨日　" + move,
            transform=fig.transFigure,
            ha="right",
            va="center",
            fontproperties=_fp(8, "bold"),
            color=color,
            zorder=29,
            bbox=pad,
        )


def _ow(text: str, size: float = 11) -> float:
    """overlay 0–100 大約字寬。只拿來排晶片，不拿來截字。"""
    n = 0.0
    for ch in str(text or ""):
        n += 1.0 if ord(ch) > 0x2E80 else 0.55
    return n * (float(size) / 11.0) * 1.08 + 0.15


def _spaced_cjk_width(text: str, size: float = 12, *, char_gap: float = 0.72) -> float:
    """收盤／盤中等二字標：字與字加硬間距後的總寬。"""
    chars = [c for c in str(text or "") if not c.isspace()]
    if not chars:
        return 0.0
    return sum(_ow(ch, size) for ch in chars) + float(char_gap) * max(len(chars) - 1, 0)


def _paint_spaced_cjk(
    ax,
    x: float,
    y: float,
    text: str,
    *,
    color: str,
    size: float = 12,
    ha: str = "right",
    char_gap: float = 0.72,
    zorder: int = 22,
) -> float:
    """逐字畫 CJK，字與字拉開；回傳佔寬。不准「收盤／盤中」字黏字。
    ha=center：整段以 x 為中心（收盤／盤中置中於股價與迷你K 之間）。"""
    chars = [c for c in str(text or "") if not c.isspace()]
    if not chars:
        return 0.0
    total = _spaced_cjk_width("".join(chars), size, char_gap=char_gap)
    fp = _fp(int(size), "bold")
    mode = str(ha or "right")
    if mode == "center":
        cursor = float(x) - total * 0.5
        for ch in chars:
            ax.text(
                cursor, y, ch, color=color, fontproperties=fp,
                va="center", ha="left", zorder=zorder,
            )
            cursor += _ow(ch, size) + float(char_gap)
    elif mode == "right":
        cursor = float(x)
        for ch in reversed(chars):
            ax.text(
                cursor, y, ch, color=color, fontproperties=fp,
                va="center", ha="right", zorder=zorder,
            )
            cursor -= _ow(ch, size) + float(char_gap)
    else:
        cursor = float(x)
        for ch in chars:
            ax.text(
                cursor, y, ch, color=color, fontproperties=fp,
                va="center", ha="left", zorder=zorder,
            )
            cursor += _ow(ch, size) + float(char_gap)
    return total


def _in_pytest() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST"))


def stock_nameplate(sid: str, name: str = "", db_path: str = "") -> Dict[str, str]:
    """股名旁官方產業；自己就是這族／長線龍頭才加一枚龍頭晶片。"""
    sid = str(sid or "").strip()
    nm = str(name or "").strip()
    industry = ""
    if db_path:
        try:
            from universe import card_industry_label

            industry = str(card_industry_label(sid, db_path) or "").strip()
        except Exception:
            industry = ""
    leader = ""
    why = ""
    try:
        from biaoke_judge import _LONG_HOLD, leader_of

        lid, _lname, why = leader_of(db_path, sid, nm)
        if lid == sid or sid in _LONG_HOLD:
            leader = "龍頭"
    except Exception:
        why = ""
    return {
        "sid": sid,
        "name": nm,
        "industry": industry,
        "leader": leader,
        "why": why,
    }


def stock_display_glance(
    glance: Optional[Dict[str, str]] = None,
    *,
    sid: str = "",
    plate: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    """個股圖只留這檔用得上的句。大盤位階／別人的長抱不上這張。"""
    g = {k: v for k, v in (glance or {}).items() if str(v or "").strip()}
    g.pop("nest", None)
    plate = plate or {}
    long_ok = str(plate.get("leader") or "").strip() == "龍頭"
    if not long_ok:
        try:
            from biaoke_judge import _LONG_HOLD

            long_ok = str(sid or "").strip() in _LONG_HOLD
        except Exception:
            long_ok = False
    if not long_ok:
        g.pop("hold", None)
    for k, v in list(g.items()):
        if "他自己最新" in str(v or ""):
            g.pop(k, None)
    return g


def header_banner_lines(
    glance: Optional[Dict[str, str]] = None,
    *,
    sid: str = "",
    plate: Optional[Dict[str, str]] = None,
) -> List[str]:
    """圖上頭短句，整句畫完，不准截成…。個股不放巢穴位階。"""
    g = stock_display_glance(glance, sid=sid, plate=plate)
    out: List[str] = []
    for key in ("field", "leader"):
        bit = " ".join(str(g.get(key) or "").split())
        if bit:
            out.append(bit)
    return out


def _spot_quote(
    sid: str,
    last_bar: Optional[Dict[str, Any]] = None,
    prev_bar: Optional[Dict[str, Any]] = None,
    db_path: str = "",
    *,
    card: Optional[Dict[str, Any]] = None,
    live_quote: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """右上角現價／收盤。個股改畫在左上標籤下面。pytest 不打外網；沒即時就用最後官方收。

    優先決策卡（與高低卡／介紹同源）→ 傳入 live_quote → fetch_lookup_quote（興櫃櫃買／Yahoo）。
    不准只打上市櫃 MIS（興櫃永遠空）。
    """
    last = dict(last_bar or {})
    prev = dict(prev_bar or {})
    close = last.get("close")
    prev_c = prev.get("close") if prev.get("close") is not None else last.get("yesterday_close")
    pct = last.get("pct_change")
    chg = None
    try:
        if close is not None and prev_c not in (None, 0, 0.0):
            chg = float(close) - float(prev_c)
            if pct is None:
                pct = (chg / float(prev_c)) * 100.0
    except (TypeError, ValueError):
        chg = None
    out: Dict[str, Any] = {
        "is_live": False,
        "label": "收盤",
        "open": last.get("open"),
        "high": last.get("high"),
        "low": last.get("low"),
        "close": close,
        "prev": prev_c,
        "pct": pct,
        "change": chg,
        "date": last.get("date") or "",
        "volume": last.get("volume"),
    }
    # 1) 決策卡已合併列＝四張圖同源
    try:
        from live_quote import display_quote_from_card

        dq = display_quote_from_card(card)
    except Exception:
        dq = None
    if dq and float(dq.get("close") or 0) > 0:
        out.update(
            {
                "is_live": bool(dq.get("is_live")),
                "label": str(dq.get("label") or ("盤中" if dq.get("is_live") else "收盤")),
                "open": dq.get("open") if dq.get("open") is not None else out["open"],
                "high": dq.get("high") if dq.get("high") is not None else out["high"],
                "low": dq.get("low") if dq.get("low") is not None else out["low"],
                "close": dq["close"],
                "prev": dq.get("prev") if dq.get("prev") is not None else out["prev"],
                "pct": dq.get("pct"),
                "change": dq.get("change"),
                "volume": dq.get("volume") if dq.get("volume") is not None else out["volume"],
                "date": dq.get("date") or out["date"],
                "update_time": str(dq.get("update_time") or ""),
                "query_date": dq.get("query_date") or "",
                "query_clock": dq.get("query_clock") or "",
                "emerging": bool(dq.get("emerging")),
            }
        )
        return out
    if _in_pytest() or not sid:
        return out
    live = dict(live_quote or {}) if isinstance(live_quote, dict) else {}
    if not live or float(live.get("close") or 0) <= 0:
        try:
            from live_quote import fetch_lookup_quote, is_emerging_market

            em = False
            if isinstance(card, dict):
                em = str(card.get("quote_source") or "") == "emerging_quotes" or str(
                    card.get("listing") or ""
                ).startswith("興櫃")
            live = fetch_lookup_quote(
                sid,
                "EM" if em else "",
                db_path or "",
                db_hit=card if isinstance(card, dict) else None,
            ) or {}
        except Exception:
            live = {}
    try:
        px = float(live.get("close") or 0)
    except (TypeError, ValueError):
        px = 0.0
    if px <= 0:
        return out
    y = live.get("yesterday_close")
    if y in (None, 0, 0.0):
        y = prev_c
    try:
        yf = float(y) if y is not None else 0.0
    except (TypeError, ValueError):
        yf = 0.0
    live_chg = live.get("change")
    live_pct = live.get("pct_change")
    if live_chg is None and yf:
        live_chg = px - yf
    if live_pct is None and yf:
        live_pct = (px - yf) / yf * 100.0
    if yf > 0 and abs(px - yf) < 1e-9:
        live_chg = 0.0
        live_pct = 0.0
    # 盤中／收盤依開市日曆＋時段；興櫃 15:00 前仍盤中。不准只打 MIS。
    emerging = bool(live.get("emerging")) or str(live.get("source") or "") in (
        "tpex_esb",
        "tpex_esb_openapi",
    )
    try:
        from decision_card_signals import _in_board_session, taipei_now
        from live_quote import board_session_label

        ut = str(live.get("update_time") or "")
        in_sess = _in_board_session(taipei_now(), emerging=emerging)
        label = board_session_label(ut, emerging=emerging) if in_sess else "收盤"
        is_live = bool(in_sess and label == "盤中")
    except Exception:
        label = "收盤"
        is_live = False
        ut = str(live.get("update_time") or "")
    if not is_live:
        # 收盤／非盤中：保留官方 last_bar；即時價不准蓋掉真收
        out["label"] = "收盤"
        out["is_live"] = False
        if ut:
            out["update_time"] = ut
        return out
    from live_quote import taipei_today_str

    out.update(
        {
            "is_live": True,
            "label": label,
            "open": live.get("open") if live.get("open") is not None else out["open"],
            "high": live.get("high") if live.get("high") is not None else out["high"],
            "low": live.get("low") if live.get("low") is not None else out["low"],
            "close": px,
            "prev": yf or out["prev"],
            "pct": live_pct,
            "change": live_chg,
            "volume": live.get("volume") if live.get("volume") is not None else out["volume"],
            "update_time": ut,
            "date": str(live.get("as_of") or taipei_today_str()),
            "emerging": emerging,
        }
    )
    return out


def _draw_chip(
    ax,
    x: float,
    y: float,
    text: str,
    *,
    fc: str,
    ec: str,
    tc: str,
    size: int = 10,
    pad: float = 0.22,
    lw: float = 1.15,
    gid: str = "",
) -> float:
    """頭欄藍標：緊湊 text-bbox（對齊 12-v4／使用者附圖）；clip_on=False 保四邊完整。"""
    label = str(text or "").strip()
    if not label:
        return x
    s = f" {label} "
    ax.text(
        x,
        y,
        s,
        color=tc,
        fontproperties=_fp(size, "bold"),
        va="center",
        ha="left",
        zorder=22,
        clip_on=False,
        bbox=dict(
            boxstyle=f"round,pad={float(pad):.3f}",
            facecolor=fc,
            edgecolor=ec,
            linewidth=float(lw),
            alpha=0.97,
        ),
    )
    if gid:
        ax.texts[-1].set_gid(gid)
    # pad＞預設時 bbox 左右膨脹；間距要跟，否則×1.5 單列會邊壓邊
    pad_extra = max(0.0, float(pad) - 0.22) * (float(size) / 11.0) * 4.8
    return float(x) + float(_ow(s, size)) + 1.15 + pad_extra


def channel_band_at(kind: str, yb: float, width: float) -> tuple:
    """下降通道：下軌＝基準減寬。上升通道：上軌＝基準加寬。"""
    y = float(yb)
    w = float(width)
    if str(kind or "") == "desc":
        return y - w, y
    return y, y + w


def _layout_wash_three_col(fig, ax1, ax2, work, opens, highs, lows, closes, vols, info=None) -> None:
    """左全景、中近 20 日、右位階卡。圓圈只在中欄右緣，不蓋 K。"""
    import matplotlib.patches as mpatches

    n = len(work)
    if n < 8:
        return
    fig._wayne_wash_cols = True  # type: ignore[attr-defined]
    left, right, top, bot = 0.068, 0.985, 0.73, 0.048
    gap = 0.012
    usable = right - left - 2 * gap
    w1, w2, w3 = usable * 0.36, usable * 0.42, usable * 0.22
    x1 = left
    x2 = left + w1 + gap
    x3 = x2 + w2 + gap
    span_y = top - bot
    vh = span_y * 0.24
    ph = span_y - vh - 0.012
    yp = bot + vh + 0.012
    ax1.set_position([x1, yp, w1, ph])
    ax2.set_position([x1, bot, w1, vh])
    axz = fig.add_axes([x2, yp, w2, ph])
    axzv = fig.add_axes([x2, bot, w2, vh])
    axc = fig.add_axes([x3, bot, w3, ph + vh + 0.012])
    for ax in (axz, axzv, axc):
        ax.set_facecolor(ax1.get_facecolor())
    axc.set_axis_off()
    axc.set_gid("wash:side")
    k = min(12, n)
    sl = slice(n - k, n)
    z_o, z_h, z_l, z_c = opens[sl], highs[sl], lows[sl], closes[sl]
    z_v = list(vols[sl]) if vols else []
    lo20 = min(float(v) for v in z_l) if z_l else 0.0
    hi20 = max(float(v) for v in z_h) if z_h else 0.0
    try:
        ch = infer_parallel_channel(work) or {}
    except Exception:
        ch = {}
    stc = {}
    rail_hi = float(ch.get("rail_now") or 0)
    rail_lo = float(ch.get("base_now") or 0)

    def _pad_ylim(vals):
        nums = []
        for v in vals:
            try:
                f = float(v)
            except (TypeError, ValueError):
                continue
            if f > 0:
                nums.append(f)
        if not nums:
            return 0.0, 1.0
        lo_b, hi_b = min(nums), max(nums)
        pad = max((hi_b - lo_b) * 0.08, hi_b * 0.01, 1e-6)
        return lo_b - pad, hi_b + pad

    ymin, ymax = _pad_ylim([lo20, hi20, rail_lo, rail_hi])
    from wayne_navigator import paint_lookup_ohlc_candles

    xs = list(range(k))
    paint_lookup_ohlc_candles(axz, xs, z_o, z_h, z_l, z_c, span=max(ymax - ymin, 1.0))
    axz.set_xlim(-0.6, (k - 1) * 1.14)
    axz.set_ylim(ymin, ymax)
    axz.yaxis.tick_left()
    axz.tick_params(labelsize=8, colors="#E2E8F0", labelleft=True, labelright=False)
    for lab in axz.get_yticklabels():
        lab.set_fontproperties(_fp(8, "bold"))
        lab.set_clip_on(False)
    y0, y1 = ax1.get_ylim()
    cut = max(0, n - 100)
    ax1.set_xlim(cut - 0.6, n - 0.4)
    ax2.set_xlim(cut - 0.6, n - 0.4)
    span_i = max(n - cut, 1)
    step_i = max(1, span_i // 5)
    tick_i = list(range(cut, n, step_i))
    if (n - 1) not in tick_i:
        tick_i.append(n - 1)
    tick_labs = []
    for i in tick_i:
        d = str(work[i].get("date") or "").replace("-", "")
        tick_labs.append(f"{d[4:6]}/{d[6:8]}" if len(d) >= 8 else _md(d))
    ax1.tick_params(labelbottom=False)
    ax2.set_xticks(tick_i)
    ax2.set_xticklabels(tick_labs, fontproperties=_fp(8, "bold"))
    for lab in ax2.get_xticklabels():
        lab.set_clip_on(True)
    box = mpatches.Rectangle(
        (n - k - 0.4, y0), k + 0.6, max(y1 - y0, 1.0),
        fill=False, linestyle=(0, (3, 2)), edgecolor="#94A3B8", linewidth=1.0, zorder=4,
    )
    ax1.add_patch(box)
    ax1.text(
        max(float(cut) + 0.4, n - k - 8.0), y0 + (y1 - y0) * 0.90, "近12日特寫區 →", ha="left", va="top",
        fontproperties=_fp(8, "bold"), color="#E2E8F0", clip_on=False, zorder=5,
    )
    last_px = float(closes[-1]) if closes else 0.0
    prev_px = float(closes[-2]) if len(closes) >= 2 else 0.0
    stc = (info or {}).get("struct") or {}
    zone_hi = float(stc.get("spike_high") or 0)
    zone_lo = float(stc.get("spike_low") or 0)
    ymin, ymax = _pad_ylim([lo20, hi20, rail_lo, rail_hi, zone_lo, zone_hi, last_px, prev_px])
    axz.set_ylim(ymin, ymax)
    rows = [
        (str(ch.get("name_u") or "平行壓"), rail_hi, "#FF5C6C"),
        ("大量區壓", zone_hi, "#FF5C6C"),
        ("昨收", prev_px, "#CBD5E1"),
        ("今收", last_px, "#FBBF24"),
        ("大量區撐", zone_lo, "#22E584"),
        (str(ch.get("name_l") or "上升軌"), rail_lo, "#38BDF8"),
    ]
    rows = [r for r in rows if r[1] > 0]
    rows.sort(key=lambda r: r[1], reverse=True)
    if zone_hi > zone_lo > 0:
        axz.axhspan(zone_lo, zone_hi, color="#FB7185", alpha=0.22, zorder=0)
    base_pts = ch.get("base") or ()
    width = float(ch.get("width") or 0)
    if len(base_pts) == 2 and width > 0:
        (i0, y_a, _), (i1, y_b, _) = base_pts
        i0, i1 = float(i0), float(i1)
        slope = 0.0 if i1 == i0 else (float(y_b) - float(y_a)) / (i1 - i0)
        xs_line, lo_line, hi_line = [], [], []
        for xi in range(k):
            src = (n - k) + xi
            yb = float(y_a) + slope * (src - i0)
            xs_line.append(xi)
            lo_v, hi_v = channel_band_at(str(ch.get("kind") or ""), yb, width)
            lo_line.append(lo_v)
            hi_line.append(hi_v)
        axz.plot(xs_line, hi_line, color="#38BDF8", lw=1.15, ls=(0, (4, 2.2)), zorder=3)
        axz.plot(xs_line, lo_line, color="#38BDF8", lw=1.15, ls=(0, (4, 2.2)), zorder=3)
    elif rail_hi > 0 or rail_lo > 0:
        if rail_hi > 0:
            axz.axhline(rail_hi, color="#38BDF8", lw=1.15, ls=(0, (4, 2.2)), zorder=3)
        if rail_lo > 0:
            axz.axhline(rail_lo, color="#38BDF8", lw=1.15, ls=(0, (4, 2.2)), zorder=3)
    from lookup_capsule import spread_ys

    prices = [float(v) for _n, v, _c in rows]
    gap_frac = 0.07
    try:
        fig.canvas.draw()
        bb = axz.get_window_extent()
        gap_frac = max(gap_frac, 46.0 / max(float(bb.height), 1.0))
    except Exception:
        gap_frac = 0.08
    placed = spread_ys(prices, ymin + (ymax - ymin) * 0.04, ymax - (ymax - ymin) * 0.04, gap_frac) if prices else []
    x_last = float(k - 1)
    x_pad = x_last + max(k * 0.08, 1.2)
    for i, ((lab, val, col), py) in enumerate(zip(rows, placed), start=1):
        axz.scatter([x_last], [val], s=36, c=col, edgecolors="#0F172A", linewidths=0.8, zorder=8, clip_on=False)
        x_leave = x_pad - 0.35
        mid_x = (x_leave + x_last) * 0.5
        lead = axz.plot([x_leave, mid_x, x_last], [py, py, val], color=col, lw=1.3, alpha=0.92, zorder=5, clip_on=False)
        try:
            lead[0].set_gid(f"lookup:leader:{float(val):.4f}")
        except Exception:
            pass
        axz.scatter([x_pad], [py], s=260, c=col, zorder=6, clip_on=False)
        digit = axz.text(x_pad, py, str(i), ha="center", va="center", fontproperties=_fp(8, "bold"), color="#0F172A", zorder=7, clip_on=False)
        try:
            digit.set_gid("lookup:digit")
        except Exception:
            pass
    step = max(1, k // 4)
    tick_i = list(range(0, k, step))
    if (k - 1) not in tick_i:
        tick_i.append(k - 1)
    tick_lab = [_md(work[n - k + i].get("date")) for i in tick_i]
    axz.tick_params(labelbottom=False)
    axzv.set_xticks(tick_i)
    axzv.set_xticklabels(tick_lab, fontproperties=_fp(7, "bold"))
    if z_v:
        bar_c = ["#FF5C6C" if float(z_c[i]) >= float(z_o[i]) else "#22E584" for i in range(len(z_v))]
        axzv.bar(xs, z_v, width=0.72, color=bar_c, zorder=2)
        imax = max(range(len(z_v)), key=lambda i: z_v[i])
        lots = int(round(float(z_v[imax])))
        from lookup_capsule import apply_volume_axis

        peak = float(max(z_v))
        apply_volume_axis(axzv, peak * 1.45)
        axzv.text(
            imax, peak * 1.12, f"這根＝爆大量 {lots:,}張",
            ha="center", va="bottom", fontproperties=_fp(7, "bold"),
            color="#FDE047", clip_on=True,
        )
    axzv.tick_params(labelsize=7, colors="#E2E8F0", labelleft=False, labelbottom=True)
    axzv.set_xlim(axz.get_xlim())
    axzv.set_xticks(tick_i)
    axzv.set_xticklabels(tick_lab, fontproperties=_fp(7, "bold"))
    axc.set_xlim(0, 1)
    axc.set_ylim(0, 1)
    axc.add_patch(mpatches.FancyBboxPatch(
        (0.02, 0.02), 0.96, 0.96,
        boxstyle="round,pad=0.012,rounding_size=0.02",
        facecolor="#1E293B", edgecolor="#334155", linewidth=1.0,
        transform=axc.transAxes, zorder=2,
    ))
    axc.text(0.08, 0.96, "軌道與爆量位階", ha="left", va="top", fontproperties=_fp(11, "bold"), color="#F8FAFC", transform=axc.transAxes, zorder=4)
    slot = 0.78 / max(len(rows), 1)
    for i, (lab, val, col) in enumerate(rows):
        y = 0.86 - i * slot
        shown = "今收（現價）" if lab == "今收" else lab
        pct = ""
        if "今收" not in lab and last_px:
            pct = f"  {(float(val) - last_px) / last_px * 100.0:+.1f}%"
        axc.scatter([0.10], [y], s=240, c=col, zorder=6, clip_on=False, transform=axc.transAxes)
        digit = axc.text(0.10, y, str(i + 1), ha="center", va="center", fontproperties=_fp(8, "bold"), color="#0F172A", transform=axc.transAxes, zorder=7)
        try:
            digit.set_gid("lookup:digit")
        except Exception:
            pass
        axc.text(0.20, y, shown, ha="left", va="center", fontproperties=_fp(9, "bold"), color=col, transform=axc.transAxes, zorder=5)
        axc.text(0.94, y, f"{float(val):.1f}{pct}", ha="right", va="center", fontproperties=_fp(9, "bold"), color="#F8FAFC", transform=axc.transAxes, zorder=5)


def _paint_structure_blue_baskets(fig, ov, ax1, ax2) -> None:
    """頭欄／主圖／成交量三藍籃筐：左右齊、上下縫齊（61-support-bluebox）。"""
    import matplotlib.patches as mpatches

    if getattr(fig, "_wayne_wash_cols", False):
        return

    for ax in (ax1, ax2):
        for sp in ax.spines.values():
            sp.set_visible(False)
    p1, p2 = ax1.get_position(), ax2.get_position()
    gap_ax = float(p1.y0 - p2.y1)
    if gap_ax < 0.001:
        gap_ax = 0.008
    edge_out = min(0.20, gap_ax * 100.0 * 0.12)

    def _y_box(pos):
        y0 = pos.y0 * 100.0 - edge_out
        y1 = pos.y1 * 100.0 + edge_out
        return y0, y1 - y0

    main_y0, main_h = _y_box(p1)
    vol_y0, vol_h = _y_box(p2)
    vis_gap = main_y0 - (vol_y0 + vol_h)
    if vis_gap < 0.12:
        edge_out = 0.04
        main_y0, main_h = _y_box(p1)
        vol_y0, vol_h = _y_box(p2)
        vis_gap = main_y0 - (vol_y0 + vol_h)
    main_top = main_y0 + main_h
    # 頭／主縫至少夠兩條藍線＋圓角 pad，不准上框底蓋住中框頂線
    basket_gap = max(float(vis_gap), 0.55)
    header_bot = main_top + basket_gap
    header_top = 100.0 - float(_STRUCTURE_TOP_PAD)
    min_bot = float(_STOCK_MAIN_TOP_FULLBLEED) * 100.0 + 0.15
    if header_bot < min_bot:
        header_bot = min_bot
    header_h = header_top - header_bot
    if header_h < 16:
        header_bot = header_top - 18.0
        header_h = 18.0

    def _add_box(y0: float, h: float, *, fill: bool, z: int) -> None:
        ov.add_patch(
            mpatches.FancyBboxPatch(
                (_STRUCTURE_BOX_X, y0),
                _STRUCTURE_BOX_W,
                h,
                boxstyle=_STRUCTURE_BOX_STYLE,
                facecolor="#ffffff" if fill else "none",
                edgecolor=_STRUCTURE_BOX_EC,
                linewidth=_STRUCTURE_BOX_LW,
                alpha=0.98 if fill else 1.0,
                zorder=z,
                clip_on=False,
            )
        )

    # 先清掉舊單框頭欄，改畫三籃筐
    for p in list(ov.patches):
        try:
            ec = p.get_edgecolor()
            if len(ec) >= 3 and ec[2] > 0.75 and ec[0] < 0.75:
                p.remove()
        except Exception:
            pass
    _add_box(header_bot, header_h, fill=True, z=1)
    _add_box(main_y0, main_h, fill=False, z=15)
    _add_box(vol_y0, vol_h, fill=False, z=15)
    # 上籃筐頂線加一筆實線保險：FancyBbox 圓角＋JPEG 常把最上緣吃掉
    top_y = float(header_bot + header_h)
    inset = 0.55  # 避開圓角，只補中段橫線
    ov.plot(
        [_STRUCTURE_BOX_X + inset, _STRUCTURE_BOX_X + _STRUCTURE_BOX_W - inset],
        [top_y, top_y],
        color=_STRUCTURE_BOX_EC,
        linewidth=_STRUCTURE_BOX_LW,
        solid_capstyle="butt",
        zorder=16,
        clip_on=False,
    )


def _paint_industry_chips(
    ax,
    plate: Dict[str, str],
    *,
    x: float,
    y: float,
    align: str = "left",
    size: int = 15,
) -> float:
    """畫產業／龍頭晶片。align=right 時 x＝右緣（往左排），避免跟股價互壓。"""
    industry = str(plate.get("industry") or "").strip()
    leader = str(plate.get("leader") or "").strip() == "龍頭"
    bits: List[Tuple[str, str, str, str]] = []
    if industry:
        bits.append((industry, "#eef3f8", "#607d8b", "#37474f"))
    if leader:
        bits.append(("龍頭", "#ef6c00", "#e65100", "#ffffff"))
    if not bits:
        return float(x)
    sz = int(size or 15)
    if str(align or "left") != "right":
        cx = float(x)
        for text, fc, ec, tc in bits:
            cx = _draw_chip(ax, cx, y, text, fc=fc, ec=ec, tc=tc, size=sz)
        return cx
    # 右對齊：先量寬再從右往左畫，最後仍左→右貼上
    widths = [_ow(f" {t} ", sz) + 1.15 for t, *_ in bits]
    total = sum(widths)
    cx = float(x) - total
    for (text, fc, ec, tc), _w in zip(bits, widths):
        cx = _draw_chip(ax, cx, y, text, fc=fc, ec=ec, tc=tc, size=sz)
    return float(x)


def _paint_nameplate(
    ax,
    plate: Dict[str, str],
    *,
    x: float = _HEADER_X,
    y: float = 96.70,
    industry_x: Optional[float] = None,
    skip_industry: bool = False,
    title_size: int = 28,
    industry_size: Optional[int] = None,
) -> None:
    sid = str(plate.get("sid") or "").strip()
    name = str(plate.get("name") or "").strip()
    title = f"{sid} {name}".strip() or "官方日K"
    if sid:
        title = title.replace(f"{sid}.{sid}.", f"{sid}.")
        title = title.replace(f"{sid} {sid}", sid)
        if title.startswith(sid + " " + sid):
            title = title[len(sid) + 1:]
    size = int(title_size or 28)
    ax.text(
        x,
        y,
        title,
        color=_TEXT,
        fontproperties=_fp(size, "bold"),
        va="center",
        ha="left",
        zorder=22,
    )
    if skip_industry:
        return
    # industry_x：橫式介紹帶把產業／龍頭標往右挪，不貼股名
    # gap＝182624 的 1/3；大字號 _ow 補償一併收，視覺空白約留三分之一（仍不准壓股名）
    gap = (4.10 if size >= 28 else (2.80 if size <= 24 else 3.40)) / 3.0
    title_w = _ow(title, size) * (1.12 if size >= 28 else 1.10)
    after_title = float(x) + title_w + gap
    if industry_x is None:
        cx = after_title
    else:
        cx = max(float(industry_x), after_title + 0.8)
    ind_sz = int(industry_size) if industry_size is not None else (12 if size <= 24 else 15)
    _paint_industry_chips(ax, plate, x=cx, y=y, align="left", size=ind_sz)


def _paint_spot(
    ax,
    quote: Dict[str, Any],
    *,
    x: float = _SPOT_X,
    y: float = _SPOT_Y,
    align: str = "right",
    compact: bool = False,
    move_dy: Optional[float] = None,
    bare: bool = False,
    stamp: str = "",
    stamp_dy: Optional[float] = None,
    price_size: Optional[int] = None,
    move_size: Optional[int] = None,
    stamp_size: Optional[int] = None,
    lab_size: Optional[int] = None,
) -> None:
    """今K／現價／漲跌。預設置於縮圖外框左側空白，右對齊，不擋縮圖、不壓左上頭牌。

    bare=True：舊附圖「＋」大價（結構圖橫式已改走介紹圖今K列，不再用）。
    stamp：第三行查詢戳（右對齊、與較昨日等距）。
    """
    close = quote.get("close")
    if close is None:
        return
    from wayne_navigator import (
        LOOKUP_QUOTE_FLAT,
        _draw_mini_candle,
        quote_limit_chip_colors,
        quote_limit_side,
        quote_move_ink,
    )

    prev = quote.get("prev")

    color = quote_move_ink(
        quote.get("change"),
        close=close,
        prev=prev,
        pct=quote.get("pct"),
        up=_UP,
        down=_DN,
        flat=LOOKUP_QUOTE_FLAT,
    )
    chip = quote_limit_chip_colors(quote_limit_side(close, prev, quote.get("pct")))
    label = str(quote.get("label") or "收盤")
    px = _px_quote(close)
    o, hi, lo = quote.get("open"), quote.get("high"), quote.get("low")
    try:
        ohlc_ok = all(float(v) > 0 for v in (o, hi, lo, close))
    except (TypeError, ValueError):
        ohlc_ok = False
    try:
        from tg_layout import format_move_plain

        move = format_move_plain(quote.get("change"), quote.get("pct"))
    except Exception:
        move = ""
    px_kw = {}
    px_color = color
    if chip:
        bg, fg = chip
        px_color = fg
        px_kw = dict(bbox=dict(boxstyle="square,pad=0.18", facecolor=bg, edgecolor="none"))
    # 時段標：收盤／盤中／現價 一律逐字拉開；字黏字＝沒做完
    session_labs = {"收盤", "盤中", "現價"}
    _lab_size = int(lab_size) if lab_size is not None else int(_STRUCTURE_SPOT_LAB_FS)
    _stamp_size = int(stamp_size) if stamp_size is not None else int(_STRUCTURE_SPOT_STAMP_FS)
    # overlay 單位：二字標至少空出約半個字寬，一眼不黏
    char_gap = 1.2
    stamp_s = " ".join(str(stamp or "").split())
    row_gap = float(_STRUCTURE_SPOT_ROW_GAP)

    def _paint_stamp_row(base_y: float, move_row_dy: float) -> None:
        if not stamp_s:
            return
        dy3 = float(stamp_dy) if stamp_dy is not None else (move_row_dy + row_gap)
        ax.text(
            float(x),
            float(base_y) - dy3,
            stamp_s,
            color="#455a64",
            fontproperties=_fp(_stamp_size, "bold"),
            va="center",
            ha="right",
            zorder=22,
            clip_on=False,
        )

    if bare:
        # 舊附圖 62／12-v4：價左紅色「＋」（不是迷你K、不寫今K／收盤）
        _price_size = int(price_size) if price_size is not None else 42
        _move_size = int(move_size) if move_size is not None else 22
        plus_size = 36
        gap_plus = 1.55
        price_w = _ow(px, _price_size) * 1.38 + (1.05 if px_kw else 0.25)
        ax.text(
            float(x), y, px, color=px_color, fontproperties=_fp(_price_size, "bold"),
            va="center", ha="right", zorder=22, **px_kw,
        )
        ax.text(
            float(x) - price_w - gap_plus, y, "+", color=color,
            fontproperties=_fp(plus_size, "bold"), va="center", ha="right",
            zorder=22, clip_on=False,
        )
        move_row_dy = float(move_dy) if move_dy is not None else row_gap
        if move and move != "—":
            ax.text(
                float(x), y - move_row_dy, "較昨日　" + move, color=color,
                fontproperties=_fp(_move_size, "bold"), va="center", ha="right", zorder=22,
            )
        else:
            move_row_dy = 0.0
        _paint_stamp_row(y, move_row_dy if move_row_dy else row_gap)
        return
    if compact:
        _paint_spaced_cjk(
            ax, x, 90, "今K", color="#546e7a", size=9, ha="left", char_gap=0.55,
        )
        if ohlc_ok:
            _draw_mini_candle(
                ax, x + 1.0, 58, 8.0, 26,
                float(o), float(hi), float(lo), float(close), prev,
            )
        lab_w = (
            _paint_spaced_cjk(
                ax, x, 42, label, color="#546e7a", size=10, ha="left", char_gap=char_gap,
            )
            if label in session_labs
            else (_ow(label, 10) or 0.0)
        )
        if label not in session_labs:
            ax.text(
                x, 42, label, color="#546e7a", fontproperties=_fp(10, "bold"),
                va="center", ha="left", zorder=22,
            )
        ax.text(
            x + lab_w + 1.35, 42, px, color=px_color,
            fontproperties=_fp(18, "bold"), va="center", ha="left", zorder=22,
            **px_kw,
        )
        if move and move != "—":
            ax.text(
                x, 16, "較昨日　" + move, color=color,
                fontproperties=_fp(10, "bold"), va="center", ha="left", zorder=22,
            )
        return
    # 右對齊：今K｜迷你K｜【收盤／盤中置中】｜股價（對齊介紹圖紅框）
    # 二字標水平置中於「迷你K右緣」與「股價左緣」之間，不准黏某一邊
    # 迷你K 只畫 quote 真開高低收；缺真數就不畫（不准造假 OHLC）
    _price_size = int(price_size) if price_size is not None else 22
    _move_size = int(move_size) if move_size is not None else 12
    if str(align or "right") == "right":
        # 介紹圖紅框：緊湊右對齊，不准今K／收盤拉太開
        side_pad = 1.05 if _price_size >= 22 else 1.65
        gap_candle_jink = 0.85 if _price_size >= 22 else 1.25
        # 迷你K 高度跟大字價對齊，不准縮成怪縮圖；柱體比＝真開高低收
        cw = 1.70 if _price_size >= 22 else 1.85
        ch = max(3.6, float(_price_size) * 0.17)
        lab_w = (
            _spaced_cjk_width(label, _lab_size, char_gap=char_gap)
            if label in session_labs
            else _ow(label, _lab_size)
        )
        # _ow 低估粗體數字；再乘係數＋晶片膨脹，價左緣才對得上肉眼
        price_w = _ow(px, _price_size) * 1.42 + (1.05 if px_kw else 0.25)
        price_left = float(x) - price_w
        # 槽寬＝標寬＋兩側對稱 pad；迷你K 右緣＝槽左
        slot_w = lab_w + 2.0 * side_pad
        candle_right = price_left - slot_w
        mid = (candle_right + price_left) * 0.5
        ax.text(
            float(x), y, px, color=px_color, fontproperties=_fp(_price_size, "bold"),
            va="center", ha="right", zorder=22, **px_kw,
        )
        if label in session_labs:
            _paint_spaced_cjk(
                ax, mid, y, label, color="#546e7a", size=_lab_size,
                ha="center", char_gap=char_gap,
            )
        else:
            ax.text(
                mid, y, label, color="#546e7a", fontproperties=_fp(_lab_size, "bold"),
                va="center", ha="center", zorder=22,
            )
        cursor = candle_right
        if ohlc_ok:
            _draw_mini_candle(
                ax, cursor - cw, y - ch * 0.5, cw, ch,
                float(o), float(hi), float(lo), float(close), prev,
            )
            cursor -= cw + gap_candle_jink
        _paint_spaced_cjk(
            ax, cursor, y, "今K", color="#546e7a", size=10, ha="right", char_gap=0.55,
        )
        move_row_dy = (
            float(move_dy)
            if move_dy is not None
            else row_gap
        )
        if move and move != "—":
            ax.text(
                x, y - move_row_dy, "較昨日　" + move, color=color,
                fontproperties=_fp(_move_size, "bold"), va="center", ha="right", zorder=22,
            )
        else:
            move_row_dy = 0.0
        _paint_stamp_row(y, move_row_dy if move_row_dy else row_gap)
        return
    # 左對齊備援：今K｜迷你K｜【標置中】｜股價
    gap_jink_candle = 1.25
    side_pad = 1.35
    cw, ch = 1.9, 4.0
    lab_w = (
        _spaced_cjk_width(label, _lab_size, char_gap=char_gap)
        if label in session_labs
        else _ow(label, _lab_size)
    )
    cursor = float(x)
    cursor += _paint_spaced_cjk(
        ax, cursor, y, "今K", color="#546e7a", size=10, ha="left", char_gap=0.55,
    ) + gap_jink_candle
    candle_left = cursor
    if ohlc_ok:
        _draw_mini_candle(
            ax, cursor, y - ch * 0.5, cw, ch,
            float(o), float(hi), float(lo), float(close), prev,
        )
        cursor += cw
    candle_right = cursor
    slot_w = lab_w + 2.0 * side_pad
    mid = candle_right + slot_w * 0.5
    if label in session_labs:
        _paint_spaced_cjk(
            ax, mid, y, label, color="#546e7a", size=_lab_size,
            ha="center", char_gap=char_gap,
        )
    else:
        ax.text(
            mid, y, label, color="#546e7a", fontproperties=_fp(_lab_size, "bold"),
            va="center", ha="center", zorder=22,
        )
    price_x = candle_right + slot_w
    ax.text(
        price_x, y, px, color=px_color, fontproperties=_fp(_price_size, "bold"),
        va="center", ha="left", zorder=22, **px_kw,
    )
    move_row_dy = (
        float(move_dy)
        if move_dy is not None
        else (4.45 if px_kw else 3.95)
    )
    if move and move != "—":
        ax.text(
            x, y - move_row_dy, "較昨日　" + move, color=color,
            fontproperties=_fp(_move_size, "bold"), va="center", ha="left", zorder=22,
        )
    else:
        move_row_dy = 0.0
    if stamp_s:
        dy3 = float(stamp_dy) if stamp_dy is not None else (
            (move_row_dy if move_row_dy else row_gap) + row_gap
        )
        ax.text(
            float(x),
            float(y) - dy3,
            stamp_s,
            color="#455a64",
            fontproperties=_fp(14, "bold"),
            va="center",
            ha="left",
            zorder=22,
            clip_on=False,
        )


def _structure_face_rows(
    bars: Sequence[Dict[str, Any]],
    *,
    sid: str = "",
    card: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """結構圖臉柱：官方窗＋決策卡今天臉（與圖一／二／大量區同源）。不准造假柱。"""
    rows = list(bars or [])
    if isinstance(card, dict) and card:
        try:
            from live_quote import overlay_live_face_from_card

            if card.get("is_live"):
                rows = list(
                    overlay_live_face_from_card(rows, card, stock_id=str(sid or ""))
                    or rows
                )
        except Exception:
            pass
        try:
            from vol_zone_chart import align_vol_zone_caption_face

            face, rows2, meta = align_vol_zone_caption_face(
                rows[-1] if rows else None, rows, card
            )
            if meta.get("aligned") and rows2 and face:
                rows = list(rows2)
        except Exception:
            pass
    # 盤中疊臉後歷史列常帶 is_live=nan；只留明確 True，其餘 False（避免 bool(nan) 誤殺近窗）
    cleaned: List[Dict[str, Any]] = []
    for r in rows:
        rr = dict(r)
        live = rr.get("is_live")
        rr["is_live"] = live is True or type(live).__name__ == "bool_" and bool(live)
        cleaned.append(rr)
    return cleaned


def apply_force_vol_zone(
    info: Dict[str, Any],
    work: Sequence[Dict[str, Any]],
    force_vol_zone: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """次級四浪同一路上大量區：覆寫結構圖 spike 日／高低／量，敘述跟路徑走。

    force_vol_zone 欄位對齊 pick_path_vol_zone：date／high／low／volume／path／zone_role。
    沒給就原樣回傳。不是買訊。
    """
    if not isinstance(info, dict) or not force_vol_zone:
        return info
    z = dict(force_vol_zone)
    try:
        hi = float(z.get("high") or 0)
        lo = float(z.get("low") or 0)
    except (TypeError, ValueError):
        return info
    if hi <= 0 or lo <= 0 or hi < lo:
        return info
    d = str(z.get("date") or "").replace("-", "")[:8]
    if not d:
        return info
    try:
        vol = float(z.get("volume") or 0)
    except (TypeError, ValueError):
        vol = 0.0
    path = str(z.get("path") or "").strip().lower()
    role = str(z.get("zone_role") or "").strip().lower()
    if role == "downward" or path == "decline":
        band_lab = "下降路撐壓區" if role != "inside" else "撐壓區（現價落區內）"
        src_lab = "撐壓來源日"
        short_lab = "撐壓來源"
    elif role == "forward" or path == "rebound":
        band_lab = "前方大量壓力區" if role != "inside" else "大量區（現價落區內）"
        src_lab = "壓力來源日"
        short_lab = "壓力來源"
    else:
        band_lab = "路上大量區"
        src_lab = "壓力來源日"
        short_lab = "壓力來源"
    rows = list(work or [])
    spike_i = 0
    for i, r in enumerate(rows):
        if str(r.get("date") or "").replace("-", "")[:8] == d:
            spike_i = i
            break
    spike_bar = _bar_ohlc(rows[spike_i]) if 0 <= spike_i < len(rows) else {}
    if vol <= 0 and spike_bar:
        try:
            vol = float(spike_bar.get("volume") or 0)
        except (TypeError, ValueError):
            vol = 0.0
    st = dict(info.get("struct") or {})
    st["spike_date"] = d
    st["spike_high"] = hi
    st["spike_low"] = lo
    st["spike_vol"] = vol
    st["spike_volume"] = vol
    st["force_path"] = path or role
    st["force_band_label"] = band_lab
    st["force_source_day_label"] = src_lab
    st["force_source_short"] = short_lab
    info["struct"] = st
    info["spike_i"] = int(spike_i)
    info["spike_bar"] = spike_bar
    info["force_vol_zone"] = True
    info["vol_band_label"] = band_lab
    info["vol_source_day_label"] = src_lab
    info["vol_source_short"] = short_lab
    # 覆寫後重算破撐／過壓旗（跟 analyze_structure 同口徑）
    try:
        closes = [float(r.get("close") or 0) for r in rows]
        lows = [float(r.get("low") or 0) for r in rows]
        last = closes[-1] if closes else 0.0
        broke = False
        reclaim = False
        saw_over = False
        for i in range(spike_i + 1, len(rows)):
            if lo and lows[i] < lo:
                broke = True
            if broke and closes[i] >= lo:
                reclaim = True
            if hi and closes[i] >= hi:
                saw_over = True
        info["wash"] = bool(broke and reclaim and last >= lo)
        info["under_support"] = bool(lo and last < lo)
        info["over_press"] = bool(hi and last >= hi)
        info["distribution"] = bool(saw_over and last < lo and not info["wash"])
    except Exception:
        pass
    notes = list(info.get("notes") or [])
    patched: List[str] = []
    for n in notes:
        s = str(n or "")
        if "爆大量那一天" in s or "量先價行：爆大量" in s:
            patched.append(
                f"官方日K（不是15分）路上大量區：{src_lab} {_ymd_full(d) or d} "
                f"開 {_px_quote(spike_bar.get('open'))} 高 {_px_quote(hi)} 當壓、"
                f"低 {_px_quote(lo)} 當撐、收 {_px_quote(spike_bar.get('close'))} "
                f"量 {_vol(vol)}；與次級四浪同一來源日。"
            )
        else:
            patched.append(s)
    if patched:
        info["notes"] = patched
    return info


def _structure_render_memo_key(
    rows: Sequence[Dict[str, Any]],
    work: Sequence[Dict[str, Any]],
    info: Dict[str, Any],
    *,
    sid: str = "",
    quote: Optional[Dict[str, Any]] = None,
    figsize: Optional[Tuple[float, float]] = None,
    dpi: Optional[int] = None,
    card: Optional[Dict[str, Any]] = None,
) -> Tuple[Any, ...]:
    """結構圖 memo 鍵（paint 內外共用）。現價／量／時段進鍵，變了必 miss。"""
    n = len(work)
    last_bar0 = info.get("last_bar") or _bar_ohlc(work[-1] if work else {})
    last_d = str(last_bar0.get("date") or "")[:8]
    last_c0 = float(last_bar0.get("close") or 0)
    try:
        last_v0 = float(last_bar0.get("volume") or 0)
    except (TypeError, ValueError):
        last_v0 = 0.0
    fig_w, fig_h = (float(figsize[0]), float(figsize[1])) if figsize else (18.6, 10.8)
    portrait = fig_h / max(fig_w, 0.01) >= 1.15
    fullbleed = not portrait
    use_dpi = int(dpi or BIAOKE_CHART_DPI)
    _q0 = dict(quote or {})
    try:
        _q_close = float(_q0.get("close") or 0)
    except (TypeError, ValueError):
        _q_close = 0.0
    try:
        _q_prev = float(_q0.get("prev") or _q0.get("prev_close") or 0)
    except (TypeError, ValueError):
        _q_prev = 0.0
    try:
        from sync_struct_vol_notes import notes_fingerprint as _sv_notes_fp

        _sv_fp = _sv_notes_fp(card if isinstance(card, dict) else None)
    except Exception:
        _sv_fp = ("sync-struct-vol-v1", 0, ())
    return (
        "biaoke_struct",
        str(sid or ""),
        last_d,
        round(last_c0, 4),
        # 縮圖末日量進鍵：盤中量變也要重畫（與圖一二同步）
        round(last_v0, 0),
        # 表頭現價／昨收進鍵：盤中決策卡價變不准互蓋舊圖
        round(_q_close, 4),
        round(_q_prev, 4),
        int(n),
        int(len(rows)),
        int(use_dpi),
        round(fig_w, 3),
        round(fig_h, 3),
        # v78j＋live-face：右軸跟決策卡；縮圖末日 K／量疊盤中真報價
        "hdr-band-v78j-axis-card-live-face-night" if fullbleed else "hdr-wrap3-vol-min",
        # 止穩／外資觀察標進鍵：命中與否不准互蓋舊圖
        "stabilize-v2-fs-observe-stack",
        # rolling-v1：固定窗滾動（新日進／最左出）進鍵，不准互蓋舊長窗圖
        "struct-roll-v1",
        # quiet-rails-v1：個股軌道標幾何化（名＋價），禁像素掃；不准互蓋舊像素掃圖
        "struct-quiet-rails-v1",
        "ink-paint-v65-volsave238-levelcard21",
        # next-deep-v1：破撐下一層深窗串聯；不准互蓋無灰帶舊圖
        "next-deep-v1",
        int(_BARS),
        str((work[0].get("date") if work else "") or "")[:8],
        # 時段標（收盤／盤中）進鍵，不准互蓋快取
        str(_q0.get("label") or ""),
        int(bool(_q0.get("is_live"))),
        round(float((info.get("struct") or {}).get("spike_high") or 0), 2),
        round(float((info.get("struct") or {}).get("spike_vol") or 0), 0),
        # 下一層高低進鍵：有／無灰帶不准互蓋
        round(
            float(
                ((info.get("next_support") or {}).get("layer") or {}).get("low") or 0
            ),
            2,
        ),
        round(
            float(
                ((info.get("next_support") or {}).get("layer") or {}).get("high") or 0
            ),
            2,
        ),
        # 次級四浪強制路上大量區進鍵：有／無／不同日高低不准互蓋
        str((info.get("struct") or {}).get("spike_date") or "")[:8],
        round(float((info.get("struct") or {}).get("spike_low") or 0), 2),
        int(bool(info.get("force_vol_zone"))),
        str(info.get("vol_source_day_label") or ""),
        # SYNC-STRUCT-VOL 圖註開關／他位進鍵，不准互蓋
        _sv_fp,
    )


def try_biaoke_structure_memo(
    bars: Sequence[Dict[str, Any]],
    save_path: str,
    *,
    sid: str = "",
    quote: Optional[Dict[str, Any]] = None,
    figsize: Optional[Tuple[float, float]] = None,
    dpi: Optional[int] = None,
    card: Optional[Dict[str, Any]] = None,
) -> str:
    """暖路徑：同指紋結構圖短 TTL 命中就複製，不進 paint／Agg 鎖。

    miss 回 "" → 呼叫端再 submit_mpl_paint。盤中現價／量指紋變了會 miss。
    """
    if not save_path:
        return ""
    rows = _structure_face_rows(bars, sid=sid, card=card)
    if len(rows) < 8:
        return ""
    work = structure_visible_bars(rows)
    if len(work) < 8:
        return ""
    info = analyze_structure(work)
    if sid:
        try:
            from biaoke_next_support import (
                attach_next_support,
                merge_face_onto_history,
                next_layer_history_bars,
            )

            attach_next_support(
                info,
                sid=str(sid),
                bars=merge_face_onto_history(
                    next_layer_history_bars(rows),
                    work,
                ),
            )
        except Exception:
            pass
    memo_key = _structure_render_memo_key(
        rows,
        work,
        info,
        sid=sid,
        quote=quote,
        figsize=figsize,
        dpi=dpi,
        card=card if isinstance(card, dict) else None,
    )
    from wayne_navigator import _lookup_render_memo_get

    return _lookup_render_memo_get(memo_key, save_path) or ""


@_mpl_serial
def render_biaoke_structure_png(
    bars: Sequence[Dict[str, Any]],
    save_path: str,
    *,
    sid: str = "",
    name: str = "",
    glance: Optional[Dict[str, str]] = None,
    plate: Optional[Dict[str, str]] = None,
    quote: Optional[Dict[str, Any]] = None,
    db_path: str = "",
    figsize: Optional[Tuple[float, float]] = None,
    dpi: Optional[int] = None,
    press_band: Optional[Tuple[float, float]] = None,
    card: Optional[Dict[str, Any]] = None,
    live_quote: Optional[Dict[str, Any]] = None,
    force_vol_zone: Optional[Dict[str, Any]] = None,
) -> str:
    rows = _structure_face_rows(bars, sid=sid, card=card)
    if len(rows) < 8 or not save_path:
        return ""
    # 固定窗滾動：只畫近 _BARS 根；新交易日進則最左日出（不准越畫越擠）
    work = structure_visible_bars(rows)
    info = analyze_structure(work)
    # 次級四浪 pair：強制同一路上大量區日／高低（反彈壓或下降撐壓）
    if force_vol_zone:
        apply_force_vol_zone(info, work, force_vol_zone)
        # 強制路上區時不准再掛「下一層」舊爆大量灰帶（11/18 等），
        # 否則話筒兩張看起來壓力區又不一樣。查股預設結構圖仍走下一層。
        info["next_support"] = {}
        info["next_support_chart"] = {}
    # 查股／飆大出圖帶明確 sid：原文目標檔別隔離（聯亞／奇鋐…）
    # 下一層用長窗歷史（深窗串聯）；可視 work 只負責畫 K，不准裁掉次大量源
    if sid and not force_vol_zone:
        try:
            from biaoke_next_support import (
                attach_next_support,
                merge_face_onto_history,
                next_layer_history_bars,
            )

            _hist = merge_face_onto_history(
                next_layer_history_bars(rows),
                work,
            )
            attach_next_support(info, sid=str(sid), bars=_hist)
        except Exception:
            logger.debug("結構圖下一撐 sid 掛載略過", exc_info=True)
    n = len(work)
    highs = info.get("highs") or [float(r.get("high") or 0) for r in work]
    lows = info.get("lows") or [float(r.get("low") or 0) for r in work]
    closes = info.get("closes") or [float(r.get("close") or 0) for r in work]
    opens = [float(r.get("open") or r.get("close") or 0) for r in work]
    vols = info.get("vols") or [float(r.get("volume") or 0) for r in work]
    memo_key = _structure_render_memo_key(
        rows,
        work,
        info,
        sid=sid,
        quote=quote,
        figsize=figsize,
        dpi=dpi,
        card=card if isinstance(card, dict) else None,
    )
    from wayne_navigator import _lookup_render_memo_get, _lookup_render_memo_put

    hit = _lookup_render_memo_get(memo_key, save_path)
    if hit:
        return hit
    fig_w, fig_h = (float(figsize[0]), float(figsize[1])) if figsize else (18.6, 10.8)
    portrait = fig_h / max(fig_w, 0.01) >= 1.15
    fullbleed = not portrait
    use_dpi = int(dpi or BIAOKE_CHART_DPI)
    last_bar0 = info.get("last_bar") or _bar_ohlc(work[-1])
    last_d = str(last_bar0.get("date") or "")[:8]
    xs = list(range(n))
    span = max(max(highs) - min(lows), 1.0)
    proj = info.get("project") or {}
    tgt = float(proj.get("target") or 0)
    y_top = max(highs) + span * 0.13
    y_bot = min(lows) - span * 0.09
    ymin = min(lows) - span * 0.18
    ymax = max(highs) + span * 0.24
    if tgt:
        ymin = min(ymin, tgt - span * 0.06)
        ymax = max(ymax, tgt + span * 0.10)
    for yf in (proj.get("down_fut"), proj.get("up_fut")):
        if yf:
            ymin = min(ymin, float(yf) - span * 0.04)
            ymax = max(ymax, float(yf) + span * 0.04)
    # 原文目標／下一層：近才吃 ylim；太遠不硬拉。出圖用複本，不准覆寫圖說用 next_support
    _next_chart: Dict[str, Any] = {}
    try:
        from biaoke_next_support import (
            chart_next_pack_for_ylim,
            next_layer_fits_face_ylim,
        )

        _face_y0, _face_y1 = float(ymin), float(ymax)
        _next_chart = chart_next_pack_for_ylim(
            dict(info.get("next_support") or {}), _face_y0, _face_y1
        )
        info["next_support_chart"] = _next_chart
        layer = dict(_next_chart.get("layer") or {})
        for key in ("low", "high"):
            try:
                yf = float(layer.get(key) or 0)
            except (TypeError, ValueError):
                yf = 0.0
            if yf > 0:
                ymax = max(ymax, yf + span * 0.05)
                ymin = min(ymin, yf - span * 0.05)
        for row in list(_next_chart.get("written") or []):
            try:
                yv = float(row.get("price") or 0)
            except (TypeError, ValueError):
                yv = 0.0
            if yv > 0 and next_layer_fits_face_ylim(_face_y0, _face_y1, yv, yv):
                ymin = min(ymin, yv - span * 0.05)
                ymax = max(ymax, yv + span * 0.05)
        prim = _next_chart.get("primary") or {}
        try:
            yv = float(prim.get("price") or 0)
        except (TypeError, ValueError):
            yv = 0.0
        if yv > 0:
            ymin = min(ymin, yv - span * 0.05)
            ymax = max(ymax, yv + span * 0.05)
    except Exception:
        _next_chart = dict(info.get("next_support") or {})
        info["next_support_chart"] = _next_chart
    ymax = max(ymax, y_top + span * 0.07)
    ymin = min(ymin, y_bot - span * 0.07)
    # press_band 參數保留相容；使用者定案不畫 next-press 帶（只留大量壓／撐）
    _ = press_band
    os.makedirs(os.path.dirname(save_path) or ".", exist_ok=True)

    fig, (ax1, ax2) = plt.subplots(
        2,
        1,
        figsize=(fig_w, fig_h),
        dpi=use_dpi,
        sharex=True,
        gridspec_kw=dict(
            height_ratios=(5.55, 1.40) if fullbleed else (5.45, 1.45),
            hspace=0.028 if fullbleed else 0.048,
        ),
        facecolor=_BG,
    )
    ax1.set_facecolor(_PANEL)
    ax2.set_facecolor(_PANEL)
    _style_frame(ax1)
    _style_frame(ax2)
    ax1.set_ylim(ymin, ymax)
    x_gutter = n + _FUTURE + 0.85
    # 先留軌末端右側的標籤欄；後面依最長「最可能」再加寬
    # 78：收今收四周空檔 → 主圖 K 往右拉寬（只改排版，不准造假 OHLC／量）
    x_right = n + _FUTURE + float(_STRUCTURE_X_RIGHT_PAD)
    ax1.set_xlim(-0.55, x_right)
    # 已刪「演化區」膚色直式底（paint_forecast_span）；右溝空白仍留放標籤
    st = info.get("struct") or {}
    spike_hi = float(st.get("spike_high") or 0)
    spike_lo = float(st.get("spike_low") or 0)
    spike_i = int(info.get("spike_i") or 0)
    spike_date = str(st.get("spike_date") or "")
    last_bar = info.get("last_bar") or _bar_ohlc(work[-1])
    prev_bar = _bar_ohlc(work[-2]) if len(work) >= 2 else {}
    spike_bar = info.get("spike_bar") or {}
    plate = dict(plate or stock_nameplate(sid, name, db_path))
    if not plate.get("sid"):
        plate["sid"] = sid
    if not plate.get("name"):
        plate["name"] = name
    quote = dict(
        quote
        or _spot_quote(
            sid, last_bar, prev_bar, db_path, card=card, live_quote=live_quote
        )
    )
    halt_flags = [_bar_is_halt(work[i]) for i in range(n)]
    # 主大量區桃色帶（與第 4 張 _FILL 同色／α；v2d 加深）；次層淺灰另畫
    if spike_hi > 0 and spike_lo > 0 and spike_hi >= spike_lo:
        try:
            from vol_zone_chart import _FILL as _VZ_FILL
            from vol_zone_chart import _FILL_ALPHA as _VZ_FILL_A

            if fullbleed:
                _band_c, _band_a = "#FB7185", 0.22
            else:
                _band_c = str(_VZ_FILL)
                _band_a = float(_VZ_FILL_A)
        except Exception:
            _band_c, _band_a = "#ffb74d", 0.62
        try:
            ax1.axhspan(
                float(spike_lo),
                float(spike_hi),
                color=_band_c,
                alpha=_band_a,
                zorder=0,
            )
        except Exception:
            pass
    # 日 K＝查股共用 paint（與大量撐壓／導航同一套紅綠、柱寬、線寬）
    candle_up = paint_lookup_ohlc_candles(
        ax1,
        xs,
        opens,
        highs,
        lows,
        closes,
        halt=halt_flags,
        spike_i=spike_i,
        span=span,
        z=3,
    )
    candle_up = [bool(x) for x in candle_up]
    cols = [_HALT if halt_flags[i] else (_UP if candle_up[i] else _DN) for i in range(n)]
    band_hi: List[Dict[str, Any]] = []
    band_lo: List[Dict[str, Any]] = []
    right_notes: List[Dict[str, Any]] = []
    x_fut = float(n - 1 + _FUTURE)
    # 標籤欄左緣：略左移＝主圖＋水平壓撐線往右吃空檔
    label_col_left = (
        float(n - 1) + max(float(_FUTURE) * 0.70, 5.9) + float(_STRUCTURE_LABEL_COL_EXTRA)
    )
    hline_xmax = float(label_col_left) - 0.9
    # 2026-10-29 鎖臉：主大量區只留桃色帶（上方 axhspan），不畫壓／撐水平線；角標仍留。
    # 2026-11-06：破撐／過壓角標加已破／已過（與大量區專圖同一口吻；主區仍不換）
    _ns0 = dict(info.get("next_support") or {})
    _main_broke = bool(_ns0.get("broke") or info.get("under_support"))
    _main_over = bool(_ns0.get("over"))
    if spike_hi:
        _press_lab = f"壓 {_px_quote(spike_hi)}"
        if _main_over:
            _press_lab = f"{_press_lab}已過"
        right_notes.append(
            {
                "x": float(label_col_left) - 0.6,
                "y": spike_hi,
                "text": _press_lab,
                "color": _PRESS,
                "size": _STRUCTURE_TAG_SIZE,
            }
        )
    if spike_lo:
        _hold_lab = f"撐 {_px_quote(spike_lo)}"
        if _main_broke:
            _hold_lab = f"{_hold_lab}已破"
        right_notes.append(
            {
                "x": float(label_col_left) - 0.6,
                "y": spike_lo,
                "text": _hold_lab,
                "color": _HOLD,
                "size": _STRUCTURE_TAG_SIZE,
            }
        )
    # 原文目標先入 right_notes；下一層壓／撐改在軌道標之後畫（避 1605 與平行撐互壓）
    try:
        from biaoke_next_support import paint_written_and_next_levels as _paint_written_only

        _paint_written_only(
            ax1,
            sid=str(sid or ""),
            next_pack={
                **dict(info.get("next_support_chart") or info.get("next_support") or {}),
                "layer": {},
                "broke": False,
                "over": False,
            },
            xmin=-0.55,
            xmax=hline_xmax,
            right_notes=right_notes,
            label_x=float(label_col_left) - 0.6,
            tag_size=float(_STRUCTURE_TAG_SIZE),
            ymin=ymin,
            ymax=ymax,
            layer_labels="smart",
            written_labels="notes",
            highs=highs,
            lows=lows,
            busy_ys=(float(spike_hi or 0), float(spike_lo or 0)),
        )
        for _wn in right_notes:
            if "原文目標" in str(_wn.get("text") or ""):
                _wn["size"] = max(8.5, float(_STRUCTURE_TAG_SIZE) - 1.5)
                _wn["pad"] = max(0.12, float(_STRUCTURE_TAG_PAD) - 0.06)
    except Exception:
        logger.debug("結構圖原文目標線略過", exc_info=True)
    # 右軸：今收／現價（71 紅框必留）＋昨收；75 同列並排。
    # 數字跟左上 nameplate／高低卡／介紹同源＝決策卡 quote；K 主體仍官方柱。
    # 不准再用 last_bar 官方末日蓋掉盤中現價（上市上櫃興櫃同一規則）。
    try:
        last_c = float(quote.get("close") or 0)
    except (TypeError, ValueError):
        last_c = 0.0
    if last_c <= 0:
        try:
            last_c = float(last_bar.get("close") or 0)
        except (TypeError, ValueError):
            last_c = 0.0
    close_tag = "現價" if bool(quote.get("is_live")) else "今收"
    if last_c > 0 and not fullbleed:
        right_notes.append(
            {
                "x": float(label_col_left) - 0.6,
                "y": float(last_c),
                "text": f"{close_tag} {_px_quote(last_c)}",
                "color": "#37474f",
                "size": _STRUCTURE_TAG_SIZE,
            }
        )
    try:
        prev_c_axis = float(
            quote.get("prev")
            or quote.get("prev_close")
            or quote.get("yesterday_close")
            or prev_bar.get("close")
            or last_bar.get("yesterday_close")
            or 0
        )
    except (TypeError, ValueError):
        prev_c_axis = 0.0
    if prev_c_axis > 0 and not fullbleed:
        # 顯示 Y 錨在今收／現價列（有當日價時）；缺了才退回昨收價
        prev_y = float(last_c) if last_c > 0 else float(prev_c_axis)
        right_notes.append(
            {
                "x": float(label_col_left) - 0.6,
                "y": prev_y,
                "text": f"昨收 {_px_quote(prev_c_axis)}",
                "color": "#546e7a",
                "size": _STRUCTURE_TAG_SIZE,
            }
        )
    # 爆大量日豎虛線：末日近窗不畫在價圖（尾端虛線＋昨收標易被看成當日價）；量圖仍黃匡
    if 0 <= spike_i < n and int(spike_i) < int(n) - 6:
        ax1.axvline(spike_i, color="#90a4ae", linewidth=1.05, linestyle="--", zorder=2)
    down_pts = info.get("down_pts")
    up_pts = info.get("up_pts")
    channel = dict(info.get("channel") or {})
    five: Dict[str, Any] = {}
    if down_pts and len(rows) >= n + 8:
        off0 = len(rows) - n
        five = infer_impulse_five(rows, peak_i=off0 + int(down_pts[0][0]))
        mapped = _map_five_support(work, rows, five)
        if mapped:
            up_pts = mapped
    # 有通道時以通道為準重算（含完整 bars 窗），避免 work 窗與全列不一致
    if not channel:
        channel = infer_parallel_channel(work) or {}
    # v8 建議：紫虛線往右延伸到接近桃色帶右緣／主圖右緣（留邊距、不壓軸刻度）
    # 標籤仍走 rail_tx 釘在線旁，不跟線末端綁死
    rail_label_x = min(
        float(label_col_left) - 2.8,
        float(n - 1) + max(float(_FUTURE) * 0.62, 4.0),
    )
    rail_label_x = max(float(n - 1) + 2.5, float(rail_label_x))
    rail_end = min(float(hline_xmax) + 0.15, float(label_col_left) - 0.25)
    rail_end = max(float(rail_label_x) + 1.5, float(rail_end))
    # 通道與單軌二擇一畫：有合格通道就畫平行雙線；單軌只在沒通道時畫，避免雙套互壓
    if channel.get("kind"):
        _paint_parallel_channel(
            ax1,
            channel,
            seam=float(n - 1),
            x_lo=0.0,
            x_hi=float(rail_end),
            y_lo=ymin,
            y_hi=ymax,
            n=n,
        )
        # 軌道標＝大量區同一套：bbox 中心壓可見軌，不准右緣 annotate／灰虛線箭頭
        try:
            import numpy as _np_ch

            from vol_zone_chart import paint_vol_zone_parallel_channel

            _hi_a = _np_ch.asarray(
                [float(h) if h else _np_ch.nan for h in highs], dtype=float
            )
            _lo_a = _np_ch.asarray(
                [float(lo) if lo else _np_ch.nan for lo in lows], dtype=float
            )
            paint_vol_zone_parallel_channel(
                ax1,
                channel,
                n=int(n),
                ymin=float(ymin),
                ymax=float(ymax),
                labels_outside=False,
                market_style=False,
                highs=_hi_a,
                lows=_lo_a,
                mas=[],
                paint_rails=False,
                paint_labels=True,
                avoid_nav_marks=False,
                # 個股結構＝與大量區同一套 quiet 幾何軌標（名＋價）；禁像素掃拖慢第 3 張
                quiet_rails=True,
            )
        except Exception:
            logger.debug("結構圖軌道標貼線略過", exc_info=True)
        # 不准再塞 right_notes 走 _leader_note 引線
    else:
        if down_pts:
            (x1, y1, d1), (x2, y2, d2) = down_pts
            y_end = _line_at(x1, y1, x2, y2, x_fut)
            _paint_extended_rail(
                ax1,
                x1,
                y1,
                x2,
                y2,
                seam=float(n - 1),
                x_lo=0.0,
                x_hi=rail_end,
                y_lo=ymin,
                y_hi=ymax,
                color=_DOWN_TRACK,
            )
            ax1.scatter(
                [x1, x2],
                [y1, y2],
                color=_DOWN_TRACK,
                s=42,
                zorder=6,
                edgecolors="white",
                linewidths=0.8,
            )
            band_hi.append(
                {"x": float(x1), "y": float(y1), "text": f"下降壓 {_md(d1)}高{_px(y1)}", "color": _DOWN_TRACK, "size": _STRUCTURE_TAG_SIZE}
            )
            if abs(y2 - (spike_hi or y2)) / span > 0.05 or x2 < n - 6:
                band_hi.append(
                    {"x": float(x2), "y": float(y2), "text": f"下降壓 {_md(d2)}高{_px(y2)}", "color": _DOWN_TRACK, "size": _STRUCTURE_TAG_SIZE}
                )
            if abs(y_end - (tgt or y_end)) / max(span, 1.0) > 0.03:
                right_notes.append(
                    {"x": float(x_fut), "y": float(y_end), "text": f"下降壓 {_px(y_end)}", "color": _DOWN_TRACK, "size": _STRUCTURE_TAG_SIZE}
                )
        if up_pts:
            (x1, y1, d1), (x2, y2, d2) = up_pts
            y_end = _line_at(x1, y1, x2, y2, x_fut)
            y_now = _line_at(x1, y1, x2, y2, float(n - 1))
            up_broken = bool(last_c and y_now and last_c < y_now)
            up_steep = _rail_slope_too_steep(x1, y1, x2, y2, span=span, n=n)
            rail_hi = float(n - 1) if (up_broken or up_steep) else float(rail_end)
            _paint_extended_rail(
                ax1,
                x1,
                y1,
                x2,
                y2,
                seam=float(n - 1),
                x_lo=0.0,
                x_hi=rail_hi,
                y_lo=ymin,
                y_hi=ymax,
                color=_UP_TRACK if not up_broken else "#90a4ae",
            )
            ax1.scatter(
                [x1, x2],
                [y1, y2],
                color=_UP_TRACK if not up_broken else "#90a4ae",
                s=42,
                zorder=6,
                edgecolors="white",
                linewidths=0.8,
            )
            lab_suffix = "（已壞）" if up_broken else ("（過陡僅參考）" if up_steep else "")
            band_lo.append(
                {
                    "x": float(x1),
                    "y": float(y1),
                    "text": f"上升撐 {_md(d1)}低{_px(y1)}{lab_suffix}",
                    "color": _UP_TRACK if not up_broken else "#607d8b",
                    "size": _STRUCTURE_TAG_SIZE,
                }
            )
            if abs(y2 - (spike_lo or y2)) / span > 0.05 or x2 < n - 6:
                band_lo.append(
                    {
                        "x": float(x2),
                        "y": float(y2),
                        "text": f"上升撐 {_md(d2)}低{_px(y2)}{lab_suffix}",
                        "color": _UP_TRACK if not up_broken else "#607d8b",
                        "size": _STRUCTURE_TAG_SIZE,
                    }
                )
            if not up_broken and not up_steep and abs(y_end - (tgt or y_end)) / max(span, 1.0) > 0.03:
                right_notes.append(
                    {"x": float(x_fut), "y": float(y_end), "text": f"上升撐 {_px(y_end)}", "color": _UP_TRACK, "size": _STRUCTURE_TAG_SIZE}
                )
    # 下一層壓／撐：軌道／單軌標之後再掃（避與平行撐互壓；OPTIONAL 無淨空可略）
    try:
        from biaoke_next_support import paint_written_and_next_levels

        _occ = []
        _arts = list(getattr(ax1, "_wayne_channel_label_artists", None) or [])
        if _arts:
            try:
                ax1.figure.canvas.draw()
                _ren = ax1.figure.canvas.get_renderer()
                _inv = ax1.transData.inverted()
                for _art in _arts:
                    try:
                        _bb = _art.get_window_extent(renderer=_ren)
                        (_x0, _y0) = _inv.transform((_bb.x0, _bb.y0))
                        (_x1, _y1) = _inv.transform((_bb.x1, _bb.y1))
                        _occ.append(
                            (
                                float(min(_x0, _x1)),
                                float(max(_x0, _x1)),
                                float(min(_y0, _y1)),
                                float(max(_y0, _y1)),
                            )
                        )
                    except Exception:
                        continue
            except Exception:
                pass
        _np = dict(info.get("next_support_chart") or info.get("next_support") or {})
        _np["written"] = []
        paint_written_and_next_levels(
            ax1,
            sid=str(sid or ""),
            next_pack=_np,
            xmin=-0.55,
            xmax=hline_xmax,
            right_notes=None,
            tag_size=float(_STRUCTURE_TAG_SIZE),
            ymin=ymin,
            ymax=ymax,
            layer_labels="smart",
            written_labels="right",
            highs=highs,
            lows=lows,
            busy_ys=(float(spike_hi or 0), float(spike_lo or 0)),
            occupied=_occ,
        )
    except Exception:
        logger.debug("結構圖下一層（軌道後）略過", exc_info=True)
    # 已刪：末日 K 連出橘虛線＋「最可能＝下一層撐…」標（使用者鎖）
    _ = list(proj.get("path") or [])
    # 73：不准畫「連點延長」叉虛線；圖上只留右溝壓撐／軌／原文目標
    _place_band_notes(ax1, band_hi, ty=y_top, x_lo=0.4, x_hi=max(n - 2.0, 2.0), min_dx=max(8.0, n * 0.11))
    _place_band_notes(ax1, band_lo, ty=y_bot, x_lo=0.4, x_hi=max(n - 2.0, 2.0), min_dx=max(8.0, n * 0.11))
    # 標籤欄：軌虛線已停在 label_col_left 左側。
    # 右溝用軸寬比例留白（勿只估固定 data 寬：xlim 一加寬，同字點徑佔更多 data，會又貼齊右緣）。
    # 75：昨收｜今收並排時以兩盒合計寬估右溝，不准裁掉右邊今收。
    _widths = [
        _approx_note_width(str(nt.get("text") or ""), float(nt.get("size") or 12))
        for nt in right_notes
        if not _is_close_note(str(nt.get("text") or ""))
    ]
    _prev_ns = [nt for nt in right_notes if _is_prev_close_note(str(nt.get("text") or ""))]
    _today_ns = [nt for nt in right_notes if _is_today_close_note(str(nt.get("text") or ""))]
    if _prev_ns and _today_ns:
        _pair_w = (
            _approx_note_pack_width(
                str(_prev_ns[0].get("text") or ""), float(_prev_ns[0].get("size") or 11)
            )
            * float(_STRUCTURE_CLOSE_PAIR_ADVANCE)
            + float(_CLOSE_PAIR_SIDE_GAP)
            + _approx_note_pack_width(
                str(_today_ns[0].get("text") or ""), float(_today_ns[0].get("size") or 11)
            )
            + 2.2
        )
        _widths.append(_pair_w)
    else:
        for nt in _prev_ns + _today_ns:
            _widths.append(
                _approx_note_width(str(nt.get("text") or ""), float(nt.get("size") or 11))
            )
    max_note_w = max(_widths, default=22.0)
    # 標籤欄仍夠放今收｜昨收；昨收／今收貼右軸時左緣須離末日 K
    label_frac = float(_STRUCTURE_LABEL_FRAC)
    content_right = float(label_col_left)
    need_by_frac = content_right / max(1.0 - label_frac, 0.5)
    need_by_place = content_right + max_note_w + 3.6 + 1.8
    need_by_text = content_right + max_note_w * 0.88 + 1.8
    # 並排昨收｜今收：從末日 K＋空隙起算整列寬，不准被硬頂裁到蓋 K
    need_by_close_pair = float(n - 1) + float(_CLOSE_TAG_CANDLE_CLEAR) + (
        float(max_note_w) if (_prev_ns and _today_ns) else 0.0
    )
    x_right = max(
        float(x_right), need_by_frac, need_by_text, need_by_place, need_by_close_pair
    )
    # 硬頂：仍留上限；不夠放昨收｜今收時 place 內會再加寬，不准左移蓋 K
    x_cap = float(n - 1) + float(_FUTURE) + float(_STRUCTURE_X_RIGHT_CAP_EXTRA)
    x_floor = content_right + min(max_note_w, 32.0) + 1.6
    if _prev_ns and _today_ns:
        x_floor = max(x_floor, need_by_close_pair)
    x_right = min(max(float(x_right), x_floor), x_cap)
    if fullbleed:
        x_right += 2.4
    ax1.set_xlim(-0.55, x_right)
    # 字落標籤欄內偏右，右側留邊框＋右軸；左緣離末日 K 有空隙
    gutter = float(x_right) - content_right
    # 標籤貼右溝，把中段空檔還給 K／演化帶
    x_text = content_right + max(1.8, gutter * 0.14)
    # 71：壓／撐標籤貼線，不再把 spike 當 avoid；軌現價仍讓軟標籤錯開
    avoid_ys: List[float] = []
    if channel.get("rail_now"):
        avoid_ys.append(float(channel["rail_now"]))
    if channel.get("base_now"):
        avoid_ys.append(float(channel["base_now"]))
    # 右下空白給昨收／今收；底墊略減以免把錨點頂離 1000～1500 低位空窗
    evo_pad = span * 0.045
    if fullbleed:
        right_notes = [
            nt for nt in right_notes
            if not any(k in str(nt.get("text") or "") for k in ("壓", "撐", "平行", "上升", "昨收", "今收"))
        ]
    _place_right_notes(
        ax1,
        right_notes,
        x_text=x_text,
        ymin=ymin,
        ymax=ymax,
        min_gap=span * 0.062,
        span=span,
        seam=float(n - 1),
        avoid_ys=avoid_ys,
        x_max=float(x_right),
        bottom_pad=evo_pad,
        close_anchor_y=_close_tags_lower_right_y(
            float(ymin),
            float(ymax),
            avoid_price=float(last_c) if last_c > 0 else 0.0,
            tip_high=float(highs[-1] if highs else 0) or 0.0,
            tip_low=float(lows[-1] if lows else 0) or 0.0,
        ),
    )
    # 已刪演化區膚色底＋「演化區（不是保證…）」底標
    mark = ""
    mc = _TEXT
    if info.get("wash"):
        mark = "破線洗盤痕跡（破撐後站回，不是保證）"
        mc = _WASH
    elif info.get("distribution"):
        mark = "出貨痕跡"
        mc = _PRESS
        # v8 建議：左側已有「下一層壓／撐」線標 → 摘要不重複帶價
        try:
            ns = dict(info.get("next_support") or {})
            layer = dict(ns.get("layer") or {})
            lo = float(layer.get("low") or 0)
            hi = float(layer.get("high") or 0)
            # 無下一層：只留「出貨痕跡」，不准附「暫無下一層大量區」
            if not (lo > 0 and hi > 0):
                mark = "出貨痕跡"
        except Exception:
            pass
    elif info.get("under_support"):
        # 破撐摘要不帶下一層價；無下一層＝靜默佔位字，標籤仍寫「破撐」
        mark = "破撐"
        mc = _PRESS
    # 大量日高／低判斷句（收在低下／已過高等）全股票都不打
    banner_bits = header_banner_lines(glance, sid=sid, plate=plate)
    ov = fig.add_axes([0, 0, 1, 1], facecolor="none", zorder=12)
    ov.set_xlim(0, 100)
    ov.set_ylim(0, 100)
    ov.axis("off")
    ov.patch.set_alpha(0)
    ov.set_navigate(False)
    # 橫式 61：頭欄滿寬三籃筐；長窗迷你圖會擠 v4，橫式關 locator（直式仍開）
    # 直式：迷你圖要真的多一段歷史才開
    has_locator = (not fullbleed) and len(rows) >= n + 8
    band_floor = (
        float(_STOCK_MAIN_TOP_FULLBLEED) * 100.0 + 0.85
        if fullbleed
        else 66.5
    )
    # 頭欄藍框改由 _paint_structure_blue_baskets 與主圖／量柱同畫（暫占位，後清）
    if fullbleed:
        import matplotlib.patches as mpatches

        band_bot = float(_STOCK_MAIN_TOP_FULLBLEED) * 100.0
        ov.add_patch(
            mpatches.FancyBboxPatch(
                (_STRUCTURE_BOX_X, band_bot + 0.35),
                _STRUCTURE_BOX_W,
                100.0 - band_bot - float(_STRUCTURE_TOP_PAD) - 0.15,
                boxstyle=_STRUCTURE_BOX_STYLE,
                facecolor="#ffffff",
                edgecolor=_STRUCTURE_BOX_EC,
                linewidth=_STRUCTURE_BOX_LW,
                alpha=0.98,
                zorder=1,
                clip_on=False,
            )
        )
    spot_x = float(_SPOT_X_NO_LOCATOR if (fullbleed and not has_locator) else _SPOT_X)
    header_x = float(_HEADER_X_FB if fullbleed else _HEADER_X)
    # 選定 C（單列橫帶）：股號股名｜右上三行大價同高；日期＋開高低／爆大量各併一行
    # 股號／股名／當天股價同大（_STRUCTURE_TITLE_FS＝_STRUCTURE_SPOT_FS）
    name_y = 95.00 if fullbleed else float(_SPOT_Y)
    title_fs = int(_STRUCTURE_TITLE_FS) if fullbleed else 28
    if not fullbleed:
        _paint_nameplate(
            ov,
            plate,
            x=header_x,
            skip_industry=False,
            y=float(name_y),
            title_size=title_fs,
            industry_size=15,
        )
    date_line = f"最近收盤 {_ymd_full(last_bar.get('date'))}"
    chip_max = (_LOOKUP_LOCATOR_LEFT * 100.0 - 2.8) if portrait else (
        float(_HEADER_CHIP_MAX_FB) if (fullbleed and not has_locator) else _HEADER_CHIP_MAX
    )
    # 橫式：通道／出貨晶片與右溝壓撐／昨收同字級同高（不准忽大忽小）
    # 直式仍 ×1.5 保話筒可讀
    _STATUS_CHIP_SCALE = 1.0 if fullbleed else 1.5
    if fullbleed:
        # C：第二列＝最近收盤＋開高低量同一行；第三列＝爆大量日＋壓撐量
        # 右上放大後抬高股名列，左欄日期／爆大量略下移避免互壓
        date_y, ohlc_y1 = 87.40, 87.40
        spike_y1, spike_y2, chip_y0 = 82.20, 82.20, 80.6
        chip_step = 2.55
        status_chip_step = 2.55 * max(_STATUS_CHIP_SCALE, 1.0)
        # 右上三行靠右對齊、放大填滿（與左欄平衡）
        spot_y = float(name_y)
        spot_move_dy = float(_STRUCTURE_SPOT_ROW_GAP)
        mute_y = None
        ohlc_y2 = None
    else:
        date_y, ohlc_y1, ohlc_y2 = 92.85, 89.35, 86.35
        spike_y1, spike_y2, mute_y, chip_y0 = 83.15, 80.15, 76.85, 73.55
        chip_step = 3.6
        status_chip_step = 3.6 * _STATUS_CHIP_SCALE
        spot_y = float(_SPOT_Y)
        spot_move_dy = None
    meta_fs = int(_STRUCTURE_META_FS) if fullbleed else 16
    # 附圖／v4：當日開高低量同一行欄位對齊；爆大量壓撐列與上方三行同一左緣（不准對「高」欄縮進）
    # 開高低量／爆大量列同一小字級（不准忽大忽小）
    ohlc_fs = int(_STRUCTURE_META_FS) if fullbleed else 15
    spike_cells = [
        ("高", f"{_px_quote(spike_hi)}＝壓"),
        ("低", f"{_px_quote(spike_lo)}＝撐"),
        ("量", _vol(spike_bar.get("volume"))),
    ]

    def _col_starts(x0: float, rows: Sequence[Sequence[Tuple[str, str]]]) -> List[float]:
        """多列共用欄左緣：每欄寬取各列同欄文字較寬者，避免＝壓／＝撐蓋住下一欄。"""
        width = max((len(r) for r in rows), default=0)
        if width <= 0:
            return []
        max_w = [0.0] * width
        for row in rows:
            for i, (lab, val) in enumerate(row):
                text = f"{lab} {val}".strip() if val else lab
                max_w[i] = max(max_w[i], _ow(text, ohlc_fs))
        starts: List[float] = []
        cursor = float(x0)
        gap = 2.35
        for i in range(width):
            starts.append(cursor)
            cursor += max_w[i] + gap
        return starts

    if False and fullbleed:
        today_cells = [
            ("開", _px_quote(last_bar.get("open"))),
            ("高", _px_quote(last_bar.get("high"))),
            ("低", _px_quote(last_bar.get("low"))),
            ("量", _vol(last_bar.get("volume"))),
        ]
        # C：整列一次畫完，日期與「開」之間硬空白（08 開，不准 08開／不准靠 _ow 估寬）
        ohlc_bits = "　".join(
            f"{lab} {val}".strip() for lab, val in today_cells if str(val or "").strip()
        )
        ov.text(
            header_x,
            date_y,
            f"{date_line}　{ohlc_bits}",
            color=_TEXT,
            fontproperties=_fp(meta_fs, "bold"),
            va="center",
            ha="left",
            clip_on=False,
        )
        spike_cols = _col_starts(header_x, [spike_cells])
    elif quote and not portrait and not fullbleed:
        ov.text(
            header_x,
            date_y,
            date_line,
            color=_TEXT,
            fontproperties=_fp(meta_fs, "bold"),
            va="center",
            ha="left",
        )
        today_cells = [
            ("開", _px_quote(last_bar.get("open"))),
            ("高", _px_quote(last_bar.get("high"))),
            ("低", _px_quote(last_bar.get("low"))),
        ]
        shared = _col_starts(header_x, [today_cells])
        _paint_aligned_kv_row(
            ov, header_x, ohlc_y1, today_cells, color=_TEXT, size=ohlc_fs, col_xs=shared,
        )
        if ohlc_y2 is not None:
            _paint_aligned_kv_row(
                ov, header_x, ohlc_y2,
                [("量", _vol(last_bar.get("volume")))],
                color=_TEXT, size=ohlc_fs,
            )
        spike_cols = _col_starts(header_x, [spike_cells])
    elif not fullbleed:
        ov.text(
            header_x,
            date_y,
            date_line,
            color=_TEXT,
            fontproperties=_fp(meta_fs, "bold"),
            va="center",
            ha="left",
        )
        today_cells = [
            ("開", _px_quote(last_bar.get("open"))),
            ("高", _px_quote(last_bar.get("high"))),
            ("低", _px_quote(last_bar.get("low"))),
        ]
        shared = _col_starts(header_x, [today_cells])
        _paint_aligned_kv_row(
            ov, header_x, ohlc_y1, today_cells, color=_TEXT, size=ohlc_fs, col_xs=shared,
        )
        if ohlc_y2 is not None:
            _face_close = quote.get("close") if quote.get("close") is not None else last_bar.get("close")
            _paint_aligned_kv_row(
                ov, header_x, ohlc_y2,
                [
                    ("收", _px_quote(_face_close)),
                    ("量", _vol(last_bar.get("volume"))),
                ],
                color=_TEXT, size=ohlc_fs,
            )
        spike_cols = _col_starts(header_x, [spike_cells])
    _src_day = str(info.get("vol_source_day_label") or "").strip() or "爆大量日"
    spike_1 = f"{_src_day} {_ymd_full(spike_date)}"
    if False and fullbleed:
        # C：整列一次畫完，日期與「高」之間硬空白（02 高）
        spike_bits = "　".join(
            f"{lab} {val}".strip() for lab, val in spike_cells if str(val or "").strip()
        )
        # 整列仍是這一行；畫的時候拆開，壓／撐才能各自上色。
        _spike_line = f"{spike_1}　{spike_bits}"
        del _spike_line
        cursor = float(header_x)
        ov.text(
            cursor, spike_y1, spike_1,
            color="#FBBF24",
            fontproperties=_fp(ohlc_fs, "bold"),
            va="center", ha="left", clip_on=False,
            gid="ink:spike-date",
        )
        cursor += _ow(spike_1, ohlc_fs) + 1.5
        for lab, val in spike_cells:
            bit = f"{lab} {val}".strip()
            if not str(val or "").strip():
                continue
            if "＝壓" in str(val):
                col = "#FF7A85"
            elif "＝撐" in str(val):
                col = "#4ADE80"
            else:
                col = "#F8FAFC"
            ov.text(
                cursor, spike_y1, bit,
                color=col,
                fontproperties=_fp(ohlc_fs, "bold"),
                va="center", ha="left", clip_on=False,
                gid="ink:spike-bit",
            )
            cursor += _ow(bit, ohlc_fs) + 1.6
    elif not fullbleed:
        ov.text(
            header_x, spike_y1, spike_1, color=_PRESS,
            fontproperties=_fp(ohlc_fs, "bold"),
            va="center", ha="left",
        )
        _paint_aligned_kv_row(
            ov, header_x, spike_y2, spike_cells, color=_PRESS, size=ohlc_fs,
            col_xs=spike_cols,
        )
    # 橫式 61：頭欄不准灰字「不是15分…」；直式仍留
    if mute_y is not None:
        ov.text(
            header_x,
            mute_y,
            "不是15分、不是介紹圖／決策卡",
            color=_MUTED,
            fontproperties=_fp(13, "bold"),
            va="center",
            ha="left",
        )
    chip_x, chip_y = (22.0, chip_y0) if fullbleed else (header_x, chip_y0)
    # 狀態／判斷晶片：出貨／洗盤＋通道；單列橫排，不准上下兩排互壓；仍非買訊
    # 橫式與右溝壓／撐／昨收同字級；直式仍放大保話筒可讀
    if fullbleed:
        status_sz = int(_STRUCTURE_TAG_SIZE)
        ch_sz = int(_STRUCTURE_TAG_SIZE)
        status_pad = float(_STRUCTURE_TAG_PAD)
        status_lw = 1.05
        # 橘／紫標距＝182624 的 1/3（仍不准互壓）
        status_h_gap = 3.40 / 3.0
        status_adv_scale = 1.0 + (1.32 - 1.0) / 3.0
    else:
        status_sz = int(round(13 * _STATUS_CHIP_SCALE))
        ch_sz = int(round(12 * _STATUS_CHIP_SCALE))
        status_pad = 0.22 * _STATUS_CHIP_SCALE
        status_lw = 1.15 * _STATUS_CHIP_SCALE
        status_h_gap = 2.05 * _STATUS_CHIP_SCALE
        status_adv_scale = 1.0
    status_row: List[Tuple[str, str, str, int]] = []
    if mark:
        status_row.append((mark, mc, mc, status_sz))
    ch_lab = str((channel or {}).get("label") or "").strip()
    if ch_lab:
        ch_color = _UP_TRACK if str((channel or {}).get("kind") or "") == "asc" else _DOWN_TRACK
        # 61：通道狀態晶片只在頭欄一次；「不是買訊」併進通道列會重複，橫式不加
        ch_bits = [b for b in ch_lab.replace("　", " ").split() if b]
        if not fullbleed:
            ch_bits = ch_bits + ["不是買訊"]
        for bit in ch_bits:
            status_row.append((bit, ch_color, ch_color, ch_sz))
    # 單列：共用 chip_y；可排到現價左側；不准因 chip_max 換行
    status_max = float(chip_max)
    if fullbleed and not has_locator:
        status_max = max(status_max, float(spot_x) - 3.5)
    for bit, ec, tc, sz in status_row:
        x_before = float(chip_x)
        if "通道" in bit:
            face, border, word = "#0F172A", "#38BDF8", "#F8FAFC"
        elif bit.startswith("過") or "靠近" in bit:
            face, border, word = "#0F172A", "#C084FC", "#F8FAFC"
        else:
            face, border, word = "#0F172A", "#FF7A85", "#F8FAFC"
        chip_x = _draw_chip(
            ov, chip_x, chip_y, bit, fc=face, ec=border, tc=word,
            size=max(int(sz), 12), pad=status_pad, lw=1.35,
            gid="ink:status-chip",
        )
        # _draw_chip 前進寬低估長中文盒 → 補補償，橘標與坡道標才有空格
        drawn = max(0.0, float(chip_x) - x_before)
        chip_x = x_before + drawn * float(status_adv_scale) + float(status_h_gap)
        if chip_x > status_max:
            # 仍畫完本列；不換行、不刪（使用者鎖單列橫排）
            pass
    if status_row:
        chip_x = header_x
        chip_y -= status_chip_step
    for bit in banner_bits:
        need = _ow(f" {bit} ", 12) + 1.3
        if chip_x > header_x + 0.2 and chip_x + need > chip_max:
            if chip_y - chip_step < band_floor:
                break
            chip_x = header_x
            chip_y -= chip_step
        if chip_y < band_floor:
            break
        chip_x = _draw_chip(
            ov, chip_x, chip_y, bit, fc="#f4f6f8", ec="#90a4ae", tc="#37474f",
            size=11 if fullbleed else 12,
        )
    # 橫式結構圖：右上對齊介紹圖（今K｜迷你K｜收盤｜大價＋較昨日＋查詢戳）
    spot_stamp = ""
    if quote and not portrait and fullbleed:
        qd = str(quote.get("query_date") or "").strip()
        qc = str(quote.get("query_clock") or "").strip()
        if qd and qc:
            spot_stamp = f"{qd} {qc}".strip()
        else:
            try:
                from decision_card_signals import format_card_query_stamp

                stamp_date = str(quote.get("date") or last_d)
                date_s, clock_s = format_card_query_stamp(
                    is_live=bool(quote.get("is_live")),
                    latest_date=stamp_date,
                    emerging=bool(quote.get("emerging")),
                    quote_source=str((card or {}).get("quote_source") or "")
                    if isinstance(card, dict)
                    else "",
                    stock_id=str(sid or ""),
                )
                spot_stamp = f"{date_s} {clock_s}".strip()
            except Exception:
                spot_stamp = ""
    if quote and not portrait and not fullbleed:
        _paint_spot(
            ov,
            quote,
            x=spot_x,
            y=spot_y,
            move_dy=spot_move_dy,
            bare=False,
            stamp=spot_stamp,
            stamp_dy=(
                float(spot_move_dy) + float(_STRUCTURE_SPOT_ROW_GAP)
                if fullbleed and spot_move_dy is not None
                else None
            ),
            price_size=int(_STRUCTURE_SPOT_FS) if fullbleed else None,
            move_size=int(_STRUCTURE_SPOT_MOVE_FS) if fullbleed else None,
            stamp_size=int(_STRUCTURE_SPOT_STAMP_FS) if fullbleed else None,
            lab_size=int(_STRUCTURE_SPOT_LAB_FS) if fullbleed else None,
        )
    if fullbleed:
        try:
            from industry_fine import extra_tags_for, load_cached_fine_industry
            from lookup_capsule import paint_capsule_header

            theme = ""
            tags = extra_tags_for(str(sid or ""))
            if tags:
                theme = str(tags[0])
            fine = ""
            if db_path:
                mine = load_cached_fine_industry(str(db_path), [str(sid)], max_age_days=3650).get(str(sid)) or {}
                fine = str(mine.get("finest") or "").strip()
            close_px = float((quote or {}).get("close") or last_bar.get("close") or 0)
            prev_px = float((quote or {}).get("prev") or 0)
            if prev_px <= 0 and len(bars) >= 2:
                prev_px = float((bars[-2] or {}).get("close") or 0)
            delta = close_px - prev_px
            pct = (delta / prev_px * 100.0) if prev_px else 0.0
            d = str(last_bar.get("date") or "")
            stamp = f"{d[:4]}/{d[5:7]}/{d[8:10]} 收盤" if "-" in d else (
                f"{d[:4]}/{d[4:6]}/{d[6:8]} 收盤" if len(d) >= 8 else d
            )
            listing = ""
            try:
                import sqlite3 as _sql
                from wayne_db import listing_zh

                _c = _sql.connect(str(db_path), timeout=4)
                try:
                    _row = _c.execute(
                        "SELECT market_type FROM stock_universe WHERE stock_id=?",
                        (str(sid),),
                    ).fetchone()
                finally:
                    _c.close()
                if _row:
                    listing = listing_zh(_row[0]) or ""
            except Exception:
                listing = ""
            bits = [listing, str(plate.get("industry") or "").strip(), fine, "破線洗盤"]
            line2 = "｜".join(b for b in bits if b) or "破線洗盤"
            ohlc = (
                float(last_bar.get("open") or 0),
                float(last_bar.get("high") or 0),
                float(last_bar.get("low") or 0),
                float(last_bar.get("close") or close_px or 0),
            )
            paint_capsule_header(
                fig, sid=str(sid), name=str(name or (plate or {}).get("name") or ""),
                theme=theme, line2=line2, price=close_px, change=delta, pct=pct,
                stamp=stamp, ohlc=ohlc,
            )
            try:
                from lookup_capsule import paint_ohlc_strip

                vol_lots = float(last_bar.get("volume") or 0)
                spike_bit = ""
                try:
                    spike_bit = (
                        f"｜爆大量日 {_ymd_full(spike_date).replace('-', '/')}（壓 {_px_quote(spike_hi)} / 撐 {_px_quote(spike_lo)}）"
                    )
                except Exception:
                    spike_bit = ""
                paint_ohlc_strip(
                    fig,
                    f"開 {ohlc[0]:.0f}｜高 {ohlc[1]:.0f}｜低 {ohlc[2]:.0f}｜收 {ohlc[3]:.0f}"
                    f"｜量 {int(round(vol_lots)):,}張{spike_bit}",
                )
            except Exception:
                pass
        except Exception:
            logger.debug("破線洗盤表頭略過", exc_info=True)
    if has_locator:
        loc_legs: List[Dict[str, Any]] = []
        loc_marks: List[Dict[str, Any]] = []
        if down_pts:
            off = len(rows) - n
            if not five:
                five = infer_impulse_five(rows, peak_i=off + int(down_pts[0][0]))
            loc_legs.extend(impulse_five_legs(five))
            loc_marks.extend(impulse_five_marks(five, size=12))
            (x1, y1, _d1), (x2, y2, _d2) = down_pts
            xa, ya = float(off + x1), float(y1)
            xb, yb = float(off + x2), float(y2)
            loc_hi = max(float(r.get("high") or 0) for r in rows) or y1
            loc_lo = min(float(r.get("low") or 0) for r in rows if float(r.get("low") or 0) > 0) or y2
            clipped = _clip_line(
                xa,
                ya,
                xb,
                yb,
                x_lo=0.0,
                x_hi=float(len(rows) - 1 + _FUTURE),
                y_lo=loc_lo - (loc_hi - loc_lo) * 0.04,
                y_hi=loc_hi + (loc_hi - loc_lo) * 0.08,
            )
            if clipped:
                loc_legs.append(
                    {
                        "xs": [clipped[0], clipped[2]],
                        "ys": [clipped[1], clipped[3]],
                        "color": _DOWN_TRACK,
                        "lw": 1.25,
                        "lab": "",
                        "dots": False,
                    }
                )
        # 數得出 1～5 才標數字。數不出來不改寫升／回，那不是波浪。
        loc_left = _LOOKUP_LOCATOR_LEFT if portrait else _LOCATOR_LEFT
        loc_rect = (
            loc_left,
            _STOCK_LOCATOR_BOTTOM_FB if fullbleed else _STOCK_LOCATOR_BOTTOM,
            _STRUCTURE_FIG_RIGHT - loc_left,
            _STOCK_LOCATOR_HEIGHT_FB if fullbleed else _STOCK_LOCATOR_HEIGHT,
        )
        paint_locator_inset(
            fig,
            rows,
            win_from=str(work[0].get("date") or ""),
            win_to=str(work[-1].get("date") or ""),
            rect=loc_rect if portrait else (
                _STOCK_LOCATOR_RECT_FB if fullbleed else _STOCK_LOCATOR_RECT
            ),
            title="橙＝大圖區間　黃＝預估",
            legs=loc_legs,
            forecast_n=_FUTURE,
            marks=loc_marks,
        )
    ax1.grid(True, linestyle=(0, (1.2, 1.6)), linewidth=0.5, color=_GRID, zorder=1)
    # 橫式位階卡在右側，股價刻度改放左邊，避免被卡片蓋住。直式仍靠右。
    if fullbleed:
        ax1.yaxis.set_ticks_position("left")
        ax1.tick_params(
            labelsize=12,
            left=True,
            right=False,
            labelleft=True,
            labelright=False,
            bottom=False,
            labelbottom=False,
            length=5,
            width=0.8,
            pad=3.5,
        )
    else:
        ax1.yaxis.set_ticks_position("right")
        ax1.tick_params(
            labelsize=12,
            left=False,
            right=True,
            labelleft=False,
            labelright=True,
            bottom=False,
            labelbottom=False,
            length=5,
            width=0.8,
            pad=3.5,
        )
    ax1.yaxis.set_major_formatter(mticker.FuncFormatter(_fmt_axis_int))
    for lab in ax1.get_yticklabels():
        lab.set_fontproperties(_fp(12, "bold"))
        lab.set_clip_on(False)
    layer_i = -1
    try:
        from biaoke_next_support import find_layer_bar_index

        layer_i = find_layer_bar_index(
            work,
            dict(
                (
                    info.get("next_support_chart") or info.get("next_support") or {}
                ).get("layer")
                or {}
            ),
        )
    except Exception:
        layer_i = -1
    vol_heights, vol_ylim, _vol_missing = paint_lookup_volume_bars(
        ax2,
        xs,
        vols,
        candle_up,
        halt=halt_flags,
        spike_i=spike_i,
        secondary_i=layer_i if layer_i >= 0 else None,
        z=3,
    )
    vmax = float(vol_ylim) if vol_ylim else 1.0
    has_layer_vol = bool(
        0 <= layer_i < n and layer_i != spike_i and vols[layer_i]
    )
    spike_ok = bool(0 <= spike_i < n and vols[spike_i])
    # 2026-10-29 鎖臉：爆大量／下一層量日掛量圖上緣匡線下方空帶（不准壓柱）
    _peak_disp = 0.0
    if spike_ok:
        _peak_disp = max(
            _peak_disp,
            float(lookup_vol_to_display([float(vols[spike_i])], vmax)[0]),
        )
    if has_layer_vol:
        _peak_disp = max(
            _peak_disp,
            float(lookup_vol_to_display([float(vols[layer_i])], vmax)[0]),
        )
    _vol_disp_all = [
        float(v)
        for v in lookup_vol_to_display(
            [float(x or 0) for x in vols], vmax
        )
    ]
    _bar_ceiling = max(float(_peak_disp), float(vmax), 1.0)
    # 上緣空帶加寬：兩標並排／必要時上下錯開，不准壓柱（第四包空帶鎖）
    _vol_y_top = float(_bar_ceiling) / 0.70
    vol_lab_y = float(_vol_y_top) * 0.985
    vol_lab_y_lo = float(_vol_y_top) * 0.90
    # 「這根＝爆大量　99,999張」約占 12～16 根（查股橫式縮圖）
    _VOL_TAG_HALF_BARS = 12.0
    _VOL_TAG_MIN_SEP = 18.0

    def _vol_box_span(tx: float, ha: str, half: float = _VOL_TAG_HALF_BARS) -> Tuple[int, int]:
        if ha == "right":
            i0 = int(math.floor(float(tx) - 2.0 * half))
            i1 = int(math.ceil(float(tx))) + 1
        elif ha == "left":
            i0 = int(math.floor(float(tx)))
            i1 = int(math.ceil(float(tx) + 2.0 * half)) + 1
        else:
            i0 = int(math.floor(float(tx) - half))
            i1 = int(math.ceil(float(tx) + half)) + 1
        return max(0, i0), min(n, i1)

    def _peak_under(tx: float, ha: str) -> float:
        if not _vol_disp_all:
            return float(_peak_disp)
        i0, i1 = _vol_box_span(tx, ha)
        peak = 0.0
        for i in range(i0, i1):
            try:
                peak = max(peak, float(_vol_disp_all[i]))
            except (IndexError, TypeError, ValueError):
                continue
        return peak

    def _bump_vol_lab_y_for(tx: float, ha: str) -> None:
        # 鎖臉上緣空帶：不再依柱高抬標（標永遠掛頂下）
        return None

    def _pick_vol_anchor(anchor_i: int) -> Tuple[float, str]:
        """水平錯開兩標；Y 固定上緣空帶。依該檔錨點掃，不准寫死左右。"""
        trials: List[Tuple[float, str]] = []
        for off in (4.0, 6.0, 9.0, 12.0, 16.0, 20.0, 24.0):
            trials.append((min(float(n) - 1.2, float(anchor_i) + off), "left"))
            trials.append((max(1.0, float(anchor_i) - off), "right"))
        best: Optional[Tuple[float, float, str]] = None
        spike_h = float(_vol_disp_all[anchor_i]) if 0 <= anchor_i < len(_vol_disp_all) else 0.0
        for tx, ha in trials:
            pk = _peak_under(tx, ha)
            taller = max(0.0, pk - max(spike_h, 1.0))
            key = taller * 10.0 + pk + abs(float(tx) - float(anchor_i)) * 0.02
            if best is None or key < best[0]:
                best = (key, float(tx), str(ha))
        if best is None:
            return float(anchor_i) + 4.0, "left"
        return best[1], best[2]

    if spike_ok and has_layer_vol:
        spike_disp = float(lookup_vol_to_display([float(vols[spike_i])], vmax)[0])
        layer_disp = float(lookup_vol_to_display([float(vols[layer_i])], vmax)[0])
        layer_md = _md(work[layer_i].get("date"))
        spike_tx, spike_ha = _pick_vol_anchor(int(spike_i))
        layer_tx, layer_ha = _pick_vol_anchor(int(layer_i))
        # 兩標太近 → 較晚者再外推；仍近 → 上下錯開（空帶內）
        stack_y = False
        if abs(float(spike_tx) - float(layer_tx)) < float(_VOL_TAG_MIN_SEP):
            if int(spike_i) >= int(layer_i):
                spike_tx = min(
                    float(n) - 1.2,
                    max(float(spike_tx), float(layer_tx) + float(_VOL_TAG_MIN_SEP)),
                )
                spike_ha = "left"
            else:
                layer_tx = min(
                    float(n) - 1.2,
                    max(float(layer_tx), float(spike_tx) + float(_VOL_TAG_MIN_SEP)),
                )
                layer_ha = "left"
        if abs(float(spike_tx) - float(layer_tx)) < float(_VOL_TAG_MIN_SEP) * 0.85:
            stack_y = True
        _bump_vol_lab_y_for(spike_tx, spike_ha)
        _bump_vol_lab_y_for(layer_tx, layer_ha)
        ax2.set_ylim(0, float(_vol_y_top))
        layer_ty = float(vol_lab_y)
        spike_ty = float(vol_lab_y_lo) if stack_y else float(vol_lab_y)
        if stack_y and int(layer_i) > int(spike_i):
            layer_ty, spike_ty = float(vol_lab_y_lo), float(vol_lab_y)
        ax2.annotate(
            f"下一層量日　{layer_md}",
            xy=(float(layer_i), float(layer_disp)),
            xytext=(float(layer_tx), float(layer_ty)),
            color="#1565c0",
            fontproperties=_fp(10, "bold"),
            ha=str(layer_ha),
            va="top",
            zorder=12,
            annotation_clip=False,
            clip_on=False,
            bbox=dict(
                boxstyle="round,pad=0.22",
                facecolor="#ffffff",
                edgecolor="#1565c0",
                linewidth=1.05,
                alpha=0.97,
            ),
            arrowprops=dict(
                arrowstyle="-",
                color="#1565c0",
                lw=0.95,
                linestyle=(0, (2.4, 1.8)),
                shrinkA=2,
                shrinkB=3,
            ),
        )
        _spike_short = str(info.get("vol_source_short") or "").strip() or "爆大量"
        if not fullbleed:
            ax2.annotate(
            f"這根＝{_spike_short}　{_vol(vols[spike_i])}",
            xy=(float(spike_i), float(spike_disp)),
            xytext=(float(spike_tx), float(spike_ty)),
            color=_TEXT,
            fontproperties=_fp(10, "bold"),
            ha=str(spike_ha),
            va="top",
            zorder=12,
            annotation_clip=False,
            clip_on=False,
            bbox=dict(
                boxstyle="round,pad=0.22",
                facecolor="#ffffff",
                edgecolor="#546e7a",
                linewidth=1.05,
                alpha=0.97,
            ),
            arrowprops=dict(
                arrowstyle="-",
                color="#546e7a",
                lw=0.95,
                linestyle=(0, (2.4, 1.8)),
                shrinkA=2,
                shrinkB=3,
            ),
        )
        try:
            ax1.axvline(
                layer_i,
                color="#90caf9",
                linewidth=1.0,
                linestyle=(0, (1.1, 1.35)),
                alpha=0.75,
                zorder=2,
            )
        except Exception:
            pass
    elif spike_ok:
        spike_disp = float(lookup_vol_to_display([float(vols[spike_i])], vmax)[0])
        vol_tx, vol_ha = _pick_vol_anchor(int(spike_i))
        if fullbleed and str(vol_ha) == "right":
            vol_ha = "left"
            vol_tx = max(0.4, float(spike_i) - 16.0)
        _bump_vol_lab_y_for(vol_tx, vol_ha)
        ax2.set_ylim(0, float(_vol_y_top))
        _spike_short = str(info.get("vol_source_short") or "").strip() or "爆大量"
        if not fullbleed:
            _leader_note(
            ax2,
            float(spike_i),
            spike_disp,
            f"這根＝{_spike_short}　{_vol(vols[spike_i])}",
            _TEXT,
            tx=vol_tx,
            ty=vol_lab_y,
            size=11,
            ha=str(vol_ha),
            va="top",
            clip=False,
        )
    elif has_layer_vol:
        layer_disp = float(lookup_vol_to_display([float(vols[layer_i])], vmax)[0])
        layer_md = _md(work[layer_i].get("date"))
        lab_x, lab_ha = _pick_vol_anchor(int(layer_i))
        _bump_vol_lab_y_for(lab_x, lab_ha)
        ax2.set_ylim(0, float(_vol_y_top))
        ax2.annotate(
            f"下一層量日　{layer_md}",
            xy=(float(layer_i), float(layer_disp)),
            xytext=(float(lab_x), vol_lab_y),
            color="#1565c0",
            fontproperties=_fp(10, "bold"),
            ha=str(lab_ha),
            va="top",
            zorder=12,
            annotation_clip=False,
            clip_on=False,
            bbox=dict(
                boxstyle="round,pad=0.22",
                facecolor="#ffffff",
                edgecolor="#1565c0",
                linewidth=1.05,
                alpha=0.97,
            ),
            arrowprops=dict(
                arrowstyle="-",
                color="#1565c0",
                lw=0.95,
                linestyle=(0, (2.4, 1.8)),
                shrinkA=2,
                shrinkB=3,
            ),
        )
        try:
            ax1.axvline(
                layer_i,
                color="#90caf9",
                linewidth=1.0,
                linestyle=(0, (1.1, 1.35)),
                alpha=0.75,
                zorder=2,
            )
        except Exception:
            pass
    else:
        ax2.set_ylim(0, float(_vol_y_top))
    ax2.set_ylabel("")
    if fullbleed:
        ax2.yaxis.set_ticks_position("left")
        ax2.tick_params(
            labelsize=11,
            left=True,
            right=False,
            labelleft=True,
            labelright=False,
            length=5,
            width=0.8,
            pad=3.5,
        )
    else:
        ax2.yaxis.set_ticks_position("right")
        ax2.tick_params(
            labelsize=11,
            left=False,
            right=True,
            labelleft=False,
            labelright=True,
            length=5,
            width=0.8,
            pad=3.5,
        )
    # 量軸＝稀疏真張數刻度（靈活級距）；不准線性 int 全列擠標蓋掉
    configure_lookup_vol_axis(ax2, vmax)
    for lab in ax2.get_yticklabels():
        lab.set_fontproperties(_fp(11, "bold"))
        lab.set_clip_on(False)
    ax2.set_xlim(-0.55, x_right)
    # 2026-10-28：刪末日豎虛線。演化區底已刪後，此線貼右溝昨收／今收，
    # 易被看成「最近一天價錢」指引（6213／多檔交叉目視 FAIL）。
    ax2.grid(True, linestyle=(0, (1.2, 1.6)), linewidth=0.5, color=_GRID)
    tick_i = _axis_ticks(n, extra=(spike_i, layer_i if layer_i >= 0 else spike_i))
    if n - 1 + _FUTURE not in tick_i:
        tick_i.append(n - 1 + _FUTURE)
    labels = []
    for i in tick_i:
        if i >= n:
            labels.append("")
            continue
        d = _ymd_full(work[i].get("date"))
        labels.append(d[5:].replace("-", "/") if d else _md(work[i].get("date")))
    ax2.set_xticks(tick_i)
    ax2.set_xticklabels(labels, fontproperties=_fp(11, "bold"))
    fig.subplots_adjust(
        left=0.07 if fullbleed else _FIG_LEFT,
        right=0.74 if fullbleed else _STRUCTURE_FIG_RIGHT,
        top=_STOCK_MAIN_TOP if portrait else _STOCK_MAIN_TOP_FULLBLEED,
        bottom=_FIG_BOTTOM_FB if fullbleed else _FIG_BOTTOM,
    )
    if fullbleed:
        try:
            _layout_wash_three_col(fig, ax1, ax2, work, opens, highs, lows, closes, vols, info)
        except Exception:
            logger.debug("三欄結構圖略過", exc_info=True)
    # 查詢時間：直式放頭牌右上（縮圖左側），不准壓迷你圖
    # 橫式：已併進右上三行（_paint_spot stamp），不准再畫一份互壓
    if portrait:
        try:
            from decision_card_signals import format_card_query_stamp

            date_s, clock_s = format_card_query_stamp(
                is_live=False,
                latest_date=last_d,
                stock_id=str(sid or ""),
            )
            fig.text(
                _LOOKUP_LOCATOR_LEFT - 0.012,
                0.988,
                f"{date_s} {clock_s}",
                ha="right",
                va="top",
                fontproperties=_fp(11, "bold"),
                color="#455a64",
                zorder=14,
            )
        except Exception:
            pass
    # 61：subplots_adjust 後依軸位畫三藍籃筐（頭欄／主圖／量），縫乾淨左右齊
    if fullbleed:
        try:
            _paint_structure_blue_baskets(fig, ov, ax1, ax2)
        except Exception:
            logger.debug("結構圖三藍籃筐略過", exc_info=True)
    # 止穩◆與外資六角共用同柱佔用。六角整顆排到◆下方，不准疊同一點。
    mark_occupy: dict = {}
    # 止穩／不再破底觀察標（非買訊）：綠松石◆；不進藍▲紅框買訊路徑
    try:
        from stabilize_watch import frame_from_bars, stabilize_bar_indices
        from wayne_navigator import _paint_stabilize_marks

        stab_df = frame_from_bars(work)
        stab_idxs = stabilize_bar_indices(stab_df) if len(stab_df) >= 62 else []
        if stab_idxs:
            _paint_stabilize_marks(
                ax1,
                stab_df,
                stab_idxs,
                xs,
                arrow_gap=span * 0.034,
                span=span,
                occupy=mark_occupy,
            )
    except Exception:
        logger.debug("結構圖止穩標略過", exc_info=True)
    # 外資升級／確認觀察標（測試版；非買訊）：琥珀六角「觀察」；異於止穩◆／藍▲紅框
    try:
        if db_path and sid:
            from foreign_sell_display import (
                stock_observe_bar_index,
                stock_observe_hit,
            )
            from wayne_navigator import _paint_foreign_sell_observe_marks

            hit = stock_observe_hit(str(db_path), str(sid))
            if hit is not None:
                dates = [str(r.get("date") or "") for r in work]
                fs_idxs = stock_observe_bar_index(dates, hit)
                if fs_idxs:
                    from stabilize_watch import frame_from_bars as _ffb

                    fs_df = _ffb(work)
                    _paint_foreign_sell_observe_marks(
                        ax1,
                        fs_df,
                        fs_idxs,
                        xs,
                        arrow_gap=span * 0.034,
                        span=span,
                        occupy=mark_occupy,
                    )
    except Exception:
        logger.debug("結構圖外資觀察標略過", exc_info=True)
    # LAB-ONLY：結構圖補 W3 起漲／相對高點賣 glyph（旗標預設關＝no-op；不發明 5／9）
    try:
        from wayne_navigator import _maybe_lab_lookup_marks

        _maybe_lab_lookup_marks(
            ax1, None, xs, chart_kind="struct", card=card if isinstance(card, dict) else None
        )
    except Exception:
        pass
    # SYNC-STRUCT-VOL：有效穿刺／假跌破／壓轉撐／量價句（可開關；有他點名位才疊他位）
    try:
        from sync_struct_vol_notes import maybe_paint_struct_vol_notes

        maybe_paint_struct_vol_notes(
            ax1,
            work,
            xs,
            press=float(spike_hi or 0),
            hold=float(spike_lo or 0),
            card=card if isinstance(card, dict) else None,
            chart_kind="struct",
        )
    except Exception:
        logger.debug("結構圖 SYNC 圖註略過", exc_info=True)
    from wayne_navigator import _savefig_lookup_png

    # 查股順序三／飆大結構：墨線定稿套皮；失敗略過不准炸出圖
    try:
        from ink_chart_theme import apply_lookup_slate, apply_night_glass, maybe_apply_ink

        fig._wayne_soft_bands = True  # type: ignore[attr-defined]
        try:
            if last_c > 0 and prev_c_axis > 0 and last_c != prev_c_axis:
                fig._wayne_close_up = last_c > prev_c_axis
            else:
                fig._wayne_close_up = None
        except Exception:
            fig._wayne_close_up = None
        maybe_apply_ink(fig, "struct")
        if fullbleed:
            apply_night_glass(fig)
        else:
            apply_lookup_slate(fig)
        _polish_structure_lookup_face(fig, info if isinstance(info, dict) else {})
    except Exception:
        logger.debug("結構圖墨線套皮略過", exc_info=True)

    _savefig_lookup_png(fig, save_path, use_dpi)
    plt.close(fig)
    if os.path.isfile(save_path):
        _lookup_render_memo_put(memo_key, save_path)
        return save_path
    return ""


def _polish_structure_lookup_face(fig, info: dict) -> None:
    """破線洗盤圖：下一層補齊價位、軌道與今收放大，頂欄壓撐用亮色。"""
    import re

    side = next((a for a in fig.axes if str(getattr(a, "get_gid", lambda: "")() or "") == "wash:side"), None)
    if side is not None:
        mains = [a for a in fig.axes if a.axison and a is not side]
        if mains:
            price = max(mains, key=lambda a: a.get_position().height)
            y0, y1 = price.get_ylim()
            step = 200.0 if (y1 - y0) > 700 else 100.0
            ticks = []
            t = step * (int(y0 // step) + 1)
            while t < y1 - step * 0.15:
                if t > y0 + step * 0.15:
                    ticks.append(t)
                t += step
            if y1 >= 1000:
                ticks.append(1000.0)
            ticks = sorted({round(t, 2) for t in ticks if t <= y1 + 1})
            if len(ticks) >= 3:
                price.set_yticks(ticks)
            price.yaxis.tick_left()
            price.tick_params(
                axis="y", labelleft=True, labelright=False, left=True, right=False,
                colors="#CBD5E1",
            )
            for lab in price.get_yticklabels():
                lab.set_color("#CBD5E1")
                lab.set_clip_on(False)
                lab.set_zorder(30)

    layer = {}
    try:
        ns = dict((info or {}).get("next_support") or (info or {}).get("next_support_chart") or {})
        layer = dict(ns.get("layer") or {})
    except Exception:
        layer = {}

    def _tail(v) -> str:
        try:
            f = float(v or 0)
        except (TypeError, ValueError):
            return ""
        if f <= 0:
            return ""
        return _px_quote(f)

    press_px = _tail(layer.get("high") or layer.get("pressure"))
    hold_px = _tail(layer.get("low") or layer.get("support"))

    def _nums(s: str):
        return re.findall(r"\d[\d,]*(?:\.\d+)?", str(s or ""))

    texts = []
    for ax in list(getattr(fig, "axes", []) or []):
        texts.extend(list(getattr(ax, "texts", []) or []))
    texts.extend(list(getattr(fig, "texts", []) or []))
    has_card = any("軌道與爆量位階" in str(t.get_text() or "") for t in texts)

    prev_n = today_n = None
    for t in texts:
        s = str(t.get_text() or "")
        if s.startswith("昨收"):
            found = _nums(s)
            if found:
                prev_n = float(found[-1].replace(",", ""))
        elif s.startswith("今收") or s.startswith("現價"):
            found = _nums(s)
            if found:
                today_n = float(found[-1].replace(",", ""))
    up = None
    if prev_n and today_n and prev_n != today_n:
        up = today_n > prev_n
    if up is None:
        flag = getattr(fig, "_wayne_close_up", None)
        if flag is True or flag is False:
            up = flag

    values = []
    for t in texts:
        s = str(t.get_text() or "").strip()
        gid = str(t.get_gid() or "")
        if gid == "ink:value" and re.fullmatch(r"\d[\d,]*(?:\.\d+)?", s):
            values.append(t)

    def _cy(t) -> float:
        try:
            bb = t.get_window_extent()
            return 0.5 * (float(bb.y0) + float(bb.y1))
        except Exception:
            try:
                return float(t.get_position()[1])
            except Exception:
                return 0.0

    try:
        fig.canvas.draw()
    except Exception:
        pass

    level_fs = []
    for t in texts:
        s = str(t.get_text() or "").strip()
        if not s:
            continue
        gid = str(t.get_gid() or "")
        ax_of = getattr(t, "axes", None)
        on_card = ax_of is not None and str(getattr(ax_of, "get_gid", lambda: "")() or "") == "wash:side"
        if on_card and t.get_bbox_patch() is not None:
            t.set_bbox(dict(facecolor="none", edgecolor="none", pad=0))
        in_header = False
        if ax_of is not None and not on_card:
            try:
                y0, y1 = ax_of.get_ylim()
                in_header = float(y1) <= 140 and float(y0) >= -5
            except Exception:
                in_header = False
        if str(t.get_gid() or "").startswith("lookup:"):
            continue
        if has_card and not on_card and not in_header and s[:1] not in "①②③④⑤⑥":
            boxed = t.get_bbox_patch() is not None
            if any(k in s for k in ("平行壓", "上升軌", "下降壓", "平行撐", "昨收", "今收", "現價", "大量區", "壓", "撐")) or (
                boxed and re.fullmatch(r"[\d,\.]+", s)
            ):
                t.set_visible(False)
                continue
        if gid == "ink:spike-date":
            t.set_color("#FBBF24")
            continue
        if gid == "ink:spike-bit":
            if "＝壓" in s:
                t.set_color("#FF7A85")
            elif "＝撐" in s:
                t.set_color("#4ADE80")
            else:
                t.set_color("#F8FAFC")
            continue
        if s.startswith("下一層壓") or s.startswith("下一層撐"):
            kind = "壓" if s.startswith("下一層壓") else "撐"
            num = (_nums(s) or [None])[-1]
            if not num:
                best, gap = None, 1e9
                y = _cy(t)
                for v in values:
                    dy = abs(_cy(v) - y)
                    if dy < gap:
                        gap, best = dy, v
                if best is not None and gap < 28:
                    num = str(best.get_text()).strip()
                    best.set_visible(False)
            if not num:
                num = press_px if kind == "壓" else hold_px
            if num:
                t.set_text(f"下一層{kind} {num}")
            t.set_color("#111827")
            try:
                t.set_fontproperties(_fp(max(float(t.get_fontsize() or 11), 12.0), "bold"))
            except Exception:
                pass
            t.set_bbox(dict(
                boxstyle="round,pad=0.28",
                facecolor="#FF7A85" if kind == "壓" else "#4ADE80",
                edgecolor="#0F172A",
                linewidth=0.6,
            ))
            t.set_zorder(30)
            t.set_visible(True)
            continue
        if s.startswith(("下降壓", "平行撐", "平行壓", "上升軌", "上升撐")):
            try:
                t.set_fontsize(max(float(t.get_fontsize() or 11) + 1.6, 12.2))
            except Exception:
                pass
            t.set_color("#F8FAFC")
            continue
        if s.startswith("昨收"):
            try:
                t.set_fontsize(max(float(t.get_fontsize() or 11) + 1.6, 12.2))
            except Exception:
                pass
            t.set_color("#CBD5E1")
            continue
        if s.startswith("今收") or s.startswith("現價"):
            try:
                t.set_fontsize(max(float(t.get_fontsize() or 11) + 1.6, 12.2))
            except Exception:
                pass
            if up is True:
                t.set_color("#FF7A85")
            elif up is False:
                t.set_color("#4ADE80")
            else:
                t.set_color("#F8FAFC")
            continue
        if s.startswith("壓 ") or s.startswith("撐 "):
            level_fs.append(t)
    if level_fs:
        size = max(float(t.get_fontsize() or 11) for t in level_fs)
        size = max(size, 12.0)
        for t in level_fs:
            try:
                t.set_fontsize(size)
            except Exception:
                pass
            s = str(t.get_text() or "")
            t.set_color("#FF7A85" if s.startswith("壓") else "#4ADE80")
    for t in texts:
        ax_of = getattr(t, "axes", None)
        if ax_of is None or str(getattr(ax_of, "get_gid", lambda: "")() or "") != "wash:side":
            continue
        bp = t.get_bbox_patch()
        if bp is not None:
            bp.set_visible(False)
            bp.set_facecolor("none")
            bp.set_edgecolor("none")


def _short(text: str, n: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


_FIELD_LECTURE = "個股最重要是產業趨勢還在不在；技術分析最有用在大盤。"


def neuron_glance(fired: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """圖上／說明用的六顆短句。不准開場念規則。"""
    out: Dict[str, str] = {}
    if not isinstance(fired, dict):
        return out
    by = {
        str(s.get("id") or ""): s
        for s in (fired.get("steps") or [])
        if isinstance(s, dict)
    }
    nest = str((by.get("nest") or {}).get("text") or "")
    m = re.search(r"現在位階[^。]+", nest)
    if m:
        out["nest"] = m.group(0).rstrip("。").split("；再前", 1)[0].strip()
    elif "45839 之上" in nest:
        out["nest"] = "大盤官方收還在 45839 之上"
    elif "已低於他自己點的 9/3 低 45839" in nest:
        out["nest"] = "大盤官方收已低於 45839，覆巢先當有事"
    elif nest:
        out["nest"] = nest.split("。")[0].strip(" ；")
    field = str((by.get("field") or {}).get("text") or "").replace(_FIELD_LECTURE, "").strip(" ；。")
    if "護城河最高" in field:
        m = re.search(r"[^。]*護城河最高[^。]*", field)
        out["field"] = (m.group(0) if m else field).split("；")[0].strip(" ；")
    elif re.search(r"F[14]0?", field):
        m = re.search(r"[^。]*F[14]0?[^。]*", field)
        out["field"] = (m.group(0) if m else field).split("；")[0].strip(" ；")
    elif "護城河" in field:
        m = re.search(r"[^。]*護城河[^。]*", field)
        out["field"] = (m.group(0) if m else field).split("；")[0].strip(" ；")
    elif field:
        out["field"] = field.split("。")[0].strip(" ；")
    lead = str((by.get("leader") or {}).get("text") or "")
    if "自己就是" in lead:
        out["leader"] = "自己就是這族龍頭"
    elif lead:
        out["leader"] = lead.split("（", 1)[0].strip(" ；。")
    hold = str((by.get("hold") or {}).get("text") or "")
    if "勿輕易調節" in hold and "可抱到明年" in hold:
        out["hold"] = "長抱：可抱到明年，勿輕易調節"
    elif "勿輕易調節" in hold:
        out["hold"] = "長抱：勿輕易調節"
    elif "可抱到明年" in hold:
        out["hold"] = "長抱：可抱到明年"
    elif "只當進出" in hold or "不要偷換成可抱到明年" in hold:
        out["hold"] = "這檔先當進出，不是長抱名單"
    elif hold:
        out["hold"] = _short(hold, 72)
    doubt = str((by.get("doubt") or {}).get("text") or "")
    if "公開文沒點名" in doubt:
        out["doubt"] = "公開文沒點名這檔，可能看錯"
    elif "沒疊滿" in doubt:
        out["doubt"] = "沒疊滿就不講死"
    elif doubt:
        out["doubt"] = _short(doubt, 48)
    think = str(fired.get("think") or "").strip()
    if think:
        out["think"] = _short(think, 280)
    return out


def chart_caption(
    info: Dict[str, Any],
    *,
    sid: str = "",
    name: str = "",
    glance: Optional[Dict[str, str]] = None,
    plate: Optional[Dict[str, str]] = None,
    surface: Optional[Dict[str, Any]] = None,
) -> str:
    head = f"{sid} {name}".strip()
    plate = plate or {}
    extras = "　".join(
        x for x in (str(plate.get("industry") or "").strip(), str(plate.get("leader") or "").strip()) if x
    )
    if extras:
        head = f"{head}　{extras}".strip()
    lines = [
        f"{head}　官方日K量先價行".strip(),
    ]
    g = stock_display_glance(glance, sid=sid, plate=plate)
    st = info.get("struct") or {}
    last_bar = info.get("last_bar") or {}
    spike_hi = st.get("spike_high")
    spike_lo = st.get("spike_low")
    if spike_hi and spike_lo:
        _src = str(info.get("vol_source_day_label") or "").strip() or "爆大量那一天"
        if _src.endswith("日") and "那一天" not in _src:
            _src_phrase = _src  # 壓力來源日／撐壓來源日
        else:
            _src_phrase = _src
        tape = (
            f"這檔收 {_px_quote(last_bar.get('close'))}，{_src_phrase} "
            f"{_ymd_full(st.get('spike_date'))} 高 {_px_quote(spike_hi)}＝壓、"
            f"低 {_px_quote(spike_lo)}＝撐、量 {_vol(st.get('spike_volume') or (info.get('spike_bar') or {}).get('volume'))}。"
        )
        if info.get("wash"):
            tape += "破撐之後又站回，比較像破線洗盤。"
        elif info.get("distribution"):
            tape += "過壓之後又掉回撐下，比較像出貨。"
        # 大量日高／低判斷句不上 caption
        lines.append(tape)
    # 破撐 NEXT／原文目標一句（非買訊）
    try:
        ns = dict(info.get("next_support") or {})
        bit = str(ns.get("reason_line") or "").strip()
        if bit and bit not in lines:
            lines.append(bit)
        for wl in list(ns.get("written_lines") or [])[:3]:
            w = str(wl or "").strip()
            if w and w not in lines:
                lines.append(w)
    except Exception:
        pass
    ch = info.get("channel") or {}
    tip = str(ch.get("tip") or "").strip()
    if tip:
        lines.append(tip)
    else:
        try:
            close_f = float(last_bar.get("close") or 0)
        except (TypeError, ValueError):
            close_f = 0.0
        try:
            down_now = float(info.get("down_now") or 0)
        except (TypeError, ValueError):
            down_now = 0.0
        try:
            up_now = float(info.get("up_now") or 0)
        except (TypeError, ValueError):
            up_now = 0.0
        if down_now:
            lines.append(
                f"下降壓延長約 {_px(down_now)}"
                + ("還壓著。" if close_f and close_f < down_now else "收在上。")
            )
        if up_now and not info.get("up_broken"):
            lines.append(f"上升撐延長約 {_px(up_now)}。")
    proj = info.get("project") or {}
    if proj.get("label"):
        lines.append("圖上演算：" + str(proj.get("label")))
    if surface:
        try:
            from biaoke_chain import desk_caption_judgment

            bit = desk_caption_judgment(surface)
            if bit:
                for ln in bit.splitlines():
                    ln = ln.strip()
                    if not ln:
                        continue
                    if ln in lines:
                        continue
                    if any(ln[:16] in x for x in lines):
                        continue
                    lines.append(ln)
        except Exception:
            pass
    if g.get("hold"):
        lines.append(g["hold"])
    if g.get("doubt"):
        lines.append(g["doubt"])
    else:
        lines.append("沒疊滿就不講死。")
    lines.append("圖右演化區＝壓撐／連點延長，不是保證、不是買訊。個股不數浪。")
    return "\n".join(x for x in lines if x)[:1100]


def build_biaoke_structure_chart(
    db_path: str,
    sid: str,
    save_path: str,
    *,
    name: str = "",
    ask: str = "",
    uid: str = "",
    press_band: Optional[Tuple[float, float]] = None,
) -> Dict[str, Any]:
    from biaoke_brain import load_bars

    sid = str(sid or "").strip()
    bars = load_bars(db_path, sid, n=360) if db_path and sid else []
    if not bars:
        return {"ok": False, "path": "", "caption": ""}
    nm = name or str(bars[-1].get("stock_name") or sid)
    work = structure_visible_bars(bars)
    info = analyze_structure(work)
    # 圖說／回傳 info 必須與 paint 同尺深窗下一層；只 analyze 可視窗會急殺漏灰帶
    if sid:
        try:
            from biaoke_next_support import (
                attach_next_support,
                merge_face_onto_history,
                next_layer_history_bars,
            )

            attach_next_support(
                info,
                sid=str(sid),
                bars=merge_face_onto_history(
                    next_layer_history_bars(bars),
                    work,
                ),
            )
        except Exception:
            logger.debug("結構圖說下一層深窗略過", exc_info=True)
    # 代號出圖也走串接表達面：文字桌與圖說同一條判斷／官方結構
    q = (ask or "").strip() or sid
    surface: Dict[str, Any] = {}
    glance: Dict[str, str] = {}
    try:
        from biaoke_chain import desk_surface

        surface = desk_surface(db_path, q, uid=uid) or {}
        glance = dict(surface.get("glance") or {})
    except Exception:
        logger.debug("飆大結構圖神經元略過", exc_info=True)
        surface = {}
        glance = {}
    plate = stock_nameplate(sid, nm, db_path)
    prev = bars[-2] if len(bars) >= 2 else {}
    last = info.get("last_bar") or bars[-1]
    quote = _spot_quote(sid, last, prev, db_path)
    # 使用者定案：不畫 next-press；press_band 忽略（只留大量壓／撐）
    _ = press_band
    # 74 核准：飆大／查股結構圖同一橫式滿版。VOL_ZONE_DPI＝220 配這張 figsize 不會落在 1600×900，改用能整除的 129。
    try:
        from vol_zone_chart import VOL_ZONE_DPI

        _px_w = float(_STRUCTURE_LOOKUP_FIG[0]) * float(VOL_ZONE_DPI)
        _struct_dpi = int(VOL_ZONE_DPI) if abs(_px_w - 1600.0) < 1.0 else 129
    except Exception:
        _struct_dpi = BIAOKE_CHART_DPI
    path = render_biaoke_structure_png(
        bars,
        save_path,
        sid=sid,
        name=nm,
        glance=glance,
        plate=plate,
        quote=quote,
        db_path=db_path,
        figsize=_STRUCTURE_LOOKUP_FIG,
        dpi=int(_struct_dpi),
        press_band=None,
    )
    try:
        from biaoke_forecast import record_stock, verify_due

        record_stock(db_path, sid, bars, name=nm)
        verify_due(db_path, sid)
    except Exception:
        logger.debug("結構圖演算建檔略過", exc_info=True)
    return {
        "ok": bool(path),
        "path": path or "",
        "caption": chart_caption(
            info, sid=sid, name=nm, glance=glance, plate=plate, surface=surface
        ),
        "sid": sid,
        "name": nm,
        "wash": bool(info.get("wash")),
        "distribution": bool(info.get("distribution")),
        "project": dict(info.get("project") or {}),
        "notes": list(info.get("notes") or []),
        "glance": glance,
        "surface": {
            "lead": str(surface.get("lead") or ""),
            "judge": str(surface.get("judge") or ""),
            "rail": str(surface.get("rail") or ""),
        },
    }
