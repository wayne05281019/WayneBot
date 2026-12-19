# -*- coding: utf-8 -*-
"""收盤落盤與到期計分。同日重跑不重複建列。快照寫入時不讀未來 K。"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from phase3_eval import future_frame, load_jsonl, score_snapshot, upsert_snapshots, ymd
sys.path.insert(0, str(ROOT / "scripts"))
from run_blind_backtest import CORE, _disposition_days, _evaluate, _events, _load
from wave_core_guard import load_market_regime_context

DB = ROOT / "data" / "wayne_market.db"
SNAP = ROOT / "artifacts" / "shadow_eval" / "snapshots.jsonl"
BOARD_JSON = ROOT / "artifacts" / "shadow_eval" / "scoreboard_20d.json"
BOARD_MD = ROOT / "artifacts" / "shadow_eval" / "scoreboard_20d.md"
SYMBOLS = CORE + ("1260",)


def _as_of(frame: pd.DataFrame) -> str:
    return ymd(frame["date"].iloc[-1])


def write_close_snapshots() -> list:
    disp = _disposition_days()
    regime = load_market_regime_context(str(DB))
    incoming = []
    for symbol in SYMBOLS:
        frame = _load(symbol)
        as_of = _as_of(frame)
        windows = disp.get(symbol) or []
        in_disp = any(a <= as_of <= b for a, b in windows)
        got = _evaluate(symbol, frame, _events(symbol), as_of, disposition=in_disp)
        incoming.append({
            "as_of": as_of,
            "symbol": symbol,
            "written_before_peek": True,
            "is_live": True,
            "primary": got["primary"],
            "alternatives": got["alternatives"],
            "defense": got["defense"],
            "invalidation": got["invalidation"],
            "targets": got["targets"],
            "vol_tag": got["vol_tag"],
            "near_miss": got["near_miss"],
            "market_regime_context": regime,
            "close": got["close"],
            "direction": got["direction"],
            "baseline": got["baseline"],
            "mode": got["mode"],
            "nonwave": got["nonwave"],
            "vol_reliable": got["vol_reliable"],
        })
    return upsert_snapshots(SNAP, incoming)


def score_due(horizon: int = 20) -> dict:
    rows = load_jsonl(SNAP)
    scored = []
    pending = 0
    for snap in rows:
        frame = _load(str(snap["symbol"]))
        fut = future_frame(frame, str(snap["as_of"]), horizon)
        if len(fut) < horizon:
            pending += 1
            continue
        scored.append(score_snapshot(snap, fut))
    board = {
        "horizon": horizon,
        "scored": len(scored),
        "pending": pending,
        "rows": scored,
    }
    BOARD_JSON.parent.mkdir(parents=True, exist_ok=True)
    BOARD_JSON.write_text(json.dumps(board, ensure_ascii=False, indent=2), encoding="utf-8")
    BOARD_MD.write_text(
        f"# 20 日對質分數板\n\n已計分 {len(scored)}，未滿 {horizon} 日 {pending}。\n",
        encoding="utf-8",
    )
    return board


def seed_from_blind(report_path: Path) -> None:
    """把盲測切片寫成對質快照。寫入欄位不含未來報酬。"""
    report = json.loads(report_path.read_text(encoding="utf-8"))
    incoming = []
    for row in report.get("rows") or []:
        incoming.append({
            "as_of": row["as_of"],
            "symbol": row["symbol"],
            "written_before_peek": True,
            "is_live": False,
            "primary": row.get("primary"),
            "alternatives": row.get("alternatives") or [],
            "defense": row.get("defense"),
            "invalidation": row.get("invalidation"),
            "targets": row.get("targets") or [],
            "vol_tag": row.get("vol_tag"),
            "near_miss": row.get("near_miss"),
            "market_regime_context": row.get("market_regime_context"),
            "close": row.get("close"),
            "direction": row.get("direction"),
            "baseline": row.get("baseline"),
            "mode": row.get("mode"),
            "nonwave": row.get("nonwave"),
            "vol_reliable": row.get("vol_reliable"),
        })
    upsert_snapshots(SNAP, incoming)


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "seed":
        seed_from_blind(ROOT / "artifacts" / "phase3_blind_report.json")
    else:
        write_close_snapshots()
    board = score_due(20)
    print(BOARD_JSON)
    print(json.dumps({"scored": board["scored"], "pending": board["pending"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
