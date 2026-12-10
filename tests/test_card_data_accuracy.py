# -*- coding: utf-8 -*-
"""決策卡數值正確性：漲跌幅、高低點、獲利欄。"""
import os
import unittest

import pytest

from config import get_db_path
from decision_card_signals import resolve_daily_change_pct


def _card_day(db: str, raw_max: str) -> str:
    """決策卡只用到庫內最後完整收盤日（16:30 前不含今日）；CI 庫可能已先寫今日列。"""
    try:
        from quote_integrity import db_as_of_trading_date

        cap = str(db_as_of_trading_date(db) or "").replace("-", "")[:8]
    except Exception:
        cap = ""
    return min(raw_max, cap) if len(cap) == 8 else raw_max


class CardDataAccuracyTests(unittest.TestCase):
    def test_dist_from_n_high_divides_by_high_not_close(self):
        """2383 範本：收 4215、60高 6350 → 自高 −33.6%，舊式÷收會錯成 −50.7%。"""
        from pathlib import Path

        close, h60 = 4215.0, 6350.0
        wrong = (close - h60) / close * 100.0
        right = (close - h60) / h60 * 100.0
        self.assertAlmostEqual(wrong, -50.7, places=1)
        self.assertAlmostEqual(right, -33.6, places=1)
        src = Path(__file__).resolve().parents[1].joinpath("wayne_navigator.py").read_text(
            encoding="utf-8"
        )
        # 決策卡 _dist_h 必須÷高
        start = src.index("def _dist_h(h):")
        chunk = src[start : start + 280]
        self.assertIn("/ hv * 100.0", chunk)
        self.assertNotIn("/ c * 100.0", chunk)

    def test_resolve_daily_change_prefers_yesterday_close(self):
        self.assertAlmostEqual(
            resolve_daily_change_pct(4320.0, yesterday_close=4314.82),
            0.12,
            places=2,
        )

    def test_eod_prefers_official_flat_over_gapped_prev(self):
        """冷門缺日：官方平盤 0%，不能拿上一根 35.5 算出 -0.14%。"""
        from decision_card_signals import prev_close_from_change_pct

        self.assertAlmostEqual(
            resolve_daily_change_pct(
                35.45,
                stored_pct=0.0,
                prev_close=35.5,
                prefer_stored=True,
            ),
            0.0,
            places=2,
        )
        self.assertAlmostEqual(prev_close_from_change_pct(35.45, 0.0), 35.45, places=2)

    def test_eod_prefers_official_pct_over_gapped_prev_tpex(self):
        """上櫃缺日：官方 -0.66%，不能拿更早一根 15.15 算出 -0.99%。"""
        from decision_card_signals import prev_close_from_change_pct

        self.assertAlmostEqual(
            resolve_daily_change_pct(
                15.0,
                stored_pct=-0.66,
                prev_close=15.15,
                prefer_stored=True,
            ),
            -0.66,
            places=2,
        )
        self.assertAlmostEqual(prev_close_from_change_pct(15.0, -0.66), 15.10, places=2)

    def test_display_prev_close_keeps_bar_when_pct_matches(self):
        """2383 2026/10/08：收 6000／昨收 5950／官方 +0.84% → 金額差 50，不是 49.98。"""
        from decision_card_signals import display_prev_close_for_card, prev_close_from_change_pct
        from tg_layout import format_move_plain

        # 反推仍會得到 5950.0198（官方％兩位四捨五入）
        self.assertAlmostEqual(prev_close_from_change_pct(6000.0, 0.84), 5950.0198, places=4)
        prev = display_prev_close_for_card(
            6000.0, stored_pct=0.84, bar_prev_close=5950.0
        )
        self.assertEqual(prev, 5950.0)
        self.assertEqual(format_move_plain(6000.0 - prev, 0.84), "▲ 50.00（+0.84%）")

    def test_display_prev_close_keeps_official_when_bar_gapped(self):
        """缺日：庫內昨收推得％≠官方％ → 仍用反推昨收。"""
        from decision_card_signals import display_prev_close_for_card

        self.assertAlmostEqual(
            display_prev_close_for_card(35.45, stored_pct=0.0, bar_prev_close=35.5),
            35.45,
            places=2,
        )
        self.assertAlmostEqual(
            display_prev_close_for_card(15.0, stored_pct=-0.66, bar_prev_close=15.15),
            15.10,
            places=2,
        )

    def test_price_move_official_flat_not_gapped_drop(self):
        from chip_tape import price_move

        move = price_move([35.5, 35.45], last_pct=0.0)
        self.assertEqual(move["text"], "平盤")
        self.assertEqual(move["sign"], 0)

    @pytest.mark.production_db
    def test_2454_db_profit_and_h60_match_carybot(self):
        """庫內最後完整日：決策卡獲利／高低應自洽、兩次呼叫一致。"""
        db = get_db_path()
        import sqlite3

        from wayne_navigator import NavigatorEngine

        conn = sqlite3.connect(db)
        row = conn.execute(
            """
            SELECT replace(date,'-','') FROM daily_quotes
            WHERE stock_id='2454' ORDER BY replace(date,'-','') DESC LIMIT 1
            """
        ).fetchone()
        conn.close()
        if not row:
            self.skipTest("no 2454 quotes")
        latest = _card_day(db, str(row[0]))
        eng = NavigatorEngine(db)
        card = eng.get_decision_card("2454", merge_live=False)
        again = eng.get_decision_card("2454", merge_live=False)
        self.assertEqual(str(card.get("latest_date")), latest)
        self.assertEqual(card.get("gain_pct"), again.get("gain_pct"))
        self.assertEqual(card.get("h60"), again.get("h60"))
        self.assertGreater(float(card["h60"]), float(card["cal60_low"]))
        self.assertIn("gain_pct", card)

    @pytest.mark.production_db
    def test_2454_live_headline_matches_carybot(self):
        """16:30 後官方列不可被 MIS 蓋掉；獲利跟 60 曆日低自洽。

        Cary 9/2 盤中 4320／37.1% 不當收盤驗收。盤中覆寫見 ``append_live_bar`` 單測。
        """
        db = get_db_path()
        import sqlite3
        from unittest.mock import patch

        from wayne_navigator import NavigatorEngine

        rt = {
            "stock_id": "2454",
            "stock_name": "聯發科",
            "open": 4450.0,
            "high": 4565.0,
            "low": 4285.0,
            "close": 4320.0,
            "volume": 18265,
            "pct_change": 0.12,
            "yesterday_close": 4314.82,
            "update_time": "12:00:00",
        }
        conn = sqlite3.connect(db)
        top = conn.execute(
            "SELECT max(replace(date,'-','')) FROM daily_quotes WHERE stock_id='2454'"
        ).fetchone()
        day = _card_day(db, str((top or [""])[0] or ""))
        official = conn.execute(
            """
            SELECT close, replace(date,'-','') FROM daily_quotes
            WHERE stock_id='2454' AND replace(date,'-','') <= ?
            ORDER BY replace(date,'-','') DESC LIMIT 1
            """,
            (day,),
        ).fetchone()
        conn.close()
        self.assertIsNotNone(official)
        as_of = str(official[1] or "")
        with patch("live_quote.fetch_lookup_quote", return_value=rt), patch(
            "live_quote.fetch_mis_quote", return_value=rt
        ), patch("live_quote.is_live_merge_window", return_value=True), patch(
            "live_quote.taipei_today_str", return_value=as_of
        ):
            card = NavigatorEngine(db).get_decision_card("2454", merge_live=True)
        self.assertAlmostEqual(float(card["close"]), float(official[0]), places=0)
        low = float(card["cal60_low"] or 0)
        self.assertGreater(low, 0)
        expected = round((float(card["close"]) / low - 1) * 100.0, 1)
        self.assertAlmostEqual(float(card["gain_pct"]), expected, places=1)


    @pytest.mark.production_db
    def test_3105_official_20260903_matches_db_and_carybot_levels(self):
        """穩懋 20260903 官方：漲跌對昨收、高低摘要、60日量前十、預警露出 10低。

        20 日表隨最新交易日滾動；要驗 20260903 那列必須 as_of 釘住，
        不能假設最新卡永遠還看得到九月初。
        """
        db = get_db_path()
        import sqlite3

        from decision_card_signals import candle_up_taiwan, display_alert_cell, volume_headline_rank
        from wayne_navigator import NavigatorEngine

        conn = sqlite3.connect(db)
        row = conn.execute(
            """
            SELECT replace(date,'-',''), open, high, low, close, volume, pct_change
            FROM daily_quotes WHERE stock_id='3105' AND replace(date,'-','')='20260903'
            """
        ).fetchone()
        prev = conn.execute(
            """
            SELECT close FROM daily_quotes
            WHERE stock_id='3105' AND replace(date,'-','') < '20260903'
            ORDER BY replace(date,'-','') DESC LIMIT 1
            """
        ).fetchone()
        conn.close()
        if not row:
            self.skipTest("no 3105 20260903")
        o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
        self.assertAlmostEqual(o, 478.0, places=1)
        self.assertAlmostEqual(h, 490.0, places=1)
        self.assertAlmostEqual(l, 440.0, places=1)
        self.assertAlmostEqual(c, 446.5, places=1)
        prev_c = float(prev[0]) if prev else 0.0
        self.assertAlmostEqual(prev_c, 469.5, places=1)
        self.assertFalse(candle_up_taiwan(c, prev_c, o))

        card = NavigatorEngine(db).get_decision_card(
            "3105", merge_live=False, as_of="20260903"
        )
        tbl = card["table"]
        r903 = tbl[tbl["date"].astype(str) == "20260903"]
        self.assertFalse(r903.empty, "as_of=20260903 的 20 日表應含當日")
        self.assertAlmostEqual(float(r903.iloc[0]["close"]), 446.5, places=1)
        latest = str(card.get("latest_date")).replace("-", "")[:8]
        self.assertEqual(latest, "20260903")
        self.assertAlmostEqual(float(card["close"]), 446.5, places=1)
        self.assertAlmostEqual(float(card["change_pct"]), -4.90, places=2)
        self.assertAlmostEqual(float(card["h10"]), 492.0, places=1)
        self.assertAlmostEqual(float(card["h20"]), 492.0, places=1)
        self.assertAlmostEqual(float(card["l10"]), 355.0, places=0)
        self.assertAlmostEqual(float(card["l60"]), 268.0, places=0)
        self.assertAlmostEqual(float(card["gain_pct"]), 66.6, places=1)
        lab, n = volume_headline_rank(
            card.get("vol_rank_480") or 99,
            card.get("vol_rank") or 99,
            card.get("vol_rank_60") or 99,
        )
        self.assertEqual(lab, "60日量")
        self.assertLessEqual(int(n), 10)
        self.assertTrue(any("60日量" in str(b) for b in (card.get("badges") or [])))
        self.assertTrue(any("120日第" in str(b) for b in (card.get("badges") or [])))

        r824 = tbl[tbl["date"].astype(str) == "20260824"]
        if not r824.empty:
            shown = display_alert_cell(str(r824.iloc[0]["預警"]), str(r824.iloc[0]["高低"]))
            self.assertEqual(shown, "10低")
        r901 = tbl[tbl["date"].astype(str) == "20260901"]
        if not r901.empty:
            shown = display_alert_cell(str(r901.iloc[0]["預警"]), str(r901.iloc[0]["高低"]))
            self.assertEqual(shown, "最高價")


    @pytest.mark.production_db
    def test_4915_official_20260904_matches_leave_zero(self):
        """致伸 20260904 官方：收 60.8、獲利 2.4%（60曆日低 59.4）、態度先等。"""
        db = get_db_path()
        import sqlite3

        from wayne_navigator import NavigatorEngine

        conn = sqlite3.connect(db)
        row = conn.execute(
            """
            SELECT replace(date,'-',''), open, high, low, close, pct_change
            FROM daily_quotes WHERE stock_id='4915' AND replace(date,'-','')='20260904'
            """
        ).fetchone()
        conn.close()
        if not row:
            self.skipTest("no 4915 20260904")
        self.assertAlmostEqual(float(row[1]), 60.1, places=1)
        self.assertAlmostEqual(float(row[2]), 61.0, places=1)
        self.assertAlmostEqual(float(row[3]), 59.9, places=1)
        self.assertAlmostEqual(float(row[4]), 60.8, places=1)
        self.assertAlmostEqual(float(row[5]), 2.01, places=2)

        card = NavigatorEngine(db).get_decision_card(
            "4915", merge_live=False, as_of="20260904"
        )
        self.assertEqual(str(card.get("latest_date")).replace("-", "")[:8], "20260904")
        self.assertAlmostEqual(float(card["close"]), 60.8, places=1)
        self.assertAlmostEqual(float(card["change_pct"]), 2.01, places=2)
        self.assertAlmostEqual(float(card["cal60_low"]), 59.4, places=1)
        self.assertAlmostEqual(float(card["gain_pct"]), 2.4, places=1)
        self.assertEqual(card.get("stance_kind"), "wait")
        self.assertIn("先等", str(card.get("stance") or ""))

    @pytest.mark.production_db
    def test_6669_high_distance_same_basis_as_close(self):
        """除權後高點％必須跟現價同一套還原，不能出現 7800／-200%。"""
        db = get_db_path()
        import sqlite3

        from wayne_navigator import NavigatorEngine

        conn = sqlite3.connect(db)
        n = conn.execute(
            "SELECT COUNT(*) FROM daily_quotes WHERE stock_id='6669'"
        ).fetchone()[0]
        conn.close()
        if not n:
            self.skipTest("no 6669 quotes")
        card = NavigatorEngine(db).get_decision_card("6669", merge_live=False)
        close = float(card["close"])
        h60 = float(card["h60"])
        dist = float(card["dist_h60"])
        self.assertGreater(close, 0)
        self.assertLess(h60, close * 2.2)
        # 擋除權錯基（會到 -200%／空間上千）；真跌深可過 -80。
        # space_60＝(h60−l60)/l60%，波動大時可過 120（fixture 亦有 124）；錯基才上千。
        self.assertGreater(dist, -95.0)
        self.assertLess(float(card["space_60"]), 250)
        l60 = float(card.get("l60") or 0)
        l120 = float(card.get("l120") or 0)
        if l60 and l120:
            self.assertLessEqual(l120, l60 + 1e-6)


if __name__ == "__main__":
    unittest.main()
