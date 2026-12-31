# -*- coding: utf-8 -*-
"""PR 6D-3G：盤中五檔 REST 備援、主圖今日分K、自選 TXF1／TWC00 即時。tmp_path；零寫正式庫。"""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import fugle_client as fc
import terminal_v2_api as api
from test_pr_f1_fugle_quotebus import FakeSession

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
FAKE_KEY = "fk-TEST-6d3g-not-a-real-key"
OPEN_NOW = datetime(2026, 12, 31, 9, 35, tzinfo=api.TAIPEI)
CLOSED_NOW = datetime(2026, 12, 31, 15, 40, tzinfo=api.TAIPEI)
YDAY = "20261230"
TODAY = "20261231"
SECRET = "ops-6d3g-secret"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.exists() else None


def _handler(path, method="GET", body=None, secret=None):
    raw = b""
    if body is not None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Length": str(len(raw))}
    if secret is not None:
        headers["X-Wayne-Ops-Secret"] = secret
    h = SimpleNamespace(
        path=path, command=method, wfile=io.BytesIO(), rfile=io.BytesIO(raw),
        headers=headers, code=None,
        send_response=lambda code: setattr(h, "code", code),
        send_header=lambda *_: None, end_headers=lambda: None,
    )
    return h


@pytest.fixture(autouse=True)
def _reset():
    api.PAYLOAD_CACHE.clear()
    api._BOOKS_REST.clear()
    api._MISC_CACHE.clear()
    fc.reset_auth_revoked_for_tests()
    yield
    api.PAYLOAD_CACHE.clear()
    api._BOOKS_REST.clear()
    fc.reset_auth_revoked_for_tests()


def _mini_db(tmp_path):
    path = str(tmp_path / "pr6d3g.db")
    sqlite3.connect(path).close()
    return path


def _bar(day, ts, c=100.0):
    raw = {"o": c, "h": c + 1, "l": c - 1, "c": c}
    return {
        "trade_date": day,
        "timestamp": ts,
        "ohlc_raw": raw,
        "ohlc_adj": dict(raw),
        "volume": 10.0,
        "event_flags": [],
    }


def _payload(*, latest=YDAY, as_of=YDAY, extra_minutes=None):
    minutes = [
        _bar(YDAY, "2026-12-30 13:00", 99.0),
    ]
    if extra_minutes:
        minutes.extend(extra_minutes)
    return {
        "meta": {
            "symbol": "3596",
            "name": "冷股",
            "market": "twse",
            "as_of_date": as_of,
            "latest_daily_date": latest,
            "intraday_availability": {"60m": "ok", "30m": "ok"},
            "is_liquidity_frozen": False,
        },
        "verdict": {
            "primary_code": "WAVE_2_TO_3",
            "primary_name_zh": "2轉3",
            "direction": "bull",
            "launch_allowed": True,
            "alternatives": [],
            "elim_rows": [],
            "targets": [],
        },
        "levels": {"defense_px": 90.0, "invalidation_px": 85.0, "confirm_px": 110.0, "targets": []},
        "bars_daily": [_bar(YDAY, YDAY, 99.0)],
        "bars_60m": minutes,
        "bars_30m": [],
        "bars_15m": [],
        "watching_view": {},
        "holding_view": {},
        "overlay_segments": [],
    }


def _nested_book_body():
    return {
        "symbol": "2330",
        "isTrial": False,
        "lastTrial": {"price": 1.0, "size": 1, "time": 1},
        "lastPrice": 500.0,
        "lastTrade": {"price": 500.0, "size": 2, "time": 2},
        "order": {
            "bids": [{"price": 499.5, "size": 3}, {"price": 499.0, "size": 2}],
            "asks": [{"price": 500.5, "size": 4}, {"price": 501.0, "size": 1}],
        },
    }


def test_rest_books_keep_last_trial_residue_and_skip_empty_cache(monkeypatch):
    monkeypatch.setenv("FUGLE_API_KEY", FAKE_KEY)
    nested = _nested_book_body()
    session = FakeSession({"intraday/quote/2330": (200, nested)})
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=session))
    monkeypatch.setattr(fc, "STREAM", fc.StreamGuard())
    monkeypatch.setattr(fc, "intraday_volumes", lambda sid: None)
    got = fc.intraday_books("2330")
    assert got and got["bids"][0]["price"] == 499.5
    assert got["asks"][0]["price"] == 500.5
    code, body = api.orderbook_view("2330")
    assert code == 200
    assert body["orderbook"]["bids"][0]["price"] == 499.5
    assert body["volumes_poc"] is None

    empty = fc.StreamGuard()
    monkeypatch.setattr(fc, "STREAM", empty)
    calls = []

    def rest(sid):
        calls.append(sid)
        if len(calls) == 1:
            return None
        return {
            "symbol": sid,
            "bids": [{"price": 20.0, "size": 1}],
            "asks": [{"price": 21.0, "size": 1}],
            "source": "fugle",
        }

    monkeypatch.setattr(fc, "intraday_books", rest)
    t0 = time.monotonic()
    first = api.orderbook_view("2408")[1]
    second = api.orderbook_view("2408")[1]
    assert time.monotonic() - t0 < 1.0
    assert first["orderbook"] is None
    assert second["orderbook"]["bids"][0]["price"] == 20.0
    assert calls == ["2408", "2408"]


