"""法人全市場覆蓋：解析、冪等寫入、斷檔告警。記憶體庫，不打網路。"""
from __future__ import annotations

import sqlite3

import pytest

import chips

_real_fetch = chips.fetch_chips_for_date


class _Resp:
    def __init__(self, payload, code=200):
        self.status_code = code
        self._payload = payload

    def json(self):
        return self._payload


class _Session:
    def __init__(self, tw, tp, code=200):
        self.tw = tw
        self.tp = tp
        self.code = code

    def get(self, url, timeout=40):
        if "twse.com.tw" in url:
            return _Resp(self.tw, self.code)
        return _Resp(self.tp, self.code)


def _tw_payload(rows):
    return {
        "stat": "OK",
        "fields": ["證券代號", "證券名稱", "外陸資買賣超股數(不含外資自營商)", "投信買賣超股數", "自營商買賣超股數", "三大法人買賣超股數"],
        "data": rows,
    }


def _tp_row(sid, name, foreign, trust, dealer):
    row = [""] * 24
    row[0] = sid
    row[1] = name
    row[4] = foreign
    row[13] = trust
    row[22] = dealer
    row[23] = int(foreign) + int(trust) + int(dealer)
    return row


def _conn():
    con = sqlite3.connect(":memory:")
    con.execute(
        """
        CREATE TABLE daily_quotes (
            date TEXT, stock_id TEXT, foreign_net INTEGER, trust_net INTEGER, dealer_net INTEGER,
            PRIMARY KEY(date, stock_id)
        )
        """
    )
    return con


def _seed(con, day, n, net=1):
    con.executemany(
        "INSERT INTO daily_quotes(date, stock_id, foreign_net, trust_net, dealer_net) VALUES (?,?,?,?,?)",
        [(day, f"{i:04d}", net, 0, 0) for i in range(n)],
    )
    con.commit()


def test_parser_reads_repaired_twse_and_tpex_lots():
    tw = chips.parse_twse_t86(_tw_payload([["2330", "台積電", "1,500,000", "-200,000", "300,000", "1,600,000"]]))
    assert tw["2330"]["foreign_net"] == 1500
    assert tw["2330"]["trust_net"] == -200
    assert tw["2330"]["dealer_net"] == 300
    tp = chips.parse_tpex_t86({
        "stat": "ok",
        "tables": [{"fields": ["代號"] * 24, "data": [_tp_row("6223", "旺矽", 2000, 1000, -400)]}],
    })
    assert tp["6223"]["foreign_net"] == 2
    assert tp["6223"]["trust_net"] == 1
    assert tp["6223"]["dealer_net"] == 0


def test_short_book_raises_instead_of_success():
    sess = _Session(
        _tw_payload([["2330", "台積電", "1000", "0", "0", "1000"]]),
        {"stat": "ok", "tables": [{"data": [_tp_row("6223", "旺矽", 1000, 0, 0)]}]},
    )
    with pytest.raises(chips.ChipsCoverageError):
        _real_fetch(sess, "20261210", tries=1)


def test_closed_day_returns_empty_without_raising():
    sess = _Session(
        {"stat": "很抱歉，沒有符合條件的資料!", "data": []},
        {"stat": "很抱歉，沒有符合條件的資料!", "tables": [{"data": []}]},
    )
    assert _real_fetch(sess, "20261213", tries=1) == {}


def test_apply_chips_is_idempotent(tmp_path):
    db = tmp_path / "q.db"
    con = sqlite3.connect(db)
    con.execute(
        """
        CREATE TABLE daily_quotes (
            date TEXT, stock_id TEXT, foreign_net INTEGER, trust_net INTEGER, dealer_net INTEGER,
            PRIMARY KEY(date, stock_id)
        )
        """
    )
    con.execute("INSERT INTO daily_quotes VALUES ('20261210','2330',0,0,0)")
    con.commit()
    con.close()
    first = {"2330": {"foreign_net": 10, "trust_net": 1, "dealer_net": 2}}
    second = {"2330": {"foreign_net": 40, "trust_net": -3, "dealer_net": 5}}
    assert chips.apply_chips_to_quotes(str(db), "20261210", first) == 1
    assert chips.apply_chips_to_quotes(str(db), "20261210", second) == 1
    con = sqlite3.connect(db)
    rows = con.execute("SELECT COUNT(*), foreign_net, trust_net, dealer_net FROM daily_quotes").fetchone()
    con.close()
    assert rows == (1, 40, -3, 5)


def test_health_ok_alert_and_skip(tmp_path, monkeypatch):
    db = tmp_path / "h.db"
    con = sqlite3.connect(db)
    con.execute(
        """
        CREATE TABLE daily_quotes (
            date TEXT, stock_id TEXT, foreign_net INTEGER, trust_net INTEGER, dealer_net INTEGER
        )
        """
    )
    for day in ("20261203", "20261204", "20261205", "20261208", "20261209"):
        _seed(con, day, 140, net=3)
    _seed(con, "20261210", 120, net=4)
    con.commit()
    con.close()
    monkeypatch.setattr(chips, "is_tw_open_calendar_day", lambda d: True, raising=False)

    def _open(day):
        return day not in {"20261213"}

    monkeypatch.setattr("trading_calendar.is_tw_open_calendar_day", _open)
    ok = chips.check_institutional_coverage(str(db), "20261210", min_ratio=0.8, min_names=100)
    assert ok["status"] == "OK"
    assert ok["actual_count"] == 120
    assert ok["expected_baseline"] >= 100
    assert ok["coverage_ratio"] >= 0.8

    con = sqlite3.connect(db)
    con.execute("DELETE FROM daily_quotes WHERE date='20261210'")
    _seed(con, "20261210", 8, net=1)
    con.commit()
    con.close()
    bad = chips.check_institutional_coverage(str(db), "20261210", min_ratio=0.8, min_names=1000)
    assert bad["status"] == "ALERT"
    assert bad["actual_count"] == 8
    assert "低於門檻" in bad["message"]

    skip = chips.check_institutional_coverage(str(db), "20261213", min_names=1000)
    assert skip["status"] == "SKIP"
    assert skip["actual_count"] == 0
