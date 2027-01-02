# -*- coding: utf-8 -*-
"""PR 6D-6E：Terminal v2 前端十項修繕，離線 Playwright 三解析度硬測（0 外網、0 連 Render、0 寫正式庫）。"""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import threading
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

pytestmark = pytest.mark.render
ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
PROD_DB = ROOT / "data" / "wayne_market.db"
SELF = "tests/test_pr_6d_6e_v2_frontend_audit_fixes.py"
FRONT_FILES = (
    "static/terminal_v2.html",
    "static/terminal_v2.css",
    "static/terminal_v2_app.js",
    "static/terminal_v2_canvas.js",
)
LEAVE_ZERO = ("decision_card_signals.py", "leave_zero_layers.py", "winrate_buypoint.py")
BANNED = ("0.618", "1.618", "一線", "二線", "二三線", "勝率", "機率", "innerHTML", "insertAdjacentHTML", "document.write")
STRICT_RR = "rr !== null && rr !== undefined && rr !== '' && Number.isFinite(Number(rr)) && Number(rr) > 0 && Number(rr) < 1"
REASON = "已觸及目標區・暫無新" + "風報" + "比"
LONG_REASON = REASON + "，等下一段結構重新成形並出現新的目標價與防守價之後才會再次計算"
BOUNDARY = "已站上關鍵分界位 37987.42，回測守穩續偏多／失守轉弱"
OLD_HELP = "盤後篩出接近突破或起漲結構的標的"
HEAT_TABS = ("buildup", "ignite", "safe_haven", "rotate_out")
HEAT_CHAIN = {"buildup": "傳產-航運", "ignite": "軟體-系統整合", "safe_haven": "傳產-食品", "rotate_out": "電子上游-IC-代工"}
REPORT: dict = {}


def _db_sha():
    if not PROD_DB.is_file():
        return None
    digest = hashlib.sha256()
    with PROD_DB.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


START_SHA = _db_sha()


def _days(n):
    out, d = [], date(2026, 12, 31)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return out[::-1]


def _bars(last, n=120):
    rows = []
    for i, d in enumerate(_days(n)):
        px = last * (1 + 0.08 * math.sin((n - 1 - i) / 9))
        ohlc = {"o": round(px * 0.995, 2), "h": round(px * 1.01, 2), "l": round(px * 0.99, 2), "c": round(px, 2)}
        rows.append({"trade_date": d, "timestamp": d + " 13:30", "volume": 12000 + i, "ohlc_raw": ohlc, "ohlc_adj": dict(ohlc)})
    return rows


def _minutes(last, n=40):
    rows = []
    for i in range(n):
        px = last * (1 - (n - 1 - i) * 0.0005)
        ohlc = {"o": px, "h": px * 1.002, "l": px * 0.998, "c": px}
        rows.append({"trade_date": "20261231", "timestamp": "20261231 09:%02d" % i, "volume": 300 + i,
                     "ohlc_raw": ohlc, "ohlc_adj": dict(ohlc)})
    return rows


def _ma(last, head=864.02, tail=None, n=530):
    tail = last if tail is None else tail
    return [round(head + (tail - head) * i / (n - 1), 2) for i in range(n)]


PROFILE = {
    "2330": ("台積電", 2150.0, HEAT_CHAIN["rotate_out"]),
    "7765": ("中華資安", 854.0, HEAT_CHAIN["ignite"]),
    "7766": ("中華資安", 854.0, HEAT_CHAIN["ignite"]),
    "0050": ("元大台灣50", 90.9, None),
    "TWII": ("加權指數", 38835.27, None),
    "TWOII": ("櫃買指數", 350.0, None),
    "9999": ("失敗測", 100.0, HEAT_CHAIN["buildup"]),
}


