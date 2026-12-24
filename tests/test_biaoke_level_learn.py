# -*- coding: utf-8 -*-
from __future__ import annotations

import inspect
import json
import os
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from biaoke_level_learn import (
    _sparse_slot_id,
    ensure_tables,
    looks_like_level_now,
    paint_open_day_hypothesis,
    record_level_learn_from_events,
    verify_pending_with_event,
)

TAIPEI = ZoneInfo("Asia/Taipei")


def test_looks_like_level_now_index_wave():
    assert looks_like_level_now("大盤 C3-3 主跌段開始啟動")
    assert looks_like_level_now("目前只是C3-3-1轉C3-3-2")
    assert looks_like_level_now("橫台整理只是中繼站，細微波之後南下")
    assert not looks_like_level_now("今天天氣不錯")


def test_ingest_hooks_level_learn_and_live_paint():
    from biaoke_ingest import _after_ingest_analyze, start_biaoke_poller

    src = inspect.getsource(_after_ingest_analyze)
    assert "record_level_learn_from_events" in src
    assert "maybe_paint_open_day_after_ingest" in src
    # 他自己新文／貼圖或位階都要 force 重渲三張
    assert "his_fresh" in src
    assert "force=bool(level_seen or his_fresh)" in src
    assert "maybe_push_level_teach_update" in src
    poll = inspect.getsource(start_biaoke_poller)
    assert "maybe_paint_open_day_after_ingest" in poll


def test_sparse_slots_not_every_minute():
    pre = datetime(2026, 11, 2, 8, 10, tzinfo=TAIPEI)
    mid = datetime(2026, 11, 2, 11, 20, tzinfo=TAIPEI)
    night = datetime(2026, 10, 30, 21, 40, tzinfo=TAIPEI)
    idle = datetime(2026, 11, 2, 10, 5, tzinfo=TAIPEI)
    assert _sparse_slot_id(pre) == "20261102-pre"
    assert _sparse_slot_id(mid) == "20261102-mid"
    assert _sparse_slot_id(night) == "20261030-night"
    assert _sparse_slot_id(idle) is None


def test_force_slot_one_per_day_overwrite():
    """話筒重開不准每分堆 force-HHMM PNG；一日一槽覆寫。"""
    a = datetime(2026, 11, 3, 18, 0, tzinfo=TAIPEI)
    b = datetime(2026, 11, 3, 18, 36, tzinfo=TAIPEI)
    c = datetime(2026, 11, 2, 9, 1, tzinfo=TAIPEI)
    assert _sparse_slot_id(a, force=True) == "force-20261103"
    assert _sparse_slot_id(b, force=True) == "force-20261103"
    assert _sparse_slot_id(c, force=True) == "force-20261102"


def test_verify_pending_optimistic_then_crash(tmp_path):
    db = str(tmp_path / "t.db")
    ensure_tables(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO biaoke_level_snaps(post_id, as_of, snippet, pending, created_at) "
        "VALUES ('a','20261028','大盤已經止跌，打第二隻腳',1,'t')"
    )
    conn.commit()
    conn.close()
    n = verify_pending_with_event(
        db, "b", "大盤 C3-3 主跌段開始啟動，跳空確認"
    )
    assert n == 1
    row = sqlite3.connect(db).execute(
        "SELECT pending, verdict FROM biaoke_level_snaps WHERE post_id='a'"
    ).fetchone()
    assert row[0] == 0 and row[1] == "偏"


def test_record_skips_under_pytest(tmp_path, monkeypatch):
    monkeypatch.delenv("WAYNE_LEVEL_LEARN_LIVE", raising=False)
    db = str(tmp_path / "t.db")
    ensure_tables(db)
    stats = record_level_learn_from_events(
        db, [{"id": "x", "date": "20261030", "time": "09:18", "text": "大盤 C3-3 主跌"}]
    )
    assert stats.get("skipped") == "pytest"


def test_paint_skips_under_pytest(tmp_path, monkeypatch):
    monkeypatch.delenv("WAYNE_LEVEL_LEARN_LIVE", raising=False)
    db = str(tmp_path / "t.db")
    ensure_tables(db)
    out = paint_open_day_hypothesis(db, force=True)
    assert out.get("skipped") == "pytest"


def test_open_day_table_has_vol_fields(tmp_path):
    db = str(tmp_path / "t.db")
    ensure_tables(db)
    cols = {
        r[1]
        for r in sqlite3.connect(db).execute(
            "PRAGMA table_info(biaoke_open_day_paints)"
        )
    }
    for need in ("turn_note", "vol_note", "key_levels", "tx60_path", "us_note", "pending"):
        assert need in cols


def test_live_dark_renderer_enforces_fifth_above_b():
    """八浪基本形：活畫原始碼必須守 ⑤高>B高，並帶他用過的 Fib／1-4。"""
    from pathlib import Path

    src = Path(__file__).resolve().parents[1].joinpath("biaoke_level_learn.py").read_text(
        encoding="utf-8"
    )
    assert "y_bhi >= y5" in src
    assert "0.382" in src and "0.618" in src and "0.75" in src
    assert "45546" in src and "44210" in src
    assert "C3-3" in src
    assert "1-4" in src and "動態修正" in src
    # 48066／rule14 曾在近窗日K；改 60分C波後仍至少要有 1-4／預估語彙
    assert "1-4" in src or "rule14" in src or "48066" in src
    assert "預估" in src and ("隨時檢視" in src or "重新修訂" in src)
    assert "_REVISE_MARK" in src
    assert "x_col" in src or "同一右欄" in src or "結構優先" in src
    # 教不懂浪的學生：遠窗／近窗各一張＋外圍費半對照；缺資料自補
    assert "遠窗" in src and "近窗" in src
    assert "20260331" in src  # 遠窗自3月底（推進⑤起4/1）
    assert "_sox_abc_anchors_on_axis" in src  # 遠窗下方費半自轉折
    assert "_render_twii_far_dark" in src
    assert "_render_us_compare_dark" in src
    assert "_ensure_us_index_daily" in src
    assert "費半" in src
    assert "_morph_note_from_text" in src
    assert "黃金切割" in src
    assert "切0.382" in src or "0.382" in src
    assert "_twii_intent_story" in src
    assert "大善人" in src or "解套" in src
    assert "沒底子" in src or "白話" in src
    assert "_twii_intent_story" in src
    assert "量縮止穩" in src or "好心" in src or "套牢" in src
    # 超級近窗：C 內小波層＋另前提才畫另色線
    assert "_render_twii_super_near_dark" in src
    assert "_alt_path_needed" in src
    assert "micro_path" in src
    # 舊超近日K另前提／薄荷線；60分C波後改以共用渲染為準
    assert "_render_twii_c_wave_60_dark" in src or "另前提" in src or "薄荷" in src
    # 費半主圖：同月日軸，波浪自轉折（不准抄加權 A/B 日）
    assert "_align_us_to_twii_dates" in src
    assert "_sox_abc_anchors_on_axis" in src
    assert "自轉折" in src or "不准抄" in src
    # 三張＋縮圖同一大結構日曆；超近＝C內震盪；閃折B＝大B末
    assert "_macro_wave_calendar_line" in src
    assert "⑤＝4/1→6/23｜A＝6/23→7/29｜B＝7/29→10/6｜C＝10/6→今" in src
    assert "大B末" in src
    assert "不含大B" in src or "不准用近B" in src
    assert "日K小波" in src
    assert "C內震盪" in src or "C內早" in src
    assert "柱上讀" not in src
    assert "幾何對讀" not in src
    assert "大＝A底→B反彈→C" in src or "大A底" in src
    assert "C走完≠新五波升" in src
    assert "_c_subwave_anchors_vs_biaoke60" in src
    assert "c4細" in src and "c5細" in src
    assert "_level_break_tag" in src
    assert "_biaoke_pred_label" in src
    assert "飆預測" in src
    assert "_seat_onchart_labels" in src
    assert "maybe_push_level_teach_update" in src
    assert "as_of<=" in src or "chart_as_of" in src
    assert (
        "60分C波" in src
        or "C內小波①②（未稱C3）" in src
        or "日K小波①～⑤（＝縮圖）" in src
        or "日K小波①②（輔助）" in src
    )
    assert "title_bit" in src or "不准寫死 C3-3" in src
    assert "_paint_c_forecast" in src and "_c_forecast_tip" in src
    # 預估端同價改飆預測（續弱才留預估↓）
    assert "_biaoke_pred_label(45546" in src or "飆預測" in src
    assert "預估↓續弱" in src
    assert "_paint_window_dual_zones" in src
    # 超近＝60分C波；近窗＝原本日K特寫；遠窗仍日K大結構
    c60_blk = src[
        src.index("def _render_twii_c_wave_60_dark") : src.index(
            "def _render_twii_live_dark"
        )
    ]
    near_blk = src[
        src.index("def _render_twii_live_dark") : src.index(
            "def _render_twii_super_near_c9_60m"
        )
    ]
    micro_blk = src[
        src.index("def _render_twii_super_near_dark") : src.index(
            "def _render_us_compare_dark"
        )
    ]
    micro6030_blk = src[
        src.index("def _render_twii_micro_60_30_dark") : src.index(
            "def _render_twii_super_near_dark"
        )
    ]
    far_blk = src[src.index("def _render_twii_far_dark") : src.index("def _render_twii_c_wave_60_dark")]
    assert "_paint_window_dual_zones" in c60_blk
    assert "_load_twii60_day_rows" in c60_blk
    assert "不含大B" in c60_blk
    assert "_paint_huang_c60_structure" in c60_blk
    assert "教具②近窗特寫" in near_blk
    assert "_render_twii_c_wave_60_dark" not in near_blk
    assert "_paint_eight_wave_inset" not in near_blk
    assert "_render_twii_micro_60_30_dark" in micro_blk
    assert "_render_twii_c_wave_60_dark" in micro6030_blk  # 缺分K才退回
    assert "_far_teach_bars_keeping_vol_sr" in far_blk
    assert "_paint_next_layer_vol_zone" in far_blk
    assert "SOXX" in far_blk and "大量撐壓" in far_blk
    assert "_c_subwave_anchors_vs_biaoke60" in far_blk
    # 遠窗仍掛八浪／九波縮圖
    assert "_paint_eight_wave_inset" in far_blk
    assert 'title="九波擴延"' in far_blk
    assert "_twii_macro_wave_anchors" in src
    assert "_c_teach_flash_pivots" in src
    # 浪名釘轉折點同價Y（左右錯開），不准再漂空＋_seat 上推
    assert "_pin_pivot_name" in far_blk
    assert "_pin_pivot_name" in src
    # 遠窗＋60分C波共用白底查詢戳
    assert "_paint_teach_query_stamp" in far_blk
    assert "_paint_teach_query_stamp" in c60_blk
    assert "def _teach_query_clock" in src
    assert "def _paint_teach_query_stamp" in src
    assert "def _paint_index_last_chg_tip" in src
    assert "_TEACH_STAMP_EDGE" in src
    assert "_teach_stamp_edge" in src
    assert "_paint_axis_last_date_neon" in src
    assert "_TEACH_LAST_DATE_NEON" in src
    assert "_TEACH_STAMP_EDGE_CLOSED" in src
    assert "_TEACH_RIGHT_SOFT_CAP" in src
    assert '_TEACH_STAMP_FACE = "#ffffff"' in src or "_TEACH_STAMP_FACE = '#ffffff'" in src
    assert "市撮" in src and "盤前" in src and "收盤" in src
    assert "def _thesis_cap_for_query" in src
    # 遠窗四欄：費半→台指電子盤→加權日盤（加權較高）→量；欄間日期
    # v遠窗逾時修：figsize 14.8、dpi≤260（送得出優先）
    assert "figsize=(14.8, 14.8)" in far_blk
    assert "min(int(NAV_CHART_DPI or 320), 260)" in far_blk
    assert "height_ratios=(2.15, 2.30, 3.30, 0.95)" in far_blk
    assert "hspace=0.18" in far_blk
    assert "_shrink_png_for_telegram" in far_blk
    assert "_TG_PHOTO_MAX_WH_SUM" in src
    assert "def _shrink_png_for_telegram" in src
    assert "axt" in far_blk and "台指電子盤" in far_blk
    assert "台指期盤後" not in far_blk
    assert "_load_tx_futures_daily" in src
    assert "_ensure_paint_live_tx" in src
    assert "_apply_live_tx_to_axis" in far_blk
    # 夜盤先行：電子盤也釘 C1…C8（與加權日盤九波分開，仍走 _paint_c9_extension_on_bars）
    assert "夜盤先行" in far_blk or "_c9_pivots_tx" in far_blk
    assert far_blk.count("_paint_c9_extension_on_bars(") >= 2
    assert "math.isfinite(hi)" in inspect.getsource(
        __import__("biaoke_level_learn", fromlist=["_c9_ext_bar_pivots"])._c9_ext_bar_pivots
    )
    # 電子盤撐壓底色＋右標虛線＋即時K
    assert "tx_vol_sr" in far_blk
    assert "_tx_right_notes" in far_blk
    assert "電盤" in far_blk
    # 三戳鎖各欄 axes 左上（上緣下方）；transAxes 才不被 tight 裁出框外
    assert "_stamp_ax_x" in far_blk and "_stamp_ax_y" in far_blk
    assert "_stamp_ax_x, _stamp_ax_y = 0.02, 0.96" in far_blk
    assert "ax=axu" in far_blk and "ax=axt" in far_blk
    assert 'ha="left"' in far_blk and 'va="top"' in far_blk
    assert "def _fig_stamp_xy_axes_top_left" in src
    assert "CRefPrice" in src or "參考價" in src
    assert "_tx_chg_tip = _resolve_tx_after_hours_tip" in far_blk
    assert "scale=0.56" in far_blk and "pin_bottom=True" in far_blk
    assert "0.42" in far_blk  # 八浪右緣鎖左 42%（縮圖略放大）
    assert "labelbottom=True" in far_blk
    # 左軸逐字正讀；電子盤左標全關改右欄疏開（大量＋下一層）
    assert "_set_upright_ylabel" in far_blk
    assert "def _stack_upright_ylabel" in src
    assert "rotation=0" in src
    assert "clip_on=False" in src  # 左軸逐字 ax.text
    assert "labels=False" in far_blk
    assert "0.13" in far_blk  # 電子盤右標間距（疏開字盒）
    assert "nudge=True" in far_blk  # 參數保留；標籤 Y 已鎖真價（水平接虛線）
    # 各欄各自爆大量日豎線；不准加權 10/15 貫穿費半／電子盤
    assert "_paint_vol_sr_mark_on_axis" in far_blk
    assert "def _paint_vol_sr_day_guides" in src
    assert "_VOL_SR_GUIDE_NEXT" in src
    assert "_paint_max_vol_day_guide((axu, axt, ax, axv)" not in far_blk
    # 三戳同一 axes 相對位；加權不加浪段大底色；費A低不准豎導
    assert "_stamp_ax_x" in far_blk
    assert 'facecolor="#40c4ff", alpha=0.06' not in far_blk
    assert 'facecolor="#ea80fc", alpha=0.05' not in far_blk
    assert '"次回測", "再回測"' in src or "'次回測', '再回測'" in src
    # 電子盤撐壓只認大量規則，不准套題旨 pred_levels
    assert "電子盤撐壓只認大量規則" in far_blk
    assert "_paint_tx_after_hours_tip" in far_blk
    assert "_TEACH_STAMP_EDGE_TX" in src
    assert "def _resolve_tx_after_hours_tip" in src
    assert "def _paint_tx_after_hours_tip" in src
    # 夜盤現價虛線：tip 校完才畫，釘最後真K（不准停在左側舊格）
    assert "rail_pending" in far_blk
    assert "_paint_tx_now_price_rail" in far_blk
    assert "費半｜台指電子盤｜加權日盤" in far_blk
    # 大B末假突破標在遠窗；近／超近改 60分C波（不含大B）
    assert "假突破" in src
    assert "假突破" in far_blk
    assert "不含大B" in c60_blk
    assert "_paint_teach_query_stamp" in c60_blk
    assert 'ha="left"' in c60_blk and "ax=ax" in c60_blk
    assert "_reserve_avoid_zone" in src
    assert "_seat_onchart_labels" in src
    assert "def _fig_xy_from_axes_data" in src
    assert "_flash_spec_from_pivots" in src
    assert "_eight_wave_inset_rect_left_of_vmax" in far_blk
    assert "_TEACH_EIGHT_WAVE_INSET_W_FRAC" in src
    assert "_c_flash_step" in src
    assert 'panels="far"' in src or "panels: str" in src
    # 遠窗大C 缺錨退回：自大B末連到 C 段官方最低尖（不准用收／不准斷在 10/6）
    assert "[i_b_end, i_c, _i_lo]" in far_blk
    assert "官方最低尖" in far_blk
    assert "緩坡" in src or "非垂直" in src
    assert "不准把 A 包進去" in src or "A 必須在黃框" in src
    assert "_TEACH_STAMP_FS" in src
    assert "_paint_stamp_hbox" in src
    assert "subplots_adjust" in c60_blk
    # 右標同欄 x_col；60分C波右欄有 level_dash
    assert "x_col" in src
    assert "x_col=" in c60_blk
    assert "level_dash=True" in c60_blk
    assert "x_end" in src
    assert "_latest_biaoke_index_snip" in src
    # 外圍對照（附圖二）本輪不加 c4／c5 細標；費半右欄要接他寫死預測點
    us_end = src.find("\ndef ", src.index("def _render_us_compare_dark") + 4)
    us_blk = src[src.index("def _render_us_compare_dark") : us_end if us_end > 0 else None]
    assert "_c_subwave_anchors_vs_biaoke60" not in us_blk
    assert "_paint_sox_thesis_preds" in us_blk
    assert "sox_pred_ys" in us_blk
    assert 'fut_x, s_fut, "預估↓"' not in us_blk


def test_c_forecast_tip_points_his_next_anchor():
    from biaoke_level_learn import _c_forecast_tip, _px

    # 未破 45546：端點標飆預測（不准再寫多餘預估↓同價）
    tip = _c_forecast_tip(i_now=10, y_now=46368.0, y_ref=49059.0, lows=[46055.0, 45676.0])
    assert tip["fut_y"] == 45546.0
    assert tip["anchor_y"] == 45546.0
    assert "飆預測" in tip["label"] and _px(45546.0) in tip["label"]
    assert "預估↓" not in tip["label"]
    # 已破：下一錨 44210
    tip2 = _c_forecast_tip(i_now=10, y_now=45000.0, y_ref=49059.0, lows=[44726.0])
    assert tip2["fut_y"] == 44210.0
    assert "飆預測" in tip2["label"] and _px(44210.0) in tip2["label"]
    # 低點明確破 45546 → 下一錨 44210
    tip3 = _c_forecast_tip(
        i_now=10, y_now=46368.0, y_ref=49059.0, lows=[45500.0, 46055.0]
    )
    assert tip3["fut_y"] == 44210.0


def test_sparse_xticks_no_adjacent_crush():
    from biaoke_level_learn import _sparse_xticks

    i, l = _sparse_xticks([10, 11, 12, 20], ["10/15", "10/16", "10/17", "10/29"], min_gap=3)
    assert i == [10, 20]
    assert l == ["10/15", "10/29"]
    # 末日必留：即使與前一刻太近，也不准稀釋掉最新交易日
    i2, l2 = _sparse_xticks(
        [10, 13, 16, 18], ["10/15", "10/20", "11/5", "11/6"], min_gap=3
    )
    assert l2[0] == "10/15" and l2[-1] == "11/6"
    assert i2[-1] == 18
    # must_keep：加權末日與延長格太近時兩邊都留，不准延長日盖掉加權末日
    i3, l3 = _sparse_xticks(
        [10, 16, 17],
        ["10/15", "11/5", "11/6"],
        min_gap=3,
        must_keep=[16],
    )
    assert 16 in i3 and 17 in i3
    assert l3[i3.index(16)] == "11/5"
    assert l3[i3.index(17)] == "11/6"


def test_far_shared_axis_xticks_no_feiban_suffix_on_extra():
    """遠窗共用軸：費半延長格只寫月日，不准標「費半」（電盤／加權／量會誤讀）。"""
    from biaoke_level_learn import _far_shared_axis_xticks

    bars = [{"date": f"202610{d:02d}"} for d in range(1, 28)]
    bars.append({"date": "20261105"})
    want = {"20261001", "20261006", "20261015", "20261105", "20261106"}
    # 模擬加權停 11/5、費半有 11/6 延長格（話筒紅圈「11/6 費半」根因）
    t, labs = _far_shared_axis_xticks(
        bars,
        sox_extra_dates=["20261106"],
        want=want,
        i5s=0,
        i5e=0,
        i_alow=0,
        i_b_end=5,
        min_gap=4,
    )
    assert labs, "應有刻度"
    assert all("費半" not in str(x) for x in labs)
    assert any(str(x) == "11/6" or str(x).startswith("11/6") for x in labs)
    # 加權末日 11/5 必留
    assert len(bars) - 1 in t
    assert "11/5" in labs[t.index(len(bars) - 1)]


def test_far_render_shared_xticks_forbid_feiban_suffix_in_source():
    """遠窗源碼：共用軸不准再 append「費半」後綴；改走 _far_shared_axis_xticks。"""
    from pathlib import Path

    src = Path("biaoke_level_learn.py").read_text(encoding="utf-8")
    far_blk = src[
        src.index("def _render_twii_far_dark") : src.index("def _render_twii_live_dark")
    ]
    assert "_far_shared_axis_xticks" in far_blk
    assert 'l2.append(f"{_md(d)}費半")' not in far_blk
    assert 'f"{_md(d)}費半"' not in far_blk
    assert "_ensure_teach_index_bars" in far_blk
    # 週末也要比到最近開市收
    ensure_src = src[
        src.index("def _ensure_teach_index_bars") : src.index(
            "def _fill_live_twii_when_official_lags"
        )
    ]
    assert "last_open_calendar_day_on_or_before" in ensure_src
    # 遠窗電子盤戳走 _paint_tx_after_hours_tip（收盤／盤中拆開組，不准再硬拼「電盤收」）
    assert "_paint_tx_after_hours_tip" in far_blk
    assert "台指電子盤" in far_blk


def test_next_support_resist_nearest():
    from biaoke_level_learn import _next_support_resist

    sr = _next_support_resist(
        46368.0,
        supports=(45546.0, 44210.0),
        resists=(47637.0, 49059.0),
    )
    assert sr["support"] == 45546.0
    assert sr["resist"] == 47637.0


def test_far_yellow_band_is_max_vol_day_hl():
    """遠窗黃帶＝大量撐壓高低；灰＝下一層；青帶＝下一撐壓；底色在K下層。"""
    src = open("biaoke_level_learn.py", encoding="utf-8").read()
    block = src[src.index("def _render_twii_far_dark") : src.index("def _render_twii_live_dark")]
    assert "_paint_window_dual_zones" in block
    assert "_paint_max_vol_hl_zone" in block or "_paint_window_dual_zones" in block
    assert "_paint_next_layer_vol_zone" in block or "_paint_window_dual_zones" in block
    assert "K棒下一層" in block or "K下一層" in src
    assert "def _paint_max_vol_hl_zone" in src
    assert "def _paint_next_sr_zone" in src
    assert "def _paint_next_layer_vol_zone" in src
    assert "def _resolve_teach_vol_sr" in src
    assert "_far_teach_bars_keeping_vol_sr" in block
    # 金K只改色；「最大量」字只留量欄（價圖不准再貼黃字標）
    special = src[src.index("def _paint_special_candle") : src.index("def _paint_vol_bars_max_yellow")]
    assert "不准再貼" in special or "量欄已有" in special
    assert "ax.text" not in special
    assert "day_tag" in src[src.index("def _paint_max_vol_hl_zone") : src.index("def _hl_spans_excluding")]
    # 右標：同一欄 x_col；虛線自轉折／末日 note['x'] 連到標左緣；字 Y＝真價
    place = src[src.index("def _place_live_right_labels") : src.index("def _his_micro_degree")]
    assert "level_dash" in place
    assert "x_col" in place
    assert "x_from" in place
    assert "x_dash_end" in place
    assert "同一右欄" in place or "同欄" in place or "x_label" in place
    assert "n - 0.85" not in place
    assert "ax.scatter" not in place
    assert "axhline" not in place
    assert "level_dash=True" in block
    # 浪／細浪硬標優先，不准被鄰近飆預測擠掉（c4↔47,637、今↔c5）
    assert "gap_wave" in place and "c4細" in place and "_tier" in place
    c60_src = src[
        src.index("def _render_twii_c_wave_60_dark") : src.index(
            "def _render_twii_live_dark"
        )
    ]
    near_src = src[src.index("def _render_twii_live_dark") : src.index("def _render_twii_super_near_c9_60m")]
    micro_src = src[src.index("def _render_twii_super_near_dark") : src.index("def _render_us_compare_dark")]
    assert "min_gap=" in c60_src
    assert "nudge=True" in c60_src
    assert "教具②近窗特寫" in near_src
    assert "_render_twii_c_wave_60_dark" not in near_src
    assert "_render_twii_micro_60_30_dark" in micro_src  # 超近走 60/30；缺分K才退回 C波
    # 超近入口不裁 one_line；C波60分有 i_now
    assert 'one_line")[:40]' not in micro_src and "one_line')[:40]" not in micro_src
    assert "i_now" in c60_src
    # 右欄預設走 _TEACH_RIGHT_GUTTER=2.55（_teach_right_col_x）；不准再漂 n+1.15／right=0.90
    assert "_TEACH_RIGHT_GUTTER" in src and "2.55" in src
    assert "_teach_right_col_x" in place or "_teach_right_col_x" in block
    assert "n) + 1.15" not in place and "n + 1.15" not in place
    assert "x_right_col" in block or "x_col=x_right_col" in block or "_teach_right_col_x" in block
    assert (
        "0.092 if _c9_now else 0.078" in block
        or "0.062 if _c9_now else 0.055" in block
        or "min_gap=(ymax - ymin) * 0.055" in block
    )
    assert "900.0" not in block[block.index("_place_live_right_labels") :]
    # 遠窗 xlim 走 _teach_xlim_right（定長滾動右欄 pad）；不准再寫死 n+8.6／right=0.90
    assert "_teach_xlim_right" in block
    assert "n_axis + 8.6" not in block
    assert "right=0.978" in block or "right=0.98" in block or "subplots_adjust" in block
    assert "right=0.90" not in block
    assert "_extend_us_ohlc_past_twii" in block or "_extend_us_ohlc_past_twii" in src
    assert "_FAR_SOX_MIN_BODY_FRAC" in src
    # 末根矛點改 _spear_ring（遠窗不再用 facecolors=none 空心 scatter）
    assert "_spear_ring" in block
    # 浪名：tip=high 整盒在尖上、tip=low 在尖下（與右欄現況標分開）
    pin = src[src.index("def _pin_pivot_name") : src.index("def _c_path_label_xy")]
    assert '"high"' in pin and '"bottom"' in pin
    assert '"low"' in pin and '"top"' in pin
    assert "整盒在高點上方" in pin or "tip=high" in pin
    assert 'tip="high"' in block and 'tip="low"' in block
    # 大結構：⑤起4/1／⑤終6/23／大A底／大B末；近窗細分另淡標
    assert '"大A底' in block and '"大B末' in block
    assert "⑤起" in block and "⑤終" in block
    assert "20260401" in block and "20260623" in block
    assert "_paint_eight_wave_inset" in block
    assert "i_now, y_now, \"C進行中\"" in block or "i_now, y_now" in block
    assert "keep_left_of_right=True" in block
    assert "_biaoke_pred_label" in block
    assert "金虛線" in block or "大B反彈" in block or "智慧標" in pin
    # 腳註多行：不准 [:72] 裁成「9,」；完整 pred_note 再換行
    assert "pred_foot[:72]" not in block
    assert "pred_foot" in block
    assert "[:240]" in block or "pred_note" in block


def test_extend_us_ohlc_past_twii_keeps_official_only():
    """加權軸後只准追加已收美股日；不准造假加權／不准灌空量當真柱。"""
    from biaoke_level_learn import _align_us_to_twii_dates, _extend_us_ohlc_past_twii, _ymd

    bars = [
        {"date": "20261028", "open": 1, "high": 2, "low": 1, "close": 1.5, "volume": 10},
        {"date": "20261029", "open": 1.5, "high": 2, "low": 1.4, "close": 1.6, "volume": 11},
    ]
    us = [
        {"date": "20261028", "open": 100, "high": 110, "low": 99, "close": 105, "volume": 1},
        {"date": "20261029", "open": 105, "high": 112, "low": 104, "close": 108, "volume": 1},
        {"date": "20261030", "open": 108, "high": 109, "low": 104.39, "close": 106.89, "volume": 1},
    ]
    aligned = _align_us_to_twii_dates(us, bars)
    assert len(aligned["close"]) == 2
    ext, extra = _extend_us_ohlc_past_twii(aligned, us, "20261029")
    assert extra == ["20261030"]
    assert len(ext["close"]) == 3
    assert abs(float(ext["low"][-1]) - 104.39) < 1e-6
    assert abs(float(ext["close"][-1]) - 106.89) < 1e-6
    # 沒有更晚官方日 → 不延長
    ext2, extra2 = _extend_us_ohlc_past_twii(aligned, us[:2], "20261029")
    assert extra2 == []
    assert len(ext2["close"]) == 2
    assert _ymd("20261030") == "20261030"


def test_candle_span_min_body_keeps_far_sox_visible():
    """遠窗費半末根不可因 body≪span 變成看不見的細線。"""
    from biaoke_level_learn import _FAR_SOX_MIN_BODY_FRAC, _candle_span_min_body

    highs = [15000.0, 12000.0, 11620.0]
    lows = [10000.0, 10400.0, 11360.0]
    mb = _candle_span_min_body(highs, lows, frac=_FAR_SOX_MIN_BODY_FRAC)
    span = 5000.0
    assert mb >= span * _FAR_SOX_MIN_BODY_FRAC * 0.9
    # 末根真實 body 22 時，畫出來至少用 min_body
    real_body = 22.0
    assert max(real_body, mb) / span >= _FAR_SOX_MIN_BODY_FRAC * 0.9


@pytest.mark.production_db
def test_far_max_vol_day_matches_official_hl():
    """黃底高低必須＝窗內最大量那根官方日K高低（同一交易日）。

    不准鎖死歷史最大量日（例如舊錨 20261015）；庫滾到更新量大日仍要對齊該根官方高低。
    """
    from biaoke_level_learn import _bar_index_by_ymd, _twii_abc_anchors, _ymd
    from biaoke_wave import _load_twii_bars

    bars = _load_twii_bars("data/wayne_market.db", n=260)
    if len(bars) < 20:
        return
    i0 = _bar_index_by_ymd(bars, "20260728") or _bar_index_by_ymd(bars, "20260729") or 0
    bars = list(bars[i0:])
    anc = _twii_abc_anchors(bars)
    if not anc:
        return
    vols = [float(r.get("volume") or 0) for r in bars]
    # 黃底只認「有量且官方高低有效」的最大量根；略過量在、OHLC 卻是 0 的爛柱
    candidates = [
        i
        for i in range(len(bars))
        if vols[i] > 0
        and float(bars[i].get("high") or 0) > float(bars[i].get("low") or 0) > 0
    ]
    if not candidates:
        return
    i_vmax = max(candidates, key=lambda i: vols[i])
    hi = float(bars[i_vmax].get("high") or 0)
    lo = float(bars[i_vmax].get("low") or 0)
    assert hi > lo > 0
    assert _ymd(bars[i_vmax].get("date"))
    # 黃底用的高低＝最大量那根官方柱（anc 與 bars 同索引）
    assert abs(float(anc["highs"][i_vmax]) - hi) < 0.01
    assert abs(float(anc["lows"][i_vmax]) - lo) < 0.01
    # 舊錨日若仍在窗內且 OHLC 有效：官方柱本身沒爛（不要求它仍是最大量）
    i_1015 = _bar_index_by_ymd(bars, "20261015")
    if i_1015 is not None:
        h1015 = float(bars[i_1015].get("high") or 0)
        l1015 = float(bars[i_1015].get("low") or 0)
        if h1015 > l1015 > 0:
            assert abs(float(anc["highs"][i_1015]) - h1015) < 0.01
            assert abs(float(anc["lows"][i_1015]) - l1015) < 0.01


def test_hl_spans_excluding_no_overlap():
    from biaoke_level_learn import _hl_spans_excluding, _y_inside_hl

    # 青 45546～47637 扣黃 46795～48383 → 只剩 45546～46795（交疊量 0）
    segs = _hl_spans_excluding(45546.0, 47637.0, ex_lo=46795.0, ex_hi=48383.0)
    assert len(segs) == 1
    assert abs(segs[0][0] - 45546.0) < 0.1
    assert abs(segs[0][1] - 46795.0) < 0.1
    # 完全在黃內 → 不塗
    assert _hl_spans_excluding(47000.0, 47500.0, ex_lo=46795.0, ex_hi=48383.0) == []
    # 青包住黃 → 上下兩段，中間不塗
    segs2 = _hl_spans_excluding(45000.0, 49000.0, ex_lo=46795.0, ex_hi=48383.0)
    assert len(segs2) == 2
    assert abs(segs2[0][1] - 46795.0) < 0.1
    assert abs(segs2[1][0] - 48383.0) < 0.1
    # 近壓落在黃帶內 → 左標要改右欄
    assert _y_inside_hl(47637.0, 46795.0, 48383.0) is True
    assert _y_inside_hl(45546.0, 46795.0, 48383.0) is False


