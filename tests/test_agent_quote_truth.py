# -*- coding: utf-8 -*-
import sqlite3
from pathlib import Path

import agent_quote_truth as aqt


def _mk_db(tmp_path: Path) -> str:
    db = tmp_path / "q.db"
    con = sqlite3.connect(str(db))
    con.execute(
        """
        CREATE TABLE daily_quotes(
          stock_id TEXT, date TEXT, open REAL, high REAL, low REAL,
          close REAL, volume REAL, pct_change REAL, stock_name TEXT
        )
        """
    )
    con.execute(
        "CREATE TABLE stock_universe(stock_id TEXT PRIMARY KEY, market_type TEXT)"
    )
    con.execute("INSERT INTO stock_universe VALUES ('2330','TW')")
    # stale only
    con.execute(
        "INSERT INTO daily_quotes VALUES ('2330','20261126',1,1,1,2145,1,0,'台積電')"
    )
    con.commit()
    con.close()
    return str(db)


def test_format_missing_refuses_fake(tmp_path):
    q = {
        "ok": False,
        "stock_id": "2330",
        "missing_zh": "無官方收",
        "fuse_end": "20261130",
    }
    s = aqt.format_quote_zh(q)
    assert "不准用本機舊收冒充" in s
    assert "2145" not in s


def test_format_ok_shows_asof_and_close():
    q = {
        "ok": True,
        "stock_id": "2330",
        "stock_name": "台積電",
        "as_of": "20261130",
        "open": 2225.0,
        "high": 2295.0,
        "low": 2205.0,
        "close": 2280.0,
        "volume": 67300,
        "pct_change": 4.59,
    }
    s = aqt.format_quote_zh(q)
    assert "2280" in s
    assert "11/30" in s
    assert "STOCK_DAY" in s


def test_heal_stock_official_monkeypatch(tmp_path, monkeypatch):
    db = _mk_db(tmp_path)

    def fake_fetch(sid, ym, market="TW", name="", tries=2):
        assert sid == "2330"
        return [
            {
                "date": "20261130",
                "stock_id": "2330",
                "stock_name": "台積電",
                "market": "TW",
                "open": 2225.0,
                "high": 2295.0,
                "low": 2205.0,
                "close": 2280.0,
                "volume": 67300,
                "pct_change": 4.59,
            }
        ]

    def fake_upsert(path, rows):
        con = sqlite3.connect(path)
        for r in rows:
            con.execute(
                "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    r["stock_id"],
                    r["date"],
                    r["open"],
                    r["high"],
                    r["low"],
                    r["close"],
                    r["volume"],
                    r["pct_change"],
                    r["stock_name"],
                ),
            )
        con.commit()
        con.close()
        return len(rows)

    monkeypatch.setattr("biaoke_walk.fetch_stock_month", fake_fetch)
    monkeypatch.setattr("biaoke_walk.upsert_fetched_quotes", fake_upsert)
    monkeypatch.setattr("biaoke_walk._market_of", lambda path, sid: "TW")
    monkeypatch.setattr(
        "trading_calendar.fuse_end_trading_date", lambda now=None: "20261130"
    )

    q = aqt.heal_stock_official("2330", db_path=db)
    assert q["ok"] is True
    assert q["as_of"] == "20261130"
    assert float(q["close"]) == 2280.0
    assert q["healed_rows"] >= 1
    assert "2280" in aqt.format_quote_zh(q)


def test_need_heal_when_db_stuck_before_fuse(tmp_path, monkeypatch):
    db = _mk_db(tmp_path)
    monkeypatch.setattr(
        "trading_calendar.fuse_end_trading_date", lambda now=None: "20261130"
    )
    assert aqt.need_heal_for_fuse(db, "2330", fuse_end="20261130") is True


def test_ensure_stocks_heals_stale_asof_row(tmp_path, monkeypatch):
    """整庫卡在 11/26：有舊日列也要補到 fuse_end，不准報 2145。"""
    db = _mk_db(tmp_path)

    def fake_fetch(sid, ym, market="TW", name="", tries=2):
        return [
            {
                "date": "20261130",
                "stock_id": "2330",
                "stock_name": "台積電",
                "market": "TW",
                "open": 2225.0,
                "high": 2295.0,
                "low": 2205.0,
                "close": 2280.0,
                "volume": 67300,
                "pct_change": 4.59,
            }
        ]

    def fake_upsert(path, rows):
        con = sqlite3.connect(path)
        for r in rows:
            con.execute(
                "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    r["stock_id"],
                    r["date"],
                    r["open"],
                    r["high"],
                    r["low"],
                    r["close"],
                    r["volume"],
                    r["pct_change"],
                    r["stock_name"],
                ),
            )
        con.commit()
        con.close()
        return len(rows)

    monkeypatch.setattr("biaoke_walk.fetch_stock_month", fake_fetch)
    monkeypatch.setattr("biaoke_walk.upsert_fetched_quotes", fake_upsert)
    monkeypatch.setattr("biaoke_walk._market_of", lambda path, sid: "TW")
    monkeypatch.setattr(
        "trading_calendar.fuse_end_trading_date", lambda now=None: "20261130"
    )

    ens = aqt.ensure_stocks_at_fuse_end(["2330"], db_path=db)
    assert ens["fuse_end"] == "20261130"
    h = ens["healed"]["2330"]
    assert h.get("ok") is True
    assert float(h.get("close") or 0) == 2280.0
    con = sqlite3.connect(db)
    row = con.execute(
        "SELECT close FROM daily_quotes WHERE stock_id='2330' AND date='20261130'"
    ).fetchone()
    con.close()
    assert row and float(row[0]) == 2280.0
