#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""階段1：剩餘未貼標股票切分精標池／孤兒池，寫 pipeline_state.json。"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import get_db_path  # noqa: E402
from theme_taxonomy import NEEDS_WEB_CHECK, _connect  # noqa: E402

TAIPEI = ZoneInfo("Asia/Taipei")
SHARD_DIR = ROOT / "tmp" / "shards"
STATE_PATH = ROOT / "tmp" / "pipeline_state.json"
PRECISION_SIZE = 50
ORPHAN_SIZE = 40


def _now() -> str:
    return datetime.now(TAIPEI).isoformat(timespec="seconds")


def main() -> int:
    SHARD_DIR.mkdir(parents=True, exist_ok=True)
    conn = _connect(get_db_path())
    rows = conn.execute(
        """
        SELECT s.stock_id, s.name, s.market, s.official_industry,
               s.business_summary, s.capital_twd
          FROM stocks s
         WHERE NOT EXISTS (
               SELECT 1 FROM stock_tag_mapping m WHERE m.stock_id=s.stock_id
         )
         ORDER BY CASE s.market WHEN 'EMERGING' THEN 0 WHEN 'TPEX' THEN 1 ELSE 2 END,
                  s.stock_id
        """
    ).fetchall()
    precision: List[Dict[str, Any]] = []
    orphans: List[Dict[str, Any]] = []
    for r in rows:
        item = {
            "stock_id": r["stock_id"],
            "name": r["name"],
            "market": r["market"],
            "official_industry": r["official_industry"],
            "business_summary": r["business_summary"],
            "capital_twd": r["capital_twd"],
        }
        biz = (r["business_summary"] or "").strip()
        if not biz or biz == NEEDS_WEB_CHECK:
            orphans.append(item)
        else:
            precision.append(item)

    shards: List[Dict[str, Any]] = []
    # precision shards start at 03 (batch 1-2 done)
    idx = 3
    for i in range(0, len(precision), PRECISION_SIZE):
        chunk = precision[i : i + PRECISION_SIZE]
        name = f"shard_{idx:02d}"
        path = SHARD_DIR / f"{name}.json"
        path.write_text(json.dumps(chunk, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        shards.append(
            {
                "id": name,
                "kind": "precision",
                "path": str(path.relative_to(ROOT)),
                "n": len(chunk),
                "status": "PENDING",
                "gate_rounds": 0,
                "auditor_fixes": 0,
            }
        )
        idx += 1

    oidx = 1
    for i in range(0, len(orphans), ORPHAN_SIZE):
        chunk = orphans[i : i + ORPHAN_SIZE]
        name = f"orphan_{oidx:02d}"
        path = SHARD_DIR / f"{name}.json"
        path.write_text(json.dumps(chunk, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        shards.append(
            {
                "id": name,
                "kind": "orphan",
                "path": str(path.relative_to(ROOT)),
                "n": len(chunk),
                "status": "PENDING",
                "gate_rounds": 0,
                "auditor_fixes": 0,
            }
        )
        oidx += 1

    state = {
        "updated_at": _now(),
        "total_untagged_at_start": len(rows),
        "precision_n": len(precision),
        "orphan_n": len(orphans),
        "shards": shards,
        "stats": {
            "gate_fix_rounds_total": 0,
            "auditor_fixes_total": 0,
            "committed_shards": 0,
        },
    }
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "untagged": len(rows),
                "precision": len(precision),
                "orphan": len(orphans),
                "shards": len(shards),
                "precision_shards": sum(1 for s in shards if s["kind"] == "precision"),
                "orphan_shards": sum(1 for s in shards if s["kind"] == "orphan"),
                "state": str(STATE_PATH),
            },
            ensure_ascii=False,
        )
    )
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
