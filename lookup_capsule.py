# -*- coding: utf-8 -*-
"""查股橫圖共用表頭與圓圈數字。款式 A。不准改買賣公式。"""
from __future__ import annotations

IVORY = "#F8FAFC"
AMBER = "#FBBF24"
SILVER = "#CBD5E1"
UP = "#FF7A85"
DN = "#4ADE80"
INK = "#0F172A"
CIRCLES = "①②③④⑤⑥"


def dist_pct(level: float, close: float) -> float:
    """點位相對現價。在現價下方為負。"""
    if not close:
        return 0.0
    return (float(level) - float(close)) / float(close) * 100.0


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
) -> None:
    """左兩行股名與產業，右兩行現價與漲跌。現價、漲跌、今K 同色。"""
    from wayne_navigator import _fp

    tone = UP if change > 0 else DN if change < 0 else SILVER
    arrow = "▲" if change > 0 else "▼" if change < 0 else "－"
    title = fig.text(
        0.025, 0.955, f"{sid} {name}",
        ha="left", va="center", fontproperties=_fp(15, "bold"), color=IVORY, zorder=21,
    )
    theme_s = str(theme or "").strip()
    if theme_s:
        try:
            fig.canvas.draw()
            bb = title.get_window_extent()
            star_x = min(0.62, float(bb.x1) / max(float(fig.bbox.width), 1.0) + 0.008)
        except Exception:
            star_x = 0.36
        fig.text(
            star_x, 0.955, f"★{theme_s}",
            ha="left", va="center", fontproperties=_fp(15, "bold"), color=AMBER, zorder=22,
        )
    fig.text(
        0.025, 0.905, line2,
        ha="left", va="center", fontproperties=_fp(10, "bold"), color=SILVER, zorder=20,
    )
    fig.text(
        0.975, 0.955, f"今K  {price:.1f}",
        ha="right", va="center", fontproperties=_fp(16, "bold"), color=tone, zorder=20,
    )
    fig.text(
        0.975, 0.905,
        f"{arrow} {abs(change):.2f} ({pct:+.2f}%)  ｜  {stamp}",
        ha="right", va="center", fontproperties=_fp(10, "bold"), color=tone, zorder=20,
    )


def paint_circle(ax, x: float, y: float, n: int, color: str) -> None:
    """主圖線端的圓圈數字。n 從 1 起。"""
    from wayne_navigator import _fp

    glyph = str(n)
    ax.scatter(
        [x], [y], s=160, c=color, zorder=25,
        edgecolors=INK, linewidths=0.4, clip_on=False,
    )
    ax.text(
        x, y, glyph, ha="center", va="center",
        fontproperties=_fp(7.5, "bold"), color=INK, zorder=26, clip_on=False,
    )
