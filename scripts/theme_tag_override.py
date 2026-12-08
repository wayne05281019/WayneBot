#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一鍵釘選人工黃金標準；或查詢多標籤選股。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import get_db_path
from theme_taxonomy import manual_override_tag, query_stocks_by_theme


def main() -> int:
    ap = argparse.ArgumentParser(description="Manual override / query theme tags")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_pin = sub.add_parser("pin", help="pin stock as manual override")
    p_pin.add_argument("--db", default="")
    p_pin.add_argument("--stock", required=True)
    p_pin.add_argument("--major", required=True)
    p_pin.add_argument("--sub", required=True)
    p_pin.add_argument("--grade", default="A")
    p_pin.add_argument("--rationale", default="")
    p_pin.add_argument("--secondary", action="store_true", help="not primary")

    p_q = sub.add_parser("query", help="query by major/sub with filters")
    p_q.add_argument("--db", default="")
    p_q.add_argument("--major", default="")
    p_q.add_argument("--sub", default="")
    p_q.add_argument("--grades", default="A,B,C", help="e.g. A or A,B")
    p_q.add_argument("--max-capital-billion", type=float, default=None)
    p_q.add_argument("--market", default="", help="comma TWSE,TPEX,EMERGING")
    p_q.add_argument("--primary-only", action="store_true")
    p_q.add_argument("--limit", type=int, default=50)

    args = ap.parse_args()
    db = (getattr(args, "db", "") or "").strip() or get_db_path()

    if args.cmd == "pin":
        out = manual_override_tag(
            db,
            stock_id=args.stock,
            major_sector=args.major,
            sub_sector=args.sub,
            purity_grade=args.grade,
            rationale=args.rationale,
            is_primary=not args.secondary,
        )
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if out.get("ok") else 2

    grades = [g.strip() for g in args.grades.split(",") if g.strip()]
    markets = [m.strip() for m in args.market.split(",") if m.strip()] or None
    rows = query_stocks_by_theme(
        db,
        major_sector=args.major or None,
        sub_sector=args.sub or None,
        purity_grades=grades,
        max_capital_billion=args.max_capital_billion,
        markets=markets,
        primary_only=bool(args.primary_only),
    )
    if args.limit and args.limit > 0:
        rows = rows[: int(args.limit)]
    print(json.dumps({"n": len(rows), "rows": rows}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
