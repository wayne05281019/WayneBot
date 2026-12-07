# -*- coding: utf-8 -*-
"""太空AI橫向排名：合成官方柱＋宇宙清單（觀察非買訊）。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import space_ai_cross_rank as sar

ROOT = Path(__file__).resolve().parents[1]
UNI = ROOT / "docs" / "expert_notes" / "飆客" / "decade_lab" / "space_ai_universe_20261206.json"


def _seed_bars(con: sqlite3.Connection, sid: str, rows: list) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_quotes (
            stock_id TEXT, date TEXT, open REAL, high REAL, low REAL,
            close REAL, volume REAL, stock_name TEXT, market TEXT,
            PRIMARY KEY(stock_id, date)
        )
        """
    )
    for d, o, h, l, c, v in rows:
        con.execute(
            """
            INSERT OR REPLACE INTO daily_quotes
            (stock_id, date, open, high, low, close, volume, stock_name, market)
            VALUES (?,?,?,?,?,?,?,?,?)
            """,
            (sid, d, o, h, l, c, v, sid, "TW"),
        )


def _synth_attack_cool(
    *,
    base: float = 100.0,
    attack_vols=(1.0, 1.2, 3.5, 3.0),
    settle_vol_ratio: float = 0.25,
) -> list:
    """產出含攻擊窗 1130–1203、沉澱 1204 的近 130 根（測試用序號日）。"""
    from datetime import date, timedelta

    rows = []
    px = base * 0.85
    start = date(2026, 5, 1)
    # 平盤量前段：跳過攻擊／沉澱日
    reserved = {
        date(2026, 11, 30),
        date(2026, 12, 1),
        date(2026, 12, 2),
        date(2026, 12, 3),
        date(2026, 12, 4),
    }
    d = start
    while len(rows) < 120:
        if d not in reserved and d.weekday() < 5:
            o = px
            c = px * 1.002
            h = max(o, c) * 1.01
            l = min(o, c) * 0.99
            rows.append((d.strftime("%Y%m%d"), o, h, l, c, 1000.0))
            px = c
        d += timedelta(days=1)
    attack = [
        ("20261130", px, px * 1.03, px * 0.99, px * 1.02, 1000.0 * attack_vols[0]),
        ("20261201", px * 1.02, px * 1.08, px * 1.01, px * 1.07, 1000.0 * attack_vols[1]),
        ("20261202", px * 1.07, px * 1.18, px * 1.05, px * 1.16, 1000.0 * attack_vols[2]),
        ("20261203", px * 1.15, px * 1.22, px * 1.12, px * 1.20, 1000.0 * attack_vols[3]),
    ]
    rows.extend(attack)
    last_c = attack[-1][4]
    last_v = attack[-1][5]
    settle_c = last_c * 0.98
    rows.append(
        (
            "20261204",
            last_c * 0.995,
            last_c * 1.0,
            settle_c * 0.99,
            settle_c,
            last_v * settle_vol_ratio,
        )
    )
    return rows


def test_universe_loads_and_excludes():
    uni = sar.load_universe(UNI)
    members = sar.iter_universe_members(uni)
    assert any(m["ticker"] == "2313" for m in members)
    excl = sar.excluded_tickers(uni)
    assert "3491" in excl and "6285" in excl
    assert uni.get("buy_signal") is False


def test_attack_and_cool_scores_pattern(tmp_path: Path):
    db = tmp_path / "t.db"
    con = sqlite3.connect(db)
    try:
        _seed_bars(con, "AAAA", _synth_attack_cool())
        con.commit()
    finally:
        con.close()
    bars = sar.load_daily_bars(str(db), "AAAA", since_ymd="20260101")
    atk = sar.score_attack(bars, attack_start="20261130", attack_end="20261203")
    cool = sar.score_cool_down(bars, settle_day="20261204")
    assert atk["ok"] and atk["max_vol_ratio"] >= 2.0
    assert atk["range_gain_pct"] and atk["range_gain_pct"] > 5
    assert cool["ok"] and cool["vol_shrink"] <= 0.6
    assert cool["cool_down_score"] >= 40


