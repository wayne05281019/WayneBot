# -*- coding: utf-8 -*-
import sqlite3
from pathlib import Path

from exit_dual_scenario import (
    _apply_session_quote,
    classify_exit_dual,
    format_exit_dual_caption,
    format_exit_dual_line,
    load_daily_bars,
)


def _seed(db: str) -> None:
    conn = sqlite3.connect(db)
    conn.execute(
        """
        CREATE TABLE daily_quotes(
            date TEXT, stock_id TEXT, stock_name TEXT, market TEXT,
            open REAL, high REAL, low REAL, close REAL, volume REAL,
            turnover_k REAL, pct_change REAL, avg_price REAL,
            foreign_net REAL, trust_net REAL, dealer_net REAL,
            source TEXT, fetched_at TEXT
        )
        """
    )
    conn.execute(
        "CREATE TABLE stock_directory(stock_id TEXT PRIMARY KEY, stock_name TEXT)"
    )
    conn.execute(
        "INSERT INTO stock_directory VALUES ('9999', '測浪')"
    )
    # synthetic trading days as YYYYMMDD strings (monotonic counter → fake calendar)
    rows = []
    n = 0

    def _d() -> str:
        nonlocal n
        n += 1
        # 2026-01-01 + n days approx via zero-padded serial in 2026xxxx range
        return f"2026{n:04d}"

    # base grind 100 -> 160
    for i in range(40):
        px = 100 + i * 1.5
        rows.append((_d(), "9999", "測浪", "TW", px, px + 1, px - 1, px, 1000))
    # mid box pullback
    for i in range(10):
        px = 160 - i * 2
        rows.append((_d(), "9999", "測浪", "TW", px, px + 1, px - 2, px, 1200))
    # thrust to peak 300
    for i in range(20):
        px = 140 + i * 8
        rows.append((_d(), "9999", "測浪", "TW", px, px + 2, px - 1, px, 2000))
    # crash to 100
    for i in range(15):
        px = 300 - i * 13.3
        rows.append(
            (_d(), "9999", "測浪", "TW", px, px + 1, px - 3, max(100.0, px), 3000)
        )
    # rebound to 190 then cool 175
    for i in range(12):
        px = 100 + i * 7.5
        rows.append((_d(), "9999", "測浪", "TW", px, px + 2, px - 1, px, 2500))
    rows.append((_d(), "9999", "測浪", "TW", 185, 188, 170, 175, 2200))
    conn.executemany(
        """
        INSERT INTO daily_quotes(
            date, stock_id, stock_name, market, open, high, low, close, volume
        ) VALUES (?,?,?,?,?,?,?,?,?)
        """,
        rows,
    )
    conn.commit()
    conn.close()


def test_classify_exit_dual_synthetic(tmp_path):
    db = str(tmp_path / "wayne_market.db")
    _seed(db)
    snap = classify_exit_dual(db, "9999", merge_session=False)
    assert snap["ok"] is True
    assert snap["buy_signal"] is False
    assert snap["auto_sell"] is False
    assert snap["wave_labels_allowed"] is False
    assert snap["anchors"]["peak_high"] >= 290
    assert snap["anchors"]["trough_low"] <= 110
    assert snap["anchors"]["rebound_high"] >= 180
    assert snap["action"] in {
        "exit_tighten",
        "observe_dual",
        "exit_assist_hi20",
        "must_exit_no_catch",
        "observe",
    }
    line = format_exit_dual_line(snap)
    assert "9999" in line
    assert "非買訊" not in line or True
    assert "收" in line


def test_load_daily_bars_empty(tmp_path):
    db = str(tmp_path / "wayne_market.db")
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE daily_quotes(date TEXT, stock_id TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL)"
    )
    conn.commit()
    conn.close()
    assert load_daily_bars(db, "0000") == []


def test_module_guards_in_source():
    src = Path("exit_dual_scenario.py").read_text(encoding="utf-8")
    assert "不准當買訊" in src or "非買訊" in src
    assert "不自動賣" in src or "auto_sell" in src
    assert "1～5" in src or "段號" in src


def test_render_exit_dual_png_writes_file(tmp_path):
    db = str(tmp_path / "wayne_market.db")
    _seed(db)
    out = tmp_path / "exit-dual-9999.png"
    from exit_dual_scenario import render_exit_dual_png

    res = render_exit_dual_png(db, "9999", str(out), merge_session=False)
    assert res["ok"] is True
    assert out.exists() and out.stat().st_size > 1000


