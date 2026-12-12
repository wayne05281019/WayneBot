"""四張直立卡的 1080×1920 全圖。頂欄走 ui_theme，波浪圖不經過這裡。"""
from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo

from ui_theme import (
    CANVAS,
    INK,
    LABEL,
    MUTED,
    SURFACE,
    SURFACE_RIM,
    ZEBRA_EVEN,
    ZEBRA_ODD,
    cjk_font,
    render_unified_header,
    standard_figure,
)

_TZ = ZoneInfo("Asia/Taipei")
_STOCK = {
    "sid": "7717",
    "name": "萊德光電-KY",
    "market": "TWO",
    "chain": "電子上游",
    "fine": "LED照明及光元件",
}


def _stamp_when():
    return datetime(2026, 12, 11, 13, 30, tzinfo=_TZ)


def _header(fig, module: str, price: float, change: float, pct: float) -> None:
    render_unified_header(
        fig,
        stock=_STOCK,
        module=module,
        price=price,
        change=change,
        pct=pct,
        when=_stamp_when(),
        closed=True,
    )


def _soft(kind: str) -> tuple:
    if kind == "up":
        return "#3F1D2E", "#FB7185"
    if kind == "down":
        return "#063E34", "#34D399"
    if kind == "warn":
        return "#3F3208", "#FBBF24"
    return SURFACE, INK


def render_temp_portrait(
    rows: list, save_path: str, *, price: float, change: float, pct: float, footer: str = ""
) -> str:
    """20 列溫度表。整張深底，標題列與表頭不再留白。"""
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyBboxPatch, Rectangle

    fig = standard_figure("portrait")
    _header(fig, "20日溫度表", price, change, pct)
    ax = fig.add_axes((0.03, 0.02, 0.94, 0.90))
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 100)
    ax.axis("off")
    ax.set_facecolor(CANVAS)
    headers = ["日期", "收盤", "漲跌%", "獲利", "預警", "升降", "溫度計", "月乖離", "120日量", "480日量"]
    weights = [10, 9, 10, 10, 10, 11, 10, 9, 10.5, 10.5]
    span = 100.0
    xs = [0.0]
    total = sum(weights)
    for w in weights:
        xs.append(xs[-1] + span * w / total)
    title_y = 96
    ax.add_patch(Rectangle((0, title_y - 3.2), 100, 4.6, facecolor="#0F172A", edgecolor="none", zorder=2))
    ax.text(1.2, title_y, "過去 20 天記錄", fontproperties=cjk_font(True), fontsize=13,
            color=INK, va="center", zorder=3)
    ax.text(28, title_y, "最右欄＝480日量", fontproperties=cjk_font(False), fontsize=11,
            color=LABEL, va="center", zorder=3)
    hdr_top = title_y - 3.6
    hdr_h = 3.4
    for i, name in enumerate(headers):
        ax.add_patch(Rectangle((xs[i], hdr_top - hdr_h), xs[i + 1] - xs[i], hdr_h,
                               facecolor=SURFACE, edgecolor="#334155", lw=0.4, zorder=2))
        ax.text((xs[i] + xs[i + 1]) / 2, hdr_top - hdr_h / 2, name,
                fontproperties=cjk_font(True), fontsize=10.6, color=INK, ha="center", va="center", zorder=3)
    body_top = hdr_top - hdr_h
    foot_h = 4.2 if footer else 0.0
    body_h = (body_top - foot_h) / max(len(rows), 1)
    peak = None
    for row in rows:
        try:
            peak = max(peak or float(row["close"]), float(row["close"]))
        except (TypeError, ValueError):
            pass
    for n, row in enumerate(rows):
        y1 = body_top - (n + 1) * body_h
        zebra = ZEBRA_EVEN if n % 2 == 0 else ZEBRA_ODD
        date = str(row.get("date") or "")
        try:
            if peak is not None and abs(float(row["close"]) - peak) < 1e-6:
                date = "★" + date
        except (TypeError, ValueError):
            pass
        vals = [
            date, row.get("close_txt"), row.get("chg"), row.get("profit"), row.get("alert"),
            row.get("trend"), row.get("temp"), row.get("bias"), row.get("v120"), row.get("v480"),
        ]
        kinds = ["", "", "", row.get("profit_k"), row.get("alert_k"), row.get("trend_k"),
                 row.get("temp_k"), row.get("bias_k"), "", ""]
        for i, val in enumerate(vals):
            ax.add_patch(Rectangle((xs[i], y1), xs[i + 1] - xs[i], body_h,
                                   facecolor=zebra, edgecolor="#334155", lw=0.3, zorder=2))
            kind = kinds[i] if i < len(kinds) else ""
            text = str(val or "—")
            color = INK
            if kind:
                bg, color = _soft(kind)
                pad_x = (xs[i + 1] - xs[i]) * 0.1
                pad_y = body_h * 0.18
                ax.add_patch(FancyBboxPatch(
                    (xs[i] + pad_x, y1 + pad_y),
                    max((xs[i + 1] - xs[i]) - 2 * pad_x, 0.4),
                    max(body_h - 2 * pad_y, 0.3),
                    boxstyle="round,pad=0.08",
                    facecolor=bg, edgecolor="none", zorder=3,
                ))
            ax.text((xs[i] + xs[i + 1]) / 2, y1 + body_h / 2, text,
                    fontproperties=cjk_font(True),
                    fontsize=10.6, color=color, ha="center", va="center", zorder=4)
    if footer:
        ax.text(50, 1.6, footer, fontproperties=cjk_font(False), fontsize=10.6,
                color=LABEL, ha="center", va="center", zorder=4)
    fig.savefig(save_path, dpi=150)
    plt.close(fig)
    return save_path


