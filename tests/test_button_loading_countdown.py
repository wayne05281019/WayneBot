"""全鍵 LOADING／倒數＋魔法消逝（UX，不改買訊／出圖公式）。"""

from __future__ import annotations

import asyncio
import inspect
import threading
from unittest.mock import AsyncMock, MagicMock

from bot_servers import WayneTelegramBot


def test_wait_bubble_has_loading_and_elapsed():
    txt0 = WayneTelegramBot._wait_bubble("大盤進行中", 0, now="讀指數", fill_sec=20.0)
    txt12 = WayneTelegramBot._wait_bubble("大盤進行中", 12, now="讀指數", fill_sec=20.0)
    txt_over = WayneTelegramBot._wait_bubble("大盤進行中", 25, now="讀指數", fill_sec=20.0)
    assert "LOADING" in txt0
    assert "大盤進行中" in txt0
    assert "□" * 10 in txt0
    assert "已 0 秒" in txt0 or "已 0" in txt0
    assert "約剩" in txt0 and "20 秒" in txt0
    assert "■" in txt12
    assert "已 12 秒" in txt12
    assert "約剩" in txt12 and "8 秒" in txt12
    assert "已超過預估，還在跑" in txt_over
    assert "好了這則會消失" in txt0
    for ch in ("⏳", "🔄", "📊", "🔍"):
        assert ch not in txt0


def test_winrate_paint_keeps_countdown_ticker():
    """勝率出圖階段不准改成無秒數靜態句；要有專用讀秒 ticker。"""
    import inspect

    src = inspect.getsource(WayneTelegramBot._run_winrate_buypoint)
    assert "_paint_tick" in src
    assert "約剩" in inspect.getsource(WayneTelegramBot._wait_bubble) or "約剩" in src
    assert "圖準備中" in src
    assert 'f"勝率買點 {html_escape(sid)} {i + 1}/{n_chunk} 圖準備中"' not in src
    assert 'prog["pause"]' in src
    # 送圖 pause 只准降頻，不准 if not pause 才 edit（會讓讀秒停在 1:50）
    tick_src = src[src.index("async def _paint_tick") : src.index("async def _load_slot")]
    assert "not prog.get(\"pause\")" not in tick_src
    assert "and not prog.get(\"pause\")" not in tick_src
    assert "gap = 2.5 if prog.get(\"pause\")" in tick_src
    assert "_safe_edit_text" in tick_src
    # 長掃後出圖：fill 必須含已耗秒，不准立刻「已超過預估」假逾時
    assert "spent +" in src or "spent + max" in src
    assert "paint_fill = spent" in src
    # 名單重建逾時只包 resolve，不准出圖 TimeoutError 冒充名單逾時
    assert "名單重建逾時只包 resolve" in src
    resolve_chunk = src[src.index("try:") : src.index("if mode == \"filter\"")]
    assert "asyncio.wait_for" in resolve_chunk
    assert "TimeoutError" in resolve_chunk


def test_safe_edit_text_not_modified_is_ok():
    """Telegram『訊息未改』不准當失敗，否則讀秒會以為全程 edit 掛掉。"""

    class _Msg:
        def __init__(self):
            self.n = 0

        async def edit_text(self, *_a, **_k):
            self.n += 1
            raise RuntimeError("Message is not modified")

    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._EDIT_WAIT_TIMEOUT_S = 2.0
    msg = _Msg()

    async def _run():
        return await bot._safe_edit_text(msg, "x")

    assert asyncio.run(_run()) is True
    assert msg.n == 1


def test_magic_dismiss_frames_no_emoji():
    frames = WayneTelegramBot._magic_dismiss_frames()
    assert len(frames) >= 2
    blob = "\n".join(frames)
    assert "魔法收起" in blob or "完成" in blob
    for ch in ("⏳", "🔄", "✨", "🪄"):
        assert ch not in blob


def test_stop_plain_wait_uses_magic_dismiss():
    src = inspect.getsource(WayneTelegramBot._stop_plain_wait)
    assert "_magic_dismiss" in src


def test_menu_slow_paths_start_plain_wait():
    paths = {
        "market_cmd": "大盤進行中",
        "flow_cmd": "資金輪動進行中",
        "portfolio_cmd": "持股進行中",
        "watch_cmd": "觀察進行中",
        "_run_trade_bucket": "進行中",
        "_run_emerging_screening": "興櫃海選進行中",
        "_run_winrate_buypoint": "勝率買點進行中",
        "_run_leave_zero_now": "剛脫離零進行中",
        "_send_dongzhu_page": "洞燭先機進行中",
        "_run_manual_screening": "_screening_progress_text",
        "_send_undervalue_view": "低估名單進行中",
        "_streak_show_days": "連買區進行中",
        "_send_trade_journal": "成交進行中",
    }
    for name, needle in paths.items():
        src = inspect.getsource(getattr(WayneTelegramBot, name))
        if name == "_run_manual_screening":
            assert needle in src
            # 主路徑：LOADING reply 必須早於 cancel／鍵盤 DB／掃描
            load_i = src.index("self._screening_progress_text(0)")
            assert load_i < src.index("await self._begin_actor_op")
            assert load_i < src.index("async with self._screening_gate")
            assert load_i < src.index("await self._dismiss_menu_transients")
            assert load_i < src.index("hub = self._reply_menu")
            assert load_i < src.index("build_and_cache_full_screening")
            assert "load_cached_full_screening" in src
            assert "build_and_cache_full_screening" in src
            assert "screen_cache_ready" in src
            assert "light=True" in src
            assert "deadline_hit" in src or "deadline_box" in src
            assert "screen_timeout_s = 180.0" in src
            timeout_zh = WayneTelegramBot._SCREEN_TIMEOUT_ZH
            assert "超過 3 分鐘" in timeout_zh
            assert "會自動推" in timeout_zh
            assert "不必再按" in timeout_zh
            assert "_speak_screen_timeout" in src
            assert "_speak_timeout_and_late" in src or "_try_cache" in src
            assert load_i < src.index("await self._pin_reply_menu")
            assert "_track_actor_bg(actor, build_task)" not in src
            assert "keep_msg=status" in src
            assert "_speak_screen_timeout" in src
            assert "_safe_edit_text" in inspect.getsource(WayneTelegramBot)
            assert "timeout=2.0" in src or "_safe_edit_text" in src  # edit 不准堵死 ticker
            assert 'phase=str(progress_phase.get("name")' in src or "phase=" in src
            continue
        assert "_start_plain_wait" in src or "_wait_bubble" in src, name
        assert needle in src, name
        if name == "flow_cmd":
            # LOADING 必須先於 enter_main_menu／DB；結束不准沉默。
            assert src.index("_start_plain_wait") < src.index("_enter_main_menu")
            assert src.index("_start_plain_wait") < src.index("_pin_reply_menu")
            assert "to_thread(_build_flow_html)" in src or "_build_flow_html" in src
            assert "目前沒有可顯示的資金輪動" in src
            assert "這次沒送出內容" in src
        if name == "_run_emerging_screening":
            wait_i = src.index("await self._start_plain_wait")
            assert wait_i < src.index("hub = self._reply_menu")


def test_manual_screening_loading_before_screen_work(monkeypatch):
    """按海選：第一則 Telegram 回覆必須是 LOADING，且早於 begin／DB 鍵盤／掃描。"""
    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "screening_engine.screen_cache_ready", lambda *_a, **_k: False
    )
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._pending = {}
    bot._screening_running = set()
    bot._screening_gate = asyncio.Lock()
    bot._screening_global_owner = ""
    bot._actor_op_gen = {}
    bot._actor_op_kind = {}
    bot._actor_waits = {}
    bot._actor_bg_tasks = {}
    bot._dismiss_menu_transients = AsyncMock()
    bot._pin_reply_menu = AsyncMock()
    bot._dismiss_progress_now = AsyncMock()
    bot._magic_dismiss = AsyncMock()
    bot._reply_screening_payload = AsyncMock()
    order: list[str] = []

    async def _slow_begin(actor, kind, **_k):
        order.append("begin")
        await asyncio.sleep(0.05)
        bot._actor_op_gen[str(actor)] = 1
        bot._actor_op_kind[str(actor)] = str(kind)
        return 1

    def _slow_menu(uid="", **_k):
        order.append("reply_menu")
        return None

    bot._begin_actor_op = _slow_begin
    bot._reply_menu = _slow_menu
    bot._actor_key = MagicMock(return_value="u1")
    bot._menu_uid_from_message = MagicMock(return_value="u1")
    bot.screener = MagicMock()
    bot.screener.run_full_screening = MagicMock(
        side_effect=AssertionError("no bare full")
    )
    bot.db_path = "data/wayne_market.db"

    def _build(_db=None):
        order.append("screen")
        return {"as_of": "20261004", "results": {}, "payload": []}

    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "screening_engine.screen_cache_ready", lambda *_a, **_k: False
    )
    monkeypatch.setattr(
        "screening_engine.build_and_cache_full_screening", _build
    )
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()

    async def _reply_text(*args, **kwargs):
        order.append("loading")
        return status

    msg.reply_text = AsyncMock(side_effect=_reply_text)

    async def run():
        await bot._run_manual_screening(msg, "u1")

    asyncio.run(run())
    assert order[0] == "loading"
    first = str(msg.reply_text.await_args_list[0].args[0])
    assert "LOADING" in first
    assert first.strip() not in ("", "·")
    assert order.index("loading") < order.index("begin")
    assert order.index("loading") < order.index("reply_menu")
    assert order.index("loading") < order.index("screen")
    bot._reply_screening_payload.assert_awaited()


