# -*- coding: utf-8 -*-
"""雙劇本 SSOT：分界點、方向防護、失敗C→60分K收斂三角升級、主圖不畫子浪三角線。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

from dual_scenario import PRIMARY_COL, build_dual_scenario, live_targets, reached_marks  # noqa: E402
from elliott_wave_engine import Pivot, Wave4State, analyze_wave_structure  # noqa: E402
from wave_confirm_60m import macd_divergence_note, upgrade_failed_c_triangle  # noqa: E402
from wave_pipeline import _LAYER_NAME  # noqa: E402


def _bull_w4_res(**kw):
    w4 = Wave4State(
        "STATE_B_TRUNCATED_C", "失敗C", "",
        subs=[("4-a", Pivot(10, "", 600.0, "L")), ("4-b", Pivot(12, "", 705.0, "H")), ("4-c", Pivot(14, "", 659.0, "L"))],
    )
    base = dict(
        mode="IMPULSE_BULL", invalidation_price=575.0,
        fib_levels={"W4回測 0.382": 615.6, "W4回測 0.500": 577.5},
        targets={"4-b確認": 705.0, "W5_0.618x": 819.7, "W5_1.00x": 919.0},
        major_pivots=[("(0)", Pivot(0, "", 315.0, "L")), ("(3)", Pivot(8, "", 739.0, "H"))],
        wave4_state=w4, vol_support_price=None, vol_support_date="",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_dual_scenario_bull_w4_pivot():
    plan = build_dual_scenario(_bull_w4_res(), 682.0)
    assert plan is not None and plan.pivot_price == 659.0 and "4-c" in plan.pivot_source
    assert plan.hard_invalidation < plan.pivot_price < 682.0
    assert plan.primary.rising and plan.primary.target_prices[:2] == [705.0, 739.0]
    assert all(t > 682.0 for t in plan.primary.target_prices)
    assert not plan.alternate.rising and plan.alternate.target_prices == [615.6]
    assert plan.primary.label == "主劇本 (守穩 659.0)" and plan.alternate.label == "備用劇本 (破 659.0)"


def test_dual_scenario_bull_pivot_falls_back_to_vol_support():
    res = _bull_w4_res(vol_support_price=640.0, vol_support_date="12/03")
    plan = build_dual_scenario(res, 655.0)
    assert plan is not None and plan.pivot_price == 640.0 and "爆量撐" in plan.pivot_source


def test_dual_scenario_direction_guard_bear_w5():
    res = SimpleNamespace(
        mode="IMPULSE_BEAR", invalidation_price=37.9,
        fib_levels={"W4反彈壓 0.382": 34.38},
        targets={"W5_0.382×(0→3)": 27.82, "前低測試": 29.3, "W5_0.618×(0→3)": 24.13,
                 "W5延伸_1.618xW1": 22.39, "W5延伸_1.00×(0→3)": 18.15},
        major_pivots=[("(0)", Pivot(0, "", 44.95, "H")), ("(3)", Pivot(9, "", 29.3, "L"))],
    )
    plan = build_dual_scenario(res, 24.2)
    assert plan is not None and plan.pivot_price == 29.3
    assert not plan.primary.rising and plan.primary.target_prices == [22.39, 18.15]
    assert plan.alternate.rising and all(t > 29.3 for t in plan.alternate.target_prices)
    marks = reached_marks(res, 24.2)
    assert marks[27.82] == "▼已破" and 24.13 not in marks
    assert live_targets(plan.primary, 20.0) == [18.15]
    assert live_targets(plan.primary, 17.0) == []


def _day_bars(day, hl_pairs):
    return [{"t": f"{day}{9 + i:02d}00", "o": (h + l) / 2, "h": h, "l": l, "c": (h + l) / 2}
            for i, (h, l) in enumerate(hl_pairs)]


def test_w4_failed_c_upgrade_to_converging_triangle():
    days = ["20261201", "20261202", "20261203", "20261204", "20261207", "20261208"]
    df = pd.DataFrame({"date": [f"{d[:4]}-{d[4:6]}-{d[6:]}" for d in days]})
    w4 = Wave4State(
        "STATE_B_TRUNCATED_C", "失敗C", "",
        subs=[("4-a", Pivot(0, "12/01", 100.0, "L")), ("4-b", Pivot(1, "12/02", 110.0, "H")),
              ("4-c", Pivot(2, "12/03", 104.0, "L"))],
    )
    bars = (_day_bars("20261201", [(103, 100), (102, 100.5)]) + _day_bars("20261202", [(108, 104), (110, 106)])
            + _day_bars("20261203", [(106, 104), (107, 105)]) + _day_bars("20261204", [(108, 105), (108.5, 106)])
            + _day_bars("20261207", [(107, 105), (106.5, 105.5)]) + _day_bars("20261208", [(107, 105.8), (107.2, 106)]))
    zz = [{"t": "202612030900", "price": 104.0, "kind": "L"}, {"t": "202612041000", "price": 108.5, "kind": "H"},
          {"t": "202612070900", "price": 105.0, "kind": "L"}]
    up = upgrade_failed_c_triangle(w4, df, bars, zz, p3_price=115.0)
    assert up is not None and up.state == "STATE_C_TRIANGLE" and up.label == "收斂三角"
    assert [lab for lab, _ in up.subs] == ["4-a", "4-b", "4-c", "4-d", "4-e"]
    assert up.upper60[0] == ("202612021000", 110.0) and up.upper60[1] == ("202612041000", 108.5)
    assert up.lower60[1] == ("202612070900", 105.0)
    broken = [dict(b) for b in bars]
    broken[-1]["c"] = 116.0
    assert upgrade_failed_c_triangle(w4, df, broken, zz, p3_price=115.0) is None
    high_d = [dict(z) for z in zz]
    high_d[1]["price"] = 111.0
    assert upgrade_failed_c_triangle(w4, df, bars, high_d, p3_price=115.0) is None


def test_macd_divergence_note_needs_two_pivots():
    bars = [{"t": f"2026120{d}{h:02d}00", "c": 100.0 + i * 0.1} for i, (d, h) in
            enumerate((d, h) for d in range(1, 9) for h in range(9, 14))]
    assert macd_divergence_note(bars, [], True, str) == ""


def test_corrective_abc_is_layer_two():
    assert "修正" in _LAYER_NAME[2]


def _impulse_like_df():
    import numpy as np

    pts = [80, 60, 70, 64, 90, 80, 120, 108, 115]
    closes = []
    for a, b in zip(pts, pts[1:]):
        closes.extend(np.linspace(a, b, 9)[:-1].tolist())
    closes.append(pts[-1])
    d = [x.strftime("%Y-%m-%d") for x in pd.bdate_range(start="2026-06-01", periods=len(closes))]
    return pd.DataFrame(
        [(d[i], c, c + 0.2, c - 0.2, c, 3000.0) for i, c in enumerate(closes)],
        columns=["date", "open", "high", "low", "close", "volume"],
    )


def test_main_chart_excludes_subwave_triangle_lines(tmp_path: Path, monkeypatch):
    from scenario_forecast_chart import render_scenario_layout

    df = _impulse_like_df()
    res = analyze_wave_structure(df, "T9", "測試")
    res.mode = "IMPULSE_BULL"
    res.major_pivots = [
        ("(0)", Pivot(8, "", 60.0, "L")), ("(1)", Pivot(32, "", 90.0, "H")), ("(2)", Pivot(40, "", 80.0, "L")),
        ("(3)", Pivot(48, "", 120.0, "H")), ("(4)", Pivot(56, "", 108.0, "L")),
    ]
    res.invalidation_price = 90.0
    res.fib_levels = {"W4回測 0.382": 108.6}
    res.targets = {"W5_0.618x": 126.0, "W5_1.00x": 150.0}
    res.dual_scenario = build_dual_scenario(res, float(df["close"].iloc[-1]))
    assert res.dual_scenario is not None
    base = res.pattern[0] if res.pattern else SimpleNamespace(code="IMPULSE_W4", label="多頭推動・第4浪修正", note="")
    tri = SimpleNamespace(code="TRIANGLE", label="收斂三角", note="", upper_line=((50, 118.0), (60, 116.0)),
                          lower_line=((52, 108.0), (62, 110.0)))
    res.pattern = (base, tri)
    grab = {}
    orig_close = plt.close

    def _grab(fig=None):
        if fig is not None and hasattr(fig, "axes"):
            grab["fig"] = fig
        return orig_close(fig)

    monkeypatch.setattr(plt, "close", _grab)
    render_scenario_layout(df, res, stock_id="T9", stock_name="測試", out_path=str(tmp_path / "t9.png"))
    main_ax = grab["fig"].axes[0]
    tri_lines = [ln for ln in main_ax.lines if ln.get_linestyle() == "-." and ln.get_color() in ("#fb923c", "#38bdf8")]
    assert tri_lines == []
    import re

    main_txt = " ".join(t.get_text() for t in main_ax.texts)
    assert not re.search(r"4-[a-e]", main_txt)
    cols = [a.arrow_patch.get_edgecolor() for a in main_ax.texts if getattr(a, "arrow_patch", None) is not None]
    assert any(matplotlib.colors.same_color(c, PRIMARY_COL) for c in cols)


def test_break_vol_confirmed_needs_volume_on_first_close_above():
    from elliott_wave_engine import _break_vol_confirmed

    df = pd.DataFrame({"close": [10, 10, 10, 10, 10, 10.6, 10.8], "volume": [100] * 5 + [110, 300]})
    assert not _break_vol_confirmed(df, 10.5, 0, 6)
    df.loc[5, "volume"] = 130
    assert _break_vol_confirmed(df, 10.5, 0, 6)
    assert not _break_vol_confirmed(df, 11.0, 0, 6)


def _impulse_frame(knots, n=60, tail_low=None):
    """knots: (idx, price) 線性收盤；量能全滿，讓突破 (1) 過量能閘。"""
    import numpy as np

    close = np.zeros(n)
    for (i0, p0), (i1, p1) in zip(knots, knots[1:]):
        for i in range(i0, i1 + 1):
            close[i] = p0 + (p1 - p0) * (i - i0) / (i1 - i0)
    low = close - 1.0
    if tail_low is not None:
        idx, px = tail_low
        low[idx] = px
    dates = pd.bdate_range("2026-01-05", periods=n).strftime("%Y-%m-%d")
    return pd.DataFrame({
        "date": dates, "open": close, "high": close + 1.0, "low": low, "close": close, "volume": 1000.0,
    })


def _piv(df, idx, price, kind):
    return Pivot(idx, pd.to_datetime(df["date"].iloc[idx]).strftime("%m/%d"), price, kind)


def test_w3_not_shortest_blocks_five_done():
    """W3 同時短於 W1 與 W5（仍 ≥ W1 的 85%，才進得了五浪完成分支）→ 不升級大浪(II)，退回第 4 浪。"""
    from elliott_wave_engine import _try_bull_impulse

    knots = [(0, 100), (4, 100), (12, 200), (18, 150), (28, 240), (34, 210), (44, 330), (50, 300), (59, 250)]
    df = _impulse_frame(knots, tail_low=(50, 250))
    seq = [
        _piv(df, 4, 100, "L"), _piv(df, 12, 200, "H"), _piv(df, 18, 150, "L"),
        _piv(df, 28, 240, "H"), _piv(df, 34, 210, "L"), _piv(df, 44, 330, "H"),
    ]
    res = _try_bull_impulse(df, seq, "T3", "鐵律")
    assert res is not None and res.mode == "IMPULSE_BULL"
    assert any("擴延翻轉線" in ln and "未過" in ln for ln in res.stage_lines)
    assert res.mode != "MAJOR_WAVE2_PULLBACK"

    df2 = _impulse_frame(
        [(0, 100), (4, 100), (12, 200), (18, 150), (28, 360), (34, 300), (44, 400), (50, 340), (59, 360)],
        tail_low=(50, 340),
    )
    done = _try_bull_impulse(df2, [
        _piv(df2, i, p, k) for (i, p, k) in (
            (4, 100, "L"), (12, 200, "H"), (18, 150, "L"), (28, 360, "H"), (34, 300, "L"), (44, 400, "H"),
        )
    ], "T3", "鐵律")
    assert done is not None and done.mode == "MAJOR_WAVE2_PULLBACK"

    df3 = _impulse_frame(
        [(0, 100), (4, 100), (12, 200), (18, 150), (28, 240), (34, 210), (44, 270), (50, 230), (59, 250)],
        tail_low=(50, 230),
    )
    shorter_w5 = _try_bull_impulse(df3, [
        _piv(df3, i, p, k) for (i, p, k) in (
            (4, 100, "L"), (12, 200, "H"), (18, 150, "L"), (28, 240, "H"), (34, 210, "L"), (44, 270, "H"),
        )
    ], "T3", "鐵律")
    assert shorter_w5 is not None and shorter_w5.mode == "MAJOR_WAVE2_PULLBACK"
