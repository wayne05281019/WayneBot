# -*- coding: utf-8 -*-
"""六項盤中微結構。不接新的報價商。VWAP 直接除，不准再乘 1000。"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

from live_scenario_terminal import vwap_field

_TZ = ZoneInfo("Asia/Taipei")
ATTENTION_6D_PCT = 32.0
_TWSE = {"TW", "TWSE", "TSE", "上市"}
_OTC = {"TWO", "OTC", "TPEX", "ROCO", "上櫃"}


def _taipei(now: datetime) -> datetime:
    if now.tzinfo is None:
        return now.replace(tzinfo=_TZ)
    return now.astimezone(_TZ)


def _mins(stamp: Any) -> int:
    digits = "".join(ch for ch in str(stamp or "") if ch.isdigit())
    if len(digits) >= 12:
        return int(digits[-4:-2]) * 60 + int(digits[-2:])
    if len(digits) == 4:
        return int(digits[:2]) * 60 + int(digits[2:])
    return -1


def vwap_yuan(quote: Dict[str, Any], *, emerging: bool, prev_close: float = 0.0) -> Dict[str, Any]:
    """MIS 成交值已是千元、量已是張，直接相除得到元/股。不准再 ×1000。"""
    base = dict(vwap_field(quote, emerging=emerging))
    base["scaled"] = False
    vw = base.get("vwap")
    try:
        prev = float(prev_close or 0)
    except (TypeError, ValueError):
        prev = 0.0
    if vw is not None and prev > 0 and not (prev * 0.85 <= float(vw) <= prev * 1.15):
        return {"vwap": None, "vwap_kind": "hidden", "sanity": "reject", "scaled": False}
    base["sanity"] = "ok"
    return base


def orb_state(
    minute_bars: Sequence[Dict[str, Any]],
    now: datetime,
    yday_high: Optional[float] = None,
    yday_low: Optional[float] = None,
) -> Dict[str, Any]:
    """09:15／09:30 以前是 forming，不是錯誤。"""
    clock = _taipei(now)
    now_m = clock.hour * 60 + clock.minute
    closed = now_m >= 13 * 60 + 30

    def window(end_min: int) -> Dict[str, Any]:
        if now_m < end_min and not closed:
            return {"status": "forming", "high": None, "low": None}
        highs: List[float] = []
        lows: List[float] = []
        for bar in minute_bars or ():
            minute = _mins(bar.get("t"))
            if 9 * 60 <= minute < end_min:
                try:
                    highs.append(float(bar["h"]))
                    lows.append(float(bar["l"]))
                except (KeyError, TypeError, ValueError):
                    continue
        if not highs:
            return {"status": "ready", "high": None, "low": None}
        return {"status": "ready", "high": max(highs), "low": min(lows)}

    return {
        "orb15": window(9 * 60 + 15),
        "orb30": window(9 * 60 + 30),
        "yday_high": yday_high,
        "yday_low": yday_low,
        "error": "",
    }


def _vol(bar: Dict[str, Any]) -> float:
    try:
        return float(bar.get("v") or bar.get("volume") or 0)
    except (TypeError, ValueError):
        return 0.0


def _is_buy(bar: Dict[str, Any]) -> bool:
    try:
        return float(bar.get("c")) >= float(bar.get("o"))
    except (TypeError, ValueError):
        return False


def buy_ratio(
    minute_bars: Sequence[Dict[str, Any]],
    now: datetime,
    *,
    emerging: bool,
    in_session: bool,
) -> Dict[str, Any]:
    if emerging:
        return {"hidden": True, "ratio": None, "mode": "hidden"}
    if not in_session:
        rows = [bar for bar in (minute_bars or ()) if _mins(bar.get("t")) >= 9 * 60]
        total = sum(_vol(bar) for bar in rows)
        if total <= 0:
            return {"hidden": True, "ratio": None, "mode": "hidden"}
        bought = sum(_vol(bar) for bar in rows if _is_buy(bar))
        return {"hidden": False, "ratio": bought / total, "mode": "session"}
    clock = _taipei(now)
    mins_from_open = clock.hour * 60 + clock.minute - 9 * 60
    rows = [bar for bar in (minute_bars or ()) if _mins(bar.get("t")) >= 9 * 60]
    if mins_from_open < 5:
        mode = "cumulative"
        use = rows
    else:
        mode = "rolling5"
        use = rows[-5:]
    total = sum(_vol(bar) for bar in use)
    bought = sum(_vol(bar) for bar in use if _is_buy(bar))
    ratio = (bought / total) if total > 0 else None
    return {"hidden": False, "ratio": ratio, "mode": mode}


def benchmark_for(market: str) -> str:
    raw = str(market or "")
    upper = raw.upper()
    if upper in _TWSE or "上市" in raw:
        return "TWII"
    return "TPEx"


def alpha_value(stock_ret: Optional[float], bench_ret: Optional[float]) -> Optional[float]:
    if stock_ret is None or bench_ret is None:
        return None
    return float(stock_ret) - float(bench_ret)


def alpha_block(market: str, stock_ret: Optional[float], bench_ret: Optional[float]) -> Dict[str, Any]:
    name = benchmark_for(market)
    return {"benchmark": name, "alpha": alpha_value(stock_ret, bench_ret), "symbol": "TWII" if name == "TWII" else "OTC"}


def margin_factor(
    *,
    emerging: bool,
    has_margin: bool,
    margin_rows: Sequence[Dict[str, Any]] = (),
    buy_days: Sequence[bool] = (),
    price_ret_3d: Optional[float] = None,
) -> Dict[str, Any]:
    if emerging or not has_margin or not margin_rows:
        return {"skipped": True, "tags": [], "ratio": None, "margin_change_3d": None, "buy_days": 0}
    latest = margin_rows[-1]
    bal = float(latest.get("margin_bal") or 0)
    short = float(latest.get("short_bal") or 0)
    ratio = (short / bal) if bal > 0 else None
    if len(margin_rows) >= 4:
        change = float(latest.get("margin_bal") or 0) - float(margin_rows[-4].get("margin_bal") or 0)
    elif len(margin_rows) >= 2:
        change = float(latest.get("margin_bal") or 0) - float(margin_rows[0].get("margin_bal") or 0)
    else:
        change = 0.0
    consec = 0
    for flag in reversed(list(buy_days)):
        if flag:
            consec += 1
        else:
            break
    tags: List[str] = []
    if ratio is not None and ratio >= 0.15 and consec >= 3:
        tags.append("軋空動能觀察")
    if change > 0 and price_ret_3d is not None and price_ret_3d < 0:
        tags.append("短線浮額鬆動警戒")
    return {
        "skipped": False,
        "tags": tags,
        "ratio": ratio,
        "margin_change_3d": change,
        "buy_days": consec,
    }


def attention_distance(closes: Sequence[float]) -> Dict[str, Any]:
    if len(closes) < 7 or float(closes[-7]) <= 0:
        return {"kind": "distance", "cum_pct": None, "threshold": ATTENTION_6D_PCT, "distance_pct": None}
    cum = (float(closes[-1]) / float(closes[-7]) - 1.0) * 100.0
    return {
        "kind": "distance",
        "cum_pct": cum,
        "threshold": ATTENTION_6D_PCT,
        "distance_pct": ATTENTION_6D_PCT - abs(cum),
    }


def disposition_countdown(end_ymd: str, today: str) -> Optional[int]:
    end = "".join(ch for ch in str(end_ymd or "") if ch.isdigit())[:8]
    day = "".join(ch for ch in str(today or "") if ch.isdigit())[:8]
    if len(end) != 8 or len(day) != 8:
        return None
    delta = datetime.strptime(end, "%Y%m%d") - datetime.strptime(day, "%Y%m%d")
    return max(0, delta.days)


def attention_or_disposition(
    *,
    is_disposition: bool,
    end_ymd: str,
    today: str,
    closes: Sequence[float],
) -> Dict[str, Any]:
    if is_disposition:
        days = disposition_countdown(end_ymd, today)
        return {"kind": "countdown", "days": days, "threshold": ATTENTION_6D_PCT}
    return attention_distance(closes)


@dataclass
class IntradayMicroView:
    stock_id: str
    vwap: Dict[str, Any] = field(default_factory=dict)
    orb: Dict[str, Any] = field(default_factory=dict)
    buy: Dict[str, Any] = field(default_factory=dict)
    alpha: Dict[str, Any] = field(default_factory=dict)
    margin: Dict[str, Any] = field(default_factory=dict)
    attention: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stock_id": self.stock_id,
            "vwap": self.vwap,
            "orb": self.orb,
            "buy_ratio": self.buy,
            "alpha": self.alpha,
            "margin": self.margin,
            "attention": self.attention,
            "inference": "滾動推論，非買訊",
        }


def compact_micro(view: IntradayMicroView) -> Dict[str, Any]:
    return {
        "vwap": view.vwap.get("vwap"),
        "vwap_kind": view.vwap.get("vwap_kind"),
        "orb15": (view.orb.get("orb15") or {}).get("status"),
        "orb30": (view.orb.get("orb30") or {}).get("status"),
        "buy_mode": view.buy.get("mode"),
        "alpha": view.alpha.get("alpha"),
        "benchmark": view.alpha.get("benchmark"),
        "margin_skipped": view.margin.get("skipped"),
        "attention_kind": view.attention.get("kind"),
    }


def _vwap_from_bars(minute_bars: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    num = den = 0.0
    for bar in minute_bars or ():
        vol = _vol(bar)
        try:
            typ = (float(bar["h"]) + float(bar["l"]) + float(bar["c"])) / 3.0
        except (KeyError, TypeError, ValueError):
            continue
        if vol > 0 and typ > 0:
            num += typ * vol
            den += vol
    if den <= 0:
        return {"vwap": None, "vwap_kind": "", "sanity": "missing", "scaled": False}
    return {"vwap": num / den, "vwap_kind": "當日結算", "sanity": "ok", "scaled": False}


def _inside_day(value: Any, lo: float, hi: float) -> bool:
    try:
        px = float(value)
    except (TypeError, ValueError):
        return False
    return float(lo) - 1e-6 <= px <= float(hi) + 1e-6


def _clip_session(vwap: Dict[str, Any], orb: Dict[str, Any], day_low: float, day_high: float) -> None:
    """收盤定格的 VWAP／ORB 必須落在當日低到當日高。落在外面就清空，不准留次日價。"""
    try:
        lo, hi = float(day_low), float(day_high)
    except (TypeError, ValueError):
        return
    if not (lo > 0 and hi >= lo):
        return
    if not _inside_day(vwap.get("vwap"), lo, hi):
        vwap["vwap"] = None
        vwap["vwap_kind"] = ""
        vwap["sanity"] = "outside_day"
    for key in ("orb15", "orb30"):
        box = orb.get(key) or {}
        if not isinstance(box, dict):
            continue
        if box.get("high") is None and box.get("low") is None:
            continue
        if not (_inside_day(box.get("high"), lo, hi) and _inside_day(box.get("low"), lo, hi)):
            box["high"] = None
            box["low"] = None
            box["status"] = "ready"


def build_micro(
    db_path: str,
    stock_id: str,
    *,
    quote: Optional[Dict[str, Any]] = None,
    minute_bars: Optional[Sequence[Dict[str, Any]]] = None,
    now: Optional[datetime] = None,
    session_day: str = "",
    day_low: float = 0.0,
    day_high: float = 0.0,
) -> IntradayMicroView:
    from valuation_river import ro_connect, ymd

    clock = _taipei(now or datetime.now(_TZ))
    sid = str(stock_id)
    market = str((quote or {}).get("market") or "")
    emerging = market.upper() in {"EM", "EMG", "EMERGING", "ROTC"} or "興櫃" in market
    prev = 0.0
    y_high = y_low = None
    closes: List[float] = []
    margin_rows: List[Dict[str, Any]] = []
    buy_flags: List[bool] = []
    bench_ret = None
    stock_ret = None
    in_session = False
    loaded_minutes: List[Dict[str, Any]] = []
    try:
        from market_board import profile_for

        in_session = not __import__("market_board", fromlist=["past_freeze"]).past_freeze(
            profile_for("興櫃" if emerging else market or "上市"), clock,
        ) and clock.hour * 60 + clock.minute >= 9 * 60 and clock.weekday() < 5
    except Exception:
        in_session = False
    try:
        with ro_connect(db_path) as conn:
            if not market:
                row = conn.execute(
                    "SELECT market_type FROM stock_universe WHERE stock_id=?",
                    (sid,),
                ).fetchone()
                market = str(row[0] if row else "")
                emerging = market.upper() in {"EM", "EMG", "EMERGING", "ROTC"} or "興櫃" in market
            table = "emerging_quotes" if emerging else "daily_quotes"
            px_col = "avg_price" if emerging else "close"
            try:
                rows = conn.execute(
                    f"SELECT date, {px_col}, high, low, close, foreign_net, trust_net, dealer_net "
                    f"FROM {table} WHERE stock_id=? ORDER BY date DESC LIMIT 8",
                    (sid,),
                ).fetchall()
                rows = list(reversed(rows))
            except Exception:
                rows = []
            for row in rows:
                px = float(row[1] or row[4] or 0)
                if px > 0:
                    closes.append(px)
                y_high = float(row[2] or 0) or y_high
                y_low = float(row[3] or 0) or y_low
            if len(closes) >= 2:
                prev = closes[-2]
                stock_ret = closes[-1] / closes[-2] - 1.0
            if len(rows) >= 2:
                y_high = float(rows[-2][2] or 0) or None
                y_low = float(rows[-2][3] or 0) or None
            for row in rows:
                net = float(row[5] or 0) + float(row[6] or 0) + float(row[7] or 0)
                buy_flags.append(net > 0)
            try:
                margin_rows = [
                    {"margin_bal": r[0], "short_bal": r[1]}
                    for r in conn.execute(
                        "SELECT margin_bal, short_bal FROM daily_margin WHERE stock_id=? ORDER BY date",
                        (sid,),
                    )
                ]
            except Exception:
                margin_rows = []
            symbol = "TWII" if benchmark_for(market) == "TWII" else "OTC"
            try:
                idx = conn.execute(
                    "SELECT close FROM index_daily WHERE symbol=? ORDER BY date DESC LIMIT 2",
                    (symbol,),
                ).fetchall()
                idx = list(reversed(idx))
                if len(idx) >= 2 and float(idx[-2][0] or 0) > 0:
                    bench_ret = float(idx[-1][0]) / float(idx[-2][0]) - 1.0
            except Exception:
                bench_ret = None
            has_minutes = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='minute_bars'",
            ).fetchone()
            if minute_bars is None and has_minutes:
                forced = "".join(ch for ch in str(session_day or "") if ch.isdigit())[:8]
                if forced:
                    day = forced
                else:
                    day = clock.strftime("%Y%m%d")
                    hit = conn.execute(
                        "SELECT ts FROM minute_bars WHERE stock_id=? AND interval='1' AND ts LIKE ? LIMIT 1",
                        (sid, day + "%"),
                    ).fetchone()
                    if not hit:
                        last = conn.execute(
                            "SELECT ts FROM minute_bars WHERE stock_id=? AND interval='1' ORDER BY ts DESC LIMIT 1",
                            (sid,),
                        ).fetchone()
                        day = str(last[0])[:8] if last else ""
                if day:
                    loaded_minutes = [
                        {"t": str(r[0]), "o": r[1], "h": r[2], "l": r[3], "c": r[4], "v": r[5]}
                        for r in conn.execute(
                            "SELECT ts, o, h, l, c, v FROM minute_bars WHERE stock_id=? AND interval='1' AND ts LIKE ? ORDER BY ts",
                            (sid, day + "%"),
                        )
                    ]
    except Exception:
        pass
    if minute_bars is None:
        minute_bars = loaded_minutes
    quote = dict(quote or {})
    if prev and not quote.get("prev_close"):
        quote["prev_close"] = prev
    price_ret_3d = None
    if len(closes) >= 4 and closes[-4] > 0:
        price_ret_3d = closes[-1] / closes[-4] - 1.0
    disp = False
    end = ""
    try:
        from disposition_status import disposition_for

        info = disposition_for(sid, db_path, clock.strftime("%Y%m%d"))
        disp = bool(getattr(info, "is_disposition", False))
        end = str(getattr(info, "end_ymd", "") or "")
    except Exception:
        disp = False
    has_margin = not emerging
    closed = clock.hour * 60 + clock.minute >= (15 * 60 if emerging else 13 * 60 + 30)
    locked_day = "".join(ch for ch in str(session_day or "") if ch.isdigit())[:8]
    if locked_day:
        vw = _vwap_from_bars(minute_bars or ())
    else:
        vw = vwap_yuan(quote, emerging=emerging, prev_close=float(quote.get("prev_close") or prev or 0))
        if vw.get("vwap") is None:
            vw = _vwap_from_bars(minute_bars or ())
            if vw.get("vwap") is not None and not closed:
                vw["vwap_kind"] = "盤中"
    orb = orb_state(minute_bars or [], clock, y_high, y_low)
    _clip_session(vw, orb, day_low, day_high)
    return IntradayMicroView(
        stock_id=sid,
        vwap=vw,
        orb=orb,
        buy=buy_ratio(minute_bars or [], clock, emerging=emerging, in_session=in_session),
        alpha=alpha_block(market, stock_ret, bench_ret),
        margin=margin_factor(
            emerging=emerging, has_margin=has_margin, margin_rows=margin_rows,
            buy_days=buy_flags, price_ret_3d=price_ret_3d,
        ),
        attention=attention_or_disposition(
            is_disposition=disp, end_ymd=end, today=clock.strftime("%Y%m%d"), closes=closes,
        ),
    )
