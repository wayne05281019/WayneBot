#!/usr/bin/env python3
"""補核心 7 檔與掃描前 10 的 30／60 分 K。冪等寫入 minute_bars。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import get_db_path
from intraday_coverage import refresh_coverage_minutes


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", default="")
    ap.add_argument("--db", default="")
    args = ap.parse_args()
    out = refresh_coverage_minutes(args.db or get_db_path(), as_of=args.as_of)
    json.dump(out, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
