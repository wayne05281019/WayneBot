# -*- coding: utf-8 -*-
"""Phase 4A：/terminal-v2 表現層、唯讀 API、快取與路由掛載。"""
from __future__ import annotations

import copy
import io
import json
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

import terminal_v2_api as tv2

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
DB = Path("data/wayne_market.db")


def _bar(day, o, h, l, c, *, adj_ratio=1.0, ts=None, flags=None, vol=1000.0):
    raw = {"o": o, "h": h, "l": l, "c": c}
    adj = {k: round(v * adj_ratio, 4) for k, v in raw.items()}
    return {
        "trade_date": day,
        "timestamp": ts or day,
        "ohlc_raw": raw,
        "ohlc_adj": adj,
        "volume": vol,
        "vol_reliable": True,
        "vr5": 1.25,
        "naked_k_tag": "STRONG_RED",
        "event_flags": list(flags or []),
    }


def _payload(**over):
    bars = [_bar(f"202612{d:02d}", 100, 102, 99, 100) for d in range(1, 17)]
    bars.append(_bar("20261217", 100, 103, 99, 100))
    bars.append(_bar("20261218", 101, 106, 100, 105))
    minutes = [
        _bar("20261217", 100, 101, 99, 100, ts="2026-12-17 13:00"),
        _bar("20261218", 101, 106, 100, 105, ts="2026-12-18 13:00"),
        _bar("20261219", 105, 107, 104, 106, ts="2026-12-19 09:00"),
    ]
    base = {
        "meta": {
            "symbol": "1234",
            "name": "測試",
            "market": "twse",
            "as_of_date": "20261218",
            "latest_daily_date": "20261218",
            "intraday_availability": {"60m": "ok", "30m": "ok", "intraday_vol_reliable": True},
            "market_regime_context": {"twii_regime": "bull", "us_sox_night_flag": "tailwind"},
        },
        "verdict": {
            "primary_code": "WAVE_2_TO_3",
            "primary_name_zh": "2轉3",
            "direction": "bull",
            "launch_allowed": True,
            "alternatives": [{"code": "BREAKOUT_READY", "direction": "bull"}],
            "elim_rows": [{"code": "WAVE_4_TO_5", "name": "4轉5", "reject_reasons": ["無第三浪"]}],
            "prev_day_primary": "BREAKOUT_READY",
            "mtf_resonance": "aligned",
        },
        "levels": {
            "defense_px": 98.0,
            "invalidation_px": 95.0,
            "confirm_px": 108.0,
            "targets": [
                {"target_px": 140.0, "linear_target": 140.0, "log_target": 150.0, "rr_ratio": 3.5,
                 "wave_start_px": 70.0, "wave_end_px": 110.0, "ratio": 1.618, "method_family": "延伸"},
                {"target_px": 104.0, "linear_target": 104.0, "log_target": 104.5, "rr_ratio": None,
                 "wave_start_px": 100.0, "wave_end_px": 110.0, "ratio": 1.0, "method_family": "等長"},
            ],
        },
        "support_ladder": [
            {"price": 98.0, "label": "防守"},
            {"price": 90.0, "label": "前低", "source": "gigavol_60d"},
        ],
        "dual_scenarios": {},
        "bars_daily": bars,
        "bars_60m": minutes,
        "bars_30m": list(minutes),
        "overlay_segments": [],
    }
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            base[key] = {**base[key], **value}
        else:
            base[key] = value
    return base


def _texts(obj):
    return json.dumps(obj, ensure_ascii=False)


