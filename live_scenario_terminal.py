# -*- coding: utf-8 -*-
"""情境預估網頁終端。只讀。快取與話筒 20 秒報價分開。"""
from __future__ import annotations

import hmac
import os
import re
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

_TZ = ZoneInfo("Asia/Taipei")
_TTL_SEC = 4.0
_cache: Dict[str, tuple] = {}
_flight: Dict[str, threading.Lock] = {}
_guard = threading.Lock()


def expected_token() -> str:
    return str(os.getenv("LIVE_TERMINAL_TOKEN") or "").strip()


def token_matches(presented: str) -> bool:
    want = expected_token()
    got = str(presented or "").strip()
    if not want or not got:
        return False
    return hmac.compare_digest(got, want)


def _cookie_token(headers: Any) -> str:
    if headers is None:
        return ""
    try:
        raw = str(headers.get("Cookie") or "")
    except Exception:
        return ""
    for part in raw.split(";"):
        key, _, val = part.strip().partition("=")
        if key == "live_terminal_token" and val.strip():
            return val.strip()
    return ""


def presented_token(headers: Any, *, authorization: str = "", live_token: str = "") -> str:
    auth = authorization or ""
    extra = live_token or ""
    if headers is not None:
        try:
            auth = auth or str(headers.get("Authorization") or "")
            extra = extra or str(headers.get("X-Live-Token") or "")
        except Exception:
            pass
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return extra.strip() or _cookie_token(headers)


def session_is_live(market: str, now: Optional[datetime] = None) -> bool:
    """上市櫃 13:30、興櫃 15:00 之後不是盤中。"""
    from intraday_dual_track import MODE_LIVE, market_mode

    now = now or datetime.now(_TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=_TZ)
    return market_mode(now, market).mode == MODE_LIVE


def parse_book(raw: Any) -> List[float]:
    out: List[float] = []
    for part in str(raw or "").replace(",", "_").split("_"):
        part = part.strip()
        if not part:
            continue
        try:
            px = float(part)
        except ValueError:
            continue
        if px > 0:
            out.append(px)
        if len(out) >= 5:
            break
    return out


def _book_side(prices: Any, sizes: Any) -> List[Dict[str, Any]]:
    px = parse_book(prices)
    lots: List[Optional[float]] = []
    for part in str(sizes or "").replace(",", "_").split("_"):
        part = part.strip()
        if not part:
            continue
        try:
            lots.append(float(part))
        except ValueError:
            lots.append(None)
        if len(lots) >= 5:
            break
    out: List[Dict[str, Any]] = []
    for i, price in enumerate(px):
        lot = lots[i] if i < len(lots) else None
        out.append({"px": price, "lots": lot})
    return out


def five_levels(quote: Dict[str, Any], *, emerging: bool) -> Optional[Dict[str, Any]]:
    if emerging:
        return None
    return {
        "bid": _book_side(quote.get("bid") or quote.get("b"), quote.get("bid_size") or quote.get("g")),
        "ask": _book_side(quote.get("ask") or quote.get("a"), quote.get("ask_size") or quote.get("f")),
    }