def _payload(sid):
    name, last, chain = PROFILE.get(sid, ("測試股", 100.0, HEAT_CHAIN["buildup"]))
    index, etf = sid in ("TWII", "TWOII"), sid == "0050"
    daily = _bars(last)
    minutes = [] if sid == "TWOII" else _minutes(last)
    f = lambda k: round(last * k, 2)
    reason = {"7765": REASON, "7766": LONG_REASON}.get(sid)
    rr1 = None if reason else 0.71
    merged = sid in ("TWII", "0050")
    defense = 37987.42 if sid == "TWII" else f(0.97)
    confirm = defense if merged else f(1.02)
    inval = f(0.92)
    note = BOUNDARY if sid == "TWII" else ("已站上關鍵分界位 %s，回測守穩續偏多／失守轉弱" % defense if merged else "defense_split_secondary_structure")
    target = f(1.06)
    ma5 = _ma(last, tail=2141.0 if sid == "2330" else last)
    avg = {"ma5": ma5, "ma10": _ma(last, tail=f(0.99)), "ma20": _ma(last, tail=f(0.98)), "ma60": _ma(last, tail=f(0.96))}
    pivots = []
    for k, (back, kind, label) in enumerate([(100, "L", "(0)"), (80, "H", "(1)"), (66, "L", "(2)"), (40, "H", "(3)"), (22, "L", "(4)"), (8, "H", "(5)")]):
        bar = daily[-back]
        pivots.append({"date": bar["trade_date"], "price": bar["ohlc_adj"]["c"], "label": label, "kind": kind})
    line = lambda key, label, px: {"key": key, "label": label, "px_text": str(px), "px_adj": px, "px_raw": None,
                                   "distance_text": "尚距 +1.0%"}
    return {
        "ok": True, "symbol": sid, "tf": "60m", "as_of": "20261231", "as_of_date": "20261231",
        "intraday_status": "missing" if sid == "TWOII" else "ok",
        "intraday_reason": "櫃買指數盤中分K尚未同步" if sid == "TWOII" else None,
        "rr1": rr1, "rr_status": "target_reached" if reason else None, "rr_reason": reason,
        "heatmap_tab": "rotate_out" if chain else None, "sector_canonical": chain,
        "industry_context": {"chain": chain, "sector_canonical": chain, "heatmap_tab": "rotate_out",
                             "wash_dish_warning": False} if chain else None,
        "chip_context": {"symbol": sid, "tdcc_status": "not_synced", "tdcc_note": "集保週資料尚未同步", "daily_chips": []},
        "event_badges": ["高檔量能"],
        "payload": {
            "meta": {"name": name, "is_etf": etf, "is_index": index, "is_liquidity_frozen": False, "subwave_tf": "60m"},
            "verdict": {"primary_code": "BOX_CONTINUATION", "primary_name_zh": "中繼箱", "direction": "bull"},
            "watching_view": {"rr1": rr1, "defense_px": defense, "confirm_px": confirm, "launch_allowed": False},
            "holding_view": {"short_defense_px": defense, "swing_invalidation_px": inval},
            "bars_daily": daily, "bars_60m": minutes, "bars_30m": minutes, "bars_15m": minutes,
            "overlay_segments": [],
            "pattern_bound": {"code": "BOX_CONTINUATION", "upper_px": f(1.06), "lower_px": f(0.95), "neck_px": f(1.012),
                              "line_roles": ["上軌", "下軌"], "missing_coords": False},
            "pattern_guide": {"title": "中繼箱", "what_it_is": "漲／跌一段後在中間高度做箱型整理，不是底部也不是頭部。",
                              "breakout_meaning": "站穩箱頂＝中繼結束續原方向偏多。", "breakdown_meaning": "跌破箱底＝中繼失敗改方向。"},
            "wave_guide": {"title": "多頭浪", "why_now": "目前標成主升觀察。", "meaning": "回檔不破前一浪起點，這組推動才算還在。"},
            "level_origins": {"confirm": "箱體上緣壓力", "defense": "結構防線", "invalidation": "型態失效價", "target": "等幅滿足目標"},
            "level_diff_note": "圖上頸線是型態完成線；行動卡防守是最新風控防線。",
            "fib": {"anchor_low_px": f(0.93), "anchor_high_px": f(1.07), "anchor_low_date": daily[-60]["trade_date"],
                    "anchor_high_date": daily[-1]["trade_date"],
                    "ratios": {"0.382": f(1.015), "0.500": f(1.0), "0.786": f(0.96)},
                    "fib_guide": "由近低拉到近高的黃金切割；守住回檔檔位視為結構仍在。"},
            "levels": {"defense_px": defense, "invalidation_px": inval, "confirm_px": confirm,
                       "level_note": note, "confirm_reason": note if merged else "站穩頸線或確認價",
                       "targets": [{"target_px": target, "status": "open"}]},
            "daily_wave_pivots": pivots,
        },
        "presentation": {
            "header": {"symbol": sid, "name": name, "as_of_date": "20261231", "price_text": str(last), "price_raw": last,
                       "change_text": "+0.5", "change_pct_text": "+0.8%", "volume": 18000, "is_index": index,
                       "badges": [{"code": "fill_window", "label": "除權息填息窗", "level": "caution"}]},
            "overlays": {"averages": {"adj": avg, "raw": avg},
                         "fib_zones": [{"low": f(1.014), "high": f(1.014)}, {"low": f(0.96), "high": f(0.96)}]},
            "three_lines": {"rows": [line("confirm", "確認", confirm), line("defense", "防守", defense), line("invalidation", "失效", inval)]},
            "targets_view": {"rows": [{"label": "目標%d" % i, "px_text": str(f(1.06 + i * 0.05)), "target_px": f(1.06 + i * 0.05),
                                       "status": "open"} for i in range(4)], "method_note": "等幅目標", "rr_note": "保守賺賠比"},
            "primary_target_px": target, "primary_target_text": "目標1：%s" % target,
            "discipline_1line": {"level": "action", "text": "守住防守觀察確認"},
            "quick_read": {"text": "守住防守觀察確認"},
            "why_chain": {"summary_short": "守住防守觀察確認", "items": []},
            "conditional_scenarios": {"lines": ["守住防守 → 觀察確認", "跌破失效 → 結構作廢"]},
            "scenario_tones": ["up", "down"],
            "status_cells": [], "health_warnings": [], "ranges": {},
            "support_ladder": [{"price": f(0.9 + i * 0.02), "px_text": str(f(0.9 + i * 0.02)), "label": "結構價位", "dist_text": "-5%"}
                               for i in range(10)],
            "ladder_preview": [{"role": "下方支撐", "px_text": str(defense)}, {"role": "上方壓力", "px_text": str(target)}],
        },
    }


