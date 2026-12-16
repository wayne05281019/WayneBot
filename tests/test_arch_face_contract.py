# -*- coding: utf-8 -*-
"""架構契約：進場優先序、隔日昨收、往下排序、未來軸不固定。"""
from types import SimpleNamespace

import pandas as pd

from live_scenario_terminal import quote_prev_close
from scenario_forecast_chart import _tidy_down_line, future_span_bars
from scenario_view_model import _cause_line, _entry_line


def _res(**kw):
    base = dict(mode="", title_badge="", face={}, plan=None, disposition=None, stage_lines=[], active=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_bear_and_broken_beat_volume_alert():
    line = _entry_line(_res(mode="IMPULSE_BEAR", title_badge="量價警戒"), {})
    assert "禁止進場攤平" in line
    assert "等待回測支撐" not in line
    broken = _res(title_badge="破原防守", face={"audit": {"broken_defense": 491.0}})
    assert "禁止進場攤平" in _entry_line(broken, {})


def test_ended_bear_leg_does_not_flip_bull_entry():
    res = _res(
        mode="IMPULSE_BULL",
        title_badge="第4浪整理",
        stage_lines=["前段空頭結束"],
    )
    line = _entry_line(res, {})
    assert "禁止進場攤平" not in line


def test_volume_alert_still_waits_when_not_bear():
    line = _entry_line(_res(mode="CHART_PATTERN", title_badge="量價警戒"), {})
    assert "等待回測支撐" in line
    high = _entry_line(_res(mode="CHART_PATTERN", title_badge="破底翻高風險"), {})
    assert "等待回測支撐" in high


def test_next_session_prev_is_last_close():
    df = pd.DataFrame({
        "date": ["20261212", "20261215"],
        "close": [680.0, 730.0],
    })
    assert quote_prev_close(df, "20261216") == 730.0
    assert quote_prev_close(df, "20261215") == 680.0


def test_down_line_sorts_high_to_low():
    text = _tidy_down_line("守 577.5；守防守價 → 守 615.6；區間消化 → 區間消化；守 600.0")
    assert text.index("615.6") < text.index("600.0") < text.index("577.5")
    assert "守防守價" not in text
    assert text.count("區間消化") == 1


def test_future_span_follows_active_leg():
    piv = SimpleNamespace(idx=10)
    res = SimpleNamespace(active=SimpleNamespace(start_piv=piv))
    span = future_span_bars(res, 40)
    assert span == 24.0
    short = future_span_bars(SimpleNamespace(active=None), 40)
    assert short == 8.0


def test_live_cause_says_now_not_close():
    res = SimpleNamespace(face={"is_live": True}, active=None, major_pivots=[], title_badge="第4浪")
    line = _cause_line(res, {"open": 1, "high": 2, "low": 0.5, "close": 1.2, "volume": 10})
    assert "現價" in line
    assert "收1.2" not in line
