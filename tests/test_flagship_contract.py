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


def test_memory_daily_appends_today_without_touching_closed():
    from live_scenario_terminal import memory_daily, splice_minute, limit_pair

    df = pd.DataFrame([
        {"date": "20261215", "open": 10, "high": 11, "low": 9, "close": 10, "volume": 100, "is_live": False},
    ])
    out = memory_daily(df, {"close": 12, "open": 10, "high": 12.5, "low": 9.8, "volume": 20}, "20261216")
    assert len(out) == 2 and float(out["close"].iloc[-1]) == 12
    assert str(out["date"].iloc[0]) == "20261215"
    rows = splice_minute([{"t": "202612161000", "o": 10, "h": 11, "l": 9, "c": 10, "v": 1}], {"close": 12}, "20261216")
    assert rows[-1]["c"] == 12 and rows[-1]["h"] == 12
    assert limit_pair(100, False)["limit_up"] > 100


def test_tape_names_probe_and_c_wave_needs_revenue(tmp_path):
    from main_force_intent import read_tape
    from scenario_view_model import c_wave_split

    rows = []
    px = 100.0
    for i in range(30):
        rows.append({"open": px, "high": px + 1, "low": px - 1, "close": px, "volume": 1000})
        px += 0.2
    rows[-1] = {"open": 110, "high": 112, "low": 100, "close": 111, "volume": 900}
    note = read_tape(pd.DataFrame(rows))
    assert "探底針" in note and "買訊" not in note
    res = type("R", (), {"mode": "BOTTOM_ABC", "title_badge": "", "stage_lines": ["觀察 C 波"]})()
    assert c_wave_split(str(tmp_path / "missing.db"), "2330", res) == ""


def test_script_probs_follow_the_snapshot_not_a_fixed_triple():
    from chart_audit import AnalysisSnapshot, compute_scenario_probabilities
    from live_scenario_terminal import apply_script_probs

    res = type("R", (), {
        "mode": "IMPULSE_BEAR", "title_badge": "破防", "targets": {},
        "invalidation_price": 90, "main_force": type("M", (), {"tag": "長上影"})(),
        "face": {},
    })()
    df = pd.DataFrame({"close": [100, 80]})
    apply_script_probs(res, df)
    probs = res.face["audit"]["script_probs"]
    assert sum(probs) == 100 and probs != (46, 32, 22)
    snap = AnalysisSnapshot(
        prev_close=100, change_pct=-20, b_retracement_pct=0, primary_defense=90,
        primary_resistance=0, invalidation=90, kline_verdict="長上影", market="TW",
        is_bearish=True, level="L1", level_line="", price=80, broke_defense=True,
    )
    assert compute_scenario_probabilities(res, snap)[0] > 34


def test_extended_wave_triggers_on_price_volume_and_sub4():
    from elliott_wave_engine import WaveAnalysisResult, apply_extended_wave

    def piv(px):
        return type("P", (), {"price": px})()

    closes = [100 + i * 0.5 for i in range(40)]
    closes[-1] = 180
    rows = [
        {"open": c - 0.2, "high": c + 0.4, "low": c - 0.4, "close": c, "volume": 1000 if i < 39 else 2500}
        for i, c in enumerate(closes)
    ]
    res = WaveAnalysisResult(
        mode="IMPULSE_BULL",
        title_badge="推動浪架構成立",
        confidence_note="沒有延伸兩個字",
        major_pivots=[("(0)", piv(100)), ("(1)", piv(120)), ("(4)", piv(130))],
        active_sub_pivots=[("次級4", piv(170))],
        targets={"1.618x": 130 + 1.618 * 20},
    )
    apply_extended_wave(res, pd.DataFrame(rows))
    assert res.extended is True
    assert res.trailing_stop == 170
    assert res.targets["2.000x"] > res.targets["1.618x"]
    assert res.targets["3.618x"] > res.targets["2.618x"] > res.targets["2.000x"]


