# -*- coding: utf-8 -*-
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo


class FuseAndScreenTest(unittest.TestCase):
    def test_should_not_commit_half_day(self):
        from import_health import should_commit_quote_fetch, sides_complete

        self.assertTrue(sides_complete(1318, 840))
        self.assertFalse(sides_complete(1318, 0))
        self.assertFalse(
            should_commit_quote_fetch(existing_tw=0, existing_two=0, new_tw=1318, new_two=0)
        )
        self.assertFalse(
            should_commit_quote_fetch(existing_tw=1318, existing_two=840, new_tw=1318, new_two=0)
        )
        self.assertTrue(
            should_commit_quote_fetch(existing_tw=1318, existing_two=0, new_tw=1318, new_two=840)
        )

    def test_fuse_end_before_1630_is_yesterday(self):
        from config import fuse_end_date

        mid = datetime(2026, 8, 31, 14, 35, tzinfo=ZoneInfo("Asia/Taipei"))
        self.assertEqual(fuse_end_date(mid), "20260828")
        almost = datetime(2026, 8, 31, 16, 29, tzinfo=ZoneInfo("Asia/Taipei"))
        self.assertEqual(fuse_end_date(almost), "20260828")
        closed = datetime(2026, 8, 31, 16, 30, tzinfo=ZoneInfo("Asia/Taipei"))
        self.assertEqual(fuse_end_date(closed), "20260831")

    def test_job_kind_env_beats_once_flag(self):
        from config import job_kind

        old_job = os.environ.get("WAYNE_JOB")
        old_mode = os.environ.get("WAYNE_MODE")
        os.environ["WAYNE_JOB"] = "morning_screen"
        os.environ.pop("WAYNE_MODE", None)
        try:
            self.assertEqual(job_kind(["--once"]), "morning_screen")
        finally:
            if old_job is None:
                os.environ.pop("WAYNE_JOB", None)
            else:
                os.environ["WAYNE_JOB"] = old_job
            if old_mode is None:
                os.environ.pop("WAYNE_MODE", None)
            else:
                os.environ["WAYNE_MODE"] = old_mode

    def test_latest_complete_skips_otc_zero(self):
        from import_health import latest_complete_quote_date
        from wayne_db import ensure_core_schema

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO daily_quotes(date,stock_id,stock_name,market,open,high,low,close,volume,turnover_k,pct_change,avg_price,foreign_net,trust_net,dealer_net) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("20260828", "2330", "台積電", "TW", 1, 1, 1, 1, 1, 1, 0, 1, 0, 0, 0),
            )
            for i in range(800):
                conn.execute(
                    "INSERT INTO daily_quotes(date,stock_id,stock_name,market,open,high,low,close,volume,turnover_k,pct_change,avg_price,foreign_net,trust_net,dealer_net) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("20260827", f"1{i:03d}", "測", "TW", 1, 1, 1, 1, 1, 1, 0, 1, 0, 0, 0),
                )
            for i in range(600):
                conn.execute(
                    "INSERT INTO daily_quotes(date,stock_id,stock_name,market,open,high,low,close,volume,turnover_k,pct_change,avg_price,foreign_net,trust_net,dealer_net) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("20260827", f"8{i:03d}", "櫃", "TWO", 1, 1, 1, 1, 1, 1, 0, 1, 0, 0, 0),
                )
            for i in range(800):
                conn.execute(
                    "INSERT INTO daily_quotes(date,stock_id,stock_name,market,open,high,low,close,volume,turnover_k,pct_change,avg_price,foreign_net,trust_net,dealer_net) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("20260831", f"2{i:03d}", "半", "TW", 1, 1, 1, 1, 1, 1, 0, 1, 0, 0, 0),
                )
            conn.commit()
            conn.close()
            self.assertEqual(latest_complete_quote_date(path), "20260827")
        finally:
            os.remove(path)

    def test_daytrade_copy_has_safety_prices(self):
        from screening_engine import _stock_card_html, format_line_share_text, format_screening_payload

        item = {
            "stock_id": "2330",
            "stock_name": "台積電",
            "close": 100.0,
            "pct_change": 3.2,
            "q60r": 2.4,
            "volume": 5000,
            "turnover_k": 80000,
            "ma20": 98.0,
            "ma60": 95.0,
            "entry_price": 100.0,
            "target_1": 103.0,
            "target_2": 106.0,
            "stop_loss": 99.2,
            "avg_price_official": 99.2,
            "ratio_plan": "day_trade",
            "foreign_net": 120,
            "trust_net": 30,
            "dealer_net": -10,
        }
        html = _stock_card_html(item, 1)
        self.assertIn("用收盤乘比例的推算，不是成交價", html)
        self.assertIn("+3%", html)
        self.assertIn("+6%", html)
        self.assertIn("均價停損", html)
        self.assertIn("103", html)
        self.assertNotIn("現在不要貴過", html)
        self.assertNotIn("漲到這裡先出", html)
        self.assertNotIn("尾盤買這裡", html)
        close_line = next(line for line in html.splitlines() if "收盤" in line)
        self.assertNotIn("103", close_line)
        blank = {
            "stock_id": "2330",
            "stock_name": "台積電",
            "entry_price": 100.0,
            "ratio_plan": "day_trade",
        }
        blank_html = _stock_card_html(blank, 1)
        self.assertNotIn("用收盤乘比例的推算", blank_html)
        self.assertNotIn("+3%", blank_html)
        self.assertNotIn("現在不要貴過", blank_html)
        overnight = {
            "stock_id": "2317",
            "stock_name": "鴻海",
            "close": 100.0,
            "pct_change": 3.0,
            "q60r": 2.0,
            "volume": 5000,
            "ratio_plan": "overnight",
        }
        night_html = _stock_card_html(overnight, 1)
        self.assertIn("用收盤乘比例的推算，不是成交價", night_html)
        self.assertIn("尾盤區間", night_html)
        self.assertIn("開高", night_html)
        self.assertIn("+7%", night_html)
        self.assertNotIn("尾盤買這裡", night_html)
        chased = dict(item)
        chased["chase_warning"] = True
        self.assertIn("少追", _stock_card_html(chased, 1))
        payload = format_screening_payload({"day_trade": [item] * 12}, "20260828")
        blob = "\n".join(p["html"] for p in payload)
        self.assertNotIn("＝＝當沖", blob)
        self.assertIn("今日無符合條件標的", blob)
        line = format_line_share_text({"day_trade": [item]}, "20260828")
        self.assertIn("主選單", line)
        self.assertIn("當沖", line)
        self.assertNotIn("現在不要貴過", line)
        self.assertNotIn("＝＝當沖＝＝", line)
        self.assertNotIn("整則複製", line)
        snap = {
            "regime": "caution",
            "us_phase": "post",
            "dji_pct": -0.8,
            "spx_pct": -1.0,
            "ixic_pct": -1.3,
            "sox_pct": -2.1,
            "nq_f_pct": -0.4,
            "es_f_pct": -0.2,
            "ym_f_pct": -0.1,
            "tsm_pct": -1.0,
            "tsm_post_pct": -2.2,
            "nvda_pct": -0.5,
            "nvda_post_pct": -1.8,
            "vix": 19.0,
            "vix_pct": 4.0,
        }
        night_line = format_line_share_text(
            {"day_trade": [item]},
            "20260828",
            session_plain="今早 06:30　昨收名單",
            us_snap=snap,
            now=datetime(2026, 9, 1, 17, 0, tzinfo=ZoneInfo("America/New_York")),
        )
        self.assertIn("電子夜盤", night_line)
        self.assertIn("＝＝夜盤判斷＝＝", night_line)
        from screening_engine import split_line_share_chunks

        chunks = split_line_share_chunks(night_line)
        self.assertTrue(chunks)
        self.assertNotIn("轉寄稿", chunks[0])
        self.assertNotIn("長按這一則", chunks[0])
        self.assertIn("電子夜盤", chunks[0])

    def test_screen_push_omits_daytrade_and_overnight(self):
        from screening_engine import SCREEN_PUSH_SPECS, format_screening_payload

        keys = {s[0] for s in SCREEN_PUSH_SPECS}
        self.assertNotIn("day_trade", keys)
        self.assertNotIn("overnight", keys)
        item = {
            "stock_id": "2330",
            "stock_name": "台積電",
            "close": 100,
            "volume": 8000,
            "pct_change": 2,
            "q60r": 2.1,
            "ma20": 98,
            "ma60": 95,
            "foreign_net": 0,
            "trust_net": 0,
            "dealer_net": 0,
        }
        payload = format_screening_payload(
            {"leave_zero": [item], "day_trade": [item], "overnight": [item]},
            "20260828",
        )
        blob = "\n".join(p["html"] for p in payload)
        self.assertIn("黃金買點", blob)
        self.assertNotIn("＝＝當沖", blob)
        self.assertNotIn("＝＝隔日沖", blob)
        self.assertNotIn("主選單", blob)

    def test_morning_payload_keeps_four_layout_buckets_only(self):
        from screening_engine import MORNING_PUSH_SPECS, format_line_share_packs, format_screening_payload

        # 進場推播＝黃金買點＋紅箭確認；周帶量等仍不算買訊、不進早報卡片
        self.assertEqual(
            [k for k, *_ in MORNING_PUSH_SPECS],
            ["leave_zero", "ma60_lower"],
        )
        item = {
            "stock_id": "2330",
            "stock_name": "台積電",
            "close": 100,
            "volume": 8000,
            "pct_change": 2,
            "q60r": 2.1,
            "ma20": 98,
            "ma60": 95,
            "foreign_net": 0,
            "trust_net": 0,
            "dealer_net": 0,
        }
        results = {
            "leave_zero": [item],
            "ma60_lower": [],
            "golden_buy": [item],
            "revenue_cross": [],
            "select_01": [item],
            "half_year_high": [item],
            "select_02": [item],
            "select_03": [item],
        }
        morning = format_screening_payload(results, "20260904", morning=True)
        keys = [p.get("mark_key") for p in morning]
        self.assertEqual(keys, ["leave_zero", "ma60_lower"])
        blob = "\n".join(p["html"] for p in morning)
        self.assertNotIn("＝＝半年高", blob)
        self.assertNotIn("＝＝站上季線", blob)
        self.assertNotIn("＝＝止跌", blob)
        self.assertIn("＝＝紅箭確認", blob)
        full = format_screening_payload(results, "20260904", morning=False)
        full_keys = [p.get("mark_key") for p in full]
        self.assertEqual(full_keys, ["leave_zero", "ma60_lower"])
        self.assertNotIn("half_year_high", full_keys)
        self.assertNotIn("select_02", full_keys)
        self.assertNotIn("select_03", full_keys)
        packs = format_line_share_packs(results, "20260904", morning=True)
        layout = next(p["text"] for p in packs if p["id"] == "layout")
        self.assertIn("＝＝黃金買點＝＝", layout)
        self.assertNotIn("＝＝周帶量＝＝", layout)
        self.assertNotIn("＝＝優先看＝＝", layout)

    def test_morning_keeps_empty_leave_zero_and_golden_buy(self):
        from screening_engine import format_line_share_packs, format_screening_payload

        item = {
            "stock_id": "2330",
            "stock_name": "台積電",
            "close": 100,
            "volume": 8000,
            "pct_change": 2,
            "q60r": 2.1,
            "ma20": 98,
            "ma60": 95,
            "foreign_net": 0,
            "trust_net": 0,
            "dealer_net": 0,
        }
        results = {
            "leave_zero": [],
            "ma60_lower": [],
            "golden_buy": [],
            "revenue_cross": [item],
            "select_01": [item],
        }
        morning = format_screening_payload(results, "20260907", morning=True)
        keys = [p.get("mark_key") for p in morning]
        self.assertEqual(keys, ["leave_zero", "ma60_lower"])
        blob = "\n".join(p["html"] for p in morning)
        self.assertIn("＝＝黃金買點", blob)
        self.assertIn("＝＝紅箭確認", blob)
        self.assertNotIn("＝＝重點觀察", blob)
        self.assertGreaterEqual(blob.count("今日無符合條件標的"), 2)
        packs = format_line_share_packs(results, "20260907", morning=True)
        layout = next(p["text"] for p in packs if p["id"] == "layout")
        self.assertIn("＝＝黃金買點＝＝", layout)
        self.assertNotIn("＝＝重點觀察＝＝", layout)
        self.assertIn("今日沒有符合高低卡條件的檔", layout)
        self.assertNotIn("＝＝優先看＝＝", layout)

    def test_screening_payload_leads_with_market_outlook(self):
        from screening_engine import format_screening_payload

        item = {
            "stock_id": "2330",
            "stock_name": "台積電",
            "close": 100,
            "volume": 8000,
            "pct_change": 2,
            "q60r": 2.1,
            "ma20": 98,
            "ma60": 95,
        }
        outlook = "<b>WayneBot 海選</b>\n＝＝大盤狀況＝＝\n黃金買點、紅箭確認照表，別追高。"
        morning = format_screening_payload(
            {
                "leave_zero": [item],
                "ma60_lower": [],
                "golden_buy": [item],
                "revenue_cross": [],
                "select_01": [item],
                "half_year_high": [item],
            },
            "20260904",
            morning=True,
            market_html=outlook,
        )
        keys = [p.get("mark_key") for p in morning]
        self.assertEqual(keys[0], "market")
        self.assertEqual(keys[1:], ["leave_zero", "ma60_lower"])
        self.assertIn("大盤狀況", morning[0]["html"])
        self.assertNotIn("＝＝半年高", "\n".join(p["html"] for p in morning))

    def test_screening_payload_puts_date_on_first_headline(self):
        from screening_engine import format_screening_payload

        item = {
            "stock_id": "2330",
            "stock_name": "台積電",
            "close": 100,
            "volume": 8000,
            "pct_change": 2,
            "q60r": 2.1,
            "ma20": 98,
            "ma60": 95,
        }
        payload = format_screening_payload({"leave_zero": [item]}, "20260907")
        first = (payload[0]["html"] or "").split("\n", 1)[0]
        self.assertIn("WayneBot 海選", first)
        self.assertIn("2026/09/07", first)
        self.assertNotIn("昨收", first)

    def test_leave_zero_is_first_screening_section(self):
        from screening_engine import format_line_share_text, format_screening_payload

        leave = {"stock_id": "2610", "stock_name": "華航", "close": 20, "pct_change": 1.2, "volume": 8000}
        hot = {"stock_id": "2330", "stock_name": "台積電", "close": 100, "pct_change": 2.0, "volume": 50000}
        payload = format_screening_payload(
            {"leave_zero": [leave] * 9, "revenue_cross": [hot]},
            "20260828",
        )
        keys = [p.get("mark_key") for p in payload]
        self.assertEqual(keys[0], "leave_zero")
        self.assertNotIn("revenue_cross", keys)
        self.assertIn("黃金買點｜", payload[0]["html"])
        self.assertIn("買點 8", payload[0]["html"])
        self.assertEqual(payload[0]["html"].count("<blockquote>"), 8)
        self.assertEqual(payload[0]["picks"][0][0], "2610")
        self.assertEqual(len(payload[0]["picks"]), 8)
        line = format_line_share_text(
            {"leave_zero": [leave], "revenue_cross": [hot]},
            "20260828",
        )
        self.assertIn("＝＝黃金買點＝＝", line)
        self.assertNotIn("＝＝優先看＝＝", line)
        from config import scheduled_job_kind
        from screening_engine import format_line_share_packs

        self.assertEqual(scheduled_job_kind("30 22 * * 0-4"), "morning_screen")
        self.assertEqual(scheduled_job_kind("30 8 * * 1-5"), "increment")
        self.assertEqual(
            scheduled_job_kind("45 8 * * 1-5"),
            "increment",
            "16:45 GHA 是盤後補跑，不是早上海選",
        )
        packs = format_line_share_packs(
            {"leave_zero": [leave], "day_trade": [hot]},
            "20260828",
            session_plain="今早 06:30",
            us_snap={"regime": "ok", "us_phase": "post", "sox_pct": -2.0, "tsm_pct": -2.1, "nvda_pct": -1.5},
            now=datetime(2026, 9, 1, 17, 0, tzinfo=ZoneInfo("America/New_York")),
        )
        ids = [p["id"] for p in packs]
        self.assertEqual(ids, ["night", "layout", "trade"])
        self.assertIn("電子夜盤", packs[0]["text"])
        self.assertIn("＝＝黃金買點＝＝", packs[1]["text"])
        self.assertNotIn("說明：", packs[1]["text"])
        self.assertIn("主選單", packs[2]["text"])
        self.assertNotIn("＝＝當沖＝＝", packs[2]["text"])
        self.assertNotIn("哥哥", packs[1]["text"])

    def test_format_line_share_packs_ignores_us_regime_metadata(self):
        from screening_engine import format_line_share_packs

        item = {"stock_id": "2330", "stock_name": "台積電", "both_sessions": True}
        packs = format_line_share_packs(
            {"leave_zero": [item], "_us_regime": "risk_off"},
            "20260831",
            session_plain="今早 06:30",
        )
        self.assertEqual([p["id"] for p in packs], ["night", "layout", "trade"])
        self.assertIn("雙時段", packs[1]["text"])
        self.assertIn("2330", packs[1]["text"])

    def test_inventory_payload_shape(self):
        from import_health import inventory_payload
        from wayne_db import ensure_core_schema
        from unittest.mock import patch

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            with patch("import_health.db_quick_check_ok", return_value=True):
                inv = inventory_payload(path)
            self.assertIn("quotes", inv)
            self.assertIn("monthly_revenue", inv)
            self.assertIn("quarterly_income", inv)
            self.assertIn("gaps", inv)
            self.assertIn("latest_complete", inv)
            self.assertIn("daily_sector_flow", inv)
            self.assertIn("disk", inv)
            self.assertIn("today_ok", inv)
        finally:
            os.remove(path)

    def test_release_publish_requires_complete_day(self):
        from import_health import can_publish_release, release_publish_blockers, verify_increment_import
        from wayne_db import ensure_core_schema

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            reasons = release_publish_blockers(path, cap="20260831", min_quote_rows=100)
            self.assertTrue(reasons)
            self.assertFalse(can_publish_release(path, cap="20260831")["ok"])
            blob = " ".join(reasons)
            self.assertTrue("日K" in blob or "都齊" in blob or "月營收" in blob)
            gate = verify_increment_import(path, cap="20260831")
            self.assertFalse(gate["ok"])
            self.assertTrue(gate["reasons"])
        finally:
            os.remove(path)

    def test_etf_blank_industry_defaults_to_etf(self):
        from universe import card_industry_label, default_industry

        self.assertEqual(default_industry("ETF_PASSIVE", ""), "ETF")
        self.assertEqual(default_industry("STOCK", "半導體業"), "半導體業")
        self.assertEqual(default_industry("STOCK", ""), "")
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = sqlite3.connect(path)
            conn.execute(
                "CREATE TABLE stock_universe(stock_id TEXT, stock_name TEXT, market_type TEXT, asset_type TEXT, industry TEXT, is_active INT, updated_at TEXT)"
            )
            conn.executemany(
                "INSERT INTO stock_universe VALUES (?,?,?,?,?,1,'')",
                [
                    ("2330", "台積電", "上市", "STOCK", "半導體業"),
                    ("5276", "達輝-KY", "上櫃", "KY", "其他業"),
                    ("0050", "元大台灣50", "上市", "ETF_PASSIVE", ""),
                    ("9103", "美德醫療-DR", "上市", "STOCK", ""),
                ],
            )
            conn.commit()
            conn.close()
            self.assertEqual(card_industry_label("2330", path), "半導體業")
            self.assertEqual(card_industry_label("5276", path), "其他業")
            self.assertEqual(card_industry_label("0050", path), "ETF")
            self.assertEqual(card_industry_label("9103", path), "")
            self.assertEqual(card_industry_label("9999", path), "")
        finally:
            os.remove(path)

    def test_sector_rotation_uses_official_chips(self):
        from unittest.mock import patch

        from money_flow import (
            annotate_items_with_sector_flow,
            format_flow_html,
            format_sector_rotation_html,
            recompute_sector_flow,
        )
        from screening_engine import _stock_card_html
        from wayne_db import ensure_core_schema

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            conn = sqlite3.connect(path)
            now = "2026-08-31T00:00:00"
            univ = [
                ("2330", "台積電", "TWSE", "STOCK", "半導體業"),
                ("2454", "聯發科", "TWSE", "STOCK", "半導體業"),
                ("2002", "中鋼", "TWSE", "STOCK", "鋼鐵工業"),
                ("2027", "大成鋼", "TWSE", "STOCK", "鋼鐵工業"),
                ("0050", "元大台灣50", "TWSE", "ETF_PASSIVE", "ETF"),
            ]
            for sid, name, mkt, atype, ind in univ:
                conn.execute(
                    "INSERT INTO stock_universe(stock_id,stock_name,market_type,asset_type,industry,is_active,updated_at) VALUES (?,?,?,?,?,1,?)",
                    (sid, name, mkt, atype, ind, now),
                )

            def q(date, sid, name, market, pct, vol, fn, tn, dn):
                conn.execute(
                    "INSERT INTO daily_quotes(date,stock_id,stock_name,market,open,high,low,close,volume,turnover_k,pct_change,avg_price,foreign_net,trust_net,dealer_net) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (date, sid, name, market, 100, 101, 99, 100, vol, 50000, pct, 100, fn, tn, dn),
                )

            q("20260827", "2330", "台積電", "TW", 0.5, 40000, 500, 100, 0)
            q("20260827", "2454", "聯發科", "TW", 0.2, 8000, 80, 20, 0)
            q("20260827", "2002", "中鋼", "TW", -0.3, 20000, 200, 50, 0)
            q("20260827", "2027", "大成鋼", "TW", -0.1, 5000, 40, 10, 0)
            q("20260828", "2330", "台積電", "TW", 1.2, 50000, 8000, 400, 50)
            q("20260828", "2454", "聯發科", "TW", 0.8, 9000, 1200, 300, 20)
            q("20260828", "2002", "中鋼", "TW", -1.5, 18000, -3000, -400, -50)
            q("20260828", "2027", "大成鋼", "TW", -0.8, 4000, -500, -80, -10)
            q("20260828", "0050", "元大台灣50", "TW", 0.4, 20000, 90000, 0, 0)
            conn.commit()
            conn.close()

            n = recompute_sector_flow(path, "20260828")
            self.assertGreaterEqual(n, 2)
            with patch("live_quote.is_live_merge_window", return_value=False):
                html = format_sector_rotation_html(path, "20260828")
            self.assertIn("證交所產業別", html)
            self.assertIn("不是個股同業鏈", html)
            self.assertIn("＝＝半導體業＝＝", html)
            self.assertIn("＝＝鋼鐵工業＝＝", html)
            self.assertIn("前幾名買超", html)
            self.assertIn("前幾名賣超", html)
            self.assertNotIn("分點不抓", html)
            self.assertNotIn("instant", html)
            self.assertNotIn("官方法人張數＋價量才進這張表", html)
            self.assertIn("2330", html)
            self.assertNotIn("元大台灣50", html)
            self.assertIn("tw.stock.yahoo.com/quote/2330", html)
            self.assertIn("┈┈┈", html)
            self.assertIn("較前日", html)
            for line in html.split("\n"):
                if line.startswith("＝＝") and ("半導體業" in line or "鋼鐵工業" in line):
                    self.assertNotIn("張", line, line)
            self.assertTrue(
                ("上市（半導體業）" in html) or ("電子上游" in html) or ("IC-" in html),
                html[:500],
            )
            self.assertNotIn("一線", html)
            self.assertNotIn("二線", html)
            self.assertIn("+9,970張", html)
            self.assertIn("+8,450張", html)
            self.assertNotIn("</code>張", html)
            # 凍結盤後已齊時鐘，避免 13:30～16:30 未齊標題改「資金輪動…尚未匯入」
            # 本測只有數檔法人非0；把門檻降到樣本規模，仍驗「真有料才出輪動」契約
            from datetime import datetime
            from zoneinfo import ZoneInfo

            from money_flow import clear_flow_html_cache

            clear_flow_html_cache()
            with patch("import_health.MIN_CHIPS_NONZERO", 5):
                flow = format_flow_html(
                    path,
                    yyyymmdd="20260828",
                    now=datetime(2026, 8, 28, 17, 0, tzinfo=ZoneInfo("Asia/Taipei")),
                )
            self.assertIn("盤後資金輪動", flow)
            self.assertIn("個股資金", flow)
            self.assertIn("買超", flow)
            self.assertIn("外資", flow)
            self.assertIn("1. ", flow)
            self.assertIn("2. ", flow)
            self.assertIn("tw.stock.yahoo.com/quote/", flow)
            self.assertIn("┈┈┈", flow)
            self.assertNotIn("分點不抓", flow)
            self.assertNotIn("instant", flow)
            self.assertGreaterEqual(flow.count("┈┈┈"), 3)
            self.assertNotIn("你的持股 vs", flow)
            self.assertNotIn("觀察清單", flow)
            items = [{"stock_id": "2330", "stock_name": "台積電", "close": 100, "pct_change": 1.2, "volume": 50000}]
            annotate_items_with_sector_flow(path, "20260828", items)
            self.assertFalse(items[0].get("sector_inflow"))
            self.assertFalse(items[0].get("sector_just_rotated"))
            self.assertFalse(items[0].get("sector_flow_label"))
            card = _stock_card_html({**items[0], "ma20": 98, "ma60": 95}, 1)
            self.assertNotIn("輪動進", card)
            self.assertNotIn("剛輪到", card)
        finally:
            os.remove(path)

    def test_just_rotated_marks_new_inflow_on_screen_card(self):
        from money_flow import annotate_items_with_sector_flow, just_rotated_names_in_results
        from screening_engine import _stock_card_html
        from wayne_db import ensure_core_schema

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            conn = sqlite3.connect(path)
            now = "2026-08-31T00:00:00"
            for sid, name, ind in (
                ("2330", "台積電", "半導體業"),
                ("2454", "聯發科", "半導體業"),
                ("2002", "中鋼", "鋼鐵工業"),
                ("2027", "大成鋼", "鋼鐵工業"),
            ):
                conn.execute(
                    "INSERT INTO stock_universe(stock_id,stock_name,market_type,asset_type,industry,is_active,updated_at) VALUES (?,?,?,?,?,1,?)",
                    (sid, name, "TWSE", "STOCK", ind, now),
                )

            def q(date, sid, name, fn, tn, dn):
                conn.execute(
                    "INSERT INTO daily_quotes(date,stock_id,stock_name,market,open,high,low,close,volume,turnover_k,pct_change,avg_price,foreign_net,trust_net,dealer_net) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (date, sid, name, "TW", 100, 101, 99, 100, 10000, 50000, 1.0, 100, fn, tn, dn),
                )

            q("20260827", "2330", "台積電", -800, -100, 0)
            q("20260827", "2454", "聯發科", -200, -50, 0)
            q("20260827", "2002", "中鋼", 800, 200, 50)
            q("20260827", "2027", "大成鋼", 400, 80, 10)
            q("20260828", "2330", "台積電", 8000, 400, 50)
            q("20260828", "2454", "聯發科", 1200, 300, 20)
            q("20260828", "2002", "中鋼", -3000, -400, -50)
            q("20260828", "2027", "大成鋼", -500, -80, -10)
            conn.commit()
            conn.close()
            items = [{"stock_id": "2330", "stock_name": "台積電", "close": 100, "pct_change": 1.2, "volume": 50000}]
            annotate_items_with_sector_flow(path, "20260828", items)
            self.assertFalse(items[0].get("sector_just_rotated"))
            self.assertFalse(items[0].get("sector_inflow"))
            self.assertFalse(items[0].get("sector_flow_label"))
            card = _stock_card_html({**items[0], "ma20": 98, "ma60": 95}, 1)
            self.assertNotIn("剛輪到", card)
            names = just_rotated_names_in_results({"leave_zero": items}, ["leave_zero"])
            self.assertEqual(names, [])
        finally:
            os.remove(path)

    def test_industry_brief_plain_language(self):
        from fundamentals import ensure_fundamentals_tables
        from industry_brief import format_industry_html
        from wayne_db import ensure_core_schema

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            ensure_fundamentals_tables(path)
            conn = sqlite3.connect(path)
            now = "2026-08-31T00:00:00"
            univ = [
                ("2330", "台積電", "TWSE", "STOCK", "半導體業"),
                ("2454", "聯發科", "TWSE", "STOCK", "半導體業"),
                ("2303", "聯電", "TWSE", "STOCK", "半導體業"),
                ("3711", "日月光投控", "TWSE", "STOCK", "半導體業"),
                ("2002", "中鋼", "TWSE", "STOCK", "鋼鐵工業"),
                ("2027", "大成鋼", "TWSE", "STOCK", "鋼鐵工業"),
                ("0050", "元大台灣50", "TWSE", "ETF_PASSIVE", "ETF"),
            ]
            for sid, name, mkt, atype, ind in univ:
                conn.execute(
                    "INSERT INTO stock_universe(stock_id,stock_name,market_type,asset_type,industry,is_active,updated_at) VALUES (?,?,?,?,?,1,?)",
                    (sid, name, mkt, atype, ind, now),
                )
            from datetime import datetime as _dt
            import json as _json

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS stock_fine_industry (
                    stock_id TEXT PRIMARY KEY,
                    chain TEXT NOT NULL,
                    tags_json TEXT NOT NULL,
                    cat_id TEXT DEFAULT '',
                    source TEXT NOT NULL,
                    fetched_at TEXT NOT NULL
                )
                """
            )
            fetched = _dt.now().isoformat(timespec="seconds")
            for sid, chain in (
                ("2330", "電子上游-IC-代工"),
                ("3711", "電子上游-IC-代工"),
                ("2454", "電子上游-IC-設計"),
                ("2303", "電子上游-IC-代工"),
            ):
                tags = chain.split("-")
                conn.execute(
                    "INSERT OR REPLACE INTO stock_fine_industry(stock_id,chain,tags_json,cat_id,source,fetched_at) VALUES (?,?,?,?,?,?)",
                    (sid, chain, _json.dumps(tags, ensure_ascii=False), "", "test", fetched),
                )
            month = "202607"
            for sid, name, yoy, mom in (
                ("2330", "台積電", 40.0, 5.0),
                ("2454", "聯發科", 8.0, 1.0),
                ("2303", "聯電", 5.0, 0.0),
                ("3711", "日月光投控", 5.0, 0.0),
                ("2002", "中鋼", -10.0, -2.0),
                ("2027", "大成鋼", -8.0, 0.0),
            ):
                conn.execute(
                    "INSERT INTO monthly_revenue(stock_id,yyyymm,stock_name,market,industry,revenue,mom_pct,yoy_pct,ytd_yoy_pct) VALUES (?,?,?,?,?,?,?,?,?)",
                    (sid, month, name, "TW", "半導體業" if sid[0] == "2" and sid != "2002" and sid != "2027" else "鋼鐵工業", 1000, mom, yoy, yoy),
                )
            conn.execute(
                "INSERT INTO quarterly_income(stock_id,year,season,stock_name,market,revenue,gross_profit,gross_margin_pct,operating_income,net_income,eps) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("2330", 2026, 2, "台積電", "TW", 10000, 5800, 58.0, 4000, 3500, 10.0),
            )
            conn.execute(
                "INSERT INTO quarterly_income(stock_id,year,season,stock_name,market,revenue,gross_profit,gross_margin_pct,operating_income,net_income,eps) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("2454", 2026, 2, "聯發科", "TW", 5000, 1000, 20.0, 400, 300, 2.0),
            )
            conn.execute(
                "INSERT INTO quarterly_income(stock_id,year,season,stock_name,market,revenue,gross_profit,gross_margin_pct,operating_income,net_income,eps) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("2303", 2026, 2, "聯電", "TW", 4000, 800, 20.0, 200, 150, 1.0),
            )
            conn.execute(
                "INSERT INTO quarterly_income(stock_id,year,season,stock_name,market,revenue,gross_profit,gross_margin_pct,operating_income,net_income,eps) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("3711", 2026, 2, "日月光投控", "TW", 4000, 800, 20.0, 200, 150, 1.0),
            )
            q = (
                "INSERT INTO daily_quotes(date,stock_id,stock_name,market,open,high,low,close,volume,turnover_k,pct_change,avg_price,foreign_net,trust_net,dealer_net) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            )
            for sid, name, fn in (("2330", "台積電", 8000), ("2454", "聯發科", 1200), ("2303", "聯電", 500), ("3711", "日月光投控", 400)):
                conn.execute(q, ("20260828", sid, name, "TW", 100, 101, 99, 100, 10000, 50000, 1.0, 100, fn, 0, 0))
            for sid, name, fn in (("2002", "中鋼", -3000), ("2027", "大成鋼", -500)):
                conn.execute(q, ("20260828", sid, name, "TW", 30, 31, 29, 30, 8000, 20000, -1.0, 30, fn, 0, 0))
            conn.commit()
            conn.close()
            html = format_industry_html("2330", path)
            self.assertIn("產業說明", html)
            self.assertIn("半導體業", html)
            self.assertIn("還沒產業鏈，不拿證交所粗分類硬比", html)
            self.assertNotIn("比同業明顯較強", html)
            self.assertIn("本族群產業狀況簡述", html)
            self.assertNotIn("官方法人 overlay", html)
            self.assertNotIn("半導體業含代工、記憶體、設計", html)
            self.assertNotIn("同一官方產業別全組", html)
            self.assertNotIn("這族", html)
            self.assertNotIn("不是論壇分類", html)
            self.assertNotIn("年增特別大", html)
            self.assertNotIn("也會幌", html)
            self.assertNotIn("怎麼用", html)
            self.assertNotIn("不能替代高低卡", html)
            self.assertIn("<code>", html)
            self.assertIn("張", html)
            self.assertNotIn("聯發科", html)
            self.assertNotIn("中鋼", html)
            for line in html.split("\n"):
                if "這檔月增" in line:
                    self.assertNotIn("同業中位", line)
                if "同業中位年增" in line:
                    self.assertIn("%", line)
            etf = format_industry_html("0050", path)
            self.assertIn("ETF", etf)
        finally:
            os.remove(path)


class ScreenReviewTest(unittest.TestCase):
    def test_next_day_score_and_weak_bucket_weight(self):
        from screen_review import (
            adapt_bucket_weights,
            bucket_weight,
            format_review_html,
            save_screen_picks,
            score_screen_picks,
        )
        from wayne_db import ensure_core_schema

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO daily_quotes(date,stock_id,stock_name,market,open,high,low,close,volume,turnover_k,pct_change,avg_price,foreign_net,trust_net,dealer_net) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("20260828", "2330", "台積電", "TW", 100, 101, 99, 102, 1000, 1000, 2.0, 100, 0, 0, 0),
            )
            conn.commit()
            conn.close()
            results = {
                "day_trade": [{"stock_id": "2330", "stock_name": "台積電", "close": 100.0}],
                "select_01": [{"stock_id": "2330", "stock_name": "台積電", "close": 100.0}],
            }
            self.assertEqual(save_screen_picks(path, "20260827", results), 2)
            n = score_screen_picks(path, "20260828")
            self.assertEqual(n, 2)
            html = format_review_html(path)
            self.assertIn("海選復盤", html)
            self.assertIn("+2.0%", html)
            self.assertIn("檔漲", html)
            self.assertNotIn("（勝", html)
            self.assertNotIn("勝 100%／", html)
            conn = sqlite3.connect(path)
            for i in range(5):
                as_of = f"2026082{i}"
                conn.execute(
                    "INSERT OR REPLACE INTO screen_picks(as_of,bucket,stock_id,stock_name,pick_close,next_date,next_close,next_pct) VALUES (?,?,?,?,?,?,?,?)",
                    (as_of, "day_trade", f"1{i:03d}", "弱", 100, "20260828", 97, -3.0),
                )
            conn.commit()
            conn.close()
            adapt_bucket_weights(path)
            self.assertEqual(bucket_weight(path, "day_trade"), 0.0)
            self.assertGreater(bucket_weight(path, "select_01"), 0)
        finally:
            os.remove(path)


class USOvernightTest(unittest.TestCase):
    def test_classify_vix_and_index_drop(self):
        from us_overnight import classify_us_regime

        self.assertEqual(classify_us_regime({"vix": 15.0, "ixic_pct": 0.2, "spx_pct": 0.1, "dji_pct": 0.0, "sox_pct": 0.3}), "ok")
        self.assertEqual(classify_us_regime({"vix": 19.0, "ixic_pct": -0.4, "spx_pct": -0.2, "dji_pct": 0.0, "sox_pct": -0.5}), "caution")
        self.assertEqual(classify_us_regime({"vix": 14.0, "ixic_pct": -1.3, "spx_pct": -0.8, "dji_pct": -0.5, "sox_pct": -1.0}), "caution")
        self.assertEqual(classify_us_regime({"vix": 26.0, "ixic_pct": -0.5, "spx_pct": -0.4, "dji_pct": -0.2, "sox_pct": -0.3}), "risk_off")
        self.assertEqual(classify_us_regime({"vix": 16.0, "ixic_pct": -1.0, "spx_pct": -0.8, "dji_pct": -0.5, "sox_pct": -3.2}), "ok")
        self.assertEqual(classify_us_regime({}), "unknown")
        self.assertEqual(
            classify_us_regime({"vix": 15.0, "ixic_pct": 0.1, "spx_pct": 0.0, "dji_pct": 0.1, "nq_f_pct": -4.0}),
            "ok",
        )

    def test_regime_face_label_sox_headwind_keeps_ok(self):
        from us_overnight import classify_us_regime, format_us_html, regime_face_label

        snap = {
            "regime": "ok",
            "vix": 16.0,
            "ixic_pct": -1.0,
            "spx_pct": -0.8,
            "dji_pct": -0.5,
            "sox_pct": -3.2,
            "us_phase": "regular",
            "us_session": "20260910",
        }
        self.assertEqual(classify_us_regime(snap), "ok")
        self.assertEqual(regime_face_label(snap), "指數還中性，電子鏈逆風")
        html = format_us_html(snap, now=datetime(2026, 9, 1, 17, 0, tzinfo=ZoneInfo("America/New_York")))
        self.assertIn("指數還中性，電子鏈逆風", html)
        self.assertNotIn("判斷　大盤中性", html)

    def test_regime_face_label_cash_up_is_firm_not_neutral(self):
        from us_overnight import classify_us_regime, regime_face_label

        snap = {
            "regime": "ok",
            "vix": 15.0,
            "dji_pct": 0.8,
            "spx_pct": 1.0,
            "ixic_pct": 1.4,
            "sox_pct": 1.2,
            "us_phase": "overnight",
        }
        self.assertEqual(classify_us_regime(snap), "ok")
        self.assertEqual(regime_face_label(snap), "大盤偏多")
        flat = {
            "regime": "ok",
            "vix": 15.0,
            "dji_pct": 0.1,
            "spx_pct": 0.0,
            "ixic_pct": 0.2,
            "sox_pct": 0.1,
        }
        self.assertEqual(regime_face_label(flat), "大盤中性")

    def test_regime_face_label_vix_caution_cash_green_not_bear(self):
        """VIX≥18 觸發 caution，但現金全綠＋費半大漲不准寫大盤偏空。"""
        from us_overnight import classify_us_regime, regime_face_label

        snap = {
            "regime": "caution",
            "vix": 19.3,
            "dji_pct": 0.22,
            "spx_pct": 0.81,
            "ixic_pct": 1.31,
            "sox_pct": 4.71,
        }
        self.assertEqual(classify_us_regime(snap), "caution")
        lab = regime_face_label(snap)
        self.assertIn("VIX", lab)
        self.assertNotIn("偏空", lab)
        self.assertNotIn("逆風", lab)

    def test_vix_mood_jump_not_normal(self):
        from us_overnight import _vix_mood, format_us_html

        self.assertEqual(_vix_mood(16.3, 4.5), "正常")
        self.assertEqual(_vix_mood(16.3, 6.0), "跳升")
        self.assertEqual(_vix_mood(21.0, 8.0), "跳升")
        self.assertEqual(_vix_mood(22.0, 8.0), "偏高")
        html = format_us_html(
            {
                "regime": "ok",
                "vix": 16.3,
                "vix_pct": 6.4,
                "dji_pct": 0.1,
                "spx_pct": 0.0,
                "ixic_pct": 0.2,
                "sox_pct": 0.1,
                "us_phase": "regular",
                "us_session": "20260910",
            },
            now=datetime(2026, 9, 1, 17, 0, tzinfo=ZoneInfo("America/New_York")),
        )
        self.assertIn("跳升", html)
        self.assertNotIn("正常", html)

    def test_drop_alert_demotes_not_deletes_layout(self):
        from us_overnight import format_us_drop_alert, regime_face_label

        snap = {
            "regime": "ok",
            "vix": 14.0,
            "ixic_pct": 0.1,
            "spx_pct": 0.0,
            "dji_pct": 0.2,
            "sox_pct": -2.4,
            "us_phase": "regular",
            "us_session": "20260910",
        }
        self.assertEqual(regime_face_label(snap), "指數還中性，電子鏈逆風")
        html = format_us_drop_alert(
            snap, now=datetime(2026, 9, 1, 17, 0, tzinfo=ZoneInfo("America/New_York"))
        )
        self.assertIn("指數還中性，電子鏈逆風", html)
        self.assertIn("會往後排、標少追", html)
        self.assertIn("不是從佈局名單刪掉", html)
        self.assertNotIn("會拿掉", html)

    def test_electronics_night_side_and_plain(self):
        from us_overnight import electronics_night_side, format_night_plain

        self.assertEqual(electronics_night_side({}), "")
        self.assertEqual(
            electronics_night_side({"sox_pct": -2.0, "tsm_pct": -2.5, "nvda_pct": -1.5}),
            "跌",
        )
        self.assertEqual(
            electronics_night_side({"sox_pct": 1.5, "tsm_pct": 2.0, "nvda_pct": 1.2}),
            "漲",
        )
        self.assertEqual(
            electronics_night_side({"sox_pct": 0.2, "tsm_pct": -0.3, "nvda_pct": 0.1}),
            "平",
        )
        snap = {
            "regime": "caution",
            "us_phase": "post",
            "dji_pct": -0.8,
            "spx_pct": -1.0,
            "ixic_pct": -1.3,
            "sox_pct": -2.0,
            "nq_f_pct": -0.4,
            "es_f_pct": -0.2,
            "ym_f_pct": -0.1,
            "tsm_pct": -1.0,
            "tsm_post_pct": -2.2,
            "nvda_pct": -0.5,
            "nvda_post_pct": -1.8,
            "vix": 19.0,
            "vix_pct": 4.0,
        }
        night = format_night_plain(snap, now=datetime(2026, 9, 1, 17, 0, tzinfo=ZoneInfo("America/New_York")))
        self.assertIn("＝＝夜盤判斷＝＝", night)
        self.assertIn("電子夜盤", night)
        self.assertIn("跌", night)
        self.assertIn("【盤後期貨】", night)
        self.assertIn("台指期", night)

    def test_line_share_persist_helpers_are_gone(self):
        import screen_sessions

        for name in (
            "save_line_share",
            "load_line_share",
            "save_line_packs",
            "save_line_stocks",
            "load_line_stock",
            "upsert_line_pack",
        ):
            self.assertFalse(hasattr(screen_sessions, name), name)

    def test_risk_off_clears_intraday_and_tags_chips(self):
        from screening_engine import format_screening_payload
        from us_overnight import apply_us_overnight, format_us_html

        chip = {
            "stock_id": "2330",
            "stock_name": "台積電",
            "industry": "半導體業",
            "chase_warning": False,
            "q60r": 2.0,
            "close": 100,
            "volume": 5000,
        }
        steel = {
            "stock_id": "2002",
            "stock_name": "中鋼",
            "industry": "鋼鐵工業",
            "chase_warning": False,
            "q60r": 2.2,
            "close": 30,
            "volume": 8000,
        }
        results = {
            "day_trade": [dict(chip), dict(steel)],
            "overnight": [dict(chip)],
            "select_01": [dict(chip), dict(steel)],
        }
        snap = {"regime": "risk_off", "vix": 28.0, "sox_pct": -3.5, "ixic_pct": -2.8, "us_session": "20260829"}
        apply_us_overnight(results, snap)
        self.assertEqual(results["day_trade"], [])
        self.assertEqual(results["overnight"], [])
        by_id = {x["stock_id"]: x for x in results["select_01"]}
        self.assertTrue(by_id["2330"].get("us_peer_headwind"))
        self.assertFalse(by_id["2002"].get("us_peer_headwind"))
        self.assertEqual(results["select_01"][0]["stock_id"], "2002")
        html = format_us_html(snap, now=datetime(2026, 9, 1, 17, 0, tzinfo=ZoneInfo("America/New_York")))
        self.assertIn("恐慌指數", html)
        self.assertNotIn("當沖／隔日沖今日不列", html)
        payload = format_screening_payload(results, "20260828")
        blob = "\n".join(p["html"] for p in payload)
        self.assertNotIn("美股收盤", blob)
        self.assertNotIn("＝＝當沖", blob)
        self.assertNotIn("＝＝周帶量", blob)
        self.assertTrue(any(x.get("us_risk_off") for x in results["select_01"]))

    def test_caution_drops_chase_and_chip_headwind(self):
        from us_overnight import apply_us_overnight

        results = {
            "day_trade": [
                {"stock_id": "2330", "industry": "半導體業", "chase_warning": False, "q60r": 3},
                {"stock_id": "2303", "industry": "半導體業", "chase_warning": True, "q60r": 4},
                {"stock_id": "2002", "industry": "鋼鐵工業", "chase_warning": False, "q60r": 2},
            ]
        }
        apply_us_overnight(results, {"regime": "caution", "sox_pct": -1.8, "vix": 19})
        ids = [x["stock_id"] for x in results["day_trade"]]
        self.assertEqual(ids, ["2002"])

    def test_sox_dump_filters_chips_only(self):
        from us_overnight import apply_us_overnight, classify_us_regime

        snap = {"regime": "ok", "vix": 15.2, "ixic_pct": -0.5, "sox_pct": -3.5, "tsm_pct": -2.3}
        self.assertEqual(classify_us_regime(snap), "ok")
        results = {
            "day_trade": [
                {"stock_id": "2330", "industry": "半導體業", "chase_warning": False, "q60r": 3},
                {"stock_id": "2002", "industry": "鋼鐵工業", "chase_warning": False, "q60r": 2},
            ],
            "select_01": [
                {"stock_id": "2330", "industry": "半導體業", "chase_warning": False, "q60r": 3},
                {"stock_id": "2002", "industry": "鋼鐵工業", "chase_warning": False, "q60r": 2},
            ],
        }
        apply_us_overnight(results, snap)
        self.assertEqual([x["stock_id"] for x in results["day_trade"]], ["2002"])
        self.assertTrue(results["select_01"][1].get("us_peer_headwind") or results["select_01"][0].get("us_peer_headwind"))
        by_id = {x["stock_id"]: x for x in results["select_01"]}
        self.assertTrue(by_id["2330"].get("us_peer_headwind"))
        self.assertFalse(by_id["2002"].get("us_peer_headwind"))

    def test_tape_phase_ignores_futures_during_cash(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from us_overnight import classify_us_regime, us_tape_phase

        ny = ZoneInfo("America/New_York")
        self.assertEqual(us_tape_phase(datetime(2026, 8, 31, 11, 30, tzinfo=ny)), "regular")
        self.assertEqual(us_tape_phase(datetime(2026, 8, 31, 17, 15, tzinfo=ny)), "post")
        self.assertEqual(us_tape_phase(datetime(2026, 8, 31, 21, 0, tzinfo=ny)), "overnight")
        self.assertEqual(us_tape_phase(datetime(2026, 8, 30, 18, 30, tzinfo=ny)), "overnight")
        tw = datetime(2026, 9, 1, 6, 30, tzinfo=ZoneInfo("Asia/Taipei"))
        self.assertEqual(us_tape_phase(tw), "post")
        self.assertEqual(
            classify_us_regime({"vix": 15.0, "ixic_pct": 0.1, "spx_pct": 0.0, "dji_pct": 0.1, "nq_f_pct": -4.0}),
            "ok",
        )
        self.assertEqual(
            classify_us_regime(
                {
                    "vix": 15.0,
                    "ixic_pct": 0.1,
                    "spx_pct": 0.0,
                    "dji_pct": 0.1,
                    "nq_f_pct": -1.4,
                    "us_phase": "post",
                }
            ),
            "caution",
        )
        self.assertEqual(
            classify_us_regime(
                {
                    "vix": 15.0,
                    "ixic_pct": 0.1,
                    "spx_pct": 0.0,
                    "dji_pct": 0.1,
                    "nq_f_pct": -2.8,
                    "us_phase": "post",
                }
            ),
            "risk_off",
        )

    def test_post_tsm_dump_tags_chips(self):
        from us_overnight import apply_us_overnight

        results = {
            "day_trade": [
                {"stock_id": "2330", "industry": "半導體業", "chase_warning": False, "q60r": 3},
                {"stock_id": "2002", "industry": "鋼鐵工業", "chase_warning": False, "q60r": 2},
            ]
        }
        apply_us_overnight(
            results,
            {
                "regime": "ok",
                "vix": 14.0,
                "ixic_pct": 0.2,
                "tsm_pct": 0.3,
                "tsm_post_pct": -2.4,
                "us_phase": "post",
            },
        )
        self.assertEqual([x["stock_id"] for x in results["day_trade"]], ["2002"])

    def test_drop_alert_only_when_weak(self):
        from us_overnight import format_us_drop_alert, format_us_html, should_alert_us_drop

        flat = {"regime": "ok", "vix": 15.0, "ixic_pct": 0.2, "spx_pct": 0.1, "dji_pct": 0.0}
        self.assertFalse(should_alert_us_drop(flat))
        self.assertFalse(
            should_alert_us_drop({"regime": "caution", "vix": 19.0, "ixic_pct": 0.1, "spx_pct": 0.0, "dji_pct": 0.2})
        )
        dump = {
            "regime": "risk_off",
            "vix": 27.0,
            "ixic_pct": -2.8,
            "spx_pct": -2.1,
            "dji_pct": -1.9,
            "sox_pct": -3.0,
            "nq_f_pct": -3.1,
            "tsm_post_pct": -2.4,
            "us_phase": "post",
            "us_session": "20260831",
        }
        self.assertTrue(should_alert_us_drop(dump))
        html = format_us_drop_alert(dump, now=datetime(2026, 9, 1, 17, 0, tzinfo=ZoneInfo("America/New_York")))
        self.assertIn("一早提醒", html)
        self.assertIn("那斯達克", html)
        self.assertIn("盤後", html)
        self.assertIn("盤後", format_us_html(dump, now=datetime(2026, 9, 1, 17, 0, tzinfo=ZoneInfo("America/New_York"))))
        self.assertTrue(
            should_alert_us_drop(
                {"regime": "ok", "vix": 14.0, "ixic_pct": 0.1, "tsm_pct": 0.2, "tsm_post_pct": -2.2, "us_phase": "post"}
            )
        )

    def test_last_post_bar_skips_cash_session(self):
        from us_overnight import last_post_from_block

        block = {
            "meta": {
                "previousClose": 100.0,
                "currentTradingPeriod": {
                    "regular": {"start": 1000, "end": 2000},
                    "post": {"start": 2000, "end": 3000},
                },
            },
            "timestamp": [1500, 1999, 2000, 2500, 3100],
            "indicators": {"quote": [{"close": [101.0, 102.0, 99.0, 97.5, 50.0]}]},
        }
        got = last_post_from_block(block)
        self.assertAlmostEqual(got["price"], 97.5)
        self.assertAlmostEqual(got["pct"], (97.5 - 102.0) / 102.0 * 100.0)
        self.assertAlmostEqual(got["previous_close"], 102.0)
        cash_only = {
            "meta": {
                "previousClose": 100.0,
                "currentTradingPeriod": {
                    "regular": {"start": 1000, "end": 2000},
                    "post": {"start": 2000, "end": 3000},
                },
            },
            "timestamp": [1500, 1800],
            "indicators": {"quote": [{"close": [101.0, 102.0]}]},
        }
        self.assertIsNone(last_post_from_block(cash_only))


class LiveQuoteLabelTest(unittest.TestCase):
    def test_1330_is_close_not_intraday(self):
        from live_quote import format_mis_clock_line, live_clock_suffix, mis_session_label

        self.assertEqual(mis_session_label("13:30:00"), "收盤")
        self.assertEqual(mis_session_label("13:30"), "收盤")
        self.assertEqual(mis_session_label("14:00:00"), "收盤")
        self.assertEqual(mis_session_label("13:25:18"), "盤中")
        self.assertEqual(mis_session_label("09:01:00"), "盤中")
        self.assertEqual(mis_session_label("08:50:00"), "收盤")
        line = format_mis_clock_line("13:30:00")
        self.assertTrue(line.startswith("收盤"))
        self.assertIn("13:30:00", line)
        self.assertIn("證交所即時", line)
        self.assertNotIn("盤中", line)
        self.assertIn("收盤 13:30", live_clock_suffix(True, "13:30:00"))
        self.assertIn("盤中 13:25", live_clock_suffix(True, "13:25:18"))
        self.assertEqual(live_clock_suffix(False, "13:30:00"), "")


class TelegramAlignTest(unittest.TestCase):
    def test_html_qty_same_width_so_zhang_aligns(self):
        import re
        from tg_layout import html_qty, html_pct

        a = html_qty(12)
        b = html_qty(-1234)
        c = html_qty(10000, signed=False)
        self.assertTrue(a.endswith("張"))
        self.assertTrue(b.endswith("張"))
        self.assertTrue(c.endswith("張"))

        def body(s: str) -> str:
            m = re.search(r"<code>(.*?)</code>", s)
            self.assertIsNotNone(m)
            return m.group(1)

        self.assertEqual(len(body(a)), len(body(b)))
        self.assertEqual(len(body(c)), 9)
        p1 = html_pct(1.2)
        p2 = html_pct(-12.5)
        self.assertTrue(p1.endswith("%"))
        self.assertEqual(len(body(p1)), len(body(p2)))

    def test_html_qty_tight_keeps_zhang_in_same_tag(self):
        from tg_layout import html_pct_tight, html_qty_tight, join_dashed

        q = html_qty_tight(89001)
        self.assertEqual(q, "<code>+89,001張</code>")
        self.assertNotIn("</code>張", q)
        self.assertEqual(html_pct_tight(2.2), "<code>+2.2%</code>")
        dashed = join_dashed("上", "下")
        self.assertIn("┈┈┈", dashed)
        self.assertTrue(dashed.startswith("上"))
        self.assertTrue(dashed.endswith("下"))

    def test_html_holdings_qty_keeps_odd_lots(self):
        from tg_layout import html_holdings_qty

        self.assertEqual(html_holdings_qty(4), "<code>4張</code>")
        self.assertEqual(html_holdings_qty(11), "<code>11張</code>")
        self.assertEqual(html_holdings_qty(0.439), "<code>439股</code>")
        self.assertEqual(html_holdings_qty(0), "<code>0張</code>")
        self.assertNotIn("</code>股", html_holdings_qty(0.439))
        from tg_layout import holdings_qty_text

        self.assertEqual(holdings_qty_text(0.439), "439股")
        self.assertEqual(holdings_qty_text(4), "4張")
        self.assertEqual(holdings_qty_text(1.439), "1張439股")
        self.assertEqual(html_holdings_qty(1.439), "<code>1張439股</code>")
        from tg_layout import holdings_qty_label

        self.assertEqual(holdings_qty_label(4), "張數")
        self.assertEqual(holdings_qty_label(0.439), "股數")
        self.assertEqual(holdings_qty_label(1.439), "數量")

    def test_html_price_and_money_align(self):
        import re
        from tg_layout import html_money, html_price

        def body(s: str) -> str:
            m = re.search(r"<code>(.*?)</code>", s)
            self.assertIsNotNone(m)
            return m.group(1)

        self.assertEqual(len(body(html_price(12.5))), len(body(html_price(1234.5))))
        self.assertEqual(len(body(html_money(500000, signed=False))), len(body(html_money(12, signed=False))))

    def test_num_paren_aligns_and_stays_one_code(self):
        import re
        from tg_layout import html_last_move, html_num_paren, section_eq

        a = html_num_paren("+0", 0.0)
        b = html_num_paren("18.18", -7.0)
        c = html_num_paren("21.11", 8.0)
        self.assertEqual(a.count("<code>"), 1)
        self.assertNotIn("</code>（", a)
        self.assertIn("（+0.0%）", a)
        self.assertIn("（-7.0%）", b)
        ia, ib, ic = a.index("（"), b.index("（"), c.index("（")
        self.assertEqual(ia, ib)
        self.assertEqual(ib, ic)
        move = html_last_move(19.55, 0.15, 0.77)
        self.assertEqual(move.count("<code>"), 1)
        self.assertIn("▲0.15（+0.77%）", move)
        self.assertEqual(section_eq("AI 模擬帳戶"), "<b>== AI 模擬帳戶 ==</b>")
        self.assertEqual(section_eq("我的持股（手記）"), "<b>== 我的持股（手記） ==</b>")

    @unittest.skip("2026-11-17 模擬倉整包拿掉")
    def test_holdings_and_ai_titles_use_eq(self):
        from ai_trader import format_ai_desk_html
        from portfolio_engine import PortfolioEngine
        from wayne_db import ensure_core_schema

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            eng = PortfolioEngine(path)
            mine = eng.format_holdings_html([])
            self.assertIn("== 我的持股（手記） ==", mine)
            ai = format_ai_desk_html(eng, "1001")
            self.assertIn("== AI 模擬帳戶 ==", ai)
            filled = eng.format_holdings_html(
                [{"stock_code": "3703", "stock_name": "欣陸", "shares": 8, "cost_price": 19.55}]
            )
            self.assertIn("== 我的持股（手記） ==", filled)
            self.assertIn("<code>", filled)
            self.assertNotIn("</code>（", filled)
        finally:
            os.remove(path)

    def test_holdings_html_shows_odd_lots_as_shares(self):
        from portfolio_engine import PortfolioEngine
        from wayne_db import ensure_core_schema

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            eng = PortfolioEngine(path)
            html = eng.format_holdings_html(
                [
                    {"stock_code": "3035", "stock_name": "智原", "shares": 4, "cost_price": 196.8},
                    {"stock_code": "6526", "stock_name": "達發", "shares": 0.439, "cost_price": 631.6},
                ],
                quotes_map={
                    "3035": {"close": 179.5, "pct_change": -0.28},
                    "6526": {"close": 635.0, "pct_change": 0.79},
                },
            )
            self.assertIn("<code>4張</code>", html)
            self.assertIn("<code>439股</code>", html)
            self.assertIn("張數", html)
            self.assertIn("股數", html)
            self.assertNotIn("<code>0張</code>", html)
        finally:
            os.remove(path)

    def test_chip_html_does_not_escape_code_tags(self):
        from screening_engine import _chip_html, _stock_card_html

        item = {
            "stock_id": "2330",
            "stock_name": "台積電",
            "close": 100,
            "volume": 12345,
            "pct_change": 1.2,
            "foreign_net": 8000,
            "trust_net": -200,
            "dealer_net": 0,
        }
        chips = _chip_html(item)
        self.assertNotIn("<code>", chips)
        self.assertIn("張", chips)
        self.assertIn("+8,000", chips)
        card = _stock_card_html(item, 1)
        self.assertIn("<code>", card)
        self.assertNotIn("&lt;code&gt;", card)


class DualSessionTest(unittest.TestCase):
    def test_overlap_marks_and_line_share(self):
        from screen_sessions import mark_both_sessions, overlap_ids, save_screen_session
        from screening_engine import format_line_share_text
        from wayne_db import ensure_core_schema

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            eve = {
                "day_trade": [
                    {"stock_id": "2330", "stock_name": "台積電", "close": 100, "hi20_close": 110},
                    {"stock_id": "2002", "stock_name": "中鋼", "close": 30, "hi20_close": 32},
                ]
            }
            morn = {
                "day_trade": [
                    {"stock_id": "2330", "stock_name": "台積電", "close": 100, "hi20_close": 110, "chase_warning": False},
                    {"stock_id": "2303", "stock_name": "聯電", "close": 50, "hi20_close": 51, "chase_warning": True},
                ]
            }
            save_screen_session(path, "20260828", "evening", eve)
            save_screen_session(path, "20260828", "morning", morn)
            both = overlap_ids(path, "20260828")
            self.assertEqual(both, {"2330"})
            mark_both_sessions(morn, both)
            self.assertTrue(morn["day_trade"][0].get("both_sessions"))
            self.assertEqual(morn["day_trade"][0]["stock_id"], "2330")
            line = format_line_share_text(morn, "20260828", session_plain="今早 06:30")
            self.assertIn("雙時段", line)
            self.assertIn("2330", line)
            self.assertNotIn("tw.stock.yahoo.com/quote/2330", line)
        finally:
            os.remove(path)

    def test_midday_classify_uses_high_low_card(self):
        from midday_review import classify_row, format_midday_line

        row = {"hi20_close": 120.0, "entry_price": 99.0}
        self.assertEqual(classify_row(row, {"close": 97}), "ok")
        self.assertEqual(classify_row(row, {"close": 119}), "chase")
        self.assertEqual(classify_row(row, {"close": 100}), "above_entry")
        text = format_midday_line("20260828", {"ok": ["2330 台積電　現在 97　今早 96　比今早 +1 元（+1.0%）"], "chase": [], "above_entry": [], "no_quote": []})
        self.assertIn("現在還能看", text)
        self.assertIn("現在要做的事", text)
        self.assertIn("06:30", text)
        self.assertNotIn("LINE", text)
        self.assertNotIn("轉貼", text)

    def test_job_kind_evening_and_midday(self):
        from config import job_kind

        old = os.environ.get("WAYNE_JOB")
        try:
            os.environ["WAYNE_JOB"] = "midday_review"
            self.assertEqual(job_kind([]), "midday_review")
            os.environ["WAYNE_JOB"] = "evening_screen"
            self.assertEqual(job_kind([]), "evening_screen")
        finally:
            if old is None:
                os.environ.pop("WAYNE_JOB", None)
            else:
                os.environ["WAYNE_JOB"] = old


class LookupCardTest(unittest.TestCase):
    def test_horizon_low_cells_order(self):
        from wayne_navigator import horizon_low_cells

        cells = horizon_low_cells(
            {
                "l120": 70,
                "dist_l120": 1.0,
                "l240": 60,
                "dist_l240": 10.0,
                "l480": 50,
                "dist_l480": 20.0,
            }
        )
        self.assertEqual([c[0] for c in cells], ["120低", "240低", "480低"])
        self.assertEqual(cells[0][1], 70.0)
        skip_nan = horizon_low_cells(
            {
                "l120": 1256.63,
                "dist_l120": 24.5,
                "l240": 1256.63,
                "dist_l240": 24.5,
                "l480": float("nan"),
                "dist_l480": float("nan"),
            }
        )
        self.assertEqual([c[0] for c in skip_nan], ["120低", "240低"])

    def test_fmt_dist_never_prints_nan(self):
        from wayne_navigator import _fmt_dist, _fmt_dist_short

        self.assertNotIn("nan", _fmt_dist(float("nan")).lower())
        self.assertNotIn("nan", _fmt_dist_short(float("nan")).lower())
        self.assertEqual(_fmt_dist(None), "—")
        self.assertEqual(_fmt_dist_short(24.5), "+24.5%")

    def test_label_and_value_never_collide_on_one_row(self):
        import matplotlib

        matplotlib.use("Agg")
        from wayne_navigator import _text_w, fit_label_value

        row_w, fig_w, gap = 91.6, 4.62, 5.5
        cases = [
            (["距120／240／480低", "距長期低"], "+237.0%　+563.0%　+836.3%"),
            (["距120／240／480低", "距長期低"], "+1237.0%　+5563.0%　+8836.3%"),
            ("距20日高（賣壓）", "+0.0%"),
            ("月／季空間", "42%　／　157%"),
        ]
        for labels, value in cases:
            with self.subTest(value=value):
                label, fa, fb = fit_label_value(labels, value, row_w, fig_w, gap=gap)
                used = (_text_w(label, fa, fig_w, 800)
                        + _text_w(value, fb, fig_w, 800))
                self.assertLessEqual(used + gap, row_w + 0.01)
                self.assertGreaterEqual(fb, 9.5)

    def test_nav_arrow_contrasts_pastel_bands(self):
        from wayne_navigator import _NAV_TONE, _nav_tone, _wcag

        h20, l20 = 100.0, 60.0
        # 淡底深尖像溫度計；壓在帶上改用尖端墨水。淡底不能跟 20 高粉紅帶同一碼。
        self.assertEqual(_nav_tone("h20_near", 105.0, h20, l20), _NAV_TONE["h20_near"][1])
        self.assertEqual(_nav_tone("h20_near", 80.0, h20, l20), _NAV_TONE["h20_near"][0])
        self.assertEqual(_nav_tone("l20_near", 55.0, h20, l20), _NAV_TONE["l20_near"][1])
        self.assertEqual(_nav_tone("l20_near", 80.0, h20, l20), _NAV_TONE["l20_near"][0])
        for kind, band in (("h20_near", "#F8BBD0"), ("l20_near", "#C8E6C9"), ("h20", "#F8BBD0")):
            with self.subTest(kind=kind):
                light, dark = _NAV_TONE[kind]
                self.assertGreater(_wcag(dark, band), _wcag(light, band))
                self.assertGreaterEqual(_wcag(dark, band), 3.0)
        hi_face = _NAV_TONE["h20"][0].upper()
        self.assertNotEqual(hi_face[:3], "#F8")
        self.assertNotEqual(hi_face[:3], "#EC")
        hi_ink = _NAV_TONE["h20"][1].upper()
        self.assertTrue(hi_ink.startswith("#6A") or hi_ink.startswith("#4A") or hi_ink.startswith("#7B"))

    def test_card_white_text_backgrounds_have_enough_contrast(self):
        from wayne_navigator import _CARD, _wcag

        for key in ("pill_hi", "pill_lo", "tag", "navy"):
            with self.subTest(key=key):
                self.assertGreaterEqual(_wcag("#FFFFFF", _CARD[key]), 4.5)
        from wayne_navigator import _fg_on_panel, profit_cell_style

        bg, fg = profit_cell_style(66.6, None, _CARD["white"])
        self.assertEqual(fg, _CARD["white"])
        shown = _fg_on_panel(fg, bg)
        self.assertGreaterEqual(_wcag(shown, "#FFFFFF"), 4.5)

    def test_profit_cell_uses_low_palette_not_hardcoded_pink(self):
        import inspect

        from wayne_navigator import (
            _CARD,
            alert_cell_style,
            bias_cell_style,
            hl_cell_style,
            price_cell_style,
            profit_cell_style,
            render_decision_card_png,
            temp_cell_style,
            vol_rank_cell_style,
        )

        bg0, fg0 = profit_cell_style(0.0, None, _CARD["white"])
        # 貼零：深綠底＋白字（對比清楚）
        self.assertEqual(bg0, _CARD["pill_lo"])
        self.assertEqual(fg0, _CARD["white"])
        bg_leave, fg_leave = profit_cell_style(0.9, 0.0, _CARD["white"])
        self.assertEqual(bg_leave, _CARD["lo_hit_fill"])
        self.assertEqual(fg_leave, _CARD["up"])
        bg_point, fg_point = profit_cell_style(0.3, 1.5, _CARD["white"])
        self.assertEqual(bg_point, _CARD["lo_hit_fill"])
        self.assertEqual(fg_point, _CARD["up"])
        from wayne_navigator import _profit_heat_draw

        heat03, _ = _profit_heat_draw(0.3, 1.5, _CARD["white"])
        self.assertEqual(heat03, _CARD["lo_hit_fill"])
        heat00, _ = _profit_heat_draw(0.0, 0.3, _CARD["white"])
        self.assertEqual(heat00, _CARD["pill_lo"])
        bg_run, fg_run = profit_cell_style(1.5, 0.9, _CARD["white"])
        self.assertEqual(bg_run, _CARD["white"])
        self.assertEqual(fg_run, _CARD["up"])
        self.assertNotEqual(bg_run, _CARD["hi_fill"])
        heat15, _ = _profit_heat_draw(1.5, 0.9, _CARD["white"])
        # 1%～未滿 8%：極淡粉連續（讀起來較順），不是死白、也不是高檔 hi_fill
        self.assertNotEqual(heat15.lower(), _CARD["white"].lower())
        self.assertNotEqual(heat15.lower(), _CARD["hi_fill"].lower())
        heat24, _ = _profit_heat_draw(2.4, 0.3, _CARD["white"])
        self.assertNotEqual(heat24.lower(), _CARD["white"].lower())
        # 2.4% 應比 1.5% 略深（同段淡粉漸層）
        self.assertNotEqual(heat24.lower(), heat15.lower())
        heat22, _ = _profit_heat_draw(22.1, None, _CARD["white"])
        self.assertNotEqual(heat22.lower(), _CARD["white"].lower())
        self.assertNotEqual(heat22.lower(), "#fff0ff")
        heat08, _ = _profit_heat_draw(8.0, None, _CARD["white"])
        # 22% 要比剛滿 8% 更深，不能熱圖往白洗。
        self.assertNotEqual(heat22.lower(), heat08.lower())
        from wayne_navigator import _vol_heat_draw

        vol94, _ = _vol_heat_draw(94, _CARD["white"])
        self.assertEqual(vol94, _CARD["white"])
        vol2, _ = _vol_heat_draw(2, _CARD["white"])
        self.assertNotEqual(vol2, _CARD["white"])
        self.assertEqual(hl_cell_style("20低", _CARD["white"])[0], _CARD["lo_fill"])
        self.assertEqual(hl_cell_style("10高", _CARD["white"])[0], _CARD["hi_fill"])
        # 預警綠／粉階：60低／K20低中綠、其餘低檔淺綠；最高價最深、K20高中粉、其餘高檔淡粉
        self.assertEqual(alert_cell_style("K20低", _CARD["white"])[0].lower(), "#81c784")
        self.assertEqual(alert_cell_style("10低", _CARD["white"])[0].lower(), "#c8e6c9")
        self.assertEqual(alert_cell_style("20高", _CARD["white"])[0].lower(), "#fce4ec")
        self.assertEqual(alert_cell_style("K20高", _CARD["white"])[0].lower(), "#f48fb1")
        self.assertEqual(alert_cell_style("最高價", _CARD["white"])[0], _CARD["pill_hi"])
        self.assertEqual(alert_cell_style("No", _CARD["white"])[0], _CARD["white"])
        self.assertEqual(temp_cell_style(76, _CARD["white"])[0], _CARD["temp_hot_bg"])
        self.assertEqual(temp_cell_style(36, _CARD["white"])[0], _CARD["lo_fill"])
        self.assertNotEqual(temp_cell_style(36, _CARD["white"])[0], _CARD["temp_hot_bg"])
        self.assertEqual(temp_cell_style(2.5, _CARD["white"])[0], _CARD["lo_fill"])
        # 120日量前10：連續熱圖，第5名中粉、第1名最深
        vol5_bg, vol5_fg = vol_rank_cell_style(5, _CARD["white"])
        vol1_bg, _ = vol_rank_cell_style(1, _CARD["white"])
        vol10_bg, _ = vol_rank_cell_style(10, _CARD["white"])
        self.assertNotEqual(vol5_bg.lower(), _CARD["white"].lower())
        self.assertNotEqual(vol1_bg.lower(), vol10_bg.lower())
        self.assertNotEqual(vol5_bg.lower(), vol1_bg.lower())
        self.assertEqual(bias_cell_style(1.2, _CARD["white"])[0], _CARD["white"])
        self.assertEqual(bias_cell_style(1.2, _CARD["white"])[1], _CARD["up"])
        self.assertEqual(bias_cell_style(-2.0, _CARD["white"])[1], _CARD["down"])
        self.assertEqual(bias_cell_style(0.0, _CARD["white"])[1], _CARD["down"])
        from wayne_navigator import ink_on_fill, signed_pct_ink

        self.assertEqual(signed_pct_ink(3.9), _CARD["up"])
        self.assertEqual(signed_pct_ink(-1.2), _CARD["down"])
        self.assertEqual(signed_pct_ink(0.0), _CARD["down"])
        self.assertEqual(ink_on_fill(_CARD["up"], "#FCE4EC"), _CARD["up"])
        self.assertEqual(ink_on_fill(_CARD["up"], "#EC407A"), _CARD["white"])
        self.assertEqual(ink_on_fill(_CARD["up"], _CARD["pill_hi"]), _CARD["white"])
        self.assertEqual(price_cell_style("5低", _CARD["white"])[0], _CARD["white"])
        # 股價格：最高價也不染底；只有呼叫端漲跌停整格才上色
        self.assertEqual(price_cell_style("20高", _CARD["white"], "最高價")[0], _CARD["white"])
        from wayne_navigator import temp_trend_cell_style

        self.assertEqual(temp_trend_cell_style("No", _CARD["white"])[0], _CARD["white"])
        self.assertEqual(temp_trend_cell_style("—", _CARD["white"])[0], _CARD["white"])
        # 降溫淺綠、最低溫／最高溫更深，不能同一色階
        self.assertEqual(temp_trend_cell_style("降溫", _CARD["white"])[0].lower(), "#c8e6c9")
        self.assertEqual(temp_trend_cell_style("最低溫", _CARD["white"])[0], _CARD["pill_lo"])
        self.assertEqual(temp_trend_cell_style("最高溫", _CARD["white"])[0], _CARD["pill_hi"])
        heat63, ink63 = _profit_heat_draw(63.5, None, _CARD["white"])
        heat115, ink115 = _profit_heat_draw(115.4, None, _CARD["white"])
        self.assertNotEqual(heat63.lower(), heat115.lower())
        # 深底白字：高獲利深紫紅 → 白字
        from wayne_navigator import cell_ink_on_wash, _WASH_WHITE_INK_LUM, _lum

        self.assertLess(_lum(_CARD["pill_hi"]), _WASH_WHITE_INK_LUM)
        self.assertEqual(cell_ink_on_wash(_CARD["pill_hi"], _CARD["up"]), _CARD["white"])
        self.assertEqual(ink115, _CARD["white"])
        src = inspect.getsource(render_decision_card_png)
        self.assertIn("profit_cell_style", src)
        self.assertIn("display_alert_cell", src)
        self.assertIn("vol_rank_cell_style", src)
        self.assertIn("wash_signal_cols = {2, 3, 4, 5}", src)
        self.assertNotIn("pill_cols = {2, 3, 4, 5}", src)
        self.assertNotIn("_paint_limit_square_center", src)
        self.assertIn("limit_chip", src)
        self.assertIn("peak_wash", src)
        self.assertIn("_temp_heat_draw", src)
        self.assertIn("_cell_wash", src)
        src_heat = inspect.getsource(_profit_heat_draw)
        self.assertIn("lo_fill", src_heat)
        self.assertIn("lo_hit_fill", src_heat)
        self.assertNotIn("買低賣高決策卡", src)
        self.assertNotIn("#FBEAF1", src)
        self.assertNotIn("row_i % 2", src)
        from wayne_navigator import _cell_wash

        wash = inspect.getsource(_cell_wash)
        self.assertNotIn("0.55", wash)
        self.assertIn("facecolor=c", wash)

    def test_profit_zero_band_green_is_painted_on_card_png(self):
        """0.0%／0.3% 必須畫上綠底（作者卡同一套），不能只改字色。"""
        import tempfile

        import matplotlib

        matplotlib.use("Agg")
        import pandas as pd
        from PIL import Image

        from wayne_navigator import _CARD, render_decision_card_png

        def rgb(hex_s):
            h = hex_s.lstrip("#")
            return tuple(int(h[i : i + 2], 16) for i in range(0, 6, 2))

        def count_near(im, target, tol=22):
            px = list(im.getdata())
            n = 0
            for p in px[::3]:
                if all(abs(int(a) - int(b)) <= tol for a, b in zip(p[:3], target)):
                    n += 1
            return n

        def row(date, profit, alert="No"):
            return {
                "date": date,
                "close": 59.6,
                "獲利": f"{profit:.1f}%",
                "高低": "No",
                "預警": alert,
                "溫度計": "2.5 °C",
                "月乖離": "-1.0%",
                "profit_pct": profit,
                "bias_monthly": -1.0,
                "vol_rank_120": 40,
                "120日量": "第 40 名",
                "升降": "No",
                "升降註": "",
            }

        card = {
            "stock_id": "4915",
            "stock_name": "致伸",
            "close": 60.8,
            "change_pct": 2.01,
            "h10": 60.8,
            "dist_h10": 0.0,
            "h20": 60.9,
            "dist_h20": -0.2,
            "h60": 77.5,
            "dist_h60": -27.5,
            "l10": 59.4,
            "dist_l10": 2.4,
            "l20": 59.4,
            "dist_l20": 2.4,
            "l60": 59.4,
            "dist_l60": 2.4,
            "space_20": 2.5,
            "space_60": 30.5,
            "ma60s": 0.0,
            "qty60": 2000,
            "badges": [],
            "stance": "今天先看表，先等",
            "stance_kind": "wait",
            "table": pd.DataFrame(
                [
                    row("20260904", 2.4, "10高"),
                    row("20260903", 0.3, "K20高"),
                    row("20260831", 0.0, "60低"),
                ]
            ),
        }
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            out = render_decision_card_png(card, path)
            with Image.open(out) as im:
                im = im.convert("RGB")
                self.assertGreater(count_near(im, rgb(_CARD["lo_hit_fill"])), 80)
                # 貼零 0.0% 用 pill_lo 深綠（深底白字），不是淺 lo_fill
                self.assertGreater(count_near(im, rgb(_CARD["pill_lo"])), 40)
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_card_bold_and_body_use_different_font_weights(self):
        from wayne_navigator import _weight_step

        self.assertGreater(_weight_step("heavy" and 900), _weight_step(500))
        self.assertEqual(_weight_step(800), _weight_step(900))
        self.assertEqual(_weight_step(700), _weight_step(500))
        # 可變字型預設是 Thin，實際畫圖要用壓出來的靜態字重，不能落回 100。
        self.assertGreaterEqual(_weight_step(500), 400)

    def test_fp_static_files_do_not_warn_missing_weight(self):
        import warnings

        from wayne_navigator import _fp

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            body = _fp(12, "normal")
            bold = _fp(18, "bold")
        msgs = [str(w.message) for w in caught]
        self.assertFalse(any("Failed to find font weight" in m for m in msgs), msgs)
        self.assertTrue(body.get_file())
        self.assertTrue(bold.get_file())
        self.assertNotEqual(body.get_file(), bold.get_file())

    def test_chips_table_cols_share_font_and_fit_span(self):
        import matplotlib

        matplotlib.use("Agg")
        from chips import fit_table_cols
        from wayne_navigator import _CARD, _text_w

        headers = ["日期", "收盤", "量", "外資", "投信", "自營", "法人超", "超比", "10日累"]
        col_vals = [
            ["8/31", "8/28"],
            ["1,234.00", "12.50"],
            ["169,523", "12"],
            ["+10,702", "+4"],
            ["+1,266", "0"],
            ["-974,321", "+1"],
            ["+13,009", "-6"],
            ["+7.7%", "-0.1%"],
            ["+63,634", "+12"],
        ]
        fig_w, span = 7.2, 95.2
        xs, body_fs, _hdr_fs = fit_table_cols(headers, col_vals, fig_w, span)
        self.assertEqual(len(xs), 10)
        self.assertAlmostEqual(xs[-1], span, delta=0.05)
        self.assertGreaterEqual(body_fs, 9.0)
        # 最寬那欄（自營 -974,321）仍放得進自己的格子，不會吃隔壁。
        i = headers.index("自營")
        w = xs[i + 1] - xs[i]
        self.assertLessEqual(_text_w("-974,321", body_fs, fig_w, 800) + 2.4, w + 0.05)
        for key in ("hi_fill", "lo_fill", "tbl_hdr", "navy"):
            self.assertIn(key, _CARD)

    def test_chips_png_from_rows(self):
        import os
        import tempfile

        import matplotlib

        matplotlib.use("Agg")
        from chips import render_chips_png

        rows = [
            {
                "date": "20260831",
                "stock_name": "南亞",
                "close": 242.5,
                "volume": 169523,
                "foreign_net": 10702,
                "trust_net": 1266,
                "dealer_net": 1041,
                "three_net": 13009,
                "ratio_pct": 7.7,
                "acc_10d": 63634,
            },
            {
                "date": "20260828",
                "stock_name": "南亞",
                "close": 220.5,
                "volume": 12,
                "foreign_net": -10,
                "trust_net": 0,
                "dealer_net": 4,
                "three_net": -6,
                "ratio_pct": -0.1,
                "acc_10d": 12,
            },
        ]
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            out = render_chips_png(rows, path, stock_id="1303")
            self.assertTrue(out)
            self.assertGreater(os.path.getsize(out), 8000)
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_decision_card_png_with_long_lows(self):
        import tempfile

        import matplotlib

        matplotlib.use("Agg")
        import pandas as pd

        from wayne_navigator import render_decision_card_png

        table = pd.DataFrame(
            [
                {
                    "date": "20260828",
                    "close": 51.0,
                    "獲利": "2.0%",
                    "高低": "No",
                    "預警": "No",
                    "溫度計": "55.0 °C",
                    "月乖離": "+1.0%",
                    "profit_pct": 2.0,
                    "bias_monthly": 1.0,
                    "vol_rank_120": 20,
                    "120日量": "第 20 名",
                }
            ]
        )
        card = {
            "stock_id": "2330",
            "stock_name": "台積電",
            "close": 51.0,
            "change_pct": 1.2,
            "h10": 55,
            "dist_h10": -7.3,
            "h20": 56,
            "dist_h20": -8.9,
            "h60": 60,
            "dist_h60": -15.0,
            "l10": 50,
            "dist_l10": 2.0,
            "l20": 49,
            "dist_l20": 4.1,
            "l60": 48,
            "dist_l60": 6.3,
            "l120": 50.5,
            "dist_l120": 1.0,
            "l240": 45,
            "dist_l240": 13.3,
            "l480": 40,
            "dist_l480": 27.5,
            "space_20": 14,
            "space_60": 25,
            "ma60s": 0.5,
            "qty60": 20000,
            "badges": ["近120日低"],
            "table": table,
        }
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            out = render_decision_card_png(card, path)
            self.assertTrue(out)
            self.assertGreater(os.path.getsize(out), 8000)
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_decision_card_png_hi_dpi_and_right_edge(self):
        import tempfile

        import matplotlib

        matplotlib.use("Agg")
        import pandas as pd
        from PIL import Image

        from wayne_navigator import (
            CARD_PNG_DPI,
            GLANCE_PNG_DPI,
            _paint_lr_box,
            render_decision_card_png,
            render_first_glance_png,
        )

        self.assertGreaterEqual(CARD_PNG_DPI, 200)
        self.assertLessEqual(CARD_PNG_DPI, 220)
        self.assertEqual(GLANCE_PNG_DPI, CARD_PNG_DPI)
        self.assertGreaterEqual(GLANCE_PNG_DPI, 200)
        table = pd.DataFrame(
            [
                {
                    "date": "20260828",
                    "close": 51.0,
                    "獲利": "2.0%",
                    "高低": "No",
                    "預警": "No",
                    "溫度計": "55.0 °C",
                    "月乖離": "+1.0%",
                    "profit_pct": 2.0,
                    "bias_monthly": 1.0,
                    "vol_rank_120": 20,
                    "120日量": "第 20 名",
                    "升降": "升溫",
                    "升降註": "",
                }
            ]
        )
        card = {
            "stock_id": "2330",
            "stock_name": "台積電",
            "next_event": "3天後除息",
            "close": 51.0,
            "change_pct": 1.2,
            "prev_close": 50.4,
            "open": 50.5,
            "high": 51.2,
            "low": 50.1,
            "h10": 55,
            "dist_h10": -7.3,
            "h20": 56,
            "dist_h20": -8.9,
            "h60": 60,
            "dist_h60": -15.0,
            "l10": 50,
            "dist_l10": 2.0,
            "l20": 49,
            "dist_l20": 4.1,
            "l60": 48,
            "dist_l60": 6.3,
            "space_20": 14,
            "space_60": 25,
            "ma60s": 0.5,
            "qty60": 20000,
            "stance": "等待・按表操課",
            "badges": ["整理格局"],
            "table": table,
        }
        import inspect

        from wayne_navigator import _paint_close_right, _paint_title_stamp, session_price_label

        src = inspect.getsource(render_decision_card_png)
        self.assertIn("pad_x + 3.2", src)
        self.assertIn("_paint_title_stamp", src)
        self.assertIn('ha="right"', inspect.getsource(_paint_title_stamp))
        self.assertNotIn("_draw_mini_candle", inspect.getsource(_paint_title_stamp))
        close_src = inspect.getsource(_paint_close_right)
        self.assertIn("_draw_mini_candle", close_src)
        self.assertIn("session_price_label", close_src)
        self.assertIn("今K", close_src)
        self.assertIn("較昨日", close_src)
        self.assertIn("現價", inspect.getsource(session_price_label))
        self.assertIn("收盤", inspect.getsource(session_price_label))
        box_src = inspect.getsource(render_decision_card_png)
        self.assertIn("左標籤細字", box_src)
        self.assertIn("右兩行價格", box_src)
        self.assertIn("_paint_lr_box", box_src)
        lr_src = inspect.getsource(_paint_lr_box)
        self.assertIn("_LR_PRIM_DY", lr_src)
        self.assertIn("_LR_SEC_DY", lr_src)
        self.assertIn('ha="left"', lr_src)
        self.assertIn('ha="right"', lr_src)
        glance_src = inspect.getsource(render_first_glance_png)
        self.assertIn("_paint_lr_box", glance_src)
        self.assertIn("_vol_rank_lr_lines", glance_src)
        glance_src = inspect.getsource(render_first_glance_png)
        self.assertIn("_paint_title_stamp", glance_src)
        self.assertIn("floor = 12.0", glance_src)
        self.assertNotIn("floor=8.0", glance_src)
        self.assertNotIn("_paint_nav_on_axes", glance_src)
        self.assertNotIn("compact=True", glance_src)
        self.assertNotIn("_draw_mini_candle", glance_src)
        self.assertIn("linewidth=1.1", glance_src)
        self.assertNotIn("獲利（近60曆日低）", glance_src)
        self.assertIn("日曆天", glance_src)
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        gfd, gpath = tempfile.mkstemp(suffix=".png")
        os.close(gfd)
        try:
            out = render_decision_card_png(card, path)
            self.assertTrue(out)
            with Image.open(out) as im:
                self.assertGreaterEqual(im.size[0], 1500)
            gout = render_first_glance_png("2330", card, {}, gpath)
            self.assertTrue(gout)
            with Image.open(gout) as gim:
                self.assertGreaterEqual(gim.size[0], 1500)
                self.assertEqual(gim.size[0], int(round(7.1 * GLANCE_PNG_DPI)))
                self.assertLess(sum(gim.size), 10000)
        finally:
            if os.path.exists(path):
                os.remove(path)
            if os.path.exists(gpath):
                os.remove(gpath)

    def test_decision_card_png_one_row_not_stretched(self):
        import tempfile

        import matplotlib

        matplotlib.use("Agg")
        import pandas as pd
        from PIL import Image

        from wayne_navigator import CARD_PNG_DPI, render_decision_card_png

        def row(date):
            return {
                "date": date,
                "close": 51.0,
                "獲利": "2.0%",
                "高低": "No",
                "預警": "No",
                "溫度計": "55.0 °C",
                "月乖離": "+1.0%",
                "profit_pct": 2.0,
                "bias_monthly": 1.0,
                "vol_rank_120": 20,
                "120日量": "第 20 名",
            }

        card = {
            "stock_id": "2330",
            "stock_name": "台積電",
            "close": 51.0,
            "change_pct": 1.2,
            "h10": 55,
            "dist_h10": -7.3,
            "h20": 56,
            "dist_h20": -8.9,
            "h60": 60,
            "dist_h60": -15.0,
            "l10": 50,
            "dist_l10": 2.0,
            "l20": 49,
            "dist_l20": 4.1,
            "l60": 48,
            "dist_l60": 6.3,
            "l120": 50.5,
            "dist_l120": 1.0,
            "l240": 45,
            "dist_l240": 13.3,
            "l480": 40,
            "dist_l480": 27.5,
            "space_20": 14,
            "space_60": 25,
            "ma60s": 0.5,
            "qty60": 20000,
            "badges": ["近120日低"],
        }
        dates = [
            "20260819",
            "20260820",
            "20260821",
            "20260822",
            "20260825",
            "20260826",
            "20260827",
            "20260828",
        ]
        long_dates = [f"202607{d:02d}" for d in range(1, 21)]
        paths, heights = [], []
        try:
            for tbl in (
                pd.DataFrame([row("20260828")]),
                pd.DataFrame([row(d) for d in dates]),
                pd.DataFrame([row(d) for d in long_dates]),
            ):
                fd, path = tempfile.mkstemp(suffix=".png")
                os.close(fd)
                paths.append(path)
                card["table"] = tbl
                render_decision_card_png(card, path)
                with Image.open(path) as im:
                    heights.append(im.size[1])
            h1, h8, h20 = heights
            # 列高固定：加幾列就長幾列的高度，1 列不會被拉滿整頁。上限跟繪圖 DPI 走，不准為了過測把畫質拉低。
            per_row = (h8 - h1) / 7.0
            self.assertGreater(per_row, 20)
            self.assertLess(per_row, CARD_PNG_DPI * 0.5)
            self.assertAlmostEqual((h20 - h8) / 12.0, per_row, delta=2.0)
            overhead = h1 - per_row
            self.assertGreater(overhead, per_row * 8)
        finally:
            for path in paths:
                if os.path.exists(path):
                    os.remove(path)

    def test_mis_quote_cache_hits_once(self):
        import live_quote

        calls = []

        class FakeResp:
            status_code = 200

            def json(self):
                return {
                    "msgArray": [
                        {
                            "c": "2330",
                            "n": "台積電",
                            "z": "100",
                            "y": "99",
                            "o": "99",
                            "h": "101",
                            "l": "98",
                            "v": "1",
                            "t": "13:00",
                            "b": "",
                            "a": "",
                        }
                    ]
                }

        def fake_get(*_a, **_k):
            calls.append(1)
            return FakeResp()

        old = live_quote._SESSION.get
        live_quote._SESSION.get = fake_get
        with live_quote._QUOTE_LOCK:
            live_quote._QUOTE_CACHE.clear()
        try:
            a = live_quote.fetch_mis_quote("2330", "TW")
            b = live_quote.fetch_mis_quote("2330", "TW")
            self.assertEqual(len(calls), 1)
            self.assertEqual(a["close"], b["close"])
            self.assertEqual(float(a["close"]), 100.0)
            self.assertEqual(a["change"], 1.0)
        finally:
            live_quote._SESSION.get = old
            with live_quote._QUOTE_LOCK:
                live_quote._QUOTE_CACHE.clear()

    def test_stock_btn_shows_code_and_name(self):
        from tg_layout import stock_btn_label

        self.assertEqual(stock_btn_label("2330", "台積電"), "2330 台積電")
        self.assertNotIn("看這檔", stock_btn_label("2303", "聯電"))

    def test_html_move_shows_dollars_like_yahoo(self):
        from tg_layout import html_move, price_change

        down = html_move(-5.50, -3.05)
        self.assertIn("▼", down)
        self.assertIn("5.50", down)
        self.assertIn("-3.05%", down)
        up = html_move(5.50, 3.05)
        self.assertIn("▲", up)
        self.assertIn("+3.05%", up)
        self.assertEqual(price_change(175.0, -3.05, yesterday=180.5), -5.5)
        self.assertAlmostEqual(price_change(175.0, -3.05), -5.5, places=1)

    def test_chips_image_does_not_fetch_t86(self):
        import chips

        seen = {}

        def fake_load(*_a, **k):
            seen.update(k)
            return []

        old = chips.load_major_player_rows
        chips.load_major_player_rows = fake_load
        try:
            out = chips.generate_chips_image("2330", "missing.db", "/tmp/no_chips.png")
            self.assertEqual(out, "")
            self.assertIs(seen.get("allow_fetch"), False)
        finally:
            chips.load_major_player_rows = old

    def test_screen_ma60_cross_and_bounce(self):
        import pandas as pd
        from screening_engine import ScreeningEngine, format_line_share_text

        def bars(closes):
            from datetime import datetime, timedelta

            rows = []
            start = datetime(2026, 1, 5)
            for i, c in enumerate(closes):
                prev = closes[i - 1] if i else c
                pct = round((c - prev) / prev * 100.0, 2) if prev else 0
                d = (start + timedelta(days=i)).strftime("%Y%m%d")
                rows.append(
                    {
                        "date": d,
                        "stock_id": "2330",
                        "stock_name": "台積電",
                        "market": "TW",
                        "open": c - 0.2,
                        "high": c + 1,
                        "low": c - 1,
                        "close": c,
                        "volume": 8000,
                        "turnover_k": 80000,
                        "pct_change": pct,
                        "avg_price": c,
                        "foreign_net": 0,
                        "trust_net": 0,
                        "dealer_net": 0,
                    }
                )
            return pd.DataFrame(rows)

        engine = ScreeningEngine(db_path=":memory:")
        # 前段在季線下，最後一根站上
        cross = [90.0] * 68 + [88.0, 96.0]
        out = engine.execute_all_strategies({"2330": bars(cross)})
        self.assertTrue(out["select_02"])
        line = format_line_share_text(out, "20260828")
        self.assertNotIn("站上季線", line)
        self.assertNotIn("半年高", line)
        self.assertNotIn("兩年高", line)

        bounce = [100.0] * 50 + [88.0] * 18 + [90.0]
        out2 = engine.execute_all_strategies({"2330": bars(bounce)})
        self.assertEqual(out2["select_03"], [])  # 月線下反彈＝空頭，止跌也不收

        # 高低卡獲利：昨收貼近 60 曆日低（≈0.0%），今日剛轉正且 ≤2.5%
        leave = [50.0] * 40 + [50.0, 50.4]
        out3 = engine.execute_all_strategies({"2330": bars(leave)})
        self.assertTrue(out3["leave_zero"])
        self.assertLessEqual(out3["leave_zero"][0].get("profit") or 99, 5.0)
        self.assertGreater(out3["leave_zero"][0].get("profit") or 0, 0.05)

        # 已漲 5%+ 不應進起漲
        chased = [50.0] * 40 + [50.0, 52.6]
        out4 = engine.execute_all_strategies({"2330": bars(chased)})
        self.assertEqual(out4["leave_zero"], [])

    def test_leave_zero_excludes_obvious_downtrend(self):
        import pandas as pd
        from screening_engine import ScreeningEngine, _leave_zero_profit_ok, _leave_zero_trend_ok

        def mini_df(prev_close: float, close: float, *, flat: float = 50.0) -> pd.DataFrame:
            from datetime import datetime, timedelta

            closes = [flat] * 40 + [prev_close, close]
            start = datetime(2026, 1, 5)
            rows = []
            for i, c in enumerate(closes):
                rows.append(
                    {
                        "date": (start + timedelta(days=i)).strftime("%Y%m%d"),
                        "close": c,
                    }
                )
            return pd.DataFrame(rows)

        self.assertTrue(
            _leave_zero_profit_ok(mini_df(50.0, 50.8), {"profit_pct": 1.6})
        )
        self.assertTrue(
            _leave_zero_profit_ok(mini_df(50.05, 50.65), {"profit_pct": 1.2})
        )  # 昨 60低 + 今脫離 → 雙綠脫離
        self.assertFalse(
            _leave_zero_profit_ok(mini_df(51.0, 51.8), {"profit_pct": 1.5})
        )
        self.assertFalse(
            _leave_zero_profit_ok(mini_df(50.0, 52.6), {"profit_pct": 5.2})
        )

        self.assertTrue(
            _leave_zero_trend_ok(
                {"close": 100, "ma20": 95, "ma60": 90, "low20": 88, "d20": 5, "pct_change": 2.0}
            )
        )
        self.assertTrue(
            _leave_zero_trend_ok(
                {
                    "close": 100,
                    "ma20": 95,
                    "ma60": 90,
                    "low20": 88,
                    "d20": 5,
                    "pct_change": 2.0,
                    "monthly_stage_kind": "up",
                }
            )
        )
        self.assertFalse(
            _leave_zero_trend_ok(
                {
                    "close": 100,
                    "ma20": 95,
                    "ma60": 90,
                    "low20": 88,
                    "d20": 5,
                    "pct_change": 2.0,
                    "monthly_stage_kind": "down",
                }
            )
        )
        self.assertFalse(
            _leave_zero_trend_ok(
                {
                    "close": 102,
                    "ma20": 95,
                    "ma60": 110,
                    "low20": 88,
                    "d20": 5,
                    "pct_change": 2.0,
                }
            )
        )  # 只站上月線、季線仍在上＝空頭反彈
        self.assertFalse(
            _leave_zero_trend_ok(
                {"close": 80, "ma20": 95, "ma60": 100, "low20": 79, "d20": 3, "pct_change": 1.0}
            )
        )
        self.assertFalse(
            _leave_zero_trend_ok(
                {"close": 50, "ma20": 55, "ma60": 60, "low20": 50.2, "d20": 0.5, "pct_change": 0.8}
            )
        )
        # 多頭回檔貼 20 低（收盤仍在月線下、月線≥季線）＝相對最低帶，要收。
        self.assertTrue(
            _leave_zero_trend_ok(
                {"close": 92, "ma20": 95, "ma60": 90, "low20": 90.5, "d20": 1.0, "pct_change": 0.8}
            )
        )
        from screening_engine import _leave_zero_at_short_high

        self.assertTrue(
            _leave_zero_at_short_high({"close": 100, "hi5": 99.5, "hi20_close": 105, "chase_warning": False})
        )
        self.assertFalse(
            _leave_zero_at_short_high({"close": 100, "hi5": 110, "hi20_close": 100, "chase_warning": True})
        )
        self.assertFalse(
            _leave_zero_at_short_high({"close": 92, "hi5": 100, "hi20_close": 108, "chase_warning": False})
        )
        from screening_engine import _screen_trend_up_ok

        side_bull = {
            "close": 100,
            "ma20": 95,
            "ma60": 90,
            "low20": 88,
            "d20": 5,
            "pct_change": 2.0,
            "monthly_stage_kind": "side",
        }
        self.assertTrue(_screen_trend_up_ok(side_bull))
        self.assertFalse(_leave_zero_trend_ok(side_bull))

        import pandas as pd
        from datetime import datetime, timedelta

        def bars(closes):
            rows = []
            start = datetime(2026, 1, 5)
            for i, c in enumerate(closes):
                prev = closes[i - 1] if i else c
                pct = round((c - prev) / prev * 100.0, 2) if prev else 0
                d = (start + timedelta(days=i)).strftime("%Y%m%d")
                rows.append(
                    {
                        "date": d,
                        "stock_id": "2330",
                        "stock_name": "台積電",
                        "market": "TW",
                        "open": c - 0.2,
                        "high": c + 1,
                        "low": c - 1,
                        "close": c,
                        "volume": 12000,
                        "turnover_k": 120000,
                        "pct_change": pct,
                        "avg_price": c,
                        "foreign_net": 0,
                        "trust_net": 0,
                        "dealer_net": 0,
                    }
                )
            return pd.DataFrame(rows)

        # 長跌後小反彈：可能剛離零但仍在月線、季線下 → 不進起漲
        slide = [100.0 - i * 0.8 for i in range(70)]
        bounce = slide + [slide[-1] * 1.004, slide[-1] * 1.012]
        out = ScreeningEngine(db_path=":memory:").execute_all_strategies({"2330": bars(bounce)})
        self.assertEqual(out["leave_zero"], [])

    def test_half_and_two_year_highs_excluded_from_all_push_buckets(self):
        import pandas as pd
        from screening_engine import ScreeningEngine, _skip_long_term_high_push

        def bars(closes, *, last_vol=8000):
            from datetime import datetime, timedelta

            rows = []
            start = datetime(2026, 1, 5)
            for i, c in enumerate(closes):
                prev = closes[i - 1] if i else c
                pct = round((c - prev) / prev * 100.0, 2) if prev else 0
                d = (start + timedelta(days=i)).strftime("%Y%m%d")
                vol = last_vol if i == len(closes) - 1 else 3000
                rows.append(
                    {
                        "date": d,
                        "stock_id": "2330",
                        "stock_name": "台積電",
                        "market": "TW",
                        "open": c - 0.2,
                        "high": c + 1,
                        "low": c - 1,
                        "close": c,
                        "volume": vol,
                        "turnover_k": vol * c,
                        "pct_change": pct,
                        "avg_price": c,
                        "foreign_net": 0,
                        "trust_net": 0,
                        "dealer_net": 0,
                    }
                )
            return pd.DataFrame(rows)

        engine = ScreeningEngine(db_path=":memory:")
        # 半年高改獨立分類；兩年高仍整檔排除
        half_year = [100.0] * 130 + [100.0, 100.0, 100.0, 101.0, 110.0]
        out_hi120 = engine.execute_all_strategies({"2330": bars(half_year, last_vol=20000)})
        self.assertEqual(out_hi120["select_01"], [])
        self.assertEqual(out_hi120["day_trade"], [])
        self.assertTrue(out_hi120["half_year_high"])
        info = engine.calculate_indicators(bars(half_year, last_vol=20000))
        from screening_engine import _is_half_year_high_break

        self.assertTrue(_is_half_year_high_break(info))

        # 創高但量不夠／漲幅小：不算舊版半年高，周帶量仍可推
        mild = [100.0] * 130 + [100.0, 100.0, 100.0, 101.0, 102.0]
        out_mild = engine.execute_all_strategies({"2330": bars(mild, last_vol=8000)})
        self.assertFalse(_skip_long_term_high_push(engine.calculate_indicators(bars(mild, last_vol=8000))))
        self.assertTrue(out_mild["select_01"])


@unittest.skip("2026-11-17 模擬倉整包拿掉")
class AIDeskTest(unittest.TestCase):
    """AI倉：總50萬＝30操作＋20抄底；硬閘只認勝率買點 roster。不准牽連其他鈕。"""

    AS_OF = "20261013"
    ROSTER_DAY = "20261012"

    def _seed_universe_ai(self, path, rows):
        import sqlite3
        from wayne_db import ensure_core_schema

        ensure_core_schema(path)
        conn = sqlite3.connect(path)
        try:
            for sid, name, industry in rows:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO stock_universe(
                        stock_id, stock_name, market_type, asset_type, industry, is_active, updated_at
                    ) VALUES (?,?,?,?,?,?,?)
                    """,
                    (sid, name, "TWSE", "STOCK", industry, 1, "2026-10-12 00:00:00"),
                )
            conn.commit()
        finally:
            conn.close()

    def _seed_winrate(self, path, items):
        from winrate_buypoint import ensure_winrate_table, save_winrate_roster

        ensure_winrate_table(path)
        save_winrate_roster(path, self.ROSTER_DAY, items)

    def _run(self, path, uid="1001", items=None, as_of=None, results=None, market=None):
        from unittest.mock import patch
        from ai_trader import run_ai_desk

        items = items or [
            {"stock_id": "2330", "stock_name": "台積電", "pick_close": 100.0, "quote_source": "test"}
        ]
        uni = []
        for it in items:
            sid = str(it.get("stock_id") or "")
            name = str(it.get("stock_name") or sid)
            uni.append((sid, name, "半導體業"))
        self._seed_universe_ai(path, uni)
        self._seed_winrate(path, items)
        day = as_of or self.AS_OF
        ctx = patch(
            "taiwan_market.analyze_taiwan_market",
            return_value=market
            or {"ok": True, "regime": "bull", "falling_risk": 10, "vs_ma20_pct": 1.0},
        )
        with ctx:
            return run_ai_desk(path, uid, results or {}, day)

    def test_run_ai_desk_actually_buys(self):
        import os
        import tempfile
        from ai_trader import ACTIVE_BUDGET, DIP_RESERVE, MAX_ACTIVE_NAMES, TOTAL_CAPITAL, ai_user_id
        from portfolio_engine import PortfolioEngine

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ai = self._run(
                path,
                items=[
                    {"stock_id": "2330", "stock_name": "台積電", "pick_close": 100.0, "quote_source": "test"},
                ],
                results={
                    "overnight": [{"stock_id": "2303", "stock_name": "聯電", "close": 50.0}],
                    "select_01": [{"stock_id": "2412", "stock_name": "中華電", "close": 120.0}],
                },
            )
            blob = " ".join(ai.get("bought") or [])
            self.assertIn("2330", blob)
            self.assertNotIn("2303", blob)
            self.assertNotIn("2412", blob)
            eng = PortfolioEngine(path)
            summary = eng.get_portfolio_summary(ai_user_id("1001"))
            self.assertEqual(summary["positions_count"], 1)
            self.assertLess(summary["cash"], TOTAL_CAPITAL)
            self.assertGreaterEqual(summary["cash"], DIP_RESERVE - 1)
            by_id = {p["stock_id"]: p for p in summary["positions"]}
            self.assertIn("2330", by_id)
            self.assertEqual(by_id["2330"]["shares"], 1000)
            self.assertAlmostEqual(ai.get("slot") or 0, ACTIVE_BUDGET / MAX_ACTIVE_NAMES, delta=1)
            self.assertEqual(ai.get("max_held"), MAX_ACTIVE_NAMES)
            html = ai.get("html") or ""
            self.assertIn("AI 模擬帳戶", html)
            self.assertIn("已用槽", html)
            self.assertIn("每槽上限", html)
            self.assertIn("保留現金", html)
            self.assertIn("停損", html)
            self.assertIn("停利", html)
            self.assertIn("成交紀錄", html)
            self.assertNotIn("海選復盤", html)
            conn = sqlite3.connect(path)
            fills = conn.execute(
                "SELECT stock_id, action, shares, bucket FROM ai_fills ORDER BY id"
            ).fetchall()
            reasons = conn.execute("SELECT COUNT(*) FROM ai_buy_reasons").fetchone()[0]
            conn.close()
            self.assertEqual(len(fills), 1)
            self.assertEqual(fills[0][0], "2330")
            self.assertEqual(fills[0][1], "BUY")
            self.assertEqual(fills[0][2], 1000)
            self.assertEqual(fills[0][3], "winrate_active")
            self.assertGreaterEqual(reasons, 1)
        finally:
            os.remove(path)

    def test_run_ai_desk_skips_etf_candidates(self):
        import os
        import tempfile
        from ai_trader import ai_user_id
        from portfolio_engine import PortfolioEngine

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ai = self._run(
                path,
                items=[
                    {"stock_id": "00706L", "stock_name": "期元大S&P日圓正2", "pick_close": 19.59, "quote_source": "test"},
                    {"stock_id": "4915", "stock_name": "致伸", "pick_close": 60.8, "quote_source": "test"},
                ],
            )
            # 重補致伸產業（ETF 無半導體標也不該進）
            blob = " ".join(ai.get("bought") or [])
            self.assertIn("4915", blob)
            self.assertNotIn("00706L", blob)
            eng = PortfolioEngine(path)
            ids = {p["stock_id"] for p in eng.get_portfolio_summary(ai_user_id("1001"))["positions"]}
            self.assertEqual(ids, {"4915"})
        finally:
            os.remove(path)

    def _seed_full_slots_with_etf(self, path, uid="1001"):
        from ai_trader import ai_user_id, mark_ai_restart_done
        from portfolio_engine import PortfolioEngine
        from wayne_db import ensure_core_schema

        ensure_core_schema(path)
        uid = ai_user_id(uid)
        eng = PortfolioEngine(path)
        eng.ensure_user_exists(uid)
        mark_ai_restart_done(path, uid)  # 避免重跑把測資清掉
        conn = sqlite3.connect(path)
        rows = (
            ("00892", "富邦台灣半導體", 4000, 41.37),
            ("9958", "世紀鋼", 1000, 90.6),
            ("3703", "欣陸", 8000, 19.95),
        )
        for sid, name, shares, cost in rows:
            conn.execute(
                """
                INSERT INTO user_positions
                (user_id, stock_id, stock_name, shares, cost_price, highest_price, buy_date, warning_days, strategy_type)
                VALUES (?,?,?,?,?,?,?,0,'MOMENTUM')
                """,
                (uid, sid, name, shares, cost, cost, "20261001"),
            )
        conn.commit()
        conn.close()
        return eng

    def test_run_ai_desk_exits_etf_holdings_to_free_slot(self):
        import os
        import tempfile
        from ai_trader import ai_user_id, mark_ai_restart_done, run_ai_desk
        from wayne_db import ensure_core_schema

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            eng = self._seed_full_slots_with_etf(path)
            conn = sqlite3.connect(path)
            for sid, name, close in (
                ("00892", "富邦台灣半導體", 40.75),
                ("9958", "世紀鋼", 88.1),
                ("3703", "欣陸", 20.0),
            ):
                conn.execute(
                    "INSERT INTO daily_quotes(date,stock_id,stock_name,market,open,high,low,close,volume,turnover_k,pct_change,avg_price,foreign_net,trust_net,dealer_net) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (self.AS_OF, sid, name, "TW", close, close, close, close, 1000, 1000, 0, close, 0, 0, 0),
                )
            conn.commit()
            conn.close()
            # 無勝率名單 → 不准買；只清 ETF
            mark_ai_restart_done(path, ai_user_id("1001"))
            ai = run_ai_desk(path, "1001", {}, self.AS_OF)
            sold = " ".join(ai.get("sold") or [])
            self.assertIn("00892", sold)
            self.assertFalse(ai.get("bought"))
            ids = {p["stock_id"] for p in eng.get_portfolio_summary(ai_user_id("1001"))["positions"]}
            self.assertEqual(ids, {"9958", "3703"})
        finally:
            os.remove(path)

    def test_run_ai_desk_keeps_etf_without_official_close(self):
        """沒有官方收盤就不拿成本價假成交。"""
        import os
        import tempfile
        from ai_trader import ai_user_id, mark_ai_restart_done, run_ai_desk

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            eng = self._seed_full_slots_with_etf(path)
            mark_ai_restart_done(path, ai_user_id("1001"))
            ai = run_ai_desk(path, "1001", {}, self.AS_OF)
            self.assertFalse(ai.get("sold"))
            self.assertFalse(ai.get("bought"))
            ids = {p["stock_id"] for p in eng.get_portfolio_summary(ai_user_id("1001"))["positions"]}
            self.assertEqual(ids, {"00892", "9958", "3703"})
        finally:
            os.remove(path)

    def test_equal_slots_do_not_dump_remaining_cash(self):
        import os
        import tempfile
        from ai_trader import DIP_RESERVE, ai_user_id
        from portfolio_engine import PortfolioEngine

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ai = self._run(path)
            self.assertTrue(ai.get("bought"))
            summary = PortfolioEngine(path).get_portfolio_summary(ai_user_id("1001"))
            by_id = {p["stock_id"]: p for p in summary["positions"]}
            self.assertEqual(summary["positions_count"], 1)
            self.assertEqual(by_id["2330"]["shares"], 1000)
            self.assertGreaterEqual(summary["cash"], DIP_RESERVE - 1)
        finally:
            os.remove(path)

    def test_market_deploy_cap_is_max_three_active(self):
        from ai_trader import MAX_ACTIVE_NAMES, market_deploy_cap

        self.assertEqual(market_deploy_cap("x.db", "20261013", {}), MAX_ACTIVE_NAMES)
        self.assertEqual(
            market_deploy_cap("x.db", "20261013", {"leave_zero": [{"stock_id": "2330"}]}),
            MAX_ACTIVE_NAMES,
        )

    def test_active_bucket_can_hold_up_to_three_from_winrate(self):
        import os
        import tempfile
        from ai_trader import DIP_RESERVE, MAX_ACTIVE_NAMES, ai_user_id
        from portfolio_engine import PortfolioEngine

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ai = self._run(
                path,
                items=[
                    {"stock_id": "2330", "stock_name": "台積電", "pick_close": 100.0, "quote_source": "test"},
                    {"stock_id": "2303", "stock_name": "聯電", "pick_close": 50.0, "quote_source": "test"},
                    {"stock_id": "2454", "stock_name": "聯發科", "pick_close": 80.0, "quote_source": "test"},
                ],
            )
            eng = PortfolioEngine(path)
            summary = eng.get_portfolio_summary(ai_user_id("1001"))
            self.assertLessEqual(summary["positions_count"], MAX_ACTIVE_NAMES)
            self.assertGreaterEqual(summary["positions_count"], 1)
            self.assertEqual(ai.get("max_held"), MAX_ACTIVE_NAMES)
            self.assertGreaterEqual(summary["cash"], DIP_RESERVE - 1)
            self.assertIn("保留現金", ai.get("html") or "")
            self.assertIn("30 萬", ai.get("html") or "")
        finally:
            os.remove(path)

    def test_elevated_size_mult_keeps_dip_reserve(self):
        """單筆倍數拉高，操作桶仍不得吃進 20 萬保留。"""
        import os
        import tempfile
        from ai_trader import DIP_RESERVE, _save_size_mult, ai_user_id
        from portfolio_engine import PortfolioEngine
        from wayne_db import ensure_core_schema

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            uid = ai_user_id("1001")
            PortfolioEngine(path).ensure_user_exists(uid)
            _save_size_mult(path, 1.2, uid)
            ai = self._run(
                path,
                items=[
                    {"stock_id": "2330", "stock_name": "台積電", "pick_close": 100.0, "quote_source": "test"},
                    {"stock_id": "2303", "stock_name": "聯電", "pick_close": 50.0, "quote_source": "test"},
                    {"stock_id": "2454", "stock_name": "聯發科", "pick_close": 80.0, "quote_source": "test"},
                ],
                market={"ok": True, "regime": "bear", "falling_risk": 40, "vs_ma20_pct": -2.0},
            )
            summary = PortfolioEngine(path).get_portfolio_summary(uid)
            self.assertLessEqual(summary["positions_count"], 3)
            self.assertGreaterEqual(summary["cash"], DIP_RESERVE - 1)
            self.assertTrue(ai.get("buys_allowed"))
        finally:
            os.remove(path)

    def test_dip_add_only_from_winrate_not_golden_buy(self):
        """大跌加碼仍只從勝率買點；golden_buy／雜桶不准進。"""
        import os
        import tempfile
        from ai_trader import ai_user_id
        from portfolio_engine import PortfolioEngine

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ai = self._run(
                path,
                items=[
                    {"stock_id": "2330", "stock_name": "台積電", "pick_close": 100.0, "quote_source": "test"},
                    {"stock_id": "2303", "stock_name": "聯電", "pick_close": 50.0, "quote_source": "test"},
                ],
                results={
                    "golden_buy": [{"stock_id": "4127", "stock_name": "天鈺", "close": 50.0}],
                    "select_01": [{"stock_id": "2412", "stock_name": "中華電", "close": 120.0}],
                },
                market={"ok": True, "regime": "bear", "falling_risk": 40, "vs_ma20_pct": -2.0},
            )
            ids = {
                p["stock_id"]
                for p in PortfolioEngine(path).get_portfolio_summary(ai_user_id("1001"))["positions"]
            }
            self.assertTrue(ids)
            self.assertNotIn("4127", ids)
            self.assertNotIn("2412", ids)
            self.assertTrue(ids.issubset({"2330", "2303"}))
        finally:
            os.remove(path)

    def test_no_winrate_roster_means_no_buy_even_with_leave_zero(self):
        """沒有勝率買點 roster → 海選 leave_zero 再多也不准買。"""
        import os
        import tempfile
        from ai_trader import ai_user_id, run_ai_desk
        from portfolio_engine import PortfolioEngine
        from wayne_db import ensure_core_schema

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            ai = run_ai_desk(
                path,
                "1001",
                {
                    "leave_zero": [
                        {"stock_id": "2330", "stock_name": "台積電", "close": 100.0},
                        {"stock_id": "2303", "stock_name": "聯電", "close": 50.0},
                    ],
                    "golden_buy": [{"stock_id": "4127", "stock_name": "天鈺", "close": 50.0}],
                },
                self.AS_OF,
            )
            ids = {
                p["stock_id"]
                for p in PortfolioEngine(path).get_portfolio_summary(ai_user_id("1001"))["positions"]
            }
            self.assertFalse(ai.get("bought"))
            self.assertEqual(ids, set())
        finally:
            os.remove(path)

    def test_core_slot_does_not_buy_other_buckets(self):
        import os
        import tempfile
        from ai_trader import ai_user_id, run_ai_desk
        from portfolio_engine import PortfolioEngine
        from wayne_db import ensure_core_schema

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            ai = run_ai_desk(
                path,
                "1001",
                {
                    "leave_zero": [],
                    "golden_buy": [{"stock_id": "4127", "stock_name": "天鈺", "close": 50.0}],
                    "revenue_cross": [{"stock_id": "3037", "stock_name": "欣興", "close": 80.0}],
                    "overnight": [{"stock_id": "2303", "stock_name": "聯電", "close": 50.0}],
                    "select_01": [{"stock_id": "2412", "stock_name": "中華電", "close": 120.0}],
                },
                self.AS_OF,
            )
            ids = {
                p["stock_id"]
                for p in PortfolioEngine(path).get_portfolio_summary(ai_user_id("1001"))["positions"]
            }
            self.assertFalse(ai.get("bought"))
            self.assertEqual(ids, set())
        finally:
            os.remove(path)

    def test_buys_four_star_from_winrate_roster(self):
        import os
        import tempfile
        from ai_trader import ai_user_id
        from portfolio_engine import PortfolioEngine

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ai = self._run(
                path,
                items=[
                    {
                        "stock_id": "4915",
                        "stock_name": "致伸",
                        "pick_close": 60.8,
                        "quote_source": "test",
                    }
                ],
                results={"select_01": [{"stock_id": "2412", "stock_name": "中華電", "close": 120.0}]},
            )
            blob = " ".join(ai.get("bought") or [])
            self.assertIn("4915", blob)
            self.assertNotIn("2412", blob)
            ids = {
                p["stock_id"]
                for p in PortfolioEngine(path).get_portfolio_summary(ai_user_id("1001"))["positions"]
            }
            self.assertEqual(ids, {"4915"})
        finally:
            os.remove(path)

    def test_ensure_ai_user_does_not_copy_legacy_book(self):
        import os
        import tempfile
        from ai_trader import TOTAL_CAPITAL, ai_user_id, ensure_ai_user
        from portfolio_engine import PortfolioEngine

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            eng = PortfolioEngine(path)
            eng.ensure_user_exists("wayne_ai")
            bought = eng.buy("wayne_ai", "20260831", "2330", "台積電", 100.0, 1000, reason="舊倉")
            self.assertTrue(bought.get("success"))
            uid = ensure_ai_user(eng, "1001")
            self.assertEqual(uid, ai_user_id("1001"))
            summary = eng.get_portfolio_summary(uid)
            self.assertEqual(summary["positions_count"], 0)
            self.assertAlmostEqual(summary["cash"], TOTAL_CAPITAL)
            # 舊 wayne_ai 不被複製、也不被這次重跑誤清（非 ai_1001）
            self.assertEqual(eng.get_portfolio_summary("wayne_ai")["positions_count"], 1)
        finally:
            os.remove(path)

    def test_buy_gate_before_restart_day(self):
        import os
        import tempfile
        from ai_trader import run_ai_desk

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            self._seed_universe_ai(path, [("2330", "台積電", "半導體業")])
            self._seed_winrate(
                path,
                [{"stock_id": "2330", "stock_name": "台積電", "pick_close": 100.0, "quote_source": "test"}],
            )
            ai = run_ai_desk(path, "1001", {}, "20261012")
            self.assertFalse(ai.get("buys_allowed"))
            self.assertFalse(ai.get("bought"))
        finally:
            os.remove(path)

    def test_ai_fill_next_day_scores(self):
        import os
        import tempfile
        from ai_trader import ai_user_id
        from screen_review import format_ai_review_html, score_ai_fills

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            self._run(path, as_of="20261013")
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO daily_quotes(date,stock_id,stock_name,market,open,high,low,close,volume,turnover_k,pct_change,avg_price,foreign_net,trust_net,dealer_net) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("20261014", "2330", "台積電", "TW", 100, 101, 99, 102, 1000, 1000, 2.0, 100, 0, 0, 0),
            )
            conn.commit()
            conn.close()
            n = score_ai_fills(path, "20261014")
            self.assertGreaterEqual(n, 1)
            html = format_ai_review_html(path, user_id=ai_user_id("1001"))
            self.assertIn("AI 成交復盤", html)
            self.assertIn("2330", html)
        finally:
            os.remove(path)

    def test_bundled_fonts_shipped_for_fast_lookup(self):
        from wayne_navigator import _WEIGHT_BOLD, _WEIGHT_TEXT, bundled_weight_path

        self.assertTrue(os.path.isfile(bundled_weight_path(_WEIGHT_TEXT)))
        self.assertTrue(os.path.isfile(bundled_weight_path(_WEIGHT_BOLD)))