def minute_bar(bar: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """只用這一根自己的開高低收。不准拿日高日低去補影線。"""
    if not bar:
        return None
    try:
        return {
            "t": str(bar.get("t") or ""),
            "o": float(bar.get("o")),
            "h": float(bar.get("h")),
            "l": float(bar.get("l")),
            "c": float(bar.get("c")),
            "v": float(bar.get("v") or 0),
        }
    except (TypeError, ValueError):
        return None


def vwap_field(quote: Dict[str, Any], *, emerging: bool) -> Dict[str, Any]:
    if emerging:
        avg = quote.get("avg_price")
        try:
            avg_f = float(avg) if avg not in (None, "") else 0.0
        except (TypeError, ValueError):
            avg_f = 0.0
        if avg_f > 0:
            return {"vwap": avg_f, "vwap_kind": "avg_price"}
        return {"vwap": None, "vwap_kind": "hidden"}
    try:
        turn = float(quote.get("turnover") or 0)
        vol = float(quote.get("volume") or 0)
    except (TypeError, ValueError):
        turn, vol = 0.0, 0.0
    if turn > 0 and vol > 0:
        return {"vwap": round(turn / vol, 4), "vwap_kind": "估均"}
    return {"vwap": None, "vwap_kind": "hidden"}


def quote_prev_close(df: Any, today_ymd: str) -> float:
    """隔日盤中的昨收是最新已收盤日 K，不是再往前一根。"""
    if df is None or getattr(df, "empty", True):
        return 0.0
    last_d = _ymd(df["date"].iloc[-1])
    last_live = False
    if "is_live" in getattr(df, "columns", []):
        last_live = str(df["is_live"].iloc[-1]).lower() == "true"
    today = "".join(ch for ch in str(today_ymd or "") if ch.isdigit())[:8]
    if last_d and today and last_d < today and not last_live:
        return float(df["close"].iloc[-1])
    if len(df) > 1:
        return float(df["close"].iloc[-2])
    return float(df["close"].iloc[-1])


def session_open_for_daily(now: Optional[datetime] = None) -> bool:
    """09:00 以後的開市日才把報價收成當日未收 K。盤前殘價不另開一根。"""
    now = now or datetime.now(_TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=_TZ)
    else:
        now = now.astimezone(_TZ)
    if now.weekday() >= 5 or (now.hour, now.minute) < (9, 0):
        return False
    try:
        from trading_calendar import is_tw_open_calendar_day

        return bool(is_tw_open_calendar_day(now.strftime("%Y%m%d")))
    except Exception:
        return False


def memory_daily(df: Any, quote: Dict[str, Any], today: str) -> Any:
    """當日報價併進日 K 的記憶體複本。已收盤的官方列不覆蓋，也不寫庫。

    併進去的那根標成未收。沒有 is_live 欄時也要補上，否則會被當成已收盤日。
    """
    if df is None or getattr(df, "empty", True) or not quote:
        return df
    try:
        from live_quote import session_bar_from_mis

        bar = session_bar_from_mis(quote)
    except Exception:
        return df
    if not bar:
        return df
    import pandas as pd

    out = df.copy()
    if "is_live" not in out.columns:
        out["is_live"] = False
    last = _ymd(out["date"].iloc[-1])
    if last == str(today) and str(out["is_live"].iloc[-1]).lower() != "true":
        return out
    row = out.iloc[-1].copy()
    row["date"] = str(today)
    row["open"] = bar["open"]
    row["high"] = bar["high"]
    row["low"] = bar["low"]
    row["close"] = bar["close"]
    row["volume"] = bar["volume"]
    row["is_live"] = True
    if last == str(today):
        out.iloc[-1] = row
        return out
    return pd.concat([out, pd.DataFrame([row])], ignore_index=True)


def _interval_step(interval: str, rows: List[Dict[str, Any]]) -> int:
    key = "".join(ch for ch in str(interval or "") if ch.isdigit())
    if key in {"1", "15", "30", "60"}:
        return int(key)
    if len(rows) >= 2:
        def _mins(stamp: str) -> int:
            digits = "".join(ch for ch in str(stamp or "") if ch.isdigit())
            if len(digits) < 12:
                return -1
            return int(digits[8:10]) * 60 + int(digits[10:12])

        gap = _mins(str(rows[-1].get("t") or "")) - _mins(str(rows[-2].get("t") or ""))
        if gap in {1, 15, 30, 60}:
            return gap
    return 60


def _minute_bucket(stamp: str, step: int) -> str:
    digits = "".join(ch for ch in str(stamp or "") if ch.isdigit())
    if len(digits) < 12 or step <= 0:
        return digits
    total = int(digits[8:10]) * 60 + int(digits[10:12])
    floored = (total // step) * step
    hour, minute = divmod(floored, 60)
    return f"{digits[:8]}{hour:02d}{minute:02d}"


def splice_minute(
    rows: List[Dict[str, Any]],
    quote: Dict[str, Any],
    today: str,
    now: Optional[datetime] = None,
    interval: str = "",
) -> List[Dict[str, Any]]:
    """同一分鐘桶更新最後一根。跨入下一根 1／15／30／60 分桶就新增，不准改到前一日。"""
    rows = list(rows or [])
    if not quote:
        return rows
    px = _num(quote.get("close") or quote.get("price"))
    if px <= 0:
        return rows
    vol = _num(quote.get("volume"))
    clock = now or datetime.now(_TZ)
    step = _interval_step(interval, rows)
    stamp = f"{today}{clock.strftime('%H%M')}" if today else clock.strftime("%Y%m%d%H%M")
    bucket = _minute_bucket(stamp, step)
    if rows and _minute_bucket(str(rows[-1].get("t") or ""), step) == bucket:
        last = dict(rows[-1])
        last["c"] = px
        last["h"] = max(_num(last.get("h")), px)
        prev_l = _num(last.get("l"))
        last["l"] = min(prev_l, px) if prev_l > 0 else px
        if vol > 0:
            last["v"] = vol
        last["live"] = True
        rows[-1] = last
        return rows
    rows.append({"t": bucket, "o": px, "h": px, "l": px, "c": px, "v": vol, "live": True})
    return rows


def _pct_from_anchor(text: str) -> float:
    hit = re.search(r"([+-]?\d+(?:\.\d+)?)\s*%", str(text or ""))
    try:
        return float(hit.group(1)) if hit else 0.0
    except (TypeError, ValueError):
        return 0.0


def _minute_pivot_rows(bars: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """60 分 K 之字折線跟放大鏡共用這一組價。"""
    try:
        from elliott_wave_engine import fmt_px
        from wave_confirm_60m import zz60
    except Exception:
        return []
    rows = list(bars or [])
    pivots = list(zz60(rows))
    labeled = set()
    try:
        from wave_confirm_60m import recent_structure

        _kind, _line, used = recent_structure(rows, fmt_px, pivots)
        labeled = {(str(p.get("t") or ""), str(p.get("kind") or "")) for p in used}
    except Exception:
        labeled = set()
    out: List[Dict[str, Any]] = []
    for piv in pivots:
        px = _num(piv.get("price"))
        if px <= 0:
            continue
        key = (str(piv.get("t") or ""), str(piv.get("kind") or ""))
        out.append({
            "t": key[0],
            "price": px,
            "kind": key[1],
            "label": f"轉 {fmt_px(px)}" if key in labeled or not labeled else "",
        })
    return out


def apply_script_probs(res: Any, df: Any, *, us_pct: float = 0.0, market: str = "") -> None:
    """劇本機率跟靜態圖同一份官方收盤快照，含美股錨。"""
    if df is None or getattr(df, "empty", True) or "close" not in getattr(df, "columns", []) or len(df) < 2:
        return
    try:
        from types import SimpleNamespace

        from chart_audit import build_snapshot, compute_scenario_probabilities

        def _at(col: str, i: int, fallback: float) -> float:
            if col not in df.columns:
                return fallback
            try:
                return float(df[col].iloc[i])
            except (TypeError, ValueError):
                return fallback

        last = _at("close", -1, 0.0)
        prev = _at("close", -2, last)
        quote = SimpleNamespace(
            price=last,
            open=_at("open", -1, last),
            high=_at("high", -1, last),
            low=_at("low", -1, last),
            ref_price=prev,
            t1_close=prev,
            market=market or ("興櫃" if getattr(res, "open_is_ref", False) else "上市"),
            cum_lots=_at("volume", -1, 0.0),
        )
        audit = build_snapshot(res, quote)
        audit.script_probs = compute_scenario_probabilities(
            res, audit, getattr(res, "main_force", None), float(us_pct or 0.0),
        )
    except Exception:
        return
    face = dict(getattr(res, "face", None) or {})
    face["audit"] = audit.as_meta()
    res.face = face
    res._live_audit = audit


def limit_pair(ref: float, emerging: bool) -> Dict[str, float]:
    if emerging or ref <= 0:
        return {}
    try:
        from intraday_dual_track import limit_prices

        up, dn = limit_prices(ref)
    except Exception:
        return {}
    if up <= 0 or dn <= 0:
        return {}
    return {"limit_up": up, "limit_down": dn}


def build_tick(
    sid: str,
    quote: Dict[str, Any],
    *,
    market: str,
    emerging: bool,
    bar: Optional[Dict[str, Any]] = None,
    bar_30: Optional[Dict[str, Any]] = None,
    bar_15: Optional[Dict[str, Any]] = None,
    bar_1: Optional[Dict[str, Any]] = None,
    disposition: bool = False,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """報價、量、五檔、最新 60／30／15／1 分 K。沒有買賣比，處置股不補 U 型預計量。"""
    try:
        price = float(quote.get("close") or quote.get("price") or 0)
        volume = float(quote.get("volume") or 0)
    except (TypeError, ValueError):
        price, volume = 0.0, 0.0
    out = {
        "stock_id": str(sid),
        "price": price,
        "volume_lots": volume,
        "is_live": session_is_live(market, now),
        "is_emerging": bool(emerging),
        "book": five_levels(quote, emerging=emerging),
        "bar_60m": minute_bar(bar),
        "bar_30m": minute_bar(bar_30),
        "bar_15m": minute_bar(bar_15),
        "bar_1m": minute_bar(bar_1),
        "disposition": bool(disposition),
    }
    out.update(vwap_field(quote, emerging=emerging))
    ref = _num(quote.get("prev_close") or quote.get("reference") or quote.get("yesterday_close") or 0)
    if emerging:
        out["limit_up"] = None
        out["limit_down"] = None
    else:
        out["limit_up"] = None
        out["limit_down"] = None
        out.update(limit_pair(ref, False))
    out["alert_flash"] = "none"
    out["market_regime_context"] = {
        "twii_regime": "unavailable",
        "us_sox_night_flag": "unavailable",
        "headwind_warning": False,
        "as_of": None,
    }
    try:
        from wave_core_guard import get_effective_volume
        import pandas as pd

        live_now = bool(out["is_live"]) and not emerging and not disposition
        probe = pd.DataFrame({"volume": [volume, volume], "is_live": [False, live_now]})
        vol = get_effective_volume(
            probe, -1, is_live=live_now, market_type="興櫃" if emerging else "TWSE",
        )
        out["effective_volume"] = vol
    except Exception:
        out["effective_volume"] = {
            "raw_vol": volume, "effective_vol": volume, "is_projected": False,
            "vol_reliable": False, "vr5": None, "vr20": None, "dvr": None, "shrink": None,
        }
    lock = macro_lock_decision(
        str(sid),
        price=price,
        confirm=_num(quote.get("confirm_price")),
        invalid=_num(quote.get("invalid_price")),
        bar15=str((bar_15 or {}).get("t") or ""),
        bar60=str((bar or {}).get("t") or ""),
        frozen=not bool(out["is_live"]),
        pending_macro=str(quote.get("pending_macro") or ""),
    )
    out.update(lock)
    defense = _num(quote.get("invalid_price") or quote.get("defense") or 0)
    if defense:
        out["defense_distance_pct"] = round((price - defense) / defense * 100.0, 2)
    probs = quote.get("script_probs")
    if isinstance(probs, (list, tuple)) and len(probs) == 3:
        out["script_probs"] = [int(probs[0]), int(probs[1]), int(probs[2])]
    return out


def cached_tick(sid: str, fetch: Callable[[], Dict[str, Any]], *, now: Optional[float] = None) -> Dict[str, Any]:
    """4 秒單飛。同一檔同時只打一次上游。"""
    key = str(sid)
    clock = time.monotonic() if now is None else float(now)
    with _guard:
        hit = _cache.get(key)
        if hit and clock - hit[0] < _TTL_SEC:
            return hit[1]
        lock = _flight.setdefault(key, threading.Lock())
    with lock:
        clock = time.monotonic() if now is None else float(now)
        with _guard:
            hit = _cache.get(key)
            if hit and clock - hit[0] < _TTL_SEC:
                return hit[1]
        payload = fetch()
        with _guard:
            _cache[key] = (time.monotonic() if now is None else clock, payload)
        return payload


def clear_tick_cache() -> None:
    with _guard:
        _cache.clear()



def _ymd(raw: Any) -> str:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return digits[:8] if len(digits) >= 8 else digits


def _bar_is_live(raw: Any) -> bool:
    """未收旗標。pandas／numpy 的真值不能只用 is True。"""
    if raw is True:
        return True
    try:
        if raw == True:  # noqa: E712
            return True
    except Exception:
        return False
    return str(raw).strip().lower() in {"true", "1", "1.0"}


def official_last_ymd(db_path: str, sid: str) -> str:
    """這檔已寫進官方日 K 的最後一天。沒寫進庫的日子不當收盤。"""
    import sqlite3

    if not db_path or not sid:
        return ""
    try:
        con = sqlite3.connect(str(db_path), timeout=4)
    except sqlite3.Error:
        return ""
    try:
        for table in ("daily_quotes", "emerging_quotes"):
            row = con.execute(
                f"SELECT MAX(date) FROM {table} WHERE stock_id=?",
                (str(sid),),
            ).fetchone()
            if row and row[0]:
                digits = "".join(ch for ch in str(row[0]) if ch.isdigit())
                if len(digits) >= 8:
                    return digits[:8]
    except sqlite3.Error:
        return ""
    finally:
        con.close()
    return ""


DAILY_BARS = 400


def _regime_or_empty(db_path: str) -> Dict[str, Any]:
    try:
        from wave_core_guard import load_market_regime_context

        return load_market_regime_context(db_path)
    except Exception:
        return {
            "twii_regime": "unavailable",
            "us_sox_night_flag": "unavailable",
            "headwind_warning": False,
            "as_of": None,
        }
_CLOSED_CACHE: Dict[tuple, Any] = {}
_MACRO_STATE: Dict[str, Dict[str, Any]] = {}


def cached_closed_frame(sid: str, last_closed: str, loader):
    """同一檔、同一個已收盤日，400 根日 K 不跟著 4 秒輪詢重掃。"""
    key = (str(sid or ""), str(last_closed or "")[:8])
    if key[1] and key in _CLOSED_CACHE:
        return _CLOSED_CACHE[key]
    frame = loader()
    if key[1] and frame is not None:
        for old in [item for item in _CLOSED_CACHE if item[0] == key[0] and item != key]:
            _CLOSED_CACHE.pop(old, None)
        _CLOSED_CACHE[key] = frame
    return frame


def clip_frozen_minutes(series, last_closed: str, *, frozen: bool):
    """收盤定格只留已收盤日以前的分 K，隔日盤中那根不混進來。"""
    rows = list(series or [])
    if not frozen:
        return rows
    cap = str(last_closed or "")[:8]
    if not cap:
        return rows
    kept = []
    for bar in rows:
        raw = str((bar or {}).get("t") or (bar or {}).get("date") or "")
        day = "".join(ch for ch in raw if ch.isdigit())[:8]
        if day and day > cap:
            continue
        kept.append(bar)
    return kept


def macro_lock_decision(
    sid: str,
    *,
    price: float,
    confirm: float = 0.0,
    invalid: float = 0.0,
    bar15: str = "",
    bar60: str = "",
    frozen: bool = False,
    mode_changed: bool = False,
    pending_macro: str = "",
) -> Dict[str, Any]:
    """4 秒輪詢不翻大級別。收盤、關鍵價超過 0.5%、或 15／60 分換根才重評。"""
    prev = dict(_MACRO_STATE.get(str(sid)) or {})
    if not confirm:
        confirm = float(prev.get("confirm") or 0)
    if not invalid:
        invalid = float(prev.get("invalid") or 0)
    if prev.get("frozen") is not None and bool(prev.get("frozen")) != bool(frozen):
        mode_changed = True
    alert = ""
    if invalid and price < invalid:
        alert = "跌破失效線"
    elif confirm and abs(price - confirm) / max(confirm, 1e-9) <= 0.003 and price >= confirm * 0.997:
        alert = "觸及確認價"
    elif invalid and price >= invalid and (price - invalid) / max(invalid, 1e-9) <= 0.003:
        alert = "逼近防守線"
    reason = "維持快取"
    recompute = False
    if frozen or mode_changed:
        recompute = True
        reason = "收盤定格" if frozen else "模式切換"
    else:
        prev_px = float(prev.get("price") or price)
        if confirm and abs(price - confirm) / max(confirm, 1e-9) > 0.005 and (price > confirm) != (prev_px > confirm):
            recompute = True
            reason = "突破確認價超過 0.5%"
        elif invalid and price < invalid * 0.995 and not (prev_px < invalid * 0.995):
            recompute = True
            reason = "跌破失效價超過 0.5%"
        elif prev.get("bar15") is not None and (bar15 != prev.get("bar15") or bar60 != prev.get("bar60")):
            recompute = True
            reason = "15 分或 60 分換根"
    macro = str(prev.get("macro_primary") or pending_macro or "")
    if recompute and pending_macro:
        macro = pending_macro
    state = {
        "price": price,
        "bar15": bar15,
        "bar60": bar60,
        "macro_primary": macro,
        "confirm": confirm,
        "invalid": invalid,
        "frozen": bool(frozen),
    }
    _MACRO_STATE[str(sid)] = state
    return {
        "macro_primary": macro,
        "macro_locked_reason": reason,
        "intraday_trigger_alert": alert,
        "recompute": recompute,
    }


def chart_bars(df: Any, limit: int = DAILY_BARS) -> tuple:
    """已收盤日K與盤中未收那根分開。未收不當收盤。"""
    closed: List[Dict[str, Any]] = []
    session = None
    if df is None or getattr(df, "empty", True):
        return closed, session
    for _, row in df.tail(int(limit or DAILY_BARS)).iterrows():
        try:
            item = {
                "t": _ymd(row.get("date")),
                "o": float(row["open"]),
                "h": float(row["high"]),
                "l": float(row["low"]),
                "c": float(row["close"]),
                "v": float(row.get("volume") or 0),
            }
        except (TypeError, ValueError, KeyError):
            continue
        if not item["t"] or item["c"] <= 0:
            continue
        if _bar_is_live(row.get("is_live")):
            item["live"] = True
            session = item
        else:
            item["live"] = False
            closed.append(item)
    return closed, session


def drop_unofficial_tail(closed: List[Dict[str, Any]], session: Any, cap: str) -> tuple:
    """比官方日 K 還新的柱留在未收，不當最後一根收盤。"""
    if not cap:
        return closed, session
    kept: List[Dict[str, Any]] = []
    for item in closed:
        if str(item.get("t") or "") > cap:
            item["live"] = True
            session = item
            continue
        kept.append(item)
    return kept, session


def pattern_point_caption(label: str) -> str:
    """型態點的顯示名。跟股票名稱分開，避免「上軌2頂」寫進頂欄。"""
    text = str(label or "").strip()
    token = text.split()[0] if text.split() else text
    if not token:
        return ""
    from chart_patterns import point_kind

    kind = point_kind(token)
    if not token.endswith(("頂", "底")):
        token = token + ("頂" if kind == "H" else "底")
    return token


def _pivot_row(label: Any, piv: Any, role: str, dates: Optional[Sequence] = None) -> Optional[Dict[str, Any]]:
    try:
        price = float(getattr(piv, "price", 0) or 0)
    except (TypeError, ValueError):
        return None
    if price <= 0:
        return None
    return {
        "label": str(label or ""),
        "date": _pivot_ymd(piv, dates),
        "price": price,
        "kind": str(getattr(piv, "kind", "") or ""),
        "role": role,
    }


def _pivot_ymd(piv: Any, dates: Optional[Sequence]) -> str:
    """轉折日一律 8 碼，從同一份日 K 的 date 取出。"""
    raw = _ymd(getattr(piv, "date_str", ""))
    if len(raw) >= 8:
        return raw[:8]
    try:
        idx = int(getattr(piv, "idx", -1))
    except (TypeError, ValueError):
        idx = -1
    series = list(dates or [])
    if 0 <= idx < len(series):
        got = _ymd(series[idx])
        if len(got) >= 8:
            return got[:8]
    md = "".join(ch for ch in str(getattr(piv, "date_str", "") or "") if ch.isdigit())
    if len(md) == 4:
        for item in reversed(series):
            got = _ymd(item)
            if len(got) >= 8 and got[4:8] == md:
                return got[:8]
    return raw


def _minute_series(sid: str, db_path: str, tf: str) -> List[Dict[str, Any]]:
    try:
        from kline_hop import load_minute_bars

        rows = load_minute_bars(sid, tf, db_path) or []
    except Exception:
        return []
    if str(tf) in ("60", "60m"):
        from wave_confirm_60m import clean_60m

        rows = clean_60m(rows)
    out: List[Dict[str, Any]] = []
    for row in rows[-240:]:
        bar = minute_bar(row)
        if bar:
            out.append(bar)
    return out


def _micro_marks(sid: str, db_path: str) -> List[Dict[str, Any]]:
    """60 分 K 放大鏡與靜態圖區 4 共用的細微波。"""
    from wave_confirm_60m import core_swings

    swings = core_swings(_minute_series(sid, db_path, "60")[-70:])
    return [
        {"t": m["t"], "price": m["price"], "kind": m["kind"], "label": m["label"]}
        for m in swings
    ]


def _us_line(sid: str, db_path: str) -> str:
    try:
        from scenario_forecast_chart import _us_anchor_line, industry_tags_for

        return str(_us_anchor_line(industry_tags_for(sid, db_path), sid, db_path) or "") or "美股雙錨未載入"
    except Exception:
        return "美股雙錨未載入"


def attach_mis_book(quote: Dict[str, Any], sid: str) -> Dict[str, Any]:
    """終端自己補五檔價與張數。不改話筒那份報價快取。"""
    if quote.get("bid") or quote.get("ask"):
        return quote
    try:
        import requests
        from live_quote import _channels

        for ch in _channels(sid, str(quote.get("market") or "")):
            url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={ch}&json=1&delay=0"
            resp = requests.get(url, timeout=(2, 4), headers={"User-Agent": "WayneBot-terminal"})
            if resp.status_code != 200:
                continue
            arr = (resp.json() or {}).get("msgArray") or []
            if not arr or not str(arr[0].get("c") or "").strip():
                continue
            item = arr[0]
            quote["bid"] = str(item.get("b") or "")
            quote["ask"] = str(item.get("a") or "")
            quote["bid_size"] = str(item.get("g") or "")
            quote["ask_size"] = str(item.get("f") or "")
            break
    except Exception:
        return quote
    return quote


def _is_emerging(sid: str, db_path: str) -> bool:
    if not db_path:
        return False
    try:
        import sqlite3

        con = sqlite3.connect(db_path, timeout=4)
        try:
            row = con.execute(
                "SELECT market_type FROM stock_universe WHERE stock_id=? LIMIT 1",
                (str(sid),),
            ).fetchone()
        finally:
            con.close()
    except Exception:
        return False
    return str(row[0] if row else "").upper() in {"EM", "EMG", "EMERGING", "ROTC"} or "興櫃" in str(row[0] if row else "")


def _vol_ratio(df: Any) -> float:
    try:
        vols = [float(x or 0) for x in df["volume"].tolist()]
    except Exception:
        return 0.0
    if len(vols) < 6:
        return 0.0
    base = sum(vols[-6:-1]) / 5.0
    return (vols[-1] / base) if base > 0 else 0.0


def _num(raw: Any) -> float:
    try:
        val = float(raw or 0)
    except (TypeError, ValueError):
        return 0.0
    if val != val or val in (float("inf"), float("-inf")):
        return 0.0
    return val


def _vol_anchors(res: Any) -> List[Dict[str, Any]]:
    zone = getattr(res, "vol_zone", None)
    if not zone or len(zone) < 3:
        return []
    return [{"date": str(zone[0]), "low": _num(zone[1]), "high": _num(zone[2])}]


_FLASH_ZH = {
    "bear_exhaustion": "空頭五波末段，禁恐慌殺低",
    "pre_exit": "進入目標帶緩衝，分批觀察減碼",
    "false_break": "假突破警戒",
    "broken_defense": "收盤跌破防守",
    "breakout": "帶量站穩，結構觀察",
    "none": "",
}


def _alert_flash(payload: Dict[str, Any]) -> str:
    """只看結構化狀態。說明句裡的「破防守則停」不算已經破防。"""
    if str(payload.get("bear_note") or "").startswith("【禁"):
        return "bear_exhaustion"
    if payload.get("pre_exit"):
        return "pre_exit"
    if payload.get("false_break") is True:
        return "false_break"
    if payload.get("broken_defense") is True:
        return "broken_defense"
    if payload.get("breakout") is True:
        return "breakout"
    return "none"


def _ymd_at(dates: Sequence[Any], idx: Any) -> str:
    try:
        i = int(round(float(idx)))
    except (TypeError, ValueError):
        return ""
    if i < 0 or i >= len(dates):
        return ""
    raw = str(dates[i] or "").replace("-", "").replace("/", "")
    digits = "".join(ch for ch in raw if ch.isdigit())
    return digits[:8]


def _pattern_lines(res: Any, dates: Sequence[Any] | None = None) -> List[Dict[str, Any]]:
    """軌道用轉折的真實價，不用回歸線外推到空白處。"""
    from chart_patterns import point_kind

    cp = getattr(res, "chart_pattern", None)
    out: List[Dict[str, Any]] = []
    days = list(dates or [])
    groups: Dict[str, List[tuple]] = {"H": [], "L": []}
    for item in list(getattr(cp, "points", None) or []):
        if len(item) < 3:
            continue
        try:
            idx, price = int(item[0]), float(item[1])
        except (TypeError, ValueError):
            continue
        groups[point_kind(str(item[2]))].append((idx, price))
    for rows in groups.values():
        rows.sort()
        for a, b in zip(rows, rows[1:]):
            out.append({
                "label": "",
                "x0": float(a[0]), "y0": float(a[1]),
                "x1": float(b[0]), "y1": float(b[1]),
                "d0": _ymd_at(days, a[0]),
                "d1": _ymd_at(days, b[0]),
            })
    return out


def _dual_brief(res: Any) -> Dict[str, Any]:
    dual = getattr(res, "dual_scenario", None)
    if dual is None:
        return {}
    primary = getattr(dual, "primary", None)
    alt = getattr(dual, "alternate", None)
    def _side(br: Any) -> Dict[str, Any]:
        if br is None:
            return {}
        return {
            "rising": bool(getattr(br, "rising", False)),
            "targets": [float(x) for x in (getattr(br, "target_prices", None) or [])],
            "label": str(getattr(br, "label", "") or ""),
        }
    return {"primary": _side(primary), "alternate": _side(alt)}


def _structure_name(res: Any) -> str:
    from wave_registry import display_name

    cp = getattr(res, "chart_pattern", None)
    name = str(getattr(cp, "name", "") or "") if cp is not None else ""
    return display_name(str(getattr(res, "mode", "") or ""), name)


def _tactical(res: Any) -> Dict[str, str]:
    plan = getattr(res, "plan", None)
    ups = [str(x) for x in (getattr(plan, "up_lines", None) or [])][:2]
    downs = [str(x) for x in (getattr(plan, "down_lines", None) or [])][:3]
    down = "；".join(downs)
    try:
        from scenario_forecast_chart import _tidy_down_line

        down = _tidy_down_line(down)
    except Exception:
        down = down.replace("守防守價", "守支撐價")
    return {
        "status": str(getattr(res, "title_badge", "") or ""),
        "up": "；".join(ups),
        "down": down,
        "discipline": str(getattr(plan, "period", "") or ""),
    }


def resolve_query(db_path: str, text: str) -> str:
    """代號或中文股名。查無回空字串。"""
    q = str(text or "").strip()
    if not q or not db_path:
        return ""
    if q.isdigit():
        return q
    try:
        import sqlite3

        con = sqlite3.connect(db_path, timeout=4)
        try:
            row = con.execute(
                "SELECT stock_id FROM stock_universe WHERE stock_name=? OR stock_name LIKE ? ORDER BY stock_id LIMIT 1",
                (q, q + "%"),
            ).fetchone()
        finally:
            con.close()
    except Exception:
        return ""
    return str(row[0]) if row else ""


def build_init(db_path: str, sid: str) -> Optional[Dict[str, Any]]:
    """波浪算完後的 ScenarioViewModel。沒有官方日 K 就空，不補假數。"""
    from elliott_wave_engine import analyze_wave_structure
    from scenario_view_model import attach_rebound_shelf, build_scenario_view
    from scenario_forecast_chart import load_scenario_frame

    try:
        from kline_hop import ensure_scenario_minutes

        ensure_scenario_minutes(str(sid), str(db_path or ""))
    except Exception:
        pass
    df = cached_closed_frame(
        sid, official_last_ymd(str(db_path or ""), str(sid)),
        lambda: load_scenario_frame(sid, db_path, limit=DAILY_BARS),
    )
    if df is None or getattr(df, "empty", True):
        return None
    today = datetime.now(_TZ).strftime("%Y%m%d")
    quote: Dict[str, Any] = {}
    try:
        from live_quote import fetch_mis_quote

        quote = dict(fetch_mis_quote(sid) or {})
    except Exception:
        quote = {}
    frame = df
    shown = memory_daily(df, quote, today) if session_open_for_daily() else df
    bars60: List[Dict[str, Any]] = []
    try:
        from kline_hop import load_minute_bars

        cap = ""
        if "date" in getattr(df, "columns", []) and len(df):
            cap = "".join(ch for ch in str(df["date"].iloc[-1]) if ch.isdigit())[:8]
        bars60 = clip_frozen_minutes(
            list(load_minute_bars(sid, "60", db_path) or []),
            cap,
            frozen=not session_open_for_daily(),
        )
    except Exception:
        bars60 = []
    disp = None
    try:
        from disposition_status import disposition_for

        disp = disposition_for(sid, db_path)
    except Exception:
        disp = None
    ex_div = False
    try:
        import sqlite3

        con = sqlite3.connect(str(db_path or ""), timeout=4)
        try:
            hit = con.execute(
                "SELECT 1 FROM ex_rights WHERE stock_id=? AND replace(ex_date,'-','')=? LIMIT 1",
                (str(sid), today),
            ).fetchone()
            ex_div = bool(hit)
        finally:
            con.close()
    except Exception:
        ex_div = False
    ex_rows = []
    try:
        import sqlite3

        con = sqlite3.connect(str(db_path or ""), timeout=4)
        try:
            ex_rows = [
                {"stock_id": r[0], "ex_date": r[1], "kind": r[2], "close_before": r[3], "ref_price": r[4], "factor": r[5], "source": r[6]}
                for r in con.execute(
                    "SELECT stock_id, ex_date, kind, close_before, ref_price, factor, source FROM ex_rights WHERE stock_id=?",
                    (str(sid),),
                ).fetchall()
            ]
        finally:
            con.close()
    except Exception:
        ex_rows = []
    res = analyze_wave_structure(
        frame, str(sid), "", disposition=disp, bars60=bars60, ex_dividend=ex_div, ex_rights_rows=ex_rows,
    )
    try:
        from headless_core import attach_headless

        attach_headless(
            res, frame, minute_bars=bars60, market="TWII" if str(sid) in ("TWII", "TSE") else "",
            disposition=bool(disp), emerging_lots=None, ex_rights_rows=ex_rows,
        )
    except Exception:
        pass
    attach_rebound_shelf(res, frame)
    apply_script_probs(
        res, frame,
        us_pct=_pct_from_anchor(_us_line(str(sid), str(db_path or ""))),
        market="興櫃" if _is_emerging(str(sid), str(db_path or "")) else "上市",
    )
    session_prev = quote_prev_close(frame, today)
    last = frame.iloc[-1]
    last_ymd = "".join(ch for ch in str(last.get("date") or "") if ch.isdigit())[:8]
    official_pct = None
    try:
        from scenario_forecast_chart import _official_change_pct

        official_pct = _official_change_pct(
            str(db_path or ""), str(sid), last_ymd, _is_emerging(str(sid), str(db_path or "")),
        )
    except Exception:
        official_pct = None
    last_c = float(last["close"] or 0)
    if official_pct is not None and last_c > 0:
        prev = last_c / (1.0 + float(official_pct) / 100.0)
    else:
        prev = session_prev
    view = build_scenario_view(
        res,
        db_path=str(db_path or ""),
        stock_id=str(sid),
        quote_source="",
        sub_tf="60m" if bars60 else "",
        bars_n=len(bars60),
        prev_close=prev,
        last_bar={
            "open": float(last.get("open") or last["close"]),
            "high": float(last.get("high") or last["close"]),
            "low": float(last.get("low") or last["close"]),
            "close": float(last["close"]),
            "volume": float(last.get("volume") or 0),
            "vol_ratio": _vol_ratio(df),
        },
    )
    payload = view.to_dict()
    payload["prev_close"] = prev if official_pct is not None else session_prev
    payload["observe_date"] = last_ymd
    payload["observe_ohlc"] = {
        "o": float(last.get("open") or last_c),
        "h": float(last.get("high") or last_c),
        "l": float(last.get("low") or last_c),
        "c": last_c,
    }
    if official_pct is not None:
        payload["official_pct"] = float(official_pct)
    closed, session = chart_bars(shown, DAILY_BARS)
    closed, session = drop_unofficial_tail(
        closed, session, official_last_ymd(str(db_path or ""), str(sid)),
    )
    from market_board import resolve_stock_name, usable_stock_name

    hints = []
    try:
        hints.append(frame["stock_name"].iloc[-1])
    except Exception:
        pass
    name = resolve_stock_name(db_path, sid, *hints) or usable_stock_name(hints[0] if hints else "")
    dates = list(shown["date"]) if "date" in getattr(shown, "columns", []) else []
    majors = []
    for lab, piv in getattr(res, "major_pivots", None) or []:
        row = _pivot_row(lab, piv, "major", dates)
        if row:
            majors.append(row)
    if not majors:
        from types import SimpleNamespace

        cp = getattr(res, "chart_pattern", None)
        ctx = list(getattr(cp, "context", None) or [])
        keep_ctx = []
        if ctx:
            keep_ctx.append(max(ctx, key=lambda item: float(item[1])))
            low_ctx = min(ctx, key=lambda item: float(item[1]))
            if low_ctx is not keep_ctx[0]:
                keep_ctx.append(low_ctx)
        for idx, price, kind in keep_ctx:
            word = "前高" if str(kind) == "H" else "前低"
            row = _pivot_row(
                f"{word} {float(price):.1f}",
                SimpleNamespace(price=float(price), idx=int(idx), kind=str(kind)),
                "major", dates,
            )
            if row:
                majors.append(row)
        for item in list(getattr(cp, "points", None) or []):
            if len(item) < 3:
                continue
            try:
                idx, price = int(item[0]), float(item[1])
            except (TypeError, ValueError):
                continue
            lab = str(item[2] or "")
            caption = pattern_point_caption(lab)
            from chart_patterns import point_kind

            kind = point_kind(caption)
            row = _pivot_row(caption, SimpleNamespace(price=price, idx=idx, kind=kind), "major", dates)
            if row:
                majors.append(row)
    subs = []
    seen_sub = set()
    legs = list(getattr(res, "all_leg_reports", None) or [])
    active_leg = getattr(res, "active", None)
    if active_leg is not None:
        legs.append(active_leg)
    for leg in legs:
        for lab, piv in getattr(leg, "sub_waves", None) or []:
            row = _pivot_row(lab, piv, "sub", dates)
            if not row:
                continue
            key = (row.get("date"), round(float(row.get("price") or 0), 2))
            if key in seen_sub:
                continue
            seen_sub.add(key)
            subs.append(row)
    for lab, piv in getattr(res, "active_sub_pivots", None) or []:
        row = _pivot_row(lab, piv, "sub", dates)
        if not row:
            continue
        key = (row.get("date"), round(float(row.get("price") or 0), 2))
        if key in seen_sub:
            continue
        seen_sub.add(key)
        subs.append(row)
    w4 = getattr(res, "wave4_state", None)
    mf = getattr(res, "main_force", None)
    targets = []
    for key, val in (getattr(res, "targets", None) or {}).items():
        try:
            price = float(val)
        except (TypeError, ValueError):
            continue
        if price > 0:
            targets.append({"name": str(key), "price": price})
    if not payload.get("defense"):
        level = getattr(res, "defense_level", None)
        if level:
            try:
                payload["defense"] = float(level[0])
            except (TypeError, ValueError, IndexError):
                pass
    from market_board import format_lots, limits_for, no_trade_label, profile_for

    emerging = _is_emerging(str(sid), str(db_path or ""))
    board = profile_for("興櫃" if emerging else "TWSE")
    prev_px = _num(prev if official_pct is not None and prev and prev > 0 else (quote.get("yesterday_close") or prev))
    raw_pair = {} if board.limit_pct is None else limit_pair(prev_px, False)
    pair = limits_for(board, raw_pair.get("limit_up"), raw_pair.get("limit_down"))
    last_vol = float(last.get("volume") or 0)
    trail = []
    for rec in shown.tail(20).to_dict("records"):
        px = _num(rec.get("avg_price")) or _num(rec.get("close"))
        if px <= 0:
            continue
        raw = str(rec.get("date") or "").replace("-", "")
        trail.append({
            "t": "".join(ch for ch in raw if ch.isdigit())[:8],
            "o": _num(rec.get("open") or px),
            "h": _num(rec.get("high") or px),
            "l": _num(rec.get("low") or px),
            "c": px,
            "v": _num(rec.get("volume")),
        })
    flash = _alert_flash(payload)
    if no_trade_label(last_vol):
        flash = "none"
    payload.update({
        "stock_id": str(sid),
        "stock_name": name,
        "bars": closed,
        "session_bar": session,
        "pivots": majors,
        "subs": subs,
        "targets": targets,
        "anchor": str(getattr(res, "anchor_note", "") or "") or "未過起點，不定錨",
        "alternation": str(getattr(res, "alternation_note", "") or "") or "未走完，不判交替",
        "wave4": (f"{w4.label}｜{w4.note}" if w4 is not None else "非第4浪，不適用"),
        "main_force": (payload.get("naked_line") or (f"{mf.tag}｜{mf.detail}" if mf is not None else "日K不足，不判")),
        "tape_note": payload.get("naked_line") or payload.get("tape_note") or "",
        "us_anchor": _us_line(str(sid), str(db_path or "")),
        "minutes": {
            tf: clip_frozen_minutes(
                (
                    splice_minute(_minute_series(str(sid), str(db_path or ""), tf), quote, today, interval=tf)
                    if session_open_for_daily()
                    else _minute_series(str(sid), str(db_path or ""), tf)
                ),
                last_ymd,
                frozen=not session_open_for_daily(),
            )
            for tf in ("60", "30", "15", "1")
        },
        "minute_pivots": _minute_pivot_rows(
            clip_frozen_minutes(
                splice_minute(_minute_series(str(sid), str(db_path or ""), "60"), quote, today, interval="60")
                if session_open_for_daily()
                else _minute_series(str(sid), str(db_path or ""), "60"),
                last_ymd,
                frozen=not session_open_for_daily(),
            )
        ),
        "script_probs": list((((getattr(res, "face", None) or {}).get("audit") or {}).get("script_probs") or [])),
        "limit_up": pair.get("limit_up"),
        "limit_down": pair.get("limit_down"),
        "limit_basis": "當日" if official_pct is not None else "",
        "board": board.to_dict(),
        "volume_text": format_lots(last_vol, board),
        "no_trade": bool(no_trade_label(last_vol)),
        "no_trade_label": no_trade_label(last_vol),
        "avg_trail": trail,
        "midway_subwave_plan": str(getattr(res, "midway_subwave_plan", "") or ""),
        "pattern_catalog": __import__("wave_registry", fromlist=["catalog"]).catalog(),
        "fib_lines": [
            {"name": str(k), "price": float(v)}
            for k, v in (getattr(res, "fib_levels", None) or {}).items()
            if _num(v) > 0
        ],
        "vol_anchors": _vol_anchors(res),
        "alert_flash": flash,
        "market_regime_context": _regime_or_empty(str(db_path or "")),
        "alert_banner": _FLASH_ZH.get(flash, ""),
        "is_emerging": emerging,
        "pattern_lines": _pattern_lines(res, dates),
        "micro_marks": _micro_marks(str(sid), str(db_path or "")),
        "dual_scenario": _dual_brief(res),
        "structure": _structure_name(res),
        "tactical": _tactical(res),
        "extended": bool(getattr(res, "extended", False)),
        "trail_text": "未進延伸浪" if float(payload.get("trailing_stop") or 0) <= 0 else "",
    })
    try:
        from scenario_view_model import portrait_card_rows

        res.scenario_view = view
        left_rows, right_rows = portrait_card_rows(res)
        payload["portrait_left"] = left_rows
        payload["portrait_right"] = right_rows
    except Exception:
        payload["portrait_left"] = []
        payload["portrait_right"] = []
    return payload


def page_html(sid: str) -> str:
    from pathlib import Path

    safe = "".join(ch for ch in str(sid or "") if ch.isalnum())[:8]
    raw = Path(__file__).with_name("live_terminal_face.html").read_text(encoding="utf-8")
    return raw.replace("__SID__", safe)


def load_tick(sid: str, db_path: str = "") -> Dict[str, Any]:
    """組一筆終端報價。上游沿用既有抓價，這層自己的 4 秒快取不寫進話筒那份。"""
    quote: Dict[str, Any] = {}
    try:
        from live_quote import fetch_mis_quote

        quote = dict(fetch_mis_quote(sid) or {})
    except Exception:
        quote = {}
    quote = attach_mis_book(quote, sid)
    emerging = str(quote.get("market") or "").upper() in {"EM", "EMG", "興櫃"}
    market = "EM" if emerging else "TW"
    bar = None
    bar_30 = None
    bar_15 = None
    bar_1 = None
    try:
        from kline_hop import load_minute_bars

        today_tick = datetime.now(_TZ).strftime("%Y%m%d")

        def _last_live(tf: str) -> Optional[Dict[str, Any]]:
            series = clip_frozen_minutes(
                list(load_minute_bars(sid, tf, db_path) or []),
                official_last_ymd(str(db_path or ""), str(sid)),
                frozen=not session_open_for_daily(),
            )
            merged = splice_minute(series, quote, today_tick, interval=tf) if session_open_for_daily() else series
            return merged[-1] if merged else None

        bar = _last_live("60")
        bar_30 = _last_live("30")
        bar_15 = _last_live("15")
        bar_1 = _last_live("1")
    except Exception:
        bar = None
        bar_30 = None
        bar_15 = None
        bar_1 = None
    disposition = False
    try:
        from disposition_status import disposition_for

        info = disposition_for(sid, db_path)
        disposition = bool(getattr(info, "is_disposition", False))
    except Exception:
        disposition = False
    if quote.get("close") or quote.get("price"):
        try:
            from elliott_wave_engine import analyze_wave_structure
            from scenario_forecast_chart import _attach_session_close
            from vol_zone_chart import load_official_ohlc, official_work

            today = datetime.now(_TZ).strftime("%Y%m%d")
            closed = cached_closed_frame(
                sid, official_last_ymd(str(db_path or ""), str(sid)),
                lambda: _attach_session_close(
                    official_work(load_official_ohlc(sid, db_path, DAILY_BARS)), sid, db_path,
                ),
            )
            frame = memory_daily(closed, quote, today) if session_open_for_daily() else closed
            basis = closed if closed is not None and not getattr(closed, "empty", True) else frame
            if basis is not None and not getattr(basis, "empty", True):
                from disposition_status import disposition_for

                info = None
                try:
                    info = disposition_for(sid, db_path)
                except Exception:
                    info = None
                series = clip_frozen_minutes(
                    list(load_minute_bars(sid, "60", db_path) or []),
                    official_last_ymd(str(db_path or ""), str(sid)),
                    frozen=not session_open_for_daily(),
                )
                if session_open_for_daily():
                    series = splice_minute(series, quote, today, interval="60")
                res = analyze_wave_structure(
                    basis, str(sid), "", disposition=info,
                    bars60=series,
                )
                apply_script_probs(
                    res, basis,
                    us_pct=_pct_from_anchor(_us_line(str(sid), str(db_path or ""))),
                    market="興櫃" if emerging else "上市",
                )
                quote["script_probs"] = ((res.face or {}).get("audit") or {}).get("script_probs")
                quote["pending_macro"] = str(getattr(res, "mode", "") or "")
                quote["invalid_price"] = float(getattr(res, "invalidation_price", 0) or 0)
                w4 = getattr(res, "wave4_state", None)
                quote["confirm_price"] = float(getattr(w4, "confirm_price", 0) or 0)
                if not quote.get("yesterday_close"):
                    quote["yesterday_close"] = quote_prev_close(basis, today)
        except Exception:
            pass
    tick = build_tick(
        sid, quote, market=market, emerging=emerging,
        bar=bar, bar_30=bar_30, bar_15=bar_15, bar_1=bar_1, disposition=disposition,
    )
    tick["market_regime_context"] = _regime_or_empty(str(db_path or ""))
    return tick


def terminal_url(sid: str) -> str:
    from config import get_public_base_url

    base = str(get_public_base_url() or "").rstrip("/")
    safe = "".join(ch for ch in str(sid or "") if ch.isalnum())[:8]
    url = f"{base}/live/terminal/{safe}"
    tok = expected_token()
    if tok:
        url = f"{url}#{tok}"
    return url
