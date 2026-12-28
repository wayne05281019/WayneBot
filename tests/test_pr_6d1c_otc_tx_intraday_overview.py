# -*- coding: utf-8 -*-
"""PR 6D-1C：OTC 真 OHLC／NA 防呆、TX 日盤圖、13:45 台指日倒流、60m 斷層與 overview change／2330。全離線。"""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest

import structure_readout as sr
import taiwan_market as tm
import terminal_v2_api as tv2
from chart_payload_v2 import build_chart_payload_v2

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
TAIPEI = tv2.TAIPEI
PROD = (
    ROOT / "taiwan_market.py",
    ROOT / "structure_readout.py",
    ROOT / "chart_payload_v2.py",
    ROOT / "terminal_v2_api.py",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _bdate(n: int, start: str = "2026-09-01") -> list[str]:
    return [d.strftime("%Y%m%d") for d in pd.bdate_range(start, periods=n)]


def _otc_null_db(tmp_path, n: int = 40):
    path = str(tmp_path / "otc.db")
    days = _bdate(n)
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE index_daily (
            date TEXT, symbol TEXT, open REAL, high REAL, low REAL, close REAL,
            volume REAL, pct_change REAL, ma20 REAL, PRIMARY KEY(date, symbol)
        );
        CREATE TABLE daily_quotes (
            stock_id TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL,
            volume REAL, stock_name TEXT, market TEXT
        );
        CREATE TABLE emerging_quotes (
            stock_id TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, name TEXT
        );
        CREATE TABLE minute_bars (
            stock_id TEXT, interval TEXT, ts TEXT, o REAL, h REAL, l REAL, c REAL, v REAL, source TEXT
        );
        CREATE TABLE ex_rights (
            stock_id TEXT, ex_date TEXT, kind TEXT, close_before REAL, ref_price REAL, factor REAL, source TEXT
        );
        CREATE TABLE futures_daily (
            date TEXT, symbol TEXT, session TEXT, contract_month TEXT,
            open REAL, high REAL, low REAL, close REAL, volume REAL, pct_change REAL
        );
        CREATE TABLE us_overnight(as_of, payload);
        CREATE TABLE tw_holidays(ymd, kind);
        """
    )
    px = 250.0
    for day in days:
        con.execute(
            "INSERT INTO index_daily VALUES (?,?,?,?,?,?,?,?,?)",
            (day, "OTC", None, None, None, px, 1000.0, 0.2, px),
        )
        px += 0.4
    con.commit()
    con.close()
    return path, days


def test_otc_null_ohlc_swing_and_payload_http_200(tmp_path):
    path, days = _otc_null_db(tmp_path)
    con = sqlite3.connect(path)
    frame = pd.read_sql_query(
        "SELECT date, open, high, low, close, volume FROM index_daily WHERE symbol='OTC' ORDER BY date",
        con,
    )
    con.close()
    assert frame["open"].isna().all()
    assert sr.recent_swing_leg(frame, bull=True) is None or isinstance(sr.recent_swing_leg(frame, bull=True), dict)
    sr.recent_swing_leg(frame, bull=False)
    as_of = days[-1]
    payload = build_chart_payload_v2("OTC", as_of, db_path=path)
    assert payload["meta"]["symbol"] == "OTC"
    assert payload["meta"]["name"] == "櫃買指數"
    tv2.PAYLOAD_CACHE.clear()
    code, body = tv2.chart_payload_view("OTC", mode="close", as_of=as_of, db_path=path, now=datetime(2026, 12, 28, 18, 0, tzinfo=TAIPEI))
    assert code == 200
    assert body.get("error") != "payload_failed"


def test_sync_otc_index_daily_writes_full_ohlc(tmp_path, monkeypatch):
    db = str(tmp_path / "sync.db")
    tm.ensure_index_daily_table(db)
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO index_daily(date, symbol, close, volume, pct_change, updated_at) VALUES (?,?,?,?,?,?)",
        ("20261201", "OTC", 240.0, 1.0, 0.1, "t"),
    )
    con.commit()
    con.close()
    bars = [
        {
            "date": "20261201",
            "open": 239.0,
            "high": 242.0,
            "low": 238.5,
            "close": 241.0,
            "volume": 12.0,
            "pct_change": 0.4,
        }
    ]
    monkeypatch.setattr(tm, "_fetch_otc_index_bars", lambda: bars)
    out = tm.sync_otc_index_daily(db)
    assert out["ok"] is True
    con = sqlite3.connect(db)
    row = con.execute(
        "SELECT open, high, low, close, volume, pct_change FROM index_daily WHERE symbol='OTC' AND date='20261201'"
    ).fetchone()
    con.close()
    assert row == (239.0, 242.0, 238.5, 241.0, 12.0, 0.4)


def _tx_chart_db(tmp_path):
    path = str(tmp_path / "tx.db")
    days = _bdate(50)
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE futures_daily (
            date TEXT, symbol TEXT, session TEXT, contract_month TEXT,
            open REAL, high REAL, low REAL, close REAL, volume REAL, pct_change REAL
        );
        CREATE TABLE daily_quotes (
            stock_id TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL,
            volume REAL, stock_name TEXT, market TEXT
        );
        CREATE TABLE index_daily (
            date TEXT, symbol TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL
        );
        CREATE TABLE emerging_quotes (
            stock_id TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL
        );
        CREATE TABLE minute_bars (
            stock_id TEXT, interval TEXT, ts TEXT, o REAL, h REAL, l REAL, c REAL, v REAL, source TEXT
        );
        CREATE TABLE ex_rights (
            stock_id TEXT, ex_date TEXT, kind TEXT, close_before REAL, ref_price REAL, factor REAL, source TEXT
        );
        """
    )
    px = 28000.0
    for day in days:
        con.execute(
            "INSERT INTO futures_daily VALUES (?,?,?,?,?,?,?,?,?,?)",
            (day, "TX", "regular", "202701", px, px + 80, px - 70, px + 10, 90000, 0.2),
        )
        px += 12
    con.execute(
        "INSERT INTO futures_daily VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("20261224", "TX", "night", "202701", 99999, 99999, 99999, 99999, 1, 88.8),
    )
    con.commit()
    con.close()
    return path, days


