# -*- coding: utf-8 -*-
"""PR 6D-6H5：選股預算檔版號、輪動排除紅燈、同卡價位、補柱狀態、指數日量與七處邊界防護。全離線、正式庫唯讀。"""
from __future__ import annotations

import copy
import hashlib
import inspect
import json
import re
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import main_force_intent as mfi
import setup_scanner as ss
import structure_readout as sr
import terminal_v2_api as api
from test_phase4a_terminal_v2 import _bar, _payload
from test_pr_6c4_rotation_tab_a_and_fixes import DAY as ROT_DAY, _seed
from test_pr_6d_6c2_v2_cache_rev_and_sparkline_bridge import AFTER, DAY, _empty_db, _rich_payload, _wire
from test_setup_scanner import _bars, _db, _trend

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
SELF = "tests/test_pr_6d_6h5_web_freeze_and_harden_a.py"
PROD_DB = ROOT / "data" / "wayne_market.db"
PROD = {"terminal_v2_api.py", "setup_scanner.py", "structure_readout.py", "main_force_intent.py"}
LEAVE_ZERO = {"decision_card_signals.py", "leave_zero_layers.py", "winrate_buypoint.py"}
PATCHES = ("if symbol ==", 'mode="floor"', "invalidation_separated_by_tick")


def _sha256(path: Path):
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _days(n: int, end: str = DAY) -> list:
    d, out = datetime.strptime(end, "%Y%m%d"), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return out[::-1]


def _daily(closes, vol=2000.0, end=DAY):
    return [_bar(d, c, c * 1.01, c * 0.99, c, vol=vol) for d, c in zip(_days(len(closes), end), closes)]


def _frame(closes):
    return pd.DataFrame([{"date": d, "open": c, "high": c * 1.005, "low": c * 0.995, "close": c, "volume": 1000.0}
                         for d, c in zip(_days(len(closes)), closes)])


def _reset():
    for cache in (api._LEVELS, api.PAYLOAD_CACHE, api.SCANNER_CACHE, api._WATCH_SYNC):
        cache.clear()
    for bucket in api._SCAN_STATE.values():
        bucket.clear()


@pytest.fixture(autouse=True)
def _clean():
    _reset()
    yield
    _reset()


# ---------------------------------------------------------------- 1. K5 預算檔版號
def _chart_4904():
    p = _rich_payload("4904")
    p["verdict"].update({"primary_code": "IMPULSE_BULL", "direction": "bull", "launch_allowed": False})
    p["levels"] = {"entry_ref_px": 103.0, "defense_px": 99.1, "invalidation_px": 99.1, "confirm_px": 108.5,
                   "next_stage": "確認向上突破", "trigger_mode": "intraday_alert",
                   "targets": [{"target_px": 111.0, "status": "open", "direction": "bull"},
                               {"target_px": 114.5, "status": "open", "direction": "bull"}]}
    p["watching_view"] = {"confirm_px": 108.5, "defense_px": 99.1, "rr1": 2.0513}
    p["bars_daily"] = _daily([120.0] * 50 + [103.0] * 10)
    return p


def _stale_file(**extra):
    row = {"symbol": "4904", "name": "遠傳", "setup_type": "BREAKOUT_READY", "as_of_date": DAY,
           "entry_ref_px": 103.0, "close_px": 103.0, "defense_px": 99.1, "invalidation_px": 99.1,
           "confirm_px": 108.5, "target_px": 108.5, "target_1_px": 108.5, "rr1": 1.41, "rr_warning": False,
           "primary_code": "IMPULSE_BULL", "direction": "bull", "match_status": "open"}
    return {"as_of_date": DAY, "candidates": [row], "exhaust_warnings": [], "bear_conflict_watchlist": [],
            "excluded": {}, "rotation_unfired": [{"symbol": "A399"}],
            "rotation_unfired_meta": {**ss.ROTATION_UNFIRED_META, "gate_rev": "6d-6h1-2"}, **extra}


