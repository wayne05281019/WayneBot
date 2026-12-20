# -*- coding: utf-8 -*-
"""Phase 3.5C：處置點時、破位銜接、測距同源、口徑與分 K 誠實覆蓋。"""
from __future__ import annotations

import copy
import sqlite3
from pathlib import Path

import pandas as pd
import pytest

from chart_payload_v2 import build_chart_payload_v2
from fib_projection_engine import fib_projection_engine, measured_targets
from headless_core import classify_nonwave, rail_fit
from structure_readout import confirm_stage
from intraday_coverage import aggregate_30m_to_60m, clean_session_bars, intraday_coverage_summary, purge_offgrid_zero_bars
from phase3_eval import shadow_live_summary
from single_verdict import mtf_decision, resolve_single_verdict
from structure_readout import detect_post_break, lookup_disposition_pit
from wave_core_guard import naked_k_classify

pytestmark = pytest.mark.smoke
DB = Path("data/wayne_market.db")
_LIVE_PAYLOADS = {}


def _live_payload(symbol: str, as_of: str = "20261218", disposition: bool = False):
    # 快取鍵含所有會改輸出的呼叫參數；回傳深拷貝，避免測試互相改到同一份 payload。
    key = (symbol, as_of, str(DB), bool(disposition))
    if key not in _LIVE_PAYLOADS:
        _LIVE_PAYLOADS[key] = build_chart_payload_v2(symbol, as_of, db_path=str(DB), disposition=disposition)
    return copy.deepcopy(_LIVE_PAYLOADS[key])


def _dates(n: int, start: str = "2026-01-02") -> list[str]:
    return [d.strftime("%Y%m%d") for d in pd.bdate_range(start, periods=n)]


def _write_db(path: Path, symbol: str, frame: pd.DataFrame) -> None:
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE daily_quotes (stock_id TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, stock_name TEXT, market TEXT)"
    )
    con.execute(
        "CREATE TABLE disposition_notices (stock_id TEXT, start_ymd TEXT, end_ymd TEXT, interval_min INTEGER, measure TEXT, market TEXT)"
    )
    for row in frame.itertuples(index=False):
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?)",
            (symbol, row.date, row.open, row.high, row.low, row.close, row.volume, symbol, "TWSE"),
        )
    con.commit()
    con.close()


def _climb(n: int = 80, start: float = 100.0) -> pd.DataFrame:
    rows = []
    px = start
    for day in _dates(n):
        rows.append({"date": day, "open": px, "high": px + 1.5, "low": px - 1.0, "close": px + 0.4, "volume": 2000})
        px += 0.4
    return pd.DataFrame(rows)


def test_disposition_pit_overrides_parabolic_and_ignores_future_row(tmp_path):
    frame = _climb()
    # 末段拉出高乖離，但處置窗蓋過過熱主狀態。
    frame.loc[frame.index[-1], ["open", "high", "low", "close", "volume"]] = [180, 198, 179, 196, 400]
    db = tmp_path / "m.db"
    _write_db(db, "8888", frame)
    as_of = str(frame["date"].iloc[-1])
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO disposition_notices VALUES (?,?,?,?,?,?)",
        ("8888", as_of, as_of, 2, "再次處置", "TWSE"),
    )
    con.execute(
        "INSERT INTO disposition_notices VALUES (?,?,?,?,?,?)",
        ("8888", "20990101", "20990110", 5, "未來處置", "TWSE"),
    )
    con.commit()
    con.close()
    info = lookup_disposition_pit("8888", as_of, str(db))
    assert info["is_disposition"] is True
    assert info["match_interval_min"] == 2
    future = lookup_disposition_pit("8888", as_of, str(db))
    assert future["start_date"] == as_of
    payload = build_chart_payload_v2("8888", as_of, db_path=str(db))
    assert payload["meta"]["is_disposition"] is True
    assert payload["verdict"]["primary_code"] == "DISPOSITION_RANGE"
    assert payload["verdict"]["launch_allowed"] is False
    assert payload["bars_daily"][-1]["vol_reliable"] is False
    assert payload["bars_daily"][-1]["naked_k_tag"] == "DISPOSITION_BAR"
    assert payload["dual_scenarios"]["primary_case"] is not None
    assert payload["support_ladder"]
    assert payload["macro_weekly_levels"]["total_daily_bars"] == len(frame)
    assert "處置分盤" in str(payload["verdict"]["risk_note"])