def test_bull_presentation_lines_targets_and_scenarios():
    pm = tv2.build_presentation_model(_payload())
    header = pm["header"]
    assert header["price_text"] == "105"
    assert header["change_text"] == "+5" and header["change_pct_text"] == "+5.0%"
    assert header["limit_up"] == 110.0 and header["limit_down"] == 90.0
    assert header["quote_mode"] == "close_fixed" and header["quote_ts"] == "20261218 13:30"
    rows = {r["key"]: r for r in pm["three_lines"]["rows"]}
    assert set(rows) == {"confirm", "defense", "invalidation"}
    assert rows["defense"]["dist_text"] == "-6.7%"
    t1, t2 = pm["targets_view"]["rows"]
    assert t1["dual_track"] is True and t1["log_text"] == "150"
    assert t2["dual_track"] is False and t2["log_text"] is None
    assert t2["status"] == "reached" and t2["status_text"] == "已達標"
    assert t2["rr_text"] == "—"
    lines = pm["conditional_scenarios"]["lines"]
    assert lines == ["守住 98 → 觀察 108", "收破 95 → 轉看 90"]
    assert all("%" not in s for s in lines)
    assert pm["discipline_1line"] == {"text": "站穩 108 才執行，跌破 98 停損", "level": "action"}
    assert pm["show_order_book"] is False
    assert "機率" not in _texts(pm) and "主力" not in _texts(pm)


def test_limit_prices_snap_inward_to_tick():
    up, down = tv2._limit_prices(21.37, "tpex")
    assert (up, down) == (23.5, 19.25)
    assert tv2._limit_prices(500.0, "emerging") == (None, None)
    assert tv2._limit_prices(28000.0, "index") == (None, None)


def test_merged_defense_invalidation_and_fill_window_raw_sub():
    payload = _payload(
        meta={"in_fill_window": True},
        levels={"defense_px": 14.15, "invalidation_px": 14.15, "confirm_px": None,
                "defense_raw": 16.1, "invalidation_raw": 16.1, "targets": []},
    )
    lines = tv2.build_presentation_model(payload)["three_lines"]
    assert lines["defense_equals_invalidation"] is True and lines["dual_basis"] is True
    (row,) = lines["rows"]
    assert row["key"] == "defense_invalidation"
    assert row["merged_text"] == "防守=失效 14.15"
    assert row["raw_text"] == "原16.1"


def test_disposition_banner_bans_actor_and_freezes_volume():
    payload = _payload(
        meta={"is_disposition": True, "disposition_info": {"start_date": "20261218", "end_date": "20261229", "match_interval_min": 5}},
        verdict={"primary_code": "DISPOSITION_RANGE", "direction": "neutral", "launch_allowed": False},
        anchors_vs_view_extremes={"structural_anchors": {"low": {"price": 315.0}}},
    )
    pm = tv2.build_presentation_model(payload)
    banner = pm["regime_banner"]
    assert banner["honesty"] == "禁判主力・停用常規量比"
    assert banner["underlying_structure_ref"]["text"].startswith("底層結構參考：")
    assert "錨低 315" in banner["underlying_structure_ref"]["text"]
    assert pm["discipline_1line"]["level"] == "caution"
    assert {b["code"] for b in pm["header"]["badges"]} >= {"disposition"}
    vol = next(c for c in pm["status_cells"] if c["key"] == "volume")
    assert vol["value"] == "停用量比" and vol["reliable"] is False
    blob = _texts(pm)
    assert blob.count("主力") == blob.count("禁判主力")


def test_frozen_emerging_suppresses_scenarios():
    payload = _payload(
        meta={"market": "emerging", "is_liquidity_frozen": True},
        dual_scenarios={"suppressed_reason": "liquidity_frozen"},
    )
    pm = tv2.build_presentation_model(payload, intraday_status="unavailable_frozen")
    assert pm["discipline_1line"]["level"] == "stop"
    assert pm["conditional_scenarios"]["lines"][0] == "暫不給條件劇本（流動性凍結）"
    assert pm["header"]["limit_up"] is None
    assert any(w["code"] == "intraday_unavailable_frozen" for w in pm["health_warnings"])


