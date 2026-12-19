# -*- coding: utf-8 -*-
"""一次性冪等清理離格且零量的分 K 雜棒。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import get_db_path
from intraday_coverage import purge_offgrid_zero_bars


def main() -> None:
    path = sys.argv[1] if len(sys.argv) > 1 else get_db_path()
    print(json.dumps(purge_offgrid_zero_bars(str(path)), ensure_ascii=False))


if __name__ == "__main__":
    main()
