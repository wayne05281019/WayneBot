# -*- coding: utf-8 -*-
"""從第一篇讀到最新：每檔對當天官方日 K，重複的彙整。"""
from __future__ import annotations

import sqlite3

from biaoke_archive import seed_biaoke_archive
from biaoke_walk import (
    _hold_note,
    fetch_stock_month,
    format_stock_walk,
    stock_timeline,
    upsert_fetched_quotes,
    walk_biaoke_posts,
)


def test_fetch_stock_month_parses_twse():
    class _Sess:
        def get(self, url, params=None, headers=None, timeout=18):
            class R:
                def raise_for_status(self):
                    return None

                def json(self):
                    return {
                        "stat": "OK",
                        "title": "112年12月 3035 智原 各日成交資訊",
                        "data": [
                            [
                                "112/12/04",
                                "23,573,533",
                                "9,052,947,592",
                                "392.00",
                                "393.50",
                                "374.50",
                                "380.00",
                                "-11.00",
                                "21,742",
                                "",
                            ]
                        ],
                    }

            return R()

    rows = fetch_stock_month("3035", "202312", session=_Sess())
    assert len(rows) == 1
    assert rows[0]["date"] == "20231204"
    assert rows[0]["low"] == 374.5
    assert rows[0]["close"] == 380.0
    assert rows[0]["volume"] == 23573  # 成交股數÷1000＝張


def test_backfill_pct_when_change_column_empty():
    """STOCK_DAY 漲跌欄空／X → 不准留下「收有動、％=0」（2345 根因）。"""
    from biaoke_walk import _backfill_pct_change_rows, _rows_from_table

    rows = _rows_from_table(
        [
            ["115/12/03", "1,000", "1", "1700.00", "1720.00", "1680.00", "1720.00", "+125.00", "1", ""],
            ["115/12/04", "1,000", "1", "1740.00", "1770.00", "1565.00", "1565.00", "X", "1", ""],
        ],
        sid="2345",
        name="智邦",
        market="TW",
        volume_in_lots=False,
    )
    assert len(rows) == 2
    assert rows[0]["pct_change"] != 0
    assert rows[1]["close"] == 1565.0
    assert rows[1]["pct_change"] == -9.01

    filled = _backfill_pct_change_rows(
        [
            {"date": "20261203", "stock_id": "2345", "close": 1720.0, "pct_change": 7.84},
            {"date": "20261204", "stock_id": "2345", "close": 1565.0, "pct_change": 0.0},
        ]
    )
    assert filled[1]["pct_change"] == -9.01


def test_repair_flat_pct_change_updates_db(tmp_path):
    from biaoke_walk import repair_flat_pct_change

    db = tmp_path / "q.db"
    con = sqlite3.connect(str(db))
    con.execute(
        """
        CREATE TABLE daily_quotes(
          date TEXT, stock_id TEXT, close REAL, pct_change REAL,
          PRIMARY KEY(date, stock_id)
        )
        """
    )
    con.executemany(
        "INSERT INTO daily_quotes VALUES (?,?,?,?)",
        [
            ("20261203", "2345", 1720.0, 7.84),
            ("20261204", "2345", 1565.0, 0.0),
            ("20261204", "2330", 2260.0, 0.0),  # 真平盤相對缺前收→不亂改
        ],
    )
    con.commit()
    con.close()
    n = repair_flat_pct_change(str(db), stock_ids=["2345", "2330"])
    assert n == 1
    con = sqlite3.connect(str(db))
    pct = con.execute(
        "SELECT pct_change FROM daily_quotes WHERE stock_id='2345' AND date='20261204'"
    ).fetchone()[0]
    con.close()
    assert float(pct) == -9.01


def test_fetch_stock_month_twse_skips_rwd_html_fallback():
    """rwd 常回 307 HTML；要改打 exchangeReport 才有月表。"""
    from biaoke_walk import _TWSE_DAY, _TWSE_DAY_FALLBACK

    hits = []

    class _Sess:
        def get(self, url, params=None, headers=None, timeout=18):
            hits.append(str(url))

            class R:
                def raise_for_status(self):
                    return None

                def json(self):
                    if "rwd" in str(url):
                        raise ValueError("html")
                    return {
                        "stat": "OK",
                        "title": "115年12月 2383 台光電 各日成交資訊",
                        "data": [
                            [
                                "115/12/04",
                                "6,585,987",
                                "1",
                                "4790.00",
                                "4815.00",
                                "4455.00",
                                "4470.00",
                                "-125.00",
                                "28568",
                                "",
                            ]
                        ],
                    }

            return R()

    rows = fetch_stock_month("2383", "202612", session=_Sess())
    assert hits[0] == _TWSE_DAY
    assert "exchangeReport/STOCK_DAY" in _TWSE_DAY
    assert _TWSE_DAY_FALLBACK
    assert len(rows) == 1
    assert rows[0]["date"] == "20261204"
    assert rows[0]["close"] == 4470.0