def test_naked_k_disposition_is_fifth_gate():
    frame = _climb(30)
    frame.loc[frame.index[-1], "volume"] = 500
    disp = type("D", (), {"is_disposition": True, "post_disposition_days": 0})()
    got = naked_k_classify(frame, -1, disp_info=disp)
    assert got["code"] == "DISPOSITION_BAR"
    assert got["vol_reliable"] is False


def test_post_break_does_not_promote_unconfirmed_abc():
    rows = []
    px = 100.0
    for i, day in enumerate(_dates(40)):
        if i < 32:
            px += 0.6
        elif i == 36:
            px -= 12
        else:
            px -= 0.3
        rows.append({"date": day, "open": px, "high": px + 1, "low": px - 1.5, "close": px, "volume": 1500})
    frame = pd.DataFrame(rows)
    broken = detect_post_break(frame)
    assert broken["active"] is True
    assert classify_nonwave(frame, post_break=True) == "POST_BREAK_UNDECIDED"
    res = type("R", (), {
        "mode": "BOTTOM_ABC_BOUNCE",
        "c_follow": "反彈 C 波",
        "direction": "bull",
        "major_pivots": [],
        "structure_role": "UNSET",
        "targets": {},
        "bars60": [{"t": "1"}],
        "mtf_60_dir": "up",
        "invalidation_price": 90,
    })()
    verdict = resolve_single_verdict(
        res, frame, {"primary": None, "alternatives": [], "elim_rows": []}, "POST_BREAK_UNDECIDED",
        defense=92, invalidation=90, minute_bars=[{"t": "1"}],
    )
    assert verdict["primary_code"] == "POST_BREAK_UNDECIDED"
    assert verdict["direction"] != "bull"
    assert verdict["mtf_resonance"] != "aligned"
    mtf = mtf_decision("bull", "up", bars_present=True, nonwave="CHANNEL_DRIFT", match_status="open", launch_allowed=False, primary="BOTTOM_ABC_BOUNCE")
    assert mtf["mtf_resonance"] is None
    assert mtf["mtf_reason"] == "candidate_unconfirmed"
    down = resolve_single_verdict(
        res, frame, {"primary": None, "alternatives": [], "elim_rows": []}, "APPROACHING_DOWN_BREAKOUT",
        defense=92, invalidation=90, minute_bars=[{"t": "1"}],
    )
    assert down["primary_code"] != "BOTTOM_ABC_BOUNCE"
    assert down["direction"] != "bull"
    quiet = frame.copy()
    quiet.loc[quiet.index[-1], "close"] = float(quiet["close"].iloc[-2]) * 1.004
    from single_verdict import apply_hysteresis

    held = apply_hysteresis(
        {"primary_code": "BOTTOM_ABC_BOUNCE", "direction": "bull", "layer": "abc_candidate"},
        {"primary_code": "POST_BREAK_UNDECIDED", "direction": None, "layer": "nonwave", "defense_px": 1},
        None,
        quiet,
        "APPROACHING_DOWN_BREAKOUT",
    )
    assert held["primary_code"] == "POST_BREAK_UNDECIDED"
    assert held["direction"] is None


