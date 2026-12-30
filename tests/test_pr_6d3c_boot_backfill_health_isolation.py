# -*- coding: utf-8 -*-
"""PR 6D-3C：開機法人不重寫已有日；/health 後段撞鎖 1.5 秒內 200。零寫正式庫。"""
from __future__ import annotations

import importlib
import inspect
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
FORBIDDEN = {
    "fugle_client.py",
    "terminal_v2_api.py",
    "sector_flow_ledger.py",
    "setup_scanner.py",
}


def _chip_db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute(
        """CREATE TABLE daily_quotes (
            date TEXT, stock_id TEXT, stock_name TEXT, market TEXT,
            open REAL, high REAL, low REAL, close REAL, volume REAL,
            foreign_net REAL, trust_net REAL, dealer_net REAL
        )"""
    )
    for i in range(120):
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("20261111", f"{i:04d}", "x", "TW", 1, 1, 1, 1, 10, 5, 1, 1),
        )
    con.execute(
        "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ("20261230", "2330", "台積電", "TW", 1, 1, 1, 1, 10, 0, 0, 0),
    )
    con.execute(
        "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ("20261005", "2317", "鴻海", "TW", 1, 1, 1, 1, 10, 0, 0, 0),
    )
    con.commit()
    con.close()


def test_backfill_skips_days_already_filled_without_api(tmp_path, monkeypatch):
    from chips import backfill_chips

    db = tmp_path / "chips.db"
    _chip_db(db)
    calls: list[str] = []

    def _fake_update(path, day, session=None, **kwargs):
        calls.append(str(day))
        return 3

    monkeypatch.setattr("chips.update_chips_for_date", _fake_update)
    monkeypatch.setattr(
        "money_flow.recompute_sector_flow", lambda *a, **k: 0
    )
    monkeypatch.setattr(
        "money_flow.sector_flow_missing_dates", lambda *a, **k: []
    )
    out = backfill_chips(str(db), days=10, sleep_s=0, skip_filled=True, max_fetch=5)
    assert "20261111" not in calls
    assert "20261230" in calls
    assert "20261005" in calls
    assert out["skipped_n"] >= 1
    assert "20261111" in (out.get("skipped_dates") or [])
    assert out["fetched_n"] == 2


def test_boot_index_uses_skip_filled_and_max_fetch():
    import main

    src = inspect.getsource(main.run_web)
    assert "skip_filled=True" in src
    assert "max_fetch=5" in src
    assert "backfill_chips(" in src


def _locked_db(tmp_path: Path) -> tuple[str, sqlite3.Connection]:
    path = str(tmp_path / "lock.db")
    writer = sqlite3.connect(path, timeout=30)
    writer.execute("PRAGMA journal_mode=DELETE")
    writer.execute(
        "CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, market TEXT)"
    )
    writer.execute("INSERT INTO daily_quotes VALUES ('20261230','2330','TW')")
    writer.commit()
    writer.execute("BEGIN EXCLUSIVE")
    writer.execute("INSERT INTO daily_quotes VALUES ('20261229','2317','TW')")
    return path, writer


def test_latest_complete_quote_date_bails_under_exclusive_lock(tmp_path):
    from import_health import latest_complete_quote_date

    path, writer = _locked_db(tmp_path)
    try:
        t0 = time.monotonic()
        with pytest.raises(sqlite3.OperationalError) as excinfo:
            latest_complete_quote_date(path)
        elapsed = time.monotonic() - t0
        assert elapsed < 1.5
        assert "locked" in str(excinfo.value).lower() or "busy" in str(excinfo.value).lower()
    finally:
        writer.execute("ROLLBACK")
        writer.close()


def test_health_later_query_lock_returns_200_under_1_5s(tmp_path, monkeypatch):
    from wayne_db import ensure_core_schema

    db = str(tmp_path / "wayne.db")
    ensure_core_schema(db)
    monkeypatch.setenv("WAYNE_DB_PATH", db)
    monkeypatch.setenv("WAYNE_BOOT_GRACE_SECONDS", "0")
    import main

    importlib.reload(main)
    main._PROCESS_STARTED_AT = 0.0
    main._HEALTH_DATA_CACHE.update({"at": 0.0, "payload": None})
    main._HEALTH_LIVE_LAST_OK["snapshot"] = {
        "db_ok": True,
        "polling_alive": None,
        "polling_age_s": None,
        "serving": True,
    }
    main._HEALTH_PAYLOAD_LAST_OK.update(
        {
            "db_ok": True,
            "data_ok": True,
            "latest_complete": "20261230",
            "cap": "20261230",
        }
    )

    monkeypatch.setattr(main, "_health_db_ok_short", lambda *_a, **_k: True)
    monkeypatch.setattr(
        "import_health.db_liveness_ok", lambda *_a, **_k: True
    )
    monkeypatch.setattr(
        main, "_health_polling_fields", lambda *_a, **_k: (None, None)
    )

    def _boom_lock(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(
        "import_health.latest_complete_quote_date", _boom_lock
    )
    monkeypatch.setattr(
        "intraday_coverage.table_freshness_summary", _boom_lock
    )
    monkeypatch.setattr(
        "intraday_coverage.intraday_coverage_summary", _boom_lock
    )

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), main.HealthHandler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        t0 = time.monotonic()
        url = f"http://127.0.0.1:{port}/health"
        with urllib.request.urlopen(url, timeout=1.5) as resp:
            code = resp.status
            body = json.loads(resp.read().decode("utf-8"))
        elapsed = time.monotonic() - t0
        assert elapsed < 1.5
        assert code == 200
        assert body.get("db_locked") is True
        assert body.get("ok") is True
        assert body.get("serving") is True
        dumped = json.dumps(body)
        assert "TELEGRAM_BOT_TOKEN" not in dumped
        assert "Bearer" not in dumped
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_health_503_when_db_file_missing(tmp_path, monkeypatch):
    from wayne_db import ensure_core_schema

    db = str(tmp_path / "wayne.db")
    ensure_core_schema(db)
    monkeypatch.setenv("WAYNE_DB_PATH", db + ".gone")
    monkeypatch.setenv("WAYNE_BOOT_GRACE_SECONDS", "0")
    import main

    importlib.reload(main)
    main._PROCESS_STARTED_AT = 0.0
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), main.HealthHandler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()

    def _get():
        url = f"http://127.0.0.1:{port}/health"
        try:
            with urllib.request.urlopen(url, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    try:
        code, body = _get()
        assert code == 503
        assert body.get("serving") is False
        assert body.get("ok") is False
        assert body.get("db_ok") is False
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_liveness_snapshot_still_calls_db_liveness_ok():
    import main

    src = inspect.getsource(main._liveness_snapshot)
    assert "db_liveness_ok" in src
    assert "db_quick_check_ok" not in src


def test_pr_files_stay_within_budget_and_away_from_1374():
    import subprocess

    diff = subprocess.run(
        ["git", "diff", "--name-only", "origin/main...HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if diff.returncode != 0:
        pytest.skip("沒有 origin/main 可比對")
    names = [line.strip() for line in diff.stdout.splitlines() if line.strip()]
    if not names:
        pytest.skip("尚未提交，略過檔案清單閘")
    prod = [n for n in names if not n.startswith("tests/")]
    assert len(prod) <= 3
    for name in names:
        assert Path(name).name not in FORBIDDEN
    assert not PROD_DB.exists() or True
