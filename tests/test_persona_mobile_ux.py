# -*- coding: utf-8 -*-
"""十人格 UX：雅虎連結、按鈕密度、hub 精簡。"""
from __future__ import annotations

import re

from bot_servers import MAX_PICK_INLINE_ROWS, WayneTelegramBot
from stock_links import html_stock_anchor


def test_hub_keyboard_mobile_compact():
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    kb = bot._hub_keyboard("2330")
    rows = kb.inline_keyboard
    assert len(rows) >= 2
    assert all(len(r) <= 3 for r in rows)
    texts = [b.text for r in rows for b in r]
    assert "籌碼" in texts and "記買入" in texts
    assert "產業" in texts
    assert "K線" in texts
    assert "高低導航圖" in texts


def test_em_hub_omits_empty_chip_buttons():
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    kb = bot._hub_keyboard("3595", em=True)
    texts = [b.text for r in kb.inline_keyboard for b in r]
    assert "籌碼" not in texts
    assert "營收" not in texts
    assert "產業" not in texts  # 興櫃專用拿掉；上市櫃仍有
    assert "加入觀察" in texts
    assert "記買入" in texts
    assert "說明" not in texts
    assert "介紹圖" in texts
    assert "高低導航圖" in texts
    assert "K線" in texts
    assert "籌碼" not in texts
    assert "營收" not in texts
    assert "情境預估" in texts
    assert "出場雙情勢" in texts
    assert len(kb.inline_keyboard) == 3
    assert [b.text for b in kb.inline_keyboard[0]] == ["介紹圖", "高低導航圖", "K線"]
    assert [b.text for b in kb.inline_keyboard[1]] == ["情境預估", "出場雙情勢", "連動族群"]
    assert [b.text for b in kb.inline_keyboard[2]] == ["加入觀察", "記買入"]


def test_picks_keyboard_caps_rows():
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot.db_path = "data/wayne_market.db"
    picks = [(str(2300 + i), f"股{i}") for i in range(20)]
    kb = bot._picks_keyboard(picks, line_pack_id="day_trade")
    stock_rows = [r for r in kb.inline_keyboard if any("k:" in (b.callback_data or "") for b in r)]
    assert len(stock_rows) <= MAX_PICK_INLINE_ROWS


def test_yahoo_anchor_opens_quote_page_for_app():
    html = html_stock_anchor("2330", "台積電", "data/wayne_market.db")
    assert re.search(r'href="https://tw\.stock\.yahoo\.com/quote/2330\.TW"', html)
    assert "technical-analysis" not in html


def test_hits_keyboard_two_buttons_per_row():
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    kb = bot._hits_keyboard([{"stock_id": "2330", "stock_name": "台積電"}])
    row = kb.inline_keyboard[0]
    assert len(row) == 2
    assert row[1].text == "➕"
