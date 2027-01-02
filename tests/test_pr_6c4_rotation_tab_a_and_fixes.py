# -*- coding: utf-8 -*-
"""PR 6C-4：輪動未噴獨立通道、補柱清量缺警語、選股抽屜 computing 輪詢與籌碼／風險單行收口。"""
from __future__ import annotations

import hashlib
import inspect
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import decision_card_signals
import screen_buckets
import setup_scanner
import terminal_v2_api as tv2
from setup_scanner import PUBLIC_FIELDS, SETUP_TYPES, scan_rotation_unfired_candidates, scan_setup_candidates

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
APP = (ROOT / "static" / "terminal_v2_app.js").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "terminal_v2.css").read_text(encoding="utf-8")
DAY = "20260320"
CHAIN = "測鏈甲"
BANNED = ("一線", "二線", "二三線", "機率", "勝率", "R/R", "0.618", "1.618")
FROZEN_TABS = (
    ("WAVE_2_TO_3", "2轉3"),
    ("WAVE_4_TO_5", "4轉5延伸"),
    ("BOTTOM_REBOUND", "落底反彈"),
    ("BREAKOUT_READY", "準備突破"),
)
FROZEN_PUBLIC = tuple(PUBLIC_FIELDS)
FROZEN_SETUPS = tuple(SETUP_TYPES)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fn(src: str, name: str) -> str:
    start = src.index(f"function {name}(")
    end = src.find("\n  function ", start + 1)
    return src[start:end if end > 0 else len(src)]


def _sessions(n: int, end: str = DAY) -> list:
    cur = datetime.strptime(end, "%Y%m%d")
    out = []
    while len(out) < n:
        if cur.weekday() < 5:
            out.append(cur.strftime("%Y%m%d"))
        cur -= timedelta(days=1)
    return list(reversed(out))