def test_manual_screening_loading_before_gate(monkeypatch):
    """空白好幾秒的根因：gate／鎖句若先於 LOADING，話筒會空白。LOADING 必須先出。"""
    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "screening_engine.screen_cache_ready", lambda *_a, **_k: False
    )
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._pending = {}
    bot._screening_running = set()
    bot._screening_global_owner = ""
    bot._actor_op_gen = {}
    bot._actor_op_kind = {}
    bot._actor_waits = {}
    bot._actor_bg_tasks = {}
    bot._dismiss_menu_transients = AsyncMock()
    bot._pin_reply_menu = AsyncMock()
    bot._dismiss_progress_now = AsyncMock()
    bot._magic_dismiss = AsyncMock()
    bot._reply_screening_payload = AsyncMock()
    order: list[str] = []

    class SlowGate:
        async def __aenter__(self):
            order.append("gate")
            await asyncio.sleep(0.04)
            return self

        async def __aexit__(self, *_a):
            return False

    bot._screening_gate = SlowGate()

    async def _begin(actor, kind, **_k):
        order.append("begin")
        bot._actor_op_gen[str(actor)] = 1
        bot._actor_op_kind[str(actor)] = str(kind)
        return 1

    bot._begin_actor_op = _begin
    bot._reply_menu = MagicMock(return_value=None)
    bot._actor_key = MagicMock(return_value="u1")
    bot._menu_uid_from_message = MagicMock(return_value="u1")
    bot.screener = MagicMock()
    bot.screener.run_full_screening = MagicMock(side_effect=AssertionError("no bare full"))
    bot.db_path = "data/wayne_market.db"
    monkeypatch.setattr(
        "screening_engine.build_and_cache_full_screening",
        lambda *_a, **_k: {"as_of": "20261002", "results": {}, "payload": []},
    )
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()

    async def _reply_text(*args, **kwargs):
        order.append("loading")
        return status

    msg.reply_text = AsyncMock(side_effect=_reply_text)

    asyncio.run(bot._run_manual_screening(msg, "u1"))
    assert order[0] == "loading"
    assert order.index("loading") < order.index("gate")
    assert order.index("loading") < order.index("begin")


def test_screen_menu_route_does_not_touch_before_cmd():
    """主選單按海選：不准在 screen_cmd 前 touch DB／cancel（空白好幾秒）。"""
    src = inspect.getsource(WayneTelegramBot._on_text_bound)
    idx = src.find("if text in MENU_BTN_SCREEN_ALIASES")
    assert idx > 0
    nxt = src.find("if text.lower().lstrip(\"/\") in (\"start\"", idx)
    chunk = src[idx:nxt] if nxt > idx else src[idx : idx + 220]
    assert "screen_cmd" in chunk
    assert "_cancel_actor_ops" not in chunk
    assert "_touch_user" not in chunk
    assert src.find("MENU_BTN_SCREEN_ALIASES") < src.find("self._touch_user")


def test_screen_on_text_first_reply_is_loading_not_blank(monkeypatch):
    """on_text 按海選：即使 touch 會卡住，第一則仍必須是 LOADING。"""
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._pending = {}
    bot._screening_running = set()
    bot._screening_gate = asyncio.Lock()
    bot._screening_global_owner = ""
    bot._actor_op_gen = {}
    bot._actor_op_kind = {}
    bot._actor_waits = {}
    bot._actor_bg_tasks = {}
    bot._dismiss_menu_transients = AsyncMock()
    bot._pin_reply_menu = AsyncMock()
    bot._dismiss_progress_now = AsyncMock()
    bot._magic_dismiss = AsyncMock()
    bot._reply_screening_payload = AsyncMock()
    bot._reply_menu = MagicMock(return_value=None)
    bot._actor_key = MagicMock(return_value="u1")
    bot._menu_uid_from_message = MagicMock(return_value="u1")
    bot.db_path = "data/wayne_market.db"
    bot.screener = MagicMock()
    bot.screener.run_full_screening = MagicMock(side_effect=AssertionError("no bare full"))
    order: list[str] = []

    def _touch(*_a, **_k):
        order.append("touch")
        raise AssertionError("海選不准先 touch")

    bot._touch_user = MagicMock(side_effect=_touch)
    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "screening_engine.screen_cache_ready", lambda *_a, **_k: False
    )
    monkeypatch.setattr(
        "screening_engine.build_and_cache_full_screening",
        lambda *_a, **_k: {"as_of": "20261002", "results": {}, "payload": []},
    )
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()

    async def _reply_text(*args, **kwargs):
        order.append("loading")
        return status

    msg.reply_text = AsyncMock(side_effect=_reply_text)
    update = MagicMock()
    update.message = msg
    update.effective_user = MagicMock(id=1001, first_name="u")

    asyncio.run(
        bot._on_text_bound(update, MagicMock(), raw="海選", text="海選", uid="1001")
    )
    assert order and order[0] == "loading"
    assert "LOADING" in str(msg.reply_text.await_args_list[0].args[0])
    bot._touch_user.assert_not_called()


def test_magic_dismiss_edits_then_deletes():
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    msg = MagicMock()
    msg.edit_text = AsyncMock()
    msg.delete = AsyncMock()

    async def run():
        await bot._magic_dismiss(msg)

    asyncio.run(run())
    assert msg.edit_text.await_count >= 2
    msg.delete.assert_awaited()


def test_magic_dismiss_delete_fail_not_blank():
    """delete 失敗時不准留下空白「·」。"""
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    msg = MagicMock()
    msg.edit_text = AsyncMock()
    msg.delete = AsyncMock(side_effect=RuntimeError("gone"))

    async def run():
        await bot._magic_dismiss(msg)

    asyncio.run(run())
    last = msg.edit_text.await_args_list[-1].args[0]
    assert "·" != last.strip()
    assert "等待框已結束" in last


def test_stop_plain_wait_clears_on_success_and_fail():
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._magic_dismiss = AsyncMock()

    async def run_ok():
        stop = asyncio.Event()

        async def _tick():
            stop.set()

        task = asyncio.create_task(_tick())
        await bot._stop_plain_wait(MagicMock(), stop, task)
        bot._magic_dismiss.assert_awaited()

    async def run_none():
        bot._magic_dismiss.reset_mock()
        await bot._stop_plain_wait(None, None, None)
        bot._magic_dismiss.assert_awaited_once_with(None)

    asyncio.run(run_ok())
    asyncio.run(run_none())


def test_manual_screening_fail_sends_error_not_blank(monkeypatch):
    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "screening_engine.screen_cache_ready", lambda *_a, **_k: False
    )
    monkeypatch.setattr(
        "screening_engine.build_and_cache_full_screening",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._pending = {}
    bot._screening_running = set()
    bot._screening_gate = asyncio.Lock()
    bot._screening_global_owner = ""
    bot._actor_op_gen = {}
    bot._actor_op_kind = {}
    bot._actor_waits = {}
    bot._actor_bg_tasks = {}
    bot._dismiss_menu_transients = AsyncMock()
    bot._pin_reply_menu = AsyncMock()
    bot._dismiss_progress_now = AsyncMock()
    bot._magic_dismiss = AsyncMock()
    bot._reply_menu = MagicMock(return_value=None)
    bot._actor_key = MagicMock(return_value="u1")
    bot._menu_uid_from_message = MagicMock(return_value="u1")
    bot.screener = MagicMock()
    bot.screener.run_full_screening = MagicMock(side_effect=AssertionError("no bare full"))
    bot.db_path = "data/wayne_market.db"
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()
    status.delete = AsyncMock()
    msg.reply_text = AsyncMock(return_value=status)

    async def run():
        await bot._run_manual_screening(msg, "u1")

    asyncio.run(run())
    texts = [c.args[0] for c in msg.reply_text.await_args_list if c.args]
    assert any("暫時沒跑完" in str(t) or "LOADING" in str(t) for t in texts)
    assert any("暫時沒跑完" in str(t) for t in texts)
    bot._dismiss_progress_now.assert_awaited()
    assert "u1" not in bot._screening_running
    assert bot._screening_global_owner == ""


def test_manual_screening_prefers_cache(monkeypatch):
    """有當日快照時不准打 run_full_screening。"""
    cached = {
        "status": "success",
        "as_of": "20261002",
        "date": "20261002",
        "results": {"leave_zero": [{"stock_id": "2330", "stock_name": "台積電", "close": 100}]},
        "from_cache": True,
        "message": "cache",
    }
    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening", lambda *_a, **_k: cached
    )
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._pending = {}
    bot._screening_running = set()
    bot._screening_gate = asyncio.Lock()
    bot._screening_global_owner = ""
    bot._actor_op_gen = {}
    bot._actor_op_kind = {}
    bot._actor_waits = {}
    bot._actor_bg_tasks = {}
    bot._dismiss_menu_transients = AsyncMock()
    bot._pin_reply_menu = AsyncMock()
    bot._dismiss_progress_now = AsyncMock()
    bot._magic_dismiss = AsyncMock()
    bot._reply_screening_payload = AsyncMock()
    bot._reply_menu = MagicMock(return_value=None)
    bot._actor_key = MagicMock(return_value="u1")
    bot._menu_uid_from_message = MagicMock(return_value="u1")
    bot.screener = MagicMock()
    bot.screener.run_full_screening = MagicMock(side_effect=AssertionError("no full scan"))
    bot.db_path = "data/wayne_market.db"
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()
    msg.reply_text = AsyncMock(return_value=status)

    async def run():
        await bot._run_manual_screening(msg, "u1")

    asyncio.run(run())
    bot.screener.run_full_screening.assert_not_called()
    bot._reply_screening_payload.assert_awaited()
    sent = bot._reply_screening_payload.await_args.args[1]
    assert sent.get("from_cache") is True
    assert sent.get("as_of") == "20261002"


