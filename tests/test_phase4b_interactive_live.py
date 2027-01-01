"""Phase 4B: deterministic, offline contracts only. Browser gates run separately."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
import json
import sqlite3
import threading

import pytest

import terminal_v2_api as api

pytestmark = pytest.mark.smoke
NOW = datetime(2026, 12, 21, 10, 1, tzinfo=api.TAIPEI)
QUOTE = dict(open=100, high=106, low=99, close=105, last_trade=88, volume=200,
             yesterday_close=100, update_time="10:01:00", date="20261221")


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
        INSERT INTO ex_rights VALUES ('AB','20261221');
    """)
    con.close()
    snapshot = Path(path).read_bytes()
    monkeypatch.setattr(api, "_db_path", lambda: path)
    monkeypatch.setattr(api, "_latest_date", lambda path: "20261218")
    monkeypatch.setattr(api, "_lookup", lambda s, m: QUOTE)
    monkeypatch.setattr(api, "_history", lambda *args: (104, 92))
    monkeypatch.setattr(api, "_build_payload", lambda *args: pytest.fail("tick recomputed verdict"))
    yield path
    assert Path(path).read_bytes() == snapshot


def test_quote_singleflight_no_sqlite_or_verdict_writes(db, monkeypatch):
    calls = []
    monkeypatch.setattr(api, "_lookup", lambda s, m: calls.append((s, m)) or QUOTE)
    api._LEVELS.put((db, "20261218", "AB"), dict(direction="bull", confirm_px=104))
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda _: api.live_tick_view("AB", now=NOW)[1], range(6)))
    assert calls == [("AB", "OTC")]
    assert all(r == results[0] for r in results)
    row = results[0]
    assert row["price"] == 105 and row["trigger_state"] == "confirm_touched"
    assert row["ex_rights_note"] and row["estimated_volume"] == round(200 * 270 / 61)
    assert row["ranges"]["year"]["high"] == 106
    assert (row["limit_up"], row["limit_down"]) == (110, 90)
    assert not row["live_daily_bar"]["event_flags"]
    assert api.watchlist_quotes_view("AB", now=NOW)[1]["quotes"][0]["trigger_state"] == "confirm_touched"
    assert api.live_tick_view("CD", now=NOW)[1]["estimated_volume"] is None
    assert api.live_tick_view("GH", now=NOW)[1]["limit_up"] is None
    assert api.live_tick_view("EF", now=NOW)[1]["skip_polling"]
    assert calls == [("AB", "OTC"), ("CD", "TWSE"), ("GH", "EM")]


@pytest.mark.parametrize("stamp", [{"as_of": "20261218"}, {"update_time": "10:06:01"},
                                   {"update_time": "2026-12-20 09:00:00"}])
def test_stale_no_today_bar_or_sample(stamp, db, monkeypatch):
    monkeypatch.setattr(api, "_lookup", lambda *_: {**QUOTE, **stamp})
    row = api.live_tick_view("GH", now=NOW)[1]
    assert row["live_status"] == "stale_prev_day" and "live_daily_bar" not in row
    assert not api._bus(NOW, db).samples("GH")


def test_close_gap_dedup_and_market_stop(db, monkeypatch):
    now = NOW.replace(hour=13, minute=30)
    row = api.live_tick_view("AB", now=now)[1]
    assert row["skip_polling"] and row["live_daily_bar"]["is_live_overlay"]
    assert not api.live_tick_view("GH", now=now)[1]["skip_polling"]
    assert api.live_tick_view("GH", now=now.replace(hour=15))[1]["skip_polling"]
    assert "live_daily_bar" not in api.live_tick_view("AB", now=now.replace(hour=17, minute=10))[1]
    monkeypatch.setattr(api, "_latest_date", lambda path: "20261221")
    assert "live_daily_bar" not in api.live_tick_view("AB", now=now)[1]


def test_warmer_and_batch_share_read_only_bus(db, monkeypatch):
    import midday_review
    import intraday_coverage

    calls = []
    def batch(ids, path, *, timeout):
        calls.append(ids)
        return {s: QUOTE for s in ids}
    monkeypatch.setattr(midday_review, "fetch_mis_batch", batch)
    monkeypatch.setattr(intraday_coverage, "CORE_SIDS", ("AB", "EF"))
    monkeypatch.setattr(intraday_coverage, "scanner_top10_from_snapshots", lambda *_: ["CD"])
    bus = api._bus(NOW, db)
    api._warm_once(bus, NOW.replace(hour=13, minute=35))
    assert calls == []
    api._warm_once(bus, NOW)
    api.watchlist_quotes_view("AB,CD", now=NOW)
    assert calls == [["AB", "CD"]] and len(bus.samples("AB")) == 1
    assert not api._bus(NOW + timedelta(days=1), db).rings
    assert api.watchlist_quotes_view(",".join(str(i) for i in range(10, 51)), now=NOW)[0] == 400
    api.start_live_warmer()
    assert api._WARMER is None


