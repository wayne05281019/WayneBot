# -*- coding: utf-8 -*-
"""P35D9：歷史回補休市日不扣預算、盤後下游早退仍補跑、/inventory 整日 0 列缺口。"""
from __future__ import annotations

import inspect
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

import main_runner
from data_fetcher import DataFetcher
from import_health import inventory_payload, list_coverage_issues, list_zero_row_weekday_gaps
from main_runner import MainRunner
from wayne_db import ensure_core_schema

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
DAY = "20261218"
CHANGED = ("main_runner.py", "data_fetcher.py", "import_health.py")
FROZEN = (
    "elliott_wave_engine.py",
    "chart_patterns.py",
    "headless_core.py",
    "single_verdict.py",
    "structure_readout.py",
    "fib_projection_engine.py",
    "chart_payload_v2.py",
    "setup_scanner.py",
    "terminal_v2_api.py",
    "scenario_forecast_chart.py",
)


@pytest.fixture(autouse=True)
def _reset_attempts():
    main_runner._POSTMARKET_ATTEMPTS.clear()
    yield
    main_runner._POSTMARKET_ATTEMPTS.clear()
    if main_runner._POSTMARKET_DOWNSTREAM_LOCK.locked():
        main_runner._POSTMARKET_DOWNSTREAM_LOCK.release()