def test_flow_cmd_loading_first_and_never_silent():
    """資金輪動：LOADING 先於重活；空／逾時／送失敗都有中文句。"""
    from unittest.mock import patch

    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot.db_path = ":memory:"
    bot._pending = {}
    bot._keyboard = MagicMock(return_value=None)
    order: list[str] = []

    async def track_wait(message, *, text_fn):
        order.append("wait")
        assert "LOADING" in text_fn(0)
        assert "資金輪動進行中" in text_fn(0)
        return MagicMock(), asyncio.Event(), asyncio.create_task(asyncio.sleep(0))

    async def track_enter(*_a, **_k):
        order.append("enter")
        return "u1"

    bot._start_plain_wait = AsyncMock(side_effect=track_wait)
    bot._stop_plain_wait = AsyncMock()
    bot._enter_main_menu = AsyncMock(side_effect=track_enter)
    msg = MagicMock()
    msg.reply_html = AsyncMock()
    msg.reply_text = AsyncMock()
    update = MagicMock()
    update.message = msg
    update.effective_user = MagicMock(id=1001)

    with patch("money_flow.format_flow_html", return_value="<b>資金</b>"), patch(
        "money_flow.resolve_flow_as_of", return_value=("20261002", "")
    ), patch("money_flow.sector_flow_ready", return_value=True):
        asyncio.run(WayneTelegramBot.flow_cmd(bot, update, MagicMock()))
    assert order[:2] == ["wait", "enter"]
    msg.reply_html.assert_awaited()
    bot._stop_plain_wait.assert_awaited()

    # 空字串 → 清楚無資料說明（不准沉默）
    msg.reply_html.reset_mock()
    msg.reply_text.reset_mock()
    order.clear()
    with patch("money_flow.format_flow_html", return_value=""), patch(
        "money_flow.resolve_flow_as_of", return_value=("", None)
    ), patch("money_flow.sector_flow_ready", return_value=False):
        asyncio.run(WayneTelegramBot.flow_cmd(bot, update, MagicMock()))
    html_blob = " ".join(str(c.args[0]) for c in msg.reply_html.await_args_list if c.args)
    text_blob = " ".join(str(c.args[0]) for c in msg.reply_text.await_args_list if c.args)
    assert "沒有可顯示的資金輪動" in html_blob or "沒有可顯示的資金輪動" in text_blob

    # 逾時 → 中文提示
    msg.reply_html.reset_mock()
    msg.reply_text.reset_mock()

    def _slow(*_a, **_k):
        import time as _t

        _t.sleep(0.2)
        return "<b>慢</b>"

    with patch("bot_servers._FLOW_HTML_TIMEOUT", 0.05), patch(
        "money_flow.format_flow_html", side_effect=_slow
    ), patch("money_flow.resolve_flow_as_of", return_value=("20261002", "")), patch(
        "money_flow.sector_flow_ready", return_value=True
    ), patch("trading_calendar.is_tw_equity_session", return_value=False):
        asyncio.run(WayneTelegramBot.flow_cmd(bot, update, MagicMock()))
    assert any(
        "載入逾時" in str(c.args[0]) for c in msg.reply_text.await_args_list if c.args
    )


def test_flow_menu_route_does_not_cancel_before_cmd():
    """主選單按資金輪動：不准在 flow_cmd 前 cancel（會拖掉立刻 LOADING）。"""
    src = inspect.getsource(WayneTelegramBot._on_text_bound)
    idx = src.find("MENU_BTN_FLOW_ALIASES")
    assert idx > 0
    chunk = src[idx : idx + 280]
    assert "flow_cmd" in chunk
    assert "_cancel_actor_ops" not in chunk
    # 第一則 LOADING：資金輪動必須早於 touch DB。
    assert src.find("MENU_BTN_FLOW_ALIASES") < src.find("self._touch_user")


def test_flow_first_telegram_reply_is_loading_not_busy():
    """按資金輪動：第一則氣泡必須是 LOADING，不准先出鎖／忙線句。"""
    from unittest.mock import patch

    from bot_servers import PHONE_BUSY, WayneTelegramBot

    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot.db_path = ":memory:"
    bot._pending = {}
    bot._keyboard = MagicMock(return_value=None)
    bot._actor_op_gen = {}
    bot._actor_op_kind = {}
    bot._actor_waits = {}
    bot._magic_dismiss = AsyncMock()
    order: list[str] = []

    msg = MagicMock()

    async def reply_text(text, **_k):
        order.append(str(text))
        out = MagicMock()
        out.edit_text = AsyncMock()
        out.delete = AsyncMock()
        return out

    async def reply_html(text, **_k):
        order.append(str(text))
        return MagicMock()

    msg.reply_text = AsyncMock(side_effect=reply_text)
    msg.reply_html = AsyncMock(side_effect=reply_html)
    update = MagicMock()
    update.message = msg
    update.effective_user = MagicMock(id=1001, first_name="u")

    async def slow_touch(*_a, **_k):
        order.append("touch")

    async def slow_enter(*_a, **_k):
        order.append("enter")
        await asyncio.sleep(0.02)
        return "u1"

    bot._touch_user = MagicMock(side_effect=lambda *_a, **_k: order.append("touch"))
    bot._enter_main_menu = AsyncMock(side_effect=slow_enter)
    bot._start_plain_wait = WayneTelegramBot._start_plain_wait.__get__(bot, WayneTelegramBot)
    bot._stop_plain_wait = WayneTelegramBot._stop_plain_wait.__get__(bot, WayneTelegramBot)

    with patch("money_flow.format_flow_html", return_value="<b>資金</b>"), patch(
        "money_flow.resolve_flow_as_of", return_value=("20261002", "")
    ), patch("money_flow.sector_flow_ready", return_value=True):
        asyncio.run(WayneTelegramBot.flow_cmd(bot, update, MagicMock()))

    assert order, "沒有任何回覆"
    assert "LOADING" in order[0]
    assert "資金輪動進行中" in order[0]
    assert "已 0 秒" in order[0] or "已 0" in order[0]
    busy_at = next((i for i, t in enumerate(order) if "暫時沒跑完" in t), None)
    load_at = next(i for i, t in enumerate(order) if "LOADING" in t)
    assert busy_at is None or load_at < busy_at
    assert order.index("touch") > load_at
    assert order.index("enter") > load_at
    _ = PHONE_BUSY


def test_skip_handler_busy_ack_for_menu_and_flow():
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    menu = MagicMock()
    menu.text = "/menu"
    flow = MagicMock()
    flow.text = "資金輪動"
    timed = type("TimedOut", (Exception,), {})()
    assert bot._skip_handler_busy_ack(
        MagicMock(effective_message=menu), timed
    )
    assert bot._skip_handler_busy_ack(
        MagicMock(effective_message=flow), RuntimeError("boom")
    )
    other = MagicMock()
    other.text = "2330"
    assert not bot._skip_handler_busy_ack(
        MagicMock(effective_message=other), RuntimeError("boom")
    )


def test_plain_wait_elapsed_starts_after_send():
    src = inspect.getsource(WayneTelegramBot._start_plain_wait)
    send_i = src.index("await message.reply_text")
    t0_i = src.rfind("t0 = time.monotonic()")
    assert send_i < t0_i


def test_biaoke_entry_has_loading_and_fail_text():
    """空白進飆大必須有 LOADING；失敗要有錯誤句。"""
    src = inspect.getsource(WayneTelegramBot._send_biaoke_page)
    assert "_start_plain_wait" in src
    assert "PHONE_BUSY" in src
    assert "_begin_actor_op" in src
    assert "current=\"chart\" if q else \"reply\"" in src or 'current="chart" if q else "reply"' in src
    wait_i = src.index("wait_h = await self._start_plain_wait")
    assert wait_i < src.index("self._invalidate_menu_layout")
    assert src.index("await self._begin_actor_op") < wait_i

    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._pending = {}
    bot._biaoke_hist = {}
    bot._actor_op_gen = {}
    bot._actor_op_kind = {}
    bot._actor_waits = {}
    bot._screening_running = set()
    bot._magic_dismiss = AsyncMock()
    bot._enter_biaoke_chat = MagicMock()
    bot._invalidate_menu_layout = MagicMock()
    bot._actor_key = MagicMock(return_value="u1")
    bot._uid_from_message = MagicMock(return_value="u1")
    bot._biaoke_reply_menu = MagicMock(return_value=None)
    bot._biaoke_hub_markup = MagicMock(return_value=None)
    bot._show_biaoke_leave_key = AsyncMock()
    bot._stop_plain_wait = AsyncMock()
    bot._start_plain_wait = AsyncMock(return_value=(MagicMock(), asyncio.Event(), None))
    bot.db_path = "data/wayne_market.db"
    msg = MagicMock()
    msg.reply_text = AsyncMock()
    msg.reply_html = AsyncMock(side_effect=RuntimeError("tg down"))

    async def run():
        await bot._send_biaoke_page(msg, ask="", uid="u1")

    asyncio.run(run())
    bot._start_plain_wait.assert_awaited()
    assert msg.reply_text.await_count >= 1
    assert any(
        "暫時沒跑完" in str(c.args[0]) for c in msg.reply_text.await_args_list if c.args
    )


def test_biaoke_advice_chart_btn_label_includes_theme():
    """按檔鈕文案要有 (主題)；無主題時仍只顯示代號股名。"""
    lab = WayneTelegramBot._biaoke_advice_chart_btn_label(
        {"sid": "3443", "name": "創意", "theme": "ASIC"}
    )
    assert lab == "3443 創意 (ASIC)"
    assert "(" in lab and ")" in lab
    lab2 = WayneTelegramBot._biaoke_advice_chart_btn_label(
        {"sid": "3081", "name": "聯亞", "theme": "InP"}
    )
    assert lab2 == "3081 聯亞 (InP)"
    bare = WayneTelegramBot._biaoke_advice_chart_btn_label(
        {"sid": "2330", "name": "台積電", "theme": ""}
    )
    assert bare == "2330 台積電"
    assert "(" not in bare


