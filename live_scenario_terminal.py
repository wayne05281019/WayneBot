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
    return extra.strip()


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


def five_levels(quote: Dict[str, Any], *, emerging: bool) -> Optional[Dict[str, List[float]]]:
    if emerging:
        return None
    return {
        "bid": parse_book(quote.get("bid") or quote.get("b")),
        "ask": parse_book(quote.get("ask") or quote.get("a")),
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


def build_tick(
    sid: str,
    quote: Dict[str, Any],
    *,
    market: str,
    emerging: bool,
    bar: Optional[Dict[str, Any]] = None,
    disposition: bool = False,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """報價、量、五檔、最新 60 分 K。沒有買賣比，處置股不補 U 型預計量。"""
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
        "book": five_levels(quote, emerging=emerging),
        "bar_60m": minute_bar(bar),
        "disposition": bool(disposition),
    }
    out.update(vwap_field(quote, emerging=emerging))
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


def build_init(db_path: str, sid: str) -> Optional[Dict[str, Any]]:
    """波浪算完後的 ScenarioViewModel。沒有官方日 K 就空，不補假數。"""
    from elliott_wave_engine import analyze_wave_structure
    from scenario_view_model import build_scenario_view
    from wayne_navigator import _load_ohlc

    df = _load_ohlc(sid, db_path, days=180)
    if df is None or getattr(df, "empty", True):
        return None
    res = analyze_wave_structure(df, str(sid), "")
    prev = float(df["close"].iloc[-2]) if len(df) > 1 else float(df["close"].iloc[-1])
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
    return view.to_dict()


def page_html(sid: str) -> str:
    safe = "".join(ch for ch in str(sid or "") if ch.isalnum())[:8]
    return f"""<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{safe or "即時"} 情境終端</title>
<style>
body {{ margin:0; background:#0b0f17; color:#F8FAFC; font-family:sans-serif; }}
canvas {{ width:100%; height:100vh; display:block; }}
</style></head>
<body><canvas id="c"></canvas>
<script>
const sid = {safe!r};
const canvas = document.getElementById("c");
const ctx = canvas.getContext("2d");
function token() {{
  const h = (location.hash || "").replace(/^#/, "");
  const q = new URLSearchParams(location.search).get("token") || "";
  return h || q;
}}
function paint(msg) {{
  const dpr = window.devicePixelRatio || 1;
  canvas.width = window.innerWidth * dpr;
  canvas.height = window.innerHeight * dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = "#0b0f17";
  ctx.fillRect(0, 0, window.innerWidth, window.innerHeight);
  ctx.fillStyle = "#E7C98A";
  ctx.font = "28px sans-serif";
  ctx.fillText(sid || "即時終端", 24, 48);
  ctx.fillStyle = "#F8FAFC";
  ctx.font = "22px sans-serif";
  const lines = String(msg || "").split("\\n");
  lines.forEach((line, i) => ctx.fillText(line, 24, 96 + i * 32));
}}
async function pull() {{
  const tok = token();
  if (!tok) {{ paint("需要權杖"); return; }}
  const head = {{ "Authorization": "Bearer " + tok }};
  try {{
    const init = await fetch("/api/live-scenario/" + sid + "/init", {{ headers: head }});
    const tick = await fetch("/api/live-scenario/" + sid + "/tick", {{ headers: head }});
    if (init.status === 401 || tick.status === 401) {{ paint("權杖不對"); return; }}
    const view = await init.json();
    const live = await tick.json();
    const px = live.price != null ? live.price : "—";
    const vol = live.volume_lots != null ? live.volume_lots : "—";
    const liveFlag = live.is_live ? "盤中" : "已收";
    paint([view.industry_line || "", liveFlag + "  " + px, "量 " + vol, view.entry || ""].join("\\n"));
  }} catch (e) {{
    paint("讀取失敗");
  }}
}}
paint("讀取中");
pull();
setInterval(pull, 5000);
</script></body></html>
"""


def load_tick(sid: str, db_path: str = "") -> Dict[str, Any]:
    """組一筆終端報價。上游沿用既有抓價，這層自己的 4 秒快取不寫進話筒那份。"""
    quote: Dict[str, Any] = {}
    try:
        from live_quote import fetch_mis_quote

        quote = dict(fetch_mis_quote(sid) or {})
    except Exception:
        quote = {}
    emerging = str(quote.get("market") or "").upper() in {"EM", "EMG", "興櫃"}
    market = "EM" if emerging else "TW"
    bar = None
    try:
        from kline_hop import load_minute_bars

        bars = load_minute_bars(sid, "60", db_path) or []
        bar = bars[-1] if bars else None
    except Exception:
        bar = None
    disposition = False
    try:
        from disposition_status import disposition_for

        info = disposition_for(sid, db_path)
        disposition = bool(getattr(info, "is_disposition", False))
    except Exception:
        disposition = False
    return build_tick(
        sid, quote, market=market, emerging=emerging, bar=bar, disposition=disposition,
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
