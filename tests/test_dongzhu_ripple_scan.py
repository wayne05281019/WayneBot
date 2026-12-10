# -*- coding: utf-8 -*-
"""洞燭雙向雷達：以股帶族（3491）＋打族群名＋rel callback 資料路徑。"""
from __future__ import annotations

import sqlite3

import pytest
from datetime import date, timedelta
from pathlib import Path

from biaoke_field_scan import dongzhu_theme_page, dongzhu_theme_scan
from theme_concepts import apply_concept_overlays, ensure_concept_tags
from theme_consensus import concepts_for_stock, resolve_concept_theme
from theme_taxonomy import (
    SRC_AGENT,
    SRC_MANUAL,
    SRC_SEED,
    TAG_CONCEPT,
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


def _seed(tmp_path: Path) -> str:
    db = str(tmp_path / "ripple.db")
    ensure_theme_taxonomy_tables(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    stocks = [
        ("3491", "昇達科", "TPEX", 1_200_000_000, "通信", "衛星通訊與低軌射頻模組", 188.0, 225.0),
        ("7717", "萊德光電-KY", "EMERGING", 248_315_180, "光電", "星間雷射通訊模組", 66.0, 16.0),
        ("4587", "寶元數控", "EMERGING", 330_000_000, "電機", "工業機器人控制", 85.0, 28.0),
        ("2317", "鴻海", "TWSE", 138_629_000_000, "電子", "電子代工", 180.0, 24950.0),
        ("6640", "均華", "TPEX", 450_000_000, "電機", "半導體設備與機器人", 120.0, 54.0),
    ]
    for s in stocks:
        conn.execute(
            "INSERT INTO stocks(stock_id,name,market,capital_twd,official_industry,"
            "business_summary,latest_close,market_cap_billion,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,datetime('now'))",
            s,
        )
    # CORE → overlay 掛 SPACE / ROBOTICS
    for sid, maj, sub, pur, src in (
        ("3491", "01_太空AI與低軌衛星", "星間雷射與高頻射頻核心", "A", SRC_SEED),
        ("7717", "01_太空AI與低軌衛星", "星間雷射與高頻射頻核心", "A", SRC_SEED),
        ("4587", "02_機器人與實體AI", "機器人大腦_邊緣AI與工業電腦IPC", "A", SRC_AGENT),
        ("6640", "02_機器人與實體AI", "機器人大腦_邊緣AI與工業電腦IPC", "B", SRC_AGENT),
        ("2317", "02_機器人與實體AI", "人形機器人與自動化整合", "B", SRC_AGENT),
    ):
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
          date TEXT NOT NULL, stock_id TEXT NOT NULL,
          stock_name TEXT NOT NULL DEFAULT '', market TEXT NOT NULL DEFAULT '',
          open REAL, high REAL, low REAL, close REAL, volume INTEGER,
          foreign_net REAL DEFAULT 0, trust_net REAL DEFAULT 0, dealer_net REAL DEFAULT 0,
          PRIMARY KEY(date, stock_id)
        )
        """
    )
    base = {"3491": 180.0, "7717": 60.0, "4587": 80.0, "6640": 110.0, "2317": 170.0}
    start = date(2026, 9, 1)
    for i in range(60):
        day = (start + timedelta(days=i)).strftime("%Y%m%d")
        for sid, px0 in base.items():
            if i < 50:
                close = px0 * (1.0 + i * 0.003)
            else:
                peak = px0 * (1.0 + 49 * 0.003)
                close = peak * (1.0 - (i - 49) * 0.008)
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
                    close * 1.02,
                    close * 0.97,
                    close,
                    2000 + (400 if i >= 55 else 0),
                    80 if i >= 55 else 10,
                    20 if i >= 55 else 0,
                    0,
                ),
            )
    conn.commit()
    conn.close()
    ensure_concept_tags(db)
    apply_concept_overlays(db)
    # 保險：直接掛 CONCEPT_SPACE_AI 在 3491／7717（A）
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        ensure_concept_tags(db)
        row = conn.execute(
            "SELECT tag_id FROM taxonomy_tags WHERE concept_code=?",
            ("CONCEPT_SPACE_AI",),
        ).fetchone()
        assert row
        tid = int(row["tag_id"])
        for sid, pur in (("3491", "A"), ("7717", "A")):
            upsert_mapping(
                conn,
                stock_id=sid,
                tag_id=tid,
                purity_grade=pur,
                is_primary=True,
                is_manual_override=True,
                rationale="test space",
                source=SRC_MANUAL,
            )
        row2 = conn.execute(
            "SELECT tag_id FROM taxonomy_tags WHERE concept_code=?",
            ("CONCEPT_ROBOTICS",),
        ).fetchone()
        tid2 = int(row2["tag_id"])
        for sid, pur in (("4587", "A"), ("6640", "B"), ("2317", "B")):
            upsert_mapping(
                conn,
                stock_id=sid,
                tag_id=tid2,
                purity_grade=pur,
                is_primary=True,
                is_manual_override=True,
                rationale="test robot",
                source=SRC_MANUAL,
            )
        conn.commit()
    finally:
        conn.close()
    return db


def test_3491_ripple_to_space_ai_scouts(tmp_path):
    db = _seed(tmp_path)
    concepts = concepts_for_stock(db, "3491")
    assert concepts
    assert any(c["concept_code"] == "CONCEPT_SPACE_AI" for c in concepts)
    primary = concepts[0]["concept_code"]
    assert primary == "CONCEPT_SPACE_AI"

    data = dongzhu_theme_scan(db, primary, trigger_sid="3491")
    assert data["ok"] is True
    assert data["trigger_sid"] == "3491"
    assert data["theme"]["concept_code"] == "CONCEPT_SPACE_AI"
    leaders = [x["sid"] for x in data["leader_refs"]]
    assert leaders and leaders[0] == "3491"
    scouts = data["scout_picks"]
    scout_ids = [x["sid"] for x in scouts]
    assert "7717" in scout_ids
    assert "2317" not in scout_ids
    for row in scouts:
        assert row.get("capital_billion") is None or row["capital_billion"] <= 10.0
        assert row["sid"] != "3491"

    html = dongzhu_theme_page(db, data)
    assert "連動主題雷達" in html
    assert "3491" in html and "昇達科" in html
    assert "非買訊" in html


def test_robotics_theme_name_path(tmp_path):
    db = _seed(tmp_path)
    assert resolve_concept_theme(db, "機器人")["concept_code"] == "CONCEPT_ROBOTICS"
    data = dongzhu_theme_scan(db, "機器人")
    assert data["ok"]
    ids = [x["sid"] for x in data["scout_picks"]]
    assert "2317" not in ids
    assert any(s in ids for s in ("4587", "6640"))


def test_rel_callback_data_path_and_helpers(tmp_path):
    """rel:{sid} 資料路徑：concepts_for_stock → theme_scan（等同 callback 核心）。"""
    db = _seed(tmp_path)
    # 模擬 callback_data=rel:3491
    callback = "rel:3491"
    assert callback.startswith("rel:")
    sid = callback[4:]
    concepts = concepts_for_stock(db, sid)
    assert concepts[0]["concept_code"] == "CONCEPT_SPACE_AI"
    data = dongzhu_theme_scan(
        db, concepts[0]["concept_code"], trigger_sid=sid
    )
    assert data["ok"] and data["trigger"]["sid"] == "3491"
    assert any(x["sid"] == "7717" for x in data["scout_picks"])

    # dzt 切換格式
    dzt = f"dzt:CONCEPT_SPACE_AI:{sid}"
    parts = dzt[4:].split(":")
    assert parts[0] == "CONCEPT_SPACE_AI" and parts[-1] == "3491"


def test_hub_and_portfolio_have_rel_buttons():
    from bot_servers import WayneTelegramBot

    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    hub = bot._hub_keyboard("3491")
    hub_cbs = [b.callback_data for r in hub.inline_keyboard for b in r]
    assert "rel:3491" in hub_cbs
    assert "sf:3491" in hub_cbs

    port = bot._portfolio_keyboard(
        [{"stock_code": "3491", "stock_name": "昇達科"}]
    )
    port_cbs = [b.callback_data for r in port.inline_keyboard for b in r]
    assert "rel:3491" in port_cbs
    assert "sf:3491" in port_cbs


def test_intersection_concepts_space_ai(tmp_path):
    """昇達科＋萊德 → CONCEPT_SPACE_AI 交集（對齊口語『昇達科 IET 光聖』路徑）。"""
    from theme_consensus import intersection_concepts_for_stocks

    db = _seed(tmp_path)
    # 補 4971 IET／6442 光聖掛 SPACE_AI，模擬多股口語輸入
    conn = sqlite3.connect(db)
    try:
        for sid, name, cap in (
            ("4971", "IET-KY", 800_000_000),
            ("6442", "光聖", 900_000_000),
        ):
            conn.execute(
                "INSERT OR REPLACE INTO stocks(stock_id,name,market,capital_twd,"
                "official_industry,business_summary,latest_close,market_cap_billion,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,datetime('now'))",
                (sid, name, "TPEX", cap, "通信", "低軌", 100.0, 80.0),
            )
        conn.commit()
        row = conn.execute(
            "SELECT tag_id FROM taxonomy_tags WHERE concept_code=?",
            ("CONCEPT_SPACE_AI",),
        ).fetchone()
        tid = int(row[0])
        for sid in ("4971", "6442"):
            upsert_mapping(
                conn,
                stock_id=sid,
                tag_id=tid,
                purity_grade="A",
                is_primary=True,
                is_manual_override=True,
                rationale="test space peer",
                source=SRC_MANUAL,
            )
        conn.commit()
    finally:
        conn.close()

    inter = intersection_concepts_for_stocks(db, ["3491", "4971", "6442"])
    assert inter
    assert inter[0]["concept_code"] == "CONCEPT_SPACE_AI"
    assert int(inter[0]["hit_n"]) >= 3


def test_theme_scan_funnel_truncates_over_25(tmp_path, monkeypatch):
    db = _seed(tmp_path)
    # 灌 40 檔 SPACE_AI 成員
    conn = sqlite3.connect(db)
    try:
        row = conn.execute(
            "SELECT tag_id FROM taxonomy_tags WHERE concept_code=?",
            ("CONCEPT_SPACE_AI",),
        ).fetchone()
        tid = int(row[0])
        start = date(2026, 9, 1)
        for i in range(40):
            sid = f"9{i:03d}"
            conn.execute(
                "INSERT OR REPLACE INTO stocks(stock_id,name,market,capital_twd,"
                "official_industry,business_summary,latest_close,market_cap_billion,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,datetime('now'))",
                (sid, f"測{i}", "TPEX", 500_000_000, "光電", "測", 50.0, 25.0),
            )
            upsert_mapping(
                conn,
                stock_id=sid,
                tag_id=tid,
                purity_grade="B",
                is_primary=True,
                is_manual_override=True,
                rationale="funnel",
                source=SRC_MANUAL,
            )
            for j in range(40):
                day = (start + timedelta(days=j)).strftime("%Y%m%d")
                close = 50 + j * 0.1
                conn.execute(
                    "INSERT OR REPLACE INTO daily_quotes("
                    "date,stock_id,stock_name,market,open,high,low,close,volume,"
                    "foreign_net,trust_net,dealer_net) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (day, sid, sid, "TPEX", close, close * 1.01, close * 0.99, close, 1500, 0, 0, 0),
                )
        conn.commit()
    finally:
        conn.close()

    data = dongzhu_theme_scan(db, "CONCEPT_SPACE_AI", trigger_sid="3491")
    assert data["ok"]
    assert data["member_n"] > 25
    assert data.get("funnel_applied") is True
    assert int(data.get("funnel_n") or 0) == 25
    assert int(data.get("scored_n") or 0) <= 30  # 25 + trigger/leaders buffer