def _valuation(sid):
    if sid == "0050":
        return {"ok": True, "symbol": sid, "is_etf": True, "river": [], "ttm_rev_per_share": None,
                "etf_notice": "ETF 為一籃子成分股組合，不適用個股本益比與同業估值對照"}
    return {"ok": True, "symbol": sid, "is_etf": False, "ttm_rev_per_share": 120.5, "shown_pe": 24.0, "shown_ps": 8.1,
            "official_valuation": {"pe": 24.0, "pb": 7.0, "dividend_yield": 1.2, "source": "twse_bwibbu"},
            "river": [{"px": 1900, "close": 1900, "d": "20261001"}, {"px": 2150, "close": 2150, "d": "20261231"}],
            "price": 2150, "band_cheap_px": 1500, "band_fair_px": 1800, "band_expensive_px": 2100,
            "band_cheap_mult": 15.5, "band_fair_mult": 18.6, "band_expensive_mult": 21.7, "band_label_zh": "昂貴"}


def _heat():
    tabs = {}
    for i, key in enumerate(HEAT_TABS):
        tabs[key] = [{"chain": HEAT_CHAIN[key], "flow_state": key, "turnover_share": 0.1, "adv_ratio": 0.8,
                      "member_count": 20, "adv_count": 17 - i, "dec_count": i, "flat_count": 3, "avg_chg_pct": 2.4 - i * 1.5,
                      "leader_symbol": "2308", "leader_name": "台達電", "excess_ret": 0.5, "heat_slope_3d": 0.1}]
    return {"ok": True, "as_of": "20261231", "source": "table", "macro_regime": "chop", "default_tab": "buildup",
            "counts": {k: 1 for k in HEAT_TABS}, "tabs": tabs, "chain_tab": {v: k for k, v in HEAT_CHAIN.items()}}


