# -*- coding: utf-8 -*-
"""情境預估：VEGAS／浪號情境／獨立附加／非買訊。"""
from __future__ import annotations

import asyncio
import inspect
import os
import tempfile
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot_servers import WayneTelegramBot
from scenario_forecast_chart import (
    build_scenario_meta,
    chart_note_lines,
    dodge_label_ys,
    format_scenario_caption,
    infer_dc_wave_scenario,
    infer_desc_press,
    infer_prior_high_ladders,
    infer_scenario_paths,
    render_scenario_forecast,
    _ema,
    _dc_mirror_leg_bars,
    _dc_project_impulse_xs,
    _dc_abc_future_bars,
    _future_tick_labels,
    _future_target_caption,
    _style_axis_date_labels,
    _AXIS_DATE_PT,
    _PRICE_VOL_HSPACE,
    _CHART_BOTTOM,
    _confirmed_leg_bars,
    _CAL_PER_BAR,
)


def _synth_rows(n: int = 180):
    rows = []
    price = 100.0
    for i in range(n):
        if i < 80:
            price = 160 - i * 0.4
        else:
            price = 128 + (i - 80) * 0.35
        hi = price + 2.5
        lo = price - 2.0
        if i in (40, 70):
            hi = price + 8
        rows.append(
            {
                "date": f"2025{((i // 20) % 12) + 1:02d}{(i % 20) + 1:02d}",
                "stock_name": "測",
                "open": price - 0.5,
                "high": hi,
                "low": lo,
                "close": price,
                "volume": 1000 + i,
            }
        )
    from datetime import date, timedelta

    d0 = date(2025, 1, 2)
    out = []
    for i, r in enumerate(rows):
        d = d0 + timedelta(days=i)
        while d.weekday() >= 5:
            d += timedelta(days=1)
            d0 = d
        r = dict(r)
        r["date"] = d.strftime("%Y%m%d")
        out.append(r)
        d0 = d
    return out


def _impulse_rows(n: int = 120):
    """人造上升 1–2–3–4–5 樞紐，供浪號推導。"""
    from datetime import date, timedelta

    # 價位骨架（索引約略）
    path = []
    # start low
    for i in range(n):
        if i < 10:
            c = 100 + i * 0.2
        elif i < 25:  # wave1 up
            c = 102 + (i - 10) * 2.0
        elif i < 40:  # wave2 down
            c = 132 - (i - 25) * 1.1
        elif i < 65:  # wave3 up
            c = 115 + (i - 40) * 2.4
        elif i < 80:  # wave4 down
            c = 175 - (i - 65) * 1.2
        else:  # wave5 up / after
            c = 157 + (i - 80) * 1.5
        path.append(c)
    d0 = date(2025, 2, 3)
    rows = []
    for i, c in enumerate(path):
        d = d0 + timedelta(days=i)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        hi = c + 3.0
        lo = c - 3.0
        # plant clear pivots
        if i == 10:
            lo = c - 1.0
        if i == 24:
            hi = c + 6.0
        if i == 39:
            lo = c - 5.0
        if i == 64:
            hi = c + 8.0
        if i == 79:
            lo = c - 5.0
        if i == n - 5:
            hi = c + 6.0
        rows.append(
            {
                "date": d.strftime("%Y%m%d"),
                "stock_name": "浪測",
                "open": c - 0.5,
                "high": hi,
                "low": lo,
                "close": c,
                "volume": 2000 + i,
            }
        )
        d0 = d
    return rows


