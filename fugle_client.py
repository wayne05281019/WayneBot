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
# (connect, read): the fallback must still fit inside the QuoteBus 3.2s window.
REST_TIMEOUT = (0.8, 1.2)
MAX_WAIT_S = 2.0
TRIP_AFTER = 3
TRIP_S = 60.0
EMPTY_TTL_S = 600.0
WS_FRESH_S = 5.0
FUSE_END = (16, 30)
FUGLE_SYMBOLS = {"TWII": "IX0001", "OTC": "IX0043", "TWOII": "IX0043"}
MARKET_STATUSES = ("open", "pre", "after", "closed")
_POOL = ThreadPoolExecutor(4, thread_name_prefix="fugle-rest")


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
        "flow_raw": {
            "at_bid": lots("tradeVolumeAtBid"), "at_ask": lots("tradeVolumeAtAsk"),
            "avg_price": _num(raw.get("avgPrice")),
        },
        "halted": _flag(raw, "isHalted"),
        "disposition": _flag(raw, "isDisposition", "isDispositionStock"),
    }


def outer_ratio(flow_raw: Optional[Dict[str, Any]]) -> Optional[float]:
    bid, ask = (flow_raw or {}).get("at_bid"), (flow_raw or {}).get("at_ask")
    if bid is None or ask is None or bid + ask <= 0:
        return None
    return round(ask / (bid + ask), 4)


def intraday_flow(q: Optional[Dict[str, Any]], *, market_status: str, net_buy_5m: Optional[float] = None,
                  rs_vs_taiex: Optional[float] = None, as_of_ts: Optional[str] = None,
                  gate_off: bool = False) -> Dict[str, Any]:
    """缺值一律 None。大單買賣需逐筆成交，F1 不推估。"""
    feed = (q or {}).get("feed")
    source = "unavailable" if not q else "fugle" if feed == "fugle" else "fallback_yahoo_mis"
    raw = (q or {}).get("flow_raw") if feed == "fugle" and not gate_off else None
    return {
        "outer_ratio": outer_ratio(raw),
        "net_buy_5m": None if gate_off else net_buy_5m,
        "large_order_buy": None,
        "large_order_sell": None,
        "vwap": (raw or {}).get("avg_price"),
        "rs_vs_taiex": rs_vs_taiex,
        "source": source,
        "market_status": market_status if market_status in MARKET_STATUSES else "closed",
        "as_of_ts": as_of_ts,
    }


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


# ---------------------------------------------------------------------------
# WebSocket：單一連線擁有者＋優先序訂閱＋指數退避
# ---------------------------------------------------------------------------
def plan_subscriptions(active: Iterable[str], watch: Iterable[str], radar: Iterable[str],
                       blocked: Callable[[str], bool], cap: int = WS_SUB_SOFT) -> List[str]:
    """當前開啟標的 > 自選前排 > 雷達焦點；處置／凍結／指數由 blocked 判定後排除。"""
    out: List[str] = []
    for group in (active, watch, radar):
        for sid in group:
            if len(out) >= min(cap, WS_SUB_SOFT):
                return out
            if sid not in out and not blocked(sid):
                out.append(sid)
    return out


def backoff_s(failures: int) -> float:
    return float(min(300, 2 ** max(0, failures)))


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

    async def _session(self, plan: Callable[[], Sequence[str]], active: Callable[[], bool]) -> None:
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
                    want = list(plan())[:WS_SUB_SOFT]
                    for sid, sub_id in list(self.subscribed.items()):
                        if sid not in want:
                            await ws.send_json({"event": "unsubscribe", "data": {"id": sub_id}})
                            self.subscribed.pop(sid, None)
                    for sid in want:
                        if sid not in self.subscribed and sid not in pending and \
                                len(self.subscribed) + len(pending) < WS_SUB_SOFT:
                            pending[sid] = True
                            await ws.send_json({"event": "subscribe",
                                                "data": {"channel": "aggregates", "symbol": sid}})
                    deadline = time.monotonic() + 15
                    while time.monotonic() < deadline and active():
                        try:
                            msg = await ws.receive_json(timeout=5)
                        except asyncio.TimeoutError:
                            continue
                        event, data = (msg or {}).get("event"), (msg or {}).get("data") or {}
                        sid = str(data.get("symbol") or "")
                        if event == "subscribed" and sid:
                            pending.pop(sid, None)
                            self.subscribed[sid] = str(data.get("id") or "")
                        elif event == "data" and sid:
                            q = normalize_quote(data)
                            if q:
                                self.put(sid, q)
                        elif event == "error":
                            pending.clear()

    def run_forever(self, plan: Callable[[], Sequence[str]], active: Callable[[], bool]) -> None:
        while True:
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
                asyncio.run(self._session(plan, active))
            except Exception as exc:
                self.failures += 1
                logger.warning("富果 WS 斷線：%s，%ss 後重連", type(exc).__name__, int(backoff_s(self.failures)))
            finally:
                self.close_connection()
            time.sleep(backoff_s(self.failures) if self.failures else 5)

    def start(self, plan: Callable[[], Sequence[str]], active: Callable[[], bool]) -> None:
        with self._lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self.run_forever, args=(plan, active),
                                               name="fugle-ws", daemon=True)
                self.thread.start()


STREAM = StreamGuard()


def limiter_tripped() -> bool:
    """任一層限流熔斷中。只讀既有客戶端，不為健檢建客戶端。"""
    c = _CLIENT
    return bool(c and (c.intraday.state()["tripped"] or c.historical.state()["tripped"]))


def health_flags() -> Dict[str, Any]:
    """只回布林與來源，不碰金鑰內容。"""
    ok = configured()
    primary = ok and client().intraday.headroom() > 0
    return {"fugle_configured": ok, "fugle_ws_connected": bool(ok and STREAM.connected),
            "quote_primary_source": "fugle" if primary else "fallback_yahoo_mis"}
