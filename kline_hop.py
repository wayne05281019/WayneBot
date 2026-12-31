# -*- coding: utf-8 -*-
"""自家 /k/ 日K頁（書籤仍可用）。查股圖下「K線」鈕改開奇摩股市同一檔日K，不是 TradingView。"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional

from stock_links import listed_kline_ok, quote_market

INTERVALS = ("D", "1", "15", "30", "60", "5D", "10D", "M", "Q")
_BAR_LIMIT = 1600
_MINUTE_LOCK_BACKOFFS = (0.3, 0.6, 1.0, 1.5)
_PAGE = Path(__file__).with_name("kline_page.html").read_text(encoding="utf-8")

def normalize_interval(raw: str) -> str:
    s = str(raw or "D").strip().upper()
    aliases = {
        "DAY": "D",
        "1D": "D",
        "日": "D",
        "日K": "D",
        "1M": "1",
        "15M": "15",
        "30M": "30",
        "60M": "60",
        "5": "5D",
        "10": "10D",
        "MON": "M",
        "MONTH": "M",
        "QTR": "Q",
        "3M": "Q",
    }
    s = aliases.get(s, s)
    return s if s in INTERVALS else "D"


def _connect(db_path: str, *, readonly: bool = False) -> sqlite3.Connection:
    """readonly＝mode=ro：庫檔不存在就拋錯，查詢不會生出空庫。"""
    if readonly:
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    else:
        conn = sqlite3.connect(db_path, timeout=5.0)
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def plain_market_label(stock_id: str, db_path: Optional[str] = None) -> str:
    m = quote_market(stock_id, db_path)
    if m in ("TWO", "TPEX", "OTC", "ROCO"):
        return "上櫃"
    if m in ("EM", "ESB", "EMERGING"):
        return "興櫃"
    return "上市"


def _ymd(raw: str) -> str:
    d = str(raw or "").replace("-", "").replace("/", "")[:8]
    return d if len(d) == 8 and d.isdigit() else ""


def _merge_bars(chunk: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "t": chunk[-1]["t"],
        "o": chunk[0]["o"],
        "h": max(b["h"] for b in chunk),
        "l": min(b["l"] for b in chunk),
        "c": chunk[-1]["c"],
        "v": int(round(sum(float(b["v"]) for b in chunk))),
    }


def aggregate_n_day(bars: List[Dict[str, Any]], n: int) -> List[Dict[str, Any]]:
    """從最新往回每 n 根日K疊一根；最後一根是目前這段（可能不滿 n 日）。"""
    if n < 1 or not bars:
        return []
    chunks: List[List[Dict[str, Any]]] = []
    i = len(bars)
    while i > 0:
        start = max(0, i - n)
        chunks.append(bars[start:i])
        i = start
    chunks.reverse()
    return [_merge_bars(c) for c in chunks if c]


def aggregate_calendar(bars: List[Dict[str, Any]], kind: str) -> List[Dict[str, Any]]:
    groups: List[Dict[str, Any]] = []
    key = None
    chunk: List[Dict[str, Any]] = []

    def _key(t: str) -> str:
        d = _ymd(t)
        if not d:
            return ""
        if kind == "M":
            return d[:6]
        month = int(d[4:6])
        return f"{d[:4]}Q{(month - 1) // 3 + 1}"

    for b in bars:
        k = _key(str(b.get("t") or ""))
        if not k:
            continue
        if key is None:
            key = k
        if k != key:
            groups.append(_merge_bars(chunk))
            chunk = [b]
            key = k
        else:
            chunk.append(b)
    if chunk:
        groups.append(_merge_bars(chunk))
    return groups


def load_daily_bars(
    stock_id: str, db_path: Optional[str] = None, limit: int = _BAR_LIMIT
) -> List[Dict[str, Any]]:
    sid = str(stock_id or "").strip()
    if not sid or not db_path:
        return []
    try:
        with closing(_connect(db_path, readonly=True)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT date, open, high, low, close, volume
                FROM daily_quotes
                WHERE stock_id=?
                ORDER BY date DESC
                LIMIT ?;
                """,
                (sid, int(limit)),
            ).fetchall()
    except Exception:
        rows = []
    out: List[Dict[str, Any]] = []
    for row in reversed(rows or []):
        d = _ymd(str(row["date"] or ""))
        try:
            o = float(row["open"])
            h = float(row["high"])
            l = float(row["low"])
            c = float(row["close"])
            v = float(row["volume"] or 0)
        except (TypeError, ValueError, KeyError):
            continue
        if not d or c <= 0:
            continue
        if h < max(o, c, l) or l > min(o, c, h):
            h = max(h, o, c)
            l = min(l, o, c)
        out.append({"t": d, "o": o, "h": h, "l": l, "c": c, "v": max(0, v)})
    if not out:
        return _load_emerging_daily_bars(sid, db_path, limit)
    return out


