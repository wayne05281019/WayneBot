"""七階段流水線：艾略特全型態、底部 A-B-C 統一、11 大型態 1.0x 目標、裸K否決、3036 紅徽章、60分K 共用 ZigZag。"""

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import chart_patterns as cpt
import ew_patterns as ewp
import wave_pipeline as wpl
import wave_plan_v7 as wp
from main_force_intent import apply_intent, read_intent
from wave_confirm_60m import recent_structure, zz60


def _path(points, vols=None, spread=0.004):
    """[(bar, close), …] 折線插值成日K；vols＝[(起bar, 量)…] 分段量能。"""
    n = points[-1][0] + 1
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    c = np.interp(np.arange(n), xs, ys)
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * (1 + spread)
    lo = np.minimum(o, c) * (1 - spread)
    v = np.full(n, 1000.0)
    for start, vol in vols or []:
        v[start:] = vol
    d = pd.bdate_range("2026-01-05", periods=n)
    return pd.DataFrame({"date": d, "open": o, "high": h, "low": lo, "close": c, "volume": v})


# ---------------------------------------------------------------- 第一層：艾略特全型態


def test_extension_and_truncation():
    ext = ewp.detect_extension([(0, 10), (5, 12), (8, 11), (20, 18), (24, 16.5), (30, 18.5)])
    assert ext and ext.startswith("第3浪延長") and "9 浪" in ext
    assert ewp.detect_truncation([(0, 10), (5, 13), (8, 11.5), (15, 18), (18, 16), (22, 17.5)], bull=True)
    assert not ewp.detect_truncation([(0, 10), (5, 13), (8, 11.5), (15, 18), (18, 16), (22, 19)], bull=True)


def test_leading_and_ending_diagonal_allow_overlap():
    pts = [(0, 100), (6, 120), (10, 108), (16, 124), (20, 116), (25, 127)]
    lead = ewp.detect_diagonal(pts, bull=True, after_trend=False)
    end = ewp.detect_diagonal(pts, bull=True, after_trend=True)
    assert lead.kind == "LEADING" and "豁免" in lead.detail and lead.overlap
    assert end.kind == "ENDING" and "嚴防劇烈反轉回楔形起點" in end.detail
    assert ewp.detect_diagonal([(0, 100), (6, 120), (10, 112), (16, 140), (20, 125), (25, 150)], True, True) is None


@pytest.mark.parametrize(
    "pts,code",
    [
        ([(0, 100), (5, 80), (8, 90), (14, 70)], "ZIGZAG"),
        ([(0, 100), (5, 80), (8, 99), (14, 79)], "FLAT_REGULAR"),
        ([(0, 100), (5, 80), (8, 105), (14, 70)], "FLAT_EXPANDED"),
        ([(0, 100), (5, 80), (8, 105), (14, 85)], "FLAT_RUNNING"),
    ],
)
def test_zigzag_and_three_flats(pts, code):
    assert ewp.classify_correction(pts, "4").code == code


@pytest.mark.parametrize(
    "pts,code",
    [
        ([(0, 100), (4, 80), (8, 96), (12, 84), (16, 92), (20, 88)], "TRI_SYM"),
        ([(0, 80), (4, 100), (8, 86), (12, 100), (16, 92), (20, 100)], "TRI_ASC"),
        ([(0, 100), (4, 80), (8, 94), (12, 80), (16, 88), (20, 80)], "TRI_DESC"),
        ([(0, 100), (4, 80), (8, 96), (12, 84), (16, 96), (20, 88)], "TRI_BARRIER"),
        ([(0, 100), (4, 96), (8, 104), (12, 90), (16, 110), (20, 84)], "TRI_EXPANDING"),
    ],
)
def test_five_triangles_with_thrust_target(pts, code):
    info = ewp.classify_correction(pts, "4")
    assert info.code == code
    width = abs(pts[1][1] - pts[0][1])
    up = pts[1][1] < pts[0][1]
    assert info.thrust_target == pytest.approx(pts[-1][1] + (width if up else -width))


def test_triangle_never_in_wave2():
    pts = [(0, 100), (4, 80), (8, 96), (12, 84), (16, 92), (20, 88)]
    assert ewp.classify_correction(pts, "4").code == "TRI_SYM"
    assert ewp.classify_correction(pts, "B").code == "TRI_SYM"
    assert ewp.classify_correction(pts, "2").code == "COMBO_SIDEWAYS"


