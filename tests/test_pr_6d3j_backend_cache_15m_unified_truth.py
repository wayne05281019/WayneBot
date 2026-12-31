# -*- coding: utf-8 -*-
"""PR 6D-3J：日線波浪快取與分K拆開、15m 即時柱、盤後大盤口徑、關鍵價與忙逾時。tmp_path；零寫正式庫。"""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import fugle_client as fc
import terminal_v2_api as api

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
SECRET = "ops-6d3j-secret"
OPEN_NOW = datetime(2026, 12, 31, 9, 35, tzinfo=api.TAIPEI)
AFTER_NOW = datetime(2026, 12, 31, 14, 6, tzinfo=api.TAIPEI)
YDAY = "20261230"
TODAY = "20261231"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.exists() else None


def _handler(path, method="GET", body=None, secret=None):
    raw = b""
    if body is not None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Length": str(len(raw))}
    if secret is not None:
        headers["X-Wayne-Ops-Secret"] = secret
    h = SimpleNamespace(
        path=path, command=method, wfile=io.BytesIO(), rfile=io.BytesIO(raw),
        headers=headers, code=None,
        send_response=lambda code: setattr(h, "code", code),
        send_header=lambda *_: None, end_headers=lambda: None,
    )
    return h


@pytest.fixture(autouse=True)
def _reset():
    api.PAYLOAD_CACHE.clear()
    api._MISC_CACHE.clear()
    with api._WATCH_HOLD_LOCK:
        api._WATCH_HOLD.clear()
    yield
    api.PAYLOAD_CACHE.clear()
    api._MISC_CACHE.clear()
    api._BUS = None


def _mini_db(tmp_path):
    path = str(tmp_path / "pr6d3j.db")
    sqlite3.connect(path).close()
    return path


def _bar(day, ts, c=100.0):
    raw = {"o": c, "h": c + 1, "l": c - 1, "c": c}
    return {
        "trade_date": day,
        "timestamp": ts,
        "ohlc_raw": raw,
        "ohlc_adj": dict(raw),
        "volume": 10.0,
        "event_flags": [],
    }


def _payload(*, symbol="2330", extra_minutes=None, watching=None, levels=None, targets=None, close=100.0):
    minutes = [_bar(YDAY, "2026-12-30 13:00", close)]
    if extra_minutes:
        minutes.extend(extra_minutes)
    lv = levels or {"defense_px": 2080.0, "invalidation_px": 2050.0, "confirm_px": 2165.0, "targets": targets or []}
    return {
        "meta": {
            "symbol": symbol,
            "name": symbol,
            "market": "twse",
            "as_of_date": YDAY,
            "latest_daily_date": YDAY,
            "intraday_availability": {"60m": "ok", "30m": "ok", "15m": "partial"},
            "is_liquidity_frozen": False,
        },
        "verdict": {
            "primary_code": "WAVE_2_TO_3",
            "primary_name_zh": "2轉3",
            "direction": "bull",
            "launch_allowed": True,
            "alternatives": [],
            "elim_rows": [],
            "targets": [],
        },
        "levels": lv,
        "bars_daily": [_bar(YDAY, YDAY, close)],
        "bars_60m": minutes,
        "bars_30m": [],
        "bars_15m": [],
        "watching_view": watching or {"confirm_px": 2175.0, "defense_px": 2090.0},
        "holding_view": {"short_defense_px": 2090.0, "swing_invalidation_px": 2060.0},
        "overlay_segments": [],
        "support_ladder": [{"price": 120.0, "label": "前高壓力", "source": "swing"}],
    }


def _chart_ready(monkeypatch, path, payload):
    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: YDAY)
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_sector_rank", lambda *_a, **_k: None)
    monkeypatch.setattr(api, "_call_bounded", lambda *_a, **_k: None)
    monkeypatch.setattr(api, "_history", lambda *_a, **_k: (110.0, 90.0))
    monkeypatch.setattr(api, "_prefetched", lambda *_a, **_k: set())
    monkeypatch.setattr(api, "_repair_open_hour_volume", lambda p, *_a, **_k: p)
    monkeypatch.setattr(api, "_cold_fetch_minutes", lambda *_a, **_k: False)
    return payload


