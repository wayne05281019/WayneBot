# -*- coding: utf-8 -*-
"""護眼畫布：只有 1080×1920 與 1920×1080，頂欄文案一致。"""
from __future__ import annotations

from datetime import datetime
from io import BytesIO
from zoneinfo import ZoneInfo

from PIL import Image

from ui_theme import (
    CANVAS,
    CANVAS_EXEMPT,
    NAV_LEGEND_KEEP_ALL,
    SKIN_ONLY,
    DEBUG_PHRASES,
    DPI,
    LANDSCAPE_MIN,
    LANDSCAPE_PX,
    PORTRAIT_MIN,
    PORTRAIT_PX,
    badge_line,
    canvas_spec,
    fit_footer,
    market_zh,
    pixels_ok,
    render_unified_header,
    standard_figure,
)


def _png(fig) -> Image.Image:
    buf = BytesIO()
    fig.savefig(buf, format="png", dpi=DPI, facecolor=fig.get_facecolor())
    buf.seek(0)
    return Image.open(buf)


def test_wave_chart_is_exempt():
    import inspect

    import elliott_wave_engine

    assert CANVAS_EXEMPT == ("elliott_wave_engine.render_wave_forecast_chart",)
    src = inspect.getsource(elliott_wave_engine.render_wave_forecast_chart)
    assert "ui_theme" not in src
    assert "standard_figure" not in src
    assert SKIN_ONLY is True
    # 導航圖頂部圖例維持全部符號與文字，不准改成用到才顯示。
    assert NAV_LEGEND_KEEP_ALL is True


def test_only_two_canvas_sizes():
    port = canvas_spec("portrait")
    land = canvas_spec("landscape")
    assert (port.width, port.height) == PORTRAIT_PX == (1080, 1920)
    assert (land.width, land.height) == LANDSCAPE_PX == (1920, 1080)
    assert port.dpi == land.dpi == 150
    assert port.figsize == (7.2, 12.8)
    assert land.figsize == (12.8, 7.2)
    assert PORTRAIT_MIN["body"] >= 22
    assert PORTRAIT_MIN["body_std"] == 24
    assert PORTRAIT_MIN["foot"] >= 20
    assert LANDSCAPE_MIN["title"] >= 32
    assert LANDSCAPE_MIN["axis"] >= 20
    assert LANDSCAPE_MIN["body"] >= 21
    assert pixels_ok(1080, 1920) and pixels_ok(1920, 1080)
    assert not pixels_ok(1920, 2400)


def test_header_png_and_badges():
    when = datetime(2026, 12, 11, 14, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    stock = {
        "sid": "7717",
        "name": "茂綸",
        "market": "TWO",
        "chain": "電子上游",
        "fine": "LED照明及光元件",
    }
    fig = standard_figure("landscape")
    render_unified_header(
        fig, stock=stock, module="當日分時",
        price=682.0, change=-44.0, pct=-6.06, when=when, closed=True,
    )
    im = _png(fig)
    assert im.size == (1920, 1080)
    # 畫布是深石板，不是純黑
    assert im.getpixel((4, 4))[:3] == (15, 23, 42)
    texts = " ".join(t.get_text() for t in fig.texts)
    assert "7717 茂綸" in texts
    assert badge_line(stock) == "上櫃 ｜ 電子上游 ｜ LED照明及光元件"
    assert "上櫃" in texts and "電子上游" in texts
    assert "TWO" not in texts and "TSE" not in texts and "ROTC" not in texts
    assert "當日分時" in texts
    assert "觀測基準：2026/12/11 (五) 13:30 收盤" in texts
    assert "682.0" in texts
    assert "▼ 44.00 (-6.06%)" in texts
    assert market_zh("ROTC") == "興櫃"
    assert CANVAS == "#0F172A"


def test_portrait_canvas_and_footer_cap():
    fig = standard_figure("card")
    im = _png(fig)
    assert im.size == (1080, 1920)
    assert fit_footer("守住大量撐再看高低卡") == "守住大量撐再看高低卡"
    assert fit_footer("點圖下「價值」→點開打橫看三張") == ""
    long = "這一句超過四十個字就必須被收成一行並且加上省略符號才不會擋到圖"
    assert len(fit_footer(long)) <= 40
    for phrase in DEBUG_PHRASES:
        assert fit_footer(f"結論。{phrase}") == ""
