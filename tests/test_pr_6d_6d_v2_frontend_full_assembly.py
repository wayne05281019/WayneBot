# -*- coding: utf-8 -*-
"""PR 6D-6D：離線 Playwright 三解析度硬測（0 外網、0 連 Render、0 寫正式庫）。"""
from __future__ import annotations

import hashlib
import json
import subprocess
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
FRONT_FILES = (
    "static/terminal_v2.html",
    "static/terminal_v2.css",
    "static/terminal_v2_app.js",
    "static/terminal_v2_canvas.js",
)
LEAVE_ZERO = (
    ROOT / "decision_card_signals.py",
    ROOT / "leave_zero_layers.py",
    ROOT / "winrate_buypoint.py",
)
BANNED = ("0.618", "1.618", "一線", "二線", "二三線", "innerHTML", "insertAdjacentHTML", "document.write")


def _sha256(path: Path) -> str:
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
    minutes = [] if sid == "TWOII" else _minutes()
    last = daily[-1]["ohlc_adj"]["c"]
    index = sid in ("TWII", "TWOII")
    etf = is_etf or sid == "0050"
    rr_reason = "已達目標區" if sid == "7765" else None
    rr1 = None if sid == "7765" else rr
    chain = None if etf or index else "網通"
    fib_ratios = {"0.382": 70.0, "0.500": 68.0, "0.618": 66.0}
    return {
        "ok": True, "symbol": sid, "tf": "60m", "as_of": "20251231", "as_of_date": "20251231",
        "intraday_status": "missing" if sid == "TWOII" else "ok",
        "intraday_reason": "櫃買指數目前僅提供日線與波浪結構，盤中分K尚未同步" if sid == "TWOII" else None,
        "rr1": rr1, "rr_status": "target_reached" if sid == "7765" else None, "rr_reason": rr_reason,
        "heatmap_tab": None if etf or index else "ignite",
        "sector_canonical": chain,
        "industry_context": None if etf or index else {
            "chain": chain, "sector_canonical": chain, "heatmap_tab": "ignite",
            "wash_dish_warning": False, "rr_status": "target_reached" if sid == "7765" else None,
            "rr_reason": rr_reason,
        },
        "chip_context": {
            "symbol": sid, "tdcc_status": "not_synced", "tdcc_note": "集保週資料尚未同步",
            "etf_status": "not_synced", "etf_note": "ETF 成分持股尚未同步",
            "daily_chips": [],
        },
        "event_badges": ["高檔量能"],
        "payload": {
            "meta": {"name": sid + "測", "is_etf": etf, "is_index": index, "is_liquidity_frozen": False, "subwave_tf": "30m"},
            "verdict": {"primary_code": "BOX_CONTINUATION", "primary_name_zh": "中繼箱", "direction": "bull"},
            "watching_view": {"rr1": rr1, "rr_warning": False, "defense_px": 60, "confirm_px": 70, "launch_allowed": True},
            "holding_view": {},
            "bars_daily": daily, "bars_60m": minutes, "bars_30m": minutes, "bars_15m": minutes,
            "overlay_segments": [{"id": "pb", "layer": "pattern_bound", "source_tf": "D",
                                  "start_point": {"trade_date": daily[-20]["trade_date"], "price": 70, "label": "上緣", "kind": "H"},
                                  "end_point": {"trade_date": daily[-1]["trade_date"], "price": 70, "label": "上緣", "kind": "H"},
                                  "status": "confirmed", "style_hint": "solid"}],
            "pattern_bound": {"code": "BOX_CONTINUATION", "upper_px": 70.0, "lower_px": 60.0, "neck_px": 65.0,
                              "line_roles": ["箱頂", "箱底"], "missing_coords": False},
            "pattern_guide": {"title": "中繼箱", "what_it_is": "漲跌一段後在中間高度做箱型整理。",
                              "breakout_meaning": "站穩箱頂＝中繼結束續原方向。", "breakdown_meaning": "跌破箱底＝中繼失敗。"},
            "wave_guide": {"title": "多頭浪", "why_now": "目前標成主升觀察。", "meaning": "回檔不破前一浪起點。"},
            "level_origins": {"confirm": "箱體上緣壓力，收盤站穩才算突破", "defense": "箱緣／前波右腳低點這類結構防線"},
            "level_diff_note": "圖上頸線／邊界 70.10 是型態完成線；行動卡防守 71.30 是最新風控防線。",
            "fib": {
                "anchor_low_px": 60.0, "anchor_high_px": 80.0, "anchor_low_date": "20250910",
                "anchor_high_date": "20251101", "ratios": fib_ratios,
                "fib_guide": "由近低拉到近高的黃金切割；守住回檔檔位視為結構仍在。",
            },
            "levels": {"defense_px": 60.0, "invalidation_px": 58.0, "confirm_px": 70.0,
                       "level_note": "關鍵多空分界位", "confirm_reason": "關鍵多空分界位",
                       "targets": [{"target_px": 80.0, "label": "目標1", "px_text": "80", "status": "open"}]},
            "daily_wave_pivots": [
                {"date": daily[-3]["trade_date"], "price": 65.5, "label": "左腳 65.5", "kind": "L", "idx": len(daily) - 3},
            ],
        },
        "presentation": {
            "header": {
                "symbol": sid, "name": sid + "測", "as_of_date": "20251231",
                "price_text": str(last), "price_raw": last, "change_text": "+0.5",
                "change_pct_text": "+0.8%", "volume": 18000, "is_index": index, "badges": [],
            },
            "three_lines": {"rows": [
                {"key": "confirm", "label": "確認", "px_text": "70", "px_adj": 70, "px_raw": 70, "distance_text": "+6.9%"},
                {"key": "defense", "label": "防守", "px_text": "60", "px_adj": 60, "px_raw": 60, "distance_text": "-8.4%"},
                {"key": "invalidation", "label": "失效", "px_text": "58", "px_adj": 58, "px_raw": 58, "distance_text": "-11.5%"},
            ]},
            "targets_view": {"rows": [
                {"label": "目標1", "px_text": "80", "target_px": 80.0, "status": "open"}
            ], "method_note": "等幅目標", "rr_note": ""},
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
            "support_ladder": [
                {"price": 62, "px_text": "62", "label": "近支撐", "dist_text": "-5%"},
                {"price": 72, "px_text": "72", "label": "近壓力", "dist_text": "+10%"},
            ],
            "ladder_preview": [
                {"role": "下方支撐", "px_text": "62"},
                {"role": "上方壓力", "px_text": "72"},
            ],
        },
    }


