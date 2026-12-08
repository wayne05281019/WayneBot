"""按鍵流程安全閘：原子鎖／cancel 清 slot／當沖空句／wave4×k:／晚推。"""

from __future__ import annotations

import asyncio
import inspect


def test_send_card_to_uses_wait_for_acquire_not_locked_precheck():
    from bot_servers import WayneTelegramBot

    src = inspect.getsource(WayneTelegramBot._send_card_to)
    assert "wait_for(lock.acquire()" in src
    assert "if lock.locked()" not in src
    assert "上一檔還在出圖" in src
    assert "lock.release()" in src


def test_wave_status_uses_wait_for_acquire_and_generation():
    from bot_servers import WayneTelegramBot

    src = inspect.getsource(WayneTelegramBot.wave_status_cmd)
    assert "wait_for(wave_lock.acquire()" in src
    assert "if wave_lock.locked()" not in src
    assert '_begin_actor_op(actor, "wave_status"' in src
    assert '_actor_op_alive(actor, "wave_status"' in src


def test_cancel_actor_ops_clears_trade_slots():
    from bot_servers import WayneTelegramBot

    src = inspect.getsource(WayneTelegramBot._cancel_actor_ops)
    assert "_ensure_trade_running()" in src
    assert "startswith(prefix)" in src


def test_reply_trade_list_empty_accepts_daytrade_bucket():
    from bot_servers import WayneTelegramBot

    src = inspect.getsource(WayneTelegramBot._reply_trade_list)
    assert '"daytrade"' in src
    assert "今天沒有" in src


def test_k_callback_routes_wave4_ask():
    from bot_servers import WayneTelegramBot

    src = inspect.getsource(WayneTelegramBot._on_callback_bound)
    k_chunk = src[src.index('if data.startswith("k:")') :]
    k_chunk = k_chunk[: k_chunk.index("if data.startswith(\"ys:\")")]
    assert 'pending_k == "wave4:ask"' in k_chunk
    assert "_wave4_send_one" in k_chunk
    assert 'pending_k == "dongzhu"' in k_chunk


def test_late_push_keeps_timeout_expect_but_drops_superseded():
    from bot_servers import WayneTelegramBot

    src = inspect.getsource(WayneTelegramBot._run_manual_screening)
    assert "_screening_late_gen" in src
    assert "已被新海選取代" in src
    late = src[src.index("async def _late_push_payload") :]
    late = late[: late.index("async def _late_deliver_cache_only")]
    assert "expect_ok" in late
    assert "_actor_op_alive(actor, op_kind, gen)" in late


def test_enter_main_menu_always_pins_keyboard():
    from bot_servers import WayneTelegramBot

    src = inspect.getsource(WayneTelegramBot._enter_main_menu)
    assert "_pin_reply_menu" in src


def test_cancel_clears_trade_running_slots():
    from bot_servers import WayneTelegramBot

    async def _run():
        bot = WayneTelegramBot.__new__(WayneTelegramBot)
        bot._pending_locks = {}
        bot._pending = {}
        bot._trade_running = set()
        bot._actor_op_gen = {}
        bot._actor_op_kind = {}
        bot._actor_waits = {}
        bot._actor_bg_tasks = {}
        bot._screening_running = set()
        actor = "1:1"
        bot._trade_running.add(bot._trade_slot_key(actor, "winrate"))
        bot._trade_running.add(bot._trade_slot_key(actor, "leave_zero"))
        bot._trade_running.add(bot._trade_slot_key("2:2", "winrate"))
        await bot._cancel_actor_ops(actor, dismiss=False)
        assert bot._trade_slot_key(actor, "winrate") not in bot._trade_running
        assert bot._trade_slot_key(actor, "leave_zero") not in bot._trade_running
        assert bot._trade_slot_key("2:2", "winrate") in bot._trade_running

    asyncio.run(_run())


def test_lookup_lock_second_press_gets_busy():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from bot_servers import WayneTelegramBot

    async def _run():
        bot = WayneTelegramBot.__new__(WayneTelegramBot)
        bot._lookup_locks = {}
        bot.db_path = ":memory:"
        actor = "9:9"
        lock = asyncio.Lock()
        bot._lookup_locks[actor] = lock
        await lock.acquire()
        try:
            msg = MagicMock()
            msg.chat_id = 9
            msg.from_user = SimpleNamespace(id=9)
            msg.reply_text = AsyncMock()
            bot._actor_key = lambda *a, **k: actor
            bot._uid_from_message = lambda *a, **k: "9"
            await bot._send_card_to(msg, "2330", "9")
            msg.reply_text.assert_awaited()
            assert "上一檔還在出圖" in str(msg.reply_text.await_args.args[0])
        finally:
            lock.release()

    asyncio.run(_run())
