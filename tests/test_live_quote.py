import pandas as pd
import pytest

import live_quote
from live_quote import (
    append_live_bar,
    calc_vol_rank_120,
    is_live_merge_window,
    live_vol_rank_120,
    mis_ex_ch,
    _channels,
)


def test_calc_vol_rank_120_highest_is_one():
    assert calc_vol_rank_120([100, 200, 500, 300, 800]) == 1


def test_calc_vol_rank_120_lowest_is_window_size():
    assert calc_vol_rank_120([800, 700, 600, 500, 100]) == 5


def test_calc_vol_rank_120_mid_rank():
    assert calc_vol_rank_120([100, 200, 150, 180, 120]) == 4


def test_append_live_bar_updates_existing_today_row(monkeypatch):
    import live_quote

    monkeypatch.setattr(live_quote, "is_live_merge_window", lambda now=None: True)
    monkeypatch.setattr(
        live_quote,
        "fetch_mis_quote",
        lambda sid, mkt="": {
            "stock_name": "台積電",
            "open": 99.0,
            "high": 102.0,
            "low": 98.0,
            "close": 101.0,
            "volume": 55000,
            "pct_change": 2.0,
            "update_time": "10:35:00",
        },
    )
    monkeypatch.setattr(live_quote, "taipei_today_str", lambda: "20260901")
    df = pd.DataFrame(
        [
            {"date": "20260829", "close": 95.0, "volume": 10000},
            {"date": "20260901", "close": 96.0, "volume": 8000, "is_live": True},
        ]
    )
    out = append_live_bar(df, "2330")
    assert int(out.iloc[-1]["volume"]) == 55000
    assert float(out.iloc[-1]["close"]) == 101.0
    assert bool(out.iloc[-1]["is_live"]) is True


def test_append_live_bar_does_not_overwrite_official_today(monkeypatch):
    import live_quote

    monkeypatch.setattr(live_quote, "is_live_merge_window", lambda now=None: True)
    monkeypatch.setattr(
        live_quote,
        "fetch_mis_quote",
        lambda sid, mkt="": {
            "stock_name": "台積電",
            "open": 99.0,
            "high": 102.0,
            "low": 98.0,
            "close": 101.0,
            "volume": 55000,
            "pct_change": 2.0,
            "update_time": "13:40:00",
        },
    )
    monkeypatch.setattr(live_quote, "taipei_today_str", lambda: "20260901")
    df = pd.DataFrame(
        [
            {"date": "20260829", "close": 95.0, "volume": 10000},
            {"date": "20260901", "close": 100.0, "volume": 20000},
        ]
    )
    out = append_live_bar(df, "2330")
    assert float(out.iloc[-1]["close"]) == 100.0
    assert int(out.iloc[-1]["volume"]) == 20000


def test_append_live_bar_appends_when_missing_today(monkeypatch):
    import live_quote

    monkeypatch.setattr(live_quote, "is_live_merge_window", lambda now=None: True)
    monkeypatch.setattr(
        live_quote,
        "fetch_mis_quote",
        lambda sid, mkt="": {
            "stock_name": "台積電",
            "open": 99.0,
            "high": 102.0,
            "low": 98.0,
            "close": 101.0,
            "volume": 12000,
            "pct_change": 2.0,
            "update_time": "11:05:00",
        },
    )
    monkeypatch.setattr(live_quote, "taipei_today_str", lambda: "20260901")
    df = pd.DataFrame([{"date": "20260829", "close": 95.0, "volume": 10000}])
    out = append_live_bar(df, "2330")
    assert len(out) == 2
    assert str(out.iloc[-1]["date"]) == "20260901"
    assert int(out.iloc[-1]["volume"]) == 12000


