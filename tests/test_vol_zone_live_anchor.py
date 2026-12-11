"""爆大量日近窗：帶不帶今日盤中柱，選出的爆大量日必須相同（2408 12/11：10/13 vs 10/15 打架）。"""
import pandas as pd

from biaoke_brain import volume_first_price
from vol_zone_chart import find_volume_zone, pick_vol_zone_core


def _official(n=42):
    days = [d.strftime("%Y%m%d") for d in pd.bdate_range(end="2026-12-10", periods=n)]
    rows = []
    for i, d in enumerate(days):
        hi, lo, vol = 340.0, 320.0, 30000.0
        if i == 1:
            hi, lo, vol = 510.0, 481.5, 96848.0
        elif i == 3:
            hi, lo, vol = 457.0, 432.5, 78464.0
        rows.append({"date": d, "open": 330.0, "high": hi, "low": lo, "close": 325.0, "volume": vol, "is_live": False})
    return rows


def _with_live(rows):
    live = {"date": "20261211", "open": 324.0, "high": 326.0, "low": 298.0, "close": 299.5,
            "volume": 15420.0, "is_live": True}
    return rows + [live]


def _core(rows):
    return pick_vol_zone_core(
        dates=[r["date"] for r in rows], highs=[r["high"] for r in rows], lows=[r["low"] for r in rows],
        closes=[r["close"] for r in rows], vols=[r["volume"] for r in rows],
        skippable=[bool(r.get("is_live")) for r in rows], lookback=40,
    )


def test_core_same_day_with_or_without_live_bar():
    base = _official()
    a, b = _core(base), _core(_with_live(base))
    assert a["date"] == b["date"] == base[1]["date"]
    assert (a["high"], a["low"]) == (b["high"], b["low"]) == (510.0, 481.5)


def test_volume_first_price_and_find_volume_zone_agree():
    base = _official()
    s0 = volume_first_price(base, lookback=40)
    s1 = volume_first_price(_with_live(base), lookback=40)
    assert str(s0.get("spike_date")).replace("-", "")[:8] == str(s1.get("spike_date")).replace("-", "")[:8] == base[1]["date"]
    z0 = find_volume_zone(pd.DataFrame(base))
    z1 = find_volume_zone(pd.DataFrame(_with_live(base)))
    assert z0 and z1
    d0 = str(z0.get("date")).replace("-", "")[:8]
    d1 = str(z1.get("date")).replace("-", "")[:8]
    assert d0 == d1 == base[1]["date"]