def _scanner():
    row = {"symbol": "2330", "name": "台積電", "match_score": 80, "close_px": 2150, "defense_px": 2090}
    return {"ok": True, "status": "ready", "as_of_date": "20261231",
            "tab_labels": [{"code": "WAVE_2_TO_3", "label": "2轉3"}],
            "tabs": {"WAVE_2_TO_3": [dict(row, rr1=None), dict(row, symbol="2303", rr1=""), dict(row, symbol="2308"),
                                     dict(row, symbol="2454", rr1=0), dict(row, symbol="3008", rr1=0.6),
                                     dict(row, symbol="7765", rr1=None, rr_reason=REASON)],
                     "exhaust_warnings": []}}


MEMBER_CALLS: list = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _send(self, code, raw, ctype="application/json; charset=utf-8"):
        if not isinstance(raw, bytes):
            raw = json.dumps(raw, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)
        sid = (qs.get("symbol") or ["2330"])[0].upper()
        if path.startswith("/terminal-v2/static/"):
            name = path.split("/")[-1]
            ctype = "text/css" if name.endswith(".css") else "application/javascript; charset=utf-8"
            return self._send(200, (STATIC / name).read_bytes(), ctype)
        if path.startswith("/terminal-v2"):
            html = (STATIC / "terminal_v2.html").read_text(encoding="utf-8").replace("__SID__", path[len("/terminal-v2"):].strip("/") or "2330")
            return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        if path == "/api/v2/chart-payload":
            return self._send(200, _payload(sid))
        if path == "/api/v2/valuation":
            return self._send(500, {"ok": False}) if sid == "9999" else self._send(200, _valuation(sid))
        if path == "/api/v2/symbols":
            return self._send(200, {"items": [], "meta": {"sounds": {}}})
        if path == "/api/v2/market-overview":
            return self._send(200, {"ok": True, "macro_regime": "chop", "indices": []})
        if path == "/api/v2/sector-members":
            MEMBER_CALLS.append(qs)
            chain = (qs.get("chain") or [""])[0]
            members = [{"symbol": str(3000 + i), "name": "成分股%d" % i, "close": 1234.5, "chg_pct": 1.5 - i * 0.1,
                        "turnover": 1.2e9, "is_disposition": i == 1} for i in range(30)]
            return self._send(200, {"ok": True, "sector_canonical": chain, "heatmap_tab": "ignite",
                                    "member_count": 30, "members": members})
        if path == "/api/v2/scanner":
            return self._send(200, _scanner())
        if path == "/api/v2/watchlist-quotes":
            return self._send(200, {"ok": True, "skip_polling": True, "quotes": []})
        if path == "/api/v2/sector-heatmap":
            return self._send(200, _heat())
        if path.startswith("/api/v2/"):
            return self._send(200, {"ok": True, "skip_polling": True})
        self.send_response(404)
        self.end_headers()


@pytest.fixture(scope="module")
def env():
    from playwright.sync_api import sync_playwright
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % httpd.server_address[1]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        errors, contexts = [], []

        def open_page(sid, w=1440, h=900, query=""):
            mobile = w < 768
            ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile)
            contexts.append(ctx)
            ctx.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base) else route.abort())
            page = ctx.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"{base}/terminal-v2/{sid}{query}", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_function("(s) => window.__tv2Ready && window.__tv2Ready.symbol === s", arg=sid, timeout=20000)
            page.wait_for_timeout(150)
            return page

        try:
            yield open_page
            assert not errors, errors
        finally:
            browser.close()
            httpd.shutdown()
            httpd.server_close()
            print("\nTV2_6D6E_REPORT " + json.dumps(REPORT, ensure_ascii=False))


def _rgb(text):
    return [float(x) for x in re.findall(r"[\d.]+", text)[:3]]


def _lum(rgb):
    ch = [(c / 255) / 12.92 if c / 255 <= 0.03928 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]


def _layer(page, name):
    page.evaluate("(n) => { const b = document.querySelector('#seg-layers [data-layer=\"' + n + '\"]'); if (!b.classList.contains('active')) b.click(); }", name)
    page.wait_for_timeout(150)


