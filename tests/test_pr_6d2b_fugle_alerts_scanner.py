# -*- coding: utf-8 -*-
"""PR 6D-2B：千倍蟲、五頻道、拔河寫入、5 大警報、scanner 看門狗、N-1／N-2。全程 mock，tmp_path。"""
from __future__ import annotations

import hashlib
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest

import fugle_client as fc
import intraday_alerts as alerts
import personal_ledger as ledger
import terminal_v2_api as api
from test_pr_f1_fugle_quotebus import NOW, FakeSession, clock, db, fugle, legacy  # noqa: F401
from test_pr_f1_trades_position_sizer import FLOW9, _trade

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
LEGACY_TICK_KEYS = {
    "symbol", "market", "official_date", "live_status", "skip_polling", "estimated_volume",
    "ex_rights_note", "trigger_state", "distances", "session_confirm_note", "live_date",
    "update_time", "price", "close", "volume", "pct_change", "change_pct_text", "change",
    "live_target_rrs", "live_reached", "limit_up", "limit_down", "price_text", "change_text",
    "session_ohlc", "naked_k_text", "ranges", "live_daily_bar",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.exists() else None


def _reset_fugle_circuit() -> None:
    fc.reset_auth_revoked_for_tests()
    client = getattr(fc, "_CLIENT", None)
    if client is None:
        return
    for name in ("intraday", "historical"):
        lim = getattr(client, name, None)
        if lim is None:
            continue
        lock = getattr(lim, "_lock", None)
        if lock is not None:
            lock.acquire()
        try:
            lim.failures = 0
            lim.open_until = 0.0
            lim.alert = None
            hits = getattr(lim, "_hits", None)
            if hits is not None:
                hits.clear()
        finally:
            if lock is not None:
                lock.release()


@pytest.fixture(autouse=True)
def _reset_scan_and_auth():
    _reset_fugle_circuit()
    api.SCANNER_CACHE.clear()
    api.SNAPSHOT_CACHE.clear()
    api._SCAN_STATE["running"].clear()
    api._SCAN_STATE["failed"].clear()
    api._SCAN_STATE.setdefault("ready", {}).clear()
    api._SCAN_STATE.setdefault("started", {}).clear()
    yield
    _reset_fugle_circuit()
    api.SCANNER_CACHE.clear()
    api._SCAN_STATE["running"].clear()
    api._SCAN_STATE["failed"].clear()


def test_listed_lots_times_1000_vs_emerging_shares():
    book = fc.LargeOrderBook()
    listed = book.ingest_trade_event(_trade("2330", 800, 5, aggressor="buy"))
    assert listed["buy_amt"] == 4_000_000.0 and listed["threshold_twd"] == 4_000_000
    miss_high = book.ingest_trade_event(_trade("2330", 800, 4, aggressor="buy"))
    assert miss_high is None
    low = fc.LargeOrderBook().ingest_trade_event(_trade("2610", 100, 10, aggressor="sell"))
    assert low["sell_amt"] == 1_000_000.0 and low["threshold_twd"] == 1_000_000
    em_miss = fc.LargeOrderBook().ingest_trade_event(
        _trade("1260", 800, 5, aggressor="buy", is_emerging=True, market="ESB"))
    assert em_miss is None
    em_hit = fc.LargeOrderBook().ingest_trade_event(
        _trade("1260", 800, 5000, aggressor="buy", is_emerging=True, market="ESB"))
    assert em_hit["buy_amt"] == 4_000_000.0 and em_hit["threshold_twd"] == 4_000_000


def test_clip_ws_slots_books_stay_at_240():
    radar = [f"{8000 + i}" for i in range(250)]
    aggs, trades = fc.clip_ws_slots(radar, radar)
    assert len(trades) == 16 and len(aggs) + len(trades) == 240
    a, t, b = fc.clip_ws_slots(radar, radar, ["2330"])
    assert b == ["2330"] and len(a) + len(t) + len(b) == 240
    assert fc.parse_slot("2330:books") == ("2330", "books")
    assert fc.parse_slot("2330:trades") == ("2330", "trades")
    assert fc.WS_SUB_SOFT == 240


def test_snapshot_quotes_esb_div_1000_and_auth_breaker(monkeypatch):
    monkeypatch.setenv("FUGLE_API_KEY", "fk-TEST-not-a-real-key")
    session = FakeSession({
        "snapshot/quotes/ESB": (200, {"data": [{
            "symbol": "1260", "lastPrice": 12.5, "previousClose": 12,
            "total": {"tradeVolume": 5000},
        }]}),
    })
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=session))
    rows = fc.snapshot_quotes("ESB")
    assert rows and rows[0]["volume"] == 5.0 and rows[0]["symbol"] == "1260"
    fc.reset_auth_revoked_for_tests()
    bad = FakeSession({"snapshot/quotes/TSE": (401, {})})
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=bad))
    assert fc.snapshot_quotes("TSE") is None
    assert fc.is_auth_revoked()
    assert fc.snapshot_quotes("TSE") is None
    assert "fk-TEST" not in str(fc.snapshot_quotes("OTC"))


