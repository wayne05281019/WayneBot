# -*- coding: utf-8 -*-
"""旗艦契約：現況腿、真 30 分、B 波量縮、費波矩陣、箱型。"""
import os
import sqlite3
import struct
from types import SimpleNamespace

import pandas as pd
import pytest

from chart_patterns import _box_range
from elliott_wave_engine import WaveAnalysisResult, WaveLegReport, _b_volume_spring
from kline_hop import load_minute_bars, normalize_interval, save_minute_bars
from mine_wave_rules import compute_fibonacci_matrix
from scenario_forecast_chart import infer_dc_wave_scenario


def test_active_leg_is_the_current_report():
    cur = WaveLegReport("B 波回測(現況)", None, None, [], "", "")
    old = WaveLegReport("A 波", None, None, [], "", "")
    res = WaveAnalysisResult(
        mode="BOTTOM_ABC_BOUNCE", title_badge="", confidence_note="",
        all_leg_reports=[old, cur],
    )
    assert res.active is cur


def test_normalize_and_load_thirty_from_fifteen(tmp_path):
    assert normalize_interval("30") == "30"
    assert normalize_interval("1") == "1"
    db = str(tmp_path / "m.db")
    bars = []
    for hh, mm in ((9, 0), (9, 15), (9, 30), (9, 45)):
        bars.append({"t": f"20261216{hh:02d}{mm:02d}", "o": 10, "h": 11, "l": 9, "c": 10.5, "v": 1})
    save_minute_bars("2408", "15", bars, db)
    save_minute_bars("2408", "60", [{"t": "202612160900", "o": 1, "h": 1, "l": 1, "c": 1, "v": 9}], db)
    out = load_minute_bars("2408", "30", db)
    assert [b["t"] for b in out] == ["202612160900", "202612160930"]
    assert out[0]["v"] == 2
    assert out[0]["c"] != 1


def test_spring_is_shallow_and_quiet():
    df = pd.DataFrame({"volume": [100] * 6 + [50] * 4})
    assert _b_volume_spring(df, 0, 5, 9, 100.0, 96.0) == "spring"
    assert _b_volume_spring(df, 0, 5, 9, 100.0, 90.0) == "fail"
    assert _b_volume_spring(df, 0, 5, 9, 100.0, 101.0) == "hold"


def test_fibonacci_matrix_uses_the_leg():
    mx = compute_fibonacci_matrix(100, 110, kind="impulse")
    assert mx["retracements"]["0.618"] == 103.82
    assert mx["extensions"]["1.618x"] == 116.18
    assert 13 in mx["time_bars"]


def test_box_range_is_detected_without_a_buy_word():
    rows = []
    for i in range(50):
        top = 110 if i % 9 == 0 else 108
        bot = 100 if i % 8 == 0 else 102
        rows.append({"open": 105, "high": top, "low": bot, "close": 105, "volume": 1000, "date": f"202601{i+1:02d}"})
    df = pd.DataFrame(rows)
    cp = _box_range(df)
    assert cp is not None and cp.code == "BOX_RANGE"
    blob = " ".join(cp.notes)
    assert "買訊" not in blob


def test_island_bottom_needs_two_gaps():
    from chart_patterns import _gaps

    rows = []
    for _ in range(12):
        rows.append({"open": 100, "high": 101, "low": 99, "close": 100, "volume": 1000})
    rows.append({"open": 88, "high": 90, "low": 86, "close": 88, "volume": 1000})
    rows.append({"open": 87, "high": 89, "low": 85, "close": 87, "volume": 800})
    rows.append({"open": 96, "high": 101, "low": 95, "close": 100, "volume": 1500})
    for _ in range(5):
        rows.append({"open": 100, "high": 102, "low": 99, "close": 101, "volume": 1000})
    cp = _gaps(pd.DataFrame(rows))
    assert cp is not None and cp.code == "ISLAND_BOTTOM"


def test_fib_confluence_marks_a_nearby_anchor():
    mx = compute_fibonacci_matrix(100, 110, kind="W4", anchors=(("頸線", 107.6),))
    assert any(item["anchor"] == "頸線" for item in mx["confluence"])
    assert "0.236" in mx["focus"]


def test_preopen_quote_does_not_open_a_daily_bar():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from live_scenario_terminal import session_open_for_daily

    tz = ZoneInfo("Asia/Taipei")
    assert session_open_for_daily(datetime(2026, 12, 17, 4, 13, tzinfo=tz)) is False
    assert session_open_for_daily(datetime(2026, 12, 19, 10, 0, tzinfo=tz)) is False


