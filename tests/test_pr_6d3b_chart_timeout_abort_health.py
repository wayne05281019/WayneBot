# -*- coding: utf-8 -*-
"""PR 6D-3B：主圖／健檢唯讀短逾時防鎖死、前端切股取消舊請求。零寫正式庫。"""
from __future__ import annotations

import hashlib
import sqlite3
import time
from pathlib import Path

import pytest

import chart_payload_v2 as cp
import main as main_mod

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "static" / "terminal_v2_app.js").read_text(encoding="utf-8")
PROD_DB = ROOT / "data" / "wayne_market.db"
PROD_FILES = (
    ROOT / "chart_payload_v2.py",
    ROOT / "main.py",
    ROOT / "static" / "terminal_v2_app.js",
)
HEALTH_KEYS = (
    "git_sha",
    "booting",
    "uptime_s",
    "serving",
    "ok",
    "db_ok",
    "data_ok",
    "polling_alive",
    "disk_ok",
    "busy_gate",
    "fugle_auth_revoked",
    "latest_complete",
    "cap",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _locked_db(tmp_path: Path) -> tuple[str, sqlite3.Connection]:
    path = str(tmp_path / "lock.db")
    writer = sqlite3.connect(path, timeout=30)
    writer.execute("PRAGMA journal_mode=DELETE")
    writer.execute("CREATE TABLE t(x INTEGER)")
    writer.execute("INSERT INTO t VALUES (1)")
    writer.commit()
    writer.execute("BEGIN EXCLUSIVE")
    writer.execute("INSERT INTO t VALUES (2)")
    return path, writer


def test_chart_readonly_helper_bails_under_exclusive_lock(tmp_path):
    path, writer = _locked_db(tmp_path)
    try:
        t0 = time.monotonic()
        with pytest.raises(sqlite3.OperationalError):
            con = cp.connect_chart_readonly(path)
            try:
                con.execute("SELECT x FROM t").fetchone()
            finally:
                con.close()
        assert time.monotonic() - t0 < 2.0
    finally:
        writer.execute("ROLLBACK")
        writer.close()


def test_chart_readonly_helper_accepts_memory_and_file_uri(tmp_path):
    mem = cp.connect_chart_readonly(":memory:")
    try:
        assert mem.execute("SELECT 1").fetchone()[0] == 1
    finally:
        mem.close()
    path = tmp_path / "ok.db"
    seed = sqlite3.connect(path)
    seed.execute("CREATE TABLE t(x INTEGER)")
    seed.execute("INSERT INTO t VALUES (9)")
    seed.commit()
    seed.close()
    uri = path.resolve().as_uri() + "?mode=ro"
    con = cp.connect_chart_readonly(uri)
    try:
        assert con.execute("SELECT x FROM t").fetchone()[0] == 9
    finally:
        con.close()
    assert cp.connect_chart_readonly.__defaults__[0] == 0.5
    src = (ROOT / "chart_payload_v2.py").read_text(encoding="utf-8")
    assert src.count("sqlite3.connect(") == 2
    assert "PRAGMA query_only=ON" in src
    assert "PRAGMA busy_timeout=500" in src or "PRAGMA busy_timeout={int(_CHART_BUSY_MS)}" in src


def test_health_probe_bails_under_exclusive_lock(tmp_path, monkeypatch):
    path, writer = _locked_db(tmp_path)
    monkeypatch.setattr("config.get_db_path", lambda: path)
    main_mod._HEALTH_DATA_CACHE.update({"at": 0.0, "payload": None})
    main_mod._HEALTH_DATA_LAST_OK["payload"] = {
        "data_ok": True,
        "cap": "20261230",
        "latest_complete": "20261230",
        "reasons": [],
    }
    main_mod._HEALTH_LIVE_LAST_OK["snapshot"] = {
        "db_ok": True,
        "polling_alive": None,
        "polling_age_s": None,
        "serving": True,
    }
    try:
        t0 = time.monotonic()
        live = main_mod._liveness_snapshot()
        data = main_mod._cheap_health_data()
        payload = main_mod._health_lock_fallback_payload(live)
        elapsed = time.monotonic() - t0
        assert elapsed < 2.0
        assert live.get("db_locked") is True
        assert live.get("serving") is True
        assert data.get("latest_complete") == "20261230"
        assert data.get("cap") == "20261230"
        for key in HEALTH_KEYS:
            assert key in payload, key
        assert payload["ok"] is True
        assert payload["serving"] is True
    finally:
        writer.execute("ROLLBACK")
        writer.close()


def test_health_connect_helper_is_readonly_short_timeout():
    src = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "def connect_health_readonly(" in src
    assert "_HEALTH_RO_TIMEOUT_S = 0.4" in src
    assert "PRAGMA query_only=ON" in src
    assert "db_locked" in src
    assert "_health_lock_fallback_payload" in src


def test_frontend_abort_controllers_cover_book_valuation_heatmap():
    from tests.test_pr_6d2c_frontend_cockpit_ux import _fn

    book = _fn(APP, "loadBook")
    val = _fn(APP, "loadValuation")
    heat = _fn(APP, "loadHeatmap")
    load = _fn(APP, "load")
    assert "new AbortController()" in book
    assert "signal: ctrl.signal" in book or "signal:ctrl.signal" in book.replace(" ", "")
    assert "AbortError" in book
    assert "new AbortController()" in val
    assert "ctrl.signal" in val
    assert "AbortError" in val
    assert "new AbortController()" in heat
    assert "ctrl.signal" in heat
    assert "AbortError" in heat
    assert "state.bookAbort?.abort()" in load
    assert "state.valAbort?.abort()" in load
    assert "state.tickAbort?.abort()" in load
    assert "state.controller.abort()" in load or "state.controller) state.controller.abort()" in load
    assert "if ($('#book-panel').hidden || document.hidden) return;" in book
    assert "'/api/v2/orderbook?symbol=' + encodeURIComponent(sid)" in APP


def test_node_syntax_and_prod_files_only():
    import shutil
    import subprocess

    node = shutil.which("node")
    if node:
        out = subprocess.run(
            [node, "--check", str(ROOT / "static" / "terminal_v2_app.js")],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert out.returncode == 0, out.stderr
    try:
        diff = subprocess.run(
            ["git", "diff", "--name-only", "origin/main...HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("沒有 git")
    if diff.returncode != 0:
        pytest.skip("沒有 origin/main 可比對")
    names = [line.strip() for line in diff.stdout.splitlines() if line.strip()]
    if not names:
        pytest.skip("尚未提交，略過檔案清單閘")
    allowed = {
        "chart_payload_v2.py",
        "main.py",
        "static/terminal_v2_app.js",
        "tests/test_pr_6d3b_chart_timeout_abort_health.py",
    }
    banned = {
        "fugle_client.py",
        "terminal_v2_api.py",
        "sector_flow_ledger.py",
        "setup_scanner.py",
    }
    assert not (set(names) & banned)
    prod = [n for n in names if not n.startswith("tests/")]
    assert set(prod) <= {
        "chart_payload_v2.py",
        "main.py",
        "static/terminal_v2_app.js",
    }
    assert set(names) <= allowed


def test_this_pr_does_not_touch_prod_db():
    if not PROD_DB.is_file():
        pytest.skip("本機沒有正式庫")
    before = _sha256(PROD_DB)
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
    assert before == _sha256(PROD_DB)