def _write(path, blob):
    target = api._scanner_file(path, DAY)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(blob, ensure_ascii=False), encoding="utf-8")
    return target


def _drain():
    deadline = time.monotonic() + 10
    while api._SCAN_STATE["running"] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not api._SCAN_STATE["running"]


@pytest.mark.parametrize("extra", [{}, {"scanner_cache_rev": "6d-6h1-2"}])
def test_k5_stale_file_refreshes_once_and_matches_chart(tmp_path, monkeypatch, extra):
    path = _empty_db(tmp_path)
    _wire(monkeypatch, path)
    target = _write(path, _stale_file(**extra))
    before = target.read_bytes()
    gate, calls = threading.Event(), []

    def build(sid, *_a, **_k):
        calls.append(sid)
        gate.wait(5)
        return _chart_4904()

    monkeypatch.setattr(api, "_build_payload", build)
    monkeypatch.setattr(api, "SCAN_COMPUTE", lambda *_a: pytest.fail("舊檔只重算上榜標的"))
    monkeypatch.setattr(ss, "scan_rotation_unfired_candidates", lambda *_a, **_k: [])
    assert api._watch_levels(path, DAY, "4904") == {}
    for _ in range(3):
        code, body = api.scanner_view(DAY, db_path=path)
        assert code == 200 and body["status"] == "computing" and body["computing_eta_s"] > 0
        assert not any(body["tabs"].values())
    gate.set()
    _drain()
    assert calls == ["4904"]

    body = api.scanner_view(DAY, db_path=path)[1]
    assert body["status"] == "ready" and body["rotation_unfired"] == []
    assert body["rotation_unfired_meta"]["gate_rev"] == ss.ROTATION_GATE_REV
    (row,) = body["tabs"]["BREAKOUT_READY"]
    assert (row["target_px"], row["target_1_px"], row["rr1"]) == (111.0, 111.0, 2.05)
    assert body["risk_briefs"]["4904"]["t_ladder"] == "T4"

    code, page = api.chart_payload_view("4904", "60m", "close", as_of=DAY, db_path=path, now=AFTER,
                                        builder=lambda *_a: _chart_4904())
    assert code == 200
    first = page["presentation"]["targets_view"]["rows"][0]
    assert first["target_px"] == row["target_px"] and round(first["rr"], 2) == row["rr1"]
    assert page["risk_brief"]["t_ladder"] == body["risk_briefs"]["4904"]["t_ladder"]

    # 短效快取過期後沿用已重算的結果，磁碟舊檔不被改寫。
    api.SCANNER_CACHE.clear()
    assert api.scanner_view(DAY, db_path=path)[1]["tabs"]["BREAKOUT_READY"][0]["target_px"] == 111.0
    assert calls == ["4904"] and target.read_bytes() == before


def test_k5_current_rev_served_and_failure_hides_stale(tmp_path, monkeypatch):
    path = _empty_db(tmp_path)
    _wire(monkeypatch, path)
    monkeypatch.setattr(ss, "scan_rotation_unfired_candidates", lambda *_a, **_k: [])
    fresh = ss.refresh_scanner_rows(_stale_file(), path, DAY, build=lambda *_a, **_k: _chart_4904())
    assert fresh["scanner_cache_rev"] == ss.SCANNER_CACHE_REV
    _write(path, fresh)
    body = api.scanner_view(DAY, db_path=path)[1]
    assert body["source"] == "precomputed" and body["risk_briefs"]["4904"]["t_ladder"] == "T4"

    _reset()
    _write(path, _stale_file())
    assert api._hold_scanner_payload(path) is None
    monkeypatch.setattr(api, "_build_payload", lambda *_a: {})
    api.scanner_view(DAY, db_path=path)
    _drain()
    body = api.scanner_view(DAY, db_path=path)[1]
    assert body["status"] == "failed" and not any(body["tabs"].values())

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    assert api._scanner_rev_ok({"candidates": []}) is False