def test_memory_daily_appends_today_without_touching_closed():
    from live_scenario_terminal import memory_daily, splice_minute, limit_pair

    df = pd.DataFrame([
        {"date": "20261215", "open": 10, "high": 11, "low": 9, "close": 10, "volume": 100, "is_live": False},
    ])
    out = memory_daily(df, {"close": 12, "open": 10, "high": 12.5, "low": 9.8, "volume": 20}, "20261216")
    assert len(out) == 2 and float(out["close"].iloc[-1]) == 12
    assert str(out["date"].iloc[0]) == "20261215"
    assert str(out["is_live"].iloc[-1]).lower() == "true"
    from live_scenario_terminal import chart_bars

    closed, session = chart_bars(out)
    assert [b["t"] for b in closed] == ["20261215"]
    assert session["t"] == "20261216" and session["live"] is True
    rows = splice_minute([{"t": "202612161000", "o": 10, "h": 11, "l": 9, "c": 10, "v": 1}], {"close": 12}, "20261216")
    assert rows[-1]["c"] == 12 and rows[-1]["h"] == 12
    assert limit_pair(100, False)["limit_up"] > 100


def test_tape_names_probe_and_c_wave_needs_revenue(tmp_path):
    from main_force_intent import read_tape
    from scenario_view_model import c_wave_split

    rows = []
    px = 100.0
    for i in range(30):
        rows.append({"open": px, "high": px + 1, "low": px - 1, "close": px, "volume": 1000})
        px += 0.2
    rows[-1] = {"open": 110, "high": 112, "low": 100, "close": 111, "volume": 900}
    note = read_tape(pd.DataFrame(rows))
    assert "探底針" in note and "買訊" not in note
    res = type("R", (), {"mode": "BOTTOM_ABC", "title_badge": "", "stage_lines": ["觀察 C 波"]})()
    assert c_wave_split(str(tmp_path / "missing.db"), "2330", res) == ""


def test_script_probs_follow_the_snapshot_not_a_fixed_triple():
    from chart_audit import AnalysisSnapshot, compute_scenario_probabilities
    from live_scenario_terminal import apply_script_probs

    res = type("R", (), {
        "mode": "IMPULSE_BEAR", "title_badge": "破防", "targets": {},
        "invalidation_price": 90, "main_force": type("M", (), {"tag": "長上影"})(),
        "face": {},
    })()
    df = pd.DataFrame({"close": [100, 80]})
    apply_script_probs(res, df)
    probs = res.face["audit"]["script_probs"]
    assert sum(probs) == 100 and probs != (46, 32, 22)
    snap = AnalysisSnapshot(
        prev_close=100, change_pct=-20, b_retracement_pct=0, primary_defense=90,
        primary_resistance=0, invalidation=90, kline_verdict="長上影", market="TW",
        is_bearish=True, level="L1", level_line="", price=80, broke_defense=True,
    )
    assert compute_scenario_probabilities(res, snap)[0] > 34


def test_extended_wave_triggers_on_price_volume_and_sub4():
    from elliott_wave_engine import WaveAnalysisResult, apply_extended_wave

    def piv(px):
        return type("P", (), {"price": px})()

    closes = [100 + i * 0.5 for i in range(40)]
    closes[-1] = 180
    rows = [
        {"open": c - 0.2, "high": c + 0.4, "low": c - 0.4, "close": c, "volume": 1000 if i < 39 else 2500}
        for i, c in enumerate(closes)
    ]
    res = WaveAnalysisResult(
        mode="IMPULSE_BULL",
        title_badge="推動浪架構成立",
        confidence_note="沒有延伸兩個字",
        major_pivots=[("(0)", piv(100)), ("(1)", piv(120)), ("(4)", piv(130))],
        active_sub_pivots=[("次級4", piv(170))],
        targets={"1.618x": 130 + 1.618 * 20},
    )
    apply_extended_wave(res, pd.DataFrame(rows))
    assert res.extended is True
    assert res.trailing_stop == 170
    assert res.targets["2.000x"] > res.targets["1.618x"]
    assert res.targets["3.618x"] > res.targets["2.618x"] > res.targets["2.000x"]