def _seed(path: Path, *, twii_pct: float = 1.0, extra: str = "") -> None:
    days = _sessions(40)
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE stock_universe (
            stock_id TEXT, stock_name TEXT, market_type TEXT, industry TEXT,
            asset_type TEXT, is_active INTEGER
        );
        CREATE TABLE daily_quotes (
            date TEXT, stock_id TEXT, open REAL, high REAL, low REAL, close REAL,
            volume REAL, foreign_net REAL, trust_net REAL, dealer_net REAL
        );
        CREATE TABLE index_daily (symbol TEXT, date TEXT, close REAL, ma20 REAL, pct_change REAL);
        CREATE TABLE sector_flow_daily (
            trade_date TEXT, chain TEXT, stock_count INTEGER, turnover_twd REAL,
            turnover_share REAL, share_ratio_5d REAL, adv_ratio REAL, excess_ret REAL,
            limit_up_count INTEGER, flow_state TEXT, streak_days INTEGER,
            heat_slope_3d REAL, counter_trend_ignite INTEGER, leader_symbol TEXT,
            leader_broken INTEGER, wash_dish_warning INTEGER, us_anchor_group TEXT,
            us_anchor_ret_3d REAL, updated_at TEXT
        );
        CREATE TABLE disposition_notices (stock_id TEXT, start_ymd TEXT, end_ymd TEXT);
        CREATE TABLE monthly_revenue (
            stock_id TEXT, yyyymm TEXT, yoy_pct REAL, mom_pct REAL, published_roc TEXT
        );
        CREATE TABLE quarterly_income (
            stock_id TEXT, year INTEGER, season INTEGER, operating_income REAL, net_income REAL, eps REAL,
            published_roc TEXT
        );
        CREATE TABLE stock_fine_industry (
            stock_id TEXT, chain TEXT, tags_json TEXT, cat_id TEXT, source TEXT, fetched_at TEXT
        );
        """
    )
    names = {
        "8801": "權甲", "8802": "權乙", "8803": "權丙", "8804": "漲停丁",
        "8805": "處置戊", "8806": "外資己", "8807": "乖離庚", "8808": "未噴辛", "8809": "備選壬",
    }
    vols = {
        "8801": 80000, "8802": 70000, "8803": 60000, "8804": 900,
        "8805": 900, "8806": 900, "8807": 900, "8808": 900, "8809": 850,
    }
    last_mult = {"8804": 1.10, "8807": 1.28, "8808": 1.01, "8809": 1.012}
    yoy_map = {"8808": 30.0}
    mom_map = {"8808": 8.0}
    for sid, name in names.items():
        con.execute(
            "INSERT INTO stock_universe VALUES (?,?,?,?,?,?)",
            (sid, name, "TW", CHAIN, "STOCK", 1),
        )
        con.execute(
            "INSERT INTO stock_fine_industry VALUES (?,?,?,?,?,?)",
            (sid, CHAIN, "[]", "", "test", ""),
        )
        for i, d in enumerate(days):
            last = d == DAY
            base = 100.0 + i * 0.05
            close = base * last_mult.get(sid, 1.0) if last else base
            cap = sid in {"8804", "8807"}
            high = close if last and cap else close + (0.2 if last else 0.4)
            low = base - 0.4
            foreign = 12.0 if sid in {"8806"} and i >= len(days) - 2 else ( -3.0 if last else 0.0)
            up_day = i % 3 != 0
            vol = vols[sid] * (1.4 if up_day else 0.5)
            con.execute(
                "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?)",
                (d, sid, base, high, low, close, vol, foreign, 0, 0),
            )
        for year, season in ((2024, 1), (2024, 2), (2024, 3), (2023, 4)):
            con.execute(
                "INSERT INTO quarterly_income VALUES (?,?,?,?,?,?,?)",
                (sid, year, season, 10.0, 8.0, 1.2, ""),
            )
        con.execute(
            "INSERT INTO monthly_revenue VALUES (?,?,?,?,?)",
            (sid, "202602", yoy_map.get(sid, 22.0), mom_map.get(sid, 5.5), ""),
        )
    prev = (datetime.strptime(DAY, "%Y%m%d") - timedelta(days=3)).strftime("%Y%m%d")
    con.execute("INSERT INTO index_daily VALUES ('TWII',?, 23000, 22800, ?)", (prev, 0.2))
    con.execute("INSERT INTO index_daily VALUES ('TWII',?, 23200, 22850, ?)", (DAY, twii_pct))
    con.execute(
        "INSERT INTO sector_flow_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (DAY, CHAIN, 9, 1e11, 0.04, 1.4, 0.65, 2.0, 0, "ignite", 3, 0.1, 0, "8801", 0, 0, "", None, ""),
    )
    con.execute("INSERT INTO disposition_notices VALUES ('8805', '20260301', '20260328')")
    if extra == "no_flow":
        con.execute("DELETE FROM sector_flow_daily")
    con.commit()
    con.close()


def test_rotation_unfired_hit_and_gates(tmp_path):
    db = tmp_path / "rot.db"
    _seed(db)
    rows = scan_rotation_unfired_candidates(str(db), as_of=DAY)
    assert rows, "正向應命中未噴標的"
    sids = [r["symbol"] for r in rows]
    assert "8808" in sids
    for blocked in ("8801", "8802", "8803", "8804", "8805", "8806", "8807"):
        assert blocked not in sids
    hit = rows[sids.index("8808")]
    assert hit["gate"] == "pit_verified"
    assert CHAIN in hit["summary"]
    assert "超額" in hit["summary"] and "乖離" in hit["summary"]
    assert "紅黑量比" in hit["summary"] and "防守參考" in hit["summary"]
    assert hit["rb_vol_ratio"] >= 1.15
    assert len(rows) <= 3

    crash = tmp_path / "crash.db"
    _seed(crash, twii_pct=-3.0)
    assert scan_rotation_unfired_candidates(str(crash), as_of=DAY) == []

    wide = tmp_path / "wide.db"
    _seed(wide, twii_pct=2.6)
    assert scan_rotation_unfired_candidates(str(wide), as_of=DAY) == []

    land = tmp_path / "land.db"
    _seed(land, twii_pct=-2.0)
    assert scan_rotation_unfired_candidates(str(land), as_of=DAY) == []


def test_rotation_filters_foreign_bias_leaders_and_frozen_contracts(tmp_path):
    db = tmp_path / "filt.db"
    _seed(db)
    rows = scan_rotation_unfired_candidates(str(db), as_of=DAY)
    sids = {r["symbol"] for r in rows}
    assert "8806" not in sids
    assert "8807" not in sids
    assert "8801" not in sids
    result = scan_setup_candidates(str(db), as_of_date=DAY, limit=4, per_setup_limit=2)
    assert "rotation_unfired" in result
    assert result["rotation_unfired_meta"]["gate"] == "pit_verified"
    assert tuple(SETUP_TYPES) == FROZEN_SETUPS
    assert tuple(PUBLIC_FIELDS) == FROZEN_PUBLIC
    src = inspect.getsource(setup_scanner.scan_setup_candidates)
    assert "leave_zero" not in src
    assert "golden_buy" not in src
    assert screen_buckets.BUCKET_TITLE["leave_zero"] == "剛離零"
    assert screen_buckets.BUCKET_TITLE["golden_buy"] == "還在零"
    assert inspect.getsource(decision_card_signals.leave_zero_from_quote_df)
    rot_src = inspect.getsource(setup_scanner.scan_rotation_unfired_candidates)
    for bad in BANNED:
        assert bad not in rot_src
    assert "query_only=ON" in inspect.getsource(setup_scanner._connect_ro)
    assert "mode=ro" in inspect.getsource(setup_scanner._connect_ro)


def test_shape_scanner_exposes_rotation_and_clears_vol_alerts():
    assert tuple(tv2.SCANNER_TABS) == FROZEN_TABS
    shaped = tv2._shape_scanner({
        "as_of_date": DAY,
        "candidates": [{"symbol": "8808", "setup_type": "WAVE_2_TO_3", "match_score": 7}],
        "exhaust_warnings": [],
        "rotation_unfired": [{"symbol": "8808", "gate": "pit_verified", "summary": "x"}],
        "rotation_unfired_meta": {"gate": "pit_verified", "note": "獨立通道"},
    }, status="ready", source="live_memory")
    assert "rotation_unfired" in shaped
    assert shaped["rotation_unfired"][0]["gate"] == "pit_verified"
    assert tuple(c for c, _ in tv2.SCANNER_TABS) == tuple(t["code"] for t in shaped["tab_labels"])
    assert "rotation_unfired" not in shaped["tabs"]
    bars = [
        {"trade_date": DAY, "timestamp": "2026-03-20 10:00", "volume": 40,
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
            "freshness_alerts": [
                {"code": "intraday_vol_low_coverage", "reason": "分 K 量缺，不計算覆蓋比"},
                {"code": "stale_daily", "reason": "日線落後", "recheck_required": True},
            ],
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
    out = tv2._refresh_after_minute_hydrate(payload)
    note = str((out["meta"].get("intraday_availability") or {}).get("vol_coverage_note") or "")
    assert "量缺" not in note
    alerts = out["meta"].get("freshness_alerts") or []
    assert not any(a.get("code") == "intraday_vol_low_coverage" for a in alerts)
    assert not any("分 K 量缺" in str(a.get("reason") or "") for a in alerts)
    assert any(a.get("code") == "stale_daily" for a in alerts)
    warns = tv2._health_warnings(out, "ok")
    assert not any("量缺" in str(w.get("text") or "") for w in warns)


def test_scanner_cold_start_triggers_background_no_json(tmp_path, monkeypatch):
    db = tmp_path / "scan.db"
    _seed(db)
    tv2.SCANNER_CACHE.clear()
    tv2._SCAN_STATE["running"].clear()
    tv2._SCAN_STATE["failed"].clear()
    gate = threading.Event()
    calls = []
    before = {p.name for p in db.parent.iterdir()}

    def compute(path, day):
        calls.append(day)
        gate.wait(3)
        return {
            "as_of_date": day,
            "candidates": [],
            "exhaust_warnings": [],
            "rotation_unfired": [{"symbol": "8808", "gate": "pit_verified"}],
        }

    monkeypatch.setattr(tv2, "SCAN_COMPUTE", compute)
    monkeypatch.setattr(tv2, "_snapshot_rows", lambda path, day: [])
    code, first = tv2.scanner_view(DAY, db_path=str(db))
    assert code == 200 and first["status"] == "computing"
    assert first.get("computing_eta_s") == 8
    assert "rotation_unfired" in first
    code, second = tv2.scanner_view(DAY, db_path=str(db))
    assert second["status"] == "computing"
    gate.set()
    deadline = time.monotonic() + 3
    while tv2._SCAN_STATE["running"] and time.monotonic() < deadline:
        time.sleep(0.02)
    assert calls == [DAY]
    after_names = {p.name for p in db.parent.iterdir()}
    assert after_names == before
    assert not (db.parent / "shadow_eval").exists()
    code, ready = tv2.scanner_view(DAY, db_path=str(db))
    assert code == 200 and ready["status"] == "ready"
    assert ready["rotation_unfired"][0]["symbol"] == "8808"
    src = inspect.getsource(tv2._scan_worker) + inspect.getsource(tv2.scanner_view)
    assert "write_text" not in src and "mkdir" not in src


def test_frontend_tab_poll_chip_risk_and_bans():
    drawer = _fn(APP, "drawer")
    csv_fn = _fn(APP, "scannerCsvText")
    chips = _fn(APP, "renderChipCtx")
    brief = _fn(APP, "renderRiskBrief")
    assert "rotation_unfired" in drawer and "輪動未噴（已驗證）" in drawer
    assert "rotation_unfired" in csv_fn and "輪動未噴（已驗證）" in csv_fn
    # 空態文案收進 SCAN_EMPTY：該鍵仍須含「狙擊空手」，且 drawer 依目前頁籤讀出並實際渲染。
    scan_empty = APP.split("const SCAN_EMPTY = {", 1)[1].split("};", 1)[0]
    unfired_empty = [ln for ln in scan_empty.splitlines() if ln.strip().startswith("rotation_unfired:")]
    assert len(unfired_empty) == 1 and "狙擊空手" in unfired_empty[0]
    assert "emptyTxt = SCAN_EMPTY[state.strategy]" in drawer
    assert "list.appendChild(el('div', 'elim', emptyTxt))" in drawer
    assert "scanPollTimer" in drawer and "clearTimeout(state.scanPollTimer)" in drawer
    assert "2500" in drawer and "scanPollLeft" in drawer
    assert "背景計算中" in drawer
    assert "｜as_of_date" not in chips
    assert "as_of_date" in chips
    assert "inst_10d" in chips and "margin_as_of" in chips
    assert "次日計畫" in brief
    assert "守 " in brief and "｜" in brief
    assert "776次日計畫" not in brief
    for banned in ("innerHTML", "insertAdjacentHTML", "document.write"):
        assert banned not in APP
    for word in BANNED:
        assert word not in APP
        assert word not in inspect.getsource(setup_scanner.scan_rotation_unfired_candidates)
        assert word not in inspect.getsource(tv2._refresh_after_minute_hydrate)
    for src in (
        inspect.getsource(setup_scanner.scan_rotation_unfired_candidates),
        inspect.getsource(tv2._shape_scanner),
        inspect.getsource(tv2.scanner_view),
        inspect.getsource(tv2._refresh_after_minute_hydrate),
    ):
        assert "if symbol ==" not in src
        assert "if sid ==" not in src
    assert len(tv2.STATIC_FILES) == 3


def test_chip_ctx_same_row_right_blocks_and_side_lock():
    chips = _fn(APP, "renderChipCtx")
    ten = _fn(APP, "chipTenRow")
    assert "chip-row-head" in chips
    assert "chip-line" in chips
    assert "chipTenRow(days, key)" in chips
    assert "chip-5" in ten
    assert "chip-detail" in chips and "chip-detail" in ten
    assert "justify-content: space-between" in CSS
    assert "font-variant-numeric: tabular-nums" in CSS
    assert "flex-shrink: 0" in CSS
    assert "display: inline-flex" in CSS
    assert "max-height: min(100%, 675px)" in CSS
    mobile = CSS[CSS.index("@media (max-width:768px)"):]
    assert ".chip-cell { min-height:44px" in mobile.replace("min-height: 44px", "min-height:44px")
    assert "innerHTML" not in APP
    for word in BANNED:
        assert word not in APP
        assert word not in CSS


def test_rotation_members_use_fine_chain_not_coarse_industry(tmp_path):
    db = tmp_path / "fine.db"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE stock_universe (
            stock_id TEXT, stock_name TEXT, market_type TEXT, industry TEXT,
            asset_type TEXT, is_active INTEGER
        );
        CREATE TABLE stock_fine_industry (
            stock_id TEXT, chain TEXT, tags_json TEXT, cat_id TEXT, source TEXT, fetched_at TEXT
        );
        CREATE TABLE daily_quotes (stock_id TEXT, date TEXT, stock_name TEXT, market TEXT);
        """
    )
    chain = "電子中游-金屬製品"
    con.execute(
        "INSERT INTO stock_universe VALUES (?,?,?,?,?,?)",
        ("2059", "川湖", "TW", "電子零組件業", "STOCK", 1),
    )
    con.execute(
        "INSERT INTO stock_fine_industry VALUES (?,?,?,?,?,?)",
        ("2059", chain, "[]", "", "test", ""),
    )
    con.execute("INSERT INTO daily_quotes VALUES (?,?,?,?)", ("2059", "20261228", "川湖", "TW"))
    con.commit()
    con.close()
    uri = db.resolve().as_uri() + "?mode=ro"
    ro = sqlite3.connect(uri, uri=True)
    try:
        ro.execute("PRAGMA query_only=ON")
        got = setup_scanner._rotation_members(ro, [chain])
    finally:
        ro.close()
    assert [row["symbol"] for row in got[chain]] == ["2059"]
    assert got[chain][0]["name"] == "川湖"


