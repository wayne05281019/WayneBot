"""盤中即時：證交所 MIS。不寫回 sqlite，只合併進記憶體內的日 K。"""
from __future__ import annotations

import logging
import math
import os
import sqlite3
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, time as dt_time
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import pandas as pd
import requests

from config import taipei_now, taipei_today_str

logger = logging.getLogger("WayneBot.LiveQuote")

_SESSION = requests.Session()
_QUOTE_LOCK = threading.Lock()
_QUOTE_CACHE: OrderedDict[Tuple[str, str], Tuple[float, Optional[Dict[str, Any]]]] = OrderedDict()
_QUOTE_MAX_KEYS = 256
_QUOTE_TTL_SEC = 20.0
_MIS_TIMEOUT = float(os.getenv("WAYNE_MIS_TIMEOUT", "3.0"))
_MIS_CONNECT_TIMEOUT = float(os.getenv("WAYNE_MIS_CONNECT_TIMEOUT", "1.5"))
_SESSION.headers.update(
    {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        "Referer": "https://mis.twse.com.tw/stock/index.jsp",
    }
)


def _num(val, default: float = 0.0) -> float:
    s = str(val or "").replace(",", "").replace("+", "").strip()
    if s in ("", "-", "--", "N/A", "null", "None"):
        return default
    try:
        return float(s)
    except ValueError:
        return default


def _first_book(side: str) -> float:
    """五檔第一口有效價。漲停時買盤常是 0.0000_7150_…，不可拿第一個 0。"""
    for part in str(side or "").split("_"):
        n = _num(part)
        if n > 0:
            return n
    return 0.0


_ETF_TICKS = ((50.0, 0.01),)


def tw_tick_size(price: float, *, etf: bool = False) -> float:
    """台股升降單位：股票走共用六段；ETF 50 元以下 0.01、以上 0.05。"""
    if not etf:
        from wave_price_basis import tw_tick_size as _stock_tick

        return _stock_tick(price)
    p = float(price or 0)
    for bound, tick in _ETF_TICKS:
        if p < bound:
            return tick
    return 0.05


def snap_tw_tick(price: float, *, etf: bool = False) -> float:
    """對齊最近合法檔位；本來就合法的價不變。"""
    p = float(price or 0)
    if p <= 0:
        return 0.0
    tick = tw_tick_size(p, etf=etf)
    return round(math.floor(p / tick + 0.5 + 1e-9) * tick, 2)


# MIS z 偶爾回 '-'（只有委託更新）：記住同一交易日最後一筆有效成交價，下一輪沿用。
_LAST_TRADE: OrderedDict[Tuple[str, str], float] = OrderedDict()
# 上限須遠大於全市場檔數：同一交易日的鍵被淘汰會讓空 z 失去沿用價。
_LAST_TRADE_MAX_KEYS = 8192
_LAST_TRADE_LOCK = threading.Lock()


def _valid_two_sided_book(b1: float, a1: float) -> bool:
    """有效雙邊五檔：兩邊都有價、買≤賣、價差 ≤5%（避開漲跌停單邊或異常試撮寬價差）。"""
    return b1 > 0 and a1 > 0 and b1 <= a1 and (a1 - b1) / b1 <= 0.05


def _last_price_pack(item: dict, yesterday: float) -> Tuple[float, str, float, float]:
    """回傳 (價, price_source, bid1, ask1)。z 凍僵／空值時用五檔中價覆寫過期 prev，單邊鎖死不除以 2。"""
    sid = str(item.get("c") or "").strip()
    key = (sid, str(item.get("d") or "").strip())
    etf = sid.startswith("00")
    z = _num(item.get("z"))
    b1 = _first_book(item.get("b"))
    a1 = _first_book(item.get("a"))
    two = _valid_two_sided_book(b1, a1)
    with _LAST_TRADE_LOCK:
        prev = _LAST_TRADE.get(key, 0.0) if sid else 0.0
        if sid and key in _LAST_TRADE:
            _LAST_TRADE.move_to_end(key)

    def store(px: float) -> float:
        if sid and px > 0:
            with _LAST_TRADE_LOCK:
                _LAST_TRADE[key] = px
                _LAST_TRADE.move_to_end(key)
                while len(_LAST_TRADE) > _LAST_TRADE_MAX_KEYS:
                    _LAST_TRADE.popitem(last=False)
        return px

    if z > 0:
        if (not two) or (b1 * 0.99 <= z <= a1 * 1.01):
            return store(snap_tw_tick(z, etf=etf)), "mis_z", b1, a1
        px = store(snap_tw_tick((b1 + a1) / 2.0, etf=etf))
        return px, "book_mid_override", b1, a1

    if two:
        if prev > 0 and b1 <= prev <= a1:
            return snap_tw_tick(prev, etf=etf), "prev_in_spread", b1, a1
        px = store(snap_tw_tick((b1 + a1) / 2.0, etf=etf))
        return px, "book_mid", b1, a1

    if b1 > 0 or a1 > 0:
        px = store(snap_tw_tick(b1 if b1 > 0 else a1, etf=etf))
        return px, "book_single", b1, a1
    if prev > 0:
        return snap_tw_tick(prev, etf=etf), "prev_in_spread", b1, a1
    y = _num(yesterday)
    if y > 0:
        return snap_tw_tick(y, etf=etf), "yesterday", b1, a1
    return 0.0, "yesterday", b1, a1


def _last_price(item: dict, yesterday: float) -> float:
    """z 與五檔交叉校驗後的現價；空 z／滯後 z 不再鎖死過期 prev。"""
    return _last_price_pack(item, yesterday)[0]


_OTC_MARKETS = {"TWO", "OTC", "TPEX", "ROCO", "ROCC", "上櫃"}
_EMERGING_MARKETS = {"EM", "EMERGING", "ESB", "興櫃"}

# 櫃買興櫃當日行情。盤中官方表是 emerging/latest（頁面寫每分鐘更新）；
# OpenAPI tpex_esb_latest_statistics 多半要等收盤後才換成今日，盤中仍是昨收。
_TPEX_ESB_URL = "https://www.tpex.org.tw/openapi/v1/tpex_esb_latest_statistics"
_TPEX_ESB_LIVE_URL = "https://www.tpex.org.tw/www/zh-tw/emerging/latest"
_TPEX_ESB_LOCK = threading.Lock()
_TPEX_ESB_CACHE: Tuple[float, Dict[str, Dict[str, Any]]] = (0.0, {})
_TPEX_ESB_LIVE_LOCK = threading.Lock()
_TPEX_ESB_LIVE_CACHE: Dict[str, Any] = {"ts": 0.0, "as_of": "", "clock": "", "rows": {}}
_TPEX_ESB_TTL_SEC = 20.0


def is_emerging_market(market: str = "", *, db_hit: Optional[Dict[str, Any]] = None) -> bool:
    """查股／報價用：市場碼或 lookup hit 是否興櫃。MIS 不含興櫃頻道。"""
    m = str(market or "").strip().upper()
    if m in _EMERGING_MARKETS or m == "興櫃":
        return True
    if db_hit:
        try:
            from wayne_db import listing_is_emerging

            if listing_is_emerging(db_hit):
                return True
        except Exception:
            hm = str(db_hit.get("market") or "").strip().upper()
            if hm in _EMERGING_MARKETS or hm == "興櫃":
                return True
    return False


