# -*- coding: utf-8 -*-
"""PR 6A-2：#page-river 雙軌估值河流頁籤、官方對照、業外／營收警訊。純前端契約。"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
HTML = (STATIC / "terminal_v2.html").read_text(encoding="utf-8")
CSS = (STATIC / "terminal_v2.css").read_text(encoding="utf-8")
APP = (STATIC / "terminal_v2_app.js").read_text(encoding="utf-8")
CANVAS = (STATIC / "terminal_v2_canvas.js").read_text(encoding="utf-8")
FRONT = HTML + CSS + APP
PROD_DB = ROOT / "data" / "wayne_market.db"
PROD_FILES = (
    STATIC / "terminal_v2.html",
    STATIC / "terminal_v2.css",
    STATIC / "terminal_v2_app.js",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def test_page_river_mounts_valuation_shell():
    assert 'id="page-river"' in HTML
    assert "尚未開放" not in HTML[HTML.index('id="page-river"'): HTML.index('id="page-heat"')]
    for node in (
        "river-root", "river-alerts", "river-tracks", "river-official",
        "river-anchor", "river-empty", "river-detail", "river-detail-body",
        "river-canvas",
    ):
        assert f'id="{node}"' in HTML, node
    assert "全市場參照錨（台積電）" not in HTML
    assert "20x–25x" not in HTML
    assert "估值明細" in HTML
    assert "function loadValuation" in APP
    assert "function renderRiver" in APP
    assert "/api/v2/valuation?symbol=" in APP
    assert "&as_of=" in APP
    assert "persist=True" not in APP
    assert "if (page === 'river') renderRiver()" in APP
    assert "loadValuation(sid, seq)" in APP
    assert "#side { flex: 0 0 clamp(400px, 28%, 430px)" in CSS
    assert "max-height: min(100%, 675px)" in CSS
    assert "#page-river.active" in CSS
    assert ".river-alert.stop" in CSS
    assert ".river-empty" in CSS
    assert "平板 769–1024px：既有溢出僅列管不硬改" in CSS


def test_etf_and_loss_empty_state_no_symbol_special_case():
    assert "d.is_etf" in APP and "d.loss_making" in APP
    assert "ETF 不適用 PE/PS" in APP
    assert "虧損股不顯示 PE/PS" in APP
    assert "0050" not in APP and "00631L" not in APP
    assert not re.findall(r"""['"`][0-9]{4}['"`]""", APP)
    assert "if symbol ==" not in APP
    assert "if sid ==" not in APP
    river_fn = APP[APP.index("function renderRiver"): APP.index("function showPage")]
    assert "d.is_etf || d.loss_making" in river_fn
    assert "shown_pe" in river_fn and "shown_ps" in river_fn


def test_quality_alerts_and_official_table():
    river_fn = APP[APP.index("function renderRiver"): APP.index("function showPage")]
    assert "d.non_op_inflation_flag" in river_fn
    assert "d.rev_drop_flag" in river_fn
    assert "業外灌水" in river_fn
    assert "營收驟降" in river_fn
    assert "official_valuation" in river_fn
    assert "官方對照" in river_fn
    assert "valuation_notes" in river_fn
    assert "safeToken('caution', BADGE_LEVELS" in river_fn
    assert "safeToken('stop', BADGE_LEVELS" in river_fn


def test_xss_whitelist_no_innerhtml_injection():
    assert "innerHTML" not in APP
    assert "innerHTML" not in HTML
    assert "function safeToken(val, allowSet, fallback)" in APP
    assert "function el(tag, cls, text)" in APP
    assert "node.textContent = text" in APP
    river_fn = APP[APP.index("function renderRiver"): APP.index("function showPage")]
    assert "el(" in river_fn
    assert "innerHTML" not in river_fn
    assert "insertAdjacentHTML" not in APP
    assert "document.write" not in APP
    assert "innerHTML" not in CANVAS


def test_anti_patch_negative_assertions():
    blob = FRONT
    assert 'mode="floor"' not in blob
    assert "invalidation_separated_by_tick" not in blob
    assert "git add ." not in blob
    assert "/live/terminal" not in APP
    assert "persist=True" not in blob
    for src in (HTML, CSS, APP):
        assert "if symbol ==" not in src
        assert "if sid ==" not in src


def test_dynamic_db_sha256_readonly():
    if not PROD_DB.is_file():
        pytest.skip("no production db")
    before = _sha256(PROD_DB)
    assert len(before) == 64
    for path in PROD_FILES:
        path.read_text(encoding="utf-8")
    after = _sha256(PROD_DB)
    assert len(before) == 64 and after == before
