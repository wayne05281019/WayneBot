# -*- coding: utf-8 -*-
"""PR 6B-2：#page-heat 資金熱力圖頁籤、單股產業抽屜。純前端契約。"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

import terminal_v2_api as tv2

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
BANNED_WORDS = ("機率", "勝率", "R/R", "一線", "二線")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def test_page_heat_mounts_four_tabs_and_empty_copy():
    assert 'id="page-heat"' in HTML
    heat = HTML[HTML.index('id="page-heat"'):]
    assert "尚未開放" not in heat
    for node in (
        "heat-root", "heat-meta", "heat-tabs", "heat-list", "heat-empty", "heat-clusters",
    ):
        assert f'id="{node}"' in HTML, node
    assert 'data-heat-tab="buildup"' in HTML
    assert 'data-heat-tab="ignite"' in HTML
    assert 'data-heat-tab="safe_haven"' in HTML
    assert 'data-heat-tab="rotate_out"' in HTML
    assert "蓄勢第 0 天" in HTML
    assert "啟動擴散" in HTML
    assert "紅燈避風港" in HTML
    assert "輪出防洗碗" in HTML
    assert "function loadHeatmap" in APP
    assert "function renderHeat" in APP
    assert "/api/v2/sector-heatmap" in APP
    assert "if (page === 'heat') loadHeatmap()" in APP
    assert "HEAT_EMPTY_ZH" in APP
    assert "今日無符合啟動擴散門檻之族群" in APP
    assert "今日無符合紅燈避風港門檻之族群" in APP
    assert "今日無符合蓄勢第 0 天門檻之族群" in APP
    assert "今日無符合輪出防洗碗門檻之族群" in APP
    assert "counter_clusters" in APP
    assert "function choose(sid)" in APP
    heat_fn = APP[APP.index("function renderHeat"): APP.index("function showPage")]
    assert "choose(sid)" in APP[APP.index("function jumpBtn"): APP.index("function renderIndustryCtx")]
    assert "族群龍頭" in heat_fn
    assert "逆勢點火" in heat_fn
    assert "防洗碗警示" in heat_fn
    assert "暫無近3日" in APP
    assert "usAnchorText" in APP
    assert "盤後帳本" in heat_fn and "唯讀即時計算" in heat_fn
    assert "default_tab" in heat_fn
    assert "#page-heat.active" in CSS
    assert ".heat-empty" in CSS
    assert "平板 769–1024px：既有溢出僅列管不硬改" in CSS
    assert "max-height: min(100%, 675px)" in CSS


def test_industry_context_drawer_and_peer_insufficient():
    assert 'id="industry-ctx"' in HTML
    assert 'id="industry-ctx-sum"' in HTML
    assert 'id="industry-ctx-body"' in HTML
    assert "產業資金與同鏈對比" in HTML
    assert "function renderIndustryCtx" in APP
    assert "renderIndustryCtx()" in APP
    card3 = APP[APP.index("function renderCard3"): APP.index("function isLiveQuote")]
    assert "產業資金" in card3
    assert "industry_context" in card3
    assert "wash_dish_warning" in card3
    ind = APP[APP.index("function renderIndustryCtx"): APP.index("function loadHeatmap")]
    assert "防洗碗警戒" in ind
    assert "同鏈不足（不跨鏈湊數）" in ind
    assert "peer_insufficient" in ind
    assert "同鏈同儕" in ind
    assert "族群龍頭" in ind
    assert "us_anchor" in ind
    assert "secondary_tags" in ind
    assert "choose(sid)" in APP[APP.index("function jumpBtn"): APP.index("function renderIndustryCtx")]
    assert "#industry-ctx" in CSS
    assert ".ind-wash" in CSS
    assert "animation:" not in CSS[CSS.index(".ind-wash"): CSS.index(".ind-note")]
    assert "animation:" not in CSS[CSS.index(".heat-badge.wash"): CSS.index(".heat-leader")]
    assert "#side { flex: 0 0 clamp(400px, 28%, 430px)" in CSS


def test_xss_whitelist_no_innerhtml_injection():
    assert "innerHTML" not in APP
    assert "innerHTML" not in HTML
    assert "innerHTML" not in CSS
    assert "function safeToken(val, allowSet, fallback)" in APP
    assert "function el(tag, cls, text)" in APP
    assert "node.textContent = text" in APP
    heat_fn = APP[APP.index("function renderHeat"): APP.index("function showPage")]
    ind = APP[APP.index("function renderIndustryCtx"): APP.index("function loadHeatmap")]
    assert "el(" in heat_fn and "el(" in ind
    assert "innerHTML" not in heat_fn
    assert "insertAdjacentHTML" not in APP
    assert "document.write" not in APP
    assert "innerHTML" not in CANVAS


def test_banned_words_static_whitelist_and_canvas_untouched():
    for word in BANNED_WORDS:
        assert word not in FRONT, word
        assert word not in CANVAS, word
    assert "safeToken" in APP
    assert set(tv2.STATIC_FILES) == {
        "terminal_v2.css",
        "terminal_v2_canvas.js",
        "terminal_v2_app.js",
    }
    assert len(tv2.STATIC_FILES) == 3
    assert "function drawDailyWaveSkeleton" in CANVAS
    assert "sector-heatmap" not in CANVAS
    assert "industry_context" not in CANVAS
    assert "page-heat" not in CANVAS
    assert "16:30" not in APP
    assert "fuse_end" not in APP
    assert "/live/terminal" not in APP
    assert "fugle_client" not in APP


def test_anti_patch_negative_assertions():
    blob = FRONT
    assert 'mode="floor"' not in blob
    assert "invalidation_separated_by_tick" not in blob
    assert "git add ." not in blob
    assert "persist=True" not in blob
    for src in (HTML, CSS, APP):
        assert "if symbol ==" not in src
        assert "if sid ==" not in src
    assert not re.findall(r"""['"`][0-9]{4}['"`]""", APP)
    heat = HTML[HTML.index('id="page-heat"'): HTML.index('id="m-pages"')]
    assert "canvas" not in heat
    assert "<canvas" not in heat


def test_dynamic_db_sha256_readonly():
    if not PROD_DB.is_file():
        pytest.skip("no production db")
    before = _sha256(PROD_DB)
    assert len(before) == 64
    for path in PROD_FILES:
        path.read_text(encoding="utf-8")
    after = _sha256(PROD_DB)
    assert len(before) == 64 and after == before
