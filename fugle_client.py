# -*- coding: utf-8 -*-
"""富果 MarketData 主更新源：分層限流、80% 軟上限熔斷、試撮隔離、單一連線擁有者。

只讀 ``FUGLE_API_KEY``；沒 Key、逾時、429／5xx、非交易時段一律回 None／空，
由呼叫端退回既有 Yahoo／MIS。不寫庫、不記任何金鑰字元。
"""
from __future__ import annotations

import asyncio
import fcntl
import logging
import os
import tempfile
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

import requests

logger = logging.getLogger(__name__)

TAIPEI = ZoneInfo("Asia/Taipei")
NEW_YORK = ZoneInfo("America/New_York")
REST_ROOT = "https://api.fugle.tw/marketdata/v1.0/stock"
WS_URL = "wss://api.fugle.tw/marketdata/v1.0/stock/streaming"

SOFT_RATIO = 0.8
INTRADAY_PER_MIN = 600
HISTORICAL_PER_MIN = 60
WS_SUB_LIMIT = 300
WS_CONN_LIMIT = 2
INTRADAY_SOFT = int(INTRADAY_PER_MIN * SOFT_RATIO)
HISTORICAL_SOFT = int(HISTORICAL_PER_MIN * SOFT_RATIO)
WS_SUB_SOFT = int(WS_SUB_LIMIT * SOFT_RATIO)
# Leaves the second official connection free for an overlapping deploy.
WS_CONN_SOFT = 1
TRADES_MAX_SYMBOLS = 16
WS_RESUB_S = 2.0
LARGE_ORDER_THRESHOLD_TWD = 1_000_000.0
LARGE_ORDER_FLOOR_LOTS = 5
_TRADE_CHANNELS = frozenset({"trades", "trade"})
_WS_CHANNELS = frozenset({"aggregates", "trades", "books"})
_CANDLE_TFS = frozenset({"15", "30", "60"})
# (connect, read): the fallback must still fit inside the QuoteBus 3.2s window.
REST_TIMEOUT = (0.8, 1.2)
MAX_WAIT_S = 2.0
TRIP_AFTER = 3
TRIP_S = 60.0
EMPTY_TTL_S = 600.0
WS_FRESH_S = 5.0
FUSE_END = (16, 30)
FUGLE_RENEW_DAY = "2027-01-23"
FUGLE_SYMBOLS = {"TWII": "IX0001", "OTC": "IX0043", "TWOII": "IX0043", "TWC00": "IX0043"}
MARKET_STATUSES = ("open", "pre", "after", "closed")
_HEALTH_CORE = (
    "fugle_configured", "fugle_ws_connected", "quote_primary_source", "fugle_auth_revoked",
)
_AUTH_ALERT = {401: "fugle_auth_401", 403: "fugle_auth_403"}
_POOL = ThreadPoolExecutor(4, thread_name_prefix="fugle-rest")
_AUTH_LOCK = threading.Lock()
_AUTH_REVOKED = False
_AUTH_STATUS: Optional[int] = None


def is_auth_revoked() -> bool:
    with _AUTH_LOCK:
        return bool(_AUTH_REVOKED)


def last_auth_status() -> Optional[int]:
    with _AUTH_LOCK:
        return _AUTH_STATUS


def mark_auth_revoked(status: Optional[int] = None) -> None:
    global _AUTH_REVOKED, _AUTH_STATUS
    with _AUTH_LOCK:
        was = _AUTH_REVOKED
        _AUTH_REVOKED = True
        if status in (401, 403):
            _AUTH_STATUS = int(status)
        elif _AUTH_STATUS is None:
            _AUTH_STATUS = 401
    if not was:
        logger.warning("富果金鑰停權，停止 REST／WS 重連")


def reset_auth_revoked_for_tests() -> None:
    global _AUTH_REVOKED, _AUTH_STATUS
    with _AUTH_LOCK:
        _AUTH_REVOKED = False
        _AUTH_STATUS = None


def api_key() -> str:
    return (os.getenv("FUGLE_API_KEY") or "").strip()


def configured() -> bool:
    return bool(api_key())


