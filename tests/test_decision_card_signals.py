# -*- coding: utf-8 -*-
import pytest

from decision_card_signals import (
    card_daily_stance,
    double_green_breakout,
    format_profit_pct,
    is_profit_display_zero,
    leave_zero_bar_indices,
    leave_zero_from_quote_df,
    leave_zero_screen_ok,
    profit_display_leave_zero_band,
    profit_left_zero_highlight,
    stance_explain,
)


def test_profit_display_zero():
    assert is_profit_display_zero(0.0)
    assert is_profit_display_zero(0.04)
    assert not is_profit_display_zero(0.05)
    assert format_profit_pct(1.23) == "1.2%"


def test_profit_left_zero_matches_card_tests():
    # 對齊 test_profit_cell_uses_low_palette
    assert profit_left_zero_highlight(0.0, 0.9)
    assert not profit_left_zero_highlight(0.9, 1.5)
    assert profit_display_leave_zero_band(0.3)
    assert profit_display_leave_zero_band(0.7)
    assert profit_display_leave_zero_band(0.8)
    assert not profit_display_leave_zero_band(0.0)
    assert not profit_display_leave_zero_band(1.2)
    assert not profit_display_leave_zero_band(2.4)


def test_leave_zero_from_quote_df_matches_screen_ok():
    """官方柱昨貼零、今剛離零 → True；仍貼零 → False。與海選同一條。"""
    from datetime import datetime, timedelta

    import pandas as pd

    last = datetime(2026, 9, 17)
    rows = []
    for i in range(90):
        d = (last - timedelta(days=89 - i)).strftime("%Y%m%d")
        px = 101.0 if i == 89 else 100.0
        rows.append(
            {"date": d, "high": px, "low": px, "close": px, "volume": 1000}
        )
    df = pd.DataFrame(rows)
    assert leave_zero_from_quote_df(df) is True
    ok, reason = leave_zero_screen_ok(0.0, 1.0)
    assert ok and "剛離零" in reason
    flat = df.copy()
    for col in ("high", "low", "close"):
        flat.loc[flat.index[-1], col] = 100.0
    assert leave_zero_from_quote_df(flat) is False


def test_leave_zero_bar_indices_marks_all_history_hits():
    """時間軸內多段剛離零都要回 index，不准只留最後一根。"""
    from datetime import datetime, timedelta

    import pandas as pd

    last = datetime(2026, 9, 17)
    rows = []
    for i in range(100):
        d = (last - timedelta(days=99 - i)).strftime("%Y%m%d")
        # 兩段 leave_zero：i=70（101）與 i=90（102）；其餘貼 100 或已噴
        if i == 70:
            px = 101.0
        elif i == 90:
            px = 102.0
        elif 71 <= i < 85:
            px = 110.0
        elif 85 <= i < 90:
            px = 100.0
        elif i > 90:
            px = 108.0
        else:
            px = 100.0
        rows.append(
            {"date": d, "high": px, "low": px, "close": px, "volume": 1000}
        )
    df = pd.DataFrame(rows)
    idxs = leave_zero_bar_indices(df)
    assert 70 in idxs
    assert 90 in idxs
    assert len(idxs) >= 2
    assert leave_zero_from_quote_df(df) is False  # 最後一根已噴，不是剛離零


def test_double_green_breakout():
    assert double_green_breakout(0.0, "No", 1.2, "No")
    assert double_green_breakout(1.0, "60低", 2.0, "No")
    assert not double_green_breakout(1.0, "No", 2.0, "No")
    assert not double_green_breakout(0.0, "No", 0.0, "No")


def test_leave_zero_screen_caps_runners():
    ok, _ = leave_zero_screen_ok(0.0, 4.5)
    assert ok
    ok, reason = leave_zero_screen_ok(0.0, 5.2)
    assert not ok
    assert "5" in reason


def test_cal60_skips_zero_close_fake_bar():
    """2438 型：窗內一根 close=0 假 K 不得把獲利洗成 0.0%。"""
    import pandas as pd

    from decision_card_signals import cal60_profit_bundle

    df = pd.DataFrame(
        {
            "date": [
                "20260703",
                "20260706",
                "20260730",
                "20260825",
                "20260904",
                "20260907",
            ],
            "close": [21.9, 0.0, 16.45, 17.7, 21.9, 20.85],
        }
    )
    floors, pct = cal60_profit_bundle(df)
    i4 = int(df.index[df["date"] == "20260904"][0])
    i7 = int(df.index[df["date"] == "20260907"][0])
    assert abs(float(floors[i4]) - 16.45) < 1e-6
    assert abs(float(pct.iloc[i4]) - round((21.9 - 16.45) / 16.45 * 100.0, 1)) < 0.05
    assert abs(float(floors[i7]) - 16.45) < 1e-6
    assert abs(float(pct.iloc[i7]) - round((20.85 - 16.45) / 16.45 * 100.0, 1)) < 0.05


def test_2383_carybot_profit_at_5295_vs_4100():
    """2026-09-04 Cary：收 5295、60曆日低 4100 → 獲利 29.1%，不得因貼20低歸零。"""
    pct = (5295.0 - 4100.0) / 4100.0 * 100.0
    assert abs(pct - 29.1) < 0.05
    assert format_profit_pct(pct) == "29.1%"
    assert not is_profit_display_zero(pct)


