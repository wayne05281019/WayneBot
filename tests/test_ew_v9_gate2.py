# -*- coding: utf-8 -*-
"""Gate 2：失敗 C 破位撤銷、0.8 改平台、分 K 對齊官方日量。"""
from kline_hop import align_minute_day_to_official, limit_lock_note
from elliott_wave_engine import Pivot, classify_wave4_state

from tests.test_ew_v6 import _p3_pivot, _path_df


def test_wave4_rebound_80_is_flat_not_zigzag():
    df = _path_df([100, 130, 100, 126, 110, 112])
    st = classify_wave4_state(df, Pivot(0, "", 100.0, "H"), _p3_pivot(df))
    assert st.state == "STATE_FLAT"
    assert "5-3-5" in st.note


def test_broken_low_revokes_failed_c_label():
    df = _path_df([100, 120, 105, 114, 100])
    st = classify_wave4_state(df, Pivot(0, "", 100.0, "H"), _p3_pivot(df))
    assert st.state == "STATE_BROKEN"
    assert st.label == "測底已撤"
    assert any(lab == "分界" for lab, _ in st.subs)


def test_minute_volume_scales_to_official_day():
    bars = [
        {"t": "202612110900", "o": 658, "h": 680, "l": 654, "c": 654, "v": 10},
        {"t": "202612111100", "o": 654, "h": 700, "l": 654, "c": 666, "v": 90},
    ]
    out = align_minute_day_to_official(
        bars, {"high": 717, "low": 654, "close": 682, "volume": 2014}, "20261211"
    )
    assert abs(sum(b["v"] for b in out) - 2014) < 0.1
    assert max(b["h"] for b in out) == 717
    assert out[-1]["c"] == 682


def test_limit_lock_note_sees_open_after_floor():
    bars = [
        {"t": "202612110900", "o": 670, "h": 680, "l": 654, "c": 654, "v": 1},
        {"t": "202612111000", "o": 654, "h": 654, "l": 654, "c": 654, "v": 1},
        {"t": "202612111100", "o": 654, "h": 717, "l": 654, "c": 666, "v": 10},
        {"t": "202612111330", "o": 682, "h": 682, "l": 682, "c": 682, "v": 1},
    ]
    note = limit_lock_note(bars, 726.0, "20261211")
    assert "跌停" in note and "654" in note and "717" in note and "682" in note
    assert "653" not in note and "10 小時" not in note and "3 小時" in note


def test_fifteen_minute_lock_is_two_point_five_hours():
    bars = []
    start = 9 * 60
    for i in range(10):
        minute = start + i * 15
        bars.append({
            "t": f"20261211{minute // 60:02d}{minute % 60:02d}",
            "o": 654, "h": 654, "l": 654, "c": 654, "v": 1,
        })
    bars.append({"t": "202612111130", "o": 670, "h": 717, "l": 660, "c": 682, "v": 10})
    note = limit_lock_note(bars, 726.0, "20261211")
    assert "2.5 小時" in note and "654" in note and "10 小時" not in note


def test_align_each_day_in_the_window():
    bars = [
        {"t": "202612101300", "o": 720, "h": 724, "l": 710, "c": 710, "v": 10},
        {"t": "202612111300", "o": 658, "h": 700, "l": 654, "c": 670, "v": 10},
    ]
    out = align_minute_day_to_official(
        bars, {"high": 726, "low": 700, "close": 726, "volume": 80}, "20261210"
    )
    out = align_minute_day_to_official(
        out, {"high": 717, "low": 654, "close": 682, "volume": 2014}, "20261211"
    )
    d10 = [b for b in out if str(b["t"]).startswith("20261210")]
    d11 = [b for b in out if str(b["t"]).startswith("20261211")]
    assert max(b["h"] for b in d10) == 726 and d10[-1]["c"] == 726
    assert max(b["h"] for b in d11) == 717 and d11[-1]["c"] == 682
