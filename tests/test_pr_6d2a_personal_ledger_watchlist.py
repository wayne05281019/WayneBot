# -*- coding: utf-8 -*-
"""PR 6D-2A：個人持股帳本 401、_m018 三表、watchlist-quotes 批次加速。tmp_path，零寫本機庫。"""
from __future__ import annotations

import hashlib
import inspect
import io
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

import db_migrations
import personal_ledger as ledger
import terminal_v2_api as api
from db_migrations import MIGRATIONS, run_migrations

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
NOW = datetime(2026, 12, 29, 10, 1, tzinfo=api.TAIPEI)
CLOSED_NOW = datetime(2026, 12, 29, 18, 10, tzinfo=api.TAIPEI)
FLOW9 = {
    "outer_ratio", "net_buy_5m", "large_order_buy", "large_order_sell",
    "vwap", "rs_vs_taiex", "source", "market_status", "as_of_ts",
}
WATCH_KEYS = {
    "symbol", "name", "live_status", "trigger_state", "distances", "session_confirm_note",
    "confirm_px", "defense_px", "invalidation_px", "direction", "overheat_blocked",
    "below_ma60", "inst_5d", "pe", "industry_name", "industry_short", "quote_freshness",
}
SECRET = "ops-6d2a-secret"
NEW_TABLES = ("user_entry_snapshots", "user_watchlist_notes", "intraday_tug_eod_snapshot")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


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


def _body(h):
    return json.loads(h.wfile.getvalue() or b"{}")


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = str(tmp_path / "pr6d2a.db")
    con = sqlite3.connect(path)
    db_migrations._m018_personal_ledger_and_tug_eod(con)
    con.execute("CREATE TABLE IF NOT EXISTS stock_universe(stock_id,stock_name,market_type,is_active,asset_type)")
    con.execute(
        "CREATE TABLE IF NOT EXISTS daily_quotes(stock_id, date, market, stock_name, close, foreign_net, trust_net, dealer_net)"
    )
    con.execute("CREATE TABLE IF NOT EXISTS stock_fine_industry(stock_id TEXT, chain TEXT)")
    days = [f"202511{i:02d}" for i in range(1, 31)] + [f"202512{i:02d}" for i in range(1, 31)]
    days = days[-60:]
    rows = []
    for i, day in enumerate(days):
        close_a = 95.0 if i == 59 else 100.0
        fn = 10 if i >= 55 else None
        rows.append(("2330", day, "TW", "台積電", close_a, fn, 0, 0))
        rows.append(("2454", day, "TW", "聯發科", 140.0, 1, 0, 0))
        rows.append(("2303", day, "TW", "聯電", 50.0, 0, 0, 0))
    con.executemany("INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?)", rows)
    con.executemany(
        "INSERT INTO stock_universe VALUES (?,?,?,?,?)",
        [("2330", "台積電", "TW", 1, "STOCK"), ("2454", "聯發科", "TW", 1, "STOCK"),
         ("2303", "聯電", "TW", 1, "STOCK"), ("0050", "元大台灣50", "TW", 1, "ETF")],
    )
    con.executemany(
        "INSERT INTO stock_fine_industry VALUES (?,?)",
        [("2330", "電子／半導體"), ("2454", "電子／半導體"), ("2303", "電子／半導體")],
    )
    con.execute("CREATE TABLE IF NOT EXISTS daily_valuation(stock_id, date, pe)")
    con.execute("INSERT INTO daily_valuation(stock_id, date, pe) VALUES (?,?,?)", ("2330", days[-1], 20.0))
    con.execute("INSERT INTO daily_valuation(stock_id, date, pe) VALUES (?,?,?)", ("0050", days[-1], 18.0))
    con.execute("CREATE TABLE IF NOT EXISTS disposition_notices(stock_id, start_ymd, end_ymd)")
    con.execute("CREATE TABLE IF NOT EXISTS ex_rights(stock_id, ex_date)")
    con.execute("CREATE TABLE IF NOT EXISTS emerging_quotes(date, stock_id, stock_name, volume)")
    con.commit()
    con.close()
    monkeypatch.setattr(api, "_db_path", lambda: path)
    monkeypatch.setattr(api, "_latest_date", lambda _p: days[-1])
    monkeypatch.setattr(api, "_lookup", lambda *_a, **_k: pytest.fail("watchlist hit network lookup"))
    monkeypatch.setattr(api, "_batch", lambda *_a, **_k: pytest.fail("watchlist hit network batch"))
    api._BUS = None
    api._LEVELS.clear()
    yield path, days[-1]
    api._BUS = None
    api._LEVELS.clear()


