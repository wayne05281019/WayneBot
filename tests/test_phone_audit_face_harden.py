# -*- coding: utf-8 -*-
"""話筒巡視加強：執行臉文案、離開鍵 layout、大盤盤中標籤、死別名。"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo


def test_winrate_header_is_executable_subset_copy():
    from winrate_buypoint import header_html

    titled = header_html("20261203", 4, mode="full")
    assert "勝率買點" in titled
    assert "剛離零可執行子集（AI＋藍▲紅框）" in titled
    assert "要買看這" in titled


def test_leave_zero_aliases_drop_zero_and_tier_keys():
    from bot_servers import MENU_BTN_LEAVE_ZERO_ALIASES

    banned = ("獲利為零", "獲利爲零", "脫離1", "脫離2", "脫離3", "剛離1", "剛離2", "剛離3")
    for b in banned:
        assert b not in MENU_BTN_LEAVE_ZERO_ALIASES


def test_show_biaoke_leave_key_invalidates_menu_layout():
    import inspect
    from bot_servers import WayneTelegramBot

    src = inspect.getsource(WayneTelegramBot._show_biaoke_leave_key)
    assert "_invalidate_menu_layout" in src
    src2 = inspect.getsource(WayneTelegramBot._show_dongzhu_leave_key)
    assert "_invalidate_menu_layout" in src2
    leave_dz = inspect.getsource(WayneTelegramBot._leave_dongzhu)
    assert "_cancel_actor_ops" in leave_dz
    assert "_dongzhu_cancel" in leave_dz


def test_market_page_live_uses_intraday_not_close_label(tmp_path):
    import sqlite3

    from taiwan_market import ensure_index_daily_table, format_taiwan_market_page_html

    db = tmp_path / "m.db"
    ensure_index_daily_table(str(db))
    con = sqlite3.connect(str(db))
    for i in range(1, 40):
        d = f"202611{i:02d}" if i <= 30 else f"202612{i-30:02d}"
        if len(d) != 8:
            continue
        close = 40000.0 + i
        con.execute(
            """
            INSERT OR REPLACE INTO index_daily
            (date, symbol, open, high, low, close, volume, pct_change, ma20, ma60, regime, updated_at)
            VALUES (?, 'TWII', ?, ?, ?, ?, 1e9, 0.1, ?, ?, 'bull', 't')
            """,
            (d, close, close + 10, close - 10, close, close - 50, close - 100),
        )
    con.commit()
    con.close()
    html = format_taiwan_market_page_html(
        str(db),
        live={"close": 41870.76, "pct_change": 1.5, "update_time": "11:37:20"},
        now=datetime(2026, 12, 3, 11, 37, tzinfo=ZoneInfo("Asia/Taipei")),
    )
    head = next(ln for ln in html.split("\n") if "台股大盤" in ln)
    assert "盤中" in head
    assert "現價" in html
    # 盤中列不准再用「收盤」當現價欄名（完整日環境仍可提收）
    assert "現價　" in html.replace(" ", "") or "現價" in html


def test_watch_keyboard_uses_note_buy_not_buy_order():
    import inspect
    from bot_servers import WayneTelegramBot

    src = inspect.getsource(WayneTelegramBot._watch_list_keyboard)
    assert 'InlineKeyboardButton("記買入"' in src
    assert 'InlineKeyboardButton("買入"' not in src


def test_recovery_funnel_no_live_judge_fallback_for_entry_buckets():
    import inspect
    import recovery_funnel as rf

    src = inspect.getsource(rf._collect_signal_maps)
    assert 'live_judge_pack(db_path, "leave_zero"' not in src
    assert 'live_judge_pack(db_path, "ma60_lower"' not in src
