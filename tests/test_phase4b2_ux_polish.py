"""Offline presentation contracts. Chromium and the real eight-symbol replay run separately."""
import copy
import io
import json
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

import terminal_v2_api as api
from test_phase4a_terminal_v2 import _payload
from test_phase4b_interactive_live import NOW, db  # noqa: F401

pytestmark = pytest.mark.smoke


def test_symbols_api_read_only_and_phonetics(tmp_path, monkeypatch):
    path = str(tmp_path / "directory.db")
    names = [("7717", "萊德光電-KY"), ("2408", "南亞科"), ("2330", "台積電"),
             ("2317", "鴻海"), ("3045", "台灣大")]
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE stock_universe(stock_id,stock_name,market_type,is_active)")
        con.executemany("INSERT INTO stock_universe VALUES(?,?,'TW',1)", names)
        con.execute("INSERT INTO stock_universe VALUES('OLD','已停止','TW',0)")
        con.execute("CREATE TABLE emerging_quotes(date,stock_id,stock_name)")
        con.execute("INSERT INTO emerging_quotes VALUES('20261218','1260','富味鄉')")
    con.close()
    monkeypatch.setattr(api, "_latest_date", lambda _: "20261218")
    monkeypatch.setattr(api, "_db_path", lambda: path)
    with api._read(path) as conn, pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("DELETE FROM stock_universe")
    h = SimpleNamespace(wfile=io.BytesIO(), send_response=lambda code: setattr(h, "code", code),
                        send_header=lambda *_: None, end_headers=lambda: None)
    api.handle_request(h, "/api/v2/symbols")
    body = json.loads(h.wfile.getvalue())
    assert h.code == 200 and body["meta"]["count"] == 5 + 1 + len(api.INDEX_NAMES)
    for key, expected in zip(("來得光電", "南壓科", "台雞", "紅海", "臺灣大", "加權", "富衛香"),
                             ("7717", "2408", "2330", "2317", "3045", "TWII", "1260")):
        assert [r["symbol"] for r in body["items"] if api.phonetic_key(key) in r["phonetic_key"]] == [expected]
    assert api.normalize_name(" 臺　灣－ｋｙ") == "台灣"


def test_display_history_preserves_engine_and_as_of(monkeypatch):
    import pandas as pd
    import chart_payload_v2 as engine

    p = _payload()
    original = copy.deepcopy(p)
    dates = ["20220101", "20240101", "20261201", "20270101"]
    frame = pd.DataFrame(dict(date=dates, open=10, high=12, low=9, close=11, volume=100))
    monkeypatch.setattr(engine, "_load_full_daily", lambda *_: frame)
    monkeypatch.setattr(engine, "_events", lambda *_: [{"ex_date": "20250101", "factor": .9},
                                                       {"ex_date": "20270101", "factor": .5}])
    bars = api._daily_history(p, "quotes.db", "AB", "20261218")
    assert bars[0]["trade_date"] == "20240101" and bars[0]["ohlc_raw"]["h"] == 12
    assert bars[0]["ohlc_adj"]["h"] == pytest.approx(10.8)
    assert bars[1:] == p["bars_daily"] and p == original


def test_frozen_reader_paths_never_allow_writes(db):
    path = api._ReadOnlyDB(db)
    for value in (path, str(path), f"file:{path}?mode=ro"):
        conn = sqlite3.connect(value, uri=True)
        try:
            assert conn.execute("SELECT COUNT(*) FROM daily_quotes").fetchone()[0]
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                conn.execute("DELETE FROM daily_quotes")
        finally:
            conn.close()


def test_index_history_uses_session_dates_without_mutating_engine(tmp_path):
    path = str(tmp_path / "sessions.db")
    days = ["20261211", "20261213", "20261214"]
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE daily_quotes(date)")
        con.execute("CREATE TABLE index_daily(symbol,date,open,high,low,close,volume)")
        con.executemany("INSERT INTO daily_quotes VALUES(?)", [(days[0],), (days[-1],)])
        con.executemany("INSERT INTO index_daily VALUES('OTC',?,10,12,9,11,100)", [(d,) for d in days])
    con.close()
    p = _payload(meta=dict(market="index", is_index=True))
    p["bars_daily"] = [{"trade_date": d} for d in days]
    assert [b["trade_date"] for b in api._daily_history(p, path, "OTC", days[-1])] == days[::2]
    assert len(p["bars_daily"]) == 3


