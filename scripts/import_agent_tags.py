#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""匯入 Agent／人工批次貼標 JSON／CSV → stock_tag_mapping（source=AGENT_LLM）。

不覆蓋 is_manual_override=true。支援斷點：同一 stock_id 已有 AGENT_LLM 且 --skip-existing 則跳過。
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import get_db_path
from theme_taxonomy import (
    SRC_AGENT,
    ensure_tag,
    ensure_theme_taxonomy_tables,
    upsert_mapping,
    upsert_stock,
    _connect,
    _now_iso,
    TAG_CORE,
)


def _load_rows(path: Path) -> List[Dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        data = json.loads(text)
        if isinstance(data, dict) and "rows" in data:
            data = data["rows"]
        if not isinstance(data, list):
            raise SystemExit("JSON must be a list or {rows: [...]}")
        return data
    # CSV
    rows: List[Dict[str, Any]] = []
    with path.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            rows.append(dict(r))
    return rows


def _parse_cross(raw: Any) -> List[Dict[str, Any]]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, list):
        return raw
    s = str(raw).strip()
    if not s:
        return []
    if s.startswith("["):
        return json.loads(s)
    # major/sub|grade|rationale;major/sub|grade|rationale
    out = []
    for part in s.split(";"):
        part = part.strip()
        if not part:
            continue
        bits = part.split("|")
        maj_sub = bits[0]
        if "/" not in maj_sub:
            continue
        major, sub = maj_sub.split("/", 1)
        out.append(
            {
                "major_sector": major.strip(),
                "sub_sector": sub.strip(),
                "purity_grade": (bits[1].strip() if len(bits) > 1 else "C"),
                "rationale": (bits[2].strip() if len(bits) > 2 else ""),
            }
        )
    return out


def import_rows(
    db_path: str,
    rows: List[Dict[str, Any]],
    *,
    skip_existing: bool = False,
    source: str = SRC_AGENT,
) -> Dict[str, int]:
    ensure_theme_taxonomy_tables(db_path)
    stats = {
        "rows": len(rows),
        "applied": 0,
        "cross_applied": 0,
        "skipped_manual": 0,
        "skipped_existing": 0,
        "errors": 0,
    }
    conn = _connect(db_path)
    try:
        for row in rows:
            sid = str(row.get("stock_id") or "").strip()
            if not sid:
                stats["errors"] += 1
                continue
            # 確保 stocks 列
            if not conn.execute("SELECT 1 FROM stocks WHERE stock_id=?", (sid,)).fetchone():
                upsert_stock(
                    conn,
                    stock_id=sid,
                    name=str(row.get("name") or sid),
                    market=str(row.get("market") or "TWSE"),
                    official_industry=str(row.get("official_industry") or "") or None,
                    business_summary=str(row.get("business_summary") or "") or None,
                )
            # 人工鎖整檔保護
            man = conn.execute(
                "SELECT 1 FROM stock_tag_mapping WHERE stock_id=? AND is_manual_override=1 LIMIT 1",
                (sid,),
            ).fetchone()
            if man:
                stats["skipped_manual"] += 1
                continue
            if skip_existing:
                ex = conn.execute(
                    "SELECT 1 FROM stock_tag_mapping WHERE stock_id=? AND source=? LIMIT 1",
                    (sid, source),
                ).fetchone()
                if ex:
                    stats["skipped_existing"] += 1
                    continue

            major = str(row.get("major_sector") or row.get("major") or "").strip()
            sub = str(row.get("sub_sector") or row.get("sub") or "").strip()
            if not major or not sub:
                stats["errors"] += 1
                continue
            grade = str(row.get("purity_grade") or row.get("grade") or "B").strip().upper()
            rationale = str(row.get("rationale") or "").strip()
            tag_type = str(row.get("tag_type") or TAG_CORE).strip().upper() or TAG_CORE

            # 清同檔非人工舊標（重跑同批）
            conn.execute(
                "DELETE FROM stock_tag_mapping WHERE stock_id=? AND is_manual_override=0",
                (sid,),
            )
            tag_id = ensure_tag(
                conn, major_sector=major, sub_sector=sub, tag_type=tag_type
            )
            rc = upsert_mapping(
                conn,
                stock_id=sid,
                tag_id=tag_id,
                purity_grade=grade,
                is_primary=True,
                is_manual_override=False,
                rationale=rationale,
                source=source,
            )
            if rc != "applied":
                if rc == "skipped_manual":
                    stats["skipped_manual"] += 1
                else:
                    stats["errors"] += 1
                continue
            stats["applied"] += 1

            for c in _parse_cross(row.get("cross_tags") or row.get("cross") or []):
                cmaj = str(c.get("major_sector") or "").strip()
                csub = str(c.get("sub_sector") or "").strip()
                if not cmaj or not csub or (cmaj == major and csub == sub):
                    continue
                cid = ensure_tag(conn, major_sector=cmaj, sub_sector=csub, tag_type=TAG_CORE)
                crc = upsert_mapping(
                    conn,
                    stock_id=sid,
                    tag_id=cid,
                    purity_grade=str(c.get("purity_grade") or "C"),
                    is_primary=False,
                    is_manual_override=False,
                    rationale=str(c.get("rationale") or ""),
                    source=source,
                )
                if crc == "applied":
                    stats["cross_applied"] += 1

            conn.execute(
                """
                INSERT INTO theme_tag_batch_progress(stock_id, last_tagged_at, last_source, last_ok, note)
                VALUES (?,?,?,?,?)
                ON CONFLICT(stock_id) DO UPDATE SET
                  last_tagged_at=excluded.last_tagged_at,
                  last_source=excluded.last_source,
                  last_ok=excluded.last_ok,
                  note=excluded.note
                """,
                (sid, _now_iso(), source, 1, "agent_batch"),
            )
        conn.commit()
    finally:
        conn.close()
    return stats


def main() -> int:
    ap = argparse.ArgumentParser(description="Import agent tag JSON/CSV")
    ap.add_argument("path", help="JSON or CSV path")
    ap.add_argument("--db", default="")
    ap.add_argument("--skip-existing", action="store_true")
    args = ap.parse_args()
    db = args.db.strip() or get_db_path()
    rows = _load_rows(Path(args.path))
    out = import_rows(db, rows, skip_existing=bool(args.skip_existing))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("errors", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