def mis_ex_ch(stock_id: str, market: str = "") -> str:
    """證交所 MIS 頻道：上市 tse_2330.tw、上櫃 otc_3078.tw。後綴是 .tw，不是 Yahoo 的 .TWO。"""
    sid = str(stock_id).strip()
    if str(market or "").upper() in _OTC_MARKETS:
        return f"otc_{sid}.tw"
    return f"tse_{sid}.tw"


def _channels(stock_id: str, market: str = "") -> list:
    sid = str(stock_id).strip()
    tse, otc = f"tse_{sid}.tw", f"otc_{sid}.tw"
    if str(market or "").upper() in _OTC_MARKETS:
        return [otc, tse]
    return [tse, otc]


def _last_positive(series) -> float:
    if not series:
        return 0.0
    for v in reversed(series):
        n = _num(v)
        if n > 0:
            return n
    return 0.0


def _aligned_last_ohlc(opens, highs, lows, closes) -> tuple[float, float, float, float]:
    """同一根日 K 的開高低收；不要各欄自己倒數以免開盤價落到昨天。"""
    n = max(len(opens or []), len(highs or []), len(lows or []), len(closes or []))
    for i in range(n - 1, -1, -1):
        o = _num(opens[i]) if i < len(opens or []) else 0.0
        h = _num(highs[i]) if i < len(highs or []) else 0.0
        l = _num(lows[i]) if i < len(lows or []) else 0.0
        c = _num(closes[i]) if i < len(closes or []) else 0.0
        if o > 0 or h > 0 or l > 0 or c > 0:
            return o, h, l, c
    return 0.0, 0.0, 0.0, 0.0


def _norm_date(val) -> str:
    return str(val or "").replace("-", "").strip()


def is_live_merge_window(now=None) -> bool:
    """08:50～16:30 台灣時間、週一～五：庫還沒今天官方收盤時，用 MIS／Yahoo 合併今日 K（不寫回 sqlite）。

    結束點對齊 16:30 融合，避免 16:00～16:30 既沒即時列、庫也還沒今天。
    """
    now = now or taipei_now()
    if now.weekday() >= 5:
        return False
    from trading_calendar import is_tw_open_calendar_day

    today = now.strftime("%Y%m%d")
    if not is_tw_open_calendar_day(today):
        return False
    t = now.time()
    return dt_time(8, 50) <= t < dt_time(16, 30)


def calc_vol_rank_120(
    volumes: Sequence[Union[int, float]],
    window: int = 120,
    *,
    closes: Sequence[Union[int, float]] | None = None,
) -> int:
    """這檔自己近 window 根成交量排名：1＝區間內最大量。"""
    from decision_card_signals import calc_volume_rank

    return calc_volume_rank(volumes, window, closes=closes)


def live_vol_rank_120_batch(
    db_path: str,
    code_volumes: Dict[str, Union[int, float]],
    window: int = 120,
) -> Dict[str, int]:
    """多檔一次查歷史量，避免當沖複核逐檔開連線。"""
    if not code_volumes:
        return {}
    codes = [str(c).strip() for c in code_volumes if str(c).strip()]
    if not codes:
        return {}
    today = taipei_today_str()
    limit = window + 2
    conn = sqlite3.connect(db_path)
    try:
        placeholders = ",".join("?" * len(codes))
        rows = conn.execute(
            f"""
            SELECT stock_id, date, volume FROM daily_quotes
            WHERE stock_id IN ({placeholders})
            ORDER BY stock_id, date DESC
            """,
            codes,
        ).fetchall()
    finally:
        conn.close()
    by_code: Dict[str, List[float]] = {c: [] for c in codes}
    counts: Dict[str, int] = {c: 0 for c in codes}
    for sid, d, v in rows:
        code = str(sid)
        if code not in by_code:
            continue
        if counts[code] >= limit:
            continue
        counts[code] += 1
        if _norm_date(d) >= today:
            continue
        by_code[code].append(float(v or 0))
    out: Dict[str, int] = {}
    for code, live_vol in code_volumes.items():
        sid = str(code).strip()
        if not sid:
            continue
        vols = list(reversed(by_code.get(sid) or []))
        vols.append(float(live_vol or 0))
        if len(vols) > window:
            vols = vols[-window:]
        out[sid] = calc_vol_rank_120(vols, window)
    return out


