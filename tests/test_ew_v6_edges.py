# -*- coding: utf-8 -*-
"""ew-v6 邊界：出關支撐只認下檔防守位、W5 目標越前高且排序、開低收紅K、處置實體紅K表態、遠窗標籤防撞。"""
from __future__ import annotations

import types

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from disposition_status import DispositionInfo
from elliott_wave_engine import (
    _key_support,
    _w5_targets,
    analyze_main_force_and_naked_k,
    analyze_wave_structure,
)
from scenario_forecast_chart import _summary_box_lines

_DISP = DispositionInfo(
    is_disposition=True, match_interval_min=2, period_str="12/04~12/10",
    start_ymd="20261204", end_ymd="20261210", measure="再次處置", market="TPEX", checked=True,
)
_POST1 = DispositionInfo(post_disposition_days=1, period_str="11/27~12/08", start_ymd="20261127",
                         end_ymd="20261208", checked=True)


def _df(rows):
    return pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"])


def _days(n, end="2026-12-10"):
    return [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end=end, periods=n)]


def _rows(n=30, end="2026-12-10", px=110.0, vol=1000.0):
    d = _days(n, end)
    return [(d[i], px, px + 1, px - 1, px, vol) for i in range(n)]


# ---------- 1A 出關支撐只認下檔防守位 ----------

def test_key_support_named_levels_and_fallback():
    df = _df(_rows(10))
    v, name = _key_support(df, {"W4回測 0.382": 99.1, "W4回測 0.618": 94.5, "失效線": 86.0})
    assert v == 99.1 and name == "W4回測 0.382支撐"
    v2, name2 = _key_support(df, {})
    assert name2 == "前5日低" and v2 == 109.0


def test_post_release_support_never_reads_w5_target():
    """6225 型：W5_0.618x 107.3 在前收之下，只算防守位就不准拿它當支撐。"""
    rows = _rows(30, end="2026-12-09", px=112.0)
    rows[-1] = (rows[-1][0], 112.0, 112.5, 104.0, 105.0, 5000.0)
    df = _df(rows)
    mf = analyze_main_force_and_naked_k(df, _POST1, {"W4回測 0.382": 99.1, "W4回測 0.500": 96.8})
    assert mf.tag == "出關換手洗盤觀察"
    assert "107.3" not in mf.detail and "W4回測 0.382支撐 99.1" in mf.detail

    import elliott_wave_engine as ewe

    seen = {}
    orig = ewe.analyze_main_force_and_naked_k

    def _spy(df_, disp=None, support_levels=None):
        seen["lv"] = dict(support_levels or {})
        return orig(df_, disp, support_levels)

    ewe.analyze_main_force_and_naked_k = _spy
    try:
        out = ewe.analyze_wave_structure(df, "T1", "測試", disposition=_POST1)
    finally:
        ewe.analyze_main_force_and_naked_k = orig
    assert not (set(seen["lv"]) & {k for k in out.targets if k not in out.fib_levels})
    assert not any(str(k).startswith("W5") for k in seen["lv"])


# ---------- 1B W5 目標越前高、升冪去重 ----------

def test_w5_targets_fallback_to_total_span_when_below_w3_high():
    # 6225：(0)73 → (1)86（W1=13）… (3)114、(4)99.1 → W1 推算 107.1／112.1 都沒越 114
    w5 = _w5_targets(99.1, 73.0, 114.0, 13.0, 30.0, bull=True)
    keys = [k for k, *_ in w5]
    vals = [v for _, v, *_ in w5]
    assert keys == ["W5_0.382×(0→3)", "W5_0.618×(0→3)"]
    assert all(v > 114.0 for v in vals) and vals == sorted(vals)
    assert vals == [round(99.1 + 0.382 * 41, 1), round(99.1 + 0.618 * 41, 1)]


def test_w5_targets_keep_w1_based_when_valid():
    w5 = _w5_targets(150.0, 100.0, 170.0, 40.0, 60.0, bull=True)
    assert [k for k, *_ in w5] == ["W5_0.618x", "W5_1.00x"]
    assert [v for _, v, *_ in w5] == [174.7, 190.0]


def test_w5_targets_bear_beyond_w3_low():
    w5 = _w5_targets(60.0, 100.0, 50.0, 8.0, 30.0, bull=False)
    vals = [v for _, v, *_ in w5]
    assert all(v < 50.0 for v in vals) and vals == sorted(vals, reverse=True)