def test_rotation_members_fallback_without_fine_table(tmp_path):
    db = tmp_path / "nofine.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE stock_universe (stock_id, stock_name, market_type, industry, asset_type, is_active)"
    )
    con.execute(
        "INSERT INTO stock_universe VALUES (?,?,?,?,?,?)",
        ("8808", "未噴辛", "TW", CHAIN, "STOCK", 1),
    )
    con.commit()
    con.close()
    uri = db.resolve().as_uri() + "?mode=ro"
    ro = sqlite3.connect(uri, uri=True)
    try:
        ro.execute("PRAGMA query_only=ON")
        got = setup_scanner._rotation_members(ro, [CHAIN])
    finally:
        ro.close()
    assert [row["symbol"] for row in got[CHAIN]] == ["8808"]


def test_rotation_fundamentals_pit_publish_gates(tmp_path):
    db = tmp_path / "pit.db"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE monthly_revenue (
            stock_id TEXT, yyyymm TEXT, yoy_pct REAL, mom_pct REAL, published_roc TEXT
        );
        CREATE TABLE quarterly_income (
            stock_id TEXT, year INTEGER, season INTEGER, operating_income REAL,
            net_income REAL, eps REAL, published_roc TEXT
        );
        """
    )
    con.execute(
        "INSERT INTO monthly_revenue VALUES (?,?,?,?,?)",
        ("2059", "202611", 40.0, 9.0, "1151217"),
    )
    con.execute(
        "INSERT INTO monthly_revenue VALUES (?,?,?,?,?)",
        ("2060", "202611", 21.0, 6.0, ""),
    )
    for year, season in ((2026, 3), (2025, 4), (2025, 3), (2025, 2)):
        con.execute(
            "INSERT INTO quarterly_income VALUES (?,?,?,?,?,?,?)",
            ("2070", year, season, 10.0, 8.0, 1.2, ""),
        )
    con.commit()
    con.close()
    uri = db.resolve().as_uri() + "?mode=ro"
    ro = sqlite3.connect(uri, uri=True)
    try:
        ro.execute("PRAGMA query_only=ON")
        early = setup_scanner._rotation_fundamentals(ro, "20261210", ["2059", "2060"])
        late = setup_scanner._rotation_fundamentals(ro, "20261218", ["2059", "2060"])
        statute_day = setup_scanner._rotation_fundamentals(ro, "20261209", ["2060"])
        q_early = setup_scanner._rotation_fundamentals(ro, "20261113", ["2070"])
        q_ok = setup_scanner._rotation_fundamentals(ro, "20261114", ["2070"])
    finally:
        ro.close()
    assert early["2059"]["yoy"] is None and early["2059"]["mom"] is None
    assert late["2059"]["yoy"] == 40.0 and late["2059"]["mom"] == 9.0
    assert statute_day["2060"]["yoy"] is None
    assert early["2060"]["yoy"] == 21.0
    assert setup_scanner._monthly_statutory_ymd("202611") == "20261210"
    src = inspect.getsource(setup_scanner._rotation_fundamentals)
    assert "published_roc" in src
    assert setup_scanner._quarter_statutory_ymd(2026, 3) == "20261114"
    assert q_early["2070"]["eps_ok"] is False
    assert q_ok["2070"]["eps_ok"] is True


@pytest.mark.production_db
def test_prod_db_hash_unchanged_readonly():
    if not PROD_DB.is_file():
        pytest.skip("無正式庫")
    before = _sha256(PROD_DB)
    uri = PROD_DB.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        con.execute("PRAGMA query_only=ON")
        con.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    finally:
        con.close()
    after = _sha256(PROD_DB)
    assert after == before
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
