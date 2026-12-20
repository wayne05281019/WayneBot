# -*- coding: utf-8 -*-
"""Phase 3.5D-2：防守契約、shadow 隔離、名稱與掃描多方閘門。"""
from __future__ import annotations

import copy
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from chart_patterns import scan_patterns_v1
from headless_core import align_levels, classify_nonwave, rail_fit
from setup_scanner import _drop_payload_conflicts, bear_conflict_reason
from single_verdict import primary_name_zh, resolve_single_verdict
from structure_readout import confirm_stage, separate_defense

pytestmark = pytest.mark.smoke
DB = Path("data/wayne_market.db")
ROOT = Path(__file__).resolve().parents[1]
_LIVE_PAYLOADS = {}
_LIVE_WARM_SYMBOLS = (
    "7717", "TWII", "8046", "2317", "3533", "1260", "2330", "2408",
    "9911", "9917", "1210", "2454", "2548", "5471", "2425", "2383",
    "5205",
)


def _build_live_payload(job):
    symbol, as_of, db_path, disposition = job
    from chart_payload_v2 import build_chart_payload_v2

    return job, build_chart_payload_v2(
        symbol, as_of, db_path=db_path, disposition=disposition
    )


def warm_live_payloads(symbols, as_of: str = "20261218", disposition: bool = False) -> None:
    db_path = str(DB)
    missing = []
    for symbol in symbols:
        key = (str(symbol), str(as_of), db_path, bool(disposition))
        if key not in _LIVE_PAYLOADS:
            missing.append(key)
    if not missing:
        return
    if len(missing) == 1:
        key, payload = _build_live_payload(missing[0])
        _LIVE_PAYLOADS[key] = payload
        return
    workers = min(4, len(missing))
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for key, payload in pool.map(_build_live_payload, missing):
            _LIVE_PAYLOADS[key] = payload


def _live_payload(symbol: str, as_of: str = "20261218", disposition: bool = False):
    # 快取鍵含所有會改輸出的呼叫參數；回傳深拷貝，避免測試互相改到同一份 payload。
    key = (str(symbol), str(as_of), str(DB), bool(disposition))
    if key not in _LIVE_PAYLOADS:
        warm_live_payloads(_LIVE_WARM_SYMBOLS, as_of=as_of, disposition=disposition)
    if key not in _LIVE_PAYLOADS:
        warm_live_payloads((symbol,), as_of=as_of, disposition=disposition)
    return copy.deepcopy(_LIVE_PAYLOADS[key])


def _bars(n=40, close=100.0, volume=2000.0):
    rows = []
    for i in range(n):
        rows.append({
            "date": f"202611{(i % 28) + 1:02d}",
            "open": close,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
            "volume": volume,
        })
    return pd.DataFrame(rows)