def test_summary_targets_sorted_ascending_and_deduped():
    res = types.SimpleNamespace(
        mode="IMPULSE_BULL", anchor_note="(0)", alternation_note="x", wave4_state=None, main_force=None,
        fib_levels={"W4回測 0.382": 99.1}, invalidation_price=86.0,
        targets={"前高確認": 114.0, "a": 107.3, "b": 112.4, "c": 112.4},
    )
    txt = "".join(_summary_box_lines(res, True))
    assert "上看 107.3 / 112.4 / 114.0" in txt


# ---------- 2 開低收紅K ----------

def _disp_lock_rows(last):
    rows = _rows(30, px=100.0, vol=5000.0)
    for i, r in enumerate(rows):
        if r[0] >= "2026-12-04":
            rows[i] = (r[0], 100.0, 101.0, 99.5, 100.5, 800.0)
    rows[-1] = (rows[-1][0], *last)
    return _df(rows)


def test_red_k_below_prev_close_says_open_low():
    # 前收 100.5，今開 97 收 98.3（-2.2%）但收 ≥ 開 → 開低收紅K
    mf = analyze_main_force_and_naked_k(_disp_lock_rows((97.0, 98.6, 96.8, 98.3, 700.0)), _DISP)
    assert mf.tag == "處置縮量鎖碼"
    assert "開低收紅K" in mf.detail and "，收紅，" not in mf.detail


def test_red_k_above_prev_close_says_red():
    mf = analyze_main_force_and_naked_k(_disp_lock_rows((100.0, 102.0, 99.8, 101.8, 700.0)), _DISP)
    assert "收紅" in mf.detail and "開低" not in mf.detail


# ---------- 3 處置實體紅K表態 ----------

def test_disposition_long_red_body_is_bullish_statement():
    # 3529 型：+5.59% 實體長紅、上影短
    mf = analyze_main_force_and_naked_k(_disp_lock_rows((95.0, 106.3, 94.5, 106.1, 1500.0)), _DISP)
    assert mf.tag == "處置實體紅K表態" and mf.bias == "bullish"
    assert "漲 5.57%" in mf.detail


def test_disposition_long_upper_wick_not_statement():
    # 3529 12/09 真柱：開 2995 高 3235 低 2950 收 3115（+5.59%）實體 42%、上影 42%
    rows = _rows(30, px=2950.0, vol=1500.0)
    rows[-1] = (rows[-1][0], 2995.0, 3235.0, 2950.0, 3115.0, 1280.0)
    first_day = DispositionInfo(
        is_disposition=True, match_interval_min=2, period_str="12/10~12/16",
        start_ymd="20261210", end_ymd="20261216", market="TPEX", checked=True,
    )
    mf = analyze_main_force_and_naked_k(_df(rows), first_day)
    assert mf.tag == "處置盤整觀望"
    assert "漲 5.59% 但實體僅 42%、上影 42%，未達實體紅K表態" in mf.detail


def test_disposition_small_gain_not_statement():
    mf = analyze_main_force_and_naked_k(_disp_lock_rows((100.0, 102.6, 99.9, 102.5, 700.0)), _DISP)
    assert mf.tag != "處置實體紅K表態"


# ---------- 4 遠窗：黃帶壓撐不互壓、長刻度標加大間距 ----------

def test_yellow_band_labels_do_not_overlap():
    import biaoke_level_learn as bll

    fig, ax = plt.subplots(figsize=(10, 2.2), dpi=100)
    ax.set_xlim(0, 150)
    ax.set_ylim(7000, 16000)
    fp = bll._teach_fp if hasattr(bll, "_teach_fp") else None
    if fp is None:
        from matplotlib.font_manager import FontProperties

        def fp(size, weight="normal"):
            return FontProperties(size=size, weight=weight)

    bll._paint_max_vol_hl_zone(ax, high=12518.0, low=12258.0, date_lab="9/24", fp=fp)
    fig.canvas.draw()
    texts = [t for t in ax.texts if "大量" in t.get_text()]
    assert len(texts) == 2
    r = fig.canvas.get_renderer()
    b0, b1 = (t.get_window_extent(renderer=r) for t in texts)
    assert not b0.overlaps(b1)
    plt.close(fig)


def test_sparse_xticks_long_tag_gets_wider_gap():
    import biaoke_level_learn as bll

    idx = [0, 10, 20, 26, 33, 40]
    lab = ["5/15", "9/11", "9/23", "10/6大B末假突破", "10/15", "11/3"]
    out_i, out_l = bll._sparse_xticks(idx, lab, min_gap=6)
    assert "10/6大B末假突破" in out_l
    assert "10/15" not in out_l
    assert out_l[-1] == "11/3"
    k = out_l.index("10/6大B末假突破")
    assert out_i[k] - out_i[k - 1] >= 6 and out_i[k + 1] - out_i[k] >= 11
