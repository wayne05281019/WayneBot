# -*- coding: utf-8 -*-
"""PR 6D-3E：盤後主圖不打外網補分K；產業脈絡只讀表、不現場重算。tmp_path；零寫正式庫。"""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import sector_flow_ledger as sfl
import terminal_v2_api as tv2
from test_pr_f1_trades_position_sizer import FLOW9

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
TAIPEI = timezone(timedelta(hours=8))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.exists() else None


@pytest.fixture(autouse=True)
def _reset():
    tv2.PAYLOAD_CACHE.clear()
    tv2.MINUTE_MEM.clear()
    sfl.clear_heatmap_cache()
    yield
    tv2.PAYLOAD_CACHE.clear()
    tv2.MINUTE_MEM.clear()
    sfl.clear_heatmap_cache()


def _sparse_payload():
    bar = {
        "trade_date": "20261230",
        "timestamp": "20261230",
        "ohlc_raw": {"o": 100, "h": 102, "l": 99, "c": 101},
        "ohlc_adj": {"o": 100, "h": 102, "l": 99, "c": 101},
        "volume": 1000.0,
        "vol_reliable": True,
        "vr5": 1.0,
        "naked_k_tag": "",
        "event_flags": [],
    }
    return {
        "meta": {
            "symbol": "3596",
            "name": "智易",
            "market": "twse",
            "as_of_date": "20261230",
            "latest_daily_date": "20261230",
            "intraday_availability": {
                "60m": "missing",
                "30m": "missing",
                "15m": "missing",
                "intraday_vol_reliable": False,
            },
            "market_regime_context": {},
        },
        "verdict": {
            "primary_code": "WAVE_2_TO_3",
            "primary_name_zh": "2轉3",
            "direction": "bull",
            "launch_allowed": True,
            "alternatives": [],
            "elim_rows": [],
            "prev_day_primary": "",
            "mtf_resonance": "unavailable",
        },
        "levels": {
            "defense_px": 98.0,
            "invalidation_px": 95.0,
            "confirm_px": 108.0,
            "targets": [],
        },
        "bars_daily": [bar],
        "bars_60m": [],
        "bars_30m": [],
        "bars_15m": [],
        "watching_view": {},
        "holding_view": {},
    }


def test_after_hours_chart_payload_skips_yahoo_and_fugle(tmp_path, monkeypatch):
    db = tmp_path / "chart.db"
    sqlite3.connect(str(db)).close()
    payload = _sparse_payload()
    calls: list = []

    def track(name):
        def _fn(*_a, **_k):
            calls.append(name)
            return []
        return _fn

    monkeypatch.setattr(tv2, "_chart_data", lambda *_a, **_k: (
        payload, payload["bars_daily"], {"adj": {}, "raw": {}}
    ))
    monkeypatch.setattr(tv2, "_cold_fetch_minutes", lambda *_a, **_k: False)
    monkeypatch.setattr(tv2, "_prefetched", lambda *_a, **_k: set())
    monkeypatch.setattr(tv2, "_sector_rank", lambda *_a, **_k: None)
    monkeypatch.setattr(tv2, "_call_bounded", lambda *_a, **_k: None)
    monkeypatch.setattr(tv2, "_history", lambda *_a, **_k: [])
    monkeypatch.setattr(tv2, "_ranges", lambda *_a, **_k: {})
    monkeypatch.setattr(tv2, "_fetch_yahoo_minutes_bounded", track("yahoo"))
    monkeypatch.setattr(tv2, "_yahoo_bars_mem", track("yahoo_mem"))
    monkeypatch.setattr(tv2, "_mem_bars", track("mem"))
    now = datetime(2026, 12, 30, 22, 32, tzinfo=TAIPEI)
    code, body = tv2.chart_payload_view(
        "3596",
        "60m",
        "auto",
        as_of="20261230",
        db_path=str(db),
        now=now,
    )
    assert code == 200
    assert body.get("quote_mode") == "close_fixed"
    honesty = ((body.get("payload") or {}).get("meta") or {}).get("intraday_availability") or {}
    assert honesty.get("missing_reason") == "after_hours_no_network"
    assert calls == []


