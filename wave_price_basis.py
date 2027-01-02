"""點時前復權與台股升降單位。只在記憶體計算，不寫資料庫。"""
from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Sequence

import pandas as pd

# 現股六段。ETF 的 0.01／0.05 留在 live_quote，不塞進這張表。
_TICKS = (
    (Decimal("10"), Decimal("0.01")),
    (Decimal("50"), Decimal("0.05")),
    (Decimal("100"), Decimal("0.1")),
    (Decimal("500"), Decimal("0.5")),
    (Decimal("1000"), Decimal("1")),
)
_TOP_TICK = Decimal("5")


def _dec(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def tw_tick_size(price: Any) -> float:
    """現股升降單位。負價取絕對值，壞值回 0.01。"""
    try:
        p = abs(_dec(price))
    except Exception:
        return 0.01
    for bound, tick in _TICKS:
        if p < bound:
            return float(tick)
    return float(_TOP_TICK)


def _tick_of(price: Decimal) -> Decimal:
    p = abs(price)
    for bound, tick in _TICKS:
        if p < bound:
            return tick
    return _TOP_TICK


INDEX_MARKETS = {"TWII", "OTC", "INDEX", "TPEX", "^TWII", "TWOII"}


def round_tw_tick(price: Any, mode: str = "nearest", *, market: str = "") -> float:
    """對到合法檔。mode＝nearest／floor／ceil。用 Decimal，避免 300×1.1 漂成 330.0000001。指數只留小數 2 位。"""
    try:
        value = _dec(price)
    except Exception:
        return 0.0
    if value <= 0:
        return 0.0
    if str(market or "").upper() in INDEX_MARKETS:
        how = {"floor": ROUND_FLOOR, "ceil": ROUND_CEILING}.get(str(mode or "nearest"), ROUND_HALF_UP)
        return float(value.quantize(Decimal("0.01"), rounding=how))
    tick = _tick_of(value)
    units = value / tick
    how = {"floor": ROUND_FLOOR, "ceil": ROUND_CEILING}.get(str(mode or "nearest"), ROUND_HALF_UP)
    snapped = units.quantize(Decimal("1"), rounding=how) * tick
    if snapped <= 0:
        snapped = tick
    # 跨檔後升降單位可能變了，再對一次。
    tick2 = _tick_of(snapped)
    if tick2 != tick:
        snapped = (snapped / tick2).quantize(Decimal("1"), rounding=how) * tick2
    return float(snapped.quantize(Decimal("0.01")))


def _ymd(value: Any) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())[:8]


def _factor(row: Dict[str, Any]) -> Optional[float]:
    """前復權乘數。有前收與參考價就用 ref/close_before，否則用已存 factor。"""
    try:
        before = float(row.get("close_before") or 0)
        ref = float(row.get("ref_price") or 0)
    except (TypeError, ValueError):
        before, ref = 0.0, 0.0
    if before > 0 and ref > 0:
        return ref / before
    try:
        fac = float(row.get("factor") or 0)
    except (TypeError, ValueError):
        return None
    if fac <= 0:
        return None
    return fac


def orient_heuristic_factor(stored: float, prev_close: float, event_close: float) -> float:
    """heuristic_gap 應存「事件收／前收」，乘上後消除跳空。

    舊列若存成前收／事件收（倒數），方向會把跳空放大約兩倍。只有存值更靠近倒數、
    而不是更靠近事件收／前收時才翻正。官方 ref／前收 不走這裡。
    """
    try:
        stored_f = float(stored)
        prev_f = float(prev_close)
        event_f = float(event_close)
    except (TypeError, ValueError):
        return float(stored or 0)
    if stored_f <= 0 or prev_f <= 0 or event_f <= 0:
        return stored_f
    direct = event_f / prev_f
    if direct <= 0:
        return stored_f
    reciprocal = 1.0 / direct
    if abs(stored_f - direct) <= abs(stored_f - reciprocal):
        return stored_f
    flipped = 1.0 / stored_f
    if abs(flipped - direct) < abs(stored_f - direct):
        return flipped
    return stored_f


def heuristic_matches_raw_gap(stored: float, prev_close: float, event_close: float) -> bool:
    """heuristic_gap 只有在因子對得上當日原始跳空時才還原。

    原始收盤沒有對應跳空時，舊因子會把後段漲跌放大。官方除權息不走這道檢查。
    """
    try:
        prev_f = float(prev_close)
        event_f = float(event_close)
    except (TypeError, ValueError):
        return False
    if prev_f <= 0 or event_f <= 0:
        return False
    direct = event_f / prev_f
    oriented = orient_heuristic_factor(stored, prev_f, event_f)
    return abs(oriented - direct) <= max(0.03, abs(direct) * 0.05)


def _raw_gap_pair(frame: pd.DataFrame, ex_day: str) -> tuple:
    ymds = list(frame["_ymd"]) if "_ymd" in frame.columns else []
    closes = pd.to_numeric(frame["close"], errors="coerce").tolist()
    event_i = next((i for i, day in enumerate(ymds) if day == ex_day), None)
    if event_i is None or event_i <= 0:
        return None, None
    prev = closes[event_i - 1]
    event = closes[event_i]
    if prev != prev or event != event or float(prev) <= 0 or float(event) <= 0:
        return None, None
    return float(prev), float(event)


FILL_WINDOW_DAYS = 20
BASIS_ADJUST_PREFIX = "價格基準調整後"


def is_heuristic_event(row: Optional[Dict[str, Any]]) -> bool:
    """依跳空推估、未經官方除權息表確認的調整事件。沒帶來源的舊資料沿用原本的除權息解讀。"""
    row = row or {}
    return str(row.get("source") or "").strip().lower().startswith("heuristic") or str(row.get("kind") or "") == "啟發式"


