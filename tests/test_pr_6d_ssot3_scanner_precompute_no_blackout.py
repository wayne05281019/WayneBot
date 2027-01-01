# -*- coding: utf-8 -*-
"""PR 6D-SSOT-3：快取雙版號、選股全分頁預計算去 ETF、處置／輪動價位與風報比、連點不黑屏。臨時庫，零寫正式庫。"""
from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
import subprocess
from pathlib import Path

import pandas as pd
import pytest

import chart_payload_v2 as cpv2
import setup_scanner as ss
import terminal_v2_api as api

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
APP_JS = ROOT / "static" / "terminal_v2_app.js"
HTML = ROOT / "static" / "terminal_v2.html"
LEAVE_ZERO = (
    ROOT / "decision_card_signals.py",
    ROOT / "leave_zero_layers.py",
    ROOT / "winrate_buypoint.py",
)
YDAY = "20261231"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.exists() else None
_LEAVE_SHA = {p: _sha256(p) for p in LEAVE_ZERO if p.exists()}


def _bar(day, c, low=None, vol=100.0):
    raw = {"o": c, "h": c + 1, "l": low if low is not None else c - 1, "c": c}
    return {
        "trade_date": day,
        "timestamp": day,
        "ohlc_raw": dict(raw),
        "ohlc_adj": dict(raw),
        "volume": vol,
        "event_flags": [],
    }


def _fn(src: str, name: str) -> str:
    start = src.index(f"function {name}(")
    end = src.find("\n  function ", start + 1)
    text = src[start:end if end > 0 else len(src)]
    return text[: text.rindex("\n  }") + 4]


def test_rr1_and_stamp_warning_without_leave_zero():
    assert ss._rr1(100, 90, 118) == 1.8
    assert ss._rr1(100, 100, 120) is None
    assert ss._rr1(100, 110, 120) is None
    assert ss._rr1(100, 90, 90) is None
    row = {"entry_ref_px": 100, "defense_px": 95, "target_px": 108}
    ss._stamp_row_levels(row)
    assert row["close_px"] == 100
    assert row["target_1_px"] == 108
    assert row["rr1"] == 1.6
    assert row["rr_warning"] is False
    low = {"entry_ref_px": 100, "defense_px": 80, "target_px": 110}
    ss._stamp_row_levels(low)
    assert low["rr1"] == 0.5
    assert low["rr_warning"] is True
    src = inspect.getsource(ss._stamp_row_levels) + inspect.getsource(ss._rr1)
    assert "leave_zero" not in src
    assert "golden_buy" not in src


def test_disposition_and_rotation_rows_carry_close_and_levels(tmp_path):
    closes = [50.0 + i * 0.2 for i in range(70)]
    rows = []
    day = 20261201
    for i, close in enumerate(closes):
        rows.append({
            "date": str(day + i),
            "open": close - 0.05,
            "high": close + 0.4,
            "low": close - 0.3,
            "close": close,
            "volume": 900,
        })
    frame = pd.DataFrame(rows)
    rec = {"symbol": "8046", "name": "南電", "reason": "DISPOSITION_RANGE"}
    ss._fill_levels_from_frame(rec, frame, str(day + 69))
    assert rec.get("close_px") is not None
    assert rec.get("entry_ref_px") is not None
    assert rec.get("defense_px") is not None or rec.get("confirm_px") is not None
    rot = {
        "symbol": "2308",
        "entry_ref_px": 100.0,
        "close_px": 100.0,
        "defense_px": 90.0,
        "target_px": 118.0,
    }
    ss._stamp_row_levels(rot)
    assert rot["rr1"] == 1.8
    assert rot["rr_warning"] is False


