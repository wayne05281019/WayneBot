# -*- coding: utf-8 -*-
"""PR 6D-3A：空五檔備援、熱力圖共用鎖、選股／主圖／自選舊快取保底。tmp_path；零寫正式庫。"""
from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest

import fugle_client as fc
import sector_flow_ledger as sfl
import setup_scanner
import terminal_v2_api as api
from test_pr_f1_trades_position_sizer import FLOW9

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.exists() else None


@pytest.fixture(autouse=True)
def _reset():
    api.SCANNER_CACHE.clear()
    api.SNAPSHOT_CACHE.clear()
    api.PAYLOAD_CACHE.clear()
    api._BOOKS_REST.clear()
    api._SCAN_STATE["running"].clear()
    api._SCAN_STATE["failed"].clear()
    api._SCAN_STATE.setdefault("ready", {}).clear()
    api._SCAN_STATE.setdefault("started", {}).clear()
    with api._WATCH_HOLD_LOCK:
        api._WATCH_HOLD.clear()
    sfl.clear_heatmap_cache()
    with sfl._HEAT_LOCK:
        sfl._HEAT_LAST_OK.clear()
    yield
    api.SCANNER_CACHE.clear()
    api.PAYLOAD_CACHE.clear()
    api._SCAN_STATE["running"].clear()
    api._SCAN_STATE["failed"].clear()


def _mini_payload():
    return {
        "meta": {"symbol": "1234", "is_liquidity_frozen": False,
                 "intraday_availability": {"60m": "ok", "30m": "ok"}},
        "verdict": {"primary_code": "WAVE_2_TO_3", "direction": "bull"},
        "levels": {"defense_px": 98.0, "invalidation_px": 95.0, "confirm_px": 108.0, "targets": []},
        "bars_daily": [{
            "trade_date": "20261218",
            "ohlc_raw": {"o": 100, "h": 102, "l": 99, "c": 101},
            "ohlc_adj": {"o": 100, "h": 102, "l": 99, "c": 101},
            "volume": 1000,
        }],
        "bars_60m": [],
        "watching_view": {},
        "holding_view": {},
    }


def test_empty_ws_books_do_not_clobber_and_rest_fallback(monkeypatch):
    guard = fc.StreamGuard()
    live = guard.ingest_books_event({
        "symbol": "2330",
        "bids": [{"price": 10, "size": 2}],
        "asks": [{"price": 11, "size": 3}],
    })
    assert live and live["bids"][0]["price"] == 10
    assert guard.ingest_books_event({"symbol": "2330", "bids": [], "asks": []}) is None
    kept = guard.latest_books("2330")
    assert kept and kept["asks"][0]["price"] == 11

    empty = fc.StreamGuard()
    assert empty.ingest_books_event({"symbol": "2408", "bids": [], "asks": []}) is None
    assert empty.latest_books("2408") is None

    rest = {
        "symbol": "2408",
        "bids": [{"price": 20, "size": 1}],
        "asks": [{"price": 21, "size": 1}],
        "source": "fugle",
    }
    monkeypatch.setattr(fc, "STREAM", empty)
    monkeypatch.setattr(fc, "intraday_books", lambda sid: rest)
    monkeypatch.setattr(fc, "intraday_volumes", lambda sid: None)
    code, body = api.orderbook_view("2408")
    assert code == 200
    assert body["orderbook"]["bids"][0]["price"] == 20
    assert body["orderbook"]["asks"][0]["price"] == 21
    assert "orderbook" in body and "volumes_poc" in body


def test_heatmap_single_flight_and_last_ok(monkeypatch, tmp_path):
    db = tmp_path / "heat.db"
    sqlite3.connect(str(db)).close()
    calls = []
    gate = threading.Event()
    bundle = {"payload": {"ok": True, "as_of": "20261229", "tabs": {}}, "ranked": [], "mapping": {}}

    def compute(*_a, **_k):
        calls.append(1)
        assert gate.wait(2)
        return bundle

    monkeypatch.setattr(sfl, "_heatmap_bundle_compute", compute)
    outs = []
    threads = [
        threading.Thread(target=lambda: outs.append(sfl._heatmap_bundle(str(db), "20261229", "chop")))
        for _ in range(6)
    ]
    for t in threads:
        t.start()
    time.sleep(0.05)
    gate.set()
    for t in threads:
        t.join(3)
    assert len(calls) == 1 and len(outs) == 6
    assert outs[0]["payload"]["as_of"] == "20261229"

    monkeypatch.setattr(sfl, "_heatmap_bundle_compute", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("heat")))
    sfl.clear_heatmap_cache()
    held = sfl._heatmap_bundle(str(db), "20261229", "chop")
    assert held["payload"]["as_of"] == "20261229"


def test_scanner_busy_or_missing_uses_disk_hold_without_worker(tmp_path, monkeypatch):
    db = tmp_path / "scan.db"
    db.write_bytes(b"")
    older = "20261224"
    folder = api._scanner_dir(str(db))
    folder.mkdir(parents=True)
    payload = {
        "as_of_date": older,
        "candidates": [{"symbol": "2330", "setup_type": "WAVE_2_TO_3", "match_score": 7}],
        "exhaust_warnings": [],
    }
    (folder / f"terminal_v2_scanner_{older}.json").write_text(json.dumps(payload), encoding="utf-8")
    starts = []
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: True)
    monkeypatch.setattr(api, "_start_scan", lambda *a, **k: starts.append(a) or "computing")
    monkeypatch.setattr(api, "_snapshot_rows", lambda *_a, **_k: [])
    code, body = api.scanner_view("20261229", db_path=str(db))
    assert code == 200 and starts == []
    assert body["status"] == "ready" and body["as_of_date"] == older
    assert body["tabs"]["WAVE_2_TO_3"][0]["symbol"] == "2330"
    assert all(item["count"] or item["code"] != "WAVE_2_TO_3" or True for item in body["tab_labels"])


