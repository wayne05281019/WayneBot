# -*- coding: utf-8 -*-
"""ew-v7：結構波型分類、持股週期、上下雙向防守、重疊目標合併、出關派發警戒。"""
from types import SimpleNamespace

import numpy as np
import pandas as pd

import wave_plan_v7 as wp
from disposition_status import DispositionInfo
from elliott_wave_engine import analyze_main_force_and_naked_k


def _df(rows):
    d = pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"])
    d.insert(0, "date", pd.bdate_range("2026-09-01", periods=len(d)).strftime("%Y-%m-%d"))
    return d


def _res(mode="FALLBACK_FIB_BOX", fib=None, targets=None, inv=None, w4=None, anchor=""):
    return SimpleNamespace(
        mode=mode, fib_levels=dict(fib or {}), targets=dict(targets or {}), invalidation_price=inv,
        wave4_state=w4, anchor_note=anchor, stage_lines=[], flip_lines=[], main_force=None,
        pattern=None, plan=None,
    )


def _uptrend(n=40, last_vol=1000.0, last=None):
    rows = []
    for i in range(n):
        c = 100 + i * 1.5
        rows.append([c - 0.8, c + 0.6, c - 1.2, c, 3000.0])
    if last is not None:
        rows[-1] = last
    else:
        c = rows[-2][3] + 2.0
        rows[-1] = [c - 1.0, c + 0.5, c - 1.5, c, last_vol]
    return _df(rows)


def test_merge_close_targets_within_1p5pct():
    out = wp.merge_close_targets({"前高確認": 114.0, "W5_0.382×(0→3)": 114.8, "W5_0.618×(0→3)": 124.6})
    assert list(out.values()) == [114.0, 124.6]
    assert "重疊" in next(iter(out))


def test_ending_divergence_new_high_on_thin_volume():
    df = _uptrend(last_vol=1000.0)
    base, over = wp.classify_pattern(df, _res(mode="FALLBACK_VPA"))
    assert over is not None and over.code == "ENDING_DIVERGENCE"
    assert "動能鈍化" in over.note and "防末端反轉" in over.note
    assert over.trail_stop < float(df["close"].iloc[-1])


def test_ending_divergence_ignores_thin_volume_during_disposition():
    df = _uptrend(last_vol=1000.0)
    disp = DispositionInfo(is_disposition=True, match_interval_min=5, checked=True)
    _, over = wp.classify_pattern(df, _res(mode="FALLBACK_VPA"), disp)
    assert over is None or over.code != "ENDING_DIVERGENCE"


def _triangle(last=None):
    rows = []
    for i in range(30):
        rows.append([100.0, 101.0, 99.0, 100.0 + (0.3 if i % 2 else -0.3), 5000.0])
    for i in range(13):
        amp = 6.0 - i * 0.4
        c = 100.0 + (amp * 0.3 if i % 2 else -amp * 0.3)
        rows.append([100.0, 100.0 + amp, 100.0 - amp, c, 5000.0 - i * 300])
    if last is not None:
        rows[-1] = last
    return _df(rows)


def test_consolidation_triangle_lines_and_wait():
    _, over = wp.classify_pattern(_triangle(), _res(mode="FALLBACK_VPA"))
    assert over is not None and over.code == "CONSOLIDATION_TRIANGLE"
    assert over.upper_line[1][1] > over.lower_line[1][1]
    assert "盤中假突破不改判" in over.note


def test_consolidation_break_up_needs_volume_and_red_body():
    tri = wp.detect_consolidation(_triangle())
    up = tri.upper_line[1][1]
    hot = _triangle(last=[up - 1, up + 2, up - 1.5, up + 1.5, 9000.0])
    assert wp.detect_consolidation(hot).code == "CONSOLIDATION_BREAK_UP"
    thin = _triangle(last=[up - 1, up + 2, up - 1.5, up + 1.5, 1500.0])
    assert wp.detect_consolidation(thin) is None or wp.detect_consolidation(thin).code != "CONSOLIDATION_BREAK_UP"


def test_bear_bounce_resistance_near_box_level_without_volume():
    rows = [[100 - i * 0.5, 101 - i * 0.5, 99 - i * 0.5, 100 - i * 0.5, 4000.0] for i in range(30)]
    rows.append([86.0, 89.5, 85.5, 87.0, 2000.0])
    df = _df(rows)
    res = _res(fib={"強勢關卡 (0.618)": 88.5, "多空分界 (0.500)": 84.0}, inv=70.0)
    _, over = wp.classify_pattern(df, res)
    assert over is not None and over.code == "BEAR_BOUNCE_RESISTANCE"
    assert over.label == "反彈壓力測試（非新多頭起點）"
    assert "上方解套壓力" in over.note and "下方回測支撐" in over.note


