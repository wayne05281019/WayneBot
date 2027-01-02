"""ChartPayload v2：只消費既有單一真相與官方柱，不另寫判斷大腦。"""
from __future__ import annotations

import os
import sqlite3
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd

from elliott_wave_engine import analyze_wave_structure, bear_five_stop_unconfirmed
from headless_core import attach_headless, emerging_liquidity_frozen, thumbnail_def
from intraday_coverage import (
    clean_session_bars,
    day_coverage,
    emerging_minutes_from_1m,
    load_native_minutes,
    resolve_mtf_bars,
    session_kind,
)
from phase3_eval import launch_allowed
from setup_scanner import latest_complete_date
from single_verdict import subwave_state, underlying_wave
from wave_core_guard import _readonly_sqlite_uri, get_effective_volume, load_market_regime_context, naked_k_classify
from wave_price_basis import build_pit_adjusted_ohlc, round_tw_tick, structure_frame

DAILY_BARS = 400
SCHEMA_VERSION = "2.1"
SCHEMA = SCHEMA_VERSION
_TX_DAY_SIDS = frozenset({"TX", "TXF1"})
_OTC_INDEX_SIDS = frozenset({"OTC", "TWOII", "TWC00"})
_TWII_SIDS = frozenset({"TWII", "^TWII"})


def _canonical_chart_sid(symbol: str) -> str:
    sid = str(symbol or "").strip().upper()
    if sid in _TX_DAY_SIDS:
        return "TX"
    if sid in _OTC_INDEX_SIDS:
        return "OTC"
    if sid in _TWII_SIDS:
        return "TWII"
    return sid


def _ymd(value: Any) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())[:8]


_RAW_RATIO_JUMP = 0.002
_CHART_RO_TIMEOUT_S = 0.5
_CHART_BUSY_MS = 500


def connect_chart_readonly(db_path: Any, timeout: float = _CHART_RO_TIMEOUT_S) -> sqlite3.Connection:
    """主圖讀庫：唯讀短逾時。寫鎖時快速拋錯，不准累加等到把執行緒卡死。"""
    raw = os.fspath(db_path) if not isinstance(db_path, str) else db_path
    if isinstance(raw, bytes):
        raw = os.fsdecode(raw)
    raw = str(raw or "")
    if raw == ":memory:" or raw.startswith(":memory:"):
        con = sqlite3.connect(raw, timeout=timeout)
    else:
        con = sqlite3.connect(_readonly_sqlite_uri(raw), uri=True, timeout=timeout)
    con.execute(f"PRAGMA busy_timeout={int(_CHART_BUSY_MS)}")
    con.execute("PRAGMA query_only=ON")
    return con


def _confirm_raw(frame: pd.DataFrame, confirm_px: Optional[float], market: str = "") -> Optional[float]:
    """填息窗內把還原確認價換回同一根的原始價。跨除息跳階改走 as_of 當期比。"""
    if confirm_px is None or frame is None or frame.empty or "raw_close" not in frame.columns:
        return confirm_px
    best_i = None
    best_gap = None
    for i in range(len(frame)):
        for col in ("close", "low", "high"):
            try:
                gap = abs(float(frame[col].iloc[i]) - float(confirm_px))
            except (TypeError, ValueError):
                continue
            if best_gap is None or gap < best_gap:
                best_gap = gap
                best_i = i
    if best_i is None:
        return confirm_px
    try:
        raw_c = float(frame["raw_close"].iloc[best_i])
        adj_c = float(frame["close"].iloc[best_i])
    except (TypeError, ValueError):
        return confirm_px
    if adj_c <= 0:
        return confirm_px
    analog_ratio = raw_c / adj_c
    asof_px = _asof_raw_level(frame, confirm_px, market)
    try:
        asof_ratio = float(asof_px) / float(confirm_px) if confirm_px and asof_px is not None else None
    except (TypeError, ValueError, ZeroDivisionError):
        asof_ratio = None
    if asof_ratio is not None and analog_ratio > 0 and asof_ratio > 0:
        if abs(analog_ratio - asof_ratio) / max(analog_ratio, asof_ratio) > _RAW_RATIO_JUMP:
            return asof_px
    return _tick(float(confirm_px) * analog_ratio, market)


def _asof_raw_level(frame: pd.DataFrame, adj_px: Optional[float], market: str = "") -> Optional[float]:
    """用 as_of 當期最後一根有效柱的 raw_close/adj_close 換算還原價。"""
    if adj_px is None:
        return None
    if frame is None or frame.empty or "raw_close" not in frame.columns or "close" not in frame.columns:
        return _tick(adj_px, market)
    for i in range(len(frame) - 1, -1, -1):
        try:
            raw_c = float(frame["raw_close"].iloc[i])
            adj_c = float(frame["close"].iloc[i])
        except (TypeError, ValueError):
            continue
        if raw_c > 0 and adj_c > 0:
            return _tick(float(adj_px) * raw_c / adj_c, market)
    return _tick(adj_px, market)


def guard_fill_window_raw(
    direction: Any,
    defense_raw: Optional[float],
    invalidation_raw: Optional[float],
    invalidation_adj: Optional[float],
    frame: pd.DataFrame,
    market: str = "",
) -> Optional[float]:
    """填息窗原始失效價若跨除權時代而違反多空方向，改用當期比值換算。"""
    if defense_raw is None or invalidation_raw is None:
        return invalidation_raw
    try:
        def_raw = float(defense_raw)
        inv_raw = float(invalidation_raw)
    except (TypeError, ValueError):
        return invalidation_raw
    is_bear = str(direction or "").lower() == "bear"
    violated = (is_bear and inv_raw < def_raw) or ((not is_bear) and inv_raw > def_raw)
    if not violated:
        return invalidation_raw
    return _asof_raw_level(frame, invalidation_adj, market)


def guard_fill_window_confirm_raw(
    direction: Any,
    defense_raw: Optional[float],
    invalidation_raw: Optional[float],
    confirm_raw: Optional[float],
    confirm_adj: Optional[float],
    frame: pd.DataFrame,
    market: str = "",
    *,
    defense_adj: Optional[float] = None,
) -> Optional[float]:
    """填息窗原始確認價若跨除權時代而倒掛多空順序，改用當期比值換算。"""
    if confirm_raw is None:
        return confirm_raw
    try:
        conf_raw = float(confirm_raw)
    except (TypeError, ValueError):
        return confirm_raw

    side = str(direction or "").lower()
    if side not in ("bear", "bull"):
        try:
            if confirm_adj is None or defense_adj is None:
                return confirm_raw
            side = "bear" if float(confirm_adj) <= float(defense_adj) else "bull"
        except (TypeError, ValueError):
            return confirm_raw

    def _above(other: Optional[float]) -> bool:
        if other is None:
            return False
        try:
            return conf_raw > float(other) + 1e-9
        except (TypeError, ValueError):
            return False

    def _below(other: Optional[float]) -> bool:
        if other is None:
            return False
        try:
            return conf_raw < float(other) - 1e-9
        except (TypeError, ValueError):
            return False

    if side == "bear":
        violated = _above(defense_raw) or _above(invalidation_raw)
    else:
        violated = _below(defense_raw) or _below(invalidation_raw)
    if not violated:
        return confirm_raw
    return _asof_raw_level(frame, confirm_adj, market)


def _tick(value: Any, market: str = "") -> Optional[float]:
    try:
        px = float(value)
    except (TypeError, ValueError):
        return None
    if px <= 0 or px != px:
        return None
    out = float(round_tw_tick(px, market=market))
    return out if out > 0 else None


def _name(symbol: str, db_path: str) -> str:
    sid = _canonical_chart_sid(symbol)
    if sid in {"TX"}:
        return "台指期(日盤)"
    if sid in {"OTC"}:
        return "櫃買指數"
    if sid in {"TWII"}:
        return "加權指數"
    # 名錄表排在 emerging_quotes 之前：興櫃 CSV 來源的舊列會寫英文簡稱。
    try:
        con = connect_chart_readonly(db_path)
        for sql in (
            "SELECT name FROM stocks WHERE stock_id=? LIMIT 1",
            "SELECT stock_name FROM daily_quotes WHERE stock_id=? ORDER BY date DESC LIMIT 1",
            "SELECT stock_name FROM stock_universe WHERE stock_id=? LIMIT 1",
            "SELECT stock_name FROM stock_directory WHERE stock_id=? LIMIT 1",
            "SELECT stock_name FROM emerging_quotes WHERE stock_id=? ORDER BY date DESC LIMIT 1",
        ):
            try:
                row = con.execute(sql, (symbol,)).fetchone()
            except sqlite3.Error:
                row = None
            if row and row[0]:
                con.close()
                return str(row[0])
        con.close()
    except Exception:
        pass
    return str(symbol)


def is_etf_symbol(symbol: str, db_path: Any, market: str = "") -> bool:
    """ETF 判斷唯一口徑：terminal-v2 報價列與 ChartPayload meta 共用。指數一律 False。"""
    sid = str(symbol or "").strip().upper()
    if not sid or str(market or "").strip().lower() == "index" or sid in {
        "TWII", "OTC", "TWOII", "^TWII", "SOX", "^SOX", "TX", "TXF1", "TWC00",
    }:
        return False
    try:
        from universe import card_asset_type, is_etf_asset

        return bool(is_etf_asset(card_asset_type(sid, db_path), sid))
    except Exception:
        return False


_LISTED_TYPES = {"TWSE", "TW", "OTC", "TWO", "TPEX"}


def _listed_market(symbol: str, db_path: str) -> str:
    """興櫃轉上市櫃後 emerging_quotes 仍留舊列：上市櫃身分以 stock_universe 或較新的 daily_quotes 為準。"""
    try:
        con = connect_chart_readonly(db_path)
        try:
            n_daily, daily_max = con.execute(
                "SELECT COUNT(*), MAX(date) FROM daily_quotes WHERE stock_id=?", (symbol,),
            ).fetchone()
            if not n_daily:
                return ""
            row = con.execute(
                "SELECT market FROM daily_quotes WHERE stock_id=? ORDER BY date DESC LIMIT 1", (symbol,),
            ).fetchone()
            daily_mkt = str((row or [""])[0] or "").upper()
            try:
                em_max = (con.execute("SELECT MAX(date) FROM emerging_quotes WHERE stock_id=?", (symbol,)).fetchone() or [None])[0]
            except sqlite3.Error:
                em_max = None
            try:
                uni = con.execute("SELECT market_type FROM stock_universe WHERE stock_id=? LIMIT 1", (symbol,)).fetchone()
            except sqlite3.Error:
                uni = None
        finally:
            con.close()
    except Exception:
        return ""
    if daily_mkt in {"EM", "EMERGING"}:
        return ""
    uni_mkt = str((uni or [""])[0] or "").upper()
    newer = em_max is None or _ymd(daily_max) >= _ymd(em_max)
    if uni_mkt not in _LISTED_TYPES and not newer:
        return ""
    mkt = uni_mkt if uni_mkt in _LISTED_TYPES else daily_mkt
    return "tpex" if mkt in {"OTC", "TWO", "TPEX"} else "twse"


def _market_code(symbol: str, db_path: str) -> str:
    sid = str(symbol or "").strip().upper()
    if sid in {"TWII", "OTC", "TWOII", "SOX", "^TWII"} | _TX_DAY_SIDS | _OTC_INDEX_SIDS:
        return "index"
    listed = _listed_market(symbol, db_path)
    if listed:
        return listed
    try:
        con = connect_chart_readonly(db_path)
        hit = con.execute("SELECT 1 FROM emerging_quotes WHERE stock_id=? LIMIT 1", (symbol,)).fetchone()
        con.close()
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


def _tick_market(market: str, symbol: str) -> str:
    sid = str(symbol).upper()
    if market == "index" or sid in {"TWII", "OTC", "TWOII"} | _TX_DAY_SIDS | _OTC_INDEX_SIDS:
        return "TWII"
    return ""


def _load_daily(symbol: str, db_path: str, as_of: str, *, limit: Optional[int] = DAILY_BARS) -> pd.DataFrame:
    sid = _canonical_chart_sid(symbol)
    con = connect_chart_readonly(db_path)
    try:
        if sid in {"TX"}:
            frame = pd.read_sql_query(
                "SELECT date, open, high, low, close, volume, pct_change FROM futures_daily "
                "WHERE symbol=? AND session=? AND close>0 ORDER BY date",
                con,
                params=("TX", "regular"),
            )
        elif sid in {"TWII", "OTC"}:
            frame = pd.read_sql_query(
                "SELECT date, open, high, low, close, volume FROM index_daily WHERE symbol=? AND close>0 ORDER BY date",
                con,
                params=(sid,),
            )
        elif _market_code(symbol, db_path) == "emerging":
            frame = pd.read_sql_query(
                "SELECT date, open, high, low, close, volume FROM emerging_quotes WHERE stock_id=? ORDER BY date",
                con,
                params=(symbol,),
            )
        else:
            frame = pd.read_sql_query(
                "SELECT date, open, high, low, close, volume FROM daily_quotes WHERE stock_id=? ORDER BY date",
                con,
                params=(symbol,),
            )
    except sqlite3.Error:
        frame = pd.DataFrame()
    finally:
        con.close()
    if frame.empty:
        return frame
    frame["date"] = frame["date"].map(_ymd)
    if as_of:
        frame = frame[frame["date"] <= as_of]
    if limit:
        frame = frame.tail(int(limit))
    frame = frame.reset_index(drop=True)
    for col in ("open", "high", "low", "close", "volume"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame = frame.dropna(subset=["close"])
    if not frame.empty:
        close = frame["close"]
        for col in ("open", "high", "low"):
            frame[col] = frame[col].fillna(close)
    return frame


def _events(symbol: str, db_path: str, as_of: str) -> List[Dict[str, Any]]:
    if _market_code(symbol, db_path) in {"index", "emerging"}:
        return []
    try:
        con = connect_chart_readonly(db_path)
        rows = con.execute(
            "SELECT stock_id, ex_date, kind, close_before, ref_price, factor, source FROM ex_rights WHERE stock_id=?",
            (symbol,),
        ).fetchall()
        con.close()
    except Exception:
        return []
    out = []
    for rec in rows:
        day = _ymd(rec[1])
        if day and as_of and day > as_of:
            continue
        out.append({
            "stock_id": rec[0], "ex_date": day, "kind": rec[2],
            "close_before": rec[3], "ref_price": rec[4], "factor": rec[5], "source": rec[6],
        })
    return out


def _iso(ts: str) -> str:
    digits = "".join(ch for ch in str(ts or "") if ch.isdigit())
    if len(digits) >= 12:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]} {digits[8:10]}:{digits[10:12]}"
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return str(ts or "")


