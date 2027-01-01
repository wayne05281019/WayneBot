# -*- coding: utf-8 -*-
"""PR 6D-SSOT-2：快取版號淘汰、正負號唯一真相、盤後／休市分時、處置控盤。臨時庫／tmp_path，零寫正式庫。"""
from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

import chart_payload_v2 as cpv2
import structure_readout as sr
import terminal_v2_api as api

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
APP_JS = ROOT / "static" / "terminal_v2_app.js"
CANVAS_JS = ROOT / "static" / "terminal_v2_canvas.js"
PROD_PY = (
    ROOT / "structure_readout.py",
    ROOT / "terminal_v2_api.py",
)
LEAVE_ZERO = (
    ROOT / "decision_card_signals.py",
    ROOT / "leave_zero_layers.py",
    ROOT / "winrate_buypoint.py",
)
YDAY = "20261231"
CLOSED = datetime(2027, 1, 1, 11, 0, tzinfo=api.TAIPEI)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.exists() else None


@pytest.fixture(autouse=True)
def _reset():
    api.PAYLOAD_CACHE.clear()
    yield
    api.PAYLOAD_CACHE.clear()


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


def _bars(n=20, last_c=100.0, last_low=98.0, last_vol=80.0, start="20261201"):
    out = []
    base = datetime(2026, 12, 1)
    for i in range(n):
        day = (base.replace(day=1) + __import__("datetime").timedelta(days=i)).strftime("%Y%m%d")
        if i == n - 1:
            out.append(_bar(day, last_c, last_low, last_vol))
        else:
            out.append(_bar(day, 100.0 + i * 0.2, 99.0, 120.0))
    return out


