# -*- coding: utf-8 -*-
"""PR-H：市場徽章、風控閘門、連動雷達破守與不斷行、推播三段。"""
from __future__ import annotations

from market_face import (
    compose_lookup_push,
    glue_pct,
    market_zh,
    render_market_industry_badges,
    risk_gate_active,
    risk_gate_tip,
)


def test_badges_are_chinese_and_identical():
    stock = {
        "market": "TWO",
        "chain": "電子上游",
        "fine": "LED照明及光元件",
    }
    face = render_market_industry_badges(stock)
    assert face == "上櫃｜電子上游｜LED照明及光元件"
    assert market_zh("TSE") == "上市"
    assert market_zh("ROTC") == "興櫃"
    assert "TWO" not in face and "TSE" not in face
    again = render_market_industry_badges(
        {"market_type": "上櫃", "industry": "電子上游-LED照明及光元件"}
    )
    assert again == face


def test_risk_gate_replaces_wait_buy():
    assert risk_gate_active(-6.06) is True
    assert risk_gate_active(-4.9) is False
    assert risk_gate_active(1.0, market_headwind=True) is True
    tip = risk_gate_tip(677)
    assert tip.startswith("短線先降風險，空手勿追")
    assert "空手勿追" in tip
    assert "677" in tip
    assert "等買點" not in tip


def test_radar_broke_and_no_pct_wrap():
    from biaoke_field_scan import dongzhu_theme_page

    html = dongzhu_theme_page(
        "",
        {
            "theme": {"concept_name": "太空AI"},
            "member_n": 2,
            "trigger_sid": "7717",
            "trigger": {
                "sid": "7717",
                "name": "茂綸",
                "close": 682,
                "chg1d": -6.1,
                "vs20": -6.1,
                "score": 80,
            },
            "leader_refs": [
                {"sid": "2345", "name": "智邦", "close": 900, "vs20": -1.2, "score": 70},
            ],
            "scout_picks": [
                {"sid": "4909", "name": "新復興", "close": 31.35, "support": 33.05, "vs20": -13.3, "score": 90},
                {"sid": "3178", "name": "公準", "close": 63, "support": 64.5, "vs20": -4.0, "score": 40},
                {"sid": "2454", "name": "聯發科", "close": 1200, "support": 1100, "vs20": -2.0, "score": 50},
            ],
        },
    )
    assert "同族強勢標竿對照" in html
    bench = html.split("同族強勢標竿對照", 1)[1].split("Top5", 1)[0]
    assert "7717" not in bench
    assert "2345" in bench
    assert "2345" in bench
    assert "⚠️已破守" in html
    # 破守列在未破守之後：2454 先於 4909
    assert html.find("2454") < html.find("4909") or "4909" in html
    assert html.find("2454") < html.find("4909")
    assert "\u00a0%" in glue_pct("-6.1%")
    assert "\u00a0%" in html
    assert "6.1 %" not in html


def test_push_three_blocks_drop_duplicates():
    text = compose_lookup_push(
        "⚠ 出場／下行。今天別追。\n今天別追。",
        "爆量撐 677\n劇本分界 659\n壓力 726",
        "量／均量 2.1倍\n費半 -4.69%\n這行不該出現",
    )
    assert text.count("今天別追") == 1
    assert text.startswith("結論與風控閘門")
    assert "關鍵多空價位" in text
    assert "量能與大盤環境" in text
    tape = text.split("量能與大盤環境", 1)[1]
    assert tape.strip().count("\n") <= 1
