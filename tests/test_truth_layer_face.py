# -*- coding: utf-8 -*-
"""真理層：盤中戳、分K影線、官方日、下降通道、產業身份。不碰情境圖公式。"""
from datetime import datetime
from zoneinfo import ZoneInfo

from biaoke_chart import channel_band_at
from industry_fine import resolve_unified_industry_identity, unified_industry_header
from intraday_dual_track import upsert_minute
from lookup_capsule import format_close_stamp
from trading_calendar import is_official_daily_bar
from vol_zone_chart import zone_dist_pct
from wayne_navigator import qty60_lots_from_series, session_price_label


TZ = ZoneInfo("Asia/Taipei")


def test_format_close_stamp_keeps_intraday_and_emerging_close():
    live = format_close_stamp("2026/12/15 10:30", is_live=True)
    assert "10:30" in live
    assert "13:30收盤" not in live
    em = format_close_stamp("2026/12/15", emerging=True, is_live=False)
    assert em.endswith("15:00收盤")
    listed = format_close_stamp("2026/12/15", emerging=False, is_live=False)
    assert listed.endswith("13:30收盤")
    assert "13:30" in format_close_stamp("2026/12/15 (一) 13:30收盤")


def test_session_label_live_is_spot_price():
    assert session_price_label({"is_live": True}) == "現價"
    assert session_price_label({"is_live": False}) == "已收盤"


def test_official_bar_emerging_waits_until_1500():
    noon = datetime(2026, 12, 15, 14, 0, tzinfo=TZ)
    assert is_official_daily_bar("20261215", now=noon, emerging=False)
    assert not is_official_daily_bar("20261215", now=noon, emerging=True)
    later = datetime(2026, 12, 15, 15, 1, tzinfo=TZ)
    assert is_official_daily_bar("20261215", now=later, emerging=True)


def test_new_minute_bucket_does_not_inherit_day_range():
    class Snap:
        halted = False
        price = 50.0
        today = "20261215"
        quote_min = 11 * 60 + 20
        market = "TW"
        open = 40.0
        high = 80.0
        low = 30.0
        cum_lots = 100.0

    bars = [{"t": "202612150900", "o": 40, "h": 42, "l": 39, "c": 41, "v": 10}]
    out = upsert_minute(bars, Snap(), "60m")
    new = [b for b in out if b["t"].endswith("1100")]
    assert new
    assert new[0]["o"] == new[0]["h"] == new[0]["l"] == new[0]["c"] == 50.0


def test_desc_channel_points_down():
    lo, hi = channel_band_at("desc", 100.0, 8.0)
    assert hi == 100.0 and lo == 92.0
    lo2, hi2 = channel_band_at("asc", 100.0, 8.0)
    assert lo2 == 100.0 and hi2 == 108.0


def test_zone_dist_sign_follows_close_vs_mid():
    assert zone_dist_pct(100, 110) > 0
    assert zone_dist_pct(100, 90) < 0


def test_qty60_does_not_divide_by_1000():
    assert qty60_lots_from_series([1000, 2000]) == 1500


def test_unified_identity_shape_without_db():
    ident = resolve_unified_industry_identity("", "2330", quote_source="daily_quotes")
    assert ident["market_zh"] == "上市"
    assert ident["themes"] == []
    head = unified_industry_header(
        {
            "market_zh": "上櫃",
            "official_industry": "光電",
            "fine_chain": "其他",
            "primary_theme": "光通訊",
        }
    )
    assert "其他" not in head
    assert "★光通訊" in head
