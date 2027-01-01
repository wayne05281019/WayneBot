# -*- coding: utf-8 -*-
"""單股盤後真實籌碼與事件徽章。全程 sqlite mode=ro、persist=False、零假成本。"""
from __future__ import annotations

import math
import os
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

try:
    from config import get_db_path
except Exception:
    def get_db_path():
        return os.getenv("WAYNE_DB_PATH") or os.getenv("DB_PATH") or "data/wayne_market.db"


def _ymd(raw: Any) -> str:
    text = str(raw or "").replace("-", "")[:8]
    return text if len(text) == 8 and text.isdigit() else ""


def _num(raw: Any) -> Optional[float]:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return val


def _int(raw: Any) -> Optional[int]:
    val = _num(raw)
    if val is None:
        return None
    return int(round(val))


def _connect_ro(db_path: str) -> sqlite3.Connection:
    raw = os.fspath(db_path)
    if str(raw).startswith("file:"):
        uri = str(raw)
        if "mode=" not in uri:
            uri += ("&" if "?" in uri else "?") + "mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    elif not os.path.isfile(raw):
        raise FileNotFoundError(raw)
    else:
        conn = sqlite3.connect(Path(raw).resolve().as_uri() + "?mode=ro", uri=True, timeout=30.0)
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _as_of_day(as_of: Any) -> str:
    ymd = _ymd(as_of)
    if ymd:
        return ymd
    return datetime.now().strftime("%Y%m%d")


def _is_etf(conn: sqlite3.Connection, symbol: str) -> bool:
    try:
        row = conn.execute(
            "SELECT asset_type, stock_name FROM stock_universe WHERE stock_id=? LIMIT 1",
            (symbol,),
        ).fetchone()
    except sqlite3.OperationalError:
        row = None
    asset = str(row[0] or "") if row else ""
    name = str(row[1] or "") if row else ""
    try:
        from universe import is_etf_asset

        return bool(is_etf_asset(asset, symbol, name))
    except Exception:
        return str(asset).upper().startswith("ETF")


CHIP_QUOTE_LIMIT = 500
TWII_PCT_LIMIT = 40
TWII_LOOKBACK_CAL_DAYS = 90


def _quotes(
    conn: sqlite3.Connection, symbol: str, as_of: str, limit: int
) -> List[sqlite3.Row]:
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(
            """
            SELECT date, open, high, low, close, volume,
                   foreign_net, trust_net, dealer_net, pct_change
            FROM daily_quotes
            WHERE stock_id=? AND replace(CAST(date AS TEXT),'-','')<=?
            ORDER BY replace(CAST(date AS TEXT),'-','') DESC
            LIMIT ?
            """,
            (symbol, as_of, int(limit)),
        ).fetchall()
    except sqlite3.OperationalError:
        return []


def _inst_as_of(rows: Sequence[sqlite3.Row]) -> Optional[str]:
    """最新一筆有真實法人欄的資料日；全缺則 None。"""
    for row in rows:
        keys = row.keys()
        for key in ("foreign_net", "trust_net", "dealer_net"):
            if key not in keys:
                continue
            if _int(row[key]) is not None:
                return _ymd(row["date"])
    return None


def _window_sum(rows: Sequence[sqlite3.Row], key: str, n: int) -> Optional[int]:
    chunk = list(rows)[:n]
    if not chunk:
        return None
    total = 0
    any_val = False
    for row in chunk:
        val = _int(row[key] if key in row.keys() else None)
        if val is None:
            continue
        any_val = True
        total += val
    return total if any_val else None


