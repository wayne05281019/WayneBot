# -*- coding: utf-8 -*-
"""PR 4.5A-1：防守淨化、自然次一級分離、目標防飛、量化降權雙閘。全離線合成 K 棒，無代號特判。"""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import main_force_intent
from headless_core import quant_downgrade
from phase3_eval import launch_allowed, quant_launch_blocked
from single_verdict import resolve_single_verdict
from structure_readout import (
    _sanitize_targets,
    build_targets,
    confirm_stage,
    natural_secondary_split,
    reanchor_far_defense,
    separate_defense,
)
from wave_core_guard import _limit_pair, naked_k_classify

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD = ("structure_readout.py", "single_verdict.py", "headless_core.py", "phase3_eval.py")


def _bar(day, o, h, lo, c, v=2000.0):
    return {"date": f"2026{day:04d}", "open": o, "high": h, "low": lo, "close": c, "volume": v}


def _frame(bars):
    return pd.DataFrame(bars).reset_index(drop=True)


def _crash_with_rebounds():
    """自 500 一路崩到 300 附近，中途兩次反彈高 340、325（皆未被站回），末根收 301。"""
    bars = []
    px = 500.0
    day = 101
    for _ in range(20):
        bars.append(_bar(day, px, px + 3, px - 12, px - 10))
        px -= 10
        day += 1
    for c in (290.0, 300.0, 315.0, 335.0, 328.0, 312.0, 305.0, 300.0, 310.0, 320.0, 318.0, 309.0, 304.0):
        bars.append(_bar(day, c - 2, c + 5 if c in (335.0, 320.0) else c + 2, c - 4, c))
        day += 1
    bars.append(_bar(day, 304.0, 305.0, 301.0, 301.0))
    return _frame(bars)


def _flat(n=60, close=288.5):
    return _frame([_bar(101 + i, close, close + 1.5, close - 1.2, close, 4000.0) for i in range(n)])


# ── 戰場一：遠端防守重錨 ──────────────────────────────────────────


def test_far_bear_defense_reanchors_to_recent_unbroken_pivot():
    df = _crash_with_rebounds()
    close = float(df["close"].iloc[-1])
    d, inv, note = reanchor_far_defense(df, 726.0, 726.0, bull=False, market="TWSE", primary_code="IMPULSE_BEAR")
    assert note == "defense_reanchored_near_structure"
    assert close < d <= close * 1.30
    assert d in set(df["high"].astype(float).round(2))
    assert d <= inv
    assert (d / close - 1.0) < 0.30


def test_far_bear_defense_through_separate_defense_is_monotonic():
    df = _crash_with_rebounds()
    close = float(df["close"].iloc[-1])
    d, inv, _ = separate_defense(df, 726.0, 726.0, bull=False, market="TWSE", primary_code="IMPULSE_BEAR")
    assert close < d <= inv
    assert d != 726.0


def test_far_defense_without_near_structure_is_kept_and_labelled():
    df = _flat()
    d, inv, note = reanchor_far_defense(df, 350.5, 497.5, bull=False, market="TWSE", primary_code="V_TOP")
    assert (d, inv) == (350.5, 497.5)
    assert note == "defense_far_no_near_structure"


@pytest.mark.parametrize("code", ["LIQUIDITY_FROZEN", "GAP_EXHAUSTION", "EX_RIGHTS_RESET"])
def test_far_defense_reanchor_skips_regime_contracts(code):
    df = _crash_with_rebounds()
    assert reanchor_far_defense(df, 726.0, 726.0, bull=False, market="TWSE", primary_code=code) == (726.0, 726.0, None)


def test_disposition_within_reasonable_dist_keeps_anchor():
    df = _flat()
    close = float(df["close"].iloc[-1])
    defense, invalidation = 350.5, 497.5
    dist = (defense - close) / close
    assert 0 < dist < 0.40
    assert reanchor_far_defense(
        df, defense, invalidation, bull=False, market="TWSE", primary_code="DISPOSITION_RANGE",
    ) == (defense, invalidation, None)