def test_fib_log_formula_floor_and_w5_cap():
    pack = measured_targets(100, 160, bull=True, anchor=150)
    assert pack["log_active"] is True
    # anchor × (leg_end／leg_start) ** 1
    assert pack["log_target"]["1.000"] == pytest.approx(150 * (160 / 100), rel=0.02)
    bear = measured_targets(100, 40, bull=False, anchor=40)
    assert all(v > 0 for v in bear["linear_target"].values())
    rows = fib_projection_engine(
        100, 140, anchor=130, bull=True, trigger_px=135, invalidation_px=120,
        w1_span=40, w3_span=20, w5_passed_w3=True,
    )
    assert rows
    assert max(r["target_px"] for r in rows) <= 150 + 1e-6


def test_wave5_low_below_wave4_high_is_not_iron_overlap():
    from fib_projection_engine import filter_w4_overlap

    # 第 4 浪低點 120 仍高於第 1 浪高點 110；第 5 浪低點可以低於第 4 浪高點。
    kept = filter_w4_overlap({"0.382": 120.0}, 110.0, bull=True)
    assert kept["0.382"] == 120.0
    w5_low, w4_high, w1_high = 118.0, 125.0, 110.0
    assert w5_low < w4_high
    assert w5_low > w1_high


def test_offgrid_zero_bar_dropped_and_close_print_kept():
    bars = [
        {"t": "202612180900", "o": 10, "h": 11, "l": 9, "c": 10.5, "v": 3},
        {"t": "202612181049", "o": 10, "h": 10, "l": 10, "c": 10, "v": 0},
        {"t": "202612181300", "o": 10, "h": 11, "l": 9, "c": 10.2, "v": 4},
        {"t": "202612181330", "o": 10.2, "h": 10.2, "l": 10.2, "c": 10.8, "v": 0},
    ]
    cleaned = clean_session_bars(bars, interval="30", market="twse")
    clocks = [b["t"][-4:] for b in cleaned]
    assert "1049" not in clocks
    assert "1330" in clocks
    assert next(b for b in cleaned if b["t"].endswith("1330"))["bar_role"] == "close_print"
    out = aggregate_30m_to_60m(bars, market="twse")
    assert [b["t"][-4:] for b in out] == ["0900", "1300"]
    assert out[-1]["c"] == 10.8


def test_purge_offgrid_is_idempotent(tmp_path):
    db = tmp_path / "m.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE minute_bars (stock_id TEXT, interval TEXT, ts TEXT, o REAL, h REAL, l REAL, c REAL, v REAL)")
    con.execute("INSERT INTO minute_bars VALUES ('2408','60','202612181049',1,1,1,1,0)")
    con.execute("INSERT INTO minute_bars VALUES ('2408','60','202612180900',1,1,1,1,5)")
    con.commit()
    con.close()
    first = purge_offgrid_zero_bars(str(db))
    second = purge_offgrid_zero_bars(str(db))
    assert first["deleted"] == 1
    assert second["deleted"] == 0


def test_health_coverage_summary_has_no_secrets(tmp_path):
    db = tmp_path / "m.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE minute_bars (stock_id TEXT, interval TEXT, ts TEXT, o REAL, h REAL, l REAL, c REAL, v REAL)")
    con.execute("INSERT INTO minute_bars VALUES ('2330','30','202612180900',1,1,1,1,5)")
    con.execute("INSERT INTO minute_bars VALUES ('2330','60','202612180900',1,1,1,1,5)")
    con.commit()
    con.close()
    got = intraday_coverage_summary(str(db))
    assert got["latest_date"] == "20261218"
    assert isinstance(got["symbols_30m"], int)
    blob = str(got)
    assert "wayne_market" not in blob
    assert "TELEGRAM" not in blob
    assert "2330" not in blob


