"""PR F1：富果主更新源接入既有 QuoteBus。外部 HTTP／WS 全 mock，不打真富果或 Yahoo。"""
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import json
import logging
import re
import sqlite3
import time

import pytest
import requests

import fugle_client as fc
import terminal_v2_api as api

pytestmark = pytest.mark.smoke
NOW = datetime(2026, 12, 21, 10, 1, tzinfo=api.TAIPEI)
FAKE_KEY = "fk-TEST-0123456789abcdef"
LEGACY = dict(open=100, high=106, low=99, close=105, volume=200, yesterday_close=100,
              update_time="10:01:00", date="20261221")


def _us(dt):
    return int(dt.timestamp() * 1e6)


def fugle_quote(price=105.0, **over):
    at = _us(NOW)
    raw = {
        "date": "2026-12-21", "type": "EQUITY", "symbol": "AB", "referencePrice": 100,
        "openPrice": 100, "openTime": at - 3_600_000_000, "highPrice": 106, "highTime": at - 60_000_000,
        "lowPrice": 99, "lowTime": at - 120_000_000, "avgPrice": 103.25, "isTrial": False,
        "lastTrade": {"price": price, "size": 3, "time": at},
        "total": {"tradeVolume": 200, "tradeVolumeAtBid": 60, "tradeVolumeAtAsk": 140},
    }
    raw.update(over)
    return raw


class FakeSession:
    def __init__(self, routes=None, exc=None):
        self.routes, self.exc, self.calls = routes or {}, exc, []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(dict(url=url, params=params, headers=headers, timeout=timeout))
        if self.exc:
            raise self.exc
        for frag, (code, body) in self.routes.items():
            if frag in url:
                return SimpleNamespace(status_code=code, json=lambda body=body: body)
        return SimpleNamespace(status_code=404, json=lambda: {})


@pytest.fixture
def clock(monkeypatch):
    real = fc.market_clock
    monkeypatch.setattr(fc, "market_clock", lambda now=None, trading_day=None: real(now or NOW, trading_day))
    return real


@pytest.fixture
def fugle(monkeypatch, clock):
    fc.reset_auth_revoked_for_tests()
    session = FakeSession({"intraday/quote/": (200, fugle_quote())})
    monkeypatch.setenv("FUGLE_API_KEY", FAKE_KEY)
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=session))
    monkeypatch.setattr(fc, "STREAM", fc.StreamGuard())
    return session