def _layout(page):
    return page.evaluate("""() => { const d = window.__tv2Layout.daily; return {
      labels: d.labels, pins: d.pins || [], overlaps: d.labelOverlaps, hud: d.hudBox, bar: d.targetBar,
      ma: d.maReadout || null, drawn: d.maDrawn || null, vis: d.visible,
      h: document.querySelector('#pane-daily canvas.layer-base').getBoundingClientRect().height }; }""")


def _hit(a, b):
    return a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]


@pytest.mark.parametrize("w,h", [(1440, 900), (390, 844), (360, 740)])
def test_01_sector_panel_contrast_and_close(env, w, h):
    page = env("2330", w, h)

    def show():
        page.locator("#hdr-chain").click()
        page.wait_for_selector("#sector-list .sector-row")

    hidden = "() => document.getElementById('sector-panel').hidden"
    show()
    m = page.evaluate("""() => {
      const row = document.querySelector('.sector-row'), s = getComputedStyle(row);
      const list = document.getElementById('sector-list'); list.scrollTop = list.scrollHeight;
      const c = document.getElementById('sector-close').getBoundingClientRect();
      const card = document.querySelector('.sector-card').getBoundingClientRect();
      const l = list.getBoundingClientRect();
      return {bg: s.backgroundColor, fg: s.color, closeTop: c.top, closeBottom: c.bottom, cardTop: card.top,
              listTop: l.top, scrolled: list.scrollTop, overflow: list.scrollWidth - list.clientWidth};
    }""")
    bg, fg = _rgb(m["bg"]), _rgb(m["fg"])
    assert max(bg) < 60, m
    contrast = (_lum(fg) + 0.05) / (_lum(bg) + 0.05)
    assert contrast >= 7, m
    assert m["scrolled"] > 0 and m["closeTop"] - m["cardTop"] < 30 and m["closeBottom"] <= m["listTop"] + 1, m
    assert m["overflow"] <= 1, m
    page.keyboard.press("Escape")
    assert page.evaluate(hidden)
    show()
    page.locator("#sector-title").click()
    assert not page.evaluate(hidden)
    page.mouse.click(w / 2, 10)
    assert page.evaluate(hidden)
    show()
    page.locator("#sector-close").click()
    assert page.evaluate(hidden)
    REPORT[f"sector_{w}"] = {"bg": m["bg"], "fg": m["fg"], "contrast": round(contrast, 1), "closeTop": round(m["closeTop"])}


RIVER_JS = """() => { const s = document.querySelector('.river-skel'); return {
  display: getComputedStyle(s).display, h: s.offsetHeight,
  opacity: getComputedStyle(document.getElementById('river-canvas')).opacity,
  text: document.getElementById('river-root').innerText,
  bands: document.getElementById('river-bands').innerText,
  cards: [...document.querySelectorAll('.river-card')].filter(n => n.offsetHeight > 0).length }; }"""


def test_02_river_mask_etf_and_bands(env):
    page = env("2330", query="?page=river")
    page.wait_for_selector(".band-now")
    m = page.evaluate(RIVER_JS)
    assert m["display"] == "none" and m["h"] == 0 and m["opacity"] == "1" and m["cards"] == 3, m
    assert "目前位階：昂貴" in m["bands"]
    for text in ("便宜 1500（15.5 倍）", "合理 1800（18.6 倍）", "昂貴 2100（21.7 倍）"):
        assert text in m["bands"], m["bands"]
    etf_page = env("0050", query="?page=river")
    etf_page.wait_for_selector(".etf-notice")
    e = etf_page.evaluate(RIVER_JS)
    assert e["display"] == "none" and e["h"] == 0 and e["opacity"] == "1" and e["cards"] == 0, e
    assert "一籃子" in e["text"]
    for gone in ("每股營收", "官方對照", "PE（本益比）", "PB（股價淨值比）", "—", "估值明細"):
        assert gone not in e["text"], (gone, e["text"])
    fail_page = env("9999", query="?page=river")
    fail_page.wait_for_function("() => document.getElementById('river-empty').textContent.includes('無法顯示')")
    f = fail_page.evaluate(RIVER_JS)
    assert f["display"] == "none" and f["h"] == 0 and f["opacity"] == "1", f
    # 全頁任何帶 hidden 的節點都不得被 display 規則蓋過。
    leaked = page.evaluate("() => [...document.querySelectorAll('[hidden]')].filter(n => getComputedStyle(n).display !== 'none').map(n => n.id)")
    assert leaked == []
    REPORT["river"] = {"skel": [m["display"], m["h"]], "etf_skel": [e["display"], e["h"]], "fail_skel": [f["display"], f["h"]],
                       "opacity": m["opacity"], "bands": m["bands"]}