def test_append_live_bar_skips_weekend_new_day(monkeypatch):
    """週六即使硬開盤中窗，也不要生出一根假 K 蓋掉上個交易日官方收。"""
    import live_quote

    monkeypatch.setattr(live_quote, "is_live_merge_window", lambda now=None: True)
    monkeypatch.setattr(
        live_quote,
        "fetch_mis_quote",
        lambda sid, mkt="": {
            "stock_name": "台積電",
            "open": 99.0,
            "high": 102.0,
            "low": 98.0,
            "close": 101.0,
            "volume": 12000,
            "pct_change": 2.0,
            "update_time": "11:05:00",
        },
    )
    monkeypatch.setattr(live_quote, "taipei_today_str", lambda: "20260905")
    df = pd.DataFrame([{"date": "20260904", "close": 95.0, "volume": 10000}])
    out = append_live_bar(df, "2330")
    assert len(out) == 1
    assert float(out.iloc[-1]["close"]) == 95.0


def test_live_vol_rank_120_uses_live_volume(tmp_path):
    import sqlite3

    db = tmp_path / "t.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, volume INTEGER)"
    )
    for i, vol in enumerate([100, 200, 300, 400, 500, 600, 700, 800, 900, 1000], start=1):
        conn.execute(
            "INSERT INTO daily_quotes VALUES (?, ?, ?)",
            (f"2026082{i:02d}", "2330", vol),
        )
    conn.commit()
    conn.close()
    assert live_vol_rank_120(str(db), "2330", 950) == 2
    assert live_vol_rank_120(str(db), "2330", 50) == 11


def test_is_live_merge_window_hours(monkeypatch):
    import live_quote
    from datetime import datetime
    from zoneinfo import ZoneInfo

    def fake_now():
        return datetime(2026, 9, 1, 10, 0, tzinfo=ZoneInfo("Asia/Taipei"))

    monkeypatch.setattr(live_quote, "taipei_now", fake_now)
    assert is_live_merge_window() is True

    def early():
        return datetime(2026, 9, 1, 8, 0, tzinfo=ZoneInfo("Asia/Taipei"))

    monkeypatch.setattr(live_quote, "taipei_now", early)
    assert is_live_merge_window() is False

    def saturday():
        return datetime(2026, 8, 29, 10, 0, tzinfo=ZoneInfo("Asia/Taipei"))

    monkeypatch.setattr(live_quote, "taipei_now", saturday)
    assert is_live_merge_window() is False

    def after_close_before_fuse():
        return datetime(2026, 9, 4, 16, 10, tzinfo=ZoneInfo("Asia/Taipei"))

    monkeypatch.setattr(live_quote, "taipei_now", after_close_before_fuse)
    assert is_live_merge_window() is True

    def fuse_done():
        return datetime(2026, 9, 4, 16, 30, tzinfo=ZoneInfo("Asia/Taipei"))

    monkeypatch.setattr(live_quote, "taipei_now", fuse_done)
    assert is_live_merge_window() is False

    def midautumn_friday():
        return datetime(2026, 9, 25, 10, 0, tzinfo=ZoneInfo("Asia/Taipei"))

    monkeypatch.setattr(live_quote, "taipei_now", midautumn_friday)
    assert is_live_merge_window() is False


def test_mis_ex_ch_otc_uses_tw_not_yahoo_two():
    """上櫃 MIS 是 otc_3078.tw；.two 會回空列，查股只好走 Yahoo 假十字 K。"""
    assert mis_ex_ch("3078", "TWO") == "otc_3078.tw"
    assert mis_ex_ch("3078", "OTC") == "otc_3078.tw"
    assert mis_ex_ch("2330", "TW") == "tse_2330.tw"
    assert _channels("3078", "TWO")[0] == "otc_3078.tw"
    assert all(not ch.endswith(".two") for ch in _channels("3078", "TWO"))
    assert all(not ch.endswith(".two") for ch in _channels("2330", "TW"))


