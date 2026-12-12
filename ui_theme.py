# -*- coding: utf-8 -*-
"""全系統圖卡只有兩種畫布，和同一套深色字級。

直立 1080×1920、橫向 1920×1080，DPI 150。
中文用專案內 Noto Sans TC，數字用 JetBrains Mono。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

_HERE = os.path.dirname(os.path.abspath(__file__))

# 畫布。吋 = 像素 / 150。
PORTRAIT_PX = (1080, 1920)
LANDSCAPE_PX = (1920, 1080)
DPI = 150
PORTRAIT_FIGSIZE = (7.2, 12.8)
LANDSCAPE_FIGSIZE = (12.8, 7.2)
HEADER_PX = 130

CANVAS = "#0F172A"
SURFACE = "#1E293B"
SURFACE_EDGE = "#334155"
# 深石板卡片對畫布的 1px 微光邊。150dpi 下線寬 0.48pt＝1px。
SURFACE_RIM = (148 / 255, 163 / 255, 184 / 255, 0.22)
ZEBRA_EVEN = "#1E293B"
ZEBRA_ODD = "#172033"
INK = "#F8FAFC"
LABEL = "#CBD5E1"
MUTED = "#94A3B8"
UP = "#FB7185"
UP_WASH = (251 / 255, 113 / 255, 133 / 255, 0.14)
DN = "#34D399"
DN_WASH = (52 / 255, 211 / 255, 153 / 255, 0.14)
WARN = "#FBBF24"
WARN_WASH = (251 / 255, 191 / 255, 36 / 255, 0.14)
INFO = "#38BDF8"
INFO_WASH = (56 / 255, 189 / 255, 248 / 255, 0.14)

# 直立卡字級下限（像素）。內文不可低於 22，標準列用 24。橫向表格不可低於 21。
PORTRAIT_MIN = {"kpi": 48, "title": 34, "section": 26, "body": 22, "body_std": 24, "foot": 20}
LANDSCAPE_MIN = {"title": 32, "axis": 20, "body": 21}
PORTRAIT_ROW_PX = 56
LANDSCAPE_ROW_PX = 46
PORTRAIT_MARGIN_PX = 36
PORTRAIT_GAP_PX = 24
FOOTER_MAX_CHARS = 40
# 艾略特波浪位階與 60 分 K 細微波推演圖不套這套畫布、頂欄、圖例與文字框，一行都不改。
CANVAS_EXEMPT = ("elliott_wave_engine.render_wave_forecast_chart",)
# 其餘圖卡只換深色與頂欄。符號、均線、價位帶、欄位與數字不重寫。
SKIN_ONLY = True
# 180 日高低點導航圖頂部圖例：完整保留原本所有符號與文字對照。
# 不隱藏任何圖例項目。主圖符號與頂部說明一對一。只套深色，並調整換行與行距。
NAV_LEGEND_KEEP_ALL = True

DEBUG_PHRASES = (
    "單季=累計差分",
    "單季＝累計差分",
    "官方TWSE/TPEx",
    "同鏈加總張數，不是本檔成交量",
    "點圖下「價值」",
    "紫↑量能異常",
)

_WEEK = "一二三四五六日"


@dataclass(frozen=True)
class CanvasSpec:
    kind: str
    width: int
    height: int
    dpi: int
    figsize: tuple


def canvas_spec(kind: str) -> CanvasSpec:
    key = str(kind or "").strip().lower()
    if key in ("portrait", "card", "直立"):
        w, h = PORTRAIT_PX
        return CanvasSpec("portrait", w, h, DPI, PORTRAIT_FIGSIZE)
    if key in ("landscape", "chart", "橫向"):
        w, h = LANDSCAPE_PX
        return CanvasSpec("landscape", w, h, DPI, LANDSCAPE_FIGSIZE)
    raise ValueError(f"未知畫布 {kind}")


def pixels_ok(width: int, height: int) -> bool:
    return (int(width), int(height)) in (PORTRAIT_PX, LANDSCAPE_PX)


def min_body_px(kind: str) -> int:
    spec = canvas_spec(kind)
    if spec.kind == "portrait":
        return PORTRAIT_MIN["body"]
    return LANDSCAPE_MIN["axis"]


def cjk_font(bold: bool = False):
    from matplotlib import font_manager

    name = "NotoSansTC-w860.ttf" if bold else "NotoSansTC-w560.ttf"
    path = os.path.join(_HERE, "fonts", name)
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    return font_manager.FontProperties(fname=path)


def mono_font(bold: bool = False):
    from matplotlib import font_manager

    weight = "Bold" if bold else "Regular"
    candidates = [
        os.path.join(_HERE, "fonts", f"JetBrainsMono-{weight}.ttf"),
        f"/usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-{weight}.ttf",
        f"/usr/share/fonts/truetype/macos/JetBrainsMono-{weight}.ttf",
    ]
    for path in candidates:
        if os.path.isfile(path):
            return font_manager.FontProperties(fname=path)
    raise FileNotFoundError("JetBrains Mono")


def market_zh(code: str) -> str:
    raw = str(code or "").strip()
    table = {
        "TW": "上市",
        "TSE": "上市",
        "TWSE": "上市",
        "上市": "上市",
        "TWO": "上櫃",
        "TPEX": "上櫃",
        "OTC": "上櫃",
        "上櫃": "上櫃",
        "EM": "興櫃",
        "EMERGING": "興櫃",
        "ROTC": "興櫃",
        "興櫃": "興櫃",
    }
    return table.get(raw.upper(), table.get(raw, ""))


def badge_line(stock: dict) -> str:
    market = market_zh(str((stock or {}).get("market") or ""))
    chain = str((stock or {}).get("chain") or "").strip()
    fine = str((stock or {}).get("fine") or "").strip()
    parts = [p for p in (market, chain, fine) if p]
    return " ｜ ".join(parts)


def observation_stamp(when: Optional[datetime] = None, *, closed: bool = True) -> str:
    tz = ZoneInfo("Asia/Taipei")
    now = when.astimezone(tz) if when is not None else datetime.now(tz)
    week = _WEEK[now.weekday()]
    clock = "13:30 收盤" if closed else now.strftime("%H:%M")
    return f"觀測基準：{now:%Y/%m/%d} ({week}) {clock}"


def fit_footer(text: str) -> str:
    """底部只留一行，最多 40 字。工程註解整段丟掉。"""
    raw = str(text or "").strip().replace("\n", "")
    for phrase in DEBUG_PHRASES:
        if phrase in raw:
            return ""
    if len(raw) <= FOOTER_MAX_CHARS:
        return raw
    return raw[: FOOTER_MAX_CHARS - 1] + "…"


def standard_figure(kind: str):
    from matplotlib.figure import Figure

    spec = canvas_spec(kind)
    fig = Figure(figsize=spec.figsize, dpi=spec.dpi, facecolor=CANVAS)
    fig.subplots_adjust(0, 0, 1, 1)
    return fig


def render_unified_header(
    fig,
    *,
    stock: dict,
    module: str,
    price: float,
    change: float,
    pct: float,
    when: Optional[datetime] = None,
    closed: bool = True,
) -> None:
    """高度 130px 的共用頂欄。左：代號股名與產業膠囊。右：現價與漲跌。"""
    spec_w = fig.get_size_inches()[0] * fig.dpi
    header_h = HEADER_PX / float(fig.dpi)
    fig_h = fig.get_size_inches()[1]
    y = 1 - (header_h / fig_h) * 0.5
    sid = str((stock or {}).get("sid") or "")
    name = str((stock or {}).get("name") or "")
    title = f"{sid} {name}".strip()
    badges = badge_line(stock)
    line2 = f"{module} ｜ {observation_stamp(when, closed=closed)}"
    arrow = "▲" if change >= 0 else "▼"
    quote = f"{price:.1f}"
    move = f"{arrow} {abs(change):.2f} ({pct:+.2f}%)"
    move_color = DN if change < 0 else UP if change > 0 else LABEL
    fig.text(
        0.03, y + 0.012, title,
        fontproperties=cjk_font(True), fontsize=22, color=INK,
        ha="left", va="center", transform=fig.transFigure,
    )
    fig.text(
        0.03, y - 0.012, badges + "\n" + line2,
        fontproperties=cjk_font(False), fontsize=11, color=LABEL,
        ha="left", va="top", transform=fig.transFigure, linespacing=1.35,
    )
    fig.text(
        0.97, y + 0.012, quote,
        fontproperties=mono_font(True), fontsize=22, color=INK,
        ha="right", va="center", transform=fig.transFigure,
    )
    fig.text(
        0.97, y - 0.018, move,
        fontproperties=mono_font(False), fontsize=12, color=move_color,
        ha="right", va="top", transform=fig.transFigure,
    )
    _ = spec_w