def test_payload_single_flight_and_isolation(db):
    calls = []

    def build(*args):
        calls.append(args)
        return _payload()

    def load(tf, sid="AB"):
        return api.chart_payload_view(sid, tf, db_path=db, builder=build)[1]

    with ThreadPoolExecutor(4) as pool:
        out = list(pool.map(load, ["60m"] * 4))
    assert len(calls) == 1
    out[0]["payload"]["levels"].clear()
    assert load("60m")["payload"]["levels"] == _payload()["levels"]
    assert load("30m")["tf"] == "30m" and len(calls) == 1
    assert load("60m", "CD")["tf"] == "60m" and len(calls) == 2


@pytest.mark.parametrize("sid,name,defense,stop,needle", [
    ("7717", "處置分盤區間", 600, 575, "第4浪低點 600"),
    ("2408", "對稱三角收斂", 260.5, 255.5, "260.5"),
    ("5205", "破頭翻", 19.85, 20.7, "已跌破 19.45"),
    ("1260", "流動性凍結", 29.4, 29.4, "成交恢復前"),
])
def test_explanation_contract(sid, name, defense, stop, needle):
    p = _payload(meta=dict(symbol=sid, is_liquidity_frozen=sid == "1260", is_disposition=sid == "7717",
                           in_fill_window=sid == "5205"),
                 verdict=dict(primary_name_zh=name, direction="bear" if sid == "5205" else "both",
                              match_status="confirmed" if sid == "5205" else "open"),
                 levels=dict(defense_px=defense, invalidation_px=stop, confirm_px=19.45 if sid == "5205" else None,
                             targets=[dict(method_family="w5_equal", anchor_px=600, ratio=.618,
                                           wave_start_px=315, wave_end_px=575, target_px=761)] if sid == "7717" else []))
    if sid == "5205":
        # 已跌破要有真的落在確認價之下的收盤。
        p["bars_daily"][-1]["ohlc_raw"]["c"] = p["bars_daily"][-1]["ohlc_adj"]["c"] = 19.0
    m = api.build_presentation_model(p)
    chain = m["why_chain"]
    assert chain == api.build_presentation_model(p)["why_chain"]
    assert len(chain["items"]) == 4 and chain["weekly_context"] is chain["sub60_signal"] is None
    text = json.dumps(chain["items"], ensure_ascii=False)
    assert name in text and needle in text
    assert not re.search(r"[A-Z]{2,}|機率|勝率|%", text)
    assert not re.search(r"R/R|跨週期|裸K|五日量比|對數|T[1-4]", json.dumps(m, ensure_ascii=False))


@pytest.mark.parametrize("hour,minute,show", [(16, 30, True), (17, 9, True), (17, 10, False)])
def test_gap_and_official_dedup(hour, minute, show, db, monkeypatch):
    now = NOW.replace(hour=hour, minute=minute)
    assert ("live_daily_bar" in api.live_tick_view("AB", now=now)[1]) == show
    monkeypatch.setattr(api, "_latest_date", lambda _: "20261221")
    assert "live_daily_bar" not in api.live_tick_view("AB", now=now)[1]


@pytest.mark.parametrize("direction,stop,goal", [("bull", 95, 125), ("bear", 115, 85)])
def test_live_rr_and_preview(db, direction, stop, goal):
    api._LEVELS.put((db, "20261218", "AB"), dict(direction=direction, invalidation_px=stop,
                    targets=[{"target_px": goal}, {"target_px": goal, "status": "reached"}, {"target_px": 105}]))
    tick = api.live_tick_view("AB", now=NOW)[1]
    assert tick["live_target_rrs"] == [2, None, None]
    assert tick["live_reached"] == [False, True, True]
    assert api._target_rr(105, goal, 105, direction == "bear", False) is None
    p = _payload(support_ladder=[{"price": n} for n in (104, 108, 107, 107, 95)])
    assert [r["px_text"] for r in api.build_presentation_model(p)["ladder_preview"]] == ["107", "108", "104"]
