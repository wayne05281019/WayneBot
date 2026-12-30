# -*- coding: utf-8 -*-
"""PR 6D-1B：chart-payload 雙包 file: URI 根治＋頂欄 TX 日／夜盤。全離線／唯讀。"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

import terminal_v2_api as tv2
from wave_core_guard import _readonly_sqlite_uri, load_market_regime_context

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
APP = (ROOT / "static" / "terminal_v2_app.js").read_text(encoding="utf-8")
PROD_FILES = (
    ROOT / "wave_core_guard.py",
    ROOT / "terminal_v2_api.py",
    ROOT / "static" / "terminal_v2_app.js",
)
CLOSED = datetime(2026, 12, 26, 10, 0, tzinfo=tv2.TAIPEI)
NIGHT = datetime(2026, 12, 24, 16, 40, tzinfo=tv2.TAIPEI)
DAY = datetime(2026, 12, 24, 10, 0, tzinfo=tv2.TAIPEI)
CHOP_BANNER = "大盤震盪（波段偏弱・不擋反彈）"
SIDS = ("2395", "2330", "2408", "3704", "7717")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _overview_db(tmp_path):
    path = str(tmp_path / "ov.db")
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE index_daily(date, symbol, close, ma20);
        INSERT INTO index_daily VALUES
            ('20261223','TWII',28500,30000),
            ('20261224','TWII',29086.91,30000);
        CREATE TABLE futures_daily(date, symbol, session, contract_month, close, pct_change);
        INSERT INTO futures_daily VALUES
            ('20261224','TX','regular','202701',28900,1.2),
            ('20261224','TX','night','202701',28850,-0.2);
        CREATE TABLE us_overnight(as_of, payload);
        CREATE TABLE tw_holidays(ymd, kind);
        """
    )
    con.execute(
        "INSERT INTO us_overnight VALUES (?,?)",
        ("20261224", json.dumps({"sox_pct": -0.4, "us_session": "20261223"})),
    )
    con.commit()
    con.close()
    return path


def test_readonly_uri_path_and_file_uri_are_identical(tmp_path):
    path = _overview_db(tmp_path)
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    wrapped = tv2._ReadOnlyDB(path)
    from_path = load_market_regime_context(path)
    from_uri = load_market_regime_context(uri)
    from_ro = load_market_regime_context(wrapped)
    assert from_path == from_uri == from_ro
    assert from_path["twii_regime"] != "unavailable"
    assert from_uri["twii_regime"] == from_path["twii_regime"]
    assert _readonly_sqlite_uri(uri) == uri
    assert _readonly_sqlite_uri(uri).count("?mode=ro") == 1
    assert "file:file:" not in _readonly_sqlite_uri(uri)
    assert _readonly_sqlite_uri(wrapped).startswith("file:")
    assert "mode=ro" in _readonly_sqlite_uri(wrapped)


def test_tx_active_session_clock():
    assert tv2._tx_active_session({"tx_day": "open", "tx_night": "closed"}) == "regular"
    assert tv2._tx_active_session({"tx_day": "closed", "tx_night": "open"}) == "night"
    assert tv2._tx_active_session({"tx_day": "after", "tx_night": "closed"}) == "closed"
    assert tv2._tx_active_session({}) == "closed"


def test_market_overview_tx_regular_night_and_session(tmp_path, monkeypatch):
    path = _overview_db(tmp_path)
    monkeypatch.setattr(tv2, "_live_tx", lambda *a, **k: None)
    monkeypatch.setattr(tv2, "_live_index", lambda *a, **k: None)
    tv2._MISC_CACHE.clear()
    closed = tv2.market_overview_view(db_path=path, now=CLOSED)[1]
    assert closed["tx_active_session"] == "closed"
    assert closed["tx_regular"]["value"] == 28900
    assert closed["tx_night"]["value"] == 28850
    assert closed["tx_regular"]["pct_change"] == 1.2
    assert closed["tx_night"]["pct_change"] == -0.2
    assert closed["tx_regular"]["date"] == "20261224"
    assert closed["fields"]["tx_day"]["value"] == closed["tx_regular"]["value"]
    assert set(closed["fields"]) == {"taiex", "otc", "tx_day", "tx_night", "sox", "nasdaq", "tsm_adr", "tsmc"}
    tv2._MISC_CACHE.clear()
    night = tv2.market_overview_view(db_path=path, now=NIGHT)[1]
    assert night["tx_active_session"] == "night"
    assert night["clock"]["tx_day"] != "open"
    assert night["clock"]["tx_night"] == "open"
    tv2._MISC_CACHE.clear()
    day = tv2.market_overview_view(db_path=path, now=DAY)[1]
    assert day["tx_active_session"] == "regular"
    assert day["clock"]["tx_day"] == "open"
    tv2._MISC_CACHE.clear()


