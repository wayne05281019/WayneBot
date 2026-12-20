# -*- coding: utf-8 -*-
"""as_of 截斷後不准套用尖端日之後的除權／啟發式。"""
from __future__ import annotations

import sqlite3

import pandas as pd

from ex_rights import ensure_ex_rights_table, upsert_heuristic_event
from wayne_navigator import normalize_ohlc


def test_normalize_ohlc_ignores_ex_after_series_tip(tmp_path):
    db = str(tmp_path / "t.db")
    ensure_ex_rights_table(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL)"
    )
    conn.execute("INSERT INTO daily_quotes VALUES ('20261103','3105',530,530,520,530,24060)")
    conn.execute("INSERT INTO daily_quotes VALUES ('20261106','3105',410,420,400,406,14814)")
    conn.commit()
    conn.close()
    # 未來啟發式（相對序列尖端 20260901）
    upsert_heuristic_event(db, "3105", "20261106", 0.7660377358490567, kind="啟發式")
    df = pd.DataFrame(
        [
            {
                "date": "20260901",
                "stock_id": "3105",
                "open": 448.5,
                "high": 492.0,
                "low": 444.0,
                "close": 492.0,
                "volume": 55247,
            },
            {
                "date": "20260902",
                "stock_id": "3105",
                "open": 484.0,
                "high": 492.0,
                "low": 468.0,
                "close": 469.5,
                "volume": 41055,
            },
        ]
    )
    # 只餵到 9/1：尖端之後的 11/6 啟發式不准改 9/1 收
    cut = df[df["date"] <= "20260901"].copy()
    adj, notes = normalize_ohlc(cut, db)
    assert float(adj.iloc[-1]["close"]) == 492.0
    assert not any("20261106" in str(n) for n in notes)

    # 序列含 11/6 跳空日才准套用
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS daily_quotes ("
        "stock_id TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL)"
    )
    conn.close()
    full = pd.DataFrame(
        [
            {
                "date": "20260901",
                "stock_id": "3105",
                "open": 448.5,
                "high": 492.0,
                "low": 444.0,
                "close": 492.0,
                "volume": 55247,
            },
            {
                "date": "20261103",
                "stock_id": "3105",
                "open": 530.0,
                "high": 530.0,
                "low": 520.0,
                "close": 530.0,
                "volume": 24060,
            },
            {
                "date": "20261106",
                "stock_id": "3105",
                "open": 410.0,
                "high": 420.0,
                "low": 400.0,
                "close": 406.0,
                "volume": 14814,
            },
        ]
    )
    adj2, notes2 = normalize_ohlc(full, db)
    hit = adj2[adj2["date"].astype(str) == "20260901"].iloc[0]
    assert abs(float(hit["close"]) - 492.0 * 0.7660377358490567) < 1e-6
    assert any("20261106" in str(n) for n in notes2)
