# -*- coding: utf-8 -*-
"""Phase 3.5D-4：separate_defense 距離上限與最近結構轉折。"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from structure_readout import _max_sep_pct, separate_defense

pytestmark = pytest.mark.smoke
DB = Path("data/wayne_market.db")
ROOT = Path(__file__).resolve().parents[1]


def _live_payload(symbol: str, as_of: str = "20261218", disposition: bool = False):
    from test_phase35d2_contract_fixes import _live_payload as _shared_live_payload

    return _shared_live_payload(symbol, as_of=as_of, disposition=disposition)


def _frame(n: int = 60, close: float = 20.0, high: float = 20.4, low: float = 19.6) -> pd.DataFrame:
    rows = []
    for i in range(n):
        rows.append({
            "date": f"202610{(i % 28) + 1:02d}",
            "open": close,
            "high": high,
            "low": low,
            "close": close,
            "volume": 2000.0,
        })
    return pd.DataFrame(rows)


def test_bear_picks_nearest_in_bound_swing_high():
    df = _frame(close=20.0)
    df.loc[10, "high"] = 48.0
    df.loc[40, "high"] = 22.5
    defense, invalidation, note = separate_defense(
        df, 21.0, 21.0, bull=False, market="TWSE",
    )
    max_sep = _max_sep_pct(df, 20.0)
    assert note == "invalidation_raised_to_swing_high"
    assert invalidation == 22.5
    assert invalidation != 48.0
    assert 21.0 < float(invalidation) <= 20.0 * 1.25
    assert (float(invalidation) - 21.0) / 21.0 <= max_sep
    assert defense == 21.0


def test_bear_keeps_same_price_when_only_far_spike():
    df = _frame(close=20.0)
    df.loc[50, "high"] = 48.0
    defense, invalidation, note = separate_defense(
        df, 21.0, 21.0, bull=False, market="TWSE",
    )
    assert defense == 21.0
    assert invalidation == 21.0
    assert note == "defense_equals_invalidation_same_structure"


def test_bull_picks_nearest_in_bound_swing_low_and_keeps_far_pit():
    near = _frame(close=100.0, high=101.0, low=99.0)
    near.loc[12, "low"] = 40.0
    near.loc[42, "low"] = 90.0
    defense, invalidation, note = separate_defense(
        near, 95.0, 95.0, bull=True, market="TWSE",
    )
    max_sep = _max_sep_pct(near, 100.0)
    assert note == "invalidation_deepened_to_swing_low"
    assert invalidation == 90.0
    assert invalidation != 40.0
    assert 100.0 * 0.75 <= float(invalidation) < 95.0
    assert (95.0 - float(invalidation)) / 95.0 <= max_sep
    assert defense == 95.0

    far = _frame(close=100.0, high=101.0, low=99.0)
    far.loc[50, "low"] = 40.0
    kept = separate_defense(far, 95.0, 95.0, bull=True, market="TWSE")
    assert kept[0] == 95.0
    assert kept[1] == 95.0
    assert kept[2] == "defense_equals_invalidation_same_structure"


def test_frozen_early_return_keeps_invalidation():
    df = _frame(close=20.0)
    df.loc[10, "high"] = 48.0
    df.loc[40, "high"] = 22.5
    defense, invalidation, note = separate_defense(
        df, 21.0, 21.0, bull=False, market="TWSE",
        primary_code="LIQUIDITY_FROZEN", liquidity_frozen=True,
    )
    assert defense == 21.0
    assert invalidation == 21.0
    assert note is None


@pytest.mark.skipif(not DB.exists(), reason="no quote db")
def test_live_5205_and_core_seven_do_not_regress():
    board = _live_payload("5205")
    levels = board["levels"]
    close = float(levels["entry_ref_px"])
    defense = float(levels["defense_px"])
    invalidation = float(levels["invalidation_px"])
    assert board["verdict"]["primary_code"] == "BROKEN_TOP"
    assert board["verdict"]["direction"] == "bear"
    assert close == 17.65
    assert defense == 19.85
    assert 19.85 <= invalidation <= 17.65 * 1.25
    assert invalidation != 46.8
    assert levels.get("invalidation_adj") == invalidation
    assert levels.get("level_note") in {
        "invalidation_raised_to_swing_high",
        "defense_equals_invalidation_same_structure",
    }

    expected = {
        "2330": ("HS_TOP", "bear", 2165.0, 2350.0, 1950.0),
        "2317": ("BOX_DISTRIBUTION", None, 201.0, 195.0, 235.0),
        "2408": ("TRI_SYM", "both", 260.5, 255.5, 328.5),
        "7717": ("DISPOSITION_RANGE", None, 600.0, 575.0, None),
        "8046": ("DISPOSITION_RANGE", None, 420.0, 420.0, None),
        "1260": ("LIQUIDITY_FROZEN", None, 29.4, 29.4, None),
        "TWII": ("BOX_CONTINUATION", None, 34847.88, 34150.92, 42655.36),
    }
    for symbol, (primary, direction, defense_px, invalidation_px, confirm_px) in expected.items():
        item = _live_payload(symbol)
        assert item["verdict"]["primary_code"] == primary
        assert item["verdict"]["direction"] == direction
        assert item["levels"]["defense_px"] == defense_px
        assert item["levels"]["invalidation_px"] == invalidation_px
        assert item["levels"]["confirm_px"] == confirm_px
    frozen = _live_payload("1260")
    assert frozen["verdict"]["primary_code"] == "LIQUIDITY_FROZEN"
    assert frozen["levels"]["defense_px"] == 29.4
    assert frozen["levels"]["invalidation_px"] == 29.4
    assert frozen["levels"].get("level_note") is None


def test_no_symbol_patch_or_tick_split_in_structure_readout():
    text = (ROOT / "structure_readout.py").read_text(encoding="utf-8")
    assert 'if symbol == "5205"' not in text
    assert 'mode="floor"' not in text
    assert "invalidation_separated_by_tick" not in text