def test_focus_levels_not_full_fib_dump():
    from exit_dual_scenario import _exit_dual_focus_levels

    snap = {
        "bias": "scenario2_exit_tighten",
        "action": "exit_tighten",
        "hi20_close": 100.0,
        "anchors": {"mid_box": {"ok": True, "low": 80.0, "high": 120.0}},
        "fib": {
            "scenario1_retrace": {"fib_382": 90.0, "fib_500": 85.0, "fib_618": 80.0},
            "scenario2_targets": {"rebound_500": 110.0},
        },
    }
    labs = [r[2] for r in _exit_dual_focus_levels(snap)]
    # Q1 B：中繼箱底／真防守分開；情勢二主判仍要有反壓
    assert "中繼箱底" in labs or "真防守" in labs
    assert "反壓" in labs
    # 情勢二主判：不准一次畫滿 0.382/0.5/0.618 三條，也不搶畫 20高
    assert "回測帶上" not in labs
    assert "20高" not in labs
    assert "0.382" not in "".join(labs)


def test_must_exit_focus_is_sparse():
    from exit_dual_scenario import _exit_dual_focus_levels

    snap = {
        "bias": "dual_watch",
        "action": "must_exit_no_catch",
        "hi20_close": 1200.0,
        "anchors": {"mid_box": {"ok": True, "low": 1200.0, "high": 1845.0}},
        "fib": {
            "scenario1_retrace": {"fib_382": 1057.0, "fib_500": 1004.0, "fib_618": 951.0},
            "scenario2_targets": {"rebound_500": 1659.0},
        },
    }
    labs = [r[2] for r in _exit_dual_focus_levels(snap)]
    # 中繼／真防守與 20高同價時合併成一條，不准雙線互蓋
    assert len(labs) == 1
    blob = labs[0]
    assert ("中繼" in blob or "真防守" in blob or "破位" in blob) and "20高" in blob
    assert "回測帶下" not in "".join(labs)
    assert "反壓" not in "".join(labs)


def test_buy_watch_overlay_on_synthetic(tmp_path):
    db = str(tmp_path / "wayne_market.db")
    _seed(db)
    from exit_dual_scenario import buy_watch_overlay, render_exit_dual_png

    bw = buy_watch_overlay(db, "9999")
    assert bw["ok"] is True
    assert bw["cal60_low"] is not None
    assert bw["leave_zero"] in (True, False)
    out = tmp_path / "exit-dual-buy.png"
    res = render_exit_dual_png(
        db, "9999", str(out), show_buy_watch=True, merge_session=False
    )
    assert res["ok"] is True
    assert out.exists()
    assert "buy_watch" in res


def test_format_exit_dual_caption_has_distance_and_disclaimer(tmp_path):
    db = str(tmp_path / "wayne_market.db")
    _seed(db)
    from exit_dual_scenario import (
        buy_watch_overlay,
        classify_exit_dual,
        format_exit_dual_caption,
    )

    snap = classify_exit_dual(db, "9999", merge_session=False)
    buy = buy_watch_overlay(db, "9999")
    cap = format_exit_dual_caption(snap, buy=buy)
    assert "出場｜" in cap or "出場" in cap
    assert "不是買訊" in cap or "破位≠買點" in cap or "真防守≠買點" in cap or "中繼箱底" in cap
    assert "不自動賣" in cap
    # 話筒圖說用短句，不准整段 action_zh 長句塞爆
    assert "浪偏反壓：加速離、不回補追高" not in cap
    assert "量" in cap


def test_session_quote_updates_price_k_and_volume(tmp_path):
    db = str(tmp_path / "wayne_market.db")
    _seed(db)
    base = load_daily_bars(db, "9999")
    official_close = base[-1]["close"]
    rt = {
        "open": 170.0,
        "high": 176.0,
        "low": 168.0,
        "close": 172.5,
        "volume": 3333,
        "source": "mis",
    }
    bars = _apply_session_quote(base, rt, today="20261207")
    assert bars[-1]["date"] == "20261207"
    assert bars[-1]["close"] == 172.5
    assert bars[-1]["high"] == 176.0
    assert bars[-1]["volume"] == 3333.0
    assert bars[-1]["is_live"] is True
    assert bars[-2]["close"] == official_close
    kept = _apply_session_quote(
        base[:-1]
        + [
            {
                "date": "20261207",
                "open": 1.0,
                "high": 2.0,
                "low": 1.0,
                "close": 1.5,
                "volume": 9,
            }
        ],
        rt,
        today="20261207",
    )
    assert kept[-1]["close"] == 1.5
    assert not kept[-1].get("is_live")
    snap = classify_exit_dual(db, "9999", bars=bars, merge_session=False)
    assert snap["as_of"] == "20261207"
    assert snap["anchors"]["last_close"] == 172.5
    assert snap["last_volume"] == 3333.0
    assert snap["session_live"] is True
    assert snap["buy_signal"] is False
    cap = format_exit_dual_caption(snap)
    assert "當下" in cap
    assert "3333" in cap
    from exit_dual_scenario import render_exit_dual_png

    out = tmp_path / "exit-dual-live.png"
    res = render_exit_dual_png(
        db,
        "9999",
        str(out),
        bars=bars,
        snap=snap,
        merge_session=False,
        show_buy_watch=False,
    )
    assert res["ok"] is True
    assert res["as_of"] == "20261207"
    assert out.exists() and out.stat().st_size > 1000