def _inst_detail_by_date(
    conn: sqlite3.Connection, symbol: str, dates: Sequence[str]
) -> Dict[str, Dict[str, Optional[int]]]:
    """唯讀查 daily_inst_detail。表不存在就 OperationalError 降級成空 dict。"""
    if not dates:
        return {}
    placeholders = ",".join("?" * len(dates))
    try:
        rows = conn.execute(
            f"""
            SELECT date, foreign_buy, foreign_sell, trust_buy, trust_sell,
                   dealer_buy, dealer_sell
            FROM daily_inst_detail
            WHERE stock_id=? AND replace(CAST(date AS TEXT),'-','') IN ({placeholders})
            """,
            (symbol, *dates),
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    out: Dict[str, Dict[str, Optional[int]]] = {}
    for row in rows:
        day = _ymd(row["date"] if "date" in row.keys() else row[0])
        if not day:
            continue
        keys = row.keys()

        def _cell(name: str) -> Optional[int]:
            if name not in keys:
                return None
            return _int(row[name])

        out[day] = {
            "foreign_buy": _cell("foreign_buy"),
            "foreign_sell": _cell("foreign_sell"),
            "trust_buy": _cell("trust_buy"),
            "trust_sell": _cell("trust_sell"),
            "dealer_buy": _cell("dealer_buy"),
            "dealer_sell": _cell("dealer_sell"),
        }
    return out


def _tdcc_weekly(conn: sqlite3.Connection, symbol: str) -> Optional[Dict[str, Any]]:
    try:
        rows = conn.execute(
            """
            SELECT week_date, pct_400_plus, pct_1000_plus
            FROM tdcc_holder_weekly
            WHERE stock_id=?
            ORDER BY replace(CAST(week_date AS TEXT),'-','') DESC
            LIMIT 2
            """,
            (symbol,),
        ).fetchall()
    except sqlite3.OperationalError:
        return None
    if not rows:
        return None
    latest = rows[0]
    keys = latest.keys() if hasattr(latest, "keys") else []

    def _cell(row, name, idx):
        if keys and name in keys:
            return row[name]
        return row[idx]

    week = _ymd(_cell(latest, "week_date", 0))
    p400 = _num(_cell(latest, "pct_400_plus", 1))
    p1000 = _num(_cell(latest, "pct_1000_plus", 2))
    d400 = d1000 = None
    if len(rows) >= 2:
        prev = rows[1]
        prev_400 = _num(_cell(prev, "pct_400_plus", 1))
        prev_1000 = _num(_cell(prev, "pct_1000_plus", 2))
        if p400 is not None and prev_400 is not None:
            d400 = round(p400 - prev_400, 4)
        if p1000 is not None and prev_1000 is not None:
            d1000 = round(p1000 - prev_1000, 4)
    return {
        "week_date": week or None,
        "pct_400_plus": p400,
        "pct_1000_plus": p1000,
        "delta_400_plus": d400,
        "delta_1000_plus": d1000,
    }


def _etf_holdings_for_stock(conn: sqlite3.Connection, symbol: str) -> List[Dict[str, Any]]:
    try:
        latest = conn.execute(
            """
            SELECT MAX(replace(CAST(trade_date AS TEXT),'-',''))
            FROM etf_holdings_snapshot
            WHERE constituent_id=?
            """,
            (symbol,),
        ).fetchone()
    except sqlite3.OperationalError:
        return []
    day = _ymd(latest[0] if latest else "")
    if not day:
        return []
    try:
        rows = conn.execute(
            """
            SELECT etf_id, trade_date, weight_pct, weight_change
            FROM etf_holdings_snapshot
            WHERE constituent_id=? AND replace(CAST(trade_date AS TEXT),'-','')=?
            ORDER BY COALESCE(weight_pct, 0) DESC
            LIMIT 8
            """,
            (symbol, day),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    out: List[Dict[str, Any]] = []
    for row in rows:
        keys = row.keys() if hasattr(row, "keys") else []
        etf = str(row["etf_id"] if keys and "etf_id" in keys else row[0] or "")
        as_of = _ymd(row["trade_date"] if keys and "trade_date" in keys else row[1])
        if not etf:
            continue
        out.append(
            {
                "etf_symbol": etf,
                "as_of": as_of or None,
                "weight_pct": _num(row["weight_pct"] if keys and "weight_pct" in keys else row[2]),
                "weight_change": _num(row["weight_change"] if keys and "weight_change" in keys else row[3]),
            }
        )
    return out


def _fugle_dividend(conn: sqlite3.Connection, symbol: str) -> Optional[Dict[str, Any]]:
    try:
        row = conn.execute(
            """
            SELECT ex_date, cash_dividend, stock_dividend, source
            FROM fugle_dividends
            WHERE stock_id=?
            ORDER BY replace(CAST(ex_date AS TEXT),'-','') DESC
            LIMIT 1
            """,
            (symbol,),
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if not row:
        return None
    keys = row.keys() if hasattr(row, "keys") else []
    src = str(row["source"] if keys and "source" in keys else row[3] or "") or "fugle_dividends"
    if src in ("twse_etfDiv", "twse_ex_rights", "tpex_exDailyQ"):
        src = "fugle_dividends"
    return {
        "ex_date": _ymd(row["ex_date"] if keys and "ex_date" in keys else row[0]) or None,
        "cash_dividend": _num(row["cash_dividend"] if keys and "cash_dividend" in keys else row[1]),
        "stock_dividend": _num(row["stock_dividend"] if keys and "stock_dividend" in keys else row[2]),
        "source": src,
    }


DAILY_CHIPS_WINDOW = 240
DAILY_CHIPS_META = {
    "window_days": DAILY_CHIPS_WINDOW,
    "vwap_basis_zh": "市場20日成交量加權均價參考（非法人或融資真實持倉成本）",
}


def _empty_chip_base(sid: str, day: str) -> Dict[str, Any]:
    return {
        "symbol": sid,
        "as_of": day,
        "inst_as_of": None,
        "margin_as_of": None,
        "margin_stale": False,
        "foreign_1d": None,
        "foreign_5d": None,
        "foreign_10d": None,
        "trust_1d": None,
        "trust_5d": None,
        "trust_10d": None,
        "dealer_1d": None,
        "dealer_5d": None,
        "dealer_10d": None,
        "inst_total_5d": None,
        "foreign_streak_days": None,
        "trust_streak_days": None,
        "dealer_streak_days": None,
        "inst_10d": [],
        "daily_chips": [],
        "daily_chips_meta": dict(DAILY_CHIPS_META),
        "tdcc_weekly": None,
        "tdcc_status": "not_synced",
        "tdcc_note": "集保週資料尚未同步",
        "etf_holdings": [],
        "etf_status": "not_synced",
        "etf_note": "ETF 成分持股尚未同步",
        "fugle_dividend": None,
        "margin_bal": None,
        "margin_util": None,
        "margin_delta_5d": None,
        "daytrade_suspended": None,
        "daytrade_ratio_5d": None,
        "gain_from_500d_low_pct": None,
        "gain_60d_pct": None,
        "is_low_base": None,
        "is_high_price": None,
        "red_black_vol_ratio_10d": None,
        "relative_resist_count_10d": None,
        "major_holder_distribution_warn": None,
        "etf_premium_discount_pct": None,
        "etf_nav_date": None,
        "etf_nav": None,
        "etf_premium_alert": None,
    }


def _margin_map(
    conn: sqlite3.Connection, symbol: str, as_of: str, limit: int
) -> Dict[str, Optional[int]]:
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT date, margin_bal
            FROM daily_margin
            WHERE stock_id=? AND replace(CAST(date AS TEXT),'-','')<=?
            ORDER BY replace(CAST(date AS TEXT),'-','') DESC
            LIMIT ?
            """,
            (symbol, as_of, int(limit)),
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    out: Dict[str, Optional[int]] = {}
    for row in rows:
        day = _ymd(row["date"] if "date" in row.keys() else row[0])
        if not day:
            continue
        keys = row.keys()
        raw = row["margin_bal"] if keys and "margin_bal" in keys else row[1]
        out[day] = _int(raw)
    return out


def _mkt_vwap_20d(quotes: Sequence[sqlite3.Row], idx: int) -> Optional[float]:
    """該日（含）往前 20 交易日市場成交量加權收盤；不足或量為 0 則 None。"""
    chunk = list(quotes)[idx:idx + 20]
    if len(chunk) < 20:
        return None
    num = 0.0
    den = 0.0
    for row in chunk:
        keys = row.keys()
        close = _num(row["close"] if "close" in keys else None)
        vol = _num(row["volume"] if "volume" in keys else None)
        if close is None or vol is None or vol <= 0:
            continue
        num += close * vol
        den += vol
    if den <= 0:
        return None
    return round(num / den, 4)


def _vwap_20d_by_index(quotes: Sequence[sqlite3.Row], n: int) -> List[Optional[float]]:
    """只算近窗 n 根所需的 20 日 VWAP，避免對多餘歷史重掃。"""
    out: List[Optional[float]] = [None] * n
    for idx in range(n):
        out[idx] = _mkt_vwap_20d(quotes, idx)
    return out


def _build_daily_chips(
    quotes: Sequence[sqlite3.Row],
    detail_map: Dict[str, Dict[str, Optional[int]]],
    margin_map: Dict[str, Optional[int]],
) -> List[Dict[str, Any]]:
    """近 240 交易日，左舊右新。缺細項／融資列誠實 None，不准反推持倉成本。"""
    window = list(quotes)[:DAILY_CHIPS_WINDOW]
    none_detail = {
        "foreign_buy": None,
        "foreign_sell": None,
        "trust_buy": None,
        "trust_sell": None,
        "dealer_buy": None,
        "dealer_sell": None,
    }
    out: List[Dict[str, Any]] = []
    n = len(window)
    vwaps = _vwap_20d_by_index(quotes, n)
    for pos in range(n - 1, -1, -1):
        row = window[pos]
        keys = row.keys()
        day = _ymd(row["date"])
        if not day:
            continue
        detail = detail_map.get(day) or none_detail
        bal = margin_map.get(day)
        prev_bal = None
        if pos + 1 < len(quotes):
            prev_day = _ymd(quotes[pos + 1]["date"])
            if prev_day in margin_map:
                prev_bal = margin_map.get(prev_day)
        chg = None
        if bal is not None and prev_bal is not None:
            chg = bal - prev_bal
        out.append(
            {
                "date": day,
                "foreign_net": _int(row["foreign_net"] if "foreign_net" in keys else None),
                "trust_net": _int(row["trust_net"] if "trust_net" in keys else None),
                "dealer_net": _int(row["dealer_net"] if "dealer_net" in keys else None),
                "foreign_buy": detail.get("foreign_buy"),
                "foreign_sell": detail.get("foreign_sell"),
                "trust_buy": detail.get("trust_buy"),
                "trust_sell": detail.get("trust_sell"),
                "dealer_buy": detail.get("dealer_buy"),
                "dealer_sell": detail.get("dealer_sell"),
                "margin_balance": bal,
                "margin_chg": chg,
                "mkt_vwap_20d": vwaps[pos] if pos < len(vwaps) else None,
            }
        )
    return out


def _build_inst_10d(
    quotes: Sequence[sqlite3.Row],
    detail_map: Dict[str, Dict[str, Optional[int]]],
) -> List[Dict[str, Any]]:
    """近 10 交易日，左舊右新。缺細項列時買賣原值誠實 None，不准用 net 反推。"""
    window = list(quotes)[:10]
    window.reverse()
    none_detail = {
        "foreign_buy": None,
        "foreign_sell": None,
        "trust_buy": None,
        "trust_sell": None,
        "dealer_buy": None,
        "dealer_sell": None,
    }
    out: List[Dict[str, Any]] = []
    for row in window:
        keys = row.keys()
        day = _ymd(row["date"])
        detail = detail_map.get(day) or none_detail
        pct = None
        if "pct_change" in keys:
            pct = _num(row["pct_change"])
        close = _num(row["close"]) if "close" in keys else None
        out.append(
            {
                "date": day,
                "close": close,
                "pct_change": pct,
                "foreign_net": _int(row["foreign_net"] if "foreign_net" in keys else None),
                "trust_net": _int(row["trust_net"] if "trust_net" in keys else None),
                "dealer_net": _int(row["dealer_net"] if "dealer_net" in keys else None),
                "foreign_buy": detail.get("foreign_buy"),
                "foreign_sell": detail.get("foreign_sell"),
                "trust_buy": detail.get("trust_buy"),
                "trust_sell": detail.get("trust_sell"),
                "dealer_buy": detail.get("dealer_buy"),
                "dealer_sell": detail.get("dealer_sell"),
            }
        )
    return out


def _streak(rows: Sequence[sqlite3.Row], key: str) -> Optional[int]:
    if not rows:
        return None
    first = None
    n = 0
    for row in rows:
        val = _int(row[key] if key in row.keys() else None)
        if val is None:
            break
        if val == 0:
            break
        sign = 1 if val > 0 else -1
        if first is None:
            first = sign
        if sign != first:
            break
        n += 1
    if first is None:
        return 0
    return first * n


def _pct_from_rows(rows: Sequence[sqlite3.Row], idx: int) -> Optional[float]:
    if idx < 0 or idx >= len(rows):
        return None
    raw = rows[idx]["pct_change"] if "pct_change" in rows[idx].keys() else None
    pct = _num(raw)
    if pct is not None:
        return pct
    if idx + 1 >= len(rows):
        return None
    close = _num(rows[idx]["close"])
    prev = _num(rows[idx + 1]["close"])
    if close is None or prev is None or prev == 0:
        return None
    return (close / prev - 1.0) * 100.0


def _twii_pct_map(conn: sqlite3.Connection, as_of: str) -> Dict[str, float]:
    conn.row_factory = sqlite3.Row
    day = _ymd(as_of) or _as_of_day(as_of)
    start = ""
    try:
        start = (datetime.strptime(day, "%Y%m%d") - timedelta(days=TWII_LOOKBACK_CAL_DAYS)).strftime("%Y%m%d")
    except ValueError:
        start = ""
    try:
        rows = conn.execute(
            """
            SELECT date, close, pct_change
            FROM index_daily
            WHERE (symbol='TWII' OR symbol='^TWII')
              AND replace(CAST(date AS TEXT),'-','')<=?
              AND (?='' OR replace(CAST(date AS TEXT),'-','')>=?)
            ORDER BY replace(CAST(date AS TEXT),'-','') DESC,
                     CASE WHEN symbol='TWII' THEN 0 ELSE 1 END
            LIMIT ?
            """,
            (day, start, start, int(TWII_PCT_LIMIT)),
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    newest_first: List[sqlite3.Row] = []
    seen = set()
    for row in rows:
        stamp = _ymd(row["date"])
        if not stamp or stamp in seen:
            continue
        seen.add(stamp)
        newest_first.append(row)
    ordered = list(reversed(newest_first))
    out: Dict[str, float] = {}
    for i, row in enumerate(ordered):
        pct = _num(row["pct_change"] if "pct_change" in row.keys() else None)
        if pct is None and i > 0:
            close = _num(row["close"])
            prev = _num(ordered[i - 1]["close"])
            if close is not None and prev:
                pct = (close / prev - 1.0) * 100.0
        if pct is not None:
            out[_ymd(row["date"])] = pct
    return out


def _margin(conn: sqlite3.Connection, symbol: str, as_of: str) -> Dict[str, Any]:
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT date, margin_bal, margin_util
            FROM daily_margin
            WHERE stock_id=? AND replace(CAST(date AS TEXT),'-','')<=?
            ORDER BY replace(CAST(date AS TEXT),'-','') DESC
            LIMIT 6
            """,
            (symbol, as_of),
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []
    if not rows:
        return {
            "margin_bal": None,
            "margin_util": None,
            "margin_delta_5d": None,
            "margin_as_of": None,
        }
    latest = rows[0]
    bal = _int(latest["margin_bal"])
    util = _num(latest["margin_util"])
    delta = None
    if len(rows) >= 6:
        old = _int(rows[5]["margin_bal"])
        if bal is not None and old is not None:
            delta = bal - old
    elif len(rows) >= 2:
        old = _int(rows[-1]["margin_bal"])
        if bal is not None and old is not None:
            delta = bal - old
    return {
        "margin_bal": bal,
        "margin_util": util,
        "margin_delta_5d": delta,
        "margin_as_of": _ymd(latest["date"]),
    }


def _daytrade(conn: sqlite3.Connection, symbol: str, as_of: str) -> Dict[str, Any]:
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            """
            SELECT suspended FROM daytrade_status
            WHERE stock_id=? AND replace(CAST(date AS TEXT),'-','')<=?
            ORDER BY replace(CAST(date AS TEXT),'-','') DESC LIMIT 1
            """,
            (symbol, as_of),
        ).fetchone()
    except sqlite3.OperationalError:
        row = None
    suspended = None
    if row is not None:
        flag = row["suspended"]
        if flag is None:
            suspended = None
        else:
            suspended = bool(int(flag))
    return {"daytrade_suspended": suspended, "daytrade_ratio_5d": None}


def _low_high(rows: Sequence[sqlite3.Row]) -> Dict[str, Any]:
    if not rows:
        return {
            "gain_from_500d_low_pct": None,
            "gain_60d_pct": None,
            "is_low_base": None,
            "is_high_price": None,
        }
    close = _num(rows[0]["close"])
    lows = [_num(r["low"]) or _num(r["close"]) for r in rows[:500]]
    lows = [x for x in lows if x is not None and x > 0]
    gain_500 = None
    if close is not None and lows:
        floor = min(lows)
        if floor > 0:
            gain_500 = (close / floor - 1.0) * 100.0
    gain_60 = None
    if close is not None and len(rows) >= 61:
        base = _num(rows[60]["close"])
        if base and base > 0:
            gain_60 = (close / base - 1.0) * 100.0
    elif close is not None and len(rows) >= 2:
        base = _num(rows[-1]["close"])
        if base and base > 0:
            gain_60 = (close / base - 1.0) * 100.0
    is_low = None
    if gain_500 is not None and gain_60 is not None:
        is_low = bool(gain_500 < 150 and gain_60 < 40)
    is_high = None if close is None else bool(close > 500)
    return {
        "gain_from_500d_low_pct": None if gain_500 is None else round(gain_500, 2),
        "gain_60d_pct": None if gain_60 is None else round(gain_60, 2),
        "is_low_base": is_low,
        "is_high_price": is_high,
    }


def _fingerprints(
    rows: Sequence[sqlite3.Row], twii: Dict[str, float]
) -> Dict[str, Any]:
    window = list(rows)[:10]
    red_vol: List[float] = []
    black_vol: List[float] = []
    for row in window:
        o, c, v = _num(row["open"]), _num(row["close"]), _num(row["volume"])
        if o is None or c is None or v is None or v < 0:
            continue
        if c > o:
            red_vol.append(v)
        elif c < o:
            black_vol.append(v)
    ratio = None
    if red_vol and black_vol:
        rb = sum(black_vol) / len(black_vol)
        if rb > 0:
            ratio = (sum(red_vol) / len(red_vol)) / rb
    resist = 0
    twii_down_days = 0
    for row in window:
        day = _ymd(row["date"])
        tw = twii.get(day)
        if tw is None or tw > -1.0:
            continue
        twii_down_days += 1
        stock_pct = None
        day_list = list(rows)
        for i, r in enumerate(day_list):
            if _ymd(r["date"]) == day:
                stock_pct = _pct_from_rows(day_list, i)
                break
        if stock_pct is None:
            continue
        drop = max(0.0, -stock_pct)
        half = abs(tw) / 2.0
        if drop < half:
            resist += 1
    warn = None
    if rows:
        latest = rows[0]
        vol = _num(latest["volume"])
        hist = [_num(r["volume"]) for r in list(rows)[1:21]]
        hist = [v for v in hist if v is not None and v >= 0]
        foreign = _num(latest["foreign_net"] if "foreign_net" in latest.keys() else None)
        if vol is not None and len(hist) >= 5:
            mv20 = sum(hist) / len(hist)
            if mv20 > 0:
                not_dump = foreign is None or (vol > 0 and foreign > -0.15 * vol)
                warn = bool(vol >= 3.0 * mv20 and not_dump)
            else:
                warn = False
        else:
            warn = False
    return {
        "red_black_vol_ratio_10d": None if ratio is None else round(ratio, 4),
        "relative_resist_count_10d": resist if twii_down_days or resist else 0,
        "major_holder_distribution_warn": warn,
    }


def _etf_premium(
    conn: sqlite3.Connection, symbol: str, as_of: str, is_etf: bool
) -> Dict[str, Any]:
    empty = {
        "etf_premium_discount_pct": None,
        "etf_nav_date": None,
        "etf_nav": None,
        "etf_premium_alert": None,
    }
    if not is_etf:
        return empty
    conn.row_factory = sqlite3.Row
    try:
        nav_row = conn.execute(
            """
            SELECT date, nav FROM etf_nav_snapshot
            WHERE stock_id=? AND replace(CAST(date AS TEXT),'-','')<=?
            ORDER BY replace(CAST(date AS TEXT),'-','') DESC LIMIT 1
            """,
            (symbol, as_of),
        ).fetchone()
    except sqlite3.OperationalError:
        nav_row = None
    if not nav_row:
        return empty
    nav = _num(nav_row["nav"])
    nav_date = _ymd(nav_row["date"])
    if nav is None or nav <= 0 or not nav_date:
        return empty
    try:
        close_row = conn.execute(
            """
            SELECT close FROM daily_quotes
            WHERE stock_id=? AND replace(CAST(date AS TEXT),'-','')=?
            LIMIT 1
            """,
            (symbol, nav_date),
        ).fetchone()
    except sqlite3.OperationalError:
        close_row = None
    close = _num(close_row["close"]) if close_row else None
    if close is None or close <= 0:
        return {
            "etf_premium_discount_pct": None,
            "etf_nav_date": nav_date,
            "etf_nav": nav,
            "etf_premium_alert": None,
        }
    pct = (close - nav) / nav * 100.0
    abs_pct = abs(pct)
    if abs_pct >= 2.0:
        alert = "過熱"
    elif abs_pct >= 1.0:
        alert = "偏高"
    else:
        alert = "正常"
    return {
        "etf_premium_discount_pct": round(pct, 4),
        "etf_nav_date": nav_date,
        "etf_nav": nav,
        "etf_premium_alert": alert,
    }


def build_chip_context(
    db_path: str,
    symbol: str,
    as_of: Optional[str] = None,
    *,
    persist: bool = False,
) -> Optional[Dict[str, Any]]:
    """單股籌碼快照。persist 必須為 False；任何寫入路徑都不存在。"""
    if persist:
        raise ValueError("chip_context persist 必須為 False")
    sid = str(symbol or "").strip()
    if not sid:
        return None
    path = db_path or get_db_path()
    day = _as_of_day(as_of)
    try:
        conn = _connect_ro(path)
    except (FileNotFoundError, sqlite3.OperationalError, OSError):
        return None
    try:
        conn.row_factory = sqlite3.Row
        quotes = _quotes(conn, sid, day, CHIP_QUOTE_LIMIT)
        if not quotes:
            return _empty_chip_base(sid, day)
        f1 = _window_sum(quotes, "foreign_net", 1)
        f5 = _window_sum(quotes, "foreign_net", 5)
        f10 = _window_sum(quotes, "foreign_net", 10)
        t1 = _window_sum(quotes, "trust_net", 1)
        t5 = _window_sum(quotes, "trust_net", 5)
        t10 = _window_sum(quotes, "trust_net", 10)
        d1 = _window_sum(quotes, "dealer_net", 1)
        d5 = _window_sum(quotes, "dealer_net", 5)
        d10 = _window_sum(quotes, "dealer_net", 10)
        inst5 = None
        if f5 is not None or t5 is not None or d5 is not None:
            inst5 = (f5 or 0) + (t5 or 0) + (d5 or 0)
        margin = _margin(conn, sid, day)
        dt = _daytrade(conn, sid, day)
        lh = _low_high(quotes)
        fp = _fingerprints(quotes, _twii_pct_map(conn, day))
        etf = _etf_premium(conn, sid, day, _is_etf(conn, sid))
        inst_as_of = _inst_as_of(quotes)
        margin_as_of = margin.get("margin_as_of")
        margin_stale = bool(
            inst_as_of and margin_as_of and str(margin_as_of) < str(inst_as_of)
        )
        chip_days = [_ymd(r["date"]) for r in list(quotes)[:DAILY_CHIPS_WINDOW] if _ymd(r["date"])]
        detail_map = _inst_detail_by_date(conn, sid, chip_days)
        inst_10d = _build_inst_10d(quotes, detail_map)
        margin_series = _margin_map(
            conn, sid, day, DAILY_CHIPS_WINDOW + 1
        )
        daily_chips = _build_daily_chips(quotes, detail_map, margin_series)
        tdcc = _tdcc_weekly(conn, sid)
        etf_hold = _etf_holdings_for_stock(conn, sid)
        fugle_div = _fugle_dividend(conn, sid)
        if tdcc:
            tdcc_status, tdcc_note = "ok", None
        else:
            tdcc_status, tdcc_note = "not_synced", "集保週資料尚未同步"
        if etf_hold:
            etf_status, etf_note = "ok", None
        else:
            etf_status, etf_note = "not_synced", "ETF 成分持股尚未同步"
        return {
            "symbol": sid,
            "as_of": day,
            "inst_as_of": inst_as_of,
            "margin_as_of": margin_as_of,
            "margin_stale": margin_stale,
            "foreign_1d": f1,
            "foreign_5d": f5,
            "foreign_10d": f10,
            "trust_1d": t1,
            "trust_5d": t5,
            "trust_10d": t10,
            "dealer_1d": d1,
            "dealer_5d": d5,
            "dealer_10d": d10,
            "inst_total_5d": inst5,
            "foreign_streak_days": _streak(quotes, "foreign_net"),
            "trust_streak_days": _streak(quotes, "trust_net"),
            "dealer_streak_days": _streak(quotes, "dealer_net"),
            "inst_10d": inst_10d,
            "daily_chips": daily_chips,
            "daily_chips_meta": dict(DAILY_CHIPS_META),
            "tdcc_weekly": tdcc,
            "tdcc_status": tdcc_status,
            "tdcc_note": tdcc_note,
            "etf_holdings": etf_hold,
            "etf_status": etf_status,
            "etf_note": etf_note,
            "fugle_dividend": fugle_div,
            **margin,
            **dt,
            **lh,
            **fp,
            **etf,
        }
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()


def _holiday_closed(conn: sqlite3.Connection) -> set[str]:
    closed: set[str] = set()
    try:
        from tw_holidays import _SEED_CLOSED

        closed.update(str(k) for k in _SEED_CLOSED)
    except Exception:
        pass
    try:
        rows = conn.execute("SELECT ymd, kind FROM tw_holidays").fetchall()
    except sqlite3.OperationalError:
        rows = []
    for row in rows:
        ymd = _ymd(row[0] if not isinstance(row, sqlite3.Row) else row["ymd"])
        kind = str(row[1] if not isinstance(row, sqlite3.Row) else row["kind"] or "")
        if ymd and kind == "full_close":
            closed.add(ymd)
    return closed


def _is_calendar_closed(day: date, national_closed: set[str]) -> bool:
    if day.weekday() >= 5:
        return True
    return day.strftime("%Y%m%d") in national_closed


def _closed_run(day: date, national_closed: set[str]) -> tuple[int, bool]:
    """連續日曆休市長度，以及是否含平日國定休市（形成連假）。"""
    length = 0
    has_national_weekday = False
    cur = day
    while length < 16 and _is_calendar_closed(cur, national_closed):
        length += 1
        ymd = cur.strftime("%Y%m%d")
        if cur.weekday() < 5 and ymd in national_closed:
            has_national_weekday = True
        cur += timedelta(days=1)
    return length, has_national_weekday


def _holiday_badge(as_of: str, closed: set[str]) -> Optional[str]:
    """下一個 >=3 日曆日休市區塊（含至少 1 個平日國定休市）前 1–2 個交易日才亮。普通週末不亮。"""
    start = _ymd(as_of)
    if not start:
        return None
    try:
        cur = datetime.strptime(start, "%Y%m%d").date()
    except ValueError:
        return None
    open_before = 0
    for i in range(1, 21):
        day = cur + timedelta(days=i)
        if not _is_calendar_closed(day, closed):
            open_before += 1
            if open_before >= 3:
                return None
            continue
        length, has_national = _closed_run(day, closed)
        n = open_before + 1
        if length >= 3 and has_national and 1 <= n <= 2:
            return f"[連假前 {n} 日]"
        return None
    return None


def _event_delta(event_ymd: str, as_of: str) -> Optional[int]:
    a, b = _ymd(event_ymd), _ymd(as_of)
    if not a or not b:
        return None
    try:
        return (datetime.strptime(a, "%Y%m%d").date() - datetime.strptime(b, "%Y%m%d").date()).days
    except ValueError:
        return None


def build_event_badges(
    db_path: str,
    symbol: str,
    as_of: Optional[str] = None,
    existing_badges: Optional[Sequence[str]] = None,
    *,
    persist: bool = False,
) -> List[str]:
    """事件倒數徽章。未觸發不顯示；合併既有處置徽章、不覆蓋、不重複。"""
    if persist:
        raise ValueError("event_badges persist 必須為 False")
    out: List[str] = []
    seen: set[str] = set()

    def _add(label: str) -> None:
        text = str(label or "").strip()
        if not text or text in seen:
            return
        seen.add(text)
        out.append(text)

    for item in existing_badges or []:
        _add(str(item))
    sid = str(symbol or "").strip()
    path = db_path or get_db_path()
    day = _as_of_day(as_of)
    try:
        conn = _connect_ro(path)
    except (FileNotFoundError, sqlite3.OperationalError, OSError):
        return out
    try:
        conn.row_factory = sqlite3.Row
        try:
            events = conn.execute(
                """
                SELECT event_date, kind FROM company_events
                WHERE stock_id=? AND replace(CAST(event_date AS TEXT),'-','')>=?
                ORDER BY replace(CAST(event_date AS TEXT),'-','') ASC
                """,
                (sid, day),
            ).fetchall()
        except sqlite3.OperationalError:
            events = []
        ir_done = False
        meet_done = False
        for row in events:
            delta = _event_delta(row["event_date"], day)
            if delta is None or delta < 0 or delta > 14:
                continue
            kind = str(row["kind"] or "")
            if "法說" in kind and not ir_done:
                _add(f"[法說 D-{delta}]")
                ir_done = True
            elif ("法說" not in kind) and not meet_done:
                _add(f"[股東會 D-{delta}]")
                meet_done = True
            if ir_done and meet_done:
                break
        ex_done = False
        try:
            ex_rows = conn.execute(
                """
                SELECT ex_date FROM ex_rights
                WHERE stock_id=? AND replace(CAST(ex_date AS TEXT),'-','')>=?
                ORDER BY replace(CAST(ex_date AS TEXT),'-','') ASC LIMIT 1
                """,
                (sid, day),
            ).fetchall()
        except sqlite3.OperationalError:
            ex_rows = []
        try:
            div_rows = conn.execute(
                """
                SELECT ex_date FROM etf_div_event
                WHERE stock_id=? AND replace(CAST(ex_date AS TEXT),'-','')>=?
                ORDER BY replace(CAST(ex_date AS TEXT),'-','') ASC LIMIT 1
                """,
                (sid, day),
            ).fetchall()
        except sqlite3.OperationalError:
            div_rows = []
        best = None
        for row in list(ex_rows) + list(div_rows):
            delta = _event_delta(row["ex_date"], day)
            if delta is None or delta < 0 or delta > 14:
                continue
            if best is None or delta < best:
                best = delta
        if best is not None and not ex_done:
            _add(f"[除息 D-{best}]")
        holiday = _holiday_badge(day, _holiday_closed(conn))
        if holiday:
            _add(holiday)
        return out
    except sqlite3.OperationalError:
        return out
    finally:
        conn.close()