def test_bear_and_broken_discipline():
    bear = _payload(verdict={"direction": "bear", "launch_allowed": False},
                    levels={"defense_px": 110.0, "invalidation_px": 112.0, "confirm_px": 100.0, "targets": []})
    pm = tv2.build_presentation_model(bear)
    assert pm["discipline_1line"]["text"] == "站回 110 前不做多，收破 100 確認轉弱"
    assert pm["conditional_scenarios"]["lines"][1] == "收上 112 → 空方結構失效，轉看多方重估"
    broken = _payload(levels={"invalidation_px": 106.0})
    assert tv2.build_presentation_model(broken)["discipline_1line"]["level"] == "stop"


def test_presentation_does_not_mutate_payload():
    payload = _payload()
    snapshot = copy.deepcopy(payload)
    tv2.build_presentation_model(payload)
    assert payload == snapshot


def test_presentation_model_has_no_web_or_plot_dependency():
    code = (
        "import sys, terminal_v2_api as t\n"
        "t.build_presentation_model({'meta': {}, 'verdict': {}, 'levels': {}, 'bars_daily': []})\n"
        "bad = [m for m in ('fastapi', 'matplotlib', 'flask', 'starlette') if m in sys.modules]\n"
        "assert not bad, bad\n"
    )
    subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), check=True, timeout=60)


def test_primary_names_follow_single_verdict_table():
    import single_verdict

    assert {k: tv2.primary_name_zh(k) for k in single_verdict.NAME_ZH} == single_verdict.NAME_ZH
    assert tv2.primary_name_zh("UNKNOWN_X") == "UNKNOWN_X"


def test_intraday_status_variants():
    assert tv2.intraday_status_of(_payload(), "60m") == ("ok", "20261219")
    assert tv2.intraday_status_of(_payload(bars_60m=[]), "60m") == ("missing", None)
    stale = _payload(bars_60m=[_bar("20261217", 1, 1, 1, 1)])
    assert tv2.intraday_status_of(stale, "60m") == ("stale_prev_day", "20261217")
    partial = _payload(meta={"intraday_availability": {"60m": "partial"}}, bars_60m=[_bar("20261218", 1, 1, 1, 1)])
    assert tv2.intraday_status_of(partial, "60m")[0] == "partial_today"
    frozen = _payload(meta={"is_liquidity_frozen": True})
    assert tv2.intraday_status_of(frozen, "60m")[0] == "unavailable_frozen"


@pytest.fixture()
def fake_db(tmp_path, monkeypatch):
    db = tmp_path / "wayne_market.db"
    db.write_bytes(b"")
    tv2.PAYLOAD_CACHE.clear()
    tv2.SCANNER_CACHE.clear()
    tv2._MISC_CACHE.clear()
    tv2._COLD_NEG.clear()
    tv2._SCAN_STATE["running"].clear()
    tv2._SCAN_STATE["failed"].clear()
    monkeypatch.setattr(tv2, "_prefetched", lambda path, day: {"2330"})
    yield str(db)
    tv2.PAYLOAD_CACHE.clear()
    tv2.SCANNER_CACHE.clear()


def test_chart_payload_close_mode_cuts_next_day_and_other_tf(fake_db):
    calls = []

    def builder(sid, day, path):
        calls.append((sid, day))
        return _payload()

    code, out = tv2.chart_payload_view("1234", "60m", "close", as_of="20261218", db_path=fake_db, builder=builder,
                                       cold_fetch=lambda *a: pytest.fail("ok 狀態不該補抓"))
    assert code == 200
    assert out["quote_mode"] == "close_fixed"
    assert out["presentation"]["show_order_book"] is False
    assert [b["trade_date"] for b in out["payload"]["bars_60m"]] == ["20261217", "20261218"]
    assert out["payload"]["bars_30m"] == [] and out["payload"]["omitted_minute_tf"] == "30m"
    assert out["intraday_status"] == "ok" and out["intraday_as_of_date"] == "20261219"
    assert fake_db not in json.dumps(out, default=str)
    tv2.chart_payload_view("1234", "60m", "close", as_of="20261218", db_path=fake_db, builder=builder)
    assert len(calls) == 1


