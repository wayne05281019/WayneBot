#!/usr/bin/env python3
"""當天走勢圖 v20：今日開→收墨線臉（查股第 5 張正式入口）。

對齊 docs/intraday-v20-align-20261030.md：
價／量同一 xlim 與 x_end；不准尾端假延長（真分時結束後不畫線）；
上市櫃 xmax=13:30、興櫃=15:00。不准假資料。不是買訊。
位階標＝「當日高／當日低」（當日分K高低），不是大量區壓／撐。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sqlite3
import sys
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote as url_quote
from zoneinfo import ZoneInfo

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

logger = logging.getLogger(__name__)

TZ = ZoneInfo("Asia/Taipei")
ASOF_YMD = "20261029"


# 頭欄（股名／產業／日期戳／現價）不准放大。
# 十二宮格＝A(+30%)；走勢圖內標籤＝B(+50%)。格框／圖區尺寸不變。
_GRID_FS_SCALE = 1.30
_CHART_LABEL_FS_SCALE = 1.50


def _grid_fs(size: float) -> float:
    """十二宮格／底列字級（使用者鎖 A＝+30%）。"""
    return float(size) * float(_GRID_FS_SCALE)


def _chart_label_fs(size: float) -> float:
    """走勢圖內標籤／軸刻度字級（使用者鎖 B＝+50%）。"""
    return float(size) * float(_CHART_LABEL_FS_SCALE)

PREVIEW_SYMBOLS: Tuple[Tuple[str, str, str], ...] = (
    ("3595", "山太士", "EM"),
    ("7853", "政美應用", "EM"),
    ("2383", "台光電", "TW"),
    ("6274", "台燿", "TWO"),
    ("1303", "南亞", "TW"),
)

# v13 十檔抽測（含 2383／3595／6274 FAIL 錨＋八檔跨市）
PREVIEW_V13_SYMBOLS: Tuple[Tuple[str, str, str], ...] = (
    ("2383", "台光電", "TW"),
    ("3595", "山太士", "EM"),
    ("6274", "台燿", "TWO"),
    ("2330", "台積電", "TW"),
    ("2454", "聯發科", "TW"),
    ("2303", "聯電", "TW"),
    ("1303", "南亞", "TW"),
    ("3105", "穩懋", "TWO"),
    ("3081", "聯亞", "TWO"),
    ("7853", "政美應用", "EM"),
)

_SLUG = {
    "3595": "shantashi",
    "7853": "zhengmei",
    "2383": "taiguangdian",
    "6274": "taiyao",
    "1303": "nanya",
    "2330": "tsmc",
    "2454": "mtk",
    "2303": "umc",
    "3105": "winf",
    "3081": "lianya",
}


@dataclass
class OfficialDay:
    stock_id: str
    open: float
    high: float
    low: float
    close: float
    prev_close: float
    volume_lots: float
    turnover_k: Optional[float]  # 千元；無則 None
    avg_price: Optional[float]
    pct_change: float
    change: float
    amplitude_pct: Optional[float]
    q_avg_vol_lots: Optional[float]
    w52_high: Optional[float]
    w52_low: Optional[float]
    source: str
    close_label: str  # 收盤 / 興櫃收
    # v10+ 加欄（無真數＝None → 畫面「—」；不准假湊）
    prev_volume_lots: Optional[float] = None  # 昨成交量（張）
    prev_turnover_k: Optional[float] = None  # 昨成交金額（千元）
    trade_count: Optional[int] = None  # 保留欄；v12 格改昨額，畫面不用
    limit_up: Optional[float] = None  # v12 取消停板格
    limit_down: Optional[float] = None
    quote_clock: str = ""  # 盤中疊 live 的報價時間 HH:MM；頭欄時間戳跟報價走，不跟分時末點


@dataclass
class PathSeries:
    stock_id: str
    name: str
    market: str
    times: List[datetime]
    closes: List[float]
    volumes_lots: List[float]
    opens: List[float]
    highs: List[float]
    lows: List[float]
    path_source: str
    path_end: datetime
    gap_after: Optional[datetime]
    official: OfficialDay
    notices: List[str] = field(default_factory=list)
    fetched_at: datetime = field(default_factory=lambda: datetime.now(TZ))


def _ua() -> Dict[str, str]:
    return {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        )
    }


def _yahoo_ids(stock_id: str, market: str, db_path: Optional[str]) -> List[str]:
    from kline_hop import yahoo_chart_symbol

    primary = yahoo_chart_symbol(stock_id, db_path)
    alts: List[str] = [primary]
    for sfx in ("TW", "TWO"):
        cand = f"{stock_id}.{sfx}"
        if cand not in alts:
            alts.append(cand)
    if str(market).upper() == "EM":
        alts = sorted(alts, key=lambda s: (0 if s.endswith(".TWO") else 1, s))
    return alts


def _session_end_hm(market: str) -> int:
    return 1500 if str(market).upper() == "EM" else 1330


def _path_last_hm(path: Optional[Dict[str, Any]]) -> int:
    """路徑末根 HHMM；無則 0。"""
    if not path:
        return 0
    times = path.get("times") or []
    if not times:
        return 0
    t = times[-1]
    try:
        return int(t.hour) * 100 + int(t.minute)
    except (AttributeError, TypeError, ValueError):
        return 0


def emerging_intraday_path_complete(path: Optional[Dict[str, Any]]) -> bool:
    """興櫃當日路徑是否可當完整收盤鎖庫。

    只要午後有點就鎖死＝盤中／半截落庫會讓話筒永遠停在 14:xx。
    末根須貼近 15:00（容許尾盤無成交差幾分）。
    """
    if not path:
        return False
    if int(path.get("n_after_1330") or 0) <= 0:
        return False
    return _path_last_hm(path) >= 1455


def _densify_1m_path(
    times: List[datetime],
    opens: List[float],
    highs: List[float],
    lows: List[float],
    closes: List[float],
    vols: List[float],
    *,
    ymd: str,
    sess_end_hm: int,
) -> Dict[str, List[Any]]:
    """盤中缺分：用前一分收盤平鋪（量 0）；不跨日、不捏新價。

    v20：只補**最後一筆真分時之前**的中間缺分；不准把路徑假延長到
    session 收（上市櫃 13:30／興櫃 15:00）——否則量柱無量不畫、價線卻繼續往右。
    """
    if len(closes) < 2:
        return {
            "times": times, "opens": opens, "highs": highs,
            "lows": lows, "closes": closes, "volumes_lots": vols,
        }
    by_min: Dict[datetime, Tuple[float, float, float, float, float]] = {}
    for t, o, h, lo, c, v in zip(times, opens, highs, lows, closes, vols):
        key = t.replace(second=0, microsecond=0)
        by_min[key] = (float(o), float(h), float(lo), float(c), float(v))
    y, m, d = int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8])
    start = datetime(y, m, d, 9, 0, tzinfo=TZ)
    end_h, end_m = divmod(sess_end_hm, 100)
    end = datetime(y, m, d, end_h, end_m, tzinfo=TZ)
    out_t: List[datetime] = []
    out_o: List[float] = []
    out_h: List[float] = []
    out_l: List[float] = []
    out_c: List[float] = []
    out_v: List[float] = []
    cur = start
    last_c: Optional[float] = None
    # 先對齊到第一筆真資料，不往前捏開盤前空檔
    first_key = min(by_min.keys())
    last_key = max(by_min.keys())
    while cur < first_key:
        cur += timedelta(minutes=1)
    while cur <= end:
        if cur > last_key:
            break  # 真分時已結束：不准尾端假延長到 session 收
        if cur in by_min:
            o, h, lo, c, v = by_min[cur]
            last_c = c
            out_t.append(cur)
            out_o.append(o)
            out_h.append(h)
            out_l.append(lo)
            out_c.append(c)
            out_v.append(v)
        elif last_c is not None:
            # 僅中間缺分平鋪
            out_t.append(cur)
            out_o.append(last_c)
            out_h.append(last_c)
            out_l.append(last_c)
            out_c.append(last_c)
            out_v.append(0.0)
        cur += timedelta(minutes=1)
    return _trim_trailing_zero_vol(
        {
            "times": out_t,
            "opens": out_o,
            "highs": out_h,
            "lows": out_l,
            "closes": out_c,
            "volumes_lots": out_v,
        }
    )


def _trim_trailing_zero_vol(path: Dict[str, List[Any]]) -> Dict[str, List[Any]]:
    """裁掉尾端 vol=0 分钟：價線不准比最後一根真量柱更右（v20 對齊）。

    中間缺分平鋪的 vol=0 仍保留（後面還有真量）。只剝尾巴。
    """
    vs = path.get("volumes_lots") or []
    keys = ("times", "opens", "highs", "lows", "closes", "volumes_lots")
    while len(vs) > 1 and float(vs[-1] or 0.0) <= 0.0:
        for k in keys:
            if path.get(k):
                path[k].pop()
        vs = path["volumes_lots"]
    return path


def fetch_yahoo_1m_path(
    stock_id: str,
    market: str,
    *,
    db_path: Optional[str] = None,
    ymd: str = ASOF_YMD,
) -> Optional[Dict[str, Any]]:
    import requests
    from kline_hop import parse_yahoo_chart_bars

    last_err = ""
    sess_end = _session_end_hm(market)
    y, m, d = int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8])
    # 台北開盤前後窗 → UTC epoch，逼 Yahoo 吐完整當日 1m
    p1 = int(datetime(y, m, d, 8, 50, tzinfo=TZ).timestamp())
    p2 = int(datetime(y, m, d, 15, 10, tzinfo=TZ).timestamp())
    for yid in _yahoo_ids(stock_id, market, db_path):
        urls = [
            (
                f"https://query1.finance.yahoo.com/v8/finance/chart/{url_quote(yid, safe='')}"
                f"?interval=1m&period1={p1}&period2={p2}"
            ),
            (
                f"https://query1.finance.yahoo.com/v8/finance/chart/{url_quote(yid, safe='')}"
                f"?interval=1m&range=1d"
            ),
        ]
        for url in urls:
            try:
                resp = requests.get(url, timeout=15, headers=_ua())
                if resp.status_code != 200:
                    last_err = f"HTTP {resp.status_code}"
                    continue
                bars = parse_yahoo_chart_bars(resp.json() or {})
                times: List[datetime] = []
                closes: List[float] = []
                vols: List[float] = []
                opens: List[float] = []
                highs: List[float] = []
                lows: List[float] = []
                for b in bars:
                    t_raw = str(b.get("t") or "")
                    if len(t_raw) < 12 or not t_raw.startswith(ymd):
                        continue
                    dt = datetime.strptime(t_raw, "%Y%m%d%H%M").replace(tzinfo=TZ)
                    hm = dt.hour * 100 + dt.minute
                    if hm < 900 or hm > sess_end:
                        continue
                    c = float(b["c"])
                    times.append(dt)
                    closes.append(c)
                    vols.append(float(b.get("v") or 0.0))
                    opens.append(float(b.get("o") or c))
                    highs.append(float(b.get("h") or c))
                    lows.append(float(b.get("l") or c))
                if len(closes) < 2:
                    last_err = f"{yid} today points<{2}"
                    continue
                dense = _densify_1m_path(
                    times, opens, highs, lows, closes, vols,
                    ymd=ymd, sess_end_hm=sess_end,
                )
                return {
                    "yahoo_symbol": yid,
                    "times": dense["times"],
                    "closes": dense["closes"],
                    "volumes_lots": dense["volumes_lots"],
                    "opens": dense["opens"],
                    "highs": dense["highs"],
                    "lows": dense["lows"],
                    "source": f"yahoo:chart:1m:{yid}",
                    "raw_n": len(closes),
                    "dense_n": len(dense["closes"]),
                }
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)
                continue
    sys.stderr.write(f"[path-skip] {stock_id}: {last_err}\n")
    return None


def _parse_yahoo_utc(ts: str) -> Optional[datetime]:
    raw = str(ts or "").strip()
    if not raw:
        return None
    try:
        if raw.endswith("Z"):
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        else:
            dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TZ)
    except Exception:  # noqa: BLE001
        return None


def _aggregate_prints_to_1m(
    prints: List[Tuple[datetime, float, float]],
    *,
    ymd: str,
    sess_end_hm: int = 1500,
) -> Dict[str, List[Any]]:
    """5 秒彙整價 → 1 分 OHLC；volumeK（千股＝張）加總。"""
    buckets: Dict[datetime, List[Tuple[float, float]]] = {}
    for dt, price, vol_k in prints:
        if not dt.strftime("%Y%m%d").startswith(ymd):
            continue
        hm = dt.hour * 100 + dt.minute
        if hm < 900 or hm > sess_end_hm:
            continue
        key = dt.replace(second=0, microsecond=0)
        buckets.setdefault(key, []).append((price, vol_k))
    times: List[datetime] = []
    opens: List[float] = []
    highs: List[float] = []
    lows: List[float] = []
    closes: List[float] = []
    vols: List[float] = []
    for key in sorted(buckets.keys()):
        rows = buckets[key]
        prices = [p for p, _ in rows]
        times.append(key)
        opens.append(prices[0])
        highs.append(max(prices))
        lows.append(min(prices))
        closes.append(prices[-1])
        vols.append(sum(v for _, v in rows))
    return {
        "times": times,
        "opens": opens,
        "highs": highs,
        "lows": lows,
        "closes": closes,
        "volumes_lots": vols,
    }


def ensure_emerging_intraday_table(db_path: str) -> None:
    """興櫃 1 分路徑落庫：Yahoo priceByTimes 只有當天，隔日查要靠這裡。"""
    if not db_path:
        return
    conn = sqlite3.connect(db_path, timeout=30.0)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS emerging_intraday_1m (
                stock_id TEXT NOT NULL,
                ymd TEXT NOT NULL,
                ts TEXT NOT NULL,
                o REAL NOT NULL,
                h REAL NOT NULL,
                l REAL NOT NULL,
                c REAL NOT NULL,
                v REAL NOT NULL DEFAULT 0,
                source TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (stock_id, ymd, ts)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_em_intraday_sid_ymd "
            "ON emerging_intraday_1m(stock_id, ymd)"
        )
        conn.commit()
    finally:
        conn.close()


def _path_to_em_bars(path: Dict[str, Any]) -> List[Dict[str, Any]]:
    times = list(path.get("times") or [])
    opens = list(path.get("opens") or [])
    highs = list(path.get("highs") or [])
    lows = list(path.get("lows") or [])
    closes = list(path.get("closes") or [])
    vols = list(path.get("volumes_lots") or [])
    out: List[Dict[str, Any]] = []
    n = min(len(times), len(opens), len(highs), len(lows), len(closes), len(vols))
    for i in range(n):
        t = times[i]
        try:
            if hasattr(t, "strftime"):
                ts = t.strftime("%Y%m%d%H%M")
            else:
                ts = str(t).replace("-", "").replace(":", "").replace(" ", "")[:12]
            if len(ts) < 12:
                continue
            out.append(
                {
                    "t": ts[:12],
                    "o": float(opens[i]),
                    "h": float(highs[i]),
                    "l": float(lows[i]),
                    "c": float(closes[i]),
                    "v": float(vols[i] or 0),
                }
            )
        except (TypeError, ValueError):
            continue
    return out


def save_emerging_intraday_1m(
    db_path: str,
    stock_id: str,
    ymd: str,
    path: Dict[str, Any],
) -> int:
    """把當日興櫃 1 分路徑寫進庫；隔日查股第 5 張才能畫 13:30–15:00。"""
    sid = str(stock_id or "").strip()
    day = str(ymd or "").replace("-", "")[:8]
    if not db_path or not sid or len(day) != 8 or not day.isdigit():
        return 0
    bars = _path_to_em_bars(path)
    if len(bars) < 2:
        return 0
    # 路徑日必須對得上 ymd（Yahoo 只吐「現在這盤」）
    if not any(str(b["t"]).startswith(day) for b in bars):
        return 0
    ensure_emerging_intraday_table(db_path)
    src = str(path.get("source") or "yahoo:priceByTimes")[:120]
    written = 0
    conn = sqlite3.connect(db_path, timeout=60.0)
    try:
        for b in bars:
            ts = str(b["t"])
            if not ts.startswith(day):
                continue
            conn.execute(
                """
                INSERT INTO emerging_intraday_1m(stock_id, ymd, ts, o, h, l, c, v, source)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(stock_id, ymd, ts) DO UPDATE SET
                    o=excluded.o, h=excluded.h, l=excluded.l,
                    c=excluded.c, v=excluded.v, source=excluded.source
                """,
                (
                    sid,
                    day,
                    ts,
                    float(b["o"]),
                    float(b["h"]),
                    float(b["l"]),
                    float(b["c"]),
                    float(b["v"]),
                    src,
                ),
            )
            written += 1
        conn.commit()
    finally:
        conn.close()
    return written


def load_emerging_intraday_1m(
    db_path: str,
    stock_id: str,
    ymd: str,
) -> Optional[Dict[str, Any]]:
    """讀興櫃當日已落庫 1 分路徑；無／不足 → None。"""
    sid = str(stock_id or "").strip()
    day = str(ymd or "").replace("-", "")[:8]
    if not db_path or not sid or len(day) != 8 or not os.path.isfile(db_path):
        return None
    ensure_emerging_intraday_table(db_path)
    try:
        conn = sqlite3.connect(db_path, timeout=30.0)
        try:
            rows = conn.execute(
                """
                SELECT ts, o, h, l, c, v, source FROM emerging_intraday_1m
                WHERE stock_id=? AND ymd=?
                ORDER BY ts
                """,
                (sid, day),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    if len(rows) < 2:
        return None
    times: List[datetime] = []
    opens: List[float] = []
    highs: List[float] = []
    lows: List[float] = []
    closes: List[float] = []
    vols: List[float] = []
    src = ""
    for ts, o, h, lo, c, v, source in rows:
        raw = str(ts or "")
        if len(raw) < 12 or not raw.startswith(day):
            continue
        try:
            dt = datetime(
                int(raw[0:4]),
                int(raw[4:6]),
                int(raw[6:8]),
                int(raw[8:10]),
                int(raw[10:12]),
                tzinfo=TZ,
            )
            times.append(dt)
            opens.append(float(o))
            highs.append(float(h))
            lows.append(float(lo))
            closes.append(float(c))
            vols.append(float(v or 0))
            if source:
                src = str(source)
        except (TypeError, ValueError):
            continue
    if len(closes) < 2:
        return None
    n_after = sum(1 for t in times if t.hour * 100 + t.minute > 1330)
    return {
        "yahoo_symbol": f"{sid}.TWO",
        "times": times,
        "closes": closes,
        "volumes_lots": vols,
        "opens": opens,
        "highs": highs,
        "lows": lows,
        "source": src or f"db:emerging_intraday_1m:{sid}",
        "prints_n": len(closes),
        "pages": 0,
        "raw_1m_n": len(closes),
        "dense_n": len(closes),
        "n_after_1330": n_after,
        "path_min": min(lows),
        "path_max": max(highs),
        "from_db": True,
    }


def snapshot_emerging_intraday_day(
    db_path: str,
    ymd: str = "",
    *,
    limit: int = 80,
) -> Dict[str, Any]:
    """盤後：對當日有量興櫃抓 priceByTimes 落庫（Yahoo 隔日就沒午後了）。"""
    day = str(ymd or "").replace("-", "")[:8]
    out: Dict[str, Any] = {
        "ok": False,
        "ymd": day,
        "tried": 0,
        "saved": 0,
        "skipped": 0,
        "error": "",
    }
    if not db_path or len(day) != 8 or not day.isdigit():
        out["error"] = "bad args"
        return out
    try:
        conn = sqlite3.connect(db_path, timeout=30.0)
        try:
            rows = conn.execute(
                """
                SELECT stock_id FROM emerging_quotes
                WHERE REPLACE(CAST(date AS TEXT),'-','')=? AND COALESCE(volume,0)>0
                ORDER BY COALESCE(volume,0) DESC
                LIMIT ?
                """,
                (day, max(1, int(limit))),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        out["error"] = str(exc)
        return out
    for (sid,) in rows:
        sid = str(sid or "").strip()
        if not sid:
            continue
        out["tried"] += 1
        cached = load_emerging_intraday_1m(db_path, sid, day)
        # 半截午後不准 skip；要重抓補到近 15:00
        if emerging_intraday_path_complete(cached):
            out["skipped"] += 1
            continue
        path = fetch_yahoo_price_by_times(sid, ymd=day, yahoo_suffix="TWO")
        if path is None:
            continue
        n = save_emerging_intraday_1m(db_path, sid, day, path)
        if n > 0:
            out["saved"] += 1
        time.sleep(0.08)
    out["ok"] = True
    logger.info(
        "興櫃分時落庫 ymd=%s tried=%s saved=%s skipped=%s",
        day,
        out["tried"],
        out["saved"],
        out["skipped"],
    )
    return out


def fetch_yahoo_price_by_times(
    stock_id: str,
    *,
    ymd: str = ASOF_YMD,
    yahoo_suffix: str = "TWO",
    max_pages: int = 120,
) -> Optional[Dict[str, Any]]:
    """興櫃分時：Yahoo TW ``StockServices.priceByTimes``（約 5 秒彙整，可到 15:00）。

    面值仍走官方日表；此路徑只負責折線形狀。非官方逐筆。
    注意：API 幾乎只留「當盤」；隔日查必須先讀 emerging_intraday_1m 落庫。
    """
    import requests

    yid = f"{stock_id}.{yahoo_suffix}"
    headers = {
        **_ua(),
        "Referer": f"https://tw.stock.yahoo.com/quote/{yid}/time-sales",
        "Accept": "application/json,text/plain,*/*",
    }
    prints: List[Tuple[datetime, float, float]] = []
    offset: Optional[str] = "0"
    pages = 0
    last_err = ""
    seen_offsets: set = set()
    while offset is not None and pages < max_pages:
        if offset in seen_offsets:
            break
        seen_offsets.add(offset)
        url = (
            "https://tw.stock.yahoo.com/_td-stock/api/resource/"
            f"StockServices.priceByTimes;symbol={url_quote(yid, safe='')};offset={offset}"
        )
        try:
            resp = requests.get(url, timeout=20, headers=headers)
            if resp.status_code != 200:
                last_err = f"HTTP {resp.status_code}"
                break
            payload = resp.json() or {}
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
            break
        rows = payload.get("priceByTimes") or []
        if not isinstance(rows, list):
            last_err = "bad priceByTimes shape"
            break
        for row in rows:
            if not isinstance(row, dict):
                continue
            dt = _parse_yahoo_utc(str(row.get("time") or ""))
            if dt is None:
                continue
            try:
                price = float(str(row.get("price") or "").replace(",", ""))
            except Exception:  # noqa: BLE001
                continue
            try:
                vol_k = float(str(row.get("volumeK") or "0").replace(",", "") or "0")
            except Exception:  # noqa: BLE001
                vol_k = 0.0
            prints.append((dt, price, vol_k))
        pages += 1
        pag = payload.get("pagination") or {}
        nxt = pag.get("nextOffset")
        if nxt is None or nxt == "" or str(nxt) == str(offset):
            offset = None
        else:
            offset = str(nxt)
            time.sleep(0.05)
    if len(prints) < 2:
        sys.stderr.write(f"[priceByTimes-skip] {stock_id}: {last_err or 'points<2'}\n")
        return None
    # API 由新到舊；去重後升序
    uniq: Dict[datetime, Tuple[float, float]] = {}
    for dt, price, vol_k in prints:
        uniq[dt] = (price, vol_k)
    ordered = [(dt, uniq[dt][0], uniq[dt][1]) for dt in sorted(uniq.keys())]
    agg = _aggregate_prints_to_1m(ordered, ymd=ymd, sess_end_hm=1500)
    if len(agg["closes"]) < 2:
        sys.stderr.write(f"[priceByTimes-skip] {stock_id}: 1m bars<2\n")
        return None
    dense = _densify_1m_path(
        list(agg["times"]), list(agg["opens"]), list(agg["highs"]),
        list(agg["lows"]), list(agg["closes"]), list(agg["volumes_lots"]),
        ymd=ymd, sess_end_hm=1500,
    )
    n_after = sum(1 for t in dense["times"] if t.hour * 100 + t.minute > 1330)
    return {
        "yahoo_symbol": yid,
        "times": dense["times"],
        "closes": dense["closes"],
        "volumes_lots": dense["volumes_lots"],
        "opens": dense["opens"],
        "highs": dense["highs"],
        "lows": dense["lows"],
        "source": f"yahoo:priceByTimes:1m:{yid}",
        "prints_n": len(ordered),
        "pages": pages,
        "raw_1m_n": len(agg["closes"]),
        "dense_n": len(dense["closes"]),
        "n_after_1330": n_after,
        "path_min": min(dense["lows"]),
        "path_max": max(dense["highs"]),
    }


def fetch_intraday_path(
    stock_id: str,
    market: str,
    *,
    db_path: Optional[str] = None,
    ymd: str = ASOF_YMD,
) -> Optional[Dict[str, Any]]:
    """上市櫃＝Yahoo 1m chart；興櫃＝priceByTimes（午後可到 15:00）＋落庫回讀。"""
    if str(market).upper() == "EM":
        day = str(ymd or "").replace("-", "")[:8]
        cached = None
        if db_path and len(day) == 8:
            cached = load_emerging_intraday_1m(db_path, stock_id, day)
            # 末根貼近 15:00 才當完整日（隔日 Yahoo 常吐不出該日）
            # 半截午後（例 14:20）不准鎖死，要重抓補尾
            if emerging_intraday_path_complete(cached):
                return cached
        path = fetch_yahoo_price_by_times(stock_id, ymd=ymd, yahoo_suffix="TWO")
        if path is not None:
            if db_path:
                try:
                    save_emerging_intraday_1m(db_path, stock_id, day, path)
                except Exception:
                    logger.exception("興櫃分時落庫失敗 sid=%s ymd=%s", stock_id, day)
            return path
        if cached is not None:
            # 至少有上午／半截午後落庫也比 1m 假切 13:30 好（仍可能 gap）
            return cached
        sys.stderr.write(f"[em-fallback-1m] {stock_id}: priceByTimes miss → chart 1m\n")
    return fetch_yahoo_1m_path(stock_id, market, db_path=db_path, ymd=ymd)


def _hist_stats(stock_id: str, market: str, db_path: str, *, ymd: str) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """回 (q_avg_vol_lots, w52_high, w52_low)；庫無則 None。含當日官方高低時由呼叫端再併。"""
    if not db_path or not os.path.isfile(db_path):
        return None, None, None
    table = "emerging_quotes" if str(market).upper() == "EM" else "daily_quotes"
    # 52 週窗：約 365 曆日
    y, m, d = int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8])
    from datetime import date, timedelta

    start = (date(y, m, d) - timedelta(days=365)).strftime("%Y%m%d")
    try:
        conn = sqlite3.connect(db_path, timeout=8.0)
        try:
            vol_rows = conn.execute(
                f"""
                SELECT volume FROM {table}
                WHERE stock_id=? AND volume>0
                  AND REPLACE(CAST(date AS TEXT),'-','') <= ?
                ORDER BY REPLACE(CAST(date AS TEXT),'-','') DESC LIMIT 60
                """,
                (stock_id, ymd),
            ).fetchall()
            qavg = (None,)
            w52 = conn.execute(
                f"""
                SELECT MAX(high), MIN(low) FROM {table}
                WHERE stock_id=? AND high>0 AND low>0
                  AND REPLACE(CAST(date AS TEXT),'-','') >= ?
                  AND REPLACE(CAST(date AS TEXT),'-','') <= ?
                """,
                (stock_id, start, ymd),
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None, None, None
    from wayne_navigator import qty60_lots_from_series

    vols = [r[0] for r in reversed(vol_rows)] if vol_rows else []
    q = float(qty60_lots_from_series(vols)) if vols else None
    hi = float(w52[0]) if w52 and w52[0] is not None else None
    lo = float(w52[1]) if w52 and w52[1] is not None else None
    return q, hi, lo


def _amp(high: float, low: float, prev: float) -> Optional[float]:
    if prev <= 0:
        return None
    return (high - low) / prev * 100.0


def _prev_day_vol_turn_db(
    stock_id: str, market: str, db_path: str, *, ymd: str
) -> Tuple[Optional[float], Optional[float]]:
    """上一開市日官方量（張）＋額（千元）。庫無則 (None, None)；不准編造。"""
    if not db_path or not os.path.isfile(db_path):
        return None, None
    table = "emerging_quotes" if str(market).upper() == "EM" else "daily_quotes"
    try:
        conn = sqlite3.connect(db_path, timeout=8.0)
        try:
            row = conn.execute(
                f"""
                SELECT volume, turnover_k FROM {table}
                WHERE stock_id=?
                  AND REPLACE(CAST(date AS TEXT),'-','') < ?
                ORDER BY REPLACE(CAST(date AS TEXT),'-','') DESC
                LIMIT 1
                """,
                (stock_id, ymd),
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None, None
    if not row:
        return None, None
    vol: Optional[float] = None
    to_k: Optional[float] = None
    try:
        if row[0] is not None and float(row[0]) > 0:
            vol = float(row[0])
    except (TypeError, ValueError):
        vol = None
    try:
        if row[1] is not None and float(row[1]) > 0:
            to_k = float(row[1])
    except (TypeError, ValueError):
        to_k = None
    return vol, to_k


def _prev_volume_lots_db(
    stock_id: str, market: str, db_path: str, *, ymd: str
) -> Optional[float]:
    """相容舊呼叫：只回昨量。"""
    vol, _to = _prev_day_vol_turn_db(stock_id, market, db_path, ymd=ymd)
    return vol


_EM_DAY_CACHE: Dict[str, List[dict]] = {}


def fetch_official_em(stock_id: str, *, ymd: str, db_path: str) -> Optional[OfficialDay]:
    import time
    from emerging_quotes import fetch_emerging_csv_day

    rows = _EM_DAY_CACHE.get(ymd)
    if rows is None:
        last_err = ""
        for attempt in range(4):
            try:
                _as_of, rows = fetch_emerging_csv_day(ymd)
                if rows:
                    _EM_DAY_CACHE[ymd] = rows
                    break
                last_err = "empty"
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)
                rows = None
            time.sleep(1.2 * (attempt + 1))
        if not rows:
            sys.stderr.write(f"[em-miss] {stock_id}: {last_err}\n")
            return None
    hit = next((r for r in rows if str(r.get("stock_id")) == stock_id), None)
    if not hit or hit.get("no_trade"):
        return None
    o = float(hit["open"])
    h = float(hit["high"])
    lo = float(hit["low"])
    c = float(hit["close"])
    pct = float(hit.get("pct_change") or 0.0)
    prev = o if o > 0 else (c / (1.0 + pct / 100.0) if pct != -100 else c)
    chg = c - prev
    qavg, w52h, w52l = _hist_stats(stock_id, "EM", db_path, ymd=ymd)
    if w52h is not None:
        w52h = max(w52h, h)
    else:
        w52h = h
    if w52l is not None:
        w52l = min(w52l, lo)
    else:
        w52l = lo
    avg = float(hit["avg_price"]) if hit.get("avg_price") not in (None, "") else c
    to_k = float(hit["turnover_k"]) if hit.get("turnover_k") not in (None, "") else None
    # 興櫃：昨量／昨額＝庫內上一開市日；無則格「—」（不准捏）
    prev_vol, prev_to = _prev_day_vol_turn_db(stock_id, "EM", db_path, ymd=ymd)
    return OfficialDay(
        stock_id=stock_id,
        open=o,
        high=h,
        low=lo,
        close=c,
        prev_close=prev,
        volume_lots=float(hit.get("volume") or 0.0),
        turnover_k=to_k,
        avg_price=avg,
        pct_change=pct,
        change=chg,
        amplitude_pct=_amp(h, lo, prev),
        q_avg_vol_lots=qavg,
        w52_high=w52h,
        w52_low=w52l,
        source=str(hit.get("source") or "tpex_esb_csv"),
        close_label="興櫃收",
        prev_volume_lots=prev_vol,
        prev_turnover_k=prev_to,
        trade_count=None,
        limit_up=None,
        limit_down=None,
    )


def fetch_official_twse(stock_id: str, *, ymd: str, db_path: str) -> Optional[OfficialDay]:
    import requests

    url = (
        "https://www.twse.com.tw/exchangeReport/STOCK_DAY"
        f"?response=json&date={ymd}&stockNo={stock_id}"
    )
    resp = requests.get(url, timeout=15, headers=_ua())
    if resp.status_code != 200:
        return None
    data = resp.json() or {}
    if str(data.get("stat") or "") != "OK":
        return None
    # 必須零墊月／日：int 去零會讓 11/3 對不上證交所「115/11/03」→
    # 每月 1–9 日官方列整段 miss → 查股第 5 張當天走勢默默缺圖。
    mmdd = f"{int(ymd[4:6]):02d}/{int(ymd[6:8]):02d}"
    rows = list(data.get("data") or [])
    row = None
    row_idx = -1
    for i, r in enumerate(rows):
        d0 = str(r[0]).replace("／", "/")
        if d0.endswith(mmdd) or mmdd in d0:
            row = r
            row_idx = i
            break
    if not row:
        return None

    def _f(s: str) -> float:
        return float(str(s).replace(",", "").strip())

    o, h, lo, c = _f(row[3]), _f(row[4]), _f(row[5]), _f(row[6])
    chg_raw = str(row[7]).replace(",", "").replace("＋", "+").replace("－", "-").replace("X", "").strip()
    try:
        chg = float(chg_raw) if chg_raw not in ("", "+", "-") else 0.0
    except ValueError:
        chg = 0.0
    prev = c - chg
    vol_shares = _f(row[1])
    turnover_ntd = _f(row[2])
    pct = (chg / prev * 100.0) if prev else 0.0
    # 昨量／昨額：同月 STOCK_DAY 上一列；缺則庫（不准捏）
    prev_vol: Optional[float] = None
    prev_to: Optional[float] = None
    if row_idx > 0:
        try:
            prev_vol = _f(rows[row_idx - 1][1]) / 1000.0
            if prev_vol <= 0:
                prev_vol = None
        except (TypeError, ValueError, IndexError):
            prev_vol = None
        try:
            prev_to = _f(rows[row_idx - 1][2]) / 1000.0
            if prev_to <= 0:
                prev_to = None
        except (TypeError, ValueError, IndexError):
            prev_to = None
    if prev_vol is None or prev_to is None:
        db_vol, db_to = _prev_day_vol_turn_db(stock_id, "TW", db_path, ymd=ymd)
        if prev_vol is None:
            prev_vol = db_vol
        if prev_to is None:
            prev_to = db_to
    qavg, w52h, w52l = _hist_stats(stock_id, "TW", db_path, ymd=ymd)
    if w52h is not None:
        w52h = max(w52h, h)
    else:
        w52h = h
    if w52l is not None:
        w52l = min(w52l, lo)
    else:
        w52l = lo
    avg = (turnover_ntd / vol_shares) if vol_shares > 0 else None
    return OfficialDay(
        stock_id=stock_id,
        open=o,
        high=h,
        low=lo,
        close=c,
        prev_close=prev,
        volume_lots=vol_shares / 1000.0,
        turnover_k=turnover_ntd / 1000.0,
        avg_price=avg,
        pct_change=pct,
        change=chg,
        amplitude_pct=_amp(h, lo, prev),
        q_avg_vol_lots=qavg,
        w52_high=w52h,
        w52_low=w52l,
        source="twse:STOCK_DAY",
        close_label="收盤",
        prev_volume_lots=prev_vol,
        prev_turnover_k=prev_to,
        trade_count=None,
        limit_up=None,
        limit_down=None,
    )


def fetch_official_tpex(stock_id: str, *, ymd: str, db_path: str) -> Optional[OfficialDay]:
    """上櫃當日與昨量昨額只讀庫內官方日表，不再繞庫打 OpenAPI。"""
    if not db_path or not os.path.isfile(db_path):
        return None
    day = str(ymd or "").replace("-", "")[:8]
    try:
        conn = sqlite3.connect(db_path, timeout=8.0)
        try:
            rows = conn.execute(
                """
                SELECT REPLACE(CAST(date AS TEXT),'-','') AS d,
                       open, high, low, close, volume, pct_change, avg_price
                FROM daily_quotes
                WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','')<=?
                ORDER BY d DESC LIMIT 2
                """,
                (stock_id, day),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    if not rows or str(rows[0][0]) != day:
        return None
    _d, o, h, lo, c, vol, pct, avg = rows[0]
    o, h, lo, c = float(o or 0), float(h or 0), float(lo or 0), float(c or 0)
    vol_lots = float(vol or 0)
    prev = float(rows[1][4] or 0) if len(rows) > 1 else 0.0
    if prev > 0:
        chg = c - prev
        pct = chg / prev * 100.0
    else:
        chg = 0.0
        pct = float(pct or 0)
    prev_vol = float(rows[1][5] or 0) if len(rows) > 1 else None
    prev_to = None
    qavg, w52h, w52l = _hist_stats(stock_id, "TWO", db_path, ymd=ymd)
    if w52h is not None:
        w52h = max(w52h, h)
    else:
        w52h = h
    if w52l is not None:
        w52l = min(w52l, lo)
    else:
        w52l = lo
    return OfficialDay(
        stock_id=stock_id,
        open=o,
        high=h,
        low=lo,
        close=c,
        prev_close=prev,
        volume_lots=vol_lots,
        turnover_k=None,
        avg_price=float(avg) if avg else None,
        pct_change=pct,
        change=chg,
        amplitude_pct=_amp(h, lo, prev),
        q_avg_vol_lots=qavg,
        w52_high=w52h,
        w52_low=w52l,
        source="tpex:mainboard_daily_close",
        close_label="收盤",
        prev_volume_lots=prev_vol,
        prev_turnover_k=prev_to,
        trade_count=None,
        limit_up=None,
        limit_down=None,
    )


def overlay_official_day_with_live(
    off: OfficialDay,
    live: Optional[Dict[str, Any]],
    *,
    path_last: Optional[float] = None,
) -> OfficialDay:
    """盤中把即時報價疊進官方日欄。

    上櫃／上市「日收盤」API 在 13:30 前常仍吐「昨收」整列；分時路徑已是今日，
    頭欄／現價標若仍釘昨收 → 線在 1005、標寫 1115（6274）。live 有真數才疊；
    不准捏。路徑仍只認真分時。
    """
    if off is None or not isinstance(live, dict):
        return off
    if not (live.get("is_realtime") or live.get("is_live")):
        return off
    try:
        close = float(live.get("close") or 0)
    except (TypeError, ValueError):
        close = 0.0
    if close <= 0:
        return off
    try:
        prev = float(
            live.get("yesterday_close") or live.get("prev_close") or 0
        )
    except (TypeError, ValueError):
        prev = 0.0
    try:
        o = float(live.get("open") or 0)
        hi = float(live.get("high") or 0)
        lo = float(live.get("low") or 0)
        vol = float(live.get("volume") or 0)
    except (TypeError, ValueError):
        o = hi = lo = vol = 0.0
    if o <= 0 or hi <= 0 or lo <= 0:
        # 缺開高低就不疊整列（只改收會跟區間互打）
        return off
    # 昨收日收 API 吐昨整列：off.close ≈ live.昨收
    stale_yest = False
    if prev > 0:
        tol = max(0.02, abs(prev) * 1e-4)
        stale_yest = abs(float(off.close) - prev) <= tol
    # 已與 live 同價且非昨收列 → 不必重疊
    if (
        not stale_yest
        and abs(float(off.close) - close) <= max(0.02, abs(close) * 1e-4)
        and abs(float(off.open) - o) <= max(0.02, abs(o) * 1e-4)
    ):
        return off
    if prev <= 0:
        prev = float(off.prev_close) if float(off.prev_close) > 0 else close
    chg = float(live.get("change") or 0)
    try:
        pct = float(live.get("pct_change") or live.get("change_pct") or 0)
    except (TypeError, ValueError):
        pct = 0.0
    if prev > 0 and (
        abs(chg) < 1e-12
        or abs((close - prev) - chg) > max(0.05, abs(prev) * 1e-3)
    ):
        chg = close - prev
        pct = (chg / prev * 100.0) if prev else 0.0
    # 日收 API 若是昨列：其量／額＝昨量昨額，疊完當 prev_*
    if stale_yest:
        prev_vol = float(off.volume_lots) if float(off.volume_lots) > 0 else off.prev_volume_lots
        prev_to = (
            float(off.turnover_k)
            if off.turnover_k is not None and float(off.turnover_k) > 0
            else off.prev_turnover_k
        )
    else:
        prev_vol = off.prev_volume_lots
        prev_to = off.prev_turnover_k
    vol_lots = vol if vol > 0 else float(off.volume_lots)
    try:
        from live_quote import lookup_price_label

        lab = lookup_price_label(live) or "現價"
    except Exception:
        lab = "現價"
    # 盤後或已是官方收：量／額認日 K，不准留盤中最後一筆累加
    keep_official_vol = lab in ("收盤", "興櫃收") and not stale_yest and float(off.volume_lots) > 0
    if keep_official_vol:
        vol_lots = float(off.volume_lots)
    turnover_k = off.turnover_k if keep_official_vol else None
    w52h = off.w52_high
    w52l = off.w52_low
    if w52h is not None:
        w52h = max(float(w52h), hi, close)
    else:
        w52h = max(hi, close)
    if w52l is not None:
        w52l = min(float(w52l), lo, close)
    else:
        w52l = min(lo, close)
    # 路徑末價僅作對質日誌；畫面 OHLC 認 live
    if path_last is not None:
        try:
            pl = float(path_last)
            if pl > 0 and abs(pl - close) > max(1.0, abs(close) * 0.03):
                logger.info(
                    "第5張 live 與分時末價偏離 stock=%s live=%.4f path=%.4f",
                    off.stock_id,
                    close,
                    pl,
                )
        except (TypeError, ValueError):
            pass
    src = str(off.source or "").strip()
    if "+live" not in src:
        src = f"{src}+live" if src else "live_quote"
    return replace(
        off,
        open=o,
        high=hi,
        low=lo,
        close=close,
        prev_close=prev,
        volume_lots=vol_lots,
        turnover_k=turnover_k,  # 盤中無額；盤後留官方日 K 成交金額
        avg_price=None,
        pct_change=pct,
        change=chg,
        amplitude_pct=_amp(hi, lo, prev),
        w52_high=w52h,
        w52_low=w52l,
        source=src,
        close_label=lab,
        prev_volume_lots=prev_vol,
        prev_turnover_k=prev_to,
        quote_clock=_live_clock(live),
    )


def _live_clock(live: Optional[Dict[str, Any]]) -> str:
    """即時報價時間 HH:MM（MIS／Yahoo update_time）；沒有就空。"""
    if not isinstance(live, dict):
        return ""
    t = str(live.get("update_time") or live.get("time") or "").strip()
    if len(t) >= 5 and t[2] == ":" and t[:2].isdigit() and t[3:5].isdigit():
        return t[:5]
    return ""


PATH_LAG_NOTE_MIN = 5


def path_lag_note(path_end: Optional[datetime], quote_clock: str) -> str:
    """分時線末點落後報價 ≥5 分：標「分時線資料至 HH:MM（延遲）」。"""
    if path_end is None or not quote_clock:
        return ""
    try:
        qh, qm = int(quote_clock[:2]), int(quote_clock[3:5])
    except (TypeError, ValueError):
        return ""
    pe = path_end.astimezone(TZ) if getattr(path_end, "tzinfo", None) else path_end
    lag = (qh * 60 + qm) - (pe.hour * 60 + pe.minute)
    if lag < PATH_LAG_NOTE_MIN:
        return ""
    return f"分時線資料至 {pe.strftime('%H:%M')}（延遲）"


def apply_live_quote_to_series(
    series: Optional[PathSeries],
    live: Optional[Dict[str, Any]],
) -> Optional[PathSeries]:
    """查股第 5 張：有盤中 live 就疊官方日欄；無真 live 不動。"""
    if series is None or not isinstance(live, dict):
        return series
    path_last = None
    if series.closes:
        try:
            path_last = float(series.closes[-1])
        except (TypeError, ValueError, IndexError):
            path_last = None
    new_off = overlay_official_day_with_live(
        series.official, live, path_last=path_last
    )
    if new_off is series.official:
        return series
    notices = _detect_notices(
        list(series.times),
        list(series.closes),
        list(series.volumes_lots),
        new_off,
        market=series.market,
    )
    return replace(series, official=new_off, notices=notices)


def official_day_from_live(
    stock_id: str,
    live: Dict[str, Any],
    *,
    db_path: str,
    ymd: str,
    market: str = "",
) -> Optional[OfficialDay]:
    """盤中尚無今日日收列時，用即時報價組官方日欄骨架（不准捏價）。"""
    if not isinstance(live, dict):
        return None
    if not (live.get("is_realtime") or live.get("is_live")):
        return None
    try:
        close = float(live.get("close") or 0)
        o = float(live.get("open") or 0)
        hi = float(live.get("high") or 0)
        lo = float(live.get("low") or 0)
        prev = float(live.get("yesterday_close") or live.get("prev_close") or 0)
        vol = float(live.get("volume") or 0)
    except (TypeError, ValueError):
        return None
    if close <= 0 or o <= 0 or hi <= 0 or lo <= 0 or prev <= 0:
        return None
    chg = float(live.get("change") or (close - prev))
    try:
        pct = float(live.get("pct_change") or live.get("change_pct") or 0)
    except (TypeError, ValueError):
        pct = (chg / prev * 100.0) if prev else 0.0
    if abs((close - prev) - chg) > max(0.05, abs(prev) * 1e-3):
        chg = close - prev
        pct = (chg / prev * 100.0) if prev else 0.0
    mkt = str(market or "").strip().upper() or "TW"
    qavg, w52h, w52l = _hist_stats(stock_id, mkt, db_path, ymd=ymd)
    if w52h is not None:
        w52h = max(float(w52h), hi, close)
    else:
        w52h = max(hi, close)
    if w52l is not None:
        w52l = min(float(w52l), lo, close)
    else:
        w52l = min(lo, close)
    try:
        from live_quote import lookup_price_label

        lab = lookup_price_label(live) or "現價"
    except Exception:
        lab = "現價"
    # 昨量：庫內上一開市日（有才填）
    prev_vol, prev_to = _prev_day_vol_turn_db(stock_id, mkt, db_path, ymd=ymd)
    return OfficialDay(
        stock_id=str(stock_id),
        open=o,
        high=hi,
        low=lo,
        close=close,
        prev_close=prev,
        volume_lots=vol if vol > 0 else 0.0,
        turnover_k=None,
        avg_price=None,
        pct_change=pct,
        change=chg,
        amplitude_pct=_amp(hi, lo, prev),
        q_avg_vol_lots=qavg,
        w52_high=w52h,
        w52_low=w52l,
        source="live_quote",
        close_label=lab,
        prev_volume_lots=prev_vol,
        prev_turnover_k=prev_to,
        quote_clock=_live_clock(live),
    )


def resolve_session_official_day(
    stock_id: str,
    market: str,
    *,
    ymd: str,
    db_path: str,
    live_quote: Optional[Dict[str, Any]] = None,
) -> Optional[OfficialDay]:
    """取第 5 張官方日欄：今日日收 →（缺）上一日收＋live 疊 →（再缺）純 live。"""
    off = fetch_official(stock_id, market, ymd=ymd, db_path=db_path)
    if off is not None:
        return off
    live = live_quote if isinstance(live_quote, dict) else None
    if live is None:
        return None
    prev = ""
    try:
        from tw_holidays import previous_tw_trading_day

        prev = str(previous_tw_trading_day(ymd, db_path) or "").replace("-", "")[:8]
    except Exception:
        prev = ""
    if prev and prev != ymd:
        scaffold = fetch_official(stock_id, market, ymd=prev, db_path=db_path)
        if scaffold is not None:
            merged = overlay_official_day_with_live(scaffold, live)
            if merged is not None and float(merged.close) > 0:
                logger.info(
                    "第5張官方日列缺今日，改上一日＋live stock=%s ymd=%s prev=%s",
                    stock_id,
                    ymd,
                    prev,
                )
                return merged
    built = official_day_from_live(
        stock_id, live, db_path=db_path, ymd=ymd, market=market
    )
    if built is not None:
        logger.info(
            "第5張官方日列缺今日，改純 live stock=%s ymd=%s", stock_id, ymd
        )
    return built


def fetch_official(stock_id: str, market: str, *, ymd: str, db_path: str) -> Optional[OfficialDay]:
    import time

    m = str(market).upper()
    last: Optional[OfficialDay] = None
    for attempt in range(3):
        try:
            if m == "EM":
                last = fetch_official_em(stock_id, ymd=ymd, db_path=db_path)
            elif m == "TWO":
                last = fetch_official_tpex(stock_id, ymd=ymd, db_path=db_path)
            else:
                last = fetch_official_twse(stock_id, ymd=ymd, db_path=db_path)
            if last is not None:
                return last
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(f"[official-retry] {stock_id} {attempt}: {exc}\n")
            time.sleep(1.5 * (attempt + 1))
    return last


def _fmt_face(v: float) -> str:
    from wayne_navigator import _fmt_price

    return _fmt_price(v)


def _fmt_turnover(turnover_k: float) -> str:
    """千元 → 億／萬可讀。"""
    ntd = float(turnover_k) * 1000.0
    if ntd >= 1e8:
        return f"{ntd / 1e8:.2f}億".rstrip("0").rstrip(".")
    if ntd >= 1e4:
        return f"{ntd / 1e4:.2f}萬".rstrip("0").rstrip(".")
    return f"{ntd:,.0f}"


def _fmt_lots(v: float) -> str:
    return f"{int(round(float(v))):,}張"


def _rects_overlap(
    a: Tuple[float, float, float, float],
    b: Tuple[float, float, float, float],
    *,
    pad: float = 0.0,
) -> bool:
    """軸座標盒 (x0,x1,y0,y1) 是否互壓。"""
    return not (
        a[1] + pad < b[0]
        or b[1] + pad < a[0]
        or a[3] + pad < b[2]
        or b[3] + pad < a[2]
    )


def _estimate_label_rect(
    cx: float, cy: float, text: str, *, fs: float, x_span: float, y_span: float, kind: str
) -> Tuple[float, float, float, float]:
    """粗估標盒（資料座標）。dot＝實心原點；chip＝舊雙行圓章；full＝完整標。

    full 佔位隨字級放大（B＝+50% 時不准低估，否則會壓到股價刻度／折線）。
    """
    n = max(len(text), 1)
    if kind == "dot":
        # 實心原點：極小佔位
        half_x = max(x_span * 0.008, 2.2)
        half_y = max(y_span * 0.008, abs(cy) * 0.0018, 0.35)
    elif kind == "chip":
        half_x = max(x_span * 0.028, 6.5)
        half_y = max(y_span * 0.028, abs(cy) * 0.0045, 1.2)
    else:
        # 基準約 8.5pt；字級變大 → 盒變大（與 _chart_label_fs 同軌）
        fs_boost = max(float(fs) / 8.5, 1.0)
        half_x = max(x_span * (0.018 + 0.007 * min(n, 14)), 10.0) * fs_boost
        half_y = max(
            y_span * (0.022 + 0.0015 * max(float(fs) - 8.0, 0)),
            abs(cy) * 0.0035,
            1.0,
        ) * fs_boost
    return (cx - half_x, cx + half_x, cy - half_y, cy + half_y)


def _y_price_tick_band(
    ax, *, x_span: float, y_span: float
) -> Tuple[float, float, float, float]:
    """左側股價區間刻度禁區（資料座標）：智能完整標不准壓進此帶。

    刻度在外框內、軸左 gutter（完整可讀，不准被框線切字）；禁區＝整條左欄。
    """
    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    pad = max(0.0, -float(x0))
    # 右緣≈開盤；整條左 gutter 留給刻度，智能標不准進來
    clear_x1 = float(x0) + max(pad, float(x_span) * 0.045, 10.0)
    clear_x1 = min(clear_x1, float(x_span) * 0.07)
    return (float(x0), float(clear_x1), float(y0), float(y1))


def _path_hits_rect(
    xs, ys, rect: Tuple[float, float, float, float], *, y_pad: float
) -> bool:
    """價折線是否穿進標盒（圓章錨點允許貼線，完整標不准）。"""
    import numpy as np

    x0, x1, y0, y1 = rect
    arr_x = np.asarray(xs, dtype=float)
    arr_y = np.asarray(ys, dtype=float)
    mask = (arr_x >= x0) & (arr_x <= x1)
    if not np.any(mask):
        return False
    for y in arr_y[mask]:
        if (y0 - y_pad) <= float(y) <= (y1 + y_pad):
            return True
    return False


def _orient(ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> float:
    return (by - ay) * (cx - bx) - (bx - ax) * (cy - by)


def _on_segment(
    ax: float, ay: float, bx: float, by: float, cx: float, cy: float, *, eps: float = 1e-9
) -> bool:
    return (
        min(ax, bx) - eps <= cx <= max(ax, bx) + eps
        and min(ay, by) - eps <= cy <= max(ay, by) + eps
    )


def _segments_cross(
    a0: Tuple[float, float],
    a1: Tuple[float, float],
    b0: Tuple[float, float],
    b1: Tuple[float, float],
    *,
    share_ok: bool = True,
) -> bool:
    """兩條錨→標虛線是否相交（共端點可允許，其餘真交＝閱讀干擾）。"""
    ax, ay = float(a0[0]), float(a0[1])
    bx, by = float(a1[0]), float(a1[1])
    cx, cy = float(b0[0]), float(b0[1])
    dx, dy = float(b1[0]), float(b1[1])
    if share_ok:
        for p in ((ax, ay), (bx, by)):
            for q in ((cx, cy), (dx, dy)):
                if abs(p[0] - q[0]) < 1e-9 and abs(p[1] - q[1]) < 1e-9:
                    return False
    o1 = _orient(ax, ay, bx, by, cx, cy)
    o2 = _orient(ax, ay, bx, by, dx, dy)
    o3 = _orient(cx, cy, dx, dy, ax, ay)
    o4 = _orient(cx, cy, dx, dy, bx, by)
    if o1 * o2 < 0 and o3 * o4 < 0:
        return True
    if abs(o1) < 1e-12 and _on_segment(ax, ay, bx, by, cx, cy):
        return True
    if abs(o2) < 1e-12 and _on_segment(ax, ay, bx, by, dx, dy):
        return True
    if abs(o3) < 1e-12 and _on_segment(cx, cy, dx, dy, ax, ay):
        return True
    if abs(o4) < 1e-12 and _on_segment(cx, cy, dx, dy, bx, by):
        return True
    return False


def _connector_crosses_any(
    anchor: Tuple[float, float],
    label: Tuple[float, float],
    used: Sequence[Tuple[Tuple[float, float], Tuple[float, float]]],
) -> bool:
    for u0, u1 in used:
        if _segments_cross(anchor, label, u0, u1):
            return True
    return False


def _level_anchors(
    xs, ys, highs, lows, opens, off: OfficialDay
) -> List[Tuple[str, str, float, float, str, float]]:
    """回 (短名, 完整國字, x, 錨y走線價, color_key, 標文價錢)。

    v16：錨 y **必須**落在價線該分鐘點（不准飄空白）；標文價錢仍用官方開高低收／均。
    均＝找 |收盤路徑−今日均價| 最小的那根分钟；錨＝(該分 x, 該分走線價)，標文寫官方均價。
    """
    import numpy as np

    xa = np.asarray(xs, dtype=float)
    ya = np.asarray(ys, dtype=float)
    ha = np.asarray(highs, dtype=float)
    la = np.asarray(lows, dtype=float)
    oa = np.asarray(opens, dtype=float) if opens is not None else ya
    n = len(ya)
    out: List[Tuple[str, str, float, float, str, float]] = []
    if n == 0:
        return out
    # 錨 y 只認走線收 ya[i]（圖上畫的折線）；分K高／低／開只用來挑「哪一分」、標文仍寫官方價。
    # 舊：錨用 ha／la／oa → 點懸在線上／線下空白。
    # 標名用「當日高／當日低」：不是大量區壓撐，不准同字異義（2026-11-19 使用者鎖）。
    i_hi = int(np.nanargmax(ha)) if np.any(np.isfinite(ha)) else int(np.argmax(ya))
    out.append(("高", "當日高", float(xa[i_hi]), float(ya[i_hi]), "up", float(off.high)))
    out.append(("開", "開盤", float(xa[0]), float(ya[0]), "open", float(off.open)))
    i_lo = int(np.nanargmin(la)) if np.any(np.isfinite(la)) else int(np.argmin(ya))
    out.append(("低", "當日低", float(xa[i_lo]), float(ya[i_lo]), "dn", float(off.low)))
    close_px = float(off.close)
    avg = float(off.avg_price) if off.avg_price and float(off.avg_price) > 0 else None
    merge_avg_close = (
        avg is not None and _fmt_face(avg) == _fmt_face(close_px)
    )
    end_full = "收盤" if str(off.close_label or "") in ("收盤", "興櫃收") else "現價"
    end_short = "收" if end_full == "收盤" else "現"
    if merge_avg_close:
        merged = "均＝收" if end_full == "收盤" else "均＝現"
        out.append(("均", merged, float(xa[-1]), float(ya[-1]), "close", close_px))
    else:
        if avg is not None:
            # 有均價：路徑只留均收距。收盤已在頂欄，不再在線上重複一顆。
            i_avg = int(np.argmin(np.abs(ya - avg)))
            bias = (close_px / avg - 1.0) * 100.0
            out.append((
                "均",
                f"均 {_fmt_face(avg)} 收距{bias:+.1f}%",
                float(xa[i_avg]), float(ya[i_avg]), "avg", avg,
            ))
        else:
            # 盤後疊價會清掉均價：線末端仍要標收盤／現價。
            out.append((end_short, end_full, float(xa[-1]), float(ya[-1]), "close", close_px))
    return out


def _collect_event_marks(
    series: PathSeries, xs, ys, prev: float
) -> List[Tuple[float, float, str, str]]:
    """破昨收／急殺／爆量候選：(x, y, 國字, color_key)。尚未避讓。"""
    import numpy as np

    marks: List[Tuple[float, float, str, str]] = []
    seen_ge = False
    for x, y in zip(xs, ys):
        px = float(y)
        if px >= prev:
            seen_ge = True
            continue
        if seen_ge:
            marks.append((float(x), px, "破昨收", "dn"))
        else:
            pct = (px / prev - 1.0) * 100.0 if prev else 0.0
            marks.append((float(x), px, f"跳空開低 {pct:+.1f}%", "dn"))
        break
    if len(ys) >= 8:
        gap_cut = None
        if series.gap_after is not None:
            gap_cut = (series.gap_after.hour - 9) * 60 + series.gap_after.minute
        best = None
        for i in range(len(ys)):
            for j in range(i + 1, len(ys)):
                mins = float(xs[j] - xs[i])
                if mins > 20:
                    break
                if mins < 8:
                    continue
                if gap_cut is not None and float(xs[j]) >= gap_cut - 5:
                    continue
                drop = (float(ys[j]) - float(ys[i])) / float(ys[i]) if ys[i] else 0.0
                if drop <= -0.05 and (best is None or drop < best[0]):
                    best = (drop, float(xs[j]), float(ys[j]))
        if best is not None:
            marks.append((best[1], best[2], "急殺", "dn"))
    vs = np.asarray(series.volumes_lots, dtype=float)
    if len(vs) and float(np.max(vs)) > 0:
        med = float(np.median(vs[vs > 0])) if np.any(vs > 0) else 0.0
        i = int(np.argmax(vs))
        if med > 0 and vs[i] >= med * 6:
            marks.append(
                (
                    float(xs[i]),
                    float(ys[i]),
                    "爆量",
                    "up" if ys[i] >= prev else "dn",
                )
            )
    # 近鄰去重（同名／同窗）
    kept: List[Tuple[float, float, str, str]] = []
    for m in marks:
        if any(abs(m[0] - k[0]) < 14 and m[2] == k[2] for k in kept):
            continue
        kept.append(m)
    return kept[:3]


def _paint_smart_level_labels(
    ax,
    xs,
    ys,
    highs,
    lows,
    opens,
    off: OfficialDay,
    *,
    close_col: str,
    up: str,
    dn: str,
    ink: str,
    paper: str,
    events: Optional[Sequence[Tuple[float, float, str, str]]] = None,
) -> Dict[str, Any]:
    """v14 方案 B：實心原點錨＋短虛線淨空完整標；事件標同閘避讓。

    硬閘：完整標（含破昨收／爆量／急殺）互不壓、不壓價線；必要位階標不省略。
    均＝現已併則 required 少 1。不准線上大方框。
    """
    from ink_chart_theme import fp
    import numpy as np

    x0, x1 = ax.get_xlim()
    y0, y1 = ax.get_ylim()
    x_span = max(float(x1 - x0), 1.0)
    y_span = max(float(y1 - y0), 1.0)
    color_map = {
        "up": up,
        "dn": dn,
        "open": "#E2E8F0",
        "close": close_col,
        "avg": "#FBBF24",
        "ink": ink,
    }

    anchors = _level_anchors(xs, ys, highs, lows, opens, off)
    # v21：錨鎖走線；標文進空白；虛線同側同角，重疊／壓線／虛線交錯才翻邊。
    adj_anchors: List[Tuple[str, str, float, float, str, float]] = [
        (short, full, float(ax_), float(ay_), ck, float(lp))
        for short, full, ax_, ay_, ck, lp in anchors
    ]

    # 股價區間刻度禁區（main #737）：完整標不准壓左欄刻度
    tick_band = _y_price_tick_band(ax, x_span=x_span, y_span=y_span)
    tick_clear_x = float(tick_band[1])

    import numpy as np

    ya_arr = np.asarray(ys, dtype=float)
    y_mid_path = float(np.nanmedian(ya_arr)) if len(ya_arr) else 0.5 * (y0 + y1)
    # 路徑上方／下方空白：標籤預設往空白較大的那一側（不准預設貼線）
    room_up = float(y1 - y_mid_path)
    room_dn = float(y_mid_path - y0)
    prefer_side_up = room_up >= room_dn
    # 水平：左半錨往右、右半往左（同角簇，減少扇形亂射）
    x_mid = 0.5 * (x0 + x1)

    def _offset_cands(axp: float, ayp: float, *, side_up: bool) -> List[Tuple[float, float]]:
        """先同側同角短虛線；翻邊／對側水平排後面（只在重疊時才用到）。"""
        # 同角：略斜 25°～40° 視覺簇；水平分量依錨左右
        h_sign = 1.0 if axp < x_mid else -1.0
        v_sign = 1.0 if side_up else -1.0
        primary: List[Tuple[float, float]] = []
        flip: List[Tuple[float, float]] = []
        late: List[Tuple[float, float]] = []
        for dist_frac, ang_deg in (
            (0.09, 28), (0.11, 32), (0.13, 36), (0.15, 30),
            (0.10, 22), (0.12, 40), (0.16, 34), (0.08, 26),
            (0.18, 38), (0.20, 42), (0.14, 24),
        ):
            rad = ang_deg * 3.14159265 / 180.0
            dx = h_sign * x_span * dist_frac * abs(__import__("math").cos(rad))
            dy = v_sign * y_span * dist_frac * abs(__import__("math").sin(rad))
            primary.append((axp + dx, ayp + dy))
            # 翻邊＝垂直反向；水平仍同向（同角族）
            flip.append((axp + dx, ayp - dy))
            # 對側水平＝最後才翻水平向（避免扇形亂射，但可解擠）
            late.append((axp - dx, ayp + dy))
            late.append((axp - dx, ayp - dy))
        # 再備：水平同側大步／對側水平（最後才用）
        for dx_f in (0.10, 0.14, 0.18, 0.22):
            primary.append((axp + h_sign * x_span * dx_f, ayp + v_sign * y_span * 0.04))
            flip.append((axp + h_sign * x_span * dx_f, ayp - v_sign * y_span * 0.04))
            late.append((axp - h_sign * x_span * dx_f, ayp + v_sign * y_span * 0.10))
            late.append((axp - h_sign * x_span * dx_f, ayp - v_sign * y_span * 0.10))
        # 角落淨空：軸框四角附近（極擠時）
        for cx, cy in (
            (x0 + x_span * 0.08, y1 - y_span * 0.06),
            (x1 - x_span * 0.08, y1 - y_span * 0.06),
            (x0 + x_span * 0.08, y0 + y_span * 0.06),
            (x1 - x_span * 0.08, y0 + y_span * 0.06),
            (x0 + x_span * 0.20, y1 - y_span * 0.10),
            (x1 - x_span * 0.20, y0 + y_span * 0.10),
        ):
            late.append((cx, cy))
        return primary + flip + late

    occupied: List[Tuple[float, float, float, float]] = [tick_band]
    used_connectors: List[Tuple[Tuple[float, float], Tuple[float, float]]] = []
    placed_meta: List[Dict[str, Any]] = []
    path_pad = y_span * 0.014
    box_pad = y_span * 0.010
    pending: List[Dict[str, Any]] = []

    for idx, (short, full, axp, ayp, ck, label_price) in enumerate(adj_anchors):
        col = color_map.get(ck, ink)
        px = _fmt_face(label_price)
        chip_txt = ""
        full_txt = str(full) if (ck == "avg" or (px and px in str(full))) else f"{full} {px}"
        chip_ay = float(ayp)
        chip_rect = _estimate_label_rect(
            axp, chip_ay, "·", fs=6.0, x_span=x_span, y_span=y_span, kind="dot"
        )
        _ = idx
        full_fs_options = tuple(_chart_label_fs(x) for x in (9.5, 8.5, 7.5, 7.0))
        chosen: Optional[Tuple[float, float, float, Tuple[float, float, float, float]]] = None
        cands = _offset_cands(axp, chip_ay, side_up=prefer_side_up)
        for full_fs in full_fs_options:
            for lx, ly in cands:
                if not (x0 + x_span * 0.02 <= lx <= x1 - x_span * 0.02):
                    continue
                if not (y0 + y_span * 0.03 <= ly <= y1 - y_span * 0.03):
                    continue
                # 完整標中心至少在刻度禁區右側
                if lx < tick_clear_x + x_span * 0.02:
                    continue
                # 標盒必須離線：空白處；貼線／壓線淘汰
                dist = ((lx - axp) ** 2 + ((ly - chip_ay) / max(y_span / x_span, 1e-6)) ** 2) ** 0.5
                if dist > x_span * 0.40:
                    continue
                if abs(ly - chip_ay) < y_span * 0.035 and abs(lx - axp) < x_span * 0.06:
                    continue  # 太貼錨＝像壓在線上
                rect = _estimate_label_rect(
                    lx, ly, full_txt, fs=full_fs, x_span=x_span, y_span=y_span, kind="full"
                )
                if rect[0] < tick_clear_x:
                    continue
                if any(_rects_overlap(rect, o, pad=box_pad) for o in occupied):
                    continue
                if _rects_overlap(rect, chip_rect, pad=box_pad):
                    continue
                if _path_hits_rect(xs, ys, rect, y_pad=path_pad):
                    continue
                if _connector_crosses_any((axp, chip_ay), (lx, ly), used_connectors):
                    continue
                chosen = (lx, ly, full_fs, rect)
                break
            if chosen is not None:
                break

        if chosen is None:
            full_fs = _chart_label_fs(7.0)
            fallback = None
            best_pen = 1e18
            hard_ok = None
            for lx, ly in cands:
                for extra_dx in (0.0, x_span * 0.08, -x_span * 0.08, x_span * 0.14, -x_span * 0.14):
                    for extra_dy in (
                        0.0, y_span * 0.10, -y_span * 0.10, y_span * 0.16, -y_span * 0.16,
                        y_span * 0.22, -y_span * 0.22,
                    ):
                        lx2 = min(max(lx + extra_dx, tick_clear_x + x_span * 0.02), x1 - x_span * 0.02)
                        ly2 = min(max(ly + extra_dy, y0 + y_span * 0.03), y1 - y_span * 0.03)
                        rect = _estimate_label_rect(
                            lx2, ly2, full_txt, fs=full_fs, x_span=x_span, y_span=y_span, kind="full"
                        )
                        if rect[0] < tick_clear_x:
                            continue
                        ov = sum(1 for o in occupied if _rects_overlap(rect, o, pad=box_pad * 0.5))
                        ph = 1 if _path_hits_rect(xs, ys, rect, y_pad=path_pad * 0.5) else 0
                        cr = 1 if _connector_crosses_any(
                            (axp, chip_ay), (lx2, ly2), used_connectors
                        ) else 0
                        flip_pen = 0 if ((ly2 >= chip_ay) == prefer_side_up) else 6
                        pen = ov * 40 + ph * 30 + cr * 24 + flip_pen + abs(lx2 - axp) / x_span
                        if ov == 0 and ph == 0 and cr == 0:
                            hard_ok = (lx2, ly2, full_fs, rect)
                            break
                        if pen < best_pen:
                            best_pen = pen
                            fallback = (lx2, ly2, full_fs, rect)
                    if hard_ok is not None:
                        break
                if hard_ok is not None:
                    break
            chosen = hard_ok if hard_ok is not None else fallback
            if chosen is None:
                # 必要位階標不准省略：貼刻度禁區右側淨空
                lx = min(max(axp + x_span * 0.14, tick_clear_x + x_span * 0.04), x1 - x_span * 0.04)
                ly = min(max(chip_ay + (y_span * 0.10 if prefer_side_up else -y_span * 0.10), y0 + y_span * 0.05), y1 - y_span * 0.05)
                rect = _estimate_label_rect(
                    lx, ly, full_txt, fs=full_fs, x_span=x_span, y_span=y_span, kind="full"
                )
                if rect[0] < tick_clear_x:
                    lx = tick_clear_x + (rect[1] - rect[0]) * 0.55
                    rect = _estimate_label_rect(
                        lx, ly, full_txt, fs=full_fs, x_span=x_span, y_span=y_span, kind="full"
                    )
                chosen = (lx, ly, full_fs, rect)

        assert chosen is not None
        lx, ly, full_fs, full_rect = chosen
        occupied.append(chip_rect)
        occupied.append(full_rect)
        used_connectors.append(((float(axp), float(chip_ay)), (float(lx), float(ly))))
        pending.append(
            {
                "kind": "level",
                "short": short,
                "full": full,
                "full_txt": full_txt,
                "chip_txt": "",
                "price": float(ayp),
                "label_price": float(label_price),
                "col": col,
                "anchor": (float(axp), float(chip_ay)),
                "label": (float(lx), float(ly)),
                "fs": full_fs,
                "chip_fs": 0.0,
                "chip_rect": chip_rect,
                "full_rect": full_rect,
            }
        )

    # v15：事件＝次層；急殺與撐互斥（撐優先不動，急殺掃對側／上方）
    support_rects = [p["full_rect"] for p in pending if p.get("full") == "當日低"]
    support_ys = [float(p["price"]) for p in pending if p.get("full") == "當日低"]
    for eidx, (ex, ey, elab, eck) in enumerate(list(events or [])):
        ecol = color_map.get(eck, ink)
        full_txt = str(elab)
        is_kill = full_txt == "急殺"
        chip_ay = float(ey)
        chip_rect = _estimate_label_rect(
            float(ex), chip_ay, "·", fs=6.0, x_span=x_span, y_span=y_span, kind="dot"
        )
        # 事件同主側同角；急殺若黏撐才允許翻邊候選（已在 cands 後段）
        full_fs_options = tuple(_chart_label_fs(x) for x in ((9.0, 8.0, 7.5, 7.0) if is_kill else (9.5, 8.5, 7.5, 7.0)))
        chosen_e: Optional[Tuple[float, float, float, Tuple[float, float, float, float]]] = None
        cands = _offset_cands(float(ex), float(ey), side_up=prefer_side_up)
        if is_kill and support_ys:
            sy = support_ys[0]
            # 撐與急殺同錨鄰：優先拉開垂直距離，但仍先吃同側
            cands = sorted(
                cands,
                key=lambda p: (
                    0 if ((p[1] >= ey) == prefer_side_up) else 1,
                    0 if abs(p[1] - sy) > y_span * 0.10 else 1,
                    abs(p[1] - ey) + abs(p[0] - ex) * 0.25,
                ),
            )
        _ = eidx

        def _hits_support(rect: Tuple[float, float, float, float]) -> bool:
            # 急殺：互斥墊加厚＋中心距下限（視覺勿貼撐）
            pad = box_pad * (2.4 if is_kill else 0.8)
            if any(_rects_overlap(rect, sr, pad=pad) for sr in support_rects):
                return True
            if is_kill and support_rects:
                rcx = 0.5 * (rect[0] + rect[1])
                rcy = 0.5 * (rect[2] + rect[3])
                for sr in support_rects:
                    scx = 0.5 * (sr[0] + sr[1])
                    scy = 0.5 * (sr[2] + sr[3])
                    dy = abs(rcy - scy) / max(y_span, 1e-9)
                    dx = abs(rcx - scx) / max(x_span, 1e-9)
                    if dy < 0.12 and dx < 0.18:
                        return True
            return False

        for full_fs in full_fs_options:
            for lx, ly in cands:
                if not (x0 + x_span * 0.02 <= lx <= x1 - x_span * 0.02):
                    continue
                if not (y0 + y_span * 0.03 <= ly <= y1 - y_span * 0.03):
                    continue
                rect = _estimate_label_rect(
                    lx, ly, full_txt, fs=full_fs, x_span=x_span, y_span=y_span, kind="full"
                )
                if any(_rects_overlap(rect, o, pad=box_pad) for o in occupied):
                    continue
                if _rects_overlap(rect, chip_rect, pad=box_pad):
                    continue
                if _hits_support(rect):
                    continue
                if _path_hits_rect(xs, ys, rect, y_pad=path_pad):
                    continue
                if _connector_crosses_any((float(ex), float(chip_ay)), (lx, ly), used_connectors):
                    continue
                if abs(ly - chip_ay) < y_span * 0.035 and abs(lx - ex) < x_span * 0.06:
                    continue
                chosen_e = (lx, ly, full_fs, rect)
                break
            if chosen_e is not None:
                break
        if chosen_e is None:
            full_fs = _chart_label_fs(7.0)
            best_pen = 1e18
            fallback_e = None
            hard_ok_e = None
            extra_cands = list(cands)
            if is_kill:
                # 仍偏主側空白；重疊才吃翻邊（已在 cands 後段）
                v = 1.0 if prefer_side_up else -1.0
                extra_cands = [
                    (ex + x_span * 0.18, ey + v * y_span * 0.16),
                    (ex - x_span * 0.18, ey + v * y_span * 0.16),
                    (tick_clear_x + x_span * 0.08, ey + v * y_span * 0.18),
                    (x1 - x_span * 0.12, ey + v * y_span * 0.18),
                    (ex + x_span * 0.22, y1 - y_span * 0.08),
                    (ex - x_span * 0.22, y1 - y_span * 0.08),
                ] + extra_cands
            for lx, ly in extra_cands:
                for extra_dy in (0.0, y_span * 0.14, y_span * 0.22, -y_span * 0.10, -y_span * 0.18):
                    for extra_dx in (0.0, x_span * 0.12, -x_span * 0.12, x_span * 0.20, -x_span * 0.20):
                        lx2 = min(max(lx + extra_dx, x0 + x_span * 0.02), x1 - x_span * 0.02)
                        ly2 = min(max(ly + extra_dy, y0 + y_span * 0.03), y1 - y_span * 0.03)
                        rect = _estimate_label_rect(
                            lx2, ly2, full_txt, fs=full_fs, x_span=x_span, y_span=y_span, kind="full"
                        )
                        if _hits_support(rect):
                            continue
                        ov = sum(1 for o in occupied if _rects_overlap(rect, o, pad=box_pad * 0.5))
                        ph = 1 if _path_hits_rect(xs, ys, rect, y_pad=path_pad * 0.5) else 0
                        cr = 1 if _connector_crosses_any(
                            (float(ex), float(chip_ay)), (lx2, ly2), used_connectors
                        ) else 0
                        flip_pen = 0 if ((ly2 >= chip_ay) == prefer_side_up) else 8
                        pen = ov * 40 + ph * 30 + cr * 24 + flip_pen + abs(lx2 - ex) / x_span
                        if ov == 0 and ph == 0 and cr == 0:
                            hard_ok_e = (lx2, ly2, full_fs, rect)
                            break
                        if pen < best_pen:
                            best_pen = pen
                            fallback_e = (lx2, ly2, full_fs, rect)
                    if hard_ok_e is not None:
                        break
                if hard_ok_e is not None:
                    break
            chosen_e = hard_ok_e if hard_ok_e is not None else fallback_e
        if chosen_e is None:
            continue
        lx, ly, full_fs, full_rect = chosen_e
        occupied.append(chip_rect)
        occupied.append(full_rect)
        used_connectors.append(((float(ex), float(chip_ay)), (float(lx), float(ly))))
        pending.append(
            {
                "kind": "event",
                "short": full_txt[:1],
                "full": full_txt,
                "full_txt": full_txt,
                "chip_txt": "",
                "price": float(ey),
                "col": ecol,
                "anchor": (float(ex), float(chip_ay)),
                "label": (float(lx), float(ly)),
                "fs": full_fs,
                "chip_fs": 0.0,
                "chip_rect": chip_rect,
                "full_rect": full_rect,
            }
        )

    def _try_set_full(k: int, lx: float, ly: float) -> bool:
        rect2 = _estimate_label_rect(
            lx, ly, pending[k]["full_txt"],
            fs=pending[k]["fs"], x_span=x_span, y_span=y_span, kind="full",
        )
        if _rects_overlap(rect2, pending[k]["chip_rect"], pad=box_pad * 0.3):
            return False
        for t, p in enumerate(pending):
            if t == k:
                continue
            if _rects_overlap(rect2, p["full_rect"], pad=box_pad * 0.5):
                return False
            if _rects_overlap(rect2, p["chip_rect"], pad=box_pad * 0.3):
                return False
        if _path_hits_rect(xs, ys, rect2, y_pad=path_pad * 0.5):
            return False
        # 虛線交錯：對其他標的最終錨→標
        others = [
            (tuple(p["anchor"]), tuple(p["label"]))
            for t, p in enumerate(pending) if t != k
        ]
        if _connector_crosses_any(tuple(pending[k]["anchor"]), (lx, ly), others):
            return False
        pending[k]["label"] = (lx, ly)
        pending[k]["full_rect"] = rect2
        return True

    def _is_support(p: Dict[str, Any]) -> bool:
        return p.get("kind") == "level" and p.get("full") == "當日低"

    def _is_event_kill(p: Dict[str, Any]) -> bool:
        return p.get("kind") == "event" and p.get("full") == "急殺"

    # 安置後 nudge：互壓推開；撐優先不動（急殺／事件讓路）
    def _nudge_fulls() -> None:
        for _round in range(40):
            moved = False
            for i in range(len(pending)):
                for j in range(i + 1, len(pending)):
                    if not _rects_overlap(
                        pending[i]["full_rect"], pending[j]["full_rect"], pad=box_pad * 0.55
                    ):
                        continue
                    # 撐 vs 急殺／事件：只移事件
                    movers: List[Tuple[int, float]] = []
                    if _is_support(pending[i]) and pending[j].get("kind") == "event":
                        movers = [(j, 1.0)]
                    elif _is_support(pending[j]) and pending[i].get("kind") == "event":
                        movers = [(i, 1.0)]
                    elif pending[i].get("kind") == "event" and pending[j].get("kind") == "level":
                        movers = [(i, 1.0)]
                    elif pending[j].get("kind") == "event" and pending[i].get("kind") == "level":
                        movers = [(j, 1.0)]
                    else:
                        order = (i, j) if pending[i]["price"] >= pending[j]["price"] else (j, i)
                        movers = [(order[0], 1.0), (order[1], -1.0)]
                    step = y_span * (0.055 if any(_is_event_kill(pending[k]) for k, _ in movers) else 0.04)
                    for k, sign in movers:
                        if _is_support(pending[k]):
                            continue  # 撐絕對不動
                        lx, ly = pending[k]["label"]
                        # 急殺優先往上／對側
                        if _is_event_kill(pending[k]):
                            targets = [
                                (lx, min(ly + y_span * 0.10, y1 - y_span * 0.04)),
                                (lx + x_span * 0.10, min(ly + y_span * 0.08, y1 - y_span * 0.04)),
                                (lx - x_span * 0.10, min(ly + y_span * 0.08, y1 - y_span * 0.04)),
                                (lx + x_span * 0.14, ly + sign * step),
                                (lx - x_span * 0.14, ly + sign * step),
                            ]
                        else:
                            ly2 = min(max(ly + sign * step, y0 + y_span * 0.03), y1 - y_span * 0.03)
                            targets = [
                                (lx, ly2),
                                (
                                    min(max(lx + sign * x_span * 0.05, x0 + x_span * 0.02), x1 - x_span * 0.02),
                                    ly2,
                                ),
                            ]
                        for tx, ty in targets:
                            tx = min(max(tx, x0 + x_span * 0.02), x1 - x_span * 0.02)
                            ty = min(max(ty, y0 + y_span * 0.03), y1 - y_span * 0.03)
                            if _try_set_full(k, tx, ty):
                                moved = True
                                break
            for k, p in enumerate(pending):
                if _is_support(p):
                    continue
                if not _path_hits_rect(xs, ys, p["full_rect"], y_pad=path_pad * 0.45):
                    continue
                lx, ly = p["label"]
                targets = [
                    (lx, y1 - y_span * 0.06),
                    (lx, y0 + y_span * 0.06),
                    (lx + x_span * 0.06, y1 - y_span * 0.08),
                    (lx - x_span * 0.06, y0 + y_span * 0.08),
                    (lx + x_span * 0.08, ly + y_span * 0.06),
                    (lx - x_span * 0.08, ly - y_span * 0.06),
                ]
                for tx, ty in targets:
                    tx = min(max(tx, x0 + x_span * 0.02), x1 - x_span * 0.02)
                    ty = min(max(ty, y0 + y_span * 0.03), y1 - y_span * 0.03)
                    if _try_set_full(k, tx, ty):
                        moved = True
                        break
            if not moved:
                break

    _nudge_fulls()

    # v15 建議：開／均／現水平拉開；均／開垂直呼吸；開＞高勿與壓擠
    def _by_full(name: str) -> Optional[int]:
        for i, p in enumerate(pending):
            if p.get("kind") == "level" and p.get("full") == name:
                return i
        return None

    def _by_short(name: str) -> Optional[int]:
        for i, p in enumerate(pending):
            if p.get("kind") == "level" and p.get("short") == name:
                return i
        return None

    i_open = _by_full("開盤")
    i_avg = _by_full("均") or _by_full("均＝現") or _by_full("均＝收")
    i_close = (
        _by_full("現價")
        or _by_full("收盤")
        or (_by_full("均＝現") if i_avg is None else None)
        or (_by_full("均＝收") if i_avg is None else None)
    )
    i_press = _by_full("當日高")
    # 價極近：左開／中均／右現
    if i_open is not None and i_avg is not None and i_close is not None and i_open != i_close:
        prices = [pending[i]["price"] for i in (i_open, i_avg, i_close)]
        if max(prices) - min(prices) <= max(abs(prices[0]) * 0.012, y_span * 0.08):
            targets_x = [
                (i_open, x0 + x_span * 0.14),
                (i_avg, (x0 + x1) * 0.50),
                (i_close, x1 - x_span * 0.12),
            ]
            for k, tx in targets_x:
                lx, ly = pending[k]["label"]
                _try_set_full(k, tx, ly)
    # 均／開盤垂直拉開
    if i_open is not None and i_avg is not None and i_open != i_avg:
        if _rects_overlap(
            pending[i_open]["full_rect"], pending[i_avg]["full_rect"], pad=box_pad * 1.2
        ) or abs(pending[i_open]["label"][1] - pending[i_avg]["label"][1]) < y_span * 0.07:
            lx, ly = pending[i_avg]["label"]
            _try_set_full(
                i_avg,
                min(lx + x_span * 0.06, x1 - x_span * 0.04),
                max(ly - y_span * 0.08, y0 + y_span * 0.05),
            )
    # 興櫃開＞高：開盤標勿與壓擠
    if (
        i_open is not None
        and i_press is not None
        and float(off.open) > float(off.high)
    ):
        if _rects_overlap(
            pending[i_open]["full_rect"], pending[i_press]["full_rect"], pad=box_pad * 1.0
        ):
            lx, ly = pending[i_open]["label"]
            _try_set_full(
                i_open,
                min(max(lx - x_span * 0.10, x0 + x_span * 0.03), x1 - x_span * 0.04),
                min(ly + y_span * 0.06, y1 - y_span * 0.04),
            )

    # 最終修理：仍壓線／互壓 → 角落／大步空白再試（撐優先不動）
    def _needs_repair(k: int) -> bool:
        r = pending[k]["full_rect"]
        if _path_hits_rect(xs, ys, r, y_pad=path_pad * 0.5):
            return True
        for t, p in enumerate(pending):
            if t == k:
                continue
            if _rects_overlap(r, p["full_rect"], pad=box_pad * 0.25):
                return True
        others = [
            (tuple(p["anchor"]), tuple(p["label"]))
            for t, p in enumerate(pending) if t != k
        ]
        return _connector_crosses_any(
            tuple(pending[k]["anchor"]), tuple(pending[k]["label"]), others
        )

    repair_spots = [
        (x0 + x_span * 0.10, y1 - y_span * 0.07),
        (x1 - x_span * 0.10, y1 - y_span * 0.07),
        (x0 + x_span * 0.10, y0 + y_span * 0.07),
        (x1 - x_span * 0.10, y0 + y_span * 0.07),
        (x0 + x_span * 0.22, y1 - y_span * 0.12),
        (x1 - x_span * 0.22, y0 + y_span * 0.12),
        (x0 + x_span * 0.30, y1 - y_span * 0.08),
        (x1 - x_span * 0.30, y0 + y_span * 0.08),
        ((x0 + x1) * 0.5, y1 - y_span * 0.06),
        ((x0 + x1) * 0.5, y0 + y_span * 0.06),
    ]
    for _ in range(3):
        fixed = False
        for k, p in enumerate(pending):
            if _is_support(p):
                continue
            if not _needs_repair(k):
                continue
            axp, ayp = p["anchor"]
            cands_r = _offset_cands(axp, ayp, side_up=prefer_side_up) + repair_spots
            for tx, ty in cands_r:
                tx = min(max(tx, x0 + x_span * 0.02), x1 - x_span * 0.02)
                ty = min(max(ty, y0 + y_span * 0.03), y1 - y_span * 0.03)
                if _try_set_full(k, tx, ty):
                    fixed = True
                    break
        if not fixed:
            break

    # 水平無波動時，標籤盒子會蓋住整條線。先把縱軸拉開，再把仍壓線的標放到上下緣。
    if len(ys):
        px_span = float(max(ys) - min(ys))
        mid_px = float(ys[-1])
        if px_span <= max(abs(mid_px) * 0.004, 1e-6):
            pad_y = max(abs(mid_px) * 0.08, 2.4)
            ax.set_ylim(mid_px - pad_y, mid_px + pad_y)
            y0, y1 = ax.get_ylim()
            y_span = max(float(y1 - y0), 1.0)
            for k, p in enumerate(pending):
                if not _path_hits_rect(xs, ys, p["full_rect"], y_pad=path_pad * 0.5):
                    continue
                lx = float(p["label"][0])
                ty = float(mid_px + pad_y * 0.62)
                pending[k]["label"] = (lx, ty)
                pending[k]["full_rect"] = _estimate_label_rect(
                    lx, ty, p["full_txt"],
                    fs=p["fs"], x_span=x_span, y_span=y_span, kind="full",
                )

    # 爆量與開盤垂直拉開，兩條引線不要貼在一起。
    i_burst = next((i for i, p in enumerate(pending) if p.get("full") == "爆量"), None)
    if i_burst is not None and i_open is not None:
        _bx, by = pending[i_burst]["label"]
        oy = float(pending[i_open]["label"][1])
        if abs(float(by) - oy) < y_span * 0.16:
            y_lo, y_hi = ax.get_ylim()
            head = oy + y_span * 0.22
            if head > y_hi:
                ax.set_ylim(y_lo, head)
                y_lo, y_hi = ax.get_ylim()
                y_span = max(float(y_hi - y_lo), 1.0)
                y0, y1 = y_lo, y_hi
            ty = min(oy + y_span * 0.16, y_hi - y_span * 0.012)
            lx0 = float(_bx)
            rect = _estimate_label_rect(
                lx0, ty, pending[i_burst]["full_txt"],
                fs=pending[i_burst]["fs"], x_span=x_span, y_span=y_span, kind="full",
            )
            pending[i_burst]["label"] = (lx0, float(ty))
            pending[i_burst]["full_rect"] = rect

    # 下筆：實心原點 → 短虛線 → 淨空完整標；事件降權（淺底細框小字）
    for p in pending:
        axp, ayp = p["anchor"]
        lx, ly = p["label"]
        col = p["col"]
        if str(p.get("full") or "").startswith("當日高"):
            col = "#FF7A85"
            p["col"] = col
        # 左 gutter 只留刻度。爆量白底若落在刻度欄，會變成「340」白方塊。
        if float(lx) < 0:
            lx = 18.0
            p["label"] = (float(lx), float(ly))
        ax.plot(
            [axp, lx], [ayp, ly],
            linestyle=(0, (2, 2)), color=col, linewidth=0.75, alpha=0.80, zorder=9,
            solid_capstyle="round",
        )
        ax.plot(
            [axp], [ayp], "o",
            color=col, markersize=4.8 if p.get("kind") == "event" else 5.2,
            markeredgecolor=paper, markeredgewidth=0.7, zorder=11, clip_on=False,
        )
        if p.get("kind") == "event":
            face, edge, tc = "#1E293B", "#64748B", "#F8FAFC"
            lw, pad = 0.65, 0.14
            fs = min(float(p["fs"]), 8.5)
        else:
            face, edge, tc = paper, col, col
            lw, pad = 0.9, 0.18
            fs = float(p["fs"])
        ax.text(
            lx, ly, p["full_txt"],
            ha="center", va="center",
            fontproperties=fp(fs, True), color=tc, zorder=12, clip_on=False,
            bbox=dict(
                boxstyle=f"square,pad={pad}", facecolor=face, edgecolor=edge,
                linewidth=lw, alpha=0.96,
            ),
        )
        placed_meta.append(p)

    level_meta = [m for m in placed_meta if m.get("kind") == "level"]
    event_meta = [m for m in placed_meta if m.get("kind") == "event"]
    full_rects = [m["full_rect"] for m in placed_meta]
    overlap_n = 0
    for i in range(len(full_rects)):
        for j in range(i + 1, len(full_rects)):
            if _rects_overlap(full_rects[i], full_rects[j], pad=box_pad * 0.25):
                overlap_n += 1
    path_hits = sum(
        1 for r in full_rects if _path_hits_rect(xs, ys, r, y_pad=path_pad * 0.5)
    )
    has_avg = bool(off.avg_price and float(off.avg_price) > 0)
    merged_avg = any(
        str(m.get("full") or "").startswith(("均＝現", "均＝收")) for m in level_meta
    )
    try:
        required = len(_level_anchors(xs, ys, highs, lows, opens, off))
    except Exception:
        required = 4 if (not has_avg or merged_avg) else 5
    if merged_avg:
        required = len(level_meta)
    # v15 硬閘：急殺不准黏撐
    kill_support_hits = 0
    for em in event_meta:
        if em.get("full") != "急殺":
            continue
        for lm in level_meta:
            if lm.get("full") != "當日低":
                continue
            if _rects_overlap(em["full_rect"], lm["full_rect"], pad=box_pad * 2.0):
                kill_support_hits += 1
                continue
            ecx = 0.5 * (em["full_rect"][0] + em["full_rect"][1])
            ecy = 0.5 * (em["full_rect"][2] + em["full_rect"][3])
            lcx = 0.5 * (lm["full_rect"][0] + lm["full_rect"][1])
            lcy = 0.5 * (lm["full_rect"][2] + lm["full_rect"][3])
            # 軸相對距離過近也算黏
            if abs(ecy - lcy) < y_span * 0.10 and abs(ecx - lcx) < x_span * 0.16:
                kill_support_hits += 1
    gate = {
        "n_labels": len(level_meta),
        "n_events": len(event_meta),
        "required": required,
        "full_overlap_pairs": overlap_n,
        "full_path_hits": path_hits,
        "kill_support_hits": kill_support_hits,
        "merged_avg_close": merged_avg,
        "pass": bool(
            len(level_meta) >= required
            and overlap_n == 0
            and path_hits == 0
            and kill_support_hits == 0
        ),
        "labels": [
            {
                "kind": m.get("kind"),
                "short": m["short"],
                "full": m["full"],
                "price": m["price"],
                "fs": m["fs"],
                "anchor": [float(m["anchor"][0]), float(m["anchor"][1])],
                "label": [float(m["label"][0]), float(m["label"][1])],
            }
            for m in placed_meta
        ],
    }
    return gate



def _bars_hit_rect(
    xs,
    bar_tops,
    rect: Tuple[float, float, float, float],
    *,
    y_pad: float = 0.0,
) -> bool:
    """量柱頂是否穿進標盒（量％智能閘）。柱＝[0, top]；標底低於柱頂＝壓。"""
    import numpy as np

    rx0, rx1, ry0, ry1 = rect
    arr_x = np.asarray(xs, dtype=float)
    arr_t = np.asarray(bar_tops, dtype=float)
    # 略擴 x 窗（柱有寬度）
    pad_x = max((rx1 - rx0) * 0.15, 0.8)
    mask = (arr_x >= rx0 - pad_x) & (arr_x <= rx1 + pad_x) & (arr_t > 0)
    if not np.any(mask):
        return False
    max_top = float(np.max(arr_t[mask]))
    # 標盒底緣若仍在柱頂之下（含 pad）→ 壓柱
    return ry0 <= max_top + y_pad


def _paint_vol_ratio_smart(
    vol_ax,
    xs,
    bar_disp,
    vol_ratio: float,
    *,
    up: str,
    dn: str,
    ink: str,
    paper: str,
) -> Dict[str, Any]:
    """量／近60交易日均量％：方案 B 實心原點錨高峰＋短虛線拉淨空「N%」；完整標不准壓柱。

    定義（與 `_paint_range_bars` 同式）：
      vol_ratio = 當日成交量(張) / q_avg_vol_lots
      pct = round(vol_ratio * 100)
    q_avg_vol_lots＝as_of 前近 60 個有量交易日 AVG(volume)（畫面上稱「季均」）。
    不是該分鐘量÷當日分時均量，也不是對昨量。
    """
    from ink_chart_theme import fp
    import numpy as np

    if vol_ratio is None or vol_ratio <= 0:
        return {"pass": True, "skipped": True}
    pct = int(round(float(vol_ratio) * 100))
    col = up if vol_ratio >= 1 else dn
    full_txt = f"{pct}%"
    xa = np.asarray(xs, dtype=float)
    ba = np.asarray(bar_disp, dtype=float)
    if len(xa) == 0 or len(ba) == 0 or float(np.max(ba)) <= 0:
        return {"pass": True, "skipped": True}
    i_peak = int(np.argmax(ba))
    axp = float(xa[i_peak])
    ayp = float(ba[i_peak])
    x0, x1 = vol_ax.get_xlim()
    y0, y1 = vol_ax.get_ylim()
    x_span = max(float(x1 - x0), 1.0)
    y_span = max(float(y1 - y0), 1e-6)
    # 實心原點貼峰頂略上（允許近柱；完整標必須離柱／頂框）
    chip_ay = min(ayp + y_span * 0.03, y1 - y_span * 0.16)
    chip_rect = _estimate_label_rect(
        axp, chip_ay, "·", fs=6.0, x_span=x_span, y_span=y_span, kind="dot"
    )
    # 完整標：只掃「高於全日最高柱」的帶；v16 再內縮，不准卡量框頂線
    max_bar = float(np.max(ba))
    clear_y0 = max_bar + y_span * 0.04  # 標底必須高於最高柱
    top_band = [
        y1 - y_span * 0.16,
        y1 - y_span * 0.22,
        y1 - y_span * 0.28,
        max(clear_y0 + y_span * 0.02, y1 - y_span * 0.34),
    ]
    x_opts = [
        x0 + x_span * 0.10,
        x1 - x_span * 0.10,
        x0 + x_span * 0.22,
        x1 - x_span * 0.22,
        axp - x_span * 0.28,
        axp + x_span * 0.28,
        x0 + x_span * 0.35,
        x1 - x_span * 0.35,
    ]
    cands: List[Tuple[float, float]] = [(x, y) for y in top_band for x in x_opts]
    chosen = None
    # v15：量％字級≤事件標；不准大色塊
    for full_fs in tuple(_chart_label_fs(x) for x in (8.0, 7.5, 7.0, 6.5)):
        for lx, ly in cands:
            lx = min(max(lx, x0 + x_span * 0.04), x1 - x_span * 0.04)
            ly = min(max(ly, clear_y0), y1 - y_span * 0.12)
            rect = _estimate_label_rect(
                lx, ly, full_txt, fs=full_fs, x_span=x_span, y_span=y_span, kind="full"
            )
            if rect[2] < clear_y0:  # 標底仍低於最高柱
                continue
            if _rects_overlap(rect, chip_rect, pad=y_span * 0.02):
                continue
            if _bars_hit_rect(xa, ba, rect, y_pad=y_span * 0.02):
                continue
            chosen = (lx, ly, full_fs, rect)
            break
        if chosen is not None:
            break
    if chosen is None:
        for lx in (x0 + x_span * 0.08, x1 - x_span * 0.08, x0 + x_span * 0.5):
            ly = max(clear_y0 + y_span * 0.02, y1 - y_span * 0.18)
            full_fs = _chart_label_fs(7.0)
            rect = _estimate_label_rect(
                lx, ly, full_txt, fs=full_fs, x_span=x_span, y_span=y_span, kind="full"
            )
            if rect[2] < clear_y0:
                dy = clear_y0 - rect[2] + y_span * 0.01
                ly = min(ly + dy, y1 - y_span * 0.12)
                rect = _estimate_label_rect(
                    lx, ly, full_txt, fs=full_fs, x_span=x_span, y_span=y_span, kind="full"
                )
            if not _bars_hit_rect(xa, ba, rect, y_pad=y_span * 0.015):
                chosen = (lx, ly, full_fs, rect)
                break
        if chosen is None:
            lx = x1 - x_span * 0.08
            ly = min(max(clear_y0 + y_span * 0.05, y1 - y_span * 0.16), y1 - y_span * 0.12)
            full_fs = _chart_label_fs(6.5)
            rect = _estimate_label_rect(
                lx, ly, full_txt, fs=full_fs, x_span=x_span, y_span=y_span, kind="full"
            )
            chosen = (lx, ly, full_fs, rect)
    lx, ly, full_fs, full_rect = chosen
    vol_ax.plot(
        [axp, lx], [chip_ay, ly],
        linestyle=(0, (2, 2)), color=col, linewidth=0.7, alpha=0.85, zorder=9,
        solid_capstyle="round",
    )
    vol_ax.plot(
        [axp], [chip_ay], "o",
        color=col, markersize=4.2, markeredgecolor=paper,
        markeredgewidth=0.6, zorder=11, clip_on=False,
    )
    vol_ax.text(
        lx, ly, full_txt,
        ha="center", va="center",
        fontproperties=fp(full_fs, True), color=col, zorder=12, clip_on=False,
        bbox=dict(boxstyle="square,pad=0.12", facecolor=paper, edgecolor="#9AA0A6", linewidth=0.65),
    )
    bar_hit = _bars_hit_rect(xa, ba, full_rect, y_pad=y_span * 0.02)
    return {
        "pass": not bar_hit,
        "pct": pct,
        "bar_hit": bar_hit,
        "chip_hit": False,  # 原點允許貼峰（同主圖錨貼線）
        "anchor": (axp, chip_ay),
        "label": (lx, ly),
    }


def _detect_notices(
    series_times: List[datetime],
    closes: List[float],
    vols: List[float],
    off: OfficialDay,
    *,
    market: str,
) -> List[str]:
    out: List[str] = []
    if not closes:
        return out
    prev = float(off.prev_close)
    crossed = None
    for t, c in zip(series_times, closes):
        if c < prev:
            crossed = t
            break
    if off.close < prev:
        if crossed is not None:
            out.append(f"破昨收　{crossed.strftime('%H:%M')} 起跌破 {_fmt_face(prev)}")
        else:
            out.append(f"破昨收　官方收 {_fmt_face(off.close)} ＜ 昨收 {_fmt_face(prev)}")
    # 急殺＝路徑內最陡 8–20 分跌幅（與臉上標同規則）；缺資料邊界不算
    kill = None
    for i, c0 in enumerate(closes):
        if c0 <= 0:
            continue
        t0 = series_times[i]
        for j in range(i + 1, len(closes)):
            mins = (series_times[j] - t0).total_seconds() / 60.0
            if mins > 20:
                break
            if mins < 8:
                continue
            drop_pct = (closes[j] - c0) / c0 * 100.0
            if drop_pct <= -5.0 and (kill is None or drop_pct < kill[2]):
                kill = (t0, series_times[j], drop_pct)
    if kill:
        out.append(
            f"急殺段　{kill[0].strftime('%H:%M')}→{kill[1].strftime('%H:%M')}　{kill[2]:+.1f}%"
        )
    if vols and sum(vols) > 0:
        import numpy as np

        arr = np.asarray(vols, dtype=float)
        med = float(np.median(arr[arr > 0])) if np.any(arr > 0) else 0.0
        total = float(arr.sum())
        peak_i = int(np.argmax(arr))
        if med > 0 and arr[peak_i] >= med * 6 and arr[peak_i] / total >= 0.04:
            out.append(
                f"爆量窗　{series_times[peak_i].strftime('%H:%M')}　{arr[peak_i]:,.0f}張／分"
            )
    if len(closes) >= 10 and off.close < prev:
        below = touched = failed = False
        for c in closes:
            if c < prev * 0.998:
                below = True
            if below and abs(c - prev) / prev <= 0.003:
                touched = True
            if touched and c < prev * 0.985:
                failed = True
                break
        if failed:
            out.append("回測失敗　反彈未站回昨收")
    if str(market).upper() == "EM" and series_times:
        t1 = series_times[-1]
        n_aft = sum(1 for t in series_times if t.hour * 100 + t.minute > 1330)
        if n_aft <= 0 and t1.hour * 100 + t1.minute <= 1330:
            out.insert(0, f"缺資料　路徑末 {t1.strftime('%H:%M')}→15:00（未捏點）")
        path_lo = min(closes)
        if off.low < path_lo * 0.98:
            out.append(f"官方低 {_fmt_face(off.low)} ＜ 路徑低 {_fmt_face(path_lo)}")
    return out


def build_series(
    stock_id: str,
    name: str,
    market: str,
    *,
    db_path: str,
    ymd: str = ASOF_YMD,
    live_quote: Optional[Dict[str, Any]] = None,
) -> Optional[PathSeries]:
    off = resolve_session_official_day(
        stock_id,
        market,
        ymd=ymd,
        db_path=db_path,
        live_quote=live_quote if isinstance(live_quote, dict) else None,
    )
    if off is None:
        sys.stderr.write(f"[official-miss] {stock_id}\n")
        return None
    path = fetch_intraday_path(stock_id, market, db_path=db_path, ymd=ymd)
    if path is None:
        return None
    times = list(path["times"])
    closes = list(path["closes"])
    notices = _detect_notices(times, closes, list(path["volumes_lots"]), off, market=market)
    gap_after = None
    if str(market).upper() == "EM":
        t1 = times[-1]
        # 有午後點＝真路徑到／過 13:30 → 不畫缺資料灰帶
        n_aft = int(path.get("n_after_1330") or 0)
        if n_aft <= 0 and t1.hour * 100 + t1.minute < 1500:
            gap_after = t1
        elif n_aft <= 0 and t1.hour * 100 + t1.minute <= 1330:
            gap_after = t1
    return PathSeries(
        stock_id=stock_id,
        name=name,
        market=market,
        times=times,
        closes=closes,
        volumes_lots=list(path["volumes_lots"]),
        opens=list(path["opens"]),
        highs=list(path["highs"]),
        lows=list(path["lows"]),
        path_source=str(path["source"]),
        path_end=times[-1],
        gap_after=gap_after,
        official=off,
        notices=notices,
        fetched_at=datetime.now(TZ),
    )


def render_empty(out_path: str, *, stock_id: str, name: str, market: str, reason: str) -> str:
    import matplotlib

    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyBboxPatch
    from ink_chart_theme import INK, INK2, MUTE, PAPER, fp

    fig = plt.figure(figsize=(12.8, 7.2), dpi=160, facecolor=PAPER)
    ax = fig.add_axes([0.06, 0.08, 0.88, 0.82])
    ax.axis("off")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.add_patch(
        FancyBboxPatch(
            (0.05, 0.18), 0.90, 0.62, boxstyle="square,pad=0.012",
            facecolor=PAPER, edgecolor=INK, linewidth=1.4, transform=ax.transAxes,
        )
    )
    ax.text(0.5, 0.62, f"{stock_id}　{name}", fontproperties=fp(28, True), color=INK, ha="center", va="center", transform=ax.transAxes)
    ax.text(0.5, 0.48, "暫無今日路徑資料", fontproperties=fp(22, True), color=INK2, ha="center", va="center", transform=ax.transAxes)
    ax.text(0.5, 0.36, f"{reason}　｜　{market}", fontproperties=fp(12, False), color=MUTE, ha="center", va="center", transform=ax.transAxes)
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    try:
        from ink_chart_theme import apply_night_glass

        apply_night_glass(fig)
    except Exception:
        pass
    fig.savefig(out_path, facecolor=fig.get_facecolor(), edgecolor="none")
    plt.close(fig)
    return out_path


def _scrub_em_limit_labels(fig, *, move_color: Optional[str] = None) -> None:
    """興櫃無上市櫃漲跌停；清停板字＋「較昨日」永不色底。"""
    texts = []
    for ax in fig.axes:
        texts.extend(list(ax.texts))
    texts.extend(list(fig.texts))
    for t in texts:
        s = str(t.get_text() or "")
        if "漲停" in s or "跌停" in s:
            t.set_text(
                s.replace("　漲停", "")
                .replace("　跌停", "")
                .replace(" 漲停", "")
                .replace(" 跌停", "")
                .replace("漲停", "")
                .replace("跌停", "")
            )
        if s.startswith("較昨日"):
            t.set_bbox(None)  # 興櫃鎖死：紅／綠字＋透明底
            if move_color:
                t.set_color(move_color)


def _fmt_lots_signed(delta: float) -> str:
    """今−昨張數；正寫 +N張、負寫 −N張（真差）。"""
    d = float(delta)
    n = int(round(abs(d)))
    if d > 0:
        return f"+{n:,}張"
    if d < 0:
        return f"−{n:,}張"
    return "±0張"


def _vol_vs_prev_cell(off: OfficialDay, *, up: str, dn: str, ink: str) -> Tuple[str, str, Optional[str]]:
    """今成交量主字／色／副行（±張）。無昨量→主字黑、無副行（不准捏差）。"""
    main = _fmt_lots(off.volume_lots)
    pv = off.prev_volume_lots
    if pv is None or pv <= 0:
        return main, ink, None
    diff = float(off.volume_lots) - float(pv)
    if diff > 0:
        return main, up, _fmt_lots_signed(diff)
    if diff < 0:
        return main, dn, _fmt_lots_signed(diff)
    return main, ink, "±0張"


def _amt_vs_prev_cell(off: OfficialDay, *, up: str, dn: str, ink: str) -> Tuple[str, str, Optional[str]]:
    """今成交金額主字／色／副行（±％）。無昨額→主字黑、無副行（不准捏％）。"""
    if not off.turnover_k or off.turnover_k <= 0:
        return "—", ink, None
    main = _fmt_turnover(off.turnover_k)
    pt = off.prev_turnover_k
    if pt is None or pt <= 0:
        return main, ink, None
    pct = (float(off.turnover_k) - float(pt)) / float(pt) * 100.0
    if pct > 0:
        return main, up, f"+{pct:.1f}%"
    if pct < 0:
        return main, dn, f"{pct:.1f}%"
    return main, ink, "0.0%"


def _vol_vs_qavg_cell(
    off: OfficialDay, *, up: str, dn: str, ink: str, mute: str
) -> Tuple[str, str, str, float]:
    """十二格「量／均量」：當日全天量÷近60有量日均量。

    回 (lab, 主文, 色, ratio)。無季均／無量→主文「—」、色 mute、ratio=0。
    色只認收相對昨收：漲＝紅(買多)、跌＝綠(賣多)、平＝灰。不准捏數。
    """
    lab = "量／均量"
    qavg = off.q_avg_vol_lots
    if not qavg or float(qavg) <= 0 or not off.volume_lots or float(off.volume_lots) <= 0:
        return lab, "—", mute, 0.0
    ratio = float(off.volume_lots) / float(qavg)
    # 白話：約 N.N 倍均量（一眼懂；不再掛分時 N%）
    main = f"約{ratio:.1f}倍均量"
    prev = float(off.prev_close) if off.prev_close else 0.0
    close = float(off.close)
    if prev > 0 and close > prev:
        col = up  # 偏買／買入爆量語感 → 紅
    elif prev > 0 and close < prev:
        col = dn  # 偏賣／被賣出多 → 綠
    else:
        col = mute
    return lab, main, col, ratio


def _paint_quote_grid(quote_ax, off: OfficialDay) -> Dict[str, Any]:
    """v17：12 格；第三排一格寫全日對均量；另一格留白。不准假停板。"""
    from ink_chart_theme import DN, INK, MUTE, PAPER, UP, fp
    from matplotlib.patches import FancyBboxPatch
    INK = "#F8FAFC"
    MUTE = "#CBD5E1"
    DN = "#34D399"
    PAPER = "#0F172A"
    CARD = "#1E293B"

    quote_ax.set_xlim(0, 1)
    quote_ax.set_ylim(0, 1)
    quote_ax.set_autoscale_on(False)
    quote_ax.set_facecolor(PAPER)
    quote_ax.set_xticks([])
    quote_ax.set_yticks([])
    for sp in quote_ax.spines.values():
        sp.set_visible(False)

    avg_lab = "今日均價"
    avg_val = _fmt_face(off.avg_price) if off.avg_price and off.avg_price > 0 else "—"
    amp_val = f"{off.amplitude_pct:.2f}%" if off.amplitude_pct is not None else "—"
    prev_vol_val = (
        _fmt_lots(off.prev_volume_lots)
        if off.prev_volume_lots is not None and off.prev_volume_lots > 0
        else "—"
    )
    prev_amt_val = (
        _fmt_turnover(off.prev_turnover_k)
        if off.prev_turnover_k is not None and off.prev_turnover_k > 0
        else "—"
    )
    vol_main, vol_col, vol_sub = _vol_vs_prev_cell(off, up=UP, dn=DN, ink=INK)
    amt_main, amt_col, amt_sub = _amt_vs_prev_cell(off, up=UP, dn=DN, ink=INK)
    qavg_lab, qavg_val, qavg_col, qavg_ratio = _vol_vs_qavg_cell(
        off, up=UP, dn=DN, ink=INK, mute=MUTE
    )
    # 量縮不是爆量。低於季均改青藍，不准跟漲紅走。
    if qavg_ratio and 0 < float(qavg_ratio) < 1.0:
        qavg_col = "#38BDF8"
    # (lab, main, color, sub_or_None, side_by_side)；lab="" 且 main=""＝留白格
    cells: List[Tuple[str, str, str, Optional[str], bool]] = [
        ("今開盤價", _fmt_face(off.open), INK, None, False),
        ("盤中最高", _fmt_face(off.high), UP, None, False),
        ("盤中最低", _fmt_face(off.low), DN, None, False),
        ("昨收盤價", _fmt_face(off.prev_close), INK, None, False),
        ("今成交量", vol_main, vol_col, vol_sub, True),
        ("今成交金額", amt_main, amt_col, amt_sub, True),
        ("昨成交量", prev_vol_val, INK, None, False),
        ("昨成交金額", prev_amt_val, INK, None, False),
        (avg_lab, avg_val, INK, None, False),
        ("今日振幅", amp_val, INK, None, False),
        (qavg_lab, qavg_val, qavg_col, None, False),  # v17：全日對均量
        (
            "季均量",
            _fmt_lots(off.q_avg_vol_lots) if off.q_avg_vol_lots and off.q_avg_vol_lots > 0 else "—",
            "#E2E8F0",
            None,
            False,
        ),
    ]

    cols = 4
    rows_n = 3
    has_note = off.close_label == "興櫃收" and not (off.low <= off.open <= off.high)
    pad_x, pad_top = 0.012, 0.018
    pad_bot = 0.10 if has_note else 0.016
    gap_x, gap_y = 0.010, 0.036
    usable_h = 1.0 - pad_top - pad_bot
    cell_h = (usable_h - gap_y * (rows_n - 1)) / float(rows_n)
    width = 1.0 - 2 * pad_x
    cell_w = (width - gap_x * (cols - 1)) / cols
    edge = "#64748B"
    lab_col = "#F8FAFC"
    # 格加高後，標題靠上、數字靠下，兩行中間留白。
    lab_fs, val_fs, sub_fs = _grid_fs(9.5), _grid_fs(13.0), _grid_fs(9.0)
    for i, (lab, val, col, sub, side) in enumerate(cells):
        r, c = divmod(i, cols)
        x = pad_x + c * (cell_w + gap_x)
        y = 1.0 - pad_top - (r + 1) * cell_h - r * gap_y
        quote_ax.add_patch(
            FancyBboxPatch(
                (x, y), cell_w, cell_h,
                boxstyle="square,pad=0.003",
                facecolor=CARD, edgecolor=edge, linewidth=1.15,
                clip_on=False, zorder=2,
            )
        )
        if not lab and not val:
            continue  # 留白格：只留框
        quote_ax.text(
            x + cell_w * 0.5, y + cell_h * 0.84, lab,
            fontproperties=fp(lab_fs, True), color=lab_col, ha="center", va="center",
            zorder=3, clip_on=False,
        )
        if sub and side:
            # v14：主數字與 +張／+％ 左右並排（一例：4,285張  +3,172張）
            line = f"{val}  {sub}"
            fs = val_fs if len(line) <= 16 else max(_grid_fs(8.5), val_fs - _grid_fs(1.5))
            quote_ax.text(
                x + cell_w * 0.5, y + cell_h * 0.24, line,
                fontproperties=fp(fs, True), color=col, ha="center", va="center",
                zorder=3, clip_on=False,
            )
        elif sub:
            quote_ax.text(
                x + cell_w * 0.5, y + cell_h * 0.36, val,
                fontproperties=fp(val_fs, True), color=col, ha="center", va="center",
                zorder=3, clip_on=False,
            )
            quote_ax.text(
                x + cell_w * 0.5, y + cell_h * 0.12, sub,
                fontproperties=fp(sub_fs, True), color=col, ha="center", va="center",
                zorder=3, clip_on=False,
            )
        else:
            # 長主文（如「約7.0倍均量」）略縮字，免頂格
            vfs = val_fs if len(str(val)) <= 8 else max(_grid_fs(9.5), val_fs - _grid_fs(2.5))
            quote_ax.text(
                x + cell_w * 0.5, y + cell_h * 0.24, val,
                fontproperties=fp(vfs, True), color=col, ha="center", va="center",
                zorder=3, clip_on=False,
            )
    if has_note:
        quote_ax.text(
            pad_x, 0.028,
            "註：興櫃開＝前日均價，可高於當日最高",
            fontproperties=fp(_grid_fs(9.5), False), color=MUTE, ha="left", va="bottom",
            zorder=3, clip_on=False,
        )
    quote_ax.set_xlim(0, 1)
    quote_ax.set_ylim(0, 1)
    return {
        "on_chart": False,
        "in_quote_cell": True,
        "pass": True,
        "text": qavg_val,
        "ratio": float(qavg_ratio),
        "pct": int(round(qavg_ratio * 100)) if qavg_ratio > 0 else None,
        "bar_hit": False,
        "chip_hit": False,
        "skipped": qavg_ratio <= 0,
    }


def _paint_range_bars(fig, off: OfficialDay, *, y_bot: float, left: float, right: float) -> Optional[float]:
    """底部三條：量能／今日區間／52週。

    v8：％改量框內；**列與列之間零跨列字**——每列文字只在該條上方標題列，
    收／開小標貼條內側短劃旁（不垂降到下一列）。回傳量／季均比。
    """
    from ink_chart_theme import DN, INK, PAPER, RULE, UP, YELLOW, fp
    INK = "#F8FAFC"
    DN = "#34D399"
    UP = "#FB7185"
    LO52 = "#38BDF8"
    RULE = "#1E293B"
    from matplotlib.patches import Rectangle

    bar_h = 0.020
    # 三列均分；標題只在條上，列縫留給下一列標題（不准跨列）
    row_pitch = 0.062
    width = right - left
    y = y_bot + 2 * row_pitch + 0.006
    if off.close_label == "興櫃收":
        last_lab = "日均"
    elif off.close_label == "現價":
        last_lab = "現價"
    else:
        last_lab = "收盤"
    z = 30
    vol_ratio: Optional[float] = None

    def _tick(mf: float, yb: float) -> float:
        mf = max(0.0, min(1.0, float(mf)))
        mx = left + width * mf
        fig.patches.append(
            Rectangle(
                (mx - 0.0012, yb + 0.0015), 0.0024, max(bar_h - 0.003, 0.008),
                transform=fig.transFigure, facecolor=INK, edgecolor="none", clip_on=False, zorder=z,
            )
        )
        return mx

    def _inline_mark(mx: float, yb: float, text: str, *, ha: str = "center") -> None:
        """收／開標貼在條**上方標題帶**，不垂到下一列。"""
        fig.text(
            mx, yb + bar_h + 0.003, text,
            fontproperties=fp(_grid_fs(10), True), color="#0F172A", ha=ha, va="bottom",
            transform=fig.transFigure, zorder=z + 1,
            bbox=dict(boxstyle="square,pad=0.14", facecolor="#FFFFFF", edgecolor="#9AA0A6", linewidth=0.8),
        )

    # —— 1) 量能：標題＋季均／當日全在條上方；條下空白給列縫（FAIL#1/#3） ——
    fig.text(
        left, y + bar_h + 0.003, "量能",
        fontproperties=fp(_grid_fs(11), True), color=INK, ha="left", va="bottom",
        transform=fig.transFigure, zorder=z,
    )
    fig.text(
        right, y + bar_h + 0.003, f"當日 {_fmt_lots(off.volume_lots)}",
        fontproperties=fp(_grid_fs(11), True), color=INK, ha="right", va="bottom",
        transform=fig.transFigure, zorder=z,
    )
    fig.patches.append(
        Rectangle(
            (left, y), width, bar_h, transform=fig.transFigure,
            facecolor=RULE, edgecolor="#9AA0A6", linewidth=0.7, clip_on=False, zorder=z,
        )
    )
    if off.q_avg_vol_lots and off.q_avg_vol_lots > 0:
        vol_ratio = off.volume_lots / off.q_avg_vol_lots
        fill_w = width * min(vol_ratio, 1.0)
        fig.patches.append(
            Rectangle(
                (left, y), fill_w, bar_h,
                transform=fig.transFigure, facecolor=UP if vol_ratio >= 1 else DN,
                edgecolor="none", alpha=0.90, clip_on=False, zorder=z,
            )
        )
    y -= row_pitch

    # —— 2) 今日區間：日低／日高／收開全在本列上方帶 ——
    span = max(off.high - off.low, 1e-9)
    last_f = (off.close - off.low) / span
    open_in = off.low <= off.open <= off.high
    open_f = (off.open - off.low) / span if open_in else None
    fig.text(
        left, y + bar_h + 0.003, "今日區間",
        fontproperties=fp(_grid_fs(11), True), color=INK, ha="left", va="bottom",
        transform=fig.transFigure, zorder=z,
    )
    fig.text(
        left + 0.078, y + bar_h + 0.003, f"日低 {_fmt_face(off.low)}",
        fontproperties=fp(_grid_fs(11), True), color=DN, ha="left", va="bottom",
        transform=fig.transFigure, zorder=z,
    )
    fig.text(
        right, y + bar_h + 0.003, f"日高 {_fmt_face(off.high)}",
        fontproperties=fp(_grid_fs(11), True), color=UP, ha="right", va="bottom",
        transform=fig.transFigure, zorder=z,
    )
    fig.patches.append(
        Rectangle(
            (left, y), width, bar_h, transform=fig.transFigure,
            facecolor=RULE, edgecolor="#9AA0A6", linewidth=0.7, clip_on=False, zorder=z,
        )
    )
    if open_f is not None:
        a, b = sorted([open_f, last_f])
        fig.patches.append(
            Rectangle(
                (left + width * a, y), max(width * (b - a), 0.004), bar_h,
                transform=fig.transFigure,
                facecolor=(DN if off.close < off.open else UP),
                edgecolor="none", alpha=0.92, clip_on=False, zorder=z,
            )
        )
    else:
        lf = max(0.0, min(1.0, last_f))
        fig.patches.append(
            Rectangle(
                (left + width * lf - 0.006, y), 0.012, bar_h,
                transform=fig.transFigure,
                facecolor=DN if off.close < off.prev_close else UP,
                edgecolor="none", alpha=0.95, clip_on=False, zorder=z,
            )
        )
    # 收／開：置中帶，避開左右日低／日高字
    mid_lo, mid_hi = 0.22, 0.78
    marks: List[Tuple[float, str]] = []
    if open_f is not None and mid_lo <= open_f <= mid_hi:
        marks.append((open_f, f"開 {_fmt_face(off.open)}"))
    if mid_lo <= last_f <= mid_hi:
        marks.append((last_f, _fmt_face(off.close)))
    elif abs(last_f - 0.5) < abs((open_f or 0.5) - 0.5):
        marks.append((max(mid_lo, min(mid_hi, last_f)), _fmt_face(off.close)))
    # 兩標過近只留收／日均
    if len(marks) == 2 and abs(marks[0][0] - marks[1][0]) < 0.12:
        marks = [m for m in marks if last_lab in m[1] or m[1].startswith(last_lab)]
        if not marks:
            marks = [(last_f, _fmt_face(off.close))]
    for mf, txt in marks:
        ha = "left" if mf <= 0.3 else ("right" if mf >= 0.7 else "center")
        _inline_mark(_tick(mf, y), y, txt, ha=ha)
    y -= row_pitch

    # —— 3) 52週：高低＋現價標都在本列上方 ——
    w_lo = off.w52_low if off.w52_low is not None else off.low
    w_hi = off.w52_high if off.w52_high is not None else off.high
    if w_hi <= w_lo:
        w_hi = w_lo + max(abs(w_lo) * 0.01, 1.0)
    span52 = w_hi - w_lo
    last_f52 = (off.close - w_lo) / span52
    fig.text(
        left, y + bar_h + 0.003, "52週",
        fontproperties=fp(_grid_fs(11), True), color=INK, ha="left", va="bottom",
        transform=fig.transFigure, zorder=z,
    )
    fig.text(
        left + 0.048, y + bar_h + 0.003, f"低 {_fmt_face(w_lo)}",
        fontproperties=fp(_grid_fs(11), True), color=LO52, ha="left", va="bottom",
        transform=fig.transFigure, zorder=z,
    )
    fig.text(
        right, y + bar_h + 0.003, f"高 {_fmt_face(w_hi)}",
        fontproperties=fp(_grid_fs(11), True), color=UP, ha="right", va="bottom",
        transform=fig.transFigure, zorder=z,
    )
    fig.patches.append(
        Rectangle(
            (left, y), width, bar_h, transform=fig.transFigure,
            facecolor=RULE, edgecolor="#9AA0A6", linewidth=0.7, clip_on=False, zorder=z,
        )
    )
    lf = max(0.0, min(1.0, last_f52))
    fig.patches.append(
        Rectangle(
            (left + width * lf - 0.0025, y + 0.0015), 0.005, max(bar_h - 0.003, 0.008),
            transform=fig.transFigure, facecolor=YELLOW, edgecolor="none", alpha=0.95, clip_on=False, zorder=z,
        )
    )
    # v15：貼左右端仍要可讀短標（不准只剩黃線）
    tick_x = _tick(last_f52, y)
    if 0.18 < last_f52 < 0.82:
        ha = "center"
        _inline_mark(tick_x, y, _fmt_face(off.close), ha=ha)
    elif last_f52 <= 0.18:
        fig.text(
            min(tick_x + 0.012, left + width * 0.28), y + bar_h + 0.003,
            _fmt_face(off.close),
            fontproperties=fp(_grid_fs(9.5), True), color="#0F172A", ha="left", va="bottom",
            transform=fig.transFigure, zorder=z + 1,
            bbox=dict(boxstyle="square,pad=0.12", facecolor="#FFFFFF", edgecolor="#9AA0A6", linewidth=0.7),
        )
    else:
        fig.text(
            max(tick_x - 0.012, left + width * 0.72), y + bar_h + 0.003,
            _fmt_face(off.close),
            fontproperties=fp(_grid_fs(9.5), True), color="#0F172A", ha="right", va="bottom",
            transform=fig.transFigure, zorder=z + 1,
            bbox=dict(boxstyle="square,pad=0.12", facecolor="#FFFFFF", edgecolor="#9AA0A6", linewidth=0.7),
        )

    return vol_ratio



def _display_name(sid: str, name: str, db_path: str = "") -> str:
    """股名不含代號。名稱空了或等於代號，改查 stock_universe。"""
    code = str(sid or "").strip()
    nm = str(name or "").strip()
    if code and nm.startswith(code):
        rest = nm[len(code):].strip(" 　-|｜")
        nm = rest
    if nm and nm != code:
        return nm
    if not code or not db_path:
        return nm or code
    try:
        import sqlite3

        con = sqlite3.connect(db_path)
        row = con.execute(
            "SELECT stock_name FROM stock_universe WHERE stock_id=?",
            (code,),
        ).fetchone()
        con.close()
        got = str(row[0]).strip() if row and row[0] else ""
        if code and got.startswith(code):
            got = got[len(code):].strip(" 　-|｜")
        if got and got != code:
            return got
    except Exception:
        pass
    return nm or code


def render_path(series: PathSeries, out_path: str, *, db_path: str = "") -> Tuple[str, Dict[str, Any]]:
    import numpy as np
    import matplotlib

    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyBboxPatch

    from biaoke_chart import (
        BIAOKE_CHART_DPI,
        _FIG_BOTTOM,
        _FIG_LEFT,
        _HEADER_X_FB,
        _SPOT_X_NO_LOCATOR,
        _STRUCTURE_BOX_EC,
        _STRUCTURE_BOX_LW,
        _STRUCTURE_BOX_STYLE,
        _STRUCTURE_BOX_W,
        _STRUCTURE_BOX_X,
        _STRUCTURE_FIG_RIGHT,
        _STRUCTURE_LOOKUP_FIG,
        _STRUCTURE_META_FS,
        _STRUCTURE_SPOT_FS,
        _STRUCTURE_SPOT_LAB_FS,
        _STRUCTURE_SPOT_MOVE_FS,
        _STRUCTURE_SPOT_ROW_GAP,
        _STRUCTURE_SPOT_STAMP_FS,
        _STRUCTURE_TITLE_FS,
        _STRUCTURE_TOP_PAD,
        _TEXT,
        _fp,
        _paint_nameplate,
        _paint_spot,
        stock_nameplate,
    )
    from decision_card_signals import board_close_clock_label, format_ymd_slash_weekday
    from ink_chart_theme import (
        DN,
        INK,
        MUTE,
        PAPER,
        RULE,
        UP,
        Ink,
        fp,
        struct_frames,
        struct_header,
    )
    # 這張分時改深石板。只改本函式用到的底與字，不改共用主題（波浪圖不讀這份）。
    PAPER = "#0F172A"
    INK = "#F8FAFC"
    MUTE = "#94A3B8"
    RULE = "#334155"

    off = series.official
    is_em = str(series.market).upper() == "EM"
    times = series.times
    ys = np.asarray(series.closes, dtype=float)
    vs = np.asarray(series.volumes_lots, dtype=float)
    prev = float(off.prev_close)

    def _x(dt: datetime) -> float:
        return (dt.hour - 9) * 60 + dt.minute

    xs = np.asarray([_x(t) for t in times], dtype=float)
    x_end = 360.0 if is_em else 270.0

    # v12：畫布＝大量區 NAV 12.4×9.35；外框共線維持 v9；報價帶 3×4＝12 格
    from vol_zone_chart import VOL_ZONE_FIG_H_NAV, VOL_ZONE_FIG_W

    fig_w, fig_h, dpi = 12.8, 7.2, 150  # 1920×1080
    fig = plt.figure(figsize=(fig_w, fig_h), dpi=dpi, facecolor=PAPER)

    # 外框：結構圖 `_STRUCTURE_BOX_*`（頭欄／報價格／價／量同一 left＋同一 width）
    frame_x = float(_STRUCTURE_BOX_X)  # 1.6（ov 0–100）
    frame_w = float(_STRUCTURE_BOX_W)  # 96.6 → 右緣 98.2
    frame_left = frame_x / 100.0  # 0.016
    frame_right = (frame_x + frame_w) / 100.0  # 0.982
    # 軸左緣貼外框內側；股價刻度畫在框內左 gutter（完整可讀，不准被框線切字）
    # 舊 right_f=_STRUCTURE_FIG_RIGHT=0.905 → 右側大塊空白；改貼近 frame_right
    left_f = frame_left + 0.004  # ≈0.020；框內僅留一線縫
    right_f = frame_right - 0.008  # ≈0.974
    assert left_f > frame_left and right_f < frame_right
    assert (right_f - left_f) >= 0.90, "價／量縮圖區寬度不夠"
    # 左 gutter 夠 58／59／60 完整入框（離框線有呼吸）；開盤在刻度右側（舊 12% 太空）
    x_label_pad = max(float(x_end) * 0.06, 14.0)  # 分钟；約軸寬 6%
    # v14：時間戳旁黑標 → 頭欄變矮 → 十二格上移 → 價圖加高（智能標不擠）
    bars_top = 0.195
    xlab_bot = 0.205
    xlab_top = 0.238
    vol_bot = 0.245
    # v16：量框略拉高，量％標不卡外框／頂線（使用者傾向拉高框）
    vol_h = 0.090
    band_gap = 0.011
    main_bot = vol_bot + vol_h + band_gap
    main_top = 0.618  # 表頭收緊，較昨日貼在十二格之上
    quote_band_bot = main_top + band_gap
    quote_top = 0.872  # 表頭收到較昨日底下，不再留一大片空底
    assert quote_band_bot >= main_top + 0.010, "報價格底緣必須在價圖頂之上（不准疊進主題區）"
    assert xlab_bot >= bars_top + 0.008, "時軸專帶必須在底三條之上（09 不准被量能削）"
    assert abs(frame_right - frame_left - frame_w / 100.0) < 1e-9
    assert quote_top - quote_band_bot >= 0.165, "12 格報價帶高度不夠"

    ax = fig.add_axes([left_f, main_bot, right_f - left_f, main_top - main_bot], zorder=2)
    vol_ax = fig.add_axes([left_f, vol_bot, right_f - left_f, vol_h], sharex=ax, zorder=2)
    ax.set_facecolor(PAPER)
    vol_ax.set_facecolor(PAPER)
    ax.tick_params(colors="#CBD5E1", labelsize=11)
    vol_ax.tick_params(colors="#CBD5E1", labelsize=11)
    for spine in list(ax.spines.values()) + list(vol_ax.spines.values()):
        spine.set_color("#64748B")
    # quote_ax 等頭欄 ov 建完再加（mpl 常依建立序後蓋前；見下方 zorder=25）

    ov = fig.add_axes([0, 0, 1, 1], facecolor="none", zorder=12)
    ov.set_xlim(0, 100)
    ov.set_ylim(0, 100)
    ov.axis("off")
    ov.patch.set_alpha(0)

    # 頭欄白底＋報價格／價／量外框：同一 frame_x／frame_w（系列感；不准頭欄獨寬）
    name_band_bot = quote_top * 100.0
    for y0, y1, fill in (
        (name_band_bot, 100.0 - float(_STRUCTURE_TOP_PAD) - 0.15, True),
        (quote_band_bot * 100.0, quote_top * 100.0, False),
        (main_bot * 100.0, main_top * 100.0, False),
        (vol_bot * 100.0, (vol_bot + vol_h) * 100.0, False),
    ):
        ov.add_patch(
            FancyBboxPatch(
                (frame_x, y0),
                frame_w,
                max(0.4, y1 - y0),
                boxstyle=_STRUCTURE_BOX_STYLE,
                facecolor="#0F172A" if fill else "none",
                edgecolor=_STRUCTURE_BOX_EC,
                linewidth=_STRUCTURE_BOX_LW,
                alpha=1.0 if fill else 0.98,
                zorder=1 if fill else 0,
                clip_on=False,
            )
        )

    plate = stock_nameplate(series.stock_id, _display_name(series.stock_id, series.name, db_path), db_path)
    header_x = float(_HEADER_X_FB)
    name_y = 96.8
    # v14：名牌自畫產業晶片 → 時間戳貼黑標右側同一列（不准獨占下一整行）
    from biaoke_chart import _ow, _paint_industry_chips

    _paint_nameplate(
        ov, plate, x=header_x, y=float(name_y),
        title_size=int(_STRUCTURE_TITLE_FS), industry_size=12, skip_industry=True,
    )
    title_s = f"{plate.get('sid') or ''} {plate.get('name') or ''}".strip()
    title_w = _ow(title_s, int(_STRUCTURE_TITLE_FS)) * 1.12
    gap_chip = (4.10 if int(_STRUCTURE_TITLE_FS) >= 28 else 3.40) / 3.0
    chip_end = _paint_industry_chips(
        ov, plate, x=header_x + title_w + gap_chip, y=float(name_y),
        align="left", size=12,
    )
    try:
        # 戳＝這張圖真路徑日（series.times），不准寫死模組常數 ASOF_YMD（會把今天圖標成昨天）
        _stamp_ymd = ""
        if times:
            _t0 = times[0]
            if getattr(_t0, "tzinfo", None) is None:
                _t0 = _t0.replace(tzinfo=TZ)
            else:
                _t0 = _t0.astimezone(TZ)
            _stamp_ymd = _t0.strftime("%Y%m%d")
        date_part = format_ymd_slash_weekday(_stamp_ymd or ASOF_YMD)
    except Exception:
        _fb = _stamp_ymd if "_stamp_ymd" in locals() and _stamp_ymd else ASOF_YMD
        date_part = f"{_fb[:4]}/{_fb[4:6]}/{_fb[6:8]}" if len(_fb) == 8 else str(_fb)
    is_live_off = off.close_label == "現價"
    lag_note = ""
    if is_live_off and times:
        _pe = times[-1]
        if getattr(_pe, "tzinfo", None) is None:
            _pe = _pe.replace(tzinfo=TZ)
        else:
            _pe = _pe.astimezone(TZ)
        stamp = f"{date_part} 盤中 {off.quote_clock or _pe.strftime('%H:%M')}".strip()
        lag_note = path_lag_note(_pe, off.quote_clock)
    else:
        stamp = f"{date_part} {board_close_clock_label(emerging=is_em)}".strip()
    stamp_x = float(chip_end) + 1.35
    # 防撞右上價區：最多貼到 spot 左緩衝
    stamp_x = min(stamp_x, float(_SPOT_X_NO_LOCATOR) - 28.0)
    ov.text(
        stamp_x, float(name_y), stamp,
        color="#CBD5E1",
        fontproperties=_fp(max(11, int(_STRUCTURE_SPOT_STAMP_FS) - 3), "bold"),
        va="center", ha="left", zorder=22, clip_on=False,
    )
    if lag_note:
        ov.text(
            stamp_x, float(name_y) - float(_STRUCTURE_SPOT_ROW_GAP), lag_note,
            color="#B45309",
            fontproperties=_fp(max(10, int(_STRUCTURE_SPOT_STAMP_FS) - 5), "bold"),
            va="center", ha="left", zorder=22, clip_on=False,
        )

    quote = {
        "open": off.open,
        "high": off.high,
        "low": off.low,
        "close": off.close,
        "prev": off.prev_close,
        "change": off.change,
        "pct": off.pct_change,
        "label": off.close_label if off.close_label else ("現價" if is_live_off else "收盤"),
        "is_live": bool(is_live_off),
    }
    # 興櫃無漲跌停：spot 先以 0 漲跌畫（不判停），事後補真字＋透明底
    _paint_spot(
        ov, quote if not is_em else {**quote, "pct": 0.0, "change": 0.0},
        x=float(_SPOT_X_NO_LOCATOR), y=float(name_y), align="right",
        stamp="",  # 時間戳已在名牌右，不再佔第三行
        move_dy=float(_STRUCTURE_SPOT_ROW_GAP),
        price_size=int(_STRUCTURE_SPOT_FS),
        move_size=int(_STRUCTURE_SPOT_MOVE_FS),
        stamp_size=int(_STRUCTURE_SPOT_STAMP_FS),
        lab_size=int(_STRUCTURE_SPOT_LAB_FS),
    )
    if is_em:
        from tg_layout import format_move_plain
        from wayne_navigator import quote_move_ink

        move = format_move_plain(off.change, off.pct_change)
        col = quote_move_ink(
            off.change, close=off.close, prev=off.prev_close, pct=off.pct_change,
            up=UP, down=DN, flat=MUTE,
        )
        for t in ov.texts:
            s = str(t.get_text() or "")
            if s.startswith("較昨日"):
                t.set_text("較昨日　" + move)
                t.set_color(col)
                t.set_bbox(None)  # 興櫃永遠不上停板色底
            if re.fullmatch(r"[\d,.]+", s.strip()) and t.get_fontsize() >= 24:
                t.set_bbox(None)
                t.set_color(col)

    # 只做頭欄墨線（名牌黑標＋右漲跌），不准 apply_struct 動主圖 y 軸
    # 不准 close_struct_frame_seam：會消掉價／量縫並切斷時標
    from wayne_navigator import quote_move_ink as _qmi

    move_col = _qmi(
        off.change, close=off.close, prev=off.prev_close, pct=off.pct_change,
        up=UP, down=DN, flat=MUTE,
    )
    ink = Ink(fig, "struct", lazy=True)
    ink.redraw()
    frames = struct_frames(ink, ov)
    struct_header(ink, ov, frames)
    # 名牌黑梯形與黃底線拿掉，表頭整條深石板。
    for art in list(getattr(ov, "patches", [])) + list(getattr(ov, "lines", [])) + list(getattr(ov, "artists", [])):
        gid = ""
        try:
            gid = str(art.get_gid() or "")
        except Exception:
            gid = ""
        if gid == "ink:masthead":
            art.set_visible(False)
            continue
        try:
            col = str(art.get_color()).lower()
        except Exception:
            col = ""
        if col in {"#f5c518", "#ffd54f", "#ffeb3b"}:
            art.set_visible(False)
    for t in ov.texts:
        if not t.get_visible():
            continue
        raw = str(t.get_text() or "")
        if "20" in raw and "/" in raw:
            t.set_color("#CBD5E1")
        elif raw.strip() in {"今", "K", "收", "盤"}:
            t.set_color("#CBD5E1")
    try:
        fig.canvas.draw()
        _ren = fig.canvas.get_renderer()
        _floor = float(quote_top) * float(fig.bbox.height) + 8.0
        for t in ov.texts:
            raw_mv = str(t.get_text() or "")
            if not raw_mv.startswith("較昨日"):
                continue
            bb = t.get_window_extent(renderer=_ren)
            if bb.y0 < _floor:
                x_mv, y_mv = t.get_position()
                dy_mv = (_floor - bb.y0 + 4.0) / float(fig.bbox.height) * 100.0
                t.set_position((x_mv, float(y_mv) + dy_mv))
    except Exception:
        pass
    for fr in frames:
        fc = str(fr.get_facecolor())
        # struct_frames 會把非純白填成透明；頭欄改回深石板，避免上半部露白。
        try:
            y0 = float(fr.get_y())
        except Exception:
            y0 = 0.0
        if y0 >= 80:
            fr.set_facecolor("#0F172A")
            fr.set_edgecolor("#64748B")
    if is_em:
        # 興櫃：struct_header 可能因大％誤上停板底 → 強制透明底＋漲跌字色
        _scrub_em_limit_labels(fig, move_color=move_col)
        for t in ov.texts:
            if str(t.get_text() or "").startswith("較昨日"):
                t.set_bbox(None)
                t.set_color(move_col)

    # 收／興櫃收：漲紅平黑跌綠（非漲停底）
    close_col = _qmi(
        off.change, close=off.close, prev=off.prev_close, pct=off.pct_change,
        up=UP, down=DN, flat=INK,
    )
    if off.change is not None and float(off.change) > 0:
        close_col = "#FF7A85"
    for t in ov.texts:
        s = str(t.get_text() or "").strip()
        if re.fullmatch(r"[\d,.]+", s) and float(t.get_fontsize() or 0) >= 24:
            if t.get_bbox_patch() is None:
                t.set_color(close_col)
    if off.change is not None and float(off.change) > 0:
        for t in ov.texts:
            if str(t.get_text() or "").startswith("較昨日"):
                t.set_color("#FF7A85")

    # 12 格：獨立 axes；鋪滿共線外框內緣（與頭欄白底同寬），不畫進價圖 ax
    # 價／量 axes 維持 FIG_LEFT～STRUCTURE_FIG_RIGHT（略窄＝框內右標／Y 刻度；外框仍共線）
    q_pad = 0.004
    quote_ax = fig.add_axes(
        [
            frame_left + q_pad,
            quote_band_bot,
            (frame_right - frame_left) - 2 * q_pad,
            quote_top - quote_band_bot,
        ],
        zorder=25,
    )
    quote_ax.set_facecolor(PAPER)
    quote_ax.patch.set_alpha(1.0)
    quote_vol_meta = _paint_quote_grid(quote_ax, off)
    # 硬閘：報價格底緣必須在價圖頂之上
    assert float(quote_ax.get_position().y0) >= float(main_top) - 1e-6

    # 路徑
    hi = float(max(float(np.max(ys)), prev, off.high, float(np.max(series.highs))))
    lo = float(min(float(np.min(ys)), prev, off.low, float(np.min(series.lows))))
    if off.avg_price and off.avg_price > 0:
        hi = max(hi, float(off.avg_price))
        lo = min(lo, float(off.avg_price))
    pad = max((hi - lo) * 0.10, abs(prev) * 0.002, 0.5)
    ax.set_ylim(lo - pad, hi + pad)
    # v20：價／量強制同一 xlim；開盤貼左（刻度在軸外），右＝session x_end
    x_lim = (-float(x_label_pad), float(x_end))
    ax.set_xmargin(0.0)
    vol_ax.set_xmargin(0.0)
    ax.set_xlim(*x_lim)
    vol_ax.set_xlim(*x_lim)
    # 線尾＝最後真分時（densify 已不尾延）；硬閘不准畫過 x_end
    line_tail_i = int(len(xs) - 1) if len(xs) else -1
    line_tail_x = float(xs[line_tail_i]) if line_tail_i >= 0 else None
    # 昨收參考虛線（填色基準）；五必標改 v13 圓章＋短虛線，不再拉滿幅水平線搶位
    ax.axhline(prev, color=MUTE, linestyle=(0, (4, 3)), linewidth=1.15, zorder=2, alpha=0.85)
    ax.fill_between(xs, prev, ys, where=ys >= prev, interpolate=True, color=UP, alpha=0.16, zorder=1)
    ax.fill_between(xs, prev, ys, where=ys <= prev, interpolate=True, color=DN, alpha=0.16, zorder=1)
    # 缺分已平鋪（僅中間）；連續段用 plot；x>x_end 不畫
    for i in range(len(ys) - 1):
        a, b = float(ys[i]), float(ys[i + 1])
        x0, x1 = float(xs[i]), float(xs[i + 1])
        if x0 > float(x_end) or x1 > float(x_end):
            continue
        if x1 - x0 > 8:
            continue
        if (a >= prev and b >= prev) or (a < prev and b < prev):
            ax.plot([x0, x1], [a, b], color=(UP if a >= prev else DN), lw=2.05, solid_capstyle="round", zorder=3)
        else:
            if b == a:
                continue
            t = (prev - a) / (b - a)
            xc = x0 + t * (x1 - x0)
            ax.plot([x0, xc], [a, prev], color=(UP if a >= prev else DN), lw=2.05, zorder=3)
            ax.plot([xc, x1], [prev, b], color=(UP if b >= prev else DN), lw=2.05, zorder=3)

    # v14 主圖智能標（位階＋破昨收／爆量／急殺同閘避讓）
    events = _collect_event_marks(series, xs, ys, prev)
    label_gate = _paint_smart_level_labels(
        ax, xs, ys,
        list(series.highs), list(series.lows), list(series.opens),
        off,
        close_col=close_col, up=UP, dn=DN, ink=INK, paper=PAPER,
        events=events,
    )
    # 掛在 fig 上供 render 回傳／閘門
    fig._wayne_label_gate = label_gate  # type: ignore[attr-defined]

    if series.gap_after is not None:
        import matplotlib.patches as mpatches

        gx0 = _x(series.gap_after)
        # 斜線底紋灰帶（必改 6.3）
        for a in (ax, vol_ax):
            a.axvspan(gx0, x_end, facecolor="#E8EAED", alpha=0.85, zorder=0)
            a.add_patch(
                mpatches.Rectangle(
                    (gx0, a.get_ylim()[0]), x_end - gx0, a.get_ylim()[1] - a.get_ylim()[0],
                    fill=False, hatch="///", edgecolor="#9AA0A6", linewidth=0.0, zorder=0.5,
                )
            )
        ax.text(
            (gx0 + x_end) * 0.5, hi - (hi - lo) * 0.05, "缺資料",
            fontproperties=fp(14, True), color="#3A3A3A", ha="center", va="top", zorder=6,
        )
        ax.text(
            (gx0 + x_end) * 0.5, hi - (hi - lo) * 0.12, "13:30–15:00 無分時",
            fontproperties=fp(9, False), color="#5C5C5C", ha="center", va="top", zorder=6,
        )
        # 路徑末圓點
        ax.plot([xs[-1]], [ys[-1]], "o", color=INK, markersize=5.5, zorder=8)

    # 量柱：只畫真量（Yahoo 1m／興櫃 priceByTimes 聚合）；不准造量。
    # v19：vol=0（缺分平鋪）→ **不畫柱**（舊灰 stub 高度是發明的，易被當假量）。
    # 色＝該分收 vs 前分收：漲紅／跌綠；平盤真量→相對昨收淡紅／淡綠（不准再灰）。
    vs_arr = np.asarray(vs, dtype=float)
    ys_arr = np.asarray(ys, dtype=float)
    vs_log = np.log1p(np.maximum(vs_arr, 0.0))
    vmax_s = float(np.max(vs_log)) if len(vs_log) else 1.0
    vs_disp = np.power(vs_log / vmax_s, 0.55) * vmax_s if vmax_s > 0 else vs_log
    width = 0.92
    # 平盤淡色（台股紅漲綠跌語感；真量、非假柱；比舊灰好辨）
    up_flat, dn_flat = "#E57373", "#4DB6AC"
    real_mask = vs_arr > 0
    n_flat = 0
    n_zero = int(np.sum(~real_mask))
    plot_x: List[float] = []
    plot_h: List[float] = []
    plot_c: List[str] = []
    for i in np.where(real_mask)[0]:
        if float(xs[i]) > float(x_end) + 1e-9:
            continue  # 與價線同窗：不准畫過 x_end
        yi = float(ys_arr[i])
        ref = float(prev) if int(i) == 0 else float(ys_arr[int(i) - 1])
        if yi > ref:
            col = UP
        elif yi < ref:
            col = DN
        else:
            n_flat += 1
            col = up_flat if yi >= float(prev) else dn_flat
        plot_x.append(float(xs[i]))
        plot_h.append(float(vs_disp[i]))
        plot_c.append(col)
    if plot_x:
        vol_ax.bar(
            plot_x, plot_h, width=width,
            color=plot_c, alpha=0.92, zorder=3, linewidth=0, align="center",
        )
    # 無量缺分：不畫；量軸 ylim 後強制與價軸同一 xlim（bar 不准撐破右緣）
    vol_ax.set_ylim(0, max(vmax_s * 1.18, 0.6))
    ax.set_xlim(*x_lim)
    vol_ax.set_xlim(*x_lim)
    last_vol_i = int(np.where(real_mask)[0][-1]) if np.any(real_mask) else -1
    fig._wayne_vol_bar_meta = {  # type: ignore[attr-defined]
        "n": int(len(vs_arr)),
        "n_zero_undrawn": n_zero,
        "n_real": int(np.sum(real_mask)),
        "n_flat_pale": n_flat,
        "stub_drawn": False,
        "last_vol_i": last_vol_i,
        "last_vol_x": float(xs[last_vol_i]) if last_vol_i >= 0 else None,
        "line_tail_i": line_tail_i,
        "line_tail_x": line_tail_x,
    }

    # 時軸與價／量同一 xmax：上市櫃 13:30(=270)、興櫃 15:00(=360)；標要讀得到終點
    if is_em:
        time_ticks: List[Tuple[str, float]] = [
            ("09", 0.0), ("10", 60.0), ("11", 120.0), ("12", 180.0),
            ("13", 240.0), ("14", 300.0), ("15", 360.0),
        ]
    else:
        time_ticks = [
            ("09", 0.0), ("10", 60.0), ("11", 120.0), ("12", 180.0),
            ("13:30", 270.0),  # 不准只標到 13:00／看起來停在一點
        ]
    tick_x = [t[1] for t in time_ticks]
    for a in (ax, vol_ax):
        a.set_xticks(tick_x)
        a.tick_params(axis="x", length=0, labelbottom=False, bottom=False, top=False)
        # 外框交給共線 FancyBbox；藏 spines 避免雙框／左右緣差 1px
        for sp in a.spines.values():
            sp.set_visible(False)
        a.grid(True, axis="both", color=RULE, linewidth=0.7, zorder=0)
    # Y 刻度：資料座標畫在左 gutter 內（外框內），整字可讀，不准被框線切到「59」的 5
    ax.tick_params(
        axis="y", colors=MUTE, length=2.0, labelsize=_grid_fs(10),
        direction="in", left=True, labelleft=False, right=False, labelright=False,
    )
    # 時間標：xlab 專帶（bars_top 之上、vol_bot 之下）；09／15 完整（FAIL#1/#2）
    ax.set_xticklabels([])
    vol_ax.set_xticklabels([])
    y0, y1 = ax.get_ylim()
    x_left, x_right = ax.get_xlim()
    # 刻度錨在 gutter 內，離左框線約 gutter 40%（整字入框，免「59」的 5 被切）
    tick_x = float(x_left) + max((-float(x_left)) * 0.40, 4.0)
    for yv in ax.get_yticks():
        if not (y0 < float(yv) < y1):
            continue
        # 整數價免小數；其餘跟 face 一致（左欄區間字＝A；智能標＝B 且不准壓）
        txt = f"{yv:.0f}" if abs(float(yv) - round(float(yv))) < 1e-6 else _fmt_face(float(yv))
        ax.text(
            tick_x, float(yv), txt,
            ha="left", va="center",
            fontproperties=fp(_grid_fs(10), False), color="#CBD5E1",
            zorder=36, clip_on=False,
        )
    vol_ax.set_yticks([])
    vol_ax.text(
        0.018, 0.90, "量(張)", transform=vol_ax.transAxes,
        fontproperties=fp(_grid_fs(10), False), color=MUTE,
        va="top", ha="left", zorder=36, clip_on=False,
    )

    # 底三條：左／右對齊共線外框（v8 用 left_f～0.82 與框錯位）
    _paint_range_bars(
        fig, off, y_bot=0.016, left=frame_left, right=frame_right,
    )
    # v17：全日對均量改寫十二格；分時量圖不准再掛 N% 錨
    label_gate = dict(getattr(fig, "_wayne_label_gate", {}) or {})
    label_gate["vol_ratio"] = quote_vol_meta
    label_gate["x_label_pad"] = float(x_label_pad)
    label_gate["vol_bars"] = dict(getattr(fig, "_wayne_vol_bar_meta", {}) or {})
    fig._wayne_label_gate = label_gate  # type: ignore[attr-defined]

    xlab_y = 0.5 * (xlab_bot + xlab_top)
    chart_w = right_f - left_f
    x_min = -float(x_label_pad)
    x_span_data = float(x_end) - x_min
    for i, (tlab, tx) in enumerate(time_ticks):
        # 對齊 set_xlim(-pad, x_end)；價線／量柱同一窗，終點標＝session 真結束
        xf = left_f + chart_w * ((float(tx) - x_min) / x_span_data)
        if i == 0:
            xf = left_f + 0.006
            ha = "left"
        elif i == len(time_ticks) - 1:
            xf = right_f - 0.006
            ha = "right"
        else:
            ha = "center"
        fig.text(
            xf, xlab_y, tlab,
            fontproperties=fp(_chart_label_fs(11 if ":" in tlab else 12), True), color="#CBD5E1",
            ha=ha, va="center",
            transform=fig.transFigure, clip_on=False, zorder=35,
        )
    label_gate["x_end"] = float(x_end)
    label_gate["session_end"] = "15:00" if is_em else "13:30"
    label_gate["time_ticks"] = [list(t) for t in time_ticks]
    label_gate["line_tail_i"] = line_tail_i
    label_gate["line_tail_x"] = line_tail_x
    label_gate["line_tail_hm"] = (
        times[line_tail_i].strftime("%H:%M") if line_tail_i >= 0 else None
    )
    # 收尾再鎖同一 xlim（避免任何 artist 撐軸）
    ax.set_xlim(*x_lim)
    vol_ax.set_xlim(*x_lim)
    fig._wayne_label_gate = label_gate  # type: ignore[attr-defined]

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    try:
        from ink_chart_theme import apply_night_glass

        apply_night_glass(fig)
    except Exception:
        pass
    fig.savefig(out_path, facecolor=fig.get_facecolor(), edgecolor="none")
    gate = getattr(fig, "_wayne_label_gate", {"pass": False, "n_labels": 0})
    plt.close(fig)
    return out_path, dict(gate)


def _paint_sparse_marks(ax, series: PathSeries, xs, ys, prev: float) -> None:
    """走勢重點稀疏標：offset 拉離價線，儘量不壓折線。"""
    from ink_chart_theme import DN, INK, UP, fp
    import numpy as np

    marks: List[Tuple[float, float, str, str, Tuple[float, float]]] = []
    for x, y in zip(xs, ys):
        if float(y) < prev:
            # 破昨收下偏，避開折線
            marks.append((float(x), float(y), "破昨收", DN, (14, -22)))
            break
    # 急殺：真跌段；缺資料邊界前 5 分內的路徑低點不算（避免假崖）
    if len(ys) >= 8:
        gap_cut = None
        if series.gap_after is not None:
            gap_cut = (series.gap_after.hour - 9) * 60 + series.gap_after.minute
        # 找最大 8–20 分跌幅窗
        best = None
        for i in range(len(ys)):
            for j in range(i + 1, len(ys)):
                mins = float(xs[j] - xs[i])
                if mins > 20:
                    break
                if mins < 8:
                    continue
                if gap_cut is not None and float(xs[j]) >= gap_cut - 5:
                    continue
                drop = (float(ys[j]) - float(ys[i])) / float(ys[i]) if ys[i] else 0.0
                if drop <= -0.05 and (best is None or drop < best[0]):
                    best = (drop, float(xs[j]), float(ys[j]))
        if best is not None:
            marks.append((best[1], best[2], "急殺", DN, (16, -24)))
    vs = np.asarray(series.volumes_lots, dtype=float)
    if len(vs) and float(np.max(vs)) > 0:
        med = float(np.median(vs[vs > 0])) if np.any(vs > 0) else 0.0
        i = int(np.argmax(vs))
        if med > 0 and vs[i] >= med * 6:
            marks.append(
                (float(xs[i]), float(ys[i]), "爆量", UP if ys[i] >= prev else DN, (14, 22))
            )
    kept: List[Tuple[float, float, str, str, Tuple[float, float]]] = []
    for m in marks:
        if any(abs(m[0] - k[0]) < 22 and m[2] == k[2] for k in kept):
            continue
        # 同類近鄰也避開
        if any(abs(m[0] - k[0]) < 14 for k in kept):
            # 改 offset 方向
            ox, oy = m[4]
            m = (m[0], m[1], m[2], m[3], (ox, -oy if oy > 0 else 18))
        kept.append(m)
    for x, y, lab, col, (ox, oy) in kept[:3]:
        # 事件標加大（交叉必改 3.1 ≈28–32px @200dpi → ~11.5–12pt）
        ax.annotate(
            lab, xy=(x, y), xytext=(ox, oy), textcoords="offset points",
            fontproperties=fp(_chart_label_fs(12), True), color=INK,
            bbox=dict(boxstyle="round,pad=0.32", facecolor="#1E293B", edgecolor=col, linewidth=1.0),
            arrowprops=dict(arrowstyle="-", color=col, lw=0.85, shrinkA=0, shrinkB=2),
            zorder=7,
            annotation_clip=False,
        )


def default_out_dir() -> str:
    env = os.environ.get("WAYNE_INTRADAY_PREVIEW_DIR", "").strip()
    if env:
        return env
    for store in (
        "/cursor/stores/self/media/intraday-chart5-lookup-wire-20261030",
        "/cursor/stores/bc-01a0d9ba-b7e3-7f56-802d-4c6e57f8ad9e/media/intraday-chart5-lookup-wire-20261030",
        "/cursor/stores/self/media/intraday-v20-align-20261030",
        "/cursor/stores/bc-01a0d9ba-b7e3-7f56-802d-4c6e57f8ad9e/media/intraday-v20-align-20261030",
    ):
        parent = os.path.dirname(store)
        if os.path.isdir(parent) or os.path.isdir(store):
            return store
    return os.path.join(_ROOT, "artifacts", "intraday-open-close-preview")


def resolve_intraday_market(
    stock_id: str,
    db_path: Optional[str] = None,
    *,
    hits: Optional[Sequence[Dict[str, Any]]] = None,
    card: Optional[Dict[str, Any]] = None,
) -> str:
    """回 TW／TWO／EM。先 hits／card，再庫；興櫃優先於上櫃 Yahoo 後綴。"""
    sid = str(stock_id or "").strip()
    for src in (card, *(list(hits or [])[:1])):
        if not isinstance(src, dict):
            continue
        raw = str(
            src.get("market")
            or src.get("market_type")
            or src.get("listing")
            or src.get("universe")
            or ""
        ).strip().upper()
        if raw in ("EM", "EMERGING", "ESB", "興櫃"):
            return "EM"
        if raw in ("TWO", "TPEX", "OTC", "ROCO", "上櫃"):
            return "TWO"
        if raw in ("TW", "TWSE", "TSE", "上市"):
            return "TW"
        qs = str(src.get("quote_source") or "").strip()
        if qs == "emerging_quotes":
            return "EM"
    path = db_path or os.path.join(_ROOT, "data", "wayne_market.db")
    try:
        from universe import stock_is_emerging

        if stock_is_emerging(sid, path):
            return "EM"
    except Exception:
        pass
    try:
        from stock_links import quote_market

        m = str(quote_market(sid, path) or "").strip().upper()
        if m in ("EM", "EMERGING", "ESB"):
            return "EM"
        if m in ("TWO", "TPEX", "OTC", "ROCO"):
            return "TWO"
        if m in ("TW", "TWSE", "TSE"):
            return "TW"
    except Exception:
        pass
    return "TW"


def resolve_intraday_asof_ymd(
    db_path: Optional[str] = None,
    *,
    prefer: Optional[str] = None,
    now: Optional[datetime] = None,
) -> str:
    """台北日曆日 YYYYmmdd；休市往回跳最近開市日。不准假日期。"""
    raw = str(prefer or "").strip().replace("-", "")
    if len(raw) == 8 and raw.isdigit():
        return raw
    try:
        from config import taipei_today_str

        today = taipei_today_str()
    except Exception:
        dt = now or datetime.now(TZ)
        if getattr(dt, "tzinfo", None) is None:
            dt = dt.replace(tzinfo=TZ)
        else:
            dt = dt.astimezone(TZ)
        today = dt.strftime("%Y%m%d")
    try:
        from tw_holidays import lookup_tw_session, previous_tw_trading_day

        st = lookup_tw_session(today, db_path)
        if st.get("kind") == "open":
            return today
        prev = previous_tw_trading_day(today, db_path)
        return prev or today
    except Exception:
        return today


def prepare_lookup_intraday_series(
    stock_id: str,
    stock_name: str = "",
    db_path: Optional[str] = None,
    *,
    market: Optional[str] = None,
    asof_ymd: Optional[str] = None,
    card: Optional[Dict[str, Any]] = None,
    hits: Optional[Sequence[Dict[str, Any]]] = None,
    live_quote: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[Any], str, str]:
    """查股第 5 張：paint 外抓真分時（可與 1–4 張重疊）。回 (series, ymd, market)。

    無真路徑 → (None, ymd, market)。不准假延長。
    盤中無今日日收列時可帶 live_quote 組骨架（6442 光聖）。
    """
    sid = str(stock_id or "").strip()
    if not sid:
        return None, "", ""
    path_db = db_path or os.path.join(_ROOT, "data", "wayne_market.db")
    name = str(stock_name or "").strip()
    if not name and isinstance(card, dict):
        name = str(card.get("stock_name") or card.get("name") or "").strip()
    if not name:
        name = sid
    mkt = str(market or "").strip().upper()
    if mkt not in ("TW", "TWO", "EM"):
        mkt = resolve_intraday_market(sid, path_db, hits=hits, card=card)
    prefer = str(asof_ymd or "").strip().replace("-", "")[:8]
    if len(prefer) != 8 or not prefer.isdigit():
        prefer = ""
        if isinstance(card, dict):
            prefer = str(
                card.get("latest_date") or card.get("as_of") or ""
            ).replace("-", "")[:8]
            if len(prefer) != 8 or not prefer.isdigit():
                prefer = ""
    ymd = resolve_intraday_asof_ymd(path_db, prefer=prefer or None)
    live = live_quote if isinstance(live_quote, dict) else None
    series = build_series(
        sid, name, mkt, db_path=path_db, ymd=ymd, live_quote=live
    )
    if series is None and not prefer:
        # 沒有高低卡指定日才准退前一開市日；有指定日就跟卡走，不准默默換日戳
        try:
            from tw_holidays import previous_tw_trading_day

            prev = previous_tw_trading_day(ymd, path_db)
        except Exception:
            prev = ""
        if prev and prev != ymd:
            series = build_series(
                sid, name, mkt, db_path=path_db, ymd=prev, live_quote=live
            )
            ymd = prev or ymd
    if series is None:
        logger.info(
            "查股當天走勢無真路徑 code=%s market=%s ymd=%s", sid, mkt, ymd
        )
    return series, ymd, mkt


def render_lookup_intraday_result(
    stock_id: str,
    stock_name: str = "",
    db_path: Optional[str] = None,
    save_path: Optional[str] = None,
    *,
    market: Optional[str] = None,
    asof_ymd: Optional[str] = None,
    card: Optional[Dict[str, Any]] = None,
    hits: Optional[Sequence[Dict[str, Any]]] = None,
    live_quote: Optional[Dict[str, Any]] = None,
    series: Optional[Any] = None,
    series_ymd: Optional[str] = None,
    series_market: Optional[str] = None,
) -> Tuple[str, str]:
    """查股第 5 張：當天走勢（開→收）v20 墨線臉。不是買訊。

    無真官方日值或真分時路徑 → 回空字串（不上假圖）。
    可吃 prepare_lookup_intraday_series 預抓的 series（paint worker 只渲、不重抓網）。
    盤中 live_quote 疊進頭欄／現價標（日收 API 未更新時不准釘昨收）；路徑仍只認真分時。
    """
    sid = str(stock_id or "").strip()
    if not sid:
        return "", ""
    path_db = db_path or os.path.join(_ROOT, "data", "wayne_market.db")
    out = str(save_path or "").strip()
    if not out:
        out = os.path.join(
            path_db and os.path.dirname(path_db) or ".",
            "charts",
            f"{sid}_intraday.png",
        )
    name = str(stock_name or "").strip()
    if not name and isinstance(card, dict):
        name = str(card.get("stock_name") or card.get("name") or "").strip()
    if not name or name == sid:
        try:
            import sqlite3

            con = sqlite3.connect(path_db)
            row = con.execute(
                "SELECT stock_name FROM stock_universe WHERE stock_id=?",
                (sid,),
            ).fetchone()
            con.close()
            got = str(row[0]).strip() if row and row[0] else ""
            if got and got != sid:
                name = got
        except Exception:
            pass
    if not name:
        name = sid
    ymd = str(series_ymd or "").strip().replace("-", "")[:8]
    mkt = str(series_market or market or "").strip().upper()
    # 防呆：呼叫端若把 prepare_lookup_intraday_series 整包 tuple 當 series=
    # （series, ymd, mkt），這裡拆開，不准渲圖 AttributeError 變默默缺第 5 張。
    if isinstance(series, tuple):
        if len(series) >= 3:
            series, ymd_t, mkt_t = series[0], series[1], series[2]
            if not ymd:
                ymd = str(ymd_t or "").strip().replace("-", "")[:8]
            if not mkt:
                mkt = str(mkt_t or "").strip().upper()
        elif len(series) >= 1:
            series = series[0]
        else:
            series = None
    live = live_quote if isinstance(live_quote, dict) else None
    if series is None:
        series, ymd, mkt = prepare_lookup_intraday_series(
            sid,
            name,
            path_db,
            market=market,
            asof_ymd=asof_ymd,
            card=card,
            hits=hits,
            live_quote=live,
        )
    if series is None:
        return "", ""
    if mkt not in ("TW", "TWO", "EM"):
        mkt = resolve_intraday_market(sid, path_db, hits=hits, card=card)
    if len(ymd) != 8 or not ymd.isdigit():
        ymd = resolve_intraday_asof_ymd(path_db, prefer=None)
    series = apply_live_quote_to_series(series, live)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    # LAB-ONLY：當天走勢記號入口（旗標預設關＝no-op；axes 由 render_path 內畫）
    # 過閘後再於 render_path／此處延伸 LAB_BUY_W3_START／REL_HIGH_SELL
    try:
        from wayne_navigator import _maybe_lab_lookup_marks

        _maybe_lab_lookup_marks(
            None, None, None, chart_kind="intraday", card=card if isinstance(card, dict) else None
        )
    except Exception:
        pass
    try:
        _path, gate = render_path(series, out, db_path=path_db)
    except Exception:
        logger.exception("查股當天走勢渲圖失敗 code=%s", sid)
        return "", ""
    if not _path or not os.path.isfile(_path):
        return "", ""
    sess = "09:00–15:00" if mkt == "EM" else "09:00–13:30"
    # caption 標真日戳（跟高低卡 asof／實際分時日），不准只寫「當天」讓人猜
    day_lab = ymd
    if len(ymd) == 8 and ymd.isdigit():
        day_lab = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}"
    cap = f"當天走勢（開→收・{day_lab}・{sess}・非買訊）"
    if gate and not gate.get("pass"):
        logger.warning(
            "查股當天走勢 label_gate 未過 code=%s gate=%s", sid, gate
        )
    return _path, cap


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Preview／本機渲 ink 今日開→收 v20（真數；不是買訊）")
    ap.add_argument("--out-dir", default=default_out_dir())
    ap.add_argument("--db", default=os.path.join(_ROOT, "data", "wayne_market.db"))
    ap.add_argument("--ymd", default=ASOF_YMD)
    ap.add_argument("--prefix", default="preview-v20")
    ap.add_argument("--only", default="", help="comma stock ids; empty=all")
    ap.add_argument(
        "--set",
        default="v13",
        choices=("v13", "base"),
        help="v13=十檔抽測（含6274）；base=舊五檔",
    )
    args = ap.parse_args(list(argv) if argv is not None else None)

    out_dir = args.out_dir
    os.makedirs(out_dir, exist_ok=True)
    results: List[Dict[str, Any]] = []
    notices_all: Dict[str, List[str]] = {}
    gates: Dict[str, Any] = {}
    only = {s.strip() for s in str(args.only or "").split(",") if s.strip()}
    symbols = PREVIEW_V13_SYMBOLS if args.set == "v13" else PREVIEW_SYMBOLS

    for sid, name, market in symbols:
        if only and sid not in only:
            continue
        slug = _SLUG.get(sid, sid)
        out_path = os.path.join(out_dir, f"{args.prefix}-{sid}-{slug}.png")
        series = build_series(sid, name, market, db_path=args.db, ymd=args.ymd)
        if series is None:
            render_empty(out_path, stock_id=sid, name=name, market=market, reason="官方日值或路徑不可用")
            results.append({"stock_id": sid, "name": name, "market": market, "path": out_path, "ok": False, "n": 0})
            gates[sid] = {"pass": False, "reason": "no_series"}
            print(f"[empty] {sid} {name} -> {out_path}")
            continue
        _path, gate = render_path(series, out_path, db_path=args.db)
        notices_all[sid] = list(series.notices)
        gates[sid] = gate
        results.append(
            {
                "stock_id": sid,
                "name": name,
                "market": market,
                "path": out_path,
                "ok": True,
                "gate_pass": bool(gate.get("pass")),
                "n": len(series.closes),
                "path_source": series.path_source,
                "official_source": series.official.source,
                "t0": series.times[0].isoformat(),
                "t1": series.times[-1].isoformat(),
                "gap": series.gap_after.isoformat() if series.gap_after else "",
                "close": series.official.close,
                "prev": series.official.prev_close,
                "turnover_k": series.official.turnover_k,
                "avg": series.official.avg_price,
                "amp": series.official.amplitude_pct,
                "qavg": series.official.q_avg_vol_lots,
                "w52h": series.official.w52_high,
                "w52l": series.official.w52_low,
                "prev_vol": series.official.prev_volume_lots,
                "prev_turnover_k": series.official.prev_turnover_k,
                "notices": series.notices,
                "label_gate": gate,
            }
        )
        gflag = "GATE_OK" if gate.get("pass") else "GATE_FAIL"
        print(
            f"[ok] {sid} {name} n={len(series.closes)} {gflag} "
            f"ov={gate.get('full_overlap_pairs')} path={gate.get('full_path_hits')} "
            f"{series.times[0].strftime('%H:%M')}→{series.times[-1].strftime('%H:%M')} "
            f"off={series.official.close} -> {out_path}"
        )

    stamp_day = (
        "20261030"
        if any(
            str(args.prefix).startswith(p)
            for p in (
                "preview-v15", "preview-v16", "preview-v17",
                "preview-v18", "preview-v19", "preview-v20",
            )
        )
        else "20261029"
    )
    manifest = os.path.join(out_dir, f"{args.prefix}-manifest-{stamp_day}.txt")
    with open(manifest, "w", encoding="utf-8") as f:
        f.write(f"as_of_taipei={datetime.now(TZ).isoformat()}\n")
        f.write(f"version={args.prefix}\n")
        f.write("not_buy_signal=1\n")
        f.write("phone_wired=0\n")
        for r in results:
            f.write(
                f"{r['stock_id']}\t{r['name']}\t{r['market']}\tok={int(r['ok'])}\t"
                f"gate={int(bool(r.get('gate_pass')))}\tn={r.get('n', 0)}\t{r['path']}\n"
            )
            for n in r.get("notices") or []:
                f.write(f"  notice\t{n}\n")
    with open(os.path.join(out_dir, f"{args.prefix}-notices-{stamp_day}.json"), "w", encoding="utf-8") as f:
        json.dump(notices_all, f, ensure_ascii=False, indent=2)
    class _GateEnc(json.JSONEncoder):
        def default(self, o: Any) -> Any:  # noqa: ANN401
            if hasattr(o, "item"):
                try:
                    return o.item()
                except Exception:
                    return str(o)
            if isinstance(o, (set, tuple)):
                return list(o)
            return str(o)

    with open(os.path.join(out_dir, f"{args.prefix}-label-gate-{stamp_day}.json"), "w", encoding="utf-8") as f:
        json.dump(gates, f, ensure_ascii=False, indent=2, cls=_GateEnc)
    print(f"[manifest] {manifest}")
    ok_all = all(r["ok"] for r in results) and all(
        bool((gates.get(r["stock_id"]) or {}).get("pass")) for r in results if r.get("ok")
    )
    if not ok_all:
        fails = [
            r["stock_id"] for r in results
            if not r.get("ok") or not (gates.get(r["stock_id"]) or {}).get("pass")
        ]
        print(f"[gate-fail] {fails}")
    return 0 if ok_all else 2


if __name__ == "__main__":
    raise SystemExit(main())
