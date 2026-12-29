# -*- coding: utf-8 -*-
"""PR 6D-2B2：GET 零寫庫、books_plan、預算檔 ready、setup_scanner RO、N-3 空方文案。tmp_path。"""
from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import personal_ledger as ledger
import setup_scanner
import stock_risk_brief as srb
import terminal_v2_api as api
from main_runner import MainRunner

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
BANNED = ("一線", "二線", "二三線")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.exists() else None


@pytest.fixture(autouse=True)
def _reset_scan():
    api.SCANNER_CACHE.clear()
    api.SNAPSHOT_CACHE.clear()
    api._SCAN_STATE["running"].clear()
    api._SCAN_STATE["failed"].clear()
    api._SCAN_STATE.setdefault("ready", {}).clear()
    api._SCAN_STATE.setdefault("started", {}).clear()
    yield
    api.SCANNER_CACHE.clear()
    api._SCAN_STATE["running"].clear()
    api._SCAN_STATE["failed"].clear()


def _bars_payload(closes, vols=None, **extra):
    n = len(closes)
    vols = vols or [1000.0] * n
    bars = []
    for i, c in enumerate(closes):
        bars.append({
            "trade_date": f"202601{i + 1:02d}",
            "ohlc_raw": {"o": c, "h": c * 1.01, "l": c * 0.99, "c": c},
            "volume": vols[i],
        })
    return {
        "meta": {"symbol": extra.get("symbol", "2408"), "is_disposition": False, "is_liquidity_frozen": False},
        "verdict": {
            "primary_code": extra.get("primary", "IMPULSE_BULL"),
            "direction": extra.get("direction", "bull"),
            "sub_tag": extra.get("sub_tag"),
        },
        "levels": {
            "defense_px": extra.get("defense", 96.0),
            "short_defense_px": extra.get("short", 96.0),
            "confirm_px": extra.get("confirm", 106.0),
            "targets": [{"px": extra.get("target", 106.0), "status": "open", "rr_ratio": extra.get("rr", 1.6)}],
        },
        "bars_daily": bars,
        "watching_view": {"rr1": extra.get("rr", 1.6), "confirm_px": extra.get("confirm", 106.0)},
        "holding_view": {"short_defense_px": extra.get("short", 96.0)},
    }


def test_finish_live_tick_never_calls_tug_upsert():
    finish_src = inspect.getsource(api._finish_live_tick)
    tick_src = inspect.getsource(api.live_tick_view)
    mod = Path(api.__file__).read_text(encoding="utf-8")
    assert "upsert_tug_eod_snapshot" not in finish_src
    assert "upsert_tug_eod_snapshot" not in tick_src
    assert "_maybe_write_tug_eod" not in finish_src
    assert "_maybe_write_tug_eod" not in mod
    assert "personal_ledger" not in finish_src


def test_live_tick_view_does_not_invoke_upsert(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(ledger, "upsert_tug_eod_snapshot", lambda *a, **k: calls.append((a, k)))
    db = tmp_path / "tick.db"
    sqlite3.connect(str(db)).close()
    monkeypatch.setattr(api, "_db_path", lambda: str(db))
    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: "20261229")
    monkeypatch.setattr(api, "_instrument", lambda *_a, **_k: ("TWSE", False, False, False, {}))
    monkeypatch.setattr(api, "_market_open", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_is_etf", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_large_order_bundle", lambda *_a, **_k: ({}, {}))
    monkeypatch.setattr(api, "_trigger", lambda *_a, **_k: {})
    monkeypatch.setattr(api, "_fill_eod_tug_snapshot", lambda *_a, **_k: None)
    import fugle_client as fc

    monkeypatch.setattr(fc, "market_clock", lambda now, pred=None: {"tw": "closed"})
    monkeypatch.setattr(fc, "tw_status", lambda *_a, **_k: "closed")
    monkeypatch.setattr(fc, "intraday_flow", lambda *_a, **_k: {
        "outer_ratio": None, "net_buy_5m": None, "large_order_buy": None, "large_order_sell": None,
        "vwap": None, "rs_vs_taiex": None, "source": "unavailable", "market_status": "closed", "as_of_ts": None,
    })
    monkeypatch.setattr(api, "_attach_live_extras", lambda *_a, **_k: None)
    now = datetime(2026, 12, 29, 14, 0, tzinfo=api.TAIPEI)
    code, row = api.live_tick_view("2330", db_path=str(db), now=now)
    assert code == 200 and row["symbol"] == "2330"
    assert calls == []


