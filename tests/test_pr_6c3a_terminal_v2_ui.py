"""PR 6C-3A：/terminal-v2 高密度 UI 靜態合約。零外網、不寫本機庫。"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.smoke

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "static" / "terminal_v2.html").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "terminal_v2.css").read_text(encoding="utf-8")
APP = (ROOT / "static" / "terminal_v2_app.js").read_text(encoding="utf-8")
CANVAS = (ROOT / "static" / "terminal_v2_canvas.js").read_text(encoding="utf-8")


def _fn(src: str, name: str) -> str:
    start = src.index(f"function {name}(")
    end = src.find("\n  function ", start + 1)
    return src[start:end if end > 0 else len(src)]


def _rule(selector: str) -> str:
    match = re.search(r"(?m)^" + re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert match, selector
    return match.group(1)


def test_index_strip_sits_between_topbar_and_pages():
    assert HTML.index("</header>") < HTML.index('id="idx-strip"') < HTML.index('<main id="pages">')
    topbar = HTML[HTML.index('id="topbar"'):HTML.index("</header>")]
    assert 'id="hdr-regime"' not in topbar
    assert HTML.index('id="idx-strip"') < HTML.index('id="hdr-regime"') < HTML.index('id="idx-list"')
    assert topbar.index('id="hdr-change"') < topbar.index('id="hdr-alerts"') < topbar.index('class="tb-center"')
    assert "height: 30px" in _rule("#idx-strip")
    assert "white-space: nowrap" in _rule("#idx-strip")
    assert "overflow-x: auto" in _rule("#idx-strip")
    assert "tabular-nums" in CSS
    assert "height: calc(100vh - 78px)" in _rule("#pages")
    assert "calc(100vh - 48px)" not in CSS
    assert "#FF6B6B" in CSS and "#34D399" in CSS
    assert "flex-shrink: 0" in _rule(".scanner-btn")


def test_index_strip_lists_seven_markets_without_main_prefix():
    for key in ("taiex", "otc", "tx_day", "tx_night", "sox", "nasdaq", "tsmc"):
        assert f"['{key}', " in APP
    items = _fn(APP, "renderIndexList")
    assert "f.change" in items and "f.pct_change" in items and "f.value" in items
    assert "safeToken(o.tx_active_session, TX_SESSIONS" in items
    assert "(active ? '主' : '')" not in APP
    assert "台指日" in APP and "台指夜" in APP and "tx_regular" in APP


def test_header_alerts_are_static_and_cover_required_sources():
    body = _fn(APP, "alertItems")
    for token in ("跌破季線", "高檔天量", "防洗碗警戒", "處置分盤", "event_badges", "wash_dish_warning"):
        assert token in body, token
    assert "animation" not in _rule(".hdr-alert") + _rule("#hdr-alerts")
    assert CSS.count("animation: breathe") == len(re.findall(r"\.action-light\.tone-\w+[^{]*\{[^}]*animation: breathe", CSS))
    assert "for (const b of alertItems()) add(b.label, b.level, 'm-only')" in APP


def test_mobile_page_tabs_stick_under_topbar_without_moving_dom():
    assert HTML.index('id="page-heat"') < HTML.index('id="m-pages"')
    mobile = CSS[CSS.index("@media (max-width:768px)"):]
    assert "display:flex; flex-direction:column;" in mobile
    assert "#topbar { order:1; }" in mobile
    assert "#m-pages { order:2; position:sticky; top:48px;" in mobile
    assert "z-index:30; min-height:44px" in mobile
    assert "#idx-strip { order:3;" in mobile
    assert "#pages { order:4;" in mobile
    assert "#m-pages { display:none" in CSS[:CSS.index("@media (max-width:768px)")].replace("display: none", "display:none")


def test_quick_verdict_and_collapsed_brief_blocks():
    dual = HTML[HTML.index('id="dual-view"'):HTML.index("</section>", HTML.index('id="dual-view"'))]
    assert dual.index('class="view-tabs"') < dual.index('id="quick-verdict"') < dual.index('id="view-panel"')
    for dom_id in ("risk-brief", "chip-ctx"):
        tag = re.search(rf'<details id="{dom_id}"[^>]*>', HTML).group(0)
        assert " open" not in tag
    for banned in ("innerHTML", "insertAdjacentHTML", "document.write"):
        assert banned not in APP and banned not in CANVAS and banned not in HTML
    verdict = _fn(APP, "quickVerdict")
    for token in ("續抱條件", "分批降壓", "撤退", "可觀察", "過熱勿追", "約 2–4 日", "且量縮", "暫不動作"):
        assert token in verdict, token
    assert "站回短線壓力 " in verdict and "前不做多" in verdict
    assert "才翻多評估" in verdict
    assert "空方結構，收盤站回 " not in verdict
    assert "guard ?? stop" in verdict
    for banned in ("買進", "賣出", "必漲", "必跌"):
        assert banned not in verdict
    brief = _fn(APP, "renderRiskBrief")
    for token in ("t_ladder", "must_see", "advantages", "ideal_watch_zone", "ideal_rr1"):
        assert token in brief, token
    chips = _fn(APP, "renderChipCtx")
    for token in ("foreign", "trust", "dealer", "_1d", "_5d", "margin_bal", "margin_delta_5d", "is_low_base",
                  "is_high_price", "daytrade_suspended", "etf_premium_discount_pct", "event_badges", "as_of_date"):
        assert token in chips, token
    assert "成本" not in chips


def test_side_fit_covers_new_blocks_and_sector_cell_wraps():
    fit = _fn(APP, "fitSide")
    assert "level <= 9" in fit
    assert "side.scrollHeight > side.clientHeight;" in fit
    assert "clientHeight + 1" not in fit
    assert "#side.fit-9 #card3" in CSS
    assert "#side.fit-8, #side.fit-9 { gap: 3px; padding: 4px; }" in CSS
    assert "max-height: min(100%, 675px)" in _rule("#side")
    assert "max-height: min(100%, 675px)" in _rule("#side.expanded")
    assert "padding-bottom: 20px" in _rule("#side.expanded")
    assert "clamp(400px, 28%, 430px)" in _rule("#side")
    assert "$('#risk-brief').addEventListener('toggle', fitSide)" in APP
    assert "$('#chip-ctx').addEventListener('toggle', fitSide)" in APP
    assert "white-space: nowrap" not in _rule(".cell .c-val")
    assert "display: block" in _rule(".cell .c-val span")
    card3 = _fn(APP, "renderCard3")
    assert "'c-sub'" in card3 and "value += '｜'" not in card3


def test_live_tick_recomputes_every_distance_on_screen():
    poll = APP[APP.index("async function pollLive"):APP.index("function onVisibility")]
    for call in ("renderKeyline();", "renderView();", "renderLadderLive();", "renderAlerts();"):
        assert call in poll, call
    assert "q.distances" in _fn(APP, "renderKeyline")
    assert "live_target_rrs" in _fn(APP, "currentRR")
    assert "livePct(short, hv.short_defense_pct)" in APP
    assert "livePct(swing, hv.invalidation_pct)" in APP
    ladder = _fn(APP, "renderLadderLive")
    assert "data-ladder-px" in ladder and "壓力" in ladder and "支撐" in ladder
    assert "data-line" not in _fn(APP, "renderKeyline")
    assert "rr_ratio =" not in APP


def test_tug_bar_keeps_settled_book_after_close():
    tug = _fn(APP, "renderTug")
    book = _fn(APP, "tugBook")
    uni = _fn(APP, "unifiedVwap")
    assert "收盤定格" in tug and "state.tugSnap" in book
    assert "snap.symbol === state.symbol && snap.day === today" in book
    assert "!live && !frozen" in book
    assert "百萬大單未訂閱" in tug and "百萬大單尚無成交" in tug
    assert "#tug-meta.tug-final { display: inline; }" in CSS
    assert "均價 —" in tug
    assert "backup" in uni and "tapeTailVwap" in uni
    assert "officialVwap: sharedVwap" in APP
    assert "unifiedVwap(live, tugBook(live).book)" in APP


def test_overheat_copy_and_yesterday_prefix():
    assert "高乖離過熱・已逾確認價，勿追高改等拉回" in APP
    gate = _fn(APP, "overheatedPastConfirm")
    for token in ("PARABOLIC_RUN", "chase_hard", "launch_allowed === false", "px > confirmPx"):
        assert token in gate, token
    assert "尚未突破確認：先觀察，不追價" in APP
    assert "盤中已穿確認價：收盤站穩才算突破" in APP
    warn = _fn(APP, "warnText")
    assert "q.change > 0" in warn and "昨$1" in warn
    for token in ("高乖離轉黑", "高檔爆量長黑"):
        assert token in warn
    assert "爆量 3 倍(20日均)" in APP and "爆量 4 倍以上(20日均)" in APP


def test_toast_clears_right_column():
    toast = _rule("#toast")
    assert "right: calc(clamp(400px, 28vw, 430px) + 16px)" in toast
    assert "border: 2px solid" in toast
    mobile = CSS[CSS.index("@media (max-width:768px)"):]
    assert "bottom:calc(14px + env(safe-area-inset-bottom)); left:12px; right:12px" in mobile


def test_canvas_hover_box_targets_and_tape():
    cross = _fn(CANVAS, "crosshair")
    assert "rgba(11,15,23,0.62)" in cross
    assert "rgba(11,15,23,.95)" not in CANVAS
    assert "line_distances" not in cross and "labels" not in cross
    assert "hoverCorner(" in cross and "if (!showBox)" in cross
    assert "opts.hoverBox !== false" in CANVAS
    assert 'id="hover-box"' in HTML
    button = re.search(r'<button[^>]*id="hover-box"[^>]*>', HTML).group(0)
    assert "data-layer" not in button
    assert "#seg-layers button[data-layer]" in APP
    assert "懸停框：" in APP and "僅頂部列（零遮擋）" in APP
    assert "t.label + '：' + t.px_text" in CANVAS
    assert "pres.primary_target_text" in CANVAS
    assert "primary_target_text ? pres.primary_target_text" in CANVAS
    assert "'目標 ' + (idx + 1) + ': '" in CANVAS
    assert "join('｜')" in CANVAS
    assert "遠目標 " not in CANVAS
    assert " ～ ' + far" not in CANVAS
    assert "'均 ' + tapePx(vwap, index)" in CANVAS
    assert "y: y(vwap)" in CANVAS
    assert "y: y(bars[tail].vwap)" not in CANVAS
    assert "span * n / 8" not in CANVAS
    assert "分時·富果均價" in APP
    for banned in ("sector-heatmap", "industry_context", "page-heat"):
        assert banned not in CANVAS
    assert "LABEL_PAD_TOP = 26" in CANVAS or "LABEL_PAD_TOP=26" in CANVAS
    assert "var MAX_GAP = 48" in CANVAS


def test_river_page_localizes_source_and_keeps_locks():
    river = APP[APP.index("function renderRiver"):APP.index("function showPage")]
    assert "OFFICIAL_SOURCE_ZH.get(" in river
    assert "String(ov.source) : '官方日表'" not in APP
    assert "證交所官方（BWIBBU）" in APP
    assert "#river-base" in river and "基準日" in river
    assert "全市場參照錨（台積電）" not in HTML
    assert "20x–25x" not in HTML
    assert "估值明細" in HTML
    assert "foundry_pe_ceiling" in APP
    assert not re.search(r"""['"`][0-9]{4}['"`]""", APP)
