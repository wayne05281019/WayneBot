# -*- coding: utf-8 -*-
"""PR 6D-6H4：Terminal v2 前端文案與座標對齊，離線 Playwright 三解析度驗證（0 外網、0 連 Render、0 寫正式庫）。"""
from __future__ import annotations

import inspect
import json
import re
import threading
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pandas as pd
import pytest

import headless_core as hc
import single_verdict as sv
import structure_readout as sr
import terminal_v2_api as api
import wave_price_basis as wpb
from tests import test_pr_6d_6e_v2_frontend_audit_fixes as base

pytestmark = pytest.mark.render
ROOT = base.ROOT
SELF = "tests/test_pr_6d_6h4_v2_frontend_alignment.py"
PROD = {"static/terminal_v2_app.js", "static/terminal_v2_canvas.js", "static/terminal_v2.html"}
PATCHES = ("if symbol ==", 'mode="floor"', "invalidation_separated_by_tick")
START_SHA = base._db_sha()
APP = (base.STATIC / "terminal_v2_app.js").read_text(encoding="utf-8")
CANVAS = (base.STATIC / "terminal_v2_canvas.js").read_text(encoding="utf-8")
VIEWS = [(1440, 900), (390, 844), (360, 740)]
REPORT: dict = {}
CASES: dict = {}

WATCH = "回測觀察線・不追高"
OLD_BREAK = ("突破確認", "已收盤站上確認位", "盤中已過確認", "已穿確認價", "已逾確認價")
GUESSED = "價格基準調整（依跳空推估，非官方除息）：此區為還原價"
OFFICIAL = "除權息填息窗：此區為還原價"
NEW_FLAGS = {"avoid_grade_structure": "暫避型態", "avoid_grade_below_ma60": "未站上季線",
             "avoid_grade_limit_lock": "連續跌停", "parabolic_chase_warn": "高乖離急漲",
             "target_recalibrated_to_confirm": "重新校準", "target_limit_down_converged": "跌停日遠目標已收斂"}


def _frame(closes):
    return pd.DataFrame([{"date": d, "open": c - 0.2, "high": c + 0.5, "low": c - 0.5, "close": c, "volume": 2000.0}
                         for d, c in zip(base._days(len(closes)), closes)])


def _body(sid, name, closes, code="DOUBLE_BOTTOM", direction="bull", defense=None, neck=None, mode="close_fixed"):
    body = base._payload("2330")
    pl, pr = body["payload"], body["presentation"]
    df = _frame(closes)
    last = float(closes[-1])
    defense = defense or round(last * 0.8, 1)
    inval = round(defense * 0.95, 1)
    scan = {"primary": {"code": code, "neckline": neck, "tier": "core_v1"}} if neck else {}
    stage = sr.confirm_stage(code, direction, df, scan, {}, "TWSE", defense_px=defense)
    bars = []
    for r in df.itertuples():
        ohlc = {"o": r.open, "h": r.high, "l": r.low, "c": r.close}
        bars.append({"trade_date": r.date, "timestamp": r.date, "volume": 2000, "ohlc_raw": ohlc, "ohlc_adj": dict(ohlc)})
    pl.update(bars_daily=bars, overlay_segments=[], daily_wave_pivots=[], pattern_bound=None, fib={})
    pl["meta"]["name"] = name
    pl["verdict"] = {"primary_code": code, "primary_name_zh": "測試型態", "direction": direction}
    pl["levels"] = dict(stage, defense_px=defense, invalidation_px=inval, targets=[])
    pl["watching_view"] = {"rr1": 2.0, "rr_pass_1_5": True, "defense_px": defense, "confirm_px": stage["confirm_px"],
                           "launch_allowed": False, "chase_hard": [], "chase_soft": []}
    pl["holding_view"] = {"short_defense_px": defense, "swing_invalidation_px": inval}
    pr["header"].update(symbol=sid, name=name, price_text=str(last), price_raw=last, badges=[], quote_mode=mode)
    pr["overlays"] = {"averages": {"adj": {}}}
    pr["three_lines"] = {"rows": [{"key": k, "label": n, "px_text": str(v), "px_adj": v, "px_raw": None}
                                  for k, n, v in (("confirm", "確認", stage["confirm_px"]), ("defense", "防守", defense),
                                                  ("invalidation", "失效", inval)) if v is not None]}
    pr["targets_view"] = {"rows": []}
    pr["primary_target_px"] = pr["primary_target_text"] = None
    pr["discipline_1line"] = {"level": "neutral", "text": "後端紀律"}
    body.update(symbol=sid, rr1=2.0)
    return body