def test_start_live_warmer_passes_books_plan(monkeypatch):
    src = inspect.getsource(api.start_live_warmer)
    assert "books_plan=_stream_books_plan" in src
    assert inspect.isfunction(api._stream_books_plan)
    seen = {}

    class FakeStream:
        def start(self, plan, active, trades_plan=None, books_plan=None):
            seen["plan"] = plan
            seen["books"] = books_plan
            seen["trades"] = trades_plan

    import fugle_client as fc

    monkeypatch.setattr(api, "_WARMER", object())
    monkeypatch.setattr(fc, "configured", lambda: True)
    monkeypatch.setattr(fc, "STREAM", FakeStream())
    monkeypatch.setattr(api.os, "environ", {k: v for k, v in api.os.environ.items() if k != "PYTEST_CURRENT_TEST"})
    monkeypatch.setattr(api.os, "getenv", lambda key, default=None: None if key in ("WAYNE_TEST_MODE", "WAYNE_SKIP_POLLING") else default)
    api.start_live_warmer()
    assert seen.get("books") is api._stream_books_plan
    assert seen.get("trades") is api._stream_trades_plan


def test_stream_books_plan_only_fresh_active(monkeypatch, tmp_path):
    db = tmp_path / "b.db"
    sqlite3.connect(str(db)).close()
    bus = api.QuoteBus("20261229", str(db))
    bus.active["2330"] = api.time.monotonic()
    bus.active["2408"] = api.time.monotonic() - 120
    monkeypatch.setattr(api, "_db_path", lambda: str(db))
    monkeypatch.setattr(api, "_bus", lambda *_a, **_k: bus)
    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: "20261229")
    monkeypatch.setattr(api, "_instrument", lambda *_a, **_k: ("TWSE", False, False, False, {}))
    import fugle_client as fc

    monkeypatch.setattr(fc, "WS_SUB_SOFT", 240)
    books = api._stream_books_plan()
    assert books == ["2330"]


def test_budget_file_ready_skips_scan_worker(tmp_path, monkeypatch):
    db = tmp_path / "scan.db"
    db.write_bytes(b"")
    day = "20261229"
    target = api._scanner_file(str(db), day)
    target.parent.mkdir(parents=True)
    payload = {
        "as_of_date": day,
        "candidates": [{"symbol": "2330", "setup_type": "WAVE_2_TO_3", "match_score": 7}],
        "exhaust_warnings": [],
    }
    target.write_text(json.dumps(payload), encoding="utf-8")
    calls = []
    monkeypatch.setattr(api, "SCAN_COMPUTE", lambda *a, **k: calls.append(("compute", a)) or payload)
    monkeypatch.setattr(api, "_start_scan", lambda *a, **k: calls.append(("start", a)) or "computing")
    monkeypatch.setattr(api, "_snapshot_rows", lambda *_a, **_k: [])
    code, body = api.scanner_view(day, db_path=str(db))
    assert code == 200 and body["status"] == "ready" and body["source"] == "precomputed"
    assert calls == []


def test_main_runner_atomic_budget_then_scanner_ready(tmp_path, monkeypatch):
    db = tmp_path / "m.db"
    sqlite3.connect(str(db)).close()
    day = "20261229"
    payload = {
        "as_of_date": day,
        "candidates": [{"symbol": "2408", "setup_type": "BREAKOUT_READY", "match_score": 5}],
        "exhaust_warnings": [],
    }
    runner = MainRunner.__new__(MainRunner)
    runner.db_path = str(db)
    runner._atomic_write_scanner_budget(day, payload)
    dest = tmp_path / "shadow_eval" / f"terminal_v2_scanner_{day}.json"
    assert dest.is_file()
    assert dest.with_name(dest.name + ".tmp").exists() is False
    loaded = json.loads(dest.read_text(encoding="utf-8"))
    assert loaded["as_of_date"] == day and loaded["candidates"][0]["symbol"] == "2408"
    calls = []
    monkeypatch.setattr(api, "_start_scan", lambda *a, **k: calls.append("start") or "computing")
    monkeypatch.setattr(api, "SCAN_COMPUTE", lambda *a, **k: calls.append("compute") or payload)
    monkeypatch.setattr(api, "_snapshot_rows", lambda *_a, **_k: [])
    code, body = api.scanner_view(day, db_path=str(db))
    assert code == 200 and body["status"] == "ready"
    assert calls == []


def test_main_runner_tug_eod_write_tmp(tmp_path, monkeypatch):
    db = tmp_path / "tug.db"
    sqlite3.connect(str(db)).close()
    runner = MainRunner.__new__(MainRunner)
    runner.db_path = str(db)
    monkeypatch.setattr(ledger, "list_watchlist_notes", lambda *_a, **_k: [{"symbol": "2330"}])
    monkeypatch.setattr(api, "_bus", lambda *_a, **_k: SimpleNamespace(
        lock=__import__("threading").Lock(), active={}, watch={},
    ))
    runner._persist_tug_eod_snapshots("20261229")
    snap = ledger.read_latest_tug_eod_snapshot(str(db), "2330")
    assert snap and snap["trade_date"] == "20261229" and snap["symbol"] == "2330"


