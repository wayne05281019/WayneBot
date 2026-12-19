"""30 分／60 分覆蓋與聚合。只讀寫既有 minute_bars，不改 daily_quotes。

時間戳採左邊界：09:00 代表 09:00 起那一根。上市櫃尾盤 13:00–13:30
收成當日最後一根 60 分，標記 13:00；既有庫若另有 13:30 收盤撮合柱，讀取時併入這根。缺檔不拿日 K 充數。
"""
from __future__ import annotations

import os
import sqlite3
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

CORE_SIDS = ("2330", "2317", "2408", "7717", "8046", "1260", "TWII")
KEEP_SIDS = ("SOX",)
LISTED_30 = ("0900", "0930", "1000", "1030", "1100", "1130", "1200", "1230", "1300")
EMERGING_30 = LISTED_30 + ("1330", "1400", "1430")
LISTED_60 = ("0900", "1000", "1100", "1200", "1300")
EMERGING_60 = ("0900", "1000", "1100", "1200", "1300", "1400")


def _clock(ts: Any) -> str:
    text = "".join(ch for ch in str(ts or "") if ch.isdigit())
    return text[8:12] if len(text) >= 12 else ""


def _day(ts: Any) -> str:
    text = "".join(ch for ch in str(ts or "") if ch.isdigit())
    return text[:8] if len(text) >= 8 else ""


