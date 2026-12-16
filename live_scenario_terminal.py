# -*- coding: utf-8 -*-
"""情境預估網頁終端。只讀。快取與話筒 20 秒報價分開。"""
from __future__ import annotations

import hmac
import os
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional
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


def build_tick(
    sid: str,
    quote: Dict[str, Any],
    *,
    market: str,
    emerging: bool,
    bar: Optional[Dict[str, Any]] = None,
    bar_30: Optional[Dict[str, Any]] = None,
    disposition: bool = False,
    now: Optional[datetime] = None,
    prev_close: float = 0.0,
    session_bar: Optional[Dict[str, Any]] = None,
    contract: Optional[Dict[str, Any]] = None,
    bar_15: Optional[Dict[str, Any]] = None,
    bar_1: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """報價、量、五檔、最新 60／30 分 K。沒有買賣比，處置股不補 U 型預計量。"""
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
    if prev_close and prev_close > 0 and not emerging:
        from intraday_dual_track import limit_prices

        up, dn = limit_prices(float(prev_close))
        out["limit_up"] = up
        out["limit_down"] = dn
    if session_bar:
        out["session_bar"] = session_bar
    if contract:
        out["contract"] = contract
        out["alert_flash"] = str(contract.get("alert") or "")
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


def chart_bars(df: Any) -> tuple:
    """已收盤日K與盤中未收那根分開。未收不當收盤。"""
    closed: List[Dict[str, Any]] = []
    session = None
    if df is None or getattr(df, "empty", True):
        return closed, session
    for _, row in df.tail(400).iterrows():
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
        live = row.get("is_live")
        if live is True or str(live).lower() == "true":
            item["live"] = True
            session = item
        else:
            item["live"] = False
            closed.append(item)
    return closed, session


def _pivot_row(label: Any, piv: Any, role: str) -> Optional[Dict[str, Any]]:
    try:
        price = float(getattr(piv, "price", 0) or 0)
    except (TypeError, ValueError):
        return None
    if price <= 0:
        return None
    return {
        "label": str(label or ""),
        "date": _ymd(getattr(piv, "date_str", "")),
        "price": price,
        "kind": str(getattr(piv, "kind", "") or ""),
        "role": role,
    }


def _minute_series(sid: str, db_path: str, tf: str) -> List[Dict[str, Any]]:
    try:
        from kline_hop import load_minute_bars

        rows = load_minute_bars(sid, tf, db_path) or []
    except Exception:
        return []
    out: List[Dict[str, Any]] = []
    for row in rows[-240:]:
        bar = minute_bar(row)
        if bar:
            out.append(bar)
    return out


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
                "SELECT market FROM stock_universe WHERE stock_id=? LIMIT 1",
                (str(sid),),
            ).fetchone()
        finally:
            con.close()
    except Exception:
        return False
    return "興櫃" in str(row[0] if row else "")


def _pattern_lines(res: Any) -> List[Dict[str, Any]]:
    cp = getattr(res, "chart_pattern", None)
    out: List[Dict[str, Any]] = []
    for item in list(getattr(cp, "lines", None) or []):
        try:
            (x0, y0), (x1, y1) = item[0]
            out.append({
                "label": str(item[1] if len(item) > 1 else ""),
                "x0": float(x0), "y0": float(y0), "x1": float(x1), "y1": float(y1),
            })
        except (TypeError, ValueError, IndexError):
            continue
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
    cp = getattr(res, "chart_pattern", None)
    name = str(getattr(cp, "name", "") or "") if cp is not None else ""
    if name:
        return name
    return str(getattr(res, "mode", "") or "") or "結構未定"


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



def session_bar_from_quote(df: Any, quote: Dict[str, Any], today_ymd: str) -> Optional[Dict[str, Any]]:
    """官方日 K 還沒寫入時，用報價在記憶體補上當日那根。不寫資料庫。"""
    if df is None or getattr(df, "empty", True) or not quote:
        return None
    today = "".join(ch for ch in str(today_ymd or "") if ch.isdigit())[:8]
    last_d = _ymd(df["date"].iloc[-1])
    if not today or (last_d and last_d >= today):
        return None
    try:
        px = float(quote.get("close") or quote.get("price") or 0)
        o = float(quote.get("open") or px)
        h = float(quote.get("high") or px)
        lo = float(quote.get("low") or px)
        v = float(quote.get("volume") or quote.get("volume_lots") or 0)
    except (TypeError, ValueError):
        return None
    if px <= 0:
        return None
    return {
        "t": today,
        "o": o,
        "h": max(h, o, px),
        "l": min(x for x in (lo, o, px) if x > 0),
        "c": px,
        "v": v,
        "live": True,
    }


def _append_session(df: Any, bar: Dict[str, Any]) -> Any:
    import pandas as pd

    row = {
        "date": bar["t"],
        "open": bar["o"],
        "high": bar["h"],
        "low": bar["l"],
        "close": bar["c"],
        "volume": bar["v"],
        "is_live": True,
    }
    return pd.concat([df, pd.DataFrame([row])], ignore_index=True)