def test_cache_schema_version_miss_and_hit(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    cache_dir = api.chart_payload_cache_dir(path)
    cache_dir.mkdir(parents=True)
    stale = {
        "symbol": "2330",
        "tf": "60m",
        "as_of_date": YDAY,
        "payload": {
            "meta": {"schema_version": "2.0"},
            "bars_daily": [_bar(YDAY, 100)],
        },
    }
    (cache_dir / "2330_60m_20261231.json").write_text(json.dumps(stale), encoding="utf-8")
    assert api.read_chart_payload_cache(path, "2330", "60m", YDAY) is None
    stale["payload"]["meta"].pop("schema_version")
    (cache_dir / "2330_60m_20261231.json").write_text(json.dumps(stale), encoding="utf-8")
    assert api.read_chart_payload_cache(path, "2330", "60m", YDAY) is None
    ok = {
        "symbol": "2330",
        "tf": "60m",
        "as_of_date": YDAY,
        "payload": {
            "meta": {"schema_version": cpv2.SCHEMA_VERSION},
            "bars_daily": [_bar(YDAY, 100)],
        },
    }
    (cache_dir / "2330_60m_20261231.json").write_text(json.dumps(ok), encoding="utf-8")
    assert api.read_chart_payload_cache(path, "2330", "60m", YDAY) is None
    ok["payload"]["meta"]["presentation_cache_ver"] = api.PRESENTATION_CACHE_VER
    (cache_dir / "2330_60m_20261231.json").write_text(json.dumps(ok), encoding="utf-8")
    hit = api.read_chart_payload_cache(path, "2330", "60m", YDAY)
    assert hit is not None and hit.get("cache_source") == "disk"
    rebuilt = {"symbol": "2330", "as_of_date": YDAY, "payload": {"bars_daily": [_bar(YDAY, 101)]}}
    assert api.write_chart_payload_cache_file(path, "2330", "60m", YDAY, rebuilt)
    dumped = json.loads((cache_dir / "2330_60m_20261231.json").read_text(encoding="utf-8"))
    assert dumped["payload"]["meta"]["schema_version"] == "2.1"
    assert dumped["meta"]["schema_version"] == "2.1"
    assert dumped["payload"]["meta"]["presentation_cache_ver"] == api.PRESENTATION_CACHE_VER
    assert dumped["meta"]["presentation_cache_ver"] == api.PRESENTATION_CACHE_VER


def test_dist_pct_and_line_state_signs_are_unified():
    assert api._dist_pct(87.6, 100.0) == -12.4
    assert api._dist_pct(108.5, 100.0) == 8.5
    _state, dist = api._line_state(100.0, {"direction": "bull", "defense_px": 87.6, "invalidation_px": 80.0, "confirm_px": 108.5})
    assert dist["defense"].startswith("緩衝") and "-" in dist["defense"]
    assert dist["confirm"].startswith("尚距") and "+" in dist["confirm"]
    assert api.fmt_pct(-12.4) == "-12.4%"
    assert api.fmt_pct(8.5) == "+8.5%"


def test_close_fixed_discipline_does_not_print_intraday_wait():
    payload = {
        "meta": {"symbol": "2330", "market": "twse", "as_of_date": YDAY},
        "verdict": {"primary_code": "IMPULSE_BULL", "direction": "bull", "launch_allowed": False, "alternatives": [], "elim_rows": []},
        "levels": {"confirm_px": 90.0, "defense_px": 80.0, "invalidation_px": 70.0, "targets": []},
        "bars_daily": [_bar(YDAY, 100.0)],
        "watching_view": {"confirm_px": 90.0},
        "holding_view": {},
        "support_ladder": [],
    }
    pm = api.build_presentation_model(payload, quote_mode="close_fixed")
    blob = json.dumps(pm, ensure_ascii=False)
    assert "盤中已過確認" not in blob
    assert "等收盤站穩" not in blob
    assert pm["header"]["quote_mode"] == "close_fixed"
    assert "盤後" in (pm.get("market_phase_label") or "")
    same = dict(payload)
    same["levels"] = {"confirm_px": 100.0, "defense_px": 100.0, "invalidation_px": 90.0, "targets": []}
    pm2 = api.build_presentation_model(same, quote_mode="close_fixed")
    assert "關鍵多空分界位" in pm2["discipline_1line"]["text"]
    assert "站穩 100 升格，失守 100 轉弱" not in pm2["discipline_1line"]["text"]


def test_live_tick_closed_falls_back_last_session(tmp_path, monkeypatch):
    path = str(tmp_path / "t.db")
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE minute_bars (stock_id TEXT, interval TEXT, ts TEXT, o REAL, h REAL, l REAL, c REAL, v REAL)"
    )
    con.execute("CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, stock_name TEXT)")
    con.execute("INSERT INTO daily_quotes VALUES (?,?,?)", (YDAY, "2330", "台積電"))
    for i, m in enumerate(range(540, 560)):
        ts = f"{YDAY}{m // 60:02d}{m % 60:02d}"
        con.execute(
            "INSERT INTO minute_bars VALUES (?,?,?,?,?,?,?,?)",
            ("2330", "1", ts, 100 + i, 101 + i, 99 + i, 100.5 + i, 10),
        )
    con.commit()
    con.close()
    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: YDAY)
    monkeypatch.setattr(api, "_instrument", lambda *_a, **_k: ("TWSE", False, False, False, {}))
    monkeypatch.setattr(api, "_market_open", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_fill_eod_tug_snapshot", lambda *a, **k: None)
    code, row = api.live_tick_view("2330", include_intraday=True, db_path=path, now=CLOSED)
    assert code == 200
    assert row.get("is_last_session") is True
    assert row.get("intraday_date") == "2026-12-31"
    assert len(row.get("intraday_points") or []) >= 2
    assert "休市中｜顯示最近交易日 2026-12-31 分時走勢" == row.get("intraday_note")
    empty = str(tmp_path / "empty.db")
    sqlite3.connect(empty).close()
    monkeypatch.setattr(api, "_instrument", lambda *_a, **_k: ("TWSE", False, False, False, {}))
    code2, row2 = api.live_tick_view("2330", include_intraday=True, db_path=empty, now=CLOSED)
    assert row2.get("intraday_note") == "尚無分時資料"
    assert row2.get("is_last_session") is False


def test_disposition_control_three_states_and_near_defense():
    meta = {"is_disposition": True, "start_date": "20261220", "end_date": "20261231", "match_interval_min": 20}
    strong_bars = []
    for i in range(20):
        day = f"202612{i+10:02d}" if i < 22 else "20261231"
        day = (datetime(2026, 12, 10) + __import__("datetime").timedelta(days=i)).strftime("%Y%m%d")
        vol = 50.0 if i >= 10 else 200.0
        close = 112.5 if i == 19 else 110.0 + i * 0.1
        strong_bars.append(_bar(day, close, close - 1, vol))
    strong = sr.evaluate_disposition_control(strong_bars, meta, 71.3)
    assert strong is not None and strong["active"] is True
    assert strong["status"] == "strong_control"
    assert strong["detached_structure_defense"] is True
    assert strong["defense_ref_px"] > 90
    assert strong["vol_ratio"] is not None and strong["vol_ratio"] < 0.85
    assert "分盤搓合" in strong["subwave_note"]
    assert sr.evaluate_disposition_control(strong_bars, {"is_disposition": False}, 71.3) is None

    hold_bars = []
    for i in range(20):
        day = (datetime(2026, 12, 10) + __import__("datetime").timedelta(days=i)).strftime("%Y%m%d")
        hold_bars.append(_bar(day, 110.0, 108.0, 150.0))
    hold = sr.evaluate_disposition_control(hold_bars, meta, 105.0)
    assert hold["status"] == "range_hold"
    assert hold["detached_structure_defense"] is False

    weak_bars = []
    for i in range(20):
        day = (datetime(2026, 12, 10) + __import__("datetime").timedelta(days=i)).strftime("%Y%m%d")
        close = 90.0 if i == 19 else 110.0
        weak_bars.append(_bar(day, close, close - 2, 180.0))
    weak = sr.evaluate_disposition_control(weak_bars, meta, 105.0)
    assert weak["status"] == "weakening"


def test_separate_defense_near_gap_same_structure_note():
    import pandas as pd

    days = pd.date_range("2026-11-01", periods=40, freq="D")
    df = pd.DataFrame({
        "date": [d.strftime("%Y%m%d") for d in days],
        "open": 100.0, "high": 102.0, "low": 98.0, "close": 100.0, "volume": 1000.0,
    })
    _d, _i, note = sr.separate_defense(df, 100.0, 100.4, bull=True, market="TWSE")
    assert note == "defense_invalidation_same_structure_near"


def test_frontend_contract_no_innerhtml_and_disposition_render():
    app = APP_JS.read_text(encoding="utf-8")
    canvas = CANVAS_JS.read_text(encoding="utf-8")
    added = app[app.index("function renderDispositionControl"):app.index("function renderIntent")]
    assert "innerHTML" not in added
    assert "createElement" in app
    assert "el(" in added and "textContent" in app
    assert "disposition_control" in app
    assert "日線格局：" in app
    assert "subwave_15m_trim_observation === true" in app
    assert "is_last_session === true" in app
    assert "休市｜最近交易日" in app
    assert "quote_mode === 'intraday_live'" in app
    assert "已收盤站上確認位" in app
    assert "return (lv / px - 1) * 100;" in app
    assert "目標 " in canvas and "｜" in canvas
    assert "primary_target_text" in canvas
    assert "等比例參考" in app
    proc = subprocess.run(["node", "--check", str(APP_JS)], capture_output=True, text=True, cwd=str(ROOT))
    assert proc.returncode == 0, proc.stderr or proc.stdout
    proc2 = subprocess.run(["node", "--check", str(CANVAS_JS)], capture_output=True, text=True, cwd=str(ROOT))
    assert proc2.returncode == 0, proc2.stderr or proc2.stdout


def test_anti_patch_no_symbol_floor_and_leave_zero_untouched():
    for path in PROD_PY:
        src = path.read_text(encoding="utf-8")
        assert "if symbol ==" not in src
        assert "if sid ==" not in src
        assert 'mode="floor"' not in src
        assert "invalidation_separated_by_tick" not in src
    app = APP_JS.read_text(encoding="utf-8")
    assert "innerHTML" not in app.split("function renderDispositionControl")[1][:2500]
    if _INITIAL_PROD_DB_SHA and PROD_DB.exists():
        assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
    for path in LEAVE_ZERO:
        assert path.exists()


def test_presentation_wires_disposition_and_primary_target():
    payload = {
        "meta": {
            "symbol": "5388", "market": "twse", "as_of_date": YDAY, "is_disposition": True,
            "disposition_info": {"start_date": "20261220", "end_date": "20261231", "match_interval_min": 20},
        },
        "verdict": {"primary_code": "DISPOSITION_RANGE", "direction": "bull", "launch_allowed": False, "alternatives": [], "elim_rows": []},
        "levels": {
            "confirm_px": 112.0, "defense_px": 71.3, "invalidation_px": 70.0,
            "targets": [{"target_px": 130.0, "linear_target": 130.0, "log_target": 142.0, "wave_start_px": 80.0, "wave_end_px": 120.0, "status": "open", "method_family": "swing_equal", "ratio": 1}],
        },
        "bars_daily": _bars(22, last_c=112.5, last_low=110.0, last_vol=40.0),
        "watching_view": {},
        "holding_view": {},
        "support_ladder": [],
        "structure_observations": {"subwave_15m_trim_hint": False},
    }
    # 前段放處置前大量、後段量縮
    for i, b in enumerate(payload["bars_daily"]):
        b["volume"] = 40.0 if i >= 12 else 200.0
        b["trade_date"] = (datetime(2026, 12, 10) + __import__("datetime").timedelta(days=i)).strftime("%Y%m%d")
    pm = api.build_presentation_model(payload, quote_mode="close_fixed")
    dc = pm.get("disposition_control") or {}
    assert dc.get("active") is True
    assert dc.get("status") in {"strong_control", "range_hold", "weakening"}
    assert pm.get("primary_target_px") == 130.0
    assert pm.get("log_reference_target_px") == 142.0
    assert "等比例參考" in (pm.get("log_reference_target_text") or "")
    live = api.build_presentation_model(payload, quote_mode="intraday_live")
    assert "盤中即時價位" in (live.get("market_phase_label") or "")
