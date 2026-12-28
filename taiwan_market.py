# -*- coding: utf-8 -*-
"""台灣加權指數深度研究：持久化、regime、桶權重、勝率回測。"""
from __future__ import annotations

import logging
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import requests

logger = logging.getLogger(__name__)

_SESSION = requests.Session()
_SESSION.headers.update({"User-Agent": "WayneBot/1.0"})
_INDEX_YAHOO = "%5ETWII"
_INDEX_SYMBOL = "TWII"
TW_EQUITY_INDEX_SYMBOLS = frozenset({"TWII", "OTC", "TPEX"})
_TW_NO_SATURDAY_SINCE = "20200101"
_INDEX_TWSE_NAME = "發行量加權股價指數"
_INDEX_CLOSE_DIFF_ALERT_PCT = 0.1
_OFFICIAL_LOOKBACK_DAYS = 5

# 大盤 regime → 海選桶加減分（>1 較積極、<1 較保守）
REGIME_BUCKET_MULT: Dict[str, Dict[str, float]] = {
    "bull": {
        "leave_zero": 1.15,
        "ma60_lower": 1.15,
        "golden_buy": 1.1,
        "revenue_cross": 1.1,
        "select_01": 1.12,
        "select_02": 1.05,
        "select_03": 1.0,
        "half_year_high": 1.08,
        "day_trade": 1.1,
        "overnight": 1.05,
    },
    "neutral": {k: 1.0 for k in (
        "leave_zero", "ma60_lower", "golden_buy", "revenue_cross", "select_01",
        "select_02", "select_03", "half_year_high", "day_trade", "overnight",
    )},
    "bear": {
        "leave_zero": 0.9,
        "ma60_lower": 0.9,
        "golden_buy": 1.05,
        "revenue_cross": 0.85,
        "select_01": 0.72,
        "select_02": 0.75,
        "select_03": 0.8,
        "half_year_high": 0.78,
        "day_trade": 0.55,
        "overnight": 0.55,
    },
}

REGIME_BUCKET_CAP: Dict[str, Dict[str, int]] = {
    "bull": {"leave_zero": 9, "ma60_lower": 9, "select_01": 9, "half_year_high": 9},
    "neutral": {},
    "bear": {
        "leave_zero": 6,
        "ma60_lower": 6,
        "select_01": 5,
        "select_02": 5,
        "select_03": 5,
        "half_year_high": 5,
        "day_trade": 4,
        "overnight": 4,
    },
}

# L3 Regime+（P4）：趨勢／末端／衰竭／修復；海選權重 v2
REGIME_PLUS_LABELS: Dict[str, str] = {
    "trend_up": "多頭延伸",
    "trend_up_late": "多頭末端",
    "range": "箱型震盪",
    "trend_down": "空頭延伸",
    "down_exhaust": "空頭衰竭",
    "repair": "跌後修復",
}

REGIME_PLUS_BUCKET_MULT: Dict[str, Dict[str, float]] = {
    "trend_up": {
        **REGIME_BUCKET_MULT["bull"],
        "day_trade": 1.12,
        "overnight": 1.08,
    },
    "trend_up_late": {
        "leave_zero": 1.05,
        "ma60_lower": 1.05,
        "golden_buy": 1.05,
        "revenue_cross": 0.95,
        "select_01": 0.92,
        "select_02": 0.9,
        "select_03": 0.92,
        "half_year_high": 0.85,
        "day_trade": 0.75,
        "overnight": 0.75,
    },
    "range": dict(REGIME_BUCKET_MULT["neutral"]),
    "trend_down": dict(REGIME_BUCKET_MULT["bear"]),
    "down_exhaust": {
        **REGIME_BUCKET_MULT["bear"],
        "golden_buy": 1.08,
        "leave_zero": 0.95,
        "ma60_lower": 0.95,
        "day_trade": 0.5,
        "overnight": 0.5,
    },
    "repair": {
        "leave_zero": 1.08,
        "ma60_lower": 1.08,
        "golden_buy": 1.12,
        "revenue_cross": 1.0,
        "select_01": 1.05,
        "select_02": 1.0,
        "select_03": 1.0,
        "half_year_high": 1.0,
        "day_trade": 0.85,
        "overnight": 0.85,
    },
}

REGIME_PLUS_BUCKET_CAP: Dict[str, Dict[str, int]] = {
    "trend_up": {"leave_zero": 9, "ma60_lower": 9, "select_01": 9, "half_year_high": 9},
    "trend_up_late": {"select_01": 6, "half_year_high": 6, "day_trade": 5, "overnight": 5},
    "trend_down": dict(REGIME_BUCKET_CAP["bear"]),
    "down_exhaust": {"day_trade": 3, "overnight": 3, "select_01": 5},
    "repair": {},
    "range": {},
}

_REGIME_PLUS_CONFIRM_DAYS = 2

_BETA_LOOKBACK = 60
_BETA_DOWNWEIGHT_STATES = frozenset({"trend_down", "trend_up_late"})

def ensure_index_daily_table(db_path: str) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS index_daily (
                date TEXT NOT NULL,
                symbol TEXT NOT NULL DEFAULT 'TWII',
                close REAL NOT NULL,
                volume REAL DEFAULT 0,
                pct_change REAL DEFAULT 0,
                ma20 REAL,
                ma60 REAL,
                regime TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (date, symbol)
            );
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_index_daily_sym ON index_daily(symbol, date);"
        )
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(index_daily)")}
        for name in ("open", "high", "low"):
            if name not in cols:
                conn.execute(f"ALTER TABLE index_daily ADD COLUMN {name} REAL")
        conn.commit()
    finally:
        conn.close()


def _index_ma_pair(closes: List[float]) -> Tuple[float, float]:
    """與 sync_index_daily 同公式：n≥5 才算 ma20；n≥20 才算 ma60；不准寫 0 充數。"""
    if not closes:
        return 0.0, 0.0
    last = float(closes[-1])
    if last <= 0:
        return 0.0, 0.0
    if len(closes) < 5:
        return last, last
    window20 = closes[-20:]
    ma20 = float(sum(window20) / len(window20))
    if len(closes) >= 20:
        window60 = closes[-60:]
        ma60 = float(sum(window60) / len(window60))
    else:
        ma60 = ma20
    return ma20, ma60


def recompute_index_moving_averages(
    db_path: str,
    symbol: str,
    dates: Optional[List[str]] = None,
) -> int:
    """用庫內該 symbol 已收 close 重算 ma20/ma60。overlay 新列禁止再寫 0。"""
    sid = str(symbol or "").strip().upper() or _INDEX_SYMBOL
    ensure_index_daily_table(db_path)
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT date, close FROM index_daily WHERE symbol=? AND close>0 ORDER BY date",
            (sid,),
        ).fetchall()
        if not rows:
            return 0
        days = [str(r[0]) for r in rows]
        closes = [float(r[1]) for r in rows]
        want = {str(d).replace("-", "")[:8] for d in (dates or []) if str(d).strip()}
        if want:
            idxs = [i for i, d in enumerate(days) if d in want]
            if not idxs:
                return 0
            start = min(idxs)
        else:
            start = 0
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        n = 0
        for i in range(start, len(days)):
            ma20, ma60 = _index_ma_pair(closes[: i + 1])
            if ma20 <= 0:
                continue
            conn.execute(
                "UPDATE index_daily SET ma20=?, ma60=?, updated_at=? WHERE date=? AND symbol=?",
                (ma20, ma60, now, days[i], sid),
            )
            n += 1
        conn.commit()
        return n
    finally:
        conn.close()


INDEX_MA20_FILL_SYMBOLS = ("SOX", "IXIC", "OTC")


def fill_index_ma20(db_path: str, symbols: Optional[List[str]] = None) -> Dict[str, int]:
    """SOX／IXIC／OTC（富果 IX0043／Yahoo ^TWOII 備援寫入列）走同一套 _index_ma_pair 補齊 ma20。"""
    out: Dict[str, int] = {}
    for sid in (symbols or list(INDEX_MA20_FILL_SYMBOLS)):
        out[str(sid)] = recompute_index_moving_averages(db_path, str(sid))
    return out


def _parse_tpex_trading_index_payload(payload: Any) -> List[Dict[str, Any]]:
    """櫃買官方 tradingIndex JSON → date/close/volume/pct。沒真數不上。"""
    tables = (payload or {}).get("tables") or []
    data = (tables[0].get("data") if tables else None) or (payload or {}).get("aaData") or []
    out: List[Dict[str, Any]] = []
    for row in data:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        raw_day = str(row[0] or "").strip()
        digits = "".join(ch for ch in raw_day if ch.isdigit())
        if len(digits) == 7:
            day = f"{int(digits[:3]) + 1911:04d}{digits[3:5]}{digits[5:7]}"
        elif len(digits) == 8:
            day = digits
        else:
            parts = raw_day.replace("-", "/").split("/")
            if len(parts) != 3:
                continue
            try:
                y, m, d = int(parts[0]), int(parts[1]), int(parts[2])
            except (TypeError, ValueError):
                continue
            if y < 1911:
                y += 1911
            day = f"{y:04d}{m:02d}{d:02d}"
        if len(day) != 8 or is_tw_index_off_session("OTC", day):
            continue
        try:
            close = float(str(row[4]).replace(",", ""))
        except (TypeError, ValueError, AttributeError):
            continue
        if close <= 0:
            continue
        vol = pct = None
        try:
            vol = float(str(row[1]).replace(",", ""))
        except (TypeError, ValueError, AttributeError):
            vol = None
        try:
            pct = float(str(row[5]).replace(",", "").replace("+", ""))
        except (TypeError, ValueError, AttributeError):
            pct = None
        out.append({"date": day, "close": close, "volume": vol or 0.0, "pct_change": pct or 0.0})
    return out


def _fetch_otc_index_month(year: int, month: int) -> List[Dict[str, Any]]:
    url = (
        "https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingIndex"
        f"?date={int(year):04d}/{int(month):02d}/01&response=json"
    )
    try:
        resp = _SESSION.get(url, timeout=20)
        resp.raise_for_status()
        rows = _parse_tpex_trading_index_payload(resp.json() or {})
        if rows:
            return rows
    except Exception:
        logger.warning("櫃買指數月窗 %s/%s 抓不到", year, month, exc_info=True)
    return []