# ---------------------------------------------------------------- 2. 輪動排除紅燈
ROT_OK = {"entry_ref_px": 36.25, "defense_px": 35.7, "invalidation_px": 35.4,
          "primary_code": "BOTTOM_ABC_BOUNCE", "direction": "bull", "launch_allowed": False}


def _rot_chart(last=36.25, base=33.0, **verdict):
    return {"levels": {"defense_px": 35.7, "invalidation_px": 35.4},
            "verdict": {"primary_code": "BOTTOM_ABC_BOUNCE", "direction": "bull", "launch_allowed": False, **verdict},
            "bars_daily": _daily([base] * 50 + [38.35] * 9 + [last])}


def test_rotation_rejects_red_light():
    assert ss.ROTATION_GATE_REV == ss.ROTATION_UNFIRED_META["gate_rev"] == "6d-6h5-1"
    like_6763 = _rot_chart(quant_downgrade_flags=["bare_k_bear_conflict"], quant_launch_blocked=True)
    assert not ss.rotation_long_ok(ROT_OK, like_6763)
    assert not ss.rotation_long_ok(ROT_OK, _rot_chart())  # 未放行且當日重挫 5.5%
    assert not ss.rotation_long_ok(ROT_OK, _rot_chart(38.0, quant_soft_flags=["bare_k_bear_conflict"]))
    assert not ss.rotation_long_ok(ROT_OK, _rot_chart(38.0, risk_note="K 棒轉弱"))
    assert not ss.rotation_long_ok(ROT_OK, _rot_chart(38.0, base=45.0))  # 個股頁算出 T4
    for bad in ({"action_signal": "avoid"}, {"tier": "T4"}, {"action_text": "警戒避開｜K 棒轉弱"}):
        assert not ss.rotation_long_ok({**ROT_OK, **bad}), bad
    assert not ss.rotation_long_ok(ROT_OK, {"meta": {"is_liquidity_frozen": True}})
    assert not ss.rotation_long_ok(ROT_OK, {"watching_view": {"chase_hard": ["bare_k_bear_conflict"]}})

    assert ss.rotation_long_ok(ROT_OK)
    assert ss.rotation_long_ok({**ROT_OK, "tier": "T2"})
    assert ss.rotation_long_ok(ROT_OK, _rot_chart(38.0, quant_soft_flags=["target_recalibrated_to_confirm"]))
    assert ss.rotation_long_ok({**ROT_OK, "launch_allowed": True}, _rot_chart(launch_allowed=True))


def test_rotation_scan_drops_red_without_backfill(tmp_path, monkeypatch):
    db = tmp_path / "rot.db"
    _seed(db)
    ok = {"levels": {"defense_px": 95.0, "invalidation_px": 94.0, "confirm_px": 110.0},
          "verdict": {"primary_code": "IMPULSE_BULL", "direction": "bull"}}
    red = {"levels": ok["levels"], "verdict": {**ok["verdict"], "launch_allowed": False,
                                               "quant_downgrade_flags": ["bare_k_bear_conflict"]}}
    charts = {}
    monkeypatch.setattr("chart_payload_v2.build_chart_payload_v2", lambda sid, *_a, **_k: charts.get(sid, ok))
    pick = lambda: [r["symbol"] for r in ss.scan_rotation_unfired_candidates(str(db), as_of=ROT_DAY)]  # noqa: E731
    everyone = pick()
    assert len(everyone) >= 2
    charts[everyone[0]] = red
    assert pick() == everyone[1:]


# ---------------------------------------------------------------- 3. 同卡價位
def _card(defense, invalidation):
    return _payload(
        verdict={"primary_code": "BOTTOM_ABC_BOUNCE"},
        bars_daily=_daily([38.35] * 19 + [36.25], end="20261218"),
        levels={"entry_ref_px": 36.25, "defense_px": defense, "invalidation_px": invalidation, "confirm_px": 39.8,
                "level_note": "defense_invalidation_same_structure_near",
                "targets": [{"target_px": 42.0, "status": "open", "direction": "bull"}]},
        support_ladder=[{"price": 33.0, "label": "前低"}],
    )


