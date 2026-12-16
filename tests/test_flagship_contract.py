# -*- coding: utf-8 -*-
"""旗艦契約：現況腿、真 30 分、B 波量縮、費波矩陣、箱型。"""
import sqlite3
from types import SimpleNamespace

import pandas as pd

from chart_patterns import _box_range
from elliott_wave_engine import WaveAnalysisResult, WaveLegReport, _b_volume_spring
from kline_hop import load_minute_bars, normalize_interval, save_minute_bars
from mine_wave_rules import compute_fibonacci_matrix
from scenario_forecast_chart import infer_dc_wave_scenario


def test_active_leg_is_the_current_report():
    cur = WaveLegReport("B 波回測(現況)", None, None, [], "", "")
    old = WaveLegReport("A 波", None, None, [], "", "")
    res = WaveAnalysisResult(
        mode="BOTTOM_ABC_BOUNCE", title_badge="", confidence_note="",
        all_leg_reports=[old, cur],
    )
    assert res.active is cur


def test_normalize_and_load_thirty_from_fifteen(tmp_path):
    assert normalize_interval("30") == "30"
    assert normalize_interval("1") == "1"
    db = str(tmp_path / "m.db")
    bars = []
    for hh, mm in ((9, 0), (9, 15), (9, 30), (9, 45)):
        bars.append({"t": f"20261216{hh:02d}{mm:02d}", "o": 10, "h": 11, "l": 9, "c": 10.5, "v": 1})
    save_minute_bars("2408", "15", bars, db)
    save_minute_bars("2408", "60", [{"t": "202612160900", "o": 1, "h": 1, "l": 1, "c": 1, "v": 9}], db)
    out = load_minute_bars("2408", "30", db)
    assert [b["t"] for b in out] == ["202612160900", "202612160930"]
    assert out[0]["v"] == 2
    assert out[0]["c"] != 1


def test_spring_is_shallow_and_quiet():
    df = pd.DataFrame({"volume": [100] * 6 + [50] * 4})
    assert _b_volume_spring(df, 0, 5, 9, 100.0, 96.0) == "spring"
    assert _b_volume_spring(df, 0, 5, 9, 100.0, 90.0) == "fail"
    assert _b_volume_spring(df, 0, 5, 9, 100.0, 101.0) == "hold"


def test_fibonacci_matrix_uses_the_leg():
    mx = compute_fibonacci_matrix(100, 110, kind="impulse")
    assert mx["retracements"]["0.618"] == 103.82
    assert mx["extensions"]["1.618x"] == 116.18
    assert 13 in mx["time_bars"]


def test_box_range_is_detected_without_a_buy_word():
    rows = []
    for i in range(50):
        top = 110 if i % 9 == 0 else 108
        bot = 100 if i % 8 == 0 else 102
        rows.append({"open": 105, "high": top, "low": bot, "close": 105, "volume": 1000, "date": f"202601{i+1:02d}"})
    df = pd.DataFrame(rows)
    cp = _box_range(df)
    assert cp is not None and cp.code == "BOX_RANGE"
    blob = " ".join(cp.notes)
    assert "買訊" not in blob


def test_island_bottom_needs_two_gaps():
    from chart_patterns import _gaps

    rows = []
    for _ in range(12):
        rows.append({"open": 100, "high": 101, "low": 99, "close": 100, "volume": 1000})
    rows.append({"open": 88, "high": 90, "low": 86, "close": 88, "volume": 1000})
    rows.append({"open": 87, "high": 89, "low": 85, "close": 87, "volume": 800})
    rows.append({"open": 96, "high": 101, "low": 95, "close": 100, "volume": 1500})
    for _ in range(5):
        rows.append({"open": 100, "high": 102, "low": 99, "close": 101, "volume": 1000})
    cp = _gaps(pd.DataFrame(rows))
    assert cp is not None and cp.code == "ISLAND_BOTTOM"


def test_fib_confluence_marks_a_nearby_anchor():
    mx = compute_fibonacci_matrix(100, 110, kind="W4", anchors=(("頸線", 107.6),))
    assert any(item["anchor"] == "頸線" for item in mx["confluence"])
    assert "0.236" in mx["focus"]


def test_legacy_dc_still_imports():
    assert callable(infer_dc_wave_scenario)


def test_layout_source_paints_one_future():
    src = open("scenario_forecast_chart.py", encoding="utf-8").read()
    assert "def _paint_classic_measure" not in src
    assert "def infer_dc_wave_scenario" not in src
    assert src.count("_paint_one_future(") >= 2
