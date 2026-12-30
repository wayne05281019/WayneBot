# -*- coding: utf-8 -*-
"""PR 6D-3F：開機不重搶融合租約、殘值日豁免、盤後備份每日一次。零寫正式庫。"""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
NOW_1635 = datetime(2026, 12, 30, 16, 40, tzinfo=ZoneInfo("Asia/Taipei"))
DAY = "20261230"
BACKUP_KEY = "backup-key-6d3f-not-printed"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.exists() else None


def test_demote_keeps_success_when_bars_already_complete(tmp_path, monkeypatch):
    """finished_at 早於 16:30 但官盤已齊：不准拆 success。"""
    from main_runner import MainRunner
    from wayne_db import ensure_core_schema

    db = tmp_path / "fuse.db"
    ensure_core_schema(str(db))
    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO pipeline_runs(run_date, finished_at, status, notes) VALUES (?,?,?,?)",
        (
            "20261104",
            "2026-11-04T01:12:11+08:00",
            "success",
            "increment already-complete cap=20261104 tw=1322 two=896 em=367",
        ),
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr("main_runner.fuse_end_date", lambda *a, **k: "20261104")
    monkeypatch.setattr(
        "import_health.latest_complete_quote_date",
        lambda *a, **k: "20261104",
    )
    runner = MainRunner.__new__(MainRunner)
    runner.db_path = str(db)
    runner.today_str = "20261104"
    now = datetime(2026, 11, 4, 19, 30, tzinfo=ZoneInfo("Asia/Taipei"))
    assert runner.demote_premature_increment_success(now=now) == 0
    st = sqlite3.connect(str(db)).execute(
        "SELECT status FROM pipeline_runs WHERE run_date='20261104'"
    ).fetchone()
    assert st[0] == "success"


def test_skip_if_done_complete_day_does_not_claim_lease(tmp_path, monkeypatch):
    """skip_if_done=True 且官盤＋法人已齊：不准搶 600 秒租約。"""
    from main_runner import MainRunner

    db = tmp_path / "inc.db"
    db.write_text("", encoding="utf-8")
    runner = MainRunner.__new__(MainRunner)
    runner.db_path = str(db)
    runner.today_str = DAY
    runner.fetcher = None
    runner.demote_premature_increment_success = lambda **_k: 0
    runner.already_completed_today = lambda *_a: False
    runner._increment_ok = lambda _h: False
    runner._refresh_official_sidecars = lambda: None
    runner._run_post_fuse_silent_tracks = lambda *_a, **_k: {}
    runner._refresh_screener_market_fields = lambda **_k: None
    runner._ensure_postmarket_downstream = lambda *_a, **_k: {}
    runner._mark_pipeline = lambda *_a, **_k: None
    monkeypatch.setattr("tw_holidays.closed_tw_session", lambda *a, **k: None)
    monkeypatch.setattr("main_runner.fuse_end_date", lambda *a, **k: DAY)
    monkeypatch.setattr(
        "import_health.audit_import",
        lambda *a, **k: {
            "date": DAY,
            "tw": 1320,
            "two": 890,
            "em": 10,
            "chips_nonzero": 1800,
        },
    )

    def _no_claim(*_a, **_k):
        raise AssertionError("已完成日不准搶 600 秒租約")

    runner.try_claim_pipeline = _no_claim
    assert runner.run_increment_job(skip_if_done=True, notify=False) is True

    claims: list[int] = []
    runner.try_claim_pipeline = lambda *a, **k: claims.append(1) or False
    assert runner.run_increment_job(skip_if_done=False, notify=False) is True
    assert claims == [1]


def test_skip_if_done_incomplete_day_still_claims(tmp_path, monkeypatch):
    from main_runner import MainRunner

    db = tmp_path / "inc2.db"
    db.write_text("", encoding="utf-8")
    runner = MainRunner.__new__(MainRunner)
    runner.db_path = str(db)
    runner.today_str = DAY
    runner.fetcher = None
    runner.demote_premature_increment_success = lambda **_k: 0
    runner.already_completed_today = lambda *_a: False
    runner._increment_ok = lambda _h: False
    monkeypatch.setattr("tw_holidays.closed_tw_session", lambda *a, **k: None)
    monkeypatch.setattr("main_runner.fuse_end_date", lambda *a, **k: DAY)
    monkeypatch.setattr("import_health.audit_import", lambda *a, **k: {})
    claims: list[int] = []
    runner.try_claim_pipeline = lambda *a, **k: claims.append(1) or False
    assert runner.run_increment_job(skip_if_done=True, notify=False) is True
    assert claims == [1]


