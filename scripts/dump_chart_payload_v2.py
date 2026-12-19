#!/usr/bin/env python3
"""輸出 ChartPayload v2 JSON。只讀，不改網頁端點。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chart_payload_v2 import build_chart_payload_v2
from config import get_db_path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("symbol")
    ap.add_argument("--as-of", default="")
    ap.add_argument("--db", default="")
    args = ap.parse_args()
    payload = build_chart_payload_v2(args.symbol, args.as_of or None, db_path=args.db or get_db_path())
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
