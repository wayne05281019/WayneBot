# -*- coding: utf-8 -*-
"""台股大盤只畫飆大講過的位。不印他沒編號的浪，不把剩餘點數換成價。"""
from __future__ import annotations

import inspect
import os

import pandas as pd
from PIL import Image


def test_date_steps_match_his_october_26():
    from market_biaoke_wave import weekday_steps

    assert weekday_steps("20261016", "20261026") == 6
    assert weekday_steps("20261026", "20261016") is None


def test_caption_uses_only_labels_he_said():
    from market_biaoke_wave import market_wave_caption_lines

    lines = "\n".join(market_wave_caption_lines("20261016"))
    assert "2026/10/16" in lines
    assert "C-4" in lines
    assert "C-5" in lines
    assert "C-3-3" in lines
    assert "10/26" in lines
    assert "99% 會看到" in lines
    assert "45546 必破" in lines
    assert "第一組" in lines
    assert "2～3 組" in lines
    assert "不往上拐" in lines
    assert "40000 以下" in lines
    assert "1-2-3-4-5" not in lines
    assert "56000 已收回" in lines
    assert "約 4000 點不換價" in lines
    assert "31117" not in lines
    assert "35000" not in lines
    assert "47451" not in lines
    assert "46429" not in lines
    assert "46816" not in lines


def test_overlay_source_does_not_invent_impulse_or_point_drop():
    import market_biaoke_wave as mod

    src = inspect.getsource(mod.paint_biaoke_market_marks)
    path_src = inspect.getsource(mod._biaoke_dc_proj_path)
    assert "1-2-3-4-5" not in src
    assert "56000" not in src
    assert "4000點" not in src
    assert "約4000" not in src
    assert "56000" not in path_src
    assert "48240" in inspect.getsource(mod)
    assert "39000" in inspect.getsource(mod)
    assert "45000" in inspect.getsource(mod)
    assert mod.NOT_FLOOR == 45000.0
    assert mod.BREAK_SAID == 45546.0
    assert "99%會看到" in src
    assert "99%必破" in src
    assert "以下撿鑽石" in src
    # DC 臉：虛線未走、粉 pin、紅價標；路徑函式只吐他點過的價
    assert "_biaoke_dc_proj_path" in src
    assert "_draw_map_pin" in src
    assert '"第一組"' in src
    assert "還有2～3組" in src
    assert "DESCENDING_RAIL_ANCHORS" in inspect.getsource(mod)
    assert mod.DESCENDING_RAIL_ANCHORS == ()
    assert "不往上拐" in inspect.getsource(mod)
    assert "不准壓到縮圖 K" in inspect.getsource(mod) or "不准壓" in inspect.getsource(mod)
    assert "axhspan" not in src  # 灰帶改 fill_between 右側，不准整幅蓋 K
    # 右側欄去重：level 文案不准再夾紅價已印的數字
    level_blob = src[src.index("level_rows") : src.index("y_span")]
    assert "45000" not in level_blob
    assert "47500" not in level_blob
    assert "39000" not in level_blob
    assert "48240" not in level_blob
    assert "45546" not in level_blob
    assert "31117" not in src
    assert "35000" not in src
    assert "47451" not in src
    assert "46429" not in src
    assert "46816" not in src
    # 40000 只在水平標，不進未走折線
    assert "40000" not in path_src
    assert "46844" not in src
    assert "46822" not in src
    assert "46170" not in src
    assert "台指期48240" not in src
    assert "99%會看到" in src
    assert "_dodge_note_ys" in src
    assert "note_right" in src
    assert "path_x_hi" in src
    assert "_chart_caption_lines" in src
    assert "不另畫" in src
    # 精簡圖上氣泡：完整六行不直接畫進 ax.text
    assert "market_wave_caption_lines(last_ymd)" not in src
    pts = mod._biaoke_dc_proj_path(10.0, 47111.26, 6)
    ys = {round(p[1], 2) for p in pts}
    assert 47111.26 in ys
    assert float(mod.NOT_FLOOR) in ys
    assert float(mod.ZONE_LO) in ys
    assert 56000.0 not in ys
    assert 40000.0 not in ys
    assert 35000.0 not in ys
    assert 31117.0 not in ys
    # 折點 x 都在最後一根右側；C-4 沒有反彈價，不准往上拐
    assert all(p[0] > 10.0 for p in pts)
    assert all(p[1] <= 47111.26 + 1e-6 for p in pts)
    down = mod._biaoke_dc_proj_path(10.0, 46822.08, 5)
    assert all(p[1] <= 46822.08 + 1e-6 for p in down)
    assert float(mod.NOT_FLOOR) in {round(p[1], 2) for p in down}


def test_break_track_uses_sep16_low_not_a_second_line():
    from market_biaoke_wave import BREAK_SAID, break_track_y

    df = pd.DataFrame(
        [
            {"date": "20260916", "low": 45546.56},
            {"date": "20261016", "low": 46995.03},
        ]
    )
    y = break_track_y(df)
    assert abs(y - 45546.56) < 1e-6
    assert abs(y - BREAK_SAID) < 1.0
    # 差超過 1 點才留他寫的整數，不把兩條都畫上
    far = pd.DataFrame([{"date": "20260916", "low": 46000.0}])
    assert break_track_y(far) == BREAK_SAID
    assert break_track_y(pd.DataFrame([{"date": "20261016", "low": 46995.0}])) == BREAK_SAID