def test_plan_trend_period_and_bidirectional_lines():
    df = _uptrend(last_vol=3500.0)
    c = float(df["close"].iloc[-1])
    w4 = SimpleNamespace(label="失敗C確認", state="STATE_B_TRUNCATED_C", note="")
    res = _res(mode="IMPULSE_BULL", fib={"4-b確認": c - 4, "W4回測 0.382": c - 10},
               targets={"前高確認": c + 3, "W5_0.618x": c + 15, "W5_1.00x": c + 30}, inv=c - 25, w4=w4)
    wp.apply_v7(res, df)
    plan = res.plan
    assert plan.period == wp.PERIOD_TREND
    assert plan.trail_stop == round(c - 4, 1)
    assert plan.up_lines[0].startswith(f"站上 {wp._px(c + 3)}") and "防守移至" in plan.up_lines[0]
    assert plan.up_lines[-1] == wp.ENTRY_NOTE
    assert "減碼防守" in plan.down_lines[0] and "停損" in plan.down_lines[-1]
    text = "\n".join(wp.plan_text_lines(res))
    assert "加碼" not in text and wp.ENTRY_NOTE in text


def test_heavy_black_breaking_prev_low_downgrades_trend():
    df = _uptrend()
    pc = float(df["close"].iloc[-2])
    pl = float(df["low"].iloc[-2])
    df.iloc[-1, 1:] = [pc + 1, pc + 1.2, pl - 4, pl - 3.5, 9000.0]
    w4 = SimpleNamespace(label="失敗C確認", state="STATE_B_TRUNCATED_C", note="")
    res = _res(mode="IMPULSE_BULL", fib={"4-b確認": pl - 10}, targets={"前高": pc + 10}, inv=pl - 30, w4=w4)
    wp.apply_v7(res, df)
    assert res.plan.alert.startswith("量價異常降級")
    assert res.plan.period == wp.PERIOD_WASH


def test_last_disposition_day_reminder():
    df = _uptrend(last_vol=3500.0)
    last = pd.to_datetime(df["date"].iloc[-1]).strftime("%Y%m%d")
    disp = DispositionInfo(is_disposition=True, match_interval_min=20, end_ymd=last, checked=True)
    res = _res(mode="FALLBACK_VPA", inv=50.0)
    wp.apply_v7(res, df, disp)
    assert any("處置今日最後一天" in t for t in res.plan.extra)


def test_post_release_surge_wick_warns_distribution():
    rows = [[100, 101, 99, 100, 800.0] for _ in range(25)]
    rows.append([101, 112, 100.5, 103, 6000.0])
    df = _df(rows)
    disp = DispositionInfo(post_disposition_days=1, checked=True)
    mf = analyze_main_force_and_naked_k(df, disp, support_levels={"前低": 95.0})
    assert mf.tag == "出關爆量長上影換手遇壓"
    assert "防解禁獲利盤派發" in mf.detail and "勿盲目追高" in mf.detail


def test_clip_caption_keeps_plan_section():
    from scenario_forecast_chart import _clip_caption

    body = ["【頭】", "【目前浪級與位階】"] + [f"• 腳 {i} " + "字" * 60 for i in range(20)]
    plan = ["【持股週期與上下雙向防守】", "· 持股週期：趨勢續抱期", "· 往上：站上 1", "· 往下：收破 2"]
    out = _clip_caption("\n".join(body + plan + ["滾動推論・非買訊"]), 400)
    assert len(out) <= 400
    assert out.endswith("滾動推論・非買訊")
    for ln in plan:
        assert ln in out


def _plan_res(period, trail=705.0, alert="", over=None, inv=575.0):
    plan = wp.HoldingPlan(period=period, period_note="", trail_stop=trail, trail_name="x", alert=alert)
    return SimpleNamespace(plan=plan, pattern=(wp.PatternTag("B", "b"), over), invalidation_price=inv)


