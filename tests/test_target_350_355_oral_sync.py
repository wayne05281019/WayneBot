"""11/20 飆大：修正目標 35000～35500 → 三窗題旨／標線（非買訊；壓波浪4／下降壓）。"""

from __future__ import annotations


def test_text_has_target_350_355():
    from biaoke_level_learn import (
        _TARGET_350_355_ORAL_SNIP,
        _text_has_target_350_355,
        _text_has_wave4_band_418_427,
    )

    snip = _TARGET_350_355_ORAL_SNIP
    assert _text_has_target_350_355(snip)
    assert not _text_has_wave4_band_418_427(snip)
    assert not _text_has_target_350_355("今天聊天氣很好")
    assert _text_has_target_350_355(
        "目前我看到的大盤要修正到35000~35500之間，真正的低點會在35000~35500之間"
    )


def test_target_overrides_wave4_in_thesis_branch():
    from biaoke_level_learn import (
        _TARGET_350_355_ORAL_SNIP,
        _WAVE4_BAND_418_427_ORAL_SNIP,
        _text_has_target_350_355,
        _text_has_wave4_band_418_427,
    )

    blob = f"{_WAVE4_BAND_418_427_ORAL_SNIP} {_TARGET_350_355_ORAL_SNIP}"
    assert _text_has_target_350_355(blob)
    assert _text_has_wave4_band_418_427(blob)


def test_target_band_painter_wired_on_trio():
    import inspect

    import biaoke_level_learn as m

    assert hasattr(m, "_paint_target_350_355_band")
    near = inspect.getsource(m._render_twii_live_dark)
    micro = inspect.getsource(m._render_twii_c_wave_60_dark)
    far = inspect.getsource(m._render_twii_far_dark)
    assert "_paint_target_350_355_band" in near
    assert "_paint_target_350_355_band" in micro
    assert "_paint_target_350_355_band" in far
    # 當令時波浪4帶 paint 必須可跳過（後文橫台第五波也會跳過 35000）
    w4 = inspect.getsource(m._paint_wave4_retest_band)
    assert "_target_350_still_active" in w4 or "_text_has_target_350_355" in w4


def test_target_ladder_and_preds_from_oral_snap(tmp_path):
    """11/22 口頭當令 35000：用隔離庫＋oral snap，不准吃 live 後文橫台第五波。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_level_learn import (
        _TARGET_350_355_ORAL_SNIP,
        _active_oral_now_line,
        _latest_level_thesis,
        _thesis_pred_levels,
        _upsert_snap,
        _wave_now_ladder,
        ensure_tables,
    )
    from biaoke_digest import format_teach_brief

    db = str(tmp_path / "t350.db")
    ensure_tables(db)
    _upsert_snap(
        db,
        post_id="oral-target-350-355",
        as_of="20261122",
        post_date="2026-11-22",
        post_time="12:00",
        snippet=_TARGET_350_355_ORAL_SNIP,
        chart_path="",
    )
    now = datetime(2026, 11, 22, 17, 30, tzinfo=ZoneInfo("Asia/Taipei"))
    th = _latest_level_thesis(db, as_of="20261122", now=now) or {}
    thesis = str(th.get("thesis") or "")
    wait = str(th.get("wait_struct") or "")
    snip = str(th.get("snippet") or "")
    assert "修正目標35000" in thesis or "35000～35500" in thesis
    assert "波浪4帶" not in thesis
    assert "橫台整理・第五波" not in thesis
    assert "35,000" in wait and "35,500" in wait
    assert "非買訊" in wait
    pack = {
        "thesis": thesis,
        "wait_struct": wait,
        "snippet": snip,
        "snippet_full": snip,
        "pred_levels": _thesis_pred_levels(snip),
    }
    oral = _active_oral_now_line(pack)
    assert "修正目標" in oral
    assert "絕對不破週五低37837" not in oral
    roles = {
        str(r.get("role")): float(r.get("level"))
        for r in ((pack.get("pred_levels") or {}).get("tw") or [])
    }
    assert abs(roles.get("修正目標下沿", 0) - 35000.0) < 0.6
    assert abs(roles.get("修正目標上沿", 0) - 35500.0) < 0.6
    tags = {
        str(r.get("role")): str(r.get("tag") or "")
        for r in ((pack.get("pred_levels") or {}).get("tw") or [])
    }
    if "五波末／週五低" in tags:
        assert tags["五波末／週五低"] == "已測破"
    ladder = _wave_now_ladder(pack)
    assert "修正目標35000～35500" in str(ladder.get("chain") or "")
    assert "波浪4帶" not in str(ladder.get("one_line") or "")
    brief = format_teach_brief(db, pack)
    assert "35000" in brief and "35500" in brief
    assert "波浪4帶" not in brief
    assert "絕對不破" not in brief

def test_focus_skips_stale_pressure_when_target_now():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from biaoke_digest import _apply_pressure_break_oral_to_board

    clock = datetime(2026, 11, 22, 18, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    board = "唯一錯誤 就是這次反彈是小時線是5波推升結構"
    blob = (
        "目前我看到的大盤要修正到35000~35500之間。"
        "真正的低點會在35000~35500之間。"
    )
    out = _apply_pressure_break_oral_to_board(
        board, blob=blob, db_path="", now=clock
    )
    assert "下降壓力線" not in out
    assert "唯一錯誤" in out
