# -*- coding: utf-8 -*-
"""盤前／盤後自動功能：GHA cron、Render 角色、程式時槽、說明書必須同一套。"""
from __future__ import annotations

import os
import re

from bot_servers import HELP_TOPICS
from config import scheduled_job_kind

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def test_gha_daily_run_owns_morning_and_fuse_only():
    text = _read(".github/workflows/daily_run.yml")
    crons = re.findall(r"cron:\s*'([^']+)'", text)
    assert "30 8 * * 1-5" in crons  # UTC 08:30＝台北 16:30 盤後融合
    assert "45 8 * * 1-5" in crons  # UTC 08:45＝台北 16:45 盤後補跑，不是海選
    assert "30 22 * * 0-4" in crons  # UTC 22:30 日～四＝台北週一～五 06:30
    assert crons.count("30 22 * * 0-4") == 1
    assert not any(c != "30 22 * * 0-4" and " 22 " in f" {c} " for c in crons)
    assert '*22*' not in text
    assert '"$SCHED" = "30 22 * * 0-4"' in text
    assert scheduled_job_kind("30 8 * * 1-5") == "increment"
    assert scheduled_job_kind("45 8 * * 1-5") == "increment"
    assert scheduled_job_kind("30 22 * * 0-4") == "morning_screen"
    assert "increment" in text and "morning_screen" in text
    assert "WAYNE_SCREEN_NOTIFY" in text
    assert "secrets.TELEGRAM_BOT_TOKEN" not in text
    assert "secrets.TG_BOT_TOKEN" not in text
    assert "secrets.TELEGRAM_CHAT_ID" not in text
    assert "secrets.TG_CHAT_ID" not in text
    assert "WAYNE_FAMILY_CHAT_IDS" not in text
    assert "run_midday_review" not in text
    assert "run_evening_screen" not in text
    assert "早上海選只驗基準日齊" in text
    assert "strip_private_user_data" in text
    assert text.count("gh release upload") == 1
    assert text.count("from wayne_db import strip_private_user_data") == 1


def test_gha_health_migrates_zip_before_scheduled_audit():
    """Release zip 會落後 schema；定時巡檢要先套遷移，不能把待辦遷移當永久紅。"""
    text = _read(".github/workflows/automation_health.yml")
    assert "run_migrations" in text
    assert "pending_migrations" in text
    assert "verify_scheduled_audit" in text
    src = _read("automation_health.py")
    assert 'os.getenv("GITHUB_ACTIONS")' in src
    assert "Release zip 不是常駐碟" in src


def test_render_data_role_pushes_morning(monkeypatch):
    import config

    yaml = _read("render.yaml")
    assert "WAYNE_SCHEDULER_ROLE" in yaml
    assert "value: data" in yaml
    monkeypatch.setenv("WAYNE_SCHEDULER_ROLE", "data")
    assert config.scheduler_owns("morning") is True
    assert config.scheduler_may_push("morning") is True
    assert config.scheduler_owns("midday") is False
    assert config.scheduler_may_push("midday") is False
    assert config.scheduler_owns("fuse") is True
    assert config.scheduler_may_push("fuse") is False
    assert config.scheduler_owns("evening") is True
    assert config.scheduler_may_push("evening") is False
    assert config.scheduler_owns("winrate") is True
    assert config.scheduler_may_push("winrate") is True


def test_main_scheduler_slots_match_clocks():
    src = _read("main.py")
    assert '(2, 45, "open_check")' in src
    assert '(3, 0, "dc_sf_silent")' not in src
    assert '(6, 30, "morning")' in src
    assert '(6, 45, "recovery")' in src
    assert '(12, 45, "midday")' not in src
    assert '(16, 30, "fuse")' in src
    assert '(20, 0, "evening")' in src
    assert '(21, 0, "winrate")' not in src
    assert '(5, 10, "typhoon")' in src
    assert '(22, 15, "typhoon")' in src
    absorb = _read("biaoke_absorb.py")
    assert "_AFTER_CLOSE_HMS" not in absorb
    assert "POSTFUSE_SUFFIX" in absorb
    assert "run_absorb_after_fuse" in absorb
    assert "_NIGHT_HM = (1, 0)" in absorb
    header = _read("main_runner.py")[:2800]
    assert "WAYNE_SCREEN_NOTIFY=0 不寄" in header
    assert "Render 常駐 06:30" not in header
    runner = _read("main_runner.py")
    for clock in ("06:30", "16:30", "20:00", "21:00"):
        assert clock in runner or clock in src, clock
    assert "不是海選" in runner
    assert HELP_TOPICS == {}


def test_evening_ai_is_silent_and_uses_official_close():
    src = _read("main_runner.py")
    assert "notify=False" in src
    assert 'session="evening"' in src
    assert "apply_us=False" in src
    assert "apply_us=True, session=\"morning\"" in src or 'session="morning"' in src
