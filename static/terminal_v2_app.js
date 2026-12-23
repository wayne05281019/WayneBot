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
    seq: 0,
    liveFailCount: 0
  };
  var cache = new Map();
  const taipei = new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Taipei'});
  let cacheDay, latest = '', warming, warmTimer, motion;
  const mobile = matchMedia('(max-width:768px), (orientation:landscape) and (pointer:coarse) and (max-height:540px)');
  const effectiveTF = () => state.tf === 'intraday' ? '60m' : state.tf;
  const chartURL = (sid, tf) => `/api/v2/chart-payload?symbol=${encodeURIComponent(sid)}&tf=${tf}&mode=auto`;
  const cacheKey = (sid, tf, day) => [sid, tf, 'auto', day].join('|');
  function checkDay() {
    const today = taipei.format(Date.now());
    if (cacheDay !== today) { cache.clear(); latest = ''; cacheDay = today; }
  }
  function remember(data) {
    checkDay();
    if (!data?.as_of_date || data.as_of_date < latest) return;
    if (latest !== data.as_of_date) cache.clear();
    latest = data.as_of_date;
    const key = cacheKey(data.symbol, data.tf, latest);
    cache.delete(key);
    cache.set(key, {at:Date.now(), data});
    if (cache.size > 25) cache.delete(cache.keys().next().value);
  }
  function cached(sid, tf) {
    checkDay();
    const key = cacheKey(sid, tf, latest), hit = cache.get(key);
    if (!hit) return;
    cache.delete(key);
    if (Date.now() - hit.at >= 90000) return;
    cache.set(key, hit);
    return hit.data;
  }
  function cancelWarm() {
    clearTimeout(warmTimer);
    warming?.abort();
  }
  function warm(sid) {
    clearTimeout(warmTimer);
    warmTimer = setTimeout(async () => {
      const tf = effectiveTF();
      if (warming || cached(sid, tf) || state.symbol === sid) return;
      const ctrl = warming = new AbortController();
      const timeout = setTimeout(() => ctrl.abort(), 4500);
      try {
        const resp = await fetch(chartURL(sid, tf), {signal:ctrl.signal, cache:'no-store'});
        const data = resp.ok && await resp.json();
        if (data && !ctrl.signal.aborted) remember(data);
      } catch { /* 預熱失敗不打斷目前畫面 */ }
      finally { clearTimeout(timeout); warming = null; }
    }, 180);
  }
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
    state.liveFailCount = 0;
    cancelWarm();
    cancelAnimationFrame(motion);
    $('#progress').hidden = false;
    $('#why').close();
    clearTimeout(state.tickTimer);
    if (state.symbol !== sid) {
      $('#search').value = '';
      state.viewport = {};
      setActive('#periods', 'data-range', 'latest');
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
    var tf = effectiveTF();
    if (state.controller) state.controller.abort();
    var hit = cached(sid, tf);
    var ctrl = new AbortController();
    state.controller = ctrl;
    if (hit) {
      state.data = hit;
      renderAll();
      $('#progress').hidden = true;
      return;
    }
    $('#tb-status').textContent = '載入 ' + sid + '…';
    fetch(chartURL(sid, tf), {signal:ctrl.signal, cache:'no-store'})
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
      .then(function (res) {
        if (seq !== state.seq) return;
        if (!res.ok) {
          $('#tb-status').textContent = sid + '：查無完整行情';
          return;
        }
        remember(res.body);
        state.data = res.body;
        renderAll();
      })
      .catch(function (err) {
        if (err && err.name === 'AbortError') return;
        if (seq === state.seq) $('#tb-status').textContent = sid + '：連線失敗';
      }).finally(() => { if (seq === state.seq) $('#progress').hidden = true; });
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
    const why = p.why_chain;
    const line = el('div', 'why-line');
    const more = el('button', '', '展開完整推演 ▾');
    more.id = 'show-why';
    more.onclick = () => {
      const content = clear($('#why div'));
      $('#why-title').textContent = `${p.header.symbol} ${p.header.name} · ${p.header.as_of_date} 收盤推演`;
      for (const item of why.items) content.append(el('h3', '', item.title), el('p', '', item.text));
      $('#why').showModal();
      $('#why').scrollTop = 0;
    };
    line.append(el('span', '', why.summary_short), more);
    card.append(line);
  }

  function ratios(p, live) {
    const rows = p.targets_view.rows;
    document.querySelectorAll('.t-row').forEach((row, i) => {
      const t = rows[i], value = live ? live.live_target_rrs?.[i] : t.rr;
      row.querySelector('.rr').textContent = '賺賠比 ' + (value == null ? '—' : value.toFixed(2));
      const reached = t.status === 'reached' || live?.live_reached?.[i];
      row.classList.toggle('reached', !!reached);
      row.lastChild.textContent = reached ? '已達標' : t.status_text;
    });
    if ($('#rr-base')) $('#rr-base').textContent = '基準：' + (live ? '即時價 ' + live.price_text : '官方收盤 ' + p.header.price_text);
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
      row.appendChild(el('span', 't-px', t.label + ' ' + t.px_text + (t.log_text ? '／等比例 ' + t.log_text : '')));
      row.appendChild(el('span', 'rr'));
      row.appendChild(el('span', null, t.status_text));
      row.title = [t.anchor_note, tv.method_note].filter(Boolean).join(' · ');
      tbox.appendChild(row);
    });
    if (tv.rows.length) {
      const meta = el('div', 'target-note');
      const base = el('span'); base.id = 'rr-base';
      const hint = el('button', '', '怎麼算？');
      hint.title = tv.method_note;
      hint.onclick = () => toast(tv.method_note);
      meta.append(base, el('span', '', tv.rr_note), hint);
      tbox.append(meta);
    }
    card.appendChild(tbox);
    ratios(p);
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

  function isLiveQuote(q) {
    return q && (q.live_status === 'ok' || q.live_status === 'delayed');
  }

  function rangeSessionLabel() {
    if (isLiveQuote(state.live)) return '今日';
    const asOf = String((state.data && state.data.presentation && state.data.presentation.header &&
      state.data.presentation.header.as_of_date) || '').replace(/-/g, '');
    const today = taipei.format(Date.now()).replace(/-/g, '');
    if (asOf && asOf === today) return '今日';
    return '前日';
  }

  function renderRanges(ranges) {
    var row = clear($('.ranges'));
    for (const [key, name] of [['today', rangeSessionLabel()], ['year', '52週']]) {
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
    const daily = (d.bars_daily_history || payload.bars_daily).slice();
    if (isLiveQuote(live) && live.live_daily_bar && live.live_date > daily.at(-1).trade_date) daily.push(live.live_daily_bar);
    const scan = state.pick && state.pick.entry_ref_px != null ?
      [['entry_ref', '切入'], ['defense', '防守'], ['invalidation', '失效'], ['confirm', '確認']]
        .filter(([k]) => state.pick[k + '_px'] != null)
        .map(([k, name]) => ({key:k, price:state.pick[k + '_px'], text:name + ' ' + state.pick[k + '_px']})) : null;
    const byTime = new Map((payload['bars_' + state.tf] || []).map(b => [b.timestamp, b]));
    if (isLiveQuote(live)) {
      for (const b of live['live_bars_' + state.tf] || []) {
        if (b.trade_date > d.as_of_date) byTime.set(b.timestamp, b);
      }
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
    $('#tb-status').textContent = '日量 ' + TV2Canvas.volumeText(p.header.volume);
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
      if (q.official_date && q.official_date > state.data.as_of_date && q.official_date !== state.refreshDay) {
        state.refreshDay = q.official_date;
        cache.clear();
        state.live = null;
        load(state.symbol, state.pick);
        return;
      }
      const p = state.data.presentation;
      const bar = $('#trigger');
      bar.hidden = true;
      if (isLiveQuote(q)) {
        state.liveFailCount = 0;
        state.live = q;
        const h = p.header;
        ratios(p, q);
        const badges = h.badges.slice();
        if (q.ex_rights_note) badges.push({level:'caution',label:q.ex_rights_note});
        renderHeader({...p,header:{...h, ...q, badges}});
        const delayTag = q.live_status === 'delayed' && q.delayed_age_s != null ? ' 延遲 ' + q.delayed_age_s + 's' : '';
        $('#hdr-ts').textContent = '官方 ' + h.as_of_date + ' · ' + (stop ? '收盤 ' : '即時 ') + q.live_date + ' ' + q.update_time + delayTag;
        $('#hdr-dot').className = 'status-dot ' + (stop ? 'dot-grey' : q.live_status === 'delayed' ? 'dot-amber' : 'dot-green');
        const label = stop && q.live_date === h.as_of_date && !q.live_daily_bar ? '日量 ' : '今日量 ';
        const volume = q.volume == null ? '' : label + TV2Canvas.volumeText(q.volume) +
          (q.estimated_volume == null ? '' : ' · 預估 ' + TV2Canvas.volumeText(q.estimated_volume));
        $('#tb-status').textContent = volume;
        bar.hidden = q.trigger_state === 'normal';
        bar.className = q.trigger_state;
        bar.textContent = [triggers[q.trigger_state], q.session_confirm_note].filter(Boolean).join(' ｜ ');
        for (const cell of document.querySelectorAll('[data-line]')) {
          cell.textContent = (q.distances || {})[cell.dataset.line] || '—';
        }
        renderRanges(q.ranges || p.ranges);
      } else {
        state.liveFailCount = (state.liveFailCount || 0) + 1;
        if (state.liveFailCount < 3) {
          $('#hdr-dot').className = 'status-dot dot-amber';
        } else {
          state.live = q;
          renderHeader(p);
          ratios(p);
          renderRanges(p.ranges);
          document.querySelectorAll('[data-line]').forEach((cell, i) => { cell.textContent = p.three_lines.rows[i].distance_text; });
          $('#tb-status').textContent = '日量 ' + TV2Canvas.volumeText(p.header.volume);
          if (!stop || q.live_status === 'stale_prev_day') $('#hdr-ts').textContent = '即時未更新・官方 ' + p.header.as_of_date;
        }
      }
      renderCharts();
      window.__tv2Ready.live = (state.live && state.live.live_status) || q.live_status;
    } catch (err) {
      if (seq === state.seq) {
        state.liveFailCount = (state.liveFailCount || 0) + 1;
        $('#hdr-dot').className = 'status-dot ' + (state.liveFailCount < 3 ? 'dot-amber' : 'dot-red');
      }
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
      if (mobile.matches && !e.ctrlKey) return;
      e.preventDefault();
      cancelAnimationFrame(motion);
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
      p.hover(e?.offsetX, null, e?.offsetY);
      const other = window.__tv2Layout[name === 'minute' ? 'daily' : 'minute'];
      other?.hover?.(null, p.highlight);
    };
    let drag, hold, pinch;
    const distance = touches => Math.hypot(touches[0].clientX - touches[1].clientX,
                                            touches[0].clientY - touches[1].clientY);
    function begin(x, y) {
      cancelAnimationFrame(motion);
      clearTimeout(hold);
      drag = pinch = null;
      const p = pane(), key = name === 'daily' ? name : state.tf;
      if (!p?.visible) return;
      cancelAnimationFrame(state.viewport[key]?.frame);
      drag = {x, y, start:x, time:performance.now(), velocity:0, key, seq:state.seq};
    }
    function pan(dx, key) {
      const v = pane()?.visible;
      if (!v || key === 'intraday') return false;
      const left = Math.min(v.total - v.count, Math.max(0, v.left - dx / v.spacing));
      state.viewport[key] = {left, count:v.count};
      renderCharts();
      return left > 0 && left < v.total - v.count;
    }
    function move(x) {
      if (!drag || drag.seq !== state.seq || drag.key === 'intraday') return;
      const now = performance.now(), dx = x - drag.x;
      drag.velocity = dx / Math.max(8, now - drag.time);
      drag.x = x; drag.time = now;
      pan(dx, drag.key);
    }
    function release() {
      clearTimeout(hold);
      const d = drag;
      drag = pinch = null;
      if (!d || d.seq !== state.seq || performance.now() - d.time > 85) return;
      function glide(t) {
        const dt = Math.min(32, Math.max(1, t - d.time));
        d.time = t;
        d.velocity *= Math.exp(-dt / 180);
        if (Math.abs(d.velocity) > .025 && pan(d.velocity * dt, d.key)) motion = requestAnimationFrame(glide);
      }
      motion = requestAnimationFrame(glide);
    }
    canvas.addEventListener('mousedown', e => {
      if (e.button !== 0) return;
      begin(e.clientX, e.clientY);
      const onMove = ev => move(ev.clientX);
      window.addEventListener('mousemove', onMove);
      window.addEventListener('mouseup', () => {
        window.removeEventListener('mousemove', onMove);
        release();
      }, {once:true});
    });
    canvas.addEventListener('mousemove', e => { if (!drag) hover(e); });
    canvas.addEventListener('mouseleave', () => { if (!drag) hover(null); });
    const touchHover = t => {
      const r = canvas.getBoundingClientRect();
      hover({offsetX:t.clientX - r.left, offsetY:t.clientY - r.top});
    };
    canvas.addEventListener('touchstart', e => {
      const t = e.touches[0];
      begin(t.clientX, t.clientY);
      if (!drag) return;
      if (e.touches.length === 2 && drag.key !== 'intraday') {
        e.preventDefault();
        const p = pane(), v = p.visible;
        const center = (t.clientX + e.touches[1].clientX) / 2 - canvas.getBoundingClientRect().left;
        const fraction = Math.min(1, Math.max(0, (center - p.plot.x0) / v.width));
        pinch = {distance:distance(e.touches), fraction, anchor:v.left + v.count * fraction, v};
      } else if (e.touches.length === 1) {
        hold = setTimeout(() => { if (drag && !drag.axis) { drag.axis = 'point'; touchHover(t); } }, 420);
      }
    }, {passive:false});
    canvas.addEventListener('touchmove', e => {
      if (!drag) return;
      const t = e.touches[0];
      if (pinch && e.touches.length === 2) {
        e.preventDefault();
        const {v, fraction, anchor} = pinch;
        const count = Math.min(v.total, Math.max(2, v.count * pinch.distance / distance(e.touches)));
        animateView(drag.key, v, count, anchor, fraction);
        return;
      }
      const dx = Math.abs(t.clientX - drag.start), dy = Math.abs(t.clientY - drag.y);
      if (!drag.axis && Math.max(dx, dy) > 6) drag.axis = dx > dy * 1.25 ? 'pan' : 'scroll';
      if (!drag.axis || drag.axis === 'scroll') return;
      if (e.cancelable) e.preventDefault();
      if (drag.axis === 'point') touchHover(t); else move(t.clientX);
    }, {passive:false});
    canvas.addEventListener('touchend', e => {
      if (drag && !pinch && !drag.axis) {
        if (e.cancelable) e.preventDefault();
        touchHover(e.changedTouches[0]);
      }
      release();
    });
    canvas.addEventListener('touchcancel', () => { clearTimeout(hold); drag = pinch = null; });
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
    if (mobile.matches) {
      drawer(false);
      window.scrollTo(0,0);
    }
    showPage('wave');
    load(row.symbol, state.tab === 'scan' ? row : null);
    document.querySelectorAll('.stock-row').forEach(b => {
      b.classList.toggle('active', b.dataset.symbol === row.symbol);
      if (!mobile.matches && b.classList.contains('active')) b.scrollIntoView({block:'nearest'});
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
    cancelWarm();
    const seq = ++state.drawerSeq;
    clearTimeout(state.drawerTimer);
    $('#drawer').inert = !open;
    $('#drawer').classList.toggle('open', open);
    document.body.classList.toggle('drawer-open', open);
    $('#btn-scanner').setAttribute('aria-expanded', String(open));
    if (!open) return;
    const tabs = clear($('#strategies')), list = clear($('#drawer-list')), info = $('#drawer-info');
    setActive('.drawer-head', 'data-tab', state.tab);
    $('#drawer-help').hidden = state.tab !== 'scan';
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
      b.onmouseenter = () => warm(r.symbol);
      b.onmouseleave = () => clearTimeout(warmTimer);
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

  function bindSearch(input) {
    let items = [], sounds = {}, matches = [], active = 0, composing = false;
    const menu = $('#matches');
    const markets = {INDEX:'指數', TWSE:'上市', OTC:'上櫃', EM:'興櫃'};
    const close = () => {
      menu.hidden = true;
      input.setAttribute('aria-expanded', 'false');
      input.removeAttribute('aria-activedescendant');
    };
    function choose(sid) {
      if (!sid) return;
      close(); input.value = ''; input.blur();
      drawer(false); showPage('wave'); load(sid);
      if (mobile.matches) window.scrollTo(0, 0);
    }
    function focusRow(n) {
      active = (n + matches.length) % matches.length;
      Array.from(menu.children).forEach((b, i) => b.setAttribute('aria-selected', String(i === active)));
      input.setAttribute('aria-activedescendant', 'match-' + active);
      menu.children[active]?.scrollIntoView({block:'nearest'});
    }
    function paint(rows) {
      matches = rows || [];
      clear(menu);
      if (!matches.length) return close();
      matches.forEach((r,i) => {
        const b = el('button');
        b.id = 'match-' + i; b.tabIndex = -1;
        b.setAttribute('role', 'option');
        b.append(el('b','',r.symbol), el('span','',r.name), el('small','',markets[r.market]));
        b.onmousedown = e => e.preventDefault();
        b.onclick = () => choose(r.symbol);
        menu.append(b);
      });
      menu.hidden = false;
      input.setAttribute('aria-expanded', 'true');
      focusRow(0);
    }
    function localRank(q) {
      const key = [...q].map(c => sounds[c] || c).join('');
      const ranked = [];
      for (const r of items) {
        const n = r.norm_name, s = r.symbol;
        const keys = (r.search_keys || []).concat(r.phonetic_key || '', r.pinyin_fold || '');
        let score = s === q ? 0 : s.startsWith(q) ? 1 : n === q ? 2 : n.startsWith(q) ? 3 :
          n.includes(q) ? 4 : 99;
        for (const k of keys) {
          if (!k) continue;
          if (k === key) score = Math.min(score, 5);
          else if (k.startsWith(key)) score = Math.min(score, 6);
          else if (key.length >= 2 && k.includes(key)) score = Math.min(score, 7);
        }
        if (score === 99) continue;
        ranked.push({r, score});
      }
      ranked.sort((a,b) => a.score - b.score || a.r.norm_name.length - b.r.norm_name.length);
      return ranked.slice(0,10).map(x => x.r);
    }
    let searchTimer = 0;
    let searchSeq = 0;
    function update() {
      if (composing) return;
      const raw = input.value;
      const q = raw.normalize('NFKC').toUpperCase().replace(/臺/g, '台').replace(/昇/g, '升').replace(/\s+/g, '').replace(/-KY$/, '');
      if (!q) return close();
      clearTimeout(searchTimer);
      const seq = ++searchSeq;
      searchTimer = setTimeout(() => {
        fetch('/api/v2/symbol-search?q=' + encodeURIComponent(raw))
          .then(r => { if (!r.ok) throw new Error('search'); return r.json(); })
          .then(data => { if (seq !== searchSeq) return; paint(data.items && data.items.length ? data.items : localRank(q)); })
          .catch(() => { if (seq !== searchSeq) return; paint(localRank(q)); });
      }, 50);
    }
    input.oncompositionstart = () => { composing = true; close(); };
    input.oncompositionend = () => { composing = false; update(); };
    input.oninput = e => { if (!e.isComposing) update(); };
    input.onfocus = update;
    input.onblur = () => setTimeout(close, 150);
    input.onkeydown = e => {
      if (composing || e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Escape') { e.preventDefault(); close(); }
      if (e.key === 'Enter') choose(menu.hidden ? input.value : matches[active].symbol);
      if (!menu.hidden && ['ArrowDown','ArrowUp'].includes(e.key)) {
        e.preventDefault();
        focusRow(active + (e.key === 'ArrowDown' ? 1 : -1));
      }
    };
    fetch('/api/v2/symbols').then(r => r.json()).then(data => {
      items = data.items || []; sounds = data.meta?.sounds || {};
      if (document.activeElement === input) update();
    }).catch(() => { input.placeholder = '請輸入代號'; });
  }

  function bind() {
    $('#why button').onclick = () => $('#why').close();
    document.addEventListener('pointerdown', e => { if (!e.target.closest('#more')) $('#more').open = false; });
    $('#periods').onclick = e => {
      const range = e.target.dataset.range, v = window.__tv2Layout?.daily?.visible;
      if (!range || !v) return;
      cancelAnimationFrame(motion);
      const bars = state.data.bars_daily_history;
      if (!bars?.length) return;
      let count = range === 'latest' ? Math.min(120, v.total) : v.total;
      if (+range) {
        const last = new Date(bars.at(-1).timestamp);
        last.setUTCMonth(last.getUTCMonth() - Number(range));
        const from = last.toISOString().slice(0,10).replaceAll('-', '');
        count -= Math.max(0, bars.findIndex(b => b.trade_date >= from));
      }
      setActive('#periods', 'data-range', range);
      animateView('daily', v, count, v.total, 1);
    };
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
        $('#more span').textContent = Object.values(state.layers).filter(Boolean).length;
        scheduleCharts();
      });
    });
    var search = $('#search');
    bindSearch(search);
    document.addEventListener('keydown', function (e) {
      if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing || e.keyCode === 229 || $('#why').open) return;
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
        $('#more').open = false;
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
