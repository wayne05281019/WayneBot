import pytest

import live_quote
from live_quote import _last_price, snap_tw_tick, tw_tick_size


@pytest.fixture(autouse=True)
def _clean_last_trade():
    live_quote._LAST_TRADE.clear()
    yield
    live_quote._LAST_TRADE.clear()


@pytest.mark.parametrize(
    "px,tick",
    [(9.99, 0.01), (10.0, 0.05), (49.95, 0.05), (50.0, 0.1), (99.9, 0.1), (100.0, 0.5),
     (499.5, 0.5), (500.0, 1.0), (999.0, 1.0), (1000.0, 5.0), (11915.0, 5.0)],
)
def test_stock_tick_bands(px, tick):
    assert tw_tick_size(px) == tick


def test_etf_ticks_not_stock_ticks():
    assert tw_tick_size(45.0, etf=True) == 0.01
    assert tw_tick_size(70.35, etf=True) == 0.05
    assert snap_tw_tick(70.35, etf=True) == 70.35


@pytest.mark.parametrize("raw,want", [(299.75, 300.0), (299.7, 299.5), (208.25, 208.5), (63.35, 63.4), (325.0, 325.0)])
def test_snap_to_legal_tick(raw, want):
    assert snap_tw_tick(raw) == want


def _item(z, b="-", a="-", y="325.0000", sid="2408", d="20261211"):
    return {"c": sid, "d": d, "z": z, "b": b, "a": a, "y": y}


def test_blank_z_snaps_book_mid_not_half_tick():
    px = _last_price(_item("-", b="299.5000_299.0000_", a="300.0000_300.5000_"), 325.0)
    assert px == 300.0
    assert px != 299.75


def test_blank_z_reuses_last_valid_trade_when_inside_spread():
    assert _last_price(_item("300.0000"), 325.0) == 300.0
    assert _last_price(_item("-", b="299.5000_", a="300.0000_"), 325.0) == 300.0
    # 換日不沿用昨天最後一筆；隔日 prev 落在盤外改採五檔中價
    assert _last_price(_item("-", b="299.5000_", a="300.0000_", d="20261212"), 325.0) == 300.0


def test_limit_down_locked_no_bid_uses_ask():
    """開盤一字跌停鎖死：沒成交、委買空，只有委賣一＝跌停價。"""
    item = _item("-", b="-", a="292.5000_293.0000_", y="325.0000")
    assert _last_price(item, 325.0) == 292.5


def test_empty_book_falls_back_to_yesterday_close():
    assert _last_price(_item("-", b="-", a="-"), 325.0) == 325.0
    assert _last_price(_item("-", b="-", a="-"), 0.0) == 0.0


def test_stale_prev_outside_spread_uses_book_mid():
    item = _item("-", b="299.0000_", a="300.0000_")
    assert _last_price(item, 325.0) == 299.5
    live_quote._LAST_TRADE[("2408", "20261211")] = 301.0
    assert _last_price(item, 325.0) == 299.5
