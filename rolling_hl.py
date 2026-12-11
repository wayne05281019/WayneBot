# -*- coding: utf-8 -*-
"""20 日高低單一公式。溫度表、空間卡、連動雷達必須走這裡。

20 日高＝近 window 根收盤最高；20 日低＝近 window 根收盤最低。
距離％＝(收−高)／高×100。日內最高價不准混進來，否則影線會把
更長窗的高點（例如 60 日高）標成「距20高」。
"""
from __future__ import annotations

from typing import Any, Optional, Sequence, Tuple


def _as_closes(df: Any) -> list:
    if df is None:
        return []
    if hasattr(df, "columns") and "close" in getattr(df, "columns", []):
        out = []
        for v in df["close"].tolist():
            try:
                out.append(float(v))
            except (TypeError, ValueError):
                out.append(float("nan"))
        return out
    rows = list(df)
    out = []
    for row in rows:
        if isinstance(row, dict):
            raw = row.get("close")
        elif isinstance(row, (tuple, list)):
            # (date, high, low, close, volume) 或更短
            raw = row[3] if len(row) >= 4 else row[-1]
        else:
            raw = row
        try:
            out.append(float(raw))
        except (TypeError, ValueError):
            out.append(float("nan"))
    return out


def compute_rolling_high_low(
    df: Any,
    window: int = 20,
    include_today: bool = True,
) -> dict:
    """回 high／low／close／dist_high_pct／dist_low_pct／n。空窗 high=low=None。"""
    closes = _as_closes(df)
    n = max(int(window or 0), 1)
    if not include_today and closes:
        closes = closes[:-1]
    finite = [c for c in closes if c == c]
    if not finite:
        return {
            "high": None,
            "low": None,
            "close": None,
            "dist_high_pct": None,
            "dist_low_pct": None,
            "n": 0,
        }
    win = finite[-n:]
    high = max(win)
    low = min(win)
    last = finite[-1]
    dist_h = ((last - high) / high * 100.0) if high else None
    dist_l = ((last - low) / low * 100.0) if low else None
    return {
        "high": high,
        "low": low,
        "close": last,
        "dist_high_pct": dist_h,
        "dist_low_pct": dist_l,
        "n": len(win),
    }


def close_rolling_high_low(
    series: Any,
    window: int = 20,
    include_today: bool = True,
) -> Tuple[Any, Any]:
    """與溫度表同一套：收盤滾動最高／最低（pandas Series 進、Series 出）。"""
    import pandas as pd

    s = series if isinstance(series, pd.Series) else pd.Series(list(series))
    if not include_today:
        s = s.shift(1)
    w = max(int(window or 0), 1)
    return s.rolling(w, min_periods=1).max(), s.rolling(w, min_periods=1).min()


def dist_from_high(close: Optional[float], high: Optional[float]) -> Optional[float]:
    try:
        c = float(close)
        h = float(high)
    except (TypeError, ValueError):
        return None
    if h == 0 or c != c or h != h:
        return None
    return (c - h) / h * 100.0