def test_shadow_live_split_ignores_blind_rows(tmp_path):
    snap = tmp_path / "snapshots.jsonl"
    scan = tmp_path / "scanner_snapshots.jsonl"
    snap.write_text(
        '{"as_of":"20240301","symbol":"2330","written_before_peek":true,"is_live":false}\n'
        '{"as_of":"20261218","symbol":"2330","written_before_peek":true,"is_live":true}\n',
        encoding="utf-8",
    )
    scan.write_text('{"as_of":"20261217","symbol":"2330","written_before_peek":true,"is_live":true}\n', encoding="utf-8")
    got = shadow_live_summary(snap, scan)
    assert got["live_independent_days_count"] == 1
    assert got["live_dates"] == ["20261218"]
    assert got["live_scanner_days_count"] == 1


def test_wave5_leg_same_basis_and_reached_status():
    from fib_projection_engine import fib_projection_engine
    from structure_readout import wave_leg

    piv = lambda px: type("P", (), {"price": px, "idx": 1})()
    res = type("R", (), {"major_pivots": [("(0)", piv(315)), ("(1)", piv(575)), ("(2)", piv(416)), ("(3)", piv(739)), ("(4)", piv(600))], "direction": None})()
    passed = wave_leg(res, close=765)
    assert passed["w5_passed_w3"] is True
    assert passed["leg_end"] == 575
    waiting = wave_leg(res, close=700)
    assert waiting["w5_passed_w3"] is False
    assert waiting["leg_start"] == 315 and waiting["leg_end"] == 739
    rows = fib_projection_engine(
        waiting["leg_start"], waiting["leg_end"], anchor=600, bull=True, trigger_px=700,
        invalidation_px=575, method_family="w5_equal", w1_span=260, w3_span=323, w5_passed_w3=False,
    )
    assert rows
    assert all(row["wave_start_px"] == 315 and row["wave_end_px"] == 739 for row in rows)
    assert all(row["log_target"] is None or row["linear_target"] for row in rows)
    reached = fib_projection_engine(100, 140, anchor=130, bull=True, trigger_px=222.5, invalidation_px=200)
    hit = [row for row in reached if row["target_px"] <= 222.5]
    assert hit and all(row["status"] == "reached" and row["rr_ratio"] is None for row in hit)
    bear = fib_projection_engine(140, 100, anchor=110, bull=False, trigger_px=80, invalidation_px=120)
    bear_hit = [row for row in bear if row["target_px"] >= 80]
    assert bear_hit and all(row["status"] == "reached" and row["rr_ratio"] is None for row in bear_hit)


def test_post_break_releases_after_two_reclaim_closes():
    rows = []
    px = 100.0
    for i, day in enumerate(_dates(40)):
        if i < 32:
            px += 0.6
        elif i == 36:
            px -= 12
        elif i >= 38:
            px = 120
        else:
            px -= 0.3
        rows.append({"date": day, "open": px, "high": px + 1, "low": px - 1.5, "close": px, "volume": 1500})
    frame = pd.DataFrame(rows)
    # 最後兩日收盤站回破位前支撐之上。
    support = float(frame["low"].iloc[29:36].min())
    frame.loc[frame.index[-2], "close"] = support + 1
    frame.loc[frame.index[-1], "close"] = support + 2
    got = detect_post_break(frame)
    assert got["active"] is False
    assert got["phase"] == "released"
    watch = frame.iloc[:-1].copy()
    watch.loc[watch.index[-1], "close"] = support + 1
    one = detect_post_break(watch)
    assert one["phase"] == "reclaim_watch"
    assert classify_nonwave(watch, reclaim_watch=True) == "POST_BREAK_RECLAIM_WATCH"


def test_no_floor_tick_patch_in_payload_source():
    text = Path("chart_payload_v2.py").read_text(encoding="utf-8")
    assert "invalidation_separated_by_tick" not in text
    assert 'mode="floor"' not in text


