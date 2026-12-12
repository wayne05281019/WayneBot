# -*- coding: utf-8 -*-
"""2026-12-12 橫式驗收：距現價正負號、季別不黏成 1144、股名不重複代號。"""
from exit_dual_scenario import _vs_level_pct
from intraday_open_close_chart import _display_name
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