def _event_flags(frame: pd.DataFrame, idx: int, naked: Dict[str, Any], window: Dict[str, Any], disposition: bool) -> List[str]:
    flags: List[str] = []
    day = _ymd(frame["date"].iloc[idx])
    if window.get("latest_ex_date") and _ymd(window.get("latest_ex_date")) == day:
        flags.append("ex_date")
    if window.get("in_fill_window"):
        flags.append("in_fill_window")
    if disposition:
        flags.append("disposition")
    if naked.get("locked_up"):
        flags.append("locked_up")
    if naked.get("locked_dn"):
        flags.append("locked_dn")
    vol = frame["volume"].astype(float)
    if idx >= 1:
        prior = vol.iloc[max(0, idx - 60):idx]
        if len(prior) and float(vol.iloc[idx]) >= float(prior.max()):
            flags.append("gigavol_60d")
    return flags


def _index_px(value: Any, market: str) -> float:
    try:
        px = float(value)
    except (TypeError, ValueError):
        return 0.0
    if px != px:
        return 0.0
    if market == "index":
        return float(round_tw_tick(px, market="TWII"))
    return px


def disposition_intervals(symbol: str, db_path: str, as_of: str) -> Optional[List[Tuple[str, str]]]:
    """截至 as_of 已公告的處置區間 [start, end]，唯讀。沒有 disposition_notices 表時回 None。"""
    day = _ymd(as_of)
    try:
        con = connect_chart_readonly(db_path)
    except sqlite3.Error:
        return None
    try:
        rows = con.execute(
            "SELECT start_ymd, end_ymd FROM disposition_notices WHERE stock_id=?",
            (str(symbol or "").strip(),),
        ).fetchall()
    except sqlite3.Error:
        return None
    finally:
        con.close()
    out = []
    for start, end in rows:
        s, e = _ymd(start), _ymd(end)
        if s and e and (not day or s <= day):
            out.append((s, e))
    return sorted(set(out))


def _bar_disposition(
    raw: pd.DataFrame,
    i: int,
    *,
    disposition: bool,
    intervals: Optional[Sequence[Tuple[str, str]]],
    disp_info: Any,
) -> Any:
    """逐根點時處置：只認該根落在已知處置區間內；無區間明細時只有最後一根沿用呼叫端旗標。"""
    day = _ymd(raw["date"].iloc[i])
    last = i == len(raw) - 1
    hit = next(((s, e) for s, e in (intervals or []) if s <= day <= e), None)
    if hit is None and disposition and last:
        start = str(getattr(disp_info, "start_ymd", "") or "") or day
        hit = (start, str(getattr(disp_info, "end_ymd", "") or "") or day)
    post = 0
    if hit is None:
        ended = [e for _, e in (intervals or []) if e < day]
        if ended:
            end = max(ended)
            dates = raw["date"].iloc[: i + 1].map(_ymd)
            post = int(((dates > end) & (dates <= day)).sum())
        elif last and not intervals:
            post = int(getattr(disp_info, "post_disposition_days", 0) or 0)
    return SimpleNamespace(
        is_disposition=hit is not None,
        post_disposition_days=post if 1 <= post <= 3 else 0,
        start_ymd=hit[0] if hit else "",
        end_ymd=hit[1] if hit else "",
        start_date=hit[0] if hit else "",
    )


def _daily_bars(
    raw: pd.DataFrame,
    adj: pd.DataFrame,
    *,
    market: str,
    disposition: bool,
    window: Dict[str, Any],
    disp_info: Any = None,
    intervals: Optional[Sequence[Tuple[str, str]]] = None,
) -> List[Dict[str, Any]]:
    mkt = "EM" if market == "emerging" else "TWSE"
    out = []
    # 逐根取值時 pandas 會深拷貝 attrs；逐根判讀用不到它，先拿掉。
    if getattr(raw, "attrs", None):
        raw = raw.copy(deep=False)
        raw.attrs = {}
    if getattr(adj, "attrs", None):
        adj = adj.copy(deep=False)
        adj.attrs = {}
    for i in range(len(raw)):
        bar_disp = _bar_disposition(raw, i, disposition=disposition, intervals=intervals, disp_info=disp_info)
        vol = get_effective_volume(raw, i, bar_disp, market_type=mkt)
        naked = naked_k_classify(raw, i, market_type=mkt, disp_info=bar_disp, ex_rights_window=window)
        day = _ymd(raw["date"].iloc[i])
        out.append({
            "trade_date": day,
            "timestamp": _iso(day),
            "ohlc_raw": {
                "o": _index_px(raw["open"].iloc[i], market), "h": _index_px(raw["high"].iloc[i], market),
                "l": _index_px(raw["low"].iloc[i], market), "c": _index_px(raw["close"].iloc[i], market),
            },
            "ohlc_adj": {
                "o": _index_px(adj["open"].iloc[i], market), "h": _index_px(adj["high"].iloc[i], market),
                "l": _index_px(adj["low"].iloc[i], market), "c": _index_px(adj["close"].iloc[i], market),
            },
            "volume": float(raw["volume"].iloc[i] or 0),
            "est_volume": float(vol.get("effective_vol") or raw["volume"].iloc[i] or 0),
            "vr5": vol.get("vr5"),
            "vr20": vol.get("vr20"),
            "vol_reliable": bool(vol.get("vol_reliable")),
            "naked_k_tag": naked.get("code"),
            "bar_role": "regular",
            "dvr": vol.get("dvr"),
            "shrink": None if vol.get("shrink") is None else round(float(vol.get("shrink")), 4),
            "event_flags": _event_flags(raw, i, naked, window, bool(bar_disp.is_disposition)),
        })
    return out


# 分 K 收盤偏離日 K 原始收盤超過一成（漲跌幅上限），代表來源自帶另一套還原比例。
MINUTE_SOURCE_TOL = 0.11


