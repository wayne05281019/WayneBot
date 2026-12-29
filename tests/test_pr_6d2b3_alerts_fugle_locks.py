# -*- coding: utf-8 -*-
"""PR 6D-2B3：五大警報契約、富果續約／401-403／試撮與休市閘、biaoke／official 鎖庫。tmp_path＋mock。"""
from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
from datetime import date, datetime
from pathlib import Path

import pytest

import biaoke_desk as desk
import fugle_client as fc
import intraday_alerts as alerts
import official_snapshots as osnap
from test_pr_f1_fugle_quotebus import FakeSession

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
FAKE_KEY = "fk-TEST-6d2b3-not-a-real-key"
BANNED = (
    r"if symbol ==",
    "innerHTML",
    "一線",
    "二線",
    "二三線",
    "主力成本",
    "外資成本",
    "投信成本",
    "融資成本",
)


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
def _reset_auth_and_limiter():
    _reset_fugle_circuit()
    yield
    _reset_fugle_circuit()


def test_pullback_zone_touch_and_defense_hold():
    hit = alerts.evaluate_pullback_zone_touch({
        "symbol": "2330", "price": 102, "pullback_low": 100, "pullback_high": 105,
        "defense_px": 99,
    })
    assert hit and hit["code"] == alerts.PULLBACK_ZONE_TOUCH
    assert hit["gate"] == "hint_only" and "勝率" not in hit["note"]
    broken = alerts.evaluate_pullback_zone_touch({
        "symbol": "2330", "price": 98, "pullback_low": 100, "pullback_high": 105,
        "defense_px": 99,
    })
    assert broken is None
    miss = alerts.evaluate_pullback_zone_touch({
        "symbol": "2330", "price": 110, "pullback_low": 100, "pullback_high": 105,
        "defense_px": 99,
    })
    assert miss is None
    bundled = alerts.evaluate_alerts({
        "symbol": "2330", "price": 102, "pullback_low": 100, "pullback_high": 105,
        "defense_px": 99,
    })
    assert any(x["code"] == alerts.PULLBACK_ZONE_TOUCH for x in bundled)


def test_wave5_satisfaction_zone_and_phase_c_hold():
    w5 = alerts.evaluate_wave5_satisfaction_zone({
        "symbol": "2454", "price": 87, "wave5_start_px": 0, "wave5_target_px": 100,
        "wave": "5",
    })
    assert w5 and w5["code"] == alerts.WAVE5_SATISFACTION_ZONE
    assert w5["takeover_primary_glow"] is True and w5["gate"] == "hint_only"
    assert "0.618" not in w5["note"] and "1.618" not in w5["note"]
    phase_c = alerts.evaluate_wave5_satisfaction_zone({
        "symbol": "2303", "price": 86, "wave5_zone_low": 85, "wave5_zone_high": 90,
        "phase": "C", "high_20d": 80, "high": 81,
    })
    assert phase_c and phase_c["takeover_primary_glow"] is True
    assert phase_c["phase_c_hold"] is True
    broken = alerts.evaluate_wave5_satisfaction_zone({
        "symbol": "2303", "price": 86, "wave5_zone_low": 85, "wave5_zone_high": 90,
        "phase": "C", "high_20d": 90, "high": 81,
    })
    assert broken is None


def test_leader_defense_breach_and_legacy_divergence():
    mirror = alerts.evaluate_leader_divergence(
        {"symbol": "2454", "price": 200},
        {"symbol": "2330", "price": 90, "defense_px": 100},
    )
    assert mirror and mirror["leader_defense_breach"] is True
    assert mirror["code"] == alerts.LEADER_DIVERGENCE and mirror["gate"] == "hint_only"
    legacy = alerts.evaluate_alerts({
        "symbol": "2454", "price": 101, "yesterday_close": 100,
        "leader": {"symbol": "2330", "price": 90, "yesterday_close": 100},
    })
    assert any(x["code"] == alerts.LEADER_DIVERGENCE for x in legacy)
    hold = alerts.evaluate_leader_divergence(
        {"symbol": "2454", "price": 200},
        {"symbol": "2330", "price": 101, "defense_px": 100, "yesterday_close": 100},
    )
    assert hold is None