def _otc_complete_bar(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """統一櫃買日線：close 必有；缺 OHLC 時用 close 填滿，不准留下 NULL。"""
    day = "".join(ch for ch in str((row or {}).get("date") or "") if ch.isdigit())[:8]
    try:
        close = float((row or {}).get("close"))
    except (TypeError, ValueError):
        return None
    if len(day) != 8 or close <= 0:
        return None
    def _px(key: str) -> float:
        try:
            val = float((row or {}).get(key))
        except (TypeError, ValueError):
            val = 0.0
        return val if val > 0 else close

    vol = 0.0
    try:
        vol = float((row or {}).get("volume") or 0)
    except (TypeError, ValueError):
        vol = 0.0
    pct = 0.0
    try:
        if (row or {}).get("pct_change") is not None:
            pct = float(row.get("pct_change"))
    except (TypeError, ValueError):
        pct = 0.0
    return {
        "date": day,
        "open": _px("open"),
        "high": _px("high"),
        "low": _px("low"),
        "close": close,
        "volume": vol,
        "pct_change": pct,
    }


def _fetch_otc_fugle_ohlc() -> List[Dict[str, Any]]:
    """富果 IX0043 日 K；無 Key 或失敗回空，不碰金鑰字元。"""
    try:
        import fugle_client
    except Exception:
        return []
    try:
        if not fugle_client.configured():
            return []
        now = datetime.now(timezone(timedelta(hours=8)))
        start = (now - timedelta(days=70)).strftime("%Y-%m-%d")
        end = now.strftime("%Y-%m-%d")
        raw = fugle_client.client().historical_candles("OTC", start, end, "D") or []
    except Exception:
        logger.warning("櫃買指數富果日K抓不到", exc_info=True)
        return []
    out: List[Dict[str, Any]] = []
    prev = None
    for item in raw:
        if not isinstance(item, dict):
            continue
        day = "".join(ch for ch in str(item.get("date") or item.get("t") or "") if ch.isdigit())[:8]
        try:
            close = float(item.get("close") or item.get("c"))
        except (TypeError, ValueError):
            continue
        if len(day) != 8 or close <= 0 or is_tw_index_off_session("OTC", day):
            continue
        pct = 0.0
        if prev and prev > 0:
            pct = (close - prev) / prev * 100.0
        packed = _otc_complete_bar(
            {
                "date": day,
                "open": item.get("open", item.get("o")),
                "high": item.get("high", item.get("h")),
                "low": item.get("low", item.get("l")),
                "close": close,
                "volume": item.get("volume", item.get("v")),
                "pct_change": round(pct, 2),
            }
        )
        if packed:
            out.append(packed)
            prev = close
    return out


def _fetch_otc_yahoo_ohlc(range_: str = "2mo") -> List[Dict[str, Any]]:
    """Yahoo ^TWOII 完整 OHLC，格式對齊 _fetch_index_daily。"""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/%5ETWOII?interval=1d&range={range_}"
    try:
        resp = _SESSION.get(url, timeout=20)
        resp.raise_for_status()
        result = (resp.json().get("chart") or {}).get("result") or []
    except Exception:
        logger.warning("櫃買指數 Yahoo 日K抓不到", exc_info=True)
        return []
    if not result:
        return []
    block = result[0]
    stamps = block.get("timestamp") or []
    q = ((block.get("indicators") or {}).get("quote") or [{}])[0]
    opens = q.get("open") or []
    highs = q.get("high") or []
    lows = q.get("low") or []
    closes = q.get("close") or []
    vols = q.get("volume") or []
    rows: List[Dict[str, Any]] = []
    prev = None
    for i, ts in enumerate(stamps):
        cl = closes[i] if i < len(closes) else None
        if cl is None:
            continue
        day = pd.Timestamp(ts, unit="s", tz="UTC").tz_convert("Asia/Taipei").strftime("%Y%m%d")
        if is_tw_index_off_session("OTC", day):
            continue
        c = float(cl)
        pct = 0.0
        if prev and prev > 0:
            pct = (c - prev) / prev * 100.0
        packed = _otc_complete_bar(
            {
                "date": day,
                "open": opens[i] if i < len(opens) else None,
                "high": highs[i] if i < len(highs) else None,
                "low": lows[i] if i < len(lows) else None,
                "close": c,
                "volume": vols[i] if i < len(vols) else 0,
                "pct_change": round(pct, 2),
            }
        )
        if packed:
            rows.append(packed)
            prev = c
    return rows


def _fetch_otc_index_bars() -> List[Dict[str, Any]]:
    """櫃買指數日線：富果 IX0043 → Yahoo ^TWOII → 舊 TPEx 收盤（OHLC 用收填滿）。"""
    now = datetime.now(timezone(timedelta(hours=8)))
    months = [(now.year, now.month)]
    y, m = now.year, now.month - 1
    if m < 1:
        y, m = y - 1, 12
    months.append((y, m))
    by_day: Dict[str, Dict[str, Any]] = {}
    for yy, mm in months:
        for row in _fetch_otc_index_month(yy, mm):
            packed = _otc_complete_bar(row)
            if packed:
                by_day[packed["date"]] = packed
    for row in _fetch_otc_yahoo_ohlc():
        by_day[row["date"]] = row
    for row in _fetch_otc_fugle_ohlc():
        by_day[row["date"]] = row
    return [by_day[k] for k in sorted(by_day)]


def sync_otc_index_daily(db_path: str) -> Dict[str, Any]:
    """盤後：櫃買指數寫入 index_daily symbol=OTC（含 OHLC），並重算 ma20/ma60。"""
    ensure_index_daily_table(db_path)
    bars = _fetch_otc_index_bars()
    if not bars:
        return {"ok": False, "rows": 0, "symbol": "OTC"}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = sqlite3.connect(db_path)
    n = 0
    dates: List[str] = []
    try:
        for row in bars:
            packed = _otc_complete_bar(row)
            if not packed:
                continue
            day = packed["date"]
            conn.execute(
                """
                INSERT INTO index_daily(
                    date, symbol, open, high, low, close, volume, pct_change, regime, updated_at
                ) VALUES (?, 'OTC', ?, ?, ?, ?, ?, ?, 'unknown', ?)
                ON CONFLICT(date, symbol) DO UPDATE SET
                    open=excluded.open,
                    high=excluded.high,
                    low=excluded.low,
                    close=excluded.close,
                    volume=CASE
                        WHEN excluded.volume > 0 THEN excluded.volume
                        ELSE index_daily.volume
                    END,
                    pct_change=excluded.pct_change,
                    updated_at=excluded.updated_at
                """,
                (
                    day,
                    packed["open"],
                    packed["high"],
                    packed["low"],
                    packed["close"],
                    packed["volume"],
                    packed["pct_change"],
                    now,
                ),
            )
            dates.append(day)
            n += 1
        conn.commit()
    finally:
        conn.close()
    recomputed = recompute_index_moving_averages(db_path, "OTC")
    sidecar = fill_index_ma20(db_path)
    return {
        "ok": True,
        "rows": n,
        "symbol": "OTC",
        "latest": dates[-1] if dates else "",
        "ma_updated": recomputed,
        "sidecar_ma": sidecar,
    }


def _clean_index_num(val: Any, *, is_float: bool = True) -> float:
    if val is None:
        return 0.0
    s = str(val).replace(",", "").replace("+", "").strip()
    if s in ("--", "-", "", "N/A", "null", "None"):
        return 0.0
    try:
        return float(s) if is_float else float(int(float(s)))
    except (TypeError, ValueError):
        return 0.0


def _fetch_twse_index_close(date: str) -> Optional[Dict[str, Any]]:
    """證交所 MI_INDEX 加權指數收盤（單日 YYYYMMDD）。"""
    d = str(date or "").replace("-", "")[:8]
    if len(d) != 8:
        return None
    url = (
        "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
        f"?date={d}&type=ALLBUT0999&response=json"
    )
    try:
        resp = _SESSION.get(url, timeout=40)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        logger.debug("TWSE MI_INDEX %s failed: %s", d, exc)
        return None
    stat = str(data.get("stat") or "")
    if stat.upper() != "OK" or "沒有符合" in stat or "很抱歉" in stat:
        return None
    for table in data.get("tables", []):
        title = str(table.get("title") or "")
        if "價格指數" not in title or "臺灣證券交易所" not in title:
            continue
        for row in table.get("data", []):
            if len(row) < 5 or str(row[0]).strip() != _INDEX_TWSE_NAME:
                continue
            close = _clean_index_num(row[1])
            if close <= 0:
                return None
            pct = _clean_index_num(row[4])
            sign_raw = str(row[2] or "") + str(row[3] or "")
            if "-" in sign_raw or "green" in sign_raw or "跌" in sign_raw:
                pct = -abs(pct)
            elif "+" in sign_raw or "red" in sign_raw or "漲" in sign_raw:
                pct = abs(pct)
            return {
                "date": d,
                "close": close,
                "pct_change": round(pct, 2),
                "source": "twse",
            }
    return None


def ensure_index_breadth_daily_table(db_path: str) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS index_breadth_daily (
                date TEXT NOT NULL PRIMARY KEY,
                up_count INTEGER NOT NULL DEFAULT 0,
                down_count INTEGER NOT NULL DEFAULT 0,
                limit_up INTEGER NOT NULL DEFAULT 0,
                limit_down INTEGER NOT NULL DEFAULT 0,
                flat_count INTEGER NOT NULL DEFAULT 0,
                up_tw INTEGER NOT NULL DEFAULT 0,
                down_tw INTEGER NOT NULL DEFAULT 0,
                up_two INTEGER NOT NULL DEFAULT 0,
                down_two INTEGER NOT NULL DEFAULT 0,
                source TEXT NOT NULL DEFAULT 'twse',
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


def _parse_count_cell(val: Any) -> Tuple[int, int]:
    """MI_INDEX 儲存格：'4,107(47)' → (4107, 47)；'845' → (845, 0)。"""
    s = str(val or "").replace(",", "").replace("+", "").strip()
    if not s or s in ("--", "-", "N/A"):
        return 0, 0
    m = re.match(r"(-?\d+(?:\.\d+)?)(?:\((\d+)\))?$", s)
    if not m:
        n = int(_clean_index_num(val, is_float=False))
        return n, 0
    return int(float(m.group(1))), int(m.group(2) or 0)


def _parse_breadth_row_cells(row: List[Any]) -> Tuple[int, int, int]:
    """解析 MI_INDEX 漲跌列：回傳 (上市, 上櫃, 合計或第三欄)。"""
    if not row or len(row) < 2:
        return 0, 0, 0
    tw, _ = _parse_count_cell(row[1])
    two, _ = _parse_count_cell(row[2]) if len(row) > 2 else (0, 0)
    if len(row) > 3:
        total, _ = _parse_count_cell(row[-1])
    else:
        total = tw + two
    if total <= 0 and (tw > 0 or two > 0):
        total = tw + two
    return tw, two, total


def _fetch_twse_index_breadth(date: str) -> Optional[Dict[str, Any]]:
    """證交所 MI_INDEX 漲跌證券數合計（單日 YYYYMMDD）。"""
    d = str(date or "").replace("-", "")[:8]
    if len(d) != 8:
        return None
    url = (
        "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
        f"?date={d}&type=ALL&response=json"
    )
    try:
        resp = _SESSION.get(url, timeout=40)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        logger.debug("TWSE MI_INDEX breadth %s failed: %s", d, exc)
        return None
    stat = str(data.get("stat") or "")
    if stat.upper() != "OK" or "沒有符合" in stat or "很抱歉" in stat:
        return None
    for table in data.get("tables", []):
        title = str(table.get("title") or "")
        if "漲跌證券數合計" not in title:
            continue
        out: Dict[str, int] = {
            "up_tw": 0,
            "down_tw": 0,
            "up_two": 0,
            "down_two": 0,
            "limit_up": 0,
            "limit_down": 0,
            "flat_count": 0,
        }
        for row in table.get("data", []):
            label = str(row[0] if row else "").replace(" ", "")
            tw, two, total = _parse_breadth_row_cells(row)
            tw_lim = _parse_count_cell(row[1])[1] if len(row) > 1 else 0
            two_lim = _parse_count_cell(row[2])[1] if len(row) > 2 else 0
            # 新表：「上漲(漲停)」同一列，括號才是漲停家數。先認上漲／下跌。
            if "上漲" in label:
                out["up_tw"], out["up_two"] = tw, two
                if "漲停" in label:
                    out["limit_up"] = tw_lim + two_lim
            elif "下跌" in label:
                out["down_tw"], out["down_two"] = tw, two
                if "跌停" in label:
                    out["limit_down"] = tw_lim + two_lim
            elif "漲停" in label:
                out["limit_up"] = total or tw + two
            elif "跌停" in label:
                out["limit_down"] = total or tw + two
            elif "平盤" in label or "持平" in label:
                out["flat_count"] = total or tw + two
        up = out["up_tw"] + out["up_two"]
        down = out["down_tw"] + out["down_two"]
        if up + down <= 0:
            return None
        return {
            "date": d,
            "up_count": up,
            "down_count": down,
            "limit_up": out["limit_up"],
            "limit_down": out["limit_down"],
            "flat_count": out["flat_count"],
            "up_tw": out["up_tw"],
            "down_tw": out["down_tw"],
            "up_two": out["up_two"],
            "down_two": out["down_two"],
            "source": "twse",
        }
    return None


def load_index_breadth_daily(db_path: str, as_of: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """讀 index_breadth_daily；無該日列則 None。"""
    ensure_index_breadth_daily_table(db_path)
    ref = str(as_of or "").replace("-", "")[:8]
    conn = sqlite3.connect(db_path)
    try:
        if ref:
            row = conn.execute(
                """
                SELECT date, up_count, down_count, limit_up, limit_down, flat_count,
                       up_tw, down_tw, up_two, down_two, source
                FROM index_breadth_daily WHERE date = ?
                """,
                (ref,),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT date, up_count, down_count, limit_up, limit_down, flat_count,
                       up_tw, down_tw, up_two, down_two, source
                FROM index_breadth_daily ORDER BY date DESC LIMIT 1
                """
            ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    up, down = int(row[1] or 0), int(row[2] or 0)
    if up + down <= 0:
        return None
    return {
        "date": str(row[0]),
        "up_count": up,
        "down_count": down,
        "limit_up": int(row[3] or 0),
        "limit_down": int(row[4] or 0),
        "flat_count": int(row[5] or 0),
        "up_tw": int(row[6] or 0),
        "down_tw": int(row[7] or 0),
        "up_two": int(row[8] or 0),
        "down_two": int(row[9] or 0),
        "up_ratio": round(up / (up + down), 4),
        "source": str(row[10] or "twse"),
    }


def backfill_breadth_from_quotes(db_path: str) -> Dict[str, Any]:
    """用已入庫的官方日 K 現股／KY 漲跌家數填表。不另抓網、不含 ETF／權證。"""
    ensure_index_breadth_daily_table(db_path)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = sqlite3.connect(db_path)
    try:
        has_q = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_quotes'"
        ).fetchone()
        has_u = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_universe'"
        ).fetchone()
        if not has_q or not has_u:
            return {"ok": False, "rows": 0, "source": "quotes"}
        cur = conn.execute(
            """
            INSERT INTO index_breadth_daily(
                date, up_count, down_count, limit_up, limit_down, flat_count,
                up_tw, down_tw, up_two, down_two, source, updated_at
            )
            SELECT
                q.date,
                SUM(CASE WHEN q.pct_change > 0 THEN 1 ELSE 0 END),
                SUM(CASE WHEN q.pct_change < 0 THEN 1 ELSE 0 END),
                0,
                0,
                SUM(CASE WHEN IFNULL(q.pct_change, 0) = 0 THEN 1 ELSE 0 END),
                SUM(CASE WHEN q.pct_change > 0 AND u.market_type = 'TW' THEN 1 ELSE 0 END),
                SUM(CASE WHEN q.pct_change < 0 AND u.market_type = 'TW' THEN 1 ELSE 0 END),
                SUM(CASE WHEN q.pct_change > 0 AND u.market_type = 'TWO' THEN 1 ELSE 0 END),
                SUM(CASE WHEN q.pct_change < 0 AND u.market_type = 'TWO' THEN 1 ELSE 0 END),
                'quotes',
                ?
            FROM daily_quotes q
            INNER JOIN stock_universe u ON u.stock_id = q.stock_id
            WHERE u.asset_type IN ('STOCK', 'KY')
            GROUP BY q.date
            HAVING SUM(CASE WHEN q.pct_change > 0 THEN 1 ELSE 0 END)
                 + SUM(CASE WHEN q.pct_change < 0 THEN 1 ELSE 0 END) > 0
            ON CONFLICT(date) DO UPDATE SET
                up_count=excluded.up_count,
                down_count=excluded.down_count,
                flat_count=excluded.flat_count,
                up_tw=excluded.up_tw,
                down_tw=excluded.down_tw,
                up_two=excluded.up_two,
                down_two=excluded.down_two,
                source='quotes',
                updated_at=excluded.updated_at,
                limit_up=index_breadth_daily.limit_up,
                limit_down=index_breadth_daily.limit_down
            """,
            (now,),
        )
        conn.commit()
        n = int(cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0)
        if n <= 0:
            n = int(conn.execute("SELECT COUNT(*) FROM index_breadth_daily").fetchone()[0] or 0)
    except sqlite3.OperationalError:
        logger.debug("breadth from quotes skipped", exc_info=True)
        return {"ok": False, "rows": 0, "source": "quotes"}
    finally:
        conn.close()
    return {"ok": n > 0, "rows": n, "source": "quotes"}


def _overlay_breadth_limits(db_path: str, date: str) -> bool:
    """MI_INDEX 只補漲停／跌停家數，不覆蓋現股漲跌家數。"""
    row = _fetch_twse_index_breadth(date)
    if not row:
        return False
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            UPDATE index_breadth_daily
            SET limit_up=?, limit_down=?, updated_at=?
            WHERE date=?
            """,
            (
                int(row.get("limit_up") or 0),
                int(row.get("limit_down") or 0),
                datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                str(date).replace("-", "")[:8],
            ),
        )
        conn.commit()
        return conn.total_changes > 0
    finally:
        conn.close()


def sync_index_breadth_daily(db_path: str, dates: Optional[List[str]] = None) -> Dict[str, Any]:
    """盤後：先用日 K 現股／KY 填漲跌家數（可回補空表），再對當日補漲停跌停。"""
    filled = backfill_breadth_from_quotes(db_path)
    if not dates:
        from trading_calendar import fuse_end_trading_date

        dates = [fuse_end_trading_date()]
    limits = 0
    for raw in dates:
        d = str(raw or "").replace("-", "")[:8]
        if len(d) != 8:
            continue
        if _overlay_breadth_limits(db_path, d):
            limits += 1
    latest = ""
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT date FROM index_breadth_daily ORDER BY date DESC LIMIT 1"
        ).fetchone()
        latest = str(row[0]) if row else ""
    except sqlite3.OperationalError:
        latest = ""
    finally:
        conn.close()
    return {
        "ok": bool(filled.get("ok")),
        "rows": int(filled.get("rows") or 0),
        "limits": limits,
        "latest": latest,
        "source": "quotes",
    }


_FUTURES_SYMBOL = "TX"
_FUTURES_SYMBOLS = ("TX", "TE")
_TAIFEX_OPENAPI = "https://openapi.taifex.com.tw/v1/DailyMarketReportFut"
_TAIFEX_HIST_URL = "https://www.taifex.com.tw/cht/3/futDataDown"
_TAIFEX_INST_FUT_URL = (
    "https://openapi.taifex.com.tw/v1/"
    "MarketDataOfMajorInstitutionalTradersDetailsOfFuturesContractsBytheDate"
)
_TX_CONTRACT_NAME = "臺股期貨"
_TX_FOREIGN_ITEM = "外資及陸資"


def ensure_futures_daily_table(db_path: str) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS futures_daily (
                date TEXT NOT NULL,
                symbol TEXT NOT NULL DEFAULT 'TX',
                session TEXT NOT NULL DEFAULT 'regular',
                contract_month TEXT,
                open REAL,
                high REAL,
                low REAL,
                close REAL NOT NULL,
                settlement REAL,
                volume INTEGER DEFAULT 0,
                open_interest INTEGER DEFAULT 0,
                pct_change REAL DEFAULT 0,
                source TEXT NOT NULL DEFAULT 'taifex',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (date, symbol, session)
            );
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_futures_daily_sym ON futures_daily(symbol, date);"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS futures_inst_oi (
                date TEXT NOT NULL,
                contract TEXT NOT NULL,
                item TEXT NOT NULL,
                oi_long INTEGER NOT NULL,
                oi_short INTEGER NOT NULL,
                oi_net INTEGER NOT NULL,
                source TEXT NOT NULL DEFAULT 'taifex',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (date, contract, item)
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


def ensure_futures_inst_oi_table(db_path: str) -> None:
    ensure_futures_daily_table(db_path)


def _fetch_taifex_inst_fut_rows() -> List[Dict[str, Any]]:
    """期交所三大法人期貨契約明細（最新交易日）。失敗回空，不編。"""
    try:
        resp = _SESSION.get(_TAIFEX_INST_FUT_URL, timeout=20)
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, list) else []
    except Exception:
        logger.debug("期交所三大法人期貨明細讀不到", exc_info=True)
        return []


def _parse_taifex_tx_inst_oi_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for raw in rows or []:
        contract = str(raw.get("ContractCode") or raw.get("contract") or "").strip()
        if contract != _TX_CONTRACT_NAME:
            continue
        item = str(raw.get("Item") or raw.get("item") or "").strip()
        if not item:
            continue
        date = _norm_ymd(raw.get("Date") or raw.get("date") or "")
        if len(date) != 8:
            continue
        oi_long = _taifex_num(raw.get("OpenInterest(Long)"), allow_dash=True)
        oi_short = _taifex_num(raw.get("OpenInterest(Short)"), allow_dash=True)
        if oi_long is None or oi_short is None:
            continue
        oi_net = _taifex_num(raw.get("OpenInterest(Net)"), allow_dash=True)
        if oi_net is None:
            oi_net = float(oi_long) - float(oi_short)
        out.append(
            {
                "date": date,
                "contract": contract,
                "item": item,
                "oi_long": int(oi_long),
                "oi_short": int(oi_short),
                "oi_net": int(oi_net),
                "source": "taifex",
            }
        )
    return out


def sync_futures_inst_oi(db_path: str) -> Dict[str, Any]:
    """寫入臺股期貨三大法人未平倉多空口；沒官方列就不寫。"""
    ensure_futures_inst_oi_table(db_path)
    parsed = _parse_taifex_tx_inst_oi_rows(_fetch_taifex_inst_fut_rows())
    if not parsed:
        return {"ok": False, "rows": 0, "latest": ""}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    written = 0
    latest = ""
    conn = sqlite3.connect(db_path)
    try:
        for row in parsed:
            conn.execute(
                """
                INSERT INTO futures_inst_oi(
                    date, contract, item, oi_long, oi_short, oi_net, source, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date, contract, item) DO UPDATE SET
                    oi_long=excluded.oi_long,
                    oi_short=excluded.oi_short,
                    oi_net=excluded.oi_net,
                    source=excluded.source,
                    updated_at=excluded.updated_at
                """,
                (
                    row["date"],
                    row["contract"],
                    row["item"],
                    row["oi_long"],
                    row["oi_short"],
                    row["oi_net"],
                    row["source"],
                    now,
                ),
            )
            written += 1
            latest = row["date"]
        conn.commit()
    finally:
        conn.close()
    return {"ok": written > 0, "rows": written, "latest": latest}


def load_futures_tx_foreign_oi(
    db_path: str, as_of: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """外資及陸資、臺股期貨未平倉多／空口。沒列就回 None。"""
    if not db_path or db_path == ":memory:":
        return None
    ensure_futures_inst_oi_table(db_path)
    d = _norm_ymd(as_of or "")
    conn = sqlite3.connect(db_path)
    try:
        row = None
        if d:
            row = conn.execute(
                """
                SELECT date, oi_long, oi_short, oi_net
                FROM futures_inst_oi
                WHERE contract=? AND item=? AND date<=?
                ORDER BY date DESC LIMIT 1
                """,
                (_TX_CONTRACT_NAME, _TX_FOREIGN_ITEM, d),
            ).fetchone()
        if not row:
            row = conn.execute(
                """
                SELECT date, oi_long, oi_short, oi_net
                FROM futures_inst_oi
                WHERE contract=? AND item=?
                ORDER BY date DESC LIMIT 1
                """,
                (_TX_CONTRACT_NAME, _TX_FOREIGN_ITEM),
            ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return {
        "date": str(row[0]),
        "oi_long": int(row[1] or 0),
        "oi_short": int(row[2] or 0),
        "oi_net": int(row[3] or 0),
        "item": _TX_FOREIGN_ITEM,
        "contract": _TX_CONTRACT_NAME,
    }


def _tx_oi_series(db_path: str, item: str, as_of: str, limit: int = 6) -> List[Dict[str, Any]]:
    """臺股期貨某一法人列的未平倉，由舊到新。沒表就空。"""
    if not db_path or db_path == ":memory:" or not item:
        return []
    ensure_futures_inst_oi_table(db_path)
    d = _norm_ymd(as_of or "")
    conn = sqlite3.connect(db_path)
    try:
        if d:
            rows = conn.execute(
                """
                SELECT date, oi_long, oi_short
                FROM futures_inst_oi
                WHERE contract=? AND item=? AND date<=?
                ORDER BY date DESC LIMIT ?
                """,
                (_TX_CONTRACT_NAME, item, d, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT date, oi_long, oi_short
                FROM futures_inst_oi
                WHERE contract=? AND item=?
                ORDER BY date DESC LIMIT ?
                """,
                (_TX_CONTRACT_NAME, item, int(limit)),
            ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    out = [
        {"date": str(r[0]), "oi_long": int(r[1] or 0), "oi_short": int(r[2] or 0)}
        for r in reversed(rows or [])
        if r and r[0]
    ]
    return out


def _shorts_strictly_rising(rows: List[Dict[str, Any]], steps: int = 2) -> bool:
    """最近 steps 段空單一口一口增加。少於 steps+1 列就不算持續。"""
    if len(rows) < steps + 1:
        return False
    tail = rows[-(steps + 1) :]
    prev = int(tail[0]["oi_short"])
    for row in tail[1:]:
        cur = int(row["oi_short"])
        if cur <= prev:
            return False
        prev = cur
    return True


def tx_foreign_short_hedge_line(db_path: str, as_of: str) -> str:
    """外資持續加碼放空及避險。

    要同時有：頁面基準日的外資空單，而且最近兩段都在加空；
    以及名稱含「避險」的官方列，最近兩段空單也在加。
    缺任一段、或最新一日不是基準日，就不把這句印成事實。
    """
    day = _norm_ymd(as_of or "")
    foreign = _tx_oi_series(db_path, _TX_FOREIGN_ITEM, day)
    if not foreign or _norm_ymd(foreign[-1]["date"]) != day:
        return ""
    if not _shorts_strictly_rising(foreign, 2):
        return ""
    hedge_rows: List[Dict[str, Any]] = []
    if db_path and db_path != ":memory:":
        ensure_futures_inst_oi_table(db_path)
        conn = sqlite3.connect(db_path)
        try:
            names = conn.execute(
                """
                SELECT DISTINCT item FROM futures_inst_oi
                WHERE contract=? AND date<=?
                """,
                (_TX_CONTRACT_NAME, day),
            ).fetchall()
        except sqlite3.Error:
            names = []
        finally:
            conn.close()
        for (name,) in names or []:
            label = str(name or "")
            if "避險" not in label:
                continue
            series = _tx_oi_series(db_path, label, day)
            if series and _norm_ymd(series[-1]["date"]) == day and _shorts_strictly_rising(series, 2):
                hedge_rows = series
                break
    if not hedge_rows:
        return ""
    return "外資持續加碼放空及避險"


def _taifex_num(val: Any, *, allow_dash: bool = True) -> Optional[float]:
    if val is None:
        return None
    s = str(val).replace(",", "").strip()
    if allow_dash and s in ("-", "--", "", "NULL", "null", "None"):
        return None
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


_TX_SESS_CACHE: Tuple[float, Dict[str, Dict[str, Dict[str, Dict[str, Any]]]]] = (0.0, {})
_TX_SESS_TTL = 900.0
_SESSION_LABEL = {"regular": "一般", "night": "盤後"}
_SESSION_DB = {"一般": "regular", "盤後": "night"}


def _norm_futures_symbol(raw: Any) -> str:
    s = str(raw or _FUTURES_SYMBOL).strip().upper()
    return s if s in _FUTURES_SYMBOLS else _FUTURES_SYMBOL


def _pick_front_month_tx_rows(
    rows: List[Dict[str, Any]],
    *,
    trading_session: str = "一般",
    symbol: str = _FUTURES_SYMBOL,
) -> Optional[Dict[str, Any]]:
    """同日多月份：成交量最大之近月（一般＝日盤、盤後＝夜盤）。symbol=TX 台指／TE 電子。"""
    want = str(trading_session or "一般")
    want_sym = _norm_futures_symbol(symbol)
    reg = [
        r
        for r in rows
        if str(r.get("Contract") or r.get("contract") or "").upper() == want_sym
        and str(r.get("TradingSession") or r.get("session") or "一般") == want
    ]
    if not reg:
        return None
    best = max(reg, key=lambda r: int(_taifex_num(r.get("Volume") or r.get("volume"), allow_dash=True) or 0))
    close = _taifex_num(best.get("Last") or best.get("close") or best.get("SettlementPrice"))
    if close is None or close <= 0:
        close = _taifex_num(best.get("SettlementPrice") or best.get("settlement"))
    if close is None or close <= 0:
        return None
    settle = _taifex_num(best.get("SettlementPrice") or best.get("settlement"))
    pct_raw = _taifex_num(best.get("%") or best.get("pct_change"))
    if pct_raw is None:
        chg = _taifex_num(best.get("Change") or best.get("pct_change"))
        if chg is not None and close:
            pct_raw = chg / close * 100.0
    return {
        "date": _norm_ymd(best.get("Date") or best.get("date")),
        "symbol": want_sym,
        "contract_month": str(best.get("ContractMonth(Week)") or best.get("contract_month") or "").strip(),
        "open": _taifex_num(best.get("Open") or best.get("open")) or close,
        "high": _taifex_num(best.get("High") or best.get("high")) or close,
        "low": _taifex_num(best.get("Low") or best.get("low")) or close,
        "close": close,
        "settlement": settle or close,
        "volume": int(_taifex_num(best.get("Volume") or best.get("volume"), allow_dash=True) or 0),
        "open_interest": int(_taifex_num(best.get("OpenInterest") or best.get("open_interest"), allow_dash=True) or 0),
        "pct_change": round(float(pct_raw or 0), 2),
        "source": "taifex",
        "session": _SESSION_DB.get(want, "regular"),
    }


def _decode_official_bytes(raw: bytes) -> str:
    """官方 CSV：utf-8-sig → utf-8 → cp950 → big5。只解 big5 會把 utf-8 的「交易日期」解成亂碼。"""
    if not raw:
        return ""
    last = ""
    for enc in ("utf-8-sig", "utf-8", "cp950", "big5"):
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        last = text
        if "交易日期" in text or "契約" in text or "Date" in text[:240]:
            return text
    if last:
        return last
    return raw.decode("big5", errors="replace")


def _parse_taifex_history_csv(
    content: bytes, *, symbol: str = _FUTURES_SYMBOL
) -> Dict[str, Dict[str, Dict[str, Any]]]:
    import csv
    import io

    want_sym = _norm_futures_symbol(symbol)
    text = _decode_official_bytes(content)
    reader = csv.DictReader(io.StringIO(text))
    by_date: Dict[str, List[Dict[str, Any]]] = {}
    for row in reader:
        raw_date = str(row.get("交易日期") or row.get("Date") or "").strip()
        d = _norm_ymd(raw_date.replace("/", "-"))
        if len(d) != 8:
            continue
        sess = str(row.get("交易時段") or row.get("TradingSession") or "一般").strip()
        if sess not in ("一般", "盤後"):
            continue
        contract = str(row.get("契約") or row.get("Contract") or "").strip().upper()
        if contract != want_sym:
            continue
        by_date.setdefault(d, []).append(
            {
                "Date": d,
                "Contract": contract,
                "ContractMonth(Week)": str(row.get("到期月份(週別)") or "").strip(),
                "Open": row.get("開盤價"),
                "High": row.get("最高價"),
                "Low": row.get("最低價"),
                "Last": row.get("收盤價"),
                "Change": row.get("漲跌價"),
                "%": row.get("漲跌%"),
                "Volume": row.get("成交量"),
                "SettlementPrice": row.get("結算價"),
                "OpenInterest": row.get("未沖銷契約數"),
                "TradingSession": sess,
            }
        )
    out: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for d, rows in by_date.items():
        sess = _sessions_from_taifex_rows(rows, symbol=want_sym)
        if sess:
            out[d] = sess
    return out


def _download_taifex_history_chunk(
    start: str, end: str, *, symbol: str = _FUTURES_SYMBOL
) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """TAIFEX 歷史下載（單次約 31 日）。"""
    want_sym = _norm_futures_symbol(symbol)
    payload = {
        "down_type": "1",
        "commodity_id": want_sym,
        "queryStartDate": start,
        "queryEndDate": end,
    }
    try:
        resp = _SESSION.post(_TAIFEX_HIST_URL, data=payload, timeout=60)
        resp.raise_for_status()
        if not resp.content or len(resp.content) < 40:
            return {}
        return _parse_taifex_history_csv(resp.content, symbol=want_sym)
    except Exception as exc:
        logger.debug("TAIFEX history %s %s-%s failed: %s", want_sym, start, end, exc)
        return {}


def _taifex_openapi_all_rows() -> List[Dict[str, Any]]:
    try:
        resp = _SESSION.get(_TAIFEX_OPENAPI, timeout=40)
        resp.raise_for_status()
        rows = resp.json()
    except Exception as exc:
        logger.debug("TAIFEX OpenAPI failed: %s", exc)
        return []
    return rows if isinstance(rows, list) else []


def _sessions_from_taifex_rows(
    rows: List[Dict[str, Any]], *, symbol: str = _FUTURES_SYMBOL
) -> Dict[str, Dict[str, Any]]:
    want_sym = _norm_futures_symbol(symbol)
    out: Dict[str, Dict[str, Any]] = {}
    for db_sess, label in (("regular", "一般"), ("night", "盤後")):
        picked = _pick_front_month_tx_rows(rows, trading_session=label, symbol=want_sym)
        if picked:
            picked["session"] = db_sess
            picked["symbol"] = want_sym
            out[db_sess] = picked
    return out


def _cached_taifex_all_sessions() -> Dict[str, Dict[str, Dict[str, Dict[str, Any]]]]:
    """OpenAPI 一次回最近交易日；date → symbol → session。15 分鐘快取。"""
    global _TX_SESS_CACHE
    now = time.time()
    ts, data = _TX_SESS_CACHE
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return data
    if data and now - ts < _TX_SESS_TTL:
        return data
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for r in _taifex_openapi_all_rows():
        d = _norm_ymd(r.get("Date"))
        if len(d) != 8:
            continue
        grouped.setdefault(d, []).append(r)
    out: Dict[str, Dict[str, Dict[str, Dict[str, Any]]]] = {}
    for d, rows in grouped.items():
        by_sym: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for sym in _FUTURES_SYMBOLS:
            sess = _sessions_from_taifex_rows(rows, symbol=sym)
            if sess:
                by_sym[sym] = sess
        if by_sym:
            out[d] = by_sym
    if out:
        _TX_SESS_CACHE = (now, out)
    return out


def _cached_taifex_sessions_by_date() -> Dict[str, Dict[str, Dict[str, Any]]]:
    """台指 TX 日盤＋夜盤。舊呼叫仍走這層，不要拿到電子期。"""
    all_s = _cached_taifex_all_sessions()
    out: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for d, by_sym in (all_s or {}).items():
        if not isinstance(by_sym, dict):
            continue
        tx = by_sym.get("TX")
        if isinstance(tx, dict) and ("regular" in tx or "night" in tx):
            out[d] = dict(tx)
    return out


def _fetch_taifex_tx_sessions(
    date: str, *, symbol: str = _FUTURES_SYMBOL
) -> Dict[str, Dict[str, Any]]:
    """指定日的日盤／夜盤。對不到該日時不拿別日來充數。

    OpenAPI 快取常只有日盤、缺夜盤：不准就此 return，必須再打歷史 CSV 補夜盤
    （波浪／遠窗電子盤第二來源）。
    """
    d = _norm_ymd(date)
    want_sym = _norm_futures_symbol(symbol)
    if len(d) != 8:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    cached = _cached_taifex_all_sessions()
    found = (
        ((cached.get(d) or {}).get(want_sym) or {})
        if isinstance(cached.get(d), dict)
        else {}
    )
    if isinstance(found, dict):
        for key in ("regular", "night"):
            row = found.get(key)
            if row and row.get("close"):
                out[key] = dict(row)
    # 日＋夜都齊才可早退；缺夜盤／全日 → 歷史 CSV 備援
    if out.get("regular") and out.get("night"):
        return out
    dt = datetime.strptime(d, "%Y%m%d")
    start = (dt - timedelta(days=5)).strftime("%Y/%m/%d")
    end = (dt + timedelta(days=5)).strftime("%Y/%m/%d")
    chunk = _download_taifex_history_chunk(start, end, symbol=want_sym)
    hist = chunk.get(d) or {}
    for key in ("regular", "night"):
        if out.get(key):
            continue
        row = hist.get(key) if isinstance(hist, dict) else None
        if row and row.get("close"):
            out[key] = dict(row)
    return out


def _fetch_taifex_openapi_by_date(target: str) -> Optional[Dict[str, Any]]:
    sess = _fetch_taifex_tx_sessions(target)
    return sess.get("regular")


def _fetch_taifex_tx_day(date: str) -> Optional[Dict[str, Any]]:
    d = _norm_ymd(date)
    if len(d) != 8:
        return None
    sess = _fetch_taifex_tx_sessions(d)
    if sess.get("regular"):
        return sess["regular"]
    return None


def load_futures_daily(
    db_path: str, as_of: Optional[str] = None, *, symbol: str = _FUTURES_SYMBOL
) -> Optional[Dict[str, Any]]:
    ensure_futures_daily_table(db_path)
    want_sym = _norm_futures_symbol(symbol)
    ref = _norm_ymd(as_of) if as_of else ""
    conn = sqlite3.connect(db_path)
    try:
        if ref:
            row = conn.execute(
                """
                SELECT date, contract_month, open, high, low, close, settlement,
                       volume, open_interest, pct_change, source
                FROM futures_daily
                WHERE symbol=? AND session='regular' AND date=?
                """,
                (want_sym, ref),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT date, contract_month, open, high, low, close, settlement,
                       volume, open_interest, pct_change, source
                FROM futures_daily
                WHERE symbol=? AND session='regular'
                ORDER BY date DESC LIMIT 1
                """,
                (want_sym,),
            ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return _row_to_futures(row, session="regular", symbol=want_sym)


def _row_to_futures(row, *, session: str, symbol: str = _FUTURES_SYMBOL) -> Dict[str, Any]:
    return {
        "date": str(row[0]),
        "contract_month": str(row[1] or ""),
        "open": float(row[2] or 0),
        "high": float(row[3] or 0),
        "low": float(row[4] or 0),
        "close": float(row[5] or 0),
        "settlement": float(row[6] or row[5] or 0),
        "volume": int(row[7] or 0),
        "open_interest": int(row[8] or 0),
        "pct_change": float(row[9] or 0),
        "source": str(row[10] or "taifex"),
        "session": session,
        "symbol": _norm_futures_symbol(symbol),
    }


def format_sox_tx_te_night_oneline(
    db_path: str,
    as_of: Optional[str] = None,
    *,
    us_snap: Optional[Dict[str, Any]] = None,
    now: Optional[datetime] = None,
) -> str:
    """費半＋台指夜＋電子夜一句（只官方數）。缺真數就省略該段；全缺回空字串。

    給大盤頁頭／開盤前省事對照；不准發明浪號或預測句。
    費半必須對上 expected_us_print_session；落後＝省略該段，不准沿用舊％冒充現況。
    """
    bits: List[str] = []
    src_bits: List[str] = []
    try:
        from us_overnight import (
            effective_sox_pct,
            expected_us_print_session,
            refresh_us_for_market_page,
            _us_session_ymd,
        )

        wall = now
        if wall is None:
            wall = datetime.now(timezone(timedelta(hours=8)))
        elif wall.tzinfo is None:
            wall = wall.replace(tzinfo=timezone(timedelta(hours=8)))
        exp = str(expected_us_print_session(wall, db_path) or "").replace("-", "")[:8]
        us = us_snap if isinstance(us_snap, dict) else None
        if not us:
            ref = _norm_ymd(as_of) if as_of else ""
            if not ref:
                try:
                    ref = resolve_market_as_of(db_path, None)
                except Exception:
                    ref = ""
            if ref:
                try:
                    us = refresh_us_for_market_page(db_path, ref, now=wall) or {}
                except Exception:
                    us = {}
        sess = _us_session_ymd(us) if us else ""
        # 明確過期／按鍵 miss → 不寫費半％
        if us and (us.get("_press_miss") or us.get("_fallback")):
            us = None
        elif us and exp and sess and sess < exp:
            us = None
        elif us and exp and not sess:
            # 測資常只給 sox_pct；有 us_snap 且呼叫端已核對時仍可用
            if us_snap is None:
                us = None
        sox = effective_sox_pct(us or {}) if us else None
        if sox is not None:
            bits.append(f"費半{float(sox):+.2f}%")
            if sess and len(sess) == 8:
                src_bits.append(f"費半{sess[4:6]}/{sess[6:8]}")
            else:
                src_bits.append("美股費半現金收")
    except Exception:
        logger.debug("夜盤一句費半略過", exc_info=True)
    for sym, label in (("TX", "台指夜"), ("TE", "電子夜")):
        try:
            row = load_futures_night(db_path, as_of, symbol=sym, now=now)
        except Exception:
            row = None
        if not row or row.get("close") is None:
            continue
        try:
            close = float(row.get("close") or 0)
        except (TypeError, ValueError):
            continue
        if close <= 0:
            continue
        pct = row.get("pct_change")
        day = str(row.get("date") or "")[:8]
        if pct is not None:
            try:
                bits.append(f"{label}{float(pct):+.2f}%")
            except (TypeError, ValueError):
                bits.append(f"{label}{close:,.0f}")
        else:
            bits.append(f"{label}{close:,.0f}")
        if day:
            src_bits.append(f"{label}{day[4:6]}/{day[6:8]}" if len(day) == 8 else day)
    if not bits:
        return ""
    src = "／".join(dict.fromkeys(src_bits)) if src_bits else "官方"
    has_sox = any(str(b).startswith("費半") for b in bits)
    tail = "美股時區標費半來源" if has_sox else "缺費半新列則省略"
    return f"夜盤對照　{'　'.join(bits)}（{src}；{tail}）"


def load_futures_night(
    db_path: str,
    as_of: Optional[str] = None,
    *,
    symbol: str = _FUTURES_SYMBOL,
    now: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    """期貨夜盤（盤後時段）。沒有列就回 None。symbol=TX 台指／TE 電子。

    as_of 當現金基準日時，夜盤官方 date 可到下一開市日標籤（週五夜＝週一），
    並受台北牆鐘 futures_night_date_cap 限制；不准用更舊夜盤冒充現況。
    """
    ensure_futures_daily_table(db_path)
    want_sym = _norm_futures_symbol(symbol)
    ref = _norm_ymd(as_of) if as_of else ""
    if ref:
        try:
            from trading_calendar import futures_night_query_ceiling

            ref = futures_night_query_ceiling(ref, now=now)
        except Exception:
            pass
    conn = sqlite3.connect(db_path)
    try:
        if ref:
            row = conn.execute(
                """
                SELECT date, contract_month, open, high, low, close, settlement,
                       volume, open_interest, pct_change, source
                FROM futures_daily
                WHERE symbol=? AND session='night' AND date<=?
                ORDER BY date DESC LIMIT 1
                """,
                (want_sym, ref),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT date, contract_month, open, high, low, close, settlement,
                       volume, open_interest, pct_change, source
                FROM futures_daily
                WHERE symbol=? AND session='night'
                ORDER BY date DESC LIMIT 1
                """,
                (want_sym,),
            ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return _row_to_futures(row, session="night", symbol=want_sym)


def _upsert_futures_session_row(
    db_path: str, row: Dict[str, Any], *, symbol: str, sess: str
) -> None:
    """把單一官方日／夜盤列寫進 futures_daily（有真 close 才寫）。"""
    if not row or not row.get("close"):
        return
    ensure_futures_daily_table(db_path)
    want_sym = _norm_futures_symbol(symbol)
    day = _norm_ymd(row.get("date"))
    if len(day) != 8:
        return
    sess_key = str(sess or row.get("session") or "regular")
    if sess_key not in ("regular", "night"):
        sess_key = "regular"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO futures_daily(
                date, symbol, session, contract_month, open, high, low, close,
                settlement, volume, open_interest, pct_change, source, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(date, symbol, session) DO UPDATE SET
                contract_month=excluded.contract_month,
                open=excluded.open, high=excluded.high, low=excluded.low,
                close=excluded.close, settlement=excluded.settlement,
                volume=excluded.volume, open_interest=excluded.open_interest,
                pct_change=excluded.pct_change, source=excluded.source,
                updated_at=excluded.updated_at
            """,
            (
                day,
                want_sym,
                sess_key,
                row.get("contract_month") or "",
                float(row.get("open") or row["close"]),
                float(row.get("high") or row["close"]),
                float(row.get("low") or row["close"]),
                float(row["close"]),
                float(row.get("settlement") or row["close"]),
                int(row.get("volume") or 0),
                int(row.get("open_interest") or 0),
                float(row.get("pct_change") or 0),
                str(row.get("source") or "taifex"),
                now,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def resolve_futures_night(
    db_path: str,
    as_of: Optional[str] = None,
    *,
    symbol: str = _FUTURES_SYMBOL,
    now: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    """庫內夜盤優先；若現金 as_of 對應的最新夜盤標籤尚未入庫，歷史／OpenAPI 補齊再回。"""
    want_sym = _norm_futures_symbol(symbol)
    try:
        from trading_calendar import futures_night_query_ceiling

        ceiling = futures_night_query_ceiling(as_of, now=now)
    except Exception:
        ceiling = _norm_ymd(as_of) if as_of else ""
    night = load_futures_night(db_path, as_of, symbol=want_sym, now=now)
    n_date = _norm_ymd((night or {}).get("date"))
    if night and night.get("close") and (not ceiling or n_date >= ceiling):
        return night
    # 天花板（下一開市日標籤）上的夜盤：OpenAPI 常晚一天，改走歷史 chunk。
    probe_dates: List[str] = []
    if ceiling:
        probe_dates.append(ceiling)
    cash = _norm_ymd(as_of)
    if cash and cash not in probe_dates:
        probe_dates.append(cash)
    for d in probe_dates:
        if len(d) != 8:
            continue
        if night and n_date and d <= n_date:
            continue
        try:
            sess = _fetch_taifex_tx_sessions(d, symbol=want_sym)
        except Exception:
            sess = {}
        row = (sess or {}).get("night") if isinstance(sess, dict) else None
        if row and row.get("close"):
            try:
                _upsert_futures_session_row(db_path, row, symbol=want_sym, sess="night")
            except Exception:
                logger.debug("夜盤補寫略過 %s %s", want_sym, d, exc_info=True)
            return row
    cached = _cached_taifex_all_sessions()
    if cached:
        want = ceiling or cash
        dates = [want] if want in cached else []
        dates.extend(sorted(cached, reverse=True))
        for d in dates:
            if want and d > want:
                continue
            row = ((cached.get(d) or {}).get(want_sym) or {}).get("night")
            if row and row.get("close"):
                return row
    return night if night and night.get("close") else None


def _nearest_futures_daily(
    db_path: str, as_of: str, *, symbol: str = _FUTURES_SYMBOL
) -> Optional[Dict[str, Any]]:
    ensure_futures_daily_table(db_path)
    want_sym = _norm_futures_symbol(symbol)
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            """
            SELECT date FROM futures_daily
            WHERE symbol=? AND session='regular' AND date <= ?
            ORDER BY date DESC LIMIT 1
            """,
            (want_sym, _norm_ymd(as_of)),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return load_futures_daily(db_path, str(row[0]), symbol=want_sym)


_TX_HISTORY_START = "202403"


def _tx_month_bounds(yyyymm: str) -> Tuple[str, str]:
    y = str(yyyymm).replace("-", "")[:6]
    yyyy, mm = int(y[:4]), int(y[4:6])
    start = f"{yyyy:04d}/{mm:02d}/01"
    if mm == 12:
        end = f"{yyyy:04d}/12/31"
    else:
        last = datetime(yyyy, mm + 1, 1) - timedelta(days=1)
        end = last.strftime("%Y/%m/%d")
    return start, end


def backfill_tx_monthly_gap(db_path: str, *, force: bool = False) -> Dict[str, Any]:
    """台指期日／夜缺 2024-03 起的月份，用期交所月檔一次補。已齊就停，不逐日打。

    飆大對質要用 3/15 19660、6/2 21937、7/4 24730、7/29 低。庫只從 2025-01 起＝對不到。
    pytest 預設不打外網。
    """
    empty = {"ok": False, "rows": 0, "fetched": 0, "skipped": 0}
    if not db_path:
        return empty
    if os.environ.get("PYTEST_CURRENT_TEST") and not force:
        return {**empty, "reason": "pytest"}
    ensure_futures_daily_table(db_path)
    conn = sqlite3.connect(db_path, timeout=30.0)
    try:
        row = conn.execute(
            "SELECT MIN(date), COUNT(*) FROM futures_daily "
            "WHERE symbol=? AND session='regular'",
            (_FUTURES_SYMBOL,),
        ).fetchone()
    finally:
        conn.close()
    mn = _norm_ymd((row or [None])[0] or "")
    n = int((row or [None, 0])[1] or 0)
    if n >= 200 and mn and mn <= f"{_TX_HISTORY_START}31":
        return {**empty, "ok": True, "reason": "already", "min": mn, "n": n}
    end_ym = datetime.now(timezone.utc).strftime("%Y%m")
    y, m = int(_TX_HISTORY_START[:4]), int(_TX_HISTORY_START[4:6])
    months: List[str] = []
    while f"{y:04d}{m:02d}" <= end_ym:
        months.append(f"{y:04d}{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    written = 0
    fetched = 0
    skipped = 0
    conn = sqlite3.connect(db_path, timeout=30.0)
    try:
        have = conn.execute(
            "SELECT date FROM futures_daily WHERE symbol=? AND session='regular'",
            (_FUTURES_SYMBOL,),
        ).fetchall()
        have_d = {str(r[0]) for r in have}
        for ym in months:
            already = sum(1 for d in have_d if d.startswith(ym))
            if already >= 18:
                skipped += 1
                continue
            start, end = _tx_month_bounds(ym)
            chunk = _download_taifex_history_chunk(start, end, symbol=_FUTURES_SYMBOL)
            fetched += 1
            if not os.environ.get("PYTEST_CURRENT_TEST"):
                time.sleep(0.35)
            for d, sess in (chunk or {}).items():
                for key, one in (sess or {}).items():
                    if not one or not one.get("close"):
                        continue
                    sess_name = str(one.get("session") or key or "regular")
                    if sess_name not in ("regular", "night"):
                        sess_name = "regular"
                    conn.execute(
                        """
                        INSERT INTO futures_daily(
                            date, symbol, session, contract_month, open, high, low, close,
                            settlement, volume, open_interest, pct_change, source, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(date, symbol, session) DO UPDATE SET
                            contract_month=excluded.contract_month,
                            open=excluded.open, high=excluded.high, low=excluded.low,
                            close=excluded.close, settlement=excluded.settlement,
                            volume=excluded.volume, open_interest=excluded.open_interest,
                            pct_change=excluded.pct_change, source=excluded.source,
                            updated_at=excluded.updated_at
                        """,
                        (
                            one.get("date") or d,
                            _FUTURES_SYMBOL,
                            sess_name,
                            one.get("contract_month") or "",
                            float(one.get("open") or one["close"]),
                            float(one.get("high") or one["close"]),
                            float(one.get("low") or one["close"]),
                            float(one["close"]),
                            float(one.get("settlement") or one["close"]),
                            int(one.get("volume") or 0),
                            int(one.get("open_interest") or 0),
                            float(one.get("pct_change") or 0),
                            one.get("source") or "taifex",
                            now,
                        ),
                    )
                    written += 1
                    have_d.add(_norm_ymd(one.get("date") or d))
            conn.commit()
    except Exception:
        logger.exception("台指期月檔回補失敗")
        return {**empty, "rows": written, "fetched": fetched}
    finally:
        conn.close()
    logger.info(
        "台指期月檔回補 rows=%s fetched=%s skipped=%s", written, fetched, skipped
    )
    return {"ok": True, "rows": written, "fetched": fetched, "skipped": skipped}


def sync_futures_daily(
    db_path: str,
    dates: Optional[List[str]] = None,
    *,
    backfill_days: int = 0,
) -> Dict[str, Any]:
    """盤後寫入 TAIFEX 台指／電子近月日 K；抓取失敗不覆蓋舊列。

    除 fuse_end 現金日外，一併抓 futures_night_date_cap 標籤日：
    16:30 前 fuse_end 仍是昨收，但今晨已結束的夜盤（官方 date＝今日）必須入庫，
    否則早報／大盤會停在更舊夜盤。
    """
    ensure_futures_daily_table(db_path)
    if not dates:
        from trading_calendar import fuse_end_trading_date

        dates = [fuse_end_trading_date()]
    want = {_norm_ymd(d) for d in dates if _norm_ymd(d)}
    try:
        from trading_calendar import futures_night_date_cap

        night_cap = _norm_ymd(futures_night_date_cap())
        if len(night_cap) == 8:
            want.add(night_cap)
    except Exception:
        pass
    if backfill_days <= 0:
        conn = sqlite3.connect(db_path)
        try:
            counts = {
                sym: int(
                    (
                        conn.execute(
                            "SELECT COUNT(*) FROM futures_daily WHERE symbol=?",
                            (sym,),
                        ).fetchone()
                        or [0]
                    )[0]
                    or 0
                )
                for sym in _FUTURES_SYMBOLS
            }
        finally:
            conn.close()
        if any(n < 10 for n in counts.values()):
            backfill_days = 35
    if backfill_days > 0:
        end_d = max(want) if want else _norm_ymd(dates[0])
        try:
            end_dt = datetime.strptime(end_d, "%Y%m%d")
        except ValueError:
            end_dt = datetime.now()
        start_dt = end_dt - timedelta(days=backfill_days)
        cur = start_dt
        while cur <= end_dt:
            want.add(cur.strftime("%Y%m%d"))
            cur += timedelta(days=1)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    written = 0
    latest = ""
    conn = sqlite3.connect(db_path)
    try:
        for d in sorted(want):
            if len(d) != 8:
                continue
            for symbol in _FUTURES_SYMBOLS:
                sessions = _fetch_taifex_tx_sessions(d, symbol=symbol)
                if symbol == _FUTURES_SYMBOL and not sessions.get("regular"):
                    one = _fetch_taifex_tx_day(d)
                    if one:
                        sessions["regular"] = one
                for sess_key, row in sessions.items():
                    if not row or not row.get("close"):
                        continue
                    sess = str(row.get("session") or sess_key or "regular")
                    if sess not in ("regular", "night"):
                        sess = "regular"
                    conn.execute(
                        """
                        INSERT INTO futures_daily(
                            date, symbol, session, contract_month, open, high, low, close,
                            settlement, volume, open_interest, pct_change, source, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(date, symbol, session) DO UPDATE SET
                            contract_month=excluded.contract_month,
                            open=excluded.open, high=excluded.high, low=excluded.low,
                            close=excluded.close, settlement=excluded.settlement,
                            volume=excluded.volume, open_interest=excluded.open_interest,
                            pct_change=excluded.pct_change, source=excluded.source,
                            updated_at=excluded.updated_at
                        """,
                        (
                            row["date"],
                            symbol,
                            sess,
                            row.get("contract_month") or "",
                            float(row.get("open") or row["close"]),
                            float(row.get("high") or row["close"]),
                            float(row.get("low") or row["close"]),
                            float(row["close"]),
                            float(row.get("settlement") or row["close"]),
                            int(row.get("volume") or 0),
                            int(row.get("open_interest") or 0),
                            float(row.get("pct_change") or 0),
                            row.get("source") or "taifex",
                            now,
                        ),
                    )
                    written += 1
                    latest = row["date"]
        conn.commit()
    finally:
        conn.close()
    hist = backfill_tx_monthly_gap(db_path)
    return {
        "ok": written > 0 or bool(hist.get("ok")),
        "rows": written,
        "latest": latest,
        "history": hist,
    }


def compute_basis_pct(spot_close: float, futures_close: float) -> Optional[float]:
    if spot_close <= 0 or futures_close <= 0:
        return None
    return round((futures_close - spot_close) / spot_close * 100.0, 2)


def compute_futures_lead_stats(db_path: str, as_of: str, lookback: int = 20) -> Dict[str, Any]:
    """近 N 日：期貨／現貨誰先走弱（跌日裡期貨跌幅較大視為期貨領跌）。"""
    d = _norm_ymd(as_of)
    conn = sqlite3.connect(db_path)
    try:
        idx_rows = conn.execute(
            """
            SELECT date, close, pct_change FROM index_daily
            WHERE symbol=? AND date <= ? ORDER BY date DESC LIMIT ?
            """,
            (_INDEX_SYMBOL, d, lookback + 1),
        ).fetchall()
        fut_rows = conn.execute(
            """
            SELECT date, close, pct_change FROM futures_daily
            WHERE symbol=? AND session='regular' AND date <= ?
            ORDER BY date DESC LIMIT ?
            """,
            (_FUTURES_SYMBOL, d, lookback + 1),
        ).fetchall()
    finally:
        conn.close()
    idx = {str(r[0]): (float(r[1]), float(r[2] or 0)) for r in idx_rows}
    fut = {str(r[0]): (float(r[1]), float(r[2] or 0)) for r in fut_rows}
    common = sorted(set(idx) & set(fut), reverse=True)[:lookback]
    fut_lead = spot_lead = sync_days = 0
    for day in common:
        _, ip = idx[day]
        _, fp = fut[day]
        if ip < 0 and fp < 0:
            if fp < ip - 0.05:
                fut_lead += 1
            elif ip < fp - 0.05:
                spot_lead += 1
            else:
                sync_days += 1
    label = "同步"
    if fut_lead >= spot_lead + 2:
        label = "期貨領跌"
    elif spot_lead >= fut_lead + 2:
        label = "現貨領跌"
    return {
        "futures_lead_down": fut_lead,
        "spot_lead_down": spot_lead,
        "sync_down": sync_days,
        "label": label,
        "sample_n": len(common),
    }


def _format_futures_line(snap: Dict[str, Any]) -> Optional[str]:
    fut = snap.get("futures")
    if not fut:
        return None
    basis = snap.get("basis_pct")
    lead = snap.get("futures_lead") or {}
    fut_close = float(fut["close"])
    parts = [f"{_brief_lab('台指期', kind='tx')} {_page_b(f'{fut_close:,.0f}')}"]
    if basis is not None:
        mag = abs(float(basis))
        side = "比現貨貴" if float(basis) >= 0 else "比現貨便宜"
        parts.append(f"{_brief_lab(side, kind='tx')} {_page_b(f'{mag:.2f}%')}")
    oi = int(fut.get("open_interest") or 0)
    if oi > 0:
        parts.append(f"{_brief_lab('未平倉', kind='tx')} {_page_b(f'{oi:,}口')}")
    line = "　".join(parts)
    f_date = str(snap.get("futures_as_of") or fut.get("date") or "")
    ref = str(snap.get("as_of") or "")
    if f_date and f_date != ref:
        line += f"（{f_date}）"
    if lead.get("sample_n", 0) >= 5:
        line += (
            f"\n{_brief_lab('近20個下跌日', kind='tx')}　"
            f"{_brief_lab(str(lead.get('label') or '同步'), kind='tx')}"
            f"（期貨{lead.get('futures_lead_down', 0)}／現貨{lead.get('spot_lead_down', 0)}）"
        )
    return line


def _format_futures_page_rows(snap: Dict[str, Any]) -> List[str]:
    """台指期日盤一欄一行。"""
    fut = snap.get("futures")
    if not fut:
        return []
    rows = [_page_kv("收盤", _page_b(f"{fut['close']:,.0f}"))]
    basis = snap.get("basis_pct")
    if basis is not None:
        mag = abs(float(basis))
        side = "貴" if float(basis) >= 0 else "便宜"
        rows.append(_page_kv("比現貨", f"{side} {_page_b(f'{mag:.2f}%')}"))
    oi = int(fut.get("open_interest") or 0)
    if oi > 0:
        rows.append(_page_kv("未平倉", _page_b(f"{oi:,}口")))
    f_date = str(snap.get("futures_as_of") or fut.get("date") or "")
    ref = str(snap.get("as_of") or "")
    if f_date and f_date != ref:
        rows.append(_page_kv("日期", f_date))
    lead = snap.get("futures_lead") or {}
    if lead.get("sample_n", 0) >= 5:
        rows.append(_page_kv("近20跌", str(lead.get("label") or "同步")))
        rows.append(
            _page_kv(
                "領跌",
                f"期貨{lead.get('futures_lead_down', 0)}　現貨{lead.get('spot_lead_down', 0)}",
            )
        )
    return rows


def _format_futures_night_line(
    night: Dict[str, Any],
    day: Optional[Dict[str, Any]] = None,
    *,
    spot_close: float = 0.0,
    label: str = "台指期夜盤",
) -> Optional[str]:
    if not night or not night.get("close"):
        return None
    close = float(night["close"])
    kind = "txn" if "夜" in str(label or "") else "tx"
    parts = [f"{_brief_lab(label, kind=kind)} {_page_b(f'{close:,.0f}')}"]
    day_close = float((day or {}).get("close") or 0)
    if day_close > 0:
        diff = (close - day_close) / day_close * 100.0
        mag = abs(diff)
        side = "比日盤收貴" if diff >= 0 else "比日盤收便宜"
        parts.append(f"{_brief_lab(side, kind=kind)} {_page_b(f'{mag:.2f}%')}")
    if spot_close > 0:
        diff = (close - spot_close) / spot_close * 100.0
        mag = abs(diff)
        side = "比現貨貴" if diff >= 0 else "比現貨便宜"
        parts.append(f"{_brief_lab(side, kind=kind)} {_page_b(f'{mag:.2f}%')}")
    op, hi, lo = float(night.get("open") or 0), float(night.get("high") or 0), float(night.get("low") or 0)
    if op > 0 and hi > 0 and lo > 0:
        parts.append(
            f"{_brief_lab('開', kind=kind)} {_page_b(f'{op:,.0f}')}　"
            f"{_brief_lab('高', kind=kind)} {_page_b(f'{hi:,.0f}')}　"
            f"{_brief_lab('低', kind=kind)} {_page_b(f'{lo:,.0f}')}"
        )
    vol = int(night.get("volume") or 0)
    if vol > 0:
        parts.append(f"{_brief_lab('成交', kind=kind)} {_page_b(f'{vol:,}口')}")
    oi = int(night.get("open_interest") or 0)
    if oi > 0:
        parts.append(f"{_brief_lab('未平倉', kind=kind)} {_page_b(f'{oi:,}口')}")
    line = "　".join(parts)
    n_date = str(night.get("date") or "")
    d_date = str((day or {}).get("date") or "")
    if n_date and n_date != d_date:
        line += f"（{n_date}）"
    return line


def _norm_us_ymd(val: Optional[str]) -> str:
    return str(val or "").replace("-", "").strip()[:8]


def _us_cache_fresh_enough(us_as_of: str, tw_as_of: str, db_path: Optional[str] = None) -> bool:
    """快取 as_of 與台股頁基準日相差超過 1 個美股交易日＝過舊，不准當現況。"""
    ua = _norm_us_ymd(us_as_of)
    ta = _norm_us_ymd(tw_as_of)
    if len(ua) != 8 or len(ta) != 8:
        return False
    if ua == ta:
        return True
    if ua > ta:
        return False
    try:
        from us_holidays import lookup_us_session

        cur = datetime.strptime(ua, "%Y%m%d")
        end = datetime.strptime(ta, "%Y%m%d")
    except ValueError:
        return False
    sessions = 0
    while cur < end:
        cur += timedelta(days=1)
        kind = (lookup_us_session(cur.strftime("%Y%m%d"), db_path) or {}).get("kind")
        if kind in ("open", "early_close"):
            sessions += 1
            if sessions > 1:
                return False
    return True


def _us_has_nums(us: Optional[Dict[str, Any]]) -> bool:
    return bool(us) and (us.get("ok") or us.get("vix") is not None)


def _us_stop_label(us: Dict[str, Any]) -> str:
    """美股快取停在哪一天（US session／as_of），給話筒「資料停在」。"""
    stop = _norm_us_ymd(us.get("as_of") if us else "")
    if len(stop) == 8:
        return f"{stop[:4]}/{stop[4:6]}/{stop[6:]}"
    try:
        from us_overnight import _session_label

        sess = _session_label(us)
        return sess if sess and sess != "—" else ""
    except Exception:
        return ""


def _us_snap_fresh_for_tw(
    us: Optional[Dict[str, Any]], tw_as_of: str, db_path: Optional[str] = None
) -> bool:
    """大盤頁與海選共用：過舊美股不准當現況。

    呼叫方明確傳入、且沒帶 as_of 的快照（單測／剛抓尚未寫庫）視為對齊台股基準日。
    庫內 fallback 舊列一定走交易日新鮮度。
    """
    if not _us_has_nums(us):
        return False
    us_as_of = _norm_us_ymd((us or {}).get("as_of"))
    if not us_as_of:
        return not bool((us or {}).get("_fallback"))
    return _us_cache_fresh_enough(us_as_of, tw_as_of, db_path)


def _resolve_us_for_display(
    db_path: str, tw_as_of: str, us_snap: Optional[Dict[str, Any]] = None
) -> tuple:
    """回傳 (us, fresh)。海選／大盤同一套官方 us_overnight。"""
    if isinstance(us_snap, dict) and us_snap:
        us = dict(us_snap)
        if not _norm_us_ymd(us.get("as_of")) and not us.get("_fallback"):
            # 剛 refresh／單測沒寫 as_of：對齊台股基準日，免被誤判過舊。
            us["as_of"] = _norm_us_ymd(tw_as_of)
    else:
        us = _latest_us_overnight(db_path, tw_as_of)
    return us, _us_snap_fresh_for_tw(us, tw_as_of, db_path)


def _latest_us_overnight(db_path: str, as_of: str) -> Dict[str, Any]:
    try:
        from us_overnight import load_us_overnight

        us = load_us_overnight(db_path, as_of)
        if us.get("ok") or us.get("vix") is not None:
            return us
    except Exception:
        us = {}
    try:
        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT as_of FROM us_overnight ORDER BY as_of DESC LIMIT 1"
        ).fetchone()
        conn.close()
        if row:
            from us_overnight import load_us_overnight

            fb = load_us_overnight(db_path, str(row[0]))
            if fb:
                fb = dict(fb)
                fb["_fallback"] = True
                fb["_requested_as_of"] = _norm_us_ymd(as_of)
            return fb
    except Exception:
        logger.debug("美股隔夜快取讀不到", exc_info=True)
    return us or {}


def _page_b(text: str) -> str:
    from tg_layout import html_face

    return html_face(text)


def _brief_lab(label: str, *, kind: str = "twii") -> str:
    """加權研究左邊名稱＝藍字超連結。已登錄走 NAMED_URLS，其餘對官方頁。"""
    from stock_links import (
        MI_INDEX_URL,
        NAMED_URLS,
        T86_URL,
        TWII_QUOTE_URL,
        TX_DAY_URL,
        TX_NIGHT_URL,
        html_named,
    )
    from tg_layout import html_href

    lab = str(label or "").strip()
    if not lab:
        return ""
    if lab in NAMED_URLS:
        return html_named(lab)
    url = {
        "twii": TWII_QUOTE_URL,
        "tx": TX_DAY_URL,
        "txn": TX_NIGHT_URL,
        "t86": T86_URL,
        "mi": MI_INDEX_URL,
    }.get(kind) or TWII_QUOTE_URL
    return html_href(url, lab)


def _market_bucket_face(bucket: str) -> str:
    """海選桶內部鍵改畫面中文，再掛藍連結。不准把 day_trade 原文丟上話筒。"""
    from screen_buckets import bucket_title

    raw = str(bucket or "").strip()
    zh = bucket_title(raw)
    return _brief_lab(zh, kind="twii")


def _page_kv(label: str, value_html: str) -> str:
    """大盤小區一欄一行：標籤對齊，值從同一直欄開始。連結標籤依可見字寬補齊。"""
    from tg_layout import pad_label, pad_label_html

    lab = str(label or "")
    left = pad_label_html(lab, 8) if "<" in lab else pad_label(lab, 8)
    return f"{left}　{value_html}"


def _outlook_kv(label: str, value_html: str, *, width: int = 8) -> str:
    """海選大盤狀況一欄一行：與大盤頁同一套標籤對齊（連結標籤依可見字寬）。"""
    from tg_layout import pad_label, pad_label_html

    lab = str(label or "")
    left = pad_label_html(lab, width) if "<" in lab else pad_label(lab, width)
    return f"{left}　{value_html}"


def _page_pct(val: Optional[float]) -> str:
    if val is None:
        return "—"
    return _page_b(f"{float(val):+.2f}%")


def _us_face_short(us: Dict[str, Any]) -> str:
    """台股大盤頁不要寫「大盤中性」——那是美股判斷。"""
    from us_overnight import regime_face_label

    face = regime_face_label(us)
    return {
        "大盤中性": "中性",
        "大盤偏多": "偏多",
        "大盤偏空": "偏空",
        "大盤逆風": "逆風",
        "指數還中性，電子鏈逆風": "中性、費半弱",
        "美股收盤沒接到": "沒接到",
    }.get(face, face)


_US_NAME_SHORT = {
    "那斯達克期貨": "那指期",
    "標普期貨": "標指期",
    "道瓊期貨": "道指期",
    "台積美股收盤": "台積",
    "台積美股盤後": "台積後",
    "輝達收盤": "輝達",
    "輝達盤後": "輝達後",
    "費半盤後": "費半後",
    "台積美股": "台積",
}
_US_PHASE_SHORT = {
    "regular": "現金盤中",
    "post": "已收＋盤後",
    "overnight": "已收＋隔夜",
}


def _us_cash_close_lines(snap: Dict[str, Any], *, style: str) -> List[str]:
    """美股收盤四大指數顯示唯一入口（海選 outlook／大盤 page 共用）。

    數字只來自 `us_overnight.cash_index_moves`；不准另算、不准混期貨。
    style=page → 大盤 `_page_kv`；style=outlook → 海選一行。
    """
    from stock_links import html_named
    from us_overnight import cash_index_moves

    lines: List[str] = []
    for name, move in cash_index_moves(snap):
        if style == "page":
            lines.append(_page_kv(html_named(name), _page_b(move)))
        else:
            lines.append(_outlook_kv(html_named(name), _outlook_b(move)))
    return lines


def _us_quote_rows(snap: Dict[str, Any], items) -> List[str]:
    """美股期貨／ADR 一欄一行：％＋點數（有官方 chg 才併陳；缺點數不硬填）。

    收盤四大指數請用 `_us_cash_close_lines`，不准走這條以免跟海選分叉。
    """
    from stock_links import html_named
    from us_overnight import _CASH_ITEMS, _STOCK_UNITS, format_phone_usd_move, format_quote_move

    cash_keys = {t[0] for t in _CASH_ITEMS}
    rows: List[str] = []
    for pct_k, chg_k, name in items:
        if pct_k in cash_keys:
            # 防呆：收盤指數誤傳進來時改走唯一出口，避免兩套格式。
            continue
        if snap.get(pct_k) is None:
            continue
        label = _US_NAME_SHORT.get(name, name)
        if _STOCK_UNITS.get(pct_k) == "美元":
            move = format_phone_usd_move(snap, pct_k, chg_k)
        else:
            move = format_quote_move(snap, pct_k, chg_k)
        if not move or move == "—":
            continue
        if _STOCK_UNITS.get(pct_k) == "美元":
            # 標籤不補到 8 格，價格和「元」才留在同一行。
            rows.append(f"{html_named(label)} {_page_b(move)}")
        else:
            rows.append(_page_kv(html_named(label), _page_b(move)))
    return rows


def _format_overnight_watch_lines(
    db_path: str,
    as_of: str,
    snap: Dict[str, Any],
    now: Optional[datetime] = None,
    us_snap: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """美股一欄一行。台指期夜盤歸台指期區，不塞在美股底下。盤中期貨不看。

    時段與交易日必須一致：快取過舊時只標「尚未接到／資料停在」，
    不准並列現況時段＋舊％。按鍵刷新失敗（``_press_miss``）同樣不准把舊％當現況。
    """
    from tg_layout import html_escape

    us, fresh = _resolve_us_for_display(db_path, as_of, us_snap)
    bits: List[str] = []
    holiday_lines: List[str] = []
    try:
        from us_holidays import closed_us_session, holiday_banner_lines

        holiday_lines = holiday_banner_lines(closed_us_session(now, db_path))
    except Exception:
        logger.debug("美股休市年曆讀不到", exc_info=True)
    if holiday_lines:
        bits.extend(html_escape(x) for x in holiday_lines)

    if (us or {}).get("_press_miss"):
        bits.append(html_escape("美股收盤尚未接到"))
        stop_s = _us_stop_label(us)
        if stop_s and stop_s != "—":
            bits.append(_page_kv("資料停在", html_escape(stop_s)))
        from stock_links import html_named

        return ["", _TG_SECTION, html_named("美股"), *bits]

    us_as_of = _norm_us_ymd(us.get("as_of") if us else "")
    tw_as_of = _norm_us_ymd(as_of)
    has_nums = _us_has_nums(us)

    if has_nums and not fresh:
        stop_s = _us_stop_label(us)
        bits.append(html_escape("美股收盤尚未接到"))
        if stop_s and stop_s != "—":
            bits.append(_page_kv("資料停在", html_escape(stop_s)))
        from stock_links import html_named

        return ["", _TG_SECTION, html_named("美股"), *bits]

    live_phase = ""
    try:
        from us_overnight import us_tape_phase

        live_phase = us_tape_phase(now)
    except Exception:
        live_phase = ""
    skip_post = live_phase == "regular"
    if fresh:
        from us_overnight import (
            _ADR_CASH_ITEMS,
            _ADR_ITEMS,
            _FUTURES_ITEMS,
            _session_label,
        )

        cached_phase = str(us.get("us_phase") or "")
        # 僅在 as_of 對齊當日才用牆鐘時段；否則吃快取，避免「現在＋舊日」混讀。
        if us_as_of == tw_as_of and live_phase:
            phase_key = live_phase
        else:
            phase_key = cached_phase or live_phase
        phase_s = _US_PHASE_SHORT.get(phase_key, "")
        if phase_s:
            bits.append(_page_kv("時段", phase_s))
        sess = _session_label(us)
        if sess and sess != "—":
            bits.append(_page_kv("美股交易日", sess))
        bits.append(_page_kv("判斷", _page_b(_us_face_short(us))))
        cash = _us_cash_close_lines(us, style="page")
        if cash:
            bits.extend(cash)
        if us.get("vix") is not None:
            from us_overnight import _vix_mood

            mood = _vix_mood(us.get("vix"), us.get("vix_pct"))
            vix_s = f"{float(us['vix']):.2f}"
            bits.append(
                _page_kv("恐慌指數", f"{_page_b(vix_s)}" + (f"　{mood}" if mood else ""))
            )
            bits.extend(_cnn_fear_lines(us))
        if not skip_post:
            fut = _us_quote_rows(us, _FUTURES_ITEMS)
            bits.extend(fut)
            adr_items = (
                *_ADR_CASH_ITEMS,
                ("soxx_post_pct", "soxx_post_chg", "費半盤後"),
            )
            bits.extend(_us_quote_rows(us, adr_items))
        else:
            bits.extend(_us_quote_rows(us, _ADR_ITEMS))
    elif not bits:
        bits.append(html_escape("美股收盤尚未接到"))
    if not bits:
        return []
    from stock_links import html_named

    return ["", _TG_SECTION, html_named("美股"), *bits]


def _fmt_night_page_rows(
    night: Dict[str, Any],
    day: Optional[Dict[str, Any]] = None,
    *,
    spot_close: float = 0.0,
    heading: str,
) -> List[str]:
    """夜盤一欄一行，不把開高低跟比價塞同一句。"""
    if not night or not night.get("close"):
        return []
    from stock_links import html_tx_anchor

    close = float(night["close"])
    nightish = "夜盤" in str(heading or "")
    rows = [html_tx_anchor(heading, night=nightish), _page_kv("收盤", _page_b(f"{close:,.0f}"))]
    day_close = float((day or {}).get("close") or 0)
    if day_close > 0:
        diff = (close - day_close) / day_close * 100.0
        side = "貴" if diff >= 0 else "便宜"
        rows.append(_page_kv("比日盤", f"{side} {_page_b(f'{abs(diff):.2f}%')}"))
    if spot_close > 0:
        diff = (close - spot_close) / spot_close * 100.0
        side = "貴" if diff >= 0 else "便宜"
        rows.append(_page_kv("比現貨", f"{side} {_page_b(f'{abs(diff):.2f}%')}"))
    op, hi, lo = float(night.get("open") or 0), float(night.get("high") or 0), float(night.get("low") or 0)
    if op > 0:
        rows.append(_page_kv("開盤", _page_b(f"{op:,.0f}")))
    if hi > 0:
        rows.append(_page_kv("最高", _page_b(f"{hi:,.0f}")))
    if lo > 0:
        rows.append(_page_kv("最低", _page_b(f"{lo:,.0f}")))
    vol = int(night.get("volume") or 0)
    if vol > 0:
        rows.append(_page_kv("成交", _page_b(f"{vol:,}口")))
    n_date = str(night.get("date") or "")
    d_date = str((day or {}).get("date") or "")
    if n_date and d_date and n_date != d_date:
        rows.append(_page_kv("日期", n_date))
    return rows


def _merge_index_closes(df: pd.DataFrame) -> Tuple[pd.DataFrame, List[str]]:
    """近 N 日優先官方收盤；與 Yahoo 差異 >0.1% 時告警。"""
    if df.empty:
        return df, []
    yahoo_by_date = {str(r["date"]): r for _, r in df.iterrows()}
    recent_dates = sorted(yahoo_by_date)[-_OFFICIAL_LOOKBACK_DAYS:]
    official_by_date: Dict[str, Dict[str, Any]] = {}
    alerts: List[str] = []
    for d in recent_dates:
        off = _fetch_twse_index_close(d)
        if not off:
            continue
        official_by_date[d] = off
        y_close = float(yahoo_by_date[d]["close"])
        o_close = float(off["close"])
        if o_close > 0:
            diff_pct = abs(y_close - o_close) / o_close * 100.0
            if diff_pct > _INDEX_CLOSE_DIFF_ALERT_PCT:
                msg = (
                    f"TWII {d}: Yahoo {y_close:.2f} vs TWSE {o_close:.2f} "
                    f"({diff_pct:.3f}%)"
                )
                alerts.append(msg)
                logger.warning("index_daily close mismatch: %s", msg)
    rows: List[Dict[str, Any]] = []
    for d in sorted(yahoo_by_date):
        base = yahoo_by_date[d]
        off = official_by_date.get(d)
        if off:
            rows.append(
                {
                    "date": d,
                    "open": float(base["open"] if "open" in base and pd.notna(base["open"]) else base["close"]),
                    "high": float(base["high"] if "high" in base and pd.notna(base["high"]) else max(float(off["close"]), float(base["close"]))),
                    "low": float(base["low"] if "low" in base and pd.notna(base["low"]) else min(float(off["close"]), float(base["close"]))),
                    "close": float(off["close"]),
                    # 官方收日不准留 Yahoo 量（與主卡全日量不同源）；0 → FMTQIK 覆寫
                    "volume": 0.0,
                    "pct_change": float(off.get("pct_change", base["pct_change"])),
                    "source": "twse",
                }
            )
        else:
            rows.append(
                {
                    "date": d,
                    "open": float(base["open"] if "open" in base and pd.notna(base.get("open")) else base["close"]),
                    "high": float(base["high"] if "high" in base and pd.notna(base.get("high")) else base["close"]),
                    "low": float(base["low"] if "low" in base and pd.notna(base.get("low")) else base["close"]),
                    "close": float(base["close"]),
                    "volume": float(base["volume"]),
                    "pct_change": float(base["pct_change"]),
                    "source": "yahoo",
                }
            )
    return pd.DataFrame(rows), alerts


def is_tw_index_off_session(symbol: str, ymd: str) -> bool:
    """台股指數不可能有交易的日子：週日一律、2020 起的週六。匯率與海外指數不適用。"""
    if str(symbol or "").upper() not in TW_EQUITY_INDEX_SYMBOLS:
        return False
    day = str(ymd or "").replace("-", "")[:8]
    try:
        weekday = datetime.strptime(day, "%Y%m%d").weekday()
    except ValueError:
        return False
    return weekday == 6 or (weekday == 5 and day >= _TW_NO_SATURDAY_SINCE)


def _fetch_index_daily(range_: str = "2y") -> pd.DataFrame:
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{_INDEX_YAHOO}"
        f"?interval=1d&range={range_}"
    )
    resp = _SESSION.get(url, timeout=20)
    resp.raise_for_status()
    result = (resp.json().get("chart") or {}).get("result") or []
    if not result:
        return pd.DataFrame()
    block = result[0]
    stamps = block.get("timestamp") or []
    q = ((block.get("indicators") or {}).get("quote") or [{}])[0]
    rows = []
    prev = None
    opens = q.get("open") or []
    highs = q.get("high") or []
    lows = q.get("low") or []
    closes = q.get("close") or []
    vols = q.get("volume") or []
    for i, ts in enumerate(stamps):
        cl = closes[i] if i < len(closes) else None
        if cl is None:
            continue
        day = pd.Timestamp(ts, unit="s", tz="UTC").tz_convert("Asia/Taipei").strftime("%Y%m%d")
        if is_tw_index_off_session(_INDEX_SYMBOL, day):
            continue
        c = float(cl)
        pct = 0.0
        if prev and prev > 0:
            pct = (c - prev) / prev * 100.0
        op = opens[i] if i < len(opens) else None
        hi = highs[i] if i < len(highs) else None
        lo = lows[i] if i < len(lows) else None
        vol = vols[i] if i < len(vols) else 0
        rows.append(
            {
                "date": day,
                "open": float(op if op is not None else c),
                "high": float(hi if hi is not None else c),
                "low": float(lo if lo is not None else c),
                "close": c,
                "volume": float(vol or 0),
                "pct_change": round(pct, 2),
            }
        )
        prev = c
    return pd.DataFrame(rows)


def _backfill_zero_index_volumes(db_path: str, *, force_recent: bool = False) -> int:
    """近窗用 FMTQIK 官方全日量（張）寫進 index_daily。

    force_recent=True（盤後 sync）：近窗有 FMTQIK 就覆寫，Yahoo 非零量不准蓋官方。
    預設只補 volume≤0。沒真數不寫假量。
    """
    ensure_index_daily_table(db_path)
    conn = sqlite3.connect(db_path)
    try:
        if force_recent:
            recent = conn.execute(
                """
                SELECT date FROM index_daily
                WHERE symbol=?
                ORDER BY date DESC LIMIT ?
                """,
                (_INDEX_SYMBOL, _OFFICIAL_LOOKBACK_DAYS),
            ).fetchall()
        else:
            recent = conn.execute(
                """
                SELECT date FROM index_daily
                WHERE symbol=? AND (volume IS NULL OR volume <= 0)
                ORDER BY date DESC LIMIT ?
                """,
                (_INDEX_SYMBOL, _OFFICIAL_LOOKBACK_DAYS),
            ).fetchall()
    finally:
        conn.close()
    if not recent:
        return 0
    need = {str(r[0]) for r in recent}
    try:
        from official_snapshots import (
            TWSE_FMTQIK,
            fetch_fmtqik_rwd,
            fetch_json,
            merge_fmtqik_prefer_openapi,
            overlay_fmtqik,
            parse_fmtqik,
        )

        openapi = parse_fmtqik(fetch_json(TWSE_FMTQIK) or [])
        rwd: list = []
        try:
            sample = sorted(need)[-1]
            if sample:
                rwd = fetch_fmtqik_rwd(sample)
        except Exception:
            rwd = []
        merged = merge_fmtqik_prefer_openapi(openapi, rwd)
        rows = [r for r in merged if str(r.get("date") or "") in need]
        if not rows:
            return 0
        return int(overlay_fmtqik(db_path, rows) or 0)
    except Exception as exc:
        logger.warning("FMTQIK 補加權量失敗: %s", exc)
        return 0


def sync_index_daily(db_path: str, range_: str = "5y") -> Dict[str, Any]:
    """盤後融合：官方 MI_INDEX 優先、Yahoo 補洞 → index_daily UPSERT。"""
    ensure_index_daily_table(db_path)
    yahoo_df = _fetch_index_daily(range_)
    if yahoo_df.empty:
        return {"ok": False, "rows": 0}
    df, alerts = _merge_index_closes(yahoo_df)
    if not df.empty:
        off = df["date"].map(lambda d: is_tw_index_off_session(_INDEX_SYMBOL, str(d)))
        df = df[~off].reset_index(drop=True)
    if df.empty:
        return {"ok": False, "rows": 0, "alerts": alerts}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = sqlite3.connect(db_path)
    n = 0
    try:
        for _, row in df.iterrows():
            closes = df.loc[: row.name, "close"].astype(float)
            ma20, ma60 = _index_ma_pair([float(x) for x in closes.tolist()])
            # 暫寫價面盤勢（缺廣度不加分）；fuse 後 refresh_index_daily_regime 覆寫完整軌
            snap = _regime_from_closes(closes)
            conn.execute(
                """
                INSERT INTO index_daily(
                    date, symbol, open, high, low, close, volume, pct_change, ma20, ma60, regime, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date, symbol) DO UPDATE SET
                    open=COALESCE(NULLIF(excluded.open, 0), index_daily.open),
                    high=COALESCE(NULLIF(excluded.high, 0), index_daily.high),
                    low=COALESCE(NULLIF(excluded.low, 0), index_daily.low),
                    close=excluded.close,
                    volume=CASE
                        WHEN index_daily.volume > 0 THEN index_daily.volume
                        WHEN excluded.volume > 0 THEN excluded.volume
                        ELSE index_daily.volume
                    END,
                    pct_change=excluded.pct_change,
                    ma20=excluded.ma20, ma60=excluded.ma60, regime=excluded.regime, updated_at=excluded.updated_at
                """,
                (
                    str(row["date"]),
                    _INDEX_SYMBOL,
                    float(row["open"] if pd.notna(row.get("open")) else row["close"]),
                    float(row["high"] if pd.notna(row.get("high")) else row["close"]),
                    float(row["low"] if pd.notna(row.get("low")) else row["close"]),
                    float(row["close"]),
                    float(row["volume"]),
                    float(row["pct_change"]),
                    ma20,
                    ma60,
                    snap.get("regime", "neutral"),
                    now,
                ),
            )
            n += 1
        conn.commit()
    finally:
        conn.close()
    latest = str(df["date"].iloc[-1])
    out: Dict[str, Any] = {"ok": True, "rows": n, "latest": latest}
    if alerts:
        out["alerts"] = alerts
    last_src = str(df["source"].iloc[-1]) if "source" in df.columns else "yahoo"
    out["latest_source"] = last_src
    filled = _backfill_zero_index_volumes(db_path, force_recent=True)
    if filled:
        out["fmtqik_volume_fill"] = filled
    # Yahoo／OpenAPI 常晚幾日：僅當庫內最新日已貼近 fuse_end 才打 rwd 補缺日。
    # 歷史測試匣（差很遠）不准抓當月 rwd 多寫列、也不改 latest_source。
    try:
        from datetime import datetime as _dt

        from official_snapshots import ensure_index_fmtqik_through
        from trading_calendar import fuse_end_trading_date

        fuse_cap = str(fuse_end_trading_date() or "").replace("-", "")[:8]
        if (
            len(fuse_cap) == 8
            and len(latest) == 8
            and latest < fuse_cap
            and (_dt.strptime(fuse_cap, "%Y%m%d") - _dt.strptime(latest, "%Y%m%d")).days <= 14
        ):
            ensured = ensure_index_fmtqik_through(db_path, fuse_cap)
            out["fmtqik_ensure"] = ensured
            if ensured.get("ok") and int(ensured.get("wrote") or 0) > 0:
                out["latest"] = str(ensured.get("cap") or fuse_cap)
                out["latest_source"] = "twse_fmtqik_rwd"
    except Exception as exc:
        logger.warning("加權 fuse_end rwd 補齊略過：%s", exc)
    try:
        cap = str(out.get("latest") or latest)
        out["ma_updated"] = recompute_index_moving_averages(
            db_path, _INDEX_SYMBOL, [cap] if cap else None
        )
        out["sidecar_ma"] = fill_index_ma20(db_path)
    except Exception as exc:
        logger.warning("加權 ma20/ma60 重算略過：%s", exc)
    if os.getenv("PYTEST_CURRENT_TEST") and os.getenv("WAYNE_ALLOW_INDEX_SIDECARS") != "1":
        return out
    try:
        out["otc"] = sync_otc_index_daily(db_path)
    except Exception as exc:
        logger.warning("櫃買指數日更略過：%s", exc)
    try:
        from us_overnight import overlay_us_after_cash_close

        out["us_overlay"] = overlay_us_after_cash_close(db_path, str(out.get("latest") or ""))
    except Exception as exc:
        logger.warning("美股收盤覆蓋略過：%s", exc)
    return out


_INDEX_VOL_TRY_AT: Dict[str, float] = {}


def _maybe_fill_zero_index_volumes(db_path: str) -> int:
    """讀大盤／日K 時節流打一次 FMTQIK，近窗官方全日量覆寫（與主卡同源）。沒真數不寫。"""
    key = os.path.abspath(str(db_path or ""))
    if not key:
        return 0
    now = time.monotonic()
    if key in _INDEX_VOL_TRY_AT and now - float(_INDEX_VOL_TRY_AT[key]) < 600.0:
        return 0
    _INDEX_VOL_TRY_AT[key] = now
    try:
        return int(_backfill_zero_index_volumes(db_path) or 0)
    except Exception as exc:
        logger.warning("讀路徑補加權量失敗: %s", exc)
        return 0


def load_index_daily(db_path: str, as_of: Optional[str] = None, *, db_only: bool = False) -> pd.DataFrame:
    ensure_index_daily_table(db_path)
    conn = sqlite3.connect(db_path)
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(index_daily)")}
        ohlc = ", open, high, low" if {"open", "high", "low"} <= cols else ""
        rows = conn.execute(
            f"""
            SELECT date, close, volume, pct_change, ma20, ma60, regime{ohlc}
            FROM index_daily WHERE symbol=? ORDER BY date
            """,
            (_INDEX_SYMBOL,),
        ).fetchall()
    finally:
        conn.close()
    if rows:
        names = ["date", "close", "volume", "pct_change", "ma20", "ma60", "regime"]
        if ohlc:
            names.extend(["open", "high", "low"])
        df = pd.DataFrame(rows, columns=names)
        try:
            last_vol = float(df["volume"].iloc[-1] or 0) if len(df) else 0.0
        except (TypeError, ValueError, IndexError):
            last_vol = 0.0
        if last_vol <= 0 and _maybe_fill_zero_index_volumes(db_path) > 0:
            return load_index_daily(db_path, as_of=as_of, db_only=db_only)
        if as_of:
            sub = df[df["date"] <= str(as_of)]
            if not sub.empty:
                return sub.reset_index(drop=True)
        return df
    if db_only:
        return pd.DataFrame()
    return _fetch_index_daily("1y")


def _norm_ymd(val: Optional[str]) -> str:
    return str(val or "").replace("-", "").strip()[:8]


def _max_index_daily_date(db_path: str) -> Optional[str]:
    ensure_index_daily_table(db_path)
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT MAX(date) FROM index_daily WHERE symbol=?",
            (_INDEX_SYMBOL,),
        ).fetchone()
    finally:
        conn.close()
    if row and row[0]:
        return _norm_ymd(row[0])
    return None


def resolve_market_as_of(db_path: str, hint: Optional[str] = None) -> str:
    """話筒各區共用官方基準日：完整收盤。不准用 index_daily 搶在日 K 齊之前。"""
    from trading_calendar import resolve_screen_as_of

    hint_d = _norm_ymd(hint)
    complete = ""
    try:
        complete = _norm_ymd(resolve_screen_as_of(db_path))
    except Exception:
        try:
            from import_health import latest_complete_quote_date

            complete = _norm_ymd(latest_complete_quote_date(db_path))
        except Exception:
            complete = ""
    # 只認完整收；無齊庫不准退回 fuse 日曆日冒充 as_of
    if not complete:
        return hint_d if hint_d else ""
    if hint_d:
        return hint_d if hint_d <= complete else complete
    return complete


def _prior_quote_dates(db_path: str, as_of: str, limit: int = 12) -> List[str]:
    d = _norm_ymd(as_of)
    conn = sqlite3.connect(db_path)
    try:
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_quotes'"
        ).fetchone()
        if not has:
            return []
        rows = conn.execute(
            """
            SELECT DISTINCT date AS d
            FROM daily_quotes
            WHERE date <= ?
            ORDER BY d DESC
            LIMIT ?
            """,
            (d, limit),
        ).fetchall()
    finally:
        conn.close()
    return [_norm_ymd(r[0]) for r in rows if r and r[0]]


def _nearest_official_breadth(db_path: str, as_of: str) -> Optional[Dict[str, Any]]:
    ensure_index_breadth_daily_table(db_path)
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            """
            SELECT date FROM index_breadth_daily
            WHERE date <= ? ORDER BY date DESC LIMIT 1
            """,
            (_norm_ymd(as_of),),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return load_index_breadth_daily(db_path, str(row[0]))


def _nearest_sector_flow(db_path: str, as_of: str) -> Optional[Tuple[str, float]]:
    conn = sqlite3.connect(db_path)
    try:
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_sector_flow'"
        ).fetchone()
        if not has:
            return None
        row = conn.execute(
            """
            SELECT date, SUM(foreign_net + trust_net + dealer_net)
            FROM daily_sector_flow
            WHERE date <= ?
            GROUP BY date
            HAVING COUNT(*) > 0
            ORDER BY date DESC
            LIMIT 1
            """,
            (_norm_ymd(as_of),),
        ).fetchone()
    finally:
        conn.close()
    if not row or row[0] is None:
        return None
    try:
        return _norm_ymd(row[0]), float(row[1] or 0)
    except (TypeError, ValueError):
        return None


def _resolve_breadth_for_date(db_path: str, as_of: str) -> Tuple[Dict[str, float], str]:
    """站上月線廣度：當日無列則往前找最近有官股日 K 的交易日。"""
    for d in _prior_quote_dates(db_path, as_of, 12):
        b = _breadth_from_db(db_path, d)
        if int(b.get("sample_n") or 0) > 0:
            return b, d
    return {"above_ma20_pct": 0.0, "sample_n": 0}, _norm_ymd(as_of)


def _regime_from_closes(
    closes: pd.Series,
    *,
    breadth_pct: float = 0.0,
    sector_flow: float = 0.0,
    official_up_ratio: Optional[float] = None,
) -> Dict[str, Any]:
    """盤勢評分核。缺廣度＝0 分（不准預設 50 假加分）。

    話筒／表欄契約（2026-11-19 鎖選 2）：完整軌＝價＋真廣度＋法人＋官方漲跌比。
    """
    if closes is None or len(closes) < 5:
        return {"regime": "unknown", "regime_label": "未知", "score": 0, "confidence": 50.0}
    c = float(closes.iloc[-1])
    ma20 = float(closes.tail(20).mean())
    ma60 = float(closes.tail(60).mean()) if len(closes) >= 60 else ma20
    chg5 = 0.0
    if len(closes) >= 6 and float(closes.iloc[-6]) > 0:
        chg5 = (c - float(closes.iloc[-6])) / float(closes.iloc[-6]) * 100.0
    slope20 = 0.0
    if len(closes) >= 25:
        m0 = float(closes.tail(20).mean())
        m1 = float(closes.iloc[-25:-5].mean())
        if m1 > 0:
            slope20 = (m0 - m1) / m1 * 100.0
    score = 0
    if c >= ma20:
        score += 1
    if c >= ma60:
        score += 1
    if ma20 >= ma60:
        score += 1
    if slope20 > 0:
        score += 1
    if breadth_pct >= 45:
        score += 1
    if official_up_ratio is not None:
        if official_up_ratio >= 0.55:
            score += 1
        elif official_up_ratio <= 0.35:
            score = max(0, score - 1)
    if sector_flow > 0:
        score += 1
    if score >= 5:
        regime, label = "bull", "多頭帶動"
    elif score <= 2:
        regime, label = "bear", "空方壓力"
    else:
        regime, label = "neutral", "區間震盪"
    confidence = round(min(100.0, max(15.0, 35.0 + score * 10.0 + chg5 * 0.8)), 1)
    return {
        "regime": regime,
        "regime_label": label,
        "score": score,
        "confidence": confidence,
        "close": round(c, 2),
        "ma20": round(ma20, 2),
        "ma60": round(ma60, 2),
        "chg5_pct": round(chg5, 2),
        "slope20_pct": round(slope20, 2),
    }


def compute_day_regime(
    db_path: str,
    day: str,
    closes: Optional[pd.Series] = None,
) -> Dict[str, Any]:
    """單日完整盤勢（與 ``analyze_taiwan_market`` 同源輸入）。

    價＋``_resolve_breadth_for_date``＋法人淨額＋官方漲跌比；缺樣不加廣度分。
    """
    d = _norm_ymd(day)
    if closes is None:
        idx = load_index_daily(db_path, d, db_only=True)
        if idx is None or getattr(idx, "empty", True):
            return {"regime": "unknown", "regime_label": "未知", "score": 0, "confidence": 50.0}
        closes = idx["close"].astype(float)
    breadth, _breadth_date = _resolve_breadth_for_date(db_path, d)
    official = _usable_official_breadth(
        load_index_breadth_daily(db_path, d) or _nearest_official_breadth(db_path, d)
    )
    flow_net = _sector_flow_net(db_path, d)
    if flow_net is None:
        near = _nearest_sector_flow(db_path, d)
        flow_net = near[1] if near else 0.0
    return _regime_from_closes(
        closes.astype(float),
        breadth_pct=float(breadth.get("above_ma20_pct") or 0),
        sector_flow=float(flow_net or 0),
        official_up_ratio=(official.get("up_ratio") if official else None),
    )


def refresh_index_daily_regime(
    db_path: str,
    as_of: Optional[str] = None,
    *,
    lookback_days: int = 120,
) -> Dict[str, Any]:
    """用完整 analyze 同源輸入覆寫 ``index_daily.regime``（近 lookback 交易日）。

    sync 寫入時可能尚無廣度／法人；fuse 在 ``sync_index_breadth_daily`` 之後呼叫本函，
    讓回測 JOIN 與話筒同一套盤勢。
    """
    ensure_index_daily_table(db_path)
    full = load_index_daily(db_path, db_only=True)
    if full is None or getattr(full, "empty", True):
        return {"ok": False, "updated": 0}
    cap = _norm_ymd(as_of) if as_of else str(full["date"].iloc[-1])
    dates = (
        full.loc[full["date"].astype(str) <= cap, "date"].astype(str).tolist()
    )
    lb = max(int(lookback_days or 0), 1)
    dates = dates[-lb:]
    if not dates:
        return {"ok": False, "updated": 0}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    updated = 0
    conn = sqlite3.connect(db_path)
    try:
        for day in dates:
            closes = full.loc[full["date"].astype(str) <= day, "close"].astype(float)
            snap = compute_day_regime(db_path, day, closes)
            regime = str(snap.get("regime") or "unknown")
            cur = conn.execute(
                "UPDATE index_daily SET regime=?, updated_at=? WHERE date=? AND symbol=?",
                (regime, now, day, _INDEX_SYMBOL),
            )
            updated += int(cur.rowcount or 0)
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "updated": updated, "from": dates[0], "to": dates[-1]}


def _breadth_from_db(db_path: str, as_of: str) -> Dict[str, float]:
    # 每檔只要 as_of 以前最近 20 根收盤：走 (stock_id, date) 索引逐檔取，
    # 不撈全市場整段歷史（舊寫法每次數百萬列，大盤頁一次要叫十幾回）。
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT q.stock_id, q.close
            FROM daily_quotes q
            JOIN stock_universe u ON u.stock_id = q.stock_id
            WHERE q.date = ? AND u.is_active = 1 AND LENGTH(q.stock_id) = 4
            """,
            (as_of,),
        ).fetchall()
        by_sid: Dict[str, List[float]] = {}
        for sid, _cl in rows:
            key = str(sid)
            if key in by_sid:
                continue
            by_sid[key] = [
                float(r[0] or 0)
                for r in conn.execute(
                    "SELECT close FROM daily_quotes WHERE stock_id = ? AND date <= ? "
                    "ORDER BY date DESC LIMIT 20",
                    (key, as_of),
                )
            ]
    finally:
        conn.close()
    if not rows:
        return {"above_ma20_pct": 0.0, "sample_n": 0}
    above = total = 0
    for sid, cl in rows:
        seq = by_sid.get(str(sid), [])
        if len(seq) < 20:
            continue
        ma20 = sum(seq[:20]) / 20.0
        if ma20 <= 0:
            continue
        total += 1
        if float(cl) >= ma20:
            above += 1
    return {
        "above_ma20_pct": round((above / total * 100.0) if total else 0.0, 1),
        "sample_n": total,
    }


def _quote_up_down_counts(db_path: str, as_of: str) -> Dict[str, int]:
    """當日個股漲跌家數（STOCK/KY，不含 ETF）。官方「證券數」含權證會灌水。"""
    d = str(as_of or "").replace("-", "")[:8]
    if len(d) != 8:
        return {"up": 0, "down": 0, "flat": 0, "n": 0}
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            """
            SELECT
              SUM(CASE WHEN q.pct_change > 0 THEN 1 ELSE 0 END),
              SUM(CASE WHEN q.pct_change < 0 THEN 1 ELSE 0 END),
              SUM(CASE WHEN q.pct_change = 0 OR q.pct_change IS NULL THEN 1 ELSE 0 END),
              COUNT(*)
            FROM daily_quotes q
            JOIN stock_universe u ON u.stock_id = q.stock_id
            WHERE q.date = ?
              AND LENGTH(q.stock_id) = 4
              AND COALESCE(u.is_active, 1) = 1
              AND UPPER(COALESCE(u.asset_type, 'STOCK')) IN ('STOCK', 'KY')
            """,
            (d,),
        ).fetchone()
    except sqlite3.Error:
        return {"up": 0, "down": 0, "flat": 0, "n": 0}
    finally:
        conn.close()
    if not row:
        return {"up": 0, "down": 0, "flat": 0, "n": 0}
    return {
        "up": int(row[0] or 0),
        "down": int(row[1] or 0),
        "flat": int(row[2] or 0),
        "n": int(row[3] or 0),
    }


def _usable_official_breadth(official: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """證交所新表含權證，上漲+下跌可逾萬；那種漲跌比不當 regime／下跌風險。"""
    if not official:
        return official
    up = int(official.get("up_count") or 0)
    down = int(official.get("down_count") or 0)
    if up + down <= 2500:
        return official
    out = dict(official)
    out["up_ratio"] = None
    return out


def _falling_risk_light(score: int) -> str:
    if score >= 60:
        return "🔴"
    if score >= 35:
        return "🟡"
    return "🟢"


def _risk_zone_label(zone: str) -> str:
    return {
        "elevated": "相對高檔",
        "compressed": "壓縮待變",
        "normal": "中性",
    }.get(str(zone or ""), "中性")


def _support_zone_label(zone: str) -> str:
    return {
        "building": "低檔築底觀察",
        "watch": "低檔留意",
        "none": "無",
    }.get(str(zone or ""), "無")


def compute_falling_risk(
    idx: pd.DataFrame,
    *,
    breadth_pct: float,
    official_breadth: Optional[Dict[str, Any]] = None,
    us_risk_off: bool = False,
) -> Dict[str, Any]:
    """下跌風險 0–100；僅用 index_daily 廣度與庫內美股快取，不抓新資料。"""
    score = 0
    hits: List[str] = []
    if idx is None or idx.empty:
        return {"falling_risk": 0, "falling_risk_hits": hits}
    closes = idx["close"].astype(float)
    vols = idx["volume"].astype(float) if "volume" in idx.columns else pd.Series([0.0] * len(idx))
    pcts = idx["pct_change"].astype(float) if "pct_change" in idx.columns else pd.Series([0.0] * len(idx))
    c = float(closes.iloc[-1])
    ma20 = float(closes.tail(20).mean()) if len(closes) >= 20 else c
    # 「3日未站回」＝含當日共 3 根收在月線下（不准文案寫3、實作吃4）
    if len(closes) >= 3 and c < ma20:
        recent = closes.tail(3)
        if all(float(x) < ma20 for x in recent):
            score += 25
            hits.append("跌破月線且3日未站回")
    if len(idx) >= 10:
        tail = idx.tail(10)
        up_vol = sum(float(r.get("volume") or 0) for _, r in tail.iterrows() if float(r.get("pct_change") or 0) > 0)
        dn_vol = sum(float(r.get("volume") or 0) for _, r in tail.iterrows() if float(r.get("pct_change") or 0) < 0)
        if dn_vol > up_vol > 0:
            score += 20
            hits.append("10日跌日量>漲日量")
    if breadth_pct > 0 and breadth_pct < 35:
        score += 15
        hits.append("站上月線廣度<35%")
    elif official_breadth:
        up_ratio = official_breadth.get("up_ratio")
        if up_ratio is not None and float(up_ratio) < 0.35:
            score += 15
            hits.append("官方漲跌比偏多跌")
    if len(pcts) >= 5:
        tail5 = pcts.tail(5)
        vol5 = vols.tail(5)
        avg_vol = float(vols.tail(20).mean()) if len(vols) >= 20 else max(float(vol5.mean()), 1.0)
        for p, v in zip(tail5, vol5):
            if float(p) <= -1.5 and float(v) > avg_vol * 1.1:
                score += 15
                hits.append("近5日長黑放量")
                break
    if us_risk_off:
        score += 10
        hits.append("美股隔夜逆風")
    score = min(100, score)
    return {"falling_risk": score, "falling_risk_hits": hits}


def compute_risk_support_zones(
    idx: pd.DataFrame,
    *,
    breadth_pct: float,
    official_breadth: Optional[Dict[str, Any]] = None,
    prev_official: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """相對高/低檔區（純現貨 index_daily + 廣度）。"""
    if idx is None or idx.empty:
        return {"risk_zone": "normal", "support_zone": "none"}
    closes = idx["close"].astype(float)
    vols = idx["volume"].astype(float)
    c = float(closes.iloc[-1])
    win60 = closes.tail(60) if len(closes) >= 60 else closes
    lo60, hi60 = float(win60.min()), float(win60.max())
    span = hi60 - lo60
    pctile = (c - lo60) / span if span > 0 else 0.5
    high20 = float(closes.tail(20).max()) if len(closes) >= 20 else c
    dist_high20 = (high20 - c) / high20 * 100.0 if high20 > 0 else 99.0
    dist_low60 = (c - lo60) / lo60 * 100.0 if lo60 > 0 else 99.0
    elev_score = 0
    if pctile >= 0.85:
        elev_score += 1
    if dist_high20 < 1.5:
        elev_score += 1
    if len(vols) >= 120:
        if float(vols.tail(5).mean()) > float(vols.tail(120).mean()) * 1.3:
            if len(closes) >= 4:
                chg3 = [
                    float(closes.iloc[-i] - closes.iloc[-i - 1])
                    for i in range(1, min(4, len(closes)))
                ]
                if len(chg3) >= 2 and chg3[0] <= chg3[1]:
                    elev_score += 1
    if pctile >= 0.75 and breadth_pct > 0 and breadth_pct < 40:
        elev_score += 1
    if elev_score >= 3:
        risk_zone = "elevated"
    elif elev_score >= 2:
        risk_zone = "compressed"
    else:
        risk_zone = "normal"
    sup_score = 0
    if pctile <= 0.20:
        sup_score += 1
    if dist_low60 < 2.0:
        sup_score += 1
    if len(vols) >= 6 and float(vols.iloc[-1]) < float(vols.tail(5).mean()):
        sup_score += 1
    if official_breadth and prev_official:
        u0 = official_breadth.get("up_ratio")
        u1 = prev_official.get("up_ratio")
        if u0 is not None and u1 is not None and float(u1) < 0.35 and float(u0) > float(u1):
            sup_score += 1
    if sup_score >= 3:
        support_zone = "building"
    elif sup_score >= 2:
        support_zone = "watch"
    else:
        support_zone = "none"
    return {"risk_zone": risk_zone, "support_zone": support_zone}


def _classify_regime_plus_raw(
    *,
    regime: str,
    falling_risk: int,
    risk_zone: str,
    support_zone: str,
    closes: pd.Series,
    futures_lead_label: str = "同步",
) -> str:
    """單日 Regime+ 原始分類（未滯後）。"""
    reg = str(regime or "neutral")
    fr = int(falling_risk or 0)
    rz = str(risk_zone or "normal")
    sz = str(support_zone or "none")
    fl = str(futures_lead_label or "同步")
    c = float(closes.iloc[-1]) if closes is not None and len(closes) else 0.0
    ma20 = float(closes.tail(20).mean()) if closes is not None and len(closes) >= 20 else c
    was_below = False
    if closes is not None and len(closes) >= 4 and ma20 > 0:
        for i in range(2, min(6, len(closes))):
            if float(closes.iloc[-i]) < ma20:
                was_below = True
                break
    if c >= ma20 and was_below and fr < 60 and reg != "bear":
        return "repair"
    if sz in ("building", "watch") and (reg == "bear" or fr >= 35):
        return "down_exhaust"
    if reg == "bear" or fr >= 60 or (fl == "期貨領跌" and fr >= 35):
        return "trend_down"
    if reg == "bull" and rz == "elevated":
        return "trend_up_late"
    if reg == "bull" and fr < 35:
        return "trend_up"
    if reg == "bull" or (reg == "neutral" and fr >= 35):
        return "trend_up_late"
    if reg == "neutral":
        return "range"
    return "trend_down" if fr >= 35 else "range"


def _confirm_regime_plus(raw_hist: List[str], *, confirm_days: int = _REGIME_PLUS_CONFIRM_DAYS) -> Tuple[str, int, Optional[str]]:
    """滯後確認：連續 confirm_days 日同態才切換；否則維持前一穩定態。"""
    if not raw_hist:
        return "range", 0, None
    cur = raw_hist[-1]
    streak = 1
    for s in reversed(raw_hist[:-1]):
        if s == cur:
            streak += 1
        else:
            break
    if streak >= confirm_days:
        return cur, streak, None
    for i in range(len(raw_hist) - 2, -1, -1):
        state = raw_hist[i]
        sub = 1
        for j in range(i - 1, -1, -1):
            if raw_hist[j] == state:
                sub += 1
            else:
                break
        if sub >= confirm_days:
            return state, streak, cur if cur != state else None
    return cur, streak, None


def _regime_plus_raw_history(db_path: str, as_of: str, *, lookback: int = 8) -> List[str]:
    """近 lookback 個交易日逐日 raw Regime+（供滯後確認）。"""
    d = _norm_ymd(as_of)
    full_idx = load_index_daily(db_path, db_only=True)
    if full_idx.empty:
        return []
    dates = (
        full_idx.loc[full_idx["date"].astype(str) <= d, "date"]
        .astype(str)
        .tolist()[-lookback:]
    )
    raw_hist: List[str] = []
    for day in dates:
        idx = full_idx[full_idx["date"].astype(str) <= day].reset_index(drop=True)
        if idx.empty:
            continue
        official = _usable_official_breadth(
            load_index_breadth_daily(db_path, day) or _nearest_official_breadth(db_path, day)
        )
        # 站月線％只認個股官方收廣度；不准把漲跌比×100 冒充 above_ma20_pct
        breadth, _ = _resolve_breadth_for_date(db_path, day)
        if not int(breadth.get("sample_n") or 0):
            breadth = {"above_ma20_pct": 0.0, "sample_n": 0}
        prev_official = _load_prev_official_breadth(db_path, day)
        core = compute_day_regime(db_path, day, idx["close"].astype(float))
        us_risk_off = False
        try:
            us_disp, us_fresh = _resolve_us_for_display(db_path, day)
            if us_fresh and not (us_disp or {}).get("_press_miss"):
                us_risk_off = str((us_disp or {}).get("regime") or "") == "risk_off"
        except Exception:
            us_risk_off = False
        fr = compute_falling_risk(
            idx,
            breadth_pct=float(breadth.get("above_ma20_pct") or 0),
            official_breadth=official,
            us_risk_off=us_risk_off,
        )
        zones = compute_risk_support_zones(
            idx,
            breadth_pct=float(breadth.get("above_ma20_pct") or 0),
            official_breadth=official,
            prev_official=prev_official,
        )
        # 每一日同尺算期貨領跌（不准只末日真算、前段強制「同步」）
        lead = compute_futures_lead_stats(db_path, day)
        raw_hist.append(
            _classify_regime_plus_raw(
                regime=str(core.get("regime") or "neutral"),
                falling_risk=int(fr.get("falling_risk") or 0),
                risk_zone=str(zones.get("risk_zone") or "normal"),
                support_zone=str(zones.get("support_zone") or "none"),
                closes=idx["close"].astype(float),
                futures_lead_label=str(lead.get("label") or "同步"),
            )
        )
    return raw_hist


def compute_regime_plus(db_path: str, as_of: str, *, confirm_days: int = _REGIME_PLUS_CONFIRM_DAYS) -> Dict[str, Any]:
    raw_hist = _regime_plus_raw_history(db_path, as_of)
    confirmed, streak, pending = _confirm_regime_plus(raw_hist, confirm_days=confirm_days)
    return {
        "regime_plus": confirmed,
        "regime_plus_label": REGIME_PLUS_LABELS.get(confirmed, confirmed),
        "regime_plus_raw": raw_hist[-1] if raw_hist else confirmed,
        "regime_plus_streak": streak,
        "regime_plus_pending": pending,
    }


def regime_plus_bucket_mult(regime_plus: str) -> Dict[str, float]:
    return REGIME_PLUS_BUCKET_MULT.get(str(regime_plus or "range"), REGIME_PLUS_BUCKET_MULT["range"])


def regime_plus_screening_note(snap: Dict[str, Any]) -> str:
    if not snap.get("ok"):
        return ""
    rp = str(snap.get("regime_plus") or "range")
    label = snap.get("regime_plus_label") or REGIME_PLUS_LABELS.get(rp, rp)
    pending = snap.get("regime_plus_pending")
    tail = f"（觀察切換→{REGIME_PLUS_LABELS.get(str(pending), pending)}）" if pending else ""
    notes = {
        "trend_up": "多頭延伸：環境偏多觀察。",
        "trend_up_late": "多頭末端：少追、偏觀察。",
        "range": "箱型震盪：偏選股，不賭方向。",
        "trend_down": "空頭延伸：短線偏逆風觀察。",
        "down_exhaust": "空頭衰竭：低檔觀察，不賭刀。",
        "repair": "跌後修復：觀察站穩，不急追。",
    }
    return f"盤勢　<b>{label}</b>{tail}　{notes.get(rp, '')}"


def _load_prev_official_breadth(db_path: str, as_of: str) -> Optional[Dict[str, Any]]:
    ensure_index_breadth_daily_table(db_path)
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            """
            SELECT date FROM index_breadth_daily
            WHERE date < ? ORDER BY date DESC LIMIT 1
            """,
            (str(as_of),),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return load_index_breadth_daily(db_path, str(row[0]))


def _sector_flow_sum(db_path: str, as_of: str) -> float:
    val = _sector_flow_net(db_path, as_of)
    return float(val) if val is not None else 0.0


def _quotes_have_chips(db_path: str, as_of: str) -> bool:
    """當日日 K 已有法人張（不是產業加總表）。表或欄位沒有則 False。"""
    ymd = _norm_ymd(as_of)
    if not ymd:
        return False
    conn = sqlite3.connect(db_path)
    try:
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_quotes'"
        ).fetchone()
        if not has:
            return False
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(daily_quotes)")}
        if not {"foreign_net", "trust_net", "dealer_net"} <= cols:
            return False
        n = conn.execute(
            """
            SELECT COALESCE(SUM(
                ABS(COALESCE(foreign_net,0))+ABS(COALESCE(trust_net,0))+ABS(COALESCE(dealer_net,0))
            ), 0)
            FROM daily_quotes WHERE date=?
            """,
            (ymd,),
        ).fetchone()[0]
        return float(n or 0) > 0
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def _quote_chip_totals(db_path: str, as_of: str) -> Optional[Dict[str, float]]:
    """當日日 K 三大法人張數合計（T86／櫃買寫進 daily_quotes 的值）。

    沒有欄／沒有列／當日加總絕對值全 0（T86 未寫進）→ None。
    不准把缺 T86 印成外資／投信／自營 +0張。
    """
    ymd = _norm_ymd(as_of)
    if not ymd:
        return None
    conn = sqlite3.connect(db_path)
    try:
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_quotes'"
        ).fetchone()
        if not has:
            return None
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(daily_quotes)")}
        if not {"foreign_net", "trust_net", "dealer_net"} <= cols:
            return None
        n = conn.execute(
            "SELECT COUNT(*) FROM daily_quotes WHERE date=?",
            (ymd,),
        ).fetchone()[0]
        if int(n or 0) <= 0:
            return None
        row = conn.execute(
            """
            SELECT SUM(COALESCE(foreign_net,0)), SUM(COALESCE(trust_net,0)), SUM(COALESCE(dealer_net,0))
            FROM daily_quotes WHERE date=?
            """,
            (ymd,),
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    if not row:
        return None
    foreign = float(row[0] or 0)
    trust = float(row[1] or 0)
    dealer = float(row[2] or 0)
    # 日K在、T86 尚未寫＝全 0；當缺資料，不准當真 0 張上卡
    if abs(foreign) + abs(trust) + abs(dealer) <= 0:
        return None
    return {
        "foreign_net": foreign,
        "trust_net": trust,
        "dealer_net": dealer,
        "net": foreign + trust + dealer,
    }


def _sector_flow_net(db_path: str, as_of: str) -> Optional[float]:
    """當日產業法人合計；無表或無該日列則 None（避免把缺資料當 0）。"""
    conn = sqlite3.connect(db_path)
    try:
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_sector_flow'"
        ).fetchone()
        if not has:
            return None
        cnt = conn.execute(
            "SELECT COUNT(*) FROM daily_sector_flow WHERE date = ?",
            (as_of,),
        ).fetchone()
        if not cnt or int(cnt[0] or 0) == 0:
            return None
        row = conn.execute(
            "SELECT SUM(foreign_net + trust_net + dealer_net) FROM daily_sector_flow WHERE date = ?",
            (as_of,),
        ).fetchone()
    finally:
        conn.close()
    try:
        return float(row[0] or 0)
    except (TypeError, ValueError):
        return None


def analyze_taiwan_market(
    db_path: str,
    as_of: Optional[str] = None,
    *,
    db_only: bool = False,
    page_light: bool = False,
) -> Dict[str, Any]:
    try:
        from universe import restore_universe_if_wiped

        restore_universe_if_wiped(db_path)
    except Exception:
        logger.debug("母體自癒略過", exc_info=True)
    ref_date = resolve_market_as_of(db_path, as_of)
    idx = load_index_daily(db_path, ref_date or None, db_only=db_only)
    if idx.empty and db_only:
        raw = load_index_daily(db_path, None, db_only=True)
        if not raw.empty and ref_date:
            sliced = raw[raw["date"].astype(str) <= str(ref_date)]
            idx = sliced.reset_index(drop=True) if not sliced.empty else raw
        else:
            idx = raw
    if idx.empty and ref_date:
        for d in _prior_quote_dates(db_path, ref_date, 8):
            trial = load_index_daily(db_path, d, db_only=db_only)
            if not trial.empty:
                idx = trial
                break
    if idx.empty:
        return {"ok": False, "regime": "unknown", "brief": "加權指數讀取異常"}
    if not ref_date:
        ref_date = str(idx["date"].iloc[-1])
    breadth, breadth_date = _resolve_breadth_for_date(db_path, ref_date)
    official = _usable_official_breadth(
        load_index_breadth_daily(db_path, ref_date) or _nearest_official_breadth(db_path, ref_date)
    )
    flow_net = _sector_flow_net(db_path, ref_date)
    flow_date = ref_date
    if flow_net is None and _quotes_have_chips(db_path, ref_date):
        try:
            from money_flow import recompute_sector_flow

            recompute_sector_flow(db_path, ref_date)
            flow_net = _sector_flow_net(db_path, ref_date)
        except Exception:
            logger.warning("產業法人表補寫失敗 as_of=%s", ref_date, exc_info=True)
    if flow_net is None:
        near = _nearest_sector_flow(db_path, ref_date)
        if near:
            flow_date, flow_net = near
    flow = float(flow_net) if flow_net is not None else 0.0
    # 完整盤勢與表欄 refresh／回測同一套（選邊 2；#972）
    core = compute_day_regime(db_path, ref_date, idx["close"].astype(float))
    # 美股逆風只認新鮮快取；過舊／press_miss 不准進下跌風險（與大盤頁隱藏舊％同一閘）
    us_risk_off = False
    try:
        us_disp, us_fresh = _resolve_us_for_display(db_path, ref_date)
        if us_fresh and not (us_disp or {}).get("_press_miss"):
            us_risk_off = str((us_disp or {}).get("regime") or "") == "risk_off"
    except Exception:
        pass
    prev_official = _load_prev_official_breadth(db_path, ref_date)
    fr = compute_falling_risk(
        idx,
        breadth_pct=float(breadth.get("above_ma20_pct") or 0),
        official_breadth=official,
        us_risk_off=us_risk_off,
    )
    zones = compute_risk_support_zones(
        idx,
        breadth_pct=float(breadth.get("above_ma20_pct") or 0),
        official_breadth=official,
        prev_official=prev_official,
    )
    futures = load_futures_daily(db_path, ref_date) or _nearest_futures_daily(db_path, ref_date)
    futures_date = futures.get("date") if futures else ref_date
    # 夜盤官方 date 可晚於現金 as_of 一日（或週五→週一）；resolve 會補歷史缺口。
    futures_night = resolve_futures_night(db_path, ref_date)
    futures_te = load_futures_daily(db_path, ref_date, symbol="TE") or _nearest_futures_daily(
        db_path, ref_date, symbol="TE"
    )
    futures_te_night = resolve_futures_night(db_path, ref_date, symbol="TE")
    spot_close = float(core.get("close") or 0)
    fut_close = float(futures.get("close") or 0) if futures else 0.0
    basis_pct = compute_basis_pct(spot_close, fut_close) if futures else None
    lead = compute_futures_lead_stats(db_path, ref_date) if futures else {}
    if page_light:
        bt = []
        bt_plus = []
    else:
        bt = backtest_bucket_win_rate_by_regime(db_path, limit_days=60)
        bt_plus = backtest_bucket_win_rate_by_regime_plus(db_path, limit_days=60)
    rp = compute_regime_plus(db_path, ref_date)
    perf = _index_performance(idx)
    flow_parts = _sector_flow_breakdown(db_path, flow_date)
    quote_chips = _quote_chip_totals(db_path, ref_date)
    if quote_chips:
        chips_foreign = quote_chips["foreign_net"]
        chips_trust = quote_chips["trust_net"]
        chips_dealer = quote_chips["dealer_net"]
        chips_net = quote_chips["net"]
        chips_as_of = ref_date
    else:
        chips_foreign = flow_parts.get("foreign_net")
        chips_trust = flow_parts.get("trust_net")
        chips_dealer = flow_parts.get("dealer_net")
        chips_net = round(flow_net, 0) if flow_net is not None else None
        chips_as_of = flow_date
    return {
        "ok": True,
        "as_of": ref_date,
        "close": core.get("close", 0),
        "ma20": core.get("ma20", 0),
        "ma60": core.get("ma60", 0),
        "ma5": perf.get("ma5"),
        "chg5_pct": core.get("chg5_pct", 0),
        "slope20_pct": core.get("slope20_pct", 0),
        **{k: v for k, v in perf.items() if k != "ma5"},
        "sector_inflow": flow_parts.get("inflow") or [],
        "sector_outflow": flow_parts.get("outflow") or [],
        "chips_foreign": chips_foreign,
        "chips_trust": chips_trust,
        "chips_dealer": chips_dealer,
        "chips_net": chips_net,
        "chips_as_of": chips_as_of,
        "breadth_above_ma20": breadth.get("above_ma20_pct", 0),
        "sample_n": breadth.get("sample_n", 0),
        "breadth_as_of": breadth_date,
        "official_breadth": official,
        "sector_flow_net": round(flow_net, 0) if flow_net is not None else None,
        "sector_flow_as_of": flow_date,
        "regime": core.get("regime", "neutral"),
        "regime_label": core.get("regime_label", "區間震盪"),
        "confidence": core.get("confidence", 50),
        "score": core.get("score", 0),
        "falling_risk": fr.get("falling_risk", 0),
        "falling_risk_hits": fr.get("falling_risk_hits", []),
        "risk_zone": zones.get("risk_zone", "normal"),
        "support_zone": zones.get("support_zone", "none"),
        "futures": futures,
        "futures_night": futures_night,
        "futures_te": futures_te,
        "futures_te_night": futures_te_night,
        "futures_as_of": futures_date,
        "basis_pct": basis_pct,
        "futures_lead": lead,
        "backtest": bt,
        "backtest_regime_plus": bt_plus,
        **rp,
    }


def backtest_bucket_win_rate_by_regime(db_path: str, limit_days: int = 60) -> List[Dict[str, Any]]:
    """海選隔日勝率 × 當日大盤 regime（需 index_daily + screen_picks）。"""
    ensure_index_daily_table(db_path)
    conn = sqlite3.connect(db_path)
    try:
        has_picks = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='screen_picks'"
        ).fetchone()
        if not has_picks:
            return []
        rows = conn.execute(
            """
            SELECT p.bucket, i.regime, p.next_pct
            FROM screen_picks p
            JOIN index_daily i ON i.date = p.as_of AND i.symbol = ?
            WHERE p.next_pct IS NOT NULL
            ORDER BY p.as_of DESC
            LIMIT ?
            """,
            (_INDEX_SYMBOL, limit_days * 40),
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        return []
    agg: Dict[Tuple[str, str], List[float]] = {}
    for bucket, regime, pct in rows:
        if not regime or regime == "unknown":
            continue
        agg.setdefault((str(bucket), str(regime)), []).append(float(pct))
    out = []
    for (bucket, regime), pcts in sorted(agg.items()):
        n = len(pcts)
        if n < 3:
            continue
        avg = sum(pcts) / n
        hit = sum(1 for p in pcts if p > 0) / n
        out.append(
            {
                "bucket": bucket,
                "regime": regime,
                "n": n,
                "avg_next_pct": round(avg, 2),
                "hit_rate": round(hit, 2),
            }
        )
    return out


def _variance(vals: List[float]) -> float:
    if not vals:
        return 0.0
    n = len(vals)
    mean = sum(vals) / n
    return sum((v - mean) ** 2 for v in vals) / n


def _covariance(xs: List[float], ys: List[float]) -> float:
    if not xs or len(xs) != len(ys):
        return 0.0
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / n


def _index_pct_series(db_path: str, as_of: str, lookback: int = _BETA_LOOKBACK + 1) -> List[Tuple[str, float]]:
    """加權指數日漲跌幅序列（舊→新）。"""
    d = _norm_ymd(as_of)
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT date, pct_change FROM index_daily
            WHERE symbol=? AND date <= ? ORDER BY date DESC LIMIT ?
            """,
            (_INDEX_SYMBOL, d, lookback),
        ).fetchall()
    finally:
        conn.close()
    out: List[Tuple[str, float]] = []
    for dt, pct in reversed(rows):
        try:
            out.append((str(dt), float(pct or 0)))
        except (TypeError, ValueError):
            continue
    return out


def compute_stock_betas(
    db_path: str,
    as_of: str,
    stock_ids: List[str],
    *,
    lookback: int = _BETA_LOOKBACK,
) -> Dict[str, float]:
    """個股對加權 60 日 β（cov/ var）；資料不足回傳 1.0 或不列入。"""
    ids = sorted({str(s).strip() for s in stock_ids if s})
    if not ids:
        return {}
    idx_series = _index_pct_series(db_path, as_of, lookback + 1)
    if len(idx_series) < 20:
        return {}
    dates = [d for d, _ in idx_series]
    idx_pcts = [p for _, p in idx_series]
    var_i = _variance(idx_pcts)
    if var_i <= 1e-12:
        return {}
    conn = sqlite3.connect(db_path)
    try:
        sid_ph = ",".join("?" * len(ids))
        date_ph = ",".join("?" * len(dates))
        rows = conn.execute(
            f"""
            SELECT stock_id, date, pct_change FROM daily_quotes
            WHERE stock_id IN ({sid_ph}) AND date IN ({date_ph})
            """,
            ids + dates,
        ).fetchall()
    finally:
        conn.close()
    by_sid: Dict[str, Dict[str, float]] = {}
    for sid, dt, pct in rows:
        try:
            by_sid.setdefault(str(sid), {})[str(dt)] = float(pct or 0)
        except (TypeError, ValueError):
            continue
    out: Dict[str, float] = {}
    for sid in ids:
        mp = by_sid.get(sid, {})
        paired_idx: List[float] = []
        paired_stk: List[float] = []
        for d, ip in idx_series:
            sp = mp.get(d)
            if sp is not None:
                paired_idx.append(ip)
                paired_stk.append(sp)
        if len(paired_idx) < 20:
            continue
        beta = _covariance(paired_stk, paired_idx) / var_i
        out[sid] = round(max(-2.0, min(3.0, beta)), 2)
    return out


def beta_sort_multiplier(beta: float, regime_plus: str) -> float:
    """高 β 股在空頭延伸／多頭末端自動降權（藍圖 §七）。"""
    if str(regime_plus or "") not in _BETA_DOWNWEIGHT_STATES:
        return 1.0
    b = float(beta or 1.0)
    if b <= 1.0:
        return 1.0
    return max(0.55, 1.0 - (b - 1.0) * 0.4)


def backtest_bucket_win_rate_by_regime_plus(
    db_path: str,
    limit_days: int = 60,
    *,
    max_compute_dates: int = 25,
) -> List[Dict[str, Any]]:
    """海選隔日勝率 × 當日 Regime+（需 screen_picks + index_daily）。"""
    ensure_index_daily_table(db_path)
    conn = sqlite3.connect(db_path)
    try:
        has_picks = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='screen_picks'"
        ).fetchone()
        if not has_picks:
            return []
        rows = conn.execute(
            """
            SELECT p.bucket, p.as_of, p.next_pct
            FROM screen_picks p
            WHERE p.next_pct IS NOT NULL
            ORDER BY p.as_of DESC
            LIMIT ?
            """,
            (limit_days * 40,),
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        return []
    unique_dates = sorted({str(r[1]) for r in rows}, reverse=True)[:max_compute_dates]
    rp_cache: Dict[str, str] = {}
    for d in unique_dates:
        try:
            rp_cache[d] = str(compute_regime_plus(db_path, d).get("regime_plus") or "range")
        except Exception:
            rp_cache[d] = "range"
    agg: Dict[Tuple[str, str], List[float]] = {}
    for bucket, as_of, pct in rows:
        rp = rp_cache.get(str(as_of))
        if not rp:
            continue
        agg.setdefault((str(bucket), rp), []).append(float(pct))
    out: List[Dict[str, Any]] = []
    for (bucket, rp), pcts in sorted(agg.items()):
        n = len(pcts)
        if n < 3:
            continue
        avg = sum(pcts) / n
        hit = sum(1 for p in pcts if p > 0) / n
        out.append(
            {
                "bucket": bucket,
                "regime_plus": rp,
                "regime_plus_label": REGIME_PLUS_LABELS.get(rp, rp),
                "n": n,
                "avg_next_pct": round(avg, 2),
                "hit_rate": round(hit, 2),
            }
        )
    return out


def _item_profit(item: Dict[str, Any]) -> float:
    try:
        v = item.get("profit")
        if v is None:
            v = item.get("profit_pct")
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _item_sort_score(key: str, item: Dict[str, Any]) -> float:
    """海選桶內分數。佈局用 60 日低獲利（低的在前）；當沖／隔日沖仍看量比。"""
    if key in ("day_trade", "overnight"):
        return float(item.get("q60r") or 0) + float(item.get("pct_change") or item.get("pct") or 0) * 0.1
    chase = 100.0 if item.get("chase_warning") else 0.0
    profit = _item_profit(item)
    if key == "golden_buy":
        return -float(item.get("bias_monthly") or 0) - profit * 0.01 - chase
    leave_l20 = 20.0 if item.get("leave_l20") else 0.0
    return -profit + leave_l20 - chase


def latest_regime(db_path: str) -> str:
    ensure_index_daily_table(db_path)
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT regime FROM index_daily WHERE symbol=? ORDER BY date DESC LIMIT 1",
            (_INDEX_SYMBOL,),
        ).fetchone()
    finally:
        conn.close()
    if row and row[0]:
        return str(row[0])
    return "neutral"


def sync_regime_ai_weights(db_path: str, as_of: Optional[str] = None) -> Dict[str, float]:
    """盤後／海選後：復盤 base 權重 × Regime+（優先）或大盤 regime → bucket_w_*。"""
    from screen_review import adapt_bucket_weights

    snap = analyze_taiwan_market(db_path, as_of)
    regime = snap.get("regime") if snap.get("ok") else latest_regime(db_path)
    regime_plus = snap.get("regime_plus") if snap.get("ok") else None
    return adapt_bucket_weights(db_path, regime=regime, regime_plus=regime_plus)


def apply_market_weights(
    results: Dict[str, Any],
    snap: Dict[str, Any],
    *,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """依 Regime+（優先）或大盤 regime 調整桶內排序與上限；falling_risk／期貨領跌／高 β 再疊加。"""
    if not snap.get("ok"):
        return results
    regime_plus = str(snap.get("regime_plus") or "")
    regime = str(snap.get("regime") or "neutral")
    if regime_plus:
        mults = regime_plus_bucket_mult(regime_plus)
        caps = dict(REGIME_PLUS_BUCKET_CAP.get(regime_plus, {}))
    else:
        mults = REGIME_BUCKET_MULT.get(regime, REGIME_BUCKET_MULT["neutral"])
        caps = dict(REGIME_BUCKET_CAP.get(regime, {}))
    out = dict(results)
    out["_mkt_regime"] = regime
    out["_mkt_regime_plus"] = regime_plus or None
    out["_mkt_confidence"] = snap.get("confidence")
    out["_falling_risk"] = snap.get("falling_risk", 0)
    fr = int(snap.get("falling_risk") or 0)
    falling_mult = 0.55 if fr >= 60 else (0.8 if fr >= 35 else 1.0)
    falling_caps = {"day_trade": 3, "overnight": 3} if fr >= 60 else {}
    lead = snap.get("futures_lead") or {}
    if str(lead.get("label") or "") == "期貨領跌" and fr >= 35:
        falling_mult = min(falling_mult, 0.75)
    as_of = str(snap.get("as_of") or "")
    betas: Dict[str, float] = {}
    if db_path and as_of and regime_plus in _BETA_DOWNWEIGHT_STATES:
        stock_ids: List[str] = []
        for key, items in results.items():
            if isinstance(items, list) and not key.startswith("_"):
                stock_ids.extend(str(it.get("stock_id")) for it in items if it.get("stock_id"))
        betas = compute_stock_betas(db_path, as_of, stock_ids)
        if betas:
            out["_stock_betas"] = betas
    for key, items in list(out.items()):
        if not isinstance(items, list) or key.startswith("_"):
            continue
        if not items:
            continue
        m = float(mults.get(key, 1.0))
        if key in ("day_trade", "overnight") and falling_mult < 1.0:
            m *= falling_mult
        scored = []
        for it in items:
            bm = beta_sort_multiplier(betas.get(str(it.get("stock_id")), 1.0), regime_plus)
            if bm < 1.0:
                it["beta_downweighted"] = True
            else:
                it.pop("beta_downweighted", None)
            scored.append(
                (
                    float(_item_sort_score(key, it)) * m * bm,
                    it,
                )
            )
        scored.sort(key=lambda x: x[0], reverse=True)
        trimmed = [it for _, it in scored]
        cap = caps.get(key)
        if key in falling_caps:
            cap = min(cap, falling_caps[key]) if cap else falling_caps[key]
        if cap and len(trimmed) > cap:
            trimmed = trimmed[:cap]
        out[key] = trimmed
    return out


def market_screening_note(snap: Dict[str, Any]) -> str:
    """環境旁註。不准發明「信心%」、不准替黃金買點加條件（§3／§4）。"""
    if not snap.get("ok"):
        return ""
    rp_note = regime_plus_screening_note(snap)
    if rp_note:
        return rp_note
    reg = snap.get("regime")
    if reg == "bull":
        return "大盤多頭帶動：環境偏多；進場仍只認已過閘買訊。"
    if reg == "bear":
        return "大盤空方壓力：環境偏空；進場仍只認已過閘買訊。"
    fr = int(snap.get("falling_risk") or 0)
    if fr >= 60:
        return f"下跌風險 {fr}（紅燈）：短線偏逆風觀察。"
    if fr >= 35:
        return f"下跌風險 {fr}（黃燈）：短線保守觀察。"
    return "大盤區間震盪：中性環境；進場仍只認已過閘買訊。"


def _regime_traffic_light(regime: str) -> str:
    return {"bull": "🟢", "neutral": "🟡", "bear": "🔴"}.get(str(regime or ""), "⚪")


def _regime_plus_traffic_light(regime_plus: str) -> str:
    # 風險／操作姿態燈（綠＝可操作／風險低，黃＝觀察，紅＝偏空），
    # 不是台股 K 線漲紅跌綠。repair＝跌後修復、文案「不急追」→ 黃。
    return {
        "trend_up": "🟢",
        "repair": "🟡",
        "range": "🟡",
        "trend_up_late": "🟡",
        "down_exhaust": "🟡",
        "trend_down": "🔴",
    }.get(str(regime_plus or ""), "⚪")


_TG_SECTION = "────────────────"


def _index_day_change(db_path: str, as_of: str) -> Optional[float]:
    """讀 index_daily 當日漲跌幅；僅 SELECT，不寫庫。"""
    ensure_index_daily_table(db_path)
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT pct_change FROM index_daily WHERE symbol=? AND date=?",
            (_INDEX_SYMBOL, str(as_of)),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    try:
        return float(row[0])
    except (TypeError, ValueError):
        return None


def _ret_n(closes: pd.Series, n: int) -> Optional[float]:
    if closes is None or len(closes) <= n:
        return None
    base = float(closes.iloc[-1 - n])
    last = float(closes.iloc[-1])
    if base <= 0:
        return None
    return round((last / base - 1.0) * 100.0, 2)


def _index_performance(idx: pd.DataFrame) -> Dict[str, Any]:
    """從 index_daily 算多週期漲跌、均線距離、量比、年高低——不打外部。"""
    if idx is None or idx.empty or "close" not in idx.columns:
        return {}
    closes = idx["close"].astype(float)
    c = float(closes.iloc[-1])
    ma5 = float(closes.tail(5).mean()) if len(closes) >= 5 else None
    ma20 = float(closes.tail(20).mean()) if len(closes) >= 20 else None
    ma60 = float(closes.tail(60).mean()) if len(closes) >= 60 else None
    look = closes.tail(min(len(closes), 252))
    hi52 = float(look.max()) if len(look) else None
    lo52 = float(look.min()) if len(look) else None
    vs20 = round((c / ma20 - 1.0) * 100.0, 2) if ma20 and ma20 > 0 else None
    vs60 = round((c / ma60 - 1.0) * 100.0, 2) if ma60 and ma60 > 0 else None
    vs_hi = round((c / hi52 - 1.0) * 100.0, 2) if hi52 and hi52 > 0 else None
    vs_lo = round((c / lo52 - 1.0) * 100.0, 2) if lo52 and lo52 > 0 else None
    vol_ratio = None
    last_vol = None
    prev_vol = None
    if "volume" in idx.columns and len(idx) >= 1:
        vols = idx["volume"].astype(float)
        last_vol = float(vols.iloc[-1] or 0)
        if last_vol <= 0:
            # Yahoo ^TWII 最新一根量常是 0；拿 0 去除以昨量會變成「量縮 100%、量比 0.00」。
            last_vol = None
        else:
            avg20 = float(vols.tail(20).mean()) if len(vols) >= 5 else 0.0
            if avg20 > 0:
                vol_ratio = round(last_vol / avg20, 2)
            if len(vols) >= 2:
                prev_vol = float(vols.iloc[-2] or 0)
    open_px = high_px = low_px = None
    if "open" in idx.columns:
        try:
            open_px = float(idx["open"].iloc[-1] or 0) or None
            high_px = float(idx["high"].iloc[-1] or 0) or None
            low_px = float(idx["low"].iloc[-1] or 0) or None
        except (TypeError, ValueError, KeyError):
            open_px = high_px = low_px = None
    prev_close = float(closes.iloc[-2]) if len(closes) >= 2 else None
    amplitude = None
    spread = None
    if high_px and low_px and prev_close and prev_close > 0:
        spread = round(high_px - low_px, 2)
        amplitude = round((high_px - low_px) / prev_close * 100.0, 2)
    vol_chg_pct = None
    if last_vol is not None and prev_vol and prev_vol > 0:
        vol_chg_pct = round((last_vol / prev_vol - 1.0) * 100.0, 1)
    ytd = None
    if "date" in idx.columns:
        year = str(idx["date"].iloc[-1])[:4]
        yrows = idx[idx["date"].astype(str).str.startswith(year)]
        if not yrows.empty and float(yrows["close"].iloc[0] or 0) > 0:
            ytd = round((c / float(yrows["close"].iloc[0]) - 1.0) * 100.0, 2)
    chg1 = None
    if "pct_change" in idx.columns:
        try:
            chg1 = round(float(idx["pct_change"].iloc[-1]), 2)
        except (TypeError, ValueError):
            chg1 = None
    if chg1 is None:
        chg1 = _ret_n(closes, 1)
    return {
        "ma5": round(ma5, 1) if ma5 is not None else None,
        "chg1_pct": chg1,
        "chg10_pct": _ret_n(closes, 10),
        "chg20_pct": _ret_n(closes, 20),
        "chg60_pct": _ret_n(closes, 60),
        "ytd_pct": ytd,
        "vs_ma20_pct": vs20,
        "vs_ma60_pct": vs60,
        "high52": round(hi52, 1) if hi52 is not None else None,
        "low52": round(lo52, 1) if lo52 is not None else None,
        "vs_high52_pct": vs_hi,
        "vs_low52_pct": vs_lo,
        "volume": last_vol,
        "prev_volume": prev_vol,
        "vol_ratio": vol_ratio,
        "vol_chg_pct": vol_chg_pct,
        "open": round(open_px, 2) if open_px else None,
        "high": round(high_px, 2) if high_px else None,
        "low": round(low_px, 2) if low_px else None,
        "prev_close": round(prev_close, 2) if prev_close else None,
        "amplitude_pct": amplitude,
        "hl_spread": spread,
    }


def _sector_flow_breakdown(db_path: str, as_of: str) -> Dict[str, Any]:
    """當日產業買超／賣超前三 + 三大法人合計。表不存在或無列則空。"""
    empty: Dict[str, Any] = {
        "inflow": [],
        "outflow": [],
        "foreign_net": None,
        "trust_net": None,
        "dealer_net": None,
    }
    conn = sqlite3.connect(db_path)
    try:
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_sector_flow'"
        ).fetchone()
        if not has:
            return empty
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(daily_sector_flow)")}
        name_col = "industry" if "industry" in cols else ("sector" if "sector" in cols else None)
        if not name_col:
            return empty
        three = "COALESCE(foreign_net,0)+COALESCE(trust_net,0)+COALESCE(dealer_net,0)"
        rows = conn.execute(
            f"SELECT {name_col}, {three} FROM daily_sector_flow WHERE date=? ORDER BY 2 DESC",
            (as_of,),
        ).fetchall()
        ftd = conn.execute(
            "SELECT SUM(foreign_net), SUM(trust_net), SUM(dealer_net) FROM daily_sector_flow WHERE date=?",
            (as_of,),
        ).fetchone()
    except sqlite3.Error:
        return empty
    finally:
        conn.close()
    named = []
    for name, val in rows or []:
        try:
            named.append((str(name or "").strip() or "產業", float(val or 0)))
        except (TypeError, ValueError):
            continue
    inflow = [(n, v) for n, v in named if v > 0][:3]
    outflow = sorted([(n, v) for n, v in named if v < 0], key=lambda x: x[1])[:3]

    def _ftd(i: int) -> Optional[float]:
        if not ftd or ftd[i] is None:
            return None
        try:
            return float(ftd[i])
        except (TypeError, ValueError):
            return None

    return {
        "inflow": inflow,
        "outflow": outflow,
        "foreign_net": _ftd(0),
        "trust_net": _ftd(1),
        "dealer_net": _ftd(2),
    }


def _fmt_signed_pct(val: Optional[float]) -> str:
    if val is None:
        return "—"
    return f"{float(val):+.2f}%"


def _fmt_lots(val: Optional[float]) -> str:
    if val is None:
        return "—"
    return f"{float(val):+,.0f} 張"


def _format_chips_line(snap: Dict[str, Any]) -> str:
    return "\n".join(_format_chips_rows(snap))


def _format_chips_rows(snap: Dict[str, Any]) -> List[str]:
    from stock_links import html_named

    rows: List[str] = []
    for key, name in (("chips_foreign", "外資"), ("chips_trust", "投信"), ("chips_dealer", "自營")):
        val = snap.get(key)
        if val is None:
            continue
        rows.append(_page_kv(html_named(name), _page_b(f"{float(val):+,.0f}張")))
    return rows


def _ohlc_from_live_or_snap(snap: Dict[str, Any], live: Optional[Dict[str, Any]]) -> Dict[str, Optional[float]]:
    src = live or {}

    def _pick(*keys):
        for k in keys:
            try:
                v = float(src.get(k) or 0)
            except (TypeError, ValueError):
                v = 0.0
            if v > 0:
                return v
        for k in keys:
            try:
                v = float(snap.get(k) or 0)
            except (TypeError, ValueError):
                v = 0.0
            if v > 0:
                return v
        return None

    out = {
        "open": _pick("open"),
        "high": _pick("high"),
        "low": _pick("low"),
        "prev_close": _pick("yesterday_close", "prev_close"),
    }
    hi, lo, prev = out["high"], out["low"], out["prev_close"]
    out["hl_spread"] = round(hi - lo, 2) if hi and lo else snap.get("hl_spread")
    out["amplitude_pct"] = (
        round((hi - lo) / prev * 100.0, 2) if hi and lo and prev else snap.get("amplitude_pct")
    )
    return out


def _format_performance_lines(snap: Dict[str, Any], live: Optional[Dict[str, Any]] = None) -> List[str]:
    """只放會改判斷的欄：開高低、振幅、量對昨、距月線／年高。一欄一行。"""
    ohlc = _ohlc_from_live_or_snap(snap, live)
    lines: List[str] = []
    if ohlc.get("open"):
        lines.append(_page_kv("開盤", _page_b(f"{ohlc['open']:,.2f}")))
    if ohlc.get("high"):
        lines.append(_page_kv("最高", _page_b(f"{ohlc['high']:,.2f}")))
    if ohlc.get("low"):
        lines.append(_page_kv("最低", _page_b(f"{ohlc['low']:,.2f}")))
    if ohlc.get("prev_close"):
        lines.append(_page_kv("昨收", _page_b(f"{ohlc['prev_close']:,.2f}")))

    def _finite(v) -> bool:
        try:
            x = float(v)
        except (TypeError, ValueError):
            return False
        return x == x

    amp = ohlc.get("amplitude_pct")
    spread = ohlc.get("hl_spread")
    if _finite(amp):
        lines.append(_page_kv("振幅", _page_b(f"{float(amp):.2f}%")))
    if _finite(spread):
        lines.append(_page_kv("高低差", _page_b(f"{float(spread):,.2f}")))
    vol_chg = snap.get("vol_chg_pct")
    if vol_chg is not None:
        tag = "量增" if vol_chg > 0 else ("量縮" if vol_chg < 0 else "量平")
        lines.append(_page_kv(tag, _page_b(f"{abs(vol_chg):.1f}%")))
    vol_r = snap.get("vol_ratio")
    if vol_r is not None:
        lines.append(_page_kv("量比", _page_b(f"{float(vol_r):.2f}")))
    if "volume" in snap:
        last_vol = snap.get("volume")
        try:
            lots = float(last_vol) if last_vol is not None else 0.0
        except (TypeError, ValueError):
            lots = 0.0
        if lots > 0:
            vol_s = f"{lots / 10000.0:.1f}萬張" if lots >= 10000 else f"{lots:,.0f}張"
            lines.append(_page_kv("全日量", _page_b(vol_s)))
        else:
            lines.append(_page_kv("全日量", "量未齊"))
    vs20 = snap.get("vs_ma20_pct")
    if vs20 is not None:
        lines.append(_page_kv("距月線", _page_b(_fmt_signed_pct(vs20))))
    vs_hi = snap.get("vs_high52_pct")
    if vs_hi is not None:
        lines.append(_page_kv("距年高", _page_b(_fmt_signed_pct(vs_hi))))
    return lines or ["—"]


def _sector_short(name: str) -> str:
    try:
        from money_flow import _sector_short_name

        return _sector_short_name(name)
    except Exception:
        s = str(name or "").strip()
        return s[:-1] if s.endswith("業") and len(s) > 2 else (s or "產業")


def _market_read_note(snap: Dict[str, Any]) -> str:
    """燈號底下的短句。同一批數字，句號切開，不要用分號拆成孤行。"""
    bits: List[str] = []
    vs20 = snap.get("vs_ma20_pct")
    vs60 = snap.get("vs_ma60_pct")
    chg5 = snap.get("chg5_pct")
    vs_hi = snap.get("vs_high52_pct")
    vol_r = snap.get("vol_ratio")
    breadth = snap.get("breadth_above_ma20")
    if vs20 is not None:
        if vs20 >= 1.0:
            bits.append(f"月線上 {vs20:.1f}%")
        elif vs20 <= -1.0:
            bits.append(f"月線下 {abs(vs20):.1f}%")
        else:
            bits.append("貼著月線")
    if vs60 is not None:
        bits.append("季線上" if vs60 >= 0 else "季線下")
    if chg5 is not None:
        bits.append(f"近5日 {chg5:+.1f}%")
    if vs_hi is not None:
        bits.append(f"離年高 {abs(vs_hi):.1f}%")
    if vol_r is not None:
        bits.append(f"量是平常的 {float(vol_r):.2f} 倍")
    if breadth is not None and float(breadth) > 0:
        bits.append(f"個股站上月線 {float(breadth):.0f}%")
    if not bits:
        return ""
    return "。".join(bits) + "。"


_REGIME_PLUS_PLAIN: Dict[str, str] = {
    "trend_up": "還在往上",
    "多頭延伸": "還在往上",
    "trend_up_late": "漲多了",
    "多頭末端": "漲多了",
    "range": "箱裡來回",
    "箱型震盪": "箱裡來回",
    "trend_down": "還在往下",
    "空頭延伸": "還在往下",
    "down_exhaust": "跌勢變弱",
    "空頭衰竭": "跌勢變弱",
    "repair": "跌完在修",
    "跌後修復": "跌完在修",
}


def _falling_risk_lamp_word(score: int) -> str:
    if score >= 60:
        return "紅燈"
    if score >= 35:
        return "黃燈"
    return "綠燈"


def _falling_risk_face(score: int) -> str:
    """話筒：0–100 分，100 最危險。黃燈＝中等，紅燈＝偏高，綠燈＝偏低。"""
    s = int(score or 0)
    if s >= 60:
        level = "偏高"
    elif s >= 35:
        level = "中等"
    else:
        level = "偏低"
    return f"往下跌的風險{level}，{s} 分，100 分最危險。"


def _fmt_official_pct(val: Any) -> str:
    try:
        return f"{float(val):+.2f}%"
    except (TypeError, ValueError):
        return ""


def _us_cash_washout(us: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """同一按已接到的美股現金。血洗才改開頭三行；沒有官方％就不改、不編分數。"""
    if not isinstance(us, dict) or us.get("_press_miss") or us.get("_fallback"):
        return None
    if not _us_has_nums(us):
        return None
    from us_overnight import classify_us_regime, effective_sox_pct

    regime = str(us.get("regime") or "") or classify_us_regime(us)
    if regime in ("", "unknown"):
        regime = classify_us_regime(us)
    ixic = us.get("ixic_pct")
    sox = effective_sox_pct(us)
    dji = us.get("dji_pct")
    spx = us.get("spx_pct")

    def _f(v: Any) -> Optional[float]:
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    ixic_n, sox_n = _f(ixic), _f(sox)
    blood = regime == "risk_off"
    if ixic_n is not None and ixic_n <= -1.5:
        blood = True
    if sox_n is not None and sox_n <= -2.0:
        blood = True
    if not blood:
        return None
    bits: List[str] = []
    for name, raw in (("道瓊", dji), ("標普", spx), ("那斯達克", ixic), ("費半", sox)):
        pct = _fmt_official_pct(raw)
        if pct:
            bits.append(f"{name} {pct}")
    if not bits:
        return None
    red = regime == "risk_off" or (ixic_n is not None and ixic_n <= -2.0) or (
        sox_n is not None and sox_n <= -3.0
    )
    return {"light": "🔴" if red else "🟡", "facts": "、".join(bits)}


_WASH_DROP_SNIPS = ("市場不怕", "害怕已經緩下來", "沒特別變化")


def _drop_fear_lines_that_fight_us_drop(lines: List[str]) -> List[str]:
    """美股收盤已是大跌時，拿掉「不怕／害怕緩下來」這種相反句。"""
    from tg_layout import _html_plain

    kept: List[str] = []
    for ln in lines or []:
        plain = _html_plain(str(ln))
        if any(snip in plain for snip in _WASH_DROP_SNIPS):
            continue
        kept.append(ln)
    return kept


def _washout_copy_lines(wash: Dict[str, Any]) -> List[str]:
    """一段：官方％只出現一次，下一台股交易日不是平穩多頭日。"""
    light = str(wash.get("light") or "")
    parts = [p.strip() for p in str(wash.get("facts") or "").split("、") if p.strip()]
    lines = [f"{light} {_page_b('美股收盤大跌。')}".strip()]
    if parts:
        mid = len(parts) if len(parts) <= 2 else (len(parts) + 1) // 2
        lines.append(_page_b("、".join(parts[:mid]) + "。"))
        if mid < len(parts):
            lines.append(_page_b("、".join(parts[mid:]) + "。"))
    lines.append(_page_b("外圍大跌＝偏逆風觀察。"))
    return lines


def _cnn_fear_lines(us: Optional[Dict[str, Any]]) -> List[str]:
    """跟恐慌指數同一塊。只印 CNN 接到的讀數與檔位。"""
    raw = (us or {}).get("cnn_fear")
    if not isinstance(raw, dict):
        return []
    face = str(raw.get("face") or "").strip()
    band = str(raw.get("band") or "").strip()
    if not face or not band:
        return []
    return [_page_kv("恐懼貪婪", f"{_page_b(face)}　{band}")]


def _page_regime_lines(snap: Dict[str, Any], us: Optional[Dict[str, Any]] = None) -> List[str]:
    """大盤頁燈號：貼在環境觀察後。台股結構分只用 snap；美股現金血洗時開頭改看那組官方％。"""
    wash = _us_cash_washout(us)
    if wash:
        return _washout_copy_lines(wash)
    regime = str(snap.get("regime") or "")
    regime_lab = str(snap.get("regime_label") or "—")
    if regime == "neutral" or regime_lab == "區間震盪":
        regime_lab = f"{regime_lab}，沒有單邊" if regime_lab and regime_lab != "—" else "沒有單邊"
    plus_key = str(snap.get("regime_plus") or "")
    plus_lab = str(snap.get("regime_plus_label") or "")
    short = _REGIME_PLUS_PLAIN.get(plus_key) or _REGIME_PLUS_PLAIN.get(plus_lab) or ""
    if not short:
        short = plus_lab if plus_lab and not plus_lab.isascii() else "—"
    score = int(snap.get("falling_risk") or 0)
    return [
        _page_kv(
            "大方向",
            f"{_regime_traffic_light(regime)} {_page_b(regime_lab)}",
        ),
        _page_kv(
            "短線",
            f"{_regime_plus_traffic_light(plus_key)} {_page_b(short)}",
        ),
        _page_kv(
            "下跌風險",
            f"{_falling_risk_light(score)} {_page_b(_falling_risk_face(score))}",
        ),
    ]


def _night_vs_day_pct(snap: Dict[str, Any]) -> Optional[float]:
    night = snap.get("futures_night") or {}
    day = snap.get("futures") or {}
    nc = float(night.get("close") or 0)
    dc = float(day.get("close") or 0)
    if nc <= 0 or dc <= 0:
        return None
    return (nc - dc) / dc * 100.0


def _outlook_action_plain(
    *,
    us_regime: str,
    night_vs_day: Optional[float],
    tw_regime: str,
    falling_risk: int,
    vs_ma20: Optional[float],
    ixic_pct: Optional[float],
) -> str:
    """一句話：今天該不該積極。沒數字的條件就跳過，不編故事。"""
    us = str(us_regime or "unknown")
    tw = str(tw_regime or "neutral")
    fr = int(falling_risk or 0)
    night_weak = night_vs_day is not None and night_vs_day <= -0.25
    night_firm = night_vs_day is not None and night_vs_day >= 0.15
    us_down = ixic_pct is not None and float(ixic_pct) <= -0.6
    us_up = ixic_pct is not None and float(ixic_pct) >= 0.6

    if us == "risk_off" or tw == "bear" or fr >= 60:
        return "逆風，佈局先等、當沖不要硬沖。"
    if us_down and night_firm:
        return "美股弱、台指期夜盤沒跟崩。今天別追高；進場仍只認已過閘買訊。"
    if us == "caution" or fr >= 35:
        return "偏空觀察。進場仍只認已過閘買訊，別追高。"
    if us_up and night_firm:
        return "隔夜偏多觀察。進場仍只認已過閘買訊，不要追已經噴的。"
    if vs_ma20 is not None and float(vs_ma20) < -1.0:
        return "加權還在月線下。進場仍只認已過閘買訊，別追高。"
    if night_weak:
        return "台指期夜盤比日盤便宜。進場仍只認已過閘買訊，別追高。"
    return "進場仍只認已過閘買訊，別追高。"


def _outlook_wrap(text: str, *, width: int = 40) -> List[str]:
    """第一則白話折行：手機寬，不要拆成一欄一行。"""
    from tg_layout import wrap_cjk_lines

    raw = str(text or "").strip()
    if not raw:
        return []
    return wrap_cjk_lines(raw, width, unit="disp") or [raw]


def _outlook_b(text: str) -> str:
    from tg_layout import html_face

    return html_face(text)


_OUTLOOK_ACTION_BOLD = (
    "今天別追電子高檔",
    "台股今天休市",
    "不要追已經噴的",
    "當沖不要硬沖",
    "台指期夜盤比日盤便宜",
    "夜盤比日盤便宜",
    "進場仍只認已過閘買訊",
    "隔夜偏多觀察",
    "偏空觀察",
    "剛離零",
    "黃金買點",  # 舊臉別名仍可粗體
    "紅箭確認",
    "還在零",
    "佈局先等",
    "今天別追高",
    "別追高",
    "逆風",
    "偏空",
    "偏多",
)


def _outlook_embolden(plain: str, phrases: Tuple[str, ...] = _OUTLOOK_ACTION_BOLD) -> str:
    """先折行再套橘字，避免 <code> 被算進行寬、也避免標籤被折斷。"""
    from tg_layout import html_escape

    raw = str(plain or "")
    if not raw:
        return ""
    ordered = tuple(sorted((p for p in phrases if p), key=len, reverse=True))
    i = 0
    n = len(raw)
    out: List[str] = []
    while i < n:
        hit = next((p for p in ordered if raw.startswith(p, i)), None)
        if hit:
            out.append(_outlook_b(hit))
            i += len(hit)
            continue
        nxt = n
        for p in ordered:
            j = raw.find(p, i)
            if j != -1:
                nxt = min(nxt, j)
        out.append(html_escape(raw[i:nxt]))
        i = nxt
    return "".join(out)


def _outlook_night_plain_lines(
    night: Dict[str, Any],
    day: Optional[Dict[str, Any]] = None,
    *,
    spot_close: float = 0.0,
    label: str = "台指期夜盤",
) -> List[str]:
    """台指期夜盤只寫收盤與相對日盤／現貨；到期月、開高低留給大盤專頁。"""
    if not night or not night.get("close"):
        return []
    from stock_links import html_named

    close = float(night["close"])
    lines = [_outlook_kv(html_named(label), _outlook_b(f"{close:,.0f}"))]
    extra: List[str] = []
    day_close = float((day or {}).get("close") or 0)
    if day_close > 0:
        diff = (close - day_close) / day_close * 100.0
        mag = abs(diff)
        side = "貴" if diff >= 0 else "便宜"
        extra.append(
            _outlook_kv(f"比日盤收{side}", _outlook_b(f"{mag:.2f}%"))
        )
    if spot_close > 0:
        diff = (close - spot_close) / spot_close * 100.0
        mag = abs(diff)
        side = "貴" if diff >= 0 else "便宜"
        extra.append(_outlook_kv(f"比現貨{side}", _outlook_b(f"{mag:.2f}%")))
    lines.extend(extra)
    return lines


def _outlook_tx_foreign_lines(
    db_path: str,
    as_of: str,
    snap: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """外資台指期未平倉買多／買空口。沒官方列就整段省略。"""
    info = None
    if isinstance(snap, dict):
        raw = snap.get("tx_foreign_oi")
        if isinstance(raw, dict) and raw.get("oi_long") is not None and raw.get("oi_short") is not None:
            info = raw
    if info is None:
        try:
            info = load_futures_tx_foreign_oi(db_path, as_of)
        except Exception:
            info = None
    if not info:
        return []
    try:
        oi_long = int(info.get("oi_long"))
        oi_short = int(info.get("oi_short"))
    except (TypeError, ValueError):
        return []
    d = _norm_ymd(info.get("date") or "")
    ref = _norm_ymd(as_of or "")
    from stock_links import html_named

    # 標題一行，買多／買空兩字標對齊（單位「口」跟數字同一格）
    out = [
        html_named("外資台指期"),
        _outlook_kv("買多", _outlook_b(f"{oi_long:,}口"), width=4),
        _outlook_kv("買空", _outlook_b(f"{oi_short:,}口"), width=4),
    ]
    if d and ref and d != ref:
        from trading_calendar import format_trading_date_zh

        out.append(_outlook_kv("資料", format_trading_date_zh(d), width=4))
    return out


def _outlook_flow_plain_lines(
    db_path: str,
    as_of: str,
    *,
    flow_maps: Optional[Dict[str, Any]] = None,
    rotated_names: Optional[List[str]] = None,
) -> List[str]:
    """資金只寫剛到／輪出產業名；領買張數留給個股「剛輪到」標記。"""
    maps = flow_maps
    if maps is None:
        try:
            from money_flow import sector_flow_maps

            if db_path and db_path != ":memory:" and as_of:
                maps = sector_flow_maps(db_path, str(as_of).replace("-", ""))
        except Exception:
            maps = None
    maps = maps or {}
    try:
        from money_flow import _sector_short_name
    except Exception:
        def _sector_short_name(industry: str) -> str:
            s = str(industry or "").strip()
            return s[:-1] if s.endswith("業") and len(s) > 2 else (s or "產業")

    just = maps.get("just_rotated") or {}
    just_rows = list(maps.get("just_rotated_rows") or [])
    if not just_rows and just:
        by_ind = {str(r.get("industry") or ""): r for r in (maps.get("inflow_rows") or [])}
        just_rows = [by_ind[k] for k in just if k in by_ind]
    just_names = [
        _sector_short_name(str(r.get("industry") or ""))
        for r in just_rows
        if str(r.get("industry") or "").strip()
    ]
    if not just_names:
        just_names = [str(n).strip() for n in (rotated_names or []) if str(n).strip()][:3]
    outflow_names = [
        _sector_short_name(str(r.get("industry") or ""))
        for r in list(maps.get("outflow_rows") or [])[:3]
        if str(r.get("industry") or "").strip()
    ]
    if not just_names and not outflow_names:
        return []
    lines = [_TG_SECTION]
    if just_names:
        chunk = "剛到　" + "、".join(just_names[:3])
        lines.extend(_outlook_embolden(ln, tuple(just_names[:3])) for ln in _outlook_wrap(chunk))
    if outflow_names:
        chunk = "輪出　" + "、".join(outflow_names[:3])
        lines.extend(_outlook_embolden(ln, tuple(outflow_names[:3])) for ln in _outlook_wrap(chunk))
    return lines


def _resolve_outer_snap(
    us: Optional[Dict[str, Any]], outer_snap: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """外圍：呼叫方有給就用；否則吃美股快取欄。測不打 Yahoo。沒真數就空。"""
    from us_overnight import _OUTER_KEYS

    merged: Dict[str, Any] = {}
    if isinstance(outer_snap, dict):
        for k in _OUTER_KEYS:
            if outer_snap.get(k) is not None:
                merged[k] = outer_snap[k]
        return merged
    for src in (us,):
        if not isinstance(src, dict):
            continue
        for k in _OUTER_KEYS:
            if merged.get(k) is None and src.get(k) is not None:
                merged[k] = src[k]
    if os.getenv("PYTEST_CURRENT_TEST"):
        return merged
    try:
        from us_overnight import fetch_outer_tape

        extra = fetch_outer_tape() or {}
        for k in _OUTER_KEYS:
            if merged.get(k) is None and extra.get(k) is not None:
                merged[k] = extra[k]
    except Exception:
        logger.debug("外圍原油／匯率讀不到", exc_info=True)
    return merged


def _outlook_outer_lines(outer: Optional[Dict[str, Any]]) -> List[str]:
    from us_overnight import outer_rows
    from stock_links import html_named

    lines: List[str] = []
    for lab, val in outer_rows(outer):
        lines.append(_outlook_kv(html_named(lab), _outlook_b(val)))
    return lines


def _page_outer_lines(outer: Optional[Dict[str, Any]]) -> List[str]:
    from us_overnight import outer_rows

    rows = outer_rows(outer)
    if not rows:
        return []
    lines = ["", _TG_SECTION, "<b>外圍</b>"]
    for lab, val in rows:
        from stock_links import html_named

        lines.append(_page_kv(html_named(lab), _page_b(val)))
    return lines


def format_screen_market_outlook_html(
    db_path: str,
    as_of: Optional[str] = None,
    *,
    snap: Optional[Dict[str, Any]] = None,
    us_snap: Optional[Dict[str, Any]] = None,
    outer_snap: Optional[Dict[str, Any]] = None,
    rotated_names: Optional[List[str]] = None,
    flow_maps: Optional[Dict[str, Any]] = None,
    now: Optional[datetime] = None,
) -> str:
    """海選／早報第一則：美股＋台股＋夜盤白話總覽。沒真數就整則省略。"""
    from stock_links import html_named
    from tg_layout import headline_lines, html_escape
    from trading_calendar import format_trading_date_zh, taipei_calendar_ymd

    if snap is None:
        try:
            snap = analyze_taiwan_market(db_path, as_of, db_only=True, page_light=True)
        except Exception:
            snap = {"ok": False}
    snap = snap or {}
    ref = str(snap.get("as_of") or as_of or "")
    us, us_fresh = _resolve_us_for_display(db_path, ref, us_snap)
    us_ok = _us_has_nums(us)
    if not snap.get("ok") and not us_ok:
        return ""

    from us_overnight import (
        _fmt_vix,
        _session_label,
        electronics_night_side,
        format_quote_move,
        format_us_lead_line,
    )

    holiday_lines: List[str] = []
    try:
        from us_holidays import closed_us_session, holiday_banner_lines

        holiday_lines = holiday_banner_lines(closed_us_session(now, db_path))
    except Exception:
        holiday_lines = []
    tw_banner: List[str] = []
    tw_closed = None
    try:
        from tw_holidays import closed_tw_session
        from tw_holidays import holiday_banner_lines as tw_holiday_banner_lines

        tw_closed = closed_tw_session(now, db_path)
        tw_banner = tw_holiday_banner_lines(tw_closed)
    except Exception:
        tw_closed = None
        tw_banner = []

    # 動作句只用新鮮美股；過舊快取不准影響「今天怎麼看」。
    us_regime = str(us.get("regime") or "unknown") if us_fresh else "unknown"
    ixic = us.get("ixic_pct") if us_fresh else None
    night_vs = _night_vs_day_pct(snap) if snap.get("ok") else None
    vs20 = snap.get("vs_ma20_pct") if snap.get("ok") else None
    action = _outlook_action_plain(
        us_regime=us_regime,
        night_vs_day=night_vs,
        tw_regime=str(snap.get("regime") or "neutral"),
        falling_risk=int(snap.get("falling_risk") or 0),
        vs_ma20=float(vs20) if vs20 is not None else None,
        ixic_pct=float(ixic) if ixic is not None else None,
    )
    if tw_closed:
        action = "台股今天休市；下面是上一收盤，不是今天會開盤。"
    as_of_ymd = str(ref or "").replace("-", "")[:8]
    today_ymd = taipei_calendar_ymd(now)
    title_bits = [
        f"<b>WayneBot 海選</b>　{html_escape(format_trading_date_zh(today_ymd))}"
        if today_ymd
        else "<b>WayneBot 海選</b>"
    ]
    if as_of_ymd and as_of_ymd != today_ymd:
        title_bits.append(
            f"台股上一收盤　{html_escape(format_trading_date_zh(as_of_ymd))}"
        )
    head = headline_lines(*title_bits, "＝＝大盤狀況＝＝")
    body: List[str] = []
    body.extend(html_escape(x) for x in tw_banner)
    body.extend(html_escape(x) for x in holiday_lines)
    body.extend(_outlook_embolden(x) for x in _outlook_wrap(action))
    if snap.get("ok"):
        close = snap.get("close")
        chg1 = snap.get("chg1_pct")
        if close:
            body.append(
                _outlook_kv(
                    html_named("加權收盤"),
                    _outlook_b(f"{float(close):,.2f}"),
                )
            )
        pct_bits: List[str] = []
        if chg1 is not None:
            pct_bits.append(_outlook_b(_fmt_signed_pct(chg1)))
        if vs20 is not None:
            vs = float(vs20)
            if vs >= 1.0:
                pct_bits.append(_outlook_b("月線上"))
            elif vs <= -1.0:
                pct_bits.append(_outlook_b("月線下"))
            else:
                pct_bits.append("貼著月線")
        if pct_bits:
            body.append("　".join(pct_bits))
    if us_ok and not us_fresh:
        # 與大盤鈕同一官方快取、同一新鮮度閘：過舊不准當現況％。
        body.append(html_escape("美股收盤尚未接到"))
        stop_s = _us_stop_label(us)
        if stop_s and stop_s != "—":
            body.append(_outlook_kv("資料停在", html_escape(stop_s)))
    elif us_fresh:
        us_label = _us_face_short(us)
        body.append(_outlook_kv("美股", _outlook_b(us_label), width=4))
        sess = _session_label(us)
        if sess and sess != "—":
            body.append(_outlook_kv("美股交易日", html_escape(sess)))
        # 收盤四大：與大盤同一 `cash_index_moves`／`_us_cash_close_lines`。
        body.extend(_us_cash_close_lines(us, style="outlook"))
        if us.get("vix") is not None:
            vix_s = _fmt_vix(us)
            if "　" in vix_s:
                num, mood = vix_s.rsplit("　", 1)
                body.append(
                    _outlook_kv(
                        html_named("恐慌指數"),
                        f"{_outlook_b(num)}　{html_escape(mood)}",
                    )
                )
            else:
                body.append(
                    _outlook_kv(html_named("恐慌指數"), _outlook_b(vix_s))
                )
        tsm_move = format_quote_move(us, "tsm_pct", "tsm_chg")
        if us.get("tsm_pct") is not None:
            body.append(
                _outlook_kv(html_named("台積美股"), _outlook_b(tsm_move))
            )
        lead = format_us_lead_line(us)
        lead_name = str(us.get("us_lead_name") or "").strip()
        if lead and lead_name:
            body.append(lead.replace(lead_name, _outlook_b(lead_name), 1))
        elif lead:
            body.append(html_escape(lead))
    body.extend(
        _outlook_night_plain_lines(
            snap.get("futures_night") or {},
            snap.get("futures"),
            spot_close=float(snap.get("close") or 0),
        )
    )
    te_night_lines = _outlook_night_plain_lines(
        snap.get("futures_te_night") or {},
        snap.get("futures_te"),
        spot_close=0.0,
        label="電子期夜盤",
    )
    body.extend(te_night_lines)
    # 外圍油匯：過舊美股列不准當現況；有給 outer_snap／可即時補再上。
    body.extend(_outlook_outer_lines(_resolve_outer_snap(us if us_fresh else {}, outer_snap)))
    body.extend(_outlook_tx_foreign_lines(db_path, ref, snap))
    flow_lines = _outlook_flow_plain_lines(
        db_path, ref, flow_maps=flow_maps, rotated_names=rotated_names
    )
    body.extend(flow_lines)
    flow_blob = "".join(flow_lines)
    if (
        us_fresh
        and electronics_night_side(us) == "跌"
        and any(k in flow_blob for k in ("半導體", "電子零組件", "電子"))
        and "剛到" in flow_blob
    ):
        body.extend(
            _outlook_embolden(x)
            for x in _outlook_wrap("昨天剛輪到、隔夜費半跌，今天別追電子高檔。")
        )
    return head + "\n" + "\n".join(body)


def _brief_note_tail(note: str) -> str:
    """盤勢標題已寫過，附註只留白話尾句。"""
    raw = str(note or "").strip()
    if not raw:
        return ""
    if raw.startswith("盤勢"):
        bits = [b for b in raw.split("　") if b and not b.startswith("盤勢")]
        return bits[-1] if bits else ""
    return raw


def _falling_risk_level_word(score: int) -> str:
    if score >= 60:
        return "高"
    if score >= 35:
        return "中"
    return "低"


def _brief_state_explain_lines(snap: Dict[str, Any]) -> List[str]:
    """虛線分隔的對照說明：欄位意思＋為何現在是這狀態，供核對。"""
    from tg_layout import pack_phone_bits, wrap_phone_html_lines

    fr = int(snap.get("falling_risk") or 0)
    fr_lv = _falling_risk_level_word(fr)
    regime_lab = str(snap.get("regime_label") or "—")
    plus_lab = str(snap.get("regime_plus_label") or "—")
    zone_lab = _risk_zone_label(snap.get("risk_zone"))
    action = _brief_note_tail(market_screening_note(snap))
    # 不准把 score 包裝成「把握／信心%」機率（§3）
    why = (
        f"現在＝{_page_b(regime_lab)}底下的{_page_b(plus_lab)}"
        f"；風險{_page_b(fr_lv)}{_page_b(str(fr))}；{_page_b(zone_lab)}。"
    )
    lines = [
        "<b>對照說明</b>",
        *pack_phone_bits("盤勢＝整體方向", "細分＝細狀態"),
        *pack_phone_bits("風險＝下跌風險分", "高檔區＝相對高低"),
        *wrap_phone_html_lines(why),
        "燈＝綠可操作／黃觀察／紅偏空。",
    ]
    if action:
        lines.extend(wrap_phone_html_lines(action))
    return lines


def format_taiwan_market_brief_html(
    db_path: str,
    as_of: Optional[str] = None,
    *,
    for_morning: bool = False,
) -> str:
    """加權研究全文；for_morning=True 時早報精簡（收／日漲跌／距月線＋最細夜盤）。

    早報砍「對照說明」、隔日回測表、均線包、廣度等；夜盤開高低／口數仍留。
    大盤鈕／盤後附註仍走完整版。
    """
    from tg_layout import join_dashed, pack_phone_bits, wrap_phone_html_lines

    snap = analyze_taiwan_market(db_path, as_of)
    if not snap.get("ok"):
        return ""
    night_lines = [
        *wrap_phone_html_lines(
            _format_futures_night_line(
                snap.get("futures_night") or {},
                snap.get("futures"),
                spot_close=float(snap.get("close") or 0),
            )
            or ""
        ),
        *wrap_phone_html_lines(
            _format_futures_night_line(
                snap.get("futures_te_night") or {},
                snap.get("futures_te"),
                spot_close=0.0,
                label="電子期夜盤",
            )
            or ""
        ),
    ]
    if for_morning:
        # Option B 文字①：加權收＋日漲跌＋距月線＋最仔細夜盤一版
        nums = [
            "＝＝台灣加權指數研究＝＝",
            f"{_brief_lab('收盤')}　{_page_b(snap['close'])}",
            *pack_phone_bits(
                f"{_brief_lab('日')}　{_page_b(_fmt_signed_pct(snap.get('chg1_pct')))}",
                f"{_brief_lab('距月線')}　{_page_b(_fmt_signed_pct(snap.get('vs_ma20_pct')))}",
            ),
            *night_lines,
        ]
        return "\n".join(x for x in nums if x)
    fr_light = _falling_risk_light(int(snap.get("falling_risk") or 0))
    nums = [
        "＝＝台灣加權指數研究＝＝",
        f"{_brief_lab('收盤')}　{_page_b(snap['close'])}",
        *pack_phone_bits(
            f"{_brief_lab('5日均')}　{_page_b(snap.get('ma5') or snap['ma20'])}",
            f"{_brief_lab('月線')}　{_page_b(snap['ma20'])}",
            f"{_brief_lab('季線')}　{_page_b(snap['ma60'])}",
        ),
        *pack_phone_bits(
            f"{_brief_lab('日')}　{_page_b(_fmt_signed_pct(snap.get('chg1_pct')))}",
            # 不准巢狀 f'…get('x')…'：3.11 語法炸（Render 原生／舊快取會擋 import）
            f"{_brief_lab('5日')}　{_page_b(_fmt_signed_pct(snap.get('chg5_pct')))}",
            f"{_brief_lab('20日')}　{_page_b(_fmt_signed_pct(snap.get('chg20_pct')))}",
        ),
        *pack_phone_bits(
            f"{_brief_lab('距月線')}　{_page_b(_fmt_signed_pct(snap.get('vs_ma20_pct')))}",
            f"{_brief_lab('距年高')}　{_page_b(_fmt_signed_pct(snap.get('vs_high52_pct')))}",
        ),
        *wrap_phone_html_lines(_format_futures_line(snap) or ""),
        *night_lines,
        _brief_lab("站上月線", kind="mi")
        + "　"
        + _page_b(f"{float(snap['breadth_above_ma20']):.1f}%")
        + "（"
        + _page_b(str(snap["sample_n"]))
        + "檔）",
        *(
            [_brief_lab("產業法人", kind="t86") + "　" + _page_b(f"{float(snap['sector_flow_net']):+,.0f}張")]
            if snap.get("sector_flow_net") is not None
            else []
        ),
    ]
    # 狀態列只留位階判斷；姿態白話進虛線「對照說明」欄，方便核對。
    regime = [
        f"{_brief_lab('盤勢')}　{_page_b(snap['regime_label'])}",
        f"{_brief_lab('細分盤勢')}　{_regime_plus_traffic_light(snap.get('regime_plus'))} {_page_b(snap.get('regime_plus_label', '—'))}",
        f"{_brief_lab('下跌風險')}　{fr_light} {_page_b(_falling_risk_face(int(snap.get('falling_risk') or 0)))}",
        f"{_brief_lab('高檔區')}　{_risk_zone_label(snap.get('risk_zone'))}",
    ]
    explain = _brief_state_explain_lines(snap)
    blocks = [
        "\n".join(x for x in nums if x),
        "\n".join(x for x in regime if x),
        "\n".join(x for x in explain if x),
    ]
    bt = snap.get("backtest") or []
    cur = snap.get("regime")
    hits = [b for b in bt if b.get("regime") == cur and b.get("n", 0) >= 5]
    if hits:
        bt_lines = [_brief_lab("同一盤勢隔日")]
        for b in hits[:3]:
            # 不准巢狀 f'{b['x']}'：舊 Render 3.11／誤設版本會擋整個模組 import
            next_pct = f"{b['avg_next_pct']:+.1f}%"
            bt_lines.append(
                f"{_market_bucket_face(b['bucket'])}　隔日{_page_b(next_pct)}（勝{b['hit_rate']:.0%}）"
            )
        blocks.append("\n".join(bt_lines))
    bt_rp = snap.get("backtest_regime_plus") or []
    cur_rp = snap.get("regime_plus")
    hits_rp = [b for b in bt_rp if b.get("regime_plus") == cur_rp and b.get("n", 0) >= 3]
    if hits_rp:
        rp_lines = [_brief_lab("同一細分盤勢隔日")]
        for b in hits_rp[:3]:
            next_pct = f"{b['avg_next_pct']:+.1f}%"
            rp_lines.append(
                f"{_market_bucket_face(b['bucket'])}　隔日{_page_b(next_pct)}（勝{b['hit_rate']:.0%}）"
            )
        blocks.append("\n".join(rp_lines))
    return join_dashed(*blocks)


def format_taiwan_market_page_html(
    db_path: str,
    as_of: Optional[str] = None,
    *,
    live: Optional[Dict[str, Any]] = None,
    snap: Optional[Dict[str, Any]] = None,
    outer_snap: Optional[Dict[str, Any]] = None,
    now: Optional[datetime] = None,
    us_snap: Optional[Dict[str, Any]] = None,
) -> str:
    """Telegram「大盤」專頁：只讀庫內；基準日與海選／資金同一套完整收盤。"""
    from tg_layout import html_escape

    ref_hint = resolve_market_as_of(db_path, as_of)
    if snap is None:
        snap = analyze_taiwan_market(db_path, ref_hint, db_only=True, page_light=True)
    if not snap.get("ok"):
        logger.error("大盤頁：index_daily 無法解析基準日 db=%s hint=%s", db_path, ref_hint)
        return (
            "<b>📊 台股大盤</b>\n"
            "指數資料讀取異常，已記錄；系統會在下一輪盤後融合自動修復。"
        )
    ref = str(snap.get("as_of") or ref_hint)
    day_pct = _index_day_change(db_path, ref)
    live_px = float((live or {}).get("close") or 0)
    tw_banner: List[str] = []
    try:
        from tw_holidays import closed_tw_session, holiday_banner_lines

        tw_closed = closed_tw_session(now, db_path)
        bits = [html_escape(x) for x in holiday_banner_lines(tw_closed)]
        tw_banner = ["　".join(bits)] if bits else []
        if tw_closed:
            live_px = 0.0
    except Exception:
        tw_closed = None
        tw_banner = []
    show_px = live_px if live_px > 0 else float(snap.get("close") or 0)
    show_pct = float((live or {}).get("pct_change") or day_pct or snap.get("chg1_pct") or 0)
    clock = str((live or {}).get("update_time") or "")[:5]
    ref8 = str(ref).replace("-", "")[:8]
    try:
        from config import taipei_now
        from trading_calendar import (
            format_trading_date_zh,
            speak_when_for_press,
            tw_cash_session_open,
            tw_post_cash_pre_fuse,
        )

        press_now = now or taipei_now()
        speak_when = speak_when_for_press(press_now)
        cash_open = tw_cash_session_open(press_now)
        post_pre_fuse = tw_post_cash_pre_fuse(press_now)
        ref_zh = format_trading_date_zh(ref8) or (
            f"{ref8[:4]}/{ref8[4:6]}/{ref8[6:8]}" if len(ref8) == 8 else str(ref)
        )
    except Exception:
        press_now = now
        speak_when = "pre"
        cash_open = False
        post_pre_fuse = False
        ref_zh = f"{ref8[:4]}/{ref8[4:6]}/{ref8[6:8]}" if len(ref8) == 8 else str(ref)
    # 時段用詞依按下台北時；不准已收還因 live_px 殘價寫「盤中」。
    if tw_banner:
        as_of_note = _page_kv("截至", f"{_page_b(ref_zh)}　休市上一收")
        extra_note = ""
    elif cash_open and live_px > 0:
        # 完整日基準 ≠ 盤中現價日：不准寫成「截至舊日　盤中」讓人以為指數也停在舊日。
        as_of_note = _page_kv("環境截至", f"{_page_b(ref_zh)}（完整日）")
        extra_note = "下方加權現價＝盤中；漲跌家數／法人／廣度仍依庫內最近完整日"
    elif post_pre_fuse:
        as_of_note = _page_kv("截至", f"{_page_b(ref_zh)}　已收盤")
        extra_note = (
            "加權行情可已用今日收；環境／法人／漲跌家數常仍截至上一完整日"
            "（約 16:30 盤後匯入後換今日）。不是當下盤後定稿。"
        )
    else:
        as_of_note = _page_kv("截至", f"{_page_b(ref_zh)}　官方收")
        extra_note = ""
    # 中等密度・結論置頂（2026-12-02 點頭）
    us_for_regime, us_regime_fresh = _resolve_us_for_display(db_path, ref, us_snap)
    us_for_lines = us_for_regime if us_regime_fresh else None
    regime_lab = str(snap.get("regime_label") or "—")
    plus_key = str(snap.get("regime_plus") or "")
    plus_lab = str(snap.get("regime_plus_label") or "")
    short = _REGIME_PLUS_PLAIN.get(plus_key) or _REGIME_PLUS_PLAIN.get(plus_lab) or plus_lab or "—"
    fr = int(snap.get("falling_risk") or 0)
    chg5 = snap.get("chg5_pct")
    vol_r = snap.get("vol_ratio")
    md = ""
    if len(ref8) == 8:
        md = f"{int(ref8[4:6])}/{int(ref8[6:8])}"
    px_bit = f"{show_px:,.0f}" if show_px else "—"
    # 盤中現價不准寫「收」（假收盤戳）；休市／已收才標收。
    head_when = "盤中" if (cash_open and live_px > 0) else "收"
    head_line = (
        f"<b>台股大盤</b>　{html_escape(md)}{html_escape(head_when)} "
        f"{html_escape(px_bit)}　"
        f"{html_escape(str(short) if short != '—' else regime_lab)}"
    )
    concl_bits = [html_escape(str(regime_lab))]
    if fr:
        concl_bits.append(f"下跌風險 {fr}")
    if chg5 is not None:
        try:
            concl_bits.append(f"近5日{float(chg5):+.1f}%")
        except (TypeError, ValueError):
            pass
    if vol_r is not None:
        try:
            concl_bits.append(f"量{float(vol_r):.2f}×")
        except (TypeError, ValueError):
            pass
    lines = [head_line, *tw_banner, f"結論：{'｜'.join(concl_bits)}", as_of_note]
    if extra_note:
        lines.append(extra_note)
    # 逆風／大跌頭句：有持股先想減；平常不上假警報。
    try:
        from lookup_risk_face import market_risk_head_line

        risk_head = market_risk_head_line(db_path, us_snap=us_for_lines)
        if risk_head:
            lines.append(f"<b>{html_escape(risk_head)}</b>")
    except Exception:
        logger.debug("大盤風險頭略過", exc_info=True)
    # 費半＋台指／電子夜一句：省事對照，只官方數，不發明浪號。
    # 盤中有現價時夜盤一句對「今天」標籤，不准沿用完整日基準的舊夜％。
    try:
        night_asof = ref
        if cash_open and live_px > 0 and press_now is not None:
            try:
                night_asof = press_now.strftime("%Y%m%d")
            except Exception:
                night_asof = ref
        night_line = format_sox_tx_te_night_oneline(
            db_path, night_asof, us_snap=us_for_lines, now=press_now
        )
        if night_line:
            lines.append(html_escape(night_line))
    except Exception:
        logger.debug("大盤頁夜盤一句略過", exc_info=True)
    try:
        from foreign_sell_display import market_env_section_lines

        env_lines = market_env_section_lines(db_path, ref, speak_when=speak_when)
        if _us_cash_washout(us_for_lines):
            env_lines = _drop_fear_lines_that_fight_us_drop(env_lines)
        if env_lines:
            lines.extend(["", _TG_SECTION, *env_lines])
    except Exception:
        logger.debug("大盤頁環境觀察略過", exc_info=True)
    lines.extend(_page_regime_lines(snap, us_for_lines))
    read = _market_read_note(snap)
    if read:
        lines.append(read)
    # 環境觀察：前一日大盤融資增減（官方仟元→億）。沒真數整行省略。
    try:
        from official_snapshots import format_prev_day_margin_line

        margin_line = format_prev_day_margin_line(db_path, ref)
        if margin_line:
            lines.append(margin_line)
    except Exception:
        logger.debug("大盤頁前一日融資略過", exc_info=True)
    from stock_links import html_index_anchor, html_named

    lines.extend(["", html_index_anchor("加權指數")])
    ohlc = _ohlc_from_live_or_snap(snap, live)
    prev_px = ohlc.get("prev_close")
    if show_px:
        px_lab = "現價" if (cash_open and live_px > 0) else "收盤"
        lines.append(_page_kv(px_lab, _page_b(f"{show_px:,.2f}")))
    pts = None
    if show_px and prev_px:
        pts = float(show_px) - float(prev_px)
    elif show_px and show_pct:
        pts = float(show_px) * float(show_pct) / 100.0
    if pts is not None:
        lines.append(_page_kv("點數", _page_b(f"{pts:+,.2f}")))
    if show_pct or show_pct == 0:
        lines.append(_page_kv("漲跌", _page_b(f"{show_pct:+.2f}%")))
    if live_px > 0 and clock:
        lines.append(_page_kv("時間", clock))
    lines.extend(_format_performance_lines(snap, live))
    lines.extend(["", _TG_SECTION, html_named("漲跌家數")])
    qb = _quote_up_down_counts(db_path, ref)
    up_n = down_n = flat_n = 0
    if int(qb.get("n") or 0) > 0 and int(qb.get("up") or 0) + int(qb.get("down") or 0) > 0:
        up_n, down_n, flat_n = int(qb["up"]), int(qb["down"]), int(qb.get("flat") or 0)
    ob = snap.get("official_breadth")
    ob_same_day = bool(ob) and str(ob.get("date") or "") == ref
    if up_n + down_n <= 0 and ob_same_day:
        up_n = int(ob.get("up_count") or 0)
        down_n = int(ob.get("down_count") or 0)
        # 證交所新表含權證，家數會到數千；那種數字不當「漲跌家數」。
        if up_n + down_n > 2500:
            up_n = down_n = 0
    if up_n + down_n > 0:
        lines.append(_page_kv("漲", _page_b(str(up_n))))
        lines.append(_page_kv("跌", _page_b(str(down_n))))
        if flat_n > 0:
            lines.append(_page_kv("平", _page_b(str(flat_n))))
    if ob_same_day:
        lu, ld = int(ob.get("limit_up") or 0), int(ob.get("limit_down") or 0)
        if lu + ld > 0:
            lines.append(_page_kv("漲停", _page_b(str(lu))))
            lines.append(_page_kv("跌停", _page_b(str(ld))))
    if int(snap.get("sample_n") or 0) > 0:
        lines.append(_page_kv("站月線", _page_b(f"{snap['breadth_above_ma20']:.1f}%")))
    flow_date = str(snap.get("sector_flow_as_of") or ref)
    flow_net = snap.get("sector_flow_net")
    chips_rows = _format_chips_rows(snap)
    chips_net = snap.get("chips_net")
    chips_date = str(snap.get("chips_as_of") or flow_date or ref)
    total = chips_net if chips_net is not None else flow_net
    if chips_rows or total is not None:
        lines.extend(["", _TG_SECTION, html_named("三大法人")])
        lines.extend(chips_rows)
        if total is not None:
            tot_html = _page_b(f"{float(total):+,.0f}張")
            lines.append(_page_kv("合計", tot_html))
            if chips_date and chips_date != ref:
                lines.append(_page_kv("日期", chips_date))
    # 期貨比現貨：只對卡上加權現價／收同源；不准用 fuse 昨收當分母（會出現 0.03% 假貼平）。
    snap_fut = dict(snap)
    spot_for_basis = float(show_px or 0)
    spot_day = ""
    if live_px > 0:
        spot_day = str(
            (live or {}).get("date") or (live or {}).get("as_of") or ""
        ).replace("-", "")[:8]
        if len(spot_day) != 8:
            try:
                from config import taipei_now as _tn

                spot_day = (now or _tn()).strftime("%Y%m%d")
            except Exception:
                spot_day = ref8
    else:
        spot_day = ref8
    fut0 = snap_fut.get("futures")
    fut_day = str((fut0 or {}).get("date") or "").replace("-", "")[:8]
    # 盤中現價日 ≠ 完整日基準：期貨要對現價日（或≤現價日最近日盤），不准把舊基準日盤當「現在」。
    if spot_day and fut0 and fut_day != spot_day:
        alt_fut = load_futures_daily(db_path, spot_day)
        if not (alt_fut and float(alt_fut.get("close") or 0) > 0):
            alt_fut = _nearest_futures_daily(db_path, spot_day)
        if alt_fut and float(alt_fut.get("close") or 0) > 0:
            snap_fut["futures"] = alt_fut
            snap_fut["futures_as_of"] = _norm_ymd(alt_fut.get("date"))
            fut0 = alt_fut
            fut_day = snap_fut["futures_as_of"]
        else:
            # 對不上就整段拿掉，不准印舊日盤卻不標日期
            snap_fut["futures"] = None
            fut0 = None
            fut_day = ""
    fut_close_b = float((fut0 or {}).get("close") or 0)
    if (
        spot_for_basis > 0
        and fut_close_b > 0
        and (not spot_day or not fut_day or spot_day == fut_day)
    ):
        snap_fut["basis_pct"] = compute_basis_pct(spot_for_basis, fut_close_b)
        if fut0 is not None:
            snap_fut["futures"] = fut0
    else:
        snap_fut["basis_pct"] = None
    # 日盤日期 ≠ 現價日：強制標日期（避免與完整日基準相同時看起來像「此刻」）
    if fut0 and spot_day and fut_day and fut_day != spot_day:
        snap_fut["futures_as_of"] = fut_day
        # 與 as_of 相同時 _format_futures_page_rows 不印日期 → 暫時改 snap as_of 觸發標註
        if str(snap_fut.get("as_of") or "") == fut_day:
            snap_fut["as_of"] = spot_day
    fut_rows = _format_futures_page_rows(snap_fut)
    hedge_line = tx_foreign_short_hedge_line(db_path, ref)
    if hedge_line:
        fut_rows.append(hedge_line)
    night_ref = spot_day if (live_px > 0 and spot_day) else ref
    night = resolve_futures_night(db_path, night_ref, now=press_now)
    night_rows = _fmt_night_page_rows(
        night or {},
        snap_fut.get("futures"),
        spot_close=spot_for_basis,
        heading="夜盤",
    )
    te_night = resolve_futures_night(
        db_path, night_ref, symbol="TE", now=press_now
    )
    te_rows = _fmt_night_page_rows(
        te_night or {},
        snap.get("futures_te"),
        spot_close=0.0,
        heading="電子期夜盤",
    )
    if fut_rows or night_rows or te_rows:
        from stock_links import html_tx_anchor

        lines.extend(["", _TG_SECTION, html_tx_anchor("台指期")])
        lines.extend(fut_rows)
        if night_rows:
            if fut_rows:
                lines.append("")
            lines.extend(night_rows)
        if te_rows:
            lines.append("")
            lines.extend(te_rows)
    lines.extend(_format_overnight_watch_lines(db_path, ref, snap, now=now, us_snap=us_snap))
    us_for_outer, us_outer_fresh = _resolve_us_for_display(db_path, ref, us_snap)
    lines.extend(
        _page_outer_lines(
            _resolve_outer_snap(us_for_outer if us_outer_fresh else {}, outer_snap)
        )
    )
    try:
        from wave_status_face import format_market_stance_html

        stance = format_market_stance_html(db_path)
        if stance:
            lines.extend(["", "────────────────", stance])
    except Exception:
        logger.debug("大盤頁位階略過", exc_info=True)
    # 頁尾一句短提示；位階細節／三張圖走圖下「看波浪位階」鈕
    try:
        from observe_manual import format_market_observe_footer

        foot = format_market_observe_footer()
        if foot:
            lines.append(foot)
    except Exception:
        logger.debug("大盤頁觀盤鏈尾略過", exc_info=True)
    return "\n".join(lines)


# 向後相容
apply_market_filter = apply_market_weights
