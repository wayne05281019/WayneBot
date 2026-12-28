# -*- coding: utf-8 -*-
"""PR 6C-2：海選 GET 零寫檔、theme_concepts 原生 readonly、零 FunctionType、screener.html XSS／401。"""
from __future__ import annotations

import inspect
import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest

import terminal_v2_api as tv2
import theme_concepts as tc
import theme_screener_http as tsh

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "static" / "screener.html"
HTTP_PY = ROOT / "theme_screener_http.py"
PROD = (
    ROOT / "terminal_v2_api.py",
    ROOT / "theme_concepts.py",
    ROOT / "theme_screener_http.py",
    ROOT / "static" / "screener.html",
)


@pytest.fixture
def fake_db(tmp_path, monkeypatch):
    db = tmp_path / "wayne_market.db"
    db.write_bytes(b"")
    tv2.PAYLOAD_CACHE.clear()
    tv2.SCANNER_CACHE.clear()
    tv2._SCAN_STATE["running"].clear()
    tv2._SCAN_STATE["failed"].clear()
    yield str(db)
    tv2.SCANNER_CACHE.clear()
    tv2._SCAN_STATE["running"].clear()
    tv2._SCAN_STATE["failed"].clear()


def test_scanner_get_writes_memory_not_disk(fake_db, monkeypatch):
    gate = threading.Event()
    calls = []
    before = {p.name for p in Path(fake_db).parent.iterdir()}

    def compute(path, day):
        calls.append(day)
        gate.wait(3)
        return {
            "as_of_date": day,
            "candidates": [{"symbol": "2408", "setup_type": "WAVE_2_TO_3", "match_score": 7}],
            "exhaust_warnings": [],
        }

    monkeypatch.setattr(tv2, "SCAN_COMPUTE", compute)
    monkeypatch.setattr(tv2, "_snapshot_rows", lambda path, day: [])
    code, first = tv2.scanner_view("20261218", db_path=fake_db)
    assert code == 200 and first["status"] == "computing"
    gate.set()
    deadline = time.monotonic() + 3
    while tv2._SCAN_STATE["running"] and time.monotonic() < deadline:
        time.sleep(0.02)
    assert calls == ["20261218"]
    after_names = {p.name for p in Path(fake_db).parent.iterdir()}
    assert after_names == before
    shadow = Path(fake_db).parent / "shadow_eval"
    assert not shadow.exists()
    code, ready = tv2.scanner_view("20261218", db_path=fake_db)
    assert code == 200 and ready["status"] == "ready" and ready["source"] == "live_memory"
    ok, cached = tv2.SCANNER_CACHE.peek(("scan", fake_db, "20261218"), tv2.SCANNER_TTL_S)
    assert ok and cached["source"] == "live_memory"
    tv2.scanner_view("20261218", db_path=fake_db)
    assert calls == ["20261218"]
    src = inspect.getsource(tv2._scan_worker) + inspect.getsource(tv2.scanner_view)
    assert "mkdir" not in src
    assert "write_text" not in src
    assert "os.replace" not in src


def test_scanner_optional_precomputed_file_is_read_only(fake_db):
    day = "20261219"
    target = tv2._scanner_file(fake_db, day)
    target.parent.mkdir(parents=True)
    payload = {
        "as_of_date": day,
        "candidates": [{"symbol": "8046", "setup_type": "BREAKOUT_READY", "match_score": 5}],
    }
    target.write_text(json.dumps(payload), encoding="utf-8")
    before = target.read_bytes()
    mtime = target.stat().st_mtime
    code, body = tv2.scanner_view(day, db_path=fake_db)
    assert code == 200 and body["source"] == "precomputed" and body["status"] == "ready"
    assert target.read_bytes() == before
    assert target.stat().st_mtime == mtime


def test_theme_concepts_readonly_skips_writes_and_missing_db(tmp_path):
    missing = tmp_path / "ghost" / "no.db"
    with pytest.raises(sqlite3.OperationalError, match="readonly_missing_db"):
        tc.list_concepts(str(missing), readonly=True)
    assert not missing.exists()
    assert not missing.parent.exists()

    empty = tmp_path / "empty.db"
    empty.write_bytes(b"")
    digest = empty.read_bytes()
    with pytest.raises(sqlite3.Error):
        tc.list_concepts(str(empty), readonly=True)
    with pytest.raises(sqlite3.Error):
        tc.screen_stocks(str(empty), limit=5, readonly=True)
    with pytest.raises(sqlite3.Error):
        tc.run_preset(str(empty), "space_ai", readonly=True)
    assert empty.read_bytes() == digest
    src = inspect.getsource(tc.list_concepts) + inspect.getsource(tc.screen_stocks) + inspect.getsource(tc.run_preset)
    assert "ensure_concept_tags" in src
    assert "if not readonly" in inspect.getsource(tc.list_concepts)
    assert "query_only=ON" in inspect.getsource(tc._query_connect)
    assert "mode=ro" in inspect.getsource(tc._query_connect)


def test_http_readonly_does_not_replace_theme_concepts_and_zero_functiontype():
    blob = HTTP_PY.read_text(encoding="utf-8")
    assert "FunctionType" not in blob
    assert "from types import" not in blob
    before = (tc._connect, tc.ensure_concept_tags, tc.list_concepts, tc.screen_stocks, tc.run_preset)
    fns = tsh._readonly_queries()
    assert before == (tc._connect, tc.ensure_concept_tags, tc.list_concepts, tc.screen_stocks, tc.run_preset)
    assert fns == (tc.list_concepts, tc.screen_stocks, tc.run_preset)
    src = inspect.getsource(tsh.handle_screener_get)
    assert "readonly=True" in src


def test_screener_html_xss_ops_secret_degraded_banner():
    html = HTML.read_text(encoding="utf-8")
    assert "innerHTML" not in html
    assert "onclick=" not in html
    assert "doOverride('${" not in html
    assert "X-Wayne-Ops-Secret" in html
    assert "401" in html and "403" in html
    assert "degradedBanner" in html
    assert "data.degraded" in html
    assert "sessionStorage" in html
    for banned in (
        "TELEGRAM_BOT_TOKEN",
        "FUGLE_API_KEY",
        "WAYNE_OPS_SECRET=",
        "ops-secret-for-test",
    ):
        assert banned not in html
    assert "createElement" in html
    assert "textContent" in html


def test_anti_patch_negative_assertions():
    blob = "\n".join(p.read_text(encoding="utf-8") for p in PROD)
    assert 'mode="floor"' not in blob
    assert "invalidation_separated_by_tick" not in blob
    for src in (
        inspect.getsource(tv2._scan_worker),
        inspect.getsource(tv2.scanner_view),
        inspect.getsource(tc._query_connect),
        inspect.getsource(tsh.handle_screener_get),
    ):
        assert "if symbol ==" not in src
        assert "if sid ==" not in src
    assert "FunctionType" not in blob
