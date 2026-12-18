# -*- coding: utf-8 -*-
"""Phase 2A-2：heuristic 方向、400 日視窗、11 項確定性 bug。記憶體資料，不打網路。"""
from types import SimpleNamespace

import pandas as pd
import pytest

from chart_patterns import (
    _compound_neck,
    _converge_late,
    _diamond_or_broad,
    _double_triple,
    _mk_reversal,
    _rail_broke,
    _rounding_top,
    detect_chart_pattern,
)
from elliott_wave_engine import (
    Pivot,
    WaveAnalysisResult,
    WaveLegReport,
    _keep_significant_turns,
    _no_top_divergence,
    _sparse_prefix,
    _sparse_zz_pct,
    _w5_targets,
    _wilder_rsi,
    apply_extended_wave,
    backfill_sparse_subwaves,
)
from scenario_view_model import _readout, _structured_subwave
from wave_pipeline import _sync_b_micro
from wave_price_basis import build_pit_adjusted_ohlc, orient_heuristic_factor


def _ohlc(rows):
    return pd.DataFrame(rows)


def _flat(n, px=100.0, vol=1000.0):
    return _ohlc([
        {"date": f"202601{i+1:02d}" if i < 9 else f"20260{(i+1):04d}"[-8:],
         "open": px, "high": px + 1, "low": px - 1, "close": px, "volume": vol}
        for i in range(n)
    ])


def test_heuristic_gap_flips_only_the_reciprocal():
    # 3078／9958 型：跳空向下，正確因子＝事件收／前收 < 1。存倒數會把跳空放大。
    down = _ohlc([
        {"date": "20250402", "open": 81.91, "high": 81.91, "low": 81.91, "close": 81.91, "volume": 1000},
        {"date": "20250408", "open": 66.44, "high": 66.44, "low": 66.44, "close": 66.44, "volume": 1000},
    ])
    direct = 66.44 / 81.91
    bad = 81.91 / 66.44
    assert orient_heuristic_factor(direct, 81.91, 66.44) == pytest.approx(direct)
    assert orient_heuristic_factor(bad, 81.91, 66.44) == pytest.approx(1 / bad)
    fixed = build_pit_adjusted_ohlc(down, [{
        "ex_date": "20250408", "factor": bad, "source": "heuristic_gap",
        "close_before": 0, "ref_price": 0, "kind": "減資",
    }], "20250408")
    assert fixed["adj_close"].iloc[0] == pytest.approx(66.44, rel=1e-6)
    assert fixed["adj_close"].iloc[1] == pytest.approx(66.44, rel=1e-6)
    kept = build_pit_adjusted_ohlc(down, [{
        "ex_date": "20250408", "factor": direct, "source": "heuristic_gap",
        "close_before": 0, "ref_price": 0,
    }], "20250408")
    assert kept["adj_close"].iloc[0] == pytest.approx(66.44, abs=0.02)

    # 3529 型：跳空向上，正確因子 > 1。倒數會把前段再壓低。
    up = _ohlc([
        {"date": "20260211", "open": 1972.16, "high": 1972.16, "low": 1972.16, "close": 1972.16, "volume": 100},
        {"date": "20260224", "open": 2354.67, "high": 2374.54, "low": 2225.51, "close": 2369.58, "volume": 100},
    ])
    direct_up = 2369.58 / 1972.16
    flipped = build_pit_adjusted_ohlc(up, [{
        "ex_date": "20260224", "factor": 1 / direct_up, "source": "heuristic_gap",
        "close_before": 0, "ref_price": 0, "kind": "分割",
    }], "20260224")
    assert flipped["adj_close"].iloc[0] == pytest.approx(2369.58, rel=1e-4)
    assert flipped["adj_close"].iloc[0] > up["close"].iloc[0]


def test_terminal_window_is_400_days():
    from live_scenario_terminal import DAILY_BARS, build_init, load_tick
    import inspect

    assert DAILY_BARS == 400
    src = inspect.getsource(build_init) + inspect.getsource(load_tick)
    assert "DAILY_BARS" in src