def test_true_preopen_trial_still_dropped(monkeypatch):
    monkeypatch.setenv("FUGLE_API_KEY", FAKE_KEY)
    session = FakeSession({"intraday/quote/2330": (200, {
        "symbol": "2330",
        "isTrial": True,
        "lastTrial": {"price": 999, "size": 1},
        "bids": [{"price": 1, "size": 1}],
        "asks": [{"price": 2, "size": 1}],
    })})
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=session))
    assert fc._is_trial_trade({"isTrial": True, "bids": [{"price": 1}]}) is True
    assert fc.intraday_books("2330") is None
    trade = {"symbol": "AA", "price": 500, "size": 5000, "date": "20261221",
             "isTrial": False, "lastTrial": {"price": 500, "size": 5000}, "aggressor": "buy"}
    assert fc._is_trial_trade(trade) is True
    assert fc.LargeOrderBook().ingest_trade_event(trade) is None


def test_intraday_live_keeps_today_minutes_when_db_is_yesterday(tmp_path, monkeypatch):
    path = _mini_db(tmp_path)
    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: YDAY)
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_sector_rank", lambda *_a, **_k: None)
    today_bar = _bar(TODAY, "2026-12-31 09:00", 101.0)
    payload = _payload(extra_minutes=[today_bar])

    def builder(*_a):
        return payload

    mem = [{"t": TODAY + "1000", "o": 101, "h": 102, "l": 100, "c": 101.5, "v": 3, "src": "fugle"}]
    monkeypatch.setattr(api, "_mem_bars", lambda *_a, **_k: list(mem))
    monkeypatch.setattr(api, "_cold_fetch_minutes", lambda *_a, **_k: True)
    monkeypatch.setattr(api, "_chart_data", lambda *_a, **_k: (
        payload, payload["bars_daily"], {"adj": {}, "raw": {}},
    ))
    monkeypatch.setattr(api, "_repair_open_hour_volume", lambda p, *_a, **_k: p)
    monkeypatch.setattr(api, "_call_bounded", lambda *_a, **_k: None)
    monkeypatch.setattr(api, "_history", lambda *_a, **_k: (110.0, 90.0))
    monkeypatch.setattr(api, "_prefetched", lambda *_a, **_k: set())

    code, live = api.chart_payload_view(
        "3596", "60m", "auto", db_path=path, now=OPEN_NOW, builder=builder, cold_fetch=lambda *_a: True,
    )
    assert code == 200
    assert live["quote_mode"] == "intraday_live"
    days = {b["trade_date"] for b in live["payload"]["bars_60m"]}
    assert TODAY in days
    assert live["as_of_date"] == YDAY

    api.PAYLOAD_CACHE.clear()
    empty_today = _payload()
    monkeypatch.setattr(api, "_chart_data", lambda *_a, **_k: (
        empty_today, empty_today["bars_daily"], {"adj": {}, "raw": {}},
    ))
    code, hydrated = api.chart_payload_view(
        "3596", "60m", "auto", db_path=path, now=OPEN_NOW, cold_fetch=lambda *_a: True,
    )
    assert code == 200
    assert hydrated["quote_mode"] == "intraday_live"
    assert any(b.get("trade_date") == TODAY for b in hydrated["payload"]["bars_60m"])


def test_close_fixed_history_still_cuts_next_day(tmp_path, monkeypatch):
    path = _mini_db(tmp_path)
    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: YDAY)
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_sector_rank", lambda *_a, **_k: None)
    payload = _payload(extra_minutes=[_bar(TODAY, "2026-12-31 09:00", 101.0)])
    builder = lambda *_a: payload
    code, hist = api.chart_payload_view(
        "3596", "60m", "auto", as_of=YDAY, db_path=path, now=OPEN_NOW, builder=builder,
        cold_fetch=lambda *_a: False,
    )
    assert code == 200
    assert hist["quote_mode"] == "close_fixed"
    assert all(b["trade_date"] <= YDAY for b in hist["payload"]["bars_60m"])
    code, after = api.chart_payload_view(
        "3596", "60m", "auto", db_path=path, now=CLOSED_NOW, builder=builder,
        cold_fetch=lambda *_a: False,
    )
    assert code == 200
    assert after["quote_mode"] == "close_fixed"
    assert all(b["trade_date"] <= YDAY for b in after["payload"]["bars_60m"])


