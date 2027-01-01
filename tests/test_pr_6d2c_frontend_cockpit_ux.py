# -*- coding: utf-8 -*-
"""PR 6D-2C：持股作戰室、雙色星、盤口面板、手機版面、防閃跳、同位標示、主呼吸光接管與富果膠囊。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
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
MOBILE = CSS[CSS.index("@media (max-width:768px)"):]
BANNED = ("0.618", "1.618", "一線", "二線", "二三線", "勝率", "機率", "innerHTML", "insertAdjacentHTML")
NODE = shutil.which("node")

# 只提供被測函式用得到的最小 DOM。
DOM = """
function node(tag) {
  const n = {tag, children: [], className: '', _text: '', hidden: false, style: {}, dataset: {}, attrs: {}, title: ''};
  n.classList = {
    set: new Set(),
    toggle(c, on) { on ? this.set.add(c) : this.set.delete(c); },
    add(c) { this.set.add(c); },
    contains(c) { return this.set.has(c); }
  };
  n.appendChild = c => { n.children.push(c); return c; };
  n.append = (...cs) => cs.forEach(c => n.children.push(c));
  n.setAttribute = (k, v) => { n.attrs[k] = v; };
  Object.defineProperty(n, 'textContent', {
    get() { return n._text + n.children.map(c => typeof c === 'string' ? c : c.textContent).join(' '); },
    set(v) { n._text = String(v); n.children = []; }
  });
  return n;
}
const el = (tag, cls, text) => { const n = node(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
const clear = n => { n.textContent = ''; return n; };
const nodes = {};
const $ = q => nodes[q] || (nodes[q] = node(q));
const TV2Canvas = {fmtPx: v => String(v)};
"""


def _fn(src: str, name: str) -> str:
    start = src.index(f"function {name}(")
    end = src.find("\n  function ", start + 1)
    text = src[start:end if end > 0 else len(src)]
    return text[:text.rindex("\n  }") + 4]


def _node(script: str):
    if not NODE:
        pytest.skip("此環境沒有 node")
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.mark.parametrize("name,text", [("html", HTML), ("css", CSS), ("app", APP), ("canvas", CANVAS)])
def test_banned_words_and_unsafe_dom_absent(name, text):
    for word in BANNED:
        assert word not in text, f"{name}: {word}"


def test_static_whitelist_stays_three_files():
    assert sorted(tv2.STATIC_FILES) == ["terminal_v2.css", "terminal_v2_app.js", "terminal_v2_canvas.js"]


def test_this_pr_touches_no_backend_python():
    """只在「本測試檔是新增檔」的分支上檢查，合併後不擋之後的後端 PR。"""
    try:
        out = subprocess.run(["git", "diff", "--name-status", "origin/main...HEAD"], cwd=ROOT,
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("沒有 git")
    if out.returncode != 0:
        pytest.skip("沒有 origin/main 可比對")
    changed = [line.split("\t") for line in out.stdout.splitlines() if line]
    if ["A", "tests/test_pr_6d2c_frontend_cockpit_ux.py"] not in changed:
        pytest.skip("非本 PR 分支")
    backend = [row[-1] for row in changed if row[-1].endswith(".py") and not row[-1].startswith("tests/")]
    assert backend == []


def test_html_exposes_new_controls_once():
    for ident in ("fugle-pill", "book-toggle", "book-panel", "m-tf", "takeover", "key-bar", "key-form", "key-lock"):
        assert HTML.count(f'id="{ident}"') == 1, ident
    assert 'data-tab="cockpit">持股作戰室<' in HTML
    assert 'name="opskey" type="password"' in HTML
    assert re.findall(r'data-mtf="([^"]+)"', HTML) == ["60m", "30m", "15m", "intraday"]
    assert 'class="tb-id"' in HTML and 'class="tb-quote"' in HTML
    assert 'data-layer="expand"' in HTML and ">子浪展開<" in HTML
    assert 'data-layer="spike"' not in HTML and ">黃金切割率<" in HTML


def test_personal_key_only_lives_in_session_storage():
    assert "sessionStorage.setItem(opsStore" in APP
    assert not re.search(r"localStorage\.\w+\(opsStore", APP)
    assert "'X-Wayne-Ops-Secret': key" in APP
    assert not re.search(r"X-Wayne-Ops-Secret'\s*:\s*['\"]", APP)
    body = _fn(APP, "personal")
    assert "resp.status === 401" in body and "lockPersonal(" in body
    assert "'/api/v2/personal/' + path" in body
    for call in ("'GET', 'holdings'", "'POST', 'holdings'", "'DELETE', 'holdings/'", "'GET', 'watchlist'",
                 "'POST', 'watchlist'", "'DELETE', 'watchlist/'"):
        assert call in APP, call
    assert "請先在上方輸入操作密鑰解鎖" in APP


def test_holding_card_flags_broken_defense():
    result = _node(DOM + """
    const TONES = ['up', 'down', 'flat'];
    const safeToken = (v, list, d) => list.includes(v) ? v : d;
    const tone = n => n > 0 ? 'up' : n < 0 ? 'down' : 'flat';
    const stockLabel = (s, n) => s + ' ' + (n || '');
    const money = n => String(Math.round(n));
    const pctText = n => n == null ? '—' : n.toFixed(1) + '%';
    """ + _fn(APP, "paintHolding") + """
    const run = price => {
      const parts = {};
      const card = node('div');
      card.querySelector = q => parts[q] || (parts[q] = node(q));
      paintHolding(card, {symbol: 'AAAA', avg_cost: 100, shares: 1000, defense_px: 90, last_price: 95},
        {price, industry_short: '代工'}, false);
      return [card.classList.contains('breach'), parts['.hold-guard'].textContent, parts['.ind-chip'].textContent];
    };
    console.log(JSON.stringify([run(85), run(99)]));
    """)
    assert result[0][0] is True and "已跌破 5.6%" in result[0][1]
    assert result[1][0] is False and "距防守" in result[1][1]
    assert result[1][2] == "代工"
    assert ".hold-card.breach { border-color:#FB7185; background:rgba(244,63,94,.16); }" in CSS


def test_dual_star_order_holding_then_watch_then_local():
    result = _node("""
    const state = {nameMap: {}, cloud: new Map([['B', {symbol: 'B', star_level: 'watch'}], ['C', {symbol: 'C', star_level: 'holding'}]])};
    const watched = () => ['A', 'B'];
    """ + _fn(APP, "watchRows") + """
    console.log(JSON.stringify(watchRows().map(r => r.symbol)));
    """)
    assert result == ["C", "B", "A"]
    assert "#star.star-holding, .row-star.holding { color:#FBBF24; }" in CSS
    assert "#star.star-watch, .row-star.watch { color:#22D3EE; }" in CSS
    assert "industry_short || q.industry_name" in APP


def test_book_panel_honest_when_closed_or_empty():
    result = _node(DOM + """
    const state = {symbol: 'AAAA', bookError: false, live: {skip_polling: true}, book: {orderbook: null, volumes: null, volumes_poc: null}};
    const stockLabel = s => s;
    """ + _fn(APP, "marketShut") + "\n" + _fn(APP, "renderBook") + """
    renderBook();
    const empty = $('#book-panel').textContent;
    state.live = {large_order_summary: {subscribed: true, buy_n: 2, buy_amt_twd: 3000000, sell_n: 1, sell_amt_twd: 1000000}};
    state.book = {orderbook: {bids: [{price: 10, size: 5}], asks: [{price: 11, size: 6}]},
      volumes: {rows: [{price: 10, volume: 9}]}, volumes_poc: {price: 10, volume: 9}};
    renderBook();
    console.log(JSON.stringify([empty, $('#book-panel').textContent]));
    """)
    assert "收盤：暫無五檔" in result[0] and "收盤：暫無分價量" in result[0]
    assert "POC" in result[1] and "百萬大單：買 2 筆 300 萬／賣 1 筆 100 萬" in result[1]
    assert "'/api/v2/orderbook?symbol=' + encodeURIComponent(sid)" in APP
    assert "if ($('#book-panel').hidden || document.hidden) return;" in _fn(APP, "loadBook")


def test_takeover_is_the_only_breathing_light():
    result = _node(DOM + """
    const alert = {symbol: 'AAAA', takeover_primary_glow: true, zone_low: 10, zone_high: 12, note: '僅提示結構'};
    const state = {side: 'holding', symbol: 'AAAA'};
    let live = {intraday_alerts: [alert]};
    const liveQuoteNow = () => live;
    """ + _fn(APP, "takeoverAlert") + "\n" + _fn(APP, "renderTakeover") + """
    const light = node('div'), out = [];
    const snap = () => { renderTakeover(light); out.push([$('#takeover').hidden, light.classList.contains('calm'), $('#takeover').textContent]); };
    snap();
    state.side = 'watching'; snap();
    state.side = 'holding'; state.symbol = 'BBBB'; snap();
    state.symbol = 'AAAA'; live = null; snap();
    console.log(JSON.stringify(out));
    """)
    assert result[0][:2] == [False, True] and "魚身滿足帶 10–12" in result[0][2]
    assert [r[:2] for r in result[1:]] == [[True, False]] * 3
    rule = CSS[CSS.index("#takeover {"):]
    assert "animation:glow-takeover 2.4s" in rule[:rule.index("}")]
    assert ".action-light.calm { animation:none !important; }" in CSS
    assert "@media (prefers-reduced-motion: reduce) { #takeover { animation:none !important; } }" in CSS
    assert "renderTakeover(" in _fn(APP, "renderAction")


def test_fugle_pill_only_when_renew_or_revoked():
    result = _node(DOM + _fn(APP, "renderFugle") + """
    const out = [];
    for (const s of [{}, {fugle_renew_warning: true, fugle_renew_days_left: 3}, {fugle_renew_warning: true, fugle_renew_days_left: -2},
                     {fugle_auth_revoked: true}]) {
      renderFugle({fugle_status: s});
      const p = $('#fugle-pill');
      out.push([p.hidden, p.textContent, p.classList.contains('revoked')]);
    }
    console.log(JSON.stringify(out));
    """)
    assert result[0] == [True, "", False]
    assert result[1] == [False, "富果續約倒數 3 天", False]
    assert result[2][1] == "富果續約已逾期 2 天"
    assert result[3][0] is False and result[3][2] is True and "停權" in result[3][1]
    assert "renderFugle(state.overview)" in APP


def test_scanner_skips_redraw_when_digest_unchanged():
    result = _node("""
    const state = {strategy: 'x'};
    """ + _fn(APP, "scanDigest") + """
    const groups = [{code: 'x', label: 'X'}];
    const pack = (px, extra) => {
      const s = Object.assign({status: 'computing', tabs: {x: [{symbol: 'A', defense_px: px}]}}, extra || {});
      return scanDigest(s, groups, c => s.tabs[c] || []);
    };
    console.log(JSON.stringify([pack(10) === pack(10, {computing_eta_s: 3}), pack(10) === pack(11)]));
    """)
    assert result == [True, False]
    body = APP[APP.index("const digest = scanDigest(s, groups, rows);"):]
    body = body[:body.index("clear(list);")]
    assert "if (digest === state.drawerDigest)" in body and "return;" in body
    assert "if (state.tab !== 'scan' || !state.drawerDigest)" in APP
    assert "if (b.dataset.sig === sig) continue;" in _fn(APP, "refreshQuotes")


def test_same_structure_label_and_missing_values_hidden():
    result = _node("""
    const state = {data: null};
    """ + _fn(APP, "sameStructure") + """
    const out = [];
    for (const d of [{payload: {levels: {level_note: 'defense_equals_invalidation_same_structure'}}},
                     {payload: {holding_view: {short_defense_px: 34.5, swing_invalidation_px: 34.5}}},
                     {payload: {holding_view: {short_defense_px: 34.5, swing_invalidation_px: 30}}},
                     {payload: {holding_view: {}}}, null]) {
      state.data = d;
      out.push(sameStructure());
    }
    console.log(JSON.stringify(out));
    """)
    assert result == [True, True, False, False, False]
    assert APP.count("'同結構防線'") >= 3
    assert "closePx == null ? ''" in APP
    assert "if (r.defense_px != null)" in APP and "if (r.invalidation_px != null)" in APP


def test_bear_fold_uses_pressure_word_and_closed_basis():
    assert "=== 'bear' ? '壓 ' : '守 '" in APP
    assert "marketShut(live)" in APP and "收盤價 " in APP


def test_chip_hover_two_layers_with_honest_dash():
    result = _node("""
    const fmtPx = v => String(v);
    """ + _fn(CANVAS, "ymdKey") + "\n" + _fn(CANVAS, "chipHoverRows") + """
    const chips = [{date: '20260105', foreign_net: 120, trust_net: -3, margin_chg: null, mkt_vwap_20d: 50.5}];
    console.log(JSON.stringify([chipHoverRows(chips, '2026-01-05', false), chipHoverRows(chips, '2026-01-06', false)]));
    """)
    hit, miss = result
    assert "外資 +120　投信 -3" in hit["rows"] and "融資增減 —" in hit["rows"]
    assert hit["rows"][hit["split"]:] == ["市場 20 日均價參考（非持倉成本）", "50.5"]
    assert miss["rows"][-1] == "—" and "外資 —　投信 —" in miss["rows"]
    assert "daily_chips" in APP and "成本線" not in CANVAS


def test_chart_layers_subwave_spike_and_fib():
    assert "layers.expand" in CANVAS and "layers.spike" not in CANVAS
    for label in ("回檔觀察帶", "反彈壓力帶", "目前所在回檔帶"):
        assert label in CANVAS
    assert "z.label" not in CANVAS
    assert "fib:false" in APP.replace(" ", "")
    assert "isLiveQuote(live)" in CANVAS[CANVAS.index("provisionalX != null"):][:80]


def test_river_reference_sentence_and_heat_vanguard_dedupe():
    assert "foundry_pe_ceiling" in _fn(APP, "renderRiver")
    assert "n.kind === 'foundry_pe_ceiling'" in _fn(APP, "renderRiver")
    assert "n.kind !== 'foundry_pe_ceiling'" not in _fn(APP, "renderRiver")
    assert "vanguard_symbol !== " in APP
    assert ".heat-metrics span, .heat-badge { white-space:nowrap; }" in CSS


def test_mobile_chips_header_and_minute_tabs():
    assert ".chip-cell { min-height:44px; min-width:18px; width:18px; height:44px;" in MOBILE
    assert "flex-basis: 100%" not in MOBILE[MOBILE.index(".chip-10"):][:200]
    assert ".tb-id { grid-column:2; grid-row:1;" in MOBILE
    assert ".tb-quote { grid-column:2; grid-row:2;" in MOBILE
    assert "#m-tf.show { order:2; display:flex;" in MOBILE
    assert "#toolbar #seg-tf { display:none; }" in MOBILE
    assert "#m-tf { display:none; }" in CSS[:CSS.index("@media (max-width:768px)")]


def test_timeframe_highlight_and_layer_count_follow_state():
    assert "function syncTfActive(" in APP and "function paintLayerCount(" in APP
    assert "#seg-layers button { display:block; width:100%; padding:7px; text-align:left; font-size:14px; height:auto;" in CSS


def test_new_css_fonts_not_below_13px():
    sizes = [float(x) for x in re.findall(r"font-size:\s*(\d+(?:\.\d+)?)px", CSS)]
    assert sizes and min(sizes) >= 13
