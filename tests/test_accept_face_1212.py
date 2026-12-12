# -*- coding: utf-8 -*-
"""2026-12-12 橫式驗收：距現價正負號、季別不黏成 1144、股名不重複代號。"""
import inspect
import sqlite3

from exit_dual_scenario import _header_identity, _stock_name, _vs_level_pct
from intraday_open_close_chart import _display_name, _paint_range_bars
from value_fund_panels import _roc_season
from vol_zone_chart import zone_dist_pct


def test_distance_sign_uses_spot_as_base():
    assert _vs_level_pct(680, 633.8) < 0
    assert _vs_level_pct(3915, 4515) > 0
    assert _vs_level_pct(561, 589) > 0
    assert zone_dist_pct(589, 561) > 0
    assert zone_dist_pct(400, 561) < 0


def test_roc_season_has_no_extra_four():
    label = _roc_season(2025, 3)
    assert label == "114 Q3"
    assert "1144" not in label
    assert "11444" not in label


def test_display_name_does_not_repeat_code():
    assert _display_name("2408", "2408") == "2408"
    assert _display_name("2408", "2408 南亞科") == "南亞科"
    assert "24082408" not in f"2408 {_display_name('2408', '2408 南亞科')}"


def test_exit_header_reads_universe_when_directory_has_only_the_code(tmp_path):
    db = tmp_path / "n.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE stock_universe(stock_id TEXT, stock_name TEXT)")
    conn.execute("INSERT INTO stock_universe VALUES ('2408', '南亞科')")
    conn.execute("CREATE TABLE stock_directory(stock_id TEXT, stock_name TEXT)")
    conn.execute("INSERT INTO stock_directory VALUES ('2408', '2408')")
    conn.commit()
    conn.close()
    assert _stock_name(str(db), "2408") == "南亞科"
    assert _header_identity("2408", "", str(db)) == "2408 南亞科"
    assert _header_identity("7717", "萊德光電-KY") == "7717 萊德光電-KY"


def test_exit_face_keeps_name_and_moves_capsules_off_candles():
    import exit_dual_scenario

    src = inspect.getsource(exit_dual_scenario.render_exit_dual_png)
    assert "as_of {as_of}" not in src
    assert "收盤" in src
    assert "出場｜中繼箱底" not in src
    assert "#CBD5E1" in src
    assert "#1E293B" in src
    assert "#FB7185" in src and "#34D399" in src


def test_intraday_grid_is_slate_and_range_tick_stays_in_bar():
    import intraday_open_close_chart as ioc

    grid = inspect.getsource(ioc._paint_quote_grid)
    assert 'y + cell_h * 0.84' in grid
    assert 'y + cell_h * 0.24' in grid
    assert 'DN = "#34D399"' in grid
    assert 'PAPER = "#0F172A"' in grid
    bars = inspect.getsource(ioc._paint_range_bars)
    assert "yb - 0.002" not in bars
    assert "季均量" in grid
    assert "#38BDF8" in bars


def test_face_1279_followup_contrast():
    import exit_dual_scenario
    import intraday_open_close_chart as ioc
    import inspect

    ex = inspect.getsource(exit_dual_scenario.render_exit_dual_png)
    assert "括號＝距現價%" in ex
    assert "（距現價" not in ex
    assert 'f" ({vs_m:+.1f}%)"' in ex
    assert "#C084FC" in inspect.getsource(exit_dual_scenario._exit_dual_focus_levels)
    assert "#FF7A85" in ex and "#4ADE80" in ex
    grid = inspect.getsource(ioc._paint_quote_grid)
    assert 'qavg_col = "#38BDF8"' in grid
    assert "季均量" in grid
    labels = inspect.getsource(ioc._paint_smart_level_labels)
    assert '"#FF7A85"' in labels
    bars = inspect.getsource(ioc._paint_range_bars)
    assert 'RULE = "#1E293B"' in bars
    labels = inspect.getsource(ioc._paint_smart_level_labels)
    assert '"open": "#E2E8F0"' in labels


def test_exit_close_legend_and_range_thumbs_stay_readable():
    import exit_dual_scenario

    src = inspect.getsource(exit_dual_scenario.render_exit_dual_png)
    assert '"#F8FAFC", f"收' in src
    assert '"#212121", f"收' not in src
    bars = inspect.getsource(_paint_range_bars)
    assert 'color="#0F172A"' in bars
    assert 'facecolor="#FFFFFF"' in bars
