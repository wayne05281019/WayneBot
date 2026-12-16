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
    assert min(t.get_position()[1] for t in long.texts) > 0.57
    plt.close(short)
    plt.close(long)


def test_script_a_says_break_defense_then_invalidation():
    src = open("face_guard.py", encoding="utf-8").read()
    assert "破守看失效線" in src
    assert "破字看失效線" not in src
    assert "破才看失效線" not in src