def test_combinations_wxy_wxyxz():
    wxy = [(0, 100), (3, 90), (5, 95), (8, 85), (10, 92), (13, 82), (15, 87), (18, 76)]
    assert ewp.classify_correction(wxy, "4").code == "DOUBLE_ZIGZAG"
    wxyxz = wxy + [(20, 82), (23, 72), (25, 77), (28, 66)]
    assert ewp.classify_correction(wxyxz, "4").code == "TRIPLE_ZIGZAG"


# ---------------------------------------------------------------- 第二層：底部 A-B-C


def _bottom_df(b_px=132.0, end_px=136.0, end_bar=112):
    return _path([(0, 200), (30, 200), (90, 120), (100, 150), (106, b_px), (end_bar, end_px)])


def test_bottom_abc_unified_wording_and_c_targets():
    df = _bottom_df()
    res = wpl.build_bottom_abc(df)
    assert res is not None and res.mode == "BOTTOM_ABC_BOUNCE"
    floor, pa, pb = wpl._abc_pivots(res)
    leg = pa.price - floor.price
    assert res.invalidation_price == pytest.approx(floor.price)
    assert res.targets["C波_0.618x"] == pytest.approx(round(pb.price + 0.618 * leg, 1), abs=0.11)
    assert res.targets["C波_1.00x"] == pytest.approx(round(pb.price + leg, 1), abs=0.11)
    wpl.unify_bottom_abc(res, df)
    txt = "\n".join(res.stage_lines)
    assert res.stage_lines[0] == "現況：底部 A-B-C 反彈（B 波回測・觀察 C 波）"
    assert "前段修正已落底，現處 B 波回測消化期，只要守穩反彈結構失效線" in txt
    assert "結構仍屬反彈向上波段（觀察 C 波展開）" in txt
    assert "B 波（進行中）" in txt and "預期 C：0.618x" in txt
    assert any(ln.startswith("升格條件") and "乾淨五小浪" in ln for ln in res.flip_lines)
    assert any("反彈結構失效線" in ln for ln in res.flip_lines)


def test_bottom_abc_excludes_shallow_b_and_new_lows():
    assert wpl.build_bottom_abc(_bottom_df(b_px=141.0, end_px=144.0)) is None  # B 只回 30%＝強勢整理
    breaking = _path([(0, 200), (30, 200), (90, 120), (95, 126), (112, 110)])
    assert wpl.build_bottom_abc(breaking) is None  # 持續破底、無有效 A 波


def test_bottom_abc_bb_stall_warns_bc_retest():
    df = _path(
        [(0, 200), (30, 200), (90, 120), (100, 150), (106, 132), (110, 138), (113, 135)],
        vols=[(0, 2000), (101, 3000), (107, 900)],
    )
    res = wpl.build_bottom_abc(df)
    assert res is not None
    wpl.unify_bottom_abc(res, df)
    assert any("提防 b-c 再探底" in ln for ln in res.stage_lines)
    _, _, pb = wpl._abc_pivots(res)
    leg = res.all_leg_reports[0]
    assert leg.structure_note.startswith("B 波內部（同第 2 層口徑）：B 端點")
    assert f"B 端點 {pb.date_str} 低" in leg.structure_note and "（b-c）" in leg.structure_note
    assert "反彈觀察" in leg.structure_note and "b-b" not in leg.structure_note
    assert [lab for lab, _ in leg.sub_waves] == ["b-c"]
    assert leg.sub_waves[0][1].idx == pb.idx


def test_bottom_abc_fresh_b_low_micro_says_bb_not_started():
    df = _bottom_df(end_px=132.0, end_bar=106)
    res = wpl.build_bottom_abc(df)
    assert res is not None
    wpl.unify_bottom_abc(res, df)
    note = res.all_leg_reports[0].structure_note
    assert "反彈觀察未展開" in note and "（b-c）" in note and "b-b" not in note


def test_engine_bear_five_bottom_uses_same_unified_wording():
    piv = SimpleNamespace
    majors = [
        ("(0)起跌", piv(idx=0, date_str="01/01", price=200.0, kind="H")),
        ("(5)見底", piv(idx=50, date_str="03/01", price=100.0, kind="L")),
        ("A", piv(idx=60, date_str="03/10", price=130.0, kind="H")),
        ("B", piv(idx=66, date_str="03/16", price=114.0, kind="L")),
    ]
    res = SimpleNamespace(
        major_pivots=majors, stage_lines=["現況：底部反彈 A／B／預期C"], flip_lines=[],
        targets={"C波_0.618x": 132.5, "C波_1.00x": 144.0}, bottom_prior="",
    )
    df = _path([(0, 200), (50, 100), (60, 130), (66, 114), (70, 118)])
    wpl.unify_bottom_abc(res, df)
    assert res.stage_lines[0] == "現況：底部 A-B-C 反彈（B 波回測・觀察 C 波）"
    assert any("只要守穩反彈結構失效線 100" in ln for ln in res.stage_lines)


