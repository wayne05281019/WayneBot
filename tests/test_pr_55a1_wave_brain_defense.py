# -*- coding: utf-8 -*-
"""PR 5.5A-1：波浪大腦黃培碩硬閘、單向優先階層、目標校準、兩層動態防守與雙軌觀察。

模組整支匯入、測試內才取函式：在舊 main 上每一條都會各自失敗，不會只有一條收集錯誤。
"""
from __future__ import annotations

import sqlite3
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import chart_payload_v2 as cpv2
import elliott_wave_engine as ew
import single_verdict as sv
import structure_readout as sr

DB = Path("data/wayne_market.db")


def _dates(n: int, start: str = "2025-06-02") -> list:
    return [d.strftime("%Y%m%d") for d in pd.bdate_range(start, periods=n)]


def _path_frame(knots, n: int = 400, surge=None) -> pd.DataFrame:
    px = np.interp(np.arange(n), [k for k, _ in knots], [v for _, v in knots])
    vol = np.full(n, 1000.0)
    if surge:
        vol[surge[0]:surge[1]] = 3000.0
    return pd.DataFrame({
        "date": _dates(n), "open": px, "high": px * 1.01, "low": px * 0.99, "close": px, "volume": vol,
    })


def _old_w0_live_w4() -> pd.DataFrame:
    # (0) 在近 95 根之外；(2)(3)(4) 都在近窗，(4) 回測 W3 約兩成、未碰 W1 頂。
    return _path_frame(
        [(0, 110), (150, 130), (200, 100), (280, 170), (320, 115), (385, 190), (392, 176), (399, 181)],
        surge=(340, 386),
    )


# ── 黃培碩硬閘：有效重疊 ──────────────────────────────────────────


@pytest.mark.smoke
def test_overlap_tolerance_index_3pct_stock_10pct():
    assert ew.overlap_tolerance(True) == pytest.approx(0.03)
    assert ew.overlap_tolerance(False) == pytest.approx(0.10)
    kw = dict(last_close=105.0, p0=(0, 50.0), p2=(20, 60.0), w4=(40, 96.0))
    assert ew.effective_overlap_ok(100.0, 96.0, is_index=False, **kw) is True
    assert ew.effective_overlap_ok(100.0, 96.0, is_index=True, **kw) is False
    assert ew.effective_overlap_ok(100.0, 97.5, is_index=True, last_close=105.0, p0=(0, 50.0), p2=(20, 60.0), w4=(40, 97.5)) is True
    assert ew.effective_overlap_ok(100.0, 88.0, is_index=False, last_close=105.0, p0=(0, 50.0), p2=(20, 60.0), w4=(40, 88.0)) is False


@pytest.mark.smoke
def test_overlap_rejected_when_slope_flattens_or_rail_breaks_or_close_under_w1():
    assert ew.effective_overlap_ok(100.0, 101.0, last_close=99.0, is_index=False) is True
    assert ew.effective_overlap_ok(100.0, 95.0, last_close=99.0, is_index=False, p0=(0, 50.0), p2=(20, 80.0), w4=(40, 95.0)) is False
    # 0-2 軌每根 +1.5；2-4 軌每根 +0.3 明顯變緩。
    assert ew.effective_overlap_ok(100.0, 95.0, last_close=105.0, is_index=False, p0=(0, 50.0), p2=(20, 80.0), w4=(70, 95.0)) is False
    # 斜率夠但落在 0-2 軌延伸線下。
    assert ew.effective_overlap_ok(100.0, 95.0, last_close=105.0, is_index=False, p0=(0, 50.0), p2=(20, 80.0), w4=(30, 94.0)) is False
    assert ew.effective_overlap_ok(100.0, 95.0, last_close=105.0, is_index=False) is False