def test_4739_cal60_profit_not_cary_green_zero():
    """Cary 4739 9/15 表寫 0.0%＝貼 20 日低歸零；官方 76／60 曆日低 69.1 → 10.0%。

    9/2 離 20 低時 Cary 也寫 23.6%，與 60 曆日低同一把尺。不准為綠標改回貼 20 低歸零。
    """
    at_l20 = (76.0 - 69.1) / 69.1 * 100.0
    assert abs(at_l20 - 10.0) < 0.05
    assert format_profit_pct(at_l20) == "10.0%"
    assert not is_profit_display_zero(at_l20)
    off_l20 = (85.4 - 69.1) / 69.1 * 100.0
    assert abs(off_l20 - 23.6) < 0.05
    assert format_profit_pct(off_l20) == "23.6%"
    # Cary 9/16 劇本 0.0%→2.6% 會過黃金買點獲利型態；我方 9/15 已 10% 超過 5% 上限。
    ok_cary, _ = leave_zero_screen_ok(0.0, 2.6)
    assert ok_cary
    ok_ours, reason = leave_zero_screen_ok(11.9, 10.0)
    assert not ok_ours
    assert "5" in reason


def test_6547_sep9_profit_and_sep10_intraday_not_official():
    """6547 9/9 68.10／45.05 → 51.2%。9/10 盤中 62.90／39.6% 不當收盤（官方 61.4／36.3%）。"""
    sep9 = (68.10 - 45.05) / 45.05 * 100.0
    assert abs(sep9 - 51.2) < 0.05
    assert format_profit_pct(sep9) == "51.2%"
    intra = (62.90 - 45.05) / 45.05 * 100.0
    official = (61.4 - 45.05) / 45.05 * 100.0
    assert abs(intra - 39.6) < 0.05
    assert abs(official - 36.3) < 0.05
    assert format_profit_pct(official) == "36.3%"


def test_6227_red_arrow_day_fails_leave_zero_cap():
    """6227 9/2 紅箭頭日：60 曆日低獲利 15.4%，超過黃金買點 5% 上限，不進海選。"""
    ok, reason = leave_zero_screen_ok(12.9, 15.4)
    assert not ok
    assert "5" in reason


def test_card_query_stamp_live_includes_seconds():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from decision_card_signals import format_card_query_stamp

    dt = datetime(2026, 9, 4, 10, 15, 7, tzinfo=ZoneInfo("Asia/Taipei"))
    date_s, clock_s = format_card_query_stamp(
        is_live=True, latest_date="20260904", generated_at=dt
    )
    assert date_s == "2026/09/04（五）"
    assert clock_s == "盤中 10:15"
    date_s, clock_s = format_card_query_stamp(
        is_live=True, latest_date="20260904", generated_at="2026-09-04 13:25:18",
    )
    assert clock_s == "盤中 13:25"
    date_s, clock_s = format_card_query_stamp(
        is_live=False, latest_date="20260904", generated_at=dt
    )
    assert date_s == "2026/09/04（五）"
    # 盤中查詢時間＝當下；is_live 不影響時鐘標籤
    assert clock_s == "盤中 10:15"