def test_same_symbol_tf_switch_builds_daily_payload_once(tmp_path, monkeypatch):
    path = _mini_db(tmp_path)
    payload = _chart_ready(monkeypatch, path, _payload())
    calls = {"n": 0}

    def builder(*_a, **_k):
        calls["n"] += 1
        return payload

    for tf in ("60m", "30m", "15m"):
        code, body = api.chart_payload_view(
            "2330", tf, "close", as_of=YDAY, db_path=path, now=AFTER_NOW,
            builder=builder, cold_fetch=lambda *_a: False,
        )
        assert code == 200, body
        assert body["tf"] == tf
    assert calls["n"] == 1
    assert api.PAYLOAD_CACHE.compute_calls == 1


def test_stitch_live_bars_15m_and_60m_no_1400():
    bus = SimpleNamespace(day=TODAY, samples=lambda _sid: [])
    yahoo = {540: (100, 101, 99, 100.5, 1), 570: (100.5, 101, 100, 100.8, 1),
             780: (101, 102, 100, 101.2, 1), 810: (101.2, 102, 101, 101.5, 1)}
    out = api._stitch(bus, "3596", "TWSE", yahoo, AFTER_NOW)
    assert out["live_bars_15m"]
    clocks = ["".join(ch for ch in str(b.get("timestamp") or "") if ch.isdigit())[8:12]
              for b in out["live_bars_60m"]]
    assert "1400" not in clocks
    assert any(c == "1300" for c in clocks)


def test_15m_sparse_day_needs_memory_fill():
    payload = _payload(extra_minutes=[])
    payload["bars_15m"] = [
        _bar(TODAY, "2026-12-31 09:00", 10.0),
        _bar(TODAY, "2026-12-31 09:15", 10.1),
    ]
    payload["meta"]["latest_daily_date"] = TODAY
    assert api._15m_needs_memory_fill(payload, TODAY) is True


def test_60m_tail_1400_clamped_to_1300():
    bars = [_bar(TODAY, "2026-12-31 13:00", 100.0), _bar(TODAY, "2026-12-31 14:00", 101.0)]
    out = api._clamp_listed_60m_1400(bars, "twse")
    clocks = [api._bar_clock_hm(b) for b in out]
    assert "1400" not in clocks
    assert clocks[-1] == "1300"
    payload = _payload(extra_minutes=[_bar(TODAY, "2026-12-31 14:00", 101.0)])
    cleaned = api._sanitize(payload, "60m", TODAY)
    assert all(api._bar_clock_hm(b) != "1400" for b in cleaned["bars_60m"])


def test_watchlist_intraday_miss_keeps_last_ok(tmp_path, monkeypatch):
    path = _mini_db(tmp_path)
    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: YDAY)
    monkeypatch.setattr(api, "_market_open", lambda *_a, **_k: True)
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_watch_chip_snapshot", lambda *_a, **_k: {
        "5388": {
            "name": "中草", "last_close": 107.0, "prev_close": 106.0, "last_date": YDAY,
            "below_ma60": None, "inst_5d": None, "pe": None, "is_etf": False,
            "industry_name": "", "industry_short": "",
        }
    })
    monkeypatch.setattr(api, "_watch_levels", lambda *_a, **_k: {})
    monkeypatch.setattr(api, "_closed_quote_from_db", lambda *_a, **_k: {
        "live_status": "close", "live_date": YDAY, "price": 107.0, "close": 107.0,
        "pct_change": 0.0, "change_pct_text": "0.0%", "change": 0.0, "price_source": "daily_quotes",
    })
    monkeypatch.setattr(api, "_instrument", lambda *_a, **_k: ("TWSE", False, False, False, {}))
    live = {"close": 119.5, "yesterday_close": 110.0, "update_time": "09:35:01", "price_source": "fugle"}
    state = {"n": 0}

    def batch(_bus, _ids, _now):
        state["n"] += 1
        return {"5388": live} if state["n"] == 1 else {}

    monkeypatch.setattr(api, "_batch", batch)
    monkeypatch.setattr(api, "_lookup", lambda *_a, **_k: None)
    api._BUS = None
    code, first = api.watchlist_quotes_view("5388", db_path=path, now=OPEN_NOW)
    assert code == 200
    assert first["quotes"][0]["price"] == 119.5
    api._BUS = None
    code, second = api.watchlist_quotes_view("5388", db_path=path, now=OPEN_NOW)
    assert code == 200
    row = second["quotes"][0]
    assert row["price"] == 119.5
    assert row["quote_freshness"] == "last_ok"
    assert row["live_date"] == TODAY