FLAT = [100.0] * 120
RUN = [150.0] * 100 + [150.0 + 4.0 * i for i in range(20)]


def _parabolic(sid="3596", **kw):
    body = _body(sid, "智易", RUN, code="PARABOLIC_RUN", defense=190.0, **kw)
    body["payload"]["watching_view"].update(chase_hard=["ma20_bias_ge_20pct"], chase_soft=["parabolic_chase_warn"])
    return body


def _window(heuristic):
    df = _frame([100.0] * 110 + [90.0] * 10)
    day = df["date"].iloc[110]
    event = ({"ex_date": day, "kind": "啟發式", "close_before": 0, "ref_price": 0, "factor": 0.9, "source": "heuristic_gap"}
             if heuristic else {"ex_date": day, "kind": "息", "close_before": 100.0, "ref_price": 90.0, "factor": 0.9,
                                "source": "TWT49U"})
    return wpb.ex_rights_window(wpb.structure_frame(df, [event]))


def _filled(sid, heuristic):
    body = _body(sid, "騰雲" if heuristic else "官方除息", FLAT)
    w = _window(heuristic)
    body["payload"]["meta"].update(in_fill_window=w["in_fill_window"], dual_basis_note=w["dual_basis_note"])
    body["presentation"]["header"]["badges"] = api._badges(body["payload"])
    return body


def _bar(day, stamp, px, ratio=1.0):
    ohlc = {"o": px, "h": px + 10, "l": px - 10, "c": px}
    return {"trade_date": day, "timestamp": stamp, "volume": 5000, "ohlc_raw": ohlc,
            "ohlc_adj": {k: v * ratio for k, v in ohlc.items()}}


def _split():
    """除息前原始價 2000、還原比例 0.9；除息後原始價等於還原價。"""
    body = _body("2330", "台積電", [1800.0] * 120, defense=1700.0)
    days = base._days(120)
    ratio = {d: (0.9 if i < 114 else 1.0) for i, d in enumerate(days)}
    raw = {d: (2000.0 if i < 114 else 1800.0) for i, d in enumerate(days)}
    pl = body["payload"]
    pl["bars_daily"] = [_bar(d, d, raw[d], ratio[d]) for d in days]
    pl["bars_60m"] = [_bar(d, f"{d} {9 + h:02d}:00", raw[d] + (h - 2) * 4) for d in days[-20:] for h in range(5)]
    pts = [{"trade_date": days[i], "time": f"{days[i]} 11:00", "price": px, "label": lab, "wave_label": lab, "kind": kind}
           for i, px, lab, kind in ((60, 1990.0, "①", "BOTTOM"), (109, 2010.0, "②", "TOP"),
                                    (112, 1990.0, "③", "BOTTOM"), (117, 1810.0, "④", "TOP"))]
    seg = lambda a, b: {"layer": "subwave_60m_30m", "source_tf": "60m", "status": "confirmed", "start_point": a, "end_point": b}
    pl["overlay_segments"] = [seg(a, b) for a, b in zip(pts[1:], pts[2:])]
    body["industry_context"]["us_anchor"] = {"group": "費半", "ret_3d": 2.5}
    return body, seg(pts[0], pts[1])


