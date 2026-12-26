# -*- coding: utf-8 -*-
"""PR 5.5C-2B：階段 C 原生近端防守＋STOCK_ZERO_DIST 上收。正式碼零代號特判。"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import elliott_wave_engine as ew
import single_verdict as sv
import structure_readout as sr

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "wayne_market.db"
PROD = ("single_verdict.py", "structure_readout.py")


def _dates(n: int, start: str = "2025-06-02") -> list:
    return [d.strftime("%Y%m%d") for d in pd.bdate_range(start, periods=n)]


def _bar(day, o, h, lo, c, v=2000.0):
    return {"date": f"2026{day:04d}", "open": o, "high": h, "low": lo, "close": c, "volume": v}


def _frame(bars):
    return pd.DataFrame(bars).reset_index(drop=True)


def _scan():
    return {"primary": None, "alternatives": [], "elim_rows": []}


def _res(**over):
    base = dict(
        structure_role="UNSET", c_follow="", major_pivots=[], targets={}, mode="FALLBACK",
        invalidation_price=None, post_break={}, mtf_60_dir=None, bars60=None,
    )
    base.update(over)
    return SimpleNamespace(**base)


def _wave4_res(*, w0=80.0, w1=90.0, w4=95.0, i0=10, i1=20, i4=38):
    return _res(
        mode="IMPULSE_BULL",
        major_pivots=[
            ("(0)起漲", ew.Pivot(i0, "01/16", w0, "L")),
            ("(1)", ew.Pivot(i1, "01/30", w1, "H")),
            ("(4)", ew.Pivot(i4, "02/20", w4, "L")),
        ],
    )


# ── 合成：階段 C 近端防守 ───────────────────────────────────────


def test_stage_c_uses_recent_platform_low_not_20d_floor():
    bars = [_bar(101 + i, 40.0, 41.0, 32.0, 40.0) for i in range(20)]
    bars[-5] = _bar(121, 48.0, 50.0, 46.2, 46.3)
    bars[-4] = _bar(122, 48.0, 51.0, 48.0, 50.8)
    bars[-3] = _bar(123, 51.5, 55.8, 51.0, 55.8)
    bars[-2] = _bar(124, 56.5, 57.7, 52.6, 55.9)
    bars[-1] = _bar(125, 56.0, 57.5, 53.0, 54.7)
    df = _frame(bars)
    close = float(df["close"].iloc[-1])
    d, inv = sv._source_levels(
        close, close + 10.0, close + 20.0, "bull",
        {"primary_code": "PARABOLIC_RUN"}, _scan(), df, _res(),
    )
    assert d == pytest.approx(52.6)
    assert inv <= d < close
    assert d > float(df["low"].iloc[-20:].min()) + 1.0


def test_stage_c_prefers_3bar_pivot_in_last_five():
    bars = [_bar(101 + i, 70.0, 72.0, 43.0, 70.0) for i in range(20)]
    bars[-5] = _bar(121, 75.5, 78.4, 73.8, 78.4)
    bars[-4] = _bar(122, 78.4, 82.9, 76.7, 82.8)
    bars[-3] = _bar(123, 82.7, 83.8, 79.1, 80.8)
    bars[-2] = _bar(124, 81.7, 82.7, 77.6, 79.1)
    bars[-1] = _bar(125, 81.9, 84.8, 79.7, 83.0)
    df = _frame(bars)
    close = float(df["close"].iloc[-1])
    d, inv = sv._source_levels(
        close, close + 8.0, close + 16.0, "bull",
        {"primary_code": "PARABOLIC_RUN"}, _scan(), df, _res(),
    )
    assert d == pytest.approx(77.6)
    assert inv <= d < close


def test_stage_c_falls_back_to_ma5_when_five_day_lows_are_broken():
    bars = [_bar(101 + i, 100.0, 102.0, 50.0, 100.0) for i in range(16)]
    for j, c in enumerate((100.0, 102.0, 104.0, 106.0, 110.0)):
        bars.append(_bar(130 + j, c, c + 2.0, 111.0 if j < 4 else 108.0, c))
    df = _frame(bars)
    close = float(df["close"].iloc[-1])
    d, inv = sv._source_levels(
        close, close + 20.0, close + 40.0, "bull",
        {"primary_code": "PARABOLIC_RUN"}, _scan(), df, _res(),
    )
    ma5 = float(df["close"].astype(float).iloc[-5:].mean())
    assert ma5 < close
    assert d == pytest.approx(ma5)
    assert inv <= d < close
    assert d != pytest.approx(float(df["low"].iloc[-20:].min()))


def test_legal_wave4_parabolic_does_not_take_stage_c_branch():
    bars = [_bar(101 + i, 100.0 + i, 102.0 + i, 99.0 + i, 101.0 + i) for i in range(40)]
    bars[-1] = _bar(141, 130.0, 132.0, 124.5, 131.5)
    df = _frame(bars)
    close = 131.5
    res = _wave4_res(w0=80.0, w1=106.5, w4=124.5, i0=5, i1=12, i4=38)
    assert sr.wave_structure_anchors(res, close) is not None
    d, inv = sv._source_levels(
        close, close + 10.0, close + 20.0, None,
        {"primary_code": "PARABOLIC_RUN"}, _scan(), df, res,
    )
    assert d == pytest.approx(124.5)
    assert inv == pytest.approx(106.5)
    assert inv <= d < close


def test_far_wave4_on_parabolic_uses_five_day_near_low():
    bars = [_bar(101 + i, 700.0, 710.0, 600.0, 700.0) for i in range(20)]
    bars[-5] = _bar(121, 900.0, 912.0, 874.0, 874.0)
    bars[-4] = _bar(122, 891.0, 910.0, 862.0, 864.0)
    bars[-3] = _bar(123, 875.0, 945.0, 867.0, 909.0)
    bars[-2] = _bar(124, 906.0, 956.0, 887.0, 955.0)
    bars[-1] = _bar(125, 990.0, 1045.0, 981.0, 1045.0)
    df = _frame(bars)
    close = 1045.0
    res = _wave4_res(w0=500.0, w1=603.0, w4=761.0, i0=2, i1=6, i4=10)
    anchors = sr.wave_structure_anchors(res, close)
    assert anchors is not None
    assert (close - float(anchors["defense"])) / close > sr.FAR_DEFENSE_MIN_CAP
    d, inv = sv._source_levels(
        close, 761.0, 603.0, "bull",
        {"primary_code": "PARABOLIC_RUN"}, _scan(), df, res,
    )
    assert d == pytest.approx(862.0)
    assert inv <= d < close
    assert d > 777.0 and d > 759.0


def test_stage_c_beyond_far_cap_falls_through_to_structure_floor():
    bars = [_bar(101 + i, 8.2, 8.25, 8.15, 8.2) for i in range(20)]
    bars[-6] = _bar(120, 6.5, 6.9, 4.50, 6.5)
    bars[-5] = _bar(121, 6.4, 7.1, 6.4, 6.4)
    bars[-4] = _bar(122, 6.8, 6.8, 6.7, 6.7)
    bars[-3] = _bar(123, 6.7, 7.4, 6.67, 6.9)
    bars[-2] = _bar(124, 7.1, 7.6, 7.1, 7.6)
    bars[-1] = _bar(125, 8.3, 8.3, 8.3, 8.34)
    df = _frame(bars)
    close = float(df["close"].iloc[-1])
    near = sv._parabolic_near_defense(close, df)
    assert near is not None
    cap = sr._far_cap(df, close)
    assert (close - near) / close > cap
    d, inv = sv._source_levels(
        close, close + 1.0, close + 2.0, "bull",
        {"primary_code": "PARABOLIC_RUN"}, _scan(), df, _res(),
    )
    floor = float(df["low"].iloc[-20:].min())
    assert d == pytest.approx(floor) or d > near


def test_box_bear_and_regime_do_not_enter_stage_c():
    df = _frame([_bar(101 + i, 50.0, 51.0, 34.0, 50.0) for i in range(20)])
    df.iloc[-2, df.columns.get_loc("low")] = 48.0
    close = float(df["close"].iloc[-1])
    for code, direction in (
        ("BOX_RANGE", "both"),
        ("IMPULSE_BEAR", "bear"),
        ("DISPOSITION_RANGE", None),
        ("LIQUIDITY_FROZEN", None),
    ):
        d, inv = sv._source_levels(
            close, 34.0, 30.0, direction,
            {"primary_code": code}, _scan(), df, _res(),
        )
        if direction == "bear":
            assert d == 34.0 and inv == 30.0
        else:
            assert d != pytest.approx(48.0) or code == "PARABOLIC_RUN"


def test_source_zero_dist_rebases_to_real_pivot_not_tick():
    bars = [_bar(101 + i, 21.9, 22.1, 21.5, 21.9) for i in range(20)]
    bars[-3] = _bar(123, 21.9, 22.0, 21.7, 21.8)
    bars[-2] = _bar(124, 21.8, 22.0, 21.75, 21.85)
    bars[-1] = _bar(125, 21.85, 21.95, 21.8, 21.9)
    df = _frame(bars)
    close = 21.9
    d, inv = sv._apply_stock_zero_dist(close, 21.9, 21.9, df, "TWSE")
    assert d < close
    assert abs(close - d) / close > sr.STOCK_ZERO_DIST
    assert inv <= d < close
    src = Path(sv.__file__).read_text(encoding="utf-8")
    assert "invalidation_separated_by_tick" not in src


# ── 反補丁 ─────────────────────────────────────────────────────


def test_production_files_have_no_symbol_floor_or_tick_patches():
    for rel in PROD:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "invalidation_separated_by_tick" not in text
        assert 'mode="floor"' not in text
        assert not re.search(r"if\s+(sid|symbol|stock_id)\s*==", text)
        for code in ("3704", "3596", "8234", "8046", "3558", "2010"):
            assert f'"{code}"' not in text and f"'{code}'" not in text


# ── 真庫抽查（sqlite mode=ro）───────────────────────────────────


def _ro_hit(symbol: str, as_of: str) -> bool:
    if not DB.is_file():
        return False
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, col in (("daily_quotes", "stock_id"), ("emerging_quotes", "stock_id"), ("index_daily", "symbol")):
            if table not in tables:
                continue
            if con.execute(f"SELECT 1 FROM {table} WHERE {col}=? AND date=?", (symbol, as_of)).fetchone():
                return True
    finally:
        con.close()
    return False


def _live(symbol: str, as_of: str):
    import chart_payload_v2 as cpv2

    if not _ro_hit(symbol, as_of):
        pytest.skip(f"{symbol} 缺 {as_of} 官方柱")
    return cpv2.build_chart_payload_v2(symbol, as_of, db_path=str(DB))


@pytest.mark.production_db
def test_live_db_sha256_unchanged():
    assert DB.is_file()
    before = hashlib.sha256(DB.read_bytes()).hexdigest()
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        con.execute("SELECT date FROM daily_quotes WHERE stock_id=? AND date=? LIMIT 1", ("2330", "20261218")).fetchone()
    finally:
        con.close()
    after = hashlib.sha256(DB.read_bytes()).hexdigest()
    assert after == before == "b94cd611a976be967a490ab019bb92a268ce922c97443c1c73b3e3e0a8899509"


@pytest.mark.production_db
@pytest.mark.parametrize("symbol,as_of,defense", [
    ("3704", "20261224", 52.6),
    ("3596", "20261224", 190.0),
    ("8234", "20261224", 77.6),
])
def test_live_stage_c_near_defense(symbol, as_of, defense):
    p = _live(symbol, as_of)
    v, lv = p["verdict"], p["levels"]
    close = float(lv["entry_ref_px"])
    d = float(lv["defense_px"])
    inv = float(lv["invalidation_px"])
    assert v["primary_code"] == "PARABOLIC_RUN"
    assert d == pytest.approx(defense)
    assert inv <= d < close


@pytest.mark.production_db
def test_live_8046_parabolic_20260625_does_not_go_farther():
    p = _live("8046", "20260625")
    v, lv = p["verdict"], p["levels"]
    close = float(lv["entry_ref_px"])
    d = float(lv["defense_px"])
    inv = float(lv["invalidation_px"])
    assert v["primary_code"] == "PARABOLIC_RUN"
    assert close == pytest.approx(1045.0)
    # 活庫走還原柱：近 5 日三棒樞紐低 860.19 tick→860（對應原始 L5min=862），不准退回 777／759。
    assert 860.0 <= d <= 862.0
    assert inv <= d < close
    assert inv >= 851.0 - 1e-6
    assert d > 777.0 and d > 759.0


@pytest.mark.production_db
@pytest.mark.parametrize("symbol,defense,invalidation", [
    ("3558", 124.5, 106.5),
    ("6245", 145.0, 129.0),
    ("6166", 126.5, 108.0),
])
def test_live_legal_wave4_parabolic_zero_regression(symbol, defense, invalidation):
    p = _live(symbol, "20261224")
    v, lv = p["verdict"], p["levels"]
    close = float(lv["entry_ref_px"])
    assert v["primary_code"] == "PARABOLIC_RUN"
    assert float(lv["defense_px"]) == pytest.approx(defense)
    assert float(lv["invalidation_px"]) == pytest.approx(invalidation)
    assert float(lv["invalidation_px"]) <= float(lv["defense_px"]) < close


@pytest.mark.production_db
def test_live_2395_impulse_wave4_untouched():
    p = _live("2395", "20261224")
    v, lv = p["verdict"], p["levels"]
    assert v["primary_code"] == "IMPULSE_BULL"
    assert float(lv["defense_px"]) == pytest.approx(785.0)
    assert float(lv["invalidation_px"]) == pytest.approx(754.0)


@pytest.mark.production_db
def test_live_2010_zero_dist_not_tick_split():
    p = _live("2010", "20261224")
    lv = p["levels"]
    close = float(lv["entry_ref_px"])
    d = float(lv["defense_px"])
    assert close == pytest.approx(21.9)
    assert d == pytest.approx(21.7)
    assert abs(close - d) / close > sr.STOCK_ZERO_DIST
    assert abs(close - d) / close == pytest.approx(0.009132, abs=1e-5)
    assert float(lv["invalidation_px"]) <= d < close
