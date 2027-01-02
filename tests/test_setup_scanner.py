# -*- coding: utf-8 -*-
"""四類型態掃描：排除、分流、分數、價位、排序、反未來函數。合成庫，不讀正式庫。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd

from setup_scanner import (
    EXHAUST_NOTE,
    bear_conflict_reason,
    chip_points,
    classify_setup,
    heatmap_points,
    mtf_points,
    order_bull_levels,
    rank_candidates,
    scan_setup_candidates,
    volume_points,
    write_scanner_snapshot,
)
from wave_price_basis import round_tw_tick


def _bars(closes, *, volume=800.0, wick=0.2, start="20260101"):
    rows = []
    day = int(start)
    for i, close in enumerate(closes):
        rows.append({
            "date": str(day + i),
            "open": close - 0.05,
            "high": close + wick,
            "low": close - wick,
            "close": close,
            "volume": volume,
            "foreign_net": 10,
            "trust_net": 4,
            "dealer_net": 1,
        })
    return pd.DataFrame(rows)


def _db(path, stocks):
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE stock_universe (
            stock_id TEXT, stock_name TEXT, market_type TEXT, industry TEXT,
            asset_type TEXT, is_active INTEGER
        );
        CREATE TABLE daily_quotes (
            date TEXT, stock_id TEXT, open REAL, high REAL, low REAL, close REAL,
            volume REAL, foreign_net REAL, trust_net REAL, dealer_net REAL
        );
        CREATE TABLE emerging_quotes (
            date TEXT, stock_id TEXT, open REAL, high REAL, low REAL, close REAL,
            volume REAL, foreign_net REAL, trust_net REAL, dealer_net REAL
        );
        CREATE TABLE disposition_notices (stock_id TEXT, start_ymd TEXT, end_ymd TEXT);
        CREATE TABLE ex_rights (
            stock_id TEXT, ex_date TEXT, kind TEXT, close_before REAL,
            ref_price REAL, factor REAL, source TEXT
        );
        CREATE TABLE daily_sector_flow (date TEXT, industry TEXT, three_net REAL);
        CREATE TABLE index_daily (symbol TEXT, date TEXT, close REAL, ma20 REAL);
        CREATE TABLE minute_bars (stock_id TEXT, interval TEXT, ts TEXT, c REAL);
        """
    )
    for stock in stocks:
        con.execute(
            "INSERT INTO stock_universe VALUES (?,?,?,?,?,?)",
            (stock["id"], stock["name"], stock["market"], stock["sector"], "STOCK", 1),
        )
        frame = stock["frame"]
        table = "emerging_quotes" if stock["market"] == "EM" else "daily_quotes"
        for rec in frame.itertuples():
            con.execute(
                f"INSERT INTO {table} VALUES (?,?,?,?,?,?,?,?,?,?)",
                (rec.date, stock["id"], rec.open, rec.high, rec.low, rec.close, rec.volume,
                 rec.foreign_net, rec.trust_net, rec.dealer_net),
            )
    con.execute("INSERT INTO index_daily VALUES ('TWII','20260170', 20000, 19000)")
    con.commit()
    con.close()


def _trend(n=70, start=100.0, step=0.4):
    return [start + i * step for i in range(n)]


def _valid_verdict(monkeypatch):
    """合成日期無法跑真引擎，這裡給一份正常的多方主判。"""
    class _Wave:
        single_verdict = {"primary_code": "IMPULSE_BULL", "direction": "bull", "match_status": "open"}

    monkeypatch.setattr("elliott_wave_engine.analyze_wave_structure", lambda *a, **k: _Wave())
    monkeypatch.setattr("headless_core.attach_headless", lambda *a, **k: None)