def is_basis_adjust_note(note: Any) -> bool:
    """圖表資料只帶 dual_basis_note，靠這段開頭辨認非官方的價格基準調整。"""
    return str(note or "").startswith(BASIS_ADJUST_PREFIX)


def build_pit_adjusted_ohlc(
    df_raw: pd.DataFrame,
    ex_rights_rows: Sequence[Dict[str, Any]] | None = None,
    as_of_date: Optional[str] = None,
) -> pd.DataFrame:
    """由新到舊回推前復權。as_of 當天還原價等於原始價；之後的除權息不讀。"""
    out = df_raw.copy()
    for src, raw_name in (("open", "raw_open"), ("high", "raw_high"), ("low", "raw_low"), ("close", "raw_close")):
        out[raw_name] = pd.to_numeric(out[src], errors="coerce")
    dates = out["date"].map(_ymd) if "date" in out.columns else pd.Series([""] * len(out))
    out["_ymd"] = dates
    as_of = _ymd(as_of_date) or next((d for d in reversed(list(dates)) if d), "")
    events: List[tuple] = []
    for row in ex_rights_rows or []:
        day = _ymd(row.get("ex_date"))
        fac = _factor(row)
        if not day or fac is None or day > as_of:
            continue
        src = str(row.get("source") or "")
        before = _num(row.get("close_before")) or 0.0
        ref = _num(row.get("ref_price")) or 0.0
        if src == "heuristic_gap" and (before <= 0 or ref <= 0):
            prev_c, event_c = _raw_gap_pair(out, day)
            if not prev_c or not event_c or not heuristic_matches_raw_gap(fac, prev_c, event_c):
                continue
            fac = orient_heuristic_factor(fac, prev_c, event_c)
        events.append((day, fac, row))
    events.sort(key=lambda item: item[0])
    adj = {name: pd.to_numeric(out[name], errors="coerce").astype(float).tolist() for name in ("open", "high", "low", "close")}
    ymds = list(dates)
    for ex_day, fac, _row in events:
        for i, bar_day in enumerate(ymds):
            if bar_day and bar_day < ex_day:
                for name in adj:
                    if adj[name][i] == adj[name][i]:
                        adj[name][i] = float(adj[name][i]) * fac
    for name in ("open", "high", "low", "close"):
        out[f"adj_{name}"] = adj[name]
    latest = None
    for ex_day, _fac, row in reversed(events):
        if ex_day <= as_of:
            latest = (ex_day, row)
            break
    days_since = None
    if latest is not None:
        days_since = sum(1 for d in ymds if latest[0] < d <= as_of)
    kind = str(latest[1].get("kind") or "") if latest else None
    # in_fill_window 同時是並列還原價與原始價的開關，非官方事件也要保留；是否算除息另看 official_ex。
    in_window = days_since is not None and days_since < FILL_WINDOW_DAYS
    heuristic = latest is not None and is_heuristic_event(latest[1])
    if in_window and heuristic:
        note = f"{BASIS_ADJUST_PREFIX}第 {days_since} 日（依跳空推估，未經官方確認），結構採還原價、防守同步對照原價"
    elif in_window:
        note = f"除息後第 {days_since} 日（填息觀察窗），結構採還原價、防守同步對照原價"
    else:
        note = "不在填息觀察窗，結構與防守都用當日原始價"
    out.attrs["ex_rights_window"] = {
        "in_fill_window": bool(in_window),
        "days_since_ex": days_since,
        "latest_ex_date": latest[0] if latest else None,
        "kind": kind or None,
        "close_before": _num(latest[1].get("close_before")) if latest else None,
        "ref_price": _num(latest[1].get("ref_price")) if latest else None,
        "dual_basis_note": note,
        "source": (str(latest[1].get("source") or "") or None) if latest else None,
        "official_ex": latest is not None and not heuristic,
    }
    return out.drop(columns=["_ymd"])


def structure_frame(
    df_raw: pd.DataFrame,
    ex_rights_rows: Sequence[Dict[str, Any]] | None = None,
    as_of_date: Optional[str] = None,
) -> pd.DataFrame:
    """結構運算改吃點時前復權價，原始價留在 raw_*。

    已帶 raw_* 的框再進來時，從原始價重算，避免同一事件被乘兩次。
    """
    source = df_raw
    if df_raw is not None and "raw_close" in getattr(df_raw, "columns", []):
        source = df_raw.copy()
        for col in ("open", "high", "low", "close"):
            raw_col = f"raw_{col}"
            if raw_col in source.columns:
                source[col] = pd.to_numeric(source[raw_col], errors="coerce")
    adj = build_pit_adjusted_ohlc(source, ex_rights_rows, as_of_date=as_of_date)
    out = source.copy()
    for col in ("open", "high", "low", "close"):
        out[f"raw_{col}"] = pd.to_numeric(source[col], errors="coerce")
        out[col] = pd.to_numeric(adj[f"adj_{col}"], errors="coerce")
    out.attrs["ex_rights_window"] = dict(adj.attrs.get("ex_rights_window") or {})
    return out


def ex_rights_window(frame: pd.DataFrame) -> Dict[str, Any]:
    window = dict(getattr(frame, "attrs", {}).get("ex_rights_window") or {})
    window.setdefault("in_fill_window", False)
    window.setdefault("days_since_ex", None)
    window.setdefault("latest_ex_date", None)
    window.setdefault("kind", None)
    window.setdefault("close_before", None)
    window.setdefault("ref_price", None)
    window.setdefault("dual_basis_note", "")
    window.setdefault("source", None)
    window.setdefault("official_ex", bool(window["latest_ex_date"] or window["in_fill_window"]) and not is_heuristic_event(window))
    return window


def _num(value: Any) -> Optional[float]:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num:
        return None
    return num
