"""隔夜美股：台股開盤對照現金收盤，收盤後再看盤後。盤中期貨不看。

四大指數＝道瓊／標普／那斯達克／費半；VIX＝收盤恐慌水位。
06:30 台灣＝美股已收、盤後還在：台積 ADR／輝達盤後＋那指／標普／道瓊期續勢。
只過濾逆風，不拿來追高。大跌會在早上海選前先單獨通知一則。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from urllib.parse import quote as url_quote

import requests

try:
    from config import get_db_path
except Exception:
    def get_db_path():
        return "data/wayne_market.db"

logger = logging.getLogger("WayneBot.USOvernight")

# 台股開盤前最常對照的美股四大＋恐慌＋電子鏈。
SYMBOLS = (
    ("dji", "^DJI", "道瓊"),
    ("spx", "^GSPC", "標普"),
    ("ixic", "^IXIC", "那斯達克"),
    ("sox", "^SOX", "費半"),
    ("vix", "^VIX", "恐慌指數"),
    ("tsm", "TSM", "台積美股"),
    ("nvda", "NVDA", "輝達"),
)

# 現金收盤後才抓：指數盤後續勢用期貨，個股／費半 ETF 用盤後成交。
FUTURES = (
    ("es_f", "ES=F", "標普期貨"),
    ("nq_f", "NQ=F", "那斯達克期貨"),
    ("ym_f", "YM=F", "道瓊期貨"),
)
# 海選／台股大盤外圍：布蘭特原油、美元指數、美元兌台幣。沒真數不上。
OUTER_SYMBOLS = (
    ("brent", "BZ=F", "布蘭特原油"),
    ("dx_f", "DX-Y.NYB", "美元指數"),
    ("usdtwd", "TWD=X", "美元兌台幣"),
)
_OUTER_CACHE: Dict[str, Any] = {"t": 0.0, "data": {}}
_OUTER_KEYS = (
    "brent_px",
    "brent_pct",
    "brent_chg",
    "dx_f_px",
    "dx_f_pct",
    "dx_f_chg",
    "usdtwd_px",
    "usdtwd_pct",
    "usdtwd_chg",
)
POST_NAMES = (
    ("tsm", "TSM"),
    ("nvda", "NVDA"),
    ("soxx", "SOXX"),
)

CHIP_HINTS = ("半導體", "電子零組件", "電子工業", "光電", "電腦及週邊", "通信網路")
NY = ZoneInfo("America/New_York")

# 06:30 第一則「哪一類股領漲」：官方 Yahoo 日 K 收盤％。光通訊沒有單一 ETF，
# 用 LITE／COHR／AAOI／CIEN 四檔日 K 等權（至少兩檔才算）。沒數字就不寫。
_LEAD_GROUPS = (
    ("半導體", ("SOXX",)),
    ("光通訊", ("LITE", "COHR", "AAOI", "CIEN")),
    ("科技", ("XLK",)),
    ("通訊服務", ("XLC",)),
    ("雲端", ("SKYY",)),
    ("生技", ("XBI",)),
    ("能源", ("XLE",)),
    ("金融", ("XLF",)),
    ("消費", ("XLY",)),
    ("工業", ("XLI",)),
)
_STOCK_UNITS = {
    "tsm_pct": "美元",
    "tsm_post_pct": "美元",
    "nvda_pct": "美元",
    "nvda_post_pct": "美元",
}

_SESSION = requests.Session()
_SESSION.headers.update(
    {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        "Accept": "application/json",
    }
)


def ensure_us_overnight_table(db_path: str = None) -> None:
    path = db_path or get_db_path()
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS us_overnight (
            as_of TEXT PRIMARY KEY,
            fetched_at TEXT,
            us_session TEXT DEFAULT '',
            regime TEXT DEFAULT 'unknown',
            vix REAL,
            vix_pct REAL,
            dji_pct REAL,
            spx_pct REAL,
            ixic_pct REAL,
            sox_pct REAL,
            nq_f_pct REAL,
            tsm_pct REAL,
            nvda_pct REAL,
            payload TEXT DEFAULT '{}'
        );
        """
    )
    conn.commit()
    conn.close()


def is_chip_industry(industry: str) -> bool:
    s = str(industry or "")
    return any(h in s for h in CHIP_HINTS)


def us_tape_phase(now: Optional[datetime] = None) -> str:
    """regular＝美股現金盤中（期貨不看）；post＝16:00–20:00 盤後；overnight＝其餘隔夜。

    NYSE 全日休市／週末不當現金盤中。提早收盤 13:00 ET 起改看盤後。
    """
    if now is None:
        dt = datetime.now(NY)
    elif now.tzinfo is None:
        dt = now.replace(tzinfo=NY)
    else:
        dt = now.astimezone(NY)
    try:
        from us_holidays import lookup_us_session

        kind = lookup_us_session(dt.strftime("%Y%m%d")).get("kind") or "open"
    except Exception:
        kind = "open"
    if kind in ("full_close", "weekend"):
        return "overnight"
    if dt.weekday() < 5:
        hm = (dt.hour, dt.minute)
        cash_end = (13, 0) if kind == "early_close" else (16, 0)
        if (9, 30) <= hm < cash_end:
            return "regular"
        if cash_end <= hm < (20, 0):
            return "post"
    return "overnight"


def _chart_url(sym: str, interval: str = "1d", range_: str = "10d", include_prepost: bool = False) -> str:
    q = f"interval={interval}&range={range_}"
    if include_prepost:
        q += "&includePrePost=true"
    return f"https://query1.finance.yahoo.com/v8/finance/chart/{url_quote(sym, safe='')}?{q}"


def _pct_from_closes(closes: List[Any], last_px: Optional[float]) -> Optional[float]:
    _px, _chg, pct = _cash_move(closes, last_px, session_open=True)
    return pct


def _cash_move(
    closes: List[Any],
    last_px: Optional[float],
    *,
    session_open: bool = False,
) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """現金收盤價／點／％：用兩根完整日 K，不拿盤後 regularMarketChangePercent。

    收盤後 Yahoo 常把 regularMarketPrice／％對到另一個昨收（台積 20260916
    meta 1.23%、日 K 417.72 vs 413.75＝0.96%）。06:30 只認日 K。
    """
    nums = [float(x) for x in closes if x is not None]
    if not nums:
        if last_px is None or last_px <= 0:
            return None, None, None
        return last_px, None, None
    last_bar = nums[-1]
    if session_open and last_px is not None and last_px > 0:
        px = last_px
        if len(nums) >= 2 and abs(last_bar - px) / max(abs(px), 1e-9) < 0.01:
            prev = nums[-2]
        else:
            prev = last_bar
    else:
        px = last_bar
        prev = nums[-2] if len(nums) >= 2 else None
    if px is None or not prev:
        return px, None, None
    chg = px - prev
    return px, chg, chg / prev * 100.0


def _as_float(val) -> Optional[float]:
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _floats(snap: Dict[str, Any], keys) -> List[float]:
    out: List[float] = []
    for k in keys:
        v = _as_float(snap.get(k))
        if v is not None:
            out.append(v)
    return out


