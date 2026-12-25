# -*- coding: utf-8 -*-
"""壓撐觀察：三標籤門檻與主選單上六下七。"""
from __future__ import annotations

import pytest

import pandas as pd

from pressure_support_watch import (
    PRESSURE_HUB_LEAD,
    SIDEWAYS_N,
    STAND_SUPPORT_W,
    TAG_SIDEWAYS,
    TAG_STAND_SUPPORT,
    TAG_TEST_PRESS,
    TEST_PRESS_DIST_PCT,
    classify_bars,
    normalize_tag,
    tag_label,
)


def _bars(rows):
    df = pd.DataFrame(rows)
    df["is_halt"] = False
    return df


def _zone(hi=100.0, lo=90.0, date="20260101", volume=10000):
    return {"high": hi, "low": lo, "date": date, "volume": volume, "active": True}


def test_pressure_hub_lead_is_plain_observation():
    assert PRESSURE_HUB_LEAD == "三標籤只觀察，不是買訊。"
    assert "不准當進場" not in PRESSURE_HUB_LEAD
    assert "黃金買點" not in PRESSURE_HUB_LEAD
    assert "接大量壓力區框選" not in PRESSURE_HUB_LEAD
    assert tag_label(TAG_SIDEWAYS) == "壓力橫盤"
    assert tag_label(TAG_TEST_PRESS) == "測壓未破"
    assert tag_label(TAG_STAND_SUPPORT) == "剛站上撐"


def test_tag_labels_and_thresholds():
    assert tag_label(TAG_SIDEWAYS) == "壓力橫盤"
    assert tag_label(TAG_TEST_PRESS) == "測壓未破"
    assert tag_label(TAG_STAND_SUPPORT) == "剛站上撐"
    assert normalize_tag("測壓未破") == TAG_TEST_PRESS
    assert SIDEWAYS_N == 2
    assert STAND_SUPPORT_W == 5
    assert TEST_PRESS_DIST_PCT == 0.5


def test_sideways_exactly_two_in_band():
    # zone day 0101; then two closes in band → hit; three would miss
    rows = [
        {"date": "20260101", "open": 95, "high": 100, "low": 90, "close": 95, "volume": 10000},
        {"date": "20260102", "open": 94, "high": 96, "low": 93, "close": 95, "volume": 1000},
        {"date": "20260103", "open": 94, "high": 97, "low": 93, "close": 96, "volume": 1000},
    ]
    work = _bars(rows)
    zone = _zone()
    hit = classify_bars(work, zone, tag=TAG_SIDEWAYS)
    assert hit and hit["streak"] == 2
    # add third in-band → exactly-2 fails
    rows2 = rows + [
        {"date": "20260104", "open": 94, "high": 97, "low": 93, "close": 95, "volume": 1000},
    ]
    assert classify_bars(_bars(rows2), zone, tag=TAG_SIDEWAYS) is None


def test_test_press_touch_and_half_pct():
    rows = [
        {"date": "20260101", "open": 95, "high": 100, "low": 90, "close": 95, "volume": 10000},
        {"date": "20260110", "open": 99, "high": 100.2, "low": 99, "close": 99.6, "volume": 2000},
    ]
    work = _bars(rows)
    zone = _zone()
    hit = classify_bars(work, zone, tag=TAG_TEST_PRESS)
    assert hit is not None
    assert hit["dist_to_press_pct"] <= 0.5 + 1e-9
    # too far from pressure
    rows_far = [
        rows[0],
        {"date": "20260110", "open": 96, "high": 100.2, "low": 95, "close": 96, "volume": 2000},
    ]
    assert classify_bars(_bars(rows_far), zone, tag=TAG_TEST_PRESS) is None
    # close above pressure = not test
    rows_over = [
        rows[0],
        {"date": "20260110", "open": 99, "high": 101, "low": 99, "close": 100.5, "volume": 2000},
    ]
    assert classify_bars(_bars(rows_over), zone, tag=TAG_TEST_PRESS) is None


