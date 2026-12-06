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

    called = {"chips": 0, "market": 0}

    def fake_chips(**kwargs):
        called["chips"] += 1
        return {"ok": True, "fuse_end": "20261130", "after": "20261130", "skipped": "test"}

    def fake_market(**kwargs):
        called["market"] += 1
        return {
            "ok": True,
            "fuse_end": "20261130",
            "skipped": "test",
            "before_rows": 2000,
            "after_rows": 2000,
        }

    monkeypatch.setattr(aqt, "ensure_chips_at_fuse_end", fake_chips)
    monkeypatch.setattr(aqt, "ensure_market_quotes_at_fuse_end", fake_market)

    ens = aqt.ensure_stocks_at_fuse_end(["2330"], db_path=db)
    assert ens["fuse_end"] == "20261130"
    h = ens["healed"]["2330"]
    assert h.get("ok") is True
    assert float(h.get("close") or 0) == 2280.0
    assert called["chips"] == 1
    # 查股／單檔預設不准觸發全日 MI_INDEX
    assert called["market"] == 0
    assert ens.get("market", {}).get("skipped") == "per_stock_only"
    assert ens.get("chips", {}).get("after") == "20261130"

    ens2 = aqt.ensure_stocks_at_fuse_end(["2330"], db_path=db, heal_market=True)
    assert called["market"] == 1
    assert ens2.get("market", {}).get("ok") is True
    con = sqlite3.connect(db)
    row = con.execute(
        "SELECT close FROM daily_quotes WHERE stock_id='2330' AND date='20261130'"
    ).fetchone()
    con.close()
    assert row and float(row[0]) == 2280.0


def test_need_chips_when_t86_stuck_before_fuse(tmp_path, monkeypatch):
    db = tmp_path / "chips.db"
    con = sqlite3.connect(str(db))
    con.execute(
        """
        CREATE TABLE daily_quotes(
          stock_id TEXT, date TEXT, open REAL, high REAL, low REAL,
          close REAL, volume REAL, foreign_net INT, trust_net INT, dealer_net INT
        )
        """
    )
    # 有 12/04 日K，法人只到 12/01
    con.execute(
        "INSERT INTO daily_quotes VALUES ('2313','20261201',1,1,1,1,1,100,0,0)"
    )
    con.execute(
        "INSERT INTO daily_quotes VALUES ('2313','20261204',1,1,1,1,1,0,0,0)"
    )
    con.commit()
    con.close()
    monkeypatch.setattr(
        "trading_calendar.fuse_end_trading_date", lambda now=None: "20261204"
    )
    assert aqt.latest_market_t86_date(str(db), fuse_end="20261204") == "20261201"
    assert aqt.need_chips_for_fuse(str(db), fuse_end="20261204") is True


def test_ensure_chips_fills_gap_to_fuse(tmp_path, monkeypatch):
    db = tmp_path / "chips2.db"
    con = sqlite3.connect(str(db))
    con.execute(
        """
        CREATE TABLE daily_quotes(
          stock_id TEXT, date TEXT, open REAL, high REAL, low REAL,
          close REAL, volume REAL, foreign_net INT, trust_net INT, dealer_net INT
        )
        """
    )
    for d, f in (("20261201", 10), ("20261202", 0), ("20261203", 0), ("20261204", 0)):
        con.execute(
            "INSERT INTO daily_quotes VALUES ('2313',?,1,1,1,1,1,?,0,0)",
            (d, f),
        )
    con.commit()
    con.close()
    monkeypatch.setattr(
        "trading_calendar.fuse_end_trading_date", lambda now=None: "20261204"
    )
    monkeypatch.setattr(
        "trading_calendar.iter_tw_open_days",
        lambda a, b: [x for x in ("20261201", "20261202", "20261203", "20261204") if a <= x <= b],
    )
    monkeypatch.setattr(
        "trading_calendar.last_open_calendar_day_on_or_before",
        lambda ymd: str(ymd).replace("-", "")[:8],
    )

    def fake_update(path, day, session=None):
        con = sqlite3.connect(path)
        con.execute(
            "UPDATE daily_quotes SET foreign_net=7, trust_net=1, dealer_net=0 WHERE date=?",
            (day,),
        )
        con.commit()
        n = con.total_changes
        con.close()
        return n

    monkeypatch.setattr("chips.update_chips_for_date", fake_update)
    out = aqt.ensure_chips_at_fuse_end(db_path=str(db))
    assert out["ok"] is True
    assert out["before"] == "20261201"
    assert out["after"] == "20261204"
    assert [x["date"] for x in out["filled"]] == ["20261202", "20261203", "20261204"]


