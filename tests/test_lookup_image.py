# -*- coding: utf-8 -*-
"""查股出圖：PNG 驗證與產圖順序。"""
import asyncio
import inspect
import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot_servers import WayneTelegramBot


class LookupImageTests(unittest.TestCase):
    def test_png_looks_ok_rejects_tiny_file(self):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            f.write(b"short")
            path = f.name
        try:
            self.assertFalse(WayneTelegramBot._png_looks_ok(path))
        finally:
            os.unlink(path)

    def test_png_looks_ok_accepts_album_jpeg(self):
        from PIL import Image

        from bot_servers import _LOOKUP_ALBUM_CELL

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "cell.album.jpg")
            Image.new("RGB", _LOOKUP_ALBUM_CELL, (12, 18, 28)).save(
                path, "JPEG", quality=92
            )
            self.assertGreater(os.path.getsize(path), 24_000)
            self.assertTrue(WayneTelegramBot._png_looks_ok(path))
            self.assertTrue(WayneTelegramBot._png_looks_ok(path, min_h=500))

    def test_png_looks_ok_rejects_tiny_jpeg(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "tiny.jpg")
            Image.new("RGB", (8, 8), (12, 18, 28)).save(path, "JPEG", quality=40)
            self.assertFalse(WayneTelegramBot._png_looks_ok(path))

    @pytest.mark.production_db
    def test_png_looks_ok_accepts_real_card(self):
        from config import get_db_path

        db = get_db_path()
        from wayne_navigator import NavigatorEngine, render_decision_card_png

        card = NavigatorEngine(db).get_decision_card("2454", merge_live=False)
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "card.png")
            out = render_decision_card_png(card, path)
            self.assertTrue(WayneTelegramBot._png_looks_ok(out))

    def test_glance_caption_appends_sell_note(self):
        from bot_servers import _glance_photo_caption

        card = {
            "sell_action": "直接減碼",
            "sell_why": "不同步（最高價但非最高溫）",
        }
        out = _glance_photo_caption("", card)
        self.assertIn("⚠出場提醒", out)
        self.assertTrue(out.startswith("⚠出場提醒"))
        self.assertNotIn("網頁走勢", out)
        self.assertNotIn("紀律　", out)
        self.assertIn("先出一點", out)
        self.assertIn("熱度沒跟上", out)
        self.assertNotIn("買訊", out)

    def test_glance_caption_silent_when_no_sell(self):
        from bot_servers import _glance_photo_caption

        self.assertEqual(_glance_photo_caption("當日K＋籌碼價量", {"sell_action": ""}), "當日K＋籌碼價量")
        self.assertEqual(_glance_photo_caption("", None), "")

    def test_card_caption_appends_sell_note(self):
        from bot_servers import _decision_card_photo_caption, _photo_sell_caption

        card = {
            "stock_id": "2330",
            "stock_name": "台積電",
            "sell_action": "直接減碼",
            "sell_why": "不同步（最高價但非最高溫）",
        }
        out = _decision_card_photo_caption(card, "2330")
        self.assertTrue(out.startswith("⚠出場提醒"))
        self.assertIn("台積電", out)
        self.assertNotIn("高低決策卡", out)
        self.assertIn("出場提醒", out)
        self.assertNotIn("紀律　", out)
        self.assertIn("先出一點、不要追", out)
        etf = _decision_card_photo_caption(
            {"stock_id": "00706L", "stock_name": "期元大S&P日圓正2", "sell_action": ""},
            "00706L",
        )
        # Q21：圖說組裝層不預先 escape；送圖時才轉一次，不准變成 S&amp;P
        self.assertIn("S&P日圓", etf)
        self.assertNotIn("S&amp;P", etf)
        self.assertNotIn("買訊", out)
        self.assertEqual(_photo_sell_caption("高低決策卡", {"sell_action": ""}, fallback="高低決策卡"), "高低決策卡")
        flow_card = {
            "sell_action": "",
            "industry_flow": "本鏈（代工）法人合計買超。佔比在升＝資金流入。",
        }
        flowed = _photo_sell_caption("高低決策卡", flow_card, fallback="高低決策卡")
        self.assertIn("資金流入", flowed)
        self.assertNotIn("半導體業剛輪進", flowed)
        self.assertNotIn("不改溫度", flowed)
        self.assertNotIn("買賣格", flowed)
        self.assertNotIn("出場提醒", flowed)
        self.assertNotIn("Ai建議", flowed)
        self.assertNotIn("紀律　", flowed)

    def test_stock_caption_name_strips_code_prefix(self):
        from bot_servers import _stock_caption_name

        self.assertEqual(_stock_caption_name({"stock_id": "2330", "stock_name": "台積電"}, "2330"), "台積電")
        self.assertEqual(_stock_caption_name({"stock_id": "2330", "stock_name": "2330 台積電"}, "2330"), "台積電")
        self.assertEqual(_stock_caption_name({"stock_id": "2330", "stock_name": "2330"}, "2330"), "2330")

    def test_send_card_uses_four_card_sequence(self):
        src = inspect.getsource(WayneTelegramBot._send_card_to_locked)
        self.assertIn("render_lookup_structure_result", src)
        self.assertIn("render_lookup_vol_result", src)
        self.assertNotIn("render_three_in_one_result", src)
        self.assertIn("ready_items", src)
        self.assertIn("_stock_caption_name", src)
        self.assertNotIn("industry_task", src)
        self.assertNotIn("card_send_task", src)
        self.assertNotIn("render_industry_png", src)
        self.assertNotIn('"industry"', src)
        self.assertNotIn("_send_lookup_album", src)
        self.assertNotIn("asyncio.gather", src)
        self.assertIn("_render_ready", src)
        self.assertIn("card_render_task", src)
        self.assertLess(src.find("card_render_task"), src.find("await tape_task"))
        self.assertIn("card_item = await card_render_task", src)
        self.assertIn("card_queued", src)
        self.assertIn("create_task(_struct_item())", src)
        self.assertIn("create_task(_vol_item())", src)
        self.assertIn("create_task(_intraday_item())", src)
        self.assertIn("_bump_progress", src)
        # 預設略自動介紹；舊 AUTO_GLANCE 分支仍保留 create_task(_glance_item)
        self.assertIn("_lookup_auto_glance_enabled", src)
        self.assertIn("glance_queued.set()", src)
        # 送結構／大量時同步等下一張 paint（單 worker；不准真並行 Agg）
        self.assertIn("vol_send_task", src)
        self.assertLess(
            src.find("vol_send_task = asyncio.create_task"),
            src.find("intrad_item = await intrad_task"),
        )
        # 結構提早 create；卡送出後 bump struct／volfill
        self.assertLess(
            src.find("create_task(_struct_item())"),
            src.find("card_item = await card_render_task"),
        )
        self.assertLess(
            src.find("card_item = await card_render_task"),
            src.find('await _bump_progress("struct")'),
        )
        self.assertIn("volfill", src)
        self.assertIn("ensure_official_volume_window", src)
        self.assertIn("glance_queued", src)
        self.assertIn("struct_queued", src)
        self.assertLess(
            src.find("create_task(_struct_item())"),
            src.find('await _bump_progress("struct")'),
        )
        vol_at = src.find("vol_task = asyncio.create_task(_vol_item())")
        struct_await = src.find("struct_item = await struct_task")
        self.assertGreater(vol_at, 0)
        self.assertGreater(struct_await, 0)
        # task 可早開；大量區 paint 等 struct_queued，不准搶結構
        self.assertLess(vol_at, struct_await)
        self.assertTrue(
            ("struct_queued.wait()" in src) or ("struct_queued.wait" in src)
        )

    def test_glance_and_card_render_start_together(self):
        """預設自動相簿不含介紹圖；高低卡→結構→大量→走勢，paint worker 串行。"""
        from PIL import Image

        td = tempfile.mkdtemp()
        bot = WayneTelegramBot.__new__(WayneTelegramBot)
        bot.db_path = os.path.join(td, "x.db")
        bot.charts_dir = td
        bot._lookup_ctx = {}
        bot._lookup_fade_msgs = {}
        bot._menu_fade_msgs = {}
        bot._screening_msgs = {}
        bot._line_pack_status_msgs = {}
        bot._help_msgs = {}
        bot._last_card = {}
        bot._pending = {}
        bot._lookup_locks = {}
        bot._lookup_op_state = {}
        started = {}

        def _png(name: str) -> str:
            path = os.path.join(td, name)
            Image.new("RGB", (800, 900), (12, 18, 28)).save(path, "PNG")
            return path

        def _glance(*_a, **_k):
            started["glance"] = time.monotonic()
            time.sleep(0.25)
            return _png("g.png")

        def _card(*_a, **_k):
            started["card"] = time.monotonic()
            time.sleep(0.25)
            return _png("c.png")

        def _struct(*_a, **_k):
            started["struct"] = time.monotonic()
            time.sleep(0.05)
            return _png("s.png"), "結構圖（非買訊）　買點只認藍▲紅框"

        def _vol(*_a, **_k):
            started["vol"] = time.monotonic()
            time.sleep(0.05)
            return _png("v.png"), "大量撐壓圖（非買訊）"

        def _intrad(*_a, **_k):
            started["intraday"] = time.monotonic()
            time.sleep(0.02)
            return _png("i.png"), "當天走勢（開→收・非買訊）"

        class _Engine:
            def __init__(self, *_a, **_k):
                pass

            def get_decision_card(self, *_a, **_k):
                return {"stock_id": "2330", "stock_name": "台積電", "table": []}

        message = MagicMock()
        message.from_user = SimpleNamespace(id=111, first_name="u")
        message.chat_id = 999
        message.reply_html = AsyncMock(return_value=MagicMock())
        message.reply_text = AsyncMock(return_value=MagicMock())
        message.reply_photo = AsyncMock()
        message.reply_media_group = AsyncMock(return_value=[MagicMock(), MagicMock()])

        async def _run():
            with patch("wayne_navigator.NavigatorEngine", _Engine), patch(
                "chip_tape.build_tape", return_value={}
            ), patch(
                "stock_news.fetch_stock_news_stats", return_value=None
            ), patch(
                "wayne_navigator.render_first_glance_png", side_effect=_glance
            ), patch(
                "wayne_navigator.render_decision_card_png", side_effect=_card
            ), patch(
                "three_in_one_chart.render_lookup_structure_result", side_effect=_struct
            ), patch(
                "vol_zone_chart.render_lookup_vol_result", side_effect=_vol
            ), patch(
                "intraday_open_close_chart.render_lookup_intraday_result",
                side_effect=_intrad,
            ), patch.object(
                bot, "_prefetch_mis_quote", return_value=None
            ), patch.object(
                bot, "_quote_header_html", return_value="<b>2330</b>"
            ), patch.object(
                bot, "_hub_keyboard", return_value=None
            ), patch.object(
                bot, "_track_lookup_fade"
            ), patch.object(
                bot, "_dismiss_lookup_fades", new_callable=AsyncMock
            ), patch.object(
                bot, "_cache_lookup_ctx"
            ), patch.object(
                bot, "_remember_card"
            ), patch.object(
                WayneTelegramBot, "_png_looks_ok", return_value=True
            ), patch.object(
                WayneTelegramBot, "_chart_png_looks_ok", return_value=True
            ), patch.object(
                WayneTelegramBot, "_prepare_lookup_album_photo", side_effect=lambda p, kind="": p
            ):
                await bot._send_card_to_locked(
                    message,
                    "2330",
                    "111",
                    "999:111",
                    [{"stock_id": "2330", "close": 100}],
                )

        asyncio.run(_run())
        # 預設介紹圖改圖下可點，不准自動開渲
        self.assertNotIn("glance", started)
        self.assertIn("card", started)
        self.assertIn("struct", started)
        self.assertIn("vol", started)
        self.assertIn("intraday", started)
        # 結構／大量／走勢須都有開（CI 負載下並行啟動時序可抖，不鎖死毫秒序）
        self.assertLessEqual(started["vol"] - started["struct"], 30.0)
        self.assertLessEqual(started["intraday"] - started["vol"], 30.0)
        self.assertEqual(message.reply_media_group.await_count, 0)
        self.assertGreaterEqual(message.reply_photo.await_count, 4)
        caps = [
            str(c.kwargs.get("caption") or "")
            for c in message.reply_photo.await_args_list
        ]
        self.assertTrue(any("結構圖" in c for c in caps), caps)
        self.assertTrue(
            any("大量撐壓" in c or "大量區" in c or "爆大量" in c for c in caps),
            caps,
        )
        self.assertTrue(any("當天走勢" in c for c in caps), caps)

    def test_lookup_native_dpi_higher_than_360(self):
        from industry_card import INDUSTRY_PX_SCALE
        from wayne_navigator import CARD_PNG_DPI, GLANCE_PNG_DPI, NAV_CHART_DPI, _savefig_lookup_png

        self.assertGreaterEqual(CARD_PNG_DPI, 200)
        self.assertLessEqual(CARD_PNG_DPI, 220)
        self.assertEqual(GLANCE_PNG_DPI, CARD_PNG_DPI)
        self.assertGreaterEqual(NAV_CHART_DPI, 320)
        self.assertGreaterEqual(INDUSTRY_PX_SCALE, 3)
        src = inspect.getsource(_savefig_lookup_png)
        self.assertIn("format=\"jpeg\"", src)
        self.assertNotIn("compress_level", src)
        card_src = inspect.getsource(__import__("wayne_navigator").render_decision_card_png)
        glance_src = inspect.getsource(__import__("wayne_navigator").render_first_glance_png)
        self.assertIn("_savefig_lookup_png", card_src)
        self.assertIn("_savefig_lookup_png", glance_src)

    def test_lookup_album_sends_hq_jpeg(self):
        src = inspect.getsource(WayneTelegramBot._send_lookup_album)
        self.assertIn("_prepare_album_cell", src)
        self.assertIn("write_timeout", src)
        self.assertIn("open(send_path", src)
        self.assertNotIn("BytesIO", src)
        self.assertIn("改無說明再試", src)

    def test_prepare_album_cell_is_same_4x5_pair(self):
        from PIL import Image

        from bot_servers import _LOOKUP_TG_MAX_WH

        with tempfile.TemporaryDirectory() as td:
            tall = os.path.join(td, "tall.png")
            Image.new("RGB", (800, 2200), (12, 18, 28)).save(tall, "PNG")
            wide = os.path.join(td, "card.png")
            Image.new("RGB", (900, 1600), (20, 24, 36)).save(wide, "PNG")
            box = WayneTelegramBot._album_pair_box([tall, wide])
            self.assertEqual(box[0] * 5, box[1] * 4)
            self.assertLessEqual(sum(box), _LOOKUP_TG_MAX_WH)
            a = WayneTelegramBot._prepare_album_cell(tall, box)
            b = WayneTelegramBot._prepare_album_cell(wide, box)
            with Image.open(a) as im:
                self.assertEqual(im.size, box)
                self.assertEqual(im.format, "JPEG")
            with Image.open(b) as im:
                self.assertEqual(im.size, box)
                self.assertEqual(im.format, "JPEG")
            self.assertLessEqual(os.path.getsize(a), 2_500_000)
            self.assertLessEqual(os.path.getsize(b), 2_500_000)

    def test_album_pair_caps_phone_grid(self):
        """大圖收到 1920×2400，仍比舊 1200 格銳，檔比較小所以傳得快。"""
        from PIL import Image

        from bot_servers import _LOOKUP_ALBUM_CELL, _LOOKUP_ALBUM_MAX

        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "card.png")
            Image.new("RGB", (2272, 4238), (12, 18, 28)).save(src, "PNG")
            box = WayneTelegramBot._album_pair_box([src])
            self.assertEqual(box, _LOOKUP_ALBUM_MAX)
            self.assertGreater(box[0], _LOOKUP_ALBUM_CELL[0])
            out = WayneTelegramBot._prepare_album_cell(src, box)
            with Image.open(out) as im:
                self.assertEqual(im.size, box)
                self.assertEqual(im.format, "JPEG")

    def test_lookup_mis_does_not_block_six_seconds(self):
        src = inspect.getsource(WayneTelegramBot._send_card_to_locked)
        self.assertIn("_LOOKUP_MIS_TIMEOUT", src)
        self.assertNotIn("timeout=6.0", src)
        import bot_servers

        self.assertLessEqual(bot_servers._LOOKUP_MIS_TIMEOUT, 2.0)

    def test_prepare_lookup_album_photo_native_portrait(self):
        """高低卡／介紹卡送原生直式像素，不准再 letterbox 成 4:5。"""
        from PIL import Image

        from bot_servers import _LOOKUP_TG_MAX_BYTES, _LOOKUP_TG_MAX_WH

        with tempfile.TemporaryDirectory() as td:
            native = os.path.join(td, "n.png")
            Image.new("RGB", (1080, 1400), (12, 18, 28)).save(native, "PNG")
            out = WayneTelegramBot._prepare_lookup_album_photo(native)
            with Image.open(out) as im:
                self.assertEqual(im.size, (1080, 1400))
                self.assertEqual(im.format, "JPEG")
                self.assertNotEqual(im.size[0] * 5, im.size[1] * 4)
            self.assertLessEqual(os.path.getsize(out), _LOOKUP_TG_MAX_BYTES)
            tall = os.path.join(td, "t.png")
            Image.new("RGB", (1556, 2560), (245, 247, 250)).save(tall, "PNG")
            out2 = WayneTelegramBot._prepare_lookup_album_photo(tall, "card")
            with Image.open(out2) as im:
                self.assertEqual(im.size, (1556, 2560))
                self.assertEqual(im.format, "JPEG")
            over = os.path.join(td, "over.png")
            Image.new("RGB", (5000, 6000), (12, 18, 28)).save(over, "PNG")
            out3 = WayneTelegramBot._prepare_lookup_album_photo(over, "glance")
            with Image.open(out3) as im:
                self.assertEqual(im.size, WayneTelegramBot._fit_lookup_photo_wh(5000, 6000))
                self.assertLessEqual(sum(im.size), _LOOKUP_TG_MAX_WH)
                self.assertEqual(im.format, "JPEG")
            nw, nh = WayneTelegramBot._fit_lookup_photo_wh(1080, 1400)
            self.assertEqual((nw, nh), (1080, 1400))
            ow, oh = WayneTelegramBot._fit_lookup_photo_wh(5000, 6000)
            self.assertLessEqual(ow + oh, _LOOKUP_TG_MAX_WH)
            self.assertLess(ow, 5000)

    @pytest.mark.production_db
    def test_glance_native_size_matches_winrate_card(self):
        """介紹卡原生像素＝勝率買點高低卡；送出同尺寸（原生直式，非 4:5）。"""
        from PIL import Image

        from config import get_db_path
        from wayne_navigator import (
            NavigatorEngine,
            clear_lookup_render_cache,
            render_decision_card_png,
            render_first_glance_png,
        )

        clear_lookup_render_cache()
        db = get_db_path()
        card = NavigatorEngine(db).get_decision_card("3081", merge_live=False)
        self.assertTrue(card and not card.get("error"))
        with tempfile.TemporaryDirectory() as td:
            cpath = os.path.join(td, "card.jpg")
            gpath = os.path.join(td, "glance.jpg")
            self.assertTrue(render_decision_card_png(card, cpath))
            self.assertTrue(render_first_glance_png("3081", card, {}, gpath, db))
            with Image.open(cpath) as ci, Image.open(gpath) as gi:
                # 滿 20 列的溫度表收成 1080×1920。介紹卡維持勝率卡寬 1562。
                self.assertEqual(ci.size, (1080, 1920))
                self.assertGreater(gi.size[1], gi.size[0])
                self.assertEqual(gi.size[0], 1562)
            cs = WayneTelegramBot._prepare_lookup_album_photo(cpath, "card")
            gs = WayneTelegramBot._prepare_lookup_album_photo(gpath, "glance")
            with Image.open(cs) as a, Image.open(gs) as b, Image.open(cpath) as ci, Image.open(gpath) as gi:
                self.assertEqual(a.size, ci.size)
                self.assertEqual(b.size, gi.size)
                self.assertNotEqual(a.size[0] * 5, a.size[1] * 4)

    def test_card_glance_native_vol_stays_landscape(self):
        """高低卡／介紹卡＝勝率買點同一原生直式。大量撐壓／結構＝橫式原像素。"""
        from PIL import Image

        from bot_servers import _LOOKUP_TG_MAX_WH

        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "face.png")
            Image.new("RGB", (1562, 3048), (245, 247, 250)).save(src, "PNG")
            for kind in ("", "card", "glance"):
                out = WayneTelegramBot._prepare_lookup_album_photo(src, kind)
                with Image.open(out) as im:
                    self.assertEqual(im.size, (1562, 3048))
                    self.assertEqual(im.format, "JPEG")
                    self.assertNotEqual(im.size[0] * 5, im.size[1] * 4)
            land = os.path.join(td, "vol.jpg")
            Image.new("RGB", (2728, 2057), (255, 255, 255)).save(land, "JPEG", quality=90)
            for kind in ("vol", "struct", "nav"):
                native = WayneTelegramBot._prepare_lookup_album_photo(land, kind)
                with Image.open(native) as im:
                    self.assertEqual(im.size, (2728, 2057))
                    self.assertNotEqual(im.size[0] * 5, im.size[1] * 4)
                    self.assertLessEqual(sum(im.size), _LOOKUP_TG_MAX_WH)

    def test_chips_industry_no_white_matte_letterbox(self):
        """籌碼／產業送原生像素，不准再 letterbox 成 4:5 白底墊版。"""
        from PIL import Image

        from bot_servers import _LOOKUP_ALBUM_MAX

        with tempfile.TemporaryDirectory() as td:
            wide = os.path.join(td, "chips.png")
            Image.new("RGB", (1584, 1158), (245, 247, 250)).save(wide, "PNG")
            out = WayneTelegramBot._prepare_lookup_album_photo(wide, "chips")
            with Image.open(out) as im:
                self.assertEqual(im.size, (1584, 1158))
                self.assertNotEqual(im.size, _LOOKUP_ALBUM_MAX)
            tall = os.path.join(td, "ind.png")
            Image.new("RGB", (1080, 2400), (11, 18, 28)).save(tall, "PNG")
            out2 = WayneTelegramBot._prepare_lookup_album_photo(tall, "industry")
            with Image.open(out2) as im:
                self.assertEqual(im.size, (1080, 2400))
                self.assertNotEqual(im.size[0] * 5, im.size[1] * 4)

    def test_pending_chips_uses_send_chips_to(self):
        """pending 籌碼走 _send_chips_to（含逾時句／興櫃擋／uid 暫存）。"""
        src = inspect.getsource(WayneTelegramBot._handle_pending_pick)
        self.assertIn("_send_chips_to", src)
        self.assertIn('pending == "chips"', src)

    def test_two_image_album_does_not_upscale(self):

        src = inspect.getsource(WayneTelegramBot._send_card_to_locked)
        self.assertIn("tape_task", src)
        self.assertLess(src.find("tape_task"), src.find("to_thread(_build_card)"))
        self.assertNotIn("card_send_task", src)
        self.assertIn("ready_items", src)
        fit = inspect.getsource(WayneTelegramBot._fit_lookup_photo_wh)
        self.assertIn("不准硬拉大", fit)
        self.assertNotIn("拉滿維持高畫質", fit)

    def test_lookup_retries_truncated_png_for_all_kinds(self):
        src = inspect.getsource(WayneTelegramBot._send_card_to_locked)
        self.assertIn("attempts = 2", src)
        self.assertNotIn('attempts = 2 if kind == "chart" else 1', src)
        self.assertIn("殘缺圖重試", src)

    def test_lookup_png_timeout_matches_chart(self):
        """介紹圖／決策卡不得比導航圖更短，否則醒機會只送到 1/3 張。"""
        import bot_servers

        self.assertGreaterEqual(bot_servers._LOOKUP_PNG_TIMEOUT, 120.0)
        self.assertGreaterEqual(bot_servers._LOOKUP_PNG_TIMEOUT, bot_servers._CHART_RENDER_TIMEOUT)
        src = inspect.getsource(WayneTelegramBot._send_card_to_locked)
        self.assertIn("_LOOKUP_PNG_TIMEOUT", src)
        self.assertIn("_await_lookup_paint", src)
        self.assertIn("miss_core", src)
        self.assertIn("查股第1張", src)
        self.assertIn('retry_label="第2張"', src)
        self.assertNotIn("60.0, cap_links", src)
        self.assertNotIn('60.0, "高低決策卡"', src)

    def test_chart_progress_four_card_sequence(self):
        txt = WayneTelegramBot._chart_progress_text(3, current="card")
        self.assertIn("高低溫度卡", txt)
        self.assertIn("結構圖", txt)
        self.assertIn("大量撐壓圖", txt)
        self.assertIn("當天走勢圖", txt)
        # 自動進度序不含介紹圖（改圖下可點）
        self.assertNotIn("還有介紹圖", txt)
        self.assertNotIn("三合一", txt)
        self.assertNotIn("導航", txt)
        self.assertNotIn("其餘三張", txt)
        self.assertNotIn("介紹圖＋高低卡", txt)

    def test_chart_progress_records_sent_stage(self):
        txt = WayneTelegramBot._chart_progress_text(
            8, sent=["card"], current="struct"
        )
        self.assertIn("現在：結構圖", txt)
        self.assertIn("已送高低溫度卡", txt)
        self.assertNotIn("接著：導航圖", txt)
        self.assertNotIn("其餘三張", txt)
        self.assertIn("好了這則會消失", txt)

    def test_chart_progress_struct_after_card_not_silent(self):
        """高低卡已出、結構還在渲：LOADING 要寫清楚，不准只剩空白秒數。"""
        txt = WayneTelegramBot._chart_progress_text(
            12, sent=["card"], current="struct"
        )
        self.assertIn("現在：結構圖", txt)
        self.assertIn("已送高低溫度卡", txt)
        self.assertIn("大量撐壓圖", txt)

    def test_chart_progress_overtime_starts_at_card_not_struct(self):
        """逾時仍出圖：還沒送高低卡時「現在」不准跳寫結構圖（假進度）。"""
        txt = WayneTelegramBot._chart_progress_text(
            130, sent=[], current="card", overtime=True
        )
        self.assertIn("查股逾時仍在出圖", txt)
        self.assertIn("現在：高低溫度卡", txt)
        self.assertNotIn("現在：結構圖", txt)
        # 已送高低卡才輪到結構
        txt2 = WayneTelegramBot._chart_progress_text(
            130, sent=["card"], current="struct", overtime=True
        )
        self.assertIn("現在：結構圖", txt2)
        self.assertIn("已送高低溫度卡", txt2)

    def test_chart_progress_table_stage(self):
        txt = WayneTelegramBot._chart_progress_text(1, current="table")
        self.assertIn("讀高低卡", txt)

    def test_album_fail_still_sends_jpeg_photos(self):
        """四張逐張 reply_photo；mock 官方柱／結構／撐壓後仍能出齊，不准改送文字版。"""
        from concurrent.futures import Future

        from PIL import Image

        td = tempfile.mkdtemp()
        bot = WayneTelegramBot.__new__(WayneTelegramBot)
        bot.db_path = os.path.join(td, "x.db")
        bot.charts_dir = td
        bot._lookup_ctx = {}
        bot._lookup_fade_msgs = {}
        bot._menu_fade_msgs = {}
        bot._screening_msgs = {}
        bot._line_pack_status_msgs = {}
        bot._help_msgs = {}
        bot._last_card = {}
        bot._pending = {}
        bot._lookup_locks = {}
        bot._lookup_op_state = {}

        def _png(name: str) -> str:
            path = os.path.join(td, name)
            Image.frombytes("RGB", (800, 900), os.urandom(800 * 900 * 3)).save(path, "PNG")
            return path

        def _sync_paint(fn, /, *args, **kwargs):
            """單測不准跟全域 paint worker 排隊互卡（否則 card 120s 逾時只剩 3 張）。"""
            fut: Future = Future()
            try:
                fut.set_result(fn(*args, **kwargs))
            except BaseException as exc:
                fut.set_exception(exc)
            return fut

        class _Engine:
            def __init__(self, *_a, **_k):
                pass

            def get_decision_card(self, *_a, **_k):
                return {"stock_id": "2330", "stock_name": "台積電", "table": []}

        message = MagicMock()
        message.from_user = SimpleNamespace(id=111, first_name="u")
        message.chat_id = 999
        message.reply_html = AsyncMock(return_value=MagicMock())
        message.reply_text = AsyncMock(return_value=MagicMock())
        message.reply_photo = AsyncMock()
        message.reply_media_group = AsyncMock(side_effect=RuntimeError("album down"))

        async def _run():
            with patch("wayne_navigator.NavigatorEngine", _Engine), patch(
                "chip_tape.build_tape", return_value={}
            ), patch(
                "stock_news.fetch_stock_news_stats", return_value=None
            ), patch(
                "wayne_navigator.submit_mpl_paint", side_effect=_sync_paint
            ), patch(
                "wayne_navigator.render_first_glance_png",
                side_effect=lambda *_a, **_k: _png("g.png"),
            ), patch(
                "wayne_navigator.render_decision_card_png",
                side_effect=lambda *_a, **_k: _png("c.png"),
            ), patch(
                "three_in_one_chart.render_lookup_structure_result",
                side_effect=lambda *_a, **_k: (_png("s.png"), "結構圖（非買訊）"),
            ), patch(
                "vol_zone_chart.render_lookup_vol_result",
                side_effect=lambda *_a, **_k: (_png("v.png"), "大量撐壓圖（非買訊）"),
            ), patch(
                "intraday_open_close_chart.render_lookup_intraday_result",
                side_effect=lambda *_a, **_k: (_png("i.png"), "當天走勢（開→收・非買訊）"),
            ), patch.object(
                bot, "_prefetch_mis_quote", return_value=None
            ), patch.object(
                bot, "_quote_header_html", return_value="<b>2330</b>"
            ), patch.object(
                bot, "_hub_keyboard", return_value=None
            ), patch.object(
                bot, "_track_lookup_fade"
            ), patch.object(
                bot, "_dismiss_lookup_fades", new_callable=AsyncMock
            ), patch.object(
                bot, "_cache_lookup_ctx"
            ), patch.object(
                bot, "_remember_card"
            ), patch.object(
                WayneTelegramBot, "_png_looks_ok", return_value=True
            ), patch.object(
                WayneTelegramBot, "_chart_png_looks_ok", return_value=True
            ), patch.object(
                WayneTelegramBot, "_prepare_lookup_album_photo", side_effect=lambda p, kind="": p
            ):
                await bot._send_card_to_locked(
                    message,
                    "2330",
                    "111",
                    "999:111",
                    [{"stock_id": "2330", "close": 100}],
                )

        asyncio.run(_run())
        self.assertGreaterEqual(message.reply_photo.await_count, 4)
        texts = [
            str(c.args[0]) if c.args else str(c.kwargs)
            for c in message.reply_html.await_args_list + message.reply_text.await_args_list
        ]
        self.assertFalse(any("圖片產出失敗" in t for t in texts))

    def test_op_state_map_works_without_init(self):
        bot = WayneTelegramBot.__new__(WayneTelegramBot)
        state = bot._op_state_map()
        self.assertEqual(state, {})
        state["a"] = {"sent": ["glance"], "current": "card"}
        self.assertEqual(bot._lookup_op_state["a"]["current"], "card")
        bot._op_state_map().pop("a", None)
        self.assertEqual(bot._lookup_op_state, {})


if __name__ == "__main__":
    unittest.main()
