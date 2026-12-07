"""12/7 三窗：A 結束、現在 B 壓回再測低。舊橫台第五波還在同窗也不准當現況。"""

from __future__ import annotations


def test_b_retest_detector_does_not_eat_range_fifth():
    from biaoke_level_learn import (
        _text_has_b_retest_1207,
        _text_has_range_fifth_wave_resume,
    )

    old = (
        "大盤昨天早盤已經完成築底加上反彈階段並開始進入橫台整理，"
        "未來幾天40828沒有有效跌破，有相當的機率開始暫定第五波初升段1-3-1。"
    )
    assert _text_has_range_fifth_wave_resume(old)
    assert not _text_has_b_retest_1207(old)
    # 單獨 0.618 帶不夠翻頁
    assert not _text_has_b_retest_1207(
        "大盤今天回檔低點非常剛好在0.618（36662～42655）附近。"
    )
    new = old + "三段式A反彈結束，目前B壓回再測低一次。0.618（36662～42655）。40180跌破。"
    assert _text_has_b_retest_1207(new)


def test_latest_thesis_rolls_to_b_retest(tmp_path):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    import sqlite3

    from biaoke_desk import ensure_biaoke_posts_table
    from biaoke_level_learn import (
        _active_oral_now_line,
        _latest_level_thesis,
        _pack_is_b_retest_1207,
        _pack_is_range_fifth_resume,
        _thesis_pred_levels,
        _wave_now_ladder,
        ensure_tables,
        resolve_wave_structure_paint_policy,
    )

    db = str(tmp_path / "b1207.db")
    ensure_tables(db)
    ensure_biaoke_posts_table(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO biaoke_posts(id,n,date,time,parent,layer,kind,tags,text,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            "p-range",
            1,
            "2026-12-03",
            "09:38",
            "",
            0,
            "post",
            "[]",
            (
                "大盤橫台整理最快下周開啟第五波1-3-1漲勢。"
                "未來幾天40828沒有有效跌破，就有可能暫定第五波初升段1-3-1，"
                "過年前看到49000左右。"
            ),
            "2026-12-03T09:38:00+08:00",
        ),
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id,n,date,time,parent,layer,kind,tags,text,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            "p-b1207",
            2,
            "2026-12-07",
            "11:10",
            "",
            0,
            "post",
            "[]",
            (
                "大盤回檔0.618附近。今天回檔低點非常剛好在0.618（36662～42655）附近。"
                "只確定走5波跌完，不能確定是否擴延9波。"
            ),
            "2026-12-07T11:10:00+08:00",
        ),
    )
    conn.execute(
        "INSERT INTO biaoke_posts(id,n,date,time,parent,layer,kind,tags,text,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            "p-b1207:c1",
            3,
            "2026-12-07",
            "17:25",
            "p-b1207",
            1,
            "reply",
            "[]",
            (
                "大盤三段式A反彈結束（11/23～12/02），目前B壓回再測低一次，測完走C。"
                "40180跌破，現在是B-B。最晚元宵後48500～49000，如果沒有就不是。"
                "B波壓回很難預測低點。"
            ),
            "2026-12-07T17:25:00+08:00",
        ),
    )
    conn.commit()
    conn.close()
    tz = ZoneInfo("Asia/Taipei")
    th = _latest_level_thesis(
        db, as_of="20261207", now=datetime(2026, 12, 7, 18, 0, tzinfo=tz)
    ) or {}
    thesis = str(th.get("thesis") or "")
    wait = str(th.get("wait_struct") or "")
    assert "現在B壓回再測低" in thesis
    assert "第五波1-3-1" not in thesis
    assert "36662" in wait and "42655" in wait
    assert "40180" in wait
    assert "B低點不補" in wait
    assert "非買訊" in wait
    assert "元宵後48500～49000（沒有就不是）" in wait
    pol = resolve_wave_structure_paint_policy(th)
    assert pol.get("oral_mode") == "b_retest_1207"
    assert _pack_is_b_retest_1207(th)
    assert not _pack_is_range_fifth_resume(th)
    oral = _active_oral_now_line(th)
    assert "B壓回" in oral
    assert "第五波" not in oral
    assert "B低點不補" in oral
    ladder = _wave_now_ladder(th)
    now_line = str(ladder.get("now_line") or ladder.get("one_line") or "")
    blob = " ".join(str(v) for v in ladder.values()) if isinstance(ladder, dict) else str(ladder)
    assert "B壓回" in blob
    assert "第五波" not in now_line
    levels = _thesis_pred_levels(str(th.get("snippet") or ""))
    tw = levels.get("tw") or []
    got = {round(float(r.get("level") or 0)) for r in tw}
    assert {42655, 40180, 36662} <= got
    roles = " ".join(str(r.get("role") or "") + str(r.get("label") or "") for r in tw)
    assert "橫台觀察" not in roles
    assert "40828" not in roles
    from biaoke_level_learn import _format_tw_pred_note

    th["pred_levels"] = levels
    for lv, must_not, must in (
        (42655.0, "飆預測", "A結束"),
        (40180.0, "飆預測", "B-B"),
        (36662.0, "飆預測", "區間下緣"),
    ):
        lab = _format_tw_pred_note(lv, pack=th)
        assert must_not not in lab
        assert must in lab
    assert "橫台" not in str(th.get("morph_note") or "")
    assert "橫台" not in str(th.get("wait_struct") or "")
    assert "12/7" in str(ladder.get("day_bit") or "")