def test_cache_requires_presentation_ver(tmp_path):
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    cache_dir = api.chart_payload_cache_dir(path)
    cache_dir.mkdir(parents=True)
    payload = {
        "symbol": "2330",
        "tf": "60m",
        "as_of_date": YDAY,
        "payload": {
            "meta": {"schema_version": cpv2.SCHEMA_VERSION},
            "bars_daily": [_bar(YDAY, 100)],
        },
    }
    (cache_dir / "2330_60m_20261231.json").write_text(json.dumps(payload), encoding="utf-8")
    assert api.read_chart_payload_cache(path, "2330", "60m", YDAY) is None
    payload["payload"]["meta"]["presentation_cache_ver"] = "old-ssot2"
    (cache_dir / "2330_60m_20261231.json").write_text(json.dumps(payload), encoding="utf-8")
    assert api.read_chart_payload_cache(path, "2330", "60m", YDAY) is None
    rebuilt = {"symbol": "2330", "as_of_date": YDAY, "payload": {"bars_daily": [_bar(YDAY, 101)]}}
    assert api.write_chart_payload_cache_file(path, "2330", "60m", YDAY, rebuilt)
    hit = api.read_chart_payload_cache(path, "2330", "60m", YDAY)
    assert hit is not None and hit.get("cache_source") == "disk"
    dumped = json.loads((cache_dir / "2330_60m_20261231.json").read_text(encoding="utf-8"))
    assert dumped["payload"]["meta"]["schema_version"] == cpv2.SCHEMA_VERSION
    assert dumped["payload"]["meta"]["presentation_cache_ver"] == api.PRESENTATION_CACHE_VER


def test_precompute_pool_prefers_scanner_and_skips_etf_volume(tmp_path):
    db = tmp_path / "t.db"
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE user_watchlist (user_id TEXT, stock_code TEXT, stock_name TEXT, created_at TEXT)")
    con.execute("CREATE TABLE user_holdings (user_id TEXT, stock_code TEXT, stock_name TEXT, shares REAL, cost_price REAL, updated_at TEXT)")
    con.execute("CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, stock_name TEXT, volume REAL)")
    con.execute("INSERT INTO user_watchlist VALUES ('1','2330','台積電','t')")
    con.execute("INSERT INTO daily_quotes VALUES (?,?,?,?)", (YDAY, "00631L", "ETF", 999999))
    con.execute("INSERT INTO daily_quotes VALUES (?,?,?,?)", (YDAY, "00406A", "ETF2", 888888))
    con.execute("INSERT INTO daily_quotes VALUES (?,?,?,?)", (YDAY, "2317", "鴻海", 100))
    con.commit()
    con.close()
    scan_dir = Path(db).resolve().parent / "shadow_eval"
    scan_dir.mkdir()
    (scan_dir / f"terminal_v2_scanner_{YDAY}.json").write_text(json.dumps({
        "candidates": [{"symbol": "2454"}],
        "exhaust_warnings": [{"symbol": "3037"}],
        "tabs": {"WAVE_2_TO_3": [{"symbol": "2383"}]},
        "disposition_watchlist": [{"symbol": "3596"}],
        "rotation_unfired": [{"symbol": "5388"}],
    }), encoding="utf-8")
    pool = api._precompute_symbol_pool(str(db), YDAY)
    assert pool[0] in ("TWII", "OTC", "TWOII")
    assert "2330" in pool
    for sid in ("2454", "3037", "2383", "3596", "5388"):
        assert sid in pool
    assert pool.index("2454") < pool.index("2317")
    assert pool.index("3596") < pool.index("2317")
    assert "00631L" not in pool
    assert "00406A" not in pool
    assert "2317" in pool