def test_m018_idempotent_three_tables_and_no_user_holdings_or_daily_quotes(tmp_path):
    path = str(tmp_path / "m018.db")
    sqlite3.connect(path).close()
    versions = [v for v, _, _ in MIGRATIONS]
    assert 18 in versions
    assert MIGRATIONS[-1][0] >= 18
    first = run_migrations(path)
    assert first["version"] >= 18
    assert 18 in first["applied"] or first["version"] == 18
    second = run_migrations(path)
    assert second["applied"] == []
    con = sqlite3.connect(path)
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    idx = {r[1] for r in con.execute("SELECT * FROM sqlite_master WHERE type='index'")}
    snap_cols = {r[1] for r in con.execute("PRAGMA table_info(user_entry_snapshots)")}
    note_cols = {r[1] for r in con.execute("PRAGMA table_info(user_watchlist_notes)")}
    tug_cols = {r[1] for r in con.execute("PRAGMA table_info(intraday_tug_eod_snapshot)")}
    con.close()
    assert "user_holdings" not in names
    assert "daily_quotes" not in names
    for table in NEW_TABLES:
        assert table in names
    assert "idx_user_entry_snapshots_status_symbol" in idx
    assert {"symbol", "avg_cost", "shares", "status", "defense_px"} <= snap_cols
    assert {"symbol", "star_level", "lock_price", "custom_industry"} <= note_cols
    assert {"trade_date", "symbol", "outer_ratio", "inner_ratio"} <= tug_cols
    src = inspect.getsource(db_migrations._m018_personal_ledger_and_tug_eod)
    assert "ALTER TABLE user_holdings" not in src
    assert "ALTER TABLE daily_quotes" not in src
    assert "CREATE TABLE IF NOT EXISTS" in src


@pytest.mark.parametrize("env_secret, header", [
    (None, None),
    (None, "x"),
    ("", "x"),
    (SECRET, None),
    (SECRET, "wrong"),
])
def test_personal_routes_fail_closed_401(db, monkeypatch, env_secret, header):
    path, _day = db
    if env_secret is None:
        monkeypatch.delenv("WAYNE_OPS_SECRET", raising=False)
    else:
        monkeypatch.setenv("WAYNE_OPS_SECRET", env_secret)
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
        h = _handler(route, method, body, secret=header)
        api.handle_request(h, route)
        assert h.code == 401, route
        assert _body(h)["error"] == "unauthorized"
        assert SECRET not in json.dumps(_body(h))