def test_gate0_excludes_bad_mapping_liquidity_disposition_and_thin(tmp_path):
    db = tmp_path / "scan.db"
    good = _bars(_trend(), volume=900)
    thin = _bars(_trend(), volume=120)
    frozen = _bars(_trend(start=20), volume=8)
    locked = _bars(_trend(), volume=900)
    locked.loc[locked.index[-2], ["open", "high", "low", "close"]] = [140, 154, 140, 154]
    locked.loc[locked.index[-1], ["open", "high", "low", "close"]] = [154, 169.4, 154, 169.4]
    _db(db, [
        {"id": "2330", "name": "台積電", "market": "TW", "sector": "半導體業", "frame": good},
        {"id": "1101", "name": "", "market": "TW", "sector": "水泥工業", "frame": good},
        {"id": "6488", "name": "環球晶", "market": "EM", "sector": "半導體業", "frame": frozen},
        {"id": "8046", "name": "南電", "market": "TW", "sector": "電子零組件業", "frame": good},
        {"id": "2317", "name": "鴻海", "market": "TW", "sector": "其他電子業", "frame": thin},
        {"id": "2454", "name": "聯發科", "market": "TW", "sector": "半導體業", "frame": locked},
        {"id": "2303", "name": "聯電", "market": "TW", "sector": "半導體業", "frame": good},
    ])
    con = sqlite3.connect(db)
    con.execute("INSERT INTO disposition_notices VALUES ('8046','20260160','20260180')")
    con.execute("INSERT INTO ex_rights VALUES ('2303','20260165','分割',100,50,0.5,'official')")
    con.commit()
    con.close()
    result = scan_setup_candidates(str(db), as_of_date="20260170", limit=10, per_setup_limit=4)
    symbols = {row["symbol"] for row in result["candidates"]}
    assert "1101" not in symbols
    assert "6488" not in symbols
    assert "8046" not in symbols
    assert "2317" not in symbols
    assert "2454" not in symbols
    assert "2303" not in symbols
    assert result["excluded"]["mapping_unverified"] >= 2
    assert result["excluded"]["LIQUIDITY_FROZEN"] >= 1
    assert result["excluded"]["DISPOSITION_RANGE"] >= 1
    assert result["excluded"]["thin"] >= 1
    assert result["excluded"]["limit_lock"] >= 1
    assert any(row["symbol"] == "8046" for row in result["disposition_watchlist"])


def test_wave4_exhaust_split_stays_out_of_main_list():
    closes = []
    px = 50.0
    for _ in range(70):
        px *= 1.012
        closes.append(px)
    frame = _bars(closes, volume=800, wick=0.3)
    last = closes[-1]
    frame.loc[frame.index[-1], ["open", "high", "low", "close", "volume"]] = [
        last * 0.99, last * 1.08, last * 0.985, last, 4000,
    ]
    setup = classify_setup(frame)
    assert setup["setup_type"] == "WAVE_4_TO_5"
    assert setup["sub_tag"] == "W4_TO_5_EXHAUST_WARN"
    rise = _trend(step=0.6)
    pulled = rise[:-6] + [rise[-1] * (1 - 0.01 * i) for i in range(1, 7)]
    extend = classify_setup(_bars(pulled, wick=0.4))
    assert extend["setup_type"] == "WAVE_4_TO_5"
    assert extend["sub_tag"] == "W4_TO_5_EXTEND"
    assert EXHAUST_NOTE == "末段耗盡警戒，勿追高"


def test_missing_60m_scores_zero_and_marks_unavailable():
    missing = mtf_points(True, None)
    assert missing["points"] == 0
    assert missing["mtf_unavailable"] is True
    conflict = mtf_points(True, [{"c": 10}, {"c": 9}])
    assert conflict["points"] == 0
    assert conflict["warning"] == "conf60_conflict"
    agree = mtf_points(True, [{"c": 10}, {"c": 11}])
    assert agree["points"] == 10


def test_high_climax_upper_wick_zeros_volume_confirm():
    closes = [100 + i * 0.3 for i in range(30)]
    frame = _bars(closes, volume=500, wick=0.15)
    frame["high"] = frame["close"]
    frame["open"] = frame["close"] - 0.1
    frame["low"] = frame["close"] - 0.3
    frame.loc[frame.index[-1], "volume"] = 1200
    normal = volume_points(frame, vol_reliable=True)
    assert "量能確認" in normal["factors"]
    frame.loc[frame.index[-1], ["open", "high", "low", "close", "volume"]] = [
        float(frame["close"].iloc[-2]) + 0.2,
        float(frame["close"].iloc[-2]) + 4.0,
        float(frame["close"].iloc[-2]),
        float(frame["close"].iloc[-2]) + 0.3,
        2000,
    ]
    wicked = volume_points(frame, vol_reliable=True)
    assert wicked["confirm_zeroed"] is True
    assert "量能確認" not in wicked["factors"]
    assert volume_points(frame, vol_reliable=False)["points"] == 0