def test_biaoke_advice_charts_ondemand_no_auto_flood(monkeypatch, tmp_path):
    """多檔：只送名單＋按檔鈕，不准自動 reply_photo 洗版。"""
    from pathlib import Path

    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot.db_path = str(tmp_path / "x.db")
    bot.charts_dir = str(tmp_path / "charts")
    Path(bot.charts_dir).mkdir(parents=True, exist_ok=True)
    bot._actor_op_gen = {"u1": 1}
    bot._actor_op_kind = {"u1": "biaoke"}
    bot._actor_waits = {}
    bot._actor_bg_tasks = {}
    bot._biaoke_advice_sess = {}
    bot._actor_key = MagicMock(return_value="u1")
    bot._biaoke_reply_menu = MagicMock(return_value=None)
    bot._track_actor_bg = MagicMock()
    bot._start_plain_wait = AsyncMock()
    bot._stop_plain_wait = AsyncMock()

    targets = [
        {
            "sid": "3081",
            "name": "聯亞",
            "do": "可接",
            "how": "剛脫離零",
            "evidence": "近5日+1%",
            "basis": "雙箭頭",
            "theme": "InP",
        },
        {
            "sid": "3443",
            "name": "創意",
            "do": "等回測再接",
            "how": "等回測",
            "evidence": "官方柱",
            "basis": "雙箭頭",
            "theme": "ASIC",
        },
    ]

    def _targets(*_a, **_k):
        return list(targets)

    monkeypatch.setattr("biaoke_advisor.advice_chart_targets", _targets)

    # 預渲改成立刻結束的 coroutine，避免測試掛背景
    async def _no_prewarm(*_a, **_k):
        return None

    bot._prewarm_biaoke_advice_charts = _no_prewarm
    msg = MagicMock()
    msg.reply_text = AsyncMock()
    msg.reply_html = AsyncMock()
    msg.reply_photo = AsyncMock()
    msg.chat = MagicMock()
    msg.chat.send_action = AsyncMock()

    async def run():
        await bot._send_biaoke_advice_charts(
            msg,
            "u1",
            ask="",
            actor="u1",
            kind="biaoke",
            gen=1,
            spoken_html="quote/3081.TWO quote/3443.TW",
        )

    asyncio.run(run())
    # 多檔：不准自動出圖／LOADING 洗版
    bot._start_plain_wait.assert_not_awaited()
    msg.reply_photo.assert_not_awaited()
    msg.reply_html.assert_awaited()
    html = str(msg.reply_html.await_args.args[0])
    assert "按檔才出" in html
    assert "3081" in html and "3443" in html
    assert "(InP)" in html and "(ASIC)" in html
    kb = msg.reply_html.await_args.kwargs.get("reply_markup")
    datas = [b.callback_data for r in kb.inline_keyboard for b in r]
    labels = [b.text for r in kb.inline_keyboard for b in r]
    assert datas == ["bkac:3081", "bkac:3443"]
    assert "3081 聯亞 (InP)" in labels
    assert "3443 創意 (ASIC)" in labels
    assert all("(" in lab and ")" in lab for lab in labels)
    assert "u1" in bot._biaoke_advice_sess
    assert set(bot._biaoke_advice_sess["u1"]["targets"]) == {"3081", "3443"}


def test_biaoke_advice_chart_callback_sends_one(monkeypatch, tmp_path):
    """按一檔只送那一檔；LOADING 可走；略過要講原因。"""
    from pathlib import Path
    from types import SimpleNamespace

    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot.db_path = str(tmp_path / "x.db")
    bot.charts_dir = str(tmp_path / "charts")
    Path(bot.charts_dir).mkdir(parents=True, exist_ok=True)
    bot._biaoke_advice_sess = {
        "u1": {
            "asof": WayneTelegramBot._biaoke_advice_asof(),
            "ask": "",
            "uid": "u1",
            "targets": {
                "3081": {
                    "sid": "3081",
                    "name": "聯亞",
                    "do": "可接",
                    "how": "剛脫離零",
                    "evidence": "近5日+1%",
                    "basis": "雙箭頭",
                },
                "2330": {
                    "sid": "2330",
                    "name": "台積電",
                    "do": "等",
                    "how": "等",
                    "evidence": "柱",
                    "basis": "雙箭頭",
                },
            },
            "order": ["3081", "2330"],
            "warm": {},
        }
    }
    bot._actor_key = MagicMock(return_value="u1")
    bot._biaoke_reply_menu = MagicMock(return_value=None)
    bot._enter_biaoke_chat = MagicMock()
    bot._png_looks_ok = MagicMock(return_value=False)
    status = MagicMock()
    status.edit_text = AsyncMock()
    first_bubble = {"txt": ""}

    async def _start_wait(message, *, text_fn, actor="", kind="", gen=0):
        first_bubble["txt"] = text_fn(0)
        return (status, asyncio.Event(), None)

    bot._start_plain_wait = AsyncMock(side_effect=_start_wait)
    bot._stop_plain_wait = AsyncMock()

    async def _render(_uid, target):
        return "", "圖檔不合格或官方柱不足"

    bot._render_biaoke_advice_chart = AsyncMock(side_effect=_render)
    msg = MagicMock()
    msg.reply_text = AsyncMock()
    msg.reply_photo = AsyncMock()
    msg.chat = MagicMock()
    msg.chat.send_action = AsyncMock()
    q = SimpleNamespace(
        data="bkac:3081",
        from_user=SimpleNamespace(id=1),
        message=msg,
        answer=AsyncMock(),
    )

    async def run():
        await bot._on_callback_bound(None, None, q, "u1")

    asyncio.run(run())
    q.answer.assert_awaited()
    bot._render_biaoke_advice_chart.assert_awaited_once()
    assert bot._render_biaoke_advice_chart.await_args.args[1]["sid"] == "3081"
    assert "出圖中 0/1" in first_bubble["txt"]
    assert "LOADING" in first_bubble["txt"]
    skip_texts = [str(c.args[0]) for c in msg.reply_text.await_args_list if c.args]
    assert any("3081" in t and "結構圖略過" in t for t in skip_texts)
    assert not any("2330" in t for t in skip_texts)
    msg.reply_photo.assert_not_awaited()
    bot._stop_plain_wait.assert_awaited()


def test_biaoke_advice_sess_isolated_two_users(tmp_path):
    """偉權／哥哥各自名單；一人按檔不准摸另一人會話。"""
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._biaoke_advice_sess = {}
    a = [
        {"sid": "3081", "name": "聯亞", "do": "可接", "how": "", "evidence": "", "basis": ""},
        {"sid": "2330", "name": "台積電", "do": "等", "how": "", "evidence": "", "basis": ""},
    ]
    b = [
        {"sid": "1513", "name": "中一", "do": "可接", "how": "", "evidence": "", "basis": ""},
    ]
    bot._store_biaoke_advice_sess("chat:wei", a, ask="光通訊", uid="wei")
    bot._store_biaoke_advice_sess("chat:bro", b, ask="軍工", uid="bro")
    assert set(bot._biaoke_advice_sess["chat:wei"]["targets"]) == {"3081", "2330"}
    assert set(bot._biaoke_advice_sess["chat:bro"]["targets"]) == {"1513"}
    bot._clear_actor_menu_state("chat:wei")
    assert "chat:wei" not in bot._biaoke_advice_sess
    assert "chat:bro" in bot._biaoke_advice_sess


def test_start_and_back_clear_only_that_actor_pending():
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._pending = {"a": "biaoke:chat", "b": "dongzhu"}
    bot._biaoke_hist = {"a": [{"ask": "x"}], "b": [{"ask": "y"}]}
    bot._clear_actor_menu_state("a")
    assert "a" not in bot._pending
    assert "b" in bot._pending
    assert "a" not in bot._biaoke_hist
    assert "b" in bot._biaoke_hist


def test_preboot_replay_detected():
    from datetime import datetime, timezone

    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._boot_wall = 1_700_000_100.0
    msg = MagicMock()
    msg.date = datetime.fromtimestamp(1_700_000_000.0, tz=timezone.utc)
    assert bot._message_is_preboot_replay(msg) is True
    msg.date = datetime.fromtimestamp(1_700_000_200.0, tz=timezone.utc)
    assert bot._message_is_preboot_replay(msg) is False


def test_generation_cancels_stale_screen_delivery(monkeypatch):
    """換鍵 bump generation 後，海選過期結果不准送。"""
    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "screening_engine.screen_cache_ready", lambda *_a, **_k: False
    )
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._pending = {}
    bot._screening_running = set()
    bot._screening_gate = asyncio.Lock()
    bot._screening_global_owner = ""
    bot._actor_op_gen = {}
    bot._actor_op_kind = {}
    bot._actor_waits = {}
    bot._actor_bg_tasks = {}
    bot._dismiss_menu_transients = AsyncMock()
    bot._pin_reply_menu = AsyncMock()
    bot._dismiss_progress_now = AsyncMock()
    bot._magic_dismiss = AsyncMock()
    bot._reply_screening_payload = AsyncMock()
    bot._reply_menu = MagicMock(return_value=None)
    bot._actor_key = MagicMock(return_value="u1")
    bot._menu_uid_from_message = MagicMock(return_value="u1")

    started = asyncio.Event()
    release = asyncio.Event()

    def _slow_screen():
        started.set()
        # block until test cancels via begin biaoke op
        import time as _t

        for _ in range(200):
            if release.is_set():
                break
            _t.sleep(0.01)
        return {"as_of": "20261004"}

    monkeypatch.setattr(
        "screening_engine.build_and_cache_full_screening", lambda *_a, **_k: _slow_screen()
    )
    bot.screener = MagicMock()
    bot.screener.run_full_screening = MagicMock(side_effect=AssertionError("no bare full"))
    bot.db_path = "data/wayne_market.db"
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()
    status.delete = AsyncMock()
    msg.reply_text = AsyncMock(return_value=status)

    async def run():
        task = asyncio.create_task(bot._run_manual_screening(msg, "u1"))
        for _ in range(100):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        assert started.is_set()
        # 模擬使用者改按飆大／開始：作廢海選 generation
        await bot._begin_actor_op("u1", "biaoke")
        release.set()
        await task
        bot._reply_screening_payload.assert_not_awaited()
        bot._dismiss_progress_now.assert_awaited()

    asyncio.run(run())


