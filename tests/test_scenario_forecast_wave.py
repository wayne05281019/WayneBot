# -*- coding: utf-8 -*-
"""情境預估波浪引擎：推動浪／箱型降級／圖軸不重疊。"""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pandas as pd

from elliott_wave_engine import (
    ENGINE_VERSION,
    analyze_wave_structure,
    render_wave_forecast_chart,
)
from scenario_forecast_chart import (
    _SF_MEMO_TAG,
    _scenario_memo_key,
    clear_scenario_forecast_memo,
)


def _impulse_df() -> pd.DataFrame:
    """合成通過鐵律的多頭五浪骨架（落在近 90 交易日錨定窗內）。"""
    px = (
        list(np.linspace(50, 80, 18))  # 0→1
        + list(np.linspace(80, 55, 14))  # 1→2 deep
        + list(np.linspace(55, 120, 24))  # 2→3
        + list(np.linspace(120, 100, 16))  # 3→4 shallow > W1 high
        + list(np.linspace(100, 105, 12))
    )
    dates = pd.bdate_range("2025-06-01", periods=len(px))
    rows = []
    for i, c in enumerate(px):
        rows.append(
            {
                "date": dates[i],
                "open": float(c),
                "high": float(c) * 1.01,
                "low": float(c) * 0.99,
                "close": float(c),
                "volume": 3000.0,
            }
        )
    return pd.DataFrame(rows)


def _box_df(n: int = 80) -> pd.DataFrame:
    """橫盤箱型 → FALLBACK_FIB_BOX。"""
    rng = np.random.default_rng(7)
    base = 55.0
    closes = base + rng.normal(0, 0.8, size=n).cumsum() * 0.05
    closes = np.clip(closes, base - 3, base + 3)
    dates = pd.bdate_range("2025-08-01", periods=n)
    rows = []
    for i, c in enumerate(closes):
        rows.append(
            {
                "date": dates[i],
                "open": float(c),
                "high": float(c) + 0.6,
                "low": float(c) - 0.6,
                "close": float(c),
                "volume": 1800,
            }
        )
    return pd.DataFrame(rows)


def test_impulse_bull_micro_report_and_chart(tmp_path: Path):
    df = _impulse_df()
    res = analyze_wave_structure(df, "7717", "萊德光電")
    assert res.mode == "IMPULSE_BULL"
    assert "第 1 大浪" in res.detailed_report_text
    assert "細微波" in res.detailed_report_text
    assert res.targets.get("W5_0.618x")
    assert res.invalidation_price is not None
    assert "推論非買訊" in res.detailed_report_text or "非買訊" in res.confidence_note

    out = str(tmp_path / "7717_sf.png")
    painted = render_wave_forecast_chart(
        df, res, stock_id="7717", stock_name="萊德光電", out_path=out
    )
    assert painted and os.path.isfile(painted)
    assert os.path.getsize(painted) > 20_000
    from PIL import Image

    im = Image.open(painted)
    w, h = im.size
    assert w >= 1800 and h >= 1200
    # 複製到 artifacts 供驗收
    art = "/opt/cursor/artifacts/7717_scenario_forecast_wave.png"
    try:
        os.makedirs("/opt/cursor/artifacts", exist_ok=True)
        im.save(art)
    except Exception:
        pass


def test_sideways_fallback_fib_box():
    res = analyze_wave_structure(_box_df(80), "9999", "橫盤測試")
    assert res.mode == "FALLBACK_FIB_BOX"
    assert "箱" in res.title_badge or "黃金分割" in res.detailed_report_text
    assert "1-2-3-4-5" in res.detailed_report_text or "不強" in res.detailed_report_text
    assert res.vol_zone is not None
    assert "爆量" in res.detailed_report_text


