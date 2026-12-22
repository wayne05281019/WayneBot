# -*- coding: utf-8 -*-
"""Phase 3.5D-7：處置區間錨點與同包主浪同源，逐根處置旗標只認點時區間。"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from chart_payload_v2 import _daily_bars, _minute_payload, disposition_intervals
from single_verdict import resolve_single_verdict
from structure_readout import confirm_stage, dual_scenarios_payload, wave_structure_anchors

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "wayne_market.db"
SCAN = {"primary": None, "alternatives": [], "elim_rows": []}


def _frame(dates, close=170.0):
    rows = []
    for i, day in enumerate(dates):
        px = close + (i % 3) * 0.5
        rows.append({"date": day, "open": px - 1, "high": px + 1, "low": px - 2, "close": px, "volume": 3000.0 + i})
    return pd.DataFrame(rows)


def _days(n=80, end="2026-12-21"):
    return [d.strftime("%Y%m%d") for d in pd.bdate_range(end=end, periods=n)]


def _piv(price, idx):
    return SimpleNamespace(price=float(price), idx=int(idx), kind="L")


def _res(pivots, *, mode="MAJOR_WAVE2_PULLBACK", invalidation=100.0):
    return SimpleNamespace(
        mode=mode,
        major_pivots=[(lab, _piv(px, i)) for i, (lab, px) in enumerate(pivots)],
        invalidation_price=invalidation,
        post_break=None,
        bull_done_abc=None,
        targets={},
        mtf_60_dir=None,
        bars60=None,
        structure_role="UNSET",
        c_follow="",
    )


FIVE = [("(0)起漲", 100.0), ("(1)", 140.0), ("(2)", 120.0), ("(3)", 180.0), ("(4)", 150.0), ("(5)=大浪(1)", 200.0)]


def test_disposition_levels_follow_valid_wave_anchor_not_wide_fib():
    df = _frame(_days(), close=170.0)
    close = float(df["close"].iloc[-1])
    wide = 200.0 - (200.0 - 100.0) * 0.618
    res = _res(FIVE)
    out = resolve_single_verdict(res, df, SCAN, "DISPOSITION_RANGE", defense=wide, invalidation=100.0, market="TWSE")
    assert out["primary_code"] == "DISPOSITION_RANGE"
    assert out["launch_allowed"] is False
    assert out["direction"] is None
    assert out["mtf_resonance"] == "unavailable"
    with_bars = resolve_single_verdict(res, df, SCAN, "DISPOSITION_RANGE", defense=wide, invalidation=100.0, minute_bars=[{"t": "202612210900"}], market="TWSE")
    assert with_bars["mtf_resonance"] is None
    assert (with_bars["defense_px"], with_bars["invalidation_px"]) == (150.0, 140.0)
    assert out["defense_px"] == 150.0
    assert out["invalidation_px"] == 140.0
    assert out["defense_px"] != round(wide, 1)
    assert out["invalidation_px"] != 100.0
    assert out["level_contract"]["anchor_source"] == "wave_structure"
    assert out["invalidation_px"] <= out["defense_px"] <= close
    stage = confirm_stage("DISPOSITION_RANGE", None, df, SCAN, {}, "TWSE", vol_reliable=False, disposition=True)
    assert stage["confirm_px"] is None
    dual = dual_scenarios_payload(
        res, frozen=False, targets=[{"target_px": 190.0}], defense=out["defense_px"], invalidation=out["invalidation_px"], anchored=True,
    )
    assert dual["primary_case"]["condition_px"] == 150.0
    assert dual["alt_or_bear_case"]["invalidation_px"] == 140.0
    assert "150" in dual["primary_case"]["title"] and "150" in dual["alt_or_bear_case"]["note"]
    assert "140" in dual["alt_or_bear_case"]["note"]
    assert str(round(wide, 1)) not in dual["primary_case"]["title"]


def test_disposition_without_wave_structure_falls_back_to_range():
    df = _frame(_days(), close=170.0)
    out = resolve_single_verdict(_res([], mode="NO_CLEAR_STRUCTURE"), df, SCAN, "DISPOSITION_RANGE", defense=160.0, invalidation=150.0, market="TWSE")
    assert out["primary_code"] == "DISPOSITION_RANGE"
    assert out["launch_allowed"] is False
    assert out["level_contract"]["anchor_source"] == "range_fallback"
    assert out["defense_px"] == 160.0
    assert out["invalidation_px"] == 150.0


@pytest.mark.parametrize("pivots", [
    [("(0)", 100.0), ("(1)", 140.0), ("(2)", 120.0), ("(3)", 230.0), ("(4)", 180.0)],
    [("(0)", 100.0), ("(1)", 160.0), ("(2)", 120.0), ("(3)", 180.0), ("(4)", 150.0)],
    [("(0)", 150.0), ("(1)", 140.0), ("(2)", 145.0), ("(3)", 130.0), ("(4)", 135.0)],
])
def test_broken_or_overlapping_wave_anchor_is_not_used(pivots):
    df = _frame(_days(), close=170.0)
    assert wave_structure_anchors(_res(pivots), float(df["close"].iloc[-1])) is None
    out = resolve_single_verdict(_res(pivots), df, SCAN, "DISPOSITION_RANGE", defense=165.0, invalidation=155.0, market="TWSE")
    assert out["level_contract"]["anchor_source"] == "range_fallback"
    assert out["defense_px"] == 165.0 and out["invalidation_px"] == 155.0


def test_non_disposition_primary_keeps_existing_levels():
    df = _frame(_days(), close=170.0)
    out = resolve_single_verdict(_res(FIVE, mode="NO_CLEAR_STRUCTURE"), df, SCAN, "NO_CLEAR_STRUCTURE", defense=160.0, invalidation=150.0, market="TWSE")
    assert out["primary_code"] != "DISPOSITION_RANGE"
    assert "anchor_source" not in out["level_contract"]


def _notices_db(tmp_path, rows):
    path = tmp_path / "disp.db"
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE disposition_notices (stock_id TEXT, start_ymd TEXT, end_ymd TEXT, interval_min INTEGER, measure TEXT, market TEXT, fetched_at TEXT)"
    )
    con.executemany("INSERT INTO disposition_notices VALUES (?,?,?,5,'',?,'')", [(sid, s, e, "TPEX") for sid, s, e in rows])
    con.commit()
    con.close()
    return str(path)


def _flagged(bars):
    return {b["trade_date"] for b in bars if "disposition" in b["event_flags"] or b["naked_k_tag"] == "DISPOSITION_BAR"}


def test_daily_bars_flag_only_inside_known_intervals(tmp_path):
    dates = [d.strftime("%Y%m%d") for d in pd.bdate_range("2026-04-01", "2026-12-21")]
    as_of = dates[-1]
    db = _notices_db(tmp_path, [
        ("9999", "20260601", "20260612"),
        ("9999", "20261216", "20261229"),
        ("9999", "20261223", "20270105"),
        ("8888", "20260401", "20261231"),
    ])
    intervals = disposition_intervals("9999", db, as_of)
    assert intervals == [("20260601", "20260612"), ("20261216", "20261229")]
    raw = _frame(dates, close=50.0)
    info = SimpleNamespace(is_disposition=True, post_disposition_days=0, start_ymd="20261216", end_ymd="20261229", start_date="20261216")
    bars = _daily_bars(raw, raw, market="tpex", disposition=True, window={}, disp_info=info, intervals=intervals)
    flagged = _flagged(bars)
    expect = {d for d in dates if "20260601" <= d <= "20260612" or "20261216" <= d <= "20261221"}
    assert flagged == expect
    by_day = {b["trade_date"]: b for b in bars}
    assert "20260410" in by_day and "20260410" not in flagged
    assert by_day["20260410"]["vol_reliable"] is True
    assert disposition_intervals("9999", db, "20261222") == intervals
    assert ("20261223", "20270105") in disposition_intervals("9999", db, "20261223")
    after = [d for d in dates if d > "20260612"][:3]
    assert [by_day[d]["naked_k_tag"] for d in after] == ["POST_DISPOSITION_TURNOVER"] * 3
    assert by_day[[d for d in dates if d > "20260612"][3]]["naked_k_tag"] != "POST_DISPOSITION_TURNOVER"


def test_daily_bars_without_notice_table_flag_only_as_of_bar(tmp_path):
    path = tmp_path / "bare.db"
    sqlite3.connect(path).close()
    dates = _days(120)
    assert disposition_intervals("9999", str(path), dates[-1]) is None
    raw = _frame(dates, close=50.0)
    info = SimpleNamespace(is_disposition=True, post_disposition_days=0, start_ymd="", end_ymd="", start_date="")
    bars = _daily_bars(raw, raw, market="tpex", disposition=True, window={}, disp_info=info, intervals=None)
    assert _flagged(bars) == {dates[-1]}
    assert all(b["vol_reliable"] for b in bars[:-1])
    assert bars[-1]["vol_reliable"] is False


def test_minute_bars_never_carry_disposition_flags():
    bars = [{"t": f"20261221{h:02d}00", "o": 50, "h": 51, "l": 49, "c": 50.5, "v": 100} for h in (9, 10, 11, 12, 13)]
    out = _minute_payload(bars, _frame(_days(5), close=50.0))
    assert all("disposition" not in b["event_flags"] and b["naked_k_tag"] != "DISPOSITION_BAR" for b in out)


def test_changed_production_files_have_no_symbol_patches():
    for name in ("single_verdict.py", "chart_payload_v2.py", "structure_readout.py"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "invalidation_separated_by_tick" not in text
        assert 'mode="floor"' not in text
        assert not re.search(r"if\s+(sid|symbol|stock_id)\s*==", text)
        assert '"7717"' not in text and "'7717'" not in text


def _live_7717():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        days = {r[0] for r in con.execute("SELECT date FROM daily_quotes WHERE stock_id='7717' AND date IN ('20261218','20261221')")}
        try:
            notice = con.execute(
                "SELECT 1 FROM disposition_notices WHERE stock_id='7717' AND start_ymd<='20261218' AND end_ymd>='20261221'"
            ).fetchone() is not None
        except sqlite3.Error:
            notice = False
    finally:
        con.close()
    return days, notice


@pytest.mark.skipif(not DB.exists(), reason="no quote db")
def test_7717_disposition_anchor_and_pit_bars_on_live_db():
    from chart_payload_v2 import build_chart_payload_v2

    days, notice = _live_7717()
    assert "20261218" in days
    as_of = "20261221" if "20261221" in days else "20261218"
    payload = build_chart_payload_v2("7717", as_of, db_path=str(DB), disposition=True)
    verdict, levels = payload["verdict"], payload["levels"]
    assert verdict["primary_code"] == "DISPOSITION_RANGE"
    assert verdict["launch_allowed"] is False
    assert levels["confirm_px"] is None
    assert payload["bars_daily"][-1]["vol_reliable"] is False
    ladder = {row["source"] + ":" + row["role"]: row["price"] for row in payload["support_ladder"]}
    anchor = next(r["price"] for r in payload["support_ladder"] if r["role"] == "wave_anchor")
    floor = next(r["price"] for r in payload["support_ladder"] if r["role"] == "structure_floor" and r["source"] == "wave_anchor")
    assert (levels["defense_px"], levels["invalidation_px"]) == (anchor, floor), ladder
    assert (levels["defense_px"], levels["invalidation_px"]) != (518.0, 315.0)
    dual = payload["dual_scenarios"]
    assert dual["primary_case"]["condition_px"] == levels["defense_px"]
    assert dual["alt_or_bear_case"]["invalidation_px"] == levels["invalidation_px"]
    assert "518" not in dual["primary_case"]["title"] + dual["alt_or_bear_case"]["note"]
    assert str(int(anchor)) in (payload["wave_anchor_note"] or "")
    flagged = _flagged(payload["bars_daily"])
    assert "20260410" not in flagged
    assert as_of in flagged
    if notice:
        assert {"20261218", as_of} <= flagged
        assert all(d >= "20261218" for d in flagged)
    else:
        assert flagged == {as_of}
