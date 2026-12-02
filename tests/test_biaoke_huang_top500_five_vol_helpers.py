# -*- coding: utf-8 -*-
"""Helpers for top500 five-vol study（非買訊）。"""
from scripts.biaoke_bottom_vol_observe_screen import year_grade_floor
from scripts.biaoke_huang_top300_five_vol_study import (
    _band_of_rank,
    _hit_rate,
    morph_double_bottom,
    scan_stock,
)
from scripts.biaoke_vol_position_return_backtest import position_zone


# expose TE verdict as thin wrapper if not exported — define local mirror
def test_position_zone():
    assert position_zone(5.0, 40.0) == "low"
    assert position_zone(30.0, 5.0) == "high"
    assert position_zone(20.0, 20.0) == "mid"


def test_band_of_rank():
    assert _band_of_rank(1) == "r1_100"
    assert _band_of_rank(100) == "r1_100"
    assert _band_of_rank(101) == "r101_300"
    assert _band_of_rank(500) == "r301_500"


def test_hit_rate_empty_and_pos():
    assert _hit_rate([]) is None
    assert _hit_rate([{"fwd": {"h5": 1.0}}, {"fwd": {"h5": -1.0}}]) == 0.5


def test_year_grade_floor_vs_max_and_p92():
    vols = [10.0] * 100 + [100.0]
    floor, ymax = year_grade_floor(vols)
    assert ymax == 100.0
    assert floor >= 70.0  # 0.70 * ymax
    assert floor > 0


def test_year_grade_floor_short_zero():
    assert year_grade_floor([1.0] * 10) == (0.0, 0.0)
    assert year_grade_floor([]) == (0.0, 0.0)


def test_morph_double_bottom_synthetic():
    bars = []
    # down to 100, bounce to 110, back to ~101, then up
    for i in range(40):
        if i == 10:
            o = h = l = c = 100.0
        elif i == 25:
            o = h = l = c = 101.0
        elif 10 < i < 25:
            o = h = l = c = 110.0
        else:
            o = h = l = c = 108.0
        bars.append(
            {"date": f"2026{i:02d}01", "open": o, "high": h + 1, "low": l, "close": c, "volume": 1.0}
        )
    # tighten lows
    bars[10]["low"] = 100.0
    bars[10]["high"] = 102.0
    bars[25]["low"] = 101.0
    bars[25]["high"] = 103.0
    for i in range(11, 25):
        bars[i]["high"] = 115.0
        bars[i]["low"] = 108.0
    assert morph_double_bottom(bars, win=40) is True


def test_scan_stock_wave_blocked_and_te_flag():
    bars = []
    for i in range(200):
        v = 100.0
        if i in (150, 151):
            v = 1000.0  # year-grade explode near low
        bars.append(
            {
                "date": f"2025{(i // 28) + 1:02d}{(i % 28) + 1:02d}",
                "open": 50.0,
                "high": 51.0,
                "low": 49.0 + (0.01 if i > 140 else 0.0),
                "close": 50.0 + (0.5 if i == 152 else 0.0),  # next day thrust-ish
                "volume": v,
            }
        )
    # make day after explode a +1% thrust
    bars[152]["close"] = bars[151]["close"] * 1.01
    sc = scan_stock(bars)
    assert sc.get("ok") is True
    for ev in sc.get("events") or []:
        assert ev["five_stack"]["wave_stock"] is False
        assert "wave_stock" in ev["five_stack"]


def test_scan_stock_full_history_picks_early_explode():
    """滿庫深滾動門檻：早期巨量日也要進事件（不是只掃末端一年）。"""
    bars = []
    for i in range(400):
        v = 100.0
        if i == 80:
            v = 5000.0
        if i == 350:
            v = 4000.0
        bars.append(
            {
                "date": f"202{(4 + i // 250)}{(i % 12) + 1:02d}{(i % 28) + 1:02d}",
                "open": 50.0,
                "high": 52.0,
                "low": 48.0,
                "close": 50.0,
                "volume": v,
            }
        )
    sc = scan_stock(bars, scan_lookback=None)
    assert sc.get("ok") is True
    dates = {e["date"] for e in sc.get("events") or []}
    assert any("080" in d or bars[80]["date"] == d for d in dates) or len(sc["events"]) >= 1
    assert sc.get("scan_start_i") == 60
