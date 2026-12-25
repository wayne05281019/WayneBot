# -*- coding: utf-8 -*-
"""情境預估波浪邊界＋洞燭雷達計分壓力題（合成資料，不靠實盤庫）。"""
from __future__ import annotations

from typing import List

import numpy as np
import pandas as pd

from chart_patterns import scan_patterns_v1
from elliott_wave_engine import analyze_wave_structure


def _frame(px: List[float], vol: List[float] | None = None) -> pd.DataFrame:
    dates = pd.bdate_range("2025-06-01", periods=len(px))
    vols = vol or [3000.0] * len(px)
    return pd.DataFrame(
        {
            "date": dates,
            "open": px,
            "high": [c * 1.01 for c in px],
            "low": [c * 0.99 for c in px],
            "close": px,
            "volume": vols,
        }
    )


def expanded_flat_trap_df() -> pd.DataFrame:
    """第 3 浪後擴張平台：b 微幅創新高誘多，c 殺破第 1 浪高點。"""
    px = (
        list(np.linspace(50, 80, 16))
        + list(np.linspace(80, 60, 10))
        + list(np.linspace(60, 120, 20))
        + list(np.linspace(120, 100, 8))
        + list(np.linspace(100, 123, 8))
        + list(np.linspace(123, 74, 14))
    )
    vol = [3000.0] * len(px)
    vol[len(px) - 20] = 15000.0
    return _frame(px, vol)


def gap_rally_df() -> pd.DataFrame:
    """第 3 浪連續跳空急拉、內部無 >2% 回檔。"""
    closes = list(np.linspace(50, 70, 14)) + list(np.linspace(70, 60, 8))
    rows = []
    for c in closes:
        rows.append((c, c * 1.01, c * 0.99, c))
    c = closes[-1]
    for _ in range(14):
        o = c * 1.055
        nc = o * 1.01
        rows.append((o, nc * 1.003, o, nc))
        c = nc
    for c2 in np.linspace(c, c * 0.86, 8):
        rows.append((c2, c2 * 1.01, c2 * 0.99, c2))
    for c3 in np.linspace(c * 0.86, c * 0.88, 4):
        rows.append((c3, c3 * 1.01, c3 * 0.99, c3))
    dates = pd.bdate_range("2025-06-01", periods=len(rows))
    return pd.DataFrame(
        {
            "date": dates,
            "open": [r[0] for r in rows],
            "high": [r[1] for r in rows],
            "low": [r[2] for r in rows],
            "close": [r[3] for r in rows],
            "volume": [3000.0] * len(rows),
        }
    )


def bear_w4_breach_df() -> pd.DataFrame:
    """空頭 (0)→(3) 後反彈站回第 1 浪低點之上。"""
    px = (
        list(np.linspace(120, 90, 16))
        + list(np.linspace(90, 110, 10))
        + list(np.linspace(110, 60, 20))
        + list(np.linspace(60, 96, 14))
        + list(np.linspace(96, 93, 4))
    )
    return _frame(px)


def test_expanded_flat_trap_degrades_to_box():
    df = expanded_flat_trap_df()
    res = analyze_wave_structure(df, "T004", "擴張平台陷阱")
    # 掃描器主型態是測量缺口時由第三層接手，不再落到黃金比例箱型；題旨仍是不得硬套推動浪。
    assert res.mode == "CHART_PATTERN"
    assert res.chart_pattern.code == scan_patterns_v1(df)["primary"]["code"] == "GAP_MEASURING"
    assert "W5_0.618x" not in res.targets
    assert res.vol_zone is not None


def test_gap_rally_keeps_impulse_and_honest_w3():
    res = analyze_wave_structure(gap_rally_df(), "T005", "跳空急拉")
    assert res.mode == "IMPULSE_BULL"
    w3 = [lr for lr in res.all_leg_reports if "第 3" in lr.wave_name][0]
    assert not w3.sub_waves
    assert "單邊急拉" in w3.structure_note


def test_bear_w4_breach_cancels_bear_impulse():
    res = analyze_wave_structure(bear_w4_breach_df(), "T006", "空頭失效")
    assert res.mode != "IMPULSE_BEAR"
    assert "第 5 浪" not in res.detailed_report_text


def test_intersection_empty_for_unrelated(tmp_path, monkeypatch):
    import theme_consensus as tc

    fake = {
        "2881": [],
        "2603": [{"concept_code": "CONCEPT_SHIPPING", "concept_name": "航運", "purity_grade": "A"}],
        "2002": [{"concept_code": "CONCEPT_STEEL", "concept_name": "鋼鐵", "purity_grade": "A"}],
    }
    monkeypatch.setattr(tc, "concepts_for_stock", lambda db, sid: fake.get(sid, []))
    assert tc.intersection_concepts_for_stocks("x.db", ["2881", "2603", "2002"]) == []


def test_intersection_skips_partial_and_catchall(monkeypatch):
    import theme_consensus as tc

    trad = {"concept_code": "CONCEPT_DEFENSIVE_TRAD", "concept_name": "防禦型傳產", "purity_grade": "A"}
    fake = {"2881": [trad], "2603": [], "2002": [trad]}
    monkeypatch.setattr(tc, "concepts_for_stock", lambda db, sid: fake.get(sid, []))
    assert tc.intersection_concepts_for_stocks("x.db", ["2881", "2603", "2002"]) == []
    fake["2603"] = [trad]
    assert tc.intersection_concepts_for_stocks("x.db", ["2881", "2603", "2002"]) == []


def test_live_ignite_beats_limit_up_lock(monkeypatch):
    import biaoke_field_scan as bfs

    bars = [(f"202612{d:02d}", 101.0, 99.0, 100.0, 1000.0) for d in range(1, 26)]
    monkeypatch.setattr(bfs, "_bars", lambda db, sid, cap: list(bars))
    monkeypatch.setattr(bfs, "_inst_nets", lambda db, sid, cap, n=5: [])
    monkeypatch.setattr(bfs, "_wave_bonus", lambda rows, st: (0.0, ""))
    meta = {"purity_grade": "A", "capital_twd": 6e8, "name": "測"}
    qa = {"close": 103.8, "high": 104.0, "low": 100.5, "volume": 900.0,
          "change_pct": 3.8, "est_volr": 1.8}
    qb = {"close": 109.8, "high": 109.8, "low": 104.0, "volume": 3000.0,
          "change_pct": 9.8, "est_volr": 6.2}
    a = bfs._score_theme_member("x.db", {**meta, "stock_id": "A001"}, cap="20261209", live_quote=qa)
    b = bfs._score_theme_member("x.db", {**meta, "stock_id": "B001"}, cap="20261209", live_quote=qb)
    assert a["score"] > b["score"]
    assert "盤中剛點火" in a["reason"] and "1.8倍" in a["reason"]
    assert "漲停鎖死" in b["reason"]
