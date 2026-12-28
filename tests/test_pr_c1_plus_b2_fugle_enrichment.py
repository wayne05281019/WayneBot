# -*- coding: utf-8 -*-
"""PR C1-PLUS-B2：富果 401/403 斷路器、盤後三表、90% 融資防呆、側車掛載。"""
from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

import chip_context as cc
import fugle_client as fc
import main_runner
import official_snapshots as osnap
from silent_track_runs import CORE_AFTER_FUSE
from test_pr_6b1_sector_flow_ledger import CORE19, NINE_TRACKS

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
FAKE_KEY = "fk-TEST-b2-0123456789abcdef"
SCHEMA_3 = """
CREATE TABLE tdcc_holder_weekly (
    week_date TEXT NOT NULL, stock_id TEXT NOT NULL, total_holders INTEGER,
    pct_400_plus REAL, pct_1000_plus REAL, pct_le_10 REAL, raw_json TEXT,
    source TEXT, updated_at TEXT, PRIMARY KEY(week_date, stock_id)
);
CREATE TABLE etf_holdings_snapshot (
    trade_date TEXT NOT NULL, etf_id TEXT NOT NULL, constituent_id TEXT NOT NULL,
    constituent_name TEXT, weight_pct REAL, weight_change REAL, shares REAL,
    source TEXT, updated_at TEXT, PRIMARY KEY(trade_date, etf_id, constituent_id)
);
CREATE TABLE fugle_dividends (
    stock_id TEXT NOT NULL, ex_date TEXT NOT NULL, cash_dividend REAL,
    stock_dividend REAL, pay_date TEXT, record_date TEXT, source TEXT, updated_at TEXT,
    PRIMARY KEY(stock_id, ex_date)
);
CREATE TABLE ex_rights (stock_id TEXT, ex_date TEXT, kind TEXT, PRIMARY KEY(stock_id, ex_date));
CREATE TABLE etf_div_event (stock_id TEXT, ex_date TEXT, amount REAL, PRIMARY KEY(stock_id, ex_date));
CREATE TABLE daily_quotes (
    date TEXT, stock_id TEXT, stock_name TEXT, market TEXT,
    open REAL, high REAL, low REAL, close REAL, volume INTEGER,
    pct_change REAL, foreign_net INTEGER, trust_net INTEGER, dealer_net INTEGER,
    PRIMARY KEY(date, stock_id)
);
CREATE TABLE daily_margin (
    stock_id TEXT, date TEXT, margin_bal INTEGER, short_bal INTEGER, margin_util REAL,
    PRIMARY KEY(stock_id, date)
);
CREATE TABLE stock_universe (stock_id TEXT PRIMARY KEY, stock_name TEXT, asset_type TEXT);
"""
TDCC_BODY = {
    "symbol": "2330",
    "data": [
        {
            "date": "2026-12-25",
            "distributions": [
                {"range": "400001-600000", "holders": 10, "shares": 5000000, "proportion": 1.1},
                {"range": "1000001以上", "holders": 5, "shares": 90000000, "proportion": 84.67},
                {"range": "合計", "holders": 100, "shares": 100000000, "proportion": 100},
            ],
        }
    ],
}
ETF_BODY = {
    "symbol": "0050",
    "data": [
        {
            "date": "2026-12-24",
            "components": [
                {"symbol": "2330", "name": "台積電", "weight": 48.5, "weightChange": 0.2, "quantity": 1000},
                {"symbol": "2317", "name": "鴻海", "weight": 4.1, "weightChange": -0.1, "quantity": 200},
            ],
        }
    ],
}
DIV_BODY = {
    "data": [
        {
            "symbol": "2330",
            "date": "2026-06-16",
            "cashDividend": 4.5,
            "stockDividendShares": 0,
        }
    ]
}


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


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tmp_db(tmp_path, extra="") -> str:
    path = str(tmp_path / "b2.db")
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA_3 + extra)
    conn.commit()
    conn.close()
    return path


@pytest.fixture(autouse=True)
def _reset_auth():
    fc.reset_auth_revoked_for_tests()
    yield
    fc.reset_auth_revoked_for_tests()


@pytest.mark.parametrize("code", [401, 403])
def test_auth_revoked_not_server_error(monkeypatch, code):
    monkeypatch.setenv("FUGLE_API_KEY", FAKE_KEY)
    session = FakeSession({"intraday/quote/": (code, {})})
    client = fc.FugleClient(session=session)
    monkeypatch.setattr(fc, "_CLIENT", client)
    assert client.quote("2330") is None
    assert client.last_status == "auth_revoked"
    flags = fc.health_flags()
    assert flags["fugle_auth_revoked"] is True
    assert flags["quote_primary_source"] == "fallback_yahoo_mis"
    assert fc.limiter_tripped() is True
    blob = json.dumps(flags)
    assert FAKE_KEY not in blob
    assert "X-API-KEY" not in blob


