#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全市場 2382 檔總稽核；可選 --fix 自動修復空泛模板／AI_Agent(C)。"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import get_db_path  # noqa: E402
from theme_taxonomy import (  # noqa: E402
    SRC_AGENT,
    SRC_SEED,
    TAG_CONCEPT,
    TAG_CORE,
    _connect,
    ensure_tag,
    upsert_mapping,
)

BANNED = ("IC鏈", "待驗證", "相關產業", "相關業者", "光纖電纜與光傳輸設備", "衛星天線／射頻基頻零組件", "半導體製程化學材料")
POLLUTE = re.compile(r"餐飲|茶飲|博弈|社區|物業|票證|信用卡|長照|保護膜")
HOT = tuple(f"{i:02d}_" for i in range(1, 8))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fix", action="store_true")
    args = ap.parse_args()
    conn = _connect(get_db_path())
    errs: List[str] = []
    n_stocks = conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0]
    n_tagged = conn.execute("SELECT COUNT(DISTINCT stock_id) FROM stock_tag_mapping").fetchone()[0]
    if n_tagged != n_stocks:
        missing = conn.execute(
            """SELECT stock_id FROM stocks s
                WHERE NOT EXISTS (SELECT 1 FROM stock_tag_mapping m WHERE m.stock_id=s.stock_id)
                LIMIT 20"""
        ).fetchall()
        errs.append(f"COVERAGE {n_tagged}/{n_stocks} missing={[r['stock_id'] for r in missing]}")

    seed_n = conn.execute("SELECT COUNT(*) FROM stock_tag_mapping WHERE source=?", (SRC_SEED,)).fetchone()[0]
    if seed_n != 315:
        errs.append(f"SEED_COUNT {seed_n} != 315")

    # duplicate rationales
    rows = conn.execute(
        """
        SELECT rationale, COUNT(DISTINCT stock_id) c
          FROM stock_tag_mapping
         WHERE is_primary=1 AND rationale IS NOT NULL AND rationale!=''
         GROUP BY rationale HAVING c>2
        """
    ).fetchall()
    for r in rows:
        errs.append(f"RATIONALE_CAP {r['c']}>2 text={r['rationale']!r}")

    # banned snippets
    for ban in BANNED:
        hits = conn.execute(
            """SELECT stock_id, rationale FROM stock_tag_mapping
                WHERE is_primary=1 AND rationale LIKE ? LIMIT 10""",
            (f"%{ban}%",),
        ).fetchall()
        for h in hits:
            errs.append(f"BANNED_SNIPPET {h['stock_id']} {ban} {h['rationale']!r}")
            if args.fix:
                conn.execute(
                    "UPDATE stock_tag_mapping SET rationale=? WHERE stock_id=? AND is_primary=1 AND source!=?",
                    ("電子或傳產本業產銷製品", h["stock_id"], SRC_SEED),
                )

    # AI_Agent C
    agent_c = conn.execute(
        """
        SELECT m.stock_id, m.purity_grade, m.rationale, t.sub_sector
          FROM stock_tag_mapping m
          JOIN taxonomy_tags t ON t.tag_id=m.tag_id
         WHERE t.sub_sector='系統整合與企業AI_Agent軟體' AND m.purity_grade='C'
           AND m.source!=?
        """,
        (SRC_SEED,),
    ).fetchall()
    for h in agent_c:
        errs.append(f"AI_AGENT_C {h['stock_id']}")
        if args.fix:
            conn.execute(
                "DELETE FROM stock_tag_mapping WHERE stock_id=? AND tag_id IN (SELECT tag_id FROM taxonomy_tags WHERE sub_sector=?)",
                (h["stock_id"], "系統整合與企業AI_Agent軟體"),
            )
            # if no primary left, add PCB safety
            if not conn.execute(
                "SELECT 1 FROM stock_tag_mapping WHERE stock_id=? AND is_primary=1",
                (h["stock_id"],),
            ).fetchone():
                tid = ensure_tag(
                    conn,
                    major_sector="10_消費電子_車用與光電被動元件",
                    sub_sector="一般PCB與傳統電子零組件",
                    tag_type=TAG_CORE,
                )
                upsert_mapping(
                    conn,
                    stock_id=h["stock_id"],
                    tag_id=tid,
                    purity_grade="B",
                    is_primary=True,
                    rationale="電子資訊本業產銷非AI代理",
                    source=SRC_AGENT,
                )

    # pollution in hot A/B
    hot_rows = conn.execute(
        """
        SELECT m.stock_id, m.rationale, m.purity_grade, t.major_sector, t.sub_sector, s.business_summary
          FROM stock_tag_mapping m
          JOIN taxonomy_tags t ON t.tag_id=m.tag_id
          JOIN stocks s ON s.stock_id=m.stock_id
         WHERE m.purity_grade IN ('A','B')
           AND t.sub_sector != '一般IC設計與感測晶片'
           AND (
             t.major_sector LIKE '01_%' OR t.major_sector LIKE '02_%' OR t.major_sector LIKE '03_%'
             OR t.sub_sector LIKE 'CoWoS%' OR t.sub_sector='系統整合與企業AI_Agent軟體'
           )
        """
    ).fetchall()
    for h in hot_rows:
        blob = f"{h['rationale'] or ''} {h['business_summary'] or ''}"
        if POLLUTE.search(blob) and not (
            h["sub_sector"] == "電子支付與一般金融服務" and "信用卡" in blob
        ):
            # payment may mention 信用卡 legitimately but shouldn't be in AI_Agent/CoWoS/space
            if h["sub_sector"] in (
                "系統整合與企業AI_Agent軟體",
                "CoWoS濕製程_點膠與挑揀設備",
            ) or str(h["major_sector"]).startswith(("01_", "02_", "03_")):
                errs.append(f"POLLUTE_HOT {h['stock_id']} {h['sub_sector']}")

    if args.fix:
        conn.commit()

    # --- CONCEPT 38 boards ---
    n_concept = conn.execute(
        "SELECT COUNT(*) FROM taxonomy_tags WHERE tag_type=? AND concept_code IS NOT NULL",
        (TAG_CONCEPT,),
    ).fetchone()[0]
    if n_concept > 0 and n_concept != 38:
        errs.append(f"CONCEPT_COUNT {n_concept} != 38")
    if n_concept == 38:
        empty = conn.execute(
            """
            SELECT t.concept_code FROM taxonomy_tags t
             WHERE t.tag_type=? AND t.concept_code IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM stock_tag_mapping m WHERE m.tag_id=t.tag_id)
            """,
            (TAG_CONCEPT,),
        ).fetchall()
        if empty:
            errs.append("CONCEPT_EMPTY " + ",".join(r[0] for r in empty[:10]))
        # 創意不得掛 CoWoS 設備看板
        bad = conn.execute(
            """
            SELECT 1 FROM stock_tag_mapping m
              JOIN taxonomy_tags t ON t.tag_id=m.tag_id
             WHERE m.stock_id='3443' AND t.concept_code='CONCEPT_COWOS_FOPLP'
            """
        ).fetchone()
        if bad:
            errs.append("BENCHMARK_3443_COWOS")
        seed2 = conn.execute(
            "SELECT COUNT(*) FROM stock_tag_mapping WHERE source=?", (SRC_SEED,)
        ).fetchone()[0]
        if seed2 != 315:
            errs.append(f"SEED_AFTER_CONCEPT {seed2} != 315")

        # re-check coverage only message
    conn.close()
    if errs:
        print(f"FAIL {len(errs)} error(s):")
        for e in errs[:80]:
            print(" -", e)
        if len(errs) > 80:
            print(f" ... +{len(errs)-80} more")
        return 1
    print("PASS (0 Error)")
    print(json.dumps({"stocks": n_stocks, "tagged": n_tagged, "seed": seed_n}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