def test_stale_heatmap_scores_zero():
    fresh = heatmap_points(sector_rank=1, sector_n=20, inflow_today=30, overnight_sign=False, stale=False)
    assert fresh["points"] == 20
    stale = heatmap_points(sector_rank=1, sector_n=20, inflow_today=30, overnight_sign=False, stale=True)
    assert stale["points"] == 0
    assert stale["heatmap_stale"] is True


def test_bull_levels_and_ticks():
    defense, invalidation = order_bull_levels(90.0, 95.0)
    assert invalidation <= defense
    assert round_tw_tick(23.02) == 23.0
    assert round_tw_tick(51.24) == 51.2
    assert round_tw_tick(9.994) == 9.99


def test_rank_and_per_setup_limit():
    rows = []
    for i, setup in enumerate(["BREAKOUT_READY"] * 6 + ["BOTTOM_REBOUND"] * 3):
        rows.append({
            "setup_type": setup,
            "match_score": 80 - i,
            "entry_ref_px": 100,
            "confirm_px": 100 + i,
            "_avg_vol20": 1000 - i,
        })
    picked = rank_candidates(rows, limit=10, per_setup_limit=4)
    assert len(picked) == 7
    assert sum(1 for row in picked if row["setup_type"] == "BREAKOUT_READY") == 4
    tied = [
        {"setup_type": "WAVE_2_TO_3", "match_score": 70, "entry_ref_px": 100, "confirm_px": 108, "_avg_vol20": 400},
        {"setup_type": "BOTTOM_REBOUND", "match_score": 70, "entry_ref_px": 100, "confirm_px": 101, "_avg_vol20": 300},
    ]
    ordered = rank_candidates(tied, limit=2, per_setup_limit=4)
    assert ordered[0]["setup_type"] == "BOTTOM_REBOUND"


def test_scan_ignores_bars_and_events_after_as_of(tmp_path, monkeypatch):
    _valid_verdict(monkeypatch)
    db = tmp_path / "pit.db"
    frame = _bars(_trend(), volume=900)
    _db(db, [{"id": "2330", "name": "台積電", "market": "TW", "sector": "半導體業", "frame": frame}])
    first = scan_setup_candidates(str(db), as_of_date="20260170")
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO daily_quotes VALUES ('20260171','2330', 1, 9999, 1, 9999, 9000, 0, 0, 0)"
    )
    con.execute("INSERT INTO ex_rights VALUES ('2330','20260171','減資',100,50,0.5,'official')")
    con.execute("INSERT INTO minute_bars VALUES ('2330','60','202601711000', 1)")
    con.execute("INSERT INTO daily_sector_flow VALUES ('20260171','半導體業', 99999)")
    con.execute("INSERT INTO index_daily VALUES ('TWII','20260171', 1, 100)")
    con.commit()
    con.close()
    second = scan_setup_candidates(str(db), as_of_date="20260170")
    assert first["candidates"] == second["candidates"]
    assert first["as_of_date"] == "20260170"
    assert all(row["as_of_date"] == "20260170" for row in second["candidates"])


def test_snapshot_is_idempotent(tmp_path):
    path = tmp_path / "scanner_snapshots.jsonl"
    row = {
        "as_of_date": "20261217",
        "symbol": "2330",
        "setup_type": "BREAKOUT_READY",
        "sub_tag": None,
        "match_score": 40,
        "defense_px": 100.0,
        "invalidation_px": 95.0,
        "confirm_px": 110.0,
    }
    write_scanner_snapshot([row], str(path))
    write_scanner_snapshot([row], str(path))
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 1
    assert '"written_before_peek": true' in lines[0]