def _bar(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        ts = "".join(ch for ch in str(raw.get("t") or raw.get("ts") or "") if ch.isdigit())
        row = {
            "t": ts,
            "o": float(raw["o"]),
            "h": float(raw["h"]),
            "l": float(raw["l"]),
            "c": float(raw["c"]),
            "v": float(raw.get("v") or 0),
        }
    except (TypeError, ValueError, KeyError):
        return None
    if len(ts) < 12 or row["c"] <= 0:
        return None
    return row


def session_kind(market: str = "") -> str:
    key = str(market or "").strip().upper()
    if key in {"EM", "EMG", "EMERGING", "興櫃"}:
        return "emerging"
    if key in {"SOX", "^SOX", "US"}:
        return "us"
    if key in {"TWII", "OTC", "INDEX", "TPEX", "^TWII", "TWOII"}:
        return "index"
    return "listed"


def _clocks_30(kind: str) -> Tuple[str, ...]:
    return EMERGING_30 if kind == "emerging" else LISTED_30


def _clocks_60(kind: str) -> Tuple[str, ...]:
    return EMERGING_60 if kind == "emerging" else LISTED_60


def clean_session_bars(bars: Sequence[Dict[str, Any]], *, interval: str, market: str = "") -> List[Dict[str, Any]]:
    """只留該市場時段內的整點／半點柱。零量十字且非整段最後一根則丟棄。"""
    kind = session_kind(market)
    allow = set(_clocks_30(kind) if str(interval) in {"30", "30m"} else _clocks_60(kind))
    if kind == "index" and str(interval) in {"60", "60m"}:
        allow = set(LISTED_60)
    out: List[Dict[str, Any]] = []
    pending_close: Dict[str, Dict[str, Any]] = {}
    for raw in bars or []:
        row = _bar(raw if isinstance(raw, dict) else {})
        if row is None:
            continue
        clock = _clock(row["t"])
        day = _day(row["t"])
        if kind == "us":
            if row["v"] <= 0 and row["h"] == row["l"] == row["o"] == row["c"]:
                continue
            out.append(row)
            continue
        close_clock = "1500" if kind == "emerging" else "1330"
        if clock == close_clock and kind != "emerging":
            row = dict(row)
            row["bar_role"] = "close_print"
            pending_close[day] = row
            if str(interval) in {"30", "30m"}:
                out.append(row)
            continue
        if clock not in allow:
            # 離格且零量的雜棒直接丟棄，不併進正式時段。
            continue
        if row["v"] <= 0 and row["h"] == row["l"] == row["o"] == row["c"] and clock != close_clock:
            continue
        row = dict(row)
        row.setdefault("bar_role", "close_print" if clock == close_clock else "regular")
        out.append(row)
    if pending_close:
        by_day = {}
        for row in out:
            by_day.setdefault(_day(row["t"]), []).append(row)
        for day, close_bar in pending_close.items():
            rows = by_day.get(day) or []
            last = next((item for item in reversed(rows) if _clock(item["t"]) == "1300"), None)
            if last is None:
                merged = dict(close_bar)
                merged["t"] = f"{day}1300"
                out.append(merged)
            else:
                last["h"] = max(last["h"], close_bar["h"])
                last["l"] = min(last["l"], close_bar["l"])
                last["c"] = close_bar["c"]
                last["v"] += close_bar["v"]
    out.sort(key=lambda item: item["t"])
    return out


def aggregate_30m_to_60m(
    bars_30m: Sequence[Dict[str, Any]],
    *,
    market: str = "",
) -> List[Dict[str, Any]]:
    """依交易日與市場時段，把 30 分聚成 60 分。

    上市／上櫃：9 根 30 分 → 5 根 60 分，13:00–13:30 單獨收成當日最後一根。
    興櫃：12 根 30 分 → 6 根 60 分。
    開高低收與成交量守恆；缺根只聚合已有的 30 分，不拿日 K 補。
    """
    kind = session_kind(market)
    cleaned = clean_session_bars(bars_30m, interval="30", market=market)
    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for row in cleaned:
        day = _day(row["t"])
        clock = _clock(row["t"])
        if kind == "emerging":
            hour = clock[:2]
            stamp = f"{day}{hour}00"
        elif clock >= "1300":
            stamp = f"{day}1300"
        else:
            stamp = f"{day}{clock[:2]}00"
        buckets.setdefault(stamp, []).append(row)
    out: List[Dict[str, Any]] = []
    for stamp in sorted(buckets):
        chunk = buckets[stamp]
        out.append({
            "t": stamp,
            "o": chunk[0]["o"],
            "h": max(item["h"] for item in chunk),
            "l": min(item["l"] for item in chunk),
            "c": chunk[-1]["c"],
            "v": float(sum(item["v"] for item in chunk)),
            "bar_role": "regular",
            "trade_date": _day(stamp),
            "source": "aggregated_from_30m",
        })
    return out


def day_coverage(
    bars: Sequence[Dict[str, Any]],
    ymd: str,
    *,
    interval: str,
    market: str = "",
) -> Dict[str, Any]:
    day = "".join(ch for ch in str(ymd or "") if ch.isdigit())[:8]
    kind = session_kind(market)
    if kind == "us":
        need = 1
    else:
        need = len(_clocks_30(kind) if str(interval) in {"30", "30m"} else _clocks_60(kind))
    rows = [
        row for row in clean_session_bars(bars, interval=interval, market=market)
        if _day(row["t"]) == day and str(row.get("bar_role") or "regular") != "close_print"
    ]
    status = "unavailable"
    if rows:
        status = "ok" if len(rows) >= need else "partial"
    return {
        "status": status,
        "count": len(rows),
        "need": need,
        "from": rows[0]["t"] if rows else None,
        "to": rows[-1]["t"] if rows else None,
        "high": max((row["h"] for row in rows), default=None),
        "low": min((row["l"] for row in rows), default=None),
        "volume": float(sum(row["v"] for row in rows)) if rows else 0.0,
    }


def resolve_60m_bars(
    bars_60m: Sequence[Dict[str, Any]],
    bars_30m: Sequence[Dict[str, Any]],
    *,
    market: str = "",
) -> Dict[str, Any]:
    """有穩定 30 分就用聚合 60 分；否則保留原生 60 分；都沒有就 unavailable。"""
    if session_kind(market) == "us":
        native = clean_session_bars(bars_60m, interval="60", market=market)
        if native:
            return {"bars": native, "intraday_source": "native_60m"}
        return {"bars": [], "intraday_source": "unavailable"}
    aggregated = aggregate_30m_to_60m(bars_30m, market=market)
    native = clean_session_bars(bars_60m, interval="60", market=market)
    stable = False
    if aggregated:
        last_day = _day(aggregated[-1]["t"])
        cov = day_coverage(bars_30m, last_day, interval="30", market=market)
        stable = cov["count"] >= max(6, int(cov["need"]) - 2)
    if aggregated and (stable or not native):
        return {"bars": aggregated, "intraday_source": "aggregated_from_30m"}
    if native:
        return {"bars": native, "intraday_source": "native_60m"}
    return {"bars": [], "intraday_source": "unavailable"}


def _market_of(symbol: str, db_path: str) -> str:
    sid = str(symbol or "").strip().upper()
    if sid in {"SOX", "^SOX"}:
        return "us"
    if sid in {"TWII", "OTC", "TWOII"}:
        return "index"
    try:
        conn = sqlite3.connect(db_path)
        hit = conn.execute("SELECT 1 FROM emerging_quotes WHERE stock_id=? LIMIT 1", (sid,)).fetchone()
        conn.close()
        if hit:
            return "emerging"
    except Exception:
        pass
    try:
        from stock_links import quote_market

        raw = str(quote_market(symbol, db_path) or "").upper()
    except Exception:
        raw = ""
    if raw in {"EM", "EMERGING"}:
        return "emerging"
    if raw in {"TWO", "TPEX", "OTC"}:
        return "tpex"
    return "twse"


def load_native_minutes(symbol: str, interval: str, db_path: str) -> List[Dict[str, Any]]:
    from kline_hop import load_minute_bars

    if str(interval) in {"30", "30m"}:
        stored = _load_interval(symbol, "30", db_path)
        if stored:
            return stored
        return list(load_minute_bars(symbol, "30", db_path) or [])
    return list(load_minute_bars(symbol, interval, db_path) or [])


def _load_interval(symbol: str, interval: str, db_path: str) -> List[Dict[str, Any]]:
    if not db_path:
        return []
    try:
        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            "SELECT ts, o, h, l, c, v FROM minute_bars WHERE stock_id=? AND interval=? ORDER BY ts",
            (str(symbol), str(interval)),
        ).fetchall()
        conn.close()
    except Exception:
        return []
    out = []
    for ts, o, h, l, c, v in rows:
        item = _bar({"t": ts, "o": o, "h": h, "l": l, "c": c, "v": v})
        if item:
            out.append(item)
    return out