def test_frontend_tx_topbar_safe_tokens():
    assert "台指日" in APP and "台指夜" in APP
    assert "tx_regular" in APP and "tx_active_session" in APP
    assert "new Set(['regular', 'night', 'closed'])" in APP
    assert "safeToken(o.tx_active_session, TX_SESSIONS" in APP
    assert "innerHTML" not in APP
    assert "function safeToken" in APP


def test_anti_patch_negative_assertions():
    for path in PROD_FILES:
        src = path.read_text(encoding="utf-8")
        assert "if symbol ==" not in src
        assert "if sid ==" not in src
        assert 'mode="floor"' not in src
        assert "invalidation_separated_by_tick" not in src
        assert "/live/terminal" not in src
        assert 'git add .' not in src


def test_dynamic_db_sha256_readonly(tmp_path):
    path = Path(_overview_db(tmp_path))
    before = _sha256(path)
    load_market_regime_context(str(path))
    load_market_regime_context(Path(path).resolve().as_uri() + "?mode=ro")
    after = _sha256(path)
    assert len(before) == 64 and after == before


@pytest.mark.production_db
def test_chart_payload_readonly_uri_matches_overview():
    if not PROD_DB.is_file():
        pytest.skip("no production db")
    before = _sha256(PROD_DB)
    assert len(before) == 64
    path = str(PROD_DB)
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    ctx_path = load_market_regime_context(path)
    ctx_uri = load_market_regime_context(uri)
    ctx_ro = load_market_regime_context(tv2._ReadOnlyDB(path))
    assert ctx_path == ctx_uri == ctx_ro
    assert ctx_path["twii_regime"] != "unavailable"
    tv2._MISC_CACHE.clear()
    ov_code, overview = tv2.market_overview_view(db_path=path, now=CLOSED)
    assert ov_code == 200
    legal_macro = {"tailwind", "chop", "risk_off"}
    top = overview["macro_regime"]
    assert top in legal_macro
    assert overview["tx_regular"]["status"] != "missing" or overview["tx_night"]["status"] != "missing"
    assert overview["tx_active_session"] in {"regular", "night", "closed"}
    rows = []
    for sid in SIDS:
        code, data = tv2.chart_payload_view(
            sid, "60m", "close", as_of="20261224", db_path=path, now=CLOSED,
            cold_fetch=lambda *a, **k: False,
        )
        assert code == 200, sid
        header = (data.get("presentation") or {}).get("header") or {}
        banner = (data.get("presentation") or {}).get("regime_banner") or {}
        ctx = ((data.get("payload") or {}).get("meta") or {}).get("market_regime_context") or {}
        assert ctx.get("twii_regime") != "unavailable", sid
        chart_macro = header.get("market_regime", {}).get("macro_regime")
        assert chart_macro in legal_macro, sid
        assert chart_macro == top, sid
        assert header.get("market_regime", {}).get("label") not in (None, "大盤資料缺"), sid
        title = banner.get("title") or ""
        assert "大盤資料缺" not in title, sid
        if banner.get("code") in (None, "market_chop", "market_context"):
            assert title == CHOP_BANNER, sid
        rows.append((sid, header.get("market_regime", {}).get("macro_regime"), title or banner.get("code")))
    assert len(rows) == 5
    after = _sha256(PROD_DB)
    assert len(before) == 64 and after == before