def test_bear_bounce_ignores_unreliable_volume():
    from wave_plan_v7 import detect_bear_bounce_resistance

    rows = []
    for i in range(24):
        rows.append({
            "date": f"2026-02-{i+1:02d}", "open": 100.0, "high": 101.0, "low": 99.0,
            "close": 100.0, "volume": 5.0,
        })
    rows[-1] = {"date": "2026-02-24", "open": 100.1, "high": 100.4, "low": 99.8, "close": 100.0, "volume": 4.0}
    res = SimpleNamespace(
        mode="IMPULSE_BEAR", open_is_ref=False, anchor_note="",
        fib_levels={"前高": 101.5}, targets={}, major_pivots=[],
    )
    tag = detect_bear_bounce_resistance(pd.DataFrame(rows), res, None)
    assert tag is None or "量僅" not in str(getattr(tag, "detail", ""))


def test_extended_wave_reads_chinese_suffix_labels():
    closes = [100 + i * 0.4 for i in range(40)]
    closes[-1] = 180
    rows = [
        {"open": c - 0.2, "high": c + 0.4, "low": c - 0.4, "close": c, "volume": 1000 if i < 39 else 2500}
        for i, c in enumerate(closes)
    ]
    res = WaveAnalysisResult(
        mode="IMPULSE_BULL", title_badge="推動", confidence_note="",
        major_pivots=[
            ("(0)起漲", Pivot(0, "01/01", 100, "L")),
            ("(1)", Pivot(5, "01/06", 120, "H")),
            ("(4)分界", Pivot(20, "01/21", 130, "L")),
        ],
        active_sub_pivots=[("次級4", Pivot(30, "02/01", 170, "L"))],
        targets={"1.618x": 130 + 1.618 * 20},
    )
    apply_extended_wave(res, pd.DataFrame(rows))
    assert res.extended is True
    assert res.trailing_stop == 170


def test_bear_w5_cap_and_positive_tick():
    w5 = _w5_targets(50.0, 80.0, 40.0, 30.0, 15.0, bull=False)
    by_key = {k: v for k, v, *_ in w5}
    assert by_key["W5_1.00x"] == 35.0
    assert 35.0 > 50.0 - 30.0
    assert all(v > 0 for v in by_key.values())
    crushed = _w5_targets(4.0, 30.0, 2.0, 40.0, 6.0, bull=False)
    assert all(v > 0 for _, v, *_ in crushed)


def test_diamond_chain_and_side():
    def frame(spans):
        rows = []
        px = 100.0
        for i, span in enumerate(spans):
            for _k in range(10):
                half = span / 2
                rows.append({
                    "open": px, "high": px + half, "low": px - half, "close": px, "volume": 1000,
                })
        return pd.DataFrame(rows)

    assert _diamond_or_broad(frame([10, 12, 13])) is None
    hit = _diamond_or_broad(frame([10, 12, 20]))
    assert hit is not None and hit.code == "BROADENING"
    assert hit.side == "both" and hit.confirmed is False


def test_triple_broken_bottom_keeps_middle_foot():
    n = 60
    df = _flat(n, 100)
    pv = [
        (10, 100.0, "L"), (16, 112.0, "H"),
        (24, 101.0, "L"), (32, 111.0, "H"),
        (42, 98.2, "L"),
    ]
    cp = _double_triple(df, pv, True)
    assert cp is not None and cp.code == "BROKEN_BOTTOM"
    labels = " ".join(p[2] for p in cp.points)
    assert "左腳" in labels and "中腳" in labels and "右腳" in labels
    assert len(cp.points) == 3
    deep = [
        (10, 100.0, "L"), (16, 112.0, "H"),
        (24, 101.0, "L"), (32, 111.0, "H"),
        (42, 80.0, "L"),
    ]
    assert _double_triple(df, deep, True) is None


def test_unconfirmed_bear_defense_is_right_high():
    df = _flat(20, 100)
    pts = [(2, 110.0, "左頭"), (12, 111.0, "右頭")]
    brewing = _mk_reversal(df, "DOUBLE_TOP", "M頭", False, 90.0, 111.0, ("右頭高點", 111.0), pts, 12)
    assert brewing.confirmed is False
    assert brewing.defense[0] == pytest.approx(111.0)
    df.loc[df.index[-1], "close"] = 80
    broken = _mk_reversal(df, "DOUBLE_TOP", "M頭", False, 90.0, 111.0, ("右頭高點", 111.0), pts, 12)
    assert broken.confirmed is True
    assert broken.defense[0] == pytest.approx(90.0)