def test_chip_headwind_and_required_fields(tmp_path, monkeypatch):
    _valid_verdict(monkeypatch)
    chips = chip_points([1, 1, 1, -1, 2], "bear")
    assert chips["headwind_warning"] is True
    assert chips["points"] == 15
    db = tmp_path / "fields.db"
    _db(db, [{"id": "2330", "name": "台積電", "market": "TW", "sector": "半導體業", "frame": _bars(_trend(), volume=900)}])
    result = scan_setup_candidates(str(db), as_of_date="20260170")
    assert result["candidates"]
    row = result["candidates"][0]
    for key in (
        "symbol", "name", "market", "sector", "as_of_date", "setup_type", "sub_tag",
        "match_score", "score_breakdown", "matched_factors", "entry_ref_px", "defense_px",
        "invalidation_px", "confirm_px", "next_stage", "trigger_mode", "in_fill_window",
        "dual_basis_note", "heatmap_as_of", "heatmap_stale", "heatmap_rank", "chip_summary",
        "vol_reliable", "mtf_unavailable", "headwind_warning", "risk_note",
    ):
        assert key in row
    assert row["invalidation_px"] <= row["defense_px"]
    assert row["mtf_unavailable"] is True
    assert row["score_breakdown"]["structure_score"] == 25
    assert "勝率" not in str(row)
    assert "probability" not in str(row).lower()


def test_bear_verdict_cannot_enter_bull_board(tmp_path, monkeypatch):
    db = tmp_path / "bear.db"
    _db(db, [{"id": "2330", "name": "台積電", "market": "TW", "sector": "半導體業", "frame": _bars(_trend(), volume=900)}])

    class _Wave:
        single_verdict = {
            "primary_code": "V_TOP",
            "direction": "bear",
            "match_status": "confirmed",
            "launch_allowed": True,
            "defense_px": 90.0,
            "invalidation_px": 95.0,
        }

    monkeypatch.setattr("elliott_wave_engine.analyze_wave_structure", lambda *a, **k: _Wave())
    monkeypatch.setattr("headless_core.attach_headless", lambda *a, **k: None)
    monkeypatch.setattr(
        "chart_payload_v2.build_chart_payload_v2",
        lambda *a, **k: {
            "verdict": {"primary_code": "V_TOP", "direction": "bear", "match_status": "confirmed", "launch_allowed": True},
            "levels": {
                "entry_ref_px": 127.6,
                "defense_px": 90.0,
                "invalidation_px": 95.0,
                "confirm_px": 80.0,
                "next_stage": "確認向下破底",
                "trigger_mode": "close_confirmed",
            },
        },
    )
    result = scan_setup_candidates(str(db), as_of_date="20260170")
    assert result["candidates"] == []
    assert result["excluded"]["single_verdict_bear_conflict"] >= 1
    hit = result["bear_conflict_watchlist"][0]
    assert hit["symbol"] == "2330"
    assert hit["setup_type"] in ("WAVE_2_TO_3", "WAVE_4_TO_5", "BREAKOUT_READY", "BOTTOM_REBOUND")
    assert hit["reason"] == "single_verdict_bear_conflict: V_TOP"
    assert bear_conflict_reason({"primary_code": "HS_TOP", "direction": "bear"}) == "single_verdict_bear_conflict: HS_TOP"
    assert bear_conflict_reason({"primary_code": "IMPULSE_BULL", "direction": "bull"}) is None
    assert bear_conflict_reason({"primary_code": "APPROACHING_UP_BREAKDOWN", "direction": None}) == "single_verdict_downside_conflict: APPROACHING_UP_BREAKDOWN"
    source = Path("setup_scanner.py").read_text(encoding="utf-8")
    assert "確認價仍留 setup" not in source
    assert 'keys = ("entry_ref_px", "defense_px", "invalidation_px")' not in source


