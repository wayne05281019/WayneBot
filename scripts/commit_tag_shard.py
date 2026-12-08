#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""單分片入庫（僅主控呼叫）。禁覆蓋 SEED／manual。"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import get_db_path  # noqa: E402
from theme_taxonomy import (  # noqa: E402
    SRC_AGENT,
    SRC_NEEDS,
    SRC_SEED,
    TAG_CORE,
    _connect,
    _now_iso,
    ensure_tag,
    upsert_mapping,
)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shard", required=True, help="shard_03 / orphan_01")
    args = ap.parse_args()
    stem = args.shard.strip()
    if stem.isdigit():
        stem = f"shard_{int(stem):02d}"
    base = ROOT / "tmp" / "shards"
    final_path = base / f"{stem}_final.json"
    audit_path = base / f"{stem}_audit.json"
    if not final_path.is_file():
        print(f"MISSING {final_path}")
        return 2
    final = json.loads(final_path.read_text(encoding="utf-8"))
    items = final.get("items") if isinstance(final, dict) else final
    conn = _connect(get_db_path())
    seed_before = conn.execute(
        "SELECT COUNT(*) FROM stock_tag_mapping WHERE source=?", (SRC_SEED,)
    ).fetchone()[0]
    applied = 0
    for e in items:
        sid = str(e["stock_id"])
        prot = conn.execute(
            """SELECT 1 FROM stock_tag_mapping
                WHERE stock_id=? AND (source=? OR is_manual_override=1) LIMIT 1""",
            (sid, SRC_SEED),
        ).fetchone()
        if prot:
            print("SKIP_PROTECTED", sid)
            continue
        exists = conn.execute(
            "SELECT 1 FROM stock_tag_mapping WHERE stock_id=? LIMIT 1", (sid,)
        ).fetchone()
        if exists:
            print("SKIP_EXISTS", sid)
            continue
        src = str(e.get("source") or SRC_AGENT)
        if src not in (SRC_AGENT, SRC_NEEDS):
            src = SRC_AGENT
        conn.execute(
            """DELETE FROM stock_tag_mapping
                WHERE stock_id=? AND source!=? AND IFNULL(is_manual_override,0)=0""",
            (sid, SRC_SEED),
        )
        tid = ensure_tag(conn, major_sector=e["major"], sub_sector=e["sub"], tag_type=TAG_CORE)
        upsert_mapping(
            conn,
            stock_id=sid,
            tag_id=tid,
            purity_grade=e["grade"],
            is_primary=True,
            is_manual_override=False,
            rationale=e["rat"],
            source=src,
        )
        for c in e.get("cross") or []:
            cid = ensure_tag(conn, major_sector=c[0], sub_sector=c[1], tag_type=TAG_CORE)
            upsert_mapping(
                conn,
                stock_id=sid,
                tag_id=cid,
                purity_grade=c[2],
                is_primary=False,
                is_manual_override=False,
                rationale=c[3],
                source=src,
            )
        conn.execute(
            """INSERT INTO theme_tag_batch_progress(stock_id,last_tagged_at,last_source,last_ok,note)
               VALUES (?,?,?,?,?)
               ON CONFLICT(stock_id) DO UPDATE SET
                 last_tagged_at=excluded.last_tagged_at,
                 last_source=excluded.last_source,
                 last_ok=1,
                 note=excluded.note""",
            (sid, _now_iso(), src, 1, f"committed_{stem}"),
        )
        applied += 1
    conn.commit()
    seed_after = conn.execute(
        "SELECT COUNT(*) FROM stock_tag_mapping WHERE source=?", (SRC_SEED,)
    ).fetchone()[0]
    if seed_before != seed_after:
        print(f"SEED_CHANGED {seed_before}->{seed_after}")
        return 3
    # archive audit
    logs = ROOT / "logs"
    logs.mkdir(exist_ok=True)
    docs = ROOT / "docs" / "expert_notes" / "產業鏈"
    docs.mkdir(parents=True, exist_ok=True)
    if audit_path.is_file():
        shutil.copy(audit_path, logs / f"audit_{stem}.json")
        shutil.copy(audit_path, docs / f"audit_{stem}.json")
    shutil.copy(final_path, docs / f"final_{stem}.json")
    tagged = conn.execute("SELECT COUNT(DISTINCT stock_id) FROM stock_tag_mapping").fetchone()[0]
    n = conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0]
    print(json.dumps({"applied": applied, "seed": seed_after, "tagged": tagged, "total": n}, ensure_ascii=False))
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