def test_chart_note_lines_has_done_correct_proj():
    """圖頂說明：已走／修正／未走轉折＋點位；永遠不是買訊。"""
    note = chart_note_lines(
        {
            "path_mode": "mixed",
            "confirmed": [
                {"label": "(1)", "price": 100.0},
                {"label": "(2)", "price": 80.0},
            ],
            "abc": [
                {"label": "(a)", "price": 90.0},
                {"label": "(b)", "price": 95.0},
            ],
            "projected": [
                {"label": "(3)", "price": 120.0},
                {"label": "(4)", "price": 105.0},
                {"label": "(5)", "price": 140.0},
            ],
        }
    )
    assert note.startswith("情境預估：衝動後修正")
    assert "已走 (1) 100　(2) 80" in note
    assert "修正 (a) 90　(b) 95" in note
    assert "未走 (3) 120　(4) 105　(5) 140" in note
    assert note.endswith("不保證・不是買訊")
    impulse = chart_note_lines(
        {
            "state": "partial",
            "confirmed": [{"label": "(1)", "price": 50}, {"label": "(2)", "price": 40}],
            "projected": [{"label": "(3)", "price": 70}],
            "abc": [],
        }
    )
    assert "衝動浪" in impulse
    assert "已走" in impulse and "未走" in impulse
    assert "修正" not in impulse


def test_ema_and_caption_not_buy_signal():
    closes = [100 + i * 0.1 for i in range(200)]
    e = _ema(closes, 12)
    assert len(e) == 200
    assert e[-1] > e[0]
    cap = format_scenario_caption(
        "3035",
        "智原",
        {
            "caption_bits": ["隧道之上", "浪號(1)(2)(3)"],
            "wave": {
                "bubble": "情境預估：已標(1)(2)，虛線(3)(4)(5)（不保證・不是買訊）"
            },
        },
    )
    assert "不保證" in cap and "不是買訊" in cap
    assert "(3)" in cap or "(1)" in cap
    assert cap.startswith("3035 智原　")
    # 股名誤成代號時不准黏成 30353035
    dup = format_scenario_caption("3035", "3035", {"caption_bits": []})
    assert dup.startswith("3035　")
    assert "30353035" not in dup


def test_desc_press_and_ladders_geometry():
    rows = _synth_rows(160)
    meta = build_scenario_meta(rows)
    assert "vegas" in meta
    press = infer_desc_press(rows)
    ladders = infer_prior_high_ladders(rows, max_n=3)
    assert isinstance(press, dict)
    assert isinstance(ladders, list)
    assert len(ladders) <= 3
    for lad in ladders:
        assert float(rows[-1]["close"]) < float(lad["price"]) * 0.995 + 1e-9


def test_dc_wave_labels_and_projection():
    rows = _impulse_rows(120)
    ladders = [{"price": 220.0}, {"price": 250.0}, {"price": 280.0}]
    wave = infer_dc_wave_scenario(rows, ladders)
    assert wave, "應推得出浪情境"
    labs = set(wave.get("labels") or [])
    assert "(1)" in labs and "(2)" in labs
    # 至少有已走或虛線延伸到 3/4/5 族
    assert any(x in labs for x in ("(3)", "(4)", "(5)"))
    assert "不保證" in str(wave.get("bubble") or "")
    assert "不是買訊" in str(wave.get("bubble") or "")
    # 虛線點存在或已完整
    assert wave.get("path_done")
    # 我估閘附加：pot=MINE；不准冒充飆大
    mw = wave.get("mine_wave") or {}
    assert mw.get("pot") in ("MINE", "mine")
    assert mw.get("source") == "mine"
    assert mw.get("≠biaoke") is True
    assert "extension" in mw and "extension_next" in mw
    assert mw["extension"]["rule"] == "mine_ext1618_v1"
    assert mw["extension_next"]["rule"] == "mine_ext1618_v2"
    meta = build_scenario_meta(rows)
    cap = format_scenario_caption("4927", "泰鼎-KY", meta)
    assert "不是買訊" in cap and "不保證" in cap