def test_watchlist_txf1_twc00_use_live_not_012s(tmp_path, monkeypatch):
    path = _mini_db(tmp_path)
    assert fc.FUGLE_SYMBOLS["TWC00"] == "IX0043"
    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: YDAY)
    monkeypatch.setattr(api, "_market_open", lambda *_a, **_k: True)
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_watch_chip_snapshot", lambda *_a, **_k: {})
    monkeypatch.setattr(api, "_watch_levels", lambda *_a, **_k: {})
    monkeypatch.setattr(api, "_closed_quote_from_db", lambda *_a, **_k: {})
    monkeypatch.setattr(api, "_batch", lambda *_a, **_k: {})
    monkeypatch.setattr(api, "_lookup", lambda *_a, **_k: None)

    def inst(_bus, sid, _latest):
        if sid in api.INDEX_NAMES:
            return "INDEX", False, False, False, {}
        return "TWSE", False, False, False, {}

    monkeypatch.setattr(api, "_instrument", inst)
    monkeypatch.setattr(api, "_live_tx", lambda *_a, **_k: api._field(
        18000.0, 0.5, TODAY, "mis_taifex", "live", update_time="09:35:01",
    ))
    monkeypatch.setattr(api, "_live_index", lambda *_a, **_k: api._field(
        280.0, 0.2, TODAY, "mis", "live", update_time="09:35:01",
    ))
    api._BUS = None
    t0 = time.monotonic()
    code, data = api.watchlist_quotes_view("2395,TXF1,TWC00", db_path=path, now=OPEN_NOW)
    elapsed = time.monotonic() - t0
    assert code == 200
    assert elapsed < 1.0
    rows = {q["symbol"]: q for q in data["quotes"]}
    assert rows["TXF1"]["price"] == 18000.0
    assert rows["TWC00"]["price"] == 280.0
    assert rows["TXF1"]["quote_freshness"] != "pending_live"
    assert rows["TWC00"]["quote_freshness"] != "pending_live"
    assert rows["TXF1"]["live_status"] == "ok"
    assert rows["TWC00"]["live_status"] == "ok"

    monkeypatch.setattr(api, "_market_open", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_closed_quote_from_db", lambda _path, sid: {
        "live_status": "close",
        "live_date": YDAY,
        "price": 1.0 if sid == "TXF1" else 2.0,
        "close": 1.0 if sid == "TXF1" else 2.0,
        "pct_change": 0.0,
        "change_pct_text": "0.0%",
        "change": 0.0,
        "price_source": "index_daily",
    } if sid in api.INDEX_NAMES else {})
    api._BUS = None
    code, closed = api.watchlist_quotes_view("TXF1,TWC00", db_path=path, now=CLOSED_NOW)
    assert code == 200
    got = {q["symbol"]: q for q in closed["quotes"]}
    assert got["TXF1"]["quote_freshness"] == "official_close"
    assert got["TWC00"]["quote_freshness"] == "official_close"


def test_personal_routes_still_401(tmp_path, monkeypatch):
    path = _mini_db(tmp_path)
    monkeypatch.setenv("WAYNE_DB_PATH", path)
    monkeypatch.delenv("WAYNE_OPS_SECRET", raising=False)
    routes = [
        ("GET", "/api/v2/personal/holdings"),
        ("POST", "/api/v2/personal/holdings", {"symbol": "2330", "avg_cost": 100, "shares": 1000}),
        ("DELETE", "/api/v2/personal/holdings/1"),
        ("GET", "/api/v2/personal/watchlist"),
        ("POST", "/api/v2/personal/watchlist", {"symbol": "2330", "star_level": "watch"}),
        ("DELETE", "/api/v2/personal/watchlist/2330"),
        ("GET", "/api/v2/personal/export"),
    ]
    for item in routes:
        method, route = item[0], item[1]
        body = item[2] if len(item) > 2 else None
        h = _handler(route, method, body, secret=None)
        api.handle_request(h, route)
        assert h.code == 401, route
    monkeypatch.setenv("WAYNE_OPS_SECRET", SECRET)
    bad = _handler("/api/v2/personal/export", secret="wrong")
    api.handle_request(bad, "/api/v2/personal/export")
    assert bad.code == 401
    assert SECRET not in json.dumps(json.loads(bad.wfile.getvalue() or b"{}"))


def test_prod_db_untouched():
    if _INITIAL_PROD_DB_SHA is None:
        pytest.skip("無正式庫")
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