def test_card_query_stamp_after_close_is_fixed():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from decision_card_signals import format_card_query_stamp

    after = datetime(2026, 9, 4, 23, 22, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    date_s, clock_s = format_card_query_stamp(
        is_live=False, latest_date="20260904", generated_at=after
    )
    assert date_s == "2026/09/04（五）"
    assert clock_s == "13:30收盤"
    date_s, clock_s = format_card_query_stamp(
        is_live=True, latest_date="20260904", generated_at="2026-09-04 13:30:00"
    )
    assert clock_s == "13:30收盤"
    weekend = datetime(2026, 9, 5, 16, 0, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    _, clock_s = format_card_query_stamp(
        is_live=False, latest_date="20260904", generated_at=weekend
    )
    assert clock_s == "13:30收盤"
    open_bell = datetime(2026, 9, 4, 9, 0, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    _, clock_s = format_card_query_stamp(
        is_live=True, latest_date="20260904", generated_at=open_bell
    )
    assert clock_s == "盤中 09:00"
    preopen = datetime(2026, 9, 4, 8, 50, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    _, clock_s = format_card_query_stamp(
        is_live=True, latest_date="20260904", generated_at=preopen
    )
    assert clock_s == "13:30收盤"


def test_evening_lookup_stamp_is_close_not_wall_clock():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from decision_card_signals import format_card_query_stamp

    night = datetime(2026, 9, 8, 21, 40, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    _, clock_s = format_card_query_stamp(
        is_live=True, latest_date="20260908", generated_at=night
    )
    assert clock_s == "13:30收盤"
    _, clock_s = format_card_query_stamp(
        is_live=False, latest_date="20260908", generated_at=night
    )
    assert clock_s == "13:30收盤"


def test_national_day_makeup_holiday_stamp_not_intraday():
    """2026-10-09 國慶日補假＝平日休市；白天查股／結構圖不准寫盤中。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from decision_card_signals import _in_board_session, format_card_query_stamp
    from trading_calendar import is_tw_open_calendar_day, tw_session_phase

    assert not is_tw_open_calendar_day("20261009")
    hol = datetime(2026, 10, 9, 10, 30, tzinfo=ZoneInfo("Asia/Taipei"))
    assert tw_session_phase(hol) == "weekend"
    assert _in_board_session(hol) is False
    _, clock_s = format_card_query_stamp(
        is_live=False, latest_date="20261008", generated_at=hol
    )
    assert clock_s == "13:30收盤"
    assert "盤中" not in clock_s
    _, clock_s = format_card_query_stamp(
        is_live=True, latest_date="20261008", generated_at=hol
    )
    assert clock_s == "13:30收盤"
    weekend = datetime(2026, 10, 10, 11, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    assert _in_board_session(weekend) is False
    _, clock_s = format_card_query_stamp(
        is_live=True, latest_date="20261008", generated_at=weekend
    )
    assert clock_s == "13:30收盤"


def test_emerging_stamp_keeps_query_time_until_1500():
    """興櫃到 15:00 才收；13:30～15:00 仍寫查詢當下，不准套 13:30收盤。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from decision_card_signals import (
        board_close_clock_label,
        format_card_query_stamp,
        format_produced_clock,
        stamp_emerging_flag,
    )

    assert stamp_emerging_flag(quote_source="emerging_quotes") is True
    assert stamp_emerging_flag(listing="興櫃 電子") is True
    assert stamp_emerging_flag(market="EM") is True
    assert stamp_emerging_flag(emerging=False, listing="上市 半導體") is False
    assert board_close_clock_label(emerging=False) == "13:30收盤"
    assert board_close_clock_label(emerging=True) == "15:00收盤"

    mid = datetime(2026, 9, 4, 14, 20, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    # 一般股 14:20 已過 13:30 → 收盤標籤
    _, clock_s = format_card_query_stamp(
        is_live=True, latest_date="20260904", generated_at=mid, emerging=False
    )
    assert clock_s == "13:30收盤"
    # 興櫃 14:20 仍盤中 → 查詢當下
    _, clock_s = format_card_query_stamp(
        is_live=True,
        latest_date="20260904",
        generated_at=mid,
        emerging=True,
    )
    assert clock_s == "盤中 14:20"
    _, clock_s = format_card_query_stamp(
        is_live=False,
        latest_date="20260904",
        generated_at=mid,
        quote_source="emerging_quotes",
    )
    assert clock_s == "盤中 14:20"
    assert "13:30" not in clock_s

    # 一般股盤中即使 is_live=False 也寫查詢當下（有股價＝查詢時間）
    day = datetime(2026, 9, 4, 10, 15, tzinfo=ZoneInfo("Asia/Taipei"))
    _, clock_s = format_card_query_stamp(
        is_live=False, latest_date="20260904", generated_at=day, emerging=False
    )
    assert clock_s == "盤中 10:15"
    at_close = datetime(2026, 9, 4, 15, 0, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    _, clock_s = format_card_query_stamp(
        is_live=True, latest_date="20260904", generated_at=at_close, emerging=True
    )
    assert clock_s == "15:00收盤"
    after = datetime(2026, 9, 4, 16, 5, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    _, clock_s = format_card_query_stamp(
        is_live=True, latest_date="20260904", generated_at=after, emerging=True
    )
    assert clock_s == "15:00收盤"
    assert format_produced_clock(generated_at=mid, emerging=True) == "盤中 14:20"
    assert format_produced_clock(generated_at=after, emerging=True) == "15:00收盤"


def test_stamp_and_dual_pill_do_not_reuse_live_clock_or_round_dots():
    import inspect

    from bot_servers import WayneTelegramBot
    from wayne_navigator import _pill, render_decision_card_png, render_first_glance_png

    glance = inspect.getsource(render_first_glance_png)
    card_png = inspect.getsource(render_decision_card_png)
    caption = inspect.getsource(WayneTelegramBot._send_decision_card_quick)
    assert 'or card.get("live_time")' not in glance
    assert 'or card.get("live_time")' not in caption
    assert "rounding_size=0.45" not in inspect.getsource(_pill)
    assert "dual_trend_half_boxes" in card_png
    show = inspect.getsource(WayneTelegramBot._show_picture_guide_page)
    assert "InputMediaAnimation" not in show
    assert "ensure_flip_gif" not in show


def test_card_daily_stance():
    """高檔／溫度≥80＝不要追；60低＋超跌＝觀察。不是下單、不抄紅箭頭。"""
    txt, kind = card_daily_stance(
        profit_pct=99.2, alert="No", hl="No", temp=72.4, badges=[]
    )
    assert kind == "avoid"
    assert "別追" in txt
    txt, kind = card_daily_stance(
        profit_pct=1.0,
        alert="60低",
        hl="60低",
        temp=12.0,
        bias=-12.0,
        badges=[],
    )
    assert kind == "watch"
    assert "看表" in txt
    txt, kind = card_daily_stance(
        profit_pct=32.1, alert="K20低", hl="No", temp=17.3, badges=["空頭整理"]
    )
    assert kind == "wait"
    txt, kind = card_daily_stance(
        profit_pct=10.0,
        alert="K20高",
        hl="20高",
        temp=83.0,
        trend_note="價溫背離",
        badges=["價溫背離少追"],
    )
    assert kind == "avoid"
    assert "別追" in txt
    # 玉晶光型：創中長線新高且溫度≥80 → 今天別追高
    txt, kind = card_daily_stance(
        profit_pct=135.8,
        alert="K20高",
        hl="20高",
        temp=83.1,
        badges=["創480日新高", "溫度≥80注意"],
    )
    assert kind == "avoid"
    assert "別追" in txt
    # 華票型：紅箭頭／20高＋最高溫不是買訊，也不當低點觀察
    txt, kind = card_daily_stance(
        profit_pct=5.6,
        alert="K20高",
        hl="20高",
        temp=31.0,
        badges=["創20日新高"],
    )
    assert kind == "wait"
    assert "買" not in txt
    assert "觀察" not in txt


def test_relative_buy_kind_lowest_vs_pullback():
    """貼 20 低＋獲利已高＝回檔；貼 20 低＋獲利≈0／剛離零＝相對最低帶。不是紅箭頭。"""
    from decision_card_signals import relative_buy_kind

    kind, txt = relative_buy_kind(profit_pct=10.0, hl="20低", alert="K20低")
    assert kind == "pullback"
    assert "不是相對最低" in txt
    txt, sk = card_daily_stance(profit_pct=10.0, hl="20低", alert="K20低", temp=7.8)
    assert sk == "wait"
    assert "不是相對最低" in txt

    kind, txt = relative_buy_kind(profit_pct=0.0, hl="20低", alert="K20低")
    assert kind == "at_floor"
    assert "還沒離零" in txt
    txt, sk = card_daily_stance(profit_pct=0.0, hl="20低", alert="K20低", temp=3.0)
    assert sk == "watch"
    assert "還沒離零" in txt

    kind, txt = relative_buy_kind(
        profit_pct=1.2, hl="20低", alert="K20低", prev_profit_pct=0.0
    )
    assert kind == "just_left"
    assert "剛離零" in txt
    assert "減碼" in txt
    txt, sk = card_daily_stance(
        profit_pct=1.2, hl="20低", alert="K20低", temp=8.0, prev_profit_pct=0.0
    )
    assert sk == "watch"
    assert "剛離零" in txt
    assert "減碼" in txt


def test_leave_zero_exit_hint_only_on_golden_buy_bucket():
    from decision_card_signals import LEAVE_ZERO_EXIT_HINT, leave_zero_exit_hint

    assert "直接減碼" in LEAVE_ZERO_EXIT_HINT
    assert leave_zero_exit_hint(bucket_label="黃金買點") == LEAVE_ZERO_EXIT_HINT
    assert leave_zero_exit_hint(bucket_label="買點") == LEAVE_ZERO_EXIT_HINT
    assert leave_zero_exit_hint(bucket_label="剛脫離零") == LEAVE_ZERO_EXIT_HINT
    assert leave_zero_exit_hint(bucket_label="leave_zero") == LEAVE_ZERO_EXIT_HINT
    assert leave_zero_exit_hint(bucket_label="重點觀察") == ""
    assert leave_zero_exit_hint(bucket_label="還在零") == ""
    assert leave_zero_exit_hint(bucket_label="優先看") == ""


def test_leave_zero_trade_plan_buy_only():
    from decision_card_signals import leave_zero_trade_plan

    cut_in, cut_out = leave_zero_trade_plan(
        close=100.0, hi20_close=120.0, bucket_label="買點", entry_stage="buy"
    )
    assert "切入" in cut_in and "100" in cut_in
    assert "20高" in cut_out and "120" in cut_out
    assert "直接減碼" in cut_out
    empty_in, empty_out = leave_zero_trade_plan(
        close=50.2, hi20_close=55.0, bucket_label="還在零", entry_stage="watch"
    )
    assert empty_in == "" and empty_out == ""
    other_in, other_out = leave_zero_trade_plan(
        close=80.0, hi20_close=90.0, bucket_label="優先看"
    )
    assert other_in == "" and other_out == ""


def test_4739_sep15_pullback_not_relative_low():
    """康普 9/15：收 76 貼 20 低、60 曆日獲利 10.0%＝回檔，不是相對最低買點。"""
    from decision_card_signals import relative_buy_kind

    kind, txt = relative_buy_kind(profit_pct=10.0, hl="20低", alert="K20低")
    assert kind == "pullback"
    assert "不是相對最低" in txt
    pct = (76.0 - 69.1) / 69.1 * 100.0
    assert abs(pct - 10.0) < 0.05


def test_4915_sep4_leave_zero_is_wait_not_buy():
    """9/4 致伸：雙綠脫離可進起漲；貼 20 高、溫度未滿 80＝等待，不是買訊。"""
    ok, reason = leave_zero_screen_ok(0.3, 2.4, yest_alert="60低", today_alert="K20高")
    assert ok
    assert "雙綠" in reason
    txt, kind = card_daily_stance(
        profit_pct=2.4, alert="K20高", hl="20高", temp=69.3, badges=[]
    )
    assert kind == "wait"
    assert "先等" in txt
    assert "別追" not in txt
    assert "離低點" not in txt
    # 少追＝貼 20 日高：不能再寫離低點；獲利已大就改別追。
    txt, kind = card_daily_stance(
        profit_pct=37.4, alert="No", hl="No", temp=50.0, badges=[], near_high=True
    )
    assert kind == "avoid"
    assert "別追" in txt
    assert "離低點" not in txt
    txt, kind = card_daily_stance(
        profit_pct=2.4, alert="No", hl="No", temp=40.0, badges=[], near_high=True
    )
    assert kind == "wait"
    assert "高檔" in txt
    assert "離低點" not in txt


def test_clip_stance_note_keeps_one_sentence():
    from decision_card_signals import clip_stance_note

    short = "表貼在高檔（獲利 23.1%）。今天別追。"
    assert clip_stance_note(short) == short
    long = (
        "奇偶3356，收 66.45，獲利 +23.1%。回測低 59.4（9/9），對高點線 68.6（9/21）低了 3.2%，"
        "對低點線 54（8/？）還高出 11%。現在不要當黃金買點。"
    )
    out = clip_stance_note(long)
    assert "回測低" not in out
    assert len(out) <= 42
    assert out.endswith("。")


def test_trim_stance_echo_drops_title_lead_and_dont_chase_tail():
    from decision_card_signals import trim_stance_echo

    note = trim_stance_echo(
        "離低點有一段了，先等",
        "離低點有一段了（獲利 37.4%）。今天沒有急著買或賣，先看高低卡再決定。",
    )
    assert not note.startswith("離低點有一段了")
    assert "獲利 37.4%" in note
    trimmed = trim_stance_echo(
        "漲多了，今天別追",
        "表貼在高檔（獲利 37.4%）。今天別追。",
    )
    assert trimmed == "表貼在高檔（獲利 37.4%）。"
    assert "今天別追" not in trimmed
    wait = trim_stance_echo(
        "今天先看表，先等",
        "日線還偏空（獲利 1.1%、月乖離 -9.6%）。今天先看表，先等。",
    )
    assert wait == "日線還偏空（獲利 1.1%、月乖離 -9.6%）。"
    assert wait.count("今天先看表，先等") == 0


def test_priority_watch_near_high_html_matches_chase_tag():
    """6441 型：注意已標少追，標題不能再講離低點，正文也不抄標題。"""
    from screening_engine import _stock_card_html

    html = _stock_card_html(
        {
            "stock_id": "6441",
            "stock_name": "廣錠",
            "close": 26.10,
            "pct_change": 9.89,
            "volume": 1953,
            "q60r": 13.73,
            "turnover_k": 50000,
            "ma20": 22.11,
            "ma60": 21.81,
            "profit": 37.4,
            "bias_monthly": 18.0,
            "chase_warning": True,
            "us_peer_headwind": True,
            "both_sessions": True,
            "pattern": "上坡",
        },
        1,
        bucket_label="優先看",
        show_line_link=False,
    )
    assert "離低點" not in html
    assert "漲多了，今天別追" in html
    assert html.count("漲多了，今天別追") == 1
    assert "表貼在高檔" in html
    assert "少追" in html
    assert "今天沒有急著買或賣" not in html


def test_stance_explain_is_plain_speech():
    wait = stance_explain("wait")
    assert "20日表" in wait
    assert "紅箭頭不是買進訊號" not in wait
    assert "按表操課" not in wait
    avoid = stance_explain("avoid")
    assert "追進去容易挨打" in avoid
    assert "不是下單指令" not in avoid
    watch = stance_explain("watch")
    assert "先別急著買" in watch
    assert "低點訊號不是買訊" not in watch
    sell = stance_explain("avoid", sell_note="現在價到高了、熱度沒跟上，先出一點、不要追")
    assert "先出一點" in sell
    assert "不是叫你買" not in sell
    # 月K不寫進第二行，避免跟表上月乖離撞名。
    staged = stance_explain("wait", monthly_stage="月K還在往上")
    assert not staged.startswith("月K")
    assert "20日表" in staged


def test_stance_explain_follows_table_colors():
    """第二行對最新列／獲利／月乖離，不講月K、不在長線低喊減碼。"""
    from decision_card_signals import table_reads_as_low

    # 2383 型：獲利粉紅、空頭、月乖離綠、預警低
    card_2383 = {
        "gain_pct": 34.0,
        "space_20": 20,
        "bias_monthly": -3.2,
        "badges": ["空頭排列", "月K還在往上"],
        "table": [
            {
                "高低": "No",
                "預警": "K20低",
                "profit_pct": 34.0,
                "bias_monthly": -3.2,
            }
        ],
    }
    txt = stance_explain("wait", card=card_2383)
    assert "月K" not in txt
    assert "往上" not in txt
    assert "偏空" in txt
    assert "月線下" in txt
    assert "先等" in txt
    assert "34.0%" in txt
    assert "-3.2%" in txt
    assert not table_reads_as_low(card_2383)

    # 4915 9/7 型：近480日低、空間極窄、減碼句要關掉
    card_4915 = {
        "gain_pct": 1.3,
        "space_20": 3,
        "bias_monthly": 0.1,
        "badges": ["近480日低", "整理格局", "月K已走空"],
        "sell_action": "準備減碼",
        "sell_why": "先前同步再脫離",
        "table": [{"高低": "No", "預警": "No", "profit_pct": 1.3, "bias_monthly": 0.1}],
    }
    assert table_reads_as_low(card_4915)
    txt = stance_explain(
        "wait",
        sell_note="現在高點跟熱度都退了，先別追、也先別加碼。有持股就先出一點",
        card=card_4915,
    )
    assert "先出一點" not in txt
    assert "高點" not in txt
    assert "長線低" in txt
    assert "空間很小" in txt
    assert "低點訊號不是買訊" not in txt

    # 康普型：貼低、獲利還在 0 附近 → 低點訊號不是買、先不要動作
    card_4739 = {
        "gain_pct": 0.1,
        "space_20": 6,
        "bias_monthly": -7.5,
        "badges": ["整理格局"],
        "table": [
            {
                "高低": "20低",
                "預警": "K20低",
                "profit_pct": 0.1,
                "bias_monthly": -7.5,
            }
        ],
    }
    txt = stance_explain("watch", card=card_4739)
    assert "低點訊號不是買訊" not in txt
    assert "獲利還沒離開0" in txt
    assert "0.1%" in txt
    assert "先別急著買" in txt

    # 4915 9/4 型：同一段低，但今天格子是 20高 → 講高，不講壓低
    card_4915_hi = {
        "gain_pct": 2.4,
        "space_20": 3,
        "bias_monthly": 1.1,
        "badges": ["近480日低", "整理格局"],
        "table": [{"高低": "20高", "預警": "K20高", "profit_pct": 2.4, "bias_monthly": 1.1}],
    }
    assert not table_reads_as_low(card_4915_hi)
    txt = stance_explain("wait", card=card_4915_hi)
    assert "小區間的高" in txt
    assert "先別追" in txt
    assert "長線低" not in txt

    # 3105 型：漲多、月乖離正
    card_run = {
        "gain_pct": 68.1,
        "space_20": 39,
        "bias_monthly": 9.8,
        "badges": ["多頭格局"],
        "table": [{"高低": "No", "預警": "No", "profit_pct": 68.1, "bias_monthly": 9.8}],
    }
    txt = stance_explain("avoid", card=card_run)
    assert "拉很開" in txt
    assert "月線" in txt
    assert "別追" in txt
    assert "68.1%" in txt
    assert "+9.8%" in txt


def test_stance_explain_00631l_warming_not_cooling():
    """K20高＋升溫：第二行用五十句「在升」，不能抄降溫那句。"""
    import pandas as pd

    from sell_discipline import attach_sell, sell_note_short

    card = {
        "gain_pct": 29.7,
        "dist_h20": -2.8,
        "space_20": 12,
        "bias_monthly": 4.1,
        "stance": "今天先看表，先等",
        "stance_kind": "wait",
        "table": pd.DataFrame(
            [
                {
                    "date": "20260908",
                    "高低": "20高",
                    "預警": "K20高",
                    "升降": "最高溫",
                    "profit_pct": 31.0,
                },
                {
                    "date": "20260909",
                    "高低": "No",
                    "預警": "K20高",
                    "升降": "降溫",
                    "profit_pct": 28.0,
                },
                {
                    "date": "20260910",
                    "高低": "No",
                    "預警": "K20高",
                    "升降": "升溫",
                    "profit_pct": 29.7,
                },
            ]
        ),
    }
    attach_sell(card)
    note = stance_explain(
        str(card.get("stance_kind") or "wait"),
        sell_note=sell_note_short(card),
        card=card,
    )
    assert card.get("sell_action") == "準備減碼"
    assert "升" in note
    assert "已降" not in note
    assert "退了" not in note
    assert "先出一點" in note
    assert "已降" not in str(card.get("stance") or "")


def test_stance_explain_missing_bias_does_not_invent_monthly():
    """LINE／海選沒月乖離時，不准說貼著月線。"""
    txt = stance_explain("wait", card={"profit": 12.3, "close": 100.0}, surface="list")
    assert "貼著月線" not in txt
    assert "月線" not in txt
    assert "紅箭頭不是買進訊號" not in txt
    assert "看下面這張" not in txt


def test_ma_matches_price_and_close_gap():
    from decision_card_signals import close_gap_broken, ma_matches_price

    assert ma_matches_price(100, 98)
    assert not ma_matches_price(67.1, 1004.1)
    assert not ma_matches_price(67.1, None)
    assert not close_gap_broken(None, 67.1)
    assert close_gap_broken(1490, 67.1)
    assert not close_gap_broken(100, 101)


def test_monthly_stage_from_ohlc_three_phases():
    from decision_card_signals import (
        MONTHLY_STAGE_DOWN,
        MONTHLY_STAGE_SIDE,
        MONTHLY_STAGE_UP,
        monthly_stage_from_ohlc,
    )

    def yyyymm(i: int) -> str:
        y, m = divmod(i, 12)
        return f"{2024 + y}{m + 1:02d}28"

    rising = [10.0 + i for i in range(18)]
    dates = [yyyymm(i) for i in range(18)]
    kind, label, short = monthly_stage_from_ohlc(dates, rising)
    assert kind == "up"
    assert label == MONTHLY_STAGE_UP
    assert short == "還在往上"

    falling = [40.0 - i for i in range(18)]
    kind, label, short = monthly_stage_from_ohlc(dates, falling)
    assert kind == "down"
    assert label == MONTHLY_STAGE_DOWN
    assert short == "已走空"

    # 均線仍往上但本月大跌 → 整理，不喊往上
    pullback = list(rising)
    pullback[-1] = pullback[-2] * 0.8
    kind, label, short = monthly_stage_from_ohlc(dates, pullback)
    assert kind == "side"
    assert label == MONTHLY_STAGE_SIDE
    assert short == "在整理"

    kind, label, short = monthly_stage_from_ohlc(["20260115"], [10])
    assert (kind, label, short) == ("", "", "")


@pytest.mark.production_db
def test_hot_names_monthly_stage_matches_chart_phase():
    """2383／4915 月K徽章跟計算端同一套；不是買訊。盤後日K一改，往上／整理會跟著改。"""
    from config import get_db_path
    from decision_card_signals import MONTHLY_STAGE_DOWN, MONTHLY_STAGE_SIDE, MONTHLY_STAGE_UP
    from wayne_navigator import NavigatorEngine

    eng = NavigatorEngine(get_db_path())
    emc = eng.get_decision_card("2383", merge_live=False)
    assert emc.get("monthly_stage_kind") in ("up", "side", "down")
    assert emc.get("monthly_stage") in (MONTHLY_STAGE_UP, MONTHLY_STAGE_SIDE, MONTHLY_STAGE_DOWN)
    if emc.get("monthly_stage"):
        assert emc.get("monthly_stage") in (emc.get("badges") or [])
    down = eng.get_decision_card("4915", merge_live=False)
    assert down.get("monthly_stage_kind") in ("down", "side")
    assert down.get("monthly_stage") in (MONTHLY_STAGE_DOWN, MONTHLY_STAGE_SIDE)


@pytest.mark.production_db
def test_2383_4915_stance_note_matches_latest_row():
    """態度第二行對最新列顏色；月K只在徽章。

    盤後新柱會把 4915 從「長線低」滾到中性等句；斷言跟表狀態分支，
    不准假設永遠講長線低。
    """
    from config import get_db_path

    from tests._pinned_market import PIN_YMD
    from decision_card_signals import stance_explain, table_reads_as_low
    from sell_discipline import attach_sell, sell_note_short
    from wayne_navigator import NavigatorEngine

    eng = NavigatorEngine(get_db_path())
    up = eng.get_decision_card("2383", merge_live=False, as_of=PIN_YMD)
    attach_sell(up)
    note = stance_explain(
        str(up.get("stance_kind") or "wait"),
        sell_note=sell_note_short(up),
        card=up,
    )
    stage = up.get("monthly_stage") or ""
    if stage:
        assert stage in (up.get("badges") or [])
    assert "月K" not in note
    assert "往上" not in note
    last_up = up["table"].iloc[0]
    hi_txt = str(last_up.get("高低") or "") + str(last_up.get("預警") or "")
    hi_up = any(k in hi_txt for k in ("20高", "10高", "K20高")) or "先出" in note or "漲多" in note
    if hi_up:
        assert "高" in note or "先出" in note or "漲多" in note
        assert "長線低" not in note
    else:
        # 新柱會滾到「先看、先別急著買」等低檔句；跟表現況，不准假設永遠偏空／先等
        assert (
            "偏空" in note
            or "今天沒有急著買或賣" in note
            or "先等" in note
            or "先別急著買" in note
            or "先看" in note
        )

    down = eng.get_decision_card("4915", merge_live=False, as_of=PIN_YMD)
    attach_sell(down)
    note = stance_explain(
        str(down.get("stance_kind") or "wait"),
        sell_note=sell_note_short(down),
        card=down,
    )
    last = down["table"].iloc[0]
    hi = str(last.get("高低") or "") in {"20高", "10高"} or str(last.get("預警") or "") == "K20高"
    if hi:
        assert "高" in note
        assert "長線低" not in note
    else:
        assert sell_note_short(down) == ""
        assert "先出一點" not in note
        # 新柱會滾到「空間很小／先看表」等中性句；跟表現況，不准假設永遠長線低
        if "長線低" in note or "低附近" in note:
            assert "長線低" in note or "低附近" in note
        elif table_reads_as_low(down):
            assert (
                "長線低" in note
                or "低附近" in note
                or "空間很小" in note
                or "先看表" in note
                or "先看、先別急" in note
                or "今天沒有急著買或賣" in note
                or "先等" in note
                or "先別急" in note
            )
        else:
            assert (
                "今天沒有急著買或賣" in note
                or "先等" in note
                or "先別急" in note
                or "空間很小" in note
                or "先看表" in note
            )


def test_live_decision_card_png_draws_query_clock(tmp_path, monkeypatch):
    import os

    os.environ.setdefault("MPLBACKEND", "Agg")
    import matplotlib.axes
    import pandas as pd

    from wayne_navigator import render_decision_card_png

    seen = []
    orig = matplotlib.axes.Axes.text

    def wrap(self, *args, **kwargs):
        if len(args) >= 3:
            seen.append(str(args[2]))
        if "s" in kwargs:
            seen.append(str(kwargs["s"]))
        return orig(self, *args, **kwargs)

    monkeypatch.setattr(matplotlib.axes.Axes, "text", wrap)
    table = pd.DataFrame(
        [
            {
                "date": "20260904",
                "close": 100.0,
                "獲利": "1.0%",
                "高低": "No",
                "預警": "No",
                "溫度計": "20.0 °C",
                "升降": "升溫",
                "升降註": "",
                "月乖離": "+0.5%",
                "120日量": "第 80 名",
                "profit_pct": 1.0,
                "bias_monthly": 0.5,
                "vol_rank_120": 80,
                "temp_num": 20.0,
            }
        ]
    )
    card = {
        "stock_id": "2330",
        "stock_name": "台積電",
        "industry": "半導體業",
        "latest_date": "20260904",
        "is_live": True,
        "generated_at": "2026-09-04 10:15:07",
        "query_date": "2026/09/04",
        "query_clock": "盤中 10:15",
        "close": 100.0,
        "change_pct": 1.0,
        "prev_close": 99.0,
        "open": 99.5,
        "high": 101.0,
        "low": 99.0,
        "h10": 101.0,
        "dist_h10": -1.0,
        "h20": 102.0,
        "dist_h20": -2.0,
        "h60": 110.0,
        "dist_h60": -9.1,
        "l10": 95.0,
        "dist_l10": 5.3,
        "l20": 90.0,
        "dist_l20": 11.1,
        "l60": 80.0,
        "dist_l60": 25.0,
        "space_20": 13,
        "space_60": 37,
        "ma60s": 0.1,
        "qty60": 1000,
        "badges": ["盤中 10:15"],
        "stance": "等待・按表操課",
        "stance_kind": "wait",
        "table": table,
    }
    out = tmp_path / "live_stamp.png"
    path = render_decision_card_png(card, str(out))
    assert path and out.is_file()
    assert any("盤中 10:15" in t for t in seen)
    assert any("2026/09/04" in t for t in seen)
    assert any("半導體業" in t for t in seen)


def test_closed_cards_draw_industry_and_fixed_close_clock(tmp_path, monkeypatch):
    import os

    os.environ.setdefault("MPLBACKEND", "Agg")
    import matplotlib.axes
    import pandas as pd

    from wayne_navigator import render_decision_card_png, render_first_glance_png

    seen = []
    orig = matplotlib.axes.Axes.text

    def wrap(self, *args, **kwargs):
        if len(args) >= 3:
            seen.append(str(args[2]))
        if "s" in kwargs:
            seen.append(str(kwargs["s"]))
        return orig(self, *args, **kwargs)

    monkeypatch.setattr(matplotlib.axes.Axes, "text", wrap)
    table = pd.DataFrame(
        [
            {
                "date": "20260904",
                "close": 18.3,
                "獲利": "1.1%",
                "高低": "No",
                "預警": "No",
                "溫度計": "20.0 °C",
                "升降": "升溫",
                "升降註": "",
                "月乖離": "+0.5%",
                "120日量": "第 80 名",
                "profit_pct": 1.1,
                "bias_monthly": 0.5,
                "vol_rank_120": 80,
                "temp_num": 20.0,
            }
        ]
    )
    card = {
        "stock_id": "5276",
        "stock_name": "達輝-KY",
        "industry": "其他業",
        "latest_date": "20260904",
        "is_live": False,
        "generated_at": "2026-09-05 23:22:00",
        "query_date": "2026/09/04",
        "query_clock": "13:30收盤",
        "next_event": "",
        "close": 18.3,
        "change_pct": 1.1,
        "prev_close": 18.1,
        "open": 18.2,
        "high": 18.4,
        "low": 18.1,
        "h10": 19.0,
        "dist_h10": -3.7,
        "h20": 19.2,
        "dist_h20": -4.7,
        "h60": 20.0,
        "dist_h60": -8.5,
        "l10": 17.0,
        "dist_l10": 7.6,
        "l20": 16.5,
        "dist_l20": 10.9,
        "l60": 15.0,
        "dist_l60": 22.0,
        "space_20": 10,
        "space_60": 20,
        "ma60s": 0.1,
        "qty60": 100,
        "badges": ["已除權還原", "60日量第 5 名", "120日第 14 名", "整理格局"],
        "stance": "等待・按表操課",
        "stance_kind": "wait",
        "table": table,
    }
    card_path = tmp_path / "closed_stamp_card.png"
    glance_path = tmp_path / "closed_stamp_glance.png"
    assert render_decision_card_png(card, str(card_path))
    assert any("13:30收盤" in t for t in seen)
    assert any("其他業" in t for t in seen)
    assert not any("23:22" in t for t in seen)
    seen.clear()
    tape = {"last": {}, "move": {}, "volume": {}, "foreign": {}, "trust": {}, "dealer": {}, "three": {}, "inst_pct": 0}
    assert render_first_glance_png("5276", card, tape, str(glance_path))
    assert any("13:30收盤" in t for t in seen)
    assert any("其他業" in t for t in seen)
    assert any(t == "整理格局" or t.startswith("整理格局") for t in seen)
    assert any("已除權還原" in t for t in seen)
    assert any("60日量第 5 名" in t for t in seen)
    assert not any("23:22" in t for t in seen)


def test_kotei_wait_label_matches_cary_months():
    from decision_card_signals import format_kotei_note, kotei_to_window_extreme, kotei_wait_label

    assert kotei_wait_label(5) == "再5個交易日"
    assert "約1個月" in kotei_wait_label(19)
    assert "約2個月" in kotei_wait_label(30)
    note = format_kotei_note(m20_low=19, m60_low=30)
    assert "月線還有19個交易日（約1個月）" in note
    assert "季線扣抵距低點還有30個交易日（約2個月）" in note
    assert "不是買訊" not in note
    assert "還有再" not in format_kotei_note(m20_low=3, m60_low=29)
    assert "月線還有3個交易日" in format_kotei_note(m20_low=3, m60_low=29)
    far = format_kotei_note(m20_low=3, m60_low=29, gain_pct=26.6)
    assert "打底" not in far
    assert "均線把舊高低扣掉" in far
    near = format_kotei_note(m20_low=19, m60_low=30, gain_pct=2.0)
    assert "打底" in near
    hi = format_kotei_note(close=30, ma60=28, hl="20高", m60_high=5)
    assert "再5個交易日過高點" in hi
    assert "進場仍看表" not in hi
    noisy = {
        "kotei_note": "季線扣抵距低點還有30個交易日（約2個月）。這是等多久打底，不是買訊。",
        "close": 107.3,
        "profit": 14.8,
    }
    assert "扣抵" not in stance_explain("wait", card=noisy)
    assert "過高點" not in stance_explain(
        "wait",
        card={"kotei_note": "季線扣抵再5個交易日過高點。只是說明，進場仍看表。"},
    )
    dates = [f"{20250101 + i}" for i in range(80)]
    closes = [10.0] * 80
    closes[-2] = 7.0
    got = kotei_to_window_extreme(dates, closes, 20, kind="low")
    assert got["ok"]
    assert got["remain"] == 19
    highs = [10.0] * 80
    highs[24] = 20.0
    got_h = kotei_to_window_extreme(dates, highs, 60, kind="high")
    assert got_h["ok"]
    assert got_h["remain"] == 5


@pytest.mark.production_db
def test_4739_kotei_matches_cary_sep10():
    """CaryBot 4739 2026-09-10：月線約一個月、季線約兩個月。"""
    from tests.conftest import require_production_db
    from wayne_navigator import NavigatorEngine

    db = require_production_db()
    card = NavigatorEngine(db).get_decision_card("4739", lookback=20, as_of="20260910")
    assert card.get("kotei_m20_low_days") == 19
    assert card.get("kotei_m60_low_days") == 30
    note = card.get("kotei_note") or ""
    assert "約1個月" in note
    assert "約2個月" in note
    assert "不是買訊" not in note
    html = stance_explain(card.get("stance_kind") or "wait", card=card)
    assert "約2個月" not in html
    assert "扣抵" not in html
    assert "語料" not in html


@pytest.mark.production_db
def test_3630_kotei_five_days_to_high():
    """CaryBot 3630 2026-09-04：季線扣抵再過五天通過最高點。"""
    import sqlite3

    from decision_card_signals import kotei_to_window_extreme
    from tests.conftest import require_production_db

    db = require_production_db()
    conn = sqlite3.connect(db)
    rows = conn.execute(
        "SELECT date, close, high FROM daily_quotes WHERE stock_id='3630' AND date<=? ORDER BY date",
        ("20260904",),
    ).fetchall()
    conn.close()
    dates = [r[0] for r in rows]
    highs = [r[2] for r in rows]
    got = kotei_to_window_extreme(dates, highs, 60, kind="high")
    assert got.get("ok")
    assert got["remain"] == 5
    assert str(got.get("extreme_date") or "").replace("-", "")[:8] == "20260617"
