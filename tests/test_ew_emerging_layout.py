# -*- coding: utf-8 -*-
"""興櫃口徑（均價收盤、參考開盤、中文名、價位斷層）與高價股版面防切邊。"""
import sqlite3

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from elliott_wave_engine import fmt_close, fmt_px  # noqa: E402
from main_force_intent import read_intent, recent_true_breakout  # noqa: E402
from scenario_forecast_chart import (  # noqa: E402
    _dodge_text_clear,
    _fit_axis_label,
    _price_break_cut,
    _stagger_levels,
)


def test_fmt_close_keeps_emerging_average_price():
    assert fmt_close(310.05) == "310.05"
    assert fmt_close(535.98) == "535.98"
    assert fmt_close(1665.0) == fmt_px(1665.0) == "1665.0"
    assert fmt_close(11915.0) == "11915.0"


def test_price_break_cut_finds_last_par_value_break():
    rows = [{"close": c} for c in (30.0, 31.0, 29.5, 110.0, 112.0, 109.0)]
    assert _price_break_cut(rows) == 3
    assert _price_break_cut([{"close": c} for c in (100.0, 160.0, 120.0)]) == 0
    assert _price_break_cut([{"close": 0}, {"close": 50.0}, {"close": None}]) == 0


def _intent_df(n=30):
    c = np.linspace(100, 110, n)
    o = c * 0.9
    return pd.DataFrame(
        {
            "date": pd.bdate_range("2026-10-01", periods=n).strftime("%Y%m%d"),
            "open": o,
            "high": c * 1.02,
            "low": o * 0.98,
            "close": c,
            "volume": [1000.0] * (n - 1) + [3000.0],
        }
    )


def test_open_is_ref_disables_body_wick_reads():
    df = _intent_df()

    class R:
        pivots = []

    out = read_intent(df, R(), open_is_ref=True)
    k_line = next(ln for ln in out.lines if ln.startswith("當日裸K"))
    assert "興櫃無官方開盤價" in k_line and "下影" not in k_line
    assert not out.attack
    assert recent_true_breakout(df, open_is_ref=True) is False


def test_fit_axis_label_keeps_price_and_drops_notes():
    fig = plt.figure(figsize=(16, 9), dpi=100)
    ax = fig.add_axes([0.055, 0.3, 0.5, 0.5])
    lab = ax.text(1.008, 0.5, "防守｜W5_0.382×(0→3)（重疊）延伸說明很長 3950.1", transform=ax.transAxes, fontsize=9.2)
    _fit_axis_label(fig, lab, 0.64)
    r = fig.canvas.get_renderer()
    assert lab.get_text().endswith(" 3950.1")
    assert lab.get_text().startswith("防守｜")
    assert lab.get_window_extent(r).x1 <= 0.64 * fig.bbox.width
    assert "×" not in lab.get_text().rsplit(" ", 1)[0][-1:]
    plt.close(fig)


def test_stagger_gap_clears_label_box_height():
    out = _stagger_levels([(239.1, "當前收盤 239.1", "#f00"), (247.0, "多空分界 247.0", "#fff"), (250.0, "強勢關卡 250.0", "#fff")], 160, 340)
    ys = sorted(y for _, y, _, _ in out)
    assert min(b - a for a, b in zip(ys, ys[1:])) >= (340 - 160) * 0.044 - 1e-9


def test_dodge_text_clear_pushes_down_label_below_clash():
    fig, ax = plt.subplots(figsize=(4, 3), dpi=100)
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 100)
    a = ax.text(5, 50, "4-c\n932.0", ha="center", va="top", fontsize=9)
    b = ax.text(5, 49, "919.0", ha="center", va="top", fontsize=9)
    fig.canvas.draw()
    _dodge_text_clear(ax, b, [a], down=True)
    r = fig.canvas.get_renderer()
    assert not a.get_window_extent(r).overlaps(b.get_window_extent(r))
    assert b.get_position()[1] < 49
    plt.close(fig)


def test_emerging_name_prefers_chinese_over_csv_short_name(tmp_path):
    from emerging_quotes import ensure_emerging_table, load_stock_bars

    db = str(tmp_path / "em.db")
    ensure_emerging_table(db)
    con = sqlite3.connect(db)
    for d, nm in (("20261209", "仁新*"), ("20261210", "LBS")):
        con.execute(
            "INSERT INTO emerging_quotes(date,stock_id,stock_name,open,high,low,close,volume,turnover_k,pct_change,avg_price)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (d, "6696", nm, 107.0, 112.5, 108.0, 110.22, 1454.0, 160000.0, 2.79, 110.22),
        )
    con.commit()
    con.close()
    df = load_stock_bars(db, "6696")
    assert set(df["stock_name"]) == {"仁新*"}


def _bear_five_df(after):
    lows = [100, 80, 90, 60, 70, 40]
    piv_idx = [0, 10, 15, 25, 30, 40]
    closes = np.interp(range(41), piv_idx, lows).tolist() + list(after)
    c = np.asarray(closes, dtype=float)
    return pd.DataFrame(
        {
            "date": pd.bdate_range("2026-08-03", periods=len(c)).strftime("%Y%m%d"),
            "open": c, "high": c * 1.005, "low": c * 0.995, "close": c, "volume": [1000.0] * len(c),
        }
    )


def test_bear_done_abc_cancelled_when_b_breaks_wave5_low():
    from elliott_wave_engine import Pivot, _bear_done_abc

    piv = lambda i, p, k: Pivot(i, "", p, k)  # noqa: E731
    five = [piv(0, 100.5, "H"), piv(10, 79.6, "L"), piv(15, 90.45, "H"), piv(25, 59.7, "L"), piv(30, 70.35, "H"), piv(40, 39.8, "L")]
    held = _bear_five_df([44, 50, 56, 60, 55, 50, 47, 49, 52])
    res = _bear_done_abc(held, five, "T", "測試")
    assert res is not None and [k for k, _ in res.major_pivots][-1] == "B"
    broke = _bear_five_df([44, 50, 56, 60, 50, 42, 36, 40, 45])
    assert _bear_done_abc(broke, five, "T", "測試") is None