# ---------------------------------------------------------------- 第三層：11 大型態＋1.0x 目標


def _one(df, fn):
    pv, _ = cpt._pv(df)
    return fn(df, pv)


def test_w_bottom_and_triple_bottom_targets():
    w = _one(_path([(0, 130), (30, 100), (45, 115), (60, 100.5), (68, 110)]), lambda d, p: cpt._double_triple(d, p, True))
    assert w.code == "DOUBLE_BOTTOM" and not w.confirmed
    assert w.target == pytest.approx(w.neck + (w.neck - w.invalidation), abs=0.02)
    t = _one(
        _path([(0, 130), (25, 100), (35, 115), (45, 100.6), (55, 115), (65, 100.3), (72, 108)]),
        lambda d, p: cpt._double_triple(d, p, True),
    )
    assert t.code == "TRIPLE_BOTTOM"
    assert t.target == pytest.approx(t.neck + (t.neck - t.invalidation), abs=0.02)


def test_w_bottom_rejects_right_foot_breaking_left():
    p = _one(_path([(0, 130), (30, 100), (45, 115), (60, 97.5), (68, 106)]), lambda d, p: cpt._double_triple(d, p, True))
    assert p is not None and p.code == "BROKEN_BOTTOM" and p.confirmed is False
    assert "未確認" in " ".join(p.notes)
    assert p.defense[0] != pytest.approx(p.invalidation)


def test_hs_bottom_target():
    hs = _one(
        _path([(0, 130), (20, 105), (30, 118), (42, 95), (54, 118), (64, 106), (70, 112)]),
        lambda d, p: cpt._head_shoulders(d, p, True),
    )
    assert hs.code == "HS_BOTTOM"
    assert hs.target == pytest.approx(hs.neck + (hs.neck - hs.invalidation), rel=0.01)


def test_m_top_triple_top_hs_top_targets_and_need_high_zone():
    m = _one(_path([(0, 70), (30, 100), (45, 85), (60, 99.5), (68, 90)]), lambda d, p: cpt._double_triple(d, p, False))
    assert m.code == "DOUBLE_TOP" and m.side == "bear"
    assert m.target == pytest.approx(m.neck - (m.invalidation - m.neck), abs=0.02)
    t = _one(
        _path([(0, 70), (25, 100), (35, 85), (45, 99.4), (55, 85), (65, 99.7), (72, 90)]),
        lambda d, p: cpt._double_triple(d, p, False),
    )
    assert t.code == "TRIPLE_TOP"
    hs = _one(
        _path([(0, 70), (20, 95), (30, 82), (42, 105), (54, 82), (64, 94), (70, 88)]),
        lambda d, p: cpt._head_shoulders(d, p, False),
    )
    assert hs.code == "HS_TOP"
    assert hs.target == pytest.approx(hs.neck - (hs.invalidation - hs.neck), rel=0.01)
    low_zone = _path([(0, 160), (40, 100), (55, 112), (65, 100), (75, 112), (85, 104)])
    assert _one(low_zone, lambda d, p: cpt._double_triple(d, p, False)) is None


def test_rounding_bottom_target():
    x = np.arange(80)
    closes = 80 + 0.02 * (x - 40) ** 2
    pts = list(zip(range(40), [112.0] * 40)) + [(40 + i, float(c)) for i, c in enumerate(closes)]
    vols = [(0, 3000)] + [(40 + i, 3000 if i < 26 else (900 if i < 53 else 2200)) for i in range(0, 80, 1)]
    df = _path(pts, vols=vols)
    rb = cpt._rounding_bottom(df)
    assert rb is not None and rb.code == "ROUNDING_BOTTOM"
    assert rb.target == pytest.approx(rb.neck + (rb.neck - rb.invalidation), abs=0.02)


def test_cup_handle_target_and_handle_limit():
    df = _path(
        [(0, 90), (20, 100), (40, 80), (60, 99), (66, 93), (70, 96)],
        vols=[(0, 2000), (61, 800)],
    )
    ch = _one(df, cpt._cup_handle)
    assert ch is not None and ch.code == "CUP_HANDLE"
    assert ch.target == pytest.approx(ch.neck + (ch.neck - ch.invalidation), abs=0.02)


def test_symmetric_triangle_both_side_targets():
    df = _path([(0, 100), (20, 120), (32, 90), (44, 114), (56, 96), (66, 108), (71, 102)])
    tri = _one(df, cpt._converging)
    assert tri is not None and tri.code == "TRI_SYM" and tri.side == "both"
    width = tri.target - tri.neck
    assert width > 0 and tri.alt_target == pytest.approx(tri.defense[0] - width, abs=0.05)


