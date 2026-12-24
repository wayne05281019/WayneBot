# -*- coding: utf-8 -*-
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from decision_card_signals import calc_volume_rank
from taiwan_market import (
    _fetch_twse_index_breadth,
    _fetch_twse_index_close,
    _merge_index_closes,
    _classify_regime_plus_raw,
    _confirm_regime_plus,
    analyze_taiwan_market,
    apply_market_weights,
    market_screening_note,
    regime_plus_screening_note,
    sync_index_daily,
)


def test_calc_volume_rank_turnover_changes_order():
    vols = [100, 200, 150, 180, 120]
    closes = [10, 10, 10, 10, 50]
    assert calc_volume_rank(vols, 5) == 4
    assert calc_volume_rank(vols, 5, closes=closes) == 1


def test_apply_market_filter_trims_bear_lists():
    base = {"day_trade": [{"stock_id": f"{i:04d}"} for i in range(10)], "overnight": [{"stock_id": "x"}]}
    out = apply_market_weights(base, {"ok": True, "regime": "bear", "confidence": 40})
    assert len(out["day_trade"]) == 4
    assert len(out["overnight"]) == 1


def test_apply_market_weights_trims_on_high_falling_risk():
    base = {"day_trade": [{"stock_id": f"{i:04d}"} for i in range(8)], "overnight": [{"stock_id": f"{i}"} for i in range(6)]}
    out = apply_market_weights(
        base,
        {"ok": True, "regime": "neutral", "confidence": 50, "falling_risk": 65},
    )
    assert len(out["day_trade"]) == 3
    assert len(out["overnight"]) == 3


def test_compute_falling_risk_below_ma20():
    import pandas as pd

    from taiwan_market import compute_falling_risk

    idx = pd.DataFrame(
        {
            "close": [110 - i * 0.5 for i in range(25)],
            "volume": [1e9] * 25,
            "pct_change": [-0.5] * 25,
        }
    )
    fr = compute_falling_risk(idx, breadth_pct=30.0)
    assert fr["falling_risk"] >= 40


def test_market_screening_note_bull():
    note = market_screening_note(
        {
            "ok": True,
            "regime": "bull",
            "confidence": 72,
            "regime_plus": "trend_up",
            "regime_plus_label": "多頭延伸",
        }
    )
    assert "多頭" in note


def test_classify_regime_plus_trend_down():
    closes = pd.Series([100.0] * 15 + [90.0] * 5)
    raw = _classify_regime_plus_raw(
        regime="bear",
        falling_risk=65,
        risk_zone="normal",
        support_zone="none",
        closes=closes,
        futures_lead_label="期貨領跌",
    )
    assert raw == "trend_down"


def test_confirm_regime_plus_hysteresis():
    confirmed, streak, pending = _confirm_regime_plus(
        ["range", "range", "trend_down", "trend_down"], confirm_days=2
    )
    assert confirmed == "trend_down"
    assert streak == 2
    assert pending is None
    confirmed2, _, pending2 = _confirm_regime_plus(["range", "trend_down"], confirm_days=2)
    assert confirmed2 == "trend_down"
    assert pending2 is None


def test_apply_market_weights_regime_plus_late():
    base = {"day_trade": [{"stock_id": f"{i:04d}"} for i in range(10)]}
    out = apply_market_weights(
        base,
        {
            "ok": True,
            "regime": "bull",
            "regime_plus": "trend_up_late",
            "confidence": 60,
            "falling_risk": 40,
        },
    )
    assert len(out["day_trade"]) == 5


def test_regime_plus_screening_note_repair():
    note = regime_plus_screening_note(
        {"ok": True, "regime_plus": "repair", "regime_plus_label": "跌後修復"}
    )
    assert "修復" in note


def test_regime_plus_traffic_light_repair_is_caution_not_go():
    """跌後修復＝觀察不急追 → 黃燈；不是台股跌色綠，也不是放行綠。"""
    from taiwan_market import (
        _falling_risk_light,
        _regime_plus_traffic_light,
        _regime_traffic_light,
    )

    assert _regime_plus_traffic_light("repair") == "🟡"
    assert _regime_plus_traffic_light("trend_up") == "🟢"
    assert _regime_plus_traffic_light("trend_down") == "🔴"
    assert _falling_risk_light(0) == "🟢"
    assert _falling_risk_light(40) == "🟡"
    assert _falling_risk_light(60) == "🔴"
    assert _regime_traffic_light("bull") == "🟢"


def test_brief_state_explain_lines_separates_judgment():
    from taiwan_market import _brief_state_explain_lines
    from tg_layout import _html_plain

    lines = _brief_state_explain_lines(
        {
            "ok": True,
            "regime": "bull",
            "regime_label": "多頭帶動",
            "confidence": 88.0,
            "regime_plus": "repair",
            "regime_plus_label": "跌後修復",
            "falling_risk": 0,
            "risk_zone": "elevated",
        }
    )
    blob = "\n".join(lines)
    plain = _html_plain(blob)
    assert "<b>對照說明</b>" in blob
    assert "盤勢＝整體方向" in plain
    assert "細分＝細狀態" in plain
    assert "風險＝下跌風險分" in plain
    assert "高檔區＝相對高低" in plain
    assert "多頭帶動" in plain and "跌後修復" in plain
    assert "風險低0" in plain.replace(" ", "")
    assert "相對高檔" in plain
    assert "不急追" in plain
    assert "綠可操作" in plain


def test_beta_sort_multiplier_high_beta_down():
    from taiwan_market import beta_sort_multiplier

    assert beta_sort_multiplier(1.0, "trend_down") == 1.0
    assert beta_sort_multiplier(1.5, "trend_down") < 1.0
    assert beta_sort_multiplier(2.0, "range") == 1.0


def test_compute_stock_betas(tmp_path):
    import sqlite3

    from taiwan_market import compute_stock_betas, ensure_index_daily_table

    db = str(tmp_path / "beta.db")
    ensure_index_daily_table(db)
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE daily_quotes (stock_id TEXT, date TEXT, pct_change REAL, close REAL)")
    for i in range(30):
        d = f"202608{i+1:02d}"
        ip = 0.5 if i % 2 == 0 else -0.3
        sp = ip * 1.5
        conn.execute(
            "INSERT INTO index_daily(date,symbol,close,volume,pct_change,ma20,ma60,regime,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (d, "TWII", 20000 + i, 1e9, ip, 20000, 19900, "neutral", "t"),
        )
        conn.execute("INSERT INTO daily_quotes VALUES ('2330', ?, ?, 100)", (d, sp))
    conn.commit()
    conn.close()
    betas = compute_stock_betas(db, "20260830", ["2330"])
    assert "2330" in betas
    assert betas["2330"] > 1.2


def test_apply_market_weights_beta_reorders(tmp_path):
    import sqlite3

    from taiwan_market import apply_market_weights, ensure_index_daily_table

    db = str(tmp_path / "bw.db")
    ensure_index_daily_table(db)
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE daily_quotes (stock_id TEXT, date TEXT, pct_change REAL, close REAL)")
    for i in range(30):
        d = f"202608{i+1:02d}"
        ip = 0.5 if i % 2 == 0 else -0.3
        conn.execute(
            "INSERT INTO index_daily(date,symbol,close,volume,pct_change,ma20,ma60,regime,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (d, "TWII", 20000 + i, 1e9, ip, 20000, 19900, "bear", "t"),
        )
        conn.execute("INSERT INTO daily_quotes VALUES ('2330', ?, ?, 100)", (d, ip * 1.5))
        conn.execute("INSERT INTO daily_quotes VALUES ('2317', ?, ?, 100)", (d, ip * 0.2))
    conn.commit()
    conn.close()
    base = {
        "day_trade": [
            {"stock_id": "2330", "q60r": 10, "pct_change": 1},
            {"stock_id": "2317", "q60r": 10, "pct_change": 1},
        ]
    }
    snap = {
        "ok": True,
        "regime": "bear",
        "regime_plus": "trend_down",
        "as_of": "20260830",
        "confidence": 50,
        "falling_risk": 40,
    }
    out = apply_market_weights(base, snap, db_path=db)
    assert out["day_trade"][0]["stock_id"] == "2317"
    by_id = {it["stock_id"]: it for it in out["day_trade"]}
    assert by_id["2330"].get("beta_downweighted") is True
    assert not by_id["2317"].get("beta_downweighted")
    html = __import__("screening_engine", fromlist=["_stock_card_html"])._stock_card_html(
        by_id["2330"], 1, bucket_label="當沖"
    )
    assert "高β已降權" in html
    plain = __import__("screening_engine", fromlist=["_stock_card_html"])._stock_card_html(
        by_id["2317"], 2, bucket_label="當沖"
    )
    assert "高β已降權" not in plain
    ranked = [it["stock_id"] for it in out["day_trade"]]
    again = apply_market_weights(base, snap, db_path=db)
    assert [it["stock_id"] for it in again["day_trade"]] == ranked


def test_apply_market_weights_layout_orders_by_profit():
    base = {
        "select_02": [
            {"stock_id": "2481", "profit_pct": 57.5, "chase_warning": True, "q60r": 2.2},
            {"stock_id": "3718", "profit_pct": 8.9, "q60r": 1.0},
            {"stock_id": "2330", "profit_pct": 32.1, "q60r": 3.0},
        ]
    }
    out = apply_market_weights(base, {"ok": True, "regime": "neutral", "confidence": 50})
    ids = [it["stock_id"] for it in out["select_02"]]
    assert ids[0] == "3718"
    assert ids[1] == "2330"
    assert ids[-1] == "2481"


def test_backtest_regime_plus_empty(tmp_path):
    from taiwan_market import backtest_bucket_win_rate_by_regime_plus

    assert backtest_bucket_win_rate_by_regime_plus(str(tmp_path / "empty.db")) == []


@patch("taiwan_market._fetch_index_daily")
def test_analyze_taiwan_market_regime(mock_fetch, tmp_path):
    import sqlite3

    db = tmp_path / "m.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE stock_universe (stock_id TEXT, is_active INT)"
    )
    conn.execute(
        "CREATE TABLE daily_quotes (stock_id TEXT, date TEXT, close REAL, volume REAL)"
    )
    conn.execute("INSERT INTO stock_universe VALUES ('2330', 1)")
    for i, c in enumerate([100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111, 112, 113, 114, 115, 116, 117, 118, 119, 120]):
        conn.execute(
            "INSERT INTO daily_quotes VALUES ('2330', ?, ?, 1000)",
            (f"202608{i+1:02d}", float(c)),
        )
    conn.commit()
    conn.close()
    mock_fetch.return_value = pd.DataFrame(
        {
            "date": [f"202608{i:02d}" for i in range(1, 25)],
            "close": [float(22000 + i * 50) for i in range(24)],
            "volume": [1e9] * 24,
        }
    )
    snap = analyze_taiwan_market(str(db), "20260824")
    assert snap.get("ok")
    assert snap.get("regime") in ("bull", "neutral", "bear")
    assert snap.get("confidence", 0) > 0


