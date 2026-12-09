#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Render／本機冷啟：優先以全量快照同步 2382 檔；否則退回種子＋JSON。

不覆寫 is_manual_override／MANUAL。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import get_db_path  # noqa: E402
from theme_concepts import apply_concept_overlays, ensure_concept_tags  # noqa: E402
from theme_snapshot import SNAPSHOT_PATH, sync_screener_snapshot  # noqa: E402
from theme_taxonomy import SRC_SEED, _connect, ensure_theme_taxonomy_tables, import_seed_tags  # noqa: E402


def _coverage(db: str) -> dict:
    conn = _connect(db)
    try:
        stocks = int(conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0])
        with_cap = int(
            conn.execute(
                "SELECT COUNT(*) FROM stocks WHERE capital_twd IS NOT NULL AND capital_twd > 0"
            ).fetchone()[0]
        )
        with_close = int(
            conn.execute(
                "SELECT COUNT(*) FROM stocks WHERE latest_close IS NOT NULL AND latest_close > 0"
            ).fetchone()[0]
        )
        with_mcap = int(
            conn.execute(
                "SELECT COUNT(*) FROM stocks WHERE market_cap_billion IS NOT NULL"
            ).fetchone()[0]
        )
        tagged = int(
            conn.execute("SELECT COUNT(DISTINCT stock_id) FROM stock_tag_mapping").fetchone()[0]
        )
        seed_n = int(
            conn.execute(
                "SELECT COUNT(*) FROM stock_tag_mapping WHERE source=?", (SRC_SEED,)
            ).fetchone()[0]
        )
    finally:
        conn.close()
    return {
        "stocks": stocks,
        "with_capital": with_cap,
        "with_close": with_close,
        "with_mcap": with_mcap,
        "tagged": tagged,
        "seed_n": seed_n,
        "capital_coverage": round(with_cap / stocks, 4) if stocks else 0.0,
    }


def bootstrap(db_path: str | None = None) -> dict:
    db = db_path or get_db_path()
    ensure_theme_taxonomy_tables(db)
    cov0 = _coverage(db)
    stocks = int(cov0["stocks"])
    seed_n = int(cov0["seed_n"])
    tagged = int(cov0["tagged"])

    out: dict = {
        "stocks": stocks,
        "seed_before": seed_n,
        "tagged_before": tagged,
        "coverage_before": cov0,
        "snapshot_path": str(SNAPSHOT_PATH.relative_to(ROOT)) if SNAPSHOT_PATH.is_file() else None,
    }

    # 標準路徑：全量壓縮快照（版本不同／空庫／股本覆蓋不足 → 強制同步）
    if SNAPSHOT_PATH.is_file():
        force = bool(
            stocks < 2300
            or tagged < 2000
            or float(cov0.get("capital_coverage") or 0) < 0.95
            or int(cov0.get("with_close") or 0) < 2000
        )
        out["snapshot_sync"] = sync_screener_snapshot(db, force=force)
        ensure_concept_tags(db)
        # 快照已含 CONCEPT；再跑 overlays 冪等對齊允許名單清洗
        out["concepts"] = apply_concept_overlays(db)
        # 行情庫復原可能蓋掉股本／收盤：再補一輪總表（失敗不擋）
        # WAYNE_SKIP_MARKET_FILL=1 可跳過（單元測／離線）
        if str(__import__("os").environ.get("WAYNE_SKIP_MARKET_FILL") or "").strip() not in (
            "1",
            "true",
            "TRUE",
            "yes",
        ):
            try:
                import importlib.util

                spec = importlib.util.spec_from_file_location(
                    "fill_screener_market_fields",
                    ROOT / "scripts" / "fill_screener_market_fields.py",
                )
                mod = importlib.util.module_from_spec(spec)
                assert spec and spec.loader
                spec.loader.exec_module(mod)
                # 快照已含收盤時只補缺洞；仍允許遠端總表
                out["market_fill"] = mod.fill(db, fetch_remote=True)
            except Exception as exc:  # noqa: BLE001
                out["market_fill_error"] = str(exc)
        else:
            out["market_fill"] = {"skipped": True}
        cov1 = _coverage(db)
        out["coverage_after"] = cov1
        out["seed_after"] = cov1["seed_n"]
        out["tagged_after"] = cov1["tagged"]
        out["stocks_after"] = cov1["stocks"]
        return out

    # 後備：無快照檔時才走舊種子＋JSON 碎片
    if seed_n < 300:
        out["seed_import"] = import_seed_tags(db)

    conn = _connect(db)
    tagged = int(
        conn.execute("SELECT COUNT(DISTINCT stock_id) FROM stock_tag_mapping").fetchone()[0]
    )
    conn.close()
    out["tagged_mid"] = tagged

    if tagged < 1500:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "import_agent_tags", ROOT / "scripts" / "import_agent_tags.py"
        )
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)

        def _rows(path: Path):
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data = data.get("rows") or data.get("items") or data.get("applied") or []
            if not isinstance(data, list):
                return []
            norm = []
            for row in data:
                if not isinstance(row, dict):
                    continue
                item = dict(row)
                if not item.get("rationale") and item.get("rat"):
                    item["rationale"] = item["rat"]
                if not item.get("major_sector") and item.get("major"):
                    item["major_sector"] = item["major"]
                if not item.get("sub_sector") and item.get("sub"):
                    item["sub_sector"] = item["sub"]
                if not item.get("purity_grade") and item.get("grade"):
                    item["purity_grade"] = item["grade"]
                cross = item.get("cross_tags") or item.get("cross") or []
                if not isinstance(cross, list) or any(not isinstance(c, dict) for c in cross):
                    item["cross_tags"] = []
                    item["cross"] = []
                norm.append(item)
            return norm

        base = ROOT / "docs" / "expert_notes" / "產業鏈"
        batch_stats = []
        for path in sorted(base.glob("precision_batch_*.json")) + sorted(
            base.glob("final_shard_*.json")
        ):
            rows = _rows(path)
            st = mod.import_rows(db, rows, skip_existing=True)
            batch_stats.append({"file": path.name, "n": len(rows), **st})
        out["batches"] = [
            {"file": b["file"], "applied": b.get("applied"), "errors": b.get("errors")}
            for b in batch_stats
        ]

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
    out["stocks_after"] = int(conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0])
    conn.close()
    return out


def main() -> int:
    print(json.dumps(bootstrap(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