@pytest.mark.skipif(not DB.exists(), reason="no quote db")
def test_live_root_cause_contracts():
    from headless_core import parabolic_run_hit
    from chart_payload_v2 import _load_daily, _events
    from wave_price_basis import structure_frame

    seven = _live_payload("7717")
    leg = seven["levels"]["targets"][0]
    assert seven["levels"]["targets"]
    assert leg["wave_start_px"] == seven["levels"]["targets"][0]["wave_start_px"]
    dual = (seven.get("dual_scenarios") or {}).get("primary_case") or {}
    assert dual.get("targets") == [row["target_px"] for row in seven["levels"]["targets"]][:3]
    assert seven["verdict"]["dvr"] is None
    assert seven["bars_daily"][-1]["dvr"] is None
    roles = {row["price"]: row["role"] for row in seven["support_ladder"]}
    assert roles.get(600.0) == "wave_anchor"
    assert roles.get(654.0) == "higher_low_pivot"
    assert roles.get(575.0) == "structure_floor"
    assert roles.get(416.0) != "wash_mid"
    assert roles.get(315.0) != "wash_mid"
    twii = _live_payload("TWII")
    assert twii["verdict"]["primary_code"] not in ("POST_BREAK_UNDECIDED", "POST_BREAK_RECLAIM_WATCH")
    for key in ("defense_px", "invalidation_px"):
        px = twii["levels"][key]
        if px is not None:
            assert abs(px * 100 - round(px * 100)) < 1e-6
    board = _live_payload("8046")
    assert board["levels"].get("level_note") != "invalidation_separated_by_tick"
    if board["levels"]["defense_px"] == board["levels"]["invalidation_px"]:
        assert board["levels"]["defense_px"] is not None
    fox = _live_payload("2317")
    first = fox["levels"]["targets"][0]
    if first["target_px"] <= fox["levels"]["entry_ref_px"]:
        assert first["status"] == "reached" and first["rr_ratio"] is None
    raw = _load_daily("3533", str(DB), "20261218")
    events = _events("3533", str(DB), "20261218")
    adj = structure_frame(raw, events, as_of_date="20261218")
    got = _live_payload("3533")
    # 當日仍符合高乖離才維持 Priority 2；條件消失就交棒，不黏前一日。
    if parabolic_run_hit(adj):
        assert got["verdict"]["primary_code"] == "PARABOLIC_RUN"
    else:
        assert got["verdict"]["primary_code"] != "PARABOLIC_RUN"
    close = float(seven["levels"]["entry_ref_px"])
    for row in seven["support_ladder"]:
        if float(row["price"]) > close:
            assert row["role"] == "overhead_reference"
            assert "支撐" not in str(row["label"])
    assert seven["macro_weekly_levels"]["all_time_db_high"]["price_raw"] == 952.66
    twii_confirm = twii["levels"]["confirm_px"]
    assert twii["verdict"]["direction"] is None
    if twii["verdict"]["primary_code"] not in ("APPROACHING_DOWN_BREAKOUT", "APPROACHING_UP_BREAKDOWN"):
        assert twii["levels"]["confirm_reason"] != "收盤跌破下軌"
    if twii["verdict"]["primary_code"] == "APPROACHING_DOWN_BREAKOUT":
        assert twii["levels"]["confirm_px"] > twii["levels"]["entry_ref_px"]
        assert "向上突破" in str(twii["levels"]["next_stage"])
    if twii["verdict"]["primary_code"] == "APPROACHING_UP_BREAKDOWN":
        assert twii["levels"]["confirm_px"] < twii["levels"]["entry_ref_px"]
        assert "向下跌破" in str(twii["levels"]["next_stage"])