@pytest.mark.smoke
def test_try_bull_impulse_tolerates_stock_overlap_but_not_index():
    # (4) 低約 160.4 刺穿 (1) 頂 171.7 約 6.6%：個股 10% 內、指數 3% 外；仍在 0-2 軌延伸線上。
    knots = [(0, 110), (150, 130), (200, 100), (280, 170), (320, 125), (385, 230), (392, 162), (399, 175)]
    frame = ew._normalize_ohlcv(_path_frame(knots, surge=(340, 386)))
    pivs = ew.collapse_composite_corrections(ew.extract_adaptive_zigzag(frame, pct_thresh=0.12, atr_mult=1.2))
    w0 = next(p for p in pivs if p.kind == "L" and abs(p.idx - 200) <= 3)
    seq = [p for p in pivs if p.idx >= w0.idx]
    prior = [p for p in pivs if p.idx < w0.idx]
    stock = ew._try_bull_impulse(frame, seq, "9999", "T", prior=prior)
    assert stock is not None and stock.mode == "IMPULSE_BULL"
    assert "overlap_tolerated" in stock.wave_rule_tags
    assert stock.invalidation_price < 171.7
    token = ew._index_px.set(True)
    try:
        assert ew._try_bull_impulse(frame, seq, "TWII", "T", prior=prior) is None
    finally:
        ew._index_px.reset(token)


# ── 鐵律二衍生結構 ─────────────────────────────────────────────


@pytest.mark.smoke
def test_two_long_one_short_and_big_mid_small_tags():
    assert ew.impulse_leg_tag(100.0, 60.0, 120.0) == "two_long_one_short_ext"
    assert ew.impulse_leg_tag(100.0, 60.0, w5_pierced=True) == "two_long_one_short_ext"
    assert ew.impulse_leg_tag(100.0, 60.0, 50.0) == "big_mid_small"
    assert ew.impulse_leg_tag(100.0, 60.0) == "big_mid_small"
    assert ew.impulse_leg_tag(100.0, 130.0, 40.0) is None


@pytest.mark.smoke
def test_big_mid_small_caps_w5_under_w3():
    rows = ew._w5_targets(150.0, 100.0, 160.0, 50.0, 30.0, bull=True)
    assert rows and all(px <= 150.0 + 30.0 for _, px, _, _ in rows)


@pytest.mark.smoke
def test_w5_cap_keeps_100x_key_when_w3_collapses_both():
    """W1>W3 且 0.618×W1 已達 W3 封頂：多空都必須留下 W5_1.00x，且不得越過 W3。"""
    bull = ew._w5_targets(150.0, 100.0, 160.0, 50.0, 30.0, bull=True)
    assert "W5_1.00x" in {k for k, *_ in bull}
    assert all(px <= 150.0 + 30.0 for _, px, _, _ in bull)
    bear = ew._w5_targets(50.0, 80.0, 40.0, 30.0, 15.0, bull=False)
    by_d = {k: v for k, v, *_ in bear}
    assert by_d["W5_1.00x"] == 35.0
    assert all(px >= 50.0 - 15.0 for _, px, _, _ in bear)


@pytest.mark.smoke
def test_seven_segments_pending_then_invalidated():
    pts = [(0, 100.0), (5, 120.0), (8, 110.0), (14, 140.0), (17, 130.0), (22, 160.0), (25, 150.0), (30, 180.0)]
    assert ew.seven_segment_tag(pts, last_idx=32, last_close=172.0) == "wave_7_pending_9"
    # 跌破 L4-L6 上升軌延伸：(17,130)→(25,150) 每根 +2.5，idx 32 軌值 167.5。
    assert ew.seven_segment_tag(pts, last_idx=32, last_close=166.0) == "wave_9_invalidated"
    # H7 之後整理 11 根，超過 H5→L6 的 3 根兩倍。
    assert ew.seven_segment_tag(pts, last_idx=41, last_close=200.0) == "wave_9_invalidated"
    assert ew.seven_segment_tag(pts[:7], last_idx=32, last_close=172.0) is None


@pytest.mark.smoke
def test_bear_five_needs_all_three_stop_lines():
    pts = [(0, 100.0), (2, 90.0), (4, 95.0), (6, 85.0), (8, 88.0), (10, 80.0)]
    # 沒站回 L1 90。
    assert ew.bear_five_stop_unconfirmed(pts, last_idx=12, last_close=86.0, rebound_high=88.0) == "bear_15m_unconfirmed_085"
    # 站回 L1、越過下降軌，但反彈高 86.5 未達 H4→L5 跌段 0.85（86.8）。
    assert ew.bear_five_stop_unconfirmed(pts, last_idx=12, last_close=90.5, rebound_high=86.5) == "bear_15m_unconfirmed_085"
    assert ew.bear_five_stop_unconfirmed(pts, last_idx=12, last_close=90.5, rebound_high=91.0) is None
    # 緩降軌 H2 99→H4 98 在 idx 12 軌值 97，收盤 95 壓在軌下。
    flat = [(0, 100.0), (2, 90.0), (4, 99.0), (6, 85.0), (8, 98.0), (10, 80.0)]
    assert ew.bear_five_stop_unconfirmed(flat, last_idx=12, last_close=95.0, rebound_high=96.0) == "bear_15m_unconfirmed_085"
    assert ew.bear_five_stop_unconfirmed(pts[:5], last_idx=12, last_close=86.0, rebound_high=88.0) is None


