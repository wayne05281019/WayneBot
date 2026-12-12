# -*- coding: utf-8 -*-
"""2026-12-12 驗收：距現價正負號、中線警戒必在現價下、季別不黏成 1144、股名不重複代號。"""
from types import SimpleNamespace

from exit_dual_scenario import _vs_level_pct
from vol_zone_chart import zone_dist_pct
from intraday_open_close_chart import _display_name
from scenario_forecast_chart import _scenario_arrow_text
from value_fund_panels import _roc_season
from wave_plan_v7 import _dual_switch_lines


def test_distance_sign_uses_spot_as_base():
    assert _vs_level_pct(680, 633.8) < 0
    assert _vs_level_pct(3915, 4515) > 0
    assert _vs_level_pct(561, 589) > 0
    below = (633.8 / 680 - 1.0) * 100
    assert abs(_vs_level_pct(680, 633.8) - round(below, 1)) < 0.05
    assert zone_dist_pct(589, 561) > 0
    assert zone_dist_pct(400, 561) < 0


def test_midline_alert_stays_under_spot():
    res = SimpleNamespace(
        mode="IMPULSE_BULL",
        wave4_state=SimpleNamespace(confirm_price=739),
        vol_zone=("12/02", 650.0, 729.0),
        defense_level=(615.6, "防守"),
        invalidation_price=575.0,
    )
    lines = _dual_switch_lines(res, 680.0)
    mid = next(s for s in lines if s.startswith("②"))
    assert "729" not in mid
    assert "跌破" in mid
    assert "615.6" in mid or "650" in mid
    high_only = SimpleNamespace(
        mode="IMPULSE_BULL",
        wave4_state=None,
        vol_zone=("12/02", 590.0, 594.0),
        defense_level=None,
        plan=None,
        dual_scenario=None,
        invalidation_price=520.0,
    )
    mid2 = next(s for s in _dual_switch_lines(high_only, 561.0) if s.startswith("②"))
    assert "594" not in mid2
    assert "緊盯最終失效線" in mid2
    with_floor = SimpleNamespace(
        mode="IMPULSE_BULL",
        wave4_state=None,
        vol_zone=("10/29", 584.0, 594.0),
        defense_level=None,
        plan=SimpleNamespace(trail_stop=522.8),
        dual_scenario=SimpleNamespace(pivot_price=522.0),
        invalidation_price=417.5,
    )
    mid3 = next(s for s in _dual_switch_lines(with_floor, 561.0) if s.startswith("②"))
    assert "522.8" in mid3
    assert "594" not in mid3
    assert "-" in mid3.split("：", 1)[0]


def test_roc_season_has_no_extra_four():
    label = _roc_season(2025, 3)
    assert label == "114 Q3"
    assert "1144" not in label
    assert "11444" not in label
    assert _roc_season(2025, 4) == "114 Q4"


def test_display_name_does_not_repeat_code():
    assert _display_name("2408", "2408") == "2408"
    assert _display_name("2408", "2408 南亞科") == "南亞科"
    assert _display_name("2408", "南亞科") == "南亞科"
    assert "24082408" not in f"2408 {_display_name('2408', '2408 南亞科')}"


def test_scenario_arrow_keeps_a_space_before_price():
    br = SimpleNamespace(rising=True, role="PRIMARY")
    text = _scenario_arrow_text(br, 307.3, [320.0])
    assert "主劇本 守 307.3" in text.split("\n")[0]
    assert "307.d" not in text
