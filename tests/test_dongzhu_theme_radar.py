# -*- coding: utf-8 -*-
"""洞燭主題續漲雷達：CONCEPT 口語對照＋奇兵／火車頭分流。"""
from __future__ import annotations

import sqlite3

import pytest
from pathlib import Path

from biaoke_field_scan import dongzhu_theme_page, dongzhu_theme_scan
from theme_concepts import apply_concept_overlays, ensure_concept_tags
from theme_consensus import concept_members_with_meta, resolve_concept_theme
from theme_taxonomy import (
    SRC_AGENT,
    SRC_SEED,
    TAG_CORE,
    ensure_tag,
    ensure_theme_taxonomy_tables,
    upsert_mapping,
)


@pytest.fixture(autouse=True)
def _no_live_quotes(monkeypatch):
    """盤中跑測試不准打真即時報價（否則開盤時段排序漂移）。"""
    import biaoke_field_scan as bfs

    monkeypatch.setattr(bfs, "_batch_live_quotes", lambda _db, _sids: {})


def _seed_db(tmp_path: Path) -> str:
    db = str(tmp_path / "dongzhu_theme.db")
    ensure_theme_taxonomy_tables(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    stocks = [
        # 奇兵：小股本太空
        ("7717", "萊德光電-KY", "EMERGING", 248_315_180, "光電", "星間雷射通訊模組", 66.0, 16.0),
        ("4587", "寶元數控", "EMERGING", 330_000_000, "電機", "CNC數控與工業機器人控制", 85.0, 28.0),
        # 機器人奇兵
        ("6640", "均華", "TPEX", 450_000_000, "電機", "半導體設備與機器人相關", 120.0, 54.0),
        # 火車頭／權值：不准進奇兵
        ("2454", "聯發科", "TWSE", 15_967_000_000, "半導體", "旗艦SoC與ASIC平台", 1200.0, 19160.0),
        ("2317", "鴻海", "TWSE", 138_629_000_000, "電子", "電子代工與機器人佈局", 180.0, 24950.0),
        ("3661", "世芯-KY", "TWSE", 740_000_000, "半導體", "先進製程ASIC", 3200.0, 2368.0),
    ]
    for s in stocks:
        conn.execute(
            "INSERT INTO stocks(stock_id,name,market,capital_twd,official_industry,"
            "business_summary,latest_close,market_cap_billion,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,datetime('now'))",
            s,
        )
    pairs = [
        ("7717", "01_太空AI與低軌衛星", "星間雷射與高頻射頻核心", "A", SRC_SEED),
        ("4587", "02_機器人與實體AI", "機器人大腦_邊緣AI與工業電腦IPC", "A", SRC_AGENT),
        ("6640", "02_機器人與實體AI", "機器人大腦_邊緣AI與工業電腦IPC", "B", SRC_AGENT),
        ("2454", "04_AI雲端伺服器與高算力硬體", "晶片代工與ASIC矽智財", "A", SRC_SEED),
        ("2317", "02_機器人與實體AI", "人形機器人與自動化整合", "B", SRC_AGENT),
        ("3661", "04_AI雲端伺服器與高算力硬體", "晶片代工與ASIC矽智財", "A", SRC_SEED),
    ]
    for sid, maj, sub, pur, src in pairs:
        tid = ensure_tag(conn, major_sector=maj, sub_sector=sub, tag_type=TAG_CORE)
        upsert_mapping(
            conn,
            stock_id=sid,
            tag_id=tid,
            purity_grade=pur,
            is_primary=True,
            is_manual_override=(src == SRC_SEED),
            rationale=f"{sid}|{sub}",
            source=src,
        )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_quotes (
          date TEXT NOT NULL,
          stock_id TEXT NOT NULL,
          stock_name TEXT NOT NULL DEFAULT '',
          market TEXT NOT NULL DEFAULT '',
          open REAL, high REAL, low REAL, close REAL,
          volume INTEGER,
          foreign_net REAL DEFAULT 0,
          trust_net REAL DEFAULT 0,
          dealer_net REAL DEFAULT 0,
          PRIMARY KEY(date, stock_id)
        )
        """
    )
    # 60 根日 K：蓄勢區＋溫和放量＋法人轉買（連續交易日字串）
    base = {
        "7717": 60.0,
        "4587": 80.0,
        "6640": 110.0,
        "2454": 1150.0,
        "2317": 170.0,
        "3661": 3000.0,
    }
    from datetime import date, timedelta

    start = date(2026, 9, 1)
    for i in range(60):
        day = (start + timedelta(days=i)).strftime("%Y%m%d")
        for sid, px0 in base.items():
            # 前段緩升、近 10 日略回：距20高約 −3%～−10% 蓄勢
            if i < 50:
                close = px0 * (1.0 + i * 0.003)
            else:
                peak = px0 * (1.0 + 49 * 0.003)
                close = peak * (1.0 - (i - 49) * 0.008)
            high = close * 1.02
            low = close * 0.97
            vol = 2000 + (400 if i >= 55 else 0)
            fnet = 80 if i >= 55 else (-30 if i >= 50 else 10)
            conn.execute(
                "INSERT OR REPLACE INTO daily_quotes("
                "date,stock_id,stock_name,market,open,high,low,close,volume,"
                "foreign_net,trust_net,dealer_net) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    day,
                    sid,
                    sid,
                    "TWSE",
                    close,
                    high,
                    low,
                    close,
                    vol,
                    fnet,
                    20 if i >= 55 else 0,
                    0,
                ),
            )
    conn.commit()
    conn.close()
    ensure_concept_tags(db)
    apply_concept_overlays(db)
    return db


def test_resolve_space_ai_and_robotics(tmp_path):
    db = _seed_db(tmp_path)
    space = resolve_concept_theme(db, "太空AI")
    assert space and space["concept_code"] == "CONCEPT_SPACE_AI"
    robot = resolve_concept_theme(db, "機器人")
    assert robot and robot["concept_code"] == "CONCEPT_ROBOTICS"
    assert resolve_concept_theme(db, "7717") is None
    assert resolve_concept_theme(db, "矽光子")["concept_code"] == "CONCEPT_CPO"


def test_theme_scan_scouts_exclude_megacaps(tmp_path):
    db = _seed_db(tmp_path)
    space = dongzhu_theme_scan(db, "太空AI")
    assert space["ok"] is True
    assert space["theme"]["concept_code"] == "CONCEPT_SPACE_AI"
    members = concept_members_with_meta(db, "CONCEPT_SPACE_AI")
    assert any(m["stock_id"] == "7717" for m in members)
    scout_ids = [x["sid"] for x in space["scout_picks"]]
    assert "2317" not in scout_ids
    assert "2454" not in scout_ids
    assert "7717" in scout_ids
    html = dongzhu_theme_page(db, space)
    assert "主題續漲雷達" in html
    assert "非買訊" in html

    robot = dongzhu_theme_scan(db, "機器人")
    assert robot["ok"] is True
    assert robot["theme"]["concept_code"] == "CONCEPT_ROBOTICS"
    r_scouts = [x["sid"] for x in robot["scout_picks"]]
    assert "2317" not in r_scouts  # 權值不准混奇兵
    assert any(sid in r_scouts for sid in ("4587", "6640"))
    for row in robot["scout_picks"]:
        assert row.get("capital_billion") is None or row["capital_billion"] <= 10.0
        assert row.get("score", 0) >= 0


def test_stock_code_skips_theme_route(tmp_path):
    """7717 必須走能不能留，不准被主題對照吃掉。"""
    db = _seed_db(tmp_path)
    assert resolve_concept_theme(db, "7717") is None
    assert resolve_concept_theme(db, "2330") is None
    # 主題掃描對代號應失敗（ok=False）
    bad = dongzhu_theme_scan(db, "7717")
    assert bad["ok"] is False


def _block(html: str, title: str) -> str:
    parts = html.split(title, 1)
    if len(parts) < 2:
        raise AssertionError(title)
    rest = parts[1]
    if "<b>" in rest:
        rest = rest.split("<b>", 1)[0]
    return rest


def test_trigger_and_leader_same_price_live(tmp_path, monkeypatch):
    """觸發火車頭／火車頭對照同一檔同一個價（盤中同吃即時價，標「現」）。"""
    import biaoke_field_scan as bfs

    db = _seed_db(tmp_path)
    quote = {"close": 692.5, "high": 695.0, "low": 678.0, "date": "20261031", "update_time": "10:05:12"}
    monkeypatch.setattr(
        bfs, "_batch_live_quotes", lambda _db, sids: {"7717": dict(quote)} if "7717" in sids else {}
    )
    data = dongzhu_theme_scan(db, "太空AI", trigger_sid="7717")
    assert data["trigger"]["close"] == 692.5
    assert data["leader_refs"][0]["sid"] == "7717"
    assert data["leader_refs"][0]["close"] == 692.5
    assert data["trigger"]["px_basis"] == "live"
    html = dongzhu_theme_page(db, data)
    assert "現692.5" in _block(html, "觸發火車頭")
    bench = _block(html, "同族強勢標竿對照")
    assert "7717" not in bench
    assert "收680" not in html
    assert "盤中即時 10:05:12" in html


def test_trigger_and_leader_same_price_official(tmp_path, monkeypatch):
    import biaoke_field_scan as bfs

    db = _seed_db(tmp_path)
    monkeypatch.setattr(bfs, "_batch_live_quotes", lambda _db, sids: {})
    data = dongzhu_theme_scan(db, "太空AI", trigger_sid="7717")
    assert data["leader_refs"][0]["sid"] == "7717"
    assert data["px_basis"] == "official"
    html = dongzhu_theme_page(db, data)
    px = bfs._px(float(data["trigger"]["close"]))
    assert f"收{px}" in _block(html, "觸發火車頭")
    assert "7717" not in _block(html, "同族強勢標竿對照")


def test_live_bar_appends_after_official_day():
    from biaoke_field_scan import _apply_live_to_rows

    rows = [("20261208", 10.0, 9.0, 9.5, 100.0), ("20261209", 11.0, 9.5, 10.0, 120.0)]
    out = _apply_live_to_rows(rows, {"close": 10.5, "date": "20261210"})
    assert out[:2] == rows and out[-1][0] == "20261210" and out[-1][3] == 10.5
    same = _apply_live_to_rows(rows, {"close": 10.2, "date": "2026-12-09"})
    assert len(same) == 2 and same[-1][3] == 10.2
