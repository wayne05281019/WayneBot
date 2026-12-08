#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""匯入 data/seed_tags.yaml → taxonomy_tags + stock_tag_mapping（人工鎖定）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import get_db_path
from theme_taxonomy import import_seed_tags, sync_stocks_from_universe


def main() -> int:
    ap = argparse.ArgumentParser(description="Import seed_tags.yaml as manual overrides")
    ap.add_argument("--db", default="")
    ap.add_argument("--seed", default="", help="path to seed_tags.yaml")
    ap.add_argument("--skip-sync", action="store_true", help="do not sync universe first")
    args = ap.parse_args()
    db = args.db.strip() or get_db_path()
    seed = Path(args.seed) if args.seed.strip() else None
    if not args.skip_sync:
        sync_stocks_from_universe(db)
    out = import_seed_tags(db, seed_path=seed, ensure_stocks=False)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