# ── 創高回測不落 FALLBACK ─────────────────────────────────────


@pytest.mark.smoke
def test_old_w0_live_wave4_is_impulse_not_fallback_box():
    res = ew._analyze_core(ew._normalize_ohlcv(_old_w0_live_w4()), "9999", "T")
    assert res.mode == "IMPULSE_BULL"
    labels = [lab for lab, _ in res.major_pivots]
    assert labels[0].startswith("(0)") and labels[-1].startswith("(4)")
    p1 = next(p for lab, p in res.major_pivots if lab.startswith("(1)"))
    p4 = next(p for lab, p in res.major_pivots if lab.startswith("(4)"))
    assert p4.price > p1.price


@pytest.mark.smoke
def test_wave4_search_still_refuses_deep_retrace_and_chop():
    deep = _path_frame(
        [(0, 110), (150, 130), (200, 100), (280, 170), (320, 115), (385, 190), (392, 140), (399, 142)],
        surge=(340, 386),
    )
    assert ew._analyze_core(ew._normalize_ohlcv(deep), "9999", "T").mode != "IMPULSE_BULL"
    rng = np.random.default_rng(7)
    chop = 100 + np.cumsum(rng.normal(0, 0.2, 400))
    frame = pd.DataFrame({"date": _dates(400), "open": chop, "high": chop + 0.5, "low": chop - 0.5, "close": chop, "volume": 1000.0})
    assert ew._analyze_core(ew._normalize_ohlcv(frame), "9999", "T").mode not in ("IMPULSE_BULL", "IMPULSE_BEAR")


# ── 單向優先階層 ─────────────────────────────────────────────


def _trend(last=None, n: int = 260) -> pd.DataFrame:
    px = np.linspace(100, 200, n)
    if last is not None:
        px[-1] = last
    return pd.DataFrame({"date": _dates(n), "open": px, "high": px * 1.01, "low": px * 0.99, "close": px, "volume": 1000.0})


@pytest.mark.smoke
def test_near_year_high_bull_needs_gap_and_ma_stack():
    assert sv.near_year_high_bull(_trend(last=197.0)) is True
    assert sv.near_year_high_bull(_trend(last=165.0)) is False
    falling = _trend().iloc[::-1].reset_index(drop=True)
    assert sv.near_year_high_bull(falling) is False


@pytest.mark.smoke
def test_bottom_abc_at_year_high_hands_over_to_wave_or_box():
    raw = {"primary_code": "BOTTOM_ABC_BOUNCE", "direction": "bull", "layer": "abc_candidate", "role": "UNSET"}
    box = sv._no_bottom_at_high(raw, type("R", (), {"mode": "FALLBACK_FIB_BOX", "major_pivots": []})(), {}, "BOX_DISTRIBUTION")
    assert box["primary_code"] == "BOX_RANGE" and box["layer"] == "nonwave" and box["near_high_guard"]
    piv = ew.Pivot(1, "01/01", 1.0, "L")
    wave = sv._no_bottom_at_high(raw, type("R", (), {"mode": "IMPULSE_BULL", "major_pivots": [("(4)測底", piv)]})(), {}, "TREND_DRIFT")
    assert wave["primary_code"] == "IMPULSE_BULL" and wave["layer"] == "wave" and wave["direction"] == "bull"


@pytest.mark.smoke
def test_extension_leg_counts_as_gated_wave_role():
    piv = ew.Pivot(1, "01/01", 1.0, "L")
    ext = type("R", (), {"mode": "IMPULSE_BULL", "major_pivots": [("(3-1)", piv), ("(3-2)", piv)], "structure_role": ""})()
    assert sv._role(ext) == "CONFIRMED"
    bare = type("R", (), {"mode": "IMPULSE_BULL", "major_pivots": [("(3)", piv)], "structure_role": ""})()
    assert sv._role(bare) == "CANDIDATE"


