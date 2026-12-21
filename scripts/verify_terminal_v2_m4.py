# -*- coding: utf-8 -*-
"""Phase 4B：/terminal-v2 MacBook 視窗與互動驗收（無頭瀏覽器，不進 pytest、不上 Render）。

用法：PYTHONPATH=. python3 scripts/verify_terminal_v2_m4.py [--out DIR]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("WAYNE_SKIP_POLLING", "1")
os.environ.setdefault("WAYNE_DB_PATH", str(ROOT / "data" / "wayne_market.db"))

SYMBOLS = ("2408", "7717", "2330", "1260", "5205", "8046", "TWII")
VIEWPORTS = (
    {"name": "1440x750", "width": 1440, "height": 750, "dpr": 1},
    {"name": "1440x900", "width": 1440, "height": 900, "dpr": 1},
    {"name": "1710x1107@2x", "width": 1710, "height": 1107, "dpr": 2},
)
NO_ACTOR = ("7717", "1260")

CHECK_JS = r"""
() => {
  const out = {};
  const vh = window.innerHeight;
  const side = document.querySelector('#side').getBoundingClientRect();
  out.side_height = side.height;
  out.clipped = [...document.querySelectorAll('#side, .card, .c-val, .hdr-badges, .tb-left, .tb-status, .seg, .ranges, .scen div, .stock-row')].filter(
    e => e.scrollHeight > e.clientHeight+1 || e.scrollWidth > e.clientWidth+1).map(e => e.id || e.className);
  const c1 = document.querySelector('#card1').getBoundingClientRect();
  const disc = document.querySelector('.discipline');
  const d = disc ? disc.getBoundingClientRect() : null;
  out.discipline_text = disc ? disc.textContent : null;
  out.discipline_clipped = !d || d.top < c1.top - 0.5 || d.bottom > c1.bottom + 0.5 || d.bottom > vh + 0.5 || d.top < side.top - 0.5;
  out.cards_height = ['#card1','#card2','#card3','#card4'].reduce((s, q) => s + document.querySelector(q).getBoundingClientRect().height, 0);
  const cards = ['#card1','#card2','#card3','#card4'].map(q => document.querySelector(q).getBoundingClientRect());
  out.cards_bottom = cards[3].bottom;
  out.cards_fit_viewport = cards[3].bottom <= vh + 0.5;
  const tb = document.querySelector('#topbar');
  out.topbar_h = tb.getBoundingClientRect().height;
  const toolbar = document.querySelector('#toolbar');
  out.toolbar_h = toolbar.getBoundingClientRect().height;
  out.bar_widths = [...document.querySelectorAll('.topbar,.chart-toolbar')].map(e=>[e.scrollWidth,e.clientWidth]);
  out.topbar_overflow = out.bar_widths.some(([s,c])=>s>c) || [tb,toolbar].some(e=>
    getComputedStyle(e).whiteSpace!=='nowrap' || e.scrollHeight>e.clientHeight ||
    [...e.children].some(c=>c.scrollHeight>c.clientHeight+1));
  const minFont = sel => Math.min(...[...document.querySelectorAll(sel)].map(e=>parseFloat(getComputedStyle(e).fontSize)));
  out.level_px = minFont('.lines .px');
  out.aux_px = minFont('.c-label,.quick,.sub-ref,.hdr-ts,.range,.tb-status,.seg button,.ladder-preview,.warns,.badge,.raw-sub');
  out.trigger_px = minFont('#trigger');
  out.body_scroll = document.documentElement.scrollHeight > vh + 1;
  const text = document.body.innerText;
  out.has_prob_word = /機率|勝率/.test(text);
  const scen = document.querySelector('.scen');
  out.scenario_has_pct = scen ? /%/.test(scen.innerText) : false;
  out.actor_mentions = (text.match(/主力/g) || []).length;
  out.actor_honest = (text.match(/禁判主力/g) || []).length;
  const L = window.__tv2Layout || {};
  const overlap = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
  const panes = {};
  for (const name of ['daily', 'minute']) {
    const p = L[name];
    if (!p) { panes[name] = null; continue; }
    let capOverflow = 0, capOverlap = 0, labelOverlap = 0, labelOut = 0;
    for (const c of p.capsules) {
      if (c.x + c.w > p.W + 0.5 || c.textW > c.w + 0.5 || c.y < 0 || c.y + c.h > p.H) capOverflow++;
    }
    for (let i = 0; i < p.capsules.length; i++) for (let j = i + 1; j < p.capsules.length; j++) if (overlap(p.capsules[i], p.capsules[j])) capOverlap++;
    const lab = p.labels.concat(p.pins);
    for (let i = 0; i < lab.length; i++) for (let j = i + 1; j < lab.length; j++) if (overlap(lab[i], lab[j])) labelOverlap++;
    for (const l of p.labels) {
      if (!p.price) continue;
      if (l.x < p.plot.x0 - 0.5 || l.x + l.w > p.plot.x1 + 0.5 || l.y < p.price.y0 - 0.5 || l.y + l.h > p.price.y1 + 0.5) labelOut++;
    }
    panes[name] = {
      status: p.status, axisW: p.axisW, capsules: p.capsules.length, labels: p.labels.length, pins: p.pins.length,
      cap_overflow: capOverflow, cap_overlap: capOverlap, label_overlap: labelOverlap, label_out_of_plot: labelOut,
      dropped: p.dropped, visible: p.visible ? p.visible.count : 0, safe_top: p.price?.y0,
      capsule_text: p.capsules.map(c => c.text), pin_text: p.pins.map(c => c.text), hud:p.hud,
      time_ticks:p.timeTicks, y_ticks:p.yTicks
    };
  }
  out.panes = panes;
  return out;
}
"""


def _serve(port: int) -> ThreadingHTTPServer:
    import main

    server = ThreadingHTTPServer(("127.0.0.1", port), main.HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _get(url: str) -> int:
    try:
        with urllib.request.urlopen(url, timeout=60) as resp:
            resp.read()
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def _interaction(page, base, out_dir, vp):
    page.goto(base + "/terminal-v2/7717")
    page.wait_for_function("window.__tv2Ready?.symbol === '7717' && __tv2Ready.live")
    before = page.evaluate("__tv2Layout.minute.visible")
    assert page.evaluate("__tv2Layout.daily.visible.count") == 120
    assert page.evaluate("document.querySelector('[data-layer=sub]').classList.contains('active')")
    canvas = page.locator("#pane-minute .layer-base")
    canvas.hover(position={"x": 360, "y": 80})
    page.wait_for_function("__tv2Layout.daily.highlight && __tv2Layout.daily.highlight === __tv2Layout.minute.highlight")
    canvas.dispatch_event("wheel", {"deltaY": -120, "ctrlKey": True, "clientX": 360, "clientY": 600})
    page.wait_for_function("__tv2Layout.minute.visible.count < 15")
    day = page.evaluate("""() => {
      const d = __tv2Layout.daily, v = d.visible;
      const x = d.plot.x0 + (v.count - 9.5) * v.spacing;
      return {x, date:d.hit(x)};
    }""")
    page.locator("#pane-daily .layer-base").dblclick(position={"x": day["x"], "y": 100})
    page.wait_for_function("date => __tv2Layout.minute.visible.from <= date && __tv2Layout.minute.visible.to >= date", arg=day["date"])
    page.keyboard.press("m")
    page.wait_for_function("window.__tv2Ready?.tf === '30m'")
    page.keyboard.press("m")
    page.wait_for_function("window.__tv2Ready?.tf === 'intraday' && __tv2Ready.live")
    tape = page.evaluate("window.__tv2Layout.minute.visible?.count || 0")
    assert tape and page.evaluate("__tv2Ready.live === 'ok'"), "需有當日真實 MIS 與分時資料，不能以空畫面驗收"
    page.mouse.move(2, 2)
    page.screenshot(path=str(out_dir / f"{vp}_tape.png"))
    assert page.evaluate("window.__tv2Layout.minute.price.y0 >= 26")
    labels = page.evaluate("__tv2Layout.minute.labels.map(r=>r.text).join(' ')")
    assert all(text in labels for text in ("開", "高", "低", "即時價")), labels
    got = page.evaluate(CHECK_JS)
    m, d = got["panes"]["minute"], got["panes"]["daily"]
    assert not (m["label_overlap"] or m["cap_overlap"] or m["label_out_of_plot"] or got["topbar_overflow"])
    assert got["side_height"] <= 675 and not got["clipped"]
    assert m["time_ticks"] == [f"{t//60:02d}:{t%60:02d}" for t in range(540, 811, 30)]
    assert len(m["y_ticks"]) >= 4
    px = page.inner_text("#hdr-price")
    assert "現 " + px in d["capsule_text"] and "即時 " + px in d["hud"]
    assert "收 " + px in m["hud"] and "日量" in page.inner_text(".tb-status")
    if "20261221" in m["hud"] and "官方 20261218" in page.inner_text("#hdr-ts"):
        assert "開 775  高 775  低 734  收 743" in m["hud"]
        assert page.locator(".dist").all_text_contents() == ["緩衝 19.2%", "緩衝 22.6%"]
    page.keyboard.press("m")
    page.wait_for_function("window.__tv2Ready?.tf === '60m'")
    page.click("#star")
    page.click("#btn-scanner")
    page.locator("#strategies button").first.wait_for()
    assert page.locator("#strategies button").count() == 6
    page.click("[data-tab=watch]")
    page.locator('.stock-row[data-symbol="7717"]').wait_for()
    page.click("[data-tab=scan]")
    page.locator(".stock-row").first.wait_for()
    page.wait_for_function("document.querySelector('#drawer').getBoundingClientRect().right <= innerWidth + .5")
    width = page.locator("#drawer").bounding_box()["width"]
    assert width == 480
    page.locator(".stock-row").first.click()
    page.wait_for_function("window.__tv2Layout?.daily?.scan?.length === 4 && window.__tv2Ready.live")
    picked = page.evaluate("__tv2Ready.symbol")
    assert page.evaluate("__tv2Layout.daily.scan[0].text.startsWith('切入 ')")
    page.wait_for_function("document.querySelector('.stock-row strong').textContent !== '—'")
    assert page.evaluate(r"""[...document.querySelectorAll('#strategies button')].every(b=>/\(\d+\)$/.test(b.textContent)) &&
        [...document.querySelectorAll('.stock-row')].every(b=>{
          const price=b.querySelector('strong'), dot=b.querySelector('i');
          return dot.offsetWidth===9 && dot.offsetHeight===9 &&
            (dot.className==='normal')===!price.querySelector('.touch') &&
            ['rgb(255, 92, 92)','rgb(46, 230, 181)','rgb(203, 213, 225)'].includes(getComputedStyle(price).color);
        })""")
    page.wait_for_function("document.querySelector('#pane-daily').getBoundingClientRect().right <= document.querySelector('#drawer').getBoundingClientRect().left + .5")
    page.screenshot(path=str(out_dir / f"{vp}_drawer.png"))
    drawer = page.evaluate(CHECK_JS)
    touches = page.locator(".stock-row .touch").all_text_contents()
    if "20261218" in page.inner_text("#drawer-info") and "20261221" in m["hud"]:
        assert picked == "3045" and "觸及確認" in touches
        assert drawer["panes"]["daily"]["pin_text"] == ["▲ 遠目標 T2 139.5～T4 150.5"]
    assert not drawer["topbar_overflow"] and not drawer["clipped"], drawer
    assert not any(p["label_overlap"] or p["cap_overlap"] or p["cap_overflow"] for p in drawer["panes"].values())
    page.click("#clear-overlay")
    assert page.evaluate("!__tv2Layout.daily.scan && !__tv2Layout.minute.scan && document.querySelector('#clear-overlay').hidden")
    page.locator(".stock-row").first.click()
    page.wait_for_function("window.__tv2Layout?.daily?.scan?.length === 4")
    page.keyboard.press("ArrowDown")
    page.wait_for_function("window.__tv2Layout?.daily?.scan?.length === 4")
    if page.locator(".stock-row").count() > 1:
        assert page.evaluate("__tv2Ready.symbol") != picked
    page.keyboard.press("Escape")
    page.wait_for_function("document.querySelector('#drawer').inert")
    page.keyboard.press("/")
    page.keyboard.type("2330")
    page.keyboard.press("Enter")
    page.wait_for_function("window.__tv2Ready?.symbol === '2330'")
    assert page.evaluate("!__tv2Layout.daily.scan && !__tv2Layout.minute.scan")
    return {"viewport": vp, "default_minutes": before["count"], "tape_points": tape, "linked_hover": True,
            "zoom_below_15": True, "centered_date": day["date"], "drawer_width": width,
            "picked": picked, "overlay_lines": 4, "manual_switch_cleared": True, "clear_button": True,
            "touches": touches, "tape_hud": m["hud"], "time_ticks": len(m["time_ticks"]), "y_ticks": len(m["y_ticks"])}


def _historical_fill(page, base, out_dir, vp, api):
    # A historical card must not inherit today's quote or an unrelated official close.
    code, view = api.chart_payload_view("5205", mode="close", as_of="20261217")
    assert code == 200 and view["as_of_date"] == "20261217"
    page.route("**/api/v2/chart-payload?*", lambda route: route.fulfill(json=view))
    page.route("**/api/v2/live-tick?*", lambda route: route.fulfill(json={"live_status": "unavailable", "skip_polling": True}))
    try:
        page.goto(base + "/terminal-v2/5205")
        page.wait_for_function("window.__tv2Ready?.live")
        assert "原16.1" in page.inner_text("#card2")
        page.screenshot(path=str(out_dir / f"{vp}_5205_20261217.png"))
        return page.evaluate(CHECK_JS)
    finally:
        page.unroute_all(behavior="wait")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--out", default="/opt/cursor/artifacts/terminal_v2_m4")
    parser.add_argument("--scanner", type=Path, help="同交易日 scan_setup_candidates 的實數 JSON，避免重掃")
    args = parser.parse_args()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    server = _serve(args.port)
    base = f"http://127.0.0.1:{args.port}"
    from playwright.sync_api import sync_playwright

    import terminal_v2_api as api

    path = api._db_path()
    day = api._latest_date(path)
    scan = json.loads(args.scanner.read_text()) if args.scanner else api._read_scanner_file(path, day) or api.SCAN_COMPUTE(path, day)
    if scan["as_of_date"] != day:
        raise ValueError("選股與行情日不符")
    # Use the actual scanner cache loader so watch quotes also get the trigger levels.
    with patch.object(api, "_read_scanner_file", return_value=scan):
        assert api.scanner_view(db_path=path)[0] == 200
    report = {"legacy_live_terminal_7717": _get(base + "/live/terminal/7717"), "runs": [], "interactions": []}
    for sym in SYMBOLS:
        _get(f"{base}/api/v2/chart-payload?symbol={sym}&tf=60m&mode=close")
    failures = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for vp in VIEWPORTS:
            ctx = browser.new_context(viewport={"width": vp["width"], "height": vp["height"]}, device_scale_factor=vp["dpr"], timezone_id="Asia/Taipei")
            page = ctx.new_page()
            errors = []
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            for sym in (*SYMBOLS, "5205_20261217"):
                errors.clear()
                if sym == "5205_20261217":
                    got = _historical_fill(page, base, out_dir, vp["name"], api)
                else:
                    page.goto(f"{base}/terminal-v2/{sym}", wait_until="domcontentloaded")
                    page.wait_for_function(f"window.__tv2Ready && window.__tv2Ready.symbol === '{sym}'", timeout=60000)
                    page.wait_for_function("Boolean(window.__tv2Ready.live)")
                    got = page.evaluate(CHECK_JS)
                    page.screenshot(path=str(out_dir / f"{vp['name']}_{sym}.png"))
                robots = page.eval_on_selector('meta[name="robots"]', "m => m.content")
                row = {"viewport": vp["name"], "symbol": sym, "errors": list(errors), "robots": robots, **got}
                problems = []
                if errors:
                    problems.append("console_error")
                if robots != "noindex, nofollow":
                    problems.append("robots")
                if got["discipline_clipped"]:
                    problems.append("discipline_clipped")
                if got["side_height"] > 675 or got["clipped"]:
                    problems.append(f"side={got['side_height']} clipped={got['clipped']}")
                if (got["level_px"] or 0) < 18 or got["aux_px"] < 12.5 or got["trigger_px"] < 13:
                    problems.append("small_type")
                if not got["cards_fit_viewport"]:
                    problems.append("cards_off_screen")
                if abs(got["topbar_h"] - 48) > 0.5 or abs(got["toolbar_h"] - 34) > 0.5 or got["topbar_overflow"]:
                    problems.append("topbar_wrap")
                if got["body_scroll"]:
                    problems.append("body_scroll")
                if got["has_prob_word"] or got["scenario_has_pct"]:
                    problems.append("fake_probability")
                if sym in NO_ACTOR and got["actor_mentions"] != got["actor_honest"]:
                    problems.append("actor_misjudged")
                for name, pane in (got["panes"] or {}).items():
                    if not pane:
                        continue
                    if pane["status"] == "ok" and (pane.get("safe_top") or 0) < 26:
                        problems.append(f"{name}_hud")
                    if pane["cap_overflow"]:
                        problems.append(f"{name}_capsule_overflow")
                    if pane["cap_overlap"] or pane["label_overlap"]:
                        problems.append(f"{name}_overlap")
                    if pane["label_out_of_plot"]:
                        problems.append(f"{name}_label_out")
                row["problems"] = problems
                if problems:
                    failures.append(f"{vp['name']} {sym}: {','.join(problems)}")
                report["runs"].append(row)
            errors.clear()
            report["interactions"].append(_interaction(page, base, out_dir, vp["name"]))
            if errors:
                failures.extend(errors)
            ctx.close()
        browser.close()
    server.shutdown()
    if report["legacy_live_terminal_7717"] != 200:
        failures.append("legacy /live/terminal/7717 not 200")
    total = len(report["runs"])
    clean = sum(1 for r in report["runs"] if not r["problems"])
    summary = {
        "runs": total,
        "clean_runs": clean,
        "console_page_errors": sum(len(r["errors"]) for r in report["runs"]),
        "discipline_clipped": sum(1 for r in report["runs"] if r["discipline_clipped"]),
        "capsule_overflow": sum((p or {}).get("cap_overflow", 0) for r in report["runs"] for p in (r["panes"] or {}).values() if p),
        "core_overlap": sum(((p or {}).get("cap_overlap", 0) + (p or {}).get("label_overlap", 0)) for r in report["runs"] for p in (r["panes"] or {}).values() if p),
        "fake_probability_pages": sum(1 for r in report["runs"] if r["has_prob_word"] or r["scenario_has_pct"]),
        "actor_misjudged_7717_1260": sum(1 for r in report["runs"] if r["symbol"] in NO_ACTOR and r["actor_mentions"] != r["actor_honest"]),
        "max_cards_height": round(max(r["cards_height"] for r in report["runs"]), 1),
        "max_side_height": round(max(r["side_height"] for r in report["runs"]), 1),
        "bar_overflows": sum(r["topbar_overflow"] for r in report["runs"]),
        "min_level_px": min(r["level_px"] for r in report["runs"] if r["level_px"]),
        "min_aux_px": min(r["aux_px"] for r in report["runs"]),
        "interactions": report["interactions"],
        "legacy_live_terminal_7717": report["legacy_live_terminal_7717"],
        "failures": failures,
    }
    report["summary"] = summary
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
