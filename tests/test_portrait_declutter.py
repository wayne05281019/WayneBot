# -*- coding: utf-8 -*-
"""直式情境圖去擁擠：日期軸只寫日期、價量刻度分軸、卡片戰術跟結構同邊、興櫃均價線用官方均價。"""
import re
from types import SimpleNamespace

import matplotlib

matplotlib.use("Agg")

import pytest  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402


def _df(rows):
    d = pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"])
    d.insert(0, "date", pd.bdate_range("2026-09-01", periods=len(d)).strftime("%Y-%m-%d"))
    return d


def _swing(n=80):
    rows = []
    for i in range(n):
        c = 100 + 18 * np.sin(i / 7.0) + i * 0.4
        rows.append([c - 0.8, c + 1.2, c - 1.4, c, 2500.0 + 400 * (i % 5)])
    return _df(rows)


def _render_portrait(tmp_path, df):
    from elliott_wave_engine import analyze_wave_structure
    from scenario_forecast_chart import render_scenario_layout

    res = analyze_wave_structure(df, "T9", "測試")
    captured = {}
    orig_close = plt.close

    def _grab(fig=None):
        captured["fig"] = fig
        return orig_close(fig)

    plt.close = _grab
    try:
        out = render_scenario_layout(df, res, stock_id="T9", stock_name="測試", out_path=str(tmp_path / "p.png"))
    finally:
        plt.close = orig_close
    assert out
    fig = captured["fig"]
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    FigureCanvasAgg(fig)
    assert fig.get_figheight() > fig.get_figwidth()
    return fig, res


def test_portrait_x_ticks_are_dates_without_wave_words(tmp_path):
    from chart_audit import _visible_ticklabels, assert_date_ticks

    fig, _res = _render_portrait(tmp_path, _swing())
    seen = 0
    for ax in fig.axes:
        for lab in _visible_ticklabels(ax.xaxis):
            raw = lab.get_text().strip()
            seen += 1
            assert re.fullmatch(r"\d{2}/\d{2}", raw), raw
            assert not any(w in raw for w in ("浪", "修正", "推動")), raw
    assert seen >= 3
    assert assert_date_ticks(fig) == []


def test_portrait_price_and_volume_ticks_do_not_overlap(tmp_path):
    from chart_audit import _visible_ticklabels, assert_axis_ticks_apart

    fig, _res = _render_portrait(tmp_path, _swing())
    main = next(ax for ax in fig.axes if getattr(ax, "_wayne_role", "") == "main")
    vol = next(ax for ax in fig.axes if getattr(ax, "_wayne_role", "") == "volume")
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    price = [t.get_window_extent(rend) for t in _visible_ticklabels(main.yaxis)]
    volume = [t.get_window_extent(rend) for t in _visible_ticklabels(vol.yaxis)]
    assert price and volume
    assert not any(a.overlaps(b) for a in price for b in volume)
    assert min(a.y0 for a in price) > max(b.y1 for b in volume)
    assert assert_axis_ticks_apart(fig) == []
    assert not fig.legends


def test_main_marks_clear_and_no_legend_on_date_row(tmp_path):
    from chart_audit import assert_main_marks_clear

    fig, _res = _render_portrait(tmp_path, _swing())
    assert assert_main_marks_clear(fig) == []


def test_date_tick_audit_flags_wave_words_and_glued_dates():
    from chart_audit import assert_date_ticks

    fig = plt.figure(figsize=(7.5, 10.5))
    ax = fig.add_axes([0.1, 0.5, 0.3, 0.3])
    ax.set_xlim(0, 10)
    ax.set_xticks([1, 1.05, 6])
    ax.set_xticklabels(["12/01", "12/02", "(3)浪"])
    bad = assert_date_ticks(fig)
    plt.close(fig)
    assert "日期刻度互壓" in bad
    assert any(b.startswith("日期軸寫浪名") for b in bad)


def test_axis_tick_audit_flags_price_on_volume():
    from chart_audit import assert_axis_ticks_apart

    fig = plt.figure(figsize=(7.5, 10.5))
    main = fig.add_axes([0.1, 0.50, 0.3, 0.2])
    vol = fig.add_axes([0.1, 0.45, 0.3, 0.05])
    main._wayne_role = "main"
    vol._wayne_role = "volume"
    main.set_ylim(100, 200)
    vol.set_ylim(0, 5000)
    bad = assert_axis_ticks_apart(fig)
    plt.close(fig)
    assert bad