def test_card_lines_text_and_rr_share_one_invalidation():
    pm = api.build_presentation_model(_card(35.7, 35.4))
    lines = {r["key"]: r for r in pm["three_lines"]["rows"]}
    assert pm["three_lines"]["defense_equals_invalidation"] is False
    assert lines["defense"]["px_adj"] == 35.7 and lines["invalidation"]["px_adj"] == 35.4
    hold, brk = pm["conditional_scenarios"]["lines"]
    assert hold.startswith(f"守住 {lines['defense']['px_text']} ")
    assert brk.startswith(f"收破 {lines['invalidation']['px_text']} ")
    rr = pm["targets_view"]["rows"][0]["rr"]
    assert round(rr, 2) == 6.76 == round((42.0 - 36.25) / (36.25 - lines["invalidation"]["px_adj"]), 2)

    same = api.build_presentation_model(_card(35.4, 35.4))
    assert same["three_lines"]["defense_equals_invalidation"] is True
    assert same["three_lines"]["rows"][-1]["merged_text"] == "防守=失效 35.4"
    assert same["conditional_scenarios"]["lines"][1].startswith("收破 35.4 ")


# ---------------------------------------------------------------- 4. 補柱與指數日量
def _no_minutes(status="partial"):
    return _payload(
        meta={"symbol": "0050", "data_status": status,
              "intraday_availability": {"60m": "unavailable", "30m": "unavailable", "count_60m": 0,
                                        "missing_reason": "missing_60m", "source_60m": "unavailable",
                                        "minute_completeness": {"count_15m": 0, "count_60m": 0, "incomplete": True}}},
        verdict={"mtf_resonance": "unavailable", "mtf_reason": "missing_60m"}, bars_60m=[], bars_30m=[])


def _ones(n):
    return [{"t": f"20261218{h:02d}05", "o": 101, "h": 106, "l": 100, "c": 105, "v": 200} for h in range(9, 9 + n)]


def _gaps(p):
    return "".join(w["text"] for w in api._health_warnings(p, "ok"))


def test_filled_60m_clears_missing_flag(monkeypatch):
    p = _no_minutes()
    assert "缺 60 分 K" in _gaps(p)
    monkeypatch.setattr(api, "_yahoo_bars_mem", lambda *_a: _ones(5))
    out = api._repair_open_hour_volume(p, "0050", "20261218")
    info = out["meta"]["intraday_availability"]
    assert len(out["bars_60m"]) == 5 and info["60m"] == "ok" and info["count_60m"] == 5
    assert info["missing_reason"] is None and info["minute_completeness"]["count_60m"] == 5
    assert out["meta"]["data_status"] == "complete" and "60 分 K" not in _gaps(out)
    assert out["verdict"]["mtf_reason"] != "missing_60m"
    assert p["meta"]["data_status"] == "partial"

    hydrated = api._hydrate_minutes_from_memory(_no_minutes(), "0050", "20261218", "60m")
    assert hydrated["meta"]["data_status"] == "complete"
    stale = api._repair_open_hour_volume(_no_minutes("stale"), "0050", "20261218")
    assert stale["meta"]["data_status"] == "stale"

    monkeypatch.setattr(api, "_yahoo_bars_mem", lambda *_a: _ones(2))
    short = api._repair_open_hour_volume(_no_minutes(), "0050", "20261218")
    assert short["meta"]["data_status"] == "partial"
    assert "60 分 K 筆數不足" in _gaps(short) and "缺 60 分 K" not in _gaps(short)
    assert api._disk_cache_rev_ok({"_cache_rev": "6d-6h3-1"}) is False


