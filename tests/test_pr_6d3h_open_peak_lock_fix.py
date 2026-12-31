# -*- coding: utf-8 -*-
"""PR 6D-3H：早報寄後側車收斂＋開盤尖峰飆大彙整防互鎖。零寫正式庫。"""
from __future__ import annotations

import hashlib
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
TAIPEI = ZoneInfo("Asia/Taipei")
AS_OF = "20260908"
TODAY = "20260909"
NOW_0700 = datetime(2026, 9, 9, 7, 0, tzinfo=TAIPEI)
NOW_0850 = datetime(2026, 9, 9, 8, 50, tzinfo=TAIPEI)
NOW_0900 = datetime(2026, 9, 9, 9, 0, tzinfo=TAIPEI)
NOW_0915 = datetime(2026, 9, 9, 9, 15, tzinfo=TAIPEI)
ABSORB_WED = datetime(2026, 9, 16, 10, 0, tzinfo=TAIPEI)
ABSORB_PEAK = datetime(2026, 9, 16, 9, 0, tzinfo=TAIPEI)
ABSORB_AFTER = datetime(2026, 9, 16, 9, 10, tzinfo=TAIPEI)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.exists() else None


def _reset_sidecar_memo():
    import main_runner as mr

    mr._OFFICIAL_SIDECAR_ALIGNED_YMD = ""


def _seed_sent_morning(path: str) -> None:
    from pipeline_delivery import record_push_delivery
    from screen_sessions import save_screen_session
    from wayne_db import ensure_core_schema, touch_tg_user

    ensure_core_schema(path)
    touch_tg_user(path, "9001", "偉權")
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT OR REPLACE INTO pipeline_runs VALUES (?,?,?,?)",
        (
            f"screen-{AS_OF}",
            "2026-09-09T06:32:00+08:00",
            "success",
            "morning-winrate",
        ),
    )
    conn.commit()
    conn.close()
    record_push_delivery(
        path,
        f"screen-{AS_OF}",
        kind="morning-winrate",
        n_ok=2,
        delivered_at="2026-09-09T06:32:00+08:00",
    )
    save_screen_session(
        path,
        AS_OF,
        "morning",
        {"leave_zero": [{"stock_id": "2330", "stock_name": "台積電", "close": 1.0}]},
    )


def _make_runner(path: str, monkeypatch, *, now):
    from main_runner import MainRunner

    monkeypatch.setattr("config.taipei_today_str", lambda: TODAY)
    monkeypatch.setattr("config.taipei_now", lambda: now)
    monkeypatch.setattr("main_runner.taipei_now", lambda: now)
    monkeypatch.setattr(
        "trading_calendar.is_tw_open_calendar_day",
        lambda ymd: str(ymd).replace("-", "")[:8] in {TODAY, AS_OF, "20260916"},
    )
    monkeypatch.setattr("tw_holidays.refresh_tw_typhoon_halt", lambda *_a, **_k: {})
    monkeypatch.setattr("tw_holidays.closed_tw_session", lambda **_k: None)
    monkeypatch.setattr(
        "import_health.latest_complete_quote_date", lambda *_a, **_k: AS_OF
    )
    monkeypatch.setattr("config.fuse_end_date", lambda: AS_OF)
    monkeypatch.setattr(
        "main_runner.run_full_screening",
        lambda **_k: {"status": "success", "payload": [{"html": "海選"}], "results": {}},
    )
    monkeypatch.setattr("taiwan_market.sync_futures_daily", lambda *_a, **_k: {})
    monkeypatch.setattr("taiwan_market.sync_futures_inst_oi", lambda *_a, **_k: {})
    monkeypatch.setattr("us_overnight.refresh_us_overnight", lambda *_a, **_k: {})
    monkeypatch.setattr("us_overnight.should_alert_us_drop", lambda *_a, **_k: False)
    monkeypatch.setattr(
        "taiwan_market.format_taiwan_market_brief_html", lambda *_a, **_k: ""
    )
    monkeypatch.setattr(
        "taiwan_market.analyze_taiwan_market", lambda *_a, **_k: {"ok": False}
    )
    runner = MainRunner.__new__(MainRunner)
    runner.db_path = path
    runner.today_str = TODAY
    runner.chat_id = "9001"
    runner.token = ""
    runner.bot = type(
        "B",
        (),
        {"send_screening_report": staticmethod(lambda *a, **k: True)},
    )()
    runner._run_ai_desk = lambda *a, **k: {}
    runner._format_watch_radar_section = lambda uid="": ""
    runner.send_telegram_message = lambda *a, **k: True
    runner._push_morning_winrate = lambda *a, **k: True
    runner._morning_wr_stubbed = True
    runner._official_sidecar_aligned_ymd = ""
    return runner


def test_sent_morning_catchup_sidecars_once_not_every_minute(tmp_path, monkeypatch):
    _reset_sidecar_memo()
    path = str(tmp_path / "sent.db")
    _seed_sent_morning(path)
    runner = _make_runner(path, monkeypatch, now=NOW_0700)
    hits: list[str] = []
    runner._refresh_official_sidecars = lambda: hits.append("sidecar")
    assert runner.run_morning_screen(skip_if_done=True, notify=True) is True
    assert hits == ["sidecar"]
    assert runner.run_morning_screen(skip_if_done=True, notify=True) is True
    assert runner.run_morning_screen(skip_if_done=True, notify=True) is True
    assert hits == ["sidecar"]


