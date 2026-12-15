# -*- coding: utf-8 -*-
"""查股圖共用表頭、快報列、右側走廊引線。款式 A。不准改買賣公式。"""
from __future__ import annotations

import math
import re
from datetime import date

IVORY = "#F8FAFC"
AMBER = "#FBBF24"
SILVER = "#CBD5E1"
UP = "#FF5C6C"
DN = "#22E584"
PORTRAIT_HEADER = {
    "height_px": 135,
    "name_pt": 32,
    "badge_pt": 15,
    "badge_h_px": 30,
    "sub_pt": 14,
    "price_pt": 32,
    "chg_pt": 14,
    "candle_h_px": 28,
    "candle_gap_px": 10,
}
LANDSCAPE_HEADER = {
    "height_px": 86,
    "name_pt": 25,
    "badge_pt": 13,
    "sub_pt": 12,
    "price_pt": 25,
    "chg_pt": 12,
    "candle_gap_px": 10,
}
INK = "#0F172A"
CANVAS = "#0F172A"
CIRCLES = "①②③④⑤⑥"
_WEEK = "一二三四五六日"


def dist_pct(level: float, close: float) -> float:
    """點位相對現價。在現價下方為負。"""
    if not close:
        return 0.0
    return (float(level) - float(close)) / float(close) * 100.0


def move_tone(change: float) -> str:
    if change > 0:
        return UP
    if change < 0:
        return DN
    return SILVER


def format_close_stamp(stamp: str, *, emerging: bool = False, is_live: bool = False) -> str:
    """補星期。已有鐘點就保留，不准把 10:30 改寫成 13:30收盤。

    盤中／is_live 留原時間。沒有鐘點的收盤戳：上市櫃 13:30收盤、興櫃 15:00收盤。
    """
    s = str(stamp or "").strip()
    if not s:
        return s
    if "13:30" in s or "15:00" in s:
        return s
    m = re.search(r"(\d{4})[/-](\d{2})[/-](\d{2})", s)
    if not m:
        return s
    try:
        d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        wk = _WEEK[d.weekday()]
    except ValueError:
        return s
    date_part = f"{m.group(1)}/{m.group(2)}/{m.group(3)} ({wk})"
    rest = s[m.end():].strip()
    rest = re.sub(r"^\([一二三四五六日]\)\s*", "", rest).strip()
    if is_live or re.search(r"\d{1,2}:\d{2}", rest):
        return f"{date_part} {rest}".strip() if rest else date_part
    close_lab = "15:00收盤" if emerging else "13:30收盤"
    return f"{date_part} {close_lab}"


def _fp(size, weight="regular"):
    from wayne_navigator import _fp as nav_fp

    return nav_fp(size, weight)


def _paint_fig_candle(fig, x: float, y: float, ohlc, tone: str) -> None:
    """圖上畫一根迷你 K。ohlc=(開,高,低,收)；沒有就依漲跌畫一根示意棒。"""
    from matplotlib.lines import Line2D
    from matplotlib.patches import FancyBboxPatch

    h = 0.046
    if ohlc and len(ohlc) >= 4:
        o, hi, lo, c = (float(ohlc[0]), float(ohlc[1]), float(ohlc[2]), float(ohlc[3]))
    elif tone == DN:
        o, hi, lo, c = 1.0, 1.05, 0.2, 0.35
    else:
        o, hi, lo, c = 0.35, 1.05, 0.2, 1.0
    span = max(hi - lo, 1e-9)

    def ny(p: float) -> float:
        return y - h / 2.0 + (float(p) - lo) / span * h

    fig.add_artist(
        Line2D(
            [x, x], [ny(lo), ny(hi)],
            color=tone, lw=1.15, transform=fig.transFigure,
            zorder=23, solid_capstyle="round",
        )
    )
    top = max(ny(o), ny(c))
    bot = min(ny(o), ny(c))
    body_h = max(top - bot, h * 0.14)
    fig.patches.append(
        FancyBboxPatch(
            (x - 0.0055, bot), 0.011, body_h,
            boxstyle="square,pad=0",
            facecolor=tone, edgecolor=tone, linewidth=0,
            transform=fig.transFigure, zorder=24, clip_on=False,
        )
    )


