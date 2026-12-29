# -*- coding: utf-8 -*-
"""PR 6D-2B4：即時警報完整欄、簡報龍頭、盤後自選口徑、富果續約／停權入口。tmp_path＋mock。"""
from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

import fugle_client as fc
import intraday_alerts as alerts
import terminal_v2_api as api
from test_pr_f1_fugle_quotebus import FakeSession
from test_pr_f1_trades_position_sizer import FLOW9

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
FAKE_KEY = "fk-TEST-6d2b4-not-a-real-key"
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
OPEN_NOW = datetime(2026, 12, 29, 10, 30, tzinfo=api.TAIPEI)
CLOSED_NOW = datetime(2026, 12, 29, 18, 10, tzinfo=api.TAIPEI)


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
def _reset_auth_and_bus():
    _reset_fugle_circuit()
    api._BUS = None
    api._MISC_CACHE.clear()
    api.SCANNER_CACHE.clear()
    api.PAYLOAD_CACHE.clear()
    api.SNAPSHOT_CACHE.clear()
    api._LEVELS.clear()
    yield
    _reset_fugle_circuit()
    api._BUS = None
    api._MISC_CACHE.clear()
    api.SCANNER_CACHE.clear()
    api.PAYLOAD_CACHE.clear()
    api.SNAPSHOT_CACHE.clear()
    api._LEVELS.clear()


def _flow9() -> dict:
    return {key: None for key in FLOW9}


def test_attach_live_extras_wires_alerts_glow_and_flow9():
    result = {
        "symbol": "2454",
        "price": 87.0,
        "close": 87.0,
        "volume": 5000,
        "pct_change": 1.0,
        "session_ohlc": {"o": 86.0, "h": 88.0, "l": 85.0, "c": 87.0},
        "intraday_flow": _flow9(),
        "large_order_summary": {},
        "official_date": "20261229",
    }
    levels = {
        "defense_px": 80.0,
        "confirm_px": 90.0,
        "pullback_low": 85.0,
        "pullback_high": 90.0,
        "wave5_zone_low": 86.0,
        "wave5_zone_high": 90.0,
        "is_wave5": True,
        "wave": "5",
        "typical_volume": 2000,
        "stage": "WAVE_4_TO_5",
        "is_20d_high": True,
        "leader": {"symbol": "2330", "price": 90.0, "defense_px": 100.0},
        "leader_defense_px": 100.0,
        "leader_price": 90.0,
    }
    api._attach_live_extras(result, "2454", levels, OPEN_NOW)
    hits = result["intraday_alerts"]
    codes = {item["code"] for item in hits}
    assert alerts.PULLBACK_ZONE_TOUCH in codes
    assert alerts.WAVE5_SATISFACTION_ZONE in codes
    assert alerts.LEADER_DIVERGENCE in codes
    glow = next(item for item in hits if item["code"] == alerts.WAVE5_SATISFACTION_ZONE)
    assert glow["takeover_primary_glow"] is True
    leader = next(item for item in hits if item["code"] == alerts.LEADER_DIVERGENCE)
    assert leader["leader_defense_breach"] is True
    assert leader["leader_defense_px"] == 100.0
    assert set(result["intraday_flow"]) == FLOW9
    closed = dict(result)
    closed["intraday_alerts"] = []
    api._attach_live_extras(closed, "2454", levels, CLOSED_NOW)
    assert set(closed["intraday_flow"]) == FLOW9


def test_assemble_daily_brief_keeps_alert_control_flags():
    brief = alerts.assemble_daily_brief(
        phase="post",
        dual_lamp={"tw": "green"},
        heatmap_leaders=[{"chain": "半導體", "leader_symbol": "2330"}],
        watch_defense=[{"symbol": "2330", "price": 500, "defense_px": 480}],
        alerts=[{
            "code": alerts.WAVE5_SATISFACTION_ZONE,
            "symbol": "2454",
            "gate": "hint_only",
            "note": "現價踏入魚身滿足帶下緣，僅提示結構，不是買賣訊號",
            "takeover_primary_glow": True,
            "leader_defense_px": 100.0,
            "leader_defense_breach": True,
            "u_est_vol_ratio": 1.25,
            "confirmed_after_1000": True,
        }],
    )
    row = brief["alerts"][0]
    assert row["takeover_primary_glow"] is True
    assert row["leader_defense_px"] == 100.0
    assert row["leader_defense_breach"] is True
    assert row["u_est_vol_ratio"] == 1.25
    assert row["confirmed_after_1000"] is True
    assert brief["heatmap_leaders"][0]["leader_symbol"] == "2330"