HEAT_JS = """() => ({
  active: [...document.querySelectorAll('#heat-tabs .active')].map(b => b.dataset.heatTab),
  list: document.getElementById('heat-list').dataset.tabKey,
  cards: [...document.querySelectorAll('#heat-list .heat-card')].map(c => ({key: c.dataset.tabKey, text: c.innerText})) })"""


def test_03_heat_tabs_and_members(env):
    page = env("2330")
    page.locator(".tb-center [data-page='heat']").click()
    page.wait_for_selector(".heat-card")
    assert page.evaluate(HEAT_JS)["active"] == ["rotate_out"]
    seen = {}
    for i, key in enumerate(HEAT_TABS + ("buildup",)):
        page.locator(f"#heat-tabs [data-heat-tab='{key}']").click()
        m = page.evaluate(HEAT_JS)
        assert m["active"] == [key] and m["list"] == key, m
        assert [c["key"] for c in m["cards"]] == [key] and HEAT_CHAIN[key] in m["cards"][0]["text"], m
        n = HEAT_TABS.index(key)
        avg = round(2.4 - n * 1.5, 1)
        avg_txt = ("+" if avg > 0 else "") + ("%g" % avg) + "%"
        assert f"漲 {17 - n} / 跌 {n}" in m["cards"][0]["text"]
        assert f"平均漲跌 {avg_txt}" in m["cards"][0]["text"], m
        seen[key] = m["cards"][0]["text"].split("\n")[:3]
    MEMBER_CALLS.clear()
    page.locator(".heat-card h3").click()
    page.wait_for_selector("#sector-list .sector-row")
    assert MEMBER_CALLS[-1] == {"chain": [HEAT_CHAIN["buildup"]]}
    assert HEAT_CHAIN["buildup"] in page.inner_text("#sector-title")
    page.keyboard.press("Escape")
    page.locator(".heat-members").click()
    page.wait_for_selector("#sector-list .sector-row")
    page.keyboard.press("Escape")
    direct = env("2330", query="?page=heat")
    direct.wait_for_function("() => document.getElementById('heat-list').dataset.tabKey === 'rotate_out'")
    REPORT["heat"] = seen


def test_04_moving_average_tail_alignment(env):
    page = env("2330")
    _layer(page, "ma")
    page.wait_for_function("() => window.__tv2Layout.daily.maReadout")
    m = _layout(page)
    src = _ma(2150.0, tail=2141.0)
    assert m["ma"]["ma5"] == "MA5 2141", m["ma"]
    drawn = m["drawn"]["ma5"]
    assert drawn["last"] == 2141.0 and drawn["points"] == m["vis"]["end"] - m["vis"]["start"]
    assert drawn["first"] == src[530 - 120 + m["vis"]["start"]]
    REPORT["ma5"] = {"readout": m["ma"]["ma5"], "drawn": drawn}


def test_05_no_fake_zero_rr_and_single_reason(env):
    for w, h in ((1440, 900), (390, 844)):
        page = env("7765", w, h)
        shown = page.evaluate("() => document.body.innerText")
        raw = page.evaluate("() => document.getElementById('page-wave').textContent")
        assert "0.0x" not in raw and "低風報" not in raw
        assert shown.count(REASON) == 1 and raw.count(REASON) == 1
    page = env("2330")
    assert "低風報 0.7x" in page.inner_text("#action-badges")
    page.locator("#btn-scanner").click()
    page.wait_for_selector("#drawer-list .stock-row")
    rows = page.evaluate("() => Object.fromEntries([...document.querySelectorAll('#drawer-list .stock-row')].map(r => [r.dataset.symbol, r.textContent]))")
    for sid in ("2330", "2303", "2308", "2454", "7765"):
        assert "風報 0" not in rows[sid] and "低風報" not in rows[sid], rows[sid]
    assert "風報 0.6x（低風報）" in rows["3008"]
    assert rows["7765"].count(REASON) == 1
    REPORT["rr"] = {"zero_rr": 0, "reason_count": 1}