@pytest.fixture
def legacy(monkeypatch):
    calls = []
    source = SimpleNamespace(fetch_lookup_quote=lambda sid, market=None: calls.append(sid) or dict(LEGACY))
    monkeypatch.setattr(api, "_quote_source", lambda: source)
    return calls


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = str(tmp_path / "quotes.db")
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE daily_quotes(stock_id, date, market);
        INSERT INTO daily_quotes VALUES ('AB','20261218','TWO'),('CD','20261218','TW');
        CREATE TABLE emerging_quotes(stock_id, date, volume);
        INSERT INTO emerging_quotes VALUES ('EF','20261218',2),('GH','20261218',200);
        CREATE TABLE disposition_notices(stock_id, start_ymd, end_ymd);
        INSERT INTO disposition_notices VALUES ('CD','20261218','20261225');
        CREATE TABLE ex_rights(stock_id, ex_date);
    """)
    con.close()
    snapshot = Path(path).read_bytes()
    monkeypatch.setattr(api, "_db_path", lambda: path)
    monkeypatch.setattr(api, "_latest_date", lambda path: "20261218")
    monkeypatch.setattr(api, "_history", lambda *args: (104, 92))
    monkeypatch.setattr(api, "_build_payload", lambda *args: pytest.fail("tick recomputed verdict"))
    yield path
    assert Path(path).read_bytes() == snapshot


def test_key_present_fugle_is_primary_and_parsed(fugle, legacy, db):
    code, row = api.live_tick_view("AB", now=NOW)
    assert code == 200 and row["price"] == 105 and row["live_status"] == "ok"
    assert legacy == [] and len(fugle.calls) == 1
    assert fugle.calls[0]["headers"] == {"X-API-KEY": FAKE_KEY}
    flow = row["intraday_flow"]
    assert flow["source"] == "fugle" and flow["outer_ratio"] == 0.7 and flow["vwap"] == 103.25
    assert flow["market_status"] == "open" and flow["as_of_ts"].startswith("2026-12-21T10:01")
    assert flow["large_order_buy"] is None and flow["large_order_sell"] is None and flow["net_buy_5m"] is None
    assert fc.health_flags() == {"fugle_configured": True, "fugle_ws_connected": False,
                                 "quote_primary_source": "fugle", "fugle_auth_revoked": False}


def test_no_key_degrades_to_yahoo_mis(monkeypatch, clock, legacy, db):
    monkeypatch.delenv("FUGLE_API_KEY", raising=False)
    session = FakeSession(exc=AssertionError("no network without key"))
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=session))
    row = api.live_tick_view("AB", now=NOW)[1]
    assert row["price"] == 105 and legacy == ["AB"] and session.calls == []
    assert row["intraday_flow"]["source"] == "fallback_yahoo_mis"
    assert row["intraday_flow"]["outer_ratio"] is None and row["intraday_flow"]["vwap"] is None
    assert fc.health_flags()["quote_primary_source"] == "fallback_yahoo_mis"


@pytest.mark.parametrize("official, soft", [(fc.INTRADAY_PER_MIN, 480), (fc.HISTORICAL_PER_MIN, 48)])
def test_soft_limit_80_percent_trips_and_recovers(official, soft):
    now = [0.0]
    lim = fc.SoftLimiter("x", official, clock=lambda: now[0])
    assert lim.soft == soft
    assert all(lim.acquire() for _ in range(soft))
    assert not lim.acquire() and lim.state()["tripped"] and lim.state()["alert"] == "soft_limit"
    now[0] = 59.9
    assert not lim.acquire()
    now[0] = 60.0
    assert lim.acquire()


def test_soft_limit_is_thread_safe():
    from concurrent.futures import ThreadPoolExecutor

    lim = fc.SoftLimiter("x", fc.INTRADAY_PER_MIN)
    with ThreadPoolExecutor(16) as pool:
        granted = sum(pool.map(lambda _: lim.acquire(), range(700)))
    assert granted == 480


def test_ws_subscription_cap_priority_and_blocking():
    assert fc.WS_SUB_SOFT == 240 and fc.WS_CONN_SOFT < fc.WS_CONN_LIMIT
    radar = [f"{9000 + i}" for i in range(400)]
    plan = fc.plan_subscriptions(["2330", "2317"], ["2408", "2330", "1260"], radar,
                                 blocked=lambda s: s in {"1260", "9001"}, cap=999)
    assert len(plan) == 240 and plan[:3] == ["2330", "2317", "2408"]
    assert "1260" not in plan and "9001" not in plan and len(set(plan)) == 240


def test_single_leader_and_one_connection(tmp_path):
    lock = str(tmp_path / "ws.lock")
    a, b = fc.StreamGuard(lock), fc.StreamGuard(lock)
    assert a.acquire_leader() and not b.acquire_leader()
    assert a.open_connection() and not a.open_connection() and not b.open_connection()
    a.close_connection()
    a.release_leader()
    assert b.acquire_leader()
    b.release_leader()
    assert [fc.backoff_s(n) for n in (0, 1, 3, 20)] == [1, 2, 8, 300]


def test_429_backs_off_without_hammering(fugle, monkeypatch):
    session = FakeSession({"intraday/quote/": (429, {})})
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=session))
    assert fc.client().quote("AB") is None and fc.client().last_status == "rate_limited"
    assert fc.client().quote("AB") is None and fc.client().last_status == "soft_limit"
    assert len(session.calls) == 1 and fc.client().intraday.state()["tripped"]
    assert fc.health_flags()["quote_primary_source"] == "fallback_yahoo_mis"


@pytest.mark.parametrize("code", [500, 503])
def test_5xx_trips_after_three(fugle, monkeypatch, code):
    session = FakeSession({"intraday/quote/": (code, {})})
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=session))
    for _ in range(5):
        fc.client().quote("AB")
    assert len(session.calls) == fc.TRIP_AFTER


def test_historical_404_is_empty_and_not_retried(fugle, monkeypatch):
    session = FakeSession({"historical/candles/": (404, {"message": "Not Found"})})
    c = fc.FugleClient(session=session)
    assert c.historical_candles("2330", "2026-12-25", "2026-12-25") == []
    assert c.historical_candles("2330", "2026-12-25", "2026-12-25") == []
    assert len(session.calls) == 1 and c.historical.failures == 0 and not c.historical.state()["tripped"]


def test_trial_match_price_and_volume_are_excluded():
    trial = fugle_quote(isTrial=True, lastTrial={"price": 999, "size": 9999, "time": _us(NOW)},
                        lastPrice=999, highPrice=999, highTime=_us(NOW) + 60_000_000)
    q = fc.normalize_quote(trial)
    assert q["close"] == 105 and q["high"] is None and q["volume"] == 200
    assert 999 not in q.values()
    pre_open = fugle_quote(isTrial=True, lastTrial={"price": 120, "time": _us(NOW)})
    pre_open.pop("lastTrade")
    assert fc.normalize_quote(pre_open) is None


def test_trial_windows_never_reach_fugle(fugle, clock):
    for hm in ((8, 31), (8, 59)):
        when = NOW.replace(hour=hm[0], minute=hm[1])
        assert fc.fetch_quote("AB", "OTC", clock(when)) is None
    assert fugle.calls == []


def test_timeout_bounded_and_ring_stays_756kb(fugle, legacy, db, monkeypatch):
    assert sum(fc.REST_TIMEOUT) <= fc.MAX_WAIT_S == 2.0
    session = FakeSession(exc=requests.Timeout("slow"))
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=session))
    start = time.monotonic()
    row = api.live_tick_view("AB", now=NOW)[1]
    assert time.monotonic() - start < 3.3 and row["price"] == 105 and legacy == ["AB"]
    assert session.calls[0]["timeout"] == fc.REST_TIMEOUT
    bus = api._bus(NOW, db)
    for i in range(61):
        for minute in range(540, 840):
            bus.record(f"S{i}", minute, 10.0, minute)
    assert len(bus.rings) == 60 and sum(map(len, bus.rings.values())) == 756_000


def test_holiday_and_after_hours_stop_polling(fugle, clock):
    xmas = clock(datetime(2026, 12, 25, 10, 0, tzinfo=api.TAIPEI))
    assert {xmas[k] for k in ("tw", "emerging", "tx_day")} == {"closed"} and not xmas["trading_day"]
    assert fc.fetch_quote("2330", "TWSE", xmas) is None
    night = clock(datetime(2026, 12, 25, 3, 0, tzinfo=api.TAIPEI))
    assert night["tx_night"] == "open" and night["tx_night_official_day"] == "20261225"
    evening = clock(datetime(2026, 12, 24, 15, 5, tzinfo=api.TAIPEI))
    assert evening["tx_night_official_day"] == "20261225" and evening["tw"] == "after"
    assert clock(datetime(2026, 12, 25, 16, 0, tzinfo=api.TAIPEI))["tx_night"] == "closed"
    late = clock(datetime(2026, 12, 24, 16, 30, tzinfo=api.TAIPEI))
    assert late["tw"] == "closed" and late["fuse_end_passed"]
    assert fc.fetch_quote("2330", "TWSE", late) is None and fugle.calls == []
    assert fc.fetch_minutes("2330", "20261225", xmas) is None


def test_holiday_live_tick_never_calls_upstream(fugle, legacy, db):
    xmas = datetime(2026, 12, 25, 10, 0, tzinfo=api.TAIPEI)
    row = api.live_tick_view("AB", now=xmas)[1]
    assert row["skip_polling"] and row["intraday_flow"]["market_status"] == "closed"
    assert fugle.calls == [] and legacy == []


def test_disposition_badge_gates_flow_and_frozen_never_fetches(fugle, legacy, db):
    row = api.live_tick_view("CD", now=NOW)[1]
    assert row["event_badges"] == ["處置分盤"] and row["price"] == 105
    assert row["intraday_flow"]["outer_ratio"] is None and row["intraday_flow"]["vwap"] is None
    frozen = api.live_tick_view("EF", now=NOW)[1]
    assert frozen["intraday_status"] == "unavailable_frozen" and frozen["skip_polling"]
    assert frozen["intraday_flow"]["source"] == "unavailable"
    assert len(fugle.calls) == 1 and "/CD" in fugle.calls[0]["url"]
    plan = api._stream_plan(NOW)
    assert "EF" not in plan and "CD" not in plan


def test_generic_disposition_flag_from_feed(fugle, legacy, db, monkeypatch):
    session = FakeSession({"intraday/quote/": (200, fugle_quote(isDisposition=True))})
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=session))
    row = api.live_tick_view("AB", now=NOW)[1]
    assert row["event_badges"] == ["處置分盤"] and row["intraday_flow"]["outer_ratio"] is None


@pytest.mark.parametrize("pct, ctx, want", [
    (-2.0, {"twii_regime": "bull", "us_sox_night_flag": "tailwind"}, "risk_off"),
    (-2.01, {}, "risk_off"),
    (-1.99, {"twii_regime": "neutral"}, "chop"),
    (0.5, {"twii_regime": "bull", "us_sox_night_flag": "tailwind"}, "tailwind"),
    (None, {"twii_regime": "unavailable"}, None),
])
def test_macro_regime_boundary(pct, ctx, want):
    assert api.macro_regime(pct, ctx) == want


@pytest.mark.parametrize("when, us, tz", [
    (datetime(2026, 12, 24, 22, 31, tzinfo=api.TAIPEI), "open", "EST"),
    (datetime(2026, 12, 24, 22, 29, tzinfo=api.TAIPEI), "pre", "EST"),
    (datetime(2026, 7, 1, 21, 31, tzinfo=api.TAIPEI), "open", "EDT"),
    (datetime(2026, 7, 1, 21, 29, tzinfo=api.TAIPEI), "pre", "EDT"),
    (datetime(2026, 7, 2, 4, 1, tzinfo=api.TAIPEI), "after", "EDT"),
])
def test_us_session_follows_dst(when, us, tz):
    got = fc.market_clock(when)
    assert (got["us"], got["us_tz"]) == (us, tz)


def test_health_and_logs_never_leak_key(fugle, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    for exc in (requests.ConnectionError(f"boom {FAKE_KEY}"), requests.Timeout("slow")):
        monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=FakeSession(exc=exc)))
        fc.client().quote("2330")
    text = json.dumps(fc.health_flags()) + caplog.text
    for i in range(len(FAKE_KEY) - 3):
        assert FAKE_KEY[i:i + 4] not in text
    assert set(fc.health_flags()) == {
        "fugle_configured", "fugle_ws_connected", "quote_primary_source", "fugle_auth_revoked",
    }
    main_src = Path(api.__file__).with_name("main.py").read_text(encoding="utf-8")
    assert "from fugle_client import health_flags" in main_src and "FUGLE_API_KEY" not in main_src


LEGACY_TICK_KEYS = {"symbol", "market", "official_date", "live_status", "skip_polling", "estimated_volume",
                    "ex_rights_note", "trigger_state", "distances", "session_confirm_note", "live_date",
                    "update_time", "price", "close", "volume", "pct_change", "change_pct_text", "change",
                    "live_target_rrs", "live_reached", "limit_up", "limit_down", "price_text", "change_text",
                    "session_ohlc", "naked_k_text", "ranges", "live_daily_bar"}


def test_live_tick_and_watchlist_backward_compatible(monkeypatch, clock, legacy, db):
    monkeypatch.delenv("FUGLE_API_KEY", raising=False)
    row = api.live_tick_view("AB", now=NOW)[1]
    assert LEGACY_TICK_KEYS <= set(row)
    assert (row["action_signal"], row["action_reason"], row["is_etf"], row["event_badges"]) == ("undefined", None, False, [])
    assert set(row["intraday_flow"]) == {"outer_ratio", "net_buy_5m", "large_order_buy", "large_order_sell",
                                         "vwap", "rs_vs_taiex", "source", "market_status", "as_of_ts"}
    import midday_review

    monkeypatch.setattr(midday_review, "fetch_mis_batch", lambda ids, db, timeout: {s: dict(LEGACY) for s in ids})
    api._bus(NOW, db).quotes.clear()
    code, data = api.watchlist_quotes_view("AB,CD", now=NOW)
    keys = set(data)
    assert code == 200
    assert {"quotes", "skip_polling"}.issubset(keys)
    assert keys <= {"quotes", "skip_polling", "sparks"}
    if "sparks" in data:
        assert isinstance(data["sparks"], dict)
    assert [q["symbol"] for q in data["quotes"]] == ["AB", "CD"] and data["quotes"][0]["price"] == 105
    assert list(api._bus(NOW, db).watch)[:2] == ["AB", "CD"]


def test_watchlist_batch_uses_ws_snapshot_not_rest(fugle, db, monkeypatch):
    import midday_review

    fc.STREAM.put("AB", fc.normalize_quote(fugle_quote(price=107)))
    seen = []
    monkeypatch.setattr(midday_review, "fetch_mis_batch", lambda ids, db, timeout: seen.extend(ids) or {s: dict(LEGACY) for s in ids})
    data = api.watchlist_quotes_view("AB,CD", now=NOW)[1]
    assert {q["symbol"]: q["price"] for q in data["quotes"]} == {"AB": 107, "CD": 105}
    assert seen == ["CD"] and fugle.calls == []


def test_net_buy_5m_needs_five_minutes(db):
    bus = api._bus(NOW, db)
    assert bus.net_buy_5m("AB", 600, 60, 140) is None
    assert bus.net_buy_5m("AB", 604, 70, 160) is None
    assert bus.net_buy_5m("AB", 605, 80, 200) == 40.0
    assert bus.net_buy_5m("AB", 606, None, 1) is None


def test_rs_vs_taiex_only_from_cached_index(fugle, legacy, db):
    bus = api._bus(NOW, db)
    bus.quotes.put("TWII", {"close": 102, "yesterday_close": 100})
    assert api.live_tick_view("AB", now=NOW)[1]["intraday_flow"]["rs_vs_taiex"] == 3.0


def test_minute_mem_takes_fugle_today_and_yahoo_history(fugle, monkeypatch):
    import kline_hop

    yahoo = [{"t": "202612180901", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
             {"t": "202612210901", "o": 2, "h": 2, "l": 2, "c": 2, "v": 2}]
    candles = {"data": [{"date": "2026-12-21T09:01:00.000+08:00", "open": 5, "high": 6, "low": 4,
                         "close": 5.5, "volume": 12}]}
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=FakeSession({"intraday/candles/": (200, candles)})))
    monkeypatch.setattr(kline_hop, "_download_yahoo_minutes", lambda sid, iv: list(yahoo))
    bars = api._fetch_yahoo_minutes_bounded("AB", "1")
    assert [b["t"] for b in bars] == ["202612180901", "202612210901"]
    assert bars[-1]["c"] == 5.5 and bars[-1]["src"] == "fugle" and bars[0]["c"] == 1
    bars60 = api._fetch_yahoo_minutes_bounded("AB", "60")
    assert [b["t"] for b in bars60] == ["202612180901", "202612210901"]
    assert bars60[-1]["src"] == "fugle" and bars60[0]["c"] == 1
    monkeypatch.delenv("FUGLE_API_KEY")
    assert api._fetch_yahoo_minutes_bounded("AB", "1") == yahoo
    assert "MINUTE_MEM = TTLSingleFlight" in Path(api.__file__).read_text(encoding="utf-8")
    assert "TTLSingleFlight" not in Path(fc.__file__).read_text(encoding="utf-8")


@pytest.fixture
def overview_db(tmp_path, monkeypatch):
    path = str(tmp_path / "ov.db")
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE index_daily(date, symbol, close, ma20);
        INSERT INTO index_daily VALUES ('20261223','TWII',39000,0),('20261224','TWII',38200,0),
                                       ('20261224','SOX',9600,0);
        CREATE TABLE futures_daily(date, symbol, session, contract_month, close, pct_change);
        INSERT INTO futures_daily VALUES ('20261224','TX','regular','202701',38100,-2.4),
                                         ('20261224','TX','night','202701',38300,0.5);
        CREATE TABLE us_overnight(as_of, payload);
        CREATE TABLE tw_holidays(ymd, kind);
    """)
    con.execute("INSERT INTO us_overnight VALUES (?,?)", ("20261224", json.dumps(
        {"us_phase": "post", "us_session": "20261223", "ixic_px": 24000.5, "ixic_pct": -1.2,
         "tsm_px": 340.1, "tsm_pct": -3.0})))
    con.commit()
    con.close()
    api._MISC_CACHE.clear()
    yield path
    api._MISC_CACHE.clear()