def _seed_punish(con: sqlite3.Connection, sid: str, start: str, end: str) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS recovery_punish (
          stock_id TEXT NOT NULL,
          kind TEXT NOT NULL,
          start_ymd TEXT,
          end_ymd TEXT,
          title TEXT,
          fetched_at TEXT NOT NULL,
          PRIMARY KEY (stock_id, kind, start_ymd)
        )
        """
    )
    con.execute(
        "INSERT OR REPLACE INTO recovery_punish VALUES (?,?,?,?,?,?)",
        (sid, "punish", start, end, "第一次處置", "t"),
    )


def test_rank_splits_disposition_forced_shrink(tmp_path: Path):
    db = tmp_path / "t.db"
    con = sqlite3.connect(db)
    try:
        # 自然：量縮甜蜜帶＋小跌守線（合成柱前段墊高，settle 不破 ma5）
        natural = _synth_attack_cool(base=100, settle_vol_ratio=0.50)
        # 把結算收改成接近前收、小陰
        d, o, h, l, c, v = natural[-1]
        natural[-1] = (d, c * 1.0, c * 1.01, c * 0.985, c * 0.99, v)
        _seed_bars(con, "2367", natural)
        # 處置股：極致量縮但不准進自然榜
        _seed_bars(con, "2313", _synth_attack_cool(base=200, settle_vol_ratio=0.15))
        _seed_punish(con, "2313", "20261204", "20261210")
        _seed_bars(con, "3491", _synth_attack_cool(base=300, settle_vol_ratio=0.1))
        con.commit()
    finally:
        con.close()

    uni = {
        "buy_signal": False,
        "leaders": ["2330"],
        "groups": {
            "space_ai_pcb": [
                {"ticker": "2367", "name": "燿華", "nvda_exposure": "low", "note": "t"},
                {"ticker": "2313", "name": "華通", "nvda_exposure": "low", "note": "t"},
            ],
        },
        "benchmark_excluded": [
            {"ticker": "3491", "name": "昇達科", "reason": "貼文排除"},
        ],
        "rank_defaults": {
            "attack_start": "20261130",
            "attack_end": "20261203",
            "settle_day": "20261204",
            "min_attack_vol_ratio": 2.0,
            "max_settle_vol_ratio": 0.65,
            "prefer_nvda_low": True,
        },
    }
    payload = sar.rank_universe(
        str(db),
        universe=uni,
        include_mtf=False,
        refresh_punish=False,
        top_k=4,
    )
    assert payload["ok"] and payload["buy_signal"] is False
    by_id = {r["ticker"]: r for r in payload["table"]}
    assert by_id["2313"]["is_disposition"] is True
    assert by_id["2313"]["forced_vol_shrink"] is True
    assert by_id["2313"]["pattern_fit_natural"] is False
    assert any(r["ticker"] == "2313" for r in payload["disposition_board"])
    assert all(r["ticker"] != "2313" for r in payload["natural_top10"])
    assert by_id["3491"]["excluded"] is True


def test_overdry_shrink_is_not_natural_fit(tmp_path: Path):
    """量縮低於自然帶下限（過乾）不准算自然符合。"""
    db = tmp_path / "t.db"
    con = sqlite3.connect(db)
    try:
        rows = _synth_attack_cool(base=100, settle_vol_ratio=0.12)
        d, o, h, l, c, v = rows[-1]
        rows[-1] = (d, c, c * 1.01, c * 0.99, c * 0.995, v)
        _seed_bars(con, "2367", rows)
        con.commit()
    finally:
        con.close()
    uni = {
        "groups": {
            "space_ai_pcb": [
                {"ticker": "2367", "name": "燿華", "nvda_exposure": "low", "note": "t"},
            ]
        },
        "benchmark_excluded": [],
        "rank_defaults": {
            "attack_start": "20261130",
            "attack_end": "20261203",
            "settle_day": "20261204",
        },
    }
    payload = sar.rank_universe(
        str(db), universe=uni, include_mtf=False, refresh_punish=False
    )
    row = next(r for r in payload["table"] if r["ticker"] == "2367")
    assert row["pass_cool_vol"] is True
    assert row["pattern_fit_natural"] is False


def test_parse_roc_period_fullwidth_tilde():
    from recovery_funnel import parse_roc_period

    a, b = parse_roc_period("115/12/04～115/12/10")
    assert a == "20261204" and b == "20261210"
    a2, b2 = parse_roc_period("115/12/04~115/12/14")
    assert a2 == "20261204" and b2 == "20261214"


def test_format_rank_text_mentions_observe():
    text = sar.format_rank_text(
        {
            "as_of_attack": ["20261130", "20261203"],
            "settle_day": "20261204",
            "n_pattern_fit": 1,
            "n_ranked": 2,
            "n_disposition": 1,
            "disposition_active": ["2313"],
            "natural_top10": [
                {
                    "ticker": "2367",
                    "name": "燿華",
                    "attack_score": 80,
                    "cool_down_score": 70,
                    "overhead_clearance": 60,
                    "total_score": 72.5,
                    "max_vol_ratio": 3.2,
                    "vol_shrink": 0.45,
                    "settle_chg_pct": -1.2,
                    "ma5_bias_pct": 0.5,
                    "lower_shadow_ratio": 0.3,
                    "healthy_price": True,
                    "nvda_exposure": "low",
                    "is_disposition": False,
                    "pattern_fit_natural": True,
                }
            ],
            "disposition_board": [
                {
                    "ticker": "2313",
                    "name": "華通",
                    "max_vol_ratio": 3.3,
                    "vol_shrink": 0.16,
                    "settle_chg_pct": -7.8,
                    "ma5_bias_pct": -2.0,
                    "disposition_start": "20261204",
                    "disposition_end": "20261210",
                    "nvda_exposure": "low",
                }
            ],
        }
    )
    assert "非買訊" in text and "自然沉澱" in text and "處置" in text