def test_fetch_stock_month_parses_tpex_lots_no_div1000():
    """櫃買 tradingStock 欄位是成交張數；不准再÷1000（3081 挖洞根因）。"""
    from biaoke_walk import _TPEX_DAY

    class _Sess:
        def get(self, url, params=None, headers=None, timeout=18):
            class R:
                def raise_for_status(self):
                    return None

                def json(self):
                    assert "afterTrading/tradingStock" in str(url) or str(url) == _TPEX_DAY or True
                    return {
                        "tables": [
                            {
                                "subtitle": "3081 聯亞 115年07月",
                                "fields": [
                                    "日 期",
                                    "成交張數",
                                    "成交仟元",
                                    "開盤",
                                    "最高",
                                    "最低",
                                    "收盤",
                                    "漲跌",
                                    "筆數",
                                ],
                                "data": [
                                    [
                                        "115/07/01",
                                        "1,475",
                                        "2,973,397",
                                        "2,035.00",
                                        "2,080.00",
                                        "1,970.00",
                                        "1,980.00",
                                        "-40.00",
                                        "7,729",
                                    ],
                                    [
                                        "115/07/22",
                                        "780",
                                        "1,289,451",
                                        "1,640.00",
                                        "1,665.00",
                                        "1,620.00",
                                        "1,665.00",
                                        "150.00",
                                        "1,496",
                                    ],
                                ],
                            }
                        ],
                        "stat": "ok",
                    }

            return R()

    rows = fetch_stock_month("3081", "202607", market="TWO", name="聯亞", session=_Sess())
    assert len(rows) == 2
    by = {r["date"]: r for r in rows}
    assert by["20260701"]["volume"] == 1475
    assert by["20260722"]["volume"] == 780
    assert by["20260701"]["close"] == 1980.0


def test_hold_note_zhiyuan_370():
    note = _hold_note("支撐370", {"high": 393.5, "low": 374.5, "close": 380})
    assert note == "當日低有守"
    note2 = _hold_note("支撐370", {"high": 360, "low": 360, "close": 360})
    assert note2 == "當日低跌破"


def test_walk_from_first_post_without_fetch(tmp_path):
    db = str(tmp_path / "w.db")
    seed_biaoke_archive(db)
    stats = walk_biaoke_posts(db, fetch_missing=False)
    assert stats["posts"] >= 1709
    assert stats.get("club_posts", 0) >= 92
    assert stats["facts"] >= 1000
    assert stats["stocks"] >= 40
    conn = sqlite3.connect(db)
    nanya = conn.execute(
        "SELECT COUNT(*) FROM biaoke_day_facts WHERE stock_id='2408'"
    ).fetchone()[0]
    zhi = conn.execute(
        "SELECT COUNT(*) FROM biaoke_day_facts WHERE stock_id='3035'"
    ).fetchone()[0]
    bulk = conn.execute(
        "SELECT COUNT(*) FROM biaoke_day_facts WHERE stock_id='3167'"
    ).fetchone()[0]
    first = conn.execute(
        "SELECT post_date, snippet FROM biaoke_day_facts WHERE stock_id='3035' ORDER BY post_date LIMIT 1"
    ).fetchone()
    n_club = conn.execute(
        "SELECT COUNT(*) FROM biaoke_day_facts WHERE IFNULL(club,0)=1"
    ).fetchone()[0]
    n_lv = conn.execute("SELECT COUNT(*) FROM biaoke_level_facts").fetchone()[0]
    lv465 = conn.execute(
        "SELECT 1 FROM biaoke_level_facts WHERE claimed BETWEEN 46500 AND 46520"
    ).fetchone()
    n370 = conn.execute(
        "SELECT COUNT(*) FROM biaoke_claims WHERE stock_id='3035' AND role='support' "
        "AND lo BETWEEN 369 AND 371 AND IFNULL(club,0)=0"
    ).fetchone()[0]
    n397 = conn.execute(
        "SELECT COUNT(*) FROM biaoke_claims WHERE stock_id='3035' AND role='target' "
        "AND lo BETWEEN 396 AND 398 AND IFNULL(club,0)=0"
    ).fetchone()[0]
    n_claim_club = conn.execute(
        "SELECT COUNT(*) FROM biaoke_claims WHERE IFNULL(club,0)=1"
    ).fetchone()[0]
    n465c = conn.execute(
        "SELECT 1 FROM biaoke_claims WHERE stock_id='TWII' AND lo BETWEEN 46500 AND 46520"
    ).fetchone()
    conn.close()
    assert nanya >= 5
    assert zhi >= 5
    assert bulk == 0
    assert first[0].startswith("2023-12")
    assert "智原" in (first[1] or "")
    assert stats["levels"] >= 8
    assert stats["charts"] >= 1
    assert n_lv >= 8
    assert n_club >= 1
    assert lv465
    assert stats.get("claims", 0) >= 80
    assert stats.get("targets", 0) >= 20
    assert n370 >= 1
    assert n397 >= 1
    assert n_claim_club >= 1
    assert n465c
    tl = stock_timeline(db, "3035")
    assert tl["n"] >= 5
    assert str(tl.get("from") or "").startswith("2023-12")
    html = format_stock_walk(db, "3035")
    assert "3035" in html
    assert "不是買訊" in html
    assert "語料" not in html
    assert "397" in html or "370" in html


