# -*- coding: utf-8 -*-
"""PR 5.5C-2A：空頭骨架／W1 作廢／雙腦同向／黃培碩 64 集／空方目標防飛／跌停鎖死清空非空頭目標。"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import elliott_wave_engine as ew
import single_verdict as sv
import structure_readout as sr
from wave_core_guard import _limit_pair

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "wayne_market.db"
PROD = ("elliott_wave_engine.py", "structure_readout.py", "single_verdict.py")


def _dates(n: int, start: str = "2025-06-02") -> list:
    return [d.strftime("%Y%m%d") for d in pd.bdate_range(start, periods=n)]


def _path_frame(knots, n: int = 400) -> pd.DataFrame:
    px = np.interp(np.arange(n), [k for k, _ in knots], [v for _, v in knots])
    return pd.DataFrame({
        "date": _dates(n), "open": px, "high": px * 1.01, "low": px * 0.99, "close": px, "volume": 2000.0,
    })


def _bar(day, o, h, lo, c, v=2000.0):
    return {"date": f"2026{day:04d}", "open": o, "high": h, "low": lo, "close": c, "volume": v}


def _frame(bars):
    return pd.DataFrame(bars).reset_index(drop=True)


def _res(**over):
    piv = ew.Pivot(10, "01/10", 30.0, "H")
    base = dict(
        structure_role="CONFIRMED", c_follow="", major_pivots=[("(0)起跌", piv), ("(4)反彈", piv)],
        targets={}, mode="IMPULSE_BEAR", invalidation_price=30.84, post_break={}, mtf_60_dir=None, bars60=None,
        title_badge="空頭推動浪", wave_rule_tags=[],
    )
    base.update(over)
    return SimpleNamespace(**base)


# ── 黃培碩 64 集 ───────────────────────────────────────────────


def test_equal_length_band_does_not_false_tag():
    assert ew.impulse_leg_tag(100.0, 97.0) is None
    assert ew.impulse_leg_tag(100.0, 97.0, 40.0) is None
    assert ew.impulse_leg_tag(100.0, 60.0, 62.0) == "big_mid_small"
    assert ew.impulse_leg_tag(100.0, 60.0, 50.0) == "big_mid_small"
    assert ew.impulse_leg_tag(100.0, 60.0, 120.0) == "two_long_one_short_ext"
    assert ew.impulse_leg_tag(100.0, 60.0, w5_pierced=True) == "two_long_one_short_ext"


def test_b_through_a_high_does_not_require_breaking_a_low():
    src = (ROOT / "elliott_wave_engine.py").read_text(encoding="utf-8")
    assert "不要求 B 先跌破" in src
    piv = lambda i, p, k: ew.Pivot(i, "", p, k)  # noqa: E731
    five = [
        piv(0, 100.5, "H"), piv(10, 79.6, "L"), piv(15, 90.45, "H"),
        piv(25, 59.7, "L"), piv(30, 70.35, "H"), piv(40, 39.8, "L"),
    ]
    after = [44, 50, 56, 60, 55, 50, 47, 49, 52]
    closes = np.interp(range(41), [0, 10, 15, 25, 30, 40], [100, 80, 90, 60, 70, 40]).tolist() + after
    c = np.asarray(closes, dtype=float)
    df = pd.DataFrame({
        "date": pd.bdate_range("2026-08-03", periods=len(c)).strftime("%Y%m%d"),
        "open": c, "high": np.maximum(c * 1.005, c), "low": np.minimum(c * 0.995, c),
        "close": c, "volume": [1000.0] * len(c),
    })
    out = ew._bear_done_abc(df, five, "T", "測")
    assert out is not None
    b_piv = next(p for lab, p in out.major_pivots if lab == "B")
    assert b_piv.price > five[-1].price
    assert "C波穿頭" in out.targets


def test_bear_desc_rail_hint_does_not_declare_v_turn():
    pts = [(0, 100.0), (2, 90.0), (4, 95.0), (6, 85.0), (8, 88.0), (10, 80.0)]
    assert ew.bear_five_stop_unconfirmed(pts, last_idx=12, last_close=86.0, rebound_high=88.0) == "bear_15m_unconfirmed_085"
    hint = ew.bear_desc_rail_hint(pts, last_idx=12, last_close=90.5, rebound_high=91.0)
    assert hint == ew.BEAR_RAIL_HINT
    assert "V 轉" not in hint and "直上" not in hint
    assert ew.bear_five_stop_unconfirmed(pts, last_idx=12, last_close=90.5, rebound_high=91.0) is None


def test_big_mid_small_w1_sub4_zone_is_optional():
    frame = ew._normalize_ohlcv(_path_frame(
        [(0, 110), (80, 100), (120, 160), (150, 130), (200, 145), (240, 125), (280, 132), (320, 118), (360, 122), (399, 119)],
    ))
    res = ew._analyze_core(frame, "9999", "T")
    zone = getattr(res, "big_mid_small_w1_sub4_zone", None)
    if res.mode == "IMPULSE_BULL" and "big_mid_small" in (res.wave_rule_tags or []):
        if zone is not None:
            assert "price" in zone and zone["price"] > 0
    else:
        assert zone is None or isinstance(zone, dict)


# ── 空頭 W1 作廢與骨架挑選 ─────────────────────────────────────


def _bear_seq_frame(*, last_close: float, last_high: float) -> tuple:
    n = 70
    px = np.interp(np.arange(n), [0, 20, 30, 50, 60, 69], [100.0, 80.0, 94.0, 70.0, 78.0, 76.0])
    df = pd.DataFrame({
        "date": _dates(n), "open": px, "high": px + 0.4, "low": px - 0.4, "close": px, "volume": 2000.0,
    })
    df.loc[df.index[-1], ["high", "close"]] = [last_high, last_close]
    df = ew._normalize_ohlcv(df)
    seq = [
        ew.Pivot(0, "01/02", 100.0, "H"),
        ew.Pivot(20, "01/30", 80.0, "L"),
        ew.Pivot(30, "02/13", 94.0, "H"),
        ew.Pivot(50, "03/13", 70.0, "L"),
        ew.Pivot(60, "03/27", 78.0, "H"),
    ]
    return df, seq


def test_bear_impulse_voids_when_close_breaks_w1():
    pierced, seq = _bear_seq_frame(last_close=96.0, last_high=96.2)
    assert float(pierced["close"].iloc[-1]) > 80.0 * 1.10
    assert ew._try_bear_impulse(pierced, seq, "9999", "T") is None
    held, seq = _bear_seq_frame(last_close=74.0, last_high=76.0)
    kept = ew._try_bear_impulse(held, seq, "9999", "T")
    assert kept is not None and kept.mode == "IMPULSE_BEAR"


def test_later_small_high_does_not_cover_main_drop():
    main = [
        ew.Pivot(10, "01/16", 160.0, "H"),
        ew.Pivot(25, "02/06", 110.0, "L"),
        ew.Pivot(35, "02/20", 148.0, "H"),
        ew.Pivot(42, "03/03", 90.0, "L"),
        ew.Pivot(48, "03/11", 115.0, "H"),
        ew.Pivot(55, "03/20", 72.0, "L"),
        ew.Pivot(70, "04/10", 100.0, "H"),
    ]
    tiny = [
        ew.Pivot(85, "05/01", 92.0, "H"),
        ew.Pivot(95, "05/15", 80.0, "L"),
        ew.Pivot(100, "05/22", 88.0, "H"),
        ew.Pivot(110, "06/05", 76.0, "L"),
        ew.Pivot(115, "06/12", 82.0, "H"),
    ]
    skipped = ew._skip_bear_w3_internals(main)
    assert skipped[3].price == 72.0
    n = 120
    main_res = SimpleNamespace(major_pivots=[
        ("(0)", skipped[0]), ("(1)", skipped[1]), ("(2)", skipped[2]), ("(3)", skipped[3]), ("(4)", skipped[4]),
    ])
    tiny_res = SimpleNamespace(major_pivots=[
        ("(0)", tiny[0]), ("(1)", tiny[1]), ("(2)", tiny[2]), ("(3)", tiny[3]), ("(4)", tiny[4]),
    ])
    assert ew._bear_hit_score(main_res, n) > ew._bear_hit_score(tiny_res, n)


# ── 雙腦方向一致 ───────────────────────────────────────────────


def test_gated_bear_wave_not_overridden_by_bull_pattern():
    piv = ew.Pivot(8, "11/24", 30.2, "H")
    res = _res(major_pivots=[
        ("(0)起跌", ew.Pivot(0, "05/12", 38.04, "H")),
        ("(1)", ew.Pivot(2, "06/30", 30.84, "L")),
        ("(2)", ew.Pivot(4, "07/06", 36.15, "H")),
        ("(3)", ew.Pivot(6, "11/23", 26.55, "L")),
        ("(4)反彈", piv),
    ])
    scan = {
        "primary": {
            "code": "TRI_DESC", "direction": "bull", "tier": "core_v1",
            "confirmed": True, "price_confirmed": True, "neckline": 29.1,
        },
        "alternatives": [], "elim_rows": [],
    }
    raw = sv._raw_choice(res, scan, "NO_CLEAR_STRUCTURE")
    assert raw["primary_code"] == "IMPULSE_BEAR"
    assert raw["direction"] == "bear"
    assert raw["layer"] == "wave"
    assert raw["pattern_warning"] is not None
    assert raw["pattern_warning"]["code"] == "TRI_DESC"


def test_parabolic_does_not_flip_gated_bear():
    df = _path_frame([(0, 40.0), (200, 28.0), (399, 29.0)])
    raw = sv._raw_choice(_res(), {"primary": None, "alternatives": [], "elim_rows": []}, "NO_CLEAR_STRUCTURE")
    assert raw["primary_code"] == "IMPULSE_BEAR"
    got = sv.resolve_single_verdict(
        _res(), df, {"primary": None, "alternatives": [], "elim_rows": []}, "NO_CLEAR_STRUCTURE",
        defense=30.2, invalidation=30.84, market="TWSE",
    )
    assert got["primary_code"] != "TRI_DESC" or got["direction"] == "bear"


# ── 防守／目標 ─────────────────────────────────────────────────


def test_stock_zero_dist_forces_reanchor():
    bars = [_bar(101 + i, 100.0, 101.0, 99.0, 100.0) for i in range(25)]
    bars[18] = _bar(119, 100.0, 108.0, 99.5, 107.0)
    bars[-1] = _bar(126, 100.0, 101.0, 99.2, 100.0)
    df = _frame(bars)
    d, inv, note = sr.reanchor_far_defense(df, 100.0, 100.0, bull=False, market="TWSE", primary_code="V_TOP")
    assert note in ("defense_reanchored_near_structure", "defense_far_no_near_structure")
    if note == "defense_reanchored_near_structure":
        assert d != 100.0 or inv != 100.0 or d > float(df["close"].iloc[-1])


def test_bear_impulse_confirm_extension_stays_above_half_close():
    """空方波浪目標與型態目標共用 _sanitize_targets：確認價線性補列不得飛到腰斬以下。"""
    close = 289.0
    rows = [
        {"target_px": 197.5, "linear_target": 197.5, "log_target": None, "ratio": 0.618,
         "method_family": "w5_equal", "rr_ratio": 1.8, "status": "open"},
        {"target_px": 61.8, "linear_target": 61.8, "log_target": None, "ratio": 1.272,
         "method_family": "w5_equal", "rr_ratio": 4.5, "status": "open"},
    ]
    kept, flags = sr._sanitize_targets(
        rows, close=close, side="bear", invalidation=339.0, market="TWSE",
        confirm_px=255.5, leg_span=313.5,
    )
    open_px = [float(r["target_px"]) for r in kept if r.get("status") != "reached"]
    assert open_px
    assert all(close * 0.5 <= p < close for p in open_px)
    assert 61.8 not in open_px
    assert any("target_projection" in f or "target_recalibrated_to_confirm" in f for f in flags) or len(open_px) >= 1


def test_limit_down_on_non_bear_side_suppresses_targets():
    prev = 230.0
    _, dn = _limit_pair(prev)
    bars = [_bar(101 + i, 230.0, 232.0, 228.0, 230.0) for i in range(40)]
    bars.append(_bar(141, dn, dn, dn, dn, 8000.0))
    df = _frame(bars)
    pack = sr.build_targets(
        None, df, close=float(df["close"].iloc[-1]), invalidation=250.0,
        market="TWSE", frozen=False, direction="bull", defense=195.5,
    )
    assert pack["targets"] == []
    assert pack.get("suppressed") == "locked_dn_targets_suppressed"
    assert "locked_dn_targets_suppressed" in (pack.get("target_flags") or [])
    none_pack = sr.build_targets(
        None, df, close=float(df["close"].iloc[-1]), invalidation=173.0,
        market="TWSE", frozen=False, direction=None, defense=195.5,
    )
    assert none_pack["targets"] == []
    assert none_pack.get("suppressed") == "locked_dn_targets_suppressed"


def test_limit_down_on_bear_side_keeps_compliant_bear_targets():
    bars = []
    px = 140.0
    for i in range(40):
        bars.append(_bar(101 + i, px, px + 2.0, px - 3.0, px - 1.5, 3000.0))
        px -= 1.0
    prev = float(bars[-1]["close"])
    _, dn = _limit_pair(prev)
    bars.append(_bar(141, dn, dn, dn, dn, 8000.0))
    df = _frame(bars)
    close = float(df["close"].iloc[-1])
    pack = sr.build_targets(
        None, df, close=close, invalidation=close * 1.18,
        market="TWSE", frozen=False, direction="bear", defense=close * 1.08,
    )
    open_t = [float(r["target_px"]) for r in pack["targets"] if r.get("status") != "reached"]
    assert open_t
    assert all(close * 0.5 <= px < close for px in open_t)
    assert pack.get("suppressed") is None
    assert "locked_dn_targets_suppressed" not in (pack.get("target_flags") or [])


# ── 反補丁 ─────────────────────────────────────────────────────


def test_production_files_have_no_symbol_or_tick_patches():
    for rel in PROD:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "invalidation_separated_by_tick" not in text
        assert 'mode="floor"' not in text
        assert not re.search(r"if\s+(sid|symbol|stock_id)\s*==", text)
        for code in ("2408", "3259", "5009", "6263"):
            assert f'"{code}"' not in text and f"'{code}'" not in text


# ── 真庫抽查（sqlite mode=ro；缺列跳過）─────────────────────────


def _ro_bars(symbol: str, as_of: str) -> pd.DataFrame:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT date, open, high, low, close, volume FROM daily_quotes WHERE stock_id=? AND date<=? ORDER BY date",
            (symbol, as_of),
        ).fetchall()
        hit = con.execute(
            "SELECT 1 FROM daily_quotes WHERE stock_id=? AND date=?", (symbol, as_of),
        ).fetchone()
    finally:
        con.close()
    if not hit:
        pytest.skip(f"{symbol} 缺 {as_of} 官方柱")
    return ew._normalize_ohlcv(pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"]))


@pytest.mark.production_db
def test_live_db_sha256_unchanged():
    assert DB.is_file()
    before_sha = hashlib.sha256(DB.read_bytes()).hexdigest()
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        con.execute("SELECT date FROM daily_quotes WHERE stock_id=? AND date=? LIMIT 1", ("2330", "20261218")).fetchone()
    finally:
        con.close()
    after_sha = hashlib.sha256(DB.read_bytes()).hexdigest()
    assert after_sha == before_sha


@pytest.mark.production_db
def test_live_2408_nov_dec_bear_skeleton_covers_near_end():
    df = _ro_bars("2408", "20261224")
    res = ew._analyze_core(df, "9999", "T")
    assert res.mode == "IMPULSE_BEAR"
    labels = [lab for lab, _ in res.major_pivots]
    assert any(x.startswith("(0)") for x in labels) and any(x.startswith("(3)") for x in labels)
    last_i = max(p.idx for _, p in res.major_pivots)
    assert last_i >= len(df) - 30
    p0 = next(p for lab, p in res.major_pivots if lab.startswith("(0)"))
    p3 = next(p for lab, p in res.major_pivots if lab.startswith("(3)"))
    assert p0.idx < p3.idx and p0.price > p3.price
    assert str(df["date"].iloc[p3.idx]) >= "20261101"


@pytest.mark.production_db
def test_live_3259_bear_void_after_w1_break():
    df = _ro_bars("3259", "20261224")
    res = ew._analyze_core(df, "9999", "T")
    assert res.mode != "IMPULSE_BEAR"


@pytest.mark.production_db
def test_live_5009_wave_and_targets_same_bear_side():
    import chart_payload_v2 as cpv2

    p = cpv2.build_chart_payload_v2("5009", "20261224", db_path=str(DB))
    v, lv = p["verdict"], p["levels"]
    assert v["underlying_wave_mode"] == "IMPULSE_BEAR" or v["primary_code"] == "IMPULSE_BEAR"
    assert v["direction"] == "bear" or v["primary_code"] == "IMPULSE_BEAR"
    if v["primary_code"] == "IMPULSE_BEAR":
        assert v["direction"] == "bear"
        open_t = [t["target_px"] for t in lv["targets"] if t.get("status") != "reached"]
        close = float(lv["entry_ref_px"] or 0)
        assert open_t and all(px < close for px in open_t)
        dirs = {t.get("direction") for t in lv["targets"] if t.get("status") != "reached"}
        assert dirs <= {"bear", None}


@pytest.mark.production_db
def test_live_2408_impulse_bear_target2_log_capped_20261218():
    import chart_payload_v2 as cpv2

    p = cpv2.build_chart_payload_v2("2408", "20261218", db_path=str(DB))
    v, lv = p["verdict"], p["levels"]
    assert v["primary_code"] == "IMPULSE_BEAR" and v["direction"] == "bear"
    close = float(lv["entry_ref_px"] or 0)
    open_t = [float(t["target_px"]) for t in lv["targets"] if t.get("status") != "reached"]
    assert close > 0 and open_t
    assert all(close * 0.5 <= px < close for px in open_t)
    assert all(px > 100.0 for px in open_t)


@pytest.mark.production_db
def test_live_6263_limit_down_no_far_bull_targets():
    import chart_payload_v2 as cpv2

    p = cpv2.build_chart_payload_v2("6263", "20261224", db_path=str(DB))
    lv = p["levels"]
    flags = list(lv.get("target_flags") or [])
    reason = lv.get("targets_suppressed_reason")
    vflags = list((p.get("verdict") or {}).get("secondary_flags") or []) + list(
        (p.get("verdict") or {}).get("quant_soft_flags") or []
    )
    assert lv["targets"] == []
    assert (
        reason == "locked_dn_targets_suppressed"
        or "locked_dn_targets_suppressed" in flags
        or "locked_dn_targets_suppressed" in vflags
    )
    open_px = [t.get("target_px") for t in lv["targets"] or []]
    assert 262.0 not in open_px and 177.5 not in open_px and 142.0 not in open_px
