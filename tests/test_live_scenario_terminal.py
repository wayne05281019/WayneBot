# -*- coding: utf-8 -*-
"""情境終端：沒權杖 401、盤後不是盤中、60 分 K 不借用日高日低。"""
import inspect
import json
import threading
import urllib.error
import urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer
from zoneinfo import ZoneInfo

from live_scenario_terminal import (
    build_tick,
    cached_tick,
    clear_tick_cache,
    minute_bar,
    token_matches,
)


def test_missing_token_never_matches(monkeypatch):
    monkeypatch.delenv("LIVE_TERMINAL_TOKEN", raising=False)
    assert token_matches("anything") is False
    monkeypatch.setenv("LIVE_TERMINAL_TOKEN", "secret-token")
    assert token_matches("") is False
    assert token_matches("nope") is False
    assert token_matches("secret-token") is True


def test_after_close_is_not_live():
    tw = datetime(2026, 12, 16, 13, 31, tzinfo=ZoneInfo("Asia/Taipei"))
    em = datetime(2026, 12, 16, 14, 59, tzinfo=ZoneInfo("Asia/Taipei"))
    em_done = datetime(2026, 12, 16, 15, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    assert build_tick("2330", {"close": 10, "volume": 1}, market="TW", emerging=False, now=tw)["is_live"] is False
    assert build_tick("1260", {"close": 10, "volume": 1}, market="EM", emerging=True, now=em)["is_live"] is True
    assert build_tick("1260", {"close": 10, "volume": 1, "avg_price": 10.2}, market="EM", emerging=True, now=em_done)["is_live"] is False


def test_emerging_hides_book_and_uses_avg_price():
    tick = build_tick(
        "1260",
        {"close": 30, "volume": 10, "avg_price": 30.2, "bid": "31_30", "ask": "32"},
        market="EM",
        emerging=True,
    )
    assert tick["book"] is None
    assert tick["vwap"] == 30.2
    assert tick["vwap_kind"] == "avg_price"
    assert "buy_ratio" not in tick and "sell_ratio" not in tick


def test_listed_without_turnover_hides_vwap():
    tick = build_tick("2330", {"close": 2000, "volume": 100}, market="TW", emerging=False)
    assert tick["vwap"] is None
    assert tick["vwap_kind"] == "hidden"
    assert tick["book"]["bid"] == []


def test_minute_bar_keeps_its_own_high():
    bar = minute_bar({"t": "202612151000", "o": 10, "h": 11, "l": 9, "c": 10.5, "v": 3, "day_high": 99})
    assert bar["h"] == 11
    assert bar["l"] == 9


def test_disposition_tick_has_no_volume_curve():
    tick = build_tick(
        "6213",
        {"close": 20, "volume": 40, "turnover": 800},
        market="TW",
        emerging=False,
        disposition=True,
    )
    assert tick["disposition"] is True
    assert "u_curve" not in tick
    assert "projected_volume" not in tick
    assert tick["vwap_kind"] == "估均"


def test_tick_cache_is_single_flight(monkeypatch):
    clear_tick_cache()
    calls = {"n": 0}

    def fetch():
        calls["n"] += 1
        return {"n": calls["n"]}

    monkeypatch.setattr("live_scenario_terminal.time.monotonic", lambda: 100.0)
    assert cached_tick("2330", fetch)["n"] == 1
    assert cached_tick("2330", fetch)["n"] == 1
    assert calls["n"] == 1


def test_http_live_probe_stays_and_api_is_401(monkeypatch):
    monkeypatch.delenv("LIVE_TERMINAL_TOKEN", raising=False)
    import importlib
    import main

    importlib.reload(main)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), main.HealthHandler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def get(path):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    try:
        code, body = get("/live")
        assert code == 200 and json.loads(body)["live"] is True
        code, body = get("/api/live-scenario/2330/tick")
        assert code == 401 and json.loads(body)["error"] == "unauthorized"
        code, raw = get("/live/terminal/2330")
        assert code == 200 and b"canvas" in raw
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_scenario_button_is_not_on_the_shared_hub():
    import bot_servers

    src = inspect.getsource(bot_servers.WayneTelegramBot._scenario_live_markup)
    hub = inspect.getsource(bot_servers.WayneTelegramBot._hub_keyboard)
    send = inspect.getsource(bot_servers.WayneTelegramBot._send_scenario_forecast)
    assert "即時終端" in src
    assert "即時終端" not in hub
    assert "_scenario_live_markup" in send
