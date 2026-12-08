#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""建立 38 CONCEPT 看板並冪等掛載（直連＋細拆＋標竿）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import get_db_path  # noqa: E402
from theme_concepts import apply_concept_overlays, ensure_concept_tags  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--db", default="")
    args = ap.parse_args()
    db = args.db or get_db_path()
    ensure_concept_tags(db)
    stats = apply_concept_overlays(db, dry_run=args.dry_run)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    empty = [k for k, v in (stats.get("concepts") or {}).items() if int(v.get("n") or 0) == 0]
    if empty:
        print("WARN empty concepts:", empty, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