def test_stream_guard_stops_reconnect_when_revoked(monkeypatch):
    fc.mark_auth_revoked()
    guard = fc.StreamGuard()
    opened = []
    monkeypatch.setattr(guard, "open_connection", lambda: opened.append(1) or True)
    monkeypatch.setattr(fc.time, "sleep", lambda _s: (_ for _ in ()).throw(AssertionError("slept")))
    guard.run_forever(lambda: ["2330"], lambda: True)
    assert opened == []


def test_stream_guard_auth_rejected_stops(monkeypatch):
    monkeypatch.setenv("FUGLE_API_KEY", FAKE_KEY)
    guard = fc.StreamGuard()
    monkeypatch.setattr(guard, "acquire_leader", lambda: True)
    opened = []
    monkeypatch.setattr(guard, "open_connection", lambda: opened.append(1) or True)
    def _reject(coro, *_a, **_k):
        getattr(coro, "close", lambda: None)()
        raise RuntimeError("auth_rejected")

    monkeypatch.setattr(fc.asyncio, "run", _reject)
    slept = []
    monkeypatch.setattr(fc.time, "sleep", lambda s: slept.append(s))
    guard.run_forever(lambda: ["2330"], lambda: True)
    assert fc.is_auth_revoked() is True
    assert opened == [1]
    assert slept == []


def test_three_rest_ok_and_failures(monkeypatch):
    monkeypatch.setenv("FUGLE_API_KEY", FAKE_KEY)
    session = FakeSession(
        {
            "ownership/tdcc-distribution/2330": (200, TDCC_BODY),
            "ownership/etf-holdings/0050": (200, ETF_BODY),
            "corporate-actions/dividends": (200, DIV_BODY),
        }
    )
    client = fc.FugleClient(session=session)
    st, tdcc = client.ownership_tdcc_distribution("2330", "2026-10-01", "2026-12-25")
    assert st == "ok" and tdcc["data"][0]["date"] == "2026-12-25"
    st, etf = client.ownership_etf_holdings("0050")
    assert st == "ok" and etf["data"][0]["components"][0]["symbol"] == "2330"
    st, div = client.corporate_actions_dividends("2330")
    assert st == "ok" and div["data"][0]["cashDividend"] == 4.5

    for frag, code, want in (
        ("ownership/tdcc-distribution/9999", 404, "not_found"),
        ("ownership/etf-holdings/9999", 429, "rate_limited"),
        ("corporate-actions/dividends", 503, "server_error"),
    ):
        fc.reset_auth_revoked_for_tests()
        bad = fc.FugleClient(session=FakeSession({frag: (code, {})}))
        if "tdcc" in frag:
            st, body = bad.ownership_tdcc_distribution("9999", "2026-01-01", "2026-01-02")
        elif "etf" in frag:
            st, body = bad.ownership_etf_holdings("9999")
        else:
            st, body = bad.corporate_actions_dividends("2330")
        assert st == want and body is None

    monkeypatch.delenv("FUGLE_API_KEY", raising=False)
    naked = fc.FugleClient(session=FakeSession(exc=AssertionError("net")))
    assert naked.ownership_etf_holdings("0050") == ("no_key", None)


def test_batch_early_exit_auth_and_limiter(tmp_path, monkeypatch):
    db = _tmp_db(tmp_path)
    monkeypatch.setenv("FUGLE_API_KEY", FAKE_KEY)
    fc.mark_auth_revoked()
    out = osnap.sync_fugle_enrichment_batch(db, client=fc.FugleClient(session=FakeSession()))
    assert out["skipped"] == "auth_or_limit" and out["tdcc"] == 0
    fc.reset_auth_revoked_for_tests()
    client = fc.FugleClient(session=FakeSession())
    client.historical.fail("rate_limited")
    monkeypatch.setattr(fc, "_CLIENT", client)
    out = osnap.sync_fugle_enrichment_batch(db, client=client)
    assert out["skipped"] == "auth_or_limit"


def test_connect_ro_query_only_both_paths(tmp_path):
    db = str(tmp_path / "ro.db")
    sqlite3.connect(db).close()
    conn = osnap._connect_ro(db)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("CREATE TABLE blocked(x INTEGER)")
    finally:
        conn.close()
    uri = Path(db).resolve().as_uri() + "?mode=ro"
    conn = osnap._connect_ro(uri)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("CREATE TABLE blocked2(x INTEGER)")
    finally:
        conn.close()