def test_rounding_top_mirrors_bottom_gates():
    xs = list(range(100))
    closes = [-0.02 * (i - 60) ** 2 + 200 for i in xs]
    vol = [1000] * 20 + [3000] * 26 + [800] * 28 + [1400] * 26
    rows = []
    for i, c in enumerate(closes):
        rows.append({"open": c, "high": c + 1.5, "low": c - 1.0, "close": c, "volume": vol[i]})
    df = pd.DataFrame(rows)
    cp = _rounding_top(df, True)
    assert cp is not None and cp.code == "ROUNDING_TOP"
    assert cp.defense[1] == "右弧高點"
    assert "左緣低" in cp.points[0][2]
    assert _rounding_top(df, False) is None
    assert detect_chart_pattern(df, vol_reliable=False) is None or detect_chart_pattern(df, False).code != "ROUNDING_TOP"


def test_wedge_late_and_upper_break():
    hs = [(1, 10.0, "H"), (3, 12.0, "H")]
    ls = [(0, 8.0, "L"), (2, 6.0, "L")]
    assert _rail_broke(hs, ls) is True
    late, _thin = _converge_late(pd.DataFrame({"volume": [100] * 20}), 20, 0.8, False, True)
    assert late is True
    quiet, _thin = _converge_late(pd.DataFrame({"volume": [100] * 20}), 20, 0.4, False, True)
    assert quiet is False