def test_disposition_extreme_far_dist_reanchors():
    df = _crash_with_rebounds()
    close = float(df["close"].iloc[-1])
    dist = (726.0 - close) / close
    assert dist > 0.40
    d, inv, note = reanchor_far_defense(df, 726.0, 726.0, bull=False, market="TWSE", primary_code="DISPOSITION_RANGE")
    assert note == "defense_reanchored_near_structure"
    assert d != 726.0
    assert close < d <= close * 1.30


def test_far_bull_defense_reanchors_symmetrically():
    bars = []
    px = 100.0
    for i in range(20):
        bars.append(_bar(101 + i, px, px + 6, px - 1, px + 5))
        px += 5
    for c in (205.0, 195.0, 185.0, 192.0, 200.0, 198.0, 188.0, 194.0, 202.0, 206.0):
        bars.append(_bar(130 + len(bars), c + 1, c + 2, c - 3 if c in (185.0, 188.0) else c - 1, c))
    df = _frame(bars)
    close = float(df["close"].iloc[-1])
    d, inv, note = reanchor_far_defense(df, 120.0, 110.0, bull=True, market="TWSE", primary_code="IMPULSE_BULL")
    assert note == "defense_reanchored_near_structure"
    assert inv <= d < close
    assert (1.0 - d / close) <= 0.30


# ── 戰場一：空方確認價與上方止損分離 ──────────────────────────────


def test_bear_confirm_moves_below_close_when_neck_already_broken():
    df = _crash_with_rebounds()
    close = float(df["close"].iloc[-1])
    scan = {"primary": None, "elim_rows": [{"code": "V_TOP", "tier": "core_v1", "neckline": 344.5}]}
    out = confirm_stage("V_TOP", "bear", df, scan, {}, "TWSE")
    assert out["confirm_px"] <= close
    assert out["confirm_px"] == round(float(df["low"].iloc[-20:].min()), 2)
    assert out["broken_neck_px"] == 344.5
    assert out["confirm_px"] != 344.5


def test_bull_confirm_is_untouched():
    df = _crash_with_rebounds()
    scan = {"primary": None, "elim_rows": [{"code": "DOUBLE_BOTTOM", "tier": "core_v1", "neckline": 290.0}]}
    out = confirm_stage("DOUBLE_BOTTOM", "bull", df, scan, {}, "TWSE")
    assert out["confirm_px"] == 290.0
    assert "broken_neck_px" not in out


# ── 戰場一：目標防飛與 R:R ───────────────────────────────────────


def _long_leg_bear():
    """60 根內自 537 崩到 255.5，近 10 根反彈高 339，收 276.5：腿長大於錨點，線性 1.0x 會打到 57.5。"""
    bars = [_bar(101, 530.0, 537.0, 520.0, 525.0)]
    px = 525.0
    for i in range(30):
        px -= 9
        bars.append(_bar(102 + i, px + 6, px + 8, px - 2, px))
    bars.append(_bar(140, 258.0, 260.0, 255.5, 258.0))
    for i, c in enumerate((270.0, 290.0, 310.0, 325.0, 300.0, 285.0, 295.0, 330.0, 315.0, 300.0, 290.0, 280.0, 276.5)):
        h = 339.0 if c == 330.0 else c + 3
        bars.append(_bar(141 + i, c + 1, h, c - 4, c))
    return _frame(bars)


def test_bear_targets_never_fly_below_half_or_zero():
    df = _long_leg_bear()
    close = float(df["close"].iloc[-1])
    pack = build_targets(None, df, close=close, invalidation=322.0, market="TWSE", frozen=False, direction="bear", defense=308.5)
    pxs = [float(r["target_px"]) for r in pack["targets"] if r.get("status") != "reached"]
    assert pxs
    assert all(close * 0.5 <= p < close for p in pxs)
    assert pxs == sorted(pxs, reverse=True)
    assert "target_projection_capped" in pack["target_flags"]
    assert any(r.get("projection_basis") == "log_proportional" for r in pack["targets"])


