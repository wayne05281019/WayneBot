#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""補齊 stocks.capital_twd／latest_close／market_cap_billion（單次總表，不逐檔爬）。"""
from __future__ import annotations

import json
import sqlite3
import sys
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import get_db_path  # noqa: E402
from theme_concepts import ensure_concept_columns, market_cap_yi  # noqa: E402
from theme_taxonomy import _connect, ensure_theme_taxonomy_tables  # noqa: E402


def _get_json(url: str, timeout: int = 90) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "WayneBot/screener-fill"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _parse_num(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    s = str(raw).strip().replace(",", "").replace(" ", "")
    if not s or s in {"--", "-", "---", "null", "None"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def fetch_capitals() -> Dict[str, int]:
    """上市 t187ap03_L＋櫃買／興櫃 Paidin.Capital.NTDollars。"""
    out: Dict[str, int] = {}
    # TWSE
    try:
        rows = _get_json("https://openapi.twse.com.tw/v1/opendata/t187ap03_L")
        for r in rows or []:
            sid = str(r.get("公司代號") or "").strip()
            cap = _parse_num(r.get("實收資本額"))
            if sid and cap is not None and cap > 0:
                out[sid] = int(round(cap))
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"warn": "twse_capital", "err": str(exc)}, ensure_ascii=False))
    # TPEX + Emerging company profiles
    for url in (
        "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
        "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_R",
    ):
        try:
            rows = _get_json(url)
            for r in rows or []:
                sid = str(r.get("SecuritiesCompanyCode") or "").strip()
                cap = _parse_num(r.get("Paidin.Capital.NTDollars"))
                if sid and cap is not None and cap > 0:
                    out[sid] = int(round(cap))
        except Exception as exc:  # noqa: BLE001
            print(json.dumps({"warn": "tpex_capital", "url": url, "err": str(exc)}, ensure_ascii=False))
    # TPEX daily Capitals fallback（元）
    try:
        rows = _get_json("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes")
        for r in rows or []:
            sid = str(r.get("SecuritiesCompanyCode") or "").strip()
            if sid in out:
                continue
            cap = _parse_num(r.get("Capitals"))
            if sid and cap is not None and cap > 0:
                out[sid] = int(round(cap))
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"warn": "tpex_capitals_fallback", "err": str(exc)}, ensure_ascii=False))
    return out


def fetch_closes() -> Dict[str, float]:
    """STOCK_DAY_ALL＋櫃買收盤總表（單次）。"""
    out: Dict[str, float] = {}
    try:
        rows = _get_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL")
        for r in rows or []:
            sid = str(r.get("Code") or "").strip()
            close = _parse_num(r.get("ClosingPrice"))
            if sid and close is not None and close > 0:
                out[sid] = float(close)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"warn": "twse_close", "err": str(exc)}, ensure_ascii=False))
    try:
        rows = _get_json("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes")
        for r in rows or []:
            sid = str(r.get("SecuritiesCompanyCode") or "").strip()
            close = _parse_num(r.get("Close"))
            if sid and close is not None and close > 0:
                out[sid] = float(close)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"warn": "tpex_close", "err": str(exc)}, ensure_ascii=False))
    return out


def closes_from_db(conn: sqlite3.Connection) -> Dict[str, float]:
    out: Dict[str, float] = {}
    try:
        for r in conn.execute(
            """
            SELECT d.stock_id, d.close FROM daily_quotes d
              JOIN (SELECT stock_id, MAX(date) AS md FROM daily_quotes GROUP BY stock_id) x
                ON x.stock_id=d.stock_id AND x.md=d.date
             WHERE d.close IS NOT NULL AND d.close > 0
            """
        ):
            out[str(r[0])] = float(r[1])
    except sqlite3.OperationalError:
        pass
    try:
        for r in conn.execute(
            """
            SELECT e.stock_id, e.close FROM emerging_quotes e
              JOIN (SELECT stock_id, MAX(date) AS md FROM emerging_quotes GROUP BY stock_id) x
                ON x.stock_id=e.stock_id AND x.md=e.date
             WHERE e.close IS NOT NULL AND e.close > 0
            """
        ):
            sid = str(r[0])
            if sid not in out:
                out[sid] = float(r[1])
    except sqlite3.OperationalError:
        pass
    return out


def fill(db_path: str | None = None, *, fetch_remote: bool = True) -> Dict[str, Any]:
    db = db_path or get_db_path()
    ensure_theme_taxonomy_tables(db)
    conn = _connect(db)
    ensure_concept_columns(conn)
    stats: Dict[str, Any] = {"capital_filled": 0, "close_filled": 0, "mcap_filled": 0}

    remote_caps = fetch_capitals() if fetch_remote else {}
    remote_closes = fetch_closes() if fetch_remote else {}
    local_closes = closes_from_db(conn)
    # 遠端覆蓋本地日期較新的總表；本地補興櫃等缺洞
    closes: Dict[str, float] = dict(local_closes)
    closes.update(remote_closes)

    stocks = list(
        conn.execute("SELECT stock_id, capital_twd, latest_close FROM stocks").fetchall()
    )
    for row in stocks:
        sid = str(row["stock_id"])
        cap = row["capital_twd"]
        if (cap is None or int(cap) <= 0) and sid in remote_caps:
            cap = remote_caps[sid]
            conn.execute(
                "UPDATE stocks SET capital_twd=?, updated_at=datetime('now') WHERE stock_id=?",
                (cap, sid),
            )
            stats["capital_filled"] += 1
        close = closes.get(sid)
        if close is not None:
            conn.execute(
                "UPDATE stocks SET latest_close=? WHERE stock_id=?",
                (close, sid),
            )
            stats["close_filled"] += 1
        mcap = market_cap_yi(cap if cap is not None else row["capital_twd"], close)
        if mcap is not None:
            conn.execute(
                "UPDATE stocks SET market_cap_billion=? WHERE stock_id=?",
                (mcap, sid),
            )
            stats["mcap_filled"] += 1

    conn.commit()
    total = int(conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0])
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
    conn.close()
    stats.update(
        {
            "stocks": total,
            "with_capital": with_cap,
            "with_close": with_close,
            "with_mcap": with_mcap,
            "capital_coverage": round(with_cap / total, 4) if total else 0,
            "remote_capitals": len(remote_caps),
            "remote_closes": len(remote_closes),
        }
    )
    return stats


def main() -> int:
    out = fill()
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("capital_coverage", 0) >= 0.98 else 2


if __name__ == "__main__":
    raise SystemExit(main())