def test_wave4_fulfill_band_and_dir_arrows_helper():
    from scenario_forecast_chart import _wave4_fulfill_band, _paint_wave_dir_arrows

    lo, hi = _wave4_fulfill_band(240.0, 128.0, 385.0)
    assert lo < hi
    # 約在 240–260 滿足區語意：含 (1) 鄰與 0.5 回撤
    assert lo <= 240 <= hi or (226 <= lo <= 250 and 250 <= hi <= 270)
    assert 230 <= hi <= 280
    # helper 可呼叫（不噴）
    class _Ax:
        def annotate(self, *a, **k):
            return None

    _paint_wave_dir_arrows(
        _Ax(),
        {
            "confirmed": [
                {"label": "(1)", "i": 10, "price": 240},
                {"label": "(2)", "i": 30, "price": 128},
            ],
            "projected": [
                {"label": "(3)", "i": 50, "price": 385},
                {"label": "(4)", "i": 70, "price": 250},
                {"label": "(5)", "i": 90, "price": 512},
            ],
        },
    )


def test_impulse_projected_has_fulfill_zone():
    rows = _impulse_rows(120)
    ladders = [{"price": 220.0}, {"price": 250.0}, {"price": 280.0}]
    wave = infer_dc_wave_scenario(rows, ladders)
    assert wave
    zones = list(wave.get("zones") or [])
    # 有虛線 (4) 時應帶滿足灰框（kind=ok）
    labs = set(wave.get("labels") or [])
    if "(4)" in labs and not any(
        c.get("label") == "(4)" and not c.get("projected")
        for c in (wave.get("confirmed") or [])
    ):
        assert any(str(z.get("kind") or "") == "ok" for z in zones)


def test_snap_support_band_and_ending_fifth():
    from scenario_forecast_chart import (
        _snap_support_band_price,
        _ending_fifth_band,
        _retarget_first_equal_peak,
        _wave_node,
    )

    # 長下影：釘實體／心理關，不釘 2090
    rows = [
        {
            "date": "20260825",
            "open": 2180.0,
            "high": 2210.0,
            "low": 2090.0,
            "close": 2195.0,
        }
    ]
    assert _snap_support_band_price(rows, 0, 2090.0) == 2200.0
    # 無長下影：保留極值
    rows2 = [
        {
            "date": "20260331",
            "open": 836.0,
            "high": 855.0,
            "low": 821.0,
            "close": 821.0,
        }
    ]
    assert _snap_support_band_price(rows2, 0, 821.0) == 821.0
    lo, hi = _ending_fifth_band(1450.0)
    assert abs(lo - 1450.0 * 0.995) < 1e-6
    assert 1520 <= hi <= 1540
    # 同價再測：首峰優先
    work = [
        {"i": 10, "kind": "H", "price": 1245.0},
        {"i": 40, "kind": "L", "price": 800.0},
        {"i": 70, "kind": "H", "price": 1245.0},
        {"i": 100, "kind": "L", "price": 821.0},
    ]
    lows = [700.0] * 120
    lows[5] = 620.0
    rows_n = [{"date": f"2025{i:04d}", "low": lows[i]} for i in range(120)]
    start = {"i": 40.0, "price": 800.0, "kind": "L", "date": "x"}
    confirmed = [
        _wave_node("(1)", 70, 1245.0, "H", projected=False, date="0116"),
        _wave_node("(2)", 100, 821.0, "L", projected=False, date="0331"),
    ]
    ns, nc = _retarget_first_equal_peak(work, start, confirmed, lows, rows_n)
    assert abs(float(nc[0]["i"]) - 10.0) < 0.1
    assert float(ns["i"]) < 10.0


def test_scenario_paths_ladder_fallback_no_wave():
    """無浪骨架時仍可畫階梯；避讓可用。"""
    rows = _synth_rows(180)
    last = float(rows[-1]["close"])
    for r in rows[-5:]:
        r["close"] = last * 0.85
        r["high"] = max(r["high"], last * 0.86)
    ladders = [
        {"price": last * 1.05},
        {"price": last * 1.12},
        {"price": last * 1.20},
    ]
    paths = infer_scenario_paths(rows, ladders, n_bars=len(rows), max_paths=3)
    assert 2 <= len(paths) <= 3
    placed = dodge_label_ys(
        [(10.0, 100.0, "a"), (11.0, 100.5, "b"), (12.0, 200.0, "c")],
        min_gap=5.0,
    )
    assert placed[0][1] == 100.0
    assert placed[1][1] >= 105.0
    assert placed[2][1] >= placed[1][1] + 5.0


