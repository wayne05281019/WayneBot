# -*- coding: utf-8 -*-
"""全市場（上市／上櫃／興櫃）盤中即時 vs. 盤後官方雙軌隔離＋30／60分K動態銜接。

模式 A＝盤中即時、B＝盤後定格（待官方日K落地，不倒退昨收）、C＝盤後官方（現行定案文案）。
結構邊界一律鎖 T-1 已收盤；盤中只動「今日進行中 K 棒」「預期路徑」「盯盤區塊」。
只描述位階與防守，不產生買訊；往下只寫減碼防守／再降部位／停損。
"""
from __future__ import annotations

import math
import re
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

TW_TZ = timezone(timedelta(hours=8))

MODE_LIVE = "A"
MODE_FROZEN = "B"
MODE_OFFICIAL = "C"

MKT_TW = "TW"
MKT_EM = "EM"

_OPEN = 9 * 60
_TW_CLOSE = 13 * 60 + 30
_TW_AUCTION = 13 * 60 + 25
_EM_CLOSE = 15 * 60
_EARLY_END = 9 * 60 + 15
_HALT_CHECK = 9 * 60 + 5
_MAG30_END = 10 * 60

ENTRY_NOTE = "進場仍看高低卡買點"
DISCIPLINE = "盤中紀律：看收盤不看盤中洗盤；不因盤中單一試探提前亮趨勢綠燈或取消結構；" + ENTRY_NOTE
EARLY_NOTE = "早盤試探期（量能待穩定）"

TTL_LIVE_SEC = 90.0
TTL_FROZEN_SEC = 240.0
TTL_OFFICIAL_SEC = 24 * 3600.0


# ---------------------------------------------------------------- 時間／模式


def taipei(now: Optional[datetime] = None) -> datetime:
    if now is None:
        return datetime.now(TW_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=TW_TZ)
    return now.astimezone(TW_TZ)


def _ymd(now: datetime) -> str:
    return now.strftime("%Y%m%d")


def _mins(now: datetime) -> int:
    return now.hour * 60 + now.minute


def _hhmm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def session_close(market: str) -> int:
    return _EM_CLOSE if market == MKT_EM else _TW_CLOSE


def tail_cutoff_label(market: str) -> str:
    return "14:55" if market == MKT_EM else "13:25"


@dataclass(frozen=True)
class MarketMode:
    mode: str
    reason: str
    market: str = MKT_TW
    auction: bool = False
    early: bool = False

    @property
    def live(self) -> bool:
        return self.mode in (MODE_LIVE, MODE_FROZEN)


def market_mode(
    now: Optional[datetime],
    market: str,
    *,
    trading_day: Optional[bool] = None,
    index_traded: Optional[bool] = None,
    official_ymd: str = "",
) -> MarketMode:
    """依台北時間判 A／B／C。index_traded=False（09:05 後大盤無今日成交）＝颱風假／臨時休市 → C。"""
    now = taipei(now)
    today, m = _ymd(now), _mins(now)
    if trading_day is None:
        try:
            from trading_calendar import is_tw_open_calendar_day

            trading_day = bool(is_tw_open_calendar_day(today))
        except Exception:
            trading_day = now.weekday() < 5
    if not trading_day:
        return MarketMode(MODE_OFFICIAL, "非交易日（週末／國定假日）", market)
    if m < _OPEN:
        why = "盤前（08:30～09:00 試撮價排除）" if m >= 8 * 60 + 30 else "尚未開盤（沿用前一交易日官方收盤）"
        return MarketMode(MODE_OFFICIAL, why, market)
    if m >= _HALT_CHECK and index_traded is False:
        return MarketMode(MODE_OFFICIAL, "颱風假／臨時休市（09:05 後大盤仍無今日成交）", market)
    if m < session_close(market):
        return MarketMode(
            MODE_LIVE, "盤中即時", market,
            auction=market != MKT_EM and m >= _TW_AUCTION,
            early=m < _EARLY_END,
        )
    if str(official_ymd or "")[:8] >= today:
        return MarketMode(MODE_OFFICIAL, "盤後官方", market)
    return MarketMode(MODE_FROZEN, "盤後定格（待官方資料落地）", market)


# ---------------------------------------------------------------- 升降單位／漲跌停


def tick_size(p: float) -> float:
    if p < 10:
        return 0.01
    if p < 50:
        return 0.05
    if p < 100:
        return 0.1
    if p < 500:
        return 0.5
    if p < 1000:
        return 1.0
    return 5.0


def _tick_floor(v: float) -> float:
    t = tick_size(v)
    out = math.floor(round(v / t, 6)) * t
    if tick_size(out) != t:
        out = math.floor(round(v / tick_size(out), 6)) * tick_size(out)
    return round(out, 2)


def _tick_ceil(v: float) -> float:
    t = tick_size(v)
    out = math.ceil(round(v / t, 6)) * t
    return round(out, 2)


def _snap_tick(v: float) -> float:
    """參考價先對到合法檔。漲跌幅只留兩位時回推會多出零點零零幾，不能拿去進位。"""
    t = tick_size(v)
    if t <= 0:
        return v
    return round(math.floor(v / t + 0.5 + 1e-9) * t, 2)


def limit_prices(ref: float) -> Tuple[float, float]:
    """法定漲跌停：參考價先對齊升降單位，再 ±10%。漲停無條件捨去、跌停無條件進位。"""
    if ref <= 0:
        return 0.0, 0.0
    base = _snap_tick(ref)
    if base <= 0:
        return 0.0, 0.0
    return _tick_floor(base * 1.1), _tick_ceil(base * 0.9)


def limit_lock_note(snap: "IntradaySnapshot") -> str:
    if snap.market == MKT_EM or snap.new_listing or snap.ref_price <= 0 or snap.halted:
        return ""
    up, dn = limit_prices(snap.ref_price)
    if snap.price >= up - 1e-9 and snap.high <= up + 1e-9:
        return f"漲停鎖死（量能受限，漲停價 {_px(up)}）"
    if snap.price <= dn + 1e-9 and snap.low >= dn - 1e-9:
        return f"跌停鎖死（量能受限，跌停價 {_px(dn)}）"
    return ""