class MockState:
    delay_ms = 0
    counts = None
    hits = None

    def reset(self):
        self.delay_ms = 0
        self.counts = {"chart-payload": 0, "valuation": 0, "symbols": 0, "market-overview": 0,
                       "sector-members": 0, "scanner": 0, "watchlist-quotes": 0}
        self.hits = []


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
        STATE.hits.append(path)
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
            if STATE.delay_ms:
                time.sleep(STATE.delay_ms / 1000.0)
            sid = (qs.get("symbol") or ["2330"])[0].upper()
            return _json(self, 200, _payload(sid, is_etf=sid == "0050", rr=1.2 if sid == "0050" else 0.6))
        if path == "/api/v2/valuation":
            STATE.counts["valuation"] += 1
            sid = (qs.get("symbol") or ["2330"])[0].upper()
            etf = sid == "0050"
            return _json(self, 200, {
                "ok": True, "symbol": sid, "is_etf": etf,
                "ttm_rev_per_share": 0 if etf else 12.3,
                "shown_pe": 0 if etf else 18.2, "shown_ps": 1.1,
                "official_valuation": {"pe": None, "pb": 2.1, "dividend_yield": None, "source": "twse"},
                "river": [{"px": 60, "close": 60, "d": "20251001"}, {"px": 66, "close": 66, "d": "20251231"}],
                "price": 65.5,
                "band_cheap_px": None if etf else 50.0,
                "band_fair_px": None if etf else 65.0,
                "band_expensive_px": None if etf else 80.0,
                "band_label_zh": None if etf else "合理",
                "comparison_basis": None if etf else "依自身歷史分位評估，並提供同產業鏈個股 PE 橫向對照",
                "peer_sector_name": None if etf else "網通",
                "peer_median_pe": None if etf else 16.5,
                "peer_pe_list": [] if etf else [
                    {"symbol": sid, "name": sid + "測", "pe": 18.2, "pb": 2.1, "close": 65.5, "is_self": True},
                    {"symbol": "2345", "name": "智邦", "pe": 15.0, "pb": 1.8, "close": 90.0, "is_self": False},
                ],
                "etf_notice": "ETF 為一籃子成分股組合，不適用個股本益比與同業估值對照" if etf else None,
            })
        if path == "/api/v2/symbols":
            STATE.counts["symbols"] += 1
            return _json(self, 200, {"items": [
                {"symbol": "2330", "name": "台積電", "market": "TWSE", "norm_name": "台積電"},
                {"symbol": "5388", "name": "中磊", "market": "TWSE", "norm_name": "中磊"},
                {"symbol": "0050", "name": "元大台灣50", "market": "TWSE", "norm_name": "元大台灣50"},
                {"symbol": "7765", "name": "達標測", "market": "TWSE", "norm_name": "達標測"},
                {"symbol": "TWOII", "name": "櫃買指數", "market": "index", "norm_name": "櫃買"},
            ], "meta": {"sounds": {}}})
        if path == "/api/v2/market-overview":
            STATE.counts["market-overview"] += 1
            return _json(self, 200, {"ok": True, "macro_regime": "risk_off", "indices": []})
        if path == "/api/v2/sector-members":
            STATE.counts["sector-members"] += 1
            sid = (qs.get("symbol") or ["2330"])[0].upper()
            return _json(self, 200, {
                "ok": True, "symbol": sid, "sector_canonical": "網通", "heatmap_tab": None,
                "member_count": 2,
                "members": [
                    {"symbol": "2330", "name": "台積電", "close": 65.5, "chg_pct": 0.8, "turnover": 1.2e9, "is_disposition": False},
                    {"symbol": "5388", "name": "中磊", "close": 71.3, "chg_pct": -0.4, "turnover": 3.5e8, "is_disposition": True},
                ],
            })
        if path == "/api/v2/scanner":
            STATE.counts["scanner"] += 1
            sparks = {"2330": [60, 61, 62, 63, 64, 65, 64, 66, 67, 65.5] * 2,
                      "5388": [70, 71, 70.5, 71.2, 71.3] * 4}
            return _json(self, 200, {
                "ok": True, "status": "ready", "as_of_date": "20251231",
                "tab_labels": [
                    {"code": "WAVE_2_TO_3", "label": "2轉3"},
                    {"code": "WAVE_4_TO_5", "label": "4轉5延伸"},
                    {"code": "BOTTOM_REBOUND", "label": "落底反彈"},
                    {"code": "BREAKOUT_READY", "label": "準備突破"},
                ],
                "tabs": {
                    "WAVE_2_TO_3": [{"symbol": "2330", "name": "台積電", "match_score": 80, "close_px": 65.5, "defense_px": 60, "confirm_px": 70}],
                    "WAVE_4_TO_5": [],
                    "BOTTOM_REBOUND": [],
                    "BREAKOUT_READY": [],
                    "exhaust_warnings": [],
                    "disposition_watchlist": [],
                    "rotation_unfired": [],
                },
                "sparks": sparks,
            })
        if path == "/api/v2/watchlist-quotes":
            STATE.counts["watchlist-quotes"] += 1
            return _json(self, 200, {
                "ok": True, "skip_polling": True,
                "quotes": [
                    {"symbol": "2330", "name": "台積電", "price": 65.5, "change_pct_text": "+0.8%", "change": 0.5},
                ],
                "sparks": {"2330": [60, 61, 63, 62, 65] * 4, "5388": [70, 71, 69, 72] * 5, "3596": [40, 41, 42] * 6},
            })
        if path == "/api/v2/sector-heatmap":
            return _json(self, 200, {
                "ok": True, "as_of": "20251231", "source": "table", "macro_regime": "risk_off",
                "default_tab": "safe_haven",
                "counts": {"buildup": 0, "ignite": 1, "safe_haven": 0, "rotate_out": 1},
                "tabs": {
                    "buildup": [],
                    "safe_haven": [],
                    "ignite": [{"chain": "網通", "flow_state": "ignite", "turnover_share": 0.12, "adv_ratio": 0.6,
                                "leader_symbol": "2330", "leader_name": "台積電", "excess_ret": 0.02, "heat_slope_3d": 0.1}],
                    "rotate_out": [{"chain": "電子下游", "flow_state": "rotate_out", "turnover_share": 0.08, "adv_ratio": 0.2,
                                    "leader_symbol": "2308", "leader_name": "台達電"}],
                },
                "chain_tab": {"網通": "ignite", "電子下游": "rotate_out"},
            })
        if path.startswith("/api/v2/"):
            return _json(self, 200, {"ok": True, "skip_polling": True})
        self.send_response(404)
        self.end_headers()


