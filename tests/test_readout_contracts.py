# -*- coding: utf-8 -*-
"""速讀契約：防守順序、60 分共振標、刪去理由、流動性凍結。"""
from __future__ import annotations

from types import SimpleNamespace

import pandas as pd

from chart_patterns import scan_patterns_v1
from headless_core import align_levels, attach_headless, mtf_resonance_label, state_match


def _bars(n=50, close=100.0, volume=1000.0):
    rows = []
    for i in range(n):
        c = float(close)
        rows.append({
            "date": f"202601{(i % 27) + 1:02d}",
            "open": c,
            "high": c + 1.0,
            "low": c - 1.0,
            "close": c,
            "volume": volume,
        })
    return pd.DataFrame(rows)


def test_bull_invalidation_stays_at_or_below_defense():
    levels = align_levels(2090, 1960, 1970, bull=True)
    assert levels["invalidation_level"] <= levels["defense_level"]
    assert levels["defense_px"] == 1970
    assert levels["invalidation_px"] == 1960


def test_bear_defense_stays_at_or_below_invalidation():
    levels = align_levels(780, 820, 860, bull=False)
    assert levels["defense_level"] <= levels["invalidation_level"]
    assert levels["defense_px"] == 820
    assert levels["invalidation_px"] == 860
    dropped = align_levels(780, 600, 575, bull=False)
    assert dropped["defense_px"] is None
    assert dropped["invalidation_px"] is None


def test_mtf_labels_when_sixty_minute_bars_exist():
    assert mtf_resonance_label("bull", "up", bars_present=True) == "aligned"
    assert mtf_resonance_label("bull", "down", bars_present=True) == "conf60_conflict_bull"
    assert mtf_resonance_label("bear", "up", bars_present=True) == "conf60_conflict_bear"
    assert mtf_resonance_label("bear", "down", bars_present=True) == "aligned"
    assert mtf_resonance_label("bull", "flat", bars_present=True) == "aligned"
    assert mtf_resonance_label("bull", "up", bars_present=False) == "unavailable"
    assert mtf_resonance_label("both", "up", bars_present=True) is None
    assert mtf_resonance_label(None, "up", bars_present=True) is None
    assert mtf_resonance_label("bear", "down", bars_present=True, nonwave="LIQUIDITY_FROZEN") == "unavailable"


def _spring_frame(poke_low=97.2, n=45):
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


def test_every_elim_row_has_reject_reasons():
    scanned = scan_patterns_v1(_spring_frame())
    assert scanned["elim_rows"]
    primary = (scanned.get("primary") or {}).get("code")
    for row in scanned["elim_rows"]:
        assert row["reject_reasons"]
        assert all(isinstance(item, str) and item for item in row["reject_reasons"])
        if row["code"] != primary:
            assert "not_primary" in row["reject_reasons"] or "shadow_only" in row["reject_reasons"] or "position" in row["reject_reasons"]


def test_liquidity_frozen_locks_primary_and_clears_direction():
    df = _bars(40, close=30.8, volume=0.011)
    res = SimpleNamespace(
        mode="FALLBACK_VPA",
        direction="bear",
        invalidation_price=29.4,
        trailing_stop=29.4,
        stage_label="",
        major_pivots=[],
        targets={},
        structure_role="UNSET",
        mtf_60_dir="",
        bars60=[],
        prev_day_primary=None,
    )
    bars = [{"t": f"20261217{9 + i // 2:02d}{(i % 2) * 30:02d}", "o": 30.8, "h": 31.0, "l": 30.5, "c": 30.8, "v": 1} for i in range(40)]
    attach_headless(res, df, minute_bars=bars, market="EM", emerging_lots=0.011)
    assert res.nonwave_state == "LIQUIDITY_FROZEN"
    assert res.state_match["primary_code"] == "LIQUIDITY_FROZEN"
    assert res.state_match["direction"] is None
    assert res.mtf_resonance == "unavailable"
    assert res.mtf_reason == "liquidity_frozen"
    matched = state_match(res, df, {"primary": {"code": "V_TOP", "direction": "bear", "name": "V_TOP"}, "elim_rows": []}, "LIQUIDITY_FROZEN")
    assert matched["primary_code"] == "LIQUIDITY_FROZEN"
    assert matched["direction"] is None