def test_auto_mode_live_only_inside_session(fake_db):
    session = datetime(2026, 12, 18, 10, 0, tzinfo=tv2.TAIPEI)
    _, live = tv2.chart_payload_view("1234", "60m", "auto", as_of="20261218", db_path=fake_db,
                                     builder=lambda *a: _payload(), now=session)
    assert live["quote_mode"] == "intraday_live" and live["presentation"]["show_order_book"] is True
    _, after = tv2.chart_payload_view("1234", "60m", "auto", as_of="20261218", db_path=fake_db,
                                      builder=lambda *a: _payload(), now=session.replace(hour=14))
    assert after["quote_mode"] == "close_fixed"


def test_cold_symbol_fetches_once_then_reports_status(fake_db):
    tried = []

    def cold(sid, path, day):
        tried.append(sid)
        return False

    code, out = tv2.chart_payload_view("9999", "30m", "close", as_of="20261218", db_path=fake_db,
                                       builder=lambda *a: _payload(bars_30m=[]), cold_fetch=cold)
    assert code == 200 and out["intraday_status"] == "missing" and out["cold_fetch_attempted"] is True
    assert tried == ["9999"]
    _, core = tv2.chart_payload_view("2330", "30m", "close", as_of="20261218", db_path=fake_db,
                                     builder=lambda *a: _payload(bars_30m=[]), cold_fetch=cold)
    assert core["cold_fetch_attempted"] is False and tried == ["9999"]


def test_cold_fetch_is_bounded_and_negative_cached(fake_db, monkeypatch):
    import intraday_coverage

    release = threading.Event()

    def slow(db_path, *, as_of="", symbols=None):
        release.wait(5)
        return {"saved": 10}

    monkeypatch.setattr(intraday_coverage, "refresh_coverage_minutes", slow)
    started = time.monotonic()
    assert tv2._cold_fetch_minutes("9998", fake_db, "20261218", timeout_s=0.2) is False
    assert time.monotonic() - started < 1.0
    assert tv2._cold_fetch_minutes("9998", fake_db, "20261218", timeout_s=0.2) is False
    assert time.monotonic() - started < 1.5
    release.set()
    assert tv2.COLD_FETCH_TIMEOUT_S <= 3.0 and tv2.COLD_NEG_TTL_S == 60.0


def test_bad_inputs(fake_db):
    assert tv2.chart_payload_view("../etc", db_path=fake_db)[0] == 400
    assert tv2.chart_payload_view("1234", db_path=fake_db + ".missing")[0] == 503
    code, out = tv2.chart_payload_view("1234", "5m", "weird", as_of="20261218", db_path=fake_db,
                                       builder=lambda *a: _payload())
    assert code == 200 and out["tf"] == "60m" and out["mode"] == "auto"
    code, out = tv2.chart_payload_view("1234", "15m", as_of="20261218", db_path=fake_db,
                                       builder=lambda *a: _payload())
    assert code == 200 and out["tf"] == "15m"
    assert tv2.chart_payload_view("4321", as_of="20261218", db_path=fake_db,
                                  builder=lambda *a: _payload(bars_daily=[]))[0] == 404


def test_ttl_single_flight_computes_once_under_concurrency():
    cache = tv2.TTLSingleFlight()
    gate = threading.Event()

    def slow():
        gate.wait(2)
        return 42

    results = []
    threads = [threading.Thread(target=lambda: results.append(cache.get("k", 60, slow))) for _ in range(6)]
    for t in threads:
        t.start()
    time.sleep(0.05)
    gate.set()
    for t in threads:
        t.join(3)
    assert results == [42] * 6 and cache.compute_calls == 1


