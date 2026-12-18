# -*- coding: utf-8 -*-
"""Phase 2B 無頭引擎。合成 K 棒，不讀庫、不畫圖。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from chart_patterns import SHADOW_PATTERNS, _spring_break, scan_patterns_v1
from elliott_wave_engine import _b_volume_spring, _b_volume_upthrust, _bull_done_abc, _downward_corrective_abc
from fib_projection_engine import confluence_clusters, conservative_rr, measured_targets
from headless_core import (
    align_levels,
    atr_pct,
    c_follow_state,
    classify_nonwave,
    leg_kinetics,
    projection_pack,
    scale_tier,
    split_subwaves,
    thumbnail_def,
)


def _bars(n, close, volume=1000, spread=1.0, low_at=None, high_at=None):
    rows = []
    for i in range(n):
        c = float(close[i] if isinstance(close, (list, tuple, np.ndarray)) else close)
        lo = c - spread
        hi = c + spread
        if low_at and i in low_at:
            lo = low_at[i]
        if high_at and i in high_at:
            hi = high_at[i]
        rows.append({"date": f"2026-01-{(i % 27) + 1:02d}", "open": c, "high": max(hi, c), "low": min(lo, c), "close": c, "volume": volume})
    return pd.DataFrame(rows)


def _spring_frame(poke_low, n=45):
    rows = []
    poke_i = n - 5
    for i in range(n):
        c, lo, hi, vol = 101.0, 100.0, 102.0, 1000.0
        if i == poke_i:
            c, lo, hi, vol = 100.4, poke_low, 101.0, 400.0
        if i >= n - 2:
            c, lo, hi = 101.0, 100.4, 102.0
        rows.append({"date": f"202601{(i % 27) + 1:02d}", "open": c, "high": hi, "low": lo, "close": c, "volume": vol})
    return pd.DataFrame(rows)


def test_bull_done_abc_and_downward_mirror():
    rows = []
    for i in range(36):
        c = 100 + i * 2
        rows.append({"date": f"202601{i+1:02d}", "open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1000})
    rows[20]["high"] = 160
    for i in range(21, 25):
        rows[i].update(high=130, low=120, close=122, volume=1000)
    for i in range(25, 28):
        rows[i].update(high=166, low=140, close=150, volume=400)
    for i in range(28, 36):
        rows[i].update(high=140, low=125, close=128, volume=800)
    abc = _bull_done_abc(pd.DataFrame(rows), 20)
    assert abc is not None and abc["B"]["upthrust"] is True
    assert all(v > 0 for v in abc["c_targets"].values())
    down_rows = []
    for i in range(40):
        down_rows.append({"date": f"202602{i+1:02d}", "open": 140, "high": 145, "low": 135, "close": 140, "volume": 1000})
    down_rows[8].update(high=180, close=170)
    down_rows[16].update(low=120, close=125, high=130)
    down_rows[22].update(high=150, close=148)
    down = _downward_corrective_abc(pd.DataFrame(down_rows))
    assert down is not None and down["kind"] == "CORRECTIVE_ABC_DOWN"
    assert down["c_target"] is None or down["c_target"] > 0
    assert down["retrace"] == round(down["retrace"], 4)


def test_upthrust_mirrors_spring_volume_rule():
    df = _bars(10, 100, volume=1000)
    df.loc[1:4, "volume"] = 1000
    df.loc[5:8, "volume"] = 500
    assert _b_volume_spring(df, 0, 4, 8, 100, 98) == "spring"
    assert _b_volume_upthrust(df, 0, 4, 8, 100, 102) == "upthrust"
    assert _b_volume_upthrust(df, 0, 4, 8, 100, 110) == "fail"


def test_broken_spring_two_stage_and_parallel_scan():
    watch = _spring_frame(97.2)
    hit = _spring_break(watch, bull=True)
    assert hit is not None and hit.code == "BROKEN_BOTTOM"
    assert hit.phase == "spring_confirmed" and hit.price_confirmed is True
    assert hit.vol_confirmed is True
    top = watch.rename(columns={})
    # 破頭翻：把高低對調成向下的刺破。
    flipped = watch.copy()
    flipped["high"] = 202 - watch["low"]
    flipped["low"] = 202 - watch["high"]
    flipped["open"] = 202 - watch["open"]
    flipped["close"] = 202 - watch["close"]
    top_hit = _spring_break(flipped, bull=False)
    assert top_hit is not None and top_hit.code == "BROKEN_TOP"
    assert top_hit.phase == "spring_confirmed"
    skipped = _spring_break(watch, bull=True, vol_reliable=False, disposition=True)
    assert skipped is not None and skipped.vol_confirmed == "skipped_disposition"
    assert _spring_break(watch, bull=True, emerging_lots=10) is None
    shallow = _spring_frame(96.4)
    miss = _spring_break(shallow, bull=True)
    assert miss is not None and miss.phase == "rejected"
    scanned = scan_patterns_v1(watch)
    assert scanned["primary"]["code"] not in SHADOW_PATTERNS
    assert len(scanned["alternatives"]) <= 2
    row = scanned["elim_rows"][0]
    for key in ("code", "direction", "role", "phase", "position_ok", "price_confirmed", "vol_confirmed", "defense_level", "invalidation_level", "target_1x", "reject_reasons"):
        assert key in row
    near = scan_patterns_v1(shallow)
    assert len(near["near_miss"]) <= 1
    rows = []
    for i in range(50):
        c, hi, vol = 100.0, 101.0, 1000.0
        if i == 30:
            c, hi, vol = 100.0, 112.0, 4000.0
        if i > 30:
            c = 96.0
            hi = 97.0
        rows.append({"date": f"202603{i+1:02d}", "open": c, "high": hi, "low": c - 0.4, "close": c, "volume": vol})
    from chart_patterns import _v_top
    vtop = _v_top(pd.DataFrame(rows))
    assert vtop is not None and vtop.code == "V_TOP" and vtop.confirmed is True


def test_fib_log_floor_confluence_and_rr():
    ext = measured_targets(100, 150, bull=True)
    assert ext["log_active"] is True and ext["log_target"]
    assert "2.000" not in ext["linear_target"]
    unlocked = measured_targets(100, 150, bull=True, unlocked=True)
    assert "2.000" in unlocked["linear_target"] and "3.618" not in unlocked["linear_target"]
    assert "3.618" in unlocked["hidden"]
    bear = measured_targets(100, 40, bull=False)
    assert all(v > 0 for v in {**bear["linear_target"], **bear["log_target"]}.values())
    marks = [
        {"price": 100, "family": "extension", "anchor": "A", "name": "等幅1"},
        {"price": 100.2, "family": "extension", "anchor": "A", "name": "等幅2"},
        {"price": 100.3, "family": "retrace", "anchor": "A", "name": "回撤"},
    ]
    clusters = confluence_clusters(marks, 100, atr14=1.0)
    multi = [c for c in clusters if c["multi"]]
    assert multi and "等幅1" in multi[0]["sources"] and "等幅2" not in multi[0]["sources"]
    assert conservative_rr(100, 99, 101, 95, bull=True) is None
    assert conservative_rr(100, 110, 112, 100, bull=True) is None
    rr = conservative_rr(100, 110, 112, 95, bull=True)
    assert rr == (110 - 100) / 5


def test_scale_hysteresis_and_nonwave_thumbnail():
    assert scale_tier(1.9, prev="low", hold_days=1) == "low"
    assert scale_tier(2.1, prev="low", hold_days=1) == "mid"
    assert scale_tier(1.9, prev="low", hold_days=5) == "mid"
    assert scale_tier(9.0, market="TWII") == "low"
    slow = leg_kinetics(100, 101, 10, 50, 100, role="W3")
    assert slow["flag"]
    assert c_follow_state(clean_five=False, volume_break=True, pullback_three_holds=True) == "反彈 C 波"
    assert c_follow_state(clean_five=True, volume_break=True, pullback_three_holds=True) == "新推動"
    assert split_subwaves(False, None, [{"kind": "L"}])["minute_note"] == "分K暫缺，僅日K單段"
    assert split_subwaves(True, None, [{"kind": "H"}, {"kind": "L"}])["minute_note"] is None
    levels = align_levels(2090, 1960, 1970, bull=True)
    assert levels["defense_level"] == 1970 and levels["invalidation_level"] == 1960
    short = _bars(10, 50)
    assert classify_nonwave(short) == "INSUFFICIENT_DATA"
    assert classify_nonwave(_bars(30, 50), disposition=True) == "DISPOSITION_RANGE"
    climb = [100 * (1.02 ** i) for i in range(25)]
    assert classify_nonwave(_bars(25, climb)) == "PARABOLIC_RUN"
    thumb = thumbnail_def(type("R", (), {"major_pivots": [], "targets": {}, "structure_role": "CANDIDATE", "stage_label": "第2浪"})(), None)
    assert thumb["sub_tf_source"] is None and thumb["minute_note"] == "分K暫缺，僅日K單段"


def test_projection_does_not_read_future_bars():
    base = _bars(60, [100 + i * 0.2 for i in range(60)])
    cut = base.iloc[:40].copy()
    base.loc[base.index[-5]:, "high"] = 9999
    base.loc[base.index[-5]:, "volume"] = 9_000_000
    early = projection_pack(cut, bull=True)
    again = projection_pack(base.iloc[:40].copy(), bull=True)
    assert early["extension"]["linear_target"] == again["extension"]["linear_target"]
    assert atr_pct(cut) == atr_pct(base.iloc[:40])
    assert all(v < 200 for v in early["extension"]["linear_target"].values())