def test_upsert_tug_eod_roundtrip_tmp(tmp_path):
    path = str(tmp_path / "bare.db")
    sqlite3.connect(path).close()
    written = ledger.upsert_tug_eod_snapshot(path, "2330", "2026-12-29", {
        "outer_ratio": 0.55, "net_buy_5m": 3.0, "vwap": 1500.0,
        "large_order_buy": 2, "large_order_sell": 1, "close": 1510.0, "source": "eod",
    })
    assert written["trade_date"] == "20261229" and written["symbol"] == "2330"
    again = ledger.upsert_tug_eod_snapshot(path, "2330", "20261229", {
        "outer_ratio": 0.61, "vwap": 1511.0, "close": 1512.0, "source": "eod",
    })
    snap = ledger.read_latest_tug_eod_snapshot(path, "2330")
    assert snap["outer_ratio"] == 0.61 and snap["close_px"] == 1512.0
    assert again["vwap"] == 1511.0


def test_five_alerts_and_1000_hint_only_and_brief():
    breach = alerts.evaluate_alerts({
        "symbol": "2330", "price": 90, "defense_px": 100, "yesterday_close": 100,
    }, now_hm="10:01")
    codes = {x["code"] for x in breach}
    assert alerts.DEFENSE_BREACH in codes
    hit = next(x for x in breach if x["code"] == alerts.DEFENSE_BREACH)
    assert hit["gate"] == "hint_only" and hit["confirmed_after_1000"] is True

    leader = alerts.evaluate_alerts({
        "symbol": "2454", "price": 101, "yesterday_close": 100,
        "leader": {"symbol": "2330", "price": 90, "yesterday_close": 100},
    })
    assert any(x["code"] == alerts.LEADER_DIVERGENCE for x in leader)

    dump = alerts.evaluate_alerts({
        "symbol": "2303", "price": 50, "high": 50.2, "u_est_vol_ratio": 2.0,
        "large_buy_amt": 1_000_000, "large_sell_amt": 3_000_000,
    })
    assert any(x["code"] == alerts.LARGE_ORDER_DISTRIBUTION for x in dump)

    brk = alerts.evaluate_alerts({
        "symbol": "2408", "price": 120, "confirm_px": 110, "u_est_vol_ratio": 1.2,
        "yesterday_close": 108,
    })
    assert any(x["code"] == alerts.BREAKOUT_VOLUME_CONFIRM for x in brk)

    gap = alerts.evaluate_alerts({
        "symbol": "2603", "open": 105, "yesterday_close": 100,
    })
    assert any(x["code"] == alerts.GAP_UP_ABORT and x["gate"] == "hint_only" for x in gap)

    rows = alerts.overlay_scanner_rows(
        [{"symbol": "2330", "close": 500, "confirm_px": 510, "defense_px": 480, "typical_volume": 1000}],
        {"2330": {"close": 505, "open": 530, "volume": 200, "yesterday_close": 500}},
        now_hm=600, session_open=True,
    )
    assert rows[0]["price"] == 505
    assert rows[0]["dist_confirm_pct"] is not None
    assert rows[0]["dist_defense_pct"] is not None
    assert rows[0]["gap_abort"] is True
    closed = alerts.overlay_scanner_rows(
        [{"symbol": "2330", "close": 500, "confirm_px": 510, "defense_px": 480}],
        {"2330": {"close": 1}}, now_hm=600, session_open=False,
    )
    assert closed[0]["price"] == 500
    brief = alerts.assemble_daily_brief(
        phase="post", dual_lamp={"tw": "green"}, heatmap_leaders=["半導體"],
        watch_defense=rows, alerts=gap,
    )
    assert brief["phase"] == "post" and brief["alerts"][0]["gate"] == "hint_only"
    assert "勝率" not in brief["score_note"] or "不是勝率" in brief["score_note"]


