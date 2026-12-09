# -*- coding: utf-8 -*-
"""波浪位階滾動版：位階／上下關卡／翻轉條件三段；舊位依現價重分、已破舊標不畫。"""
import asyncio
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from wave_status_face import (
    FOOTER,
    clean_header_text,
    format_wave_status_html,
    hide_done_level_artists,
    roll_right_notes,
    rolling_wave_status,
    split_levels,
)


def _bars(closes, start=20261101):
    out = []
    for i, c in enumerate(closes):
        out.append(
            {
                "date": str(start + i),
                "open": c,
                "high": c * 1.004,
                "low": c * 0.996,
                "close": c,
            }
        )
    return out


_PACK = {
    "pred_levels": {
        "tw": [
            {"level": 37837.0, "ref_md": "11/6", "role": "五波末／週五低", "tag": "週五低"},
            {"level": 35442.0, "role": "加權", "tag": "未到"},
            {"level": 42000.0, "role": "支撐", "tag": "試標", "sync_levels": True},
            {"level": 31500.0, "role": "壓力", "tag": "試標", "sync_levels": True},
        ]
    },
    "thesis": "A反彈結束（11/23～12/2）｜現在B壓回再測低（預估）",
    "thesis_as_of": "20261118",
    "turn_note": "仍在降軌下（軌≈38,949）；過軌才像扭轉",
}


def _down_bars():
    closes = [41500 - i * 120 for i in range(30)]
    closes[-1] = 38633.0
    return _bars(closes)


def test_levels_reassigned_by_current_price_and_far_ones_dropped():
    sides = split_levels(
        [
            {"level": 42000.0, "src": "試標", "md": ""},
            {"level": 31500.0, "src": "試標", "md": ""},
            {"level": 37837.0, "src": "他點", "md": "11/6"},
        ],
        38633.0,
    )
    assert [r["level"] for r in sides["resist"]] == [42000.0]
    assert [r["level"] for r in sides["support"]] == [37837.0]


def test_dedupe_keeps_his_level_over_trial():
    sides = split_levels(
        [
            {"level": 37837.1, "src": "試標", "md": ""},
            {"level": 37837.0, "src": "他點", "md": "11/6"},
        ],
        38633.0,
    )
    assert len(sides["support"]) == 1 and sides["support"][0]["src"] == "他點"


def test_face_has_only_three_sections_and_one_footer():
    html = format_wave_status_html("", _PACK, bars=_down_bars())
    for need in ("<b>【目前浪級與位階】</b>", "<b>【回測防守與上方壓力關卡】</b>", "<b>【結構翻轉條件】</b>"):
        assert need in html
    for junk in ("觀盤鏈", "三層鏈", "觀測原子", "對質未過閘", "試標・推論／非他原文"):
        assert junk not in html
    assert html.count(FOOTER) == 1
    assert "31,500" not in html
    assert "收盤跌破 37,987 → 下看 37,837" in html
    assert "降軌約 38,949" in html


def test_stale_thesis_is_reference_only(monkeypatch):
    import phone_narrative_freshness as pnf

    monkeypatch.setattr(pnf, "_open_days_between", lambda db, a, b: 3)
    st = rolling_wave_status("", _PACK, bars=_down_bars())
    assert "僅供對照" in st["thesis_line"]
    assert "（預估）" not in st["thesis_line"]


def test_right_notes_drop_done_and_far_levels():
    notes = [
        {"y": 42000.0, "text": "飆預測42,000・已破"},
        {"y": 31500.0, "text": "飆預測31,500・未到"},
        {"y": 37837.0, "text": "最佳買點／37,837"},
        {"y": 40000.0, "text": "飆預測40000・試標／推論"},
    ]
    out = roll_right_notes(notes, 38633.0)
    assert [n["y"] for n in out] == [37837.0, 40000.0]
    assert out[1]["text"] == "飆預測40000"


