# -*- coding: utf-8 -*-
"""放大鏡從主浪(3)起裁、同價標合併、60分K 高低點三態（持平）比較。"""
from types import SimpleNamespace

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402

from elliott_wave_engine import disposition_stage_lines, fmt_px  # noqa: E402
from wave_confirm_60m import _cmp_px, recent_structure  # noqa: E402


def _bars(n=40):
    return [{"t": f"2026120{1 + i // 5}{9 + i % 5:02d}00", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1} for i in range(n)]


def _zz(h0, h1, l0, l1):
    return [
        {"kind": "H", "price": h0, "k": 1, "t": "a"},
        {"kind": "L", "price": l0, "k": 5, "t": "b"},
        {"kind": "H", "price": h1, "k": 10, "t": "c"},
        {"kind": "L", "price": l1, "k": 15, "t": "d"},
    ]


@pytest.mark.parametrize(
    "h0,h1,l0,l1,kind,words,tail",
    [
        (724.0, 724.0, 690.0, 701.0, "上升", ("持平", "墊高"), "上升（偏多整理）"),
        (724.0, 730.0, 690.0, 690.0, "上升", ("墊高", "持平"), "上升（偏多整理）"),
        (724.0, 724.0, 701.0, 690.0, "下降", ("持平", "降低"), "下降（偏空整理）"),
        (730.0, 724.0, 690.0, 690.0, "下降", ("降低", "持平"), "下降（偏空整理）"),
        (724.0, 724.0, 690.0, 690.0, "整理", ("持平", "持平"), "高低點持平"),
        (724.0, 730.0, 701.0, 690.0, "整理", ("墊高", "降低"), "一升一降"),
        (724.0, 730.0, 690.0, 701.0, "上升", ("墊高", "墊高"), "同步墊高"),
        (730.0, 724.0, 701.0, 690.0, "下降", ("降低", "降低"), "同步降低"),
    ],
)
def test_recent_structure_tristate(h0, h1, l0, l1, kind, words, tail):
    k, line, used = recent_structure(_bars(), fmt_px, _zz(h0, h1, l0, l1))
    assert k == kind
    assert f"{fmt_px(h0)}→{fmt_px(h1)}{words[0]}" in line
    assert f"{fmt_px(l0)}→{fmt_px(l1)}{words[1]}" in line
    assert tail in line
    assert len(used) == 4


def test_cmp_px_one_tick_is_flat():
    assert _cmp_px(724.0, 724.0) == 0
    assert _cmp_px(724.0, 725.0) == 0  # 500～1000 元一檔 1 元
    assert _cmp_px(724.0, 726.0) == 1
    assert _cmp_px(36.55, 36.5) == 0  # 10～50 元一檔 0.05
    assert _cmp_px(36.55, 36.45) == -1


def _df(days):
    return pd.DataFrame({"date": days, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0})


def _sub(days, per_day=5):
    return [{"t": f"{d}{9 + j:02d}00", "o": 1, "h": 2, "l": 0.5, "c": 1} for d in days for j in range(per_day)]


DAYS = [f"202611{d:02d}" for d in range(16, 31)] + [f"202612{d:02d}" for d in range(1, 12)]


def test_inset_window_wave4_starts_at_wave3_day():
    from scenario_forecast_chart import _inset_window

    df = _df(DAYS)
    i3 = DAYS.index("20261202")
    active = SimpleNamespace(wave_name="現況第4浪", start_piv=SimpleNamespace(idx=i3))
    res = SimpleNamespace(mode="IMPULSE_BULL")
    out = _inset_window(_sub(DAYS), df, res, active, len(df))
    assert out[0]["t"].startswith("20261202")
    assert len(out) == 10 * 5


def test_inset_window_keeps_min_bars_and_other_modes_last60():
    from scenario_forecast_chart import _inset_window

    df = _df(DAYS)
    i3 = DAYS.index("20261210")
    active = SimpleNamespace(wave_name="現況第4浪", start_piv=SimpleNamespace(idx=i3))
    out = _inset_window(_sub(DAYS), df, SimpleNamespace(mode="IMPULSE_BULL"), active, len(df))
    assert len(out) == 20
    bounce = _inset_window(_sub(DAYS), df, SimpleNamespace(mode="BOTTOM_ABC_BOUNCE"), active, len(df))
    assert len(bounce) == 60 and bounce[-1]["t"].startswith("20261211")
    w3 = SimpleNamespace(wave_name="現況第3浪", start_piv=SimpleNamespace(idx=0))
    assert len(_inset_window(_sub(DAYS), df, SimpleNamespace(mode="IMPULSE_BULL"), w3, len(df))) == 60


def _paint_w4(trail, confirm=705.0):
    from scenario_forecast_chart import _paint_inset_60m

    days = DAYS[-6:]
    df = _df(days)
    bars = [(b["t"], 700.0, 726.0, 690.0, 700.0 + j % 3) for j, b in enumerate(_sub(days, 4))]
    active = SimpleNamespace(wave_name="現況第4浪", start_piv=SimpleNamespace(idx=0, kind="H", price=726.0),
                             sub_waves=[])
    res = SimpleNamespace(
        mode="IMPULSE_BULL", major_pivots=[], targets={}, zz60=[], zz60_used=[],
        plan=SimpleNamespace(trail_stop=trail),
        wave4_state=SimpleNamespace(state="STATE_B_TRUNCATED_C", confirm_price=confirm, label="失敗C"),
    )
    fig, ax = plt.subplots()
    _paint_inset_60m(ax, df, res, active, bars, len(df))
    fig.canvas.draw()
    texts = [t.get_text() for t in ax.texts]
    plt.close(fig)
    return texts


def test_inset_same_level_defense_merged_into_4b_label():
    texts = _paint_w4(705.0)
    assert "4-b＝防守 705.0" in texts
    assert not any(t.startswith("防守 ") for t in texts)


def test_inset_distinct_defense_keeps_two_labels():
    texts = _paint_w4(695.0)
    assert "4-b確認 705.0" in texts
    assert "防守 695.0" in texts


def test_disposition_stage_lines_live_vs_post():
    from disposition_status import DispositionInfo

    live = DispositionInfo(is_disposition=True, match_interval_min=2, period_str="12/04~12/10",
                           start_ymd="20261204", end_ymd="20261210")
    post = DispositionInfo(is_disposition=False, period_str="12/04~12/10", start_ymd="20261204",
                           end_ymd="20261210", post_disposition_days=1)
    assert disposition_stage_lines(live) == ["處置狀態：2分盤處置 12/04~12/10（處置；量能改比處置期均量，不以量縮判弱）"]
    assert disposition_stage_lines(post) == [
        "處置狀態：出關第1日・換手震盪期（12/04~12/10 處置已結束；放量屬常態，以收盤＋實體判讀）"
    ]
    assert disposition_stage_lines(None) == []
