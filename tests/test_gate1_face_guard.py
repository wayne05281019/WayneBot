# -*- coding: utf-8 -*-
"""Gate 1 出圖前防破圖：刻度出框、主圖與右卡交疊、圓圈字色、溫度表 12/3。"""
import os

import pytest

# 固定日期、量與圖上標籤都依賴原快照，不可代入滾動更新的 Release 庫。
DB = "/tmp/cidb/wayne_market.db"


def _tick_outside(fig, pad=2):
    fig.canvas.draw()
    w = float(fig.bbox.width)
    h = float(fig.bbox.height)
    bad = []
    for ax in fig.axes:
        if not ax.axison:
            continue
        for t in list(ax.get_xticklabels()) + list(ax.get_yticklabels()):
            if not t.get_visible() or not str(t.get_text() or "").strip():
                continue
            bb = t.get_window_extent()
            if bb.width <= 0:
                continue
            if bb.x0 < -pad or bb.y0 < -pad or bb.x1 > w + pad or bb.y1 > h + pad:
                bad.append(str(t.get_text()))
    return bad


def _axes_overlap(a, b, slack=0.004):
    pa, pb = a.get_position(), b.get_position()
    return not (
        pa.x1 <= pb.x0 + slack
        or pb.x1 <= pa.x0 + slack
        or pa.y1 <= pb.y0 + slack
        or pb.y1 <= pa.y0 + slack
    )


def _hold_close(box):
    def _keep(fig=None, *args, **kwargs):
        if fig is not None:
            box.append(fig)
        return None

    return _keep


def _hex(color) -> str:
    if isinstance(color, str):
        return color.upper()
    try:
        r, g, b = color[:3]
        return "#{:02X}{:02X}{:02X}".format(int(r * 255), int(g * 255), int(b * 255))
    except Exception:
        return str(color).upper()


@pytest.mark.production_db
@pytest.mark.skipif(not os.path.exists(DB), reason="no quote db")
def test_volume_zone_card_does_not_cover_main_and_ticks_fit(tmp_path, monkeypatch):
    import wayne_navigator as wn

    held = []
    monkeypatch.setattr(wn, "_close_lookup_figure", _hold_close(held))
    from vol_zone_chart import render_lookup_vol_result

    out = str(tmp_path / "vol.png")
    path, _cap = render_lookup_vol_result("7717", "萊德光電-KY", DB, out)
    assert path and held
    fig = held[-1]
    main = max(
        (a for a in fig.axes if a.axison and a.get_gid() != "vol:side"),
        key=lambda a: a.get_position().width * a.get_position().height,
    )
    side = next(a for a in fig.axes if a.get_gid() == "vol:side")
    assert main.get_position().x0 >= 0.068 - 1e-6
    assert not _axes_overlap(main, side)
    assert side.get_position().x0 + 0.002 >= main.get_position().x1
    assert _tick_outside(fig) == []
    colors = [
        _hex(t.get_color())
        for t in fig.texts
        if str(t.get_gid() or "") == "lookup:ticker"
    ]
    assert colors
    assert all(c == "#E2E8F0" for c in colors)
    digits = [
        _hex(t.get_color())
        for ax in fig.axes
        for t in ax.texts
        if str(t.get_gid() or "") == "lookup:digit"
    ]
    assert digits
    assert all(c == "#0F172A" for c in digits)


@pytest.mark.production_db
@pytest.mark.skipif(not os.path.exists(DB), reason="no quote db")
def test_wash_three_columns_do_not_overlap(tmp_path, monkeypatch):
    import biaoke_chart as bc

    held = []
    monkeypatch.setattr(bc.plt, "close", _hold_close(held))
    out = str(tmp_path / "wash.png")
    saved = bc.build_biaoke_structure_chart(DB, "7717", out, name="萊德光電-KY")
    assert saved and held
    fig = held[-1]
    side = next(a for a in fig.axes if a.get_gid() == "wash:side")
    priced = [a for a in fig.axes if a.axison and a.get_position().height > 0.15]
    assert priced
    for ax in priced:
        assert not _axes_overlap(ax, side)
    main = min(priced, key=lambda a: a.get_position().x0)
    assert main.get_position().x0 >= 0.068 - 1e-6
    zoom = max(priced, key=lambda a: a.get_position().width)
    assert zoom.get_position().width > main.get_position().width
    blob = " ".join(str(t.get_text()) for ax in fig.axes for t in ax.texts)
    assert "近12日特寫區" in blob
    assert "4,340" in blob
    leaders = [
        ln for ax in fig.axes for ln in ax.lines if str(ln.get_gid() or "").startswith("lookup:leader:")
    ]
    assert len(leaders) >= 5
    assert _tick_outside(fig) == []


@pytest.mark.production_db
@pytest.mark.skipif(not os.path.exists(DB), reason="no quote db")
def test_temperature_header_clear_and_divergence_is_text(tmp_path, monkeypatch):
    import wayne_navigator as wn

    held = []
    monkeypatch.setattr(wn, "_close_lookup_figure", _hold_close(held))
    out = str(tmp_path / "temp.png")
    wn.generate_card_image("7717", DB, out)
    assert held
    fig = held[-1]
    fig.canvas.draw()
    texts = [t for t in fig.axes[0].texts if t.get_visible()]
    name = next(t for t in texts if "萊德" in str(t.get_text()))
    sub = next(t for t in texts if "溫度表" in str(t.get_text()))
    assert not name.get_window_extent().overlaps(sub.get_window_extent())
    joined = " ".join(str(t.get_text()) for t in texts)
    assert any("⚠" in str(t.get_text()) and "背離" in str(t.get_text()) for t in texts)
    assert not any(str(t.get_text()).strip() in ("背離", "價溫背離") for t in texts)
    assert "已收盤" not in joined


def test_header_spec_is_one_object():
    from lookup_capsule import LANDSCAPE_HEADER, PORTRAIT_HEADER

    assert PORTRAIT_HEADER["height_px"] == 135
    assert PORTRAIT_HEADER["name_pt"] == PORTRAIT_HEADER["price_pt"] == 32
    assert PORTRAIT_HEADER["badge_pt"] == 15
    assert PORTRAIT_HEADER["sub_pt"] == PORTRAIT_HEADER["chg_pt"] == 14
    assert LANDSCAPE_HEADER["height_px"] == 86
    assert LANDSCAPE_HEADER["name_pt"] == LANDSCAPE_HEADER["price_pt"] == 25


@pytest.mark.production_db
@pytest.mark.skipif(not os.path.exists(DB), reason="no quote db")
def test_reconcile_reports_daily_and_missing_minutes():
    from quote_reconcile import reconcile_day

    rep = reconcile_day(DB, "7717", "20261211")
    daily = rep["daily"]
    assert daily["high"] == 717
    assert daily["low"] == 654
    assert daily["close"] == 682
    assert daily["volume"] == 2014
    assert rep["missing"]
    assert "minute_bars:5" in rep["missing"]
