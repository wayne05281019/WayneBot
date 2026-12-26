# -*- coding: utf-8 -*-
"""PR 5.5D：自選／建議中文股名與左上角國字／諧音搜尋契約。全離線。"""
from __future__ import annotations

import io
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import terminal_v2_api as api

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "static" / "terminal_v2_app.js").read_text(encoding="utf-8")
NOW = datetime(2026, 12, 21, 10, 1, tzinfo=api.TAIPEI)
QUOTE = dict(open=100, high=106, low=99, close=105, last_trade=88, volume=200,
             yesterday_close=100, update_time="10:01:00", date="20261221")
WATCH_KEYS = {"symbol", "name", "live_status", "trigger_state", "distances", "session_confirm_note"}
WANT_NAMES = {
    "2395": "研華",
    "3704": "合勤控",
    "6416": "瑞祺電通",
    "6696": "仁新*",
    "1260": "富味鄉",
}


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = str(tmp_path / "pr55d.db")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE stock_universe(stock_id,stock_name,market_type,is_active)")
    con.executemany(
        "INSERT INTO stock_universe VALUES(?,?,?,1)",
        [("2395", "研華", "TW"), ("3704", "合勤控", "TW"), ("6416", "瑞祺電通", "TW"),
         ("5388", "中磊", "TW")],
    )
    con.execute("CREATE TABLE daily_quotes(stock_id, date, market, stock_name)")
    con.executemany(
        "INSERT INTO daily_quotes VALUES(?,?,?,?)",
        [("2395", "20261218", "TW", "研華"), ("3704", "20261218", "TW", "合勤控"),
         ("6416", "20261218", "TW", "瑞祺電通"), ("5388", "20261218", "TW", "中磊")],
    )
    con.execute("CREATE TABLE emerging_quotes(date, stock_id, stock_name, volume)")
    con.executemany(
        "INSERT INTO emerging_quotes VALUES(?,?,?,?)",
        [("20261218", "6696", "仁新*", 80), ("20261218", "1260", "富味鄉", 120)],
    )
    con.execute("CREATE TABLE disposition_notices(stock_id, start_ymd, end_ymd)")
    con.execute("CREATE TABLE ex_rights(stock_id, ex_date)")
    con.commit()
    con.close()
    snapshot = Path(path).read_bytes()
    monkeypatch.setattr(api, "_db_path", lambda: path)
    monkeypatch.setattr(api, "_latest_date", lambda _path: "20261218")
    monkeypatch.setattr(api, "_lookup", lambda s, m: dict(QUOTE))
    monkeypatch.setattr(api, "_history", lambda *args: (104, 92))
    monkeypatch.setattr(api, "_build_payload", lambda *args: pytest.fail("tick recomputed verdict"))
    api._BUS = None
    yield path
    assert Path(path).read_bytes() == snapshot
    api._BUS = None


def _handler(path):
    h = SimpleNamespace(
        path=path, wfile=io.BytesIO(), headers={},
        send_response=lambda code: setattr(h, "code", code),
        send_header=lambda *_: None, end_headers=lambda: None,
    )
    return h


def test_watchlist_quotes_include_chinese_names(db):
    h = _handler("/api/v2/watchlist-quotes?symbols=2395,3704,6416,6696,1260")
    api.handle_request(h, "/api/v2/watchlist-quotes")
    body = json.loads(h.wfile.getvalue())
    assert h.code == 200 and "quotes" in body and "skip_polling" in body
    got = {q["symbol"]: q for q in body["quotes"]}
    assert list(got) == ["2395", "3704", "6416", "6696", "1260"]
    for sid, name in WANT_NAMES.items():
        row = got[sid]
        assert WATCH_KEYS <= set(row)
        assert row["name"] == name
        assert isinstance(row["distances"], dict)
        assert row["trigger_state"]
        assert "live_status" in row and "session_confirm_note" in row


def test_watchlist_quotes_missing_name_is_empty(db, monkeypatch):
    monkeypatch.setattr(api, "_lookup", lambda s, m: dict(QUOTE))
    code, data = api.watchlist_quotes_view("ZZZZ", now=NOW, db_path=db)
    assert code == 200
    assert data["quotes"][0]["symbol"] == "ZZZZ"
    assert data["quotes"][0]["name"] == ""
    assert WATCH_KEYS <= set(data["quotes"][0])


def test_composition_start_does_not_close_menu():
    start = APP.index("input.oncompositionstart")
    line = APP[start:start + 80]
    assert "composing = true" in line
    assert "close()" not in line
    end = APP.index("input.oncompositionend")
    end_line = APP[end:end + 80]
    assert "composing = false" in end_line
    assert "update()" in end_line


def test_enter_does_not_load_raw_chinese():
    kd = APP[APP.index("input.onkeydown"):APP.index("fetch('/api/v2/symbols'")]
    assert "choose(menu.hidden ? input.value" not in kd
    assert "submitSearch()" in kd
    assert "e.keyCode === 229" in kd
    assert "找不到符合的股票" in APP
    assert "choose(raw.toUpperCase())" in APP
    assert "/api/v2/symbol-search?q=" in APP[APP.index("function submitSearch"):]


def test_watchlist_label_uses_name_map():
    assert "nameMap: {}" in APP
    assert "r.name || state.nameMap[r.symbol] || ''" in APP
    assert "watched().map(symbol => ({symbol, name: state.nameMap[symbol] || ''}))" in APP
    assert "stockLabel(r.symbol, r.name)" in APP
    assert "label.textContent = stockLabel(q.symbol" in APP
    assert "b.onpointerdown = e => e.preventDefault()" in APP
    assert "b.onmousedown = e => e.preventDefault()" in APP
    assert not re.findall(r"""['"`][0-9]{4}['"`]""", APP)
    assert "if symbol ==" not in APP and "if sid ==" not in APP