def test_chart_payload_tx_regular_only_and_name(tmp_path):
    path, days = _tx_chart_db(tmp_path)
    as_of = days[-1]
    payload = build_chart_payload_v2("TX", as_of, db_path=path)
    assert payload["meta"]["name"] == "台指期(日盤)"
    assert payload["meta"]["market"] == "index"
    closes = [b["ohlc_raw"]["c"] for b in payload["bars_daily"]]
    assert 99999 not in closes
    tv2.PAYLOAD_CACHE.clear()
    code, body = tv2.chart_payload_view(
        "TXF1", mode="close", as_of=as_of, db_path=path,
        now=datetime(2026, 12, 28, 18, 0, tzinfo=TAIPEI),
    )
    assert code == 200
    assert "台指期(日盤)" in str((body.get("payload") or {}).get("meta") or body.get("presentation") or {})


def _overview_db(tmp_path):
    path = str(tmp_path / "ov.db")
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE index_daily(date, symbol, close, ma20);
        INSERT INTO index_daily VALUES
            ('20261224','TWII',29000,30000),
            ('20261228','TWII',28800,30000),
            ('20261224','OTC',250,250),
            ('20261228','OTC',251,250);
        CREATE TABLE futures_daily(date, symbol, session, contract_month, close, pct_change);
        INSERT INTO futures_daily VALUES
            ('20261224','TX','regular','202701',28900,2.46),
            ('20261224','TX','night','202701',28850,-0.2);
        CREATE TABLE daily_quotes(
            stock_id, date, open, high, low, close, volume, stock_name, market
        );
        INSERT INTO daily_quotes VALUES
            ('2330','20261224',1700,1710,1690,1700,1000,'台積電','TW'),
            ('2330','20261228',1680,1690,1670,1685,1100,'台積電','TW'),
            ('2395','20261224',2400,2410,2390,2400,800,'研華','TW'),
            ('2395','20261228',2380,2390,2370,2388,900,'研華','TW');
        CREATE TABLE us_overnight(as_of, payload);
        CREATE TABLE tw_holidays(ymd, kind);
        """
    )
    con.commit()
    con.close()
    return path


def test_market_overview_tx_no_time_travel_after_1345(tmp_path, monkeypatch):
    path = _overview_db(tmp_path)
    live = tv2._field(28600.0, -0.96, "20261228", "mis_taifex", "live")
    monkeypatch.setattr(tv2, "_live_tx", lambda *a, **k: live)
    monkeypatch.setattr(tv2, "_live_index", lambda *a, **k: None)
    monkeypatch.setattr(tv2, "_live_stock", lambda *a, **k: None)
    with tv2._TX_DAY_SNAP_LOCK:
        tv2._TX_DAY_SNAP.update({"date": "", "field": None, "fetched_mono": 0.0})
    tv2._MISC_CACHE.clear()
    now = datetime(2026, 12, 28, 13, 52, tzinfo=TAIPEI)
    code, body = tv2.market_overview_view(db_path=path, now=now)
    assert code == 200
    tx = body["fields"]["tx_day"]
    assert tx["pct_change"] == pytest.approx(-0.96)
    assert tx["date"] == "20261228"
    assert tx["pct_change"] != pytest.approx(2.46)
    assert tx["status"] in {"closed_today", "closed", "live"}
    for key, field in body["fields"].items():
        assert "change" in field, key
    assert "tsmc" in body["fields"]
    assert body["fields"]["tsmc"]["value"] == 1685


def test_hydrate_60m_gap_and_status_not_stale_when_last_is_as_of(monkeypatch):
    days = ["20261218", "20261221", "20261222", "20261223", "20261224"]
    daily = [
        {"trade_date": d, "timestamp": f"{d[:4]}-{d[4:6]}-{d[6:]} 13:00",
         "ohlc_raw": {"o": 100, "h": 101, "l": 99, "c": 100},
         "ohlc_adj": {"o": 100, "h": 101, "l": 99, "c": 100}, "volume": 10}
        for d in days
    ]
    sparse = [daily[0], daily[-1]]
    mem60 = [
        {"t": f"{d}1300", "o": 100, "h": 101, "l": 99, "c": 100, "v": 10, "src": "yahoo"}
        for d in days
    ]
    monkeypatch.setattr(tv2, "_mem_bars", lambda sid, interval, market="": list(mem60) if str(interval) in {"60", "60m"} else [])
    payload = {
        "meta": {
            "market": "twse",
            "as_of_date": "20261224",
            "latest_daily_date": "20261224",
            "is_liquidity_frozen": False,
            "is_disposition": False,
            "intraday_availability": {"60m": "ok", "30m": "ok"},
        },
        "verdict": {"direction": "bull", "primary_code": "TREND_DRIFT", "mtf_resonance": "unavailable"},
        "levels": {"defense_px": 90.0, "invalidation_px": 85.0, "confirm_px": 110.0, "targets": []},
        "structure_observations": {},
        "holding_view": {},
        "overlay_segments": [],
        "bars_daily": daily,
        "bars_60m": sparse,
        "bars_30m": [],
        "bars_15m": [],
    }
    assert tv2._60m_covers_recent_days(payload, "20261224") is False
    out = tv2._hydrate_minutes_from_memory(payload, "3596", "20261224", "60m")
    got = {_ymd_bar(b) for b in out["bars_60m"]}
    assert {"20261221", "20261222", "20261223"}.issubset(got)
    same_day = {
        "meta": {"as_of_date": "20261228", "latest_daily_date": "20261228",
                 "intraday_availability": {"60m": "partial"}},
        "bars_60m": [{
            "trade_date": "20261228",
            "timestamp": "2026-12-28 13:00",
            "ohlc_raw": {"o": 1, "h": 1, "l": 1, "c": 1},
        }],
        "bars_30m": [],
        "bars_15m": [],
    }
    status, last = tv2.intraday_status_of(same_day, "60m", tw_market_phase="after")
    assert status == "ok" and last == "20261228"
    warns = tv2._health_warnings(same_day, "stale_prev_day")
    assert all("分 K 只到前一交易日" not in str(w.get("text")) for w in warns)


def _ymd_bar(bar):
    return tv2._ymd(bar.get("trade_date") or bar.get("timestamp") or bar.get("t"))


def test_watchlist_aliases_and_closed_pct(tmp_path, monkeypatch):
    path = _overview_db(tmp_path)
    monkeypatch.setattr(tv2, "_market_open", lambda *a, **k: False)
    tv2._MISC_CACHE.clear()
    now = datetime(2026, 12, 28, 18, 10, tzinfo=TAIPEI)
    code, body = tv2.watchlist_quotes_view("2395,TXF1,TWC00", db_path=path, now=now)
    assert code == 200
    rows = {q["symbol"]: q for q in body["quotes"]}
    assert rows["TXF1"]["name"] == "台指期(日盤)"
    assert rows["TWC00"]["name"] == "櫃買指數"
    assert rows["2395"]["pct_change"] is not None
    assert rows["2395"]["price"] == 2388


def test_anti_patch_negative_assertions():
    for path in (ROOT / "structure_readout.py", ROOT / "chart_payload_v2.py", ROOT / "terminal_v2_api.py"):
        src = path.read_text(encoding="utf-8")
        for needle in ('if symbol ==', 'if sid ==', 'if stock_id ==', 'mode="floor"', "invalidation_separated_by_tick", "/live/terminal", "git add ."):
            assert needle not in src, (path.name, needle)


def test_otc_complete_bar_fills_null_ohlc():
    packed = tm._otc_complete_bar({"date": "2026-12-01", "close": 250.5, "open": None, "high": None, "low": None})
    assert packed["open"] == packed["high"] == packed["low"] == packed["close"] == 250.5