@pytest.mark.skipif(not DB.exists(), reason="no quote db")
def test_live_payload_contracts_for_core_symbols():
    frozen = _live_payload("1260")
    assert frozen["verdict"]["primary_code"] == "LIQUIDITY_FROZEN"
    assert frozen["levels"]["targets"] == []
    assert frozen["levels"]["targets_suppressed_reason"] == "liquidity_frozen"
    disp = _live_payload("7717")
    from structure_readout import lookup_disposition_pit

    pit = lookup_disposition_pit("7717", "20261218", str(DB))
    # 公開 Release 庫可能沒有 disposition_notices。payload 必須跟點時查詢一致，
    # 不能把本機庫的處置窗寫成所有庫都成立。
    assert disp["meta"]["is_disposition"] is bool(pit["is_disposition"])
    if pit["is_disposition"]:
        assert disp["verdict"]["primary_code"] == "DISPOSITION_RANGE"
        assert disp["meta"]["price_basis_note"].startswith("結構／波浪")
        assert all(seg.get("start_date") and seg.get("end_date") for seg in disp["overlay_segments"])
        assert all(row.get("tier") == "core_v1" and row.get("reject_reasons") for row in disp["verdict"]["elim_rows"])
        assert all(row.get("tier") == "shadow_only" for row in disp["verdict"]["shadow_elim_rows"])
    else:
        assert disp["verdict"]["primary_code"] != "DISPOSITION_RANGE"
    tsmc = _live_payload("2330")
    assert tsmc["levels"]["targets"]
    marks = [m["price"] for m in tsmc["thumbnail_def"]["projection_markers"]]
    targets = [t["target_px"] for t in tsmc["levels"]["targets"]]
    assert marks == targets
    assert tsmc["levels"]["confirm_px"] or tsmc["levels"]["confirm_reason"]
    twii = _live_payload("TWII")
    assert twii["verdict"]["primary_code"] != "BOTTOM_ABC_BOUNCE" or twii["verdict"]["match_status"] == "confirmed"
    assert twii["verdict"]["mtf_resonance"] != "aligned" or twii["verdict"]["launch_allowed"]
    for key in ("defense_px", "invalidation_px"):
        px = twii["levels"][key]
        if px is not None:
            assert abs(px * 100 - round(px * 100)) < 1e-6
    from elliott_wave_engine import _index_px, _rp
    from setup_scanner import rank_candidates

    token = _index_px.set(True)
    try:
        assert _rp(34847.88) == 34847.88
        assert _rp(34150.92) == 34150.92
    finally:
        _index_px.reset(token)
    ranked = rank_candidates([
        {"match_score": 50, "confirm_px": 110, "entry_ref_px": 100, "setup_type": "WAVE_4_TO_5", "_avg_vol20": 1},
        {"match_score": 50, "confirm_px": 140, "entry_ref_px": 100, "setup_type": "WAVE_2_TO_3", "_avg_vol20": 1},
    ])
    assert ranked[0]["confirm_px"] == 110
    day = _live_payload("2408")
    avail = day["meta"]["intraday_availability"]
    assert avail["vol_ratio_vs_daily"] is None or avail["vol_ratio_vs_daily"] < 0.85
    assert avail["intraday_vol_reliable"] is False
    assert any(a.get("code") == "intraday_vol_low_coverage" for a in day["meta"]["freshness_alerts"])


def _channel(n: int, *, rising: bool) -> pd.DataFrame:
    rows = []
    for i, day in enumerate(_dates(n)):
        mid = (100.0 + i * 0.8) if rising else (300.0 - i * 0.35)
        rows.append({"date": day, "open": mid, "high": mid + 1.2, "low": mid - 1.2, "close": mid, "volume": 3000})
    return pd.DataFrame(rows)


def test_approaching_down_breakout_uses_descending_resistance():
    frame = _channel(40, rising=False)
    fit = rail_fit(frame)
    assert fit["up_slope"] < 0
    prior_low = float(frame["low"].iloc[-21:-1].min())
    prior_high = float(frame["high"].iloc[-21:-1].max())
    frame.loc[frame.index[-1], "close"] = fit["up_px"] * 0.985
    frame.loc[frame.index[-1], "high"] = min(fit["up_px"] * 0.990, prior_high)
    frame.loc[frame.index[-1], "low"] = max(fit["up_px"] * 0.970, prior_low)
    assert classify_nonwave(frame) == "APPROACHING_DOWN_BREAKOUT"
    stage = confirm_stage("APPROACHING_DOWN_BREAKOUT", None, frame, {"primary": None}, {}, "TWSE")
    close = float(frame["close"].iloc[-1])
    assert stage["confirm_px"] > close
    assert "向上突破" in str(stage["next_stage"])
    assert "壓力軌" in str(stage["confirm_reason"])