@pytest.mark.parametrize("w,h", [(390, 844), (360, 740)])
@pytest.mark.parametrize("sid", ["7765", "7766", "0050"])
def test_06_mobile_width_and_header(env, w, h, sid):
    page = env(sid, w, h)
    m = page.evaluate("""() => {
      const r = id => document.getElementById(id).getBoundingClientRect();
      const name = document.getElementById('hdr-name'), chain = document.getElementById('hdr-chain');
      const reason = document.querySelector('#action-badges .rr-reason');
      return {scrollW: document.documentElement.scrollWidth, bodyW: document.body.scrollWidth, innerW: innerWidth,
        chainH: r('hdr-chain').height, chainClip: chain.scrollWidth - chain.clientWidth,
        nameClip: name.scrollWidth - name.clientWidth, nameW: r('hdr-name').width,
        overlap: r('hdr-chain').right - r('star').left,
        reasonRight: reason ? reason.getBoundingClientRect().right : 0,
        top: r('pane-daily').top, bottom: r('pane-daily').bottom, innerH: innerHeight };
    }""")
    assert m["scrollW"] <= m["innerW"] and m["bodyW"] <= m["innerW"] and m["innerW"] == w, m
    assert m["reasonRight"] <= w and m["chainH"] >= 36, m
    assert m["nameClip"] <= 1 and m["chainClip"] <= 1 and m["overlap"] <= 0.5, m
    assert 0 < m["top"] < m["innerH"] and m["bottom"] <= m["innerH"] + 2, m
    REPORT[f"mobile_{w}_{sid}"] = {k: round(m[k]) for k in ("scrollW", "innerW", "chainH", "nameW", "top", "bottom")}


@pytest.mark.parametrize("sid,fib", [("2330", True), ("TWOII", False)])
def test_07_canvas_labels_do_not_overlap(env, sid, fib):
    page = env(sid)
    _layer(page, "pattern")
    if fib:
        _layer(page, "fib")
    m = _layout(page)
    labels = m["labels"]
    groups = {l["group"] for l in labels}
    assert {"mark", "pattern"} <= groups, labels
    if fib:
        assert {"fib", "zone"} <= groups and any(l["text"] == "反彈壓力帶" for l in labels), labels
    rects = labels + m["pins"]
    hits = sum(_hit(a, b) for i, a in enumerate(labels) for b in rects[i + 1:])
    assert hits == 0 and m["overlaps"] == 0, rects
    assert m["hud"]["y"] + m["hud"]["h"] <= m["bar"]["y"] + 0.5
    page.locator('#seg-tf [data-tf="15m"]').click()
    page.wait_for_timeout(300)
    h1 = _layout(page)["h"]
    page.locator('#seg-tf [data-tf="60m"]').click()
    page.wait_for_timeout(300)
    h2 = _layout(page)["h"]
    assert abs(h1 - m["h"]) <= 4 and abs(h2 - m["h"]) <= 4
    REPORT[f"labels_{sid}"] = {"count": len(labels), "groups": sorted(groups), "overlaps": hits, "dh": abs(h2 - m["h"])}


