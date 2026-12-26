# -*- coding: utf-8 -*-
"""PR 4.5A-2：三層 launch 同源、型態單一真理源、§10.7 帶護欄觀察、雙視角契約。全離線合成 K 棒。"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import chart_patterns as cpt
import chart_payload_v2 as cpv2
import wave_pipeline
from phase3_eval import launch_allowed

pytestmark = pytest.mark.smoke

QUANT_KEYS = ("quant_downgrade_flags", "quant_soft_flags", "quant_launch_blocked")


def _dates(n: int) -> list[str]:
    return [d.strftime("%Y%m%d") for d in pd.bdate_range("2026-01-02", periods=n)]


def _bar(o, h, lo, c, v=1000.0):
    return {"open": float(o), "high": float(h), "low": float(lo), "close": float(c), "volume": float(v)}


def _frame(bars) -> pd.DataFrame:
    frame = pd.DataFrame(bars)
    frame.insert(0, "date", _dates(len(bars)))
    return frame


def _rising(n: int = 80, volume: float = 1000.0) -> pd.DataFrame:
    return _frame([_bar(100 + i * 0.2, 101 + i * 0.2, 99 + i * 0.2, 100.2 + i * 0.2, volume) for i in range(n)])


def _v_top_frame() -> pd.DataFrame:
    """急漲到 122 爆量長上影，之後跌破左低。"""
    bars = [_bar(100, 100.5, 99.5, 100) for _ in range(36)]
    for k in range(12):
        c = 101 + k * 1.3
        bars.append(_bar(c - 0.5, c + 0.5, c - 1.0, c))
    bars.append(_bar(116, 122, 115.5, 116, 3000))
    for k in range(11):
        c = 114 - k * 1.7
        bars.append(_bar(c + 0.5, c + 1.0, c - 0.5, c))
    return _frame(bars)


def _spring_frame(*, bull: bool) -> pd.DataFrame:
    """橫盤後量縮刺破 2% 再收回：bull=True 破底翻，False 破頭翻。"""
    bars = [_bar(100, 101, 99, 100) for _ in range(55)]
    if bull:
        bars.append(_bar(99.5, 100.0, 97.0, 99.2, 400))
    else:
        bars.append(_bar(100.5, 103.0, 100.0, 100.8, 400))
    bars += [_bar(100, 100.8, 99.2, 100) for _ in range(4)]
    return _frame(bars)


def _broadening_frame() -> pd.DataFrame:
    """只有影子型態（擴散喇叭）的序列。"""
    bars = []
    for span in (10, 10, 12, 30):
        half = span / 2
        bars += [_bar(100, 100 + half, 100 - half, 100) for _ in range(10)]
    return _frame(bars)


def _write_db(path: Path, symbol: str, frame: pd.DataFrame) -> None:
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
    for row in frame.itertuples(index=False):
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?)",
            (symbol, row.date, row.open, row.high, row.low, row.close, row.volume, "合成股", "twse"),
        )
    con.commit()
    con.close()


def _build_with_verdict(monkeypatch, tmp_path, overrides: dict):
    """跑完整 payload，只把引擎判定改成指定值；回 (payload, 引擎結果物件)。"""
    frame = _rising()
    db = tmp_path / "pr45a2.db"
    _write_db(db, "2330", frame)
    captured = {}
    original = cpv2.attach_headless

    def patched(res, *args, **kwargs):
        original(res, *args, **kwargs)
        verdict = {k: v for k, v in dict(res.single_verdict or {}).items() if k not in QUANT_KEYS}
        verdict.update(overrides)
        res.single_verdict = verdict
        captured["res"] = res

    monkeypatch.setattr(cpv2, "attach_headless", patched)
    payload = cpv2.build_chart_payload_v2("2330", str(frame["date"].iloc[-1]), db_path=str(db))
    return payload, captured["res"]


CONFIRMED = {
    "structure_role": "CONFIRMED", "primary_code": "DOUBLE_BOTTOM", "match_status": "confirmed",
    "direction": "bull", "launch_allowed": False,
}


# ── 任務 (a)：三層 launch 同源 ─────────────────────────────────


def test_quant_block_reaches_payload_launch_and_exposes_three_keys(monkeypatch, tmp_path):
    payload, res = _build_with_verdict(monkeypatch, tmp_path, {
        **CONFIRMED,
        "quant_downgrade_flags": ["thin_liquidity_mv20_lt_500"],
        "quant_soft_flags": ["ma20_bias_15_20_soft"],
        "quant_launch_blocked": True,
    })
    verdict = payload["verdict"]
    assert verdict["launch_allowed"] is False
    assert res.single_verdict["launch_allowed"] is False
    assert launch_allowed(res) is False
    assert verdict["quant_downgrade_flags"] == ["thin_liquidity_mv20_lt_500"]
    assert verdict["quant_soft_flags"] == ["ma20_bias_15_20_soft"]
    assert verdict["quant_launch_blocked"] is True
    assert payload["watching_view"]["launch_allowed"] is False
    assert payload["watching_view"]["chase_hard"] == ["thin_liquidity_mv20_lt_500"]
    assert payload["watching_view"]["chase_soft"] == ["ma20_bias_15_20_soft"]


def test_verdict_without_quant_keys_degrades_to_safe_defaults(monkeypatch, tmp_path):
    payload, _ = _build_with_verdict(monkeypatch, tmp_path, {**CONFIRMED, "launch_allowed": True})
    verdict = payload["verdict"]
    assert verdict["quant_downgrade_flags"] == []
    assert verdict["quant_soft_flags"] == []
    assert verdict["quant_launch_blocked"] is False
    assert verdict["launch_allowed"] is True


# ── 任務 (b)：型態單一真理源 ──────────────────────────────────


@pytest.mark.parametrize("builder,code,side,label", [
    (_v_top_frame, "V_TOP", "bear", "尖頂"),
    (lambda: _spring_frame(bull=True), "BROKEN_BOTTOM", "bull", "刺破低"),
    (lambda: _spring_frame(bull=False), "BROKEN_TOP", "bear", "刺破高"),
])
def test_detect_returns_full_object_of_scan_primary(builder, code, side, label):
    df = builder()
    primary = cpt.scan_patterns_v1(df)["primary"]
    cp = cpt.detect_chart_pattern(df)
    assert (primary["code"], primary["direction"]) == (code, side)
    assert isinstance(cp, cpt.ChartPattern)
    assert (cp.code, cp.side) == (code, side)
    assert cp.name and cp.neck == primary["neckline"]
    assert len(cp.defense) == 2
    assert [p[2] for p in cp.points] == [label]
    assert isinstance(cp.lines, list) and isinstance(cp.context, list)
    assert cpt.point_kind(label) == ("L" if label == "刺破低" else "H")


def test_shadow_only_series_has_no_primary_in_both_entry_points():
    df = _broadening_frame()
    scan = cpt.scan_patterns_v1(df)
    assert "BROADENING" in [r["code"] for r in scan["elim_rows"]]
    assert scan["primary"] is None
    assert cpt.detect_chart_pattern(df) is None


def test_unreliable_volume_still_skips_volume_dependent_patterns():
    closes = [-0.02 * (i - 60) ** 2 + 200 for i in range(100)]
    vol = [1000] * 20 + [3000] * 26 + [800] * 28 + [1400] * 26
    df = _frame([_bar(c, c + 1.5, c - 1.0, c, v) for c, v in zip(closes, vol)])
    codes = {r["code"] for r in cpt.scan_patterns_v1(df, vol_reliable=False)["elim_rows"]}
    assert not codes & {"ROUNDING_TOP", "ROUNDING_BOTTOM", "CUP_HANDLE", "FLAG_BULL", "FLAG_BEAR"}
    cp = cpt.detect_chart_pattern(df, vol_reliable=False)
    assert cp is None or cp.code not in cpt.SHADOW_PATTERNS


@pytest.mark.parametrize("limit_down,layer", [(True, 4), (False, 3)])
def test_w_bottom_is_cleared_only_on_limit_down(monkeypatch, limit_down, layer):
    df = _spring_frame(bull=True)
    if limit_down:
        df.loc[df.index[-1], ["open", "high", "low", "close"]] = [90.0, 90.0, 90.0, 90.0]
    w_bottom = cpt.ChartPattern("DOUBLE_BOTTOM", "W底", "bull", True, 101.0, 105.0, (97.0, "右腳"), 97.0, last_idx=59)
    monkeypatch.setattr(cpt, "detect_chart_pattern", lambda *a, **k: w_bottom)
    monkeypatch.setattr(wave_pipeline, "_diagonal_result", lambda frame: None)
    monkeypatch.setattr(wave_pipeline, "build_bottom_abc", lambda *a: None)
    res = SimpleNamespace(mode="FALLBACK_FIB_BOX", stage_lines=[], major_pivots=[])
    assert wave_pipeline.route_layers(res, df, None).layer == layer


def test_pattern_without_turning_points_prints_no_blank_field():
    cp = cpt.ChartPattern("BOX_RANGE", "箱型整理", "both", False, 100.0, 105.0, (95.0, "箱緣"), 95.0, last_idx=79)
    lines = wave_pipeline.pattern_result(_rising(), cp).stage_lines
    assert not [ln for ln in lines if ln.startswith("型態轉折")]
    assert [ln for ln in lines if ln.startswith("經典型態")]


# ── 任務 (c) 規則 1：波浪末端 × 本益比 ───────────────────────


def _valuation_db(tmp_path: Path, *, pe=None, incomes=((2025, 3, 5.0),), extra_pe=()) -> str:
    db = tmp_path / "valuation.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE daily_valuation (stock_id TEXT, date TEXT, pe REAL)")
    con.execute("CREATE TABLE quarterly_income (stock_id TEXT, year INTEGER, season INTEGER, eps REAL)")
    for date, value in (("20260105", pe), *extra_pe):
        con.execute("INSERT INTO daily_valuation VALUES ('9999',?,?)", (date, value))
    for year, season, eps in incomes:
        con.execute("INSERT INTO quarterly_income VALUES ('9999',?,?,?)", (year, season, eps))
    con.commit()
    con.close()
    return str(db)


def _wave(title="第5浪", mode="IMPULSE_BULL", p3=None):
    pivots = [] if p3 is None else [("(3)", SimpleNamespace(price=p3))]
    return SimpleNamespace(mode=mode, title_badge=title, major_pivots=pivots)


def _rule1(db_path, res=None, *, as_of="20260301", is_etf=False, disposition=False, frozen=False):
    return cpv2.end_wave_pe_observation(
        res or _wave(), _rising(), db_path=db_path, symbol="9999", as_of=as_of,
        is_etf=is_etf, disposition=disposition, frozen=frozen,
    )


@pytest.mark.parametrize("pe,label", [
    (55.0, "high_pe_full_wave_correction_risk"),
    (22.0, "reasonable_pe_high_range_consolidation"),
    (40.0, "reasonable_pe_high_range_consolidation"),
])
def test_end_wave_pe_splits_by_threshold(tmp_path, pe, label):
    assert _rule1(_valuation_db(tmp_path, pe=pe)) == (label, pe)


def test_end_wave_is_also_triggered_above_third_wave_pivot(tmp_path):
    db = _valuation_db(tmp_path, pe=55.0)
    assert _rule1(db, _wave(title="推動浪", p3=101.0))[0] == "high_pe_full_wave_correction_risk"
    assert _rule1(db, _wave(title="第3浪", p3=999.0)) == (None, None)
    assert _rule1(db, _wave(mode="IMPULSE_BEAR")) == (None, None)


@pytest.mark.parametrize("guard", [{"disposition": True}, {"frozen": True}, {"is_etf": True}])
def test_end_wave_pe_guards_skip_disposition_frozen_and_etf(tmp_path, guard):
    assert _rule1(_valuation_db(tmp_path, pe=94.1), **guard) == (None, None)


@pytest.mark.parametrize("pe,incomes", [
    (55.0, ((2025, 3, -1.0),)),
    (55.0, ()),
    (0.0, ((2025, 3, 5.0),)),
    (None, ((2025, 3, 5.0),)),
])
def test_end_wave_pe_needs_positive_earnings_and_pe(tmp_path, pe, incomes):
    assert _rule1(_valuation_db(tmp_path, pe=pe, incomes=incomes)) == (None, None)


def test_end_wave_pe_missing_db_or_table_returns_none_and_creates_nothing(tmp_path):
    missing = tmp_path / "nope.db"
    assert _rule1(str(missing)) == (None, None)
    assert not missing.exists()
    bare = tmp_path / "bare.db"
    sqlite3.connect(bare).close()
    assert _rule1(str(bare)) == (None, None)


def test_quarterly_report_is_invisible_before_its_filing_deadline(tmp_path):
    db = _valuation_db(
        tmp_path, pe=55.0, incomes=((2025, 3, 2.0), (2025, 4, 3.0), (2026, 1, -1.0)),
        extra_pe=(("20260601", 10.0),),
    )
    assert cpv2._pit_pe_eps(db, "9999", "20260330") == (55.0, 2.0)
    assert cpv2._pit_pe_eps(db, "9999", "20260331") == (55.0, 3.0)
    assert _rule1(db, as_of="20260529") == ("high_pe_full_wave_correction_risk", 55.0)
    assert _rule1(db, as_of="20260530") == (None, None)


# ── 任務 (c) 規則 2／3 ────────────────────────────────────────


def _daily(closes, volume=800.0):
    return [{"ohlc_adj": {"c": float(c)}, "volume": float(volume)} for c in closes]


UPTREND = _daily([100 + i for i in range(70)])
SPRING_ROW = [{"code": "BROKEN_BOTTOM", "phase": "spring_confirmed"}]


def _rule2(**over):
    args = dict(vol_tag="POST_SURGE_DIGEST", elim_rows=[], bars_daily=UPTREND, market="twse",
                direction="bull", disposition=False, frozen=False)
    args.update(over)
    return cpv2.vol_digest_pullback_observation(**args)


def test_vol_digest_watch_sources():
    assert _rule2() == (True, ["POST_SURGE_DIGEST"])
    assert _rule2(vol_tag=None, elim_rows=SPRING_ROW) == (True, ["SPRING"])
    assert _rule2(elim_rows=SPRING_ROW) == (True, ["POST_SURGE_DIGEST", "SPRING"])
    assert _rule2(vol_tag=None) == (False, [])
    assert _rule2(vol_tag=None, elim_rows=[{"code": "BROKEN_BOTTOM", "phase": "rejected"}]) == (False, [])


@pytest.mark.parametrize("over", [
    {"bars_daily": _daily([100 + i for i in range(70)], volume=499.0)},
    {"bars_daily": _daily([200 - i for i in range(70)])},
    {"disposition": True},
    {"frozen": True},
    {"direction": "bear"},
    {"market": "index"},
    {"bars_daily": UPTREND[:59]},
])
def test_vol_digest_watch_guards(over):
    assert _rule2(**over) == (False, [])


def _rule3(tf="15m", count=5, direction="bull", disposition=False, frozen=False, primary_code=""):
    return cpv2.subwave_15m_trim_observation(
        {"subwave_tf": tf, "subwave_segments_count": count},
        direction=direction, disposition=disposition, frozen=frozen, primary_code=primary_code,
    )


def test_subwave_trim_hint_guards():
    assert _rule3() is True
    assert _rule3(count=9, direction="both") is False
    assert _rule3(count=5, direction="bull", primary_code="IMPULSE_BULL") is True
    for kwargs in ({"count": 4}, {"count": None}, {"tf": "30m"}, {"direction": "bear"},
                   {"disposition": True}, {"frozen": True}):
        assert _rule3(**kwargs) is False


def test_structure_observations_never_change_launch_allowed(monkeypatch, tmp_path):
    results = []
    for index, flag in enumerate((False, True)):
        with monkeypatch.context() as patch:
            patch.setattr(cpv2, "end_wave_pe_observation", lambda *a, **k: ("x", 55.0) if flag else (None, None))
            patch.setattr(cpv2, "vol_digest_pullback_observation", lambda **k: (flag, []))
            patch.setattr(cpv2, "subwave_15m_trim_observation", lambda *a, **k: flag)
            folder = tmp_path / str(index)
            folder.mkdir()
            payload, _ = _build_with_verdict(patch, folder, {**CONFIRMED, "launch_allowed": True})
        assert payload["holding_view"]["subwave_trim_hint"] is flag
        assert payload["watching_view"]["vol_digest_watch"] is flag
        results.append((payload["verdict"]["launch_allowed"], payload["watching_view"]["launch_allowed"]))
    assert results == [(True, True), (True, True)]


# ── 任務 (d)：雙視角契約 ──────────────────────────────────────


HOLDING_KEYS = {
    "short_defense_px", "swing_invalidation_px", "structure_protect_px", "vol_alert",
    "distribution_alert", "subwave_trim_hint", "end_wave_pe_risk", "status_note",
    # PR 5.5A-1 兩層防守：第 1 道短線結構、第 2 道波段失效與分流調節參考。
    "short_defense_pct", "short_defense_basis_zh", "short_defense_date",
    "invalidation_px", "invalidation_pct", "invalidation_basis_zh", "trim_reference",
}
WATCHING_KEYS = {
    "confirm_px", "vol_digest_watch", "rr1", "rr_pass_1_5", "chase_hard", "chase_soft",
    "launch_allowed", "status_note",
    # PR 5.5A-1 左側回測觀察區。
    "pullback_watch_zone",
    # PR 5.5A-2 區間中段風報比標示。
    "range_mid_poor_rr", "range_mid_note_zh",
}


def _views(*, rr=1.5, verdict=None, disposition=False, frozen=False, close=110.0):
    levels = {
        "defense_px": 95.0, "invalidation_px": 90.0, "confirm_px": 112.0,
        "targets": [{"rr_ratio": 9.0, "status": "reached"}, {"rr_ratio": rr, "status": "open"}],
    }
    return cpv2.build_dual_views(
        levels=levels, verdict=verdict or {}, observations={}, close=close, market="TWSE",
        launch_ok=False, disposition=disposition, frozen=frozen,
    )


@pytest.mark.parametrize("rr,passed", [(1.49, False), (1.5, True), (None, False)])
def test_rr_pass_boundary_uses_first_open_target(rr, passed):
    _, watching = _views(rr=rr)
    assert watching["rr1"] == rr
    assert watching["rr_pass_1_5"] is passed


@pytest.mark.parametrize("kwargs,note", [
    ({"disposition": True}, "disposition_range"),
    ({"frozen": True}, "liquidity_frozen"),
    ({}, None),
])
def test_views_keys_and_status_note(kwargs, note):
    holding, watching = _views(**kwargs)
    assert set(holding) == HOLDING_KEYS
    assert set(watching) == WATCHING_KEYS
    assert holding["status_note"] == watching["status_note"] == note
    assert watching["rr_pass_1_5"] is (note is None)


def test_rr_pass_is_pure_ratio_and_quant_flags_are_listed_separately():
    verdict = {
        "quant_downgrade_flags": ["climax_vol_3x", "bare_k_bear_conflict", "target_rr_too_low"],
        "quant_soft_flags": ["ma20_bias_15_20_soft"],
        "secondary_flags": ["high_vol_distribution"],
    }
    holding, watching = _views(rr=22.2, verdict=verdict)
    assert watching["rr_pass_1_5"] is True
    assert watching["launch_allowed"] is False
    assert watching["chase_hard"] == verdict["quant_downgrade_flags"]
    assert holding["vol_alert"] == ["climax_vol_3x"]
    assert holding["distribution_alert"] == ["bare_k_bear_conflict", "high_vol_distribution"]


def test_structure_protect_uses_confirmed_bull_neck_else_defense():
    row = {"code": "DOUBLE_BOTTOM", "direction": "bull", "price_confirmed": True, "neckline": 101.0}
    verdict = {"primary_code": "DOUBLE_BOTTOM", "direction": "bull", "elim_rows": [row]}
    assert _views(verdict=verdict)[0]["structure_protect_px"] == 101.0
    assert _views(verdict=verdict, close=100.0)[0]["structure_protect_px"] == 95.0
    assert _views(verdict=verdict, disposition=True)[0]["structure_protect_px"] == 95.0


def test_payload_adds_views_and_keeps_dual_scenarios_shape(tmp_path):
    frame = _rising()
    db = tmp_path / "shape.db"
    _write_db(db, "2330", frame)
    payload = cpv2.build_chart_payload_v2("2330", str(frame["date"].iloc[-1]), db_path=str(db))
    assert set(payload["holding_view"]) == HOLDING_KEYS
    assert set(payload["watching_view"]) == WATCHING_KEYS
    assert set(payload["structure_observations"]) == {
        "end_wave_pe_risk", "end_wave_pe", "vol_digest_pullback_watch", "vol_digest_sources", "subwave_15m_trim_hint",
    }
    assert payload["watching_view"]["launch_allowed"] is payload["verdict"]["launch_allowed"]
    scenarios = payload["dual_scenarios"]
    assert set(scenarios) == {"primary_case", "alt_or_bear_case", "suppressed_reason"}
    for name, extra in (("primary_case", {"status"}), ("alt_or_bear_case", set())):
        if scenarios[name] is not None:
            assert set(scenarios[name]) == {"condition_px", "invalidation_px", "note", "targets", "title"} | extra
    assert {"meta", "verdict", "levels", "overlay_segments", "bars_daily", "thumbnail_def"} <= set(payload)