def test_bull_flag_pole_target():
    df = _path([(0, 100), (40, 100), (48, 120), (58, 113), (60, 114)], vols=[(0, 3000), (49, 1000)])
    fl = cpt._flag(df)
    assert fl is not None and fl.code == "FLAG_BULL"
    assert fl.target == pytest.approx(fl.neck + 20.0, abs=1.0)


def test_falling_wedge_targets_start_high():
    df = _path([(0, 130), (20, 120), (30, 100), (40, 110), (50, 95), (58, 104), (66, 93), (70, 97)])
    wd = _one(df, cpt._converging)
    assert wd is not None and wd.code == "WEDGE_FALLING"
    assert wd.target == pytest.approx(max(p[1] for p in wd.points if p[1] > 100))


def test_pattern_result_stage_a_wording_and_reminders():
    df = _path([(0, 130), (30, 100), (45, 115), (60, 100.5), (68, 110)])
    cp = _one(df, lambda d, p: cpt._double_triple(d, p, True))
    res = wpl.pattern_result(df, cp)
    txt = "\n".join(res.stage_lines)
    assert f"潛在【W底（雙重底）】醞釀中（觀察頸線" in txt
    assert "右腳／柄部須量縮" in txt
    assert res.defense_level[1] == "右腳低點"
    assert res.targets["型態目標 1.0x"] == pytest.approx(cp.target, abs=0.06)


# ---------------------------------------------------------------- 第三階段：裸K主力意圖


def _plan(period=wp.PERIOD_TREND, trail=100.0):
    return wp.HoldingPlan(period=period, period_note="", trail_stop=trail, trail_name="x")


def test_distribution_upper_wick_vetoes_green():
    df = _path([(0, 90), (30, 100), (39, 104)], vols=[(0, 1000)])
    df.loc[39, ["open", "high", "low", "close", "volume"]] = [104.0, 112.0, 103.5, 105.0, 2000.0]
    res = SimpleNamespace(mode="IMPULSE_BULL", fib_levels={"前高": 110.0}, targets={}, invalidation_price=None,
                          defense_level=None, plan=_plan(), pattern=(wp.PatternTag("IMPULSE_W5", "x"), None))
    apply_intent(res, df)
    assert res.intent.veto_green
    assert res.plan.period == wp.PERIOD_WASH
    assert any("一票否決" in ln for ln in res.intent.lines)


def test_abandon_black_bar_top_priority_alert():
    df = _path([(0, 90), (30, 105), (39, 104)])
    df.loc[39, ["open", "high", "low", "close", "volume"]] = [104.0, 104.2, 97.0, 97.1, 2500.0]
    res = SimpleNamespace(mode="FALLBACK_FIB_BOX", fib_levels={"支撐": 100.0}, targets={}, invalidation_price=None,
                          defense_level=None, plan=_plan(wp.PERIOD_RANGE), pattern=(wp.PatternTag("FIB_BOX", "x"), None))
    apply_intent(res, df)
    assert res.intent.abandon.startswith("主力棄守")
    assert res.plan.alert.startswith("主力棄守")
    assert wp.badge_spec(res)[1].startswith("破線殺盤")


def test_low_absorb_and_lock_wash():
    df = _path([(0, 120), (30, 100), (39, 101)])
    df.loc[39, ["open", "high", "low", "close", "volume"]] = [100.5, 101.5, 97.0, 101.2, 1500.0]
    res = SimpleNamespace(mode="FALLBACK_FIB_BOX", fib_levels={"支撐": 99.0}, targets={}, invalidation_price=None,
                          defense_level=None, plan=None)
    it = read_intent(df, res)
    assert it.absorb_level == pytest.approx(99.0)
    df2 = _path([(0, 90), (30, 110), (39, 104)])
    df2.loc[39, ["open", "high", "low", "close", "volume"]] = [104.0, 104.6, 103.6, 104.1, 500.0]
    res2 = SimpleNamespace(mode="IMPULSE_BULL", fib_levels={}, targets={}, invalidation_price=None,
                           defense_level=None, plan=None)
    assert any(ln.startswith("籌碼鎖定洗盤") for ln in read_intent(df2, res2).lines)


def test_trend_green_requires_recent_true_breakout():
    df = _path([(0, 90), (39, 104)])
    res = SimpleNamespace(mode="IMPULSE_BULL", fib_levels={}, targets={}, invalidation_price=None,
                          defense_level=None, plan=_plan(), pattern=(wp.PatternTag("IMPULSE_W5", "x"), None))
    apply_intent(res, df)
    assert res.plan.period == wp.PERIOD_WASH and "真突破" in res.plan.period_note


