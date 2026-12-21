/* 終端 v2：定格主判和即時疊層分開保存。 */
(function () {
  'use strict';

  var state = {
    symbol: '',
    tf: '60m',
    view: '55',
    basis: 'adj',
    page: 'wave',
    layers: { macro: true, pattern: true, lines: true, sub: true, ma: false, spike: false, fib: false },
    viewport: {}, live: null, tab: 'scan', strategy: '', picks: [],
    tickTimer: 0, drawerTimer: 0, drawerSeq: 0,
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
    if (['30m', 'intraday'].includes(qs.get('tf'))) state.tf = qs.get('tf');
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

  function load(symbol, pick) {
    var sid = String(symbol || '').trim().toUpperCase();
    if (!/^[0-9A-Z]{2,8}$/.test(sid)) { toast('代號格式不對'); return; }
    var seq = ++state.seq;
    clearTimeout(state.tickTimer);
    if (state.symbol !== sid) {
      state.viewport = {};
      state.live = null;
      $('#side').style.visibility = 'hidden';
      $('#hdr-symbol').textContent = sid;
      for (const field of ['name','badges','price','change','ts','regime']) clear($('#hdr-' + field));
    }
    state.pick = pick || null;
    $('#clear-overlay').hidden = state.pick?.entry_ref_px == null;
    state.symbol = sid;
    state.data = null;
    window.__tv2Layout = {};
    window.__tv2Ready = null;
    $('#trigger').hidden = true;
    $('#panes').style.visibility = 'hidden';
    updateStar();
    syncUrl();
    document.querySelectorAll('.ph-symbol').forEach(function (n) { n.textContent = sid; });
    var tf = state.tf === 'intraday' ? '60m' : state.tf;
    var key = sid + '|' + tf;
    if (state.controller) state.controller.abort();
    var hit = cache.get(key);
    var ctrl = new AbortController();
    state.controller = ctrl;
    if (hit && Date.now() - hit.at < 30000) {
      state.data = hit.data;
      renderAll();
      return;
    }
    $('#tb-status').textContent = '載入 ' + sid + '…';
    fetch('/api/v2/chart-payload?symbol=' + encodeURIComponent(sid) + '&tf=' + tf + '&mode=auto', { signal: ctrl.signal })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
      .then(function (res) {
        if (seq !== state.seq) return;
        if (!res.ok) {
          $('#tb-status').textContent = sid + '：查無完整行情';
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

  function tone(value) {
    return value > 0 ? 'up' : value < 0 ? 'down' : 'flat';
  }

  function renderHeader(p) {
    var h = p.header || {};
    $('#hdr-symbol').textContent = h.symbol || state.symbol;
    $('#hdr-name').textContent = h.name || '';
    var badges = clear($('#hdr-badges'));
    (h.badges || []).forEach(function (b) { badges.appendChild(el('span', 'badge ' + b.level, b.label)); });
    var dir = tone(h.change);
    $('#hdr-price').textContent = h.price_text || '—';
    $('#hdr-price').title = h.limit_up == null ? '' : '漲停 ' + h.limit_up + '／跌停 ' + h.limit_down;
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
    card.appendChild(el('div', 'quick', (p.quick_read || {}).text));
    if (b && b.underlying_structure_ref) card.appendChild(el('div', 'sub-ref', b.underlying_structure_ref.text));
  }

  function renderCard2(p) {
    var card = clear($('#card2'));
    var lines = p.three_lines || {};
    card.appendChild(el('h3', null, '三線執行價位' + (lines.dual_basis_note ? '（' + lines.dual_basis_note + '）' : '')));
    var table = el('table', 'lines');
    (lines.rows || []).forEach(function (r) {
      var tr = el('tr');
      var name = el('td', 'k-' + r.key, r.label);
      var px = el('td', 'px', r.px_text);
      if (r.raw_text) px.appendChild(el('span', 'raw-sub', r.raw_text));
      tr.appendChild(name);
      tr.appendChild(px);
      var dist = el('td', 'dist', r.distance_text);
      dist.dataset.line = r.key === 'defense_invalidation' ? 'defense' : r.key;
      tr.appendChild(dist);
      table.appendChild(tr);
    });
    card.appendChild(table);
    var tv = p.targets_view || {};
    var tbox = el('div', 'targets');
    if (tv.empty_text) tbox.appendChild(el('div', 'elim', tv.empty_text));
    (tv.rows || []).forEach(function (t) {
      var row = el('div', 't-row ' + t.status);
      row.appendChild(el('span', 't-px', t.label + ' ' + t.px_text + (t.log_text ? '／對數 ' + t.log_text : '')));
      row.appendChild(el('span', null, 'R/R ' + t.rr_text));
      row.appendChild(el('span', null, t.status_text));
      row.title = t.anchor_note || '';
      tbox.appendChild(row);
    });
    if ((tv.rows || []).length) tbox.appendChild(el('div', 'elim', tv.rr_note || ''));
    card.appendChild(tbox);
    var scen = el('div', 'scen');
    p.conditional_scenarios.lines.forEach((s, i) => {
      const line = el('div');
      const parts = s.split('→');
      line.append(parts[0]);
      if (parts.length > 1) line.append(el('span', p.scenario_tones[i], '→'), parts[1]);
      scen.appendChild(line);
    });
    card.appendChild(scen);
    var ladder = p.support_ladder || [];
    if (ladder.length) {
      const preview = el('div', 'ladder-preview');
      for (const r of p.ladder_preview) preview.appendChild(el('span', '', r.role + ' ' + r.px_text));
      card.appendChild(preview);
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
    card.appendChild(el('div', 'ranges'));
    renderRanges(p.ranges);
  }

  function renderRanges(ranges) {
    var row = clear($('.ranges'));
    for (const [key, name] of [['today', '今日'], ['year', '52W']]) {
      const range = ranges && ranges[key];
      const label = el('span', 'range', name + (range ? ' ' + range.low + '–' + range.high : ' —'));
      if (range) {
        const mark = el('i');
        mark.style.left = range.position + '%';
        label.appendChild(el('span', 'track')).appendChild(mark);
      }
      row.appendChild(label);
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
    alts.forEach(function (a) { card.appendChild(el('div', 'elim', '次候選：' + a.name + '（' + ({bull:'偏多',bear:'偏空',both:'待變'}[a.direction] || '中性') + '）')); });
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
    const live = state.live || {};
    const tape = state.tf === 'intraday';
    const daily = payload.bars_daily.slice();
    if (live.live_daily_bar && live.live_date > daily.at(-1).trade_date) daily.push(live.live_daily_bar);
    const scan = state.pick && state.pick.entry_ref_px != null ?
      [['entry_ref', '切入'], ['defense', '防守'], ['invalidation', '失效'], ['confirm', '確認']]
        .filter(([k]) => state.pick[k + '_px'] != null)
        .map(([k, name]) => ({key:k, price:state.pick[k + '_px'], text:name + ' ' + state.pick[k + '_px']})) : null;
    const byTime = new Map((payload['bars_' + state.tf] || []).map(b => [b.timestamp, b]));
    for (const b of live['live_bars_' + state.tf] || []) {
      if (b.trade_date > d.as_of_date) byTime.set(b.timestamp, b);
    }
    const minute = tape ? (live.intraday_points || []).map(b => ({
      ...b, trade_date:live.live_date, timestamp:live.live_date + ' ' + b.time, ohlc_raw:b
    })) : Array.from(byTime.values());
    const unavailable = tape ? (minute.length < 2 ? live.intraday_note || '尚無今日分時' : null) :
      (status === 'unavailable_frozen' && !minute.some(b => b.is_live_overlay) || !minute.length ? STATUS_TEXT[status] : null);
    layout.minute = window.TV2Canvas.drawPane($('#pane-minute .layer-base'), $('#pane-minute .layer-hud'), {
      pane: 'minute', bars: minute, segments: payload.overlay_segments || [], presentation: p,
      layers: state.layers, basis: 'raw', compact: false, tf: state.tf, unavailable, tape, scan, live,
      viewport: state.viewport[state.tf],
      hudTitle: tape ? '分時' + (minute.some(b => b.vwap != null) ? '・虛線近似均價' : '') :
        state.tf + ' 原始' + (STATUS_TEXT[status] ? '・' + STATUS_TEXT[status] : '')
    });
    layout.daily = window.TV2Canvas.drawPane($('#pane-daily .layer-base'), $('#pane-daily .layer-hud'), {
      pane: 'daily', bars: daily, segments: payload.overlay_segments || [], presentation: p,
      viewport: state.viewport.daily, brush: layout.minute.visible, scan: state.basis === 'adj' ? scan : null,
      layers: state.layers, basis: state.basis, compact: compact, tf: state.tf, live,
      hudTitle: '日K ' + (state.basis === 'adj' ? '還原' : '原始・結構線隱藏')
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
    $('#tb-status').textContent = '日量 ' + (p.header.volume ?? '—');
    document.title = (p.header || {}).symbol + ' ' + ((p.header || {}).name || '') + '｜終端 v2';
    $('#panes').style.visibility = $('#side').style.visibility = '';
    renderCharts();
    window.__tv2Ready = { symbol: state.symbol, tf: state.tf, view: state.view, at: Date.now() };
    if (d.payload.meta.is_liquidity_frozen) window.__tv2Ready.live = 'frozen';
    else pollLive(state.seq);
  }

  const triggers = {normal:'未觸價', confirm_touched:'觸及確認', defense_breached:'穿越防守', invalidation_breached:'穿越失效'};
  async function pollLive(seq) {
    const start = performance.now();
    let stop = false;
    try {
      const resp = await fetch('/api/v2/live-tick?symbol=' + state.symbol + '&include_intraday=1', {signal:state.controller.signal});
      const q = await resp.json();
      if (seq !== state.seq) return;
      stop = q.skip_polling;
      const p = state.data.presentation;
      state.live = q;
      const bar = $('#trigger');
      bar.hidden = true;
      if (q.live_status === 'ok') {
        const h = p.header;
        const badges = h.badges.slice();
        if (q.ex_rights_note) badges.push({level:'caution',label:q.ex_rights_note});
        renderHeader({...p,header:{...h, ...q, badges}});
        $('#hdr-ts').textContent = '官方 ' + h.as_of_date + ' · ' + (stop ? '收盤 ' : '即時 ') + q.live_date + ' ' + q.update_time;
        $('#hdr-dot').className = 'status-dot ' + (stop ? 'dot-grey' : 'dot-green');
        const label = stop && q.live_date === h.as_of_date && !q.live_daily_bar ? '日量 ' : '今日量 ';
        const volume = q.volume == null ? '' : label + q.volume + (q.estimated_volume == null ? '' : ' · 預估 ' + q.estimated_volume);
        $('#tb-status').textContent = volume;
        bar.hidden = q.trigger_state === 'normal';
        bar.className = q.trigger_state;
        bar.textContent = [triggers[q.trigger_state], q.session_confirm_note].filter(Boolean).join(' ｜ ');
        for (const cell of document.querySelectorAll('[data-line]')) {
          cell.textContent = q.distances[cell.dataset.line] || '—';
        }
        renderRanges(q.ranges || p.ranges);
      } else {
        renderHeader(p);
        renderRanges(p.ranges);
        document.querySelectorAll('[data-line]').forEach((cell, i) => { cell.textContent = p.three_lines.rows[i].distance_text; });
        $('#tb-status').textContent = '日量 ' + (p.header.volume ?? '—');
        if (!stop || q.live_status === 'stale_prev_day') $('#hdr-ts').textContent = '即時未更新・官方 ' + p.header.as_of_date;
      }
      renderCharts();
      window.__tv2Ready.live = q.live_status;
    } catch (err) {
      if (seq === state.seq) $('#hdr-dot').className = 'status-dot dot-red';
    } finally {
      if (!stop && seq === state.seq) {
        state.tickTimer = setTimeout(() => pollLive(seq), Math.max(250, 4000 - (performance.now() - start)));
      }
    }
  }

  function animateView(key, view, count, anchor, fraction) {
    const current = state.viewport[key] || {count:view.count, left:view.left};
    state.viewport[key] = current;
    cancelAnimationFrame(current.frame);
    current.target = count;
    const clamp = (x, n) => Math.max(0, Math.min(x, view.total - n));
    const goal = clamp(anchor - fraction * count, count);
    function step() {
      if (state.viewport[key] !== current) return;
      const done = Math.abs(count - current.count) + Math.abs(goal - current.left) < .025;
      current.count = done ? count : current.count + (count - current.count) * .3;
      current.left = done ? goal : current.left + (goal - current.left) * .3;
      renderCharts();
      if (!done) current.frame = requestAnimationFrame(step);
    }
    current.frame = requestAnimationFrame(step);
  }

  function bindPane(name) {
    const canvas = $('#pane-' + name + ' .layer-base');
    const pane = () => (window.__tv2Layout || {})[name];
    canvas.addEventListener('wheel', e => {
      e.preventDefault();
      const p = pane();
      if (!p || !p.visible || (name === 'minute' && state.tf === 'intraday')) return;
      const key = name === 'daily' ? name : state.tf;
      const v = p.visible;
      const frac = Math.max(0, Math.min(1, (e.offsetX - p.plot.x0) / v.width));
      const prev = state.viewport[key]?.target || v.count;
      const factor = e.ctrlKey ? .014 : e.deltaMode ? .07 : .0025;
      const count = Math.min(v.total, Math.max(name === 'daily' ? 2 : 5, prev * Math.exp(e.deltaY * factor)));
      animateView(key, v, count, v.left + frac * v.count, frac);
    }, {passive:false});
    const hover = e => {
      const p = pane();
      if (!p?.hover) return;
      p.hover(e?.offsetX);
      const other = window.__tv2Layout[name === 'minute' ? 'daily' : 'minute'];
      other?.hover?.(null, p.highlight);
    };
    canvas.addEventListener('mousemove', hover);
    canvas.addEventListener('mouseleave', () => hover(null));
    if (name === 'daily') canvas.addEventListener('dblclick', e => {
      const date = pane()?.hit?.(e.offsetX);
      const m = window.__tv2Layout.minute;
      if (!date || !m?.visible || state.tf === 'intraday') return;
      const center = m.centerFor(date);
      if (center == null) return toast('此日無分 K 資料');
      animateView(state.tf, m.visible, m.visible.count, center, .5);
    });
  }

  const watchKey = 'wayne.tv2.watch';
  function watched() {
    try {
      return JSON.parse(localStorage.getItem(watchKey) || '[]').filter(s => /^[0-9A-Z]{2,8}$/.test(s)).slice(0, 40);
    } catch { return []; }
  }
  function updateStar() {
    const on = watched().includes(state.symbol);
    $('#star').textContent = on ? '★' : '☆';
    $('#star').setAttribute('aria-pressed', String(on));
  }
  function toggleStar() {
    const ids = watched(), i = ids.indexOf(state.symbol);
    if (i >= 0) ids.splice(i, 1);
    else if (ids.length < 40) ids.push(state.symbol);
    else return toast('自選上限 40 檔');
    try { localStorage.setItem(watchKey, JSON.stringify(ids)); }
    catch { return toast('瀏覽器無法儲存自選'); }
    updateStar();
    if (state.tab === 'watch' && !$('#drawer').inert) drawer(true);
  }
  function selectRow(row) {
    showPage('wave');
    load(row.symbol, state.tab === 'scan' ? row : null);
    document.querySelectorAll('.stock-row').forEach(b => {
      b.classList.toggle('active', b.dataset.symbol === row.symbol);
      if (b.classList.contains('active')) b.scrollIntoView({block:'nearest'});
    });
  }
  async function refreshQuotes(seq) {
    const ids = state.picks.map(r => r.symbol).slice(0, 40);
    if (!ids.length) return;
    try {
      const resp = await fetch('/api/v2/watchlist-quotes?symbols=' + encodeURIComponent(ids.join(',')));
      const data = await resp.json();
      if (seq !== state.drawerSeq) return;
      for (const q of data.quotes || []) {
        const b = document.querySelector('.stock-row[data-symbol="' + q.symbol + '"]');
        if (!b) continue;
        b.querySelector('i').className = q.trigger_state;
        b.querySelector('i').title = triggers[q.trigger_state];
        const price = b.querySelector('strong');
        price.className = tone(q.change ?? q.pct_change);
        price.textContent = q.price != null ? q.price + '  ' + q.change_pct_text : '無即時價';
        if (q.trigger_state !== 'normal') {
          price.prepend(el('span', 'touch ' + q.trigger_state, triggers[q.trigger_state]));
        }
      }
      if (data.skip_polling) return;
    } catch {
      if (seq === state.drawerSeq) $('#drawer-info').textContent = '即時行情暫時無法更新';
    }
    if (seq === state.drawerSeq) state.drawerTimer = setTimeout(() => refreshQuotes(seq), 12000);
  }
  async function drawer(open) {
    const seq = ++state.drawerSeq;
    clearTimeout(state.drawerTimer);
    $('#drawer').inert = !open;
    $('#drawer').classList.toggle('open', open);
    document.body.classList.toggle('drawer-open', open);
    $('#btn-scanner').setAttribute('aria-expanded', String(open));
    if (!open) return;
    const tabs = clear($('#strategies')), list = clear($('#drawer-list')), info = $('#drawer-info');
    setActive('.drawer-head', 'data-tab', state.tab);
    state.picks = [];
    if (state.tab === 'scan') {
      info.textContent = '讀取選股…';
      try {
        const resp = await fetch('/api/v2/scanner');
        const s = await resp.json();
        if (seq !== state.drawerSeq) return;
        if (!resp.ok) throw Error();
        const groups = [...s.tab_labels, {code:'exhaust_warnings',label:'末段耗盡警戒'},
          {code:'disposition_watchlist',label:'處置觀察'}];
        const rows = code => s.tabs[code] || s[code] || [];
        if (!state.strategy) state.strategy = (groups.find(g => rows(g.code).length) || groups[0]).code;
        for (const group of groups) {
          const btn = el('button', group.code === state.strategy ? 'active' : '', group.label + ' (' + rows(group.code).length + ')');
          btn.onclick = () => { state.strategy = group.code; drawer(true); };
          tabs.appendChild(btn);
        }
        state.picks = rows(state.strategy);
        info.textContent = [s.as_of_date, s.status === 'ready' ? '型態吻合分數' : s.status === 'computing' ? '背景計算中' : '暫不可用',
          s.heatmap_stale ? '資金表過期 ' + (s.heatmap_as_of || '') : ''].filter(Boolean).join(' · ');
        if (s.status === 'computing') setTimeout(() => { if (seq === state.drawerSeq) drawer(true); }, 4000);
      } catch {
        if (seq === state.drawerSeq) info.textContent = '選股暫時無法讀取';
        return;
      }
    } else {
      state.picks = watched().map(symbol => ({symbol}));
      info.textContent = '本機自選 ' + state.picks.length + ' / 40 · 點頂欄星號增刪';
    }
    if (!state.picks.length) list.appendChild(el('div', 'elim', '目前沒有標的'));
    for (const r of state.picks) {
      const b = el('button', 'stock-row' + (state.symbol === r.symbol ? ' active' : ''));
      b.dataset.symbol = r.symbol;
      b.append(el('i', 'normal'), el('span', '', r.symbol + ' ' + (r.name || '')), el('strong', '', '—'));
      if (r.match_score != null) {
        const sub = el('small', '', '吻合 ' + r.match_score + ' · 切入 ' + (r.entry_ref_px ?? '—'));
        sub.append('　防守 ', el('b', 'guard', r.defense_px ?? '—'), '　失效 ', el('b', 'invalid', r.invalidation_px ?? '—'),
          '　確認 ' + (r.confirm_px ?? '—'));
        b.appendChild(sub);
      }
      b.onclick = () => selectRow(r);
      list.appendChild(b);
    }
    refreshQuotes(seq);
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
    $('#clear-overlay').onclick = () => {
      state.pick = null;
      $('#clear-overlay').hidden = true;
      renderCharts();
    };
    document.querySelectorAll('.tb-center .pill').forEach(function (b) {
      b.addEventListener('click', function () { showPage(b.getAttribute('data-page')); });
    });
    document.querySelectorAll('#seg-tf button').forEach(function (b) {
      b.addEventListener('click', function () {
        state.tf = b.getAttribute('data-tf');
        setActive('#seg-tf', 'data-tf', state.tf);
        load(state.symbol, state.pick);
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
      if (e.key === 'Enter') { drawer(false); showPage('wave'); load(search.value); search.blur(); }
    });
    document.addEventListener('keydown', function (e) {
      if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing) return;
      if (e.key === '/' && document.activeElement !== search) { e.preventDefault(); search.focus(); search.select(); return; }
      if (document.activeElement === search && e.key !== 'Escape') return;
      if (['1','2','3'].includes(e.key)) showPage(['wave','river','heat'][Number(e.key)-1]);
      if (e.key.toLowerCase() === 'm') {
        const active = $('#seg-tf .active');
        (active.nextElementSibling || $('#seg-tf button')).click();
      }
      if (!$('#drawer').inert && ['ArrowDown','ArrowUp'].includes(e.key) && state.picks.length) {
        e.preventDefault();
        const n = state.picks.length;
        const i = state.picks.findIndex(r => r.symbol === state.symbol);
        selectRow(state.picks[(Math.max(i, e.key === 'ArrowDown' ? -1 : 0) + (e.key === 'ArrowDown' ? 1 : -1) + n) % n]);
      }
      if (e.key === 'Escape') {
        drawer(false);
        search.blur();
        var c4 = $('#card4');
        if (!c4.classList.contains('collapsed') && state.data) { c4.classList.add('collapsed'); renderCard4(state.data.presentation || {}); }
        $('#toast').classList.remove('show');
      }
    });
    $('#star').onclick = toggleStar;
    $('#btn-scanner').onclick = () => drawer($('#drawer').inert);
    $('#drawer-close').onclick = () => drawer(false);
    document.querySelectorAll('[data-tab]').forEach(b => { b.onclick = () => { state.tab = b.dataset.tab; drawer(true); }; });
    bindPane('daily');
    bindPane('minute');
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