class Handler(base.Handler):
    def do_GET(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        if parsed.path == "/api/v2/chart-payload":
            return self._send(200, CASES[qs["symbol"][0]])
        if parsed.path == "/api/v2/position-size":
            return self._send(*api.position_size_view(qs))
        return super().do_GET()


@pytest.fixture(scope="module")
def env():
    from playwright.sync_api import sync_playwright
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    root = "http://127.0.0.1:%d" % httpd.server_address[1]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        errors, live = [], []

        def open_page(body, w=1440, h=900, query=""):
            sid = body["symbol"]
            CASES[sid] = body
            while live:
                live.pop().close()
            mobile = w < 768
            ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile)
            live.append(ctx)
            ctx.route("**/*", lambda route: route.continue_() if route.request.url.startswith(root) else route.abort())
            page = ctx.new_page()
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"{root}/terminal-v2/{sid}{query}", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_function("(s) => window.__tv2Ready && window.__tv2Ready.symbol === s", arg=sid, timeout=20000)
            return page

        try:
            yield open_page
            assert not errors, errors
        finally:
            browser.close()
            httpd.shutdown()
            httpd.server_close()
            print("\nTV2_6D6H4_REPORT " + json.dumps(REPORT, ensure_ascii=False))


def _text(page, sel):
    return page.evaluate("(s) => document.querySelector(s).textContent", sel)


def _labels(page, pane):
    return page.evaluate("(n) => window.__tv2Layout[n].labels.map(l => l.text)", pane)


# ---------------------------------------------------------------- 1. 量化旗標
def _backend_flags():
    flags = set(re.findall(r'(?:hard|soft)\.append\("(\w+)"\)', inspect.getsource(hc.quant_downgrade)))
    flags |= set(re.findall(r'holds\.append\(\("(\w+)"', inspect.getsource(sv.launch_holds)))
    flags |= set(re.findall(r'quant_(?:soft|downgrade)_flags"\]\) \+ \["(\w+)"\]', inspect.getsource(sv)))
    flags |= set(re.findall(r'flags\.append\("(\w+)"\)', inspect.getsource(sr)))
    flags |= set(re.findall(r'return \w+, "(target_\w+)"', inspect.getsource(sr._calibrate_to_confirm)))
    return flags | {sr.LOCKED_DN_TARGETS_SUPPRESSED}


def test_01_every_backend_flag_has_chinese():
    table = dict(re.findall(r"(\w+): '([^']+)'", APP[APP.index("const FLAG_ZH"):APP.index("const CHASE_FLAGS")]))
    flags = _backend_flags()
    assert set(NEW_FLAGS) <= flags and len(flags) >= 20
    assert flags <= set(table), flags - set(table)


def test_02_new_flags_render_in_plain_words(env):
    body = _body("0050", "元大台灣50", FLAT)
    hard = [f for f in NEW_FLAGS if f.startswith("avoid_")]
    body["payload"]["watching_view"].update(chase_hard=hard, chase_soft=[f for f in NEW_FLAGS if f not in hard])
    page = env(body)
    view, light = _text(page, "#view-panel"), _text(page, "#action-light")
    assert "其他量化條件" not in view + light + _text(page, "#quick-verdict")
    for word in NEW_FLAGS.values():
        assert word in view, (word, view)
    assert "暫避型態" in light
    REPORT["flags"] = light


# ---------------------------------------------------------------- 2. 確認位文案
@pytest.mark.parametrize("mode", ["close_fixed", "intraday_live", ""])
def test_03_parabolic_uses_backend_watch_copy(env, mode):
    body = _parabolic(mode=mode)
    lv = body["payload"]["levels"]
    assert lv["next_stage"] == WATCH and lv["confirm_px"] < RUN[-1]
    page = env(body)
    view = _text(page, "#view-panel")
    assert _text(page, "#view-panel .v-kv.confirm").startswith(WATCH)
    assert lv["confirm_reason"] in view
    shown = view + _text(page, "#card1") + _text(page, "#card2") + _text(page, "#quick-verdict")
    for old in OLD_BREAK:
        assert old not in shown, (old, shown)
    assert _text(page, "#card1 .discipline") == "後端紀律"
    if mode == "intraday_live":
        assert "盤中在 218 之上" in view
    REPORT["watch_" + (mode or "none")] = page.evaluate(
        "() => [...document.querySelectorAll('#view-panel .v-note')].pop().textContent")
    if mode == "close_fixed":
        body["presentation"]["discipline_1line"] = {"level": "neutral", "text": ""}
        assert _text(env(body), "#card1 .discipline") == lv["confirm_reason"]


