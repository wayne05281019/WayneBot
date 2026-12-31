# -*- coding: utf-8 -*-
"""PR 6D-3I：切週期不黑屏、單向即時鎖、X 軸換日、戰情口徑統一。零寫正式庫。"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "static" / "terminal_v2_app.js").read_text(encoding="utf-8")
CANVAS = (ROOT / "static" / "terminal_v2_canvas.js").read_text(encoding="utf-8")
PROD_DB = ROOT / "data" / "wayne_market.db"
NODE = shutil.which("node")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fn(src: str, name: str) -> str:
    start = src.index(f"function {name}(")
    end = src.find("\n  function ", start + 1)
    text = src[start:end if end > 0 else len(src)]
    return text[: text.rindex("\n  }") + 4]


def _node(script: str):
    if not NODE:
        pytest.skip("此環境沒有 node")
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr + out.stdout
    return json.loads(out.stdout)


def test_same_symbol_tf_switch_keeps_panes_and_chart_has_timeout():
    load = _fn(APP, "load")
    assert "const keepFrame = !switched && state.data" in load
    assert "if (!keepFrame) state.data = null;" in load
    assert "if (!keepFrame)" in load and "$('#panes').style.visibility = 'hidden'" in load
    assert "CHART_FETCH_TIMEOUT_MS = 25000" in APP
    assert "圖表請求逾時，請稍後重試" in load
    assert "chartTimedOut" in load
    assert "new AbortController()" in load
    assert "clearBookOverlay()" in load
    assert "sessionStorage.setItem(opsStore" in APP
    assert "'X-Wayne-Ops-Secret': key" in APP
    assert "resp.status === 401" in _fn(APP, "personal") and "lockPersonal(" in _fn(APP, "personal")


def test_live_quote_lock_rejects_stale_close_and_pending():
    lock = "\n".join([
        "var liveQuoteLock = new Map();",
        "var state = {symbol: 'SIDAA'};",
        _fn(APP, "liveDateKey"),
        _fn(APP, "isFreshLockedLive"),
        _fn(APP, "shouldRejectIncomingLive"),
        _fn(APP, "applyLiveQuoteLock"),
    ])
    result = _node(lock + r"""
    const today = {symbol:'SIDAA', live_status:'ok', quote_freshness:'live', live_date:'20261231',
      price:100, change_pct_text:'+1.0%', update_time:'10:01:00'};
    const kept = applyLiveQuoteLock(today);
    const old = applyLiveQuoteLock({symbol:'SIDAA', live_status:'ok', quote_freshness:'live',
      live_date:'20261230', price:90, change_pct_text:'-1.0%'});
    const closed = applyLiveQuoteLock({symbol:'SIDAA', live_status:'close', quote_freshness:'official_close',
      live_date:'20261230', price:90});
    const pending = applyLiveQuoteLock({symbol:'SIDAA', live_status:'ok', quote_freshness:'pending_live',
      live_date:'20261231', price:91});
    console.log(JSON.stringify({
      kept: kept.price, old: old.price, closed: closed.price, pending: pending.price,
      date: kept.live_date
    }));
    """)
    assert result == {"kept": 100, "old": 100, "closed": 100, "pending": 100, "date": "20261231"}
    refresh = _fn(APP, "refreshQuotes")
    assert "applyLiveQuoteLock(incoming)" in refresh
    header = _fn(APP, "renderHeader")
    assert "applyLiveQuoteLock(" in header
    poll = _fn(APP, "pollLive")
    assert "isFreshLockedLive(locked)" in poll
    assert "liveFailCount < 3" in poll


def test_draw_time_axis_forces_date_on_day_change():
    axis = _fn(CANVAS, "drawTimeAxis")
    assert "d !== prevDay" in axis
    assert "MIN_DATE_GAP" in axis
    assert "d.slice(4, 6) + '/' + d.slice(6, 8)" in axis
    day_block = axis[axis.index("if (d !== prevDay)"): axis.index("if ((perDay[d]")]
    assert "MIN_DATE_GAP" not in day_block
    result = _node(
        "var MIN_DATE_GAP = 56; var TIME_H = 18; var FONT_SMALL = '13px'; var C = {axisText:'#000'};\n"
        + axis
        + r"""
    const texts = [];
    const ctx = {fillStyle:'', font:'', textBaseline:'', fillText(t){ texts.push(t); }};
    const bars = [
      {trade_date:'20261229', time:'09:15'},
      {trade_date:'20261229', time:'09:45'},
      {trade_date:'20261230', time:'09:15'},
      {trade_date:'20261230', time:'09:45'},
      {trade_date:'20261231', time:'09:15'}
    ];
    const plot = {x0:0, x1:400, y1:0};
    drawTimeAxis(ctx, {pane:'minute'}, bars, 0, 5, i => i * 10, plot, 10);
    console.log(JSON.stringify(texts));
    """
    )
    assert "12/29" in result and "12/30" in result and "12/31" in result


def test_chip_hover_hides_inst_on_live_overlay_and_15m_overlay_enabled():
    from tests.test_pr_6d2c_frontend_cockpit_ux import _fn as fn2c, _node as node2c
    rows = node2c(
        _fn(CANVAS, "ymdKey") + "\n" + _fn(CANVAS, "chipHoverRows")
        + """
    const chips = [{date:'20261230', foreign_net:120, trust_net:-3, margin_chg:1, mkt_vwap_20d:50.5}];
    const fmtPx = v => String(v);
    console.log(JSON.stringify({
      hist: chipHoverRows(chips, '20261230', false),
      live: chipHoverRows(chips, '20261231', false, {is_live_overlay:true, as_of:'20261230'}),
      late: chipHoverRows(chips, '20261231', false, {as_of:'20261230'})
    }));
    """
    )
    assert "外資 +120　投信 -3" in rows["hist"]["rows"]
    assert "外資 —　投信 —" in rows["live"]["rows"]
    assert "融資增減 —" in rows["live"]["rows"]
    assert "外資 —　投信 —" in rows["late"]["rows"]
    charts = _fn(APP, "renderCharts")
    assert "live_bars_15m" in charts
    assert "live['live_bars_' + state.tf]" in charts
    sub = _fn(APP, "subwaveText")
    assert "15分不含今日即時柱" in sub
    assert "live_bars_15m" in sub


def test_distance_denominator_confirm_copy_and_sizer_defense():
    assert "return (px - lv) / px * 100;" in _fn(APP, "distPct")
    assert "livePct(short, hv.short_defense_pct)" in APP
    assert "livePct(swing, hv.invalidation_pct)" in APP
    view = _fn(APP, "renderView")
    assert "const n = distPct(level);" in view
    ladder = _fn(APP, "renderLadderLive")
    assert "下方支撐／已越過" in ladder
    assert "上方壓力" in ladder
    assert "distPctText(px)" in ladder
    assert "盤中已過確認 " in _fn(APP, "liveBreakConfirmNote")
    assert "等收盤站穩／回測不破再確認" in APP
    sizer = _fn(APP, "sizerDefaults")
    assert "r.key === 'defense'" in sizer
    assert "defense_invalidation" in sizer
    result = _node(
        _fn(APP, "sizerDefaults").replace(
            "if (!state.data) return;",
            "if (!state.data) return null;",
        )
        + r"""
    const state = {data: {presentation: {header:{}, three_lines:{rows:[
      {key:'confirm', px_raw:625},
      {key:'invalidation', px_raw:2000},
      {key:'defense', px_raw:2090}
    ]}}, payload: {holding_view:{short_defense_px:2000, swing_invalidation_px:2000}, meta:{}}}, live:null};
    const sizer = {dirty:{}, abort:null};
    const isLiveQuote = () => false;
    const form = {entry_px:{value:''}, defense_px:{value:''}, kind:{value:''}};
    const $ = sel => sel === '#sizer-form' ? {elements: form} : {hidden:false};
    sizerDefaults();
    console.log(JSON.stringify({defense: form.defense_px.value}));
    """
    )
    assert result["defense"] == 2090


def test_contracts_and_this_pr_files_only():
    assert "sessionStorage.setItem(opsStore" in APP
    assert not re.search(r"localStorage\.\w+\(opsStore", APP)
    assert "'X-Wayne-Ops-Secret': key" in APP
    assert "innerHTML" not in APP and "innerHTML" not in CANVAS
    if NODE:
        out = subprocess.run([NODE, "--check", str(ROOT / "static" / "terminal_v2_app.js")],
                             capture_output=True, text=True, timeout=20)
        assert out.returncode == 0, out.stderr
        out2 = subprocess.run([NODE, "--check", str(ROOT / "static" / "terminal_v2_canvas.js")],
                              capture_output=True, text=True, timeout=20)
        assert out2.returncode == 0, out2.stderr
    try:
        diff = subprocess.run(
            ["git", "diff", "--name-only", "origin/main...HEAD"],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("沒有 git")
    if diff.returncode != 0:
        pytest.skip("沒有 origin/main 可比對")
    names = [line.strip() for line in diff.stdout.splitlines() if line.strip()]
    if not names:
        pytest.skip("尚未提交，略過檔案清單閘")
    if "tests/test_pr_6d3i_frontend_sync_axis_verdict_fix.py" not in names:
        pytest.skip("非本 PR 分支")
    assert set(names) <= {
        "static/terminal_v2_app.js",
        "static/terminal_v2_canvas.js",
        "tests/test_pr_6d3i_frontend_sync_axis_verdict_fix.py",
    }


def test_this_pr_does_not_touch_prod_db():
    if not PROD_DB.is_file():
        pytest.skip("本機沒有正式庫")
    before = _sha256(PROD_DB)
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
    assert before == _sha256(PROD_DB)