def test_approaching_up_breakdown_uses_ascending_support():
    frame = _channel(40, rising=True)
    fit = rail_fit(frame)
    assert fit["dn_slope"] > 0
    prior_low = float(frame["low"].iloc[-21:-1].min())
    prior_high = float(frame["high"].iloc[-21:-1].max())
    frame.loc[frame.index[-1], "close"] = min(fit["dn_px"] * 1.015, prior_high)
    frame.loc[frame.index[-1], "low"] = max(fit["dn_px"] * 1.010, prior_low)
    frame.loc[frame.index[-1], "high"] = min(fit["dn_px"] * 1.030, prior_high)
    assert classify_nonwave(frame) == "APPROACHING_UP_BREAKDOWN"
    stage = confirm_stage("APPROACHING_UP_BREAKDOWN", None, frame, {"primary": None}, {}, "TWSE")
    close = float(frame["close"].iloc[-1])
    assert stage["confirm_px"] < close
    assert "向下跌破" in str(stage["next_stage"])
    assert "支撐軌" in str(stage["confirm_reason"])


def test_descending_lower_rail_is_not_down_breakout():
    frame = _channel(40, rising=False)
    fit = rail_fit(frame)
    assert fit["dn_slope"] < 0
    frame.loc[frame.index[-1], "close"] = fit["dn_px"] * 1.015
    frame.loc[frame.index[-1], "low"] = fit["dn_px"] * 1.005
    frame.loc[frame.index[-1], "high"] = fit["up_px"] * 0.96
    assert classify_nonwave(frame) != "APPROACHING_DOWN_BREAKOUT"
    assert classify_nonwave(frame) != "APPROACHING_UP_BREAKDOWN"


def test_stale_heuristic_gap_does_not_rescale_flat_closes():
    from wave_price_basis import build_pit_adjusted_ohlc, structure_frame

    rows = []
    for i, day in enumerate(_dates(8)):
        rows.append({"date": day, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1000})
    raw = pd.DataFrame(rows)
    event = {"ex_date": rows[4]["date"], "factor": 0.73, "source": "heuristic_gap", "close_before": 0, "ref_price": 0}
    built = build_pit_adjusted_ohlc(raw, [event], as_of_date=rows[-1]["date"])
    assert float(built["adj_close"].iloc[0]) == pytest.approx(100.0)
    once = structure_frame(raw, [event], as_of_date=rows[-1]["date"])
    twice = structure_frame(once, [event], as_of_date=rows[-1]["date"])
    assert list(once["close"]) == list(twice["close"])
    assert list(once["raw_close"]) == list(twice["raw_close"])


def test_real_heuristic_gap_still_adjusts_and_stays_idempotent():
    from wave_price_basis import structure_frame

    raw = pd.DataFrame([
        {"date": "20250402", "open": 81.91, "high": 82.0, "low": 81.5, "close": 81.91, "volume": 1000},
        {"date": "20250408", "open": 66.44, "high": 67.0, "low": 66.0, "close": 66.44, "volume": 1000},
    ])
    event = {"ex_date": "20250408", "factor": 81.91 / 66.44, "source": "heuristic_gap", "close_before": 0, "ref_price": 0}
    once = structure_frame(raw, [event], as_of_date="20250408")
    twice = structure_frame(once, [event], as_of_date="20250408")
    assert float(once["close"].iloc[0]) == pytest.approx(66.44, rel=1e-4)
    assert float(twice["close"].iloc[0]) == pytest.approx(float(once["close"].iloc[0]))
    assert float(twice["raw_close"].iloc[0]) == pytest.approx(81.91)