def _server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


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
          const chain = document.getElementById('hdr-chain');
          const chainR = chain ? chain.getBoundingClientRect() : {height:0};
          const chips = [...document.querySelectorAll('.chip-cell')].map(n => Math.round(n.getBoundingClientRect().height));
          const lay = window.__tv2Layout || {};
          const d = lay.daily || {};
          return {
            canvasH: Math.round(cr.height), canvasTop: Math.round(cr.top), canvasBottom: Math.round(cr.bottom),
            scrollW: document.documentElement.scrollWidth, innerW: window.innerWidth, innerH: vh,
            vis, chainH: Math.round(chainR.height), chipH: chips,
            hudBox: d.hudBox || null, targetBar: d.targetBar || null,
          };
        }"""
    )


def test_real_offline_playwright_full_assembly_three_viewports():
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
                page.goto(base + "/terminal-v2/2330", wait_until="domcontentloaded", timeout=30000)
                _wait_ready(page, "2330")
                page.wait_for_timeout(400)
                page.locator("#hdr-chain").click()
                page.wait_for_timeout(400)
                assert STATE.counts["sector-members"] >= 1
                members = page.evaluate("() => document.querySelectorAll('#sector-list .sector-row').length")
                assert members >= 2
                page.locator("#sector-list .sector-row").nth(1).click()
                _wait_ready(page, "5388")
                page.fill("#search", "2330")
                page.keyboard.press("Enter")
                _wait_ready(page, "2330")
                page.locator(".tb-center [data-page='river']").click()
                page.wait_for_timeout(500)
                river = page.evaluate("() => (document.getElementById('river-bands')||{}).innerText || ''")
                official = page.evaluate("() => (document.getElementById('river-official')||{}).innerText || ''")
                assert "便宜" in river and "合理" in river and "昂貴" in river
                assert "PE 對照" in river and "中位" in river
                page.goto(base + "/terminal-v2/0050?page=river", wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(700)
                etf = page.evaluate("""() => ({
                  bands: (document.getElementById('river-bands')||{}).innerText || '',
                  official: (document.getElementById('river-official')||{}).innerText || ''
                })""")
                assert "一籃子" in etf["bands"]
                assert "PE 對照" not in etf["bands"]
                assert "NaN" not in etf["bands"] and "NaN" not in etf["official"]
                before_members = STATE.counts["sector-members"]
                page.locator("#hdr-chain").click()
                page.wait_for_timeout(250)
                assert STATE.counts["sector-members"] == before_members
                toast = page.evaluate("() => (document.getElementById('toast')||{}).innerText || ''")
                assert "無單一產業鏈" in toast or page.evaluate("() => document.getElementById('hdr-chain').textContent") == "無產業鏈"
                page.goto(base + "/terminal-v2/2330", wait_until="domcontentloaded", timeout=30000)
                _wait_ready(page, "2330")
                page.locator("#more summary").click()
                page.locator('#seg-layers [data-layer="fib"]').click()
                page.locator('#seg-layers [data-layer="ma"]').click()
                page.wait_for_timeout(250)
                page.locator("#guide-box summary").click()
                guides = page.evaluate("() => (document.getElementById('guide-box')||{}).innerText || ''")
                assert "中繼箱" in guides and "過線" in guides
                assert "多頭浪" in guides
                assert "黃金切割" in guides
                # 6D-6E 起點位由來收進白話解說折疊區。
                origins = page.evaluate("() => (document.querySelector('#guide-box .guide-origins')||{}).innerText || ''")
                assert "箱體上緣" in origins or "結構防線" in origins
                assert "71.30" in origins or "頸線" in origins
                page.locator("#guide-box summary").click()
                h0 = page.evaluate("() => Math.round(document.querySelector('#pane-daily canvas.layer-base').getBoundingClientRect().height)")
                page.locator('#seg-tf [data-tf="intraday"]').click()
                _wait_ready(page)
                page.wait_for_timeout(200)
                page.locator('#seg-tf [data-tf="60m"]').click()
                _wait_ready(page)
                page.wait_for_timeout(250)
                h1 = page.evaluate("() => Math.round(document.querySelector('#pane-daily canvas.layer-base').getBoundingClientRect().height)")
                audit = _metrics(page)
                hb, tb = audit.get("hudBox") or {}, audit.get("targetBar") or {}
                if hb and tb:
                    assert hb.get("y", 0) + hb.get("h", 0) <= tb.get("y", 0) + 0.5
                page.goto(base + "/terminal-v2/7765", wait_until="domcontentloaded", timeout=30000)
                _wait_ready(page, "7765")
                rr_txt = page.evaluate("() => (document.getElementById('action-badges')||{}).innerText + (document.getElementById('keyline')||{}).innerText + (document.getElementById('view-panel')||{}).innerText")
                assert "已達目標區" in rr_txt
                chip = page.evaluate("() => (document.getElementById('chip-ctx-sum')||{}).innerText + (document.getElementById('chip-ctx-body')||{}).innerText")
                assert "尚未同步" in chip
                page.goto(base + "/terminal-v2/TWOII", wait_until="domcontentloaded", timeout=30000)
                _wait_ready(page, "TWOII")
                page.locator('#seg-tf [data-tf="15m"]').click()
                page.wait_for_timeout(300)
                intra = page.evaluate("() => (window.__tv2Ready && window.__tv2Ready.intraday_reason) || ''")
                assert "櫃買" in intra and "分K" in intra
                page.goto(base + "/terminal-v2/2330", wait_until="domcontentloaded", timeout=30000)
                _wait_ready(page, "2330")
                page.locator("#btn-scanner").click()
                page.wait_for_timeout(500)
                helps = []
                n = page.locator("#strategies button").count()
                for i in range(n):
                    page.locator("#strategies button").nth(i).click()
                    page.wait_for_timeout(120)
                    helps.append(page.evaluate("() => (document.getElementById('scan-help')||{}).innerText || ''"))
                assert len(set(h for h in helps if h)) >= 5
                page.locator("#strategies button").first.click()
                page.wait_for_timeout(200)
                sparks = page.evaluate("() => document.querySelectorAll('#drawer-list svg.spark').length")
                chart_before_scan = STATE.counts["chart-payload"]
                page.locator("#drawer-close").click()
                page.wait_for_timeout(200)
                page.evaluate("document.getElementById('side').classList.add('fit-1')")
                gate = page.evaluate("""() => {
                  const g = document.querySelector('.ladder-gate');
                  if (!g) return {ok:false};
                  const s = getComputedStyle(g);
                  return {ok: s.display !== 'none' && g.getBoundingClientRect().height >= 20, text: g.textContent};
                }""")
                assert gate["ok"] and "支撐壓力梯" in (gate.get("text") or "")
                page.locator(".ladder-gate").click()
                page.wait_for_timeout(200)
                assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1")
                desktop = _metrics(page)
                report["desktop"] = {
                    "h0": h0, "h1": h1, "dh": abs(h1 - h0), "members": members,
                    "river": river[:120], "etf_notice": "一籃子" in etf["bands"],
                    "sparks": sparks, "helps": helps, "gate": gate,
                    "hudBox": hb, "targetBar": tb,
                    "sector_hits": STATE.counts["sector-members"],
                    "chart_during_scan": STATE.counts["chart-payload"] - chart_before_scan,
                }
                assert abs(h1 - h0) <= 4
                assert sparks >= 1
                assert STATE.counts["chart-payload"] >= chart_before_scan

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
                    p.locator("#hdr-chain").click()
                    p.wait_for_timeout(300)
                    panel = p.evaluate("""() => {
                      const n = document.getElementById('sector-panel');
                      const r = n.getBoundingClientRect();
                      return {hidden: n.hidden, bottom: Math.round(r.bottom), innerH: window.innerHeight,
                              scrollW: document.documentElement.scrollWidth, innerW: window.innerWidth};
                    }""")
                    p.locator("#sector-close").click()
                    ctx.close()
                    return {"metrics": m, "panel": panel}

                m390 = mobile_shot(390, 844)
                m360 = mobile_shot(360, 740)
                report["m390"] = m390
                report["m360"] = m360
                for tag, pack in (("390x844", m390), ("360x740", m360)):
                    m = pack["metrics"]
                    assert m["scrollW"] <= m["innerW"] + 1, tag
                    ids = {x["id"] for x in m["vis"] if x["inFirst"]}
                    assert "hdr-symbol" in ids or any(x["id"] == "hdr-price" and x["inFirst"] for x in m["vis"]), tag
                    assert "keyline" in ids, (tag, m["vis"])
                    assert "pane-daily" in ids, (tag, m["vis"])
                    assert m["canvasBottom"] <= m["innerH"] + 2, (tag, m["canvasBottom"], m["innerH"])
                    assert m["chainH"] >= 36, (tag, m["chainH"])
                    assert pack["panel"]["scrollW"] <= pack["panel"]["innerW"] + 1
                    assert pack["panel"]["hidden"] is False
                    assert pack["panel"]["bottom"] <= pack["panel"]["innerH"] + 8
            finally:
                browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
    after = _sha256(PROD_DB) if PROD_DB.is_file() else START_DB
    assert before == after == START_DB
    print("TV2_6D6D_REPORT " + json.dumps(report, ensure_ascii=False, default=str))
    assert report["desktop"]["dh"] <= 4


def test_discipline_and_anti_patch():
    for name in FRONT_FILES:
        text = (ROOT / name).read_text(encoding="utf-8")
        for word in BANNED:
            assert word not in text, f"{name}: {word}"
    for path in LEAVE_ZERO:
        diff = subprocess.check_output(["git", "diff", "--", str(path.relative_to(ROOT))], cwd=ROOT, text=True)
        assert diff == ""
    if PROD_DB.exists():
        assert _sha256(PROD_DB) == START_DB
    origin = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "origin/main"],
        cwd=ROOT, capture_output=True, timeout=10,
    )
    if origin.returncode != 0:
        return
    try:
        committed_run = subprocess.run(
            ["git", "diff", "--name-only", "origin/main...HEAD"],
            cwd=ROOT, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("沒有 git")
    if committed_run.returncode != 0:
        return
    unstaged = subprocess.check_output(["git", "diff", "--name-only"], cwd=ROOT, text=True).splitlines()
    extra = subprocess.check_output(
        ["git", "ls-files", "--others", "--exclude-standard"], cwd=ROOT, text=True
    ).splitlines()
    names = [n for n in committed_run.stdout.splitlines() + unstaged + extra if n]
    front_touched = [n for n in names if n in FRONT_FILES]
    if not front_touched and not any(n.startswith("tests/test_pr_6d_6d") for n in names):
        return
    prod = [n for n in names if n and not n.startswith("tests/") and not n.startswith("docs/")]
    assert set(prod) <= set(FRONT_FILES)
    assert all(not n.endswith(".py") or n.startswith("tests/") for n in names)
    for path in LEAVE_ZERO:
        assert str(path.relative_to(ROOT)) not in names