@pytest.mark.parametrize("sid,market,vol,want", [
    ("TWOII", "index", 1649693998.0, 1649694.0),
    ("OTC", "index", 1649693998.0, 1649694.0),
    ("OTC", "index", 813860.0, 813860.0),
    ("TWII", "index", 8002822.0, 8002822.0),
    ("SOX", "index", 1649693998.0, 1649693998.0),
    ("1234", "twse", 5000.0, 5000.0),
])
def test_index_header_volume_in_lots(sid, market, vol, want):
    p = _payload(meta={"symbol": sid, "market": market}, bars_daily=_daily([300.0, 302.0], vol=vol, end="20261218"))
    assert api.build_presentation_model(p)["header"]["volume"] == want
    assert p["bars_daily"][-1]["volume"] == vol


# ---------------------------------------------------------------- 防雷 1–7
def test_a1_projection_uses_taipei_clock():
    taipei = datetime.fromisoformat("2027-01-04T09:30:00+08:00")
    utc = datetime.fromisoformat("2027-01-04T01:30:00+00:00")
    got = mfi.project_session_volume(1000.0, taipei)
    assert got == pytest.approx(9000.0)
    assert mfi.project_session_volume(1000.0, utc) == got
    assert mfi.project_session_volume(1000.0, datetime(2027, 1, 4, 9, 30)) == got
    assert mfi.project_session_volume(1000.0, datetime(2027, 1, 4, 9, 30, tzinfo=timezone.utc)) == 1000.0


def _trigger(verdict, confirm=90.0, close=100.0):
    setup = {"setup_type": "BREAKOUT_READY", "defense": 80.0, "invalidation": 78.0, "confirm": confirm}
    return ss._apply_verdict_ssot(setup=setup, verdict=verdict, raw_close=close)["trigger_mode"]


def test_a2_trigger_after_merge_and_by_direction():
    assert _trigger({"direction": "bull", "confirm_px": 110.0}) == "intraday_alert"
    assert _trigger({"direction": "bull", "confirm_px": 95.0}, confirm=110.0) == "close_confirmed"
    assert _trigger({"direction": "bear", "confirm_px": 85.0}) == "intraday_alert"
    assert _trigger({"direction": "bear", "confirm_px": 105.0}, confirm=110.0) == "close_confirmed"
    assert _trigger({"direction": "bull", "confirm_px": 0}) == "intraday_alert"
    assert _trigger({"direction": "bull", "trigger_mode": "close_confirmed"}, confirm=None) == "intraday_alert"
    assert _trigger({"direction": "bull", "trigger_mode": "reclaim_watch"}) == "reclaim_watch"
    assert _trigger(None) == "close_confirmed"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("key", ["entry_ref_px", "defense_px", "invalidation_px", "target_px"])
def test_a3_non_finite_levels_become_none(key, bad):
    row = {"entry_ref_px": 100.0, "defense_px": 95.0, "invalidation_px": 90.0, "target_px": 120.0, key: bad}
    out = ss._stamp_row_levels(row)
    assert out[key] is None
    json.dumps(out, allow_nan=False)
    if key == "defense_px":
        assert out["rr1"] == 2.0
    elif key == "invalidation_px":
        # 缺失效價時沿用既有規則，退回防守價當分母。
        assert out["rr1"] == 4.0
    else:
        assert out["rr1"] is None and out["rr_warning"] is False
    assert ss._rr1(100.0, bad, 120.0) is None and ss._px(bad) is None


def test_a3_overflowing_rr_is_none():
    out = ss._stamp_row_levels({"entry_ref_px": 1e-300, "invalidation_px": 5e-324, "target_px": 1e300})
    assert out["rr1"] is None


@pytest.mark.parametrize("payload", [{}, {"levels": {}}, {"levels": None}, {"verdict": {"direction": "bear"}}])
def test_a4_empty_payload_keeps_row(payload):
    row = {"entry_ref_px": 100.0, "defense_px": 95.0, "invalidation_px": 90.0, "confirm_px": 105.0,
           "target_px": 120.0, "primary_code": "IMPULSE_BULL", "direction": "bull", "summary": "防守參考95.00"}
    keep = copy.deepcopy(row)
    out = ss.apply_chart_levels(row, payload)
    assert row == keep and out is not row
    assert out == {**keep, "levels_sync_failed": True}
    fixed = ss.apply_chart_levels(out, {"levels": {"defense_px": 96.0}})
    assert "levels_sync_failed" not in fixed and fixed["defense_px"] == 96.0