def paint_capsule_header(
    fig,
    *,
    sid: str,
    name: str,
    theme: str,
    line2: str,
    price: float,
    change: float,
    pct: float,
    stamp: str,
    ohlc=None,
) -> None:
    """款式 A：左股名＋琥珀徽章，右迷你 K＋同色現價與漲跌。"""
    from matplotlib.patches import FancyBboxPatch

    tone = move_tone(float(change or 0))
    arrow = "▲" if change > 0 else "▼" if change < 0 else "－"
    wide = float(fig.get_figwidth()) >= float(fig.get_figheight())
    spec = LANDSCAPE_HEADER if wide else PORTRAIT_HEADER
    hpx = max(float(fig.get_figheight()) * float(fig.dpi), 1.0)
    y1 = 1.0 - (spec["height_px"] * 0.32) / hpx
    y2 = 1.0 - (spec["height_px"] * 0.74) / hpx
    title = fig.text(
        0.018, y1, f"{sid} {name}",
        ha="left", va="center", fontproperties=_fp(spec["name_pt"], "bold"), color=IVORY, zorder=21,
    )
    try:
        title.set_gid("lookup:header-name")
    except Exception:
        pass
    theme_s = str(theme or "").strip().lstrip("★").strip()
    if theme_s:
        label = f"★{theme_s}"
        try:
            fig.canvas.draw()
            bb = title.get_window_extent()
            star_x = min(0.58, float(bb.x1) / max(float(fig.bbox.width), 1.0) + 0.010)
        except Exception:
            star_x = 0.34
        width = min(0.28, 0.012 * len(label) + 0.04)
        badge_h = float(spec.get("badge_h_px") or 22) / hpx
        fig.patches.append(
            FancyBboxPatch(
                (star_x, y1 - badge_h / 2.0), width, badge_h,
                boxstyle="round,pad=0.001,rounding_size=0.008",
                facecolor=AMBER, edgecolor=AMBER, linewidth=0,
                transform=fig.transFigure, zorder=22, clip_on=False,
            )
        )
        badge = fig.text(
            star_x + width / 2.0, y1, label,
            ha="center", va="center", fontproperties=_fp(spec["badge_pt"], "bold"), color=INK, zorder=23,
        )
        try:
            badge.set_gid("lookup:badge")
        except Exception:
            pass
    sub = fig.text(
        0.018, y2, str(line2 or ""),
        ha="left", va="center", fontproperties=_fp(spec["sub_pt"], "bold"), color=SILVER, zorder=20,
    )
    try:
        sub.set_gid("lookup:header-sub")
    except Exception:
        pass
    price_art = fig.text(
        0.982, y1, f"{price:.1f}",
        ha="right", va="center", fontproperties=_fp(spec["price_pt"], "bold"), color=tone, zorder=20,
    )
    try:
        price_art.set_gid("lookup:header-price")
    except Exception:
        pass
    candle_x = 0.90
    try:
        fig.canvas.draw()
        bb = price_art.get_window_extent()
        fw = max(float(fig.bbox.width), 1.0)
        candle_x = (float(bb.x0) - 10.0) / fw - 0.006
    except Exception:
        candle_x = 0.90
    _paint_fig_candle(fig, candle_x, y1, ohlc, tone)
    chg = fig.text(
        0.982, y2,
        f"{arrow} {abs(float(change or 0)):.2f} ({float(pct or 0):+.2f}%)  ｜  {format_close_stamp(stamp)}",
        ha="right", va="center", fontproperties=_fp(spec["chg_pt"], "bold"), color=tone, zorder=20,
    )
    try:
        chg.set_gid("lookup:header-chg")
    except Exception:
        pass


def render_unified_header(fig, **kwargs) -> None:
    """Gate 1 圖卡共用表頭。與 ui_theme 那顆 1920 橫幅分開，避免改到尚未重排的頁。"""
    paint_capsule_header(fig, **kwargs)


def paint_ohlc_strip(fig, text: str, y: float = 0.895) -> None:
    """表頭下方單行快報。技術橫圖用，不壓主圖。"""
    art = fig.text(
        0.018, y, str(text or ""),
        ha="left", va="center", fontproperties=_fp(9.5, "bold"), color="#E2E8F0", zorder=20,
    )
    try:
        art.set_gid("lookup:ticker")
    except Exception:
        pass


def spread_ys(desired, lo: float, hi: float, gap_frac: float = 0.07):
    """1D 推開。任兩點中心距至少是區間高度的 gap_frac。"""
    vals_in = [float(v) for v in desired]
    if not vals_in:
        return []
    span = max(float(hi) - float(lo), 1e-9)
    gap = span * float(gap_frac)
    order = sorted(range(len(vals_in)), key=lambda i: vals_in[i])
    vals = [vals_in[i] for i in order]
    for i in range(1, len(vals)):
        if vals[i] < vals[i - 1] + gap:
            vals[i] = vals[i - 1] + gap
    if vals[-1] > hi:
        shift = vals[-1] - hi
        vals = [v - shift for v in vals]
    if vals[0] < lo:
        shift = lo - vals[0]
        vals = [v + shift for v in vals]
        for i in range(1, len(vals)):
            if vals[i] < vals[i - 1] + gap:
                vals[i] = vals[i - 1] + gap
    if vals[-1] > hi:
        # 放不下就均分在區間內，仍保持間距
        room = max(hi - lo, gap * (len(vals) - 1))
        step = room / max(len(vals) - 1, 1)
        vals = [lo + i * step for i in range(len(vals))]
    out = [0.0] * len(vals_in)
    for rank, i in enumerate(order):
        out[i] = vals[rank]
    return out