def _margin_rows(n, bal0=50, short0=0):
    return [
        {"stock_id": str(1000 + i), "margin_bal": bal0 + i, "short_bal": short0}
        for i in range(n)
    ]


def _seed_margin_days(db, day, n, bal0=50):
    conn = sqlite3.connect(db)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_margin(
            stock_id TEXT, date TEXT, margin_bal INTEGER, margin_limit INTEGER,
            margin_util REAL, short_bal INTEGER, short_limit INTEGER, short_util REAL,
            source TEXT, updated_at TEXT, PRIMARY KEY(stock_id, date)
        )
        """
    )
    for i in range(n):
        conn.execute(
            "INSERT OR REPLACE INTO daily_margin(stock_id,date,margin_bal,short_bal) VALUES (?,?,?,?)",
            (str(1000 + i), day, bal0 + i, 0),
        )
    conn.commit()
    conn.close()


def test_margin_90pct_write_and_read_paths(tmp_path):
    db = str(tmp_path / "m.db")
    _seed_margin_days(db, "20261224", 12, bal0=50)
    conn = sqlite3.connect(db)
    same = _margin_rows(12, bal0=50)
    assert osnap._margin_same_as_prior(conn, same, "20261228") is True
    mixed = _margin_rows(12, bal0=50)
    mixed[0]["margin_bal"] = 999
    mixed[1]["margin_bal"] = 888
    assert osnap._margin_same_as_prior(conn, mixed, "20261228") is False
    tiny = _margin_rows(9, bal0=50)
    assert osnap._margin_same_as_prior(conn, tiny, "20261228") is False
    filtered = osnap.filter_stale_twse_margin(
        conn,
        [{**r, "date": "20261228", "used_fallback": True} for r in same],
        "20261228",
    )
    assert all(str(r.get("date")) != "20261228" or not r.get("used_fallback") for r in filtered)
    conn.close()

    _seed_margin_days(db, "20261228", 12, bal0=50)
    assert osnap.is_daily_margin_current(db, "20261228", min_rows=10) is False
    _seed_margin_days(db, "20261229", 12, bal0=80)
    assert osnap.is_daily_margin_current(db, "20261229", min_rows=10) is True
    solo = str(tmp_path / "solo.db")
    _seed_margin_days(solo, "20261228", 12, bal0=10)
    assert osnap.is_daily_margin_current(solo, "20261228", min_rows=10) is True


def test_fugle_upsert_skip_missing_table_and_no_official_mix(tmp_path, monkeypatch):
    empty = str(tmp_path / "empty.db")
    sqlite3.connect(empty).close()
    conn = sqlite3.connect(empty)
    assert osnap._upsert_tdcc_holder_weekly(conn, [{"stock_id": "2330", "week_date": "20261225"}], "t") == 0
    assert osnap._upsert_etf_holdings_snapshot(conn, [{"etf_id": "0050", "constituent_id": "2330", "trade_date": "20261224"}], "t") == 0
    assert osnap._upsert_fugle_dividends(conn, [{"stock_id": "2330", "ex_date": "20260616"}], "t") == 0
    conn.close()

    db = _tmp_db(tmp_path)
    monkeypatch.setenv("FUGLE_API_KEY", FAKE_KEY)
    session = FakeSession(
        {
            "ownership/tdcc-distribution/": (200, TDCC_BODY),
            "ownership/etf-holdings/": (200, ETF_BODY),
            "corporate-actions/dividends": (200, DIV_BODY),
        }
    )
    client = fc.FugleClient(session=session)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO stock_universe VALUES ('0050','元大台灣50','ETF_PASSIVE')")
    conn.execute(
        "INSERT INTO daily_quotes VALUES ('20261224','2330','台積電','TW',1,1,1,1,99999,0,0,0,0)"
    )
    conn.commit()
    conn.close()
    out = osnap.sync_fugle_enrichment_batch(db, client=client, now="2026-12-29T01:00:00")
    assert out["tdcc"] >= 1 and out["etf_holdings"] >= 1 and out["dividends"] >= 1
    conn = sqlite3.connect(db)
    tdcc_src = conn.execute("SELECT source FROM tdcc_holder_weekly").fetchone()[0]
    etf_src = conn.execute("SELECT source FROM etf_holdings_snapshot LIMIT 1").fetchone()[0]
    div_src = conn.execute("SELECT source FROM fugle_dividends").fetchone()[0]
    assert tdcc_src == "fugle_tdcc"
    assert etf_src == "fugle_etf_holdings"
    assert div_src == "fugle_dividends"
    assert conn.execute("SELECT COUNT(*) FROM ex_rights").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM etf_div_event").fetchone()[0] == 0
    week = osnap.summarize_tdcc_week(TDCC_BODY["data"][0])
    assert week["pct_400_plus"] == pytest.approx(85.77)
    assert week["pct_1000_plus"] == pytest.approx(84.67)
    conn.close()


def test_chip_context_honest_none_and_persist_rejected(tmp_path):
    db = str(tmp_path / "chip.db")
    sqlite3.connect(db).close()
    ctx = cc.build_chip_context(db, "2330", as_of="20261224", persist=False)
    assert ctx["tdcc_weekly"] is None
    assert ctx["etf_holdings"] == []
    assert ctx["fugle_dividend"] is None
    with pytest.raises(ValueError):
        cc.build_chip_context(db, "2330", persist=True)

    db2 = _tmp_db(tmp_path)
    conn = sqlite3.connect(db2)
    conn.execute(
        "INSERT INTO daily_quotes VALUES ('20261224','2330','台積電','TW',1,1,1,1,10,0,1,1,1)"
    )
    conn.execute(
        """INSERT INTO tdcc_holder_weekly
           VALUES ('20261225','2330',100,85.77,84.67,NULL,NULL,'fugle_tdcc','t')"""
    )
    conn.execute(
        """INSERT INTO tdcc_holder_weekly
           VALUES ('20261218','2330',90,80.0,79.0,NULL,NULL,'fugle_tdcc','t')"""
    )
    conn.execute(
        """INSERT INTO etf_holdings_snapshot
           VALUES ('20261224','0050','2330','台積電',48.5,0.2,1000,'fugle_etf_holdings','t')"""
    )
    conn.execute(
        """INSERT INTO fugle_dividends
           VALUES ('2330','20260616',4.5,0,'','','fugle_dividends','t')"""
    )
    conn.commit()
    conn.close()
    ctx = cc.build_chip_context(db2, "2330", as_of="20261224", persist=False)
    assert ctx["tdcc_weekly"]["week_date"] == "20261225"
    assert ctx["tdcc_weekly"]["delta_400_plus"] == pytest.approx(5.77)
    assert ctx["etf_holdings"][0]["etf_symbol"] == "0050"
    assert ctx["fugle_dividend"]["source"] == "fugle_dividends"
    assert ctx["fugle_dividend"]["cash_dividend"] == pytest.approx(4.5)


def test_sidecar_does_not_block_nine_tracks_or_core19(tmp_path, monkeypatch):
    runner = main_runner.MainRunner.__new__(main_runner.MainRunner)
    runner.db_path = str(tmp_path / "r.db")
    sqlite3.connect(runner.db_path).close()
    monkeypatch.setattr("silent_track_runs.run_tracked", lambda *_a, **_k: {"ok": True})
    monkeypatch.setattr("silent_track_runs.needs_rerun", lambda *_a, **_k: False)
    monkeypatch.setattr("silent_track_runs.mark_track", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("mark")))

    def boom(*_a, **_k):
        raise RuntimeError("sidecar")

    monkeypatch.setattr("us_sector_anchors.warm_anchor_ret_3d_cache", boom)
    monkeypatch.setattr("official_snapshots.sync_fugle_enrichment_batch", boom)
    monkeypatch.setattr("theme_taxonomy.enrich_stocks_from_openapi", boom)
    report = runner._run_post_fuse_silent_tracks("20261224", skip_ok=True)
    assert report["as_of"] == "20261224"
    src = inspect.getsource(main_runner.MainRunner._run_post_fuse_silent_tracks)
    for name in NINE_TRACKS:
        assert name in src
    assert '_maybe("sector-flow-daily"' in src
    tail = src.split('_maybe("sector-flow-daily"')[-1]
    assert "mark_track" not in tail
    assert tuple(CORE_AFTER_FUSE) == CORE19
    assert len(CORE_AFTER_FUSE) == 19


@pytest.mark.production_db
def test_prod_db_sha_unchanged_by_readonly():
    if not PROD_DB.is_file():
        pytest.skip("無正式庫")
    before = _sha256(PROD_DB)
    cc.build_chip_context(str(PROD_DB), "2330", persist=False)
    conn = osnap._connect_ro(str(PROD_DB))
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("CREATE TABLE blocked(x INTEGER)")
    finally:
        conn.close()
    assert _sha256(PROD_DB) == before