def scanner_top_symbols(db_path: str, as_of: str, limit: int = 10) -> List[str]:
    from setup_scanner import scan_setup_candidates

    result = scan_setup_candidates(db_path, as_of_date=as_of)
    out = []
    for row in result.get("candidates") or []:
        sid = str(row.get("symbol") or "")
        if sid and sid not in out:
            out.append(sid)
        if len(out) >= limit:
            break
    return out


def coverage_universe(db_path: str, as_of: str) -> List[str]:
    seen: List[str] = []
    for sid in list(CORE_SIDS) + list(KEEP_SIDS) + scanner_top_symbols(db_path, as_of):
        if sid not in seen:
            seen.append(sid)
    return seen


def refresh_coverage_minutes(
    db_path: str,
    *,
    as_of: str = "",
    symbols: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """盤後／盤中補 30 分與 60 分。興櫃或無來源誠實標記，不中斷整批。"""
    stats: Dict[str, Any] = {"ok": False, "saved": 0, "rows": []}
    path = str(db_path or "").strip()
    if not path:
        return stats
    if os.getenv("PYTEST_CURRENT_TEST") and os.getenv("WAYNE_ALLOW_MINUTES") != "1":
        return {**stats, "skipped": "pytest"}
    from kline_hop import fetch_yahoo_minutes, save_minute_bars
    from setup_scanner import latest_complete_date

    day = "".join(ch for ch in str(as_of or "") if ch.isdigit())[:8] or str(latest_complete_date(path) or "")
    names = list(symbols) if symbols else coverage_universe(path, day)
    saved = 0
    rows = []
    for sid in names:
        market = _market_of(sid, path)
        item: Dict[str, Any] = {"symbol": sid, "market": market, "as_of": day}
        try:
            bars30 = fetch_yahoo_minutes(sid, "30", path) or []
            bars60 = fetch_yahoo_minutes(sid, "60", path) or []
        except Exception as exc:
            item.update({"intraday_source": "unavailable", "missing_reason": str(exc)[:120]})
            rows.append(item)
            continue
        if bars30:
            saved += save_minute_bars(sid, "30", bars30, path, source="yahoo")
        resolved = resolve_60m_bars(bars60, bars30, market=market)
        if resolved["intraday_source"] == "aggregated_from_30m":
            saved += save_minute_bars(sid, "60", resolved["bars"], path, source="aggregated_from_30m")
        cov30 = day_coverage(bars30, day, interval="30", market=market)
        cov60 = day_coverage(resolved["bars"], day, interval="60", market=market)
        reason = None
        if cov30["status"] == "unavailable" and cov60["status"] == "unavailable":
            reason = "emerging_no_minute_source" if market == "emerging" else "minute_source_empty"
        item.update({
            "count_30m": cov30["count"],
            "count_60m": cov60["count"],
            "from_30m": cov30["from"],
            "to_30m": cov30["to"],
            "from_60m": cov60["from"],
            "to_60m": cov60["to"],
            "intraday_source": resolved["intraday_source"] if cov60["count"] else "unavailable",
            "missing_reason": reason,
        })
        rows.append(item)
    stats.update({"ok": True, "saved": saved, "as_of": day, "rows": rows})
    return stats


def purge_offgrid_zero_bars(db_path: str) -> Dict[str, int]:
    """冪等清除離格且 volume=0 的雜棒。不刪 13:30／15:00 收盤參考棒。"""
    before = after = 0
    if not db_path:
        return {"before": 0, "after": 0, "deleted": 0}
    conn = sqlite3.connect(db_path, timeout=15.0)
    try:
        try:
            before = int(conn.execute("SELECT COUNT(*) FROM minute_bars").fetchone()[0])
        except sqlite3.Error:
            return {"before": 0, "after": 0, "deleted": 0}
        emerging = set()
        try:
            emerging = {str(r[0]) for r in conn.execute("SELECT DISTINCT stock_id FROM emerging_quotes")}
        except sqlite3.Error:
            emerging = set()
        rows = conn.execute("SELECT rowid, stock_id, interval, ts, v FROM minute_bars WHERE v<=0").fetchall()
        drop = []
        listed_ok = set(LISTED_30) | set(LISTED_60) | {"1330"}
        emerging_ok = set(EMERGING_30) | set(EMERGING_60) | {"1500"}
        for rowid, sid, interval, ts, vol in rows:
            clock = _clock(ts)
            allow = emerging_ok if str(sid) in emerging else listed_ok
            if clock in allow:
                continue
            drop.append(rowid)
        if drop:
            conn.executemany("DELETE FROM minute_bars WHERE rowid=?", [(i,) for i in drop])
            conn.commit()
        after = int(conn.execute("SELECT COUNT(*) FROM minute_bars").fetchone()[0])
    finally:
        conn.close()
    return {"before": before, "after": after, "deleted": before - after}


_COVERAGE_CACHE: Dict[str, Any] = {"at": 0.0, "payload": None}


def intraday_coverage_summary(db_path: str) -> Dict[str, Any]:
    """給 /health 的輕量摘要。不快取個股清單，不回路徑。"""
    import time

    now = time.time()
    cached = _COVERAGE_CACHE.get("payload")
    if cached is not None and now - float(_COVERAGE_CACHE.get("at") or 0) < 60:
        return dict(cached)
    empty = {"latest_date": None, "symbols_30m": 0, "symbols_60m": 0, "last_refresh_at": None, "missing_symbols_count": 0}
    if not db_path:
        return empty
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        try:
            day_row = conn.execute("SELECT MAX(substr(ts,1,8)) FROM minute_bars").fetchone()
            day = str(day_row[0] or "") if day_row else ""
            if not day:
                _COVERAGE_CACHE.update({"at": now, "payload": empty})
                return dict(empty)
            n30 = int(conn.execute(
                "SELECT COUNT(DISTINCT stock_id) FROM minute_bars WHERE interval='30' AND substr(ts,1,8)=?",
                (day,),
            ).fetchone()[0])
            n60 = int(conn.execute(
                "SELECT COUNT(DISTINCT stock_id) FROM minute_bars WHERE interval='60' AND substr(ts,1,8)=?",
                (day,),
            ).fetchone()[0])
            have = {
                str(r[0])
                for r in conn.execute(
                    "SELECT DISTINCT stock_id FROM minute_bars WHERE interval='30' AND substr(ts,1,8)=?",
                    (day,),
                )
            }
        finally:
            conn.close()
    except Exception:
        return empty
    missing = sum(1 for sid in CORE_SIDS if sid not in have and sid != "1260")
    out = {
        "latest_date": day,
        "symbols_30m": n30,
        "symbols_60m": n60,
        "last_refresh_at": None,
        "missing_symbols_count": missing,
    }
    _COVERAGE_CACHE.update({"at": now, "payload": out})
    return dict(out)


def catch_up_intraday_if_missing(db_path: str) -> Dict[str, Any]:
    """盤後才部署時，背景補最新完整日的 30/60 分。冪等，不阻塞呼叫端。"""
    from setup_scanner import latest_complete_date

    day = str(latest_complete_date(db_path) or "")
    summary = intraday_coverage_summary(db_path)
    if day and summary.get("latest_date") == day and int(summary.get("missing_symbols_count") or 0) == 0:
        return {"ok": True, "skipped": "already_covered", "as_of": day}
    return refresh_coverage_minutes(db_path, as_of=day)