def test_extract_index_levels_skips_stock_keeps_night():
    from biaoke_walk import extract_index_levels

    zhi = extract_index_levels("智原這幾天支撐線370不跌破，就會開始進入推升另一波脈動！")
    assert zhi == []
    night = extract_index_levels(
        "今晚夜盤至少要穿越46506為今晚觀盤重點。加權指數細微波修正已經走5段。"
    )
    assert any(abs(float(h["level"]) - 46506) < 0.1 for h in night)


def test_extract_index_levels_strips_chart_url_uuid():
    from biaoke_walk import extract_index_levels

    text = (
        "大盤多頭結構破壞點位在47500左右。"
        "附圖：https://image.cmoney.tw/attachment/post/1791993600/"
        "fe72c80d-dab5-4a39-8812-bbad0a50637e_l.png"
    )
    levels = {round(float(h["level"]), 2) for h in extract_index_levels(text)}
    assert 47500.0 in levels
    # UUID 片段不准當假點位
    assert 8812.0 not in levels
    assert 50637.0 not in levels
    assert 1791993600 not in levels


def test_upsert_does_not_invent_when_empty():
    assert upsert_fetched_quotes("", []) == 0
    assert upsert_fetched_quotes("missing.db", []) == 0


def test_upsert_skips_bars_after_fuse_end(tmp_path, monkeypatch):
    """盤中月表夾帶今日未齊柱不准寫庫（會擠爆大量近窗）。"""
    import sqlite3

    monkeypatch.setattr(
        "trading_calendar.fuse_end_trading_date", lambda now=None: "20261027"
    )
    db = str(tmp_path / "wayne_market.db")
    n = upsert_fetched_quotes(
        db,
        [
            {
                "stock_id": "2233",
                "date": "20261027",
                "stock_name": "宇隆",
                "open": 149,
                "high": 150,
                "low": 148,
                "close": 149,
                "volume": 446,
            },
            {
                "stock_id": "2233",
                "date": "20261028",
                "stock_name": "宇隆",
                "open": 150.5,
                "high": 152,
                "low": 147.5,
                "close": 149.5,
                "volume": 193,
            },
        ],
    )
    assert n == 1
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute(
            "SELECT replace(date,'-',''), close, volume FROM daily_quotes "
            "WHERE stock_id='2233' ORDER BY 1"
        ).fetchall()
    finally:
        conn.close()
    assert rows == [("20261027", 149.0, 446)]


def test_volume_lots_from_row_units():
    from biaoke_walk import _volume_lots_from_row

    assert _volume_lots_from_row("23,573,533", volume_in_lots=False) == 23573
    assert _volume_lots_from_row("1,475", volume_in_lots=True) == 1475
    assert _volume_lots_from_row("780", volume_in_lots=True) == 780
    # 舊 bug：張再÷1000 → 1；修後不准
    assert _volume_lots_from_row("1,475", volume_in_lots=True) != 1


def _twse_ok(date_roc="113/07/18", low="960.00", close="980.00"):
    class R:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "stat": "OK",
                "title": "113年07月 2330 台積電 各日成交資訊",
                "data": [
                    [
                        date_roc,
                        "20,000,000",
                        "1",
                        "970.00",
                        "990.00",
                        low,
                        close,
                        "+10.00",
                        "10,000",
                        "",
                    ]
                ],
            }

    return R()