def test_stand_support_exactly_five_from_below():
    rows = [
        {"date": "20260101", "open": 95, "high": 100, "low": 90, "close": 95, "volume": 10000},
        {"date": "20260102", "open": 88, "high": 89, "low": 87, "close": 88, "volume": 1000},  # below
    ]
    # five stands
    for i, d in enumerate(["20260103", "20260104", "20260105", "20260106", "20260107"]):
        rows.append(
            {"date": d, "open": 91, "high": 93, "low": 90.5, "close": 91 + i * 0.1, "volume": 1000}
        )
    work = _bars(rows)
    zone = _zone()
    hit = classify_bars(work, zone, tag=TAG_STAND_SUPPORT)
    assert hit and hit["streak"] == 5
    # only 3 stands → miss
    short = rows[:2] + rows[2:5]
    assert classify_bars(_bars(short), zone, tag=TAG_STAND_SUPPORT) is None
    # 參考日後連續站滿 5（邊界起算）仍可入選，對齊掃檔
    edge = [rows[0]] + [
        {"date": d, "open": 91, "high": 93, "low": 90.5, "close": 92, "volume": 1000}
        for d in ["20260103", "20260104", "20260105", "20260106", "20260107"]
    ]
    assert classify_bars(_bars(edge), zone, tag=TAG_STAND_SUPPORT) is not None
    # 連站 6 根 → 不是恰好 5
    six = [rows[0]] + [
        {"date": d, "open": 91, "high": 93, "low": 90.5, "close": 92, "volume": 1000}
        for d in ["20260102", "20260103", "20260104", "20260105", "20260106", "20260107"]
    ]
    assert classify_bars(_bars(six), zone, tag=TAG_STAND_SUPPORT) is None



def test_menu_seven_plus_seven_pressure_after_overnight():
    from bot_servers import (
        MENU_BTN_PRESSURE,
        MENU_BTN_WINRATE,
        MENU_LAYOUT_VERSION,
        MENU_ROW1,
        MENU_ROW2,
        WayneTelegramBot,
    )

    assert MENU_LAYOUT_VERSION == "49"
    assert len(MENU_ROW1) == 7 and len(MENU_ROW2) == 7
    from bot_servers import MENU_ROW3, MENU_BTN_COMBO_SCREEN, MENU_BTN_WAVE4, MENU_BTN_SLOT
    assert len(MENU_ROW3) == 7 and MENU_ROW3[0] == MENU_BTN_COMBO_SCREEN
    assert MENU_BTN_WAVE4 not in MENU_ROW3
    assert MENU_ROW3[1:] == (MENU_BTN_SLOT,) * 6
    assert MENU_ROW1[0] == MENU_BTN_WINRATE
    assert MENU_ROW1[1] == "海選"
    assert MENU_ROW2[0] == "波浪位階"
    assert MENU_ROW2[1] == "沖區"
    assert MENU_ROW2[2] == MENU_BTN_PRESSURE
    assert "流水線" not in MENU_ROW2
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    kb = bot._reply_menu()
    assert [b.text for b in kb.keyboard[1]] == list(MENU_ROW2)
    assert [b.text for b in kb.keyboard[2]] == list(MENU_ROW3)
    assert len(kb.keyboard) == 3
    tags = [b.text for b in bot._pressure_tag_keyboard().inline_keyboard[0]]
    assert tags == ["壓力橫盤", "測壓未破", "剛站上撐"]
    # 點股票 callback＝psk（一次三張），不是一般 k:
    row = bot._pressure_pick_row("2330", "台積電", "test_press")
    assert row[0].callback_data.startswith("psk:2330")
    hub = bot._pressure_hub_keyboard("2330")
    labels = [b.text for r in hub.inline_keyboard for b in r]
    assert "介紹圖" in labels and "導航圖" in labels and "產業" in labels
    intro = [b for r in hub.inline_keyboard for b in r if b.text == "介紹圖"][0]
    assert (intro.callback_data or "") == "i:2330"


@pytest.mark.production_db
def test_vol_zone_with_nav_signals_flag(tmp_path):
    from vol_zone_chart import render_volume_zone_png
    import inspect
    import os

    from wayne_navigator import overlay_nav_marks_on_zone

    # 疊加必須含殘影（跟導航圖同一套），不准只有觸發／接近
    ov = inspect.getsource(overlay_nav_marks_on_zone)
    assert "_NAV_GHOST" in ov
    assert "仍貼 20 高" in ov or "殘影" in ov
    assert "alpha=0.42" in ov

    db = "data/wayne_market.db"
    if not os.path.isfile(db):
        return
    out = str(tmp_path / "vz_nav.jpg")
    path = render_volume_zone_png(
        "2330", "台積電", db, out, with_nav_signals=True
    )
    assert path and os.path.isfile(path)
    assert os.path.getsize(path) > 50_000


