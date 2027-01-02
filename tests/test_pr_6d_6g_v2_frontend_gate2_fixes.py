# -*- coding: utf-8 -*-
"""PR 6D-6G：Terminal v2 前端閘門二修繕，離線 Playwright 三解析度硬測（0 外網、0 連 Render、0 寫正式庫）。"""
from __future__ import annotations

import json
import re
import threading
from collections import Counter
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from tests import test_pr_6d_6e_v2_frontend_audit_fixes as base

pytestmark = pytest.mark.render
ROOT = base.ROOT
SELF = "tests/test_pr_6d_6g_v2_frontend_gate2_fixes.py"
START_SHA = base._db_sha()
VIEWS = [(1440, 900), (390, 844), (360, 740)]
MOBILE = VIEWS[1:]
CHAIN = "電子上游-IC-封測"
GAP_NOTE = "15 分 K 量加總 12,403，為官方日量 17,750 的 69.9%；分 K 來源未含收盤集合競價，差額不補，以官方日量為準。"
COVER_NOTE = "分 K 量僅佔官方日量 69.9%，尾盤撮合未計入，慎用分 K 五／二十日量比"
OTC_REASON = "櫃買指數目前僅提供日線與波浪結構，盤中分K尚未同步"
REPORT: dict = {}
CALLS: Counter = Counter()
SCAN = {"mode": "done", "calls": 0}

NAMES = {"2330": ("台積電", 2150.0), "3596": ("智易", 226.0), "6857": ("宏碁智醫", 120.0), "3711": ("日月光投控", 511.0),
         "3259": ("鑫創", 15.6), "1260": ("富味鄉", 29.95), "7765": ("中華資安", 854.0), "0050": ("元大台灣50", 90.9),
         "TWII": ("加權指數", 38835.27), "TWOII": ("櫃買指數", 302.22)}
SEARCH = [{"symbol": s, "name": n, "norm_name": n, "market": "TWSE"} for s, (n, _p) in NAMES.items()]

# 每檔的轉折點：(距最後一根的根數, 價格, 標籤)
SHAPES = {
    "3711": [(110, 520), (28, 451, "起漲底 451.0"), (19, 619, "上軌1 619.0"), (11, 446, "下軌1 446.0"),
             (9, 560, "上軌2 560.0"), (3, 483, "下軌2 483.0"), (2, 525, "主升"), (0, 511)],
    "TWII": [(110, 49968.92, "修(0)"), (60, 37837.05, "修1"), (50, 44525.24, "修2"), (35, 35442.41, "修3"),
             (27, 40180.38, "修4"), (26, 36681.9, "修5"), (21, 42655.36, "修6"), (11, 34847.88, "修7"),
             (8, 39621.2, "a"), (3, 37208.29, "b"), (0, 38835.27)],
    "3596": [(110, 130), (60, 124.5, "(0)"), (45, 142.5, "(1)"), (26, 128.5, "(2)"), (21, 144, "(3)"),
             (18, 132, "(4)"), (3, 220, "(5)"), (2, 199.5, "(6)"), (0, 226, "(7)")],
}
LEVELS = {
    "3711": (513, 473.5, 446, [551, 567, 578, 593]),
    "TWII": (37987.42, 37987.42, 34847.88, [41916.68, 44827.04, 46899.34, 49535.43]),
    "3596": (213, 198, 190, [247.5, 275, 310]),
}


def _bar(day, stamp, px, vol=500):
    ohlc = {"o": round(px * 0.998, 2), "h": round(px * 1.004, 2), "l": round(px * 0.996, 2), "c": round(px, 2)}
    return {"trade_date": day, "timestamp": stamp, "volume": vol, "change_text_pct": "+0.5%", "ohlc_raw": ohlc, "ohlc_adj": dict(ohlc)}