def build_init(db_path: str, sid: str) -> Optional[Dict[str, Any]]:
    """波浪算完後的 ScenarioViewModel。沒有官方日 K 就空，不補假數。"""
    from elliott_wave_engine import analyze_wave_structure
    from scenario_view_model import build_scenario_view
    from wayne_navigator import _load_ohlc

    df = _load_ohlc(sid, db_path, days=360)
    if df is None or getattr(df, "empty", True):
        return None
    today = datetime.now(_TZ).strftime("%Y%m%d")
    try:
        from kline_hop import ensure_scenario_minutes

        ensure_scenario_minutes(str(sid), str(db_path or ""), today)
    except Exception:
        pass
    quote: Dict[str, Any] = {}
    try:
        from live_quote import fetch_mis_quote

        quote = dict(fetch_mis_quote(str(sid)) or {})
    except Exception:
        quote = {}
    session = session_bar_from_quote(df, quote, today)
    if session:
        df = _append_session(df, session)
    res = analyze_wave_structure(df, str(sid), "")
    prev = quote_prev_close(df, today)
    last = df.iloc[-1]
    view = build_scenario_view(
        res,
        db_path=str(db_path or ""),
        stock_id=str(sid),
        quote_source="",
        sub_tf="",
        bars_n=0,
        prev_close=prev,
        last_bar={
            "open": float(last.get("open") or last["close"]),
            "high": float(last.get("high") or last["close"]),
            "low": float(last.get("low") or last["close"]),
            "close": float(last["close"]),
            "volume": float(last.get("volume") or 0),
        },
    )
    payload = view.to_dict()
    closed, session = chart_bars(df)
    name = ""
    try:
        name = str(df["stock_name"].iloc[-1] or "").strip()
    except Exception:
        name = ""
    majors = []
    for lab, piv in getattr(res, "major_pivots", None) or []:
        row = _pivot_row(lab, piv, "major")
        if row:
            majors.append(row)
    subs = []
    for lab, piv in getattr(res, "active_sub_pivots", None) or []:
        row = _pivot_row(lab, piv, "sub")
        if row:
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
        "main_force": (f"{mf.tag}｜{mf.detail}" if mf is not None else "日K不足，不判"),
        "us_anchor": _us_line(str(sid), str(db_path or "")),
        "minutes": {
            "60": _minute_series(str(sid), str(db_path or ""), "60"),
            "30": _minute_series(str(sid), str(db_path or ""), "30"),
            "15": _minute_series(str(sid), str(db_path or ""), "15"),
            "1": _minute_series(str(sid), str(db_path or ""), "1"),
        },
        "is_emerging": _is_emerging(str(sid), str(db_path or "")),
        "pattern_lines": _pattern_lines(res),
        "dual_scenario": _dual_brief(res),
        "structure": _structure_name(res),
        "tactical": _tactical(res),
    })
    from unified_wave_contract import build_contract

    contract = build_contract(res, df, last_c=float(df["close"].iloc[-1]))
    payload["contract"] = contract.to_dict()
    payload["alert_flash"] = contract.alert
    payload["pattern_points"] = contract.pattern_points
    payload["vol_anchors"] = contract.vol_anchors
    if not payload.get("pattern_lines"):
        payload["pattern_lines"] = contract.pattern_lines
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
    try:
        from kline_hop import load_minute_bars

        bars = load_minute_bars(sid, "60", db_path) or []
        bar = bars[-1] if bars else None
        bars30 = load_minute_bars(sid, "30", db_path) or []
        bar_30 = bars30[-1] if bars30 else None
    except Exception:
        bar = None
        bar_30 = None
    disposition = False
    try:
        from disposition_status import disposition_for

        info = disposition_for(sid, db_path)
        disposition = bool(getattr(info, "is_disposition", False))
    except Exception:
        disposition = False
    prev = 0.0
    session = None
    contract = None
    bar_15 = None
    bar_1 = None
    try:
        from kline_hop import load_minute_bars as _load_m

        b15 = _load_m(sid, "15", db_path) or []
        bar_15 = b15[-1] if b15 else None
        b1 = _load_m(sid, "1", db_path) or []
        bar_1 = b1[-1] if b1 else None
    except Exception:
        bar_15 = None
        bar_1 = None
    if db_path:
        try:
            from wayne_navigator import _load_ohlc
            from unified_wave_contract import build_contract
            from elliott_wave_engine import analyze_wave_structure

            today = datetime.now(_TZ).strftime("%Y%m%d")
            df = _load_ohlc(sid, db_path, days=360)
            if df is not None and not getattr(df, "empty", True):
                prev = quote_prev_close(df, today)
                session = session_bar_from_quote(df, quote, today)
                view_df = _append_session(df, session) if session else df
                res = analyze_wave_structure(view_df, str(sid), "")
                contract = build_contract(res, view_df, last_c=float(view_df["close"].iloc[-1])).to_dict()
        except Exception:
            prev = prev or 0.0
    return build_tick(
        sid, quote, market=market, emerging=emerging, bar=bar, bar_30=bar_30, disposition=disposition,
        prev_close=prev, session_bar=session, contract=contract, bar_15=bar_15, bar_1=bar_1,
    )


def terminal_url(sid: str) -> str:
    from config import get_public_base_url

    base = str(get_public_base_url() or "").rstrip("/")
    safe = "".join(ch for ch in str(sid or "") if ch.isalnum())[:8]
    url = f"{base}/live/terminal/{safe}"
    tok = expected_token()
    if tok:
        url = f"{url}#{tok}"
    return url
