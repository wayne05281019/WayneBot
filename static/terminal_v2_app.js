/* Phase 4A 終端 v2：頁面狀態、切股、卡片。數字與文案全部來自 presentation。 */
(function () {
  'use strict';

  var state = {
    symbol: '',
    tf: '60m',
    view: '55',
    basis: 'adj',
    page: 'wave',
    layers: { macro: true, pattern: true, lines: true, sub: false, ma: false, spike: false, fib: false },
    data: null,
    controller: null,
    seq: 0
  };
  var cache = new Map();
  var $ = function (sel) { return document.querySelector(sel); };
  var STATUS_TEXT = {
    ok: '',
    partial_today: '今日分 K 未齊',
    stale_prev_day: '分 K 只到前一交易日',
    unavailable_frozen: '凍結或興櫃：無分 K 來源',
    missing: '分 K 缺資料（不以日 K 充數）'
  };

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
    return node;
  }

  function toast(msg) {
    var t = $('#toast');
    t.textContent = msg;
    t.classList.add('show');
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () { t.classList.remove('show'); }, 4000);
  }

  function readUrl() {
    var path = location.pathname.replace(/\/+$/, '');
    var tail = path.indexOf('/terminal-v2/') === 0 ? path.slice('/terminal-v2/'.length) : '';
    var qs = new URLSearchParams(location.search);
    state.symbol = (tail || document.body.getAttribute('data-initial-symbol') || qs.get('symbol') || '2330').toUpperCase();
    if (qs.get('tf') === '30m') state.tf = '30m';
    if (qs.get('view') === '35') state.view = '35';
    if (qs.get('page') === 'river' || qs.get('page') === 'heat') state.page = qs.get('page');
  }

  function syncUrl() {
    var qs = new URLSearchParams();
    if (state.tf !== '60m') qs.set('tf', state.tf);
    if (state.view !== '55') qs.set('view', state.view);
    if (state.page !== 'wave') qs.set('page', state.page);
    var q = qs.toString();
    history.replaceState(null, '', '/terminal-v2/' + encodeURIComponent(state.symbol) + (q ? '?' + q : ''));
  }

  function setActive(groupSel, attr, value) {
    document.querySelectorAll(groupSel + ' button').forEach(function (b) {
      b.classList.toggle('active', b.getAttribute(attr) === value);
    });
  }

  function load(symbol) {
    var sid = String(symbol || '').trim().toUpperCase();
    if (!/^[0-9A-Z]{2,8}$/.test(sid)) { toast('代號格式不對'); return; }
    state.symbol = sid;
    syncUrl();
    document.querySelectorAll('.ph-symbol').forEach(function (n) { n.textContent = sid; });
    var key = sid + '|' + state.tf;
    if (state.controller) state.controller.abort();
    var hit = cache.get(key);
    if (hit && Date.now() - hit.at < 30000) {
      state.data = hit.data;
      renderAll();
      return;
    }
    var ctrl = new AbortController();
    state.controller = ctrl;
    var seq = ++state.seq;
    $('#tb-status').textContent = '載入 ' + sid + '…';
    fetch('/api/v2/chart-payload?symbol=' + encodeURIComponent(sid) + '&tf=' + state.tf + '&mode=auto', { signal: ctrl.signal })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
      .then(function (res) {
        if (seq !== state.seq) return;
        if (!res.ok) {
          $('#tb-status').textContent = sid + '：' + (res.body.error || '讀取失敗');
          return;
        }
        cache.set(key, { at: Date.now(), data: res.body });
        if (cache.size > 12) cache.delete(cache.keys().next().value);
        state.data = res.body;
        renderAll();
      })
      .catch(function (err) {
        if (err && err.name === 'AbortError') return;
        if (seq === state.seq) $('#tb-status').textContent = sid + '：連線失敗';
      });
  }

  function renderHeader(p) {
    var h = p.header || {};
    $('#hdr-symbol').textContent = h.symbol || state.symbol;
    $('#hdr-name').textContent = h.name || '';
    var badges = clear($('#hdr-badges'));
    (h.badges || []).forEach(function (b) { badges.appendChild(el('span', 'badge ' + b.level, b.label)); });
    var dir = h.change == null ? '' : (h.change >= 0 ? 'up' : 'down');
    $('#hdr-price').textContent = h.price_text || '—';
    $('#hdr-price').className = 'hdr-price num ' + dir;
    $('#hdr-change').textContent = (h.change_text || '—') + ' ' + (h.change_pct_text || '');
    $('#hdr-change').className = 'hdr-change num ' + dir;
    $('#hdr-ts').textContent = h.quote_mode === 'close_fixed' ? '收盤定格 ' + (h.quote_ts || '') : '盤中 ' + (h.quote_ts || '');
    var dot = $('#hdr-dot');
    var cls = 'dot-grey';
    if (h.quote_mode === 'intraday_live') {
      var age = (Date.now() - Date.parse(String(h.quote_ts || '').replace(' ', 'T') + ':00+08:00')) / 1000;
      cls = age < 15 ? 'dot-green' : age <= 60 ? 'dot-amber' : 'dot-red';
    }
    dot.className = 'status-dot ' + cls;
    var reg = h.market_regime || {};
    var light = $('#hdr-regime');
    light.textContent = reg.label || '大盤 —';
    light.className = 'regime-light ' + (reg.level || '');
  }

  function renderCard1(p) {
    var card = clear($('#card1'));
    var d = p.discipline_1line || {};
    card.appendChild(el('div', 'discipline ' + (d.level || 'neutral'), d.text || '—'));
    var b = p.regime_banner;
    if (b) card.appendChild(el('div', 'banner ' + b.level, b.title + (b.honesty ? '・' + b.honesty : '')));
    card.appendChild(el('div', 'quick', ((p.verdict || {}).primary_name_zh || '') + '｜' + ((p.quick_read || {}).text || '')));
    if (b && b.underlying_structure_ref) card.appendChild(el('div', 'sub-ref', b.underlying_structure_ref.text));
  }

  function renderCard2(p) {
    var card = clear($('#card2'));
    var lines = p.three_lines || {};
    card.appendChild(el('h3', null, '三線執行價位' + (lines.dual_basis ? '（還原／原價）' : '')));
    var table = el('table', 'lines');
    (lines.rows || []).forEach(function (r) {
      var tr = el('tr');
      var name = el('td', 'k-' + r.key, r.label);
      var px = el('td', 'px', r.px_text);
      if (r.raw_text) px.appendChild(el('span', 'raw-sub', r.raw_text));
      tr.appendChild(name);
      tr.appendChild(px);
      tr.appendChild(el('td', 'dist', r.dist_text));
      table.appendChild(tr);
    });
    card.appendChild(table);
    var tv = p.targets_view || {};
    var tbox = el('div', 'targets');
    if (tv.suppressed_reason) tbox.appendChild(el('div', 'elim', '目標暫停：' + tv.suppressed_reason));
    (tv.rows || []).forEach(function (t, i) {
      var row = el('div', 't-row ' + t.status);
      row.appendChild(el('span', 't-px', 'T' + (i + 1) + ' ' + t.px_text + (t.log_text ? '／對數 ' + t.log_text : '')));
      row.appendChild(el('span', null, 'R/R ' + t.rr_text));
      row.appendChild(el('span', null, t.status_text));
      row.title = t.anchor_note || '';
      tbox.appendChild(row);
    });
    if ((tv.rows || []).length) tbox.appendChild(el('div', 'elim', tv.rr_note || ''));
    card.appendChild(tbox);
    var scen = el('div', 'scen');
    ((p.conditional_scenarios || {}).lines || []).forEach(function (s) { scen.appendChild(el('div', null, s)); });
    card.appendChild(scen);
    var ladder = p.support_ladder || [];
    if (ladder.length) {
      var det = el('details', 'ladder');
      det.appendChild(el('summary', null, '完整支撐壓力梯（' + ladder.length + '）'));
      ladder.forEach(function (r) { det.appendChild(el('div', null, r.px_text + '　' + (r.label || '') + '　' + r.dist_text)); });
      card.appendChild(det);
    }
  }

  function renderCard3(p) {
    var card = clear($('#card3'));
    var grid = el('div', 'cells');
    (p.status_cells || []).forEach(function (c) {
      var cell = el('div', 'cell' + (c.reliable === false ? ' unreliable' : ''));
      cell.appendChild(el('div', 'c-label', c.label));
      cell.appendChild(el('div', 'c-val', c.value));
      if (c.note) cell.title = String(c.note);
      grid.appendChild(cell);
    });
    card.appendChild(grid);
    var warns = p.health_warnings || [];
    if (warns.length) {
      var box = el('div', 'warns');
      warns.slice(0, 3).forEach(function (w) { box.appendChild(el('div', null, '・' + w.text)); });
      card.appendChild(box);
    }
  }

  function renderCard4(p) {
    var card = clear($('#card4'));
    var alts = p.alternatives || [];
    var elim = p.elim_rows || [];
    var head = el('div', 'c4-head');
    head.appendChild(el('span', null, '次候選 ' + alts.length + '・刪去表 ' + elim.length));
    head.appendChild(el('span', null, card.classList.contains('collapsed') ? '▸' : '▾'));
    head.addEventListener('click', function () {
      card.classList.toggle('collapsed');
      renderCard4(p);
    });
    card.appendChild(head);
    if (card.classList.contains('collapsed')) return;
    alts.forEach(function (a) { card.appendChild(el('div', 'elim', '次候選：' + a.name + '（' + (a.direction || '—') + '）')); });
    elim.forEach(function (r) { card.appendChild(el('div', 'elim', r.name + '：' + (r.reject_reasons || []).join('、'))); });
  }

  function renderCharts() {
    var d = state.data;
    if (!d || state.page !== 'wave') return;
    var p = d.presentation || {};
    var payload = d.payload || {};
    var layout = {};
    var status = d.intraday_status;
    var compact = state.view === '35';
    layout.daily = window.TV2Canvas.drawPane($('#pane-daily .layer-base'), $('#pane-daily .layer-hud'), {
      pane: 'daily', bars: payload.bars_daily || [], segments: payload.overlay_segments || [], presentation: p,
      layers: state.layers, basis: state.basis, compact: compact, tf: state.tf,
      hudTitle: '日K ' + (state.basis === 'adj' ? '還原' : '原始・結構線隱藏')
    });
    var unavailable = null;
    if (status === 'unavailable_frozen' || status === 'missing') unavailable = STATUS_TEXT[status];
    layout.minute = window.TV2Canvas.drawPane($('#pane-minute .layer-base'), $('#pane-minute .layer-hud'), {
      pane: 'minute', bars: payload['bars_' + state.tf] || [], segments: payload.overlay_segments || [], presentation: p,
      layers: state.layers, basis: 'raw', compact: false, tf: state.tf, unavailable: unavailable,
      hudTitle: state.tf + ' 原始' + (STATUS_TEXT[status] ? '・' + STATUS_TEXT[status] : '')
    });
    window.__tv2Layout = layout;
  }

  function renderAll() {
    var d = state.data;
    if (!d) return;
    var p = d.presentation || {};
    renderHeader(p);
    renderCard1(p);
    renderCard2(p);
    renderCard3(p);
    renderCard4(p);
    $('#tb-status').textContent = (d.as_of_date || '') + (STATUS_TEXT[d.intraday_status] ? '・' + STATUS_TEXT[d.intraday_status] : '');
    document.title = (p.header || {}).symbol + ' ' + ((p.header || {}).name || '') + '｜終端 v2';
    renderCharts();
    window.__tv2Ready = { symbol: state.symbol, tf: state.tf, view: state.view, at: Date.now() };
  }

  var rafId = 0;
  function scheduleCharts() {
    cancelAnimationFrame(rafId);
    rafId = requestAnimationFrame(renderCharts);
  }

  function showPage(page) {
    state.page = page;
    setActive('.tb-center', 'data-page', page);
    document.querySelectorAll('.page').forEach(function (s) { s.classList.toggle('active', s.id === 'page-' + page); });
    syncUrl();
    if (page === 'wave') scheduleCharts();
  }

  function bind() {
    document.querySelectorAll('.tb-center .pill').forEach(function (b) {
      b.addEventListener('click', function () { showPage(b.getAttribute('data-page')); });
    });
    document.querySelectorAll('#seg-tf button').forEach(function (b) {
      b.addEventListener('click', function () {
        state.tf = b.getAttribute('data-tf');
        setActive('#seg-tf', 'data-tf', state.tf);
        load(state.symbol);
      });
    });
    document.querySelectorAll('#seg-view button').forEach(function (b) {
      b.addEventListener('click', function () {
        state.view = b.getAttribute('data-view');
        setActive('#seg-view', 'data-view', state.view);
        $('#panes').setAttribute('data-view', state.view);
        syncUrl();
        scheduleCharts();
      });
    });
    document.querySelectorAll('#seg-basis button').forEach(function (b) {
      b.addEventListener('click', function () {
        state.basis = b.getAttribute('data-basis');
        setActive('#seg-basis', 'data-basis', state.basis);
        scheduleCharts();
      });
    });
    document.querySelectorAll('#seg-layers button').forEach(function (b) {
      b.addEventListener('click', function () {
        var k = b.getAttribute('data-layer');
        state.layers[k] = !state.layers[k];
        b.classList.toggle('active', state.layers[k]);
        scheduleCharts();
      });
    });
    var search = $('#search');
    search.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { load(search.value); search.blur(); }
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === '/' && document.activeElement !== search) { e.preventDefault(); search.focus(); search.select(); }
      if (e.key === 'Escape') {
        search.blur();
        var c4 = $('#card4');
        if (!c4.classList.contains('collapsed') && state.data) { c4.classList.add('collapsed'); renderCard4(state.data.presentation || {}); }
        $('#toast').classList.remove('show');
      }
    });
    $('#btn-scanner').addEventListener('click', function () {
      fetch('/api/v2/scanner').then(function (r) { return r.json(); }).then(function (j) {
        var n = (j.tab_labels || []).reduce(function (s, t) { return s + t.count; }, 0);
        var st = j.status === 'ready' ? '已備妥' : j.status === 'computing' ? '背景計算中' : '暫不可用';
        toast('選股 ' + (j.as_of_date || '') + '：候選 ' + n + ' 檔（' + st + '）・抽屜 Phase 4B 上線');
      }).catch(function () { toast('選股讀取失敗'); });
    });
    if (window.ResizeObserver) new ResizeObserver(scheduleCharts).observe($('#panes'));
    else window.addEventListener('resize', scheduleCharts);
  }

  readUrl();
  setActive('#seg-tf', 'data-tf', state.tf);
  setActive('#seg-view', 'data-view', state.view);
  $('#panes').setAttribute('data-view', state.view);
  bind();
  showPage(state.page);
  load(state.symbol);
})();