def test_need_market_quotes_when_fuse_day_sparse(tmp_path, monkeypatch):
    db = tmp_path / "sparse.db"
    con = sqlite3.connect(str(db))
    con.execute(
        """
        CREATE TABLE daily_quotes(
          stock_id TEXT, date TEXT, open REAL, high REAL, low REAL,
          close REAL, volume REAL, pct_change REAL, stock_name TEXT
        )
        """
    )
    # 12/01 全日、12/04 只剩零星
    for i in range(1600):
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,1,1,1,1,1,0,'x')",
            (f"{i:04d}", "20261201"),
        )
    for sid in ("2313", "2367", "2330"):
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,1,1,1,1,1,0,'x')",
            (sid, "20261204"),
        )
    con.commit()
    con.close()
    monkeypatch.setattr(
        "trading_calendar.fuse_end_trading_date", lambda now=None: "20261204"
    )
    assert aqt.quote_rows_on_date(str(db), "20261201") == 1600
    assert aqt.quote_rows_on_date(str(db), "20261204") == 3
    assert aqt.latest_full_quote_date(str(db), fuse_end="20261204") == "20261201"
    assert aqt.need_market_quotes_for_fuse(str(db), fuse_end="20261204") is True


def test_ensure_market_quotes_fills_sparse_fuse_days(tmp_path, monkeypatch):
    db = tmp_path / "fill.db"
    con = sqlite3.connect(str(db))
    con.execute(
        """
        CREATE TABLE daily_quotes(
          stock_id TEXT, date TEXT, open REAL, high REAL, low REAL,
          close REAL, volume REAL, pct_change REAL, stock_name TEXT
        )
        """
    )
    for i in range(1600):
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,1,1,1,1,1,0,'x')",
            (f"{i:04d}", "20261201"),
        )
    con.execute(
        "INSERT INTO daily_quotes VALUES ('2330','20261204',1,1,1,1,1,0,'台積電')"
    )
    con.commit()
    con.close()
    monkeypatch.setattr(
        "trading_calendar.fuse_end_trading_date", lambda now=None: "20261204"
    )
    monkeypatch.setattr(
        "trading_calendar.iter_tw_open_days",
        lambda a, b: [x for x in ("20261201", "20261202", "20261203", "20261204") if a <= x <= b],
    )
    monkeypatch.setattr(
        "trading_calendar.last_open_calendar_day_on_or_before",
        lambda ymd: str(ymd).replace("-", "")[:8],
    )

    called = []

    class FakeFetcher:
        def __init__(self, db_path="", github_release_url=""):
            self.db_path = db_path

        def _ensure_database_ready(self):
            return None

        def fill_historical_market_days(self, **kwargs):
            called.append(kwargs)
            con2 = sqlite3.connect(self.db_path)
            # 模擬全日寫入 12/02–12/04（先清該日再寫，避免無 PK 重複灌列）
            for d in ("20261202", "20261203", "20261204"):
                con2.execute("DELETE FROM daily_quotes WHERE date=?", (d,))
                for i in range(1600):
                    con2.execute(
                        "INSERT INTO daily_quotes VALUES (?,?,1,1,1,1,1,0,'x')",
                        (f"{i:04d}", d),
                    )
            con2.commit()
            con2.close()
            return {
                "from": kwargs.get("start_date"),
                "to": kwargs.get("end_date"),
                "filled": ["20261202", "20261203", "20261204"],
                "already": ["20261201"],
                "skipped": [],
                "pending": 0,
            }

    monkeypatch.setattr("data_fetcher.DataFetcher", FakeFetcher)
    out = aqt.ensure_market_quotes_at_fuse_end(db_path=str(db), sleep_s=0)
    assert out["ok"] is True
    assert out["before_rows"] == 1
    assert out["after_rows"] >= 1500
    assert out["start"] == "20261202"
    assert called and called[0]["start_date"] == "20261202"
    assert called[0]["end_date"] == "20261204"
    assert called[0]["skip_chips"] is True


def test_need_chips_when_fuse_day_chip_coverage_thin(tmp_path, monkeypatch):
    """全日行情已齊但法人只剩零星檔＝假齊，要重補 T86。"""
    db = tmp_path / "thin_chips.db"
    con = sqlite3.connect(str(db))
    con.execute(
        """
        CREATE TABLE daily_quotes(
          stock_id TEXT, date TEXT, open REAL, high REAL, low REAL,
          close REAL, volume REAL, foreign_net INT, trust_net INT, dealer_net INT
        )
        """
    )
    # 12/04 全日 1600 檔，只有 11 檔有法人
    for i in range(1600):
        fn = 100 if i < 11 else 0
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,1,1,1,1,1,?,0,0)",
            (f"{i:04d}", "20261204", fn),
        )
    con.commit()
    con.close()
    monkeypatch.setattr(
        "trading_calendar.fuse_end_trading_date", lambda now=None: "20261204"
    )
    assert aqt.quote_rows_on_date(str(db), "20261204") == 1600
    assert aqt.chips_rows_on_date(str(db), "20261204") == 11
    assert aqt.chips_coverage_thin(str(db), "20261204") is True
    assert aqt.latest_market_t86_date(str(db), fuse_end="20261204") == ""
    assert aqt.need_chips_for_fuse(str(db), fuse_end="20261204") is True


