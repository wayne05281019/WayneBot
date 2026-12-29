# -*- coding: utf-8 -*-
"""PR F1-TRADES：富果逐筆百萬大單、限損試算、live-tick 早退 price_source。全程 mock，零外網。"""
from datetime import datetime
import json
import math

import pytest

import fugle_client as fc
import position_sizer as ps
import terminal_v2_api as api

from test_pr_f1_fugle_quotebus import NOW, db, fugle, legacy, clock  # noqa: F401
from test_phase4a_terminal_v2 import _FakeHandler

pytestmark = pytest.mark.smoke
FLOW9 = {"outer_ratio", "net_buy_5m", "large_order_buy", "large_order_sell",
         "vwap", "rs_vs_taiex", "source", "market_status", "as_of_ts"}


def _trade(symbol, price, size, **over):
    body = {"symbol": symbol, "price": price, "size": size, "date": "20261221", "isTrial": False}
    body.update(over)
    return body


def _risk(shares, entry, defense, kind="stock", discount=1.0, floor=20, odd=False):
    tax = ps.TAX_RATE[kind]
    buy_n = entry * shares
    sell_n = defense * shares
    fee_floor = 1 if odd else floor

    def fee(notional):
        return max(int(math.floor(notional * 0.001425 * discount)), fee_floor)

    rt = fee(buy_n) + fee(sell_n) + int(math.floor(sell_n * tax))
    return abs(entry - defense) * shares + rt


def test_million_twd_counts_shares_not_lots():
    book = fc.LargeOrderBook()
    # 上市櫃 size＝張；100 元×10 張＝100 萬，5 張底線仍為 100 萬。
    hit = book.ingest_trade_event(_trade("AA", 100, 10, aggressor="buy"))
    miss = book.ingest_trade_event(_trade("AA", 100, 9, aggressor="buy"))
    row = book.get_large_order_summary("AA")
    assert hit["buy_n"] == 1 and hit["buy_amt"] == 1_000_000.0
    assert hit["threshold_twd"] == 1_000_000
    assert miss is None and row["buy_n"] == 1 and row["sell_n"] == 0
    assert row["buy_amt"] == 1_000_000.0 and "trades" not in row


def test_trial_and_last_trial_are_dropped():
    book = fc.LargeOrderBook()
    assert book.ingest_trade_event(_trade("AA", 500, 5000, isTrial=True, aggressor="buy")) is None
    assert book.ingest_trade_event(_trade("AA", 500, 5000, lastTrial={"price": 500, "size": 5000},
                                         aggressor="buy")) is None
    assert book.get_large_order_summary("AA") is None


def test_side_from_ask_bid_or_honest_skip():
    book = fc.LargeOrderBook()
    book.ingest_trade_event(_trade("AA", 101, 20000, ask=100, bid=99))
    book.ingest_trade_event(_trade("AA", 99, 20000, ask=100, bid=99))
    book.ingest_trade_event(_trade("AA", 100, 20000))
    row = book.get_large_order_summary("AA")
    assert row["buy_n"] == 1 and row["sell_n"] == 1
    assert book.ingest_trade_event(_trade("BB", 100, 20000)) is None


def test_day_rollover_and_bounded_sixteen():
    book = fc.LargeOrderBook()
    book.ingest_trade_event(_trade("OLD", 100, 10, aggressor="buy", date="20261221"))
    book.ingest_trade_event(_trade("NEW", 100, 10, aggressor="sell", date="20261222"))
    assert book.get_large_order_summary("OLD") is None
    assert book.get_large_order_summary("NEW")["sell_n"] == 1
    for i in range(30):
        book.ingest_trade_event(_trade(f"S{i:02d}", 100, 10, aggressor="buy", date="20261222"))
    assert len(book) == 16
    dumped = json.dumps(book._rows, default=str)
    assert "[[" not in dumped


def test_aggregates_and_trades_share_240_slots_and_block_list():
    radar = [f"{8000 + i}" for i in range(250)]
    blocked = lambda s: s in {"ZZ1", "EM1"}
    trades = fc.plan_trades_subscriptions(["OK1", "ZZ1"], ["OK2", "EM1"], radar, blocked)
    aggs = fc.plan_subscriptions(["OK1", "ZZ1"], ["OK2", "EM1"], radar, blocked, trades_n=len(trades))
    assert len(trades) == 16 and "ZZ1" not in trades and "EM1" not in trades
    assert len(aggs) + len(trades) == 240 and len(aggs) == 224
    clipped_a, clipped_t = fc.clip_ws_slots(radar, radar)
    assert len(clipped_t) == 16 and len(clipped_a) + len(clipped_t) == 240
    assert fc.WS_SUB_SOFT == 240 and fc.WS_SUB_LIMIT == 300 and fc.WS_CONN_SOFT == 1