def test_mis_limit_up_blank_z_uses_first_positive_bid_not_hl_mid():
    """3443 漲停：MIS z='-'、買盤 0_7150_…、賣盤空。舊邏輯 (高+低)/2＝6830。"""
    from live_quote import _first_book, _last_price

    assert _first_book("0.0000_7150.0000_7145.0000_7140.0000_7135.0000_") == 7150.0
    assert _first_book("-") == 0.0
    item = {
        "z": "-",
        "o": "6600.0000",
        "h": "7150.0000",
        "l": "6510.0000",
        "y": "6500.0000",
        "b": "0.0000_7150.0000_7145.0000_7140.0000_7135.0000_",
        "a": "-",
    }
    assert _last_price(item, 6500.0) == 7150.0
    assert _last_price(item, 6500.0) != 6830.0


def test_fetch_mis_quote_skips_empty_channel_then_otc_tw(monkeypatch):
    import live_quote

    calls = []

    class _Resp:
        def __init__(self, payload):
            self.status_code = 200
            self._payload = payload

        def json(self):
            return self._payload

    def fake_get(url, timeout=None):
        calls.append(url)
        if "otc_3078.tw" in url:
            return _Resp(
                {
                    "msgArray": [
                        {
                            "c": "3078",
                            "n": "僑威",
                            "z": "-",
                            "o": "45.9000",
                            "h": "46.0000",
                            "l": "44.8000",
                            "y": "46.1000",
                            "v": "388",
                            "t": "10:19:45",
                            "b": "44.8500_44.8000_",
                            "a": "44.9000_44.9500_",
                        }
                    ]
                }
            )
        return _Resp({"msgArray": [{"c": "", "z": "-"}]})

    monkeypatch.setattr(live_quote._SESSION, "get", fake_get)
    live_quote._QUOTE_CACHE.clear()
    rt = live_quote.fetch_mis_quote("3078", "TWO")
    assert rt is not None
    assert rt["open"] == 45.9
    assert rt["high"] == 46.0
    assert rt["low"] == 44.8
    assert rt["yesterday_close"] == 46.1
    assert {rt["open"], rt["high"], rt["low"]} != {rt["close"]}
    assert any("otc_3078.tw" in u for u in calls)
    assert not any(".two" in u for u in calls)


def test_append_live_bar_keeps_chinese_name_when_yahoo_english(monkeypatch):
    import live_quote
    import pandas as pd

    yahoo_rt = {
        "stock_name": "Taiwan Semiconductor Manufacturing Company Limited",
        "open": 99.0,
        "high": 102.0,
        "low": 98.0,
        "close": 101.0,
        "volume": 55000,
        "pct_change": 2.0,
        "update_time": "13:45:00",
        "source": "yahoo",
    }
    monkeypatch.setattr(live_quote, "is_live_merge_window", lambda now=None: True)
    monkeypatch.setattr(live_quote, "taipei_today_str", lambda: "20260901")
    df = pd.DataFrame(
        [
            {
                "date": "20260829",
                "stock_name": "台積電",
                "open": 95.0,
                "high": 96.0,
                "low": 94.0,
                "close": 95.0,
                "volume": 10000,
            }
        ]
    )
    out = live_quote.append_live_bar(df, "2330", merge_live=True, live_quote=yahoo_rt)
    assert str(out.iloc[-1]["stock_name"]) == "台積電"
    assert float(out.iloc[-1]["close"]) == 101.0


def test_append_live_bar_mis_chinese_fills_code_name(monkeypatch):
    import live_quote
    import pandas as pd

    mis_rt = {
        "stock_name": "台積電",
        "open": 99.0,
        "high": 102.0,
        "low": 98.0,
        "close": 101.0,
        "volume": 12000,
        "pct_change": 2.0,
        "update_time": "11:05:00",
    }
    monkeypatch.setattr(live_quote, "is_live_merge_window", lambda now=None: True)
    monkeypatch.setattr(live_quote, "taipei_today_str", lambda: "20260901")
    df = pd.DataFrame(
        [{"date": "20260829", "stock_name": "2330", "close": 95.0, "volume": 10000}]
    )
    out = live_quote.append_live_bar(df, "2330", merge_live=True, live_quote=mis_rt)
    assert str(out.iloc[-1]["stock_name"]) == "台積電"


