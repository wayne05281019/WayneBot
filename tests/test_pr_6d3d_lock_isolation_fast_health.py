# -*- coding: utf-8 -*-
"""PR 6D-3D：熱力圖／主圖斷鎖隔離、磁碟盤點快取、/health 鎖表 1.5 秒內 200。零寫正式庫。"""
from __future__ import annotations

import importlib
import json
import os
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
PROD_FILES = (
    "sector_flow_ledger.py",
    "disk_guard.py",
    "main.py",
    "terminal_v2_api.py",
)


def _locked_db(tmp_path: Path) -> tuple[str, sqlite3.Connection]:
    path = str(tmp_path / "lock.db")
    writer = sqlite3.connect(path, timeout=30)
    writer.execute("PRAGMA journal_mode=DELETE")
    writer.execute(
        "CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, market TEXT, close REAL, volume REAL)"
    )
    writer.execute("INSERT INTO daily_quotes VALUES ('20261230','2330','TW',100,1)")
    writer.commit()
    writer.execute("BEGIN EXCLUSIVE")
    writer.execute("INSERT INTO daily_quotes VALUES ('20261229','2317','TW',90,1)")
    return path, writer


def _chart_payload():
    bar = {
        "trade_date": "20261230",
        "timestamp": "20261230",
        "ohlc_raw": {"o": 100, "h": 102, "l": 99, "c": 101},
        "ohlc_adj": {"o": 100, "h": 102, "l": 99, "c": 101},
        "volume": 1000.0,
        "vol_reliable": True,
        "vr5": 1.0,
        "naked_k_tag": "",
        "event_flags": [],
    }
    return {
        "meta": {
            "symbol": "2330",
            "name": "台積電",
            "market": "twse",
            "as_of_date": "20261230",
            "latest_daily_date": "20261230",
            "intraday_availability": {
                "60m": "ok",
                "30m": "ok",
                "intraday_vol_reliable": True,
            },
            "market_regime_context": {},
        },
        "verdict": {
            "primary_code": "WAVE_2_TO_3",
            "primary_name_zh": "2轉3",
            "direction": "bull",
            "launch_allowed": True,
            "alternatives": [],
            "elim_rows": [],
            "prev_day_primary": "",
            "mtf_resonance": "aligned",
        },
        "levels": {
            "defense_px": 98.0,
            "invalidation_px": 95.0,
            "confirm_px": 108.0,
            "targets": [],
        },
        "bars_daily": [bar],
        "bars_60m": [bar],
        "bars_30m": [bar],
        "bars_15m": [bar],
    }


def test_heatmap_two_requests_finish_under_exclusive_lock(tmp_path):
    import sector_flow_ledger as sfl

    sfl.clear_heatmap_cache()
    sfl._HEAT_LAST_OK.clear()
    path, writer = _locked_db(tmp_path)
    outs: list = []
    errs: list = []

    def _call():
        try:
            t0 = time.monotonic()
            payload = sfl.build_sector_heatmap_payload(path, as_of="20261230", persist=False)
            outs.append((time.monotonic() - t0, payload))
        except Exception as exc:
            errs.append(exc)

    try:
        threads = [threading.Thread(target=_call) for _ in range(2)]
        t0 = time.monotonic()
        for t in threads:
            t.start()
        for t in threads:
            t.join(2.5)
        elapsed = time.monotonic() - t0
        assert elapsed < 2.5
        assert errs == []
        assert len(outs) == 2
        for took, payload in outs:
            assert took < 2.5
            assert isinstance(payload, dict)
            assert "ok" in payload
            assert "tabs" in payload
            assert "counts" in payload
            assert payload.get("stale") is True or payload.get("source") in (
                "locked_fallback",
                "on_the_fly_ro",
                "table",
            )
    finally:
        writer.execute("ROLLBACK")
        writer.close()


def test_chart_payload_survives_heatmap_lock(tmp_path):
    import terminal_v2_api as tv2

    path, writer = _locked_db(tmp_path)
    try:
        t0 = time.monotonic()
        code, body = tv2.chart_payload_view(
            "2330",
            as_of="20261230",
            db_path=path,
            builder=lambda *_a: _chart_payload(),
        )
        elapsed = time.monotonic() - t0
        assert elapsed < 2.5
        assert code == 200
        assert isinstance(body, dict)
        assert body.get("error") != "payload_failed"
        assert "tf" in body or "presentation" in body or "bars_daily" in body
    finally:
        writer.execute("ROLLBACK")
        writer.close()


def test_health_locked_returns_200_under_1_5s(tmp_path, monkeypatch):
    path, writer = _locked_db(tmp_path)
    monkeypatch.setenv("WAYNE_DB_PATH", path)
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
    except urllib.error.HTTPError as exc:
        pytest.fail(f"/health HTTP {exc.code} under lock")
    finally:
        httpd.shutdown()
        httpd.server_close()
        writer.execute("ROLLBACK")
        writer.close()


def test_disk_health_fields_second_call_hits_cache(tmp_path, monkeypatch):
    import disk_guard as dg

    walks = {"n": 0}
    real_walk = os.walk

    def counted(path, *args, **kwargs):
        walks["n"] += 1
        return real_walk(path, *args, **kwargs)

    monkeypatch.setattr(dg.os, "walk", counted)
    (tmp_path / "a.txt").write_text("x")
    dg.disk_health_fields(data_dir=str(tmp_path), db_path=str(tmp_path / "x.db"))
    n1 = walks["n"]
    dg.disk_health_fields(data_dir=str(tmp_path), db_path=str(tmp_path / "x.db"))
    n2 = walks["n"]
    assert n1 >= 1
    assert n2 == n1


def test_liveness_snapshot_still_uses_cheap_db_check():
    from tests.test_db_integrity import test_liveness_snapshot_uses_cheap_db_check

    test_liveness_snapshot_uses_cheap_db_check()


def test_prod_files_stay_within_4():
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
    assert len(prod) <= 4
    assert set(Path(n).name for n in prod) <= set(PROD_FILES)
    assert not any(
        Path(n).name in {
            "intraday_coverage.py",
            "taifex_ticks.py",
            "chart_payload_v2.py",
            "import_health.py",
        }
        for n in names
    )
    assert PROD_DB.exists()