def test_setup_scanner_regime_and_scan_use_connect_ro(tmp_path):
    db = tmp_path / "ro.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE index_daily(symbol TEXT, date TEXT, close REAL, ma20 REAL)")
    con.execute("INSERT INTO index_daily VALUES ('TWII','20261229',18000,17900)")
    con.execute(
        "CREATE TABLE daily_quotes(stock_id TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, "
        "volume REAL, foreign_net REAL, trust_net REAL, dealer_net REAL)"
    )
    con.commit()
    con.close()
    src_r = inspect.getsource(setup_scanner.regime_as_of)
    src_s = inspect.getsource(setup_scanner.scan_setup_candidates)
    assert "_connect_ro(" in src_r and "sqlite3.connect(db_path)" not in src_r
    assert "_connect_ro(" in src_s and "sqlite3.connect(db_path)" not in src_s
    ro_src = inspect.getsource(setup_scanner._connect_ro)
    assert "query_only=ON" in ro_src and "busy_timeout=5000" in ro_src and "mode=ro" in ro_src
    hits = []
    real = setup_scanner._connect_ro

    def wrap(path):
        hits.append(str(path))
        con2 = real(path)
        row = con2.execute("PRAGMA query_only").fetchone()
        assert row is not None and int(row[0]) == 1
        return con2

    setup_scanner._connect_ro = wrap  # type: ignore[method-assign]
    try:
        out = setup_scanner.regime_as_of(str(db), "20261229")
        assert out["twii_regime"] in ("bull", "neutral", "bear", "broken", "unavailable")
        try:
            setup_scanner.scan_setup_candidates(str(db), as_of_date="20261229")
        except sqlite3.OperationalError:
            pass
    finally:
        setup_scanner._connect_ro = real  # type: ignore[method-assign]
    assert hits


def test_n3_t4_rotate_out_excludes_advantages_and_shrink():
    down = [120 - i * 0.4 for i in range(60)]
    vols = [2000.0] * 50 + [400.0] * 10
    t4 = srb.build_stock_risk_brief(
        payload=_bars_payload(down, vols, direction="bear", primary="IMPULSE_BEAR", short=down[-1] + 8.0),
        industry_context={"flow_state_zh": "舊主流輪出", "chain_rotation_zh": "舊主流輪出", "flow_state": "rotate_out"},
    )
    assert t4["t_ladder"] == "T4"
    blob_adv = " ".join(t4["advantages"])
    blob_see = " ".join(t4["must_see"])
    assert "舊主流輪出" not in blob_adv
    assert "量縮對照" not in blob_see
    mild = [90 + i * 0.2 for i in range(60)]
    mild[-1] = 100.0
    t1 = srb.build_stock_risk_brief(
        payload=_bars_payload(mild, [2000.0] * 59 + [800.0], short=96.0, target=106.0, confirm=106.0, rr=1.6),
        industry_context={"flow_state_zh": "輪入", "chain_rotation_zh": "新主流輪入"},
        chip_context={"foreign_streak_days": 3},
    )
    assert t1["t_ladder"] in ("T1", "T2")
    assert any("新主流輪入" in a or "輪入" in a for a in t1["advantages"])
    assert any("量縮對照" in m for m in t1["must_see"])


def test_anti_patch_and_secrets():
    files = [
        ROOT / "terminal_v2_api.py",
        ROOT / "main_runner.py",
        ROOT / "setup_scanner.py",
        ROOT / "stock_risk_brief.py",
    ]
    blob = "\n".join(p.read_text(encoding="utf-8") for p in files)
    needle = "if symbol =" + "="
    assert needle not in blob
    assert "innerHTML" not in blob
    for word in BANNED:
        assert word not in blob
    assert "假勝率" not in blob
    assert "外資成本" not in blob and "投信成本" not in blob
    assert "sk-" not in blob and "TELEGRAM_BOT_TOKEN" not in blob
    for src in (
        inspect.getsource(api._finish_live_tick),
        inspect.getsource(api._shape_scanner),
        inspect.getsource(srb.build_stock_risk_brief),
        inspect.getsource(setup_scanner.regime_as_of),
        inspect.getsource(setup_scanner.scan_setup_candidates),
    ):
        assert "if symbol ==" not in src
        assert "if sid ==" not in src


def test_prod_db_untouched():
    if not PROD_DB.exists():
        pytest.skip("no local wayne_market.db in smoke-no-db")
    assert _INITIAL_PROD_DB_SHA is not None
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
