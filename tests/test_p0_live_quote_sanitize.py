# -*- coding: utf-8 -*-
"""P0：即時報價五檔校驗、逾時延遲降級、1m 錄製器保護。純離線 mock。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sqlite3
import threading

import pytest

import live_quote
import terminal_v2_api as api

pytestmark = pytest.mark.smoke

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 21, 10, 1, tzinfo=api.TAIPEI)
QUOTE = dict(
    open=292.5, high=294.0, low=292.0, close=293.0, last_trade=293.0, volume=200,
    yesterday_close=290.0, update_time="10:01:00", date="20261221",
    bid1=292.5, ask1=293.0, price_source="book_mid",
)


@pytest.fixture(autouse=True)
def _clean_last_trade():
    live_quote._LAST_TRADE.clear()
    live_quote._QUOTE_CACHE.clear()
    yield
    live_quote._LAST_TRADE.clear()
    live_quote._QUOTE_CACHE.clear()


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = str(tmp_path / "quotes.db")
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE daily_quotes(stock_id, date, market);
        INSERT INTO daily_quotes VALUES ('AB','20261218','TWO');
        CREATE TABLE emerging_quotes(stock_id, date, volume);
        CREATE TABLE disposition_notices(stock_id, start_ymd, end_ymd);
        CREATE TABLE ex_rights(stock_id, ex_date);
    """)
    con.close()
    monkeypatch.setattr(api, "_db_path", lambda: path)
    monkeypatch.setattr(api, "_latest_date", lambda path: "20261218")
    monkeypatch.setattr(api, "_lookup", lambda s, m: dict(QUOTE))
    monkeypatch.setattr(api, "_history", lambda *args: (294, 280))
    monkeypatch.setattr(api, "_build_payload", lambda *args: pytest.fail("tick recomputed verdict"))
    api._BUS = None
    yield path
    api._BUS = None


def _item(z, b="-", a="-", y="290.0000", sid="1234", d="20261222"):
    return {"c": sid, "d": d, "z": z, "b": b, "a": a, "y": y}


def test_blank_z_stale_prev_uses_book_mid_not_304():
    live_quote._LAST_TRADE[("1234", "20261222")] = 304.5
    px, src, b1, a1 = live_quote._last_price_pack(
        _item("-", b="292.5000_292.0000_", a="293.0000_293.5000_"), 290.0
    )
    assert (px, src) == (293.0, "book_mid")
    assert px != 304.5
    assert (b1, a1) == (292.5, 293.0)


def test_frozen_z_overrides_to_book_mid():
    px, src, _, _ = live_quote._last_price_pack(
        _item("304.5000", b="292.5000_292.0000_", a="293.0000_293.5000_"), 290.0
    )
    assert (px, src) == (293.0, "book_mid_override")


def test_prev_inside_spread_kept():
    live_quote._LAST_TRADE[("1234", "20261222")] = 292.5
    px, src, _, _ = live_quote._last_price_pack(
        _item("-", b="292.5000_292.0000_", a="293.0000_293.5000_"), 290.0
    )
    assert (px, src) == (292.5, "prev_in_spread")


def test_limit_lock_uses_single_side_not_half():
    up = live_quote._last_price_pack(
        _item("-", b="0.0000_7150.0000_7145.0000_", a="-"), 6500.0
    )
    assert up[0] == 7150.0 and up[1] == "book_single"
    dn = live_quote._last_price_pack(
        _item("-", b="-", a="292.5000_293.0000_"), 325.0
    )
    assert dn[0] == 292.5 and dn[1] == "book_single"
    assert dn[0] != (292.5 + 293.0) / 2.0


