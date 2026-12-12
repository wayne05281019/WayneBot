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
    if kind == "flat":
        return "#64748B", "#F8FAFC"
    return SURFACE, INK


def range_bands_from_bars(bars, price: float, windows=(10, 20, 30, 60)):
    """bars 由舊到新，每根 (high, low)。距高＝現價／高−1，距低＝現價／低−1。"""
    px = float(price)
    out = []
    for n in windows:
        w = list(bars)[-int(n):]
        if len(w) < int(n):
            continue
        hi = max(float(h) for h, _lo in w)
        lo = min(float(lo) for _h, lo in w)
        out.append({
            "n": int(n),
            "hi": hi,
            "hi_pct": (px / hi - 1.0) * 100.0 if hi else None,
            "lo": lo,
            "lo_pct": (px / lo - 1.0) * 100.0 if lo else None,
        })
    return out


def _px_txt(n: float) -> str:
    return str(int(round(n))) if abs(n - round(n)) < 0.05 else f"{n:.1f}"


def render_temp_portrait(
    rows: list, save_path: str, *, price: float, change: float, pct: float, footer: str = "",
    bands: list | None = None,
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
    weights = [14, 8.5, 9.5, 9.5, 9.5, 10, 9.5, 9, 10, 10]
    span = 100.0
    xs = [0.0]
    total = sum(weights)
    for w in weights:
        xs.append(xs[-1] + span * w / total)
    title_y = 98.4
    ax.add_patch(Rectangle((0, title_y - 3.15), 100, 4.6, facecolor="#0F172A", edgecolor="none", zorder=2))
    ax.text(1.2, title_y, "過去 20 天記錄", fontproperties=cjk_font(True), fontsize=13,
            color=INK, va="center", zorder=3)
    ax.text(1.2, title_y - 2.15, "預警＝20高／10低；升降＝溫度升降（非股價）；最右欄＝480日量",
            fontproperties=cjk_font(False), fontsize=_pt(21),
            color=LABEL, va="center", zorder=3)
    hdr_top = title_y - 3.5
    if bands:
        gap = 1.05
        box_h = 7.15
        box_w = (100.0 - gap * (len(bands) - 1)) / len(bands)
        box_top = hdr_top - box_h
        for i, band in enumerate(bands):
            x = i * (box_w + gap)
            ax.add_patch(FancyBboxPatch(
                (x, box_top), box_w, box_h,
                boxstyle="round,pad=0,rounding_size=0.45",
                facecolor="#1E293B", edgecolor=(148 / 255, 163 / 255, 184 / 255, 0.25),
                linewidth=0.48, zorder=2,
            ))
            cx = x + box_w / 2
            ax.text(cx, box_top + box_h * 0.82, str(band.get("title") or ""),
                    fontproperties=cjk_font(True), fontsize=_pt(21),
                    color="#E2E8F0", ha="center", va="center", zorder=4)
            hi_c = "#34D399" if (band.get("hi_pct") or 0) < 0 else "#FB7185"
            lo_c = "#FB7185" if (band.get("lo_pct") or 0) > 0 else "#34D399"
            ax.text(
                cx, box_top + box_h * 0.50,
                f"{band.get('hi_label') or '高'} {_px_txt(float(band['hi']))} ({band['hi_pct']:+.1f}%)",
                fontproperties=cjk_font(True), fontsize=_pt(21),
                color=hi_c, ha="center", va="center", zorder=4,
            )
            ax.text(
                cx, box_top + box_h * 0.20,
                f"{band.get('lo_label') or '低'} {_px_txt(float(band['lo']))} ({band['lo_pct']:+.1f}%)",
                fontproperties=cjk_font(True), fontsize=_pt(21),
                color=lo_c, ha="center", va="center", zorder=4,
            )
        hdr_top = box_top - 0.35
    hdr_h = 3.4
    for i, name in enumerate(headers):
        ax.add_patch(Rectangle((xs[i], hdr_top - hdr_h), xs[i + 1] - xs[i], hdr_h,
                               facecolor=SURFACE, edgecolor="#334155", lw=0.4, zorder=2))
        ax.text((xs[i] + xs[i + 1]) / 2, hdr_top - hdr_h / 2, name,
                fontproperties=cjk_font(True), fontsize=_pt(22), color=INK, ha="center", va="center", zorder=3)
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
            if text == "No":
                kind = "flat"
            elif i == 2 and text not in ("—", ""):
                if text.startswith(("+", "▲")):
                    kind = "up"
                elif text.startswith(("-", "▼")):
                    kind = "down"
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
            vol = str(row.get("vol_txt") or "") if i == 0 else ""
            if vol:
                ax.text((xs[i] + xs[i + 1]) / 2, y1 + body_h * 0.66, text,
                        fontproperties=cjk_font(True),
                        fontsize=_pt(21), color=color, ha="center", va="center", zorder=4)
                ax.text((xs[i] + xs[i + 1]) / 2, y1 + body_h * 0.30, vol,
                        fontproperties=cjk_font(True),
                        fontsize=_pt(21), color="#E2E8F0", ha="center", va="center", zorder=4)
            else:
                ax.text((xs[i] + xs[i + 1]) / 2, y1 + body_h / 2, text,
                        fontproperties=cjk_font(True),
                        fontsize=_pt(23), color=color, ha="center", va="center", zorder=4)
    if footer:
        ax.text(50, 1.6, footer, fontproperties=cjk_font(False), fontsize=_pt(22),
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
    """上半 2×2，下半 7 列斑馬。主數字 40px 以上，附註 23px。"""
    from matplotlib.patches import FancyBboxPatch, Rectangle

    _ = (blocks, rows)
    fig = standard_figure("portrait")
    _header(fig, "空間位置與基本面", price, change, pct)
    rim = (148 / 255, 163 / 255, 184 / 255, 0.25)
    ax = fig.add_axes((28 / 1080, 16 / 1920, (1080 - 56) / 1080, (1920 - 130 - 32) / 1920))
    W, H = 1024.0, 1758.0
    ax.set_xlim(0, W)
    ax.set_ylim(0, H)
    ax.axis("off")
    ax.set_facecolor(CANVAS)
    gap = 14.0
    bw = (W - gap) / 2
    cw = (W - 2 * gap) / 3
    top_h = 248.0
    low_h = 168.0
    y_top = H - top_h

    def card(x, y, w, h):
        ax.add_patch(FancyBboxPatch(
            (x, y), w, h, boxstyle="round,pad=0,rounding_size=14",
            facecolor=SURFACE, edgecolor=rim, linewidth=0.5, zorder=2,
        ))

    def txt(x, y, s, px, color, *, bold=False, ha="left"):
        ax.text(
            x, y, s, fontproperties=cjk_font(bold), fontsize=_pt(px),
            color=color, ha=ha, va="center", zorder=4,
        )

    card(0, y_top, cw, top_h)
    card(cw + gap, y_top, cw, top_h)
    card(2 * (cw + gap), y_top, cw, top_h)
    txt(18, y_top + top_h - 32, "20日高", 24, "#E2E8F0")
    txt(18, y_top + top_h - 96, "726", 44, INK, bold=True)
    ax.add_patch(FancyBboxPatch(
        (16, y_top + 28), cw - 32, 46, boxstyle="round,pad=0,rounding_size=12",
        facecolor="#063E34", edgecolor="none", zorder=3,
    ))
    txt(16 + (cw - 32) / 2, y_top + 51, "距20高 -6.1%", 24, "#34D399", bold=True, ha="center")

    xm = cw + gap + 16
    txt(xm, y_top + top_h - 32, "月空間", 24, "#E2E8F0")
    txt(xm, y_top + top_h - 84, "57%", 40, INK, bold=True)
    txt(xm, y_top + top_h - 124, "(月高739)", 24, "#E2E8F0")
    txt(xm, y_top + 86, "季空間", 24, "#E2E8F0")
    txt(xm, y_top + 44, "116%", 36, INK, bold=True)
    txt(xm, y_top + 14, "(季高739)", 24, "#E2E8F0")

    xr = 2 * (cw + gap) + 16
    txt(xr, y_top + top_h - 32, "溫度計", 24, "#E2E8F0")
    txt(xr, y_top + top_h - 100, "73.4°C", 44, "#FB7185", bold=True)
    txt(xr, y_top + 62, "120第70名", 23, "#E2E8F0")
    txt(xr, y_top + 28, "480第174名｜截至12/09", 23, "#E2E8F0")

    y_low = y_top - gap - low_h
    card(0, y_low, W, low_h)
    txt(18, y_low + low_h - 36, "120／240低", 24, "#E2E8F0")
    txt(18, y_low + low_h - 96, "323.5／236.43", 40, INK, bold=True)
    txt(18, y_low + 28, "距120低 +110.8%｜距240低 +188.5%", 24, "#FB7185")

    foot_h = 118.0
    matrix_top = y_low - 12
    matrix_bot = foot_h + 12
    rh = (matrix_top - matrix_bot) / 7
    pairs = [
        (("量比", "1.7倍", INK, "12/11 成交 2,014張（均量1,155張）\n12/09 170張（0.2倍）"),
         ("月乖離", "+19.6%", INK, "20日均")),
        (("外資", "-30張", "#34D399", "佔比 -17.6%"),
         ("投信／自營", "0張／+17張", INK, "佔比 0%／+10.0%")),
        (("法人合計", "-13張", "#34D399", "佔比 -7.6%"),
         ("估值", "PE 56.83", INK, "淨值 10.36｜殖利率 0.71%")),
        (("融資餘額", "841張", INK, "使用率 13.54%"),
         ("融券餘額", "17張", INK, "券資比 2.0%｜使用率 0.27%")),
        (("10月營收", "1.34億", "#FB7185", "年增 +168.8%｜月增 +25.7%"),
         ("11月營收", "尚未公告", "#E2E8F0", "9月 1.07億　月增 -13.1%｜年增 +80.3%")),
        (("Q1–Q3累計", "9.28億", "#FB7185", "年增 +36.8%"),
         ("三率與EPS", "毛利 63.9%", INK, "營益 24.3%｜EPS 6.68")),
        (("同業28家", "年增差 +154.6pt", "#FB7185", "毛利差 +42.3pt"),
         ("同鏈年化PE", "291倍 (近季×4)", "#FBBF24", "中位 144倍｜官方PE 56.83")),
    ]
    for i, pair in enumerate(pairs):
        y = matrix_top - (i + 1) * rh
        bg = ZEBRA_EVEN if i % 2 == 0 else ZEBRA_ODD
        ax.add_patch(Rectangle((0, y), W, rh - 6, facecolor=bg, edgecolor=rim, lw=0.5, zorder=2))
        for side, (lab, val, colr, note) in enumerate(pair):
            x = 18 if side == 0 else bw + gap + 18
            right = (bw - 16) if side == 0 else (W - 16)
            txt(x, y + rh * 0.72, lab, 24, "#CBD5E1")
            txt(right, y + rh * 0.72, val, 32, colr, bold=True, ha="right")
            lines = str(note).split("\n")
            if len(lines) == 1:
                txt(x, y + rh * 0.32, lines[0], 23, "#E2E8F0")
            else:
                txt(x, y + rh * 0.42, lines[0], 21, "#E2E8F0")
                txt(x, y + rh * 0.18, lines[1], 21, "#E2E8F0")
    card(0, 0, W, foot_h)
    if footer:
        txt(W / 2, foot_h / 2, footer, 24, INK, bold=True, ha="center")
    else:
        txt(W / 2, foot_h * 0.66, "距大量撐677僅0.7%，短線73.4°C偏熱且同鏈年化偏貴，", 24, INK, bold=True, ha="center")
        txt(W / 2, foot_h * 0.30, "守穩677方有止跌契機。", 24, INK, bold=True, ha="center")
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