def test_hs_top_bear_payload_cannot_keep_bull_confirm(tmp_path, monkeypatch):
    db = tmp_path / "hs.db"
    _db(db, [{"id": "2454", "name": "聯發科", "market": "TW", "sector": "半導體業", "frame": _bars(_trend(), volume=900)}])

    class _Wave:
        single_verdict = {
            "primary_code": "IMPULSE_BULL",
            "direction": "bull",
            "match_status": "open",
            "launch_allowed": False,
            "defense_px": 120.0,
            "invalidation_px": 118.0,
        }

    monkeypatch.setattr("elliott_wave_engine.analyze_wave_structure", lambda *a, **k: _Wave())
    monkeypatch.setattr("headless_core.attach_headless", lambda *a, **k: None)
    monkeypatch.setattr(
        "chart_payload_v2.build_chart_payload_v2",
        lambda *a, **k: {
            "verdict": {"primary_code": "HS_TOP", "direction": "bear", "match_status": "confirmed", "launch_allowed": True},
            "levels": {
                "entry_ref_px": 127.6,
                "defense_px": 140.0,
                "invalidation_px": 145.0,
                "confirm_px": 110.0,
                "next_stage": "確認向下破底",
                "trigger_mode": "close_confirmed",
            },
        },
    )
    result = scan_setup_candidates(str(db), as_of_date="20260170")
    assert result["candidates"] == []
    hit = result["bear_conflict_watchlist"][0]
    assert hit["symbol"] == "2454"
    assert hit["reason"] == "single_verdict_bear_conflict: HS_TOP"
    assert hit["direction"] == "bear"


def test_approaching_down_breakdown_stays_off_bull_board(tmp_path, monkeypatch):
    db = tmp_path / "down.db"
    _db(db, [{"id": "1301", "name": "台塑", "market": "TW", "sector": "塑膠工業", "frame": _bars(_trend(), volume=900)}])

    class _Wave:
        single_verdict = {
            "primary_code": "APPROACHING_UP_BREAKDOWN",
            "direction": None,
            "match_status": "open",
            "launch_allowed": False,
            "defense_px": 120.0,
            "invalidation_px": 118.0,
        }

    monkeypatch.setattr("elliott_wave_engine.analyze_wave_structure", lambda *a, **k: _Wave())
    monkeypatch.setattr("headless_core.attach_headless", lambda *a, **k: None)
    result = scan_setup_candidates(str(db), as_of_date="20260170")
    assert result["candidates"] == []
    hit = result["bear_conflict_watchlist"][0]
    assert hit["symbol"] == "1301"
    assert hit["reason"] == "single_verdict_downside_conflict: APPROACHING_UP_BREAKDOWN"


def test_bull_board_levels_match_chart_payload(tmp_path, monkeypatch):
    db = tmp_path / "bull.db"
    _db(db, [{"id": "2330", "name": "台積電", "market": "TW", "sector": "半導體業", "frame": _bars(_trend(), volume=900)}])

    class _Wave:
        single_verdict = {
            "primary_code": "IMPULSE_BULL",
            "direction": "bull",
            "match_status": "open",
            "launch_allowed": False,
            "defense_px": 120.0,
            "invalidation_px": 118.0,
        }

    payload = {
        "verdict": {
            "primary_code": "IMPULSE_BULL",
            "direction": "bull",
            "match_status": "open",
            "launch_allowed": False,
        },
        "levels": {
            "entry_ref_px": 127.6,
            "defense_px": 121.5,
            "invalidation_px": 119.0,
            "confirm_px": 130.0,
            "next_stage": "確認向上突破",
            "trigger_mode": "intraday_alert",
        },
    }
    monkeypatch.setattr("elliott_wave_engine.analyze_wave_structure", lambda *a, **k: _Wave())
    monkeypatch.setattr("headless_core.attach_headless", lambda *a, **k: None)
    monkeypatch.setattr("chart_payload_v2.build_chart_payload_v2", lambda *a, **k: payload)
    result = scan_setup_candidates(str(db), as_of_date="20260170")
    assert result["candidates"]
    row = result["candidates"][0]
    levels = payload["levels"]
    verdict = payload["verdict"]
    assert row["direction"] == verdict["direction"] == "bull"
    assert row["primary_code"] == verdict["primary_code"]
    assert row["match_status"] == verdict["match_status"]
    assert row["launch_allowed"] is False
    for key in ("entry_ref_px", "defense_px", "invalidation_px", "confirm_px", "next_stage", "trigger_mode"):
        assert row[key] == levels[key]
    assert row["invalidation_px"] <= row["defense_px"]
    assert result["bear_conflict_watchlist"] == []