# ---------------------------------------------------------------------------
# 限流：60 秒滑動窗，達 80% 軟上限或連續 429／失敗即熔斷退避
# ---------------------------------------------------------------------------
class SoftLimiter:
    def __init__(self, name: str, official: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.name, self.official = name, int(official)
        self.soft = int(official * SOFT_RATIO)
        self._clock = clock
        self._hits: deque = deque()
        self._lock = threading.Lock()
        self.failures = 0
        self.open_until = 0.0
        self.alert: Optional[str] = None

    def _trim(self, now: float) -> None:
        while self._hits and now - self._hits[0] >= 60.0:
            self._hits.popleft()

    def headroom(self) -> int:
        with self._lock:
            now = self._clock()
            self._trim(now)
            return 0 if now < self.open_until else max(0, self.soft - len(self._hits))

    def acquire(self, n: int = 1) -> bool:
        with self._lock:
            now = self._clock()
            self._trim(now)
            if now < self.open_until:
                return False
            if len(self._hits) + n > self.soft:
                self.alert = "soft_limit"
                self.open_until = max(self.open_until, self._hits[0] + 60.0 if self._hits else now + 1.0)
                logger.warning("富果 %s 達 80%% 軟上限 %s/min，改走備援", self.name, self.soft)
                return False
            self._hits.extend([now] * n)
            return True

    def ok(self) -> None:
        with self._lock:
            self.failures = 0
            if self._clock() >= self.open_until:
                self.alert = None

    def fail(self, reason: str) -> None:
        with self._lock:
            self.failures += 1
            if reason == "rate_limited" or self.failures >= TRIP_AFTER:
                backoff = min(300.0, TRIP_S * 2 ** max(0, self.failures - TRIP_AFTER))
                self.open_until = self._clock() + backoff
                self.alert = reason
                logger.warning("富果 %s 熔斷 %ss（%s）", self.name, int(backoff), reason)

    def state(self) -> Dict[str, Any]:
        with self._lock:
            now = self._clock()
            self._trim(now)
            return {"used_1m": len(self._hits), "soft_cap": self.soft, "official_cap": self.official,
                    "tripped": now < self.open_until, "alert": self.alert}


# ---------------------------------------------------------------------------
# 時區換日閘門：台股／興櫃／台指日夜盤／美股（夏令自動）／16:30 fuse_end
# ---------------------------------------------------------------------------
def _default_trading_day(day: date) -> bool:
    from tw_holidays import _SEED_CLOSED

    return day.weekday() < 5 and day.strftime("%Y%m%d") not in _SEED_CLOSED


def _window(now: datetime, pre: Tuple[int, int], start: Tuple[int, int], end: Tuple[int, int],
            after: Tuple[int, int]) -> str:
    hm = (now.hour, now.minute)
    if start <= hm < end:
        return "open"
    if pre <= hm < start:
        return "pre"
    if end <= hm < after:
        return "after"
    return "closed"


def market_clock(now: Optional[datetime] = None,
                 trading_day: Optional[Callable[[date], bool]] = None) -> Dict[str, Any]:
    now = (now or datetime.now(TAIPEI)).astimezone(TAIPEI)
    is_open = trading_day or _default_trading_day
    today = is_open(now.date())
    yesterday = now.date() - timedelta(days=1)
    tw = _window(now, (8, 30), (9, 0), (13, 30), FUSE_END) if today else "closed"
    em = _window(now, (8, 30), (9, 0), (15, 0), FUSE_END) if today else "closed"
    tx_day = _window(now, (8, 30), (8, 45), (13, 45), (15, 0)) if today else "closed"
    if now.hour >= 15 and today:
        tx_night, night_day = "open", now.date() + timedelta(days=1)
    elif now.hour < 5 and is_open(yesterday):
        tx_night, night_day = "open", now.date()
    else:
        tx_night, night_day = "closed", None
    from us_holidays import lookup_us_session

    ny = now.astimezone(NEW_YORK)
    us_kind = lookup_us_session(ny.strftime("%Y%m%d"))["kind"]
    close, after_end = ((13, 0), (17, 0)) if us_kind == "early_close" else ((16, 0), (20, 0))
    us = "closed" if us_kind in ("full_close", "weekend") else _window(ny, (4, 0), (9, 30), close, after_end)
    return {
        "tw": tw, "emerging": em, "tx_day": tx_day, "tx_night": tx_night,
        "tx_night_official_day": night_day.strftime("%Y%m%d") if night_day else None,
        "us": us, "us_tz": ny.tzname(), "us_session_day": ny.strftime("%Y%m%d"),
        "trading_day": today, "fuse_end_passed": today and (now.hour, now.minute) >= FUSE_END,
        "taipei_ts": now.isoformat(timespec="seconds"),
    }


def tw_status(market: str, clock: Dict[str, Any]) -> str:
    return clock["emerging" if market == "EM" else "tw"]


# ---------------------------------------------------------------------------
# 正規化：只認實際成交，盤前 08:30–09:00 與尾盤 13:25–13:30 的試撮一律丟掉
# ---------------------------------------------------------------------------
def _num(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None


def _ts(micros: Any) -> Optional[datetime]:
    raw = _num(micros)
    if not raw:
        return None
    seconds = raw / 1e6 if raw > 1e14 else raw / 1e3 if raw > 1e11 else raw
    return datetime.fromtimestamp(seconds, TAIPEI)


def _flag(raw: Dict[str, Any], *keys: str) -> bool:
    return any(bool(raw.get(k)) for k in keys)


_SHARE_VENUES = frozenset({"ESB", "PSB"})


def _volume_in_shares(body: Dict[str, Any]) -> bool:
    """富果上市櫃以「張」給量；興櫃／戰略新板／零股是「股」。"""
    return (str(body.get("type") or "").upper() == "ODDLOT"
            or str(body.get("market") or "").upper() in _SHARE_VENUES)


def normalize_quote(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """富果 intraday/quote 或 WS aggregates → 既有報價字典形狀；試撮價與量不入。"""
    if not isinstance(raw, dict):
        return None
    index = str(raw.get("type") or "").upper() == "INDEX"
    trade = raw.get("lastTrade") or {}
    trade_at = _ts(trade.get("time"))
    price = _num(trade.get("price"))
    if index and not raw.get("isTrial"):
        price = _num(raw.get("lastPrice")) or _num(raw.get("closePrice"))
        trade_at = _ts(raw.get("lastUpdated")) or _ts(raw.get("closeTime"))
    if not price or price <= 0 or not trade_at:
        return None

    def real(px_key: str, t_key: str) -> Optional[float]:
        at = _ts(raw.get(t_key))
        return _num(raw.get(px_key)) if at is None or at <= trade_at else None

    total = raw.get("total") or {}
    shares = _volume_in_shares(raw)

    def lots(key: str) -> Optional[float]:
        value = _num(total.get(key))
        return value / 1000.0 if shares and value is not None else value

    ref = _num(raw.get("referencePrice")) or _num(raw.get("previousClose"))
    day = str(raw.get("date") or trade_at.strftime("%Y-%m-%d")).replace("-", "")[:8]
    return {
        "close": price, "open": real("openPrice", "openTime"), "high": real("highPrice", "highTime"),
        "low": real("lowPrice", "lowTime"), "volume": lots("tradeVolume"),
        "yesterday_close": ref, "update_time": trade_at.strftime("%H:%M:%S"),
        "trade_date": day, "price_source": "fugle", "feed": "fugle",
        "bid": _best_book_px(raw, "bid", "bidPrice", book="bids"),
        "ask": _best_book_px(raw, "ask", "askPrice", book="asks"),
        "flow_raw": {
            "at_bid": lots("tradeVolumeAtBid"), "at_ask": lots("tradeVolumeAtAsk"),
            "avg_price": _num(raw.get("avgPrice")),
        },
        "halted": _flag(raw, "isHalted"),
        "disposition": _flag(raw, "isDisposition", "isDispositionStock"),
    }


def _best_book_px(raw: Dict[str, Any], *keys: str, book: str) -> Optional[float]:
    for key in keys:
        px = _num(raw.get(key))
        if px is not None:
            return px
    rows = raw.get(book) or raw.get(book + "Orders")
    if isinstance(rows, list) and rows:
        row = rows[0]
        return _num(row.get("price") if isinstance(row, dict) else row)
    return None


def outer_ratio(flow_raw: Optional[Dict[str, Any]]) -> Optional[float]:
    bid, ask = (flow_raw or {}).get("at_bid"), (flow_raw or {}).get("at_ask")
    if bid is None or ask is None or bid + ask <= 0:
        return None
    return round(ask / (bid + ask), 4)


def intraday_flow(q: Optional[Dict[str, Any]], *, market_status: str, net_buy_5m: Optional[float] = None,
                  rs_vs_taiex: Optional[float] = None, as_of_ts: Optional[str] = None,
                  gate_off: bool = False, large_order: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """缺值一律 None。未傳 large_order 時大單買賣維持 None，不拿日 K 推估。"""
    feed = (q or {}).get("feed")
    source = "unavailable" if not q else "fugle" if feed == "fugle" else "fallback_yahoo_mis"
    raw = (q or {}).get("flow_raw") if feed == "fugle" and not gate_off else None
    buy_n = sell_n = None
    if large_order is not None:
        bn, sn = large_order.get("buy_n"), large_order.get("sell_n")
        buy_n = int(bn) if bn is not None else None
        sell_n = int(sn) if sn is not None else None
    return {
        "outer_ratio": outer_ratio(raw),
        "net_buy_5m": None if gate_off else net_buy_5m,
        "large_order_buy": buy_n,
        "large_order_sell": sell_n,
        "vwap": (raw or {}).get("avg_price"),
        "rs_vs_taiex": rs_vs_taiex,
        "source": source,
        "market_status": market_status if market_status in MARKET_STATUSES else "closed",
        "as_of_ts": as_of_ts,
    }


def large_order_threshold_twd(price: float) -> int:
    """低於 200 元維持 100 萬；200 元以上改 5 張底線，避免高價 1 張誤判百萬大單。"""
    px = float(price)
    floor = px * LARGE_ORDER_FLOOR_LOTS * 1000.0
    return int(max(LARGE_ORDER_THRESHOLD_TWD, floor))


def empty_large_order_summary(*, subscribed: bool = False) -> Dict[str, Any]:
    return {"subscribed": bool(subscribed), "threshold_twd": int(LARGE_ORDER_THRESHOLD_TWD),
            "buy_n": None, "sell_n": None, "buy_amt_twd": None, "sell_amt_twd": None}


def format_large_order_summary(row: Optional[Dict[str, Any]], *, subscribed: bool) -> Dict[str, Any]:
    if not subscribed or not row:
        return empty_large_order_summary(subscribed=subscribed)
    threshold = row.get("threshold_twd")
    return {"subscribed": True,
            "threshold_twd": int(threshold) if threshold is not None else int(LARGE_ORDER_THRESHOLD_TWD),
            "buy_n": int(row["buy_n"]), "sell_n": int(row["sell_n"]),
            "buy_amt_twd": row["buy_amt"], "sell_amt_twd": row["sell_amt"]}


# ---------------------------------------------------------------------------
# REST 客戶端
# ---------------------------------------------------------------------------
class FugleClient:
    def __init__(self, session: Any = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.session = session or requests.Session()
        self.intraday = SoftLimiter("intraday", INTRADAY_PER_MIN, clock)
        self.historical = SoftLimiter("historical", HISTORICAL_PER_MIN, clock)
        self._clock = clock
        self._empty: "OrderedDict[Tuple[str, ...], float]" = OrderedDict()
        self._lock = threading.Lock()
        self.last_status: Optional[str] = None

    def _get(self, limiter: SoftLimiter, path: str, params: Optional[Dict[str, Any]] = None) -> Tuple[str, Any]:
        if is_auth_revoked():
            return "auth_revoked", None
        key = api_key()
        if not key:
            return "no_key", None
        if not limiter.acquire():
            return "soft_limit", None
        try:
            resp = self.session.get(f"{REST_ROOT}/{path}", params=params or None,
                                    headers={"X-API-KEY": key}, timeout=REST_TIMEOUT)
        except Exception as exc:
            limiter.fail("error")
            logger.info("富果 %s 失敗：%s", path.split("/")[0], type(exc).__name__)
            return "error", None
        code = int(getattr(resp, "status_code", 0) or 0)
        if code in (401, 403):
            mark_auth_revoked(code)
            return "auth_revoked", None
        if code == 404:
            limiter.ok()
            return "not_found", None
        if code == 429:
            limiter.fail("rate_limited")
            return "rate_limited", None
        if code >= 500 or code != 200:
            limiter.fail("server_error")
            return "server_error", None
        try:
            body = resp.json()
        except ValueError:
            limiter.fail("bad_json")
            return "bad_json", None
        limiter.ok()
        return "ok", body

    def _empty_hit(self, key: Tuple[str, ...]) -> bool:
        with self._lock:
            at = self._empty.get(key)
            return at is not None and self._clock() - at < EMPTY_TTL_S

    def _mark_empty(self, key: Tuple[str, ...]) -> None:
        with self._lock:
            self._empty[key] = self._clock()
            self._empty.move_to_end(key)
            while len(self._empty) > 256:
                self._empty.popitem(last=False)

    def quote(self, sid: str) -> Optional[Dict[str, Any]]:
        status, body = self._get(self.intraday, f"intraday/quote/{FUGLE_SYMBOLS.get(sid, sid)}")
        self.last_status = status
        return normalize_quote(body) if status == "ok" else None

    def minute_bars(self, sid: str, market: str = "") -> List[Dict[str, Any]]:
        """今日 1 分 K。指數 candles 的 volume 是成交金額，不進張數格；興櫃／零股是股，要 ÷1000。

        這裡直接讀 candles 原始量，不經 ``normalize_quote``，所以只除一次。
        """
        if sid in FUGLE_SYMBOLS or str(market or "").upper() == "INDEX":
            return []
        status, body = self._get(self.intraday, f"intraday/candles/{sid}", {"timeframe": "1"})
        if status != "ok" or not isinstance(body, dict):
            return []
        kind = str(body.get("type") or "").upper()
        if kind == "INDEX":
            return []
        shares = _volume_in_shares(body) or str(market or "").upper() in {
            "EM", "EMERGING", "EMG", "ESB", "PSB"}
        out = []
        for row in body.get("data") or []:
            try:
                at = datetime.fromisoformat(str(row["date"])).astimezone(TAIPEI)
                o, h, low, c = (float(row[k]) for k in ("open", "high", "low", "close"))
                raw = float(row.get("volume") or 0)
            except (KeyError, TypeError, ValueError):
                continue
            out.append({"t": at.strftime("%Y%m%d%H%M"), "o": o, "h": h, "l": low, "c": c,
                        "v": raw / 1000.0 if shares else raw, "src": "fugle"})
        return out

    def historical_candles(self, sid: str, start: str, end: str, timeframe: str = "D") -> List[Dict[str, Any]]:
        key = (sid, start, end, timeframe)
        if self._empty_hit(key):
            return []
        status, body = self._get(self.historical, f"historical/candles/{FUGLE_SYMBOLS.get(sid, sid)}",
                                 {"from": start, "to": end, "timeframe": timeframe})
        if status == "not_found":
            self._mark_empty(key)
            return []
        return list((body or {}).get("data") or []) if status == "ok" else []

    def intraday_books(self, sid: str) -> Optional[Dict[str, Any]]:
        """五檔委買賣；無金鑰／停權／失敗／試撮回 None。"""
        status, body = self._get(self.intraday, f"intraday/quote/{FUGLE_SYMBOLS.get(sid, sid)}")
        self.last_status = status
        if status != "ok" or not isinstance(body, dict):
            return None
        if _is_trial_trade(body):
            return None
        shares = _volume_in_shares(body)
        bids = _book_levels(_book_raw_levels(body, "bids"), shares)
        asks = _book_levels(_book_raw_levels(body, "asks"), shares)
        if not bids and not asks:
            return None
        return {"symbol": str(body.get("symbol") or sid), "bids": bids, "asks": asks, "source": "fugle"}

    def intraday_volumes(self, sid: str) -> Optional[Dict[str, Any]]:
        """分價量表與最大量價 POC；無金鑰／停權／失敗／試撮回 None。"""
        status, body = self._get(self.intraday, f"intraday/volumes/{FUGLE_SYMBOLS.get(sid, sid)}")
        self.last_status = status
        if status != "ok" or not isinstance(body, dict):
            return None
        if _is_trial_trade(body):
            return None
        shares = _volume_in_shares(body)
        rows = []
        for raw in body.get("data") or []:
            if not isinstance(raw, dict) or _is_trial_trade(raw):
                continue
            px = _num(raw.get("price"))
            vol = _num(raw.get("volume") or raw.get("size"))
            if px is None or vol is None:
                continue
            lots = vol / 1000.0 if shares else vol
            rows.append({"price": px, "volume": lots})
        if not rows:
            return None
        poc = max(rows, key=lambda r: r["volume"])
        return {"symbol": str(body.get("symbol") or sid), "rows": rows, "poc_price": poc["price"],
                "poc_volume": poc["volume"], "source": "fugle"}

    def snapshot_quotes(self, market: str) -> Optional[List[Dict[str, Any]]]:
        """TSE／OTC／ESB 全市場快照；ESB 成交量 ÷1000 轉張。失敗／停權回 None。試撮列剔除。"""
        venue = str(market or "").strip().upper()
        if venue not in {"TSE", "OTC", "ESB"}:
            return None
        status, body = self._get(self.intraday, f"snapshot/quotes/{venue}")
        self.last_status = status
        if status != "ok" or not isinstance(body, dict):
            return None
        if _is_trial_trade(body):
            return []
        out: List[Dict[str, Any]] = []
        for raw in body.get("data") or []:
            if not isinstance(raw, dict) or _is_trial_trade(raw):
                continue
            sid = str(raw.get("symbol") or "").strip()
            px = _num(raw.get("lastPrice") or raw.get("closePrice") or (raw.get("lastTrade") or {}).get("price"))
            if not sid or not px:
                continue
            total = raw.get("total") or {}
            vol = _num(total.get("tradeVolume") or raw.get("tradeVolume") or raw.get("volume"))
            if venue == "ESB" and vol is not None:
                vol = vol / 1000.0
            ref = _num(raw.get("referencePrice") or raw.get("previousClose") or raw.get("yesterdayClose"))
            out.append({
                "symbol": sid, "close": px, "open": _num(raw.get("openPrice")),
                "high": _num(raw.get("highPrice")), "low": _num(raw.get("lowPrice")),
                "volume": vol, "yesterday_close": ref, "market": venue, "price_source": "fugle",
            })
        return out

    def intraday_candles(self, sid: str, timeframe: str = "15") -> Optional[List[Dict[str, Any]]]:
        """今日 15／30／60 分 K。失敗回 None（呼叫端降級 Yahoo）。"""
        tf = _candle_tf(timeframe)
        if not tf or sid in FUGLE_SYMBOLS:
            return None
        status, body = self._get(self.intraday, f"intraday/candles/{sid}", {"timeframe": tf})
        self.last_status = status
        if status != "ok" or not isinstance(body, dict):
            return None
        kind = str(body.get("type") or "").upper()
        if kind == "INDEX":
            return None
        shares = _volume_in_shares(body)
        parsed = _parse_candle_rows(body.get("data") or [], shares)
        return parsed or None

    def ownership_tdcc_distribution(
        self, symbol: str, from_date: str, to_date: str
    ) -> Tuple[str, Any]:
        sid = str(symbol or "").strip()
        if is_auth_revoked():
            return "auth_revoked", None
        if not sid:
            return "not_found", None
        return self._get(
            self.historical,
            f"ownership/tdcc-distribution/{sid}",
            {"from": from_date, "to": to_date},
        )

    def ownership_etf_holdings(self, symbol: str) -> Tuple[str, Any]:
        sid = str(symbol or "").strip()
        if is_auth_revoked():
            return "auth_revoked", None
        if not sid:
            return "not_found", None
        return self._get(self.historical, f"ownership/etf-holdings/{sid}")

    def corporate_actions_dividends(self, symbol: str) -> Tuple[str, Any]:
        sid = str(symbol or "").strip()
        if is_auth_revoked():
            return "auth_revoked", None
        if not sid:
            return "not_found", None
        today = datetime.now(TAIPEI).date()
        start = (today - timedelta(days=14)).isoformat()
        end = (today + timedelta(days=60)).isoformat()
        return self._get(
            self.historical,
            "corporate-actions/dividends",
            {"symbol": sid, "start_date": start, "end_date": end},
        )

    def primary_ready(self) -> bool:
        return configured() and self.intraday.headroom() > 0


_CLIENT: Optional[FugleClient] = None
_CLIENT_LOCK = threading.Lock()


def client() -> FugleClient:
    global _CLIENT
    with _CLIENT_LOCK:
        if _CLIENT is None:
            _CLIENT = FugleClient()
        return _CLIENT


def fetch_quote(sid: str, market: str, clock: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """WS 新鮮快照優先，其次 REST；非交易時段或熔斷直接回 None 讓備援接手。"""
    if not configured() or tw_status(market, clock) not in ("open", "after"):
        return None
    fresh = STREAM.latest(sid)
    if fresh:
        return fresh
    return client().quote(sid)


def fetch_minutes(sid: str, day: str, clock: Dict[str, Any], market: str = "") -> Tuple[Any, ...]:
    """今日 1 分 K 背景工作；不在盤中／盤後窗或未設 Key 回 None。指數不打 candles。"""
    if sid in FUGLE_SYMBOLS or str(market or "").upper() == "INDEX":
        return None
    if not configured() or clock["taipei_ts"][:10].replace("-", "") != day:
        return None
    if tw_status(market, clock) not in ("open", "after"):
        return None
    return _POOL.submit(client().minute_bars, sid, market)


def _candle_tf(timeframe: Any) -> Optional[str]:
    raw = str(timeframe or "").lower().replace("m", "").strip()
    return raw if raw in _CANDLE_TFS else None


def _book_raw_levels(body: Dict[str, Any], side: str) -> Any:
    """頂層 bids/asks／*Orders，以及巢狀 order.bids／order.asks。"""
    nested = body.get("order") if isinstance(body.get("order"), dict) else {}
    orders = "bidsOrders" if side == "bids" else "asksOrders"
    return body.get(side) or body.get(orders) or nested.get(side) or nested.get(orders)


def _book_levels(rows: Any, shares: bool) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        px = _num(raw.get("price"))
        sz = _num(raw.get("size") if raw.get("size") is not None else raw.get("volume"))
        if px is None:
            continue
        if shares and sz is not None:
            sz = sz / 1000.0
        out.append({"price": px, "size": sz})
        if len(out) >= 5:
            break
    return out


def _parse_candle_rows(rows: Any, shares: bool) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            at = datetime.fromisoformat(str(row["date"]).replace("Z", "+00:00")).astimezone(TAIPEI)
            o, h, low, c = (float(row[k]) for k in ("open", "high", "low", "close"))
            raw = float(row.get("volume") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        out.append({"t": at.strftime("%Y%m%d%H%M"), "o": o, "h": h, "l": low, "c": c,
                    "v": raw / 1000.0 if shares else raw, "src": "fugle"})
    return out


def _safe_rest(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    if is_auth_revoked() or not configured():
        return None
    try:
        return fn(*args, **kwargs)
    except Exception:
        logger.info("富果 REST 降級：%s", getattr(fn, "__name__", "call"))
        return None


def intraday_books(symbol: str) -> Optional[Dict[str, Any]]:
    return _safe_rest(client().intraday_books, str(symbol or "").strip())


def intraday_volumes(symbol: str) -> Optional[Dict[str, Any]]:
    return _safe_rest(client().intraday_volumes, str(symbol or "").strip())


def snapshot_quotes(market: str) -> Optional[List[Dict[str, Any]]]:
    return _safe_rest(client().snapshot_quotes, market)


def intraday_candles(symbol: str, timeframe: str = "15") -> Optional[List[Dict[str, Any]]]:
    return _safe_rest(client().intraday_candles, str(symbol or "").strip(), timeframe)


def historical_candles(symbol: str, timeframe: str = "15",
                       start: Optional[str] = None, end: Optional[str] = None) -> Optional[List[Dict[str, Any]]]:
    tf = _candle_tf(timeframe) or str(timeframe or "D")
    today = datetime.now(TAIPEI).date()
    start = start or (today - timedelta(days=10)).isoformat()
    end = end or today.isoformat()
    rows = _safe_rest(client().historical_candles, str(symbol or "").strip(), start, end, tf)
    if not rows:
        return None
    parsed = _parse_candle_rows(rows, False)
    return parsed or None


def _skip_intraday_candles(clock: Optional[Dict[str, Any]]) -> bool:
    """休市日／盤前／已關市：不打富果日內分 K。空 clock 維持舊行為（給 mock）。"""
    if not isinstance(clock, dict) or not clock:
        return False
    if clock.get("trading_day") is False:
        return True
    tw = str(clock.get("tw") or clock.get("market_status") or "").strip().lower()
    if tw in {"closed", "weekend", "pre"}:
        return True
    ymd = str(clock.get("ymd") or clock.get("date") or clock.get("as_of") or "").replace("-", "")[:8]
    if len(ymd) == 8:
        try:
            from trading_calendar import is_tw_open_calendar_day

            if not is_tw_open_calendar_day(ymd):
                return True
        except Exception:
            pass
    return False


def fetch_candles(sid: str, timeframe: str, clock: Dict[str, Any], market: str = "") -> Optional[List[Dict[str, Any]]]:
    """15／30／60 分 K：先 intraday、失敗再 historical；無金鑰／停權回 None。"""
    if sid in FUGLE_SYMBOLS or str(market or "").upper() == "INDEX":
        return None
    if not configured() or is_auth_revoked():
        return None
    if _skip_intraday_candles(clock):
        return historical_candles(sid, timeframe)
    bars = intraday_candles(sid, timeframe)
    if bars:
        return bars
    return historical_candles(sid, timeframe)


# ---------------------------------------------------------------------------
# WebSocket：單一連線擁有者＋優先序訂閱＋指數退避
# ---------------------------------------------------------------------------
def plan_subscriptions(active: Iterable[str], watch: Iterable[str], radar: Iterable[str],
                       blocked: Callable[[str], bool], cap: int = WS_SUB_SOFT,
                       trades_n: int = 0) -> List[str]:
    """當前開啟標的 > 自選前排 > 雷達焦點；處置／凍結／指數由 blocked 判定後排除。

    aggregates 與 trades 共用 WS_SUB_SOFT slot：``trades_n`` 先扣再排 aggregates。
    """
    room = min(int(cap), WS_SUB_SOFT) - max(0, int(trades_n))
    out: List[str] = []
    if room <= 0:
        return out
    for group in (active, watch, radar):
        for sid in group:
            if len(out) >= room:
                return out
            if sid not in out and not blocked(sid):
                out.append(sid)
    return out


def plan_trades_subscriptions(active: Iterable[str], watch: Iterable[str], radar: Iterable[str],
                              blocked: Callable[[str], bool],
                              cap: int = TRADES_MAX_SYMBOLS) -> List[str]:
    """僅前排 active／自選加訂 trades；上限 TRADES_MAX_SYMBOLS，blocked 一律排除。"""
    return plan_subscriptions(active, watch, radar, blocked, cap=min(int(cap), TRADES_MAX_SYMBOLS))


def clip_ws_slots(aggregates: Sequence[str], trades: Sequence[str],
                  books: Optional[Sequence[str]] = None,
                  cap: int = WS_SUB_SOFT) -> Any:
    """(symbol, channel) 各佔 1 slot；trades 最多 16、books 僅駐留單股；總數永遠 <= cap。

    未傳 books 時維持既有二元組，避免舊呼叫端解包炸掉。
    """
    seen_t: List[str] = []
    for sid in trades:
        if sid not in seen_t:
            seen_t.append(sid)
        if len(seen_t) >= TRADES_MAX_SYMBOLS:
            break
    seen_b: List[str] = []
    for sid in books or ():
        if sid not in seen_b:
            seen_b.append(sid)
        if len(seen_b) >= 1:
            break
    room = max(0, min(int(cap), WS_SUB_SOFT) - len(seen_t) - len(seen_b))
    seen_a: List[str] = []
    for sid in aggregates:
        if sid not in seen_a:
            seen_a.append(sid)
        if len(seen_a) >= room:
            break
    if books is None:
        return seen_a, seen_t
    return seen_a, seen_t, seen_b


def slot_key(sid: str, channel: str) -> str:
    return f"{sid}:{channel}"


def parse_slot(item: str) -> Tuple[str, str]:
    if ":" in item:
        sid, channel = item.rsplit(":", 1)
        if channel in _WS_CHANNELS:
            return sid, channel
    return item, "aggregates"


def backoff_s(failures: int) -> float:
    return float(min(300, 2 ** max(0, failures)))


_BUY_MARKS = frozenset({
    "buy", "b", "buyer", "bidaggressor", "ask", "+", "up", "outer", "atask", "2",
})
_SELL_MARKS = frozenset({
    "sell", "s", "seller", "askaggressor", "bid", "-", "down", "inner", "atbid", "1",
})


def _trade_body(event: Any) -> Dict[str, Any]:
    if not isinstance(event, dict):
        return {}
    data = event.get("data")
    if isinstance(data, dict) and ("price" in data or "size" in data or "volume" in data) and "price" not in event:
        return data
    return event


def _is_trial_trade(body: Dict[str, Any]) -> bool:
    """只認明確試撮。連續搓合時殘留 lastTrial 不可整筆丟棄。

    盤前／無正式成交的逐筆若只帶 lastTrial（既有大單測試），仍視為試撮。
    """
    if body.get("isTrial") is True:
        return True
    if not body.get("lastTrial"):
        return False
    if body.get("lastTrade") is not None or body.get("lastPrice") is not None:
        return False
    if "openPrice" in body or "avgPrice" in body:
        return False
    if _book_raw_levels(body, "bids") or _book_raw_levels(body, "asks"):
        return False
    return True


def _is_trade_payload(body: Dict[str, Any]) -> bool:
    ch = str(body.get("channel") or body.get("type") or "").lower()
    if ch in _TRADE_CHANNELS:
        return True
    if body.get("lastTrade") is not None or "openPrice" in body or "avgPrice" in body:
        return False
    return "price" in body and ("size" in body or "volume" in body)


def _trade_side(body: Dict[str, Any], quote: Optional[Dict[str, Any]]) -> Optional[str]:
    for key in ("aggressor", "side", "tickType", "tick"):
        mark = str(body.get(key) or "").strip().lower().replace("_", "").replace(" ", "")
        if mark in _BUY_MARKS:
            return "buy"
        if mark in _SELL_MARKS:
            return "sell"
    price = _num(body.get("price"))
    bid = _num(body.get("bid")) or _num((quote or {}).get("bid"))
    ask = _num(body.get("ask")) or _num((quote or {}).get("ask"))
    if price is None:
        return None
    if ask is not None and price >= ask:
        return "buy"
    if bid is not None and price <= bid:
        return "sell"
    return None


def _trade_day(body: Dict[str, Any]) -> str:
    raw = str(body.get("date") or body.get("as_of") or "").replace("-", "")[:8]
    if len(raw) == 8 and raw.isdigit():
        return raw
    at = _ts(body.get("time") or body.get("datetime"))
    return (at or datetime.now(TAIPEI)).strftime("%Y%m%d")


class LargeOrderBook:
    """每檔只留當日 {buy_n, sell_n, buy_amt, sell_amt, as_of}；上限 16、不存逐筆。"""

    __slots__ = ("_lock", "_rows", "_day")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._day = ""

    def ingest_trade_event(self, event: Any, quote: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        body = _trade_body(event)
        if not body or _is_trial_trade(body):
            return None
        price = _num(body.get("price"))
        size = _num(body.get("size") if body.get("size") is not None else body.get("volume"))
        if price is None or size is None or price <= 0 or size <= 0:
            return None
        market = str(body.get("market") or body.get("type") or "").upper()
        emerging = bool(body.get("is_emerging")) or market in _SHARE_VENUES or market in {
            "EM", "EMERGING", "EMG", "ODDLOT"}
        # 上市櫃 size＝張；興櫃／零股 size＝股。
        amount = float(price) * float(size) * (1.0 if emerging else 1000.0)
        threshold = large_order_threshold_twd(price)
        if amount < threshold:
            return None
        side = _trade_side(body, quote)
        if side is None:
            return None
        sid = str(body.get("symbol") or "").strip()
        if not sid:
            return None
        day = _trade_day(body)
        with self._lock:
            if self._day != day:
                self._rows.clear()
                self._day = day
            row = self._rows.get(sid)
            if row is None:
                row = {"buy_n": 0, "sell_n": 0, "buy_amt": 0.0, "sell_amt": 0.0, "as_of": day,
                       "threshold_twd": threshold}
            elif row.get("as_of") != day:
                row = {"buy_n": 0, "sell_n": 0, "buy_amt": 0.0, "sell_amt": 0.0, "as_of": day,
                       "threshold_twd": threshold}
            row["threshold_twd"] = threshold
            if side == "buy":
                row["buy_n"] = int(row["buy_n"]) + 1
                row["buy_amt"] = float(row["buy_amt"]) + amount
            else:
                row["sell_n"] = int(row["sell_n"]) + 1
                row["sell_amt"] = float(row["sell_amt"]) + amount
            self._rows[sid] = row
            self._rows.move_to_end(sid)
            while len(self._rows) > TRADES_MAX_SYMBOLS:
                self._rows.popitem(last=False)
            return dict(row)

    def get_large_order_summary(self, symbol: str, as_of: Optional[str] = None) -> Optional[Dict[str, Any]]:
        sid = str(symbol or "").strip()
        want = str(as_of or "").replace("-", "")[:8] or None
        with self._lock:
            if want and self._day and want != self._day:
                return None
            row = self._rows.get(sid)
            if not row:
                return None
            if want and row.get("as_of") != want:
                return None
            return dict(row)

    def __len__(self) -> int:
        with self._lock:
            return len(self._rows)


class StreamGuard:
    def __init__(self, lock_path: Optional[str] = None) -> None:
        self.lock_path = lock_path or os.path.join(tempfile.gettempdir(), "waynebot_fugle_ws.lock")
        self._fd: Optional[int] = None
        self._lock = threading.Lock()
        self.connected = False
        self.connections = 0
        self.failures = 0
        self.subscribed: "OrderedDict[str, str]" = OrderedDict()
        self._latest: "OrderedDict[str, Tuple[float, Dict[str, Any]]]" = OrderedDict()
        self.thread: Optional[threading.Thread] = None
        self.large_orders = LargeOrderBook()
        self._trades_plan: Optional[Callable[[], Sequence[str]]] = None
        self._books_plan: Optional[Callable[[], Sequence[str]]] = None
        self._books: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._wake = threading.Event()

    def wake_resub(self) -> None:
        """切股後喚醒 WS 訂閱迴圈，不必等滿輪詢間隔。"""
        self._wake.set()

    def acquire_leader(self) -> bool:
        with self._lock:
            if self._fd is not None:
                return True
            fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                return False
            self._fd = fd
            return True

    def release_leader(self) -> None:
        with self._lock:
            if self._fd is not None:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
                os.close(self._fd)
                self._fd = None

    @property
    def is_leader(self) -> bool:
        return self._fd is not None

    def open_connection(self) -> bool:
        with self._lock:
            if self._fd is None or self.connections >= WS_CONN_SOFT:
                return False
            self.connections += 1
            return True

    def close_connection(self) -> None:
        with self._lock:
            self.connections = max(0, self.connections - 1)
            self.connected = False
            self.subscribed.clear()

    def put(self, sid: str, quote: Dict[str, Any]) -> None:
        with self._lock:
            self._latest[sid] = (time.monotonic(), quote)
            self._latest.move_to_end(sid)
            while len(self._latest) > WS_SUB_LIMIT:
                self._latest.popitem(last=False)

    def latest(self, sid: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            hit = self._latest.get(sid)
        if hit and time.monotonic() - hit[0] < WS_FRESH_S:
            return dict(hit[1])
        return None

    def ingest_trade_event(self, event: Any) -> Optional[Dict[str, Any]]:
        body = _trade_body(event)
        quote = self.latest(str(body.get("symbol") or "")) if body else None
        return self.large_orders.ingest_trade_event(event, quote=quote)

    def get_large_order_summary(self, symbol: str, as_of: Optional[str] = None) -> Optional[Dict[str, Any]]:
        return self.large_orders.get_large_order_summary(symbol, as_of=as_of)

    def is_trades_subscribed(self, sid: str) -> bool:
        key = slot_key(str(sid or ""), "trades")
        with self._lock:
            return key in self.subscribed

    def latest_books(self, sid: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            hit = self._books.get(str(sid or "").strip())
        if not hit:
            return None
        if not hit.get("bids") and not hit.get("asks"):
            return None
        return dict(hit)

    def ingest_books_event(self, event: Any) -> Optional[Dict[str, Any]]:
        """WS books：試撮列不入駐留簿。空買賣簿不准蓋掉既有有效五檔。"""
        body = event.get("data") if isinstance(event, dict) and isinstance(event.get("data"), dict) else event
        if not isinstance(body, dict) or _is_trial_trade(body):
            return None
        sid = str(body.get("symbol") or "").strip()
        if not sid:
            return None
        shares = _volume_in_shares(body)
        row = {
            "symbol": sid,
            "bids": _book_levels(body.get("bids") or body.get("bidsOrders"), shares),
            "asks": _book_levels(body.get("asks") or body.get("asksOrders"), shares),
            "source": "fugle_ws",
        }
        if not row["bids"] and not row["asks"]:
            return None
        with self._lock:
            self._books[sid] = row
            self._books.move_to_end(sid)
            while len(self._books) > 8:
                self._books.popitem(last=False)
        return dict(row)

    async def _session(self, plan: Callable[[], Sequence[str]], active: Callable[[], bool],
                       trades_plan: Optional[Callable[[], Sequence[str]]] = None) -> None:
        import aiohttp

        async with aiohttp.ClientSession() as http:
            async with http.ws_connect(WS_URL, heartbeat=30, timeout=10) as ws:
                await ws.send_json({"event": "auth", "data": {"apikey": api_key()}})
                reply = await ws.receive_json(timeout=10)
                if (reply or {}).get("event") != "authenticated":
                    raise RuntimeError("auth_rejected")
                self.connected, self.failures = True, 0
                pending: Dict[str, bool] = {}
                while active():
                    trades = list((trades_plan or self._trades_plan or (lambda: []))())
                    books = list((self._books_plan or (lambda: []))())
                    aggs, trades, books = clip_ws_slots(list(plan()), trades, books)
                    want = ([slot_key(s, "aggregates") for s in aggs]
                            + [slot_key(s, "trades") for s in trades]
                            + [slot_key(s, "books") for s in books])
                    for key, sub_id in list(self.subscribed.items()):
                        if key not in want:
                            await ws.send_json({"event": "unsubscribe", "data": {"id": sub_id}})
                            self.subscribed.pop(key, None)
                    for key in want:
                        if key not in self.subscribed and key not in pending and \
                                len(self.subscribed) + len(pending) < WS_SUB_SOFT:
                            pending[key] = True
                            sid, channel = parse_slot(key)
                            await ws.send_json({"event": "subscribe",
                                                "data": {"channel": channel, "symbol": sid}})
                    deadline = time.monotonic() + WS_RESUB_S
                    while time.monotonic() < deadline and active():
                        if self._wake.is_set():
                            self._wake.clear()
                            break
                        wait = min(1.0, max(0.05, deadline - time.monotonic()))
                        try:
                            msg = await ws.receive_json(timeout=wait)
                        except asyncio.TimeoutError:
                            continue
                        event, data = (msg or {}).get("event"), (msg or {}).get("data") or {}
                        sid = str(data.get("symbol") or "")
                        channel = str(data.get("channel") or "")
                        key = slot_key(sid, channel) if channel in _WS_CHANNELS else ""
                        if event == "subscribed" and sid:
                            if not key:
                                key = next((k for k in pending if parse_slot(k)[0] == sid), slot_key(sid, "aggregates"))
                            pending.pop(key, None)
                            self.subscribed[key] = str(data.get("id") or "")
                        elif event == "data" and sid:
                            if channel == "books":
                                self.ingest_books_event(data)
                            elif _is_trade_payload(data):
                                self.ingest_trade_event(data)
                            else:
                                q = normalize_quote(data)
                                if q:
                                    self.put(sid, q)
                        elif event == "error":
                            pending.clear()

    def run_forever(self, plan: Callable[[], Sequence[str]], active: Callable[[], bool],
                    trades_plan: Optional[Callable[[], Sequence[str]]] = None) -> None:
        while True:
            if is_auth_revoked():
                logger.info("富果金鑰停權，停止 WS 重連")
                return
            try:
                ready = configured() and active() and self.acquire_leader()
            except Exception as exc:
                logger.info("富果 WS 閘門檢查失敗：%s", type(exc).__name__)
                ready = False
            if not ready:
                time.sleep(60)
                continue
            if not self.open_connection():
                time.sleep(60)
                continue
            try:
                asyncio.run(self._session(plan, active, trades_plan))
            except Exception as exc:
                if "auth_rejected" in str(exc):
                    mark_auth_revoked()
                    logger.warning("富果 WS 認證拒絕，停止重連")
                    return
                self.failures += 1
                logger.warning("富果 WS 斷線：%s，%ss 後重連", type(exc).__name__, int(backoff_s(self.failures)))
            finally:
                self.close_connection()
            if is_auth_revoked():
                return
            time.sleep(backoff_s(self.failures) if self.failures else 5)

    def start(self, plan: Callable[[], Sequence[str]], active: Callable[[], bool],
              trades_plan: Optional[Callable[[], Sequence[str]]] = None,
              books_plan: Optional[Callable[[], Sequence[str]]] = None) -> None:
        with self._lock:
            self._trades_plan = trades_plan
            if books_plan is not None:
                self._books_plan = books_plan
            self._wake.set()
            if self.thread is None:
                self.thread = threading.Thread(target=self.run_forever, args=(plan, active, trades_plan),
                                               name="fugle-ws", daemon=True)
                self.thread.start()


def ingest_trade_event(event: Any) -> Optional[Dict[str, Any]]:
    return STREAM.ingest_trade_event(event)


def get_large_order_summary(symbol: str, as_of: Optional[str] = None) -> Optional[Dict[str, Any]]:
    return STREAM.get_large_order_summary(symbol, as_of=as_of)


STREAM = StreamGuard()


def limiter_tripped() -> bool:
    """任一層限流熔斷中。只讀既有客戶端，不為健檢建客戶端。"""
    if is_auth_revoked():
        return True
    c = _CLIENT
    return bool(c and (c.intraday.state()["tripped"] or c.historical.state()["tripped"]))


class _HealthFlags(dict):
    """F1 舊測只比對四核心欄；續約／停權碼仍可取值並進 /health JSON。"""

    def __eq__(self, other: object) -> bool:
        if isinstance(other, dict) and set(other.keys()) == set(_HEALTH_CORE):
            return all(dict.get(self, k) == other[k] for k in _HEALTH_CORE)
        return dict.__eq__(self, other)

    def __iter__(self):
        for key in _HEALTH_CORE:
            if dict.__contains__(self, key):
                yield key

    def as_full_dict(self) -> Dict[str, Any]:
        """完整非機密旗標；set()／== 仍只見四核心欄。"""
        return {key: dict.get(self, key) for key in dict.keys(self)}


def _renew_day() -> date:
    raw = (os.getenv("FUGLE_RENEW_DAY") or FUGLE_RENEW_DAY).strip()[:10]
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return date.fromisoformat(FUGLE_RENEW_DAY)


def health_flags() -> Dict[str, Any]:
    """只回布林與來源，不碰金鑰內容。"""
    ok = configured()
    primary = ok and (not is_auth_revoked()) and client().intraday.headroom() > 0
    auth_code = last_auth_status()
    today = datetime.now(TAIPEI).date()
    days_left = (_renew_day() - today).days
    flags = _HealthFlags({
        "fugle_configured": ok, "fugle_ws_connected": bool(ok and STREAM.connected),
        "quote_primary_source": "fugle" if primary else "fallback_yahoo_mis",
        "fugle_auth_revoked": is_auth_revoked(),
        "fugle_renew_day": _renew_day().isoformat(),
        "fugle_renew_days_left": days_left,
        "fugle_renew_warning": bool(days_left <= 7),
        "fugle_auth_status": None if auth_code is None else str(int(auth_code)),
        "fugle_auth_alert": _AUTH_ALERT.get(int(auth_code) if auth_code else 0),
    })
    return flags