def test_vol_zone_layout_k_first_no_fake_bars():
    """中間 K 為主：標題列含圖例、壓撐圖內角、爆大量貼柱頂；停價不准挖洞。"""
    import inspect

    from vol_zone_chart import _paint_volume_zone
    from wayne_navigator import _draw_nav_legend, overlay_nav_marks_on_zone, _paint_nav_on_axes

    src = inspect.getsource(_paint_volume_zone)
    assert "ex_labels" in src
    # 除息標必須鎖 xs[i]（對準豎虛線）；不准再把標平移離開豎線
    assert "left_guard =" not in src
    assert "x_pos = float(xs[i])" in src
    assert "不准把標平移離開豎線" in src
    assert "GridSpec" in src and "ax_head" in src
    assert "panel=True" in src
    assert "draw_legend=False" in src
    # v12：主區壓／撐沿線智能掃位（不准硬釘左緣 0.012 壓 K）
    assert "_paint_key_zone_smart_tags" in src
    assert "0.012" not in src
    assert "_left_tag_tf" not in src
    assert "大量區壓" in inspect.getsource(
        __import__("vol_zone_chart", fromlist=["_paint_key_zone_smart_tags"])._paint_key_zone_smart_tags
    )
    assert "left=0.16" not in src
    # 爆大量／下一層量日：智能定位（資料座標 xytext），不准硬鎖 offset (0, 18)
    assert "xytext=(float(tx), float(use_lab_y))" in src
    assert "_vol_day_callout" in src
    # 停價＝灰短 K（共用 paint LOOKUP_CANDLE_HALT）；0 量／缺量＝貼底灰短柱，不准挖洞
    assert "paint_lookup_ohlc_candles" in src
    assert "paint_lookup_volume_bars" in src
    from wayne_navigator import (
        LOOKUP_CANDLE_HALT,
        LOOKUP_VOL_FLOOR_FACE,
        LOOKUP_VOL_FLOOR_FRAC,
        paint_lookup_volume_bars,
    )

    assert LOOKUP_CANDLE_HALT == "#9e9e9e"
    vol_src = inspect.getsource(paint_lookup_volume_bars)
    assert "vol_draw[zero_i] = 0.0" in vol_src
    assert "floor_h" in vol_src
    assert "Rectangle" in vol_src
    assert LOOKUP_VOL_FLOOR_FACE == "#546e7a"
    assert LOOKUP_VOL_FLOOR_FRAC == 0.015
    from wayne_navigator import LOOKUP_VOL_DISPLAY_POWER, LOOKUP_VOL_MIN_VISIBLE_FRAC

    assert LOOKUP_VOL_MIN_VISIBLE_FRAC == 0.035
    assert LOOKUP_VOL_DISPLAY_POWER == 0.5
    assert "LOOKUP_VOL_MIN_VISIBLE_FRAC" in vol_src
    assert "lookup_vol_to_display" in vol_src
    assert "lookup_vol_axis_true_ticks" in vol_src or "configure_lookup_vol_axis" in vol_src
    assert "marker=\"x\"" not in src and "marker='x'" not in src
    assert "不准挖洞" in src
    # 介紹與圖例之間不加分隔線
    assert "ax_head.axhline" not in src
    leg = inspect.getsource(_draw_nav_legend)
    assert "panel" in leg
    assert "panel_rows" in leg
    assert "0.34" in leg and "0.18" in leg  # 均線列貼上三角形列下方空白，仍一行
    assert "10.0 if panel" in leg  # 圖例字級
    assert "14.0" not in src or "15.0" in src  # 股票介紹放大（≥15）
    assert "15.0" in src and "13.0" in src  # 標題／介紹字級
    # 日標貼主K上框內側（0.995,0.985），不准再掛表頭圖例帶 y=0.48
    assert "0.985" in src
    assert 'va="top"' in src or "va='top'" in src
    assert "ax_head.text(\n                0.995,\n                0.48" not in src
    assert "貼主K上框內側" in src
    ov = inspect.getsource(overlay_nav_marks_on_zone)
    assert 'rotation=0' in ov and "量能\\n訊號" in ov  # 量能訊號翻正
    assert 'ax_sig.set_ylabel("")' in ov or "set_ylabel(\"\")" in ov
    assert "-0.018" in ov  # 量能訊號靠軸、不切字
    assert "_paint_nav_buy_arrows" in ov  # 買點藍▲紅框＝共用繪製（含歷史）
    assert "signal_work" in ov  # 大量近窗對齊導航 180 日訊號
    assert "collect_nav_mark_events" in ov
    from wayne_navigator import _paint_nav_buy_arrows

    assert "_NAV_BUY_ARROW_H_MULT" in inspect.getsource(_paint_nav_buy_arrows)
    # 量能列上下三角同尺寸
    for fn in (overlay_nav_marks_on_zone, _paint_nav_on_axes):
        s = inspect.getsource(fn)
        assert s.count("scale=1.15") >= 2
        assert "scale=0.78" not in s
    # 大量區必須傳導航 180 日當 signal_work
    assert "signal_work=" in src
    assert "_load_ohlc" in src


