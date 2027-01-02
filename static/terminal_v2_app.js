/* 終端 v2：定格主判和即時疊層分開保存。 */
(function () {
  'use strict';

  var state = {
    symbol: '',
    tf: '60m',
    view: '55',
    basis: 'adj',
    page: 'wave',
    layers: { macro: true, expand: false, pattern: true, lines: true, sub: true, ma: false, fib: false },
    drawerDigest: '', cloud: null, book: null, bookError: false, bookTimer: 0,
    viewport: {}, live: null, tab: 'scan', strategy: '', picks: [],
    tickTimer: 0, overviewTimer: 0, drawerTimer: 0, scanPollTimer: 0, scanPollLeft: 0, drawerSeq: 0,
    tickAbort: null, bookAbort: null, valAbort: null, heatAbort: null,
    overview: null, headerBadges: [], sideExpanded: false, side: 'watching',
    tfUser: false,
    nameMap: {},
    data: null,
    valuation: null,
    heatmap: null,
    heatTab: '',
    heatSeedPending: true,
    heatSeedFor: '',
    sectorSeq: 0,
    guideOpen: false,
    heatCache: {},
    heatLoading: '',
    scanner: null,
    scanSparks: {},
    watchSparks: {},
    controller: null,
    seq: 0,
    liveFailCount: 0,
    rowClickTimer: 0,
    tugSnap: null,
    hoverBox: true,
    userId: 'owner',
    categories: [],
    catFilter: 'all',
    restorePayload: null,
    restoreFileName: ''
  };
  var cache = new Map();
  var liveQuoteLock = new Map();
  var valCache = new Map();
  var valInflight = new Map();
  var symbolsSession = null;
  var symbolsInflight = null;
  var overviewAt = 0;
  var switchBadgeTimer = 0;
  const CHART_FETCH_TIMEOUT_MS = 25000;
  const SWITCH_BADGE_MS = 200;
  const BUSY_RETRY_MS = 400;
  const taipei = new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Taipei'});
  let cacheDay, latest = '', warming, warmTimer, motion;
  const mobile = matchMedia('(max-width:768px), (orientation:landscape) and (pointer:coarse) and (max-height:540px)');
  const CHART_TFS = ['60m', '30m', '15m'];
  // 快捷鍵 m 沿用三段循環；15 分只從按鈕進入。
  const TF_CYCLE = ['60m', '30m', 'intraday'];
  const effectiveTF = () => CHART_TFS.includes(state.tf) ? state.tf : '60m';

  const BADGE_LEVELS = new Set(['stop', 'caution', 'neutral', 'info']);
  const TONES = new Set(['up', 'down', 'flat']);
  const DOTS = new Set(['dot-green', 'dot-amber', 'dot-red', 'dot-grey']);
  const REGIME_LEVELS = new Set(['caution', 'neutral', 'tailwind']);
  const DISCIPLINE_LEVELS = new Set(['action', 'caution', 'stop', 'neutral']);
  const BANNER_LEVELS = new Set(['stop', 'caution', 'neutral']);
  const LINE_KEYS = new Set(['confirm', 'defense', 'invalidation', 'defense_invalidation']);
  const TARGET_STATUS = new Set(['open', 'reached']);
  const FRESH_TONES = new Set(['fugle', 'backup', 'stale']);
  const LIGHTS = new Set(['green', 'amber', 'red', 'gray']);
  const KINDS = new Set(['stock', 'etf', 'daytrade']);
  const HEAT_TABS = new Set(['buildup', 'ignite', 'safe_haven', 'rotate_out']);
  const HEAT_EMPTY_ZH = {
    buildup: '今日無符合蓄勢第 0 天門檻之族群',
    ignite: '今日無符合啟動擴散門檻之族群',
    safe_haven: '今日無符合紅燈避風港門檻之族群',
    rotate_out: '今日無符合輪出防洗碗門檻之族群'
  };
  const SCAN_HELP = {
    WAVE_2_TO_3: '2轉3：整理浪走完、準備進入主升觀察名單，不是自動買訊。',
    WAVE_4_TO_5: '4轉5延伸：主升後回檔整理，等待延伸段是否成立。',
    BOTTOM_REBOUND: '落底反彈：超跌後出現止跌結構，先觀察守不守得住。',
    BREAKOUT_READY: '準備突破：靠近確認價、量能尚未失控的觀察池。',
    exhaust_warnings: '末段耗盡警戒：走勢已長、乖離或量能偏熱，只看風險不追。',
    disposition_watchlist: '處置觀察：分盤交易標的，只盯防守、不當成突破名單。',
    rotation_unfired: '輪動未噴：資金已轉進該鏈但個股尚未急拉的觀察列。'
  };
  const SCAN_EMPTY = {
    WAVE_2_TO_3: '今日沒有符合 2轉3 條件的標的。',
    WAVE_4_TO_5: '今日沒有符合 4轉5延伸 條件的標的。',
    BOTTOM_REBOUND: '今日沒有符合落底反彈條件的標的。',
    BREAKOUT_READY: '今日沒有符合準備突破條件的標的。',
    exhaust_warnings: '今日沒有末段耗盡警戒標的。',
    disposition_watchlist: '今日沒有處置觀察標的。',
    rotation_unfired: '今日無符合嚴格條件之輪動未噴標的（狙擊空手）'
  };
  function safeToken(val, allowSet, fallback) {
    const token = String(val ?? '');
    return allowSet.has(token) ? token : (fallback ?? '');
  }
  const chartURL = (sid, tf, extra) => {
    var u = '/api/v2/chart-payload?symbol=' + encodeURIComponent(sid) + '&tf=' + tf + '&mode=auto';
    if (extra && extra.include_history) u += '&include_history=1';
    return u;
  };
  const cacheKey = (sid, tf, day) => [sid, tf, 'auto', day].join('|');
  function checkDay() {
    const today = taipei.format(Date.now());
    if (cacheDay !== today) { cache.clear(); latest = ''; cacheDay = today; }
  }
  function rememberName(sid, name) {
    sid = String(sid || '').toUpperCase();
    name = String(name || '');
    if (sid && name) state.nameMap[sid] = name;
  }
  function rememberNames(rows) {
    (rows || []).forEach(function (r) { rememberName(r && r.symbol, r && r.name); });
  }
  function stockLabel(symbol, name) {
    return String(symbol || '') + ' ' + (name || state.nameMap[String(symbol || '').toUpperCase()] || '');
  }
  function twTick(px) {
    var n = Number(px);
    if (!(n > 0) || n !== n) return n;
    if (state.data && state.data.presentation && state.data.presentation.header && state.data.presentation.header.is_index) {
      return n;
    }
    var step = n < 10 ? 0.01 : n < 50 ? 0.05 : n < 100 ? 0.1 : n < 500 ? 0.5 : n < 1000 ? 1 : 5;
    var dec = step >= 1 ? 0 : (step >= 0.1 ? 1 : 2);
    return Number((Math.round(n / step) * step).toFixed(dec));
  }
  function maybeAutoSubwaveTf() {
    if (state.tfUser || state.tf !== '60m' || !state.data) return false;
    var sub = String((state.data.payload && state.data.payload.meta && state.data.payload.meta.subwave_tf) || '');
    if (sub !== '30m' && sub !== '15m') return false;
    // 細微波週期只當疊線來源，切股不另發 30m／15m chart-payload。
    return false;
  }
  function armSwitchBadge() {
    clearTimeout(switchBadgeTimer);
    switchBadgeTimer = setTimeout(function () {
      var n = $('#switch-loading');
      if (n) n.hidden = false;
    }, SWITCH_BADGE_MS);
  }
  function hideSwitchBadge() {
    clearTimeout(switchBadgeTimer);
    var n = $('#switch-loading');
    if (n) n.hidden = true;
  }
  function fetchWithBusyRetry(url, opts, retried) {
    return fetch(url, opts).then(function (resp) {
      if (resp && resp.status === 503 && !retried) {
        return new Promise(function (ok) { setTimeout(ok, BUSY_RETRY_MS); }).then(function () {
          if (opts && opts.signal && opts.signal.aborted) return resp;
          return fetchWithBusyRetry(url, opts, true);
        });
      }
      return resp;
    });
  }
  // 產業或籌碼還沒算完的回應不留在頁面快取，切回來才會重抓完整資料。
  function partialChart(data) {
    if (!data) return true;
    var ic = data.industry_context || data.industry_ctx || null;
    var chips = data.chip_context || null;
    if (data.timed_out === true || (ic && (ic.timed_out === true || ic.partial === true)) || (chips && chips.timed_out === true)) return true;
    if (ic && String(ic.flow_state_zh || ic.status || '').indexOf('資金狀態計算中') >= 0) return true;
    var meta = (data.payload && data.payload.meta) || {};
    var header = (data.presentation && data.presentation.header) || {};
    var index = meta.is_index === true || header.is_index === true || meta.market === 'index' || isIndexSid(data.symbol);
    return !chips && !index && meta.is_etf !== true;
  }
  function remember(data) {
    checkDay();
    rememberName(data && data.symbol, (data.header && data.header.name) || (data.meta && data.meta.name));
    if (!data?.as_of_date || data.as_of_date < latest) return;
    if (latest !== data.as_of_date) cache.clear();
    latest = data.as_of_date;
    const key = cacheKey(data.symbol, data.tf, latest);
    cache.delete(key);
    if (partialChart(data)) return;
    cache.set(key, {at:Date.now(), data});
    if (cache.size > 25) cache.delete(cache.keys().next().value);
  }
  function cached(sid, tf) {
    checkDay();
    const key = cacheKey(sid, tf, latest), hit = cache.get(key);
    if (!hit) return;
    cache.delete(key);
    if (Date.now() - hit.at >= 90000 || partialChart(hit.data)) return;
    cache.set(key, hit);
    return hit.data;
  }
  function cancelWarm() {
    clearTimeout(warmTimer);
    warming?.abort();
  }
  const INDEX_SIDS = new Set(['TWII', 'OTC', 'TX', 'TXF1', 'TWOII', 'TWC00']);
  function isIndexSid(sid) {
    return INDEX_SIDS.has(String(sid || '').toUpperCase());
  }
  function warm(sid) {
    /* 已關閉滑過自選冷主圖預熱，避免單核白算。保留函式簽名給既有呼叫。 */
    void sid;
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
  function svgEl(tag) {
    return document.createElementNS('http://www.w3.org/2000/svg', tag);
  }
  function sparkSvg(arr) {
    if (!arr || arr.length < 2) return null;
    var w = 48, h = 18;
    var min = arr[0], max = arr[0], i;
    for (i = 1; i < arr.length; i++) {
      if (arr[i] < min) min = arr[i];
      if (arr[i] > max) max = arr[i];
    }
    var span = max - min || 1;
    var pts = [];
    for (i = 0; i < arr.length; i++) {
      var x = 1 + i * (w - 2) / (arr.length - 1);
      var y = h - 1 - (arr[i] - min) / span * (h - 2);
      pts.push(x + ',' + y);
    }
    var svg = svgEl('svg');
    svg.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
    svg.setAttribute('width', '48');
    svg.setAttribute('height', '18');
    svg.setAttribute('class', 'spark');
    svg.setAttribute('aria-hidden', 'true');
    var poly = svgEl('polyline');
    poly.setAttribute('points', pts.join(' '));
    poly.setAttribute('fill', 'none');
    poly.setAttribute('stroke', arr[arr.length - 1] >= arr[0] ? '#FF5C5C' : '#2EE6B5');
    poly.setAttribute('stroke-width', '1.2');
    svg.appendChild(poly);
    return svg;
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
    state.symbol = (tail || document.body.getAttribute('data-initial-symbol') || qs.get('symbol') || 'TWII').toUpperCase();
    if (['30m', '15m', 'intraday'].includes(qs.get('tf'))) state.tf = qs.get('tf');
    if (['35', 'daily', 'minute'].includes(qs.get('view'))) state.view = qs.get('view');
    if (qs.get('page') === 'river' || qs.get('page') === 'heat') state.page = qs.get('page');
    normalizeDailyTf();
  }

  function normalizeDailyTf() {
    if (state.view === 'daily' && state.tf === 'intraday') state.tf = '60m';
  }
  function urlFor(sid) {
    var qs = new URLSearchParams();
    if (state.tf !== '60m') qs.set('tf', state.tf);
    if (state.view !== '55') qs.set('view', state.view);
    if (state.page !== 'wave') qs.set('page', state.page);
    var q = qs.toString();
    return '/terminal-v2/' + encodeURIComponent(sid) + (q ? '?' + q : '');
  }
  function syncUrl(push) {
    normalizeDailyTf();
    var url = urlFor(state.symbol);
    if (push && location.pathname !== url.split('?')[0]) history.pushState(null, '', url);
    else history.replaceState(null, '', url);
  }
  // 切股時先換頁、暫不改網址，交給 load 一次新增紀錄，上一頁才保留原本的標的與頁面。
  function showWaveFor(sid) {
    var next = String(sid || '').trim().toUpperCase();
    showPage('wave', /^[0-9A-Z]{2,8}$/.test(next) && next !== state.symbol);
  }
  function onPopState() {
    var prev = state.symbol;
    var prevTfUser = state.tfUser;
    state.tf = '60m';
    state.view = '55';
    state.page = 'wave';
    readUrl();
    var next = state.symbol;
    state.symbol = prev;
    state.tfUser = next === prev ? prevTfUser : state.tf !== '60m';
    setActive('#seg-view', 'data-view', state.view);
    $('#panes').setAttribute('data-view', state.view);
    syncTfActive();
    if (state.dismissSearch) state.dismissSearch();
    showPage(state.page, true);
    load(next);
    if (next !== prev) state.tfUser = state.tf !== '60m';
  }
  function setChartRetry(sid, msg) {
    // 主圖讀不到就不會再發估值請求，估值頁不能一直停在載入中。
    if (!state.data && !state.valuation) {
      state.valuation = { ok: false, symbol: sid };
      if (state.page === 'river') renderRiver();
    }
    var status = $('#tb-status');
    if (status) status.textContent = msg;
    var btn = $('#chart-retry');
    if (!btn) return;
    btn.hidden = false;
    btn.onclick = function () {
      btn.hidden = true;
      btn.onclick = null;
      load(sid, state.pick);
    };
  }
  function hideChartRetry() {
    var btn = $('#chart-retry');
    if (!btn) return;
    btn.hidden = true;
    btn.onclick = null;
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
    hideChartRetry();
    cancelWarm();
    cancelAnimationFrame(motion);
    $('#progress').hidden = false;
    armSwitchBadge();
    $('#why').close();
    clearTimeout(state.tickTimer);
    state.tickAbort?.abort();
    state.bookAbort?.abort();
    state.valAbort?.abort();
    const switched = state.symbol !== sid;
    const keepFrame = !switched && state.data && String(state.data.symbol || '').toUpperCase() === sid;
    if (switched) {
      state.tfUser = false;
      state.sideExpanded = false;
      state.guideOpen = false;
      resetSizer();
      var indBox = $('#industry-ctx');
      if (indBox) indBox.open = false;
      $('#risk-brief').open = false;
      $('#chip-ctx').open = false;
      $('#search').value = '';
      state.viewport = {};
      setActive('#periods', 'data-range', 'latest');
      state.live = null;
      $('#side').style.visibility = 'hidden';
      $('#hdr-symbol').textContent = sid;
      for (const field of ['name','badges','alerts','price','change','ts','regime']) clear($('#hdr-' + field));
      state.headerBadges = [];
      renderTug(null);
      $('#fresh-src').textContent = '資料讀取中';
      $('#fresh-src').className = 'fresh-pill';
      $('#fresh-text').textContent = '';
    }
    state.pick = pick || null;
    $('#clear-overlay').hidden = state.pick?.entry_ref_px == null;
    state.symbol = sid;
    state.valuation = null;
    if (!keepFrame) state.data = null;
    if (switched) {
      clearBookOverlay();
      if (!(typeof isIndexSid === 'function' && isIndexSid(sid))) loadBook();
    }
    if (!keepFrame) {
      window.__tv2Layout = {};
      window.__tv2Ready = null;
      $('#trigger').hidden = true;
    }
    updateStar();
    syncUrl(switched);
    document.querySelectorAll('.ph-symbol').forEach(function (n) { n.textContent = sid; });
    var tf = effectiveTF();
    if (state.controller) state.controller.abort();
    var hit = cached(sid, tf);
    var ctrl = new AbortController();
    state.controller = ctrl;
    var chartTimedOut = false;
    var chartTimer = setTimeout(function () { chartTimedOut = true; ctrl.abort(); }, CHART_FETCH_TIMEOUT_MS);
    if (hit) {
      clearTimeout(chartTimer);
      state.data = hit;
      if (maybeAutoSubwaveTf()) return;
      renderAll();
      loadValuation(sid, seq);
      $('#progress').hidden = true;
      hideSwitchBadge();
      return;
    }
    $('#tb-status').textContent = keepFrame ? ('切換週期 ' + sid + '…') : ('載入 ' + sid + '…');
    fetchWithBusyRetry(chartURL(sid, tf), {signal:ctrl.signal, cache:'no-store'}, false)
      .then(function (r) {
        return r.json().then(function (j) { return { ok: r.ok, status: r.status, body: j }; }).catch(function () {
          return { ok: r.ok, status: r.status, body: {} };
        });
      })
      .then(function (res) {
        if (seq !== state.seq) return;
        if (!res.ok) {
          if (res.status === 503 && res.body && res.body.error === 'busy_timeout') {
            setChartRetry(sid, '系統忙碌中，請稍後點重試');
            toast('伺服器忙碌，請稍候重試');
            if (switched) clearBookOverlay();
            return;
          }
          if (res.status === 404 || (res.body && res.body.error === 'no_data')) {
            setChartRetry(sid, sid + '：查無完整行情');
          } else {
            setChartRetry(sid, sid + '：載入失敗');
          }
          if (switched) clearBookOverlay();
          return;
        }
        remember(res.body);
        state.data = res.body;
        if (maybeAutoSubwaveTf()) return;
        renderAll();
        loadValuation(sid, seq);
      })
      .catch(function (err) {
        if (err && err.name === 'AbortError') {
          if (chartTimedOut && seq === state.seq) {
            setChartRetry(sid, '圖表請求逾時，請稍後重試');
            toast('圖表請求逾時，請稍後重試');
            clearBookOverlay();
          }
          return;
        }
        if (seq === state.seq) {
          setChartRetry(sid, sid + '：連線失敗');
          clearBookOverlay();
        }
      }).finally(() => {
        clearTimeout(chartTimer);
        if (seq === state.seq) {
          $('#progress').hidden = true;
          hideSwitchBadge();
        }
      });
  }

  function tone(value) {
    return value > 0 ? 'up' : value < 0 ? 'down' : 'flat';
  }

  function liveQuoteNow() {
    return isLiveQuote(state.live) ? state.live : null;
  }
  function currentPx() {
    const q = liveQuoteNow();
    if (q && q.price > 0) return Number(q.price);
    const last = (state.data?.payload?.bars_daily || []).at(-1) || {};
    const close = Number((last.ohlc_adj || last.ohlc_raw || {}).c);
    return Number.isFinite(close) ? close : null;
  }
  // Number(null) 與 Number('') 都是 0，缺值一律先擋掉。
  function validRR(rr) {
    return rr !== null && rr !== undefined && rr !== '' && Number.isFinite(Number(rr)) && Number(rr) > 0 ? Number(rr) : null;
  }
  function isLowRR(rr) {
    return rr !== null && rr !== undefined && rr !== '' && Number.isFinite(Number(rr)) && Number(rr) > 0 && Number(rr) < 1;
  }
  function settledRR() {
    const d = state.data || {};
    // 後端已判定無賺賠比並附原因時，以後端頂層結果為準。
    if (d.rr_reason && 'rr1' in d) return validRR(d.rr1);
    return validRR(d.payload?.watching_view?.rr1);
  }
  function rrReasonText() {
    const d = state.data || {};
    if (settledRR() != null) return '';
    return String(d.rr_reason || (d.industry_context || {}).rr_reason || '');
  }
  function currentRR() {
    const q = liveQuoteNow();
    if (!q || !q.live_target_rrs) return settledRR();
    const i = (q.live_reached || []).findIndex(hit => !hit);
    return i < 0 ? null : validRR(q.live_target_rrs[i]);
  }
  // 後端內部代碼（英文底線字串）不直接給使用者看。
  function readableNote(text) {
    const s = String(text ?? '').trim();
    return s && !/^[A-Za-z0-9_.:-]+$/.test(s) ? s : '';
  }
  function samePx(a, b) {
    return a != null && b != null && a !== '' && b !== '' && Math.abs(Number(a) - Number(b)) <= 1e-6;
  }
  const BOUNDARY_LABEL = '確認＝防守（關鍵多空分界位）';
  function mergedLines(rows) {
    const list = rows || [];
    const conf = list.find(r => r.key === 'confirm');
    const def = list.find(r => r.key === 'defense' || r.key === 'defense_invalidation');
    if (!conf || !def || !samePx(conf.px_adj ?? conf.px_raw, def.px_adj ?? def.px_raw)) return list;
    const label = def.key === 'defense' ? BOUNDARY_LABEL : '確認＝防守＝失效（關鍵多空分界位）';
    return list.filter(r => r !== conf).map(r => r === def ? Object.assign({}, r, {label, merged: true}) : r);
  }
  // 盤中翻紅時，昨收留下的轉黑／長黑警訊要標「昨」，免得和紅盤打架。
  function warnText(text) {
    const q = liveQuoteNow();
    const asOf = String(state.data?.presentation?.header?.as_of_date || '').replaceAll('-', '');
    if (!q || !(q.change > 0) || !(String(q.live_date || '') > asOf)) return String(text ?? '');
    return String(text ?? '').replace(/(?<!昨|昨高檔)(高乖離轉黑|高檔爆量長黑|爆量長黑)/g, '昨$1');
  }
  function warnEl(tag, cls, text) {
    const node = el(tag, cls, warnText(text));
    node.dataset.warn = text ?? '';
    return node;
  }

  function belowSeasonLine() {
    const ma = state.data?.presentation?.overlays?.averages?.adj?.ma60;
    const line = Array.isArray(ma) ? Number(ma.at(-1)) : NaN;
    const q = liveQuoteNow();
    const bars = state.data?.payload?.bars_daily || [];
    // 除權息當日即時價與還原均線不同口徑，改看收盤。
    const px = q && !q.ex_rights_note ? Number(q.price) : Number(bars.at(-1)?.ohlc_adj?.c);
    return line > 0 && px > 0 && px < line;
  }
  function alertItems() {
    if (!state.data) return [];
    const payload = state.data.payload || {}, meta = payload.meta || {}, hv = payload.holding_view || {};
    const out = [], seen = new Set();
    const add = (label, level, note) => {
      const text = String(label || '').replace(/^\[|\]$/g, '');
      if (!text || seen.has(text)) return;
      seen.add(text);
      out.push({label: text, level, note: note || ''});
    };
    for (const b of state.headerBadges) add(b.label, b.level);
    const disposed = meta.is_disposition || (state.live?.event_badges || []).includes('處置分盤');
    if (disposed && !state.headerBadges.some(b => b.code === 'disposition')) add('處置分盤', 'stop');
    if (belowSeasonLine()) add('跌破季線', 'stop', '現價低於 60 日均線');
    const bigVol = (hv.vol_alert || []).length && !belowSeasonLine();
    if (bigVol || (hv.distribution_alert || []).includes('high_vol_distribution')) {
      add('高檔天量', 'caution', flagText([...(hv.vol_alert || []), ...(hv.distribution_alert || [])]));
    }
    if (state.data.industry_context?.wash_dish_warning) add('防洗碗警戒', 'caution');
    for (const badge of state.data.event_badges || []) {
      if (badge !== '處置分盤') add(badge, 'info');
    }
    return out;
  }
  function renderAlerts() {
    const box = clear($('#hdr-alerts'));
    const items = alertItems();
    for (const b of items) {
      const node = warnEl('span', 'hdr-alert ' + safeToken(b.level, BADGE_LEVELS, 'neutral'), b.label);
      node.title = b.note;
      box.appendChild(node);
    }
    box.title = items.map(b => warnText(b.label)).join('｜');
  }

  // 已站上確認價卻被追高過熱硬擋：不能再寫「等站穩升格」，否則和紅燈互打。
  function overheatedPastConfirm() {
    const payload = state.data?.payload || {}, meta = payload.meta || {}, v = payload.verdict || {};
    const wv = payload.watching_view;
    if (!wv || meta.is_disposition || meta.is_liquidity_frozen === true || v.direction === 'bear') return false;
    const hot = String(v.primary_code || '') === 'PARABOLIC_RUN' || (wv.chase_hard || []).some(f => CHASE_FLAGS.has(f));
    const confirmPx = Number(wv.confirm_px), px = currentPx();
    return hot && wv.launch_allowed === false && confirmPx > 0 && px > confirmPx;
  }
  // 後端把這個價位定為回測、收回或觀察線時，照後端的名稱與說明顯示，不套突破確認的說法。
  const WATCH_STAGE = /回測|不追高|收回|觀察|破位|中軸/;
  function watchStage() {
    const payload = state.data?.payload || {}, lv = payload.levels || {};
    if (payload.verdict?.direction === 'bear' || lv.confirm_px == null) return null;
    if (samePx(lv.confirm_px, lv.defense_px ?? lv.defense_adj)) return null;
    const label = readableNote(lv.next_stage);
    if (!label || !(lv.trigger_mode === 'reclaim_watch' || WATCH_STAGE.test(label))) return null;
    const reason = readableNote(lv.confirm_reason);
    return {label, short: label.split('・')[0], reason: reason || label, text: reason ? label + '｜' + reason : label};
  }
  // 觀察型價位在首卡沿用後端原句，同一段說明不在畫面上重複。
  function card1Note(own) {
    return own && watchStage() ? '' : liveBreakConfirmNote();
  }
  function paintDiscipline(node, p) {
    let d = p.discipline_1line || {};
    if (d.level !== 'stop' && !watchStage() && overheatedPastConfirm()) d = {level: 'caution', text: '高乖離過熱・已逾確認價，勿追高改等拉回'};
    const liveNote = card1Note(d.text);
    if (liveNote && d.level !== 'stop') d = {level: d.level || 'neutral', text: liveNote};
    node.textContent = d.text || '—';
    node.className = 'discipline ' + safeToken(d.level, DISCIPLINE_LEVELS, 'neutral');
  }

  function renderHeader(p) {
    var h = Object.assign({}, p.header || {});
    var liveFace = applyLiveQuoteLock(isLiveQuote(state.live) ? state.live : null);
    if (liveFace && liveFace.price != null) {
      h.price_text = liveFace.price_text || String(liveFace.price);
      if (liveFace.change_text != null) h.change_text = liveFace.change_text;
      if (liveFace.change_pct_text) h.change_pct_text = liveFace.change_pct_text;
      if (liveFace.change != null) h.change = liveFace.change;
      if (liveFace.update_time) h.quote_ts = liveFace.update_time;
      if (h.quote_mode === 'close_fixed') h.quote_mode = 'intraday_live';
    }
    $('#hdr-symbol').textContent = h.symbol || state.symbol;
    rememberName(h.symbol || state.symbol, h.name);
    $('#hdr-name').textContent = h.name || state.nameMap[state.symbol] || '';
    var chainBtn = $('#hdr-chain');
    var chainName = chainShort((state.data && state.data.industry_context && (state.data.industry_context.sector_canonical || state.data.industry_context.chain)) || '');
    if (chainBtn) {
      chainBtn.hidden = false;
      chainBtn.textContent = chainName || '無產業鏈';
      chainBtn.title = chainName ? chainName + '｜看同族群全名單' : '無產業鏈';
      chainBtn.dataset.hasChain = chainName ? '1' : '';
    }
    state.headerBadges = h.badges || [];
    renderAlerts();
    renderActionBadges();
    var dir = safeToken(tone(h.change), TONES, 'flat');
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
    dot.className = 'status-dot ' + safeToken(cls, DOTS, 'dot-grey');
    renderRegime();
  }

  function renderCard1(p) {
    var card = clear($('#card1'));
    const face = el('div', 'discipline');
    paintDiscipline(face, p);
    card.appendChild(face);
    var b = p.regime_banner;
    if (b) card.appendChild(warnEl('div', 'banner ' + safeToken(b.level, BANNER_LEVELS, 'neutral'), b.title + (b.honesty ? '・' + b.honesty : '')));
    const quick = (p.quick_read || {}).text;
    card.appendChild(el('div', 'quick', card1Note(quick) || quick));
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
      row.querySelector('.rr').textContent = '賺賠比 ' + (value == null ? '—' : Number(value).toFixed(2));
      const reached = t.status === 'reached' || live?.live_reached?.[i];
      row.classList.toggle('reached', !!reached);
      row.classList.toggle('rr-ok', !reached && value != null && Number(value) >= 1.5);
      row.classList.toggle('rr-weak', !reached && value != null && Number(value) < 1.5);
      row.lastChild.textContent = reached ? '已達標' : '未觸價';
    });
    if ($('#rr-base')) $('#rr-base').textContent = '基準：' + (live ? (marketShut(live) ? '收盤價 ' : '即時價 ') + live.price_text : '官方收盤 ' + p.header.price_text);
  }

  function renderCard2(p) {
    var card = clear($('#card2'));
    clear($('#ladder-dock'));
    var lines = p.three_lines || {};
    card.appendChild(el('h3', null, '三線執行價位' + (lines.dual_basis_note ? '（' + lines.dual_basis_note + '）' : '')));
    var table = el('table', 'lines');
    mergedLines(lines.rows).forEach(function (r) {
      var tr = el('tr', r.merged ? 'merged-line' : null);
      var name = el('td', 'k-' + safeToken(r.key, LINE_KEYS, 'confirm'), r.label);
      var px = el('td', 'px', r.px_text);
      if (r.raw_text) px.appendChild(el('span', 'raw-sub', r.raw_text));
      if (r.key === 'defense_invalidation' && sameStructure()) px.appendChild(el('span', 'same-tag', '同結構防線'));
      tr.appendChild(name);
      tr.appendChild(px);
      var linePx = r.px_raw != null ? r.px_raw : r.px_adj;
      var distFace = (r.dist_pct != null && r.dist_text) ? r.dist_text : (distPct(linePx) != null ? distPctText(linePx) : r.distance_text);
      var dist = el('td', 'dist', distFace);
      dist.dataset.line = r.key === 'defense_invalidation' ? 'defense' : r.key;
      dist.dataset.linePx = linePx == null ? '' : String(linePx);
      dist.dataset.lineDist = r.distance_text || '';
      tr.appendChild(dist);
      table.appendChild(tr);
    });
    card.appendChild(table);
    var lv = (state.data.payload || {}).levels || {};
    var levelNote = readableNote(lv.level_note), confirmNote = readableNote(lv.confirm_reason);
    if (levelNote) card.appendChild(el('div', 'diff-note level-note', levelNote));
    if (confirmNote && confirmNote !== levelNote) card.appendChild(el('div', 'diff-note confirm-note', (watchStage()?.short || '確認條件') + '：' + confirmNote));
    var tv = p.targets_view || {};
    var tbox = el('div', 'targets');
    if (tv.empty_text) tbox.appendChild(el('div', 'elim', tv.empty_text));
    (tv.rows || []).forEach(function (t) {
      var row = el('div', 't-row ' + safeToken(t.status, TARGET_STATUS, 'open'));
      var tlabel = t.label + ' ' + t.px_text;
      if (p.primary_target_px != null && t.target_px === p.primary_target_px) tlabel = p.primary_target_text || tlabel;
      row.appendChild(el('span', 't-px', tlabel + (t.log_text ? '／等比例參考 ' + t.log_text : '')));
      row.appendChild(el('span', 'rr'));
      row.appendChild(el('span', null, t.status === 'reached' ? '已達標' : '未觸價'));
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
      if (parts.length > 1) line.append(el('span', safeToken(p.scenario_tones[i], TONES, 'flat'), '→'), parts[1]);
      scen.appendChild(line);
    });
    card.appendChild(scen);
    var ladder = p.support_ladder || [];
    if (ladder.length) {
      const preview = el('div', 'ladder-preview');
      for (const r of p.ladder_preview) {
        const item = el('span', '', r.role + ' ' + r.px_text);
        item.dataset.ladderPx = String(r.px_text).replaceAll(',', '');
        item.dataset.ladderText = r.px_text;
        item.dataset.ladderRole = r.role;
        preview.appendChild(item);
      }
      card.appendChild(preview);
      var det = el('details', 'ladder');
      det.appendChild(el('summary', null, '完整支撐壓力梯（' + ladder.length + '）'));
      ladder.forEach(function (r) {
        const text = r.px_text + '　' + (r.label || '');
        const item = el('div', null, text + '　' + r.dist_text);
        item.dataset.ladderPx = r.price ?? '';
        item.dataset.ladderText = text;
        item.dataset.ladderDist = r.dist_text;
        det.appendChild(item);
      });
      card.appendChild(det);
      var gate = el('button', 'ladder-gate', '展開完整支撐壓力梯');
      gate.type = 'button';
      gate.addEventListener('click', function () {
        state.sideExpanded = true;
        det.open = true;
        fitSide();
        det.scrollIntoView({block: 'nearest'});
      });
      clear($('#ladder-dock')).appendChild(gate);
    }
  }

  function minuteBarCount(payload) {
    return CHART_TFS.reduce(function (n, tf) { return n + (((payload || {})['bars_' + tf]) || []).length; }, 0);
  }
  // 分 K 提示照後端給的原因與完整度呈現。
  function intradayWarn(w) {
    var d = state.data || {};
    var payload = d.payload || {};
    var info = (payload.meta || {}).intraday_availability || {};
    if (w.code === 'intraday_missing' && d.intraday_reason) return d.intraday_reason;
    if (w.code === 'intraday_vol_unreliable') {
      var meta = payload.meta || {};
      if (meta.is_disposition || meta.is_liquidity_frozen === true || meta.market === 'emerging') return w.text;
      var index = ((d.presentation || {}).header || {}).is_index || meta.is_index;
      if (index && info.intraday_vol_sum != null && Number(info.intraday_vol_sum) === 0) return '指數分 K 未提供成交量，不計算覆蓋比';
      if (info.intraday_vol_sum == null && minuteBarCount(payload) > 0) return '本次未計算分 K 量覆蓋比';
    }
    return w.text;
  }
  function minuteGapText(payload) {
    var gap = ((payload.meta || {}).intraday_availability || {}).minute_completeness;
    if (!gap || gap.incomplete !== true) return '';
    var n15 = Number(gap.count_15m) || 0;
    if (n15 > 0) return '15 分 K 不完整（僅 ' + n15 + ' 根）';
    // 之後才補進 15 分 K 時，舊的缺料註記不再採用。
    if ((payload.bars_15m || []).length) return '';
    return minuteBarCount(payload) > 0 ? '此檔沒有 15 分 K 資料，可改看其他週期' : '此檔沒有 15 分 K 資料';
  }
  function renderMinuteNote(payload, shown) {
    var node = $('#minute-note');
    if (!node) return;
    var info = (payload.meta || {}).intraday_availability || {};
    var text = shown && state.tf === '15m' ? String(info.vol_15m_gap_note || '') : '';
    if (node.textContent !== text) node.textContent = text;
    node.hidden = !text;
    $('#page-wave').classList.toggle('has-minute-note', !!text);
    var noteH = text ? node.offsetHeight + 'px' : '0px';
    if ($('#panes').style.getPropertyValue('--note-h') !== noteH) $('#panes').style.setProperty('--note-h', noteH);
  }

  function renderCard3(p) {
    var card = clear($('#card3'));
    var grid = el('div', 'cells');
    (p.status_cells || []).forEach(function (c) {
      var cell = el('div', 'cell' + (c.reliable === false ? ' unreliable' : ''));
      var value = c.value;
      var note = c.note;
      var sub = '';
      var wash = false;
      if (c.key === 'mtf' && value === '缺分K' && minuteBarCount(state.data && state.data.payload) > 0) value = '本次未判';
      if (c.key === 'sector' || c.label === '產業資金') {
        var ic = state.data && state.data.industry_context;
        if (ic) {
          var rank = ic.rank_by_share != null ? ('第 ' + ic.rank_by_share + ' 名') : (chainShort(ic.chain) || '—');
          value = rank;
          if (ic.chain_rotation_zh && !ic.wash_dish_warning) sub = ic.chain_rotation_zh;
          else sub = ic.flow_state_zh || (ic.wash_dish_warning ? '防洗碗' : '');
          wash = !!ic.wash_dish_warning;
          note = ic.chain || note;
        }
      }
      cell.appendChild(el('div', 'c-label', c.label));
      const val = el('div', wash ? 'c-val wash' : 'c-val');
      val.appendChild(el('span', '', value == null || value === '' ? '—' : value));
      if (sub) val.appendChild(el('span', 'c-sub', sub));
      cell.appendChild(val);
      if (note) cell.title = String(note);
      grid.appendChild(cell);
    });
    card.appendChild(grid);
    var warns = p.health_warnings || [];
    if (warns.length) {
      var box = el('div', 'warns');
      warns.slice(0, 3).forEach(function (w) {
        var node = warnEl('div', null, '・' + intradayWarn(w));
        if (w.code === 'intraday_vol_unreliable') node.classList.add('vol-cover-warn');
        box.appendChild(node);
      });
      card.appendChild(box);
    }
    card.appendChild(el('div', 'ranges'));
    renderRanges(p.ranges);
  }

  function isLiveQuote(q) {
    return q && (q.live_status === 'ok' || q.live_status === 'delayed');
  }
  function liveDateKey(q) {
    return String((q && (q.live_date || q.date)) || '').replace(/\D/g, '');
  }
  function isFreshLockedLive(q) {
    if (!q) return false;
    const st = String(q.live_status || '');
    if (st !== 'ok' && st !== 'delayed') return false;
    const fresh = q.quote_freshness;
    if (fresh === 'pending_live' || fresh === 'official_close') return false;
    return fresh === 'live' || fresh == null;
  }
  function shouldRejectIncomingLive(prev, incoming) {
    if (!prev || !isFreshLockedLive(prev)) return false;
    if (!incoming) return true;
    if (incoming.quote_freshness === 'pending_live') return true;
    const a = liveDateKey(prev), b = liveDateKey(incoming);
    const official = incoming.quote_freshness === 'official_close' || incoming.live_status === 'close';
    if (official && (!a || !b || b >= a)) return false;
    if (incoming.live_status === 'close') return true;
    return !!(a && b && b < a);
  }
  function applyLiveQuoteLock(incoming) {
    const sid = String((incoming && incoming.symbol) || state.symbol || '').toUpperCase();
    if (!sid) return incoming;
    const prev = liveQuoteLock.get(sid);
    if (shouldRejectIncomingLive(prev, incoming)) return prev;
    if (incoming && (incoming.quote_freshness === 'official_close' || incoming.live_status === 'close')) {
      liveQuoteLock.delete(sid);
      return incoming;
    }
    if (incoming && isFreshLockedLive(incoming) && (incoming.quote_freshness === 'live' || incoming.quote_freshness == null)) {
      const copy = Object.assign({symbol: sid}, incoming);
      liveQuoteLock.set(sid, copy);
      return copy;
    }
    return incoming;
  }
  function refPx() {
    const q = liveQuoteNow();
    if (q && q.price > 0) return Number(q.price);
    const h = state.data && state.data.presentation && state.data.presentation.header;
    const raw = Number(h && (h.price_raw != null ? h.price_raw : h.price));
    if (raw > 0) return raw;
    return currentPx();
  }
  function distPct(line) {
    const px = refPx(), lv = Number(line);
    if (!(px > 0) || !Number.isFinite(lv)) return null;
    return (lv / px - 1) * 100;
  }
  function distPctText(line) {
    const n = distPct(line);
    return n == null ? '—' : signed(n) + '%';
  }
  function liveBreakConfirmNote() {
    const payload = state.data && state.data.payload;
    const pres = state.data && state.data.presentation;
    if (!payload || (payload.verdict && payload.verdict.direction === 'bear')) return '';
    const wv = payload.watching_view;
    const confirm = Number(wv && wv.confirm_px);
    const now = currentPx();
    if (!(confirm > 0) || !(now > confirm)) return '';
    const qmode = (pres && pres.header && pres.header.quote_mode) || '';
    const index = !!(pres && pres.header && pres.header.is_index);
    const watch = watchStage();
    if (qmode === 'close_fixed') {
      if (watch) return watch.reason;
      return '已收盤站上確認位｜次日觀察回測支撐與續強';
    }
    if (qmode === 'intraday_live') {
      if (watch) return '盤中在 ' + TV2Canvas.fmtPx(confirm, index) + ' 之上｜' + watch.reason;
      return '盤中已過確認 ' + TV2Canvas.fmtPx(confirm, index) + '：待收盤站穩｜盤中即時價位已更新｜日線結構待收盤定格';
    }
    return '';
  }
  function clearBookOverlay() {
    state.book = null;
    state.bookError = false;
    state.bookAbort?.abort();
    const panel = $('#book-panel');
    if (panel) {
      panel.hidden = true;
      clear(panel);
      const tog = $('#book-toggle');
      if (tog) tog.setAttribute('aria-expanded', 'false');
    }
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
      fitSide();
    });
    card.appendChild(head);
    if (card.classList.contains('collapsed')) return;
    alts.forEach(function (a) { card.appendChild(el('div', 'elim', '次候選：' + a.name + '（' + ({bull:'偏多',bear:'偏空',both:'待變'}[a.direction] || '中性') + '）')); });
    elim.forEach(function (r) { card.appendChild(el('div', 'elim', r.name + '：' + (r.reject_reasons || []).join('、'))); });
  }

  const FLAG_ZH = {
    climax_vol_3x: '爆量 3 倍(20日均)', climax_vol_4x_severe: '爆量 4 倍以上(20日均)', thin_liquidity_mv20_lt_500: '20 日均量不足',
    below_ma20_and_ma60: '跌破月線與季線', ma20_bias_ge_20pct: '月線乖離逾 20%', ma20_bias_15_20_soft: '月線乖離 15～20%',
    bare_k_bear_conflict: 'K 棒轉弱', intent_distribution_conflict: '量價派發衝突', high_vol_distribution: '高檔爆量派發',
    target_inverted: '目標已在現價之下', target_rr_too_low: '目標賺賠比偏低', target_projection_capped: '遠目標已收斂',
    target_far_clamped: '遠目標已依波動收斂', target_projection_dropped: '遠目標已略過', volume_missing: '缺量能資料',
    locked_dn_targets_suppressed: '跌停鎖死，暫收斂上方目標', low_vol_consolidation_warn: '量縮整理警戒',
    avoid_grade_structure: '暫避型態・先觀望', avoid_grade_below_ma60: '未站上季線・先觀望',
    avoid_grade_limit_lock: '連續跌停・先觀望', parabolic_chase_warn: '高乖離急漲・不追高',
    target_recalibrated_to_confirm: '目標已依確認價重新校準', target_limit_down_converged: '跌停日遠目標已收斂'
  };
  const CHASE_FLAGS = new Set(['climax_vol_3x', 'climax_vol_4x_severe', 'ma20_bias_ge_20pct']);
  const BIAS_SOFT = new Set(['ma20_bias_ge_20pct', 'ma20_bias_15_20_soft', 'parabolic_chase_warn']);
  const CLAMP_SOFT = new Set(['target_far_clamped', 'target_projection_capped']);
  const flagText = list => [...new Set((list || []).map(f => FLAG_ZH[f] || '其他量化條件'))].join('、');
  const STATUS_NOTE = {liquidity_frozen: '流動性凍結：成交恢復前不動作', disposition_range: '處置分盤：只看防守，不追價'};
  const PE_NOTE = {
    high_pe_full_wave_correction_risk: '末端本益比偏高：提防整段修正',
    reasonable_pe_high_range_consolidation: '末端本益比合理：高檔整理看待'
  };
  function emitSoftFlags(flags, note) {
    const list = flags || [];
    const clamp = list.filter(f => CLAMP_SOFT.has(f));
    const bias = list.filter(f => BIAS_SOFT.has(f));
    const rest = list.filter(f => !CLAMP_SOFT.has(f) && !BIAS_SOFT.has(f));
    if (clamp.length) note('目標位校準：遠目標已依波動收斂', 'v-note');
    if (bias.length) note('乖離偏高提醒：' + flagText(bias), 'v-warn');
    if (rest.length) note('量化軟提醒：' + flagText(rest), 'v-warn');
    return clamp.length + bias.length + rest.length;
  }
  const signed = (n, digits = 1) => (n > 0 ? '+' : '') + Number(n).toFixed(digits);
  const monthDay = ymd => {
    const s = String(ymd || '').replaceAll('-', '');
    return s.length >= 8 ? s.slice(4, 6) + '/' + s.slice(6, 8) : '—';
  };

  function actionState() {
    const payload = state.data.payload || {}, meta = payload.meta || {}, v = payload.verdict || {}, w = payload.watching_view;
    const hv = payload.holding_view;
    const disc = state.data.presentation?.discipline_1line || {};
    const hard = w?.chase_hard || v.quant_downgrade_flags || [];
    const trig = isLiveQuote(state.live) ? state.live.trigger_state : '';
    if (meta.is_liquidity_frozen === true) return ['red', '警戒避開｜流動性凍結'];
    if (trig === 'invalidation_breached') return ['red', '警戒避開｜盤中穿越失效'];
    if (disc.level === 'stop') return ['red', '警戒避開｜已越過失效'];
    if (trig === 'defense_breached') return ['red', '警戒避開｜盤中穿越防守'];
    if (hard.length || v.quant_launch_blocked) {
      const chase = hard.some(f => CHASE_FLAGS.has(f));
      const dist = (hv.distribution_alert || []).length;
      if (state.side === 'holding' && chase && !dist && trig !== 'invalidation_breached' && disc.level !== 'stop') {
        return ['amber', '高乖離留意｜守防守價'];
      }
      const reason = chase ? '追高過熱' : flagText(hard.slice(0, 1)) || '量化硬擋';
      return ['red', '警戒避開｜' + reason];
    }
    if (meta.is_disposition) return ['amber', '觀望等待｜處置分盤'];
    const code = String(v.primary_code || '');
    if (!v.primary_name_zh || ['INSUFFICIENT_DATA', 'NO_CLEAR_STRUCTURE', 'UNDEFINED'].includes(code)) {
      return ['gray', '結構未明・暫不做'];
    }
    const waitRange = v.direction === 'both' || /^(BOX_|TRI_|WEDGE_)/.test(code);
    const hasLevel = !!(w && (w.confirm_px != null || w.range_mid_poor_rr === true ||
      (hv && (hv.short_defense_px != null || hv.structure_protect_px != null))));
    if (waitRange && hasLevel) {
      return w.range_mid_poor_rr ? ['amber', '觀望等待｜區間中段'] : ['amber', '觀望等待｜等待確認'];
    }
    if (String(v.sub_tag || '') === 'PARABOLIC_EXHAUST_WARN' ||
        (code === 'PARABOLIC_RUN' && !['bull', 'bear'].includes(v.direction))) {
      return ['amber', '高乖離警示・觀望'];
    }
    if (!w || !['bull', 'bear'].includes(v.direction)) {
      return ['gray', '結構未明・暫不做'];
    }
    if (v.direction === 'bear') return ['red', '警戒避開｜空方結構'];
    if (w.launch_allowed) return ['green', '結構符合・可觀察'];
    return ['amber', '觀望等待｜等待確認'];
  }

  function structureCheck(v, w, meta) {
    if (!w) return undefined;
    const code = String(v.primary_code || '');
    const unclear = !v.primary_name_zh || ['INSUFFICIENT_DATA', 'NO_CLEAR_STRUCTURE', 'UNDEFINED'].includes(code);
    if (meta.is_liquidity_frozen === true || v.direction === 'bear' || unclear) return false;
    if (meta.is_disposition) return 'wait';
    if (w.rr_pass_1_5 === false) return false;
    if (w.launch_allowed === true) return true;
    const hasLevel = w.confirm_px != null || w.range_mid_poor_rr === true;
    if (hasLevel) return 'wait';
    return undefined;
  }

  function renderAction() {
    if (!state.data) return;
    const payload = state.data.payload || {}, meta = payload.meta || {}, v = payload.verdict || {}, w = payload.watching_view;
    const [light, text] = actionState();
    const node = $('#action-light');
    node.textContent = text;
    node.className = 'action-light tone-' + safeToken(light, LIGHTS, 'gray');
    renderTakeover(node);
    const checks = {
      market: {tailwind: true, chop: 'wait', risk_off: false}[state.overview?.macro_regime],
      structure: structureCheck(v, w, meta),
      risk: w ? !v.quant_launch_blocked && !(w.chase_hard || []).length && !meta.is_liquidity_frozen : undefined
    };
    const names = {market: '大盤', structure: '結構', risk: '風控'};
    for (const li of document.querySelectorAll('#tri-check li')) {
      const ok = checks[li.dataset.check];
      const wait = ok === 'wait';
      li.textContent = names[li.dataset.check] + (ok === true ? ' ✓' : ok === false ? ' ✗' : ' —');
      li.className = ok === true ? 'ok' : ok === false ? 'bad' : wait ? 'wait' : 'na';
    }
    renderActionBadges();
  }

  function renderActionBadges() {
    const box = clear($('#action-badges'));
    if (!state.data) return;
    const payload = state.data.payload || {}, meta = payload.meta || {}, hv = payload.holding_view || {};
    const add = (text, level, extra) =>
      box.appendChild(warnEl('span', 'badge ' + safeToken(level, BADGE_LEVELS, 'neutral') + (extra ? ' ' + extra : ''), text));
    for (const b of alertItems()) add(b.label, b.level, 'm-only');
    if (meta.is_etf) add('ETF 模式', 'info');
    const trimObs = !!(state.data.presentation && state.data.presentation.subwave_15m_trim_observation === true);
    if (trimObs) add('15分五小波調節參考', 'caution');
    if (hv.end_wave_pe_risk) add('末端估值風險', 'caution');
    const rr = settledRR();
    const rrReason = rrReasonText();
    if (isLowRR(rr) && rr < 1) {
      add('低風報 ' + rr.toFixed(1) + 'x', 'caution', 'rr-warn');
    } else if (rrReason) {
      // 缺賺賠比的原因全頁只在這裡出現一次。
      add(rrReason, 'caution', 'rr-reason');
    }
  }

  function firstOpenTarget() {
    const rows = state.data.presentation?.targets_view?.rows || [];
    const reached = liveQuoteNow()?.live_reached || [];
    return rows.find((t, i) => t.status !== 'reached' && !reached[i])?.px_text || null;
  }

  // 一兩行白話結論：只轉述既有價位與條件，不產生買賣訊號。
  function quickVerdict() {
    const payload = state.data.payload || {}, meta = payload.meta || {}, v = payload.verdict || {};
    const hv = payload.holding_view, wv = payload.watching_view;
    if (!hv || !wv) return '';
    const index = !!state.data.presentation?.header?.is_index;
    const px = n => TV2Canvas.fmtPx(n, index);
    const now = currentPx(), bear = v.direction === 'bear';
    const guard = hv.short_defense_px, stop = hv.swing_invalidation_px;
    const under = level => level != null && now != null && now < level;
    if (meta.is_liquidity_frozen === true) return '暫不動作：流動性凍結，成交恢復前只觀察。';
    if (state.side === 'holding') {
      if (guard == null && stop == null) return '缺防守價位，暫不給持有條件。';
      if (meta.is_disposition) return '處置分盤：只看防守 ' + px(guard) + ' 守不守、不追價；收破 ' + px(stop) + ' 撤退。';
      if (bear) return '空方結構：反彈到 ' + px(guard) + ' 仍是壓力，評估分批降壓；收上 ' + px(stop) + ' 才重估。';
      if (under(stop)) return '現價已低於失效 ' + px(stop) + '：收盤未站回即撤退。';
      if (under(guard)) return '現價低於短線防守 ' + px(guard) + '：站回前不加碼；收破 ' + px(stop) + ' 撤退。';
      const goal = firstOpenTarget();
      return '續抱條件：守住短線防守 ' + px(guard) + '；急拉' + (goal ? '到目標 ' + goal + ' 附近' : '時') +
        '評估分批降壓；收破失效 ' + px(stop) + ' 撤退。';
    }
    if (meta.is_disposition || wv.status_note === 'disposition_range') {
      return '暫不動作：處置分盤，只觀察防守 ' + px(guard) + '，不追價。';
    }
    if (bear) {
      if (guard != null && stop != null && guard !== stop) {
        return '暫不動作：空方結構，站回短線壓力 ' + px(guard) + ' 前不做多（站回 ' + px(stop) + ' 以上才翻多評估）。';
      }
      const one = guard ?? stop;
      return one == null ? '暫不動作：空方結構，等重新站回再看。'
        : '暫不動作：空方結構，站回短線壓力 ' + px(one) + ' 前不做多。';
    }
    if (under(stop)) return '暫不動作：現價低於失效 ' + px(stop) + '，站回前只觀察。';
    const zone = wv.pullback_watch_zone || state.data.risk_brief?.ideal_watch_zone || {};
    const lo = zone.zone_low ?? zone.low, hi = zone.zone_high ?? zone.high;
    const area = lo != null && hi != null ? (lo === hi ? px(lo) : px(lo) + '–' + px(hi)) : null;
    const hard = wv.chase_hard || [];
    const code = String(v.primary_code || '');
    if (hard.some(f => CHASE_FLAGS.has(f)) || code === 'PARABOLIC_RUN' || String(v.sub_tag || '') === 'PARABOLIC_EXHAUST_WARN') {
      return '過熱勿追：等約 2–4 日拉回' + (area ? '觀察帶 ' + area : '短線防守 ' + px(guard) + ' 附近') + '且量縮再評估。';
    }
    const [light, reason] = actionState();
    if (light === 'red') return '暫不動作：' + (reason.split('｜')[1] || '量化硬擋') + '，條件解除前只觀察。';
    if (light === 'gray') return '結構未明：暫不動作，等可判讀的價位。';
    const confirm = wv.confirm_px, rr = currentRR();
    const retest = area ? '回測帶 ' + area + ' 守穩量縮' : '';
    const watch = watchStage();
    if (watch && confirm != null && now > confirm) return liveBreakConfirmNote() || watch.text;
    if (confirm != null && now > confirm) return liveBreakConfirmNote() || ('已穿確認價 ' + px(confirm) + '：不追價，等' + (retest || '回測守穩') + '再評估。');
    const paths = [retest, confirm != null ? (watch ? '收盤站穩' + watch.short + ' ' : '收盤突破確認 ') + px(confirm) : ''].filter(Boolean).join('，或');
    if (!paths) return '結構未明：暫不動作，等可判讀的價位。';
    if (rr != null && rr < 1.5) return '暫不追：賺賠比 ' + Number(rr).toFixed(2) + ' 未達 1.5，等' + paths + '。';
    return '可觀察：' + paths + ' 再評估。';
  }

  function renderQuickVerdict() {
    $('#quick-verdict').textContent = state.data ? quickVerdict() : '';
  }

  const T_ZH = {T1: '貼防守', T2: '一般', T3: '過熱', T4: '暫避'};
  const T_TIERS = new Set(Object.keys(T_ZH));
  function renderRiskBrief() {
    const box = $('#risk-brief'), sum = clear($('#risk-brief-sum')), body = clear($('#risk-brief-body'));
    const rb = state.data?.risk_brief;
    box.hidden = !rb;
    if (!rb) return;
    const tier = safeToken(rb.t_ladder, T_TIERS, 'T2');
    const must = rb.must_see || [];
    sum.append(el('span', 't-tag ' + tier.toLowerCase(), tier + ' ' + T_ZH[tier]));
    for (const text of (rb.advantages || []).slice(0, 3)) body.appendChild(warnEl('div', '', '優勢：' + text));
    for (const text of must) body.appendChild(warnEl('div', '', '必看：' + text));
    const zone = rb.ideal_watch_zone || {};
    const px = n => TV2Canvas.fmtPx(n, !!state.data.presentation?.header?.is_index);
    const asOf = monthDay(state.data.presentation?.header?.as_of_date);
    const qmode = state.data.presentation?.header?.quote_mode;
    const closed = qmode === 'close_fixed' || !!(state.live && (state.live.skip_polling
      || (state.live.intraday_flow || {}).market_status === 'closed'
      || (state.live.intraday_flow || {}).market_status === 'after'));
    const must0 = must[0] || '';
    const pxHit = /防守價\s*([0-9]+(?:\.[0-9]+)?)/.exec(must0);
    const sideWord = state.data.payload?.verdict?.direction === 'bear' ? '壓 ' : '守 ';
    const guardBit = pxHit ? (sideWord + pxHit[1]) : '';
    const planBit = closed ? ('次日計畫(' + asOf + '收)') : '今日檢核';
    sum.append(el('span', '', [guardBit, planBit].filter(Boolean).join('｜')));
    if (zone.low != null && zone.high != null) {
      body.appendChild(el('div', '', '理想回測觀察帶　' + px(twTick(zone.low)) + '–' + px(twTick(zone.high))));
    }
    if (zone.ideal_rr1 != null) {
      const rrLine = el('div', '', '理想賺賠比　' + Number(zone.ideal_rr1).toFixed(2));
      rrLine.title = '理想賺賠比＝(目標1 − 理想觀察帶上緣) ÷ (理想觀察帶上緣 − 失效基準)，僅供結構風險評估、非買訊';
      body.appendChild(rrLine);
    }
  }

  function chipSignedLots(n) {
    if (n == null || n !== n) return '—';
    const v = Math.round(Number(n));
    return (v > 0 ? '+' : '') + v.toLocaleString('zh-TW');
  }
  function chipTone(n) {
    if (n == null || n !== n || Number(n) === 0) return 'chip-flat';
    return Number(n) > 0 ? 'chip-up' : 'chip-dn';
  }
  function chipTenSlots(days) {
    const src = Array.isArray(days) ? days.slice(-10) : [];
    const pad = Math.max(0, 10 - src.length);
    const slots = [];
    for (let i = 0; i < pad; i++) slots.push(null);
    return {slots: slots.concat(src), prev: slots.concat(src).slice(0, 5), recent: slots.concat(src).slice(5, 10)};
  }
  function chipNetDetail(row, key) {
    if (!row) return '';
    const net = row[key + '_net'];
    const buy = row[key + '_buy'];
    const sell = row[key + '_sell'];
    const day = monthDay(row.date);
    const close = row.close == null ? '—' : String(row.close);
    const pct = row.pct_change == null ? '' : (' ' + signed(row.pct_change, 2) + '%');
    const head = day + ' 收 ' + close + pct;
    const hasBuy = buy != null && buy === buy;
    const hasSell = sell != null && sell === sell;
    if (hasBuy && hasSell) {
      return head + '　買進 ' + Math.round(Number(buy)).toLocaleString('zh-TW')
        + ' − 賣出 ' + Math.round(Number(sell)).toLocaleString('zh-TW')
        + ' ＝ 淨 ' + chipSignedLots(Number(buy) - Number(sell)) + ' 張';
    }
    return head + '　淨 ' + chipSignedLots(net) + ' 張（無買賣明細）';
  }
  function chipCellTitle(row, key) {
    if (!row) return '無資料';
    const net = row[key + '_net'];
    return monthDay(row.date) + ' 淨 ' + chipSignedLots(net) + ' 張';
  }
  function chipTenRow(days, key) {
    const split = chipTenSlots(days);
    const row = el('div', 'chip-10');
    const detail = el('div', 'chip-detail');
    function paint(group, cells) {
      const box = el('div', 'chip-5');
      cells.forEach(function (item) {
        const net = item && item[key + '_net'];
        const cell = el('button', 'chip-cell ' + chipTone(net));
        cell.type = 'button';
        cell.title = chipCellTitle(item, key);
        cell.setAttribute('aria-label', cell.title);
        cell.addEventListener('click', function () {
          row.querySelectorAll('.chip-cell').forEach(function (n) { n.classList.remove('active'); });
          cell.classList.add('active');
          detail.textContent = item ? chipNetDetail(item, key) : '無資料';
        });
        cell.addEventListener('keydown', function (ev) {
          if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); cell.click(); }
        });
        box.appendChild(cell);
      });
      group.appendChild(box);
    }
    paint(row, split.prev);
    paint(row, split.recent);
    row.appendChild(detail);
    return row;
  }
  function renderChipExtras(c, body) {
    const tdcc = c && c.tdcc_weekly;
    const etfs = c && Array.isArray(c.etf_holdings) ? c.etf_holdings : [];
    const div = c && c.fugle_dividend;
    if ((c && c.tdcc_status === 'not_synced') || (c && c.etf_status === 'not_synced')) {
      if (c.tdcc_status === 'not_synced') body.appendChild(el('div', 'chip-extra', c.tdcc_note || '集保週資料尚未同步'));
      if (c.etf_status === 'not_synced') body.appendChild(el('div', 'chip-extra', c.etf_note || 'ETF 成分持股尚未同步'));
    }
    if (tdcc == null && !etfs.length && div == null) {
      if (!(c && (c.tdcc_status === 'not_synced' || c.etf_status === 'not_synced'))) {
        body.appendChild(el('div', 'chip-extra', '集保／ETF 成分／富果除息：尚無資料'));
      }
      return;
    }
    if (tdcc != null) {
      const bits = ['集保大戶週頻', monthDay(tdcc.week_date)];
      if (tdcc.pct_400_plus != null) bits.push('400張以上 ' + Number(tdcc.pct_400_plus).toFixed(2) + '%');
      if (tdcc.pct_1000_plus != null) bits.push('1000張以上 ' + Number(tdcc.pct_1000_plus).toFixed(2) + '%');
      if (tdcc.delta_400_plus != null) bits.push('400週增減 ' + signed(tdcc.delta_400_plus, 2) + '%');
      if (tdcc.delta_1000_plus != null) bits.push('1000週增減 ' + signed(tdcc.delta_1000_plus, 2) + '%');
      body.appendChild(el('div', 'chip-extra', bits.filter(Boolean).join('　')));
    }
    if (etfs.length) {
      const line = el('div', 'chip-extra');
      line.appendChild(document.createTextNode('持股 ETF　'));
      etfs.slice(0, 5).forEach(function (e, i) {
        if (i) line.appendChild(document.createTextNode('、'));
        const w = e.weight_pct == null ? '—' : Number(e.weight_pct).toFixed(2) + '%';
        const ch = e.weight_change == null ? '' : (' ' + signed(e.weight_change, 2) + '%');
        line.appendChild(document.createTextNode(String(e.etf_symbol || '') + ' ' + w + ch));
      });
      body.appendChild(line);
    }
    if (div != null) {
      const cash = div.cash_dividend == null ? '—' : String(div.cash_dividend);
      const stk = div.stock_dividend == null ? '—' : String(div.stock_dividend);
      const src = String(div.source || '').indexOf('fugle') >= 0 ? '富果' : '官方事件';
      body.appendChild(el('div', 'chip-extra',
        '除權息（' + src + '）　除息日 ' + (monthDay(div.ex_date) || '—') + '　現金 ' + cash + '　股票 ' + stk));
    }
  }

  function renderChipCtx() {
    const box = $('#chip-ctx'), sum = clear($('#chip-ctx-sum')), body = clear($('#chip-ctx-body'));
    const c = state.data?.chip_context, badges = state.data?.event_badges || [];
    box.hidden = !c && !badges.length;
    if (box.hidden) return;
    const headerDay = state.data.presentation?.header?.as_of_date;
    const instDay = (c && c.inst_as_of) || headerDay;
    const marginDay = c && c.margin_as_of;
    const marginBit = c && c.margin_stale ? ('融資 ' + monthDay(marginDay || headerDay) + ' 待更新')
      : ('融資 ' + monthDay(marginDay || headerDay));
    var syncBit = (c && c.tdcc_status === 'not_synced') ? '｜集保尚未同步' : ((c && c.etf_status === 'not_synced') ? '｜ETF尚未同步' : '');
    sum.textContent = '盤後籌碼與事件（法人 ' + monthDay(instDay) + '｜' + marginBit + syncBit + '）';
    const whole = n => Math.round(n).toLocaleString('zh-TW');
    const net = n => n == null ? '—' : (n > 0 ? '+' : '') + whole(n);
    const row = (text, cls) => body.appendChild(el('div', cls || '', text));
    if (c) {
      row('三大法人買賣超（張）');
      for (const [name, key] of [['外資', 'foreign'], ['投信', 'trust'], ['自營', 'dealer']]) {
        const wrap = el('div', 'chip-row');
        const head = el('div', 'chip-row-head');
        const line = el('div', 'chip-line');
        line.appendChild(document.createTextNode(name + '　1日 '));
        const d1 = c[key + '_1d'], d5 = c[key + '_5d'];
        line.appendChild(el('span', d1 > 0 ? 'chip-up' : d1 < 0 ? 'chip-dn' : '', net(d1)));
        line.appendChild(document.createTextNode('　5日 '));
        line.appendChild(el('span', d5 > 0 ? 'chip-up' : d5 < 0 ? 'chip-dn' : '', net(d5)));
        head.appendChild(line);
        const days = Array.isArray(c.inst_10d) ? c.inst_10d : [];
        wrap.appendChild(head);
        if (days.length) {
          const ten = chipTenRow(days, key);
          const d = ten.querySelector('.chip-detail');
          if (d) ten.removeChild(d);
          head.appendChild(ten);
          if (d) wrap.appendChild(d);
        }
        body.appendChild(wrap);
      }
      const streak = Number(c.dealer_streak_days);
      if (streak) row(streak > 0 ? ('自營連買 ' + streak + ' 日') : ('自營連賣 ' + Math.abs(streak) + ' 日'));
      row('融資餘額 ' + (c.margin_bal == null ? '—' : whole(c.margin_bal) + ' 張') + '　5 日增減 ' + net(c.margin_delta_5d));
      const hot = (state.data.payload && state.data.payload.holding_view && (state.data.payload.holding_view.distribution_alert || []).length)
        || (state.headerBadges || []).some(b => String(b.label || '').indexOf('高乖離') >= 0)
        || String((state.data.payload && state.data.payload.verdict && state.data.payload.verdict.primary_code) || '') === 'PARABOLIC_RUN';
      const low = c.is_low_base ? (hot ? '長線位階：中低' : '低基期') : '';
      const tags = [low, c.is_high_price ? '高單價' : '', c.daytrade_suspended ? '當沖暫停' : ''].filter(Boolean);
      if (tags.length) row(tags.join('・'));
      if (c.etf_premium_discount_pct != null) {
        row('ETF T-1 折溢價 ' + signed(c.etf_premium_discount_pct, 2) + '%（淨值日 ' + monthDay(c.etf_nav_date) + '・' + (c.etf_premium_alert || '—') + '）');
      }
      renderChipExtras(c, body);
    }
    if (badges.length) {
      const line = el('div', 'kv-line');
      for (const b of badges) line.appendChild(el('span', '', String(b).replace(/^\[|\]$/g, '')));
      body.appendChild(line);
    }
  }

  function renderView() {
    renderQuickVerdict();
    const panel = clear($('#view-panel'));
    setActive('.view-tabs', 'data-side', state.side);
    if (!state.data) return;
    const payload = state.data.payload || {}, meta = payload.meta || {}, v = payload.verdict || {};
    const hv = payload.holding_view, wv = payload.watching_view, obs = payload.structure_observations || {};
    const index = !!state.data.presentation?.header?.is_index;
    if (!hv || !wv) { panel.appendChild(el('div', 'v-note', '目前沒有雙視角資料')); return; }
    const px = n => n == null ? '—' : TV2Canvas.fmtPx(n, index);
    const kv = (label, value, kind) => {
      const node = el('span', 'v-kv' + (kind ? ' ' + kind : ''), label);
      node.appendChild(el('b', '', value));
      return node;
    };
    const row = (...nodes) => {
      const line = el('div', 'v-row');
      line.append(...nodes.filter(Boolean));
      panel.appendChild(line);
    };
    const note = (text, cls) => panel.appendChild(el('div', cls, text));
    const bear = v.direction === 'bear';
    const pctTxt = n => n == null ? '' : '（' + signed(n) + '%）';
    const q = liveQuoteNow();
    const livePct = (level, fallback) => {
      const n = distPct(level);
      return n == null ? fallback : n;
    };
    if (state.side === 'holding') {
      const short = hv.short_defense_px, swing = hv.swing_invalidation_px, protect = hv.structure_protect_px;
      const near = short != null && swing != null && swing !== 0 && Math.abs(short - swing) / Math.abs(swing) < .008;
      if (near) {
        row(kv('防守／失效', short === swing ? px(short) : px(short) + '／' + px(swing), 'invalid'),
          el('span', 'v-warn', sameStructure() ? '同結構防線' : '兩道接近'),
          protect != null && protect !== short && protect !== swing ? kv('結構保護', px(protect)) : null);
      } else {
        row(kv('短線防守', px(short) + pctTxt(livePct(short, hv.short_defense_pct)), 'defense'),
          kv('波段失效', px(swing) + pctTxt(livePct(swing, hv.invalidation_pct)), 'invalid'));
        if (protect != null && protect !== short && protect !== swing) row(kv('結構保護', px(protect)));
      }
      if (hv.short_defense_basis_zh) note(hv.short_defense_basis_zh, 'v-note v-extra');
      if (hv.invalidation_basis_zh) note(hv.invalidation_basis_zh, 'v-note v-extra');
      const trim = hv.trim_reference;
      const trimObs = (state.data.presentation && state.data.presentation.subwave_15m_trim_observation === true);
      const dailyPat = v.primary_name_zh || v.primary_code || '日線結構';
      if (trimObs) note('日線格局：' + dailyPat + '｜短線位階：高檔警戒／五小波滿足', 'v-warn');
      else if (trim && trim.hint_zh) note(trim.hint_zh, 'v-note');
      const vol = flagText(hv.vol_alert), dist = flagText(hv.distribution_alert);
      if (vol) note('量能警戒：' + vol, 'v-warn');
      if (dist) note('派發警戒：' + dist, 'v-warn');
      if (!vol && !dist) note('量能／派發：無警戒', 'v-note v-extra');
      if (!trimObs && !trim) note('15分細微波：未見五小波調節訊號', 'v-note v-extra');
      if (hv.end_wave_pe_risk) note(PE_NOTE[hv.end_wave_pe_risk] || '末端估值需留意', 'v-warn');
      const guide = bear ? '空方結構：反彈到防守仍是壓力，不加碼' : '守住防守續抱觀察，收破失效即撤銷';
      note(STATUS_NOTE[hv.status_note] || guide, hv.status_note ? 'v-warn' : 'v-note v-extra');
    } else {
      const zone = wv.pullback_watch_zone;
      if (zone && zone.zone_low != null) {
        row(kv('回測觀察區', px(twTick(zone.zone_low)) + '–' + px(twTick(zone.zone_high)), 'defense'));
      }
      const dispWatch = meta.is_disposition || wv.status_note === 'disposition_range';
      const rr1 = currentRR();
      const rrOk = rr1 != null && Number(rr1) >= 1.5;
      const rrPass = q ? rrOk && !wv.status_note : wv.rr_pass_1_5;
      const rrFace = dispWatch && rrOk ? '賺賠比達標（處置觀望）' : (rrPass ? '達 1.5 倍' : '未達 1.5 倍');
      const lvNow = payload.levels || {};
      const merged = samePx(wv.confirm_px, lvNow.defense_px ?? lvNow.defense_adj);
      const watch = watchStage();
      row(kv(merged ? BOUNDARY_LABEL : bear ? '確認轉弱' : watch ? watch.label : '突破確認', px(wv.confirm_px), merged ? 'defense v-merged' : 'confirm'),
        kv('賺賠比', rr1 == null ? '—' : Number(rr1).toFixed(2)),
        rr1 == null && rrReasonText() ? null : el('span', (dispWatch && rrOk) || rrPass ? 'v-note' : 'v-warn', rrFace));
      if (wv.range_mid_poor_rr === true && wv.range_mid_note_zh) note(wv.range_mid_note_zh, 'v-warn');
      const hard = flagText(wv.chase_hard);
      if (hard) note('追高硬擋：' + hard, 'v-warn');
      const softHad = emitSoftFlags(wv.chase_soft, note);
      if (!hard && !softHad) note('追高檢查：無硬擋、無軟提醒', 'v-note v-extra');
      if (wv.vol_digest_watch) note('量縮回測觀察：符合，看回測是否守穩', 'v-row');
      else note('量縮回測觀察：未出現', 'v-note v-extra');
      if (obs.end_wave_pe != null) note('末端本益比 ' + Number(obs.end_wave_pe).toFixed(1), 'v-note v-extra');
      const lastBar = (payload.bars_daily || [])[(payload.bars_daily || []).length - 1] || {};
      const closePx = Number((lastBar.ohlc_adj || lastBar.ohlc_raw || {}).c);
      const confirmPx = wv.confirm_px;
      const past = value => confirmPx != null && Number.isFinite(value) &&
        (bear ? value <= Number(confirmPx) : value >= Number(confirmPx));
      const nowPx = currentPx();
      const crossed = past(nowPx ?? NaN);
      // 只有盤中價穿越、又沒有追高旗標時，不能說成過熱暫鎖。
      const intradayOnly = crossed && !past(closePx) && !(wv.chase_hard || []).some(f => CHASE_FLAGS.has(f));
      const guide = bear ? '空方結構：不做多，等重新站回再看' :
        watch ? (liveBreakConfirmNote() || watch.reason) :
        wv.launch_allowed ? '啟動條件具備：仍照確認價與防守執行' :
        (String(v.primary_code || '') === 'PARABOLIC_RUN' && confirmPx == null) ?
          '高乖離急噴・不追高，改盯回測防守' :
        (liveBreakConfirmNote() || (intradayOnly ? '盤中已穿確認價：收盤站穩才算突破' :
        crossed ? '已穿確認價・因量價／乖離過熱暫鎖切入' :
          '尚未突破確認：先觀察，不追價'));
      if (wv.status_note === 'disposition_range') note(guide, 'v-note');
      else note(STATUS_NOTE[wv.status_note] || guide, wv.status_note ? 'v-warn' : 'v-note');
    }
    renderDispositionControl(panel, state.data.presentation || {});
    if (meta.in_fill_window) note(fillWindowNote(meta), 'v-note v-extra');
  }
  // 圖表資料以說明開頭與徽章區分官方除權息和依跳空推估的價格基準調整。
  function fillWindowNote(meta) {
    const badge = (state.data?.presentation?.header?.badges || []).find(b => b.code === 'fill_window');
    const title = String(badge?.label || '');
    const guessed = meta.official_ex === false || String(meta.source || '').toLowerCase().startsWith('heuristic') ||
      String(meta.dual_basis_note || '').startsWith('價格基準調整') || title.startsWith('價格基準調整');
    return (guessed ? '價格基準調整（依跳空推估，非官方除息）' : '除權息填息窗') + '：此區為還原價';
  }

  function renderDispositionControl(panel, p) {
    const dc = p && p.disposition_control;
    if (!dc || dc.active !== true) return;
    const box = el('div', 'disp-ctrl');
    box.appendChild(el('div', 'disp-title', '處置主力控盤狀態'));
    box.appendChild(el('div', 'disp-status', dc.status_zh || dc.status || ''));
    const win = dc.window || {};
    const range = [win.start_date, win.end_date].filter(Boolean).join('～');
    if (range) box.appendChild(el('div', 'disp-win', '處置區間 ' + range + (win.interval_min ? '｜分盤 ' + win.interval_min + ' 分' : '')));
    if (dc.vol_ratio != null) box.appendChild(el('div', 'disp-vol', '相對量能比 ' + Number(dc.vol_ratio).toFixed(2)));
    const ref = dc.near_defense_px != null ? dc.near_defense_px : dc.defense_ref_px;
    if (ref != null) box.appendChild(el('div', 'disp-def', '近端結構防守 ' + TV2Canvas.fmtPx(ref)));
    if (dc.detached_structure_defense && dc.structure_defense_px != null) {
      box.appendChild(el('div', 'disp-old', '大結構防守 ' + TV2Canvas.fmtPx(dc.structure_defense_px)));
    }
    if (dc.subwave_note) box.appendChild(el('div', 'disp-note', dc.subwave_note));
    panel.appendChild(box);
  }

  function renderIntent() {
    const box = clear($('#intent-panel'));
    if (!state.data) return;
    const mfi = state.data.payload && state.data.payload.main_force_intent;
    if (!mfi) return;
    const meta = (state.data.payload && state.data.payload.meta) || {};
    const tags = Array.isArray(mfi.tags) ? mfi.tags : [];
    var cap = '階段 ' + (mfi.stage || '—') + '｜' + (mfi.stage_zh || '');
    if (mfi.stage === 'E') {
      if (tags.indexOf('disposition_volume_distorted') >= 0 || meta.is_disposition) cap = '階段 E｜處置分盤';
      else if (tags.indexOf('liquidity_frozen') >= 0 || meta.is_liquidity_frozen === true) cap = '階段 E｜流動性凍結';
      else if (tags.indexOf('thin_liquidity') >= 0) cap = '階段 E｜量薄警訊';
    }
    box.appendChild(el('div', 'intent-cap', cap));
    if (mfi.diagnosis_zh) box.appendChild(warnEl('div', 'intent-zh', mfi.diagnosis_zh));
    if (mfi.volume_inference_disabled === true) box.appendChild(el('div', 'intent-off', '量能推斷停用'));
  }

  function renderKeyline() {
    const box = clear($('#keyline'));
    if (!state.data) return;
    const rows = mergedLines(state.data.presentation?.three_lines?.rows);
    const kinds = {confirm: 'confirm', defense: 'defense', invalidation: 'invalid', defense_invalidation: 'invalid'};
    const cell = (label, value, kind, dist) => {
      const node = el('div', 'k-cell' + (kind ? ' ' + kind : ''), label);
      node.appendChild(el('b', '', value));
      if (dist) node.appendChild(el('small', '', dist));
      box.appendChild(node);
      return node;
    };
    const q = liveQuoteNow();
    for (const r of rows) {
      const key = r.key === 'defense_invalidation' ? 'defense' : r.key;
      const linePx = r.px_raw != null ? r.px_raw : r.px_adj;
      const node = cell(r.label, r.px_text, (kinds[safeToken(r.key, LINE_KEYS, '')] || '') + (r.merged ? ' k-merged' : ''),
        distPct(linePx) != null ? distPctText(linePx) : ((q && q.distances?.[key]) || r.distance_text));
      if (r.key === 'defense_invalidation' && sameStructure()) node.appendChild(el('small', 'same-tag', '同結構防線'));
    }
    const rr = currentRR();
    cell('賺賠比', rr == null ? '—' : Number(rr).toFixed(2));
  }

  function renderLadderLive() {
    const q = liveQuoteNow();
    const now = q && q.price > 0 ? Number(q.price) : null;
    for (const node of document.querySelectorAll('#card2 [data-ladder-px]')) {
      const px = Number(node.dataset.ladderPx);
      const usable = now != null && px > 0;
      if (node.dataset.ladderRole != null) {
        const role = !usable ? node.dataset.ladderRole : px > now ? '上方壓力' : px < now ? '下方支撐／已越過' : '平價';
        node.textContent = role + ' ' + node.dataset.ladderText;
      } else {
        node.textContent = node.dataset.ladderText + '　' + (usable ? distPctText(px) : node.dataset.ladderDist);
      }
    }
  }

  const REGIME_ZH = {tailwind: ['順風', 'tailwind'], chop: ['震盪', 'neutral'], risk_off: ['風險警戒', 'caution']};
  const TX_SESSIONS = new Set(['regular', 'night', 'closed']);
  function txField(o, key) {
    if (key === 'tx_day') return o.tx_regular || o.fields?.tx_day;
    if (key === 'tx_night') return o.tx_night || o.fields?.tx_night;
    return o.fields?.[key];
  }
  const IDX_ITEMS = [['taiex', '加權', 'rg-taiex', ''], ['otc', '櫃買', 'rg-otc', ''],
    ['tx_day', '台指日', 'rg-day', 'regular'], ['tx_night', '台指夜', 'rg-night', 'night'],
    ['sox', '費半', 'rg-sox', ''], ['nasdaq', '那指', 'rg-ixic', ''], ['tsmc', '台積電', 'rg-tsmc', '']];
  // 四位數以上的指數取整數，1280 寬才能單列放下七項。
  function idxNum(n, scale) {
    const digits = Math.abs(scale) >= 1000 ? 0 : 2;
    return Number(n).toLocaleString('en-US', {minimumFractionDigits: digits, maximumFractionDigits: digits});
  }
  function renderIndexList(o) {
    const list = clear($('#idx-list'));
    const session = o ? safeToken(o.tx_active_session, TX_SESSIONS, 'closed') : 'closed';
    for (const [key, label, cls, sess] of IDX_ITEMS) {
      const f = o ? txField(o, key) : null;
      const active = !!sess && session === sess;
      const live = !!(f && f.live === true);
      const move = f?.change ?? f?.pct_change;
      const dateTag = !live && f?.date ? '(' + monthDay(f.date) + ')' : '';
      const face = (live ? '●' : '') + label + dateTag;
      const item = el('span', 'rg-idx ' + cls + (active ? ' rg-active' : '') + (live ? ' rg-live' : '') + ' ' + safeToken(tone(move), TONES, 'flat'), face);
      let text = '—';
      if (f?.value != null) {
        const chg = f.change;
        const chgTxt = chg == null ? '' : (' ' + (chg > 0 ? '+' : (chg < 0 ? '' : '')) + idxNum(chg, Math.abs(chg) >= 1000 ? chg : f.value));
        text = idxNum(f.value, f.value) + chgTxt +
          (f.pct_change == null ? '' : ' (' + signed(f.pct_change, 2) + '%)');
      }
      item.appendChild(el('b', '', text));
      item.title = label + (f?.date ? '（' + monthDay(f.date) + '）' : '') + (live ? '・即時' : '') + (active ? '・交易中' : '');
      list.appendChild(item);
    }
  }
  function renderRegime() {
    const fallback = state.data?.presentation?.header?.market_regime || {};
    const o = state.overview, hit = o && REGIME_ZH[o.macro_regime];
    const light = clear($('#hdr-regime'));
    if (hit) {
      light.textContent = '大盤' + hit[0];
      light.className = 'regime-light ' + safeToken(hit[1], REGIME_LEVELS, '');
    } else {
      light.textContent = fallback.label || '大盤 —';
      light.className = 'regime-light ' + safeToken(fallback.level, REGIME_LEVELS, '');
    }
    renderIndexList(o);
  }

  async function loadOverview() {
    if (state.overview && overviewAt && Date.now() - overviewAt < 60000) {
      renderFugle(state.overview);
      renderRegime();
      renderAction();
      fitSide();
      return;
    }
    try {
      const resp = await fetch('/api/v2/market-overview', {cache:'no-store'});
      if (!resp.ok) return;
      state.overview = await resp.json();
      overviewAt = Date.now();
    } catch { return; /* 大盤膠囊失敗不擋主圖 */ }
    renderFugle(state.overview);
    renderRegime();
    renderAction();
    fitSide();
  }
  function tickTaipeiClock() {
    const node = $('#hdr-clock');
    if (!node) return;
    const parts = new Intl.DateTimeFormat('en-GB', {
      timeZone: 'Asia/Taipei', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false
    }).formatToParts(new Date());
    const grab = t => (parts.find(p => p.type === t) || {}).value || '';
    node.textContent = '台北 ' + grab('month') + '/' + grab('day') + ' ' + grab('hour') + ':' + grab('minute') + ':' + grab('second');
  }
  function startOverviewTimer() {
    clearTimeout(state.overviewTimer);
    if (document.hidden) return;
    state.overviewTimer = setTimeout(function () {
      loadOverview();
      startOverviewTimer();
    }, 60000);
  }

  function renderFresh(q) {
    const h = state.data?.presentation?.header;
    if (!h) return;
    const flow = q?.intraday_flow || {}, st = flow.market_status;
    let label = '官方收盤', kind = '', text = '官方 ' + monthDay(h.as_of_date);
    if (state.data.payload?.meta?.is_liquidity_frozen === true) label = '流動性凍結・官方收盤';
    else if (q && isLiveQuote(q)) {
      const fugle = q.price_source === 'fugle' || flow.source === 'fugle';
      const source = fugle ? '富果' : q.price_source === 'yesterday' ? '備援昨收' : '備援來源';
      label = st && st !== 'open' ? (st === 'pre' ? '盤前・' : '收盤・') + source : fugle ? '富果即時' : source;
      kind = fugle ? 'fugle' : 'backup';
      if (q.live_status === 'delayed') {
        label += '・延遲 ' + (q.delayed_age_s ?? '—') + 's';
        kind = 'stale';
      }
      text = monthDay(q.live_date) + ' ' + (q.update_time || '');
    } else if (q) {
      if (st === 'closed') label = '休市・官方收盤';
      else if (st === 'pre') label = '盤前・官方收盤';
      else if (st === 'after') label = '收盤・官方資料';
      else { label = '即時暫缺・官方收盤'; kind = 'stale'; }
      if (state.liveFailCount >= 3 && st !== 'closed') { label = '即時未更新・官方收盤'; kind = 'stale'; }
    }
    const pill = $('#fresh-src');
    pill.textContent = label;
    pill.className = 'fresh-pill ' + safeToken(kind, FRESH_TONES, '');
    $('#fresh-text').textContent = text;
  }

  function tapeTailVwap(q) {
    const pts = (q && q.intraday_points) || [];
    for (let i = pts.length - 1; i >= 0; i--) if (pts[i].vwap != null) return pts[i].vwap;
    return null;
  }
  function isFugleQuote(q) {
    return !!q && (q.price_source === 'fugle' || q.intraday_flow?.source === 'fugle');
  }
  function tugBook(q) {
    const frozen = state.data?.payload?.meta?.is_liquidity_frozen === true;
    const flow = q?.intraday_flow || {}, st = flow.market_status;
    const live = !!q && isLiveQuote(q) && st === 'open';
    const today = taipei.format(Date.now()).replaceAll('-', '');
    if (live && typeof flow.outer_ratio === 'number') {
      state.tugSnap = {symbol: state.symbol, day: today, outer_ratio: flow.outer_ratio, vwap: flow.vwap};
    }
    let settled = null;
    if (!live && !frozen && (st === 'after' || st === 'closed')) {
      const snap = state.tugSnap;
      if (typeof flow.outer_ratio === 'number') settled = flow;
      else if (snap && snap.symbol === state.symbol && snap.day === today) settled = snap;
    }
    return {frozen, flow, st, live, settled, book: live ? flow : settled};
  }
  function unifiedVwap(q, book) {
    const bookPx = book && book.vwap != null ? book.vwap : null;
    const tape = tapeTailVwap(q);
    const backup = !!q && (q.price_source === 'yesterday' || (isLiveQuote(q) && !isFugleQuote(q)));
    if (backup) return tape;
    return bookPx ?? tape;
  }
  function renderTug(q) {
    const {frozen, flow, st, live, settled, book} = tugBook(q);
    const vwap = unifiedVwap(q, book);
    const ratio = typeof book?.outer_ratio === 'number' ? Math.max(0, Math.min(1, book.outer_ratio)) : null;
    const track = $('#tug-track');
    track.classList.toggle('has-data', ratio != null);
    track.firstElementChild.style.width = ratio == null ? '0' : (ratio * 100).toFixed(1) + '%';
    const outer = ratio == null ? null : Math.round(ratio * 100);
    $('#tug-outer').textContent = '外盤 ' + (outer == null ? '—' : outer + '%');
    $('#tug-inner').textContent = '內盤 ' + (outer == null ? '—' : 100 - outer + '%');
    const why = frozen ? '凍結' : st === 'closed' ? '休市' : st === 'pre' ? '盤前' : st === 'after' ? '收盤' : '';
    const info = [];
    if (live) {
      const unit = q.market === 'EM' ? '股' : '張';
      if (flow.net_buy_5m != null) info.push('5分淨買 ' + signed(flow.net_buy_5m, 0) + unit);
      if (flow.rs_vs_taiex != null) info.push('相對大盤 ' + signed(flow.rs_vs_taiex, 2) + '%');
      if (vwap != null) info.push('均價 ' + TV2Canvas.fmtPx(vwap));
    } else if (settled) {
      info.push('收盤定格');
      info.push(vwap != null ? '均價 ' + TV2Canvas.fmtPx(vwap) : '均價 —');
    }
    const meta = $('#tug-meta');
    meta.classList.toggle('tug-final', !!settled);
    meta.textContent = live || settled ? info.join('｜') : why ? why + '・盤口停用' : '盤口暫缺';
    meta.title = info.join('｜');
    const lo = q?.large_order_summary;
    let large = '百萬大單未訂閱';
    if (why && !lo?.subscribed) large = '百萬大單未訂閱';
    else if (lo?.subscribed && lo.buy_n == null) large = '百萬大單尚無成交';
    else if (lo?.subscribed) {
      const wan = Math.round(((lo.buy_amt_twd || 0) - (lo.sell_amt_twd || 0)) / 1e4);
      large = '百萬大單 買' + lo.buy_n + '／賣' + lo.sell_n + '｜淨' + (wan > 0 ? '+' : '') + wan.toLocaleString('zh-TW') + '萬';
    }
    $('#tug-large').textContent = large;
  }

  const sizer = {dirty: {}, abort: null};
  function resetSizer() {
    sizer.abort?.abort();
    sizer.dirty = {};
    clear($('#sizer-out'));
  }
  function sizerDefaults() {
    if (!state.data) return;
    const p = state.data.presentation || {}, payload = state.data.payload || {};
    const form = $('#sizer-form').elements;
    $('#sizer').hidden = !!p.header?.is_index;
    const rows = p.three_lines?.rows || [];
    const pxOf = r => r && (r.px_raw != null ? r.px_raw : r.px_adj);
    const defRow = rows.find(r => r.key === 'defense' && pxOf(r) != null)
      || rows.find(r => r.key === 'defense_invalidation' && pxOf(r) != null);
    const hv = payload.holding_view || {};
    const invRow = rows.find(r => r.key === 'invalidation' && pxOf(r) != null);
    const values = {
      entry_px: isLiveQuote(state.live) ? state.live.price : p.header?.price_raw,
      defense_px: defRow ? pxOf(defRow) : (hv.short_defense_px != null ? hv.short_defense_px : (invRow ? pxOf(invRow) : hv.swing_invalidation_px)),
      kind: payload.meta?.is_etf ? 'etf' : 'stock'
    };
    for (const [name, value] of Object.entries(values)) {
      if (!sizer.dirty[name]) form[name].value = value ?? '';
    }
  }
  // reason 只在當沖買不起整張時才有，由呼叫端另外傳入。
  function paintSizer(out, r, reason) {
    const money = n => Math.round(n).toLocaleString('zh-TW') + ' 元';
    if (!r.total_shares) out.appendChild(el('div', 'sizer-hint', readableNote(reason) || '限損額度不足以買進 1 股'));
    else if (r.is_odd_lot_only) out.appendChild(el('div', 'sizer-big odd', '零股 ' + r.odd_shares + ' 股'));
    else out.appendChild(el('div', 'sizer-big', '可買 ' + r.lots + ' 張'));
    if (r.total_shares) {
      out.appendChild(el('div', '', '預估總金額 ' + money(r.position_notional_twd)));
      out.appendChild(el('div', '', '預估來回稅費 ' + money(r.roundtrip_cost) + '｜實際風險額 ' + money(r.actual_risk)));
    }
    if (r.direction === 'short') out.appendChild(el('div', 'sizer-hint', '防守價高於進場價：以放空方向試算'));
  }
  async function runSizer() {
    const form = $('#sizer-form').elements, out = clear($('#sizer-out'));
    const num = name => form[name].value.trim() === '' ? NaN : Number(form[name].value);
    const cap = num('max_loss_twd'), entry = num('entry_px'), defense = num('defense_px'), fee = num('fee_discount');
    let hint = '';
    if (!(cap > 0)) hint = '請輸入單筆最大虧損金額';
    else if (!(entry > 0) || !(defense > 0)) hint = '缺進場價或防守價，請先填入';
    else if (entry === defense) hint = '進場價與防守價相同，無法推算風險';
    else if (!(fee >= 0 && fee <= 1)) hint = '手續費折數請填 0 到 1（六折填 0.6）';
    sizer.abort?.abort();
    if (hint) { out.appendChild(el('div', 'sizer-hint', hint)); fitSide(); return; }
    const ctrl = sizer.abort = new AbortController();
    const query = new URLSearchParams({max_loss_twd: cap, entry_px: entry, defense_px: defense,
      kind: safeToken(form.kind.value, KINDS, 'stock'), fee_discount: fee});
    try {
      const resp = await fetch('/api/v2/position-size?' + query, {signal:ctrl.signal, cache:'no-store'});
      const body = await resp.json();
      if (ctrl.signal.aborted) return;
      if (!resp.ok || !body.ok) throw new Error('position-size');
      paintSizer(clear(out), body, body.reason);
    } catch (err) {
      if (err?.name === 'AbortError') return;
      clear(out).appendChild(el('div', 'sizer-hint', '試算暫時無法完成，請稍後再試'));
    }
    fitSide();
  }

  // 右欄首屏放不下時逐級收合次要內容，使用者可一鍵展開。
  function fitSide() {
    const side = $('#side'), expand = $('#side-expand');
    for (let level = 1; level <= 9; level++) side.classList.remove('fit-' + level);
    side.classList.toggle('expanded', state.sideExpanded && !mobile.matches);
    document.body.classList.toggle('side-expanded', state.sideExpanded && !mobile.matches);
    expand.hidden = !state.sideExpanded;
    expand.textContent = state.sideExpanded ? '收合細節' : '展開細節';
    if (mobile.matches || state.sideExpanded) return;
    for (let level = 1; level <= 9 && side.scrollHeight > side.clientHeight; level++) {
      side.classList.add('fit-' + level);
      expand.hidden = false;
    }
  }

  function subwaveText(payload, tf) {
    const meta = payload.meta || {};
    const names = {'60m': '60分', '30m': '30分', '15m': '15分'};
    const why = {requested_15m: '指定 15 分', disposition_no_15m: '處置不降 15 分', no_minute_bars: '缺分K',
      subwave_structure_unclear: '結構未清'};
    if (meta.is_liquidity_frozen === true) {
      why.liquidity_frozen = '流動性凍結';
      return '流動性凍結：不畫細微波';
    }
    if (meta.is_disposition) return '處置維持' + (names[meta.subwave_tf] || '60分');
    const name = names[meta.subwave_tf];
    const keys = String(meta.subwave_downgrade_reason || '').split(',');
    const frames = kind => ['60', '30'].filter(t => keys.includes(t + 'm' + kind)).join('、');
    const reason = [frames('_missing') && '缺 ' + frames('_missing') + ' 分', frames('_sparse') && frames('_sparse') + ' 分樣本不足',
      ...keys.map(k => why[k])].filter(Boolean).join('、');
    if (!name) {
      var have = ['60m', '30m', '15m'].some(function (t) { return (payload['bars_' + t] || []).length > 0; });
      if (have && (!reason || keys.includes('no_minute_bars'))) {
        var gap = (meta.intraday_availability || {}).minute_completeness;
        var no15 = gap && gap.incomplete === true && !(Number(gap.count_15m) > 0) && !(payload.bars_15m || []).length;
        return '細微波：本次未計算' + (no15 ? '・沒有 15 分 K' : '');
      }
      return '細微波：' + (reason || '無可用分K');
    }
    const segs = (payload.overlay_segments || []).filter(x => x.layer === 'subwave_60m_30m' && x.source_tf === meta.subwave_tf);
    const count = segs.length ? segs.length : meta.subwave_segments_count;
    const sessionOpen = !!(state.live && (state.live.market_status === 'open'
      || (state.live.intraday_flow || {}).market_status === 'open'));
    const has15 = !!(state.live && Array.isArray(state.live.live_bars_15m) && state.live.live_bars_15m.length);
    const lag = tf === '15m' && state.live && state.live.live_status === 'ok'
      && sessionOpen && state.live.skip_polling !== true && !has15 ? '・15分不含今日即時柱' : '';
    const drawn = segs.length > 0;
    const elsewhere = !count ? '' : !drawn ? '・本次未附線段' : '';
    const viewName = names[tf];
    const head = (tf && meta.subwave_tf && tf !== meta.subwave_tf && viewName)
      ? (viewName + '圖｜細微波 ' + name)
      : ('細微波 ' + name);
    return head + (count != null ? '｜' + count + '段' : '') + (reason ? '（' + reason + '）' : '') + elsewhere + lag;
  }

  // 手機主圖用滿第一屏剩下的高度，底緣留在第一屏內。
  function fitMobilePane() {
    var panes = $('#panes');
    if (!mobile.matches || matchMedia('(orientation:landscape) and (max-height:540px)').matches) {
      panes.style.removeProperty('--pane-h');
      return;
    }
    var top = panes.getBoundingClientRect().top + window.scrollY;
    var vh = window.innerHeight;
    var floor = panes.getAttribute('data-mobile') === 'minute' ? Math.min(300, vh * 0.4) : Math.max(220, Math.min(280, vh * 0.3));
    var h = Math.floor(Math.max(floor, Math.min(vh - top - 8, 480)));
    if (panes.style.getPropertyValue('--pane-h') !== h + 'px') panes.style.setProperty('--pane-h', h + 'px');
  }
  function fitTopbar() {
    var h = $('#topbar').getBoundingClientRect().height;
    if (h) document.documentElement.style.setProperty('--topbar-h', h + 'px');
    var input = $('#search');
    var hint = window.innerWidth <= 480 ? '搜尋' : input.dataset.hint || input.placeholder;
    if (!input.dataset.hint) input.dataset.hint = input.placeholder;
    if (input.placeholder !== hint) input.placeholder = hint;
  }

  function renderCharts() {
    var d = state.data;
    if (!d || state.page !== 'wave') return;
    fitMobilePane();
    var p = d.presentation || {};
    var payload = d.payload || {};
    var layout = {};
    var status = d.intraday_status;
    var compact = state.view === '35';
    const live = state.live || {};
    const tape = state.tf === 'intraday';
    const daily = (d.bars_daily_history && d.bars_daily_history.length
      ? d.bars_daily_history : (payload.bars_daily || [])).slice();
    const settledBars = daily.length;
    if (isLiveQuote(live) && live.live_daily_bar && live.live_date > daily.at(-1).trade_date) daily.push(live.live_daily_bar);
    const scan = state.pick && state.pick.entry_ref_px != null ?
      [['entry_ref', '切入'], ['defense', '防守'], ['invalidation', '失效'], ['confirm', '確認']]
        .filter(([k]) => state.pick[k + '_px'] != null)
        .map(([k, name]) => ({key:k, price:state.pick[k + '_px'], text:name + ' ' + state.pick[k + '_px']})) : null;
    const byTime = new Map((payload['bars_' + state.tf] || []).map(b => [b.timestamp, b]));
    if (isLiveQuote(live)) {
      const overlay = live['live_bars_' + state.tf] || (state.tf === '15m' ? live.live_bars_15m : null) || [];
      for (const b of overlay) {
        if (b.trade_date > d.as_of_date) byTime.set(b.timestamp, b);
      }
    }
    const minute = tape ? (live.intraday_points || []).map(b => ({
      ...b, trade_date:live.live_date, timestamp:live.live_date + ' ' + b.time, ohlc_raw:b
    })) : Array.from(byTime.values());
    const frozenMeta = payload.meta?.is_liquidity_frozen === true;
    const statusNote = frozenMeta && status === 'unavailable_frozen' ? STATUS_TEXT.unavailable_frozen :
      (status !== 'unavailable_frozen' && STATUS_TEXT[status] ? STATUS_TEXT[status] : '');
    const lastSession = tape && live.is_last_session === true;
    const gapText = state.tf === '15m' ? minuteGapText(payload) : '';
    const unavailable = tape ? (minute.length < 2 ? d.intraday_reason ||
        (frozenMeta ? STATUS_TEXT.unavailable_frozen : live.intraday_note || '尚無分時資料') : null) :
      frozenMeta && status === 'unavailable_frozen' && !minute.some(b => b.is_live_overlay) ? (d.intraday_reason || STATUS_TEXT.unavailable_frozen) :
      state.tf === '15m' && !minute.length && payload.meta?.is_disposition ? '處置分盤不降 15 分，請看 60 分' :
      !minute.length ? (d.intraday_reason || gapText || STATUS_TEXT[status] || '此週期暫無分K資料') : null;
    // 沒有分 K 時，原因只在圖中央講一次。
    const subTag = tape || unavailable ? '' : [subwaveText(payload, state.tf), gapText].filter(Boolean).join('・');
    renderMinuteNote(payload, !unavailable && (mobile.matches ? $('#panes').getAttribute('data-mobile') === 'minute' : state.view !== 'daily'));
    const sharedVwap = unifiedVwap(live, tugBook(live).book);
    const fugleVwap = isFugleQuote(live) ? sharedVwap : null;
    layout.minute = window.TV2Canvas.drawPane($('#pane-minute .layer-base'), $('#pane-minute .layer-hud'), {
      pane: 'minute', bars: minute, segments: payload.overlay_segments || [], presentation: p,
      layers: state.layers, basis: 'raw', compact: false, tf: state.tf, unavailable, tape, scan, live,
      frozen: frozenMeta, viewport: state.viewport[state.tf], subTag,
      subwaveTf: (payload.meta || {}).subwave_tf,
      hoverBox: state.hoverBox, officialVwap: sharedVwap,
      hudTitle: tape ? (lastSession ? ('休市｜最近交易日 ' + (live.intraday_date || live.live_date || '') + ' 分時') :
        (fugleVwap != null ? '分時·富果均價' : '分時' + (minute.some(b => b.vwap != null) ? '・虛線近似均價' : ''))) :
        state.tf + ' 原始' + (statusNote && !unavailable ? '・' + statusNote : '')
    });
    layout.daily = window.TV2Canvas.drawPane($('#pane-daily .layer-base'), $('#pane-daily .layer-hud'), {
      pane: 'daily', bars: daily, settledBars, segments: payload.overlay_segments || [], presentation: p,
      viewport: state.viewport.daily, brush: layout.minute.visible, scan: state.basis === 'adj' ? scan : null,
      layers: state.layers, basis: state.basis, compact: compact, tf: state.tf, live, frozen: frozenMeta,
      subwaveTf: (payload.meta || {}).subwave_tf,
      chips: p.header?.is_index ? null : (d.chip_context?.daily_chips || []),
      chipAsOf: d.chip_context?.as_of || d.chip_context?.inst_as_of || d.as_of_date,
      wavePivots: payload.daily_wave_pivots || [], hoverBox: state.hoverBox,
      patternBound: payload.pattern_bound, fib: payload.fib,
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
    renderAction();
    renderView();
    renderIntent();
    renderKeyline();
    renderLadderLive();
    renderFresh(null);
    renderTug(null);
    sizerDefaults();
    renderRiskBrief();
    renderChipCtx();
    renderIndustryCtx();
    renderGuides();
    if (state.page === 'river') renderRiver();
    if (state.page === 'heat' && state.heatSeedFor !== state.symbol) {
      state.heatSeedPending = true;
      renderHeat();
    }
    $('#tb-status').textContent = '日量 ' + TV2Canvas.volumeText(p.header.volume);
    document.title = (p.header || {}).symbol + ' ' + ((p.header || {}).name || '') + '｜終端 v2';
    $('#panes').style.visibility = $('#side').style.visibility = '';
    fitSide();
    renderCharts();
    window.__tv2Ready = { symbol: state.symbol, tf: state.tf, view: state.view, at: Date.now(),
      intraday_reason: d.intraday_reason || '', rr_reason: d.rr_reason || '' };
    if (d.payload.meta.is_liquidity_frozen === true) window.__tv2Ready.live = 'frozen';
    else pollLive(state.seq);
    if (state.page === 'river') loadValuation(state.symbol, state.seq);
  }

  const triggers = {normal:'未觸價', confirm_touched:'觸及確認', defense_breached:'穿越防守', invalidation_breached:'穿越失效'};
  const TRIGGERS = new Set(Object.keys(triggers));
  async function pollLive(seq) {
    if (document.hidden) return;
    clearTimeout(state.tickTimer);
    state.tickAbort?.abort();
    const ctrl = state.tickAbort = new AbortController();
    const start = performance.now();
    let stop = false;
    try {
      const resp = await fetch('/api/v2/live-tick?symbol=' + state.symbol + '&include_intraday=1', {signal:ctrl.signal});
      const raw = await resp.json();
      const q = applyLiveQuoteLock(Object.assign({symbol: state.symbol}, raw || {})) || raw;
      if (seq !== state.seq || ctrl.signal.aborted) return;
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
        $('#hdr-ts').title = $('#hdr-ts').textContent;
        $('#hdr-dot').className = 'status-dot ' + safeToken(stop ? 'dot-grey' : q.live_status === 'delayed' ? 'dot-amber' : 'dot-green', DOTS, 'dot-grey');
        const post = !!stop || q.skip_polling === true;
        const sameClose = post && q.live_date === h.as_of_date;
        let volume;
        if (post || sameClose) {
          volume = '日量 ' + TV2Canvas.volumeText(h.volume);
        } else {
          const label = '今日量 ';
          volume = q.volume == null ? '' : label + TV2Canvas.volumeText(q.volume) +
            (q.estimated_volume == null ? '' : ' · 預估 ' + TV2Canvas.volumeText(q.estimated_volume));
        }
        $('#tb-status').textContent = volume;
        bar.hidden = q.trigger_state === 'normal';
        bar.className = safeToken(q.trigger_state, TRIGGERS, 'normal');
        bar.textContent = [triggers[q.trigger_state], q.session_confirm_note].filter(Boolean).join(' ｜ ');
        for (const cell of document.querySelectorAll('[data-line]')) {
          const linePx = Number(cell.dataset.linePx);
          cell.textContent = Number.isFinite(linePx) ? distPctText(linePx) : ((q.distances || {})[cell.dataset.line] || '—');
        }
        renderRanges(q.ranges || p.ranges);
      } else {
        state.liveFailCount = (state.liveFailCount || 0) + 1;
        const locked = liveQuoteLock.get(state.symbol);
        if (state.liveFailCount < 3 || isFreshLockedLive(locked) || isLiveQuote(state.live)) {
          $('#hdr-dot').className = 'status-dot dot-amber';
        } else {
          state.live = q;
          renderHeader(p);
          ratios(p);
          renderRanges(p.ranges);
          document.querySelectorAll('[data-line]').forEach(cell => { cell.textContent = cell.dataset.lineDist; });
          $('#tb-status').textContent = '日量 ' + TV2Canvas.volumeText(p.header.volume);
          if (!stop || q.live_status === 'stale_prev_day') $('#hdr-ts').textContent = '即時未更新・官方 ' + p.header.as_of_date;
        }
      }
      renderFresh(q);
      renderTug(q);
      renderBook();
      if (!state.bookTimer && isLiveQuote(state.live) && !marketShut(state.live) && !(typeof isIndexSid === 'function' && isIndexSid(state.symbol))) loadBook();
      renderKeyline();
      renderView();
      renderLadderLive();
      paintDiscipline($('#card1 .discipline'), p);
      for (const node of document.querySelectorAll('[data-warn]')) node.textContent = warnText(node.dataset.warn);
      renderAlerts();
      renderAction();
      sizerDefaults();
      fitSide();
      renderCharts();
      window.__tv2Ready.live = (state.live && state.live.live_status) || q.live_status;
    } catch (err) {
      if (seq === state.seq && !ctrl.signal.aborted) {
        state.liveFailCount = (state.liveFailCount || 0) + 1;
        $('#hdr-dot').className = 'status-dot ' + (state.liveFailCount < 3 ? 'dot-amber' : 'dot-red');
        renderFresh({intraday_flow: {}});
        renderTug({intraday_flow: {}});
      }
    } finally {
      if (!stop && seq === state.seq && !ctrl.signal.aborted) {
        state.tickTimer = setTimeout(() => pollLive(seq), Math.max(250, 4000 - (performance.now() - start)));
      }
    }
  }

  function onVisibility() {
    if (document.hidden) {
      clearTimeout(state.tickTimer);
      clearTimeout(state.overviewTimer);
      clearTimeout(state.bookTimer);
      state.bookTimer = 0;
      state.tickAbort?.abort();
      return;
    }
    loadOverview();
    startOverviewTimer();
    if (!(typeof isIndexSid === 'function' && isIndexSid(state.symbol))) loadBook();
    if (state.data && !state.data.payload.meta.is_liquidity_frozen) pollLive(state.seq);
  }

  function animateView(key, view, count, anchor, fraction) {
    const current = state.viewport[key] || {count:view.count, left:view.left};
    if (current.left == null) current.left = view.left;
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
      if (done && current.left >= view.total - count - .025) current.left = null;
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
      state.viewport[key] = {left: left >= v.total - v.count - .01 ? null : left, count:v.count};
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
  const sideKey = 'wayne.tv2.side';
  const hoverKey = 'wayne.tv2.hoverbox';
  function syncTfActive() {
    const shown = mobile.matches ? $('#panes').getAttribute('data-mobile') === 'minute' : state.view !== 'daily';
    setActive('#seg-tf', 'data-tf', shown ? state.tf : '');
    setActive('#m-tf', 'data-mtf', state.tf);
    $('#m-tf').classList.toggle('show', shown);
  }
  function paintLayerCount() {
    $('#more span').textContent = document.querySelectorAll('#seg-layers button[data-layer].active').length;
  }
  function paintHoverToggle() {
    const b = $('#hover-box');
    b.classList.toggle('active', state.hoverBox);
    b.setAttribute('aria-pressed', String(state.hoverBox));
    b.textContent = '懸停框：' + (state.hoverBox ? '顯示' : '僅頂部列（零遮擋）');
  }
  function watched() {
    try {
      return JSON.parse(localStorage.getItem(watchKey) || '[]').filter(s => /^[0-9A-Z]{2,8}$/.test(s)).slice(0, 40);
    } catch { return []; }
  }
  function starLevel(sid) {
    const note = state.cloud?.get(sid);
    if (note) return note.star_level === 'holding' ? 'holding' : 'watch';
    return watched().includes(sid) ? 'watch' : '';
  }
  function updateStar() {
    const level = starLevel(state.symbol);
    const star = $('#star');
    star.textContent = level ? '★' : '☆';
    star.classList.toggle('star-holding', level === 'holding');
    star.classList.toggle('star-watch', level === 'watch');
    star.setAttribute('aria-pressed', String(!!level));
    star.title = state.cloud ? '點一下切換：觀察星（青色）→ 持股星（琥珀金）→ 移除'
      : '加入／移除本機觀察星；解鎖持股作戰室後可用雙色雲端星';
  }
  function saveLocal(ids) {
    try { localStorage.setItem(watchKey, JSON.stringify(ids)); return true; }
    catch { toast('瀏覽器無法儲存自選'); return false; }
  }
  function toggleStar() {
    if (state.cloud) { cycleCloudStar(state.symbol); return; }
    const ids = watched(), i = ids.indexOf(state.symbol);
    if (i >= 0) ids.splice(i, 1);
    else if (ids.length < 40) ids.push(state.symbol);
    else return toast('自選上限 40 檔');
    if (!saveLocal(ids)) return;
    updateStar();
    if (state.tab === 'watch' && !$('#drawer').inert) drawer(true);
  }
  // 雲端寫入是整列覆蓋，改星等時要把原有欄位一起送回。
  async function cycleCloudStar(sid) {
    const level = starLevel(sid), note = state.cloud.get(sid);
    try {
      if (level === 'holding') {
        if (!window.confirm(sid + ' 要從自選移除嗎？')) return;
        if (note) await personal('DELETE', 'watchlist/' + encodeURIComponent(sid));
        saveLocal(watched().filter(s => s !== sid));
        toast('已移除 ' + sid);
      } else {
        const next = level === 'watch' ? 'holding' : 'watch';
        await personal('POST', 'watchlist', Object.assign({}, note, {symbol: sid, star_level: next}));
        toast(sid + (next === 'holding' ? ' 已標為持股星' : ' 已加入觀察星'));
      }
      await loadCloud();
      if (state.tab === 'watch' && !$('#drawer').inert) drawer(true);
    } catch (err) {
      if (err.message !== 'locked') toast('雲端自選暫時無法儲存');
    }
  }
  function selectRow(row) {
    clearTimeout(state.rowClickTimer);
    state.rowClickTimer = setTimeout(function () {
      if (mobile.matches) {
        drawer(false);
        window.scrollTo(0,0);
      }
      showWaveFor(row.symbol);
      if (state.view === 'daily' && state.tf === 'intraday') state.tf = '60m';
      load(row.symbol, state.tab === 'scan' ? row : null);
      document.querySelectorAll('.stock-row').forEach(b => {
        b.classList.toggle('active', b.dataset.symbol === row.symbol);
        if (!mobile.matches && b.classList.contains('active')) b.scrollIntoView({block:'nearest'});
      });
    }, 180);
  }
  function watchGrade(q, trigger) {
    const fallback = {cls: trigger, text: triggers[trigger], show: trigger !== 'normal'};
    const px = Number(q.price != null ? q.price : q.close);
    const confirm = Number(q.confirm_px);
    const defense = Number(q.defense_px);
    const invalid = Number(q.invalidation_px);
    const hasLevel = Number.isFinite(confirm) || Number.isFinite(defense) || Number.isFinite(invalid);
    if (!hasLevel || !Number.isFinite(px) || px <= 0) return fallback;
    const bear = q.direction === 'bear';
    const broken = function (line) { return bear ? px > line : px < line; };
    const sidePct = function (line) {
      return (px - line) / px * 100;
    };
    if (Number.isFinite(invalid) && invalid > 0 && broken(invalid)) {
      return {cls: 'grade-break-inv', text: '破失效', show: true};
    }
    if (Number.isFinite(defense) && defense > 0 && broken(defense)) {
      return {cls: 'grade-break-def', text: '破防守', show: true};
    }
    if (Number.isFinite(defense) && defense > 0 && !broken(defense)) {
      const p = sidePct(defense);
      if (p >= 0 && p <= 3) return {cls: 'grade-near-def', text: '近防守 +' + p.toFixed(1) + '%', show: true};
    }
    const signed = Number.isFinite(confirm) && confirm > 0 ? sidePct(confirm) : null;
    if (q.overheat_blocked === true || (signed != null && signed > 5)) {
      return {cls: 'grade-hot', text: '過熱待回', show: true};
    }
    if (signed != null && signed >= 0 && signed <= 3) {
      return {cls: 'grade-just', text: '剛過確認 +' + signed.toFixed(1) + '%', show: true};
    }
    if (signed != null && signed > 3 && signed <= 5) {
      return {cls: 'grade-past', text: '已過確認 +' + signed.toFixed(1) + '%', show: true};
    }
    if (signed != null && signed < 0 && signed >= -3) {
      return {cls: 'grade-near-conf', text: '近確認 -' + Math.abs(signed).toFixed(1) + '%', show: true};
    }
    return fallback;
  }
  function paintWatchMarks(row, q) {
    const box = row.querySelector('.watch-marks');
    if (!box) return;
    clear(box);
    if (!row.dataset.levels && (q.confirm_px != null || q.defense_px != null)) {
      box.appendChild(document.createTextNode('確 ' + (q.confirm_px ?? '—') + '｜防 ' + (q.defense_px ?? '—')));
    }
    if (q.below_ma60 === true) box.appendChild(el('em', 'chip-ma', '破季線'));
    if (q.inst_5d != null && q.inst_5d !== '') {
      const n = Number(q.inst_5d);
      if (Number.isFinite(n)) {
        const sign = n > 0 ? '+' : '';
        box.appendChild(el('em', n > 0 ? 'chip-up' : n < 0 ? 'chip-dn' : 'chip-pe', '法人5日 ' + sign + n + '張'));
      }
    }
    if (q.pe != null && q.pe !== '') {
      const pe = Number(q.pe);
      if (Number.isFinite(pe)) box.appendChild(el('em', 'chip-pe', 'PE ' + pe.toFixed(1)));
    }
  }
  function csvCell(v) {
    var s = v == null ? '' : String(v);
    if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;
    return '"' + s.replace(/"/g, '""') + '"';
  }
  function scannerCsvText(s) {
    var heads = ['頁籤', '代號', '名稱', '市場', '產業', '梯隊', '吻合分', '參考價', '確認價', '防守價', '失效價', '觀察帶', '必看提醒', '風險備註'];
    var groups = [].concat(s.tab_labels || [], [
      {code: 'exhaust_warnings', label: '末段耗盡警戒'},
      {code: 'disposition_watchlist', label: '處置觀察'},
      {code: 'rotation_unfired', label: '輪動未噴（已驗證）'}
    ]);
    var briefs = s.risk_briefs || {};
    var lines = [heads.map(csvCell).join(',')];
    groups.forEach(function (g) {
      var rows = (s.tabs && s.tabs[g.code]) || s[g.code] || [];
      rows.forEach(function (r) {
        var brief = briefs[r.symbol] || {};
        var zone = brief.ideal_watch_zone || {};
        var band = (zone.low != null && zone.high != null) ? (zone.low + '–' + zone.high) : '';
        var must = (brief.must_see || []).filter(Boolean).join('；');
        lines.push([
          g.label, r.symbol, r.name, r.market, r.sector, brief.t_ladder, r.match_score,
          r.entry_ref_px, r.confirm_px, r.defense_px, r.invalidation_px, band, must, r.risk_note
        ].map(csvCell).join(','));
      });
    });
    return '\uFEFF' + lines.join('\n');
  }
  function exportScannerCsv() {
    var s = state.scanner;
    if (!s) {
      toast('請先開啟選股再匯出');
      return;
    }
    var day = String(s.as_of_date || '').replace(/\D/g, '') || 'na';
    var blob = new Blob([scannerCsvText(s)], {type: 'text/csv;charset=utf-8'});
    var a = el('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'waynebot_scanner_' + day + '.csv';
    a.click();
    URL.revokeObjectURL(a.href);
  }
  async function refreshQuotes(seq) {
    const ids = state.picks.map(r => r.symbol).slice(0, 40);
    if (!ids.length) return;
    try {
      const resp = await fetch('/api/v2/watchlist-quotes?symbols=' + encodeURIComponent(ids.join(',')));
      const data = await resp.json();
      if (seq !== state.drawerSeq) return;
      for (const incoming of data.quotes || []) {
        const q = applyLiveQuoteLock(incoming) || incoming;
        rememberName(q.symbol, q.name);
        const pick = state.picks.find(r => r.symbol === q.symbol);
        if (pick) pick.name = q.name || pick.name || state.nameMap[q.symbol] || '';
        const b = document.querySelector('.stock-row[data-symbol="' + q.symbol + '"]');
        if (!b) continue;
        const sig = JSON.stringify([q.price, q.change_pct_text, q.trigger_state, q.name, q.confirm_px, q.defense_px,
          q.invalidation_px, q.below_ma60, q.inst_5d, q.pe, q.overheat_blocked, q.direction, q.industry_short, q.industry_name]);
        if (b.dataset.sig === sig) continue;
        b.dataset.sig = sig;
        const trigger = safeToken(q.trigger_state, TRIGGERS, 'normal');
        const grade = watchGrade(q, trigger);
        b.querySelector('i').className = trigger;
        b.querySelector('i').title = grade.text;
        const label = b.querySelector('span.row-label') || b.querySelector('span');
        if (label) {
          const tag = label.querySelector('.t-tag');
          const star = label.querySelector('.row-star');
          label.textContent = stockLabel(q.symbol, q.name || (pick && pick.name));
          if (star) label.prepend(star);
          if (tag) label.appendChild(tag);
          const industry = state.tab === 'watch' && (q.industry_short || q.industry_name);
          if (industry) label.appendChild(el('span', 'ind-chip', industry));
        }
        const price = b.querySelector('strong');
        price.className = safeToken(tone(q.change ?? q.pct_change), TONES, 'flat');
        price.textContent = q.price != null ? q.price + '  ' + q.change_pct_text : '無即時價';
        if (grade.show) price.prepend(el('span', 'touch ' + grade.cls, grade.text));
        paintWatchMarks(b, q);
        if (data.sparks && data.sparks[q.symbol]) {
          state.watchSparks = Object.assign({}, state.watchSparks || {}, data.sparks);
          if (!b.querySelector('svg.spark')) {
            var sp = sparkSvg(data.sparks[q.symbol]);
            if (sp) b.appendChild(sp);
          }
        }
      }
      if (data.skip_polling) return;
    } catch {
      if (seq === state.drawerSeq) $('#drawer-info').textContent = '即時行情暫時無法更新';
    }
    if (seq === state.drawerSeq) state.drawerTimer = setTimeout(() => refreshQuotes(seq), 12000);
  }
  function chainMirrorPins(ic, current) {
    const out = [];
    if (!ic) return out;
    const cur = String(current || '');
    const lead = ic.leader && ic.leader.symbol;
    if (lead && String(lead) !== cur) {
      out.push({kind: 'leader', symbol: String(lead), name: (ic.leader && ic.leader.name) || ''});
    }
    const vg = ic.vanguard_symbol;
    if (vg && String(vg) !== cur && String(vg) !== String(lead || '')) {
      out.push({kind: 'vanguard', symbol: String(vg), name: ic.vanguard_name || ''});
    }
    return out;
  }
  function chainMirrorBar(pins) {
    const bar = el('div', 'chain-mirror');
    bar.appendChild(el('div', 'chain-mirror-title', '同鏈照妖鏡'));
    (pins || []).forEach(function (p) {
      const label = p.kind === 'leader' ? '鏈龍頭 ' : '近期急先鋒 ';
      const b = el('button', 'chain-mirror-jump', label + stockLabel(p.symbol, p.name));
      b.type = 'button';
      b.addEventListener('click', function () { choose(p.symbol); });
      bar.appendChild(b);
    });
    return bar;
  }
  function uniqueRows(list) {
    const seen = new Set();
    return (Array.isArray(list) ? list : []).filter(r => {
      if (!r) return false;
      const sid = String(r.symbol || '').toUpperCase();
      if (seen.has(sid)) return false;
      seen.add(sid);
      return true;
    });
  }
  // 舊版預算檔由後端背景補算價位：輪動名單暫空，處置列的價位與型態都還是空的。
  function scanLevelsPending(s, code, rows) {
    if (!s || s.status !== 'ready') return false;
    const meta = s.rotation_unfired_meta || {};
    const flagged = s.levels_pending === true || meta.pending === true || meta.computing === true;
    const synced = !!meta.verified_days;
    if (code === 'rotation_unfired') {
      return !rows.length && (flagged || (synced && meta.levels_source !== 'chart_payload_v2'));
    }
    if (code === 'disposition_watchlist') {
      return rows.some(r => r.levels_pending === true || ((flagged || synced) && !r.primary_code &&
        r.defense_px == null && r.invalidation_px == null && r.confirm_px == null));
    }
    return false;
  }
  async function drawer(open, reuse) {
    cancelWarm();
    const seq = ++state.drawerSeq;
    clearTimeout(state.drawerTimer);
    clearTimeout(state.scanPollTimer);
    $('#drawer').inert = !open;
    $('#drawer').classList.toggle('open', open);
    document.body.classList.toggle('drawer-open', open);
    $('#btn-scanner').setAttribute('aria-expanded', String(open));
    if (!open) {
      state.scanPollLeft = 0;
      state.levelPolls = 0;
      return;
    }
    setActive('.drawer-head', 'data-tab', state.tab);
    if (state.tab !== 'scan') { $('#scan-help').hidden = true; $('#scan-help').textContent = ''; }
    $('#btn-export-scan').hidden = state.tab === 'cockpit';
    paintKeyBar();
    paintPersonalChrome();
    const tabs = $('#strategies'), list = $('#drawer-list'), info = $('#drawer-info');
    if (state.tab !== 'scan' || !state.drawerDigest) {
      state.drawerDigest = '';
      state.picks = [];
      clear(tabs);
      clear(list);
    }
    if (state.tab === 'cockpit') {
      state.scanPollLeft = 0;
      const infoC = $('#drawer-info');
      if (opsKey() && infoC) infoC.textContent = '空間 ' + (state.userId || 'owner') + ' · 讀取持股…';
      return renderCockpit(seq);
    }
    var scanStatus = '';
    var scanEta = 0;
    var levelsPending = false;
    var levelsDone = false;
    if (state.tab === 'scan') {
      if (!state.drawerDigest) info.textContent = '讀取選股…';
      try {
        // 切頁籤直接用剛拿到的整包名單，不重抓。
        let s = reuse === true ? state.scanner : null;
        if (!s) {
          const resp = await fetch('/api/v2/scanner');
          s = await resp.json();
          if (seq !== state.drawerSeq) return;
          if (!resp.ok) throw Error();
        }
        state.scanner = s;
        if (s.sparks && typeof s.sparks === 'object') state.scanSparks = s.sparks;
        scanStatus = s.status || '';
        scanEta = Number(s.computing_eta_s) || 8;
        const groups = [...s.tab_labels, {code:'exhaust_warnings',label:'末段耗盡警戒'},
          {code:'disposition_watchlist',label:'處置觀察'},
          {code:'rotation_unfired',label:'輪動未噴（已驗證）'}];
        const rows = code => uniqueRows((s.tabs && s.tabs[code]) || s[code] || []);
        if (!state.strategy) state.strategy = (groups.find(g => rows(g.code).length) || groups[0]).code;
        for (const group of groups) rememberNames(rows(group.code));
        levelsPending = scanLevelsPending(s, state.strategy, rows(state.strategy));
        const pollsUsed = state.levelPolls || 0;
        levelsDone = levelsPending && pollsUsed >= 8;
        const infoText = [s.as_of_date, s.status === 'ready' ? '' : s.status === 'computing' ? ('選股價位更新中…背景計算中（約 ' + scanEta + ' 秒）') : '暫不可用',
          levelsPending ? (levelsDone ? '選股價位仍在更新，請稍後重開選股' : '選股價位更新中…') : '',
          s.heatmap_stale ? '資金表過期 ' + (s.heatmap_as_of || '') : ''].filter(Boolean).join(' · ');
        if (info.textContent !== infoText) info.textContent = infoText;
        if (s.status === 'computing') {
          if (state.scanPollLeft <= 0) state.scanPollLeft = 24;
          state.scanPollLeft -= 1;
          if (state.scanPollLeft > 0) {
            state.scanPollTimer = setTimeout(function () {
              if (seq === state.drawerSeq) drawer(true);
            }, 2500);
          }
        } else {
          state.scanPollLeft = 0;
          if (levelsPending && !levelsDone) {
            state.scanPollTimer = setTimeout(function () {
              if (seq !== state.drawerSeq) return;
              state.levelPolls = pollsUsed + 1;
              drawer(true);
            }, 3000);
          } else if (!levelsPending) state.levelPolls = 0;
        }
        if (levelsDone) levelsPending = false;
        state.levelsPending = levelsPending;
        const digest = scanDigest(s, groups, rows);
        if (digest === state.drawerDigest) {
          list.querySelectorAll('.stock-row').forEach(b => b.classList.toggle('active', b.dataset.symbol === state.symbol));
          refreshQuotes(seq);
          return;
        }
        state.drawerDigest = digest;
        clear(tabs);
        clear(list);
        for (const group of groups) {
          const btn = el('button', group.code === state.strategy ? 'active' : '', group.label + ' (' + rows(group.code).length + ')');
          btn.onclick = () => { state.strategy = group.code; state.levelPolls = 0; drawer(true, true); };
          tabs.appendChild(btn);
        }
        state.picks = rows(state.strategy).map(r => Object.assign({}, r, {
          name: r.name || state.nameMap[r.symbol] || ''
        }));
      } catch {
        if (seq === state.drawerSeq) info.textContent = '選股暫時無法讀取';
        state.scanPollLeft = 0;
        return;
      }
    } else {
      state.scanPollLeft = 0;
      if (opsKey() && !state.cloud) {
        info.textContent = '讀取雲端自選…';
        try { await loadCloud(); } catch { /* 讀不到就只列本機自選 */ }
        if (seq !== state.drawerSeq) return;
        paintKeyBar();
      }
      state.picks = uniqueRows(watchRows());
      if (state.catFilter && state.catFilter !== 'all') {
        state.picks = state.picks.filter(r => {
          const g = String((state.cloud && state.cloud.get(r.symbol) || {}).custom_group || '');
          if (state.catFilter === 'none') return !g;
          return g === state.catFilter;
        });
      }
      paintCatChips();
      info.textContent = '空間 ' + (state.userId || 'owner') + ' · 本機自選 ' + watched().length + ' / 40 · ' + (state.cloud
        ? '雲端自選 ' + state.cloud.size + ' 檔（琥珀金星＝持股、青色星＝觀察）' : '點頂欄星號增刪') +
        (state.picks.length > 40 ? ' · 僅前 40 檔帶行情' : '');
      const pins = chainMirrorPins(state.data && state.data.industry_context, state.symbol);
      if (pins.length) list.appendChild(chainMirrorBar(pins));
    }
    var help = $('#scan-help');
    if (help) {
      if (state.tab === 'scan') {
        help.textContent = SCAN_HELP[state.strategy] || '';
        help.hidden = !help.textContent;
      } else {
        help.hidden = true;
        help.textContent = '';
      }
    }
    if (!state.picks.length) {
      var emptyTxt = '目前沒有標的';
      if (state.tab === 'scan' && scanStatus === 'computing') {
        emptyTxt = '選股價位更新中…背景計算中，約 ' + scanEta + ' 秒後自動更新';
      } else if (levelsPending) {
        emptyTxt = '選股價位更新中…';
      } else if (levelsDone) {
        emptyTxt = '選股價位仍在更新，請稍後重開選股';
      } else if (state.tab === 'scan') {
        emptyTxt = SCAN_EMPTY[state.strategy] || '目前沒有標的';
      }
      list.appendChild(el('div', 'elim', emptyTxt));
    }
    const briefs = (state.tab === 'scan' && state.scanner && state.scanner.risk_briefs) || {};
    const closeTab = state.strategy === 'exhaust_warnings' || state.strategy === 'disposition_watchlist' || state.strategy === 'rotation_unfired';
    for (const r of state.picks) {
      const b = el('button', 'stock-row' + (state.symbol === r.symbol ? ' active' : ''));
      b.dataset.symbol = r.symbol;
      const name = el('span', 'row-label', stockLabel(r.symbol, r.name));
      const brief = briefs[r.symbol];
      if (brief) {
        const tier = safeToken(brief.t_ladder, T_TIERS, '');
        if (tier) name.appendChild(el('em', 't-tag ' + tier.toLowerCase(), tier));
      }
      const level = state.tab === 'watch' ? starLevel(r.symbol) : '';
      if (level) name.prepend(el('span', 'row-star ' + level, '★'));
      b.append(el('i', 'normal'), name, el('strong', '', '—'));
      const closePx = r.close_px != null ? r.close_px : r.entry_ref_px;
      const hasLevel = closePx != null || r.defense_px != null || r.invalidation_px != null || r.confirm_px != null || r.target_px != null || r.target_1_px != null;
      if (r.match_score != null || hasLevel) {
        const pxWord = closeTab ? '收盤 ' : '切入 ';
        const head = r.match_score != null
          ? ('吻合 ' + r.match_score + (closePx == null ? '' : ' · ' + pxWord + closePx))
          : (closePx == null ? '' : pxWord + closePx);
        const sub = el('small', '', head);
        const levelBit = (...parts) => { const bit = el('span', 'lv-bit'); bit.append(...parts); sub.append('　', bit); };
        if (r.defense_px != null) levelBit('防守 ', el('b', 'guard', r.defense_px));
        if (r.invalidation_px != null) levelBit('失效 ', el('b', 'invalid', r.invalidation_px));
        if (r.defense_px != null && r.defense_px === r.invalidation_px) sub.append(el('em', 'same-tag', '同結構防線'));
        if (r.confirm_px != null) levelBit('確認 ' + r.confirm_px);
        if (state.tab === 'scan' && (r.defense_px != null || r.confirm_px != null)) b.dataset.levels = '1';
        const rr = validRR(r.rr1);
        if (rr != null) {
          const low = isLowRR(rr);
          sub.append('　', el('em', low ? 'rr-warn' : 'rr-ok', '風報 ' + rr.toFixed(1) + 'x' + (low ? '（低風報）' : '')));
        } else if (r.rr_reason) {
          sub.append('　', el('em', 'rr-reason', r.rr_reason));
        }
        if (head || sub.childNodes.length) b.appendChild(sub);
      }
      if (brief) {
        const must = (brief.must_see || [])[0];
        const zone = brief.ideal_watch_zone || {};
        var hint = must || '';
        if (!hint && zone.low != null && zone.high != null) hint = '觀察價帶 ' + zone.low + '–' + zone.high;
        if (hint) b.appendChild(el('small', 'scan-hint', hint));
      }
      b.appendChild(el('small', 'watch-marks'));
      var sparkSrc = (state.tab === 'scan' ? (state.scanner && state.scanner.sparks) : state.watchSparks) || {};
      var spark = sparkSvg(sparkSrc[r.symbol]);
      if (spark) b.appendChild(spark);
      b.onclick = () => selectRow(r);
      b.onmouseenter = () => warm(r.symbol);
      b.onmouseleave = () => clearTimeout(warmTimer);
      if (state.tab === 'watch' && state.cloud && state.cloud.get(r.symbol)) {
        const wrap = el('div', 'watch-item');
        wrap.append(b, categorySelect(r.symbol));
        list.appendChild(wrap);
      } else {
        list.appendChild(b);
      }
    }
    refreshQuotes(seq);
  }

  // 只比對畫面上看得到的欄位；即時價由 refreshQuotes 逐列更新，不觸發整列重繪。
  function scanDigest(s, groups, rows) {
    const briefs = s.risk_briefs || {};
    const shown = rows(state.strategy);
    return JSON.stringify([state.strategy, shown.length || s.status, !shown.length && !!state.levelsPending, groups.map(g => [g.code, g.label, rows(g.code).length]),
      shown.map(r => {
        const b = briefs[r.symbol] || {};
        return [r.symbol, r.name, r.match_score, r.entry_ref_px, r.defense_px, r.invalidation_px, r.confirm_px,
          b.t_ladder, (b.must_see || [])[0], b.ideal_watch_zone?.low, b.ideal_watch_zone?.high];
      })]);
  }

  function marketShut(q) {
    const st = (q?.intraday_flow || {}).market_status || q?.market_status;
    return !!q && (q.skip_polling === true || st === 'closed' || st === 'after');
  }

  function sameStructure() {
    const d = state.data;
    if (!d) return false;
    const hv = d.payload?.holding_view || {};
    return d.payload?.levels?.level_note === 'defense_equals_invalidation_same_structure'
      || d.presentation?.three_lines?.defense_equals_invalidation === true
      || (hv.short_defense_px != null && hv.short_defense_px === hv.swing_invalidation_px);
  }

  function takeoverAlert() {
    if (state.side !== 'holding') return null;
    return (liveQuoteNow()?.intraday_alerts || []).find(a => a && a.takeover_primary_glow === true
      && (!a.symbol || String(a.symbol).toUpperCase() === state.symbol)) || null;
  }
  function renderTakeover(light) {
    const box = $('#takeover'), hit = takeoverAlert();
    box.hidden = !hit;
    light.classList.toggle('calm', !!hit);
    if (!hit) { clear(box); return; }
    const px = n => TV2Canvas.fmtPx(n, false);
    clear(box).appendChild(el('b', '', '調節提醒｜魚身滿足帶' +
      (hit.zone_low != null && hit.zone_high != null ? ' ' + px(hit.zone_low) + '–' + px(hit.zone_high) : '')));
    if (hit.note) box.appendChild(el('span', '', hit.note));
  }

  function renderFugle(o) {
    const s = (o && o.fugle_status) || {}, pill = $('#fugle-pill');
    const revoked = s.fugle_auth_revoked === true;
    let text = '';
    if (revoked) text = '富果停權：行情降級改用備援';
    else if (s.fugle_renew_warning === true) {
      const days = Number(s.fugle_renew_days_left);
      text = !Number.isFinite(days) ? '富果需續約' : days >= 0 ? '富果續約倒數 ' + days + ' 天' : '富果續約已逾期 ' + (-days) + ' 天';
    }
    pill.hidden = !text;
    pill.textContent = text;
    pill.classList.toggle('revoked', revoked);
    pill.title = [s.fugle_renew_day && '續約日 ' + s.fugle_renew_day, s.fugle_auth_alert].filter(Boolean).join('｜');
  }

  // 五檔／分價量只在面板打開時才向後端要。
  function renderBook() {
    const panel = $('#book-panel');
    if (panel.hidden) return;
    clear(panel);
    const head = el('div', 'book-head');
    const close = el('button', '', '收合');
    close.type = 'button';
    close.onclick = () => toggleBook(false);
    head.append(el('b', '', '盤口　' + stockLabel(state.symbol)), close);
    panel.appendChild(head);
    const q = state.live, shut = marketShut(q);
    const note = text => panel.appendChild(el('div', 'book-note', text));
    if (typeof isIndexSid === 'function' && isIndexSid(state.symbol)) {
      note('指數無個股五檔');
      return;
    }
    if (shut) note('已收盤：以下為最後取得的資料');
    const data = state.book;
    if (state.bookError) note('盤口暫時無法讀取');
    else if (!data) note('讀取盤口…');
    else {
      const ob = data.orderbook || {};
      const bids = ob.bids || [], asks = ob.asks || [];
      const size = n => n == null ? '—' : Math.round(n).toLocaleString('zh-TW');
      const px = n => n == null ? '—' : TV2Canvas.fmtPx(n, false);
      if (bids.length || asks.length) {
        const table = el('table', 'book-five');
        const tr = cells => {
          const row = el('tr');
          cells.forEach(([tag, cls, text]) => row.appendChild(el(tag, cls, text)));
          table.appendChild(row);
        };
        tr([['th', '', '買量(張)'], ['th', '', '買價'], ['th', '', '賣價'], ['th', '', '賣量(張)']]);
        for (let i = 0; i < Math.max(bids.length, asks.length); i++) {
          const b = bids[i] || {}, a = asks[i] || {};
          tr([['td', '', size(b.size)], ['td', 'up', px(b.price)], ['td', 'down', px(a.price)], ['td', '', size(a.size)]]);
        }
        panel.appendChild(table);
      } else note(shut ? '收盤：暫無五檔' : '暫無五檔資料');
      const rows = (data.volumes && data.volumes.rows) || [];
      const poc = data.volumes_poc;
      if (poc && poc.price != null) {
        panel.appendChild(el('div', 'book-poc', '成交最多價位（POC）' + px(poc.price) + '｜' + size(poc.volume) + ' 張'));
        const top = rows.slice().sort((a, b) => b.volume - a.volume).slice(0, 8).sort((a, b) => b.price - a.price);
        const max = Math.max(1, ...top.map(r => r.volume));
        for (const r of top) {
          const line = el('div', 'book-vol' + (r.price === poc.price ? ' poc' : ''));
          const bar = el('i');
          bar.style.width = Math.max(2, r.volume / max * 100).toFixed(1) + '%';
          const track = el('span', 'book-track');
          track.appendChild(bar);
          line.append(el('span', '', px(r.price)), track, el('span', '', size(r.volume)));
          panel.appendChild(line);
        }
      } else note(shut ? '收盤：暫無分價量' : '暫無分價量資料');
    }
    const lo = q?.large_order_summary;
    const wan = n => Math.round((n || 0) / 1e4).toLocaleString('zh-TW') + ' 萬';
    let big = '百萬大單：未訂閱';
    if (lo?.subscribed && lo.buy_n == null) big = '百萬大單：尚無成交';
    else if (lo?.subscribed) big = '百萬大單：買 ' + lo.buy_n + ' 筆 ' + wan(lo.buy_amt_twd) + '／賣 ' + lo.sell_n + ' 筆 ' + wan(lo.sell_amt_twd);
    panel.appendChild(el('div', 'book-large', big));
  }
  async function loadBook() {
    clearTimeout(state.bookTimer);
    state.bookTimer = 0;
    if ($('#book-panel').hidden || document.hidden) return;
    const sid = state.symbol;
    state.bookAbort?.abort();
    const ctrl = state.bookAbort = new AbortController();
    if (typeof isIndexSid === 'function' && isIndexSid(sid)) {
      state.book = { skip_reason: 'index' };
      state.bookError = false;
      renderBook();
      return;
    }
    try {
      const resp = await fetch('/api/v2/orderbook?symbol=' + encodeURIComponent(sid), {cache:'no-store', signal: ctrl.signal});
      const body = await resp.json();
      if (sid !== state.symbol) return;
      if (body && body.symbol && String(body.symbol).toUpperCase() !== sid) return;
      if (!resp.ok) throw new Error('orderbook');
      state.book = body;
      state.bookError = false;
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      if (sid !== state.symbol) return;
      state.bookError = true;
    }
    renderBook();
    clearTimeout(state.bookTimer);
    state.bookTimer = isLiveQuote(state.live) && !marketShut(state.live) ? setTimeout(loadBook, 5000) : 0;
  }
  function toggleBook(open) {
    const panel = $('#book-panel');
    panel.hidden = !open;
    $('#book-toggle').setAttribute('aria-expanded', String(open));
    renderBook();
    loadBook();
  }

  // 操作密鑰只放本分頁的 sessionStorage，只用來打個人 API。空間名稱可記在 localStorage。
  const opsStore = 'wayne.tv2.ops';
  const userStore = 'wayne.tv2.userId';
  function sanitizeUserId(raw) {
    var cleaned = String(raw == null ? '' : raw).trim().replace(/[^A-Za-z0-9_-]/g, '').slice(0, 32);
    return cleaned || 'owner';
  }
  function readStoredUserId() {
    try { return sanitizeUserId(localStorage.getItem(userStore)); } catch { return 'owner'; }
  }
  function writeStoredUserId(id) {
    try { localStorage.setItem(userStore, id); } catch { /* 無痕模式只影響下次預設 */ }
  }
  function filterNotesByCategory(notes, filter) {
    var rows = notes || [];
    if (!filter || filter === 'all') return rows.slice();
    return rows.filter(function (n) {
      var g = String((n && n.custom_group) || '');
      if (filter === 'none') return !g;
      return g === filter;
    });
  }
  function assembleRestoreBody(opts) {
    var body = { confirm: !!(opts && opts.confirm === true) };
    if (opts && opts.passphrase) body.passphrase = String(opts.passphrase);
    if (opts && opts.payload_b64) body.payload_b64 = String(opts.payload_b64);
    else if (opts && opts.filename) body.filename = String(opts.filename);
    return body;
  }
  function restoreErrorText(status, payload) {
    var code = payload && payload.error;
    if (status === 401 || code === 'unauthorized') return '尚未解鎖或密鑰不正確';
    if (status === 403 || code === 'bad_key') return '解密密碼不對';
    if (code === 'missing_key') return '請輸入解密密碼，或確認伺服器已設預設密鑰';
    if (code === 'restore_failed') return '備份檔可能損壞，無法還原';
    if (code === 'confirm_required') return '請先確認再還原';
    if (code === 'missing_source') return '請先選伺服器備份或上傳本機檔';
    if (code === 'ambiguous_source') return '請只選一種來源：伺服器檔或本機上傳';
    if (code === 'bad_json') return '還原資料格式不對';
    if (status === 400) return '還原失敗，請檢查檔案與密碼';
    return '還原失敗，請稍後再試';
  }
  function bytesToB64(buf) {
    var bytes = new Uint8Array(buf);
    var chunk = 0x8000;
    var parts = [];
    for (var i = 0; i < bytes.length; i += chunk) {
      parts.push(String.fromCharCode.apply(null, bytes.subarray(i, i + chunk)));
    }
    return btoa(parts.join(''));
  }
  function opsKey() {
    try { return sessionStorage.getItem(opsStore) || ''; } catch { return ''; }
  }
  function paintKeyBar() {
    const on = !!opsKey();
    $('#key-bar').hidden = state.tab === 'scan';
    $('#key-form').hidden = on;
    $('#key-state').hidden = !on;
    $('#key-state span').textContent = on ? '已解鎖（密鑰只存在本分頁）' : '';
  }
  function lockPersonal(hint) {
    try { sessionStorage.removeItem(opsStore); } catch { /* 無痕模式本來就沒存 */ }
    state.cloud = null;
    $('#key-hint').textContent = hint;
    paintKeyBar();
    updateStar();
  }
  async function personal(method, path, body) {
    const key = opsKey();
    if (!key) throw new Error('locked');
    const init = {method, headers: {'X-Wayne-Ops-Secret': key, 'X-Wayne-User-Id': state.userId || 'owner'}, cache: 'no-store'};
    if (body) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body);
    }
    const resp = await fetch('/api/v2/personal/' + path, init);
    let data = {};
    try { data = await resp.json(); } catch { data = {}; }
    if (resp.status === 401) {
      lockPersonal('密鑰不正確，請重新輸入');
      throw new Error('locked');
    }
    if (!resp.ok) {
      const err = new Error('personal');
      err.status = resp.status;
      err.payload = data;
      throw err;
    }
    return data;
  }
  async function loadCloud() {
    const data = await personal('GET', 'watchlist');
    state.cloud = new Map((data.notes || []).map(n => [String(n.symbol), n]));
    rememberNames(data.notes);
    updateStar();
    try { await loadCategories(); } catch { state.categories = []; }
  }
  async function loadCategories() {
    const data = await personal('GET', 'categories');
    state.categories = data.categories || [];
  }
  function paintPersonalChrome() {
    const personalTab = state.tab === 'watch' || state.tab === 'cockpit';
    const unlocked = !!opsKey();
    const space = $('#ledger-space');
    const cats = $('#cat-bar');
    const restore = $('#restore-panel');
    if (space) space.hidden = !personalTab;
    if (cats) cats.hidden = !(personalTab && state.tab === 'watch' && unlocked);
    if (restore) restore.hidden = !(personalTab && unlocked);
    if ($('#space-now')) $('#space-now').textContent = '目前空間：' + (state.userId || 'owner');
    const input = $('#space-id');
    if (input && document.activeElement !== input) input.value = state.userId || 'owner';
  }
  function applySpace() {
    const id = sanitizeUserId($('#space-id') ? $('#space-id').value : state.userId);
    state.userId = id;
    writeStoredUserId(id);
    state.cloud = null;
    state.categories = [];
    state.catFilter = 'all';
    $('#space-now').textContent = '目前空間：' + id + '（正在載入）';
    toast('已切到空間 ' + id);
    if (!opsKey()) { paintPersonalChrome(); drawer(true); return; }
    loadCloud().catch(function () { /* 讀不到就只列本機自選 */ }).finally(function () { drawer(true); });
  }
  function paintCatChips() {
    const box = $('#cat-chips');
    if (!box) return;
    clear(box);
    const notes = [...(state.cloud ? state.cloud.values() : [])];
    const uncat = notes.filter(n => !String(n.custom_group || '')).length;
    const chips = [{id: 'all', label: '全部', n: notes.length}, {id: 'none', label: '未分類', n: uncat}];
    for (const c of state.categories) chips.push({id: c.name, label: c.name, n: Number(c.stock_count) || 0, custom: true});
    for (const chip of chips) {
      const b = el('button', state.catFilter === chip.id ? 'active' : '', chip.label + '（' + chip.n + '）');
      b.type = 'button';
      b.onclick = () => { state.catFilter = chip.id; drawer(true); };
      box.appendChild(b);
      if (chip.custom && state.catFilter === chip.id) {
        const rename = el('button', '', '改名');
        rename.type = 'button';
        rename.onclick = () => renameCategory(chip.id);
        const del = el('button', '', '刪除分類');
        del.type = 'button';
        del.onclick = () => deleteCategory(chip.id);
        box.append(rename, del);
      }
    }
  }
  async function addCategory(name) {
    const cleaned = String(name || '').trim();
    if (!cleaned) { $('#cat-hint').textContent = '分類名稱不能空白'; return; }
    try {
      await personal('POST', 'categories', {name: cleaned});
      $('#cat-hint').textContent = '已新增分類';
      $('#cat-name').value = '';
      await loadCategories();
      drawer(true);
    } catch (err) {
      if (err.message !== 'locked') $('#cat-hint').textContent = '新增分類失敗';
    }
  }
  async function renameCategory(oldName) {
    const next = window.prompt('把分類「' + oldName + '」改成什麼名字？對應個股標籤會一起改。', oldName);
    if (next == null) return;
    const cleaned = String(next).trim();
    if (!cleaned) { $('#cat-hint').textContent = '分類名稱不能空白'; return; }
    try {
      await personal('PUT', 'categories', {old_name: oldName, new_name: cleaned});
      if (state.catFilter === oldName) state.catFilter = cleaned;
      await loadCloud();
      drawer(true);
    } catch (err) {
      if (err.message !== 'locked') $('#cat-hint').textContent = '改名失敗';
    }
  }
  async function deleteCategory(name) {
    if (!window.confirm('刪除分類「' + name + '」只會拿掉分類標籤，不會刪除股票。確定嗎？')) return;
    try {
      await personal('DELETE', 'categories', {name});
      if (state.catFilter === name) state.catFilter = 'all';
      await loadCloud();
      drawer(true);
    } catch (err) {
      if (err.message !== 'locked') $('#cat-hint').textContent = '刪除分類失敗';
    }
  }
  function categorySelect(sid) {
    const note = (state.cloud && state.cloud.get(sid)) || {};
    const sel = el('select', 'cat-pick');
    sel.setAttribute('aria-label', sid + ' 所屬分類');
    sel.style.maxWidth = '46%';
    const blank = el('option', '', '未分類');
    blank.value = '';
    sel.appendChild(blank);
    for (const c of state.categories) {
      const o = el('option', '', c.name);
      o.value = c.name;
      sel.appendChild(o);
    }
    sel.value = String(note.custom_group || '');
    sel.onclick = e => e.stopPropagation();
    sel.onchange = async () => {
      try {
        await personal('POST', 'watchlist', Object.assign({}, note, {symbol: sid, custom_group: sel.value}));
        await loadCloud();
        drawer(true);
      } catch (err) {
        if (err.message !== 'locked') toast('分類更新失敗');
      }
    };
    return sel;
  }
  async function loadBackupList() {
    const box = $('#restore-list');
    const hint = $('#restore-hint');
    if (!box) return;
    clear(box);
    hint.textContent = '讀取伺服器備份…';
    try {
      const data = await personal('GET', 'backups');
      const items = data.backups || [];
      if (!items.length) {
        box.appendChild(el('div', 'elim', '伺服器目前沒有加密備份檔，可用本機上傳。'));
        hint.textContent = '';
        return;
      }
      for (const item of items) {
        const lab = el('label', '');
        const radio = el('input');
        radio.type = 'radio';
        radio.name = 'restore-src';
        radio.value = item.filename;
        radio.onclick = () => {
          state.restoreFileName = item.filename;
          state.restorePayload = null;
          const fi = $('#restore-file');
          if (fi) fi.value = '';
        };
        lab.append(radio, (item.filename || '') + '　' + (item.mtime || '') + '　' + Math.round((item.size || 0) / 1024) + ' KB');
        box.appendChild(lab);
      }
      hint.textContent = '請選一份伺服器備份，或改上傳本機檔。';
    } catch (err) {
      if (err.message !== 'locked') hint.textContent = '備份清單讀不到';
    }
  }
  async function readRestoreFile(file) {
    const hint = $('#restore-hint');
    if (!file) { state.restorePayload = null; return; }
    try {
      const buf = await file.arrayBuffer();
      state.restorePayload = bytesToB64(buf);
      state.restoreFileName = '';
      document.querySelectorAll('input[name="restore-src"]').forEach(r => { r.checked = false; });
      hint.textContent = '已讀本機檔 ' + file.name + '（' + Math.round(file.size / 1024) + ' KB）';
    } catch {
      state.restorePayload = null;
      hint.textContent = '本機檔讀取失敗';
    }
  }
  async function startRestore() {
    const hint = $('#restore-hint');
    const passInput = $('#restore-pass');
    const passphrase = passInput ? passInput.value : '';
    const filename = state.restorePayload ? '' : state.restoreFileName;
    if (!state.restorePayload && !filename) {
      hint.textContent = '請先選伺服器備份或上傳本機檔';
      return;
    }
    const uid = state.userId || 'owner';
    if (!window.confirm('即將覆蓋目前空間「' + uid + '」的個人持股、自選與分類。台股行情資料不會被改動。確定還原？')) return;
    const body = assembleRestoreBody({
      confirm: true,
      passphrase,
      payload_b64: state.restorePayload || '',
      filename
    });
    hint.textContent = '還原中…';
    try {
      const data = await personal('POST', 'restore', body);
      if (passInput) passInput.value = '';
      const restored = data.restored || {};
      const parts = Object.keys(restored).map(k => k + ' ' + restored[k] + ' 筆');
      hint.textContent = '還原完成：' + (parts.join('、') || '沒有寫入列');
      toast(hint.textContent);
      await loadCloud();
      drawer(true);
    } catch (err) {
      if (err.message === 'locked') return;
      hint.textContent = restoreErrorText(err.status, err.payload);
    }
  }
  function watchRows() {
    const local = watched().map(symbol => ({symbol, name: state.nameMap[symbol] || ''}));
    const cloud = [...(state.cloud ? state.cloud.values() : [])]
      .sort((a, b) => (b.star_level === 'holding') - (a.star_level === 'holding'))
      .map(n => ({symbol: String(n.symbol), name: n.name || state.nameMap[n.symbol] || ''}));
    return cloud.concat(local.filter(r => !cloud.some(c => c.symbol === r.symbol)));
  }

  const money = n => n == null ? '—' : Math.round(n).toLocaleString('zh-TW');
  const pctText = n => n == null || !Number.isFinite(n) ? '—' : (n > 0 ? '+' : '') + n.toFixed(1) + '%';
  async function renderCockpit(seq) {
    const list = clear($('#drawer-list')), info = $('#drawer-info');
    if (!opsKey()) {
      info.textContent = '持股作戰室未解鎖';
      list.appendChild(el('div', 'elim', '請先在上方輸入操作密鑰解鎖，才能檢視與管理個人持股與雲端自選。'));
      return;
    }
    info.textContent = '讀取持股…';
    let data;
    try {
      data = await personal('GET', 'holdings');
      if (!state.cloud) await loadCloud();
    } catch (err) {
      if (seq !== state.drawerSeq) return;
      if (err.message === 'locked') return renderCockpit(seq);
      info.textContent = '持股暫時無法讀取';
      return;
    }
    if (seq !== state.drawerSeq) return;
    paintCockpit(data);
    refreshHoldings(seq, data.active || []);
  }
  async function refreshHoldings(seq, rows) {
    const ids = [...new Set(rows.map(h => h.symbol))].slice(0, 40);
    if (!ids.length) return;
    try {
      const resp = await fetch('/api/v2/watchlist-quotes?symbols=' + encodeURIComponent(ids.join(',')), {cache:'no-store'});
      const data = await resp.json();
      if (seq !== state.drawerSeq) return;
      for (const q of data.quotes || []) {
        rememberName(q.symbol, q.name);
        for (const h of rows) {
          if (h.symbol !== q.symbol) continue;
          paintHolding(document.querySelector('.hold-card[data-id="' + Number(h.id) + '"]'), h, q, !!data.skip_polling);
        }
      }
      if (data.skip_polling) return;
    } catch { /* 行情失敗時保留收盤價估算 */ }
    if (seq === state.drawerSeq) state.drawerTimer = setTimeout(() => refreshHoldings(seq, rows), 12000);
  }
  function paintHolding(card, h, q, shut) {
    if (!card) return;
    const live = q && q.price != null && Number(q.price) > 0;
    const price = live ? Number(q.price) : h.last_price;
    const cost = Number(h.avg_cost), defense = h.defense_px == null ? null : Number(h.defense_px);
    card.querySelector('.hold-name').textContent = stockLabel(h.symbol, q?.name);
    const industry = q?.industry_short || q?.industry_name || h.chain || '';
    const chip = card.querySelector('.ind-chip');
    chip.textContent = industry;
    chip.hidden = !industry;
    const ret = price != null && cost > 0 ? (price / cost - 1) * 100 : null;
    const pnl = price != null && cost > 0 ? (price - cost) * Number(h.shares) : null;
    const px = card.querySelector('.hold-px');
    clear(px).append((live && !shut ? '現價 ' : '收盤價 ') + (price ?? '—') + '　報酬 ',
      el('b', safeToken(tone(ret), TONES, 'flat'), pctText(ret) + (pnl == null ? '' : '（' + (pnl > 0 ? '+' : '') + money(pnl) + ' 元）')));
    const guard = card.querySelector('.hold-guard');
    const gap = defense > 0 && price != null ? (price - defense) / defense * 100 : null;
    const broken = gap != null && gap < 0;
    card.classList.toggle('breach', broken);
    guard.textContent = !(defense > 0) ? '未設防守價'
      : '防守價 ' + defense + (gap == null ? '' : broken ? '　已跌破 ' + Math.abs(gap).toFixed(1) + '%' : '　距防守 ' + pctText(gap));
  }
  function holdingCard(h) {
    const card = el('div', 'hold-card');
    card.dataset.id = h.id;
    const head = el('div', 'hold-head');
    const chip = el('span', 'ind-chip', h.chain || '');
    chip.hidden = !h.chain;
    head.append(el('span', 'row-star holding', '★'), el('b', 'hold-name', stockLabel(h.symbol)), chip);
    card.append(head, el('div', 'hold-px'), el('div', 'hold-meta', '成本 ' + h.avg_cost + '　股數 ' +
      money(h.shares) + (h.entry_date ? '　進場 ' + h.entry_date : '')), el('div', 'hold-guard'));
    if (h.note) card.appendChild(el('div', 'hold-note', h.note));
    const actions = el('div', 'hold-actions');
    const slot = el('div');
    const act = (label, fn) => {
      const b = el('button', '', label);
      b.type = 'button';
      b.onclick = fn;
      actions.appendChild(b);
    };
    act('看圖', () => selectRow({symbol: h.symbol}));
    act('修改', () => clear(slot).appendChild(personalForm([
      ['avg_cost', '成本價', h.avg_cost], ['shares', '股數', h.shares], ['note', '備註', h.note || '']
    ], '儲存', v => personal('POST', 'holdings', {id: h.id, avg_cost: v.avg_cost, shares: v.shares, note: v.note}))));
    act('出清', () => clear(slot).appendChild(personalForm([['closed_price', '出清價', '']], '確認出清',
      v => personal('POST', 'holdings', {id: h.id, status: 'closed', closed_price: v.closed_price}))));
    act('刪除', async () => {
      if (!window.confirm('刪除 ' + h.symbol + ' 這筆持股紀錄？刪除後無法復原。')) return;
      try {
        await personal('DELETE', 'holdings/' + Number(h.id));
        drawer(true);
      } catch (err) { if (err.message !== 'locked') toast('刪除失敗，請稍後再試'); }
    });
    card.append(actions, slot);
    paintHolding(card, h, null, true);
    return card;
  }
  function personalForm(fields, submitText, send) {
    const form = el('form', 'hold-form');
    for (const [name, label, value] of fields) {
      const wrap = el('label', '', label);
      const input = el('input');
      input.name = name;
      input.value = value ?? '';
      if (!['note', 'symbol'].includes(name)) { input.type = 'number'; input.step = 'any'; input.min = '0'; input.inputMode = 'decimal'; }
      if (!['note', 'defense_px', 'invalidation_px'].includes(name)) input.required = true;
      wrap.appendChild(input);
      form.appendChild(wrap);
    }
    const ok = el('button', '', submitText);
    ok.type = 'submit';
    form.appendChild(ok);
    form.onsubmit = async e => {
      e.preventDefault();
      const values = {};
      for (const [name] of fields) {
        const raw = form.elements[name].value.trim();
        values[name] = ['note', 'symbol'].includes(name) ? raw : raw === '' ? null : Number(raw);
      }
      ok.disabled = true;
      try {
        await send(values);
        toast('已儲存');
        drawer(true);
      } catch (err) {
        ok.disabled = false;
        if (err.message !== 'locked') toast('儲存失敗，請檢查代號、成本與股數');
      }
    };
    return form;
  }
  function paintCockpit(data) {
    const list = clear($('#drawer-list')), info = $('#drawer-info');
    const active = data.active || [], closed = data.closed || [];
    info.textContent = '空間 ' + (state.userId || 'owner') + ' · 持股 ' + active.length + ' 筆 · 只供持股紀錄與風控檢核，非買賣訊號';
    const sum = el('div', 'hold-sum');
    sum.append(el('span', '', '投入 ' + money(data.total_invested) + ' 元'),
      el('span', '', '市值 ' + money(data.total_market_value) + ' 元'),
      el('span', '', '未實現 ' + money(data.total_unrealized_pnl) + ' 元（最近收盤估算）'));
    list.appendChild(sum);
    const alert = data.concentration?.alert;
    if (alert) list.appendChild(el('div', 'hold-warn', '產業集中提醒：' + alert.chain + ' 佔 ' + Number(alert.pct).toFixed(1) + '%'));
    if (!active.length) list.appendChild(el('div', 'elim', '目前沒有進行中的持股'));
    for (const h of active) list.appendChild(holdingCard(h));
    const add = el('details', 'hold-add');
    add.appendChild(el('summary', '', '新增持股'));
    add.appendChild(personalForm([['symbol', '代號', ''], ['avg_cost', '成本價', ''], ['shares', '股數', ''],
      ['defense_px', '防守價（選填）', ''], ['invalidation_px', '失效價（選填）', ''], ['note', '備註', '']],
      '新增', v => personal('POST', 'holdings', v)));
    list.appendChild(add);
    if (closed.length) {
      const box = el('details', 'hold-add');
      box.appendChild(el('summary', '', '已出清 ' + closed.length + ' 筆'));
      for (const h of closed) box.appendChild(el('div', 'hold-meta', stockLabel(h.symbol) + '　成本 ' + h.avg_cost +
        '　出清 ' + (h.closed_price ?? '—') + '　股數 ' + money(h.shares)));
      list.appendChild(box);
    }
  }

  var rafId = 0;
  function scheduleCharts() {
    cancelAnimationFrame(rafId);
    rafId = requestAnimationFrame(function () {
      rafId = requestAnimationFrame(renderCharts);
    });
  }

  function riverNum(v) {
    if (v == null || v === '' || Number(v) !== Number(v)) return '—';
    return String(Math.round(Number(v) * 100) / 100);
  }

  function settleMissingValuation(sid) {
    // 主圖還在讀就繼續等；主圖已回來卻沒有日期，就收掉載入遮罩。
    if (!state.data) return;
    state.valuation = { ok: false, symbol: sid };
    renderRiver();
  }

  function loadValuation(sid, seq) {
    if (typeof isIndexSid === 'function' && isIndexSid(sid)) {
      state.valuation = { ok: false, symbol: sid, skip_reason: 'index' };
      if (state.page === 'river') renderRiver();
      return;
    }
    if (state.page !== 'river') return;
    var day = state.data && (state.data.as_of_date || state.data.as_of);
    var asOf = day ? String(day).replace(/\D/g, '').slice(0, 8) : '';
    if (!asOf) return settleMissingValuation(sid);
    var url = '/api/v2/valuation?symbol=' + encodeURIComponent(sid) + '&as_of=' + encodeURIComponent(asOf);
    var key = String(sid) + '|' + asOf;
    if (valCache.has(key)) {
      if (seq !== state.seq) return;
      state.valuation = valCache.get(key);
      renderRiver();
      return;
    }
    var flying = valInflight.get(key);
    if (flying && flying.signal.aborted) valInflight.delete(key);
    if (valInflight.has(key)) return;
    state.valAbort?.abort();
    var ctrl = state.valAbort = new AbortController();
    valInflight.set(key, ctrl);
    var release = function () { if (valInflight.get(key) === ctrl) valInflight.delete(key); };
    state.valuation = null;
    renderRiver();
    fetchWithBusyRetry(url, { cache: 'no-store', signal: ctrl.signal }, false)
      .then(function (r) {
        if (!r.ok) return { ok: false };
        return r.json().then(function (j) { return { ok: true, body: j }; });
      })
      .then(function (res) {
        release();
        if (seq !== state.seq) return;
        state.valuation = (res && res.ok && res.body && res.body.ok !== false) ? res.body : { ok: false, symbol: sid };
        if (state.valuation && state.valuation.ok !== false) valCache.set(key, state.valuation);
        if (state.page === 'river') renderRiver();
      })
      .catch(function (err) {
        release();
        if (err && err.name === 'AbortError') return;
        if (seq !== state.seq) return;
        state.valuation = { ok: false, symbol: sid };
        if (state.page === 'river') renderRiver();
      });
  }

  const OFFICIAL_SOURCE_ZH = new Map([['twse_bwibbu', '證交所官方（BWIBBU）'], ['tpex_pe', '櫃買中心官方（本益比日表）']]);
  const HEAT_TAB_ZH = { buildup: '蓄勢第 0 天', ignite: '啟動擴散', safe_haven: '紅燈避風港', rotate_out: '輪出防洗碗' };

  function currentChainName() {
    return (state.data && state.data.industry_context && (state.data.industry_context.sector_canonical || state.data.industry_context.chain))
      || (state.valuation && state.valuation.industry_chain)
      || '';
  }

  function hasSectorChain() {
    var meta = state.data && state.data.payload && state.data.payload.meta;
    var header = state.data && state.data.presentation && state.data.presentation.header;
    if ((meta && (meta.is_etf || meta.is_index)) || (header && header.is_index)) return false;
    return !!currentChainName();
  }

  function closeSectorMembers() {
    var panel = $('#sector-panel');
    state.sectorSeq += 1;
    if (panel) panel.hidden = true;
  }

  function onChainCapsule() {
    if (!hasSectorChain()) {
      toast('此商品無單一產業鏈名單');
      return;
    }
    openSectorMembers();
  }

  function openSectorMembers(pickedChain) {
    var picked = typeof pickedChain === 'string' ? pickedChain : '';
    if (!picked && !hasSectorChain()) {
      toast('此商品無單一產業鏈名單');
      return;
    }
    var panel = $('#sector-panel');
    var list = $('#sector-list');
    var metaEl = $('#sector-meta');
    if (!panel || !list) return;
    panel.hidden = false;
    clear(list);
    if (metaEl) metaEl.textContent = '讀取中';
    var sid = state.symbol;
    var chain = picked || (state.data.industry_context || {}).sector_canonical || currentChainName();
    var url = picked ? '/api/v2/sector-members?chain=' + encodeURIComponent(picked)
      : '/api/v2/sector-members?symbol=' + encodeURIComponent(sid) + (chain ? '&chain=' + encodeURIComponent(chain) : '');
    var seq = ++state.sectorSeq;
    $('#sector-title').textContent = chain ? chain + ' 全名單' : '同族群全名單';
    $('#sector-to-heat').hidden = state.page === 'heat';
    $('#sector-close').focus({preventScroll: true});
    fetch(url, { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (seq !== state.sectorSeq) return;
        clear(list);
        if (!d || d.ok === false) {
          if (metaEl) metaEl.textContent = '名單暫時無法顯示';
          return;
        }
        var tabZh = HEAT_TAB_ZH[d.heatmap_tab] || (d.heatmap_tab ? String(d.heatmap_tab) : '未入四態榜');
        if (metaEl) {
          metaEl.textContent = (d.sector_canonical || chain || '') + '　熱度 ' + tabZh + '　'
            + (d.member_count || (d.members || []).length) + ' 檔';
        }
        (d.members || []).forEach(function (m) {
          var b = el('button', 'sector-row');
          b.type = 'button';
          b.appendChild(el('span', '', m.symbol || ''));
          b.appendChild(el('span', '', m.name || ''));
          var chg = m.chg_pct;
          var chgTxt = (chg == null || Number(chg) !== Number(chg)) ? '—' : ((Number(chg) > 0 ? '+' : '') + (Math.round(Number(chg) * 10) / 10) + '%');
          var turn = Number(m.turnover);
          var turnTxt = !(Number.isFinite(turn) && turn > 0) ? '' : turn >= 5e6 ? (Math.round(turn / 1e8 * 10) / 10 + '億')
            : turn >= 1e4 ? (Math.round(turn / 1e4) + '萬') : '未滿1萬';
          var noQuote = riverNum(m.close) === '—' && chgTxt === '—';
          var quote = el('span', 'num', noQuote ? '暫無報價' : riverNum(m.close) + '　');
          if (!noQuote) quote.appendChild(el('span', safeToken(tone(Number(chg)), TONES, 'flat'), chgTxt));
          b.appendChild(quote);
          var mark = el('span', m.is_disposition ? 'disp' : '', (turnTxt || '') + (m.is_disposition ? '　處置' : ''));
          b.appendChild(mark);
          b.addEventListener('click', function () {
            closeSectorMembers();
            choose(m.symbol);
          });
          list.appendChild(b);
        });
      })
      .catch(function () {
        if (seq !== state.sectorSeq) return;
        if (metaEl) metaEl.textContent = '名單暫時無法顯示';
      });
  }

  function drawRiverCanvas(canvas, series, lastPx) {
    if (!canvas || typeof canvas.getContext !== 'function') return false;
    var ctx = canvas.getContext('2d');
    if (!ctx) return false;
    var wrap = canvas.parentNode;
    var w = Math.max(280, (wrap && wrap.clientWidth) || canvas.clientWidth || 320);
    var h = Math.max(160, Math.min(280, Math.round(w * 0.38)));
    var dpr = (typeof window !== 'undefined' && window.devicePixelRatio) || 1;
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    canvas.style.width = w + 'px';
    canvas.style.height = h + 'px';
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    var padL = 44, padR = 12, padT = 12, padB = 22;
    var innerW = w - padL - padR, innerH = h - padT - padB;
    var ys = [];
    series.forEach(function (row) {
      ['px', 'close', 'undervalue_px', 'fair_px', 'elevated_px'].forEach(function (k) {
        var n = Number(row[k]);
        if (n === n && n > 0) ys.push(n);
      });
    });
    if (lastPx && Number(lastPx) === Number(lastPx)) ys.push(Number(lastPx));
    var lo = Math.min.apply(null, ys), hi = Math.max.apply(null, ys);
    if (!(hi > lo)) { hi = lo + 1; }
    var yOf = function (v) { return padT + innerH * (1 - ((Number(v) - lo) / (hi - lo))); };
    var xOf = function (i) { return padL + innerW * (series.length === 1 ? 0.5 : i / (series.length - 1)); };
    function fillBand(lowKey, highKey, color) {
      ctx.beginPath();
      series.forEach(function (row, i) {
        var y = Number(row[highKey]);
        if (!(y === y && y > 0)) y = Number(row.px);
        var x = xOf(i);
        if (i === 0) ctx.moveTo(x, yOf(y)); else ctx.lineTo(x, yOf(y));
      });
      for (var j = series.length - 1; j >= 0; j--) {
        var y2 = Number(series[j][lowKey]);
        if (!(y2 === y2 && y2 > 0)) y2 = Number(series[j].px);
        ctx.lineTo(xOf(j), yOf(y2));
      }
      ctx.closePath();
      ctx.fillStyle = color;
      ctx.fill();
    }
    fillBand('fair_px', 'elevated_px', 'rgba(244,67,54,0.22)');
    fillBand('undervalue_px', 'fair_px', 'rgba(76,175,80,0.22)');
    ctx.beginPath();
    series.forEach(function (row, i) {
      var px = Number(row.px != null ? row.px : row.close);
      var x = xOf(i), y = yOf(px);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = '#e8eef7';
    ctx.lineWidth = 1.6;
    ctx.stroke();
    var last = series[series.length - 1];
    var lastY = yOf(Number(last.px != null ? last.px : last.close));
    ctx.fillStyle = '#00e5ff';
    ctx.beginPath();
    ctx.arc(xOf(series.length - 1), lastY, 3.2, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = '#9aa4b2';
    ctx.font = '11px sans-serif';
    ctx.fillText(riverNum(lo), 4, yOf(lo) + 4);
    ctx.fillText(riverNum(hi), 4, yOf(hi) + 4);
    ctx.fillText(String(series[0].d || '').slice(0, 8), padL, h - 6);
    ctx.fillText(String(last.d || '').slice(0, 8), w - padR - 56, h - 6);
    ctx.fillStyle = '#e8eef7';
    ctx.fillText('最新 ' + riverNum(last.px != null ? last.px : last.close), w - 92, Math.max(14, lastY - 8));
    return true;
  }

  function renderRiver() {
    var alerts = $('#river-alerts');
    var tracks = $('#river-tracks');
    var official = $('#river-official');
    var empty = $('#river-empty');
    var detail = $('#river-detail-body');
    var anchor = $('#river-anchor');
    var canvas = $('#river-canvas');
    var legend = $('#river-legend');
    if (!alerts || !tracks || !official || !empty || !detail) return;
    clear(alerts); clear(tracks); clear(official); clear(detail);
    if (legend) { clear(legend); legend.textContent = ''; }
    if (anchor) { anchor.hidden = true; anchor.textContent = ''; }
    empty.hidden = true;
    empty.textContent = '';
    const h = state.data?.presentation?.header;
    $('#river-base').textContent = h ? '　' + (h.name || '') + '｜基準日 ' + monthDay(h.as_of_date) + ' 收盤 ' + h.price_text : '';
    var skel = $('#river-skel');
    var bands = $('#river-bands');
    if (bands) clear(bands);
    var d = state.valuation;
    var etfOnly = !!(d && d.ok !== false && d.is_etf === true);
    var settled = !!d;
    ['#river-alerts', '#river-tracks', '#river-official', '#river-detail'].forEach(function (sel) {
      $(sel).hidden = !settled || etfOnly || d.ok === false;
    });
    $('#river-canvas-wrap').hidden = etfOnly;
    if (bands) bands.hidden = !settled || d.ok === false;
    if (!d) {
      empty.hidden = false;
      empty.textContent = '估值讀取中';
      if (skel) skel.hidden = false;
      if (canvas) canvas.style.opacity = '0.15';
      return;
    }
    if (skel) skel.hidden = true;
    if (canvas) canvas.style.opacity = '1';
    if (d.ok === false) {
      empty.hidden = false;
      empty.textContent = d.skip_reason === 'index' ? '指數無個股估值河流序列' : '估值資料暫時無法顯示';
      return;
    }
    if (etfOnly) {
      if (bands) {
        var notice = el('div', 'etf-notice');
        notice.appendChild(el('strong', '', 'ETF 不適用 PE/PS'));
        notice.appendChild(el('div', '', d.etf_notice || 'ETF 為一籃子成分股組合，不適用個股本益比與同業估值對照'));
        bands.appendChild(notice);
      }
      return;
    }
    if (d.non_op_inflation_flag) {
      alerts.appendChild(el('span', 'river-alert ' + safeToken('caution', BADGE_LEVELS, 'neutral'), '業外灌水'));
    }
    if (d.rev_drop_flag) {
      alerts.appendChild(el('span', 'river-alert ' + safeToken('stop', BADGE_LEVELS, 'neutral'), '營收驟降'));
    }
    if (d.pe_anomaly) {
      alerts.appendChild(el('span', 'river-alert ' + safeToken('caution', BADGE_LEVELS, 'neutral'), '本益比異常已隱藏'));
    }
    if (d.in_undervalue_picks) {
      alerts.appendChild(el('span', 'river-alert ' + safeToken('info', BADGE_LEVELS, 'neutral'), '低估名單有列'));
    }
    var peCard = el('div', 'river-card');
    peCard.appendChild(el('h3', '', 'PE（本益比）'));
    var psCard = el('div', 'river-card');
    psCard.appendChild(el('h3', '', 'PS（股價營收比）'));
    var pbCard = el('div', 'river-card');
    pbCard.appendChild(el('h3', '', 'PB（股價淨值比）'));
    if (d.is_etf || d.loss_making) {
      peCard.appendChild(el('div', 'river-val', '—'));
      psCard.appendChild(el('div', 'river-val', '—'));
      empty.hidden = false;
      empty.textContent = '虧損股不顯示 PE/PS';
    } else {
      peCard.appendChild(el('div', 'river-val', riverNum(d.shown_pe)));
      psCard.appendChild(el('div', 'river-val', riverNum(d.shown_ps)));
      peCard.appendChild(el('div', 'river-meta', d.pe_role === 'hidden' ? 'PE 隱藏・' + (d.lead || '') : (d.lead || '')));
      psCard.appendChild(el('div', 'river-meta', d.ps_role === 'primary' ? 'PS 主導' : 'PS 參考'));
    }
    var ov = d.official_valuation || {};
    var pbVal = d.shown_pb != null ? d.shown_pb : ov.pb;
    pbCard.appendChild(el('div', 'river-val', riverNum(pbVal)));
    pbCard.appendChild(el('div', 'river-meta', '官方股價淨值比，不是股價營收比'));
    tracks.appendChild(peCard);
    tracks.appendChild(psCard);
    tracks.appendChild(pbCard);
    official.appendChild(el('h3', '', '官方對照'));
    var table = el('table');
    var head = el('tr');
    head.appendChild(el('th', '', '來源'));
    head.appendChild(el('th', '', 'PE（本益比）'));
    head.appendChild(el('th', '', 'PB（股價淨值比）'));
    head.appendChild(el('th', '', '殖利率％'));
    table.appendChild(head);
    var ours = el('tr');
    ours.appendChild(el('td', '', '雙軌估值'));
    ours.appendChild(el('td', '', d.is_etf || d.loss_making ? '—' : riverNum(d.shown_pe)));
    ours.appendChild(el('td', '', riverNum(pbVal)));
    ours.appendChild(el('td', '', '—'));
    table.appendChild(ours);
    var off = el('tr');
    off.appendChild(el('td', '', OFFICIAL_SOURCE_ZH.get(String(ov.source)) || '官方日表'));
    off.appendChild(el('td', '', riverNum(ov.pe)));
    off.appendChild(el('td', '', riverNum(ov.pb)));
    off.appendChild(el('td', '', riverNum(ov.dividend_yield)));
    table.appendChild(off);
    official.appendChild(table);
    if (d.ttm_rev_per_share != null) {
      official.appendChild(el('p', 'river-meta', '每股營收（非每股淨值） ' + riverNum(d.ttm_rev_per_share)));
    }
    if (d.book_value_per_share != null) {
      official.appendChild(el('p', 'river-meta', '每股淨值 ' + riverNum(d.book_value_per_share) + '（由官方 PB 反推）'));
    }
    var series = (d.river || []).filter(function (row) {
      return row && (Number(row.px) > 0 || Number(row.close) > 0);
    });
    if (series.length >= 2 && canvas) {
      drawRiverCanvas(canvas, series, d.price);
      if (legend) {
        legend.appendChild(el('span', '', '綠帶低估　紅帶偏高　折線收盤'));
        var last = series[series.length - 1];
        if (last && last.unit) legend.appendChild(el('span', '', '單位 ' + (last.unit === 'ps' ? 'PS（股價營收比）' : 'PE（本益比）')));
      }
    } else {
      empty.hidden = false;
      empty.textContent = d.skip_reason === 'index' ? '指數無個股估值河流序列' : '河流序列不足（新上市或資料不足），無法畫估值帶';
      if (legend) legend.appendChild(el('span', '', '無足夠河流序列'));
    }
    (d.valuation_notes || []).forEach(function (n) {
      if (!n || !n.text) return;
      if (n.kind === 'foundry_pe_ceiling' && anchor) {
        anchor.hidden = false;
        anchor.textContent = n.text;
        return;
      }
      detail.appendChild(el('p', 'river-meta', n.text));
    });
    if (d.industry_chain || d.industry) {
      detail.appendChild(el('p', 'river-meta', '產業鏈 ' + (d.industry_chain || '—') + '　產業 ' + (d.industry || '—')));
    }
    if (d.note) detail.appendChild(el('p', 'river-meta', d.note));
    if (d.as_of) detail.appendChild(el('p', 'river-meta', '資料日 ' + String(d.as_of)));
    if (d.basis_note) detail.appendChild(el('p', 'river-meta', d.basis_note));
    if (bands) {
      if (d.band_cheap_px != null || d.band_fair_px != null || d.band_expensive_px != null) {
        if (d.band_label_zh) {
          var nowRow = el('div', 'band-row');
          nowRow.appendChild(el('span', 'band-pill band-now', '目前位階：' + d.band_label_zh));
          bands.appendChild(nowRow);
        }
        var row = el('div', 'band-row');
        [['cheap', '便宜', 'cheap'], ['fair', '合理', 'fair'], ['expensive', '昂貴', 'dear']].forEach(function (b) {
          var pill = el('span', 'band-pill ' + b[2], b[1] + ' ' + riverNum(d['band_' + b[0] + '_px']));
          var mult = d['band_' + b[0] + '_mult'];
          if (mult != null && Number(mult) > 0) pill.appendChild(el('span', 'band-mult', '（' + riverNum(mult) + ' 倍）'));
          row.appendChild(pill);
        });
        bands.appendChild(row);
        if (d.comparison_basis) bands.appendChild(el('p', 'river-meta', d.comparison_basis));
      }
      var peers = d.peer_pe_list || [];
      if (peers.length) {
        bands.appendChild(el('h3', '', (d.peer_sector_name || '同族群') + ' PE 對照' + (d.peer_median_pe != null ? '　中位 ' + riverNum(d.peer_median_pe) : '')));
        var pt = el('table', 'peer-table');
        var phr = el('tr');
        ['代號', '名稱', 'PE', 'PB', '收盤'].forEach(function (h) { phr.appendChild(el('th', '', h)); });
        pt.appendChild(phr);
        peers.forEach(function (rowp) {
          var trp = el('tr', rowp.is_self ? 'is-self' : '');
          trp.appendChild(el('td', '', rowp.symbol || ''));
          trp.appendChild(el('td', '', rowp.name || ''));
          trp.appendChild(el('td', '', riverNum(rowp.pe)));
          trp.appendChild(el('td', '', riverNum(rowp.pb)));
          trp.appendChild(el('td', '', riverNum(rowp.close != null ? rowp.close : rowp.px)));
          pt.appendChild(trp);
        });
        bands.appendChild(pt);
      }
      bands.hidden = !bands.firstChild;
    }
  }

  function renderGuides() {
    var box = $('#guide-box');
    if (!box) return;
    clear(box);
    var payload = (state.data && state.data.payload) || {};
    var pg = payload.pattern_guide;
    var wg = payload.wave_guide;
    var fib = payload.fib || {};
    var origins = payload.level_origins || {};
    var originRows = [['confirm', '確認'], ['defense', '防守'], ['invalidation', '失效'], ['target', '目標']]
      .filter(function (o) { return origins[o[0]]; });
    var has = !!(pg || wg || fib.fib_guide || originRows.length || payload.level_diff_note);
    box.hidden = !has;
    if (!has) return;
    var det = el('details', 'guide-fold');
    det.open = !!state.guideOpen;
    var brief = [pg && (pg.title || '型態'), wg && (wg.title || '波浪'), fib.fib_guide && '黃金切割'].filter(Boolean).join('｜');
    var sum = el('summary', 'guide-sum', brief ? '白話解說：' + brief : '點位由來');
    sum.title = sum.textContent;
    det.appendChild(sum);
    var body = el('div', 'guide-body');
    if (pg) {
      var p = el('div', 'guide-item');
      p.appendChild(el('strong', '', pg.title || '型態'));
      p.appendChild(document.createTextNode('　' + (pg.what_it_is || '')));
      if (pg.breakout_meaning) p.appendChild(el('div', '', '過線：' + pg.breakout_meaning));
      if (pg.breakdown_meaning) p.appendChild(el('div', '', '破線：' + pg.breakdown_meaning));
      body.appendChild(p);
    }
    if (wg) {
      var w = el('div', 'guide-item');
      w.appendChild(el('strong', '', wg.title || '波浪'));
      if (wg.why_now) w.appendChild(el('div', '', wg.why_now));
      if (wg.meaning) w.appendChild(el('div', '', wg.meaning));
      body.appendChild(w);
    }
    if (fib.fib_guide) body.appendChild(el('div', 'guide-item', fib.fib_guide));
    if (originRows.length || payload.level_diff_note) {
      var o = el('div', 'guide-item guide-origins');
      o.appendChild(el('strong', '', '點位由來'));
      originRows.forEach(function (pair) {
        var line = el('div', 'origin-row', pair[1] + '：' + origins[pair[0]]);
        line.dataset.origin = pair[0];
        o.appendChild(line);
      });
      if (payload.level_diff_note) o.appendChild(el('div', 'diff-note', payload.level_diff_note));
      body.appendChild(o);
    }
    det.appendChild(body);
    det.addEventListener('toggle', function () {
      if (!det.isConnected || det.open === !!state.guideOpen) return;
      state.guideOpen = det.open;
      fitSide();
    });
    box.appendChild(det);
  }

  function chainShort(name) {
    var text = String(name || '');
    if (!text) return '';
    var parts = text.split('-');
    return parts[parts.length - 1] || text;
  }

  function fmtPct(v, scale) {
    if (v == null || v === '' || Number(v) !== Number(v)) return '—';
    var n = Number(v);
    if (scale) n *= 100;
    var sign = n > 0 ? '+' : '';
    return sign + (Math.round(n * 10) / 10) + '%';
  }

  function fmtRatio(v) {
    if (v == null || v === '' || Number(v) !== Number(v)) return '—';
    return (Math.round(Number(v) * 100) / 100) + '倍';
  }

  function usAnchorText(group, ret) {
    if (group == null || group === '') return '—';
    if (ret == null || ret === '' || Number(ret) !== Number(ret)) return String(group) + '｜暫無近3日';
    return String(group) + ' ' + fmtPct(ret, false);
  }

  function slopeDir(v) {
    if (v == null || v === '' || Number(v) !== Number(v)) return '斜率—';
    var n = Number(v);
    if (n > 0) return '斜率升';
    if (n < 0) return '斜率降';
    return '斜率平';
  }
  function heatToneSign(v) {
    if (v == null || v === '' || Number(v) !== Number(v)) return '';
    var n = Number(v);
    if (n > 0) return 'heat-tone-up';
    if (n < 0) return 'heat-tone-dn';
    return '';
  }
  function heatToneAdv(v) {
    if (v == null || v === '' || Number(v) !== Number(v)) return '';
    var n = Number(v);
    if (n >= 0.6) return 'heat-tone-up';
    if (n <= 0.4) return 'heat-tone-dn';
    return '';
  }

  function choose(sid) {
    if (!sid) return;
    if (state.dismissSearch) state.dismissSearch();
    var menu = $('#matches');
    var input = $('#search');
    if (menu) menu.hidden = true;
    if (input) {
      input.value = '';
      input.blur();
      input.setAttribute('aria-expanded', 'false');
      input.removeAttribute('aria-activedescendant');
    }
    drawer(false);
    showWaveFor(sid);
    load(sid);
    if (mobile.matches) window.scrollTo(0, 0);
  }

  function jumpBtn(cls, text, sid) {
    var b = el('button', cls, text);
    b.type = 'button';
    b.addEventListener('click', function () { choose(sid); });
    return b;
  }

  function renderIndustryCtx() {
    var sum = $('#industry-ctx-sum');
    var body = $('#industry-ctx-body');
    if (!sum || !body) return;
    clear(sum);
    clear(body);
    sum.appendChild(document.createTextNode('產業資金與同鏈對比'));
    var ic = state.data && state.data.industry_context;
    if (!ic) {
      body.appendChild(el('div', 'ind-note', '—'));
      return;
    }
    sum.appendChild(el('span', '', chainShort(ic.chain) || ic.chain || '—'));
    sum.appendChild(el('span', '', ic.rank_by_share != null ? ('第 ' + ic.rank_by_share + ' 名') : '—'));
    var streak = Number(ic.streak_days) > 0 ? ('連 ' + ic.streak_days + ' 日') : '';
    var rot = (!ic.wash_dish_warning && ic.chain_rotation_zh) ? ic.chain_rotation_zh : (ic.flow_state_zh || '');
    sum.appendChild(el('span', '', rot + (streak ? ' ' + streak : '')));
    if (ic.wash_dish_warning) {
      sum.appendChild(el('span', 'ind-wash' + (ic.leader && ic.leader.broken ? ' hot' : ''), '防洗碗警戒'));
    }
    if (ic.wash_dish_note_zh) body.appendChild(el('div', 'ind-note', ic.wash_dish_note_zh));
    (ic.secondary_tags || []).forEach(function (t) {
      if (t) body.appendChild(el('span', 'heat-badge', String(t)));
    });
    var us = ic.us_anchor;
    if (us && us.group) body.appendChild(el('div', 'ind-note', '美股照妖鏡 ' + usAnchorText(us.group, us.ret_3d)));
    if (ic.leader && ic.leader.symbol) {
      var leadTxt = '族群龍頭 ' + stockLabel(ic.leader.symbol, ic.leader.name);
      if (ic.leader.broken) leadTxt += '｜收破均線';
      body.appendChild(jumpBtn('ind-jump', leadTxt, ic.leader.symbol));
    }
    if (ic.peer_insufficient) {
      body.appendChild(el('div', 'ind-note', '同鏈不足（不跨鏈湊數）'));
    } else {
      var peers = el('div', 'ind-peers');
      (ic.peers || []).forEach(function (p) {
        if (!p || !p.symbol) return;
        peers.appendChild(jumpBtn('ind-jump', '同鏈同儕 ' + stockLabel(p.symbol, p.name), p.symbol));
      });
      if (peers.firstChild) body.appendChild(peers);
    }
  }

  function pickHeatTab(key) {
    state.heatTab = safeToken(key, HEAT_TABS, 'buildup');
    state.heatSeedPending = false;
    state.heatSeedFor = state.symbol;
    renderHeat();
  }

  function loadHeatmap() {
    var day = state.data && (state.data.as_of_date || state.data.as_of);
    var asOf = day ? String(day).replace(/\D/g, '').slice(0, 8) : '';
    var url = '/api/v2/sector-heatmap';
    if (asOf) url += '?as_of=' + encodeURIComponent(asOf);
    var hit = state.heatCache[url];
    if (hit) {
      state.heatmap = hit;
      renderHeat();
      return;
    }
    state.heatAbort?.abort();
    var ctrl = state.heatAbort = new AbortController();
    state.heatLoading = url;
    renderHeat();
    fetch(url, { cache: 'no-store', signal: ctrl.signal })
      .then(function (r) {
        if (!r.ok) return { ok: false };
        return r.json().then(function (j) { return { ok: true, body: j }; });
      })
      .then(function (res) {
        if (ctrl.signal.aborted) return;
        state.heatLoading = '';
        if (res && res.ok && res.body && res.body.ok !== false) {
          state.heatmap = res.body;
          state.heatCache[url] = res.body;
        } else {
          state.heatmap = { ok: false };
        }
        if (state.page === 'heat') renderHeat();
      })
      .catch(function (err) {
        if (err && err.name === 'AbortError') return;
        state.heatLoading = '';
        state.heatmap = { ok: false };
        if (state.page === 'heat') renderHeat();
      });
  }

  function renderHeat() {
    var meta = $('#heat-meta');
    var list = $('#heat-list');
    var empty = $('#heat-empty');
    var clusters = $('#heat-clusters');
    if (!meta || !list || !empty || !clusters) return;
    clear(meta); clear(list); clear(clusters);
    empty.hidden = true;
    empty.textContent = '';
    var d = state.heatmap;
    var paintTabs = function (active) {
      list.dataset.tabKey = active;
      document.querySelectorAll('#heat-tabs [data-heat-tab]').forEach(function (b) {
        var key = safeToken(b.getAttribute('data-heat-tab'), HEAT_TABS, '');
        var on = !!key && key === active;
        b.classList.toggle('active', on);
        b.setAttribute('aria-selected', String(on));
      });
    };
    paintTabs(state.heatTab);
    if (state.heatLoading) {
      empty.hidden = false;
      empty.textContent = '資金熱力圖讀取中';
      clusters.hidden = true;
      return;
    }
    if (!d) {
      empty.hidden = false;
      empty.textContent = '資金熱力圖讀取中';
      clusters.hidden = true;
      return;
    }
    if (d.ok === false) {
      empty.hidden = false;
      empty.textContent = '資金熱力圖暫時無法顯示';
      clusters.hidden = true;
      return;
    }
    var rowsOf = function (key) { return ((d.tabs || {})[key]) || []; };
    // 個股所屬頁籤只當一次性的初始定位，套用後立刻清掉；之後只認 state.heatTab。
    var seeded = '';
    if (state.heatSeedPending && state.data) {
      state.heatSeedPending = false;
      state.heatSeedFor = state.symbol;
      var wantTab = safeToken(state.data.heatmap_tab || (state.data.industry_context || {}).heatmap_tab, HEAT_TABS, '');
      if (wantTab && rowsOf(wantTab).length) seeded = wantTab;
    }
    if (seeded) {
      state.heatTab = seeded;
    } else if (!HEAT_TABS.has(state.heatTab)) {
      var first = safeToken(d.default_tab, HEAT_TABS, 'buildup');
      if (!rowsOf(first).length) {
        var prefer = ['ignite', 'buildup', 'rotate_out', 'safe_haven'];
        first = prefer.find(function (cand) { return rowsOf(cand).length; }) || first;
      }
      state.heatTab = first;
    }
    var tab = state.heatTab;
    var rows = rowsOf(tab);
    paintTabs(tab);
    var regimeZh = { tailwind: '順風', chop: '震盪', risk_off: '風險警戒' }[d.macro_regime] || '震盪';
    var srcZh = d.source === 'table' ? '盤後帳本' : '唯讀即時計算';
    var counts = d.counts || {};
    meta.appendChild(el('span', 'heat-chip', '基準日 ' + (d.as_of || '—')));
    meta.appendChild(el('span', 'heat-chip', '大盤 ' + regimeZh));
    meta.appendChild(el('span', 'heat-chip', '來源 ' + srcZh));
    meta.appendChild(el('span', 'heat-chip', '蓄勢 ' + (counts.buildup || 0) + '　啟動 ' + (counts.ignite || 0) + '　避風港 ' + (counts.safe_haven || 0) + '　輪出 ' + (counts.rotate_out || 0)));
    var legend = $('#heat-legend');
    if (legend) legend.textContent = '翻紅％＝上漲家數佔比　超額＝相對大盤強弱　斜率升＝資金持續流入';
    var locate = $('#heat-locate');
    var chainNow = currentChainName();
    var homeTab = chainNow ? ((d.chain_tab || {})[chainNow] || '') : '';
    if (locate) {
      clear(locate);
      if (!chainNow) {
        locate.hidden = true;
      } else {
        locate.hidden = false;
        var homeZh = HEAT_TAB_ZH[homeTab] || (homeTab ? homeTab : '本日未入四態榜');
        locate.appendChild(el('span', '', '目前查詢 ' + (state.symbol || '') + '　所屬板塊 ' + chainNow + '　所在頁籤 ' + homeZh));
        if (homeTab && homeTab !== tab) {
          var jump = el('button', 'heat-jump-tab', '切到所屬頁籤並高亮');
          jump.type = 'button';
          jump.addEventListener('click', function () { pickHeatTab(homeTab); });
          locate.appendChild(jump);
        }
        if (!homeTab || !((d.tabs || {})[homeTab] || []).length) {
          var openAll = el('button', 'heat-jump-tab', '展開該產業全名單');
          openAll.type = 'button';
          openAll.addEventListener('click', function () { openSectorMembers(); });
          locate.appendChild(openAll);
        }
      }
    }
    if (!rows.length) {
      empty.hidden = false;
      empty.textContent = HEAT_EMPTY_ZH[tab] || '今日無符合門檻之族群';
    } else {
      rows.forEach(function (row) {
        var fs = safeToken(row.flow_state, HEAT_TABS, '');
        var card = el('div', 'heat-card' + (fs ? ' fs-' + fs : ''));
        var currentChain = currentChainName();
        var isCurrent = !!(currentChain && row.chain && (currentChain === row.chain || chainShort(currentChain) === chainShort(row.chain)));
        if (isCurrent) card.classList.add('is-current');
        var title = el('h3', '');
        title.appendChild(document.createTextNode(row.chain || '—'));
        if (isCurrent) title.appendChild(el('em', 'heat-now', '目前查詢'));
        card.appendChild(title);
        card.dataset.tabKey = tab;
        var breadth = el('div', 'heat-breadth num');
        if (row.adv_count != null && row.dec_count != null) {
          var cnt = el('span', 'heat-count');
          cnt.append(el('span', 'heat-tone-up', '漲 ' + row.adv_count), ' / ', el('span', 'heat-tone-dn', '跌 ' + row.dec_count));
          breadth.appendChild(cnt);
        }
        if (row.avg_chg_pct != null && Number.isFinite(Number(row.avg_chg_pct))) {
          breadth.appendChild(el('span', 'heat-avg ' + heatToneSign(row.avg_chg_pct), '平均漲跌 ' + fmtPct(row.avg_chg_pct, false)));
        }
        if (breadth.firstChild) card.appendChild(breadth);
        var sharePct = (row.turnover_share == null || Number(row.turnover_share) !== Number(row.turnover_share))
          ? '—' : (Math.round(Number(row.turnover_share) * 1000) / 10) + '%';
        var advPct = (row.adv_ratio == null || Number(row.adv_ratio) !== Number(row.adv_ratio))
          ? '—' : (Math.round(Number(row.adv_ratio) * 1000) / 10) + '%';
        var streak = Number(row.streak_days) > 0 ? ('連 ' + row.streak_days + ' 日') : '連 — 日';
        var metrics = el('div', 'heat-metrics');
        metrics.appendChild(document.createTextNode('佔比 ' + sharePct + '　5日量比 ' + fmtRatio(row.share_ratio_5d) + '　'));
        metrics.appendChild(el('span', heatToneAdv(row.adv_ratio), '翻紅 ' + advPct));
        metrics.appendChild(document.createTextNode('　'));
        metrics.appendChild(el('span', heatToneSign(row.excess_ret), '超額 ' + fmtPct(row.excess_ret, false)));
        metrics.appendChild(document.createTextNode('　' + streak + '　'));
        metrics.appendChild(el('span', heatToneSign(row.heat_slope_3d), slopeDir(row.heat_slope_3d)));
        card.appendChild(metrics);
        var badges = el('div', 'heat-badges');
        if (row.counter_trend_ignite) badges.appendChild(el('span', 'heat-badge ignite', '逆勢點火'));
        if (row.wash_dish_warning) badges.appendChild(el('span', 'heat-badge wash' + (row.leader_broken ? ' wash-hot' : ''), '防洗碗警示'));
        if (row.us_anchor_group) badges.appendChild(el('span', 'heat-badge', '美股照妖鏡 ' + usAnchorText(row.us_anchor_group, row.us_anchor_ret_3d)));
        if (row.chain_rotation_zh) badges.appendChild(el('span', 'heat-badge rotate', row.chain_rotation_zh));
        card.appendChild(badges);
        if (row.leader_symbol) {
          card.appendChild(jumpBtn('heat-leader', '族群龍頭 ' + stockLabel(row.leader_symbol, row.leader_name), row.leader_symbol));
        }
        if (row.vanguard_symbol && row.vanguard_symbol !== row.leader_symbol) {
          card.appendChild(jumpBtn('heat-leader', '急先鋒 ' + stockLabel(row.vanguard_symbol, row.vanguard_name), row.vanguard_symbol));
        }
        if (row.chain) {
          var members = el('button', 'heat-members', '看全名單' + (Number(row.member_count) > 0 ? '（' + row.member_count + ' 檔）' : ''));
          members.type = 'button';
          card.appendChild(members);
          card.classList.add('clickable');
          card.addEventListener('click', function (ev) {
            if (ev.target.closest('.heat-leader')) return;
            openSectorMembers(String(row.chain));
          });
        }
        list.appendChild(card);
      });
    }
    var packs = d.counter_clusters || [];
    if (!packs.length) {
      clusters.hidden = true;
    } else {
      clusters.hidden = false;
      clusters.appendChild(el('span', 'heat-metrics', '跨鏈逆勢群聚'));
      packs.forEach(function (c) {
        var kind = c.kind === 'limit_up' ? '漲停' : '強勢';
        clusters.appendChild(el('span', 'heat-cap', (c.chain || '') + '｜' + kind + ' ' + (c.n || 0)));
        (c.symbols || []).forEach(function (sid) {
          if (!sid) return;
          var names = d.cluster_names || {};
          clusters.appendChild(jumpBtn('heat-cap', stockLabel(sid, names[sid] || names[String(sid).toUpperCase()]), sid));
        });
      });
    }
  }

  function showPage(page, deferUrl) {
    if (page === 'heat' && state.page !== 'heat') {
      state.heatSeedPending = true;
      state.heatSeedFor = '';
    }
    state.page = page;
    setActive('.tb-center', 'data-page', page);
    setActive('#m-pages', 'data-page', page);
    document.querySelectorAll('.page').forEach(function (s) { s.classList.toggle('active', s.id === 'page-' + page); });
    if (!deferUrl) syncUrl();
    if (page === 'wave') scheduleCharts();
    if (page === 'river') renderRiver();
    if (page === 'river') loadValuation(state.symbol, state.seq);
    if (page === 'heat') loadHeatmap();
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
    function pickRow(sid) {
      close();
      choose(sid);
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
        rememberName(r.symbol, r.name);
        b.append(el('b','',r.symbol), el('span','',r.name), el('small','',markets[r.market]));
        b.onpointerdown = e => e.preventDefault();
        b.onmousedown = e => e.preventDefault();
        b.onclick = () => pickRow(r.symbol);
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
    let searchAbortController = null;
    let blurTimer = 0;
    let shownFor = '';
    function cancelSearch() {
      clearTimeout(searchTimer);
      searchSeq += 1;
      searchAbortController?.abort();
      shownFor = '';
    }
    state.dismissSearch = () => { cancelSearch(); composing = false; matches = []; clear(menu); close(); };
    function update() {
      if (composing) return;
      cancelSearch();
      const raw = input.value;
      const q = raw.normalize('NFKC').toUpperCase().replace(/臺/g, '台').replace(/昇/g, '升').replace(/\s+/g, '').replace(/-KY$/, '');
      if (!q) return close();
      const seq = ++searchSeq;
      searchTimer = setTimeout(() => {
        const ctrl = searchAbortController = new AbortController();
        fetch('/api/v2/symbol-search?q=' + encodeURIComponent(raw), {signal:ctrl.signal})
          .then(r => { if (!r.ok) throw new Error('search'); return r.json(); })
          .then(data => { if (seq !== searchSeq) return; shownFor = raw.trim(); paint(data.items && data.items.length ? data.items : localRank(q)); })
          .catch(err => { if (err?.name === 'AbortError' || seq !== searchSeq) return; shownFor = raw.trim(); paint(localRank(q)); });
      }, 50);
    }
    // Chromium 沒有 oncomposition* 屬性，一律用 addEventListener 綁定。
    input.oncompositionstart = () => { composing = true; cancelSearch(); };
    input.oncompositionend = () => { composing = false; update(); };
    input.addEventListener('compositionstart', input.oncompositionstart);
    input.addEventListener('compositionend', input.oncompositionend);
    input.addEventListener('compositionupdate', e => {
      // 組字途中已選好的字先在本機比對，讓下拉即時出現。
      const done = String(e.data || '').replace(/[\u3100-\u312f\u02c7\u02ca\u02cb\u02d9ˊˇˋ˙].*$/, '');
      const rows = done && items.length ? localRank(done.normalize('NFKC').toUpperCase()) : [];
      if (rows.length) paint(rows);
    });
    input.oninput = e => { if (!e.isComposing) { composing = false; update(); } };
    input.onfocus = () => { clearTimeout(blurTimer); update(); };
    input.onblur = () => { composing = false; blurTimer = setTimeout(() => { if (document.activeElement !== input) close(); }, 150); };
    function resolveEnter(raw, rows) {
      const q = String(raw || '').normalize('NFKC').replace(/臺/g, '台').replace(/\s+/g, '');
      const exact = (rows || []).filter(r => (r.name || '') === q || (r.norm_name || '') === q);
      if (exact.length) return choose(exact[0].symbol);
      if ((rows || []).length === 1) return choose(rows[0].symbol);
      if ((rows || []).length > 1) return choose(rows[0].symbol);
      toast('找不到符合的股票');
    }
    function submitSearch() {
      const raw = input.value.trim();
      if (!menu.hidden && matches.length && shownFor === raw) {
        const q = raw.normalize('NFKC').replace(/臺/g, '台').replace(/\s+/g, '');
        const exact = matches.filter(r => (r.name || '') === q || (r.norm_name || '') === q);
        if (active > 0 && matches[active]) return choose(matches[active].symbol);
        if (exact.length) return choose(exact[0].symbol);
        if (matches.length === 1) return choose(matches[0].symbol);
        if (/^[0-9A-Z]{2,8}$/i.test(raw)) return choose(raw.toUpperCase());
        return choose(matches[0].symbol);
      }
      if (/^[0-9A-Z]{2,8}$/i.test(raw)) {
        choose(raw.toUpperCase());
        return;
      }
      if (!raw) return;
      cancelSearch();
      const seq = ++searchSeq;
      const ctrl = searchAbortController = new AbortController();
      fetch('/api/v2/symbol-search?q=' + encodeURIComponent(raw), {signal:ctrl.signal})
        .then(r => { if (!r.ok) throw new Error('search'); return r.json(); })
        .then(data => { if (seq !== searchSeq) return; resolveEnter(raw, data.items || []); })
        .catch(err => {
          if (err?.name === 'AbortError' || seq !== searchSeq) return;
          const q = raw.normalize('NFKC').toUpperCase().replace(/臺/g, '台').replace(/昇/g, '升').replace(/\s+/g, '').replace(/-KY$/, '');
          resolveEnter(raw, localRank(q));
        });
    }
    input.onkeydown = e => {
      if (composing || e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Escape') { e.preventDefault(); close(); }
      if (e.key === 'Enter') { e.preventDefault(); submitSearch(); }
      if (!menu.hidden && ['ArrowDown','ArrowUp'].includes(e.key)) {
        e.preventDefault();
        focusRow(active + (e.key === 'ArrowDown' ? 1 : -1));
      }
    };
    function applySymbols(data) {
      items = (data && data.items) || [];
      sounds = (data && data.meta && data.meta.sounds) || {};
      rememberNames(items);
      if (document.activeElement === input) update();
    }
    if (symbolsSession) applySymbols(symbolsSession);
    else {
      if (!symbolsInflight) {
        symbolsInflight = fetch('/api/v2/symbols').then(r => r.json()).then(data => {
          symbolsSession = data || { items: [] };
          return symbolsSession;
        }).finally(function () { symbolsInflight = null; });
      }
      symbolsInflight.then(applySymbols).catch(() => { input.placeholder = '請輸入代號'; });
    }
  }

  function bind() {
    $('#why button').onclick = () => $('#why').close();
    document.addEventListener('pointerdown', e => { if (!e.target.closest('#more')) $('#more').open = false; });
    function applyPeriod(range, bars) {
      const v = window.__tv2Layout?.daily?.visible;
      if (!range || !v || !bars?.length) return;
      cancelAnimationFrame(motion);
      let count = range === 'latest' ? Math.min(120, v.total) : v.total;
      if (+range) {
        const last = new Date(bars.at(-1).timestamp);
        last.setUTCMonth(last.getUTCMonth() - Number(range));
        const from = last.toISOString().slice(0,10).replaceAll('-', '');
        count -= Math.max(0, bars.findIndex(b => b.trade_date >= from));
      }
      setActive('#periods', 'data-range', range);
      animateView('daily', v, count, v.total, 1);
    }
    function dailyBarsForPeriod() {
      const d = state.data || {};
      return (d.bars_daily_history && d.bars_daily_history.length)
        ? d.bars_daily_history : ((d.payload && d.payload.bars_daily) || []);
    }
    $('#periods').onclick = e => {
      const range = e.target.dataset.range;
      if (!range || !state.data) return;
      const needFull = range === 'all' || !!Number(range);
      const haveHist = !!(state.data.bars_daily_history && state.data.bars_daily_history.length);
      if (needFull && !haveHist) {
        const sid = state.symbol;
        const seq = state.seq;
        $('#tb-status').textContent = '載入完整日K…';
        fetch(chartURL(sid, effectiveTF(), {include_history: true}), {cache: 'no-store'})
          .then(function (r) { return r.json().then(function (j) { return {ok: r.ok, body: j}; }); })
          .then(function (res) {
            if (seq !== state.seq || !res.ok || !res.body) return;
            if (Array.isArray(res.body.bars_daily_history) && res.body.bars_daily_history.length) {
              state.data.bars_daily_history = res.body.bars_daily_history;
            }
            if (res.body.payload && Array.isArray(res.body.payload.bars_daily)
                && res.body.payload.bars_daily.length > (state.data.payload.bars_daily || []).length) {
              state.data.payload.bars_daily = res.body.payload.bars_daily;
            }
            state.data.history_omitted = false;
            remember(state.data);
            renderCharts();
            applyPeriod(range, dailyBarsForPeriod());
            $('#tb-status').textContent = '';
          })
          .catch(function () { $('#tb-status').textContent = '完整日K暫無法載入'; });
        return;
      }
      applyPeriod(range, dailyBarsForPeriod());
    };
    $('#clear-overlay').onclick = () => {
      state.pick = null;
      $('#clear-overlay').hidden = true;
      renderCharts();
    };
    document.querySelectorAll('.tb-center .pill').forEach(function (b) {
      b.addEventListener('click', function () { showPage(b.getAttribute('data-page')); });
    });
    function chooseTf(tf) {
      state.tfUser = true;
      state.tf = tf;
      delete state.viewport[state.tf];
      // 只看日 K 時點分 K 週期，直接切到分 K 圖，避免兩個週期同時亮著。
      if (!mobile.matches && state.view === 'daily') $('#seg-view button[data-view="minute"]').click();
      if (mobile.matches && $('#panes').getAttribute('data-mobile') === 'daily') $('#pane-switch button[data-pane="minute"]').click();
      syncTfActive();
      load(state.symbol, state.pick);
    }
    document.querySelectorAll('#seg-tf button').forEach(function (b) {
      b.addEventListener('click', function () { chooseTf(b.getAttribute('data-tf')); });
    });
    document.querySelectorAll('#m-tf button').forEach(function (b) {
      b.addEventListener('click', function () { chooseTf(b.getAttribute('data-mtf')); });
    });
    mobile.addEventListener('change', syncTfActive);
    document.querySelectorAll('#seg-view button').forEach(function (b) {
      b.addEventListener('click', function () {
        state.view = b.getAttribute('data-view');
        setActive('#seg-view', 'data-view', state.view);
        $('#panes').setAttribute('data-view', state.view);
        syncTfActive();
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
    $('#hover-box').onclick = () => {
      state.hoverBox = !state.hoverBox;
      try { localStorage.setItem(hoverKey, state.hoverBox ? 'on' : 'off'); } catch { /* 只影響下次預設 */ }
      paintHoverToggle();
      scheduleCharts();
    };
    document.querySelectorAll('#seg-layers button[data-layer]').forEach(function (b) {
      b.addEventListener('click', function () {
        var k = b.getAttribute('data-layer');
        state.layers[k] = !state.layers[k];
        b.classList.toggle('active', state.layers[k]);
        paintLayerCount();
        scheduleCharts();
      });
    });
    document.querySelectorAll('#pane-switch button').forEach(b => {
      b.onclick = () => {
        $('#panes').setAttribute('data-mobile', b.dataset.pane);
        setActive('#pane-switch', 'data-pane', b.dataset.pane);
        syncTfActive();
        scheduleCharts();
      };
    });
    document.querySelectorAll('#m-pages button').forEach(b => { b.onclick = () => { showPage(b.dataset.page); window.scrollTo(0, 0); }; });
    document.querySelectorAll('.view-tabs [data-side]').forEach(b => {
      b.onclick = () => {
        state.side = b.dataset.side;
        try { localStorage.setItem(sideKey, state.side); } catch { /* 只影響下次預設視角 */ }
        renderView();
        renderAction();
        fitSide();
      };
    });
    $('#side-expand').onclick = () => { state.sideExpanded = !state.sideExpanded; fitSide(); };
    const form = $('#sizer-form');
    form.onsubmit = e => { e.preventDefault(); runSizer(); };
    form.oninput = e => { sizer.dirty[e.target.name] = true; };
    form.onchange = () => runSizer();
    $('#sizer').addEventListener('toggle', () => {
      if ($('#sizer').open) { sizerDefaults(); runSizer(); }
      fitSide();
    });
    var industryBox = $('#industry-ctx');
    if (industryBox) industryBox.addEventListener('toggle', fitSide);
    $('#risk-brief').addEventListener('toggle', fitSide);
    $('#chip-ctx').addEventListener('toggle', fitSide);
    document.querySelectorAll('#heat-tabs [data-heat-tab]').forEach(function (b) {
      b.addEventListener('click', function () { pickHeatTab(b.getAttribute('data-heat-tab')); });
    });
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('resize', fitSide);
    var search = $('#search');
    bindSearch(search);
    document.addEventListener('keydown', function (e) {
      if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing || e.keyCode === 229 || $('#why').open) return;
      if (!$('#sector-panel').hidden) {
        if (e.key === 'Escape') { e.preventDefault(); closeSectorMembers(); }
        return;
      }
      if (e.key !== 'Escape' && e.target !== search && e.target.closest?.('input,select,textarea')) return;
      if (e.key === '/' && document.activeElement !== search) { e.preventDefault(); search.focus(); search.select(); return; }
      if (document.activeElement === search && e.key !== 'Escape') return;
      if (['1','2','3'].includes(e.key)) showPage(['wave','river','heat'][Number(e.key)-1]);
      if (e.key.toLowerCase() === 'm') {
        const next = TF_CYCLE[(TF_CYCLE.indexOf(state.tf) + 1) % TF_CYCLE.length];
        $('#seg-tf button[data-tf="' + next + '"]').click();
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
    var chainBtn = $('#hdr-chain');
    if (chainBtn) chainBtn.onclick = function () { onChainCapsule(); };
    var sectorClose = $('#sector-close');
    if (sectorClose) sectorClose.onclick = closeSectorMembers;
    $('#sector-panel').addEventListener('click', function (e) {
      if (e.target === e.currentTarget) closeSectorMembers();
    });
    var sectorHeat = $('#sector-to-heat');
    if (sectorHeat) sectorHeat.onclick = function () {
      closeSectorMembers();
      showPage('heat');
    };
    $('#star').onclick = toggleStar;
    $('#book-toggle').onclick = () => toggleBook($('#book-panel').hidden);
    $('#key-form').onsubmit = e => {
      e.preventDefault();
      const input = $('#key-form').elements.opskey, key = input.value.trim();
      if (!/^[\x21-\x7E]{1,200}$/.test(key)) { $('#key-hint').textContent = '密鑰格式不對（只接受英數與半形符號）'; return; }
      try { sessionStorage.setItem(opsStore, key); }
      catch { $('#key-hint').textContent = '瀏覽器無法暫存密鑰'; return; }
      input.value = '';
      $('#key-hint').textContent = '';
      loadCloud().catch(() => {}).finally(() => drawer(true));
    };
    $('#key-lock').onclick = () => { lockPersonal('已上鎖'); drawer(true); };
    const spaceApply = $('#space-apply');
    if (spaceApply) spaceApply.onclick = applySpace;
    const spaceId = $('#space-id');
    if (spaceId) spaceId.addEventListener('keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); applySpace(); }
    });
    const catForm = $('#cat-form');
    if (catForm) catForm.onsubmit = e => {
      e.preventDefault();
      addCategory($('#cat-name') ? $('#cat-name').value : '');
    };
    const restorePanel = $('#restore-panel');
    if (restorePanel) restorePanel.addEventListener('toggle', () => {
      if (restorePanel.open) loadBackupList();
    });
    const restoreFile = $('#restore-file');
    if (restoreFile) restoreFile.onchange = () => readRestoreFile(restoreFile.files && restoreFile.files[0]);
    const restoreGo = $('#restore-go');
    if (restoreGo) restoreGo.onclick = startRestore;
    $('#btn-scanner').onclick = () => drawer($('#drawer').inert);
    $('#drawer-close').onclick = () => drawer(false);
    var exportBtn = $('#btn-export-scan');
    if (exportBtn) exportBtn.onclick = exportScannerCsv;
    document.querySelectorAll('[data-tab]').forEach(b => { b.onclick = () => { state.tab = b.dataset.tab; drawer(true); }; });
    bindPane('daily');
    bindPane('minute');
    if (window.ResizeObserver) new ResizeObserver(scheduleCharts).observe($('#panes'));
    else window.addEventListener('resize', scheduleCharts);
    window.addEventListener('popstate', onPopState);
    fitTopbar();
    if (window.ResizeObserver) {
      new ResizeObserver(fitTopbar).observe($('#topbar'));
      // 主圖上方的內容變高變矮時重算主圖高度。
      var above = new ResizeObserver(function () { if (mobile.matches) scheduleCharts(); });
      ['#idx-strip', '#action-card', '#keyline', '#fresh-bar'].forEach(function (sel) { if ($(sel)) above.observe($(sel)); });
    }
  }

  readUrl();
  state.userId = readStoredUserId();
  try { if (localStorage.getItem(sideKey) === 'holding') state.side = 'holding'; } catch { /* 用預設視角 */ }
  try { state.hoverBox = localStorage.getItem(hoverKey) !== 'off'; } catch { /* 用預設顯示 */ }
  paintHoverToggle();
  setActive('#seg-view', 'data-view', state.view);
  $('#panes').setAttribute('data-view', state.view);
  syncTfActive();
  paintLayerCount();
  bind();
  showPage(state.page);
  load(state.symbol);
  loadOverview();
  startOverviewTimer();
  if (opsKey()) loadCloud().catch(() => {});
  tickTaipeiClock();
  setInterval(tickTaipeiClock, 1000);
})();