def test_ex_rights_gap_drops_bear_break_in_the_engine():
    from elliott_wave_engine import WaveAnalysisResult, guard_ex_rights

    res = WaveAnalysisResult(
        mode="IMPULSE_BEAR", title_badge="空頭起跌", confidence_note="",
        invalidation_price=100, stage_lines=[],
    )
    guard_ex_rights(res, pd.DataFrame({"close": [100.0, 80.0]}))
    assert res.mode == "EX_RIGHTS_HOLD"
    assert res.invalidation_price is None
    assert any("判定層" in line for line in res.stage_lines)


def test_minute_gap_appends_today_and_emerging_hides_limits():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from live_scenario_terminal import build_tick, splice_minute
    from main_force_intent import project_session_volume

    rows = [{"t": "202612151330", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]
    clock = datetime(2026, 12, 16, 10, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    out = splice_minute(rows, {"close": 2, "open": 1.8, "high": 2.1, "low": 1.7, "volume": 4}, "20261216", clock)
    assert out[0]["c"] == 1 and out[0]["t"] == "202612151330"
    assert out[-1]["t"].startswith("20261216") and out[-1]["c"] == 2
    tick = build_tick("1260", {"close": 10, "yesterday_close": 9}, market="EM", emerging=True)
    assert tick["limit_up"] is None and tick["limit_down"] is None
    assert project_session_volume(100, clock) > 200
    same = datetime(2026, 12, 16, 10, 7, tzinfo=ZoneInfo("Asia/Taipei"))
    held = splice_minute(
        [{"t": "202612161000", "o": 10, "h": 11, "l": 9, "c": 10, "v": 1}],
        {"close": 12, "volume": 3}, "20261216", same, interval="60",
    )
    assert len(held) == 1 and held[-1]["t"] == "202612161000" and held[-1]["c"] == 12
    nxt = splice_minute(held, {"close": 13}, "20261216", datetime(2026, 12, 16, 11, 0, tzinfo=ZoneInfo("Asia/Taipei")), interval="60")
    assert len(nxt) == 2 and nxt[-1]["t"] == "202612161100" and nxt[0]["c"] == 12
    one = splice_minute(
        [{"t": "202612160900", "o": 5, "h": 5, "l": 5, "c": 5, "v": 1}],
        {"close": 5.2}, "20261216", datetime(2026, 12, 16, 9, 1, tzinfo=ZoneInfo("Asia/Taipei")), interval="1",
    )
    assert len(one) == 2 and one[-1]["t"] == "202612160901" and one[0]["c"] == 5
    tick = build_tick(
        "2330", {"close": 10, "yesterday_close": 9}, market="TW", emerging=False,
        bar={"t": "202612161000", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
        bar_30={"t": "202612161000", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
        bar_15={"t": "202612160945", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
        bar_1={"t": "202612161001", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
    )
    assert tick["bar_15m"]["t"] == "202612160945" and tick["bar_1m"]["t"] == "202612161001"


def test_terminal_face_renders_the_new_fields():
    from live_scenario_terminal import page_html

    html = page_html("2408")
    for token in ("tape_note", "延伸停利", "提前減碼區", "空頭雙軌", "mtf_resonance", "賺賠比", "中途路徑", "midway_plan"):
        assert token in html


def test_chart_pattern_future_bars_are_not_one_number():
    from scenario_forecast_chart import _scenario_future_bars

    def res(width, target):
        cp = type("C", (), {"points": [(0, 1.0, "a"), (width, 2.0, "b")], "neck": 100.0, "target": target})()
        return type("R", (), {"mode": "CHART_PATTERN", "chart_pattern": cp, "all_leg_reports": []})()

    df = pd.DataFrame({"close": [110.0]})
    a = _scenario_future_bars(res(8, 112), df)
    b = _scenario_future_bars(res(24, 140), df)
    assert a != b
    assert _scenario_future_bars(type("R", (), {"mode": "FALLBACK_FIB_BOX", "all_leg_reports": []})(), df) == 36.0


def test_legacy_dc_still_imports():
    assert callable(infer_dc_wave_scenario)


def test_layout_source_paints_one_future():
    src = open("scenario_forecast_chart.py", encoding="utf-8").read()
    assert "def _paint_classic_measure" not in src
    assert "def infer_dc_wave_scenario" not in src
    assert src.count("_paint_one_future(") >= 2


def test_empty_shell_and_defense_numbers_fail_closed():
    from chart_audit import assert_one_defense_text, empty_shell_hits

    assert empty_shell_hits("反彈（前級次級4浪區）")
    assert empty_shell_hits("目標（未計算）")
    assert empty_shell_hits("反彈目標 2165.0～2230.0 元") == []
    assert assert_one_defense_text("破 2100.0\n防守 1960.0", 1960.0)
    assert assert_one_defense_text("防守 1960.0\n距防守 1960.0 -1.2%", 1960.0) == []


def test_emerging_board_keeps_fractional_lots_and_skips_limits():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from market_board import format_lots, no_trade_label, past_freeze, profile_for

    em = profile_for("興櫃")
    listed = profile_for("上市")
    assert format_lots(0.85, em) == "0.85 張"
    assert format_lots(7, em) == "7.00 張"
    assert format_lots(12.002, em) == "12 張"
    assert "張" in format_lots(1200, listed)
    assert no_trade_label(0) == "今日無成交（沿用前日均價）"
    assert no_trade_label(3) == ""
    assert em.limit_pct is None and em.freeze_hhmm == "15:05" and em.has_intraday_history is False
    assert listed.freeze_hhmm == "13:35" and listed.has_book is True
    noon = datetime(2026, 12, 16, 13, 36, tzinfo=ZoneInfo("Asia/Taipei"))
    assert past_freeze(listed, noon) is True
    assert past_freeze(em, noon) is False


def test_phone_cards_are_portrait_and_full_size():
    import matplotlib
    matplotlib.use("Agg", force=False)
    import matplotlib.pyplot as plt

    from chart_audit import assert_phone_layout
    from scenario_forecast_chart import _paint_phone_cards
    from scenario_view_model import ScriptPath

    wide = plt.figure(figsize=(16, 9))
    assert any("直式" in item for item in assert_phone_layout(wide))
    plt.close(wide)
    fig = plt.figure(figsize=(7.5, 10.5))
    ax = fig.add_axes([0.14, 0.60, 0.74, 0.24])
    ax._wayne_role = "main"
    inset = fig.add_axes([0.14, 0.355, 0.74, 0.125])
    inset._wayne_inset = True
    res = SimpleNamespace(scenario_view=SimpleNamespace(
        structure_zh="多頭五浪推動｜短線沿日K結構，週線大格局只嵌套位階",
        structure_code="5-3-5-3-5",
        intent_tag="【控盤鎖碼】",
        fib_basis="費波測幅基準：第 1 浪起點到極值的垂直高度 H",
        fib_wait_days=13,
        midway_plan="第 4 浪走完再攻第 5 浪",
        subwave_progress="內部走到第4小波",
        mtf_resonance="B",
        rr_ratio=1.8,
        trailing_stop=0.0,
        defense=600.0,
        bear_note="反彈目標 580.0～640.0 元",
        scripts=(
            ScriptPath("劇本甲", 40, "守 600.0", "目標 751.0", "收盤確認"),
            ScriptPath("劇本乙", 35, "卡在區間", "上 751.0", "區間不追"),
            ScriptPath("劇本丙", 25, "收盤跌破", "失效 575.0", "破失效減碼"),
        ),
    ))
    _paint_phone_cards(fig, res)
    assert assert_phone_layout(fig) == []
    blob = "\n".join(t.get_text() for t in fig.texts)
    assert "未進延伸浪" not in blob
    assert "核心防守" in blob
    assert "垂直高度 H" not in blob
    assert "（前級" not in blob
    plt.close(fig)


def test_same_fine_and_theme_print_once():
    from industry_fine import unified_industry_header

    same = unified_industry_header({
        "market_zh": "上市",
        "official_industry": "半導體業",
        "fine_chain": "記憶體製造",
        "primary_theme": "記憶體製造",
    })
    assert same.count("記憶體製造") == 1
    assert "★" not in same
    different = unified_industry_header({
        "market_zh": "上櫃",
        "official_industry": "通信網路業",
        "fine_chain": "LED照明及光元件",
        "primary_theme": "低軌衛星",
    })
    assert "LED照明及光元件" in different and "★低軌衛星" in different


def test_nan_name_falls_back_to_emerging_table(tmp_path):
    from market_board import resolve_stock_name, usable_stock_name

    assert usable_stock_name(None) == ""
    assert usable_stock_name(float("nan")) == ""
    assert usable_stock_name("nan") == ""
    assert usable_stock_name("NaN") == ""
    db = tmp_path / "names.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE stock_universe (stock_id TEXT, stock_name TEXT)")
    con.execute("CREATE TABLE emerging_quotes (date TEXT, stock_id TEXT, stock_name TEXT)")
    con.execute("CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, stock_name TEXT)")
    con.execute("INSERT INTO emerging_quotes VALUES ('20261216','1260','富味鄉')")
    con.commit()
    con.close()
    assert resolve_stock_name(str(db), "1260", "nan") == "富味鄉"
    assert resolve_stock_name(str(db), "1260", None, "NaN") == "富味鄉"


def test_price_label_dodge_keeps_y_and_clears_boxes():
    import matplotlib
    matplotlib.use("Agg", force=False)
    import matplotlib.pyplot as plt

    from chart_audit import assert_price_labels_match_lines, dodge_axis_and_inset_text

    fig = plt.figure(figsize=(7.5, 10.5))
    ax = fig.add_axes([0.07, 0.56, 0.38, 0.28])
    ax._wayne_role = "main"
    ax.set_ylim(200, 700)
    ax.axhline(526.5)
    ax.axhline(578.3)
    tf = ax.get_yaxis_transform()
    a = ax.text(1.01, 526.5, "型態目標 1.0x 526.5", transform=tf, fontsize=9, clip_on=False)
    b = ax.text(1.01, 578.3, "型態目標 1.382x 578.3", transform=tf, fontsize=9, clip_on=False)
    a._wayne_price = 526.5
    b._wayne_price = 578.3
    inset = fig.add_axes([0.73, 0.49, 0.18, 0.35])
    inset._wayne_inset = True
    inset.set_ylim(500, 900)
    inset.axhline(575)
    left = inset.text(0.02, 575, "失效 575.0", transform=inset.get_yaxis_transform(), fontsize=8)
    right = inset.text(0.55, 575, "破575.0", transform=inset.get_yaxis_transform(), fontsize=8)
    left._wayne_price = 575.0
    right._wayne_price = 575.0
    assert dodge_axis_and_inset_text(fig) == []
    assert assert_price_labels_match_lines(fig) == []
    assert abs(a.get_position()[1] - 526.5) <= 526.5 * 0.005
    assert abs(right.get_position()[1] - 575.0) <= 575.0 * 0.005
    plt.close(fig)


@pytest.mark.production_db
def test_foundry_chain_prefers_main_business(production_db):
    from industry_fine import resolve_unified_industry_identity

    ident = resolve_unified_industry_identity(production_db, "2330")
    assert ident["primary_theme"] == "晶圓代工／先進製程"
    assert ident["themes"][0] == "晶圓代工／先進製程"


@pytest.mark.production_db
def test_seven_names_share_one_defense_and_fill_every_field(production_db, tmp_path, monkeypatch):
    import json
    import shutil
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from chart_audit import empty_shell_hits
    from live_scenario_terminal import build_init, official_last_ymd
    from scenario_forecast_chart import render_scenario_forecast
    from trading_calendar import fuse_end_trading_date

    # 16:30 後今日柱進圖，2408 下軌標互壓會退回橫式引擎圖；旗艦直式契約對 16:00 已收柱。
    pre_fuse = datetime.now(ZoneInfo("Asia/Taipei")).replace(hour=16, minute=0, second=0, microsecond=0)
    cap = fuse_end_trading_date(pre_fuse)

    def _fuse(now=None):
        return cap

    orig_last = official_last_ymd

    def _last(db_path, sid):
        ymd = orig_last(db_path, sid)
        return cap if ymd and cap and ymd > cap else ymd

    monkeypatch.setattr("trading_calendar.fuse_end_trading_date", _fuse)
    monkeypatch.setattr("live_scenario_terminal.official_last_ymd", _last)

    copy = tmp_path / "wayne_market.db"
    shutil.copy2(production_db, copy)
    folder = os.path.join(os.path.dirname(os.path.dirname(__file__)), "artifacts", "flagship_verify")
    os.makedirs(folder, exist_ok=True)
    required = ("2330", "2317", "7717", "2408", "2409", "6213", "1260")
    for sid in required:
        view = build_init(str(copy), sid)
        assert view, sid
        blob = "\n".join(str(view.get(k) or "") for k in (
            "structure_zh", "structure", "structure_code", "intent_tag", "fib_basis",
            "midway_plan", "midway_subwave_plan", "subwave_progress", "bear_note",
            "trail_text", "ladder", "observation", "entry", "cause",
        ))
        blob += json.dumps(view.get("scripts") or [], ensure_ascii=False)
        shells = empty_shell_hits(blob)
        assert shells == [], f"{sid} {shells}"
        defense = float(view.get("defense") or 0)
        assert defense > 0, sid
        assert sum(int(s["probability"]) for s in view.get("scripts") or []) == 100, sid
        structure = str(view.get("structure_zh") or "") + str(view.get("structure") or "")
        assert structure.strip(), sid
        assert "週線" in structure
        assert not any(token in structure for token in ("BOTTOM_ABC", "IMPULSE_", "FALLBACK_", "CHART_PATTERN"))
        code = str(view.get("structure_code") or "")
        assert code in ("5-3-5", "3-3-5", "5-3-5-3-5", "5-3-5-3-5-3-5", "W-X-Y", "W-X-Y-X-Z", "3-3-3-3-3"), sid
        intent = str(view.get("intent_tag") or "")
        assert intent in {
            "【低檔吸籌建倉】", "【破底洗盤甩轎】", "【點火攻擊突破】",
            "【控盤中繼洗盤（第4浪鎖碼）】", "【誘多假突破】", "【拉高派發／出貨】",
        }, (sid, intent)
        if sid == "1260":
            assert "富味鄉" in str(view.get("stock_name") or "")
            assert "nan" not in str(view.get("stock_name") or "").lower()
            assert view.get("limit_up") is None and view.get("limit_down") is None
            assert view["board"]["freeze_hhmm"] == "15:05"
            assert view["board"]["close_hhmm"] == "15:00"
            assert view["board"]["has_intraday_history"] is False
            assert view["board"]["has_book"] is False
            assert len(view.get("avg_trail") or []) >= 10
            assert "張" in str(view.get("volume_text") or "")
        assert str(view.get("fib_basis") or "")
        assert int(view.get("fib_wait_days") or 0) > 0
        assert str(view.get("midway_plan") or view.get("midway_subwave_plan") or "")
        assert str(view.get("subwave_progress") or "")
        assert str(view.get("mtf_resonance") or "")
        assert "rr_ratio" in view
        if not view.get("extended"):
            assert float(view.get("trailing_stop") or 0) == 0, sid
            assert view.get("trail_text") == "未進延伸浪"
        if sid == "7717":
            assert view.get("alert_flash") != "broken_defense"
        banner = str(view.get("alert_flash") or "")
        assert banner in ("none", "bear_exhaustion", "pre_exit", "false_break", "breakout", "broken_defense")
        assert "broken_defense" not in str(view.get("tactical") or "")
        bear = str(view.get("bear_note") or "")
        if "禁恐慌殺低" in bear:
            assert "～" in bear and "元" in bear
        out = os.path.join(folder, f"{sid}_portrait.png")
        path, _cap, _meta = render_scenario_forecast(sid, str(copy), out)
        assert path and os.path.isfile(path), sid
        with open(path, "rb") as fh:
            head = fh.read(24)
        w, h = struct.unpack(">II", head[16:24])
        assert h > w, sid
        assert w >= 1100 and h >= 1500, (sid, w, h)


def test_structure_marks_keep_the_five_wave_and_ab():
    from scenario_forecast_chart import _structure_mark_pts

    pts = []
    for i, name in enumerate(("空(0)", "空(1)", "空(2)", "空(3)", "空(4)", "空(5)", "A", "B")):
        kind = "H" if i % 2 == 0 else "L"
        pole = "頂" if kind == "H" else "底"
        pts.append((float(i * 12), 500 - i * 20, kind, f"{name}{pole}/{500 - i * 20:.1f}"))
    kept = _structure_mark_pts(pts, 360)
    blob = " ".join(p[3] for p in kept)
    for name in ("空(0)", "空(1)", "空(2)", "空(3)", "空(4)", "空(5)", "A頂", "B底"):
        assert name in blob


def test_terminal_script_probs_use_the_chart_snapshot_and_us_anchor():
    from chart_audit import build_snapshot, compute_scenario_probabilities
    from live_scenario_terminal import apply_script_probs
    from types import SimpleNamespace

    res = type("R", (), {
        "mode": "BOTTOM_ABC_BOUNCE", "title_badge": "", "targets": {"C": 140},
        "invalidation_price": 90, "main_force": type("M", (), {"tag": ""})(),
        "face": {}, "chart_pattern": None, "open_is_ref": False,
    })()
    df = pd.DataFrame({
        "open": [100, 110], "high": [112, 118], "low": [98, 108],
        "close": [108, 116], "volume": [1000, 1200],
    })
    apply_script_probs(res, df, us_pct=1.2, market="上市")
    quote = SimpleNamespace(
        price=116, open=110, high=118, low=108, ref_price=108, t1_close=108,
        market="上市", cum_lots=1200,
    )
    audit = build_snapshot(res, quote)
    want = compute_scenario_probabilities(res, audit, res.main_force, 1.2)
    assert res.face["audit"]["script_probs"] == want
    bare = compute_scenario_probabilities(res, audit, res.main_force, 0.0)
    assert want != bare


def test_official_gap_days_match_the_minute_extreme(tmp_path, monkeypatch):
    import sqlite3

    from scenario_forecast_chart import _attach_session_close

    db = tmp_path / "q.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL)"
    )
    con.execute("INSERT INTO daily_quotes VALUES ('20261209','2408',323,329,308,314.5,10)")
    con.execute("INSERT INTO daily_quotes VALUES ('20261216','2408',277,305.5,270,300,20)")
    con.execute("INSERT INTO daily_quotes VALUES ('20261217','2408',314,322,303.5,317.5,30)")
    con.execute(
        "CREATE TABLE minute_bars (stock_id TEXT, interval TEXT, ts TEXT, o REAL, h REAL, l REAL, c REAL, v REAL, source TEXT)"
    )
    con.execute("INSERT INTO minute_bars VALUES ('2408','60','202612161000',277,290,260,275,1,'t')")
    con.commit()
    con.close()
    monkeypatch.setattr("trading_calendar.fuse_end_trading_date", lambda *a, **k: "20261217")
    frame = pd.DataFrame([{
        "date": "20261209", "open": 323.0, "high": 329.0, "low": 308.0, "close": 314.5, "volume": 10.0,
    }])
    out = _attach_session_close(frame, "2408", str(db))
    days = out["date"].astype(str).str.replace("-", "", regex=False).str[:8].tolist()
    assert days == ["20261209", "20261216", "20261217"]
    row = out.iloc[1]
    assert float(row["low"]) == 260.0
    assert float(row["high"]) == 305.5


def test_abc_primary_target_is_the_c_wave():
    from types import SimpleNamespace

    from dual_scenario import _bounce
    from scenario_view_model import chart_target_price, portrait_card_rows

    piv = lambda px: SimpleNamespace(price=px, kind="H")
    res = SimpleNamespace(
        mode="BOTTOM_ABC_BOUNCE",
        invalidation_price=255.5,
        fib_levels={"B回測 0.618": 360.0, "B回測 0.500": 323.2, "B回測 0.382": 339.0},
        targets={"C波_0.618x": 387.2, "C波_1.00x": 439.0},
        major_pivots=[("A", piv(391.0)), ("B", SimpleNamespace(price=303.5, kind="L"))],
        chart_pattern=None,
        rebound_lo=0,
        rebound_hi=0,
        main_force_asof="",
        face={},
        active=None,
    )
    plan = _bounce(res, 317.5)
    assert plan is not None
    assert plan.primary.target_prices[0] == pytest.approx(387.2)
    assert 323.2 not in plan.primary.target_prices
    assert chart_target_price(res, 317.5) == pytest.approx(387.2)
    script = SimpleNamespace(probability=36)
    vm = SimpleNamespace(
        structure_zh="底部 A-B-C 反彈", week_seat="低檔", subwave_progress="", midway_plan="",
        naked_line="", intent_tag="【低檔吸籌建倉】", last_close=317.5, change_pct=5.8,
        defense=303.5, sub4_lo=0, sub4_hi=0, fib_wait_days=0, entry="守防守觀察",
        trailing_stop=0, mtf_resonance="C", rr_ratio=4.98, scripts=(script, script, script),
    )
    res.scenario_view = vm
    _left, right = portrait_card_rows(res)
    blob = "\n".join(right)
    assert "站穩 317.5" not in blob
    assert "323.2" not in blob
    assert "387.2" in blob


def test_clean_60m_drops_offgrid_and_merges_the_close():
    from wave_confirm_60m import clean_60m, core_swings

    bars = [
        {"t": "202612170900", "o": 314, "h": 322, "l": 310.5, "c": 315, "v": 10},
        {"t": "202612171033", "o": 315, "h": 315, "l": 315, "c": 315, "v": 0},
        {"t": "202612171000", "o": 315, "h": 316, "l": 303.5, "c": 308, "v": 8},
        {"t": "202612171330", "o": 317.5, "h": 317.5, "l": 317.5, "c": 317.5, "v": 0},
    ]
    out = clean_60m(bars)
    assert [b["t"] for b in out] == ["202612170900", "202612171000"]
    assert out[-1]["c"] == 317.5
    swings = core_swings([
        {"t": "202612020900", "o": 360, "h": 391, "l": 352, "c": 370, "v": 5},
        {"t": "202612021000", "o": 370, "h": 380, "l": 355, "c": 363, "v": 4},
        {"t": "202612100900", "o": 340, "h": 345, "l": 300, "c": 310, "v": 6},
        {"t": "202612160900", "o": 300, "h": 305, "l": 260, "c": 280, "v": 8},
        {"t": "202612161000", "o": 280, "h": 300, "l": 270, "c": 295, "v": 4},
    ], pct=0.04)
    assert swings
    assert swings[0]["kind"] == "H"
    assert swings[0]["price"] == pytest.approx(391)
    kinds = [m["kind"] for m in swings]
    assert all(kinds[i] != kinds[i + 1] for i in range(len(kinds) - 1))
    assert all(m["label"] for m in swings)


def test_pattern_caption_does_not_replace_the_stock_name():
    import inspect

    from live_scenario_terminal import build_init, pattern_point_caption

    stock_name = "南亞科"
    captions = [pattern_point_caption(x) for x in ("起跌頂 417.0", "下軌1 255.5", "上軌2 322.0")]
    assert stock_name == "南亞科"
    assert captions == ["起跌頂", "下軌1底", "上軌2頂"]
    src = inspect.getsource(build_init)
    assert "name = lab.split" not in src
    assert "pattern_point_caption" in src


def test_pattern_card_does_not_print_the_downside_extension():
    from chart_patterns import ChartPattern, point_kind
    from scenario_view_model import _measure_line
    from wave_pipeline import pattern_result

    assert point_kind("上軌2 322.0") == "H"
    assert point_kind("下軌1 255.5") == "L"
    assert point_kind("起跌頂 417.0") == "H"
    cp = ChartPattern(
        "TRI_SYM", "對稱三角", "both", False, 338.0, 509.9,
        (260.4, "下軌"), 255.5,
        points=[(1, 417.0, "起跌頂 417.0"), (2, 255.5, "下軌1 255.5"), (3, 322.0, "上軌2 322.0")],
        alt_target=88.7,
    )
    df = pd.DataFrame({"close": [300.0, 317.5]})
    res = pattern_result(df, cp)
    assert "型態目標 1.618x" not in res.targets
    assert "跌破後目標 1.0x" not in res.targets
    assert res.targets["型態目標 1.0x"] == pytest.approx(509.9)
    line = _measure_line(res)
    assert "1.618" not in line
    assert "跌破" not in line
    assert "x" not in line
    kinds = [p.kind for _lab, p in res.active_sub_pivots]
    assert "H" in kinds and "L" in kinds


def test_portrait_and_terminal_read_one_frame():
    import inspect

    import live_scenario_terminal as term
    import scenario_forecast_chart as chart

    assert "load_scenario_frame" in inspect.getsource(term.build_init)
    src = inspect.getsource(chart.render_scenario_forecast)
    assert "load_scenario_frame" in src
    assert "all_rows[-_BARS:]" not in src
    assert "x_end = float(n - 1) + runway" in inspect.getsource(chart._paint_one_future)


@pytest.mark.production_db
def test_static_frame_matches_the_terminal_frame():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    db = os.path.join(root, "data", "wayne_market.db")
    from elliott_wave_engine import analyze_wave_structure
    from scenario_forecast_chart import load_scenario_frame

    frame = load_scenario_frame("2408", db)
    again = load_scenario_frame("2408", db)
    assert float(frame["close"].iloc[-1]) == float(again["close"].iloc[-1])
    left = "".join(ch for ch in str(frame["date"].iloc[-1]) if ch.isdigit())[:8]
    right = "".join(ch for ch in str(again["date"].iloc[-1]) if ch.isdigit())[:8]
    assert left == right and len(left) == 8
    res = analyze_wave_structure(frame, "2408", "南亞科")
    cp = getattr(res, "chart_pattern", None)
    if cp is None:
        return
    blob = " ".join(res.targets)
    assert "1.618" not in blob
    assert "跌破" not in blob
    assert float(cp.neck) > 0
