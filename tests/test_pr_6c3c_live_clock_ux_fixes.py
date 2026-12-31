# -*- coding: utf-8 -*-
"""PR 6C-3C：頂欄產業膠囊、台北時鐘、美股 Yahoo 60s 快取與畫面矛盾根修。tmp_path＋mock，零外網、不寫本機庫。"""
from __future__ import annotations

import hashlib
import inspect
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

import terminal_v2_api as api

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "static" / "terminal_v2.html").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "terminal_v2.css").read_text(encoding="utf-8")
APP = (ROOT / "static" / "terminal_v2_app.js").read_text(encoding="utf-8")
CANVAS = (ROOT / "static" / "terminal_v2_canvas.js").read_text(encoding="utf-8")
FRONT = HTML + CSS + APP
PROD_DB = ROOT / "data" / "wayne_market.db"
STOCK = "SIDAA"
DAY = "20261224"
BANNED = (
    "機率", "勝率", "R/R", "一線", "二線", "0.618", "1.618",
    "啟動條件未具備",
)
CHIP_KEYS = (
    "as_of_date", "foreign", "trust", "dealer", "_1d", "_5d",
    "margin_bal", "margin_delta_5d", "inst_as_of", "margin_as_of", "margin_stale",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


@pytest.fixture(scope="module")
def prod_db_sha_before():
    if not PROD_DB.is_file():
        return None
    return _sha256(PROD_DB)


@pytest.fixture(scope="module", autouse=True)
def _assert_prod_db_unchanged(prod_db_sha_before):
    yield
    if prod_db_sha_before is None:
        return
    assert _sha256(PROD_DB) == prod_db_sha_before


def _fn(src: str, name: str) -> str:
    start = src.index(f"function {name}(")
    end = src.find("\n  function ", start + 1)
    return src[start:end if end > 0 else len(src)]


def _overview_db(tmp_path):
    path = str(tmp_path / "ov6c3c.db")
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE index_daily(date, symbol, close, ma20);
        INSERT INTO index_daily VALUES
            ('20261223','TWII',28500,30000),
            ('20261224','TWII',29086.91,30000),
            ('20261223','SOX',4800,4900),
            ('20261224','SOX',5000,4900),
            ('20261223','IXIC',19000,19100),
            ('20261224','IXIC',19200,19100);
        CREATE TABLE futures_daily(date, symbol, session, contract_month, close, pct_change);
        INSERT INTO futures_daily VALUES
            ('20261224','TX','regular','202701',28900,1.2),
            ('20261224','TX','night','202701',28850,-0.2);
        CREATE TABLE us_overnight(as_of, payload);
        CREATE TABLE tw_holidays(ymd, kind);
        CREATE TABLE stock_universe(stock_id, stock_name, market_type, is_active, asset_type);
        INSERT INTO stock_universe VALUES ('SIDAA','測股甲','TW',1,'STOCK');
        CREATE TABLE daily_quotes(stock_id, date, market, stock_name, close, volume);
        """
    )
    con.execute(
        "INSERT INTO us_overnight VALUES (?,?)",
        ("20261224", json.dumps({
            "sox_px": 5010, "sox_pct": -0.4, "ixic_px": 19100, "ixic_pct": 0.2,
            "us_session": "20261224", "us_phase": "close",
        })),
    )
    con.commit()
    con.close()
    return path


@pytest.fixture
def ov_db(tmp_path, monkeypatch):
    path = _overview_db(tmp_path)
    snap = Path(path).read_bytes()
    monkeypatch.setattr(api, "_db_path", lambda: path)
    monkeypatch.setattr(api, "_live_tx", lambda *a, **k: None)
    monkeypatch.setattr(api, "_live_index", lambda *a, **k: None)
    monkeypatch.setattr(api, "_live_stock", lambda *a, **k: None)
    api._MISC_CACHE.clear()
    api._US_LIVE.update({"mono": 0.0, "quotes": None})
    yield path, snap
    assert Path(path).read_bytes() == snap
    api._MISC_CACHE.clear()
    api._US_LIVE.update({"mono": 0.0, "quotes": None})


def test_us_live_yahoo_cache_success_and_timeout_fallback(ov_db, monkeypatch):
    path, _snap = ov_db
    calls = {"n": 0}

    def fetch():
        calls["n"] += 1
        return {
            "sox": api._field(5123.4, 1.1, "20261228", "yahoo", "live", live=True),
            "nasdaq": api._field(20100.0, 0.5, "20261228", "yahoo", "live", live=True),
        }

    monkeypatch.setattr(api, "_fetch_yahoo_us_index_quotes", fetch)
    clock = {"us": "open"}
    first = api._live_us_index_quote(clock)
    second = api._live_us_index_quote(clock)
    assert first["sox"]["live"] is True
    assert first["nasdaq"]["value"] == 20100.0
    assert second["sox"]["date"] == "20261228"
    assert calls["n"] == 1

    def boom():
        raise TimeoutError("yahoo timeout")

    api._US_LIVE.update({"mono": 0.0, "quotes": None})
    monkeypatch.setattr(api, "_fetch_yahoo_us_index_quotes", boom)
    empty = api._live_us_index_quote(clock)
    assert empty == {}

    monkeypatch.setattr(api, "_live_us_index_quote", lambda *_a, **_k: {})
    api._MISC_CACHE.clear()
    closed = datetime(2026, 12, 26, 10, 0, tzinfo=api.TAIPEI)
    code, data = api.market_overview_view(db_path=path, now=closed)
    assert code == 200
    assert set(data["fields"]) == {"taiex", "otc", "tx_day", "tx_night", "sox", "nasdaq", "tsm_adr", "tsmc"}
    assert data["tx_active_session"] in {"regular", "night", "closed"}
    assert data["fields"]["sox"]["live"] is False
    assert data["fields"]["sox"]["date"]


def test_us_live_skipped_when_us_closed(monkeypatch):
    seen = {"n": 0}

    def fetch():
        seen["n"] += 1
        raise AssertionError("closed session must not hit Yahoo")

    monkeypatch.setattr(api, "_fetch_yahoo_us_index_quotes", fetch)
    api._US_LIVE.update({"mono": 0.0, "quotes": None})
    assert api._live_us_index_quote({"us": "closed"}) == {}
    assert api._live_us_index_quote({"us": "after"}) == {}
    assert seen["n"] == 0


def test_hydrate_clears_stale_vol_missing_note():
    bars = [
        {"trade_date": DAY, "timestamp": "2026-12-24 10:00", "volume": 40,
         "ohlc_raw": {"o": 10, "h": 11, "l": 9, "c": 10.5},
         "ohlc_adj": {"o": 10, "h": 11, "l": 9, "c": 10.5}}
        for _ in range(20)
    ]
    payload = {
        "meta": {
            "as_of_date": DAY,
            "latest_daily_date": DAY,
            "is_liquidity_frozen": False,
            "is_disposition": False,
            "intraday_availability": {
                "intraday_vol_reliable": False,
                "vol_coverage_note": "分 K 量缺，不計算覆蓋比",
                "daily_vol_raw": 800,
            },
        },
        "verdict": {"direction": "bull", "primary_code": "IMPULSE_BULL", "match_status": "watching"},
        "bars_daily": [{"trade_date": DAY, "volume": 800,
                        "ohlc_raw": {"o": 10, "h": 11, "l": 9, "c": 10.5},
                        "ohlc_adj": {"o": 10, "h": 11, "l": 9, "c": 10.5}}],
        "bars_60m": bars,
        "bars_30m": bars,
        "bars_15m": [],
        "overlay_segments": [],
        "structure_observations": {},
        "holding_view": {},
    }
    out = api._refresh_after_minute_hydrate(payload)
    note = str((out["meta"].get("intraday_availability") or {}).get("vol_coverage_note") or "")
    assert "量缺" not in note
    assert out["meta"]["intraday_availability"]["intraday_vol_reliable"] is True
    warns = api._health_warnings(out, "ok")
    assert not any("量缺" in str(w.get("text") or "") for w in warns)


def test_heatmap_cluster_names_from_universe(ov_db, monkeypatch):
    path, _snap = ov_db

    def fake_payload(*_a, **_k):
        return {
            "ok": True,
            "as_of": DAY,
            "macro_regime": "chop",
            "default_tab": "buildup",
            "source": "on_the_fly_ro",
            "tabs": {k: [] for k in ("buildup", "ignite", "safe_haven", "rotate_out")},
            "all_chains": [],
            "counter_clusters": [{
                "chain": "網通", "kind": "strong", "n": 1, "symbols": [STOCK],
            }],
            "counts": {"buildup": 0, "ignite": 0, "safe_haven": 0, "rotate_out": 0},
            "note": "x",
        }

    monkeypatch.setattr("sector_flow_ledger.build_sector_heatmap_payload", fake_payload)
    code, data = api.sector_heatmap_view(as_of=DAY, db_path=path, macro_regime="chop")
    assert code == 200
    assert data["cluster_names"][STOCK] == "測股甲"
    heat = _fn(APP, "renderHeat")
    assert "cluster_names" in heat
    assert "stockLabel(sid" in heat


def test_frontend_contracts_clock_capsule_tick_and_chip():
    assert 'id="hdr-chain"' in HTML
    assert 'id="hdr-clock"' in HTML
    assert HTML.index("</header>") < HTML.index('id="idx-strip"') < HTML.index('<main id="pages">')
    topbar = HTML[HTML.index('id="topbar"'):HTML.index("</header>")]
    assert 'id="hdr-regime"' not in topbar
    assert HTML.index('id="idx-strip"') < HTML.index('id="hdr-clock"') < HTML.index('id="hdr-regime"')
    assert "height: 30px" in CSS
    assert "#idx-strip { order:3;" in CSS
    assert "clamp(400px, 28%, 430px)" in CSS
    assert "max-height: min(100%, 675px)" in CSS
    heat_html = HTML[HTML.index('id="page-heat"'): HTML.index('id="m-pages"')]
    assert "<canvas" not in heat_html
    hdr = _fn(APP, "renderHeader")
    assert "hdr-chain" in hdr and "chainShort" in hdr and "showPage('heat')" in APP
    card3 = _fn(APP, "renderCard3")
    assert "chain_rotation_zh" in card3
    assert "value += '｜'" not in card3
    ind = _fn(APP, "renderIndustryCtx")
    assert "chain_rotation_zh" in ind
    clock = _fn(APP, "tickTaipeiClock")
    assert "Asia/Taipei" in clock and "台北 " in clock
    ov = _fn(APP, "startOverviewTimer")
    assert "60000" in ov
    vis = _fn(APP, "onVisibility")
    assert "overviewTimer" in vis and "document.hidden" in vis
    assert "skip_polling" in _fn(APP, "startOverviewTimer") or "overviewTimer" in APP
    idx = _fn(APP, "renderIndexList")
    assert "f.live" in idx and "●" in idx
    card2 = _fn(APP, "renderCard2")
    ratios = _fn(APP, "ratios")
    assert "未觸價" in card2 and "未觸價" in ratios
    assert "已達標" in ratios
    assert "rr-ok" in ratios and "rr-weak" in ratios
    assert "rr_pass_1_5" not in ratios
    load = _fn(APP, "load")
    assert "maybeAutoSubwaveTf" in load
    auto = _fn(APP, "maybeAutoSubwaveTf")
    assert "subwave_tf" in auto and "30m" in auto and "15m" in auto
    assert "function twTick(" in APP
    tick = _fn(APP, "twTick")
    assert "0.01" in tick and "0.05" in tick and "0.1" in tick
    brief = _fn(APP, "renderRiskBrief")
    assert "次日計畫" in brief and "今日檢核" in brief
    assert ".title" in brief or "rrLine.title" in brief
    chips = _fn(APP, "renderChipCtx")
    for key in CHIP_KEYS:
        assert key in chips, key
    assert "成本" not in chips
    assert "長線位階：中低" in chips
    assert "chip-up" in chips and "chip-dn" in chips
    act = _fn(APP, "actionState")
    assert "高乖離留意｜守防守價" in act
    tug = _fn(APP, "renderTug")
    assert "百萬大單未訂閱" in tug
    assert "why + '／百萬大單未訂閱'" not in tug
    poll = APP[APP.index("async function pollLive"):APP.index("function onVisibility")]
    assert "h.volume" in poll
    assert "setInterval(tickTaipeiClock, 1000)" in APP
    for banned in ("innerHTML", "insertAdjacentHTML", "document.write"):
        assert banned not in APP and banned not in HTML
    for word in BANNED:
        assert word not in FRONT, word
    assert not re.findall(r"""['"`][0-9]{4}['"`]""", APP)
    assert not re.findall(r"""['"`][0-9]{4}['"`]""", HTML)
    assert not re.findall(r"""['"`][0-9]{4}['"`]""", Path(__file__).read_text(encoding="utf-8"))
    assert set(api.STATIC_FILES) == {
        "terminal_v2.css",
        "terminal_v2_canvas.js",
        "terminal_v2_app.js",
    }
    assert len(api.STATIC_FILES) == 3
    assert "cluster_names" in inspect.getsource(api.sector_heatmap_view)
    assert "_live_us_index_quote" in inspect.getsource(api.market_overview_view)
    assert api._US_LIVE_TTL_S == 60.0


def test_targets_backend_keeps_reached_contract():
    src = inspect.getsource(api._targets_view)
    assert '"已達標" if status == "reached" else "未達"' in src or "已達標" in src
    assert "status" in src


def test_prod_db_untouched_and_no_us_anchor_cache(prod_db_sha_before):
    if prod_db_sha_before is not None:
        assert _sha256(PROD_DB) == prod_db_sha_before
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
