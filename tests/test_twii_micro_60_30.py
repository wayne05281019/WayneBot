"""超近窗上60下30：15分合30分；缺分K才退回舊窗。"""

from __future__ import annotations


def test_aggregate_twii15_to_30_pairs():
    from biaoke_level_learn import _aggregate_twii15_to_30

    rows15 = [
        {
            "date": "20261204",
            "ts": "202612040900",
            "open": 100.0,
            "high": 110.0,
            "low": 95.0,
            "close": 105.0,
            "volume": 1.0,
        },
        {
            "date": "20261204",
            "ts": "202612040915",
            "open": 105.0,
            "high": 112.0,
            "low": 100.0,
            "close": 108.0,
            "volume": 2.0,
        },
        {
            "date": "20261204",
            "ts": "202612041330",
            "open": 90.0,
            "high": 91.0,
            "low": 89.0,
            "close": 90.5,
            "volume": 0.5,
        },
    ]
    got = _aggregate_twii15_to_30(rows15)
    assert len(got) == 2
    first = got[0]
    assert first["ts"] == "202612040900"
    assert first["open"] == 100.0
    assert first["close"] == 108.0
    assert first["high"] == 112.0
    assert first["low"] == 95.0
    assert first["from_15n"] == 2
    last = got[1]
    assert last["ts"] == "202612041330"
    assert last["from_15n"] == 1


def test_super_near_points_to_60_30():
    import inspect

    from biaoke_level_learn import (
        _render_twii_micro_60_30_dark,
        _render_twii_super_near_dark,
    )

    src = inspect.getsource(_render_twii_super_near_dark)
    assert "_render_twii_micro_60_30_dark" in src
    body = inspect.getsource(_render_twii_micro_60_30_dark)
    assert "上＝60分K" in body
    assert "30分" in body
    assert "_load_twii30_day_rows" in body


def test_near_title_marks_daily_vol():
    import inspect

    from biaoke_level_learn import _render_twii_live_dark

    src = inspect.getsource(_render_twii_live_dark)
    assert "近窗・日盤日K＋量" in src
