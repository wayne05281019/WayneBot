# -*- coding: utf-8 -*-
"""直式圖數據契約：賺賠比、漲跌基準、破防、小波、日期刻度、處置公告。"""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from decision_card_signals import session_reference_price
from scenario_view_model import build_scenario_view, painted_rr, passed_major_three, shown_rr


def test_shown_rr_uses_painted_target_and_defense():
    assert shown_rr(300, 526.5, 260) == 5.66
    assert shown_rr(803, 860, 600) == 0.28
    assert shown_rr(212, 257, 152) == 0.75 or shown_rr(212, 257.0, 152.0) == pytest.approx(0.75, abs=0.01)
    assert shown_rr(2020, 2194.6, 1960) == pytest.approx(2.91, abs=0.01)
    assert shown_rr(2020, 2465, 1960) != shown_rr(2020, 2194.6, 1960)
    # 圖上防守印到一位小數；卡片必須用印出來的 170.3，不准用沒畫出的 170.28。
    assert painted_rr(172, 191.94, 170.28) == shown_rr(172.0, 191.9, 170.3) == 11.71


def test_emerging_change_follows_printed_prev_avg_not_older_close():
    prev = session_reference_price(30.10, open_px=30.20, bar_prev=30.83, stored_pct=-0.33, emerging=True)
    assert prev == 30.20
    pts = 30.10 - prev
    pct = pts / prev * 100.0
    assert pts == pytest.approx(-0.10, abs=0.001)
    assert pct == pytest.approx(-0.33, abs=0.02)


def test_listed_change_uses_official_pct_when_stored_bar_skips_a_day():
    prev = session_reference_price(803, open_px=729, bar_prev=680, stored_pct=10.0, emerging=False)
    assert prev == pytest.approx(730, abs=0.05)
    pct = (803 - prev) / prev * 100.0
    assert pct == pytest.approx(10.0, abs=0.05)
    assert abs(pct) <= 10.05
    nanya = session_reference_price(300, open_px=277, bar_prev=314.5, stored_pct=7.72, emerging=False)
    assert (300 - nanya) / nanya * 100.0 == pytest.approx(7.72, abs=0.05)


def test_break_badge_needs_close_under_the_same_defense():
    from chart_audit import painted_badge

    piv = SimpleNamespace(price=1960.0, kind="L", idx=10, date_str="20261216")
    res = SimpleNamespace(
        mode="IMPULSE_BULL",
        title_badge="",
        face={
            "audit": {"price": 2020.0, "change_pct": 1.0},
            "badge_override": ("破原防守警戒", "破 1960.0", "#7F1D1D", "#FECACA"),
        },
        plan=SimpleNamespace(trail_stop=1960.0),
        invalidation_price=1800.0,
        fib_levels={},
        major_pivots=[("B", piv)],
        main_force=None,
        wave4_state=None,
    )
    badge = painted_badge(res)
    assert not badge or "破原防守" not in badge[0]


def test_cleared_major_three_drops_stale_wave4_copy():
    top = SimpleNamespace(price=739.0, kind="H", idx=8, date_str="20261101")
    res = SimpleNamespace(
        mode="IMPULSE_BULL",
        title_badge="多頭",
        extended=False,
        trailing_stop=0,
        invalidation_price=575.0,
        plan=SimpleNamespace(trail_stop=600.0),
        targets={"W5_1.000x": 860.0},
        major_pivots=[("(3)", top)],
        active_sub_pivots=[("4", SimpleNamespace(price=515.0, kind="H"))],
        active=SimpleNamespace(sub_waves=[("4", SimpleNamespace(price=515.0, kind="H", idx=4))]),
        face={"audit": {"script_probs": (40, 30, 30)}},
        disposition=None,
        chart_pattern=None,
        dual_scenario=None,
    )
    assert passed_major_three(res, 803.0)
    vm = build_scenario_view(
        res, db_path="", stock_id="7717",
        prev_close=730, last_bar={"open": 729, "high": 803, "low": 682, "close": 803, "volume": 1},
    )
    assert "第4小波" not in vm.subwave_progress
    assert vm.sub4_lo == 0 and vm.sub4_hi == 0
    assert vm.rr_ratio == shown_rr(803, 860, vm.defense or 600)


def test_volume_zone_card_does_not_borrow_wave_words():
    res = SimpleNamespace(
        mode="FALLBACK_VPA",
        title_badge="爆量",
        extended=False,
        trailing_stop=0,
        invalidation_price=28.0,
        plan=SimpleNamespace(trail_stop=29.4),
        targets={},
        major_pivots=[],
        active_sub_pivots=[("4", SimpleNamespace(price=30.0, kind="H"))],
        face={"audit": {"script_probs": (34, 33, 33)}},
        main_force=SimpleNamespace(tag="控盤整理", detail="", bias=""),
        disposition=None,
        chart_pattern=None,
        dual_scenario=None,
        stage_lines=["W-X-Y"],
    )
    vm = build_scenario_view(
        res, db_path="", stock_id="1260",
        prev_close=30.2, last_bar={"open": 30.2, "high": 30.75, "low": 30.0, "close": 30.1, "volume": 12},
    )
    blob = f"{vm.intent_tag} {vm.fib_basis} {vm.subwave_progress}"
    assert "第4浪" not in blob
    assert "第1浪" not in blob
    assert "爆量" in vm.structure_zh or "區間" in vm.fib_basis


def test_date_ticks_keep_november_when_thinning():
    from scenario_forecast_chart import _spaced_ticks

    days = []
    cursor = date(2026, 9, 29)
    while cursor <= date(2026, 12, 16):
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    labels = [f"{d.month:02d}/{d.day:02d}" for d in days]
    picked = _spaced_ticks(list(range(len(days))), len(days), 5, labels)
    months = {days[i].month for i in picked}
    ordered = [days[i] for i in picked]
    assert picked[0] == 0 and picked[-1] == len(days) - 1
    assert 11 in months
    assert ordered[-1].month == 12
    assert ordered[-2].month in (11, 12)


def test_disposition_window_is_not_a_future_axis_date():
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib.figure import Figure

    from chart_audit import assert_no_future_dates

    fig = Figure()
    ax = fig.add_subplot(111)
    ax.set_xticks([0])
    ax.set_xticklabels(["12/16"])
    fig.text(0.1, 0.9, "[2分盤處置 12/16~12/22]")
    assert assert_no_future_dates(fig, "20261209") == []
    ax.set_xticklabels(["12/26"])
    assert any("12/26" in item for item in assert_no_future_dates(fig, "20261216"))


def test_listed_limit_uses_official_pct_and_ignores_a_resume_gap():
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib.figure import Figure

    from chart_audit import assert_header_move

    fig = Figure()
    fig.text(0.1, 0.9, "▲ 12.00 (+70.00%)")
    fig._wayne_limit_pct = 0.10
    fig._wayne_bar_count = 50
    assert assert_header_move(fig) == []
    fig._wayne_official_pct = 10.0
    bad = assert_header_move(fig)
    assert any("不等於官方" in item for item in bad)
    assert any("超出板別" in item for item in bad)
    fig.texts[0].set_text("▲ 73.00 (+10.00%)")
    assert assert_header_move(fig) == []
