# -*- coding: utf-8 -*-
"""全量選股快照匯出／同步單元測。"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

from theme_concepts import apply_concept_overlays, ensure_concept_tags, screen_stocks
from theme_snapshot import resolve_snapshot_path, sync_screener_snapshot
from theme_taxonomy import (
    SRC_HEURISTIC,
    SRC_MANUAL,
    TAG_CONCEPT,
    TAG_CORE,
    ensure_tag,
    ensure_theme_taxonomy_tables,
    upsert_mapping,
    upsert_stock,
)


def _mini_snapshot(tmp_path: Path) -> Path:
    """手寫迷你快照（2 檔＋1 CONCEPT）。"""
    snap = {
        "snapshot_version": "test-snap-v1",
        "stocks": [
            {
                "stock_id": "3037",
                "name": "欣興",
                "market": "TWSE",
                "capital_twd": 1000000000,
                "latest_close": 100.0,
                "market_cap_billion": 10.0,
                "business_summary": "ABF載板",
                "official_industry": "電子",
            },
            {
                "stock_id": "2317",
                "name": "鴻海",
                "market": "TWSE",
                "capital_twd": 140000000000,
                "latest_close": 200.0,
                "market_cap_billion": 28000.0,
                "business_summary": "電子代工",
                "official_industry": "電子",
            },
        ],
        "taxonomy_tags": [
            {
                "tag_id": 1,
                "major_sector": "04_AI雲端伺服器與高算力硬體",
                "sub_sector": "AI高階PCB_CCL與玻纖布材料",
                "tag_type": TAG_CORE,
                "concept_code": None,
                "concept_group": None,
                "display_order": None,
            },
            {
                "tag_id": 2,
                "major_sector": "CONCEPT",
                "sub_sector": "ABF 與 BT 載板",
                "tag_type": TAG_CONCEPT,
                "concept_code": "CONCEPT_ABF_BT",
                "concept_group": "戰區3",
                "display_order": 12,
            },
        ],
        "stock_tag_mapping": [
            {
                "stock_id": "3037",
                "major_sector": "04_AI雲端伺服器與高算力硬體",
                "sub_sector": "AI高階PCB_CCL與玻纖布材料",
                "tag_type": TAG_CORE,
                "concept_code": None,
                "purity_grade": "A",
                "is_primary": 1,
                "is_manual_override": 0,
                "rationale": "欣興｜載板",
                "source": SRC_HEURISTIC,
            },
            {
                "stock_id": "3037",
                "major_sector": "CONCEPT",
                "sub_sector": "ABF 與 BT 載板",
                "tag_type": TAG_CONCEPT,
                "concept_code": "CONCEPT_ABF_BT",
                "purity_grade": "B",
                "is_primary": 0,
                "is_manual_override": 0,
                "rationale": "ABF",
                "source": SRC_HEURISTIC,
            },
        ],
    }
    path = tmp_path / "mini.json.gz"
    with gzip.open(path, "wb") as f:
        f.write(json.dumps(snap, ensure_ascii=False).encode("utf-8"))
    return path


def test_sync_preserves_manual_override(tmp_path):
    db = str(tmp_path / "s.db")
    ensure_theme_taxonomy_tables(db)
    ensure_concept_tags(db)
    # 先寫一筆人工覆寫
    from theme_taxonomy import _connect

    conn = _connect(db)
    upsert_stock(conn, stock_id="3037", name="欣興", market="TWSE", capital_twd=1)
    tid = int(
        conn.execute(
            "SELECT tag_id FROM taxonomy_tags WHERE concept_code='CONCEPT_ABF_BT'"
        ).fetchone()[0]
    )
    upsert_mapping(
        conn,
        stock_id="3037",
        tag_id=tid,
        purity_grade="A",
        is_primary=False,
        is_manual_override=True,
        rationale="人工鎖定ABF",
        source=SRC_MANUAL,
    )
    conn.commit()
    conn.close()

    path = _mini_snapshot(tmp_path)
    out = sync_screener_snapshot(db, snapshot_path=path, force=True)
    assert out.get("ok") is True
    assert out.get("stocks") == 2

    conn = _connect(db)
    row = conn.execute(
        """
        SELECT m.purity_grade, m.is_manual_override, m.rationale, m.source
          FROM stock_tag_mapping m
          JOIN taxonomy_tags t ON t.tag_id=m.tag_id
         WHERE m.stock_id='3037' AND t.concept_code='CONCEPT_ABF_BT'
        """
    ).fetchone()
    conn.close()
    assert row is not None
    assert int(row[1]) == 1
    assert row[2] == "人工鎖定ABF"
    assert row[3] == SRC_MANUAL


def test_strict_capital_excludes_null_and_large(tmp_path):
    from theme_concepts import run_preset
    import sqlite3

    db = str(tmp_path / "c.db")
    ensure_theme_taxonomy_tables(db)
    ensure_concept_tags(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    for sid, name, cap, summary in (
        ("7717", "萊德光電-KY", 248315180, "星間雷射通訊模組"),
        ("2317", "鴻海", None, "機器人與電子代工"),
        ("9999", "測試大", 50000000000, "工業機器人"),
    ):
        conn.execute(
            "INSERT INTO stocks(stock_id,name,market,capital_twd,business_summary,latest_close,market_cap_billion,updated_at) "
            "VALUES (?,?,?,?,?,?,?,datetime('now'))",
            (sid, name, "TWSE" if sid != "7717" else "EMERGING", cap, summary, 10.0, 1.0),
        )
    conn.commit()
    conn.close()
    apply_concept_overlays(db)
    # 直接掛 ROBOTICS／SPACE 方便測股本閘
    from theme_taxonomy import _connect

    conn = _connect(db)
    for sid, code in (("7717", "CONCEPT_SPACE_AI"), ("2317", "CONCEPT_ROBOTICS"), ("9999", "CONCEPT_ROBOTICS")):
        row = conn.execute(
            "SELECT tag_id FROM taxonomy_tags WHERE concept_code=?", (code,)
        ).fetchone()
        upsert_mapping(
            conn,
            stock_id=sid,
            tag_id=int(row[0]),
            purity_grade="A",
            is_primary=False,
            is_manual_override=False,
            rationale="測",
            source=SRC_HEURISTIC,
        )
    conn.commit()
    conn.close()

    space = run_preset(db, "space_ai")
    assert any(r["stock_id"] == "7717" for r in space)
    robot = run_preset(db, "robotics")
    ids = {r["stock_id"] for r in robot}
    assert "2317" not in ids  # 缺股本
    assert "9999" not in ids  # 股本過大