def test_scanner_watchdog_does_not_stay_computing(tmp_path, monkeypatch):
    db_path = str(tmp_path / "scan.db")
    Path(db_path).write_bytes(b"")
    monkeypatch.setattr(api, "_snapshot_rows", lambda path, day: [])
    monkeypatch.setattr(api, "SCAN_COMPUTE", lambda path, day: time.sleep(30) or {"as_of_date": day, "candidates": []})
    day = "20261229"
    key = api._scan_key(db_path, day)
    api._SCAN_STATE["running"].add(key)
    api._SCAN_STATE["started"][key] = time.monotonic() - 120
    code, body = api.scanner_view(day, db_path=db_path)
    assert code == 200
    assert body["status"] != "computing"
    assert body["status"] == "failed"
    assert body["computing_eta_s"] == 0
    assert all(item["count"] == 0 for item in body["tab_labels"])


def test_scanner_exception_converges_failed(tmp_path, monkeypatch):
    db_path = str(tmp_path / "scan2.db")
    Path(db_path).write_bytes(b"")
    monkeypatch.setattr(api, "_snapshot_rows", lambda path, day: [])

    def boom(path, day):
        raise RuntimeError("scan-boom")

    monkeypatch.setattr(api, "SCAN_COMPUTE", boom)
    code, first = api.scanner_view("20261218", db_path=db_path)
    assert code == 200 and first["status"] == "computing"
    deadline = time.monotonic() + 3
    while api._SCAN_STATE["running"] and time.monotonic() < deadline:
        time.sleep(0.02)
    code, second = api.scanner_view("20261218", db_path=db_path)
    assert second["status"] == "failed"
    assert second["source"] == "compute_failed"


def test_scanner_ready_survives_ttl_without_recomputing_forever(tmp_path, monkeypatch):
    db_path = str(tmp_path / "scan3.db")
    Path(db_path).write_bytes(b"")
    calls = []

    def compute(path, day):
        calls.append(day)
        return {"as_of_date": day, "candidates": [
            {"symbol": "2408", "setup_type": "WAVE_2_TO_3", "match_score": 7, "defense": 10, "confirm_px": 12},
        ]}

    monkeypatch.setattr(api, "SCAN_COMPUTE", compute)
    monkeypatch.setattr(api, "_snapshot_rows", lambda path, day: [])
    api.scanner_view("20261218", db_path=db_path)
    deadline = time.monotonic() + 3
    while api._SCAN_STATE["running"] and time.monotonic() < deadline:
        time.sleep(0.02)
    code, ready = api.scanner_view("20261218", db_path=db_path)
    assert code == 200 and ready["status"] == "ready"
    api.SCANNER_CACHE.clear()
    code, again = api.scanner_view("20261218", db_path=db_path)
    assert again["status"] == "ready"
    assert again["tabs"]["WAVE_2_TO_3"][0]["symbol"] == "2408"


def test_n1_overlay_change_pct_not_zero():
    bar = api._overlay(
        "20261229", "", {"o": 100, "h": 110, "l": 99, "c": 105}, 29364,
        prev_close=100, volume_source="session_cumulative_lots",
    )
    assert bar["change_text_pct"] == "+5.0%"
    assert bar["change_text_pct"] != "+0.0%"
    assert bar["volume"] == 29364
    assert bar["volume_source"] == "session_cumulative_lots"


def test_n2_bear_w5_equal_says_wave4_high():
    def payload(direction):
        return {
            "meta": {},
            "verdict": {"direction": direction, "primary_name_zh": "空方推進" if direction == "bear" else "多方推進",
                        "primary_code": "WAVE_4_TO_5", "match_status": "watch"},
            "levels": {
                "defense_px": 100, "invalidation_px": 110, "confirm_px": 90,
                "targets": [{
                    "method_family": "w5_equal", "anchor_px": 120, "wave_start_px": 100,
                    "wave_end_px": 80, "ratio": 1.0, "target_px": 60,
                }],
            },
            "overlay_segments": [],
        }

    rows = {"rows": [{"label": "等長", "linear_text": "60", "linear_px": 60, "px_text": "60",
                      "log_text": "", "status": "open"}]}
    bear = "".join(item["text"] for item in api._why_chain(payload("bear"), rows, 95)["items"])
    bull = "".join(item["text"] for item in api._why_chain(payload("bull"), rows, 95)["items"])
    assert "第4浪高點" in bear
    assert "第4浪低點" in bull
    assert "第4浪低點" not in bear


def test_live_tick_flow9_and_legacy_keys(fugle, legacy, db):
    code, row = api.live_tick_view("AB", now=NOW)
    assert code == 200
    assert set(row["intraday_flow"]) == FLOW9
    assert LEGACY_TICK_KEYS <= set(row)
    assert "intraday_alerts" in row


def test_prod_db_untouched():
    if not PROD_DB.exists():
        pytest.skip("no local wayne_market.db in smoke-no-db")
    assert _INITIAL_PROD_DB_SHA is not None
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