def test_sanitize_flags_inverted_and_low_rr():
    rows = [
        {"target_px": 43.05, "log_target": None, "rr_ratio": 0.0206, "status": "open"},
        {"target_px": 44.55, "log_target": None, "rr_ratio": 0.33, "status": "open"},
    ]
    kept, flags = _sanitize_targets(rows, close=42.95, side="bull", invalidation=38.1, market="TWSE")
    assert "target_rr_too_low" in flags
    assert [r["target_px"] for r in kept] == [43.05, 44.55]
    inverted = [{"target_px": 40.0, "log_target": None, "rr_ratio": None, "status": "open"}, {"target_px": 50.0, "log_target": None, "rr_ratio": 1.5, "status": "open"}]
    kept, flags = _sanitize_targets(inverted, close=42.95, side="bull", invalidation=38.1, market="TWSE")
    assert "target_inverted" in flags
    assert [r["target_px"] for r in kept] == [50.0]
    bear = [{"target_px": 30.0, "rr_ratio": 1.0, "status": "open"}, {"target_px": 35.0, "rr_ratio": 0.6, "status": "open"}]
    kept, _ = _sanitize_targets(bear, close=40.0, side="bear", invalidation=45.0, market="TWSE")
    assert [r["target_px"] for r in kept] == [35.0, 30.0]


# ── 戰場一：自然次一級分離 ───────────────────────────────────────


def _bull_with_higher_low():
    """60 根橫盤（低點 >= 96），第 45 根打出 90 的極低，之後回升並在第 52 根留下 95 的次低，收 100。"""
    bars = []
    for i in range(60):
        c = 100.0 + (1.0 if i % 2 else -1.0)
        bars.append(_bar(101 + i, c, c + 2, 96.0 + (i % 3) * 0.5, c))
    bars[45] = _bar(146, 95.0, 96.0, 90.0, 94.0)
    bars[46] = _bar(147, 94.0, 98.0, 93.0, 97.0)
    bars[52] = _bar(153, 97.0, 99.0, 95.0, 98.0)
    for k, i in enumerate(range(53, 59)):
        bars[i] = _bar(101 + i, 98.0, 99.5, 95.5 + 0.4 * k, 98.5)
    bars[-1] = _bar(160, 99.0, 101.0, 98.5, 100.0)
    return _frame(bars)


def test_same_level_splits_to_real_secondary_pivot():
    df = _bull_with_higher_low()
    d, inv, note = separate_defense(df, 90.0, 90.0, bull=True, market="TWSE", primary_code="DOUBLE_BOTTOM")
    assert note == "defense_split_secondary_structure"
    assert inv == 90.0
    assert inv < d < float(df["close"].iloc[-1])
    assert d in set(df["low"].astype(float))
    assert d == 95.0


def test_same_level_without_secondary_stays_same():
    df = _bull_with_higher_low()
    df.loc[46:, "low"] = df.loc[46:, "low"].clip(lower=99.0)
    df.loc[46:, "close"] = df.loc[46:, "close"].clip(lower=100.0)
    df.loc[46:, "open"] = df.loc[46:, "open"].clip(lower=100.0)
    df.loc[46:, "high"] = df[["high", "close"]].max(axis=1).loc[46:] + 1
    assert natural_secondary_split(df, 90.0, bull=True, market="TWSE") is None
    d, inv, note = separate_defense(df, 90.0, 90.0, bull=True, market="TWSE", primary_code="DOUBLE_BOTTOM")
    assert d == inv == 90.0
    assert note == "defense_equals_invalidation_same_structure"


@pytest.mark.parametrize("code,frozen", [("DISPOSITION_RANGE", False), ("LIQUIDITY_FROZEN", True), ("GAP_EXHAUSTION", False)])
def test_same_level_contracts_never_split(code, frozen):
    df = _bull_with_higher_low()
    d, inv, _ = separate_defense(df, 90.0, 90.0, bull=True, market="TWSE", primary_code=code, liquidity_frozen=frozen)
    assert d == inv == 90.0


# ── 戰場二：量化降權五條 ─────────────────────────────────────────


def _trend(n=70, start=100.0, step=0.3, vol=2000.0):
    bars = []
    px = start
    for i in range(n):
        bars.append(_bar(101 + i, px - 0.2, px + 0.6, px - 0.6, px, vol))
        px += step
    return _frame(bars)


def _flags(df, direction="bull", **kw):
    return quant_downgrade(df, direction=direction, **kw)


