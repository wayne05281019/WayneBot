# -*- coding: utf-8 -*-
"""PR 6D-3L-4：盤後點開背景寫入永久碟快取、暫存檔併發互踩、櫃買 Yahoo 404 靜音。tmp_path；零寫正式庫。"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest

import taiwan_market as tm
import terminal_v2_api as api
from test_pr_6d3l2_payload_trim_and_precompute import AFTER_NOW, YDAY, _payload, _wire

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
LIVE_NOW = datetime(2026, 12, 30, 10, 5, tzinfo=api.TAIPEI)
CLOSED_NOW = datetime(2026, 12, 31, 18, 10, tzinfo=api.TAIPEI)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.is_file() else None


@pytest.fixture(autouse=True)
def _reset():
    api.PAYLOAD_CACHE.clear()
    yield
    api.PAYLOAD_CACHE.clear()


def _prod_wire(monkeypatch, path, payload, *, tw_phase="after"):
    _wire(monkeypatch, path)
    monkeypatch.setattr(api, "_build_payload", lambda *_a, **_k: payload)
    monkeypatch.setattr(api, "_daily_history", lambda p, *_a, **_k: list(p.get("bars_daily") or []))
    monkeypatch.setattr(api, "_hydrate_minutes_from_memory", lambda p, *_a, **_k: p)
    monkeypatch.setattr("fugle_client.market_clock", lambda *_a, **_k: {"tw": tw_phase})


def _wait_cache(path: str, sid="2330", tf="60m", day=YDAY, timeout=2.0) -> Path:
    target = api.chart_payload_cache_dir(path) / f"{sid}_{tf}_{day}.json"
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if target.is_file():
            return target
        time.sleep(0.02)
    return target


def test_after_hours_first_open_writes_disk_cache_second_hits(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    payload = _payload(n_daily=40, n_60=20, n_15=10)
    builds = []

    def build(*_a, **_k):
        builds.append(1)
        return payload

    _prod_wire(monkeypatch, path, payload, tw_phase="after")
    monkeypatch.setattr(api, "_build_payload", build)
    before = _sha256(PROD_DB) if PROD_DB.is_file() else None
    code, body = api.chart_payload_view(
        "2330", "60m", "close", as_of=YDAY, db_path=path, now=AFTER_NOW,
        include_history=False,
    )
    assert code == 200
    assert body.get("quote_mode") == "close_fixed"
    assert body.get("cache_source") != "disk"
    cache = _wait_cache(path)
    assert cache.is_file(), "盤後首次點開應背景寫入永久碟快取"
    data = json.loads(cache.read_text(encoding="utf-8"))
    assert data["symbol"] == "2330"
    assert data.get("as_of_date") == YDAY
    assert data.get("payload", {}).get("bars_daily")
    api.PAYLOAD_CACHE.clear()
    code2, body2 = api.chart_payload_view(
        "2330", "60m", "close", as_of=YDAY, db_path=path, now=AFTER_NOW,
        include_history=False,
    )
    assert code2 == 200
    assert body2.get("cache_source") == "disk"
    assert len(builds) == 1
    if PROD_DB.is_file() and before:
        assert _sha256(PROD_DB) == before


def test_closed_session_also_writes_disk_cache(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    payload = _payload(n_daily=20, n_60=8, n_15=8)
    _prod_wire(monkeypatch, path, payload, tw_phase="closed")
    code, body = api.chart_payload_view(
        "2330", "60m", "auto", as_of=YDAY, db_path=path, now=CLOSED_NOW,
    )
    assert code == 200
    assert body["quote_mode"] == "close_fixed"
    assert _wait_cache(path).is_file()


def test_live_include_history_and_fallback_never_write(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    payload = _payload(n_daily=20, n_60=8, n_15=8)
    _prod_wire(monkeypatch, path, payload, tw_phase="open")
    monkeypatch.setattr(api, "_session_open", lambda *_a, **_k: True)
    cache_dir = api.chart_payload_cache_dir(path)
    code, body = api.chart_payload_view(
        "2330", "60m", "auto", as_of=YDAY, db_path=path, now=LIVE_NOW,
    )
    assert code == 200
    assert body["quote_mode"] == "intraday_live"
    time.sleep(0.15)
    assert not cache_dir.exists() or not list(cache_dir.glob("*.json"))

    api.PAYLOAD_CACHE.clear()
    _prod_wire(monkeypatch, path, payload, tw_phase="after")
    code, body = api.chart_payload_view(
        "2330", "60m", "close", as_of=YDAY, db_path=path, now=AFTER_NOW,
        include_history=True,
    )
    assert code == 200
    time.sleep(0.15)
    assert not list(cache_dir.glob("*.json"))

    api.PAYLOAD_CACHE.clear()
    hist = list(payload["bars_daily"])
    averages = {"adj": {}, "raw": {}}

    def boom(*_a, **_k):
        raise RuntimeError("compute_fail")

    monkeypatch.setattr(api.PAYLOAD_CACHE, "get", boom)
    monkeypatch.setattr(api.PAYLOAD_CACHE, "_peek_last_ok", lambda *_a, **_k: (True, (payload, hist, averages)))
    code, body = api.chart_payload_view(
        "2330", "60m", "close", as_of=YDAY, db_path=path, now=AFTER_NOW,
    )
    assert code == 200
    assert body.get("cache_fallback") is True
    time.sleep(0.15)
    assert not list(cache_dir.glob("*.json"))


def test_concurrent_cache_writes_do_not_stomp_tmp(tmp_path):
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    cached = {
        "symbol": "2330",
        "tf": "60m",
        "as_of_date": YDAY,
        "payload": {"bars_daily": [{"trade_date": YDAY, "ohlc_raw": {"c": 100}}]},
    }
    errors = []

    def worker(n):
        blob = dict(cached)
        blob["n"] = n
        try:
            ok = api.write_chart_payload_cache_file(path, "2330", "60m", YDAY, blob)
            if not ok:
                errors.append("write_false")
        except Exception as exc:
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert errors == []
    cache = api.chart_payload_cache_dir(path) / "2330_60m_20261230.json"
    assert cache.is_file()
    data = json.loads(cache.read_text(encoding="utf-8"))
    assert data["symbol"] == "2330"
    assert data["payload"]["bars_daily"]
    leftovers = list(api.chart_payload_cache_dir(path).glob("*.tmp"))
    assert leftovers == []
    src = inspect.getsource(api.write_chart_payload_cache_file)
    assert "os.getpid()" in src
    assert "threading.get_ident()" in src
    assert "os.urandom" in src
    assert "os.replace" in src
    assert "fsync" in src


def test_replace_failure_cleans_unique_tmp(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    cached = {
        "symbol": "2330",
        "tf": "60m",
        "as_of_date": YDAY,
        "payload": {"bars_daily": [{"trade_date": YDAY}]},
    }

    def boom(*_a, **_k):
        raise OSError("replace_fail")

    monkeypatch.setattr(os, "replace", boom)
    assert api.write_chart_payload_cache_file(path, "2330", "60m", YDAY, cached) is False
    cache_dir = api.chart_payload_cache_dir(path)
    assert list(cache_dir.glob("*.tmp")) == []


def test_otc_index_bars_drop_yahoo_keep_official_and_fugle(monkeypatch):
    src = inspect.getsource(tm._fetch_otc_index_bars)
    assert "_fetch_otc_yahoo_ohlc" not in src
    assert "%5ETWOII" not in src
    assert "%5ETWO" not in src
    assert "_fetch_otc_index_month" in src
    assert "_fetch_otc_fugle_ohlc" in src
    yahoo = []
    monkeypatch.setattr(tm, "_fetch_otc_index_month", lambda *_a, **_k: [
        {"date": "20261229", "close": 250.0, "open": 249, "high": 251, "low": 248, "volume": 1}
    ])
    monkeypatch.setattr(tm, "_fetch_otc_fugle_ohlc", lambda: [
        {"date": "20261230", "open": 251.0, "high": 252.0, "low": 250.0, "close": 251.5, "volume": 2.0, "pct_change": 0.6}
    ])
    monkeypatch.setattr(tm, "_fetch_otc_yahoo_ohlc", lambda *_a, **_k: yahoo.append("hit") or [
        {"date": "20261231", "close": 9}
    ])
    bars = tm._fetch_otc_index_bars()
    assert yahoo == []
    days = [row["date"] for row in bars]
    assert "20261229" in days
    assert "20261230" in days
    assert "20261231" not in days


def test_yahoo_minutes_otc_silent_empty_twii_unchanged(monkeypatch):
    src = inspect.getsource(api._yahoo_minutes)
    assert "%5ETWOII" not in src
    assert "%5ETWO" not in src
    assert "%5ETWII" in src

    def boom(*_a, **_k):
        raise AssertionError("櫃買分時不該打 Yahoo")

    monkeypatch.setattr("requests.get", boom)
    assert api._yahoo_minutes("OTC", "INDEX", YDAY) == {}
    assert api._yahoo_minutes("TWOII", "INDEX", YDAY) == {}
    assert api._yahoo_minutes("TWC00", "INDEX", YDAY) == {}
    bus = api.QuoteBus(YDAY, "")
    out = api._stitch(bus, "OTC", "INDEX", {}, LIVE_NOW)
    assert isinstance(out, dict)
    assert out.get("intraday_points") == []


def test_anti_patch_and_prod_db_untouched():
    new_src = "\n".join((
        inspect.getsource(api.write_chart_payload_cache_file),
        inspect.getsource(api._spawn_ondemand_chart_cache),
        inspect.getsource(api._should_write_ondemand_chart_cache),
        inspect.getsource(api.chart_payload_view),
        inspect.getsource(api._yahoo_minutes),
        inspect.getsource(tm._fetch_otc_index_bars),
    ))
    assert "leave_zero(" not in new_src
    assert "golden_buy(" not in new_src
    assert 'mode="floor"' not in new_src
    assert "invalidation_separated_by_tick" not in new_src
    assert "/live/terminal" not in new_src
    assert "ALTER TABLE daily_quotes" not in new_src
    assert "if sid == " not in new_src
    if PROD_DB.is_file() and _INITIAL_PROD_DB_SHA:
        assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