def _quote(conn, date, sid="2330", market="TW"):
    conn.execute(
        """
        INSERT INTO daily_quotes(
            date, stock_id, stock_name, market, open, high, low, close,
            volume, turnover_k, pct_change, avg_price, foreign_net, trust_net, dealer_net
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (date, sid, "測", market, 10, 10, 10, 10, 1, 10, 0, 10, 0, 0, 0),
    )


def test_holidays_do_not_consume_backfill_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(DataFetcher, "_ensure_database_ready", lambda self: None)
    db = str(tmp_path / "hol.db")
    ensure_core_schema(db)
    called = []

    def fake_update(self, target_date=None, **kw):
        ds = str(target_date)
        called.append(ds)
        if ds >= "20240116":
            conn = sqlite3.connect(db)
            _quote(conn, ds, "2330")
            _quote(conn, ds, "2317")
            conn.commit()
            conn.close()
            return 80
        return 0

    monkeypatch.setattr(DataFetcher, "update_daily_market_data", fake_update)
    fetcher = DataFetcher(db_path=db)
    stats = fetcher.fill_historical_market_days(
        start_date="20240101",
        end_date="20240118",
        max_days=12,
        sleep_s=0,
        min_rows=2,
        skip_chips=True,
    )
    assert datetime(2024, 1, 1).weekday() == 0
    assert "20240106" not in called and "20240107" not in called
    assert "20240113" not in called and "20240114" not in called
    assert stats["filled"] == ["20240116", "20240117", "20240118"]
    assert stats["budget_used"] == 3
    assert stats["budget_used"] <= 12
    assert "20240116" not in stats["skipped"]
    assert stats["stopped"] in ("", "done")


def test_scan_and_empty_caps_stop_without_infinite_loop(tmp_path, monkeypatch):
    monkeypatch.setattr(DataFetcher, "_ensure_database_ready", lambda self: None)
    db = str(tmp_path / "cap.db")
    ensure_core_schema(db)
    called = []
    monkeypatch.setattr(
        DataFetcher,
        "update_daily_market_data",
        lambda self, target_date=None, **kw: called.append(str(target_date)) or 0,
    )
    fetcher = DataFetcher(db_path=db)
    scan = fetcher.fill_historical_market_days(
        start_date="20240101",
        end_date="20240601",
        max_days=12,
        sleep_s=0,
        min_rows=2,
        max_scan_days=10,
        max_empty_fetches=40,
    )
    assert scan["stopped"] == "scan_cap"
    assert scan["scanned"] == 10
    assert scan["filled"] == []
    assert scan["budget_used"] == 0
    assert len(called) <= 10

    empty = fetcher.fill_historical_market_days(
        start_date="20240101",
        end_date="20240601",
        max_days=12,
        sleep_s=0,
        min_rows=2,
        max_scan_days=45,
        max_empty_fetches=3,
    )
    assert empty["stopped"] == "empty_cap"
    weekday_fetches = [d for d in empty["skipped"] if datetime.strptime(d, "%Y%m%d").weekday() < 5]
    assert len(called) - scan["fetched"] == 3
    assert len(weekday_fetches) >= 3
    assert empty["filled"] == []
    assert empty["budget_used"] == 0


def _market_db(path: Path) -> str:
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, market TEXT, volume REAL,"
        " foreign_net REAL, trust_net REAL, dealer_net REAL)"
    )
    con.executemany(
        "INSERT INTO daily_quotes VALUES (?,?,?,100,1,0,0)",
        [(DAY, str(1000 + i), "TW" if i < 900 else "TWO") for i in range(1600)],
    )
    con.execute("CREATE TABLE daily_sector_flow (date TEXT, industry TEXT)")
    con.execute(
        "CREATE TABLE minute_bars (stock_id TEXT, interval TEXT, ts TEXT, o REAL, h REAL,"
        " l REAL, c REAL, v REAL)"
    )
    con.commit()
    con.close()
    return str(path)


@pytest.fixture()
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("WAYNE_SKIP_POLLING", "1")
    monkeypatch.setattr("trading_calendar.fuse_end_trading_date", lambda now=None: DAY)
    db = _market_db(tmp_path / "m.db")
    calls: list = []

    def fake_flow(path, ymd=None, lookback=8, dates=None):
        calls.append(("sector_flow", tuple(dates)))
        con = sqlite3.connect(path)
        con.execute("INSERT INTO daily_sector_flow VALUES (?, 'x')", (dates[0],))
        con.commit()
        con.close()
        return 1

    def fake_persist(self, as_of):
        calls.append(("snapshots", as_of))
        dest = Path(self.db_path).parent / "shadow_eval"
        dest.mkdir(exist_ok=True)
        for name, sid in (("snapshots.jsonl", "2330"), ("scanner_snapshots.jsonl", "3008")):
            (dest / name).write_text(
                json.dumps({"as_of": as_of, "symbol": sid, "is_live": True}) + "\n",
                encoding="utf-8",
            )

    def fake_refresh(path, *, as_of="", symbols=None):
        calls.append(("minutes", as_of))
        from intraday_coverage import _write_last_refresh_at

        stamp = _write_last_refresh_at(path, as_of)
        return {"ok": True, "saved": 1, "as_of": as_of, "last_refresh_at": stamp}

    monkeypatch.setattr("money_flow.recompute_sector_flow", fake_flow)
    monkeypatch.setattr(MainRunner, "_persist_live_eval_snapshots", fake_persist)
    monkeypatch.setattr("intraday_coverage.refresh_coverage_minutes", fake_refresh)
    runner = MainRunner.__new__(MainRunner)
    runner.db_path = db
    runner.today_str = DAY
    runner.fetcher = None
    runner.demote_premature_increment_success = lambda **_k: 0
    runner._refresh_official_sidecars = lambda: None
    runner._run_post_fuse_silent_tracks = lambda *_a, **_k: {}
    runner._refresh_screener_market_fields = lambda **_k: None
    runner._mark_pipeline = lambda *_a, **_k: None
    monkeypatch.setattr("tw_holidays.closed_tw_session", lambda *a, **k: None)
    return runner, db, calls


def test_early_return_and_incomplete_still_run_downstream(rig, monkeypatch):
    runner, db, calls = rig
    runner.already_completed_today = lambda *_a: True
    first = runner.run_increment_job(skip_if_done=True, notify=False)
    assert first is True
    assert [c[0] for c in calls] == ["sector_flow", "snapshots", "minutes"]
    from intraday_coverage import _read_last_refresh_at

    assert _read_last_refresh_at(db)

    calls.clear()
    snap = Path(db).parent / "shadow_eval" / "scanner_snapshots.jsonl"
    before = snap.read_bytes()
    assert runner.run_increment_job(skip_if_done=True, notify=False) is True
    assert calls == []
    assert snap.read_bytes() == before

    src = inspect.getsource(MainRunner.run_increment_job)
    fail_at = src.index('if not em_gate.get("ok") or not listed_ok')
    false_at = src.index("return False", fail_at)
    assert "_ensure_postmarket_downstream" in src[fail_at:false_at]


def test_incomplete_listed_ok_triggers_downstream(rig, monkeypatch):
    runner, db, calls = rig
    runner.already_completed_today = lambda *_: False
    runner._increment_ok = lambda _h: True
    monkeypatch.setattr(
        "import_health.audit_import",
        lambda *a, **k: {"tw": 900, "two": 700, "em": 10, "date": DAY},
    )
    runner.try_claim_pipeline = lambda *a, **k: True
    runner.run_daily_increment = lambda **k: 0
    runner._sync_emerging_required = lambda *a, **k: {"ok": False, "em": 10, "error": "thin"}
    runner._broadcast_family = lambda *_a, **_k: None

    @contextmanager
    def _busy(*_a, **_k):
        yield

    monkeypatch.setattr("busy_window_notice.busy_window", _busy)
    runner._morning_running_lease = _busy
    assert runner.run_increment_job(skip_if_done=False, notify=False) is False
    assert [c[0] for c in calls] == ["sector_flow", "snapshots", "minutes"]


def test_inventory_reports_zero_row_weekday_holes(tmp_path):
    db = str(tmp_path / "inv.db")
    ensure_core_schema(db)
    conn = sqlite3.connect(db)
    for day in ("20240102", "20240105"):
        for i in range(1600):
            _quote(conn, day, sid=str(1000 + i), market="TW" if i < 900 else "TWO")
    conn.commit()
    conn.close()
    thin = list_coverage_issues(db)
    assert not any(x.get("date") in ("20240103", "20240104") for x in thin)
    holes = list_zero_row_weekday_gaps(db)
    dates = [x["date"] for x in holes]
    assert "20240103" in dates and "20240104" in dates
    assert "20240106" not in dates and "20240107" not in dates
    with patch("import_health.db_quick_check_ok", return_value=True):
        inv = inventory_payload(db)
    assert inv["gap_n"] == 0
    assert "gaps" in inv and "quotes" in inv and "today_ok" in inv
    assert inv["zero_row_weekday_gap_n"] >= 2
    sample = {x["date"] for x in inv["zero_row_weekday_gaps"]}
    assert "20240103" in sample and "20240104" in sample
    assert all(x["total"] == 0 for x in inv["zero_row_weekday_gaps"] if x["date"] in ("20240103", "20240104"))


def test_no_symbol_floor_sleep_patches():
    for name in CHANGED:
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "invalidation_separated_by_tick" not in text
        assert 'mode="floor"' not in text
        assert "sleep(15)" not in text and "sleep(15.0)" not in text
        assert not re.search(r"if\s+(sid|symbol|stock_id)\s*==", text)
    src = inspect.getsource(MainRunner._ensure_postmarket_downstream)
    assert "sleep(" not in src
    src_fill = inspect.getsource(DataFetcher.fill_historical_market_days)
    assert "2024/05" not in src_fill and "2025/02" not in src_fill
    assert "budget_used" in src_fill


def test_frozen_core_files_untouched():
    import subprocess

    names = subprocess.check_output(
        ["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"],
        cwd=str(ROOT),
        text=True,
    )
    touched = {n.strip() for n in names.splitlines() if n.strip()}
    assert not (touched & set(FROZEN))
    # 後續 PR 的 HEAD 不是本 PR 檔時，只守凍結清單。
    if touched & set(CHANGED):
        assert touched <= set(CHANGED) | {"tests/test_p35d9_backfill_holiday_postmarket.py"}