def _bear_df() -> pd.DataFrame:
    px = (
        list(np.linspace(120, 90, 16))
        + list(np.linspace(90, 110, 12))
        + list(np.linspace(110, 60, 22))
        + list(np.linspace(60, 78, 14))
        + list(np.linspace(78, 74, 8))
    )
    dates = pd.bdate_range("2025-06-01", periods=len(px))
    rows = []
    for c in px:
        rows.append(
            {
                "date": dates[len(rows)],
                "open": float(c),
                "high": float(c) * 1.01,
                "low": float(c) * 0.99,
                "close": float(c),
                "volume": 3000.0,
            }
        )
    return pd.DataFrame(rows)


def test_bear_impulse_mode():
    res = analyze_wave_structure(_bear_df(), "0000", "空頭樣本")
    assert res.mode == "IMPULSE_BEAR"
    assert "空頭" in res.detailed_report_text
    assert res.invalidation_price is not None


def test_bear_five_done_turns_bottom_abc():
    px = (
        list(np.linspace(200, 150, 16))
        + list(np.linspace(150, 180, 10))
        + list(np.linspace(180, 100, 20))
        + list(np.linspace(100, 125, 8))
        + list(np.linspace(125, 80, 12))
        + list(np.linspace(80, 120, 10))
        + list(np.linspace(120, 98, 8))
        + [100.0, 101.0]
    )
    dates = pd.bdate_range("2025-06-01", periods=len(px))
    df = pd.DataFrame(
        {
            "date": dates,
            "open": px,
            "high": [c * 1.01 for c in px],
            "low": [c * 0.99 for c in px],
            "close": px,
            "volume": [3000.0] * len(px),
        }
    )
    res = analyze_wave_structure(df, "0001", "空頭走完")
    assert res.mode == "BOTTOM_ABC_BOUNCE"
    assert res.invalidation_price == min(p.price for _, p in res.major_pivots)
    assert "B回測 0.618" in res.fib_levels
    assert "空頭五浪已於" in res.detailed_report_text
    assert any(lbl == "B" for lbl, _ in res.major_pivots)


def test_7717_live_bars_impulse_not_box():
    """實盤 7717 必須推進浪，不可降級箱型。庫不在時跳過。"""
    import sqlite3

    db = "data/wayne_market.db"
    if not os.path.isfile(db):
        return
    con = sqlite3.connect(db)
    try:
        df = pd.read_sql_query(
            "SELECT date, open, high, low, close, volume FROM daily_quotes "
            "WHERE stock_id='7717' ORDER BY date",
            con,
        )
    finally:
        con.close()
    if len(df) < 80:
        return
    res = analyze_wave_structure(df, "7717", "萊德光電")
    assert res.mode == "IMPULSE_BULL"
    assert "第 4" in res.detailed_report_text
    assert "細微波" in res.detailed_report_text


def test_scenario_memo_includes_engine_version():
    clear_scenario_forecast_memo()
    key = _scenario_memo_key("7717", "/tmp/no.db", None)
    assert _SF_MEMO_TAG in key
    assert any("ew-v3" in str(x) for x in key)
    assert "ew-v3" in _SF_MEMO_TAG


def test_box_uses_post_bottom_range_when_far_from_old_high():
    px = (
        list(np.linspace(100, 102, 20))
        + list(np.linspace(102, 60, 25))
        + list(np.linspace(60, 75, 8))
        + list(np.linspace(75, 66, 6))
    )
    dates = pd.bdate_range("2025-06-01", periods=len(px))
    df = pd.DataFrame(
        {
            "date": dates,
            "open": px,
            "high": [c * 1.01 for c in px],
            "low": [c * 0.99 for c in px],
            "close": px,
            "volume": [3000.0] * len(px),
        }
    )
    from elliott_wave_engine import _fallback_fib_box

    res = _fallback_fib_box(df, "0002", "破底後", reason="測試")
    assert "見底後活躍" in res.detailed_report_text
    assert res.fib_levels["箱頂壓力 (1.00)"] < 80
