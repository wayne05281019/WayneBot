# -*- coding: utf-8 -*-
"""PR-G：盤後量口徑、20 日高低、百分比差額 pt、累計營收標、目標價防護。"""
from __future__ import annotations

import sqlite3

from biaoke_field_scan import _stats
from industry_brief import _vs_peer, format_ytd_card_label
from intraday_open_close_chart import OfficialDay, _level_anchors, overlay_official_day_with_live
from lookup_flagship_card_html import build_flagship_payload
from rolling_hl import compute_rolling_high_low
from value_fund_panels import format_official_pe


def _day(**kw) -> OfficialDay:
    base = dict(
        stock_id="7717",
        open=700.0,
        high=710.0,
        low=670.0,
        close=682.0,
        prev_close=726.0,
        volume_lots=1942.0,
        turnover_k=1_360_000.0,
        avg_price=700.0,
        pct_change=-6.06,
        change=-44.0,
        amplitude_pct=5.5,
        q_avg_vol_lots=910.0,
        w52_high=900.0,
        w52_low=400.0,
        source="twse:STOCK_DAY",
        close_label="收盤",
    )
    base.update(kw)
    return OfficialDay(**base)


def test_after_close_intraday_keeps_official_volume_and_label():
    off = _day()
    live = {
        "is_realtime": True,
        "is_live": True,
        "close": 681.0,
        "open": 700.0,
        "high": 712.0,
        "low": 668.0,
        "volume": 2014.0,
        "yesterday_close": 726.0,
        "update_time": "13:31",
        "source": "mis",
    }
    out = overlay_official_day_with_live(off, live)
    assert out.volume_lots == 1942.0
    assert out.turnover_k == 1_360_000.0
    assert out.close_label == "收盤"
    ratio = out.volume_lots / out.q_avg_vol_lots
    assert f"{ratio:.1f}" == "2.1"
    assert f"{2014.0 / 910.0:.1f}" == "2.2"
    anchors = _level_anchors([0.0, 1.0], [700.0, 682.0], [710.0, 700.0], [690.0, 670.0], [700.0, 680.0], out)
    fulls = [a[1] for a in anchors]
    assert "收盤" in fulls or "均＝收" in fulls
    assert "現價" not in fulls
    with_avg = _day(avg_price=675.1, close=682.0)
    fulls_avg = [
        a[1]
        for a in _level_anchors(
            [0.0, 1.0], [700.0, 682.0], [710.0, 700.0], [690.0, 670.0], [700.0, 680.0], with_avg
        )
    ]
    assert any(s.startswith("均 ") and "收距" in s for s in fulls_avg)
    assert "收盤" not in fulls_avg


def test_rolling_20_matches_temperature_not_bar_high():
    """收盤高 726、影線高 739：距20高必須是 -6.1%，不准用 739 算成 -7.7%。"""
    rows = []
    for i in range(25):
        close = 700.0
        high = 705.0
        rows.append((f"202611{i:02d}", high, 680.0, close, 1000.0))
    rows[-8] = ("20261203", 739.0, 700.0, 726.0, 2000.0)
    rows[-1] = ("20261211", 690.0, 660.0, 682.0, 1942.0)
    hl = compute_rolling_high_low(rows, window=20, include_today=True)
    assert hl["high"] == 726.0
    assert round(hl["dist_high_pct"], 1) == -6.1
    st = _stats(rows)
    # 顯示用收盤高；洞燭捕捉門檻仍用日內高，兩套不准混。
    assert round(st["vs20_close"], 1) == round(hl["dist_high_pct"], 1)
    assert round(st["vs20"], 1) == -7.7


def test_pct_gap_uses_pt_not_percent():
    text = _vs_peer(104.4, 10.3, "%")
    assert "pt" in text
    assert "94.1%" not in text
    assert "94.1pt" in text
    gm = _vs_peer(50.0, 7.7, "pt")
    assert gm.endswith("pt）") or "pt" in gm


def test_ytd_card_label_and_ttm_pe():
    assert format_ytd_card_label(2026, 3) == "2026 Q1–Q3 累計"
    assert "前三季" not in format_ytd_card_label(2026, 3)
    pe = format_official_pe(75.5)
    assert "75.50" in pe
    assert "(TTM 近四季)" in pe


def test_target_price_keeps_the_number():
    import inspect

    src = inspect.getsource(build_flagship_payload)
    assert '"tgt_n": _fmt_price(tgt_hi)' in src
    assert '"tgt_c": _fmt_price(tgt_lo)' in src
    assert "樣本不足／舊估" not in src


def test_2383_false_absent_reopens_and_fills(tmp_path, monkeypatch):
    from vol_zone_chart import (
        clear_ensure_official_volume_cache,
        drop_reopen_absent,
        ensure_official_volume_window,
        save_confirmed_absent_dates,
    )
    from wayne_db import ensure_core_schema

    clear_ensure_official_volume_cache()
    db = str(tmp_path / "g.db")
    ensure_core_schema(db)
    conn = sqlite3.connect(db)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_quotes (
            date TEXT, stock_id TEXT, stock_name TEXT, market TEXT,
            open REAL, high REAL, low REAL, close REAL, volume REAL,
            turnover_k REAL, pct_change REAL, avg_price REAL,
            foreign_net REAL, trust_net REAL, dealer_net REAL,
            source TEXT, fetched_at TEXT
        )
        """
    )
    conn.executemany(
        """
        INSERT INTO daily_quotes
        (date, stock_id, stock_name, market, open, high, low, close, volume,
         turnover_k, pct_change, avg_price, foreign_net, trust_net, dealer_net,
         source, fetched_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        [
            ("20260730", "2383", "台光電", "TW", 4100, 4200, 4050, 4120, 800, 0, 0, 4120, 0, 0, 0, "test", "t"),
            ("20260803", "2383", "台光電", "TW", 4180, 4300, 4150, 4280, 900, 0, 0, 4280, 0, 0, 0, "test", "t"),
        ],
    )
    conn.commit()
    conn.close()
    save_confirmed_absent_dates("2383", db, ["20260731"])
    assert drop_reopen_absent("2383", db) == 1

    def _fake_month(sid, ym, **_k):
        assert sid == "2383"
        return [
            {
                "date": "20260731",
                "stock_id": "2383",
                "stock_name": "台光電",
                "market": "TW",
                "open": 4120,
                "high": 4250,
                "low": 4100,
                "close": 4210,
                "volume": 1500,
                "source": "twse:STOCK_DAY",
            }
        ]

    monkeypatch.setattr("biaoke_walk.fetch_stock_month", _fake_month)
    monkeypatch.setattr("biaoke_walk._market_of", lambda *_a, **_k: "TW")
    out = ensure_official_volume_window("2383", db, end_ymd="20260803", days=20)
    conn = sqlite3.connect(db)
    row = conn.execute(
        "SELECT open, high, low, close, volume FROM daily_quotes "
        "WHERE stock_id='2383' AND replace(date,'-','')='20260731'"
    ).fetchone()
    conn.close()
    assert row is not None, out
    assert float(row[4]) == 1500.0
    series = [
        ("20260730", 4200, 4050, 4120, 800),
        ("20260731", float(row[1]), float(row[2]), float(row[3]), float(row[4])),
        ("20260803", 4300, 4150, 4280, 900),
    ]
    hl = compute_rolling_high_low(series, window=20, include_today=True)
    assert hl["n"] == 3
    assert hl["high"] == 4280.0
    assert hl["low"] == 4120.0
    assert hl["close"] == 4280.0
