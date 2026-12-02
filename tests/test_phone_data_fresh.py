# -*- coding: utf-8 -*-
"""話筒交易資料新鮮度：落後 fuse_end 必須標出；VIX-only 不准假偏空。"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

from phone_data_fresh import desk_freshness, lag_line_for_phone


_TP = ZoneInfo("Asia/Taipei")


def _mk_quotes(db, day: str, n_tw: int = 900, n_two: int = 700, chips: bool = True):
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE IF NOT EXISTS daily_quotes ("
        "stock_id TEXT, date TEXT, market TEXT, open REAL, high REAL, low REAL, "
        "close REAL, volume REAL, foreign_net REAL, trust_net REAL, dealer_net REAL)"
    )
    for i in range(n_tw):
        fn = 10 if chips else 0
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (f"{1000+i}", day, "TW", 1, 1, 1, 1, 1, fn, 0, 0),
        )
    for i in range(n_two):
        fn = 10 if chips else 0
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (f"{2000+i}", day, "TWO", 1, 1, 1, 1, 1, fn, 0, 0),
        )
    con.commit()
    con.close()


def test_desk_freshness_flags_quote_and_chip_lag(tmp_path, monkeypatch):
    db = str(tmp_path / "f.db")
    _mk_quotes(db, "20261126", chips=True)
    # 法人停更舊日
    con = sqlite3.connect(db)
    con.execute(
        "UPDATE daily_quotes SET foreign_net=0, trust_net=0, dealer_net=0 "
        "WHERE date='20261126'"
    )
    for i in range(900):
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (f"3{i:03d}", "20261103", "TW", 1, 1, 1, 1, 1, 5, 0, 0),
        )
    for i in range(700):
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (f"4{i:03d}", "20261103", "TWO", 1, 1, 1, 1, 1, 5, 0, 0),
        )
    con.commit()
    con.close()

    monkeypatch.setattr(
        "trading_calendar.fuse_end_trading_date",
        lambda now=None: "20261201",
    )
    monkeypatch.setattr(
        "trading_calendar.tw_session_phase",
        lambda now=None: "after",
    )
    snap = desk_freshness(db, now=datetime(2026, 12, 2, 16, 0, tzinfo=_TP))
    assert snap["fuse_cap"] == "20261201"
    assert snap["quote_as"] == "20261126"
    assert snap["quote_lag"] is True
    assert snap["chip_lag"] is True
    assert lag_line_for_phone(snap)
    assert "現貨完整日" in snap["lag_html"]


def test_wave4_rs_marks_weak_vs_twii(tmp_path):
    from focus_wave4_desk import Wave4Row, _attach_rs_vs_bench

    db = str(tmp_path / "w.db")
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE index_daily (date TEXT, symbol TEXT, open REAL, high REAL, "
        "low REAL, close REAL, volume REAL)"
    )
    con.execute(
        "CREATE TABLE daily_quotes (stock_id TEXT, date TEXT, market TEXT, "
        "open REAL, high REAL, low REAL, close REAL, volume REAL, "
        "foreign_net REAL, trust_net REAL, dealer_net REAL)"
    )
    # 加權低在 11/20＝35000，今天 12/01＝45500 → +30%
    for d, lo, c in (
        ("20261120", 35000, 36000),
        ("20261126", 38000, 39000),
        ("20261201", 44000, 45500),
    ):
        con.execute(
            "INSERT INTO index_daily VALUES (?,?,?,?,?,?,?)",
            (d, "TWII", c, c, lo, c, 1),
        )
    # 弱股：同日起只漲 10%
    con.execute(
        "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("9999", "20261120", "TW", 100, 100, 100, 100, 1, 0, 0, 0),
    )
    con.execute(
        "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("9999", "20261201", "TW", 110, 110, 110, 110, 1, 0, 0, 0),
    )
    # 台積對照
    con.execute(
        "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("2330", "20261120", "TW", 1000, 1000, 1000, 1000, 1, 0, 0, 0),
    )
    con.execute(
        "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("2330", "20261201", "TW", 1300, 1300, 1300, 1300, 1, 0, 0, 0),
    )
    con.commit()
    con.close()

    con = sqlite3.connect(db)
    row = Wave4Row(
        stock_id="9999",
        stock_name="弱股",
        market="TW",
        close=110.0,
    )
    _attach_rs_vs_bench(con, row, lookback=10)
    con.close()
    assert row.twii_from_low_pct is not None and row.twii_from_low_pct > 20
    assert row.from_low_pct is not None and abs(row.from_low_pct - 10.0) < 0.2
    assert row.weak_vs_bench is True
    assert row.vs_twii_pct is not None and row.vs_twii_pct < 0
