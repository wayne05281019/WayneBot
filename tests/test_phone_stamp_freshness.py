# -*- coding: utf-8 -*-
"""話筒遠窗戳日新鮮度：費半期望日／假盤中不准沿用隔夜舊圖。"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import tempfile
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

from PIL import Image

from biaoke_level_learn import (
    teach_stored_kit_fresh_for_phone,
    verify_teach_stamp_preflight,
    _teach_tip_live_flags_stale,
    _teach_tip_sox_behind_expected,
    _teach_tip_stale_vs_bars,
)
from bot_servers import WayneTelegramBot


TAIPEI = ZoneInfo("Asia/Taipei")


def _tip(
    *,
    tw="20261130",
    sox="20261127",
    tx="20261130",
    tw_c=41120.0,
    sox_c=9186.71,
    tx_c=41334.0,
    tw_live=0,
    sox_live=0,
    tx_live=1,
):
    return {
        "tw_asof": tw,
        "tw_close": tw_c,
        "tw_live": tw_live,
        "sox_asof": sox,
        "sox_close": sox_c,
        "sox_live": sox_live,
        "tx_asof": tx,
        "tx_close": tx_c,
        "tx_live": tx_live,
    }


def test_live_flags_stale_after_night_ends():
    wall = datetime(2026, 12, 1, 8, 40, tzinfo=TAIPEI)
    pack = {"query_at": wall.isoformat()}
    frozen = _tip(tx_live=1)
    assert _teach_tip_live_flags_stale(frozen, pack=pack) is True
    frozen2 = _tip(tx_live=0)
    assert _teach_tip_live_flags_stale(frozen2, pack=pack) is False


def test_sox_behind_expected_on_dec1_morning(monkeypatch):
    wall = datetime(2026, 12, 1, 8, 40, tzinfo=TAIPEI)
    pack = {"query_at": wall.isoformat()}
    monkeypatch.setattr(
        "us_overnight.expected_us_print_session",
        lambda *_a, **_k: "20261130",
    )
    assert _teach_tip_sox_behind_expected(_tip(sox="20261127"), pack=pack) is True
    assert _teach_tip_sox_behind_expected(_tip(sox="20261130"), pack=pack) is False


def test_stale_vs_bars_flags_fake_live_even_without_db():
    wall = datetime(2026, 12, 1, 8, 40, tzinfo=TAIPEI)
    pack = {"query_at": wall.isoformat()}
    assert (
        _teach_tip_stale_vs_bars(_tip(tx_live=1), None, db_path="", pack=pack)
        is True
    )


def test_stored_kit_fresh_rejects_overnight_sox_and_fake_live(monkeypatch):
    wall = datetime(2026, 12, 1, 8, 40, tzinfo=TAIPEI)
    pack = {"query_at": wall.isoformat()}
    monkeypatch.setattr(
        "us_overnight.expected_us_print_session",
        lambda *_a, **_k: "20261130",
    )
    kit = {
        "far_path": "/tmp/x.png",
        "as_of": "20261130",
        "teach_tip": _tip(sox="20261127", tx_live=1),
    }
    out = teach_stored_kit_fresh_for_phone(kit, db_path="", pack=pack)
    assert out["ok"] is False
    assert out["reason"] in {"live_flag_stale", "sox_behind_expected"}


def test_verify_stamp_preflight_sox_behind_expected(monkeypatch):
    wall = datetime(2026, 12, 1, 8, 40, tzinfo=TAIPEI)
    tip = _tip(sox="20261127", sox_c=9186.71, tx_live=0)
    pack = {"teach_tip": tip, "query_at": wall.isoformat()}
    monkeypatch.setattr(
        "biaoke_level_learn._twii_bars_for_teach",
        lambda *_a, **_k: [
            {"date": "20261130", "close": 41120.0, "live_session": 0},
        ],
    )
    monkeypatch.setattr(
        "biaoke_level_learn._load_us_daily",
        lambda *_a, **_k: [
            {"date": "20261127", "close": 9186.71},
        ],
    )
    monkeypatch.setattr(
        "biaoke_level_learn._us_real_close_pair",
        lambda rows, live=None: {
            "close": 9186.71,
            "prev_close": 8774.86,
            "asof": "20261127",
            "n": 1,
        },
    )
    monkeypatch.setattr(
        "biaoke_level_learn._settled_open_ymd_for_tip_gate",
        lambda *_a, **_k: "20261130",
    )
    monkeypatch.setattr(
        "taiwan_market.load_futures_night",
        lambda *_a, **_k: {"date": "20261201", "close": 41200.0},
    )
    monkeypatch.setattr(
        "biaoke_level_learn._tx_night_evening_ymd",
        lambda ymd: "20261130",
    )
    monkeypatch.setattr(
        "trading_calendar.futures_night_date_cap",
        lambda *_a, **_k: "20261201",
    )
    monkeypatch.setattr(
        "us_overnight.expected_us_print_session",
        lambda *_a, **_k: "20261130",
    )
    gate = verify_teach_stamp_preflight("/tmp/fake.db", pack, tip=tip)
    codes = {str((f or {}).get("code") or "") for f in (gate.get("fails") or [])}
    assert "sox_asof_behind_expected" in codes
    assert gate.get("ok") is False


def _bot(td: str) -> WayneTelegramBot:
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot.db_path = os.path.join(td, "m.db")
    con = sqlite3.connect(bot.db_path)
    con.execute("CREATE TABLE biaoke_posts (id TEXT, date TEXT, time TEXT, kind TEXT)")
    con.execute("INSERT INTO biaoke_posts VALUES ('1','2026-11-30','21:46','post')")
    con.commit()
    con.close()
    return bot


def _far_png(td: str) -> str:
    p = os.path.join(td, "far.png")
    Image.frombytes("RGB", (900, 600), os.urandom(900 * 600 * 3)).save(p, "PNG")
    return p


def test_fresh_biaoke_far_kit_rejects_stale_sox_tip(monkeypatch):
    td = tempfile.mkdtemp()
    bot = _bot(td)
    far = _far_png(td)
    now = datetime.now(TAIPEI).strftime("%Y-%m-%dT%H:%M:%S")
    kit = {
        "far_path": far,
        "as_of": "20261130",
        "created_at": now,
        "teach_tip": _tip(sox="20261127", tx_live=1),
    }
    monkeypatch.setattr("biaoke_level_learn.latest_teach_kit", lambda *_a, **_k: kit)
    monkeypatch.setattr(
        "biaoke_level_learn._twii_chart_as_of", lambda *_a, **_k: "20261130"
    )
    monkeypatch.setattr(
        "us_overnight.expected_us_print_session",
        lambda *_a, **_k: "20261130",
    )
    assert bot._fresh_biaoke_far_kit() == {}


def test_biaoke_fallback_skips_stale_stored_kit():
    td = tempfile.mkdtemp()
    bot = _bot(td)
    far = _far_png(td)
    stored = {
        "far_path": far,
        "as_of": "20261130",
        "created_at": "2026-11-30T16:00:00",
        "teach_tip": _tip(sox="20261127", tx_live=1),
    }
    msg = MagicMock()
    msg.reply_photo = AsyncMock()
    msg.reply_text = AsyncMock()
    msg.chat = MagicMock()
    msg.chat.send_action = AsyncMock()

    async def go():
        with patch.object(
            bot, "_start_plain_wait", AsyncMock(return_value=(None, None, None))
        ), patch.object(bot, "_stop_plain_wait", AsyncMock()), patch.object(
            bot, "_biaoke_reply_menu", return_value=None
        ), patch(
            "biaoke_level_learn.latest_teach_kit", return_value=stored
        ), patch(
            "biaoke_level_learn._twii_chart_as_of", return_value="20261130"
        ), patch(
            "biaoke_level_learn.paint_open_day_hypothesis",
            return_value={"ok": False, "error": "timeout"},
        ), patch(
            "biaoke_level_learn._build_live_pack", return_value={}
        ), patch(
            "biaoke_level_learn._wave_now_ladder", return_value={}
        ), patch(
            "us_overnight.expected_us_print_session",
            return_value="20261130",
        ):
            await bot._send_biaoke_teach_charts(msg, "111")

    asyncio.run(go())
    msg.reply_photo.assert_not_awaited()
    txt = msg.reply_text.await_args.args[0]
    assert "大盤遠窗圖這次沒出" in txt