def test_manual_screening_cache_miss_builds_and_saves(monkeypatch):
    """無快取時必須走 build_and_cache（會 save_screen_session），不准裸 run_full_screening。"""
    built = {"n": 0}

    def _build(_db=None):
        built["n"] += 1
        return {
            "status": "success",
            "as_of": "20261002",
            "date": "20261002",
            "from_cache": False,
            "results": {"leave_zero": [{"stock_id": "2330", "stock_name": "台積電", "close": 1}]},
            "payload": [{"html": "ok", "mark_key": "leave_zero", "picks": [("2330", "台積電")]}],
        }

    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "screening_engine.screen_cache_ready", lambda *_a, **_k: False
    )
    monkeypatch.setattr(
        "screening_engine.build_and_cache_full_screening", _build
    )
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._pending = {}
    bot._screening_running = set()
    bot._screening_gate = asyncio.Lock()
    bot._screening_global_owner = ""
    bot._actor_op_gen = {}
    bot._actor_op_kind = {}
    bot._actor_waits = {}
    bot._actor_bg_tasks = {}
    bot._dismiss_menu_transients = AsyncMock()
    bot._pin_reply_menu = AsyncMock()
    bot._dismiss_progress_now = AsyncMock()
    bot._magic_dismiss = AsyncMock()
    bot._reply_screening_payload = AsyncMock()
    bot._reply_menu = MagicMock(return_value=None)
    bot._actor_key = MagicMock(return_value="u1")
    bot._menu_uid_from_message = MagicMock(return_value="u1")
    bot.screener = MagicMock()
    bot.screener.run_full_screening = MagicMock(side_effect=AssertionError("no bare full"))
    bot.db_path = "data/wayne_market.db"
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()
    msg.reply_text = AsyncMock(return_value=status)

    async def run():
        await bot._run_manual_screening(msg, "u1")

    asyncio.run(run())
    assert built["n"] == 1
    bot.screener.run_full_screening.assert_not_called()
    bot._reply_screening_payload.assert_awaited()


def test_screen_and_biaoke_waits_are_separate_slots():
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._actor_op_gen = {"u1": 1}
    bot._actor_op_kind = {"u1": "screen"}
    bot._actor_waits = {}
    bot._register_actor_wait(
        "u1", "screen", gen=1, wait_msg="S", stop=None, task=None
    )
    bot._actor_op_gen["u1"] = 2
    bot._actor_op_kind["u1"] = "biaoke"
    bot._register_actor_wait(
        "u1", "biaoke", gen=2, wait_msg="B", stop=None, task=None
    )
    assert bot._actor_waits["u1"]["screen"]["wait_msg"] == "S"
    assert bot._actor_waits["u1"]["biaoke"]["wait_msg"] == "B"
    assert bot._actor_op_alive("u1", "biaoke", 2)
    assert not bot._actor_op_alive("u1", "screen", 1)


def test_drop_pending_updates_true_on_boot():
    src = inspect.getsource(WayneTelegramBot.run_polling)
    assert "drop_pending_updates=True" in src


def test_menu_and_start_cancel_ops():
    """ /menu／/start／回主選單 必須 cancel 並立刻清 LOADING。"""
    for name in ("menu_cmd", "start_cmd", "_restore_main_menu"):
        src = inspect.getsource(getattr(WayneTelegramBot, name))
        assert "_cancel_actor_ops" in src, name


def test_menu_and_start_reclaim_progress_orphans():
    """部署殺死後殘框：/menu／/start 必須 delete 碟上 orphan。"""
    for name in ("menu_cmd", "start_cmd"):
        src = inspect.getsource(getattr(WayneTelegramBot, name))
        assert "_reclaim_progress_orphans" in src, name
    boot = inspect.getsource(WayneTelegramBot.run_polling)
    assert "_reclaim_progress_orphans" in boot
    assert "_WAIT_MAX_ELAPSED_S" in inspect.getsource(WayneTelegramBot)


def test_progress_orphan_remember_and_reclaim(tmp_path):
    """LOADING 寫進碟；reclaim 刪 Telegram 訊息並清列。"""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    db = tmp_path / "o.db"
    db.write_text("")
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot.db_path = str(db)
    wait = MagicMock()
    wait.chat_id = 111
    wait.message_id = 222
    bot._remember_progress_orphan("111:9", "biaoke", wait)
    rows = bot._list_progress_orphans("111:9")
    assert len(rows) == 1
    assert rows[0]["message_id"] == 222
    tg = MagicMock()
    tg.delete_message = AsyncMock()

    async def _run():
        n = await bot._reclaim_progress_orphans(tg, actor="111:9")
        assert n == 1
        tg.delete_message.assert_awaited_once()
        assert bot._list_progress_orphans("111:9") == []

    asyncio.run(_run())


def test_plain_wait_hard_cap_dismisses_frozen_bubble():
    """LOADING 秒數硬上限：逾時必須收起，不准永遠停在「已 N 秒」。"""
    src = inspect.getsource(WayneTelegramBot._start_plain_wait)
    assert "_WAIT_MAX_ELAPSED_S" in src
    assert "_dismiss_progress_now" in src
    # 勝率長掃可 overtime_keep，不准先收框再丟假逾時
    assert "overtime_keep" in src
    assert "max_elapsed" in src
    # overtime_keep 仍要絕對硬頂，不准「好了這則會消失」永遠釘話筒
    assert "hard_cap" in src
    assert "_WAIT_HARD_CAP_S" in src


def test_lookup_defers_struct_vol_prep_until_after_card():
    """1c-2g：讀高低卡當下不准疊結構／大量區 prepare（OOM→502）。"""
    src = inspect.getsource(WayneTelegramBot._send_card_to_locked)
    # 建卡成功後才 create_task 結構／大量區
    card_at = src.find("to_thread(_build_card)")
    struct_at = src.find("struct_prep_task = asyncio.create_task(_run_struct_bars())")
    vol_at = src.find("vol_zone_task = asyncio.create_task(_run_vol_zone_prep())")
    assert card_at > 0 and struct_at > card_at and vol_at > card_at
    assert "1c-2g" in src or "搶記憶體" in src


def test_cancel_dismisses_frozen_progress_and_blocks_bg_send():
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._actor_op_gen = {"u1": 3}
    bot._actor_op_kind = {"u1": "biaoke"}
    bot._actor_waits = {}
    bot._actor_bg_tasks = {}
    bot._screening_running = set()
    status = MagicMock()
    status.delete = AsyncMock()
    status.edit_text = AsyncMock()
    stop = asyncio.Event()
    tick_ran = {"n": 0}

    async def _tick():
        tick_ran["n"] += 1
        await asyncio.Event().wait()

    task = None
    sent = {"photo": 0}

    async def run():
        nonlocal task
        task = asyncio.create_task(_tick())
        bot._register_actor_wait(
            "u1", "biaoke", gen=3, wait_msg=status, stop=stop, task=task
        )
        bot._track_actor_bg("u1", task)
        await bot._cancel_actor_ops("u1", dismiss=True)
        # 殘框必須被清掉
        status.delete.assert_awaited()
        assert bot._actor_op_kind.get("u1") == ""
        assert "u1" not in bot._actor_waits
        assert "u1" not in bot._actor_bg_tasks
        # 過期 generation 不准再送圖
        assert not bot._actor_op_alive("u1", "biaoke", 3)

        async def _fake_send():
            if bot._actor_op_alive("u1", "biaoke", 3):
                sent["photo"] += 1

        await _fake_send()
        assert sent["photo"] == 0

    asyncio.run(run())


def test_error_handler_skips_cancelled_no_start_prompt():
    src = inspect.getsource(WayneTelegramBot.run_polling)
    assert "_skip_handler_busy_ack" in src
    assert "PHONE_BUSY" in src
    assert "請先按 /start" in src
    skip = inspect.getsource(WayneTelegramBot._skip_handler_busy_ack)
    assert "CancelledError" in skip
    assert "ConcurrentUpdateError" in skip
    assert "MENU_BTN_FLOW_ALIASES" in skip


def test_menu_buttons_escape_pending_without_back_main():
    from bot_servers import _text_escapes_pending

    for t in ("海選", "資金輪動", "波浪位階", "沖區", "當沖", "隔日沖", "台股大盤", "回主選單", "勝率買點"):
        assert _text_escapes_pending(t) is True, t
    assert _text_escapes_pending("亂打xyz") is False


def test_screen_session_read_busy_is_short_and_save_replaces():
    import inspect

    import screen_sessions as ss

    src = inspect.getsource(ss.save_screen_session)
    assert "DELETE FROM screen_sessions" in src
    assert ss._BUSY_TIMEOUT_MS <= 2500
    assert ss._WRITE_BUSY_TIMEOUT_MS >= 10000


def _bare_screen_bot():
    import tempfile

    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._pending = {}
    bot._screening_running = set()
    bot._screening_gate = asyncio.Lock()
    bot._screening_global_owner = ""
    bot._screening_build_task = None
    bot._screening_build_claim = asyncio.Lock()
    bot._actor_op_gen = {}
    bot._actor_op_kind = {}
    bot._actor_waits = {}
    bot._actor_bg_tasks = {}
    bot._menu_pin_at = {}
    bot._dismiss_menu_transients = AsyncMock()
    bot._pin_reply_menu = AsyncMock()
    bot._dismiss_progress_now = AsyncMock()
    bot._magic_dismiss = AsyncMock()
    bot._reply_screening_payload = AsyncMock()
    bot._reply_menu = MagicMock(return_value=None)
    bot._actor_key = MagicMock(return_value="u1")
    bot._menu_uid_from_message = MagicMock(return_value="u1")
    bot.screener = MagicMock()
    bot.screener.run_full_screening = MagicMock(side_effect=AssertionError("no bare full"))
    # 每測獨立空庫：共用 /tmp 路徑會被別測寫入 sessions，誤走快取／雙建。
    bot.db_path = tempfile.mktemp(prefix="wayne-bare-screen-", suffix=".db")
    return bot


