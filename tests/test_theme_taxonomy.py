# -*- coding: utf-8 -*-
"""多標籤產業鏈：schema／種子／人工保護／查詢。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from theme_taxonomy import (
    PURITY_A,
    SRC_HEURISTIC,
    SRC_LLM,
    SRC_SEED,
    apply_heuristic_batch,
    ensure_theme_taxonomy_tables,
    import_seed_tags,
    list_taxonomy,
    manual_override_tag,
    query_stocks_by_theme,
    run_batch_auto_tagger,
    sync_stocks_from_universe,
    upsert_mapping,
    upsert_stock,
    _validate_llm_batch_payload,
    ensure_tag,
)


@pytest.fixture()
def db(tmp_path: Path) -> str:
    path = str(tmp_path / "theme.db")
    ensure_theme_taxonomy_tables(path)
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE stock_universe (
          stock_id TEXT PRIMARY KEY,
          stock_name TEXT,
          market_type TEXT,
          asset_type TEXT,
          industry TEXT,
          is_active INTEGER,
          updated_at TEXT
        );
        """
    )
    rows = [
        ("7717", "萊德光電-KY", "TWO", "STOCK", "電子", 1),
        ("2313", "華通", "TW", "STOCK", "電子", 1),
        ("1234", "黑松", "TW", "STOCK", "食品工業", 1),
        ("0050", "元大台灣50", "TW", "ETF", "ETF", 1),
    ]
    conn.executemany(
        "INSERT INTO stock_universe VALUES (?,?,?,?,?,?,datetime('now'))",
        rows,
    )
    conn.commit()
    conn.close()
    return path


def test_sync_and_seed_manual_lock(db: str, tmp_path: Path):
    seed = tmp_path / "seed.yaml"
    seed.write_text(
        """
version: "test"
taxonomy:
  - major_sector: "01_太空AI與低軌衛星"
    tag_type: CORE_CHAIN
    sub_sectors:
      - sub_sector: "星間雷射與高頻射頻核心"
        stocks:
          - stock_id: "7717"
            name: "萊德光電-KY"
            purity_grade: A
            rationale: "雷射核心"
            is_primary: true
  - major_sector: "12_傳統與內需服務"
    tag_type: CORE_CHAIN
    sub_sectors:
      - sub_sector: "傳統內需_食品餐飲"
        stocks: []
""",
        encoding="utf-8",
    )
    st = sync_stocks_from_universe(db)
    assert st["upserted"] >= 3
    # ETF 應被略過或未進 stocks（asset_type ETF）
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM stocks WHERE stock_id='0050'").fetchone()[0] == 0
    conn.close()

    out = import_seed_tags(db, seed_path=seed, ensure_stocks=False)
    assert out["maps_applied"] >= 1
    rows = query_stocks_by_theme(db, major_sector="01_太空AI與低軌衛星")
    assert any(r["stock_id"] == "7717" and r["is_manual_override"] == 1 for r in rows)

    # LLM／啟發式不可覆蓋人工
    conn = sqlite3.connect(db)
    tag_id = conn.execute("SELECT tag_id FROM taxonomy_tags LIMIT 1").fetchone()[0]
    # 另開一個標籤
    from theme_taxonomy import ensure_tag, TAG_CORE

    other = ensure_tag(
        conn,
        major_sector="12_傳統與內需服務",
        sub_sector="傳統內需_食品餐飲",
        tag_type=TAG_CORE,
    )
    rc = upsert_mapping(
        conn,
        stock_id="7717",
        tag_id=other,
        purity_grade="A",
        is_primary=True,
        is_manual_override=False,
        rationale="假覆蓋",
        source=SRC_LLM,
    )
    # 對同一 (stock, tag) 若非人工列可寫；但刪除非人工後再寫主標時 apply_heuristic 會跳過整檔
    assert rc in ("applied", "skipped_manual")
    conn.commit()
    conn.close()

    h = apply_heuristic_batch(
        db,
        [{"stock_id": "7717", "official_industry": "食品工業"}],
    )
    assert h["protected"] >= 1
    # 人工主標仍在
    rows2 = query_stocks_by_theme(db, sub_sector="星間雷射與高頻射頻核心")
    assert any(r["stock_id"] == "7717" and int(r["is_manual_override"]) == 1 for r in rows2)


def test_heuristic_traditional_not_ai(db: str):
    sync_stocks_from_universe(db)
    # 先建傳統面
    conn = sqlite3.connect(db)
    ensure_theme_taxonomy_tables(db)
    ensure_tag(
        conn,
        major_sector="12_傳統與內需服務",
        sub_sector="傳統內需_食品餐飲",
        tag_type="CORE_CHAIN",
    )
    ensure_tag(
        conn,
        major_sector="12_傳統與內需服務",
        sub_sector="傳產其他_未歸屬科技鏈",
        tag_type="CORE_CHAIN",
    )
    conn.commit()
    conn.close()
    st = apply_heuristic_batch(
        db,
        [{"stock_id": "1234", "official_industry": "食品工業"}],
    )
    assert st["applied"] == 1
    rows = [
        r
        for r in query_stocks_by_theme(db, major_sector="12_傳統與內需服務")
        if r["stock_id"] == "1234"
    ]
    assert rows and rows[0]["sub_sector"] == "傳統內需_食品餐飲"
    assert "太空" not in rows[0]["major_sector"]


