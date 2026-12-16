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

# 情境預估圖專用。其他直立卡仍用上面的 CANVAS／SURFACE，不跟這組夜空玻璃混用。
SCENARIO_BG = "#0b0f17"
SCENARIO_GRID = "#94a3b8"
SCENARIO_GLASS = "#121824"
SCENARIO_GLASS_ALPHA = 0.72
SCENARIO_EDGE = "#273246"
SCENARIO_CARD = "#111622"
SCENARIO_CARD_ALPHA = 0.74
SCENARIO_GOLD = "#E7C98A"
SCENARIO_BLUE = "#7DD3FC"
SCENARIO_GREEN = "#34D399"
SCENARIO_RED = "#FB7185"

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


def observation_stamp(
    when: Optional[datetime] = None, *, closed: bool = True, live: bool = False, frozen: bool = False, market: str = "",
) -> str:
    tz = ZoneInfo("Asia/Taipei")
    now = when.astimezone(tz) if when is not None else datetime.now(tz)
    week = _WEEK[now.weekday()]
    em = str(market or "") in ("興櫃", "EM", "EMERGING", "ROTC")
    if frozen and not em:
        return f"盤後定格｜{now:%Y/%m/%d}（{week}）13:30（待官方日K落地）"
    if frozen and em:
        return f"盤後定格｜{now:%Y/%m/%d}（{week}）15:00（待官方日K落地）"
    if live:
        return f"盤中即時｜{now:%Y/%m/%d}（{week}）{now:%H:%M} 未收盤"
    clock = "15:00 收盤" if em and closed else ("13:30 收盤" if closed else now.strftime("%H:%M"))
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
    live: bool = False,
    frozen: bool = False,
    market: str = "",
    accent: str = "",
    mini_ohlc: Optional[tuple] = None,
    mini_prev: Optional[float] = None,
    quote_note: str = "",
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
    if accent:
        star = accent if str(accent).startswith("★") else f"★{accent}"
        badges = badges.replace(f"｜{star}", "").replace(star, "").strip("｜ ").strip()
    line2 = f"{module}｜{observation_stamp(when, closed=closed, live=live and not frozen, frozen=frozen, market=market or str((stock or {}).get('market') or ''))}"
    arrow = "▲" if change >= 0 else "▼"
    mkt = str(market or (stock or {}).get("market") or "")
    quote = f"{price:.2f}" if mkt in ("興櫃", "EM", "EMERGING", "ROTC") or abs(float(price)) < 50 else f"{price:.1f}"
    if quote_note:
        move = quote_note
        move_color = LABEL
    else:
        move = f"{arrow} {abs(change):.2f} ({pct:+.2f}%)"
        move_color = DN if change < 0 else UP if change > 0 else LABEL
    fig.text(
        0.03, y + 0.012, title,
        fontproperties=cjk_font(True), fontsize=22, color=INK,
        ha="left", va="center", transform=fig.transFigure,
    )
    badge_art = fig.text(
        0.03, y - 0.012, badges + "\n" + line2,
        fontproperties=cjk_font(False), fontsize=11, color=LABEL,
        ha="left", va="top", transform=fig.transFigure, linespacing=1.35,
    )
    quote_art = fig.text(
        0.97, y + 0.012, quote,
        fontproperties=mono_font(True), fontsize=22, color=INK,
        ha="right", va="center", transform=fig.transFigure,
    )
    if accent or mini_ohlc:
        _header_accent_and_candle(
            fig, badge_art, quote_art, y, accent=str(accent or ""), mini_ohlc=mini_ohlc, mini_prev=mini_prev,
        )
    move_font = cjk_font(False) if quote_note else mono_font(False)
    fig.text(
        0.97, y - 0.018, move,
        fontproperties=move_font, fontsize=12, color=move_color,
        ha="right", va="top", transform=fig.transFigure,
    )
    _ = spec_w


def _header_accent_and_candle(fig, badge_art, quote_art, y: float, *, accent: str, mini_ohlc, mini_prev) -> None:
    """情境圖才用：★主題琥珀膠囊，現價左邊一顆今K。沒傳就不畫，Gate 1 表頭維持原樣。"""
    from matplotlib.patches import FancyBboxPatch, Rectangle

    fig.canvas.draw()
    fw = float(fig.bbox.width) or 1.0
    fh = float(fig.bbox.height) or 1.0
    if accent:
        star = accent if accent.startswith("★") else f"★{accent}"
        probe = fig.text(
            0.03, y - 0.012, badge_art.get_text().split("\n")[0],
            fontproperties=cjk_font(False), fontsize=11, alpha=0, ha="left", va="top",
        )
        fig.canvas.draw()
        edge = probe.get_window_extent().x1 / fw + 0.008
        probe.set_visible(False)
        badge_h = 26 / fh
        cy = y - 0.012 - badge_h * 0.35
        pad_x = 0.012
        label = fig.text(
            edge + pad_x, cy, star,
            fontproperties=cjk_font(True), fontsize=11, color="#0F172A",
            ha="left", va="center", zorder=7,
        )
        # 膠囊寬度量真字寬；右緣不得碰到現價，放不下就縮字到 9pt。
        right_lim = quote_art.get_window_extent().x0 / fw - 0.07
        for _fs in (11, 10, 9):
            label.set_fontsize(_fs)
            fig.canvas.draw()
            text_w = label.get_window_extent().width / fw
            if edge + pad_x * 2 + text_w <= right_lim:
                break
        width = text_w + pad_x * 2
        fig.patches.append(FancyBboxPatch(
            (edge, cy - badge_h / 2), width, badge_h,
            boxstyle="round,pad=0.002,rounding_size=0.006",
            facecolor="#FBBF24", edgecolor="#FBBF24", linewidth=0,
            transform=fig.transFigure, zorder=6, clip_on=False,
        ))
    if not mini_ohlc or len(mini_ohlc) < 4:
        return
    o, hi, lo, cl = (float(v) for v in mini_ohlc[:4])
    prev = float(mini_prev) if mini_prev is not None else o
    col = "#FF5C6C" if cl >= prev else "#22E584"
    qb = quote_art.get_window_extent()
    cw, ch = 26.0, 42.0
    x0 = (qb.x0 - 8 - cw) / fw
    y0 = ((qb.y0 + qb.y1) / 2 - ch / 2) / fh
    rng = hi - lo
    if rng <= 0:
        rng = max(abs(cl) * 0.01, 0.01)
        hi, lo = max(hi, cl, o) + rng / 2, min(lo, cl, o) - rng / 2
        rng = hi - lo

    def py(p: float) -> float:
        return y0 + (float(p) - lo) / rng * (ch / fh)

    cx = x0 + (cw / fw) / 2
    fig.add_artist(plt_line(fig, cx, py(lo), py(hi), col))
    body_lo, body_hi = py(min(o, cl)), py(max(o, cl))
    bh = max(body_hi - body_lo, (ch * 0.08) / fh)
    fig.patches.append(Rectangle(
        (cx - (cw * 0.36) / fw, body_lo), (cw * 0.72) / fw, bh,
        facecolor=col, edgecolor=col, linewidth=0, transform=fig.transFigure, zorder=7, clip_on=False,
    ))


def plt_line(fig, x: float, y0: float, y1: float, color: str):
    from matplotlib.lines import Line2D

    line = Line2D([x, x], [y0, y1], color=color, linewidth=1.6, solid_capstyle="round", transform=fig.transFigure, zorder=7)
    return line