def test_close_mode_skips_network_even_if_session_open(tmp_path, monkeypatch):
    db = tmp_path / "chart2.db"
    sqlite3.connect(str(db)).close()
    payload = _sparse_payload()
    calls: list = []
    monkeypatch.setattr(tv2, "_chart_data", lambda *_a, **_k: (
        payload, payload["bars_daily"], {"adj": {}, "raw": {}}
    ))
    monkeypatch.setattr(tv2, "_cold_fetch_minutes", lambda *_a, **_k: False)
    monkeypatch.setattr(tv2, "_prefetched", lambda *_a, **_k: set())
    monkeypatch.setattr(tv2, "_sector_rank", lambda *_a, **_k: None)
    monkeypatch.setattr(tv2, "_call_bounded", lambda *_a, **_k: None)
    monkeypatch.setattr(tv2, "_history", lambda *_a, **_k: [])
    monkeypatch.setattr(tv2, "_ranges", lambda *_a, **_k: {})
    monkeypatch.setattr(tv2, "_mem_bars", lambda *_a, **_k: calls.append("mem") or [])
    monkeypatch.setattr(tv2, "_session_open", lambda *_a, **_k: True)
    monkeypatch.setattr("fugle_client.market_clock", lambda *_a, **_k: {"tw": "open"})
    now = datetime(2026, 12, 30, 10, 0, tzinfo=TAIPEI)
    code, body = tv2.chart_payload_view(
        "3596", "60m", "close", as_of="20261230", db_path=str(db), now=now,
    )
    assert code == 200
    assert body.get("quote_mode") == "close_fixed"
    assert calls == []


def test_industry_context_falls_back_table_date_without_otf(tmp_path, monkeypatch):
    path = str(tmp_path / "ind.db")
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE stock_fine_industry (
            stock_id TEXT PRIMARY KEY, chain TEXT NOT NULL, tags_json TEXT,
            cat_id TEXT, source TEXT, fetched_at TEXT
        );
        CREATE TABLE stock_universe (
            stock_id TEXT, stock_name TEXT, market_type TEXT, asset_type TEXT, industry TEXT
        );
        CREATE TABLE sector_flow_daily (
            trade_date TEXT NOT NULL, chain TEXT NOT NULL,
            stock_count INTEGER NOT NULL DEFAULT 0, turnover_twd REAL, turnover_share REAL,
            share_ratio_5d REAL, adv_ratio REAL, excess_ret REAL,
            limit_up_count INTEGER NOT NULL DEFAULT 0, flow_state TEXT NOT NULL DEFAULT 'neutral',
            streak_days INTEGER NOT NULL DEFAULT 0, heat_slope_3d REAL,
            counter_trend_ignite INTEGER NOT NULL DEFAULT 0, leader_symbol TEXT,
            leader_broken INTEGER NOT NULL DEFAULT 0, wash_dish_warning INTEGER NOT NULL DEFAULT 0,
            us_anchor_group TEXT, us_anchor_ret_3d REAL, updated_at TEXT NOT NULL DEFAULT '',
            vanguard_symbol TEXT, chain_rotation_zh TEXT,
            PRIMARY KEY (trade_date, chain)
        );
        INSERT INTO stock_fine_industry VALUES ('3596','電子中游-網通','[]','','t','t');
        INSERT INTO stock_universe VALUES ('3596','智易','TWSE','STOCK','電子');
        INSERT INTO sector_flow_daily VALUES (
            '20261229','電子中游-網通',4,1000000000,0.05,1.2,0.6,1.0,0,'buildup',3,0.1,
            0,'3596',0,0,'網通',0.01,'t','3596',''
        );
        """
    )
    con.commit()
    con.close()
    otf_calls: list = []

    def boom(*_a, **_k):
        otf_calls.append(1)
        raise AssertionError("主圖產業脈絡不得現場重算全市場")

    monkeypatch.setattr(sfl, "compute_sector_flow_window_with_meta", boom)
    ctx = sfl.get_stock_industry_context(path, "3596", as_of="20261230", persist=False)
    assert otf_calls == []
    assert ctx is not None
    assert ctx["as_of"] == "20261229"
    assert ctx["chain"] == "電子中游-網通"
    assert ctx["symbol"] == "3596"


def test_heatmap_page_still_allows_on_the_fly(tmp_path, monkeypatch):
    path = str(tmp_path / "heat.db")
    sqlite3.connect(path).close()
    calls: list = []

    def fake_compute(*_a, **_k):
        calls.append(1)
        return [], [], {}

    monkeypatch.setattr(sfl, "compute_sector_flow_window_with_meta", fake_compute)
    sfl.clear_heatmap_cache()
    payload = sfl.build_sector_heatmap_payload(path, as_of="20261230", persist=False)
    assert calls == [1]
    assert payload.get("source") == "on_the_fly_ro"


def test_flow9_keys_untouched():
    assert FLOW9 == {
        "outer_ratio", "net_buy_5m", "large_order_buy", "large_order_sell",
        "vwap", "rs_vs_taiex", "source", "market_status", "as_of_ts",
    }


def test_prod_db_unwritten():
    if _INITIAL_PROD_DB_SHA is None:
        pytest.skip("無正式庫")
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