def test_04_other_watch_stage_and_normal_breakout(env):
    body = _body("2303", "聯電", FLAT, code="BOX_CONTINUATION", neck=105.0)
    lv = body["payload"]["levels"]
    assert "箱體中軸" in lv["next_stage"]
    page = env(body)
    assert _text(page, "#view-panel .v-kv.confirm").startswith(lv["next_stage"])
    assert "收盤站穩箱體中軸 105" in _text(page, "#quick-verdict")
    assert "突破確認" not in _text(page, "#view-panel") + _text(page, "#quick-verdict")

    page = env(_body("2308", "台達電", FLAT, neck=105.0))
    assert _text(page, "#view-panel .v-kv.confirm").startswith("突破確認")
    assert "尚未突破確認：先觀察，不追價" in _text(page, "#view-panel")
    assert "收盤突破確認 105" in _text(page, "#quick-verdict")
    assert "確認條件：" in _text(page, "#card2")
    page = env(_body("2454", "聯發科", FLAT, neck=95.0))
    assert "已收盤站上確認位" in _text(page, "#view-panel")
    page = env(_body("2891", "中信金", FLAT, code="BOX_CONTINUATION", direction="bear", neck=95.0, defense=110.0))
    assert _text(page, "#view-panel .v-kv.confirm").startswith("確認轉弱")


# ---------------------------------------------------------------- 3. 當沖原因
def _size(page, kind, cap):
    page.evaluate("""([k, c]) => { const f = document.getElementById('sizer-form');
      document.getElementById('sizer-out').replaceChildren();
      Object.entries({max_loss_twd: c, entry_px: 2000, defense_px: 1900, kind: k}).forEach(([n, v]) => { f.elements[n].value = v; });
      f.requestSubmit(); }""", [kind, cap])
    page.wait_for_selector("#sizer-out div", state="attached")
    return _text(page, "#sizer-out")


def test_05_zero_shares_shows_backend_reason(env):
    page = env(_body("2308", "台達電", FLAT))
    day = _size(page, "daytrade", 10000)
    assert day == "單張預估風險超過限損上限，現股當沖不支援零股"
    assert _size(page, "stock", 10) == "限損額度不足以買進 1 股"
    assert "可買 1 張" in _size(page, "daytrade", 150000)
    REPORT["sizer"] = day


# ---------------------------------------------------------------- 4. 美股照妖鏡
def test_06_us_anchor_empty_state_hidden(env):
    for anchor in (None, {"group": "", "ret_3d": None}):
        body = _body("2308", "台達電", FLAT)
        body["industry_context"]["us_anchor"] = anchor
        assert "美股照妖鏡" not in _text(env(body), "#industry-ctx-body")
    page = env(_split()[0])
    assert "美股照妖鏡 費半 +2.5%" in _text(page, "#industry-ctx-body")
    heat = env(_split()[0], query="?page=heat")
    heat.wait_for_selector(".heat-card")
    assert "美股照妖鏡" not in _text(heat, "#heat-list")


# ---------------------------------------------------------------- 5. 價格基準調整
def test_07_guessed_gap_is_not_called_ex_dividend(env):
    page = env(_filled("6870", True))
    view = _text(page, "#view-panel")
    assert GUESSED in view and "除權息填息窗" not in _text(page, "#page-wave")
    page.evaluate("document.querySelector('.view-tabs [data-side=\"holding\"]').click()")
    assert GUESSED in _text(page, "#view-panel")
    assert OFFICIAL in _text(env(_filled("2412", False)), "#view-panel")
    for extra in ({"official_ex": False}, {"source": "heuristic_gap"}):
        body = _body("2412", "中華電", FLAT)
        body["payload"]["meta"].update(in_fill_window=True, **extra)
        assert GUESSED in _text(env(body), "#view-panel")
    REPORT["basis"] = GUESSED