def _after_clock(*_a, **_k):
    return {
        "tw": "after", "emerging": "open", "tx_day": "closed", "tx_night": "closed",
        "trading_day": True, "fuse_end_passed": False, "us": "closed",
        "tx_night_official_day": None, "us_tz": "EST", "us_session_day": TODAY,
        "taipei_ts": AFTER_NOW.isoformat(timespec="seconds"),
    }


def test_after_watchlist_twii_matches_overview_fugle(tmp_path, monkeypatch):
    path = _mini_db(tmp_path)
    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: YDAY)
    monkeypatch.setattr(api, "_market_open", lambda *_a, **_k: True)
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_watch_chip_snapshot", lambda *_a, **_k: {})
    monkeypatch.setattr(api, "_watch_levels", lambda *_a, **_k: {})
    monkeypatch.setattr(fc, "market_clock", _after_clock)
    monkeypatch.setattr(api, "_us_fields", lambda *_a, **_k: {
        "sox": api._field(), "nasdaq": api._field(), "tsm_adr": api._field(),
    })
    monkeypatch.setattr(api, "_live_us_index_quote", lambda *_a, **_k: {})
    monkeypatch.setattr(api, "_db_index", lambda *_a, **_k: api._field(
        38994.05, 1.0, TODAY, "index_daily", "close"))
    monkeypatch.setattr(api, "_db_tx", lambda *_a, **_k: api._field())
    monkeypatch.setattr(api, "_db_stock", lambda *_a, **_k: api._field())
    monkeypatch.setattr(api, "_tx_day_overview_field", lambda *_a, **_k: api._field())
    monkeypatch.setattr(api, "_closed_quote_from_db", lambda *_a, **_k: {
        "live_status": "close", "live_date": TODAY, "price": 38994.05, "close": 38994.05,
        "pct_change": 1.0, "change_pct_text": "1.0%", "change": 100.0, "price_source": "index_daily",
    })
    live = api._field(38835.27, 0.2, TODAY, "fugle", "live", update_time="13:30:01")

    def live_index(_bus, sid, _now, _deadline):
        return live if sid in {"TWII", "OTC"} else None

    monkeypatch.setattr(api, "_live_index", live_index)
    monkeypatch.setattr(api, "_live_tx", lambda *_a, **_k: api._field(
        18000.0, 0.1, TODAY, "mis_taifex", "live", update_time="13:30:01"))
    monkeypatch.setattr(api, "_live_stock", lambda *_a, **_k: None)
    monkeypatch.setattr(api, "_instrument", lambda _bus, sid, _latest: (
        "INDEX", False, False, False, {}) if sid in api.INDEX_NAMES else ("TWSE", False, False, False, {}))
    monkeypatch.setattr("wave_core_guard.load_market_regime_context", lambda *_a, **_k: {})
    api._BUS = None
    wcode, watch = api.watchlist_quotes_view("TWII,TWC00,TXF1", db_path=path, now=AFTER_NOW)
    assert wcode == 200
    rows = {q["symbol"]: q for q in watch["quotes"]}
    assert rows["TWII"]["price"] == 38835.27
    assert rows["TWII"]["price_source"] in {"fugle", "live"} or rows["TWII"]["live_status"] == "ok"
    assert rows["TWC00"]["price"] == 38835.27
    assert rows["TXF1"]["price"] == 18000.0
    api._MISC_CACHE.clear()
    ocode, overview = api.market_overview_view(db_path=path, now=AFTER_NOW)
    assert ocode == 200
    assert overview["fields"]["taiex"]["value"] == 38835.27
    assert rows["TWII"]["price"] == overview["fields"]["taiex"]["value"]