_TONE = {"up": "#FB7185", "dn": "#34D399", "warn": "#FBBF24", "ink": INK}


def _tone(name: str) -> str:
    return _TONE.get(name or "ink", INK)


def render_space_portrait(
    blocks: list, rows: list, save_path: str, *, price: float, change: float, pct: float, footer: str = ""
) -> str:
    """上半 2×2，下半 7 列雙欄。每格主數字加附註。"""
    from matplotlib.patches import FancyBboxPatch, Rectangle

    fig = standard_figure("portrait")
    _header(fig, "空間位置與基本面", price, change, pct)
    ax = fig.add_axes((0.04, 0.02, 0.92, 0.90))
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 100)
    ax.axis("off")
    ax.set_facecolor(CANVAS)
    gap = 2.0
    bw = (100 - gap) / 2
    bh = 15.2
    top = 98
    for i, block in enumerate(blocks[:4]):
        col = i % 2
        row = i // 2
        x = col * (bw + gap)
        y = top - (row + 1) * (bh + gap)
        ax.add_patch(FancyBboxPatch(
            (x, y), bw, bh, boxstyle="round,pad=0.15,rounding_size=0.6",
            facecolor=SURFACE, edgecolor=SURFACE_RIM, lw=0.48, zorder=2,
        ))
        ax.text(x + 1.6, y + bh - 2.6, str(block.get("k") or ""),
                fontproperties=cjk_font(False), fontsize=11, color=LABEL, va="center", zorder=3)
        ax.text(x + 1.6, y + bh * 0.50, str(block.get("v") or "—"),
                fontproperties=cjk_font(True), fontsize=13, color=_tone(block.get("tone")),
                va="center", zorder=3)
        if block.get("sub"):
            ax.text(x + 1.6, y + 2.2, str(block["sub"]),
                    fontproperties=cjk_font(False), fontsize=11,
                    color=_tone(block.get("sub_tone")) if block.get("sub_tone") else LABEL,
                    va="center", zorder=3)
    foot = 5.2 if footer else 1.2
    y0 = top - 2 * (bh + gap) - 1.2
    rh = (y0 - foot) / 7
    for i, row in enumerate(rows[:7]):
        y = y0 - (i + 1) * rh
        bg = ZEBRA_EVEN if i % 2 == 0 else ZEBRA_ODD
        ax.add_patch(Rectangle((0, y), 100, rh - 0.35, facecolor=bg, edgecolor=SURFACE_RIM, lw=0.48, zorder=2))
        for side, cell in ((0, row[0]), (1, row[1])):
            x = 1.4 if side == 0 else 51.4
            w = 47
            ax.text(x, y + rh * 0.68, str(cell.get("k") or ""),
                    fontproperties=cjk_font(False), fontsize=11, color=LABEL, va="center", ha="left", zorder=3)
            ax.text(x + w, y + rh * 0.68, str(cell.get("v") or "—"),
                    fontproperties=cjk_font(True), fontsize=12, color=_tone(cell.get("tone")),
                    va="center", ha="right", zorder=3)
            if cell.get("note"):
                ax.text(x, y + rh * 0.28, str(cell["note"]),
                        fontproperties=cjk_font(False), fontsize=11,
                        color=_tone(cell.get("note_tone")) if cell.get("note_tone") else LABEL,
                        va="center", ha="left", zorder=3)
    if footer:
        ax.add_patch(FancyBboxPatch(
            (0, 0.3), 100, 3.8, boxstyle="round,pad=0.1,rounding_size=0.4",
            facecolor=SURFACE, edgecolor=SURFACE_RIM, lw=0.48, zorder=2,
        ))
        ax.text(50, 2.2, footer, fontproperties=cjk_font(False), fontsize=11,
                color=LABEL, ha="center", va="center", zorder=4)
    fig.savefig(save_path, dpi=150)
    import matplotlib.pyplot as plt
    plt.close(fig)
    return save_path


