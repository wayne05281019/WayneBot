# -*- coding: utf-8 -*-
"""上市、上櫃、興櫃同一份制度。靜態圖、網頁終端、估值與盤中都讀這份。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo

_TZ = ZoneInfo("Asia/Taipei")


@dataclass(frozen=True)
class MarketBoardProfile:
    code: str
    close_hhmm: str
    freeze_hhmm: str
    limit_pct: Optional[float]
    has_book: bool
    has_margin: bool
    has_intraday_history: bool
    price_basis: str

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "close_hhmm": self.close_hhmm,
            "freeze_hhmm": self.freeze_hhmm,
            "limit_pct": self.limit_pct,
            "has_book": self.has_book,
            "has_margin": self.has_margin,
            "has_intraday_history": self.has_intraday_history,
            "price_basis": self.price_basis,
            "limit_up": None,
            "limit_down": None,
        }


_LISTED = MarketBoardProfile(
    code="TWSE",
    close_hhmm="13:30",
    freeze_hhmm="13:35",
    limit_pct=0.10,
    has_book=True,
    has_margin=True,
    has_intraday_history=True,
    price_basis="close",
)
_EM = MarketBoardProfile(
    code="EM",
    close_hhmm="15:00",
    freeze_hhmm="15:05",
    limit_pct=None,
    has_book=False,
    has_margin=False,
    has_intraday_history=False,
    price_basis="avg_price",
)


def profile_for(market: str) -> MarketBoardProfile:
    raw = str(market or "").upper()
    if raw in {"EM", "EMG", "ROTC", "EMERGING"} or "興櫃" in str(market or ""):
        return _EM
    return _LISTED


def format_lots(lots: float, profile: MarketBoardProfile) -> str:
    """興櫃不到 10 張保留兩位小數，避免 0.85 張被印成 0 張。"""
    try:
        val = float(lots)
    except (TypeError, ValueError):
        return ""
    if profile.code == "EM" and 0 <= val < 10:
        return f"{val:.2f} 張"
    return f"{val:,.0f} 張"


def no_trade_label(volume: float) -> str:
    try:
        vol = float(volume or 0)
    except (TypeError, ValueError):
        vol = 0.0
    if vol > 0:
        return ""
    return "今日無成交（沿用前日均價）"


def past_freeze(profile: MarketBoardProfile, now: Optional[datetime] = None) -> bool:
    now = now or datetime.now(_TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=_TZ)
    else:
        now = now.astimezone(_TZ)
    hh, mm = (int(x) for x in profile.freeze_hhmm.split(":"))
    return now.hour * 60 + now.minute >= hh * 60 + mm


def extend_symbol_closes(df: Any, sid: str, db_path: str) -> Any:
    """這檔自己的官方收盤比全市場完整日還新時，把多出來的柱接上。

    興櫃常先寫進個別成交、全市場列數還沒齊。終端與靜態圖要跟這檔 emerging_quotes 的最後一根走。
    """
    if df is None or getattr(df, "empty", True) or not db_path:
        return df
    import sqlite3

    import pandas as pd

    last = "".join(ch for ch in str(df.iloc[-1].get("date") or "") if ch.isdigit())[:8]
    if len(last) != 8:
        return df
    try:
        con = sqlite3.connect(db_path, timeout=4)
        try:
            rows = con.execute(
                "SELECT date, open, high, low, close, volume, avg_price, stock_name "
                "FROM emerging_quotes WHERE stock_id=? AND REPLACE(CAST(date AS TEXT), '-', '')>? "
                "ORDER BY date",
                (str(sid), last),
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return df
    extra = []
    for date, opn, high, low, close, volume, avg, raw_name in rows:
        try:
            px = float(avg or close or 0)
            close_f = float(close or px or 0)
        except (TypeError, ValueError):
            continue
        if close_f <= 0:
            continue
        extra.append({
            "date": "".join(ch for ch in str(date) if ch.isdigit())[:8],
            "open": float(opn or close_f),
            "high": float(high or close_f),
            "low": float(low or close_f),
            "close": close_f,
            "volume": float(volume or 0),
            "avg_price": px,
            "stock_id": str(sid),
            "quote_source": "emerging_quotes",
            "stock_name": usable_stock_name(raw_name),
        })
    if not extra:
        return df
    return pd.concat([df, pd.DataFrame(extra)], ignore_index=True)


_EMPTY_NAMES = {"", "none", "nan", "nat", "<na>", "null"}


def usable_stock_name(raw: Any) -> str:
    """None、NaN、字串 nan 都當沒有股名。"""
    if raw is None:
        return ""
    if isinstance(raw, float):
        try:
            if raw != raw:
                return ""
        except Exception:
            return ""
    text = str(raw).strip()
    if text.lower() in _EMPTY_NAMES:
        return ""
    return text


def resolve_stock_name(db_path: str, stock_id: str, *hints: Any) -> str:
    """先用列上的真名，沒有就讀興櫃名稱表，再讀上市櫃名稱。"""
    for raw in hints:
        name = usable_stock_name(raw)
        if name:
            return name
    sid = str(stock_id or "").strip()
    path = str(db_path or "").strip()
    if not sid or not path:
        return ""
    import sqlite3

    queries = (
        "SELECT stock_name FROM stock_universe WHERE stock_id=? LIMIT 1",
        "SELECT stock_name FROM emerging_quotes WHERE stock_id=? "
        "AND stock_name IS NOT NULL ORDER BY date DESC LIMIT 8",
        "SELECT stock_name FROM daily_quotes WHERE stock_id=? "
        "AND stock_name IS NOT NULL ORDER BY date DESC LIMIT 8",
    )
    try:
        con = sqlite3.connect(path, timeout=4)
    except sqlite3.Error:
        return ""
    try:
        for sql in queries:
            try:
                rows = con.execute(sql, (sid,)).fetchall()
            except sqlite3.Error:
                continue
            for (raw,) in rows:
                name = usable_stock_name(raw)
                if name:
                    return name
    finally:
        con.close()
    return ""


def limits_for(profile: MarketBoardProfile, up: Any = None, down: Any = None) -> dict:
    if profile.limit_pct is None:
        return {"limit_up": None, "limit_down": None}
    return {"limit_up": up, "limit_down": down}