def test_08_desktop_ladder_gate_in_first_screen(env):
    page = env("2330")
    m = page.evaluate("""() => { const g = document.querySelector('.ladder-gate').getBoundingClientRect();
      const box = document.getElementById('guide-box');
      return {top: g.top, bottom: g.bottom, h: g.height, guideH: box.getBoundingClientRect().height,
              open: box.querySelector('details').open, scrolled: document.getElementById('side').scrollTop}; }""")
    assert m["h"] >= 20 and m["top"] > 0 and m["bottom"] <= 675 and m["scrolled"] == 0, m
    assert not m["open"] and m["guideH"] <= 36, m
    wide = "() => { const s = document.getElementById('side'); return [document.documentElement.scrollWidth - innerWidth, s.scrollWidth - s.clientWidth]; }"
    page.locator("#guide-box summary").click()
    text = page.inner_text("#guide-box")
    for part in ("過線", "破線", "目前標成主升觀察", "由近低拉到近高", "點位由來"):
        assert part in text
    assert max(page.evaluate(wide)) <= 0
    page.locator(".ladder-gate").click()
    assert page.evaluate("() => document.querySelector('details.ladder').open")
    assert max(page.evaluate(wide)) <= 0
    REPORT["ladder"] = {"bottom": round(m["bottom"]), "guideH": round(m["guideH"])}


def test_09_boundary_note_scan_help_and_target_origin(env):
    page = env("TWII")
    card = page.inner_text("#card2")
    assert card.count(BOUNDARY) == 1
    assert "確認＝防守（關鍵多空分界位）" in card and card.count("37987.42") == 2  # 合併列一次、說明一次
    assert page.locator("#card2 table.lines tr").count() == 2
    page.locator("#guide-box summary").click()
    assert page.inner_text("[data-origin='target']") == "目標：等幅滿足目標"
    other = env("2330")
    card = other.inner_text("#card2")
    assert "確認條件：站穩頸線或確認價" in card and "defense_split" not in card
    other.locator("#btn-scanner").click()
    other.locator("#strategies button", has_text="末段耗盡警戒").click()
    other.wait_for_function("() => document.getElementById('scan-help').textContent.startsWith('末段耗盡警戒')")
    drawer = other.inner_text("#drawer")
    assert OLD_HELP not in drawer and "型態吻合分數" not in drawer
    assert "今日沒有末段耗盡警戒標的。" in drawer
    REPORT["boundary"] = BOUNDARY


def _git(*args):
    try:
        out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def test_10_discipline_and_anti_patch():
    src = {n: (ROOT / n).read_text(encoding="utf-8") for n in FRONT_FILES}
    html, css, app, canvas = (src[n] for n in FRONT_FILES)
    for name, text in src.items():
        for word in BANNED:
            assert word not in text, f"{name}: {word}"
        assert not re.findall(r"""['"`][0-9]{4}['"`]""", text), name
        assert "outerHTML" not in text
    assert html.count("?v=20270102b") == 2 and "20270102a" not in html
    assert ".river-skel[hidden] { display: none !important; }" in css
    assert "\n[hidden] { display: none !important; }" in css
    assert STRICT_RR in app
    # 已移除的舊寫法不得回來。
    for gone in ("Number(r.rr1)", "Number((payload.watching_view || {}).rr1)", "indexOf('關鍵多空分界')",
                 "SCAN_HELP[state.strategy] || SCAN_HELP.WAVE_2_TO_3", "p.three_lines.rows[i]", "drawer-help"):
        assert gone not in app, gone
    assert "drawer-help" not in html and OLD_HELP not in html
    for gone in ("averages[k]?.[i] ?? bars[i]", "lastLabelY", "plot.x1 - 92"):
        assert gone not in canvas, gone
    assert not re.search(r"""["'][0-9a-f]{64}["']""", (ROOT / SELF).read_text(encoding="utf-8"))
    assert _db_sha() == START_SHA

    # 淺克隆沒有 origin/main 或共同祖先時略過範圍比對；只在新增本檔的這一棒檢查。
    if _git("rev-parse", "--verify", "--quiet", "origin/main") is None:
        return
    committed = _git("diff", "--name-only", "origin/main...HEAD")
    if committed is None:
        return
    added = set((_git("diff", "--name-only", "--diff-filter=A", "origin/main") or "").splitlines())
    added |= set((_git("ls-files", "--others", "--exclude-standard", "tests") or "").splitlines())
    if SELF not in added:
        return
    names = set(committed.splitlines()) | set((_git("diff", "--name-only", "HEAD") or "").splitlines())
    prod = {n for n in names if not n.startswith("tests/")}
    assert prod <= set(FRONT_FILES), prod
    assert not any(n.endswith(".py") for n in prod)
    assert not prod & set(LEAVE_ZERO)