def live_vol_rank_120(
    db_path: str,
    stock_id: str,
    live_volume: Union[int, float],
    window: int = 120,
) -> int:
    """用庫裡歷史量 + MIS 此刻累積張數，算盤中 120 日量排名。"""
    sid = str(stock_id).strip()
    if not sid:
        return 99
    today = taipei_today_str()
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT date, volume FROM daily_quotes
            WHERE stock_id = ?
            ORDER BY date DESC
            LIMIT ?
            """,
            (sid, window + 2),
        ).fetchall()
    finally:
        conn.close()
    vols: List[float] = []
    for d, v in reversed(rows):
        if _norm_date(d) >= today:
            continue
        vols.append(float(v or 0))
    vols.append(float(live_volume or 0))
    if len(vols) > window:
        vols = vols[-window:]
    return calc_vol_rank_120(vols, window)


def board_session_label(update_time: str, *, emerging: bool = False) -> str:
    """報價時間戳：上市櫃 13:30 收；興櫃 15:00 收。停在收盤鐘點＝收盤價。"""
    t = str(update_time or "").strip().replace("：", ":")
    if not t:
        return "盤中"
    parts = t.split(":")
    try:
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 else 0
    except (TypeError, ValueError):
        return "盤中"
    end = (15, 0) if emerging else (13, 30)
    if (hour, minute) >= end or hour < 9:
        return "收盤"
    return "盤中"


def mis_session_label(update_time: str) -> str:
    """上市櫃現股 13:30 收。MIS 停在 13:30:00 就是收盤價，不要再寫盤中。"""
    return board_session_label(update_time, emerging=False)


def format_mis_clock_line(update_time: str) -> str:
    t = str(update_time or "").strip()
    if not t:
        return ""
    return f"{mis_session_label(t)}　{t}　證交所即時"


def format_quote_clock_line(
    update_time: str,
    *,
    source: str = "",
    emerging: bool = False,
) -> str:
    """查股現價列時鐘：證交所 MIS／櫃買興櫃 OpenAPI／奇摩備援。"""
    t = str(update_time or "").strip()
    if not t:
        return ""
    label = board_session_label(t, emerging=emerging)
    src = str(source or "").strip().lower()
    if src in ("tpex_esb", "tpex_esb_openapi", "tpex_esb_live", "emerging"):
        return f"{label}　{t}　櫃買興櫃"
    if src == "yahoo":
        if emerging:
            return f"{label}　{t}　奇摩（興櫃）"
        return f"收盤　{t}　奇摩（16:30 融合後以官方庫為準）"
    if emerging:
        return f"{label}　{t}　興櫃即時"
    return f"{label}　{t}　證交所即時"


def live_clock_suffix(is_live: bool, update_time: str = "", *, emerging: bool = False) -> str:
    """決策卡／介紹圖日期旁：盤中 HH:MM 或該板收盤鐘點。"""
    if not is_live:
        return ""
    t = str(update_time or "").strip()
    label = board_session_label(t, emerging=emerging)
    clock = t[:5] if len(t) >= 5 else t
    if clock:
        return f" {label} {clock}"
    return f" {label}"


def mis_volume_sheets(raw_v) -> int:
    """MIS 累積成交量：證交所欄位為張（與 daily_quotes.volume 一致）。"""
    return int(_num(raw_v, 0))


def yahoo_volume_to_lots(raw_v) -> int:
    """Yahoo 台股成交量是股；畫面／庫內一律張。不到 1 張當 0，不要把 600 股寫成 600 張。"""
    n = int(_num(raw_v, 0))
    if n < 0:
        return 0
    return n // 1000


def sanitize_ohlc(open_, high, low, close) -> Tuple[float, float, float, float]:
    """保證 open／close 落在 [low, high]。MIS 偶發 Op>Hi（如 5590／5515）。"""
    c = float(close or 0)
    o = float(open_ or 0) or c
    h = float(high or 0) or c
    l = float(low or 0) or c
    if c > 0:
        h = max(o, h, c)
        lows = [x for x in (o, l, c) if x > 0]
        if lows:
            l = min(lows)
    return o, h, l, c


def sanitize_ohlc_frame(df: pd.DataFrame) -> pd.DataFrame:
    """畫 K 前把每一根 high／low 夾到能包住 open／close（導航圖／指數圖防 Op>Hi）。"""
    if df is None or getattr(df, "empty", True):
        return df
    out = df.copy()
    for col in ("open", "high", "low", "close"):
        if col not in out.columns:
            return df
    o = pd.to_numeric(out["open"], errors="coerce").fillna(0.0)
    h = pd.to_numeric(out["high"], errors="coerce").fillna(0.0)
    l = pd.to_numeric(out["low"], errors="coerce").fillna(0.0)
    c = pd.to_numeric(out["close"], errors="coerce").fillna(0.0)
    o = o.where(o > 0, c)
    h = h.where(h > 0, c)
    l = l.where(l > 0, c)
    hi = pd.concat([o, h, c], axis=1).max(axis=1)
    lo_parts = pd.concat([o, l, c], axis=1)
    lo = lo_parts.mask(lo_parts <= 0).min(axis=1).fillna(c)
    valid = c > 0
    out.loc[valid, "open"] = o[valid]
    out.loc[valid, "high"] = hi[valid]
    out.loc[valid, "low"] = lo[valid]
    return out


def _emerging_official_source(rt: Optional[Dict[str, Any]]) -> bool:
    """櫃買興櫃官方列（日均價）。Yahoo 最後成交不是這條。"""
    src = str((rt or {}).get("source") or "")
    return src in (
        "tpex_esb",
        "tpex_esb_openapi",
        "tpex_esb_live",
        "emerging_quotes",
    )


def session_bar_from_mis(rt: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """自開盤至回報時刻的當日 K（開高低收量），僅供記憶體合併、不寫庫。

    興櫃官方：收＝日均價，開＝前日均價。不准把前日均價拉進今高／今低，
    否則縮圖末日影線會變成昨收，跟歷史官方柱不一樣。
    """
    if not rt or float(rt.get("close") or 0) <= 0:
        return None
    if _emerging_official_source(rt):
        c = float(rt["close"])
        o = float(rt.get("open") or 0) or c
        h = float(rt.get("high") or 0) or c
        l = float(rt.get("low") or 0) or c
        if c > h:
            h = c
        if l <= 0 or c < l:
            l = c if l <= 0 else min(l, c)
        vol = round(max(0.0, _num(rt.get("volume"))), 6)
    else:
        o, h, l, c = sanitize_ohlc(rt.get("open"), rt.get("high"), rt.get("low"), rt["close"])
        vol = mis_volume_sheets(rt.get("volume"))
    return {
        "open": o,
        "high": h,
        "low": l,
        "close": c,
        "volume": vol,
        "pct_change": float(rt.get("pct_change") or 0),
        "yesterday_close": float(rt.get("yesterday_close") or 0),
        "update_time": str(rt.get("update_time") or ""),
    }


def is_lookup_trading_day(now=None) -> bool:
    """週一～五且非國定休市；查股即時源用。"""
    now = now or taipei_now()
    if now.weekday() >= 5:
        return False
    from trading_calendar import is_tw_open_calendar_day

    return is_tw_open_calendar_day(now.strftime("%Y%m%d"))


def is_tw_quote_gap_window(now=None) -> bool:
    """13:30～16:30 融合前：庫內常還沒今天，MIS 收盤後也常空白，需外源補價。"""
    now = now or taipei_now()
    if now.weekday() >= 5:
        return False
    from trading_calendar import is_tw_open_calendar_day

    today = now.strftime("%Y%m%d")
    if not is_tw_open_calendar_day(today):
        return False
    t = now.time()
    return dt_time(13, 30) <= t < dt_time(16, 30)


def _db_latest_close(db_path: str, stock_id: str) -> Optional[float]:
    """庫內昨收快讀：只打完整宇宙 as_of + 索引 date=?。

    補洞走 ``ensure_stocks_at_fuse_end``（查股／持股／wayne_db），
    不准塞進這條熱路徑——否則 as_of 落後 fuse_end 時會同步抓網把
    ``test_l10_live_close_indexed_fast`` 打爆（>0.15s）。
    """
    if not db_path or not stock_id:
        return None
    try:
        from quote_integrity import db_as_of_trading_date

        as_of = db_as_of_trading_date(db_path)
        if not as_of:
            return None
        import sqlite3

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT close FROM daily_quotes WHERE stock_id=? AND date=? LIMIT 1;",
            (str(stock_id).strip(), str(as_of).replace("-", "")[:8]),
        ).fetchone()
        conn.close()
        if row and row[0] is not None:
            c = float(row[0])
            return c if c > 0 else None
    except Exception:
        logger.debug("庫內昨收查詢失敗 %s", stock_id, exc_info=True)
    return None


def reconcile_lookup_quote(
    rt: Dict[str, Any],
    db_path: str = None,
    stock_id: str = "",
    db_hit: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """用庫內最後官方收盤當基準重算漲跌（Yahoo previousClose 常與台股昨收不一致）。

    興櫃櫃買列的昨收已是前日均價。庫內 MAX(date) 盤中常是今日均價快照，
    不准拿來蓋掉前日均價。
    """
    out = dict(rt)
    if _emerging_official_source(out):
        try:
            prev = float(out.get("yesterday_close") or 0)
            px = float(out.get("close") or 0)
        except (TypeError, ValueError):
            prev = px = 0.0
        if prev > 0 and px > 0:
            out["yesterday_close"] = prev
            out["pct_change"] = round((px - prev) / prev * 100.0, 2)
            out["change"] = round(px - prev, 2)
        return out
    sid = str(stock_id or out.get("stock_id") or "").strip()
    prev = None
    if db_hit:
        try:
            prev = float(db_hit.get("close") or 0)
        except (TypeError, ValueError):
            prev = None
    if not prev and db_path and sid:
        prev = _db_latest_close(db_path, sid)
    try:
        px = float(out.get("close") or 0)
    except (TypeError, ValueError):
        px = 0.0
    if prev and prev > 0 and px > 0:
        out["yesterday_close"] = prev
        out["pct_change"] = round((px - prev) / prev * 100.0, 2)
        out["change"] = round(px - prev, 2)
    return out


def fetch_yahoo_tw_quote(stock_id: str, db_path: str = None) -> Optional[Dict[str, Any]]:
    """MIS 收盤後空白時的備援（Yahoo 台股代號 .TW / .TWO）。不寫庫。"""
    from urllib.parse import quote as url_quote

    from stock_links import yahoo_exchange

    sid = str(stock_id or "").strip()
    if not sid:
        return None
    sym = f"{sid}.{yahoo_exchange(sid, db_path)}"
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{url_quote(sym, safe='')}"
        "?interval=1d&range=5d"
    )
    try:
        resp = _SESSION.get(url, timeout=(_MIS_CONNECT_TIMEOUT, 4.0))
        resp.raise_for_status()
        result = (resp.json().get("chart") or {}).get("result") or []
        if not result:
            return None
        meta = result[0].get("meta") or {}
        qblock = ((result[0].get("indicators") or {}).get("quote") or [{}])[0]
        opens = qblock.get("open") or []
        highs = qblock.get("high") or []
        lows = qblock.get("low") or []
        closes = qblock.get("close") or []
        vols = qblock.get("volume") or []
        px = _num(meta.get("regularMarketPrice")) or _last_positive(closes)
        if px <= 0:
            return None
        vol = 0
        if vols:
            for v in reversed(vols):
                if v is not None and float(v) > 0:
                    vol = yahoo_volume_to_lots(v)
                    break
        # chartPreviousClose 常是這段 range 第一根，不是昨收；5 日 K 倒數第二根才是。
        closes_pos = [_num(c) for c in closes if _num(c) > 0]
        y = closes_pos[-2] if len(closes_pos) >= 2 else 0.0
        if y <= 0:
            y = _num(meta.get("previousClose") or meta.get("chartPreviousClose"))
        arr_o, arr_h, arr_l, _arr_c = _aligned_last_ohlc(opens, highs, lows, closes)
        bar_open = _num(meta.get("regularMarketOpen")) or arr_o
        bar_high = _num(meta.get("regularMarketDayHigh")) or arr_h
        bar_low = _num(meta.get("regularMarketDayLow")) or arr_l
        o, h, l, _c = sanitize_ohlc(bar_open, bar_high, bar_low, px)
        o, h, l, px, y = (round(v, 2) if v else 0.0 for v in (o, h, l, px, y))
        pct = meta.get("regularMarketChangePercent")
        chg = meta.get("regularMarketChange")
        try:
            pct_f = round(float(pct), 2) if pct is not None else None
        except (TypeError, ValueError):
            pct_f = None
        try:
            chg_f = round(float(chg), 2) if chg is not None else None
        except (TypeError, ValueError):
            chg_f = None
        if y > 0:
            pct_f = round((px - y) / y * 100.0, 2)
            chg_f = round(px - y, 2)
        update_time = ""
        ts = meta.get("regularMarketTime")
        if ts:
            from zoneinfo import ZoneInfo

            update_time = datetime.fromtimestamp(int(ts), tz=ZoneInfo("Asia/Taipei")).strftime(
                "%H:%M:%S"
            )
        return {
            "stock_id": sid,
            # Yahoo longName／shortName 是英文公司全名，不要當台股股名畫上高低卡。
            "stock_name": "",
            "open": o,
            "high": h,
            "low": l,
            "close": px,
            "volume": vol,
            "pct_change": pct_f or 0.0,
            "change": chg_f if chg_f is not None else 0.0,
            "yesterday_close": y,
            "update_time": update_time,
            "is_realtime": True,
            "source": "yahoo",
        }
    except Exception:
        logger.debug("Yahoo 台股報價失敗 %s", sym, exc_info=True)
        return None


def _format_tpex_esb_time(raw: str) -> str:
    """163004 → 16:30:04；已含冒號就原樣。"""
    s = str(raw or "").strip().replace("：", ":")
    if not s:
        return ""
    if ":" in s:
        return s
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) >= 6:
        return f"{digits[0:2]}:{digits[2:4]}:{digits[4:6]}"
    if len(digits) == 4:
        return f"{digits[0:2]}:{digits[2:4]}:00"
    return s


def _tpex_esb_as_of(item: dict) -> str:
    try:
        from emerging_quotes import roc_yyyymmdd

        return roc_yyyymmdd(item.get("Date") or "")
    except Exception:
        s = str(item.get("Date") or "").strip().replace("/", "").replace("-", "")
        if len(s) == 7 and s.isdigit():
            return f"{int(s[:3]) + 1911:04d}{s[3:]}"
        return s[:8]


def _load_tpex_esb_map() -> Dict[str, Dict[str, Any]]:
    """櫃買興櫃最新統計表 → stock_id 索引（TTL 快取）。"""
    global _TPEX_ESB_CACHE
    now = time.time()
    with _TPEX_ESB_LOCK:
        ts, cached = _TPEX_ESB_CACHE
        if cached and now - ts < _TPEX_ESB_TTL_SEC:
            return cached
    out: Dict[str, Dict[str, Any]] = {}
    try:
        resp = _SESSION.get(
            _TPEX_ESB_URL,
            timeout=(_MIS_CONNECT_TIMEOUT, max(_MIS_TIMEOUT, 4.0)),
            headers={
                "User-Agent": _SESSION.headers.get("User-Agent", ""),
                "Accept": "application/json,*/*;q=0.8",
                "Referer": "https://www.tpex.org.tw/",
            },
        )
        if resp.status_code != 200:
            return cached or out
        data = resp.json()
        if not isinstance(data, list):
            return cached or out
        for it in data:
            if not isinstance(it, dict):
                continue
            sid = str(it.get("SecuritiesCompanyCode") or "").strip()
            if sid:
                out[sid] = it
    except Exception:
        logger.debug("櫃買興櫃 OpenAPI 失敗", exc_info=True)
        return cached or out
    with _TPEX_ESB_LOCK:
        _TPEX_ESB_CACHE = (time.time(), out)
    return out


def _parse_roc_datetime_label(text: str) -> Tuple[str, str]:
    """115年10月16日 12:06:03 → (20261016, 12:06:03)。"""
    s = str(text or "").strip()
    if "年" not in s or "月" not in s or "日" not in s:
        return "", ""
    ymd, _, rest = s.partition("日")
    y, _, restm = ymd.partition("年")
    mo, _, day = restm.partition("月")
    try:
        as_of = f"{int(y) + 1911:04d}{int(mo):02d}{int(day):02d}"
    except ValueError:
        return "", ""
    clock = rest.strip()
    if len(clock) >= 8 and clock[2] == ":" and clock[5] == ":":
        clock = clock[:8]
    else:
        clock = ""
    return as_of, clock


def _load_tpex_esb_live_board() -> Tuple[str, str, Dict[str, list]]:
    """興櫃當日行情表（每分鐘）。回傳 (YYYYMMDD, HH:MM:SS, code→列)。"""
    global _TPEX_ESB_LIVE_CACHE
    now = time.time()
    with _TPEX_ESB_LIVE_LOCK:
        cached = dict(_TPEX_ESB_LIVE_CACHE)
        rows = cached.get("rows") or {}
        if rows and now - float(cached.get("ts") or 0) < _TPEX_ESB_TTL_SEC:
            return str(cached.get("as_of") or ""), str(cached.get("clock") or ""), rows
    as_of = ""
    clock = ""
    out: Dict[str, list] = {}
    try:
        resp = _SESSION.get(
            _TPEX_ESB_LIVE_URL,
            timeout=(_MIS_CONNECT_TIMEOUT, 3.5),
            headers={
                "User-Agent": _SESSION.headers.get("User-Agent", ""),
                "Accept": "application/json,*/*;q=0.8",
                "Referer": "https://www.tpex.org.tw/zh-tw/esb/trading/info/pricing.html",
            },
        )
        if resp.status_code != 200:
            return (
                str(cached.get("as_of") or ""),
                str(cached.get("clock") or ""),
                rows,
            )
        data = resp.json()
        tables = (data or {}).get("tables") or []
        table = tables[0] if tables else {}
        as_of, clock = _parse_roc_datetime_label(
            table.get("date") or table.get("subtitle2") or ""
        )
        for row in table.get("data") or []:
            if not isinstance(row, (list, tuple)) or not row:
                continue
            code = str(row[0] or "").strip()
            if code:
                out[code] = list(row)
    except Exception:
        logger.debug("櫃買興櫃當日行情表失敗", exc_info=True)
        return (
            str(cached.get("as_of") or ""),
            str(cached.get("clock") or ""),
            rows,
        )
    if not out:
        return (
            str(cached.get("as_of") or ""),
            str(cached.get("clock") or ""),
            rows,
        )
    with _TPEX_ESB_LIVE_LOCK:
        _TPEX_ESB_LIVE_CACHE = {
            "ts": time.time(),
            "as_of": as_of,
            "clock": clock,
            "rows": out,
        }
    return as_of, clock, out


def _quote_from_tpex_live_board(stock_id: str) -> Optional[Dict[str, Any]]:
    """盤中收＝當日行情表的日均價。成交欄是最後一筆，不准當收。"""
    sid = str(stock_id or "").strip()
    if not sid:
        return None
    as_of, clock, rows = _load_tpex_esb_live_board()
    if as_of != taipei_today_str():
        return None
    row = rows.get(sid)
    if not row or len(row) < 14:
        return None
    avg = _num(row[9])
    if avg <= 0:
        return None
    prev = _num(row[2])
    high = _num(row[7])
    low = _num(row[8])
    if high <= 0:
        high = avg
    if low <= 0:
        low = avg
    if low > high:
        low, high = high, low
    if avg > high:
        high = avg
    if avg < low:
        low = avg
    open_px = prev if prev > 0 else avg
    shares = max(0, int(round(_num(row[13]))))
    vol = round(shares / 1000.0, 6) if shares > 0 else 0.0
    pct = round((avg - prev) / prev * 100.0, 2) if prev > 0 else 0.0
    chg = round(avg - prev, 2) if prev > 0 else 0.0
    return {
        "last_price": _num(row[10]),
        "halted": bool(str(row[12] or "").strip()),
        "stock_id": sid,
        "stock_name": str(row[1] or "").strip(),
        "open": open_px,
        "high": high,
        "low": low,
        "close": avg,
        "volume": vol,
        "pct_change": pct,
        "change": chg,
        "yesterday_close": prev,
        "avg_price": avg,
        "update_time": clock,
        "is_realtime": True,
        "source": "tpex_esb_live",
        "emerging": True,
        "as_of": as_of,
    }


def fetch_emerging_tpex_quote(stock_id: str) -> Optional[Dict[str, Any]]:
    """興櫃現價：先當日行情表（每分鐘、收＝日均價），沒有今日列才用 OpenAPI。

    收＝日均價（盤中就是當時累計均價，跟日 K 同一套）。
    「成交」／LatestPrice 是最後一筆，不拿來當收。無均價＝無成交，回 None。
    兩份官方表的日期都不是台北今日就回 None，改走 Yahoo .TWO。
    """
    sid = str(stock_id or "").strip()
    if not sid:
        return None
    live = _quote_from_tpex_live_board(sid)
    if live and float(live.get("close") or 0) > 0:
        return live
    today = taipei_today_str()
    item = _load_tpex_esb_map().get(sid)
    if not item:
        return None
    as_of = _tpex_esb_as_of(item)
    if as_of != today:
        return None
    avg = _num(item.get("Average"))
    if avg <= 0:
        # 無成交：官方用前日均價當停價參考，不准拿最後成交冒充今日收
        return None
    prev = _num(item.get("PreviousAveragePrice"))
    last = _num(item.get("LatestPrice"))
    high = _num(item.get("Highest"))
    low = _num(item.get("Lowest"))
    if high <= 0:
        high = max(avg, last) if last > 0 else avg
    if low <= 0:
        low = min(x for x in (avg, last, high) if x > 0)
    if low > high:
        low, high = high, low
    if avg > high:
        high = avg
    if avg < low:
        low = avg
    open_px = prev if prev > 0 else avg
    shares = max(0, int(round(_num(item.get("TransactionVolume")))))
    vol = round(shares / 1000.0, 6) if shares > 0 else 0.0
    pct = round((avg - prev) / prev * 100.0, 2) if prev > 0 else 0.0
    chg = round(avg - prev, 2) if prev > 0 else 0.0
    return {
        "stock_id": sid,
        "stock_name": str(item.get("CompanyName") or ""),
        "open": open_px,
        "high": high,
        "low": low,
        "close": avg,
        "volume": vol,
        "pct_change": pct,
        "change": chg,
        "yesterday_close": prev,
        "avg_price": avg,
        "update_time": _format_tpex_esb_time(item.get("Time") or ""),
        "is_realtime": True,
        "last_price": last,
        "source": "tpex_esb",
        "emerging": True,
        "as_of": as_of,
    }


def fetch_emerging_live_quote(
    stock_id: str,
    db_path: str = None,
    *,
    now=None,
    db_hit: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """興櫃現價：櫃買 OpenAPI（今日列）→ Yahoo .TWO。不准走上市櫃 MIS。"""
    now = now or taipei_now()
    sid = str(stock_id or "").strip()
    if not sid:
        return None
    rt = fetch_emerging_tpex_quote(sid)
    if rt and float(rt.get("close") or 0) > 0:
        return reconcile_lookup_quote(rt, db_path, sid, db_hit=db_hit)
    if is_lookup_trading_day(now):
        y = fetch_yahoo_tw_quote(sid, db_path)
        if y and float(y.get("close") or 0) > 0:
            y = dict(y)
            y["emerging"] = True
            return reconcile_lookup_quote(y, db_path, sid, db_hit=db_hit)
    return None


def lookup_price_label(rt: Optional[Dict[str, Any]], *, emerging: bool = False, now=None) -> str:
    """查股現價列大標：興櫃盤中＝現價；15:00 後＝收盤。上市櫃奇摩備援仍標收盤。"""
    if not rt:
        return "現價"
    src = str(rt.get("source") or "").strip().lower()
    if emerging or bool(rt.get("emerging")) or src in ("tpex_esb", "tpex_esb_openapi"):
        from decision_card_signals import _in_board_session

        return "現價" if _in_board_session(now or taipei_now(), emerging=True) else "收盤"
    if src == "yahoo":
        return "收盤"
    t = str(rt.get("update_time") or "")
    if not t:
        # 沒有報價鐘點時用台北現在時間：13:30 後不准再標現價
        from decision_card_signals import _in_board_session

        return "現價" if _in_board_session(now or taipei_now(), emerging=False) else "收盤"
    return "現價" if board_session_label(t, emerging=False) == "盤中" else "收盤"


def display_quote_from_card(card: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """查股四張圖共用現價／昨收／漲跌點％：只認決策卡已合併真數。

    高低卡／介紹／結構／大量區表頭必須同源；沒真收／現價就回 None（不准假數）。
    現價＝昨收時漲跌點／％強制 0，不准互打。
    """
    if not isinstance(card, dict) or card.get("error"):
        return None
    try:
        close = float(card.get("close") or 0)
    except (TypeError, ValueError):
        close = 0.0
    if close <= 0:
        return None
    try:
        prev = float(card.get("prev_close") or 0)
    except (TypeError, ValueError):
        prev = 0.0
    try:
        o = float(card.get("open") or 0)
        hi = float(card.get("high") or 0)
        lo = float(card.get("low") or 0)
        vol = float(card.get("volume") or 0)
    except (TypeError, ValueError):
        o = hi = lo = vol = 0.0
    is_live = bool(card.get("is_live"))
    chg = None
    pct = None
    if prev > 0:
        chg = round(close - prev, 4)
        if abs(chg) < 1e-9:
            chg = 0.0
            pct = 0.0
        else:
            pct = round(chg / prev * 100.0, 2)
    else:
        raw_pct = card.get("change_pct")
        if raw_pct is None:
            raw_pct = card.get("pct_change")
        try:
            if raw_pct is not None:
                pct = float(raw_pct)
                if pct != pct:
                    pct = None
        except (TypeError, ValueError):
            pct = None
        if pct is not None and abs(pct) < 1e-12:
            pct = 0.0
            chg = 0.0
    as_of = str(card.get("latest_date") or card.get("as_of") or "").replace("-", "")[:8]
    emerging = False
    qs = str(card.get("quote_source") or "").strip()
    if qs == "emerging_quotes" or str(card.get("listing") or "").startswith("興櫃"):
        emerging = True
    # 結構圖用「盤中／收盤」；介紹／高低卡用 session_price_label（現價／收盤）
    try:
        from decision_card_signals import _in_board_session

        in_sess = _in_board_session(taipei_now(), emerging=emerging)
    except Exception:
        in_sess = is_live
    struct_label = "盤中" if (is_live and in_sess) else "收盤"
    return {
        "stock_id": str(card.get("stock_id") or ""),
        "open": o if o > 0 else close,
        "high": hi if hi > 0 else close,
        "low": lo if lo > 0 else close,
        "close": close,
        "volume": vol,
        "prev": prev if prev > 0 else None,
        "prev_close": prev if prev > 0 else None,
        "yesterday_close": prev if prev > 0 else None,
        "pct": pct,
        "pct_change": pct,
        "change_pct": pct,
        "change": chg,
        "is_live": is_live,
        "label": struct_label,
        "date": as_of,
        "as_of": as_of,
        "query_date": str(card.get("query_date") or ""),
        "query_clock": str(card.get("query_clock") or ""),
        "quote_source": qs,
        "emerging": emerging,
        "source": "decision_card",
        "update_time": str(card.get("live_time") or card.get("query_clock") or ""),
    }


def live_quote_from_decision_card(
    card: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """決策卡已合併的盤中真報價 → `append_live_bar` 可用的 live_quote 形狀。

    只認 `display_quote_from_card` 真數（含興櫃）；沒 is_live／沒正收＝None。
    量單位已是張（與 daily_quotes／圖一二同源），不准再換算假量。
    """
    dq = display_quote_from_card(card)
    if not dq or not dq.get("is_live"):
        return None
    try:
        close = float(dq.get("close") or 0)
    except (TypeError, ValueError):
        close = 0.0
    if close <= 0:
        return None
    try:
        o = float(dq.get("open") or 0)
        hi = float(dq.get("high") or 0)
        lo = float(dq.get("low") or 0)
        vol = float(dq.get("volume") or 0)
    except (TypeError, ValueError):
        o = hi = lo = vol = 0.0
    # 興櫃開＝前日均價，常在今日高低外。拉進影線會讓縮圖 K 離開這張快照的日高／日低。
    if not dq.get("emerging"):
        o, hi, lo, close = sanitize_ohlc(o, hi, lo, close)
    return {
        "open": o,
        "high": hi,
        "low": lo,
        "close": close,
        "volume": vol if vol >= 0 else 0.0,
        "pct_change": dq.get("pct"),
        "yesterday_close": dq.get("prev") or dq.get("prev_close"),
        "update_time": str(dq.get("update_time") or ""),
        "is_realtime": True,
        "source": str(dq.get("quote_source") or "decision_card"),
        "emerging": bool(dq.get("emerging")),
        "stock_name": str((card or {}).get("stock_name") or ""),
    }


def _coerce_live_flag(v) -> bool:
    """只認明確 True／numpy.bool_(True)；NaN／None／False → False（bool(nan) 陷阱）。"""
    if v is True:
        return True
    if v is False or v is None:
        return False
    try:
        if v != v:  # NaN
            return False
    except Exception:
        pass
    try:
        import numpy as np

        if isinstance(v, np.bool_):
            return bool(v)
    except Exception:
        pass
    return False


def overlay_live_face_from_card(
    face,
    card: Optional[Dict[str, Any]],
    *,
    stock_id: str = "",
    market: str = "",
):
    """圖三／圖四縮圖臉柱：疊決策卡當日真開高低收＋量（與圖一／二同源）。

    壓撐選區／`official_work` 仍只吃官方原柱；此函式只給 paint 用。
    `face` 可為 DataFrame 或 list[dict]；無真盤中報價則原樣回傳。
    合併規則＝`append_live_bar`（開市窗、不蓋已收官方今日柱、休市不發明）。
    """
    rt = live_quote_from_decision_card(card)
    if rt is None:
        return face
    sid = str(stock_id or (card or {}).get("stock_id") or "").strip()
    if not sid:
        return face
    mkt = str(market or "").strip()
    if not mkt:
        listing = str((card or {}).get("listing") or "")
        if bool(rt.get("emerging")) or listing.startswith("興櫃"):
            mkt = "EM"
    if isinstance(face, pd.DataFrame):
        if face is None or getattr(face, "empty", True):
            return face
        out_df = append_live_bar(face, sid, market=mkt, merge_live=True, live_quote=rt)
        # 歷史列 is_live 常成 nan；bool(nan)=True 會誤殺爆大量近窗 → 非真 True 一律 False
        if (
            out_df is not None
            and not getattr(out_df, "empty", True)
            and "is_live" in getattr(out_df, "columns", [])
        ):
            out_df = out_df.copy()
            out_df["is_live"] = [_coerce_live_flag(v) for v in out_df["is_live"].tolist()]
        return out_df
    rows = list(face or [])
    if not rows:
        return rows
    df = pd.DataFrame(rows)
    out = append_live_bar(df, sid, market=mkt, merge_live=True, live_quote=rt)
    if out is None or getattr(out, "empty", True):
        return rows
    records = out.to_dict("records")
    for r in records:
        r["is_live"] = _coerce_live_flag(r.get("is_live"))
    return records


def fetch_lookup_quote(
    stock_id: str,
    market: str = "",
    db_path: str = None,
    *,
    now=None,
    db_hit: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """查股用：興櫃→櫃買／Yahoo；上市櫃→MIS→Yahoo。交易日空白不拿過期庫當現價。"""
    now = now or taipei_now()
    sid = str(stock_id or "").strip()
    if is_emerging_market(market, db_hit=db_hit):
        return fetch_emerging_live_quote(sid, db_path, now=now, db_hit=db_hit)
    rt = fetch_mis_quote(sid, market)
    if rt and float(rt.get("close") or 0) > 0:
        return rt
    if is_lookup_trading_day(now):
        y = fetch_yahoo_tw_quote(sid, db_path)
        if y and float(y.get("close") or 0) > 0:
            return reconcile_lookup_quote(y, db_path, sid, db_hit=db_hit)
    return None


def fetch_mis_quote(stock_id: str, market: str = "") -> Optional[Dict[str, Any]]:
    sid = str(stock_id).strip()
    if not sid:
        return None
    key = (sid, str(market or "").upper())
    now = time.time()
    with _QUOTE_LOCK:
        hit = _QUOTE_CACHE.get(key)
        if hit and now - hit[0] < _QUOTE_TTL_SEC:
            _QUOTE_CACHE.move_to_end(key)
            return hit[1]
    ts = int(time.time() * 1000)
    channels = _channels(sid, market)

    def _fetch_channel(ch: str) -> Optional[Dict[str, Any]]:
        url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={ch}&json=1&delay=0&_={ts}"
        try:
            resp = _SESSION.get(url, timeout=(_MIS_CONNECT_TIMEOUT, _MIS_TIMEOUT))
            if resp.status_code != 200:
                return None
            arr = (resp.json() or {}).get("msgArray") or []
            if not arr:
                return None
            item = arr[0]
            if not str(item.get("c") or "").strip():
                return None
            y = _num(item.get("y"))
            px, price_source, b1, a1 = _last_price_pack(item, y)
            if px <= 0:
                return None
            vol = mis_volume_sheets(item.get("v"))
            pct = round((px - y) / y * 100.0, 2) if y > 0 else 0.0
            chg = round(px - y, 2) if y > 0 else 0.0
            o, h, l, _c = sanitize_ohlc(
                _num(item.get("o")) or px,
                _num(item.get("h")) or px,
                _num(item.get("l")) or px,
                px,
            )
            return {
                "stock_id": item.get("c") or sid,
                "stock_name": item.get("n") or "",
                "open": o,
                "high": h,
                "low": l,
                "close": px,
                "volume": vol,
                "pct_change": pct,
                "change": chg,
                "yesterday_close": y,
                "update_time": item.get("t") or "",
                "is_realtime": True,
                "last_trade": _num(item.get("z")),
                "bid1": b1,
                "ask1": a1,
                "price_source": price_source,
            }
        except requests.Timeout:
            logger.debug("MIS 逾時 %s", ch)
            return None
        except Exception:
            logger.debug("MIS 失敗 %s", ch, exc_info=True)
            return None

    found: Optional[Dict[str, Any]] = None
    for ch in channels:
        hit = _fetch_channel(ch)
        if hit:
            found = hit
            break
    with _QUOTE_LOCK:
        _QUOTE_CACHE[key] = (time.time(), found)
        _QUOTE_CACHE.move_to_end(key)
        while len(_QUOTE_CACHE) > _QUOTE_MAX_KEYS:
            _QUOTE_CACHE.popitem(last=False)
    return found


def _apply_rt_to_row(row: dict, rt: Dict[str, Any], stock_id: str) -> dict:
    out = dict(row)
    out["date"] = taipei_today_str()
    out["stock_id"] = str(stock_id)
    if "stock_name" in out:
        from universe import prefer_display_stock_name

        incoming = "" if str(rt.get("source") or "") == "yahoo" else rt.get("stock_name")
        out["stock_name"] = prefer_display_stock_name(
            out.get("stock_name"), incoming, stock_id
        )
    sess = session_bar_from_mis(rt) or {}
    for k in ("open", "high", "low", "close", "volume"):
        if k in out and sess.get(k) is not None:
            out[k] = sess[k]
        elif k in rt:
            out[k] = rt[k]
    if "pct_change" in out:
        out["pct_change"] = sess.get("pct_change", rt.get("pct_change"))
    if "change_pct" in out:
        out["change_pct"] = sess.get("pct_change", rt.get("pct_change"))
    if sess.get("yesterday_close") or rt.get("yesterday_close"):
        out["yesterday_close"] = sess.get("yesterday_close") or rt.get("yesterday_close")
    if "turnover_k" in out:
        out["turnover_k"] = round(float(out.get("volume") or 0) * float(out.get("close") or 0), 2)
    if "avg_price" in out:
        out["avg_price"] = out["close"]
    out["is_live"] = True
    out["_live_time"] = sess.get("update_time") or rt.get("update_time") or ""
    out["_live_source"] = str(rt.get("source") or "")
    return out


def _emerging_snapshot_refresh(rt: Optional[Dict[str, Any]], market: str = "") -> bool:
    """興櫃今日庫列是盤中均價快照，不是已收柱。記憶體可改成當下官方均價。

    Yahoo 最後成交不准蓋已寫入的官方均價列。上市櫃官方今日收仍不蓋。
    """
    if not rt:
        return False
    src = str(rt.get("source") or "")
    if src == "yahoo":
        return False
    if src in ("tpex_esb", "tpex_esb_openapi", "tpex_esb_live"):
        return True
    if src in ("emerging_quotes", "decision_card") and (
        bool(rt.get("emerging")) or is_emerging_market(market)
    ):
        return True
    return False


def append_live_bar(
    df: pd.DataFrame,
    stock_id: str,
    market: str = "",
    merge_live: bool = True,
    live_quote: Optional[Dict[str, Any]] = None,
) -> pd.DataFrame:
    """盤中合併今日 K：開盤→查詢當下的開高低收量（不寫回 sqlite）。

    上市櫃：庫內已有今日官方收就不蓋。
    興櫃：今日列常是稍早同步的均價快照，查股當下改成櫃買最新均價（仍不寫庫）。
    """
    if not merge_live or df is None or df.empty:
        return df
    if not is_live_merge_window():
        return df
    today = taipei_today_str()
    latest = _norm_date(df["date"].iloc[-1])
    mkt = market or (str(df["market"].iloc[-1]) if "market" in df.columns else "")
    if live_quote is not None:
        rt = live_quote
    else:
        try:
            from config import get_db_path

            rt = fetch_lookup_quote(stock_id, mkt, get_db_path())
        except Exception:
            rt = fetch_mis_quote(stock_id, mkt)
    if not rt or rt.get("close", 0) <= 0:
        return df
    if latest > today:
        return df
    if latest == today:
        official = "is_live" not in df.columns or not bool(df["is_live"].iloc[-1])
        if official and not _emerging_snapshot_refresh(rt, mkt):
            # 上市櫃 16:30 融合後列上已是官方收盤，不要用 MIS／Yahoo 蓋掉。
            # 興櫃今日列是均價快照，查股當下仍改成最新官方均價（只改記憶體）。
            return df
        out = df.copy()
        idx = len(out) - 1
        row = _apply_rt_to_row(out.iloc[idx].to_dict(), rt, stock_id)
        for col, val in row.items():
            if col not in out.columns:
                out[col] = None
            out.at[idx, col] = val
        return out
    try:
        from trading_calendar import is_tw_open_calendar_day

        if not is_tw_open_calendar_day(today):
            return df
    except Exception:
        return df
    row = {col: df.iloc[-1][col] if col in df.columns else None for col in df.columns}
    row = _apply_rt_to_row(row, rt, stock_id)
    return pd.concat([df, pd.DataFrame([row])], ignore_index=True)


_INDEX_MIS_CHANNELS = ("tse_t00.tw", "tse_t01.tw")
_INDEX_CACHE: Tuple[float, Optional[Dict[str, Any]]] = (0.0, None)
_OTC_INDEX_CACHE: Tuple[float, Optional[Dict[str, Any]]] = (0.0, None)
_MIS_INDEX_TIMEOUT = float(os.getenv("WAYNE_MIS_INDEX_TIMEOUT", "1.2"))
_INDEX_TICKER_TTL_SEC = 4.0


# 加權／櫃買單日真實波動遠低於此；99% 崩＝MIS z 錯價或誤吃個股五檔。
_INDEX_LIVE_MAX_ABS_PCT = 12.0


def _mis_index_last_price(item: dict) -> float:
    """指數現價只認成交 z。不准走個股五檔（b/a）——指數沒有委託簿，誤吃會吐出 119 這種假崩。"""
    z = _num(item.get("z"))
    return z if z > 0 else 0.0


def _mis_index_price_plausible(
    px: float,
    *,
    yesterday: float = 0.0,
    open_: float = 0.0,
    high: float = 0.0,
    low: float = 0.0,
) -> bool:
    """擋 MIS 指數錯價：對昨收超過門檻、或不落在當日高低內。"""
    if px <= 0:
        return False
    if yesterday > 0:
        pct = abs(px - yesterday) / yesterday * 100.0
        if pct > _INDEX_LIVE_MAX_ABS_PCT:
            return False
    # 當日已有開高低時，現價必須落在［低, 高］（容 1% 跳動／未齊）
    band_lo = low if low > 0 else open_
    band_hi = high if high > 0 else open_
    if band_lo > 0 and px < band_lo * 0.99:
        return False
    if band_hi > 0 and px > band_hi * 1.01:
        return False
    return True


def _parse_mis_index_item(item: dict, fallback_name: str) -> Optional[Dict[str, Any]]:
    y = _num(item.get("y"))
    o = _num(item.get("o"))
    h = _num(item.get("h"))
    lo = _num(item.get("l"))
    px = _mis_index_last_price(item)
    if px <= 0:
        return None
    if not _mis_index_price_plausible(px, yesterday=y, open_=o, high=h, low=lo):
        logger.warning(
            "MIS 指數錯價已拒 name=%s z=%s y=%s o=%s h=%s l=%s",
            item.get("n") or fallback_name,
            item.get("z"),
            item.get("y"),
            item.get("o"),
            item.get("h"),
            item.get("l"),
        )
        return None
    pct = round((px - y) / y * 100.0, 2) if y > 0 else _num(item.get("zf") or item.get("ch"))
    # 加權 t00 沒有個股欄 v：成交量在 m（與 index_daily.volume 同量級）；v／tv 當備援
    vol = _num(item.get("v"))
    if vol <= 0:
        vol = _num(item.get("m"))
    if vol <= 0:
        vol = _num(item.get("tv"))
    day = str(item.get("d") or item.get("^") or "").replace("/", "").replace("-", "")[:8]
    return {
        "close": px,
        "price": px,  # 教具疊柱／黃戳同一價
        "pct_change": pct,
        "yesterday_close": y if y > 0 else None,
        "open": o,
        "high": h,
        "low": lo,
        "volume": vol if vol > 0 else 0.0,
        "date": day if len(day) == 8 else "",
        "update_time": item.get("t") or item.get("%") or "",
        "name": item.get("n") or fallback_name,
        "is_realtime": True,
    }


def _fetch_mis_index_channel(ch: str, fallback_name: str) -> Optional[Dict[str, Any]]:
    ts = int(time.time() * 1000)
    url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={ch}&json=1&delay=0&_={ts}"
    try:
        resp = _SESSION.get(
            url,
            timeout=(_MIS_CONNECT_TIMEOUT, min(_MIS_TIMEOUT, _MIS_INDEX_TIMEOUT)),
        )
        if resp.status_code != 200:
            return None
        arr = (resp.json() or {}).get("msgArray") or []
        if not arr:
            return None
        return _parse_mis_index_item(arr[0], fallback_name)
    except requests.Timeout:
        logger.debug("MIS 指數逾時 %s", ch)
    except Exception:
        logger.debug("MIS 指數失敗 %s", ch, exc_info=True)
    return None


def fetch_mis_index_quote(*, fresh: bool = False, require_session: bool = True) -> Optional[Dict[str, Any]]:
    """加權指數 MIS（不寫庫）。盤中合併日K用；跑馬燈可 require_session=False 取最後一筆。"""
    if require_session and not is_live_merge_window():
        return None
    now = time.time()
    global _INDEX_CACHE
    cached_at, cached = _INDEX_CACHE
    ttl = _INDEX_TICKER_TTL_SEC if fresh else _QUOTE_TTL_SEC
    if cached and now - cached_at < ttl and not (fresh and now - cached_at >= _INDEX_TICKER_TTL_SEC):
        return cached
    found: Optional[Dict[str, Any]] = None
    for ch in _INDEX_MIS_CHANNELS:
        found = _fetch_mis_index_channel(ch, "加權指數")
        if found:
            break
    _INDEX_CACHE = (now, found)
    return found


def fetch_mis_otc_index_quote(*, fresh: bool = False) -> Optional[Dict[str, Any]]:
    """櫃買指數 MIS（不寫庫）。沒接到就回 None，不編造。"""
    now = time.time()
    global _OTC_INDEX_CACHE
    cached_at, cached = _OTC_INDEX_CACHE
    ttl = _INDEX_TICKER_TTL_SEC if fresh else _QUOTE_TTL_SEC
    if cached and now - cached_at < ttl:
        return cached
    found = _fetch_mis_index_channel("otc_o00.tw", "櫃買指數")
    _OTC_INDEX_CACHE = (now, found)
    return found