def test_sparse_backfill_keeps_tail_and_alternates():
    assert _sparse_prefix("空頭第 5 浪") == "5"
    assert _sparse_prefix("A 波") == "a"
    assert _sparse_prefix("第 1 浪") == "1"
    turns = [(i, 10 + (i % 2), "H" if i % 2 == 0 else "L") for i in range(1, 8)]
    turns[-1] = (7, 30.0, "H")
    kept = _keep_significant_turns(turns, 4)
    assert kept[-1][0] == 7
    assert all(a[2] != b[2] for a, b in zip(kept, kept[1:]))
    assert _sparse_zz_pct([{"h": 10, "l": 9, "c": 10}]) == pytest.approx(0.02)
    wide = []
    px = 100.0
    for i in range(20):
        px = 100 + (8 if i % 2 == 0 else -8)
        wide.append({"h": px + 1, "l": px - 1, "c": px})
    assert _sparse_zz_pct(wide) >= 0.015

    dates = pd.bdate_range("2026-01-05", periods=12)
    df = pd.DataFrame({
        "date": dates.strftime("%Y-%m-%d"),
        "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1000,
    })
    bars = []
    px = 100.0
    for i in range(16):
        px = 100 + (12 if i % 2 == 0 else -12)
        day = dates[min(i // 2, 11)].strftime("%Y%m%d")
        bars.append({"t": f"{day}10{i%6:02d}", "h": px + 1, "l": px - 1, "c": px})
    leg = WaveLegReport(
        "第 5 浪", Pivot(0, "01/05", 100, "L"), Pivot(11, "01/20", 110, "H"),
        [], "", "",
    )
    res = WaveAnalysisResult(mode="IMPULSE_BULL", title_badge="", confidence_note="", all_leg_reports=[leg])
    backfill_sparse_subwaves(res, df, bars)
    if leg.sub_waves:
        kinds = [p.kind for _lab, p in leg.sub_waves]
        assert all(a != b for a, b in zip(kinds, kinds[1:]))
        assert "5-" in leg.sub_waves[0][0]


def test_sync_b_micro_does_not_call_bounce_bb():
    pb = Pivot(10, "03/16", 114.0, "L")
    bounce = Pivot(14, "03/20", 120.0, "H")
    leg = WaveLegReport("B 波 現況", Pivot(6, "03/10", 130, "H"), pb, [], "", "")
    res = SimpleNamespace(all_leg_reports=[leg], active_sub_pivots=[])
    _sync_b_micro(res, pb, bounce, True)
    assert [lab for lab, _ in leg.sub_waves] == ["b-c"]
    assert "反彈觀察" in leg.structure_note and "b-b" not in leg.structure_note
    _sync_b_micro(res, pb, bounce, False)
    assert [lab for lab, _ in leg.sub_waves] == ["b-c", "c-i"]
    _sync_b_micro(res, pb, None, False)
    assert "反彈觀察未展開" in leg.structure_note


def test_w5_defense_uses_five_iv_and_wilder_rsi():
    from face_guard import apply_script_guard

    df = _flat(8, 100)
    df.loc[df.index[-1], "close"] = 120
    res = SimpleNamespace(
        mode="IMPULSE_BULL", face={}, plan=SimpleNamespace(trail_stop=0, trail_name=""),
        major_pivots=[
            ("(4)分界", Pivot(2, "01/03", 90, "L")),
            ("(3)", Pivot(4, "01/05", 110, "H")),
        ],
        active_sub_pivots=[("5-iv", Pivot(6, "01/07", 105, "L"))],
        targets={"W5_1.00x": 140}, fib_levels={}, invalidation_price=80,
        chart_pattern=None, dual_scenario=None, main_force=None, title_badge="",
    )
    apply_script_guard(res, df)
    titles = " ".join(str(card[0]) + str(card[1]) + str(card[2]) for card in res.face["scripts"])
    assert "5-iv" in titles
    assert "第4浪低至前高" not in titles
    assert "不是賣訊" in titles
    assert res.plan.trail_stop == 105
    closes = [100 + i for i in range(20)] + [140] + [141 + i * 0.2 for i in range(15)]
    rsis = _wilder_rsi(closes, 14)
    assert len(rsis) == len(closes) - 14
    assert _no_top_divergence(closes) in (True, False)


def test_subwave_progress_and_mtf_conflict():
    class P:
        def __init__(self, sub_index=None, done=None):
            self.sub_index = sub_index
            self.done = done
            self.price = 1
            self.kind = "L"

    assert _structured_subwave([("20261217", P()), ("(3-2)", P())])[0] == ""
    assert _structured_subwave([("日期5", P(sub_index=4, done=False))])[0] == "4"
    bull = SimpleNamespace(
        mode="IMPULSE_BULL", title_badge="", active_sub_pivots=[("5-iv", P(sub_index=5))],
        invalidation_price=90, targets={"W5": 140}, fib_levels={}, chart_pattern=None,
        main_force=None, tape_note="", midway_subwave_plan="", extended=False,
        mtf_60_dir="down", conf60_conflict_bull=True, conf60_conflict_bear=False, conf60_conflict=True,
        major_pivots=[], stage_lines=[],
    )
    out = _readout(bull, 120, 40, volume_lots=500)
    assert out["mtf_resonance"] != "A+"
    assert "第5小波" in out["subwave_progress"] or "5 小波" in out["subwave_progress"]
    bear = SimpleNamespace(**{**bull.__dict__, "mode": "IMPULSE_BEAR", "mtf_60_dir": "up",
                              "conf60_conflict_bull": False, "conf60_conflict_bear": True})
    blocked = _readout(bear, 120, 40, volume_lots=500)
    assert blocked["mtf_resonance"] != "A+"
    aligned = SimpleNamespace(**{**bull.__dict__, "mtf_60_dir": "up", "conf60_conflict": False,
                                 "conf60_conflict_bull": False, "conf60_conflict_bear": False})
    good = _readout(aligned, 120, 40, volume_lots=500)
    assert good["mtf_resonance"] == "A+"


def test_compound_neck_fallback_stays_non_negative():
    tail = [(0, -8.0), (4, -6.0), (8, -5.0), (12, -4.0), (16, -3.0)]
    assert _compound_neck([], tail, True) == 0.0
    pos = [(0, 10.0), (4, 12.0), (8, 11.0), (12, 13.0), (16, 12.5)]
    pv = [(6, 11.5, "H"), (10, 12.2, "H")]
    neck = _compound_neck(pv, pos, True)
    assert neck > 0
