"""單一快照、狀態機與 12 條出圖閘門。"""
from types import SimpleNamespace

import pytest

from chart_audit import (
    AnalysisSnapshot,
    ChartAuditError,
    append_huang_notes,
    apply_live_snapshot,
    assert_painted_canvas,
    b_retracement_pct,
    compute_scenario_probabilities,
    fill_emerging_t1,
    painted_badge,
    reconcile_report,
    validate_chart_and_report,
)
from face_guard import box_tier


def _piv(idx, price, kind, date):
    return SimpleNamespace(idx=idx, price=price, kind=kind, date_str=date)


def _res(**kw):
    base = dict(
        mode="MAJOR_WAVE2_PULLBACK", title_badge="多頭", major_pivots=[],
        fib_levels={}, targets={}, invalidation_price=100, stage_lines=[],
        face={}, plan=SimpleNamespace(trail_stop=120, period=""),
        chart_pattern=None, active_sub_pivots=[], dual_scenario=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _q(**kw):
    base = dict(
        price=110, low=108, high=112, open=109, ref_price=100, chg_pct=10.0,
        market="TW", cum_lots=500, t1_low=100, t1_close=100,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_retrace_uses_leg_not_tiny_span():
    res = _res(major_pivots=[
        ("起點", _piv(1, 100, "L", "20260101")),
        ("A", _piv(10, 200, "H", "20260201")),
        ("B", _piv(20, 145, "L", "20260301")),
    ])
    assert b_retracement_pct(res, 145) == 55.0
    assert b_retracement_pct(res, 50) == 0.0  # 超過 120 不當回撤


def test_reconcile_collapses_two_retrace_prints():
    res = _res(major_pivots=[
        ("起點", _piv(1, 100, "L", "20260101")),
        ("A", _piv(10, 200, "H", "20260201")),
        ("B", _piv(20, 145, "L", "20260301")),
    ])
    audit = apply_live_snapshot(res, _q(price=145, low=145, high=150, chg_pct=-1))
    text = reconcile_report("上段回撤 55.0%\n下段回撤 688.9%", audit)
    assert "688" not in text
    assert text.count("55.0%") >= 1


def test_l1_broke_invalidation_blocks_neutral():
    res = _res(invalidation_price=100, stage_lines=["裸K中性整理", "正常區間"])
    audit = apply_live_snapshot(res, _q(price=90, low=88, high=95, chg_pct=-5, ref_price=95))
    assert audit.level == "L1"
    assert "失效線" in audit.level_line
    report = reconcile_report("正常區間\n洗盤\n守穩上看\n中性整理", audit)
    assert "正常區間" not in report
    assert "洗盤" not in report


def test_green_day_drops_yesterday_limit_lock():
    res = _res(stage_lines=["跌停鎖死｜防隔日跳空續殺"])
    audit = apply_live_snapshot(res, _q(chg_pct=3.4, price=103.4, low=100, high=104))
    report = reconcile_report("昨日跌停鎖死｜防隔日跳空續殺", audit)
    assert "跌停鎖死" not in report
    assert audit.level != "L1"


def test_bear_does_not_take_false_break_and_downside_is_negative():
    pat = SimpleNamespace(side="bear", neck=585, target=538.2, name="旗型")
    res = _res(mode="IMPULSE_BEAR", title_badge="空頭推動浪", chart_pattern=pat, invalidation_price=900,
               targets={"等幅": 538.2}, major_pivots=[("(3)", _piv(3, 585, "L", "12/01"))])
    audit = apply_live_snapshot(res, _q(price=570, low=560, high=600, ref_price=590, chg_pct=-3, t1_low=585))
    assert audit.level == "L2"
    assert "假突破" not in audit.level_line
    assert audit.downside_pct < 0
    report = reconcile_report("誤判假突破長上影 回測防守 +312.9%", audit)
    assert "假突破" not in report
    assert "+312.9%" not in report
    assert "下看風險目標" in report


def test_touch_is_strict_less_than():
    res = _res()
    held = apply_live_snapshot(res, _q(price=120, low=120, high=121, chg_pct=0, ref_price=119, t1_close=130))
    assert held.broke_defense is False
    pierced = apply_live_snapshot(res, _q(price=121, low=119, high=122, chg_pct=1, ref_price=118, t1_close=130))
    assert pierced.broke_defense is True


def test_emerging_fill_and_isolation():
    rows = [{"date": "20261210", "stock_name": "測", "open": 10, "high": 11, "low": 9, "close": 10, "volume": 5}]
    filled, note = fill_emerging_t1(rows, "20261214", 12.5, [{"t": "202612110930", "o": 12, "h": 13, "l": 11, "v": 3}])
    assert note
    assert any("20261211" in str(r["date"]) for r in filled)
    res = _res(stage_lines=["打開跌停", "13:30 帶量站回"])
    audit = apply_live_snapshot(res, _q(market="EM", lots=5, cum_lots=5, price=12, low=11, high=13, chg_pct=1, ref_price=12))
    report = reconcile_report("打開跌停看 13:30 帶量站回", audit)
    assert "跌停" not in report and "13:30" not in report and "帶量" not in report
    with pytest.raises(ChartAuditError):
        validate_chart_and_report(audit, "興櫃跌停", audit.as_meta())


def test_gate_rejects_placeholder_and_wild_retrace():
    snap = AnalysisSnapshot(
        prev_close=100, change_pct=1, b_retracement_pct=55, primary_defense=90,
        primary_resistance=110, invalidation=80, kline_verdict="正常區間",
        market="上市", is_bearish=False, level="L6", level_line="正常區間", price=101,
    )
    with pytest.raises(ChartAuditError):
        validate_chart_and_report(snap, "上壓 上方關卡", snap.as_meta())
    wild = AnalysisSnapshot(
        prev_close=100, change_pct=1, b_retracement_pct=688.9, primary_defense=90,
        primary_resistance=110, invalidation=80, kline_verdict="x",
        market="上市", is_bearish=False, level="L6", level_line="正常區間", price=50,
    )
    with pytest.raises(ChartAuditError):
        validate_chart_and_report(wild, "回撤 55%", wild.as_meta())


def test_false_inequality_is_dropped_not_rewritten():
    res = _res(major_pivots=[
        ("起點", _piv(1, 100, "L", "20260101")),
        ("A", _piv(10, 200, "H", "20260201")),
        ("B", _piv(20, 145, "L", "20260301")),
    ])
    audit = apply_live_snapshot(res, _q(price=145, low=140, high=150, chg_pct=-1, ref_price=146))
    text = reconcile_report("B 波回撤 55.0% > 78.6%：不該留下比較", audit)
    assert "55.0% > 78.6%" not in text
    assert "688" not in text


def test_broken_defense_reclaim_is_above_price():
    res = _res(invalidation_price=255.5, plan=SimpleNamespace(trail_stop=298.5, period=""))
    audit = apply_live_snapshot(res, _q(price=284.5, low=280, high=290, chg_pct=-4.7, ref_price=298, t1_close=303))
    assert audit.level == "L2"
    assert audit.broken_defense == 298.5
    assert "298.5" in audit.level_line
    assert "255.5" not in audit.level_line
    report = reconcile_report("舊句", audit)
    assert "收盤站回 298.5 才解除警戒" in report
    assert "站回 0" not in report
    validate_chart_and_report(audit, report, audit.as_meta())


def test_gate_rejects_engineering_note_and_spam():
    snap = AnalysisSnapshot(
        prev_close=100, change_pct=-2, b_retracement_pct=40, primary_defense=90,
        primary_resistance=110, invalidation=80, kline_verdict="破位防守警戒",
        market="上市", is_bearish=False, level="L2", level_line="警戒：盤中已跌破原防守 110",
        price=100, low=95, high=112, broken_defense=110, next_defense=90,
        badge_title="破原防守警戒", badge_sub="破 110",
    )
    with pytest.raises(ChartAuditError):
        validate_chart_and_report(snap, "紀律：不印\n" + "\n".join([snap.level_line] * 3), snap.as_meta())


def test_neck_above_t1_close_is_not_broken_defense():
    res = _res(
        fib_levels={"頸線": 2350, "B0.500": 2200},
        plan=SimpleNamespace(trail_stop=2350, period=""),
        invalidation_price=1800,
    )
    audit = apply_live_snapshot(res, _q(price=2040, low=2000, high=2100, chg_pct=-1, ref_price=2060, t1_close=2060))
    assert audit.broken_defense == 0
    assert audit.level != "L2"
    assert "破原防守" not in audit.level_line


def test_bear_script_does_not_say_stabilize():
    pat = SimpleNamespace(side="bear", neck=900, target=538.2, name="旗型")
    res = _res(mode="IMPULSE_BEAR", title_badge="空頭推動浪", chart_pattern=pat, invalidation_price=897,
               targets={"等幅": 538.2}, plan=SimpleNamespace(trail_stop=897, period=""),
               major_pivots=[("(3)", _piv(3, 590, "L", "12/01"))])
    audit = apply_live_snapshot(res, _q(price=560, low=540, high=600, ref_price=580, chg_pct=-4, t1_low=590, t1_close=580))
    report = reconcile_report("B 波回撤 104.0% > 78.6%", audit)
    blob = report + " ".join(" ".join(map(str, c)) for c in (res.face.get("scripts") or []))
    assert "止穩" not in blob
    assert "B 波回撤" not in blob
    assert "538.2" in blob
    assert "嚴禁摸底接刀" in blob


def test_bearish_does_not_break_an_invalidation_above_price():
    pat = SimpleNamespace(side="bear", neck=900, target=700, name="M頭")
    res = _res(mode="CHART_PATTERN", title_badge="M頭", chart_pattern=pat, invalidation_price=843,
               plan=SimpleNamespace(trail_stop=843, period=""))
    audit = apply_live_snapshot(res, _q(price=787, low=780, high=800, ref_price=790, chg_pct=-0.4, t1_low=800, t1_close=790))
    blob = audit.level_line + "\n" + "\n".join(audit.watch_lines)
    assert "跌破結構失效" not in blob
    assert "觸及失效" not in blob


def test_bear_impulse_ignores_yesterday_low():
    res = _res(mode="IMPULSE_BEAR", title_badge="空頭推動浪", invalidation_price=900,
               major_pivots=[("(3)", _piv(4, 715, "L", "12/02"))],
               plan=SimpleNamespace(trail_stop=816, period=""))
    audit = apply_live_snapshot(res, _q(price=800, low=790, high=820, ref_price=816, chg_pct=-2, t1_low=816, t1_close=816))
    assert "816" not in audit.level_line
    assert audit.level != "L2"


def test_dates_are_not_treated_as_price_ranges():
    snap = AnalysisSnapshot(
        prev_close=100, change_pct=1, b_retracement_pct=20, primary_defense=90,
        primary_resistance=120, invalidation=80, kline_verdict="正常區間",
        market="上市", is_bearish=False, level="L6", level_line="正常區間",
        price=110, low=100, high=112,
    )
    src = "箱型：12/11 低 118.0 ～ 10/16 高 164.5\n處置 12/14~12/18\n【盤中即時盯盤與後續關卡注意】\n"
    out = reconcile_report(src, snap)
    assert "10～118" not in out
    assert "14/18" not in out
    assert "12/14" in out and "12/18" in out
    assert "10/16" in out


def test_resting_badge_and_new_gates():
    res = _res(stage_lines=["低檔箱型整理"], plan=SimpleNamespace(trail_stop=90, period="結構觀察"))
    audit = apply_live_snapshot(res, _q(price=100, low=98, high=102, open=99.5, ref_price=100, chg_pct=0.2, t1_close=100))
    assert audit.level == "L6"
    assert res.face.get("badge_override")
    assert "防守" in str(res.face["badge_override"][1])
    meta = audit.as_meta()
    meta["painted_badge"] = ""
    meta["header"] = "情境預估｜盤後定格｜2026/12/14（週一）13:30（待官方日K落地）\n盤中即時｜13:30 未收盤"
    meta["inset_title"] = "【60分K細浪｜現況浪】"
    with pytest.raises(ChartAuditError) as exc:
        validate_chart_and_report(audit, "預估全日量 100 張\n低 10～118", meta)
    blob = "；".join(exc.value.failures)
    assert "現況浪" in blob
    assert "盤後定格與未收盤並存" in blob
    assert "正常區間徽章為空" in blob


def test_box_tier_follows_close():
    res = _res(mode="FALLBACK_FIB_BOX", fib_levels={"0.500 多空": 250, "0.618 強勢": 257.5, "箱頂": 280})
    assert box_tier(res, 251.5) == "中檔箱型"
    assert box_tier(res, 260) == "高檔箱型"
    assert box_tier(res, 240) == "低檔箱型"
    boxed = _res(
        mode="FALLBACK_FIB_BOX",
        fib_levels={"0.500 多空": 50.0, "0.618 強勢": 56.3, "箱頂": 58.9},
        stage_lines=["位階：低檔箱型整理（多空分界 50.0 下）"],
        plan=SimpleNamespace(trail_stop=54.7, trail_name="回測", period=""),
        invalidation_price=52.1,
    )
    audit = apply_live_snapshot(
        boxed, _q(price=57.0, open=56.6, low=56.2, high=57.1, ref_price=55.2, chg_pct=3.2, t1_close=55.2, t1_low=54.0),
    )
    assert audit.badge_title == "高檔箱型"
    assert "56.3" in str(audit.badge_sub)
    assert any("高檔箱型" in str(ln) for ln in boxed.stage_lines)


def test_painted_canvas_five_gates():
    levels = [251.5, 257.5, 250.0, 280.0]
    ok = [
        "劇本甲", "劇本乙", "劇本丙",
        "守回 257.5", "下看 250.0", "帶量站回 280.0",
    ]
    assert assert_painted_canvas(ok, [], levels=levels, frozen=True, layer=1, limit_locked=False, primary_targets=[280]) == []
    missing = assert_painted_canvas(["劇本甲", "劇本乙"], [], levels=levels, frozen=False, layer=0, limit_locked=False, primary_targets=[1])
    assert any("劇本丙" in x for x in missing)
    doubled = assert_painted_canvas(ok + ["高檔箱型・低檔箱型"], [], levels=levels, frozen=False, layer=0, limit_locked=True, primary_targets=[1])
    assert any("並寫" in x for x in doubled)
    ghost = assert_painted_canvas(ok + ["分界 1805.0"], [], levels=levels, frozen=False, layer=0, limit_locked=True, primary_targets=[1])
    assert any("1805" in x for x in ghost)
    frozen = assert_painted_canvas(ok + ["預估量比 1.20x"], [], levels=levels, frozen=True, layer=0, limit_locked=True, primary_targets=[1])
    assert any("預估量比" in x for x in frozen)
    empty = assert_painted_canvas(ok, [], levels=levels, frozen=False, layer=1, limit_locked=False, primary_targets=[])
    assert any("箭頭" in x for x in empty)
    clash = assert_painted_canvas(
        ["A 100", "B 110", "劇本甲", "劇本乙", "劇本丙"],
        [(0, 0, 10, 10), (2, 2, 12, 12)],
        levels=levels, frozen=False, layer=0, limit_locked=True, primary_targets=[1],
    )
    assert any("撞字" in x for x in clash)


def test_bear_down_target_survives_align():
    primary = SimpleNamespace(rising=False, target_prices=[715.0], label="主", condition_text="")
    alt = SimpleNamespace(rising=True, target_prices=[900.0], label="備", condition_text="")
    res = _res(
        mode="IMPULSE_BEAR",
        dual_scenario=SimpleNamespace(pivot_price=800, primary=primary, alternate=alt),
        invalidation_price=900,
        major_pivots=[("(3)", _piv(1, 700, "L", "20261201"))],
    )
    audit = apply_live_snapshot(res, _q(price=780, low=770, high=790, ref_price=800, chg_pct=-2))
    assert 715.0 in res.dual_scenario.primary.target_prices or audit.level in ("L1", "L2", "L5")


def test_up_day_cannot_say_price_down():
    res = _res()
    audit = apply_live_snapshot(res, _q(chg_pct=0.57, price=100.5, low=100.2, high=101, ref_price=100))
    report = reconcile_report("價跌且量縮洗盤，多頭控盤健康", audit)
    assert "價跌且量縮" not in report


def test_script_probs_sum_and_stay_in_band():
    res = _res(invalidation_price=90, targets={"上": 130})
    audit = apply_live_snapshot(res, _q(price=100, low=98, high=102, ref_price=99, chg_pct=1.0))
    a, b, c = audit.script_probs
    assert a + b + c == 100
    assert 10 <= a <= 75 and 10 <= b <= 75 and 10 <= c <= 75
    again = compute_scenario_probabilities(res, audit, None, us_pct=1.2)
    assert sum(again) == 100
    assert all(10 <= x <= 75 for x in again)


def test_huang_notes_do_not_replace_defense():
    res = _res(
        mode="FALLBACK_FIB_BOX",
        invalidation_price=52.1,
        fib_levels={"箱頂": 80.0, "0.618 強勢": 70.0},
        targets={"上": 80.0},
        stage_lines=["位階：中檔箱型"],
        face={"scripts": [("甲", "觀察", "守 60", "原紀律"), ("乙", "區間", "60～70", "原區間紀律"), ("丙", "條件", "過 80", "原條件")]},
    )
    audit = apply_live_snapshot(res, _q(price=68, low=66, high=69, ref_price=67, chg_pct=1.5))
    defense, inv, badge = audit.primary_defense, res.invalidation_price, audit.badge_title
    append_huang_notes(res, None, audit)
    assert res.invalidation_price == inv
    assert audit.primary_defense == defense
    assert audit.badge_title == badge
    assert res.targets["上"] == 80.0
    assert len(res.face["scripts"]) == 3


def test_pivot_slash_price_is_still_a_ghost_if_unknown():
    levels = [251.5, 257.5, 250.0, 280.0]
    ok = ["劇本甲", "劇本乙", "劇本丙", "A頂/251.5(12/02)"]
    assert assert_painted_canvas(ok, [], levels=levels, frozen=False, layer=0, limit_locked=True, primary_targets=[1]) == []
    ghost = assert_painted_canvas(ok + ["B底/1805.0(12/11)"], [], levels=levels, frozen=False, layer=0, limit_locked=True, primary_targets=[1])
    assert any("1805" in x for x in ghost)


def test_inset_bar_occlusion_is_reported():
    texts = ["劇本甲", "劇本乙", "劇本丙", "現價 100"]
    boxes = [(0, 0, 0, 0), (0, 0, 0, 0), (0, 0, 0, 0), (10, 10, 30, 20)]
    bad = assert_painted_canvas(
        texts, boxes, levels=[100], frozen=False, layer=0, limit_locked=True, primary_targets=[1],
        bar_boxes=[(12, 12, 28, 18)],
    )
    assert any("縮圖K棒被擋住" in x for x in bad)
    ticks = assert_painted_canvas(
        ["劇本甲", "劇本乙", "劇本丙", "12/09"],
        [(0, 0, 0, 0), (0, 0, 0, 0), (0, 0, 0, 0), (10, 10, 30, 20)],
        levels=[100], frozen=False, layer=0, limit_locked=True, primary_targets=[1],
        bar_boxes=[(12, 12, 28, 18)],
    )
    assert not any("縮圖K棒被擋住" in x for x in ticks)


def _audit(**kw):
    base = dict(
        prev_close=100, change_pct=-1, b_retracement_pct=0.4,
        primary_defense=90, primary_resistance=120, invalidation=80,
        kline_verdict="", market="TW", is_bearish=False, level="L6",
        level_line="", price=100, layer=2, badge_title="",
    )
    base.update(kw)
    return AnalysisSnapshot(**base)


def test_canvas_rejects_amateur_prior_labels_and_checks_inset():
    from scenario_forecast_chart import HEADER_SUB_60, _INSET_TEXT_CAP, _INSET_XLIM_PAD

    assert HEADER_SUB_60 == "60分K細浪放大鏡"
    assert _INSET_TEXT_CAP <= _INSET_XLIM_PAD
    base = ["劇本甲", "劇本乙", "劇本丙", "現價 距防守 +1.2%", "60分K細浪放大鏡"]
    assert assert_painted_canvas(
        base, [], levels=[100], frozen=False, layer=0, limit_locked=True, primary_targets=[1],
        inset_n=4, inset_right_px=80, require_live_chip=True,
    ) == []
    amateur = assert_painted_canvas(
        base + ["前1底/255.5(11/23)"], [],
        levels=[255.5, 100], frozen=False, layer=0, limit_locked=True, primary_targets=[1],
    )
    assert any("外行浪標" in x for x in amateur)
    missing = assert_painted_canvas(
        ["劇本甲", "劇本乙", "劇本丙", "失效 80"],
        [(0, 0, 10, 10)] * 4,
        levels=[80, 100], frozen=False, layer=0, limit_locked=True, primary_targets=[1],
        inset_n=4, require_live_chip=True,
    )
    assert any("放大鏡缺現價" in x for x in missing)
    dup = assert_painted_canvas(
        ["劇本甲", "劇本乙", "劇本丙", "現價 100", "防守 90", "防守 90"],
        [(0, 0, 10, 10)] * 6,
        levels=[90, 100], frozen=False, layer=0, limit_locked=True, primary_targets=[1],
        inset_n=6, require_live_chip=True,
    )
    assert any("水平線標重複" in x for x in dup)
    over = assert_painted_canvas(
        ["劇本甲", "劇本乙", "劇本丙", "現價 100", "破255.50"],
        [(0, 0, 10, 10), (0, 0, 10, 10), (0, 0, 10, 10), (0, 0, 40, 10), (0, 0, 120, 10)],
        levels=[100, 255.5], frozen=False, layer=0, limit_locked=True, primary_targets=[1],
        inset_n=5, inset_right_px=80, require_live_chip=True,
    )
    assert any("放大鏡右側越界" in x for x in over)
    old = assert_painted_canvas(
        base + ["30分K細浪放大鏡"], [],
        levels=[100], frozen=False, layer=0, limit_locked=True, primary_targets=[1],
    )
    assert any("30分K" in x for x in old)


def test_huang_skips_healthy_on_black_bar_and_nine_only_after_break():
    import pandas as pd

    calm = pd.DataFrame({
        "open": [100.0] * 25, "high": [101.0] * 25, "low": [99.0] * 25,
        "close": [100.0] * 25, "volume": [1000.0] * 22 + [700.0, 700.0, 700.0],
    })
    res = _res(
        mode="BOTTOM_ABC_BOUNCE", invalidation_price=80,
        major_pivots=[("B", _piv(10, 90, "L", "12/11"))], stage_lines=[],
    )
    audit = _audit(price=100, invalidation=80, level="L6", layer=2)
    append_huang_notes(res, calm, audit)
    assert any("B 波量縮回測健康" in n for n in res.stage_lines)
    assert not any("九波" in n for n in res.stage_lines)

    black = calm.copy()
    black.loc[24, ["open", "high", "low", "close"]] = [110.0, 111.0, 90.0, 91.0]
    res_b = _res(
        mode="BOTTOM_ABC_BOUNCE", invalidation_price=80,
        major_pivots=[("B", _piv(10, 90, "L", "12/11"))], stage_lines=[],
    )
    append_huang_notes(res_b, black, _audit(price=91, invalidation=80, level="L6", layer=2))
    assert not any("健康" in n for n in res_b.stage_lines)

    res_l = _res(
        mode="BOTTOM_ABC_BOUNCE", invalidation_price=80,
        major_pivots=[("B", _piv(10, 90, "L", "12/11"))], stage_lines=[],
    )
    append_huang_notes(
        res_l, calm,
        _audit(price=100, invalidation=80, level="L1", layer=2, kline_verdict="一字跌停鎖死"),
    )
    assert not any("健康" in n for n in res_l.stage_lines)
    assert not any("九波" in n for n in res_l.stage_lines)

    res_n = _res(
        mode="BOTTOM_ABC_BOUNCE", invalidation_price=80,
        major_pivots=[("B", _piv(10, 90, "L", "12/11"))], stage_lines=[],
    )
    append_huang_notes(res_n, calm, _audit(price=70, invalidation=80, level="L1", layer=2))
    assert any("九波" in n for n in res_n.stage_lines)

    bald = calm.copy()
    bald.loc[24, ["open", "high", "low", "close"]] = [110.0, 117.4, 91.0, 91.0]
    res_bald = _res(
        mode="BOTTOM_ABC_BOUNCE", invalidation_price=80,
        major_pivots=[("B", _piv(10, 90, "L", "12/11"))], stage_lines=[],
    )
    append_huang_notes(res_bald, bald, _audit(price=91, invalidation=80, level="L6", layer=2))
    assert not any("B 波量縮回測健康" in n for n in res_bald.stage_lines)

    res_tag = _res(
        mode="BOTTOM_ABC_BOUNCE", invalidation_price=80,
        major_pivots=[("B", _piv(10, 90, "L", "12/11"))], stage_lines=[],
    )
    res_tag.main_force = type("MF", (), {"tag": "實體長黑空方主導", "bias": ""})()
    append_huang_notes(res_tag, calm, _audit(price=100, invalidation=80, level="L6", layer=2))
    assert not any("B 波量縮回測健康" in n for n in res_tag.stage_lines)

    res_l2 = _res(
        mode="BOTTOM_ABC_BOUNCE", invalidation_price=80,
        major_pivots=[("B", _piv(10, 90, "L", "12/11"))], stage_lines=[],
    )
    append_huang_notes(res_l2, calm, _audit(price=100, invalidation=80, level="L2", layer=2))
    assert not any("B 波量縮回測健康" in n for n in res_l2.stage_lines)


def test_broke_prior_clears_healthy_and_canvas_rejects_both():
    from scenario_forecast_chart import _mark_broke_prior

    res = _res(
        stage_lines=["B 波量縮回測健康（量比 0.70x），非推動下殺"],
        face={"watch_lines": ["量縮回測健康"], "extra_notes": ["還在量縮回測健康"], "audit": {}},
    )
    res._live_audit = SimpleNamespace(level="L6", broken_defense=0)
    _mark_broke_prior(res, 298.5)
    assert res._live_audit.level == "L2"
    assert res._live_audit.broken_defense == 298.5
    assert res.face["badge_override"][0] == "破原防守警戒"
    blob = " ".join(str(x) for x in res.stage_lines + res.face["watch_lines"] + res.face["extra_notes"])
    assert "量縮回測健康" not in blob
    bad = assert_painted_canvas(
        ["劇本甲", "劇本乙", "劇本丙", "破原防守警戒", "B 波量縮回測健康"],
        [],
        levels=[298.5, 100], frozen=False, layer=2, limit_locked=False, primary_targets=[80],
    )
    assert any("破原防守仍寫量縮健康" in x for x in bad)


def test_status_row_follows_badge_and_intraday_state_key():
    from scenario_forecast_chart import _strategy_rows

    res = _res(
        plan=SimpleNamespace(
            up_lines=["站上 120"], down_lines=["守 90"], trail_stop=90,
            alert="長上影遇壓", period="區間／短打紀律期",
        ),
        face={"badge_override": ("型態醞釀觀察期", "防守 90", "#f97316", "#1a0a00"), "audit": {}},
    )
    rows = _strategy_rows(res, None)
    status = next(r for r in rows if r.startswith("現況／警戒："))
    assert status.startswith("現況／警戒：型態醞釀觀察期")
    assert "長上影遇壓" in status
    assert "區間／短打紀律期" not in status
    live = _strategy_rows(res, [("狀態", "盤中洗盤觀察")])
    live_status = next(r for r in live if r.startswith("現況／警戒："))
    assert live_status == "現況／警戒：盤中洗盤觀察"


def test_broke_prior_upside_and_bear_invalid_direction():
    from scenario_forecast_chart import _strategy_rows

    res = _res(
        plan=SimpleNamespace(
            up_lines=["站上 1510.2", "站上 1600"], down_lines=["下看 1400"],
            trail_stop=1400, alert="", period="破位觀察",
        ),
        face={
            "badge_override": ("破原防守警戒", "破 1525.0", "#7F1D1D", "#FECACA"),
            "audit": {"broken_defense": 1525.0, "price": 1500},
        },
    )
    up = next(r for r in _strategy_rows(res, None) if r.startswith("往上："))
    assert up.startswith("往上：先站回原防守 1525")
    assert "1510" not in up
    assert "1600" in up

    bear = _res(
        mode="IMPULSE_BEAR", invalidation_price=124.5,
        face={
            "audit": {"price": 101.39},
            "badge_override": ("型態跌破警戒", "破 124.50 失效", "#ef4444", "#ffffff"),
        },
    )
    badge = painted_badge(bear)
    assert "站回" in badge[1] and "失效" in badge[1]
    assert "破 124.50 失效" not in badge[1]
    bad = assert_painted_canvas(
        ["劇本甲", "劇本乙", "劇本丙", "破 124.50 失效"],
        [],
        levels=[124.5, 101.39], frozen=False, layer=0, limit_locked=False, primary_targets=[90],
        bearish=True, price=101.39,
    )
    assert any("空頭高價失效寫成破" in x for x in bad)


def _panel_body_texts(fig, needle: str):
    return [t for t in fig.texts if needle in t.get_text() and not str(t.get_text()).startswith("現況")]


def test_status_wrap_keeps_row_color_and_weight():
    import matplotlib
    matplotlib.use("Agg", force=False)
    import matplotlib.pyplot as plt
    from matplotlib.colors import to_hex

    from scenario_forecast_chart import _paint_strategy_panel

    def _hex(artist) -> str:
        raw = artist.get_color()
        return raw.upper() if isinstance(raw, str) else to_hex(raw).upper()

    def _bold(artist) -> bool:
        w = artist.get_fontweight()
        return w in ("bold", "700", 700) or (isinstance(w, (int, float)) and w >= 600)

    fig = plt.figure(figsize=(16, 9))
    alert = "破原防守警戒，" + "整理觀望，" * 12
    res = _res(
        plan=SimpleNamespace(up_lines=["站上 120"], down_lines=["守 90"], trail_stop=90, alert="", period=""),
        face={"audit": {}}, stage_lines=[],
    )
    _paint_strategy_panel(fig, res, [("現況", alert)])
    tails = [t for t in fig.texts if "整理觀望" in t.get_text() and "警戒" not in t.get_text()]
    assert len(tails) >= 1
    assert all(_hex(t) == "#FF5C6C" and _bold(t) for t in tails)
    plt.close(fig)

    fig = plt.figure(figsize=(16, 9))
    watch = "深回洗盤，" + "區間整理，" * 12
    _paint_strategy_panel(fig, res, [("現況", watch)])
    tails = [t for t in fig.texts if "區間整理" in t.get_text() and "深回" not in t.get_text()]
    assert len(tails) >= 1
    assert all(_hex(t) == "#FACC15" and _bold(t) for t in tails)
    plt.close(fig)

    fig = plt.figure(figsize=(16, 9))
    plain = "結構持平，" + "沿用原判，" * 12
    _paint_strategy_panel(fig, res, [("現況", plain)])
    tails = [t for t in fig.texts if "沿用原判" in t.get_text() and "結構持平" not in t.get_text()]
    assert len(tails) >= 1
    assert all(_hex(t) == "#F1F5F9" and not _bold(t) for t in tails)
    plt.close(fig)


def test_emerging_inset_uses_official_close_for_line_and_arrows():
    import matplotlib
    matplotlib.use("Agg", force=False)
    import matplotlib.pyplot as plt
    import pandas as pd

    import scenario_forecast_chart as sf

    seen = {}

    def _arrows(ax_in, dual, price, m, y_lo, y_hi, vol_hi=None, res=None):
        seen["price"] = float(price)
        return []

    orig = sf._inset_scenario_arrows
    sf._inset_scenario_arrows = _arrows
    try:
        bars = [
            ("202612150930", 10.0, 12.0, 9.0, 50.0),
            ("202612151030", 11.0, 13.0, 10.0, 50.0),
        ]
        df = pd.DataFrame({"date": ["20261215", "20261215"], "close": [55.5, 55.5]})
        fig, ax = plt.subplots()
        res = _res(
            mode="IDLE", face={}, invalidation_price=None, targets={}, fib_levels={},
            plan=SimpleNamespace(trail_stop=None),
        )
        res.quote_basis = "emerging"
        res.open_is_ref = True
        res.major_pivots = []
        res.wave4_state = None
        res.zz60 = []
        res.zz60_used = []
        res.vol_zone = None
        res.chart_pattern = None
        res.dual_scenario = SimpleNamespace()
        sf._paint_inset_60m(ax, df, res, None, bars, 2)
        assert abs(seen["price"] - 55.5) < 1e-6
        whites = [
            float(ln.get_ydata()[0]) for ln in ax.lines
            if str(ln.get_color()).lower() == "#f8fafc"
        ]
        assert any(abs(y - 55.5) < 1e-6 for y in whites)
        assert any(str(t.get_text()).startswith("現價") for t in ax.texts)
        plt.close(fig)

        seen.clear()
        fig, ax = plt.subplots()
        listed = _res(
            mode="IDLE", face={}, invalidation_price=None, targets={}, fib_levels={},
            plan=SimpleNamespace(trail_stop=None),
        )
        listed.quote_basis = ""
        listed.open_is_ref = False
        listed.major_pivots = []
        listed.wave4_state = None
        listed.zz60 = []
        listed.zz60_used = []
        listed.vol_zone = None
        listed.chart_pattern = None
        listed.dual_scenario = SimpleNamespace()
        sf._paint_inset_60m(ax, df, listed, None, bars, 2)
        assert abs(seen["price"] - 50.0) < 1e-6
        plt.close(fig)

        seen.clear()
        fig, ax = plt.subplots()
        held = _res(
            mode="IDLE", face={"live_px": 60.0}, invalidation_price=None, targets={}, fib_levels={},
            plan=SimpleNamespace(trail_stop=None),
        )
        held.quote_basis = "emerging"
        held.open_is_ref = True
        held.major_pivots = []
        held.wave4_state = None
        held.zz60 = []
        held.zz60_used = []
        held.vol_zone = None
        held.chart_pattern = None
        held.dual_scenario = SimpleNamespace()
        sf._paint_inset_60m(ax, df, held, None, bars, 2)
        assert abs(seen["price"] - 60.0) < 1e-6
        plt.close(fig)
    finally:
        sf._inset_scenario_arrows = orig


def test_memo_put_uses_bar_written_during_attach(tmp_path, monkeypatch):
    import os
    import sqlite3
    from datetime import datetime, timedelta

    import elliott_wave_engine as ewe
    import scenario_forecast_chart as sf
    from trading_calendar import fuse_end_trading_date

    today = "".join(ch for ch in str(fuse_end_trading_date() or "") if ch.isdigit())[:8]
    assert len(today) == 8
    end = datetime.strptime(today, "%Y%m%d") - timedelta(days=3)
    dates = [(end - timedelta(days=79 - i)).strftime("%Y%m%d") for i in range(80)]
    db = str(tmp_path / "memo.db")
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, stock_name TEXT, "
        "open REAL, high REAL, low REAL, close REAL, volume REAL, turnover_k REAL)"
    )
    con.executemany(
        "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?)",
        [(d, "TMEMO", "測", 100, 101, 99, 100, 800, 0) for d in dates],
    )
    con.commit()
    con.close()

    def fake_analyze(df, sid, name, **kwargs):
        return SimpleNamespace(
            mode="FALLBACK_FIB_BOX", title_badge="結構觀察", stage_lines=[], face={},
            targets={}, invalidation_price=None, major_pivots=[], main_force=None,
            wave4_state=None, chart_summary_lines=[], confidence_note="",
            plan=SimpleNamespace(trail_stop=None, up_lines=[], down_lines=[], alert="", period=""),
            detailed_report_text="非買訊", all_leg_reports=[],
        )

    def fake_layout(*args, **kwargs):
        out = kwargs["out_path"]
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        with open(out, "wb") as fh:
            fh.write(b"\xff\xd8\xff" + b"0" * 20000)
        return out

    real_attach = sf._attach_session_close
    state = {"n": 0}

    def attach(df, sid, db_path):
        if state["n"] == 0:
            state["n"] = 1
            con2 = sqlite3.connect(db_path)
            con2.execute(
                "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?)",
                (today, sid, "測", 180, 190, 170, 188.5, 900, 0),
            )
            con2.commit()
            con2.close()
        return real_attach(df, sid, db_path)

    keys = []
    real_key = sf._scenario_memo_key

    def spy_key(sid, path, card=None):
        key = real_key(sid, path, card)
        keys.append(key)
        return key

    monkeypatch.setattr(ewe, "analyze_wave_structure", fake_analyze)
    monkeypatch.setattr(sf, "render_scenario_layout", fake_layout)
    monkeypatch.setattr(sf, "load_subwave_bars", lambda *a, **k: ([], "none"))
    monkeypatch.setattr(sf, "_attach_session_close", attach)
    monkeypatch.setattr(sf, "_scenario_memo_key", spy_key)
    monkeypatch.setattr("config.get_charts_dir", lambda: str(tmp_path / "charts"))
    sf.clear_scenario_forecast_memo()
    out = str(tmp_path / "a.jpg")
    path, _cap, _meta = sf.render_scenario_forecast("TMEMO", db, out)
    assert path and os.path.isfile(path)
    assert state["n"] == 1
    assert len(keys) >= 2
    assert keys[0][3] != keys[-1][3]
    assert keys[-1][3][0] == today
    warm = sf.try_scenario_forecast_memo("TMEMO", db, str(tmp_path / "b.jpg"))
    assert warm and warm[0] and os.path.isfile(warm[0])


def test_seat_x_only_clears_near_y_main_marks():
    """Y 錨定極近的兩顆主圖標，只准橫移／切 ha；結束後必過 assert_main_marks_clear。"""
    import matplotlib

    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt

    from chart_audit import assert_main_marks_clear, seat_x_only

    fig = plt.figure(figsize=(8.0, 6.0), dpi=100)
    ax = fig.add_axes([0.12, 0.12, 0.76, 0.76])
    ax._wayne_role = "main"
    ax.set_xlim(0, 80)
    ax.set_ylim(240, 290)
    style = dict(
        fontsize=13,
        ha="left",
        va="bottom",
        clip_on=False,
        bbox=dict(boxstyle="round,pad=0.35", facecolor="white", edgecolor="0.3", alpha=1.0),
    )
    t1 = ax.text(40, 260.0, "下軌1底 260.0", **style)
    t2 = ax.text(40, 260.4, "下軌2底 272.0", **style)
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    a0 = t1.get_window_extent(rend)
    b0 = t2.get_window_extent(rend)
    from chart_audit import _box_area

    assert _box_area((a0.x0, a0.y0, a0.x1, a0.y1), (b0.x0, b0.y0, b0.x1, b0.y1)) > 1.0
    seated = seat_x_only(ax, [t1, t2])
    assert abs(t1.get_position()[1] - 260.0) < 1e-9
    assert abs(t2.get_position()[1] - 260.4) < 1e-9
    hits = assert_main_marks_clear(fig)
    assert hits == [], hits
    vis = [t for t in (t1, t2) if t.get_visible() and str(t.get_text() or "").strip()]
    assert vis
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    boxes = [t.get_window_extent(rend) for t in vis]
    for i, ba in enumerate(boxes):
        for bb in boxes[i + 1 :]:
            assert _box_area((ba.x0, ba.y0, ba.x1, ba.y1), (bb.x0, bb.y0, bb.x1, bb.y1)) <= 1.0
    plt.close(fig)
