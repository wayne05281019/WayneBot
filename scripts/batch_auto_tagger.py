#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全市場 LLM／啟發式批次貼標（斷點續傳；不覆寫 is_manual_override）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import get_db_path
from theme_taxonomy import run_batch_auto_tagger


def main() -> int:
    ap = argparse.ArgumentParser(description="Batch auto-tag remaining TW stocks")
    ap.add_argument("--db", default="")
    ap.add_argument("--limit", type=int, default=0, help="cap stocks (e.g. 50 dry test)")
    ap.add_argument("--stock", default="", help="comma stock_ids to retag")
    ap.add_argument("--market", default="", help="TWSE|TPEX|EMERGING")
    ap.add_argument("--batch-size", type=int, default=45)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    db = args.db.strip() or get_db_path()
    stocks = [s.strip() for s in args.stock.split(",") if s.strip()] or None
    limit = int(args.limit) if args.limit and args.limit > 0 else None
    out = run_batch_auto_tagger(
        db,
        limit=limit,
        stock_ids=stocks,
        market=args.market.strip() or None,
        batch_size=args.batch_size,
        force=bool(args.force),
        dry_run=bool(args.dry_run),
    )
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
