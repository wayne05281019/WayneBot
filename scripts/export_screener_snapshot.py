#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""匯出本機全量選股快照 → data/screener_full_snapshot.json.gz（版控）。"""
from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import get_db_path  # noqa: E402
from theme_concepts import TAG_CONCEPT, ensure_concept_tags  # noqa: E402
from theme_taxonomy import TAG_CORE, _connect, ensure_theme_taxonomy_tables  # noqa: E402

# 主路徑 assets/（Render data/ 永久碟不會蓋住）；並鏡像一份到 data/ 方便本機
OUT_PATH = ROOT / "assets" / "screener_full_snapshot.json.gz"
OUT_PATH_MIRROR = ROOT / "data" / "screener_full_snapshot.json.gz"
TP = ZoneInfo("Asia/Taipei")


def _iso_taipei() -> str:
    return datetime.now(TP).strftime("%Y-%m-%dT%H:%M:%S%z")


def build_snapshot(db_path: str | None = None) -> Dict[str, Any]:
    db = db_path or get_db_path()
    ensure_theme_taxonomy_tables(db)
    ensure_concept_tags(db)
    conn = _connect(db)
    try:
        stocks: List[Dict[str, Any]] = []
        for r in conn.execute(
            """
            SELECT stock_id, name, market, capital_twd, latest_close, market_cap_billion,
                   business_summary, official_industry
              FROM stocks ORDER BY stock_id
            """
        ):
            stocks.append(
                {
                    "stock_id": r["stock_id"],
                    "name": r["name"] or "",
                    "market": r["market"],
                    "capital_twd": r["capital_twd"],
                    "latest_close": r["latest_close"],
                    "market_cap_billion": r["market_cap_billion"],
                    "business_summary": r["business_summary"] or "",
                    "official_industry": r["official_industry"] or "",
                }
            )

        taxonomy_tags: List[Dict[str, Any]] = []
        for r in conn.execute(
            """
            SELECT tag_id, major_sector, sub_sector, tag_type, concept_code,
                   concept_group, display_order
              FROM taxonomy_tags
             ORDER BY CASE WHEN tag_type='CORE_CHAIN' THEN 0 ELSE 1 END,
                      IFNULL(display_order, 999), tag_id
            """
        ):
            taxonomy_tags.append(
                {
                    "tag_id": int(r["tag_id"]),
                    "major_sector": r["major_sector"],
                    "sub_sector": r["sub_sector"],
                    "tag_type": r["tag_type"],
                    "concept_code": r["concept_code"],
                    "concept_group": r["concept_group"],
                    "display_order": r["display_order"],
                }
            )

        mapping: List[Dict[str, Any]] = []
        for r in conn.execute(
            """
            SELECT m.stock_id, t.major_sector, t.sub_sector, t.tag_type, t.concept_code,
                   m.purity_grade, m.is_primary, m.is_manual_override, m.rationale, m.source
              FROM stock_tag_mapping m
              JOIN taxonomy_tags t ON t.tag_id=m.tag_id
             ORDER BY m.stock_id, t.tag_type, IFNULL(t.concept_code,''), t.sub_sector
            """
        ):
            mapping.append(
                {
                    "stock_id": r["stock_id"],
                    "major_sector": r["major_sector"],
                    "sub_sector": r["sub_sector"],
                    "tag_type": r["tag_type"],
                    "concept_code": r["concept_code"],
                    "purity_grade": r["purity_grade"],
                    "is_primary": int(r["is_primary"] or 0),
                    "is_manual_override": int(r["is_manual_override"] or 0),
                    "rationale": r["rationale"] or "",
                    "source": r["source"],
                }
            )
    finally:
        conn.close()

    payload = {
        "stocks": stocks,
        "taxonomy_tags": taxonomy_tags,
        "stock_tag_mapping": mapping,
        "exported_at": _iso_taipei(),
        "stock_count": len(stocks),
        "mapping_count": len(mapping),
        "core_tag_count": sum(1 for t in taxonomy_tags if t["tag_type"] == TAG_CORE),
        "concept_tag_count": sum(1 for t in taxonomy_tags if t["tag_type"] == TAG_CONCEPT),
    }
    # 版本雜湊不含 exported_at，避免無內容變更也抖動
    durable = {
        "stocks": stocks,
        "taxonomy_tags": taxonomy_tags,
        "stock_tag_mapping": mapping,
    }
    raw = json.dumps(durable, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    payload["snapshot_version"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return payload


def export(db_path: str | None = None, out_path: Path | None = None) -> Dict[str, Any]:
    path = out_path or OUT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    snap = build_snapshot(db_path)
    blob = json.dumps(snap, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with gzip.open(path, "wb", compresslevel=9) as f:
        f.write(blob)
    mirror = None
    if path.resolve() != OUT_PATH_MIRROR.resolve():
        try:
            OUT_PATH_MIRROR.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(OUT_PATH_MIRROR, "wb", compresslevel=9) as f:
                f.write(blob)
            mirror = str(OUT_PATH_MIRROR.relative_to(ROOT))
        except OSError:
            mirror = None
    return {
        "ok": True,
        "path": str(path.relative_to(ROOT)),
        "mirror": mirror,
        "bytes": path.stat().st_size,
        "snapshot_version": snap["snapshot_version"],
        "stock_count": snap["stock_count"],
        "mapping_count": snap["mapping_count"],
        "exported_at": snap["exported_at"],
    }


def main() -> int:
    out = export()
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if out.get("stock_count", 0) < 2300:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