def test_hub_and_callback_wiring_isolated():
    hub = inspect.getsource(WayneTelegramBot._hub_keyboard)
    assert 'callback_data=f"sf:{c}"' in hub
    assert "情境預估" in hub
    assert 'callback_data=f"ed:{c}"' in hub
    assert "出場雙情勢" in hub
    src = inspect.getsource(WayneTelegramBot._send_scenario_forecast)
    assert "情境預估進行中" in src
    assert "WAYNE_SCENARIO_FORECAST_TIMEOUT" in src
    assert "情境預估暫略" in src
    assert "leave_zero" not in src
    assert "不是買訊" in src
    # 盤中與圖一二三四同源：決策卡真報價疊縮圖末日 K／趨勢
    assert "merge_live=True" in src
    assert "overlay_live_face_from_card" in inspect.getsource(render_scenario_forecast)
    # 僅此子鈕放寬浪號；仍釘 A+B+C
    assert "不准擋查股" in src or "A+B+C" in src
    cb = inspect.getsource(WayneTelegramBot._on_callback_bound)
    assert 'startswith("sf:")' in cb
    assert "情境預估 callback 失敗" in cb or "情境預估暫略" in cb
    assert 'startswith("ed:")' in cb
    ed_src = inspect.getsource(WayneTelegramBot._send_exit_dual_chart)
    assert "出場雙情勢進行中" in ed_src
    assert "不是買訊" in ed_src
    assert "render_exit_dual_png" in ed_src


def test_silent_catalog_has_scenario_kind():
    from button_silent_verify import BUTTON_CATALOG, CLASS_LOOKUP

    rows = [r for r in BUTTON_CATALOG if "scenario_forecast" in (r.get("kinds") or ())]
    assert rows
    assert rows[0]["class"] == CLASS_LOOKUP
    assert "不是選股" in (rows[0].get("note") or "")


def test_send_scenario_forecast_failure_does_not_raise():
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot.db_path = ":memory:"
    bot.charts_dir = tempfile.mkdtemp()
    msg = MagicMock()
    msg.reply_text = AsyncMock()
    msg.reply_html = AsyncMock()
    msg.reply_photo = AsyncMock()
    bot._uid_from_message = MagicMock(return_value="1")
    bot._hub_keyboard = MagicMock(return_value=None)
    bot._hit_is_emerging = MagicMock(return_value=False)
    bot._start_plain_wait = AsyncMock(return_value=(None, None, None))
    bot._stop_plain_wait = AsyncMock()
    bot._scratch_chart_path = MagicMock(return_value=os.path.join(bot.charts_dir, "x.png"))
    bot._png_looks_ok = MagicMock(return_value=False)
    bot._prepare_lookup_album_photo = MagicMock(side_effect=lambda p, *a, **k: p)
    bot._reply_lookup_photo = AsyncMock(return_value=False)

    async def _run():
        with patch("bot_servers.lookup_stocks", return_value=[{"stock_id": "3035"}]):
            with patch("wayne_navigator.submit_mpl_paint") as smp:
                from concurrent.futures import Future

                bad = Future()
                bad.set_exception(RuntimeError("boom"))
                smp.return_value = bad
                await bot._send_scenario_forecast(msg, "3035", "1")

    asyncio.run(_run())
    assert msg.reply_text.await_count >= 1
    text = msg.reply_text.await_args.args[0]
    assert "暫略" in text
    assert "不是買訊" in text


@pytest.mark.production_db
def test_render_3035_smoke(tmp_path, production_db):
    out = str(tmp_path / "3035-scenario.png")
    path, cap, meta = render_scenario_forecast("3035", production_db, out)
    assert path and os.path.isfile(path)
    assert os.path.getsize(path) > 20_000
    assert "滾動推演機率・非買訊" in cap
    assert not cap.rstrip().endswith("滾動推論・非買訊")
    assert isinstance(meta, dict)


