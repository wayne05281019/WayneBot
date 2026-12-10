# -*- coding: utf-8 -*-
"""ew-v6：處置分盤＋主力裸K＋已確認細浪＋交替＋第4浪三態＋放大鏡週期＋圖面五項摘要。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import disposition_status as ds
from disposition_status import (
    DispositionInfo,
    disposition_from_rows,
    parse_match_interval,
    parse_tpex_rows,
    parse_twse_rows,
)
from elliott_wave_engine import (
    ENGINE_VERSION,
    Pivot,
    WAVE_COLORS,
    _bull_start_gate,
    analyze_main_force_and_naked_k,
    analyze_wave_structure,
    classify_wave4_state,
    evaluate_alternation,
    extract_confirmed_subwaves,
)
from scenario_forecast_chart import (
    _INSET_RECT,
    _leg_role,
    _summary_box_lines,
    render_scenario_layout,
    select_subwave_timeframe,
)

_DISP = DispositionInfo(
    is_disposition=True, match_interval_min=2, period_str="12/04~12/10",
    start_ymd="20261204", end_ymd="20261210", measure="再次處置", market="TPEX", checked=True,
)


def _df(rows):
    """rows: [(date, o, h, l, c, v)]"""
    return pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"])


def _days(n: int, end: str = "2026-12-10"):
    return [d.strftime("%Y-%m-%d") for d in pd.bdate_range(end=end, periods=n)]


def test_engine_version_and_colors():
    assert ENGINE_VERSION.startswith("ew-v6")
    assert WAVE_COLORS["main_impulse"] == ("#f5c542", 2.0)
    assert WAVE_COLORS["main_corrective"] == ("#38bdf8", 2.0)
    assert WAVE_COLORS["sub_impulse"] == ("#fb923c", 1.1)
    assert WAVE_COLORS["sub_corrective"] == ("#c084fc", 1.1)
    assert WAVE_COLORS["invalidation"] == ("#ef4444", 1.6)


# ---------- 處置名單解析 ----------

@pytest.mark.parametrize(
    "text,want",
    [
        ("以人工管制之撮合終端機執行撮合作業（約每二分鐘撮合一次）", 2),
        ("約每5分鐘撮合一次", 5),
        ("約每二十分鐘撮合一次", 20),
        ("約每２０分鐘撮合", 20),
        ("約每二十五分鐘撮合一次", 25),
        ("無撮合間隔文字", 0),
    ],
)
def test_parse_match_interval(text, want):
    assert parse_match_interval(text) == want


def test_parse_twse_and_tpex_rows():
    twse = parse_twse_rows(
        [
            {
                "Code": "6213", "Name": "聯茂", "DispositionPeriod": "115/12/08～115/12/16",
                "DispositionMeasures": "第二次處置", "Detail": "約每二十分鐘撮合一次",
            }
        ]
    )
    assert twse == [
        {"stock_id": "6213", "start_ymd": "20261208", "end_ymd": "20261216",
         "interval_min": 20, "measure": "第二次處置", "market": "TWSE"}
    ]
    tpex = parse_tpex_rows(
        {
            "tables": [
                {
                    "data": [
                        ["1", "115/12/03", "7717<br>(連結)", "萊德光電-KY", "2", "115/12/04~115/12/10",
                         "原因", "再次處置", "<p>約每5分鐘撮合一次</p>", "680", "30"],
                    ]
                }
            ]
        }
    )
    assert tpex[0]["stock_id"] == "7717"
    assert tpex[0]["interval_min"] == 5
    assert tpex[0]["start_ymd"] == "20261204" and tpex[0]["end_ymd"] == "20261210"


def test_disposition_window_active_only_inside_period():
    rows = [{"stock_id": "7717", "start_ymd": "20261204", "end_ymd": "20261210",
             "interval_min": 20, "measure": "再次處置", "market": "TPEX"}]
    on = disposition_from_rows(rows, "7717", "20261209")
    assert on.is_disposition and on.match_interval_min == 20
    assert on.tag == "20分盤處置 12/04~12/10"
    off = disposition_from_rows(rows, "7717", "20261211")
    assert not off.is_disposition and off.checked
    assert not disposition_from_rows(rows, "2330", "20261209").is_disposition


def test_load_rows_uses_stored_table_offline(tmp_path: Path):
    db = str(tmp_path / "d.db")
    sqlite3.connect(db).close()
    ds.clear_disposition_cache()
    ds._store_rows(db, [{"stock_id": "3529", "start_ymd": "20261209", "end_ymd": "20261215",
                         "interval_min": 5, "measure": "第一次處置", "market": "TPEX"}])
    info = ds.disposition_for("3529", db, "20261210")
    assert info.is_disposition and info.match_interval_min == 5 and info.checked
    ds.clear_disposition_cache()


def test_load_rows_failure_is_unchecked_not_fake(tmp_path: Path, monkeypatch):
    ds.clear_disposition_cache()
    monkeypatch.setattr(ds, "fetch_disposition_rows", lambda timeout=4.0: ([], False))
    monkeypatch.setenv("WAYNE_DISPOSITION_LIVE", "1")
    info = ds.disposition_for("2330", str(tmp_path / "none.db"), "20261210")
    assert not info.is_disposition and not info.checked
    ds.clear_disposition_cache()


# ---------- 放大鏡週期 ----------

def test_select_subwave_timeframe_disposition_lock():
    assert select_subwave_timeframe(20, 5000, _DISP) == "1D"
    assert select_subwave_timeframe(8, 5000, _DISP) == "60m"
    assert select_subwave_timeframe(3, 5000, None) == "30m"
    assert select_subwave_timeframe(3, 5000, _DISP) == "60m"
    assert select_subwave_timeframe(3, 800, None) == "60m"
    assert select_subwave_timeframe(3, 50_000, _DISP) == "60m"


# ---------- 主力心態 × 裸K ----------

def _base_rows(n=30, vol=1000.0, end="2026-12-10"):
    d = _days(n, end)
    return [(d[i], 100.0, 101.0, 99.0, 100.0, vol) for i in range(n)]


def test_main_force_disposition_lock():
    rows = _base_rows(30, 5000.0)
    d = [r[0] for r in rows]
    for i, day in enumerate(d):
        if day >= "2026-12-04":
            rows[i] = (day, 100.0, 101.0, 99.5, 100.5, 800.0)
    rows[-1] = (d[-1], 100.0, 102.0, 99.8, 101.8, 700.0)
    mf = analyze_main_force_and_naked_k(_df(rows), _DISP)
    assert mf.tag == "處置縮量鎖碼" and mf.bias == "bullish"
    assert "2分盤" in mf.detail


def test_main_force_disposition_dump_warning():
    rows = _base_rows(30, 5000.0)
    d = [r[0] for r in rows]
    for i, day in enumerate(d):
        if day >= "2026-12-04":
            rows[i] = (day, 100.0, 101.0, 99.5, 100.5, 800.0)
    rows[-1] = (d[-1], 102.0, 103.0, 96.0, 96.5, 3000.0)
    mf = analyze_main_force_and_naked_k(_df(rows), _DISP)
    assert mf.tag == "處置爆量倒貨警戒" and mf.bias == "bearish_warn"


def test_main_force_normal_tags():
    rows = _base_rows(30, 1000.0)
    rows[-1] = (rows[-1][0], 100.0, 106.2, 99.8, 106.0, 2000.0)
    assert analyze_main_force_and_naked_k(_df(rows)).tag == "帶量裸K表態"

    rows = _base_rows(30, 1000.0)
    rows[-1] = (rows[-1][0], 100.0, 108.0, 99.5, 100.5, 2200.0)
    assert analyze_main_force_and_naked_k(_df(rows)).tag == "無量反彈／上影線出貨"

    rows = _base_rows(30, 1000.0)
    assert analyze_main_force_and_naked_k(_df(rows)).tag == "裸K中性整理"

    short = analyze_main_force_and_naked_k(_df(_base_rows(4)))
    assert short.tag == "資料不足"


# ---------- 交替原則 ----------

def test_evaluate_alternation_branches():
    assert "浪4偏橫盤複雜整理" in evaluate_alternation(0.62, 3, 10)
    assert "浪4須提防急殺回測" in evaluate_alternation(0.35, 12, 10)
    assert "型態未定" in evaluate_alternation(0.62, 12, 10)


# ---------- 第4浪三態 ----------

def _path_df(points, per_leg=4, start="2026-10-01"):
    """以轉折點線性插值成日K（高低各 ±0.2）。"""
    closes = []
    for a, b in zip(points, points[1:]):
        closes.extend(np.linspace(a, b, per_leg + 1)[:-1].tolist())
    closes.append(points[-1])
    d = [x.strftime("%Y-%m-%d") for x in pd.bdate_range(start=start, periods=len(closes))]
    rows = [(d[i], c, c + 0.2, c - 0.2, c, 1000.0) for i, c in enumerate(closes)]
    return _df(rows)


def _p3_pivot(df):
    i = int(np.argmax(df["high"].values))
    return Pivot(i, "", float(df["high"].iloc[i]), "H")


def test_wave4_state_truncated_c():
    df = _path_df([100, 120, 105, 114, 108, 109.5])
    st = classify_wave4_state(df, Pivot(0, "", 100.0, "H"), _p3_pivot(df))
    assert st.state == "STATE_B_TRUNCATED_C"
    assert st.confirm_price == pytest.approx(114.2, abs=0.01)
    assert [lab for lab, _ in st.subs] == ["4-a", "4-b", "4-c"]
    assert st.label == "失敗C" and "才確認" in st.note


def _confirm_df(last_vol):
    df = _path_df([100, 120, 105, 114, 108, 109.5])
    last = df.iloc[-1]
    extra = pd.DataFrame([{
        "date": (pd.to_datetime(last["date"]) + pd.offsets.BDay(1)).strftime("%Y-%m-%d"),
        "open": 110.0, "high": 116.5, "low": 109.8, "close": 116.0, "volume": last_vol,
    }])
    return pd.concat([df, extra], ignore_index=True)


def test_wave4_truncated_c_confirmed_when_close_above_4b_with_volume():
    df = _confirm_df(2500.0)
    p3 = _p3_pivot(df.iloc[:-1])
    st = classify_wave4_state(df.iloc[:-1], Pivot(0, "", 100.0, "H"), p3)
    assert st.label == "失敗C"
    st2 = classify_wave4_state(df, Pivot(0, "", 100.0, "H"), p3, end_idx=len(df) - 2)
    assert st2.state == "STATE_B_TRUNCATED_C" and st2.label == "失敗C確認"
    assert "帶量（前5日均量 2.5 倍）站上 4-b 114.2 → 第 5 浪啟動" in st2.note


def test_wave4_truncated_c_above_4b_without_volume_waits():
    df = _confirm_df(900.0)
    st = classify_wave4_state(df, Pivot(0, "", 100.0, "H"), _p3_pivot(df.iloc[:-1]), end_idx=len(df) - 2)
    assert st.label == "失敗C" and "待帶量確認" in st.note


def test_wave4_state_standard():
    df = _path_df([100, 120, 105, 114, 104.5, 106])
    st = classify_wave4_state(df, Pivot(0, "", 100.0, "H"), _p3_pivot(df))
    assert st.state == "STATE_A_STANDARD"
    assert st.confirm_price is None


def test_wave4_state_triangle_lines():
    df = _path_df([100, 120, 105, 116, 108, 113, 110])
    st = classify_wave4_state(df, Pivot(0, "", 100.0, "H"), _p3_pivot(df))
    assert st.state == "STATE_C_TRIANGLE"
    (u0, u1), (l0, l1) = st.upper_line, st.lower_line
    assert u1[1] < u0[1] and l1[1] > l0[1]


def test_wave4_state_pending_when_fresh():
    df = _path_df([100, 120])
    st = classify_wave4_state(df, Pivot(0, "", 100.0, "H"), _p3_pivot(df))
    assert st.state == "PENDING"


# ---------- 已確認細浪 ----------

def test_confirmed_subwaves_pinned_or_empty():
    df = _path_df([100, 110, 106, 125, 118, 132, 120, 125], per_leg=4)
    p0 = Pivot(0, "", float(df["low"].iloc[0]), "L")
    end_idx = 20
    p1 = Pivot(end_idx, "", float(df["high"].iloc[end_idx]), "H")
    subs, _ = extract_confirmed_subwaves(df, p0, p1, "1", "impulse", bull=True)
    assert subs and subs[-1][1].idx == p1.idx and subs[-1][1].price == p1.price
    last = Pivot(len(df) - 1, "", float(df["high"].iloc[-1]), "H")
    assert extract_confirmed_subwaves(df, p0, last, "1", "impulse", True)[0] == []
    short = Pivot(3, "", float(df["high"].iloc[3]), "H")
    assert extract_confirmed_subwaves(df, p0, short, "1", "impulse", True)[0] == []


# ---------- 起點閘門：處置期量能 ----------

def _gate_df(disp_window: bool):
    n = 40
    d = _days(n, "2026-12-10")
    rows = []
    for i in range(n):
        v = 5000.0 if i < 30 else 600.0
        rows.append([d[i], 100.0, 100.5, 99.5, 100.0, v])
    # (0) idx30 低 → (1) idx33 高 → (2) idx35 低 → 突破 idx37 收過 (1) → (3) idx39
    seq = {30: 95, 31: 98, 32: 101, 33: 104, 34: 101, 35: 99, 36: 102, 37: 106, 38: 108, 39: 110}
    for i, c in seq.items():
        rows[i][1:5] = [c - 0.5, c + 0.3, c - 0.7, c]
    rows[37][1] = 102.0
    rows[37][5] = 700.0
    df = _df([tuple(r) for r in rows])
    disp = DispositionInfo(True, 20, "12/01~12/14", "20261101", "20261231", "第一次處置", "TWSE", True)
    return df, (disp if disp_window else None)


def test_gate_uses_disposition_volume_base():
    df, disp = _gate_df(True)
    p0 = Pivot(30, "", 94.3, "L")
    p1 = Pivot(33, "", 104.3, "H")
    p2 = Pivot(35, "", 98.3, "L")
    p3 = Pivot(39, "", 110.3, "H")
    ok_plain, _, why_plain = _bull_start_gate(df, [], p0, p1, p2, p3, None)
    assert not ok_plain and "未帶量" in why_plain
    ok, lines, _ = _bull_start_gate(df, [], p0, p1, p2, p3, disp)
    assert ok and any("處置期" in s for s in lines)


def test_gate_bear_rebound_band_reason():
    df, _ = _gate_df(False)
    p0 = Pivot(30, "", 94.3, "L")
    p1 = Pivot(33, "", 104.3, "H")
    p2 = Pivot(35, "", 98.3, "L")
    p3 = Pivot(39, "", 110.3, "H")
    prior = [Pivot(5, "", 130.0, "H"), Pivot(20, "", 112.0, "H")]
    df.loc[30:39, "volume"] = 6000.0
    ok, _, why = _bull_start_gate(df, prior, p0, p1, p2, p3, None)
    assert not ok and "空頭修正反彈" in why and "0.382～0.618" in why


# ---------- 圖面 ----------

def test_leg_role_mapping():
    assert _leg_role("(1)") == "impulse" and _leg_role("(3)") == "impulse"
    assert _leg_role("(2)") == "corrective" and _leg_role("(4)測底") == "corrective"
    assert _leg_role("A") == "impulse" and _leg_role("B") == "corrective"
    assert _leg_role("4-c(失敗C)") == "impulse" and _leg_role("4-b") == "corrective"


def test_inset_is_thirty_percent_wide():
    assert 0.28 <= _INSET_RECT[2] <= 0.32


def _impulse_like_df():
    pts = [80, 60, 70, 64, 90, 80, 120, 108, 115]
    df = _path_df(pts, per_leg=8, start="2026-06-01")
    df["volume"] = 3000.0
    return df


def test_summary_box_has_five_fixed_items(tmp_path: Path):
    df = _impulse_like_df()
    res = analyze_wave_structure(df, "T6", "測試", disposition=_DISP)
    lines = "\n".join(_summary_box_lines(res, True))
    for head in ("起點定錨", "交替原則", "第4浪狀態", "主力心態與量價裸K", "防守與目標"):
        assert f"• {head}：" in lines
    out = str(tmp_path / "t6.png")
    assert render_scenario_layout(df, res, stock_id="T6", stock_name="測試", out_path=out) == out
    assert Path(out).stat().st_size > 20_000


def test_report_footer_once_and_disposition_line():
    df = _impulse_like_df()
    rows = df.copy()
    rows["date"] = _days(len(rows), "2026-12-10")
    res = analyze_wave_structure(rows, "T7", "測試", disposition=_DISP)
    txt = res.detailed_report_text
    assert txt.endswith("滾動推論・非買訊") and txt.count("非買訊") == 1
    assert "處置狀態：2分盤處置 12/04~12/10" in txt
    assert res.main_force is not None and "主力心態：" in txt


# ---------- 出關後 1～3 日換手震盪期 ----------

_ENDED = [{"stock_id": "7717", "start_ymd": "20261127", "end_ymd": "20261203",
           "interval_min": 5, "measure": "第一次處置", "market": "TPEX"}]


def test_post_disposition_days_counts_open_days():
    # 12/03（四）結束 → 12/04 第1日、12/07（一）第2日、12/08 第3日、12/09 已超過
    assert disposition_from_rows(_ENDED, "7717", "20261204").post_disposition_days == 1
    d2 = disposition_from_rows(_ENDED, "7717", "20261207")
    assert d2.post_disposition_days == 2 and not d2.is_disposition
    assert d2.post_tag == "出關第2日・換手震盪期"
    assert disposition_from_rows(_ENDED, "7717", "20261208").post_disposition_days == 3
    d4 = disposition_from_rows(_ENDED, "7717", "20261209")
    assert d4.post_disposition_days == 0 and d4.post_tag == ""
    assert disposition_from_rows(_ENDED, "7717", "20261203").is_disposition


def _post_df(last):
    rows = _base_rows(30, 800.0, end="2026-12-07")
    rows[-1] = (rows[-1][0], *last)
    return _df(rows)


_POST2 = DispositionInfo(post_disposition_days=2, period_str="11/27~12/03", start_ymd="20261127",
                         end_ymd="20261203", checked=True)


def test_post_release_heavy_volume_long_wicks_is_washout_not_dump():
    # 放量 5 倍、上下影都長、收紅守住 → 換手洗盤觀察，不准判出貨
    mf = analyze_main_force_and_naked_k(_post_df((100.0, 108.0, 93.0, 101.0, 4000.0)), _POST2, [98.0])
    assert mf.tag == "出關換手洗盤觀察" and mf.bias == "bullish"
    assert "出關第2日" in mf.detail and "以收盤為準" in mf.detail
    # 同一根在沒有出關旗標時，舊邏輯會判上影出貨／爆量警戒
    assert analyze_main_force_and_naked_k(_post_df((100.0, 108.0, 99.0, 100.5, 4000.0))).bias == "bearish_warn"


def test_post_release_long_black_without_break_stays_observe():
    mf = analyze_main_force_and_naked_k(_post_df((104.0, 104.5, 98.5, 99.0, 4000.0)), _POST2, [97.0])
    assert mf.tag == "出關換手洗盤觀察" and mf.bias == "neutral"


def test_post_release_long_black_breaking_support_warns():
    mf = analyze_main_force_and_naked_k(_post_df((104.0, 104.5, 95.5, 96.0, 4000.0)), _POST2, [98.0])
    assert mf.tag == "出關爆量倒貨警戒" and mf.bias == "bearish_warn"
    assert "收破關鍵支撐 98.0" in mf.detail


def test_post_release_subtitle_tag_and_report(tmp_path: Path):
    df = _impulse_like_df()
    df["date"] = _days(len(df), "2026-12-07")
    res = analyze_wave_structure(df, "T8", "測試", disposition=_POST2)
    assert "出關第2日・換手震盪期" in res.detailed_report_text
    assert res.main_force.tag.startswith("出關")
    out = str(tmp_path / "t8.png")
    import matplotlib.pyplot as plt

    captured = []
    orig = plt.Figure.text

    def _spy(self, x, y, s, *a, **k):
        captured.append(str(s))
        return orig(self, x, y, s, *a, **k)

    plt.Figure.text = _spy
    try:
        render_scenario_layout(df, res, stock_id="T8", stock_name="測試", out_path=out)
    finally:
        plt.Figure.text = orig
    assert any("[出關第2日・換手震盪期]" in t for t in captured)