def test_screen_then_flow_without_restore_main_menu(monkeypatch):
    """海選第一則 LOADING 後直接按資金輪動，不准逼先回主選單。"""
    import time as _t

    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "screening_engine.screen_cache_ready", lambda *_a, **_k: False
    )
    started = asyncio.Event()
    release = asyncio.Event()

    def _slow(_db=None):
        started.set()
        for _ in range(400):
            if release.is_set():
                break
            _t.sleep(0.01)
        return {"as_of": "20261002", "results": {}, "payload": []}

    monkeypatch.setattr("screening_engine.build_and_cache_full_screening", _slow)
    bot = _bare_screen_bot()
    bot._restore_main_menu = AsyncMock(side_effect=AssertionError("不准逼回主選單"))
    bot._touch_user = MagicMock()
    order: list[str] = []
    flow_hits: list[str] = []

    async def _flow(update, context):
        flow_hits.append("flow")
        await update.message.reply_text(
            WayneTelegramBot._wait_bubble("資金輪動進行中", 0)
        )

    bot.flow_cmd = _flow
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()

    async def _reply_text(*args, **kwargs):
        order.append(str(args[0]) if args else "")
        return status

    msg.reply_text = AsyncMock(side_effect=_reply_text)
    msg.reply_html = AsyncMock()
    user = MagicMock(id=1001, first_name="u")
    update = MagicMock()
    update.message = msg
    update.effective_user = user

    async def run():
        screen_t = asyncio.create_task(
            bot._on_text_bound(update, MagicMock(), raw="海選", text="海選", uid="1001")
        )
        for _ in range(150):
            if started.is_set() and order:
                break
            await asyncio.sleep(0.01)
        assert order, "海選沒有第一則"
        assert "LOADING" in order[0]
        # 進行中不准釘空白「·」，也不准 LOADING 後立刻再刷主選單。
        first = order[0]
        assert first.strip() not in ("", "·")
        assert "逾時" not in first
        bot._pin_reply_menu.assert_not_awaited()
        await bot._on_text_bound(
            update, MagicMock(), raw="資金輪動", text="資金輪動", uid="1001"
        )
        assert flow_hits == ["flow"]
        assert any("資金輪動進行中" in t for t in order)
        bot._restore_main_menu.assert_not_called()
        bot._touch_user.assert_not_called()
        release.set()
        await screen_t
        bot._pin_reply_menu.assert_awaited()

    asyncio.run(run())
    assert "u1" not in bot._screening_running
    assert bot._screening_global_owner == ""


def test_screen_timeout_releases_gate_and_late_pushes(monkeypatch):
    """真的逾時：中文說明、放行下一顆鈕、背景做完仍自動推（換鍵也不必再按）。"""
    import time as _t

    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "screening_engine.screen_cache_ready", lambda *_a, **_k: False
    )
    def _slow(_db=None):
        _t.sleep(0.25)
        return {
            "as_of": "20261002",
            "results": {"leave_zero": [{"stock_id": "2330", "stock_name": "台積電"}]},
            "payload": [],
        }

    monkeypatch.setattr("screening_engine.build_and_cache_full_screening", _slow)
    bot = _bare_screen_bot()
    bot._screen_timeout_s = 0.05
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()
    msg.reply_text = AsyncMock(return_value=status)

    async def run():
        screen_t = asyncio.create_task(bot._run_manual_screening(msg, "u1"))
        await asyncio.wait_for(screen_t, timeout=2.0)
        assert "u1" not in bot._screening_running
        assert bot._screening_global_owner == ""
        first = str(msg.reply_text.await_args_list[0].args[0])
        assert "LOADING" in first
        assert first.strip() not in ("", "·")
        edited = " ".join(
            str(c.args[0]) for c in status.edit_text.await_args_list if c.args
        )
        blob = edited + " " + " ".join(
            str(c.args[0]) for c in msg.reply_text.await_args_list if c.args
        )
        assert "逾時" in edited
        assert "自動推" in blob or "不必再按" in blob
        bot._dismiss_progress_now.assert_not_awaited()
        await bot._begin_actor_op("u1", "flow")
        for _ in range(40):
            if bot._reply_screening_payload.await_count:
                break
            await asyncio.sleep(0.02)
        assert bot._reply_screening_payload.await_count >= 1

    asyncio.run(run())


def test_dual_pending_stays_split_when_one_presses_screen(monkeypatch):
    """偉權按海選只清自己的 pending，哥哥的連買／記買入仍在。"""
    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening",
        lambda *_a, **_k: {
            "as_of": "20261002",
            "from_cache": True,
            "results": {},
            "payload": [],
        },
    )
    bot = _bare_screen_bot()
    bot._pending = {"9001:9001": "buy:2330", "8772209416:8772209416": "fbuy:uni"}

    def _actor_key(message, uid=""):
        u = str(uid or "")
        return f"{u}:{u}"

    bot._actor_key = _actor_key
    bot._touch_user = MagicMock()
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()
    msg.reply_text = AsyncMock(return_value=status)
    update = MagicMock()
    update.message = msg
    update.effective_user = MagicMock(id=9001, first_name="w")

    asyncio.run(
        bot._on_text_bound(update, MagicMock(), raw="海選", text="海選", uid="9001")
    )
    assert "9001:9001" not in bot._pending
    assert bot._pending["8772209416:8772209416"] == "fbuy:uni"


def test_pin_and_screen_first_reply_never_blank_dot():
    """#511 複測：釘鍵盤「·」在暗色 iPhone 是空白氣泡。"""
    src_pin = inspect.getsource(WayneTelegramBot._pin_reply_menu)
    src_screen = inspect.getsource(WayneTelegramBot._run_manual_screening)
    assert '("·", "主選單")' not in src_pin
    assert "主選單已掛上" in src_pin
    assert "_speak_screen_timeout" in src_screen
    assert "keep_msg=status" in src_screen
    load_i = src_screen.index("self._screening_progress_text(0)")
    begin_i = src_screen.index("await self._begin_actor_op")
    assert load_i < begin_i
    assert "await asyncio.wait_for(self._pin_reply_menu" not in src_screen
    # 同一人進行中改跟同一輪建檔，不准早退丟「請稍候」當第一則結果。
    assert "請稍候完成後再按" not in src_screen.split("async with self._screening_gate")[0]
    assert "_screening_build_task" in src_screen
    assert "load_cached_full_screening" in src_screen or "_load_cache" in src_screen


def test_cancel_skips_keep_msg(monkeypatch):
    """清上一件飆大殘框時不准誤刪剛送出的海選 LOADING。"""
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._actor_op_gen = {"u1": 1}
    bot._actor_op_kind = {"u1": "biaoke"}
    bot._actor_waits = {}
    bot._actor_bg_tasks = {}
    bot._screening_running = set()
    old = MagicMock()
    old.delete = AsyncMock()
    old.edit_text = AsyncMock()
    keep = MagicMock()
    keep.delete = AsyncMock()
    keep.edit_text = AsyncMock()
    bot._register_actor_wait(
        "u1", "biaoke", gen=1, wait_msg=old, stop=asyncio.Event(), task=None
    )

    async def run():
        await bot._cancel_actor_ops("u1", dismiss=True, keep_msg=keep)
        old.delete.assert_awaited()
        keep.delete.assert_not_awaited()

    asyncio.run(run())


def test_screen_loading_ticks_during_slow_leftover_biaoke(monkeypatch):
    """飆大 LOADING 刪不掉／RetryAfter：海選第一則仍是 LOADING，倒數不能等它刪完。"""
    import time as _t

    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening",
        lambda *_a, **_k: {
            "as_of": "20261002",
            "from_cache": True,
            "results": {},
            "payload": [],
        },
    )
    bot = _bare_screen_bot()
    order: list[str] = []
    leftover = MagicMock()
    leftover.delete = AsyncMock()
    leftover.edit_text = AsyncMock()

    async def _slow_dismiss(msg):
        if msg is leftover:
            order.append("dismiss-old")
            await asyncio.sleep(1.0)
            return
        order.append("dismiss-new")

    bot._dismiss_progress_now = _slow_dismiss
    bot._actor_op_gen = {"u1": 1}
    bot._actor_op_kind = {"u1": "biaoke"}
    bot._register_actor_wait(
        "u1", "biaoke", gen=1, wait_msg=leftover, stop=asyncio.Event(), task=None
    )
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()

    async def _reply(*args, **_k):
        order.append("loading")
        txt = str(args[0]) if args else ""
        assert txt.strip() not in ("", "·")
        return status

    msg.reply_text = AsyncMock(side_effect=_reply)

    async def run():
        t0 = _t.monotonic()
        await asyncio.wait_for(bot._run_manual_screening(msg, "u1"), timeout=2.0)
        elapsed = _t.monotonic() - t0
        assert elapsed < 0.9
        assert order[0] == "loading"
        first = str(msg.reply_text.await_args_list[0].args[0])
        assert "LOADING" in first
        assert "海選" in first
        assert status.edit_text.await_count >= 1
        bot._reply_screening_payload.assert_awaited()

    asyncio.run(run())


def test_screen_timeout_does_not_send_blank_then_timeout(monkeypatch):
    """真逾時：LOADING 上改口，不准先刪成空白再另發逾時句。"""
    src = inspect.getsource(WayneTelegramBot._speak_screen_timeout)
    assert "edit_text" in src
    assert "return True" in src
    src_run = inspect.getsource(WayneTelegramBot._run_manual_screening)
    assert "status_consumed" in src_run
    assert "_speak_screen_timeout" in src_run
    assert "_screen_wait_was_long_enough" in src_run
    assert "_screening_build_task" in src_run


def test_screen_wait_guard_rejects_short_elapsed():
    assert WayneTelegramBot._screen_wait_was_long_enough(180, 180)
    assert WayneTelegramBot._screen_wait_was_long_enough(162, 180)
    assert WayneTelegramBot._screen_wait_was_long_enough(0.05, 0.05)
    assert not WayneTelegramBot._screen_wait_was_long_enough(90, 180)
    assert not WayneTelegramBot._screen_wait_was_long_enough(119, 180)
    assert not WayneTelegramBot._screen_wait_was_long_enough(8, 180)
    assert not WayneTelegramBot._screen_wait_was_long_enough(0, 180)