def test_market_overview_closed_day_reads_db_honestly(overview_db, monkeypatch, fugle):
    snapshot = Path(overview_db).read_bytes()
    monkeypatch.setattr(api, "_lookup", lambda *a: pytest.fail("closed day must not hit live upstream"))
    code, data = api.market_overview_view(db_path=overview_db, now=datetime(2026, 12, 25, 10, 0, tzinfo=api.TAIPEI))
    assert code == 200 and data["market_status"] == "closed"
    f = data["fields"]
    assert f["taiex"]["value"] == 38200 and f["taiex"]["pct_change"] == round((38200 / 39000 - 1) * 100, 2)
    assert f["otc"]["status"] == "missing" and f["otc"]["change"] is None
    assert f["tx_day"]["value"] == 38100 and f["tx_night"]["value"] == 38300
    assert f["nasdaq"]["value"] == 24000.5 and f["tsm_adr"]["pct_change"] == -3.0
    assert f["sox"]["source"] == "index_daily" and f["sox"]["pct_change"] is None
    assert f["tsmc"]["status"] == "missing"
    assert data["missing"] == ["otc", "tsmc"] and data["macro_regime"] == "risk_off"
    assert set(f) == {"taiex", "otc", "tx_day", "tx_night", "sox", "nasdaq", "tsm_adr", "tsmc"}
    assert Path(overview_db).read_bytes() == snapshot and fugle.calls == []


