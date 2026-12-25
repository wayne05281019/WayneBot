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


@pytest.mark.production_db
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

    from structure_readout import lookup_disposition_pit

    # 本機庫與 CI Release 庫的主判、處置窗、失效價可以不同；已分層的價位不准被 separate_defense 改寫。
    for symbol in ("2330", "2317", "2408", "7717", "8046", "1260", "TWII"):
        item = _live_payload(symbol)
        levels_i = item["levels"]
        close_i = levels_i.get("entry_ref_px")
        defense_i = levels_i.get("defense_px")
        invalidation_i = levels_i.get("invalidation_px")
        assert item["verdict"]["primary_code"]
        assert defense_i is not None and invalidation_i is not None and close_i is not None
        if symbol in {"7717", "8046"}:
            pit = lookup_disposition_pit(symbol, "20261218", str(DB))
            assert item["meta"]["is_disposition"] is bool(pit["is_disposition"])
            if pit["is_disposition"]:
                assert item["verdict"]["primary_code"] == "DISPOSITION_RANGE"
            else:
                assert item["verdict"]["primary_code"] != "DISPOSITION_RANGE"
        if abs(float(defense_i) - float(invalidation_i)) > 1e-9:
            assert levels_i.get("level_note") is None
        elif levels_i.get("level_note") == "invalidation_raised_to_swing_high":
            assert float(defense_i) < float(invalidation_i) <= float(close_i) * 1.25
        elif levels_i.get("level_note") == "invalidation_deepened_to_swing_low":
            assert float(close_i) * 0.75 <= float(invalidation_i) < float(defense_i)
    frozen = _live_payload("1260")
    if frozen["verdict"]["primary_code"] == "LIQUIDITY_FROZEN":
        assert frozen["levels"]["defense_px"] == frozen["levels"]["invalidation_px"]
        assert frozen["levels"].get("level_note") is None


def test_fill_window_cross_era_raw_guard_9706():
    from chart_payload_v2 import guard_fill_window_raw

    frame = pd.DataFrame({
        "date": ["20260921", "20261218"],
        "close": [20.1255, 17.65],
        "raw_close": [17.3, 17.65],
        "high": [20.707, 17.9],
        "low": [20.1255, 17.55],
    })
    # 9706 空方：跨時代原始失效價低於防守，退回當期比值。
    bear_raw = guard_fill_window_raw("bear", 19.85, 17.8, 20.7, frame, "TWSE")
    assert bear_raw == 20.7
    assert bear_raw >= 19.85
    # 9706 多方：跨時代原始失效價高於防守，同樣退回當期比值。
    bull_raw = guard_fill_window_raw("bull", 16.1, 17.0, 14.15, frame, "TWSE")
    assert bull_raw == 14.15
    assert bull_raw <= 16.1
    # 同時代合法價位維持原換算，不被誤改。
    assert guard_fill_window_raw("bear", 19.85, 21.0, 21.0, frame, "TWSE") == 21.0
    assert guard_fill_window_raw("bull", 16.1, 15.85, 13.9, frame, "TWSE") == 15.85


def test_fill_window_cross_era_confirm_raw_guard():
    from chart_payload_v2 import guard_fill_window_confirm_raw

    frame = pd.DataFrame({
        "date": ["20260921", "20261218"],
        "close": [20.1255, 17.65],
        "raw_close": [17.3, 17.65],
        "high": [20.707, 17.9],
        "low": [20.1255, 17.55],
    })
    # 空方：跨時代原始確認價高於防守與失效，退回當期比值。
    bear = guard_fill_window_confirm_raw(
        "bear", 19.85, 20.7, 22.15, 19.45, frame, "TWSE", defense_adj=19.85,
    )
    assert bear == 19.45
    assert bear <= 19.85 <= 20.7
    # 多方：跨時代原始確認價低於防守與失效，同樣退回當期比值。
    bull_frame = pd.DataFrame({
        "date": ["20260921", "20261217"],
        "close": [12.5, 14.15],
        "raw_close": [14.2, 16.1],
        "high": [12.8, 14.4],
        "low": [12.2, 13.9],
    })
    bull = guard_fill_window_confirm_raw(
        "bull", 16.1, 15.85, 13.0, 16.8, bull_frame, "TWSE", defense_adj=14.15,
    )
    from chart_payload_v2 import _asof_raw_level

    assert bull == _asof_raw_level(bull_frame, 16.8, "TWSE")
    assert bull >= 16.1
    # 同時代合法價位維持原換算，不被誤改。
    assert guard_fill_window_confirm_raw(
        "bear", 19.85, 20.7, 19.45, 19.45, frame, "TWSE", defense_adj=19.85,
    ) == 19.45
    assert guard_fill_window_confirm_raw(
        "bull", 16.1, 15.85, 16.8, 14.75, bull_frame, "TWSE", defense_adj=14.15,
    ) == 16.8


@pytest.mark.production_db
def test_live_5205_fill_window_raw_keeps_bear_order():
    board = _live_payload("5205", as_of="20261218")
    levels = board["levels"]
    assert board["meta"]["in_fill_window"] is True
    assert board["verdict"]["direction"] == "bear"
    assert float(levels["invalidation_adj"]) >= float(levels["defense_adj"])
    assert float(levels["invalidation_raw"]) >= float(levels["defense_raw"])
    assert float(levels["confirm_raw"]) <= float(levels["defense_raw"]) <= float(levels["invalidation_raw"])
    # 空方頸線已破時確認價改看近 20 日低（PR 4.5A-1），該低點早於除息日，原始價本來就與還原價不同。
    assert float(levels["confirm_adj"]) <= float(levels["entry_ref_px"])
    assert float(levels["confirm_raw"]) <= float(levels["entry_ref_px"])


def test_no_symbol_patch_or_tick_split_in_structure_readout():
    for name in ("structure_readout.py", "chart_payload_v2.py"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert 'if symbol == "5205"' not in text
        assert 'mode="floor"' not in text
        assert "invalidation_separated_by_tick" not in text
        assert "兩分盤箱型" not in text
