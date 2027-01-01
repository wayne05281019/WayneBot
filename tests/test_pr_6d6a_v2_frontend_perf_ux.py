# -*- coding: utf-8 -*-
"""PR 6D-6A：前端去重／畫布高度／手機首屏／熱力空榜／低風報。正式碼只動四支前端檔。"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
HTML = (STATIC / "terminal_v2.html").read_text(encoding="utf-8")
CSS = (STATIC / "terminal_v2.css").read_text(encoding="utf-8")
APP = (STATIC / "terminal_v2_app.js").read_text(encoding="utf-8")
CANVAS = (STATIC / "terminal_v2_canvas.js").read_text(encoding="utf-8")
FRONT = HTML + CSS + APP + CANVAS
PROD_DB = ROOT / "data" / "wayne_market.db"
NODE = shutil.which("node")
BANNED = ("0.618", "1.618", "一線", "二線", "二三線", "勝率", "機率", "innerHTML", "insertAdjacentHTML")
PROD_FILES = (
    STATIC / "terminal_v2.html",
    STATIC / "terminal_v2.css",
    STATIC / "terminal_v2_app.js",
    STATIC / "terminal_v2_canvas.js",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fn(src: str, name: str) -> str:
    start = src.index(f"function {name}(")
    end = src.find("\n  function ", start + 1)
    text = src[start:end if end > 0 else len(src)]
    return text[: text.rindex("\n  }") + 4]


def _node(script: str):
    if not NODE:
        pytest.skip("此環境沒有 node")
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr + out.stdout
    return json.loads(out.stdout)


def test_this_pr_touches_at_most_four_frontend_prod_files():
    try:
        out = subprocess.run(
            ["git", "diff", "--name-only", "origin/main...HEAD"],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("沒有 git")
    if out.returncode != 0:
        pytest.skip("沒有 origin/main 可比對")
    changed = [ln.strip() for ln in out.stdout.splitlines() if ln.strip()]
    if not any(p.startswith("tests/test_pr_6d6a") or p.startswith("tests/test_pr_6d_6a") for p in changed):
        pytest.skip("非本 PR 分支")
    prod = [p for p in changed if not p.startswith("tests/")]
    assert set(prod) <= {
        "static/terminal_v2.html",
        "static/terminal_v2.css",
        "static/terminal_v2_app.js",
        "static/terminal_v2_canvas.js",
    }
    assert len(prod) <= 4
    assert all(not p.endswith(".py") or p.startswith("tests/") for p in changed)


def test_request_singleflight_and_no_auto_second_payload():
    load = _fn(APP, "load")
    auto = _fn(APP, "maybeAutoSubwaveTf")
    val = _fn(APP, "loadValuation")
    ov = _fn(APP, "loadOverview")
    assert "fetchWithBusyRetry" in load
    assert "armSwitchBadge()" in load
    assert "hideSwitchBadge()" in load
    assert "window.__tv2Ready" in _fn(APP, "renderAll")
    assert "load(state.symbol, state.pick)" not in auto
    assert "return false" in auto
    assert "subwave_tf" in auto and "30m" in auto and "15m" in auto
    assert "if (state.page !== 'river') return" in val
    assert "if (!asOf) return" in val
    assert "&as_of=" in val
    assert "valInflight.has(key)" in val
    assert "valCache.has(key)" in val
    assert "60000" in ov
    assert "symbolsSession" in APP
    assert "fetch('/api/v2/symbols')" in APP
    assert APP.count("fetch('/api/v2/symbols')") == 1
    assert APP.count("fetch('/api/v2/market-overview'") == 1
    assert "伺服器忙碌，請稍候重試" in load
    assert "系統忙碌中，請稍後點重試" in load
    assert "切換讀取中" in HTML
    assert "id=\"switch-loading\"" in HTML
    assert "SWITCH_BADGE_MS = 200" in APP
    assert "BUSY_RETRY_MS" in APP


def test_canvas_height_lock_and_label_dedup():
    assert "host.getBoundingClientRect()" in CANVAS
    assert "canvas.style.height = '100%'" in CANVAS
    assert "#panes { flex: 1 1 0;" in CSS
    assert "overflow: hidden" in CSS[CSS.index("#panes {"): CSS.index(".pane {") + 80]
    assert "function dedupLabelRequests(" in CANVAS
    assert "function labelDupKey(" in CANVAS
    assert "seenPv" in CANVAS
    assert "lateX" in CANVAS
    assert "_dedupLabelRequests" in CANVAS
    result = _node(
        CANVAS[CANVAS.index("function labelDupKey"): CANVAS.index("function overlap(")]
        + """
    const a = {barKey:'20260102', x:100, y:65.5, price:65.5, text:'左腳 65.5'};
    const b = {barKey:'20260102', x:100, y:65.5, price:65.499, text:'左腳 65.5'};
    const c = {barKey:'20260103', x:120, y:70, price:70, text:'主升 70'};
    console.log(JSON.stringify({
      n: dedupLabelRequests([a, b, c]).length,
      keyEq: labelDupKey(a) === labelDupKey({barKey:'20260102', x:100, price:65.5, text:'左腳 65.5'})
    }));
    """
    )
    assert result["n"] == 2
    assert result["keyEq"] is True


def test_mobile_first_screen_contrast_heat_empty_and_low_rr_badge():
    mobile = CSS[CSS.index("@media (max-width:768px)"):]
    action = mobile.index("#action-card { order:-22;")
    keyline = mobile.index("#keyline { order:-21;")
    chart = mobile.index("#chart-col { order:-18;")
    card1 = mobile.index("#card1 { order:-3;")
    assert action < keyline < chart < card1
    assert "--unclear: #94A3B8;" in CSS
    assert ".heat-empty { margin: 0; color: #F8FAFC;" in CSS
    assert 'id="heat-empty"' in HTML and 'aria-live="polite"' in HTML
    heat = _fn(APP, "renderHeat")
    assert "state.heatLoading" in heat
    assert "資金熱力圖讀取中" in heat
    assert "HEAT_EMPTY_ZH" in APP
    assert ".rr-warn" in CSS
    assert ".heat-jump-tab" in CSS
    assert "background: #854D0E" in CSS
    assert "color: #FFFBEB" in CSS
    badges = _fn(APP, "renderActionBadges")
    assert "低風報 " in badges
    assert "rr < 1" in badges
    assert "rr-warn" in badges
    heat = _fn(APP, "renderHeat")
    assert "prefer" in heat and "ignite" in heat
    assert "d.is_etf" in _fn(APP, "renderRiver")
    assert "每股營收（非每股淨值） —" in APP


def test_banned_words_no_symbol_special_case_and_static_whitelist():
    for word in BANNED:
        assert word not in FRONT, word
    assert "if symbol ==" not in APP
    assert "if sid ==" not in APP
    assert not re.findall(r"""['"`][0-9]{4}['"`]""", APP)
    assert not re.findall(r"""['"`][0-9]{4}['"`]""", HTML)
    api = (ROOT / "terminal_v2_api.py").read_text(encoding="utf-8")
    assert '"terminal_v2.css"' in api and '"terminal_v2_canvas.js"' in api and '"terminal_v2_app.js"' in api


def test_node_syntax_and_prod_db_readonly():
    if NODE:
        for name in ("terminal_v2_app.js", "terminal_v2_canvas.js"):
            out = subprocess.run([NODE, "--check", str(STATIC / name)], capture_output=True, text=True, timeout=20)
            assert out.returncode == 0, out.stderr
    if not PROD_DB.is_file():
        pytest.skip("no production db")
    before = _sha256(PROD_DB)
    for path in PROD_FILES:
        path.read_text(encoding="utf-8")
    after = _sha256(PROD_DB)
    assert after == before == "0305630fa07c4e2fa15f7c1539747980f93532b2d7bc0f5bbe9fc4c8cbe5ecde"
