# -*- coding: utf-8 -*-
"""Cursor／本機問價唯一真口：先官方補洞再報價。

話筒與 Cursor 都可能讀到過期 `daily_quotes`。本模組強制：
1) Asia/Taipei 牆鐘
2) 對該月（必要時上個月）走 TWSE／TPEx STOCK_DAY 補洞
3) 只報 fuse_end 可收日以內的官方 OHLC＋量
4) 缺真數＝明示 missing，不准念舊收冒充「現在」

非買訊；不准改黃金買點。
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

TP = timezone(timedelta(hours=8))


def default_db_path() -> str:
    for p in (
        os.environ.get("WAYNE_DB_PATH") or "",
        "data/wayne_market.db",
        "/opt/render/project/src/data/wayne_market.db",
    ):
        p = str(p or "").strip()
        if p and os.path.isfile(p):
            return p
    return "data/wayne_market.db"


def _ymd(now: Optional[datetime] = None) -> str:
    n = now or datetime.now(TP)
    if n.tzinfo is None:
        n = n.replace(tzinfo=TP)
    return n.astimezone(TP).strftime("%Y%m%d")


def _fuse_cap(now: Optional[datetime] = None) -> str:
    try:
        from trading_calendar import fuse_end_trading_date

        return str(fuse_end_trading_date(now=now) or "").replace("-", "")[:8]
    except Exception:
        return _ymd(now)


def _months_to_heal(cap: str) -> List[str]:
    if len(cap) != 8:
        return []
    y, m = int(cap[:4]), int(cap[4:6])
    out = [f"{y:04d}{m:02d}"]
    if m == 1:
        out.append(f"{y-1:04d}12")
    else:
        out.append(f"{y:04d}{m-1:02d}")
    return out


def heal_stock_official(
    stock_id: str,
    *,
    db_path: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """對代號補當月＋上月官方日 K；回最新可收列。"""
    sid = str(stock_id or "").strip()
    path = db_path or default_db_path()
    cap = _fuse_cap(now)
    out: Dict[str, Any] = {
        "ok": False,
        "stock_id": sid,
        "db_path": path,
        "fuse_end": cap,
        "as_of": "",
        "open": None,
        "high": None,
        "low": None,
        "close": None,
        "volume": None,
        "pct_change": None,
        "stock_name": "",
        "source_zh": "official_STOCK_DAY",
        "healed_rows": 0,
        "missing_zh": "",
        "tz": "Asia/Taipei",
    }
    if not sid or not sid.isdigit() or len(sid) > 6:
        out["missing_zh"] = "代號無效"
        return out
    if not path or not os.path.isfile(path):
        out["missing_zh"] = f"資料庫不存在：{path}"
        return out

    try:
        from biaoke_walk import (
            _market_of,
            fetch_stock_month,
            upsert_fetched_quotes,
        )
    except Exception as exc:
        out["missing_zh"] = f"無法載入補洞模組：{exc}"
        return out

    market = _market_of(path, sid)
    name = sid
    conn = sqlite3.connect(path, timeout=30.0)
    try:
        uni = conn.execute(
            "SELECT market_type, stock_name FROM stock_universe WHERE stock_id=? LIMIT 1",
            (sid,),
        ).fetchone()
        if uni:
            mkt = str(uni[0] or "").strip().upper()
            if mkt in ("EM", "EMERGING", "興櫃"):
                out["missing_zh"] = "興櫃不走 STOCK_DAY 補洞"
                return out
            if uni[1]:
                name = str(uni[1])
        row = conn.execute(
            "SELECT stock_name FROM daily_quotes WHERE stock_id=? "
            "AND IFNULL(stock_name,'')!='' ORDER BY date DESC LIMIT 1",
            (sid,),
        ).fetchone()
        if row and row[0]:
            name = str(row[0])
    except sqlite3.Error:
        pass
    finally:
        conn.close()

    healed = 0
    for ym in _months_to_heal(cap):
        try:
            rows = fetch_stock_month(
                sid, ym, market=market, name=name, tries=2
            ) or []
        except Exception:
            rows = []
        if rows:
            healed += int(upsert_fetched_quotes(path, rows) or 0)

    out["healed_rows"] = healed
    conn = sqlite3.connect(path, timeout=30.0)
    try:
        row = conn.execute(
            """
            SELECT date, open, high, low, close, volume, pct_change, stock_name
            FROM daily_quotes
            WHERE stock_id=? AND length(date)=8 AND date<=?
            ORDER BY date DESC LIMIT 1
            """,
            (sid, cap),
        ).fetchone()
    except sqlite3.Error as exc:
        out["missing_zh"] = f"讀庫失敗：{exc}"
        return out
    finally:
        conn.close()

    if not row or row[4] is None:
        out["missing_zh"] = f"{sid} 在 fuse_end={cap} 前無官方收"
        return out

    out.update(
        {
            "ok": True,
            "as_of": str(row[0]),
            "open": float(row[1]) if row[1] is not None else None,
            "high": float(row[2]) if row[2] is not None else None,
            "low": float(row[3]) if row[3] is not None else None,
            "close": float(row[4]) if row[4] is not None else None,
            "volume": float(row[5]) if row[5] is not None else None,
            "pct_change": float(row[6]) if row[6] is not None else None,
            "stock_name": str(row[7] or name or sid),
        }
    )
    return out


def format_quote_zh(q: Dict[str, Any]) -> str:
    """給 Cursor 回覆用的一行真價；缺真數明講。"""
    if not q or not q.get("ok"):
        return (
            f"{q.get('stock_id') or '？'} 沒有可報的官方收"
            f"（{q.get('missing_zh') or '缺真數'}；fuse_end={q.get('fuse_end') or '？'}）。"
            "不准用本機舊收冒充。"
        )
    sid = q.get("stock_id")
    name = q.get("stock_name") or sid
    as_of = q.get("as_of")
    mmdd = f"{as_of[4:6]}/{as_of[6:8]}" if len(str(as_of)) == 8 else as_of
    c = q.get("close")
    o, h, l, v = q.get("open"), q.get("high"), q.get("low"), q.get("volume")
    pct = q.get("pct_change")
    pct_s = f"{pct:+.2f}%" if isinstance(pct, (int, float)) else ""
    return (
        f"{sid} {name} 官方收 {mmdd}："
        f"開 {o} 高 {h} 低 {l} 收 {c} {pct_s} 量 {v}（張／來源 STOCK_DAY；Asia/Taipei）"
    )


def need_heal_for_fuse(
    db_path: str,
    stock_id: str,
    *,
    fuse_end: Optional[str] = None,
    now: Optional[datetime] = None,
) -> bool:
    """庫內該股最新完整收若落後 fuse_end，或根本沒有 fuse_end 當日列 → 要補。"""
    sid = str(stock_id or "").strip()
    cap = str(fuse_end or _fuse_cap(now) or "").replace("-", "")[:8]
    if not sid or not cap or not db_path or not os.path.isfile(db_path):
        return False
    conn = sqlite3.connect(db_path, timeout=30.0)
    try:
        row = conn.execute(
            """
            SELECT date FROM daily_quotes
            WHERE stock_id=? AND length(date)=8 AND date<=?
              AND close IS NOT NULL AND close>0
            ORDER BY date DESC LIMIT 1
            """,
            (sid, cap),
        ).fetchone()
    except sqlite3.Error:
        return True
    finally:
        conn.close()
    if not row:
        return True
    return str(row[0] or "") < cap


def ensure_stocks_at_fuse_end(
    stock_ids: List[str],
    *,
    db_path: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """查股／持股／Cursor：落後 fuse_end 的代號先 STOCK_DAY 補洞。

    回傳 fuse_end 與各股 heal 結果；整庫卡在舊 as_of 時也會補，
    不准只因「有舊日列」就跳過。
    """
    path = db_path or default_db_path()
    cap = _fuse_cap(now)
    out: Dict[str, Any] = {"fuse_end": cap, "db_path": path, "healed": {}}
    seen = set()
    for raw in stock_ids or []:
        sid = str(raw or "").strip()
        if not sid or sid in seen:
            continue
        seen.add(sid)
        if need_heal_for_fuse(path, sid, fuse_end=cap, now=now):
            out["healed"][sid] = heal_stock_official(sid, db_path=path, now=now)
        else:
            out["healed"][sid] = {
                "ok": True,
                "stock_id": sid,
                "as_of": cap,
                "skipped": "already_at_fuse_end",
            }
    return out
