"""高低卡／估值卡月線乖離與溫度計共用一支：月線含今日盤中價（2408 12/11：-6.7% 對 -7.9%、4.8°C 對 16°C）。"""
import os

import numpy as np
import pandas as pd
import pytest

from decision_card_signals import card_bias_and_temperature, compute_card_temperature


def _navigator_last(closes):
    """複製高低卡 wayne_navigator 的滾動欄，取末列。"""
    s = pd.Series(closes, dtype=float)
    ma20 = s.rolling(20, min_periods=1).mean()
    bias = (((s - ma20) / ma20) * 100.0).round(1)
    h20, l20 = s.rolling(20, min_periods=1).max(), s.rolling(20, min_periods=1).min()
    h60, l60 = s.rolling(60, min_periods=1).max(), s.rolling(60, min_periods=1).min()
    m60 = s.rolling(60, min_periods=1).mean()
    i = len(s) - 1
    t = compute_card_temperature(
        float(s.iloc[i]), float(h20.iloc[i]), float(l20.iloc[i]), float(bias.iloc[i]),
        high60=float(h60.iloc[i]), low60=float(l60.iloc[i]), ma60=float(m60.iloc[i]),
    )
    return float(bias.iloc[i]), t


@pytest.mark.parametrize("seed", range(6))
def test_shared_equals_high_low_card_rolling(seed):
    rng = np.random.default_rng(seed)
    closes = list(np.round(300 * np.cumprod(1 + rng.normal(0, 0.03, 90)), 1))
    assert card_bias_and_temperature(closes) == _navigator_last(closes)


def test_2408_live_bar_is_in_ma20():
    t1 = [377, 340, 329, 325, 293.5, 264.5, 281, 309, 278.5, 306, 308, 338.5, 369, 357.5, 369,
          358.5, 334, 328.5, 314.5, 325.0]
    bias_live, _ = card_bias_and_temperature(t1 + [299.75])
    assert bias_live == -6.7
    # 舊估值卡：T-1 月線配盤中價＝-7.9%，不准再出現
    ma20_t1 = sum(t1) / 20
    assert round((299.75 - ma20_t1) / ma20_t1 * 100, 1) == -7.9


def test_too_short_returns_none():
    assert card_bias_and_temperature([100.0] * 19) == (None, None)
    assert card_bias_and_temperature([]) == (None, None)


_DB = "/tmp/ew6.db"


@pytest.mark.skipif(not os.path.exists(_DB), reason="no local 2408 db")
def test_flagship_card_uses_shared_numbers():
    import sqlite3

    from lookup_flagship_card_html import build_flagship_payload

    con = sqlite3.connect(_DB)
    closes = [r[0] for r in con.execute(
        "SELECT close FROM daily_quotes WHERE stock_id='2408' AND date<='20261210' AND close>0 ORDER BY date")]
    con.close()
    bias, temp = card_bias_and_temperature(closes + [299.5])
    p = build_flagship_payload(_DB, "2408", as_of="20261210", live_close=299.5, live_pct=-7.85)
    stat = {k: v for k, v, _ in p["stat4"]}
    assert stat["月線乖離"] == f"{bias:+.1f}%"
    assert stat["溫度計"].startswith(f"{temp:.1f}°C")