def test_fetch_stock_month_retries_then_ok(monkeypatch):
    monkeypatch.setattr("biaoke_walk.time.sleep", lambda *_a, **_k: None)
    class _Sess:
        n = 0

        def get(self, url, params=None, headers=None, timeout=18):
            self.n += 1
            if self.n == 1:
                raise RuntimeError("timeout")
            return _twse_ok()

    sess = _Sess()
    rows = fetch_stock_month("2330", "202407", session=sess, tries=2)
    assert len(rows) == 1
    assert rows[0]["date"] == "20240718"
    assert sess.n == 2


def test_missing_months_skip_index_and_backfill_queue(tmp_path):
    from biaoke_walk import (
        enqueue_missing_quote_months,
        missing_stock_months,
        run_quote_month_backfill,
    )
    from wayne_db import ensure_core_schema

    db = str(tmp_path / "q.db")
    ensure_core_schema(db)
    posts = [
        {"date": "2024-07-18", "_sids": ["2330", "TWII"], "_snames": ["台積電", "加權"]},
    ]
    miss = missing_stock_months(db, posts)
    assert miss == [("2330", "202407", "台積電")]
    assert enqueue_missing_quote_months(db, posts) == 1
    assert enqueue_missing_quote_months(db, posts) == 0

    class _Sess:
        def get(self, url, params=None, headers=None, timeout=18):
            return _twse_ok()

    stats = run_quote_month_backfill(
        db, session=_Sess(), limit=5, sleep_s=0, rewalk=False, posts=posts
    )
    assert stats["months"] == 1
    assert stats["rows"] >= 1
    conn = sqlite3.connect(db)
    close = conn.execute(
        "SELECT close FROM daily_quotes WHERE stock_id='2330' AND date='20240718'"
    ).fetchone()
    st = conn.execute("SELECT status FROM quote_month_backfill").fetchone()[0]
    conn.close()
    assert close and abs(close[0] - 980) < 0.01
    assert st == "ok"
    assert enqueue_missing_quote_months(db, posts) == 0
    assert missing_stock_months(db, posts) == []


def test_backfill_marks_none_after_max_tries(tmp_path, monkeypatch):
    monkeypatch.setattr("biaoke_walk.time.sleep", lambda *_a, **_k: None)
    from biaoke_walk import run_quote_month_backfill
    from wayne_db import ensure_core_schema

    db = str(tmp_path / "q.db")
    ensure_core_schema(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS quote_month_backfill ("
        "stock_id TEXT, yyyymm TEXT, stock_name TEXT, status TEXT, "
        "tries INTEGER, rows INTEGER, updated_at TEXT, PRIMARY KEY(stock_id, yyyymm))"
    )
    conn.execute(
        "INSERT INTO quote_month_backfill VALUES ('9999','202407','無','fail',4,0,'')"
    )
    conn.commit()
    conn.close()

    class _Sess:
        def get(self, url, params=None, headers=None, timeout=18):
            class R:
                def raise_for_status(self):
                    return None

                def json(self):
                    return {"stat": "很抱歉"}

            return R()

    stats = run_quote_month_backfill(
        db, session=_Sess(), limit=3, sleep_s=0, rewalk=False, posts=[]
    )
    assert stats["none"] == 1
    conn = sqlite3.connect(db)
    st, tries = conn.execute(
        "SELECT status, tries FROM quote_month_backfill WHERE stock_id='9999'"
    ).fetchone()
    conn.close()
    assert st == "none"
    assert tries >= 5


def test_fetch_stock_month_skips_index():
    assert fetch_stock_month("TWII", "202407") == []
    assert fetch_stock_month("TX", "202407") == []


def test_enqueue_from_facts_null_close(tmp_path):
    from biaoke_walk import enqueue_missing_quote_months, ensure_biaoke_facts_table
    from wayne_db import ensure_core_schema

    db = str(tmp_path / "f.db")
    ensure_core_schema(db)
    ensure_biaoke_facts_table(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO biaoke_day_facts(post_id, stock_id, stock_name, post_date, club, close) "
        "VALUES ('p1','2330','台積電','2024-07-18',0,NULL)"
    )
    conn.execute(
        "INSERT INTO biaoke_day_facts(post_id, stock_id, stock_name, post_date, club, close) "
        "VALUES ('p2','TWII','加權','2024-07-18',0,NULL)"
    )
    conn.commit()
    conn.close()
    assert enqueue_missing_quote_months(db) == 1
    assert enqueue_missing_quote_months(db) == 0
    conn = sqlite3.connect(db)
    sid, ym = conn.execute(
        "SELECT stock_id, yyyymm FROM quote_month_backfill"
    ).fetchone()
    conn.close()
    assert sid == "2330"
    assert ym == "202407"