def test_first_screen_reply_never_timeout_copy(monkeypatch):
    """每次按海選：第一則必須是 LOADING，不准直接逾時句。"""
    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "screening_engine.screen_cache_ready", lambda *_a, **_k: False
    )
    def _boom(_db=None):
        raise TimeoutError("sqlite busy")

    monkeypatch.setattr("screening_engine.build_and_cache_full_screening", _boom)
    bot = _bare_screen_bot()
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()
    msg.reply_text = AsyncMock(return_value=status)

    asyncio.run(bot._run_manual_screening(msg, "u1"))
    first = str(msg.reply_text.await_args_list[0].args[0])
    assert "LOADING" in first
    assert "逾時" not in first
    edited = " ".join(str(c.args[0]) for c in status.edit_text.await_args_list if c.args)
    assert "已超過 3 分鐘" not in edited


def test_second_screen_press_joins_inflight_loading(monkeypatch):
    """上一輪背景還在算：第二次按仍先 LOADING，跟同一輪建檔，不准直接逾時句。"""
    import time as _t

    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "screening_engine.screen_cache_ready", lambda *_a, **_k: False
    )
    n = {"build": 0}
    release = asyncio.Event()
    first_build = threading.Event()

    def _slow(_db=None):
        n["build"] += 1
        first_build.set()
        for _ in range(800):
            if release.is_set():
                break
            _t.sleep(0.01)
        return {
            "as_of": "20261005",
            "results": {"leave_zero": [{"stock_id": "2330", "stock_name": "台積電"}]},
            "payload": [],
        }

    monkeypatch.setattr("screening_engine.build_and_cache_full_screening", _slow)
    bot = _bare_screen_bot()
    msg1 = MagicMock()
    st1 = MagicMock()
    st1.edit_text = AsyncMock()
    msg1.reply_text = AsyncMock(return_value=st1)
    msg2 = MagicMock()
    st2 = MagicMock()
    st2.edit_text = AsyncMock()
    msg2.reply_text = AsyncMock(return_value=st2)

    async def run():
        t1 = asyncio.create_task(bot._run_manual_screening(msg1, "u1"))
        # 等第一輪真的認領建檔＋latch 掛上後再按第二次（CI 負載下只等 first_build 不夠）
        for _ in range(500):
            task = getattr(bot, "_screening_build_task", None)
            if (
                first_build.is_set()
                and isinstance(task, asyncio.Task)
                and not task.done()
            ):
                break
            await asyncio.sleep(0.01)
        assert first_build.is_set(), "第一輪未開始建檔"
        latch = getattr(bot, "_screening_build_task", None)
        assert isinstance(latch, asyncio.Task) and not latch.done(), "latch 未掛上"
        assert n["build"] == 1
        t2 = asyncio.create_task(bot._run_manual_screening(msg2, "u1"))
        for _ in range(200):
            if msg2.reply_text.await_count >= 1:
                break
            await asyncio.sleep(0.01)
        first2 = str(msg2.reply_text.await_args_list[0].args[0])
        assert "LOADING" in first2
        assert "逾時" not in first2
        assert "已超過 3 分鐘" not in first2
        # LOADING 後再等第二次挂上同一 latch，才放行第一輪（避免空窗另開建檔）
        latch = getattr(bot, "_screening_build_task", None)
        for _ in range(500):
            task = getattr(bot, "_screening_build_task", None)
            if (
                n["build"] == 1
                and isinstance(task, asyncio.Task)
                and not task.done()
                and task is latch
            ):
                await asyncio.sleep(0.05)
                if n["build"] == 1 and getattr(bot, "_screening_build_task", None) is task:
                    break
            await asyncio.sleep(0.01)
        assert n["build"] == 1
        release.set()
        await asyncio.wait_for(t1, timeout=8.0)
        await asyncio.wait_for(t2, timeout=8.0)
        assert n["build"] == 1
        assert bot._reply_screening_payload.await_count >= 1

    asyncio.run(run())


def test_busy_screen_keeps_loading_not_timeout(monkeypatch):
    """進行中再按：第一則仍 LOADING，不准改口成逾時句，也不准再釘主選單搶第一則。"""
    import time as _t

    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "screening_engine.screen_cache_ready", lambda *_a, **_k: False
    )
    release = asyncio.Event()

    def _slow(_db=None):
        for _ in range(400):
            if release.is_set():
                break
            _t.sleep(0.01)
        return {
            "as_of": "20261005",
            "results": {"leave_zero": [{"stock_id": "2330"}]},
            "payload": [],
        }

    monkeypatch.setattr("screening_engine.build_and_cache_full_screening", _slow)
    bot = _bare_screen_bot()
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()
    msg.reply_text = AsyncMock(return_value=status)

    async def run():
        t1 = asyncio.create_task(bot._run_manual_screening(msg, "u1"))
        for _ in range(80):
            if "u1" in bot._screening_running:
                break
            await asyncio.sleep(0.02)
        t2 = asyncio.create_task(bot._run_manual_screening(msg, "u1"))
        await asyncio.sleep(0.1)
        first = str(msg.reply_text.await_args_list[0].args[0])
        assert "LOADING" in first
        blob = " ".join(
            str(c.args[0])
            for c in list(msg.reply_text.await_args_list) + list(status.edit_text.await_args_list)
            if c.args
        )
        assert "已超過 3 分鐘" not in blob
        release.set()
        await asyncio.wait_for(t1, timeout=3.0)
        await asyncio.wait_for(t2, timeout=3.0)

    asyncio.run(run())
    bot._pin_reply_menu.assert_awaited()


def test_timeout_retries_cache_before_speaking(monkeypatch):
    """前端 wait_for 逾時時若快取已寫完，直接出卡，不准丟逾時句。"""
    import time as _t

    calls = {"n": 0}

    def _load(_db=None, **_k):
        calls["n"] += 1
        if calls["n"] == 1:
            return None
        return {
            "as_of": "20261002",
            "from_cache": True,
            "results": {"leave_zero": [{"stock_id": "2330", "stock_name": "台積電"}]},
            "payload": [],
        }

    monkeypatch.setattr("screening_engine.load_cached_full_screening", _load)
    monkeypatch.setattr("screening_engine.screen_cache_ready", lambda *_a, **_k: False)

    def _slow(_db=None):
        _t.sleep(2.0)
        return {"as_of": "20261002", "results": {}, "payload": []}

    monkeypatch.setattr("screening_engine.build_and_cache_full_screening", _slow)
    bot = _bare_screen_bot()
    bot._screen_timeout_s = 0.2
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()
    msg.reply_text = AsyncMock(return_value=status)

    async def run():
        await bot._run_manual_screening(msg, "u1")
        late = getattr(bot, "_screening_late_task", None)
        if isinstance(late, asyncio.Task) and not late.done():
            late.cancel()
            try:
                await late
            except (asyncio.CancelledError, Exception):
                pass

    asyncio.run(run())
    first = str(msg.reply_text.await_args_list[0].args[0])
    assert "LOADING" in first
    edited = " ".join(str(c.args[0]) for c in status.edit_text.await_args_list if c.args)
    blob = edited + " " + " ".join(
        str(c.args[0]) for c in msg.reply_text.await_args_list if c.args
    )
    assert "已超過 3 分鐘" not in blob
    bot._reply_screening_payload.assert_awaited()
    assert calls["n"] >= 2


def test_build_wait_repolls_cache_before_deadline(monkeypatch):
    """ready 誤判開了全掃時，建檔等待中快取一恢復就出卡，不准乾等前端 180s。"""
    import threading
    import time as _t

    calls = {"n": 0}
    release = threading.Event()
    payload = {
        "as_of": "20261002",
        "from_cache": True,
        "results": {"leave_zero": [{"stock_id": "2330", "stock_name": "台積電"}]},
        "payload": [],
    }

    def _load(_db=None, **_k):
        calls["n"] += 1
        # 第一次（開掃前短試）落空；之後輪詢要立刻拿到快取
        if calls["n"] == 1:
            return None
        return payload

    monkeypatch.setattr("screening_engine.load_cached_full_screening", _load)
    monkeypatch.setattr("screening_engine.screen_cache_ready", lambda *_a, **_k: False)

    def _slow(_db=None):
        # 卡住直到測完放行；不准用長 sleep 拖垮 asyncio.run 收尾
        release.wait(timeout=5.0)
        return {"as_of": "20261002", "results": {}, "payload": [], "from_cache": False}

    monkeypatch.setattr("screening_engine.build_and_cache_full_screening", _slow)
    bot = _bare_screen_bot()
    bot._screen_timeout_s = 6.0
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()
    msg.reply_text = AsyncMock(return_value=status)

    screen_done_at = {"t": None}

    async def run():
        t0 = _t.monotonic()
        await bot._run_manual_screening(msg, "u1")
        screen_done_at["t"] = _t.monotonic() - t0
        release.set()
        for t in (
            getattr(bot, "_screening_late_task", None),
            getattr(bot, "_screening_build_task", None),
        ):
            if isinstance(t, asyncio.Task) and not t.done():
                t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass

    asyncio.run(run())
    elapsed = float(screen_done_at["t"] or 99.0)
    assert elapsed < 4.0, f"應中途吃到快取，不該拖到逾時：{elapsed:.2f}s"
    assert "已超過 3 分鐘" not in " ".join(
        str(c.args[0]) for c in msg.reply_text.await_args_list if c.args
    )
    bot._reply_screening_payload.assert_awaited()
    assert calls["n"] >= 2