def test_fetch_mis_quote_exposes_book_and_source(monkeypatch):
    class _Resp:
        status_code = 200

        def json(self):
            return {"msgArray": [_item("-", b="292.5000_", a="293.0000_") | {"n": "測", "o": "292", "h": "294", "l": "291", "v": "10", "t": "10:01:00"}]}

    monkeypatch.setattr(live_quote._SESSION, "get", lambda *a, **k: _Resp())
    live_quote._LAST_TRADE[("1234", "20261222")] = 304.5
    rt = live_quote.fetch_mis_quote("1234", "TW")
    assert rt["close"] == 293.0
    assert rt["bid1"] == 292.5 and rt["ask1"] == 293.0
    assert rt["price_source"] == "book_mid"
    assert live_quote._MIS_TIMEOUT == 3.0
    assert live_quote._MIS_CONNECT_TIMEOUT == 1.5


def test_yesterday_source_does_not_record_1m(db, monkeypatch):
    monkeypatch.setattr(api, "_lookup", lambda *_: dict(QUOTE, close=290.0, price_source="yesterday"))
    row = api.live_tick_view("AB", now=NOW)[1]
    assert row["live_status"] == "ok"
    assert not api._bus(NOW, db).samples("AB")


def test_live_tick_delayed_keeps_stamp_then_unavailable(db, monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(api.time, "monotonic", lambda: clock["t"])
    first = api.live_tick_view("AB", now=NOW)[1]
    assert first["live_status"] == "ok"
    stamp, price, ranges = first["update_time"], first["price"], first["ranges"]
    n_samples = len(api._bus(NOW, db).samples("AB"))
    monkeypatch.setattr(api, "_result", lambda *a, **k: None)
    clock["t"] = 1012.4
    delayed = api.live_tick_view("AB", now=NOW)[1]
    assert delayed["live_status"] == "delayed"
    assert delayed["update_time"] == stamp
    assert delayed["price"] == price
    assert delayed["ranges"] == ranges
    assert delayed["delayed_age_s"] == 12.4
    assert delayed["update_time"] == stamp
    assert len(api._bus(NOW, db).samples("AB")) == n_samples
    clock["t"] = 1030.1
    gone = api.live_tick_view("AB", now=NOW)[1]
    assert gone["live_status"] == "unavailable"
    assert "delayed_age_s" not in gone or gone.get("live_status") == "unavailable"


def test_timeout_deadline_matches_mis_read():
    src = (ROOT / "terminal_v2_api.py").read_text(encoding="utf-8")
    assert "start + 3.2" in src
    assert "timeout=2.5" in src
    assert "_WATCH_LIVE_WAIT_S" in src
    assert "time.monotonic() + _WATCH_LIVE_WAIT_S" in src
    assert 0 < float(api._WATCH_LIVE_WAIT_S) <= 0.5
    assert "_LAST_OK_TTL_S = 30.0" in src


def test_frontend_delayed_and_fail_hysteresis_contract():
    app = (ROOT / "static" / "terminal_v2_app.js").read_text(encoding="utf-8")
    canvas = (ROOT / "static" / "terminal_v2_canvas.js").read_text(encoding="utf-8")
    assert "live_status === 'ok' || q.live_status === 'delayed'" in app
    assert "liveFailCount" in app
    assert "liveFailCount < 3" in app
    assert "前日" in app
    assert "延遲 " in app
    assert "dot-amber" in app
    assert "isLiveQuote" in canvas
    assert "q.live_status === 'ok' || q.live_status === 'delayed'" in canvas
    assert canvas.count("isLiveQuote(live)") >= 3
    assert "即時未更新・官方" in app
    prod = [
        (ROOT / "live_quote.py").read_text(encoding="utf-8"),
        (ROOT / "terminal_v2_api.py").read_text(encoding="utf-8"),
        app,
        canvas,
    ]
    for text in prod:
        assert "invalidation_separated_by_tick" not in text
        assert 'mode="floor"' not in text
        assert "if symbol ==" not in text
        assert '"2408"' not in text
        assert "'2408'" not in text


def test_timeout_does_not_block_on_empty_future():
    event = threading.Event()
    future = api._IO.submit(event.wait, 1)
    try:
        assert api._result(future, 0) is None
        assert not future.done()
    finally:
        event.set()