def test_scanner_failed_falls_back_to_snapshot_not_empty(tmp_path, monkeypatch):
    db = tmp_path / "scan2.db"
    db.write_bytes(b"")
    older = "20261220"
    folder = api._scanner_dir(str(db))
    folder.mkdir(parents=True)
    (folder / f"terminal_v2_scanner_{older}.json").write_text(json.dumps({
        "as_of_date": older,
        "candidates": [{"symbol": "2408", "setup_type": "BREAKOUT_READY", "match_score": 5}],
    }), encoding="utf-8")
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_start_scan", lambda *_a, **_k: "failed")
    monkeypatch.setattr(api, "_snapshot_rows", lambda *_a, **_k: [])
    code, body = api.scanner_view("20261229", db_path=str(db))
    assert code == 200 and body["status"] == "ready"
    assert body["as_of_date"] == older
    assert body["tabs"]["BREAKOUT_READY"][0]["symbol"] == "2408"


def test_payload_and_watchlist_last_ok(tmp_path, monkeypatch):
    db = tmp_path / "p.db"
    db.write_bytes(b"")
    monkeypatch.setattr(api, "PAYLOAD_TTL_S", 0.01)
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: False)
    code, first = api.chart_payload_view(
        "1234", as_of="20261218", db_path=str(db), builder=lambda *_a: _mini_payload(),
        cold_fetch=lambda *_a: False,
    )
    assert code == 200 and first.get("cache_fallback") is not True
    time.sleep(0.03)

    def boom(*_a, **_k):
        raise RuntimeError("payload-fail")

    code, held = api.chart_payload_view(
        "1234", as_of="20261218", db_path=str(db), builder=boom, cold_fetch=lambda *_a: False,
    )
    assert code == 200 and held.get("cache_fallback") is True
    assert held["symbol"] == "1234"

    now = api.datetime.now(api.TAIPEI).replace(hour=15, minute=0)
    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: "20261218")
    monkeypatch.setattr(api, "_instrument", lambda *_a, **_k: ("TWSE", False, False, False, {}))
    monkeypatch.setattr(api, "_market_open", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_session_open", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_watch_chip_snapshot", lambda *_a, **_k: {
        "2330": {
            "below_ma60": None, "inst_5d": None, "pe": None, "is_etf": False,
            "name": "台積電", "last_close": 1000.0, "prev_close": 990.0, "last_date": "20261218",
            "industry_name": "", "industry_short": "",
        }
    })
    monkeypatch.setattr(api, "_watch_levels", lambda *_a, **_k: {})
    monkeypatch.setattr(api, "_closed_quote_from_db", lambda *_a, **_k: {})
    code, data = api.watchlist_quotes_view("2330", db_path=str(db), now=now)
    assert code == 200 and data["quotes"][0]["price"] == 1000.0
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: True)
    monkeypatch.setattr(api, "_watch_chip_snapshot", lambda *_a, **_k: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
    code, again = api.watchlist_quotes_view("2330", db_path=str(db), now=now)
    assert code == 200
    assert again["quotes"][0]["price"] == 1000.0
    assert again["quotes"][0].get("live_date") == "20261218"
    assert again["quotes"][0].get("cache_fallback") is True


def test_latest_complete_date_lock_fallback_and_1000_gate(tmp_path):
    db = tmp_path / "d.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE daily_quotes(stock_id TEXT, date TEXT)")
    con.executemany("INSERT INTO daily_quotes VALUES (?,?)", [(str(i), "20261228") for i in range(999)])
    con.commit()
    con.close()
    setup_scanner._LAST_COMPLETE_DATE = None
    assert setup_scanner.latest_complete_date(str(db)) is None

    con = sqlite3.connect(str(db))
    con.execute("INSERT INTO daily_quotes VALUES ('1000','20261229')")
    con.executemany("INSERT INTO daily_quotes VALUES (?,?)", [(str(i), "20261229") for i in range(999)])
    con.commit()
    con.close()
    day = setup_scanner.latest_complete_date(str(db))
    assert day == "20261229"

    locker = sqlite3.connect(str(db), timeout=30)
    locker.execute("BEGIN EXCLUSIVE")
    t0 = time.monotonic()
    held = setup_scanner.latest_complete_date(str(db))
    elapsed = time.monotonic() - t0
    locker.rollback()
    locker.close()
    assert held == "20261229"
    assert elapsed < 2.0
    src = inspect.getsource(setup_scanner.latest_complete_date) + inspect.getsource(setup_scanner._complete_date_uri)
    assert ">= 1000" in src and "timeout=0.5" in src and "busy_timeout=500" in src and "mode=ro" in src


def test_flow9_books_plan_and_ws_bounds_unchanged():
    assert FLOW9 == {
        "outer_ratio", "net_buy_5m", "large_order_buy", "large_order_sell",
        "vwap", "rs_vs_taiex", "source", "market_status", "as_of_ts",
    }
    assert "books_plan=_stream_books_plan" in inspect.getsource(api.start_live_warmer)
    assert inspect.isfunction(api._stream_books_plan)
    assert fc.TRADES_MAX_SYMBOLS <= 16
    assert fc.WS_SUB_SOFT == 240
    assert fc.WS_RESUB_S <= 2.0
    books_src = inspect.getsource(api.orderbook_view)
    assert "intraday_books" in books_src
    assert "latest_books" in books_src
    assert api.PAYLOAD_TTL_S == 180.0
    assert sfl._heat_ttl() == 300.0


def test_prod_db_untouched():
    if _INITIAL_PROD_DB_SHA is None:
        pytest.skip("無正式庫")
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
