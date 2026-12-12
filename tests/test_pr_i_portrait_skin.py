"""PR-I 直立卡換皮：欄位還在、畫布尺寸、波浪檔沒被這層碰到。"""
import inspect

from lookup_flagship_card_html import DPR, VIEW_H, VIEW_W
from ui_theme import PORTRAIT_PX


def test_portrait_canvas_and_flagship_viewport():
    assert PORTRAIT_PX == (1080, 1920)
    assert (VIEW_W, VIEW_H, DPR) == (1080, 1920, 1)


def test_temperature_keeps_nine_columns_and_zebra():
    import wayne_navigator

    src = inspect.getsource(wayne_navigator.render_decision_card_png)
    for col in ("日期", "收盤", "漲跌%", "獲利", "預警", "升降", "溫度計", "月乖離", "120日量", "480日量"):
        assert col in src
    assert "row_i % 2" in src
    assert "FancyBboxPatch" in src


def test_industry_headers_renamed_rows_keep_listing_words():
    import industry_card

    src = inspect.getsource(industry_card.render_industry_png)
    assert '"市場"' in src
    assert "同鏈年化本益比（近季×4）" in src
    # 列上的上市／上櫃／興櫃字還在，只改表頭
    assert "listing" in src


def test_range_bands_use_intraday_high_low():
    from portrait_cards import range_bands_from_bars

    bars = [(100 + i, 90 + i) for i in range(60)]
    # newest high 159, newest low 149; window of 10 is the last 10
    bands = range_bands_from_bars(bars, 150)
    assert [b["n"] for b in bands] == [10, 20, 30, 60]
    ten = bands[0]
    assert ten["hi"] == 159
    assert ten["lo"] == 140
    assert abs(ten["hi_pct"] - (150 / 159 - 1) * 100) < 1e-9
    assert abs(ten["lo_pct"] - (150 / 140 - 1) * 100) < 1e-9
    assert range_bands_from_bars(bars[:9], 150) == []


def test_wave_painter_is_not_skinned():
    import elliott_wave_engine

    src = inspect.getsource(elliott_wave_engine)
    assert "ui_theme" not in src
    assert "standard_figure" not in src