def test_dc_time_symmetry_mirror_legs():
    """未走浪段根數＝鏡射已走段（DC 根數對根數），不是固定 FUTURE 比例。"""
    legs = {"(1)": 20.0, "(2)": 14.0}
    assert abs(_dc_mirror_leg_bars("(3)", legs) - 20.0) < 1e-6
    assert abs(_dc_mirror_leg_bars("(4)", legs) - 14.0) < 1e-6
    assert abs(_dc_mirror_leg_bars("(5)", legs) - 20.0) < 1e-6
    # 2404：已走 (3) 後虛 (5) 應鏡射 (3)
    legs34 = {"(1)": 80.0, "(2)": 137.0, "(3)": 60.0, "(4)": 21.0}
    assert abs(_dc_mirror_leg_bars("(5)", legs34) - 60.0) < 1e-6
    # 短 (1)＋長前修正 → (3) 拉長
    short = {"(1)": 8.0, "(2)": 11.0}
    d3 = _dc_mirror_leg_bars("(3)", short, prior_corr_bars=80.0)
    assert d3 >= 40.0


def test_dc_project_impulse_xs_not_fixed_fraction():
    start = {"i": 10.0, "price": 100.0, "kind": "L"}
    confirmed = [
        {"label": "(1)", "i": 30.0, "price": 140.0, "kind": "H"},
        {"label": "(2)", "i": 45.0, "price": 115.0, "kind": "L"},
    ]
    xs_a, fut_a, durs_a = _dc_project_impulse_xs(
        start, confirmed, x_now=100.0, n=101, prior_corr_bars=0.0
    )
    # 另一檔：更長 (1)(2) → 未來軸更長
    start_b = {"i": 5.0, "price": 80.0, "kind": "L"}
    confirmed_b = [
        {"label": "(1)", "i": 55.0, "price": 160.0, "kind": "H"},
        {"label": "(2)", "i": 95.0, "price": 110.0, "kind": "L"},
    ]
    xs_b, fut_b, durs_b = _dc_project_impulse_xs(
        start_b, confirmed_b, x_now=120.0, n=121, prior_corr_bars=0.0
    )
    assert "(3)" in xs_a and "(5)" in xs_a
    assert fut_b > fut_a + 8.0
    assert durs_b["(3)"] > durs_a["(3)"]
    # 不准再落在舊固定 0.32/0.55/0.88·72
    assert abs(xs_a["(3)"] - (100.0 + 72 * 0.32)) > 1.0


def test_dc_abc_future_shorter_than_impulse_default():
    peak = {"i": 50.0, "price": 5000.0, "label": "(v)"}
    abc = [
        {"i": 70.0, "price": 3800.0, "label": "a"},
        {"i": 85.0, "price": 4800.0, "label": "b"},
        {"i": 100.0, "price": 2600.0, "label": "c"},
    ]
    deadline = {"i": 118.0, "label": "0825"}
    fut = _dc_abc_future_bars(abc, peak=peak, deadline=deadline, n=150)
    # 期限已過／近現價：abc 軸應明顯短於舊固定 72
    assert fut < 55.0
    assert fut >= 18.0


def test_future_tick_labels_follow_wave_xs():
    from datetime import date, timedelta

    d0 = date(2026, 1, 2)
    rows = []
    for i in range(80):
        d = d0 + timedelta(days=i)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        rows.append(
            {
                "date": d.strftime("%Y%m%d"),
                "open": 100,
                "high": 101,
                "low": 99,
                "close": 100,
                "volume": 1,
            }
        )
        d0 = d
    n = len(rows)
    # 短未來
    ticks_s, labs_s = _future_tick_labels(
        rows, n, n - 1 + 30, wave_xs=[n - 1 + 22], future_bars=28
    )
    # 長未來
    ticks_l, labs_l = _future_tick_labels(
        rows, n, n - 1 + 90, wave_xs=[n - 1 + 40, n - 1 + 80], future_bars=90
    )
    fut_labs_s = [lb for t, lb in zip(ticks_s, labs_s) if t > n - 1]
    fut_labs_l = [lb for t, lb in zip(ticks_l, labs_l) if t > n - 1]
    assert fut_labs_s == [] and fut_labs_l == []
    assert any(lb for t, lb in zip(ticks_s, labs_s) if t <= n - 1)


