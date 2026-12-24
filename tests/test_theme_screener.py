# -*- coding: utf-8 -*-
"""38 CONCEPT 看板＋奇兵選股 API 單元測試（記憶體庫）。"""
from __future__ import annotations

import json
import sqlite3
import threading
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

import main
from theme_concepts import (
    CONCEPTS,
    apply_concept_overlays,
    ensure_concept_tags,
    list_concepts,
    run_preset,
    screen_stocks,
)
from theme_taxonomy import (
    SRC_AGENT,
    SRC_SEED,
    TAG_CORE,
    ensure_tag,
    ensure_theme_taxonomy_tables,
    upsert_mapping,
)


def _mem_db(tmp_path: Path) -> str:
    db = str(tmp_path / "t.db")
    ensure_theme_taxonomy_tables(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    stocks = [
        ("7717", "萊德光電-KY", "EMERGING", 248315180, "光電", "星間雷射通訊模組"),
        ("2454", "聯發科", "TWSE", 15967000000, "半導體", "旗艦SoC與ASIC平台"),
        ("3443", "創意", "TWSE", 1340119110, "半導體", "ASIC設計服務與HBM介面IP"),
        ("2313", "華通", "TWSE", 12338205890, "電子", "高階PCB與HDI主板"),
        ("3661", "世芯-KY", "TWSE", 740000000, "半導體", "先進製程ASIC設計服務"),
        ("4587", "寶元數控", "EMERGING", 330000000, "電機", "CNC數控與工業機器人控制"),
        ("1234", "測試食", "TWSE", 500000000, "食品", "連鎖餐飲本業"),
    ]
    for s in stocks:
        conn.execute(
            "INSERT INTO stocks(stock_id,name,market,capital_twd,official_industry,business_summary,updated_at) "
            "VALUES (?,?,?,?,?,?,datetime('now'))",
            s,
        )
    # CORE tags
    pairs = [
        ("7717", "01_太空AI與低軌衛星", "星間雷射與高頻射頻核心", "A", SRC_SEED),
        ("2454", "04_AI雲端伺服器與高算力硬體", "晶片代工與ASIC矽智財", "A", SRC_SEED),
        ("3443", "04_AI雲端伺服器與高算力硬體", "晶片代工與ASIC矽智財", "A", SRC_SEED),
        ("3661", "04_AI雲端伺服器與高算力硬體", "晶片代工與ASIC矽智財", "A", SRC_SEED),
        ("2313", "04_AI雲端伺服器與高算力硬體", "AI高階PCB_CCL與玻纖布材料", "A", SRC_AGENT),
        ("4587", "02_機器人與實體AI", "機器人大腦_邊緣AI與工業電腦IPC", "A", SRC_AGENT),
        ("1234", "12_傳統與內需服務", "傳統內需_食品餐飲", "C", SRC_AGENT),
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
          volume INTEGER, PRIMARY KEY(date, stock_id)
        )
        """
    )
    for sid, name, mkt, close in (
        ("3443", "創意", "TWSE", 6460),
        ("2454", "聯發科", "TWSE", 1200),
        ("7717", "萊德光電-KY", "EMERGING", 660),
        ("4587", "寶元數控", "EMERGING", 85),
        ("2313", "華通", "TWSE", 95),
        ("3661", "世芯-KY", "TWSE", 3200),
    ):
        conn.execute(
            "INSERT OR REPLACE INTO daily_quotes(date,stock_id,stock_name,market,close) VALUES (?,?,?,?,?)",
            ("20261207", sid, name, mkt, close),
        )
    conn.commit()
    conn.close()
    return db


def test_concept_count_and_benchmarks(tmp_path):
    db = _mem_db(tmp_path)
    ensure_concept_tags(db)
    assert len(CONCEPTS) == 38
    stats = apply_concept_overlays(db)
    assert stats["seed_n"] == 4  # four SEED rows in fixture
    concepts = list_concepts(db)
    assert len(concepts) == 38
    assert all(c["total"] >= 0 for c in concepts)

    rows = screen_stocks(db, concept_codes=["CONCEPT_ASIC_IP"], limit=50)
    ids = {r["stock_id"] for r in rows}
    assert "2454" in ids and "3443" in ids

    # 創意不得掛 CoWoS
    cow = screen_stocks(db, concept_codes=["CONCEPT_COWOS_FOPLP"], limit=50)
    assert all(r["stock_id"] != "3443" for r in cow)

    mtk = next(r for r in screen_stocks(db, keyword="2454", limit=5) if r["stock_id"] == "2454")
    codes = {c["code"] for c in mtk["concepts"]}
    assert "CONCEPT_FLAGSHIP_SOC_AIPC" in codes
    assert "CONCEPT_ASIC_IP" in codes

    gems = run_preset(db, "space_ai")
    assert any(r["stock_id"] == "7717" for r in gems)
    # 嚴格股本：華通 123 億不得進太空 AI 奇兵（即便概念命中）
    assert all(r["stock_id"] != "2313" for r in gems)

    # 市值：創意股本小但市值極大，火車頭池應能撈到
    flags = run_preset(db, "flagship")
    assert any(r["stock_id"] == "3443" for r in flags)

    # ABF 嚴格允許名單：只掛載板本業
    from theme_concepts import CONCEPT_ALLOWLIST

    abf = screen_stocks(db, concept_codes=["CONCEPT_ABF_BT"], limit=50)
    assert all(r["stock_id"] in CONCEPT_ALLOWLIST["CONCEPT_ABF_BT"] for r in abf)


def test_screener_http_endpoints(tmp_path, monkeypatch):
    db = _mem_db(tmp_path)
    apply_concept_overlays(db)
    monkeypatch.setattr("config.get_db_path", lambda: db)
    monkeypatch.setenv("WAYNE_OPS_SECRET", "test-ops-secret")

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), main.HealthHandler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    host, port = httpd.server_address
    try:
        conn = HTTPConnection(host, port, timeout=10)
        conn.request("GET", "/api/screener/concepts")
        resp = conn.getresponse()
        body = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200 and body.get("ok") is True
        assert len(body.get("warzones") or []) == 6

        conn.request("GET", "/api/screener/stocks?preset=space_ai&limit=20")
        resp = conn.getresponse()
        body = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200 and body.get("ok") is True

        conn.request("GET", "/screener")
        resp = conn.getresponse()
        html = resp.read().decode("utf-8")
        assert resp.status == 200 and "奇兵多標籤選股" in html

        payload = json.dumps(
            {
                "stock_id": "7717",
                "concepts": [
                    {
                        "code": "CONCEPT_SPACE_AI",
                        "purity": "A",
                        "rationale": "測試覆寫星間雷射本業",
                    }
                ],
            }
        ).encode("utf-8")
        conn.request(
            "POST",
            "/api/screener/override",
            body=payload,
            headers={
                "Content-Type": "application/json",
                "Content-Length": str(len(payload)),
                "X-Wayne-Ops-Secret": "test-ops-secret",
            },
        )
        resp = conn.getresponse()
        body = json.loads(resp.read().decode("utf-8"))
        assert resp.status == 200 and body.get("ok") is True
    finally:
        httpd.shutdown()