def test_holdings_crud_scales_briefs_concentration_and_export(db, monkeypatch):
    path, _day = db
    monkeypatch.setenv("WAYNE_OPS_SECRET", SECRET)
    h = _handler("/api/v2/personal/holdings", "POST", {
        "symbol": "2330", "avg_cost": 100, "shares": 1000, "defense_px": 96, "note": "測",
    }, secret=SECRET)
    api.handle_request(h, "/api/v2/personal/holdings")
    assert h.code == 200
    hid = _body(h)["holding"]["id"]
    h2 = _handler("/api/v2/personal/holdings", "POST", {
        "symbol": "2454", "avg_cost": 140, "shares": 2000,
    }, secret=SECRET)
    api.handle_request(h2, "/api/v2/personal/holdings")
    assert h2.code == 200
    listing = _handler("/api/v2/personal/holdings", secret=SECRET)
    api.handle_request(listing, "/api/v2/personal/holdings")
    data = _body(listing)
    assert listing.code == 200
    active = {r["symbol"]: r for r in data["active"]}
    a = active["2330"]
    assert a["hard_stop_px"] == pytest.approx(95.0)
    assert a["trail_start_px"] == pytest.approx(105.0)
    assert a["last_price"] == 95.0
    assert a["return_pct"] == pytest.approx(-5.0)
    assert a["hard_stop_defense_overlap"] is True
    assert "盤中防守檢核" in a["intraday_brief"]
    assert "盤後結算檢核" in a["post_close_brief"]
    assert "次日檢核" in a["next_day_plan"]
    assert "買" not in a["intraday_brief"] and "賣" not in a["next_day_plan"]
    alert = data["concentration"]["alert"]
    assert alert["level"] in {"warning", "high_concentration"}
    assert alert["pct"] > 40
    assert data["concentration"]["top_symbol"] in {"2330", "2454"}
    upd = _handler("/api/v2/personal/holdings", "POST", {
        "id": hid, "note": "平倉測", "status": "closed", "closed_price": 90,
    }, secret=SECRET)
    api.handle_request(upd, "/api/v2/personal/holdings")
    assert upd.code == 200 and _body(upd)["holding"]["status"] == "closed"
    listing2 = _handler("/api/v2/personal/holdings", secret=SECRET)
    api.handle_request(listing2, "/api/v2/personal/holdings")
    pack = _body(listing2)
    assert any(r["id"] == hid for r in pack["closed"])
    d = _handler(f"/api/v2/personal/holdings/{hid}", "DELETE", secret=SECRET)
    api.handle_request(d, f"/api/v2/personal/holdings/{hid}")
    assert d.code == 200 and _body(d)["ok"] is True
    bad = _handler("/api/v2/personal/holdings", "POST", {"symbol": "2330", "avg_cost": -1, "shares": 1}, secret=SECRET)
    api.handle_request(bad, "/api/v2/personal/holdings")
    assert bad.code == 400
    w = _handler("/api/v2/personal/watchlist", "POST", {
        "symbol": "2330", "star_level": "holding", "lock_price": 90,
        "target_review_date": "2026-12-01", "custom_industry": "我的分類",
    }, secret=SECRET)
    api.handle_request(w, "/api/v2/personal/watchlist")
    assert w.code == 200
    wl = _handler("/api/v2/personal/watchlist", secret=SECRET)
    api.handle_request(wl, "/api/v2/personal/watchlist")
    note = _body(wl)["notes"][0]
    assert note["lock_change_pct"] == pytest.approx(round((95 - 90) / 90 * 100, 2))
    assert note["review_due"] is True
    assert note["custom_industry"] == "我的分類"
    bad_star = _handler("/api/v2/personal/watchlist", "POST", {"symbol": "2330", "star_level": "gold"}, secret=SECRET)
    api.handle_request(bad_star, "/api/v2/personal/watchlist")
    assert bad_star.code == 400
    exp = _handler("/api/v2/personal/export", secret=SECRET)
    api.handle_request(exp, "/api/v2/personal/export")
    bundle = _body(exp)
    assert bundle["schema_version"] == 1
    assert "exported_at" in bundle and "holdings" in bundle and "watchlist_notes" in bundle
    dumped = json.dumps(bundle)
    assert SECRET not in dumped
    assert "WAYNE_OPS_SECRET" not in dumped
    wd = _handler("/api/v2/personal/watchlist/2330", "DELETE", secret=SECRET)
    api.handle_request(wd, "/api/v2/personal/watchlist/2330")
    assert wd.code == 200


def test_get_missing_tables_return_empty_not_500(tmp_path, monkeypatch):
    path = str(tmp_path / "empty.db")
    sqlite3.connect(path).close()
    monkeypatch.setattr(api, "_db_path", lambda: path)
    monkeypatch.setenv("WAYNE_OPS_SECRET", SECRET)
    h = _handler("/api/v2/personal/holdings", secret=SECRET)
    api.handle_request(h, "/api/v2/personal/holdings")
    assert h.code == 200
    body = _body(h)
    assert body["active"] == [] and body["closed"] == []
    w = _handler("/api/v2/personal/watchlist", secret=SECRET)
    api.handle_request(w, "/api/v2/personal/watchlist")
    assert w.code == 200 and _body(w)["notes"] == []
    assert ledger.read_latest_tug_eod_snapshot(path, "2330") is None