def render_industry_portrait(stock_id: str, db_path: str, save_path: str, *, price: float, change: float, pct: float) -> str:
    """產業說明縮進 1080×1920，上面加同一條頂欄。"""
    import tempfile

    from PIL import Image, ImageDraw, ImageFont

    from industry_card import render_industry_png
    from wayne_navigator import _weight_font_path

    fd, tmp = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    render_industry_png(
        stock_id, db_path, tmp, allow_fetch=False, px_scale=1,
        hide_banner=True, close_override=price, close_asof="20261211",
    )
    src = Image.open(tmp).convert("RGB")
    canvas = Image.new("RGB", (1080, 1920), CANVAS)
    draw = ImageDraw.Draw(canvas)
    font_b = ImageFont.truetype(_weight_font_path(860), 32)
    font = ImageFont.truetype(_weight_font_path(560), 22)
    mono = ImageFont.truetype(os.path.join(os.path.dirname(__file__), "fonts", "JetBrainsMono-Bold.ttf"), 32)
    draw.text((28, 18), "7717 萊德光電-KY", font=font_b, fill=INK)
    draw.text((28, 58), "上櫃｜電子上游｜LED照明及光元件", font=font, fill=LABEL)
    draw.text((28, 88), "產業說明｜2026/12/11 收盤", font=font, fill=LABEL)
    arrow = "▲" if change >= 0 else "▼"
    px = f"{price:.1f}"
    move = f"{arrow} {abs(change):.2f} ({pct:+.2f}%)"
    draw.text((1080 - 28 - draw.textlength(px, font=mono), 22), px, font=mono, fill=INK)
    font_m = ImageFont.truetype(os.path.join(os.path.dirname(__file__), "fonts", "JetBrainsMono-Regular.ttf"), 22)
    color = "#34D399" if change < 0 else "#FB7185"
    draw.text((1080 - 28 - draw.textlength(move, font=font_m), 78), move, font=font_m, fill=color)
    room_h = 1920 - 130
    fitted = src.resize((1080, room_h), Image.Resampling.LANCZOS) if src.size != (1080, room_h) else src
    if src.height > room_h or src.width != 1080:
        scale = min(1080 / src.width, room_h / src.height)
        nw, nh = int(src.width * scale), int(src.height * scale)
        fitted = src.resize((nw, nh), Image.Resampling.LANCZOS)
        ox = (1080 - nw) // 2
        oy = 130 + (room_h - nh) // 2
        canvas.paste(fitted, (ox, oy))
    else:
        canvas.paste(src, (0, 130))
    canvas.save(save_path)
    try:
        os.remove(tmp)
    except OSError:
        pass
    return save_path
