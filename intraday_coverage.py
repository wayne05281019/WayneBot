"""30 分／60 分覆蓋與聚合。只讀寫既有 minute_bars，不改 daily_quotes。

時間戳採左邊界：09:00 代表 09:00 起那一根。上市櫃尾盤 13:00–13:30
收成當日最後一根 60 分，標記 13:00；既有庫若另有 13:30 收盤撮合柱，讀取時併入這根。缺檔不拿日 K 充數。
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger("WayneBot.IntradayCoverage")
_TAIPEI = timezone(timedelta(hours=8))
_WRITE_LOCK = threading.Lock()
_BOOT_WRITES_DONE = threading.Event()
_REFRESH_STATE_NAME = "intraday_coverage_refresh.json"
_US_SIDS = {"SOX", "^SOX"}

CORE_SIDS = ("2330", "2317", "2408", "7717", "8046", "1260", "TWII")
KEEP_SIDS = ("SOX",)
LISTED_30 = ("0900", "0930", "1000", "1030", "1100", "1130", "1200", "1230", "1300")
EMERGING_30 = LISTED_30 + ("1330", "1400", "1430")
LISTED_60 = ("0900", "1000", "1100", "1200", "1300")
EMERGING_60 = ("0900", "1000", "1100", "1200", "1300", "1400")
LISTED_15 = tuple(f"{h:02d}{m:02d}" for h in range(9, 14) for m in (0, 15, 30, 45) if (h, m) <= (13, 15))
EMERGING_15 = tuple(f"{h:02d}{m:02d}" for h in range(9, 15) for m in (0, 15, 30, 45))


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


def _clocks_15(kind: str) -> Tuple[str, ...]:
    return EMERGING_15 if kind == "emerging" else LISTED_15


def _iv_key(interval: Any) -> str:
    return str(interval or "").lower().rstrip("m")


def session_clocks(interval: Any, market: str = "") -> Tuple[str, ...]:
    """該市場、該週期的桶左邊界。上市櫃 09:00–13:30，興櫃 09:00–15:00。"""
    kind = session_kind(market)
    key = _iv_key(interval)
    if key == "15":
        return _clocks_15(kind)
    if key == "30":
        return _clocks_30(kind)
    return _clocks_60(kind)


def clean_session_bars(bars: Sequence[Dict[str, Any]], *, interval: str, market: str = "") -> List[Dict[str, Any]]:
    """只留該市場時段內的整點／半點／刻點柱。零量十字且非整段最後一根則丟棄。"""
    kind = session_kind(market)
    is15 = _iv_key(interval) == "15"
    allow = set(session_clocks(interval, market))
    if kind == "index" and str(interval) in {"60", "60m"}:
        allow = set(LISTED_60)
    merge_clock = LISTED_15[-1] if is15 else "1300"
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
            last = next((item for item in reversed(rows) if _clock(item["t"]) == merge_clock), None)
            if last is None:
                merged = dict(close_bar)
                merged["t"] = f"{day}{merge_clock}"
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
        need = len(session_clocks(interval, market))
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


def aggregate_session_bars(
    bars: Sequence[Dict[str, Any]],
    *,
    interval: str,
    market: str = "",
    source: str = "",
) -> List[Dict[str, Any]]:
    """把較細的分 K（1／15／30 分）依目標週期的時段鐘聚合；時段外丟棄，收盤撮合併入最後一桶。

    開高低收與成交量守恆；缺根只聚合已有的柱，不拿日 K 補。
    """
    import bisect

    clocks = list(session_clocks(interval, market))
    if not clocks:
        return []
    close_clock = "1500" if session_kind(market) == "emerging" else "1330"
    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for raw in sorted((r for r in (_bar(b) for b in bars or [] if isinstance(b, dict)) if r), key=lambda r: r["t"]):
        clock = _clock(raw["t"])
        if clock < clocks[0] or clock > close_clock:
            continue
        idx = bisect.bisect_right(clocks, clock) - 1
        buckets.setdefault(f"{_day(raw['t'])}{clocks[idx]}", []).append(raw)
    out: List[Dict[str, Any]] = []
    for stamp in sorted(buckets):
        chunk = buckets[stamp]
        if all(item["v"] <= 0 for item in chunk) and len({(i["o"], i["h"], i["l"], i["c"]) for i in chunk}) == 1 and chunk[0]["h"] == chunk[0]["l"]:
            continue
        out.append({
            "t": stamp,
            "o": chunk[0]["o"],
            "h": max(item["h"] for item in chunk),
            "l": min(item["l"] for item in chunk),
            "c": chunk[-1]["c"],
            "v": float(sum(item["v"] for item in chunk)),
            "bar_role": "regular",
            "trade_date": _day(stamp),
            "source": source or f"aggregated_to_{_iv_key(interval)}m",
        })
    return out


def resolve_mtf_bars(
    bars_60m: Sequence[Dict[str, Any]],
    bars_30m: Sequence[Dict[str, Any]],
    bars_15m: Sequence[Dict[str, Any]],
    *,
    market: str = "",
) -> Dict[str, Any]:
    """60→30→15 分 K 階梯：高時框缺柱時由 15 分聚合補上，15 分另留乾淨序列給細微波降階。"""
    bars15 = clean_session_bars(bars_15m, interval="15", market=market) if session_kind(market) != "us" else []
    src30 = "native_30m" if bars_30m else "unavailable"
    raw30 = list(bars_30m or [])
    if not raw30 and bars15:
        raw30 = aggregate_session_bars(bars15, interval="30", market=market, source="aggregated_from_15m")
        src30 = "aggregated_from_15m" if raw30 else "unavailable"
    resolved = resolve_60m_bars(bars_60m, raw30, market=market)
    if src30 == "aggregated_from_15m" and resolved["intraday_source"] == "aggregated_from_30m":
        resolved = {**resolved, "intraday_source": "aggregated_from_15m"}
    if not resolved["bars"] and bars15:
        agg60 = aggregate_session_bars(bars15, interval="60", market=market, source="aggregated_from_15m")
        if agg60:
            resolved = {"bars": agg60, "intraday_source": "aggregated_from_15m"}
    return {
        "bars_60m": resolved["bars"],
        "source_60m": resolved["intraday_source"],
        "bars_30m_raw": raw30,
        "source_30m": src30,
        "bars_15m": bars15,
        "source_15m": "native_15m" if bars15 else "unavailable",
    }


def _ro_connect(db_path: Any, timeout: float = 5.0) -> sqlite3.Connection:
    """唯讀連線：庫不存在就失敗，不建空庫。"""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=timeout)
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def load_emerging_1m(symbol: str, db_path: Any) -> List[Dict[str, Any]]:
    """唯讀讀 emerging_intraday_1m；缺表／缺庫回空。"""
    if not db_path:
        return []
    conn = None
    try:
        conn = _ro_connect(db_path)
        rows = conn.execute(
            "SELECT ts, o, h, l, c, v FROM emerging_intraday_1m WHERE stock_id=? ORDER BY ts",
            (str(symbol),),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        if conn is not None:
            conn.close()
    out = []
    for ts, o, h, l, c, v in rows:
        item = _bar({"t": ts, "o": o, "h": h, "l": l, "c": c, "v": v})
        if item:
            out.append(item)
    return out


def emerging_minutes_from_1m(symbol: str, db_path: Any) -> Dict[str, Any]:
    """興櫃 minute_bars 缺 60/30/15 分時，從 1 分當場聚合。只在記憶體，不寫 minute_bars。"""
    ones = load_emerging_1m(symbol, db_path)
    if not ones:
        return {"60": [], "30": [], "15": [], "source": "unavailable", "missing_reason": "emerging_no_minute_source"}
    src = "aggregated_from_emerging_1m"
    return {
        "60": aggregate_session_bars(ones, interval="60", market="emerging", source=src),
        "30": aggregate_session_bars(ones, interval="30", market="emerging", source=src),
        "15": aggregate_session_bars(ones, interval="15", market="emerging", source=src),
        "source": src,
        "missing_reason": None,
    }


def _market_of(symbol: str, db_path: str) -> str:
    sid = str(symbol or "").strip().upper()
    if sid in {"SOX", "^SOX"}:
        return "us"
    if sid in {"TWII", "OTC", "TWOII"}:
        return "index"
    conn = None
    try:
        conn = sqlite3.connect(db_path, timeout=30.0)
        _tune_write_conn(conn)
        hit = conn.execute("SELECT 1 FROM emerging_quotes WHERE stock_id=? LIMIT 1", (sid,)).fetchone()
        if hit:
            return "emerging"
    except Exception:
        pass
    finally:
        if conn is not None:
            conn.close()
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
    if _iv_key(interval) == "15":
        return _load_interval(symbol, "15", db_path)
    return list(load_minute_bars(symbol, interval, db_path) or [])


def _load_interval(symbol: str, interval: str, db_path: str) -> List[Dict[str, Any]]:
    if not db_path:
        return []
    conn = None
    try:
        conn = _ro_connect(db_path, timeout=30.0)
        rows = conn.execute(
            "SELECT ts, o, h, l, c, v FROM minute_bars WHERE stock_id=? AND interval=? ORDER BY ts",
            (str(symbol), str(interval)),
        ).fetchall()
    except Exception:
        return []
    finally:
        if conn is not None:
            conn.close()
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


def _tune_write_conn(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA journal_size_limit=67108864")


def hold_boot_writes() -> None:
    """開機寫入開始前先扣住分 K 補抓，避免跟救回／法人回補搶寫鎖。"""
    _BOOT_WRITES_DONE.clear()


def mark_boot_writes_ready() -> None:
    """開機重寫（私人表救回／飆大 seed／法人回補）結束後放行分 K 補抓。"""
    _BOOT_WRITES_DONE.set()


def wait_for_boot_writes(timeout_s: float = 900.0) -> bool:
    """分 K 寫入前等待開機重寫結束。逾時仍繼續，避免補抓永久卡住。"""
    return bool(_BOOT_WRITES_DONE.wait(timeout=max(0.0, float(timeout_s))))


def _refresh_state_path(db_path: str) -> str:
    parent = os.path.dirname(os.path.abspath(str(db_path or ""))) or "."
    return os.path.join(parent, _REFRESH_STATE_NAME)


def _read_last_refresh_at(db_path: str) -> Optional[str]:
    path = _refresh_state_path(db_path)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, ValueError, TypeError):
        return None
    stamp = str((payload or {}).get("last_refresh_at") or "").strip()
    return stamp or None


def _write_last_refresh_at(db_path: str, as_of: str) -> str:
    stamp = datetime.now(_TAIPEI).isoformat(timespec="seconds")
    path = _refresh_state_path(db_path)
    tmp = path + ".tmp"
    payload = {"last_refresh_at": stamp, "as_of": str(as_of or "")}
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    os.replace(tmp, path)
    return stamp


def _is_locked(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _save_minutes_with_retry(sid: str, interval: str, bars: List[Dict[str, Any]], db_path: str, source: str) -> int:
    from kline_hop import save_minute_bars

    delays = (2.0, 5.0, 10.0)
    last_exc: Optional[BaseException] = None
    for attempt in range(len(delays) + 1):
        try:
            with _WRITE_LOCK:
                return int(save_minute_bars(sid, interval, bars, db_path, source=source) or 0)
        except sqlite3.OperationalError as exc:
            last_exc = exc
            if not _is_locked(exc) or attempt >= len(delays):
                raise
            logger.warning("分K寫入忙碌 sid=%s interval=%s attempt=%s err=%s", sid, interval, attempt + 1, exc)
            time.sleep(delays[attempt])
    if last_exc is not None:
        raise last_exc
    return 0


def _wal_checkpoint_passive(db_path: str) -> Optional[Tuple[int, int, int]]:
    conn = None
    try:
        conn = sqlite3.connect(db_path, timeout=30.0)
        _tune_write_conn(conn)
        row = conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        if not row:
            return None
        busy, log_frames, checkpointed = int(row[0]), int(row[1]), int(row[2])
        logger.info("分K批次 wal_checkpoint(PASSIVE) busy=%s log_frames=%s checkpointed_frames=%s", busy, log_frames, checkpointed)
        return busy, log_frames, checkpointed
    except Exception:
        logger.exception("分K批次 wal_checkpoint(PASSIVE) 失敗")
        return None
    finally:
        if conn is not None:
            conn.close()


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
    from kline_hop import fetch_yahoo_minutes
    from setup_scanner import latest_complete_date

    day = "".join(ch for ch in str(as_of or "") if ch.isdigit())[:8] or str(latest_complete_date(path) or "")
    names = list(symbols) if symbols else coverage_universe(path, day)
    saved = 0
    failed = 0
    rows = []
    started = time.time()
    for sid in names:
        market = _market_of(sid, path)
        item: Dict[str, Any] = {"symbol": sid, "market": market, "as_of": day}
        try:
            bars30 = fetch_yahoo_minutes(sid, "30", path) or []
            bars60 = fetch_yahoo_minutes(sid, "60", path) or []
        except Exception as exc:
            failed += 1
            item.update({"intraday_source": "unavailable", "missing_reason": str(exc)[:120]})
            rows.append(item)
            logger.warning("分K抓取失敗 sid=%s err=%s", sid, exc)
            continue
        try:
            if bars30:
                saved += _save_minutes_with_retry(sid, "30", bars30, path, "yahoo")
            resolved = resolve_60m_bars(bars60, bars30, market=market)
            if resolved["intraday_source"] == "aggregated_from_30m":
                saved += _save_minutes_with_retry(sid, "60", resolved["bars"], path, "aggregated_from_30m")
            elif bars60:
                saved += _save_minutes_with_retry(sid, "60", bars60, path, "yahoo")
        except Exception as exc:
            failed += 1
            item.update({"intraday_source": "unavailable", "missing_reason": str(exc)[:120]})
            rows.append(item)
            logger.warning("分K寫入失敗 sid=%s err=%s", sid, exc)
            continue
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
    checkpoint = _wal_checkpoint_passive(path) if saved else None
    stamp = None
    if saved > 0:
        try:
            stamp = _write_last_refresh_at(path, day)
        except Exception:
            logger.exception("分K last_refresh_at 落盤失敗")
    stats.update({
        "ok": failed == 0,
        "saved": saved,
        "failed": failed,
        "as_of": day,
        "rows": rows,
        "elapsed_s": round(time.time() - started, 3),
        "last_refresh_at": stamp,
        "checkpoint": checkpoint,
    })
    logger.info(
        "分K補抓完成 as_of=%s saved=%s failed=%s elapsed_s=%s",
        day, saved, failed, stats["elapsed_s"],
    )
    return stats


def purge_offgrid_zero_bars(db_path: str) -> Dict[str, int]:
    """冪等清除離格且 volume=0 的雜棒。不刪 13:30／15:00 收盤參考棒。"""
    before = after = 0
    if not db_path:
        return {"before": 0, "after": 0, "deleted": 0}
    conn = sqlite3.connect(db_path, timeout=30.0)
    try:
        _tune_write_conn(conn)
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


_COVERAGE_CACHE: Dict[str, Any] = {"at": 0.0, "key": None, "payload": None}
_FRESHNESS_CACHE: Dict[str, Any] = {"at": 0.0, "payload": None}


def _ymd8(value: Any) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())[:8]


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return bool(row)


def _latest_complete_quote_date(conn: sqlite3.Connection) -> str:
    if not _table_exists(conn, "daily_quotes"):
        return ""
    rows = conn.execute(
        "SELECT replace(date,'-',''), COUNT(*) FROM daily_quotes GROUP BY 1 ORDER BY 1 DESC LIMIT 12"
    ).fetchall()
    for day, n in rows:
        if int(n or 0) >= 1000:
            return _ymd8(day)
    return ""


def _tw_minute_max_date(conn: sqlite3.Connection) -> str:
    if not _table_exists(conn, "minute_bars"):
        return ""
    rows = conn.execute(
        """
        SELECT DISTINCT substr(ts,1,8) FROM minute_bars
        WHERE upper(stock_id) NOT IN ('SOX', '^SOX')
        ORDER BY 1 DESC
        """
    ).fetchall()
    quote_days = set()
    if _table_exists(conn, "daily_quotes"):
        quote_days = {
            _ymd8(r[0])
            for r in conn.execute("SELECT DISTINCT replace(date,'-','') FROM daily_quotes")
        }
    for (raw,) in rows:
        day = _ymd8(raw)
        if not day:
            continue
        if quote_days and day not in quote_days:
            continue
        try:
            weekday = datetime.strptime(day, "%Y%m%d").weekday()
        except ValueError:
            continue
        if weekday >= 5:
            continue
        return day
    return ""


def _raw_max_minute_date(conn: sqlite3.Connection) -> Optional[str]:
    if not _table_exists(conn, "minute_bars"):
        return None
    row = conn.execute("SELECT MAX(substr(ts,1,8)) FROM minute_bars").fetchone()
    day = _ymd8(row[0] if row else "")
    return day or None


def _emerging_ids(conn: sqlite3.Connection) -> set:
    if not _table_exists(conn, "emerging_quotes"):
        return set()
    return {str(r[0]) for r in conn.execute("SELECT DISTINCT stock_id FROM emerging_quotes")}


def _avg_volume(conn: sqlite3.Connection, sid: str, day: str, emerging: bool) -> Optional[float]:
    table = "emerging_quotes" if emerging and _table_exists(conn, "emerging_quotes") else "daily_quotes"
    if not _table_exists(conn, table):
        return None
    rows = conn.execute(
        f"SELECT volume FROM {table} WHERE stock_id=? AND replace(date,'-','')<=? ORDER BY date DESC LIMIT 20",
        (sid, day),
    ).fetchall()
    vals = []
    for row in rows:
        if not row or row[0] is None:
            continue
        try:
            vals.append(float(row[0]))
        except (TypeError, ValueError):
            continue
    if not vals:
        return None
    return float(sum(vals) / len(vals))


def _core_requires_minutes(conn: sqlite3.Connection, sid: str, day: str, emerging: set) -> bool:
    """興櫃且日均量不足 20 張者，不計入常規分 K 缺檔分母。"""
    if str(sid).upper() in _US_SIDS:
        return False
    if sid in emerging or _market_guess_emerging(conn, sid):
        vol = _avg_volume(conn, sid, day, True)
        if vol is None or vol < 20:
            return False
    return True


def _market_guess_emerging(conn: sqlite3.Connection, sid: str) -> bool:
    if not _table_exists(conn, "emerging_quotes"):
        return False
    row = conn.execute("SELECT 1 FROM emerging_quotes WHERE stock_id=? LIMIT 1", (sid,)).fetchone()
    return bool(row)


def _minute_have(conn: sqlite3.Connection, day: str, interval: str) -> set:
    if not day or not _table_exists(conn, "minute_bars"):
        return set()
    return {
        str(r[0])
        for r in conn.execute(
            "SELECT DISTINCT stock_id FROM minute_bars WHERE interval=? AND substr(ts,1,8)=?",
            (interval, day),
        )
    }


def _snapshot_paths(db_path: str) -> Tuple[List[str], List[str]]:
    parent = os.path.dirname(os.path.abspath(str(db_path or ""))) or "."
    root = os.path.dirname(parent) if os.path.basename(parent) == "data" else parent
    shadow = [
        os.path.join(parent, "shadow_eval", "snapshots.jsonl"),
        os.path.join(root, "artifacts", "shadow_eval", "snapshots.jsonl"),
    ]
    scanner = [
        os.path.join(parent, "shadow_eval", "scanner_snapshots.jsonl"),
        os.path.join(root, "artifacts", "shadow_eval", "scanner_snapshots.jsonl"),
    ]
    return shadow, scanner


def _live_snapshot_rows(paths: Sequence[str]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    seen = set()
    for path in paths:
        if not path or not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    key = (str(row.get("as_of") or ""), str(row.get("symbol") or ""), path)
                    if key in seen:
                        continue
                    seen.add(key)
                    rows.append(row)
        except (OSError, ValueError, TypeError):
            continue
    return rows


def _row_is_live(row: Dict[str, Any]) -> bool:
    if "is_live" in row:
        return bool(row.get("is_live"))
    as_of = _ymd8(row.get("as_of"))
    return bool(row.get("written_before_peek")) and as_of >= "20261201"


def scanner_top10_from_snapshots(db_path: str, as_of: str) -> List[str]:
    day = _ymd8(as_of)
    _shadow, scanner_paths = _snapshot_paths(db_path)
    out: List[str] = []
    for row in _live_snapshot_rows(scanner_paths):
        if _ymd8(row.get("as_of")) != day or not _row_is_live(row):
            continue
        sid = str(row.get("symbol") or "")
        if sid and sid not in out:
            out.append(sid)
        if len(out) >= 10:
            break
    return out


def _empty_coverage() -> Dict[str, Any]:
    return {
        "latest_date": None,
        "raw_max_minute_date": None,
        "symbols_30m": 0,
        "symbols_60m": 0,
        "core_missing_30m": 0,
        "core_missing_60m": 0,
        "scanner_top10_expected": 0,
        "scanner_top10_covered_30m": 0,
        "scanner_top10_covered_60m": 0,
        "missing_symbols_count": 0,
        "last_refresh_at": None,
    }


def intraday_coverage_summary(db_path: str, target_date: Optional[str] = None, *, fresh: bool = False) -> Dict[str, Any]:
    """給 /health 的輕量摘要。不快取個股清單，不回路徑。fresh＝剛寫過快照／分K，不吃 60 秒快取。"""
    now = time.time()
    want = _ymd8(target_date)
    cache_key = (str(db_path or ""), want)
    cached = _COVERAGE_CACHE.get("payload")
    if not fresh and cached is not None and _COVERAGE_CACHE.get("key") == cache_key and now - float(_COVERAGE_CACHE.get("at") or 0) < 60:
        return dict(cached)
    empty = _empty_coverage()
    if not db_path:
        return empty
    conn = None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        raw_max = _raw_max_minute_date(conn)
        day = want or _latest_complete_quote_date(conn) or _tw_minute_max_date(conn)
        if not day:
            empty["raw_max_minute_date"] = raw_max
            empty["last_refresh_at"] = _read_last_refresh_at(db_path)
            _COVERAGE_CACHE.update({"at": now, "key": cache_key, "payload": empty})
            return dict(empty)
        have30 = _minute_have(conn, day, "30")
        have60 = _minute_have(conn, day, "60")
        emerging = _emerging_ids(conn)
        required = [sid for sid in CORE_SIDS if _core_requires_minutes(conn, sid, day, emerging)]
        miss30 = [sid for sid in required if sid not in have30]
        miss60 = [sid for sid in required if sid not in have60]
        top = scanner_top10_from_snapshots(db_path, day)
        out = {
            "latest_date": day,
            "raw_max_minute_date": raw_max,
            "symbols_30m": len(have30),
            "symbols_60m": len(have60),
            "core_missing_30m": len(miss30),
            "core_missing_60m": len(miss60),
            "scanner_top10_expected": len(top),
            "scanner_top10_covered_30m": sum(1 for sid in top if sid in have30),
            "scanner_top10_covered_60m": sum(1 for sid in top if sid in have60),
            "missing_symbols_count": len(set(miss30) | set(miss60)),
            "last_refresh_at": _read_last_refresh_at(db_path),
        }
    except Exception:
        logger.exception("分K覆蓋摘要失敗")
        return empty
    finally:
        if conn is not None:
            conn.close()
    _COVERAGE_CACHE.update({"at": now, "key": cache_key, "payload": out})
    return dict(out)


def _coverage_ready(summary: Dict[str, Any], day: str) -> bool:
    if not day or summary.get("latest_date") != day:
        return False
    if int(summary.get("core_missing_30m") or 0) != 0 or int(summary.get("core_missing_60m") or 0) != 0:
        return False
    expected = int(summary.get("scanner_top10_expected") or 0)
    if expected > 0:
        if int(summary.get("scanner_top10_covered_30m") or 0) != expected:
            return False
        if int(summary.get("scanner_top10_covered_60m") or 0) != expected:
            return False
    return True


def catch_up_intraday_if_missing(db_path: str) -> Dict[str, Any]:
    """盤後才部署時，背景補最新完整日的 30/60 分。冪等，不阻塞呼叫端。"""
    from setup_scanner import latest_complete_date

    started = time.time()
    day = str(latest_complete_date(db_path) or "")
    waited = wait_for_boot_writes()
    if not waited:
        logger.warning("分K補抓等待開機寫入逾時，繼續補抓以免永久卡住 target_date=%s", day)
    summary = intraday_coverage_summary(db_path, target_date=day or None)
    logger.info(
        "分K補抓進入 target_date=%s boot_ready=%s latest_date=%s core_missing_30m=%s core_missing_60m=%s scanner_top10_expected=%s covered_30m=%s covered_60m=%s missing=%s",
        day,
        waited,
        summary.get("latest_date"),
        summary.get("core_missing_30m"),
        summary.get("core_missing_60m"),
        summary.get("scanner_top10_expected"),
        summary.get("scanner_top10_covered_30m"),
        summary.get("scanner_top10_covered_60m"),
        summary.get("missing_symbols_count"),
    )
    if _coverage_ready(summary, day):
        logger.info("分K補抓略過 reason=already_covered as_of=%s", day)
        return {"ok": True, "skipped": "already_covered", "as_of": day}
    try:
        result = refresh_coverage_minutes(db_path, as_of=day)
    except Exception as exc:
        logger.exception("分K補抓失敗 target_date=%s err=%s", day, exc)
        return {"ok": False, "as_of": day, "error": str(exc)}
    logger.info(
        "分K補抓結束 as_of=%s ok=%s saved=%s failed=%s elapsed_s=%s",
        day,
        result.get("ok"),
        result.get("saved"),
        result.get("failed"),
        round(time.time() - started, 3),
    )
    return result


def _max_text(conn: sqlite3.Connection, sql: str) -> Optional[str]:
    try:
        row = conn.execute(sql).fetchone()
    except sqlite3.Error:
        return None
    day = _ymd8(row[0] if row else "")
    return day or None


def table_freshness_summary(db_path: str) -> Dict[str, Any]:
    """給 /health 的資料表新鮮度。缺表回 false/null/0，不回路徑。"""
    now = time.time()
    cached = _FRESHNESS_CACHE.get("payload")
    if cached is not None and now - float(_FRESHNESS_CACHE.get("at") or 0) < 60:
        return dict(cached)
    empty = {
        "daily_sector_flow_max_date": None,
        "disposition_table_exists": False,
        "disposition_max_end_date": None,
        "ex_rights_official_max_date": None,
        "shadow_live_days_count": 0,
        "scanner_live_days_count": 0,
    }
    if not db_path:
        return empty
    conn = None
    out = dict(empty)
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        if _table_exists(conn, "daily_sector_flow"):
            out["daily_sector_flow_max_date"] = _max_text(conn, "SELECT MAX(replace(date,'-','')) FROM daily_sector_flow")
        out["disposition_table_exists"] = _table_exists(conn, "disposition_notices")
        if out["disposition_table_exists"]:
            out["disposition_max_end_date"] = _max_text(conn, "SELECT MAX(end_ymd) FROM disposition_notices")
        if _table_exists(conn, "ex_rights"):
            out["ex_rights_official_max_date"] = _max_text(
                conn,
                "SELECT MAX(replace(ex_date,'-','')) FROM ex_rights WHERE source IN ('TWT49U','TWT48U','tpex_exDailyQ')",
            )
    except Exception:
        logger.exception("table_freshness 查詢失敗")
        return empty
    finally:
        if conn is not None:
            conn.close()
    shadow_paths, scanner_paths = _snapshot_paths(db_path)
    shadow_days = {_ymd8(r.get("as_of")) for r in _live_snapshot_rows(shadow_paths) if _row_is_live(r) and _ymd8(r.get("as_of"))}
    scanner_days = {_ymd8(r.get("as_of")) for r in _live_snapshot_rows(scanner_paths) if _row_is_live(r) and _ymd8(r.get("as_of"))}
    out["shadow_live_days_count"] = len(shadow_days)
    out["scanner_live_days_count"] = len(scanner_days)
    _FRESHNESS_CACHE.update({"at": now, "payload": out})
    return dict(out)
