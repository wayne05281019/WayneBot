# -*- coding: utf-8 -*-
"""Cursor／本機問價唯一真口：先官方補洞再報價。

話筒與 Cursor 都可能讀到過期 `daily_quotes`。本模組強制：
1) Asia/Taipei 牆鐘
2) 對該月（必要時上個月）走 TWSE／TPEx STOCK_DAY 補洞
3) 只報 fuse_end 可收日以內的官方 OHLC＋量
4) 缺真數＝明示 missing，不准念舊收冒充「現在」

非買訊；不准改黃金買點。
"""
from __future__ import annotations

import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger("WayneBot.QuoteTruth")

TP = timezone(timedelta(hours=8))


def default_db_path() -> str:
    for p in (
        os.environ.get("WAYNE_DB_PATH") or "",
        "data/wayne_market.db",
        "/opt/render/project/src/data/wayne_market.db",
    ):
        p = str(p or "").strip()
        if p and os.path.isfile(p):
            return p
    return "data/wayne_market.db"


def _ymd(now: Optional[datetime] = None) -> str:
    n = now or datetime.now(TP)
    if n.tzinfo is None:
        n = n.replace(tzinfo=TP)
    return n.astimezone(TP).strftime("%Y%m%d")


def _fuse_cap(now: Optional[datetime] = None) -> str:
    try:
        from trading_calendar import fuse_end_trading_date

        return str(fuse_end_trading_date(now=now) or "").replace("-", "")[:8]
    except Exception:
        return _ymd(now)


def _months_to_heal(cap: str) -> List[str]:
    if len(cap) != 8:
        return []
    y, m = int(cap[:4]), int(cap[4:6])
    out = [f"{y:04d}{m:02d}"]
    if m == 1:
        out.append(f"{y-1:04d}12")
    else:
        out.append(f"{y:04d}{m-1:02d}")
    return out


