#!/usr/bin/env python3
"""一鍵掃描四類型態共振候選。只讀官方庫，不改畫面。"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from setup_scanner import dumps_result, scan_setup_candidates, write_scanner_snapshot


def main() -> int:
    parser = argparse.ArgumentParser(description="掃描 2轉3／4轉5／落底反彈／準備突破")
    parser.add_argument("--db", default=os.path.join(ROOT, "data", "wayne_market.db"))
    parser.add_argument("--as-of", default=None)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--per-setup-limit", type=int, default=4)
    parser.add_argument("--snapshot", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    result = scan_setup_candidates(
        args.db,
        as_of_date=args.as_of,
        limit=args.limit,
        per_setup_limit=args.per_setup_limit,
    )
    if args.snapshot:
        write_scanner_snapshot(result["candidates"])
    if args.json:
        print(dumps_result(result))
        return 0
    print(f"as_of {result['as_of_date']} heatmap {result.get('heatmap_as_of')} stale={result.get('heatmap_stale')}")
    print(f"disposition_watchlist {len(result.get('disposition_watchlist') or [])}")
    print("symbol name setup sub score entry defense invalid confirm trigger")
    for row in result["candidates"]:
        print(
            row["symbol"], row["name"], row["setup_type"], row.get("sub_tag") or "-",
            row["match_score"], row["entry_ref_px"], row["defense_px"],
            row["invalidation_px"], row["confirm_px"], row["trigger_mode"],
        )
    if result.get("exhaust_warnings"):
        print("exhaust_warnings")
        for row in result["exhaust_warnings"]:
            print(row["symbol"], row["name"], row["match_score"], row.get("risk_note"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