def test_append_live_bar_keeps_etf_official_mixed_name(monkeypatch):
    import live_quote
    import pandas as pd

    yahoo_rt = {
        "stock_name": "Yuanta Daily S&P 500 Bull 2X ETF",
        "open": 19.0,
        "high": 19.5,
        "low": 18.8,
        "close": 19.2,
        "volume": 800,
        "pct_change": 1.0,
        "update_time": "13:40:00",
        "source": "yahoo",
    }
    monkeypatch.setattr(live_quote, "is_live_merge_window", lambda now=None: True)
    monkeypatch.setattr(live_quote, "taipei_today_str", lambda: "20260901")
    df = pd.DataFrame(
        [
            {
                "date": "20260829",
                "stock_name": "期元大S&P日圓正2",
                "close": 19.0,
                "volume": 100,
            }
        ]
    )
    out = live_quote.append_live_bar(df, "00706L", merge_live=True, live_quote=yahoo_rt)
    assert str(out.iloc[-1]["stock_name"]) == "期元大S&P日圓正2"


@pytest.mark.production_db
def test_live_yahoo_decision_card_keeps_official_chinese_name(monkeypatch):
    """MIS 空白走 Yahoo 時，高低卡標題仍是官方中文股名。"""
    import sqlite3

    from tests.conftest import require_production_db
    from wayne_navigator import NavigatorEngine

    db = require_production_db()
    monkeypatch.setattr(live_quote, "is_live_merge_window", lambda now=None: True)
    monkeypatch.setattr(live_quote, "taipei_today_str", lambda: "20260910")
    conn = sqlite3.connect(db)
    close = conn.execute(
        "SELECT close FROM daily_quotes WHERE stock_id='2330' ORDER BY date DESC LIMIT 1"
    ).fetchone()[0]
    conn.close()
    px = float(close)
    rt = {
        "stock_name": "Taiwan Semiconductor Manufacturing Company Limited",
        "open": px,
        "high": px + 5,
        "low": px - 5,
        "close": px,
        "volume": 20000,
        "pct_change": 0.2,
        "update_time": "13:45:00",
        "source": "yahoo",
    }
    card = NavigatorEngine(db).get_decision_card("2330", merge_live=True, live_quote=rt)
    assert not card.get("error"), card.get("error")
    assert card["stock_name"] == "台積電"


def test_parse_mis_index_rejects_z119_fake_crash():
    """12/3 09:41 話筒三窗：z=119 → −99.71% 假崩；指數解析必須拒。"""
    from live_quote import _parse_mis_index_item

    item = {
        "n": "發行量加權股價指數",
        "z": "119",
        "y": "41252.01",
        "o": "41212.15",
        "h": "41928.33",
        "l": "41034.21",
        "m": "100",
        "d": "20261203",
        "t": "09:41:00",
    }
    assert _parse_mis_index_item(item, "加權指數") is None


def test_parse_mis_index_ignores_stock_bid_book_fallback():
    """指數沒有委託簿：z 空時不准吃 b/a 五檔（會吐出 119）。"""
    from live_quote import _mis_index_last_price, _parse_mis_index_item

    item = {
        "n": "發行量加權股價指數",
        "z": "-",
        "y": "41252.01",
        "o": "41212.15",
        "h": "41928.33",
        "l": "41034.21",
        "b": "0.0000_119.0000_",
        "a": "-",
        "m": "100",
        "d": "20261203",
    }
    assert _mis_index_last_price(item) == 0.0
    assert _parse_mis_index_item(item, "加權指數") is None


def test_parse_mis_index_accepts_normal_quote():
    from live_quote import _parse_mis_index_item

    item = {
        "n": "發行量加權股價指數",
        "z": "41870.76",
        "y": "41252.01",
        "o": "41212.15",
        "h": "41928.33",
        "l": "41034.21",
        "m": "6838650",
        "d": "20261203",
        "t": "11:37:20",
    }
    got = _parse_mis_index_item(item, "加權指數")
    assert got is not None
    assert abs(float(got["price"]) - 41870.76) < 0.01
    assert abs(float(got["pct_change"]) - 1.5) < 0.05
