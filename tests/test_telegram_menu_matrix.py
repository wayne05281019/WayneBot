# -*- coding: utf-8 -*-
"""主選單有字鈕 × 路由與即時回饋（模擬層；真相＝ACTIVE_MENU_LABELS）。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot_servers import (
    ACTIVE_MENU_LABELS,
    MENU_BTN_BIAOKE_FACE,
    MENU_BTN_CARD,
    MENU_BTN_CHONG,
    MENU_BTN_COMBO_SCREEN,
    MENU_BTN_DONGZHU,
    MENU_BTN_FLOW,
    MENU_BTN_LEAVE_ZERO,
    MENU_BTN_MARKET,
    MENU_BTN_PIPELINE,
    MENU_BTN_PRESSURE,
    MENU_BTN_REPORT,
    MENU_BTN_SCREEN,
    MENU_BTN_SLOT,
    MENU_BTN_STREAK,
    MENU_BTN_UNDERVALUE,
    MENU_BTN_WATCH,
    MENU_BTN_WAVE4,
    MENU_BTN_WAVE_STATUS,
    MENU_BTN_WINRATE,
    MENU_ROW1,
    MENU_ROW2,
    MENU_ROW3,
    WayneTelegramBot,
    _is_menu_slot_press,
)

# 有字主鈕 → handler（不含空白格、不含已隱藏幽靈鈕）
ACTIVE_MENU_ROUTES = {
    MENU_BTN_WINRATE: "winrate_cmd",
    MENU_BTN_SCREEN: "screen_cmd",
    "持股": "_send_portfolio",
    MENU_BTN_WATCH: "_send_watch",
    MENU_BTN_BIAOKE_FACE: "_send_biaoke_page",
    MENU_BTN_MARKET: "market_cmd",
    MENU_BTN_FLOW: "flow_cmd",
    MENU_BTN_WAVE_STATUS: "wave_status_cmd",
    MENU_BTN_CHONG: "chong_zone_cmd",
    MENU_BTN_PRESSURE: "pressure_cmd",
    MENU_BTN_UNDERVALUE: "_send_undervalue_view",
    MENU_BTN_STREAK: "streak_cmd",
    MENU_BTN_LEAVE_ZERO: "leave_zero_cmd",
    MENU_BTN_DONGZHU: "dongzhu_cmd",
    MENU_BTN_COMBO_SCREEN: "combo_screen_cmd",
}

HIDDEN_ALIAS_ROUTES = [
    (MENU_BTN_PIPELINE, "pipeline_cmd"),  # 鍵盤隱藏；打字仍認
    (MENU_BTN_CARD, "decision_card_btn"),
    ("決策卡", "decision_card_btn"),
    (MENU_BTN_REPORT, "report_cmd"),
    ("當沖", "daytrade_cmd"),
    ("隔日沖", "overnight_cmd"),
    ("資金", "flow_cmd"),
    ("持倉", "_send_portfolio"),
]

INSTANT_ACK_BUTTONS = {
    MENU_BTN_MARKET: "大盤進行中",
    MENU_BTN_FLOW: "資金輪動進行中",
    MENU_BTN_COMBO_SCREEN: "綜合篩選進行中",
}


def _msg(uid: int, text: str):
    user = SimpleNamespace(id=uid, first_name="u")
    chat = SimpleNamespace(id=99)
    message = MagicMock()
    message.chat_id = 99
    message.chat = chat
    message.from_user = user
    message.text = text
    message.reply_text = AsyncMock(return_value=MagicMock(delete=AsyncMock()))
    message.reply_html = AsyncMock(return_value=MagicMock(delete=AsyncMock()))
    return message


def _update(message):
    return SimpleNamespace(message=message, effective_user=message.from_user)


def _bot(uid: int = 1001):
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot.db_path = ":memory:"
    bot.charts_dir = "data/charts"
    bot._pending = {}
    bot._last_card = {}
    bot._lookup_ctx = {}
    bot._menu_fade_msgs = {}
    bot._lookup_fade_msgs = {}
    bot._screening_msgs = {}
    bot._line_pack_status_msgs = {}
    bot._help_msgs = {}
    bot._lookup_locks = {}
    bot._pending_locks = {}
    bot._screening_running = set()
    bot._menu_fade_gen = {}
    bot._menu_layout_ok = MagicMock(return_value=True)
    bot._touch_user = MagicMock()
    bot._enter_main_menu = AsyncMock()
    bot._transient_status = AsyncMock(return_value=MagicMock())
    bot._delete_message = AsyncMock()
    bot.screener = MagicMock()
    bot.portfolio_engine = MagicMock()
    bot.portfolio_engine.format_holdings_html = MagicMock(return_value="<b>持股</b>")
    handlers = set(ACTIVE_MENU_ROUTES.values()) | {h for _, h in HIDDEN_ALIAS_ROUTES}
    for attr in handlers:
        setattr(bot, attr, AsyncMock())
    return bot


def test_active_menu_labels_match_rows():
    assert ACTIVE_MENU_LABELS == tuple(
        x for x in (MENU_ROW1 + MENU_ROW2 + MENU_ROW3) if x != MENU_BTN_SLOT
    )
    assert set(ACTIVE_MENU_ROUTES) == set(ACTIVE_MENU_LABELS)
    assert MENU_BTN_SLOT not in ACTIVE_MENU_LABELS
    assert MENU_BTN_PIPELINE not in ACTIVE_MENU_LABELS
    assert MENU_BTN_CARD not in ACTIVE_MENU_LABELS
    assert MENU_BTN_REPORT not in ACTIVE_MENU_LABELS


@pytest.mark.parametrize("label,handler", list(ACTIVE_MENU_ROUTES.items()))
def test_active_menu_button_routes_to_handler(label, handler):
    bot = _bot()

    async def run():
        await bot.on_text(_update(_msg(1001, label)), MagicMock())

    asyncio.run(run())
    getattr(bot, handler).assert_awaited_once()


@pytest.mark.parametrize("label,handler", HIDDEN_ALIAS_ROUTES)
def test_hidden_alias_still_routes(label, handler):
    bot = _bot()

    async def run():
        await bot.on_text(_update(_msg(1001, label)), MagicMock())

    asyncio.run(run())
    getattr(bot, handler).assert_awaited_once()


def test_slot_press_is_explicit_noop():
    assert _is_menu_slot_press(MENU_BTN_SLOT) is True
    assert _is_menu_slot_press("\u3000\u3000") is True
    assert _is_menu_slot_press("觀測") is False
    bot = _bot()
    msg = _msg(1001, MENU_BTN_SLOT)

    async def run():
        await bot.on_text(_update(msg), MagicMock())

    asyncio.run(run())
    msg.reply_text.assert_not_awaited()
    msg.reply_html.assert_not_awaited()
    for h in ACTIVE_MENU_ROUTES.values():
        getattr(bot, h).assert_not_awaited()


def test_broad_dead_aliases_do_not_route():
    """過寬「觀測／篩選」不准再當流水線／綜合入口。"""
    bot = _bot()

    async def run():
        await bot.on_text(_update(_msg(1001, "觀測")), MagicMock())
        await bot.on_text(_update(_msg(1001, "篩選")), MagicMock())

    asyncio.run(run())
    bot.pipeline_cmd.assert_not_awaited()
    bot.combo_screen_cmd.assert_not_awaited()


@pytest.mark.parametrize("label,hint", list(INSTANT_ACK_BUTTONS.items()))
def test_instant_ack_before_slow_work(label, hint):
    bot = _bot()
    order = []

    async def _enter(*_a, **_k):
        order.append("enter")
        await asyncio.sleep(0.05)
        return None

    bot._enter_main_menu = AsyncMock(side_effect=_enter)
    calls = []

    async def track_wait(message, *, text_fn):
        order.append("wait")
        calls.append(text_fn(0))
        return MagicMock(), asyncio.Event(), asyncio.create_task(asyncio.sleep(0))

    bot._start_plain_wait = AsyncMock(side_effect=track_wait)
    bot._stop_plain_wait = AsyncMock()
    bot._send_market_page = AsyncMock()
    bot._pin_reply_menu = AsyncMock()
    bot._reply_menu = MagicMock(return_value=None)
    bot.market_cmd = WayneTelegramBot.market_cmd.__get__(bot, WayneTelegramBot)
    bot.flow_cmd = WayneTelegramBot.flow_cmd.__get__(bot, WayneTelegramBot)
    bot.combo_screen_cmd = WayneTelegramBot.combo_screen_cmd.__get__(
        bot, WayneTelegramBot
    )
    bot.wave4_cmd = WayneTelegramBot.wave4_cmd.__get__(bot, WayneTelegramBot)
    with patch("money_flow.format_flow_html", return_value="<b>資金</b>"), patch(
        "money_flow.resolve_flow_as_of", return_value=("20260902", "")
    ), patch("money_flow.recompute_sector_flow", return_value=1), patch(
        "trading_calendar.fuse_end_trading_date", return_value="20260902"
    ), patch("money_flow.sector_flow_ready", return_value=True), patch(
        "pipeline_observe.build_combo_screen",
        return_value={
            "today": "20260902",
            "desk_as_of": "20260902",
            "fuse_as_of": "20260902",
            "layers": [],
            "issues": [],
            "summary": {"layer_n": 0, "bad_n": 0, "issue_n": 0, "ok_n": 0},
            "lists": {
                "winrate": {
                    "as_of": "20260902",
                    "items": [{"sid": "2330", "name": "台積電"}],
                    "buy_ok": True,
                }
            },
            "not_buy_signal": True,
            "combo": True,
        },
    ), patch(
        "pipeline_observe.format_combo_screen_html",
        return_value="<b>綜合篩選</b>",
    ):
        msg = _msg(1001, label)
        msg.reply_photo = AsyncMock(return_value=MagicMock())
        if label == MENU_BTN_MARKET:
            asyncio.run(bot.market_cmd(_update(msg), MagicMock()))
        elif label == MENU_BTN_COMBO_SCREEN:
            asyncio.run(bot.combo_screen_cmd(_update(msg), MagicMock()))
        elif label == MENU_BTN_WAVE4:
            asyncio.run(bot.wave4_cmd(_update(msg), MagicMock()))
        else:
            asyncio.run(bot.flow_cmd(_update(msg), MagicMock()))

    assert calls and hint in calls[0]
    assert "LOADING" in calls[0]
    bot._start_plain_wait.assert_awaited()
    assert order and order[0] == "wait"


def test_chaos_user_pending_buy_then_market():
    bot = _bot(uid=9001)
    bot._pending["99:9001"] = "buy:2330"
    bot.market_cmd = AsyncMock()

    async def run():
        msg = _msg(9002, MENU_BTN_MARKET)
        await bot.on_text(_update(msg), MagicMock())

    asyncio.run(run())
    assert bot._pending.get("99:9001") == "buy:2330"
    bot.market_cmd.assert_awaited_once()


def test_retired_wave4_key_points_to_scenario_forecast():
    """舊鍵盤還留著「次級四浪」：回撤鍵說明＋新版主選單，不進四浪頁也不當股名查。"""
    from bot_servers import MENU_WAVE4_RETIRED_TEXT

    bot = _bot()
    bot.wave4_cmd = AsyncMock()
    msg = _msg(1001, MENU_BTN_WAVE4)
    asyncio.run(bot.on_text(_update(msg), MagicMock()))
    bot.wave4_cmd.assert_not_awaited()
    texts = [c.args[0] for c in msg.reply_text.await_args_list]
    assert MENU_WAVE4_RETIRED_TEXT in texts
    assert "情境預估" in MENU_WAVE4_RETIRED_TEXT
