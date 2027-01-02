# -*- coding: utf-8 -*-
"""PR 6D-6A：真實離線 Playwright 三解析度硬測（0 外網、0 連 Render、0 寫正式庫）。"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

pytestmark = pytest.mark.render
ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
PROD_DB = ROOT / "data" / "wayne_market.db"


def _sha256(path: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# 以測試開始時的雜湊為準，不寫死特定資料庫版本。
START_DB = _sha256(PROD_DB) if PROD_DB.is_file() else ''


def _bars(n=80, last=65.5):
    rows = []
    for i in range(n):
        d = 20250901 + i
        px = last - (n - 1 - i) * 0.2
        ohlc = {"o": round(px - 0.3, 2), "h": round(px + 0.8, 2), "l": round(px - 0.9, 2), "c": round(px, 2)}
        rows.append({
            "trade_date": str(d), "timestamp": str(d) + " 13:30", "volume": 12000 + i,
            "ohlc_raw": ohlc, "ohlc_adj": dict(ohlc),
        })
    return rows


def _minutes(n=40, last=65.5):
    rows = []
    for i in range(n):
        px = last - (n - 1 - i) * 0.05
        ohlc = {"o": round(px - 0.1, 2), "h": round(px + 0.2, 2), "l": round(px - 0.2, 2), "c": round(px, 2)}
        ts = "20251231 09:%02d" % (i % 60)
        rows.append({
            "trade_date": "20251231", "timestamp": ts, "volume": 300 + i,
            "ohlc_raw": ohlc, "ohlc_adj": dict(ohlc),
        })
    return rows


def _payload(sid, is_etf=False, rr=0.6):
    daily = _bars()
    minutes = _minutes()
    last = daily[-1]["ohlc_adj"]["c"]
    pivots = [
        {"date": daily[-3]["trade_date"], "price": 65.5, "label": "左腳 65.5", "kind": "L", "idx": len(daily) - 3},
        {"date": daily[-3]["trade_date"], "price": 65.499, "label": "左腳 65.5", "kind": "L", "idx": len(daily) - 3},
        {"date": daily[-8]["trade_date"], "price": 62.0, "label": "起點", "kind": "L", "idx": len(daily) - 8},
    ]
    return {
        "ok": True, "symbol": sid, "tf": "60m", "as_of": "20251231", "as_of_date": "20251231",
        "intraday_status": "ok",
        "industry_context": {"chain": "電子下游", "wash_dish_warning": True},
        "event_badges": ["高檔量能"],
        "payload": {
            "meta": {"name": sid + "測", "is_etf": is_etf, "is_liquidity_frozen": False, "subwave_tf": "30m"},
            "verdict": {"primary_code": "WAVE_2_TO_3", "primary_name_zh": "2轉3", "direction": "bull"},
            "watching_view": {"rr1": rr, "rr_warning": False, "defense_px": 60, "confirm_px": 70, "launch_allowed": True},
            "holding_view": {},
            "bars_daily": daily, "bars_60m": minutes, "bars_30m": minutes, "bars_15m": minutes,
            "overlay_segments": [],
            "daily_wave_pivots": pivots,
            "levels": {"defense_px": 60.0, "invalidation_px": 58.0, "confirm_px": 70.0,
                       "targets": [{"target_px": 80.0, "label": "目標1", "px_text": "80", "status": "open"}]},
        },
        "presentation": {
            "header": {
                "symbol": sid, "name": sid + "測", "as_of_date": "20251231",
                "price_text": str(last), "price_raw": last, "change_text": "+0.5",
                "change_pct_text": "+0.8%", "volume": 18000, "is_index": False, "badges": [],
            },
            "three_lines": {"rows": [
                {"key": "confirm", "label": "確認", "px_text": "70", "px_adj": 70, "px_raw": 70, "distance_text": "+6.9%"},
                {"key": "defense", "label": "防守", "px_text": "60", "px_adj": 60, "px_raw": 60, "distance_text": "-8.4%"},
                {"key": "invalidation", "label": "失效", "px_text": "58", "px_adj": 58, "px_raw": 58, "distance_text": "-11.5%"},
            ]},
            "targets_view": {"rows": [
                {"label": "目標1", "px_text": "80", "target_px": 80.0, "status": "open"}
            ]},
            "primary_target_px": 80.0, "primary_target_text": "目標1：80",
            "discipline_1line": {"level": "action", "text": "守住 60 觀察 70"},
            "subwave_15m_trim_observation": False,
            "quick_read": {"text": "守住防守觀察確認"},
            "why_chain": {"summary_short": "守住 60 觀察 70", "items": []},
            "conditional_scenarios": {"lines": ["守住 60 → 觀察 70"]},
            "scenario_tones": ["up"],
            "status_cells": [],
            "health_warnings": [],
            "ranges": {},
            "support_ladder": [],
        },
    }


class MockState:
    delay_ms = 0
    chart_503_once = False
    counts = None

    def reset(self):
        self.delay_ms = 0
        self.chart_503_once = False
        self.counts = {"chart-payload": 0, "valuation": 0, "symbols": 0, "market-overview": 0}


STATE = MockState()
STATE.reset()


def _json(handler, code, obj):
    raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        if path.startswith("/terminal-v2/static/"):
            name = path.split("/")[-1].split("?")[0]
            fp = STATIC / name
            data = fp.read_bytes()
            ctype = "text/css" if name.endswith(".css") else "application/javascript; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path.startswith("/terminal-v2"):
            sid = path[len("/terminal-v2"):].strip("/") or "2330"
            html = (STATIC / "terminal_v2.html").read_text(encoding="utf-8").replace("__SID__", sid.split("?")[0] or "2330")
            raw = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if path == "/api/v2/chart-payload":
            STATE.counts["chart-payload"] += 1
            if STATE.chart_503_once:
                STATE.chart_503_once = False
                return _json(self, 503, {"error": "busy_timeout"})
            if STATE.delay_ms:
                time.sleep(STATE.delay_ms / 1000.0)
            sid = (qs.get("symbol") or ["2330"])[0].upper()
            etf = sid == "0050"
            return _json(self, 200, _payload(sid, is_etf=etf, rr=1.2 if etf else 0.6))
        if path == "/api/v2/valuation":
            STATE.counts["valuation"] += 1
            sid = (qs.get("symbol") or ["2330"])[0].upper()
            return _json(self, 200, {
                "ok": True, "symbol": sid, "is_etf": sid == "0050",
                "ttm_rev_per_share": 0 if sid == "0050" else 12.3,
                "shown_pe": 0 if sid == "0050" else 18.2, "shown_ps": 1.1,
                "official_valuation": {"pe": None, "pb": 2.1, "dividend_yield": None, "source": "twse"},
                "river": [{"px": 60, "close": 60}, {"px": 66, "close": 66}], "price": 65.5,
            })
        if path == "/api/v2/symbols":
            STATE.counts["symbols"] += 1
            return _json(self, 200, {"items": [
                {"symbol": "2330", "name": "台積電", "market": "TWSE", "norm_name": "台積電"},
                {"symbol": "9945", "name": "潤泰新", "market": "TWSE", "norm_name": "潤泰新"},
                {"symbol": "0050", "name": "元大台灣50", "market": "TWSE", "norm_name": "元大台灣50"},
            ], "meta": {"sounds": {}}})
        if path == "/api/v2/market-overview":
            STATE.counts["market-overview"] += 1
            return _json(self, 200, {"ok": True, "macro_regime": "risk_off", "indices": []})
        if path == "/api/v2/symbol-search":
            q = (qs.get("q") or [""])[0]
            items = [r for r in [
                {"symbol": "2330", "name": "台積電", "market": "TWSE", "norm_name": "台積電"},
                {"symbol": "9945", "name": "潤泰新", "market": "TWSE", "norm_name": "潤泰新"},
                {"symbol": "0050", "name": "元大台灣50", "market": "TWSE", "norm_name": "元大台灣50"},
            ] if q.replace(" ", "") in (r["symbol"] + r["name"])]
            return _json(self, 200, {"items": items})
        if path == "/api/v2/sector-heatmap":
            return _json(self, 200, {
                "ok": True, "as_of": "20251231", "source": "table", "macro_regime": "risk_off",
                "default_tab": "safe_haven",
                "counts": {"buildup": 0, "ignite": 1, "safe_haven": 0, "rotate_out": 1},
                "tabs": {
                    "buildup": [],
                    "safe_haven": [],
                    "ignite": [{"chain": "電子上游", "flow_state": "ignite", "turnover_share": 0.12, "adv_ratio": 0.6,
                                "leader_symbol": "2330", "leader_name": "台積電"}],
                    "rotate_out": [{"chain": "電子下游", "flow_state": "rotate_out", "turnover_share": 0.08, "adv_ratio": 0.2,
                                    "leader_symbol": "2308", "leader_name": "台達電"}],
                },
                "chain_tab": {"電子下游": "rotate_out", "電子上游": "ignite"},
            })
        if path.startswith("/api/v2/"):
            return _json(self, 200, {"ok": True, "skip_polling": True})
        self.send_response(404)
        self.end_headers()


def _server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def _browser():
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    browser = pw.chromium.launch(headless=True)
    return pw, browser


def _wait_ready(page, symbol=None, timeout=20000):
    page.wait_for_function(
        """(want) => {
          const r = window.__tv2Ready;
          if (!r || !r.symbol) return false;
          return !want || r.symbol === want;
        }""",
        arg=symbol, timeout=timeout,
    )


def _metrics(page):
    return page.evaluate(
        """() => {
          const canvas = document.querySelector('#pane-daily canvas.layer-base');
          const cr = canvas ? canvas.getBoundingClientRect() : {top:0,bottom:0,height:0};
          const badge = document.getElementById('switch-loading');
          const lay = window.__tv2Layout || {};
          const d = lay.daily || {};
          const vis = [];
          const names = ['hdr-symbol','hdr-price','action-light','keyline','pane-daily','action-badges'];
          const vh = window.innerHeight;
          names.forEach(id => {
            const n = document.getElementById(id);
            if (!n) return;
            const r = n.getBoundingClientRect();
            const st = getComputedStyle(n);
            if (st.display === 'none' || n.hidden) return;
            vis.push({id, top: Math.round(r.top), bottom: Math.round(r.bottom),
                      inFirst: r.bottom <= vh + 1 && r.top >= -1});
          });
          const btns = [...document.querySelectorAll('#pane-switch button, #m-pages button, #m-tf.show button')]
            .filter(b => b.getClientRects().length)
            .map(b => Math.round(b.getBoundingClientRect().height));
          const jump = document.querySelector('.heat-jump-tab');
          let jumpRgb = null;
          if (jump) {
            const s = getComputedStyle(jump);
            jumpRgb = {color: s.color, backgroundColor: s.backgroundColor, text: jump.textContent};
          }
          const tab = [...document.querySelectorAll('#heat-tabs [data-heat-tab].active')]
            .map(b => b.getAttribute('data-heat-tab'))[0] || '';
          const rr = document.querySelector('#action-badges .rr-warn');
          const river = document.getElementById('river-official');
          return {
            ready: window.__tv2Ready,
            canvasH: Math.round(cr.height), canvasTop: Math.round(cr.top), canvasBottom: Math.round(cr.bottom),
            scrollW: document.documentElement.scrollWidth, innerW: window.innerWidth, innerH: vh,
            badgeHidden: !badge || badge.hidden || getComputedStyle(badge).display === 'none',
            hudBox: d.hudBox || null, targetBar: d.targetBar || null,
            labelMinGap: d.labelMinGap, labelOverlaps: d.labelOverlaps,
            pivotRaw: d.pivotRaw, pivotKept: d.pivotKept,
            vis, btnH: btns, jumpRgb, heatTab: tab,
            rrText: rr ? rr.textContent : '',
            riverText: river ? river.innerText : '',
          };
        }"""
    )


def test_real_offline_playwright_three_viewports_and_network(tmp_path):
    from playwright.sync_api import sync_playwright
    before = _sha256(PROD_DB) if PROD_DB.is_file() else START_DB
    httpd = _server()
    port = httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"
    report = {}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                STATE.reset()
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                hits = []
                page.on("request", lambda req: hits.append(req.url))
                page.goto(base + "/terminal-v2/2330", wait_until="domcontentloaded", timeout=30000)
                _wait_ready(page, "2330")
                page.wait_for_timeout(400)
                for sid in ("9945", "0050"):
                    page.fill("#search", sid)
                    page.keyboard.press("Enter")
                    _wait_ready(page, sid)
                seq = {
                    "chart-payload": STATE.counts["chart-payload"],
                    "valuation": STATE.counts["valuation"],
                    "symbols": STATE.counts["symbols"],
                    "market-overview": STATE.counts["market-overview"],
                }
                page.locator(".tb-center [data-page='river']").click()
                page.wait_for_timeout(500)
                page.locator(".tb-center [data-page='wave']").click()
                _wait_ready(page, "0050")
                after_river = dict(STATE.counts)
                STATE.delay_ms = 0
                STATE.reset()
                STATE.delay_ms = 0
                page.goto(base + "/terminal-v2/2330", wait_until="domcontentloaded", timeout=30000)
                _wait_ready(page, "2330")
                for sid in ("9945", "0050"):
                    page.fill("#search", sid)
                    page.keyboard.press("Enter")
                page.wait_for_timeout(1200)
                race_ready = page.evaluate("() => window.__tv2Ready")
                race_counts = dict(STATE.counts)
                STATE.delay_ms = 500
                page.goto(base + "/terminal-v2/2330", wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(280)
                badge_mid = page.evaluate("() => { const n=document.getElementById('switch-loading'); return !!(n && !n.hidden); }")
                _wait_ready(page, "2330")
                badge_end = page.evaluate("() => { const n=document.getElementById('switch-loading'); return !!(n && !n.hidden); }")
                STATE.delay_ms = 0
                page.locator('#seg-view [data-view="55"]').click()
                page.locator('#seg-tf [data-tf="60m"]').click()
                _wait_ready(page)
                page.wait_for_timeout(250)
                h0 = page.evaluate("() => Math.round(document.querySelector('#pane-daily canvas.layer-base').getBoundingClientRect().height)")
                page.locator('#seg-tf [data-tf="intraday"]').click()
                _wait_ready(page)
                page.wait_for_timeout(200)
                h1 = page.evaluate("() => Math.round(document.querySelector('#pane-daily canvas.layer-base').getBoundingClientRect().height)")
                page.locator('#seg-tf [data-tf="15m"]').click()
                _wait_ready(page)
                page.wait_for_timeout(200)
                h2 = page.evaluate("() => Math.round(document.querySelector('#pane-daily canvas.layer-base').getBoundingClientRect().height)")
                page.locator('#seg-view [data-view="55"]').click()
                page.locator('#seg-tf [data-tf="60m"]').click()
                _wait_ready(page)
                page.wait_for_timeout(250)
                h3 = page.evaluate("() => Math.round(document.querySelector('#pane-daily canvas.layer-base').getBoundingClientRect().height)")
                audit = _metrics(page)
                page.locator(".tb-center [data-page='heat']").click()
                page.wait_for_timeout(400)
                heat = _metrics(page)
                report["desktop"] = {
                    "seq": seq, "after_river_valuation": after_river["valuation"],
                    "race_ready": race_ready, "race_counts": race_counts,
                    "badge_mid": badge_mid, "badge_end": badge_end,
                    "h_daily0": h0, "h_intraday": h1, "h_15m": h2, "h_daily_back": h3,
                    "dh": abs(h3 - h0),
                    "pivotRaw": audit.get("pivotRaw"), "pivotKept": audit.get("pivotKept"),
                    "labelMinGap": audit.get("labelMinGap"),
                    "labelOverlaps": audit.get("labelOverlaps"),
                    "hudBox": audit.get("hudBox"), "targetBar": audit.get("targetBar"),
                    "heatTab": heat.get("heatTab"), "jumpRgb": heat.get("jumpRgb"),
                    "rrText": audit.get("rrText"),
                }
                assert seq["chart-payload"] == 3
                assert seq["symbols"] == 1
                assert seq["market-overview"] == 1
                assert seq["valuation"] == 0
                assert after_river["valuation"] == 1
                assert race_ready and race_ready.get("symbol") == "0050"
                assert badge_mid is True and badge_end is False
                assert abs(h3 - h0) <= 4
                assert audit.get("pivotKept") in (1, 2) and (audit.get("pivotRaw") or 0) >= (audit.get("pivotKept") or 0)
                assert (audit.get("labelOverlaps") or 0) == 0
                hb, tb = audit.get("hudBox") or {}, audit.get("targetBar") or {}
                if hb and tb:
                    assert hb.get("y", 0) + hb.get("h", 0) <= tb.get("y", 0) + 0.5
                assert heat.get("heatTab") == "ignite"
                assert heat.get("jumpRgb")
                rgb = heat["jumpRgb"]
                assert "133, 77, 14" in rgb["backgroundColor"] or "854D0E" in rgb["backgroundColor"].upper()
                assert "低風報" in (audit.get("rrText") or "")

                def mobile_shot(w, h):
                    ctx = browser.new_context(
                        viewport={"width": w, "height": h},
                        is_mobile=True, has_touch=True,
                        user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X)",
                    )
                    p = ctx.new_page()
                    p.goto(base + "/terminal-v2/2330", wait_until="domcontentloaded", timeout=30000)
                    _wait_ready(p, "2330")
                    p.wait_for_timeout(350)
                    m = _metrics(p)
                    p.locator("#m-pages [data-page='river']").click()
                    p.wait_for_timeout(400)
                    river = p.evaluate("() => (document.getElementById('river-official')||{}).innerText || ''")
                    p.locator("#m-pages [data-page='wave']").click()
                    p.fill("#search", "")
                    p.dispatch_event("#search", "compositionstart")
                    p.fill("#search", "台")
                    p.dispatch_event("#search", "compositionend")
                    p.wait_for_timeout(250)
                    composing = p.evaluate("() => ({ expanded: document.getElementById('search').getAttribute('aria-expanded'), n: document.querySelectorAll('#matches button').length, hidden: document.getElementById('matches').hidden })")
                    p.goto(base + "/terminal-v2/0050?page=river", wait_until="domcontentloaded", timeout=30000)
                    p.wait_for_timeout(700)
                    etf_txt = p.evaluate("() => (document.getElementById('river-root')||{}).innerText || ''")
                    ctx.close()
                    return {"metrics": m, "river": river, "ime": composing, "etf": etf_txt}

                m390 = mobile_shot(390, 844)
                m360 = mobile_shot(360, 740)
                report["m390"] = m390
                report["m360"] = m360
                for tag, pack in (("390x844", m390), ("360x740", m360)):
                    m = pack["metrics"]
                    assert m["scrollW"] <= m["innerW"] + 1, tag
                    assert m["canvasTop"] < 580, (tag, m["canvasTop"])
                    ids = {x["id"] for x in m["vis"] if x["inFirst"]}
                    assert "hdr-symbol" in ids or any(x["id"] == "hdr-price" and x["inFirst"] for x in m["vis"]), tag
                    assert "keyline" in ids, (tag, m["vis"])
                    assert "pane-daily" in ids, (tag, m["vis"])
                    assert m["canvasBottom"] <= m["innerH"] + 2, (tag, m["canvasBottom"], m["innerH"])
                    assert m["btnH"] and min(m["btnH"]) >= 36, (tag, m["btnH"])
                assert "ETF 不適用 PE/PS" in m390["etf"] and "每股營收" not in m390["etf"]
                assert "NaN" not in m390["etf"] and "undefined" not in m390["etf"]
                assert m390["ime"]["n"] >= 1 or m390["ime"]["expanded"] == "true"
            finally:
                browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
    after = _sha256(PROD_DB) if PROD_DB.is_file() else START_DB
    assert before == after == START_DB
    print("TV2_PLAYWRIGHT_REPORT " + json.dumps(report, ensure_ascii=False, default=str))
    assert report["desktop"]["dh"] <= 4