def _last_session_px_from_block(
    block: Dict[str, Any], *, which: str
) -> Optional[Dict[str, Any]]:
    """1 分 K（含盤前／盤後）取指定時段最後一筆。which＝pre｜post。"""
    meta = block.get("meta") or {}
    period = meta.get("currentTradingPeriod") or {}
    regular = period.get("regular") or {}
    slot = period.get(which) or {}
    if which == "post":
        start = int(slot.get("start") or 0) or int(regular.get("end") or 0)
        end = int(slot.get("end") or 0)
    else:
        start = int(slot.get("start") or 0)
        end = int(slot.get("end") or 0) or int(regular.get("start") or 0)
    if not start:
        return None
    stamps = block.get("timestamp") or []
    closes = ((block.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    last_px = None
    last_t = None
    for ts, close in zip(stamps, closes):
        if close is None:
            continue
        t = int(ts)
        if t < start:
            continue
        if end and t > end:
            continue
        last_px, last_t = float(close), t
    if last_px is None:
        return None
    # 對照現金：盤後對當日現金收；盤前對昨收／chartPreviousClose
    prev = None
    if which == "post":
        reg_end = int(regular.get("end") or start)
        for ts, close in zip(stamps, closes):
            if close is None:
                continue
            t = int(ts)
            if t < start:
                prev = float(close)
            elif prev is None and t <= reg_end:
                prev = float(close)
    if prev is None:
        prev = _as_float(meta.get("previousClose") or meta.get("chartPreviousClose"))
    pct = (last_px - prev) / prev * 100.0 if prev else None
    chg = (last_px - prev) if prev is not None else None
    return {
        "price": last_px,
        "ts": last_t,
        "previous_close": prev,
        "pct": pct,
        "chg": chg,
        "which": which,
    }


def last_post_from_block(block: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """1 分 K（含盤後）裡，取現金收盤後最後一筆。盤中還沒有盤後 bar 就回 None。"""
    return _last_session_px_from_block(block, which="post")


def last_pre_from_block(block: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """1 分 K（含盤前）裡，取開盤前最後一筆。還沒盤前 bar 就回 None。"""
    return _last_session_px_from_block(block, which="pre")


def _fetch_symbol(sym: str, *, session_open: bool = False, timeout: float = 20) -> Dict[str, Any]:
    url = _chart_url(sym, interval="1d", range_="10d")
    resp = _SESSION.get(url, timeout=timeout)
    resp.raise_for_status()
    result = (resp.json().get("chart") or {}).get("result") or []
    if not result:
        raise RuntimeError(f"yahoo empty {sym}")
    block = result[0]
    meta = block.get("meta") or {}
    qblock = ((block.get("indicators") or {}).get("quote") or [{}])[0]
    closes = qblock.get("close") or []
    last_px = _as_float(meta.get("regularMarketPrice"))
    px, chg, pct = _cash_move(closes, last_px, session_open=session_open)
    ts = 0
    stamps = block.get("timestamp") or []
    if stamps:
        ts = int(stamps[-1])
    elif meta.get("regularMarketTime"):
        ts = int(meta["regularMarketTime"])
    session = ""
    if ts:
        session = datetime.fromtimestamp(ts, tz=NY).strftime("%Y%m%d")
    return {"symbol": meta.get("symbol") or sym, "price": px, "pct": pct, "chg": chg, "session": session}


def _us_cash_calendar_closed(now: Optional[datetime] = None) -> bool:
    """美股現金全日休市／週末：不准把盤前／盤後殘價當收盤黃框。"""
    if now is None:
        dt = datetime.now(NY)
    elif now.tzinfo is None:
        dt = now.replace(tzinfo=NY)
    else:
        dt = now.astimezone(NY)
    try:
        from us_holidays import lookup_us_session

        kind = lookup_us_session(dt.strftime("%Y%m%d")).get("kind") or "open"
    except Exception:
        kind = "weekend" if dt.weekday() >= 5 else "open"
    return kind in ("weekend", "full_close")


def fetch_live_sox_display_bar(
    now: Optional[datetime] = None, *, force: bool = False
) -> Optional[Dict[str, Any]]:
    """Yahoo ^SOX 顯示柱（只渲染、不寫庫、不當官方收）。

    - regular：現金盤中未收 OHLC（live_session=1）
    - post：現金收＋盤後末筆疊上（live_session=1）
    - overnight＋force：開市日試盤前末筆；有就 live；沒有就回最新日K（live_session=0）
    - 週末／全日休市：只回日K官方收（live_session=0），不准盤前／盤後殘價蓋收盤
    費半指數量常為 0 → 另帶 SOXX 量代理（標 volume_proxy）。
    話筒波浪鍵 force=True：晚上也隨時重抓費半。
    """
    phase = us_tape_phase(now)
    if phase not in ("regular", "post") and not force:
        return None
    us_closed = _us_cash_calendar_closed(now)
    try:
        url = _chart_url("^SOX", interval="1d", range_="5d")
        resp = _SESSION.get(url, timeout=20)
        resp.raise_for_status()
        result = (resp.json().get("chart") or {}).get("result") or []
        if not result:
            return None
        block = result[0]
        meta = block.get("meta") or {}
        qblock = ((block.get("indicators") or {}).get("quote") or [{}])[0]
        opens = qblock.get("open") or []
        highs = qblock.get("high") or []
        lows = qblock.get("low") or []
        closes = qblock.get("close") or []
        vols = qblock.get("volume") or []
        stamps = block.get("timestamp") or []
        expected = expected_us_print_session(now)
        # 依 as_of／expected 選日K：週末查詢不准拿後來新開的柱（例：11/8 查卻拿到 11/9）
        idx = -1
        if stamps:
            for i, raw_ts in enumerate(stamps):
                try:
                    ymd = datetime.fromtimestamp(int(raw_ts), tz=NY).strftime("%Y%m%d")
                except Exception:
                    continue
                if expected and ymd <= expected:
                    idx = i
                elif not expected:
                    idx = i
        if idx < 0 and closes:
            idx = len(closes) - 1
        if idx < 0:
            return None
        # 休市黃框只認該日K官方收；meta／盤後殘價／後續交易日柱不准蓋
        cash_close = _as_float(closes[idx]) if idx < len(closes) else None
        last_px = cash_close
        if last_px is None or last_px <= 0:
            last_px = _as_float(meta.get("regularMarketPrice"))
        bar_session = ""
        try:
            bar_session = datetime.fromtimestamp(int(stamps[idx]), tz=NY).strftime(
                "%Y%m%d"
            )
        except Exception:
            bar_session = expected or ""
        meta_same_day = (not expected) or (bar_session == expected)
        if not us_closed and meta_same_day:
            meta_px = _as_float(meta.get("regularMarketPrice"))
            if meta_px is not None and meta_px > 0:
                last_px = meta_px
            if last_px is None or last_px <= 0:
                last_px = cash_close
        if last_px is None or last_px <= 0:
            return None
        # 盤前：Yahoo meta.preMarketPrice（指數有才用；仍須 >=500）
        # 週末／全日休市不准盤前殘價
        pre_from_meta = False
        if phase == "overnight" and not us_closed and meta_same_day:
            pre_px = _as_float(meta.get("preMarketPrice"))
            if pre_px is not None and pre_px >= 500:
                last_px = float(pre_px)
                pre_from_meta = True
        o = _as_float(opens[idx]) if idx < len(opens) else None
        h = _as_float(highs[idx]) if idx < len(highs) else None
        lo = _as_float(lows[idx]) if idx < len(lows) else None
        if o is None or o <= 0:
            if meta_same_day and not us_closed:
                o = _as_float(meta.get("regularMarketOpen")) or last_px
            else:
                o = last_px
        day_hi = _as_float(meta.get("regularMarketDayHigh")) if meta_same_day else None
        day_lo = _as_float(meta.get("regularMarketDayLow")) if meta_same_day else None
        if not us_closed and day_hi is not None and day_hi > 0:
            h = max(h or 0, day_hi, last_px, o)
        else:
            h = max(h or 0, last_px, o)
        if not us_closed and day_lo is not None and day_lo > 0:
            lo = min(x for x in (lo, day_lo, last_px, o) if x and x > 0)
        else:
            lo = min(x for x in (lo, last_px, o) if x and x > 0)
        vol = float(vols[idx] or 0) if idx < len(vols) else 0.0
        ts = int(stamps[idx]) if stamps else 0
        if not ts and meta_same_day:
            ts = int(meta.get("regularMarketTime") or 0)
        if not ts:
            return None
        session = datetime.fromtimestamp(ts, tz=NY).strftime("%Y%m%d")
        if expected and session != expected and not force and not us_closed:
            # 抓到的日不是此刻該有的美股交易日 → 不當盤中疊柱
            return None
        if expected and us_closed:
            session = expected
        soxx_vol = 0.0
        try:
            time.sleep(0.05)
            s_url = _chart_url("SOXX", interval="1d", range_="5d")
            s_resp = _SESSION.get(s_url, timeout=12)
            s_resp.raise_for_status()
            s_res = (s_resp.json().get("chart") or {}).get("result") or []
            if s_res:
                sq = ((s_res[0].get("indicators") or {}).get("quote") or [{}])[0]
                sv = sq.get("volume") or []
                sts = s_res[0].get("timestamp") or []
                s_idx = -1
                if sts and expected:
                    for i, raw_ts in enumerate(sts):
                        try:
                            ymd = datetime.fromtimestamp(int(raw_ts), tz=NY).strftime(
                                "%Y%m%d"
                            )
                        except Exception:
                            continue
                        if ymd <= expected:
                            s_idx = i
                if s_idx < 0 and sv:
                    s_idx = len(sv) - 1
                if s_idx >= 0 and s_idx < len(sv):
                    soxx_vol = float(sv[s_idx] or 0)
                sm = s_res[0].get("meta") or {}
                mv = _as_float(sm.get("regularMarketVolume"))
                if (
                    mv is not None
                    and mv > soxx_vol
                    and meta_same_day
                    and not us_closed
                ):
                    soxx_vol = float(mv)
        except Exception:
            logger.debug("SOXX 量代理略過", exc_info=True)
        live_flag = 1 if phase == "regular" else 0
        if pre_from_meta:
            live_flag = 1
            if expected:
                session = expected
        # 盤後／盤前：只疊 ^SOX 1 分末筆（不准用 SOXX ETF 價蓋指數）
        # 週末／全日休市：不准盤後殘價蓋官方收（話筒黃框會標成「收盤」卻是隔夜價）
        if (
            not us_closed
            and (phase in ("post", "overnight") or (force and phase != "regular"))
        ):
            ext = None
            try:
                if phase == "post":
                    ext = _fetch_post_last("^SOX")
                else:
                    # overnight＝盤前窗或深夜：先試盤前，再試盤後（剛收完）
                    ext = _fetch_pre_last("^SOX")
                    if not ext:
                        ext = _fetch_post_last("^SOX")
            except Exception:
                logger.debug("費半盤前／盤後末筆略過", exc_info=True)
                ext = None
            if ext and float(ext.get("price") or 0) > 0:
                px = float(ext["price"])
                # 防線：指數通常上千；ETF 百元級不准蓋進來
                if px >= 500:
                    last_px = px
                    h = max(float(h or 0), px, float(o or px))
                    lo = min(x for x in (lo, px, o) if x and x > 0)
                    live_flag = 1
                    if ext.get("ts"):
                        try:
                            session = datetime.fromtimestamp(
                                int(ext["ts"]), tz=NY
                            ).strftime("%Y%m%d")
                        except Exception:
                            pass
        if us_closed:
            live_flag = 0
            if cash_close is not None and cash_close > 0:
                last_px = float(cash_close)
            # 休市顯示柱鎖在 expected／該日 OHLC，不准被後續日 meta 拉歪
            o = _as_float(opens[idx]) if idx < len(opens) else last_px
            h = _as_float(highs[idx]) if idx < len(highs) else last_px
            lo = _as_float(lows[idx]) if idx < len(lows) else last_px
            if o is None or o <= 0:
                o = last_px
            h = max(h or 0, last_px, o)
            lo = min(x for x in (lo, last_px, o) if x and x > 0)
        return {
            "date": session,
            "open": float(o),
            "high": float(h),
            "low": float(lo),
            "close": float(last_px),
            "volume": float(vol),
            "volume_proxy": float(soxx_vol),
            "live_session": int(live_flag),
            "session_phase": phase,
            "symbol": "SOX",
        }
    except Exception:
        logger.exception("費半盤中疊柱抓不到")
        return None


def _fetch_post_last(sym: str) -> Optional[Dict[str, Any]]:
    url = _chart_url(sym, interval="1m", range_="1d", include_prepost=True)
    resp = _SESSION.get(url, timeout=20)
    resp.raise_for_status()
    result = (resp.json().get("chart") or {}).get("result") or []
    if not result:
        return None
    return last_post_from_block(result[0])


def _fetch_pre_last(sym: str) -> Optional[Dict[str, Any]]:
    url = _chart_url(sym, interval="1m", range_="1d", include_prepost=True)
    resp = _SESSION.get(url, timeout=20)
    resp.raise_for_status()
    result = (resp.json().get("chart") or {}).get("result") or []
    if not result:
        return None
    return last_pre_from_block(result[0])


def fetch_outer_tape(*, force: bool = False) -> Dict[str, Any]:
    """布蘭特原油／美元指數／美元兌台幣。15 分鐘內沿用；沒真數就空。"""
    now = time.monotonic()
    cached = _OUTER_CACHE.get("data") or {}
    if (
        not force
        and cached
        and now - float(_OUTER_CACHE.get("t") or 0) < 900
    ):
        return dict(cached)
    out: Dict[str, Any] = {}
    for key, sym, _lab in OUTER_SYMBOLS:
        try:
            bar = _fetch_symbol(sym, session_open=False, timeout=8)
        except Exception:
            logger.exception("外圍抓不到 %s", sym)
            continue
        out[f"{key}_px"] = bar.get("price")
        out[f"{key}_pct"] = bar.get("pct")
        out[f"{key}_chg"] = bar.get("chg")
        time.sleep(0.05)
    _OUTER_CACHE["t"] = now
    _OUTER_CACHE["data"] = out
    return dict(out)


def outer_rows(snap: Optional[Dict[str, Any]]) -> List[tuple]:
    """海選／台股大盤外圍列。沒有官方價就不上。"""
    snap = snap or {}
    rows: List[tuple] = []
    px = _as_float(snap.get("brent_px"))
    pct = _as_float(snap.get("brent_pct"))
    if px is not None and px > 0:
        bit = f"{px:.2f}美元/桶"
        if pct is not None:
            bit += f"　{pct:+.2f}%"
        rows.append(("布蘭特原油", bit))
    px = _as_float(snap.get("dx_f_px"))
    pct = _as_float(snap.get("dx_f_pct"))
    if px is not None and px > 0:
        bit = f"{px:.2f}"
        if pct is not None:
            bit += f"　{pct:+.2f}%"
        rows.append(("美元指數", bit))
    px = _as_float(snap.get("usdtwd_px"))
    pct = _as_float(snap.get("usdtwd_pct"))
    if px is not None and px > 0:
        bit = f"{px:.3f}"
        if pct is not None:
            bit += f"　{pct:+.2f}%"
            if pct >= 0.05:
                bit += "　台幣貶"
            elif pct <= -0.05:
                bit += "　台幣升"
        rows.append(("美元兌台幣", bit))
    return rows


def fetch_us_tape(now: Optional[datetime] = None) -> Dict[str, Any]:
    """抓美股現金收盤；收盤後再補盤後。盤中不抓期貨。失敗的欄位留空，不整包丟掉。"""
    phase = us_tape_phase(now)
    out: Dict[str, Any] = {
        "ok": False,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "us_phase": phase,
    }
    sessions = []
    session_open = phase == "regular"
    for key, sym, _label in SYMBOLS:
        try:
            bar = _fetch_symbol(sym, session_open=session_open)
        except Exception:
            logger.exception("美股收盤抓不到 %s", sym)
            continue
        out[f"{key}_px"] = bar.get("price")
        out[f"{key}_pct"] = bar.get("pct")
        out[f"{key}_chg"] = bar.get("chg")
        if key == "vix":
            out["vix"] = bar.get("price")
            out["vix_pct"] = bar.get("pct")
            out["vix_chg"] = bar.get("chg")
        if bar.get("session"):
            sessions.append(bar["session"])
        time.sleep(0.05)
    if phase != "regular":
        for key, sym, _label in FUTURES:
            try:
                bar = _fetch_symbol(sym, session_open=False)
            except Exception:
                logger.exception("美股盤後期貨抓不到 %s", sym)
                continue
            out[f"{key}_px"] = bar.get("price")
            out[f"{key}_pct"] = bar.get("pct")
            out[f"{key}_chg"] = bar.get("chg")
            time.sleep(0.05)
        for key, sym in POST_NAMES:
            try:
                ext = _fetch_post_last(sym)
            except Exception:
                logger.exception("美股盤後抓不到 %s", sym)
                continue
            if not ext:
                continue
            out[f"{key}_post_px"] = ext.get("price")
            out[f"{key}_post_pct"] = ext.get("pct")
            out[f"{key}_post_chg"] = ext.get("chg")
            time.sleep(0.05)
    if sessions:
        out["us_session"] = max(sessions)
    lead = _fetch_lead_group(session_open=session_open)
    if lead:
        out["us_lead_name"] = lead[0]
        out["us_lead_pct"] = lead[1]
    out["ok"] = any(out.get(k) is not None for k in ("vix", "ixic_pct", "spx_pct", "dji_pct", "nq_f_pct"))
    out["regime"] = classify_us_regime(out)
    try:
        out.update({k: v for k, v in fetch_outer_tape(force=True).items() if v is not None})
    except Exception:
        logger.exception("外圍原油／匯率抓不到")
    return out


def pick_us_lead_group(rows: List[tuple]) -> Optional[tuple]:
    """領漲＝有官方％且最大者為正。全跌就不寫，不准發明。"""
    got = [(str(n), float(p)) for n, p in rows if n and p is not None]
    if not got:
        return None
    name, pct = max(got, key=lambda x: x[1])
    if pct <= 0:
        return None
    return name, pct


def format_us_lead_line(snap: Dict[str, Any]) -> str:
    """對照類股裡昨漲最多且為正的那族。不是全美板塊第一名。"""
    name = str((snap or {}).get("us_lead_name") or "").strip()
    pct = _as_float((snap or {}).get("us_lead_pct"))
    if not name or pct is None or pct <= 0:
        return ""
    return f"美股昨漲較多　{name}"


def _fetch_lead_group(*, session_open: bool = False) -> Optional[tuple]:
    rows = []
    for name, members in _LEAD_GROUPS:
        pcts: List[float] = []
        for sym in members:
            try:
                bar = _fetch_symbol(sym, session_open=session_open)
            except Exception:
                logger.exception("美股類股抓不到 %s", sym)
                continue
            if bar.get("pct") is not None:
                pcts.append(float(bar["pct"]))
            time.sleep(0.05)
        if len(members) == 1:
            rows.append((name, pcts[0] if pcts else None))
        elif len(pcts) >= 2:
            rows.append((name, sum(pcts) / len(pcts)))
        else:
            rows.append((name, None))
    return pick_us_lead_group(rows)


def index_worst_pct(snap: Dict[str, Any]) -> Optional[float]:
    """大盤最弱的那根。盤後才把期貨續勢算進去；盤中期貨不算。"""
    vals = _floats(snap, ("dji_pct", "spx_pct", "ixic_pct"))
    phase = snap.get("us_phase") or "regular"
    if phase in ("post", "overnight"):
        vals.extend(_floats(snap, ("nq_f_pct", "es_f_pct", "ym_f_pct")))
    if not vals:
        return None
    return min(vals)


def effective_sox_pct(snap: Dict[str, Any]) -> Optional[float]:
    """費半＝現金 ^SOX 收／盤中％。

    SOXX 盤後是 ETF 代理，不准跟現金費半取較差再叫「費半％」
   （會把現金大漲改成盤後小跌，話筒全錯）。沒現金才退 SOXX 盤後。
    """
    cash = _floats(snap, ("sox_pct",))
    if cash:
        return float(cash[0])
    if (snap.get("us_phase") or "regular") in ("post", "overnight"):
        post = _floats(snap, ("soxx_post_pct",))
        if post:
            return float(post[0])
    return None


def effective_tsm_pct(snap: Dict[str, Any]) -> Optional[float]:
    vals = _floats(snap, ("tsm_pct",))
    if (snap.get("us_phase") or "regular") in ("post", "overnight"):
        vals.extend(_floats(snap, ("tsm_post_pct",)))
    return min(vals) if vals else None


def effective_nvda_pct(snap: Dict[str, Any]) -> Optional[float]:
    vals = _floats(snap, ("nvda_pct",))
    if (snap.get("us_phase") or "regular") in ("post", "overnight"):
        vals.extend(_floats(snap, ("nvda_post_pct",)))
    return min(vals) if vals else None


def electronics_night_side(snap: Dict[str, Any]) -> str:
    """台股電子鏈夜盤：漲／跌／平。沒數字回空字串。"""
    snap = snap or {}
    votes = []
    for v in (effective_sox_pct(snap), effective_tsm_pct(snap), effective_nvda_pct(snap)):
        if v is not None:
            votes.append(v)
    if not votes:
        return ""
    down = sum(1 for v in votes if v <= -1.0)
    up = sum(1 for v in votes if v >= 1.0)
    avg = sum(votes) / len(votes)
    if down >= 2 or avg <= -1.0:
        return "跌"
    if up >= 2 or avg >= 1.0:
        return "漲"
    return "平"


def classify_us_regime(snap: Dict[str, Any]) -> str:
    """中性／偏空／逆風。現金收盤為底；收盤後才看盤後續勢。期貨盤中不參與判定。"""
    worst = index_worst_pct(snap)
    vix = _as_float(snap.get("vix"))
    if vix is None and worst is None:
        return "unknown"
    vix_n = vix or 0.0
    worst_n = worst if worst is not None else 0.0
    if vix_n >= 25 or worst_n <= -2.5:
        return "risk_off"
    if vix_n >= 18 or worst_n <= -1.2:
        return "caution"
    return "ok"


def should_alert_us_drop(snap: Dict[str, Any]) -> bool:
    """大跌才通知：逆風，或指數／盤後最弱 ≤ -1.2%，或台積ADR／費半 ≤ -2%。VIX 偏高但指數沒跌不吵。"""
    if not snap:
        return False
    regime = snap.get("regime") or classify_us_regime(snap)
    if regime == "unknown":
        return False
    if regime == "risk_off":
        return True
    worst = index_worst_pct(snap)
    if worst is not None and worst <= -1.2:
        return True
    tsm = effective_tsm_pct(snap)
    sox = effective_sox_pct(snap)
    if tsm is not None and tsm <= -2.0:
        return True
    if sox is not None and sox <= -2.0:
        return True
    # SOXX 盤後代理另判（不寫進費半％）；真跌夠深才吵
    soxx_post = _as_float(snap.get("soxx_post_pct"))
    if soxx_post is not None and soxx_post <= -2.0:
        return True
    return False


def _row_from_snap(as_of: str, snap: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "as_of": as_of,
        "fetched_at": snap.get("fetched_at") or "",
        "us_session": snap.get("us_session") or "",
        "regime": snap.get("regime") or "unknown",
        "vix": snap.get("vix"),
        "vix_pct": snap.get("vix_pct"),
        "dji_pct": snap.get("dji_pct"),
        "spx_pct": snap.get("spx_pct"),
        "ixic_pct": snap.get("ixic_pct"),
        "sox_pct": snap.get("sox_pct"),
        "nq_f_pct": snap.get("nq_f_pct"),
        "tsm_pct": snap.get("tsm_pct"),
        "nvda_pct": snap.get("nvda_pct"),
        "payload": json.dumps(snap, ensure_ascii=False),
        "ok": bool(snap.get("ok")),
    }


_US_PHASE_RANK = {"regular": 0, "post": 1, "overnight": 2}


def _us_phase_rank(phase: Any) -> int:
    return int(_US_PHASE_RANK.get(str(phase or "").strip().lower(), -1))


def _us_snap_may_replace(existing: Dict[str, Any], snap: Dict[str, Any]) -> bool:
    """同一美股交易日：post/overnight 不准被 regular 回蓋。跨 session 才換日。"""
    if not existing:
        return True
    old_sess = _us_session_ymd(existing)
    new_sess = _us_session_ymd(snap)
    if old_sess and new_sess and old_sess != new_sess:
        return True
    return _us_phase_rank(snap.get("us_phase")) >= _us_phase_rank(existing.get("us_phase"))


def save_us_overnight(db_path: str, as_of: str, snap: Dict[str, Any]) -> bool:
    ensure_us_overnight_table(db_path)
    try:
        existing = load_us_overnight(db_path, as_of)
    except Exception:
        existing = {}
    if existing and not _us_snap_may_replace(existing, snap):
        logger.info(
            "us_overnight 單調鎖：略過 %s phase=%s 回蓋 %s",
            as_of,
            snap.get("us_phase"),
            existing.get("us_phase"),
        )
        return False
    row = _row_from_snap(as_of, snap)
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        INSERT INTO us_overnight(
            as_of, fetched_at, us_session, regime, vix, vix_pct,
            dji_pct, spx_pct, ixic_pct, sox_pct, nq_f_pct, tsm_pct, nvda_pct, payload
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(as_of) DO UPDATE SET
            fetched_at=excluded.fetched_at,
            us_session=excluded.us_session,
            regime=excluded.regime,
            vix=excluded.vix,
            vix_pct=excluded.vix_pct,
            dji_pct=excluded.dji_pct,
            spx_pct=excluded.spx_pct,
            ixic_pct=excluded.ixic_pct,
            sox_pct=excluded.sox_pct,
            nq_f_pct=excluded.nq_f_pct,
            tsm_pct=excluded.tsm_pct,
            nvda_pct=excluded.nvda_pct,
            payload=excluded.payload
        """,
        (
            as_of,
            row["fetched_at"],
            row["us_session"],
            row["regime"],
            row["vix"],
            row["vix_pct"],
            row["dji_pct"],
            row["spx_pct"],
            row["ixic_pct"],
            row["sox_pct"],
            row["nq_f_pct"],
            row["tsm_pct"],
            row["nvda_pct"],
            row["payload"],
        ),
    )
    conn.commit()
    conn.close()
    return True


def load_us_overnight(db_path: str, as_of: str) -> Dict[str, Any]:
    ensure_us_overnight_table(db_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM us_overnight WHERE as_of=?", (as_of,)).fetchone()
    conn.close()
    if not row:
        return {}
    data = dict(row)
    try:
        extra = json.loads(data.get("payload") or "{}")
        if isinstance(extra, dict):
            for k, v in extra.items():
                data.setdefault(k, v)
    except Exception:
        pass
    data["ok"] = data.get("regime") not in (None, "", "unknown") or data.get("vix") is not None
    return data


def expected_us_print_session(now: Optional[datetime] = None, db_path: str = None) -> str:
    """此刻話筒該對上的美股現金列日期（紐約）。

    開市日 09:30 後＝當天（盤中官方列或收盤）。開盤前＝上一開市日收盤。
    週末與全日休市退回上一開市日，不准把星期六寫成交易日。
    """
    from us_holidays import lookup_us_session, previous_trading_day

    if now is None:
        dt = datetime.now(NY)
    elif now.tzinfo is None:
        dt = now.replace(tzinfo=NY)
    else:
        dt = now.astimezone(NY)
    ymd = dt.strftime("%Y%m%d")
    kind = (lookup_us_session(ymd, db_path) or {}).get("kind") or "open"
    if kind in ("open", "early_close") and (dt.hour, dt.minute) >= (9, 30):
        return ymd
    return previous_trading_day(ymd, db_path) or ""


def _us_session_ymd(snap: Optional[Dict[str, Any]]) -> str:
    return str((snap or {}).get("us_session") or "").replace("-", "")[:8]


def _press_cache_reusable(
    cached: Optional[Dict[str, Any]], expected: str, *, max_age_sec: int = 900
) -> bool:
    """同一美股交易日、15 分鐘內剛抓過，按鍵不必再打一次。"""
    if not cached or not expected:
        return False
    if _us_session_ymd(cached) != expected:
        return False
    if cached.get("regime") in (None, "", "unknown"):
        return False
    if not any(cached.get(k) is not None for k in ("ixic_pct", "spx_pct", "dji_pct", "sox_pct")):
        return False
    fetched = str(cached.get("fetched_at") or "")
    if not fetched:
        return False
    try:
        ts = datetime.fromisoformat(fetched.replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - ts.astimezone(timezone.utc)).total_seconds()
    except Exception:
        return False
    return age >= 0 and age < max_age_sec


def refresh_us_for_market_page(
    db_path: str, tw_as_of: str, now: Optional[datetime] = None
) -> Dict[str, Any]:
    """按台股大盤：畫面前先對到最新官方美股列。

    抓失敗、或抓回來的交易日不是此刻該有的那一天，不准把較舊的％當現況。
    庫內已經是該交易日、重抓失敗時，仍用那一列（日期就是該日，不是更新的日子）。
    """
    tw = str(tw_as_of or "").replace("-", "")[:8]
    expected = expected_us_print_session(now, db_path)
    cached: Dict[str, Any] = {}
    if tw:
        try:
            cached = load_us_overnight(db_path, tw) or {}
        except Exception:
            logger.debug("台股大盤美股快取讀不到", exc_info=True)
            cached = {}
    if _press_cache_reusable(cached, expected):
        return cached
    snap: Dict[str, Any] = {}
    try:
        snap = fetch_us_tape(now) or {}
    except Exception:
        logger.exception("台股大盤按鍵美股刷新失敗")
        snap = {}
    sess = _us_session_ymd(snap)
    weekend = False
    if len(sess) == 8:
        try:
            weekend = datetime.strptime(sess, "%Y%m%d").weekday() >= 5
        except ValueError:
            weekend = True
    if snap.get("ok") and expected and sess == expected and not weekend:
        wrote = True
        if tw:
            try:
                wrote = bool(save_us_overnight(db_path, tw, snap))
            except Exception:
                # :memory: 每次連線都是新庫，建表換連線後仍沒有 us_overnight。
                # 寫不進庫不准把整頁打死；這次官方列照樣拿去畫。
                logger.exception("台股大盤美股列寫不進庫，仍用這次官方列")
                wrote = True
        if not wrote:
            return cached
        merged = dict(snap)
        merged["as_of"] = tw or expected
        merged["ok"] = True
        return merged
    if _us_session_ymd(cached) == expected and cached.get("regime") not in (None, "", "unknown"):
        return cached
    stop = _us_session_ymd(cached)
    if stop == sess and weekend:
        stop = ""
    return {
        "ok": False,
        "_press_miss": True,
        "_fallback": True,
        "us_session": stop,
        "regime": "unknown",
    }


def refresh_us_overnight(db_path: str, as_of: str, max_age_sec: int = 900) -> Dict[str, Any]:
    """早上 06:30 與手動海選都走這裡。15 分鐘內有庫就沿用，免得每次打海選狂打 Yahoo。"""
    as_of = str(as_of or "").replace("-", "")
    cached = load_us_overnight(db_path, as_of)
    wall = us_tape_phase()
    cached_phase = str(cached.get("us_phase") or "")
    need_close_overlay = bool(
        cached and wall != "regular" and _us_phase_rank(cached_phase) < _us_phase_rank(wall)
    )
    if cached.get("fetched_at") and not need_close_overlay:
        try:
            ts = datetime.fromisoformat(str(cached["fetched_at"]).replace("Z", "+00:00"))
            age = (datetime.now(timezone.utc) - ts.astimezone(timezone.utc)).total_seconds()
            if age >= 0 and age < max_age_sec and cached.get("regime") != "unknown":
                return cached
        except Exception:
            pass
    try:
        snap = fetch_us_tape()
    except Exception:
        logger.exception("美股收盤整包失敗")
        return cached
    if snap.get("ok"):
        wrote = save_us_overnight(db_path, as_of, snap)
        if not wrote:
            return cached
        merged = _row_from_snap(as_of, snap)
        merged.update(snap)
        return merged
    return cached or {**_row_from_snap(as_of, snap), **snap}


def overlay_us_after_cash_close(
    db_path: str, tw_as_of: str, now: Optional[datetime] = None
) -> Dict[str, Any]:
    """美股現金收盤後覆蓋 TW as_of 列。盤中 regular 不抓、不回蓋。"""
    phase = us_tape_phase(now)
    if phase == "regular":
        return {"ok": False, "skipped": "us_cash_open", "us_phase": phase}
    as_of = str(tw_as_of or "").replace("-", "")[:8]
    if len(as_of) != 8:
        as_of = expected_us_print_session(now, db_path)
    if not as_of:
        return {"ok": False, "skipped": "no_as_of", "us_phase": phase}
    snap = refresh_us_overnight(db_path, as_of, max_age_sec=0)
    return {
        "ok": bool(snap.get("ok")),
        "as_of": as_of,
        "us_phase": snap.get("us_phase") or phase,
        "us_session": snap.get("us_session") or "",
    }


REGIME_LABEL = {
    "ok": "大盤中性",
    "caution": "大盤偏空",
    "risk_off": "大盤逆風",
    "unknown": "美股收盤沒接到",
}


def regime_face_label(snap: Dict[str, Any] | None) -> str:
    """畫面用的判斷句。指數明顯上漲寫偏多；指數中性但費半大跌時，不要只寫大盤中性。

    caution／risk_off 的編碼仍可因 VIX 觸發，但臉不能在現金指數全綠時硬寫「大盤偏空」——
    那會跟費半／道瓊正％互打。VIX 偏高、指數仍紅＝寫清驅動是 VIX。
    """
    snap = snap or {}
    regime = str(snap.get("regime") or classify_us_regime(snap) or "unknown")
    base = REGIME_LABEL.get(regime, "美股收盤")
    sox = effective_sox_pct(snap)
    if regime == "ok" and sox is not None and sox <= -1.5:
        return "指數還中性，電子鏈逆風"
    if regime == "ok":
        cash = _floats(snap, ("dji_pct", "spx_pct", "ixic_pct"))
        if cash:
            worst_c, best_c = min(cash), max(cash)
            if best_c >= 0.6 and worst_c >= -0.3:
                return "大盤偏多"
        return base
    # caution／risk_off：只在「VIX 過閘＋現金三大未弱」才改臉。
    # 不准把期貨續勢算進「指數偏空」；VIX 未達閘（<18／<25）維持原 caution／risk_off 臉。
    vix = _as_float(snap.get("vix"))
    cash = _floats(snap, ("dji_pct", "spx_pct", "ixic_pct"))
    cash_ok = len(cash) >= 2 and min(cash) >= -0.3
    if regime == "caution" and cash_ok and vix is not None and vix >= 18:
        return "VIX偏高・指數仍偏多" if max(cash) >= 0.6 else "VIX偏高・指數未弱"
    if regime == "risk_off" and cash_ok and vix is not None and vix >= 25:
        return "VIX逆風・指數未跟跌"
    return base

_PHASE_LABEL = {
    "regular": "美股現金盤中（期指不看）",
    "post": "美股已收＋盤後交易中",
    "overnight": "美股已收＋盤後／隔夜",
}

_SECTION_INDEX_CLOSE = "指數收盤"
_SECTION_PRIOR_CLOSE = "上一收盤指數"
_SECTION_US_FUTURES = "美股盤後期貨"
_SECTION_TW_OPEN = "台股開盤前參考"

_CASH_ITEMS = (
    ("dji_pct", "dji_chg", "道瓊"),
    ("spx_pct", "spx_chg", "標普"),
    ("ixic_pct", "ixic_chg", "那斯達克"),
    ("sox_pct", "sox_chg", "費半"),
)

_FUTURES_ITEMS = (
    ("nq_f_pct", "nq_f_chg", "那斯達克期貨"),
    ("es_f_pct", "es_f_chg", "標普期貨"),
    ("ym_f_pct", "ym_f_chg", "道瓊期貨"),
)

_ADR_ITEMS = (
    ("tsm_pct", "tsm_chg", "台積美股"),
    ("nvda_pct", "nvda_chg", "輝達"),
)

_ADR_CASH_ITEMS = (
    ("tsm_pct", "tsm_chg", "台積美股收盤"),
    ("tsm_post_pct", "tsm_post_chg", "台積美股盤後"),
    ("nvda_pct", "nvda_chg", "輝達收盤"),
    ("nvda_post_pct", "nvda_post_chg", "輝達盤後"),
)

# 台股 06:30 開盤前可對照的公開源（期指夜盤待官方源；加權昨收作輔助）。
TW_REF_SYMBOLS = (
    ("twii", "^TWII", "加權昨收"),
)

_DROP_FUTURES_ITEMS = (
    ("nq_f_pct", "nq_f_chg", "那斯達克期貨"),
    ("es_f_pct", "es_f_chg", "標普期貨"),
    ("ym_f_pct", "ym_f_chg", "道瓊期貨"),
)

_DROP_TW_ITEMS = (
    ("twii_pct", "twii_chg", "加權昨收"),
    ("tsm_post_pct", "tsm_post_chg", "台積美股盤後"),
    ("nvda_post_pct", "nvda_post_chg", "輝達盤後"),
)

_LABEL_W = 8

PHASE_LABEL = _PHASE_LABEL


def _fmt_pct(val) -> str:
    if val is None:
        return "—"
    try:
        return f"{float(val):+.2f}%"
    except (TypeError, ValueError):
        return "—"


def _fmt_pts(chg, decimals: int = 2, unit: str = "點") -> str:
    if chg is None:
        return ""
    try:
        return f"{float(chg):+.{decimals}f}{unit}"
    except (TypeError, ValueError):
        return ""


def _fmt_px(px) -> str:
    if px is None:
        return ""
    try:
        return f"{float(px):.2f}"
    except (TypeError, ValueError):
        return ""


def _fmt_move(pct, chg=None, *, pts_decimals: int = 2, px=None, unit: str = "點") -> str:
    if pct is None and px is None:
        return "—"
    pct_s = _fmt_pct(pct) if pct is not None else ""
    pts_s = _fmt_pts(chg, pts_decimals, unit=unit)
    move = pct_s
    if move and pts_s:
        move = f"{move}（{pts_s}）"
    elif pts_s:
        move = pts_s
    px_s = _fmt_px(px)
    if px_s and move:
        return f"{px_s}　{move}"
    return px_s or move or "—"


def format_quote_move(snap: Dict[str, Any], pct_k: str, chg_k: str) -> str:
    unit = _STOCK_UNITS.get(pct_k, "點")
    px = None
    if unit == "美元" and pct_k.endswith("_pct"):
        px = snap.get(pct_k[:-4] + "_px")
    return _fmt_move(snap.get(pct_k), snap.get(chg_k), px=px, unit=unit)


def format_phone_usd_move(snap: Dict[str, Any], pct_k: str, chg_k: str) -> str:
    """話筒約 18 個全形字寬：價格、％、元同一行。半形空白與括號，單位寫元。"""
    if _STOCK_UNITS.get(pct_k) != "美元":
        return format_quote_move(snap, pct_k, chg_k)
    px = snap.get(pct_k[:-4] + "_px") if pct_k.endswith("_pct") else None
    bits: List[str] = []
    px_s = _fmt_px(px)
    if px_s:
        bits.append(px_s)
    if snap.get(pct_k) is not None:
        bits.append(_fmt_pct(snap.get(pct_k)))
    if snap.get(chg_k) is not None:
        pts = _fmt_pts(snap.get(chg_k), unit="元")
        if pts:
            bits.append(f"({pts})")
    return " ".join(bits) if bits else "—"


def cash_index_moves(snap: Optional[Dict[str, Any]]) -> List[tuple]:
    """美股收盤四大指數唯一出口：[(道瓊, ％＋點), ...]。

    只認 `_CASH_ITEMS`（dji/spx/ixic/sox 的 pct＋chg）。
    不准混入期貨／盤後欄。缺官方 pct 不上；缺 chg 只留％。
    海選與台股大盤必須都走這裡，％與點數逐檔相同。
    """
    out: List[tuple] = []
    if not isinstance(snap, dict):
        return out
    for pct_k, chg_k, name in _CASH_ITEMS:
        if snap.get(pct_k) is None:
            continue
        move = format_quote_move(snap, pct_k, chg_k)
        if not move or move == "—":
            continue
        out.append((name, move))
    return out


def _vix_mood(level, pct=None) -> str:
    v = _as_float(level)
    if v is None:
        return ""
    jump = _as_float(pct)
    if jump is not None and jump >= 6.0 and v < 22:
        return "跳升"
    if v < 14:
        return "極低"
    if v < 18:
        return "正常"
    if v < 22:
        return "偏緊"
    if v < 28:
        return "偏高"
    return "恐慌"


def _fmt_vix(snap: Dict[str, Any]) -> str:
    level = snap.get("vix")
    if level is None:
        return "—"
    try:
        base = f"{float(level):.2f}"
    except (TypeError, ValueError):
        return "—"
    pct = snap.get("vix_pct")
    if pct is not None:
        base = f"{base}（{_fmt_pct(pct)}）"
    mood = _vix_mood(level, pct)
    return f"{base}　{mood}" if mood else base


def _enrich_tw_open_ref(snap: Dict[str, Any], db_path: str = None) -> Dict[str, Any]:
    """台股開盤前參考：加權昨收從 index_daily；缺的欄位不硬填。"""
    if snap.get("twii_pct") is not None:
        return snap
    path = db_path or get_db_path()
    try:
        from taiwan_market import load_index_daily

        df = load_index_daily(path)
        if df.empty or len(df) < 2:
            return snap
        last = df.iloc[-1]
        prev = df.iloc[-2]
        out = dict(snap)
        out["twii_pct"] = float(last["pct_change"])
        out["twii_chg"] = float(last["close"]) - float(prev["close"])
        return out
    except Exception:
        logger.debug("加權昨收補不上", exc_info=True)
        return snap


def _quote_rows(snap: Dict[str, Any], items, *, pts_decimals: int = 2) -> list:
    """保留給測試／舊呼叫；實際排版請用 _quote_row_lines。"""
    from tg_layout import html_escape

    _ = pts_decimals
    return [(label, html_escape(format_quote_move(snap, pct_k, chg_k))) for pct_k, chg_k, label in items]


def _quote_row_lines(snap: Dict[str, Any], items, *, label_width: int = _LABEL_W) -> str:
    from stock_links import html_named
    from tg_layout import html_face, pad_label

    lines = []
    for pct_k, chg_k, label in items:
        move = html_face(format_quote_move(snap, pct_k, chg_k))
        name = html_named(label)
        if name.startswith("<a "):
            lines.append(f"{name}　{move}")
        else:
            lines.append(f"{pad_label(label, label_width)}　{move}")
    return "\n".join(lines)


def _cash_indices_block(snap: Dict[str, Any], *, holiday: bool = False) -> str:
    from tg_layout import section_eq

    body = _quote_row_lines(snap, _CASH_ITEMS)
    title = _SECTION_PRIOR_CLOSE if holiday else _SECTION_INDEX_CLOSE
    return f"{section_eq(title)}\n{body}" if body else section_eq(title)


def _post_futures_block(snap: Dict[str, Any]) -> str:
    from tg_layout import section_eq

    body = _quote_row_lines(snap, _FUTURES_ITEMS)
    return f"{section_eq('盤後期貨')}\n{body}" if body else section_eq("盤後期貨")


def _post_adr_block(snap: Dict[str, Any], *, with_cash: bool = False) -> str:
    from tg_layout import section_eq

    items = _ADR_CASH_ITEMS if with_cash else _ADR_ITEMS
    body = _quote_row_lines(snap, items)
    return f"{section_eq('台積美股')}\n{body}" if body else section_eq("台積美股")


def _us_futures_drop_block(snap: Dict[str, Any]) -> str:
    from tg_layout import section_eq

    body = _quote_row_lines(snap, _DROP_FUTURES_ITEMS)
    title = _SECTION_US_FUTURES
    return f"{section_eq(title)}\n{body}" if body else section_eq(title)


def _tw_open_ref_block(snap: Dict[str, Any]) -> str:
    from tg_layout import section_eq

    body = _quote_row_lines(snap, _DROP_TW_ITEMS)
    title = _SECTION_TW_OPEN
    return f"{section_eq(title)}\n{body}" if body else section_eq(title)


def _vix_row(snap: Dict[str, Any]) -> str:
    from stock_links import html_named
    from tg_layout import html_escape, html_face

    raw = _fmt_vix(snap)
    mood = ""
    num = raw
    if "　" in raw:
        num, mood = raw.rsplit("　", 1)
    right = html_face(num) + (f"　{html_escape(mood)}" if mood else "")
    return f"{html_named('恐慌指數')}　{right}"


def _session_label(snap: Dict[str, Any]) -> str:
    sess = snap.get("us_session") or ""
    if len(str(sess)) == 8:
        return f"{sess[:4]}/{sess[4:6]}/{sess[6:]}"
    return str(sess or "—")


def _cash_indices_line(snap: Dict[str, Any]) -> str:
    """相容舊測試／純文字摘要。"""
    return _cash_indices_block(snap).replace("<b>== ", "").replace(" ==</b>", "").replace("<code>", "").replace("</code>", "")


def _plain_quote_rows(snap: Dict[str, Any], items) -> str:
    lines = [
        f"{label}　{format_quote_move(snap, pct_k, chg_k)}"
        for pct_k, chg_k, label in items
    ]
    return "\n".join(lines)


def _post_futures_line(snap: Dict[str, Any]) -> str:
    return _plain_quote_rows(snap, _FUTURES_ITEMS)


def _post_adr_line(snap: Dict[str, Any], *, with_cash: bool = False) -> str:
    items = _ADR_CASH_ITEMS if with_cash else _ADR_ITEMS
    return _plain_quote_rows(snap, items)


def _drop_futures_line(snap: Dict[str, Any]) -> str:
    return _plain_quote_rows(snap, _DROP_FUTURES_ITEMS)


def _tw_open_ref_line(snap: Dict[str, Any]) -> str:
    return _plain_quote_rows(snap, _DROP_TW_ITEMS)


def _us_holiday_head(now: Optional[datetime] = None) -> list:
    try:
        from us_holidays import closed_us_session, holiday_banner_lines

        return holiday_banner_lines(closed_us_session(now))
    except Exception:
        logger.debug("美股休市年曆讀不到", exc_info=True)
        return []


def format_us_html(snap: Dict[str, Any], now: Optional[datetime] = None) -> str:
    if not snap:
        return ""
    from tg_layout import headline_lines, html_escape, join_sections

    label = regime_face_label(snap)
    phase = snap.get("us_phase") or "regular"
    phase_s = _PHASE_LABEL.get(phase, _SECTION_INDEX_CLOSE)
    holiday = _us_holiday_head(now)
    if holiday:
        head = headline_lines(
            "<b>美股收盤</b>",
            *[html_escape(x) for x in holiday],
            f"上一收盤判斷　{html_escape(label)}",
        )
    else:
        head = headline_lines(
            "<b>美股收盤</b>",
            f"判斷　{html_escape(label)}",
            f"階段　{html_escape(phase_s)}",
            f"美股交易日　{html_escape(_session_label(snap))}",
        )
    blocks = [
        head,
        _cash_indices_block(snap, holiday=bool(holiday)),
        _vix_row(snap),
    ]
    posted = phase in ("post", "overnight") and any(
        snap.get(k) is not None for k in ("nq_f_pct", "es_f_pct", "ym_f_pct", "tsm_post_pct", "nvda_post_pct")
    )
    if posted:
        blocks.extend([_post_futures_block(snap), _post_adr_block(snap, with_cash=True)])
    else:
        blocks.append(_post_adr_block(snap))
    lead = format_us_lead_line(snap)
    if lead:
        blocks.append(html_escape(lead))
    return join_sections(*blocks)


def format_night_plain(snap: Dict[str, Any], now: Optional[datetime] = None) -> str:
    """轉寄稿用的夜盤整塊：美股現金／盤後＋電子鏈漲跌。"""
    if not snap:
        return "＝＝夜盤判斷＝＝\n這次沒接到美股數字"
    label = regime_face_label(snap)
    phase = snap.get("us_phase") or "regular"
    phase_s = _PHASE_LABEL.get(phase, "")
    holiday = _us_holiday_head(now)
    cash_title = _SECTION_PRIOR_CLOSE if holiday else _SECTION_INDEX_CLOSE
    lines = ["＝＝夜盤判斷＝＝", *holiday]
    if holiday:
        lines.append(f"上一收盤判斷　{label}")
    else:
        lines.append(label)
        if phase_s:
            lines.append(phase_s)
    lines.extend(
        [
            f"【{cash_title}】",
            _plain_quote_rows(snap, _CASH_ITEMS),
            f"恐慌指數　{_fmt_vix(snap)}",
        ]
    )
    if phase in ("post", "overnight"):
        lines.extend(["【盤後期貨】", _post_futures_line(snap), "【台積美股】", _post_adr_line(snap, with_cash=True)])
    else:
        lines.extend(["【台積美股】", _post_adr_line(snap), "（美股現金收盤，盤中期貨不看）"])
    lead = format_us_lead_line(snap)
    if lead:
        lines.append(lead)
    if holiday:
        return "\n".join(lines)
    side = electronics_night_side(snap)
    if side:
        lines.extend(
            [
                f"電子夜盤　{side}",
                _plain_quote_rows(
                    snap,
                    (
                        ("sox_pct", "sox_chg", "費半"),
                        ("tsm_pct", "tsm_chg", "台積美股"),
                        ("nvda_pct", "nvda_chg", "輝達"),
                    ),
                ),
                "（台指期／電子期夜盤報價這次沒接公開源；電子漲跌改看費半＋台積美股＋輝達）",
            ]
        )
    else:
        lines.append("電子夜盤　沒接到費半／台積美股，這次不判斷漲跌")
    return "\n".join(lines)


def format_us_plain(snap: Dict[str, Any]) -> str:
    """短行摘要；轉寄稿請用 format_night_plain。"""
    if not snap:
        return ""
    label = regime_face_label(snap)
    phase = snap.get("us_phase") or "regular"
    extra = ""
    if phase in ("post", "overnight") and snap.get("nq_f_pct") is not None:
        extra = f" 盤後那斯達克期貨{_fmt_move(snap.get('nq_f_pct'), snap.get('nq_f_chg'))}"
    side = electronics_night_side(snap)
    elec = f" 電子夜盤{side}" if side else ""
    return (
        f"美股收盤 {label} {_cash_indices_line(snap)} "
        f"恐慌指數 {_fmt_vix(snap)}{extra}{elec}"
    )


def format_us_drop_alert(snap: Dict[str, Any], *, db_path: str = None, now: Optional[datetime] = None) -> str:
    """06:30 海選前的單獨一則：只在大跌時寄，一早打開就能看到。"""
    from tg_layout import headline_lines, html_escape, join_sections

    snap = _enrich_tw_open_ref(snap or {}, db_path)
    label = regime_face_label(snap)
    holiday = _us_holiday_head(now)
    if holiday:
        head = headline_lines(
            "一早提醒",
            "<b>美股收盤偏弱</b>",
            *[html_escape(x) for x in holiday],
            f"上一收盤判斷　{html_escape(label)}",
        )
    else:
        head = headline_lines(
            "一早提醒",
            "<b>美股收盤偏弱</b>",
            f"判斷　{html_escape(label)}",
            f"美股交易日　{html_escape(_session_label(snap))}",
        )
    blocks = [
        head,
        _cash_indices_block(snap, holiday=bool(holiday)),
        _vix_row(snap),
    ]
    phase = snap.get("us_phase") or "regular"
    if phase in ("post", "overnight") and any(
        snap.get(k) is not None for k in ("nq_f_pct", "es_f_pct", "ym_f_pct")
    ):
        blocks.append(_us_futures_drop_block(snap))
    if phase in ("post", "overnight") and any(
        snap.get(k) is not None for k in ("twii_pct", "tsm_post_pct", "nvda_post_pct")
    ):
        blocks.append(_tw_open_ref_block(snap))
    if snap.get("regime") == "risk_off":
        blocks.append(
            "06:30 海選會把當沖／隔日沖拿掉。\n"
            "佈局先看高低卡，不要因為缺口去追。"
        )
    else:
        blocks.append(
            "06:30 海選：靠近20日高與電子逆風檔會往後排、標少追。\n"
            "不是從佈局名單刪掉，也不是叫你現在下單。"
        )
    return join_sections(*blocks)


def apply_us_overnight(results: Dict[str, Any], snap: Dict[str, Any]) -> None:
    """在產業標籤之後呼叫。只往下過濾，不因為美股大漲加碼追高。"""
    if not results:
        return
    snap = snap or {}
    regime = snap.get("regime") or "unknown"
    results["_us_regime"] = regime
    sox = effective_sox_pct(snap)
    tsm = effective_tsm_pct(snap)

    def mark(item: Dict[str, Any]) -> None:
        chip = is_chip_industry(str(item.get("industry") or ""))
        if chip and sox is not None and sox <= -1.5:
            item["us_peer_headwind"] = True
        if chip and tsm is not None and tsm <= -2.0:
            item["us_peer_headwind"] = True
        if regime == "risk_off":
            item["us_risk_off"] = True
        elif regime == "caution":
            item["us_caution"] = True

    for lst in list(results.values()):
        if isinstance(lst, list):
            for item in lst:
                if isinstance(item, dict):
                    mark(item)

    def demote(x: Dict[str, Any]):
        return (
            0 if x.get("us_peer_headwind") else 1,
            0 if x.get("chase_warning") else 1,
            1 if x.get("is_s_tier") else 0,
            x.get("q60r") or 0,
        )

    layout_keys = ("leave_zero", "golden_buy", "revenue_cross", "select_01", "select_02", "select_03")
    if regime == "unknown" and sox is None and tsm is None:
        return

    def keep_intraday(x: Dict[str, Any]) -> bool:
        if x.get("us_peer_headwind"):
            return False
        if regime == "caution" and x.get("chase_warning"):
            return False
        return True

    if regime == "risk_off":
        results["day_trade"] = []
        results["overnight"] = []
    elif isinstance(results.get("day_trade"), list) or isinstance(results.get("overnight"), list):
        if isinstance(results.get("day_trade"), list):
            results["day_trade"] = [x for x in results["day_trade"] if keep_intraday(x)]
        if isinstance(results.get("overnight"), list):
            results["overnight"] = [x for x in results["overnight"] if keep_intraday(x)]
    if regime != "unknown" or sox is not None or tsm is not None:
        for k in layout_keys:
            if isinstance(results.get(k), list):
                results[k].sort(key=demote, reverse=True)