def minute_adj_factors(bars: Sequence[Dict[str, Any]], daily: Dict[str, Tuple[float, float]]) -> Dict[str, float]:
    """分 K 換到日 K 還原價的逐日乘數。daily＝{日: (原始收, 還原收)}。

    只處理有還原的日子。外部來源自帶的還原比例和官方不同時，同一段還原比例共用一個乘數，對齊日 K 還原收盤。
    """
    last: Dict[str, float] = {}
    for bar in bars or []:
        close = _finite(bar.get("c"))
        if close and close > 0:
            last[_ymd(bar.get("t"))] = close
    groups: Dict[float, List[Tuple[str, float, float, float]]] = {}
    for day, close in last.items():
        raw_c, adj_c = daily.get(day) or (0.0, 0.0)
        if not (raw_c and adj_c and raw_c > 0 and adj_c > 0) or abs(adj_c / raw_c - 1.0) < 1e-6:
            continue
        groups.setdefault(round(adj_c / raw_c, 4), []).append((day, close, raw_c, adj_c))
    out: Dict[str, float] = {}
    for rows in groups.values():
        drift = sorted(close / raw_c for _, close, raw_c, _ in rows)[len(rows) // 2]
        scale = 1.0 / drift if abs(drift - 1.0) > MINUTE_SOURCE_TOL else 1.0
        out.update({day: adj_c / raw_c * scale for day, _, raw_c, adj_c in rows})
    return out


def foreign_minute_factors(factors: Dict[str, float], daily: Dict[str, Tuple[float, float]]) -> Dict[str, float]:
    """來源本身就不是原始價的日子；回傳換回官方原始價的乘數。

    前端分 K 圖畫原始價，疊到日 K 時自己乘一次還原比例，所以分 K 的 ohlc_raw 一律是官方原始價。
    """
    out = {}
    for d, f in factors.items():
        scale = f / (daily[d][1] / daily[d][0])
        if abs(scale - 1.0) > 0.01:
            out[d] = scale
    return out


def adjust_minutes(bars: Sequence[Dict[str, Any]], factors: Dict[str, float]) -> List[Dict[str, Any]]:
    if not factors:
        return list(bars or [])
    out = []
    for bar in bars or []:
        fac = factors.get(_ymd(bar.get("t")))
        if fac is None:
            out.append(bar)
            continue
        out.append({**bar, **{k: round(float(bar[k]) * fac, 4) for k in ("o", "h", "l", "c") if bar.get(k) is not None}})
    return out


def _daily_close_pairs(daily_adj: pd.DataFrame) -> Dict[str, Tuple[float, float]]:
    if daily_adj is None or daily_adj.empty or "raw_close" not in daily_adj.columns:
        return {}
    return {
        _ymd(d): (_finite(r) or 0.0, _finite(a) or 0.0)
        for d, r, a in zip(daily_adj["date"].tolist(), daily_adj["raw_close"].tolist(), daily_adj["close"].tolist())
    }


def _official_minutes(
    bars: Sequence[Dict[str, Any]], pairs: Dict[str, Tuple[float, float]],
) -> Tuple[Sequence[Dict[str, Any]], Dict[str, float]]:
    """回傳（官方原始價分 K, 換到日 K 還原價的逐日乘數）。"""
    factors = minute_adj_factors(bars, pairs)
    foreign = foreign_minute_factors(factors, pairs)
    if not foreign:
        return bars, factors
    official = {d: pairs[d][1] / pairs[d][0] for d in foreign}
    return adjust_minutes(bars, foreign), {**factors, **official}


def _minute_payload(bars: Sequence[Dict[str, Any]], daily_adj: pd.DataFrame, *, market: str = "") -> List[Dict[str, Any]]:
    bars, factor_by_day = _official_minutes(bars, _daily_close_pairs(daily_adj))
    frame = pd.DataFrame([
        {
            "date": _ymd(bar.get("t")),
            "open": float(bar["o"]),
            "high": float(bar["h"]),
            "low": float(bar["l"]),
            "close": float(bar["c"]),
            "volume": float(bar.get("v") or 0),
        }
        for bar in bars
    ])
    mkt = "EM" if market == "emerging" else "TWSE"
    out = []
    for i, bar in enumerate(bars):
        day = _ymd(bar.get("t"))
        fac = float(factor_by_day.get(day) or 1.0)
        raw = {"o": _index_px(bar["o"], market), "h": _index_px(bar["h"], market), "l": _index_px(bar["l"], market), "c": _index_px(bar["c"], market)}
        vol = get_effective_volume(frame, i, market_type=mkt) if not frame.empty else {}
        naked = naked_k_classify(frame, i, market_type=mkt) if not frame.empty else {}
        flags = []
        if naked.get("locked_up"):
            flags.append("locked_up")
        if naked.get("locked_dn"):
            flags.append("locked_dn")
        out.append({
            "trade_date": day,
            "timestamp": _iso(str(bar.get("t") or "")),
            "ohlc_raw": raw,
            "ohlc_adj": {k: raw[k] * fac for k in raw},
            "volume": float(bar.get("v") or 0),
            "est_volume": float(vol.get("effective_vol") or bar.get("v") or 0),
            "vr5": vol.get("vr5"),
            "vr20": vol.get("vr20"),
            "vol_reliable": bool(vol.get("vol_reliable")),
            "naked_k_tag": naked.get("code"),
            "bar_role": bar.get("bar_role") or "regular",
            "event_flags": flags,
        })
    return out


def _aligned_pattern(res: Any, direction: Any) -> Any:
    """型態方向與主判相反時，不讓它的頸線與線段上圖。"""
    pattern = getattr(res, "chart_pattern", None)
    if pattern is None or {str(getattr(pattern, "side", "")), str(direction or "")} == {"bull", "bear"}:
        return None
    return pattern


_BOUND_CODES = {
    "DOUBLE_BOTTOM", "DOUBLE_TOP", "TRIPLE_BOTTOM", "TRIPLE_TOP",
    "HS_BOTTOM", "HS_TOP", "BROKEN_BOTTOM", "BROKEN_TOP",
    "V_BOTTOM", "V_TOP", "TRI_SYM", "TRI_ASC", "TRI_DESC",
    "WEDGE_FALLING", "WEDGE_RISING", "BOX_RANGE",
    "BOX_ACCUMULATION", "BOX_CONTINUATION", "BOX_DISTRIBUTION",
    "GAP_BREAKAWAY", "GAP_MEASURING", "GAP_EXHAUSTION",
}


def _bar_clock(ts: Any) -> str:
    digits = "".join(ch for ch in str(ts or "") if ch.isdigit())
    if len(digits) >= 12:
        return digits[8:12]
    return digits[-4:] if len(digits) >= 4 else ""


def align_15m_session_tail(
    bars: Sequence[Dict[str, Any]],
    *,
    market: str = "",
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """統一 15 分末桶標籤為收盤 13:30，並拿掉無量幽靈尾桶。不把最後一筆真實成交量洗成 0。"""
    kind = session_kind(market)
    note: Dict[str, Any] = {"aligned_close_label": False, "dropped_zero_tail": 0}
    rows = [dict(b) for b in (bars or []) if isinstance(b, dict)]
    if kind in {"emerging", "us"} or not rows:
        return rows, note
    dropped = 0
    while len(rows) >= 2:
        last = rows[-1]
        clock = _bar_clock(last.get("t"))
        vol = float(last.get("v") or 0)
        if clock == "1330" and vol <= 0:
            rows.pop()
            dropped += 1
            continue
        o, h, lo, c = last.get("o"), last.get("h"), last.get("l"), last.get("c")
        if clock in {"1315", "1330"} and vol <= 0 and o == h == lo == c:
            prev_vol = float(rows[-2].get("v") or 0)
            if prev_vol > 0:
                rows.pop()
                dropped += 1
                continue
        break
    note["dropped_zero_tail"] = dropped
    last = rows[-1]
    clock = _bar_clock(last.get("t"))
    day = _ymd(last.get("t"))
    if clock == "1315" and day:
        last = dict(last)
        last["t"] = f"{day}1330"
        last["bucket_start"] = f"{day}1315"
        last["label_clock"] = "13:30"
        last["bar_role"] = last.get("bar_role") or "session_close"
        rows[-1] = last
        note["aligned_close_label"] = True
    return rows, note


def minute_completeness_note(
    *,
    market: str,
    is_etf: bool,
    bars15: Sequence[Any],
    bars60: Sequence[Any],
    native_15_count: int,
) -> Dict[str, Any]:
    n15 = len(list(bars15 or []))
    n60 = len(list(bars60 or []))
    out: Dict[str, Any] = {
        "count_15m": n15,
        "count_60m": n60,
        "native_15m_rows": int(native_15_count),
        "incomplete": False,
        "note": None,
    }
    if market in {"index"}:
        return out
    if int(native_15_count) <= 0 and n15 == 0:
        out["incomplete"] = True
        out["note"] = (
            "minute_bars 沒有 15 分列，不是 payload 誤裁；"
            f"60 分當日可見 {n60} 根。ETF／個股若原始庫只有整點 60 分，前端不要發明 15 分 K。"
            if is_etf or n60
            else "minute_bars 沒有 15 分列。"
        )
    return out


_BOTTOM_CODES = {"DOUBLE_BOTTOM", "TRIPLE_BOTTOM", "HS_BOTTOM", "BROKEN_BOTTOM", "V_BOTTOM"}
_TOP_CODES = {"DOUBLE_TOP", "TRIPLE_TOP", "HS_TOP", "BROKEN_TOP", "V_TOP"}
_RAIL_CODES = {"TRI_SYM", "TRI_ASC", "TRI_DESC", "WEDGE_FALLING", "WEDGE_RISING"}


def _pattern_points(pattern: Any, n: int) -> List[Tuple[int, float, str]]:
    out = []
    for item in list(getattr(pattern, "points", None) or []):
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        try:
            idx, px = int(item[0]), float(item[1])
        except (TypeError, ValueError):
            continue
        if 0 <= idx < n and px > 0 and px == px:
            out.append((idx, px, str(item[2]) if len(item) > 2 else ""))
    return sorted(out, key=lambda p: p[0])


def _pattern_lines(lines: Any, n: int) -> List[Tuple[Tuple[int, float], Tuple[int, float], str]]:
    """攤平型態線段；接受 (兩端點, 標籤)、兩端點，或外層再包一層的寫法。"""
    def end(item):
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            try:
                idx, px = int(item[0]), float(item[1])
            except (TypeError, ValueError):
                return None
            if 0 <= idx < n and px > 0 and px == px:
                return idx, px
        return None

    out = []
    for line in list(lines or []):
        if not isinstance(line, (list, tuple)):
            continue
        if len(line) == 2 and isinstance(line[1], str):
            ends, lab = line
            if isinstance(ends, (list, tuple)) and len(ends) == 2 and end(ends[0]) and end(ends[1]):
                out.append((end(ends[0]), end(ends[1]), lab))
        elif len(line) == 2 and end(line[0]) and end(line[1]):
            out.append((end(line[0]), end(line[1]), ""))
        else:
            out.extend(_pattern_lines(line, n))
    return out


def _rail_pair(points, lines, *, upper: bool):
    """取軌道上最後兩個實際轉折點；不足兩點才用原始擬合線。"""
    tag, lead = ("上軌", "起跌頂") if upper else ("下軌", "起漲底")
    named = [(i, px) for i, px, lab in points if lab.startswith(tag)]
    if len(named) < 2:
        named = [(i, px) for i, px, lab in points if lab.startswith((tag, lead))]
    if len(named) >= 2 and named[-1][0] > named[-2][0]:
        return named[-2], named[-1]
    for a, b, lab in lines:
        if lab == tag and b[0] > a[0]:
            return a, b
    return None


def build_pattern_bound(
    pattern: Any,
    frame: pd.DataFrame,
    *,
    primary_code: str = "",
    tick_market: str = "",
) -> Optional[Dict[str, Any]]:
    """型態邊界唯一來源：上緣、下緣、頸線各一條，圖上線段也由這份產生。界線無效就不畫。"""
    code = str(primary_code or getattr(pattern, "code", "") or "")
    if code not in _BOUND_CODES:
        return None
    if frame is None or getattr(frame, "empty", True):
        return None
    own = str(getattr(pattern, "code", "") or "") if pattern is not None else ""
    if own and own != code:
        pattern = None
    n = len(frame)
    last = n - 1
    name = str(getattr(pattern, "name", "") or code)
    points = _pattern_points(pattern, n)
    lines = _pattern_lines(getattr(pattern, "lines", None), n)
    neck = _tick(getattr(pattern, "neck", None), tick_market)
    derived = False

    def day(i: int) -> str:
        return _ymd(frame["date"].iloc[max(0, min(int(i), last))]) if "date" in frame.columns else ""

    def missing(note: str = "原始型態未附可畫座標，未捏造點位") -> Dict[str, Any]:
        return {"code": code, "name_zh": name, "missing_coords": True, "note": note}

    def edge(role: str, i0: int, p0: float, i1: int, p1: float, side: str) -> Dict[str, Any]:
        return {"role": role, "side": side, "start_date": day(i0), "start_px": p0, "end_date": day(i1), "end_px": p1}

    def flat(role: str, i0: int, px: float, side: str) -> Dict[str, Any]:
        return edge(role, min(i0, max(0, last - 1)), px, last, px, side)

    if code in _RAIL_CODES:
        up, dn = _rail_pair(points, lines, upper=True), _rail_pair(points, lines, upper=False)
        if up is None or dn is None:
            return missing()
        (u0, u1), (d0, d1) = [[(i, _tick(px, tick_market)) for i, px in pair] for pair in (up, dn)]
        if None in (u0[1], u1[1], d0[1], d1[1]) or u1[1] < d1[1]:
            return missing("上下軌交錯，不畫型態邊界")
        edges = [edge("上軌", *u0, *u1, "upper"), edge("下軌", *d0, *d1, "lower")]
        upper, lower, neck = u1[1], d1[1], None
        start, end = min(u0[0], d0[0]), max(u1[0], d1[0])
    elif code.startswith("BOX"):
        tops = [a[1] for a, _b, lab in lines if lab == "箱頂"]
        bots = [a[1] for a, _b, lab in lines if lab == "箱底"]
        if tops and bots:
            upper, lower = _tick(tops[0], tick_market), _tick(bots[0], tick_market)
            start = min(a[0] for a, _b, _lab in lines)
        else:
            seg = frame.tail(40)
            try:
                upper, lower = _tick(seg["high"].max(), tick_market), _tick(seg["low"].min(), tick_market)
            except (TypeError, ValueError, KeyError):
                return None
            start, derived = n - len(seg), True
        if upper is None or lower is None or upper <= lower:
            return missing("箱體上下緣無效，不畫型態邊界")
        # 箱頂本身已是上緣；只有落在箱內的中軸才另畫一條頸線。
        neck = neck if neck is not None and lower < neck < upper else None
        end = last
        edges = [flat("箱頂", start, upper, "upper"), flat("箱底", start, lower, "lower")]
        if neck is not None:
            edges.append(flat("頸線", start, neck, "neck"))
    elif code.startswith("GAP_"):
        if pattern is None or n < 2:
            return missing()
        prev_h, prev_l = float(frame["high"].iloc[-2]), float(frame["low"].iloc[-2])
        now_h, now_l = float(frame["high"].iloc[-1]), float(frame["low"].iloc[-1])
        if now_l > prev_h:
            upper, lower = _tick(now_l, tick_market), _tick(prev_h, tick_market)
        elif now_h < prev_l:
            upper, lower = _tick(prev_l, tick_market), _tick(now_h, tick_market)
        else:
            return missing("最近兩根日 K 沒有缺口，不畫型態邊界")
        if upper is None or lower is None or upper <= lower:
            return missing("缺口上下緣無效，不畫型態邊界")
        neck, start, end = None, last - 1, last
        edges = [flat("缺口上緣", start, upper, "upper"), flat("缺口下緣", start, lower, "lower")]
    else:
        bottom = code in _BOTTOM_CODES
        if neck is None:
            neck_line = next((b for _a, b, lab in lines if lab == "頸線"), None)
            neck = _tick(neck_line[1], tick_market) if neck_line else None
        if neck is None or not points:
            return missing()
        pivot = (min if bottom else max)(points, key=lambda p: p[1])
        extreme = _tick(pivot[1], tick_market)
        upper, lower = (neck, extreme) if bottom else (extreme, neck)
        if extreme is None or upper <= lower:
            return missing("頸線與型態極值位置不合理，不畫型態邊界")
        start = min([p[0] for p in points] + [a[0] for a, _b, _lab in lines])
        end = last
        if bottom:
            edges = [flat("頸線", start, upper, "upper"), flat("下緣支撐", start, lower, "lower")]
        else:
            edges = [flat("上緣壓力", start, upper, "upper"), flat("頸線", start, lower, "lower")]
        edges[1 if bottom else 0]["pivot_date"] = day(pivot[0])
    return {
        "code": code,
        "name_zh": name,
        "start_date": day(start),
        "end_date": day(end),
        "upper_px": upper,
        "lower_px": lower,
        "neck_px": neck,
        "line_roles": [edges[0]["role"], edges[1]["role"]],
        "shape": "sloped" if code in _RAIL_CODES else "flat",
        "edges": edges,
        "confirmed": bool(getattr(pattern, "confirmed", False)),
        "derived_from_window": derived,
        "missing_coords": False,
    }


def pattern_bound_segments(bound: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """圖上的型態線段只從 pattern_bound 產生，價格與邊界完全相同。"""
    if not bound or bound.get("missing_coords"):
        return []
    sloped = bound.get("shape") == "sloped"
    status = "confirmed" if bound.get("confirmed") else "candidate_or_active"
    segs = []
    for i, e in enumerate(bound.get("edges") or []):
        kind = {"upper": "TOP", "lower": "BOTTOM"}.get(e["side"], "BOUND")
        ends = []
        for which in ("start", "end"):
            d, px = e[f"{which}_date"], e[f"{which}_px"]
            pt = _point(_iso(d), d, px, kind if sloped else "BOUND", e["role"])
            if not sloped:
                # 水平邊界的名稱與價格已由畫布標一次，端點不再重複標字。
                pt["label"] = pt["display_text"] = ""
            ends.append(pt)
        seg = {
            "id": f"pattern_bound-{i}",
            "layer": "pattern_bound",
            "source_tf": "D",
            "status": status,
            "style_hint": "solid" if status == "confirmed" else "dashed",
            "price_basis": "adj",
            "role": e["role"],
            "start_date": e["start_date"],
            "end_date": e["end_date"],
            "start_px": e["start_px"],
            "end_px": e["end_px"],
            "start_point": ends[0],
            "end_point": ends[1],
        }
        if e.get("pivot_date"):
            seg["pivot_date"], seg["pivot_kind"] = e["pivot_date"], kind
        segs.append(seg)
    return segs


def _bound_pattern(res: Any, frame: pd.DataFrame, primary: str, direction: Any, *, disposition: bool, lots: Any) -> Any:
    """主判是型態時，找回同一個型態物件；主判不是型態時沿用同向的底層型態。"""
    pattern = _aligned_pattern(res, direction)
    if primary not in _BOUND_CODES:
        code = str(getattr(pattern, "code", "") or "")
        return None if code.startswith("GAP_") else pattern
    if pattern is not None and str(getattr(pattern, "code", "")) == primary:
        return pattern
    if frame is None or len(frame) < 40:
        return None
    try:
        from chart_patterns import _collect_hits, _pv

        pv, _ = _pv(frame)
        hits = [h for h in _collect_hits(frame, pv, True, disposition, lots) if h.code == primary and h.phase != "rejected"]
    except Exception:
        return None
    hits = [h for h in hits if {str(h.side), str(direction or "")} != {"bull", "bear"}]
    return max(hits, key=lambda h: (h.confirmed, h.last_idx)) if hits else None


def fib_from_bars(fib_pack: Optional[Dict[str, Any]], bars_daily: Sequence[Dict[str, Any]], *, bull: bool) -> Optional[Dict[str, Any]]:
    """黃金切割錨點一律取自送給畫布的 bars_daily 還原價：低錨＝該日最低價，高錨＝該日最高價。"""
    if not fib_pack:
        return None
    rows = []
    for bar in bars_daily or []:
        ohlc = bar.get("ohlc_adj") or {}
        hi, lo, d = _finite(ohlc.get("h")), _finite(ohlc.get("l")), _ymd(bar.get("trade_date"))
        if d and hi and lo and hi > 0 and lo > 0:
            rows.append((d, hi, lo))
    if len(rows) < 10:
        return None
    direction = fib_pack.get("direction")
    if direction in ("回檔觀察", "反彈壓力"):
        bull = direction == "回檔觀察"

    def extremes(look: int) -> Tuple[int, int]:
        idx = range(max(0, len(rows) - look), len(rows))
        return min(idx, key=lambda i: rows[i][2]), max(idx, key=lambda i: rows[i][1])

    lo_i, hi_i = extremes(60)
    ordered = lo_i < hi_i if bull else hi_i < lo_i
    if len(rows) < 15 or not ordered:
        lo_i, hi_i = extremes(20)
    else:
        a, b = (rows[lo_i][2], rows[hi_i][1]) if bull else (rows[hi_i][1], rows[lo_i][2])
        if abs(b - a) / a < 0.01:
            lo_i, hi_i = extremes(20)
    lo_d, lo_px = rows[lo_i][0], rows[lo_i][2]
    hi_d, hi_px = rows[hi_i][0], rows[hi_i][1]
    if hi_px <= lo_px:
        return None
    from fib_projection_engine import retrace_levels

    retr = retrace_levels(lo_px, hi_px) if bull else retrace_levels(hi_px, lo_px)
    ratios = {k: retr.get(k) for k in ("0.382", "0.500", "0.618", "0.786")}
    from structure_readout import fib_guide_for

    last = next((b for b in reversed(bars_daily) if _ymd(b.get("trade_date")) == rows[-1][0]), {})
    guide = fib_guide_for(
        low_date=lo_d, low_px=lo_px, high_date=hi_d, high_px=hi_px, ratios=ratios, bull=bull,
        close=(last.get("ohlc_adj") or {}).get("c"),
    )
    return {
        "anchor_low_date": lo_d,
        "anchor_low_px": lo_px,
        "anchor_high_date": hi_d,
        "anchor_high_px": hi_px,
        "direction": "回檔觀察" if bull else "反彈壓力",
        "ratios": ratios,
        "fib_guide": guide,
        "clusters": fib_pack.get("clusters") or [],
    }


def vol_gap_15m(day_volumes: Sequence[Any], daily_vol: Any, *, auction_missing: bool = False) -> Dict[str, Any]:
    """15 分 K 當日量加總與官方日量的差距。只說明，不補量。"""
    total = float(sum(_finite(v) or 0.0 for v in day_volumes or []))
    daily = _finite(daily_vol)
    if total <= 0 or not daily or daily <= 0:
        return {"vol_15m_sum": None, "vol_15m_ratio": None, "vol_15m_gap_note": None}
    ratio = round(total / daily, 4)
    note = None
    if ratio < 0.95:
        cause = "分 K 來源未含收盤集合競價，也可能不含盤後與零股" if auction_missing else "分 K 來源可能未含收盤集合競價、盤後與零股"
        note = f"15 分 K 量加總 {total:,.0f}，為官方日量 {daily:,.0f} 的 {ratio * 100:.1f}%；{cause}，差額不補，以官方日量為準。"
    elif ratio > 1.05:
        note = f"15 分 K 量加總 {total:,.0f}，高於官方日量 {daily:,.0f}，兩者統計口徑不同，以官方日量為準。"
    return {"vol_15m_sum": round(total, 3), "vol_15m_ratio": ratio, "vol_15m_gap_note": note}


def _pin_price(frame: pd.DataFrame, idx: int, kind: str) -> Tuple[float, str]:
    i = max(0, min(int(idx), len(frame) - 1))
    if str(kind).upper().startswith("H") or str(kind).upper() == "TOP":
        return float(frame["high"].iloc[i]), "TOP"
    return float(frame["low"].iloc[i]), "BOTTOM"


def _circled_wave_label(n: int) -> str:
    if 1 <= n <= 20:
        return chr(0x2460 + n - 1)
    return str(n)


def _point(
    time: str,
    trade_date: str,
    price: float,
    kind: str,
    label: str,
    price_basis: str = "adj",
    wave_label: str = "",
) -> Dict[str, Any]:
    side = "頂" if kind == "TOP" else "底"
    text = f"{label} {side} {price:.1f}" if price < 1000 else f"{label} {side} {price:.1f}"
    if abs(price - round(price)) < 1e-9:
        shown = f"{price:.1f}" if price < 1000 else f"{price:.2f}".rstrip("0").rstrip(".")
        text = f"{label} {side} {shown}"
    else:
        text = f"{label} {side} {price:.1f}" if price < 1000 else f"{label} {side} {price:.2f}"
    out = {
        "time": time,
        "trade_date": trade_date,
        "price": float(price),
        "price_basis": price_basis,
        "kind": kind,
        "label": label,
        "display_text": text,
    }
    if wave_label:
        out["wave_label"] = wave_label
    return out


def _segments_from_pivots(
    pivots: Sequence[Tuple[str, Any]],
    frame: pd.DataFrame,
    *,
    layer: str,
    source_tf: str,
    status: str,
) -> List[Dict[str, Any]]:
    nodes = []
    for lab, piv in pivots or []:
        idx = int(getattr(piv, "idx", 0) or 0)
        kind_raw = str(getattr(piv, "kind", "") or "")
        price, kind = _pin_price(frame, idx, kind_raw)
        day = _ymd(frame["date"].iloc[max(0, min(idx, len(frame) - 1))])
        nodes.append((str(lab), day, price, kind))
    cleaned = []
    for node in nodes:
        if cleaned and cleaned[-1][3] == node[3]:
            prev = cleaned[-1]
            if (node[3] == "TOP" and node[2] >= prev[2]) or (node[3] == "BOTTOM" and node[2] <= prev[2]):
                cleaned[-1] = node
            continue
        cleaned.append(node)
    segs = []
    for i in range(len(cleaned) - 1):
        a, b = cleaned[i], cleaned[i + 1]
        segs.append({
            "id": f"{layer}-{i}",
            "layer": layer,
            "source_tf": source_tf,
            "status": status,
            "style_hint": "solid" if status == "confirmed" else "dashed",
            "price_basis": "adj",
            "start_date": a[1],
            "end_date": b[1],
            "start_point": _point(_iso(a[1]), a[1], a[2], a[3], a[0]),
            "end_point": _point(_iso(b[1]), b[1], b[2], b[3], b[0]),
        })
    return segs


SUBWAVE_MIN_BARS = 20
SUBWAVE_MIN_SEGS = 3
SUBWAVE_WINDOW = {"60m": 40, "30m": 40, "15m": 48}
ZZ15_FLOOR = 0.006
ZZ15_CAP = 0.025
ZZ15_MAX_PIVOTS = 12
# 子浪只留最近幾段，編號從 1 起算，不會一路累積到數十、上百。
SUBWAVE_MAX_SEGS = 9


def zigzag_pct_15m(bars: Sequence[Dict[str, Any]]) -> Optional[float]:
    """15 分 ZigZag 門檻：窗內單柱振幅中位數×1.5，夾在 0.6%～2.5%；轉折過疏放寬、過密收緊。"""
    from wave_confirm_60m import zigzag

    seg = list(bars or [])[-SUBWAVE_WINDOW["15m"]:]
    if len(seg) < 2:
        return None
    rng = []
    for b in seg:
        try:
            c = float(b["c"])
            if c > 0:
                rng.append((float(b["h"]) - float(b["l"])) / c)
        except (TypeError, ValueError, KeyError):
            continue
    if not rng:
        return None
    rng.sort()
    mid = len(rng) // 2
    median = rng[mid] if len(rng) % 2 else (rng[mid - 1] + rng[mid]) / 2.0
    pct = min(ZZ15_CAP, max(ZZ15_FLOOR, 1.5 * median))
    for _ in range(6):
        n = len(zigzag(seg, pct))
        if n < SUBWAVE_MIN_SEGS + 1 and pct > ZZ15_FLOOR:
            pct = max(ZZ15_FLOOR, pct * 0.75)
        elif n > ZZ15_MAX_PIVOTS and pct < ZZ15_CAP:
            pct = min(ZZ15_CAP, pct * 1.5)
        else:
            break
    return round(pct, 5)


def _subwave_segments(
    bars: Sequence[Dict[str, Any]], *, source_tf: str, pct: Optional[float] = None,
    drawn: Optional[Sequence[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """轉折用 bars（還原價）找，輸出座標取 drawn 同一根的原始價，與分 K 圖的 ohlc_raw 一致。"""
    if not bars:
        return []
    from wave_confirm_60m import core_swings, zigzag

    if source_tf in ("30m", "15m"):
        if source_tf == "15m" and pct is None:
            return []
        zz = zigzag(list(bars), 0.03 if source_tf == "30m" else float(pct))
        swings = [{"i": i, "kind": kind, "label": kind, "price": px} for i, px, kind in zz]
    else:
        swings = core_swings(list(bars))
    nodes = []
    by_t = {str(b["t"]): b for b in bars}
    ordered = list(bars)
    shown = list(drawn) if drawn is not None and len(drawn) == len(ordered) else ordered
    shown_by_t = by_t if shown is ordered else {str(b["t"]): b for b in shown}
    for item in swings:
        idx = int(item.get("i") or item.get("idx") or 0)
        kind_raw = str(item.get("kind") or "")
        if 0 <= idx < len(ordered):
            bar = shown[idx]
        else:
            bar = shown_by_t.get(str(item.get("t") or "")) or (shown[-1] if shown else None)
        if not bar:
            continue
        kind = "TOP" if kind_raw.upper().startswith("H") else "BOTTOM"
        price = float(bar["h"] if kind == "TOP" else bar["l"])
        nodes.append((str(item.get("label") or kind_raw), str(bar["t"]), price, kind))
    cleaned = []
    for node in nodes:
        if cleaned and cleaned[-1][3] == node[3]:
            continue
        cleaned.append(node)
    cleaned = cleaned[-(SUBWAVE_MAX_SEGS + 1):]
    segs = []
    for i in range(len(cleaned) - 1):
        a, b = cleaned[i], cleaned[i + 1]
        start_lab = _circled_wave_label(i + 1)
        end_lab = _circled_wave_label(i + 2)
        segs.append({
            "id": f"subwave-{source_tf}-{i}",
            "layer": "subwave_60m_30m",
            "source_tf": source_tf,
            "status": "candidate_or_active",
            "style_hint": "dashed",
            "price_basis": "raw",
            "source_tf_wave_count": len(cleaned) - 1,
            "wave_label": end_lab,
            "start_date": _ymd(a[1]),
            "end_date": _ymd(b[1]),
            "start_point": _point(_iso(a[1]), _ymd(a[1]), a[2], a[3], a[0], "raw", wave_label=start_lab),
            "end_point": _point(_iso(b[1]), _ymd(b[1]), b[2], b[3], b[0], "raw", wave_label=end_lab),
        })
    return segs


def resolve_subwave_tf(
    bars60: Sequence[Dict[str, Any]],
    bars30: Sequence[Dict[str, Any]],
    bars15: Sequence[Dict[str, Any]],
    *,
    disposition: bool = False,
    frozen: bool = False,
    prefer: Optional[str] = None,
) -> Dict[str, Any]:
    """週→日→60→30→15 細微波降階。只是結構觀察欄，不發買賣訊號；缺分 K 回 None，不拿日 K 充數。

    凍結不畫細微波；處置最多停在 60／30 分，不降到 15 分。
    """
    out: Dict[str, Any] = {"subwave_tf": None, "subwave_downgrade_reason": None, "subwave_segments_count": None, "zigzag_pct_15m": None}
    if frozen:
        out["subwave_downgrade_reason"] = "liquidity_frozen"
        return out
    windows = {
        "60m": list(bars60 or [])[-SUBWAVE_WINDOW["60m"]:],
        "30m": list(bars30 or [])[-SUBWAVE_WINDOW["30m"]:],
        "15m": [] if disposition else list(bars15 or [])[-SUBWAVE_WINDOW["15m"]:],
    }
    pct15 = zigzag_pct_15m(windows["15m"]) if windows["15m"] else None
    out["zigzag_pct_15m"] = pct15
    segs: Dict[str, List[Dict[str, Any]]] = {}
    for tf in ("60m", "30m", "15m"):
        win = windows[tf]
        segs[tf] = _subwave_segments(win, source_tf=tf, pct=pct15 if tf == "15m" else None) if win else []

    def clear(tf: str) -> bool:
        return len(windows[tf]) >= SUBWAVE_MIN_BARS and len(segs[tf]) >= SUBWAVE_MIN_SEGS

    def pick(tf: str, reason: Optional[str]) -> Dict[str, Any]:
        out["subwave_tf"] = tf
        out["subwave_downgrade_reason"] = reason
        out["subwave_segments_count"] = None if disposition else len(segs[tf])
        return out

    if prefer == "15m" and not disposition and segs["15m"]:
        return pick("15m", "requested_15m")
    if clear("60m"):
        return pick("60m", None)
    def why(tf: str) -> str:
        # 只有根數真的不夠才叫樣本不足；根數夠但轉折太少是結構未清。
        if not windows[tf]:
            return f"{tf}_missing"
        return f"{tf}_sparse" if len(windows[tf]) < SUBWAVE_MIN_BARS else "subwave_structure_unclear"

    why60 = why("60m")
    if clear("30m"):
        return pick("30m", why60)
    why30 = why("30m")
    if disposition:
        for tf in ("30m", "60m"):
            if segs[tf]:
                return pick(tf, "disposition_no_15m")
        out["subwave_downgrade_reason"] = "disposition_no_15m"
        return out
    if clear("15m"):
        return pick("15m", ",".join(dict.fromkeys((why60, why30))))
    if not any(windows.values()):
        out["subwave_downgrade_reason"] = "no_minute_bars"
    else:
        out["subwave_downgrade_reason"] = "subwave_structure_unclear"
    return out


def _window_extreme(bars: Sequence[Dict[str, Any]], structural_low: Optional[float]) -> Optional[Dict[str, Any]]:
    if not bars:
        return None
    hi = max(bars, key=lambda b: float(b["h"] if "h" in b else b["ohlc_raw"]["h"]))
    lo = min(bars, key=lambda b: float(b["l"] if "l" in b else b["ohlc_raw"]["l"]))
    def _px(bar, key):
        if key in bar:
            return float(bar[key])
        return float(bar["ohlc_raw"][key])
    def _t(bar):
        return str(bar.get("t") or bar.get("timestamp") or bar.get("trade_date") or "")
    low_px = _px(lo, "l")
    match = structural_low is not None and abs(low_px - float(structural_low)) <= 0.01
    return {
        "window_start": _t(bars[0]),
        "window_end": _t(bars[-1]),
        "bar_count": len(bars),
        "visible_high": {"time": _t(hi), "price": _px(hi, "h")},
        "visible_low": {"time": _t(lo), "price": low_px},
        "matches_structural_low": bool(match),
        "note": "視窗可見極值，不是全區間結構錨點" if not match else "視窗低點與結構錨點相同",
    }


def check_post_close_recheck_alerts(
    *,
    latest_daily_date: str,
    market_latest_complete_date: str,
    bars_daily: Sequence[Dict[str, Any]],
    defense_px: Optional[float],
    intraday_60: str,
    intraday_30: str,
    direction: str = "bull",
) -> List[Dict[str, Any]]:
    alerts: List[Dict[str, Any]] = []
    if latest_daily_date and market_latest_complete_date and latest_daily_date < market_latest_complete_date:
        alerts.append({"code": "stale_daily", "recheck_required": True, "reason": "latest_daily_behind_market"})
    if intraday_60 != "ok" or intraday_30 != "ok":
        alerts.append({"code": "intraday_missing", "recheck_required": False, "reason": "minute_bars_incomplete"})
    if not bars_daily:
        return alerts
    last = bars_daily[-1]
    prev = bars_daily[-2] if len(bars_daily) >= 2 else None
    vr5 = last.get("vr5")
    vr20 = last.get("vr20")
    vol_up = (vr5 is not None and float(vr5) >= 1.3) or (vr20 is not None and float(vr20) >= 1.2)
    raw = last.get("ohlc_raw") or {}
    o, h, l, c = float(raw.get("o") or 0), float(raw.get("h") or 0), float(raw.get("l") or 0), float(raw.get("c") or 0)
    flags = last.get("event_flags") or []
    locked_up = (
        "locked_up" in flags
        or str(last.get("naked_k_tag") or "") == "locked_up"
        or bool(last.get("locked_up"))
    )
    # 紅 K 或漲停鎖死不是「高檔爆量長黑反轉」；多方／空方破防方向相反。
    if c >= o or locked_up:
        return alerts
    rng = max(h - l, 1e-9)
    long_black = c < o and abs(c - o) / rng >= 0.55
    upper = (h - max(o, c)) / rng >= 0.45 and c <= o
    broke_prev_low = bool(prev) and c < float((prev.get("ohlc_raw") or {}).get("l") or 0)
    if str(direction or "bull") == "bear":
        broke_defense = defense_px is not None and c > float(defense_px)
    else:
        broke_defense = defense_px is not None and c < float(defense_px)
    if vol_up and (long_black or upper or broke_prev_low or broke_defense):
        alerts.append({
            "code": "high_vol_reversal_recheck",
            "recheck_required": True,
            "reason": "high_volume_bearish_reversal",
        })
    return alerts


def _targets(res: Any, verdict: Dict[str, Any], close: float, market: str) -> List[Dict[str, Any]]:
    pack = getattr(res, "fib_pack", None) or {}
    ext = pack.get("extension") or {}
    linear = ext.get("linear_target") or {}
    logt = ext.get("log_target") or {}
    inv = verdict.get("invalidation_px")
    defense = verdict.get("defense_px")
    out = []
    names = list(linear) or [item.get("name") for item in (verdict.get("targets") or [])]
    for name in names:
        lin = _tick(linear.get(name), market) if name in linear else None
        lg = _tick(logt.get(name), market) if name in logt else None
        target = lin or next((item.get("price") for item in (verdict.get("targets") or []) if item.get("name") == name), None)
        target = _tick(target, market)
        if target is None:
            continue
        rr = None
        if defense and inv and close and abs(close - float(inv)) > 1e-9:
            rr = abs(target - close) / abs(close - float(inv))
        try:
            ratio = float(str(name).replace("等幅", "").replace("回撤", "") or 0) or None
        except ValueError:
            ratio = None
        out.append({
            "trigger_px": _tick(close, market),
            "anchor_px": _tick(defense, market),
            "method_family": "extension",
            "ratio": ratio,
            "linear_target": lin,
            "log_target": lg,
            "target_px": target,
            "invalidation_px": inv,
            "rr_ratio": None if rr is None else round(float(rr), 4),
            "status": "open",
        })
    return out


def _load_full_daily(symbol: str, db_path: str, as_of: str) -> pd.DataFrame:
    """週線背景用全歷史，不受 400 根視窗截斷。"""
    return _load_daily(symbol, db_path, as_of, limit=None)


def _intraday_honesty(raw, bars30, cov60, cov30, resolved, missing_reason, disposition, frozen, market) -> Dict[str, Any]:
    day = _ymd(raw["date"].iloc[-1]) if raw is not None and not raw.empty else ""
    daily_vol = float(raw["volume"].iloc[-1]) if raw is not None and not raw.empty else None
    day_bars = [b for b in (bars30 or []) if _ymd(b.get("t")) == day]
    intra = float(sum(float(b.get("v") or 0) for b in day_bars)) if day_bars else None
    ratio = None
    if daily_vol and intra is not None and daily_vol > 0:
        ratio = round(intra / daily_vol, 4)
    close_bar = next((b for b in day_bars if str(b.get("bar_role") or "") == "close_print" or str(b.get("t") or "")[-4:] in {"1330", "1500"}), None)
    daily_close = float(raw["close"].iloc[-1]) if raw is not None and not raw.empty else None
    auction_missing = bool(close_bar is not None and float(close_bar.get("v") or 0) <= 0 and daily_close and abs(float(close_bar.get("c") or 0) - daily_close) >= 0)
    if close_bar is None and day_bars and daily_close:
        last = day_bars[-1]
        auction_missing = abs(float(last.get("c") or 0) - daily_close) > 1e-6
    reliable = True
    if disposition or frozen or market == "emerging":
        reliable = False
    elif ratio is None or ratio < 0.85:
        reliable = False
    note = "分 K 量覆蓋足夠，仍以官方日量為準"
    if disposition:
        note = "處置期間停用常規量比"
    elif frozen or market == "emerging":
        note = "興櫃或凍結標的不使用分 K 量比"
    elif ratio is not None and ratio < 0.85:
        note = f"分 K 量僅佔官方日量 {ratio * 100:.1f}%，尾盤撮合未計入，慎用分 K vr5/vr20"
    elif ratio is None:
        note = "分 K 量缺，不計算覆蓋比"
    return {
        "60m": cov60["status"],
        "30m": cov30["status"],
        "source_60m": resolved["intraday_source"] if cov60["count"] else "unavailable",
        "count_60m": int(cov60["count"]),
        "count_30m": int(cov30["count"]),
        "missing_reason": missing_reason,
        "daily_vol_raw": daily_vol,
        "intraday_vol_sum": intra,
        "vol_ratio_vs_daily": ratio,
        "closing_auction_missing": bool(auction_missing),
        "intraday_vol_reliable": bool(reliable),
        "vol_coverage_note": note,
    }


END_WAVE_PE_HIGH = 40.0
VOL_DIGEST_MV20_MIN_LOTS = 500.0
TRIM_15M_MIN_SEGMENTS = 5
RANGE_CODES_PREFIX = ("BOX_", "TRI_", "CHANNEL", "COILING")
RANGE_TRIM_BLOCK_PREFIX = RANGE_CODES_PREFIX + ("WEDGE_", "RANGE")
RR1_PASS_MIN = 1.5
# 季報法定公告期限取金融業較晚的一組；published_roc 是開放資料出表日，不能當時點界線。
_REPORT_DEADLINE_MMDD = {1: "0530", 2: "0831", 3: "1129", 4: "0331"}


def _finite(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out and abs(out) != float("inf") else None


def _pit_pe_eps(db_path: str, symbol: str, as_of: str) -> Tuple[Optional[float], Optional[float]]:
    """as_of 當下可得的本益比與最新一季累計 EPS。唯讀；缺庫缺表回 None，不建庫。"""
    day = _ymd(as_of)
    if not db_path or len(day) != 8:
        return None, None
    try:
        con = connect_chart_readonly(db_path)
    except sqlite3.Error:
        return None, None
    try:
        row = con.execute(
            "SELECT pe FROM daily_valuation WHERE stock_id=? AND date<=? ORDER BY date DESC LIMIT 1", (symbol, day),
        ).fetchone()
        eps = None
        for year, season, value in con.execute(
            "SELECT year, season, eps FROM quarterly_income WHERE stock_id=? ORDER BY year DESC, season DESC", (symbol,),
        ):
            public_year = int(year) + (1 if int(season) == 4 else 0)
            if f"{public_year}{_REPORT_DEADLINE_MMDD.get(int(season), '1231')}" <= day:
                eps = _finite(value)
                break
    except (sqlite3.Error, TypeError, ValueError):
        return None, None
    finally:
        con.close()
    return (_finite(row[0]) if row else None), eps


def _at_wave_end(res: Any, frame: Optional[pd.DataFrame]) -> bool:
    """與 wave_pipeline 判頂同口徑：多方推動浪，且標題為第5浪或收盤已過第3浪樞紐。"""
    if res is None or frame is None or frame.empty or str(getattr(res, "mode", "")) != "IMPULSE_BULL":
        return False
    if "第5浪" in str(getattr(res, "title_badge", "")):
        return True
    p3 = next((float(p.price) for lab, p in (getattr(res, "major_pivots", None) or []) if str(lab).startswith("(3)")), None)
    return p3 is not None and float(frame["close"].iloc[-1]) > p3


def end_wave_pe_observation(
    res: Any, frame: Optional[pd.DataFrame], *, db_path: str, symbol: str, as_of: str, is_etf: bool,
    disposition: bool, frozen: bool,
) -> Tuple[Optional[str], Optional[float]]:
    """§10.7-1 波浪末端才按本益比分流；處置、凍結、ETF、虧損、缺本益一律 (None, None)。"""
    if disposition or frozen or is_etf or not _at_wave_end(res, frame):
        return None, None
    pe, eps = _pit_pe_eps(db_path, symbol, as_of)
    if eps is None or eps <= 0 or pe is None or pe <= 0:
        return None, None
    if pe > END_WAVE_PE_HIGH:
        return "high_pe_full_wave_correction_risk", pe
    return "reasonable_pe_high_range_consolidation", pe


def vol_digest_pullback_observation(
    *,
    vol_tag: Any,
    elim_rows: Sequence[Dict[str, Any]],
    bars_daily: Sequence[Dict[str, Any]],
    market: str,
    direction: Any,
    disposition: bool,
    frozen: bool,
) -> Tuple[bool, List[str]]:
    """§10.7-2 爆量後量縮或破底翻的回測觀察；處置、凍結、量薄、雙均下、空方任一成立就不標。"""
    sources = ["POST_SURGE_DIGEST"] if vol_tag == "POST_SURGE_DIGEST" else []
    if any(
        row.get("code") == "BROKEN_BOTTOM" and row.get("phase") in ("spring_confirmed", "spring_watch")
        for row in elim_rows or []
    ):
        sources.append("SPRING")
    if not sources or disposition or frozen or market == "index" or str(direction or "") == "bear" or len(bars_daily) < 60:
        return False, []
    closes = [float(bar["ohlc_adj"]["c"]) for bar in bars_daily[-60:]]
    mv20 = sum(float(bar.get("volume") or 0) for bar in bars_daily[-20:]) / 20.0
    below_both = closes[-1] < sum(closes[-20:]) / 20.0 and closes[-1] < sum(closes) / 60.0
    if mv20 < VOL_DIGEST_MV20_MIN_LOTS or below_both:
        return False, []
    return True, sources


def _overlay_15m_seg_count(overlay_segments: Optional[Sequence[Dict[str, Any]]]) -> int:
    n = 0
    for seg in overlay_segments or []:
        if str(seg.get("source_tf") or "") == "15m" and str(seg.get("layer") or "") == "subwave_60m_30m":
            n += 1
    return n


def subwave_15m_trim_observation(
    subwave: Dict[str, Any],
    *,
    direction: Any,
    disposition: bool,
    frozen: bool,
    primary_code: str = "",
    overlay_segments: Optional[Sequence[Dict[str, Any]]] = None,
) -> bool:
    """§10.7-3 15 分五小波滿足的短線調節觀察；只在明確多頭推動才亮，不是賣訊。

    有 overlay_segments 時必須實際寫入 >=5 段 15m 座標才為真；未傳入時退回計數字段（舊契約）。
    """
    if disposition or frozen or subwave.get("subwave_tf") != "15m":
        return False
    if overlay_segments is not None:
        if _overlay_15m_seg_count(overlay_segments) < TRIM_15M_MIN_SEGMENTS:
            return False
    else:
        count = subwave.get("subwave_segments_count")
        if count is None or count < TRIM_15M_MIN_SEGMENTS:
            return False
    if str(direction or "") != "bull":
        return False
    code = str(primary_code or "")
    if code.startswith(RANGE_TRIM_BLOCK_PREFIX):
        return False
    return True


def _confirmed_neck_support(
    primary_code: str, elim_rows: Sequence[Dict[str, Any]], *, close: Optional[float], invalidation: Optional[float], market: str,
) -> Optional[float]:
    """主判多方型態已收盤站上頸線，且頸線仍在收盤下、失效線上，才可當結構保護位。"""
    for row in elim_rows or []:
        if row.get("code") != primary_code or row.get("direction") != "bull" or not row.get("price_confirmed"):
            continue
        neck = _tick(row.get("neckline"), market)
        if neck is not None and close is not None and neck < close and (invalidation is None or neck >= invalidation):
            return neck
    return None


WAVE_PIVOT_MODES = (
    "IMPULSE_BULL", "IMPULSE_BEAR", "MAJOR_WAVE2_PULLBACK", "BOTTOM_ABC_BOUNCE",
    "CORRECTIVE_ABC", "FALLBACK_FIB_BOX", "CHART_PATTERN",
)
RANGE_UPPER_FIB = 0.382
# 有畫出的箱頂與箱底時，現價要落在箱體最上面兩成才算接近箱頂。
RANGE_TOP_ZONE = 0.20
_SHORT_BASIS_ZH = {
    "near_pivot_low": "近 15 日回測樞紐低點",
    "near_pivot_high": "近 15 日反彈樞紐高點",
    "structure_defense": "沿用結構防守位",
    "no_near_structure": "近端無真實樞紐，沿用結構防守位",
}


def _wave_label(label: str) -> Tuple[str, Optional[str]]:
    text = str(label or "").replace("空", "").strip()
    if text.startswith("[") and "]" in text and text[1:2].isdigit():
        inner = text[1:text.index("]")]
        return f"[{inner}]", None
    if text and text[0] >= "①" and text[0] <= "⑳":
        return text[0], None
    if text.startswith("(") and len(text) >= 3 and text[1].isdigit():
        if text[2] == "-" and len(text) >= 5 and text[3].isdigit():
            return text[1], f"{text[1]}-{text[3]}"
        if text[2] == ")":
            return text[1], None
    if text in ("A", "B", "C"):
        return text.lower(), None
    if text == "起點":
        return "0", None
    if "箱" in text or text in ("前高", "前低"):
        return text, None
    return "", None


def daily_wave_pivots(res: Any, frame: Optional[pd.DataFrame], market: str) -> List[Dict[str, Any]]:
    """引擎有合法結構樞紐（含箱型／型態／參考浪）就輸出日浪折點；凍結時由呼叫端清空。"""
    if res is None or frame is None or frame.empty:
        return []
    pivs = list(getattr(res, "major_pivots", None) or [])
    if not pivs:
        return []
    mode = str(getattr(res, "mode", "") or "")
    if mode and mode not in WAVE_PIVOT_MODES and not bool(getattr(res, "is_reference", False)):
        return []
    out: List[Dict[str, Any]] = []
    ref = bool(getattr(res, "is_reference", False))
    for lab, piv in pivs:
        idx = int(getattr(piv, "idx", -1))
        px = _tick(getattr(piv, "price", None), market)
        if px is None or not 0 <= idx < len(frame):
            continue
        label, sub = _wave_label(lab)
        kind = "H" if str(getattr(piv, "kind", "")) == "H" else "L"
        if not label:
            label = str(lab or kind)
        out.append({
            "date": _ymd(frame["date"].iloc[idx]), "price": px, "label": label, "sub_label": sub,
            "kind": kind, "raw_label": str(lab), "is_reference": ref,
        })
    return out


def bear_15m_tag(bars15: Sequence[Dict[str, Any]], pct: Optional[float], direction: Any) -> Optional[str]:
    """空方 15 分五小波未同時過止跌三防線，標 bear_15m_unconfirmed_085；非空方或缺 15 分不標。"""
    if str(direction or "") != "bear" or not bars15 or pct is None:
        return None
    from wave_confirm_60m import zigzag

    win = list(bars15)[-SUBWAVE_WINDOW["15m"]:]
    zz = zigzag(win, float(pct))
    lows = [k for k, (_, _, kind) in enumerate(zz) if str(kind).upper().startswith("L")]
    if not lows:
        return None
    pts = zz[: lows[-1] + 1]
    kinds = [str(kind).upper()[:1] for _, _, kind in pts]
    if any(a == b for a, b in zip(kinds, kinds[1:])):
        return None
    last_low_i = int(pts[-1][0])
    after = [float(b["h"]) for b in win[last_low_i + 1:]]
    return bear_five_stop_unconfirmed(
        [(int(i), float(px)) for i, px, _ in pts], last_idx=len(win) - 1,
        last_close=float(win[-1]["c"]), rebound_high=max(after) if after else float(pts[-1][1]),
    )


def _pct(px: Any, close: Optional[float]) -> Optional[float]:
    p = _finite(px)
    if p is None or not close:
        return None
    return round((p / float(close) - 1.0) * 100.0, 2)


def _trim_reference(
    primary: str, underlying: Any, observations: Dict[str, Any], levels: Dict[str, Any], close: Optional[float],
    bound: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """依結構類型分流的調節參考；只是結構提示，不是賣訊。"""
    if str(underlying or primary) in ("IMPULSE_BULL", "MAJOR_WAVE2_PULLBACK") and observations.get("subwave_15m_trim_hint"):
        return {"kind": "impulse", "hint_zh": "推動型：細微已滿 5 小波，逢高可留意分批調節一半", "non_signal": True}
    if bound and not bound.get("missing_coords") and primary.startswith(RANGE_CODES_PREFIX) and close:
        top, bottom = _finite(bound.get("upper_px")), _finite(bound.get("lower_px"))
        if top and bottom and top > bottom:
            # 確認價常是箱體中軸，位置一律用圖上的箱頂與箱底量。
            if float(close) >= top - RANGE_TOP_ZONE * (top - bottom):
                return {"kind": "range", "hint_zh": "震盪型：已近箱頂上緣，壓力區留意換股", "non_signal": True}
            return None
    conf, base = _finite(levels.get("confirm_px")), _finite(levels.get("defense_px"))
    if primary.startswith(RANGE_CODES_PREFIX) and close and conf and base and conf > base:
        if float(close) >= conf - RANGE_UPPER_FIB * (conf - base):
            return {"kind": "range", "hint_zh": "震盪型：已近箱頂上緣，壓力區留意換股", "non_signal": True}
    return None


def _pullback_zone(levels: Dict[str, Any], direction: Any, close: Optional[float], blocked: bool) -> Optional[Dict[str, Any]]:
    """多方回測或盤整的左側觀察區：近端真樞紐低點到該 K 實體下緣；空方與追高危險回 None。"""
    if blocked or str(direction or "") == "bear" or not close:
        return None
    low = _finite(levels.get("short_defense_px"))
    if low is None or low >= float(close) or levels.get("short_defense_date") is None:
        return None
    body = _finite(levels.get("short_defense_body_px"))
    high = min(body, float(close)) if body is not None and body > low else low
    inv = levels.get("invalidation_px")
    return {
        "zone_low": low,
        "zone_high": high,
        "defense_px": inv,
        "basis_zh": (
            f"近端回測低點支撐區（{levels.get('short_defense_date')} 低 {low:g}～實體 {high:g}）"
            + (f"；收破 {float(inv):g} 波段結構失效" if _finite(inv) is not None else "")
        ),
    }


def _range_mid_poor_rr_fields(
    *,
    verdict: Dict[str, Any],
    levels: Dict[str, Any],
    close: Optional[float],
    rr1: Optional[float],
    status_note: Optional[str],
    short_px: Any,
    defense: Any,
) -> Dict[str, Any]:
    """未持有視角：區間中段且風報比未達 1.5 的客觀標示。不改 rr_pass_1_5。"""
    empty = {"range_mid_poor_rr": False, "range_mid_note_zh": None}
    if status_note is not None:
        return empty
    primary = str(verdict.get("primary_code") or "")
    if str(verdict.get("direction") or "") == "bear" or primary in {
        "V_TOP", "HS_TOP", "BROKEN_TOP", "DOUBLE_TOP", "TRIPLE_TOP",
        "APPROACHING_DOWN_BREAKOUT", "IMPULSE_BEAR",
    }:
        return empty
    if rr1 is None or rr1 >= RR1_PASS_MIN:
        return empty
    close_f = _finite(close)
    low = _finite(short_px) if _finite(short_px) is not None else _finite(defense)
    high = _finite(levels.get("confirm_px"))
    span_ok = bool(close_f is not None and low is not None and high is not None and high > low)
    pos = ((close_f - low) / (high - low)) if span_ok else None
    boxish = primary.startswith("BOX") or primary.startswith("TRI_") or primary.startswith("WEDGE_") or primary in {
        "FLAT", "FALLBACK_FIB_BOX",
    }
    mid = bool((pos is not None and 0.2 <= pos <= 0.8) or boxish)
    if not mid:
        return empty
    return {
        "range_mid_poor_rr": True,
        "range_mid_note_zh": "區間中段・風報比不佳（待回測下緣或突破確認）",
    }


def build_dual_views(
    *,
    levels: Dict[str, Any],
    verdict: Dict[str, Any],
    observations: Dict[str, Any],
    close: Optional[float],
    market: str,
    launch_ok: bool,
    disposition: bool,
    frozen: bool,
    bound: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """已持有／未持有雙視角前置契約：只重排既有結論，不另下判斷。"""
    hard = list(verdict.get("quant_downgrade_flags") or [])
    soft = list(verdict.get("quant_soft_flags") or [])
    status_note = "liquidity_frozen" if frozen else ("disposition_range" if disposition else None)
    defense = levels.get("defense_px")
    short_px = levels.get("short_defense_px", defense)
    primary = str(verdict.get("primary_code") or "")
    protect = None
    if status_note is None and str(verdict.get("direction") or "") != "bear":
        protect = _confirmed_neck_support(
            str(verdict.get("primary_code") or ""), verdict.get("elim_rows") or [],
            close=close, invalidation=levels.get("invalidation_px"), market=market,
        )
    rr1 = next(
        (_finite(t.get("rr_ratio")) for t in levels.get("targets") or [] if t.get("status") != "reached"), None,
    )
    holding = {
        "short_defense_px": short_px,
        "short_defense_pct": _pct(short_px, close),
        "short_defense_basis_zh": _SHORT_BASIS_ZH.get(str(levels.get("short_defense_source") or "structure_defense")),
        "short_defense_date": levels.get("short_defense_date"),
        "swing_invalidation_px": levels.get("invalidation_px"),
        "invalidation_px": levels.get("invalidation_px"),
        "invalidation_pct": _pct(levels.get("invalidation_px"), close),
        "invalidation_basis_zh": "波段結構失效線（波段生命線）",
        "trim_reference": None if status_note else _trim_reference(
            primary, verdict.get("underlying_wave_mode"), observations, levels, close, bound,
        ),
        "structure_protect_px": defense if protect is None else protect,
        "vol_alert": [f for f in hard + soft if f.startswith("climax_vol")],
        "distribution_alert": [f for f in hard if f in ("bare_k_bear_conflict", "intent_distribution_conflict")]
        + [f for f in verdict.get("secondary_flags") or [] if f == "high_vol_distribution"],
        "subwave_trim_hint": bool(observations.get("subwave_15m_trim_hint")),
        "end_wave_pe_risk": observations.get("end_wave_pe_risk"),
        "status_note": status_note,
    }
    watching = {
        "confirm_px": levels.get("confirm_px"),
        "vol_digest_watch": bool(observations.get("vol_digest_pullback_watch")),
        "rr1": rr1,
        # 只代表風報比達標，不含量化硬擋；前端必須併看 launch_allowed 與 chase_hard。
        "rr_pass_1_5": bool(rr1 is not None and rr1 >= RR1_PASS_MIN and status_note is None),
        "chase_hard": hard,
        "chase_soft": soft,
        "launch_allowed": bool(launch_ok),
        "status_note": status_note,
        "pullback_watch_zone": _pullback_zone(
            levels, verdict.get("direction"), close,
            blocked=bool(status_note or hard or primary in ("PARABOLIC_RUN", "GAP_EXHAUSTION", "PANIC_CAPITULATION")),
        ),
        **_range_mid_poor_rr_fields(
            verdict=verdict, levels=levels, close=close, rr1=rr1, status_note=status_note,
            short_px=short_px, defense=defense,
        ),
    }
    return holding, watching


def targets_beyond_confirm(
    pack: Dict[str, Any], *, close: float, confirm_px: Optional[float], invalidation: Optional[float], market: str,
) -> Dict[str, Any]:
    """確認價還沒到時，未達目標必須越過確認價；剛好等於確認價的那一列拿掉，不足兩列就從確認價外推補上。"""
    from structure_readout import _calibrate_to_confirm

    rows = [dict(r) for r in pack.get("targets") or []]
    if not rows:
        return pack
    leg = pack.get("leg") or {}
    a, b = _finite(leg.get("leg_start")), _finite(leg.get("leg_end"))
    span = abs(b - a) if a is not None and b is not None else None
    conf = _finite(confirm_px)
    open_rows = [r for r in rows if r.get("status") != "reached" and _finite(r.get("target_px")) is not None]
    side = str(open_rows[0].get("direction") or "") if open_rows else ""
    if conf and close and side in ("bull", "bear") and (conf > close if side == "bull" else conf < close):
        beyond = [r for r in open_rows if (float(r["target_px"]) > conf if side == "bull" else float(r["target_px"]) < conf)]
        if len(beyond) < len(open_rows):
            if len(beyond) < 2:
                beyond, _flag = _calibrate_to_confirm(
                    [{**r, "target_px": close} if r not in beyond else r for r in open_rows], close=close, side=side,
                    confirm_px=conf, leg_span=span, invalidation=invalidation, market=market,
                )
            rows = [r for r in rows if r.get("status") == "reached"] + beyond
    for r in rows:
        if r.get("projection_basis") == "confirm_px" and conf:
            r["anchor_px"] = conf
            if span:
                r["projection_span"] = round(span, 4)
    markers = [{"name": f"{r['method_family']}_{r['ratio']:.2f}x", "price": r["target_px"]} for r in rows if r.get("ratio") is not None]
    return {**pack, "targets": rows, "markers": markers}


def build_chart_payload_v2(
    symbol: str,
    as_of_date: Optional[str] = None,
    *,
    db_path: str = "",
    disposition: bool = False,
    subwave_tf: Optional[str] = None,
) -> Dict[str, Any]:
    from config import get_db_path

    path = db_path or get_db_path()
    sid = _canonical_chart_sid(symbol)
    market = _market_code(sid, path)
    tick_market = _tick_market(market, sid)
    market_latest = _ymd(latest_complete_date(path) or "")
    as_of = _ymd(as_of_date) or market_latest
    from structure_readout import lookup_disposition_pit

    raw = _load_daily(sid, path, as_of)
    disp_info = lookup_disposition_pit(sid, as_of, path)
    if disp_info.get("is_disposition"):
        disposition = True
    events = _events(sid, path, as_of)
    adj = structure_frame(raw, events, as_of_date=as_of) if not raw.empty else raw
    window = dict(getattr(adj, "attrs", {}).get("ex_rights_window") or {})
    latest_daily = _ymd(raw["date"].iloc[-1]) if not raw.empty else ""
    lots = float(raw["volume"].iloc[-1]) if market == "emerging" and not raw.empty else None
    frozen = market == "emerging" and emerging_liquidity_frozen(
        raw["volume"].tolist() if not raw.empty else None, lots,
    )
    bars30_all = load_native_minutes(sid, "30", path)
    bars60_native = load_native_minutes(sid, "60", path)
    bars15_all = load_native_minutes(sid, "15", path)
    minute_source = None
    if market == "emerging" and not frozen and not (bars30_all or bars60_native or bars15_all):
        agg = emerging_minutes_from_1m(sid, path)
        bars60_native, bars30_all, bars15_all = agg["60"], agg["30"], agg["15"]
        minute_source = agg["source"] if bars60_native else None
    if as_of:
        bars30_all = [b for b in bars30_all if _ymd(b.get("t")) <= as_of]
        bars60_native = [b for b in bars60_native if _ymd(b.get("t")) <= as_of]
        bars15_all = [b for b in bars15_all if _ymd(b.get("t")) <= as_of]
    session_market = "us" if sid.upper() in {"SOX", "^SOX"} else market
    ladder = resolve_mtf_bars(bars60_native, bars30_all, bars15_all, market=session_market)
    resolved = {"bars": ladder["bars_60m"], "intraday_source": minute_source or ladder["source_60m"]}
    bars60 = resolved["bars"]
    bars30 = clean_session_bars(ladder["bars_30m_raw"], interval="30", market=session_market)
    bars15 = [] if (frozen or disposition) else ladder["bars_15m"]
    native_15_n = len(bars15_all or [])
    tail_note: Dict[str, Any] = {}
    if bars15:
        bars15, tail_note = align_15m_session_tail(bars15, market=session_market)
    cov60 = day_coverage(bars60, latest_daily or as_of, interval="60", market=session_market)
    cov30 = day_coverage(bars30, latest_daily or as_of, interval="30", market=session_market)
    cov15 = day_coverage(bars15, latest_daily or as_of, interval="15", market=session_market)
    missing_reason = None
    if cov60["status"] == "unavailable" and cov30["status"] == "unavailable":
        missing_reason = "emerging_no_minute_source" if market == "emerging" else "missing_60m"
    res = None
    verdict: Dict[str, Any] = {}
    scan = {"primary": None, "alternatives": [], "elim_rows": [], "near_miss": [], "vol_tag": None}
    if not adj.empty:
        minute_for_engine = bars60 or None
        res = analyze_wave_structure(adj, sid, sid, bars60=minute_for_engine, ex_rights_rows=events)
        attach_headless(
            res, adj, minute_bars=minute_for_engine, market="TWII" if market == "index" else ("EM" if market == "emerging" else "TWSE"),
            disposition=disposition, emerging_lots=lots, ex_rights_rows=events,
            stock_id=sid,
        )
        verdict = dict(getattr(res, "single_verdict", {}) or {})
        scan = dict(getattr(res, "state_match", {}) or {})
    direction = verdict.get("direction")
    defense = _tick(verdict.get("defense_px"), tick_market)
    invalidation = _tick(verdict.get("invalidation_px"), tick_market)
    if defense is not None and invalidation is not None:
        if direction == "bear":
            if invalidation < defense:
                defense, invalidation = invalidation, defense
        elif direction != "bear":
            if invalidation > defense:
                defense, invalidation = invalidation, defense
    close = float(raw["close"].iloc[-1]) if not raw.empty else None
    disp_obj = type("Disp", (), {
        "is_disposition": bool(disposition),
        "post_disposition_days": int(disp_info.get("post_disposition_day") or 0),
        "start_ymd": str(disp_info.get("start_date") or ""),
        "end_ymd": str(disp_info.get("end_date") or ""),
        "start_date": str(disp_info.get("start_date") or ""),
    })()
    intervals = disposition_intervals(sid, path, as_of) if market not in {"index", "emerging"} else None
    daily_bars = _daily_bars(
        raw, adj if not adj.empty else raw, market=market, disposition=disposition,
        window=window, disp_info=disp_obj, intervals=intervals,
    ) if not raw.empty else []
    structure = adj.tail(60) if not adj.empty else raw.tail(60)
    structural_low = None
    structural_high = None
    low_day = latest_daily
    high_day = latest_daily
    if not structure.empty:
        close_s = pd.to_numeric(structure["close"], errors="coerce") if "close" in structure.columns else None
        low_s = pd.to_numeric(structure["low"], errors="coerce")
        high_s = pd.to_numeric(structure["high"], errors="coerce")
        if close_s is not None:
            low_s = low_s.fillna(close_s)
            high_s = high_s.fillna(close_s)
        try:
            if not low_s.dropna().empty:
                low_idx = int(low_s.idxmin())
                structural_low = float(low_s.loc[low_idx])
                low_day = _ymd(structure.loc[low_idx, "date"])
            if not high_s.dropna().empty:
                high_idx = int(high_s.idxmax())
                structural_high = float(high_s.loc[high_idx])
                high_day = _ymd(structure.loc[high_idx, "date"])
        except (ValueError, KeyError, TypeError):
            pass
    daily_window = (adj if not adj.empty else raw).tail(60) if not raw.empty else raw
    daily_bars_win = [{"t": _ymd(r.date), "h": float(r.high), "l": float(r.low)} for r in daily_window.itertuples()] if not raw.empty else []
    pairs = _daily_close_pairs(adj)
    raw60, fac60 = _official_minutes(bars60, pairs)
    raw30, fac30 = _official_minutes(bars30, pairs)
    raw15, fac15 = _official_minutes(bars15, pairs)
    sub60, sub30, sub15 = adjust_minutes(raw60, fac60), adjust_minutes(raw30, fac30), adjust_minutes(raw15, fac15)
    win60 = sub60[-40:] if sub60 else []
    last30_day = _ymd(sub30[-1].get("t")) if sub30 else ""
    win30 = [b for b in sub30 if _ymd(b.get("t")) == last30_day] if last30_day else []
    frozen_or_missing = frozen or not bars60
    subwave = resolve_subwave_tf(
        sub60, sub30, sub15, disposition=bool(disposition),
        frozen=bool(frozen or verdict.get("primary_code") == "LIQUIDITY_FROZEN"), prefer=subwave_tf,
    )
    if subwave["subwave_downgrade_reason"] == "liquidity_frozen" and bars15:
        bars15 = []
        cov15 = day_coverage(bars15, latest_daily or as_of, interval="15", market=session_market)
    overlays: List[Dict[str, Any]] = []
    pattern_bound: Optional[Dict[str, Any]] = None
    bound_src = None
    if res is not None and not adj.empty:
        status = "confirmed" if str(getattr(res, "structure_role", "")) == "CONFIRMED" else "candidate_or_active"
        macros = list(getattr(res, "major_pivots", None) or [])
        overlays.extend(_segments_from_pivots(macros, adj, layer="macro_wave", source_tf="D", status=status))
        if not frozen_or_missing:
            overlays.extend(_subwave_segments(sub60, source_tf="60m", drawn=raw60))
            if sub30:
                overlays.extend(_subwave_segments(sub30, source_tf="30m", drawn=raw30))
        if bars15 and subwave.get("zigzag_pct_15m") is not None:
            overlays.extend(_subwave_segments(sub15[-SUBWAVE_WINDOW["15m"]:], source_tf="15m", pct=subwave["zigzag_pct_15m"], drawn=raw15[-SUBWAVE_WINDOW["15m"]:]))
        pattern = getattr(res, "chart_pattern", None)
        if pattern is not None and not macros:
            ctx = []
            for idx, px, kind in list(getattr(pattern, "context", None) or []):
                ctx.append((str(kind), type("P", (), {"idx": idx, "kind": kind, "date_str": str(adj["date"].iloc[max(0, min(int(idx), len(adj) - 1))])})()))
            overlays.extend(_segments_from_pivots(ctx, adj, layer="macro_wave", source_tf="D", status="candidate_or_active"))
        primary_now = str(verdict.get("primary_code") or "")
        if not (frozen or primary_now in ("LIQUIDITY_FROZEN", "INSUFFICIENT_DATA")):
            bound_src = _bound_pattern(res, adj, primary_now, direction, disposition=bool(disposition), lots=lots)
            if primary_now in _BOUND_CODES or bound_src is not None:
                pattern_bound = build_pattern_bound(bound_src, adj, primary_code=primary_now if primary_now in _BOUND_CODES else "", tick_market=tick_market)
                if pattern_bound and pattern_bound.get("missing_coords") and primary_now not in _BOUND_CODES:
                    pattern_bound = None
                overlays.extend(pattern_bound_segments(pattern_bound))
        for i, cluster in enumerate((getattr(res, "fib_pack", None) or {}).get("clusters") or []):
            px = _tick(cluster.get("price") if isinstance(cluster, dict) else cluster, tick_market)
            if px is None:
                continue
            overlays.append({
                "id": f"fib-{i}",
                "layer": "fib_zone",
                "source_tf": "D",
                "status": "candidate_or_active",
                "style_hint": "band",
                "price_low": px,
                "price_high": px,
                "sources": [cluster] if isinstance(cluster, dict) else [{"price": px}],
                "price_basis": "adj",
                "start_date": latest_daily,
                "end_date": latest_daily,
                "start_point": _point(_iso(latest_daily), latest_daily, px, "BOUND", "fib"),
                "end_point": _point(_iso(latest_daily), latest_daily, px, "BOUND", "fib"),
            })
    data_status = "complete"
    if not latest_daily:
        data_status = "stale"
    elif market_latest and latest_daily < market_latest:
        data_status = "stale"
    elif cov60["status"] != "ok":
        data_status = "partial"
    honesty = _intraday_honesty(raw, bars30, cov60, cov30, resolved, missing_reason, disposition, frozen, market)
    honesty.update({
        "15m": cov15["status"],
        "count_15m": int(cov15["count"]),
        "source_15m": (minute_source or ladder["source_15m"]) if bars15 else "unavailable",
        "source_30m": (minute_source or ladder["source_30m"]) if bars30 else "unavailable",
    })
    if market not in {"index", "emerging"}:
        honesty.update(vol_gap_15m(
            [b.get("v") for b in bars15 if _ymd(b.get("t")) == latest_daily],
            honesty.get("daily_vol_raw"), auction_missing=bool(honesty.get("closing_auction_missing")),
        ))
    alerts = check_post_close_recheck_alerts(
        latest_daily_date=latest_daily,
        market_latest_complete_date=market_latest,
        bars_daily=daily_bars,
        defense_px=defense,
        intraday_60=cov60["status"],
        intraday_30=cov30["status"],
        direction=str(direction or "bull"),
    )
    if not honesty.get("intraday_vol_reliable"):
        alerts.append({"code": "intraday_vol_low_coverage", "recheck_required": False, "reason": honesty.get("vol_coverage_note")})
    dual = dict(verdict.get("dual_basis") or {})
    from structure_readout import (
        PRICE_BASIS_NOTE,
        boundary_copy,
        build_targets,
        confirm_stage,
        defense_source_for,
        drop_inverted_parabolic_confirm,
        dual_scenarios_payload,
        enabled_pattern_guide,
        level_diff_note_for,
        level_origins_for,
        macro_weekly_levels,
        pattern_guide_for,
        separate_defense,
        short_structure_defense,
        split_elim_rows,
        support_ladder,
        wave_anchor_note,
        wave_guide_for,
        disposition_volume_stats,
    )

    frozen_primary = bool(frozen or verdict.get("primary_code") in ("LIQUIDITY_FROZEN", "INSUFFICIENT_DATA"))
    defense, invalidation, level_note = separate_defense(
        adj if not adj.empty else raw, defense, invalidation,
        bull=str(direction or "") != "bear", market=tick_market,
        primary_code=str(verdict.get("primary_code") or ""),
        liquidity_frozen=bool(frozen or verdict.get("primary_code") == "LIQUIDITY_FROZEN"),
    )
    raw_def = (getattr(res, "level_contract", None) or {}).get("raw_defense")
    raw_inv = (getattr(res, "level_contract", None) or {}).get("raw_invalidation")
    try:
        raw_def_f = float(raw_def)
        raw_inv_f = float(raw_inv)
    except (TypeError, ValueError):
        raw_def_f = raw_inv_f = None
    daily_vol_reliable = True
    if daily_bars:
        daily_vol_reliable = bool(daily_bars[-1].get("vol_reliable", True))
    primary_code = str(verdict.get("primary_code") or "")
    stage = confirm_stage(
        primary_code,
        direction,
        adj if not adj.empty else raw,
        {"primary": None, "elim_rows": list(verdict.get("elim_rows") or scan.get("elim_rows") or [])},
        getattr(res, "post_break", None) or {},
        tick_market,
        vol_reliable=daily_vol_reliable and not disposition,
        disposition=bool(disposition),
        defense_px=defense,
    )
    # scan_patterns primary lives on res scan, not state_match. Prefer pattern neck from elim/primary if present.
    locked_confirm = primary_code in ("LIQUIDITY_FROZEN", "INSUFFICIENT_DATA", "DISPOSITION_RANGE")
    if (not locked_confirm) and stage.get("confirm_px") is None:
        neck = getattr(_aligned_pattern(res, direction), "neck", None)
        if neck:
            stage["confirm_px"] = _tick(neck, tick_market)
            stage["next_stage"] = stage.get("next_stage") or "確認型態啟動"
            stage["confirm_reason"] = stage.get("confirm_reason") or "站穩頸線"
    stage = drop_inverted_parabolic_confirm(
        stage, primary=primary_code, direction=direction, defense_px=defense,
    )
    pack = build_targets(
        res, adj if not adj.empty else raw,
        close=float((adj["close"].iloc[-1] if not adj.empty else close) or 0),
        invalidation=invalidation, market=tick_market, frozen=frozen_primary,
        direction=direction, defense=defense, confirm_px=stage.get("confirm_px"),
    )
    pack = targets_beyond_confirm(
        pack, close=float((adj["close"].iloc[-1] if not adj.empty else close) or 0),
        confirm_px=stage.get("confirm_px"), invalidation=invalidation, market=tick_market,
    )
    short = short_structure_defense(
        adj if not adj.empty else raw, defense=defense, invalidation=invalidation,
        bull=str(direction or "") != "bear", market=tick_market,
        primary_code=str(verdict.get("primary_code") or ""), frozen=bool(frozen_primary or disposition),
    )
    levels = {
        "entry_ref_px": _tick(close, tick_market),
        "defense_px": defense,
        "invalidation_px": invalidation,
        "defense_basis": "adj",
        "invalidation_basis": "adj",
        "targets_basis": "adj",
        "confirm_px": stage.get("confirm_px"),
        "next_stage": stage.get("next_stage"),
        "confirm_reason": stage.get("confirm_reason"),
        "trigger_mode": stage.get("trigger_mode"),
        "targets": [] if frozen_primary else list(pack.get("targets") or []),
        "targets_suppressed_reason": pack.get("suppressed") if frozen_primary else None,
        "confluence_zones": [] if frozen_primary else list((getattr(res, "fib_pack", None) or {}).get("clusters") or []),
        "level_note": level_note,
        **short,
    }
    if window.get("in_fill_window"):
        frame = adj if not adj.empty else raw
        def_adj = defense if defense is not None else dual.get("defense_adj")
        inv_adj = invalidation if invalidation is not None else dual.get("invalidation_adj")
        def_raw = _confirm_raw(frame, def_adj, tick_market) if def_adj is not None else dual.get("defense_raw")
        inv_raw = _confirm_raw(frame, inv_adj, tick_market) if inv_adj is not None else dual.get("invalidation_raw")
        inv_raw = guard_fill_window_raw(direction, def_raw, inv_raw, inv_adj, frame, tick_market)
        conf_adj = stage.get("confirm_px")
        conf_raw = _confirm_raw(frame, conf_adj, tick_market)
        conf_raw = guard_fill_window_confirm_raw(
            direction, def_raw, inv_raw, conf_raw, conf_adj, frame, tick_market,
            defense_adj=def_adj,
        )
        levels.update({
            "defense_adj": def_adj,
            "defense_raw": def_raw,
            "invalidation_adj": inv_adj,
            "invalidation_raw": inv_raw,
            "confirm_adj": conf_adj,
            "confirm_raw": conf_raw,
            "dual_basis_note": dual.get("dual_basis_note") or window.get("dual_basis_note"),
        })
    thumb = thumbnail_def(res, None if frozen_or_missing else bars60) if res is not None else {}
    if thumb:
        thumb["projection_markers"] = [] if frozen_primary else list(pack.get("markers") or [])
    mtf_res = verdict.get("mtf_resonance")
    mtf_reason = verdict.get("mtf_reason")
    if not bars60 and not frozen:
        mtf_res, mtf_reason = "unavailable", "missing_60m"
    if frozen:
        mtf_res, mtf_reason = "unavailable", "liquidity_frozen"
    fine_segs = subwave["subwave_segments_count"]
    if fine_segs is None and subwave.get("subwave_tf"):
        fine_segs = sum(1 for s in overlays if s.get("layer") == "subwave_60m_30m" and s.get("source_tf") == subwave["subwave_tf"])
    mtf_fill = subwave_state(
        {"mtf_resonance": mtf_res, "mtf_reason": mtf_reason},
        subwave_segs=None if frozen else fine_segs, disposition=bool(disposition),
        primary=str(verdict.get("primary_code") or ""),
    )
    mtf_res, mtf_label_zh = mtf_fill["mtf_resonance"], mtf_fill.get("mtf_label_zh")
    quant = {
        "quant_downgrade_flags": list(verdict.get("quant_downgrade_flags") or []),
        "quant_soft_flags": list(verdict.get("quant_soft_flags") or []),
        "quant_launch_blocked": bool(verdict.get("quant_launch_blocked")),
    }
    launch_obj = type("L", (), {
        "structure_role": verdict.get("structure_role"),
        "c_follow": getattr(res, "c_follow", "") if res is not None else "",
        "state_match": {"primary_code": verdict.get("primary_code"), "match_status": verdict.get("match_status") or scan.get("match_status"), **quant},
    })()
    launch_ok = bool(launch_allowed(launch_obj)) and not disposition and str(verdict.get("primary_code") or "") != "GAP_EXHAUSTION"
    is_etf = is_etf_symbol(sid, path, market)
    frozen_meta = bool(frozen or verdict.get("primary_code") == "LIQUIDITY_FROZEN")
    structure_frame_used = getattr(res, "structure_df", None) if res is not None else None
    if structure_frame_used is None:
        structure_frame_used = adj
    if market == "index":
        pe_risk, end_pe = None, None
    else:
        pe_risk, end_pe = end_wave_pe_observation(
            res, structure_frame_used, db_path=path, symbol=sid, as_of=as_of, is_etf=is_etf,
            disposition=bool(disposition), frozen=frozen_meta,
        )
    vol_watch, vol_sources = vol_digest_pullback_observation(
        vol_tag=scan.get("vol_tag"),
        elim_rows=list(scan.get("elim_rows") or []) + list(verdict.get("elim_rows") or []),
        bars_daily=daily_bars, market=market, direction=direction,
        disposition=bool(disposition), frozen=frozen_meta,
    )
    observations = {
        "end_wave_pe_risk": pe_risk,
        "end_wave_pe": end_pe,
        "vol_digest_pullback_watch": vol_watch,
        "vol_digest_sources": vol_sources,
        "subwave_15m_trim_hint": subwave_15m_trim_observation(
            subwave, direction=direction, disposition=bool(disposition), frozen=frozen_meta,
            primary_code=str(verdict.get("primary_code") or ""),
            overlay_segments=overlays,
        ),
    }
    holding_view, watching_view = build_dual_views(
        levels=levels, verdict=verdict, observations=observations,
        close=float(adj["close"].iloc[-1]) if not adj.empty else close, market=tick_market,
        launch_ok=launch_ok, disposition=bool(disposition), frozen=frozen_meta, bound=pattern_bound,
    )
    main_force = None
    if market != "index":
        from main_force_intent import build_stage_adaptive_intent

        intent_frame = adj if not adj.empty else raw
        mv20_lots = 0.0
        if not intent_frame.empty and "volume" in intent_frame.columns and len(intent_frame) >= 21:
            mv20_lots = float(intent_frame["volume"].astype(float).iloc[-21:-1].mean())
        thin_flag = bool(
            "thin_liquidity_mv20_lt_500" in (verdict.get("quant_downgrade_flags") or [])
            or (mv20_lots > 0 and mv20_lots < VOL_DIGEST_MV20_MIN_LOTS)
        )
        interval_min = disp_info.get("match_interval_min") if isinstance(disp_info, dict) else None
        try:
            interval_min = int(interval_min) if interval_min is not None else None
        except (TypeError, ValueError):
            interval_min = None
        try:
            main_force = build_stage_adaptive_intent(
                intent_frame if not intent_frame.empty else None,
                primary_mode=str(verdict.get("primary_code") or "") or None,
                direction=direction,
                is_disposition=bool(disposition),
                disposition_interval_min=interval_min,
                disposition_reason=(disp_info.get("reason") if isinstance(disp_info, dict) else None),
                is_liquidity_frozen=bool(frozen_meta),
                thin_liquidity=thin_flag,
                short_defense_px=levels.get("short_defense_px") or levels.get("defense_px"),
                resistance_px=levels.get("confirm_px"),
                box_high=structural_high,
                box_low=structural_low,
                subwave_tf=subwave.get("subwave_tf"),
                subwave_segments_count=subwave.get("subwave_segments_count"),
            )
        except Exception:
            main_force = None
    wave_meta = underlying_wave(res)
    bear_tag = bear_15m_tag(sub15 if bars15 else bars15, subwave.get("zigzag_pct_15m"), direction)
    wave_meta["wave_rule_tags"] = list(dict.fromkeys(list(wave_meta["wave_rule_tags"]) + ([bear_tag] if bear_tag else [])))
    wave_pivots = [] if frozen_meta else daily_wave_pivots(res, structure_frame_used, tick_market)
    fib_pack = dict(getattr(res, "fib_pack", None) or {})
    if not fib_pack and res is not None and not adj.empty:
        from headless_core import projection_pack as _projection_pack

        fib_pack = _projection_pack(adj, bull=str(direction or "") != "bear")
    fib_out = fib_from_bars(fib_pack, daily_bars, bull=str(direction or "") != "bear")
    drawn = pattern_bound if pattern_bound and not pattern_bound.get("missing_coords") else {}
    neck_px = drawn.get("neck_px")
    tgt0 = None
    rows = list(levels.get("targets") or [])
    if rows:
        tgt0 = rows[0].get("target_px") if isinstance(rows[0], dict) else rows[0]
    bound_note = boundary_copy(close, levels.get("confirm_px"), levels.get("defense_px"))
    if bound_note:
        levels["confirm_reason"] = bound_note["note"]
        levels["next_stage"] = bound_note["label"]
        levels["level_note"] = bound_note["note"]
    wave_label = (
        (wave_pivots[-1].get("raw_label") if wave_pivots else None)
        or wave_meta.get("underlying_wave_label")
        or verdict.get("primary_name_zh")
    )
    defense_src = defense_source_for(
        levels.get("defense_px"), df=adj if not adj.empty else raw, market=tick_market,
        primary="LIQUIDITY_FROZEN" if frozen else primary_code, direction=direction,
        level_note=level_note, contract=getattr(res, "level_contract", None) or {},
        short_source=levels.get("short_defense_source"), pivots=wave_pivots,
        ratios=(fib_out or {}).get("ratios"), pattern_defense=getattr(bound_src, "defense", None),
    )
    minute_note = minute_completeness_note(
        market=market, is_etf=is_etf, bars15=bars15, bars60=bars60, native_15_count=native_15_n,
    )
    if tail_note:
        minute_note["align_15m"] = tail_note
    honesty["minute_completeness"] = minute_note
    extras = {
        "pattern_bound": pattern_bound,
        "pattern_guide": pattern_guide_for(verdict.get("primary_code")),
        "pattern_guide_all": enabled_pattern_guide(),
        "wave_guide": wave_guide_for(
            label=wave_label,
            mode=wave_meta.get("underlying_wave_mode") or verdict.get("primary_code"),
            direction=direction,
            raw_label=wave_label,
            primary="LIQUIDITY_FROZEN" if frozen else primary_code,
            pattern_name=verdict.get("primary_name_zh"),
            pivots=wave_pivots,
            bars=daily_bars,
        ),
        "level_origins": level_origins_for(
            primary=verdict.get("primary_code"),
            confirm_px=levels.get("confirm_px"),
            defense_px=levels.get("defense_px"),
            invalidation_px=invalidation,
            target_px=tgt0,
            neck_px=neck_px,
            pattern_name=verdict.get("primary_name_zh"),
            direction=direction,
            upper_px=drawn.get("upper_px"),
            lower_px=drawn.get("lower_px"),
            confirm_reason=stage.get("confirm_reason"),
            defense_source=defense_src,
        ),
        "level_diff_note": level_diff_note_for(neck_px, levels.get("defense_px")),
        "fib": fib_out,
    }
    return {
        "meta": {
            "schema_version": SCHEMA,
            "symbol": sid,
            "name": _name(sid, path),
            "market": market,
            "as_of_date": as_of,
            "latest_daily_date": latest_daily,
            "market_latest_complete_date": market_latest,
            "data_status": data_status,
            "is_index": market == "index",
            "is_etf": is_etf,
            "is_disposition": bool(disposition),
            "disposition_info": disp_info,
            "is_liquidity_frozen": frozen_meta,
            "in_fill_window": bool(window.get("in_fill_window")),
            "price_basis_note": PRICE_BASIS_NOTE,
            "dual_basis_note": window.get("dual_basis_note") or "",
            "intraday_availability": honesty,
            "subwave_tf": subwave["subwave_tf"],
            "subwave_downgrade_reason": subwave["subwave_downgrade_reason"],
            "subwave_segments_count": subwave["subwave_segments_count"],
            "market_regime_context": load_market_regime_context(path),
            "freshness_alerts": alerts,
        },
        "verdict": {
            "matched_layer": verdict.get("layer") or scan.get("matched_layer"),
            "primary_code": verdict.get("primary_code"),
            "primary_name_zh": verdict.get("primary_name_zh") or scan.get("primary_name_zh") or verdict.get("primary_code"),
            "sub_tag": verdict.get("sub_tag"),
            "match_status": verdict.get("match_status") or scan.get("match_status"),
            "direction": direction,
            "launch_allowed": launch_ok,
            **quant,
            "secondary_flags": list(verdict.get("secondary_flags") or []),
            "dvr": disposition_volume_stats(raw, disp_info).get("dvr") if disposition else None,
            "shrink": disposition_volume_stats(raw, disp_info).get("shrink") if disposition else None,
            "summary_1line": verdict.get("summary_1line") or verdict.get("primary_name_zh") or scan.get("summary_1line") or verdict.get("primary_code"),
            "prev_day_primary": scan.get("prev_day_primary"),
            "state_change_reason": scan.get("state_change_reason") or verdict.get("hold_reason"),
            "vol_tag": scan.get("vol_tag"),
            "near_miss": scan.get("near_miss"),
            "alternatives": list(verdict.get("alternatives") or [])[:2],
            "elim_rows": split_elim_rows(verdict.get("elim_rows") or [])[0],
            "shadow_elim_rows": split_elim_rows(verdict.get("elim_rows") or [])[1],
            "mtf_resonance": mtf_res,
            "mtf_reason": mtf_reason,
            "mtf_label_zh": mtf_label_zh,
            "underlying_wave_mode": wave_meta["underlying_wave_mode"],
            "underlying_wave_label": wave_meta["underlying_wave_label"],
            "risk_note": (
                f"處置分盤期間（{disp_info.get('start_date')}～{disp_info.get('end_date')}，{disp_info.get('match_interval_min') or '—'} 分盤）停用常規量比"
                if disposition else verdict.get("risk_note")
            ),
        },
        "dual_scenarios": dual_scenarios_payload(
            res, frozen=frozen_primary, targets=levels.get("targets") or [], defense=defense, invalidation=invalidation,
            anchored=(getattr(res, "level_contract", None) or {}).get("anchor_source") == "wave_structure",
        ),
        "support_ladder": [] if frozen_primary else support_ladder(adj if not adj.empty else raw, res, market=tick_market, defense=defense, invalidation=invalidation),
        "wave_anchor_note": None if frozen_primary else wave_anchor_note(res, adj if not adj.empty else raw, tick_market, targets=levels.get("targets") or []),
        "macro_weekly_levels": macro_weekly_levels(_load_full_daily(sid, path, as_of), adj if not adj.empty else raw, market=tick_market, close_raw=close),
        "levels": levels,
        "anchors_vs_view_extremes": {
            "structural_anchors": {
                "high": {"time": high_day, "trade_date": high_day, "price": structural_high, "source_tf": "D", "basis": "adj", "role": "structure_high"},
                "low": {"time": low_day, "trade_date": low_day, "price": structural_low, "source_tf": "D", "basis": "adj", "role": "structure_low"},
            },
            "window_extremes": {
                "daily": _window_extreme(daily_bars_win, structural_low),
                "60m": None if frozen_or_missing else (_window_extreme(win60, structural_low) if win60 else None),
                "30m": None if frozen or not win30 else _window_extreme(win30, structural_low),
            },
        },
        "overlay_segments": overlays,
        "bars_daily": daily_bars,
        "bars_60m": _minute_payload(bars60, adj if not adj.empty else raw, market=market),
        "bars_30m": _minute_payload(bars30, adj if not adj.empty else raw, market=market),
        "bars_15m": _minute_payload(bars15, adj if not adj.empty else raw, market=market),
        "thumbnail_def": thumb,
        "structure_observations": observations,
        "holding_view": holding_view,
        "watching_view": watching_view,
        "main_force_intent": main_force,
        "daily_wave_pivots": wave_pivots,
        "wave_meta": wave_meta,
        "pattern_bound": extras["pattern_bound"],
        "pattern_guide": extras["pattern_guide"],
        "pattern_guide_all": extras["pattern_guide_all"],
        "wave_guide": extras["wave_guide"],
        "level_origins": extras["level_origins"],
        "level_diff_note": extras["level_diff_note"],
        "fib": extras["fib"],
    }