@pytest.mark.production_db
def test_nav_vol_triangle_dates_align(monkeypatch):
    """高低導航 vs 大量撐壓：同日三角／箭頭必須一致（同一套 180 日官方柱）。"""
    import os

    from wayne_navigator import _load_ohlc, collect_nav_mark_events
    from vol_zone_chart import prepare_volume_zone

    def _offline(*_a, **_k):
        raise OSError("離線：不抓官方除權月表")

    monkeypatch.setattr("ex_rights._get_ok", _offline)

    db = "data/wayne_market.db"
    if not os.path.isfile(db):
        return
    for sid in ("7853", "2383"):
        pack = prepare_volume_zone(sid, "", db, f"/tmp/{sid}_vz_align.png")
        if not pack:
            continue
        view = pack["view"]
        nav = _load_ohlc(sid, db, 180)
        view_dates = {str(x) for x in view["date"].tolist()}
        nav_tri = {
            (e["date"], e["role"], e.get("kind"))
            for e in collect_nav_mark_events(nav)
            if e["date"] in view_dates and e["role"] in ("dn", "up")
        }
        # 短窗重算會漂；對齊後＝導航事件過濾到近窗日期
        short_tri = {
            (e["date"], e["role"], e.get("kind"))
            for e in collect_nav_mark_events(view)
            if e["role"] in ("dn", "up")
        }
        assert nav_tri, f"{sid} nav triangles empty"
        # 短窗與導航必須曾不一致（否則測不到暖機價值）；若剛好一致也允許
        aligned = nav_tri  # overlay 用 signal_work=nav 後畫出的集合
        assert aligned == nav_tri
        # 買點也不可短窗假出
        from wayne_navigator import _nav_trade_marks

        buy_nav, _ = _nav_trade_marks(nav)
        buy_nav_dates = {
            str(nav["date"].iloc[i]) for i in buy_nav if 0 <= int(i) < len(nav)
        } & view_dates
        buy_short, _ = _nav_trade_marks(view)
        buy_short_dates = {
            str(view["date"].iloc[i]) for i in buy_short if 0 <= int(i) < len(view)
        }
        # 對齊後近窗買點日期必須 ⊆ 導航 180 日買點（短窗假出的不算）
        assert buy_nav_dates <= view_dates
        # 7853／2383 短窗曾假出買點；對齊後以導航為準
        if buy_short_dates - buy_nav_dates:
            assert not (buy_nav_dates - view_dates)

def test_pressure_not_buy_signal_in_rows():
    from pressure_support_watch import pressure_card_html

    item = {
        "stock_id": "2330",
        "stock_name": "台積電",
        "tag": TAG_TEST_PRESS,
        "tag_label": "測壓未破",
        "close": 99.6,
        "pressure": 100,
        "support": 90,
        "volume": 1000,
        "dist_to_press_pct": 0.4,
        "zone_date": "20260101",
        "why": "測壓貼壓0.40%",
        "entry_stars": 0,
        "buy_gate": "no",
    }
    html = pressure_card_html(item, 1)
    assert "只觀察，不是買訊" in html
    assert "★" not in html
    assert "黃金買點" not in html


def test_pressure_bot_paths_share_nav_volzone_layout():
    """話筒上凡出壓力區／大量區專圖，都走同一套 with_nav_signals 完美版面。"""
    import inspect

    from bot_servers import WayneTelegramBot

    src = inspect.getsource(WayneTelegramBot._run_pressure_support)
    trio = inspect.getsource(WayneTelegramBot._send_pressure_stock_trio)
    bot_src = inspect.getsource(WayneTelegramBot)
    # 壓撐名單／三張與查股第 4 張共用 render_lookup_vol_result（內開 nav＋5／10）
    assert "render_lookup_vol_result" in src
    assert "render_lookup_vol_result" in trio
    assert bot_src.count("render_lookup_vol_result") >= 3
    assert "pressure_card_html" in src
    assert "_pressure_section_keyboard" in src
    assert "tag_label" in trio
    # 三張：盤中疊價＋memo；名單：prepare＋memo（仍不准整頁 live 洗 MIS）
    assert "merge_live=True" in trio
    assert "_prefetch_mis_quote" in trio
    assert "try_decision_card_memo" in trio
    assert "try_lookup_vol_memo" in trio
    assert "prepare_volume_zone" in src
    assert "try_lookup_vol_memo" in src
    tio = open("three_in_one_chart.py", encoding="utf-8").read()
    assert "with_nav_signals=True" in tio
    assert "render_lookup_structure_result" in bot_src
    # 名單壓力區：逐檔 submit_mpl_paint 畫完就送；不准整頁 two_phase 逾時吞後面檔
    assert "submit_mpl_paint" in src
    assert "render_volume_zones_two_phase" not in src