def test_card_side_conflicts():
    from chart_audit import card_side_conflicts

    assert card_side_conflicts("bull", "結構：W底\n【禁恐慌殺低】空頭五波已近尾聲") == ["多頭結構配空頭五波尾聲"]
    assert card_side_conflicts("bear", "主力：【低檔吸籌建倉】") == ["空頭結構配低檔吸籌"]
    assert card_side_conflicts("both", "主力：【低檔吸籌建倉】", bear_impulse=True) == ["空頭結構配低檔吸籌"]
    assert card_side_conflicts("bull", "主力：【低檔吸籌建倉】") == []
    assert card_side_conflicts("bear", "【禁恐慌殺低】空頭五波已近尾聲") == []


def _piv(price, kind="L"):
    return SimpleNamespace(price=price, kind=kind, idx=0, date_str="20261201")


def _view_res(**kw):
    base = dict(
        mode="CHART_PATTERN", chart_pattern=None, major_pivots=[], active_sub_pivots=[],
        invalidation_price=None, targets={}, fib_levels={}, stage_lines=[], title_badge="",
        main_force=None, tape_note="", midway_subwave_plan="", extended=False,
        rebound_lo=0.0, rebound_hi=0.0,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_w_feet_merge_onto_the_defense_slot():
    from scenario_forecast_chart import _key_levels

    ax = SimpleNamespace(_wayne_target=(526.5, "目標", "#FB923C"))
    levels = [
        (260.0, "右腳底 260.0", "#fdba74"),
        (280.0, "左腳底 280.0", "#fdba74"),
        (100.0, "0.618 100.0", "#ffffff"),
    ]
    texts = " ".join(label for _, label, _ in _key_levels(ax, levels, 260.0))
    assert "防守 260.0" in texts
    assert "右腳底／防守" not in texts
    assert "左腳底 280.0" in texts
    assert "0.618" not in texts


def test_bull_pattern_under_neck_never_says_bear_five_waves_done():
    from scenario_view_model import _readout, bear_phase

    cp = SimpleNamespace(code="DOUBLE_BOTTOM", side="bull", neck=391.0, name="W底（雙重底）", target=526.5)
    res = _view_res(chart_pattern=cp, rebound_lo=324.0, rebound_hi=417.0,
                    major_pivots=[("左腳底", _piv(260.0)), ("頸", _piv(391.0, "H")), ("右腳底", _piv(260.0))])
    assert bear_phase(res, 300.0) == ""
    out = _readout(res, 300.0, 120)
    assert "空頭五波" not in out["bear_note"]
    assert "禁恐慌殺低" not in out["bear_note"]


def test_bottom_abc_bounce_has_no_bear_exhaustion_paragraph():
    from scenario_view_model import _readout

    res = _view_res(mode="BOTTOM_ABC_BOUNCE", rebound_lo=1970.0, rebound_hi=2350.0,
                    major_pivots=[("A", _piv(2350.0, "H")), ("B", _piv(1960.0))])
    out = _readout(res, 2020.0, 120)
    assert "空頭五波" not in out["bear_note"]


def test_bear_impulse_fifth_wave_gets_panic_guard_not_accumulation():
    from scenario_view_model import _readout, bear_phase

    res = _view_res(
        mode="IMPULSE_BEAR", rebound_lo=24.3, rebound_hi=27.65,
        major_pivots=[("(0)", _piv(44.95, "H")), ("(3)", _piv(29.3)), ("(4)", _piv(33.8, "H")), ("(5)", _piv(22.65))],
    )
    assert bear_phase(res, 24.35) == "exhaustion"
    out = _readout(res, 24.35, 120)
    bear = out["bear_note"]
    assert "禁恐慌殺低" in bear and "～" in bear and "元" in bear
    assert "低檔吸籌" not in out["intent_tag"]


def test_bear_impulse_early_wave_is_not_exhaustion():
    from scenario_view_model import _readout, bear_phase

    res = _view_res(mode="IMPULSE_BEAR", major_pivots=[("(0)", _piv(50.0, "H")), ("(1)", _piv(40.0))])
    assert bear_phase(res, 41.0) == "impulse"
    out = _readout(res, 41.0, 120)
    assert "空頭五波已近尾聲" not in out["bear_note"]
    assert "低檔吸籌" not in out["intent_tag"]


def test_bear_pattern_above_neck_is_not_accumulation():
    from scenario_view_model import _readout

    cp = SimpleNamespace(code="DOUBLE_TOP", side="bear", neck=96.6, name="M頭", target=87.5)
    res = _view_res(chart_pattern=cp)
    out = _readout(res, 100.5, 120)
    assert "低檔吸籌" not in out["intent_tag"]


def test_wrap_cjk_keeps_numbers_whole_and_no_orphan():
    from scenario_forecast_chart import _disp_w, _wrap_cjk

    text = "中途：突破頸線 391.0 後，中途預判 a-b-c 回測頸線或 3-3-5 橫盤再攻，終點 526.5"
    for width in (12, 14, 16, 18, 22):
        lines = _wrap_cjk(text, width)
        joined = "".join(ln.strip() for ln in lines).replace(" ", "")
        assert joined == text.replace(" ", "")
        for tok in ("391.0", "526.5", "a-b-c", "3-3-5"):
            assert any(tok in ln for ln in lines), (width, tok, lines)
        dated = _wrap_cjk("背景：前日（12/08）收盤：處置盤整", width)
        assert any("前日（12/08）收盤" in ln for ln in dated), (width, dated)
        assert all(len(ln.strip()) > 1 for ln in lines), (width, lines)
        assert all(_disp_w(ln) <= width + 2 for ln in lines), (width, lines)


def test_avg_trail_uses_official_avg_and_skips_invalid_points():
    from scenario_forecast_chart import _avg_trail_points, _paint_avg_trail

    df = pd.DataFrame({
        "date": ["20261201", "20261202", "20261203", "20261204", "20261205", "20261208"],
        "close": [30.0, 31.0, 0.0, 32.0, 33.0, 34.0],
        "avg_price": [29.5, float("nan"), -1.0, 31.8, 0.0, 33.6],
        "no_trade_fill": [False, False, False, False, False, True],
    })
    pts = _avg_trail_points(df)
    assert pts == [("20261201", 29.5), ("20261202", 31.0), ("20261204", 31.8), ("20261205", 33.0)]

    fig = plt.figure(figsize=(7.5, 10.5))
    ax = fig.add_axes([0.64, 0.49, 0.28, 0.35])
    _paint_avg_trail(ax, df)
    assert len(ax.lines[0].get_ydata()) == 4
    assert list(ax.lines[0].get_ydata()) == [29.5, 31.0, 31.8, 33.0]
    assert all(np.isfinite(v) and v > 0 for v in ax.lines[0].get_ydata())
    assert not ax.patches
    plt.close(fig)


def test_avg_trail_without_avg_column_falls_back_to_close():
    from scenario_forecast_chart import _avg_trail_points

    df = pd.DataFrame({"date": ["20261201", "20261202", "20261203"], "close": [10.0, float("nan"), 11.0]})
    assert _avg_trail_points(df) == [("20261201", 10.0), ("20261203", 11.0)]


def test_official_window_is_not_a_future_axis_date():
    from chart_audit import assert_no_future_dates

    class _T:
        def __init__(self, text):
            self._t = text

        def get_text(self):
            return self._t

    class _Ax:
        def __init__(self, texts, ticks):
            self.texts = texts
            self._ticks = ticks

        def get_xticklabels(self):
            return self._ticks

    class _Fig:
        def __init__(self, texts, ticks):
            self.texts = texts
            self.axes = [_Ax([], ticks)]

    asof = "20260915"
    official = _Fig([_T("[2分盤處置 12/04~12/10]｜即時報價暫時無法取得，以下為 12/10 官方收盤基準")], [_T("09/15")])
    assert assert_no_future_dates(official, asof) == []
    future_tick = _Fig([], [_T("12/26")])
    assert any("12/26" in item for item in assert_no_future_dates(future_tick, asof))
    pivot = _Fig([_T("大(3)頂 803(12/26)")], [])
    assert any("12/26" in item for item in assert_no_future_dates(pivot, "20261216"))


def test_portrait_stack_is_full_width(tmp_path):
    from chart_audit import assert_portrait_stack

    fig, _res = _render_portrait(tmp_path, _swing())
    assert assert_portrait_stack(fig) == []
    main = next(ax for ax in fig.axes if getattr(ax, "_wayne_role", "") == "main")
    inset = next(ax for ax in fig.axes if getattr(ax, "_wayne_inset", False))
    assert main.get_position().y0 > inset.get_position().y1


def test_logic_contracts_cover_the_four_names():
    from chart_audit import painted_badge
    from scenario_view_model import build_scenario_view, portrait_card_rows

    thin = SimpleNamespace(
        mode="FALLBACK_VPA", title_badge="爆量", extended=False, trailing_stop=0,
        invalidation_price=28.0, plan=SimpleNamespace(trail_stop=29.4), targets={},
        major_pivots=[], active_sub_pivots=[], face={"audit": {"script_probs": (34, 33, 33)}},
        main_force=SimpleNamespace(tag="興櫃量能不足", detail="量 12 張 < 20，不判帶量", bias="neutral"),
        disposition=None, chart_pattern=None, dual_scenario=None, stage_lines=[],
    )
    vm = build_scenario_view(
        thin, db_path="", stock_id="1260",
        prev_close=30.2, last_bar={"open": 30.2, "high": 30.75, "low": 30.0, "close": 30.1, "volume": 12},
    )
    left, _right = portrait_card_rows(thin)
    blob = " ".join(left)
    assert vm.intent_tag == "【量縮觀望・暫不判主力】"
    assert "低檔吸籌" not in blob and "出貨" not in blob

    strong = SimpleNamespace(
        mode="CHART_PATTERN", title_badge="W底", extended=False, trailing_stop=0,
        invalidation_price=250.0, plan=SimpleNamespace(trail_stop=260.0),
        targets={"0.618x": 391.0, "1.000x": 450.0},
        major_pivots=[], active_sub_pivots=[], face={"audit": {"script_probs": (40, 30, 30)}},
        main_force=SimpleNamespace(tag="裸K中性整理", detail="量為 5 日均量 1.8 倍，K 棒無明確表態", bias="neutral"),
        disposition=None, chart_pattern=SimpleNamespace(name="W底（雙重底）", neck=391.0, code="W", side="bull"),
        dual_scenario=None, stage_lines=[],
    )
    vm = build_scenario_view(
        strong, db_path="", stock_id="2408", prev_close=278.5,
        last_bar={"open": 277, "high": 305.5, "low": 260, "close": 300, "volume": 9000, "vol_ratio": 1.8},
    )
    assert "中性整理" not in vm.naked_line and "無明確表態" not in vm.naked_line
    assert "強勢" in vm.naked_line or "下影" in vm.naked_line

    top = SimpleNamespace(price=739.0, kind="H", idx=8, date_str="20261101")
    breakout = SimpleNamespace(
        mode="IMPULSE_BULL", title_badge="多頭", extended=False, trailing_stop=0,
        invalidation_price=575.0, plan=SimpleNamespace(trail_stop=600.0, period="洗盤／換手觀察期"),
        targets={"W5_1.000x": 860.0},
        major_pivots=[("(3)", top)], active_sub_pivots=[],
        face={"audit": {"script_probs": (40, 30, 30), "price": 803}, "limit": "漲停"},
        main_force=SimpleNamespace(tag="點火突破", detail="爆量漲停", bias="bullish"),
        disposition=None, chart_pattern=None, dual_scenario=None, stage_lines=[],
    )
    build_scenario_view(
        breakout, db_path="", stock_id="7717", prev_close=730,
        last_bar={"open": 729, "high": 803, "low": 682, "close": 803, "volume": 5000, "vol_ratio": 2.2},
    )
    badge = painted_badge(breakout)
    assert badge and badge[0] == "攻擊突破期／主升推進期"
    assert "洗盤" not in badge[0]

    locked = SimpleNamespace(
        mode="BOTTOM_ABC_BOUNCE", title_badge="洗盤", extended=False, trailing_stop=0,
        invalidation_price=400.0, plan=SimpleNamespace(trail_stop=435.5),
        targets={"1.000x": 819.2}, major_pivots=[], active_sub_pivots=[],
        face={"audit": {"script_probs": (45, 30, 25)}},
        main_force=SimpleNamespace(tag="處置縮量鎖碼", detail="籌碼未鬆", bias="bullish"),
        disposition=SimpleNamespace(is_disposition=True, tag="2分盤處置"),
        chart_pattern=None, dual_scenario=None, stage_lines=[],
    )
    vm = build_scenario_view(
        locked, db_path="", stock_id="8046", prev_close=483.5,
        last_bar={"open": 490, "high": 510, "low": 470, "close": 503, "volume": 800, "vol_ratio": 0.4},
    )
    _left, right = portrait_card_rows(locked)
    disc = " ".join(right)
    assert "守" in vm.entry and "435.5" in vm.entry and "不追高" in vm.entry
    assert "減碼" not in vm.entry and "減碼" not in disc


def test_script_c_breaks_above_price_and_range_holds_price():
    from scenario_view_model import portrait_card_rows

    vm = SimpleNamespace(
        structure_zh="W底", week_seat="", subwave_progress="內部 5 小波進度，沿結構碼滾動。非買訊。",
        midway_plan="", naked_line="帶量長下影拉升收高", intent_tag="【低檔吸籌建倉】",
        mtf_resonance="A+", rr_ratio=5.66, scripts=(), defense=260.0, last_close=300.0,
        sub4_lo=324.0, sub4_hi=417.0, entry="進場：守區間", trailing_stop=0, change_pct=7.72,
        fib_wait_days=0,
    )
    res = SimpleNamespace(
        scenario_view=vm, chart_pattern=SimpleNamespace(neck=391.0, name="W底"),
        targets={"型態目標": 526.5}, fib_levels={}, rebound_lo=324.0, rebound_hi=417.0,
        disposition=None, main_force_asof="", face={},
    )
    _left, right = portrait_card_rows(res)
    text = "\n".join(right)
    script_c = next(line for line in right if line.startswith("劇本丙"))
    script_b = next(line for line in right if line.startswith("劇本乙"))
    assert "391" in script_c and "526.5" in script_c and "260" not in script_c
    assert "260" in script_b and "417" in script_b
    assert "執行紀律：進場：" not in text
    assert "前段平台待收盤" not in text
    assert not any(line.endswith("，") for line in _left)


def test_emerging_under_20_lots_blocks_accumulation():
    from scenario_view_model import _readout, portrait_card_rows

    res = _view_res(
        open_is_ref=True,
        mode="CHART_PATTERN",
        main_force=SimpleNamespace(tag="低檔吸籌", detail="探底", bias="bull"),
        chart_pattern=SimpleNamespace(name="對稱三角", code="TRI_SYM", side="both", neck=33.0),
        targets={"目標": 40.0},
    )
    blocked = _readout(res, 30.1, 40, volume_lots=12)
    assert blocked["intent_tag"] == "【量縮觀望・暫不判主力】"
    assert "低檔吸籌" not in blocked["intent_tag"]
    assert blocked["mtf_resonance"] in ("B", "C")
    edge = _readout(res, 30.1, 40, volume_lots=19.9)
    assert "低檔吸籌" not in edge["intent_tag"]
    listed = _readout(
        _view_res(main_force=SimpleNamespace(tag="低檔吸籌", detail="", bias="bull")),
        30.1, 40, volume_lots=12,
    )
    assert listed["intent_tag"] == "【低檔吸籌建倉】"
    enough = _readout(res, 30.1, 40, volume_lots=20)
    assert enough["intent_tag"] == "【低檔吸籌建倉】"
    res.scenario_view = SimpleNamespace(
        structure_zh="整理", week_seat="", subwave_progress="", midway_plan="",
        naked_line="量能不足", intent_tag=blocked["intent_tag"], mtf_resonance="B",
        rr_ratio=1.2, scripts=(), defense=28.0, last_close=30.1, sub4_lo=0, sub4_hi=0,
        entry="守區間", trailing_stop=0, change_pct=0.3, fib_wait_days=0,
    )
    left, _right = portrait_card_rows(res)
    assert "低檔吸籌" not in " ".join(left)


def test_thin_volume_resonance_stops_at_b():
    from scenario_view_model import _readout

    res = _view_res(
        main_force=SimpleNamespace(tag="量能不足", detail="<20張 不判帶量"),
        targets={"目標": 80.0}, fib_levels={"防守": 20.0},
    )
    out = _readout(res, 30.0, 40)
    assert out["intent_tag"] == "【量縮觀望・暫不判主力】"
    assert out["mtf_resonance"] == "B"


def test_bull_subwave_progress_watches_the_prior_low():
    from scenario_view_model import _readout

    res = SimpleNamespace(
        mode="CHART_PATTERN", title_badge="W底", extended=False, trailing_stop=0,
        invalidation_price=250.0, plan=SimpleNamespace(trail_stop=260.0),
        targets={"目標": 526.5}, major_pivots=[],
        active_sub_pivots=[("2", SimpleNamespace())],
        face={}, main_force=SimpleNamespace(tag="低檔吸籌", detail="", bias="bull"),
        disposition=None, chart_pattern=SimpleNamespace(name="W底", neck=391.0, code="W", side="bull"),
        dual_scenario=None, stage_lines=[], tape_note="",
    )
    out = _readout(res, 300.0, 40)
    assert "未破前低防守前續觀察" in out["subwave_progress"]
    assert "守 260.00" not in out["subwave_progress"] and "526.50" not in out["subwave_progress"]
    assert out["subwave_progress"].count("觀察") == 1
    assert "續抱" not in out["subwave_progress"]


def test_volume_date_bbox_must_not_cover_bars_or_cards():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyBboxPatch

    from chart_audit import assert_portrait_dates_clear

    fig = plt.figure(figsize=(7.5, 11.25), dpi=80)
    ax = fig.add_axes([0.05, 0.50, 0.8, 0.08])
    ax._wayne_role = "volume"
    ax.bar([0, 1, 2], [3, 5, 4])
    ax.set_xticks([1])
    ax.set_xticklabels(["07/02"])
    ax.tick_params(axis="x", pad=-18)
    for lab in ax.get_xticklabels():
        lab.set_va("bottom")
    covered = assert_portrait_dates_clear(fig)
    assert any("量柱" in item for item in covered)
    ax.tick_params(axis="x", pad=2, length=0)
    for lab in ax.get_xticklabels():
        lab.set_va("top")
    fig.add_artist(FancyBboxPatch((0.05, 0.02), 0.9, 0.55, boxstyle="round,pad=0.01", transform=fig.transFigure))
    cut = assert_portrait_dates_clear(fig)
    assert any("卡片" in item for item in cut)
    plt.close(fig)


def test_measure_labels_are_chinese_without_underscores():
    from scenario_view_model import _measure_line

    line = _measure_line(SimpleNamespace(targets={"W5_0.618x": 860.0, "C波_0.618x": 90.0}, fib_levels={}))
    assert "_" not in line
    assert "第5波" in line and "0.618倍" in line
    bare = _measure_line(SimpleNamespace(targets={"第5_0.618x": 860.0}, fib_levels={}))
    assert "第5波 0.618倍" in bare
    ratio = _measure_line(SimpleNamespace(targets={"0.382x": 819.2}, fib_levels={}))
    assert "0.382倍" in ratio and "819.2" in ratio


def test_cycle_peak_eps_stays_inside_two_and_a_half_times_price():
    from valuation_river import _scenario_track, cycle_basis_eps

    river = [{"px": 11.17 * 20, "pe": 20.0}] * 8 + [{"px": 300.0, "pe": 300.0 / 52.86}]
    used, note = cycle_basis_eps(52.86, river)
    assert used == pytest.approx(11.17, rel=0.01)
    assert "極端週期" in note
    boxes, _cap = _scenario_track(
        300.0, used, {"p25": 14.5, "p50": 19.0, "p75": 41.0, "p95": 130.0}, 40.0,
    )
    assert boxes[-1]["price"] <= 300.0 * 2.5 + 0.01
    assert boxes[-1]["price"] < 1000
    assert boxes[0]["span"] == boxes[1]["span"] < 0.98
    assert boxes[2]["price"] < boxes[3]["price"]
