# -*- coding: utf-8 -*-
"""新波段起點三階段升級＋情境預估新版面。"""
import os

import numpy as np
import pandas as pd

from elliott_wave_engine import Pivot, _bull_start_gate, analyze_wave_structure
from scenario_forecast_chart import (
    _stagger_levels,
    _wrap_cjk,
    render_scenario_layout,
    select_subwave_timeframe,
)


def _df(closes, vols=None):
    n = len(closes)
    c = np.asarray(closes, dtype=float)
    return pd.DataFrame(
        {
            "date": pd.bdate_range("2026-06-01", periods=n).strftime("%Y%m%d"),
            "open": c,
            "high": c * 1.01,
            "low": c * 0.99,
            "close": c,
            "volume": np.asarray(vols if vols is not None else [1000.0] * n, dtype=float),
        }
    )


def _pv(i, px, k):
    return Pivot(i, f"d{i}", float(px), k)


def _base_path():
    # 0..9 平台，10 起漲到 20 (1)，回 25 (2)，再上 40 (3)
    seg = [100.0] * 10
    seg += list(np.linspace(100, 150, 11))[1:]
    seg += list(np.linspace(150, 125, 6))[1:]
    seg += list(np.linspace(125, 190, 16))[1:]
    return seg


def test_gate_rejects_no_close_above_w1():
    closes = _base_path()
    closes[25:40] = [min(c, 149.0) for c in closes[25:40]]
    df = _df(closes)
    ok, _, why = _bull_start_gate(df, [], _pv(9, 100, "L"), _pv(19, 150, "H"), _pv(24, 125, "L"), _pv(39, 152, "H"))
    assert not ok and "初期反彈" in why


def test_gate_rejects_breakout_without_volume():
    closes = _base_path()
    vols = [1000.0] * len(closes)
    for i in range(25, len(closes)):
        vols[i] = 300.0
    df = _df(closes, vols)
    ok, _, why = _bull_start_gate(df, [], _pv(9, 100, "L"), _pv(19, 150, "H"), _pv(24, 125, "L"), _pv(39, 190, "H"))
    assert not ok and "未帶量" in why


def test_gate_rejects_below_prior_last_lower_high():
    closes = _base_path()
    vols = [1000.0] * len(closes)
    for i in range(28, 34):
        vols[i] = 3000.0
    df = _df(closes, vols)
    prior = [_pv(0, 400, "H"), _pv(3, 220, "L"), _pv(6, 260, "H")]
    ok, _, why = _bull_start_gate(df, prior, _pv(9, 100, "L"), _pv(19, 150, "H"), _pv(24, 125, "L"), _pv(39, 190, "H"))
    assert not ok and "末跌高 260" in why and "修正反彈" in why


def test_gate_rejects_w2_below_w0():
    df = _df(_base_path())
    ok, _, why = _bull_start_gate(df, [], _pv(9, 100, "L"), _pv(19, 150, "H"), _pv(24, 99, "L"), _pv(39, 190, "H"))
    assert not ok and "(2)" in why


def test_gate_passes_with_volume_breakout_and_prior_negated():
    closes = _base_path()
    vols = [1000.0] * len(closes)
    for i in range(28, 34):
        vols[i] = 3000.0
    df = _df(closes, vols)
    prior = [_pv(0, 300, "H"), _pv(3, 160, "L"), _pv(6, 180, "H")]
    ok, lines, why = _bull_start_gate(df, prior, _pv(9, 100, "L"), _pv(19, 150, "H"), _pv(24, 125, "L"), _pv(39, 190, "H"))
    assert ok and not why
    txt = "\n".join(lines)
    assert "起點確認" in txt and "帶量收破 (1) 150" in txt
    assert "前空否定" in txt and "末跌高 180" in txt


def test_engine_downgrades_when_close_breaks_w1():
    closes = _base_path()
    closes += list(np.linspace(190, 165, 6))[1:]
    closes += list(np.linspace(165, 140, 8))[1:]
    vols = [1000.0] * len(closes)
    for i in range(28, 34):
        vols[i] = 3000.0
    res = analyze_wave_structure(_df(closes, vols), "T1", "")
    assert res.mode != "IMPULSE_BULL"


def test_select_subwave_timeframe():
    assert select_subwave_timeframe(20, 5000) == "1D"
    assert select_subwave_timeframe(6, 5000) == "60m"
    assert select_subwave_timeframe(3, 5000) == "30m"
    assert select_subwave_timeframe(3, 800) == "60m"


def test_wrap_never_splits_numbers():
    note = "平台型／失敗 C 浪（守穩 a 低點，籌碼惜售）：4-a(600) → 4-b(705) → 4-c(659)"
    lines = _wrap_cjk(note, 19, indent="  ")
    joined = "".join(l.strip() for l in lines)
    for tok in ("4-a(600)", "4-b(705)", "4-c(659)"):
        assert any(tok in l for l in lines), lines
    assert joined.replace(" ", "") == note.replace(" ", "")


def test_stagger_merges_same_price_short():
    out = _stagger_levels([(255.5, "箱底防守 (0.00) 255.5", "#fff"), (255.5, "失效線 255.5", "#0f0")], 200, 600)
    assert len(out) == 1 and out[0][2] == "箱底防守／失效 255.5"


def test_stagger_merge_drops_repeated_names():
    out = _stagger_levels(
        [
            (24.3, "箱底防守 (0.00) 24.3", "#fff"),
            (24.3, "箱底防守 24.3", "#fff"),
            (24.3, "失效線 24.3", "#0f0"),
            (29.82, "回測支撐 (0.382) 29.82", "#fff"),
            (29.82, "回測支撐 29.82", "#fff"),
        ],
        20,
        40,
    )
    assert [t for _, _, t, _ in out] == ["箱底防守／失效 24.3", "回測支撐 29.82"]


def test_inv_note_dodges_wave_label_box():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.text import Text

    from scenario_forecast_chart import _dodge_inv_note

    fig, ax = plt.subplots(figsize=(8, 4), dpi=100)
    ax.set_xlim(0, 20)
    ax.set_ylim(0, 100)
    note = ax.text(15, 42, "破 40.0 失效", fontsize=9, ha="right", va="top")
    ann = ax.annotate(
        "B 45.7", xy=(12, 50), xytext=(12, 40), fontsize=10, ha="center", va="center",
        bbox=dict(boxstyle="round,pad=0.35"),
    )
    _dodge_inv_note(fig, ax, note, [ann])
    r = fig.canvas.get_renderer()
    ann.update_positions(r)
    assert not note.get_window_extent(r).overlaps(Text.get_window_extent(ann, r))
    plt.close(fig)


def test_layout_renders_impulse(tmp_path):
    closes = _base_path()
    closes += list(np.linspace(190, 172, 5))[1:]
    vols = [1000.0] * len(closes)
    for i in range(28, 34):
        vols[i] = 3000.0
    df = _df(closes, vols)
    res = analyze_wave_structure(df, "T2", "測試")
    out = str(tmp_path / "t2.png")
    p = render_scenario_layout(df, res, stock_id="T2", stock_name="測試", out_path=out)
    assert p == out and os.path.getsize(out) > 18_000