def test_market_overview_empty_db_is_null_not_fake(tmp_path, fugle):
    path = str(tmp_path / "empty.db")
    sqlite3.connect(path).close()
    api._MISC_CACHE.clear()
    data = api.market_overview_view(db_path=path, now=datetime(2026, 12, 25, 10, 0, tzinfo=api.TAIPEI))[1]
    assert all(v["value"] is None and v["status"] == "missing" for v in data["fields"].values())
    assert data["macro_regime"] is None and data["macro_regime_status"] == "missing"
    api._MISC_CACHE.clear()


def test_market_overview_route_is_read_only(monkeypatch):
    sent = []
    monkeypatch.setattr(api, "market_overview_view", lambda: (200, {"ok": 1}))
    monkeypatch.setattr(api, "_send_json", lambda h, code, payload, cache: sent.append((code, payload, cache)))
    api.handle_request(SimpleNamespace(path="/api/v2/market-overview"), "/api/v2/market-overview")
    assert sent == [(200, {"ok": 1}, "no-store")]


def _candle(volume=12000, **over):
    body = {
        "type": "EQUITY", "market": "TSE",
        "data": [{"date": "2026-12-21T09:01:00.000+08:00", "open": 5, "high": 6, "low": 4,
                  "close": 5.5, "volume": volume}],
    }
    body.update(over)
    return body