def _scan_db(tmp_path):
    db = tmp_path / "scan.db"
    _db(db, [{"id": "2330", "name": "台積電", "market": "TW", "sector": "半導體業", "frame": _bars(_trend(), volume=900)}])
    return str(db)


def test_a5_verdict_error_is_not_no_conflict(tmp_path, monkeypatch):
    db = _scan_db(tmp_path)
    monkeypatch.setattr("chart_payload_v2.build_chart_payload_v2", lambda *_a, **_k: {})
    monkeypatch.setattr("headless_core.attach_headless", lambda *_a, **_k: None)
    wave = SimpleNamespace(single_verdict={"primary_code": "IMPULSE_BULL", "direction": "bull"})
    monkeypatch.setattr("elliott_wave_engine.analyze_wave_structure", lambda *_a, **_k: wave)
    good = ss.scan_setup_candidates(db, as_of_date="20260170")
    assert good["candidates"] and "single_verdict_error" not in good["excluded"]
    assert good["scanner_cache_rev"] == ss.SCANNER_CACHE_REV

    def boom(*_a, **_k):
        raise ValueError("x")

    monkeypatch.setattr("elliott_wave_engine.analyze_wave_structure", boom)
    bad = ss.scan_setup_candidates(db, as_of_date="20260170")
    assert bad["candidates"] == [] and bad["excluded"]["single_verdict_error"] == 1
    assert bad["bear_conflict_watchlist"][0]["reason"] == "single_verdict_error: ValueError"


def test_a6_macro_levels_ignore_index_labels():
    df = _frame([100.0, 130.0, 110.0, 80.0, 105.0, 108.0])
    adj = df.assign(high=df["high"] / 2, low=df["low"] / 2)
    kw = dict(market="TWSE", close_raw=108.0)
    base = sr.macro_weekly_levels(df, adj, **kw)
    assert base["all_time_db_high"]["date"] == df["date"][1] and base["all_time_db_low"]["date"] == df["date"][3]
    for index in (pd.RangeIndex(10, 16), pd.RangeIndex(2, 8), pd.Index(list(df["date"])), pd.Index(list("fedcba"))):
        assert sr.macro_weekly_levels(df.set_axis(index), adj.set_axis(index), **kw) == base
        assert sr.macro_weekly_levels(df.set_axis(index), None, **kw) == sr.macro_weekly_levels(df, None, **kw)


@pytest.mark.parametrize("step", [1.0, -1.0])
@pytest.mark.parametrize("bull", [True, False])
def test_a7_swing_leg_never_reversed(step, bull):
    df = _frame([200.0 + step * i for i in range(70)])
    leg = sr.recent_swing_leg(df, bull=bull)
    if (step > 0) == bull:
        assert leg["start_date"] < leg["end_date"]
    else:
        assert leg is None
    # 目標推估仍用近 20 根區間寬度，不因反序而消失。
    span = sr._range_span(df, bull=bull)
    assert span and abs(span["leg_end"] - span["leg_start"]) > 0
    assert not span["start_date"] or span["start_date"] <= span["end_date"]


@pytest.mark.parametrize("bull", [True, False])
def test_a7_reversed_extremes_find_ordered_leg(bull):
    closes = [100.0 + i * 0.8 + (i % 7) for i in range(70)]
    closes[-6] += 9
    closes[-11] -= 9
    df = _frame(closes if not bull else [300.0 - c for c in closes])
    leg = sr.recent_swing_leg(df, bull=bull)
    assert leg["start_date"] < leg["end_date"]
    by_day = df.set_index("date")
    a, b = ("low", "high") if bull else ("high", "low")
    assert by_day.loc[leg["start_date"], a] == leg["leg_start"]
    assert by_day.loc[leg["end_date"], b] == leg["leg_end"]


