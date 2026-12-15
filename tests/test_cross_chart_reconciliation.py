# -*- coding: utf-8 -*-
"""跨卡口徑不變量。不開正式庫、不重跑波浪圖。"""
from __future__ import annotations

import pytest

from biaoke_chart import channel_band_at
from cross_card_risk import build_cross_card_risk_state
from industry_brief import annualized_quarter_multiple
from industry_fine import resolve_unified_industry_identity, unified_industry_header
from lookup_capsule import format_close_stamp
from value_fund_panels import _turn_times
from vol_zone_chart import zone_dist_pct
from wayne_navigator import qty60_lots_from_series, session_price_label


@pytest.mark.production_db
def test_mock_1030_card_paints_spot_not_close(monkeypatch, tmp_path, production_db):
    """固定 10:30 盤中：滿 20 列高低卡大字是現價，軸文字不得剛好是收盤。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.axes

    from wayne_navigator import NavigatorEngine, render_decision_card_png
    import live_quote

    db = production_db
    real = live_quote.append_live_bar

    def _force(df, stock_id, market="", merge_live=True, live_quote=None):
        out = real(df, stock_id, market=market, merge_live=False, live_quote=None)
        out = out.copy()
        out.loc[out.index[-1], "is_live"] = True
        if "_live_time" not in out.columns:
            out["_live_time"] = ""
        out.loc[out.index[-1], "_live_time"] = "10:30"
        return out

    monkeypatch.setattr(live_quote, "append_live_bar", _force)
    from datetime import datetime
    from zoneinfo import ZoneInfo

    import decision_card_signals

    noon = datetime(2026, 12, 15, 10, 30, tzinfo=ZoneInfo("Asia/Taipei"))
    monkeypatch.setattr(decision_card_signals, "taipei_now", lambda *_a, **_k: noon)
    card = NavigatorEngine(db).get_decision_card("2330", lookback=20, merge_live=True)
    assert not card.get("error")
    assert card.get("is_live") is True
    bag: list[str] = []
    orig = matplotlib.axes.Axes.text

    def wrap(self, *args, **kwargs):
        s = str(args[2]) if len(args) >= 3 else str(kwargs.get("s") or "")
        bag.append(s)
        return orig(self, *args, **kwargs)

    monkeypatch.setattr(matplotlib.axes.Axes, "text", wrap)
    path = tmp_path / "card.png"
    render_decision_card_png(card, str(path))
    assert "現價" in bag
    assert "已收盤" not in bag


def test_live_stamp_and_spot_label():
    stamp = format_close_stamp("2026-12-15 10:30", is_live=True)
    assert "10:30" in stamp
    assert "13:30收盤" not in stamp
    assert session_price_label({"is_live": True}) == "現價"
    em = format_close_stamp("2026-12-15", emerging=True)
    assert "15:00收盤" in em


def test_qty60_not_divided_by_thousand():
    assert qty60_lots_from_series([1000, 2000]) == 1500


def test_zone_sign_and_channel_and_turn():
    assert zone_dist_pct(100, 120) > 0
    assert zone_dist_pct(100, 80) < 0
    lo, hi = channel_band_at("desc", 100, 10)
    assert hi == 100 and lo == 90
    assert _turn_times(10, 10, season=1, annualize=True, single_quarter=True) == 4.0
    assert _turn_times(10, 10, season=3, annualize=True, single_quarter=True) == 4.0


def test_annualized_multiple_is_not_raw_quarter():
    raw = 100.0 / 1.0
    ann = annualized_quarter_multiple(100.0, 1.0, 1)
    assert ann == 25.0
    assert ann * 4 == raw


def test_theme_header_has_no_other_and_keeps_star():
    ident = resolve_unified_industry_identity("", "3081", quote_source="daily_quotes")
    head = unified_industry_header(ident)
    assert "其他" not in head
    assert "上市" in head


def test_risk_hot_blocks_wait_buy_copy():
    state = build_cross_card_risk_state(
        {"change_pct": 6.2, "sell_action": "減碼"},
    )
    assert state["hot"]
    assert "gap_cut" in state["alerts"]
    cool = build_cross_card_risk_state({"stance_kind": "avoid"})
    assert cool["hot"]
    quiet = build_cross_card_risk_state({"change_pct": 1.0, "sell_action": ""})
    assert not quiet["hot"]
    cached = build_cross_card_risk_state({}, scenario_audit={"level": "L2 破原防守警戒"})
    assert "scenario_l2" in cached["alerts"]