def test_badge_colors_follow_period_and_alert():
    t = wp.badge_spec(_plan_res(wp.PERIOD_TREND))
    assert t == (wp.PERIOD_TREND, "防守 705.0", *wp.BADGE_TREND)
    w = wp.badge_spec(_plan_res(wp.PERIOD_WASH, trail=99.1))
    assert w == (wp.PERIOD_WASH, "防守 99.1", *wp.BADGE_WASH)
    r = wp.badge_spec(_plan_res(wp.PERIOD_RANGE, trail=2897.7))
    assert r[0] == wp.PERIOD_RANGE and r[1] == "防守 2897.7" and r[2:] == wp.BADGE_RANGE
    b = wp.badge_spec(_plan_res(wp.PERIOD_RANGE, trail=373.4, over=wp.PatternTag("BEAR_BOUNCE_RESISTANCE", "x")))
    assert b == ("空頭反彈遇壓期", "防守 373.4", *wp.BADGE_ALERT)
    assert wp.BADGE_RANGE != wp.BADGE_ALERT
    a = wp.badge_spec(_plan_res(wp.PERIOD_WASH, alert="量價異常降級：放量 2.0 倍長黑收破前日低 → 減碼／停損防守"))
    assert a[1] == "放量長黑降級・防守 705.0" and a[2:] == wp.BADGE_ALERT
    e = wp.badge_spec(_plan_res(wp.PERIOD_TREND, over=wp.PatternTag("ENDING_DIVERGENCE", "x")))
    assert e[1].startswith("動能鈍化") and e[2:] == wp.BADGE_ALERT
    for spec in (t, w, r, a, e, b):
        assert "加碼" not in "".join(spec[:2]) and "\n" not in spec[1]


def test_badge_painted_top_right_without_overlapping_texts(tmp_path):
    import matplotlib

    matplotlib.use("Agg")
    from elliott_wave_engine import analyze_wave_structure
    from scenario_forecast_chart import render_scenario_layout

    df = _uptrend(60, last_vol=3500.0)
    res = analyze_wave_structure(df, "T7", "測試")
    assert res.plan is not None
    import matplotlib.pyplot as plt

    captured = {}
    orig_close = plt.close

    def _grab(fig=None):
        captured["fig"] = fig
        return orig_close(fig)

    plt.close = _grab
    try:
        out = render_scenario_layout(df, res, stock_id="T7", stock_name="測試", out_path=str(tmp_path / "x.png"))
    finally:
        plt.close = orig_close
    assert out
    fig = captured["fig"]
    ax = fig.axes[0]
    # 直式：狀態膠囊在表頭右側，不進主圖壓 K 棒。
    assert not [t for t in ax.texts if t.get_text() == wp.badge_spec(res)[0]]
    badge = [t for t in fig.texts if getattr(t, "_wayne_badge", False)]
    assert len(badge) == 1 and badge[0].get_text() == wp.badge_spec(res)[0]
    assert badge[0].get_fontsize() >= 13
    x, y = badge[0].get_position()
    assert x > 0.6 and 0.85 < y < 0.95
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    canvas = FigureCanvasAgg(fig)
    canvas.draw()
    rend = canvas.get_renderer()
    bb = badge[0].get_bbox_patch().get_window_extent(rend)
    assert bb.y0 > ax.get_window_extent(rend).y1
    for t in list(fig.texts) + list(ax.texts):
        if t is badge[0] or not t.get_visible() or not t.get_text().strip():
            continue
        assert not t.get_window_extent(rend).overlaps(bb), t.get_text()


def test_fmt_px_keeps_official_tick():
    from elliott_wave_engine import _rp, fmt_px

    assert fmt_px(25.15) == "25.15" and fmt_px(44.25) == "44.25" and fmt_px(24.3) == "24.3"
    assert fmt_px(36.55) == "36.55" and fmt_px(325.0) == "325.0" and fmt_px(57.0) == "57.0"
    assert _rp(44.25) == 44.25 and _rp(323.24) == 323.2


def test_bear_structure_plan_has_no_stop_above_price():
    plan_res = SimpleNamespace(
        pattern=(wp.PatternTag("IMPULSE_BEAR", "空頭推動・第4浪反彈壓"), None),
        fib_levels={}, targets={"W5_1.00x": 115.0, "W5_0.618x": 135.6, "前低測試": 155.0},
        invalidation_price=181.5, mode="IMPULSE_BEAR",
    )
    df = _uptrend(40)
    df["close"] = 167.5
    plan = wp.build_plan(df, plan_res)
    assert not any("181.5 失效線 → 停損" in t for t in plan.down_lines)
    assert any("站回 181.5" in t for t in plan.up_lines)
    assert plan.down_lines[-1].endswith("停損")