def _res(**kwargs):
    base = dict(
        mode="FALLBACK_VPA",
        direction=None,
        invalidation_price=None,
        trailing_stop=None,
        stage_label="三重頂",
        major_pivots=[],
        targets={},
        structure_role="UNSET",
        mtf_60_dir="",
        bars60=[],
        prev_day_primary=None,
        post_break={},
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def test_align_levels_rejects_prices_on_the_wrong_side_of_close():
    bull = align_levels(100.0, 108.0, 92.0, bull=True)
    assert bull["defense_px"] == 92.0
    assert bull["invalidation_px"] == 92.0
    assert bull["defense_px"] <= 100.0
    none = align_levels(100.0, 108.0, 112.0, bull=True)
    assert none["defense_px"] is None
    assert none["invalidation_px"] is None
    bear = align_levels(100.0, 92.0, 108.0, bull=False)
    assert bear["defense_px"] == 108.0
    assert bear["invalidation_px"] == 108.0


def test_box_range_uses_winning_pattern_floor_and_box_top():
    df = _bars(close=78.3)
    scan = {
        "primary": {
            "code": "BOX_RANGE",
            "direction": "both",
            "tier": "core_v1",
            "defense_level": 73.4,
            "invalidation_level": 71.9,
            "neckline": 80.2,
            "confirm": 80.2,
            "price_confirmed": False,
        },
        "alternatives": [],
        "elim_rows": [
            {"code": "TRIPLE_TOP", "tier": "core_v1", "defense_level": 79.0, "invalidation_level": 79.0, "neckline": 76.0},
            {"code": "BOX_RANGE", "tier": "core_v1", "defense_level": 73.4, "invalidation_level": 71.9, "neckline": 80.2, "confirm": 80.2},
        ],
    }
    verdict = resolve_single_verdict(
        _res(invalidation_price=79.0, trailing_stop=73.4),
        df, scan, "NO_CLEAR_STRUCTURE",
        defense=79.0, invalidation=79.0, market="TWSE",
    )
    assert verdict["primary_code"] == "BOX_RANGE"
    assert verdict["invalidation_px"] <= verdict["defense_px"] <= 78.3
    assert verdict["defense_px"] == 73.4
    assert verdict["primary_name_zh"] == "區間箱型"
    assert verdict["summary_1line"] == "區間箱型"
    stage = confirm_stage("BOX_RANGE", "both", df, scan, {}, "TWSE")
    assert stage["confirm_px"] == 80.2


def test_nonwave_down_breakout_does_not_use_overhead_defense():
    df = _bars(close=3630.0)
    df.loc[df.index[-1], "low"] = 3570.0
    scan = {"primary": None, "alternatives": [], "elim_rows": []}
    verdict = resolve_single_verdict(
        _res(invalidation_price=3115.0),
        df, scan, "APPROACHING_DOWN_BREAKOUT",
        defense=4130.0, invalidation=3115.0, market="TWSE",
    )
    assert verdict["primary_code"] == "APPROACHING_DOWN_BREAKOUT"
    assert verdict["defense_px"] is not None
    assert verdict["invalidation_px"] <= verdict["defense_px"] <= 3630.0


def test_shadow_levels_do_not_enter_gap_exhaustion_verdict():
    df = _bars(close=106.5)
    scan = {
        "primary": {
            "code": "GAP_EXHAUSTION",
            "direction": "bull",
            "tier": "core_v1",
            "defense_level": 101.0,
            "invalidation_level": 101.0,
            "neckline": 101.0,
            "price_confirmed": True,
            "confirmed": True,
        },
        "alternatives": [],
        "elim_rows": [
            {"code": "GAP_EXHAUSTION", "tier": "core_v1", "defense_level": 101.0, "invalidation_level": 101.0, "neckline": 101.0, "price_confirmed": True},
            {"code": "BROADENING", "tier": "shadow_only", "defense_level": 87.5, "invalidation_level": 85.75, "neckline": 90.0},
        ],
    }
    verdict = resolve_single_verdict(
        _res(invalidation_price=85.75, trailing_stop=87.5),
        df, scan, "TREND_DRIFT",
        defense=87.5, invalidation=85.75, market="TWSE",
    )
    assert verdict["primary_code"] == "GAP_EXHAUSTION"
    assert verdict["launch_allowed"] is False
    assert verdict["direction"] is None
    assert verdict["defense_px"] == 101.0
    assert verdict["invalidation_px"] == 101.0
    assert verdict["defense_px"] != 87.5
    assert "竭盡缺口" in str(verdict["risk_note"])
    scanned = scan_patterns_v1(df)
    assert (scanned.get("primary") or {}).get("tier") != "shadow_only"


def test_summary_follows_winning_code_and_box_name():
    assert primary_name_zh("BOX_RANGE") == "區間箱型"
    assert primary_name_zh("BOX_DISTRIBUTION") == "高檔出貨箱"
    assert primary_name_zh("POST_BREAK_UNDECIDED") == "有效破位・方向未定"
    blob = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (
            ROOT / "chart_patterns.py",
            ROOT / "single_verdict.py",
            ROOT / "chart_payload_v2.py",
            ROOT / "headless_core.py",
        )
    )
    assert "兩分盤箱型" not in blob
    assert "區間箱型" in blob


def test_frozen_separate_defense_keeps_invalidation():
    df = _bars(close=29.7)
    df.loc[df.index[-1], "low"] = 28.55
    defense, invalidation, note = separate_defense(
        df, 29.4, 29.4, bull=True, market="EM", primary_code="LIQUIDITY_FROZEN",
    )
    assert defense == 29.4
    assert invalidation == 29.4
    assert note is None
    kept = separate_defense(df, 29.4, 29.4, bull=True, market="", primary_code="INSUFFICIENT_DATA")
    assert kept[1] == 29.4


def test_scanner_gate_blocks_risk_codes_and_inverted_levels():
    assert bear_conflict_reason({"primary_code": "BOX_DISTRIBUTION", "direction": None})
    assert bear_conflict_reason({"primary_code": "POST_BREAK_UNDECIDED", "direction": None})
    assert bear_conflict_reason({"primary_code": "GAP_EXHAUSTION", "direction": None})
    excluded = {}
    conflicts = []
    kept = _drop_payload_conflicts(
        [
            {"symbol": "2330", "primary_code": "IMPULSE_BULL", "direction": "bull", "entry_ref_px": 100.0, "defense_px": 96.0, "invalidation_px": 94.0, "confirm_px": 104.0, "trigger_mode": "intraday_alert"},
            {"symbol": "1101", "primary_code": "IMPULSE_BULL", "direction": "bull", "entry_ref_px": 100.0, "defense_px": 108.0, "invalidation_px": 94.0, "confirm_px": 104.0, "trigger_mode": "intraday_alert"},
        ],
        conflicts,
        excluded,
    )
    assert [row["symbol"] for row in kept] == ["2330"]
    assert all(row["invalidation_px"] <= row["defense_px"] <= row["entry_ref_px"] for row in kept)