def test_fetch_twse_index_close_parses_weighted_index():
    payload = {
        "stat": "OK",
        "tables": [
            {
                "title": "114年08月29日 價格指數(臺灣證券交易所)",
                "data": [
                    ["寶島股價指數", "27,261.26", "<p style ='color:red'>+</p>", "5.08", "0.02", ""],
                    ["發行量加權股價指數", "24,233.10", "<p style ='color:green'>-</p>", "3.35", "0.01", ""],
                ],
            }
        ],
    }
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = payload
    with patch("taiwan_market._SESSION.get", return_value=mock_resp):
        row = _fetch_twse_index_close("20250829")
    assert row is not None
    assert row["close"] == 24233.10
    assert row["pct_change"] == -0.01
    assert row["source"] == "twse"


def test_fetch_twse_index_close_returns_none_on_holiday():
    payload = {"stat": "很抱歉，沒有符合條件的資料!", "tables": []}
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = payload
    with patch("taiwan_market._SESSION.get", return_value=mock_resp):
        assert _fetch_twse_index_close("20250830") is None


@patch("taiwan_market._fetch_twse_index_close")
def test_merge_index_closes_prefers_official(mock_twse):
    def _official(date):
        if date == "20250829":
            return {
                "date": "20250829",
                "close": 24233.10,
                "pct_change": -0.01,
                "source": "twse",
            }
        return None

    mock_twse.side_effect = _official
    yahoo = pd.DataFrame(
        {
            "date": ["20250828", "20250829"],
            "close": [24100.0, 24230.0],
            "volume": [1e9, 1.1e9],
            "pct_change": [0.2, 0.41],
        }
    )
    merged, alerts = _merge_index_closes(yahoo)
    last = merged.iloc[-1]
    assert last["close"] == 24233.10
    assert last["source"] == "twse"
    assert alerts == []


@patch("taiwan_market._fetch_twse_index_close")
def test_merge_index_closes_alerts_on_large_diff(mock_twse):
    mock_twse.return_value = {
        "date": "20250829",
        "close": 24233.10,
        "pct_change": -0.01,
        "source": "twse",
    }
    yahoo = pd.DataFrame(
        {
            "date": ["20250829"],
            "close": [24500.0],
            "volume": [1e9],
            "pct_change": [1.0],
        }
    )
    _, alerts = _merge_index_closes(yahoo)
    assert len(alerts) == 1
    assert "Yahoo" in alerts[0] and "TWSE" in alerts[0]


@patch("taiwan_market._fetch_index_daily")
@patch("taiwan_market._fetch_twse_index_close")
def test_sync_index_daily_prefers_official(mock_twse, mock_yahoo, tmp_path):
    import sqlite3

    db = str(tmp_path / "idx.db")
    mock_yahoo.return_value = pd.DataFrame(
        {
            "date": ["20250828", "20250829"],
            "close": [24100.0, 24200.0],
            "volume": [1e9, 1.1e9],
            "pct_change": [0.2, 0.41],
        }
    )
    mock_twse.return_value = {
        "date": "20250829",
        "close": 24233.10,
        "pct_change": -0.01,
        "source": "twse",
    }
    r = sync_index_daily(db)
    assert r["ok"] and r["rows"] == 2
    assert r.get("latest_source") == "twse"
    conn = sqlite3.connect(db)
    close = conn.execute(
        "SELECT close FROM index_daily WHERE date=?",
        ("20250829",),
    ).fetchone()[0]
    conn.close()
    assert close == 24233.10


def test_fetch_twse_index_breadth_parses_table():
    payload = {
        "stat": "OK",
        "tables": [
            {
                "title": "114年08月29日 漲跌證券數合計",
                "data": [
                    ["上漲", "792", "412", "1,204"],
                    ["下跌", "428", "201", "629"],
                    ["漲停(股)", "45", "12", "57"],
                    ["跌停(股)", "8", "3", "11"],
                    ["平盤", "156", "88", "244"],
                ],
            }
        ],
    }
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = payload
    with patch("taiwan_market._SESSION.get", return_value=mock_resp):
        row = _fetch_twse_index_breadth("20250829")
    assert row is not None
    assert row["up_count"] == 1204
    assert row["down_count"] == 629
    assert row["up_tw"] == 792
    assert row["limit_up"] == 57


def test_fetch_twse_index_breadth_parses_combined_up_limit_row():
    """2026/09 起 MI_INDEX 把上漲與漲停併成『上漲(漲停)』＋『4,107(47)』。"""
    payload = {
        "stat": "OK",
        "tables": [
            {
                "title": "漲跌證券數合計",
                "data": [
                    ["上漲(漲停)", "4,107(47)", "209(5)"],
                    ["下跌(跌停)", "9,440(168)", "776(7)"],
                    ["持平", "845", "86"],
                ],
            }
        ],
    }
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = payload
    with patch("taiwan_market._SESSION.get", return_value=mock_resp):
        row = _fetch_twse_index_breadth("20260903")
    assert row is not None
    assert row["up_count"] == 4107 + 209
    assert row["down_count"] == 9440 + 776
    assert row["limit_up"] == 47 + 5
    assert row["limit_down"] == 168 + 7
    assert row["flat_count"] == 845 + 86


def test_index_performance_hides_zero_yahoo_volume():
    from taiwan_market import _format_performance_lines, _index_performance, _market_read_note

    idx = pd.DataFrame(
        {
            "date": ["20260901", "20260902", "20260903"],
            "close": [46948.0, 46164.0, 45857.0],
            "volume": [5_018_300, 4_100_600, 0.0],
            "pct_change": [1.78, -1.67, -0.67],
        }
    )
    perf = _index_performance(idx)
    assert perf["volume"] is None
    assert perf["vol_ratio"] is None
    assert perf["vol_chg_pct"] is None
    lines = _format_performance_lines({**perf, "vs_ma20_pct": 0.9, "vs_high52_pct": -4.0})
    joined = "\n".join(lines)
    assert "量比 0.00" not in joined
    assert "量縮 100" not in joined
    assert "量未齊" in joined
    assert "0.0萬張" not in joined
    note = _market_read_note({**perf, "vs_ma20_pct": 0.9, "vs_high52_pct": -4.0, "chg5_pct": 0.1})
    assert "量比 0.00" not in note


def test_regime_close_keeps_official_two_decimals():
    from taiwan_market import _regime_from_closes

    closes = pd.Series([45857.66] * 20 + [46551.13])
    out = _regime_from_closes(closes)
    assert out["close"] == 46551.13
    assert out["close"] != 46551.1


def test_regime_from_closes_default_breadth_no_phantom():
    """缺廣度不准預設 50 假加分（選邊 2：完整軌誠實缺樣）。"""
    from taiwan_market import _regime_from_closes

    closes = pd.Series([float(20000 + i * 30) for i in range(80)])
    bare = _regime_from_closes(closes)
    phantom = _regime_from_closes(closes, breadth_pct=50.0)
    assert bare["score"] == phantom["score"] - 1
    assert bare["score"] < phantom["score"]


def test_refresh_index_daily_regime_matches_analyze(tmp_path):
    """fuse 回寫後表欄 regime ＝ analyze 完整軌。"""
    import sqlite3
    from datetime import datetime, timedelta

    from taiwan_market import (
        analyze_taiwan_market,
        ensure_index_breadth_daily_table,
        ensure_index_daily_table,
        refresh_index_daily_regime,
    )

    db = str(tmp_path / "reg.db")
    ensure_index_daily_table(db)
    ensure_index_breadth_daily_table(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS stock_universe (stock_id TEXT, is_active INT)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS daily_quotes "
        "(stock_id TEXT, date TEXT, close REAL, volume REAL, high REAL, low REAL)"
    )
    base = datetime(2025, 6, 2)
    closes = [20000.0 + i * 40 for i in range(80)]
    days = []
    for i, c in enumerate(closes):
        day = (base + timedelta(days=i)).strftime("%Y%m%d")
        days.append(day)
        conn.execute(
            "INSERT INTO index_daily(date, symbol, open, high, low, close, volume, "
            "pct_change, ma20, ma60, regime, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (day, "TWII", c, c, c, c, 1e6, 0.1, c, c, "bull", "t"),
        )
    last = days[-1]
    conn.execute(
        "INSERT INTO index_breadth_daily("
        "date, up_count, down_count, limit_up, limit_down, flat_count, "
        "up_tw, down_tw, up_two, down_two, source, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (last, 200, 800, 0, 0, 50, 100, 400, 100, 400, "test", "t"),
    )
    conn.commit()
    conn.close()
    rr = refresh_index_daily_regime(db, last, lookback_days=5)
    assert rr.get("ok")
    snap = analyze_taiwan_market(db, last, db_only=True, page_light=True)
    conn = sqlite3.connect(db)
    row = conn.execute(
        "SELECT regime FROM index_daily WHERE date=? AND symbol='TWII'", (last,)
    ).fetchone()
    conn.close()
    assert snap.get("ok")
    assert row and row[0] == snap.get("regime")


def test_format_performance_shows_fmtqik_volume():
    from taiwan_market import _format_performance_lines

    lines = _format_performance_lines(
        {"volume": 9_267_047, "vs_ma20_pct": 1.2, "vs_high52_pct": -3.0}
    )
    joined = "\n".join(lines)
    assert "全日量" in joined
    assert "926.7萬張" in joined
    nan_lines = _format_performance_lines(
        {"volume": 9_267_047, "vs_ma20_pct": 1.2, "vs_high52_pct": -3.0,
         "open": float("nan"), "high": float("nan"), "low": float("nan"),
         "amplitude_pct": float("nan"), "hl_spread": float("nan")}
    )
    assert "nan" not in " ".join(nan_lines)


@patch("taiwan_market._backfill_zero_index_volumes", return_value=0)
@patch("taiwan_market._fetch_index_daily")
@patch("taiwan_market._fetch_twse_index_close")
def test_sync_index_daily_keeps_volume_when_yahoo_zero(
    mock_twse, mock_yahoo, _mock_fill, tmp_path
):
    import sqlite3

    db = str(tmp_path / "idx.db")
    mock_twse.return_value = None
    mock_yahoo.return_value = pd.DataFrame(
        {
            "date": ["20260902", "20260903"],
            "open": [46900.0, 46325.0],
            "high": [46946.0, 46517.0],
            "low": [46164.0, 45839.0],
            "close": [46164.0, 45857.0],
            "volume": [4_100_600.0, 3_800_000.0],
            "pct_change": [-1.67, -0.67],
        }
    )
    r = sync_index_daily(db)
    assert r["ok"]
    mock_yahoo.return_value = pd.DataFrame(
        {
            "date": ["20260902", "20260903"],
            "open": [46900.0, 46325.0],
            "high": [46946.0, 46517.0],
            "low": [46164.0, 45839.0],
            "close": [46164.0, 45857.0],
            "volume": [4_100_600.0, 0.0],
            "pct_change": [-1.67, -0.67],
        }
    )
    sync_index_daily(db)
    conn = sqlite3.connect(db)
    vol, op = conn.execute(
        "SELECT volume, open FROM index_daily WHERE date=?",
        ("20260903",),
    ).fetchone()
    conn.close()
    assert vol == 3_800_000.0
    assert op == 46325.0