def _px(v: float) -> str:
    from elliott_wave_engine import fmt_px

    return fmt_px(v)


def _px_close(v: float) -> str:
    from elliott_wave_engine import fmt_close

    return fmt_close(v)


# ---------------------------------------------------------------- 量能


def to_lots(v: float, unit: str = "lots") -> float:
    """所有即時量統一成「張」；來源是股就 ÷1000。"""
    try:
        x = float(v or 0)
    except (TypeError, ValueError):
        return 0.0
    return x / 1000.0 if unit == "shares" else x


def avg_volume_t1(daily_vols_t1: Sequence[float], n: int) -> float:
    """均量分母只取 T-n～T-1 已收盤日；呼叫端傳入的序列不得含今日。"""
    vs = [float(v) for v in daily_vols_t1 if v is not None][-n:]
    return sum(vs) / len(vs) if vs else 0.0


_U_TW = ((0, 0.0), (30, 0.25), (60, 0.40), (120, 0.58), (180, 0.74), (240, 0.88), (270, 1.0))


def u_curve_frac(m: int, market: str = MKT_TW) -> Optional[float]:
    """分段 U 型量能曲線：開盤後累計量佔全日比例。09:15 前回 None（早盤試探期不判）。"""
    if m < _EARLY_END:
        return None
    el = m - _OPEN
    if market == MKT_EM:
        el = el * 270.0 / 360.0
    el = max(0.0, min(270.0, float(el)))
    for (x0, y0), (x1, y1) in zip(_U_TW, _U_TW[1:]):
        if el <= x1:
            return y0 + (y1 - y0) * (el - x0) / (x1 - x0)
    return 1.0


def projected_volume(cum_lots: float, m: int, market: str = MKT_TW, *, disposition: bool = False) -> Optional[float]:
    """預估全日量；早盤不判回 None；處置股不套 U 型（回原累計量，改比處置期均量）。"""
    if m < _EARLY_END:
        return None
    if disposition:
        return float(cum_lots)
    f = u_curve_frac(m, market)
    if not f:
        return None
    return float(cum_lots) / f


# ---------------------------------------------------------------- 分 K


def _bucket_starts(market: str, tf: str) -> List[int]:
    close = session_close(market)
    step = 30 if tf == "30m" else 60
    return list(range(_OPEN, close, step))


def bucket_of(m: int, market: str, tf: str) -> int:
    starts = _bucket_starts(market, tf)
    cur = starts[0]
    for s in starts:
        if s <= m:
            cur = s
    return cur


def bars_per_day(market: str, tf: str) -> int:
    return len(_bucket_starts(market, tf))


def _t(ymd: str, m: int) -> str:
    return f"{ymd}{m // 60:02d}{m % 60:02d}"


def upsert_daily(rows: Sequence[Dict[str, Any]], snap: "IntradaySnapshot") -> List[Dict[str, Any]]:
    """進行中日K：同日覆蓋不 append；高＝max(既有高, 現價)、低＝min(既有低, 現價)；量＝全日累計。"""
    out = [dict(r) for r in rows]
    day = snap.today
    px = snap.ref_price if snap.halted else snap.price
    hi = snap.ref_price if snap.halted else max(snap.high, px)
    lo = snap.ref_price if snap.halted else min(snap.low, px)
    op = snap.ref_price if (snap.halted or snap.market == MKT_EM or snap.open <= 0) else snap.open
    vol = 0.0 if snap.halted else float(snap.cum_lots)
    hit = [i for i, r in enumerate(out) if str(r.get("date") or "").replace("-", "")[:8] == day]
    if hit:
        r = out[hit[-1]]
        r["high"] = max(float(r.get("high") or hi), hi)
        r["low"] = min(float(r.get("low") or lo), lo)
        r["close"] = px
        r["volume"] = max(float(r.get("volume") or 0), vol)
        r["is_live"] = True
        for j in hit[:-1]:
            out[j] = None  # type: ignore[assignment]
        return [r for r in out if r is not None]
    name = str(out[-1].get("stock_name") or snap.name) if out else snap.name
    out.append({
        "date": f"{day[:4]}-{day[4:6]}-{day[6:]}" if out and "-" in str(out[-1].get("date") or "") else day,
        "stock_name": name,
        "open": op, "high": hi, "low": lo, "close": px, "volume": vol, "is_live": True,
    })
    return out


def upsert_minute(
    bars: Sequence[Dict[str, Any]], snap: "IntradaySnapshot", tf: str
) -> List[Dict[str, Any]]:
    """進行中分K：依時間桶覆蓋；只用現價更新收與極值，量＝max(本根量, 全日累計−當日已收定分K量)。

    全日開／高／低不准灌進單根分K。
    """
    out = [dict(b) for b in bars if str(b.get("t") or "")]
    if snap.halted or snap.price <= 0:
        return out
    day = snap.today
    key = _t(day, bucket_of(snap.quote_min, snap.market, tf))
    closed = sum(float(b.get("v") or 0) for b in out if str(b["t"])[:8] == day and str(b["t"]) < key)
    rest = max(0.0, float(snap.cum_lots) - closed)
    hit = [i for i, b in enumerate(out) if str(b["t"]) == key]
    if hit:
        b = out[hit[0]]
        b["c"] = snap.price
        b["h"] = max(float(b["h"]), snap.price)
        b["l"] = min(float(b["l"]), snap.price)
        b["v"] = max(float(b.get("v") or 0), rest)
        out = [x for j, x in enumerate(out) if j not in hit[1:]]
    else:
        first_of_day = not any(str(b.get("t") or "")[:8] == day for b in out)
        if first_of_day:
            o, h, lo, c = _clamp_bar(
                snap.open or snap.price, snap.high or snap.price, snap.low or snap.price, snap.price
            )
        else:
            px = float(snap.price)
            o = h = lo = c = px
        out.append({"t": key, "o": o, "h": h, "l": lo, "c": c, "v": rest})
        out.sort(key=lambda b: str(b["t"]))
    return out