def heal_stock_official(
    stock_id: str,
    *,
    db_path: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """對代號補當月＋上月官方日 K；回最新可收列。"""
    sid = str(stock_id or "").strip()
    path = db_path or default_db_path()
    cap = _fuse_cap(now)
    out: Dict[str, Any] = {
        "ok": False,
        "stock_id": sid,
        "db_path": path,
        "fuse_end": cap,
        "as_of": "",
        "open": None,
        "high": None,
        "low": None,
        "close": None,
        "volume": None,
        "pct_change": None,
        "stock_name": "",
        "source_zh": "official_STOCK_DAY",
        "healed_rows": 0,
        "missing_zh": "",
        "tz": "Asia/Taipei",
    }
    if not sid or not sid.isdigit() or len(sid) > 6:
        out["missing_zh"] = "代號無效"
        return out
    if not path or not os.path.isfile(path):
        out["missing_zh"] = f"資料庫不存在：{path}"
        return out

    try:
        from biaoke_walk import (
            _market_of,
            fetch_stock_month,
            upsert_fetched_quotes,
        )
    except Exception as exc:
        out["missing_zh"] = f"無法載入補洞模組：{exc}"
        return out

    market = _market_of(path, sid)
    name = sid
    conn = sqlite3.connect(path, timeout=30.0)
    try:
        uni = conn.execute(
            "SELECT market_type, stock_name FROM stock_universe WHERE stock_id=? LIMIT 1",
            (sid,),
        ).fetchone()
        if uni:
            mkt = str(uni[0] or "").strip().upper()
            if mkt in ("EM", "EMERGING", "興櫃"):
                out["missing_zh"] = "興櫃不走 STOCK_DAY 補洞"
                return out
            if uni[1]:
                name = str(uni[1])
        row = conn.execute(
            "SELECT stock_name FROM daily_quotes WHERE stock_id=? "
            "AND IFNULL(stock_name,'')!='' ORDER BY date DESC LIMIT 1",
            (sid,),
        ).fetchone()
        if row and row[0]:
            name = str(row[0])
    except sqlite3.Error:
        pass
    finally:
        conn.close()

    healed = 0
    for ym in _months_to_heal(cap):
        try:
            rows = fetch_stock_month(
                sid, ym, market=market, name=name, tries=2
            ) or []
        except Exception:
            rows = []
        if rows:
            healed += int(upsert_fetched_quotes(path, rows) or 0)

    out["healed_rows"] = healed
    # STOCK_DAY 漲跌欄空會寫 pct=0：用前收修「有漲跌卻平盤」錯列
    try:
        from biaoke_walk import repair_flat_pct_change

        repair_flat_pct_change(path, stock_ids=[sid])
    except Exception:
        pass
    conn = sqlite3.connect(path, timeout=30.0)
    try:
        row = conn.execute(
            """
            SELECT date, open, high, low, close, volume, pct_change, stock_name
            FROM daily_quotes
            WHERE stock_id=? AND length(date)=8 AND date<=?
            ORDER BY date DESC LIMIT 1
            """,
            (sid, cap),
        ).fetchone()
    except sqlite3.Error as exc:
        out["missing_zh"] = f"讀庫失敗：{exc}"
        return out
    finally:
        conn.close()

    if not row or row[4] is None:
        out["missing_zh"] = f"{sid} 在 fuse_end={cap} 前無官方收"
        return out

    out.update(
        {
            "ok": True,
            "as_of": str(row[0]),
            "open": float(row[1]) if row[1] is not None else None,
            "high": float(row[2]) if row[2] is not None else None,
            "low": float(row[3]) if row[3] is not None else None,
            "close": float(row[4]) if row[4] is not None else None,
            "volume": float(row[5]) if row[5] is not None else None,
            "pct_change": float(row[6]) if row[6] is not None else None,
            "stock_name": str(row[7] or name or sid),
        }
    )
    return out


def format_quote_zh(q: Dict[str, Any]) -> str:
    """給 Cursor 回覆用的一行真價；缺真數明講。"""
    if not q or not q.get("ok"):
        return (
            f"{q.get('stock_id') or '？'} 沒有可報的官方收"
            f"（{q.get('missing_zh') or '缺真數'}；fuse_end={q.get('fuse_end') or '？'}）。"
            "不准用本機舊收冒充。"
        )
    sid = q.get("stock_id")
    name = q.get("stock_name") or sid
    as_of = q.get("as_of")
    mmdd = f"{as_of[4:6]}/{as_of[6:8]}" if len(str(as_of)) == 8 else as_of
    c = q.get("close")
    o, h, l, v = q.get("open"), q.get("high"), q.get("low"), q.get("volume")
    pct = q.get("pct_change")
    pct_s = f"{pct:+.2f}%" if isinstance(pct, (int, float)) else ""
    return (
        f"{sid} {name} 官方收 {mmdd}："
        f"開 {o} 高 {h} 低 {l} 收 {c} {pct_s} 量 {v}（張／來源 STOCK_DAY；Asia/Taipei）"
    )


def need_heal_for_fuse(
    db_path: str,
    stock_id: str,
    *,
    fuse_end: Optional[str] = None,
    now: Optional[datetime] = None,
) -> bool:
    """庫內該股最新完整收若落後 fuse_end，或根本沒有 fuse_end 當日列 → 要補。"""
    sid = str(stock_id or "").strip()
    cap = str(fuse_end or _fuse_cap(now) or "").replace("-", "")[:8]
    if not sid or not cap or not db_path or not os.path.isfile(db_path):
        return False
    conn = sqlite3.connect(db_path, timeout=30.0)
    try:
        row = conn.execute(
            """
            SELECT date FROM daily_quotes
            WHERE stock_id=? AND length(date)=8 AND date<=?
              AND close IS NOT NULL AND close>0
            ORDER BY date DESC LIMIT 1
            """,
            (sid, cap),
        ).fetchone()
    except sqlite3.Error:
        return True
    finally:
        conn.close()
    if not row:
        return True
    return str(row[0] or "") < cap


# 全日上市櫃齊備門檻（對齊 DataFetcher.fill_historical_market_days 預設）
MARKET_FULL_MIN_ROWS = 1500
# 全日行情下，法人非 0 列至少要到這數才算「T86 齊」（防 MI_INDEX 只留十幾檔舊法人就假齊）
CHIPS_FULL_MIN_ROWS = 500


def chips_rows_on_date(db_path: str, ymd: str, *, market: str = "") -> int:
    """某日「三大法人任一欄非 0」的列數；market 可限 TW／TWO。"""
    path = str(db_path or "").strip()
    ds = str(ymd or "").replace("-", "")[:8]
    mkt = str(market or "").strip().upper()
    if not path or not os.path.isfile(path) or len(ds) != 8:
        return 0
    con = sqlite3.connect(path, timeout=30.0)
    try:
        if mkt:
            row = con.execute(
                """
                SELECT COUNT(*) FROM daily_quotes
                WHERE replace(date,'-','')=?
                  AND UPPER(COALESCE(market,''))=?
                  AND (
                    ABS(COALESCE(foreign_net,0))
                    + ABS(COALESCE(trust_net,0))
                    + ABS(COALESCE(dealer_net,0))
                  ) > 0
                """,
                (ds, mkt),
            ).fetchone()
        else:
            row = con.execute(
                """
                SELECT COUNT(*) FROM daily_quotes
                WHERE replace(date,'-','')=?
                  AND (
                    ABS(COALESCE(foreign_net,0))
                    + ABS(COALESCE(trust_net,0))
                    + ABS(COALESCE(dealer_net,0))
                  ) > 0
                """,
                (ds,),
            ).fetchone()
        return int(row[0] or 0) if row else 0
    except Exception:
        return 0
    finally:
        con.close()


def quote_rows_on_date_market(db_path: str, ymd: str, market: str) -> int:
    path = str(db_path or "").strip()
    ds = str(ymd or "").replace("-", "")[:8]
    mkt = str(market or "").strip().upper()
    if not path or not os.path.isfile(path) or len(ds) != 8 or not mkt:
        return 0
    con = sqlite3.connect(path, timeout=30.0)
    try:
        row = con.execute(
            """
            SELECT COUNT(*) FROM daily_quotes
            WHERE replace(date,'-','')=? AND UPPER(COALESCE(market,''))=?
            """,
            (ds, mkt),
        ).fetchone()
        return int(row[0] or 0) if row else 0
    except Exception:
        return 0
    finally:
        con.close()


# 上市／上櫃分開的齊備門檻（對齊 DataFetcher 約 800／600）
_CHIPS_SIDE_GATES = (
    ("TW", 800, 500),
    ("TWO", 600, 300),
)


def chips_coverage_thin(
    db_path: str,
    ymd: str,
    *,
    min_quote_rows: int = MARKET_FULL_MIN_ROWS,
    min_chip_rows: int = CHIPS_FULL_MIN_ROWS,
) -> bool:
    """全日行情已齊、但法人列稀疏 → 假齊，要重跑 T86。

    上市／上櫃分開看：不准「上市法人齊、櫃買全 0」仍報已齊。
    """
    qn = quote_rows_on_date(db_path, ymd)
    cn = chips_rows_on_date(db_path, ymd)
    if qn >= max(1, int(min_quote_rows or MARKET_FULL_MIN_ROWS)):
        if cn < max(1, int(min_chip_rows or CHIPS_FULL_MIN_ROWS)):
            return True
    for mkt, q_min, c_min in _CHIPS_SIDE_GATES:
        mq = quote_rows_on_date_market(db_path, ymd, mkt)
        if mq < q_min:
            continue
        mc = chips_rows_on_date(db_path, ymd, market=mkt)
        if mc < c_min:
            return True
    return False


def latest_market_t86_date(
    db_path: str,
    *,
    fuse_end: Optional[str] = None,
    now: Optional[datetime] = None,
) -> str:
    """庫內已有「全市場任一檔非 0 法人」的最新交易日（≤ fuse_end）。

    全日行情日另要求法人非 0 列達 CHIPS_FULL_MIN_ROWS，不准 11 檔舊法人冒充整庫齊。
    小庫／單測（當日行情列 < MARKET_FULL_MIN_ROWS）仍認「有任一非 0」即可。
    """
    path = str(db_path or "")
    cap = str(fuse_end or _fuse_cap(now) or "").replace("-", "")[:8]
    if not path or not os.path.isfile(path) or len(cap) != 8:
        return ""
    conn = sqlite3.connect(path, timeout=30.0)
    try:
        rows = conn.execute(
            """
            SELECT replace(date,'-','') AS d,
                   COUNT(*) AS qn,
                   SUM(
                     CASE WHEN (
                       ABS(COALESCE(foreign_net,0))
                       + ABS(COALESCE(trust_net,0))
                       + ABS(COALESCE(dealer_net,0))
                     ) > 0 THEN 1 ELSE 0 END
                   ) AS cn
            FROM daily_quotes
            WHERE length(replace(date,'-',''))=8 AND replace(date,'-','')<=?
            GROUP BY replace(date,'-','')
            HAVING cn > 0
            ORDER BY d DESC
            """,
            (cap,),
        ).fetchall()
    except sqlite3.Error:
        return ""
    finally:
        conn.close()
    for d, qn, cn in rows:
        ds = str(d or "")
        # 含上市／上櫃分邊：櫃買全空不准當齊備日
        if chips_coverage_thin(path, ds):
            continue
        # 小庫／單測：有任一非 0 即可
        if int(qn or 0) < MARKET_FULL_MIN_ROWS and int(cn or 0) > 0:
            return ds
        if int(qn or 0) >= MARKET_FULL_MIN_ROWS and int(cn or 0) > 0:
            return ds
    return ""


def thin_chip_open_days(
    db_path: str,
    *,
    fuse_end: Optional[str] = None,
    lookback_open_days: int = 8,
    now: Optional[datetime] = None,
) -> List[str]:
    """fuse_end 往回 lookback 開市日中，全日行情但法人稀疏的日期。"""
    path = str(db_path or "")
    cap = str(fuse_end or _fuse_cap(now) or "").replace("-", "")[:8]
    if not path or not os.path.isfile(path) or len(cap) != 8:
        return []
    try:
        from trading_calendar import iter_tw_open_days, last_open_calendar_day_on_or_before
    except Exception:
        return []
    probe = last_open_calendar_day_on_or_before(cap)
    for _ in range(max(0, int(lookback_open_days or 1) - 1)):
        y = datetime.strptime(probe, "%Y%m%d") - timedelta(days=1)
        prev = last_open_calendar_day_on_or_before(y.strftime("%Y%m%d"))
        if not prev or prev >= probe:
            break
        probe = prev
    out: List[str] = []
    for d in iter_tw_open_days(probe or cap, cap):
        if chips_coverage_thin(path, d):
            out.append(d)
    return out


def need_chips_for_fuse(
    db_path: str,
    *,
    fuse_end: Optional[str] = None,
    now: Optional[datetime] = None,
) -> bool:
    """全市場 T86 最新日若落後 fuse_end、或近窗全日行情日法人稀疏 → 要補。"""
    cap = str(fuse_end or _fuse_cap(now) or "").replace("-", "")[:8]
    if not cap:
        return False
    if thin_chip_open_days(db_path, fuse_end=cap, now=now):
        return True
    last = latest_market_t86_date(db_path, fuse_end=cap, now=now)
    return (not last) or last < cap


def quote_rows_on_date(db_path: str, ymd: str) -> int:
    """某日 daily_quotes 列數（不分上市櫃）。"""
    path = str(db_path or "").strip()
    ds = str(ymd or "").replace("-", "")[:8]
    if not path or not os.path.isfile(path) or len(ds) != 8:
        return 0
    con = sqlite3.connect(path)
    try:
        row = con.execute(
            "SELECT COUNT(*) FROM daily_quotes WHERE replace(date,'-','')=?",
            (ds,),
        ).fetchone()
        return int(row[0] or 0) if row else 0
    except Exception:
        return 0
    finally:
        con.close()


def latest_full_quote_date(
    db_path: str,
    *,
    fuse_end: Optional[str] = None,
    min_rows: int = MARKET_FULL_MIN_ROWS,
) -> str:
    """≤ fuse_end 最近一個「列數達全日門檻」的交易日。"""
    path = str(db_path or "").strip()
    cap = str(fuse_end or _fuse_cap() or "").replace("-", "")[:8]
    if not path or not os.path.isfile(path) or len(cap) != 8:
        return ""
    thr = max(1, int(min_rows or MARKET_FULL_MIN_ROWS))
    con = sqlite3.connect(path)
    try:
        row = con.execute(
            """
            SELECT replace(date,'-','') AS d, COUNT(*) AS n
            FROM daily_quotes
            WHERE replace(date,'-','') <= ?
            GROUP BY replace(date,'-','')
            HAVING n >= ?
            ORDER BY d DESC
            LIMIT 1
            """,
            (cap, thr),
        ).fetchone()
        return str(row[0] or "") if row else ""
    except Exception:
        return ""
    finally:
        con.close()


def need_market_quotes_for_fuse(
    db_path: str,
    *,
    fuse_end: Optional[str] = None,
    now: Optional[datetime] = None,
    min_rows: int = MARKET_FULL_MIN_ROWS,
) -> bool:
    """fuse_end 當日列數低於全日門檻 → 要走 MI_INDEX／櫃買全日補。"""
    cap = str(fuse_end or _fuse_cap(now) or "").replace("-", "")[:8]
    if len(cap) != 8:
        return False
    return quote_rows_on_date(db_path, cap) < max(1, int(min_rows or MARKET_FULL_MIN_ROWS))


def ensure_market_quotes_at_fuse_end(
    *,
    db_path: Optional[str] = None,
    now: Optional[datetime] = None,
    lookback_open_days: int = 6,
    min_rows: int = MARKET_FULL_MIN_ROWS,
    sleep_s: float = 0.35,
) -> Dict[str, Any]:
    """開市日 fuse_end 後：整庫日 K 若只有零星檔，走 MI_INDEX／櫃買全日表補洞。

    單檔 STOCK_DAY 補得了查股，補不了「12/01 有兩千檔、12/04 只剩二十檔」這種整庫洞。
    先全日補，再交 ensure_chips／單檔 heal。
    """
    path = db_path or default_db_path()
    cap = _fuse_cap(now)
    thr = max(1, int(min_rows or MARKET_FULL_MIN_ROWS))
    out: Dict[str, Any] = {
        "ok": False,
        "db_path": path,
        "fuse_end": cap,
        "before_rows": 0,
        "after_rows": 0,
        "start": "",
        "filled": [],
        "already": [],
        "skipped": "",
        "missing_zh": "",
        "min_rows": thr,
        "tz": "Asia/Taipei",
    }
    if not path or not os.path.isfile(path):
        out["missing_zh"] = f"資料庫不存在：{path}"
        return out
    if not cap:
        out["missing_zh"] = "無 fuse_end"
        return out

    before = quote_rows_on_date(path, cap)
    out["before_rows"] = before
    if before >= thr:
        out["ok"] = True
        out["after_rows"] = before
        out["skipped"] = "already_full_at_fuse_end"
        return out

    full = latest_full_quote_date(path, fuse_end=cap, min_rows=thr)
    start = ""
    try:
        from trading_calendar import iter_tw_open_days, last_open_calendar_day_on_or_before
    except Exception as exc:
        out["missing_zh"] = f"無法載入交易日：{exc}"
        return out

    if full and full < cap:
        nxt = [d for d in iter_tw_open_days(full, cap) if d > full]
        start = nxt[0] if nxt else cap
    else:
        probe = last_open_calendar_day_on_or_before(cap)
        for _ in range(max(0, int(lookback_open_days or 1) - 1)):
            y = datetime.strptime(probe, "%Y%m%d") - timedelta(days=1)
            prev = last_open_calendar_day_on_or_before(y.strftime("%Y%m%d"))
            if not prev or prev >= probe:
                break
            probe = prev
        start = probe or cap
    out["start"] = start

    try:
        from data_fetcher import DataFetcher
    except Exception as exc:
        out["missing_zh"] = f"無法載入 DataFetcher：{exc}"
        return out

    try:
        # 開機前就關掉 Release 下載：不准把查股／測試庫整顆蓋掉
        _ready = getattr(DataFetcher, "_ensure_database_ready", None)
        if callable(_ready):
            DataFetcher._ensure_database_ready = lambda self: None  # type: ignore[method-assign]
        try:
            try:
                fetcher = DataFetcher(db_path=path, github_release_url="")
            except TypeError:
                fetcher = DataFetcher(db_path=path)
        finally:
            if callable(_ready):
                DataFetcher._ensure_database_ready = _ready  # type: ignore[method-assign]
        stats = fetcher.fill_historical_market_days(
            start_date=start,
            end_date=cap,
            max_days=max(1, int(lookback_open_days or 6) + 2),
            sleep_s=float(sleep_s),
            min_rows=thr,
            skip_chips=True,
        )
        out["filled"] = list(stats.get("filled") or [])
        out["already"] = list(stats.get("already") or [])
        out["fill_stats"] = {
            k: stats.get(k)
            for k in ("from", "to", "pending", "note", "skipped")
            if k in stats
        }
    except Exception as exc:
        out["missing_zh"] = f"全日補洞失敗：{exc}"
        return out

    after = quote_rows_on_date(path, cap)
    out["after_rows"] = after
    out["ok"] = after >= thr
    # MI_INDEX 漲跌欄常空 → 寫成假平盤％；全日補完立刻用前收重算
    try:
        from biaoke_walk import repair_flat_pct_change

        since = f"{cap[:6]}01" if len(cap) == 8 else ""
        out["pct_repaired"] = int(
            repair_flat_pct_change(path, since_ymd=since) or 0
        )
    except Exception:
        out["pct_repaired"] = 0
    if not out["ok"] and not out["missing_zh"]:
        out["missing_zh"] = (
            f"全日補後仍稀疏（before={before} after={after} "
            f"min={thr} fuse_end={cap}）；官方未上或寫入被擋"
        )
    return out


def ensure_chips_at_fuse_end(
    *,
    db_path: Optional[str] = None,
    now: Optional[datetime] = None,
    lookback_open_days: int = 8,
) -> Dict[str, Any]:
    """開市日 fuse_end 後：T86／櫃買法人補到最新可收日。

    補日 K 常 INSERT 出 foreign/trust/dealer=0 的新列；若沒接 T86，
    會把 12/01 舊法人誤報成「最新」。此閘與 STOCK_DAY 同口。
    """
    path = db_path or default_db_path()
    cap = _fuse_cap(now)
    out: Dict[str, Any] = {
        "ok": False,
        "db_path": path,
        "fuse_end": cap,
        "before": "",
        "after": "",
        "filled": [],
        "updated_rows": 0,
        "skipped": "",
        "missing_zh": "",
        "tz": "Asia/Taipei",
    }
    if not path or not os.path.isfile(path):
        out["missing_zh"] = f"資料庫不存在：{path}"
        return out
    if not cap:
        out["missing_zh"] = "無 fuse_end"
        return out

    before = latest_market_t86_date(path, fuse_end=cap, now=now)
    out["before"] = before
    out["before_chip_rows"] = chips_rows_on_date(path, cap)
    out["thin_coverage"] = chips_coverage_thin(path, cap)
    thin_days = thin_chip_open_days(
        path, fuse_end=cap, lookback_open_days=lookback_open_days, now=now
    )
    out["thin_days"] = list(thin_days)

    def _pct_repair() -> int:
        try:
            from biaoke_walk import repair_flat_pct_change

            since = f"{cap[:6]}01" if len(cap) == 8 else ""
            return int(repair_flat_pct_change(path, since_ymd=since) or 0)
        except Exception:
            return 0

    try:
        from trading_calendar import iter_tw_open_days, last_open_calendar_day_on_or_before
    except Exception as exc:
        out["missing_zh"] = f"無法載入交易日：{exc}"
        return out
    try:
        from chips import (
            ensure_daily_inst_detail_table_at,
            inst_detail_covers_date,
            update_chips_for_date,
        )
    except Exception as exc:
        out["missing_zh"] = f"無法載入籌碼模組：{exc}"
        return out

    try:
        ensure_daily_inst_detail_table_at(path)
    except Exception as exc:
        logger.warning("fuse_end 確保 daily_inst_detail 表失敗 cap=%s：%s", cap, exc)

    # 從「已有齊備法人的次一開市日」補到 fuse_end；並強制重跑近窗稀疏日。
    days: List[str] = []
    if before:
        days = [d for d in iter_tw_open_days(before, cap) if d > before]
    else:
        probe = last_open_calendar_day_on_or_before(cap)
        for _ in range(max(0, int(lookback_open_days or 1) - 1)):
            y = datetime.strptime(probe, "%Y%m%d") - timedelta(days=1)
            prev = last_open_calendar_day_on_or_before(y.strftime("%Y%m%d"))
            if not prev or prev >= probe:
                break
            probe = prev
        days = list(iter_tw_open_days(probe or cap, cap))
    for d in thin_days:
        if d not in days:
            days.append(d)
    days = sorted(set(days))

    detail_covers = True
    try:
        detail_covers = bool(inst_detail_covers_date(path, cap))
    except Exception as exc:
        logger.warning("fuse_end 買賣明細覆蓋檢查失敗 cap=%s：%s", cap, exc)
        detail_covers = False
    out["detail_covers"] = bool(detail_covers)

    # 無缺口日才早退（淨張已到 fuse_end 且買賣明細也齊）
    if before == cap and not thin_days and detail_covers:
        out["ok"] = True
        out["after"] = before
        out["skipped"] = "already_at_fuse_end"
        out["pct_repaired"] = _pct_repair()
        return out

    if before == cap and not thin_days and not detail_covers and cap not in days:
        days.append(cap)
        days = sorted(set(days))

    filled: List[Dict[str, Any]] = []
    total = 0
    for d in days:
        try:
            n = int(update_chips_for_date(path, d) or 0)
        except Exception as exc:
            logger.warning("fuse_end 法人補抓失敗 date=%s：%s", d, exc)
            filled.append({"date": d, "updated_rows": 0, "error": str(exc)})
            continue
        total += n
        filled.append({"date": d, "updated_rows": n})

    after = latest_market_t86_date(path, fuse_end=cap, now=now)
    still_thin = thin_chip_open_days(
        path, fuse_end=cap, lookback_open_days=lookback_open_days, now=now
    )
    out.update(
        {
            "ok": bool(after) and after == cap and not still_thin,
            "after": after,
            "filled": filled,
            "updated_rows": total,
            "thin_days_after": list(still_thin),
        }
    )
    # 順手修當月「收有動、％=0」錯列（Render 碟與本機同閘）
    out["pct_repaired"] = _pct_repair()
    if not out["ok"] and not out["missing_zh"]:
        out["missing_zh"] = (
            f"T86 補後仍落後（before={before or '無'} after={after or '無'} "
            f"fuse_end={cap} thin={still_thin or '無'}）；官方未上或寫入 0 列"
        )
    return out


def ensure_stocks_at_fuse_end(
    stock_ids: List[str],
    *,
    db_path: Optional[str] = None,
    now: Optional[datetime] = None,
    heal_market: bool = False,
) -> Dict[str, Any]:
    """查股／持股／Cursor：落後 fuse_end 的代號先 STOCK_DAY 補洞，再補 T86。

    回傳 fuse_end 與各股 heal 結果；整庫卡在舊 as_of 時也會補，
    不准只因「有舊日列」就跳過。法人欄同閘，不准停在更早交易日。

    heal_market=True（或 stock_ids 空＝整庫意圖）才走 MI_INDEX 全日補；
    查股 hydrate 禁止預設全日補，否則會改寫 as_of／名稱目錄、拖垮查名測試。
    """
    path = db_path or default_db_path()
    cap = _fuse_cap(now)
    out: Dict[str, Any] = {
        "fuse_end": cap,
        "db_path": path,
        "healed": {},
        "chips": {},
        "market": {},
    }
    ids = [str(x or "").strip() for x in (stock_ids or []) if str(x or "").strip()]
    # 空名單＝整庫意圖；顯式 heal_market 亦同
    do_market = bool(heal_market) or not ids
    if do_market:
        try:
            out["market"] = ensure_market_quotes_at_fuse_end(db_path=path, now=now)
        except Exception as exc:
            out["market"] = {"ok": False, "missing_zh": str(exc)}
    else:
        out["market"] = {"ok": True, "skipped": "per_stock_only"}
    seen = set()
    for sid in ids:
        if sid in seen:
            continue
        seen.add(sid)
        if need_heal_for_fuse(path, sid, fuse_end=cap, now=now):
            out["healed"][sid] = heal_stock_official(sid, db_path=path, now=now)
        else:
            out["healed"][sid] = {
                "ok": True,
                "stock_id": sid,
                "as_of": cap,
                "skipped": "already_at_fuse_end",
            }
    # 日 K 補完才寫法人：新 INSERT 列的 0,0,0 才會被 T86 蓋上
    out["chips"] = ensure_chips_at_fuse_end(db_path=path, now=now)
    try:
        from biaoke_walk import repair_flat_pct_change

        out["pct_repaired"] = int(
            repair_flat_pct_change(path, stock_ids=list(seen)) or 0
        )
    except Exception:
        out["pct_repaired"] = 0
    return out
