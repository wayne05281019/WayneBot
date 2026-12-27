# -*- coding: utf-8 -*-
"""PR 5.5E-1：急噴確認倒置、量化閘 confirm 同源、空方漲停誤報、處置極端遠錨。全離線合成＋唯讀抽驗。"""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import structure_readout as sr
from chart_payload_v2 import check_post_close_recheck_alerts
from single_verdict import _quant_gate
from structure_readout import (
    EXTREME_DISPOSITION_DIST_CAP,
    build_targets,
    confirm_stage,
    drop_inverted_parabolic_confirm,
    reanchor_far_defense,
)

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD = ("structure_readout.py", "single_verdict.py", "chart_payload_v2.py")


def _bar(day, o, h, lo, c, v=2000.0):
    return {"date": f"2026{day:04d}", "open": o, "high": h, "low": lo, "close": c, "volume": v}


def _frame(bars):
    return pd.DataFrame(bars).reset_index(drop=True)


def _rising(*, last_closes, vol=2000.0):
    bars = []
    px = 100.0
    day = 101
    for _ in range(20):
        bars.append(_bar(day, px, px + 3, px - 1, px + 2, vol))
        px += 4
        day += 1
    for c in last_closes:
        bars.append(_bar(day, c - 1, c + 2, c - 2, c, vol))
        day += 1
    return _frame(bars)


def _res(**over):
    base = dict(
        structure_role="UNSET", c_follow="", major_pivots=[], targets={}, mode="FALLBACK",
        invalidation_price=None, post_break={}, mtf_60_dir=None, bars60=None, chart_pattern=None,
    )
    base.update(over)
    return SimpleNamespace(**base)


# ── 任務一：PARABOLIC 確認價倒置 ─────────────────────────────────


def test_parabolic_bull_confirm_below_defense_is_nulled():
    df = _rising(last_closes=(190.0, 192.0, 194.0, 196.0, 198.0))
    ma5 = round(float(df["close"].astype(float).tail(5).mean()), 2)
    defense = ma5 + 4.0
    out = confirm_stage("PARABOLIC_RUN", "bull", df, {"primary": None, "elim_rows": []}, {}, "TWSE", defense_px=defense)
    assert ma5 <= defense
    assert out["confirm_px"] is None
    assert "回測防守" in str(out.get("confirm_reason") or "")


def test_parabolic_confirm_equal_defense_is_nulled_including_none_direction():
    df = _rising(last_closes=(190.0, 192.0, 194.0, 196.0, 198.0))
    ma5 = round(float(df["close"].astype(float).tail(5).mean()), 2)
    for direction in ("bull", None):
        out = confirm_stage("PARABOLIC_RUN", direction, df, {"primary": None}, {}, "TWSE", defense_px=ma5)
        assert out["confirm_px"] is None


def test_parabolic_confirm_above_defense_is_kept():
    df = _rising(last_closes=(190.0, 192.0, 194.0, 196.0, 198.0))
    ma5 = round(float(df["close"].astype(float).tail(5).mean()), 2)
    defense = ma5 - 8.0
    out = confirm_stage("PARABOLIC_RUN", "bull", df, {"primary": None}, {}, "TWSE", defense_px=defense)
    assert out["confirm_px"] == pytest.approx(ma5)
    assert float(out["confirm_px"]) > float(defense)


def test_neck_fill_cannot_restore_inverted_parabolic_confirm():
    stage = {"confirm_px": None, "next_stage": None, "confirm_reason": "x"}
    filled = dict(stage, confirm_px=180.0)
    out = drop_inverted_parabolic_confirm(filled, primary="PARABOLIC_RUN", direction="bull", defense_px=190.0)
    assert out["confirm_px"] is None


def test_build_targets_accepts_none_confirm_without_crash():
    df = _rising(last_closes=(190.0, 192.0, 194.0, 196.0, 198.0))
    pack = build_targets(
        _res(), df, close=float(df["close"].iloc[-1]), invalidation=170.0,
        market="TWSE", frozen=False, direction="bull", defense=180.0, confirm_px=None,
    )
    assert "targets" in pack and "target_flags" in pack


# ── 任務二：量化閘 confirm_px 同源 ───────────────────────────────


def test_quant_gate_forwards_same_confirm_px(monkeypatch):
    captured = {}
    real_build = sr.build_targets

    def wrap(*args, **kwargs):
        captured.update(kwargs)
        return real_build(*args, **kwargs)

    monkeypatch.setattr(sr, "build_targets", wrap)
    df = _rising(last_closes=(90.0, 91.0, 92.0, 93.0, 94.0))
    stage = confirm_stage(
        "BOTTOM_ABC_BOUNCE", "bull", df, {"primary": None, "elim_rows": []}, {}, "TWSE", defense_px=87.7,
    )
    _quant_gate(
        _res(), df,
        {"primary_code": "BOTTOM_ABC_BOUNCE", "direction": "bull"},
        {"defense_px": 87.7, "invalidation_px": 80.0},
        "TWSE",
        scan={"primary": None, "elim_rows": []},
    )
    assert "confirm_px" in captured
    assert captured["confirm_px"] == stage.get("confirm_px")


# ── 任務三：空方漲停／紅 K 不誤報長黑 ─────────────────────────────


def _alert_bars(*, o, h, l, c, vr5=1.5, flags=None, tag="REGULAR"):
    return [
        {"ohlc_raw": {"o": 100, "h": 102, "l": 99, "c": 101}, "vr5": 1.0, "vr20": 1.0},
        {
            "ohlc_raw": {"o": o, "h": h, "l": l, "c": c},
            "vr5": vr5, "vr20": 1.4,
            "event_flags": list(flags or []),
            "naked_k_tag": tag,
        },
    ]


