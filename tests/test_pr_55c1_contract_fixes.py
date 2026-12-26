# -*- coding: utf-8 -*-
"""PR 5.5C-1：空方未破確認價、填息當期比、中繼箱 15m、60m 近窗、處置新制二度警戒。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import chart_payload_v2 as cpv2
from main_force_intent import build_stage_adaptive_intent
from single_verdict import _raw_level, resolve_single_verdict
from terminal_v2_api import _bear_hold
from wave_confirm_60m import core_swings

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "wayne_market.db"


def _dates(n: int, start: str = "2026-01-02") -> list:
    return [d.strftime("%Y%m%d") for d in pd.bdate_range(start, periods=n)]


def _res(**over):
    base = dict(
        structure_role="UNSET", c_follow="", major_pivots=[], targets={}, mode="FALLBACK",
        invalidation_price=None, post_break={}, mtf_60_dir=None, bars60=None,
    )
    base.update(over)
    return SimpleNamespace(**base)


def _vtop_frame(*, close: float, low20: float = 260.0, n: int = 40) -> pd.DataFrame:
    dates = _dates(n)
    body = max(close, low20) + 20.0
    rows = []
    for i in range(n - 1):
        lo = low20 if i == 8 else body - 1.0
        rows.append({
            "date": dates[i], "open": body, "high": body + 2.0, "low": lo, "close": body, "volume": 4000.0,
        })
    last_low = close if close <= low20 else max(low20 + 1.0, close - 4.0)
    rows.append({
        "date": dates[-1], "open": close + 1.0, "high": close + 2.0,
        "low": last_low, "close": close, "volume": 4000.0,
    })
    return pd.DataFrame(rows)


def _vtop_scan(neck: float = 300.0) -> dict:
    return {
        "primary": {
            "code": "V_TOP", "direction": "bear", "tier": "core_v1",
            "confirmed": True, "price_confirmed": True, "neckline": neck,
        },
        "alternatives": [], "elim_rows": [],
    }


def _vtop_verdict(close: float, **kw):
    df = _vtop_frame(close=close, **kw)
    return resolve_single_verdict(
        _res(), df, _vtop_scan(), "NO_CLEAR_STRUCTURE",
        defense=290.0, invalidation=310.0, market="TWSE",
    ), df


def test_bear_unbroken_confirm_downgrades_match_status():
    open_v, df_open = _vtop_verdict(270.0)
    assert float(df_open["close"].iloc[-1]) == 270.0
    assert open_v["direction"] == "bear"
    assert open_v["match_status"] == "open"
    broken, df_broken = _vtop_verdict(250.0, low20=250.0)
    assert float(df_broken["close"].iloc[-1]) == 250.0
    assert broken["match_status"] == "confirmed"


def test_bear_unbroken_confirm_copy_omits_broken_text():
    payload = {
        "meta": {"market": "TWSE"},
        "verdict": {"match_status": "open", "direction": "bear"},
        "levels": {"confirm_px": 260.0, "defense_px": 280.0},
    }
    text = _bear_hold(payload, 270.0) or ""
    assert "已破確認價" not in text
    payload["verdict"]["match_status"] = "confirmed"
    hit = _bear_hold(payload, 250.0) or ""
    assert "已破確認價" in hit


def test_fill_window_raw_uses_asof_ratio_on_cross_era():
    frame = pd.DataFrame({
        "date": ["20260921", "20261224"],
        "close": [2060.0, 2120.0],
        "raw_close": [1960.0, 2120.0],
        "high": [2070.0, 2130.0],
        "low": [2050.0, 2110.0],
    })
    raw = _raw_level(frame, 2060.0, "TWSE")
    assert raw != 1960.0
    assert abs(float(raw) - 2060.0) < 1.0
    conf = cpv2._confirm_raw(frame, 2060.0, "TWSE")
    assert conf != 1960.0
    assert abs(float(conf) - 2060.0) < 1.0


def test_fill_window_same_era_keeps_analog_ratio():
    frame = pd.DataFrame({
        "date": ["20261220", "20261224"],
        "close": [19.85, 17.65],
        "raw_close": [19.85, 17.65],
        "high": [20.0, 17.9],
        "low": [19.7, 17.55],
    })
    assert _raw_level(frame, 19.85, "TWSE") == 19.85
    assert cpv2._confirm_raw(frame, 19.45, "TWSE") == 19.45


def test_subwave_trim_blocks_range_and_both_allows_impulse_bull():
    sub9 = {"subwave_tf": "15m", "subwave_segments_count": 9}
    sub5 = {"subwave_tf": "15m", "subwave_segments_count": 5}
    kw = dict(disposition=False, frozen=False)
    assert cpv2.subwave_15m_trim_observation(sub9, direction="both", primary_code="BOX_CONTINUATION", **kw) is False
    assert cpv2.subwave_15m_trim_observation(sub9, direction="bull", primary_code="BOX_CONTINUATION", **kw) is False
    assert cpv2.subwave_15m_trim_observation(sub9, direction="bull", primary_code="WEDGE_FALLING", **kw) is False
    assert cpv2.subwave_15m_trim_observation(sub9, direction="bull", primary_code="RANGE_CHOP", **kw) is False
    assert cpv2.subwave_15m_trim_observation(sub5, direction="bull", primary_code="IMPULSE_BULL", **kw) is True
    assert cpv2.subwave_15m_trim_observation(sub5, direction="bear", primary_code="IMPULSE_BULL", **kw) is False


def _swing_60m_bars(days: int = 18) -> list:
    clocks = ["0900", "1000", "1100", "1200", "1300"]
    bars = []
    px = 200.0
    for d in range(days):
        day = 20261201 + d
        up = d % 2 == 0
        for clock in clocks:
            if up:
                o, h, lo, c = px, px * 1.10, px * 0.99, px * 1.08
            else:
                o, h, lo, c = px, px * 1.01, px * 0.90, px * 0.92
            bars.append({"t": f"{day}{clock}", "o": o, "h": h, "l": lo, "c": c, "v": 10.0})
            px = c
    return bars


def test_core_swings_keep_recent_eight_and_start_label():
    bars = _swing_60m_bars()
    swings = core_swings(bars, pct=0.04)
    assert swings
    assert len(swings) <= 8
    assert swings[0]["label"].startswith("起點 ")
    assert not swings[0]["label"].startswith("a ")
    kinds = [m["kind"] for m in swings]
    assert all(kinds[i] != kinds[i + 1] for i in range(len(kinds) - 1))
    last_day = int(str(swings[-1]["t"])[:8])
    assert last_day >= 20261210
    first_day = int(str(swings[0]["t"])[:8])
    assert last_day >= first_day


def test_disposition_second_alert_new_and_old_rules():
    df = pd.DataFrame({
        "date": _dates(40),
        "open": [80.0] * 40, "high": [81.0] * 40, "low": [79.0] * 40,
        "close": [80.0] * 40, "volume": [2000.0] * 40,
    })
    repeat = build_stage_adaptive_intent(
        df, is_disposition=True, disposition_interval_min=2, disposition_reason="再次處置",
    )
    assert "disposition_20m_alert" in repeat["tags"]
    assert "再次處置（2 分盤全額圈存）二度警戒・優先風控" in repeat["diagnosis_zh"]
    first = build_stage_adaptive_intent(
        df, is_disposition=True, disposition_interval_min=2, disposition_reason="首次處置",
    )
    assert "disposition_20m_alert" not in first["tags"]
    assert "二度警戒" not in first["diagnosis_zh"]
    old5 = build_stage_adaptive_intent(
        df, is_disposition=True, disposition_interval_min=5, disposition_reason=None,
    )
    assert "disposition_20m_alert" not in old5["tags"]
    old20 = build_stage_adaptive_intent(
        df, is_disposition=True, disposition_interval_min=20, disposition_reason=None,
    )
    assert "disposition_20m_alert" in old20["tags"]
    assert "20 分盤二度警示・優先警戒" in old20["diagnosis_zh"]


def _have_as_of(symbol: str, as_of: str) -> bool:
    if not DB.exists():
        return False
    import sqlite3

    tables = (("daily_quotes", "stock_id"), ("emerging_quotes", "stock_id"), ("index_daily", "symbol"))
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, col in tables:
            if table not in have:
                continue
            if con.execute(f"SELECT 1 FROM {table} WHERE {col}=? AND date=?", (symbol, as_of)).fetchone():
                return True
    finally:
        con.close()
    return False


def _live(symbol: str, as_of: str):
    if not _have_as_of(symbol, as_of):
        pytest.skip(f"{symbol} 缺 {as_of} 官方柱")
    return cpv2.build_chart_payload_v2(symbol, as_of, db_path=str(DB))


@pytest.mark.production_db
def test_live_2408_unbroken_confirm_and_recent_60m():
    p = _live("2408", "20261224")
    assert p["verdict"]["match_status"] == "open"
    pres = __import__("terminal_v2_api").build_presentation_model(p)
    blob = str(pres.get("discipline_1line") or {})
    assert "已破確認價 260" not in blob
    segs = [s for s in p.get("overlay_segments") or [] if s.get("source_tf") == "60m"]
    if segs:
        last = max(str(s.get("end_date") or "") for s in segs)
        assert last >= "20261217"


@pytest.mark.production_db
def test_live_2330_fill_window_raw_and_no_15m_trim():
    p = _live("2330", "20261224")
    lv = p["levels"]
    if p["meta"].get("in_fill_window") and lv.get("defense_raw") is not None and lv.get("defense_px") is not None:
        if abs(float(lv["defense_px"]) - 2060.0) <= 1.0:
            assert abs(float(lv["defense_raw"]) - 1960.0) > 1.0
        assert abs(float(lv["defense_raw"]) - float(lv["defense_px"])) < 5.0
    assert p["structure_observations"]["subwave_15m_trim_hint"] is False
    if str(p["verdict"].get("primary_code") or "").startswith("BOX_"):
        assert p["verdict"].get("direction") in ("both", None, "bull", "bear")


@pytest.mark.production_db
def test_live_7717_second_disposition_alert():
    p = _live("7717", "20261224")
    info = p["meta"].get("disposition_info") or {}
    intent = p.get("main_force_intent") or {}
    if info.get("match_interval_min") == 2 and "再次" in str(info.get("reason") or ""):
        assert "disposition_20m_alert" in (intent.get("tags") or [])
        assert "再次處置" in str(intent.get("diagnosis_zh") or "")