def _load_emerging_daily_bars(
    stock_id: str, db_path: str, limit: int
) -> List[Dict[str, Any]]:
    """興櫃官方日均價：前日均價＝open、日最高／最低、日均價＝close。"""
    try:
        with closing(_connect(db_path, readonly=True)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT date, open, high, low, close, volume
                FROM emerging_quotes
                WHERE stock_id=?
                ORDER BY date DESC
                LIMIT ?;
                """,
                (stock_id, int(limit)),
            ).fetchall()
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    for row in reversed(rows):
        d = _ymd(str(row["date"] or ""))
        try:
            o = float(row["open"])
            h = float(row["high"])
            l = float(row["low"])
            c = float(row["close"])
            v = float(row["volume"] or 0)
        except (TypeError, ValueError, KeyError):
            continue
        if not d or c <= 0:
            continue
        if h < max(o, c, l) or l > min(o, c, h):
            h = max(h, o, c)
            l = min(l, o, c)
        out.append({"t": d, "o": o, "h": h, "l": l, "c": c, "v": max(0, v)})
    return out


def _stock_name(stock_id: str, db_path: Optional[str] = None) -> str:
    sid = str(stock_id or "").strip()
    if not sid or not db_path:
        return ""
    try:
        with closing(_connect(db_path, readonly=True)) as conn:
            row = conn.execute(
                "SELECT stock_name FROM daily_quotes WHERE stock_id=? ORDER BY date DESC LIMIT 1;",
                (sid,),
            ).fetchone()
            if not row:
                try:
                    row = conn.execute(
                        "SELECT stock_name FROM emerging_quotes WHERE stock_id=? ORDER BY date DESC LIMIT 1;",
                        (sid,),
                    ).fetchone()
                except Exception:
                    row = None
            if not row:
                try:
                    row = conn.execute(
                        "SELECT stock_name FROM stock_directory WHERE stock_id=? LIMIT 1;",
                        (sid,),
                    ).fetchone()
                except Exception:
                    row = None
        return str((row[0] if row else "") or "").strip()
    except Exception:
        return ""


def packed_series(bars: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    return {
        "D": bars[-400:],
        "5D": aggregate_n_day(bars, 5),
        "10D": aggregate_n_day(bars, 10),
        "M": aggregate_calendar(bars, "M"),
        "Q": aggregate_calendar(bars, "Q"),
    }


def merge_live_daily(
    stock_id: str, bars: List[Dict[str, Any]], db_path: str
) -> List[Dict[str, Any]]:
    """盤中把今日即時列接在官方日K後面，不寫回資料庫。"""
    if not bars:
        return bars
    try:
        from config import taipei_today_str
        from live_quote import fetch_lookup_quote, is_live_merge_window

        if not is_live_merge_window():
            return bars
        today = str(taipei_today_str() or "").replace("-", "")[:8]
        last = str(bars[-1].get("t") or "")
        if not today or last >= today:
            return bars
        rt = fetch_lookup_quote(stock_id, "", db_path)
        if not rt or float(rt.get("close") or 0) <= 0:
            return bars
        out = list(bars)
        out.append(
            {
                "t": today,
                "o": float(rt.get("open") or rt["close"]),
                "h": float(rt.get("high") or rt["close"]),
                "l": float(rt.get("low") or rt["close"]),
                "c": float(rt["close"]),
                "v": float(rt.get("volume") or 0),
            }
        )
        return out
    except Exception:
        return bars


def ensure_minute_bars_table(db_path: Optional[str]) -> None:
    if not db_path:
        return
    with closing(_connect(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS minute_bars (
                stock_id TEXT NOT NULL,
                interval TEXT NOT NULL,
                ts TEXT NOT NULL,
                o REAL NOT NULL,
                h REAL NOT NULL,
                l REAL NOT NULL,
                c REAL NOT NULL,
                v REAL NOT NULL DEFAULT 0,
                source TEXT NOT NULL DEFAULT 'yahoo',
                PRIMARY KEY (stock_id, interval, ts)
            );
            CREATE INDEX IF NOT EXISTS idx_minute_bars_sid_iv ON minute_bars(stock_id, interval, ts);
            """
        )
        conn.commit()


