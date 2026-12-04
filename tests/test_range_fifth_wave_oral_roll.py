"""後文橫台／第五波口頭滾動壓掉 35000 止跌未到當令（非買訊）。"""

from __future__ import annotations


def test_text_has_range_fifth_wave_resume():
    from biaoke_level_learn import (
        _TARGET_350_355_ORAL_SNIP,
        _target_350_still_active,
        _text_has_range_fifth_wave_resume,
        _text_has_target_350_355,
    )

    snip = (
        "大盤昨天早盤已經完成築底加上反彈階段並開始進入橫台整理，"
        "未來幾天40828沒有有效跌破，有相當的機率開始暫定第五波初升段1-3-1。"
    )
    assert _text_has_range_fifth_wave_resume(snip)
    assert not _text_has_range_fifth_wave_resume("今天聊天氣很好")
    assert _text_has_target_350_355(_TARGET_350_355_ORAL_SNIP)
    # 同段若已是橫台第五波，35000 不再當令
    mixed = f"{snip} {_TARGET_350_355_ORAL_SNIP}"
    assert _text_has_range_fifth_wave_resume(mixed)
    assert not _target_350_still_active(mixed)


def test_latest_thesis_rolls_to_range_fifth(tmp_path):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import (
        _active_oral_now_line,
        _latest_level_thesis,
        _thesis_pred_levels,
        _wave_now_ladder,
        ensure_tables,
        resolve_wave_structure_paint_policy,
    )

    db = str(tmp_path / "roll.db")
    ensure_tables(db)
    import sqlite3

    from biaoke_desk import ensure_biaoke_posts_table

    ensure_biaoke_posts_table(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO biaoke_posts(id,n,date,time,parent,layer,kind,tags,text,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            "p-range-fifth",
            1,
            "2026-12-03",
            "09:38",
            "",
            0,
            "post",
            "[]",
            (
                "大盤橫台整理最快下周開啟第五波1-3-1漲勢。"
                "1. 大盤昨天早盤已經完成築底加上反彈階段並開始進入橫台整理，"
                "可以觀察如果台指期點位，未來幾天40828沒有有效跌破，"
                "有相當的機率在下周上半周整理完成，就有可能開始暫定第五波初升段1-3-1開始啟動，"
                "則在過年前就有可能看到49000左右。"
            ),
            "2026-12-03T09:38:00+08:00",
        ),
    )
    conn.commit()
    conn.close()
    tz = ZoneInfo("Asia/Taipei")
    th = _latest_level_thesis(
        db, as_of="20261203", now=datetime(2026, 12, 3, 12, 0, tzinfo=tz)
    ) or {}
    thesis = str(th.get("thesis") or "")
    wait = str(th.get("wait_struct") or "")
    snip = str(th.get("snippet") or "")
    assert "橫台整理・第五波" in thesis
    assert "修正目標35000" not in thesis
    assert "止跌還沒到" not in wait
    assert "走5-5-3" not in wait
    assert "40828" in wait
    assert "第五波" in wait
    assert "非買訊" in wait
    # 不准再硬塞 11/20 止跌句進當令 snippet 蓋掉
    assert "止跌還沒到目前走5-5-3" not in snip
    pack = {
        "thesis": thesis,
        "wait_struct": wait,
        "snippet": snip,
        "snippet_full": snip,
        "pred_levels": _thesis_pred_levels(snip),
    }
    oral = _active_oral_now_line(pack)
    assert "橫台" in oral and "第五波" in oral
    assert "修正目標" not in oral
    ladder = _wave_now_ladder(pack)
    assert "橫台整理・第五波" in str(ladder.get("chain") or "")
    assert "修正目標35000～35500" not in str(ladder.get("chain") or "")
    pol = resolve_wave_structure_paint_policy(pack)
    assert pol.get("oral_mode") == "range_fifth_resume"
    assert pol.get("suppress_small_c_down") is True
    roles = {
        str(r.get("role") or ""): float(r.get("level") or 0)
        for r in ((pack.get("pred_levels") or {}).get("tw") or [])
    }
    assert abs(roles.get("橫台觀察", 0) - 40828.0) < 0.6
    assert "修正目標上沿" not in roles
    assert "修正目標下沿" not in roles


def test_oral_535_marks_switch_off_small_c_on_range_fifth():
    import inspect

    from biaoke_level_learn import (
        _oral_535_header_bit,
        _oral_535_now_tip,
        _pack_is_range_fifth_resume,
        _paint_oral_535_status_marks,
        _render_twii_live_dark,
        _render_twii_super_near_c9_60m,
    )

    pack = {
        "thesis": "大A→大B→大C｜橫台整理・第五波1-3-1觀察（預估）",
        "snippet": "完成築底加上反彈並開始進入橫台整理；第五波1-3-1；40828",
        "wait_struct": "橫台／1-2整理；第五波1-3-1觀察；非買訊",
    }
    tip = _oral_535_now_tip(pack=pack)
    assert "第五波" in tip
    assert "小c五段" not in tip
    hdr = _oral_535_header_bit(pack)
    assert "橫台" in hdr and "第五波" in hdr
    assert _pack_is_range_fifth_resume(pack) is True
    src = inspect.getsource(_paint_oral_535_status_marks)
    assert "今＝橫台1-2" in src
    assert "下＝第五波1-3-1↑" in src
    assert "suppress_small_c_down" in src
    # 近／超近臉：題旨滾後不准再寫細c4／c5、今在大C、C走完≠新五波升
    from biaoke_level_learn import _render_twii_c_wave_60_dark

    near_src = inspect.getsource(_render_twii_live_dark)
    assert "_pack_is_range_fifth_resume" in near_src
    assert "今＝橫台／1-2整理" in near_src
    assert "c_sub = {\"ok\": False}" in near_src or 'c_sub = {"ok": False}' in near_src
    micro_src = inspect.getsource(_render_twii_super_near_c9_60m)
    assert "橫台1-2・第五波1-3-1觀察" in micro_src
    assert "橫台整理・第五波1-3-1觀察・≠自動升" in micro_src
    # 話筒超近實際走 60分C波路徑：標題也要跟橫台／第五波
    c60_src = inspect.getsource(_render_twii_c_wave_60_dark)
    assert "當令＝橫台1-2・第五波1-3-1觀察" in c60_src
    assert "_pack_is_range_fifth_resume" in c60_src
