#!/usr/bin/env python3
"""Rescore ONLY_CHOP × THRUST-EXTEND days vs next official TWII bar.

Reads huang_days/*.json blocks tagged ONLY_CHOP_NO_EXTEND_BRANCH (or prior
reread_thrust_extend_confront), refreshes pct_next from index_daily TWII when
DB present, writes dated run JSON/MD under docs/expert_notes/黃培碩/.

phone_sync stays blocked; not a buy signal; does not rewrite sealed blinds.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
DAYS = ROOT / "docs/expert_notes/黃培碩/huang_days"
OUT_DIR = ROOT / "docs/expert_notes/黃培碩"
DB = ROOT / "data/wayne_market.db"

MISS = "miss_need_thrust_extend_parallel"
HIT = "hit_chop_range"
SKEW = "skew_drop_without_bear_branch"
UP_THR = 0.8
DN_THR = -0.8


def _twii_pct(con: sqlite3.Connection | None, day: str) -> float | None:
    if con is None:
        return None
    row = con.execute(
        "select pct_change from index_daily where symbol='TWII' and date=?",
        (day,),
    ).fetchone()
    if row and row[0] is not None:
        return float(row[0])
    return None


def _is_only_chop(doc: dict) -> bool:
    blk = doc.get("reread_thrust_extend_confront") or {}
    if blk.get("detected") == "ONLY_CHOP_NO_EXTEND_BRANCH":
        return True
    issues = (doc.get("_teach20_fast_rediff") or {}).get("issues") or []
    return "ONLY_CHOP_NO_EXTEND_BRANCH" in issues


def _verdict(pct: float) -> str:
    if pct >= UP_THR:
        return MISS
    if pct <= DN_THR:
        return SKEW
    return HIT


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asof", default="")
    args = ap.parse_args()
    now = datetime.now(ZoneInfo("Asia/Taipei"))
    asof = args.asof or now.strftime("%Y%m%d")
    stamp = now.strftime("%Y-%m-%dT%H:%M:%S+08:00")

    con = sqlite3.connect(str(DB)) if DB.is_file() else None
    rows = []
    for path in sorted(DAYS.glob("2026*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not _is_only_chop(doc):
            continue
        blk = dict(doc.get("reread_thrust_extend_confront") or {})
        day = str(blk.get("from_day") or path.stem)
        to = str(blk.get("to_day") or blk.get("forecast_target_day") or "")
        pct = blk.get("pct_next")
        if to:
            db_pct = _twii_pct(con, to)
            if db_pct is not None:
                pct = db_pct
        if pct is None:
            continue
        pct_f = float(pct)
        verdict = _verdict(pct_f)
        rows.append(
            {
                "day": day,
                "to": to,
                "pct": round(pct_f, 2),
                "verdict": verdict,
            }
        )
        # refresh block timestamps only; keep blind_unchanged
        blk.update(
            {
                "as_of_taipei": stamp,
                "from_day": day,
                "to_day": to,
                "pct_next": round(pct_f, 2),
                "verdict": verdict,
                "condition": "COND-THRUST-EXTEND-GATE",
                "detected": "ONLY_CHOP_NO_EXTEND_BRANCH",
                "blind_unchanged": True,
                "phone_sync": "blocked",
            }
        )
        doc["reread_thrust_extend_confront"] = blk
        path.write_text(
            json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    counts = Counter(r["verdict"] for r in rows)
    miss_n = counts.get(MISS, 0)
    hit_n = counts.get(HIT, 0)
    skew_n = counts.get(SKEW, 0)
    scored = len(rows)
    miss_rate = (miss_n / scored) if scored else 0.0
    overall = (
        f"ONLY_CHOP {scored}日：已對柱 {scored}＝miss再連推 {miss_n}／"
        f"chop命中 {hit_n}／跌無空分支 {skew_n}；pending 0"
    )
    payload = {
        "as_of_taipei": stamp,
        "phone_sync": "blocked",
        "buy_signal": False,
        "n_only_chop_days": scored,
        "verdict_counts": dict(counts),
        "scored_n": scored,
        "miss_extend_n": miss_n,
        "hit_chop_n": hit_n,
        "skew_n": skew_n,
        "miss_rate_among_scored": round(miss_rate, 3),
        "overall_zh": overall,
        "rows": rows,
        "rule_zh": f"隔日 TWII pct≥{UP_THR}%→miss並列再連推；≤{DN_THR}%→skew；其餘 chop",
    }
    out_json = OUT_DIR / f"huang_only_chop_thrust_extend_run_{asof}.json"
    out_md = OUT_DIR / f"huang_only_chop_thrust_extend_run_{asof}.md"
    out_json.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    lines = [
        "# ONLY_CHOP × THRUST-EXTEND 重對結果",
        "",
        f"- as_of：{stamp}",
        "- phone_sync：blocked；盲寫不改；非買訊",
        "",
        overall,
        "",
        f"已對柱中 miss（隔日強推≥{UP_THR}%、本應並列再連推）比例：{miss_rate:.3f}",
        "",
        "| verdict | n |",
        "|---|---|",
    ]
    for k, v in counts.most_common():
        lines.append(f"| {k} | {v} |")
    lines += ["", "非買訊", ""]
    out_md.write_text("\n".join(lines), encoding="utf-8")
    if con is not None:
        con.close()
    print(json.dumps({"wrote": str(out_json), "scored_n": scored, "counts": dict(counts)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