def test_compact_bounded_minute_slots():
    bus = api.QuoteBus("20261221", "")
    for i in range(61):
        bus.record(str(i), 540, 100, 1)
    for m in range(541, 901):
        bus.record("60", m, 100, 2)
    assert len(bus.rings) == 60 and not bus.samples("0")
    assert len(bus.samples("60")) == 300
    assert sum(map(len, bus.rings.values())) < 2_000_000


def test_stitch_ohlc_gap_vwap_no_duplicate_or_cumulative_spike():
    bus = api.QuoteBus("20261221", "")
    yahoo = {569: (10, 11, 10, 10, 2), 570: (10, 11, 10, 11, 1)}
    bus.record("AB", 570, 11, 3)
    bus.record("AB", 590, 12, 200)
    bus.record("AB", 591, 14, 201)
    bus.record("AB", 591, 13, 202)
    bus.record("AB", 810, 15, 250)
    out = api._stitch(bus, "AB", "OTC", yahoo, NOW.replace(hour=14))
    points = out["intraday_points"]
    assert out["gap_bridged"] and len(points) == 5 and points[2]["gap_bridged"]
    assert points[3]["vwap"] == (20 + 11 + 26) / 5
    assert [r["timestamp"][-5:] for r in out["live_bars_30m"]] == ["09:00", "09:30", "13:00"]
    assert [r["timestamp"] for r in out["live_bars_60m"]] == ["2026-12-21 09:00", "2026-12-21 13:00"]
    assert out["live_bars_60m"][0]["ohlc_raw"] == dict(o=10, h=14, l=10, c=13)
    assert api._stitch(bus, "GH", "EM", {}, NOW)["intraday_note"]


def test_twii_zero_volume_does_not_trim(monkeypatch):
    import requests
    from types import SimpleNamespace

    quotes = {k: [1] * 110 for k in ("open", "high", "low", "close")}
    quotes["volume"] = [0] * 110
    ticks = [int(NOW.replace(hour=9, minute=0).timestamp()) + i * 60 for i in range(110)]
    raw = {"chart": {"result": [{"timestamp": ticks, "indicators": {"quote": [quotes]}}]}}
    monkeypatch.setattr(requests, "get", lambda *a, **kw: SimpleNamespace(json=lambda: raw))
    bus = api.QuoteBus("20261221", "")
    data = api._yahoo_minutes("TWII", "INDEX", bus.day)
    pts = api._stitch(bus, "TWII", "INDEX", data, NOW.replace(hour=11))["intraday_points"]
    assert len(pts) == 110 and all(p["vwap"] is None and p["volume"] is None for p in pts)


@pytest.mark.parametrize("direction,confirm,defense,invalid", [("bull", 110, 95, 90), ("bear", 90, 105, 110)])
def test_directional_states(direction, confirm, defense, invalid):
    levels = dict(direction=direction, confirm_px=confirm, defense_px=defense, invalidation_px=invalid)
    fn = lambda px: api._trigger(px, levels, NOW)
    assert fn(100)["trigger_state"] == "normal" and "緩衝" in fn(100)["distances"]["defense"]
    assert fn(confirm)["trigger_state"] == "confirm_touched"
    assert fn(defense)["trigger_state"] == "defense_breached"
    assert fn(invalid)["trigger_state"] == "invalidation_breached" and fn(invalid)["session_confirm_note"]
    assert not api._trigger(invalid, levels, NOW.replace(hour=13))["session_confirm_note"]


def test_7717_reference_denominator_on_card_and_tick(db, monkeypatch):
    levels = dict(defense_px=600, invalidation_px=575)
    expected = {"defense": "緩衝 -19.2%", "invalidation": "緩衝 -22.6%"}
    api._LEVELS.put((db, "20261218", "CD"), levels)
    monkeypatch.setattr(api, "_lookup", lambda *_: dict(QUOTE, open=775, high=775, low=734, close=743, yesterday_close=765))
    tick = api.live_tick_view("CD", now=NOW)[1]
    assert tick["distances"] == expected
    assert tick["session_ohlc"] == dict(o=775, h=775, l=734, c=743)
    assert tick["naked_k_text"] == "處置分盤"
    card = api.build_presentation_model(dict(levels=levels, bars_daily=[tick["live_daily_bar"]]))
    assert {r["key"]: r["distance_text"] for r in card["three_lines"]["rows"]} == expected
    assert api._trigger(500, levels, NOW)["distances"]["defense"] == "已穿 +20.0%"
    assert api._trigger(500, dict(direction="bear", confirm_px=600), NOW)["distances"]["confirm"] == "已穿 +20.0%"