def merge_30_to_60(bars30: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """30分K兩根合成一根 60分K（整點桶）；上市櫃 13:00 桶只有一根 30 分。"""
    groups: Dict[str, Dict[str, Any]] = {}
    for b in bars30:
        t = str(b.get("t") or "")
        if len(t) < 12:
            continue
        key = t[:10] + "00"
        g = groups.get(key)
        if g is None:
            groups[key] = {"t": key, "o": float(b["o"]), "h": float(b["h"]), "l": float(b["l"]),
                           "c": float(b["c"]), "v": float(b.get("v") or 0)}
        else:
            g["h"] = max(g["h"], float(b["h"]))
            g["l"] = min(g["l"], float(b["l"]))
            g["c"] = float(b["c"])
            g["v"] += float(b.get("v") or 0)
    return [groups[k] for k in sorted(groups)]


def bars30_from_15(bars15: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    groups: Dict[str, Dict[str, Any]] = {}
    for b in bars15:
        t = str(b.get("t") or "")
        if len(t) < 12:
            continue
        key = t[:10] + ("00" if int(t[10:12]) < 30 else "30")
        g = groups.get(key)
        if g is None:
            groups[key] = {"t": key, "o": float(b["o"]), "h": float(b["h"]), "l": float(b["l"]),
                           "c": float(b["c"]), "v": float(b.get("v") or 0)}
        else:
            g["h"] = max(g["h"], float(b["h"]))
            g["l"] = min(g["l"], float(b["l"]))
            g["c"] = float(b["c"])
            g["v"] += float(b.get("v") or 0)
    return [groups[k] for k in sorted(groups)]


def heal_60_from_30(bars60: Sequence[Dict[str, Any]], bars30: Sequence[Dict[str, Any]], day: str) -> List[Dict[str, Any]]:
    """即時 60分K 延遲：今日缺的整點桶由 30分K 兩根合成補上（已有的 60分K 不動）。"""
    have = {str(b["t"]) for b in bars60}
    add = [b for b in merge_30_to_60([x for x in bars30 if str(x["t"])[:8] == day]) if str(b["t"]) not in have]
    return sorted([dict(b) for b in bars60] + add, key=lambda b: str(b["t"]))


MAG_MIN_60 = 20


def choose_magnifier(
    m: int, mode: MarketMode, bars60: Sequence[Dict[str, Any]], bars30: Sequence[Dict[str, Any]]
) -> str:
    """60分K為主；早盤 09:00～10:00 第一根 60 分未收完，或 60 分有效根數 <20 而 30 分完整 → 30m；都不足 → none。"""
    ok30 = len(bars30) >= MAG_MIN_60
    if mode.mode == MODE_LIVE and m < _MAG30_END and ok30:
        return "30m"
    if len(bars60) >= MAG_MIN_60:
        return "60m"
    if ok30:
        return "30m"
    return "60m" if bars60 else "none"


def magnifier_label(tf: str) -> str:
    return {"30m": "30分K", "60m": "60分K"}.get(tf, "60分K（暫缺）")


def confirm_prefix(tf: str) -> str:
    return "30分K確認（早盤／缺檔補位）" if tf == "30m" else "60分K確認"


# ---------------------------------------------------------------- 快照


@dataclass(frozen=True)
class IntradaySnapshot:
    """單次查詢唯一的即時報價＋分K凍結物件；七階段、文字、出圖、自檢都吃這一份。"""

    symbol: str
    name: str
    market: str
    mode: MarketMode
    today: str
    quote_ts: str
    quote_min: int
    price: float
    open: float
    high: float
    low: float
    cum_lots: float
    ref_price: float
    t1_close: float = 0.0
    t1_high: float = 0.0
    t1_low: float = 0.0
    sim_price: Optional[float] = None
    avg_price: Optional[float] = None
    halted: bool = False
    halt_note: str = ""
    source: str = ""
    bars60: Tuple[Dict[str, Any], ...] = ()
    bars30: Tuple[Dict[str, Any], ...] = ()
    magnifier_tf: str = "none"
    disp_interval: int = 0
    new_listing: bool = False
    built_min: int = 0

    @property
    def price_word(self) -> str:
        if self.mode.mode == MODE_FROZEN:
            return "盤後定格"
        return "興櫃即時成交價" if self.market == MKT_EM else "盤中現價"

    @property
    def chg_pct(self) -> float:
        return (self.price - self.ref_price) / self.ref_price * 100.0 if self.ref_price > 0 else 0.0

    @property
    def mag_bars(self) -> List[Dict[str, Any]]:
        return list(self.bars30 if self.magnifier_tf == "30m" else self.bars60 if self.magnifier_tf == "60m" else ())


def level_gap_pct(price: float, basis: float) -> float:
    """現價相對基準線的百分比。分母是基準價，圖與說明共用。"""
    b = float(basis or 0)
    if b == 0:
        return 0.0
    return (float(price) - b) / b * 100.0


def level_up_pct(price: float, level: float) -> float:
    """距上方關卡：分子是價差，分母是現價。圖與說明共用。"""
    p = float(price or 0)
    if p == 0:
        return 0.0
    return (float(level) - p) / p * 100.0


def close_phrase(market: str) -> str:
    """上市櫃 13:30；興櫃 15:00，尾盤 14:55。"""
    if market == MKT_EM:
        return "15:00 收盤（尾盤 14:55）"
    return "13:30 收盤"


def _clamp_bar(o: float, h: float, lo: float, c: float) -> Tuple[float, float, float, float]:
    """裸 K 邊界：高點含開收、低點含開收，避免開盤低於低點算出超過 100% 的實體。"""
    h = max(float(h), float(o), float(c))
    lo = min(float(lo), float(o), float(c))
    if lo > h:
        lo, h = h, lo
    return float(o), h, lo, float(c)


def finalize_snapshot(snap: IntradaySnapshot) -> IntradaySnapshot:
    """分K進行中根 upsert、60 分延遲以 30 分補、放大鏡週期判定 → 回凍結後的同一份快照。"""
    _o, _h, _lo, _c = _clamp_bar(snap.open, snap.high, snap.low, snap.price)
    snap = replace(snap, open=_o, high=_h, low=_lo, price=_c)
    b30 = upsert_minute(list(snap.bars30), snap, "30m") if snap.bars30 else []
    b60 = list(snap.bars60)
    if b30:
        b60 = heal_60_from_30(b60, b30, snap.today)
    b60 = upsert_minute(b60, snap, "60m") if b60 else []
    tf = choose_magnifier(snap.quote_min, snap.mode, b60, b30)
    return replace(snap, bars60=tuple(b60), bars30=tuple(b30), magnifier_tf=tf)


# ---------------------------------------------------------------- 防呆


def quote_delay_note(now_min: int, quote_min: int, market: str, disp_interval: int = 0) -> str:
    """報價延遲：一般 >5 分；處置 5 分盤放寬 8 分、20 分盤放寬 25 分；興櫃豁免。"""
    if market == MKT_EM:
        return ""
    lim = 25 if disp_interval >= 20 else 8 if disp_interval >= 5 else 5
    if now_min - quote_min > lim:
        return f"⚠️ 即時報價延遲（最後更新 {_hhmm(quote_min)}）"
    return ""


def resume_gap_note(ref_open: float, t1_close: float, *, ex_dividend: bool = False) -> str:
    """今日參考價與 T-1 收盤差 >15%（非一般除息）且未還原 → 停用舊 T-1 防守線。"""
    if ex_dividend or ref_open <= 0 or t1_close <= 0:
        return ""
    if abs(ref_open / t1_close - 1.0) > 0.15:
        return "今日疑似減資／面額變更復牌，基準價斷層，暫停套用前日防守線，待盤後還原資料落地"
    return ""


def em_circuit_note(avg_now: Optional[float], prev_avg: float) -> str:
    if not avg_now or prev_avg <= 0:
        return ""
    if abs(float(avg_now) / prev_avg - 1.0) >= 0.5:
        return "興櫃觸發熔斷冷卻，暫停交易至收盤"
    return ""


_UNSAFE = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff._-]+")


def safe_filename(text: str) -> str:
    """存檔路徑／快取鍵用：`*`、`/`、空白等一律換成 `_`；圖面標題仍用原名。"""
    s = _UNSAFE.sub("_", str(text or "")).strip("._")
    return s or "_"


# ---------------------------------------------------------------- 快取


def time_bucket(epoch: float, mode: str) -> int:
    if mode == MODE_LIVE:
        return int(epoch // TTL_LIVE_SEC)
    if mode == MODE_FROZEN:
        return int(epoch // TTL_FROZEN_SEC)
    return int(epoch // TTL_OFFICIAL_SEC)


def ttl_for(mode: str) -> float:
    return {MODE_LIVE: TTL_LIVE_SEC, MODE_FROZEN: TTL_FROZEN_SEC}.get(mode, TTL_OFFICIAL_SEC)


def cache_key(symbol: str, mode: str, magnifier_tf: str, bucket: int) -> Tuple[str, str, str, int]:
    return (safe_filename(symbol), mode, magnifier_tf, int(bucket))


class SnapshotCache:
    """(symbol, mode, magnifier_tf, time_bucket) 短 TTL＋單檔併發鎖：同檔同時查只打一次外部 API。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sym_locks: Dict[str, threading.Lock] = {}
        self._data: Dict[Tuple[str, str, int], Tuple[float, Any]] = {}

    def lock_for(self, symbol: str) -> threading.Lock:
        with self._lock:
            return self._sym_locks.setdefault(symbol, threading.Lock())

    def get_or_build(
        self, symbol: str, mode: str, builder: Callable[[], Any], *, clock: Callable[[], float] = time.time
    ) -> Any:
        now = clock()
        key = (symbol, mode, time_bucket(now, mode))
        with self.lock_for(symbol):
            hit = self._data.get(key)
            if hit is not None and now - hit[0] < ttl_for(mode):
                return hit[1]
            val = builder()
            if val is not None:
                self._data = {k: v for k, v in self._data.items() if k[0] != symbol or k == key}
                self._data[key] = (now, val)
            return val


SNAPSHOT_CACHE = SnapshotCache()


# ---------------------------------------------------------------- T-1 關卡與四象限


@dataclass
class T1Levels:
    close: float
    defense: Optional[float]
    defense_name: str
    inv: Optional[float]
    ladder: List[Tuple[float, str]]
    side: str

    @property
    def pressure0(self) -> Optional[Tuple[float, str]]:
        up = [t for t in self.ladder if t[0] > self.close]
        return min(up) if up else None


def t1_levels(res: Any, t1_close: float) -> T1Levels:
    raw: List[Tuple[float, str]] = []
    for k, v in list((getattr(res, "fib_levels", None) or {}).items()) + list((getattr(res, "targets", None) or {}).items()):
        if v:
            raw.append((float(v), str(k)))
    inv = getattr(res, "invalidation_price", None)
    inv = float(inv) if inv else None
    if inv:
        raw.append((inv, "失效線"))
    plan = getattr(res, "plan", None)
    dfn = float(plan.trail_stop) if plan is not None and getattr(plan, "trail_stop", None) else None
    dname = str(getattr(plan, "trail_name", "") or "防守") if dfn else ""
    if dfn:
        raw.append((dfn, dname))
    ladder: List[Tuple[float, str]] = []
    for v, k in sorted(raw):
        if ladder and abs(v - ladder[-1][0]) <= max(abs(v), 1e-6) * 0.002:
            if k == "失效線" or (dfn and abs(v - dfn) < 1e-9):
                ladder[-1] = (v, k)
            continue
        ladder.append((v, k))
    side = "bear" if (inv and dfn and inv > dfn) or (inv and not dfn and inv > t1_close) else "bull"
    return T1Levels(close=float(t1_close), defense=dfn, defense_name=dname, inv=inv, ladder=ladder, side=side)


@dataclass
class IntradayWatch:
    scenario: str
    lines: List[str] = field(default_factory=list)
    up_watch: List[Tuple[float, str]] = field(default_factory=list)
    down_watch: List[Tuple[float, str]] = field(default_factory=list)
    marks: Dict[float, str] = field(default_factory=dict)
    near_up: Optional[Tuple[float, str]] = None
    near_dn: Optional[Tuple[float, str]] = None
    panel: List[Tuple[str, str]] = field(default_factory=list)


def _eq(a: float, b: float) -> bool:
    return abs(a - b) < tick_size(max(a, b)) / 2


def _nm(name: str) -> str:
    return re.sub(r"（[^（）]*）|\s*\([^()]*\)", "", str(name)).strip() or str(name)


def wick_gap_notes(snap: IntradaySnapshot, lv: T1Levels) -> List[str]:
    out: List[str] = []
    p0 = lv.pressure0
    if p0 and snap.high >= p0[0] and snap.price < p0[0]:
        wick = "拉回" if snap.market == MKT_EM else "拉回留上影線"
        out.append(f"盤中曾越過原壓力 {_px(p0[0])}（今高 {_px(snap.high)}）但目前{wick}，嚴防假突破／逢高調節")
    if lv.defense and snap.low < lv.defense and snap.price > lv.defense:
        out.append(
            f"盤中曾破原防守 {_px(lv.defense)}（今低 {_px(snap.low)}）目前已拉回守住，屬破線洗盤承接試探，盯緊尾盤守穩"
        )
    if snap.t1_high > 0 and snap.low > snap.t1_high:
        out.append(f"向上跳空缺口（昨高 {_px(snap.t1_high)}～今低 {_px(snap.low)} 未回補）")
    if snap.t1_low > 0 and 0 < snap.high < snap.t1_low:
        out.append(f"向下跳空缺口（今高 {_px(snap.high)}～昨低 {_px(snap.t1_low)} 未回補）")
    return out


def four_quadrant(snap: IntradaySnapshot, lv: T1Levels) -> IntradayWatch:
    """多空雙向四象限（含等號邊界、多關卡連續穿越）；關卡全取 T-1，現價只拿來比位置。"""
    p = snap.price
    tail = f"尾盤（{tail_cutoff_label(snap.market)} 前）" if snap.mode.mode == MODE_LIVE else "官方收盤落地"
    above = [t for t in lv.ladder if t[0] > p]
    below = sorted([t for t in lv.ladder if t[0] < p], reverse=True)
    w = IntradayWatch(scenario="")
    w.near_up = above[0] if above else None
    w.near_dn = below[0] if below else None
    for v, _ in lv.ladder:
        if lv.close < v <= p:
            w.marks[v] = "▲越過"
        elif p < v <= lv.close:
            w.marks[v] = "▼已破"
    dfn, inv, p0 = lv.defense, lv.inv, lv.pressure0
    dn_pct = lambda v: (p - v) / p * 100.0  # noqa: E731
    lines: List[str] = []
    up: List[Tuple[float, str]] = []
    dn: List[Tuple[float, str]] = []
    if lv.side == "bull":
        if inv and p <= inv:
            w.scenario = "S4"
            lines.append(f"警戒（最高級）：盤中已跌破結構失效線 {_px(inv)}（待收盤確認；若收盤無法站回，原結構正式失效停損）")
            lines.append(f"等等往上注意：{tail}能否站回失效線 {_px(inv)}")
            up = [(inv, "失效線")] if inv > p else []
            if below:
                dn = below[:1]
                lines.append(f"等等往下注意：下一支撐 {_nm(below[0][1])} {_px(below[0][0])}；收盤站不回失效線 → 停損")
            else:
                lines.append("等等往下注意：下方無既有支撐，收盤站不回失效線 → 停損")
        elif dfn and p < dfn:
            w.scenario = "S3"
            lines.append(f"警戒：盤中已跌破原防守 {_px(dfn)}（目前低於防守 -{(dfn - p) / dfn * 100:.1f}%，待收盤確認）")
            lines.append(f"等等往上注意：盯緊{tail}能否拉回站穩原防守 {_px(dfn)} 化解破線")
            up = [(dfn, lv.defense_name)]
            sup = [t for t in below if not inv or t[0] > inv][:1]
            parts = [f"{_nm(t[1])} {_px(t[0])}" for t in sup]
            if inv and inv < p:
                parts.append(f"失效線 {_px(inv)}")
            dn = sup + ([(inv, "失效線")] if inv and inv < p else [])
            lines.append(
                "等等往下注意：" + ("、".join(parts) if parts else "下方無既有支撐")
                + f"（若收盤仍站不回 {_px(dfn)}，依紀律減碼防守）"
            )
        elif p0 is None or p < p0[0]:
            pierced = bool(dfn) and snap.low < float(dfn) and p > float(dfn)
            if pierced:
                w.scenario = "S3"
                lines.append(
                    f"盤中曾破原防守 {_px(dfn)}（今低 {_px(snap.low)}）但已站回"
                    f"（{level_gap_pct(p, dfn):+.1f}%，換手測底中，待收盤確認）"
                )
                lines.append(f"等等往上注意：{tail}收盤是否守穩原防守 {_px(dfn)}")
                up = [(dfn, lv.defense_name)] if dfn and dfn > p else []
            else:
                w.scenario = "S1"
                eq = dfn is not None and _eq(p, dfn)
                lines.append(
                    "正常區間：" + (f"原防守 {_px(dfn)}" if dfn else "—") + " ～ "
                    + (f"原壓力 {_px(p0[0])}" if p0 else "上方無既有關卡")
                    + (f"；正在測試原防守 {_px(dfn)}" if eq else "")
                )
            if not pierced and p0:
                nxt = [t for t in above if t[0] > p0[0]][:1]
                up = [p0] + nxt
                lines.append(
                    f"等等往上注意：看能否帶量站上原壓力 {_px(p0[0])}"
                    + (f"（再上看下一關 {_px(nxt[0][0])}）" if nxt else "")
                )
            if not pierced and dfn:
                nxt_dn = [t for t in below if t[0] < dfn][:1]
                if dfn < p:
                    dn = [(dfn, lv.defense_name)] + nxt_dn
                else:
                    dn = nxt_dn
                lines.append(
                    f"等等往下注意：看原防守 {_px(dfn)} 能否守穩（若破先看{tail}能否站回"
                    + (f"，再下看下一支撐 {_px(nxt_dn[0][0])}）" if nxt_dn else "）")
                )
        else:
            w.scenario = "S2"
            crossed = [t for t in lv.ladder if lv.close < t[0] <= p]
            names = "、".join(_px(t[0]) for t in crossed) or _px(p0[0])
            lines.append(
                f"盤中已越過原壓力 {names}（待收盤確認，若收盤守穩則原壓力升級為新防守）"
            )
            if above:
                up = above[:1]
                lines.append(f"等等往上注意：下一關 {_nm(above[0][1])} {_px(above[0][0])}")
            else:
                top = max(lv.ladder)[0] if lv.ladder else p0[0]
                lines.append(f"已越過全數既有目標 {_px(top)}，進入創高／延伸觀察區，待收盤重算級別")
            back = crossed[-1] if crossed else p0
            dn = [back] if back[0] < p else []
            lines.append(
                f"等等往下注意：先看原壓力 {_px(back[0])} 回測不破"
                + (f"（再下 {_px(p0[0])}）" if abs(back[0] - p0[0]) > 1e-9 else "")
            )
    else:
        if inv and p >= inv:
            w.scenario = "B-UP"
            lines.append(f"盤中已站回空頭失效線 {_px(inv)}，化解試探（待收盤確認，若帶量站穩則空頭結構化解；非停損）")
            if above:
                up = above[:1]
                lines.append(f"等等往上注意：上方 {_nm(above[0][1])} {_px(above[0][0])}")
            else:
                lines.append("等等往上注意：上方已無既有空頭壓力，待收盤重算級別")
            dn = [(inv, "失效線")] if inv < p else []
            lines.append(f"等等往下注意：先看失效線 {_px(inv)} 回測不破（跌回 {_px(inv)} 下＝空頭結構續存）")
        elif dfn is None or p >= dfn:
            w.scenario = "B-RANGE"
            probe = [t for t in lv.ladder if lv.close < t[0] <= p and (not inv or t[0] < inv)]
            eq = dfn is not None and _eq(p, dfn)
            lines.append(
                "區間反彈遇壓：" + (f"原防守 {_px(dfn)}" if dfn else "—") + (f" ～ 空頭失效線 {_px(inv)}" if inv else "")
                + (f"；正在測試前低／頸線防守 {_px(dfn)}" if eq else "")
                + "（區間內波動，非停損訊號）"
            )
            if probe:
                lines.append(f"盤中試探壓力 {'、'.join(_nm(t[1]) + ' ' + _px(t[0]) for t in probe)}（待收盤確認）")
            first = [t for t in above if not inv or t[0] < inv][:1]
            up = first + ([(inv, "失效線")] if inv and inv > p else [])
            lines.append(
                "等等往上注意："
                + (f"先看 {_nm(first[0][1])} {_px(first[0][0])}，再看" if first else "盯")
                + (f"失效線 {_px(inv)}" if inv else "前高")
            )
            if dfn:
                dn = [(dfn, lv.defense_name)] if dfn < p else [t for t in below if t[0] < dfn][:1]
                lines.append(f"等等往下注意：原防守 {_px(dfn)}（收破依紀律減碼防守）")
        else:
            w.scenario = "B-DOWN"
            lines.append(
                f"盤中已跌破前低／頸線防守 {_px(dfn)}（空頭延續警戒，待收盤確認，依紀律減碼／停損）"
            )
            up = [(dfn, lv.defense_name)]
            lines.append(f"等等往上注意：{tail}能否站回 {_px(dfn)}")
            if below:
                dn = below[:1]
                lines.append(f"等等往下注意：下一道空頭等幅目標 {_nm(below[0][1])} {_px(below[0][0])}")
            else:
                lines.append("等等往下注意：下方無既有目標，收盤確認後重算")
    w.lines = lines
    w.up_watch = [t for t in up if t[0] > p]
    w.down_watch = [t for t in dn if t[0] < p]
    return w


def coord_lines(snap: IntradaySnapshot, w: IntradayWatch) -> List[str]:
    d = snap.today
    head = (
        f"報價時間 {d[4:6]}/{d[6:]} {snap.quote_ts}｜{snap.price_word} {_px_close(snap.price)}"
        f"（{snap.chg_pct:+.2f}%）｜今高 {_px(snap.high)}／今低 {_px(snap.low)}"
    )
    parts = []
    if w.near_up:
        parts.append(f"距上方最近有效關卡 {_px(w.near_up[0])} {level_up_pct(snap.price, w.near_up[0]):+.1f}%")
    if w.near_dn:
        parts.append(f"距下方最近有效防守 {_px(w.near_dn[0])} {level_gap_pct(snap.price, w.near_dn[0]):+.1f}%")
    touched = any(
        ("盤中已" in ln) or ln.startswith("警戒") or ("曾破" in ln) or ("站回" in ln)
        for ln in w.lines
    )
    if snap.mode.mode == MODE_LIVE and touched:
        stamp = f"⚡盤中即時觸價（即時執行風險控管）｜✅收盤實質確認仍以 {close_phrase(snap.market)} 為準，防假突破／假跌破"
    elif snap.mode.mode == MODE_LIVE:
        stamp = f"盤中未觸既有分界｜✅收盤實質確認（最終以 {close_phrase(snap.market)} 為準）"
    else:
        stamp = f"✅收盤實質確認（最終以 {close_phrase(snap.market)} 為準，防假突破／假跌破）"
    return [head, stamp] + (["｜".join(parts)] if parts else [])


def self_check(snap: IntradaySnapshot, w: IntradayWatch) -> List[str]:
    """盤中動態位階自檢：往上注意嚴格 > 現價、往下注意嚴格 < 現價；回空＝BAD 0。"""
    bad: List[str] = []
    for v, k in w.up_watch:
        if not v > snap.price:
            bad.append(f"往上注意 {k} {v} 未高於現價 {snap.price}")
    for v, k in w.down_watch:
        if not v < snap.price:
            bad.append(f"往下注意 {k} {v} 未低於現價 {snap.price}")
    if w.near_up and not w.near_up[0] > snap.price:
        bad.append("最近上方關卡未高於現價")
    if w.near_dn and not w.near_dn[0] < snap.price:
        bad.append("最近下方防守未低於現價")
    return bad


# ---------------------------------------------------------------- 抓取（單次）


def _norm_minute(bars: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for b in bars or []:
        try:
            out.append({"t": str(b["t"]), "o": float(b["o"]), "h": float(b["h"]), "l": float(b["l"]),
                        "c": float(b["c"]), "v": float(b.get("v") or 0)})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _clock_min(raw: str, fallback: int) -> int:
    m = re.search(r"(\d{1,2}):(\d{2})", str(raw or ""))
    return int(m.group(1)) * 60 + int(m.group(2)) if m else fallback


_LAST_REAL: Dict[Tuple[str, str], float] = {}
_LAST_REAL_LOCK = threading.Lock()


def snapshot_from_quote(
    rt: Dict[str, Any],
    *,
    symbol: str,
    market: str,
    mode: MarketMode,
    now: datetime,
    t1: Dict[str, float],
    bars60: Sequence[Dict[str, Any]] = (),
    bars30: Sequence[Dict[str, Any]] = (),
    disp_interval: int = 0,
    new_listing: bool = False,
    last_trade_1325: Optional[float] = None,
) -> IntradaySnapshot:
    """報價 dict → 凍結快照（量統一張、興櫃盤中用最後成交、尾盤試撮鎖 13:25 成交）。"""
    now = taipei(now)
    ref = float(rt.get("yesterday_close") or 0) or float(t1.get("close") or 0)
    avg = float(rt.get("avg_price") or 0) or None
    last = float(rt.get("last_price") or 0)
    price = float(rt.get("close") or 0)
    if market == MKT_EM and mode.mode == MODE_FROZEN and avg and avg > 0:
        price = float(avg)
    elif market == MKT_EM and last > 0:
        price = last
    sim = None
    real = float(rt.get("last_trade") or 0)
    mkey = (symbol, _ymd(now))
    if mode.auction:
        lock = float(last_trade_1325 or 0) or real or _LAST_REAL.get(mkey, 0.0)
        sim = float(rt.get("trial_price") or 0) or (price if price > 0 and lock > 0 and abs(price - lock) > 1e-9 else 0) or None
        if lock > 0:
            price = lock
    elif market != MKT_EM and price > 0:
        with _LAST_REAL_LOCK:
            if len(_LAST_REAL) > 4096:
                _LAST_REAL.clear()
            _LAST_REAL[mkey] = real if real > 0 else price
    halted = bool(rt.get("halted")) or price <= 0
    unit = "shares" if rt.get("volume_unit") == "shares" else "lots"
    cum = to_lots(rt.get("volume") or 0, unit)
    hi = float(rt.get("high") or 0) or price
    lo = float(rt.get("low") or 0) or price
    if halted:
        price = hi = lo = ref
    else:
        hi, lo = max(hi, price), min(lo, price)
    qmin = _clock_min(rt.get("update_time") or "", _mins(now))
    snap = IntradaySnapshot(
        symbol=symbol, name=str(rt.get("stock_name") or ""), market=market, mode=mode,
        today=_ymd(now), quote_ts=_hhmm(qmin), quote_min=qmin, price=price,
        open=float(rt.get("open") or 0) or price, high=hi, low=lo, cum_lots=cum, ref_price=ref,
        t1_close=float(t1.get("close") or 0), t1_high=float(t1.get("high") or 0), t1_low=float(t1.get("low") or 0),
        sim_price=sim, avg_price=avg, halted=halted,
        halt_note="盤中尚無成交／暫停交易" if halted else "",
        source=str(rt.get("source") or ""),
        bars60=tuple(_norm_minute(bars60)), bars30=tuple(_norm_minute(bars30)),
        disp_interval=int(disp_interval or 0), new_listing=new_listing, built_min=_mins(now),
    )
    return finalize_snapshot(snap)


def _t1_bar(db_path: str, sid: str, today: str) -> Dict[str, float]:
    import sqlite3

    for sql in (
        "SELECT replace(date,'-',''), close, high, low FROM daily_quotes WHERE stock_id=? AND replace(date,'-','')<? ORDER BY date DESC LIMIT 1",
        "SELECT replace(date,'-',''), close, high, low FROM emerging_quotes WHERE stock_id=? AND replace(date,'-','')<? ORDER BY date DESC LIMIT 1",
    ):
        try:
            conn = sqlite3.connect(db_path, timeout=10.0)
            try:
                row = conn.execute(sql, (sid, today)).fetchone()
            finally:
                conn.close()
        except Exception:
            row = None
        if row:
            return {"ymd": str(row[0]), "close": float(row[1] or 0), "high": float(row[2] or 0), "low": float(row[3] or 0)}
    return {}


def _daily_count(db_path: str, sid: str, today: str, cap: int) -> int:
    """T-1 以前官方日K根數（數到 cap 為止）；查不到回 -1（不當新上市）。"""
    import sqlite3

    best = -1
    for tbl in ("daily_quotes", "emerging_quotes"):
        try:
            conn = sqlite3.connect(db_path, timeout=10.0)
            try:
                n = conn.execute(
                    f"SELECT count(*) FROM (SELECT 1 FROM {tbl} WHERE stock_id=? AND replace(date,'-','')<? LIMIT ?)",
                    (sid, today, cap),
                ).fetchone()[0]
            finally:
                conn.close()
            best = max(best, int(n))
        except Exception:
            continue
    return best


def official_latest_ymd(db_path: str, sid: str) -> str:
    """官方日K最後一根（與高低卡同一把尺：只到庫內完整收盤日，盤中快照列不算落地）。"""
    try:
        from vol_zone_chart import load_official_ohlc

        df = load_official_ohlc(sid, db_path, 30)
        if df is None or df.empty:
            return ""
        return str(df["date"].iloc[-1]).replace("-", "")[:8]
    except Exception:
        return ""


def fallback_notice(db_path: str, sid: str) -> str:
    d = official_latest_ymd(db_path, sid)
    tag = f"{d[4:6]}/{d[6:]}" if len(d) == 8 else "最近"
    return f"即時報價暫時無法取得，以下為 {tag} 官方收盤基準"


def index_traded_today(now: datetime) -> Optional[bool]:
    """加權指數今日有成交＝True；回的日期不是今天＝False；抓不到＝None（不強判休市）。"""
    try:
        from live_quote import fetch_mis_index_quote

        q = fetch_mis_index_quote(require_session=False)
    except Exception:
        return None
    if not q:
        return None
    day = str(q.get("date") or "")
    if len(day) == 8:
        return day == _ymd(taipei(now)) and float(q.get("volume") or 0) > 0
    return None


_MINUTE_RANGES = {"60": ("1mo", "5d"), "15": ("5d", "1d")}


def recent_minutes(sid: str, db_path: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """庫內舊分K ∪ Yahoo 短區間新柱（60 分 1 個月、15 分 5 天，兩路並行）；新柱回存庫。"""
    from concurrent.futures import ThreadPoolExecutor

    from kline_hop import _download_yahoo_minutes, load_minute_bars, merge_minute_bars, save_minute_bars

    def one(iv: str) -> List[Dict[str, Any]]:
        stored = load_minute_bars(sid, iv, db_path) if db_path else []
        try:
            remote = _download_yahoo_minutes(sid, iv, db_path, ranges=_MINUTE_RANGES[iv])
        except Exception:
            remote = []
        if db_path and remote:
            try:
                save_minute_bars(sid, iv, remote, db_path)
            except Exception:
                pass
        return merge_minute_bars(stored, remote)

    with ThreadPoolExecutor(max_workers=2) as ex:
        f60, f15 = ex.submit(one, "60"), ex.submit(one, "15")
        return f60.result(), f15.result()


def build_snapshot(
    sid: str,
    db_path: str,
    *,
    now: Optional[datetime] = None,
    emerging: bool = False,
    rt: Optional[Dict[str, Any]] = None,
    fetch_quote: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
    fetch_minutes: Optional[Callable[[str], List[Dict[str, Any]]]] = None,
    index_traded: Optional[bool] = None,
    disp_interval: int = 0,
    use_cache: Optional[bool] = None,
) -> Tuple[MarketMode, Optional[IntradaySnapshot]]:
    """單次查詢唯一抓取入口：回 (模式, 快照)。模式 C 回 (mode, None)；A／B 抓不到報價也回 None（呼叫端降級）。"""
    now = taipei(now)
    market = MKT_EM if emerging else MKT_TW
    if index_traded is None and _mins(now) >= _HALT_CHECK:
        index_traded = index_traded_today(now)
    mode = market_mode(now, market, index_traded=index_traded, official_ymd=official_latest_ymd(db_path, sid))
    if not mode.live:
        return mode, None

    def _build() -> Optional[IntradaySnapshot]:
        q = rt
        if q is None and fetch_quote is not None:
            q = fetch_quote()
        elif q is None:
            try:
                from live_quote import fetch_emerging_live_quote, fetch_mis_quote

                q = fetch_emerging_live_quote(sid, db_path, now=now) if emerging else fetch_mis_quote(sid)
            except Exception:
                q = None
        if not q or float(q.get("close") or 0) <= 0 and not q.get("halted"):
            return None
        t1 = _t1_bar(db_path, sid, _ymd(now))
        n_daily = _daily_count(db_path, sid, _ymd(now), 5)
        b60: List[Dict[str, Any]] = []
        b30: List[Dict[str, Any]] = []
        try:
            if fetch_minutes is not None:
                b60, b15 = fetch_minutes("60"), fetch_minutes("15")
            else:
                b60, b15 = recent_minutes(sid, db_path)
            b30 = bars30_from_15(b15)
        except Exception:
            pass
        from wave_confirm_60m import clean_60m

        lo_ymd = (now - timedelta(days=40)).strftime("%Y%m%d")
        b60 = clean_60m([b for b in _norm_minute(b60) if str(b["t"])[:8] >= lo_ymd])
        b30 = clean_60m([b for b in b30 if str(b["t"])[:8] >= lo_ymd])
        return snapshot_from_quote(
            q, symbol=sid, market=market, mode=mode, now=now, t1=t1,
            bars60=b60[-60:], bars30=b30[-60:], disp_interval=disp_interval,
            new_listing=0 <= n_daily < 5,
        )

    if use_cache is None:
        use_cache = rt is None and fetch_quote is None
    if not use_cache:
        return mode, _build()
    return mode, SNAPSHOT_CACHE.get_or_build(sid, mode.mode, _build)