def test_scanner_single_flight_then_precomputed(fake_db, monkeypatch):
    gate = threading.Event()
    calls = []

    def compute(path, day):
        calls.append(day)
        gate.wait(3)
        return {
            "as_of_date": day,
            "candidates": [
                {"symbol": "2408", "setup_type": "WAVE_2_TO_3", "match_score": 7, "heatmap_rank": 3, "sector": "記憶體"},
                {"symbol": "8046", "setup_type": "BREAKOUT_READY", "match_score": 5},
                {"symbol": "0000", "setup_type": "UNKNOWN"},
            ],
            "exhaust_warnings": [{"symbol": "7717"}],
            "disposition_watchlist": [{"symbol": "7717"}],
            "bear_conflict_watchlist": [{"symbol": "5205"}],
        }

    monkeypatch.setattr(tv2, "SCAN_COMPUTE", compute)
    monkeypatch.setattr(tv2, "_snapshot_rows", lambda path, day: [])
    outs = []
    threads = [threading.Thread(target=lambda: outs.append(tv2.scanner_view("20261218", db_path=fake_db))) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(3)
    assert len(outs) == 5 and all(code == 200 and body["status"] == "computing" for code, body in outs)
    assert all(body["source"] == "snapshot_partial" for _, body in outs)
    gate.set()
    deadline = time.monotonic() + 3
    while tv2._SCAN_STATE["running"] and time.monotonic() < deadline:
        time.sleep(0.02)
    assert calls == ["20261218"]
    shadow = Path(fake_db).parent / "shadow_eval"
    assert not shadow.exists() or list(shadow.iterdir()) == []
    code, ready = tv2.scanner_view("20261218", db_path=fake_db)
    assert code == 200 and ready["status"] == "ready" and ready["source"] == "live_memory"
    counts = {t["code"]: t["count"] for t in ready["tab_labels"]}
    assert counts == {"WAVE_2_TO_3": 1, "WAVE_4_TO_5": 0, "BOTTOM_REBOUND": 0, "BREAKOUT_READY": 1}
    assert [t["label"] for t in ready["tab_labels"]] == ["2轉3", "4轉5延伸", "落底反彈", "準備突破"]
    assert ready["bear_conflict_watchlist"] == [{"symbol": "5205"}]
    assert "不是勝率" in ready["score_note"]
    assert tv2._sector_rank(fake_db, "20261218", "2408") == {"rank": 3, "stale": False, "sector": "記憶體"}
    assert fake_db not in json.dumps(ready)
    tv2.scanner_view("20261218", db_path=fake_db)
    assert calls == ["20261218"]


def test_scanner_failure_is_not_retried_hot(fake_db, monkeypatch):
    calls = []

    def boom(path, day):
        calls.append(day)
        raise RuntimeError("x")

    monkeypatch.setattr(tv2, "SCAN_COMPUTE", boom)
    monkeypatch.setattr(tv2, "_snapshot_rows", lambda path, day: [])
    tv2.scanner_view("20261217", db_path=fake_db)
    deadline = time.monotonic() + 3
    while tv2._SCAN_STATE["running"] and time.monotonic() < deadline:
        time.sleep(0.02)
    _, out = tv2.scanner_view("20261217", db_path=fake_db)
    assert out["status"] == "failed" and calls == ["20261217"]


class _FakeHandler:
    def __init__(self, path, accept=""):
        self.path = path
        self.headers = {"Accept-Encoding": accept}
        self.code = None
        self.sent = {}
        self.wfile = io.BytesIO()

    def send_response(self, code):
        self.code = code

    def send_header(self, key, value):
        self.sent[key] = value

    def end_headers(self):
        pass


def test_http_headers_noindex_and_cache(monkeypatch):
    monkeypatch.setattr(tv2, "chart_payload_view", lambda *a, **k: (200, {"quote_mode": "close_fixed", "x": "y" * 4000}))
    h = _FakeHandler("/api/v2/chart-payload?symbol=2330&tf=60m", accept="gzip")
    tv2.handle_request(h, "/api/v2/chart-payload")
    assert h.code == 200
    assert h.sent["X-Robots-Tag"] == "noindex, nofollow"
    assert h.sent["Cache-Control"] == "public, max-age=300"
    assert h.sent["Content-Encoding"] == "gzip"
    monkeypatch.setattr(tv2, "scanner_view", lambda *a, **k: (200, {"status": "ready"}))
    s = _FakeHandler("/api/v2/scanner?as_of=20261218")
    tv2.handle_request(s, "/api/v2/scanner")
    assert s.sent["X-Robots-Tag"] == "noindex, nofollow" and json.loads(s.wfile.getvalue()) == {"status": "ready"}


def test_http_page_static_whitelist_and_404():
    page = _FakeHandler("/terminal-v2/7717")
    tv2.handle_request(page, "/terminal-v2/7717")
    html = page.wfile.getvalue().decode("utf-8")
    assert page.code == 200 and '<meta name="robots" content="noindex, nofollow">' in html
    assert 'data-initial-symbol="7717"' in html and "__SID__" not in html
    for name in tv2.STATIC_FILES:
        h = _FakeHandler(f"/terminal-v2/static/{name}")
        tv2.handle_request(h, f"/terminal-v2/static/{name}")
        assert h.code == 200 and h.sent["X-Robots-Tag"] == "noindex, nofollow"
    for bad in ("/terminal-v2/static/../main.py", "/terminal-v2/static/terminal_v2.html", "/terminal-v2/<x>", "/api/v2/nope"):
        h = _FakeHandler(bad)
        tv2.handle_request(h, bad)
        assert h.code == 404, bad


def test_main_mount_serves_v2_without_touching_old_routes():
    import main

    server = ThreadingHTTPServer(("127.0.0.1", 0), main.HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        with urllib.request.urlopen(url + "/terminal-v2/2330", timeout=10) as resp:
            assert resp.status == 200 and resp.headers["X-Robots-Tag"] == "noindex, nofollow"
            assert b"terminal_v2_app.js" in resp.read()
        with urllib.request.urlopen(url + "/terminal-v2/static/terminal_v2.css", timeout=10) as resp:
            assert resp.headers["Content-Type"].startswith("text/css")
    finally:
        server.shutdown()
    text = (ROOT / "main.py").read_text(encoding="utf-8")
    assert 'route.startswith("/live/terminal") or route.startswith("/api/live-scenario/")' in text


@pytest.mark.production_db
def test_live_payloads_keep_honesty_rules():
    from test_phase35d2_contract_fixes import _live_payload

    for sid in ("7717", "1260", "8046", "5205", "TWII"):
        payload = _live_payload(sid)
        pm = tv2.build_presentation_model(payload, intraday_status=tv2.intraday_status_of(payload, "60m")[0])
        blob = _texts(pm)
        assert "機率" not in blob and "勝率" not in blob, sid
        assert blob.count("主力") == blob.count("禁判主力"), sid
        assert len(pm["conditional_scenarios"]["lines"]) == 2, sid
        assert all("%" not in s for s in pm["conditional_scenarios"]["lines"]), sid
        meta = payload["meta"]
        if meta.get("is_disposition") or meta.get("is_liquidity_frozen"):
            assert pm["regime_banner"]["honesty"] == "禁判主力・停用常規量比", sid
        lv = payload["levels"]
        merged = lv.get("defense_px") is not None and lv.get("defense_px") == lv.get("invalidation_px")
        assert pm["three_lines"]["defense_equals_invalidation"] is merged, sid
        assert pm["verdict"]["direction"] == payload["verdict"].get("direction"), sid
        if sid == "TWII":
            assert pm["header"]["is_index"] is True and pm["header"]["limit_up"] is None


def test_new_files_have_no_symbol_patch_or_frontend_business_math():
    names = ("terminal_v2_api.py", "static/terminal_v2_app.js", "static/terminal_v2_canvas.js", "static/terminal_v2.html")
    for name in names:
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "if symbol ==" not in text and "if sid ==" not in text, name
        assert 'mode="floor"' not in text and "invalidation_separated_by_tick" not in text, name
    for name in ("static/terminal_v2_app.js", "static/terminal_v2_canvas.js"):
        js = (ROOT / name).read_text(encoding="utf-8")
        for banned in ("0.618", "1.618", "rr_ratio =", "Math.log(", "primary_code ="):
            assert banned not in js, (name, banned)