def test_fugle_renew_day_countdown_and_warning(monkeypatch):
    monkeypatch.setenv("FUGLE_API_KEY", FAKE_KEY)
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=FakeSession()))
    monkeypatch.setenv("FUGLE_RENEW_DAY", "2027-01-23")
    flags = fc.health_flags()
    assert flags.get("fugle_renew_day") == "2027-01-23"
    assert isinstance(flags.get("fugle_renew_days_left"), int)
    today = date(2026, 12, 29)
    expected = (date(2027, 1, 23) - datetime.now(fc.TAIPEI).date()).days
    assert flags["fugle_renew_days_left"] == expected
    assert flags["fugle_renew_warning"] is (expected <= 7)
    monkeypatch.setenv("FUGLE_RENEW_DAY", today.isoformat())
    warn = fc.health_flags()
    assert warn.get("fugle_renew_warning") is True
    dumped = json.dumps(dict(warn))
    assert "fugle_renew_day" in dumped
    assert FAKE_KEY not in dumped


@pytest.mark.parametrize("code,alert", [(401, "fugle_auth_401"), (403, "fugle_auth_403")])
def test_auth_status_401_vs_403_and_reset(monkeypatch, code, alert):
    monkeypatch.setenv("FUGLE_API_KEY", FAKE_KEY)
    session = FakeSession({"snapshot/quotes/TSE": (code, {})})
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=session))
    assert fc.snapshot_quotes("TSE") is None
    flags = fc.health_flags()
    assert flags["fugle_auth_revoked"] is True
    assert flags.get("fugle_auth_status") == str(code)
    assert flags.get("fugle_auth_alert") == alert
    fc.reset_auth_revoked_for_tests()
    cleared = fc.health_flags()
    assert cleared["fugle_auth_revoked"] is False
    assert cleared.get("fugle_auth_status") is None
    assert cleared.get("fugle_auth_alert") is None


def test_trial_filtered_from_snapshot_books_volumes_and_ws(monkeypatch):
    monkeypatch.setenv("FUGLE_API_KEY", FAKE_KEY)
    trial_row = {
        "symbol": "2330", "lastPrice": 999, "isTrial": True,
        "lastTrial": {"price": 999, "size": 1},
        "total": {"tradeVolume": 10},
    }
    live_row = {
        "symbol": "2454", "lastPrice": 100, "previousClose": 99,
        "total": {"tradeVolume": 20},
    }
    session = FakeSession({
        "snapshot/quotes/TSE": (200, {"data": [trial_row, live_row]}),
        "intraday/quote/2330": (200, {
            "symbol": "2330", "isTrial": True, "bids": [{"price": 1, "size": 1}],
            "asks": [{"price": 2, "size": 1}],
        }),
        "intraday/volumes/2330": (200, {
            "symbol": "2330", "isTrial": True,
            "data": [{"price": 1, "volume": 9}],
        }),
    })
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=session))
    snaps = fc.snapshot_quotes("TSE")
    assert snaps and [r["symbol"] for r in snaps] == ["2454"]
    assert fc.intraday_books("2330") is None
    assert fc.intraday_volumes("2330") is None
    guard = fc.StreamGuard()
    assert guard.ingest_books_event({
        "symbol": "2330", "isTrial": True, "bids": [{"price": 1, "size": 1}],
        "asks": [{"price": 2, "size": 1}],
    }) is None
    live = guard.ingest_books_event({
        "symbol": "2330", "bids": [{"price": 10, "size": 2}],
        "asks": [{"price": 11, "size": 3}],
    })
    assert live and live["symbol"] == "2330" and live["bids"][0]["price"] == 10


def test_fetch_candles_skips_intraday_when_closed(monkeypatch):
    monkeypatch.setenv("FUGLE_API_KEY", FAKE_KEY)
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=FakeSession()))
    hits = {"intraday": 0, "hist": 0}

    def intra(*_a, **_k):
        hits["intraday"] += 1
        return [{"t": "1"}]

    def hist(*_a, **_k):
        hits["hist"] += 1
        return [{"t": "h"}]

    monkeypatch.setattr(fc, "intraday_candles", intra)
    monkeypatch.setattr(fc, "historical_candles", hist)
    closed = fc.fetch_candles("2330", "15", {"trading_day": False, "tw": "closed"})
    assert closed == [{"t": "h"}] and hits["intraday"] == 0 and hits["hist"] == 1
    holiday = fc.fetch_candles("2330", "60", {"ymd": "20261227", "tw": "open"})
    assert holiday == [{"t": "h"}] and hits["intraday"] == 0
    open_bars = fc.fetch_candles("2330", "15", {"trading_day": True, "tw": "open"})
    assert open_bars == [{"t": "1"}] and hits["intraday"] == 1