# ---------------------------------------------------------------- 6. 子浪字標
def test_08_subwave_labels_follow_adjusted_daily_bars(env):
    body, left = _split()
    page = env(body)
    daily, minute = _labels(page, "daily"), _labels(page, "minute")
    assert {"② 1809", "③ 1791", "④ 1810"} <= set(daily), daily
    assert {"② 2010", "③ 1990", "④ 1810"} <= set(minute), minute
    edge = page.evaluate("""([bars, seg, pres]) => window.TV2Canvas.drawPane(
      document.querySelector('#pane-daily .layer-base'), document.querySelector('#pane-daily .layer-hud'),
      {pane: 'daily', bars, segments: [seg], presentation: pres, layers: {sub: true}, basis: 'adj', tf: '60m',
       subwaveTf: '60m', live: {}, viewport: {count: 30}}).labels.map(l => l.text)""",
                         [body["payload"]["bars_daily"], left, body["presentation"]])
    assert "◀ ① 1791" in edge, edge
    REPORT["subwave"] = {"daily": daily, "minute": minute, "edge": edge}


# ---------------------------------------------------------------- 三解析度
@pytest.mark.parametrize("w,h", VIEWS)
def test_09_viewports_have_no_overflow(env, w, h):
    body = _parabolic("6870")
    filled = _filled("6870", True)
    body["payload"]["meta"].update(filled["payload"]["meta"])
    body["presentation"]["header"]["badges"] = filled["presentation"]["header"]["badges"]
    body["payload"]["watching_view"]["chase_hard"] = ["avoid_grade_below_ma60", "avoid_grade_structure"]
    page = env(body, w, h)
    page.evaluate("() => { document.getElementById('side-expand').click(); document.getElementById('sizer').open = true; }")
    page.wait_for_selector("#sizer-out div", state="attached")
    assert "現股當沖不支援零股" in _size(page, "daytrade", 10000)
    view = _text(page, "#view-panel")
    assert WATCH in view and GUESSED in view and "未站上季線" in view
    m = page.evaluate("""() => { const kv = document.querySelector('#view-panel .v-kv.confirm').getBoundingClientRect();
      return {scrollW: document.documentElement.scrollWidth, bodyW: document.body.scrollWidth, innerW: innerWidth,
              kvRight: kv.right, kvW: kv.width}; }""")
    assert m["scrollW"] <= m["innerW"] and m["bodyW"] <= m["innerW"] and m["innerW"] == w, m
    assert m["kvW"] > 0 and m["kvRight"] <= w, m
    REPORT[f"view_{w}"] = {k: round(v) for k, v in m.items()}


# ---------------------------------------------------------------- 紀律
def test_10_discipline_and_anti_patch():
    src = {n: (ROOT / n).read_text(encoding="utf-8") for n in base.FRONT_FILES}
    for name, text in src.items():
        for word in base.BANNED + PATCHES + ("outerHTML", "R/R"):
            assert word not in text, f"{name}: {word}"
        assert not re.findall(r"""['"`][0-9]{4}['"`]""", text), name
    html = src["static/terminal_v2.html"]
    assert html.count("?v=20270102d") == 2 and "20270102c" not in html
    for gone in ("'sizer-hint', '限損額度不足以買進 1 股'", "usAnchorText(us.group, us.ret_3d) : '—'",
                 "note('除權息填息窗：此區為還原價'", "bear ? '確認轉弱' : '突破確認'"):
        assert gone not in APP, gone
    for gone in ("pointText(pt)", "pointText(s.start_point)", "price: pt.price, barKey"):
        assert gone not in CANVAS, gone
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
    dirty = {n for n in (base._git("-c", "core.quotepath=off", "diff", "--name-only", "HEAD") or "").splitlines()
             if not n.startswith("docs/expert_notes/")}
    prod = {n for n in set(committed.splitlines()) | dirty if not n.startswith("tests/")}
    assert prod <= PROD, prod
    assert not any(n.endswith(".py") for n in prod) and not prod & set(base.LEAVE_ZERO)