def merge_minute_bars(
    stored: List[Dict[str, Any]], remote: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """同一根遠端蓋過庫內；回傳時間由舊到新。"""
    by_ts: Dict[str, Dict[str, Any]] = {}
    for chunk in (stored, remote):
        for raw in chunk or []:
            ts = str((raw or {}).get("t") or "")
            if not ts:
                continue
            by_ts[ts] = raw
    return [by_ts[k] for k in sorted(by_ts)]


def _minute_key(interval: str) -> str:
    raw = str(interval or "").strip().lower().replace("分鐘", "").replace("分", "").replace("m", "")
    if raw in ("1", "15", "30", "60"):
        return raw
    norm = normalize_interval(interval)
    return norm if norm in ("1", "15", "30", "60") else "60"


def _load_stored_interval(
    stock_id: str, interval: str, db_path: Optional[str] = None
) -> List[Dict[str, Any]]:
    sid = str(stock_id or "").strip()
    if not sid or not db_path:
        return []
    try:
        with closing(_connect(db_path, readonly=True)) as conn:
            rows = conn.execute(
                """
                SELECT ts, o, h, l, c, v FROM minute_bars
                WHERE stock_id=? AND interval=?
                ORDER BY ts
                """,
                (sid, str(interval)),
            ).fetchall()
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    for ts, o, h, l, c, v in rows:
        try:
            out.append(
                {
                    "t": str(ts),
                    "o": float(o),
                    "h": float(h),
                    "l": float(l),
                    "c": float(c),
                    "v": float(v or 0),
                }
            )
        except (TypeError, ValueError):
            continue
    return out


def load_minute_bars(
    stock_id: str, interval: str, db_path: Optional[str] = None
) -> List[Dict[str, Any]]:
    sid = str(stock_id or "").strip()
    key = _minute_key(interval)
    if key == "30":
        stored = _load_stored_interval(sid, "30", db_path)
        if stored:
            return stored
        from intraday_dual_track import bars30_from_15

        return bars30_from_15(load_minute_bars(sid, "15", db_path))
    iv = key if key in ("1", "15", "60") else "60"
    if not sid or not db_path:
        return []
    try:
        with closing(_connect(db_path, readonly=True)) as conn:
            rows = conn.execute(
                """
                SELECT ts, o, h, l, c, v FROM minute_bars
                WHERE stock_id=? AND interval=?
                ORDER BY ts
                """,
                (sid, iv),
            ).fetchall()
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    for ts, o, h, l, c, v in rows:
        try:
            out.append(
                {
                    "t": str(ts),
                    "o": float(o),
                    "h": float(h),
                    "l": float(l),
                    "c": float(c),
                    "v": float(v or 0),
                }
            )
        except (TypeError, ValueError):
            continue
    return out


def _is_sqlite_lock_error(exc: BaseException) -> bool:
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def save_minute_bars(
    stock_id: str,
    interval: str,
    bars: List[Dict[str, Any]],
    db_path: Optional[str] = None,
    *,
    source: str = "yahoo",
) -> int:
    sid = str(stock_id or "").strip()
    iv = _minute_key(interval)
    if not sid or not db_path or not bars:
        return 0
    ensure_minute_bars_table(db_path)
    last_lock: Optional[sqlite3.OperationalError] = None
    for attempt in range(len(_MINUTE_LOCK_BACKOFFS) + 1):
        written = 0
        try:
            with closing(_connect(db_path)) as conn:
                for b in bars:
                    ts = str((b or {}).get("t") or "")
                    try:
                        o = float(b["o"])
                        h = float(b["h"])
                        l = float(b["l"])
                        c = float(b["c"])
                        v = float(b.get("v") or 0)
                    except (TypeError, ValueError, KeyError):
                        continue
                    if not ts or c <= 0:
                        continue
                    conn.execute(
                        """
                        INSERT INTO minute_bars(stock_id, interval, ts, o, h, l, c, v, source)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(stock_id, interval, ts) DO UPDATE SET
                            o=excluded.o, h=excluded.h, l=excluded.l,
                            c=excluded.c, v=excluded.v, source=excluded.source
                        """,
                        (sid, iv, ts, o, h, l, c, v, source),
                    )
                    written += 1
                conn.commit()
            return written
        except sqlite3.OperationalError as exc:
            if not _is_sqlite_lock_error(exc):
                raise
            last_lock = exc
            if attempt >= len(_MINUTE_LOCK_BACKOFFS):
                raise
            time.sleep(_MINUTE_LOCK_BACKOFFS[attempt])
    if last_lock is not None:
        raise last_lock
    return 0


def parse_yahoo_chart_bars(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Yahoo chart JSON → 我們的 K 柱。量從股數換成張。"""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    block = ((payload.get("chart") or {}).get("result") or [None])[0] or {}
    stamps = block.get("timestamp") or []
    q = ((block.get("indicators") or {}).get("quote") or [{}])[0]
    tz = ZoneInfo("Asia/Taipei")
    out: List[Dict[str, Any]] = []
    for ts, op, hi, lo, cl, vol in zip(
        stamps,
        q.get("open") or [],
        q.get("high") or [],
        q.get("low") or [],
        q.get("close") or [],
        q.get("volume") or [],
    ):
        if cl is None or op is None:
            continue
        try:
            dt = datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone(tz)
        except (TypeError, ValueError, OSError):
            continue
        c = float(cl)
        o = float(op)
        h = float(hi if hi is not None else max(o, c))
        l = float(lo if lo is not None else min(o, c))
        v = float(vol or 0) / 1000.0
        out.append(
            {
                "t": dt.strftime("%Y%m%d%H%M"),
                "o": o,
                "h": h,
                "l": l,
                "c": c,
                "v": max(0.0, v),
            }
        )
    return out


def _yahoo_minute_ranges(yahoo_iv: str) -> tuple:
    if yahoo_iv == "1m":
        return ("5d", "1d")
    if yahoo_iv in {"15m", "30m"}:
        return ("60d", "3mo", "1mo", "5d")
    return ("2y", "1y", "6mo", "1mo")


def yahoo_chart_symbol(stock_id: str, db_path: Optional[str] = None) -> str:
    """Yahoo chart 代號。加權／費半是 ^ 指數，不是 .TW。"""
    sid = str(stock_id or "").strip()
    key = sid.upper()
    if key in {"TWII", "TWA00", "^TWII", "TAIEX"}:
        return "^TWII"
    if key in {"SOX", "^SOX"}:
        return "^SOX"
    if sid.startswith("^"):
        return sid
    from stock_links import yahoo_exchange

    return f"{sid}.{yahoo_exchange(sid, db_path)}"


def _download_yahoo_minutes(
    stock_id: str, interval: str, db_path: Optional[str] = None, *, ranges: Optional[tuple] = None
) -> List[Dict[str, Any]]:
    """Yahoo 分 K：長 range 失敗再縮；query1 不通改 query2。不寫庫。"""
    import requests

    sid = str(stock_id or "").strip()
    if not sid:
        return []
    key = _minute_key(interval)
    yahoo_iv = {"1": "1m", "15": "15m", "30": "30m", "60": "60m"}.get(key, "60m")
    yid = yahoo_chart_symbol(sid, db_path)
    last: List[Dict[str, Any]] = []
    ua = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        )
    }
    hosts = (
        "https://query1.finance.yahoo.com",
        "https://query2.finance.yahoo.com",
    )
    for rng in ranges or _yahoo_minute_ranges(yahoo_iv):
        for host in hosts:
            url = (
                f"{host}/v8/finance/chart/{yid}"
                f"?interval={yahoo_iv}&range={rng}"
            )
            try:
                resp = requests.get(url, timeout=8, headers=ua)
                if resp.status_code != 200:
                    continue
                bars = parse_yahoo_chart_bars(resp.json() or {})
                if bars:
                    return bars
                last = bars
            except Exception:
                continue
    return last


def fetch_yahoo_minutes(
    stock_id: str, interval: str, db_path: Optional[str] = None
) -> List[Dict[str, Any]]:
    """15 分／60 分：Yahoo 新柱併進庫，回傳庫內舊柱 ∪ 遠端。不開整站回補。"""
    sid = str(stock_id or "").strip()
    if not sid:
        return []
    stored = load_minute_bars(sid, interval, db_path) if db_path else []
    remote = _download_yahoo_minutes(sid, interval, db_path)
    if db_path and remote:
        save_minute_bars(sid, interval, remote, db_path)
    return merge_minute_bars(stored, remote)


BIAOKE_MINUTE_SIDS = ("TWII", "2330", "SOX")
BIAOKE_MINUTE_IVS = ("15", "60")
_LAST_BIAOKE_MINUTES = 0.0


def _minute_px(val: Any) -> str:
    try:
        n = float(val)
    except (TypeError, ValueError):
        return ""
    if abs(n - round(n)) < 0.05:
        return str(int(round(n)))
    return f"{n:.2f}".rstrip("0").rstrip(".")


def minute_day_cover(
    stock_id: str,
    interval: str,
    ymd: str,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """某日日盤的 15／60 分覆蓋。台指期從 08:45；60 分滿 4 根即可。沒庫回空。"""
    day = _ymd(ymd)
    if not day or not db_path:
        return {}
    sid = str(stock_id or "").strip()
    iv = "15" if normalize_interval(interval) == "15" else "60"
    bars = load_minute_bars(sid, interval, db_path)
    cash: List[Dict[str, Any]] = []
    lo_hm = 845 if sid.upper() in {"TX", "TXF"} else 900
    need = 4 if iv == "60" else 8
    for b in bars:
        ts = str(b.get("t") or "")
        if len(ts) < 12 or ts[:8] != day:
            continue
        try:
            hm = int(ts[8:12])
        except ValueError:
            continue
        if lo_hm <= hm <= 1345:
            cash.append(b)
    if len(cash) < need:
        return {}
    return {
        "n": len(cash),
        "high": max(float(b["h"]) for b in cash),
        "low": min(float(b["l"]) for b in cash),
        "from": str(cash[0].get("t") or ""),
        "to": str(cash[-1].get("t") or ""),
        "session": "day",
        "stock_id": sid,
        "interval": iv,
    }


def minute_night_cover(
    ymd: str,
    db_path: Optional[str] = None,
    *,
    stock_id: str = "TX",
    interval: str = "15",
) -> Dict[str, Any]:
    """某日夜盤：當日 15:00～23:45＋次日 00:00～05:00。來源期交所成交，不是 Yahoo。"""
    from datetime import datetime, timedelta

    day = _ymd(ymd)
    if not day or not db_path:
        return {}
    try:
        nxt = (datetime.strptime(day, "%Y%m%d") + timedelta(days=1)).strftime("%Y%m%d")
    except ValueError:
        return {}
    bars = load_minute_bars(stock_id, interval, db_path)
    night: List[Dict[str, Any]] = []
    for b in bars:
        ts = str(b.get("t") or "")
        if len(ts) < 12:
            continue
        d, hm_s = ts[:8], ts[8:12]
        try:
            hm = int(hm_s)
        except ValueError:
            continue
        if d == day and 1500 <= hm <= 2345:
            night.append(b)
        elif d == nxt and 0 <= hm <= 500:
            night.append(b)
    if len(night) < 8:
        return {}
    return {
        "n": len(night),
        "high": max(float(b["h"]) for b in night),
        "low": min(float(b["l"]) for b in night),
        "from": str(night[0].get("t") or ""),
        "to": str(night[-1].get("t") or ""),
        "session": "night",
        "stock_id": str(stock_id),
        "interval": "15" if normalize_interval(interval) == "15" else "60",
        "source": "taifex",
    }


def minute_cover_note(
    cover: Optional[Dict[str, Any]],
    *,
    night: bool,
) -> str:
    """給建檔／判斷卡。有柱只報高低，不准數他圖上的段。"""
    session = str((cover or {}).get("session") or "")
    n = int((cover or {}).get("n") or 0)
    have = bool(cover) and n >= 4
    iv = str((cover or {}).get("interval") or "15")
    unit = "60 分" if iv == "60" else "15 分"
    sid = str((cover or {}).get("stock_id") or "")
    who = "勤誠 " if sid == "8210" else ("台指期 " if sid.upper() in {"TX", "TXF"} else "")
    if night:
        if have and session == "night":
            h = _minute_px((cover or {}).get("high"))
            l = _minute_px((cover or {}).get("low"))
            return (
                f"夜盤 {unit}官方（期交所成交）{n} 根，高 {h} 低 {l}；"
                f"不發明他圖上哪幾段。"
            )
        return "夜盤 15 分官方還沒進這段，不數這則的段。"
    if have and session != "night":
        h = _minute_px((cover or {}).get("high"))
        l = _minute_px((cover or {}).get("low"))
        return f"{who}日盤 {unit}庫有 {n} 根，高 {h} 低 {l}；不發明他圖上哪幾段。"
    return "庫沒 15 分，不數這則的段。"


def refresh_biaoke_minutes(
    db_path: str,
    *,
    min_age_s: int = 1800,
) -> Dict[str, Any]:
    """飆大對質用：Yahoo 日盤 15＋60 分，外加期交所台指期夜盤成交。pytest 不打外網。

    期交所 zip 還沒補滿 30 日窗時，不受 30 分冷卻擋住。
    """
    global _LAST_BIAOKE_MINUTES
    import time

    stats: Dict[str, Any] = {"ok": False, "saved": 0, "sids": []}
    path = str(db_path or "").strip()
    if not path:
        return stats
    if os.getenv("PYTEST_CURRENT_TEST") and os.getenv("WAYNE_ALLOW_MINUTES") != "1":
        return {**stats, "skipped": "pytest"}
    from taifex_ticks import CATCHUP_MIN_ZIPS, refresh_tx_minutes, zip_count

    catching = zip_count(path) < CATCHUP_MIN_ZIPS
    now = time.monotonic()
    yahoo_fresh = bool(
        _LAST_BIAOKE_MINUTES
        and now - _LAST_BIAOKE_MINUTES < max(60, int(min_age_s))
    )
    if yahoo_fresh and not catching:
        return {**stats, "ok": True, "skipped": "fresh"}
    ensure_minute_bars_table(path)
    saved = 0
    got: List[str] = []
    if not yahoo_fresh:
        for sid in BIAOKE_MINUTE_SIDS:
            for iv in BIAOKE_MINUTE_IVS:
                remote = _download_yahoo_minutes(sid, iv, path)
                if not remote:
                    continue
                saved += save_minute_bars(sid, iv, remote, path, source="yahoo")
                got.append(f"{sid}:{iv}:{len(remote)}")
        saved += _refresh_qincheng_60(path)
    tx: Dict[str, Any] = {}
    try:
        tx = refresh_tx_minutes(path)
        saved += int(tx.get("saved") or 0)
        if tx.get("days"):
            got.append("TX:" + ",".join(str(x) for x in tx.get("days") or []))
    except Exception:
        tx = {"ok": False}
    if int(tx.get("saved") or 0) > 0:
        try:
            from biaoke_claims import refresh_wave_minute_hits

            stats["wave_hits"] = refresh_wave_minute_hits(path)
        except Exception:
            stats["wave_hits"] = 0
        try:
            from biaoke_why import refresh_minute_why_cards

            stats["why_cards"] = refresh_minute_why_cards(path)
        except Exception:
            stats["why_cards"] = 0
    if not yahoo_fresh:
        _LAST_BIAOKE_MINUTES = time.monotonic()
    stats.update({"ok": True, "saved": saved, "sids": got, "tx": tx})
    return stats


def _refresh_qincheng_60(db_path: str) -> int:
    """勤誠 2025-06-19 他看 60 分。Yahoo 長 range 有那天就進庫；沒有不准編。"""
    have = load_minute_bars("8210", "60", db_path)
    if any(str(b.get("t") or "").startswith("20250619") for b in have):
        return 0
    if have:
        return 0
    remote = _download_yahoo_minutes("8210", "60", db_path)
    if not remote:
        return 0
    return save_minute_bars("8210", "60", remote, db_path, source="yahoo")


def ensure_scenario_minutes(stock_id: str, db_path: str, last_ymd: str = "") -> None:
    """情境預估用：這個代號的 1 分、15 分與 60 分都補到末日。不受飆大白名單限制。pytest 不打外網。"""
    import os

    sid = str(stock_id or "").strip()
    path = str(db_path or "").strip()
    if not sid or not path:
        return
    if os.getenv("PYTEST_CURRENT_TEST") and os.getenv("WAYNE_ALLOW_MINUTES") != "1":
        return
    day = "".join(ch for ch in str(last_ymd or "") if ch.isdigit())[:8]
    for iv in ("1", "15", "60"):
        have = load_minute_bars(sid, iv, path)
        last = str(have[-1].get("t") or "")[:8] if have else ""
        if day and last >= day:
            continue
        try:
            fetch_yahoo_minutes(sid, iv, path)
        except Exception:
            continue


def official_day_bar(stock_id: str, ymd: str, db_path: str) -> Dict[str, float]:
    """當日官方日柱。沒有這天回空。量沿用庫內單位（張）。"""
    day = "".join(ch for ch in str(ymd or "") if ch.isdigit())[:8]
    sid = str(stock_id or "").strip()
    if not day or not sid or not db_path:
        return {}
    try:
        with closing(_connect(db_path, readonly=True)) as conn:
            row = conn.execute(
                "SELECT high, low, close, volume FROM daily_quotes WHERE stock_id=? AND date=? LIMIT 1",
                (sid, day),
            ).fetchone()
    except Exception:
        return {}
    if not row or row[2] is None:
        return {}
    return {
        "high": float(row[0]),
        "low": float(row[1]),
        "close": float(row[2]),
        "volume": float(row[3] or 0),
    }


def _limit_tick(px: float) -> float:
    """台股跳動：500～1000 為 1、100～500 為 0.5、50～100 為 0.1、10～50 為 0.05。"""
    x = abs(float(px))
    if x >= 1000:
        return 5.0
    if x >= 500:
        return 1.0
    if x >= 100:
        return 0.5
    if x >= 50:
        return 0.1
    if x >= 10:
        return 0.05
    return 0.01


def _ceil_tick(px: float) -> float:
    import math

    tick = _limit_tick(px)
    return round(math.ceil((float(px) / tick) - 1e-9) * tick, 2)


def _floor_tick(px: float) -> float:
    import math

    tick = _limit_tick(px)
    return round(math.floor((float(px) / tick) + 1e-9) * tick, 2)


def align_minute_window_to_official(
    bars: List[Dict[str, Any]], stock_id: str, db_path: str
) -> List[Dict[str, Any]]:
    """放大鏡視窗裡每一個交易日都用官方日柱校正，不只最後一天。"""
    if not bars or not stock_id or not db_path:
        return bars
    days = sorted({str(b.get("t") or "")[:8] for b in bars if len(str(b.get("t") or "")) >= 8})
    days = [d for d in days if len(d) == 8 and d.isdigit()]
    if not days:
        return bars
    marks = ",".join("?" for _ in days)
    try:
        with closing(_connect(db_path, readonly=True)) as conn:
            rows = conn.execute(
                f"SELECT date, high, low, close, volume FROM daily_quotes "
                f"WHERE stock_id=? AND date IN ({marks})",
                (str(stock_id), *days),
            ).fetchall()
    except Exception:
        return bars
    out = bars
    for date, high, low, close, volume in rows:
        if close is None:
            continue
        out = align_minute_day_to_official(
            out,
            {"high": float(high), "low": float(low), "close": float(close), "volume": float(volume or 0)},
            str(date),
        )
    return out


def align_minute_day_to_official(
    bars: List[Dict[str, Any]], official: Dict[str, float], ymd: str
) -> List[Dict[str, Any]]:
    """最後交易日的分 K 用官方高、低、收、量校正。Yahoo 漏掉收盤競價時，量會少一截。"""
    day = "".join(ch for ch in str(ymd or "") if ch.isdigit())[:8]
    if not day or not official or not bars:
        return bars
    idx = [i for i, b in enumerate(bars) if str(b.get("t") or "")[:8] == day]
    if not idx:
        return bars
    out = [dict(b) for b in bars]
    vol_sum = sum(float(out[i].get("v") or 0) for i in idx)
    official_v = float(official.get("volume") or 0)
    if official_v > 0 and vol_sum > 0 and abs(vol_sum - official_v) / official_v > 0.01:
        scale = official_v / vol_sum
        for i in idx:
            out[i]["v"] = float(out[i].get("v") or 0) * scale
    hi = float(official.get("high") or 0)
    lo = float(official.get("low") or 0)
    cl = float(official.get("close") or 0)
    if hi > 0:
        top_i = max(idx, key=lambda i: float(out[i].get("h") or 0))
        if float(out[top_i].get("h") or 0) < hi:
            out[top_i]["h"] = hi
    if lo > 0:
        bot_i = min(idx, key=lambda i: float(out[i].get("l") or 0))
        if float(out[bot_i].get("l") or 0) > lo:
            out[bot_i]["l"] = lo
    if cl > 0:
        last = idx[-1]
        out[last]["c"] = cl
        out[last]["h"] = max(float(out[last].get("h") or 0), cl)
        out[last]["l"] = min(float(out[last].get("l") or cl), cl) if float(out[last].get("l") or 0) else cl
    return out


def limit_lock_note(bars: List[Dict[str, Any]], prev_close: float, ymd: str) -> str:
    """昨收 ±10% 為漲跌停。鎖死後又爆量打開、反彈遇壓，就寫進診斷。沒有這個行為回空字串。"""
    day = "".join(ch for ch in str(ymd or "") if ch.isdigit())[:8]
    if not day or prev_close <= 0:
        return ""
    down = _ceil_tick(prev_close * 0.9)
    up = _floor_tick(prev_close * 1.1)
    day_bars = [b for b in bars if str(b.get("t") or "")[:8] == day]
    if len(day_bars) < 2:
        return ""
    tol = max(prev_close * 0.002, 0.5)

    def _locked(b: Dict[str, Any], px: float) -> bool:
        return abs(float(b.get("h") or 0) - px) <= tol and abs(float(b.get("l") or 0) - px) <= tol

    down_touch = sum(1 for b in day_bars if abs(float(b.get("l") or 0) - down) <= tol)
    up_touch = sum(1 for b in day_bars if abs(float(b.get("h") or 0) - up) <= tol)
    if down_touch >= 2:
        side, lock_n, px = "跌停", down_touch, down
    elif up_touch >= 2:
        side, lock_n, px = "漲停", up_touch, up
    else:
        return ""
    hi = max(float(b.get("h") or 0) for b in day_bars)
    lo = min(float(b.get("l") or 0) for b in day_bars)
    cl = float(day_bars[-1].get("c") or 0)
    if side == "跌停" and hi <= px + tol:
        return ""
    if side == "漲停" and lo >= px - tol:
        return ""
    gaps = []
    for a, b in zip(day_bars, day_bars[1:]):
        ta, tb = str(a.get("t") or ""), str(b.get("t") or "")
        if len(ta) < 12 or len(tb) < 12 or ta[:8] != tb[:8]:
            continue
        minutes = (int(tb[8:10]) * 60 + int(tb[10:12])) - (int(ta[8:10]) * 60 + int(ta[10:12]))
        if minutes > 0:
            gaps.append(minutes)
    step = 1.0
    if gaps:
        med = sorted(gaps)[len(gaps) // 2]
        step = 0.25 if med <= 20 else (0.5 if med <= 40 else 1.0)
    hours = min(4.5, lock_n * step)
    hours_s = f"{hours:.1f}".rstrip("0").rstrip(".")
    return (
        f"盤中{side} {px:g} 鎖死約 {hours_s} 小時後爆量打開，"
        f"高 {hi:g} 遇壓收 {cl:g}"
    )


def render_kline_html(
    stock_id: str,
    db_path: str = "",
    interval: str = "D",
    *,
    live: bool = False,
    span: int | None = None,
) -> str:
    sid = str(stock_id or "").strip()
    if not sid:
        return (
            "<!DOCTYPE html><html lang='zh-Hant'><head><meta charset='utf-8'>"
            "<title>查無代號</title></head><body>查無代號</body></html>"
        )
    start = normalize_interval(interval)
    name = _stock_name(sid, db_path or None)
    head = f"{sid} {name}".strip()
    if not listed_kline_ok(sid, db_path or None):
        return (
            "<!DOCTYPE html><html lang='zh-Hant'><head><meta charset='utf-8'>"
            f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{_esc(head or sid)}</title></head><body>"
            f"<p style='font-family:sans-serif;margin:2em;text-align:center'>"
            f"{_esc(head or sid)}　沒有這張 K 線頁。"
            "</p></body></html>"
        )
    market = plain_market_label(sid, db_path or None)
    bars = load_daily_bars(sid, db_path or None)
    if live:
        bars = merge_live_daily(sid, bars, db_path or "")
    packed = packed_series(bars)
    nav = {}
    try:
        from wayne_navigator import nav_overlay_from_bars

        nav = nav_overlay_from_bars(packed.get("D") or []) or {}
    except Exception:
        nav = {}
    try:
        span_n = int(span) if span is not None else 0
    except (TypeError, ValueError):
        span_n = 0
    if span_n < 0:
        span_n = 0
    if span_n > 400:
        span_n = 400
    payload = {
        "sid": sid,
        "start": start,
        "packed": packed,
        "nav": nav,
        "span": span_n,
    }
    stamp = ""
    try:
        from decision_card_signals import format_card_query_stamp

        last_t = ""
        daily = packed.get("D") or []
        if daily:
            last_t = str(daily[-1].get("t") or "")[:8]
        date_s, clock_s = format_card_query_stamp(
            is_live=bool(live),
            latest_date=last_t,
            emerging=(market == "興櫃"),
            market=str(market or ""),
            stock_id=str(sid or ""),
        )
        stamp = f"{date_s} {clock_s}　"
    except Exception:
        stamp = ""
    if market == "興櫃":
        extra = (
            "官方日均價約 180 根，輕點對價、左右拖、雙指縮放；紫／綠箭頭跟高低卡同一套。"
            if span_n >= 120
            else "官方日均價，輕點對價、左右拖移動；高低箭頭跟導航圖同一套。"
        )
    else:
        extra = (
            "導航約 180 根日K，輕點對價、左右拖、雙指縮放；紫／綠箭頭跟高低卡同一套。"
            if span_n >= 120
            else "日K 輕點對價、左右拖移動；高低箭頭跟導航圖同一套。"
        ) + "可改 15 分／60 分，或五日／十日／月線／季線。"
    if market == "興櫃":
        extra += "五日／十日／月線／季線可改；15 分／60 分有資料才有。"
    sub = f"{market}　{stamp}" + extra
    page = (
        _PAGE.replace("@@TITLE@@", _esc(f"{head}　K線"))
        .replace("@@HEAD@@", _esc(head))
        .replace("@@SUB@@", _esc(sub))
        .replace("@@DATA@@", json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    )
    return page


def _esc(text: str) -> str:
    return (
        str(text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