class SpeedOptTest(unittest.TestCase):
    def test_chips_only_need_recent_window_for_acc(self):
        from datetime import date, timedelta
        from chips import major_player_rows
        from wayne_db import ensure_core_schema

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            conn = sqlite3.connect(path)
            q = "INSERT INTO daily_quotes(date,stock_id,stock_name,market,open,high,low,close,volume,turnover_k,pct_change,avg_price,foreign_net,trust_net,dealer_net) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            start = date(2026, 7, 1)
            for i in range(40):
                d = (start + timedelta(days=i)).strftime("%Y%m%d")
                conn.execute(q, (d, "2330", "台積電", "TW", 100, 101, 99, 100, 1000, 1000, 0, 100, 10, 20, 30))
            conn.commit()
            conn.close()
            rows = major_player_rows(path, "2330", limit=15)
            self.assertEqual(len(rows), 15)
            self.assertEqual(rows[0]["three_net"], 60)
            self.assertEqual(rows[0]["acc_10d"], 600)
        finally:
            os.remove(path)

    def test_annotate_screen_skips_twse_sector_compute(self):
        import money_flow
        from money_flow import annotate_screen_results
        from wayne_db import ensure_core_schema

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        orig = money_flow.compute_sector_rows
        calls = {"n": 0}

        def wrapped(conn, ymd):
            calls["n"] += 1
            return orig(conn, ymd)

        money_flow.compute_sector_rows = wrapped
        try:
            ensure_core_schema(path)
            conn = sqlite3.connect(path)
            conn.execute(
                "INSERT INTO stock_universe(stock_id,stock_name,market_type,asset_type,industry,is_active,updated_at) VALUES (?,?,?,?,?,?,?)",
                ("2330", "台積電", "TW", "股票", "半導體業", 1, "x"),
            )
            conn.execute(
                "INSERT INTO daily_quotes(date,stock_id,stock_name,market,open,high,low,close,volume,turnover_k,pct_change,avg_price,foreign_net,trust_net,dealer_net) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("20260828", "2330", "台積電", "TW", 100, 101, 99, 100, 10000, 50000, 1.0, 100, 8000, 0, 0),
            )
            conn.commit()
            conn.close()
            results = {
                "leave_zero": [{"stock_id": "2330", "stock_name": "台積電", "close": 100}],
                "select_01": [{"stock_id": "2330", "stock_name": "台積電", "close": 100}],
                "day_trade": [{"stock_id": "2330", "stock_name": "台積電", "close": 100}],
            }
            annotate_screen_results(path, "20260828", results)
            self.assertEqual(calls["n"], 0)
            self.assertEqual(results["leave_zero"][0].get("industry"), "半導體業")
            self.assertFalse(results["leave_zero"][0].get("sector_flow_label"))
        finally:
            money_flow.compute_sector_rows = orig
            os.remove(path)

    def test_schema_second_call_is_noop(self):
        from wayne_db import ensure_core_schema

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            ensure_core_schema(path)
            conn = sqlite3.connect(path)
            n = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='daily_quotes'").fetchone()[0]
            conn.close()
            self.assertEqual(n, 1)
        finally:
            os.remove(path)