def test_biaoke_and_official_busy_timeout_pragma():
    desk_src = inspect.getsource(desk._connect)
    assert "timeout=30.0" in desk_src and "busy_timeout=5000" in desk_src
    for name in ("ensure_biaoke_posts_table", "upsert_biaoke_posts"):
        src = inspect.getsource(getattr(desk, name))
        assert "_connect(" in src
    rw_src = inspect.getsource(osnap._connect_rw)
    assert "timeout" in rw_src and "busy_timeout=5000" in rw_src
    batch_src = inspect.getsource(osnap.sync_fugle_enrichment_batch)
    assert "_connect_rw(" in batch_src
    snap_src = inspect.getsource(osnap.sync_official_snapshots)
    assert "_connect_rw(" in snap_src
    assert "fetch_twse_stock_margin_rwd" in snap_src


def test_rwd_margin_fills_when_openapi_stale(tmp_path, monkeypatch):
    db = str(tmp_path / "m.db")
    osnap.ensure_schema(db)
    conn = sqlite3.connect(db)
    for i in range(12):
        conn.execute(
            """
            INSERT INTO daily_margin(
                stock_id, date, margin_bal, margin_limit, margin_util,
                short_bal, short_limit, short_util, source, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (str(1000 + i), "20261228", 50 + i, 10000, 1.0, 0, 10000, 0.0, "twse_margn", "t"),
        )
    conn.commit()
    conn.close()
    openapi = [
        {
            "股票代號": str(1000 + i),
            "融資今日餘額": str(50 + i),
            "融資限額": "10000",
            "融券今日餘額": "0",
            "融券限額": "10000",
        }
        for i in range(12)
    ]
    rwd = [
        {
            "股票代號": str(1000 + i),
            "Date": "1151229",
            "融資今日餘額": str(80 + i),
            "融資限額": "10000",
            "融券今日餘額": "0",
            "融券限額": "10000",
        }
        for i in range(12)
    ]

    def fake_fetch(url, **_k):
        u = str(url)
        if "MI_MARGN" in u and "rwd" in u.lower():
            return rwd
        if "MI_MARGN" in u:
            return openapi
        return []

    monkeypatch.setattr(osnap, "fetch_json", fake_fetch)
    monkeypatch.setattr(osnap, "fetch_mis_etf_payload", lambda: {})
    monkeypatch.setattr(osnap, "fetch_etf_div_payload", lambda: {})
    monkeypatch.setattr(osnap, "fetch_fmtqik_rwd", lambda *_a, **_k: [])
    monkeypatch.setattr(osnap, "fill_missing_etf_nav", lambda *_a, **_k: 0)
    monkeypatch.setattr(osnap, "sync_market_margin_daily", lambda *_a, **_k: {"wrote": 0, "errors": {}})
    monkeypatch.setattr(osnap, "ensure_index_fmtqik_through", lambda *_a, **_k: {"wrote": 0})
    monkeypatch.setattr("trading_calendar.fuse_end_trading_date", lambda now=None: "20261229")
    out = osnap.sync_official_snapshots(db)
    assert out["margin_date"] == "20261229"
    assert osnap.is_daily_margin_current(db, "20261229", min_rows=10) is True


def test_anti_patch_and_prod_db_untouched():
    blob = "\n".join(
        (ROOT / name).read_text(encoding="utf-8")
        for name in (
            "intraday_alerts.py", "fugle_client.py", "biaoke_desk.py", "official_snapshots.py",
        )
    )
    for token in BANNED:
        assert token not in blob, token
    assert "FUGLE_API_KEY" not in json.dumps(dict(fc.health_flags()))
    if not PROD_DB.exists():
        pytest.skip("no local wayne_market.db in smoke-no-db")
    assert _INITIAL_PROD_DB_SHA is not None
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
