# -*- coding: utf-8 -*-
"""資金輪動熱力圖。盤中法人欄維持前一交易日。休市時背景執行緒不開 sqlite。"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

from market_board import past_freeze, profile_for

_TZ = ZoneInfo("Asia/Taipei")
_TTL_SEC = 10.0
_cache: Dict[str, tuple] = {}
_flight: Dict[str, threading.Lock] = {}
_guard = threading.Lock()

TABS = ("全部", "電子上游", "中游", "下游", "傳產", "金融", "軟體")
_FIN = ("金融", "金控", "銀行", "保險", "證券", "票券")
_SOFT = ("軟體", "資訊服務", "雲端")


def turnover_yi(lots: float, close: float) -> float:
    """張 × 收盤 × 1000 / 1e8 = 億元。"""
    return float(lots or 0) * float(close or 0) * 1000.0 / 1e8


_LISTED_LIMIT = 0.10


def session_return(
    close: float,
    prev_close: float,
    official_pct: Optional[float],
    *,
    listed: bool = True,
    exempt: bool = False,
) -> Optional[float]:
    """一日漲跌。有官方漲跌幅就用官方，否則只用前一個交易日收盤。

    上市櫃非新股前五日、非除權息，不得超出 ±10%。
    """
    ret: Optional[float] = None
    if official_pct is not None:
        try:
            raw = float(official_pct)
        except (TypeError, ValueError):
            raw = float("nan")
        if raw == raw:
            ret = raw / 100.0
    if ret is None and close > 0 and prev_close > 0:
        ret = float(close) / float(prev_close) - 1.0
    if ret is None:
        return None
    if listed and not exempt:
        ret = max(-_LISTED_LIMIT, min(_LISTED_LIMIT, ret))
    return ret


def chip_badge(three_net: float, three_delta: float, foreign_net: float, trust_net: float) -> str:
    foreign = float(foreign_net or 0)
    trust = float(trust_net or 0)
    net = float(three_net or 0)
    delta = float(three_delta or 0)
    prev = net - delta
    if foreign * trust < 0:
        return "土洋對作"
    if net > 0 and prev <= 0:
        return "由賣轉買"
    if net > 0 and delta > 0:
        return "持續加碼"
    return "買氣降溫"


def divergence_tag(net_yi: float, ret_5d: float) -> str:
    """三大法人合計淨額（億元）大於 0 且族群下跌，才是法人逆勢吸籌。淨流出不准掛這句。"""
    if float(net_yi) > 0 and float(ret_5d) < 0:
        return "法人逆勢吸籌"
    if float(ret_5d) > 0 and float(net_yi) < 0:
        return "拉高調節"
    return ""


def stock_bucket(industry: str = "", chain: str = "", theme: str = "") -> str:
    text = " ".join(x for x in (industry, chain, theme) if x)
    if "電子上游" in text or ("上游" in text and "電子" in text):
        return "電子上游"
    if "電子中游" in text or "中游" in text:
        return "中游"
    if "電子下游" in text or "下游" in text:
        return "下游"
    if any(key in text for key in _FIN):
        return "金融"
    if any(key in text for key in _SOFT):
        return "軟體"
    return "傳產"


def poll_interval_ms(profile: Any, now: datetime, *, kind: str = "quote") -> int:
    """0 代表停。上市 13:35 停報價；興櫃 15:05 以前不停。熱力圖到 15:05。"""
    clock = _taipei(now)
    if kind == "heatmap":
        if heatmap_thread_asleep(clock):
            return 0
    elif past_freeze(profile, clock):
        return 0
    mins = clock.hour * 60 + clock.minute
    open_m, half, pm, pm_half = 9 * 60, 9 * 60 + 30, 13 * 60, 13 * 60 + 30
    if (open_m <= mins < half) or (pm <= mins < pm_half):
        return 5000
    if half <= mins < pm:
        return 30000 if kind == "heatmap" else 11000
    if mins < open_m:
        return 0 if kind == "heatmap" else 30000
    return 30000 if kind == "heatmap" else 11000


def heatmap_thread_asleep(now: Optional[datetime] = None) -> bool:
    """休市、週末、09:00 前、15:05 後：背景完全睡眠，不准碰 sqlite。"""
    clock = _taipei(now or datetime.now(_TZ))
    if clock.weekday() >= 5:
        return True
    mins = clock.hour * 60 + clock.minute
    if mins < 9 * 60 or mins >= 15 * 60 + 5:
        return True
    return False


def _taipei(now: datetime) -> datetime:
    if now.tzinfo is None:
        return now.replace(tzinfo=_TZ)
    return now.astimezone(_TZ)


def _ymd(raw: Any) -> str:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return digits[:8] if len(digits) >= 8 else ""


def apply_tab(rows: Sequence[Dict[str, Any]], tab: str) -> List[Dict[str, Any]]:
    if not tab or tab == "全部":
        return list(rows)
    return [row for row in rows if row.get("bucket") == tab]


def aggregate(stocks: Sequence[Dict[str, Any]], *, mode: str = "official") -> List[Dict[str, Any]]:
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for stock in stocks:
        if mode == "star":
            key = str(stock.get("theme") or stock.get("chain") or stock.get("industry") or "未分類")
        else:
            key = str(stock.get("industry") or "未分類")
        groups.setdefault(key, []).append(stock)
    out = []
    for key, members in groups.items():
        three = sum(float(m.get("three_net") or 0) for m in members)
        delta = sum(float(m.get("three_delta") or 0) for m in members)
        foreign = sum(float(m.get("foreign_net") or 0) for m in members)
        trust = sum(float(m.get("trust_net") or 0) for m in members)
        five = sum(float(m.get("five_net") or 0) for m in members)
        rets = [float(m["ret5"]) for m in members if m.get("ret5") is not None]
        ret = sum(rets) / len(rets) if rets else 0.0
        top = sorted(members, key=lambda m: float(m.get("turnover_yi") or 0), reverse=True)[:5]
        chain = str(members[0].get("chain") or "")
        theme = str(members[0].get("theme") or "")
        out.append({
            "name": key,
            "mode": "star" if mode == "star" else "official",
            "bucket": stock_bucket(key, chain, theme),
            "turnover_yi": sum(float(m.get("turnover_yi") or 0) for m in members),
            "three_net": three,
            "three_delta": delta,
            "foreign_net": foreign,
            "trust_net": trust,
            "badge": chip_badge(three, delta, foreign, trust),
            "ret_avg": ret,
            "divergence": divergence_tag(
                sum(float(m.get("three_net_yi") or 0) for m in members), ret,
            ),
            "top5": [
                {
                    "stock_id": m.get("stock_id"),
                    "name": m.get("name") or m.get("stock_id"),
                    "turnover_yi": m.get("turnover_yi"),
                    "close": m.get("close"),
                    "ret5": m.get("ret5"),
                }
                for m in top
            ],
            "three_net_yi": sum(float(m.get("three_net_yi") or 0) for m in members),
        })
    out.sort(key=lambda row: float(row["turnover_yi"]), reverse=True)
    return out


def cached_heatmap(key: str, fetch: Callable[[], Dict[str, Any]], *, now: Optional[float] = None) -> Dict[str, Any]:
    """10 秒單飛。同一把鑰匙同時只打一次庫。"""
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


def clear_heatmap_cache() -> None:
    with _guard:
        _cache.clear()


class HeatmapPump:
    """休市 step 不開檔、不連線。"""

    def __init__(self) -> None:
        self.sqlite_opens = 0
        self.asleep = True

    def step(self, now: datetime, db_path: str) -> Optional[Dict[str, Any]]:
        if heatmap_thread_asleep(now):
            self.asleep = True
            return None
        self.asleep = False
        self.sqlite_opens += 1
        return build_heatmap(db_path, now=now)


def _full_market_days(conn: Any, today: str) -> set:
    """只有少數代號的補檔日不當全市場。測試庫每天都很少時，仍用當天。"""
    try:
        rows = conn.execute(
            """
            SELECT replace(date, '-', ''),
                   SUM(CASE WHEN IFNULL(volume, 0) > 0 THEN 1 ELSE 0 END)
            FROM daily_quotes
            WHERE replace(date, '-', '') <= ?
            GROUP BY 1
            """,
            (today,),
        ).fetchall()
    except Exception:
        return set()
    counts = [(str(row[0]), int(row[1] or 0)) for row in rows if row[0]]
    if not counts:
        return set()
    peak = max(n for _, n in counts)
    floor = max(1, int(peak * 0.4))
    return {day for day, n in counts if n >= floor}


def _table(conn: Any, name: str) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone())


def _load_rows(db_path: str, now: datetime):
    from valuation_river import ro_connect

    clock = _taipei(now)
    today = clock.strftime("%Y%m%d")
    in_session = not heatmap_thread_asleep(clock)
    with ro_connect(db_path) as conn:
        if not _table(conn, "daily_quotes"):
            return [], ""
        raw_dates = [
            _ymd(r[0]) for r in conn.execute("SELECT DISTINCT date FROM daily_quotes")
        ]
        dates = sorted({d for d in raw_dates if d and d <= today})
        full = _full_market_days(conn, today)
        if full:
            dates = [d for d in dates if d in full]
        if in_session:
            chip_dates = [d for d in dates if d < today]
        else:
            chip_dates = dates
        chip_dates = chip_dates[-5:]
        if not chip_dates and not dates:
            return [], ""
        price_dates = []
        if in_session and today in dates:
            price_dates.append(today)
        if chip_dates:
            price_dates.append(chip_dates[-1])
        wanted = sorted(set(chip_dates + price_dates))
        if not wanted:
            return [], ""
        universe: Dict[str, Dict[str, str]] = {}
        if _table(conn, "stock_universe"):
            for row in conn.execute(
                "SELECT stock_id, stock_name, market_type, industry FROM stock_universe"
            ):
                universe[str(row[0])] = {
                    "name": str(row[1] or ""),
                    "market": str(row[2] or ""),
                    "industry": str(row[3] or ""),
                }
        fine: Dict[str, Dict[str, str]] = {}
        if _table(conn, "stock_fine"):
            for row in conn.execute("SELECT stock_id, chain, theme FROM stock_fine"):
                fine[str(row[0])] = {"chain": str(row[1] or ""), "theme": str(row[2] or "")}
        elif _table(conn, "stock_fine_industry"):
            for row in conn.execute("SELECT stock_id, chain FROM stock_fine_industry"):
                chain = str(row[1] or "")
                fine[str(row[0])] = {"chain": chain, "theme": chain}
        marks = ",".join("?" for _ in wanted)
        quote_cols = {str(row[1]) for row in conn.execute("PRAGMA table_info(daily_quotes)")}
        pct_sql = ", pct_change" if "pct_change" in quote_cols else ""
        quotes: Dict[tuple, Dict[str, float]] = {}
        for row in conn.execute(
            f"""
            SELECT date, stock_id, close, volume, foreign_net, trust_net, dealer_net{pct_sql}
            FROM daily_quotes WHERE replace(date, '-', '') IN ({marks})
            """,
            tuple(wanted),
        ):
            day = _ymd(row[0])
            slot = {
                "close": float(row[2] or 0),
                "volume": float(row[3] or 0),
                "foreign": float(row[4] or 0),
                "trust": float(row[5] or 0),
                "dealer": float(row[6] or 0),
            }
            if pct_sql:
                try:
                    slot["pct"] = float(row[7]) if row[7] is not None else None
                except (TypeError, ValueError):
                    slot["pct"] = None
            quotes[(day, str(row[1]))] = slot
        chip_day = chip_dates[-1] if chip_dates else ""
        price_day = today if (in_session and any(d == today for d, _s in quotes)) else chip_day
        exempt_ids = set()
        if _table(conn, "ex_rights") and price_day:
            try:
                for row in conn.execute(
                    "SELECT stock_id FROM ex_rights WHERE replace(ex_date, '-', '')=?",
                    (price_day,),
                ):
                    exempt_ids.add(str(row[0]))
            except Exception:
                exempt_ids = set()
        emerging_px: Dict[tuple, float] = {}
        if _table(conn, "emerging_quotes"):
            for row in conn.execute(
                f"""
                SELECT date, stock_id, avg_price, close, volume
                FROM emerging_quotes WHERE replace(date, '-', '') IN ({marks})
                """,
                tuple(wanted),
            ):
                day = _ymd(row[0])
                px = float(row[2] or 0) or float(row[3] or 0)
                emerging_px[(day, str(row[1]))] = px
                slot = quotes.setdefault((day, str(row[1])), {
                    "close": 0.0, "volume": float(row[4] or 0),
                    "foreign": 0.0, "trust": 0.0, "dealer": 0.0,
                })
                slot["em_px"] = px
                if not slot["volume"]:
                    slot["volume"] = float(row[4] or 0)
    prev_chip = chip_dates[-2] if len(chip_dates) > 1 else ""
    sids = sorted({sid for day, sid in quotes if day in set(chip_dates + [price_day])})
    stocks = []
    for sid in sids:
        meta = universe.get(sid, {})
        chain = fine.get(sid, {}).get("chain", "")
        theme = fine.get(sid, {}).get("theme", "")
        industry = meta.get("industry") or "未分類"
        chip = quotes.get((chip_day, sid), {})
        prev = quotes.get((prev_chip, sid), {}) if prev_chip else {}
        price_row = quotes.get((price_day, sid), {}) or chip
        net = float(chip.get("foreign") or 0) + float(chip.get("trust") or 0) + float(chip.get("dealer") or 0)
        prev_net = float(prev.get("foreign") or 0) + float(prev.get("trust") or 0) + float(prev.get("dealer") or 0)
        five_net = 0.0
        for day in chip_dates:
            bar = quotes.get((day, sid), {})
            five_net += float(bar.get("foreign") or 0) + float(bar.get("trust") or 0) + float(bar.get("dealer") or 0)
        market = str(meta.get("market") or "")
        emerging = market.upper() in {"EM", "EMG", "EMERGING", "ROTC"} or "興櫃" in market
        px = float(price_row.get("em_px") or 0) if emerging else 0.0
        if px <= 0:
            px = float(price_row.get("close") or chip.get("close") or 0)
        prev_px = float(prev.get("close") or 0)
        official = price_row.get("pct")
        if official is None:
            official = chip.get("pct") if price_day == chip_day else None
        ret = session_return(
            px, prev_px, official, listed=not emerging, exempt=sid in exempt_ids,
        )
        lots = float(price_row.get("volume") or 0)
        stocks.append({
            "chips_as_of": chip_day,
            "stock_id": sid,
            "name": meta.get("name") or sid,
            "industry": industry,
            "chain": chain,
            "theme": theme,
            "bucket": stock_bucket(industry, chain, theme),
            "close": px,
            "turnover_yi": turnover_yi(lots, px),
            "three_net": net,
            "three_net_yi": turnover_yi(net, px),
            "three_delta": net - prev_net,
            "foreign_net": float(chip.get("foreign") or 0),
            "trust_net": float(chip.get("trust") or 0),
            "five_net": five_net,
            "ret5": ret,
        })
    return stocks, (chip_dates[-1] if chip_dates else "")


def build_heatmap(
    db_path: str,
    *,
    now: Optional[datetime] = None,
    mode: str = "official",
    tab: str = "全部",
) -> Dict[str, Any]:
    clock = _taipei(now or datetime.now(_TZ))
    stocks, chips_as_of = _load_rows(db_path, clock)
    rows = apply_tab(aggregate(stocks, mode=mode), tab)
    return {
        "mode": "star" if mode == "star" else "official",
        "tab": tab if tab in TABS else "全部",
        "tabs": list(TABS),
        "rows": rows,
        "as_of": clock.strftime("%Y%m%d"),
        "chips_as_of": chips_as_of,
        "in_session": not heatmap_thread_asleep(clock),
        "chips_prior_day": not heatmap_thread_asleep(clock),
        "inference": "滾動推論，非買訊",
    }


def listed_profile() -> Any:
    return profile_for("上市")


def emerging_profile() -> Any:
    return profile_for("興櫃")
