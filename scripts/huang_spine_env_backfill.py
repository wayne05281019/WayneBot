#!/usr/bin/env python3
"""補黃培碩日檔環境鏈：SOX＋IXIC＋DJI＋SPX（不改 path/amp 對質分數）。

非買訊。缺日＝missing 明示。TE 有 futures_daily 才填。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
DAYS = ROOT / "docs/expert_notes/黃培碩/huang_days"
DB = ROOT / "data/wayne_market.db"
US_SYMS = ("SOX", "IXIC", "DJI", "SPX")


def _row(con: sqlite3.Connection, sym: str, day: str) -> Optional[Dict[str, Any]]:
    r = con.execute(
        "SELECT open, high, low, close, volume, pct_change FROM index_daily "
        "WHERE symbol=? AND replace(date,'-','')=?",
        (sym, day),
    ).fetchone()
    if not r:
        # try dashed
        d = f"{day[:4]}-{day[4:6]}-{day[6:8]}"
        r = con.execute(
            "SELECT open, high, low, close, volume, pct_change FROM index_daily "
            "WHERE symbol=? AND date=?",
            (sym, d),
        ).fetchone()
    if not r:
        return None
    o, h, l, c, v, pct = r
    out: Dict[str, Any] = {
        "symbol": sym,
        "status": "ok",
        "ohlc": {"o": o, "h": h, "l": l, "c": c, "v": v},
        "pct_change": pct,
        "source_zh": "index_daily・美股時區標來源",
    }
    return out


def _te(con: sqlite3.Connection, day: str) -> Dict[str, Any]:
    def sess(session: str) -> Optional[Dict[str, Any]]:
        r = con.execute(
            "SELECT open, high, low, close, volume FROM futures_daily "
            "WHERE symbol='TE' AND session=? AND replace(date,'-','')=?",
            (session, day),
        ).fetchone()
        if not r:
            d = f"{day[:4]}-{day[4:6]}-{day[6:8]}"
            r = con.execute(
                "SELECT open, high, low, close, volume FROM futures_daily "
                "WHERE symbol='TE' AND session=? AND date=?",
                (session, d),
            ).fetchone()
        if not r:
            return None
        return {"o": r[0], "h": r[1], "l": r[2], "c": r[3], "v": r[4]}

    day_s = sess("regular")
    night_s = sess("night")
    if day_s or night_s:
        return {
            "day_session": day_s,
            "night_session": night_s,
            "status": "ok",
            "note_zh": "futures_daily TE",
        }
    return {
        "day_session": None,
        "night_session": None,
        "status": "missing",
        "note_zh": "庫無TE＝missing；電子鏈改 IXIC＋SOX＋點名電子股代理（不准假數）",
        "elec_proxy_zh": "IXIC+SOX",
    }


def _merge_us(old: Any, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by = {}
    if isinstance(old, list):
        for x in old:
            if isinstance(x, dict) and x.get("symbol"):
                by[str(x["symbol"]).upper()] = x
    for r in rows:
        sym = r["symbol"]
        prev = by.get(sym) or {}
        # keep prior structure notes if any
        merged = dict(prev)
        merged.update(r)
        if prev.get("structure_note"):
            merged["structure_note"] = prev["structure_note"]
        if prev.get("note_zh") and "結構" in str(prev.get("note_zh")):
            merged["note_zh"] = prev["note_zh"]
        by[sym] = merged
    # stable order
    out = []
    for s in US_SYMS:
        if s in by:
            out.append(by.pop(s))
        else:
            out.append(
                {
                    "symbol": s,
                    "status": "missing",
                    "note_zh": "index_daily 無該日＝missing",
                }
            )
    for v in by.values():
        out.append(v)
    return out


def main() -> None:
    con = sqlite3.connect(str(DB))
    n = 0
    for p in sorted(DAYS.glob("2026*.json")):
        day = p.stem  # YYYYMMDD
        if len(day) != 8 or not day.isdigit():
            continue
        j = json.loads(p.read_text(encoding="utf-8"))
        rows = []
        for sym in US_SYMS:
            r = _row(con, sym, day)
            if r:
                rows.append(r)
            else:
                rows.append(
                    {
                        "symbol": sym,
                        "status": "missing",
                        "note_zh": "index_daily 無該日＝missing",
                    }
                )
        j["sync_us"] = _merge_us(j.get("sync_us"), rows)
        te = _te(con, day)
        # only overwrite if missing/empty/null
        old_te = j.get("sync_te")
        if not old_te or (
            isinstance(old_te, dict)
            and old_te.get("status") in (None, "missing", "")
            and not old_te.get("day_session")
            and not old_te.get("night_session")
        ):
            j["sync_te"] = te
        elif isinstance(old_te, dict) and te.get("status") == "ok":
            j["sync_te"] = te
        # nest order note on wave_def_draw if present/empty
        wd = j.get("wave_def_draw")
        if isinstance(wd, dict):
            wd.setdefault(
                "order_zh",
                "先細微再嵌套大級（浪中有浪）；細微空＝大級不准裝鎖死",
            )
            # ensure micro key exists before main semantically
            if "degree_micro" not in wd:
                wd["degree_micro"] = {}
            j["wave_def_draw"] = wd
        j.setdefault(
            "_spine_env_backfill_zh",
            "2026-11-30：補 SOX/IXIC/DJI/SPX＋TE；不改 path/amp 分數",
        )
        p.write_text(json.dumps(j, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        n += 1
    con.close()
    print(f"backfilled_days={n}")


if __name__ == "__main__":
    main()