def test_ensure_chips_reruns_when_coverage_thin(tmp_path, monkeypatch):
    db = tmp_path / "thin_chips2.db"
    con = sqlite3.connect(str(db))
    con.execute(
        """
        CREATE TABLE daily_quotes(
          stock_id TEXT, date TEXT, open REAL, high REAL, low REAL,
          close REAL, volume REAL, foreign_net INT, trust_net INT, dealer_net INT
        )
        """
    )
    for i in range(1600):
        fn = 5 if i < 8 else 0
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,1,1,1,1,1,?,0,0)",
            (f"{i:04d}", "20261204", fn),
        )
    con.commit()
    con.close()
    monkeypatch.setattr(
        "trading_calendar.fuse_end_trading_date", lambda now=None: "20261204"
    )
    monkeypatch.setattr(
        "trading_calendar.iter_tw_open_days",
        lambda a, b: [x for x in ("20261204",) if a <= x <= b],
    )
    monkeypatch.setattr(
        "trading_calendar.last_open_calendar_day_on_or_before",
        lambda ymd: str(ymd).replace("-", "")[:8],
    )

    def fake_update(path, day, session=None):
        con2 = sqlite3.connect(path)
        con2.execute(
            "UPDATE daily_quotes SET foreign_net=3, trust_net=1, dealer_net=0 WHERE date=?",
            (day,),
        )
        con2.commit()
        n = con2.total_changes
        con2.close()
        return n

    monkeypatch.setattr("chips.update_chips_for_date", fake_update)
    out = aqt.ensure_chips_at_fuse_end(db_path=str(db))
    assert out.get("thin_coverage") is True
    assert out["ok"] is True
    assert out["after"] == "20261204"
    assert aqt.chips_rows_on_date(str(db), "20261204") >= 500


def test_need_chips_when_mid_window_thin(tmp_path, monkeypatch):
    """fuse 日法人齊、但中間開市日稀疏仍要補。"""
    db = tmp_path / "mid_thin.db"
    con = sqlite3.connect(str(db))
    con.execute(
        """
        CREATE TABLE daily_quotes(
          stock_id TEXT, date TEXT, open REAL, high REAL, low REAL,
          close REAL, volume REAL, foreign_net INT, trust_net INT, dealer_net INT
        )
        """
    )
    for d, chip_n in (("20261202", 10), ("20261203", 10), ("20261204", 600)):
        for i in range(1600):
            fn = 2 if i < chip_n else 0
            con.execute(
                "INSERT INTO daily_quotes VALUES (?,?,1,1,1,1,1,?,0,0)",
                (f"{i:04d}", d, fn),
            )
    con.commit()
    con.close()
    monkeypatch.setattr(
        "trading_calendar.fuse_end_trading_date", lambda now=None: "20261204"
    )
    monkeypatch.setattr(
        "trading_calendar.iter_tw_open_days",
        lambda a, b: [x for x in ("20261202", "20261203", "20261204") if a <= x <= b],
    )
    monkeypatch.setattr(
        "trading_calendar.last_open_calendar_day_on_or_before",
        lambda ymd: str(ymd).replace("-", "")[:8],
    )
    assert aqt.latest_market_t86_date(str(db), fuse_end="20261204") == "20261204"
    assert aqt.thin_chip_open_days(str(db), fuse_end="20261204") == [
        "20261202",
        "20261203",
    ]
    assert aqt.need_chips_for_fuse(str(db), fuse_end="20261204") is True


def test_need_chips_when_tpex_side_empty(tmp_path, monkeypatch):
    """上市法人齊、櫃買全日行情但法人近空＝假齊。"""
    db = tmp_path / "tpex_empty.db"
    con = sqlite3.connect(str(db))
    con.execute(
        """
        CREATE TABLE daily_quotes(
          stock_id TEXT, date TEXT, open REAL, high REAL, low REAL,
          close REAL, volume REAL, foreign_net INT, trust_net INT, dealer_net INT,
          market TEXT
        )
        """
    )
    # TW 900 檔有法人；TWO 700 檔法人全 0
    for i in range(900):
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,1,1,1,1,1,5,0,0,'TW')",
            (f"T{i:04d}", "20261204"),
        )
    for i in range(700):
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,1,1,1,1,1,0,0,0,'TWO')",
            (f"O{i:04d}", "20261204"),
        )
    con.commit()
    con.close()
    monkeypatch.setattr(
        "trading_calendar.fuse_end_trading_date", lambda now=None: "20261204"
    )
    assert aqt.quote_rows_on_date(str(db), "20261204") == 1600
    assert aqt.chips_rows_on_date(str(db), "20261204") == 900
    assert aqt.chips_rows_on_date(str(db), "20261204", market="TWO") == 0
    assert aqt.chips_coverage_thin(str(db), "20261204") is True
    assert aqt.need_chips_for_fuse(str(db), fuse_end="20261204") is True