# ---------------------------------------------------------------- 徽章


def test_3036_bear_impulse_red_badge():
    res = SimpleNamespace(mode="IMPULSE_BEAR", wave4_state=None, anchor_note="", stage_lines=[])
    base = wp._base_pattern(res)
    assert base.label == "空頭推動・第4浪反彈壓"
    res.plan = _plan(wp.PERIOD_RANGE, 155.0)
    res.pattern = (base, None)
    res.invalidation_price = 181.5
    title, sub, bg, fg = wp.badge_spec(res)
    assert title == "空頭反彈遇壓期" and (bg, fg) == wp.BADGE_ALERT and sub == "防守 155.0"


def test_badge_tiers_bottom_abc_amber_pattern_orange_head_red():
    res = SimpleNamespace(mode="BOTTOM_ABC_BOUNCE", wave4_state=None, anchor_note="", stage_lines=[],
                          invalidation_price=100.0)
    res.pattern = (wp._base_pattern(res), wp.PatternTag("BEAR_BOUNCE_RESISTANCE", "x"))
    res.plan = _plan(wp._period_for(*res.pattern))
    assert wp.badge_spec(res)[2:] == wp.BADGE_WASH
    watch = SimpleNamespace(mode="CHART_PATTERN", chart_pattern=SimpleNamespace(name="W底", confirmed=False, side="bull", code="DOUBLE_BOTTOM"),
                            wave4_state=None, anchor_note="", stage_lines=[], invalidation_price=90.0)
    watch.pattern = (wp._base_pattern(watch), None)
    watch.plan = _plan(wp._period_for(*watch.pattern))
    assert wp.badge_spec(watch)[0] == "型態醞釀觀察期" and wp.badge_spec(watch)[2:] == wp.BADGE_RANGE
    head = SimpleNamespace(mode="CHART_PATTERN", chart_pattern=SimpleNamespace(name="頭肩頂", confirmed=True, side="bear", code="HS_TOP"),
                           wave4_state=None, anchor_note="", stage_lines=[], invalidation_price=120.0)
    head.pattern = (wp._base_pattern(head), None)
    head.plan = _plan(wp._period_for(*head.pattern))
    assert wp.badge_spec(head)[0] == "頭部型態跌破警戒" and wp.badge_spec(head)[2:] == wp.BADGE_ALERT


# ---------------------------------------------------------------- 60分K 共用 ZigZag


def _bars60(prices):
    out = []
    day = 1
    for i, p in enumerate(prices):
        if i and i % 5 == 0:
            day += 1
        out.append({"t": f"202612{day:02d}{9 + i % 5:02d}00", "o": p, "h": p * 1.003, "l": p * 0.997, "c": p, "v": 100})
    return out


def test_shared_60m_zigzag_text_and_labels_identical():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from elliott_wave_engine import fmt_px
    from scenario_forecast_chart import _paint_inset_60m

    path = np.interp(np.arange(48), [0, 10, 18, 28, 36, 47], [100, 110, 103, 114, 106, 112])
    bars = _bars60(list(path))
    zz = zz60(bars)
    kind, line, used = recent_structure(bars, fmt_px, zz)
    assert len(used) == 4 and all(u in zz for u in used)
    for u in used:
        assert fmt_px(u["price"]) in line
    df = _path([(0, 100), (12, 112)])
    res = SimpleNamespace(mode="FALLBACK_FIB_BOX", major_pivots=[], targets={}, plan=None, wave4_state=None,
                          zz60=zz, zz60_used=used)
    fig, ax = plt.subplots()
    tuples = [(b["t"], b["o"], b["h"], b["l"], b["c"]) for b in bars]
    _paint_inset_60m(ax, df, res, None, tuples, len(df))
    texts = [t.get_text() for t in ax.texts]
    plt.close(fig)
    for u in used:
        assert any(fmt_px(u["price"]) in t for t in texts)


def test_missing_60m_says_data_gap_not_daily():
    from elliott_wave_engine import analyze_wave_structure

    df = _path([(0, 100), (40, 130), (60, 115), (80, 140), (100, 128), (119, 135)], vols=[(0, 2000)])
    res = analyze_wave_structure(df, "9999", "測試")
    assert any("60分K確認：資料暫缺" in ln for ln in res.stage_lines)
    assert res.stage_lines[0].startswith("結構路由：第")
    assert "【主力意圖判讀（裸K＋價量）】" in res.detailed_report_text