def test_daily_brief_view_heatmap_leaders_from_readonly_heat(tmp_path, monkeypatch):
    path = str(tmp_path / "brief.db")
    sqlite3.connect(path).close()
    monkeypatch.setattr(api, "scanner_view", lambda *_a, **_k: (200, {"tabs": {}}))
    monkeypatch.setattr(api, "market_overview_view", lambda *_a, **_k: (200, {"dual_lamp": {"tw": "green"}}))
    monkeypatch.setattr(
        api,
        "sector_heatmap_view",
        lambda *a, **k: (200, {"all_chains": [
            {"chain": "半導體", "leader_symbol": "2330", "leader_name": "台積電",
             "flow_state": "ignite", "turnover_share": 0.12},
        ]}),
    )
    code, body = api.daily_brief_view(phase="post", db_path=path, now=CLOSED_NOW)
    assert code == 200
    assert body["heatmap_leaders"]
    assert body["heatmap_leaders"][0]["leader_symbol"] == "2330"
    assert "fugle_status" in body
    monkeypatch.setattr(api, "sector_heatmap_view", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("heat")))
    code2, empty = api.daily_brief_view(phase="post", db_path=path, now=CLOSED_NOW)
    assert code2 == 200 and empty["heatmap_leaders"] == []


def test_watchlist_after_hours_drops_stale_mis_z(tmp_path, monkeypatch):
    path = str(tmp_path / "watch.db")
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE daily_quotes(stock_id, date, market, stock_name, close, foreign_net, trust_net, dealer_net)"
    )
    con.execute("INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?)",
                ("2395", "20261229", "TW", "研華", 2388.0, 0, 0, 0))
    con.execute("INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?)",
                ("2395", "20261228", "TW", "研華", 2370.0, 0, 0, 0))
    con.execute("CREATE TABLE stock_universe(stock_id,stock_name,market_type,is_active,asset_type)")
    con.execute("INSERT INTO stock_universe VALUES (?,?,?,?,?)", ("2395", "研華", "TW", 1, "STOCK"))
    con.execute("CREATE TABLE disposition_notices(stock_id, start_ymd, end_ymd)")
    con.execute("CREATE TABLE ex_rights(stock_id, ex_date)")
    con.execute("CREATE TABLE emerging_quotes(date, stock_id, stock_name, volume)")
    con.commit()
    con.close()
    monkeypatch.setattr(api, "_lookup", lambda *_a, **_k: pytest.fail("after hours live lookup"))
    monkeypatch.setattr(api, "_batch", lambda *_a, **_k: pytest.fail("after hours live batch"))
    monkeypatch.setattr(api, "_market_open", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: "20261229")
    bus = api._bus(CLOSED_NOW, path)
    bus.quotes.put("2395", {
        "close": 9999.0, "open": 9990.0, "high": 10000.0, "low": 9980.0,
        "volume": 1, "yesterday_close": 2370.0, "update_time": "10:01:00",
        "date": "20261229", "price_source": "mis_z",
    })
    code, data = api.watchlist_quotes_view("2395", now=CLOSED_NOW, db_path=path)
    assert code == 200
    row = data["quotes"][0]
    assert row["quote_freshness"] == "official_close"
    assert row["price_source"] != "mis_z"
    assert row["price"] == 2388.0
    assert row["price"] != 9999.0


def test_market_overview_exposes_fugle_status_without_secrets(tmp_path, monkeypatch):
    path = str(tmp_path / "ov.db")
    sqlite3.connect(path).close()
    monkeypatch.setenv("FUGLE_API_KEY", FAKE_KEY)
    monkeypatch.setenv("FUGLE_RENEW_DAY", "2027-01-23")
    session = FakeSession({"snapshot/quotes/TSE": (401, {})})
    monkeypatch.setattr(fc, "_CLIENT", fc.FugleClient(session=session))
    assert fc.snapshot_quotes("TSE") is None
    api._MISC_CACHE.clear()
    code, body = api.market_overview_view(db_path=path, now=CLOSED_NOW)
    assert code == 200
    status = body["fugle_status"]
    assert status["fugle_renew_day"] == "2027-01-23"
    assert isinstance(status["fugle_renew_days_left"], int)
    assert status["fugle_auth_revoked"] is True
    assert status["fugle_auth_status"] == "401"
    assert status["fugle_auth_alert"] == "fugle_auth_401"
    blob = json.dumps(body)
    assert FAKE_KEY not in blob
    assert "X-API-KEY" not in blob
    full = fc.health_flags().as_full_dict()
    assert "fugle_renew_day" in full
    assert set(fc.health_flags()) == {
        "fugle_configured", "fugle_ws_connected", "quote_primary_source", "fugle_auth_revoked",
    }


def test_anti_patch_and_prod_db_untouched():
    blob = "\n".join(
        (ROOT / name).read_text(encoding="utf-8")
        for name in ("terminal_v2_api.py", "intraday_alerts.py", "fugle_client.py")
    )
    for token in BANNED:
        assert token not in blob, token
    live_src = inspect.getsource(api._attach_live_extras)
    assert "u_est_vol_ratio" in live_src and "evaluate_alerts" in live_src
    assert "analyze_wave_structure" not in live_src
    watch_src = inspect.getsource(api.watchlist_quotes_view)
    assert "allow_live" in watch_src
    assert "official_close" in watch_src
    brief_src = inspect.getsource(api.daily_brief_view)
    assert "_heatmap_leaders_brief" in brief_src
    assert "heatmap_leaders=[]" not in brief_src
    ov_src = inspect.getsource(api.market_overview_view)
    assert "fugle_status" in ov_src
    if not PROD_DB.exists():
        pytest.skip("no local wayne_market.db in smoke-no-db")
    assert _INITIAL_PROD_DB_SHA is not None
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