def test_l1_thin_liquidity_hard_blocks_in_lots():
    thin = _trend(vol=100.0)
    out = _flags(thin)
    assert "thin_liquidity_mv20_lt_500" in out["quant_downgrade_flags"]
    assert out["quant_launch_blocked"] is True
    ok = _flags(_trend(vol=800.0))
    assert "thin_liquidity_mv20_lt_500" not in ok["quant_downgrade_flags"]


def test_l6_below_ma20_and_ma60_blocks_bull_only():
    down = _trend(step=-0.5)
    assert "below_ma20_and_ma60" in _flags(down)["quant_downgrade_flags"]
    assert "below_ma20_and_ma60" not in _flags(down, direction="bear")["quant_downgrade_flags"]
    assert "below_ma20_and_ma60" not in _flags(_trend())["quant_downgrade_flags"]


def _with_last(df, o, h, lo, c, v=None):
    df = df.copy()
    df.loc[df.index[-1], ["open", "high", "low", "close"]] = [o, h, lo, c]
    if v is not None:
        df.loc[df.index[-1], "volume"] = v
    return df


def test_bare_k_bear_conflict_long_black_upper_wick_locked_dn():
    base = _trend()
    prev = float(base["close"].iloc[-2])
    long_black = _with_last(base, prev + 0.5, prev + 0.6, prev - 2.0, prev - 1.9)
    assert naked_k_classify(long_black, -1)["code"] in ("LONG_BLACK", "STRONG_BLACK")
    assert "bare_k_bear_conflict" in _flags(long_black)["quant_downgrade_flags"]
    wick = _with_last(base, prev, prev + 3.0, prev - 0.2, prev + 0.1)
    assert naked_k_classify(wick, -1)["code"] == "UPPER_WICK"
    assert "bare_k_bear_conflict" in _flags(wick)["quant_downgrade_flags"]
    _, dn = _limit_pair(prev)
    locked = _with_last(base, dn, dn, dn, dn)
    assert naked_k_classify(locked, -1)["code"] == "locked_dn"
    assert "bare_k_bear_conflict" in _flags(locked)["quant_downgrade_flags"]
    assert "bare_k_bear_conflict" not in _flags(long_black, direction="bear")["quant_downgrade_flags"]


def test_intent_distribution_conflict(monkeypatch):
    base = _trend()
    monkeypatch.setattr(main_force_intent, "read_intent", lambda df, res, *a, **k: SimpleNamespace(veto_green=True, abandon=""))
    assert "intent_distribution_conflict" in _flags(base, res=SimpleNamespace())["quant_downgrade_flags"]
    monkeypatch.setattr(main_force_intent, "read_intent", lambda df, res, *a, **k: SimpleNamespace(veto_green=False, abandon="主力棄守"))
    assert "intent_distribution_conflict" in _flags(base, res=SimpleNamespace())["quant_downgrade_flags"]
    monkeypatch.setattr(main_force_intent, "read_intent", lambda df, res, *a, **k: SimpleNamespace(veto_green=False, abandon=""))
    assert "intent_distribution_conflict" not in _flags(base, res=SimpleNamespace())["quant_downgrade_flags"]


def _bias(pct):
    df = _frame([_bar(101 + i, 100.0, 100.5, 99.5, 100.0) for i in range(70)])
    ma = 100.0
    target = ma * (1 + pct)
    # 末根收盤 c 讓 c / mean(前19根100 + c) - 1 = pct
    c = 19 * ma * (1 + pct) / (20 - (1 + pct))
    assert abs(c / ((19 * ma + c) / 20) - 1 - pct) < 1e-9 and target > 0
    return _with_last(df, c - 0.5, c + 0.2, c - 0.8, c)


def test_ma20_bias_hard_and_soft():
    hard = _flags(_bias(0.22))
    assert "ma20_bias_ge_20pct" in hard["quant_downgrade_flags"]
    soft = _flags(_bias(0.17))
    assert "ma20_bias_ge_20pct" not in soft["quant_downgrade_flags"]
    assert "ma20_bias_15_20_soft" in soft["quant_soft_flags"]
    assert "ma20_bias_15_20_soft" not in soft["quant_downgrade_flags"]