def test_unified_confirm_defense_and_target_below_price_guard(tmp_path, monkeypatch):
    path = _mini_db(tmp_path)
    targets = [{"target_px": 110.0, "linear_target": 110.0, "status": "open", "ratio": 1.0,
                "method_family": "swing_equal", "wave_start_px": 90.0, "wave_end_px": 100.0}]
    payload = _chart_ready(monkeypatch, path, _payload(
        symbol="5388", close=119.5,
        levels={"defense_px": 107.0, "invalidation_px": 100.0, "confirm_px": 112.0, "targets": targets},
        watching={"confirm_px": 2175.0, "defense_px": 2090.0},
        targets=targets,
    ))
    payload["bars_daily"] = [_bar(YDAY, YDAY, 119.5)]
    code, body = api.chart_payload_view(
        "5388", "60m", "close", as_of=YDAY, db_path=path, now=AFTER_NOW,
        builder=lambda *_a: payload, cold_fetch=lambda *_a: False,
    )
    assert code == 200
    wv = body["payload"]["watching_view"]
    hv = body["payload"]["holding_view"]
    lines = body["presentation"]["three_lines"]
    why = body["presentation"]["why_chain"]
    assert wv["confirm_px"] == 112.0
    assert wv["defense_px"] == 107.0
    assert hv["short_defense_px"] == 107.0
    confirm_rows = [r for r in lines["rows"] if r["key"] == "confirm"]
    defense_rows = [r for r in lines["rows"] if r["key"] in {"defense", "defense_invalidation"}]
    assert confirm_rows and confirm_rows[0]["px_adj"] == 112.0
    assert defense_rows and defense_rows[0]["px_adj"] == 107.0
    assert "2175" not in json.dumps(why, ensure_ascii=False)
    assert "2090" not in json.dumps(why, ensure_ascii=False)
    trows = body["presentation"]["targets_view"]["rows"]
    assert trows and trows[0]["status"] == "reached"
    scene = " ".join(body["presentation"]["conditional_scenarios"]["lines"])
    assert "目標 110" not in scene
    assert "觀察 110" not in scene
    assert "觀察 120" in scene or "已達標" in scene or "下一階" in scene


def test_single_flight_timeout_is_busy_not_no_data(tmp_path, monkeypatch):
    path = _mini_db(tmp_path)
    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: YDAY)
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: False)

    def boom(*_a, **_k):
        raise TimeoutError("single_flight_timeout")

    monkeypatch.setattr(api.PAYLOAD_CACHE, "get", boom)
    code, body = api.chart_payload_view(
        "6285", "60m", "close", as_of=YDAY, db_path=path, now=AFTER_NOW,
        builder=lambda *_a: {}, cold_fetch=lambda *_a: False,
    )
    assert code == 503
    assert body["error"] == "busy_timeout"
    assert body.get("error") != "no_data"
    assert "不是查無" in body["message"]


def test_personal_routes_still_401(tmp_path, monkeypatch):
    path = _mini_db(tmp_path)
    monkeypatch.setenv("WAYNE_DB_PATH", path)
    monkeypatch.delenv("WAYNE_OPS_SECRET", raising=False)
    routes = [
        ("GET", "/api/v2/personal/holdings"),
        ("POST", "/api/v2/personal/holdings", {"symbol": "2330", "avg_cost": 100, "shares": 1000}),
        ("DELETE", "/api/v2/personal/holdings/1"),
        ("GET", "/api/v2/personal/watchlist"),
        ("POST", "/api/v2/personal/watchlist", {"symbol": "2330", "star_level": "watch"}),
        ("DELETE", "/api/v2/personal/watchlist/2330"),
        ("GET", "/api/v2/personal/export"),
    ]
    for item in routes:
        method, route = item[0], item[1]
        body = item[2] if len(item) > 2 else None
        h = _handler(route, method, body, secret=None)
        api.handle_request(h, route)
        assert h.code == 401, route
    monkeypatch.setenv("WAYNE_OPS_SECRET", SECRET)
    bad = _handler("/api/v2/personal/export", secret="wrong")
    api.handle_request(bad, "/api/v2/personal/export")
    assert bad.code == 401
    assert SECRET not in json.dumps(json.loads(bad.wfile.getvalue() or b"{}"))


def test_prod_db_untouched():
    if _INITIAL_PROD_DB_SHA is None:
        pytest.skip("無正式庫")
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
