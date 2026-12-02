# -*- coding: utf-8 -*-
from scripts.biaoke_huang_wave_practice_drill import (
    confront_level,
    five_cross_from_flags,
    next_day_thrust,
)


def _bars():
    # synthetic official-like bars
    return [
        {"date": "20261120", "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1},
        {"date": "20261121", "open": 100, "high": 102, "low": 98, "close": 101, "volume": 1},
        {"date": "20261124", "open": 101, "high": 105, "low": 100, "close": 104, "volume": 1},
        {"date": "20261125", "open": 104, "high": 106, "low": 103, "close": 105, "volume": 1},
        {"date": "20261126", "open": 105, "high": 107, "low": 104, "close": 106, "volume": 1},
    ]


def test_confront_hit_when_range_touches_level():
    r = confront_level(_bars(), level=100.0, from_day="20261120", window=10)
    assert r["verdict"] in ("hit", "partial")
    assert r["first_touch"]


def test_confront_miss_when_far_from_level():
    r = confront_level(_bars(), level=50.0, from_day="20261120", window=10)
    assert r["verdict"] == "miss"


def test_five_cross_requires_wave_and_ge3():
    assert five_cross_from_flags(wave=True, morph=True, vol=True, keyk=False, fractal=False)[
        "is_cross"
    ]
    assert not five_cross_from_flags(
        wave=False, morph=True, vol=True, keyk=True, fractal=True
    )["is_cross"]
    assert not five_cross_from_flags(
        wave=True, morph=False, vol=False, keyk=False, fractal=False
    )["is_cross"]


def test_next_day_thrust_pct():
    pct = next_day_thrust(_bars(), "20261124")
    assert pct is not None
    assert abs(pct - (105 / 104 - 1) * 100) < 1e-6
