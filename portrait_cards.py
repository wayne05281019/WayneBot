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


def _pt(px: float) -> float:
    """150dpi 下的字級：px → pt。"""
    return px * 72.0 / 150.0


def render_space_portrait(
    blocks: list, rows: list, save_path: str, *, price: float, change: float, pct: float, footer: str = ""
) -> str:
    """三層戰情：頂部空間、中段溫度／籌碼、下段財務，再加結論條。"""
    from matplotlib.patches import FancyBboxPatch

    fig = standard_figure("portrait")
    _header(fig, "空間位置與基本面", price, change, pct)
    rim = (148 / 255, 163 / 255, 184 / 255, 0.25)
    left = 28 / 1080
    bot = 16 / 1920
    width = (1080 - 56) / 1080
    height = (1920 - 130 - 32) / 1920
    ax = fig.add_axes((left, bot, width, height))
    W, H = 1024.0, 1758.0
    ax.set_xlim(0, W)
    ax.set_ylim(0, H)
    ax.axis("off")
    ax.set_facecolor(CANVAS)
    gap = 16.0
    h1, h2, h4 = 300.0, 500.0, 124.0
    h3 = H - h1 - h2 - h4 - 3 * gap
    y4 = 0.0
    y3 = h4 + gap
    y2 = y3 + h3 + gap
    y1 = y2 + h2 + gap

    def card(x, y, w, h):
        ax.add_patch(FancyBboxPatch(
            (x, y), w, h, boxstyle="round,pad=0,rounding_size=16",
            facecolor=SURFACE, edgecolor=rim, linewidth=0.48, zorder=2,
        ))

    def txt(x, y, s, px, color, *, bold=False, ha="left", va="center"):
        ax.text(x, y, s, fontproperties=cjk_font(bold), fontsize=_pt(px),
                color=color, ha=ha, va=va, zorder=4)

    cw = (W - 2 * gap) / 3
    card(0, y1, cw, h1)
    card(cw + gap, y1, cw, h1)
    card(2 * (cw + gap), y1, cw, h1)
    x0 = 22
    txt(x0, y1 + h1 - 42, "20日高", 22, LABEL)
    txt(x0, y1 + h1 - 110, "726", 40, INK, bold=True)
    cap_y = y1 + 78
    ax.add_patch(FancyBboxPatch(
        (x0, cap_y), 168, 44, boxstyle="round,pad=0,rounding_size=12",
        facecolor="#063E34", edgecolor="none", zorder=3,
    ))
    txt(x0 + 84, cap_y + 22, "距高 -6.1%", 22, "#34D399", bold=True, ha="center")
    txt(x0, y1 + 36, "12/10 收盤高", 22, LABEL)

    xm = cw + gap + 22
    txt(xm, y1 + h1 - 48, "月空間", 22, LABEL)
    txt(xm, y1 + h1 - 118, "57%", 34, "#FBBF24", bold=True)
    txt(xm, y1 + 118, "季空間", 22, LABEL)
    txt(xm, y1 + 52, "116%", 34, "#FB7185", bold=True)

    xr = 2 * (cw + gap) + 22
    txt(xr, y1 + h1 - 48, "120低", 22, LABEL)
    txt(xr, y1 + h1 - 130, "+110.8%", 36, "#FB7185", bold=True)
    txt(xr, y1 + 48, "240低 +188.5%", 24, LABEL)

    hw = (W - gap) / 2
    card(0, y2, hw, h2)
    card(hw + gap, y2, hw, h2)
    txt(22, y2 + h2 - 40, "溫度與量能", 22, LABEL)
    txt(22, y2 + h2 - 108, "73.4°C 偏熱", 38, "#FB7185", bold=True)
    left_rows = [
        ("120日量", "第70名", INK),
        ("480日量", "第174名", INK),
        ("量比", "0.2倍", "#34D399"),
        ("月乖離", "+19.6%", "#FB7185"),
    ]
    for i, (lab, val, colr) in enumerate(left_rows):
        yy = y2 + h2 - 190 - i * 72
        txt(22, yy, lab, 22, LABEL)
        txt(hw - 22, yy, val, 28, colr, bold=True, ha="right")
    txt(22, y2 + 28, "量排名截至 12/09", 22, MUTED)

    rx = hw + gap + 22
    txt(rx, y2 + h2 - 40, "法人與資券", 22, LABEL)
    txt(rx, y2 + h2 - 100, "外資 -30張", 34, "#34D399", bold=True)
    txt(rx, y2 + h2 - 148, "佔比 -7.6%", 22, "#34D399")
    right_rows = [
        ("投信", "0張", INK),
        ("自營", "+17張", "#FB7185"),
        ("法人合計", "-13張", "#34D399"),
        ("融資", "841張（13.54%）", INK),
        ("融券", "17張（0.27%）", INK),
    ]
    for i, (lab, val, colr) in enumerate(right_rows):
        yy = y2 + h2 - 210 - i * 52
        txt(rx, yy, lab, 22, LABEL)
        txt(W - 22, yy, val, 26, colr, bold=True, ha="right")

    inner_gap = 14.0
    ch = (h3 - 2 * inner_gap) / 3
    cy_a = y3 + 2 * (ch + inner_gap)
    cy_b = y3 + (ch + inner_gap)
    cy_c = y3
    card(0, cy_a, W, ch)
    txt(22, cy_a + ch - 32, "營收動能", 22, LABEL)
    txt(22, cy_a + ch - 84, "10月營收", 22, LABEL)
    txt(22, cy_a + ch - 136, "1.34億", 32, INK, bold=True)
    txt(22, cy_a + ch - 184, "年增 +168.8%｜月增 +25.7%", 24, "#FB7185", bold=True)
    txt(22, cy_a + 28, "9月 1.07億　月增 -13.1%｜年增 +80.3%　　Q1–Q3 9.28億　年增 +36.8%", 22, LABEL)

    card(0, cy_b, W, ch)
    txt(22, cy_b + ch - 32, "獲利與同業", 22, LABEL)
    txt(22, cy_b + ch - 84, "毛利率", 22, LABEL)
    txt(22, cy_b + ch - 140, "63.9%", 34, "#FB7185", bold=True)
    txt(W / 2, cy_b + ch - 84, "累計EPS", 22, LABEL)
    txt(W / 2, cy_b + ch - 140, "6.68元", 34, INK, bold=True)
    txt(22, cy_b + 64, "營益率 24.3%", 24, LABEL)
    txt(22, cy_b + 28, "同業28家　年增差 +154.6pt｜毛利差 +42.3pt", 22, "#FB7185")

    card(0, cy_c, W, ch)
    txt(22, cy_c + ch - 32, "估值與同鏈", 22, LABEL)
    txt(22, cy_c + ch - 84, "官方PE（TTM）", 22, LABEL)
    txt(22, cy_c + ch - 140, "56.83", 32, INK, bold=True)
    txt(22, cy_c + 36, "淨值 10.36｜殖利率 0.71%", 22, LABEL)
    txt(W / 2 + 40, cy_c + ch - 84, "同鏈年化PE", 22, LABEL)
    txt(W / 2 + 40, cy_c + ch - 150, "291倍", 36, "#FBBF24", bold=True)
    txt(W / 2 + 40, cy_c + 36, "同業中位 144倍", 24, LABEL)

    ax.add_patch(FancyBboxPatch(
        (0, y4), W, h4, boxstyle="round,pad=0,rounding_size=16",
        facecolor="#0B2744", edgecolor=rim, linewidth=0.48, zorder=2,
    ))
    line = footer or "收682距20高-6.1%，外資賣超，同鏈291倍偏貴。"
    txt(W / 2, y4 + h4 / 2, line, 24, INK, bold=True, ha="center")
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