def test_llm_payload_rejects_invented_theme():
    allowed = {("01_太空AI與低軌衛星", "星間雷射與高頻射頻核心")}
    payload = {
        "results": [
            {
                "stock_id": "7717",
                "primary": {
                    "major_sector": "99_亂造",
                    "sub_sector": "不存在",
                    "purity_grade": "A",
                    "rationale": "x",
                },
                "cross_tags": [],
            },
            {
                "stock_id": "2313",
                "primary": {
                    "major_sector": "01_太空AI與低軌衛星",
                    "sub_sector": "星間雷射與高頻射頻核心",
                    "purity_grade": "B",
                    "rationale": "ok",
                },
                "cross_tags": [
                    {
                        "major_sector": "99_亂造",
                        "sub_sector": "x",
                        "purity_grade": "C",
                    }
                ],
                "suggested_new_theme": "量子傳感",
            },
        ]
    }
    out = _validate_llm_batch_payload(payload, allowed)
    assert len(out) == 1
    assert out[0]["stock_id"] == "2313"
    assert out[0]["cross_tags"] == []
    assert out[0]["suggested_new_theme"] == "量子傳感"


def test_manual_pin_and_query_capital(db: str):
    sync_stocks_from_universe(db)
    conn = sqlite3.connect(db)
    ensure_tag(
        conn,
        major_sector="02_機器人與實體AI",
        sub_sector="機器人大腦_邊緣AI與工業電腦IPC",
        tag_type="CORE_CHAIN",
    )
    upsert_stock(
        conn,
        stock_id="2313",
        name="華通",
        market="TWSE",
        capital_twd=8_000_000_000,
        official_industry="電子",
    )
    conn.commit()
    conn.close()
    pin = manual_override_tag(
        db,
        stock_id="2313",
        major_sector="02_機器人與實體AI",
        sub_sector="機器人大腦_邊緣AI與工業電腦IPC",
        purity_grade=PURITY_A,
        rationale="人工釘選測試",
    )
    assert pin["ok"] is True
    rows = query_stocks_by_theme(
        db,
        major_sector="02_機器人與實體AI",
        purity_grades=["A"],
        max_capital_billion=10,
        markets=["TWSE"],
    )
    assert any(r["stock_id"] == "2313" for r in rows)


def test_batch_dry_run_limit(db: str, tmp_path: Path):
    seed = tmp_path / "seed.yaml"
    seed.write_text(
        """
taxonomy:
  - major_sector: "12_傳統與內需服務"
    tag_type: CORE_CHAIN
    sub_sectors:
      - sub_sector: "傳產其他_未歸屬科技鏈"
        stocks: []
      - sub_sector: "傳統內需_食品餐飲"
        stocks: []
""",
        encoding="utf-8",
    )
    sync_stocks_from_universe(db)
    import_seed_tags(db, seed_path=seed, ensure_stocks=False)
    out = run_batch_auto_tagger(db, limit=50, dry_run=True)
    assert out["todo"] >= 1
    assert out["mode"] in ("heuristic", "llm")


def test_safety_bucket_tags_exist(db: str):
    from theme_taxonomy import ensure_safety_bucket_tags, list_taxonomy, SAFETY_BUCKET_TAGS

    ensure_safety_bucket_tags(db)
    subs = {t.sub_sector for t in list_taxonomy(db)}
    for _, sub in SAFETY_BUCKET_TAGS:
        assert sub in subs


def test_agent_llm_import_skips_manual(db: str, tmp_path):
    from theme_taxonomy import sync_stocks_from_universe, import_seed_tags, SRC_SEED
    from scripts.import_agent_tags import import_rows
    # minimal seed lock 7717
    seed = tmp_path / "s.yaml"
    seed.write_text(
        """
taxonomy:
  - major_sector: "01_太空AI與低軌衛星"
    tag_type: CORE_CHAIN
    sub_sectors:
      - sub_sector: "星間雷射與高頻射頻核心"
        stocks:
          - stock_id: "7717"
            name: "萊德光電-KY"
            purity_grade: A
            rationale: "seed"
            is_primary: true
  - major_sector: "12_傳統與內需服務"
    tag_type: CORE_CHAIN
    sub_sectors:
      - sub_sector: "傳統內需_食品餐飲"
        stocks: []
""",
        encoding="utf-8",
    )
    sync_stocks_from_universe(db)
    import_seed_tags(db, seed_path=seed, ensure_stocks=False)
    st = import_rows(
        db,
        [
            {
                "stock_id": "7717",
                "major_sector": "12_傳統與內需服務",
                "sub_sector": "傳統內需_食品餐飲",
                "purity_grade": "A",
                "rationale": "should skip",
            },
            {
                "stock_id": "1234",
                "name": "黑松",
                "market": "TWSE",
                "major_sector": "12_傳統與內需服務",
                "sub_sector": "傳統內需_食品餐飲",
                "purity_grade": "A",
                "rationale": "飲料本業",
            },
        ],
    )
    assert st["skipped_manual"] >= 1
    assert st["applied"] >= 1
