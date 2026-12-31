# -*- coding: utf-8 -*-
"""PR 6D-3L-CLEAN：停用夜間排程／靜默對質洗版／開機更新推播／空轉畫圖，並修早報圖說 HTML。"""
from __future__ import annotations

import hashlib
import inspect
import sqlite3
from datetime import datetime
from html import escape as html_escape
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
TAIPEI = ZoneInfo("Asia/Taipei")
BANNED = (
    'if symbol == "',
    "mode=\"floor\"",
    "invalidation_separated_by_tick",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.exists() else None


def test_main_slots_keep_core_clocks_and_drop_noisy_night():
    import main as main_mod

    slot = inspect.getsource(main_mod.start_daily_scheduler)
    assert '(6, 30, "morning")' in slot
    assert '(16, 30, "fuse")' in slot
    assert '(20, 0, "evening")' in slot
    assert '(21, 0, "winrate")' not in slot
    assert '(3, 0, "dc_sf_silent")' not in slot
    catch = inspect.getsource(main_mod.catch_up_missed_jobs)
    assert "need_winrate = False" in catch
    assert "run_winrate_buypoint" not in catch
    assert "need_dc_sf = False" in catch
    assert "dc_sf_night_tick" not in catch
    web = inspect.getsource(main_mod.run_web)
    assert "push_phone_update_starting" not in web


def test_run_web_and_bot_boot_stay_quiet():
    import bot_servers as bs
    import main as main_mod

    web = inspect.getsource(main_mod.run_web)
    assert "push_phone_update_starting" not in web
    poll = inspect.getsource(bs.WayneTelegramBot.run_polling)
    assert "push_phone_update_starting()" not in poll
    assert "正在更新" not in poll


def test_tick_pr6d2d_no_silent_recon_but_keeps_backup_and_intraday(tmp_path, monkeypatch):
    import main_runner as mr

    db = str(tmp_path / "tick.db")
    sqlite3.connect(db).close()
    monkeypatch.setattr("tw_holidays.closed_tw_session", lambda *a, **k: None)
    monkeypatch.setattr(
        "main_runner.run_silent_reconciliation",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不該發靜默對質")),
    )
    monkeypatch.setattr(
        "main_runner.run_personal_encrypted_backup",
        lambda *a, **k: {"ok": True, "skipped": "stub"},
    )
    monkeypatch.setattr("main_runner._personal_ledger_fingerprint", lambda *_a, **_k: "fp")
    monkeypatch.setattr(
        "main_runner.run_open_session_brief", lambda *a, **k: {"ok": True}
    )
    monkeypatch.setattr(
        "main_runner.run_intraday_guard_alerts", lambda *a, **k: {"ok": True}
    )
    monkeypatch.setattr(
        "main_runner.run_close_roster_brief", lambda *a, **k: {"ok": True}
    )
    mr._PR6D2D_BACKUP_MEMO.clear()

    t1720 = datetime(2026, 12, 30, 17, 20, tzinfo=TAIPEI)
    out1720 = mr.tick_pr6d2d_jobs(now=t1720, db_path=db)
    assert "recon1720" not in (out1720.get("ran") or [])
    assert "backup" in (out1720.get("ran") or [])

    t2100 = datetime(2026, 12, 30, 21, 0, tzinfo=TAIPEI)
    out2100 = mr.tick_pr6d2d_jobs(now=t2100, db_path=db)
    assert "recon2100" not in (out2100.get("ran") or [])

    t1635 = datetime(2026, 12, 30, 16, 35, tzinfo=TAIPEI)
    out1635 = mr.tick_pr6d2d_jobs(now=t1635, db_path=db)
    assert "backup" in (out1635.get("ran") or [])

    t0905 = datetime(2026, 12, 30, 9, 5, tzinfo=TAIPEI)
    out0905 = mr.tick_pr6d2d_jobs(now=t0905, db_path=db)
    assert "open" in (out0905.get("ran") or [])

    t1000 = datetime(2026, 12, 30, 10, 0, tzinfo=TAIPEI)
    out1000 = mr.tick_pr6d2d_jobs(now=t1000, db_path=db)
    assert "intraday" in (out1000.get("ran") or [])

    t1245 = datetime(2026, 12, 30, 12, 45, tzinfo=TAIPEI)
    out1245 = mr.tick_pr6d2d_jobs(now=t1245, db_path=db)
    assert "close" in (out1245.get("ran") or [])


def test_morning_winrate_rescan_leave_zero_when_roster_empty(tmp_path, monkeypatch):
    from main_runner import MainRunner
    from wayne_db import ensure_core_schema

    path = str(tmp_path / "wr-morning.db")
    ensure_core_schema(path)
    runner = MainRunner.__new__(MainRunner)
    runner.db_path = path
    runner.bot = None
    runner.chat_id = "1"
    scanned = []

    monkeypatch.setattr(
        "winrate_buypoint.load_winrate_roster", lambda *_a, **_k: []
    )
    monkeypatch.setattr(
        "winrate_buypoint.scan_winrate_leave_zero",
        lambda *_a, **_k: scanned.append("hit")
        or ("20261230", [{"stock_id": "2330", "stock_name": "台積電"}]),
    )
    monkeypatch.setattr("winrate_buypoint.save_winrate_roster", lambda *_a, **_k: 1)
    monkeypatch.setattr("winrate_buypoint.silent_remember_roster", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "winrate_buypoint.apply_suggest_paint",
        lambda *_a, **_k: [{"stock_id": "2330", "stock_name": "台積電"}],
    )
    monkeypatch.setattr(runner, "_family_chat_ids", lambda: ["1"])
    monkeypatch.setattr(runner, "_broadcast_family", lambda *_a, **_k: True)
    monkeypatch.setattr(runner, "record_whitelist_push", lambda *_a, **_k: None)

    assert runner._push_morning_winrate("20261230") is True
    assert scanned == ["hit"]
    src = inspect.getsource(MainRunner._push_morning_winrate)
    assert "scan_winrate_leave_zero" in src


def test_winrate_caption_keeps_bold_not_raw_tags():
    from portrait_chart_v2 import sanitize_telegram_caption
    import bot_servers as bs

    sid = "8105"
    raw = f"<b>{html_escape(sid)}</b> 名　大量撐壓"
    leaked = sanitize_telegram_caption(raw)
    kept = sanitize_telegram_caption(raw, already_html=True)
    assert "&lt;b&gt;" in leaked or "&lt;b&gt;8105" in leaked
    assert "<b>8105</b>" in kept
    assert "&lt;b&gt;" not in kept
    push = inspect.getsource(bs.WayneTelegramBot.push_winrate_buypoint_page)
    send = inspect.getsource(bs.WayneTelegramBot._send_photo)
    assert "already_html=True" in push
    assert "already_html=already_html" in send
    assert "already_html: bool = False" in send


def test_biaoke_poll_skips_idle_paint_and_dedupes_level_hits(tmp_path, monkeypatch):
    import biaoke_ingest as bi
    from biaoke_desk import ensure_biaoke_posts_table

    painted = []
    monkeypatch.setattr(
        "biaoke_level_learn.maybe_paint_open_day_after_ingest",
        lambda *a, **k: painted.append(a or k) or None,
    )
    assert bi.maybe_paint_after_poll(0, db_path=str(tmp_path / "x.db")) is False
    assert painted == []
    assert bi.maybe_paint_after_poll(2, db_path=str(tmp_path / "x.db")) is True
    assert len(painted) == 1

    poll = inspect.getsource(bi.start_biaoke_poller)
    assert "maybe_paint_after_poll" in poll
    assert "int((stats or {}).get(\"added\") or 0)" in poll

    db = str(tmp_path / "hits.db")
    ensure_biaoke_posts_table(db)
    conn = sqlite3.connect(db)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS index_daily (
            date TEXT, symbol TEXT, open REAL, high REAL, low REAL, close REAL,
            PRIMARY KEY (date, symbol)
        )
        """
    )
    conn.execute(
        "INSERT INTO index_daily(date, symbol, open, high, low, close) "
        "VALUES ('20260930','TWII',46600,46800,46500,46750)"
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, kind, text) "
        "VALUES ('p1','2026-09-28','09:00','post',?)",
        ("台指期觀察：高點能穿刺 46747 才擺脫持續高檔震盪。",),
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(
        "trading_calendar.is_official_daily_bar",
        lambda ymd, now=None: str(ymd).replace("-", "")[:8]
        in ("20260930", "20261001"),
    )
    sent = []
    monkeypatch.setattr("biaoke_alert._send_family", lambda h, **kw: sent.append(h) or 1)
    bi._MARKED_LEVEL_HIT_MEMO.clear()
    now_am = datetime(2026, 10, 1, 8, 53, tzinfo=TAIPEI)
    a = bi.maybe_push_marked_level_hits_once(db, now=now_am)
    assert int(a.get("pushed") or 0) == 1
    assert len(sent) == 1

    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO index_daily(date, symbol, open, high, low, close) "
        "VALUES ('20261001','TWII',46600,46800,46500,46750)"
    )
    conn.commit()
    conn.close()
    now_pm = datetime(2026, 10, 1, 14, 33, tzinfo=TAIPEI)
    bi.maybe_push_marked_level_hits_once(db, now=now_pm)
    assert len(sent) == 1


def test_anti_patch_and_prod_db_untouched():
    files = [
        ROOT / "main.py",
        ROOT / "main_runner.py",
        ROOT / "bot_servers.py",
        ROOT / "biaoke_ingest.py",
    ]
    for path in files:
        src = path.read_text(encoding="utf-8")
        for ban in BANNED:
            assert ban not in src
        assert "if symbol ==" not in src
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
    if _INITIAL_PROD_DB_SHA is None:
        pytest.skip("本機正式庫不存在")
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