def test_timeout_speaks_even_if_cache_reload_hangs(monkeypatch):
    """逾時後讀快取若卡死，仍必須先停 ticker 改口，不准一直「掃描全市場」。"""
    import time as _t

    monkeypatch.setattr("screening_engine.screen_cache_ready", lambda *_a, **_k: False)
    n = {"load": 0}

    def _load(_db=None, **_k):
        n["load"] += 1
        if n["load"] == 1:
            return None
        # 逾時後再讀：卡住超過 _try_cache(3) 預算；必須被掐掉。
        _t.sleep(5)
        return None

    monkeypatch.setattr("screening_engine.load_cached_full_screening", _load)

    def _slow(_db=None):
        # 必須比 remain + 短試快取(3s) 更久；又不能太長拖住 asyncio.run 的 to_thread。
        _t.sleep(5)
        return {"as_of": "20261002", "results": {}, "payload": []}

    monkeypatch.setattr("screening_engine.build_and_cache_full_screening", _slow)
    bot = _bare_screen_bot()
    bot._screen_timeout_s = 0.25
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()
    msg.reply_text = AsyncMock(return_value=status)

    t0 = _t.monotonic()

    async def run():
        await bot._run_manual_screening(msg, "u1")
        for t in (
            getattr(bot, "_screening_late_task", None),
            getattr(bot, "_screening_build_task", None),
        ):
            if isinstance(t, asyncio.Task) and not t.done():
                t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass

    asyncio.run(run())
    elapsed = _t.monotonic() - t0
    assert elapsed < 8.0
    first = str(msg.reply_text.await_args_list[0].args[0])
    assert "LOADING" in first
    blob = " ".join(
        str(c.args[0])
        for c in list(msg.reply_text.await_args_list) + list(status.edit_text.await_args_list)
        if c.args
    )
    assert "已超過 3 分鐘" in blob or "逾時" in blob
    assert "掃描全市場" not in blob.split("已超過")[-1] if "已超過" in blob else True


def test_existing_sessions_never_start_full_scan(monkeypatch):
    """有 screen_sessions 只讀快取出卡，不准 build_and_cache 全掃。"""
    built = {"n": 0}

    monkeypatch.setattr("screening_engine.screen_cache_ready", lambda *_a, **_k: True)
    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening",
        lambda *_a, **_k: {
            "as_of": "20261002",
            "from_cache": True,
            "results": {"leave_zero": [{"stock_id": "2330", "stock_name": "台積電"}]},
            "payload": [],
        },
    )

    def _boom(_db=None):
        built["n"] += 1
        raise AssertionError("不准全掃")

    monkeypatch.setattr("screening_engine.build_and_cache_full_screening", _boom)
    bot = _bare_screen_bot()
    msg = MagicMock()
    status = MagicMock()
    status.edit_text = AsyncMock()
    msg.reply_text = AsyncMock(return_value=status)
    asyncio.run(bot._run_manual_screening(msg, "u1"))
    assert built["n"] == 0
    bot._reply_screening_payload.assert_awaited()
    blob = " ".join(
        str(c.args[0])
        for c in list(msg.reply_text.await_args_list) + list(status.edit_text.await_args_list)
        if c.args
    )
    assert "已超過 3 分鐘" not in blob


def test_ticker_keeps_moving_when_edit_hangs(monkeypatch):
    """edit_text 卡住時秒數仍要繼續走，不准凍在某一秒；到點仍改口逾時。"""
    import time as _t

    monkeypatch.setattr("screening_engine.screen_cache_ready", lambda *_a, **_k: False)
    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening", lambda *_a, **_k: None
    )

    def _slow(_db=None):
        _t.sleep(5)
        return {"as_of": "20261002", "results": {}, "payload": []}

    monkeypatch.setattr("screening_engine.build_and_cache_full_screening", _slow)
    bot = _bare_screen_bot()
    bot._screen_timeout_s = 0.8
    msg = MagicMock()
    status = MagicMock()
    hang = {"n": 0}

    async def _hang_edit(*_a, **_k):
        hang["n"] += 1
        if hang["n"] <= 2:
            await asyncio.sleep(10)  # 超過 ticker wait_for(2)
        return None

    status.edit_text = AsyncMock(side_effect=_hang_edit)
    msg.reply_text = AsyncMock(return_value=status)
    elapsed_seen = []

    async def run():
        t = asyncio.create_task(bot._run_manual_screening(msg, "u1"))
        for _ in range(40):
            for c in status.edit_text.await_args_list:
                if c.args:
                    elapsed_seen.append(str(c.args[0]))
            if any("逾時" in x or "已超過" in x for x in elapsed_seen):
                break
            await asyncio.sleep(0.05)
        for task in (
            getattr(bot, "_screening_late_task", None),
            getattr(bot, "_screening_build_task", None),
            t,
        ):
            if isinstance(task, asyncio.Task) and not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass

    t0 = _t.monotonic()
    asyncio.run(run())
    assert (_t.monotonic() - t0) < 6.0
    blob = " ".join(elapsed_seen)
    # 至少有 LOADING 進度；逾時改口或完成其中一種
    assert "LOADING" in blob or "海選進行中" in blob
    assert hang["n"] >= 1


def test_light_cache_path_used_in_manual_screen():
    src = inspect.getsource(WayneTelegramBot._run_manual_screening)
    assert "light=True" in src
    assert 'progress_phase["name"] = "cache"' in src or "progress_phase" in src


def test_plain_wait_and_safe_edit_bound_ticker():
    """飆大／查股共用 _start_plain_wait：edit 必須走 _safe_edit_text（≤2s）。"""
    src = inspect.getsource(WayneTelegramBot._start_plain_wait)
    assert "_safe_edit_text" in src
    safe = inspect.getsource(WayneTelegramBot._safe_edit_text)
    assert "wait_for" in safe
    assert "_EDIT_WAIT_TIMEOUT_S" in safe or "2.0" in safe
    assert WayneTelegramBot._EDIT_WAIT_TIMEOUT_S <= 2.0


def test_concurrent_screen_and_biaoke_tickers_keep_moving(monkeypatch):
    """海選重掃時飆大 LOADING 仍要能跳秒，不准一起凍在 N 秒。"""
    import time as _t

    monkeypatch.setattr("screening_engine.screen_cache_ready", lambda *_a, **_k: False)
    monkeypatch.setattr(
        "screening_engine.load_cached_full_screening", lambda *_a, **_k: None
    )

    def _slow(_db=None, **_k):
        _t.sleep(4.0)
        return {"as_of": "20261002", "results": {}, "payload": []}

    monkeypatch.setattr("screening_engine.build_and_cache_full_screening", _slow)

    bot = _bare_screen_bot()
    bot._screen_timeout_s = 2.5
    bot._actor_key = MagicMock(side_effect=lambda msg, uid="": uid or "u1")
    bot._menu_uid_from_message = MagicMock(side_effect=lambda msg: "u1")
    bot._magic_dismiss = AsyncMock()
    hang_n = {"screen": 0, "biaoke": 0}
    screen_edits = []
    biaoke_edits = []

    screen_status = MagicMock()
    screen_msg = MagicMock()

    async def _screen_edit(*args, **_k):
        hang_n["screen"] += 1
        if hang_n["screen"] <= 1:
            await asyncio.sleep(5)
        if args:
            screen_edits.append(str(args[0]))
        return None

    screen_status.edit_text = AsyncMock(side_effect=_screen_edit)
    screen_msg.reply_text = AsyncMock(return_value=screen_status)

    biaoke_msg = MagicMock()
    biaoke_status = MagicMock()

    async def _biaoke_edit(*args, **_k):
        hang_n["biaoke"] += 1
        if hang_n["biaoke"] <= 1:
            await asyncio.sleep(5)
        if args:
            biaoke_edits.append(str(args[0]))
        return None

    biaoke_status.edit_text = AsyncMock(side_effect=_biaoke_edit)
    biaoke_msg.reply_text = AsyncMock(return_value=biaoke_status)
    biaoke_msg.chat = MagicMock(send_action=AsyncMock())

    async def run():
        bot._actor_op_gen["u_biaoke"] = 1
        bot._actor_op_kind["u_biaoke"] = "biaoke"
        screen_t = asyncio.create_task(bot._run_manual_screening(screen_msg, "u_screen"))
        wait_h = await bot._start_plain_wait(
            biaoke_msg,
            text_fn=lambda s: WayneTelegramBot._biaoke_progress_text(s, current="chart"),
            actor="u_biaoke",
            kind="biaoke",
            gen=1,
        )
        assert wait_h[0] is not None
        await asyncio.sleep(3.2)
        # 兩邊都有機會跳過卡住的 edit 並再拍
        assert hang_n["screen"] >= 1
        assert hang_n["biaoke"] >= 1
        await bot._stop_plain_wait(*wait_h, actor="u_biaoke", kind="biaoke", gen=1)
        for t in (
            screen_t,
            getattr(bot, "_screening_late_task", None),
            getattr(bot, "_screening_build_task", None),
        ):
            if isinstance(t, asyncio.Task) and not t.done():
                t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):
                    pass

    t0 = _t.monotonic()
    asyncio.run(run())
    assert (_t.monotonic() - t0) < 10.0
    # 飆大至少送出第一則 LOADING；edit 嘗試過（即使被超時掐掉）
    assert biaoke_msg.reply_text.await_count >= 1
    assert hang_n["biaoke"] >= 1


def test_refresh_then_pin_is_one_menu_message():
    """/menu 已掛上後，海選不准再釘一則短「主選單已掛上」。"""
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._menu_pin_at = {}
    bot._menu_pin_msgs = {}
    bot._menu_fade_msgs = {}
    bot._dismiss_menu_transients = AsyncMock()
    bot._mark_menu_layout_ok = MagicMock()
    bot._actor_key = MagicMock(return_value="1:1")
    bot._menu_uid_from_message = MagicMock(return_value="1")
    bot._reply_menu = MagicMock(return_value=None)
    msg = MagicMock()
    msg.reply_text = AsyncMock(return_value=MagicMock())

    asyncio.run(bot._refresh_reply_menu(msg, uid="1", silent=False))
    asyncio.run(bot._pin_reply_menu(msg))
    texts = [str(c.args[0]) for c in msg.reply_text.await_args_list if c.args]
    assert len(texts) == 1
    assert "主選單已掛上" in texts[0]