@patch("taiwan_market._fetch_index_daily")
@patch("taiwan_market._fetch_twse_index_close")
@patch("official_snapshots.fetch_json")
def test_sync_index_daily_fills_zero_volume_from_fmtqik(
    mock_fmt, mock_twse, mock_yahoo, tmp_path
):
    """Yahoo 當日量從未寫入正數時，用 FMTQIK 官方全日量補上，不准留 0。"""
    import sqlite3

    db = str(tmp_path / "idx_fmt.db")
    mock_twse.return_value = None
    mock_yahoo.return_value = pd.DataFrame(
        {
            "date": ["20260923", "20260924"],
            "open": [48000.0, 48100.0],
            "high": [48200.0, 48250.0],
            "low": [47800.0, 47900.0],
            "close": [48157.29, 48024.60],
            "volume": [10_473_893.0, 0.0],
            "pct_change": [0.75, -0.28],
        }
    )
    mock_fmt.return_value = [
        {
            "Date": "1150923",
            "TradeVolume": "10473893046",
            "TAIEX": "48157.29",
            "Change": "357.12",
        },
        {
            "Date": "1150924",
            "TradeVolume": "8626109510",
            "TAIEX": "48024.60",
            "Change": "-132.69",
        },
    ]
    r = sync_index_daily(db)
    assert r["ok"]
    assert r.get("fmtqik_volume_fill", 0) >= 1
    conn = sqlite3.connect(db)
    vol = conn.execute(
        "SELECT volume FROM index_daily WHERE date=?",
        ("20260924",),
    ).fetchone()[0]
    conn.close()
    assert vol == 8_626_110.0


def test_format_performance_marks_volume_missing():
    from taiwan_market import _format_performance_lines

    lines = _format_performance_lines(
        {"volume": None, "vs_ma20_pct": 1.2, "vs_high52_pct": -3.0}
    )
    joined = "\n".join(lines)
    assert "量未齊" in joined
    assert "0.0萬張" not in joined
    assert "0張" not in joined


def test_us_cache_fresh_enough_one_session():
    from taiwan_market import _us_cache_fresh_enough

    assert _us_cache_fresh_enough("20260924", "20260924") is True
    assert _us_cache_fresh_enough("20260923", "20260924") is True
    assert _us_cache_fresh_enough("20260908", "20260924") is False
    assert _us_cache_fresh_enough("", "20260924") is False