@pytest.mark.parametrize("kwargs, body_over, want", [
    ({"market": "ESB"}, {}, 12.0),
    ({"market": "EM"}, {}, 12.0),
    ({}, {"type": "ODDLOT"}, 12.0),
    ({}, {"market": "PSB"}, 12.0),
    ({}, {}, 12000.0),
    ({"market": "TWSE"}, {"type": "EQUITY", "market": "TSE"}, 12000.0),
])
def test_minute_bars_shares_to_lots_only_for_emerging_or_oddlot(fugle, monkeypatch, kwargs, body_over, want):
    session = FakeSession({"intraday/candles/": (200, _candle(**body_over))})
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=session))
    bars = fc.client().minute_bars("1260", **kwargs)
    assert [b["v"] for b in bars] == [want]
    assert session.calls and "intraday/candles/1260" in session.calls[0]["url"]


def test_index_minutes_never_treat_turnover_as_lots(fugle, monkeypatch):
    import kline_hop

    session = FakeSession({"intraday/candles/": (200, _candle(volume=9_999_999, type="INDEX"))})
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=session))
    assert fc.client().minute_bars("2330") == []
    assert fc.client().minute_bars("TWII") == []
    assert fc.client().minute_bars("OTC") == []
    assert fc.client().minute_bars("IX0001", market="INDEX") == []
    n = len(session.calls)
    assert n == 1
    clock = fc.market_clock(NOW)
    assert fc.fetch_minutes("TWII", "20261221", clock) is None
    assert fc.fetch_minutes("OTC", "20261221", clock) is None
    assert fc.fetch_minutes("2330", "20261221", clock, market="INDEX") is None
    assert len(session.calls) == n
    monkeypatch.setattr(kline_hop, "_download_yahoo_minutes", lambda sid, iv: [{"t": "202612210901", "v": 1}])
    api._fetch_yahoo_minutes_bounded("TWII", "1")
    api._fetch_yahoo_minutes_bounded("2330", "1", market="INDEX")
    assert len(session.calls) == n


