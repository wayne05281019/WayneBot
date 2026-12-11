import random

import pytest

from scenario_forecast_chart import (
    _AXIS_MIN_DY,
    _AXIS_Y_HI,
    _AXIS_Y_LO,
    _INV_COL,
    _stagger_levels,
    merge_axis_labels,
    spread_label_ys,
)


def test_merge_same_price_target_and_condition():
    out = merge_axis_labels([(739.0, "前高確認 739.0", "#FB923C"), (739.0, "帶量站穩才認(5) 739.0", "#FACC15")])
    assert out == [(739.0, "前高確認／帶量站穩才認(5) 739.0", "#FB923C")]


def test_merge_within_03pct_keeps_both_prices_and_top_priority_style():
    out = merge_axis_labels([(705.0, "4-b確認 705.0", "#F87171"), (703.5, "失效線 703.5", _INV_COL)])
    assert len(out) == 1
    y, text, col = out[0]
    assert col == _INV_COL and y == 703.5
    assert "703.5" in text and "705.0" in text


def test_merge_close_beats_defense_style():
    out = merge_axis_labels([(682.0, "防守 682.0", "#FFE600"), (682.0, "當前收盤 682.0", "#ffffff")])
    assert out[0][2] == "#ffffff"


def test_no_merge_beyond_03pct():
    out = merge_axis_labels([(37.2, "前高確認 37.2", "#fff"), (37.35, "W5 37.35", "#fff")])
    assert len(out) == 2


@pytest.mark.parametrize("seed", range(8))
def test_spread_dense_labels_min_gap_and_bounds(seed):
    rnd = random.Random(seed)
    orig = [rnd.uniform(0.0, 1.0) for _ in range(rnd.randint(2, 12))]
    orig += [0.5, 0.501, 0.502]
    ys = spread_label_ys(orig)
    s = sorted(ys)
    assert min(b - a for a, b in zip(s, s[1:])) >= _AXIS_MIN_DY - 1e-9
    assert _AXIS_Y_LO - 1e-9 <= s[0] and s[-1] <= _AXIS_Y_HI + 1e-9


def test_spread_keeps_order_and_isolated_label_in_place():
    ys = spread_label_ys([0.30, 0.31, 0.70])
    assert ys[0] < ys[1]
    assert ys[2] == pytest.approx(0.70)


def test_spread_top_cluster_pushed_down_under_096():
    ys = spread_label_ys([0.99, 0.985, 0.98, 0.975])
    s = sorted(ys)
    assert s[-1] <= _AXIS_Y_HI + 1e-9
    assert min(b - a for a, b in zip(s, s[1:])) >= _AXIS_MIN_DY - 1e-9


def test_stagger_levels_uses_box_height_gap():
    out = _stagger_levels([(43.39, "W5_0.618x 43.39", "#fff"), (46.84, "W5_1.00x 46.84", "#fff"),
                           (37.2, "前高確認 37.2", "#fff"), (37.21, "4-b 37.2", "#fff")], 14.0, 49.0)
    assert len(out) == 3
    ys = sorted(yy for _, yy, _, _ in out)
    assert min(b - a for a, b in zip(ys, ys[1:])) >= (49.0 - 14.0) * 0.044 - 1e-9


def test_merge_keeps_close_price_first_when_prices_differ():
    out = merge_axis_labels([
        (24.13, "W5_0.618×(0→3) 24.13", "#F87171"),
        (24.2, "當前收盤 24.2", "#ffffff"),
    ])
    assert out == [(24.2, "當前收盤 24.2｜W5_0.618×(0→3) 24.13", "#ffffff")]