def test_live_tick_large_order_when_subscribed(fugle, legacy, db):
    fc.STREAM.subscribed[fc.slot_key("AB", "trades")] = "1"
    fc.STREAM.ingest_trade_event(_trade("AB", 100, 10, aggressor="buy"))
    row = api.live_tick_view("AB", now=NOW)[1]
    assert set(row["intraday_flow"]) == FLOW9
    assert row["intraday_flow"]["large_order_buy"] == 1
    assert row["intraday_flow"]["large_order_sell"] == 0
    assert row["large_order_summary"]["subscribed"] is True
    assert row["large_order_summary"]["buy_amt_twd"] == 1_000_000.0
    assert row["large_order_summary"]["threshold_twd"] == 1_000_000


def test_live_tick_unsubscribed_keeps_none(fugle, legacy, db):
    fc.STREAM.ingest_trade_event(_trade("AB", 100, 10, aggressor="buy"))
    row = api.live_tick_view("AB", now=NOW)[1]
    assert row["intraday_flow"]["large_order_buy"] is None
    assert row["intraday_flow"]["large_order_sell"] is None
    assert row["large_order_summary"]["subscribed"] is False
    assert row["large_order_summary"]["buy_n"] is None


def test_holiday_and_frozen_price_source_unavailable(fugle, legacy, db):
    xmas = datetime(2026, 12, 25, 10, 0, tzinfo=api.TAIPEI)
    closed = api.live_tick_view("AB", now=xmas)[1]
    assert closed["price_source"] == "unavailable"
    assert closed["intraday_flow"]["large_order_buy"] is None
    assert closed["intraday_flow"]["source"] == "unavailable"
    frozen = api.live_tick_view("EF", now=NOW)[1]
    assert frozen["intraday_status"] == "unavailable_frozen"
    assert frozen["price_source"] == "unavailable"
    assert frozen["intraday_flow"]["large_order_buy"] is None


@pytest.mark.parametrize("kind,tax", [("stock", 0.003), ("etf", 0.001), ("daytrade", 0.0015)])
def test_position_sizer_tax_and_plus_one_lot_exceeds(kind, tax):
    row = ps.calculate_position_size(10_000, 100, 95, kind=kind)
    assert row["tax_rate"] == tax and row["direction"] == "long" and row["lots"] >= 1
    assert row["odd_shares"] == 0 and row["is_odd_lot_only"] is False
    assert row["actual_risk"] <= 10_000
    nxt = _risk((row["lots"] + 1) * 1000, 100, 95, kind)
    assert nxt > 10_000
    assert abs(row["actual_risk"] - _risk(row["total_shares"], 100, 95, kind)) < 1e-6


def test_position_sizer_fee_discount_and_min_fee():
    cheap = ps.calculate_position_size(5_000, 10, 9.5, kind="stock", fee_discount=0.28, min_fee=20)
    assert cheap["fee_discount"] == 0.28
    assert cheap["buy_fee"] >= 20 and cheap["sell_fee"] >= 20
    assert cheap["actual_risk"] <= 5_000


def test_position_sizer_high_price_odd_lot_and_short_and_zero():
    high = ps.calculate_position_size(30_000, 2000, 1900, kind="stock")
    assert high["lots"] == 0 and high["odd_shares"] > 0 and high["is_odd_lot_only"] is True
    assert high["total_shares"] < 1000 and high["actual_risk"] <= 30_000
    short = ps.calculate_position_size(8_000, 90, 100, kind="stock")
    assert short["direction"] == "short" and short["actual_risk"] <= 8_000
    zero = ps.calculate_position_size(1, 100, 1, kind="stock")
    assert zero["total_shares"] == 0 and zero["actual_risk"] == 0.0


def test_position_size_http_ok_and_400():
    h = _FakeHandler("/api/v2/position-size?max_loss_twd=10000&entry_px=100&defense_px=95&kind=stock")
    api.handle_request(h, "/api/v2/position-size")
    body = json.loads(h.wfile.getvalue())
    assert h.code == 200 and body["ok"] is True and body["lots"] >= 1
    assert h.sent["Cache-Control"] == "no-store"
    for query in (
        "max_loss_twd=10000&entry_px=100&defense_px=100",
        "max_loss_twd=0&entry_px=100&defense_px=95",
        "max_loss_twd=10000&entry_px=100&defense_px=95&kind=warrant",
    ):
        bad = _FakeHandler("/api/v2/position-size?" + query)
        api.handle_request(bad, "/api/v2/position-size")
        err = json.loads(bad.wfile.getvalue())
        assert bad.code == 400 and err["ok"] is False and err["error"]
