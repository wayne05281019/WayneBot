# -*- coding: utf-8 -*-
"""PR 6D-3L-1：融合主線移出 90 日回補、單核主圖併發上限、拔除滑過預熱。零寫正式庫。"""
from __future__ import annotations

import hashlib
import inspect
import io
import json
import shutil
import sqlite3
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pytest

import chips
import terminal_v2_api as api
from chips import _chip_nonzero, apply_chips_to_quotes, backfill_chips
from main_runner import MainRunner
from test_phase4a_terminal_v2 import _payload
from test_pr_6d2c_frontend_cockpit_ux import _fn

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
APP = (ROOT / "static" / "terminal_v2_app.js").read_text(encoding="utf-8")
AFTER_NOW = datetime(2026, 12, 31, 17, 5, tzinfo=api.TAIPEI)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.is_file() else None


@pytest.fixture(autouse=True)
def _reset_payload():
    api.PAYLOAD_CACHE.clear()
    yield
    api.PAYLOAD_CACHE.clear()


def _mini_quotes(tmp_path, name="chips.db"):
    path = tmp_path / name
    con = sqlite3.connect(path)
    con.execute(
        """CREATE TABLE daily_quotes (
            date TEXT, stock_id TEXT, stock_name TEXT, market TEXT,
            open REAL, high REAL, low REAL, close REAL, volume REAL,
            foreign_net REAL, trust_net REAL, dealer_net REAL
        )"""
    )
    return str(path), con


def test_chip_nonzero_query_does_not_scan_with_replace_date():
    src = inspect.getsource(_chip_nonzero)
    assert "replace(date" not in src
    assert "date IN" in src


def test_backfill_chips_respects_max_dates(tmp_path, monkeypatch):
    path, con = _mini_quotes(tmp_path)
    for i, day in enumerate(("20261230", "20261229", "20261226", "20261225", "20261224")):
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (day, f"{i:04d}", "x", "TW", 1, 1, 1, 1, 10, 0, 0, 0),
        )
    con.commit()
    con.close()
    calls: list[str] = []

    def _fake_update(_path, day, session=None, **kwargs):
        calls.append(str(day))
        return 2

    monkeypatch.setattr(chips, "update_chips_for_date", _fake_update)
    monkeypatch.setattr("money_flow.recompute_sector_flow", lambda *a, **k: 0)
    monkeypatch.setattr("money_flow.sector_flow_missing_dates", lambda *a, **k: [])
    out = backfill_chips(path, days=10, sleep_s=0, skip_filled=True, max_dates=2)
    assert calls == ["20261230", "20261229"]
    assert out["fetched_n"] == 2
    assert out["deferred_n"] >= 3


def test_apply_chips_writes_inst_detail_same_commit(tmp_path):
    path, con = _mini_quotes(tmp_path)
    con.execute(
        """CREATE TABLE daily_inst_detail (
            date TEXT NOT NULL, stock_id TEXT NOT NULL,
            foreign_buy REAL, foreign_sell REAL, foreign_net REAL,
            trust_buy REAL, trust_sell REAL, trust_net REAL,
            dealer_buy REAL, dealer_sell REAL, dealer_net REAL,
            source TEXT, updated_at TEXT, PRIMARY KEY(date, stock_id)
        )"""
    )
    con.execute(
        "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ("20261230", "2330", "台積電", "TW", 1, 1, 1, 1, 10, 0, 0, 0),
    )
    con.commit()
    con.close()
    n = apply_chips_to_quotes(
        path,
        "20261230",
        {
            "2330": {
                "foreign_net": 10,
                "trust_net": 2,
                "dealer_net": 1,
                "foreign_buy": 20,
                "foreign_sell": 10,
                "trust_buy": 3,
                "trust_sell": 1,
                "dealer_buy": 2,
                "dealer_sell": 1,
                "source": "t86",
            }
        },
    )
    assert n >= 1
    con = sqlite3.connect(path)
    quote = con.execute(
        "SELECT foreign_net, trust_net, dealer_net FROM daily_quotes WHERE stock_id='2330'"
    ).fetchone()
    detail = con.execute(
        "SELECT foreign_net, trust_net, dealer_net, date FROM daily_inst_detail WHERE stock_id='2330'"
    ).fetchone()
    con.close()
    assert quote == (10, 2, 1)
    assert detail[:3] == (10, 2, 1)
    assert str(detail[3]).replace("-", "") == "20261230"


def test_fuse_critical_path_defers_90d_backfill():
    daily = inspect.getsource(MainRunner.run_daily_increment)
    assert "backfill_chips(" not in daily
    assert "rebake_share_as_lot_chip_dates" not in daily
    job = inspect.getsource(MainRunner.run_increment_job)
    assert "_spawn_chip_history_sidecar" in job
    assert "spawn_chip_sidecar = True" in job
    fuse_done = job.index("盤後融合完畢")
    spawn = job.index("spawn_chip_sidecar = True")
    assert spawn > fuse_done
    side = inspect.getsource(MainRunner._run_chip_history_sidecar)
    assert "max_dates=5" in side
    assert "backfill_chips(" in side
    assert "rebake_share_as_lot_chip_dates" in side