def test_future_target_caption_names_the_wave_not_a_date():
    class _Res:
        targets = {"W5_1.00x": 860.0, "12/26": 900.0}

    caption = _future_target_caption(_Res(), 860.0)
    assert caption == "預期(5)目標 860.0"
    assert "/" not in caption

    class _Dated:
        targets = {"12/26": 860.0}

    dated = _future_target_caption(_Dated(), 860.0)
    assert dated.startswith("預期目標 ")
    assert "/" not in dated


def test_axis_dates_sit_in_price_volume_gap():
    """日期在價圖與量圖中縫，水平置中對準刻度，不旋轉、不錯開。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, (ax, axv) = plt.subplots(
        2,
        1,
        figsize=(10.6, 7.6),
        dpi=168,
        gridspec_kw={"height_ratios": [3.35, 0.95], "hspace": _PRICE_VOL_HSPACE},
    )
    fig.subplots_adjust(left=0.09, right=0.93, top=0.90, bottom=_CHART_BOTTOM)
    ax.set_xlim(-0.8, 364.35)
    axv.set_xlim(-0.8, 364.35)
    ticks = [13.0, 160.0, 319.0, 350.0]
    labels = ["2025/07/22", "2026/02/24", "2026/10/15", "2026/11/27"]
    n = 320
    ax.set_xticks(ticks)
    ax.set_xticklabels(labels)
    _style_axis_date_labels(ax, ticks, n)
    axv.set_xticks(ticks)
    axv.set_xticklabels([])
    assert _AXIS_DATE_PT < 13.5
    texts = list(ax.get_xticklabels())
    for lab in texts:
        assert lab.get_rotation() == 0
        assert lab.get_ha() == "center"
        assert lab.get_fontsize() == _AXIS_DATE_PT
    assert all(not t.get_text() for t in axv.get_xticklabels())
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    boxes = [lab.get_window_extent(renderer=renderer) for lab in texts]
    y0s = [bb.y0 for bb in boxes]
    assert max(y0s) - min(y0s) < 2
    price_bottom = ax.bbox.y0
    vol_top = axv.bbox.y1
    assert price_bottom > vol_top + 8
    for bb, xi in zip(boxes, ticks):
        tx = ax.transData.transform((xi, 0))[0]
        assert abs((bb.x0 + bb.x1) / 2 - tx) < 2
        assert bb.y1 <= price_bottom - 1
        assert bb.y0 >= vol_top + 1
        assert bb.x0 > 2
        assert bb.x1 < fig.bbox.width - 2
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            a, b = boxes[i], boxes[j]
            ox = min(a.x1, b.x1) - max(a.x0, b.x0)
            assert ox <= 1
    plt.close(fig)


def test_impulse_degree_collapse_skips_mid_pivots():
    """大級別 (1)(2)：中段高低不准拆碎真衝動；起點釘更低 L。"""
    from datetime import date, timedelta

    # 起 50 → 中段 112/140 → 峰 230 → 回 100（DC 新唐類骨架）
    path = []
    for i in range(160):
        if i < 20:
            c = 58 - i * 0.3  # drift to ~52
        elif i < 40:
            c = 50 + (i - 20) * 3.0  # up to ~110
        elif i < 55:
            c = 110 + (i - 40) * 2.0  # up to ~140
        elif i < 70:
            c = 140 - (i - 55) * 1.5  # soft pull
        elif i < 100:
            c = 120 + (i - 70) * 3.6  # to ~228
        elif i < 120:
            c = 228 - (i - 100) * 6.0  # to ~108
        else:
            c = 105 + (i - 120) * 0.8
        path.append(c)
    d0 = date(2025, 9, 1)
    rows = []
    for i, c in enumerate(path):
        d = d0 + timedelta(days=i)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        hi = c + (8 if i == 95 else 2)
        lo = c - (6 if 100 <= i <= 110 else 2)
        if i == 25:
            lo = 49.5  # true start low
            c = 51.0
        if i == 108:
            lo = 100.0
            c = 102.0
        rows.append(
            {
                "date": d.strftime("%Y%m%d"),
                "stock_name": "測",
                "open": c - 0.5,
                "high": hi,
                "low": lo,
                "close": c,
                "volume": 1000 + i,
            }
        )
        d0 = d
    ladders = [{"price": 144.0}, {"price": 167.0}, {"price": 200.0}]
    wave = infer_dc_wave_scenario(rows, ladders)
    assert wave
    labs = set(wave.get("labels") or [])
    assert "(1)" in labs and "(2)" in labs
    conf = {c["label"]: float(c["price"]) for c in (wave.get("confirmed") or [])}
    assert conf["(1)"] >= 200.0
    assert conf["(2)"] <= 120.0
    assert float(wave["start"]["price"]) <= 55.0
    proj = {c["label"]: c for c in (wave.get("projected") or [])}
    assert "(3)" in proj and "(4)" in proj and "(5)" in proj
    xs = [float(proj[k]["i"]) for k in ("(3)", "(4)", "(5)")]
    assert xs == sorted(xs)
    assert len({round(x, 2) for x in xs}) == 3
    # 樂觀參考：(3) 應明顯高於 (1)，不是卡在近窗前高
    assert float(proj["(3)"]["price"]) > conf["(1)"] * 1.05


def test_project_impulse_xs_scale_keeps_distinct_points():
    """長 (1) 鏡射超出 FUTURE_MAX 時須等比壓縮，不准 (3)(4)(5) 同 x。"""
    start = {"i": 10.0, "price": 50.0, "kind": "L"}
    confirmed = [
        {"label": "(1)", "i": 200.0, "price": 230.0, "kind": "H"},
        {"label": "(2)", "i": 260.0, "price": 100.0, "kind": "L"},
    ]
    xs, fut, durs = _dc_project_impulse_xs(
        start, confirmed, x_now=319.0, n=320, prior_corr_bars=40.0
    )
    assert fut <= 160.0 + 1e-6
    assert "(3)" in xs and "(4)" in xs and "(5)" in xs
    vals = [xs["(3)"], xs["(4)"], xs["(5)"]]
    assert vals == sorted(vals)
    assert len({round(v, 3) for v in vals}) == 3
    assert xs["(5)"] <= 319.0 + fut + 1e-6


def test_dc_w3_climb_waypoints_pass_prior_high():
    """DC 週線語意：未走 (3) 路徑先過 (1) 前高再中繼（可遷移，非抄絕對價）。"""
    from scenario_forecast_chart import _dc_w3_climb_waypoints

    confirmed = [
        {"label": "(1)", "i": 100.0, "price": 228.5, "kind": "H"},
        {"label": "(2)", "i": 130.0, "price": 100.5, "kind": "L"},
    ]
    projected = [
        {"label": "(3)", "i": 200.0, "price": 598.0, "kind": "H"},
        {"label": "(4)", "i": 220.0, "price": 350.0, "kind": "L"},
        {"label": "(5)", "i": 260.0, "price": 700.0, "kind": "H"},
    ]
    wps = _dc_w3_climb_waypoints(confirmed, projected, last=134.5, x_now=150.0)
    assert len(wps) >= 1
    assert abs(wps[0][1] - 228.5) < 0.1
    assert wps[0][0] < 200.0
    if len(wps) >= 2:
        assert 228.5 < wps[1][1] < 598.0


def test_paths_fallback_when_no_ladders_above():
    """全檔：無高於現價的前高階梯時，仍有樂觀後備階（不准右半空白）。"""
    from scenario_forecast_chart import _optimistic_fallback_levels

    rows = _synth_rows(120)
    # 現價抬到近窗最高之上 → 舊邏輯 levels 空
    peak = max(float(r["high"]) for r in rows)
    for r in rows[-3:]:
        r["close"] = peak * 1.02
        r["high"] = peak * 1.03
        r["low"] = peak * 1.01
        r["open"] = peak * 1.015
    last = float(rows[-1]["close"])
    fb = _optimistic_fallback_levels(rows, last)
    assert len(fb) >= 2
    assert all(lv > last for lv in fb)
    paths = infer_scenario_paths(rows, ladders=[], n_bars=len(rows), max_paths=3)
    assert len(paths) >= 1


def test_abc_complete_still_gets_optimistic_paths():
    """完成 abc、無 projected 時仍疊情境階梯（未來可讀）。"""
    from datetime import date, timedelta

    # 大頂後深 abc，現價仍低於前高階梯
    d0 = date(2025, 6, 2)
    rows = []
    for i in range(200):
        d = d0 + timedelta(days=i)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        if i < 40:
            c = 800 + i * 50  # up to ~2800
        elif i < 70:
            c = 2800 - (i - 40) * 35  # a
        elif i < 90:
            c = 1750 + (i - 70) * 40  # b
        elif i < 120:
            c = 2550 - (i - 90) * 45  # c deep
        else:
            c = 1200 + (i - 120) * 2
        hi = c + (120 if i == 39 else 20)
        lo = c - (80 if i == 115 else 15)
        if i == 39:
            hi = 3000
            c = 2950
        if i == 60:
            lo = 1775
            c = 1800
        if i == 85:
            hi = 2625
            c = 2600
        if i == 115:
            lo = 1150
            c = 1180
        rows.append(
            {
                "date": d.strftime("%Y%m%d"),
                "stock_name": "測",
                "open": c - 5,
                "high": hi,
                "low": lo,
                "close": c,
                "volume": 500 + i,
            }
        )
        d0 = d
    meta = build_scenario_meta(rows)
    wave = meta.get("wave") or {}
    assert "a" in set(wave.get("labels") or []) or wave.get("abc")
    # 無未走投影時必須有階梯
    if not (wave.get("projected") or []):
        assert len(meta.get("paths") or []) >= 1


@pytest.mark.production_db
def test_per_stock_future_axis_differs_2404_3661_3529(production_db):
    """三檔硬比樣：未來軸終點／future_bars 須分檔，不准再全家同一 27/01。"""
    from datetime import timedelta

    ends = {}
    futs = {}
    for sid in ("2404", "3661", "3529"):
        path, cap, meta = render_scenario_forecast(
            sid, production_db, f"/tmp/sf-axis-{sid}.png"
        )
        assert path and os.path.isfile(path)
        wave = (meta or {}).get("wave") or {}
        assert wave.get("future_bars"), sid
        futs[sid] = float(wave["future_bars"])
        rows = None
        # 用 meta 推軸終日期
        from scenario_forecast_chart import _rows_from_df, _BARS, _ymd_to_dt, _fmt_axis_date
        import pandas as pd
        import sqlite3

        con = sqlite3.connect(production_db)
        df = pd.read_sql_query(
            "SELECT date, stock_name, open, high, low, close, volume "
            "FROM daily_quotes WHERE stock_id=? ORDER BY date",
            con,
            params=[sid],
        )
        con.close()
        rows = _rows_from_df(df.tail(_BARS))
        last = _ymd_to_dt(rows[-1]["date"])
        days = int(round(futs[sid] * _CAL_PER_BAR))
        ends[sid] = _fmt_axis_date(last + timedelta(days=days), with_year=True)
        assert "滾動推演機率・非買訊" in cap
        assert not cap.rstrip().endswith("滾動推論・非買訊")
    # abc（3661）應短於長衝動投影；至少兩檔終點字串不同
    assert len(set(futs.values())) >= 2, futs
    assert len(set(ends.values())) >= 2, ends