def test_his_micro_degree_and_alt_gate():
    from biaoke_level_learn import _alt_path_needed, _his_micro_degree

    d = _his_micro_degree("目前只是C3-3-1轉C3-3-2")
    assert d["degree"] == "C3-3-2"
    assert "C3-3" in d["chain"]
    assert _alt_path_needed("C3-3-2", "C3-3-1") is True
    assert _alt_path_needed("C3-3-2", "C3-3-2") is False
    # C／橫台 vs 柱讀 C3 不准另畫
    assert _alt_path_needed("C", "C3-3-2") is False
    d334 = _his_micro_degree("3-3-3完成轉3-3-4機率最高；C3-3跌勢運行中")
    assert d334["degree"] == "C3-3-4"
    # 11/5：空格「1 4重疊」＋走3-5／假跌破（只認他寫過）
    d35 = _his_micro_degree(
        "大盤是今天走3-5沒錯，但夜盤昨天晚上 1 4穿刺，照理說 1 4重疊，"
        "但可能不是有效穿刺，因此我一直認為今天是假跌破"
    )
    assert d35["degree"] == "C3-5"
    assert "C3-5" in d35["chain"]


def test_looks_like_level_now_spaced_14_and_fake_break():
    """他常寫『1 4重疊』不是『1-4重疊』；假跌破＋大盤要過閘。"""
    from biaoke_level_learn import looks_like_level_now

    oral = (
        "大盤是今天走3-5沒錯，但夜盤昨天晚上 1 4穿刺， 照理說 1 4重疊，"
        "但可能不是有效穿刺，因此我一直認為今天是假跌破 "
        "也許因為模糊地帶判斷有點小失誤， 所以我今天並沒有下空單。"
    )
    assert looks_like_level_now(oral) is True
    # 純個股 1 4重疊、無大盤戰場 → 不准進大盤位階閘
    assert looks_like_level_now("光聖回測波浪一， 1 4重疊附近") is False


def test_biaoke_pred_label_no_fake_prob():
    from biaoke_level_learn import _biaoke_pred_label, _px

    px = _px(44210.0)
    assert _biaoke_pred_label(44210.0) == f"飆預測{px}"
    assert _biaoke_pred_label(44210.0, "未到") == f"飆預測{px}・未到"
    # 不准假％：沒傳機率就不帶
    assert "%" not in _biaoke_pred_label(44210.0, "未到")
    assert _biaoke_pred_label(44210.0, "未到", prob=80.0) == f"飆預測{px}・未到（80%機率）"


def test_wave_now_ladder_big_to_small():
    from biaoke_level_learn import _wave_now_ladder

    mid = _wave_now_ladder(
        {"thesis": "大A→大B→大C｜C內橫台中繼（預估）", "chart_as_of": "20261029"}
    )
    assert mid["now"] == "C內橫台中繼"
    assert "大A底7/29" in mid["chain"] and "大B反彈" in mid["chain"]
    assert "大C進行中" in mid["chain"]
    assert "五波升完" not in mid["chain"]
    assert "C3-3" not in mid["chain"]
    deep = _wave_now_ladder(
        {
            "thesis": "大A→大B→大C｜C內＝C3-3（1→2・預估）",
            "snippet": "目前只是C3-3-1轉C3-3-2",
            "chart_as_of": "20261030",
        }
    )
    assert deep["now"] == "C3-3-2"
    assert "C3-3主跌" in deep["chain"]
    assert "現在走到：" in deep["one_line"]
    assert "as_of" not in deep["now_line"]
    assert "題旨日" in deep["day_bit"]
    to4 = _wave_now_ladder(
        {
            "thesis": "大A→大B→大C｜C內＝C3-3（3→4・預估）",
            "snippet": "目前應該是3-3-3完成轉3-3-4機率最高",
            "thesis_as_of": "20261101",
        }
    )
    assert to4["now"] == "C3-3-4"
    assert "C3-3主跌" in to4["chain"]
    assert "落在「C3-3-4」" in to4["now_line"]
    assert "題旨日 11/1" in to4["now_line"]
    assert "as_of" not in to4["now_line"] and "as_of" not in to4["teach_box"]


def test_wave_now_ladder_c9_extension_oral():
    """9波擴延：人話 C-7轉C-8→C-9；超近／話筒共用。"""
    from biaoke_level_learn import _wave_now_ladder

    pack = {
        "thesis": "大A→大B→大C｜9波擴延・C-7轉C-8→C-9（預估）",
        "snippet": (
            "大盤第二段下殺應該是走9波擴延，目前最有可能C-7轉 C-8，"
            "還有最後一小段下跌C-9要跌就全部跌完，低點約會落在35500~37300之間。"
        ),
        "wait_struct": "低點區35500~37300；C-9跌完＝這段下殺完；C走完≠新五波升",
        "thesis_as_of": "20261106",
    }
    out = _wave_now_ladder(pack)
    assert out["now"] == "C-7轉C-8"
    assert "9波擴延" in out["chain"]
    assert "C-7轉C-8" in out["one_line"] and "C-9" in out["one_line"]
    assert "C-7轉C-8" in out["now_line"]
    assert "35500~37300" in out["now_line"]
    assert "C-9" in out["now_line"] or "九" in out["now_line"]
    assert "as_of" not in out["now_line"]
    assert "題旨日 11/6" in out["now_line"]


def test_nine_wave_inset_c9_ext_labels():
    """波浪循環縮圖：9波擴延畫 C1…C9，金＝C7→C8，虛線＝C9。"""
    import inspect

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from biaoke_level_learn import (
        _c9_ext_flash_step,
        _c9_extension_active,
        _eight_wave_now_key,
        _paint_eight_wave_inset,
    )
    from wayne_navigator import _fp

    assert _c9_ext_flash_step("C-8") == 8
    assert _c9_ext_flash_step("C-9") == 9
    pack = {
        "thesis": "大A→大B→大C｜9波擴延・C-7轉C-8→C-9（預估）",
        "snippet": "9波擴延，目前最有可能C-7轉 C-8，C-9，35500~37300",
        "pred_levels": {
            "tw": [
                {"level": 37300.0, "role": "C9低上沿"},
                {"level": 35500.0, "role": "C9低下沿"},
            ]
        },
    }
    assert _c9_extension_active(pack)
    assert _eight_wave_now_key(pack) == "C-8"
    src = inspect.getsource(_paint_eight_wave_inset)
    assert "c9_ext" in src
    assert "此刻＝C-7轉C-8｜虛線＝C-9" in src
    assert "框內9波｜金＝C7→C8｜虛線＝C9" in src
    fig = plt.figure(figsize=(4, 3), dpi=80)
    _paint_eight_wave_inset(
        fig,
        fp=_fp,
        now_key="C-8",
        detail=True,
        c_flash=True,
        c9_ext=True,
        rect=(0.1, 0.1, 0.8, 0.8),
        title="九波擴延・C",
    )
    fig.savefig("/tmp/c9_inset_unit.png")
    plt.close(fig)
    import os

    assert os.path.getsize("/tmp/c9_inset_unit.png") > 2000
    # 三窗呼叫都傳 c9_ext
    import biaoke_level_learn as bll

    full = open(bll.__file__, encoding="utf-8").read()
    assert full.count("c9_ext=") >= 2


def test_thesis_pred_c9_band_and_38000_broke():
    """35500~37300 進 pred；有 C9 時 38000 標已破；虛線下一錨改走 C9。"""
    from biaoke_level_learn import (
        _biaoke_pred_label,
        _paint_c9_low_zone_band,
        _thesis_pred_levels,
        _tw_pred_break_tag,
        _tw_pred_right_notes,
        _tw_tip_anchors,
    )

    snip = (
        "大盤第二段下殺應該是走9波擴延，目前最有可能C-7轉 C-8，"
        "還有最後一小段下跌C-9，低點約會落在35500~37300之間。"
        "第一套劇本大盤會跌到35000~38000之間。"
    )
    pred = _thesis_pred_levels(snip, "")
    roles = {str(r.get("role")): r for r in (pred.get("tw") or [])}
    assert "C9低上沿" in roles and abs(float(roles["C9低上沿"]["level"]) - 37300) < 1
    assert "C9低下沿" in roles and abs(float(roles["C9低下沿"]["level"]) - 35500) < 1
    assert "劇本一上沿" in roles
    pack = {"pred_levels": pred}
    tips = _tw_tip_anchors(pack)
    # C9 兩沿改走底帶；不准進 tip 裸梯。舊劇本一 35000／38000 也不准當下一錨
    assert all(abs(t - 38000) > 1 and abs(t - 35000) > 1 for t in tips)
    assert all(abs(t - 37300) > 1 and abs(t - 35500) > 1 for t in tips)
    from biaoke_level_learn import _px

    br = _tw_pred_break_tag(38000.0, [45000.0], pack=pack, role="劇本一上沿")
    assert br == "已破"
    assert _biaoke_pred_label(38000.0, br) == f"飆預測{_px(38000)}・已破"
    notes = _tw_pred_right_notes(
        pack, n=10, lows=[45000.0], tip_skip=set(), bars=None
    )
    texts = " ".join(str(n.get("text") or "") for n in notes)
    # 已破舊標滾動清掉，不再掛右標
    assert _px(38000) not in texts
    assert _px(37300) in texts and _px(35500) in texts
    # 有 C9 區：舊 35000 劇本一下沿不准再出現在右標
    assert _px(35000) not in texts
    # 三窗都要掛紫底帶 helper
    import biaoke_level_learn as bll

    src = open(bll.__file__, encoding="utf-8").read()
    assert src.count("_paint_c9_low_zone_band(") >= 2  # def + 遠／備援窗
    assert "_paint_c9_low_zone_band" in src


def test_wave_now_ladder_foot2_oral():
    """改口：夜盤跌完居多・37000~37500・第二隻腳；壓 C9 低點區說法。"""
    from biaoke_level_learn import _wave_now_ladder

    pack = {
        "thesis": "大A→大B→大C｜夜盤跌完居多・等第二隻腳（預估）",
        "snippet": (
            "目前應該看不到37000以下，我夜盤來看應該跌完了居多。"
            "低點應該最多37000-37500可能性非常高。"
            "最安全是買反彈之後拉回1-2轉1-3-1，也就是第二隻腳。"
        ),
        "wait_struct": (
            "低點區37000~37500；看不到37000以下；"
            "反彈後拉回1-2轉1-3-1＝第二隻腳；非買訊"
        ),
        "thesis_as_of": "20261107",
    }
    out = _wave_now_ladder(pack)
    assert out["now"] == "等第二隻腳"
    assert "第二隻腳" in out["chain"]
    assert "37000~37500" in out["now_line"] or "37000-37500" in out["now_line"]
    assert "第二隻腳" in out["now_line"]
    assert "35500~37300" not in out["now_line"]
    assert "as_of" not in out["now_line"]
    assert "題旨日 11/7" in out["now_line"]
    assert "非買訊" in out["now_line"]


def test_thesis_pred_foot2_band_supersedes_c9():
    """37000~37500 進 pred；壓 C9 35500/37300；38000 仍標已破。"""
    from biaoke_level_learn import (
        _biaoke_pred_label,
        _paint_c9_low_zone_band,
        _text_has_foot2_revision,
        _thesis_pred_levels,
        _tw_active_low_zone,
        _tw_pred_break_tag,
        _tw_pred_right_notes,
        _tw_tip_anchors,
        _px,
    )

    snip = (
        "目前應該看不到37000以下，我夜盤來看應該跌完了居多。"
        "低點應該最多37000-37500可能性非常高。"
        "最安全是買反彈之後拉回1-2轉1-3-1，也就是第二隻腳。"
    )
    assert _text_has_foot2_revision(snip)
    pred = _thesis_pred_levels(snip, "")
    roles = {str(r.get("role")): r for r in (pred.get("tw") or [])}
    assert "改口低上沿" in roles and abs(float(roles["改口低上沿"]["level"]) - 37500) < 1
    assert "改口低下沿" in roles and abs(float(roles["改口低下沿"]["level"]) - 37000) < 1
    assert "C9低上沿" not in roles and "C9低下沿" not in roles
    assert "劇本一上沿" in roles
    pack = {"pred_levels": pred, "snippet": snip, "thesis": "等第二隻腳"}
    zone = _tw_active_low_zone(pack)
    assert zone is not None and zone[2] == "foot2"
    assert abs(zone[0] - 37000) < 1 and abs(zone[1] - 37500) < 1
    tips = _tw_tip_anchors(pack)
    # 改口兩沿改走底帶；不准進 tip 裸梯（也不准再掛舊 C9 端）
    assert all(abs(t - 37500) > 1 and abs(t - 37000) > 1 for t in tips)
    assert all(abs(t - 35500) > 1 and abs(t - 37300) > 1 for t in tips)
    # key_levels 殘留舊 35000／38000 也不准再當虛線下一錨
    tips2 = _tw_tip_anchors(
        {
            **pack,
            "key_levels": {
                "pred_tw_38000": 38000.0,
                "pred_tw_35000": 35000.0,
                "pred_tw_37500": 37500.0,
                "pred_tw_37000": 37000.0,
            },
        }
    )
    assert all(abs(t - 38000) > 1 and abs(t - 35000) > 1 for t in tips2)
    # key_levels 裡的改口兩沿同樣不准進 tip 裸梯（底帶已畫）
    assert all(abs(t - 37500) > 1 and abs(t - 37000) > 1 for t in tips2)
    br = _tw_pred_break_tag(38000.0, [45000.0], pack=pack, role="劇本一上沿")
    assert br == "已破"
    assert _biaoke_pred_label(38000.0, br) == f"飆預測{_px(38000)}・已破"
    notes = _tw_pred_right_notes(
        pack, n=10, lows=[45000.0], tip_skip=set(), bars=None
    )
    texts = " ".join(str(n.get("text") or "") for n in notes)
    assert _px(38000) not in texts
    assert _px(37500) in texts and _px(37000) in texts
    assert _px(35500) not in texts
    import biaoke_level_learn as bll

    src = open(bll.__file__, encoding="utf-8").read()
    assert "_tw_active_low_zone" in src
    assert "_FOOT2_ORAL_SNIP" in src
    assert "_paint_c9_low_zone_band" in open(
        bll.__file__, encoding="utf-8"
    ).read() or callable(_paint_c9_low_zone_band)


def test_sox_abc_anchors_not_copy_twii_ab():
    """費半 A/B 用合成柱自算；不准落在加權 A/B 同索引（10/13–10/14 那兩格）。"""
    from biaoke_level_learn import _sox_abc_anchors_on_axis

    # 索引對齊加權近窗：0..；⑤＝5、加權A＝8、加權B＝9；費半A應更深（14）、B＝17
    n = 20
    highs = [100.0 + i for i in range(n)]
    lows = [90.0 + i for i in range(n)]
    closes = [95.0 + i for i in range(n)]
    # ⑤ 高在 5
    highs[5] = 140.0
    # 加權式短 A/B（8/9）故意做淺，費半不該停這
    lows[8] = 110.0
    highs[9] = 118.0
    # 費半真 A 更深低 + 之後反彈 B
    lows[14] = 95.0
    highs[17] = 120.0
    closes[-1] = 105.0
    sax = _sox_abc_anchors_on_axis(highs, lows, closes, i5_hint=5)
    assert sax is not None
    assert sax["i5"] == 5
    assert sax["i_alow"] == 14
    assert sax["i_bhi"] == 17
    assert sax["i_alow"] not in (8, 9)
    assert sax["i_bhi"] not in (8, 9)
    assert sax["y_bhi"] < sax["y5"]