def test_rebake_exempts_verified_residue_dates_on_second_call(tmp_path, monkeypatch):
    import chips
    from chips import rebake_share_as_lot_chip_dates

    db = str(tmp_path / "rebake.db")
    conn = sqlite3.connect(db)
    conn.execute(
        """
        CREATE TABLE daily_quotes(
            date TEXT, stock_id TEXT, volume INTEGER,
            foreign_net INTEGER, trust_net INTEGER, dealer_net INTEGER
        )
        """
    )
    conn.execute(
        "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?)",
        ("20261103", "2724", 8, 0, 0, -382),
    )
    conn.commit()
    conn.close()
    calls: list[str] = []

    def _fake_update(path, day, session=None):
        calls.append(str(day))
        return 42

    monkeypatch.setattr(chips, "update_chips_for_date", _fake_update)
    monkeypatch.setattr(chips.time, "sleep", lambda *_a, **_k: None)
    first = rebake_share_as_lot_chip_dates(db, since_ymd="20261101", sleep_s=0)
    assert calls == ["20261103"]
    assert first["updated_rows"] == 42
    assert first["failed_n"] == 0
    assert first["still_residue_dates"] == 0
    calls.clear()
    second = rebake_share_as_lot_chip_dates(db, since_ymd="20261101", sleep_s=0)
    assert calls == []
    assert second["updated_rows"] == 0
    assert second["dates"] == 0
    assert second["still_residue_dates"] == 0


def test_tick_backup_once_per_day_unless_content_or_date_changes(tmp_path, monkeypatch):
    import db_migrations
    import main_runner as mr

    db = str(tmp_path / "pr6d3f.db")
    con = sqlite3.connect(db)
    db_migrations._m018_personal_ledger_and_tug_eod(con)
    con.execute(
        "INSERT INTO user_entry_snapshots("
        "symbol,avg_cost,shares,entry_date,status,created_at,updated_at"
        ") VALUES (?,?,?,?,?,?,?)",
        ("2330", 100.0, 1000, "2026-12-01", "active", "t", "t1"),
    )
    con.commit()
    con.close()
    monkeypatch.setenv("WAYNE_BACKUP_KEY", BACKUP_KEY)
    monkeypatch.setattr("tw_holidays.closed_tw_session", lambda *a, **k: None)
    mr._PR6D2D_BACKUP_MEMO.clear()
    n = {"backup": 0}
    from personal_backup import backup_personal_ledger as real_backup

    def _count(db_path, dest, now=None):
        n["backup"] += 1
        return real_backup(db_path, dest, now=now)

    monkeypatch.setattr("personal_backup.backup_personal_ledger", _count)
    for _ in range(3):
        out = mr.tick_pr6d2d_jobs(now=NOW_1635, db_path=db)
        assert "backup" in out["ran"]
    assert n["backup"] == 1

    con = sqlite3.connect(db)
    con.execute(
        "UPDATE user_entry_snapshots SET shares=2000, updated_at='t2' WHERE symbol='2330'"
    )
    con.commit()
    con.close()
    out = mr.tick_pr6d2d_jobs(now=NOW_1635, db_path=db)
    assert "backup" in out["ran"]
    assert n["backup"] == 2

    nxt = datetime(2026, 12, 31, 16, 40, tzinfo=ZoneInfo("Asia/Taipei"))
    out = mr.tick_pr6d2d_jobs(now=nxt, db_path=db)
    assert "backup" in out["ran"]
    assert n["backup"] == 3


def test_prod_db_untouched():
    if _INITIAL_PROD_DB_SHA is None:
        assert not PROD_DB.exists()
        return
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
