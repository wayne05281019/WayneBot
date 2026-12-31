# -*- coding: utf-8 -*-
"""PR 6D-2A：個人持股帳本、雲端自選鎖價筆記、收盤拔河定格唯讀。

100% 純規則、免聯網。GET 走 sqlite RO＋query_only，缺表／無列回空，不自動建表。
寫入走參數化 SQL＋transaction。不覆寫 CMoney stock_fine_industry，不碰 user_holdings。
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set
from zoneinfo import ZoneInfo

TAIPEI = ZoneInfo("Asia/Taipei")
SCHEMA_VERSION = 1
STAR_LEVELS = frozenset({"watch", "holding"})
STATUS_ACTIVE = "active"
STATUS_CLOSED = "closed"
HARD_STOP_PCT = 5.0
TRAIL_START_PCT = 5.0
CHAIN_WARN_PCT = 40.0
CHAIN_HIGH_PCT = 50.0
OVERLAP_PCT = 1.0
_SYMBOL_RE = re.compile(r"^[0-9A-Za-z]{2,8}$")
_USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
RESTORE_WHITELIST = frozenset(
    {
        "user_entry_snapshots",
        "user_watchlist_notes",
        "user_watchlist_categories",
        "user_holdings",
        "user_watchlist",
    }
)
MARKET_TABLES_BLOCKED = frozenset(
    {"daily_quotes", "index_daily", "daily_inst_detail"}
)


def normalize_user_id(user_id: Any) -> str:
    text = str(user_id or "").strip()
    if not _USER_ID_RE.fullmatch(text):
        return "owner"
    return text


def _now_iso(now: Optional[datetime] = None) -> str:
    stamp = now or datetime.now(TAIPEI)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=TAIPEI)
    return stamp.astimezone(TAIPEI).isoformat(timespec="seconds")


def _today(now: Optional[datetime] = None) -> str:
    stamp = now or datetime.now(TAIPEI)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=TAIPEI)
    return stamp.astimezone(TAIPEI).strftime("%Y-%m-%d")


def normalize_symbol(raw: Any) -> Optional[str]:
    sid = str(raw or "").strip().upper()
    if not _SYMBOL_RE.fullmatch(sid):
        return None
    return sid


def _num(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None


def _int(value: Any) -> Optional[int]:
    n = _num(value)
    if n is None:
        return None
    if abs(n - round(n)) > 1e-9:
        return None
    return int(round(n))


def _ro(db_path: str, timeout: float = 5.0) -> sqlite3.Connection:
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=timeout)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only=ON")
    con.execute("PRAGMA busy_timeout=5000")
    return con


def _rw(db_path: str) -> sqlite3.Connection:
    con = sqlite3.connect(str(db_path), timeout=5.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=5000")
    return con


def _ensure_write_schema(db_path: str) -> None:
    """POST／DELETE 冪等建 _m018 三表＋_m020 user_id／分類；開機延後跑 migration 時也不准 no such table。GET 不走這條。"""
    from db_migrations import _m018_personal_ledger_and_tug_eod, _m020_personal_userid_and_categories

    con = _rw(db_path)
    try:
        _m018_personal_ledger_and_tug_eod(con)
        _m020_personal_userid_and_categories(con)
        con.commit()
    except sqlite3.Error:
        con.rollback()
        raise
    finally:
        con.close()


def _table_columns(con: sqlite3.Connection, name: str) -> Set[str]:
    try:
        return {str(r[1]) for r in con.execute(f'PRAGMA table_info("{name}")')}
    except sqlite3.Error:
        return set()


def _table_ok(con: sqlite3.Connection, name: str) -> bool:
    try:
        row = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        return bool(row)
    except sqlite3.Error:
        return False


def _row_dict(row: Any) -> Dict[str, Any]:
    if row is None:
        return {}
    return {k: row[k] for k in row.keys()}


def _pct(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None or b == 0:
        return None
    return round((a - b) / b * 100.0, 2)


def _dist_pct(px: Optional[float], ref: Optional[float]) -> Optional[float]:
    if px is None or ref is None or px == 0:
        return None
    return round((px - ref) / px * 100.0, 2)


def _short_industry(name: str) -> str:
    text = str(name or "").strip()
    if not text:
        return ""
    for sep in ("／", "/", ">", "＞", "-"):
        if sep in text:
            text = text.split(sep)[-1].strip()
    return text[:8]


def _latest_quotes(con: sqlite3.Connection, sids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    out = {s: {"price": None, "as_of": None} for s in sids}
    if not sids or not _table_ok(con, "daily_quotes"):
        return out
    marks = ",".join("?" * len(sids))
    try:
        rows = con.execute(
            "SELECT stock_id, date, close FROM ("
            " SELECT stock_id, date, close,"
            " ROW_NUMBER() OVER (PARTITION BY stock_id ORDER BY date DESC) AS rn"
            " FROM daily_quotes WHERE stock_id IN (" + marks + ") AND close > 0"
            ") WHERE rn = 1",
            tuple(sids),
        ).fetchall()
    except sqlite3.OperationalError:
        return out
    for row in rows:
        sid = str(row["stock_id"] or "").strip().upper()
        if sid in out:
            out[sid] = {"price": _num(row["close"]), "as_of": str(row["date"] or "")}
    return out


def _chain_map(con: sqlite3.Connection, sids: Sequence[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not sids or not _table_ok(con, "stock_fine_industry"):
        return out
    marks = ",".join("?" * len(sids))
    try:
        rows = con.execute(
            "SELECT stock_id, chain FROM stock_fine_industry WHERE stock_id IN (" + marks + ")",
            tuple(sids),
        ).fetchall()
    except sqlite3.OperationalError:
        return out
    for row in rows:
        sid = str(row["stock_id"] or "").strip().upper()
        chain = str(row["chain"] or "").strip()
        if sid and chain:
            out[sid] = chain
    return out


def _optional_entry_live(symbol: str) -> Dict[str, Any]:
    """建單當下可從記憶體拿到的快照；失敗誠實留空，不聯網。"""
    out: Dict[str, Any] = {}
    try:
        import terminal_v2_api as api

        bus = api._BUS
        if bus is None:
            return out
        q = bus.quotes.peek(symbol, 60)[1] or {}
        flow = q.get("flow_raw") if isinstance(q, dict) else None
        if isinstance(flow, dict):
            out["vwap_at_entry"] = _num(flow.get("avg_price"))
            bid, ask = flow.get("at_bid"), flow.get("at_ask")
            if bid is not None and ask is not None and (bid + ask) > 0:
                out["outer_ratio_at_entry"] = round(float(ask) / float(bid + ask), 4)
        latest = api._latest_date(bus.path) if bus.path else None
        levels = {}
        if latest:
            levels = api._LEVELS.peek((bus.path, latest, symbol), 86400)[1] or {}
            if not levels:
                levels = api._LEVELS.peek(("scanner", bus.path, latest, symbol), 86400)[1] or {}
        if levels:
            out["defense_px"] = _num(levels.get("defense_px") or levels.get("defense"))
            out["invalidation_px"] = _num(levels.get("invalidation_px") or levels.get("invalidation"))
            out["confirm_px"] = _num(levels.get("confirm_px"))
            out["wave_stage"] = str(levels.get("primary_code") or levels.get("setup_type") or "") or None
            out["market_regime"] = str(levels.get("direction") or "") or None
    except Exception:
        return out
    return {k: v for k, v in out.items() if v not in (None, "")}


def _scale_row(row: Dict[str, Any], price: Optional[float], chain: str) -> Dict[str, Any]:
    cost = _num(row.get("avg_cost"))
    shares = _int(row.get("shares")) or 0
    invested = round((cost or 0) * shares, 2) if cost is not None else None
    mkt = round(price * shares, 2) if price is not None else None
    pnl = round(mkt - invested, 2) if mkt is not None and invested is not None else None
    ret_pct = _pct(price, cost)
    hard_stop = round(cost * (1 - HARD_STOP_PCT / 100.0), 4) if cost else None
    trail = round(cost * (1 + TRAIL_START_PCT / 100.0), 4) if cost else None
    hard_dist = _dist_pct(price, hard_stop)
    defense = _num(row.get("defense_px"))
    defense_dist = _dist_pct(price, defense)
    overlap = False
    if hard_stop is not None and defense is not None and cost:
        overlap = abs(hard_stop - defense) / cost * 100.0 <= OVERLAP_PCT
    item = dict(row)
    item.update(
        {
            "last_price": price,
            "chain": chain or None,
            "invested_amount": invested,
            "market_value": mkt,
            "unrealized_pnl": pnl,
            "return_pct": ret_pct,
            "hard_stop_px": hard_stop,
            "hard_stop_distance_pct": hard_dist,
            "trail_start_px": trail,
            "defense_distance_pct": defense_dist,
            "hard_stop_defense_overlap": overlap,
            "intraday_brief": _brief_intraday(price, hard_stop, hard_dist, defense, defense_dist, overlap),
            "post_close_brief": _brief_post_close(pnl, ret_pct, hard_dist, defense_dist, overlap),
            "next_day_plan": _brief_next_day(hard_stop, defense, overlap),
        }
    )
    return item


def _brief_intraday(
    price: Optional[float],
    hard_stop: Optional[float],
    hard_dist: Optional[float],
    defense: Optional[float],
    defense_dist: Optional[float],
    overlap: bool,
) -> str:
    if price is None:
        return "盤中防守檢核：現價尚未取得官方收或即時基準，先核對硬停與結構防守是否已建檔。"
    bits = [f"盤中防守檢核：現價 {price:g}"]
    if hard_stop is not None and hard_dist is not None:
        bits.append(f"距 -5% 硬停 {hard_stop:g} 為 {hard_dist:+.1f}%")
    if defense is not None and defense_dist is not None:
        bits.append(f"距結構防守 {defense:g} 為 {defense_dist:+.1f}%")
    if overlap:
        bits.append("-5% 硬停與結構防守幾乎重疊，兩條線請一併看")
    return "；".join(bits) + "。"


def _brief_post_close(
    pnl: Optional[float],
    ret_pct: Optional[float],
    hard_dist: Optional[float],
    defense_dist: Optional[float],
    overlap: bool,
) -> str:
    bits = ["盤後結算檢核"]
    if pnl is not None and ret_pct is not None:
        bits.append(f"帳面損益 {pnl:+.2f}（{ret_pct:+.2f}%）")
    if hard_dist is not None and hard_dist <= 0:
        bits.append("收盤已觸或低於 -5% 硬停刻度")
    elif hard_dist is not None:
        bits.append(f"收盤距硬停 {hard_dist:+.1f}%")
    if defense_dist is not None and defense_dist <= 0:
        bits.append("收盤已觸或低於結構防守")
    if overlap:
        bits.append("硬停與結構防守重疊，結算時勿只看其中一條")
    return "：".join(bits[:1] + ["；".join(bits[1:])]) + "。" if len(bits) > 1 else bits[0] + "：尚無損益數字。"


def _brief_next_day(hard_stop: Optional[float], defense: Optional[float], overlap: bool) -> str:
    bits = ["次日檢核：先對現價與"]
    refs = []
    if hard_stop is not None:
        refs.append(f"-5% 硬停 {hard_stop:g}")
    if defense is not None:
        refs.append(f"結構防守 {defense:g}")
    bits.append("、".join(refs) if refs else "已建檔的硬停／防守刻度")
    if overlap:
        bits.append("兩線重疊時改看較近的那一條有沒有被收盤確認")
    else:
        bits.append("只做客觀距離紀錄，不構成進出場訊號")
    return "；".join([" ".join(bits[:2]), bits[2]]) + "。"


def _concentration(active: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = sum(float(r["invested_amount"] or 0) for r in active)
    by_chain: Dict[str, float] = {}
    by_sid: Dict[str, float] = {}
    for row in active:
        amt = float(row.get("invested_amount") or 0)
        sid = str(row.get("symbol") or "")
        chain = str(row.get("chain") or "未分類")
        by_chain[chain] = by_chain.get(chain, 0.0) + amt
        by_sid[sid] = by_sid.get(sid, 0.0) + amt
    chains = []
    alert = None
    for chain, amt in sorted(by_chain.items(), key=lambda kv: -kv[1]):
        pct = round(amt / total * 100.0, 2) if total else 0.0
        level = None
        if pct > CHAIN_HIGH_PCT:
            level = "high_concentration"
        elif pct > CHAIN_WARN_PCT:
            level = "warning"
        if level and (alert is None or (alert.get("pct") or 0) < pct):
            alert = {"chain": chain, "pct": pct, "level": level}
        chains.append({"chain": chain, "invested_amount": round(amt, 2), "pct": pct, "level": level})
    top_sid, top_amt = (None, 0.0)
    if by_sid:
        top_sid, top_amt = max(by_sid.items(), key=lambda kv: kv[1])
    return {
        "total_invested": round(total, 2),
        "chains": chains,
        "alert": alert,
        "top_symbol": top_sid,
        "top_symbol_pct": round(top_amt / total * 100.0, 2) if total and top_sid else None,
    }


def list_holdings_bundle(
    db_path: str, *, now: Optional[datetime] = None, user_id: str = "owner"
) -> Dict[str, Any]:
    empty = {
        "active": [],
        "closed": [],
        "total_invested": 0.0,
        "total_market_value": None,
        "total_unrealized_pnl": None,
        "concentration": {
            "total_invested": 0.0,
            "chains": [],
            "alert": None,
            "top_symbol": None,
            "top_symbol_pct": None,
        },
        "intraday_brief": "盤中防守檢核：目前沒有進行中持股。",
        "post_close_brief": "盤後結算檢核：目前沒有進行中持股。",
        "next_day_plan": "次日檢核：目前沒有進行中持股。",
    }
    if not db_path or not Path(db_path).is_file():
        return empty
    try:
        with closing(_ro(db_path)) as con:
            if not _table_ok(con, "user_entry_snapshots"):
                return empty
            uid = normalize_user_id(user_id)
            cols = _table_columns(con, "user_entry_snapshots")
            if "user_id" in cols:
                rows = con.execute(
                    "SELECT * FROM user_entry_snapshots WHERE user_id=? ORDER BY id ASC",
                    (uid,),
                ).fetchall()
            elif uid == "owner":
                rows = con.execute(
                    "SELECT * FROM user_entry_snapshots ORDER BY id ASC"
                ).fetchall()
            else:
                rows = []
            packed = [_row_dict(r) for r in rows]
            sids = [str(r.get("symbol") or "").upper() for r in packed if r.get("symbol")]
            quotes = _latest_quotes(con, sids)
            chains = _chain_map(con, sids)
    except sqlite3.Error:
        return empty
    active: List[Dict[str, Any]] = []
    closed: List[Dict[str, Any]] = []
    for row in packed:
        sid = str(row.get("symbol") or "").upper()
        priced = _scale_row(row, (quotes.get(sid) or {}).get("price"), chains.get(sid, ""))
        if str(row.get("status") or STATUS_ACTIVE) == STATUS_CLOSED:
            closed.append(priced)
        else:
            active.append(priced)
    conc = _concentration(active)
    inv = conc["total_invested"]
    mkt_vals = [r.get("market_value") for r in active if r.get("market_value") is not None]
    pnl_vals = [r.get("unrealized_pnl") for r in active if r.get("unrealized_pnl") is not None]
    briefs = [r for r in active[:3]]
    return {
        "active": active,
        "closed": closed,
        "total_invested": inv,
        "total_market_value": round(sum(mkt_vals), 2) if mkt_vals else None,
        "total_unrealized_pnl": round(sum(pnl_vals), 2) if pnl_vals else None,
        "concentration": conc,
        "intraday_brief": " ".join(r["intraday_brief"] for r in briefs) or empty["intraday_brief"],
        "post_close_brief": " ".join(r["post_close_brief"] for r in briefs) or empty["post_close_brief"],
        "next_day_plan": " ".join(r["next_day_plan"] for r in briefs) or empty["next_day_plan"],
    }


def create_holding(
    db_path: str, payload: Dict[str, Any], *, now: Optional[datetime] = None, user_id: str = "owner"
) -> Dict[str, Any]:
    sid = normalize_symbol(payload.get("symbol"))
    cost = _num(payload.get("avg_cost"))
    shares = _int(payload.get("shares"))
    if not sid or cost is None or cost <= 0 or shares is None or shares <= 0:
        raise ValueError("bad_holding")
    stamp = _now_iso(now)
    live = _optional_entry_live(sid)
    fields = {
        "symbol": sid,
        "avg_cost": cost,
        "shares": shares,
        "entry_date": str(payload.get("entry_date") or _today(now)),
        "market_regime": payload.get("market_regime") or live.get("market_regime"),
        "wave_stage": payload.get("wave_stage") or live.get("wave_stage"),
        "defense_px": _num(payload.get("defense_px")) if payload.get("defense_px") is not None else live.get("defense_px"),
        "invalidation_px": _num(payload.get("invalidation_px")) if payload.get("invalidation_px") is not None else live.get("invalidation_px"),
        "confirm_px": _num(payload.get("confirm_px")) if payload.get("confirm_px") is not None else live.get("confirm_px"),
        "vwap_at_entry": _num(payload.get("vwap_at_entry")) if payload.get("vwap_at_entry") is not None else live.get("vwap_at_entry"),
        "outer_ratio_at_entry": _num(payload.get("outer_ratio_at_entry")) if payload.get("outer_ratio_at_entry") is not None else live.get("outer_ratio_at_entry"),
        "note": str(payload.get("note") or ""),
        "status": STATUS_ACTIVE,
        "closed_price": None,
        "closed_at": None,
        "created_at": stamp,
        "updated_at": stamp,
        "user_id": normalize_user_id(user_id),
    }
    _ensure_write_schema(db_path)
    con = _rw(db_path)
    try:
        cur = con.execute(
            "INSERT INTO user_entry_snapshots("
            "user_id,symbol,avg_cost,shares,entry_date,market_regime,wave_stage,defense_px,"
            "invalidation_px,confirm_px,vwap_at_entry,outer_ratio_at_entry,note,status,"
            "closed_price,closed_at,created_at,updated_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                fields["user_id"], fields["symbol"], fields["avg_cost"], fields["shares"], fields["entry_date"],
                fields["market_regime"], fields["wave_stage"], fields["defense_px"],
                fields["invalidation_px"], fields["confirm_px"], fields["vwap_at_entry"],
                fields["outer_ratio_at_entry"], fields["note"], fields["status"],
                fields["closed_price"], fields["closed_at"], fields["created_at"], fields["updated_at"],
            ),
        )
        con.commit()
        fields["id"] = int(cur.lastrowid)
        return fields
    except sqlite3.Error:
        con.rollback()
        raise
    finally:
        con.close()


def update_holding(
    db_path: str, payload: Dict[str, Any], *, now: Optional[datetime] = None, user_id: str = "owner"
) -> Optional[Dict[str, Any]]:
    hid = _int(payload.get("id"))
    if hid is None or hid <= 0:
        raise ValueError("bad_id")
    stamp = _now_iso(now)
    _ensure_write_schema(db_path)
    con = _rw(db_path)
    try:
        uid = normalize_user_id(user_id)
        row = con.execute(
            "SELECT * FROM user_entry_snapshots WHERE id=? AND user_id=?",
            (hid, uid),
        ).fetchone()
        if row is None:
            return None
        data = _row_dict(row)
        if payload.get("avg_cost") is not None:
            cost = _num(payload.get("avg_cost"))
            if cost is None or cost <= 0:
                raise ValueError("bad_holding")
            data["avg_cost"] = cost
        if payload.get("shares") is not None:
            shares = _int(payload.get("shares"))
            if shares is None or shares <= 0:
                raise ValueError("bad_holding")
            data["shares"] = shares
        if "note" in payload:
            data["note"] = str(payload.get("note") or "")
        closing_px = payload.get("closed_price")
        want_close = str(payload.get("status") or "").lower() == STATUS_CLOSED or closing_px is not None
        if want_close:
            data["status"] = STATUS_CLOSED
            data["closed_price"] = _num(closing_px)
            data["closed_at"] = str(payload.get("closed_at") or stamp)
        data["updated_at"] = stamp
        con.execute(
            "UPDATE user_entry_snapshots SET avg_cost=?, shares=?, note=?, status=?,"
            " closed_price=?, closed_at=?, updated_at=? WHERE id=? AND user_id=?",
            (
                data["avg_cost"], data["shares"], data["note"], data["status"],
                data["closed_price"], data["closed_at"], data["updated_at"], hid, uid,
            ),
        )
        con.commit()
        return data
    except sqlite3.Error:
        con.rollback()
        raise
    finally:
        con.close()


def delete_holding(db_path: str, holding_id: Any, *, user_id: str = "owner") -> bool:
    hid = _int(holding_id)
    if hid is None or hid <= 0:
        raise ValueError("bad_id")
    _ensure_write_schema(db_path)
    con = _rw(db_path)
    try:
        cur = con.execute(
            "DELETE FROM user_entry_snapshots WHERE id=? AND user_id=?",
            (hid, normalize_user_id(user_id)),
        )
        con.commit()
        return cur.rowcount > 0
    except sqlite3.Error:
        con.rollback()
        raise
    finally:
        con.close()


def list_watchlist_notes(
    db_path: str, *, now: Optional[datetime] = None, user_id: str = "owner"
) -> List[Dict[str, Any]]:
    if not db_path or not Path(db_path).is_file():
        return []
    today = _today(now)
    try:
        with closing(_ro(db_path)) as con:
            if not _table_ok(con, "user_watchlist_notes"):
                return []
            uid = normalize_user_id(user_id)
            cols = _table_columns(con, "user_watchlist_notes")
            if "user_id" in cols:
                raw_rows = con.execute(
                    "SELECT * FROM user_watchlist_notes WHERE user_id=? ORDER BY symbol",
                    (uid,),
                ).fetchall()
            elif uid == "owner":
                raw_rows = con.execute(
                    "SELECT * FROM user_watchlist_notes ORDER BY symbol"
                ).fetchall()
            else:
                raw_rows = []
            rows = [_row_dict(r) for r in raw_rows]
            sids = [str(r.get("symbol") or "").upper() for r in rows]
            quotes = _latest_quotes(con, sids)
    except sqlite3.Error:
        return []
    out = []
    for row in rows:
        sid = str(row.get("symbol") or "").upper()
        px = (quotes.get(sid) or {}).get("price")
        lock = _num(row.get("lock_price"))
        review = str(row.get("target_review_date") or "").strip()
        item = dict(row)
        item["last_price"] = px
        item["lock_change_pct"] = _pct(px, lock) if lock else None
        item["review_due"] = bool(review) and review <= today
        item["custom_industry"] = str(row.get("custom_industry") or "")
        out.append(item)
    return out


def upsert_watchlist_note(
    db_path: str, payload: Dict[str, Any], *, now: Optional[datetime] = None, user_id: str = "owner"
) -> Dict[str, Any]:
    sid = normalize_symbol(payload.get("symbol"))
    star = str(payload.get("star_level") or "watch").strip().lower()
    if not sid:
        raise ValueError("bad_symbol")
    if star not in STAR_LEVELS:
        raise ValueError("bad_star_level")
    stamp = _now_iso(now)
    fields = {
        "symbol": sid,
        "star_level": star,
        "custom_group": str(payload.get("custom_group") or ""),
        "custom_industry": str(payload.get("custom_industry") or ""),
        "lock_price": _num(payload.get("lock_price")),
        "lock_date": str(payload.get("lock_date") or "") or None,
        "target_review_date": str(payload.get("target_review_date") or "") or None,
        "target_pullback_low": _num(payload.get("target_pullback_low")),
        "target_pullback_high": _num(payload.get("target_pullback_high")),
        "target_vol_lots": _num(payload.get("target_vol_lots")),
        "note": str(payload.get("note") or ""),
        "updated_at": stamp,
        "user_id": normalize_user_id(user_id),
    }
    _ensure_write_schema(db_path)
    con = _rw(db_path)
    try:
        con.execute(
            "INSERT INTO user_watchlist_notes("
            "user_id,symbol,star_level,custom_group,custom_industry,lock_price,lock_date,"
            "target_review_date,target_pullback_low,target_pullback_high,target_vol_lots,"
            "note,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(user_id, symbol) DO UPDATE SET "
            "star_level=excluded.star_level, custom_group=excluded.custom_group,"
            "custom_industry=excluded.custom_industry, lock_price=excluded.lock_price,"
            "lock_date=excluded.lock_date, target_review_date=excluded.target_review_date,"
            "target_pullback_low=excluded.target_pullback_low,"
            "target_pullback_high=excluded.target_pullback_high,"
            "target_vol_lots=excluded.target_vol_lots, note=excluded.note,"
            "updated_at=excluded.updated_at",
            (
                fields["user_id"], fields["symbol"], fields["star_level"], fields["custom_group"],
                fields["custom_industry"], fields["lock_price"], fields["lock_date"],
                fields["target_review_date"], fields["target_pullback_low"],
                fields["target_pullback_high"], fields["target_vol_lots"],
                fields["note"], fields["updated_at"],
            ),
        )
        con.commit()
        return fields
    except sqlite3.Error:
        con.rollback()
        raise
    finally:
        con.close()


def delete_watchlist_note(db_path: str, symbol: Any, *, user_id: str = "owner") -> bool:
    sid = normalize_symbol(symbol)
    if not sid:
        raise ValueError("bad_symbol")
    _ensure_write_schema(db_path)
    con = _rw(db_path)
    try:
        cur = con.execute(
            "DELETE FROM user_watchlist_notes WHERE user_id=? AND symbol=?",
            (normalize_user_id(user_id), sid),
        )
        con.commit()
        return cur.rowcount > 0
    except sqlite3.Error:
        con.rollback()
        raise
    finally:
        con.close()


def export_personal_bundle(
    db_path: str, *, now: Optional[datetime] = None, user_id: str = "owner"
) -> Dict[str, Any]:
    holdings = list_holdings_bundle(db_path, now=now, user_id=user_id)
    notes = list_watchlist_notes(db_path, now=now, user_id=user_id)
    return {
        "schema_version": SCHEMA_VERSION,
        "exported_at": _now_iso(now),
        "holdings": {"active": holdings.get("active") or [], "closed": holdings.get("closed") or []},
        "watchlist_notes": notes,
    }


PERSONAL_EXPORT_TABLES = (
    "user_entry_snapshots",
    "user_watchlist_notes",
    "user_holdings",
    "user_watchlist",
    "user_watchlist_categories",
)
_BUNDLE_REQUIRED = {
    "user_entry_snapshots": ("symbol", "avg_cost", "shares", "status"),
    "user_watchlist_notes": ("symbol", "star_level"),
    "user_holdings": ("symbol",),
    "user_watchlist": ("symbol",),
    "user_watchlist_categories": ("name",),
}


def _normalize_category_name(name: Any) -> str:
    return str(name or "").strip()


def list_watchlist_categories(
    conn: sqlite3.Connection, user_id: str = "owner"
) -> List[Dict[str, Any]]:
    uid = normalize_user_id(user_id)
    if not _table_ok(conn, "user_watchlist_categories"):
        return []
    rows = conn.execute(
        "SELECT * FROM user_watchlist_categories WHERE user_id=? "
        "ORDER BY sort_order ASC, name ASC",
        (uid,),
    ).fetchall()
    out = []
    for row in rows:
        item = _row_dict(row)
        name = str(item.get("name") or "")
        n = 0
        if _table_ok(conn, "user_watchlist_notes"):
            n = int(
                conn.execute(
                    "SELECT COUNT(*) FROM user_watchlist_notes "
                    "WHERE user_id=? AND custom_group=?",
                    (uid, name),
                ).fetchone()[0]
            )
        item["stock_count"] = n
        out.append(item)
    return out


def create_watchlist_category(
    conn: sqlite3.Connection,
    name: Any,
    user_id: str = "owner",
    color: str = "",
    sort_order: int = 0,
) -> Dict[str, Any]:
    uid = normalize_user_id(user_id)
    label = _normalize_category_name(name)
    if not label:
        raise ValueError("bad_name")
    stamp = _now_iso()
    order = _int(sort_order)
    if order is None:
        order = 0
    try:
        cur = conn.execute(
            "INSERT INTO user_watchlist_categories("
            "user_id,name,sort_order,color,created_at,updated_at"
            ") VALUES (?,?,?,?,?,?)",
            (uid, label, order, str(color or ""), stamp, stamp),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError("duplicate_name") from exc
    return {
        "id": int(cur.lastrowid),
        "user_id": uid,
        "name": label,
        "sort_order": order,
        "color": str(color or ""),
        "created_at": stamp,
        "updated_at": stamp,
        "stock_count": 0,
    }


def rename_watchlist_category(
    conn: sqlite3.Connection,
    old_name: Any,
    new_name: Any,
    user_id: str = "owner",
    color: Optional[str] = None,
    sort_order: Optional[int] = None,
) -> Dict[str, Any]:
    uid = normalize_user_id(user_id)
    src = _normalize_category_name(old_name)
    dest = _normalize_category_name(new_name) or src
    if not src or not dest:
        raise ValueError("bad_name")
    row = conn.execute(
        "SELECT * FROM user_watchlist_categories WHERE user_id=? AND name=?",
        (uid, src),
    ).fetchone()
    if row is None:
        raise ValueError("not_found")
    data = _row_dict(row)
    if dest != src:
        clash = conn.execute(
            "SELECT 1 FROM user_watchlist_categories WHERE user_id=? AND name=?",
            (uid, dest),
        ).fetchone()
        if clash:
            raise ValueError("duplicate_name")
    stamp = _now_iso()
    new_color = data.get("color") if color is None else str(color or "")
    new_order = data.get("sort_order") if sort_order is None else _int(sort_order)
    if new_order is None:
        new_order = 0
    conn.execute(
        "UPDATE user_watchlist_categories SET name=?, color=?, sort_order=?, updated_at=? "
        "WHERE user_id=? AND name=?",
        (dest, new_color, new_order, stamp, uid, src),
    )
    if dest != src and _table_ok(conn, "user_watchlist_notes"):
        conn.execute(
            "UPDATE user_watchlist_notes SET custom_group=? "
            "WHERE user_id=? AND custom_group=?",
            (dest, uid, src),
        )
    data.update(
        {"name": dest, "color": new_color, "sort_order": new_order, "updated_at": stamp}
    )
    return data


def delete_watchlist_category(
    conn: sqlite3.Connection, name: Any, user_id: str = "owner"
) -> bool:
    uid = normalize_user_id(user_id)
    label = _normalize_category_name(name)
    if not label:
        raise ValueError("bad_name")
    cur = conn.execute(
        "DELETE FROM user_watchlist_categories WHERE user_id=? AND name=?",
        (uid, label),
    )
    if _table_ok(conn, "user_watchlist_notes"):
        conn.execute(
            "UPDATE user_watchlist_notes SET custom_group='' "
            "WHERE user_id=? AND custom_group=?",
            (uid, label),
        )
    return cur.rowcount > 0


def dump_personal_tables_readonly(
    db_path: str, *, now: Optional[datetime] = None, user_id: Optional[str] = None
) -> Dict[str, Any]:
    """GET 風格唯讀匯出：缺表當空、不建表、不寫庫。給加密備份用。未傳 user_id 匯出全部列。"""
    tables: Dict[str, Any] = {}
    empty = {
        "schema_version": SCHEMA_VERSION,
        "exported_at": _now_iso(now),
        "tables": {name: {"count": 0, "rows": []} for name in PERSONAL_EXPORT_TABLES},
    }
    uid = None if user_id is None else normalize_user_id(user_id)
    if not db_path or not Path(db_path).is_file():
        return empty
    try:
        with closing(_ro(db_path)) as con:
            for name in PERSONAL_EXPORT_TABLES:
                if not _table_ok(con, name):
                    tables[name] = {"count": 0, "rows": []}
                    continue
                try:
                    cols = _table_columns(con, name)
                    if uid is not None and "user_id" in cols:
                        raw = con.execute(
                            f'SELECT * FROM "{name}" WHERE user_id=?', (uid,)
                        ).fetchall()
                    else:
                        raw = con.execute(f'SELECT * FROM "{name}"').fetchall()
                    rows = [_row_dict(r) for r in raw]
                except sqlite3.Error:
                    rows = []
                tables[name] = {"count": len(rows), "rows": rows}
    except sqlite3.Error:
        return empty
    return {
        "schema_version": SCHEMA_VERSION,
        "exported_at": _now_iso(now),
        "tables": tables,
    }


def verify_exported_bundle(bundle: Dict[str, Any]) -> Dict[str, Any]:
    """核對備份信封筆數與必要欄，不回寫資料庫。舊包缺分類表視為空陣列。"""
    tables = (bundle or {}).get("tables") or {}
    counts: Dict[str, int] = {}
    missing: list = []
    for name in PERSONAL_EXPORT_TABLES:
        if name == "user_watchlist_categories" and name not in tables:
            counts[name] = 0
            continue
        block = tables.get(name) or {}
        rows = list(block.get("rows") or [])
        declared = int(block.get("count") or 0)
        n = len(rows)
        counts[name] = n
        if declared and declared != n:
            missing.append(f"{name}:count")
        need = _BUNDLE_REQUIRED.get(name) or ()
        for row in rows:
            if not isinstance(row, dict):
                missing.append(f"{name}:row")
                continue
            for field in need:
                if field not in row:
                    missing.append(f"{name}:{field}")
                    break
    ok = not missing and int(bundle.get("schema_version") or 0) >= 1
    return {
        "ok": ok,
        "reason": "" if ok else "integrity",
        "counts": counts,
        "missing_fields": missing,
    }


def restore_personal_tables_from_bundle(
    conn: sqlite3.Connection,
    bundle: Dict[str, Any],
    *,
    user_id: str = "owner",
    mode: str = "replace_user",
) -> Dict[str, Any]:
    """單一交易原子還原白名單個人表。非白名單／行情表一律忽略。"""
    if mode != "replace_user":
        raise ValueError("bad_mode")
    check = verify_exported_bundle(bundle)
    if not check.get("ok"):
        raise ValueError("integrity")
    uid = normalize_user_id(user_id)
    from db_migrations import _m018_personal_ledger_and_tug_eod, _m020_personal_userid_and_categories

    _m018_personal_ledger_and_tug_eod(conn)
    _m020_personal_userid_and_categories(conn)
    tables = (bundle or {}).get("tables") or {}
    restored: Dict[str, int] = {}
    try:
        conn.commit()
    except sqlite3.Error:
        pass
    conn.execute("BEGIN IMMEDIATE")
    try:
        for name in (
            "user_entry_snapshots",
            "user_watchlist_notes",
            "user_watchlist_categories",
            "user_holdings",
            "user_watchlist",
        ):
            if name not in RESTORE_WHITELIST:
                continue
            if not _table_ok(conn, name):
                continue
            cols = _table_columns(conn, name)
            if "user_id" in cols:
                conn.execute(f'DELETE FROM "{name}" WHERE user_id=?', (uid,))
            elif uid == "owner":
                conn.execute(f'DELETE FROM "{name}"')
            else:
                restored[name] = 0
                continue
            if name not in tables:
                restored[name] = 0
                continue
            rows = list((tables.get(name) or {}).get("rows") or [])
            n = 0
            skip_cols = {"id"}
            write_cols = [c for c in cols if c not in skip_cols]
            for raw in rows:
                if not isinstance(raw, dict):
                    raise ValueError("integrity")
                payload = {k: v for k, v in raw.items() if k in write_cols}
                payload["user_id"] = uid if "user_id" in cols else payload.get("user_id")
                use = [c for c in write_cols if c in payload or c == "user_id"]
                if "user_id" not in cols:
                    use = [c for c in use if c != "user_id"]
                if not use:
                    continue
                marks = ",".join("?" * len(use))
                quoted = ",".join(f'"{c}"' for c in use)
                values = tuple(payload.get(c) if c != "user_id" else uid for c in use)
                conn.execute(
                    f'INSERT INTO "{name}" ({quoted}) VALUES ({marks})',
                    values,
                )
                n += 1
            restored[name] = n
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {
        "ok": True,
        "user_id": uid,
        "verify": check,
        "restored": restored,
    }


def upsert_tug_eod_snapshot(db_path: str, symbol: str, trade_date: str,
                            payload: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """13:30 收盤拔河定格；冪等建表後 INSERT OR REPLACE。timeout=5＋busy_timeout=5000。"""
    sid = normalize_symbol(symbol)
    day = str(trade_date or "").replace("-", "")[:8]
    if not sid or len(day) != 8 or not day.isdigit() or not db_path:
        return None
    body = dict(payload or {})
    captured = str(body.get("captured_at") or _now_iso())
    row = {
        "trade_date": day,
        "symbol": sid,
        "outer_ratio": _num(body.get("outer_ratio")),
        "inner_ratio": _num(body.get("inner_ratio")),
        "net_buy_5m": _num(body.get("net_buy_5m")),
        "vwap": _num(body.get("vwap")),
        "large_buy_cnt": _int(body.get("large_buy_cnt") if body.get("large_buy_cnt") is not None else body.get("large_order_buy")),
        "large_sell_cnt": _int(body.get("large_sell_cnt") if body.get("large_sell_cnt") is not None else body.get("large_order_sell")),
        "close_px": _num(body.get("close_px") if body.get("close_px") is not None else body.get("close")),
        "source": str(body.get("source") or "eod"),
        "captured_at": captured,
    }
    _ensure_write_schema(db_path)
    con = _rw(db_path)
    try:
        con.execute(
            "INSERT OR REPLACE INTO intraday_tug_eod_snapshot("
            "trade_date,symbol,outer_ratio,inner_ratio,net_buy_5m,vwap,"
            "large_buy_cnt,large_sell_cnt,close_px,source,captured_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                row["trade_date"], row["symbol"], row["outer_ratio"], row["inner_ratio"],
                row["net_buy_5m"], row["vwap"], row["large_buy_cnt"], row["large_sell_cnt"],
                row["close_px"], row["source"], row["captured_at"],
            ),
        )
        con.commit()
    except sqlite3.Error:
        con.rollback()
        raise
    finally:
        con.close()
    return row


def read_latest_tug_eod_snapshot(db_path: str, symbol: str) -> Optional[Dict[str, Any]]:
    sid = normalize_symbol(symbol)
    if not sid or not db_path or not Path(db_path).is_file():
        return None
    try:
        with closing(_ro(db_path)) as con:
            if not _table_ok(con, "intraday_tug_eod_snapshot"):
                return None
            row = con.execute(
                "SELECT * FROM intraday_tug_eod_snapshot WHERE symbol=? "
                "ORDER BY trade_date DESC LIMIT 1",
                (sid,),
            ).fetchone()
    except sqlite3.Error:
        return None
    return _row_dict(row) if row else None