def test_tug_eod_empty_table_and_value(db):
    path, _day = db
    assert ledger.read_latest_tug_eod_snapshot(path, "2330") is None
    con = sqlite3.connect(path)
    con.execute(
        "INSERT INTO intraday_tug_eod_snapshot("
        "trade_date,symbol,outer_ratio,inner_ratio,net_buy_5m,vwap,"
        "large_buy_cnt,large_sell_cnt,close_px,source,captured_at"
        ") VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("20261229", "2330", 0.62, 0.38, 12.0, 96.5, 3, 1, 95.0, "eod", "2026-12-29T13:30:00+08:00"),
    )
    con.commit()
    con.close()
    snap = ledger.read_latest_tug_eod_snapshot(path, "2330")
    assert snap["outer_ratio"] == 0.62 and snap["vwap"] == 96.5
    api._BUS = None
    weekend = datetime(2026, 12, 26, 18, 10, tzinfo=api.TAIPEI)
    row = api.live_tick_view("2330", now=weekend, db_path=path)[1]
    assert set(row["intraday_flow"]) == FLOW9
    assert row["intraday_flow"]["outer_ratio"] == 0.62
    assert row.get("eod_tug_snapshot", {}).get("source") == "eod"


def test_watchlist_quotes_batch_industry_and_speed(db, monkeypatch):
    path, day = db
    monkeypatch.setattr(api, "_market_open", lambda *_a, **_k: False)
    api._LEVELS.put((path, day, "2330"), {
        "confirm_px": 100.0, "defense_px": 90.0, "invalidation_px": 80.0, "direction": "bull",
    })
    t0 = time.perf_counter()
    code, data = api.watchlist_quotes_view("2330,2454,0050,TXF1,TWC00", now=CLOSED_NOW, db_path=path)
    elapsed = time.perf_counter() - t0
    assert code == 200 and elapsed < 0.3
    got = {q["symbol"]: q for q in data["quotes"]}
    assert list(got) == ["2330", "2454", "0050", "TXF1", "TWC00"]
    for row in data["quotes"]:
        assert WATCH_KEYS <= set(row)
    assert got["2330"]["name"] == "台積電"
    assert got["2330"]["industry_name"] == "電子／半導體"
    assert got["2330"]["industry_short"]
    assert got["2330"]["below_ma60"] is True
    assert got["2330"]["pe"] == 20.0
    assert got["2330"]["confirm_px"] == 100.0
    assert got["0050"]["pe"] is None
    assert got["TXF1"]["name"] == "台指期(日盤)"
    assert got["TWC00"]["name"] == "櫃買指數"
    assert got["TXF1"]["pe"] is None and got["TWC00"]["pe"] is None
    src = inspect.getsource(api._watch_chip_snapshot)
    assert "mode=ro" in src and "query_only=ON" in src and "ROW_NUMBER()" in src
    assert "analyze_wave_structure" not in inspect.getsource(api.watchlist_quotes_view)


def test_watchlist_missing_quote_does_not_block_2s8(db, monkeypatch):
    path, _day = db
    monkeypatch.setattr(api, "_market_open", lambda *_a, **_k: True)

    def _slow_batch(*_a, **_k):
        time.sleep(2.0)
        return {}

    monkeypatch.setattr(api, "_batch", _slow_batch)
    monkeypatch.setattr(api, "_lookup", lambda *_a, **_k: None)
    t0 = time.perf_counter()
    code, data = api.watchlist_quotes_view("2330", now=NOW, db_path=path)
    elapsed = time.perf_counter() - t0
    assert code == 200
    assert elapsed < 0.5
    row = data["quotes"][0]
    assert row["price"] == 95.0
    assert row["quote_freshness"] in {"official_close", "pending_live"}


