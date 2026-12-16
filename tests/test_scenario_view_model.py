# -*- coding: utf-8 -*-
"""情境視圖：快取鎖、產業透傳、防守線、劇本、空頭文案、放大鏡轉折。"""
from __future__ import annotations

import ast
import threading
from types import SimpleNamespace

import pytest


def test_live_memo_get_does_not_deadlock(tmp_path):
    import scenario_forecast_chart as sf

    src = tmp_path / "hit.png"
    src.write_bytes(b"x" * 100)
    key = ("k",)
    sf._SF_LIVE_MEMO[key] = (0.0, 10**9, str(src), "cap", {})
    box = {}

    def _run():
        box["hit"] = sf._live_memo_get(key, str(tmp_path / "out.png"))

    th = threading.Thread(target=_run)
    th.start()
    th.join(2.0)
    assert not th.is_alive()
    assert box["hit"] is None or box["hit"][1] == "cap"
    sf._SF_LIVE_MEMO.pop(key, None)


def test_memo_key_uses_last_bar_slot():
    import scenario_forecast_chart as sf

    key = sf._scenario_memo_key("no-such", "/tmp/missing-wayne.db", None)
    assert key[2] == "no-such"
    assert key[3] == ()


def test_header_without_env(monkeypatch, tmp_path):
    monkeypatch.delenv("WAYNE_DB_PATH", raising=False)
    import sqlite3

    from scenario_forecast_chart import _scenario_header_stock

    db = tmp_path / "h.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE stock_universe (stock_id TEXT, market_type TEXT, industry TEXT)")
    con.execute("INSERT INTO stock_universe VALUES ('1234','TWO','半導體業')")
    con.commit()
    con.close()
    head = _scenario_header_stock("1234", "測", str(db))
    assert head["market"] == "上櫃"
    assert head["chain"] == "半導體業"
    assert "未分類" not in str(head)


def test_view_scripts_and_bear_entry():
    from scenario_view_model import build_scenario_view

    res = SimpleNamespace(
        mode="IMPULSE_BEAR",
        title_badge="空頭",
        active=SimpleNamespace(wave_name="空頭第3浪"),
        plan=SimpleNamespace(trail_stop=90.0),
        invalidation_price=80.0,
        face={"audit": {"level": "L1", "script_probs": (35, 33, 32)}, "scripts": []},
        major_pivots=[],
        disposition=None,
    )
    vm = build_scenario_view(
        res, db_path="", stock_id="0000", sub_tf="60m", bars_n=40,
        prev_close=100, last_bar={"open": 99, "high": 101, "low": 88, "close": 90, "volume": 10},
    )
    assert len(vm.scripts) == 3
    assert all(s.trigger and s.prices and s.discipline for s in vm.scripts)
    assert "禁止進場攤平" in vm.entry
    assert "高低卡買點" not in vm.entry
    assert "60分K近60根" not in vm.period
    assert "40" in vm.period
    blob = str(vm.to_dict())
    assert "劇本甲" in blob
    assert vm.defense == 90.0


def test_bearish_words_block_golden_entry():
    from scenario_view_model import build_scenario_view

    def _vm(title: str):
        res = SimpleNamespace(
            mode="CHART_PATTERN",
            title_badge=title,
            active=SimpleNamespace(wave_name="整理"),
            plan=SimpleNamespace(trail_stop=20.0, alert=""),
            invalidation_price=18.0,
            face={"audit": {"script_probs": (40, 35, 25)}, "scripts": []},
            major_pivots=[],
            disposition=None,
            stage_lines=[],
        )
        return build_scenario_view(
            res, db_path="", stock_id="0000", sub_tf="60m", bars_n=12,
            prev_close=22, last_bar={"open": 22, "high": 22, "low": 19, "close": 20, "volume": 1},
        )

    for title in ("空方主導", "高風險", "長黑空方", "留上影未站穩前高", "出關震盪"):
        vm = _vm(title)
        if any(k in title for k in ("空方", "長黑")):
            assert "禁止進場攤平" in vm.entry
        else:
            assert "禁止追高" in vm.entry
        assert "黃金買點" not in vm.entry
    calm = _vm("整理")
    assert "黃金買點" not in calm.entry


def test_defense_axis_does_not_double_prefix():
    from scenario_forecast_chart import _defense_axis_text

    assert _defense_axis_text("防守 600.0") == "防守 600.0"
    assert _defense_axis_text("防守｜401.5") == "防守｜401.5"
    assert _defense_axis_text("600.0") == "防守｜600.0"


def test_script_footer_is_one_line_each():
    import scenario_forecast_chart as sf

    src = open(sf.__file__, encoding="utf-8").read()
    assert "cx += 0.072" not in src
    assert '{sc.name} {sc.probability}%：{sc.trigger}' in src


def test_source_has_no_forbidden_patches():
    import scenario_forecast_chart as sf

    src = open(sf.__file__, encoding="utf-8").read()
    assert 'os.getenv("WAYNE_DB_PATH")' not in src
    assert "進場仍看高低卡買點" not in src
    assert "60分K近60根確認轉折" not in src
    assert "turns = []" not in src
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name != "_live_memo_get":
            continue
        for child in ast.walk(node):
            if isinstance(child, ast.With):
                for inner in child.body:
                    for sub in ast.walk(inner):
                        if isinstance(sub, ast.With):
                            pytest.fail("nested lock")


def test_trailing_stop_is_zero_until_extended():
    from scenario_view_model import build_scenario_view

    res = SimpleNamespace(
        mode="IMPULSE_BULL",
        title_badge="多頭",
        active=SimpleNamespace(wave_name="多頭第4浪 現況"),
        plan=SimpleNamespace(trail_stop=700.0),
        invalidation_price=575.0,
        extended=False,
        trailing_stop=0,
        face={"audit": {"script_probs": (40, 30, 30)}, "scripts": []},
        major_pivots=[],
        active_sub_pivots=[],
        targets={"1.000x": 820.0},
        disposition=None,
    )
    vm = build_scenario_view(
        res, db_path="", stock_id="7717",
        prev_close=790, last_bar={"open": 790, "high": 810, "low": 780, "close": 803, "volume": 1},
    )
    assert vm.trailing_stop == 0
    assert "BOTTOM_ABC" not in vm.structure_zh
    assert vm.midway_plan
    assert "未走完" not in vm.midway_plan