def test_payload_global_slots_third_symbol_busy_same_symbol_shares(tmp_path, monkeypatch):
    path = str(tmp_path / "pay.db")
    sqlite3.connect(path).close()
    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: "20261230")
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_PAYLOAD_COMPUTE_WAIT_S", 0.25)
    block = threading.Event()
    entered = threading.Event()
    hold_n = {"n": 0}
    hold_lock = threading.Lock()

    def build(sid, *_a):
        with hold_lock:
            hold_n["n"] += 1
            if hold_n["n"] >= 2:
                entered.set()
        assert block.wait(8)
        body = _payload()
        body["meta"]["symbol"] = sid
        return body

    def load(sid, builder=build):
        return api.chart_payload_view(
            sid, "60m", "close", as_of="20261230", db_path=path, now=AFTER_NOW,
            builder=builder, cold_fetch=lambda *_a: False,
        )

    with ThreadPoolExecutor(2) as pool:
        first = [pool.submit(load, "1111"), pool.submit(load, "2222")]
        assert entered.wait(4)
        code3, body3 = load("3333")
        assert code3 == 503
        assert body3["error"] == "busy_timeout"
        assert "不是查無" in body3.get("message", "")
        block.set()
        out1 = first[0].result(timeout=5)
        out2 = first[1].result(timeout=5)
    assert out1[0] == 200 and out2[0] == 200
    t0 = time.monotonic()
    code_hit, body_hit = load("1111")
    assert code_hit == 200 and body_hit["payload"]["meta"]["symbol"] == "1111"
    assert time.monotonic() - t0 < 0.5

    api.PAYLOAD_CACHE.clear()
    calls = []

    def once(*_a):
        calls.append(1)
        return _payload()

    with ThreadPoolExecutor(4) as pool:
        rows = list(
            pool.map(
                lambda _i: load("4444", builder=once),
                range(4),
            )
        )
    assert [r[0] for r in rows] == [200] * 4
    assert len(calls) == 1


def test_watchlist_after_hours_busy_falls_back_not_blank(tmp_path, monkeypatch):
    path, con = _mini_quotes(tmp_path, "watch.db")
    con.execute(
        "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ("20261230", "5388", "中磊", "TW", 80, 82, 79, 81, 10, 0, 0, 0),
    )
    con.commit()
    con.close()
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: True)
    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: "20261230")
    monkeypatch.setattr(api, "_instrument", lambda *_a, **_k: ("TWSE", False, False, False, {}))
    monkeypatch.setattr(api, "_watch_chip_snapshot", lambda *_a, **_k: {})
    monkeypatch.setattr(api, "_watch_levels", lambda *_a, **_k: {})
    code, body = api.watchlist_quotes_view("5388", db_path=path, now=AFTER_NOW)
    assert code == 200
    row = body["quotes"][0]
    assert row["symbol"] == "5388"
    assert row.get("price") not in (None, "")
    assert float(row["price"]) == 81
    assert row["quote_freshness"] in {"official_close", "last_ok"}


def test_yahoo_otc_index_no_twoii_and_static_js_nocache():
    src = inspect.getsource(api._yahoo_minutes)
    assert "%5ETWOII" not in src
    assert "%5ETWO" not in src
    assert "%5ETWII" in src
    h = type("H", (), {})()
    h.path = "/terminal-v2/static/terminal_v2_app.js"
    h.headers = {"Accept-Encoding": ""}
    h.code = None
    h.sent = {}
    h.wfile = io.BytesIO()
    h.send_response = lambda code: setattr(h, "code", code)
    h.send_header = lambda k, v: h.sent.__setitem__(k, v)
    h.end_headers = lambda: None
    api.handle_request(h, "/terminal-v2/static/terminal_v2_app.js")
    assert h.code == 200
    assert h.sent["Cache-Control"] == "no-cache"


def test_frontend_no_hover_warmup_busy_timeout_official_close_index_skip():
    node = shutil.which("node")
    if node:
        out = subprocess.run(
            [node, "--check", str(ROOT / "static" / "terminal_v2_app.js")],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert out.returncode == 0, out.stderr
    warm = _fn(APP, "warm")
    assert "chart-payload" not in warm
    assert "function warm(sid)" in warm
    load = _fn(APP, "load")
    assert "busy_timeout" in load
    assert "系統忙碌中，請稍後點重試" in load
    assert "查無完整行情" in load
    assert "no_data" in load
    reject = _fn(APP, "shouldRejectIncomingLive")
    assert "official_close" in reject
    apply_lock = _fn(APP, "applyLiveQuoteLock")
    assert "official_close" in apply_lock
    assert "liveQuoteLock.delete(sid)" in apply_lock
    val = _fn(APP, "loadValuation")
    book = _fn(APP, "loadBook")
    assert "isIndexSid(sid)" in val
    assert "isIndexSid(sid)" in book
    assert "'/api/v2/valuation?symbol='" in val
    assert "'/api/v2/orderbook?symbol=' + encodeURIComponent(sid)" in book
    assert "指數無個股估值" in APP
    assert "指數無個股五檔" in APP
    assert "INDEX_SIDS" in APP


def test_anti_patch_and_prod_db_untouched():
    for rel in (
        "chips.py",
        "main_runner.py",
        "terminal_v2_api.py",
        "static/terminal_v2_app.js",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8")
        banned_mode = "mode=" + '"floor"'
        assert banned_mode not in text
        assert "invalidation_separated_by_tick" not in text
    assert "if sid ==" not in inspect.getsource(_chip_nonzero)
    if _INITIAL_PROD_DB_SHA is None or not PROD_DB.is_file():
        pytest.skip("本機沒有正式庫")
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