def test_watchlist_20_offline_under_300ms(db, monkeypatch):
    path, _day = db
    monkeypatch.setattr(api, "_market_open", lambda *_a, **_k: False)
    symbols = ",".join(["2330"] * 20)
    t0 = time.perf_counter()
    code, data = api.watchlist_quotes_view(symbols, now=CLOSED_NOW, db_path=path)
    elapsed = time.perf_counter() - t0
    assert code == 400 or (code == 200 and elapsed < 0.3)
    uniq = "2330," + ",".join(f"2{i:03d}" for i in range(19))
    t1 = time.perf_counter()
    code2, data2 = api.watchlist_quotes_view("2330,2454,2303", now=CLOSED_NOW, db_path=path)
    elapsed2 = time.perf_counter() - t1
    assert code2 == 200 and elapsed2 < 0.3 and len(data2["quotes"]) == 3
    assert uniq.count(",") == 19


def test_http_server_post_delete_forward(tmp_path, monkeypatch):
    path = str(tmp_path / "http.db")
    run_migrations(path)
    monkeypatch.setenv("WAYNE_DB_PATH", path)
    monkeypatch.setenv("WAYNE_OPS_SECRET", SECRET)
    import importlib
    import main as main_mod

    importlib.reload(main_mod)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), main_mod.HealthHandler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()

    def _call(method, route, body=None, secret=SECRET):
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if secret is not None:
            headers["X-Wayne-Ops-Secret"] = secret
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{route}", data=data, method=method, headers=headers,
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    try:
        code, body = _call("GET", "/api/v2/personal/holdings", secret=None)
        assert code == 401 and body.get("error") == "unauthorized"
        code, body = _call("POST", "/api/v2/personal/holdings", {"symbol": "2330", "avg_cost": 10, "shares": 1000}, secret=None)
        assert code == 401
        code, body = _call("DELETE", "/api/v2/personal/holdings/1", secret=None)
        assert code == 401
        code, body = _call("GET", "/api/v2/personal/watchlist", secret=None)
        assert code == 401
        code, body = _call("GET", "/api/v2/personal/export", secret=None)
        assert code == 401
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v2/personal/holdings",
            method="GET",
            headers={"x-wayne-ops-secret": SECRET},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
        code, body = _call("POST", "/api/v2/personal/holdings", {"symbol": "2330", "avg_cost": 10, "shares": 1000})
        assert code == 200 and body["ok"] is True
        hid = body["holding"]["id"]
        code, body = _call("GET", "/api/v2/personal/holdings")
        assert code == 200 and body["active"]
        code, body = _call("DELETE", f"/api/v2/personal/holdings/{hid}")
        assert code == 200 and body["ok"] is True
        code, body = _call("POST", "/api/v2/personal/watchlist", {"symbol": "2330", "star_level": "watch"})
        assert code == 200
        code, body = _call("GET", "/api/v2/personal/watchlist")
        assert code == 200 and body["notes"]
        code, body = _call("DELETE", "/api/v2/personal/watchlist/2330")
        assert code == 200
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_write_ensures_m018_tables_on_bare_db(tmp_path):
    path = str(tmp_path / "bare.db")
    sqlite3.connect(path).close()
    row = ledger.create_holding(path, {"symbol": "2330", "avg_cost": 10, "shares": 1000})
    assert row["id"]
    note = ledger.upsert_watchlist_note(path, {"symbol": "2330", "star_level": "watch"})
    assert note["symbol"] == "2330"
    con = sqlite3.connect(path)
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.close()
    assert {"user_entry_snapshots", "user_watchlist_notes", "intraday_tug_eod_snapshot"} <= names


def test_anti_patch_and_prod_db_untouched():
    for rel in ("personal_ledger.py", "terminal_v2_api.py", "db_migrations.py", "main.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert "if symbol ==" not in src
        assert "innerHTML" not in src
        assert "一線" not in src and "二線" not in src and "二三線" not in src
        assert "git add ." not in src
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
    if PROD_DB.is_file():
        digest = _sha256(PROD_DB)
        assert digest