def test_climax_volume_red_k_3x_and_4x_severe():
    base = _trend(vol=2000.0)
    prev = float(base["close"].iloc[-2])
    red32 = _with_last(base, prev, prev + 0.9, prev - 0.1, prev + 0.8, v=6400.0)
    out = _flags(red32)
    assert "climax_vol_3x" in out["quant_downgrade_flags"]
    assert "climax_vol_4x_severe" not in out["quant_downgrade_flags"]
    red45 = _with_last(base, prev, prev + 0.9, prev - 0.1, prev + 0.8, v=9000.0)
    out = _flags(red45)
    assert {"climax_vol_3x", "climax_vol_4x_severe"} <= set(out["quant_downgrade_flags"])
    assert "climax_vol_3x" in _flags(red45, direction="bear")["quant_downgrade_flags"]


def test_index_and_missing_volume_degrade_gracefully():
    thin = _trend(vol=1.0)
    assert "thin_liquidity_mv20_lt_500" not in _flags(thin, market="TWII")["quant_downgrade_flags"]
    novol = _trend().drop(columns=["volume"])
    out = _flags(novol)
    assert "volume_missing" in out["quant_soft_flags"]
    assert quant_downgrade(None, direction="bull")["quant_launch_blocked"] is False
    assert quant_downgrade(_trend().head(1), direction="bull")["quant_launch_blocked"] is False


# ── 雙閘一致性 ──────────────────────────────────────────────────


def _res(**over):
    base = dict(structure_role="UNSET", c_follow="", major_pivots=[], targets={}, mode="FALLBACK",
                invalidation_price=None, post_break={}, mtf_60_dir=None, bars60=None)
    base.update(over)
    return SimpleNamespace(**base)


def _confirmed_pattern():
    return {"code": "DOUBLE_BOTTOM", "direction": "bull", "tier": "core_v1", "confirmed": True, "price_confirmed": True}


def _verdict(df):
    close = float(df["close"].iloc[-1])
    return resolve_single_verdict(
        _res(), df, {"primary": _confirmed_pattern(), "alternatives": [], "elim_rows": []}, "NO_CLEAR_STRUCTURE",
        defense=close * 0.95, invalidation=close * 0.90, market="TWSE",
    )


def test_single_verdict_and_phase3_share_the_quant_gate():
    ok = _verdict(_trend(vol=2000.0))
    assert ok["match_status"] == "confirmed"
    assert ok["quant_launch_blocked"] is False
    assert ok["launch_allowed"] is True
    thin = _verdict(_trend(vol=100.0))
    assert thin["match_status"] == "confirmed"
    assert thin["primary_code"] == "DOUBLE_BOTTOM"
    assert "thin_liquidity_mv20_lt_500" in thin["quant_downgrade_flags"]
    assert thin["launch_allowed"] is False
    for verdict in (ok, thin):
        res = SimpleNamespace(structure_role="CONFIRMED", c_follow="", single_verdict=verdict,
                              state_match={"primary_code": verdict["primary_code"], "match_status": verdict["match_status"]})
        assert launch_allowed(res) is verdict["launch_allowed"]


def test_phase3_legacy_and_frame_only_calls_do_not_raise():
    legacy = SimpleNamespace(structure_role="CONFIRMED", c_follow="", state_match={"primary_code": "DOUBLE_BOTTOM", "match_status": "confirmed"})
    assert launch_allowed(legacy) is True
    assert quant_launch_blocked(legacy) is False
    framed = SimpleNamespace(structure_role="CONFIRMED", c_follow="", structure_df=_trend(vol=100.0),
                             state_match={"primary_code": "DOUBLE_BOTTOM", "match_status": "confirmed", "direction": "bull"})
    assert launch_allowed(framed) is False


# ── 反補丁鎖 ────────────────────────────────────────────────────


def test_production_files_have_no_symbol_or_tick_patches():
    for rel in PROD:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "invalidation_separated_by_tick" not in text
        assert 'mode="floor"' not in text
        assert not re.search(r"if\s+(sid|symbol|stock_id)\s*==", text)
        for code in ("2408", "3019", "3026", "3008", "6228", "2890", "6856", "2321", "2330", "1260", "7717", "8046", "6696"):
            assert f'"{code}"' not in text and f"'{code}'" not in text