def test_open_peak_catchup_does_not_refresh_sidecars(tmp_path, monkeypatch):
    _reset_sidecar_memo()
    path = str(tmp_path / "peak.db")
    _seed_sent_morning(path)
    for clock in (NOW_0850, NOW_0900, NOW_0915):
        _reset_sidecar_memo()
        runner = _make_runner(path, monkeypatch, now=clock)
        runner._official_sidecar_aligned_ymd = ""
        hits: list[str] = []
        runner._refresh_official_sidecars = lambda: hits.append("sidecar")
        assert runner.run_morning_screen(skip_if_done=True, notify=True) is True
        assert hits == []


def test_unsent_or_force_still_refreshes_sidecar(tmp_path, monkeypatch):
    from wayne_db import ensure_core_schema, touch_tg_user

    _reset_sidecar_memo()
    path = str(tmp_path / "unsent.db")
    ensure_core_schema(path)
    touch_tg_user(path, "9001", "偉權")
    runner = _make_runner(path, monkeypatch, now=NOW_0700)
    hits: list[str] = []
    runner._refresh_official_sidecars = lambda: hits.append("sidecar")
    # 尚未寄出：skip_if_done 仍走 06:30 本體首次側車
    assert runner.run_morning_screen(skip_if_done=True, notify=True) is True
    assert hits == ["sidecar"]

    _reset_sidecar_memo()
    path2 = str(tmp_path / "force.db")
    _seed_sent_morning(path2)
    runner2 = _make_runner(path2, monkeypatch, now=NOW_0900)
    hits2: list[str] = []
    runner2._refresh_official_sidecars = lambda: hits2.append("sidecar")
    # 強制重跑不走 skip 節流
    assert runner2.run_morning_screen(skip_if_done=False, notify=True) is True
    assert hits2 == ["sidecar"]


def test_absorb_mutex_skips_second_caller(tmp_path):
    import biaoke_absorb as ba
    from biaoke_absorb import run_absorb
    from biaoke_ingest import maybe_absorb_after_ingest

    db = str(tmp_path / "abs.db")
    ba.ensure_absorb_tables(db)
    assert ba._ABSORB_LOCK.acquire(blocking=False)
    try:
        ingest_got = maybe_absorb_after_ingest(db, {}, now=ABSORB_WED)
        sched_got = run_absorb(db, now=ABSORB_WED, slot="20260916-1000")
        assert ingest_got.get("reason") == "busy"
        assert ingest_got.get("skipped") is True
        assert sched_got.get("reason") == "busy"
        assert sched_got.get("skipped") is True
    finally:
        ba._ABSORB_LOCK.release()
    after = run_absorb(db, now=ABSORB_WED, slot="20260916-1000")
    assert after.get("ok") is True
    assert after.get("reason") != "busy"


def test_open_peak_skips_absorb_then_resumes(tmp_path):
    import biaoke_absorb as ba
    from biaoke_absorb import in_open_peak_absorb_window, run_absorb
    from biaoke_ingest import maybe_absorb_after_ingest

    db = str(tmp_path / "peak-abs.db")
    ba.ensure_absorb_tables(db)
    assert in_open_peak_absorb_window(ABSORB_PEAK) is True
    assert in_open_peak_absorb_window(ABSORB_AFTER) is False
    peak = maybe_absorb_after_ingest(db, {}, now=ABSORB_PEAK)
    assert peak.get("reason") == "open_peak"
    peak2 = run_absorb(db, now=ABSORB_PEAK, slot="20260916-0900")
    assert peak2.get("reason") == "open_peak"
    resumed = run_absorb(db, now=ABSORB_AFTER, slot="20260916-0910")
    assert resumed.get("ok") is True
    assert resumed.get("reason") != "open_peak"
    assert resumed.get("reason") != "busy"


def test_mutex_holds_under_two_threads(tmp_path):
    import biaoke_absorb as ba
    from biaoke_absorb import run_absorb

    db = str(tmp_path / "thr.db")
    ba.ensure_absorb_tables(db)
    entered = threading.Event()
    release = threading.Event()
    results: list[dict] = []

    orig = ba._run_absorb_locked

    def _hold(*a, **k):
        entered.set()
        release.wait(timeout=2)
        return orig(*a, **k)

    ba._run_absorb_locked = _hold  # type: ignore[method-assign]
    try:
        t1 = threading.Thread(
            target=lambda: results.append(
                run_absorb(db, now=ABSORB_WED, slot="20260916-1000")
            )
        )
        t1.start()
        assert entered.wait(timeout=2)
        second = run_absorb(db, now=ABSORB_WED, slot="20260916-1000")
        assert second.get("reason") == "busy"
        release.set()
        t1.join(timeout=2)
        assert results and results[0].get("ok") is True
        assert results[0].get("reason") != "busy"
    finally:
        release.set()
        ba._run_absorb_locked = orig  # type: ignore[method-assign]


def test_prod_db_untouched():
    if _INITIAL_PROD_DB_SHA is None:
        pytest.skip("無本機正式庫")
    assert PROD_DB.exists()
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