@pytest.mark.smoke
def test_underlying_wave_only_for_gated_modes():
    res = type("R", (), {"mode": "MAJOR_WAVE2_PULLBACK", "title_badge": "五浪完成・大浪(1)→(2)回測觀察", "wave_rule_tags": ["big_mid_small"]})()
    got = sv.underlying_wave(res)
    assert got == {"underlying_wave_mode": "MAJOR_WAVE2_PULLBACK", "underlying_wave_label": "五浪完成・大浪(1)→(2)回測觀察", "wave_rule_tags": ["big_mid_small"]}
    assert sv.underlying_wave(type("R", (), {"mode": "FALLBACK_FIB_BOX"})())["underlying_wave_mode"] is None


# ── 日／分 K 共振不再回空值 ─────────────────────────────────────


@pytest.mark.smoke
def test_subwave_segments_fill_mtf_status():
    base = dict(bars_present=True, nonwave="BOX_RANGE")
    assert sv.mtf_decision("both", "up", subwave_segs=5, **base) == {
        "mtf_resonance": "subwave_consolidating", "mtf_reason": "neutral_both", "mtf_label_zh": "細微整理中",
    }
    assert sv.mtf_decision(None, "flat", subwave_segs=3, **base)["mtf_label_zh"] == "細微整理中"
    pending = sv.mtf_decision("bull", "up", match_status="open", launch_allowed=False, subwave_segs=9, **base)
    assert pending["mtf_resonance"] == "subwave_pending" and pending["mtf_label_zh"] == "細微待確認"
    disp = sv.mtf_decision(None, "flat", bars_present=True, nonwave="DISPOSITION_RANGE", subwave_segs=40)
    assert disp["mtf_resonance"] == "subwave_disposition_watch" and disp["mtf_label_zh"] == "處置降級觀望"


@pytest.mark.smoke
def test_subwave_fill_keeps_missing_frozen_and_short_cases():
    assert sv.mtf_decision("both", "up", bars_present=True, nonwave="BOX_RANGE", subwave_segs=2)["mtf_resonance"] is None
    assert sv.mtf_decision("both", "up", bars_present=True, nonwave="BOX_RANGE")["mtf_resonance"] is None
    assert sv.mtf_decision("both", "up", bars_present=False, nonwave="BOX_RANGE", subwave_segs=9)["mtf_resonance"] == "unavailable"
    frozen = sv.mtf_decision(None, "flat", bars_present=True, nonwave="LIQUIDITY_FROZEN", subwave_segs=9)
    assert frozen == {"mtf_resonance": "unavailable", "mtf_reason": "liquidity_frozen"}
    warn = sv.subwave_state({"mtf_resonance": None, "mtf_reason": "parabolic_exhaust_warn"}, subwave_segs=9)
    assert warn["mtf_resonance"] is None


# ── 目標倒置根治 ─────────────────────────────────────────────


def _row(px: float, status: str = "open") -> dict:
    return {"target_px": px, "linear_target": px, "log_target": None, "ratio": 1.0, "method_family": "w5_equal", "rr_ratio": None, "status": status}


@pytest.mark.smoke
def test_bull_target1_never_below_confirm():
    rows, flags = sr._sanitize_targets(
        [_row(842.0), _row(974.0), _row(1070.0)], close=807.0, side="bull", invalidation=754.0, market="TWSE",
        confirm_px=855.0, leg_span=346.0,
    )
    assert [r["target_px"] for r in rows] == [974.0, 1070.0]
    assert "target_recalibrated_to_confirm" in flags


@pytest.mark.smoke
def test_single_survivor_is_refilled_from_confirm_extension():
    rows, _ = sr._sanitize_targets(
        [_row(1780.0), _row(1965.0)], close=1590.0, side="bull", invalidation=1410.0, market="TWSE",
        confirm_px=1890.0, leg_span=405.0,
    )
    px = [r["target_px"] for r in rows]
    assert px[0] >= 1890.0 and px[1] > px[0]
    assert rows[-1]["method_family"] == "confirm_extension" and rows[-1]["rr_ratio"] > 0


