# -*- coding: utf-8 -*-
"""Phase 3.5B：30/60 聚合、ChartPayload v2、高乖離分流與盤後重檢。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd
import pytest

from chart_payload_v2 import build_chart_payload_v2, check_post_close_recheck_alerts
from headless_core import classify_nonwave, parabolic_sub_tag
from intraday_coverage import aggregate_30m_to_60m, resolve_60m_bars
from phase3_eval import launch_allowed
from single_verdict import resolve_single_verdict
from wave_core_guard import _limit_pair
from wave_price_basis import round_tw_tick

pytestmark = pytest.mark.smoke


def _bar30(day: str, clock: str, o: float, h: float, l: float, c: float, v: float) -> dict:
    return {"t": f"{day}{clock}", "o": o, "h": h, "l": l, "c": c, "v": v}


def _dates(n: int, start: str = "2026-01-02") -> list[str]:
    return [d.strftime("%Y%m%d") for d in pd.bdate_range(start, periods=n)]


def test_aggregate_listed_nine_to_five_and_keeps_volume():
    day = "20261218"
    clocks = ["0900", "0930", "1000", "1030", "1100", "1130", "1200", "1230", "1300"]
    bars = []
    px = 100.0
    for i, clock in enumerate(clocks):
        bars.append(_bar30(day, clock, px, px + 1, px - 1, px + 0.5, 10 + i))
        px += 0.5
    out = aggregate_30m_to_60m(bars, market="twse")
    assert [b["t"][-4:] for b in out] == ["0900", "1000", "1100", "1200", "1300"]
    assert len(out) == 5
    assert out[0]["o"] == bars[0]["o"]
    assert out[0]["c"] == bars[1]["c"]
    assert out[0]["h"] == max(bars[0]["h"], bars[1]["h"])
    assert out[0]["l"] == min(bars[0]["l"], bars[1]["l"])
    assert out[-1]["o"] == bars[-1]["o"]
    assert out[-1]["c"] == bars[-1]["c"]
    assert abs(sum(b["v"] for b in out) - sum(b["v"] for b in bars)) < 1e-9
    assert all(b.get("source") == "aggregated_from_30m" for b in out)


def test_aggregate_emerging_twelve_to_six():
    day = "20261218"
    clocks = ["0900", "0930", "1000", "1030", "1100", "1130", "1200", "1230", "1300", "1330", "1400", "1430"]
    bars = [_bar30(day, clock, 30, 31, 29, 30.5, 2) for clock in clocks]
    out = aggregate_30m_to_60m(bars, market="emerging")
    assert [b["t"][-4:] for b in out] == ["0900", "1000", "1100", "1200", "1300", "1400"]
    assert abs(sum(b["v"] for b in out) - 24) < 1e-9


def test_missing_minutes_are_not_filled_from_daily():
    assert aggregate_30m_to_60m([], market="twse") == []
    resolved = resolve_60m_bars([], [], market="twse")
    assert resolved["bars"] == []
    assert resolved["intraday_source"] == "unavailable"


def _daily_frame(n: int = 80, start: float = 100.0) -> pd.DataFrame:
    rows = []
    px = start
    for day in _dates(n):
        rows.append({"date": day, "open": px, "high": px + 1, "low": px - 1, "close": px + 0.2, "volume": 1000})
        px += 0.2
    return pd.DataFrame(rows)


def _write_db(path: Path, symbol: str = "2330", frame: pd.DataFrame | None = None) -> None:
    frame = frame if frame is not None else _daily_frame()
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE daily_quotes (stock_id TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, stock_name TEXT, market TEXT)"
    )
    con.execute("CREATE TABLE index_daily (symbol TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, ma20 REAL)")
    con.execute("CREATE TABLE emerging_quotes (stock_id TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, name TEXT)")
    con.execute(
        "CREATE TABLE minute_bars (stock_id TEXT, interval TEXT, ts TEXT, o REAL, h REAL, l REAL, c REAL, v REAL, source TEXT, PRIMARY KEY (stock_id, interval, ts))"
    )
    con.execute("CREATE TABLE ex_rights (stock_id TEXT, ex_date TEXT, kind TEXT, close_before REAL, ref_price REAL, factor REAL, source TEXT)")
    for i, row in enumerate(frame.itertuples(index=False)):
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?)",
            (symbol, row.date, row.open, row.high, row.low, row.close, row.volume, symbol, "TW"),
        )
        con.execute(
            "INSERT INTO index_daily VALUES (?,?,?,?,?,?,?,?)",
            ("TWII", row.date, 38000.12, 38100.12, 37900.12, 38010.12, 1000, 37900),
        )
    con.commit()
    con.close()


def test_chart_payload_contract_and_index_ticks(tmp_path):
    db = tmp_path / "p.db"
    frame = _daily_frame()
    _write_db(db, frame=frame)
    as_of = str(frame["date"].iloc[-1])
    payload = build_chart_payload_v2("2330", as_of, db_path=str(db))
    assert payload["meta"]["schema_version"] == "2.1"
    bar = payload["bars_daily"][-1]
    for key in ("trade_date", "ohlc_raw", "ohlc_adj", "volume", "vr5", "vr20", "naked_k_tag", "event_flags"):
        assert key in bar
    twii = build_chart_payload_v2("TWII", as_of, db_path=str(db))
    assert twii["meta"]["is_index"] is True
    px = twii["levels"]["entry_ref_px"]
    assert px == round_tw_tick(px, market="TWII")
    assert abs(px * 100 - round(px * 100)) < 1e-6
    assert twii["verdict"]["mtf_resonance"] == "unavailable"
    assert twii["verdict"]["mtf_reason"] == "missing_60m"


def test_overlay_alternates_and_pins_to_bar_extremes(tmp_path):
    db = tmp_path / "p.db"
    frame = _daily_frame(90, 200)
    frame.loc[20, "low"] = 180
    frame.loc[40, "high"] = 240
    frame.loc[60, "low"] = 190
    _write_db(db, frame=frame)
    payload = build_chart_payload_v2("2330", str(frame["date"].iloc[-1]), db_path=str(db))
    macros = [s for s in payload["overlay_segments"] if s["layer"] == "macro_wave"]
    by_day = {b["trade_date"]: b for b in payload["bars_daily"]}
    assert macros
    prev_end = None
    for seg in macros:
        a, b = seg["start_point"], seg["end_point"]
        assert a["kind"] != b["kind"]
        if prev_end is not None:
            assert a["kind"] == prev_end["kind"]
        prev_end = b
        for pt in (a, b):
            bar = by_day.get(pt["trade_date"])
            if not bar:
                continue
            want = bar["ohlc_adj"]["h"] if pt["kind"] == "TOP" else bar["ohlc_adj"]["l"]
            raw_want = bar["ohlc_raw"]["h"] if pt["kind"] == "TOP" else bar["ohlc_raw"]["l"]
            assert abs(float(pt["price"]) - float(want)) <= 0.01 or abs(float(pt["price"]) - float(raw_want)) <= 0.01


def test_anchors_separate_structural_low_from_short_30m_window():
    structural = 255.5
    daily = [{"t": "20261201", "h": 300, "l": 255.5}, {"t": "20261218", "h": 320, "l": 288.5}]
    short30 = [{"t": "202612181000", "h": 310, "l": 260.0}, {"t": "202612181030", "h": 305, "l": 261.0}]
    from chart_payload_v2 import _window_extreme

    daily_win = _window_extreme(daily, structural)
    win30 = _window_extreme(short30, structural)
    assert daily_win["visible_low"]["price"] == 255.5
    assert daily_win["matches_structural_low"] is True
    assert win30["visible_low"]["price"] == 260.0
    assert win30["matches_structural_low"] is False


def test_frozen_emerging_has_no_fake_subwaves(tmp_path):
    db = tmp_path / "p.db"
    _write_db(db)
    con = sqlite3.connect(db)
    for day in _dates(40):
        con.execute(
            "INSERT INTO emerging_quotes VALUES (?,?,?,?,?,?,?,?)",
            ("1260", day, 30, 30.5, 29.5, 30.2, 0.5, "富味鄉"),
        )
    con.commit()
    con.close()
    payload = build_chart_payload_v2("1260", _dates(40)[-1], db_path=str(db))
    assert payload["meta"]["is_liquidity_frozen"] is True
    assert payload["verdict"]["mtf_resonance"] == "unavailable"
    assert not [s for s in payload["overlay_segments"] if s["layer"] == "subwave_60m_30m"]


def _parabolic_base() -> pd.DataFrame:
    rows = []
    px = 100.0
    days = _dates(22, "2026-03-02")
    for day in days:
        rows.append({"date": day, "open": px, "high": px + 0.4, "low": px - 0.2, "close": px + 0.2, "volume": 2000})
        px += 3.2
    return pd.DataFrame(rows)


def test_parabolic_continuation_and_exhaust_split():
    base = _parabolic_base()
    rows = base.to_dict("records")
    prev = float(rows[-1]["close"])
    up1, _ = _limit_pair(prev)
    rows.append({"date": "20260401", "open": up1, "high": up1, "low": up1, "close": up1, "volume": 3000})
    up2, _ = _limit_pair(up1)
    rows.append({"date": "20260402", "open": up2, "high": up2, "low": up2, "close": up2, "volume": 3200})
    cont = pd.DataFrame(rows)
    assert classify_nonwave(cont) == "PARABOLIC_RUN"
    assert parabolic_sub_tag(cont) == "PARABOLIC_CONTINUATION"
    exhaust_rows = base.to_dict("records")
    last_close = float(exhaust_rows[-1]["close"])
    open_px = last_close + 2
    exhaust_rows.append({
        "date": "20260401",
        "open": open_px,
        "high": open_px + 8,
        "low": open_px - 8,
        "close": open_px - 6,
        "volume": 8000,
    })
    exhaust = pd.DataFrame(exhaust_rows)
    assert float(exhaust["close"].iloc[-1] / exhaust["close"].iloc[-20] - 1.0) >= 0.40
    assert classify_nonwave(exhaust) == "PARABOLIC_RUN"
    assert parabolic_sub_tag(exhaust) == "PARABOLIC_EXHAUST_WARN"
    verdict = resolve_single_verdict(
        type("R", (), {"structure_role": "UNSET", "c_follow": "", "major_pivots": [], "targets": {}, "mode": "FALLBACK", "invalidation_price": 100})(),
        exhaust,
        {"primary": None, "alternatives": [], "elim_rows": []},
        "PARABOLIC_RUN",
        defense=100,
        invalidation=90,
        minute_bars=[{"c": 1}],
    )
    assert verdict["direction"] is None
    assert verdict["mtf_resonance"] is None
    assert verdict["mtf_reason"] == "parabolic_exhaust_warn"
    assert verdict["sub_tag"] == "PARABOLIC_EXHAUST_WARN"
    launch = type("P", (), {"structure_role": "CONFIRMED", "c_follow": "", "state_match": {"primary_code": "PARABOLIC_RUN", "match_status": "confirmed"}})()
    assert launch_allowed(launch) is False
    panic = type("P", (), {"structure_role": "CONFIRMED", "c_follow": "", "state_match": {"primary_code": "PANIC_CAPITULATION", "match_status": "confirmed"}})()
    assert launch_allowed(panic) is False


def test_high_vol_reversal_recheck_fires_on_bearish_volume():
    bars = [
        {"ohlc_raw": {"o": 100, "h": 102, "l": 99, "c": 101}, "vr5": 1.0, "vr20": 1.0},
        {"ohlc_raw": {"o": 110, "h": 111, "l": 100, "c": 101}, "vr5": 1.5, "vr20": 1.4},
    ]
    alerts = check_post_close_recheck_alerts(
        latest_daily_date="20261218",
        market_latest_complete_date="20261218",
        bars_daily=bars,
        defense_px=105,
        intraday_60="ok",
        intraday_30="ok",
    )
    hit = [a for a in alerts if a["code"] == "high_vol_reversal_recheck"]
    assert hit and hit[0]["recheck_required"] is True


def test_payload_as_of_ignores_future_bars(tmp_path):
    db = tmp_path / "p.db"
    frame = _daily_frame(70)
    _write_db(db, frame=frame)
    as_of = str(frame["date"].iloc[-2])
    before = build_chart_payload_v2("2330", as_of, db_path=str(db))
    con = sqlite3.connect(db)
    con.execute("UPDATE daily_quotes SET close=9999, high=9999 WHERE date=?", (str(frame["date"].iloc[-1]),))
    con.execute("INSERT INTO minute_bars VALUES ('2330','60','209901011000',1,1,1,1,1,'yahoo')")
    con.commit()
    con.close()
    after = build_chart_payload_v2("2330", as_of, db_path=str(db))
    assert before["verdict"]["primary_code"] == after["verdict"]["primary_code"]
    assert before["levels"]["defense_px"] == after["levels"]["defense_px"]
    assert before["bars_daily"][-1]["ohlc_raw"] == after["bars_daily"][-1]["ohlc_raw"]
    assert before["overlay_segments"] == after["overlay_segments"]
    assert before["meta"]["as_of_date"] == as_of


def test_bull_bear_level_contract(tmp_path):
    db = tmp_path / "p.db"
    frame = _daily_frame()
    _write_db(db, frame=frame)
    payload = build_chart_payload_v2("2330", str(frame["date"].iloc[-1]), db_path=str(db))
    defense = payload["levels"]["defense_px"]
    invalid = payload["levels"]["invalidation_px"]
    direction = payload["verdict"]["direction"]
    if defense is not None and invalid is not None and direction == "bull":
        assert invalid <= defense
    if defense is not None and invalid is not None and direction == "bear":
        assert invalid >= defense
    for target in payload["levels"]["targets"]:
        assert target["target_px"] is None or target["target_px"] > 0
