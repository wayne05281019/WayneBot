# -*- coding: utf-8 -*-
"""單一契約：假跌破、30分K、進場句不讀階段日誌。"""
import sqlite3
from types import SimpleNamespace

import pandas as pd

from kline_hop import load_minute_bars, save_minute_bars
from scenario_view_model import _entry_line
from unified_wave_contract import b_break_kind, build_contract, split_card


def test_spring_allows_shallow_volume_break_and_rejects_deep():
    df = pd.DataFrame({"volume": [100] * 6 + [50] * 4})
    assert b_break_kind(df, 0, 5, 9, 100.0, 96.0) == "spring"
    assert b_break_kind(df, 0, 5, 9, 100.0, 90.0) == "fail"
    assert b_break_kind(df, 0, 5, 9, 100.0, 101.0) == "hold"


def test_card_pill_does_not_repeat_inside_price():
    pill, price = split_card("區間整理", "260.0～391.0 區間整理")
    assert pill == "區間整理"
    assert "區間整理" not in price
    assert "260.0" in price


def test_stage_log_bear_word_does_not_block_entry():
    res = SimpleNamespace(
        mode="IMPULSE_BULL",
        title_badge="第4浪整理",
        face={},
        plan=None,
        disposition=None,
        stage_lines=["前段空頭結束"],
        active=None,
        major_pivots=[],
        targets={},
        invalidation_price=0,
        chart_pattern=None,
        alternation_note="",
        all_leg_reports=[],
        main_force=None,
    )
    line = _entry_line(res, {})
    assert "禁止進場攤平" not in line


def test_thirty_minute_is_built_from_fifteen(tmp_path):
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


def test_pre_exit_zone_and_pattern_code():
    cp = SimpleNamespace(
        code="DOUBLE_BOTTOM",
        name="W底（雙重底）",
        target=100.0,
        neck=90.0,
        points=[],
        lines=[],
    )
    res = SimpleNamespace(
        mode="CHART_PATTERN",
        title_badge="W底",
        face={},
        plan=None,
        disposition=None,
        stage_lines=[],
        active=None,
        major_pivots=[],
        targets={"等幅": 100.0},
        invalidation_price=80.0,
        chart_pattern=cp,
        alternation_note="",
        all_leg_reports=[],
        main_force=None,
        spring="",
        active_sub_pivots=[],
    )
    contract = build_contract(res, None, last_c=97.0)
    assert contract.pattern_code == "DOUBLE_BOTTOM"
    assert contract.pre_exit is True
    assert contract.alert == "提前3%停利預警"
    assert "a-b-c" in contract.midway_plan
    assert contract.rr < 1.5
    assert "鎖死追高" in contract.entry
