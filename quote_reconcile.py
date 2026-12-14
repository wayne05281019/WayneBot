"""日 K 與分 K 對帳。缺了就報來源，不准猜、不准改寫官方日柱。"""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, List, Optional


def reconcile_day(db_path: str, stock_id: str, ymd: str) -> Dict[str, Any]:
    """比對官方日柱與 60/30/15/5 分聚合。

    日柱缺欄位才算失敗。分 K 沒有就列入 missing，不准拿空表填假高低量。
    """
    day = str(ymd or "").replace("-", "")[:8]
    sid = str(stock_id or "").strip()
    out: Dict[str, Any] = {
        "stock_id": sid,
        "date": day,
        "ok": False,
        "daily": None,
        "missing": [],
        "mismatches": [],
    }
    con = sqlite3.connect(db_path, timeout=8)
    try:
        row = con.execute(
            """
            SELECT open, high, low, close, volume
            FROM daily_quotes
            WHERE stock_id=? AND replace(CAST(date AS TEXT),'-','')=?
            """,
            (sid, day),
        ).fetchone()
        if not row or any(v is None for v in row[:4]):
            out["missing"].append("daily_quotes")
            return out
        daily = {
            "open": float(row[0]),
            "high": float(row[1]),
            "low": float(row[2]),
            "close": float(row[3]),
            "volume": float(row[4] or 0),
        }
        out["daily"] = daily
        have = {
            str(r[0])
            for r in con.execute(
                "SELECT DISTINCT interval FROM minute_bars WHERE stock_id=?",
                (sid,),
            ).fetchall()
        }
        for interval in ("60", "30", "15", "5"):
            if interval not in have:
                out["missing"].append(f"minute_bars:{interval}")
                continue
            bars = con.execute(
                """
                SELECT h, l, c, v FROM minute_bars
                WHERE stock_id=? AND interval=?
                  AND substr(replace(ts,'-',''),1,8)=?
                ORDER BY ts
                """,
                (sid, interval, day),
            ).fetchall()
            if not bars:
                out["missing"].append(f"minute_bars:{interval}:{day}")
                continue
            agg_h = max(float(b[0]) for b in bars)
            agg_l = min(float(b[1]) for b in bars)
            agg_c = float(bars[-1][2])
            agg_v = sum(float(b[3] or 0) for b in bars)
            for key, got, want in (
                ("high", agg_h, daily["high"]),
                ("low", agg_l, daily["low"]),
                ("close", agg_c, daily["close"]),
            ):
                if abs(got - want) > 0.05:
                    out["mismatches"].append(
                        {"interval": interval, "field": key, "minute": got, "daily": want}
                    )
            if daily["volume"] and abs(agg_v - daily["volume"]) / daily["volume"] > 0.02:
                out["mismatches"].append(
                    {"interval": interval, "field": "volume", "minute": agg_v, "daily": daily["volume"]}
                )
        out["ok"] = not out["missing"] and not out["mismatches"]
        return out
    finally:
        con.close()