@pytest.mark.smoke
def test_bear_target1_never_above_confirm_and_no_confirm_keeps_old_behavior():
    rows, _ = sr._sanitize_targets(
        [_row(95.0), _row(80.0)], close=100.0, side="bear", invalidation=110.0, market="TWSE",
        confirm_px=90.0, leg_span=20.0,
    )
    px = [r["target_px"] for r in rows]
    assert px[0] <= 90.0 and px[1] < px[0] and 95.0 not in px
    same, flags = sr._sanitize_targets([_row(842.0), _row(974.0)], close=807.0, side="bull", invalidation=754.0, market="TWSE")
    assert [r["target_px"] for r in same] == [842.0, 974.0] and "target_recalibrated_to_confirm" not in flags


# ── 兩層動態防守 ─────────────────────────────────────────────


def _pullback_frame(close: float = 807.0) -> pd.DataFrame:
    lows = [700.0] * 30 + [760, 770, 780, 790, 800, 810, 820, 830, 840, 845, 850, 803, 785, 790]
    n = len(lows)
    low = np.array(lows, dtype=float)
    high = low + 20
    cl = low + 10
    cl[-1] = close
    return pd.DataFrame({"date": _dates(n), "open": cl, "high": high, "low": low, "close": cl, "volume": 1000.0})


@pytest.mark.smoke
def test_short_defense_picks_near_pivot_when_far():
    frame = _pullback_frame()
    got = sr.short_structure_defense(frame, defense=723.0, invalidation=712.0, bull=True, market="TWSE")
    assert got["short_defense_px"] == 785.0 and got["short_defense_source"] == "near_pivot_low"
    assert got["short_defense_date"] == frame["date"].iloc[-2]
    assert (807.0 - got["short_defense_px"]) / 807.0 < 0.03


@pytest.mark.smoke
def test_short_defense_keeps_structure_when_near_frozen_disposition_or_no_pivot():
    frame = _pullback_frame()
    near = sr.short_structure_defense(frame, defense=785.0, invalidation=754.0, bull=True, market="TWSE")
    assert near["short_defense_px"] == 785.0 and near["short_defense_source"] == "structure_defense"
    for kw in ({"frozen": True}, {"primary_code": "DISPOSITION_RANGE"}, {"primary_code": "LIQUIDITY_FROZEN"}):
        held = sr.short_structure_defense(frame, defense=723.0, invalidation=712.0, bull=True, market="TWSE", **kw)
        assert held["short_defense_px"] == 723.0
    # 近端唯一樞紐 785 已低於失效線時不得取用。
    none = sr.short_structure_defense(frame, defense=723.0, invalidation=786.0, bull=True, market="TWSE")
    assert none["short_defense_px"] == 723.0 and none["short_defense_source"] == "no_near_structure"


@pytest.mark.smoke
def test_short_defense_bear_mirror_takes_near_rebound_high():
    frame = _pullback_frame()
    flip = frame.copy()
    flip["high"], flip["low"] = 2000 - frame["low"], 2000 - frame["high"]
    flip["close"] = flip["open"] = 2000 - frame["close"]
    got = sr.short_structure_defense(flip, defense=1290.0, invalidation=1300.0, bull=False, market="TWSE")
    assert got["short_defense_px"] == 1215.0 and got["short_defense_source"] == "near_pivot_high"


# ── 雙視角＋日線骨架 ─────────────────────────────────────────


def _views(levels: dict, verdict: dict | None = None, **kw):
    base = {"defense_px": 785.0, "invalidation_px": 754.0, "confirm_px": 855.0, "targets": []}
    base.update(levels)
    return cpv2.build_dual_views(
        levels=base, verdict=verdict or {"direction": "bull", "primary_code": "IMPULSE_BULL"},
        observations={}, close=807.0, market="TWSE", launch_ok=False,
        disposition=kw.get("disposition", False), frozen=kw.get("frozen", False),
    )


@pytest.mark.smoke
def test_holding_view_two_layer_defense_and_watch_zone():
    holding, watching = _views({
        "short_defense_px": 785.0, "short_defense_source": "near_pivot_low",
        "short_defense_date": "20261223", "short_defense_body_px": 813.0,
    })
    assert holding["short_defense_px"] == 785.0 and holding["short_defense_pct"] == -2.73
    assert holding["invalidation_px"] == holding["swing_invalidation_px"] == 754.0
    assert holding["invalidation_pct"] == -6.57
    zone = watching["pullback_watch_zone"]
    assert zone["zone_low"] == 785.0 and zone["zone_high"] == 807.0 and zone["defense_px"] == 754.0
    assert "近端回測低點支撐區" in zone["basis_zh"]