def test_pierced_far_close_is_not_approaching_breakout():
    rows = []
    for i in range(40):
        mid = 300.0 - i * 0.35
        rows.append({"date": f"202610{i+1:02d}" if i < 9 else f"202611{i-8:02d}", "open": mid, "high": mid + 1.2, "low": mid - 1.2, "close": mid, "volume": 3000})
    frame = pd.DataFrame(rows)
    fit = rail_fit(frame)
    frame.loc[frame.index[-1], "high"] = fit["up_px"] + 1.0
    frame.loc[frame.index[-1], "close"] = fit["up_px"] * 0.88
    frame.loc[frame.index[-1], "low"] = fit["up_px"] * 0.86
    frame.loc[frame.index[-1], "open"] = fit["up_px"] * 0.95
    assert classify_nonwave(frame) != "APPROACHING_DOWN_BREAKOUT"


def test_confirm_stage_wording_and_volume_gate():
    rows = []
    for i in range(30):
        rows.append({"date": f"202611{i+1:02d}", "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5, "volume": 1000.0})
    frame = pd.DataFrame(rows)
    frame.loc[frame.index[-1], "close"] = 120.0
    frame.loc[frame.index[-1], "open"] = 119.0
    frame.loc[frame.index[-1], "volume"] = 1000.0
    index_stage = confirm_stage("APPROACHING_DOWN_BREAKOUT", None, frame, {"primary": None}, {}, "TWII", vol_reliable=True)
    assert "觀察成交金額放大" in index_stage["confirm_reason"]
    assert "帶量" not in index_stage["confirm_reason"]
    disp = confirm_stage("APPROACHING_DOWN_BREAKOUT", None, frame, {"primary": None}, {}, "TWSE", vol_reliable=False, disposition=True)
    assert disp["confirm_reason"] == "收盤實體站穩壓力軌"
    thin = confirm_stage("APPROACHING_DOWN_BREAKOUT", None, frame, {"primary": None}, {}, "TWSE", vol_reliable=True)
    if thin["confirm_px"] and float(frame["close"].iloc[-1]) >= float(thin["confirm_px"]):
        assert thin["trigger_mode"] != "close_confirmed"
    frame.loc[frame.index[-1], "volume"] = 2000.0
    thick = confirm_stage("APPROACHING_DOWN_BREAKOUT", None, frame, {"primary": None}, {}, "TWSE", vol_reliable=True)
    if thick["confirm_px"] and float(frame["close"].iloc[-1]) >= float(thick["confirm_px"]):
        assert thick["trigger_mode"] == "close_confirmed"


@pytest.mark.skipif(not DB.exists(), reason="no quote db")
def test_live_20261218_contract_symbols():
    for symbol in ("9911", "9917", "1210", "2454"):
        item = _live_payload(symbol)
        close = item["levels"]["entry_ref_px"]
        defense = item["levels"]["defense_px"]
        invalidation = item["levels"]["invalidation_px"]
        assert invalidation <= defense <= close
        if item["verdict"]["primary_code"] == "BOX_RANGE":
            assert close < item["levels"]["confirm_px"]
            assert item["verdict"]["primary_name_zh"] == "區間箱型"
            assert item["verdict"]["summary_1line"] == "區間箱型"
    gap = _live_payload("2548")
    assert gap["verdict"]["primary_code"] == "GAP_EXHAUSTION"
    assert gap["verdict"]["launch_allowed"] is False
    assert gap["levels"]["defense_px"] == gap["levels"]["invalidation_px"]
    shadow_prices = set()
    for row in gap["verdict"].get("shadow_elim_rows") or []:
        shadow_prices.add(row.get("defense_level"))
        shadow_prices.add(row.get("invalidation_level"))
    assert gap["levels"]["defense_px"] not in shadow_prices
    assert gap["levels"]["invalidation_px"] not in shadow_prices
    frozen = _live_payload("1260")
    assert frozen["verdict"]["primary_code"] == "LIQUIDITY_FROZEN"
    assert frozen["levels"]["defense_px"] == 29.4
    assert frozen["levels"]["invalidation_px"] == 29.4
    for symbol, banned in (
        ("9911", "三重頂"),
        ("5471", "破底翻觀察"),
        ("2425", "APPROACHING_DOWN_BREAKOUT"),
        ("2317", "破底翻觀察"),
        ("7717", "上升楔形"),
        ("8046", "下降楔形"),
        ("2383", "破底非對稱"),
    ):
        item = _live_payload(symbol)
        assert banned not in str(item["verdict"]["summary_1line"])
        assert item["verdict"]["summary_1line"] == item["verdict"]["primary_name_zh"]
        assert item["verdict"]["primary_name_zh"] != item["verdict"]["primary_code"]