def test_overnight_lines_refuse_stale_us_with_live_phase(tmp_path):
    """快取停在舊交易日時，不准並列現況時段＋舊％。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from taiwan_market import _format_overnight_watch_lines, ensure_index_daily_table
    from us_overnight import save_us_overnight

    db = str(tmp_path / "us_stale.db")
    ensure_index_daily_table(db)
    save_us_overnight(
        db,
        "20260908",
        {
            "ok": True,
            "regime": "ok",
            "us_session": "20260908",
            "us_phase": "overnight",
            "vix": 14.0,
            "vix_pct": -1.0,
            "dji_pct": 1.5,
            "spx_pct": 1.2,
            "ixic_pct": 1.8,
            "sox_pct": 2.0,
        },
    )
    # 紐約現金盤中：若誤用牆鐘時段會顯示「現金盤中」
    now = datetime(2026, 9, 24, 11, 0, tzinfo=ZoneInfo("America/New_York"))
    lines = _format_overnight_watch_lines(db, "20260924", {}, now=now)
    joined = "\n".join(lines)
    assert "美股收盤尚未接到" in joined
    assert "2026/09/08" in joined
    assert "現金盤中" not in joined
    assert "+1.50%" not in joined
    assert "+1.5%" not in joined


def test_overnight_lines_aligned_keeps_quotes(tmp_path):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from taiwan_market import _format_overnight_watch_lines, ensure_index_daily_table
    from us_overnight import save_us_overnight

    db = str(tmp_path / "us_ok.db")
    ensure_index_daily_table(db)
    save_us_overnight(
        db,
        "20260924",
        {
            "ok": True,
            "regime": "ok",
            "us_session": "20260923",
            "us_phase": "overnight",
            "vix": 14.0,
            "vix_pct": -1.0,
            "dji_pct": 0.55,
            "spx_pct": 0.40,
            "ixic_pct": 0.70,
            "sox_pct": 0.80,
        },
    )
    now = datetime(2026, 9, 24, 8, 0, tzinfo=ZoneInfo("America/New_York"))
    lines = _format_overnight_watch_lines(db, "20260924", {}, now=now)
    joined = "\n".join(lines)
    assert "美股收盤尚未接到" not in joined
    assert "美股交易日" in joined
    assert "2026/09/23" in joined
    assert "時段" in joined


def test_screen_outlook_refuses_stale_us_like_market_page(tmp_path):
    """海選大盤狀況與大盤鈕：同一過舊 us_overnight，都不准當現況％。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from taiwan_market import (
        _format_overnight_watch_lines,
        ensure_index_daily_table,
        format_screen_market_outlook_html,
    )
    from tg_layout import _html_plain
    from us_overnight import save_us_overnight

    db = str(tmp_path / "us_stale_both.db")
    ensure_index_daily_table(db)
    save_us_overnight(
        db,
        "20260908",
        {
            "ok": True,
            "regime": "ok",
            "us_session": "20260908",
            "us_phase": "overnight",
            "vix": 15.72,
            "vix_pct": 2.75,
            "dji_pct": 0.1,
            "spx_pct": -0.2,
            "ixic_pct": -0.32,
            "sox_pct": 1.30,
            "tsm_pct": 2.35,
            "brent_px": 80.0,
            "brent_pct": 0.5,
        },
    )
    now = datetime(2026, 9, 25, 10, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    page_us = "\n".join(_format_overnight_watch_lines(db, "20260924", {}, now=now))
    screen = format_screen_market_outlook_html(
        db,
        "20260924",
        snap={
            "ok": True,
            "as_of": "20260924",
            "close": 48024.6,
            "chg1_pct": -0.28,
            "vs_ma20_pct": 2.7,
            "regime": "bull",
            "falling_risk": 0,
        },
        now=now,
    )
    plain_page = _html_plain(page_us)
    plain_screen = _html_plain(screen)
    assert "美股收盤尚未接到" in plain_page
    assert "美股收盤尚未接到" in plain_screen
    assert "2026/09/08" in plain_page
    assert "2026/09/08" in plain_screen
    assert "-0.32%" not in plain_page
    assert "-0.32%" not in plain_screen
    assert "+1.30%" not in plain_screen
    assert "大盤中性" not in plain_screen
    assert "布蘭特" not in plain_screen  # 過舊美股列的油匯也不准當現況


def test_screen_and_market_us_face_align_when_fresh(tmp_path):
    """新鮮美股：海選判斷短語與大盤頁判斷一致（不准一邊大盤中性、一邊中性）。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from taiwan_market import (
        _format_overnight_watch_lines,
        ensure_index_daily_table,
        format_screen_market_outlook_html,
    )
    from tg_layout import _html_plain
    from us_overnight import save_us_overnight

    db = str(tmp_path / "us_fresh_both.db")
    ensure_index_daily_table(db)
    save_us_overnight(
        db,
        "20260924",
        {
            "ok": True,
            "regime": "ok",
            "us_session": "20260923",
            "us_phase": "overnight",
            "vix": 14.0,
            "vix_pct": -1.0,
            "dji_pct": 0.10,
            "spx_pct": 0.05,
            "ixic_pct": -0.12,
            "sox_pct": 0.02,
        },
    )
    now = datetime(2026, 9, 24, 16, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    page = "\n".join(_format_overnight_watch_lines(db, "20260924", {}, now=now))
    screen = format_screen_market_outlook_html(
        db,
        "20260924",
        snap={
            "ok": True,
            "as_of": "20260924",
            "close": 48024.6,
            "chg1_pct": -0.28,
            "vs_ma20_pct": 2.7,
            "regime": "neutral",
            "falling_risk": 20,
        },
        now=now,
    )
    assert "中性" in _html_plain(page)
    assert "<code>中性</code>" in screen
    assert "大盤中性" not in screen
    assert "美股交易日" in _html_plain(page)
    assert "美股交易日" in _html_plain(screen)
    assert "-0.12%" in _html_plain(page)
    assert "-0.12%" in _html_plain(screen)


@patch("taiwan_market._fetch_twse_index_breadth")
def test_sync_index_breadth_daily_writes_table(mock_fetch, tmp_path):
    import sqlite3

    from taiwan_market import sync_index_breadth_daily

    db = str(tmp_path / "br.db")
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE stock_universe (stock_id TEXT PRIMARY KEY, stock_name TEXT, "
        "market_type TEXT, asset_type TEXT, industry TEXT, is_active INT, updated_at TEXT)"
    )
    conn.execute(
        "CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, pct_change REAL, close REAL)"
    )
    conn.executemany(
        "INSERT INTO stock_universe VALUES (?,?,?,?,?,?,?)",
        [
            ("2330", "台積電", "TW", "STOCK", "", 1, ""),
            ("1101", "台泥", "TW", "STOCK", "", 1, ""),
            ("6488", "環球晶", "TWO", "STOCK", "", 1, ""),
            ("00878", "國泰永續高股息", "TW", "ETF_PASSIVE", "ETF", 1, ""),
        ],
    )
    conn.executemany(
        "INSERT INTO daily_quotes VALUES (?,?,?,?)",
        [
            ("20250829", "2330", 1.2, 100.0),
            ("20250829", "1101", -0.5, 20.0),
            ("20250829", "6488", 0.8, 150.0),
            ("20250829", "00878", 3.0, 22.0),
        ],
    )
    conn.commit()
    conn.close()
    mock_fetch.return_value = {
        "date": "20250829",
        "up_count": 1204,
        "down_count": 629,
        "limit_up": 57,
        "limit_down": 11,
        "flat_count": 244,
        "up_tw": 792,
        "down_tw": 428,
        "up_two": 412,
        "down_two": 201,
        "source": "twse",
    }
    r = sync_index_breadth_daily(db, dates=["20250829"])
    assert r["ok"] and r["rows"] >= 1
    conn = sqlite3.connect(db)
    row = conn.execute(
        "SELECT up_count, down_count, up_tw, up_two, limit_up, source FROM index_breadth_daily WHERE date=?",
        ("20250829",),
    ).fetchone()
    conn.close()
    assert row[:4] == (2, 1, 1, 1)
    assert row[4] == 57
    assert row[5] == "quotes"


@patch("taiwan_market._fetch_twse_index_breadth")
def test_sync_index_breadth_daily_skips_on_fetch_fail(mock_fetch, tmp_path):
    from taiwan_market import sync_index_breadth_daily

    db = str(tmp_path / "empty_br.db")
    mock_fetch.return_value = None
    r = sync_index_breadth_daily(db, dates=["20250829"])
    assert not r["ok"] and r["rows"] == 0


@patch("taiwan_market._fetch_index_daily")
def test_format_taiwan_market_page_read_only(mock_fetch, tmp_path):
    import sqlite3

    from taiwan_market import ensure_index_daily_table, format_taiwan_market_page_html

    db = tmp_path / "page.db"
    ensure_index_daily_table(str(db))
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE stock_universe (stock_id TEXT, is_active INT)")
    conn.execute("CREATE TABLE daily_quotes (stock_id TEXT, date TEXT, close REAL, volume REAL)")
    conn.execute("INSERT INTO stock_universe VALUES ('2330', 1)")
    for i, c in enumerate(range(100, 121)):
        conn.execute(
            "INSERT INTO daily_quotes VALUES ('2330', ?, ?, 1000)",
            (f"202608{i+1:02d}", float(c)),
        )
    for i in range(1, 25):
        d = f"202608{i:02d}"
        close = 22000.0 + i * 50
        conn.execute(
            """
            INSERT INTO index_daily(date, symbol, close, volume, pct_change, ma20, ma60, regime, updated_at)
            VALUES (?, 'TWII', ?, 1e9, 0.1, ?, ?, 'bull', 'test')
            """,
            (d, close, close - 100, close - 200),
        )
    conn.commit()
    conn.close()
    html = format_taiwan_market_page_html(
        str(db),
        "20260824",
        now=datetime(2026, 8, 24, 17, 0, tzinfo=ZoneInfo("Asia/Taipei")),
    )
    assert "台股大盤" in html
    assert "官方收" in html or "休市上一收" in html or "已收盤" in html
    assert "<b>結構</b>" not in html
    assert html.find("大方向") < html.find("加權指數")
    assert "距月線" in html
    mock_fetch.assert_not_called()


@patch("taiwan_market._fetch_index_daily")
def test_format_taiwan_market_page_no_yahoo_fallback(mock_fetch, tmp_path):
    from taiwan_market import format_taiwan_market_page_html

    db = tmp_path / "empty.db"
    html = format_taiwan_market_page_html(str(db))
    assert "庫空" not in html
    assert "暫不可用" not in html
    assert "指數資料讀取異常" in html
    mock_fetch.assert_not_called()


def test_index_performance_periods():
    import pandas as pd

    from taiwan_market import _index_performance, _market_read_note

    dates = [f"2026{m:02d}01" for m in range(1, 8)] + ["20260820"]
    closes = [20000, 21000, 22000, 23000, 24000, 25000, 26000, 25500]
    idx = pd.DataFrame(
        {
            "date": dates,
            "close": closes,
            "volume": [1e9] * 8,
            "pct_change": [0.2] * 7 + [-1.9],
        }
    )
    perf = _index_performance(idx)
    assert perf["chg1_pct"] == -1.9
    assert perf["vs_high52_pct"] is not None
    assert perf["vs_high52_pct"] < 0
    assert perf["vol_ratio"] == 1.0
    snap = {
        "vs_ma20_pct": -1.2,
        "vs_ma60_pct": 2.0,
        "chg5_pct": -2.1,
        "vs_high52_pct": -4.0,
        "vol_ratio": 0.7,
        "breadth_above_ma20": 42,
        "falling_risk": 10,
    }
    note = _market_read_note(snap)
    assert "月線下" in note
    assert "量是平常的 0.70 倍" in note
    assert "；" not in note


def test_market_regime_plain_example_and_same_bubble():
    """燈號白話貼在表頭；超長從加權指數前切開，不准切在燈號中間。"""
    from taiwan_market import _market_read_note, _page_regime_lines
    from tg_layout import _html_plain, chunk_telegram_html

    snap = {
        "regime": "neutral",
        "regime_label": "區間震盪",
        "regime_plus": "trend_down",
        "regime_plus_label": "空頭延伸",
        "falling_risk": 50,
        "vs_ma20_pct": -2.1,
        "vs_ma60_pct": 0.4,
        "chg5_pct": -4.5,
        "vs_high52_pct": -5.4,
        "vol_ratio": 1.34,
        "breadth_above_ma20": 46,
    }
    rows = "\n".join(_page_regime_lines(snap))
    note = _market_read_note(snap)
    plain = _html_plain(rows + "\n" + note)
    assert "大方向" in plain and "區間震盪，沒有單邊" in plain
    assert "短線" in plain and "還在往下" in plain
    assert "空頭延伸" not in plain
    assert "下跌風險" in plain and "往下跌的風險中等，50 分，100 分最危險。" in plain
    from taiwan_market import _falling_risk_face

    assert _falling_risk_face(35) == "往下跌的風險中等，35 分，100 分最危險。"
    assert _falling_risk_face(60) == "往下跌的風險偏高，60 分，100 分最危險。"
    assert _falling_risk_face(34) == "往下跌的風險偏低，34 分，100 分最危險。"
    assert "月線下 2.1%。季線上。近5日 -4.5%。離年高 5.4%。量是平常的 1.34 倍。個股站上月線 46%。" in plain
    assert "；" not in note
    assert "<b>結構</b>" not in rows

    head = (
        "<b>📊 台股大盤</b>\n截至　官方收\n"
        "<b>環境觀察｜測試</b>\n狀態一行\n"
        + rows
        + "\n"
        + note
    )
    index = '<a href="https://tw.stock.yahoo.com/">加權指數</a>\n' + ("收盤　12345\n" * 400)
    parts = chunk_telegram_html(head + "\n\n" + index, 3500, reflow=True, cut_before="加權指數")
    assert len(parts) >= 2
    assert "大方向" in parts[0] and "個股站上月線 46%" in parts[0]
    assert "環境觀察" in parts[0]
    assert "加權指數" not in parts[0]
    assert parts[1].startswith("<a ")
    assert "加權指數" in parts[1]
    assert all("大方向" not in p for p in parts[1:])

    untouched = chunk_telegram_html("\n".join(["甲" * 80] * 50), 3500)
    assert len(untouched) >= 2
    assert all(len(p) <= 3500 for p in untouched)


@pytest.mark.production_db
def test_production_db_market_page_has_real_data():
    """Release 庫存在時，大盤頁必須有完整官方融合輸出（非庫空）。"""
    from config import get_db_path
    from taiwan_market import analyze_taiwan_market, format_taiwan_market_page_html

    db = get_db_path()
    snap = analyze_taiwan_market(db, db_only=True)
    assert snap.get("ok") is True
    assert float(snap.get("close") or 0) > 1000
    assert int(snap.get("sample_n") or 0) > 100

    html = format_taiwan_market_page_html(db)
    assert "庫空" not in html
    assert "暫不可用" not in html
    assert "台股大盤" in html
    assert "加權指數" in html
    assert "距月線" in html
    assert "量比 0.00" not in html
    assert "量縮 100" not in html
    assert "站月線" in html


def test_compute_basis_pct():
    from taiwan_market import compute_basis_pct

    assert compute_basis_pct(46000, 47200) == round((47200 - 46000) / 46000 * 100, 2)
    assert compute_basis_pct(0, 100) is None


def test_parse_taifex_history_csv_picks_front_month():
    from taiwan_market import _parse_taifex_history_csv

    sample = (
        "交易日期,契約,到期月份(週別),開盤價,最高價,最低價,收盤價,漲跌價,漲跌%,成交量,結算價,未沖銷契約數,最後最佳買價,最後最佳賣價,歷史最高價,歷史最低價,是否因訊息面暫停交易,交易時段,價差對單式委託成交量\n"
        "2026/08/03,TX,202608  ,43186,43836,42989,43230,-497,-1.14%,69550,43219,109589,43231,43247,49470,39442,,一般,,\n"
        "2026/08/03,TX,202609  ,43368,43966,43260,43388,-500,-1.14%,485,43363,6108,43373,43391,49651,24962,,一般,,\n"
        "2026/08/03,TX,202608  ,43200,43400,43000,43100,-130,-0.30%,38000,43100,0,43110,43120,49470,39442,,盤後,,\n"
    )
    out = _parse_taifex_history_csv(sample.encode("big5"))
    assert "20260803" in out
    assert out["20260803"]["regular"]["close"] == 43230.0
    assert out["20260803"]["regular"]["volume"] == 69550
    assert out["20260803"]["night"]["close"] == 43100.0
    assert out["20260803"]["night"]["session"] == "night"
    utf = _parse_taifex_history_csv(sample.encode("utf-8"))
    assert utf["20260803"]["regular"]["close"] == 43230.0
    te_sample = (
        "交易日期,契約,到期月份(週別),開盤價,最高價,最低價,收盤價,漲跌價,漲跌%,成交量,結算價,未沖銷契約數,最後最佳買價,最後最佳賣價,歷史最高價,歷史最低價,是否因訊息面暫停交易,交易時段,價差對單式委託成交量\n"
        "2026/08/03,TE,202608  ,2100,2150,2080,2120,-20,-0.93%,8000,2120,12000,2121,2122,2500,1800,,一般,,\n"
        "2026/08/03,TE,202609  ,2110,2160,2090,2130,-18,-0.84%,90,2130,400,2131,2132,2510,1810,,一般,,\n"
        "2026/08/03,TE,202608  ,2115,2140,2095,2105,-15,-0.71%,5000,2105,0,2106,2107,2500,1800,,盤後,,\n"
        "2026/08/03,TX,202608  ,43186,43836,42989,43230,-497,-1.14%,69550,43219,109589,43231,43247,49470,39442,,一般,,\n"
    )
    te = _parse_taifex_history_csv(te_sample.encode("utf-8"), symbol="TE")
    assert te["20260803"]["regular"]["close"] == 2120.0
    assert te["20260803"]["regular"]["volume"] == 8000
    assert te["20260803"]["night"]["close"] == 2105.0
    assert te["20260803"]["regular"]["symbol"] == "TE"
    tx_mixed = _parse_taifex_history_csv(te_sample.encode("utf-8"))
    assert tx_mixed["20260803"]["regular"]["close"] == 43230.0
    assert tx_mixed["20260803"]["regular"]["symbol"] == "TX"


def test_decode_official_bytes_utf8_and_big5():
    from taiwan_market import _decode_official_bytes

    s = "交易日期,契約\n"
    assert "交易日期" in _decode_official_bytes(s.encode("utf-8"))
    assert "交易日期" in _decode_official_bytes(s.encode("utf-8-sig"))
    assert "交易日期" in _decode_official_bytes(s.encode("big5"))


@patch("taiwan_market._download_taifex_history_chunk")
@patch("taiwan_market._cached_taifex_all_sessions")
def test_fetch_taifex_sessions_fills_night_from_history(mock_cache, mock_hist):
    """OpenAPI 只有日盤時，必須再用歷史 CSV 補夜盤（第二來源）。"""
    from taiwan_market import _fetch_taifex_tx_sessions

    mock_cache.return_value = {
        "20261113": {
            "TX": {
                "regular": {
                    "date": "20261113",
                    "close": 43000.0,
                    "session": "regular",
                }
            }
        }
    }
    mock_hist.return_value = {
        "20261113": {
            "night": {
                "date": "20261113",
                "close": 43706.0,
                "session": "night",
            }
        }
    }
    out = _fetch_taifex_tx_sessions("20261113")
    assert float(out["regular"]["close"]) == 43000.0
    assert float(out["night"]["close"]) == 43706.0
    mock_hist.assert_called_once()


@patch("taiwan_market._fetch_taifex_tx_sessions")
def test_sync_futures_daily_writes_row(mock_fetch, tmp_path):
    from taiwan_market import ensure_futures_daily_table, load_futures_daily, load_futures_night, sync_futures_daily

    db = str(tmp_path / "fut.db")

    def _sessions(_date, *, symbol="TX"):
        if symbol == "TE":
            return {
                "regular": {
                    "date": "20260901",
                    "contract_month": "202609",
                    "open": 2100.0,
                    "high": 2150.0,
                    "low": 2080.0,
                    "close": 2120.0,
                    "settlement": 2120.0,
                    "volume": 8000,
                    "open_interest": 12000,
                    "pct_change": -0.93,
                    "source": "taifex",
                    "session": "regular",
                },
                "night": {
                    "date": "20260901",
                    "contract_month": "202609",
                    "open": 2110.0,
                    "high": 2140.0,
                    "low": 2090.0,
                    "close": 2105.0,
                    "settlement": 2105.0,
                    "volume": 5000,
                    "open_interest": 0,
                    "pct_change": -0.71,
                    "source": "taifex",
                    "session": "night",
                },
            }
        return {
            "regular": {
                "date": "20260901",
                "contract_month": "202609",
                "open": 46000.0,
                "high": 47220.0,
                "low": 45987.0,
                "close": 47209.0,
                "settlement": 47201.0,
                "volume": 57627,
                "open_interest": 104368,
                "pct_change": 2.68,
                "source": "taifex",
                "session": "regular",
            },
            "night": {
                "date": "20260901",
                "contract_month": "202609",
                "open": 47000.0,
                "high": 47300.0,
                "low": 46800.0,
                "close": 46900.0,
                "settlement": 46900.0,
                "volume": 30000,
                "open_interest": 0,
                "pct_change": -0.65,
                "source": "taifex",
                "session": "night",
            },
        }

    mock_fetch.side_effect = _sessions
    r = sync_futures_daily(db, dates=["20260901"], backfill_days=0)
    assert r["ok"]
    assert r["history"]["reason"] == "pytest"
    row = load_futures_daily(db, "20260901")
    assert row and row["close"] == 47209.0
    night = load_futures_night(db, "20260901")
    assert night and night["close"] == 46900.0
    te = load_futures_daily(db, "20260901", symbol="TE")
    assert te and te["close"] == 2120.0
    te_night = load_futures_night(db, "20260901", symbol="TE")
    assert te_night and te_night["close"] == 2105.0


@patch("taiwan_market._fetch_taifex_tx_sessions")
def test_sync_futures_daily_backfill_zero_with_existing_rows(mock_fetch, tmp_path):
    """庫已有足夠列且 backfill_days=0 時，不可再 UnboundLocalError(datetime)。"""
    import sqlite3

    from taiwan_market import ensure_futures_daily_table, sync_futures_daily

    db = str(tmp_path / "fut2.db")
    ensure_futures_daily_table(db)
    conn = sqlite3.connect(db)
    for i in range(12):
        conn.execute(
            """
            INSERT INTO futures_daily(
                date, symbol, session, contract_month, open, high, low, close,
                settlement, volume, open_interest, pct_change, source, updated_at
            ) VALUES (?, 'TX', 'regular', '202609', 1, 2, 1, 2, 2, 10, 10, 0, 'taifex', 't')
            """,
            (f"202608{i + 10:02d}",),
        )
        conn.execute(
            """
            INSERT INTO futures_daily(
                date, symbol, session, contract_month, open, high, low, close,
                settlement, volume, open_interest, pct_change, source, updated_at
            ) VALUES (?, 'TE', 'regular', '202609', 1, 2, 1, 2, 2, 10, 10, 0, 'taifex', 't')
            """,
            (f"202608{i + 10:02d}",),
        )
    conn.commit()
    conn.close()
    mock_fetch.return_value = {
        "regular": {
            "date": "20260901",
            "contract_month": "202609",
            "open": 1.0,
            "high": 2.0,
            "low": 1.0,
            "close": 2.0,
            "settlement": 2.0,
            "volume": 1,
            "open_interest": 1,
            "pct_change": 0.0,
            "source": "taifex",
            "session": "regular",
        }
    }
    r = sync_futures_daily(db, dates=["20260901"], backfill_days=0)
    assert r["ok"]
    assert "error" not in r
    assert r["history"]["reason"] == "pytest"


def test_tx_history_start_covers_202403():
    from taiwan_market import _TX_HISTORY_START

    assert _TX_HISTORY_START == "202403"


def test_tx_month_bounds():
    from taiwan_market import _tx_month_bounds

    assert _tx_month_bounds("202501") == ("2025/01/01", "2025/01/31")
    assert _tx_month_bounds("202502") == ("2025/02/01", "2025/02/28")
    assert _tx_month_bounds("202512") == ("2025/12/01", "2025/12/31")


def test_backfill_tx_monthly_gap_skips_in_pytest(tmp_path):
    from taiwan_market import backfill_tx_monthly_gap

    r = backfill_tx_monthly_gap(str(tmp_path / "txskip.db"))
    assert r["reason"] == "pytest"
    assert r["ok"] is False
    assert r["fetched"] == 0


@patch("taiwan_market._download_taifex_history_chunk")
def test_backfill_tx_monthly_gap_writes_202501(mock_dl, tmp_path):
    from taiwan_market import (
        backfill_tx_monthly_gap,
        ensure_futures_daily_table,
        load_futures_daily,
        load_futures_night,
    )

    db = str(tmp_path / "txhist.db")
    ensure_futures_daily_table(db)
    jan = {}
    for i in range(2, 22):
        d = f"202501{i:02d}"
        jan[d] = {
            "regular": {
                "date": d,
                "session": "regular",
                "contract_month": "202501",
                "open": 21900.0,
                "high": 22100.0,
                "low": 21800.0,
                "close": 22000.0 + i,
                "settlement": 22000.0,
                "volume": 100,
                "open_interest": 50,
                "pct_change": 0.1,
                "source": "taifex",
            },
            "night": {
                "date": d,
                "session": "night",
                "contract_month": "202501",
                "open": 21850.0,
                "high": 22050.0,
                "low": 21750.0,
                "close": 21950.0 + i,
                "settlement": 21950.0,
                "volume": 80,
                "open_interest": 0,
                "pct_change": -0.2,
                "source": "taifex",
            },
        }

    def _chunk(start, end, *, symbol="TX"):
        if str(start).startswith("2025/01"):
            return jan
        return {}

    mock_dl.side_effect = _chunk
    r = backfill_tx_monthly_gap(db, force=True)
    assert r["ok"]
    assert r["rows"] == 40
    assert r["fetched"] >= 1
    day = load_futures_daily(db, "20250102")
    assert day and day["low"] == 21800.0 and day["close"] == 22002.0
    night = load_futures_night(db, "20250102")
    assert night and night["close"] == 21952.0
    assert load_futures_daily(db, "20250102", symbol="TE") is None


@patch("taiwan_market._download_taifex_history_chunk")
def test_backfill_tx_monthly_gap_already_skips_download(mock_dl, tmp_path):
    import sqlite3

    from taiwan_market import backfill_tx_monthly_gap, ensure_futures_daily_table

    db = str(tmp_path / "txfull.db")
    ensure_futures_daily_table(db)
    conn = sqlite3.connect(db)
    d0 = datetime(2024, 3, 2)
    for i in range(200):
        d = (d0 + timedelta(days=i)).strftime("%Y%m%d")
        conn.execute(
            """
            INSERT INTO futures_daily(
                date, symbol, session, contract_month, open, high, low, close,
                settlement, volume, open_interest, pct_change, source, updated_at
            ) VALUES (?, 'TX', 'regular', '202501', 1, 2, 1, 2, 2, 10, 10, 0, 'taifex', 't')
            """,
            (d,),
        )
    conn.commit()
    conn.close()
    r = backfill_tx_monthly_gap(db, force=True)
    assert r["ok"]
    assert r["reason"] == "already"
    assert r["min"] == "20240302"
    assert r["n"] == 200
    mock_dl.assert_not_called()


def test_market_page_includes_futures_section(tmp_path):
    import sqlite3

    from taiwan_market import (
        ensure_futures_daily_table,
        ensure_index_daily_table,
        format_taiwan_market_page_html,
    )

    db = str(tmp_path / "mf.db")
    ensure_index_daily_table(db)
    ensure_futures_daily_table(db)
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE stock_universe (stock_id TEXT, is_active INT)")
    conn.execute("CREATE TABLE daily_quotes (stock_id TEXT, date TEXT, close REAL, volume REAL)")
    conn.execute("INSERT INTO stock_universe VALUES ('2330', 1)")
    for i in range(1, 25):
        d = f"202608{i:02d}"
        close = 22000.0 + i * 50
        conn.execute(
            """
            INSERT INTO index_daily(date, symbol, close, volume, pct_change, ma20, ma60, regime, updated_at)
            VALUES (?, 'TWII', ?, 1e9, 0.1, ?, ?, 'bull', 'test')
            """,
            (d, close, close - 100, close - 200),
        )
        conn.execute(
            """
            INSERT INTO futures_daily(
                date, symbol, session, contract_month, open, high, low, close,
                settlement, volume, open_interest, pct_change, source, updated_at
            ) VALUES (?, 'TX', 'regular', '202608', ?, ?, ?, ?, ?, 1000, 50000, 0.2, 'taifex', 'test')
            """,
            (d, close + 50, close + 100, close + 30, close + 80, close + 75),
        )
        conn.execute(
            """
            INSERT INTO futures_daily(
                date, symbol, session, contract_month, open, high, low, close,
                settlement, volume, open_interest, pct_change, source, updated_at
            ) VALUES (?, 'TX', 'night', '202608', ?, ?, ?, ?, ?, 800, 0, -0.2, 'taifex', 'test')
            """,
            (d, close + 40, close + 90, close + 20, close + 60, close + 55),
        )
        conn.execute(
            """
            INSERT INTO futures_daily(
                date, symbol, session, contract_month, open, high, low, close,
                settlement, volume, open_interest, pct_change, source, updated_at
            ) VALUES (?, 'TE', 'regular', '202608', 2100, 2150, 2080, 2120, 2120, 8000, 12000, -0.5, 'taifex', 'test')
            """,
            (d,),
        )
        conn.execute(
            """
            INSERT INTO futures_daily(
                date, symbol, session, contract_month, open, high, low, close,
                settlement, volume, open_interest, pct_change, source, updated_at
            ) VALUES (?, 'TE', 'night', '202608', 2110, 2140, 2090, 2105, 2105, 5000, 0, -0.7, 'taifex', 'test')
            """,
            (d,),
        )
        conn.execute("INSERT INTO daily_quotes VALUES ('2330', ?, ?, 1000)", (d, float(100 + i)))
    conn.commit()
    conn.close()
    from us_overnight import save_us_overnight

    save_us_overnight(
        db,
        "20260824",
        {
            "ok": True,
            "regime": "ok",
            "us_session": "20260823",
            "us_phase": "overnight",
            "vix": 14.19,
            "vix_pct": -2.1,
            "dji_pct": 1.18,
            "dji_chg": 480.0,
            "spx_pct": 1.02,
            "spx_chg": 55.0,
            "ixic_pct": 1.40,
            "ixic_chg": 220.0,
            "sox_pct": 1.10,
            "sox_chg": 40.0,
            "nq_f_pct": 0.52,
            "nq_f_chg": 110.0,
            "es_f_pct": 0.31,
            "es_f_chg": 16.0,
            "ym_f_pct": 0.44,
            "ym_f_chg": 160.0,
            "tsm_pct": 0.36,
            "tsm_chg": 0.80,
            "tsm_post_pct": 0.12,
            "tsm_post_chg": 0.25,
            "nvda_pct": 1.80,
            "nvda_chg": 3.10,
            "nvda_post_pct": 0.22,
            "nvda_post_chg": 0.40,
        },
    )
    import taiwan_market as tm

    tm._TX_SESS_CACHE = (0.0, {})
    with patch("taiwan_market._taifex_openapi_all_rows", return_value=[]):
        html = format_taiwan_market_page_html(
            db, "20260824", now=datetime(2026, 8, 24, 8, 0, tzinfo=ZoneInfo("America/New_York"))
        )
    assert "台指期" in html
    assert "比現貨" in html
    assert "未平倉" in html
    assert "夜盤" in html
    assert "電子期夜盤" in html
    assert "2,105" in html
    assert "美股" in html
    assert "美股時段" not in html
    assert "前一晚該看" not in html
    assert "那指期" in html
    assert "那斯達克期貨+" not in html
    assert "台積後" in html
    assert "輝達後" in html
    assert "電子鏈夜盤" not in html
    assert "大盤中性" not in html
    assert "OI " not in html
    assert "基差" not in html
    assert "近月" not in html
    assert "<b>結構</b>" not in html
    head, _, tail = html.partition("加權指數")
    assert "大方向" in head and "短線" in head and "下跌風險" in head
    # 頁尾觀盤鏈定式含「定大方向」；加權指數本體段落仍不准重複燈號語
    body_tail = tail.split("觀盤鏈", 1)[0]
    assert "大方向" not in body_tail
    assert "盤勢" not in head and "細分" not in head
    lights = head[head.find("大方向"):]
    anchor = lights.rfind("<a ")
    if anchor >= 0:
        lights = lights[:anchor]
    assert "\n\n" not in lights.rstrip("\n")


def test_resolve_te_night_from_cache_not_tx(tmp_path):
    from taiwan_market import (
        _cached_taifex_sessions_by_date,
        ensure_futures_daily_table,
        resolve_futures_night,
    )
    import taiwan_market as tm

    db = str(tmp_path / "te.db")
    ensure_futures_daily_table(db)
    old_cache = tm._TX_SESS_CACHE
    tm._TX_SESS_CACHE = (
        0.0,
        {
            "20260901": {
                "TX": {"night": {"close": 47000, "date": "20260901", "session": "night"}},
                "TE": {"night": {"close": 2105, "date": "20260901", "session": "night"}},
            }
        },
    )
    try:
        te = resolve_futures_night(db, "20260901", symbol="TE")
        assert te and te["close"] == 2105
        tx = resolve_futures_night(db, "20260901")
        assert tx and tx["close"] == 47000
        unwrapped = _cached_taifex_sessions_by_date()
        assert unwrapped["20260901"]["night"]["close"] == 47000
        assert "TE" not in unwrapped["20260901"]
    finally:
        tm._TX_SESS_CACHE = old_cache


def test_outlook_action_plain_risk_off_and_neutral():
    from taiwan_market import _outlook_action_plain

    off = _outlook_action_plain(
        us_regime="risk_off",
        night_vs_day=0.2,
        tw_regime="bull",
        falling_risk=10,
        vs_ma20=1.2,
        ixic_pct=-2.0,
    )
    assert "逆風" in off
    hold = _outlook_action_plain(
        us_regime="ok",
        night_vs_day=-0.05,
        tw_regime="neutral",
        falling_risk=20,
        vs_ma20=0.8,
        ixic_pct=0.21,
    )
    assert "已過閘買訊" in hold
    assert "紅箭確認照表" not in hold
    assert "還在零照表" not in hold
    assert "周帶量" not in hold
    cheap_night = _outlook_action_plain(
        us_regime="ok",
        night_vs_day=-0.46,
        tw_regime="bull",
        falling_risk=15,
        vs_ma20=1.2,
        ixic_pct=1.4,
    )
    assert "已過閘買訊" in cheap_night
    assert "台指期夜盤比日盤便宜" in cheap_night
    assert "周帶量" not in cheap_night
    assert "逆風" not in cheap_night


def test_outlook_action_names_tx_night_not_us():
    from taiwan_market import _outlook_action_plain

    msg = _outlook_action_plain(
        us_regime="ok",
        night_vs_day=-0.46,
        tw_regime="bull",
        falling_risk=15,
        vs_ma20=1.2,
        ixic_pct=1.4,
    )
    assert "台指期夜盤" in msg
    assert "美股夜盤" not in msg


def test_screen_outlook_us_strong_says_firm_not_neutral():
    from taiwan_market import format_screen_market_outlook_html

    html = format_screen_market_outlook_html(
        ":memory:",
        "20260921",
        snap={
            "ok": True,
            "as_of": "20260921",
            "close": 46000.0,
            "chg1_pct": 0.4,
            "vs_ma20_pct": 1.2,
            "regime": "neutral",
            "falling_risk": 20,
            "futures": {"close": 26500, "date": "20260921"},
            "futures_night": {"close": 26380, "date": "20260921"},
        },
        us_snap={
            "ok": True,
            "regime": "ok",
            "dji_pct": 0.8,
            "spx_pct": 1.0,
            "ixic_pct": 1.4,
            "sox_pct": 1.2,
            "vix": 15.0,
        },
    )
    assert "美股" in html and "<code>偏多</code>" in html
    assert "大盤中性" not in html
    assert "大盤偏多" not in html
    assert "台指期夜盤比日盤便宜" in html or (
        "台指期夜盤" in html and "比日盤收便宜" in html
    )
    assert "台指期夜盤" in html


def test_format_screen_market_outlook_html_plain_language():
    from taiwan_market import format_screen_market_outlook_html

    html = format_screen_market_outlook_html(
        ":memory:",
        "20260904",
        snap={
            "ok": True,
            "as_of": "20260904",
            "close": 46551.12,
            "chg1_pct": 0.32,
            "vs_ma20_pct": 1.2,
            "regime": "neutral",
            "falling_risk": 20,
            "futures": {"close": 26500, "date": "20260904"},
            "futures_night": {
                "close": 26580,
                "date": "20260904",
                "contract_month": "202609",
                "open": 26400,
                "high": 26600,
                "low": 26300,
                "volume": 38370,
            },
            "tx_foreign_oi": {
                "date": "20260904",
                "oi_long": 8153,
                "oi_short": 90542,
                "oi_net": -82389,
            },
        },
        us_snap={
            "ok": True,
            "regime": "ok",
            "ixic_pct": 0.21,
            "sox_pct": 0.10,
            "vix": 15.2,
        },
        rotated_names=["電腦"],
        now=datetime(2026, 9, 4, 10, 0, tzinfo=ZoneInfo("Asia/Taipei")),
        flow_maps={
            "just_rotated": {"電腦及週邊設備業": 1},
            "just_rotated_rows": [{"industry": "電腦及週邊設備業", "three_net": 192637}],
            "inflow_rows": [
                {
                    "industry": "電腦及週邊設備業",
                    "three_net": 192637,
                    "top_buy_name": "仁寶",
                    "top_buy_three": 71016,
                    "avg_pct": 2.46,
                },
                {
                    "industry": "金融業",
                    "three_net": 76809,
                    "top_buy_name": "兆豐金",
                    "top_buy_three": 15877,
                    "avg_pct": 0.79,
                },
            ],
            "outflow_rows": [
                {
                    "industry": "半導體業",
                    "three_net": -22197,
                    "top_sell_name": "力積電",
                    "top_sell_three": -16943,
                }
            ],
        },
    )
    import re
    from tg_layout import _disp_w

    def _plain(s: str) -> str:
        return re.sub(r"<[^>]+>", "", s)

    plain = _plain(html)
    assert "大盤狀況" in html
    assert "已過閘買訊" in plain
    assert "紅箭確認照表" not in plain
    assert "還在零照表" not in plain
    assert "周帶量" not in plain
    assert "<code>進場仍只認已過閘買訊</code>" in html
    assert "<code>別追高</code>" in html
    assert html.split("\n", 1)[0].startswith("<b>WayneBot 海選</b>　2026/09/04")
    assert "昨收" not in html.split("\n", 1)[0]
    assert "(20260904)" not in html
    assert "加權收盤" in html
    assert "<code>46,551.12</code>" in html
    assert "<code>+0.32%</code>" in html
    assert "<code>月線上</code>" in html
    assert "那斯達克" in html
    assert "美股" in html and "<code>中性</code>" in html
    assert "大盤中性" not in html
    assert "台指期夜盤" in html
    assert "恐慌指數" in html
    assert "剛到" in html
    assert "<code>電腦</code>" in html
    assert "輪出" in html
    assert "<code>半導體</code>" in html
    assert "對應個股已標剛輪到" not in html
    assert "────────────────" in html
    assert "外資台指期" in html
    assert "買多" in plain and "8,153口" in plain
    assert "買空" in plain and "90,542口" in plain
    assert "<code>8,153口</code>" in html
    assert "<code>90,542口</code>" in html
    # 買多／買空兩字標對齊（全形空白分隔）
    assert any(ln.startswith("買多") and "8,153口" in ln for ln in plain.split("\n"))
    assert any(ln.startswith("買空") and "90,542口" in ln for ln in plain.split("\n"))
    assert "比日盤" in html
    assert "到期" not in html
    assert "領買" not in html
    assert "領賣" not in html
    assert "仁寶" not in html
    assert "力積電" not in html
    assert "+192,637張" not in html
    assert "Regime" not in html
    assert "VIX" not in _plain(html)
    assert "基差" not in html
    assert "近月" not in html
    for ln in html.split("\n"):
        assert _disp_w(_plain(ln)) <= 40, ln


def test_outlook_screenshot_one_fact_per_line_and_bold():
    """截圖那則：判斷／收盤／美股各占一行，重要數字粗體，恐慌「正常」不孤行。"""
    import re
    from tg_layout import _disp_w
    from taiwan_market import format_screen_market_outlook_html

    html = format_screen_market_outlook_html(
        ":memory:",
        "20260917",
        snap={
            "ok": True,
            "as_of": "20260917",
            "close": 46288.0,
            "chg1_pct": 0.96,
            "vs_ma20_pct": 0.2,
            "regime": "neutral",
            "falling_risk": 40,
            "futures": {"close": 46447, "date": "20260917"},
            "futures_night": {"close": 46382, "date": "20260917"},
            "futures_te": {"close": 2933, "date": "20260917"},
            "futures_te_night": {"close": 2921, "date": "20260917"},
            "tx_foreign_oi": {
                "date": "20260916",
                "oi_long": 7805,
                "oi_short": 84156,
                "oi_net": -76351,
            },
        },
        us_snap={
            "ok": True,
            "regime": "caution",
            "ixic_pct": -0.01,
            "sox_pct": 0.63,
            "vix": 15.49,
            "vix_pct": -12.54,
            "tsm_pct": 0.96,
            "tsm_chg": 3.97,
            "tsm_px": 417.72,
            "us_lead_name": "光通訊",
            "us_lead_pct": 2.19,
        },
        now=datetime(2026, 9, 17, 20, 48, tzinfo=ZoneInfo("Asia/Taipei")),
        flow_maps={
            "just_rotated": {"塑膠工業": 1},
            "just_rotated_rows": [{"industry": "塑膠工業", "three_net": 1000}],
            "inflow_rows": [{"industry": "塑膠工業", "three_net": 1000}],
            "outflow_rows": [
                {"industry": "電子零組件業"},
                {"industry": "居家生活"},
                {"industry": "綠能環保"},
            ],
        },
    )
    lines = html.split("\n")
    plain_lines = [re.sub(r"<[^>]+>", "", ln) for ln in lines]
    assert "<code>偏空</code>" in html
    assert "<code>進場仍只認已過閘買訊</code>" in html
    assert "<code>別追高</code>" in html
    assert "周帶量" not in html
    assert "加權收盤" in html and "<code>46,288.00</code>" in html
    assert "<code>+0.96%</code>　貼著月線" in html
    assert "美股" in html and "<code>偏空</code>" in html
    assert "大盤偏空" not in html
    assert any("那斯達克" in ln and "<code>-0.01%</code>" in ln for ln in lines)
    assert any("費半" in ln and "<code>+0.63%</code>" in ln for ln in lines)
    panic = [ln for ln in lines if "恐慌指數" in ln]
    assert len(panic) == 1
    assert "<code>15.49（-12.54%）</code>" in panic[0]
    assert "正常" in panic[0]
    assert not any(p.strip() == "正常" for p in plain_lines)
    assert "台積美股" in html and "<code>417.72　+0.96%（+3.97美元）</code>" in html
    assert "美股昨漲較多　<code>光通訊</code>" in html
    assert "電子鏈夜盤" not in html
    assert "族群，昨天在美股是領漲" not in html
    assert "台指期夜盤" in html and "<code>46,382</code>" in html
    assert "電子期夜盤" in html and "<code>2,921</code>" in html
    assert any("買多" in ln and "<code>7,805口</code>" in ln for ln in lines)
    assert any("買空" in ln and "<code>84,156口</code>" in ln for ln in lines)
    assert "剛到　<code>塑膠</code>" in html
    assert "<code>電子零組件</code>" in html
    for ln in lines:
        assert _disp_w(re.sub(r"<[^>]+>", "", ln)) <= 40, ln


def test_outlook_embolden_longest_phrase_first():
    from taiwan_market import _outlook_embolden

    assert _outlook_embolden("偏空觀察。進場仍只認已過閘買訊，別追高。") == (
        "<code>偏空觀察</code>。<code>進場仍只認已過閘買訊</code>，<code>別追高</code>。"
    )
    assert _outlook_embolden("台指期夜盤比日盤便宜。進場仍只認已過閘買訊，別追高。") == (
        "<code>台指期夜盤比日盤便宜</code>。<code>進場仍只認已過閘買訊</code>，<code>別追高</code>。"
    )


def test_outlook_tx_foreign_lagged_date_is_plain():
    """台指期未平倉日 ≠ 海選日時，寫「資料 年月日」，不要裸 (YYYYMMDD)。"""
    from taiwan_market import format_screen_market_outlook_html

    html = format_screen_market_outlook_html(
        ":memory:",
        "20260907",
        snap={
            "ok": True,
            "as_of": "20260907",
            "close": 46551.12,
            "chg1_pct": 0.32,
            "vs_ma20_pct": 1.2,
            "regime": "neutral",
            "falling_risk": 20,
            "tx_foreign_oi": {
                "date": "20260904",
                "oi_long": 8153,
                "oi_short": 90542,
                "oi_net": -82389,
            },
        },
        us_snap={"ok": False},
        now=datetime(2026, 9, 7, 10, 0, tzinfo=ZoneInfo("Asia/Taipei")),
    )
    assert html.split("\n", 1)[0].startswith("<b>WayneBot 海選</b>　2026/09/07")
    assert "資料　2026/09/04（五）" in html
    assert "(20260904)" not in html
    assert "(20260904)" not in html
    assert "昨收" not in html.split("\n", 1)[0]


def test_outlook_monday_morning_title_is_today_not_friday_close():
    """週一 06:30 海選標題是今天，上一根台股收盤另寫，不要看起來像上週五的舊報。"""
    from taiwan_market import format_screen_market_outlook_html

    html = format_screen_market_outlook_html(
        ":memory:",
        "20260911",
        snap={
            "ok": True,
            "as_of": "20260911",
            "close": 46184.85,
            "chg1_pct": -1.61,
            "vs_ma20_pct": -0.2,
            "regime": "neutral",
            "falling_risk": 20,
        },
        us_snap={
            "ok": True,
            "regime": "ok",
            "ixic_pct": 0.96,
            "sox_pct": 1.81,
            "vix": 15.84,
            "vix_pct": -11.21,
        },
        now=datetime(2026, 9, 14, 6, 30, tzinfo=ZoneInfo("Asia/Taipei")),
    )
    first = html.split("\n", 1)[0]
    assert first.startswith("<b>WayneBot 海選</b>　2026/09/14（一）")
    assert "2026/09/11（五）" not in first
    assert "昨收" not in first
    assert "台股上一收盤　2026/09/11（五）" in html
    assert "20260913 美股週末休市" in html
    assert "美股上一收盤 20260911" in html
    assert "加權收盤" in html


def test_outlook_just_rotated_chips_vs_electronics_drop():
    """剛輪到半導體、隔夜費半跌：判斷句講電子鏈逆風，並加一句別追。"""
    from taiwan_market import format_screen_market_outlook_html

    html = format_screen_market_outlook_html(
        ":memory:",
        "20260910",
        snap={
            "ok": True,
            "as_of": "20260910",
            "close": 26500.0,
            "chg1_pct": 0.10,
            "vs_ma20_pct": 0.4,
            "regime": "neutral",
            "falling_risk": 20,
            "tx_foreign_oi": {
                "date": "20260910",
                "oi_long": 8153,
                "oi_short": 90542,
                "oi_net": -82389,
            },
        },
        us_snap={
            "ok": True,
            "regime": "ok",
            "ixic_pct": -0.4,
            "sox_pct": -2.4,
            "tsm_pct": -2.1,
            "nvda_pct": -1.6,
            "vix": 16.3,
            "vix_pct": 6.4,
        },
        flow_maps={
            "just_rotated": {"半導體業": 1},
            "just_rotated_rows": [{"industry": "半導體業", "three_net": 50000}],
            "inflow_rows": [{"industry": "半導體業", "three_net": 50000}],
            "outflow_rows": [],
        },
    )
    assert "中性、費半弱" in html
    assert "大盤中性" not in html
    assert "指數還中性，電子鏈逆風" not in html
    assert "昨天剛輪到、隔夜費半跌" in html
    assert "今天別追電子高檔" in html
    lines = html.split("\n")
    assert any("買多" in ln and "<code>8,153口</code>" in ln for ln in lines)
    assert any("買空" in ln and "<code>90,542口</code>" in ln for ln in lines)
    assert any("跳升" in ln for ln in lines)
    assert "美股" in html and "<code>中性、費半弱</code>" in html


def test_outlook_keeps_tsm_cash_and_us_lead_group():
    import re
    from tg_layout import _disp_w
    from taiwan_market import format_screen_market_outlook_html

    html = format_screen_market_outlook_html(
        ":memory:",
        "20260916",
        snap={
            "ok": True,
            "as_of": "20260916",
            "close": 45848.9,
            "chg1_pct": 0.74,
            "vs_ma20_pct": -0.5,
            "regime": "neutral",
            "falling_risk": 20,
        },
        us_snap={
            "ok": True,
            "regime": "ok",
            "ixic_pct": 0.21,
            "sox_pct": 0.63,
            "vix": 15.2,
            "tsm_pct": 0.96,
            "tsm_chg": 3.97,
            "tsm_px": 417.72,
            "us_lead_name": "光通訊",
            "us_lead_pct": 2.19,
        },
        now=datetime(2026, 9, 17, 6, 30, tzinfo=ZoneInfo("Asia/Taipei")),
    )
    assert "台積美股" in html
    assert "417.72" in html
    assert "+0.96%" in html
    assert "+3.97美元" in html
    assert "美股昨漲較多　<code>光通訊</code>" in html
    assert "電子鏈夜盤" not in html
    assert "1.23%" not in html
    for ln in html.split("\n"):
        plain = re.sub(r"<[^>]+>", "", ln)
        assert _disp_w(plain) <= 40, plain


def test_parse_taifex_tx_inst_oi_rows_picks_foreign():
    from taiwan_market import _parse_taifex_tx_inst_oi_rows

    rows = [
        {
            "Date": "20260904",
            "ContractCode": "臺股期貨",
            "Item": "外資及陸資",
            "OpenInterest(Long)": "8153",
            "OpenInterest(Short)": "90542",
            "OpenInterest(Net)": "-82389",
        },
        {
            "Date": "20260904",
            "ContractCode": "小型臺指期貨",
            "Item": "外資及陸資",
            "OpenInterest(Long)": "99",
            "OpenInterest(Short)": "1",
            "OpenInterest(Net)": "98",
        },
    ]
    parsed = _parse_taifex_tx_inst_oi_rows(rows)
    assert len(parsed) == 1
    assert parsed[0]["oi_long"] == 8153
    assert parsed[0]["oi_short"] == 90542


@patch("taiwan_market._fetch_taifex_inst_fut_rows")
def test_sync_futures_inst_oi_writes_foreign(mock_fetch, tmp_path):
    from taiwan_market import load_futures_tx_foreign_oi, sync_futures_inst_oi

    mock_fetch.return_value = [
        {
            "Date": "20260904",
            "ContractCode": "臺股期貨",
            "Item": "外資及陸資",
            "OpenInterest(Long)": "8153",
            "OpenInterest(Short)": "90542",
            "OpenInterest(Net)": "-82389",
        },
        {
            "Date": "20260904",
            "ContractCode": "臺股期貨",
            "Item": "投信",
            "OpenInterest(Long)": "79274",
            "OpenInterest(Short)": "3100",
            "OpenInterest(Net)": "76174",
        },
    ]
    db = str(tmp_path / "foi.db")
    r = sync_futures_inst_oi(db)
    assert r["ok"]
    assert r["rows"] == 2
    row = load_futures_tx_foreign_oi(db, "20260904")
    assert row and row["oi_long"] == 8153 and row["oi_short"] == 90542


def _page_value_after_label(html_ln: str, width: int = 8) -> str:
    from tg_layout import _disp_w, _html_plain

    plain = _html_plain(html_ln)
    i = 0
    used = 0
    while i < len(plain) and used < width:
        used += 2 if ord(plain[i]) > 127 else 1
        i += 1
    rest = plain[i:]
    if rest.startswith("　"):
        rest = rest[1:]
    elif rest.startswith(" "):
        rest = rest[1:]
    return rest


def test_page_kv_html_label_aligns_with_plain():
    from stock_links import html_named
    from taiwan_market import _page_kv

    wai = _page_kv(html_named("外資"), "+1,000張")
    tot = _page_kv("合計", "+1,150張")
    assert _page_value_after_label(wai) == "+1,000張"
    assert _page_value_after_label(tot) == "+1,150張"


def test_market_page_index_points_chips_us_align(tmp_path):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from taiwan_market import format_taiwan_market_page_html
    from tests.test_market_menu_e2e import _seed_market_db
    from tg_layout import _html_plain
    from us_overnight import save_us_overnight

    db = str(tmp_path / "pts.db")
    as_of = _seed_market_db(db)
    save_us_overnight(
        db,
        as_of,
        {
            "ok": True,
            "regime": "ok",
            "us_session": as_of,
            "us_phase": "overnight",
            "vix": 14.0,
            "dji_pct": 0.10,
            "dji_chg": 40.0,
            "spx_pct": 0.05,
            "spx_chg": 3.0,
            "ixic_pct": -0.12,
            "ixic_chg": -20.0,
            "sox_pct": 0.02,
            "sox_chg": 1.0,
        },
    )
    html = format_taiwan_market_page_html(
        db,
        as_of,
        snap={
            "ok": True,
            "as_of": as_of,
            "close": 48024.60,
            "prev_close": 48157.29,
            "chg1_pct": round((48024.60 - 48157.29) / 48157.29 * 100.0, 2),
            "open": 48100.0,
            "high": 48180.0,
            "low": 47950.0,
            "chips_foreign": 1000,
            "chips_trust": 200,
            "chips_dealer": -50,
            "chips_net": 1150,
            "regime": "neutral",
            "regime_label": "盤整",
            "falling_risk": 20,
            "sample_n": 0,
        },
        now=datetime(2026, 8, 20, 16, 0, tzinfo=ZoneInfo("Asia/Taipei")),
    )
    assert "-132.69" in html
    plains = [_html_plain(ln) for ln in html.split("\n")]
    pts = next(ln for ln in plains if ln.startswith("點數"))
    assert "-132.69" in pts
    wai = next(ln for ln in html.split("\n") if "外資" in _html_plain(ln) and "張" in ln)
    tot = next(ln for ln in html.split("\n") if _html_plain(ln).startswith("合計"))
    assert _page_value_after_label(wai).startswith("+1,000")
    assert _page_value_after_label(tot).startswith("+1,150")
    judge = next(ln for ln in html.split("\n") if _html_plain(ln).startswith("判斷"))
    nasdaq = next(ln for ln in html.split("\n") if "那斯達克" in _html_plain(ln) or "那指" in _html_plain(ln))
    assert _page_value_after_label(judge).startswith("中")
    assert _page_value_after_label(nasdaq)[0] in "+-"
    # 四大指數％＋點數（有官方 chg 才併陳）
    dji = next(ln for ln in html.split("\n") if "道瓊" in _html_plain(ln))
    spx = next(ln for ln in html.split("\n") if "標普" in _html_plain(ln))
    sox = next(ln for ln in html.split("\n") if "費半" in _html_plain(ln))
    assert "+0.10%（+40.00點）" in _html_plain(dji)
    assert "+0.05%（+3.00點）" in _html_plain(spx)
    assert "-0.12%（-20.00點）" in _html_plain(nasdaq)
    # 費半改走夜盤對照一句（現金收％＋美股時區來源；點數併在道瓊／標普／那指列）
    sox_plain = _html_plain(sox)
    assert "夜盤對照" in sox_plain
    assert "費半+0.02%" in sox_plain
    assert "美股時區" in sox_plain


def _extract_us_cash_moves(text: str) -> dict:
    """從話筒字串抽出收盤四大％＋點；略過那指期／標指期／道指期／費半盤後。"""
    import re

    out = {}
    skip = ("那指期", "標指期", "道指期", "那斯達克期貨", "標普期貨", "道瓊期貨", "費半盤後", "費半後")
    for name in ("道瓊", "標普", "那斯達克", "費半"):
        for ln in str(text or "").splitlines():
            if name not in ln or "%" not in ln:
                continue
            if any(s in ln for s in skip):
                continue
            # 費半列不要誤吃「費半盤後」
            if name == "費半" and "盤後" in ln:
                continue
            m = re.search(r"([+-]\d+\.\d+%（[+-]?[\d.]+點）|[+-]\d+\.\d+%)", ln)
            if m:
                out[name] = m.group(1)
                break
    return out


def test_us_cash_close_identical_screen_market_and_helper(tmp_path):
    """硬鎖：同一 payload → cash_index_moves＝_us_cash_close_lines＝海選字串＝大盤字串。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from taiwan_market import (
        _format_overnight_watch_lines,
        _us_cash_close_lines,
        _us_quote_rows,
        ensure_index_daily_table,
        format_screen_market_outlook_html,
    )
    from tg_layout import _html_plain
    from us_overnight import _CASH_ITEMS, _FUTURES_ITEMS, cash_index_moves, save_us_overnight

    us = {
        "ok": True,
        "regime": "caution",
        "us_session": "20260926",
        "us_phase": "overnight",
        "vix": 16.3,
        "dji_pct": -0.67,
        "dji_chg": -347.11,
        "spx_pct": -0.77,
        "spx_chg": -59.72,
        "ixic_pct": -0.92,
        "ixic_chg": -248.34,
        "sox_pct": -1.61,
        "sox_chg": -203.69,
        # 期貨故意給極端值：不准寫進收盤指數列
        "nq_f_pct": -9.99,
        "nq_f_chg": -9999.0,
        "es_f_pct": -9.99,
        "es_f_chg": -9999.0,
        "ym_f_pct": -9.99,
        "ym_f_chg": -9999.0,
    }
    expected = {
        "道瓊": "-0.67%（-347.11點）",
        "標普": "-0.77%（-59.72點）",
        "那斯達克": "-0.92%（-248.34點）",
        "費半": "-1.61%（-203.69點）",
    }
    helper = dict(cash_index_moves(us))
    assert helper == expected
    assert [n for n, _ in cash_index_moves(us)] == ["道瓊", "標普", "那斯達克", "費半"]

    page_lines = "\n".join(_html_plain(x) for x in _us_cash_close_lines(us, style="page"))
    outlook_lines = "\n".join(_html_plain(x) for x in _us_cash_close_lines(us, style="outlook"))
    assert _extract_us_cash_moves(page_lines) == expected
    assert _extract_us_cash_moves(outlook_lines) == expected

    # _us_quote_rows 誤傳 _CASH_ITEMS 必須空（收盤只走 _us_cash_close_lines）
    assert _us_quote_rows(us, _CASH_ITEMS) == []
    fut_rows = "\n".join(_html_plain(x) for x in _us_quote_rows(us, _FUTURES_ITEMS))
    assert "-9.99%" in fut_rows
    assert _extract_us_cash_moves(fut_rows) == {}  # 期貨列不准當收盤四大

    db = str(tmp_path / "us_four_lock.db")
    ensure_index_daily_table(db)
    save_us_overnight(db, "20260929", us)
    now = datetime(2026, 9, 29, 8, 20, tzinfo=ZoneInfo("Asia/Taipei"))
    page = "\n".join(
        _html_plain(x) for x in _format_overnight_watch_lines(db, "20260929", {}, now=now)
    )
    screen = _html_plain(
        format_screen_market_outlook_html(
            db,
            "20260929",
            snap={
                "ok": True,
                "as_of": "20260929",
                "close": 48000.0,
                "chg1_pct": 0.1,
                "vs_ma20_pct": 1.0,
                "regime": "neutral",
                "falling_risk": 20,
            },
            us_snap=us,
            now=now,
        )
    )
    pm, sm = _extract_us_cash_moves(page), _extract_us_cash_moves(screen)
    assert pm == expected
    assert sm == expected
    assert pm == sm == helper
    # 大盤可有期貨欄，但收盤四檔仍是 expected，不是 -9.99
    assert "那指期" in page or "那斯達克期貨" in page
    assert "-9.99%" not in "\n".join(
        ln for ln in page.splitlines() if any(n in ln for n in expected)
    )


def test_screen_outlook_four_us_indices_pct_and_points():
    """海選美股一律四大指數：道瓊／標普／那斯達克／費半；％＋點數；缺 chg 不硬填。"""
    import re
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from taiwan_market import format_screen_market_outlook_html
    from tg_layout import _disp_w

    html = format_screen_market_outlook_html(
        ":memory:",
        "20260917",
        snap={
            "ok": True,
            "as_of": "20260917",
            "close": 46288.0,
            "chg1_pct": 0.96,
            "vs_ma20_pct": 0.2,
            "regime": "neutral",
            "falling_risk": 40,
        },
        us_snap={
            "ok": True,
            "regime": "caution",
            "us_session": "20260916",
            "dji_pct": -0.79,
            "dji_chg": -419.11,
            "spx_pct": -0.51,
            "spx_chg": -33.95,
            "ixic_pct": -1.03,
            "ixic_chg": -271.09,
            "sox_pct": -1.42,
            "sox_chg": -72.35,
            "vix": 16.3,
        },
        now=datetime(2026, 9, 17, 10, 0, tzinfo=ZoneInfo("Asia/Taipei")),
    )
    plain = re.sub(r"<[^>]+>", "", html)
    assert "道瓊" in plain and "-0.79%（-419.11點）" in plain
    assert "標普" in plain and "-0.51%（-33.95點）" in plain
    assert "那斯達克" in plain and "-1.03%（-271.09點）" in plain
    assert "費半" in plain and "-1.42%（-72.35點）" in plain
    # 順序：道瓊 → 標普 → 那斯達克 → 費半
    assert plain.index("道瓊") < plain.index("標普") < plain.index("那斯達克") < plain.index("費半")
    for ln in html.split("\n"):
        assert _disp_w(re.sub(r"<[^>]+>", "", ln)) <= 40, ln

    # 缺官方點數：只顯示％，不准空白點數欄
    no_pts = format_screen_market_outlook_html(
        ":memory:",
        "20260917",
        snap={
            "ok": True,
            "as_of": "20260917",
            "close": 46288.0,
            "chg1_pct": 0.1,
            "vs_ma20_pct": 0.2,
            "regime": "neutral",
            "falling_risk": 20,
        },
        us_snap={
            "ok": True,
            "regime": "ok",
            "dji_pct": 0.10,
            "spx_pct": 0.05,
            "ixic_pct": 0.20,
            "sox_pct": 0.30,
            "vix": 14.0,
        },
        now=datetime(2026, 9, 17, 10, 0, tzinfo=ZoneInfo("Asia/Taipei")),
    )
    plain2 = re.sub(r"<[^>]+>", "", no_pts)
    assert "道瓊" in plain2 and "+0.10%" in plain2
    assert "標普" in plain2 and "+0.05%" in plain2
    assert "那斯達克" in plain2 and "+0.20%" in plain2
    assert "費半" in plain2 and "+0.30%" in plain2
    assert "點）" not in plain2
    assert "（—" not in plain2


def test_parse_tpex_trading_index_payload_otc_bars():
    from taiwan_market import _parse_tpex_trading_index_payload

    rows = _parse_tpex_trading_index_payload(
        {
            "tables": [
                {
                    "data": [
                        ["114/12/22", "80,000", "0", "0", "251.23", "+1.12"],
                    ]
                }
            ]
        }
    )
    assert rows == [
        {"date": "20251222", "close": 251.23, "volume": 80000.0, "pct_change": 1.12}
    ]


def test_sync_otc_index_daily_upserts_and_recomputes_ma(monkeypatch, tmp_path):
    import sqlite3

    from taiwan_market import ensure_index_daily_table, sync_otc_index_daily

    db = str(tmp_path / "otc.db")
    ensure_index_daily_table(db)
    bars = [
        {"date": f"202512{d:02d}", "close": 100.0 + d, "volume": 1.0, "pct_change": 0.1}
        for d in range(1, 7)
    ]
    monkeypatch.setattr("taiwan_market._fetch_otc_index_bars", lambda: bars)
    out = sync_otc_index_daily(db)
    assert out["ok"] is True
    assert out["symbol"] == "OTC"
    assert out["rows"] == 6
    conn = sqlite3.connect(db)
    n, ma20, close = conn.execute(
        "SELECT COUNT(*), ma20, close FROM index_daily WHERE symbol='OTC' AND date='20251206'"
    ).fetchone()
    conn.close()
    assert n == 1
    assert close == 106.0
    assert ma20 == pytest.approx(sum(100.0 + d for d in range(1, 7)) / 6.0)
    assert ma20 > 0


def test_sync_index_daily_wires_otc_and_us_overlay_outside_pytest():
    import inspect

    from taiwan_market import sync_index_daily

    src = inspect.getsource(sync_index_daily)
    assert "sync_otc_index_daily" in src
    assert "overlay_us_after_cash_close" in src
    assert "PYTEST_CURRENT_TEST" in src
    assert "recompute_index_moving_averages" in src
