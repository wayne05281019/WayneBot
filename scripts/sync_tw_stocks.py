#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同步台股全市場母清單 → stocks 表（universe 優先，可選 OpenAPI 補資本）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import get_db_path
from theme_taxonomy import sync_tw_stocks


def main() -> int:
    ap = argparse.ArgumentParser(description="Sync TW stocks into theme taxonomy stocks table")
    ap.add_argument("--db", default="", help="sqlite path (default config.get_db_path)")
    ap.add_argument("--no-openapi", action="store_true", help="skip OpenAPI capital/summary enrich")
    ap.add_argument(
        "--market",
        default="",
        help="comma markets for OpenAPI enrich: TWSE,TPEX,EMERGING",
    )
    args = ap.parse_args()
    db = args.db.strip() or get_db_path()
    markets = [m.strip() for m in args.market.split(",") if m.strip()] or None
    out = sync_tw_stocks(db, enrich_openapi=not args.no_openapi, markets=markets)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
