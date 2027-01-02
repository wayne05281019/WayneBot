/* 雙窗格 Retina Canvas。只畫後端給的價位。 */
(function () {
  'use strict';

  var C = {
    bg: '#0B0F17', bgAlt: '#131B29', grid: '#1A2333', axisText: '#CBD5E1',
    up: '#FF5C5C', down: '#2EE6B5', ma5:'#7DD3FC', ma10:'#FDBA74',
    confirm: '#38BDF8', defense: '#F59E0B', invalid: '#F43F5E',
    macro: '#F8FAFC', subA: '#38BDF8', subB: '#FB923C', pattern: '#A78BFA',
    target: '#94A3B8', price: '#E5E7EB', ma20: '#EAB308', ma60: '#C084FC', spike: '#F97316', fib: '#475569',
    volUnreliable: '#475569', frozen: '#1E293B'
  };
  var HUD_H = 28;
  var TIME_H = 18;
  var VOL_RATIO = 0.19;
  var PAD_L = 6;
  var LABEL_PAD_TOP = 26;
  var LABEL_PAD_BOT = 24;
  var MIN_DATE_GAP = 56;
  var SUB_LOD = 90;
  var SUB_H = 18;
  const SUB_TFS = ['60m', '30m', '15m'];
  const FAMILY = ' -apple-system, BlinkMacSystemFont, "PingFang TC", "Noto Sans TC", sans-serif';
  const FONT = 'bold 13px' + FAMILY;
  const FONT_SMALL = '13px' + FAMILY;
  const FILL = {invalidation:'#E11D48', defense_invalidation:'#E11D48', target:'#4C1D95'};
  const changeColor = n => n > 0 ? C.up : n < 0 ? C.down : C.axisText;
  var PRIORITY = { invalidation: 0, defense_invalidation: 0, defense: 1, confirm: 2, price: 3, target: 4 };

  function prep(canvas) {
    var host = canvas.parentElement || canvas;
    var rect = host.getBoundingClientRect();
    var dpr = Math.min(window.devicePixelRatio || 1, 3);
    var w = Math.max(1, Math.round(rect.width));
    var h = Math.max(1, Math.round(rect.height));
    canvas.style.width = '100%';
    canvas.style.height = '100%';
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    var ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    return { ctx: ctx, W: w, H: h };
  }

  function labelDupKey(rq) {
    var bar = String(rq.barKey || rq.date || rq.order || '');
    var px = Number(rq.price);
    if (!isFinite(px)) px = Number(rq.y);
    var pxs = isFinite(px) ? px.toFixed(2) : '';
    return bar + '|' + Math.round(Number(rq.x) || 0) + '|' + pxs + '|' + String(rq.text || '');
  }

  function dedupLabelRequests(requests) {
    var seen = Object.create(null);
    var out = [];
    (requests || []).forEach(function (rq) {
      var k = labelDupKey(rq);
      if (seen[k]) return;
      seen[k] = true;
      out.push(rq);
    });
    return out;
  }

  function overlap(a, b) {
    return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
  }

  function inside(r, box) {
    return r.x >= box.x0 && r.x + r.w <= box.x1 && r.y >= box.y0 && r.y + r.h <= box.y1;
  }

  function niceStep(span, target) {
    var raw = span / Math.max(1, target);
    var mag = Math.pow(10, Math.floor(Math.log10(raw)));
    var steps = [1, 2, 2.5, 5, 10];
    for (var i = 0; i < steps.length; i++) {
      if (raw <= steps[i] * mag) return steps[i] * mag;
    }
    return 10 * mag;
  }

  function fmtAxis(v, index) {
    if (index) return v.toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: 0 });
    return fmtPx(v, false);
  }

  // 分 K 來源價常帶浮點尾數（17.649999…），一律收斂到兩位再去尾零；個股 ≥100 仍有 0.5 檔位，不可取整。
  function fmtPx(v, index) {
    if (v == null) return '—';
    var n = Number(v);
    if (!isFinite(n)) return '—';
    if (index) return n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return String(Number(n.toFixed(2)));
  }

  const lots = [0,2].map(maximumFractionDigits => new Intl.NumberFormat('zh-TW', {maximumFractionDigits}));
  const volumeText = v => v == null ? '—' : lots[v >= 10 ? 0 : 1].format(v);
  function limitText(b) {
    const flags = b.event_flags || [];
    return flags.includes('locked_up') ? '漲停鎖死' : flags.includes('locked_dn') ? '跌停鎖死' : '';
  }
  function barShape(b, frozen) {
    const locked = limitText(b);
    if (locked) return locked;
    const shape = String((b && b.shape) || '');
    if (!frozen && shape.indexOf('凍結') >= 0) return '';
    return shape;
  }

  function dash(ctx, kind) {
    if (kind === 'confirm') ctx.setLineDash([]);
    else if (kind === 'defense') ctx.setLineDash([10, 5]);
    else if (kind === 'invalidation') ctx.setLineDash([8, 3, 2, 3]);
    else if (kind === 'target') ctx.setLineDash([2, 4]);
    else if (kind === 'price') ctx.setLineDash([3, 3]);
    else ctx.setLineDash([]);
  }

  /* ---------- 右軸 1D 碰撞排程：失效 > 防守 > 確認 > 現價 > 目標 ---------- */
  function scheduleAxis(ctx, items, box, axisX, axisW) {
    var placed = [];
    var dropped = 0;
    items.sort(function (a, b) { return a.prio - b.prio || a.y - b.y; });
    let room = box.y1 - box.y0;
    // 確認、防守、失效與第一個目標一定保留；空間不夠就收成單列並壓低列高。
    var lead = items.find(function (it) { return it.kind === 'target'; });
    var isKey = function (it) { return it === lead || (it.kind !== 'target' && it.kind !== 'price'); };
    var keys = items.filter(isKey);
    var need = keys.reduce(function (sum, it) { return sum + (it.sub ? 37 : 21); }, 0);
    var slim = need > room;
    var keyH = slim ? Math.max(1, Math.min(20, Math.floor(room / keys.length) - 1)) : 20;
    if (need + 21 > room) items = keys.concat(items.filter(function (it) { return !isKey(it); }));
    var skipped = [];
    items.forEach(function (it) {
      ctx.font = FONT;
      if (slim && isKey(it)) it = Object.assign({}, it, { sub: null });
      var mainW = ctx.measureText(it.text).width;
      var subW = it.sub ? ctx.measureText(it.sub).width : 0;
      var h = it.sub ? 36 : keyH;
      var w = axisW - 6;
      var textW = Math.max(mainW, subW) + 8;
      if (room < h) { dropped++; if (isKey(it)) skipped.push(it.text); return; }
      room -= h + 1;
      var best = {x:axisX + 3, y:it.y - h/2, w, h, price:it.price};
      best.text = it.text;
      best.sub = it.sub || null;
      best.textW = textW;
      best.trueY = it.y;
      best.kind = it.kind;
      best.color = it.color;
      best.color2 = it.color2 || null;
      placed.push(best);
    });
    // 先選保留項，再由上往下、由下往上各推一次；雙列膠囊高度也算入。
    placed.sort((a,b) => b.price - a.price);
    let edge = box.y0;
    for (const r of placed) {
      r.y = Math.max(edge, r.y);
      edge = r.y + r.h + 1;
    }
    edge = box.y1;
    for (let i = placed.length - 1; i >= 0; i--) {
      const r = placed[i];
      r.y = Math.min(r.y, edge - r.h);
      edge = r.y - 1;
    }
    placed.forEach(function (r) {
      var cy = r.y + r.h / 2;
      if (Math.abs(cy - r.trueY) > 1) {
        ctx.setLineDash([]);
        ctx.strokeStyle = r.color;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(axisX - 4, r.trueY);
        ctx.lineTo(axisX + 1, r.trueY);
        ctx.lineTo(r.x, cy);
        ctx.stroke();
      }
      ctx.fillStyle = FILL[r.kind] || r.color;
      ctx.fillRect(r.x, r.y, r.w, r.h);
      ctx.lineWidth = 1.5;
      if (r.color2 || r.kind === 'price') {
        ctx.strokeStyle = r.color2 || '#FFFFFF';
        ctx.strokeRect(r.x + 0.75, r.y + 0.75, r.w - 1.5, r.h - 1.5);
      }
      ctx.fillStyle = FILL[r.kind] ? '#FFFFFF' : C.bg;
      ctx.font = FONT;
      ctx.textBaseline = 'middle';
      ctx.fillText(r.text, r.x + 4, r.sub ? r.y + 10 : r.y + r.h / 2);
      if (r.sub) {
        ctx.fillText(r.sub, r.x + 4, r.y + 26);
      }
    });
    return { placed: placed, dropped: dropped, skipped: skipped };
  }

  /* ---------- 標籤分級：0 關鍵價位、1 主級浪點、2 次要修浪與輔助註記 ---------- */
  function labelName(text) {
    return String(text || '').replace(/^◀ /, '').replace(/(?:\s+[\d,]+(?:\.\d+)?)+$/, '').trim();
  }
  function labelTier(rq) {
    if (rq.tape) return 1;
    var name = labelName(rq.text);
    if (rq.group) return rq.group === 'pattern' ? 0 : 2;
    if (/頸線|[上下]軌|箱[頂底]|目標/.test(name)) return 0;
    if (rq.railEnd) return 0;
    if (rq.fixed || rq.small || rq.prio > 1) return 2;
    if (/^修/.test(name) || /^\d{2,}$/.test(name)) return 2;
    return 1;
  }
  // 同一根 K 棒上的同一個轉折只留一個標籤；斜線軌只由軌端標一次。
  function mergeMarkLabels(requests, rails, index) {
    var railKey = function (name) { var m = /[上下]軌/.exec(name); return m ? m[0] : ''; };
    var sameName = function (a, b) {
      var norm = function (s) { return s.replace(/[()\[\]]/g, '').toLowerCase(); };
      return norm(a) === norm(b) || (!!railKey(a) && railKey(a) === railKey(b));
    };
    var kept = [];
    var owned = rails.filter(function (r) {
      return requests.some(function (rq) { return rq.railEnd && railKey(labelName(rq.text)) === r; });
    });
    requests.forEach(function (rq) {
      if (rq.tape || rq.fixed || !rq.barKey) { kept.push(rq); return; }
      var name = labelName(rq.text);
      var rail = railKey(name);
      if (rail && owned.indexOf(rail) >= 0) {
        if (rq.railEnd) kept.push(rq);
        return;
      }
      if (rq.bare) {
        var twin = kept.find(function (o) {
          if (o.fixed || o.small || o.barKey !== rq.barKey) return false;
          return sameName(labelName(o.text), name) || Math.abs(o.price - rq.price) <= Math.abs(rq.price) * 0.002;
        });
        if (twin) return;
        rq.text = name + ' ' + fmtPx(rq.price, index);
      }
      kept.push(rq);
    });
    return kept;
  }
  // 關鍵標籤在原位附近找不到空位時，擴大到整個價格區搜尋，取離原點近且少壓 K 棒的位置。
  function rescueSpot(rq, w, h, box, taken, candles, pole) {
    var maxX = box.x1 - w - 1, maxY = box.y1 - h - 1;
    if (maxX < box.x0 || maxY < box.y0) return null;
    var clampX = function (v) { return Math.max(box.x0 + 1, Math.min(maxX, v)); };
    var clampY = function (v) { return Math.max(box.y0 + 1, Math.min(maxY, v)); };
    var xs = [];
    for (var dx = 0; dx <= box.x1 - box.x0; dx += Math.max(16, Math.round(w / 3))) {
      xs.push(clampX(rq.x - w / 2 + dx));
      if (dx) xs.push(clampX(rq.x - w / 2 - dx));
    }
    var best = null, bestCost = Infinity;
    var near = (candles || []).filter(function (c) { return c.x + c.w >= box.x0 && c.x <= box.x1; });
    for (var y = box.y0 + 1; y <= maxY + 5; y += 6) {
      var cy = clampY(y);
      var dy = Math.abs(cy + h / 2 - rq.y);
      if (dy >= bestCost) continue;
      var wrong = pole === 'up' ? cy + h / 2 > rq.y + 2 : pole === 'down' ? cy + h / 2 < rq.y - 2 : false;
      for (var i = 0; i < xs.length; i++) {
        var cost = dy + Math.abs(xs[i] + w / 2 - rq.x) * 0.6 + (wrong ? 40 : 0);
        if (cost >= bestCost) continue;
        var r = { x: xs[i], y: cy, w: w, h: h };
        var pad = { x: r.x - 3, y: r.y - 2, w: w + 6, h: h + 4 };
        if (taken.some(function (o) { return overlap(pad, o); })) continue;
        for (var k = 0; k < near.length && cost < bestCost; k++) {
          if (overlap(r, near[k])) cost += 6;
        }
        if (cost < bestCost) { best = r; bestCost = cost; }
      }
    }
    return best;
  }

  function labelPole(rq) {
    if (rq.pole === 'up' || rq.pole === 'down') return rq.pole;
    const k = String(rq.kind || '').toUpperCase();
    if (k === 'BOTTOM' || k === 'L' || k.indexOf('低') >= 0 || k.indexOf('底') >= 0) return 'down';
    return 'up';
  }

  function labelRank(rq, peak, valley, late) {
    var t = String(rq.text || '');
    if (t.indexOf('起點') >= 0 || t.indexOf('(0)') >= 0) return -20;
    if (rq === peak || rq === valley) return -15;
    if (late.indexOf(rq.order) >= 0) return -10;
    return rq.prio;
  }

  /* ---------- 圖內標籤：極性鎖定同側、偏移有上限、邊界同高側放 ---------- */
  function scheduleLabels(ctx, requests, box, reserved, candles, graded) {
    requests = dedupLabelRequests(requests);
    var placed = [];
    var dropped = 0;
    var MAX_GAP = 48;
    var gaps = [10, 18, 28, 38, 48];
    var spanX = (box.x1 - box.x0) || 1;
    var lateX = box.x0 + spanX * 0.78;
    var peak = null, valley = null;
    requests.forEach(function (rq) {
      var p = labelPole(rq);
      if (p === 'up' && (peak == null || rq.y < peak.y)) peak = rq;
      if (p === 'down' && (valley == null || rq.y > valley.y)) valley = rq;
    });
    var late = requests.map(function (rq) { return rq.order; }).filter(function (n) { return n != null; })
      .sort(function (a, b) { return b - a; }).slice(0, 2);
    requests.sort(function (a, b) {
      return (graded ? labelTier(a) - labelTier(b) : 0) ||
        labelRank(a, peak, valley, late) - labelRank(b, peak, valley, late) || b.order - a.order;
    });
    var skipped = [];
    requests.forEach(function (rq) {
      ctx.font = FONT;
      var w = ctx.measureText(rq.text).width + 6;
      var h = 19;
      var pole = labelPole(rq);
      var cands = [];
      gaps.forEach(function (g) {
        if (g > MAX_GAP) return;
        if (pole === 'up') {
          var yu = (rq.top ?? rq.y) - g - h;
          cands.push({ x: rq.x + 3, y: yu }, { x: rq.x - 3 - w, y: yu }, { x: rq.x - w / 2, y: yu });
        } else {
          var yd = (rq.bottom ?? rq.y) + g;
          cands.push({ x: rq.x + 3, y: yd }, { x: rq.x - 3 - w, y: yd }, { x: rq.x - w / 2, y: yd });
        }
      });
      if (rq.x >= lateX) {
        var step;
        for (step = 8; step <= 56; step += 8) {
          if (pole === 'up') cands.push({ x: rq.x - w - 8, y: (rq.top ?? rq.y) - step - h });
          else cands.push({ x: rq.x - w - 8, y: (rq.bottom ?? rq.y) + step });
        }
      }
      var ySide = Math.max(box.y0 + 2, Math.min(box.y1 - h - 2, rq.y - h / 2));
      if (pole === 'up') ySide = Math.min(ySide, rq.y - h / 2);
      else ySide = Math.max(ySide, rq.y - h / 2);
      var half = h / 2;
      var sideOk = pole === 'up' ? ySide + h <= rq.y + half + 1 : ySide >= rq.y - half - 1;
      if (sideOk) {
        cands.push({ x: rq.x + 3, y: ySide, side: true }, { x: rq.x - 3 - w, y: ySide, side: true });
      }
      if (rq.fixed) {
        cands = Array.from({length:Math.floor((box.y1-box.y0)/h)}, (_,i) =>
          ({x:rq.x, y:box.y0+i*h})).filter(function (c) {
            return pole === 'up' ? c.y + h <= rq.y + 2 : c.y >= rq.y - 2;
          }).sort((a,b)=>Math.abs(a.y-rq.y)-Math.abs(b.y-rq.y));
      }
      var hit = null;
      for (var pass = 0; pass < 2 && !hit; pass++) {
        for (var i = 0; i < cands.length; i++) {
          var r = { x: cands[i].x, y: cands[i].y, w: w, h: h, side: !!cands[i].side };
          if (!inside(r, box)) continue;
          var pad = rq.x >= lateX ? 6 : 1;
          var hits = function (p) {
            return r.x < p.x + p.w + pad && p.x < r.x + r.w + pad && r.y < p.y + p.h + pad && p.y < r.y + r.h + pad;
          };
          if (placed.some(hits)) continue;
          if (reserved.some(hits)) continue;
          if (pass === 0 && candles.some(hits)) continue;
          hit = r;
          break;
        }
      }
      if (!hit && graded && labelTier(rq) < 2) {
        hit = rescueSpot(rq, w, h, box, placed.concat(reserved), candles, pole);
        if (hit) hit.rescued = true;
        else skipped.push(rq.text);
      }
      if (!hit) { dropped += 1; rq.hidden = true; return; }
      hit.text = rq.text;
      hit.prio = rq.prio;
      hit.color = rq.color;
      hit.ax = rq.x;
      hit.ay = rq.y;
      hit.small = !!rq.small;
      hit.fixed = !!rq.fixed;
      hit.pole = pole;
      placed.push(hit);
    });
    placed.forEach(function (r) {
      if (!r.fixed) {
        var ex = r.x > r.ax ? r.x : r.x + r.w;
        var ey = r.side ? r.y + r.h / 2 : (r.pole === 'down' ? r.y : r.y + r.h);
        var same = r.pole === 'up' ? r.y <= r.ay + 1 : r.y + r.h >= r.ay - 1;
        var near = Math.abs((r.y + r.h / 2) - r.ay) <= 56;
        if (r.rescued) {
          ex = Math.max(r.x, Math.min(r.x + r.w, r.ax));
          ey = Math.max(r.y, Math.min(r.y + r.h, r.ay));
        }
        if ((same && near) || r.rescued) {
          ctx.setLineDash([]);
          ctx.strokeStyle = r.color;
          ctx.globalAlpha = 0.6;
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(r.ax, r.ay);
          ctx.lineTo(ex, ey);
          ctx.stroke();
          ctx.globalAlpha = 1;
        }
        ctx.fillStyle = r.color;
        ctx.beginPath();
        ctx.arc(r.ax, r.ay, 2.4, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.fillStyle = 'rgba(11,15,23,0.92)';
      ctx.beginPath();
      ctx.roundRect(r.x, r.y, r.w, r.h, 4);
      ctx.fill();
      ctx.lineWidth = 1;
      ctx.strokeStyle = r.color;
      ctx.stroke();
      ctx.fillStyle = '#FFFFFF';
      ctx.font = FONT;
      ctx.textBaseline = 'middle';
      ctx.fillText(r.text, r.x + 3, r.y + r.h / 2);
    });
    return { placed: placed, dropped: dropped, skipped: skipped };
  }

  /* ---------- 水平線標籤（型態邊界、黃金切割）：沿線找空位，避開已排好的浪號與釘選 ---------- */
  function scheduleLineLabels(ctx, requests, box, taken, candles) {
    var placed = [];
    var dropped = 0;
    var skipped = [];
    var h = 17, gap = 3;
    var spanW = box.x1 - box.x0;
    var hits = function (r, o) {
      return r.x < o.x + o.w + gap && o.x < r.x + r.w + gap && r.y < o.y + o.h + 2 && o.y < r.y + r.h + 2;
    };
    dedupLabelRequests(requests).slice().sort(function (a, b) { return a.prio - b.prio; }).forEach(function (rq) {
      ctx.font = FONT_SMALL;
      var w = Math.ceil(ctx.measureText(rq.text).width) + 8;
      if (w + 4 > spanW || box.y1 - box.y0 < h) {
        dropped += 1;
        if (labelTier(rq) === 0) skipped.push(rq.text);
        return;
      }
      var room = spanW - w - 4;
      var xs = [0, 0.25, 0.5, 0.75, 1].map(function (f) { return box.x0 + 2 + room * (rq.align === 'right' ? 1 - f : f); });
      var up = rq.y - h - 1, down = rq.y + 2;
      var ys = rq.below ? [down, up] : [up, down];
      for (var k = 1; k <= 3; k++) ys.push(up - k * (h + 2), down + k * (h + 2));
      var hit = null;
      // 先在貼線的兩列找不壓 K 棒的位置，找不到再照原順序。
      for (var pass = candles ? 0 : 1; pass < 2 && !hit; pass++) {
        var reach = pass === 0 ? 2 : ys.length;
        for (var i = 0; i < reach && !hit; i++) {
          for (var j = 0; j < xs.length; j++) {
            var r = { x: xs[j], y: Math.max(box.y0 + 1, Math.min(box.y1 - h - 1, ys[i])), w: w, h: h };
            if (taken.some(function (o) { return hits(r, o); }) || placed.some(function (o) { return hits(r, o); })) continue;
            if (pass === 0 && candles.some(function (o) { return overlap(r, o); })) continue;
            hit = r;
            break;
          }
        }
      }
      if (!hit && labelTier(rq) === 0) {
        hit = rescueSpot({ x: xs[0] + w / 2, y: rq.y }, w, h, box, taken.concat(placed), candles, '');
        if (!hit) skipped.push(rq.text);
      }
      if (!hit) { dropped += 1; return; }
      hit.text = rq.text;
      hit.prio = rq.prio;
      hit.pole = hit.y + h / 2 <= rq.y ? 'up' : 'down';
      hit.ay = rq.y;
      hit.group = rq.group;
      hit.color = rq.color;
      placed.push(hit);
    });
    placed.forEach(function (r) {
      var cy = r.y + r.h / 2;
      if (Math.abs(cy - r.ay) > h) {
        ctx.setLineDash([]);
        ctx.strokeStyle = r.color;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(r.x + 6, r.ay);
        ctx.lineTo(r.x + 6, r.ay < cy ? r.y : r.y + r.h);
        ctx.stroke();
      }
      ctx.fillStyle = 'rgba(11,15,23,0.85)';
      ctx.fillRect(r.x, r.y, r.w, r.h);
      ctx.fillStyle = r.color;
      ctx.font = FONT_SMALL;
      ctx.textBaseline = 'middle';
      ctx.fillText(r.text, r.x + 4, cy);
    });
    return { placed: placed, dropped: dropped, skipped: skipped };
  }

  // 均線陣列涵蓋完整歷史，日 K 可能只帶末端一段；一律以最後一根正式收盤柱對齊陣列末端。
  function alignAverages(averages, bars, settled, basis) {
    var n = Math.max(0, Math.min(bars.length, settled == null ? bars.length : settled));
    var out = {};
    ['ma5', 'ma10', 'ma20', 'ma60'].forEach(function (k) {
      var src = Array.isArray(averages[k]) ? averages[k] : [];
      var shift = src.length - n;
      out[k] = bars.map(function (b, i) {
        var v = i < n && i + shift >= 0 ? src[i + shift] : null;
        if (v == null) v = b && b.averages && b.averages[basis] ? b.averages[basis][k] : null;
        return v == null || !isFinite(Number(v)) ? null : Number(v);
      });
    });
    return out;
  }

  function levelItems(pres, basis) {
    var out = [];
    var rows = ((pres.three_lines || {}).rows) || [];
    rows.forEach(function (r) {
      var px = basis === 'raw' ? (r.px_raw != null ? r.px_raw : r.px_adj) : r.px_adj;
      if (px == null) return;
      var kind = r.key;
      var color = kind === 'confirm' ? C.confirm : kind === 'defense' ? C.defense : C.invalid;
      var label = basis === 'raw' && r.raw_text ? r.label + ' ' + r.raw_text.slice(1) : r.merged_text || r.label + ' ' + r.px_text;
      out.push({
        kind: kind, price: px, color: color,
        color2: kind === 'defense_invalidation' ? C.defense : null,
        text: label,
        sub: basis === 'adj' && r.raw_text ? r.raw_text : null,
        prio: PRIORITY[kind]
      });
    });
    return out;
  }

  function targetItems(pres) {
    var rows = ((pres.targets_view || {}).rows) || [];
    var primary = pres && pres.primary_target_px;
    return rows.filter(function (t) { return t.status !== 'reached' && t.target_px != null; }).map(function (t, i) {
      var isPrimary = primary != null && t.target_px === primary;
      var label = isPrimary && pres.primary_target_text ? pres.primary_target_text : (t.label + '：' + t.px_text);
      if (!isPrimary && t.dual_track && t.log_text) label = t.label + '：' + t.px_text + '｜等比例參考 ' + t.log_text;
      return { kind: 'target', price: t.target_px, color: C.target, text: label, prio: PRIORITY.target + i * 0.01 };
    });
  }

  function pickRange(bars, start, end, key, levels) {
    var hi = -Infinity;
    var lo = Infinity;
    for (var i = start; i < end; i++) {
      var o = bars[i][key];
      if (!o) continue;
      if (o.h > hi) hi = o.h;
      if (o.l < lo) lo = o.l;
    }
    if (!isFinite(hi) || !isFinite(lo)) return null;
    var within = levels.filter(function (lv) { return lv.price >= lo * 0.75 && lv.price <= hi * 1.25; });
    within.forEach(function (lv) {
      if (lv.kind === 'target') return;
      hi = Math.max(hi, lv.price);
      lo = Math.min(lo, lv.price);
    });
    var pad = (hi - lo) * 0.06 || hi * 0.02 || 1;
    return { hi: hi + pad, lo: lo - pad };
  }

  function indexOfTime(bars, field, value) {
    var lo = 0;
    var hi = bars.length - 1;
    var ans = -1;
    while (lo <= hi) {
      var mid = (lo + hi) >> 1;
      var v = String(bars[mid][field] || '');
      if (v <= value) { ans = mid; lo = mid + 1; } else hi = mid - 1;
    }
    return ans;
  }

  function defaultCount(bars, daily) {
    if (daily) return Math.min(bars.length, 120);
    var days = new Set();
    for (var i = bars.length - 1; i >= 0; i--) {
      days.add(bars[i].trade_date);
      if (days.size > 12) return bars.length - 1 - i;
    }
    return bars.length;
  }

  function nearestZones(zones, price) {
    const gap = z => Math.abs((z.low + z.high) / 2 - price);
    return (zones || []).filter(z => z && z.low != null && z.high != null)
      .sort((a, b) => gap(a) - gap(b)).slice(0, 2);
  }

  function isLiveQuote(q) {
    if (!(q && (q.live_status === 'ok' || q.live_status === 'delayed'))) return false;
    if (q.skip_polling === true) return false;
    var st = q.market_status || (q.intraday_flow && q.intraday_flow.market_status);
    if (st === 'closed' || st === 'after') return false;
    return true;
  }
  function tapeLastName(live) {
    if (isLiveQuote(live)) return '即時價';
    if (live && live.price != null) return '收盤價';
    return '分時末筆';
  }

  function tapePx(v, index) {
    if (index) return fmtPx(v, index);
    return String(Number(Number(v).toFixed(v < 50 ? 2 : 1)));
  }

  function drawTape(ctx, bars, x, y, labels, index, hasQuote, officialVwap) {
    var high = 0, low = 0;
    bars.forEach(function (b, i) {
      if (b.h > bars[high].h) high = i;
      if (b.l < bars[low].l) low = i;
      if (!i) return;
      ['c', 'vwap'].forEach(function (key) {
        var prev = bars[i - 1][key];
        if (prev == null || b[key] == null) return;
        ctx.beginPath();
        ctx.lineWidth = key === 'c' ? 2 : 1.5;
        ctx.strokeStyle = key === 'c' ? C.confirm : '#E2E8F0';
        ctx.setLineDash(b.gap_bridged ? [6, 5] : key === 'c' ? [] : [3, 4]);
        ctx.moveTo(x(i - 1), y(prev));
        ctx.lineTo(x(i), y(b[key]));
        ctx.stroke();
      });
    });
    ctx.setLineDash([]);
    var lastName = typeof hasQuote === 'string' ? hasQuote : (hasQuote ? '即時價' : '分時末筆');
    const marks = [[high, 'h', '高'], [low, 'l', '低'], [bars.length - 1, 'c', lastName]];
    const opening = marks.find(([i, k]) => i === 0 && bars[0][k] === bars[0].o);
    if (opening) opening[2] = '開／' + opening[2];
    else marks.unshift([0, 'o', '開']);
    marks.forEach(function (a, order) {
      var b = bars[a[0]], px = b[a[1]];
      labels.push({ x: x(a[0]), y: y(px), tape:true, text: a[2] + ' ' + fmtPx(px, index) + (a[1] === 'c' ? ' (' + b.time + ')' : ''),
        kind: a[1] === 'l' ? 'BOTTOM' : 'TOP', prio: 0, color: C.confirm, order: order });
    });
    let tail = bars.length - 1;
    while (tail >= 0 && bars[tail].vwap == null) tail--;
    if (officialVwap == null && tail < 0) return;
    if (tail < 0) tail = bars.length - 1;
    const vwap = officialVwap ?? bars[tail].vwap;
    if (vwap == null) return;
    // 標籤掛在均價口徑的價位；與拔河條同一數字。
    const anchor = bars[tail].vwap != null ? bars[tail].vwap : vwap;
    labels.push({ x: x(tail), y: y(vwap), tape: true, text: '均 ' + tapePx(vwap, index),
      kind: anchor > bars[tail].c ? 'TOP' : 'BOTTOM', prio: 0, color: '#E2E8F0', order: marks.length });
  }

  // 降階說明放不下時在「・」換行，不壓扁字。
  function wrapParts(ctx, text, width) {
    ctx.font = '13px' + FAMILY;
    const lines = [];
    for (const part of text ? text.split('・') : []) {
      const joined = lines.length ? lines[lines.length - 1] + '・' + part : part;
      if (lines.length && ctx.measureText(joined).width <= width) lines[lines.length - 1] = joined;
      else lines.push(part);
    }
    return lines;
  }

  // 長句依實際寬度換行，優先斷在標點或空白。
  function wrapChars(ctx, text, width) {
    if (ctx.measureText(text).width <= width) return [text];
    const rows = [];
    let row = '';
    for (const ch of text) {
      if (row && ctx.measureText(row + ch).width > width) {
        const cut = Math.max(...['，', '；', '、', ' ', '　', '）'].map(s => row.lastIndexOf(s)));
        const at = cut >= row.length * 0.5 ? cut + 1 : row.length;
        rows.push(row.slice(0, at).trim());
        row = row.slice(at).trimStart();
      }
      row += ch;
    }
    if (row.trim()) rows.push(row.trim());
    return rows;
  }

  function hasRails(opts) {
    return ((opts.patternBound || {}).edges || []).some(function (e) { return e && e.start_px != null && e.end_px != null; }) ||
      (opts.segments || []).some(function (s) { return s.layer === 'pattern_bound' && s.start_point && s.end_point; });
  }

  function drawPane(canvas, hud, opts) {
    var g = prep(canvas);
    var gh = prep(hud);
    var ctx = g.ctx;
    var W = g.W;
    var H = g.H;
    var pres = opts.presentation || {};
    var header = pres.header || {};
    var index = !!header.is_index;
    var dual = !!((pres.three_lines || {}).dual_basis);
    var axisW = index ? 146 : dual ? 126 : 110;
    const live = opts.live || {};
    var out = { pane: opts.pane, W: W, H: H, axisW: axisW, capsules: [], labels: [], pins: [], status: 'ok', dropped: { capsules: 0, labels: 0 } };
    ctx.fillStyle = C.bg;
    ctx.fillRect(0, 0, W, H);
    const daily = opts.pane === 'daily';
    const narrow = W < 700;
    const sub = wrapParts(gh.ctx, !daily && opts.subTag || '', W - 16);
    var hudH = HUD_H + (narrow ? 22 : 0) + sub.length * SUB_H;
    var tgtH = daily ? 18 : 0;
    var maPad = daily && (!narrow || opts.layers.ma) ? 16 : 0;
    var plot = { x0: PAD_L, x1: W - axisW, y0: hudH + tgtH + maPad, y1: H - TIME_H };
    out.hudBox = { x: 0, y: 0, w: W, h: hudH };
    out.targetBar = daily ? { x: 0, y: hudH, w: W, h: tgtH } : null;
    out.plot = plot;
    if (opts.unavailable) {
      ctx.fillStyle = C.frozen;
      ctx.fillRect(plot.x0, plot.y0, plot.x1 - plot.x0, plot.y1 - plot.y0);
      ctx.fillStyle = C.axisText;
      ctx.font = '13px -apple-system, "PingFang TC", "Noto Sans TC", sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      var noteRows = wrapChars(ctx, String(opts.unavailable), plot.x1 - plot.x0 - 16);
      var noteY = (plot.y0 + plot.y1) / 2 - (noteRows.length - 1) * 10;
      noteRows.forEach(function (row, n) { ctx.fillText(row, (plot.x0 + plot.x1) / 2, noteY + n * 20); });
      ctx.textAlign = 'left';
      out.status = 'unavailable';
      out.note = String(opts.unavailable);
      out.hud = drawHud(gh, opts.hudTitle, null, sub);
      return out;
    }
    var bars = opts.bars || [];
    if (!bars.length) {
      out.status = 'empty';
      out.hud = drawHud(gh, opts.hudTitle + '・無資料', null, sub);
      return out;
    }
    var key = opts.basis === 'raw' ? 'ohlc_raw' : 'ohlc_adj';
    if (opts.pane === 'minute') key = 'ohlc_raw';
    var volRatio = opts.compact ? 0 : narrow ? 0.15 : VOL_RATIO;
    var vy0 = plot.y1 - (plot.y1 - plot.y0) * volRatio;
    var price = { x0: plot.x0, x1: plot.x1, y0: plot.y0 + 4, y1: vy0 - (volRatio ? 4 : 2) };
    var innerY0 = price.y0 + LABEL_PAD_TOP;
    var innerY1 = price.y1 - LABEL_PAD_BOT;
    if (innerY1 - innerY0 < 48) {
      innerY0 = price.y0 + 8;
      innerY1 = price.y1 - 8;
    }
    out.price = price;
    out.volume = { y0: vy0, y1: plot.y1 };
    var plotW = plot.x1 - plot.x0;
    var view = opts.viewport || {};
    var count = Math.min(bars.length, opts.tape ? bars.length : view.count || defaultCount(bars, opts.pane === 'daily'));
    var left = view.left == null ? bars.length - count : Math.max(0, Math.min(bars.length - count, view.left));
    var start = Math.floor(left), end = Math.min(bars.length, Math.ceil(left + count));
    var width = plotW - Math.min(72, plotW * .075);
    const sessionEnd = live.session_end_minute || 810;
    var spacing = width / (opts.tape ? sessionEnd - 540 + 1 : count);
    out.visible = { start, left, end, count, spacing, width, total: bars.length,
      from: bars[start].trade_date, to: bars[end - 1].trade_date };
    var xOf = function (i) { return plot.x0 + ((opts.tape ? bars[i].minute - 540 : i - left) + 0.5) * spacing; };
    out.hit = function (x) {
      var i = opts.tape ? bars.findIndex((b, j) => xOf(j) + spacing / 2 >= x) : Math.floor(left + (x - plot.x0) / spacing);
      return i < start || i >= end ? null : bars[i].trade_date;
    };
    out.centerFor = function (date) {
      var first = bars.findIndex(b => b.trade_date === date);
      if (first < 0) return null;
      return first + bars.filter(b => b.trade_date === date).length / 2;
    };

    var basisForLevels = opts.pane === 'minute' ? 'raw' : opts.basis;
    var levels = opts.layers.lines && !opts.tape ? levelItems(pres, basisForLevels) : [];
    if (opts.scan && !opts.tape) {
      levels = opts.scan.map(function (r) {
        return {kind: r.key, price: r.price, text: r.text,
          color: r.key === 'invalidation' ? C.invalid : C[r.key] || C.macro, prio: PRIORITY[r.key] || 0};
      });
      out.scan = opts.scan;
    }
    var targets = opts.layers.lines && basisForLevels === 'adj' ? targetItems(pres) : [];
    var lastBar = bars[end - 1][key];
    var range = pickRange(bars, start, end, key, count < 32 ? [] : levels.concat(targets));
    var span = range.hi - range.lo;
    var yOf = function (p) { return innerY1 - (p - range.lo) / span * (innerY1 - innerY0); };
    out.range = range;

    let provisionalX;
    if (opts.pane === 'minute') {
      var day = null;
      var parity = 0;
      var segStart = null;
      var flush = function (from, to, par) {
        ctx.fillStyle = par ? C.bgAlt : C.bg;
        var x0 = Math.max(plot.x0, xOf(from) - spacing / 2);
        var x1 = Math.min(plot.x1, xOf(to) + spacing / 2);
        ctx.fillRect(x0, plot.y0, x1 - x0, plot.y1 - plot.y0);
        if (!opts.tape && bars[to].is_live_overlay) provisionalX = x1;
      };
      for (var i = start; i < end; i++) {
        var td = bars[i].trade_date;
        if (td !== day) {
          if (segStart !== null) flush(segStart, i - 1, parity);
          if (day !== null) parity = 1 - parity;
          day = td;
          segStart = i;
        }
      }
      if (segStart !== null) flush(segStart, end - 1, parity);
    }

    var step = niceStep(span, Math.max(3, Math.floor((price.y1 - price.y0) / (opts.tape ? 30 : 60))));
    var ticks = [];
    for (var t = Math.ceil(range.lo / step) * step; t <= range.hi; t += step) ticks.push(t);
    ctx.strokeStyle = C.grid;
    ctx.lineWidth = 1;
    ctx.setLineDash([]);
    ticks.forEach(function (tv) {
      var y = Math.round(yOf(tv)) + 0.5;
      ctx.beginPath();
      ctx.moveTo(plot.x0, y);
      ctx.lineTo(plot.x1, y);
      ctx.stroke();
    });

    ctx.save();
    ctx.beginPath();
    ctx.rect(plot.x0, price.y0, plot.x1 - plot.x0, price.y1 - price.y0);
    ctx.clip();
    const averages = daily && opts.layers.ma
      ? alignAverages(pres.overlays?.averages?.[opts.basis] || {}, bars, opts.settledBars, opts.basis) : {};
    const average = (k,i) => averages[k]?.[i];
    const lineReq = [];
    const lineLabel = (group, text, y, color, prio, extra) => {
      if (!isFinite(y) || y < price.y0 || y > price.y1) return;
      lineReq.push(Object.assign({ group, text, y, x: 0, price: y, color, prio }, extra));
    };
    if (daily && !opts.compact) {
      var ov = pres.overlays || {};
      if (opts.layers.fib && opts.basis === 'adj') {
        var latest = Number((bars[bars.length - 1][key] || {}).c);
        nearestZones(ov.fib_zones, latest).sort(function (a, b) { return b.high - a.high; }).forEach(function (z) {
          var ya = yOf(z.high);
          var yb = yOf(z.low);
          var top = Math.min(ya, yb) - 1;
          ctx.fillStyle = 'rgba(71,85,105,0.12)';
          ctx.fillRect(plot.x0, top, plot.x1 - plot.x0, Math.max(2, Math.abs(yb - ya)) + 2);
          lineLabel('zone', z.high < latest ? '回檔觀察帶' : z.low > latest ? '反彈壓力帶' : '目前所在回檔帶',
            Math.max(price.y0, Math.min(price.y1, top)), '#CBD5E1', 11);
        });
      }
      if (opts.layers.ma) {
        out.maDrawn = {};
        ['ma5','ma10','ma20','ma60'].forEach(function (key) {
          ctx.strokeStyle = C[key];
          ctx.lineWidth = 1.2;
          ctx.setLineDash([]);
          ctx.beginPath();
          var pen = false;
          var drawn = out.maDrawn[key] = { points: 0, first: null, last: null };
          for (var i = start; i < end; i++) {
            var v = average(key,i);
            if (v == null) { pen = false; continue; }
            if (!drawn.points) drawn.first = v;
            drawn.points += 1;
            drawn.last = v;
            if (!pen) { ctx.moveTo(xOf(i), yOf(v)); pen = true; } else ctx.lineTo(xOf(i), yOf(v));
          }
          ctx.stroke();
        });
      }
      if (opts.layers.pattern && !opts.compact) {
        var pb = opts.patternBound || {};
        if (pb && pb.missing_coords !== true) {
          var roles = pb.line_roles || [];
          var boundLines = [];
          out.boundLines = boundLines;
          if (pb.upper_px != null) boundLines.push({ px: Number(pb.upper_px), role: roles[0] || '上緣' });
          if (pb.lower_px != null && Number(pb.lower_px) !== Number(pb.upper_px)) {
            boundLines.push({ px: Number(pb.lower_px), role: roles[1] || '下緣' });
          }
          if (pb.neck_px != null && Number(pb.neck_px) !== Number(pb.upper_px) && Number(pb.neck_px) !== Number(pb.lower_px)) {
            boundLines.push({ px: Number(pb.neck_px), role: '頸線' });
          }
          // 斜線軌只畫兩端點連成的線段，不在終點價另補水平線。
          if (pb.shape === 'sloped' && hasRails(opts)) boundLines.length = 0;
          boundLines.forEach(function (ln) {
            if (!Number.isFinite(ln.px)) return;
            var yb = yOf(ln.px);
            ctx.strokeStyle = C.pattern;
            ctx.lineWidth = 1.4;
            ctx.setLineDash([5, 4]);
            ctx.beginPath();
            ctx.moveTo(plot.x0, yb);
            ctx.lineTo(plot.x1, yb);
            ctx.stroke();
            ctx.setLineDash([]);
            lineLabel('pattern', ln.role + ' ' + fmtPx(ln.px, index), yb, C.pattern, 10);
          });
        }
      }
      if (opts.layers.fib && opts.basis === 'adj') {
        var fib = opts.fib || {};
        var ratioMap = fib.ratios || {};
        Object.keys(ratioMap).forEach(function (rk) {
          var fp = Number(ratioMap[rk]);
          if (ratioMap[rk] == null || !Number.isFinite(fp)) return;
          var yf = yOf(fp);
          ctx.strokeStyle = C.fib;
          ctx.lineWidth = 1;
          ctx.setLineDash([2, 3]);
          ctx.beginPath();
          ctx.moveTo(plot.x0, yf);
          ctx.lineTo(plot.x1, yf);
          ctx.stroke();
          ctx.setLineDash([]);
          lineLabel('fib', rk + ' ' + fmtPx(fp, index), yf, '#94A3B8', 12, { align: 'right' });
        });
        [['anchor_low_px', '近低'], ['anchor_high_px', '近高']].forEach(function (pair) {
          var ap = Number(fib[pair[0]]);
          if (fib[pair[0]] == null || !Number.isFinite(ap)) return;
          var ya = yOf(ap);
          ctx.strokeStyle = '#64748B';
          ctx.setLineDash([1, 4]);
          ctx.beginPath();
          ctx.moveTo(plot.x0, ya);
          ctx.lineTo(plot.x1, ya);
          ctx.stroke();
          ctx.setLineDash([]);
          lineLabel('fib', pair[1] + ' ' + fmtPx(ap, index), ya, '#94A3B8', 13, { below: true });
        });
      }
    }
    if (daily && opts.basis === 'adj') {
      const gutter = Math.max(8, plotW - width);
      ctx.save();
      ctx.globalAlpha = 0.6;
      ctx.strokeStyle = C.spike;
      ctx.lineWidth = 2;
      ctx.setLineDash([]);
      (pres.overlays?.volume_spike_levels || []).forEach(function (s) {
        if (s.price == null || s.price < range.lo || s.price > range.hi) return;
        ctx.beginPath();
        ctx.moveTo(plot.x1 - Math.min(18, gutter), yOf(s.price));
        ctx.lineTo(plot.x1, yOf(s.price));
        ctx.stroke();
      });
      ctx.restore();
    }
    if (opts.brush) {
      ctx.fillStyle = 'rgba(56,189,248,0.09)';
      for (var a = start; a < end; a++) {
        if (bars[a].trade_date >= opts.brush.from && bars[a].trade_date <= opts.brush.to)
          ctx.fillRect(xOf(a) - spacing / 2, price.y0, spacing, price.y1 - price.y0);
      }
    }
    var labelReq = [];
    if (opts.tape) drawTape(ctx, bars, xOf, yOf, labelReq, index, tapeLastName(live), opts.officialVwap);
    var bodyW = Math.max(1, Math.min(26, spacing * 0.68));
    const candles = out.candles = [];
    for (var j = start; !opts.tape && j < end; j++) {
      var b = bars[j][key];
      if (!b) continue;
      var x = xOf(j);
      candles.push({x:x-bodyW/2-1, y:yOf(b.h)-1, w:bodyW+2, h:yOf(b.l)-yOf(b.h)+2});
      var col = b.c === b.o ? C.axisText : b.c > b.o ? C.up : C.down;
      ctx.strokeStyle = col;
      ctx.fillStyle = col;
      ctx.lineWidth = 1;
      ctx.setLineDash([]);
      ctx.beginPath();
      ctx.moveTo(Math.round(x) + 0.5, yOf(b.h));
      ctx.lineTo(Math.round(x) + 0.5, yOf(b.l));
      ctx.stroke();
      var yo = yOf(b.o);
      var yc = yOf(b.c);
      ctx.fillRect(x - bodyW / 2, Math.min(yo, yc), bodyW, Math.max(1, Math.abs(yc - yo)));
      if (opts.pane === 'daily' && bars[j].is_live_overlay) {
        ctx.strokeStyle = C.price;
        ctx.setLineDash([3, 2]);
        ctx.strokeRect(x - bodyW / 2 - 2, yOf(b.h) - 2, bodyW + 4, Math.max(6, yOf(b.l) - yOf(b.h) + 4));
        ctx.setLineDash([]);
      }
      if (daily && limitText(bars[j])) {
        const up = bars[j].event_flags.includes('locked_up');
        ctx.beginPath();
        ctx.arc(x, up ? yOf(b.h)-4 : yOf(b.l)+4, 2, 0, Math.PI*2);
        ctx.fillStyle = up ? C.up : C.down;
        ctx.fill();
        ctx.strokeStyle = '#fff';
        ctx.lineWidth = .75;
        ctx.stroke();
      }
    }
    ctx.restore();

    if (volRatio > 0) {
      var vmax = 0;
      for (var v = start; v < end; v++) vmax = Math.max(vmax, Number(bars[v].volume) || 0);
      ctx.strokeStyle = C.grid;
      ctx.setLineDash([]);
      ctx.beginPath();
      ctx.moveTo(plot.x0, vy0 + 0.5);
      ctx.lineTo(plot.x1, vy0 + 0.5);
      ctx.stroke();
      for (var q = start; q < end && vmax > 0; q++) {
        var bv = bars[q];
        var vol = Number(bv.volume) || 0;
        var hgt = vol / vmax * (plot.y1 - vy0 - 2);
        var ob = bv[key] || {};
        ctx.fillStyle = bv.vol_reliable === false ? C.volUnreliable :
          (ob.c === ob.o ? C.axisText : ob.c > ob.o ? C.up : C.down);
        ctx.fillRect(xOf(q) - bodyW / 2, plot.y1 - hgt, bodyW, hgt);
        if (daily && (bv.event_flags || []).indexOf('gigavol_60d') >= 0) {
          const tip = Math.max(vy0 + 6, plot.y1 - hgt - 2);
          ctx.fillStyle = C.spike;
          ctx.beginPath();
          ctx.moveTo(xOf(q), tip);
          ctx.lineTo(xOf(q) - 3, tip - 5);
          ctx.lineTo(xOf(q) + 3, tip - 5);
          ctx.fill();
        }
      }
    }

    var structural = opts.basis === 'adj' || opts.pane === 'minute';
    var bound = opts.patternBound || {};
    var rails = [];
    var segOpts = opts;
    if (daily && bound.shape === 'sloped' && bound.missing_coords !== true) {
      var edges = (bound.edges || []).filter(function (e) { return e && e.start_px != null && e.end_px != null; });
      var segsAll = opts.segments || [];
      var railSegs = segsAll.filter(function (s) { return s.layer === 'pattern_bound' && s.start_point && s.end_point; });
      if (!railSegs.length && edges.length) {
        railSegs = edges.map(function (e) {
          var kind = e.side === 'lower' ? 'BOTTOM' : 'TOP';
          return { layer: 'pattern_bound', role: e.role, status: bound.confirmed ? 'confirmed' : 'candidate_or_active',
            start_point: { trade_date: e.start_date, price: Number(e.start_px), kind: kind, label: e.role },
            end_point: { trade_date: e.end_date, price: Number(e.end_px), kind: kind, label: e.role } };
        });
      }
      segOpts = Object.assign({}, opts, { segments: segsAll.filter(function (s) { return s.layer !== 'pattern_bound'; }).concat(railSegs), slopedRails: true });
      if (structural && opts.layers.pattern && !opts.compact) {
        rails = railSegs.map(function (s) { return (/[上下]軌/.exec(String(s.role || s.end_point.label || '')) || [''])[0]; }).filter(Boolean);
        out.railEdges = railSegs.map(function (s) {
          return { role: s.role || s.end_point.label, from: s.start_point.price, to: s.end_point.price };
        });
      }
    }
    if (structural && !opts.tape) drawSegments(ctx, segOpts, bars, start, end, xOf, yOf, price, labelReq);
    var hasMacroWave = daily && (opts.segments || []).some(function (s) {
      return s.layer === 'macro_wave' && s.start_point && s.end_point;
    });
    if (daily && opts.layers.macro && !opts.tape) {
      drawDailyWaveSkeleton(ctx, opts, bars, start, end, xOf, yOf, price, labelReq, hasMacroWave);
      if (opts._pivotAudit) {
        out.pivotRaw = opts._pivotAudit.raw;
        out.pivotKept = opts._pivotAudit.kept;
      }
    }

    var axisItems = [];
    var pins = [];
    levels.concat(targets).forEach(function (lv) {
      if (lv.price > range.hi || lv.price < range.lo) {
        pins.push(lv);
        return;
      }
      var y = yOf(lv.price);
      ctx.strokeStyle = lv.color;
      ctx.lineWidth = lv.kind === 'target' ? 1 : 1.4;
      dash(ctx, lv.kind === 'defense_invalidation' ? 'invalidation' : lv.kind);
      ctx.beginPath();
      ctx.moveTo(plot.x0, y);
      ctx.lineTo(plot.x1, y);
      ctx.stroke();
      if (lv.kind === 'defense_invalidation') {
        ctx.strokeStyle = C.defense;
        ctx.setLineDash([10, 14]);
        ctx.beginPath();
        ctx.moveTo(plot.x0, y + 2);
        ctx.lineTo(plot.x1, y + 2);
        ctx.stroke();
      }
      axisItems.push({...lv, y});
    });
    ctx.setLineDash([]);
    if (lastBar) {
      const current = end === bars.length && isLiveQuote(live) &&
        (opts.tape || bars[end - 1].is_live_overlay || (opts.pane === 'daily' && live.live_date >= bars[end - 1].trade_date));
      const px = current ? live.price : lastBar.c;
      var py = Math.max(price.y0, Math.min(price.y1, yOf(px)));
      ctx.strokeStyle = C.price;
      dash(ctx, 'price');
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(xOf(end - 1), py);
      ctx.lineTo(plot.x1, py);
      ctx.stroke();
      ctx.setLineDash([]);
      axisItems.push({ y: py, price:px, text: (current ? '現 ' : '收 ') + fmtPx(px, index),
        color: current ? changeColor(live.change) : C.price, prio: PRIORITY.price, kind: 'price' });
    }
    var axisBox = { y0: price.y0, y1: price.y1 };
    // 手機價格區放不下全部關鍵膠囊時，右軸往下借用成交量旁的空間。
    if (axisItems.reduce(function (sum, it) { return sum + (it.sub ? 37 : 21); }, 0) > axisBox.y1 - axisBox.y0) axisBox = { y0: plot.y0, y1: plot.y1 };
    var sched = scheduleAxis(ctx, axisItems, axisBox, plot.x1, axisW);
    out.capsules = sched.placed;
    out.dropped.capsules = sched.dropped;

    ctx.fillStyle = C.axisText;
    ctx.font = FONT_SMALL;
    ctx.textBaseline = 'middle';
    out.yTicks = [];
    ticks.forEach(function (tv) {
      var y = yOf(tv);
      var r = { x: plot.x1 + 3, y: y - 7, w: axisW - 6, h: 14 };
      if (y < price.y0 + 6 || y > price.y1 - 6) return;
      if (sched.placed.some(function (p) { return overlap(r, p); })) return;
      const label = opts.tape ? tapePx(tv, index) : fmtAxis(tv, index);
      if (out.yTicks.includes(label)) return;
      out.yTicks.push(label);
      ctx.fillText(label, plot.x1 + 6, y);
    });

    var pinReserved = [];
    var topX = plot.x1 - 4;
    var botX = plot.x1 - 4;
    if (provisionalX != null && isLiveQuote(live)) {
      const tag = {text:'盤中暫定', x:Math.max(plot.x0, provisionalX - 56), y:price.y0, w:56, h:18};
      ctx.fillStyle = C.bg;
      ctx.fillRect(tag.x, tag.y, tag.w, tag.h);
      ctx.fillStyle = C.axisText;
      ctx.fillText(tag.text, tag.x + 4, tag.y + 9);
      out.pins.push(tag);
      pinReserved.push(tag);
      topX = Math.min(topX, tag.x - 4);
    }
    const grouped = pins.filter(l => l.kind !== 'target');
    for (const above of [true, false]) {
      const far = pins.filter(l => l.kind === 'target' && (l.price > range.hi) === above);
      if (far.length) grouped.push({...far[0], text: far.length === 1 ? far[0].text :
        far.map(function (item, idx) { return /^目標/.test(item.text) ? item.text : '目標 ' + (idx + 1) + ': ' + item.text; }).join('｜'),
        short: far.length > 1 ? far[0].text + ' 等' + far.length + '個' : far[0].text});
    }
    var topY = price.y0 + 1, botY = price.y1 - 21;
    var keySkipped = sched.skipped.slice();
    grouped.forEach(function (lv) {
      var upPin = lv.price > range.hi;
      var arrow = upPin ? '▲ ' : '▼ ';
      var text = arrow + lv.text;
      ctx.font = FONT;
      var w = ctx.measureText(text).width + 8;
      var x = (upPin ? topX : botX) - w;
      if (x < plot.x0 + 60) {
        // 整串放不下就只留最近的一個；同一列放不下就往內換一列。
        if (lv.short) {
          text = arrow + lv.short;
          w = ctx.measureText(text).width + 8;
          if (w > plotW - 8) { text = arrow + lv.short.split('｜')[0]; w = ctx.measureText(text).width + 8; }
          x = (upPin ? topX : botX) - w;
        }
        if (x < plot.x0 + 2 && (upPin ? topX : botX) < plot.x1 - 4) {
          if (upPin) { topX = plot.x1 - 4; topY += 22; } else { botX = plot.x1 - 4; botY -= 22; }
          x = (upPin ? topX : botX) - w;
        }
        if (x < plot.x0) {
          if (lv.kind !== 'target' || lv.prio === (targets[0] || {}).prio) keySkipped.push(text);
          return;
        }
      }
      var r = { x: x, y: upPin ? topY : botY, w: w, h: 20 };
      if (upPin) topX = x - 4; else botX = x - 4;
      ctx.fillStyle = FILL[lv.kind] || lv.color;
      ctx.fillRect(r.x, r.y, r.w, r.h);
      ctx.fillStyle = FILL[lv.kind] ? '#FFFFFF' : C.bg;
      ctx.textBaseline = 'middle';
      ctx.fillText(text, r.x + 4, r.y + r.h / 2);
      r.text = text;
      out.pins.push(r);
      pinReserved.push(r);
    });

    var labelBox = { x0: plot.x0, x1: plot.x1, y0: price.y0, y1: price.y1 };
    // 排版順序：關鍵價位 → 主級浪點 → 次要標籤 → 輔助線標。
    var marks = daily ? dedupLabelRequests(mergeMarkLabels(labelReq, rails, index)) : dedupLabelRequests(labelReq);
    var isKeyLabel = function (rq) { return labelTier(rq) < 2; };
    var isRest = function (rq) { return !isKeyLabel(rq); };
    var taken = pinReserved.slice();
    var runs = [];
    var run = function (res) { runs.push(res); taken = taken.concat(res.placed); };
    run(scheduleLineLabels(ctx, lineReq.filter(isKeyLabel), labelBox, taken, candles));
    run(scheduleLabels(ctx, marks.filter(isKeyLabel), labelBox, taken, candles, true));
    run(scheduleLabels(ctx, marks.filter(isRest), labelBox, taken, candles, true));
    run(scheduleLineLabels(ctx, lineReq.filter(isRest), labelBox, taken, candles));
    out.labels = [].concat.apply([], runs.map(function (res) { return res.placed; })).map(function (r) {
      return { x: r.x, y: r.y, w: r.w, h: r.h, text: r.text, prio: r.prio, pole: r.pole, ay: r.ay, group: r.group || 'mark' };
    });
    out.dropped.labels = runs.reduce(function (sum, res) { return sum + res.dropped; }, 0);
    out.dropped.key = keySkipped.concat.apply(keySkipped, runs.map(function (res) { return res.skipped; }));
    out.labelOverlaps = 0;
    out.labelMinGap = null;
    if (out.labels.length) {
      var gi, gj, gap = Infinity;
      for (gi = 0; gi < out.labels.length; gi++) {
        for (gj = gi + 1; gj < out.labels.length; gj++) {
          var a = out.labels[gi], b = out.labels[gj];
          if (overlap(a, b)) out.labelOverlaps += 1;
          var xHit = a.x < b.x + b.w && b.x < a.x + a.w;
          if (xHit) gap = Math.min(gap, Math.max(a.y, b.y) - Math.min(a.y + a.h, b.y + b.h));
        }
      }
      if (gap !== Infinity) out.labelMinGap = gap;
    }

    out.timeBoxes = [];
    out.timeTicks = drawTimeAxis(ctx, opts, bars, start, end, xOf, plot, spacing, out.timeBoxes);
    out.hover = function (x, date, y) {
      gh.ctx.clearRect(0, 0, W, H);
      var cursor = date || (x != null && out.hit(x));
      var idx = end - 1;
      out.highlight = null;
      if (cursor) {
        for (var j = start; j < end; j++) {
          if (bars[j].trade_date !== cursor) continue;
          if (x != null && Math.abs(xOf(j) - x) > spacing / 2) continue;
          idx = j;
          out.highlight = cursor;
          gh.ctx.fillStyle = 'rgba(125,211,252,.20)';
          gh.ctx.fillRect(xOf(j) - spacing / 2, plot.y0, Math.max(2, spacing), plot.y1 - plot.y0);
        }
      }
      const original = bars[idx];
      const b = daily && key === 'ohlc_raw' && original.raw_change_text_pct
        ? {...original, change_text_pct: original.raw_change_text_pct} : original;
      const summary = !out.highlight && end === bars.length && (opts.tape || opts.pane === 'daily');
      const q = isLiveQuote(live) ? live : opts.tape ? null : header;
      // A partial minute path must never inherit yesterday's volume or change.
      const shape = barShape(b, !!opts.frozen);
      out.hud = drawHud(gh, opts.hudTitle, summary ? {
        bar: opts.tape ? live.session_ohlc || live.path_ohlc : b[key],
        ts: opts.tape ? live.live_date : b.timestamp, vol:opts.tape ? q?.volume : b.volume, index, quote:q, shape: barShape(b, !!opts.frozen)
      } : {bar:b[key], vol:b.volume, ts:b.timestamp, index, shape, pct:b.change_text_pct}, sub);
      if (out.targetBar) {
        var tctx = gh.ctx;
        var tbar = out.targetBar;
        var trows = ((pres.targets_view || {}).rows) || [];
        var topen = trows.filter(function (t) { return t && t.status !== 'reached'; })[0];
        var ttext = topen ? ('目標 ' + (topen.px_text || topen.label || '')) : '';
        tctx.fillStyle = 'rgba(76, 29, 149, 0.92)';
        tctx.fillRect(tbar.x, tbar.y, tbar.w, tbar.h);
        if (ttext) {
          tctx.fillStyle = '#F8FAFC';
          tctx.font = FONT_SMALL;
          tctx.textBaseline = 'middle';
          tctx.fillText(ttext, 8, tbar.y + tbar.h / 2, tbar.w - 16);
        }
        out.targetBar.text = ttext;
      }
      if (daily && opts.layers.ma) {
        const c = gh.ctx;
        c.font = FONT_SMALL;
        c.textBaseline = 'middle';
        var maY = hudH + tgtH + Math.max(8, maPad / 2);
        out.maReadout = {};
        ['ma5','ma10','ma20','ma60'].forEach((k,i) => {
          c.fillStyle = C[k];
          const step = Math.min(128,(W-8)/4);
          out.maReadout[k] = k.toUpperCase()+' '+fmtPx(average(k,idx), false);
          c.fillText(out.maReadout[k], 6+i*step, maY, step-4);
        });
        c.textBaseline = 'alphabetic';
      }
      out.cursor = null;
      if (out.highlight && x != null && y >= plot.y0) {
        const cy = Math.min(price.y1, Math.max(price.y0, y));
        const px = range.hi - (cy-price.y0)*span/(price.y1-price.y0);
        out.cursor = crosshair(gh.ctx, xOf(idx), cy, fmtPx(px,index), b, b[key], plot, price, axisW, index,
          out.capsules, candles, opts.hoverBox !== false,
          daily && opts.chips ? chipHoverRows(opts.chips, b.trade_date, price.y1 - price.y0 < 220 || narrow, {
            is_live_overlay: !!b.is_live_overlay,
            as_of: opts.chipAsOf || (opts.live && (opts.live.official_date || opts.live.as_of))
              || (((opts.presentation || {}).header || {}).as_of_date)
          }) : null);
      }
    };
    out.hover();
    return out;
  }

  function drawSegments(ctx, opts, bars, start, end, xOf, yOf, price, labelReq) {
    var segs = opts.segments || [];
    var daily = opts.pane === 'daily';
    var index = !!(((opts.presentation || {}).header) || {}).is_index;
    function pointText(pt, shown) {
      const wave = String(pt.wave_label || '').trim();
      const raw = String(pt.label || pt.display_text || '').trim();
      var name;
      if (wave) name = wave;
      else if (/^[①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳]/.test(raw) || /^\[[0-9]+\]/.test(raw) || /^\([0-5]\)/.test(raw)) {
        name = (raw.match(/^[①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳]/) || raw.match(/^\[[0-9]+\]/) || raw.match(/^\([0-5]\)/) || [raw])[0];
      } else if (raw.indexOf('起點') === 0) name = '起點';
      else {
        const letter = raw.match(/^([a-g])(?=\s|$|[0-9])/i);
        if (letter) name = letter[1].toLowerCase();
        else {
          name = raw.replace(/([上下]軌)\d+/, '$1').replace(/(?:\s+[\d,]+(?:\.\d+)?)+$/, '');
          if (name === 'H' || name === 'L') name = ({H:'高', L:'低'}[name]);
        }
      }
      return name + ' ' + fmtPx(shown === undefined ? pt.price : shown, index);
    }
    var field = daily ? 'trade_date' : 'timestamp';
    var keyOf = function (pt) {
      if (daily) return String(pt.trade_date || '');
      return String(pt.time || '');
    };
    var want = function (s) {
      if (daily) {
        if (s.layer === 'macro_wave') return opts.layers.macro;
        if (s.layer === 'pattern_bound') return opts.layers.pattern && !opts.compact;
        if (s.layer === 'subwave_60m_30m') {
          var dailyTf = opts.subwaveTf || (SUB_TFS.indexOf(opts.tf) >= 0 ? opts.tf : '15m');
          return !opts.compact && (opts.layers.sub || opts.layers.expand) && s.source_tf === dailyTf;
        }
        return false;
      }
      return s.layer === 'subwave_60m_30m' && SUB_TFS.includes(s.source_tf) && s.source_tf === opts.tf && (opts.layers.sub || opts.layers.expand);
    };
    var chosen = segs.filter(want);
    if (!daily) chosen = chosen.filter(s => keyOf(s.start_point) <= bars[end - 1].timestamp && keyOf(s.end_point) >= bars[start].timestamp);
    var subs = chosen.filter(function (s) { return s.layer === 'subwave_60m_30m'; });
    if (subs.length > SUB_LOD) {
      var keep = subs.slice(subs.length - SUB_LOD);
      chosen = chosen.filter(function (s) { return s.layer !== 'subwave_60m_30m' || keep.indexOf(s) >= 0; });
    }
    var seen = {};
    var firstTime = String(bars[start][field] || '');
    var order = 0;
    var dense = !opts.layers.expand && !daily && opts.tf && opts.subwaveTf && opts.tf !== opts.subwaveTf;
    var subLabels = [];
    var markAt = labelReq.length;
    chosen.forEach(function (s) {
      var a = indexOfTime(bars, field, keyOf(s.start_point));
      var b = indexOfTime(bars, field, keyOf(s.end_point));
      if (b < start || a >= end) return;
      var startsLeft = keyOf(s.start_point) < firstTime;
      var xa = startsLeft ? xOf(start) - (start - Math.max(0, a)) * ((xOf(start + 1) - xOf(start)) || 1) : xOf(a);
      if (startsLeft && a < 0) xa = xOf(start) - 40;
      var xb = xOf(b);
      var minuteOnDaily = daily && s.layer === 'subwave_60m_30m';
      // 線條與字標共用同一個價位，日 K 上的子浪才會和右軸一致。
      var shownPx = function (pt, i) { return minuteOnDaily ? pt.price * adjRatio(bars[i]) : pt.price; };
      var pa = shownPx(s.start_point, a), pb = shownPx(s.end_point, b);
      var ya = yOf(pa);
      var yb = yOf(pb);
      var macro = s.layer === 'macro_wave';
      var pattern = s.layer === 'pattern_bound';
      var color = macro ? C.macro : pattern ? C.pattern : (order % 2 ? C.subB : C.subA);
      ctx.save();
      ctx.beginPath();
      ctx.rect(price.x0, price.y0, price.x1 - price.x0, price.y1 - price.y0);
      ctx.clip();
      ctx.strokeStyle = color;
      ctx.lineWidth = macro ? 2.2 : 1.5;
      ctx.setLineDash(s.status === 'confirmed' || s.style_hint === 'solid' ? [] : [6, 4]);
      ctx.beginPath();
      ctx.moveTo(xa, ya);
      ctx.lineTo(xb, yb);
      ctx.stroke();
      ctx.restore();
      var prio = macro ? 0 : pattern ? 1 : 2;
      var rail = pattern && opts.slopedRails;
      if (startsLeft && daily && !rail) {
        var t = (price.x0 - xa) / ((xb - xa) || 1);
        var yEdge = ya + (yb - ya) * Math.max(0, Math.min(1, t));
        var leftPole = (s.start_point.kind === 'BOTTOM' || s.start_point.kind === 'L') ? 'down' : 'up';
        labelReq.push({ x: price.x0 + 2, y: yEdge, text: '◀ ' + pointText(s.start_point, pa), kind: s.start_point.kind, pole: leftPole, prio: 0, color: color, fixed: true, order: order });
      }
      [[s.start_point, xa, ya, startsLeft, pa], [s.end_point, xb, yb, false, pb]].forEach(function (p) {
        var pt = p[0];
        if (p[3] || !pt || !(pt.label || pt.display_text)) return;
        if (rail && pt !== s.end_point) return;
        var id = (rail ? 'rail|' : '') + keyOf(pt) + '|' + pt.price;
        if (seen[id]) return;
        seen[id] = true;
        if (p[1] < price.x0 || p[1] > price.x1) return;
        const candle = bars[indexOfTime(bars, field, keyOf(pt))]?.[daily ? 'ohlc_adj' : 'ohlc_raw'];
        if (!candle) return;
        var pole = (pt.kind === 'BOTTOM' || pt.kind === 'L') ? 'down' : 'up';
        (minuteOnDaily ? subLabels : labelReq).push({ x: p[1], y: p[2], text: pointText(pt, p[4]), top:yOf(candle.h), bottom:yOf(candle.l),
          kind: pt.kind, pole: pole, prio: prio, color: color, small: !macro, order: order,
          price: p[4], barKey: keyOf(pt), railEnd: !!rail });
      });
      order += 1;
    });
    if (dense) {
      var extra = labelReq.splice(markAt);
      extra.sort(function (a, b) { return b.order - a.order; });
      extra.slice(0, 6).reverse().forEach(function (item) { labelReq.push(item); });
    }
    subLabels.slice(-6).forEach(function (item) { labelReq.push(item); });
  }

  // 分 K 線段是原始價，疊到還原日 K 時依當日還原比例換算高度與字標。
  function adjRatio(bar) {
    const raw = Number(bar?.ohlc_raw?.c), adj = Number(bar?.ohlc_adj?.c);
    return raw > 0 && adj > 0 ? adj / raw : 1;
  }

  function ymdKey(v) {
    return String(v || '').replaceAll('-', '').replaceAll('/', '').slice(0, 8);
  }

  function drawDailyWaveSkeleton(ctx, opts, bars, start, end, xOf, yOf, price, labelReq, skipStroke) {
    var pivots = opts.wavePivots || [];
    if (!pivots.length || pivots.length < 2) return;
    var byDay = {};
    for (var i = 0; i < bars.length; i++) {
      var key = ymdKey(bars[i].trade_date);
      if (key && byDay[key] == null) byDay[key] = i;
    }
    var firstKey = ymdKey(bars[start] && bars[start].trade_date);
    var vis = [];
    var leftClip = null;
    var seenPv = Object.create(null);
    var pivotRaw = pivots.length;
    var pivotKept = 0;
    for (var p = 0; p < pivots.length; p++) {
      var pv = pivots[p] || {};
      var px = Number(pv.price);
      if (!isFinite(px)) continue;
      var key = ymdKey(pv.date || pv.trade_date || pv.ts);
      var idx = byDay[key];
      if (idx == null && pv.idx != null && pv.idx >= 0 && pv.idx < bars.length) idx = pv.idx;
      var lab = String(pv.label || pv.sub_label || pv.wave || pv.wave_label || '').trim();
      var kind = String(pv.kind || '');
      var dup = (idx != null ? String(idx) : key) + '|' + px.toFixed(2) + '|' + lab;
      if (seenPv[dup]) continue;
      seenPv[dup] = true;
      pivotKept += 1;
      if (idx == null) {
        if (key && firstKey && key < firstKey) {
          leftClip = { i: start, x: price.x0, y: yOf(px), price: px, label: lab, kind: kind, clipped: true };
        }
        continue;
      }
      if (idx < start) {
        leftClip = { i: idx, x: price.x0, y: yOf(px), price: px, label: lab, kind: kind, clipped: true };
        continue;
      }
      if (idx >= end) continue;
      vis.push({
        i: idx, x: xOf(idx), y: yOf(px), price: px, label: lab, kind: kind, clipped: false
      });
    }
    var pts = [];
    if (leftClip && vis.length) pts.push(leftClip);
    for (var v = 0; v < vis.length; v++) pts.push(vis[v]);
    opts._pivotAudit = { raw: pivotRaw, kept: pivotKept };
    if (pts.length < 2) return;
    if (!skipStroke) {
      ctx.save();
      ctx.beginPath();
      ctx.rect(price.x0, price.y0, price.x1 - price.x0, price.y1 - price.y0);
      ctx.clip();
      ctx.strokeStyle = 'rgba(226,232,240,0.42)';
      ctx.lineWidth = 1.55;
      ctx.setLineDash([]);
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      ctx.beginPath();
      ctx.moveTo(pts[0].x, pts[0].y);
      for (var n = 1; n < pts.length; n++) ctx.lineTo(pts[n].x, pts[n].y);
      ctx.stroke();
      ctx.restore();
    }
    for (var q = 0; q < pts.length; q++) {
      var pt = pts[q];
      if (!pt.label || pt.clipped || pt.i < start || pt.i >= end) continue;
      if (pt.x < price.x0 || pt.x > price.x1) continue;
      var candle = bars[pt.i] && (bars[pt.i].ohlc_adj || bars[pt.i].ohlc_raw);
      labelReq.push({
        x: pt.x, y: pt.y, text: pt.label, kind: pt.kind || 'wave',
        pole: (pt.kind === 'L' || pt.kind === 'BOTTOM') ? 'down' : 'up',
        prio: 0, color: C.macro, small: false, order: q, price: pt.price, bare: true,
        barKey: String(bars[pt.i] && bars[pt.i].trade_date || ''),
        top: candle ? yOf(candle.h) : pt.y - 12, bottom: candle ? yOf(candle.l) : pt.y + 12
      });
    }
  }

  function drawTimeAxis(ctx, opts, bars, start, end, xOf, plot, spacing, boxes) {
    ctx.fillStyle = C.axisText;
    ctx.font = FONT_SMALL;
    ctx.textBaseline = 'middle';
    var y = plot.y1 + TIME_H / 2;
    var lastX = -Infinity;
    var lastRight = -Infinity;
    // 依實際字寬留至少 8px 間距，放不下就跳過。
    var widthOf = function (text) {
      return ctx.measureText ? ctx.measureText(text).width : String(text).length * 8;
    };
    var fits = function (text, x) { return x >= lastRight + 8; };
    var stamp = function (text, x) {
      var w = widthOf(text);
      ctx.fillText(text, x, y);
      lastRight = x + w;
      if (boxes) boxes.push({ text: text, x: x, w: w });
    };
    if (opts.tape) {
      const ticks = [];
      for (let m = 540; m <= opts.live.session_end_minute; m += 30) {
        if ((m-540)*spacing - lastX < 44) continue;
        const tick = String(Math.floor(m / 60)).padStart(2, '0') + (m % 60 ? ':30' : ':00');
        const tx = plot.x0 + (m - 540 + .5) * spacing;
        if (!fits(tick, tx)) continue;
        lastX = (m-540)*spacing;
        ticks.push(tick);
        stamp(tick, tx);
      }
      return ticks;
    }
    if (opts.pane === 'daily') {
      var prevMonth = null;
      for (var i = start; i < end; i++) {
        var td = String(bars[i].trade_date || '');
        var m = td.slice(0, 6);
        if (m === prevMonth && spacing < 30) continue;
        prevMonth = m;
        var x = xOf(i);
        if (x - lastX < MIN_DATE_GAP || x > plot.x1 - 30) continue;
        var dayText = spacing < 30 ? td.slice(0, 4) + '/' + td.slice(4, 6) : td.slice(4, 6) + '/' + td.slice(6);
        if (!fits(dayText, Math.max(plot.x0, x))) continue;
        stamp(dayText, Math.max(plot.x0, x));
        lastX = x;
      }
      return;
    }
    var perDay = {};
    for (var k = start; k < end; k++) perDay[bars[k].trade_date] = (perDay[bars[k].trade_date] || 0) + 1;
    var prevDay = null;
    var dayEnd = start;
    for (var j = start; j < end; j++) {
      var d = String(bars[j].trade_date || '');
      var xx = xOf(j);
      if (d !== prevDay) {
        prevDay = d;
        dayEnd = j + (perDay[d] || 1);
        var dateText = d.slice(4, 6) + '/' + d.slice(6, 8);
        var dx = Math.max(plot.x0, xx);
        if (!fits(dateText, dx)) continue;
        stamp(dateText, dx);
        lastX = xx;
        continue;
      }
      if ((perDay[d] || 0) * spacing >= 110 && xx - lastX >= MIN_DATE_GAP && xx < plot.x1 - 30) {
        var clock = bars[j].time || String(bars[j].timestamp || '').slice(11, 16);
        // 時間刻度不佔用下一個日期的位置。
        if (!fits(clock, xx) || (dayEnd < end && xx + widthOf(clock) + 8 > xOf(dayEnd))) continue;
        stamp(clock, xx);
        lastX = xx;
      }
    }
  }

  // 浮框停在價格區四角中蓋到最少 K 棒的一角，同分時取游標反側。
  function hoverCorner(x, y, w, h, price, candles) {
    const left = price.x0 + 6, right = price.x1 - w - 6, top = price.y0 + 4, bottom = price.y1 - h - 4;
    const farX = x < (price.x0 + price.x1) / 2 ? right : left;
    const farY = y < (price.y0 + price.y1) / 2 ? bottom : top;
    const nearX = farX === right ? left : right, nearY = farY === bottom ? top : bottom;
    let best = null;
    for (const [a, t] of [[farX, farY], [farX, nearY], [nearX, farY], [nearX, nearY]]) {
      const box = {x: a, y: t, w, h};
      const hits = candles.filter(c => overlap(box, c)).length + (x >= a && x <= a + w ? 1000 : 0);
      if (!best || hits < best.hits) best = {x: a, y: t, hits};
    }
    return best;
  }

  function chipHoverRows(chips, day, short, extra) {
    extra = extra || {};
    const asOf = extra.as_of || extra.chipAsOf;
    const liveBar = extra.is_live_overlay === true
      || (asOf && ymdKey(day) && ymdKey(asOf) && ymdKey(day) > ymdKey(asOf));
    const hit = liveBar ? {} : ((chips || []).find(r => ymdKey(r.date) === ymdKey(day)) || {});
    const lots = n => n == null || !Number.isFinite(Number(n)) ? '—'
      : (Number(n) > 0 ? '+' : '') + Math.round(Number(n)).toLocaleString('zh-TW');
    const vwap = liveBar ? '—' : (hit.mkt_vwap_20d == null ? '—' : fmtPx(hit.mkt_vwap_20d, false));
    const live = short
      ? ['實測(張) 外' + lots(hit.foreign_net) + ' 投' + lots(hit.trust_net) + ' 融' + lots(hit.margin_chg)]
      : ['當日實測進出（張）', '外資 ' + lots(hit.foreign_net) + '　投信 ' + lots(hit.trust_net), '融資增減 ' + lots(hit.margin_chg)];
    const reference = ['市場 20 日均價參考（非持倉成本）', vwap];
    return {rows: live.concat(short ? [reference.join(' ')] : reference), split: live.length};
  }

  function crosshair(ctx, x, y, px, b, bar, plot, price, axisW, index, capsules, candles, showBox, chip) {
    const f = v => fmtPx(v, index);
    const rows = [b.timestamp, `開 ${f(bar.o)}　高 ${f(bar.h)}`, `低 ${f(bar.l)}　收 ${f(bar.c)}`,
      [b.change_text_pct, !index && b.volume != null && '量 '+volumeText(b.volume)].filter(Boolean).join('　')];
    ctx.save();
    ctx.strokeStyle = '#CBD5E1';
    ctx.lineWidth = 1;
    ctx.setLineDash([3,4]);
    ctx.beginPath();
    ctx.moveTo(x, plot.y0); ctx.lineTo(x, plot.y1);
    ctx.moveTo(plot.x0, y); ctx.lineTo(plot.x1, y);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.font = FONT;
    ctx.textBaseline = 'middle';
    const pill = (a, t, width, text) => {
      ctx.fillStyle = C.confirm;
      ctx.fillRect(a, t, width, 18);
      ctx.fillStyle = C.bg;
      ctx.fillText(text, a+5, t+9, width-10);
    };
    const tw = ctx.measureText(b.timestamp).width+10;
    pill(Math.max(1,Math.min(plot.x1-tw,x-tw/2)),plot.y1,tw,b.timestamp);
    // 游標價位留在軸內；若相撞就用最近的空位，以細線指回原高度。
    const candidates = [y-9, plot.y0, ...capsules.flatMap(c => [c.y-19, c.y+c.h+1])];
    const tagY = candidates.filter(top => top >= plot.y0 && top+18 <= plot.y1 &&
      !capsules.some(c => c.y < top+18 && c.y+c.h > top))
      .sort((a,b)=>Math.abs(a+9-y)-Math.abs(b+9-y))[0] ?? plot.y1;
    ctx.strokeStyle = C.confirm;
    ctx.beginPath(); ctx.moveTo(plot.x1-5,y); ctx.lineTo(plot.x1,tagY+9); ctx.stroke();
    pill(plot.x1,tagY,axisW,px);
    if (!showBox) { ctx.restore(); return null; }
    if (chip) rows.push(...chip.rows);
    // 太長的列換行，不壓扁字。
    const src = rows.splice(0);
    const extraH = 12 + (chip ? 10 : 0);
    let right = plot.x1;
    const marksAt = [];
    const lay = () => {
      rows.length = marksAt.length = 0;
      src.forEach(s => { marksAt.push(rows.length); rows.push(...wrapChars(ctx, String(s ?? ''), right - plot.x0 - 32)); });
      marksAt.push(rows.length);
    };
    lay();
    // 窄圖換行後太高，就暫時借用右軸的寬度。
    if (rows.length * 19 + extraH > plot.y1 - plot.y0 - 8) { right = plot.x1 + axisW; lay(); }
    const base = marksAt[4];
    const split = chip ? marksAt[4 + chip.split] : 0;
    const w = Math.min(Math.max(...rows.map(s=>ctx.measureText(s).width))+20, right-plot.x0-12);
    const step = Math.max(14, Math.min(19, (plot.y1 - 4 - extraH) / rows.length));
    const h = rows.length*step+extraH;
    const area = { x0: plot.x0, x1: right, y0: h + 8 > price.y1 - price.y0 ? plot.y0 : price.y0,
      y1: h + 8 > price.y1 - price.y0 ? plot.y1 : price.y1 };
    let {x: a, y: t} = hoverCorner(x, y, w, h, area, candles);
    a = Math.max(plot.x0 + 2, Math.min(right - w - 2, a));
    t = Math.max(2, Math.min(plot.y1 - h - 2, t));
    ctx.fillStyle = 'rgba(11,15,23,0.62)';
    ctx.beginPath(); ctx.roundRect(a,t,w,h,7); ctx.fill(); ctx.stroke();
    rows.forEach((r,i) => {
      const layer = !chip || i < base ? 0 : i < split ? 1 : 2;
      ctx.fillStyle = i < marksAt[1] ? C.confirm : i >= marksAt[3] && i < base ? changeColor(parseFloat(b.change_text_pct)) : layer === 2 ? C.axisText : C.macro;
      ctx.fillText(r,a+8,t+16+i*step+(layer === 2 ? 10 : layer === 1 ? 5 : 0));
    });
    if (chip) {
      ctx.strokeStyle = '#475569';
      for (const [row, off] of [[base, 2], [split, 7]]) {
        ctx.beginPath(); ctx.moveTo(a+8, t+6+row*step+off); ctx.lineTo(a+w-8, t+6+row*step+off); ctx.stroke();
      }
    }
    ctx.restore();
    return {rows,x:a,y:t,w,h};
  }

  function hudExtraText(info) {
    const q = info && info.quote;
    var shape = String((info && info.shape) || '').trim();
    if (!shape || shape === '未判') shape = '';
    var vol = info && info.vol;
    if (vol == null && info && info.bar) vol = info.bar.volume;
    var vol0 = !!info && vol != null && vol !== '' && Number(vol) === 0 && !info.index;
    var mark = vol0 ? '收盤合成桶（0量）' : (shape || (q && q.naked_k_text) || '');
    return [q && q.live_date ? '即時 ' + q.price_text : '', (q && q.change_pct_text) || (info && info.pct), mark].filter(Boolean).join('  ');
  }
  function drawHud(g, title, info, sub) {
    var ctx = g.ctx;
    const narrow = g.W < 700;
    const top = HUD_H + (narrow ? 22 : 0);
    ctx.fillStyle = 'rgba(17,24,39,0.96)';
    ctx.fillRect(0, 0, g.W, top + (sub?.length || 0) * SUB_H);
    ctx.fillStyle = '#CBD5E1';
    ctx.font = '13px' + FAMILY;
    ctx.textBaseline = 'middle';
    let head = title || '', text = '';
    if (info && info.bar) {
      var b = info.bar;
      var f = function (v) { return fmtPx(v, info.index); };
      head += '  ' + String(info.ts || '');
      text = '開 ' + f(b.o) + '  高 ' + f(b.h) + '  低 ' + f(b.l) + '  收 ' + f(b.c);
      if (info.vol != null && !info.index) text += '  量 ' + volumeText(info.vol);
    }
    const q = info?.quote;
    const extra = hudExtraText(info);
    const line = narrow ? head : head + '  ' + text;
    const space = Math.min(g.W*.49,ctx.measureText(extra).width);
    ctx.fillText(line,8,14,g.W-space-24);
    if (narrow) ctx.fillText(text,8,36,g.W-16);
    ctx.fillStyle = changeColor(q?.change ?? parseFloat(info?.pct));
    if (extra) ctx.fillText(extra, Math.min(g.W-space-8,ctx.measureText(line).width+20),14,space);
    ctx.fillStyle = C.subA;
    (sub || []).forEach((row, i) => ctx.fillText(row, 8, top + 7 + i * SUB_H, g.W - 16));
    return [head,text,extra,(sub || []).join('・')].join('  ');
  }

  window.TV2Canvas = {
    volumeText,
    fmtPx,
    drawPane: drawPane,
    _overlap: overlap,
    _dedupLabelRequests: dedupLabelRequests,
    _labelDupKey: labelDupKey
  };
})();