def test_header_dedupes_and_keeps_one_footer():
    raw = "A反彈結束｜現在B壓回再測低；B低點不補；非買訊｜非買訊｜≠自動｜A反彈結束"
    out = clean_header_text(raw)
    assert out.count("非買訊") == 1 and out.endswith(FOOTER)
    assert out.count("A反彈結束") == 1
    assert "≠自動" not in out
    assert clean_header_text("第1張：費半｜加權") == "第1張：費半｜加權"
    assert clean_header_text("A｜B；B低點不補｜" + FOOTER) == "A｜B｜" + FOOTER
    assert clean_header_text("A｜B；非買訊", with_footer=False) == "A｜B"
    assert clean_header_text("第3張：上＝60分K｜當令＝A結束・B壓回｜非買訊") == "第3張：上＝60分K｜" + FOOTER


def test_hide_done_level_artists_hides_label_and_line():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots()
    ln = ax.axhline(42000.0)
    keep = ax.axhline(37837.0)
    t1 = ax.text(0, 42000.0, "飆預測42,000・已破")
    t2 = ax.text(0, 37837.0, "最佳買點／37,837")
    assert hide_done_level_artists(ax) == 1
    assert not t1.get_visible() and not ln.get_visible()
    assert t2.get_visible() and keep.get_visible()
    plt.close(fig)


def test_thirty_minute_ticks_do_not_crowd():
    from biaoke_level_learn import _micro_tf_xticks

    rows = []
    for d in range(1, 15):
        for hm in ("0930", "1000", "1030", "1100", "1130", "1200", "1230", "1300", "1330"):
            rows.append({"date": f"202612{d:02d}", "ts": f"202612{d:02d}{hm}"})
    ax = MagicMock()
    ax.get_yticklabels.return_value = []
    _micro_tf_xticks(ax, rows, tf="30", fp=lambda *a, **k: None)
    ticks = ax.set_xticks.call_args.args[0]
    labs = ax.set_xticklabels.call_args.args[0]
    assert len(ticks) <= 17
    assert min(b - a for a, b in zip(ticks, ticks[1:])) >= 7
    assert labs[-1] == "13:30"
    assert sum(1 for l in labs if ":" in l) <= 3


def test_market_stance_uses_official_bars_only():
    from wave_status_face import format_market_stance_html

    html = format_market_stance_html("", bars=_down_bars())
    assert html.startswith("<b>大盤位階</b>　月線下")
    assert "上關" in html and "下關" in html
    assert "他" not in html and "試標" not in html


def test_market_footer_is_one_short_line():
    from observe_manual import format_market_observe_footer

    foot = format_market_observe_footer()
    assert "觀盤鏈" not in foot and "三層" not in foot
    assert "看波浪位階" in foot and FOOTER in foot


def test_market_page_has_wave_entry_button_and_callback_routes():
    from bot_servers import MARKET_WAVE_ENTRY_CB, WayneTelegramBot

    kb = WayneTelegramBot._market_wave_entry_keyboard()
    assert kb.inline_keyboard[0][0].callback_data == MARKET_WAVE_ENTRY_CB
    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot._heavy_job_blocks_phone = lambda: False
    bot.wave_status_cmd = AsyncMock()
    q = SimpleNamespace(
        data=MARKET_WAVE_ENTRY_CB,
        message=MagicMock(),
        from_user=SimpleNamespace(id=1001),
        answer=AsyncMock(),
    )
    asyncio.run(bot._on_callback_bound(SimpleNamespace(callback_query=q), MagicMock(), q, "1001"))
    bot.wave_status_cmd.assert_awaited_once()
    upd = bot.wave_status_cmd.await_args.args[0]
    assert upd.effective_user.id == 1001


def test_wave_status_cmd_uses_rolling_face():
    from bot_servers import WayneTelegramBot

    src = inspect.getsource(WayneTelegramBot.wave_status_cmd)
    assert "format_wave_status_html" in src
    assert "merge_wave_phone_html" not in src
    assert "_uid_from_update" in src
