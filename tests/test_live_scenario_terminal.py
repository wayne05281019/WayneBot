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
    presented_token,
    token_matches,
)


def test_cookie_is_accepted_when_header_is_empty():
    class _Headers:
        def get(self, key):
            if key == "Cookie":
                return "live_terminal_token=secret-token"
            return ""

    assert presented_token(_Headers()) == "secret-token"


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


def test_book_keeps_prices_and_sizes():
    tick = build_tick(
        "2330",
        {"close": 10, "volume": 1, "bid": "9_8", "ask": "11_12", "bid_size": "3_4", "ask_size": "5_6"},
        market="TW",
        emerging=False,
    )
    assert tick["book"]["bid"][0] == {"px": 9.0, "lots": 3.0}
    assert tick["book"]["ask"][1] == {"px": 12.0, "lots": 6.0}


def test_live_bar_is_not_counted_as_a_close():
    import pandas as pd
    from live_scenario_terminal import chart_bars

    df = pd.DataFrame([
        {"date": "20261209", "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 10},
        {"date": "20261216", "open": 2, "high": 3, "low": 1, "close": 2.5, "volume": 4, "is_live": True},
    ])
    closed, session = chart_bars(df)
    assert [row["t"] for row in closed] == ["20261209"]
    assert session["live"] is True and session["c"] == 2.5


def test_page_has_token_form_and_search():
    from live_scenario_terminal import page_html

    html = page_html("7717")
    assert 'type="password"' in html
    assert "進入終端" in html
    assert 'id="q"' in html
    assert 'id="main"' in html
    assert "7717" in html
    assert "需要權杖" not in html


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