@pytest.mark.parametrize("hour,minute,show", [(8, 59, False), (9, 0, True), (12, 59, True), (13, 0, False)])
def test_session_note_exact_boundary(hour, minute, show):
    now = NOW.replace(hour=hour, minute=minute)
    levels = dict(confirm_px=110, defense_px=95, invalidation_px=90)
    for px in (110, 95, 90):
        assert api._trigger(px, levels, now)["session_confirm_note"] == (
            "盤中暫觸・待 13:00 後尾盤確認" if show else None)
    assert api._trigger(100, levels, now)["session_confirm_note"] is None


def test_tape_session_and_last_minute_are_distinct():
    bus = api.QuoteBus("20261221", "")
    bus.record("AB", 810, 743, 200)
    data = {540: (775, 775, 755, 760, 40), 780: (750, 750, 734, 740, 20), 810: (740, 740, 740, 740, 2)}
    tape = api._stitch(bus, "AB", "OTC", data, NOW.replace(hour=14))
    assert tape["session_end_minute"] == 810
    assert tape["path_ohlc"] == dict(o=775, h=775, l=734, c=743)
    assert tape["intraday_points"][-1]["c"] == 743
    assert tape["intraday_points"][-1]["volume"] == 2
    assert api._stitch(bus, "AB", "EM", data, NOW.replace(hour=15))["session_end_minute"] == 900


def test_preview_nearest_distinct_levels_in_reference_basis():
    rows = [{"price": n} for n in (220, 80, 97, 105, 105, 91)]
    assert api._ladder_preview(rows, 100, False) == [
        {"role": "支撐", "px_text": "97"}, {"role": "壓力", "px_text": "105"}, {"role": "支撐", "px_text": "91"}]


def test_timeout_does_not_wait_for_executor_shutdown():
    event = threading.Event()
    future = api._IO.submit(event.wait, 1)
    try:
        assert api._result(future, 0) is None
        assert not future.done()
    finally:
        event.set()


def test_presentation_generic_bear_no_reconfirmation_or_english():
    payload = dict(meta=dict(symbol="AB", name="AB", in_fill_window=True, market_regime_context=dict(
        headwind_warning=True, twii_regime="bear")), verdict=dict(direction="bear", mtf_reason="directional"),
        levels=dict(confirm_px=100, confirm_raw=100, defense_px=105, invalidation_px=105,
                    targets=[dict(target_px=101, method_family="w5_equal"), dict(target_px=90, method_family="swing_equal")]),
        bars_daily=[dict(ohlc_adj=dict(c=99), naked_k_tag="LOWER_WICK")])
    p = api.build_presentation_model(payload)
    assert not p["header"]["name"] and p["regime_banner"]["level"] == "neutral"
    assert "已破確認價 100" in p["discipline_1line"]["text"]
    assert "觀察 100" not in p["conditional_scenarios"]["lines"][0]
    assert p["three_lines"]["confirm_raw"] == 100 and len(p["three_lines"]["rows"]) == 2
    assert p["three_lines"]["dual_basis_note"] == "當期還原=原始"
    assert [(r["label"], r["status"]) for r in p["targets_view"]["rows"]] == [("目標1", "reached"), ("目標2", "open")]
    assert not any(s in json.dumps(p) for s in ("LOWER_WICK", "directional", "swing_equal", "w5_equal"))


def test_new_routes_are_read_only_and_uncached(monkeypatch):
    from test_phase4a_terminal_v2 import _FakeHandler
    from main import HealthHandler

    for endpoint, fn, query in [("live-tick", "live_tick_view", "symbol=AB&include_intraday=1"),
                                ("watchlist-quotes", "watchlist_quotes_view", "symbols=AB,CD")]:
        monkeypatch.setattr(api, fn, lambda *args: (200, {"args": args}))
        h = _FakeHandler("/api/v2/" + endpoint + "?" + query)
        HealthHandler.do_GET(h)
        assert h.sent["Cache-Control"] == "no-store" and h.code == 200
        assert json.loads(h.wfile.getvalue())["args"] == (["AB", True] if fn == "live_tick_view" else ["AB,CD"])