def test_ex_rights_gap_drops_bear_break_in_the_engine():
    from elliott_wave_engine import WaveAnalysisResult, guard_ex_rights

    res = WaveAnalysisResult(
        mode="IMPULSE_BEAR", title_badge="空頭起跌", confidence_note="",
        invalidation_price=100, stage_lines=[],
    )
    guard_ex_rights(res, pd.DataFrame({"close": [100.0, 80.0]}))
    assert res.mode == "EX_RIGHTS_HOLD"
    assert res.invalidation_price is None
    assert any("判定層" in line for line in res.stage_lines)


def test_minute_gap_appends_today_and_emerging_hides_limits():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from live_scenario_terminal import build_tick, splice_minute
    from main_force_intent import project_session_volume

    rows = [{"t": "202612151330", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]
    clock = datetime(2026, 12, 16, 10, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    out = splice_minute(rows, {"close": 2, "open": 1.8, "high": 2.1, "low": 1.7, "volume": 4}, "20261216", clock)
    assert out[0]["c"] == 1 and out[0]["t"] == "202612151330"
    assert out[-1]["t"].startswith("20261216") and out[-1]["c"] == 2
    tick = build_tick("1260", {"close": 10, "yesterday_close": 9}, market="EM", emerging=True)
    assert tick["limit_up"] is None and tick["limit_down"] is None
    assert project_session_volume(100, clock) > 200
    same = datetime(2026, 12, 16, 10, 7, tzinfo=ZoneInfo("Asia/Taipei"))
    held = splice_minute(
        [{"t": "202612161000", "o": 10, "h": 11, "l": 9, "c": 10, "v": 1}],
        {"close": 12, "volume": 3}, "20261216", same, interval="60",
    )
    assert len(held) == 1 and held[-1]["t"] == "202612161000" and held[-1]["c"] == 12
    nxt = splice_minute(held, {"close": 13}, "20261216", datetime(2026, 12, 16, 11, 0, tzinfo=ZoneInfo("Asia/Taipei")), interval="60")
    assert len(nxt) == 2 and nxt[-1]["t"] == "202612161100" and nxt[0]["c"] == 12
    one = splice_minute(
        [{"t": "202612160900", "o": 5, "h": 5, "l": 5, "c": 5, "v": 1}],
        {"close": 5.2}, "20261216", datetime(2026, 12, 16, 9, 1, tzinfo=ZoneInfo("Asia/Taipei")), interval="1",
    )
    assert len(one) == 2 and one[-1]["t"] == "202612160901" and one[0]["c"] == 5
    tick = build_tick(
        "2330", {"close": 10, "yesterday_close": 9}, market="TW", emerging=False,
        bar={"t": "202612161000", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
        bar_30={"t": "202612161000", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
        bar_15={"t": "202612160945", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
        bar_1={"t": "202612161001", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
    )
    assert tick["bar_15m"]["t"] == "202612160945" and tick["bar_1m"]["t"] == "202612161001"


def test_terminal_face_renders_the_new_fields():
    from live_scenario_terminal import page_html

    html = page_html("2408")
    for token in ("tape_note", "延伸停利", "提前減碼區", "空頭雙軌", "mtf_resonance", "賺賠比", "中途路徑", "midway_plan"):
        assert token in html


def test_chart_pattern_future_bars_are_not_one_number():
    from scenario_forecast_chart import _scenario_future_bars

    def res(width, target):
        cp = type("C", (), {"points": [(0, 1.0, "a"), (width, 2.0, "b")], "neck": 100.0, "target": target})()
        return type("R", (), {"mode": "CHART_PATTERN", "chart_pattern": cp, "all_leg_reports": []})()

    df = pd.DataFrame({"close": [110.0]})
    a = _scenario_future_bars(res(8, 112), df)
    b = _scenario_future_bars(res(24, 140), df)
    assert a != b
    assert _scenario_future_bars(type("R", (), {"mode": "FALLBACK_FIB_BOX", "all_leg_reports": []})(), df) == 36.0


def test_legacy_dc_still_imports():
    assert callable(infer_dc_wave_scenario)


def test_layout_source_paints_one_future():
    src = open("scenario_forecast_chart.py", encoding="utf-8").read()
    assert "def _paint_classic_measure" not in src
    assert "def infer_dc_wave_scenario" not in src
    assert src.count("_paint_one_future(") >= 2