def _minutes(last, per_day=5, days=13, vol=500):
    rows = []
    for k, d in enumerate(base._days(days)):
        for i in range(1 if d == "20261215" else per_day):
            m = 540 + i * (270 // per_day)
            rows.append(_bar(d, "%s %02d:%02d" % (d, m // 60, m % 60), last * (0.98 + 0.02 * k / days), vol))
    return rows


def _shaped(shape):
    days = base._days(120)
    pts = [(119 - p[0], p[1]) for p in shape]
    pts = [(0, pts[0][1])] + pts
    out = []
    for (a, pa), (b, pb) in zip(pts, pts[1:]):
        for i in range(a, b):
            out.append(_bar(days[i], days[i], pa + (pb - pa) * (i - a) / (b - a), 9000))
    out.append(_bar(days[-1], days[-1], pts[-1][1], 9000))
    return out


def _pt(bar, px, label, kind):
    return {"trade_date": bar["trade_date"], "time": bar["timestamp"], "price": px, "label": label, "kind": kind}


def _seg(layer, a, b, **extra):
    return dict({"layer": layer, "status": "confirmed", "start_point": a, "end_point": b}, **extra)


def _decorate(body, sid):
    pl, pr = body["payload"], body["presentation"]
    shape = SHAPES[sid]
    daily = pl["bars_daily"] = _shaped(shape)
    marks = [p for p in shape if len(p) == 3]
    pts = []
    for i, (back, px, label) in enumerate(marks):
        prev = marks[i - 1][1] if i else marks[1][1]
        pts.append(_pt(daily[119 - back], px, label, "TOP" if px > prev else "BOTTOM"))
    segs = [_seg("macro_wave", a, b) for a, b in zip(pts, pts[1:])]
    pl["daily_wave_pivots"] = [{"date": p["trade_date"], "price": p["price"], "label": p["label"].strip("()"),
                                "kind": "H" if p["kind"] == "TOP" else "L"} for p in pts]
    sub = [_pt(daily[110 + i], daily[110 + i]["ohlc_adj"]["c"], "②③④⑤⑥⑦⑧⑨"[i], "TOP" if i % 2 else "BOTTOM") for i in range(8)]
    segs += [_seg("subwave_60m_30m", a, b, source_tf="60m") for a, b in zip(sub, sub[1:])]
    confirm, defense, inval, targets = LEVELS[sid]
    pl["pattern_bound"] = None
    if sid == "3711":
        edges = [{"role": "上軌", "side": "upper", "start_date": daily[100]["trade_date"], "start_px": 619,
                  "end_date": daily[110]["trade_date"], "end_px": 560},
                 {"role": "下軌", "side": "lower", "start_date": daily[108]["trade_date"], "start_px": 446,
                  "end_date": daily[116]["trade_date"], "end_px": 483}]
        pl["pattern_bound"] = {"code": "TRI_SYM", "shape": "sloped", "upper_px": 560, "lower_px": 483, "neck_px": None,
                               "line_roles": ["上軌", "下軌"], "edges": edges, "confirmed": False, "missing_coords": False}
        segs += [_seg("pattern_bound", _pt(daily[100], 619, "上軌", "TOP"), _pt(daily[110], 560, "上軌", "TOP"), role="上軌"),
                 _seg("pattern_bound", _pt(daily[108], 446, "下軌", "BOTTOM"), _pt(daily[116], 483, "下軌", "BOTTOM"), role="下軌")]
    if sid == "TWII":
        pl["pattern_bound"] = {"code": "HS_BOTTOM", "shape": "flat", "upper_px": 37987.42, "lower_px": 34847.88,
                               "neck_px": 37987.42, "line_roles": ["頸線", "下緣支撐"], "missing_coords": False}
    pl["overlay_segments"] = segs
    lo, hi = min(p[1] for p in shape[-6:]), max(p[1] for p in shape[-6:])
    pl["fib"] = {"anchor_low_px": lo, "anchor_high_px": hi, "anchor_low_date": daily[93]["trade_date"],
                 "anchor_high_date": daily[116]["trade_date"],
                 "ratios": {k: round(hi - (hi - lo) * float(k), 2) for k in ("0.382", "0.500", "0.786")}}
    pr["overlays"] = {"averages": {"adj": {"ma5": [b["ohlc_adj"]["c"] for b in daily]}},
                      "fib_zones": [{"low": lo, "high": lo * 1.01}, {"low": hi * 0.99, "high": hi}]}
    pr["three_lines"] = {"rows": [{"key": k, "label": n, "px_text": str(v), "px_adj": v, "px_raw": v}
                                  for k, n, v in (("confirm", "確認", confirm), ("defense", "防守", defense), ("invalidation", "失效", inval))]}
    pr["targets_view"]["rows"] = [{"label": "目標%d" % (i + 1), "px_text": str(t), "target_px": t, "status": "open"}
                                  for i, t in enumerate(targets)]
    pr["primary_target_px"], pr["primary_target_text"] = targets[0], "目標1 %s" % targets[0]
    pl["levels"] = {"confirm_px": confirm, "defense_px": defense, "invalidation_px": inval,
                    "targets": [{"target_px": t, "status": "open"} for t in targets]}
    pl["watching_view"] = {"rr1": 0.71, "defense_px": defense, "confirm_px": confirm}
    pl["holding_view"] = {"short_defense_px": defense, "swing_invalidation_px": inval}


def _payload(sid, tf):
    name, last = NAMES.get(sid, ("測試股", 100.0))
    body = base._payload(sid if sid in ("TWII", "TWOII", "0050") else "2330")
    pl, pr = body["payload"], body["presentation"]
    meta = pl["meta"]
    body.update(symbol=sid, tf=tf)
    meta["name"] = name
    pr["header"].update(symbol=sid, name=name, price_text=str(last), price_raw=last)
    if body["industry_context"]:
        body["sector_canonical"] = CHAIN
        body["industry_context"].update(chain=CHAIN, sector_canonical=CHAIN, flow_state_zh="一般／降溫")
    pl["bars_daily"] = base._bars(last)
    pl["bars_60m"], pl["bars_30m"], pl["bars_15m"] = _minutes(last), _minutes(last, 9), _minutes(last, 18)
    info = meta["intraday_availability"] = {"intraday_vol_sum": 12403, "minute_completeness": {"incomplete": False}}
    if sid in SHAPES:
        _decorate(body, sid)
    if sid == "2330":
        info["vol_15m_gap_note"] = GAP_NOTE
        pr["health_warnings"] = [{"code": "intraday_vol_unreliable", "text": COVER_NOTE}]
    if sid == "TWII":
        info["intraday_vol_sum"] = 0
        pl["bars_60m"] = _minutes(last, vol=0)
        pr["health_warnings"] = [{"code": "intraday_vol_unreliable", "text": "分 K 量僅佔官方日量 0.0%，尾盤撮合未計入"}]
    if sid in ("TWOII", "0050", "1260"):
        meta.update(subwave_tf=None, subwave_downgrade_reason="no_minute_bars")
        pr["status_cells"] = [{"key": "mtf", "label": "日/分K共振", "value": "缺分K"}]
        pl["bars_15m"] = []
    if sid == "TWOII":
        body["intraday_reason"] = OTC_REASON
        pl["bars_60m"], pl["bars_30m"] = [], []
        info["intraday_vol_sum"] = None
        pr["health_warnings"] = [{"code": "intraday_missing", "text": "分 K 缺資料，不以日 K 充數"}]
    if sid == "0050":
        pl["bars_60m"], pl["bars_30m"] = _minutes(last, days=1), _minutes(last, 9, days=1)
        info.update(intraday_vol_sum=None, minute_completeness={"incomplete": True, "count_15m": 0, "count_60m": 0,
                                                               "note": "minute_bars 沒有 15 分列。"})
        pr["health_warnings"] = [{"code": "intraday_vol_unreliable", "text": "分 K 量缺，不計算覆蓋比"}]
    if sid == "1260":
        body["intraday_status"] = "unavailable_frozen"
        meta["is_liquidity_frozen"] = True
        pl["bars_60m"], pl["bars_30m"] = [], []
        info.update(intraday_vol_sum=None, minute_completeness={"incomplete": True, "count_15m": 0})
        pr["health_warnings"] = [{"code": "intraday_vol_unreliable", "text": "興櫃或凍結標的不使用分 K 量比"}]
    if CALLS[sid] == 1:
        if sid == "4101":
            body["industry_context"]["flow_state_zh"] = "資金狀態計算中"
        if sid == "4102":
            body["chip_context"]["timed_out"] = True
        if sid == "4103":
            body["chip_context"] = None
            body["event_badges"] = []
    return body


def _scanner():
    SCAN["calls"] += 1
    mode = SCAN["mode"]
    row = {"symbol": "2330", "name": "台積電", "match_score": 80, "close_px": 136, "defense_px": 119.5,
           "invalidation_px": 108.5, "confirm_px": 131}
    body = {"ok": True, "status": "ready", "as_of_date": "20261231", "tab_labels": [{"code": "WAVE_2_TO_3", "label": "2轉3"}],
            "tabs": {"WAVE_2_TO_3": [row, dict(row), dict(row, symbol="3596", name="智易")]}, "exhaust_warnings": []}
    if mode == "computing":
        return dict(body, status="computing", tabs={}, computing_eta_s=8)
    stale = mode == "stuck" or (mode == "stale" and SCAN["calls"] < 2)
    disp = {"symbol": "3259", "name": "鑫創", "close_px": 15.6, "defense_px": None, "invalidation_px": None,
            "confirm_px": None, "primary_code": None}
    body["rotation_unfired_meta"] = {"verified_days": 488} if stale else {"verified_days": 488, "levels_source": "chart_payload_v2"}
    body["rotation_unfired"] = [] if stale else [dict(row, symbol="3711", name="日月光投控")] * 2
    body["disposition_watchlist"] = [disp] if stale else [dict(disp, defense_px=11.4, invalidation_px=11.4, primary_code="BOX")]
    return body


class Handler(base.Handler):
    def do_GET(self):
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)
        sid = (qs.get("symbol") or ["2330"])[0].upper()
        if path == "/api/v2/chart-payload":
            CALLS[sid] += 1
            return self._send(200, _payload(sid, (qs.get("tf") or ["60m"])[0]))
        if path == "/api/v2/symbols":
            return self._send(200, {"items": SEARCH, "meta": {"sounds": {}}})
        if path == "/api/v2/symbol-search":
            q = (qs.get("q") or [""])[0]
            hits = [r for r in SEARCH if q in r["symbol"] + r["name"]]
            if q == "智":
                hits = [r for r in SEARCH if r["symbol"] in ("6857", "3711")]
            if q == "智易":
                hits = [r for r in SEARCH if r["symbol"] in ("3596", "6857", "3711")]
            return self._send(200, {"items": hits})
        if path == "/api/v2/scanner":
            return self._send(200, _scanner())
        if path == "/api/v2/watchlist-quotes":
            ids = (qs.get("symbols") or [""])[0].split(",")
            return self._send(200, {"ok": True, "skip_polling": True, "quotes": [
                {"symbol": s, "price": 136, "change_pct_text": "+1.0%", "confirm_px": 131, "defense_px": 119.5} for s in ids if s]})
        if path == "/api/v2/sector-members":
            return self._send(200, {"ok": True, "sector_canonical": CHAIN, "member_count": 2, "members": [
                {"symbol": "3001", "name": "小量股", "close": 50, "chg_pct": 1.0, "turnover": 3.2e6},
                {"symbol": "3002", "name": "無價股", "close": None, "chg_pct": None, "turnover": None}]})
        return super().do_GET()


@pytest.fixture(scope="module")
def env():
    from playwright.sync_api import sync_playwright
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    root = "http://127.0.0.1:%d" % httpd.server_address[1]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        errors = []
        live = []

        def open_page(sid, w=1440, h=900, query="", init=None):
            while live:
                live.pop().close()
            mobile = w < 768
            ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile)
            live.append(ctx)
            ctx.route("**/*", lambda route: route.continue_() if route.request.url.startswith(root) else route.abort())
            if init:
                ctx.add_init_script(init)
            page = ctx.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"{root}/terminal-v2/{sid}{query}", wait_until="domcontentloaded", timeout=30000)
            _ready(page, sid)
            return page

        try:
            yield open_page
            assert not errors, errors
        finally:
            browser.close()
            httpd.shutdown()
            httpd.server_close()
            print("\nTV2_6D6G_REPORT " + json.dumps(REPORT, ensure_ascii=False))


def _ready(page, sid, tf=None):
    page.wait_for_function("([s, t]) => window.__tv2Ready && window.__tv2Ready.symbol === s && (!t || window.__tv2Ready.tf === t)",
                           arg=[sid, tf], timeout=20000)
    page.wait_for_timeout(150)


def _go(page, sid):
    page.fill("#search", sid)
    page.keyboard.press("Enter")
    _ready(page, sid)


def _tf(page, tf):
    mobile = page.viewport_size["width"] < 768
    if mobile:
        page.locator('#pane-switch [data-pane="minute"]').click()
        page.locator(f'#m-tf [data-mtf="{tf}"]').click()
    else:
        page.locator(f'#seg-tf [data-tf="{tf}"]').click()
    _ready(page, page.evaluate("location.pathname.split('/').pop()"), tf)


def _all_layers(page):
    page.evaluate("() => document.querySelectorAll('#seg-layers [data-layer]:not(.active)').forEach(b => b.click())")
    page.wait_for_timeout(200)


def _pane(page, name="daily"):
    return page.evaluate("""(n) => { const d = window.__tv2Layout[n]; return {status: d.status, note: d.note || '', hud: d.hud,
      W: d.W, H: d.H, price: d.price, labels: d.labels, pins: d.pins, caps: d.capsules, dropped: d.dropped,
      overlaps: d.labelOverlaps, bound: d.boundLines || [], rails: d.railEdges || [], times: d.timeBoxes || []}; }""", name)


MENU_JS = """() => { const m = document.getElementById('matches'), i = document.getElementById('search');
  return {hidden: m.hidden, n: m.querySelectorAll('button').length, focused: document.activeElement === i, value: i.value,
          path: location.pathname, wave: document.getElementById('page-wave').classList.contains('active')}; }"""


@pytest.mark.parametrize("w,h", MOBILE)
def test_01_mobile_search_first_row_clickable(env, w, h):
    page = env("2330", w, h)
    for idx, sid in enumerate(("3596", "6857", "3711")):
        page.locator("#search").tap()
        page.fill("#search", "智易")
        page.wait_for_selector("#match-2")
        hit = page.evaluate("""(i) => { const b = document.getElementById('match-' + i), r = b.getBoundingClientRect();
          const x = r.left + r.width / 2, y = r.top + r.height / 2;
          return {x, y, ok: b.contains(document.elementFromPoint(x, y))}; }""", idx)
        assert hit["ok"], hit
        page.touchscreen.tap(hit["x"], hit["y"])
        _ready(page, sid)
        m = page.evaluate(MENU_JS)
        assert m["hidden"] and m["wave"] and m["path"] == "/terminal-v2/" + sid, m
    REPORT[f"search_{w}"] = "第1/2/3筆皆切股成功"


# 記錄畫布上型態色的線段。
TRACE = """(() => { const P = CanvasRenderingContext2D.prototype; window.__segs = []; let at = null;
  const mv = P.moveTo, ln = P.lineTo;
  P.moveTo = function (x, y) { at = [x, y]; return mv.call(this, x, y); };
  P.lineTo = function (x, y) { if (at && String(this.strokeStyle).toLowerCase() === '#a78bfa') window.__segs.push([...at, x, y]);
    at = [x, y]; return ln.call(this, x, y); }; })()"""


def test_02_sloped_rails_have_no_extra_flat_lines(env):
    page = env("3711", init=TRACE)
    page.evaluate("window.__segs = []")
    _all_layers(page)
    segs = page.evaluate("window.__segs")
    flat = [s for s in segs if abs(s[1] - s[3]) < 0.5]
    assert segs and not flat, segs
    d = _pane(page)
    assert d["bound"] == [] and [(r["role"], r["to"]) for r in d["rails"]] == [("上軌", 560), ("下軌", 483)]
    texts = [l["text"] for l in d["labels"]]
    assert sorted(t for t in texts if "軌" in t) == ["上軌 560", "下軌 483"], texts
    assert sum(t.startswith("主升") for t in texts) == 1 and sum(t.startswith("起漲底") for t in texts) == 1, texts
    REPORT["rails"] = {"flat": len(flat), "sloped": len(d["rails"]), "labels": [t for t in texts if "軌" in t]}
    other = env("TWII", init=TRACE)
    assert len(_pane(other)["bound"]) == 2
    assert any(abs(s[1] - s[3]) < 0.5 for s in other.evaluate("window.__segs"))


@pytest.mark.parametrize("sid", ["4101", "4102", "4103"])
def test_03_partial_response_is_not_cached(env, sid):
    CALLS[sid] = 0
    page = env(sid)
    shown = "() => [document.getElementById('industry-ctx-sum').textContent, document.getElementById('chip-ctx').hidden]"
    first = page.evaluate(shown)
    if sid == "4101":
        assert "資金狀態計算中" in first[0]
    if sid == "4103":
        assert first[1]
    _go(page, "2330")
    _go(page, sid)
    assert CALLS[sid] == 2
    second = page.evaluate(shown)
    assert "一般／降溫" in second[0] and not second[1], second
    _go(page, "2330")
    _go(page, sid)
    assert CALLS[sid] == 2, "完整回應仍應留在快取"
    REPORT[f"cache_{sid}"] = CALLS[sid]


NOTE_JS = """() => { const n = document.getElementById('minute-note'), c = document.querySelector('.vol-cover-warn');
  return {text: n.hidden ? '' : n.textContent, cover: !!c && getComputedStyle(c).display !== 'none',
          card: document.getElementById('card3').textContent}; }"""


@pytest.mark.parametrize("w,h", [(1440, 900), (360, 740)])
def test_04_minute_gap_note_and_honest_empty_states(env, w, h):
    page = env("2330", w, h)
    before = _pane(page)["H"]
    assert page.evaluate(NOTE_JS)["text"] == ""
    _tf(page, "15m")
    n = page.evaluate(NOTE_JS)
    assert n["text"] == GAP_NOTE and not n["cover"], n
    if w > 768:
        assert abs(_pane(page)["H"] - before) <= 2
    _tf(page, "intraday")
    m = _pane(page, "minute")
    assert m["status"] == "unavailable" and m["note"] == "尚無分時資料" and "0量" not in m["hud"], m
    assert page.evaluate(NOTE_JS)["text"] == ""

    page = env("TWOII", w, h)
    assert OTC_REASON in page.evaluate(NOTE_JS)["card"]
    for tf in ("60m", "15m", "intraday"):
        _tf(page, tf)
        m = _pane(page, "minute")
        assert m["note"] == OTC_REASON and "0量" not in m["hud"] and "缺" not in m["hud"], m

    page = env("1260", w, h)
    assert "興櫃或凍結標的不使用分 K 量比" in page.evaluate(NOTE_JS)["card"]
    for tf in ("15m", "intraday"):
        _tf(page, tf)
        m = _pane(page, "minute")
        assert m["note"] == "凍結或興櫃：無分 K 來源" and "0量" not in m["hud"], m

    page = env("0050", w, h)
    card = page.evaluate(NOTE_JS)["card"]
    assert "缺分K" not in card and "量缺" not in card and "本次未判" in card, card
    _tf(page, "60m")
    m = _pane(page, "minute")
    assert m["status"] == "ok" and "缺分K" not in m["hud"] and "沒有 15 分 K" in m["hud"], m
    _tf(page, "15m")
    m = _pane(page, "minute")
    assert "沒有 15 分 K" in m["note"] and "minute_bars" not in m["note"], m

    page = env("TWII", w, h)
    assert "0.0%" not in page.evaluate(NOTE_JS)["card"]
    assert "0量" not in _pane(page, "minute")["hud"]
    REPORT[f"minute_{w}"] = "ok"


# 把 3 秒輪詢縮短，測試不必真的等。
FAST = """(() => { const t = window.setTimeout; window.setTimeout = (f, ms, ...a) => t(f, ms === 3000 || ms === 2500 ? 120 : ms, ...a); })()"""
ROWS_JS = "() => [...document.querySelectorAll('#drawer-list .stock-row')].map(r => r.dataset.symbol)"


def _scan(env, mode, w=1440, h=900):
    SCAN.update(mode=mode, calls=0)
    page = env("2330", w, h, init=FAST)
    page.locator("#btn-scanner").click()
    page.wait_for_selector("#strategies button")
    return page


def _tab(page, text):
    page.locator("#strategies button", has_text=text).click()


def test_05_scanner_polling_and_dedup(env):
    page = _scan(env, "stale")
    assert page.evaluate(ROWS_JS) == ["2330", "3596"]
    page.wait_for_function("() => document.querySelector('#drawer-list .stock-row').dataset.sig")
    row = page.text_content("#drawer-list .stock-row")
    assert row.count("119.5") == 1 and "防 119.5" not in row, row
    _tab(page, "末段耗盡警戒")
    assert SCAN["calls"] == 1, "切頁籤不重抓"
    _tab(page, "輪動未噴")
    assert "選股價位更新中…" in page.text_content("#drawer")
    page.wait_for_selector('#drawer-list .stock-row[data-symbol="3711"]')
    assert page.evaluate(ROWS_JS) == ["3711"] and "更新中" not in page.text_content("#drawer-info")

    page = _scan(env, "stale")
    _tab(page, "處置觀察")
    assert "選股價位更新中…" in page.text_content("#drawer-info")
    page.wait_for_function("() => document.getElementById('drawer-list').textContent.includes('11.4')")

    page = _scan(env, "stuck")
    _tab(page, "輪動未噴")
    page.wait_for_function("() => document.getElementById('drawer-info').textContent.includes('仍在更新')", timeout=10000)
    page.wait_for_timeout(400)
    assert SCAN["calls"] == 9, SCAN
    capped = SCAN["calls"] - 1

    for mode, tab in (("stuck", "輪動未噴"), ("computing", None)):
        page = _scan(env, mode)
        if tab:
            _tab(page, tab)
        assert "選股價位更新中…" in page.text_content("#drawer")
        page.evaluate("document.getElementById('drawer-close').click()")
        stopped = SCAN["calls"]
        page.wait_for_timeout(500)
        assert SCAN["calls"] == stopped
    REPORT["scan"] = {"poll_cap": capped, "after_close": 0, "dup": 0}

    page = _scan(env, "done", 360, 740)
    page.wait_for_selector(".lv-bit")
    lines = page.evaluate("() => [...document.querySelectorAll('.lv-bit')].map(b => b.getBoundingClientRect().height)")
    assert lines and max(lines) < 28, lines


KEY_TEXT = {"3711": ["上軌 560", "下軌 483", "起漲底", "主升"], "TWII": ["頸線", "下緣支撐", "a ", "b "],
            "3596": ["(%d)" % i for i in range(8)]}


@pytest.mark.parametrize("w,h", VIEWS)
@pytest.mark.parametrize("sid", ["3711", "TWII", "3596"])
def test_06_key_labels_kept_without_overlap(env, sid, w, h):
    page = env(sid, w, h)
    _all_layers(page)
    d = _pane(page)
    labels = d["labels"]
    rects = labels + d["pins"]
    hits = sum(base._hit(a, b) for i, a in enumerate(labels) for b in rects[i + 1:])
    assert hits == 0 and d["overlaps"] == 0, rects
    assert d["dropped"]["key"] == [], d["dropped"]
    side = [c["text"] for c in d["caps"]] + [p["text"] for p in d["pins"]]
    for word in ("確認", "防守", "失效", "目標1"):
        assert any(word in t for t in side), (word, side)
    texts = [l["text"] for l in labels]
    for word in KEY_TEXT[sid]:
        assert sum(t.startswith(word) for t in texts) == 1, (word, texts)
    assert not any(re.fullmatch(r"\d|修\d|[ab]", t) for t in texts), texts
    REPORT[f"labels_{sid}_{w}"] = {"n": len(labels), "key_skip": 0, "overlap": hits, "rest_skip": d["dropped"]["labels"],
                                   "H": d["H"], "priceH": round(d["price"]["y1"] - d["price"]["y0"])}


@pytest.mark.parametrize("w,h", VIEWS)
def test_07_minute_dates_and_hover_box(env, w, h):
    page = env("3259", w, h)
    for sid in ("3259", "TWII"):
        if sid == "TWII":
            _go(page, sid)
        for fx, fy in ((0.05, 0.05), (0.95, 0.95), (0.5, 0.5), (0.95, 0.05)):
            box = page.evaluate("""([fx, fy]) => { const d = window.__tv2Layout.daily, p = d.price;
              d.hover(p.x0 + (d.visible.width - 2) * fx, null, p.y0 + (p.y1 - p.y0) * fy);
              const c = document.querySelector('#pane-daily .layer-hud').getContext('2d');
              c.font = 'bold 13px -apple-system, BlinkMacSystemFont, "PingFang TC", "Noto Sans TC", sans-serif';
              return Object.assign({W: d.W, H: d.H, widest: Math.max(...d.cursor.rows.map(r => c.measureText(r).width))}, d.cursor); }""",
                                [fx, fy])
            assert box["x"] >= 0 and box["y"] >= 0 and box["x"] + box["w"] <= box["W"] and box["y"] + box["h"] <= box["H"], box
            assert box["widest"] <= box["w"] - 8, box
    _go(page, "3259")
    counts = {}
    for tf in ("60m", "30m", "15m"):
        _tf(page, tf)
        times = _pane(page, "minute")["times"]
        assert len(times) >= 2, times
        gaps = [b["x"] - (a["x"] + a["w"]) for a, b in zip(times, times[1:])]
        assert min(gaps) >= 8, times
        counts[tf] = len(times)
    REPORT[f"dates_{w}"] = {"ticks": counts, "overlap": 0, "hover_out": 0}


def test_08_ime_enter_and_history(env):
    page = env("2330")
    page.focus("#search")
    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.imeSetComposition", {"text": "ㄓ", "selectionStart": 1, "selectionEnd": 1})
    cdp.send("Input.imeSetComposition", {"text": "智易", "selectionStart": 2, "selectionEnd": 2})
    page.wait_for_selector("#match-0")
    cdp.send("Input.insertText", {"text": "智易"})
    page.wait_for_selector("#match-2")
    page.keyboard.press("Enter")
    _ready(page, "3596")
    m = page.evaluate(MENU_JS)
    assert m["hidden"] and m["n"] == 0 and not m["focused"] and m["value"] == "", m

    # 多筆結果、沒有完全同名時，一次 Enter 就選第一筆。
    page.fill("#search", "智")
    page.wait_for_selector("#match-1")
    page.keyboard.press("Enter")
    _ready(page, "6857")

    # 下拉還沒回來就按 Enter，之後不得殘留。
    page.fill("#search", "3711")
    page.keyboard.press("Enter")
    _ready(page, "3711")
    page.wait_for_timeout(300)
    m = page.evaluate(MENU_JS)
    assert m["hidden"] and m["n"] == 0 and m["path"] == "/terminal-v2/3711", m

    length = page.evaluate("history.length")
    _go(page, "3711")
    assert page.evaluate("history.length") == length
    page.evaluate("window.__same = 1; history.back()")
    _ready(page, "6857")
    page.evaluate("history.back()")
    _ready(page, "3596")
    page.evaluate("history.forward()")
    _ready(page, "6857")
    assert page.evaluate("window.__same") == 1 and page.text_content("#hdr-symbol") == "6857"
    REPORT["ime_history"] = "IME 下拉出現、Enter 收合、上一頁 6857→3596、下一頁 6857"


@pytest.mark.parametrize("w,h", MOBILE)
@pytest.mark.parametrize("sid", ["7765", "0050"])
def test_09_narrow_topbar_clock_and_tables(env, sid, w, h):
    page = env(sid, w, h)
    m = page.evaluate("""() => { const g = id => document.getElementById(id), r = id => g(id).getBoundingClientRect();
      const s = g('search'), c = document.createElement('canvas').getContext('2d'), cs = getComputedStyle(s);
      c.font = getComputedStyle(s, '::placeholder').fontSize + ' ' + cs.fontFamily;
      return {scrollW: document.documentElement.scrollWidth, starW: r('star').width, starH: r('star').height,
        gapR: r('btn-scanner').left - r('star').right, gapL: r('star').left - r('hdr-chain').right,
        nameClip: g('hdr-name').scrollWidth - g('hdr-name').clientWidth, name: g('hdr-name').textContent,
        hintFit: c.measureText(s.placeholder).width <= s.clientWidth - 6, clock: g('hdr-clock').textContent,
        paneH: r('panes').height, paneBottom: r('panes').bottom}; }""")
    assert m["scrollW"] <= w and m["starW"] >= 34 and m["starH"] >= 36, m
    assert m["gapR"] >= 6 and m["gapL"] >= 2, m
    assert m["name"] == NAMES[sid][0] and m["nameClip"] <= 1 and m["hintFit"], m
    today = datetime.now(timezone(timedelta(hours=8)))
    days = {(today + timedelta(minutes=k)).strftime("%m/%d") for k in (-2, 0, 2)}
    assert re.fullmatch(r"台北 \d\d/\d\d \d\d:\d\d:\d\d", m["clock"]) and m["clock"][3:8] in days, m
    assert m["paneH"] >= 260 and m["paneBottom"] <= h + 2, m
    page.evaluate("window.scrollTo(0, 600)")
    page.wait_for_timeout(100)
    seam = page.evaluate("document.getElementById('m-pages').getBoundingClientRect().top - document.getElementById('topbar').getBoundingClientRect().bottom")
    assert abs(seam) <= 1, seam
    page.evaluate("window.scrollTo(0, 0)")
    if sid == "7765":
        page.locator("#hdr-chain").click()
        page.wait_for_selector(".sector-row")
        rows = page.inner_text("#sector-list")
        assert "320萬" in rows and "0億" not in rows and "暫無報價" in rows and "—" not in rows, rows
        page.locator("#sector-close").click()
        page.locator('#m-pages [data-page="river"]').click()
        page.wait_for_selector("#river-official table")
        over = page.evaluate("""() => { const b = document.getElementById('river-official');
          return [b.scrollWidth - b.clientWidth, b.querySelector('th:last-child').getBoundingClientRect().right - innerWidth]; }""")
        assert max(over) <= 1, over
    REPORT[f"top_{sid}_{w}"] = {k: (round(v) if isinstance(v, float) else v) for k, v in m.items()}


def test_10_discipline_and_anti_patch():
    src = {n: (ROOT / n).read_text(encoding="utf-8") for n in base.FRONT_FILES}
    html, css, app, canvas = (src[n] for n in base.FRONT_FILES)
    for name, text in src.items():
        for word in base.BANNED + ("outerHTML", "R/R", "fuse_end", "16:30", "primary_code =", "rr_ratio ="):
            assert word not in text, f"{name}: {word}"
        assert not re.findall(r"""['"`][0-9]{4}['"`]""", text), name
    assert html.count("?v=20270102c") == 2 and "20270102b" not in html
    assert "#topbar:has(#matches:not([hidden]))" in css and "min-width: 28px; width: 28px" not in css
    for gone in ("submitSearch.armed", "grab('day') + '/' + grab('month')", "input.onblur = () => setTimeout(close, 150)",
                 "if ((rows || []).length > 1) return paint(rows);", "live.intraday_note || d.intraday_reason"):
        assert gone not in app, gone
    for gone in ("if (x < plot.x0 + 60) return;", "var vol0 = Number(vol) === 0;", "layer === 1 ? 5 : 0),w-16)"):
        assert gone not in canvas, gone
    assert not re.search(r"""["'][0-9a-f]{64}["']""", (ROOT / SELF).read_text(encoding="utf-8"))
    assert base._db_sha() == START_SHA

    # 淺克隆沒有 origin/main 或共同祖先時略過範圍比對；只在新增本檔的這一棒檢查。
    if base._git("rev-parse", "--verify", "--quiet", "origin/main") is None:
        return
    committed = base._git("diff", "--name-only", "origin/main...HEAD")
    if committed is None:
        return
    added = set((base._git("diff", "--name-only", "--diff-filter=A", "origin/main") or "").splitlines())
    added |= set((base._git("ls-files", "--others", "--exclude-standard", "tests") or "").splitlines())
    if SELF not in added:
        return
    # 其他測試執行時會改寫 docs/expert_notes，未提交的這類變動不算；已提交的一律檢查。
    dirty = {n for n in (base._git("-c", "core.quotepath=off", "diff", "--name-only", "HEAD") or "").splitlines()
             if not n.startswith("docs/expert_notes/")}
    names = set(committed.splitlines()) | dirty
    prod = {n for n in names if not n.startswith("tests/")}
    assert prod <= set(base.FRONT_FILES), prod
    assert not any(n.endswith(".py") for n in prod)
    assert not prod & set(base.LEAVE_ZERO)