def _alert_hit(bars, *, defense_px=105, direction="bull"):
    alerts = check_post_close_recheck_alerts(
        latest_daily_date="20261218",
        market_latest_complete_date="20261218",
        bars_daily=bars,
        defense_px=defense_px,
        intraday_60="ok",
        intraday_30="ok",
        direction=direction,
    )
    return [a for a in alerts if a["code"] == "high_vol_reversal_recheck"]


def test_high_vol_reversal_still_fires_on_bearish_volume_default_bull():
    hit = _alert_hit(_alert_bars(o=110, h=111, l=100, c=101))
    assert hit and hit[0]["recheck_required"] is True


def test_red_bar_or_locked_up_skips_bearish_reversal():
    red = _alert_hit(_alert_bars(o=8.23, h=8.93, l=8.23, c=8.93), defense_px=9.5, direction="bear")
    locked = _alert_hit(
        _alert_bars(o=8.23, h=8.93, l=8.23, c=8.93, flags=["locked_up"], tag="locked_up"),
        defense_px=9.5, direction="bear",
    )
    assert red == []
    assert locked == []


def test_bear_broke_defense_is_close_above_defense_and_black_k_still_fires():
    # 空方：收盤仍低於防守，不算破防；爆量長黑仍可觸發。
    below = _alert_hit(_alert_bars(o=10.0, h=10.1, l=8.0, c=8.2), defense_px=9.5, direction="bear")
    assert below and below[0]["reason"] == "high_volume_bearish_reversal"
    # 空方破防需收盤站上防守，且當日非紅 K。
    broke = check_post_close_recheck_alerts(
        latest_daily_date="20261218",
        market_latest_complete_date="20261218",
        bars_daily=_alert_bars(o=10.5, h=11.0, l=9.0, c=9.6, vr5=1.5),
        defense_px=9.5,
        intraday_60="ok",
        intraday_30="ok",
        direction="bear",
    )
    # c=9.6 > defense 但是 c < o 黑 K，可觸發。
    assert [a for a in broke if a.get("reason") == "high_volume_bearish_reversal"]


# ── 任務四：處置雙門檻 ───────────────────────────────────────────


def test_extreme_disposition_cap_is_at_least_40pct():
    assert EXTREME_DISPOSITION_DIST_CAP >= 0.40


def test_disposition_reasonable_dist_keeps_anchor_synthetic():
    bars = [_bar(101 + i, 288.5, 290.0, 287.0, 288.5) for i in range(30)]
    df = _frame(bars)
    close = float(df["close"].iloc[-1])
    defense, invalidation = 350.5, 497.5
    dist = (defense - close) / close
    assert dist < EXTREME_DISPOSITION_DIST_CAP
    assert reanchor_far_defense(
        df, defense, invalidation, bull=False, market="TWSE", primary_code="DISPOSITION_RANGE",
    ) == (defense, invalidation, None)


def test_disposition_extreme_dist_reanchors_synthetic():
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
    df = _frame(bars)
    close = float(df["close"].iloc[-1])
    assert (726.0 - close) / close > EXTREME_DISPOSITION_DIST_CAP
    d, inv, note = reanchor_far_defense(df, 726.0, 726.0, bull=False, market="TWSE", primary_code="DISPOSITION_RANGE")
    assert note == "defense_reanchored_near_structure"
    assert d != 726.0
    assert close < d <= close * 1.30


def test_disposition_extreme_uses_wider_search_than_structure_cap():
    """結構帽 20% 會漏掉 25% 近低；處置極端遠錨必須收到該樞紐。"""
    bars = [_bar(101 + i, 180.0, 185.0, 178.0, 182.0) for i in range(25)]
    bars.append(_bar(126, 160.0, 165.0, 157.5, 160.0))
    bars.append(_bar(127, 165.0, 175.0, 162.0, 172.0))
    bars.append(_bar(128, 180.0, 200.0, 178.0, 198.0))
    bars.append(_bar(129, 205.0, 220.0, 200.0, 210.5))
    df = _frame(bars)
    close = float(df["close"].iloc[-1])
    cap = sr._far_cap(df, close)
    assert cap < 0.25
    assert (close - 157.5) / close > cap
    assert (close - 71.4) / close > EXTREME_DISPOSITION_DIST_CAP
    d, inv, note = reanchor_far_defense(df, 71.4, 71.4, bull=True, market="TWSE", primary_code="DISPOSITION_RANGE")
    assert note == "defense_reanchored_near_structure"
    assert d == pytest.approx(157.5)
    kept = reanchor_far_defense(df, 180.0, 170.0, bull=True, market="TWSE", primary_code="DISPOSITION_RANGE")
    assert kept[0] == pytest.approx(180.0)


def test_liquidity_frozen_never_reanchors():
    df = _rising(last_closes=(29.0, 29.2, 29.5, 29.6, 29.7))
    assert reanchor_far_defense(
        df, 10.0, 8.0, bull=True, market="TWSE", primary_code="LIQUIDITY_FROZEN",
    ) == (10.0, 8.0, None)


def test_production_files_have_no_symbol_or_tick_patches():
    for rel in PROD:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "invalidation_separated_by_tick" not in text
        assert 'mode="floor"' not in text
        assert "一線" not in text and "二線" not in text
        assert not re.search(r"if\s+(sid|symbol|stock_id)\s*==", text)
        for code in ("7765", "3596", "5212", "3022", "6142", "6590", "7717", "8046", "1260"):
            assert f'"{code}"' not in text and f"'{code}'" not in text
