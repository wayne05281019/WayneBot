# -*- coding: utf-8 -*-
"""PR 6D-3L-2-PERF：主圖首包近端裁切、永久碟快取讀寫回退、盤後預計算。tmp_path；零寫正式庫。"""
from __future__ import annotations

import hashlib
import inspect
import io
import json
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import main_runner
import terminal_v2_api as api

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
APP_JS = ROOT / "static" / "terminal_v2_app.js"
YDAY = "20261230"
AFTER_NOW = datetime(2026, 12, 31, 16, 40, tzinfo=api.TAIPEI)
PROD_FILES = (
    ROOT / "terminal_v2_api.py",
    ROOT / "static" / "terminal_v2_app.js",
    ROOT / "main_runner.py",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.exists() else None


@pytest.fixture(autouse=True)
def _reset():
    api.PAYLOAD_CACHE.clear()
    yield
    api.PAYLOAD_CACHE.clear()


def _bar(day, ts=None, c=100.0):
    raw = {"o": c, "h": c + 1, "l": c - 1, "c": c}
    return {
        "trade_date": day,
        "timestamp": ts or day,
        "ohlc_raw": raw,
        "ohlc_adj": dict(raw),
        "volume": 10.0,
        "event_flags": [],
    }


def _payload(*, n_daily=200, n_60=160, n_15=200, overlays=3):
    daily = []
    for i in range(n_daily):
        day = f"2025{(i // 28) + 1:02d}{(i % 28) + 1:02d}"
        daily.append(_bar(day, day, 100 + i * 0.1))
    daily[-1]["trade_date"] = YDAY
    daily[-1]["timestamp"] = YDAY
    minutes = [_bar(YDAY, f"2026-12-30 {9 + (i // 6):02d}:{(i % 6) * 10:02d}", 100 + i) for i in range(n_60)]
    m15 = [_bar(YDAY, f"2026-12-30 {9 + (i // 4):02d}:{(i % 4) * 15:02d}", 100 + i) for i in range(n_15)]
    segs = [{"id": f"seg-{i}", "layer": "macro", "source_tf": "D"} for i in range(overlays)]
    pivots = [{"i": i, "kind": "H" if i % 2 else "L"} for i in range(overlays)]
    return {
        "meta": {
            "symbol": "2330",
            "name": "台積電",
            "market": "twse",
            "as_of_date": YDAY,
            "latest_daily_date": YDAY,
            "intraday_availability": {"60m": "ok", "30m": "ok", "15m": "ok"},
            "is_liquidity_frozen": False,
        },
        "verdict": {
            "primary_code": "WAVE_2_TO_3",
            "primary_name_zh": "2轉3",
            "direction": "bull",
            "launch_allowed": True,
            "alternatives": [],
            "elim_rows": [],
            "targets": [],
        },
        "levels": {"defense_px": 90.0, "invalidation_px": 88.0, "confirm_px": 110.0, "targets": []},
        "bars_daily": daily,
        "bars_60m": minutes,
        "bars_30m": [],
        "bars_15m": m15,
        "watching_view": {"confirm_px": 110.0, "defense_px": 90.0},
        "holding_view": {},
        "overlay_segments": segs,
        "daily_wave_pivots": pivots,
        "support_ladder": [],
    }


def _wire(monkeypatch, path):
    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: YDAY)
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_sector_rank", lambda *_a, **_k: None)
    monkeypatch.setattr(api, "_history", lambda *_a, **_k: (110.0, 90.0))
    monkeypatch.setattr(api, "_prefetched", lambda *_a, **_k: set())
    monkeypatch.setattr(api, "_repair_open_hour_volume", lambda p, *_a, **_k: p)
    monkeypatch.setattr(api, "_cold_fetch_minutes", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_call_bounded", lambda *_a, **_k: None)
    monkeypatch.setattr(api, "_session_open", lambda *_a, **_k: False)


def test_first_packet_trims_history_and_keeps_overlays(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    payload = _payload()
    _wire(monkeypatch, path)
    segs = list(payload["overlay_segments"])
    pivots = list(payload["daily_wave_pivots"])
    code, body = api.chart_payload_view(
        "2330", "60m", "close", as_of=YDAY, db_path=path, now=AFTER_NOW,
        builder=lambda *_a: payload, cold_fetch=lambda *_a: False, include_history=False,
    )
    assert code == 200
    assert "bars_daily_history" not in body
    assert body.get("history_omitted") is True
    assert len(body["payload"]["bars_daily"]) == api.NEAR_DAILY_BARS
    assert len(body["payload"]["bars_60m"]) == api.NEAR_60M_BARS
    assert body["payload"]["bars_15m"] == []
    api.PAYLOAD_CACHE.clear()
    code15, body15 = api.chart_payload_view(
        "2330", "15m", "close", as_of=YDAY, db_path=path, now=AFTER_NOW,
        builder=lambda *_a: payload, cold_fetch=lambda *_a: False, include_history=False,
    )
    assert code15 == 200
    assert len(body15["payload"]["bars_15m"]) == api.NEAR_15M_BARS
    assert body["payload"]["overlay_segments"] == segs
    assert body["payload"]["daily_wave_pivots"] == pivots
    assert body["payload"]["bars_daily"][-1]["trade_date"] == YDAY


def test_include_history_keeps_full_daily_history(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    payload = _payload()
    _wire(monkeypatch, path)
    code, body = api.chart_payload_view(
        "2330", "60m", "close", as_of=YDAY, db_path=path, now=AFTER_NOW,
        builder=lambda *_a: payload, cold_fetch=lambda *_a: False, include_history=True,
    )
    assert code == 200
    hist = body.get("bars_daily_history") or []
    assert len(hist) >= api.NEAR_DAILY_BARS
    assert len(body["payload"]["bars_daily"]) == 200
    assert body.get("history_omitted") is not True
    assert body["payload"]["overlay_segments"]


def test_disk_cache_hit_skips_builder(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    cached = {
        "symbol": "2330",
        "tf": "60m",
        "as_of_date": YDAY,
        "payload": {"bars_daily": [_bar(YDAY)], "overlay_segments": [{"id": "keep"}]},
        "presentation": {},
    }
    assert api.write_chart_payload_cache_file(path, "2330", "60m", YDAY, cached)
    _wire(monkeypatch, path)

    def boom(*_a, **_k):
        raise AssertionError("不該重算")

    monkeypatch.setattr(api, "_build_payload", boom)
    code, body = api.chart_payload_view(
        "2330", "60m", "close", as_of=YDAY, db_path=path, now=AFTER_NOW,
    )
    assert code == 200
    assert body.get("cache_source") == "disk"
    assert body["payload"]["overlay_segments"][0]["id"] == "keep"


def test_disk_cache_expired_or_unsafe_falls_back(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    stale = {
        "symbol": "2330",
        "tf": "60m",
        "as_of_date": "20260101",
        "payload": {"bars_daily": [_bar("20260101")]},
    }
    api.write_chart_payload_cache_file(path, "2330", "60m", YDAY, stale)
    payload = _payload(n_daily=30, n_60=10, n_15=10)
    _wire(monkeypatch, path)
    code, body = api.chart_payload_view(
        "2330", "60m", "close", as_of=YDAY, db_path=path, now=AFTER_NOW,
        builder=lambda *_a: payload, cold_fetch=lambda *_a: False,
    )
    assert code == 200
    assert body.get("cache_source") != "disk"
    assert body["as_of_date"] == YDAY
    cache_dir = api.chart_payload_cache_dir(path)
    assert api._safe_chart_cache_path(cache_dir, "../wayne_market.db") is None
    assert api._safe_chart_cache_path(cache_dir, "2330_60m_20261230.json.bak") is None
    assert api.read_chart_payload_cache(path, "2330", "60m", "19990101") is None


def test_precompute_writes_cache_not_prod_db(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE user_watchlist (user_id TEXT, stock_code TEXT, stock_name TEXT, created_at TEXT)")
    con.execute("CREATE TABLE user_holdings (user_id TEXT, stock_code TEXT, stock_name TEXT, shares REAL, cost_price REAL, updated_at TEXT)")
    con.execute(
        "CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, stock_name TEXT, volume REAL)"
    )
    con.execute("INSERT INTO user_watchlist VALUES ('1','2330','台積電','t')")
    con.execute("INSERT INTO daily_quotes VALUES (?,?,?,?)", (YDAY, "2317", "鴻海", 999))
    con.commit()
    con.close()
    payload = _payload(n_daily=20, n_60=5, n_15=5)
    _wire(monkeypatch, str(db))
    before = _sha256(PROD_DB) if PROD_DB.exists() else None
    report = api.precompute_chart_payload_cache(
        str(db), YDAY, now=AFTER_NOW, builder=lambda *_a: payload,
    )
    assert report["ok"] >= 1
    cache_file = api.chart_payload_cache_dir(str(db)) / "2330_60m_20261230.json"
    assert cache_file.is_file()
    data = json.loads(cache_file.read_text(encoding="utf-8"))
    assert data["symbol"] == "2330"
    assert "bars_daily_history" not in data
    if PROD_DB.exists():
        assert _sha256(PROD_DB) == before


def test_post_fuse_hook_and_frontend_history_param():
    src = inspect.getsource(main_runner.MainRunner._run_post_fuse_silent_tracks)
    pre = inspect.getsource(main_runner.MainRunner._run_chart_payload_precompute)
    assert "precompute_chart_payload_cache" in pre
    assert "chart-payload-cache" in pre
    assert "include_chart_cache" in src
    job = inspect.getsource(main_runner.MainRunner.run_increment_job)
    assert "include_chart_cache=False" in job
    assert "_spawn_chart_payload_precompute" in job
    assert "with busy_window(\"fuse\"" not in inspect.getsource(
        main_runner.MainRunner._spawn_chart_payload_precompute
    )
    app = APP_JS.read_text(encoding="utf-8")
    assert "include_history=1" in app
    assert "載入完整日K" in app
    assert "bars_daily_history &&" in app
    api_src = inspect.getsource(api.handle_request)
    assert "include_history" in api_src


def test_node_check_terminal_v2_app():
    proc = subprocess.run(
        ["node", "--check", str(APP_JS)],
        capture_output=True, text=True, cwd=str(ROOT),
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_handle_request_passes_include_history(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    payload = _payload(n_daily=20, n_60=5, n_15=5)
    _wire(monkeypatch, path)
    seen = {}

    def wrap(*_a, **k):
        seen["include_history"] = k.get("include_history")
        return 200, {"symbol": "2330", "quote_mode": "close_fixed"}

    monkeypatch.setattr(api, "chart_payload_view", wrap)
    raw = b""
    h = SimpleNamespace(
        path="/api/v2/chart-payload?symbol=2330&tf=60m&mode=close&include_history=1",
        command="GET", wfile=io.BytesIO(), rfile=io.BytesIO(raw),
        headers={"Content-Length": "0"}, code=None,
        send_response=lambda code: setattr(h, "code", code),
        send_header=lambda *_: None, end_headers=lambda: None,
    )
    api.handle_request(h, "/api/v2/chart-payload")
    assert seen.get("include_history") is True


def test_anti_patch_and_prod_db_untouched():
    new_src = "\n".join((
        inspect.getsource(api._trim_chart_wire),
        inspect.getsource(api.read_chart_payload_cache),
        inspect.getsource(api.write_chart_payload_cache_file),
        inspect.getsource(api.precompute_chart_payload_cache),
        inspect.getsource(api._safe_chart_cache_path),
    ))
    assert "leave_zero(" not in new_src
    assert "golden_buy(" not in new_src
    assert "/live/terminal" not in new_src
    assert "ALTER TABLE daily_quotes" not in new_src
    assert "CREATE TABLE daily_quotes" not in new_src
    assert "overlay_segments" in inspect.getsource(api._trim_chart_wire)
    hook = inspect.getsource(main_runner.MainRunner._run_chart_payload_precompute)
    tail = hook.split("precompute_chart_payload_cache")[-1]
    assert "wayne_market.db" not in tail
    app = APP_JS.read_text(encoding="utf-8")
    assert "/live/terminal" not in app
    if PROD_DB.exists() and _INITIAL_PROD_DB_SHA:
        assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