def test_dodge_note_ys_keeps_gap():
    from market_biaoke_wave import _dodge_note_ys

    rows = [(48240.0, "a"), (47500.0, "b"), (45000.0, "c"), (39000.0, "d")]
    out = _dodge_note_ys(rows, min_gap=800.0)
    ys = [yy for _, yy, _ in out]
    assert ys == sorted(ys, reverse=True)
    for i in range(len(ys) - 1):
        assert ys[i] - ys[i + 1] >= 800.0 - 1e-6


def test_market_chart_calls_overlay_and_keeps_us_refresh():
    import bot_servers
    import index_kline_chart as ik

    # 淺底日K仍可畫（備援／舊函式）；大盤專頁改送暗底教具
    assert "paint_biaoke_market_marks" in inspect.getsource(ik.render_index_kline_png)
    page = inspect.getsource(bot_servers.WayneTelegramBot._send_market_page)
    assert "refresh_us_for_market_page" in page
    assert "_send_market_wave_charts" not in page
    wave = inspect.getsource(bot_servers.WayneTelegramBot._send_market_wave_charts)
    assert "paint_open_day_hypothesis" in wave
    assert "far_path" in wave
    wave_cmd = inspect.getsource(bot_servers.WayneTelegramBot.wave_status_cmd)
    assert "format_wave_status_html" in wave_cmd
    assert "_wave_locks" in wave_cmd
    assert "上一組波浪位階還在出圖" in wave_cmd


def test_render_puts_zone_right_of_candles(tmp_path):
    from index_kline_chart import render_index_kline_png

    rows = []
    px = 45000.0
    for i, day in enumerate(range(1, 21)):
        ymd = f"202610{day:02d}"
        if day >= 18:
            break
        op = px
        cl = px + (80 if i % 2 == 0 else -120)
        rows.append(
            {
                "date": ymd,
                "open": op,
                "high": max(op, cl) + 40,
                "low": min(op, cl) - 40,
                "close": cl,
                "volume": 1_000_000 + i,
            }
        )
        px = cl
    rows[-1]["date"] = "20261016"
    rows[-1]["high"] = 47520.6
    rows[-1]["low"] = 46995.03
    rows[-1]["close"] = 47111.26
    df = pd.DataFrame(rows)
    df["dt"] = pd.to_datetime(df["date"], format="%Y%m%d")
    out = str(tmp_path / "mkt.png")
    path = render_index_kline_png(df, out, title="加權指數")
    assert path and os.path.isfile(path)
    with Image.open(path) as img:
        rgb = img.convert("RGB")
        w, h = rgb.size
        # 右側演化區應比左側K棒更偏紫，且左上角報價底仍是淺色。
        def mean(box):
            crop = rgb.crop(box)
            pix = list(crop.getdata())
            n = max(len(pix), 1)
            return tuple(sum(p[i] for p in pix) / n for i in range(3))

        right = mean((int(w * 0.72), int(h * 0.48), int(w * 0.90), int(h * 0.62)))
        assert right[2] > right[1] + 8
        corner = rgb.getpixel((8, 8))
        assert corner[0] > 200 and corner[1] > 200 and corner[2] > 200


def test_index_view_starts_may_not_january():
    """五月短窗：1～4 月不進畫面，右側演化區才夠寬。"""
    import index_kline_chart as ik

    assert ik._VIEW_START_YMD == "20260501"
    rows = []
    px = 22000.0
    for ymd in (
        "20260115",
        "20260315",
        "20260415",
        "20260505",
        "20260605",
        "20260705",
        "20260805",
        "20260905",
        "20261001",
        "20261016",
    ):
        rows.append(
            {
                "date": ymd,
                "open": px,
                "high": px + 100,
                "low": px - 100,
                "close": px + 20,
                "volume": 1_000_000,
            }
        )
        px += 500
    rows[-1]["close"] = 47111.26
    df = pd.DataFrame(rows)
    df["dt"] = pd.to_datetime(df["date"], format="%Y%m%d")
    # 走裁窗邏輯（不真正存圖也能驗 work 起點）
    full = df.copy()
    ymd = full["date"].astype(str).str[:8]
    view = full.loc[ymd >= ik._VIEW_START_YMD]
    assert str(view["date"].iloc[0])[:8] >= "20260501"
    assert "20260115" not in set(view["date"].astype(str))
    assert "20260415" not in set(view["date"].astype(str))


def test_july_dip_window_is_the_session_not_the_close_low():
    """7/29 11:15 說今天第一次抄。39384 是收完才有的低，不當成他當時報的價。"""
    from market_biaoke_wave import read_dip_session

    speech = (
        "要抄底至少要分三次，今天第一次，等開始強彈第一天B-a-1第二次，"
        "B-a-2 轉B-a-3第三次，這是我的規劃。這是純技術分析抄底，不能重壓，"
        "我在此區間最多壓剩下資金的1/3。"
    )
    assert "39384" not in speech
    # 11:13 圖上頭列收與當時已走出的低，不是收盤低 39384.85。
    got = read_dip_session(speech, price_then=39946.75, low_already=39743.56)
    assert got is not None
    assert got["window"] == "當日盤中"
    assert got["exact_entry"] is None
    assert got["distance_to_printed_low"] == round(39946.75 - 39743.56, 2)
    assert read_dip_session("45000是99%會看到的，我看的不是這麼簡單。") is None
