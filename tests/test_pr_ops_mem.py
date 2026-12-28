# -*- coding: utf-8 -*-
"""OPS-MEM：有界 LRU 快取、選股 GET 唯讀、kline_hop 連線衛生。全程離線。"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

import kline_hop
import live_quote
import pressure_support_watch as psw
import theme_screener_http as tsh

pytestmark = pytest.mark.smoke

_WRITE_VERBS = ("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "DROP", "REPLACE")


@pytest.fixture(autouse=True)
def _clear_caches():
    def clear():
        psw.clear_pressure_screen_cache()
        live_quote._QUOTE_CACHE.clear()
        live_quote._LAST_TRADE.clear()

    clear()
    yield
    clear()


def _run_threads(worker, n: int = 8) -> None:
    errors: list = []

    def wrapped(i: int) -> None:
        try:
            worker(i)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=wrapped, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads)
    assert errors == []


def _quotes_db(path: Path, *, wal: bool = False) -> str:
    with closing(sqlite3.connect(path)) as conn:
        if wal:
            conn.execute("PRAGMA journal_mode=WAL")
        for table in ("daily_quotes", "emerging_quotes"):
            conn.execute(
                f"CREATE TABLE {table} (date TEXT, stock_id TEXT, stock_name TEXT,"
                " open REAL, high REAL, low REAL, close REAL, volume INTEGER,"
                " turnover_k REAL)"
            )
        for day in range(1, 29):
            conn.execute(
                "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?)",
                (f"202609{day:02d}", "9901", "測甲", 10, 12, 9, 11, 500, 5500),
            )
        conn.execute(
            "INSERT INTO emerging_quotes VALUES (?,?,?,?,?,?,?,?,?)",
            ("20260901", "9902", "測乙", 20, 21, 19, 20.5, 30, 615),
        )
        conn.commit()
    return str(path)


# ---------------------------------------------------------------- 壓撐快取


def _day(n: int) -> str:
    return f"202609{n:02d}"


def _frame_keys() -> list:
    return [k[1] for k in psw._FRAME_CACHE]


def test_frame_cache_is_bounded_lru(tmp_path):
    db = _quotes_db(tmp_path / "q.db")
    first = psw._load_frames(db, _day(10), ["9901"])
    psw._load_frames(db, _day(11), ["9901"])
    assert psw._load_frames(db, _day(10), ["9901"]) is first
    psw._load_frames(db, _day(12), ["9901"])
    assert _frame_keys() == [_day(10), _day(12)]
    for n in range(13, 28):
        psw._load_frames(db, _day(n), ["9901"])
        assert len(psw._FRAME_CACHE) <= 2
    psw.clear_pressure_screen_cache()
    assert len(psw._FRAME_CACHE) == 0


def test_frame_cache_keeps_ttl(tmp_path, monkeypatch):
    db = _quotes_db(tmp_path / "q.db")
    clock = [1000.0]
    monkeypatch.setattr(psw.time, "monotonic", lambda: clock[0])
    first = psw._load_frames(db, _day(10), ["9901"])
    clock[0] += psw._FRAME_TTL_SEC + 1
    again = psw._load_frames(db, _day(10), ["9901"])
    assert again is not first
    assert len(psw._FRAME_CACHE) == 1


def _stub_pool(monkeypatch) -> list:
    calls: list = []

    def fake_pool(db_path, tag, *, as_of="", enrich=False):
        calls.append(as_of)
        return []

    monkeypatch.setattr(psw, "collect_pressure_pool", fake_pool)
    return calls


def test_screen_cache_is_bounded_lru(tmp_path, monkeypatch):
    calls = _stub_pool(monkeypatch)
    db = str(tmp_path / "none.db")
    keys = [f"2026{m:02d}{d:02d}" for m in (1, 2) for d in range(1, 29)]

    def screen(as_of: str):
        return psw.screen_pressure_support(db, psw.TAG_SIDEWAYS, as_of=as_of)

    for as_of in keys[:32]:
        screen(as_of)
    assert len(psw._SCREEN_CACHE) == 32
    screen(keys[0])
    assert len(calls) == 32
    screen(keys[32])
    cached = {k[2] for k in psw._SCREEN_CACHE}
    assert len(psw._SCREEN_CACHE) == 32
    assert keys[0] in cached and keys[1] not in cached
    for as_of in keys[33:]:
        screen(as_of)
        assert len(psw._SCREEN_CACHE) <= 32


def test_pressure_caches_thread_safe(tmp_path, monkeypatch):
    db = _quotes_db(tmp_path / "q.db")
    _stub_pool(monkeypatch)

    def worker(i: int) -> None:
        for j in range(40):
            psw._load_frames(db, _day(1 + (i + j) % 20), ["9901"])
            psw.screen_pressure_support(db, psw.TAG_TEST_PRESS, as_of=f"2026{i + 1:02d}{j % 28 + 1:02d}")
            if j % 17 == 0:
                psw.clear_pressure_screen_cache()

    _run_threads(worker)
    assert len(psw._FRAME_CACHE) <= 2
    assert len(psw._SCREEN_CACHE) <= 32


# ---------------------------------------------------------------- 報價快取

_QUOTE_KEYS = {
    "stock_id",
    "stock_name",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "pct_change",
    "change",
    "yesterday_close",
    "update_time",
    "is_realtime",
    "last_trade",
    "bid1",
    "ask1",
    "price_source",
}


class _FakeMis:
    def __init__(self):
        self.calls: list = []

    def get(self, url, **_kwargs):
        sid = url.split("ex_ch=")[1].split(".tw")[0].split("_", 1)[1]
        self.calls.append(sid)
        item = {"c": sid, "n": "測", "y": "100", "z": "101", "o": "100",
                "h": "102", "l": "99", "v": "5", "d": "20261224", "t": "10:00:00"}
        return type("R", (), {"status_code": 200, "json": lambda _s: {"msgArray": [item]}})()


@pytest.fixture
def mis(monkeypatch):
    fake = _FakeMis()
    monkeypatch.setattr(live_quote, "_SESSION", fake)
    return fake


def _cached_sids() -> list:
    return [sid for sid, _mkt in live_quote._QUOTE_CACHE]


def test_quote_cache_is_bounded_lru(mis):
    for i in range(256):
        live_quote.fetch_mis_quote(f"S{i:04d}")
    assert len(live_quote._QUOTE_CACHE) == 256
    live_quote.fetch_mis_quote("S0000")
    assert len(mis.calls) == 256
    live_quote.fetch_mis_quote("S0256")
    assert len(live_quote._QUOTE_CACHE) == 256
    assert "S0000" in _cached_sids() and "S0001" not in _cached_sids()
    for i in range(257, 600):
        live_quote.fetch_mis_quote(f"S{i:04d}")
        assert len(live_quote._QUOTE_CACHE) <= 256


def test_quote_ttl_and_return_shape_unchanged(mis, monkeypatch):
    clock = [5000.0]
    monkeypatch.setattr(live_quote.time, "time", lambda: clock[0])
    first = live_quote.fetch_mis_quote("9901", "TWSE")
    assert set(first) == _QUOTE_KEYS
    assert live_quote.fetch_mis_quote("9901", "TWSE") is first
    assert len(mis.calls) == 1
    clock[0] += live_quote._QUOTE_TTL_SEC + 0.1
    assert live_quote.fetch_mis_quote("9901", "TWSE") is not first
    assert len(mis.calls) == 2


def _tick(sid: str, z: str = "101") -> dict:
    return {"c": sid, "d": "20261224", "z": z}


def test_last_trade_is_bounded_and_keeps_recently_used():
    cap = 8192
    live_quote._last_price_pack(_tick("KEEP"), 100.0)
    live_quote._last_price_pack(_tick("DROP"), 100.0)
    for i in range(cap - 2):
        live_quote._last_price_pack(_tick(f"T{i}"), 100.0)
    assert live_quote._last_price_pack(_tick("KEEP", "-"), 90.0)[:2] == (101.0, "prev_in_spread")
    live_quote._last_price_pack(_tick("NEW"), 100.0)
    assert len(live_quote._LAST_TRADE) == cap
    assert ("KEEP", "20261224") in live_quote._LAST_TRADE
    assert ("DROP", "20261224") not in live_quote._LAST_TRADE


def test_quote_caches_thread_safe(mis):
    def worker(i: int) -> None:
        for j in range(150):
            sid = f"W{(i * 97 + j) % 400:04d}"
            assert live_quote.fetch_mis_quote(sid)["stock_id"] == sid

    _run_threads(worker)
    assert len(live_quote._QUOTE_CACHE) <= 256


# ---------------------------------------------------------------- 選股 GET 唯讀

_GET_URLS = (
    ("/api/screener/concepts", "/api/screener/concepts"),
    ("/api/screener/stocks", "/api/screener/stocks?limit=20"),
    ("/api/screener/stocks", "/api/screener/stocks?preset=space_ai"),
    ("/api/screener/stocks", "/api/screener/stocks?preset=flagship"),
    ("/api/screener/presets", "/api/screener/presets"),
    ("/screener", "/screener"),
)


def _get_all(db_path: str) -> dict:
    out = {}
    for route, url in _GET_URLS:
        code, body, ctype = tsh.handle_screener_get(route, url, db_path)
        assert code == 200, url
        if "json" in ctype:
            data = json.loads(body)
            assert data["ok"] is True, url
            out[url] = data
        else:
            assert "奇兵多標籤選股".encode("utf-8") in body
    return out


def _assert_empty(payloads: dict, *, degraded: bool = True) -> None:
    assert payloads["/api/screener/concepts"]["warzones"] == []
    for url, data in payloads.items():
        if "/stocks" in url:
            assert data["stocks"] == [] and data["count"] == 0
            assert data.get("degraded", False) is degraded


def _digest(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_get_on_missing_db_creates_nothing(tmp_path):
    folder = tmp_path / "nodb"
    folder.mkdir()
    _assert_empty(_get_all(str(folder / "missing.db")))
    assert os.listdir(folder) == []


def test_get_on_missing_parent_dir_creates_nothing(tmp_path):
    db = tmp_path / "no_such_dir" / "m.db"
    _assert_empty(_get_all(str(db)))
    assert not db.parent.exists()


@pytest.mark.parametrize("journal", ["delete", "wal"])
def test_get_on_readonly_empty_db_writes_nothing(tmp_path, journal):
    folder = tmp_path / "ro"
    folder.mkdir()
    db = folder / "empty.db"
    if journal == "wal":
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
    else:
        db.write_bytes(b"")
    before = _digest(str(db))
    os.chmod(db, 0o444)
    os.chmod(folder, 0o555)
    try:
        _assert_empty(_get_all(str(db)))
        assert os.listdir(folder) == ["empty.db"]
        assert _digest(str(db)) == before
    finally:
        os.chmod(folder, 0o755)
        os.chmod(db, 0o644)


def test_get_on_schema_without_concepts_inserts_no_rows(tmp_path):
    from theme_taxonomy import ensure_theme_taxonomy_tables

    db = str(tmp_path / "bare.db")
    ensure_theme_taxonomy_tables(db)
    before = _digest(db)
    got = _get_all(db)
    _assert_empty(got, degraded=False)
    assert got["/api/screener/concepts"]["degraded"] is True
    assert _digest(db) == before
    with closing(sqlite3.connect(db)) as conn:
        for table in ("stocks", "taxonomy_tags", "stock_tag_mapping"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def _screener_db(path: Path) -> str:
    from theme_concepts import apply_concept_overlays
    from theme_taxonomy import (
        SRC_SEED,
        TAG_CORE,
        ensure_tag,
        ensure_theme_taxonomy_tables,
        upsert_mapping,
    )

    db = str(path)
    ensure_theme_taxonomy_tables(db)
    with closing(sqlite3.connect(db)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute(
            "INSERT INTO stocks(stock_id,name,market,capital_twd,official_industry,"
            "business_summary,latest_close,updated_at) VALUES ('9901','測甲','EMERGING',"
            "248000000,'光電','星間雷射通訊模組',100,'2026-12-24')"
        )
        tid = ensure_tag(conn, major_sector="01_太空AI與低軌衛星",
                         sub_sector="星間雷射與高頻射頻核心", tag_type=TAG_CORE)
        upsert_mapping(conn, stock_id="9901", tag_id=tid, purity_grade="A", is_primary=True,
                       is_manual_override=True, rationale="測試本業", source=SRC_SEED)
        conn.commit()
    apply_concept_overlays(db)
    return db


@pytest.mark.parametrize("wal", [False, True])
def test_get_on_ready_db_returns_same_data_without_write_sql(tmp_path, monkeypatch, wal):
    from theme_concepts import list_concepts, run_preset, screen_stocks

    db = _screener_db(tmp_path / "s.db")
    if wal:
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
    want_concepts = tsh._group_warzones(list_concepts(db))
    want_stocks = screen_stocks(db, limit=20)
    want_preset = run_preset(db, "space_ai")
    before = _digest(db)

    statements: list = []
    real_connect = sqlite3.connect

    def traced(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(sqlite3, "connect", traced)
    got = _get_all(db)

    assert statements
    writes = [s for s in statements if s.lstrip().upper().startswith(_WRITE_VERBS)]
    assert writes == []
    assert _digest(db) == before
    assert got["/api/screener/concepts"]["warzones"] == want_concepts
    assert got["/api/screener/stocks?limit=20"]["stocks"] == want_stocks
    assert got["/api/screener/stocks?preset=space_ai"]["stocks"] == want_preset
    assert want_preset, "對照組不可為空"
    assert not any("degraded" in d for d in got.values())


def test_readonly_queries_leave_theme_concepts_module_untouched():
    import theme_concepts

    src = Path(__file__).resolve().parents[1] / "theme_screener_http.py"
    blob = src.read_text(encoding="utf-8")
    assert "FunctionType" not in blob
    before = (theme_concepts._connect, theme_concepts.ensure_concept_tags, theme_concepts.screen_stocks)
    fns = tsh._readonly_queries()
    assert before == (
        theme_concepts._connect,
        theme_concepts.ensure_concept_tags,
        theme_concepts.screen_stocks,
    )
    assert fns == (
        theme_concepts.list_concepts,
        theme_concepts.screen_stocks,
        theme_concepts.run_preset,
    )


def test_non_screener_route_touches_nothing(tmp_path):
    assert tsh.handle_screener_get("/nope", "/nope", str(tmp_path / "x.db")) is None
    assert not (tmp_path / "x.db").exists()


def test_http_get_screener_with_missing_db(tmp_path, monkeypatch):
    import main

    db = tmp_path / "absent" / "m.db"
    monkeypatch.setattr("config.get_db_path", lambda: str(db))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), main.HealthHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        for url in ("/screener", "/api/screener/concepts", "/api/screener/stocks?preset=robotics"):
            conn = HTTPConnection(*httpd.server_address, timeout=10)
            conn.request("GET", url)
            resp = conn.getresponse()
            resp.read()
            conn.close()
            assert resp.status == 200, url
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert not db.parent.exists()


# ---------------------------------------------------------------- kline_hop


@pytest.fixture
def tracked(monkeypatch):
    """記下每條連線的 busy_timeout 與是否真的呼叫 close()。"""
    seen: list = []
    real_connect = sqlite3.connect

    class Tracked(sqlite3.Connection):
        closed_by_caller = False
        busy_timeout = None

        def close(self):
            if not self.closed_by_caller:
                self.busy_timeout = sqlite3.Connection.execute(self, "PRAGMA busy_timeout").fetchone()[0]
                self.closed_by_caller = True
            super().close()

    def connect(*args, **kwargs):
        kwargs["factory"] = Tracked
        conn = real_connect(*args, **kwargs)
        seen.append(conn)
        return conn

    monkeypatch.setattr(sqlite3, "connect", connect)
    return seen


def _read_calls(db: str):
    bar = [{"t": "202609010900", "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0, "v": 1.0}]
    return {
        "load_daily_bars": lambda: kline_hop.load_daily_bars("9901", db),
        "emerging_fallback": lambda: kline_hop.load_daily_bars("9902", db),
        "stock_name": lambda: kline_hop._stock_name("9903", db),
        "stored_interval": lambda: kline_hop._load_stored_interval("9901", "30", db),
        "minute_60": lambda: kline_hop.load_minute_bars("9901", "60", db),
        "minute_30": lambda: kline_hop.load_minute_bars("9901", "30", db),
        "official_day_bar": lambda: kline_hop.official_day_bar("9901", "20260901", db),
        "align_window": lambda: kline_hop.align_minute_window_to_official(bar, "9901", db),
    }


def test_every_kline_connection_has_busy_timeout(tmp_path, tracked):
    db = _quotes_db(tmp_path / "k.db")
    kline_hop.ensure_minute_bars_table(db)
    bars = [{"t": "202609010900", "o": 1, "h": 2, "l": 1, "c": 2, "v": 3}]
    assert kline_hop.save_minute_bars("9901", "60", bars, db) == 1
    tracked_before_reads = len(tracked)
    for name, call in _read_calls(db).items():
        n = len(tracked)
        call()
        assert len(tracked) > n, name
    assert tracked_before_reads >= 3
    assert [c.busy_timeout for c in tracked if c.closed_by_caller and c.busy_timeout < 5000] == []


@pytest.mark.parametrize("schema", ["no_tables", "ready"])
def test_every_kline_connection_is_closed(tmp_path, tracked, schema):
    if schema == "ready":
        db = _quotes_db(tmp_path / "k.db")
    else:
        db = str(tmp_path / "bare.db")
        Path(db).write_bytes(b"")
    for name, call in _read_calls(db).items():
        start = len(tracked)
        call()
        opened = tracked[start:]
        assert opened, name
        assert all(c.closed_by_caller for c in opened), name
        assert all(c.busy_timeout >= 5000 for c in opened), name


def test_kline_reads_never_create_a_db(tmp_path):
    folder = tmp_path / "k"
    folder.mkdir()
    db = str(folder / "missing.db")
    results = {name: call() for name, call in _read_calls(db).items()}
    assert os.listdir(folder) == []
    for name in ("load_daily_bars", "emerging_fallback", "stored_interval", "minute_60", "minute_30"):
        assert results[name] == [], name
    assert results["stock_name"] == "" and results["official_day_bar"] == {}


def test_kline_reads_never_create_tables(tmp_path):
    db = _quotes_db(tmp_path / "k.db")
    before = _digest(db)
    assert kline_hop.load_minute_bars("9901", "60", db) == []
    assert kline_hop._load_stored_interval("9901", "30", db) == []
    assert _digest(db) == before


@pytest.mark.parametrize("wal", [False, True])
def test_kline_read_write_behaviour_unchanged(tmp_path, wal):
    db = _quotes_db(tmp_path / "有 空白#?.db", wal=wal)
    daily = kline_hop.load_daily_bars("9901", db)
    assert len(daily) == 28 and daily[-1]["t"] == "20260928"
    assert kline_hop.load_daily_bars("9902", db)[0]["c"] == 20.5
    assert kline_hop._stock_name("9901", db) == "測甲"
    assert kline_hop._stock_name("9902", db) == "測乙"
    assert kline_hop.official_day_bar("9901", "20260901", db)["close"] == 11.0
    bars = [{"t": "202609010900", "o": 1, "h": 2, "l": 1, "c": 2, "v": 3}]
    assert kline_hop.save_minute_bars("9901", "60", bars, db) == 1
    assert kline_hop.load_minute_bars("9901", "60", db) == [
        {"t": "202609010900", "o": 1.0, "h": 2.0, "l": 1.0, "c": 2.0, "v": 3.0}
    ]