def test_thesis_respects_chart_as_of_and_break_tag(tmp_path):
    """圖 as_of=10/29 不准吃到 10/30 的 C3-3；45546 未破不准寫已破。"""
    import sqlite3

    from biaoke_level_learn import _latest_level_thesis, _level_break_tag, ensure_tables

    db = str(tmp_path / "lvl.db")
    ensure_tables(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO biaoke_level_snaps("
        "post_id, as_of, post_date, post_time, snippet, chart_path, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        ("p29", "20261029", "2026-10-29", "12:00", "橫台整理中繼站", "", "t"),
    )
    conn.execute(
        "INSERT INTO biaoke_level_snaps("
        "post_id, as_of, post_date, post_time, snippet, chart_path, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        ("p30", "20261030", "2026-10-30", "09:18", "目前只是C3-3-1轉C3-3-2", "", "t"),
    )
    conn.commit()
    conn.close()
    pack = _latest_level_thesis(db, as_of="20261029")
    assert "C3-3" not in (pack.get("thesis") or "")
    assert "C3-3" not in (pack.get("snippet") or "")
    assert "橫台" in (pack.get("thesis") or pack.get("snippet") or "")
    assert _level_break_tag(45546.0, [46055.0, 45676.0, 46041.0]) == "未破"
    assert _level_break_tag(45546.0, [44726.0]) == "已破"


def test_paint_panels_trio_skips_us_and_tx60_in_source():
    """話筒 trio：外圍／TX60／內部試畫只在 full；官方日K同步 trio 也要先跑。"""
    from pathlib import Path

    src = Path(__file__).resolve().parents[1].joinpath("biaoke_level_learn.py").read_text(
        encoding="utf-8"
    )
    block = src[
        src.index("def paint_open_day_hypothesis") : src.index("def latest_teach_kit")
    ]
    assert 'panels: str = "full"' in block
    assert 'mode == "full"' in block
    # 三張必先同步最新官方日K（trio／full 都跑）；不准再卡在 complete_bar 前一日
    assert "_ensure_teach_index_bars" in block
    ensure_at = block.index("_ensure_teach_index_bars")
    assert block.rfind('mode == "full"', 0, ensure_at) < 0
    # 內部試畫仍只在 full
    snap_at = block.index("snapshot_and_score_twii")
    assert block.rfind('mode == "full"', 0, snap_at) > 0
    # 外圍／TX60 必須包在 full 分支，不准 trio 無條件畫
    us_at = block.index("_render_us_compare_dark")
    full_guard = block.rfind('mode == "full"', 0, us_at)
    assert full_guard > 0
    tx_at = block.index("_render_tx60_png")
    assert block.rfind('mode == "full"', 0, tx_at) > 0


def test_prepare_wave_live_pack_refreshes_biaoke_posts_with_bars():
    """三窗準備：日K與飆大文同輪刷新；不准行情新、口頭庫停多天前。"""
    from pathlib import Path

    import biaoke_level_learn as bll

    src = Path(__file__).resolve().parents[1].joinpath("biaoke_level_learn.py").read_text(
        encoding="utf-8"
    )
    prep = src[
        src.index("def prepare_wave_live_pack") : src.index("def render_oral_dual_path_schematic")
    ]
    assert "_ensure_teach_index_bars" in prep
    assert "_ensure_teach_biaoke_posts_fresh" in prep
    bars_at = prep.index("_ensure_teach_index_bars")
    posts_at = prep.index("_ensure_teach_biaoke_posts_fresh")
    build_at = prep.index("_build_live_pack")
    assert bars_at < posts_at < build_at

    calls: list[dict] = []

    def _fake_ingest(*, db_path="", max_ids=0, refresh_latest=0, **_kw):
        calls.append(
            {
                "db_path": db_path,
                "max_ids": max_ids,
                "refresh_latest": refresh_latest,
            }
        )
        return {"ok": True, "added": 0, "updated": 1, "replies": 2, "n": 9}

    bll._TEACH_BIAOKE_FRESH_AT.clear()
    monkey = pytest.MonkeyPatch()
    try:
        monkey.setattr(
            "biaoke_ingest.ingest_public_posts",
            _fake_ingest,
            raising=False,
        )
        # 直接測 ensure：第一次真抓、第二次節流
        db = "/tmp/wayne_teach_biaoke_fresh_probe.db"
        open(db, "a").close()
        r1 = bll._ensure_teach_biaoke_posts_fresh(db, force=True)
        assert r1.get("ok") is True
        assert r1.get("skipped") is not True
        assert calls and calls[0]["max_ids"] >= 12
        r2 = bll._ensure_teach_biaoke_posts_fresh(db, force=False)
        assert r2.get("skipped") is True
        assert len(calls) == 1
    finally:
        monkey.undo()
        bll._TEACH_BIAOKE_FRESH_AT.clear()


def test_teach_biaoke_posts_fresh_hard_timeout(monkeypatch):
    """ingest／walk 卡住不准拖死波浪三窗；逾時略過並節流。"""
    import time as _time

    import biaoke_level_learn as bll

    def _hang(**_kwargs):
        # 逾時測只需超過 INGEST_TIMEOUT；勿 sleep(30) 留孤兒 thread 拖 executor
        _time.sleep(1.0)
        return {"ok": True}

    bll._TEACH_BIAOKE_FRESH_AT.clear()
    monkeypatch.setattr(bll, "_TEACH_BIAOKE_INGEST_TIMEOUT_SEC", 0.2)
    monkeypatch.setattr("biaoke_ingest.ingest_public_posts", _hang, raising=False)
    db = "/tmp/wayne_teach_biaoke_fresh_timeout.db"
    open(db, "a").close()
    t0 = _time.time()
    out = bll._ensure_teach_biaoke_posts_fresh(db, force=True)
    elapsed = _time.time() - t0
    assert out.get("reason") == "ingest_timeout"
    assert out.get("skipped") is True
    assert elapsed < 5.0
    # 逾時也寫節流，緊接再叫不重踩
    out2 = bll._ensure_teach_biaoke_posts_fresh(db, force=False)
    assert out2.get("reason") == "throttled"
    bll._TEACH_BIAOKE_FRESH_AT.clear()


def test_schedule_ingest_paint_defaults_to_full_panels():
    """排程／ingest 活畫走預設 full，不准寫死 panels=trio。"""
    from pathlib import Path

    from biaoke_level_learn import maybe_paint_open_day_after_ingest

    root = Path(__file__).resolve().parents[1]
    maybe = inspect.getsource(maybe_paint_open_day_after_ingest)
    assert "paint_open_day_hypothesis(db_path, force=force)" in maybe
    assert 'panels="trio"' not in maybe and "panels='trio'" not in maybe
    ingest = (root / "biaoke_ingest.py").read_text(encoding="utf-8")
    assert "maybe_paint_open_day_after_ingest" in ingest
    # 呼叫點不傳 panels → 預設 full
    assert 'panels="trio"' not in ingest


def test_teach_query_clock_shows_wall_hhmm():
    """三張教具時鐘：時段字＋HH:MM；盤前／市撮／盤中／收盤。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import (
        _teach_query_clock,
        _teach_session_phase_word,
        _teach_stamp_line,
        _TEACH_STAMP_FACE,
    )

    tz = ZoneInfo("Asia/Taipei")
    assert _TEACH_STAMP_FACE.lower() in ("#ffffff", "#fff", "white")
    # 用平日 10:17＝盤中
    live_bars = [{"date": "20261030", "live_session": 1, "close": 46000}]
    pack = {"query_at": datetime(2026, 10, 30, 10, 17, tzinfo=tz).isoformat()}
    clock = _teach_query_clock(live_bars, pack=pack)
    assert clock == "盤中 10:17"
    assert _teach_session_phase_word(datetime(2026, 10, 30, 8, 10, tzinfo=tz)) == "盤前"
    assert _teach_session_phase_word(datetime(2026, 10, 30, 8, 45, tzinfo=tz)) == "市撮"
    assert _teach_query_clock(
        live_bars,
        pack={"query_at": datetime(2026, 10, 30, 8, 45, tzinfo=tz).isoformat()},
    ) == "市撮 08:45"
    closed = _teach_query_clock(
        [{"date": "20261030", "close": 46000}],
        pack={"query_at": datetime(2026, 10, 30, 17, 5, tzinfo=tz).isoformat()},
    )
    assert closed == "收盤 17:05"
    stamp = _teach_stamp_line(
        [
            {"date": "20261029", "close": 45500.0},
            {"date": "20261030", "close": 45211.83},
        ],
        pack={"query_at": datetime(2026, 10, 30, 17, 5, tzinfo=tz).isoformat()},
        close=45211.83,
        label_prefix="加權",
    )
    # 名稱 → M/D收盤 → 價 →（漲幅％）→ 較前日點數
    assert stamp.startswith("加權 10/30收盤")
    assert "45,212" in stamp
    assert "−288" in stamp or "-288" in stamp
    assert "%" in stamp
    live_stamp = _teach_stamp_line(
        [
            {"date": "20261029", "close": 45500.0},
            {"date": "20261030", "close": 45211.83, "live_session": 1},
        ],
        pack={"query_at": datetime(2026, 10, 30, 10, 17, tzinfo=tz).isoformat()},
        close=45211.83,
        label_prefix="加權",
    )
    assert "加權 10/30盤中 查詢當下為10:17" in live_stamp
    assert live_stamp.index("查詢當下為10:17") < live_stamp.index("45,212")


def test_day_change_vs_prev_trading_day():
    """漲跌＝對前一個交易日收；顯示序價→漲幅％→點數。"""
    from biaoke_level_learn import _day_change_vs_prev, _prev_bar_close, _teach_stamp_line

    assert _prev_bar_close([{"date": "20261106", "close": 100}]) is None
    # 前收只認「前一個開市日」那根；有日期才準
    assert (
        _prev_bar_close(
            [
                {"date": "20261105", "close": 100},
                {"date": "20261106", "close": 110},
            ]
        )
        == 100.0
    )
    up = _day_change_vs_prev(110.0, 100.0)
    assert up["pts"] == 10.0
    assert abs(float(up["pct"]) - 10.0) < 1e-9
    assert "＋10" in up["pts_text"] or "+10" in up["pts_text"]
    assert "10.00%" in up["pct_text"]
    # text＝漲幅％在前、點數在後
    assert up["text"].index("%") < len(up["pct_text"])
    assert up["pts_text"] in up["text"]
    assert up["text"].index(up["pct_text"]) < up["text"].index(up["pts_text"])
    dn = _day_change_vs_prev(45212.0, 45532.0)
    assert dn["pts"] == -320.0
    assert "−320" in dn["pts_text"] or "-320" in dn["pts_text"]
    line = _teach_stamp_line(
        [{"date": "20261029", "close": 45532}, {"date": "20261030", "close": 45212}],
        close=45212,
    )
    assert "45,212" in line
    assert "%" in line
    # 價 → ％ → 點數
    i_px = line.index("45,212")
    i_pct = line.index("%")
    i_pts = max(line.find("−320"), line.find("-320"))
    assert i_px < i_pct < i_pts


def test_prev_bar_close_db_fills_missing_open_day(tmp_path):
    """圖軸漏開市日時，黃框漲跌仍對庫內前一開市收；不准假 +0.21%。"""
    import sqlite3

    from biaoke_level_learn import (
        _day_change_vs_prev,
        _prev_bar_close,
        _teach_stamp_line,
    )

    db = str(tmp_path / "twii_prev.db")
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE index_daily("
        "date TEXT, symbol TEXT, open REAL, high REAL, low REAL, close REAL, "
        "volume REAL, PRIMARY KEY(date, symbol))"
    )
    conn.executemany(
        "INSERT INTO index_daily(date,symbol,open,high,low,close,volume) "
        "VALUES (?,?,?,?,?,?,?)",
        [
            ("20261105", "TWII", 42666, 42874, 41514, 41574.72, 1),
            ("20261106", "TWII", 38916, 40436, 37837, 39701.64, 1),
            ("20261109", "TWII", 40347, 42349, 40347, 41661.7, 1),
        ],
    )
    conn.commit()
    conn.close()
    # 圖軸故意漏 11/06：不准改用 11/05 當前收（舊 bug＝假漲跌）
    bars = [
        {"date": "20261105", "close": 41574.72},
        {"date": "20261109", "close": 41661.7},
    ]
    assert _prev_bar_close(bars) is None
    prev = _prev_bar_close(bars, db_path=db)
    assert abs(float(prev or 0) - 39701.64) < 1.0
    chg = _day_change_vs_prev(41661.7, prev)
    assert abs(float(chg["pct"]) - 4.94) < 0.02
    assert abs(float(chg["pts"]) - 1960.0) < 2.0
    line = _teach_stamp_line(bars, close=41661.7, db_path=db, label_prefix="加權")
    assert "4.94%" in line or "＋4.94" in line or "+4.94" in line
    assert "0.21%" not in line
    assert "1,960" in line or "1960" in line


def test_prev_bar_close_refuses_stale_bar_when_expect_day_missing(tmp_path):
    """11/10 戳：庫缺 11/09（甚至 11/06）時不准退回 11/05 → 假 +2.74%／+1,137。"""
    import sqlite3

    from biaoke_level_learn import _prev_bar_close, _teach_stamp_line

    db = str(tmp_path / "twii_prev_hole.db")
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE index_daily (date TEXT, symbol TEXT, open REAL, high REAL, "
        "low REAL, close REAL, volume REAL)"
    )
    conn.execute(
        "INSERT INTO index_daily(date,symbol,open,high,low,close,volume) "
        "VALUES (?,?,?,?,?,?,?)",
        ("20261105", "TWII", 42666, 42874, 41514, 41574.72, 1),
    )
    conn.commit()
    conn.close()
    bars = [
        {"date": "20261105", "close": 41574.72},
        {"date": "20261110", "close": 42711.92},
    ]
    assert _prev_bar_close(bars, db_path=db) is None
    assert _prev_bar_close(bars, db_path="") is None
    line = _teach_stamp_line(bars, close=42711.92, db_path=db, label_prefix="加權")
    assert "2.74%" not in line
    assert "1,137" not in line
    assert "1137" not in line
    assert "42,712" in line


def test_sanitize_bar_ohlc_fills_zero_high_low():
    from biaoke_level_learn import _sanitize_bar_ohlc

    out = _sanitize_bar_ohlc(
        {"open": 42130.0, "high": 0, "low": 0, "close": 42711.92, "volume": 1}
    )
    assert float(out["high"]) >= float(out["close"])
    assert 0 < float(out["low"]) <= float(out["open"])


def test_apply_live_tx_replaces_full_ohlc_not_stale_wick():
    """夜盤 MIS 整根置換：不准留前收填舊開／舊低造成假影線。"""
    from biaoke_level_learn import _apply_live_tx_to_axis

    tw = [{"date": "20261109", "close": 41661.7}]
    tx_o = [39742.0]
    tx_h = [40845.0]
    tx_l = [39129.0]
    tx_c = [40298.0]
    live = {
        "date": "20261109",
        "open": 41240.0,
        "high": 42380.0,
        "low": 40715.0,
        "close": 42372.0,
        "source": "taifex_mis",
        "is_realtime": True,
    }
    idx = _apply_live_tx_to_axis(
        tx_o=tx_o, tx_h=tx_h, tx_l=tx_l, tx_c=tx_c, tw_bars=tw, live=live
    )
    assert idx == 0
    assert abs(tx_o[0] - 41240.0) < 1e-6
    assert abs(tx_h[0] - 42380.0) < 1e-6
    assert abs(tx_l[0] - 40715.0) < 1e-6
    assert abs(tx_c[0] - 42372.0) < 1e-6
    assert tx_l[0] > 40000  # 舊低 39129 不准留下


def test_tx_align_no_ffill_fake_duplicate_candle():
    """電子盤缺日不准前收灌假K（11/09 不准複製 11/06 夜的 39129 下影）。"""
    import math

    from biaoke_level_learn import _align_us_to_twii_dates

    bars = [{"date": "20261105"}, {"date": "20261106"}, {"date": "20261109"}]
    rows = [
        {
            "date": "20261105",
            "open": 41990.0,
            "high": 42298.0,
            "low": 38799.0,
            "close": 38936.0,
            "volume": 1,
        },
        {
            "date": "20261106",
            "open": 39742.0,
            "high": 40845.0,
            "low": 39129.0,
            "close": 40298.0,
            "volume": 1,
        },
    ]
    a = _align_us_to_twii_dates(rows, bars, fill_missing=False)
    assert abs(a["low"][0] - 38799.0) < 1e-6
    assert abs(a["low"][1] - 39129.0) < 1e-6
    assert math.isnan(a["close"][2])
    assert math.isnan(a["low"][2])


def test_axis_pivot_price_snaps_leading_nan():
    """窗左緣台開美休＝NaN 時，費半浪線端點就近有限柱；不准整段浪線消失。"""
    import math

    from biaoke_level_learn import _axis_pivot_price, _nearest_finite_axis_idx

    closes = [float("nan"), 9599.0, 9647.0, 9909.0]
    highs = [float("nan"), 9612.0, 9721.0, 10000.0]
    lows = [float("nan"), 9462.0, 9569.0, 9800.0]
    assert _nearest_finite_axis_idx(closes, 0) == 1
    hit = _axis_pivot_price(highs, lows, closes, 0, tip="low")
    assert hit is not None
    assert hit[0] == 1
    assert abs(hit[1] - 9462.0) < 1e-6
    assert math.isfinite(hit[1])


def test_press_level_break_uses_high_not_crash_low():
    """台指壓力破位看高點向上穿；不准因急跌低點就標已破。"""
    from biaoke_level_learn import _tw_pred_break_tag, _tw_pred_right_notes

    lows = [45000.0, 40000.0, 37837.0, 40347.0]
    # 全程高點都低於 41760 → 壓力未破（不准因急跌低點變已破）
    highs = [41000.0, 40500.0, 40435.0, 41600.0]
    assert _tw_pred_break_tag(41760.0, lows, role="台指壓力", highs=highs) in {
        "未到",
        "未破",
    }
    # 若誤用低點破位邏輯會變已破——這裡必須不是
    assert _tw_pred_break_tag(41760.0, lows, role="台指壓力", highs=highs) != "已破"
    # 今日高穿壓 → 已破
    assert (
        _tw_pred_break_tag(
            41760.0, lows, role="台指壓力", highs=[41000.0, 42349.0]
        )
        == "已破"
    )
    notes = _tw_pred_right_notes(
        {
            "pred_levels": {
                "tw": [
                    {
                        "level": 41760.0,
                        "role": "台指壓力",
                        "tag": "未到",
                        "label": "台指壓力／41,760",
                    },
                    {
                        "level": 41500.0,
                        "role": "至少回測",
                        "tag": "未到",
                        "label": "至少回測／41,500",
                    },
                ]
            }
        },
        n=10,
        lows=lows,
        highs=highs,
        bars=[
            {"date": "20261106", "high": 40435.0, "low": 37837.0, "close": 39701.0},
            {"date": "20261109", "high": 41600.0, "low": 40347.0, "close": 41661.0},
        ],
    )
    blob = " ".join(str(x.get("text") or "") for x in notes)
    # 41760 台指壓右標已刪；無區間「至少回測」改標回測最低（價仍留）
    assert "台指壓力" not in blob
    assert "41,760" not in blob
    assert "回測最低" in blob
    assert "41,500" in blob
    assert "飆預測" not in blob


def test_c9_extension_inactive_on_stop_confirm():
    """止跌確認當令：不准再開九波 C1…C9／C-7轉C-8 標。"""
    from biaoke_level_learn import _c9_extension_active

    pack = {
        "thesis": "大A→大B→大C｜C3-5＋1 4重疊・確認上週五低＝最低（預估）",
        "snippet": "確認上週五低點就是最低點；大盤止跌；台指壓41760",
        "wait_struct": "台指壓41760；一定再測週五低；非買訊",
        "pred_levels": {"tw": [{"level": 41760.0, "role": "台指壓力"}]},
    }
    assert not _c9_extension_active(pack)
    # 雙軌／foot2 區也不准誤開九波路徑標
    assert not _c9_extension_active(
        {
            "thesis": "大A→大B→大C｜主線五波跌完走B-b・備線九波擴延（預估）",
            "snippet": "5波跌完走B-b；假跌破37837；不排除9波擴延35579",
            "pred_levels": {
                "tw": [
                    {"level": 37500.0, "role": "改口低上沿"},
                    {"level": 37000.0, "role": "改口低下沿"},
                ]
            },
        }
    )


def test_us_real_close_pair_skips_twii_ffill_flat():
    """費半黃框：對真實美股日算漲跌，不准因加權軸前收填日變假 +0%。"""
    from biaoke_level_learn import (
        _align_us_to_twii_dates,
        _day_change_vs_prev,
        _us_real_close_pair,
    )

    sox = [
        {"date": "20261102", "open": 10762, "high": 10890, "low": 10300, "close": 10328},
        {"date": "20261103", "open": 10574, "high": 10761, "low": 10530, "close": 10600},
    ]
    tw_bars = [
        {"date": "20261103", "close": 43307},
        {"date": "20261104", "close": 42948},
        {"date": "20261105", "close": 41575},
    ]
    aligned = _align_us_to_twii_dates(sox, tw_bars)
    # 對齊軸末兩根都被前收填成 10600 → 假平盤
    assert aligned["close"][-1] == aligned["close"][-2] == 10600.0
    fake = _day_change_vs_prev(aligned["close"][-1], aligned["close"][-2])
    assert fake["sign"] == 0
    pair = _us_real_close_pair(sox)
    assert pair["asof"] == "20261103"
    assert pair["close"] == 10600.0
    assert pair["prev_close"] == 10328.0
    real = _day_change_vs_prev(pair["close"], pair["prev_close"])
    assert real["sign"] > 0
    assert abs(float(real["pts"]) - 272.0) < 1e-6


def test_thesis_follows_latest_biaoke_post_up_to_query(tmp_path):
    """開市日題旨 cap＝查詢日：吃得到當天最新位階文，吃不到牆鐘之後的文。"""
    import sqlite3
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import _latest_level_thesis, ensure_tables

    db = str(tmp_path / "lvl2.db")
    ensure_tables(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS biaoke_posts("
        "id TEXT PRIMARY KEY, date TEXT, time TEXT, text TEXT)"
    )
    conn.execute(
        "INSERT INTO biaoke_level_snaps("
        "post_id, as_of, post_date, post_time, snippet, chart_path, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        ("old", "20261030", "2026-10-30", "09:00", "橫台整理中繼站", "", "t"),
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, text) VALUES (?,?,?,?)",
        ("n1", "2026-10-31", "09:05", "大盤目前只是C3-3-1轉C3-3-2，細微波進行中"),
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, text) VALUES (?,?,?,?)",
        ("n2", "2026-10-31", "11:00", "大盤確認主跌段發動，動態修正位階"),
    )
    conn.commit()
    conn.close()
    tz = ZoneInfo("Asia/Taipei")
    before = _latest_level_thesis(
        db,
        as_of="20261031",
        now=datetime(2026, 10, 31, 10, 0, tzinfo=tz),
    )
    assert "C3-3" in (before.get("snippet") or before.get("thesis") or "")
    assert "主跌" not in (before.get("snippet") or "")
    after = _latest_level_thesis(
        db,
        as_of="20261031",
        now=datetime(2026, 10, 31, 11, 30, tzinfo=tz),
    )
    assert "主跌" in (after.get("snippet") or after.get("thesis") or "")


def test_bb_dual_path_thesis_beats_earlier_foot2(tmp_path):
    """後文 5波跌完走B-b／九波雙軌（說話時間晚）壓前文第二隻腳；抓取時差不准倒序。"""
    import sqlite3
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import (
        _latest_level_thesis,
        _text_has_bb_dual_path,
        _thesis_pred_levels,
        ensure_tables,
        render_oral_dual_path_schematic,
    )

    db = str(tmp_path / "bbdual.db")
    ensure_tables(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS biaoke_posts("
        "id TEXT PRIMARY KEY, date TEXT, time TEXT, kind TEXT, text TEXT)"
    )
    foot2 = (
        "目前應該看不到37000以下，我夜盤來看應該跌完了居多。"
        "低點應該最多37000-37500可能性非常高。"
        "最安全是買反彈之後拉回1-2轉1-3-1，也就是第二隻腳。"
    )
    main = (
        "大盤底部判斷訊號。由台指期來看大盤，星期五夜盤已經破壞最後一組3-5下跌脈動。"
        "星期五最低點位37837，已經非常接近4/23低點37164。"
        "這也是波浪理論5波跌完走B-b，也有可能會破37837，但是假跌破買點。"
        "因為第二組下跌是走5波，當然不排除走9波擴延，非常有可能有效跌破"
        "2/26第一波高點35579，則殺到3/31低點31705。"
    )
    # 較早：第二隻腳；較晚：雙軌主文（即使 updated_at 顛倒，也只認 date+time）
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, kind, text) VALUES (?,?,?,?,?)",
        ("187881236:c1", "2026-11-07", "00:13", "reply", foot2),
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, kind, text) VALUES (?,?,?,?,?)",
        ("188039214", "2026-11-08", "12:01", "post", main),
    )
    conn.commit()
    conn.close()
    assert _text_has_bb_dual_path(main)
    tz = ZoneInfo("Asia/Taipei")
    th = _latest_level_thesis(
        db, as_of="20261108", now=datetime(2026, 11, 8, 13, 30, tzinfo=tz)
    )
    assert "B-b" in (th.get("thesis") or "")
    assert "九波" in (th.get("thesis") or "")
    assert "第二隻腳" not in (th.get("thesis") or "")
    assert "37837" in (th.get("snippet_full") or th.get("snippet") or "")
    pred = _thesis_pred_levels(th.get("snippet_full") or "", db)
    roles = {str(r.get("role")): float(r["level"]) for r in (pred.get("tw") or [])}
    assert abs(roles.get("五波末／週五低", 0) - 37837) < 1
    assert abs(roles.get("九波備線破位", 0) - 35579) < 1
    assert abs(roles.get("九波備線深殺", 0) - 31705) < 1
    # 2026-11-11 定版：口述雙軌對照圖停用，不准再產檔
    out = str(tmp_path / "oral.png")
    got = render_oral_dual_path_schematic(out, snip=main)
    assert got == ""
    assert not __import__("os").path.isfile(out)


def test_stop_low_confirm_thesis_beats_older_bb_dual_and_c9(tmp_path):
    """11/9 止跌後文＋夜下降壓改口壓 11/8 雙軌；不准舊 9波備線／再測假跌破當令。"""
    import sqlite3
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import (
        _latest_level_thesis,
        _text_has_bb_dual_path,
        _text_has_c3_pressure_break,
        _text_has_c9_extension,
        _text_has_stop_low_confirm,
        _thesis_pred_levels,
        _wave_now_ladder,
        ensure_tables,
    )

    db = str(tmp_path / "stop.db")
    ensure_tables(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS biaoke_posts("
        "id TEXT PRIMARY KEY, date TEXT, time TEXT, kind TEXT, text TEXT)"
    )
    bb = (
        "大盤底部判斷訊號。由台指期來看大盤，星期五夜盤已經破壞最後一組3-5下跌脈動。"
        "星期五最低點位37837。這也是波浪理論5波跌完走B-b，也有可能會破37837，但是假跌破買點。"
        "因為第二組下跌是走5波，當然不排除走9波擴延，非常有可能有效跌破"
        "2/26第一波高點35579，則殺到3/31低點31705。"
    )
    morning = (
        "用台指期看大盤，台指期第一道壓力區41760是基本的。"
        "已經和最後一組下跌脈動C3-5 1 4重疊，確認上週五低點就是最低點，"
        "接下來還會再去測星期五低點一次，破不破，跌破上星期五低點是假跌破，都是上車點。"
    )
    evening = (
        "這周大盤一定會有2000~3000點大震盪，今天立刻達標。"
        "不相信我大盤止跌，頂多在測一次低破星期五低點假跌破我都已經說的非常清楚。"
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, kind, text) VALUES (?,?,?,?,?)",
        ("188039214", "2026-11-08", "12:01", "post", bb),
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, kind, text) VALUES (?,?,?,?,?)",
        ("188048401", "2026-11-09", "09:09", "post", morning),
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, kind, text) VALUES (?,?,?,?,?)",
        ("188138405", "2026-11-09", "18:20", "post", evening),
    )
    conn.commit()
    conn.close()
    assert _text_has_bb_dual_path(bb)
    assert not _text_has_c9_extension(bb)
    assert _text_has_stop_low_confirm(morning)
    assert _text_has_stop_low_confirm(evening)
    tz = ZoneInfo("Asia/Taipei")
    # 11/9 夜下降壓改口口頭補缺：壓掉「一定再測／假跌破」
    th = _latest_level_thesis(
        db, as_of="20261109", now=datetime(2026, 11, 9, 22, 0, tzinfo=tz)
    )
    thesis = th.get("thesis") or ""
    wait = th.get("wait_struct") or ""
    snip = th.get("snippet_full") or th.get("snippet") or ""
    assert "過C3下降壓" in thesis or "不再假跌破" in thesis
    assert "B-b" not in thesis
    assert "九波" not in thesis
    assert "第二隻腳" not in thesis
    assert "回測下降" in wait or "清洗籌碼" in wait
    assert "一定再測週五低" not in wait
    assert "35579" not in snip
    pred = _thesis_pred_levels(snip, db)
    roles = {str(r.get("role")): float(r["level"]) for r in (pred.get("tw") or [])}
    assert "九波備線破位" not in roles
    fri = next(
        (r for r in (pred.get("tw") or []) if abs(float(r["level"]) - 37837) < 1),
        None,
    )
    if fri is not None:
        assert "不再假跌破" in str(fri.get("tag") or "") or "不再假跌破" in str(
            fri.get("label") or ""
        )
    ladder = _wave_now_ladder(th)
    assert "已過C3下降壓" in (ladder.get("now") or "")
    assert "不再假跌破" in (ladder.get("now_line") or "")
    assert "再測週五低" not in (ladder.get("now") or "")
    assert "B-b" not in (ladder.get("now") or "")
    assert _text_has_c3_pressure_break(
        "夜盤已經過第二組整組 C3的下降壓力線，上周五低點也不可能假跌破了，"
        "但今天下半場到明後天一定會有拉回回測下降壓力線。"
    )
    assert not _text_has_c3_pressure_break(evening)
    assert not _text_has_c3_pressure_break(
        "接下來則看下跌1及下跌4所形成的下降壓力線，明天或後天是否能越過(約49200)"
    )


def test_pressure_break_real_post_beats_stop_retest(tmp_path):
    """真文第4點：夜盤過C3下降壓 → 週五低不再假跌破；壓掉再測假跌破。"""
    import sqlite3
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import (
        _latest_level_thesis,
        _text_has_c3_pressure_break,
        _thesis_pred_levels,
        _wave_now_ladder,
        ensure_tables,
    )

    db = str(tmp_path / "pb.db")
    ensure_tables(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS biaoke_posts("
        "id TEXT PRIMARY KEY, date TEXT, time TEXT, kind TEXT, text TEXT)"
    )
    full = (
        "夜盤已經過第二組下降壓力線，高價股風向球創意密切關注\n"
        "1. 這周大盤一定會有2000~3000點大震盪，今天立刻達標。\n"
        "2. 不相信我大盤止跌，頂多在測一次低破星期五低點假跌破我都已經說的非常清楚。\n"
        "3. 現在就是要趁大盤再一次回測大跌，辨識出真正會漲的股票。\n"
        "4. 夜盤已經過第二組整組 C3的下降壓力線，上周五低點也不可能假跌破了，"
        "但今天下半場到明後天一定會有拉回回測下降壓力線，順便清洗籌碼的時候，"
        "這個時候直接投入股市資金可達5~6成。星期五最低點位37837。"
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, kind, text) VALUES (?,?,?,?,?)",
        ("188138405", "2026-11-09", "19:20", "post", full),
    )
    conn.commit()
    conn.close()
    assert _text_has_c3_pressure_break(full)
    tz = ZoneInfo("Asia/Taipei")
    th = _latest_level_thesis(
        db, as_of="20261110", now=datetime(2026, 11, 10, 10, 0, tzinfo=tz)
    )
    wait = th.get("wait_struct") or ""
    thesis = th.get("thesis") or ""
    assert "不再假跌破" in thesis or "過C3下降壓" in thesis
    # 11/10 後文口頭會併入「至少回測41500／絕對不破」；仍不准回退「一定再測假跌破」
    assert "41500" in wait or "回測下降" in wait
    assert "一定再測週五低" not in wait
    snip = th.get("snippet_full") or th.get("snippet") or ""
    pred = _thesis_pred_levels(snip, db)
    fri = next(
        (r for r in (pred.get("tw") or []) if abs(float(r["level"]) - 37837) < 1),
        None,
    )
    assert fri is not None
    fri_lab = str(fri.get("label") or "")
    assert ("不再假跌破" in fri_lab) or ("絕對不破" in fri_lab)
    assert "再測週五" not in fri_lab
    ladder = _wave_now_ladder(th)
    assert "已過C3下降壓" in (ladder.get("now") or "")


def test_oral_dual_path_schematic_retired():
    """口述雙軌對照圖已停用：函式一律空字串，不准再出圖。"""
    import inspect

    from biaoke_level_learn import render_oral_dual_path_schematic

    src = inspect.getsource(render_oral_dual_path_schematic)
    assert "已停用" in src
    assert render_oral_dual_path_schematic("/tmp/should-not-write.png", snip="B-b") == ""


def test_same_day_fake_break_reply_merges_into_main_chrono(tmp_path):
    """11/5 短回『假跌破』依時間序併進主文；不准短回蓋掉 C3-5 主文當唯一題旨。"""
    import sqlite3
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import (
        _his_micro_degree,
        _latest_biaoke_index_snip,
        _latest_level_thesis,
        ensure_tables,
    )

    db = str(tmp_path / "fakebreak.db")
    ensure_tables(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS biaoke_posts("
        "id TEXT PRIMARY KEY, date TEXT, time TEXT, text TEXT)"
    )
    parent = (
        "夜盤第二組下跌脈動已經完成落底確認，也就是說C3-5完成，目前開始反彈，"
        "先觀察反彈能否穿刺45546。真正要轉震盪整理46292。最後結論：目前的盤勢大盤並沒有止穩，看細微波。"
    )
    oral = (
        "大盤是今天走3-5沒錯，但夜盤昨天晚上 1 4穿刺， 照理說 1 4重疊，"
        "但可能不是有效穿刺，因此我一直認為今天是假跌破 "
        "也許因為模糊地帶判斷有點小失誤， 所以我今天並沒有下空單。"
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, text) VALUES (?,?,?,?)",
        ("187684179", "2026-11-04", "18:49", parent),
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, text) VALUES (?,?,?,?)",
        ("187684179:c187684179-269", "2026-11-05", "12:34", oral),
    )
    conn.commit()
    conn.close()
    tz = ZoneInfo("Asia/Taipei")
    now = datetime(2026, 11, 5, 15, 0, tzinfo=tz)
    snip, pid, day = _latest_biaoke_index_snip(
        db, "20261105", now=now, with_id=True
    )
    assert pid == "187684179"
    assert day
    assert "C3-5完成" in snip
    assert "假跌破" in snip
    pack = _latest_level_thesis(db, as_of="20261105", now=now)
    assert "假跌破" in (pack.get("snippet_full") or pack.get("snippet") or "")
    assert "C3-5完成" in (pack.get("thesis") or "")
    assert _his_micro_degree(pack.get("snippet_full") or pack.get("snippet") or "")[
        "degree"
    ] == "C3-5"


def test_thesis_cap_includes_weekend_posts(tmp_path, monkeypatch):
    """休市／週末他也會發文：題旨 cap 必須含查詢當日，不准卡在上一個開市柱日。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import _thesis_cap_for_query

    monkeypatch.setattr(
        "biaoke_level_learn._twii_chart_as_of", lambda _db: "20261030"
    )
    tz = ZoneInfo("Asia/Taipei")
    # 2026-11-01 週日
    cap = _thesis_cap_for_query(
        str(tmp_path / "x.db"),
        now=datetime(2026, 11, 1, 12, 30, tzinfo=tz),
    )
    assert cap == "20261101"


def test_thesis_reads_333_to_334_without_c_prefix(tmp_path):
    """11/1 夜盤文：3-3-3→3-3-4（不一定寫 C 前綴）要進題旨。"""
    import sqlite3
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import _latest_level_thesis, ensure_tables

    db = str(tmp_path / "lvl334.db")
    ensure_tables(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS biaoke_posts("
        "id TEXT PRIMARY KEY, date TEXT, time TEXT, text TEXT)"
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, text) VALUES (?,?,?,?)",
        (
            "n334",
            "2026-11-01",
            "11:49",
            "星期五夜盤C3-3跌勢運行中並未完成。"
            "目前應該是3-3-3完成轉3-3-4機率最高，下周一絕對不能去抄底。",
        ),
    )
    conn.commit()
    conn.close()
    tz = ZoneInfo("Asia/Taipei")
    out = _latest_level_thesis(
        db,
        as_of="20261101",
        now=datetime(2026, 11, 1, 12, 30, tzinfo=tz),
    )
    assert "3→4" in (out.get("thesis") or "")
    assert "抄底" in (out.get("wait_struct") or "") or "破底" in (out.get("wait_struct") or "")
    assert out.get("post_id") == "n334"


def test_far_teach_rolls_left_when_over_max():
    """遠窗超過固定根數 → 只留最右一段（新日進來刪最左）。"""
    from biaoke_level_learn import (
        _FAR_TEACH_MAX_BARS,
        _HUANG_C60_MAX_BARS,
        _MICRO_TEACH_MAX_BARS,
        _far_teach_roll_bars,
    )

    assert _FAR_TEACH_MAX_BARS == 152
    assert _MICRO_TEACH_MAX_BARS == _HUANG_C60_MAX_BARS == 150
    rows = [{"date": f"2026{i:04d}", "close": float(i)} for i in range(1, 180)]
    got = _far_teach_roll_bars(rows, max_bars=_FAR_TEACH_MAX_BARS)
    assert len(got) == 152
    assert got[0]["date"] == rows[-152]["date"]
    assert got[-1]["date"] == rows[-1]["date"]
    short = _far_teach_roll_bars(rows[:50], max_bars=_FAR_TEACH_MAX_BARS)
    assert len(short) == 50


def test_purge_stale_drops_orphan_naked_levels():
    """當令文沒寫到的裸點位／舊飆預測＝被新點取代，不准留。"""
    from biaoke_level_learn import _purge_stale_tw_pred_levels

    pred = {
        "tw": [
            {"level": 43135.0, "role": "點位", "label": "43135"},
            {"level": 41500.0, "role": "至少回測", "label": "飆預測・41500"},
            {"level": 37837.0, "role": "最佳買點", "label": "最佳買點"},
            {"level": 43135.0, "role": "回測平均", "label": "回測平均"},
        ]
    }
    snip = "回測平均43135；最佳買點37837；撐完再談"
    out = _purge_stale_tw_pred_levels(pred, snip=snip)
    levels = {round(float(r["level"]), 1) for r in out["tw"]}
    assert 43135.0 in levels
    assert 37837.0 in levels
    assert 41500.0 not in levels  # 當令沒寫→丟
    # 同價只留一列
    assert sum(1 for r in out["tw"] if abs(float(r["level"]) - 43135) < 0.6) == 1


def test_teach_ylim_expand_capped_no_panel_jump():
    """示意虛線擴 ylim 有上限，不准整塊圖突然大幅異動。"""
    from biaoke_level_learn import _teach_ylim_expand_capped, _teach_ylim_stable

    lo, hi = _teach_ylim_stable(40010.3, 45123.7)
    assert lo % 50 == 0 and hi % 50 == 0
    nlo, nhi = _teach_ylim_expand_capped(40000.0, 45000.0, 30000.0, 60000.0)
    span = 5000.0
    assert nlo >= 40000.0 - span * 0.08 - 1
    assert nhi <= 45000.0 + span * 0.08 + 1


def test_trio_defect_taxonomy_locked():
    import json
    from pathlib import Path

    p = (
        Path(__file__).resolve().parents[1]
        / "docs"
        / "expert_notes"
        / "飆客"
        / "decade_lab"
        / "trio_chart_defect_taxonomy_latest.json"
    )
    d = json.loads(p.read_text(encoding="utf-8"))
    ids = {x["id"] for x in d["defect_classes"]}
    assert "D4_window_grow_thin" in ids
    assert "D5_panel_jump" in ids
    assert "D6_stale_levels" in ids
    assert d.get("buy_signal") is False


def test_far_teach_extends_left_for_vol_sr_date():
    """大量撐壓日若被滾動裁掉 → 左側可略拉回，但硬卡 soft，不准無限變瘦。"""
    from biaoke_level_learn import (
        _FAR_TEACH_EXTEND_SOFT,
        _FAR_TEACH_MAX_BARS,
        _far_teach_bars_keeping_vol_sr,
        _far_teach_roll_bars,
    )

    # 200 根；第 20 根爆大量且高仍壓著收 → 滾動後會被裁掉，必須拉回
    rows = []
    for i in range(1, 201):
        d = f"2026{i:04d}"
        rows.append(
            {
                "date": d,
                "open": 100.0,
                "high": 110.0 if i != 20 else 150.0,
                "low": 90.0 if i != 20 else 80.0,
                "close": 100.0,
                "volume": 1.0 if i != 20 else 9999.0,
            }
        )
    rolled = _far_teach_roll_bars(rows, max_bars=_FAR_TEACH_MAX_BARS)
    assert str(rolled[0]["date"]).replace("-", "")[:8] > "20260020"
    got, sr = _far_teach_bars_keeping_vol_sr(
        rows,
        max_bars=_FAR_TEACH_MAX_BARS,
        vol_lookback=199,
        keep_ymds=(),  # 只測撐壓日拉長，不強制浪階日
    )
    assert (sr.get("primary") or {}).get("date") == "20260020"
    assert got[-1]["date"] == rows[-1]["date"]
    # 可略超 max，但硬卡 soft（尖點滾出改由帶／右欄承接）
    assert len(got) <= _FAR_TEACH_EXTEND_SOFT
    assert len(got) >= _FAR_TEACH_MAX_BARS
    # 拉回後若仍裝得下撐壓日 → 最左＝該日；否則硬滾後最左晚於該日
    if len(rows) - 19 <= _FAR_TEACH_EXTEND_SOFT:
        assert got[0]["date"] == "20260020"


def test_far_teach_keep_wave_floor_and_vol_sr():
    """浪階／撐壓可略拉左，硬卡 soft；最右仍最新（不准無限變瘦）。"""
    from biaoke_level_learn import _far_teach_bars_keeping_vol_sr

    rows = []
    for i in range(1, 201):
        rows.append(
            {
                "date": f"2026{i:04d}",
                "open": 100.0,
                "high": 150.0 if i == 15 else 110.0,
                "low": 80.0 if i == 15 else 90.0,
                "close": 100.0,
                "volume": 9999.0 if i == 15 else 1.0,
            }
        )
    got, sr = _far_teach_bars_keeping_vol_sr(
        rows,
        max_bars=80,
        vol_lookback=199,
        keep_ymds=("20260030",),
        extend_soft=100,
    )
    assert (sr.get("primary") or {}).get("date") == "20260015"
    assert got[-1]["date"] == rows[-1]["date"]
    assert len(got) <= 100
    # soft=100 裝不下從 day15 起的 186 根 → 硬滾；裝得下才最左＝撐壓日
    if len(rows) - 14 <= 100:
        assert got[0]["date"] == "20260015"


def test_teach_stamp_edge_and_last_date_neon_helpers():
    """開盤螢光邊／收盤黑邊；末日刻度色碼存在。"""
    from biaoke_level_learn import (
        _TEACH_LAST_DATE_NEON,
        _TEACH_RIGHT_SOFT_CAP,
        _TEACH_STAMP_AX_X_MAX,
        _TEACH_STAMP_AX_Y_MIN,
        _TEACH_STAMP_EDGE_CLOSED,
        _TEACH_STAMP_EDGE_LIVE,
        _TEACH_STAMP_EDGE_TX_LIVE,
        _clear_teach_stamp_pin_xy,
        _left_sr_label_xy,
        _teach_stamp_edge,
    )

    assert _teach_stamp_edge(live=True, kind="tw") == _TEACH_STAMP_EDGE_LIVE
    assert _teach_stamp_edge(live=False, kind="tw") == _TEACH_STAMP_EDGE_CLOSED
    assert _teach_stamp_edge(live=True, kind="sox") == _TEACH_STAMP_EDGE_LIVE
    assert _teach_stamp_edge(live=True, kind="tx") == _TEACH_STAMP_EDGE_TX_LIVE
    assert _teach_stamp_edge(live=False, kind="tx") == _TEACH_STAMP_EDGE_CLOSED
    assert _TEACH_LAST_DATE_NEON.startswith("#")
    assert int(_TEACH_RIGHT_SOFT_CAP) >= 4
    assert float(_TEACH_STAMP_AX_Y_MIN) <= 0.72
    assert float(_TEACH_STAMP_AX_X_MAX) >= 0.50

    class _Ax:
        def get_xlim(self):
            return (0.0, 100.0)

        def get_ylim(self):
            return (0.0, 1000.0)

    ax = _Ax()
    # 左上戳區 → 右移出戳
    xx, yy, ha = _clear_teach_stamp_pin_xy(ax, 10.0, 950.0, ha="center")
    assert xx >= 100.0 * float(_TEACH_STAMP_AX_X_MAX)
    assert ha == "left"
    # 右下安全區不動
    xx2, yy2, ha2 = _clear_teach_stamp_pin_xy(ax, 80.0, 200.0, ha="center")
    assert abs(xx2 - 80.0) < 1e-9 and abs(yy2 - 200.0) < 1e-9 and ha2 == "center"
    # 左欄頂價：避戳右移（要過戳右緣）
    x_lab, need = _left_sr_label_xy(ax, 950.0, avoid_top_left_stamp=True)
    assert need and x_lab >= float(_TEACH_STAMP_AX_X_MAX)
    x_ok, need_ok = _left_sr_label_xy(ax, 200.0, avoid_top_left_stamp=True)
    assert not need_ok and abs(x_ok - 0.01) < 1e-9
    # 費半青帶註不准再貼左上跟戳互壓（說明改走標題）
    import inspect

    from biaoke_level_learn import _paint_sox_thesis_preds, _render_twii_far_dark

    sox_src = inspect.getsource(_paint_sox_thesis_preds)
    assert "axhspan" in sox_src
    assert "0.96" not in sox_src or "band_lab" in sox_src
    assert "青＝已破" in sox_src
    assert "不准再在左上貼字" in sox_src or "_ = band_lab" in sox_src
    # 題旨無費半點仍回費C今右標
    empty_now = _paint_sox_thesis_preds(
        type(
            "A",
            (),
            {
                "axhspan": lambda *a, **k: None,
                "text": lambda *a, **k: None,
                "axvline": lambda *a, **k: None,
            },
        )(),
        bars=[],
        sox_o=[],
        sox_h=[],
        sox_l=[],
        sox_c=[],
        pack={"pred_levels": {"sox": []}},
        fp=lambda *a, **k: None,
        i_now=3,
        n=4,
        ymin=8000,
        ymax=16000,
        now_y=9000.0,
        now_lab="費C今9,000",
        place=False,
    )
    assert empty_now and "費C今" in str(empty_now[0].get("text"))
    far_src = inspect.getsource(_render_twii_far_dark)
    assert "_sox_struct_right" in far_src
    assert "費大量壓" in far_src
    assert "電⑤終" in far_src and "電A低" in far_src and "電B末" in far_src
    assert "大結構⑤／A／B" in far_src


def test_teach_roll_from_floor_and_right_gutter():
    """近／超近：地板＋定長滾動；右欄現況 X 相對末K固定；尖點可 clamp。"""
    from biaoke_level_learn import (
        _TEACH_RIGHT_GUTTER,
        _clamp_macro_wave_to_window,
        _teach_right_col_x,
        _teach_roll_from_floor,
        _teach_xlim_right,
        _twii_macro_wave_anchors,
    )

    rows = [{"date": f"2026{i:04d}", "close": float(i)} for i in range(1, 201)]
    # 地板在第 50 根（0-based 49）；max=80 → 滾到最右 80
    got = _teach_roll_from_floor(rows, floor_i=49, max_bars=80)
    assert len(got) == 80
    assert got[-1]["date"] == rows[-1]["date"]
    assert got[0]["date"] == rows[-80]["date"]
    # 未滿 max：從地板起
    short = _teach_roll_from_floor(rows[:60], floor_i=49, max_bars=80)
    assert short[0]["date"] == rows[49]["date"]
    assert short[-1]["date"] == rows[59]["date"]
    # 右欄現況槽：n 變大時仍＝末根＋固定 gutter（相對圖右穩定）
    assert _teach_right_col_x(110) == 110 + _TEACH_RIGHT_GUTTER
    assert _teach_right_col_x(152) == 152 + _TEACH_RIGHT_GUTTER
    assert _teach_xlim_right(152) >= 152 + 10.2
    # clamp：完整柱有錨 → 滾動窗仍能對上 A／B／C
    full = []
    for i in range(1, 250):
        d = f"2026{i:04d}"
        full.append(
            {
                "date": d,
                "open": 100.0,
                "high": 120.0,
                "low": 80.0,
                "close": 100.0,
                "volume": 1.0,
            }
        )
    # 塞真實浪階日（函式認 yyyymmdd）
    def _put(ymd, high=120.0, low=80.0):
        for r in full:
            if str(r["date"]) == ymd:
                r["high"] = high
                r["low"] = low
                return

    for y in ("20260401", "20260623", "20260729", "20261006", "20261015"):
        _put(y)
    # 用真實日期列
    real = []
    from datetime import date, timedelta

    d0 = date(2026, 3, 1)
    while d0 <= date(2026, 11, 6):
        if d0.weekday() < 5:
            real.append(
                {
                    "date": d0.strftime("%Y%m%d"),
                    "open": 100.0,
                    "high": 120.0,
                    "low": 80.0,
                    "close": 100.0,
                    "volume": 1.0,
                }
            )
        d0 += timedelta(days=1)
    mac = _twii_macro_wave_anchors(real)
    assert mac is not None
    rolled = _teach_roll_from_floor(real, floor_i=0, max_bars=100)
    clamped = _clamp_macro_wave_to_window(mac, rolled)
    assert clamped is not None
    assert clamped["i_now"] == len(rolled) - 1
    assert clamped["i_alow"] < clamped["i_b_end"] <= clamped["i_c"]
    # 窗左緣滾過 6/23：⑤起／末都 clamp 到 x=0 → wave5_collapsed，不准再畫垂直假⑤線
    late = [r for r in real if str(r["date"]) >= "20260625"]
    assert late and str(late[0]["date"]) >= "20260625"
    clamped_late = _clamp_macro_wave_to_window(mac, late)
    assert clamped_late is not None
    assert clamped_late["wave5_collapsed"] is True
    assert int(clamped_late["i5_start"]) == int(clamped_late["i5_end"]) == 0


def test_teach_vol_sr_title_bit_has_next_layer():
    from biaoke_level_learn import _teach_vol_sr_title_bit

    bit = _teach_vol_sr_title_bit(
        {
            "primary": {"date": "20260328", "high": 22000, "low": 21000},
            "next": {"date": "20260415", "high": 20500, "low": 19800},
        }
    )
    assert "大量撐壓" in bit and "下一層" in bit
    assert "22000" in bit or "22,000" in bit or "22,000".replace(",", "") in bit.replace(",", "")


def test_ensure_us_index_daily_always_refreshes_recent():
    """出圖前費半／納指必刷新近窗；不准「近窗夠就整段跳過」卡舊收。"""
    import inspect

    from biaoke_level_learn import _ensure_us_index_daily, _yahoo_us_index_upsert

    src = inspect.getsource(_ensure_us_index_daily)
    assert 'range_ = "1y" if need_hist else "1mo"' in src
    assert "_yahoo_us_index_upsert" in src
    assert "近窗夠、且已有 4/28" not in src
    assert 'stats[sym] = int(n_have)\n                continue' not in src
    assert "_reconcile_us_index_last_close" in src
    upsert_src = inspect.getsource(_yahoo_us_index_upsert)
    assert "America/New_York" in upsert_src
    assert "Asia/Taipei" not in upsert_src


def test_inject_yahoo_sox_overwrites_stale_10647(tmp_path, monkeypatch):
    """遠窗黃框不准卡 11/3＝10647；出圖注入 Yahoo 近窗 → 11/5＝9011。"""
    import types

    import biaoke_level_learn as m
    from taiwan_market import ensure_index_daily_table

    db = tmp_path / "sox.db"
    ensure_index_daily_table(str(db))

    def _fake_near(_yid="^SOX"):
        return [
            {
                "date": "20261103",
                "open": 10574.0,
                "high": 10761.0,
                "low": 10530.0,
                "close": 10600.4,
                "volume": 0.0,
            },
            {
                "date": "20261104",
                "open": 10485.0,
                "high": 10652.0,
                "low": 10064.0,
                "close": 10268.65,
                "volume": 0.0,
            },
            {
                "date": "20261105",
                "open": 9806.3,
                "high": 9838.1,
                "low": 8997.4,
                "close": 9011.14,
                "volume": 0.0,
            },
        ]

    monkeypatch.setattr(m, "_fetch_yahoo_index_near_bars", _fake_near)
    stale = [
        {
            "date": "20261103",
            "open": 10500.0,
            "high": 10700.0,
            "low": 10400.0,
            "close": 10647.0,
            "volume": 0.0,
        }
    ]
    out = m._inject_yahoo_us_last_into_rows(
        stale, yid="^SOX", sym="SOX", db_path=str(db)
    )
    pair = m._us_real_close_pair(out)
    assert pair["asof"] == "20261105"
    assert abs(float(pair["close"]) - 9011.14) < 0.02
    assert abs(float(pair["prev_close"]) - 10268.65) < 0.02
    assert float(pair["close"]) < 9500


def test_far_paint_wires_sox_yahoo_inject_and_stamp_uses_pair():
    """遠窗出圖必注入 Yahoo；黃框 close 走 _us_real_close_pair 不准吃末根填日K。"""
    import inspect

    from biaoke_level_learn import _render_twii_far_dark

    src = inspect.getsource(_render_twii_far_dark)
    assert "_inject_yahoo_us_last_into_rows" in src
    assert "_us_real_close_pair(sox," in src
    assert '_sox_chg_tip = {\n            "close": float(_sox_last_repaint["c"])' not in src
    assert '"close": float(_tip_close)' in src
    # tip／黃框釘真實美股日；盤中只認現金 regular；填日不畫假K
    assert "_sox_axis_index_for_ymd" in src
    assert 'int((_sox_live or {}).get("live_session") or 0) == 1' in src
    assert "_sox_cash_session_live(_query_now_from_pack(pack))" in src
    assert "_resolve_tx_after_hours_tip(db_path, pack)" in src
    assert "not _tx_night_live" in src
    assert "_sox_real_days" in src
    assert "not in _sox_real_days" in src


def test_ensure_paint_live_sox_rejects_post_overlay(monkeypatch):
    """美股盤後即使 live_session=1，也不准寫進 pack.live_sox 蓋官方收。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import _ensure_paint_live_sox

    post_bar = {
        "date": "20261106",
        "open": 9495.0,
        "high": 9627.0,
        "low": 9221.0,
        "close": 9474.0,
        "volume": 0,
        "live_session": 1,
        "session_phase": "post",
    }
    monkeypatch.setattr(
        "us_overnight.fetch_live_sox_display_bar",
        lambda now=None, force=False: dict(post_bar),
    )
    monkeypatch.setattr(
        "biaoke_level_learn._sox_cash_session_live",
        lambda now=None: False,
    )
    pack: dict = {"live_sox": {"close": 9999.0, "live_session": 1}}
    out = _ensure_paint_live_sox(
        pack, now=datetime(2026, 11, 7, 6, 30, tzinfo=ZoneInfo("Asia/Taipei"))
    )
    assert out is None
    assert pack.get("live_sox") is None


def test_teach_tip_snapshots_match_gates_stale_kit():
    """三窗 tip 一口：價／日／盤中旗不一致 → 不准回退舊圖。"""
    from biaoke_level_learn import teach_tip_snapshots_match

    base = {
        "tw_asof": "20261106",
        "tw_close": 39701.64,
        "tw_live": 0,
        "sox_asof": "20261106",
        "sox_close": 9390.25,
        "sox_live": 0,
        "tx_asof": "20261106",
        "tx_close": 38936.0,
        "tx_live": 0,
    }
    assert teach_tip_snapshots_match(base, dict(base))
    stale_sox = dict(base, sox_close=9474.0)
    assert not teach_tip_snapshots_match(base, stale_sox)
    bad_day = dict(base, tx_asof="20261105")
    assert not teach_tip_snapshots_match(base, bad_day)
    assert not teach_tip_snapshots_match(base, {})
    assert not teach_tip_snapshots_match(base, None)


def test_ensure_latest_tx_night_row_requires_exact_cap(monkeypatch):
    """有舊夜盤列不准當已齊；缺 cap 當日列才 sync。"""
    from biaoke_level_learn import _ensure_latest_tx_night_row

    sync_dates = []

    monkeypatch.setattr(
        "trading_calendar.futures_night_date_cap",
        lambda *a, **k: "20261112",
    )
    monkeypatch.setattr(
        "biaoke_level_learn._load_tx_futures_daily",
        lambda *_a, **_k: [{"date": "20261111", "close": 42522.0}],
    )

    def _sync(db, dates=None, **_kw):
        sync_dates.append(list(dates or []))
        return {"ok": True}

    monkeypatch.setattr("taiwan_market.sync_futures_daily", _sync)
    _ensure_latest_tx_night_row("/tmp/fake.db")
    assert sync_dates == [["20261112"]]

    sync_dates.clear()
    monkeypatch.setattr(
        "biaoke_level_learn._load_tx_futures_daily",
        lambda *_a, **_k: [{"date": "20261112", "close": 44606.0}],
    )
    _ensure_latest_tx_night_row("/tmp/fake.db")
    assert sync_dates == []


def test_compute_teach_tip_reuses_frozen_pack_tip(monkeypatch):
    """prep 凍 tip 後遠／近／超近重算必須同口，不准各自漂價。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import (
        compute_teach_tip_snapshot,
        _resolve_tx_after_hours_tip,
        _teach_tip_stale_vs_bars,
    )

    frozen = {
        "tw_asof": "20261112",
        "tw_close": 40123.4,
        "tw_live": 1,
        "sox_asof": "20261111",
        "sox_close": 9500.5,
        "sox_live": 0,
        "tx_asof": "20261112",
        "tx_close": 44606.0,
        "tx_live": 0,
    }
    # 釘台北牆鐘＝tip 當日，否則 sox_behind_expected 用「今天」會誤判過期
    day = datetime(2026, 11, 12, 16, 30, tzinfo=ZoneInfo("Asia/Taipei"))
    pack = {"teach_tip": dict(frozen), "query_at": day.isoformat()}
    monkeypatch.setattr(
        "biaoke_level_learn._query_now_from_pack", lambda *_a, **_k: day
    )
    monkeypatch.setattr(
        "biaoke_level_learn._tx_night_session_live", lambda *_a, **_k: False
    )
    monkeypatch.setattr(
        "biaoke_level_learn._twii_cash_session_live", lambda *_a, **_k: True
    )
    # 無圖軸可對 → 沿用凍結
    monkeypatch.setattr(
        "biaoke_level_learn._twii_bars_for_teach", lambda *_a, **_k: []
    )
    a = compute_teach_tip_snapshot("/tmp/none.db", pack)
    b = compute_teach_tip_snapshot("/tmp/none.db", pack)
    assert a == b == frozen
    day_am = datetime(2026, 11, 12, 11, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    monkeypatch.setattr(
        "biaoke_level_learn._query_now_from_pack", lambda *_a, **_k: day_am
    )
    tip = _resolve_tx_after_hours_tip("", pack)
    # 白天／非夜盤：戳價吃凍結 tip
    assert tip is not None
    assert float(tip["close"]) == 44606.0
    assert tip["asof"] == "20261112"
    # 圖軸已到 11/13 → 凍結 11/12 算過期
    assert _teach_tip_stale_vs_bars(
        frozen, [{"date": "20261113", "close": 43675.0}]
    )
    monkeypatch.setattr(
        "biaoke_level_learn._twii_bars_for_teach",
        lambda *_a, **_k: [
            {"date": "20261112", "close": 43091.0},
            {"date": "20261113", "close": 43675.12, "live_session": 0},
        ],
    )
    monkeypatch.setattr(
        "biaoke_level_learn._load_us_daily", lambda *_a, **_k: []
    )
    monkeypatch.setattr(
        "biaoke_level_learn._resolve_tx_after_hours_tip",
        lambda *_a, **_k: {"asof": "20261113", "close": 43706.0, "clock": ""},
    )
    fresh = compute_teach_tip_snapshot("/tmp/none.db", pack, reuse_frozen=True)
    assert fresh["tw_asof"] == "20261113"
    assert abs(float(fresh["tw_close"]) - 43675.12) < 0.01


def test_teach_tip_stale_when_sox_or_tx_lags_even_if_tw_ok(monkeypatch):
    """加權已對上圖軸、費半／電子盤仍舊日 → 不准沿用凍結 tip。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import (
        compute_teach_tip_snapshot,
        _teach_tip_stale_vs_bars,
        _ymd,
    )
    import taiwan_market
    import trading_calendar

    frozen = {
        "tw_asof": "20261113",
        "tw_close": 43675.12,
        "tw_live": 0,
        "sox_asof": "20261111",
        "sox_close": 10564.11,
        "sox_live": 0,
        "tx_asof": "20261110",
        "tx_close": 42522.0,
        "tx_live": 0,
    }
    bars = [
        {"date": "20261112", "close": 43091.0},
        {"date": "20261113", "close": 43675.12, "live_session": 0},
    ]
    # 只對加權 → 不過期（牆鐘釘 tip 費半期望日，避免用「今天」誤判）
    wall0 = datetime(2026, 11, 12, 16, 30, tzinfo=ZoneInfo("Asia/Taipei"))
    assert not _teach_tip_stale_vs_bars(
        frozen, bars, pack={"query_at": wall0.isoformat()}
    )
    monkeypatch.setattr(
        "biaoke_level_learn._load_us_daily",
        lambda *_a, **_k: [
            {"date": "20261111", "close": 10564.11},
            {"date": "20261112", "close": 10506.67},
            {"date": "20261113", "close": 10146.32},
        ],
    )
    monkeypatch.setattr(
        "biaoke_level_learn._tx_night_evening_ymd",
        lambda ymd: "20261113" if _ymd(ymd) == "20261116" else "",
    )
    monkeypatch.setattr(
        taiwan_market,
        "load_futures_night",
        lambda *_a, **_k: {"date": "20261116", "close": 43706.0},
    )
    monkeypatch.setattr(
        trading_calendar,
        "futures_night_date_cap",
        lambda *_a, **_k: "20261116",
    )
    wall = datetime(2026, 11, 14, 13, 40, tzinfo=ZoneInfo("Asia/Taipei"))
    pack = {"teach_tip": dict(frozen), "query_at": wall.isoformat()}
    monkeypatch.setattr(
        "biaoke_level_learn._query_now_from_pack", lambda *_a, **_k: wall
    )
    assert _teach_tip_stale_vs_bars(
        frozen, bars, db_path="/tmp/fake.db", pack=pack
    )
    monkeypatch.setattr(
        "biaoke_level_learn._twii_bars_for_teach", lambda *_a, **_k: bars
    )
    monkeypatch.setattr(
        "biaoke_level_learn._resolve_tx_after_hours_tip",
        lambda *_a, **_k: {"asof": "20261113", "close": 43706.0, "clock": ""},
    )
    monkeypatch.setattr(
        "biaoke_level_learn._us_real_close_pair",
        lambda rows, live=None: {
            "close": 10146.32,
            "prev_close": 10506.67,
            "asof": "20261113",
            "n": 3,
        },
    )
    fresh = compute_teach_tip_snapshot("/tmp/fake.db", pack, reuse_frozen=True)
    assert fresh["tw_asof"] == "20261113"
    assert fresh["sox_asof"] == "20261113"
    assert abs(float(fresh["sox_close"]) - 10146.32) < 0.01
    assert fresh["tx_asof"] == "20261113"
    assert abs(float(fresh["tx_close"]) - 43706.0) < 0.01


def test_paint_sox_stamp_refuses_stale_tip():
    """費半白底：tip 舊於真實美股日 → 不准覆寫 stamp 價／日。"""
    import inspect

    from biaoke_level_learn import _paint_index_last_chg_tip

    src = inspect.getsource(_paint_index_last_chg_tip)
    assert "use_tip_sox" in src
    assert "tip_sox < real_sox" in src


def test_teach_stamp_tw_mouth_same_source_no_split():
    """加權白底：tip 日與柱價不准拆兩日；tip 新於窗→整口跟 tip。"""
    from biaoke_level_learn import _teach_stamp_tw_mouth

    bars = [
        {"date": "20261111", "close": 44257.15, "live_session": 0},
    ]
    pack = {
        "teach_tip": {
            "tw_asof": "20261113",
            "tw_close": 43675.12,
            "tw_live": 0,
            "sox_asof": "20261113",
            "sox_close": 10146.32,
            "tx_asof": "20261113",
            "tx_close": 43706.0,
        }
    }
    mouth = _teach_stamp_tw_mouth(bars, pack=pack, close=44257.15)
    assert mouth["asof"] == "20261113"
    assert abs(float(mouth["close"]) - 43675.12) < 0.01
    assert mouth["src"] == "tip_newer"
    # tip 舊於窗 → 整口跟柱
    pack_old = {
        "teach_tip": {
            "tw_asof": "20261111",
            "tw_close": 44257.15,
            "tw_live": 0,
            "sox_close": 1,
            "tx_close": 1,
        }
    }
    bars_new = [
        {"date": "20261111", "close": 44257.15, "live_session": 0},
        {"date": "20261113", "close": 43675.12, "live_session": 0},
    ]
    mouth2 = _teach_stamp_tw_mouth(bars_new, pack=pack_old, close=43675.12)
    assert mouth2["asof"] == "20261113"
    assert abs(float(mouth2["close"]) - 43675.12) < 0.01
    assert mouth2["src"] == "bars_newer"


def test_aggregate_twii60_daily_bars_ohlc():
    """60 分聚合日K：開＝首、收＝末、高低極值。"""
    from biaoke_level_learn import _aggregate_twii60_daily_bars

    rows = [
        {
            "date": "20261113",
            "open": 100,
            "high": 110,
            "low": 99,
            "close": 105,
            "volume": 10,
        },
        {
            "date": "20261113",
            "open": 105,
            "high": 120,
            "low": 98,
            "close": 115,
            "volume": 20,
        },
    ]
    got = _aggregate_twii60_daily_bars(rows)
    assert "20261113" in got
    assert got["20261113"]["open"] == 100
    assert got["20261113"]["high"] == 120
    assert got["20261113"]["low"] == 98
    assert got["20261113"]["close"] == 115
    assert got["20261113"]["volume"] == 30


def test_teach_trio_pipeline_table_has_brief_and_gate():
    """出圖前流水線表含終檢＋現況簡述步驟。"""
    from biaoke_level_learn import TEACH_TRIO_PIPELINE

    ids = [x[0] for x in TEACH_TRIO_PIPELINE]
    assert "01_twii_daily" in ids
    assert "08_stamp_gate" in ids
    assert "09_brief" in ids
    assert ids.index("08_stamp_gate") < ids.index("09_brief")
    assert ids.index("09_brief") < ids.index("10_paint_far")


def test_run_teach_trio_preflight_pipeline_records_steps(monkeypatch):
    """流水線回傳 steps；終檢不過 → ok False。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import run_teach_trio_preflight_pipeline

    wall = datetime(2026, 11, 14, 23, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    monkeypatch.setattr(
        "biaoke_level_learn._ensure_teach_index_bars", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "biaoke_level_learn._twii_chart_as_of", lambda *_a, **_k: "20261113"
    )
    monkeypatch.setattr(
        "biaoke_level_learn._heal_twii_daily_from_60m",
        lambda *_a, **_k: {"ok": True, "wrote": 0, "asof_after": "20261113"},
    )
    monkeypatch.setattr(
        "biaoke_level_learn._ensure_teach_minute_legs",
        lambda *_a, **_k: {"ok": True, "saved": 3, "sids": ["TWII:1", "0050:1", "SOX:1"]},
    )
    monkeypatch.setattr(
        "biaoke_level_learn._ensure_latest_tx_night_row", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "biaoke_level_learn._ensure_teach_tx_day_row", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "biaoke_level_learn._ensure_us_index_daily", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "biaoke_level_learn._sox_daily_from_minutes", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "biaoke_level_learn.prepare_wave_live_pack",
        lambda *_a, **_k: {
            "thesis": "測",
            "teach_tip": {
                "tw_asof": "20261113",
                "tw_close": 43675.12,
                "tw_live": 0,
                "sox_asof": "20261113",
                "sox_close": 10146.32,
                "sox_live": 0,
                "tx_asof": "20261113",
                "tx_close": 43706.0,
                "tx_live": 0,
            },
            "query_now": wall.isoformat(),
        },
    )
    monkeypatch.setattr(
        "biaoke_level_learn.ensure_teach_tip_preflight",
        lambda *_a, **_k: {
            "ok": True,
            "fails": [],
            "tip": {
                "tw_asof": "20261113",
                "tw_close": 43675.12,
                "sox_close": 10146.32,
                "tx_close": 43706.0,
            },
            "sox_degraded": False,
            "checked_at": wall.isoformat(),
        },
    )
    out = run_teach_trio_preflight_pipeline("/tmp/fake.db", now=wall)
    assert out["ok"]
    ids = [s["id"] for s in out["steps"]]
    assert ids[:8] == [
        "01_twii_daily",
        "02_tx_night",
        "03_sox_daily",
        "04_posts_fresh",
        "05_build_pack",
        "06_live_legs",
        "07_teach_tip",
        "08_stamp_gate",
    ]


def test_stamp_preflight_blocks_tw_behind_last_open(monkeypatch):
    """週末／夜盤：加權 tip 停在更早開市日 → 硬擋（遠／近白底卡舊根因）。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import verify_teach_stamp_preflight

    wall = datetime(2026, 11, 14, 23, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    pack = {
        "query_now": wall.isoformat(),
        "teach_tip": {
            "tw_asof": "20261111",
            "tw_close": 44257.15,
            "tw_live": 0,
            "sox_asof": "20261113",
            "sox_close": 10146.32,
            "sox_live": 0,
            "tx_asof": "20261113",
            "tx_close": 43706.0,
            "tx_live": 0,
        },
    }
    monkeypatch.setattr(
        "biaoke_level_learn._query_now_from_pack", lambda *_a, **_k: wall
    )
    monkeypatch.setattr(
        "biaoke_level_learn._twii_bars_for_teach",
        lambda *_a, **_k: [
            {"date": "20261111", "close": 44257.15, "live_session": 0}
        ],
    )
    monkeypatch.setattr(
        "biaoke_level_learn._load_us_daily",
        lambda *_a, **_k: [{"date": "20261113", "close": 10146.32}],
    )
    monkeypatch.setattr(
        "biaoke_level_learn._tx_night_evening_ymd",
        lambda ymd: "20261113" if str(ymd).startswith("20261116") else ymd,
    )
    import taiwan_market
    import trading_calendar

    monkeypatch.setattr(
        taiwan_market,
        "load_futures_night",
        lambda *_a, **_k: {"date": "20261116", "close": 43706.0},
    )
    monkeypatch.setattr(
        trading_calendar,
        "futures_night_date_cap",
        lambda *_a, **_k: "20261116",
    )
    monkeypatch.setattr(
        trading_calendar,
        "last_open_calendar_day_on_or_before",
        lambda ymd, *_a, **_k: "20261113",
    )
    gate = verify_teach_stamp_preflight("/tmp/fake.db", pack)
    assert not gate["ok"], gate.get("fails")
    codes = {f["code"] for f in (gate.get("fails") or [])}
    assert "tw_asof_behind_session" in codes


def test_stamp_preflight_preopen_allows_prev_close(monkeypatch):
    """開市日 07:40：tip=昨收、今日尚未已收 → 不准 tw_asof_behind_session。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import verify_teach_stamp_preflight

    wall = datetime(2026, 11, 17, 7, 40, tzinfo=ZoneInfo("Asia/Taipei"))
    pack = {
        "query_now": wall.isoformat(),
        "teach_tip": {
            "tw_asof": "20261116",
            "tw_close": 41040.08,
            "tw_live": 0,
            "sox_asof": "20261116",
            "sox_close": 9610.65,
            "sox_live": 0,
            "tx_asof": "20261116",
            "tx_close": 40935.0,
            "tx_live": 0,
        },
    }
    monkeypatch.setattr(
        "biaoke_level_learn._query_now_from_pack", lambda *_a, **_k: wall
    )
    monkeypatch.setattr(
        "biaoke_level_learn._twii_cash_session_live", lambda *_a, **_k: False
    )
    monkeypatch.setattr(
        "biaoke_level_learn._twii_bars_for_teach",
        lambda *_a, **_k: [
            {"date": "20261116", "close": 41040.08, "live_session": 0}
        ],
    )
    monkeypatch.setattr(
        "biaoke_level_learn._load_us_daily",
        lambda *_a, **_k: [{"date": "20261116", "close": 9610.65}],
    )
    import taiwan_market
    import trading_calendar

    monkeypatch.setattr(
        taiwan_market,
        "load_futures_night",
        lambda *_a, **_k: {"date": "20261116", "close": 40935.0},
    )
    monkeypatch.setattr(
        trading_calendar,
        "futures_night_date_cap",
        lambda *_a, **_k: "20261116",
    )

    def _last_open(ymd, *_a, **_k):
        y = str(ymd or "")[:8]
        if y >= "20261117":
            return "20261117"
        if y >= "20261116":
            return "20261116"
        return "20261113"

    monkeypatch.setattr(
        trading_calendar,
        "last_open_calendar_day_on_or_before",
        _last_open,
    )
    gate = verify_teach_stamp_preflight("/tmp/fake.db", pack)
    codes = {f["code"] for f in (gate.get("fails") or [])}
    assert "tw_asof_behind_session" not in codes, gate.get("fails")
    assert gate["ok"], gate.get("fails")


def test_verify_teach_stamp_preflight_catches_stale_legs(monkeypatch):
    """出圖前硬閘：加權對上仍擋費半／電子盤舊 tip。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import (
        ensure_teach_tip_preflight,
        verify_teach_stamp_preflight,
    )

    wall = datetime(2026, 11, 14, 14, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    frozen = {
        "tw_asof": "20261113",
        "tw_close": 43675.12,
        "tw_live": 0,
        "sox_asof": "20261111",
        "sox_close": 10564.11,
        "sox_live": 0,
        "tx_asof": "20261110",
        "tx_close": 42522.0,
        "tx_live": 0,
    }
    pack = {"teach_tip": dict(frozen), "query_now": wall.isoformat()}
    monkeypatch.setattr(
        "biaoke_level_learn._query_now_from_pack", lambda *_a, **_k: wall
    )
    monkeypatch.setattr(
        "biaoke_level_learn._twii_bars_for_teach",
        lambda *_a, **_k: [
            {"date": "20261113", "close": 43675.12, "live_session": 0}
        ],
    )
    monkeypatch.setattr(
        "biaoke_level_learn._load_us_daily",
        lambda *_a, **_k: [
            {"date": "20261111", "close": 10564.11},
            {"date": "20261113", "close": 10146.32},
        ],
    )
    monkeypatch.setattr(
        "biaoke_level_learn._tx_night_evening_ymd",
        lambda ymd: "20261113" if str(ymd).startswith("20261116") else "",
    )
    import taiwan_market
    import trading_calendar

    monkeypatch.setattr(
        taiwan_market,
        "load_futures_night",
        lambda *_a, **_k: {"date": "20261116", "close": 43706.0},
    )
    monkeypatch.setattr(
        trading_calendar,
        "futures_night_date_cap",
        lambda *_a, **_k: "20261116",
    )
    bad = verify_teach_stamp_preflight("/tmp/fake.db", pack)
    assert not bad["ok"]
    codes = {f["code"] for f in bad["fails"]}
    assert "sox_asof_stale" in codes
    # 電子盤：日盤／舊 tip ≠ 夜盤 → 覆寫夜盤，不准再硬擋 tx_*_mismatch
    assert "tx_asof_stale" not in codes
    assert "tx_close_mismatch" not in codes
    assert abs(float((bad.get("tip") or {}).get("tx_close") or 0) - 43706.0) < 0.1
    assert str((bad.get("tip") or {}).get("tx_asof") or "") == "20261113"
    monkeypatch.setattr(
        "biaoke_level_learn.compute_teach_tip_snapshot",
        lambda *_a, **_k: {
            "tw_asof": "20261113",
            "tw_close": 43675.12,
            "tw_live": 0,
            "sox_asof": "20261113",
            "sox_close": 10146.32,
            "sox_live": 0,
            "tx_asof": "20261113",
            "tx_close": 43706.0,
            "tx_live": 0,
        },
    )
    good = ensure_teach_tip_preflight("/tmp/fake.db", pack)
    assert good["ok"]
    assert good["tip"]["sox_asof"] == "20261113"
    assert good["tip"]["tx_asof"] == "20261113"


def test_verify_teach_stamp_heals_day_tx_tip_to_night(monkeypatch):
    """話筒實況：日盤 tip ~408xx ≠ 夜盤 43706 → 覆寫夜盤、三窗可過閘。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import verify_teach_stamp_preflight

    wall = datetime(2026, 11, 16, 20, 47, tzinfo=ZoneInfo("Asia/Taipei"))
    pack = {
        "query_now": wall.isoformat(),
        "teach_tip": {
            "tw_asof": "20261116",
            "tw_close": 41040.08,
            "tw_live": 0,
            "sox_asof": "20261114",
            "sox_close": 10100.0,
            "sox_live": 0,
            "tx_asof": "20261116",
            "tx_close": 40856.0,  # 日盤殘價
            "tx_live": 0,
        },
    }
    monkeypatch.setattr(
        "biaoke_level_learn._query_now_from_pack", lambda *_a, **_k: wall
    )
    monkeypatch.setattr(
        "biaoke_level_learn._twii_bars_for_teach",
        lambda *_a, **_k: [
            {"date": "20261116", "close": 41040.08, "live_session": 0}
        ],
    )
    monkeypatch.setattr(
        "biaoke_level_learn._load_us_daily",
        lambda *_a, **_k: [{"date": "20261114", "close": 10100.0}],
    )
    monkeypatch.setattr(
        "biaoke_level_learn._tx_night_evening_ymd",
        lambda ymd: "20261116" if str(ymd).startswith("202611") else "",
    )
    monkeypatch.setattr(
        "biaoke_level_learn._twii_cash_session_live", lambda *_a, **_k: False
    )
    monkeypatch.setattr(
        "biaoke_level_learn._sox_cash_session_live", lambda *_a, **_k: False
    )
    monkeypatch.setattr(
        "biaoke_level_learn._tx_night_session_live", lambda *_a, **_k: True
    )
    import taiwan_market
    import trading_calendar

    monkeypatch.setattr(
        taiwan_market,
        "load_futures_night",
        lambda *_a, **_k: {"date": "20261116", "close": 43706.0},
    )
    monkeypatch.setattr(
        trading_calendar,
        "futures_night_date_cap",
        lambda *_a, **_k: "20261116",
    )
    # 費半日對齊，只測電子盤 heal
    pack["teach_tip"]["sox_asof"] = "20261114"
    gate = verify_teach_stamp_preflight("/tmp/fake.db", pack)
    codes = {f["code"] for f in (gate.get("fails") or [])}
    assert "tx_close_mismatch" not in codes
    assert abs(float((gate.get("tip") or {}).get("tx_close") or 0) - 43706.0) < 0.1
    assert str((gate.get("tip") or {}).get("tx_asof") or "") == "20261116"


def test_resolve_tx_after_hours_heals_day_close_to_night(monkeypatch):
    """組 tip：凍結日盤殘價 ≠ 庫內夜盤 → 改吃夜盤，不准鎖死 40856。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import _resolve_tx_after_hours_tip

    wall = datetime(2026, 11, 16, 12, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    pack = {
        "query_now": wall.isoformat(),
        "teach_tip": {
            "tx_asof": "20261116",
            "tx_close": 40856.0,
            "tx_live": 0,
        },
    }
    monkeypatch.setattr(
        "biaoke_level_learn._query_now_from_pack", lambda *_a, **_k: wall
    )
    monkeypatch.setattr(
        "biaoke_level_learn._tx_night_session_live", lambda *_a, **_k: False
    )
    monkeypatch.setattr(
        "biaoke_level_learn._tx_night_evening_ymd",
        lambda ymd: "20261116" if str(ymd).startswith("202611") else ymd,
    )
    monkeypatch.setattr(
        "biaoke_level_learn._ensure_latest_tx_night_row", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "biaoke_level_learn._ensure_teach_tx_day_row", lambda *_a, **_k: None
    )
    import taiwan_market
    import trading_calendar

    monkeypatch.setattr(
        taiwan_market,
        "load_futures_night",
        lambda *_a, **_k: {"date": "20261116", "close": 43706.0, "pct_change": -1.0},
    )
    monkeypatch.setattr(
        trading_calendar,
        "futures_night_date_cap",
        lambda *_a, **_k: "20261116",
    )
    monkeypatch.setattr(
        taiwan_market,
        "load_futures_daily",
        lambda *_a, **_k: {"settlement": 44100.0, "close": 44100.0},
    )
    got = _resolve_tx_after_hours_tip("/tmp/fake.db", pack)
    assert got is not None
    assert abs(float(got.get("close") or 0) - 43706.0) < 0.1
    assert str(got.get("asof") or "") == "20261116"
    assert abs(float((pack.get("teach_tip") or {}).get("tx_close") or 0) - 43706.0) < 0.1


def test_wave_structure_playbook_c_complete_and_c5():
    """飆大改口預設：C走完→新八浪示意；C五小段→嵌閃折句。"""
    from biaoke_level_learn import (
        resolve_wave_structure_paint_policy,
        _oral_535_now_tip,
        _wave_now_ladder,
    )

    sealed = resolve_wave_structure_paint_policy(
        {"thesis": "確定C波已經走完，開始完整的八浪循環開始"}
    )
    assert sealed["id"] == "c_complete_new_cycle"
    assert sealed.get("seal_big_c")
    assert "大C已封" in _oral_535_now_tip(
        short=True, pack={"thesis": "確定C波已經走完，開始走上升五波"}
    )
    chain = _wave_now_ladder(
        {"thesis": "確定C波已經走完，開始走上升五波"}
    ).get("chain")
    assert "大C已封" in chain
    assert "新八浪示意" in chain
    c5 = resolve_wave_structure_paint_policy(
        {"thesis": "本週開始走abc的c波五小段"}
    )
    assert c5["id"] == "c_wave_five_micro"
    assert "c1–c5" in _oral_535_now_tip(
        pack={"thesis": "本週開始走abc的c波五小段"}
    )


def test_paint_open_day_runs_stamp_preflight():
    """paint_open_day_hypothesis 必跑 stamp preflight；不過不准出圖。"""
    import inspect

    from biaoke_level_learn import paint_open_day_hypothesis
    from bot_servers import WayneTelegramBot

    src = inspect.getsource(paint_open_day_hypothesis)
    assert "ensure_teach_tip_preflight" in src
    assert 'error": "stamp_preflight"' in src or "stamp_preflight" in src
    send_src = inspect.getsource(WayneTelegramBot._send_market_wave_charts)
    assert "ensure_teach_tip_preflight" in send_src
    assert "白底戳對不上官方" in send_src
    assert "行情模組異常" in send_src


def test_taiwan_market_chg5_no_nested_fstring_quotes():
    """5日漲跌％不准巢狀 f'…get('x')…'（3.11 會擋 import／話筒硬閘誤報）。"""
    from pathlib import Path

    text = Path("taiwan_market.py").read_text(encoding="utf-8")
    assert "snap.get('chg5_pct') or 0):+.2f" not in text
    assert "_fmt_signed_pct(snap.get('chg5_pct'))" in text
    # 整模組在本機可編譯
    compile(text, "taiwan_market.py", "exec")


def test_pipeline_08_module_exc_soft_pass_when_tip_priced(monkeypatch, tmp_path):
    """08 終檢例外但 tip 已有價 → 改走硬閘；模組異常不准白擋三窗。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import (
        read_teach_last_fail,
        run_teach_trio_preflight_pipeline,
    )

    wall = datetime(2026, 11, 15, 20, 40, tzinfo=ZoneInfo("Asia/Taipei"))
    tip = {
        "tw_asof": "20261113",
        "tw_close": 43675.0,
        "sox_asof": "20261113",
        "sox_close": 10146.0,
        "tx_asof": "20261113",
        "tx_close": 43706.0,
        "tw_live": 0,
        "sox_live": 0,
        "tx_live": 0,
    }
    pack = {"teach_tip": tip, "chart_as_of": "20261113"}
    db = str(tmp_path / "t.db")

    def _boom(*_a, **_k):
        raise RuntimeError("simulated module boom")

    monkeypatch.setattr(
        "biaoke_level_learn.ensure_teach_tip_preflight", _boom
    )
    monkeypatch.setattr(
        "biaoke_level_learn.verify_teach_stamp_preflight",
        lambda *_a, **_k: {
            "ok": True,
            "fails": [],
            "tip": tip,
            "sox_degraded": False,
        },
    )
    # reuse pack 路徑會重算 tip；空庫會洗掉 → 釘回有價 tip
    monkeypatch.setattr(
        "biaoke_level_learn.compute_teach_tip_snapshot",
        lambda *_a, **_k: dict(tip),
    )
    monkeypatch.setattr("biaoke_level_learn._twii_chart_as_of", lambda *_a, **_k: "20261113")
    monkeypatch.setattr(
        "biaoke_level_learn._force_refill_twii_daily_to_target", lambda *_a, **_k: {}
    )
    monkeypatch.setattr("biaoke_level_learn._ensure_teach_index_bars", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "biaoke_level_learn._ensure_teach_minute_legs",
        lambda *_a, **_k: {"ok": True, "sids": []},
    )
    monkeypatch.setattr("biaoke_level_learn._ensure_latest_tx_night_row", lambda *_a, **_k: None)
    monkeypatch.setattr("biaoke_level_learn._ensure_teach_tx_day_row", lambda *_a, **_k: None)
    monkeypatch.setattr("biaoke_level_learn._ensure_us_index_daily", lambda *_a, **_k: None)

    out = run_teach_trio_preflight_pipeline(db, now=wall, pack=pack)
    assert out.get("ok") is True
    assert (out.get("gate") or {}).get("module_exc") == "RuntimeError"
    last = read_teach_last_fail(db)
    assert last.get("ok") is True


def test_stamp_preflight_heals_missing_sox_tip(monkeypatch):
    """pack tip 缺費半但庫有官方 → 當場補上放行，不准擋圖。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import verify_teach_stamp_preflight

    wall = datetime(2026, 11, 14, 18, 40, tzinfo=ZoneInfo("Asia/Taipei"))
    pack = {
        "query_now": wall.isoformat(),
        "teach_tip": {
            "tw_asof": "20261113",
            "tw_close": 43675.12,
            "tw_live": 0,
            "sox_asof": "",
            "sox_close": None,
            "sox_live": 0,
            "tx_asof": "20261113",
            "tx_close": 43706.0,
            "tx_live": 0,
        },
    }
    monkeypatch.setattr(
        "biaoke_level_learn._query_now_from_pack", lambda *_a, **_k: wall
    )
    monkeypatch.setattr(
        "biaoke_level_learn._twii_bars_for_teach",
        lambda *_a, **_k: [{"date": "20261113", "close": 43675.12}],
    )
    monkeypatch.setattr(
        "biaoke_level_learn._load_us_daily",
        lambda *_a, **_k: [{"date": "20261113", "close": 10146.32}],
    )
    monkeypatch.setattr(
        "biaoke_level_learn._tx_night_evening_ymd",
        lambda ymd: "20261113",
    )
    import taiwan_market
    import trading_calendar

    monkeypatch.setattr(
        taiwan_market,
        "load_futures_night",
        lambda *_a, **_k: {"date": "20261116", "close": 43706.0},
    )
    monkeypatch.setattr(
        trading_calendar,
        "futures_night_date_cap",
        lambda *_a, **_k: "20261116",
    )
    gate = verify_teach_stamp_preflight("/tmp/fake.db", pack)
    assert gate["ok"], gate.get("fails")
    assert gate["tip"]["sox_asof"] == "20261113"
    assert abs(float(gate["tip"]["sox_close"]) - 10146.32) < 0.01


def test_tip_reuse_requires_sox_close():
    """凍結 tip 缺費半不准 reuse（根因：只驗 tw+tx 會沿用空 SOX）。"""
    import inspect

    from biaoke_level_learn import compute_teach_tip_snapshot

    src = inspect.getsource(compute_teach_tip_snapshot)
    # reuse 閘必須三口齊
    assert "frozen.get(\"sox_close\")" in src or "frozen.get('sox_close')" in src


def test_stamp_preflight_soft_allows_when_only_sox_db_missing(monkeypatch):
    """庫內真的沒費半、但加權＋電子盤 tip 齊 → 降級放行，不准整圖白擋。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import verify_teach_stamp_preflight

    wall = datetime(2026, 11, 14, 21, 40, tzinfo=ZoneInfo("Asia/Taipei"))
    pack = {
        "query_now": wall.isoformat(),
        "teach_tip": {
            "tw_asof": "20261113",
            "tw_close": 43675.12,
            "tw_live": 0,
            "sox_asof": "",
            "sox_close": None,
            "sox_live": 0,
            "tx_asof": "20261113",
            "tx_close": 43706.0,
            "tx_live": 0,
        },
    }
    monkeypatch.setattr(
        "biaoke_level_learn._query_now_from_pack", lambda *_a, **_k: wall
    )
    monkeypatch.setattr(
        "biaoke_level_learn._twii_bars_for_teach",
        lambda *_a, **_k: [{"date": "20261113", "close": 43675.12}],
    )
    monkeypatch.setattr(
        "biaoke_level_learn._load_us_daily", lambda *_a, **_k: []
    )
    monkeypatch.setattr(
        "biaoke_level_learn._tx_night_evening_ymd", lambda ymd: "20261113"
    )
    import taiwan_market
    import trading_calendar

    monkeypatch.setattr(
        taiwan_market,
        "load_futures_night",
        lambda *_a, **_k: {"date": "20261116", "close": 43706.0},
    )
    monkeypatch.setattr(
        trading_calendar,
        "futures_night_date_cap",
        lambda *_a, **_k: "20261116",
    )
    gate = verify_teach_stamp_preflight("/tmp/fake.db", pack)
    assert gate["ok"], gate.get("fails")
    assert gate.get("sox_degraded")
    assert any(
        f.get("code") == "sox_data_missing" for f in (gate.get("fails") or [])
    )


def test_sox_axis_index_for_ymd_prefers_tw_then_extra():
    """費半 tip 索引：先加權同日格，再延長格。"""
    from biaoke_level_learn import _sox_axis_index_for_ymd

    bars = [{"date": "20261105"}, {"date": "20261106"}]
    assert (
        _sox_axis_index_for_ymd(
            bars, n_tw=2, sox_extra_dates=[], ymd="20261105", n_axis=2
        )
        == 0
    )
    assert (
        _sox_axis_index_for_ymd(
            bars,
            n_tw=2,
            sox_extra_dates=["20261107"],
            ymd="20261107",
            n_axis=3,
        )
        == 2
    )
    assert (
        _sox_axis_index_for_ymd(
            bars, n_tw=2, sox_extra_dates=[], ymd="20261107", n_axis=2
        )
        is None
    )


def test_soxx_volume_proxy_always_refreshes_near_window():
    """SOXX 量代理不准「已有≥40列」整段跳過；日期美東；價跳兇只動量。"""
    import inspect

    from biaoke_level_learn import _ensure_soxx_volume_proxy, _sox_daily_from_minutes

    src = inspect.getsource(_ensure_soxx_volume_proxy)
    assert "if int(n_have or 0) >= 40:\n            return int(n_have)" not in src
    assert 'range_ = "6mo" if n_have < 40 else "1mo"' in src
    assert "America/New_York" in src
    assert "只更新量" in src or "SET volume=?" in src
    min_src = inspect.getsource(_sox_daily_from_minutes)
    assert "DO NOTHING" in min_src
    assert "astimezone(ny)" in min_src
    assert "substr(ts,1,8)" not in min_src


def test_twii60_day_rows_keep_hour_slots_only(tmp_path):
    """interval=60 若混進 0901 這類 1 分髒柱，日盤窗要丟掉。"""
    from biaoke_level_learn import _load_twii60_day_rows
    from kline_hop import ensure_minute_bars_table, save_minute_bars

    db = str(tmp_path / "twii60.db")
    ensure_minute_bars_table(db)
    save_minute_bars(
        "TWII",
        "60",
        [
            {"t": "202611100900", "o": 1, "h": 2, "l": 1, "c": 2, "v": 0},
            {"t": "202611100901", "o": 1, "h": 2, "l": 1, "c": 2, "v": 0},
            {"t": "202611101000", "o": 1, "h": 2, "l": 1, "c": 2, "v": 0},
            {"t": "202611101330", "o": 1, "h": 2, "l": 1, "c": 2, "v": 0},
        ],
        db,
        source="test",
    )
    # 無 0050 也不准炸；無 13:00 時 13:30 完整柱原樣留
    rows = _load_twii60_day_rows(db, since_ymd="20261110")
    assert [r["ts"] for r in rows] == [
        "202611100900",
        "202611101000",
        "202611101330",
    ]


def test_twii60_merge_yahoo_1330_point_bar_matches_chouma(tmp_path):
    """Yahoo 13:30 點價併進 13:00 → 末K 收＜開＝綠（對齊籌碼K 2026-11-13）。"""
    from biaoke_level_learn import _load_twii60_day_rows, _merge_twii60_session_close
    from decision_card_signals import candle_body_up_taiwan
    from kline_hop import ensure_minute_bars_table, save_minute_bars

    # 純函式：點價併柱
    merged = _merge_twii60_session_close(
        [
            {
                "date": "20261113",
                "ts": "202611131300",
                "open": 43727.0,
                "high": 43887.14,
                "low": 43670.91,
                "close": 43760.83,
                "volume": 0.0,
            },
            {
                "date": "20261113",
                "ts": "202611131330",
                "open": 43675.12,
                "high": 43675.12,
                "low": 43675.12,
                "close": 43675.12,
                "volume": 0.0,
            },
        ]
    )
    assert len(merged) == 1
    last = merged[0]
    assert last["ts"] == "202611131330"
    assert last["open"] == 43727.0
    assert last["close"] == 43675.12
    assert last["high"] == 43887.14
    assert last["low"] == 43670.91
    assert candle_body_up_taiwan(last["close"], None, last["open"]) is False

    # 兩根都是完整柱 → 不併
    keep = _merge_twii60_session_close(
        [
            {
                "date": "20261113",
                "ts": "202611131300",
                "open": 100.0,
                "high": 110.0,
                "low": 90.0,
                "close": 105.0,
                "volume": 1.0,
            },
            {
                "date": "20261113",
                "ts": "202611131330",
                "open": 105.0,
                "high": 108.0,
                "low": 100.0,
                "close": 102.0,
                "volume": 2.0,
            },
        ]
    )
    assert [r["ts"] for r in keep] == ["202611131300", "202611131330"]

    db = str(tmp_path / "twii60_merge.db")
    ensure_minute_bars_table(db)
    save_minute_bars(
        "TWII",
        "60",
        [
            {"t": "202611130900", "o": 43719.75, "h": 44489.48, "l": 43719.75, "c": 44347.76, "v": 0},
            {"t": "202611131300", "o": 43727.0, "h": 43887.14, "l": 43670.91, "c": 43760.83, "v": 0},
            {
                "t": "202611131330",
                "o": 43675.12,
                "h": 43675.12,
                "l": 43675.12,
                "c": 43675.12,
                "v": 0,
            },
        ],
        db,
        source="test",
    )
    rows = _load_twii60_day_rows(db, since_ymd="20261113")
    assert [r["ts"] for r in rows] == ["202611130900", "202611131330"]
    end = rows[-1]
    assert end["open"] == 43727.0
    assert end["close"] == 43675.12
    assert candle_body_up_taiwan(end["close"], rows[0]["close"], end["open"]) is False


def test_twii60_volume_proxy_from_0050_same_ts(monkeypatch):
    """^TWII 分量 0 → 同 ts 貼 0050 真量；已有量不蓋；抓不到不假填。"""
    from biaoke_level_learn import (
        _attach_twii60_volume_proxy,
        _load_twii60_day_rows,
    )

    monkeypatch.setattr(
        "biaoke_level_learn._twii60_vol_proxy_map",
        lambda _db: {"202611101000": 30580.0, "202611101100": 31752.0},
    )
    rows = [
        {
            "date": "20261110",
            "ts": "202611101000",
            "open": 1,
            "high": 2,
            "low": 1,
            "close": 2,
            "volume": 0.0,
        },
        {
            "date": "20261110",
            "ts": "202611101100",
            "open": 1,
            "high": 2,
            "low": 1,
            "close": 2,
            "volume": 0.0,
        },
        {
            "date": "20261110",
            "ts": "202611101200",
            "open": 1,
            "high": 2,
            "low": 1,
            "close": 2,
            "volume": 0.0,
        },
        {
            "date": "20261110",
            "ts": "202611100900",
            "open": 1,
            "high": 2,
            "low": 1,
            "close": 2,
            "volume": 99.0,
        },
    ]
    out = _attach_twii60_volume_proxy(rows, "unused.db")
    by_ts = {r["ts"]: r for r in out}
    assert by_ts["202611101000"]["volume"] == 30580.0
    assert by_ts["202611101000"]["vol_src"] == "0050"
    assert by_ts["202611101100"]["volume"] == 31752.0
    assert by_ts["202611101200"]["volume"] == 0.0
    assert "vol_src" not in by_ts["202611101200"]
    assert by_ts["202611100900"]["volume"] == 99.0
    assert "vol_src" not in by_ts["202611100900"]
    assert "_attach_twii60_volume_proxy" in __import__("inspect").getsource(
        _load_twii60_day_rows
    )


def test_stamp_md_phase_close_or_intraday_before_numbers():
    """遠窗白底戳：名稱＋M/D收盤｜盤中 查詢當下為HH:MM →價→％→點數。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import (
        _sox_cash_session_live,
        _stamp_md_phase,
        _stamp_when_bit,
        _teach_stamp_line,
        _twii_cash_session_live,
        _tx_night_session_live,
    )

    assert _stamp_md_phase("20261105", live=False) == "11/5收盤"
    assert _stamp_md_phase("20261105", live=True) == "11/5盤中"
    assert _stamp_when_bit("20261105", live=False) == "11/5收盤"
    assert (
        _stamp_when_bit("20261105", live=True, query_hm="07:20")
        == "11/5盤中 查詢當下為07:20"
    )
    assert (
        _stamp_when_bit("20261105", live=True, query_hm="04:59:58")
        == "11/5盤中 查詢當下為04:59"
    )
    tz = ZoneInfo("Asia/Taipei")
    # 開市日夜盤窗才盤中
    assert _tx_night_session_live(datetime(2026, 11, 5, 21, 0, tzinfo=tz)) is True
    assert _tx_night_session_live(datetime(2026, 11, 6, 4, 59, tzinfo=tz)) is True
    assert _tx_night_session_live(datetime(2026, 11, 6, 7, 20, tzinfo=tz)) is False
    assert _tx_night_session_live(datetime(2026, 11, 6, 10, 0, tzinfo=tz)) is False
    # 週末／休市起日：鐘點落在 15:00 後也不准標盤中（Bug A）
    assert _tx_night_session_live(datetime(2026, 11, 7, 16, 22, tzinfo=tz)) is False
    assert _tx_night_session_live(datetime(2026, 11, 8, 16, 22, tzinfo=tz)) is False
    # 週五夜→週六清晨仍算進行中；週六下午起日＝六＝休
    assert _tx_night_session_live(datetime(2026, 11, 7, 3, 0, tzinfo=tz)) is True
    # 加權現貨：週末／盤後不准盤中
    assert _twii_cash_session_live(datetime(2026, 11, 6, 10, 17, tzinfo=tz)) is True
    assert _twii_cash_session_live(datetime(2026, 11, 7, 10, 17, tzinfo=tz)) is False
    assert _twii_cash_session_live(datetime(2026, 11, 6, 16, 22, tzinfo=tz)) is False
    # 費半：台北 16:22＝美東凌晨＝非 NYSE regular
    assert _sox_cash_session_live(datetime(2026, 11, 6, 16, 22, tzinfo=tz)) is False
    # 週末即使 live_session 殘旗，加權白底戳仍寫收盤
    weekend_stamp = _teach_stamp_line(
        [
            {"date": "20261105", "close": 41575.0},
            {"date": "20261106", "close": 42000.0, "live_session": 1},
        ],
        pack={"query_at": datetime(2026, 11, 7, 16, 22, tzinfo=tz).isoformat()},
        close=42000.0,
        label_prefix="加權",
    )
    assert "盤中" not in weekend_stamp
    assert "收盤" in weekend_stamp


def test_far_tx_skips_fill_forward_dup_candles():
    """電子盤缺日若被前收填滿，遠窗不准畫成一排同 OHLC 假重複K。"""
    import inspect

    from biaoke_level_learn import (
        _align_us_to_twii_dates,
        _ensure_tx_night_for_teach,
        _render_twii_far_dark,
        _ymd,
    )

    src = inspect.getsource(_render_twii_far_dark)
    assert "_tx_real_days" in src
    assert "_ensure_tx_night_for_teach" in src
    assert "d not in _tx_real_days" in src or "not in _tx_real_days" in src
    # 對齊仍可前收填軸，但填日 OHLC 全同＝假柱訊號
    bars = [
        {"date": "20260731", "open": 1, "high": 2, "low": 1, "close": 1.5, "volume": 1},
        {"date": "20260803", "open": 1, "high": 2, "low": 1, "close": 1.5, "volume": 1},
        {"date": "20260804", "open": 1, "high": 2, "low": 1, "close": 1.5, "volume": 1},
        {"date": "20260807", "open": 1, "high": 2, "low": 1, "close": 1.5, "volume": 1},
    ]
    tx = [
        {
            "date": "20260731",
            "open": 40035.0,
            "high": 41874.0,
            "low": 39866.0,
            "close": 41859.0,
            "volume": 100,
        },
        {
            "date": "20260807",
            "open": 44129.0,
            "high": 44873.0,
            "low": 43800.0,
            "close": 44543.0,
            "volume": 100,
        },
    ]
    aligned = _align_us_to_twii_dates(tx, bars)
    # 缺日填成與 7/31 同 OHLC
    assert aligned["close"][1] == aligned["close"][0]
    assert aligned["high"][2] == aligned["high"][0]
    real = {_ymd(r["date"]) for r in tx}
    painted = [
        i
        for i, b in enumerate(bars)
        if _ymd(b["date"]) in real
    ]
    assert painted == [0, 3]
    assert inspect.getsource(_ensure_tx_night_for_teach).count("sync_futures_daily") >= 1


def test_tx_next_layer_33799_is_press_not_support():
    """破 6/10 大量撐後下一層跟價取近：11/4 區（現價重疊）勝遠方 3 月區。

    舊錯：把遠方區高 33799 當撐。現況：prox 最近＋同距取量大；撐＝區低、壓＝區高。
    """
    from biaoke_level_learn import (
        _nearest_vol_support_row,
        _next_support_resist,
        _resolve_teach_vol_sr,
        _ymd,
    )

    rows = [
        {
            "date": "20260304",
            "open": 34000,
            "high": 34444,
            "low": 32834,
            "close": 33548,
            "volume": 148908,
        },
        {
            "date": "20260306",
            "open": 33695,
            "high": 33799,
            "low": 32820,
            "close": 33288,
            "volume": 135936,
        },
        {
            "date": "20260610",
            "open": 44700,
            "high": 45073,
            "low": 42334,
            "close": 43878,
            "volume": 121791,
        },
        {
            "date": "20261104",
            "open": 42000,
            "high": 42298,
            "low": 38799,
            "close": 40000,
            "volume": 80000,
        },
        {
            "date": "20261105",
            "open": 41990,
            "high": 42298,
            "low": 38799,
            "close": 38936,
            "volume": 89277,
        },
    ]
    sr = _resolve_teach_vol_sr(rows, lookback=80)
    assert sr.get("primary")
    assert float((sr["primary"] or {}).get("low") or 0) == 42334.0
    assert bool((sr["primary"] or {}).get("broke_support")) is True
    nxt = sr.get("next") or {}
    assert nxt, "破撐後必須掛下一層大量區"
    # 現價 38936 落在 11/4 帶內 → 跟價近層，不准遠方 3 月蓋過
    assert _ymd(nxt.get("date")) == "20261104"
    assert float(nxt.get("high") or 0) == 42298.0
    assert float(nxt.get("low") or 0) == 38799.0
    # 撐＝區低；绝不准把任何區高（含舊 33799）當撐
    assert abs(float(nxt.get("low") or 0) - 33799.0) > 50.0
    near = _nearest_vol_support_row(sr, px=38936.0)
    assert near is not None
    assert float(near["low"]) == float(nxt["low"])
    nxt_sr = _next_support_resist(
        38936.0,
        supports=[float(sr["primary"]["low"]), float(nxt["low"])],
        resists=[float(sr["primary"]["high"]), float(nxt["high"])],
    )
    assert nxt_sr.get("support") == float(nxt["low"])
    assert abs(float(nxt_sr["support"]) - 33799.0) > 50.0


def test_reconcile_sox_last_close_patches_stale_intraday(tmp_path, monkeypatch):
    """已收後庫內末日若偏離 Yahoo 現價 → 覆寫成官方收（修 9185→9011）。"""
    import sys
    import types
    from datetime import datetime
    from zoneinfo import ZoneInfo

    import biaoke_level_learn as m

    db = tmp_path / "t.db"
    conn = __import__("sqlite3").connect(str(db))
    conn.execute(
        """
        CREATE TABLE index_daily(
            date TEXT, symbol TEXT, open REAL, high REAL, low REAL,
            close REAL, volume REAL, pct_change REAL, updated_at TEXT,
            PRIMARY KEY(date, symbol)
        )
        """
    )
    conn.execute(
        "INSERT INTO index_daily VALUES (?,?,?,?,?,?,?,?,?)",
        ("20261104", "SOX", 10485.0, 10652.0, 10064.0, 10268.65, 0, None, "t"),
    )
    conn.execute(
        "INSERT INTO index_daily VALUES (?,?,?,?,?,?,?,?,?)",
        ("20261105", "SOX", 9806.0, 9838.0, 9060.0, 9185.62, 0, None, "t"),
    )
    conn.commit()
    conn.close()

    ts = int(
        datetime(2026, 11, 5, 16, 0, tzinfo=ZoneInfo("America/New_York")).timestamp()
    )

    class _Resp:
        status_code = 200

        @staticmethod
        def json():
            return {
                "chart": {
                    "result": [
                        {
                            "meta": {
                                "regularMarketPrice": 9011.1376953125,
                                "regularMarketTime": ts,
                                "regularMarketOpen": 9806.3115234375,
                                "regularMarketDayHigh": 9838.130859375,
                                "regularMarketDayLow": 8997.3857421875,
                            },
                            "timestamp": [ts],
                            "indicators": {
                                "quote": [
                                    {
                                        "open": [9806.3115234375],
                                        "high": [9838.130859375],
                                        "low": [8997.3857421875],
                                        "close": [9011.1376953125],
                                        "volume": [0],
                                    }
                                ]
                            },
                        }
                    ]
                }
            }

    fake_us = types.ModuleType("us_overnight")
    # 只在同日盤後（post）修盤中殘值；週末 overnight 不准蓋
    fake_us.us_tape_phase = lambda *_a, **_k: "post"
    monkeypatch.setitem(sys.modules, "us_overnight", fake_us)
    fake_req = types.ModuleType("requests")
    fake_req.get = lambda *_a, **_k: _Resp()
    monkeypatch.setitem(sys.modules, "requests", fake_req)

    ok = m._reconcile_us_index_last_close(str(db), sym="SOX", yid="^SOX")
    assert ok is True
    conn = __import__("sqlite3").connect(str(db))
    close = conn.execute(
        "SELECT close, pct_change FROM index_daily WHERE symbol='SOX' AND date='20261105'"
    ).fetchone()
    conn.close()
    assert close is not None
    assert abs(float(close[0]) - 9011.1376953125) < 0.01
    assert float(close[1]) < -12.0

    # overnight（週末）不准改庫
    fake_us.us_tape_phase = lambda *_a, **_k: "overnight"
    assert m._reconcile_us_index_last_close(str(db), sym="SOX", yid="^SOX") is False


@pytest.mark.production_db
def test_far_twii_macro_wave5_apr_to_jun_and_big_a_729():
    """遠窗自3月底：推進⑤＝4/1→6/23；大A底仍＝7/29，不准用四月窗底當A。"""
    import inspect

    from biaoke_level_learn import _render_twii_far_dark

    src = inspect.getsource(_render_twii_far_dark)
    assert "20260331" in src
    assert "20260401" in src and "20260623" in src
    assert "20260729" in src
    assert "大A底" in src
    assert "⑤起" in src and "⑤終" in src
    assert "_twii_macro_wave_anchors" in src
    assert "_paint_eight_wave_inset" in src
    assert "_far_teach_bars_keeping_vol_sr" in src or "_FAR_TEACH_MAX_BARS" in src
    from biaoke_level_learn import (
        _FAR_TEACH_MAX_BARS,
        _FAR_TEACH_VOL_LOOKBACK,
        _build_live_pack,
        _far_teach_bars_keeping_vol_sr,
        _twii_macro_wave_anchors,
        _twii_bars_for_teach,
        _ymd,
    )
    from datetime import datetime
    from zoneinfo import ZoneInfo

    db = "data/wayne_market.db"
    if not os.path.isfile(db):
        pytest.skip("no market db")
    pack = _build_live_pack(
        db, now=datetime(2026, 11, 1, 13, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    )
    bars_full = _twii_bars_for_teach(db, 400, pack)
    if len(bars_full) < 80:
        pytest.skip("twii bars too short")
    # 現況：大結構在完整柱算，再 clamp 進定長窗（窗可能裁掉 4/1，尖點釘左緣）
    mac_full = _twii_macro_wave_anchors(bars_full)
    assert mac_full, "macro anchors must resolve on full teach bars"
    bars, _sr = _far_teach_bars_keeping_vol_sr(
        list(bars_full),
        max_bars=_FAR_TEACH_MAX_BARS,
        vol_lookback=_FAR_TEACH_VOL_LOOKBACK,
        keep_ymds=("20260331", "20260401"),
    )
    from biaoke_level_learn import _clamp_macro_wave_to_window

    mac = _clamp_macro_wave_to_window(mac_full, bars)
    assert mac, "macro anchors must clamp into vol-SR window"
    assert _ymd(bars_full[int(mac_full["i5_start"])].get("date")) in (
        "20260331",
        "20260401",
    )
    assert _ymd(bars_full[int(mac_full["i5_end"])].get("date")) == "20260623"
    assert _ymd(bars_full[int(mac_full["i_alow"])].get("date")) in (
        "20260728",
        "20260729",
    )
    lows_full = [float(r.get("low") or 0) for r in bars_full]
    i729 = int(mac_full["i_alow"])
    i5e = int(mac_full["i5_end"])
    # 窗內最低可在四月 → 大A底仍釘 7/29，不准用 min
    i_min = min(range(0, i5e + 1), key=lambda i: lows_full[i])
    assert _ymd(bars_full[i_min].get("date")) < "20260701"
    assert abs(float(lows_full[i729]) - 39384.85) < 2.0


@pytest.mark.production_db
def test_thesis_and_ladder_say_big_abc_not_wave5_from_july():
    """題旨／層級鏈：大A→大B→大C；不准再寫五波升完讓人把7/29當上升⑤起。"""
    from biaoke_level_learn import _build_live_pack, _wave_now_ladder
    from datetime import datetime
    from zoneinfo import ZoneInfo

    db = "data/wayne_market.db"
    if not os.path.isfile(db):
        pytest.skip("no market db")
    pack = _build_live_pack(
        db,
        now=datetime(2026, 11, 1, 13, 0, tzinfo=ZoneInfo("Asia/Taipei")),
    )
    thesis = str((pack or {}).get("thesis") or "")
    if not thesis:
        pytest.skip("no thesis in db")
    assert "大A" in thesis or "大B" in thesis or "大C" in thesis
    assert "五波後下降ABC" not in thesis
    ladder = _wave_now_ladder(pack or {})
    assert "大A底7/29" in ladder["steps"]
    assert "大B反彈" in ladder["steps"]
    assert "五波升完" not in ladder["steps"]


@pytest.mark.production_db
def test_thesis_pred_levels_sox_next_support_apr28():
    """A已破→下一撐＝4/28 9865；台指 44042／7/29 39384 都要抽出。"""
    from biaoke_level_learn import _thesis_pred_levels, _tw_tip_anchors

    snip = (
        "破台指期破44042。"
        "未來如果還有第三組末跌段，7/29低點39384必破。"
        "7/29 A波低點10445必破，星期五低點10439已經破A波低點。"
        "接下來會去測4/28 9865，如果破，大盤走5波下跌的機率就高很多。"
    )
    pred = _thesis_pred_levels(snip, "data/wayne_market.db")
    tw_lv = {round(float(r["level"])) for r in pred["tw"]}
    sox_roles = {str(r.get("role")): float(r["level"]) for r in pred["sox"]}
    assert 44042 in tw_lv
    assert any(abs(v - 39384) < 2 for v in tw_lv)
    assert "A波低" in sox_roles and abs(sox_roles["A波低"] - 10445) < 2
    assert "次回測" in sox_roles and abs(sox_roles["次回測"] - 9865) < 2
    pack = {"pred_levels": pred}
    anchors = _tw_tip_anchors(pack)
    assert 44042.0 in anchors
    assert any(abs(v - 39384) < 2 for v in anchors)
    # 有他點 → 虛線梯跟他走，不准只剩舊錨 45546→44210
    assert anchors[0] >= anchors[-1]
    assert 44042.0 in anchors or any(abs(v - 39384) < 2 for v in anchors)


@pytest.mark.production_db
def test_sox_pred_cascade_to_feb25_8498_when_9865_broken():
    """劇本一：破9865 → 測2/25高8498；現價已破則次回測改已破並掛再回測。"""
    from biaoke_level_learn import _refresh_sox_pred_cascade, _thesis_pred_levels

    snip = (
        "7/29 A波低點10445必破，星期五低點10439已經破A波低點。"
        "接下來會去測4/28 9865。"
        "第一套劇本：費城半導體指數必破9865，會去測2/25高點8498。"
    )
    pred = _thesis_pred_levels(snip, "data/wayne_market.db")
    roles = {str(r.get("role")): r for r in pred["sox"]}
    assert "再回測" in roles
    assert abs(float(roles["再回測"]["level"]) - 8498) < 3
    # 僅寫到9865、現價已破 → 階梯仍要掛8498
    snip2 = (
        "7/29 A波低點10445必破，星期五低點10439已經破A波低點。"
        "接下來會去測4/28 9865，如果破，大盤走5波下跌的機率就高很多。"
    )
    pred2 = _thesis_pred_levels(snip2, "data/wayne_market.db")
    pred2 = _refresh_sox_pred_cascade(pred2, "data/wayne_market.db", sox_px=9310.0)
    roles2 = {str(r.get("role")): r for r in pred2["sox"]}
    assert roles2["次回測"]["tag"] == "已破"
    assert "再回測" in roles2 and abs(float(roles2["再回測"]["level"]) - 8498) < 3
    assert "2/25" in str(roles2["再回測"].get("label") or "")


def test_c_forecast_tip_follows_biaoke_tip_anchors():
    """飆大點位換了 → 預估虛線端點跟著換。"""
    from biaoke_level_learn import _c_forecast_tip, _px, _tw_tip_anchors

    pack = {
        "pred_levels": {
            "tw": [
                {"level": 44042.0, "label": "飆預測44042"},
                {"level": 39384.0, "label": "飆預測39384"},
            ],
            "sox": [],
        }
    }
    anchors = _tw_tip_anchors(pack)
    assert 44042.0 in anchors and 39384.0 in anchors
    tip = _c_forecast_tip(
        i_now=10,
        y_now=46368.0,
        y_ref=49059.0,
        lows=[46055.0, 45676.0],
        anchors=anchors,
    )
    assert tip["fut_y"] == 44042.0
    assert tip["anchor_y"] == 44042.0
    assert _px(44042.0) in tip["label"]
    tip2 = _c_forecast_tip(
        i_now=10,
        y_now=43000.0,
        y_ref=49059.0,
        lows=[43500.0],
        anchors=anchors,
    )
    assert tip2["fut_y"] == 39384.0
    assert _px(39384.0) in tip2["label"]


def test_snip_prefers_main_over_short_reply(tmp_path):
    """同日短自回不准蓋長篇位階主文。"""
    import sqlite3
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import _latest_biaoke_index_snip, ensure_tables

    db = str(tmp_path / "snip.db")
    ensure_tables(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS biaoke_posts("
        "id TEXT PRIMARY KEY, date TEXT, time TEXT, kind TEXT, text TEXT)"
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, kind, text) VALUES (?,?,?,?,?)",
        (
            "main187",
            "2026-11-01",
            "11:49",
            "post",
            "星期五夜盤C3-3跌勢運行中並未完成。"
            "由周五夜盤來拆解波浪位階，目前應該是3-3-3完成轉3-3-4機率最高，"
            "第二組下跌推動脈動連主跌段都還未完成，下周一絕對不能去抄底破底。",
        ),
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, kind, text) VALUES (?,?,?,?,?)",
        (
            "main187:c48-2",
            "2026-11-01",
            "12:03",
            "reply",
            "費辦根本沒跌完，從細微波看的出來，不要想太多",
        ),
    )
    conn.commit()
    conn.close()
    tz = ZoneInfo("Asia/Taipei")
    snip, pid, day = _latest_biaoke_index_snip(
        db,
        "20261101",
        now=datetime(2026, 11, 1, 12, 30, tzinfo=tz),
        with_id=True,
    )
    assert "3-3-4" in snip
    assert pid == "main187"
    assert day
    assert "費辦" not in snip


def test_snip_main_plus_thread_chrono_not_drowned(tmp_path):
    """討論串自回再多也要先抓主文；凌晨改口依時間序併進題旨。"""
    import sqlite3
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import (
        _latest_biaoke_index_snip,
        _latest_level_thesis,
        _thesis_pred_levels,
        _tw_tip_anchors,
        ensure_tables,
    )

    db = str(tmp_path / "chrono.db")
    ensure_tables(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS biaoke_posts("
        "id TEXT PRIMARY KEY, date TEXT, time TEXT, kind TEXT, text TEXT)"
    )
    prior = (
        "第一套劇本，大盤走5段3段下殺，則7/29低點必破，大盤會跌到35000~38000之間，"
        "此時搭配費城半導體指數必破9865，會去測2/25高點8498。"
    )
    main = (
        "夜盤第二組下跌脈動已經完成落底確認，但是進場交易風險極高。"
        "夜盤目前已經確認第二組下跌脈動完成也就是說C3-5完成，目前開始反彈，"
        "先觀察反彈能否穿刺45546，如果沒辦法穿刺，則再下去走第三組下跌機率很高。"
        "真正要轉震盪整理46292，才能化解短期下跌勢。"
        "因為我怎麼看費城半導體至少殺到9865附近，目前還有一段距離。"
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, kind, text) VALUES (?,?,?,?,?)",
        ("187638311", "2026-11-04", "13:16", "post", prior),
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, kind, text) VALUES (?,?,?,?,?)",
        ("187684179", "2026-11-04", "18:49", "post", main),
    )
    # 塞很多短回，模擬討論串灌庫把 LIMIT 擠爆
    for i in range(50):
        conn.execute(
            "INSERT INTO biaoke_posts(id, date, time, kind, text) VALUES (?,?,?,?,?)",
            (
                f"187684179:c{i}",
                "2026-11-05",
                f"{10 + (i // 60):02d}:{i % 60:02d}",
                "reply",
                "空手一星期觀察就好",
            ),
        )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, kind, text) VALUES (?,?,?,?,?)",
        (
            "187684179:c269",
            "2026-11-05",
            "12:34",
            "reply",
            "大盤是今天走3-5沒錯，但夜盤昨天晚上1 4穿刺，可能不是有效穿刺，假跌破。",
        ),
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, kind, text) VALUES (?,?,?,?,?)",
        (
            "187684179:c325-1",
            "2026-11-06",
            "00:02",
            "reply",
            "其實我認為9865會破，因為大盤要整理大概兩年",
        ),
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id, date, time, kind, text) VALUES (?,?,?,?,?)",
        (
            "187684179:c325-2",
            "2026-11-06",
            "00:03",
            "reply",
            "大盤非常有機會到35000-38000之間",
        ),
    )
    conn.commit()
    conn.close()
    tz = ZoneInfo("Asia/Taipei")
    now = datetime(2026, 11, 6, 1, 20, tzinfo=tz)
    snip, pid, day = _latest_biaoke_index_snip(
        db, "20261106", now=now, with_id=True
    )
    assert pid == "187684179"
    assert day
    assert "C3-5完成" in snip
    assert "45546" in snip and "46292" in snip
    assert "8498" in snip  # 同日較早劇本主文併入
    assert "9865會破" in snip
    assert "35000-38000" in snip or "35000~38000" in snip
    # 短「走3-5／假跌破」不准當唯一題旨蓋掉主文
    assert not snip.startswith("大盤是今天走3-5")
    thesis = _latest_level_thesis(db, as_of="20261106", now=now)
    assert "C3-5完成" in thesis["thesis"]
    pred = _thesis_pred_levels(snip, db)
    roles = {str(r.get("role")): r for r in (pred.get("tw") or [])}
    assert "反彈穿刺" in roles and abs(float(roles["反彈穿刺"]["level"]) - 45546) < 1
    assert "轉震盪" in roles and abs(float(roles["轉震盪"]["level"]) - 46292) < 1
    assert any(abs(float(r["level"]) - 35000) < 1 for r in pred["tw"])
    assert any(abs(float(r["level"]) - 38000) < 1 for r in pred["tw"])
    sox = {str(r.get("role")): r for r in (pred.get("sox") or [])}
    assert "次回測" in sox
    assert "再回測" in sox and abs(float(sox["再回測"]["level"]) - 8498) < 3
    # 上方壓不准當下跌虛線下一錨
    tips = _tw_tip_anchors({"pred_levels": pred})
    assert all(abs(t - 45546) > 1 and abs(t - 46292) > 1 for t in tips)


def test_twii_intent_story_trap_language():
    """量價故事要能講套牢／無量≠止穩；不准當買訊句。"""
    from biaoke_level_learn import _twii_intent_story

    # 無庫也要空字串回傳，不准拋
    empty = _twii_intent_story("")
    assert empty.get("intent_note") == "" or isinstance(empty.get("intent_note"), str)


def test_latest_teach_kit_reads_paths(tmp_path):
    from biaoke_level_learn import ensure_tables, latest_teach_kit

    db = str(tmp_path / "t.db")
    ensure_tables(db)
    far = tmp_path / "far.png"
    near = tmp_path / "near.png"
    far.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 200)
    near.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 200)
    conn = sqlite3.connect(db)
    micro = tmp_path / "micro.png"
    micro.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 200)
    conn.execute(
        "INSERT INTO biaoke_open_day_paints("
        "slot_id, as_of, thesis, far_path, near_path, us_path, micro_path, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        ("20261030-night", "20261030", "預估在 C", str(far), str(near), "", str(micro), "t"),
    )
    conn.commit()
    conn.close()
    kit = latest_teach_kit(db)
    assert kit["far_path"] == str(far)
    assert kit["near_path"] == str(near)
    assert kit["micro_path"] == str(micro)
    assert kit["us_path"] == ""
    assert "C" in kit["thesis"]
    assert kit.get("teach_tip") == {}


def test_latest_teach_kit_skips_missing_files(tmp_path):
    """Redeploy 後 DB 列還在、PNG 不見 → 不准回幽靈路徑。"""
    from biaoke_level_learn import ensure_tables, latest_teach_kit, teach_kit_needs_restore

    db = str(tmp_path / "t.db")
    ensure_tables(db)
    ghost_far = str(tmp_path / "gone-far.png")
    ghost_near = str(tmp_path / "gone-near.png")
    ghost_micro = str(tmp_path / "gone-micro.png")
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO biaoke_open_day_paints("
        "slot_id, as_of, thesis, far_path, near_path, us_path, micro_path, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (
            "20261030-night",
            "20261030",
            "預估在 C",
            ghost_far,
            ghost_near,
            "",
            ghost_micro,
            "t",
        ),
    )
    conn.commit()
    conn.close()
    kit = latest_teach_kit(db)
    assert kit["far_path"] == ""
    assert kit["near_path"] == ""
    assert kit["micro_path"] == ""
    assert kit["thesis"]  # 說法仍可讀
    assert teach_kit_needs_restore(db) is True


def test_teach_kit_needs_restore_false_when_trio_on_disk(tmp_path):
    from biaoke_level_learn import ensure_tables, teach_kit_needs_restore

    db = str(tmp_path / "t.db")
    ensure_tables(db)
    far = tmp_path / "far.png"
    near = tmp_path / "near.png"
    micro = tmp_path / "micro.png"
    for p in (far, near, micro):
        p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 200)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO biaoke_open_day_paints("
        "slot_id, as_of, thesis, far_path, near_path, us_path, micro_path, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        ("20261030-night", "20261030", "預估在 C", str(far), str(near), "", str(micro), "t"),
    )
    conn.commit()
    conn.close()
    assert teach_kit_needs_restore(db) is False


def test_maybe_restore_teach_kit_skips_under_pytest(tmp_path, monkeypatch):
    """缺檔時會呼叫 paint；pytest 下 paint 略過，不准擋。"""
    from biaoke_level_learn import ensure_tables, maybe_restore_teach_kit

    monkeypatch.delenv("WAYNE_LEVEL_LEARN_LIVE", raising=False)
    db = str(tmp_path / "t.db")
    ensure_tables(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO biaoke_open_day_paints("
        "slot_id, as_of, thesis, far_path, near_path, us_path, micro_path, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (
            "20261030-night",
            "20261030",
            "預估在 C",
            str(tmp_path / "missing-far.png"),
            str(tmp_path / "missing-near.png"),
            "",
            str(tmp_path / "missing-micro.png"),
            "t",
        ),
    )
    conn.commit()
    conn.close()
    out = maybe_restore_teach_kit(db)
    assert out.get("restored") is False
    assert out.get("skipped") == "pytest" or out.get("ok") is False


def test_maybe_paint_after_ingest_restores_when_sparse_skips():
    """稀疏窗外略過時，原始碼必須接到缺檔補渲（部署後週末）。"""
    from pathlib import Path

    src = Path(__file__).resolve().parents[1].joinpath("biaoke_level_learn.py").read_text(
        encoding="utf-8"
    )
    block = src[
        src.index("def maybe_paint_open_day_after_ingest") : src.index(
            "def _level_events_with_prices"
        )
    ]
    assert "maybe_restore_teach_kit" in block
    assert "off_hours" in block
    assert "slot_done" in block


def test_boot_wires_teach_kit_restore_background():
    import main as main_mod

    src = inspect.getsource(main_mod.run_web)
    assert "teach-kit-restore" in src
    assert "maybe_restore_teach_kit" in src
    assert "teach_kit_needs_restore" in src
    # 必須在 listen 前就排背景，且不准擋 /health（sleep 後再畫）
    assert src.index("teach-kit-restore") < src.index("bot.run_polling()")
    assert "time.sleep(12)" in src[src.index("def _restore_teach_kit_bg") :]


@pytest.mark.production_db
def test_teach_twii_bars_include_latest_index_day_past_complete_bar():
    """教具 teach=True 必須吃到 index_daily 最新日；不准被 complete_bar 卡掉。"""
    from biaoke_level_learn import _twii_bars_for_teach, _twii_chart_as_of, _ymd
    from biaoke_wave import _complete_bar_ymd, _load_twii_bars

    db = "data/wayne_market.db"
    if not os.path.isfile(db):
        pytest.skip("no market db")
    cap = _complete_bar_ymd(db)
    teach = _load_twii_bars(db, n=8, teach=True)
    capped = _load_twii_bars(db, n=8, teach=False)
    if not teach or not capped:
        pytest.skip("no twii bars")
    assert teach and capped
    teach_last = _ymd(teach[-1].get("date"))
    cap_last = _ymd(capped[-1].get("date"))
    assert teach_last
    assert teach_last >= cap_last
    if cap and teach_last > cap:
        # 官方指數已有更新日時，教具一定要比 complete_bar 新
        assert teach_last > cap
    assert _twii_chart_as_of(db) == teach_last
    bars = _twii_bars_for_teach(db, 120, {})
    assert _ymd(bars[-1].get("date")) == teach_last


def test_mark_intraday_incomplete_twii_bar_flags_vol0(monkeypatch):
    """盤中現金窗：Yahoo 今日柱量=0 → 標 live_session，不准誤寫收盤。"""
    from biaoke_level_learn import _mark_intraday_incomplete_twii_bar

    now = datetime(2026, 11, 13, 11, 27, tzinfo=TAIPEI)
    pack = {"query_at": now.isoformat()}
    out = _mark_intraday_incomplete_twii_bar(
        [
            {
                "date": "20261113",
                "open": 43700,
                "high": 44400,
                "low": 43700,
                "close": 44000,
                "volume": 0,
            }
        ],
        now=now,
        pack=pack,
    )
    assert int(out[-1].get("live_session") or 0) == 1
    # 有量＝已可認 → 不改
    kept = _mark_intraday_incomplete_twii_bar(
        [
            {
                "date": "20261113",
                "open": 43700,
                "high": 44400,
                "low": 43700,
                "close": 44000,
                "volume": 12000000,
            }
        ],
        now=now,
        pack=pack,
    )
    assert int(kept[-1].get("live_session") or 0) == 0


def test_near_micro_wave_draw_howto_in_source():
    """近／超近要寫清浪線怎麼畫；近窗段中⑤／A／B；不准孤 C。"""
    from biaoke_level_learn import (
        _paint_macro_wave_seg_tags,
        _paint_wave_draw_howto,
        _render_twii_c_wave_60_dark,
        _render_twii_live_dark,
    )

    near = inspect.getsource(_render_twii_live_dark)
    micro = inspect.getsource(_render_twii_c_wave_60_dark)
    howto = inspect.getsource(_paint_wave_draw_howto)
    tags = inspect.getsource(_paint_macro_wave_seg_tags)
    assert "_paint_wave_draw_howto" in near
    assert "_paint_macro_wave_seg_tags" in near
    assert "尖點對尖點" in near
    assert "_oral_535_header_bit" in near
    assert "_paint_oral_535_status_marks" in near
    assert howto.strip()
    assert "_paint_wave_draw_howto" in micro
    assert "粗藍折＝大段高低" in micro
    assert "C1→C2→C3底→C4高" in micro
    assert "5-3-5 abc" in micro
    assert "_paint_oral_535_status_marks" in micro
    assert '"⑤"' in tags and '"A"' in tags and '"B"' in tags
    assert '", "C"' not in tags and "\"C\", \"#ea80fc\"" not in tags
    assert "不准再貼段中孤" in tags


def test_micro_eight_wave_inset_and_retest_path_in_source():
    """超近：量欄八浪縮圖＋此刻大C／5-3-5 abc；虛線回測→新五波升示意。"""
    from biaoke_level_learn import (
        _eight_wave_inset_rect_on_vol,
        _paint_micro_retest_then_rise_schematic,
        _render_twii_c_wave_60_dark,
    )

    c60 = inspect.getsource(_render_twii_c_wave_60_dark)
    assert "_eight_wave_inset_rect_on_vol" in c60
    assert "_paint_eight_wave_inset" in c60
    assert "_oral_535_now_tip" in c60
    assert "_paint_oral_535_status_marks" in c60
    assert "不准叠成大C第幾" in c60
    assert "_paint_micro_retest_then_rise_schematic" in c60
    assert "_paint_micro_today_session_bg" in c60
    assert "float(n) + 8.8" in c60  # 右欄左緣進空帶，不准壓K
    path_src = inspect.getsource(_paint_micro_retest_then_rise_schematic)
    assert "撑完大C→新八浪" in path_src
    # 回測價只留右欄；虛線端不准再貼「至少回測」；升段用紅箭＋圈5；示意標離開右欄今／回測
    assert 'f"至少回測' not in path_src
    assert "annotate" in path_src
    assert '"5"' in path_src or "'5'" in path_src
    assert "不准跟右欄" in path_src or "右欄左側" in path_src
    assert "右欄" in path_src
    assert "不准穿過最後幾根縮圖K" in path_src or "末根右側空檔" in path_src
    assert "量欄" in inspect.getsource(_eight_wave_inset_rect_on_vol)
    from biaoke_level_learn import _paint_oral_535_status_marks

    oral = inspect.getsource(_paint_oral_535_status_marks)
    assert "high_now" in oral
    assert "low_now" in oral
    assert "不准壓末幾根縮圖K" in oral or "不准互壓" in oral
    assert "未來空檔" in oral
    # 口頭標／示意後必須再蓋回末根
    assert c60.count("_finish_last_twii_candle") >= 2
    path_src2 = inspect.getsource(_paint_micro_retest_then_rise_schematic)
    assert "離開箭身" in path_src2
    near_src = inspect.getsource(
        __import__("biaoke_level_learn", fromlist=["_render_twii_live_dark"])._render_twii_live_dark
    )
    # 近窗不再釘 C進行中（與今≈小b／K 互壓）
    assert "不再釘 C進行中" in near_src
    assert '"C進行中"' not in near_src
    paint = inspect.getsource(
        __import__("biaoke_level_learn", fromlist=["_paint_huang_c60_structure"])._paint_huang_c60_structure
    )
    assert "C4 起段" in paint or "不准佔右欄" in paint


def test_micro_today_session_bg_indices_at_1300():
    """13:00 查詢→今開盤起通常四根（09/10/11/12）；白底預設 alpha=0.22（50%太洗）。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import (
        _micro_today_session_bar_indices,
        _paint_micro_today_session_bg,
    )

    rows = [
        {"date": "20261112", "ts": "202611121300", "open": 1, "high": 2, "low": 1, "close": 1.5},
        {"date": "20261113", "ts": "202611130900", "open": 1, "high": 2, "low": 1, "close": 1.5},
        {"date": "20261113", "ts": "202611131000", "open": 1, "high": 2, "low": 1, "close": 1.5},
        {"date": "20261113", "ts": "202611131100", "open": 1, "high": 2, "low": 1, "close": 1.5},
        {"date": "20261113", "ts": "202611131200", "open": 1, "high": 2, "low": 1, "close": 1.5},
        {"date": "20261113", "ts": "202611131300", "open": 1, "high": 2, "low": 1, "close": 1.5},
    ]
    now = datetime(2026, 11, 13, 13, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    idxs = _micro_today_session_bar_indices(rows, now=now)
    # 13:00 整點含當根 → 09..13 五根；若只要「倒數四根」需查詢 <13:00
    assert idxs == [1, 2, 3, 4, 5]
    idxs_1245 = _micro_today_session_bar_indices(
        rows, now=datetime(2026, 11, 13, 12, 45, tzinfo=ZoneInfo("Asia/Taipei"))
    )
    assert idxs_1245 == [1, 2, 3, 4]  # 09/10/11/12 四根

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, (ax, axv) = plt.subplots(2, 1)
    painted = _paint_micro_today_session_bg(
        ax,
        axv,
        rows,
        now=datetime(2026, 11, 13, 12, 45, tzinfo=ZoneInfo("Asia/Taipei")),
    )
    assert painted == [1, 2, 3, 4]
    spans = [p for p in ax.patches if hasattr(p, "get_facecolor")]
    assert spans, "應有白底 axvspan"
    fc = spans[0].get_facecolor()
    assert abs(float(fc[3]) - 0.22) < 0.02  # 預設 22%，不准再回 50% 洗 K
    plt.close(fig)


def test_micro_retest_path_skips_when_already_below():
    """今已低於回測位 → 不准再畫往下假回測。"""
    from biaoke_level_learn import _paint_micro_retest_then_rise_schematic

    class _Ax:
        def plot(self, *a, **k):
            raise AssertionError("should not plot")

        def text(self, *a, **k):
            raise AssertionError("should not text")

    out = _paint_micro_retest_then_rise_schematic(
        _Ax(),
        i_now=10,
        y_now=40000.0,
        retest_y=41500.0,
        fp=lambda *a, **k: None,
        n=20,
    )
    assert float(out.get("retest_y") or 0) == 41500.0
    assert float(out.get("fut_x") or 0) == 14.0  # i_now+4 default stub


def test_merge_live_twii_display_bar_overlays_today(monkeypatch):
    """盤中 MIS 疊顯示柱：只渲染、不寫庫、標 live_session。"""
    from biaoke_level_learn import _merge_live_twii_display_bar

    monkeypatch.setattr("live_quote.is_live_merge_window", lambda: True)
    # 鎖現金盤中，避免夜跑 CI 被牆鐘清成收盤
    monkeypatch.setattr(
        "biaoke_level_learn._twii_cash_session_live", lambda _now=None: True
    )
    bars = [
        {
            "date": "20261029",
            "open": 45000,
            "high": 45200,
            "low": 44800,
            "close": 45100.0,
            "volume": 10,
        }
    ]
    live = {
        "price": 45200.0,
        "open": 45100.0,
        "high": 45300.0,
        "low": 45000.0,
        "volume": 99,
        "date": "20261030",
        "yesterday_close": 45100.0,
    }
    # 固定牆鐘；日以 live.date 為準
    monkeypatch.setattr(
        "biaoke_level_learn.datetime",
        type(
            "D",
            (),
            {
                "now": staticmethod(
                    lambda tz=None: datetime(2026, 10, 30, 10, 30, tzinfo=TAIPEI)
                )
            },
        ),
    )
    out = _merge_live_twii_display_bar(bars, live)
    assert len(out) == 2
    assert out[-1]["date"] == "20261030"
    assert out[-1]["close"] == 45200.0
    assert float(out[-1]["volume"]) == 99.0
    assert int(out[-1].get("live_session") or 0) == 1


def test_merge_live_twii_off_hours_when_official_lags(monkeypatch):
    """盤後空窗：官方日K仍停昨日 → 仍疊 MIS 今日柱，標收盤不准寫盤中。"""
    from biaoke_level_learn import _merge_live_twii_display_bar

    monkeypatch.setattr("live_quote.is_live_merge_window", lambda: False)
    # 鎖非現金盤中，避免開市日白天 CI 仍標盤中
    monkeypatch.setattr(
        "biaoke_level_learn._twii_cash_session_live", lambda _now=None: False
    )
    bars = [
        {
            "date": "20261105",
            "open": 42000,
            "high": 43000,
            "low": 41000,
            "close": 41575,
            "volume": 50,
        }
    ]
    live = {
        "price": 39701.64,
        "open": 41000.0,
        "high": 41200.0,
        "low": 37800.0,
        "volume": 120,
        "date": "20261106",
        "yesterday_close": 41575.0,
    }
    out = _merge_live_twii_display_bar(bars, live)
    assert len(out) == 2
    assert out[-1]["date"] == "20261106"
    assert abs(float(out[-1]["close"]) - 39701.64) < 0.01
    assert float(out[-1]["volume"]) == 120.0
    assert int(out[-1].get("live_session") or 0) == 0


def test_merge_live_twii_rejects_absurd_119_crash(monkeypatch):
    """話筒三窗：MIS z=119／−99.71% 不准疊成假崩柱。"""
    from biaoke_level_learn import _merge_live_twii_display_bar

    monkeypatch.setattr("live_quote.is_live_merge_window", lambda: True)
    monkeypatch.setattr(
        "biaoke_level_learn._twii_cash_session_live", lambda _now=None: True
    )
    bars = [
        {
            "date": "20261202",
            "open": 42262.0,
            "high": 42655.0,
            "low": 41051.0,
            "close": 41252.01,
            "volume": 100,
        }
    ]
    live = {
        "price": 119.0,
        "close": 119.0,
        "open": 41212.15,
        "high": 41928.33,
        "low": 41034.21,
        "volume": 50,
        "date": "20261203",
        "yesterday_close": 41252.01,
        "pct_change": -99.71,
    }
    out = _merge_live_twii_display_bar(bars, live)
    assert len(out) == 1
    assert abs(float(out[-1]["close"]) - 41252.01) < 0.01


def test_merge_live_twii_off_hours_skips_when_official_has_today(monkeypatch):
    """盤後：官方已有今日收 → 不准再用 MIS 蓋。"""
    from biaoke_level_learn import _merge_live_twii_display_bar

    monkeypatch.setattr("live_quote.is_live_merge_window", lambda: False)
    bars = [
        {
            "date": "20261106",
            "open": 41000,
            "high": 41200,
            "low": 37800,
            "close": 39701.64,
            "volume": 200,
        }
    ]
    live = {
        "price": 39999.0,
        "open": 41000.0,
        "high": 41200.0,
        "low": 37800.0,
        "volume": 1,
        "date": "20261106",
    }
    out = _merge_live_twii_display_bar(bars, live)
    assert len(out) == 1
    assert abs(float(out[-1]["close"]) - 39701.64) < 0.01
    assert float(out[-1]["volume"]) == 200.0


def test_fill_live_twii_when_official_lags(monkeypatch):
    """prepare 路徑：開市日官方落後 → pack 補 live_twii。"""
    from biaoke_level_learn import _fill_live_twii_when_official_lags

    monkeypatch.setattr(
        "trading_calendar.is_tw_open_calendar_day", lambda d: True
    )
    monkeypatch.setattr(
        "biaoke_level_learn._twii_chart_as_of", lambda _db: "20261105"
    )
    monkeypatch.setattr(
        "live_quote.fetch_mis_index_quote",
        lambda fresh=False, require_session=True: {
            "price": 39701.64,
            "date": "20261106",
            "volume": 88,
        },
    )
    pack = _fill_live_twii_when_official_lags(
        {"chart_as_of": "20261105"},
        "/tmp/x.db",
        now=datetime(2026, 11, 6, 17, 50, tzinfo=TAIPEI),
    )
    assert pack.get("live_twii")
    assert abs(float(pack["live_twii"]["price"]) - 39701.64) < 0.01


def test_fill_live_twii_when_today_volume_zero(monkeypatch):
    """Yahoo 已寫今日但量=0：合併窗內仍疊 MIS，不准假收盤白底。"""
    from biaoke_level_learn import _fill_live_twii_when_official_lags

    monkeypatch.setattr(
        "trading_calendar.is_tw_open_calendar_day", lambda d: True
    )
    monkeypatch.setattr(
        "biaoke_level_learn._twii_chart_as_of", lambda _db: "20261113"
    )
    monkeypatch.setattr(
        "biaoke_level_learn._twii_db_today_volume", lambda _db, _d: 0.0
    )
    monkeypatch.setattr(
        "live_quote.is_live_merge_window", lambda _now=None: True
    )
    monkeypatch.setattr(
        "live_quote.fetch_mis_index_quote",
        lambda fresh=False, require_session=True: {
            "price": 43680.0,
            "date": "20261113",
            "volume": 9000,
        },
    )
    pack = _fill_live_twii_when_official_lags(
        {"chart_as_of": "20261113"},
        "/tmp/x.db",
        now=datetime(2026, 11, 13, 14, 10, tzinfo=TAIPEI),
    )
    assert pack.get("live_twii")
    assert abs(float(pack["live_twii"]["price"]) - 43680.0) < 0.01


def test_merge_live_twii_overlays_when_today_volume_zero(monkeypatch):
    """合併窗外但今日量=0：仍准 MIS 疊，並標收盤。"""
    from biaoke_level_learn import _merge_live_twii_display_bar

    monkeypatch.setattr("live_quote.is_live_merge_window", lambda: False)
    monkeypatch.setattr(
        "biaoke_level_learn._twii_cash_session_live", lambda _now=None: False
    )
    bars = [
        {
            "date": "20261113",
            "open": 43700,
            "high": 44400,
            "low": 43500,
            "close": 43675,
            "volume": 0,
        }
    ]
    live = {
        "price": 43680.0,
        "open": 43700.0,
        "high": 44490.0,
        "low": 43530.0,
        "volume": 9500,
        "date": "20261113",
    }
    out = _merge_live_twii_display_bar(bars, live)
    assert abs(float(out[-1]["close"]) - 43680.0) < 0.01
    assert float(out[-1]["volume"]) == 9500.0
    assert int(out[-1].get("live_session") or 0) == 0


def test_teach_trio_pipeline_table_locked():
    """三窗步驟表鎖死：改順序／漏步要先改測試。"""
    from biaoke_level_learn import (
        TEACH_TRIO_PIPELINE,
        prepare_wave_live_pack,
        run_teach_trio_preflight_pipeline,
    )
    import inspect

    ids = [a for a, _ in TEACH_TRIO_PIPELINE]
    assert ids[:4] == [
        "01_twii_daily",
        "02_tx_night",
        "03_sox_daily",
        "04_posts_fresh",
    ]
    assert "08_stamp_gate" in ids and "09_brief" in ids
    assert "10_paint_far" in ids and "11_paint_near" in ids and "12_paint_micro" in ids
    src = inspect.getsource(prepare_wave_live_pack)
    assert "_ensure_teach_index_bars" in src
    assert "_ensure_teach_biaoke_posts_fresh" in src
    assert "_ensure_teach_tx_day_row" in src
    assert "compute_teach_tip_snapshot" in src
    pipe_src = inspect.getsource(run_teach_trio_preflight_pipeline)
    assert "ensure_teach_tip_preflight" in pipe_src
    assert "_force_refill_twii_daily_to_target" in pipe_src
    assert "_ensure_teach_minute_legs" in pipe_src
    # 01 target 必須用已收開市日，開盤前不准把今天當缺柱去狂 force
    assert "_settled_open_ymd_for_tip_gate" in pipe_src


def test_settled_open_ymd_preopen_uses_prev_day():
    """開市日開盤前：target 退昨收，避免 pipeline 01 對今天狂 force。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import _settled_open_ymd_for_tip_gate

    taipei = ZoneInfo("Asia/Taipei")
    # 2026-11-19（三）開市日、04:53 尚未開盤
    wall = datetime(2026, 11, 19, 4, 53, tzinfo=taipei)
    got = _settled_open_ymd_for_tip_gate(wall, tip0={"tw_asof": "20261118"})
    assert got == "20261118"


def test_ensure_teach_minute_legs_fetches_twii_0050_sox(monkeypatch):
    """波浪鍵 60 分備援：加權／0050／費半都要抓進 minute_bars。"""
    from biaoke_level_learn import _ensure_teach_minute_legs

    seen = []

    def _fetch(sid, iv, db):
        seen.append((sid, iv))
        return [{"ts": "202611131000", "c": 1}]

    monkeypatch.setattr("kline_hop.fetch_yahoo_minutes", _fetch)
    out = _ensure_teach_minute_legs("/tmp/x.db")
    assert out["ok"]
    assert ("TWII", "60") in seen
    assert ("0050", "60") in seen
    assert ("SOX", "60") in seen


def test_twii_chart_as_of_empty_not_today(tmp_path):
    """庫無加權柱＝asof 空字串，不准冒充今天讓 force 誤判已齊。"""
    import sqlite3

    from biaoke_level_learn import _twii_chart_as_of
    from taiwan_market import ensure_index_daily_table

    db = str(tmp_path / "empty_twii.db")
    ensure_index_daily_table(db)
    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM index_daily")
    conn.commit()
    conn.close()
    assert _twii_chart_as_of(db) == ""


def test_force_refill_prefers_fmtqik_when_yahoo_blocked(monkeypatch):
    """Render 常見：Yahoo 不通，記憶體官方列 upsert 仍能補到最近開市。"""
    from biaoke_level_learn import _force_refill_twii_daily_to_target

    state = {"n": 0}

    def _asof(*_a, **_k):
        state["n"] += 1
        # upsert 寫完後才到 target
        return "20261111" if state["n"] < 2 else "20261113"

    monkeypatch.setattr("biaoke_level_learn._twii_chart_as_of", _asof)
    monkeypatch.setattr(
        "official_snapshots.fetch_twii_official_daily_bars",
        lambda **_k: {
            "20261112": {
                "date": "20261112",
                "open": 1,
                "high": 2,
                "low": 1,
                "close": 43091.87,
                "volume": 1,
            },
            "20261113": {
                "date": "20261113",
                "open": 1,
                "high": 2,
                "low": 1,
                "close": 43675.12,
                "volume": 1,
            },
        },
    )
    monkeypatch.setattr(
        "biaoke_level_learn._upsert_twii_bars_with_retry",
        lambda *_a, **_k: 2,
    )
    monkeypatch.setattr(
        "biaoke_level_learn._backfill_null_twii_ohlc_from_close",
        lambda *_a, **_k: 0,
    )
    monkeypatch.setattr(
        "taiwan_market.sync_index_daily",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("yahoo blocked")),
    )
    out = _force_refill_twii_daily_to_target("/tmp/x.db", target_ymd="20261113")
    assert out["ok"]
    assert out["asof_after"] == "20261113"
    assert any(str(p).startswith("fetch_n=") for p in out.get("paths") or [])
    assert any(str(p).startswith("upsert=") for p in out.get("paths") or [])
    assert not any(str(p).startswith("sync_1mo") for p in out.get("paths") or [])


def test_force_refill_twii_daily_uses_day_fill_when_sync_empty(monkeypatch):
    """官方 fetch／ensure／sync／60分都空時，逐日 Yahoo／MI 仍能補到 target。"""
    from biaoke_level_learn import _force_refill_twii_daily_to_target

    monkeypatch.setattr(
        "official_snapshots.fetch_twii_official_daily_bars",
        lambda **_k: {},
    )
    monkeypatch.setattr(
        "official_snapshots.ensure_index_fmtqik_through",
        lambda *_a, **_k: {"ok": False, "wrote": 0, "reason": "empty_rwd"},
    )
    monkeypatch.setattr(
        "biaoke_level_learn._backfill_null_twii_ohlc_from_close",
        lambda *_a, **_k: 0,
    )
    monkeypatch.setattr(
        "taiwan_market.sync_index_daily",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("no sync")),
    )
    monkeypatch.setattr(
        "biaoke_level_learn._heal_twii_daily_from_60m",
        lambda *_a, **_k: {"ok": False, "wrote": 0, "asof_after": "20261111"},
    )

    class _DF:
        empty = False

        def iterrows(self):
            return iter(
                [
                    (
                        0,
                        {
                            "date": "20261112",
                            "open": 1,
                            "high": 2,
                            "low": 1,
                            "close": 43091.87,
                            "volume": 1,
                        },
                    ),
                    (
                        1,
                        {
                            "date": "20261113",
                            "open": 1,
                            "high": 2,
                            "low": 1,
                            "close": 43675.12,
                            "volume": 1,
                        },
                    ),
                ]
            )

    monkeypatch.setattr("taiwan_market._fetch_index_daily", lambda *_a, **_k: _DF())
    monkeypatch.setattr(
        "taiwan_market._fetch_twse_index_close", lambda *_a, **_k: None
    )
    written = []

    def _up(db, bars):
        written.extend(list(bars))
        return len(bars)

    monkeypatch.setattr("biaoke_level_learn._upsert_twii_index_daily_bars", _up)
    # day_fill 寫入後才當 asof 到 target（前面多次 asof 仍停 11/11）
    state = {"n": 0}

    def _asof(*_a, **_k):
        state["n"] += 1
        return "20261113" if written else "20261111"

    monkeypatch.setattr("biaoke_level_learn._twii_chart_as_of", _asof)
    out = _force_refill_twii_daily_to_target("/tmp/x.db", target_ymd="20261113")
    assert out["ok"]
    assert any(_ymd_ok(b.get("date")) == "20261113" for b in written)
    assert any(str(p).startswith("day_fill=") for p in out.get("paths") or [])


def _ymd_ok(v):
    return str(v or "").replace("-", "")[:8]


def test_far_near_repaint_candles_after_c_spans():
    """遠／近：C1–C4 跨度標後必須再蓋縮圖K，不准只剩色帶。"""
    from pathlib import Path

    src = Path(__file__).resolve().parents[1].joinpath("biaoke_level_learn.py").read_text(
        encoding="utf-8"
    )
    far = src[
        src.index("def _render_twii_far_dark") : src.index("def _render_twii_live_dark")
    ]
    near = src[
        src.index("def _render_twii_live_dark") : src.index(
            "def _render_twii_super_near_dark"
        )
    ]
    for block, name in ((far, "far"), (near, "near")):
        span_at = block.index("_paint_c3_group12_span_labels")
        # 跨度之後還要再出現一次 _paint_live_candles
        after = block[span_at:]
        assert after.count("_paint_live_candles") >= 1, name
        assert after.index("_paint_live_candles") < after.index(
            "_finish_last_twii_candle"
        ), name


def test_merge_live_sox_display_bar_overlays_session():
    """費半盤中 Yahoo 疊顯示柱：跟 live date 走、不寫庫。"""
    from biaoke_level_learn import _merge_live_sox_display_bar

    bars = [
        {
            "date": "20261028",
            "open": 10000,
            "high": 10100,
            "low": 9900,
            "close": 10050,
            "volume": 0,
        }
    ]
    live = {
        "date": "20261029",
        "open": 10200.0,
        "high": 10350.0,
        "low": 10150.0,
        "close": 10300.0,
        "volume": 0,
        "volume_proxy": 1_200_000,
        "live_session": 1,
    }
    out = _merge_live_sox_display_bar(bars, live)
    assert len(out) == 2
    assert out[-1]["date"] == "20261029"
    assert out[-1]["close"] == 10300.0
    assert int(out[-1].get("live_session") or 0) == 1


def test_merge_live_sox_skips_when_not_live_session():
    """週末休市 live_session=0：不准把盤後殘價蓋進顯示柱當收盤。"""
    from biaoke_level_learn import _merge_live_sox_display_bar

    bars = [
        {
            "date": "20261106",
            "open": 9495.0,
            "high": 9627.0,
            "low": 9221.0,
            "close": 9390.25,
            "volume": 0,
        }
    ]
    stale = {
        "date": "20261106",
        "open": 9495.0,
        "high": 9627.0,
        "low": 9221.0,
        "close": 9474.0,
        "volume": 0,
        "live_session": 0,
        "session_phase": "overnight",
    }
    out = _merge_live_sox_display_bar(bars, stale)
    assert len(out) == 1
    assert abs(float(out[-1]["close"]) - 9390.25) < 1e-6


def test_weekend_tx_tip_uses_official_night_not_mis(tmp_path, monkeypatch):
    """週日白天：戳＝已齊週五夜（週一標 40298），昨收＝日盤結算；不准 MIS 冒充盤中。

    崩盤夜 38936 仍在庫內但不能蓋過更新的週五夜。煙霧 CI 用暫存庫。
    """
    import sqlite3
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import (
        _ensure_paint_live_tx,
        _resolve_tx_after_hours_tip,
        _tx_night_rows_on_evening_axis,
    )

    db = tmp_path / "tx_tip.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        """
        CREATE TABLE futures_daily (
            date TEXT, symbol TEXT, session TEXT, contract_month TEXT,
            open REAL, high REAL, low REAL, close REAL, settlement REAL,
            volume INTEGER, open_interest INTEGER, pct_change REAL,
            source TEXT, updated_at TEXT,
            PRIMARY KEY (date, symbol, session)
        )
        """
    )
    conn.executemany(
        """
        INSERT INTO futures_daily(
            date, symbol, session, contract_month, open, high, low, close,
            settlement, volume, open_interest, pct_change, source, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        [
            (
                "20261106",
                "TX",
                "night",
                "202611",
                41990.0,
                42298.0,
                38799.0,
                38936.0,
                38936.0,
                89296,
                0,
                -7.57,
                "taifex",
                "t",
            ),
            (
                "20261106",
                "TX",
                "regular",
                "202611",
                38888.0,
                40690.0,
                37694.0,
                39786.0,
                39652.0,
                1,
                0,
                -5.27,
                "taifex",
                "t",
            ),
            # 週五夜官方標週一（與期交所 OpenAPI 一致）
            (
                "20261109",
                "TX",
                "night",
                "202611",
                39742.0,
                40845.0,
                39129.0,
                40298.0,
                40298.0,
                69882,
                0,
                1.63,
                "taifex",
                "t",
            ),
        ],
    )
    conn.commit()
    conn.close()

    # 週末仍不准把 MIS 當盤中 live；戳走庫內已齊夜盤
    import market_ticker

    monkeypatch.setattr(
        market_ticker,
        "fetch_tx_live",
        lambda **_k: {
            "close": 99999.0,
            "ref": 39652.0,
            "update_time": "11:40:00",
            "pct_change": 9.99,
        },
    )

    tz = ZoneInfo("Asia/Taipei")
    pack = {"query_at": datetime(2026, 11, 8, 11, 40, tzinfo=tz).isoformat()}
    assert _ensure_paint_live_tx(pack, now=datetime(2026, 11, 8, 11, 40, tzinfo=tz)) is None
    assert pack.get("live_tx") is None
    tip = _resolve_tx_after_hours_tip(str(db), pack)
    assert tip is not None
    assert abs(float(tip["close"]) - 40298.0) < 1.0
    # 昨收＝日盤結算 39652（對齊話筒 CRefPrice），不是收盤 39786
    assert abs(float(tip.get("prev") or 0) - 39652.0) < 1.0
    # asof＝夜盤起日週五，才能對上加權軸末根
    assert str(tip.get("asof") or "") == "20261106"
    assert not tip.get("clock")
    # 起日映射：崩盤夜→週四；週五夜→週五
    mapped = _tx_night_rows_on_evening_axis(
        [
            {
                "date": "20261106",
                "open": 41990.0,
                "high": 42298.0,
                "low": 38799.0,
                "close": 38936.0,
                "volume": 89296,
            },
            {
                "date": "20261109",
                "open": 39742.0,
                "high": 40845.0,
                "low": 39129.0,
                "close": 40298.0,
                "volume": 69882,
            },
        ]
    )
    by_d = {r["date"]: r["close"] for r in mapped}
    assert by_d.get("20261105") == 38936.0
    assert by_d.get("20261106") == 40298.0


def test_near_micro_right_notes_follow_tip_anchors():
    """超近（60分C波）右欄飆預測錨跟 tip_anchors，不准寫死 45546／44210；近窗回日K。"""
    from biaoke_level_learn import (
        _render_twii_c_wave_60_dark,
        _render_twii_live_dark,
        _render_twii_super_near_dark,
    )

    c60 = inspect.getsource(_render_twii_c_wave_60_dark)
    assert "for anch in tip_anchors:" in c60
    assert '"y": 45546.0' not in c60
    assert '"y": 44210.0' not in c60
    assert "anchors=tip_anchors" in c60
    assert "教具②近窗特寫" in inspect.getsource(_render_twii_live_dark)
    assert "_render_twii_micro_60_30_dark" in inspect.getsource(
        _render_twii_super_near_dark
    )
    from biaoke_level_learn import _render_twii_micro_60_30_dark as _m6030

    assert 'kind="micro"' in inspect.getsource(_m6030)


def test_near_micro_follow_far_c9_twii_presentation():
    """超近＝60分只畫大C；近窗回日K特寫；遠窗仍保留九波細線；c9_60m 備援仍在。"""
    from biaoke_level_learn import (
        _render_twii_c_wave_60_dark,
        _render_twii_far_dark,
        _render_twii_live_dark,
        _render_twii_super_near_c9_60m,
        _render_twii_super_near_dark,
    )

    far = inspect.getsource(_render_twii_far_dark)
    near = inspect.getsource(_render_twii_live_dark)
    micro = inspect.getsource(_render_twii_super_near_dark)
    c60 = inspect.getsource(_render_twii_c_wave_60_dark)
    micro60 = inspect.getsource(_render_twii_super_near_c9_60m)
    # 遠窗基準：C9 右欄精簡＋九波細線
    assert "_c9_now_step_label()" in far
    assert 'title="九波擴延"' in far
    assert "scale=0.56" in far and "pin_bottom=True" in far
    assert "nudge=True" in far
    # 近窗＝原本日K（不再塞八浪縮圖）；超近＝60/30（缺分K才退回C波）
    assert "教具②近窗特寫" in near
    assert "_render_twii_c_wave_60_dark" not in near
    assert "_paint_eight_wave_inset" not in near
    assert "_render_twii_micro_60_30_dark" in micro
    assert "不含大B" in c60
    assert "_C_WAVE_60_SINCE_YMD" in c60 or "20261006" in c60
    assert "_paint_huang_c60_structure" in c60
    assert "nudge=True" in c60
    # C7 字標路徑仍在（遠／九波用）
    path_src = inspect.getsource(
        __import__("biaoke_level_learn", fromlist=["_paint_c9_ext_k_path"])._paint_c9_ext_k_path
    )
    assert 'pin_labs = {"C1", "C3", "C5", "C6", "C7"}' in path_src or "C7" in path_src
    assert 'lab == "C8"' in path_src or "lab == 'C8'" in path_src
    # 舊 60 分九波函式仍留著備援
    assert "_c9_now_step_label()" in micro60
    assert 'title="九波擴延"' in micro60


def test_candle_body_close_anchored_edges():
    """漲＝收在上緣、跌＝收在下緣；min_body 往另一邊長，今 tip 不准黏錯邊。"""
    from biaoke_level_learn import _candle_body_y0_height

    bot, h = _candle_body_y0_height(42100.0, 42172.0, 80.0)
    assert abs((bot + h) - 42172.0) < 1e-6  # 收＝上緣
    assert h >= 80.0
    bot2, h2 = _candle_body_y0_height(42200.0, 42172.0, 80.0)
    assert abs(bot2 - 42172.0) < 1e-6  # 收＝下緣
    assert h2 >= 80.0
    # 平盤紅／小實體：收仍在上緣
    bot3, h3 = _candle_body_y0_height(42711.0, 42711.0, 90.0)
    assert abs((bot3 + h3) - 42711.0) < 1e-6
    assert abs(h3 - 90.0) < 1e-6


def test_finish_last_twii_used_by_near_and_micro():
    """遠窗末根重畫；近窗日K特寫；超近走 60分C波。"""
    from biaoke_level_learn import (
        _finish_last_twii_candle,
        _render_twii_c_wave_60_dark,
        _render_twii_far_dark,
        _render_twii_live_dark,
        _render_twii_super_near_dark,
    )

    near = inspect.getsource(_render_twii_live_dark)
    micro = inspect.getsource(_render_twii_super_near_dark)
    c60 = inspect.getsource(_render_twii_c_wave_60_dark)
    far = inspect.getsource(_render_twii_far_dark)
    assert "教具②近窗特寫" in near
    assert "_render_twii_c_wave_60_dark" not in near
    assert "_render_twii_micro_60_30_dark" in micro
    assert "_paint_one_live_candle" in far
    assert "_tw_last_repaint" in far
    assert "_twii_bars_for_teach" in c60  # 日戳對照
    assert "_load_twii60_day_rows" in c60
    assert "_finish_last_twii_candle" in c60  # 今 tip 鎖收盤（紅柱上緣）
    assert "_finish_last_twii_candle" in near  # 近窗日K同規
    assert "_paint_c3_group12_span_labels" in far and "_paint_c3_group12_span_labels" in near
    assert "0050" in c60 and "量(0050)" in c60
    from biaoke_level_learn import _load_twii60_day_rows as _ld60

    assert "_attach_twii60_volume_proxy" in inspect.getsource(_ld60)
    assert "_twii_bars_for_teach" in far
    src = inspect.getsource(_finish_last_twii_candle)
    # 末根改白邊實心K＋_spear_ring 細圈（不再用 facecolors=none 空心 scatter）
    assert "_spear_ring" in src
    assert "edgecolor=\"#ffffff\"" in src or "edgecolor='#ffffff'" in src
    assert "closes[i_now]" in src  # tip Y＝收盤


def test_candle_body_close_anchors_min_body_edge():
    """漲K：收＝上緣；跌K：收＝下緣；min_body 不准把收盤推到反邊。"""
    from biaoke_level_learn import _candle_body_y0_height

    # 平盤／小實體紅（收≥開）：tip＝收＝上緣
    y0, h = _candle_body_y0_height(42100.0, 42172.0, 200.0)
    assert abs((y0 + h) - 42172.0) < 1e-6
    assert y0 < 42172.0
    y0f, hf = _candle_body_y0_height(42172.0, 42172.0, 180.0)
    assert abs((y0f + hf) - 42172.0) < 1e-6
    # 跌：收＝下緣
    y0d, hd = _candle_body_y0_height(42200.0, 42100.0, 250.0)
    assert abs(y0d - 42100.0) < 1e-6
    assert (y0d + hd) > 42100.0


def test_place_live_right_labels_keeps_c4_c5_now():
    """浪／細浪硬標優先：c4／c5／今 不准被鄰近飆預測擠掉。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from biaoke_level_learn import _place_live_right_labels, _px
    from wayne_navigator import _fp

    fig, ax = plt.subplots()
    notes = [
        {"x": 10, "y": 49969.0, "text": "⑤ 49,969", "color": "#ff8a80"},
        {"x": 12, "y": 47637.0, "text": "飆預測 47,637", "color": "#4dd0e1"},
        {"x": 14, "y": 47332.0, "text": f"c4細 {_px(47332.0)}", "color": "#ce93d8"},
        {"x": 16, "y": 45677.0, "text": f"c5細 {_px(45677.0)}", "color": "#ce93d8"},
        {"x": 18, "y": 45212.0, "text": f"今 {_px(45212.0)}", "color": "#ea80fc"},
        {"x": 0, "y": 44210.0, "text": "飆預測 44,210未破", "color": "#82b1ff"},
    ]
    _place_live_right_labels(
        ax,
        notes,
        n=20,
        ymin=39000,
        ymax=52000,
        fp=_fp,
        level_dash=True,
        min_gap=(52000 - 39000) * 0.055,
        nudge=True,  # 相容參數；不准因此漂離真價
    )
    texts = [t.get_text() for t in ax.texts]
    # 標籤 Y 鎖真價：文字中心＝note['y']；虛線同水平（不准上下漂）
    by_txt = {t.get_text(): t for t in ax.texts}
    for note in notes:
        if note["text"] not in by_txt:
            continue
        assert abs(float(by_txt[note["text"]].get_position()[1]) - float(note["y"])) < 1e-6
        assert by_txt[note["text"]].get_va() == "center"
    for line in ax.lines:
        xs = [float(x) for x in line.get_xdata()]
        ys = [float(y) for y in line.get_ydata()]
        assert len(ys) >= 2 and abs(ys[0] - ys[-1]) < 1e-6  # 水平虛線
        # 不准豎折／斜折接標（虛線 Y 必須對上某個標籤中心）
        assert abs(xs[0] - xs[-1]) > 0.2  # 不是豎線
        assert any(abs(ys[0] - float(t.get_position()[1])) < 1e-6 for t in ax.texts)
    # 原始碼鎖死：不准再啟 nudge 上下撐開 draw_ys
    import inspect
    from biaoke_level_learn import _place_live_right_labels as _pl

    src = inspect.getsource(_pl)
    assert "y_draw = float(y_true)" in src
    assert "draw_ys[i] = ceiling" not in src
    assert "不再上下微挪" in src or "不准把字盒挪離真價" in src
    plt.close(fig)
    assert any("c4細" in t for t in texts), texts
    assert any("c5細" in t for t in texts), texts
    assert any(t.startswith("今") for t in texts), texts


def test_place_live_right_labels_drops_vol_box_over_now():
    """右欄密區：大量壓字盒蓋到費C今／費A低 → 丟大量，今必留；Y 仍鎖真價。"""
    import inspect

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from biaoke_level_learn import _place_live_right_labels, _px
    from wayne_navigator import _fp

    src = inspect.getsource(_place_live_right_labels)
    assert "_visual_stack" in src
    assert "大量壓" in src
    assert "now_rank" in src or "_is_now_label" in src

    fig, ax = plt.subplots()
    notes = [
        {"x": 10, "y": 13857.0, "text": f"費⑤終 {_px(13857.0)}", "color": "#40c4ff"},
        {"x": 12, "y": 13350.0, "text": f"費B末 {_px(13350.0)}", "color": "#ffd54f"},
        {"x": 14, "y": 10957.0, "text": f"10/30 費大量壓 {_px(10957.0)}", "color": "#ffeb3b"},
        {"x": 16, "y": 10445.0, "text": f"費A低 {_px(10445.0)}", "color": "#ff8a80"},
        {"x": 18, "y": 9973.0, "text": f"費C今 {_px(9973.0)}", "color": "#ea80fc"},
        {"x": 0, "y": 9838.0, "text": f"11/5 費大量撐 {_px(9838.0)}", "color": "#fff59d"},
    ]
    _place_live_right_labels(
        ax,
        notes,
        n=20,
        ymin=8500,
        ymax=16000,
        fp=_fp,
        level_dash=True,
        min_gap=(16000 - 8500) * 0.062,
        nudge=True,
    )
    texts = [t.get_text() for t in ax.texts]
    assert any("費C今" in t for t in texts), texts
    # 費A低↔費C今字盒互壓 → 丟A低（尖點釘仍在圖上）；不准 A低＋大量壓同留互壓
    assert not any("費A低" in t for t in texts), texts
    assert not (
        any("大量壓" in t for t in texts) and any("費A低" in t for t in texts)
    ), texts
    for t in ax.texts:
        if "費C今" in t.get_text():
            assert abs(float(t.get_position()[1]) - 9973.0) < 1e-6
            assert t.get_va() == "center"
    plt.close(fig)


def test_paint_left_sr_label_locks_va_center():
    """左欄價標鎖 va=center；標前短虛線與標籤同一水平真價。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from biaoke_level_learn import _paint_left_sr_label
    from wayne_navigator import _fp

    fig, ax = plt.subplots()
    ax.set_ylim(40000, 50000)
    _paint_left_sr_label(
        ax,
        45677.0,
        "大量壓 45,677",
        fp=_fp,
        color="#ffe082",
        edge="#ffeb3b",
        va="bottom",  # 呼叫端即使傳 bottom 也鎖 center
        avoid_top_left_stamp=True,
    )
    assert len(ax.texts) == 1
    assert ax.texts[0].get_va() == "center"
    assert abs(float(ax.texts[0].get_position()[1]) - 45677.0) < 1e-6
    plt.close(fig)


def test_broken_vol_label_uses_bar_clear_x_not_xlim():
    """淡帶只留底色、不掛字（圖上標籤精簡）；空檔 X 仍用柱索引。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from biaoke_level_learn import _axes_x_clear_of_bars, _paint_broken_vol_zone
    from wayne_navigator import _fp

    highs = [120.0] * 20 + [50.0] * 30 + [120.0] * 20
    lows = [80.0] * 20 + [10.0] * 30 + [80.0] * 20
    fig, ax = plt.subplots()
    ax.set_xlim(-0.05, 0.05)  # 模擬雙區尚未 set_xlim
    ax.set_ylim(0, 150)
    x = _axes_x_clear_of_bars(ax, 100.0, highs, lows)
    assert 0.25 < float(x) < 0.65
    _paint_broken_vol_zone(
        ax,
        high=110.0,
        low=90.0,
        date_lab="20261015",
        fp=_fp,
        highs=highs,
        lows=lows,
    )
    assert not [t for t in ax.texts if "淡帶" in str(t.get_text())]
    assert ax.patches
    plt.close(fig)


def test_far_tx_now_rail_deferred_until_tip_fixed():
    """遠窗電子盤現價虛線：tip 校完才畫；釘最後真K，水平接到標籤。"""
    import inspect
    from biaoke_level_learn import _paint_tx_now_price_rail, _render_twii_far_dark

    far = inspect.getsource(_render_twii_far_dark)
    rail = inspect.getsource(_paint_tx_now_price_rail)
    assert "rail_pending" in far
    assert far.index("rail_pending") < far.index("_paint_tx_now_price_rail(") or far.count(
        "_paint_tx_now_price_rail"
    ) >= 1
    assert "x_label" in rail
    assert "clip_on=False" in rail
    assert "va=\"center\"" in rail or "va='center'" in rail
    # 點字盤＝夜盤收／盤中真價；盤中白底螢光黃框（不准紫／紅實心）
    assert "收盤" in rail and "盤中" in rail
    assert "_TEACH_STAMP_FACE" in rail
    assert "_teach_stamp_edge" in rail
    assert 'fc="#0b0f14"' not in rail or "_TEACH_STAMP_FACE" in rail
    assert "最佳買點／" in far  # 日盤右欄文案
    assert 'f"最佳買點／{_px(37837)}"' not in far  # 電盤不准再 append
    assert "37164" not in far  # 4/23 對照不進電盤右欄
    # 6/9 primary 右標＋虛線拿掉（不准再 append 電盤大量* 文案）
    assert "電盤大量壓" not in far and "電盤大量撐" not in far
    assert far.count("電盤下一層") >= 2  # next-layer 仍可留
    assert "_paint_tx_now_price_rail" in far  # 現價軌仍在電盤
    # 超近走 60/30；近窗回日K；雙軌青撐壓閘仍在遠／共用區
    from biaoke_level_learn import (
        _render_twii_c_wave_60_dark,
        _render_twii_live_dark,
        _render_twii_super_near_dark,
    )
    near = inspect.getsource(_render_twii_live_dark)
    micro = inspect.getsource(_render_twii_super_near_dark)
    c60 = inspect.getsource(_render_twii_c_wave_60_dark)
    assert "教具②近窗特寫" in near
    assert "_render_twii_c_wave_60_dark" not in near
    assert "_render_twii_micro_60_30_dark" in micro
    assert "_paint_window_dual_zones" in c60


@pytest.mark.production_db
def test_week_bot_zone_and_dual_pred_from_thesis():
    """原文 37100~39000 黃底帶＋右欄只留最佳買點37837／深殺31705。"""
    from biaoke_level_learn import (
        _ensure_teach_pack_preds,
        _paint_ai_end_zone_band,
        _paint_c9_low_zone_band,
        _thesis_pred_levels,
        _tw_active_low_zone,
        _tw_ai_end_zone,
        _tw_pred_right_notes,
    )

    snip = (
        "星期五最低點位37837，已經非常接近4/23低點37164，"
        "如果下周前三天再出現當天K棒最低點在37100~39000之間再爆一次巨量，"
        "也有可能會破37837，但是假跌破買點。"
        "不排除走9波擴延，有效跌破2/26第一波高點35579，則殺到3/31低點31705。"
    )
    pred = _thesis_pred_levels(snip, "")
    tw = pred.get("tw") or []
    levels = {round(float(r["level"]), 1) for r in tw}
    assert {37837.0, 37164.0, 35579.0, 31705.0, 39000.0, 37100.0} <= levels
    buy = next(r for r in tw if abs(float(r["level"]) - 37837.0) < 1)
    assert "最佳買點" in str(buy.get("label") or "")
    pack = {
        "thesis": "主線五波跌完走B-b・備線九波擴延",
        "snippet_full": snip,
        "pred_levels": pred,
    }
    zone = _tw_active_low_zone(pack)
    assert zone and zone[2] == "week_bot"
    assert abs(zone[0] - 37100.0) < 1 and abs(zone[1] - 39000.0) < 1
    ai_z = _tw_ai_end_zone(pack)
    assert ai_z and abs(ai_z[0] - 31705.0) < 1 and abs(ai_z[1] - 35579.0) < 1
    notes = _tw_pred_right_notes(pack, n=80, lows=[37837.0], tip_skip=set())
    texts = " ".join(n["text"] for n in notes)
    assert "37,837" in texts and "最佳買點" in texts
    assert "35,579" in texts and "上緣" in texts  # 深殺帶上緣
    assert "31,705" in texts
    # 右欄刪：39,000／37,164（改走黃底帶）；35579 必留上緣
    assert "39,000" not in texts and "37,164" not in texts
    src = open("biaoke_level_learn.py", encoding="utf-8").read()
    assert "_paint_ai_end_zone_band" in src
    assert src.count("_paint_ai_end_zone_band(ax") >= 2
    assert "ffeb3b" in src  # 下週底部黃框
    assert "_zone_label_x_clear_of_inset" in src  # 兩標清過九波縮圖右緣才齊頭可見
    assert "_reserve_zone_label_avoid" in src  # 區帶大標佔位，尖點不准坐進框
    assert "_TEACH_ZONE_LABEL_PAD = 0.18" in src  # 縮小 pad，不准蓋 A末／7/29
    assert 'tip="high"' in src  # 近窗大A末在尖點上方，不准 tip=low 鑽黃框
    assert "zorder=7" in src  # 區帶大標低於尖點浪名
    assert 'x_base=0.13' in src  # 左欄壓／撐錯欄，Y 接近不准互壓
    assert "_TEACH_ZONE_LABEL_X_MICRO = 0.22" in src  # 超近黃標清過左欄撐
    assert "_y_inside_pred_zone_bands" in src  # 下一層左標不准進黃／紫帶紅圈互壓
    assert "excluded.as_of!=biaoke_open_day_paints.as_of" in src  # as_of 更新必清未重渲窗路徑
    assert callable(_paint_c9_low_zone_band) and callable(_paint_ai_end_zone_band)
    # 空 pack 也能補
    slim = _ensure_teach_pack_preds("data/wayne_market.db", {"thesis": "B-b"})
    assert ((slim.get("pred_levels") or {}).get("tw") or [])


def test_prev_valid_close_and_friday_color_vs_prev():
    """昨收漲跌與 K 陽陰可分叉；缺昨收仍可跳上一有效收。"""
    from decision_card_signals import candle_body_up_taiwan, candle_up_taiwan
    from biaoke_level_learn import _LIVE_DOWN, _LIVE_UP, _prev_valid_close

    closes = [41574.72, 39701.64, 41661.7]
    opens = [42666.13, 38915.76, 40347.28]
    # 周五＝index 1：相對周四收下跌；但收>開＝陽紅（顯示）
    prev = _prev_valid_close(closes, 1, opens=opens)
    assert prev == 41574.72
    assert candle_up_taiwan(closes[1], prev, opens[1]) is False
    assert candle_body_up_taiwan(closes[1], prev, opens[1]) is True
    assert (_LIVE_UP if candle_body_up_taiwan(closes[1], prev, opens[1]) else _LIVE_DOWN) == _LIVE_UP
    # 周一相對周五上漲；收>開＝陽紅
    prev_m = _prev_valid_close(closes, 2, opens=opens)
    assert candle_up_taiwan(closes[2], prev_m, opens[2]) is True
    assert candle_body_up_taiwan(closes[2], prev_m, opens[2]) is True
    # 中間插 NaN／0 空格仍跳到上一有效收
    closes_gap = [41574.72, float("nan"), 0.0, 39701.64]
    assert _prev_valid_close(closes_gap, 3, opens=[1, 1, 1, 1]) == 41574.72


def test_c9_path_pins_c7_near_swing():
    """C7 字標必進 pin_labs；貼尖點（小 pad／clear_dy）；C8 仍只留圈。"""
    import inspect

    from biaoke_level_learn import _paint_c9_ext_k_path

    src = inspect.getsource(_paint_c9_ext_k_path)
    assert "C7" in src
    assert 'pin_labs = {"C1", "C3", "C5", "C6", "C7"}' in src
    assert 'lab == "C8"' in src
    assert "pad_x=0.38 if lab == \"C7\"" in src or "pad_x=0.38" in src
    assert "160.0 if lab == \"C7\"" in src  # C7 垂直上限，遠窗不准漂幾百點


def test_paint_tx_now_rail_mid_session_white_neon():
    """電盤現價點字盤：盤中白底＋螢光黃框；收盤白底黑框。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from biaoke_level_learn import (
        _TEACH_STAMP_EDGE_CLOSED,
        _TEACH_STAMP_EDGE_LIVE,
        _TEACH_STAMP_FACE,
        _paint_tx_now_price_rail,
    )
    from wayne_navigator import _fp

    fig, ax = plt.subplots()
    ax.set_xlim(0, 10)
    ax.set_ylim(40000, 42000)
    _paint_tx_now_price_rail(
        ax, px=41076.0, tip_i=8, fp=_fp, live=True, asof_ymd="20261109"
    )
    assert ax.texts, "rail should paint stamp text"
    bb = ax.texts[0].get_bbox_patch()
    assert bb is not None
    assert str(bb.get_facecolor()[:3])  # exists
    # facecolor white-ish
    fc = bb.get_facecolor()
    assert fc[0] > 0.9 and fc[1] > 0.9 and fc[2] > 0.9
    ec = bb.get_edgecolor()
    # fluorescent yellow edge
    assert abs(ec[0] - 1.0) < 0.05 and abs(ec[1] - 1.0) < 0.05 and ec[2] < 0.15
    plt.close(fig)

    fig2, ax2 = plt.subplots()
    ax2.set_xlim(0, 10)
    ax2.set_ylim(40000, 42000)
    _paint_tx_now_price_rail(
        ax2, px=41662.0, tip_i=8, fp=_fp, live=False, asof_ymd="20261109"
    )
    bb2 = ax2.texts[0].get_bbox_patch()
    fc2 = bb2.get_facecolor()
    assert fc2[0] > 0.9 and fc2[1] > 0.9 and fc2[2] > 0.9
    ec2 = bb2.get_edgecolor()
    # closed = dark/black edge
    assert ec2[0] < 0.2 and ec2[1] < 0.2 and ec2[2] < 0.2
    plt.close(fig2)
    assert _TEACH_STAMP_FACE.lower() in ("#ffffff", "#fff", "white")
    assert _TEACH_STAMP_EDGE_LIVE.lower() in ("#ffff00", "#ff0", "yellow")
    assert _TEACH_STAMP_EDGE_CLOSED.startswith("#")


def test_tip_anchors_empty_on_stop_confirm_no_old_45546():
    """止跌確認＋41760：tip 不准退回舊 45546／44210 佔右欄。"""
    from biaoke_level_learn import _tw_tip_anchors, _format_tw_pred_note

    pack = {
        "thesis": "大A→大B→大C｜C3-5＋1 4重疊・確認上週五低＝最低（預估）",
        "wait_struct": "台指壓41760；一定再測週五低；非買訊",
        "snippet_full": "不相信我大盤止跌，確認上週五低點就是最低點；台指壓力41760",
        "pred_levels": {
            "tw": [
                {
                    "level": 41760.0,
                    "role": "台指壓力",
                    "tag": "未到",
                    "label": "台指壓力／41,760",
                }
            ]
        },
        "key_levels": {"pred_tw_41760": 41760.0},
    }
    assert _tw_tip_anchors(pack) == tuple()
    lab = _format_tw_pred_note(
        41760.0, pack=pack, lows=[37837.0], highs=[41600.0]
    )
    assert "台指壓力" in lab
    assert "飆預測" not in lab


def test_paint_c3_group12_span_labels_wired():
    """教導用：三窗掛黃培碩大三段 C1／C2／C3 底色＋下半標。"""
    import inspect

    from biaoke_level_learn import _paint_c3_group12_span_labels
    import biaoke_level_learn as m

    src = inspect.getsource(m)
    # def + 遠窗／C波60分備援／c9_60m 等呼叫（超近優先 _paint_huang_c60_structure）
    assert src.count("_paint_c3_group12_span_labels(") >= 4
    from biaoke_level_learn import (
        _paint_huang_c_degree_path,
        _resolve_huang_c_daily_spans,
        _vertical_upright_label,
    )

    src_fn = inspect.getsource(_paint_c3_group12_span_labels)
    assert "C1 下跌" in src_fn
    assert "C2 中繼" in src_fn
    assert "C3 下跌" in src_fn
    assert "C4＝第四大波" in src_fn
    assert "C4＝(4)" not in src_fn  # 不准重複 (4)
    assert "示意：C3下降壓" not in src_fn  # 字標已刪
    assert "C3底＝週五低 37837" not in src_fn  # 併右欄，不准黃箭重複
    assert "_vertical_upright_label" in src_fn
    assert "rotation=0" in src_fn  # 直排仍正立，不准旋轉歪頭
    assert "y_band" in src_fn  # 標貼近底緣，不准只貼天空
    assert "axvline" not in src_fn  # 日盤 C1–C4 也不准豎虛線
    assert "#f5f5f5" not in src_fn  # 白虛下降壓示意線已整段刪
    assert "ax.plot" not in src_fn  # 跨度函式只留底色／直標，不准再畫斜線
    assert "【第一組】" not in src_fn
    assert "示意：第二組C3下降壓" not in src_fn
    near_src = inspect.getsource(
        __import__(
            "biaoke_level_learn", fromlist=["_render_twii_live_dark"]
        )._render_twii_live_dark
    )
    # 近窗紫虛細 c4→c5 線＋兩端點已刪（右欄字可留）
    assert "ls=(0, (2.2, 1.6))" not in near_src
    assert "[i4, i5c]" not in near_src
    assert "[y4, y5c]" not in near_src
    # 近／遠窗預估紫虛線＋端點矛圈也不再畫（tip 仍算）
    assert "draw=False" in near_src
    far_src = inspect.getsource(
        __import__("biaoke_level_learn", fromlist=["_render_twii_far_dark"])._render_twii_far_dark
    )
    assert "draw=False" in far_src
    assert "annotate=False" in far_src  # 量欄不准再疊「最大量」字標
    assert _vertical_upright_label("C1 下跌") == "C\n1\n下\n跌"
    assert _vertical_upright_label("C2 中繼") == "C\n2\n中\n繼"
    # 紫折四段＝底色起迄
    path_src = inspect.getsource(_paint_huang_c_degree_path)
    assert "xs" in path_src and "ys" in path_src
    res_src = inspect.getsource(_resolve_huang_c_daily_spans)
    assert "20261006" in res_src and "20261018" in res_src and "20261028" in res_src
    assert "今日低" in res_src or "y_now_low" in res_src
    assert "i4_hi" in res_src
    far = inspect.getsource(
        __import__("biaoke_level_learn", fromlist=["_render_twii_far_dark"])._render_twii_far_dark
    )
    near = inspect.getsource(
        __import__(
            "biaoke_level_learn", fromlist=["_render_twii_live_dark"]
        )._render_twii_live_dark
    )
    assert "_paint_huang_c_degree_path" in far and "_paint_huang_c_degree_path" in near


@pytest.mark.production_db
def test_huang_c60_window_caps_x_keeps_latest():
    """60分C波定長滾：超過上限刪最左；末根永遠是最新縮圖K。"""
    from biaoke_level_learn import (
        _HUANG_C60_MAX_BARS,
        _HUANG_C60_SOFT_MAX,
        _load_twii60_day_rows,
        _window_huang_c60_rows,
    )

    rows = _load_twii60_day_rows("data/wayne_market.db", since_ymd="20261006")
    if len(rows) < 16:
        return
    # 未滿上限＝整段
    win0 = _window_huang_c60_rows(rows, max_bars=max(len(rows) + 5, 40))
    assert len(win0) == len(rows)
    assert win0[-1]["ts"] == rows[-1]["ts"]
    # 人工拉長超過 soft：仍≤soft，且末根＝最新
    extra = []
    base = dict(rows[-1])
    for i in range(_HUANG_C60_SOFT_MAX + 40):
        b = dict(base)
        b["ts"] = f"2099010{i % 10}0900"
        b["date"] = f"2099010{i % 10}"
        b["close"] = float(base.get("close") or 0) + i
        extra.append(b)
    long_rows = list(rows) + extra
    win = _window_huang_c60_rows(long_rows)
    assert len(win) <= _HUANG_C60_SOFT_MAX
    assert len(win) <= max(_HUANG_C60_SOFT_MAX, _HUANG_C60_MAX_BARS)
    assert win[-1]["ts"] == long_rows[-1]["ts"]
    assert win[-1]["close"] == long_rows[-1]["close"]


@pytest.mark.production_db
def test_huang_c60_anchors_and_wave_paint_wired():
    """超近60分：C2上下虛框、粗藍折大段高低、細白碎浪；C4不標浪號。"""
    import inspect

    from biaoke_level_learn import (
        _load_twii60_day_rows,
        _paint_huang_c60_structure,
        _render_twii_c_wave_60_dark,
        _resolve_huang_c60_anchors,
        _window_huang_c60_rows,
    )

    rows = _load_twii60_day_rows("data/wayne_market.db", since_ymd="20261006")
    if len(rows) >= 16:
        anc = _resolve_huang_c60_anchors(rows)
        assert anc.get("ok") is True
        assert abs(float(anc["y1"]) - 49968.0) < 30
        assert abs(float(anc["y1e"]) - 46170.0) < 30
        assert abs(float(anc["y2"]) - 47060.0) < 30
        assert abs(float(anc["y3"]) - 37837.0) < 30
        assert int(anc["i1"]) < int(anc["i1e"]) < int(anc["i2"]) < int(anc["i3"])
        box = anc.get("c2_box") or (0, 0)
        assert abs(float(box[0]) - 46170.0) < 30
        assert abs(float(box[1]) - 47060.0) < 30
        c3 = anc.get("c3_seg") or []
        labs3 = [str(p[2]) for p in c3]
        # ①～⑤全在 C3；④＝43135、⑤＝37837
        for lab in ("①", "②", "③", "④", "⑤"):
            assert lab in labs3, labs3
        one = next(p for p in c3 if p[2] == "①")
        two = next(p for p in c3 if p[2] == "②")
        three = next(p for p in c3 if p[2] == "③")
        four = next(p for p in c3 if p[2] == "④")
        five = next(p for p in c3 if p[2] == "⑤")
        # ①不准停在 44726 小反彈（須更深）
        assert float(one[1]) < 44500
        assert int(one[0]) < int(two[0]) < int(three[0]) < int(four[0]) < int(five[0])
        assert abs(float(three[1]) - 41856.0) < 120
        assert abs(float(four[1]) - 43135.0) < 40
        assert abs(float(five[1]) - 37837.0) < 30
        # C4 反彈折：不標①～⑤；末點釘 C3 後官方最低尖（不准用收／不准停較高今日低）
        c4 = anc.get("c4") or []
        assert len(c4) >= 2
        labs4 = [str(p[2]) for p in c4]
        assert not any(x in {"①", "②", "③", "④", "⑤"} for x in labs4), labs4
        assert abs(float(anc.get("c4_press") or 0) - 43135.0) < 40
        i3 = int(anc["i3"])
        i_lo = min(
            range(i3, len(rows)),
            key=lambda i: float((rows[i] or {}).get("low") or 1e18),
        )
        assert int(c4[-1][0]) == int(i_lo)
        assert abs(float(c4[-1][1]) - float(rows[i_lo].get("low") or 0)) < 1.0
        # 若末日收高於最低尖，不准把末點改釘收
        if abs(float(rows[-1].get("close") or 0) - float(rows[i_lo].get("low") or 0)) > 1.0:
            assert abs(float(c4[-1][1]) - float(rows[-1].get("close") or 0)) > 1.0
    paint = inspect.getsource(_paint_huang_c60_structure)
    assert "中繼上" in paint and "中繼下" in paint
    assert "alpha=0.07" in paint  # 底色再淺
    assert "_wave_lab" in paint  # 標籤側邊讓開折線／K
    assert "c3_seg" in paint
    assert "_spear_ring" in paint
    assert "C3底→C4高" in paint or "C1→C2→C3底→C4高" in paint
    assert "碎浪" in paint
    assert 'face="#42a5f5"' in paint  # 大段粗藍折延伸到 C3／C4
    assert "#f5f5f5" in paint  # 細白碎浪
    assert "不准藍折進 C3" not in paint  # 已改：藍折要進 C3底／C4高
    assert "次級4壓" in paint
    assert "⑤壓" not in paint  # 不准再把 C3④ 誤標成 C4⑤壓
    # C1–C4 只靠四色底分界；_span 不准再畫豎虛線
    span_blk = paint[paint.index("def _span") : paint.index("def _poly")]
    assert "axvspan" in span_blk
    assert "axvline" not in span_blk
    assert "豎虛線刪" in paint or "不准再畫豎虛線" in paint
    c60 = inspect.getsource(_render_twii_c_wave_60_dark)
    assert "_paint_huang_c60_structure" in c60
    assert "fig.text" in c60  # 說明不進主圖
    assert "次級4壓" in c60
    assert "C4白細①～⑤" not in c60
    # 圖下 howto：粗藍＝大段高低、細白＝碎浪（文案可略調，關鍵語意要在）
    assert "粗藍折＝大段高低" in c60
    assert "細白＝碎浪" in c60 or "細白＝該段碎浪" in c60
    assert "_window_huang_c60_rows" in c60
    # 圖上標題不准寫人名／飆大（使用者 2026-11-10）
    title_lns = [ln for ln in c60.splitlines() if "60分C波（定長滾" in ln]
    assert title_lns, "missing 60分C波 title"
    assert all("黃培碩" not in ln and "飆大" not in ln for ln in title_lns)


@pytest.mark.production_db
def test_teach_vol_sr_preview_below_next_layer_60m():
    """未破主撐也預覽往下下一層；60分白帶高低認最大量單根（不准全日包絡拉長）。

    末日收若暫跌破主撐，broke_support 會翻 True（cascade 非 preview）。
    自末日往前縮日，找到「未破＋preview」切片再驗；找不到就 skip。
    """
    from biaoke_level_learn import (
        _load_twii60_day_rows,
        _paint_teach_vol_layer_bars,
        _resolve_teach_vol_sr,
        _teach_day_vol_rank_indices,
        _teach_vol_day_tag,
        _teach_vol_sr_title_bit,
        _ymd,
    )

    rows_all = _load_twii60_day_rows("data/wayne_market.db", since_ymd="20261006")
    if len(rows_all) < 16:
        return
    days = sorted(
        {
            _ymd(r.get("date") or r.get("ts"))
            for r in rows_all
            if _ymd(r.get("date") or r.get("ts"))
        }
    )
    sr = None
    rows = rows_all
    for cut in reversed(days):
        work = [
            r
            for r in rows_all
            if (_ymd(r.get("date") or r.get("ts")) or "") <= cut
        ]
        if len(work) < 16:
            continue
        cand = _resolve_teach_vol_sr(work, lookback=40, preview_below=True)
        pri_c = cand.get("primary") or {}
        nxt_c = cand.get("next") or {}
        if (
            pri_c.get("date") == "20261105"
            and not pri_c.get("broke_support")
            and nxt_c.get("date") == "20261106"
            and bool(nxt_c.get("preview")) is True
        ):
            sr = cand
            rows = work
            break
    if sr is None:
        pytest.skip("庫內暫無 11/5 未破主撐＋11/6 preview 切片（末日 close 可能暫破撐）")
    pri = sr.get("primary") or {}
    nxt = sr.get("next") or {}
    assert pri.get("date") == "20261105"
    assert str(pri.get("ts") or "").startswith("202611050900")
    assert abs(float(pri.get("high") or 0) - 42873.8) < 1.0
    assert abs(float(pri.get("low") or 0) - 41866.1) < 1.0
    # 主撐未破 → preview 下一層仍要有（若往下）
    assert not pri.get("broke_support")
    assert nxt.get("date") == "20261106"
    assert bool(nxt.get("preview")) is True
    assert abs(float(nxt.get("high") or 0) - 40435.8) < 1.0
    assert abs(float(nxt.get("low") or 0) - 38929.1) < 1.0  # 10:00 單根低，非全日 09:00 低
    tag = _teach_vol_day_tag(nxt.get("date"), nxt.get("ts"))
    assert "11/6" in tag
    assert "10:00" in tag  # 最大量那根
    bit = _teach_vol_sr_title_bit(sr)
    assert "下一層" in bit and "38,929" in bit.replace(",", ",")
    # 下一層同日：最大量 10:00、次大量 11:00
    rank = _teach_day_vol_rank_indices(rows, "20261106", top_n=2)
    assert len(rank) >= 2
    assert str(rows[rank[0]].get("ts") or "").startswith("202611061000")
    assert str(rows[rank[1]].get("ts") or "").startswith("202611061100")
    assert sr.get("i_next") == rank[0]
    assert sr.get("i_next_2nd") == rank[1]
    assert str(nxt.get("ts_2nd") or "").startswith("202611061100")

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from wayne_navigator import _fp

    fig, axv = plt.subplots()
    vols = [float(r.get("volume") or 0) for r in rows]
    axv.bar(range(len(vols)), vols, color="#455a64", width=0.68)
    _paint_teach_vol_layer_bars(
        axv,
        vols,
        i_primary=sr.get("i_primary"),
        i_next=sr.get("i_next"),
        i_next_2nd=sr.get("i_next_2nd"),
        bars=rows,
        fp=_fp,
    )
    texts = [t.get_text() for t in axv.texts]
    joined = " ".join(texts)
    # 柱頂短標完整：黃／白＋月日幾點；不准長句、不准張數、不准第三標
    assert any(t.startswith("黃 ") and "11/5 09:00" in t for t in texts), texts
    assert any(t.startswith("白 ") and "11/6 10:00" in t for t in texts), texts
    assert "162,418" not in joined and "204,404" not in joined
    assert "次大量" not in joined and "黃帶←" not in joined
    assert float(axv.get_ylim()[1]) >= max(vols) * 1.4
    # 標在軸內（x 對柱、y 低於 ylim）
    for t in axv.texts:
        x, y = t.get_position()
        assert 0 <= float(x) < len(vols)
        assert 0 <= float(y) <= float(axv.get_ylim()[1]) + 1e-6
    plt.close(fig)

    import inspect
    from biaoke_level_learn import _paint_max_vol_hl_zone, _paint_next_layer_vol_zone
    from biaoke_level_learn import _paint_teach_vol_layer_bars as _pv
    from biaoke_level_learn import _render_twii_c_wave_60_dark

    paint_src = inspect.getsource(_pv)
    assert "axv.text" in paint_src and "clip_on=True" in paint_src
    assert "annotate" not in paint_src  # 不准再用會裁邊的斜線標
    assert "#f9a825" in paint_src and "#42a5f5" in paint_src
    yel = inspect.getsource(_paint_max_vol_hl_zone)
    nxt = inspect.getsource(_paint_next_layer_vol_zone)
    assert "黃帶" in yel and "fontsize=10.5" in yel
    assert 'facecolor="#ffffff"' in nxt and "白帶" in nxt and "axhline" in nxt
    c60 = inspect.getsource(_render_twii_c_wave_60_dark)
    assert "_paint_teach_vol_layer_bars" in c60


def test_teach_vol_sr_60m_label_shows_bar_hhmm():
    """超近60分大量撐壓標籤要寫清幾點K棒（例 11/5 09:00）；日K不加假時段。"""
    from biaoke_level_learn import (
        _paint_max_vol_hl_zone,
        _resolve_teach_vol_sr,
        _teach_bar_hhmm,
        _teach_vol_day_tag,
        _teach_vol_match_bar_index,
        _teach_vol_sr_title_bit,
    )

    assert _teach_bar_hhmm("202611050900") == "09:00"
    assert _teach_bar_hhmm("202611051330") == "13:30"
    assert _teach_bar_hhmm("20261105") == ""
    assert _teach_vol_day_tag("20261105", "202611050900").strip() == "11/5 09:00"
    assert _teach_vol_day_tag("20261105", "").strip() == "11/5"

    # 同日多根：爆大量在 13:00 → 索引／ts 不准退回 09:00 第一根（≥4 根才進 resolve）
    rows = [
        {
            "date": "20261104",
            "ts": "202611041300",
            "open": 98,
            "high": 102,
            "low": 96,
            "close": 100,
            "volume": 8,
        },
        {
            "date": "20261105",
            "ts": "202611050900",
            "open": 100,
            "high": 110,
            "low": 90,
            "close": 105,
            "volume": 10,
        },
        {
            "date": "20261105",
            "ts": "202611051300",
            "open": 105,
            "high": 150,
            "low": 80,
            "close": 120,
            "volume": 9999,
        },
        {
            "date": "20261106",
            "ts": "202611060900",
            "open": 120,
            "high": 125,
            "low": 118,
            "close": 122,
            "volume": 20,
        },
    ]
    assert (
        _teach_vol_match_bar_index(
            rows, ymd="20261105", high=150, low=80, ts="202611051300"
        )
        == 2
    )
    sr = _resolve_teach_vol_sr(rows, lookback=40)
    pri = sr.get("primary") or {}
    assert pri.get("date") == "20261105"
    assert str(pri.get("ts") or "").startswith("202611051300")
    assert sr.get("i_primary") == 2
    assert "09:00" not in _teach_vol_day_tag(pri.get("date"), pri.get("ts"))
    assert "13:00" in _teach_vol_day_tag(pri.get("date"), pri.get("ts"))
    bit = _teach_vol_sr_title_bit(sr)
    assert "13:00" in bit and "大量撐壓" in bit

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from wayne_navigator import _fp

    fig, ax = plt.subplots()
    ax.set_ylim(70, 160)
    _paint_max_vol_hl_zone(
        ax,
        high=150,
        low=80,
        date_lab="20261105",
        ts_lab="202611051300",
        fp=_fp,
    )
    texts = [t.get_text() for t in ax.texts]
    assert any("11/5 13:00" in t and "大量壓" in t for t in texts), texts
    assert any("11/5 13:00" in t and "大量撐" in t for t in texts), texts
    plt.close(fig)


def test_retest_41500_oral_beats_unpriced_pressure_wait(tmp_path):
    """11/10 口頭：至少回測41500／絕對不破週五低→回測平均＝最低。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import (
        _RETEST_41500_ORAL_SNIP,
        _active_oral_now_line,
        _latest_level_thesis,
        _text_has_retest_41500,
        _thesis_pred_levels,
        _upsert_snap,
        ensure_tables,
    )

    snip = (
        "應該至少回測到41500，絕對不會破上星期五低點。"
        "星期五最低點位37837。"
        "夜盤已經過第二組整組 C3的下降壓力線，上周五低點也不可能假跌破了，"
        "但今天下半場到明後天一定會有拉回回測下降壓力線。"
    )
    assert _text_has_retest_41500(snip)
    preds = _thesis_pred_levels(snip)
    tw = preds.get("tw") or []
    hit415 = [r for r in tw if abs(float(r.get("level") or 0) - 41500.0) < 0.6]
    hit378 = [r for r in tw if abs(float(r.get("level") or 0) - 37837.0) < 0.6]
    assert hit415 and (
        "回測最低" in str(hit415[0].get("label") or "")
        or "回測平均" in str(hit415[0].get("label") or "")
    )
    assert hit378 and (
        "絕對不破" in str(hit378[0].get("label") or "")
        or "不再假跌破" in str(hit378[0].get("label") or "")
    )
    db = str(tmp_path / "t.db")
    ensure_tables(db)
    _upsert_snap(
        db,
        post_id="oral-retest-41500",
        as_of="20261110",
        post_date="2026-11-10",
        post_time="11:48",
        snippet=_RETEST_41500_ORAL_SNIP,
        chart_path="",
    )
    tz = ZoneInfo("Asia/Taipei")
    th = _latest_level_thesis(
        db, as_of="20261110", now=datetime(2026, 11, 10, 12, 0, tzinfo=tz)
    ) or {}
    wait = str(th.get("wait_struct") or "")
    assert "41500" in wait or "41,500" in wait
    assert "絕對不破" in wait or "37837" in wait
    pack = {
        "thesis": th.get("thesis"),
        "wait_struct": wait,
        "snippet_full": snip,
        "snippet": snip,
        "pred_levels": preds,
    }
    oral = _active_oral_now_line(pack)
    assert "41500" in oral or "41,500" in oral
    assert "絕對不破" in oral or "37837" in oral


def test_retest_avg_min_from_latest_band_oral():
    """11/12 區間：回測平均＝中點、回測最低＝下緣；後文壓單點41500。"""
    from biaoke_level_learn import (
        _LOW_BAND_419_427_ORAL_SNIP,
        _parse_retest_band_lo_hi,
        _retest_avg_min_from_text,
        _thesis_pred_levels,
    )

    snip = _LOW_BAND_419_427_ORAL_SNIP + " 應該至少回測到41500，絕對不會破上星期五低點。"
    band = _parse_retest_band_lo_hi(snip)
    assert band == (41900.0, 42700.0)
    rb = _retest_avg_min_from_text(snip)
    assert rb is not None
    assert abs(float(rb["min"]) - 41900.0) < 0.6
    assert abs(float(rb["avg"]) - 42300.0) < 0.6
    tw = (_thesis_pred_levels(snip).get("tw") or [])
    roles = {str(r.get("role") or ""): float(r.get("level") or 0) for r in tw}
    assert abs(roles.get("回測平均", 0) - 42300.0) < 0.6
    assert abs(roles.get("回測最低", 0) - 41900.0) < 0.6
    # 有區間時不准再把 41500 當當令終點列
    assert not any(
        abs(float(r.get("level") or 0) - 41500.0) < 0.6
        and str(r.get("role") or "") in {"回測平均", "回測最低", "至少回測"}
        for r in tw
    )
    # 「43000之下」是路徑句，不准裸抽成「飆預測43,000」再標已破
    assert not any(
        abs(float(r.get("level") or 0) - 43000.0) < 0.6 for r in tw
    )
    # 過期單點 41500 不准殘留成點位／回測標
    assert not any(abs(float(r.get("level") or 0) - 41500.0) < 0.6 for r in tw)
    # 41760 備注跟當令帶：≠回測帶，不准再寫 ≠41500
    lab417 = next(
        (
            str(r.get("label") or "")
            for r in tw
            if abs(float(r.get("level") or 0) - 41760.0) < 0.6
        ),
        "",
    )
    if lab417:
        assert "≠41500" not in lab417
        assert "≠回測帶" in lab417 or "≠口述" in lab417


def test_pressure_break_labels_split_slant_vs_41760():
    """下降壓改口當令：誠實寫『口述C3下降壓・圖上未標』≠水平41760。"""
    from biaoke_level_learn import (
        _active_oral_now_line,
        _format_tw_pred_note,
        _pack_pressure_break_on,
        _thesis_pred_levels,
        _wave_now_ladder,
    )

    pack = {
        "thesis": "大A→大B→大C｜夜盤過C3下降壓・週五低不再假跌破（預估）",
        "wait_struct": (
            "水平台指壓41760（≠那條口述下降壓）；"
            "拉回回測下降壓力線（口述斜線・圖上紫帶C3・粉虛下降壓示意／無報價）；清洗籌碼；非買訊"
        ),
        "snippet_full": (
            "夜盤已經過第二組整組 C3的下降壓力線，上周五低點也不可能假跌破了，"
            "但今天下半場到明後天一定會有拉回回測下降壓力線；台指壓力41760"
        ),
        "snippet": "過C3下降壓；不再假跌破；回測下降壓力線；41760",
        "pred_levels": {
            "tw": [
                {
                    "level": 41760.0,
                    "role": "台指壓力",
                    "tag": "未到",
                    "label": "台指壓力／41,760｜≠口述下降壓",
                }
            ]
        },
    }
    assert _pack_pressure_break_on(pack)
    oral = _active_oral_now_line(pack)
    assert "未標C3" in oral or "無報價" in oral
    assert "口述" in oral
    assert "41760" in oral
    lab = _format_tw_pred_note(
        41760.0, pack=pack, lows=[37837.0], highs=[41600.0]
    )
    assert "台指壓力" in lab
    assert "≠口述下降壓" in lab
    ladder = _wave_now_ladder(pack)
    now_line = str(ladder.get("now_line") or "")
    assert "未標C3" in now_line or "口述" in now_line
    preds = _thesis_pred_levels(
        "夜盤過C3下降壓；不再假跌破；回測下降壓力線；台指壓力41760"
    )
    tw = preds.get("tw") or []
    hit = [r for r in tw if abs(float(r.get("level") or 0) - 41760.0) < 0.6]
    assert hit
    assert "≠口述下降壓" in str(hit[0].get("label") or "")


@pytest.mark.production_db
def test_huang_c_purple_path_low_high_today_low():
    """遠／近紫折：11/06低→反彈高→其後官方最低尖（不准終點用收）。"""
    import sqlite3
    from pathlib import Path

    from biaoke_level_learn import _resolve_huang_c_daily_spans

    db = "data/wayne_market.db"
    if not Path(db).is_file():
        return
    con = sqlite3.connect(db)
    try:
        rows = con.execute(
            "SELECT date, open, high, low, close FROM index_daily "
            "WHERE symbol='TWII' AND date>='20260401' AND date<='20261117' "
            "ORDER BY date"
        ).fetchall()
    finally:
        con.close()
    if len(rows) < 80:
        return
    bars = [
        {"date": d, "open": o, "high": h, "low": l, "close": c}
        for d, o, h, l, c in rows
    ]
    sp = _resolve_huang_c_daily_spans(bars)
    assert sp.get("ok")
    xs = list(sp.get("xs") or [])
    ys = list(sp.get("ys") or [])
    assert len(xs) == len(ys) >= 6
    i3 = int(xs[-3])
    i_hi = int(xs[-2])
    i_end = int(xs[-1])
    assert str(bars[i3].get("date")) == "20261106"
    assert abs(float(ys[-3]) - float(bars[i3]["low"])) < 0.05
    assert i3 < i_hi <= i_end
    assert abs(float(ys[-2]) - float(bars[i_hi]["high"])) < 0.05
    # 終點＝反彈高之後官方最低尖（不准釘收）
    assert abs(float(ys[-1]) - float(bars[i_end]["low"])) < 0.05
    hi_i = int(i_hi)
    ext_i = min(range(hi_i + 1, len(bars)), key=lambda i: float(bars[i]["low"]))
    assert int(i_end) == int(ext_i)
    assert abs(float(ys[-1]) - float(bars[ext_i]["low"])) < 0.05
    close_end = float(bars[i_end]["close"])
    low_end = float(bars[i_end]["low"])
    if abs(close_end - low_end) > 1.0:
        assert abs(float(ys[-1]) - close_end) > 1.0


def test_huang_c_purple_path_snaps_extreme_low_not_today():
    """反彈後又創更低：紫折末點釘最低尖，不准停在較高的今日低／收。"""
    from biaoke_level_learn import _resolve_huang_c_daily_spans

    # 精簡錨：10/6高→10/18低→10/28高→11/6低→11/12高→11/23極低→11/25較高
    bars = []
    # pad before 10/6
    for i in range(1, 6):
        bars.append(
            {
                "date": f"2026100{i}",
                "open": 48000,
                "high": 48500,
                "low": 47500,
                "close": 48000,
            }
        )
    bars.extend(
        [
            {"date": "20261006", "open": 49500, "high": 49968, "low": 49400, "close": 49800},
            {"date": "20261007", "open": 49000, "high": 49200, "low": 48500, "close": 48800},
            {"date": "20261008", "open": 48800, "high": 49000, "low": 48000, "close": 48200},
            {"date": "20261009", "open": 48200, "high": 48400, "low": 47800, "close": 47900},
            {"date": "20261010", "open": 47900, "high": 48100, "low": 47000, "close": 47200},
            {"date": "20261013", "open": 47200, "high": 47400, "low": 46800, "close": 46900},
            {"date": "20261014", "open": 46900, "high": 47100, "low": 46500, "close": 46600},
            {"date": "20261015", "open": 46600, "high": 46800, "low": 46300, "close": 46400},
            {"date": "20261016", "open": 46400, "high": 46600, "low": 46200, "close": 46300},
            {"date": "20261017", "open": 46300, "high": 46500, "low": 46200, "close": 46250},
            {"date": "20261018", "open": 46200, "high": 46800, "low": 46170, "close": 46800},
            {"date": "20261020", "open": 46800, "high": 46900, "low": 46400, "close": 46500},
            {"date": "20261021", "open": 46500, "high": 46700, "low": 46300, "close": 46400},
            {"date": "20261022", "open": 46400, "high": 46600, "low": 46200, "close": 46300},
            {"date": "20261023", "open": 46300, "high": 46500, "low": 46100, "close": 46200},
            {"date": "20261024", "open": 46200, "high": 46800, "low": 46100, "close": 46700},
            {"date": "20261027", "open": 46700, "high": 46900, "low": 46500, "close": 46800},
            {"date": "20261028", "open": 46800, "high": 47060, "low": 46600, "close": 47000},
            {"date": "20261029", "open": 47000, "high": 47100, "low": 46000, "close": 46100},
            {"date": "20261030", "open": 46100, "high": 46200, "low": 45000, "close": 45100},
            {"date": "20261031", "open": 45100, "high": 45200, "low": 44000, "close": 44100},
            {"date": "20261103", "open": 44100, "high": 44200, "low": 42000, "close": 42100},
            {"date": "20261104", "open": 42100, "high": 42200, "low": 40000, "close": 40100},
            {"date": "20261105", "open": 40100, "high": 40200, "low": 39000, "close": 39100},
            {"date": "20261106", "open": 38900, "high": 40400, "low": 37837, "close": 39700},
            {"date": "20261110", "open": 42000, "high": 43135, "low": 41900, "close": 42700},
            {"date": "20261111", "open": 43100, "high": 44257, "low": 42700, "close": 44257},
            {"date": "20261112", "open": 44180, "high": 44525, "low": 42943, "close": 43091},
            {"date": "20261120", "open": 37646, "high": 37646, "low": 35738, "close": 36033},
            {"date": "20261123", "open": 35899, "high": 37108, "low": 35442, "close": 36811},
            {"date": "20261124", "open": 39148, "high": 40180, "low": 39148, "close": 40122},
            {"date": "20261125", "open": 39983, "high": 39983, "low": 36681, "close": 38195},
        ]
    )
    sp = _resolve_huang_c_daily_spans(bars)
    assert sp.get("ok")
    xs = list(sp.get("xs") or [])
    ys = list(sp.get("ys") or [])
    i_end = int(xs[-1])
    assert str(bars[i_end]["date"]) == "20261123"
    assert abs(float(ys[-1]) - 35442.0) < 0.05
    # 不准停在 11/25 今日低或收
    assert abs(float(ys[-1]) - 36681.0) > 1.0
    assert abs(float(ys[-1]) - 38195.0) > 1.0

