"""口徑防呆：防守不高於現價、跌停不寫健康、盤中觸價有兩種戳記。"""
import pandas as pd

from dual_scenario import ScenarioBranch, DualScenarioPlan
from face_guard import apply_script_guard, apply_structure_guard
from intraday_dual_track import (
    IntradaySnapshot, MarketMode, MODE_LIVE, T1Levels, coord_lines, four_quadrant, projected_volume,
)
from main_force_intent import read_intent


def _df(rows):
    return pd.DataFrame(rows)


def test_bull_hold_stays_under_close():
    close = 100.0
    df = _df({
        "date": pd.date_range("2026-01-01", periods=30, freq="B"),
        "open": [100] * 30, "high": [110] * 30, "low": [90] * 30, "close": [100] * 30, "volume": [1000] * 30,
    })
    prim = ScenarioBranch("PRIMARY", "主劇本 (守穩 120.0)", "守穩 120", close, [130], next_defense=120)
    alt = ScenarioBranch("ALTERNATE", "備用", "破", 120, [140, 140], next_defense=80, rising=False)
    dual = DualScenarioPlan(True, 120, "劇本分界 120", "x", 80, prim, alt)

    class Trail:
        trail_stop = 130.0

    class R:
        mode = "BOTTOM_ABC_BOUNCE"
        layer = 2
        wave4_state = type("W", (), {"label": "舊分界", "state": "STATE_BROKEN", "subs": []})()
        stage_lines = ["第4浪狀態：舊分界｜不該留下"]
        flip_lines = []
        invalidation_price = 80.0
        fib_levels = {"B回測 0.618": 95.0}
        targets = {}
        major_pivots = []
        dual_scenario = dual
        chart_pattern = None
        intent = None
        plan = Trail

    res = R()
    apply_structure_guard(res, df)
    assert res.wave4_state is None
    assert res.plan.trail_stop <= res.dual_scenario.pivot_price < close
    assert res.dual_scenario.pivot_price >= res.invalidation_price
    assert all(t < res.dual_scenario.pivot_price for t in res.dual_scenario.alternate.target_prices)
    res.face = {}
    apply_script_guard(res, df)
    body = " ".join(s[2] for s in res.face["scripts"])
    assert "178~178" not in body
    assert "第5浪" not in body


def test_limit_down_blocks_healthy_wash():
    n = 12
    df = _df({
        "date": pd.date_range("2026-01-01", periods=n, freq="B"),
        "open": [100] * n,
        "high": [100] * (n - 1) + [90],
        "low": [99] * (n - 1) + [90],
        "close": [100] * (n - 1) + [90],
        "volume": [1000] * (n - 1) + [800],
    })

    class R:
        mode = "IMPULSE_BULL"
        fib_levels = {}
        targets = {}
        invalidation_price = 80
        defense_level = None
        plan = None

    it = read_intent(df, R())
    text = "\n".join(it.lines)
    assert "跌停" in text
    assert "多頭控盤健康" not in text
    assert "籌碼鎖定洗盤：" not in text


def test_live_touch_stamp_and_projected_volume():
    assert projected_volume(1000, 9 * 60 + 60) > 1000
    snap = IntradaySnapshot(
        symbol="2330", name="台積電", market="TW",
        mode=MarketMode(MODE_LIVE, ""),
        today="20261212", quote_ts="10:30", quote_min=10 * 60 + 30,
        price=90, open=100, high=100, low=90, cum_lots=5000, ref_price=100,
    )
    lv = T1Levels(close=100, defense=95, defense_name="防守", inv=80, ladder=[(95, "防守"), (110, "壓力")], side="bull")
    w = four_quadrant(snap, lv)
    lines = "\n".join(coord_lines(snap, w))
    assert "⚡盤中即時觸價" in lines
    assert "收盤實質確認" in lines
