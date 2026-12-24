# -*- coding: utf-8 -*-
"""OPS-HARDEN：寫庫路由驗密鑰、原文遮蔽、/health 觀測欄、台北時區、2027 休市、興櫃量單位。"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta
from http.server import ThreadingHTTPServer
from http.client import HTTPConnection
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import data_fetcher
import fugle_client as fc
import main
import terminal_v2_api as api
import theme_screener_http
import tw_holidays

ROOT = Path(__file__).resolve().parents[1]
TAIPEI = ZoneInfo("Asia/Taipei")
OPS_SECRET = "ops-secret-for-test"
FUGLE_KEY = "fugle-key-for-test"
BOT_TOKEN = "123456:bot-token-for-test"


@pytest.fixture()
def db(tmp_path, monkeypatch):
    from wayne_db import ensure_core_schema

    path = str(tmp_path / "ops.db")
    ensure_core_schema(path)
    monkeypatch.setenv("WAYNE_DB_PATH", path)
    monkeypatch.setenv("WAYNE_BOOT_GRACE_SECONDS", "0")
    monkeypatch.setattr(main, "_PROCESS_STARTED_AT", 0.0)
    monkeypatch.setattr(main, "_HEALTH_DATA_CACHE", {"at": 0.0, "payload": None})
    return path


@pytest.fixture()
def http(db):
    server = ThreadingHTTPServer(("127.0.0.1", 0), main.HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def request(method, path, body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", server.server_address[1], timeout=20)
        data = None if body is None else json.dumps(body).encode("utf-8")
        conn.request(method, path, body=data, headers=headers or {})
        resp = conn.getresponse()
        text = resp.read().decode("utf-8")
        conn.close()
        return resp.status, json.loads(text), text

    try:
        yield request
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# POST /api/screener/override
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("env_secret, headers", [
    (None, {}),
    (None, {"X-Wayne-Ops-Secret": ""}),
    (None, {"X-Wayne-Ops-Secret": OPS_SECRET}),
    ("", {"X-Wayne-Ops-Secret": ""}),
    (OPS_SECRET, {}),
    (OPS_SECRET, {"X-Wayne-Ops-Secret": "wrong"}),
])
def test_screener_override_is_fail_closed(http, monkeypatch, env_secret, headers):
    if env_secret is None:
        monkeypatch.delenv("WAYNE_OPS_SECRET", raising=False)
    else:
        monkeypatch.setenv("WAYNE_OPS_SECRET", env_secret)
    touched = []
    monkeypatch.setattr(theme_screener_http, "handle_screener_post", lambda *a: touched.append(a))
    code, body, _ = http("POST", "/api/screener/override", {"stock_id": "7717"}, headers)
    assert code in (401, 403) and body == {"ok": False, "error": "unauthorized"}
    assert touched == []


def test_screener_override_accepts_correct_secret(http, monkeypatch):
    monkeypatch.setenv("WAYNE_OPS_SECRET", OPS_SECRET)
    touched = []

    def fake(route, raw, path):
        touched.append(json.loads(raw))
        return 200, b'{"ok": true}', "application/json; charset=utf-8"

    monkeypatch.setattr(theme_screener_http, "handle_screener_post", fake)
    code, body, _ = http("POST", "/api/screener/override", {"stock_id": "7717"},
                         {"X-Wayne-Ops-Secret": OPS_SECRET})
    assert code == 200 and body == {"ok": True}
    assert touched == [{"stock_id": "7717"}]


# ---------------------------------------------------------------------------
# POST /ops/biaoke-search
# ---------------------------------------------------------------------------
CLUB_TEXT = "關鍵字" + "社團原文不得外洩" * 120


def _seed_post(path):
    from biaoke_desk import ensure_biaoke_posts_table

    ensure_biaoke_posts_table(path)
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, kind, layer, parent, text)"
        " VALUES ('p1', '2026-12-24', '10:00', 'post', 0, '', ?)",
        (CLUB_TEXT,),
    )
    conn.commit()
    conn.close()


@pytest.mark.parametrize("extra", [{}, {"full": True, "include_text": True, "redact": False}])
def test_biaoke_search_never_returns_raw_text(http, db, monkeypatch, extra):
    monkeypatch.setenv("WAYNE_OPS_SECRET", OPS_SECRET)
    _seed_post(db)
    code, body, raw = http("POST", "/ops/biaoke-search", {"q": "關鍵字", **extra},
                           {"X-Wayne-Ops-Secret": OPS_SECRET})
    assert code == 200 and body["ok"] and body["n"] == 1
    assert set(body) == {"ok", "kind", "q", "since", "n", "rows", "error", "note"}
    assert body["rows"][0] == {
        "id": "p1", "date": "2026-12-24", "time": "10:00", "kind": "post", "layer": 0,
        "parent": "", "text": "[redacted]", "redacted": True, "text_len": len(CLUB_TEXT),
    }
    assert "社團原文" not in raw


def test_biaoke_search_still_requires_secret(http, db, monkeypatch):
    monkeypatch.setenv("WAYNE_OPS_SECRET", OPS_SECRET)
    _seed_post(db)
    code, _, raw = http("POST", "/ops/biaoke-search", {"q": "關鍵字"})
    assert code == 401 and "p1" not in raw


# ---------------------------------------------------------------------------
# GET /health
# ---------------------------------------------------------------------------
OLD_HEALTH_KEYS = {
    "service", "serving", "booting", "uptime_s", "boot_grace_s", "git_sha", "update",
    "update_note", "stt_ok", "biaoke_live_ok", "cmoney_ok", "cmoney_comment_http",
    "biaoke_n", "biaoke_replies", "biaoke_latest_id", "biaoke_latest_at", "tx_15_n",
    "tx_zip_n", "db_ok", "polling_alive", "polling_age_s", "serving_reasons", "disk_ok",
    "disk_alert", "biaoke_seed_ok", "private_n", "fugle_configured", "fugle_ws_connected",
    "quote_primary_source", "data_ok", "cap", "latest_complete", "reasons", "busy_gate",
    "data_hygiene", "ok", "status",
}


def test_health_exposes_new_fields_without_secrets(http, monkeypatch):
    monkeypatch.setenv("WAYNE_OPS_SECRET", OPS_SECRET)
    monkeypatch.setenv("FUGLE_API_KEY", FUGLE_KEY)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", BOT_TOKEN)
    monkeypatch.setattr(fc, "_CLIENT", None)
    monkeypatch.setattr(api, "_BUS", None)
    monkeypatch.setattr(fc, "STREAM", fc.StreamGuard())
    code, body, raw = http("GET", "/health")
    assert code == 200
    assert OLD_HEALTH_KEYS <= set(body)
    assert isinstance(body["tw_closed_today"], bool)
    assert body["tw_market_phase"] in fc.MARKET_STATUSES
    assert body["fugle_limiter_tripped"] is False
    assert body["live_cache"] == {"quotes": 0, "rings": 0, "ws_latest": 0}
    assert api._BUS is None, "健檢不准建立 QuoteBus"
    for secret in (OPS_SECRET, FUGLE_KEY, BOT_TOKEN):
        assert secret not in raw


def test_health_reports_limiter_trip_and_cache_counts(http, db, monkeypatch):
    client = fc.FugleClient()
    monkeypatch.setattr(fc, "_CLIENT", client)
    stream = fc.StreamGuard()
    stream.put("AB", {"close": 1})
    monkeypatch.setattr(fc, "STREAM", stream)
    bus = api.QuoteBus("20261225", db)
    bus.quotes.put("AB", {"close": 1})
    bus.record("AB", 600, 10.0, 1)
    bus.record("CD", 600, 10.0, 1)
    monkeypatch.setattr(api, "_BUS", bus)

    body = http("GET", "/health")[1]
    assert body["fugle_limiter_tripped"] is False
    assert body["live_cache"] == {"quotes": 1, "rings": 2, "ws_latest": 1}

    client.historical.fail("rate_limited")
    assert http("GET", "/health")[1]["fugle_limiter_tripped"] is True


def test_limiter_tripped_getter_toggles(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(fc, "_CLIENT", None)
    assert fc.limiter_tripped() is False and fc._CLIENT is None
    client = fc.FugleClient(clock=lambda: now[0])
    monkeypatch.setattr(fc, "_CLIENT", client)
    assert fc.limiter_tripped() is False
    client.intraday.fail("rate_limited")
    assert fc.limiter_tripped() is True
    now[0] += 3600
    assert fc.limiter_tripped() is False
    assert not client.intraday.acquire(client.intraday.soft + 1)
    assert fc.limiter_tripped() is True


@pytest.mark.parametrize("when, closed, phase", [
    (datetime(2026, 12, 25, 10, 0, tzinfo=TAIPEI), True, "closed"),
    (datetime(2026, 12, 26, 10, 0, tzinfo=TAIPEI), True, "closed"),
    (datetime(2027, 2, 4, 10, 0, tzinfo=TAIPEI), True, "closed"),
    (datetime(2027, 1, 4, 8, 45, tzinfo=TAIPEI), False, "pre"),
    (datetime(2027, 1, 4, 10, 0, tzinfo=TAIPEI), False, "open"),
    (datetime(2027, 1, 4, 14, 0, tzinfo=TAIPEI), False, "after"),
    (datetime(2027, 1, 4, 17, 0, tzinfo=TAIPEI), False, "closed"),
])
def test_tw_market_fields(db, monkeypatch, when, closed, phase):
    monkeypatch.setattr(main, "_taipei_now", lambda: when)
    assert main._tw_market_fields(True) == {"tw_closed_today": closed, "tw_market_phase": phase}


def test_tw_market_fields_sees_typhoon_row(db, monkeypatch):
    tw_holidays.ensure_tw_holidays_table(db)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO tw_holidays VALUES ('20270105', 'full_close', '颱風停班', 'dgpa', '')")
    conn.commit()
    conn.close()
    tw_holidays.clear_tw_holiday_row_cache(db)
    monkeypatch.setattr(main, "_taipei_now", lambda: datetime(2027, 1, 5, 10, 0, tzinfo=TAIPEI))
    assert main._tw_market_fields(True)["tw_closed_today"] is True


def test_tw_market_fields_never_creates_db(tmp_path, monkeypatch):
    missing = tmp_path / "not-yet-downloaded.db"
    monkeypatch.setenv("WAYNE_DB_PATH", str(missing))
    main._tw_market_fields(False)
    assert not missing.exists()


# ---------------------------------------------------------------------------
# data_fetcher：主機時區不影響台北盤中切點
# ---------------------------------------------------------------------------
@pytest.fixture(params=["UTC", "Asia/Taipei"])
def host_tz(request):
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("TZ", request.param)
        time.tzset()
        yield request.param
    time.tzset()


def _freeze(monkeypatch, taipei_wall):
    instant = datetime.fromisoformat(taipei_wall).replace(tzinfo=TAIPEI)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return datetime.fromtimestamp(instant.timestamp())
            return instant.astimezone(tz)

    monkeypatch.setattr(data_fetcher, "datetime", Frozen)
    monkeypatch.setattr("config.taipei_now", lambda: Frozen.now(TAIPEI))
    monkeypatch.setattr(data_fetcher, "taipei_now", lambda: Frozen.now(TAIPEI), raising=False)


def _fetcher(path):
    fetcher = data_fetcher.DataFetcher.__new__(data_fetcher.DataFetcher)
    fetcher.db_path = path
    return fetcher


@pytest.mark.parametrize("wall, spliced", [
    ("2026-12-24T02:00:00", False),
    ("2026-12-24T08:59:59", False),
    ("2026-12-24T09:00:00", True),
    ("2026-12-24T12:00:00", True),
    ("2026-12-24T15:30:00", True),
    ("2026-12-24T15:30:01", False),
    ("2026-12-24T17:30:00", False),
])
def test_intraday_splice_uses_taipei_clock(db, monkeypatch, host_tz, wall, spliced):
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO daily_quotes (date, stock_id, stock_name, market, open, high, low, close,"
        " volume, turnover_k, pct_change, avg_price)"
        " VALUES ('20261223', '2330', '台積電', 'TWSE', 1, 1, 1, 1, 1, 1, 0, 1)"
    )
    conn.commit()
    conn.close()
    _freeze(monkeypatch, wall)
    fetcher = _fetcher(db)
    monkeypatch.setattr(fetcher, "get_realtime_quotes", lambda ids: {
        "2330": {"stock_name": "台積電", "current_price": 2.0, "open": 2.0, "high": 2.0,
                 "low": 2.0, "volume": 5, "pct_change": 1.0},
    })
    df = fetcher.get_combined_history("2330")
    assert list(df["date"].astype(str)) == ["20261223"] + (["20261224"] if spliced else [])


def test_taipei_now_is_utc_plus_8_on_any_host(host_tz):
    assert data_fetcher.taipei_now().utcoffset() == timedelta(hours=8)


def test_data_fetcher_has_no_naive_clock_calls():
    src = (ROOT / "data_fetcher.py").read_text(encoding="utf-8")
    assert re.findall(r"datetime\.now\(\)|date\.today\(\)|datetime\.today\(\)|utcnow\(", src) == []


# ---------------------------------------------------------------------------
# tw_holidays：2027（民國 116 年）
# ---------------------------------------------------------------------------
CLOSED_2027 = (
    "20270101", "20270202", "20270203", "20270204", "20270205", "20270208", "20270209",
    "20270210", "20270301", "20270405", "20270406", "20270430", "20270609", "20270915",
    "20270928", "20271011", "20271025", "20271224", "20271231",
)


def test_2027_calendar_on_cold_empty_db(tmp_path):
    path = str(tmp_path / "cold.db")
    kinds = {}
    day = date(2027, 1, 1)
    while day.year == 2027:
        ymd = day.strftime("%Y%m%d")
        kinds[ymd] = tw_holidays.lookup_tw_session(ymd, path)["kind"]
        day += timedelta(days=1)
    assert tuple(sorted(y for y, k in kinds.items() if k == "full_close")) == CLOSED_2027
    assert sum(1 for k in kinds.values() if k == "open") == 242
    for ymd in ("20270104", "20270201", "20270211", "20271230"):
        assert kinds[ymd] == "open"
    assert kinds["20270101"] == "full_close"


# ---------------------------------------------------------------------------
# fugle_client：興櫃量單位、美股休市
# ---------------------------------------------------------------------------
def _quote(market, volume=1268655, at_bid=268655, at_ask=1000000):
    at = int(datetime(2026, 12, 24, 10, 0, tzinfo=TAIPEI).timestamp() * 1_000_000)
    body = {
        "type": "EQUITY", "date": "2026-12-24",
        "lastTrade": {"price": 50, "time": at},
        "total": {"tradeVolume": volume, "tradeVolumeAtBid": at_bid, "tradeVolumeAtAsk": at_ask},
    }
    if market is not None:
        body["market"] = market
    return body


def _volumes(q):
    return q["volume"], q["flow_raw"]["at_bid"], q["flow_raw"]["at_ask"]


def test_esb_quote_volumes_are_lots():
    q = fc.normalize_quote(_quote("ESB"))
    assert _volumes(q) == (1268.655, 268.655, 1000.0)
    assert fc.outer_ratio(q["flow_raw"]) == round(1000000 / 1268655, 4)


def test_psb_matches_minute_bar_convention():
    assert fc.normalize_quote(_quote("PSB"))["volume"] == 1268.655


@pytest.mark.parametrize("market", ["TSE", "OTC", "TIB", None])
def test_listed_quote_volumes_are_untouched(market):
    assert _volumes(fc.normalize_quote(_quote(market))) == (1268655, 268655, 1000000)


@pytest.mark.parametrize("value, want", [(None, None), (0, 0.0), ("x", None), (float("nan"), None)])
def test_esb_missing_or_bad_volume_is_safe(value, want):
    q = fc.normalize_quote(_quote("ESB", value, value, value))
    assert _volumes(q) == (want, want, want)


def test_esb_minute_bars_divide_once(monkeypatch):
    monkeypatch.setenv("FUGLE_API_KEY", FUGLE_KEY)

    class Resp:
        status_code = 200

        def json(self):
            return {"type": "EQUITY", "market": "ESB", "data": [
                {"date": "2026-12-24T09:01:00.000+08:00", "open": 5, "high": 6, "low": 4,
                 "close": 5, "volume": 12000}]}

    class Session:
        def get(self, *a, **k):
            return Resp()

    bars = fc.FugleClient(session=Session()).minute_bars("AB", market="EM")
    assert [b["v"] for b in bars] == [12.0]


@pytest.mark.parametrize("when, us", [
    (datetime(2026, 12, 25, 22, 31, tzinfo=TAIPEI), "closed"),
    (datetime(2027, 1, 1, 22, 31, tzinfo=TAIPEI), "closed"),
    (datetime(2027, 12, 24, 22, 31, tzinfo=TAIPEI), "closed"),
    (datetime(2026, 12, 28, 22, 31, tzinfo=TAIPEI), "open"),
    (datetime(2026, 12, 25, 1, 59, tzinfo=TAIPEI), "open"),
    (datetime(2026, 12, 25, 2, 0, tzinfo=TAIPEI), "after"),
    (datetime(2026, 12, 25, 6, 0, tzinfo=TAIPEI), "closed"),
])
def test_us_session_follows_nyse_calendar(when, us):
    assert fc.market_clock(when)["us"] == us
