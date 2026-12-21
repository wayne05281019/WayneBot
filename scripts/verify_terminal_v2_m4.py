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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("WAYNE_SKIP_POLLING", "1")
os.environ.setdefault("WAYNE_DB_PATH", str(ROOT / "data" / "wayne_market.db"))

SYMBOLS = ("2408", "7717", "2330", "1260", "5205", "8046", "TWII")
VIEWPORTS = (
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
  out.clipped = [...document.querySelectorAll('#side, .card, .c-val, .hdr-badges, .tb-left')].filter(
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
  out.topbar_overflow = [...tb.children].some(c => c.scrollHeight > c.clientHeight + 1);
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
      capsule_text: p.capsules.map(c => c.text), pin_text: p.pins.map(c => c.text)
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
    if tape:
        page.screenshot(path=str(out_dir / f"{vp}_tape.png"))
        assert page.evaluate("window.__tv2Layout.minute.price.y0 >= 26")
        labels = page.evaluate("__tv2Layout.minute.labels.map(r=>r.text).join(' ')")
        assert all(text in labels for text in ("開", "高", "低", "即時價")), labels
        assert not page.evaluate(CHECK_JS)["panes"]["minute"]["label_overlap"]
    else:
        assert page.evaluate("window.__tv2Layout.minute.status === 'unavailable'")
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
    page.wait_for_function("document.querySelector('#pane-daily').getBoundingClientRect().right <= document.querySelector('#drawer').getBoundingClientRect().left + .5")
    page.screenshot(path=str(out_dir / f"{vp}_drawer.png"))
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
            "picked": picked, "overlay_lines": 4, "manual_switch_cleared": True}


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
    api.SCANNER_CACHE.put(("scan", path, day), api._shape_scanner(scan, status="ready", source="precomputed"))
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
            for sym in SYMBOLS:
                errors.clear()
                page.goto(f"{base}/terminal-v2/{sym}", wait_until="domcontentloaded")
                page.wait_for_function(f"window.__tv2Ready && window.__tv2Ready.symbol === '{sym}'", timeout=60000)
                page.wait_for_function("Boolean(window.__tv2Ready.live)")
                got = page.evaluate(CHECK_JS)
                robots = page.eval_on_selector('meta[name="robots"]', "m => m.content")
                shot = out_dir / f"{vp['name']}_{sym}.png"
                page.screenshot(path=str(shot))
                row = {"viewport": vp["name"], "symbol": sym, "errors": list(errors), "robots": robots, **got}
                problems = []
                if errors:
                    problems.append("console_error")
                if robots != "noindex, nofollow":
                    problems.append("robots")
                if got["discipline_clipped"]:
                    problems.append("discipline_clipped")
                if got["side_height"] > 620 or got["clipped"]:
                    problems.append(f"side={got['side_height']} clipped={got['clipped']}")
                if not got["cards_fit_viewport"]:
                    problems.append("cards_off_screen")
                if abs(got["topbar_h"] - 44) > 0.5 or abs(got["toolbar_h"] - 28) > 0.5 or got["topbar_overflow"]:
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
