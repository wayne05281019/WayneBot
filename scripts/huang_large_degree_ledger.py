#!/usr/bin/env python3
"""Huang large-degree wave targets ledger (TWII).

Separate from next-day dual-branch confront:
- Each day defines up/down large-degree prices (fib/equal-amp/oral/paper).
- Later, when official TWII high/low touches near band → confront whether
  the large-degree definition held.
- Does NOT feed daily gate / stock_path / phone_sync.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
DAYS = ROOT / "docs/expert_notes/黃培碩/huang_days"
DB = ROOT / "data/wayne_market.db"
OUT = ROOT / "docs/expert_notes/黃培碩/huang_large_degree_ledger.json"
TZ = ZoneInfo("Asia/Taipei")
CUTOFF = "20260421"  # required on day files from this date


def now_taipei() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def near_band(price: float, tol_pct: float) -> tuple[float, float]:
    w = abs(price) * (tol_pct / 100.0)
    return price - w, price + w


def build_targets(
    *,
    as_of: str,
    twii_c: float,
    fib_ext: dict | None = None,
    equal_amp_up: float | None = None,
    oral_up: float | None = None,
    oral_down: float | None = None,
    kill: float | None = None,
    confirm: float | None = None,
    degree_label_zh: str = "大級候選（未鎖5/9）",
    basis_zh: str = "fib延伸／等幅度／紙點／口述",
    tol_pct: float = 1.0,
) -> dict:
    """Compose large_degree_targets block for a day JSON."""
    # Prefer explicit oral → equal-amp → fib 1.272 → confirm for up
    up_price = oral_up or equal_amp_up
    up_src: list[str] = []
    if oral_up is not None:
        up_src.append("oral")
    if equal_amp_up is not None:
        up_src.append("equal_amp")
    if fib_ext:
        for k in ("1.272", "1.618", "1.0"):
            if k in fib_ext and fib_ext[k] > twii_c:
                if up_price is None:
                    up_price = float(fib_ext[k])
                up_src.append(f"fib_ext_{k}")
                break
    if up_price is None and confirm is not None and confirm > twii_c:
        up_price = float(confirm)
        up_src.append("confirm_level")
    if up_price is None:
        up_price = float(twii_c) * 1.04  # last resort soft extension; mark soft
        up_src.append("soft_pct_ext")

    down_price = oral_down or kill
    down_src: list[str] = []
    if oral_down is not None:
        down_src.append("oral")
    if kill is not None:
        down_src.append("kill_level")
        if down_price is None:
            down_price = float(kill)
    if down_price is None and fib_ext:
        # no fib retrace here — caller should pass oral/kill
        pass
    if down_price is None:
        down_price = float(twii_c) * 0.94
        down_src.append("soft_pct_pull")

    return {
        "as_of": as_of,
        "symbol": "TWII",
        "written_before_peek": True,
        "degree_label_zh": degree_label_zh,
        "basis_zh": basis_zh,
        "near_tol_pct": tol_pct,
        "up": {
            "price": round(float(up_price), 1),
            "near_tol_pct": tol_pct,
            "source": up_src or ["derived"],
            "horizon_zh": "不綁隔日；未來數日至數週達標／靠近才對質大級",
            "status": "open",
        },
        "down": {
            "price": round(float(down_price), 1),
            "near_tol_pct": tol_pct,
            "source": down_src or ["derived"],
            "horizon_zh": "不綁隔日；修正／回測時應靠近才對質大級",
            "status": "open",
        },
        "confront_rule_zh": "官方日柱高／低觸及 near 帶才對質大級定義；不影響隔日雙分支分數／量價帳",
        "ledger_ref": "huang_large_degree_ledger.json",
    }


def _twii_bars(con: sqlite3.Connection) -> dict[str, tuple[float, float, float, float]]:
    rows = con.execute(
        "select date, open, high, low, close from index_daily where symbol='TWII' order by date"
    ).fetchall()
    return {r[0]: (r[1], r[2], r[3], r[4]) for r in rows}


def update_ledger() -> dict:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    bars = _twii_bars(con)
    open_rows: list[dict] = []
    closed_rows: list[dict] = []
    seen_keys: set[str] = set()

    for path in sorted(DAYS.glob("2026*.json")):
        if path.stem < CUTOFF:
            continue
        day = json.loads(path.read_text(encoding="utf-8"))
        ld = day.get("large_degree_targets") or {}
        if not ld.get("up") or not ld.get("down"):
            continue
        as_of = ld.get("as_of") or path.stem
        tol = float(ld.get("near_tol_pct") or 1.0)
        for side in ("up", "down"):
            node = ld[side]
            price = float(node["price"])
            key = f"{as_of}:{side}:{price}"
            if key in seen_keys:
                continue
            seen_keys.add(key)
            lo, hi = near_band(price, float(node.get("near_tol_pct") or tol))
            hit_day = None
            hit_bar = None
            for d, (_o, h, l, c) in bars.items():
                if d <= as_of:
                    continue
                # up: high reaches near-lo; down: low reaches near-hi
                touched = (h >= lo) if side == "up" else (l <= hi)
                if touched:
                    hit_day = d
                    hit_bar = {"o": _o, "h": h, "l": l, "c": c}
                    break
            row = {
                "key": key,
                "defined_on": as_of,
                "side": side,
                "price": price,
                "near": [round(lo, 1), round(hi, 1)],
                "source": node.get("source"),
                "degree_label_zh": ld.get("degree_label_zh"),
                "status": "open",
            }
            if hit_day:
                row["status"] = "hit"
                row["hit_day"] = hit_day
                row["hit_bar"] = hit_bar
                row["confront_zh"] = (
                    f"{hit_day} 觸及大級{side}標 {price:.0f} near[{lo:.0f},{hi:.0f}]；"
                    f"收{hit_bar['c']:.0f} — 大級定義暫站得住（候選）"
                )
                closed_rows.append(row)
            else:
                open_rows.append(row)

    # supersede: same side newer definition retires older open at far price? keep all open for now
    stats = {
        "n_defined": len(open_rows) + len(closed_rows),
        "n_open": len(open_rows),
        "n_hit": sum(1 for r in closed_rows if r["status"] == "hit"),
        "up_hit": sum(1 for r in closed_rows if r["side"] == "up" and r["status"] == "hit"),
        "down_hit": sum(1 for r in closed_rows if r["side"] == "down" and r["status"] == "hit"),
        "note_zh": "不進隔日閘門；只驗證大級浪定義",
    }
    out = {
        "as_of_taipei": now_taipei(),
        "cutoff_day": CUTOFF,
        "rule_zh": "每日定大級上／下標；官方柱觸及 near 才對質；與隔日雙分支／量價帳分開",
        "phone_sync": "blocked_until_gate",
        "buy_signal": False,
        "stats": stats,
        "open": open_rows,
        "closed": closed_rows,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def main() -> int:
    out = update_ledger()
    print(json.dumps(out["stats"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