@pytest.mark.smoke
def test_watch_zone_none_for_bear_chase_disposition():
    lv = {"short_defense_px": 785.0, "short_defense_date": "20261223", "short_defense_body_px": 813.0}
    assert _views(lv, {"direction": "bear", "primary_code": "V_TOP"})[1]["pullback_watch_zone"] is None
    assert _views(lv, {"direction": "bull", "primary_code": "PARABOLIC_RUN"})[1]["pullback_watch_zone"] is None
    hard = {"direction": "bull", "primary_code": "IMPULSE_BULL", "quant_downgrade_flags": ["climax_vol_3x"]}
    assert _views(lv, hard)[1]["pullback_watch_zone"] is None
    assert _views(lv, disposition=True)[1]["pullback_watch_zone"] is None
    assert _views(lv, frozen=True)[0]["trim_reference"] is None


@pytest.mark.smoke
def test_trim_reference_splits_impulse_and_range():
    impulse = cpv2._trim_reference("IMPULSE_BULL", None, {"subwave_15m_trim_hint": True}, {}, 100.0)
    assert impulse["kind"] == "impulse" and impulse["non_signal"] is True
    rng = cpv2._trim_reference("BOX_RANGE", None, {}, {"confirm_px": 110.0, "defense_px": 90.0}, 104.0)
    assert rng["kind"] == "range"
    assert cpv2._trim_reference("BOX_RANGE", None, {}, {"confirm_px": 110.0, "defense_px": 90.0}, 95.0) is None


@pytest.mark.smoke
def test_wave_label_only_compliant_counts():
    assert cpv2._wave_label("(0)起漲") == ("0", None)
    assert cpv2._wave_label("(4)測底") == ("4", None)
    assert cpv2._wave_label("(5)=大浪(1)") == ("5", None)
    assert cpv2._wave_label("(3-2)") == ("3", "3-2")
    assert cpv2._wave_label("空(3)") == ("3", None)
    assert cpv2._wave_label("B") == ("b", None)
    assert cpv2._wave_label("修3") == ("", None)
    assert cpv2._wave_label("修(0)") == ("", None)


@pytest.mark.smoke
def test_daily_wave_pivots_only_for_gated_modes():
    frame = _old_w0_live_w4()
    res = ew._analyze_core(ew._normalize_ohlcv(frame), "9999", "T")
    pts = cpv2.daily_wave_pivots(res, frame, "TWSE")
    assert [p["label"] for p in pts] == ["0", "1", "2", "3", "4"]
    assert [p["kind"] for p in pts] == ["L", "H", "L", "H", "L"]
    assert all(len(p["date"]) == 8 for p in pts)
    box = type("R", (), {"mode": "FALLBACK_FIB_BOX", "major_pivots": res.major_pivots, "is_reference": True})()
    box_pts = cpv2.daily_wave_pivots(box, frame, "TWSE")
    assert [p["label"] for p in box_pts] == ["0", "1", "2", "3", "4"]
    assert all(p.get("is_reference") is True for p in box_pts)


def _write_db(path: Path, symbol: str, frame: pd.DataFrame) -> None:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE daily_quotes (stock_id TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, stock_name TEXT, market TEXT)")
    for row in frame.itertuples(index=False):
        con.execute("INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?)", (symbol, row.date, row.open, row.high, row.low, row.close, row.volume, symbol, "TWSE"))
    con.commit()
    con.close()


@pytest.mark.smoke
def test_payload_exposes_wave_contract(tmp_path):
    frame = _old_w0_live_w4()
    db = tmp_path / "wave.db"
    _write_db(db, "9999", frame)
    payload = cpv2.build_chart_payload_v2("9999", str(frame["date"].iloc[-1]), db_path=str(db))
    assert set(payload["wave_meta"]) == {"underlying_wave_mode", "underlying_wave_label", "wave_rule_tags"}
    assert payload["wave_meta"]["underlying_wave_mode"] == "IMPULSE_BULL"
    assert payload["verdict"]["underlying_wave_mode"] == "IMPULSE_BULL"
    assert [p["label"] for p in payload["daily_wave_pivots"]] == ["0", "1", "2", "3", "4"]
    assert "short_defense_px" in payload["levels"] and "mtf_label_zh" in payload["verdict"]
    targets = [t["target_px"] for t in payload["levels"]["targets"] if t.get("status") != "reached"]
    conf = payload["levels"]["confirm_px"]
    if targets and conf is not None and conf > payload["levels"]["entry_ref_px"]:
        assert targets[0] >= conf