def test_non_disposition_badge_does_not_gate_flow(fugle, legacy, db, monkeypatch):
    seen = []
    real = api._flow

    def spy(bus, sid, q, now, clock, market, gate_off, **kwargs):
        seen.append(gate_off)
        return real(bus, sid, q, now, clock, market, gate_off, **kwargs)

    monkeypatch.setattr(api, "_flow", spy)
    row = api.live_tick_view("AB", now=NOW)[1]
    assert seen == [False] and row["intraday_flow"]["outer_ratio"] == 0.7
    api.live_tick_view("CD", now=NOW)
    assert seen[-1] is True
    badges = ["法說 D-2"]
    assert ("處置分盤" in badges) is False
    clock = fc.market_clock(NOW)
    q = fc.normalize_quote(fugle_quote())
    bus = api._bus(NOW, db)
    keep = api._flow(bus, "AB", q, NOW, clock, "OTC", "處置分盤" in badges)
    shut = api._flow(bus, "AB", q, NOW, clock, "OTC", "處置分盤" in ["處置分盤", "法說 D-2"])
    assert keep["outer_ratio"] == 0.7 and keep["vwap"] == 103.25
    assert shut["outer_ratio"] is None and shut["vwap"] is None


def test_anti_patch_locks_in_new_module():
    src = Path(fc.__file__).read_text(encoding="utf-8")
    for bad in (r"if\s+symbol\s*==", r"if\s+sid\s*==", r'mode\s*=\s*"floor"', "invalidation_separated_by_tick",
                r"INSERT\s+INTO", r"UPDATE\s+\w+\s+SET", "/live/terminal", r"fk-[A-Za-z0-9]"):
        assert not re.search(bad, src), bad
    assert 'os.getenv("FUGLE_API_KEY")' in src