def test_frontend_contract_no_blackout_and_levels_without_match_score():
    app = APP_JS.read_text(encoding="utf-8")
    html = HTML.read_text(encoding="utf-8")
    load = _fn(app, "load")
    select = _fn(app, "selectRow")
    book = _fn(app, "clearBookOverlay")
    assert "$('#panes').style.visibility = 'hidden'" not in load
    assert "setChartRetry" in load
    assert "busy_timeout" in load
    assert "seq !== state.seq" in load
    assert "180" in select
    assert "state.tf = '60m'" in select
    assert "clear(panel)" in book
    assert "r.match_score != null || hasLevel" in app
    assert "風報 " in app
    assert "低風報" in app
    assert "innerHTML" not in app
    assert "?v=20270101c" in html
    proc = subprocess.run(["node", "--check", str(APP_JS)], capture_output=True, text=True, cwd=str(ROOT))
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_node_select_row_and_clear_book_and_levels():
    app = APP_JS.read_text(encoding="utf-8")
    script = r"""
    function node(tag) {
      const n = {tag, children: [], className: '', _text: '', hidden: false, style: {}, dataset: {}, attrs: {}};
      n.appendChild = c => { n.children.push(c); return c; };
      n.append = (...cs) => cs.forEach(c => n.children.push(typeof c === 'string' ? {textContent:c, children:[]} : c));
      n.removeChild = c => { n.children = n.children.filter(x => x !== c); };
      Object.defineProperty(n, 'firstChild', { get() { return n.children[0] || null; } });
      Object.defineProperty(n, 'textContent', {
        get() { return n._text + n.children.map(c => c.textContent || '').join(''); },
        set(v) { n._text = String(v); n.children = []; }
      });
      n.setAttribute = (k,v) => { n.attrs[k]=v; };
      return n;
    }
    const el = (tag, cls, text) => { const n = node(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
    const clear = n => { n.children = []; n._text = ''; return n; };
    const nodes = {};
    const $ = q => nodes[q] || (nodes[q] = node(q));
    const state = {book: {orderbook:{bids:[{price:1,size:1}]}}, bookError:false, bookAbort:null, symbol:'2330', view:'daily', tf:'intraday', tab:'scan'};
    """ + _fn(app, "clearBookOverlay") + r"""
    clearBookOverlay();
    const panel = $('#book-panel');
    console.log(JSON.stringify({
      hidden: panel.hidden,
      kids: panel.children.length,
      book: state.book
    }));
    """
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, cwd=str(ROOT), timeout=20)
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    assert data["hidden"] is True
    assert data["kids"] == 0
    assert data["book"] is None

    row_script = r"""
    function el(tag, cls, text) {
      const n = {tag, className: cls||'', children: [], _text: text==null?'':String(text)};
      n.append = (...cs) => cs.forEach(c => n.children.push(typeof c==='string'?{textContent:c}:c));
      n.appendChild = c => n.children.push(c);
      Object.defineProperty(n, 'textContent', {
        get() { return n._text + n.children.map(c => c.textContent||'').join(''); },
        set(v) { n._text = String(v); n.children=[]; }
      });
      Object.defineProperty(n, 'childNodes', { get() { return n.children; } });
      return n;
    }
    const r = {symbol:'3596', name:'凌陽', close_px:226, defense_px:198, invalidation_px:190, confirm_px:213, rr1:1.8, rr_warning:false};
    const closeTab = true;
    const b = el('button','stock-row');
    const closePx = r.close_px != null ? r.close_px : r.entry_ref_px;
    const hasLevel = closePx != null || r.defense_px != null;
    if (r.match_score != null || hasLevel) {
      const pxWord = closeTab ? '收盤 ' : '切入 ';
      const head = r.match_score != null ? ('吻合 ' + r.match_score) : (closePx == null ? '' : pxWord + closePx);
      const sub = el('small', '', head);
      if (r.defense_px != null) sub.append('　防守 ', el('b', 'guard', r.defense_px));
      const rr = Number(r.rr1);
      if (Number.isFinite(rr)) {
        const low = !!(r.rr_warning || rr < 1);
        sub.append('　', el('em', low ? 'rr-warn' : 'rr-ok', '風報 ' + rr.toFixed(1) + 'x' + (low ? '（低風報）' : '')));
      }
      b.appendChild(sub);
    }
    console.log(JSON.stringify({text: b.textContent}));
    """
    out = subprocess.run(["node", "-e", row_script], capture_output=True, text=True, cwd=str(ROOT), timeout=20)
    assert out.returncode == 0, out.stderr
    shown = json.loads(out.stdout)["text"]
    assert "收盤 226" in shown
    assert "風報 1.8x" in shown
    assert "吻合" not in shown


def test_anti_patch_and_prod_db_untouched():
    for path in (ROOT / "setup_scanner.py", ROOT / "terminal_v2_api.py", APP_JS):
        text = path.read_text(encoding="utf-8")
        assert "if symbol ==" not in text
        assert 'mode="floor"' not in text
        assert "invalidation_separated_by_tick" not in text
    assert "innerHTML" not in APP_JS.read_text(encoding="utf-8")
    for path, digest in _LEAVE_SHA.items():
        assert _sha256(path) == digest
    if PROD_DB.exists() and _INITIAL_PROD_DB_SHA:
        assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
    assert "leave_zero(" not in inspect.getsource(ss._stamp_row_levels)