class WatchListTest(unittest.TestCase):
    def test_add_and_remove_watchlist(self):
        from wayne_db import (
            add_to_watchlist,
            get_user_watchlist,
            remove_from_watchlist,
            ensure_core_schema,
        )

        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            ensure_core_schema(path)
            add_to_watchlist(path, "u1", "2330", "台積電")
            add_to_watchlist(path, "u1", "2317", "鴻海")
            rows = get_user_watchlist(path, "u1")
            self.assertEqual({r["stock_code"] for r in rows}, {"2330", "2317"})
            self.assertTrue(remove_from_watchlist(path, "u1", "2330"))
            left = get_user_watchlist(path, "u1")
            self.assertEqual([r["stock_code"] for r in left], ["2317"])
            self.assertFalse(remove_from_watchlist(path, "u1", "2330"))
            self.assertFalse(remove_from_watchlist(path, "u1", ""))
        finally:
            os.remove(path)

    def test_watch_keyboard_has_delete(self):
        from bot_servers import WayneTelegramBot

        bot = object.__new__(WayneTelegramBot)
        kb = bot._watch_list_keyboard(
            [{"stock_code": "2330", "stock_name": "台積電"}, {"stock_code": "2317", "stock_name": "鴻海"}]
        )
        datas = [btn.callback_data for row in kb.inline_keyboard for btn in row]
        texts = [btn.text for row in kb.inline_keyboard for btn in row]
        self.assertIn("rw:2330", datas)
        self.assertIn("rw:2317", datas)
        self.assertIn("刪", texts)
        self.assertIn("k:2330", datas)
        self.assertEqual(len(kb.inline_keyboard[0]), 2)
        self.assertEqual(len(kb.inline_keyboard[1]), 2)

    def test_stock_card_inline_line_link_on_title_row(self):
        from screening_engine import _stock_card_html

        card = _stock_card_html(
            {
                "stock_id": "2330",
                "stock_name": "台積電",
                "close": 100,
                "volume": 8000,
                "pct_change": 1.2,
                "q60r": 2.0,
                "ma20": 98,
                "ma60": 95,
                "foreign_net": 0,
                "trust_net": 0,
                "dealer_net": 0,
            },
            1,
        )
        self.assertIn("<blockquote>", card)
        self.assertNotIn("開 LINE", card)
        self.assertNotIn("/line/", card)
        slim = _stock_card_html(
            {
                "stock_id": "2330",
                "stock_name": "台積電",
                "close": 100,
                "volume": 8000,
                "pct_change": 1.2,
                "q60r": 2.0,
                "ma20": 98,
                "ma60": 95,
                "foreign_net": 0,
                "trust_net": 0,
                "dealer_net": 0,
            },
            1,
            show_line_link=False,
        )
        self.assertNotIn("開 LINE", slim)
        first = card.split("\n", 1)[0]
        self.assertIn("台積電", first)
        self.assertNotIn("開 LINE", first)

    def test_screen_keyboard_has_no_line_button(self):
        import inspect
        from bot_servers import WayneTelegramBot

        bot = object.__new__(WayneTelegramBot)
        bot.db_path = None
        kb = bot._screening_section_keyboard(
            line_pack_id="leave_zero",
            include_menu=True,
            picks=[("2330", "台積電"), ("4915", "致伸")],
        )
        datas = [btn.callback_data for row in kb.inline_keyboard for btn in row]
        texts = [btn.text for row in kb.inline_keyboard for btn in row]
        self.assertEqual(texts.count("一鍵傳 LINE"), 0)
        self.assertTrue(all("LINE" not in (t or "") for t in texts))
        urls = [getattr(btn, "url", None) for row in kb.inline_keyboard for btn in row]
        self.assertFalse(any(u and "/line/" in (u or "") for u in urls))
        self.assertFalse(any(d and str(d).startswith("lp:") for d in datas))
        self.assertIn("k:2330", datas)
        self.assertIn("k:4915", datas)
        self.assertIn("w:2330", datas)
        self.assertNotIn("em:go", datas)
        self.assertEqual(texts.count("興櫃"), 0)
        self.assertFalse(hasattr(WayneTelegramBot, "_send_line_rich_bucket"))
        day_kb = bot._picks_keyboard(
            [("2330", "台積電")],
            include_menu=True,
            topic="daytrade",
            line_pack_id="day_trade",
        )
        day_urls = [getattr(btn, "url", None) for row in day_kb.inline_keyboard for btn in row]
        self.assertFalse(any(u and "/line/" in (u or "") for u in day_urls))
        send_src = inspect.getsource(WayneTelegramBot.send_screening_report)
        self.assertNotIn("_send_line_share", send_src)
        payload_src = inspect.getsource(WayneTelegramBot._reply_screening_payload)
        self.assertNotIn("_remember_line_share", payload_src)

    def test_watch_html_yahoo_link_and_send_disables_preview(self):
        import inspect
        from bot_servers import WayneTelegramBot

        bot = object.__new__(WayneTelegramBot)
        bot.db_path = None
        html, kb = bot._render_watch([{"stock_code": "2330", "stock_name": "台積電"}])
        self.assertIn("2330 台積電", html)
        self.assertIn("tw.stock.yahoo.com/quote/2330", html)
        self.assertIn("<a ", html)
        self.assertIn("刪", html)
        datas = [btn.callback_data for row in kb.inline_keyboard for btn in row]
        self.assertIn("rw:2330", datas)
        send_src = inspect.getsource(WayneTelegramBot._send_watch)
        self.assertIn("disable_web_page_preview=True", send_src)
        self.assertGreaterEqual(send_src.count("disable_web_page_preview=True"), 2)
        self.assertIn("_remove_watch_clicked", inspect.getsource(WayneTelegramBot._on_callback_bound))


if __name__ == "__main__":
    unittest.main()
