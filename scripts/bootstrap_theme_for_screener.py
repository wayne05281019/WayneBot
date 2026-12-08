#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""補種子／精標 JSON（若覆蓋不足）後掛 38 CONCEPT。不覆寫 SEED／manual。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import get_db_path  # noqa: E402
from theme_concepts import apply_concept_overlays, ensure_concept_tags  # noqa: E402
from theme_taxonomy import SRC_SEED, _connect, ensure_theme_taxonomy_tables, import_seed_tags  # noqa: E402


def bootstrap(db_path: str | None = None) -> dict:
    db = db_path or get_db_path()
    ensure_theme_taxonomy_tables(db)
    conn = _connect(db)
    try:
        stocks = int(conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0])
        seed_n = int(
            conn.execute(
                "SELECT COUNT(*) FROM stock_tag_mapping WHERE source=?", (SRC_SEED,)
            ).fetchone()[0]
        )
        tagged = int(
            conn.execute("SELECT COUNT(DISTINCT stock_id) FROM stock_tag_mapping").fetchone()[0]
        )
    finally:
        conn.close()

    out: dict = {"stocks": stocks, "seed_before": seed_n, "tagged_before": tagged}
    # stocks 表空也要匯種子（import_seed_tags 會自建列）；不可用 stocks>0 當閘
    if seed_n < 300:
        out["seed_import"] = import_seed_tags(db)

    conn = _connect(db)
    tagged = int(
        conn.execute("SELECT COUNT(DISTINCT stock_id) FROM stock_tag_mapping").fetchone()[0]
    )
    conn.close()
    out["tagged_mid"] = tagged

    if stocks > 1000 and tagged < 1500:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "import_agent_tags", ROOT / "scripts" / "import_agent_tags.py"
        )
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)

        base = ROOT / "docs" / "expert_notes" / "產業鏈"
        batch_stats = []
        for path in sorted(base.glob("precision_batch_*.json")) + sorted(
            base.glob("final_shard_*.json")
        ):
            rows = mod._load_rows(path)
            st = mod.import_rows(db, rows, skip_existing=True)
            batch_stats.append({"file": path.name, **st})
        out["batches"] = batch_stats

    ensure_concept_tags(db)
    out["concepts"] = apply_concept_overlays(db)
    conn = _connect(db)
    out["seed_after"] = int(
        conn.execute(
            "SELECT COUNT(*) FROM stock_tag_mapping WHERE source=?", (SRC_SEED,)
        ).fetchone()[0]
    )
    out["tagged_after"] = int(
        conn.execute("SELECT COUNT(DISTINCT stock_id) FROM stock_tag_mapping").fetchone()[0]
    )
    conn.close()
    return out


def main() -> int:
    print(json.dumps(bootstrap(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