# ── 真庫抽查（as_of 缺列就跳過，不拿別日湊）─────────────────────


_BAR_TABLES = (("daily_quotes", "stock_id"), ("emerging_quotes", "stock_id"), ("index_daily", "symbol"))


@lru_cache(maxsize=None)
def _live(symbol: str, as_of: str):
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        hit = any(
            con.execute(f"SELECT 1 FROM {table} WHERE {col}=? AND date=?", (symbol, as_of)).fetchone()
            for table, col in _BAR_TABLES
            if table in have
        )
    finally:
        con.close()
    if not hit:
        pytest.skip(f"{symbol} 缺 {as_of} 官方柱")
    return cpv2.build_chart_payload_v2(symbol, as_of, db_path=str(DB))


@pytest.mark.production_db
def test_live_2395_new_high_pullback_is_wave4_with_two_layer_defense():
    p = _live("2395", "20261224")
    v, lv = p["verdict"], p["levels"]
    assert v["primary_code"] != "BOTTOM_ABC_BOUNCE"
    assert v["primary_code"] == "IMPULSE_BULL" and v["direction"] == "bull"
    assert [x["label"] for x in p["daily_wave_pivots"]] == ["0", "1", "2", "3", "4"]
    open_t = [t["target_px"] for t in lv["targets"] if t.get("status") != "reached"]
    assert open_t and open_t[0] >= lv["confirm_px"]
    assert 785.0 <= p["holding_view"]["short_defense_px"] <= 790.0
    assert p["holding_view"]["short_defense_pct"] > -4.0
    assert p["holding_view"]["invalidation_px"] < p["holding_view"]["short_defense_px"]
    zone = p["watching_view"]["pullback_watch_zone"]
    assert zone is not None and zone["zone_low"] <= zone["zone_high"] <= lv["entry_ref_px"]
    assert v["mtf_resonance"] is not None


@pytest.mark.production_db
def test_live_2345_target_not_inverted():
    lv = _live("2345", "20261224")["levels"]
    open_t = [t["target_px"] for t in lv["targets"] if t.get("status") != "reached"]
    assert lv["confirm_px"] is not None and open_t[0] >= lv["confirm_px"] and open_t[1] > open_t[0]


@pytest.mark.production_db
def test_live_3558_parabolic_keeps_underlying_impulse():
    p = _live("3558", "20261224")
    assert p["verdict"]["primary_code"] == "PARABOLIC_RUN"
    assert p["verdict"]["launch_allowed"] is False
    assert p["wave_meta"]["underlying_wave_mode"] == "IMPULSE_BULL"
    assert p["daily_wave_pivots"] and p["watching_view"]["pullback_watch_zone"] is None


@pytest.mark.production_db
def test_live_7717_disposition_keeps_major_wave2_and_status():
    p = _live("7717", "20261224")
    assert p["verdict"]["primary_code"] == "DISPOSITION_RANGE"
    assert p["meta"]["subwave_tf"] != "15m"
    assert p["wave_meta"]["underlying_wave_mode"] == "MAJOR_WAVE2_PULLBACK"
    assert p["verdict"]["mtf_resonance"] == "subwave_disposition_watch"
    assert p["holding_view"]["short_defense_px"] == p["levels"]["defense_px"]
    assert p["watching_view"]["pullback_watch_zone"] is None


@pytest.mark.production_db
@pytest.mark.parametrize("symbol,as_of", [("1260", "20261218"), ("1260", "20261224")])
def test_live_1260_frozen_contract_untouched(symbol, as_of):
    p = _live(symbol, as_of)
    assert p["verdict"]["primary_code"] == "LIQUIDITY_FROZEN"
    assert p["levels"]["targets"] == [] and p["daily_wave_pivots"] == []
    assert p["verdict"]["mtf_resonance"] == "unavailable"
    assert p["holding_view"]["short_defense_px"] == p["levels"]["defense_px"]


@pytest.mark.production_db
def test_live_8046_disposition_defense_not_reshaped():
    p = _live("8046", "20261218")
    assert p["verdict"]["primary_code"] == "DISPOSITION_RANGE"
    assert p["holding_view"]["short_defense_px"] == p["levels"]["defense_px"] == 420.0