def friendly_vol_ylim(vmax: float):
    """成交量軸 0 到 max*1.18，整數友善刻度。"""
    top = max(float(vmax or 0), 1.0) * 1.18
    raw = top / 4.0
    exp = math.floor(math.log10(max(raw, 1.0)))
    scale = 10 ** exp
    step = scale
    for b in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        cand = b * scale
        if cand >= raw * 0.92:
            step = cand
            break
    ticks = []
    v = 0.0
    while v <= top + step * 0.02 and len(ticks) < 8:
        ticks.append(v)
        v += step
    ticks = [t for t in ticks if t <= top + 1e-6]
    if not ticks or ticks[0] != 0:
        ticks = [0.0] + ticks
    return 0.0, float(top), ticks


def extend_right_margin(ax, frac: float = 0.12) -> None:
    """X 軸右側留白，最新 K 不貼牆。"""
    x0, x1 = ax.get_xlim()
    width = max(float(x1) - float(x0), 1.0)
    ax.set_xlim(x0, float(x0) + width * (1.0 + float(frac)))


def paint_circle(ax, x: float, y: float, n: int, color: str, *, s: float = 210) -> None:
    """實心圓＋深黑粗字。主圖與右卡同一套。"""
    ax.scatter(
        [x], [y], s=s, c=color, zorder=25,
        edgecolors=INK, linewidths=0.6, clip_on=False,
    )
    digit = ax.text(
        x, y, str(int(n)), ha="center", va="center",
        fontproperties=_fp(8, "bold"), color=INK, zorder=26, clip_on=False,
    )
    try:
        digit.set_gid("lookup:digit")
    except Exception:
        pass


def paint_anchor(ax, x: float, y: float, color: str) -> None:
    """真實點位上的小圓點，不蓋 K 棒實體。"""
    ax.scatter(
        [x], [y], s=18, c=color, zorder=8,
        edgecolors=color, linewidths=0, clip_on=False,
    )


def place_right_leaders(ax, items, *, gap_frac: float = 0.07, hug_px: float = 0) -> None:
    """編號圓圈放進右側留白，同色細線連回錨點。items: n, color, x, y。

    hug_px>0：圓圈先貼真實價位，只有螢幕間距小於這個像素才微推，引線接近水平。
    """
    if not items or ax is None:
        return
    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    span = max(float(y1) - float(y0), 1e-9)
    x_c = float(x1) - (float(x1) - float(x0)) * 0.035
    if hug_px:
        gap_data = span * 0.012
        try:
            ax.figure.canvas.draw()
            bb = ax.get_window_extent()
            gap_data = float(hug_px) * span / max(float(bb.height), 1.0)
        except Exception:
            gap_data = span * 0.02
        ys = spread_ys(
            [float(it["y"]) for it in items],
            float(y0) + gap_data,
            float(y1) - gap_data,
            gap_data / span,
        )
    else:
        gap_use = float(gap_frac)
        try:
            ax.figure.canvas.draw()
            bb = ax.get_window_extent()
            gap_use = max(gap_use, 42.0 / max(float(bb.height), 1.0))
        except Exception:
            pass
        ys = spread_ys(
            [float(it["y"]) for it in items],
            float(y0) + span * 0.08,
            float(y1) - span * 0.06,
            gap_use,
        )
    for it, yy in zip(items, ys):
        col = str(it["color"])
        x_hit = float(it["x"])
        y_hit = float(it["y"])
        x_elbow = x_c - (float(x1) - float(x0)) * 0.012
        x_leave = x_c - (float(x1) - float(x0)) * 0.018
        mid_x = (x_leave + x_hit) * 0.5
        seg = ax.plot(
            [x_leave, mid_x, x_hit], [yy, yy, y_hit],
            color=col, lw=1.3, alpha=0.92, zorder=7, solid_capstyle="round",
        )
        try:
            seg[0].set_gid(f"lookup:leader:{float(y_hit):.4f}")
        except Exception:
            pass
        ax.scatter(
            [x_hit], [y_hit], s=36, c=col, zorder=9,
            edgecolors=INK, linewidths=0.8, clip_on=False,
        )
        paint_circle(ax, x_c, yy, int(it["n"]), col)


def apply_volume_axis(ax, vmax: float) -> None:
    """左軸、亮銀灰、整數刻度。"""
    from matplotlib.ticker import FuncFormatter

    _lo, top, ticks = friendly_vol_ylim(vmax)
    ax.set_ylim(0, top)
    ax.set_yticks(ticks)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _p: f"{int(round(v)):,}"))
    ax.yaxis.tick_left()
    ax.tick_params(axis="y", colors=SILVER, labelleft=True, labelright=False, left=True, right=False, pad=2)
    for lab in ax.get_yticklabels():
        lab.set_color(SILVER)
        lab.set_clip_on(False)
        lab.set_zorder(30)
