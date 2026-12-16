# -*- coding: utf-8 -*-
"""右欄前因折行後，後面的列要跟著下移，不能疊在劇本上。"""
from types import SimpleNamespace

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from scenario_view_model import ScriptPath


def _view(cause: str):
    return SimpleNamespace(
        cause=cause,
        period="週期：日K定大級別 → 60分K近 48 根確認轉折",
        entry="進場：破防守則停，不是買訊",
        defense=600.0,
        sub_tf="60m",
        scripts=(
            ScriptPath("劇本甲", 40, "守 600.0｜破守看失效線 575.0", "目標 751.0｜防守 600.0", "收盤確認"),
            ScriptPath("劇本乙", 35, "卡在 600.0 與 751.0 之間", "上 751.0｜下守 600.0", "區間不追"),
            ScriptPath("劇本丙", 25, "收盤跌破 575.0", "失效 575.0｜防守 600.0", "破失效減碼"),
        ),
    )


def _paint(cause: str):
    from scenario_forecast_chart import _paint_strategy_panel

    res = SimpleNamespace(
        scenario_view=_view(cause),
        plan=None,
        face={},
        title_badge="第4浪整理",
        stage_lines=[],
        main_force=None,
        wave4_state=None,
    )
    fig = plt.figure(figsize=(16, 9))
    _paint_strategy_panel(fig, res, None)
    return fig


def _ys(fig, needle: str):
    return [t.get_position()[1] for t in fig.texts if needle in t.get_text()]


def test_wrapped_cause_pushes_later_rows_and_scripts():
    short = _paint("前因：浪4整理。今開700")
    long_cause = "前因：浪4走橫盤複雜整理。今開700 高751 低690 收720 量12000張；盤中過前高未站穩，量能放大後回落，先看防守再看失效，不把盤中高點當成已完成。"
    long = _paint(long_cause)
    short_status = max(_ys(short, "現況"))
    long_status = max(_ys(long, "現況"))
    assert long_status < short_status - 0.01
    rows = sorted({round(y, 4) for y in (
        _ys(long, "前因") + _ys(long, "現況") + _ys(long, "往上")
        + _ys(long, "往下") + _ys(long, "紀律") + _ys(long, "進場") + _ys(long, "劇本")
    )}, reverse=True)
    gaps = [rows[i] - rows[i + 1] for i in range(len(rows) - 1)]
    assert min(gaps) >= 0.010
    assert max(_ys(long, "劇本甲")) < min(_ys(long, "進場")) - 0.008
    assert min(t.get_position()[1] for t in long.texts) > 0.53
    plt.close(short)
    plt.close(long)


def test_script_a_says_break_defense_then_invalidation():
    src = open("face_guard.py", encoding="utf-8").read()
    assert "破守看失效線" in src
    assert "破字看失效線" not in src
    assert "破才看失效線" not in src


def test_one_label_per_pivot_and_feet_are_lows():
    from scenario_forecast_chart import _collapse_pivot_pts, _major_text, _place_leader_labels

    full = _major_text("(3)", 739.0, "20261202", "H")
    bare = "(3)/739.0(12/02)"
    assert full.startswith("大(3)頂")
    kept = _collapse_pivot_pts([
        (10, 739.0, "H", full),
        (10, 739.0, "H", bare),
        (20, 623.0, "H", "A頂/623.0(12/04)"),
        (21, 623.0, "H", "A頂/623.0(12/04)"),
    ])
    texts = [row[3] for row in kept]
    assert texts.count(full) == 1
    assert bare not in texts
    assert texts.count("A頂/623.0(12/04)") == 1
    assert _major_text("左腳", 204.0, "20251125", "H") == "左腳底/204.0(11/25)"
    assert _major_text("左腳", 2020.0, "20251125", "H") == "左腳底/2020.0(11/25)"
    placed = _place_leader_labels([(40, 600.0, "L", "大(4)底/600.0(12/15)")], span=100, n=42)
    assert placed[0][2] < 40


def test_alert_entry_waits_for_retest():
    from types import SimpleNamespace
    from scenario_view_model import _entry_line

    for title in ("量價警戒", "破底翻高風險"):
        res = SimpleNamespace(mode="CHART_PATTERN", title_badge=title, face={}, plan=None, disposition=None, stage_lines=[])
        line = _entry_line(res, {})
        assert "等待回測支撐" in line
        assert "黃金買點" not in line
        assert "禁止追高" in line


def test_inset_shorter_and_old_painters_gone():
    from scenario_forecast_chart import _INSET_RECT
    src = open("scenario_forecast_chart.py", encoding="utf-8").read()
    assert abs(_INSET_RECT[3] - 0.465) < 1e-9
    for name in ("def _paint(", "def _paint_three_scripts(", "def _summary_box_lines("):
        assert name not in src