def test_a7_ordered_fallback_leg_is_kept():
    closes = [200.0] + [150.0] * 45 + [140.0] + [150.0] * 5 + [165.0] + [155.0] * 8
    leg = sr.recent_swing_leg(_frame(closes), bull=True)
    assert leg["start_date"] < leg["end_date"] and leg["leg_start"] < leg["leg_end"]


# ---------------------------------------------------------------- 正式庫唯讀
@pytest.mark.production_db
def test_live_4904_refresh_matches_chart(monkeypatch):
    from conftest import require_production_db

    db = str(require_production_db())
    before = _sha256(PROD_DB)
    day = api._latest_date(db)
    chart = api._build_payload("4904", day, db)
    if not chart.get("bars_daily"):
        pytest.skip("這份庫沒有 4904")
    monkeypatch.setattr(ss, "scan_rotation_unfired_candidates", lambda *_a, **_k: [])
    stale = _stale_file()
    stale["candidates"][0]["setup_type"] = "BOTTOM_REBOUND"
    out = api._scan_refresh(db, day, stale)
    levels = chart["levels"]
    for row in out["candidates"]:
        assert row["target_px"] == ss._first_open_target_px(levels)
        assert (row["defense_px"], row["invalidation_px"]) == (levels["defense_px"], levels["invalidation_px"])
        assert out["chart_risk_briefs"]["4904"]["t_ladder"] == ss.chart_risk_brief(chart)["t_ladder"]
    assert _sha256(PROD_DB) == before


# ---------------------------------------------------------------- 紀律
def _git(*args):
    try:
        out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def test_discipline_and_anti_patch():
    before = _sha256(PROD_DB)
    blob = "\n".join((ROOT / n).read_text(encoding="utf-8") for n in sorted(PROD))
    for word in PATCHES:
        assert word not in blob, word
    new_src = "\n".join(inspect.getsource(f) for f in (
        ss.chart_risk_brief, ss.refresh_scanner_rows, ss._apply_verdict_ssot, ss._stamp_row_levels,
        ss.apply_chart_levels, ss.rotation_red_light, ss.rotation_long_ok, ss._day_change_pct,
        sr.recent_swing_leg, sr._range_span, sr._swing_span, sr.macro_weekly_levels, mfi.project_session_volume,
        api._three_lines, api._header_volume, api._sync_filled_60m_status, api._scanner_rev_ok,
        api._scan_refresh, api._stale_scanner_view))
    assert not re.findall(r"""["']([0-9]{4,6}[A-Z]?)["']""", new_src)
    assert not re.search(r"\b(sid|symbol|stock_id)\s*(==|in)\s*[\"'({]", new_src)
    assert "abs(defense - invalidation) / abs(close_adj) < 0.01" not in blob
    assert not re.search(r"""["'][0-9a-f]{64}["']""", (ROOT / SELF).read_text(encoding="utf-8"))
    assert _sha256(PROD_DB) == before

    # 淺克隆沒有 origin/main 或共同祖先時略過；只在新增本檔的這一棒檢查範圍。
    if _git("rev-parse", "--verify", "--quiet", "origin/main") is None:
        return
    committed = _git("diff", "--name-only", "origin/main...HEAD")
    if committed is None:
        return
    added = set((_git("diff", "--name-only", "--diff-filter=A", "origin/main") or "").splitlines())
    added |= set((_git("ls-files", "--others", "--exclude-standard", "tests") or "").splitlines())
    if SELF not in added:
        return
    dirty = {n for n in (_git("-c", "core.quotepath=off", "diff", "--name-only", "HEAD") or "").splitlines()
             if not n.startswith("docs/expert_notes/")}
    prod = {n for n in set(committed.splitlines()) | dirty if not n.startswith("tests/")}
    assert prod <= PROD, prod
    assert not any(n.startswith("static/") for n in prod) and not prod & LEAVE_ZERO
    diff = _git("diff", "-U0", "origin/main", "--", *sorted(PROD)) or ""
    plus = "\n".join(ln for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
    for word in PATCHES:
        assert word not in plus, word
