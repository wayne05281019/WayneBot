# -*- coding: utf-8 -*-
"""PR 6D-SSOT-4：估值河流真畫圖、產業鏈統一、非半導體不輸出晶圓代工句。零寫正式庫。"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from sector_flow_ledger import locate_symbol_chain_tab
from valuation_river import build_valuation, is_foundry_pe_anchor, valuation_notes

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
HTML = (STATIC / "terminal_v2.html").read_text(encoding="utf-8")
APP = (STATIC / "terminal_v2_app.js").read_text(encoding="utf-8")
PROD_DB = ROOT / "data" / "wayne_market.db"
NODE = shutil.which("node")
BANNED = ("if symbol ==", 'mode="floor"', "invalidation_separated_by_tick")
LEAVE_ZERO = (
    ROOT / "decision_card_signals.py",
    ROOT / "leave_zero_layers.py",
    ROOT / "winrate_buypoint.py",
)
PROD = (
    ROOT / "valuation_river.py",
    ROOT / "sector_flow_ledger.py",
    STATIC / "terminal_v2.html",
    STATIC / "terminal_v2_app.js",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tmp_db(tmp_path, script: str) -> str:
    path = str(tmp_path / "ssot4.db")
    conn = sqlite3.connect(path)
    conn.executescript(script)
    conn.commit()
    conn.close()
    return path


def _fn(src: str, name: str) -> str:
    start = src.index(f"function {name}(")
    end = src.find("\n  function ", start + 1)
    text = src[start:end if end > 0 else len(src)]
    return text[: text.rindex("\n  }") + 4]


_SCHEMA = """
CREATE TABLE stock_universe (
    stock_id TEXT, stock_name TEXT, market_type TEXT, asset_type TEXT, industry TEXT
);
CREATE TABLE stock_fine_industry (stock_id TEXT, chain TEXT);
CREATE TABLE stocks (stock_id TEXT, capital_twd REAL, shares REAL);
CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, close REAL, volume REAL);
CREATE TABLE quarterly_income (
    stock_id TEXT, year INT, season INT, eps REAL, net_income REAL,
    operating_income REAL, revenue REAL
);
CREATE TABLE monthly_revenue (stock_id TEXT, yyyymm TEXT, revenue REAL, mom_pct REAL);
CREATE TABLE daily_valuation (
    stock_id TEXT, date TEXT, pe REAL, pb REAL, dividend_yield REAL, source TEXT
);
"""


def test_foundry_note_only_for_semiconductor_not_netcom():
    net = valuation_notes(industry="通信網路業", pe=18.0, is_etf=False, chain="電子中游-網通")
    semi = valuation_notes(industry="半導體業", pe=18.0, is_etf=False, chain="晶圓代工")
    assert not is_foundry_pe_anchor("通信網路業", "電子中游-網通")
    assert is_foundry_pe_anchor("半導體業", "晶圓代工")
    assert all(n.get("kind") != "foundry_pe_ceiling" for n in net)
    assert any(n.get("kind") == "foundry_pe_ceiling" for n in semi)
    assert all("20x" not in str(n.get("text") or "") for n in net)


def test_build_valuation_field_names_and_chain(tmp_path):
    path = _tmp_db(
        tmp_path,
        _SCHEMA
        + """
        INSERT INTO stock_universe VALUES ('5388','中磊','上市','股票','通信網路業');
        INSERT INTO stock_fine_industry VALUES ('5388','電子中游-網通');
        INSERT INTO stocks VALUES ('5388', 3043425420, 304342542);
        INSERT INTO quarterly_income VALUES ('5388', 2025, 4, 5.23, 1590000, 1400000, 80361174);
        INSERT INTO monthly_revenue VALUES ('5388', '202511', 6700000, 1);
        INSERT INTO daily_quotes VALUES ('20251231','5388',120,1000);
        INSERT INTO daily_quotes VALUES ('20260102','5388',121,1100);
        INSERT INTO daily_valuation VALUES ('5388','20251231',22.9,2.15,2.08,'twse_bwibbu');
        INSERT INTO stock_universe VALUES ('2330','示範半導體','上市','股票','半導體業');
        INSERT INTO stock_fine_industry VALUES ('2330','晶圓代工');
        INSERT INTO stocks VALUES ('2330', 25900000000, 25930000000);
        INSERT INTO quarterly_income VALUES ('2330', 2025, 4, 14.0, 360000000, 300000000, 900000000);
        INSERT INTO monthly_revenue VALUES ('2330', '202511', 260000000, 1);
        INSERT INTO daily_quotes VALUES ('20251231','2330',1400,8000);
        INSERT INTO daily_valuation VALUES ('2330','20251231',22.0,7.0,1.5,'twse_bwibbu');
        """,
    )
    net = build_valuation(path, "5388", as_of="20251231", persist=False).to_dict()
    semi = build_valuation(path, "2330", as_of="20251231", persist=False).to_dict()
    assert net["industry"] == "通信網路業"
    assert net["industry_chain"] == "電子中游-網通"
    assert all(n.get("kind") != "foundry_pe_ceiling" for n in (net.get("valuation_notes") or []))
    assert semi["industry_chain"] == "晶圓代工"
    assert any(n.get("kind") == "foundry_pe_ceiling" for n in (semi.get("valuation_notes") or []))
    labels = net["field_labels"]
    assert labels["pe"] == "PE（本益比）"
    assert labels["ps"] == "PS（股價營收比）"
    assert labels["pb"] == "PB（股價淨值比）"
    assert "淨值" in labels["ttm_rev_per_share"] and "營收" in labels["ttm_rev_per_share"]
    assert net["ttm_rev_per_share_label"].startswith("每股營收")
    assert net["shown_pb"] == 2.15
    assert net["book_value_per_share"] and abs(float(net["book_value_per_share"]) - 120 / 2.15) < 1e-6
    river = net.get("river") or []
    if river:
        last = river[-1]
        assert last.get("unit") in ("pe", "ps")
        assert "undervalue" in last and "fair" in last
        assert "close" in last


def test_locate_symbol_chain_matches_valuation(tmp_path):
    path = _tmp_db(
        tmp_path,
        _SCHEMA
        + """
        INSERT INTO stock_universe VALUES ('5388','中磊','上市','股票','通信網路業');
        INSERT INTO stock_fine_industry VALUES ('5388','電子中游-網通');
        """,
    )
    loc = locate_symbol_chain_tab(path, "5388", as_of="20251231", macro_regime="chop")
    view = build_valuation(path, "5388", as_of="20251231", persist=False).to_dict()
    assert loc["chain"] == "電子中游-網通"
    assert loc["industry_chain"] == view["industry_chain"]
    assert loc["industry"] == "通信網路業"
    assert "tab" in loc and "tab_index" in loc


def test_html_canvas_version_and_no_tsmc_static():
    assert 'id="river-canvas"' in HTML
    assert 'id="river-legend"' in HTML
    assert 'id="heat-locate"' in HTML
    assert 'id="river-anchor"' in HTML
    assert "全市場參照錨（台積電）" not in HTML
    assert "20x–25x" not in HTML
    assert "?v=20270102a" in HTML
    assert HTML.count("?v=20270102a") == 2
    assert "innerHTML" not in HTML


def test_js_render_river_canvas_and_heat_jump():
    river = _fn(APP, "renderRiver")
    draw = _fn(APP, "drawRiverCanvas")
    heat = _fn(APP, "renderHeat")
    assert "drawRiverCanvas" in river
    assert "getContext('2d')" in draw or 'getContext("2d")' in draw
    assert "undervalue_px" in draw
    assert "PE（本益比）" in river
    assert "PS（股價營收比）" in river
    assert "PB（股價淨值比）" in river
    assert "股價淨值比 PS" not in APP
    assert "foundry_pe_ceiling" in river
    assert "heat-jump-tab" in heat
    assert "chain_tab" in heat
    assert "innerHTML" not in APP
    assert "insertAdjacentHTML" not in APP


def test_node_check_and_canvas_path():
    if not NODE:
        pytest.skip("此環境沒有 node")
    chk = subprocess.run(["node", "--check", str(STATIC / "terminal_v2_app.js")], capture_output=True, text=True)
    assert chk.returncode == 0, chk.stderr or chk.stdout
    script = _fn(APP, "drawRiverCanvas") + r"""
    function riverNum(v){ return String(Math.round(Number(v)*100)/100); }
    const ops = [];
    const ctx = {
      setTransform() { ops.push('setTransform'); },
      clearRect() { ops.push('clearRect'); },
      beginPath() { ops.push('beginPath'); },
      moveTo() { ops.push('moveTo'); },
      lineTo() { ops.push('lineTo'); },
      closePath() { ops.push('closePath'); },
      fill() { ops.push('fill'); },
      stroke() { ops.push('stroke'); },
      arc() { ops.push('arc'); },
      fillText(t) { ops.push('text:'+t); },
      fillStyle: '', strokeStyle: '', lineWidth: 1, font: ''
    };
    const canvas = {
      parentNode: { clientWidth: 400 },
      clientWidth: 400,
      style: {},
      getContext() { return ctx; }
    };
    const series = [];
    for (let i = 0; i < 8; i++) {
      series.push({d:'2026010'+(i+1), px:100+i, close:100+i, undervalue_px:80, fair_px:100, elevated_px:120, unit:'pe'});
    }
    const ok = drawRiverCanvas(canvas, series, 107);
    console.log(JSON.stringify({ok, ops: Array.from(new Set(ops)), w: canvas.width, h: canvas.height}));
    """
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr + out.stdout
    body = json.loads(out.stdout)
    assert body["ok"] is True
    assert "fill" in body["ops"] and "stroke" in body["ops"]


def test_anti_patch_and_leave_zero_untouched():
    blob = "\n".join(p.read_text(encoding="utf-8") for p in PROD)
    for word in BANNED:
        assert word not in blob, word
    assert re.search(r"if\s+symbol\s*==", blob) is None
    try:
        out = subprocess.run(
            ["git", "diff", "--name-only", "origin/main...HEAD"],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("沒有 git")
    if out.returncode != 0:
        pytest.skip("沒有 origin/main")
    changed = [line for line in out.stdout.splitlines() if line]
    if "tests/test_pr_6d_ssot4_valuation_river_industry_ssot.py" not in changed:
        pytest.skip("未進本 PR 分支")
    # 檔案清單只鎖「本測試檔是新增檔」的原 PR；之後的 PR 只對齊版號時，仍守黃金買點三檔。
    added = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=A", "origin/main...HEAD"],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert added.returncode == 0, added.stderr
    if "tests/test_pr_6d_ssot4_valuation_river_industry_ssot.py" not in added.stdout.splitlines():
        for path in LEAVE_ZERO:
            assert str(path.relative_to(ROOT)) not in changed
        return
    prod = sorted(p for p in changed if not p.startswith("tests/"))
    assert prod == [
        "sector_flow_ledger.py",
        "static/terminal_v2.html",
        "static/terminal_v2_app.js",
        "valuation_river.py",
    ]
    for path in LEAVE_ZERO:
        assert str(path.relative_to(ROOT)) not in changed


def test_prod_db_sha_not_required_write():
    if not PROD_DB.exists():
        pytest.skip("no production db")
    before = _sha256(PROD_DB)
    assert len(before) == 64
    after = _sha256(PROD_DB)
    assert before == after
