# -*- coding: utf-8 -*-
"""PR 6C-3B：選股抽屜梯隊／CSV、自選白話分級與快標、熱力圖跳色。tmp_path＋mock，零外網、不寫本機庫。"""
from __future__ import annotations

import hashlib
import inspect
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
WATCH_KEYS = {"symbol", "name", "live_status", "trigger_state", "distances", "session_confirm_note"}
NEW_KEYS = {
    "confirm_px", "defense_px", "invalidation_px", "direction", "overheat_blocked",
    "below_ma60", "inst_5d", "pe",
}
BANNED = (
    "機率", "勝率", "R/R", "一線", "二線", "0.618", "1.618", "rr_ratio =",
    "啟動條件未具備", "persist=True", "/live/terminal", "16:30", "fuse_end", "fugle_client",
)
STOCK = "SIDAA"
ETF = "SIDET"
IDX = "TWII"
NOW = datetime(2025, 3, 13, 10, 1, tzinfo=api.TAIPEI)
AS_OF = str(2025 * 10000 + 313)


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


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = str(tmp_path / "pr6c3b.db")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE stock_universe(stock_id,stock_name,market_type,is_active,asset_type)")
    con.executemany(
        "INSERT INTO stock_universe VALUES(?,?,?,1,?)",
        [(STOCK, "測股甲", "TW", "STOCK"), (ETF, "測股乙", "TW", "ETF")],
    )
    con.execute(
        "CREATE TABLE daily_quotes(stock_id, date, market, stock_name, close, foreign_net, trust_net, dealer_net)"
    )
    days = [str(20250101 + i) for i in range(60)]
    rows = []
    for i, day in enumerate(days):
        close_a = 50.0 if i == 59 else 100.0
        fn, tn, dn = (None, None, None)
        if i >= 55:
            fn, tn, dn = (10, 0, 0)
        rows.append((STOCK, day, "TW", "測股甲", close_a, fn, tn, dn))
        rows.append((ETF, day, "TW", "測股乙", 40.0, 1, 1, 1))
    con.executemany("INSERT INTO daily_quotes VALUES(?,?,?,?,?,?,?,?)", rows)
    con.execute("CREATE TABLE daily_valuation(stock_id, date, pe, pb, dividend_yield, source)")
    con.executemany(
        "INSERT INTO daily_valuation VALUES(?,?,?,?,?,?)",
        [
            (STOCK, days[-1], 18.5, 1.0, 0.0, "bwibbu"),
            (ETF, days[-1], 22.0, 1.0, 0.0, "bwibbu"),
            (IDX, days[-1], 16.0, 1.0, 0.0, "bwibbu"),
        ],
    )
    con.execute("CREATE TABLE index_daily(symbol, date, close)")
    con.execute("INSERT INTO index_daily VALUES(?,?,?)", (IDX, days[-1], 23000.0))
    con.execute("CREATE TABLE emerging_quotes(date, stock_id, stock_name, volume)")
    con.execute("CREATE TABLE disposition_notices(stock_id, start_ymd, end_ymd)")
    con.execute("CREATE TABLE ex_rights(stock_id, ex_date)")
    con.commit()
    con.close()
    snapshot = Path(path).read_bytes()
    monkeypatch.setattr(api, "_db_path", lambda: path)
    monkeypatch.setattr(api, "_latest_date", lambda _p: AS_OF)
    monkeypatch.setattr(api, "_market_open", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_lookup", lambda *_a, **_k: pytest.fail("watchlist hit network lookup"))
    monkeypatch.setattr(api, "_batch", lambda *_a, **_k: pytest.fail("watchlist hit network batch"))
    monkeypatch.setattr(api, "_build_payload", lambda *_a, **_k: pytest.fail("watchlist recomputed payload"))
    api._BUS = None
    api._LEVELS.clear()
    api._LEVELS.put((path, AS_OF, STOCK), {
        "confirm_px": 100.0, "defense_px": 90.0, "invalidation_px": 80.0,
        "direction": "bull", "primary_code": "IMPULSE_BULL",
    })
    api._LEVELS.put((path, AS_OF, ETF), {
        "confirm_px": None, "defense_px": 38.0, "invalidation_px": 35.0,
        "direction": "bull", "primary_code": "PARABOLIC_RUN",
    })
    yield path, snapshot
    assert Path(path).read_bytes() == snapshot
    api._BUS = None
    api._LEVELS.clear()


def test_watchlist_quotes_adds_level_and_chip_keys(db):
    path, _snap = db
    src = inspect.getsource(api._watch_chip_snapshot)
    assert "mode=ro" in src and "query_only=ON" in src
    assert "ROW_NUMBER()" in src
    code, data = api.watchlist_quotes_view(",".join((STOCK, ETF, IDX)), now=NOW, db_path=path)
    assert code == 200
    got = {q["symbol"]: q for q in data["quotes"]}
    assert list(got) == [STOCK, ETF, IDX]
    for row in data["quotes"]:
        assert WATCH_KEYS <= set(row)
        assert NEW_KEYS <= set(row)
        assert isinstance(row["overheat_blocked"], bool)
        assert isinstance(row["distances"], dict)
        assert row["trigger_state"]
    stock = got[STOCK]
    assert stock["confirm_px"] == 100.0
    assert stock["defense_px"] == 90.0
    assert stock["invalidation_px"] == 80.0
    assert stock["direction"] == "bull"
    assert stock["overheat_blocked"] is False
    assert stock["below_ma60"] is True
    assert stock["inst_5d"] == 50
    assert stock["pe"] == 18.5
    etf = got[ETF]
    assert etf["overheat_blocked"] is True
    assert etf["pe"] is None
    idx = got[IDX]
    assert idx["pe"] is None
    assert idx["below_ma60"] is None
    assert idx["inst_5d"] is None


def test_drawer_t_ladder_close_label_and_csv_export():
    drawer = _fn(APP, "drawer")
    assert "risk_briefs" in drawer
    assert "t_ladder" in drawer
    assert "must_see" in drawer
    assert "ideal_watch_zone" in drawer
    assert "收盤 " in drawer
    assert "切入 " in drawer
    assert "exhaust_warnings" in drawer and "disposition_watchlist" in drawer
    assert "scan-hint" in drawer
    assert 'id="btn-export-scan"' in HTML
    assert "匯出 CSV" in HTML
    assert "function csvCell(" in APP
    assert "function scannerCsvText(" in APP
    assert "function exportScannerCsv(" in APP
    assert "\\uFEFF" in APP
    csv_fn = _fn(APP, "scannerCsvText")
    for col in ("頁籤", "代號", "名稱", "市場", "產業", "梯隊", "吻合分", "參考價", "確認價", "防守價", "失效價", "觀察帶", "必看提醒", "風險備註"):
        assert col in csv_fn, col
    assert "replace(/\"/g, '\"\"')" in csv_fn or 'replace(/"/g, \'""\')' in APP
    assert "/^[=+\\-@\\t\\r]/.test(s)" in APP
    assert "waynebot_scanner_" in APP
    assert "new Blob(" in APP
    assert "exportBtn.onclick = exportScannerCsv" in APP


def test_watchlist_plain_grade_and_chips_keep_safe_token():
    grade = _fn(APP, "watchGrade")
    for token in ("破失效", "破防守", "近防守", "過熱待回", "剛過確認", "已過確認", "近確認"):
        assert token in grade, token
    assert "overheat_blocked" in grade
    assert "safeToken(q.trigger_state, TRIGGERS" in APP
    marks = _fn(APP, "paintWatchMarks")
    assert "破季線" in marks
    assert "法人5日" in marks
    assert "PE " in marks
    assert "below_ma60 === true" in marks
    assert "chip-up" in marks and "chip-dn" in marks
    refresh = _fn(APP, "refreshQuotes")
    assert "watchGrade(q, trigger)" in refresh
    assert "paintWatchMarks(b, q)" in refresh


def test_heat_jump_color_current_chain_and_vanguard():
    heat = _fn(APP, "renderHeat")
    assert "heat-tone-up" in APP and "heat-tone-dn" in APP
    assert "heatToneAdv" in heat and "heatToneSign" in heat
    assert "is-current" in heat
    assert "目前查詢" in heat
    assert "industry_context" in heat and "row.chain" in heat
    assert "vanguard_symbol" in heat
    assert "急先鋒" in heat
    assert "chain_rotation_zh" in heat
    assert "fs-" in heat and "flow_state" in heat
    assert "HEAT_EMPTY_ZH" in APP
    assert "function loadHeatmap" in APP
    assert "族群龍頭" in heat
    assert "逆勢點火" in heat
    assert "防洗碗警示" in heat
    assert "usAnchorText" in heat
    assert "盤後帳本" in heat and "default_tab" in heat
    assert ".heat-card.fs-ignite" in CSS
    assert "border-left: 3px solid" in CSS
    assert "var(--up)" in CSS and "var(--dn)" in CSS
    assert ".heat-card.is-current" in CSS
    assert ".heat-now" in CSS
    assert HTML.index('id="page-heat"') < HTML.index('id="m-pages"')
    heat_html = HTML[HTML.index('id="page-heat"'): HTML.index('id="m-pages"')]
    assert "<canvas" not in heat_html and "canvas" not in heat_html
    assert "clamp(400px, 28%, 430px)" in CSS
    assert "max-height: min(100%, 675px)" in CSS
    jump = _fn(APP, "jumpBtn")
    assert "choose(sid)" in jump


def test_sitewide_contract_no_innerhtml_banned_or_static_fourth_file():
    for banned in ("innerHTML", "insertAdjacentHTML", "document.write"):
        assert banned not in APP and banned not in HTML and banned not in CANVAS
    for word in BANNED:
        assert word not in FRONT, word
        assert word not in CANVAS, word
    assert not re.findall(r"""['"`][0-9]{4}['"`]""", APP)
    assert not re.findall(r"""['"`][0-9]{4}['"`]""", HTML)
    assert not re.findall(r"""['"`][0-9]{4}['"`]""", Path(__file__).read_text(encoding="utf-8"))
    assert set(api.STATIC_FILES) == {
        "terminal_v2.css",
        "terminal_v2_canvas.js",
        "terminal_v2_app.js",
    }
    assert len(api.STATIC_FILES) == 3
    assert "function drawDailyWaveSkeleton" in CANVAS
    assert "sector-heatmap" not in CANVAS
    assert "page-heat" not in CANVAS
    assert tuple(api.SCANNER_TABS) == (
        ("WAVE_2_TO_3", "2轉3"),
        ("WAVE_4_TO_5", "4轉5延伸"),
        ("BOTTOM_REBOUND", "落底反彈"),
        ("BREAKOUT_READY", "準備突破"),
    )


def test_prod_db_untouched_and_no_us_anchor_cache(prod_db_sha_before):
    if prod_db_sha_before is not None:
        assert _sha256(PROD_DB) == prod_db_sha_before
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
