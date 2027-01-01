# -*- coding: utf-8 -*-
"""官方快照：本益／淨值／殖利率、融資融券餘額、暫停當沖、ETF 前一日淨值與配息、加權全日量、產業代碼。

只存官方欄位。空字串＝沒有真數，不上卡。禁止推估成本價。
ETF 折溢價只用已結算單位淨值對畫面收盤；盤中預估淨值不上。
配息只存證交所 etfDiv 已列的除息日與每單位金額；金額 null＝未公告，不上數字。
盤後一次平行抓。查股／API 讀路徑只讀庫（sqlite mode=ro），缺列不上、不在讀路徑補抓。
排程或顯式 allow_refresh=True 才走 refresh_one_etf_nav／fill_missing_etf_nav 寫入。
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlencode
from urllib.request import Request, urlopen

try:
    from config import get_db_path
except Exception:
    def get_db_path():
        return os.getenv("WAYNE_DB_PATH") or os.getenv("DB_PATH") or "data/wayne_market.db"

log = logging.getLogger("wayne.official")


def _connect_ro(path: str) -> sqlite3.Connection:
    """讀路徑專用：缺檔拋錯、不建表、不寫庫。"""
    raw = os.fspath(path)
    if str(raw).startswith("file:"):
        uri = str(raw)
        if "mode=" not in uri:
            uri += ("&" if "?" in uri else "?") + "mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    else:
        if not os.path.isfile(raw):
            raise FileNotFoundError(raw)
        conn = sqlite3.connect(Path(raw).resolve().as_uri() + "?mode=ro", uri=True, timeout=30.0)
    conn.execute("PRAGMA query_only = ON")
    try:
        conn.execute("PRAGMA busy_timeout=5000")
    except sqlite3.Error:
        pass
    return conn


def _connect_rw(path: str, timeout: float = 30.0) -> sqlite3.Connection:
    conn = sqlite3.connect(os.fspath(path), timeout=float(timeout))
    try:
        conn.execute("PRAGMA busy_timeout=5000;")
    except sqlite3.Error:
        pass
    return conn

TWSE_BWIBBU = "https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL"
TWSE_MARGN = "https://openapi.twse.com.tw/v1/exchangeReport/MI_MARGN"
# 上市信用交易統計（融資金額仟元）：大盤融資餘額增減用這張，不是個股 MI_MARGN 明細。
TWSE_MI_MARGN_RWD = "https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN"
TWSE_TWTB4U = "https://openapi.twse.com.tw/v1/exchangeReport/TWTB4U"
TWSE_FMTQIK = "https://openapi.twse.com.tw/v1/exchangeReport/FMTQIK"
# OpenAPI FMTQIK 常只留近兩日且換日會晚；rwd 月表與 MI_INDEX 同一官方源，盤後用來補 fuse_end。
TWSE_FMTQIK_RWD = "https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK"
TWSE_MI5MINS = "https://openapi.twse.com.tw/v1/indicesReport/MI_5MINS_HIST"
TWSE_COMPANY = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
TPEX_PE = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis"
TPEX_MARGN = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_margin_balance"
TPEX_COMPANY = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"
# 證交所 MIS：h＝前一營業日單位淨值（已結算）。f／g 是盤中預估，不上卡。
MIS_ALL_ETF = "https://mis.twse.com.tw/stock/data/all_etf.txt"
# MIS 在部分機房會被斷線；改走證交所 e添富／櫃買 ETF 訊息中心已結算淨值。
TWSE_ETF_NAV_CHART = "https://www.twse.com.tw/zh/ETFortune/ajaxEtfInfoChart"
TPEX_ETF_PRODUCT = "https://info.tpex.org.tw/api/etfProduct"
# 證交所 ETF 收益分配：除息日＋每單位金額。null＝尚未公告，禁止拿來預估。
TWSE_ETF_DIV = "https://www.twse.com.tw/rwd/zh/ETF/etfDiv?response=json"

# 證交所／櫃買「產業別」代碼 → 官方產業名（含電子業細分 24–31）。
# 來源：公開資訊觀測站／上市櫃公司基本資料產業別。
INDUSTRY_CODE_NAME = {
    "01": "水泥工業",
    "02": "食品工業",
    "03": "塑膠工業",
    "04": "紡織纖維",
    "05": "電機機械",
    "06": "電器電纜",
    "08": "玻璃陶瓷",
    "09": "造紙工業",
    "10": "鋼鐵工業",
    "11": "橡膠工業",
    "12": "汽車工業",
    "14": "建材營造業",
    "15": "航運業",
    "16": "觀光餐旅",
    "17": "金融保險業",
    "18": "貿易百貨業",
    "20": "其他業",
    "21": "化學工業",
    "22": "生技醫療業",
    "23": "油電燃氣業",
    "24": "半導體業",
    "25": "電腦及週邊設備業",
    "26": "光電業",
    "27": "通信網路業",
    "28": "電子零組件業",
    "29": "電子通路業",
    "30": "資訊服務業",
    "31": "其他電子業",
    "32": "文化創意業",
    "33": "農業科技業",
    "34": "電子商務",
    "35": "綠能環保",
    "36": "數位雲端",
    "37": "運動休閒",
    "38": "居家生活",
}

_UA = {"User-Agent": "WayneBot/1.0 (+https://github.com/wayne05281019/WayneBot)"}
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)


def roc_to_ymd(raw: str) -> str:
    s = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if len(s) == 7:
        y, m, d = int(s[:3]) + 1911, int(s[3:5]), int(s[5:7])
        return f"{y:04d}{m:02d}{d:02d}"
    if len(s) == 8:
        return s
    return ""


def _num(val: Any) -> Optional[float]:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        n = float(val)
        if n != n:
            return None
        return n
    s = str(val or "").replace(",", "").replace("%", "").strip()
    if s in ("", "-", "--", "n/a", "N/A", "null", "None", "nan"):
        return None
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _int(val: Any) -> Optional[int]:
    n = _num(val)
    if n is None:
        return None
    return int(round(n))


def industry_name(code: Any) -> str:
    raw = str(code or "").strip()
    if not raw:
        return ""
    if raw in INDUSTRY_CODE_NAME:
        return INDUSTRY_CODE_NAME[raw]
    if raw.isdigit():
        return INDUSTRY_CODE_NAME.get(raw.zfill(2), "")
    # 已經是中文名就原樣用
    if any("\u4e00" <= ch <= "\u9fff" for ch in raw):
        return raw
    return ""


def fetch_json(url: str, timeout: int = 45) -> List[dict]:
    req = Request(url, headers=_UA)
    with urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for key in ("data", "tables", "result"):
            rows = payload.get(key)
            if isinstance(rows, list):
                return [x for x in rows if isinstance(x, dict)]
    return []


def previous_open_calendar_day(ymd: str) -> str:
    """嚴格早於 ymd 的最近一個台股開市日。"""
    from datetime import timedelta

    from trading_calendar import last_open_calendar_day_on_or_before, normalize_ymd

    s = normalize_ymd(ymd)
    d = datetime.strptime(s, "%Y%m%d") - timedelta(days=1)
    return last_open_calendar_day_on_or_before(d.strftime("%Y%m%d"))


def fetch_mis_etf_payload(timeout: int = 45) -> dict:
    headers = {"User-Agent": _BROWSER_UA, "Referer": "https://mis.twse.com.tw/stock/index.jsp"}
    req = Request(MIS_ALL_ETF, headers=headers)
    with urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    return payload if isinstance(payload, dict) else {}


def parse_mis_etf_nav(payload: dict) -> List[dict]:
    """只取前一營業日單位淨值。預估淨值／預估折溢價不上。"""
    out: List[dict] = []
    if not isinstance(payload, dict):
        return out
    seen = set()
    for block in payload.get("a1") or []:
        if not isinstance(block, dict):
            continue
        for row in block.get("msgArray") or []:
            if not isinstance(row, dict):
                continue
            sid = str(row.get("a") or "").strip()
            nav = _num(row.get("h"))
            feed = str(row.get("i") or "").replace("-", "")[:8]
            if not sid or nav is None or nav <= 0 or len(feed) != 8:
                continue
            try:
                nav_date = previous_open_calendar_day(feed)
            except Exception:
                continue
            if len(nav_date) != 8:
                continue
            key = (sid, nav_date)
            if key in seen:
                continue
            seen.add(key)
            out.append(
                {
                    "stock_id": sid,
                    "date": nav_date,
                    "nav": nav,
                    "source": "twse_mis_prev_nav",
                }
            )
    return out


def etf_nav_refresh_allowed() -> bool:
    raw = (os.getenv("WAYNE_SKIP_ETF_NAV_REFRESH") or "").strip().lower()
    return raw not in ("1", "true", "yes", "on")


def _today_ymd() -> str:
    try:
        from config import taipei_today_str

        s = str(taipei_today_str() or "").replace("-", "")[:8]
        if len(s) == 8:
            return s
    except Exception:
        pass
    return datetime.now().strftime("%Y%m%d")


def slash_date_to_ymd(raw: str, today: str | None = None) -> str:
    """e添富 YYYY/MM/DD、櫃買 MM/DD → YYYYMMDD。櫃買跨年用今天判斷。"""
    s = str(raw or "").strip().replace("-", "/")
    cap = str(today or _today_ymd()).replace("-", "")[:8]
    if not cap:
        cap = datetime.now().strftime("%Y%m%d")
    parts = [p for p in s.split("/") if p]
    try:
        if len(parts) == 3:
            y, m, d = int(parts[0]), int(parts[1]), int(parts[2])
            if y < 1911:
                y += 1911
            return f"{y:04d}{m:02d}{d:02d}"
        if len(parts) == 2:
            m, d = int(parts[0]), int(parts[1])
            y = int(cap[:4])
            cand = f"{y:04d}{m:02d}{d:02d}"
            if cand > cap:
                cand = f"{y - 1:04d}{m:02d}{d:02d}"
            return cand
    except (TypeError, ValueError):
        return ""
    return ""


def parse_etfortune_nav(payload: dict, stock_id: str) -> List[dict]:
    """證交所 e添富 fundPric：已結算淨值序列，取最後一筆。不用折溢價數列。"""
    sid = str(stock_id or "").strip()
    if not sid or not isinstance(payload, dict):
        return []
    last = None
    for pt in payload.get("netPrice") or []:
        if not isinstance(pt, dict):
            continue
        nav = _num(pt.get("count"))
        date = slash_date_to_ymd(pt.get("date"))
        if nav is None or nav <= 0 or len(date) != 8:
            continue
        last = {
            "stock_id": sid,
            "date": date,
            "nav": nav,
            "source": "twse_etfortune_nav",
        }
    return [last] if last else []


def parse_tpex_etf_product_nav(payload: dict) -> List[dict]:
    """櫃買 ETF 訊息中心已結算淨值，取最後一筆。"""
    if not isinstance(payload, dict):
        return []
    sid = str(payload.get("stockNo") or "").strip()
    if not sid:
        return []
    last = None
    for pt in payload.get("netPrice") or []:
        if not isinstance(pt, dict):
            continue
        nav = _num(pt.get("count"))
        date = slash_date_to_ymd(pt.get("date"))
        if nav is None or nav <= 0 or len(date) != 8:
            continue
        last = {
            "stock_id": sid,
            "date": date,
            "nav": nav,
            "source": "tpex_etf_product_nav",
        }
    return [last] if last else []


def fetch_etfortune_nav_payload(stock_id: str, timeout: int = 20) -> dict:
    sid = str(stock_id or "").strip()
    if not sid:
        return {}
    end = datetime.strptime(_today_ymd(), "%Y%m%d")
    start = end - timedelta(days=14)
    body = urlencode(
        {
            "id": sid,
            "startDate": start.strftime("%Y/%m/%d"),
            "endDate": end.strftime("%Y/%m/%d"),
            "type": "fundPric",
        }
    ).encode("utf-8")
    headers = {
        "User-Agent": _BROWSER_UA,
        "Referer": f"https://www.twse.com.tw/zh/ETFortune/etfInfo?id={sid}",
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json,text/javascript,*/*;q=0.8",
    }
    req = Request(TWSE_ETF_NAV_CHART, data=body, headers=headers)
    with urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    return payload if isinstance(payload, dict) else {}


def fetch_tpex_etf_product_payload(stock_id: str, timeout: int = 20) -> dict:
    sid = str(stock_id or "").strip()
    if not sid:
        return {}
    url = f"{TPEX_ETF_PRODUCT}?lang=zh-tw&query={sid}"
    headers = {
        "User-Agent": _BROWSER_UA,
        "Referer": f"https://info.tpex.org.tw/ETF/zh/detail.html?query={sid}",
        "Accept": "application/json,text/javascript,*/*;q=0.8",
    }
    req = Request(url, headers=headers)
    with urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    return payload if isinstance(payload, dict) else {}


def _nav_is_fresh(date: str, today: str | None = None) -> bool:
    cap = str(today or _today_ymd()).replace("-", "")[:8]
    day = str(date or "").replace("-", "")[:8]
    if len(day) != 8 or len(cap) != 8:
        return False
    try:
        target = previous_open_calendar_day(cap)
    except Exception:
        target = cap
    return day >= target


def _collect_one_etf_nav(
    stock_id: str,
    *,
    fetch_twse=None,
    fetch_tpex=None,
) -> List[dict]:
    sid = str(stock_id or "").strip()
    if not sid:
        return []
    twse_fn = fetch_twse or fetch_etfortune_nav_payload
    tpex_fn = fetch_tpex or fetch_tpex_etf_product_payload
    try:
        rows = parse_etfortune_nav(twse_fn(sid) or {}, sid)
    except Exception as exc:
        log.warning("e添富淨值 %s 失敗：%s", sid, exc)
        rows = []
    if rows:
        return rows
    try:
        return parse_tpex_etf_product_nav(tpex_fn(sid) or {})
    except Exception as exc:
        log.warning("櫃買淨值 %s 失敗：%s", sid, exc)
        return []


def refresh_one_etf_nav(
    stock_id: str,
    db_path: str | None = None,
    *,
    force: bool = False,
    fetch_twse=None,
    fetch_tpex=None,
) -> int:
    """庫沒有這檔已結算昨淨值才抓。盤中預估不上。"""
    sid = str(stock_id or "").strip()
    if not sid:
        return 0
    if fetch_twse is None and fetch_tpex is None and not etf_nav_refresh_allowed():
        return 0
    path = ensure_schema(db_path)
    have = latest_etf_nav(sid, path)
    if have and not force and _nav_is_fresh(str(have.get("date") or "")):
        return 0
    rows = _collect_one_etf_nav(sid, fetch_twse=fetch_twse, fetch_tpex=fetch_tpex)
    if not rows:
        return 0
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = _connect_rw(path)
    try:
        n = _upsert_etf_nav(conn, rows, now)
        conn.commit()
    finally:
        conn.close()
    return n


def _universe_etf_ids(db_path: str) -> List[str]:
    conn = _connect_rw(db_path)
    try:
        rows = conn.execute(
            "SELECT stock_id FROM stock_universe WHERE UPPER(COALESCE(asset_type,'')) LIKE 'ETF%'"
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()
    out, seen = [], set()
    for row in rows:
        sid = str(row[0] or "").strip()
        if sid and sid not in seen:
            seen.add(sid)
            out.append(sid)
    return out


def fill_missing_etf_nav(
    db_path: str | None = None,
    stock_ids: Optional[Sequence[str]] = None,
    *,
    fetch_twse=None,
    fetch_tpex=None,
    max_workers: int = 8,
) -> int:
    """MIS 沒寫進庫時，平行補 e添富／櫃買已結算淨值。"""
    if fetch_twse is None and fetch_tpex is None and not etf_nav_refresh_allowed():
        return 0
    path = ensure_schema(db_path)
    ids = [str(x).strip() for x in (stock_ids or _universe_etf_ids(path)) if str(x).strip()]
    if not ids:
        return 0
    need = []
    for sid in ids:
        have = latest_etf_nav(sid, path)
        if have and _nav_is_fresh(str(have.get("date") or "")):
            continue
        need.append(sid)
    if not need:
        return 0
    collected: List[dict] = []
    workers = max(1, min(int(max_workers or 1), 8, len(need)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {
            pool.submit(_collect_one_etf_nav, sid, fetch_twse=fetch_twse, fetch_tpex=fetch_tpex): sid
            for sid in need
        }
        for fut in as_completed(futs):
            try:
                collected.extend(fut.result() or [])
            except Exception as exc:
                log.warning("補 ETF 淨值 %s 失敗：%s", futs[fut], exc)
    if not collected:
        return 0
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = _connect_rw(path)
    try:
        n = _upsert_etf_nav(conn, collected, now)
        conn.commit()
    finally:
        conn.close()
    return n


def fetch_etf_div_payload(timeout: int = 45) -> dict:
    headers = dict(_UA)
    headers["Referer"] = "https://www.twse.com.tw/"
    req = Request(TWSE_ETF_DIV, headers=headers)
    with urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    return payload if isinstance(payload, dict) else {}


def parse_etf_div(payload: dict) -> List[dict]:
    """證交所 etfDiv。金額 null／空＝未公告，整列仍留除息日；不上預估數字。"""
    if not isinstance(payload, dict):
        return []
    fields = [str(x) for x in (payload.get("fields") or [])]
    rows = payload.get("data") or []
    if not fields or not isinstance(rows, list):
        return []
    out: List[dict] = []
    seen = set()
    for row in rows:
        if not isinstance(row, (list, tuple)):
            continue
        m = {fields[i]: row[i] if i < len(row) else "" for i in range(len(fields))}
        sid = str(m.get("證券代號") or "").strip()
        ex = roc_to_ymd(str(m.get("除息交易日") or ""))
        if not sid or len(ex) != 8:
            continue
        key = (sid, ex)
        if key in seen:
            continue
        seen.add(key)
        amount = _num(m.get("收益分配金額 (每1受益權益單位)"))
        if amount is not None and amount < 0:
            amount = None
        out.append(
            {
                "stock_id": sid,
                "ex_date": ex,
                "amount": amount,
                "record_date": roc_to_ymd(str(m.get("收益分配基準日") or "")),
                "pay_date": roc_to_ymd(str(m.get("收益分配發放日") or "")),
                "source": "twse_etfDiv",
            }
        )
    return out


def ensure_schema(db_path: str | None = None) -> str:
    path = db_path or get_db_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = _connect_rw(path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS daily_valuation (
                stock_id TEXT NOT NULL,
                date TEXT NOT NULL,
                pe REAL,
                pb REAL,
                dividend_yield REAL,
                source TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (stock_id, date)
            );
            CREATE TABLE IF NOT EXISTS daily_margin (
                stock_id TEXT NOT NULL,
                date TEXT NOT NULL,
                margin_bal INTEGER,
                margin_limit INTEGER,
                margin_util REAL,
                short_bal INTEGER,
                short_limit INTEGER,
                short_util REAL,
                source TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (stock_id, date)
            );
            CREATE TABLE IF NOT EXISTS market_margin_daily (
                date TEXT NOT NULL PRIMARY KEY,
                margin_bal_prev_k INTEGER,
                margin_bal_k INTEGER,
                margin_delta_k INTEGER,
                source TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS daytrade_status (
                stock_id TEXT NOT NULL,
                date TEXT NOT NULL,
                suspended INTEGER NOT NULL DEFAULT 0,
                source TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (stock_id, date)
            );
            CREATE TABLE IF NOT EXISTS etf_nav_snapshot (
                stock_id TEXT NOT NULL,
                date TEXT NOT NULL,
                nav REAL NOT NULL,
                source TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (stock_id, date)
            );
            CREATE TABLE IF NOT EXISTS etf_div_event (
                stock_id TEXT NOT NULL,
                ex_date TEXT NOT NULL,
                amount REAL,
                pay_date TEXT NOT NULL DEFAULT '',
                record_date TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (stock_id, ex_date)
            );
            CREATE INDEX IF NOT EXISTS idx_valuation_date ON daily_valuation(date);
            CREATE INDEX IF NOT EXISTS idx_margin_date ON daily_margin(date);
            CREATE INDEX IF NOT EXISTS idx_market_margin_date ON market_margin_daily(date);
            CREATE INDEX IF NOT EXISTS idx_daytrade_date ON daytrade_status(date, suspended);
            CREATE INDEX IF NOT EXISTS idx_etf_nav_date ON etf_nav_snapshot(date);
            CREATE INDEX IF NOT EXISTS idx_etf_div_date ON etf_div_event(ex_date);
            """
        )
        conn.commit()
    finally:
        conn.close()
    return path


def parse_bwibbu(rows: Sequence[dict]) -> List[dict]:
    out = []
    for row in rows:
        sid = str(row.get("Code") or row.get("證券代號") or "").strip()
        if not sid:
            continue
        date = roc_to_ymd(row.get("Date") or row.get("出表日期") or "")
        pe, pb, yld = _num(row.get("PEratio")), _num(row.get("PBratio")), _num(row.get("DividendYield"))
        if pe is None and pb is None and yld is None:
            continue
        out.append({"stock_id": sid, "date": date, "pe": pe, "pb": pb, "dividend_yield": yld, "source": "twse_bwibbu"})
    return out


def parse_tpex_pe(rows: Sequence[dict]) -> List[dict]:
    out = []
    for row in rows:
        sid = str(row.get("SecuritiesCompanyCode") or row.get("Code") or "").strip()
        if not sid:
            continue
        date = roc_to_ymd(row.get("Date") or "")
        pe = _num(row.get("PriceEarningRatio"))
        pb = _num(row.get("PriceBookRatio"))
        yld = _num(row.get("YieldRatio"))
        if pe is None and pb is None and yld is None:
            continue
        out.append({"stock_id": sid, "date": date, "pe": pe, "pb": pb, "dividend_yield": yld, "source": "tpex_pe"})
    return out


def parse_twse_margin(rows: Sequence[dict], fallback_date: str = "") -> List[dict]:
    out = []
    fb = str(fallback_date or "").replace("-", "")[:8]
    for row in rows:
        sid = str(row.get("股票代號") or row.get("Code") or "").strip()
        if not sid:
            continue
        payload_date = roc_to_ymd(row.get("Date") or row.get("資料日期") or "")
        used_fallback = not bool(payload_date)
        date = payload_date or fb
        m_bal = _int(row.get("融資今日餘額"))
        m_lim = _int(row.get("融資限額"))
        s_bal = _int(row.get("融券今日餘額"))
        s_lim = _int(row.get("融券限額"))
        if m_bal is None and s_bal is None:
            continue
        m_util = round(m_bal / m_lim * 100.0, 2) if m_bal is not None and m_lim else None
        s_util = round(s_bal / s_lim * 100.0, 2) if s_bal is not None and s_lim else None
        out.append({
            "stock_id": sid,
            "date": date,
            "margin_bal": m_bal,
            "margin_limit": m_lim,
            "margin_util": m_util,
            "short_bal": s_bal,
            "short_limit": s_lim,
            "short_util": s_util,
            "source": "twse_margn",
            "used_fallback": used_fallback,
        })
    return out


def parse_twse_margin_rwd_tables(blobs: Sequence[Any], fallback_date: str = "") -> List[dict]:
    """rwd MI_MARGN 的 tables 列轉成 parse_twse_margin 能吃的 dict。"""
    fb = str(fallback_date or "").replace("-", "")[:8]
    shaped: List[dict] = []
    for table in blobs or []:
        if not isinstance(table, dict):
            continue
        if table.get("股票代號") or table.get("Code"):
            shaped.append(table)
            continue
        fields = [str(x) for x in (table.get("fields") or [])]
        data = table.get("data") or []
        joined = "".join(fields)
        if "融資今日餘額" not in joined:
            continue
        if not any("代號" in f for f in fields):
            continue
        for row in data:
            if not isinstance(row, (list, tuple)):
                continue
            item = {fields[i]: row[i] if i < len(row) else "" for i in range(len(fields))}
            if fb and not (item.get("Date") or item.get("資料日期")):
                item["Date"] = fb
            shaped.append(item)
    return parse_twse_margin(shaped, fallback_date=fb)


def fetch_twse_stock_margin_rwd(ymd: str, timeout: int = 45) -> List[dict]:
    """OpenAPI 仍停在前日時，用 rwd 指定日補個股融資。失敗回空，不打假數。"""
    d = str(ymd or "").replace("-", "")[:8]
    if len(d) != 8 or not d.isdigit():
        return []
    q = urlencode({"date": d, "response": "json", "selectType": "ALL"})
    url = f"{TWSE_MI_MARGN_RWD}?{q}"
    try:
        blobs = fetch_json(url, timeout=timeout)
    except Exception as exc:
        log.warning("rwd MI_MARGN 個股 %s 失敗：%s", d, exc)
        return []
    return parse_twse_margin_rwd_tables(blobs, fallback_date=d)


def parse_tpex_margin(rows: Sequence[dict]) -> List[dict]:
    out = []
    for row in rows:
        sid = str(row.get("SecuritiesCompanyCode") or "").strip()
        if not sid:
            continue
        date = roc_to_ymd(row.get("Date") or "")
        m_bal = _int(row.get("MarginPurchaseBalance"))
        m_lim = _int(row.get("MarginPurchaseQuota"))
        s_bal = _int(row.get("ShortSaleBalance"))
        s_lim = _int(row.get("ShortSaleQuota"))
        m_util = _num(row.get("MarginPurchaseUtilizationRate"))
        s_util = _num(row.get("ShortSaleUtilizationRate"))
        if m_bal is None and s_bal is None:
            continue
        if m_util is None and m_bal is not None and m_lim:
            m_util = round(m_bal / m_lim * 100.0, 2)
        if s_util is None and s_bal is not None and s_lim:
            s_util = round(s_bal / s_lim * 100.0, 2)
        out.append({
            "stock_id": sid,
            "date": date,
            "margin_bal": m_bal,
            "margin_limit": m_lim,
            "margin_util": m_util,
            "short_bal": s_bal,
            "short_limit": s_lim,
            "short_util": s_util,
            "source": "tpex_margin",
        })
    return out


def _market_margin_date_from_payload(payload: dict) -> str:
    """信用交易統計日期：先 payload.date，再標題民國年月日。"""
    date = str((payload or {}).get("date") or "").replace("-", "")[:8]
    if len(date) == 8 and date.isdigit():
        return date
    for table in (payload or {}).get("tables") or []:
        if not isinstance(table, dict):
            continue
        title = str(table.get("title") or "")
        if "信用交易統計" not in title:
            continue
        ymd = roc_to_ymd(title)
        if len(ymd) == 8:
            return ymd
    return ""


def parse_twse_market_margin_payload(payload: dict) -> Optional[Dict[str, Any]]:
    """證交所 MI_MARGN 信用交易統計：融資金額(仟元) 前日／今日餘額。

    單位＝仟元。增減＝今日餘額−前日餘額。沒有真數列回 None。
    """
    if not isinstance(payload, dict):
        return None
    if str(payload.get("stat") or "") != "OK":
        return None
    date = _market_margin_date_from_payload(payload)
    if len(date) != 8:
        return None
    for table in payload.get("tables") or []:
        if not isinstance(table, dict):
            continue
        title = str(table.get("title") or "")
        fields = [str(x) for x in (table.get("fields") or [])]
        if "信用交易統計" not in title and "項目" not in fields:
            continue
        for row in table.get("data") or []:
            if not isinstance(row, (list, tuple)) or not row:
                continue
            label = str(row[0] or "")
            if "融資金額" not in label:
                continue
            if len(row) < 6:
                return None
            prev_k = _int(row[4])
            bal_k = _int(row[5])
            if prev_k is None or bal_k is None:
                return None
            return {
                "date": date,
                "margin_bal_prev_k": prev_k,
                "margin_bal_k": bal_k,
                "margin_delta_k": bal_k - prev_k,
                "source": "twse_mi_margn_credit",
            }
    return None


def fetch_twse_market_margin(ymd: str = "", timeout: int = 45) -> Optional[Dict[str, Any]]:
    """抓上市大盤融資金額統計。ymd 空＝官網最新一日；有日則指定 YYYYMMDD。"""
    d = str(ymd or "").replace("-", "")[:8]
    if d and (len(d) != 8 or not d.isdigit()):
        return None
    q = "response=json&selectType=ALL"
    if d:
        q = f"date={d}&{q}"
    url = f"{TWSE_MI_MARGN_RWD}?{q}"
    req = Request(
        url,
        headers={
            "User-Agent": _BROWSER_UA,
            "Referer": "https://www.twse.com.tw/zh/trading/margin/mi-margn.html",
        },
    )
    with urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    return parse_twse_market_margin_payload(payload if isinstance(payload, dict) else {})


def _upsert_market_margin(conn: sqlite3.Connection, row: Optional[dict], now: str) -> int:
    if not row:
        return 0
    date = str(row.get("date") or "").replace("-", "")[:8]
    if len(date) != 8:
        return 0
    prev_k = row.get("margin_bal_prev_k")
    bal_k = row.get("margin_bal_k")
    delta_k = row.get("margin_delta_k")
    if prev_k is None or bal_k is None or delta_k is None:
        return 0
    conn.execute(
        """
        INSERT INTO market_margin_daily(
            date, margin_bal_prev_k, margin_bal_k, margin_delta_k, source, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(date) DO UPDATE SET
            margin_bal_prev_k=excluded.margin_bal_prev_k,
            margin_bal_k=excluded.margin_bal_k,
            margin_delta_k=excluded.margin_delta_k,
            source=excluded.source,
            updated_at=excluded.updated_at
        """,
        (
            date,
            int(prev_k),
            int(bal_k),
            int(delta_k),
            str(row.get("source") or "twse_mi_margn_credit"),
            now,
        ),
    )
    return 1


def sync_market_margin_daily(db_path: str | None = None, ymd: str = "") -> Dict[str, Any]:
    """盤後寫入大盤融資金額增減。失敗不擋其他官方快照。"""
    path = ensure_schema(db_path)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    wrote = 0
    errors: Dict[str, str] = {}
    targets: List[str] = []
    cap = str(ymd or "").replace("-", "")[:8]
    if len(cap) == 8:
        targets.append(cap)
    else:
        try:
            from trading_calendar import fuse_end_trading_date

            fuse_cap = str(fuse_end_trading_date() or "").replace("-", "")[:8]
            if len(fuse_cap) == 8:
                targets.append(fuse_cap)
        except Exception:
            pass
        targets.append("")  # 官網最新
    seen_dates: set[str] = set()
    for target in targets:
        try:
            row = fetch_twse_market_margin(target)
        except Exception as exc:
            key = target or "latest"
            errors[key] = str(exc)
            log.warning("大盤融資統計 %s 失敗：%s", key, exc)
            continue
        if not row:
            continue
        date = str(row.get("date") or "")
        if date in seen_dates:
            continue
        seen_dates.add(date)
        conn = _connect_rw(path)
        try:
            wrote += _upsert_market_margin(conn, row, now)
            conn.commit()
        finally:
            conn.close()
    return {"ok": wrote > 0, "wrote": wrote, "dates": sorted(seen_dates), "errors": errors}


def latest_market_margin(
    db_path: str | None = None, as_of: str = ""
) -> Optional[Dict[str, Any]]:
    """讀庫內大盤融資金額列。as_of 有值＝該日或往前最近有官方列；空＝最新。"""
    path = db_path or get_db_path()
    if not path or not os.path.isfile(path):
        return None
    ensure_schema(path)
    cap = str(as_of or "").replace("-", "")[:8]
    conn = _connect_rw(path)
    try:
        if len(cap) == 8 and cap.isdigit():
            row = conn.execute(
                """
                SELECT date, margin_bal_prev_k, margin_bal_k, margin_delta_k, source
                FROM market_margin_daily
                WHERE date <= ?
                ORDER BY date DESC LIMIT 1
                """,
                (cap,),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT date, margin_bal_prev_k, margin_bal_k, margin_delta_k, source
                FROM market_margin_daily
                ORDER BY date DESC LIMIT 1
                """
            ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    if not row or row[3] is None:
        return None
    return {
        "date": str(row[0]),
        "margin_bal_prev_k": int(row[1]) if row[1] is not None else None,
        "margin_bal_k": int(row[2]) if row[2] is not None else None,
        "margin_delta_k": int(row[3]),
        "source": str(row[4] or ""),
    }


def format_prev_day_margin_line(db_path: str | None = None, as_of: str = "") -> str:
    """話筒一行：前一日融資 增／減 X.X 億。沒官方列＝空字串（不佔位）。"""
    row = latest_market_margin(db_path, as_of=as_of)
    if not row:
        return ""
    delta_k = row.get("margin_delta_k")
    if delta_k is None:
        return ""
    # 官方單位仟元 → 億元
    yi = abs(int(delta_k)) / 100_000.0
    amt = f"{yi:.1f}"
    if int(delta_k) < 0:
        return f"前一日融資 減 {amt} 億"
    if int(delta_k) > 0:
        return f"前一日融資 增 {amt} 億"
    return "前一日融資 持平"


def parse_twtb4u(rows: Sequence[dict]) -> List[dict]:
    out = []
    for row in rows:
        sid = str(row.get("Code") or row.get("證券代號") or "").strip()
        if not sid:
            continue
        date = roc_to_ymd(row.get("Date") or "")
        flag = str(row.get("Suspension") or row.get("註記") or "").strip().upper()
        out.append({
            "stock_id": sid,
            "date": date,
            "suspended": 1 if flag in ("Y", "YES", "*") else 0,
            "source": "twse_twtb4u",
        })
    return out


def parse_fmtqik(rows: Sequence[dict]) -> List[dict]:
    """FMTQIK TradeVolume＝成交股數 → 張（÷1000），與 daily_quotes.volume 同一單位。"""
    out = []
    for row in rows:
        date = roc_to_ymd(row.get("Date") or "")
        shares = _num(row.get("TradeVolume"))
        value = _num(row.get("TradeValue"))
        close = _num(row.get("TAIEX"))
        change = _num(row.get("Change"))
        if not date or shares is None:
            continue
        lots = int(round(shares / 1000.0))
        pct = None
        if close and change is not None:
            prev = close - change
            if prev:
                pct = round(change / prev * 100.0, 2)
        out.append({
            "date": date,
            "volume": lots,
            "trade_value": value,
            "close": close,
            "pct_change": pct,
            "source": "twse_fmtqik",
        })
    return out


def parse_fmtqik_rwd(payload: Any) -> List[dict]:
    """證交所 rwd FMTQIK 月表：日期／成交股數／成交金額／筆數／加權指數／漲跌點數。"""
    if not isinstance(payload, dict):
        return []
    stat = str(payload.get("stat") or "")
    if stat and stat.upper() != "OK":
        return []
    fields = [str(x) for x in (payload.get("fields") or [])]
    rows = payload.get("data") or []
    if not fields or not isinstance(rows, list):
        return []
    idx = {name: i for i, name in enumerate(fields)}
    need = ("日期", "成交股數", "發行量加權股價指數")
    if any(k not in idx for k in need):
        return []
    out: List[dict] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) <= max(idx.values()):
            continue
        date = roc_to_ymd(row[idx["日期"]])
        shares = _num(row[idx["成交股數"]])
        close = _num(row[idx["發行量加權股價指數"]])
        change = _num(row[idx["漲跌點數"]]) if "漲跌點數" in idx else None
        value = _num(row[idx["成交金額"]]) if "成交金額" in idx else None
        if not date or shares is None or shares <= 0:
            continue
        lots = int(round(shares / 1000.0))
        pct = None
        if close and change is not None:
            prev = close - change
            if prev:
                pct = round(change / prev * 100.0, 2)
        out.append({
            "date": date,
            "volume": lots,
            "trade_value": value,
            "close": close,
            "pct_change": pct,
            "source": "twse_fmtqik_rwd",
        })
    return out


def fetch_fmtqik_rwd(ymd: str, timeout: int = 45) -> List[dict]:
    """抓 rwd 該月 FMTQIK（date=YYYYMMDD）。OpenAPI 尚未換日時用來補 fuse_end。"""
    d = str(ymd or "").replace("-", "")[:8]
    if len(d) != 8 or not d.isdigit():
        return []
    url = f"{TWSE_FMTQIK_RWD}?date={d}&response=json"
    req = Request(url, headers=_UA)
    with urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    return parse_fmtqik_rwd(payload)


def merge_fmtqik_prefer_openapi(
    openapi_rows: Sequence[dict],
    rwd_rows: Sequence[dict],
) -> List[dict]:
    """同一日優先 OpenAPI；rwd 只補缺日。不准覆蓋已有官方列。"""
    by_date: Dict[str, dict] = {}
    for row in rwd_rows or []:
        date = str((row or {}).get("date") or "")
        if len(date) == 8:
            by_date[date] = dict(row)
    for row in openapi_rows or []:
        date = str((row or {}).get("date") or "")
        if len(date) == 8:
            by_date[date] = dict(row)
    return [by_date[k] for k in sorted(by_date)]


def _connect_index_db(db_path: str, timeout: float = 30.0) -> sqlite3.Connection:
    """加權日K 寫庫：busy_timeout，避免 Render 併發直接 database is locked。"""
    conn = sqlite3.connect(db_path, timeout=float(timeout))
    try:
        conn.execute("PRAGMA busy_timeout=30000;")
    except sqlite3.Error:
        pass
    return conn


def _index_daily_close_vol(
    db_path: str, symbol: str, ymd: str
) -> Tuple[Optional[float], Optional[float]]:
    conn = _connect_index_db(db_path)
    try:
        row = conn.execute(
            """
            SELECT close, volume FROM index_daily
            WHERE symbol=? AND date=?
            """,
            (symbol, ymd),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None, None
    try:
        return float(row[0] or 0) or None, float(row[1] or 0) or None
    except (TypeError, ValueError):
        return None, None


def _flat_twii_ohlc_for_date(db_path: str, symbol: str, ymd: str) -> int:
    """缺 open／high／low 時用官方收補平底（FMTQIK 只有收＋量）。不准發明別價。"""
    conn = _connect_index_db(db_path)
    try:
        row = conn.execute(
            """
            SELECT open, high, low, close FROM index_daily
            WHERE symbol=? AND date=?
            """,
            (symbol, ymd),
        ).fetchone()
        if not row:
            return 0
        try:
            o = float(row[0] or 0)
            h = float(row[1] or 0)
            lo = float(row[2] or 0)
            c = float(row[3] or 0)
        except (TypeError, ValueError):
            return 0
        if c <= 0:
            return 0
        if o > 0 and h > 0 and lo > 0:
            return 0
        o2 = o if o > 0 else c
        h2 = h if h > 0 else max(o2, c)
        lo2 = lo if lo > 0 else min(o2, c)
        conn.execute(
            """
            UPDATE index_daily SET open=?, high=?, low=?
            WHERE symbol=? AND date=?
            """,
            (o2, h2, lo2, symbol, ymd),
        )
        conn.commit()
        return 1
    finally:
        conn.close()


def fetch_twii_official_daily_bars(
    *, timeout: int = 20
) -> Dict[str, Dict[str, Any]]:
    """記憶體抓加權官方日K：MI_5MINS OHLC ∪ OpenAPI FMTQIK ∪ rwd（不寫庫）。

    回傳 date → {date,open,high,low,close,volume,source}。沒真數不上。
    波浪 force refill 先抓再 upsert，DB lock 不准吞掉已抓到的官方列。
    """
    by: Dict[str, Dict[str, Any]] = {}

    def _merge(row: dict, *, prefer_ohlc: bool = False) -> None:
        d = str((row or {}).get("date") or "").replace("-", "")[:8]
        if len(d) != 8:
            return
        try:
            c = float((row or {}).get("close") or 0)
        except (TypeError, ValueError):
            c = 0.0
        if c <= 0:
            return
        try:
            o = float((row or {}).get("open") or 0)
            h = float((row or {}).get("high") or 0)
            lo = float((row or {}).get("low") or 0)
            v = float((row or {}).get("volume") or 0)
        except (TypeError, ValueError):
            o = h = lo = v = 0.0
        cur = by.get(d)
        if not cur:
            by[d] = {
                "date": d,
                "open": o if o > 0 else c,
                "high": h if h > 0 else c,
                "low": lo if lo > 0 else c,
                "close": c,
                "volume": v if v > 0 else 0.0,
                "source": str((row or {}).get("source") or ""),
            }
            return
        if prefer_ohlc and o > 0 and h > 0 and lo > 0:
            cur["open"], cur["high"], cur["low"] = o, h, lo
        elif float(cur.get("open") or 0) <= 0 and o > 0:
            cur["open"] = o
            if h > 0:
                cur["high"] = h
            if lo > 0:
                cur["low"] = lo
        if c > 0:
            cur["close"] = c
        if v > 0:
            cur["volume"] = v
        src = str((row or {}).get("source") or "")
        if src:
            cur["source"] = src

    # 1) MI_5MINS OHLC
    try:
        for r in parse_mi5mins_hist(fetch_json(TWSE_MI5MINS, timeout=timeout)):
            _merge(r, prefer_ohlc=True)
    except Exception as exc:
        log.warning("fetch_twii MI5 略過：%s", exc)

    # 2) OpenAPI FMTQIK 收＋量
    try:
        for r in parse_fmtqik(fetch_json(TWSE_FMTQIK, timeout=timeout)):
            _merge(r)
    except Exception as exc:
        log.warning("fetch_twii OpenAPI FMTQIK 略過：%s", exc)

    # 3) rwd 月表：補 OpenAPI 尚未換日的缺日（用 by 內最新日當月）
    try:
        tip = max(by.keys()) if by else ""
        if len(tip) == 8:
            for r in fetch_fmtqik_rwd(tip, timeout=timeout) or []:
                _merge(r)
    except Exception as exc:
        log.warning("fetch_twii rwd FMTQIK 略過：%s", exc)

    # 平底 OHLC
    for d, row in list(by.items()):
        c = float(row.get("close") or 0)
        if c <= 0:
            continue
        if float(row.get("open") or 0) <= 0:
            row["open"] = c
        if float(row.get("high") or 0) <= 0:
            row["high"] = max(float(row.get("open") or c), c)
        if float(row.get("low") or 0) <= 0:
            row["low"] = min(float(row.get("open") or c), c)
    return by


def ensure_index_fmtqik_through(db_path: str, cap: str = "") -> Dict[str, Any]:
    """保證 index_daily 有 fuse_end（或指定 cap）的收盤＋量（盡量含 OHLC）。

    順序（Render 週末 Yahoo／www 常掛）：
    1) OpenAPI MI_5MINS_HIST 開高低收
    2) OpenAPI FMTQIK 收＋量
    3) rwd 月表 FMTQIK
    缺 OHLC 用官方收補平底。沒真數不上。
    """
    from taiwan_market import _INDEX_SYMBOL, ensure_index_daily_table

    try:
        from trading_calendar import fuse_end_trading_date

        target = str(cap or fuse_end_trading_date() or "").replace("-", "")[:8]
    except Exception:
        target = str(cap or "").replace("-", "")[:8]
    if len(target) != 8:
        return {"ok": False, "cap": target, "wrote": 0, "reason": "no_cap"}
    try:
        ensure_index_daily_table(db_path)
    except Exception as exc:
        return {
            "ok": False,
            "cap": target,
            "wrote": 0,
            "reason": f"schema={type(exc).__name__}",
        }
    try:
        close0, vol0 = _index_daily_close_vol(db_path, _INDEX_SYMBOL, target)
    except Exception as exc:
        close0, vol0 = None, None
        log.warning("讀加權 %s 略過：%s", target, exc)
    if close0 and close0 > 0 and vol0 and vol0 > 0:
        try:
            _flat_twii_ohlc_for_date(db_path, _INDEX_SYMBOL, target)
        except Exception:
            log.debug("already flat OHLC 略過", exc_info=True)
        return {"ok": True, "cap": target, "wrote": 0, "reason": "already"}

    wrote = 0
    bits: List[str] = []

    # 1) MI_5MINS：近窗完整 OHLC（openapi；不靠 www）
    try:
        mi_rows = parse_mi5mins_hist(fetch_json(TWSE_MI5MINS, timeout=20))
        n_mi = int(overlay_index_ohlc(db_path, mi_rows) or 0)
        wrote += n_mi
        bits.append(f"mi5={n_mi}")
    except Exception as exc:
        bits.append(f"mi5={type(exc).__name__}")
        log.warning("MI_5MINS 補 %s 失敗：%s", target, exc)

    try:
        close1, vol1 = _index_daily_close_vol(db_path, _INDEX_SYMBOL, target)
    except Exception as exc:
        close1, vol1 = None, None
        bits.append(f"read1={type(exc).__name__}")
    if close1 and close1 > 0:
        # MI5 常無量：再併 FMTQIK 量；有收即可先認日
        if not vol1 or vol1 <= 0:
            try:
                oa_rows = parse_fmtqik(fetch_json(TWSE_FMTQIK, timeout=20))
                n_oa = int(overlay_fmtqik(db_path, oa_rows) or 0)
                wrote += n_oa
                bits.append(f"openapi_vol={n_oa}")
            except Exception as exc:
                bits.append(f"openapi_vol={type(exc).__name__}")
                log.warning("OpenAPI FMTQIK 補量 %s 失敗：%s", target, exc)
            try:
                vol_chk = _index_daily_close_vol(db_path, _INDEX_SYMBOL, target)[1] or 0
            except Exception:
                vol_chk = 0
            if not vol_chk:
                try:
                    rwd_rows = fetch_fmtqik_rwd(target, timeout=20)
                    n_r = int(overlay_fmtqik(db_path, rwd_rows) or 0) if rwd_rows else 0
                    wrote += n_r
                    bits.append(f"rwd_vol={n_r}")
                except Exception as exc:
                    bits.append(f"rwd_vol={type(exc).__name__}")
                    log.warning("rwd FMTQIK 補量 %s 失敗：%s", target, exc)
        try:
            n_flat = _flat_twii_ohlc_for_date(db_path, _INDEX_SYMBOL, target)
        except Exception as exc:
            n_flat = 0
            bits.append(f"flat={type(exc).__name__}")
        if n_flat:
            bits.append(f"flat={n_flat}")
        try:
            close_f, vol_f = _index_daily_close_vol(db_path, _INDEX_SYMBOL, target)
        except Exception as exc:
            close_f, vol_f = None, None
            bits.append(f"readf={type(exc).__name__}")
        # 有官方收＝日K可畫；量缺仍 ok（平底／後續再補量）
        if close_f and close_f > 0:
            return {
                "ok": True,
                "cap": target,
                "wrote": wrote,
                "close": close_f,
                "volume": vol_f,
                "reason": "+".join(bits) or "mi5",
            }

    # 2) OpenAPI FMTQIK 收＋量
    try:
        oa_rows = parse_fmtqik(fetch_json(TWSE_FMTQIK, timeout=20))
        if oa_rows:
            n_oa = int(overlay_fmtqik(db_path, oa_rows) or 0)
            wrote += n_oa
            bits.append(f"openapi={n_oa}")
        else:
            bits.append("openapi=empty")
    except Exception as exc:
        bits.append(f"openapi={type(exc).__name__}")
        log.warning("OpenAPI FMTQIK %s 失敗：%s", target, exc)

    try:
        close2, vol2 = _index_daily_close_vol(db_path, _INDEX_SYMBOL, target)
    except Exception as exc:
        close2, vol2 = None, None
        bits.append(f"read2={type(exc).__name__}")
    if close2 and close2 > 0 and vol2 and vol2 > 0:
        try:
            n_flat = _flat_twii_ohlc_for_date(db_path, _INDEX_SYMBOL, target)
        except Exception as exc:
            n_flat = 0
            bits.append(f"flat={type(exc).__name__}")
        if n_flat:
            bits.append(f"flat={n_flat}")
        return {
            "ok": True,
            "cap": target,
            "wrote": wrote,
            "close": close2,
            "volume": vol2,
            "reason": "+".join(bits) or "openapi",
        }

    # 3) rwd 月表（www；Render 可能被擋，仍試）
    try:
        rwd_rows = fetch_fmtqik_rwd(target, timeout=20)
    except Exception as exc:
        log.warning("rwd FMTQIK %s 失敗：%s", target, exc)
        bits.append("rwd=exc")
        return {
            "ok": False,
            "cap": target,
            "wrote": wrote,
            "reason": "+".join(bits) + f";{exc}" if bits else str(exc),
        }
    if not rwd_rows:
        bits.append("rwd=empty")
        return {
            "ok": False,
            "cap": target,
            "wrote": wrote,
            "reason": "+".join(bits) or "empty_rwd",
        }
    n_rwd = int(overlay_fmtqik(db_path, rwd_rows) or 0)
    wrote += n_rwd
    bits.append(f"rwd={n_rwd}")
    n_flat = _flat_twii_ohlc_for_date(db_path, _INDEX_SYMBOL, target)
    if n_flat:
        bits.append(f"flat={n_flat}")
    close3, vol3 = _index_daily_close_vol(db_path, _INDEX_SYMBOL, target)
    ok = bool(close3 and close3 > 0 and vol3 and vol3 > 0)
    return {
        "ok": ok,
        "cap": target,
        "wrote": wrote,
        "close": close3,
        "volume": vol3,
        "reason": "+".join(bits) if ok else ("+".join(bits) or "still_missing"),
    }


def parse_mi5mins_hist(rows: Sequence[dict]) -> List[dict]:
    """發行量加權股價指數歷史資料：開高低收。缺一欄就不上。"""
    out = []
    for row in rows:
        date = roc_to_ymd(row.get("Date") or "")
        o = _num(row.get("OpeningIndex"))
        h = _num(row.get("HighestIndex"))
        lo = _num(row.get("LowestIndex"))
        c = _num(row.get("ClosingIndex"))
        if not date or o is None or h is None or lo is None or c is None:
            continue
        if min(o, h, lo, c) <= 0:
            continue
        out.append({
            "date": date,
            "open": o,
            "high": h,
            "low": lo,
            "close": c,
            "source": "twse_mi5mins",
        })
    return out


def parse_company_industry(rows: Sequence[dict], *, source: str) -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    for row in rows:
        if source == "twse":
            sid = str(row.get("公司代號") or "").strip()
            name = industry_name(row.get("產業別"))
        else:
            sid = str(row.get("SecuritiesCompanyCode") or "").strip()
            name = industry_name(row.get("SecuritiesIndustryCode") or row.get("產業別"))
        if sid and name:
            out.append((sid, name))
    return out


def _upsert_valuation(conn: sqlite3.Connection, rows: Iterable[dict], now: str) -> int:
    n = 0
    for r in rows:
        date = str(r.get("date") or "")
        sid = str(r.get("stock_id") or "")
        if not sid or len(date) != 8:
            continue
        conn.execute(
            """
            INSERT INTO daily_valuation(stock_id, date, pe, pb, dividend_yield, source, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(stock_id, date) DO UPDATE SET
                pe=excluded.pe, pb=excluded.pb, dividend_yield=excluded.dividend_yield,
                source=excluded.source, updated_at=excluded.updated_at
            """,
            (sid, date, r.get("pe"), r.get("pb"), r.get("dividend_yield"), r.get("source") or "", now),
        )
        n += 1
    return n


DAILY_MARGIN_CURRENT_MIN = 500
MARGIN_STALE_MIN_CHECKED = 10
MARGIN_STALE_MATCH_RATIO = 0.90
FUGLE_ENRICH_ETF_MAX = 30
FUGLE_ENRICH_STOCK_MAX = 40
FUGLE_ENRICH_SKIP_DAYS = 6
FUGLE_STOCK_TIMEOUT_S = 4.0
FUGLE_BATCH_BUDGET_S = 40.0
FUGLE_CORE_ETFS: Tuple[str, ...] = (
    "0050", "0051", "0052", "0056", "006208", "00631L", "00632R", "00690",
    "00692", "00713", "00757", "00850", "00878", "00881", "00893", "00900",
    "00919", "00922", "00923", "00929", "00939", "00940", "00947", "00952",
    "00961", "00980A", "00981A", "00675L", "00770", "00830",
)
FUGLE_CORE_WEIGHTS: Tuple[str, ...] = (
    "2330", "2317", "2454", "2303", "2383", "2308", "2412", "3711", "3034", "2379",
)
FUGLE_CORE_FINANCIALS: Tuple[str, ...] = (
    "2881", "2882", "2891", "2884", "2886", "2880", "2885", "2892",
)
FUGLE_CORE_SEED_ETFS: Tuple[str, ...] = ("0050", "0056", "00878", "006208", "00919")


def is_daily_margin_current(
    db_path: str | None,
    target_date: str,
    *,
    min_rows: int = DAILY_MARGIN_CURRENT_MIN,
) -> bool:
    """mode=ro：daily_margin 當日筆數是否已達標。缺表／缺檔＝False。"""
    day = str(target_date or "").replace("-", "")[:8]
    if len(day) != 8:
        return False
    path = db_path or get_db_path()
    try:
        conn = _connect_ro(path)
    except (FileNotFoundError, sqlite3.OperationalError, OSError):
        return False
    try:
        row = conn.execute(
            """
            SELECT COUNT(*) FROM daily_margin
            WHERE replace(CAST(date AS TEXT), '-', '')=?
            """,
            (day,),
        ).fetchone()
        if int(row[0] or 0) < int(min_rows):
            return False
        cur_rows = conn.execute(
            """
            SELECT stock_id, margin_bal, short_bal FROM daily_margin
            WHERE replace(CAST(date AS TEXT), '-', '')=?
            """,
            (day,),
        ).fetchall()
        payload = [
            {"stock_id": r[0], "margin_bal": r[1], "short_bal": r[2]}
            for r in cur_rows
        ]
        if _margin_same_as_prior(conn, payload, day):
            return False
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


def _margin_same_as_prior(
    conn: sqlite3.Connection, rows: Sequence[dict], target_date: str
) -> bool:
    """fallback 列與前一交易日 ≥90% 同值＝證交所尚未公告當日融資。"""
    day = str(target_date or "").replace("-", "")[:8]
    if len(day) != 8 or not rows:
        return False
    try:
        prior = conn.execute(
            """
            SELECT MAX(replace(CAST(date AS TEXT), '-', ''))
            FROM daily_margin
            WHERE replace(CAST(date AS TEXT), '-', '')<?
            """,
            (day,),
        ).fetchone()
    except sqlite3.OperationalError:
        return False
    prior_day = str(prior[0] or "") if prior else ""
    if len(prior_day) != 8:
        return False
    checked = 0
    matched = 0
    for item in list(rows)[:120]:
        sid = str(item.get("stock_id") or "").strip()
        if not sid:
            continue
        try:
            old = conn.execute(
                """
                SELECT margin_bal, short_bal FROM daily_margin
                WHERE stock_id=? AND replace(CAST(date AS TEXT), '-', '')=?
                """,
                (sid, prior_day),
            ).fetchone()
        except sqlite3.OperationalError:
            return False
        if not old:
            continue
        checked += 1
        if old[0] == item.get("margin_bal") and old[1] == item.get("short_bal"):
            matched += 1
    if checked < int(MARGIN_STALE_MIN_CHECKED):
        return False
    return (matched / checked) >= float(MARGIN_STALE_MATCH_RATIO)


def filter_stale_twse_margin(
    conn: sqlite3.Connection,
    rows: Sequence[dict],
    target_date: str,
) -> List[dict]:
    """不准把舊融資用 fallback 或與前日同值的列偽裝成 target_date 寫入。"""
    target = str(target_date or "").replace("-", "")[:8]
    keep: List[dict] = []
    today_rows: List[dict] = []
    for item in rows:
        date = str(item.get("date") or "").replace("-", "")[:8]
        if target and date == target:
            today_rows.append(item)
            continue
        keep.append(item)
    if today_rows and _margin_same_as_prior(conn, today_rows, target):
        log.warning(
            "MI_MARGN 尚未公告 %s，不把與前一交易日同值的融資寫成當日",
            target,
        )
        return keep
    keep.extend(today_rows)
    return keep


def _margin_date_from_conn(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute(
            "SELECT MAX(replace(CAST(date AS TEXT), '-', '')) FROM daily_margin"
        ).fetchone()
    except sqlite3.OperationalError:
        return ""
    day = str(row[0] or "") if row else ""
    return day if len(day) == 8 else ""


def _upsert_margin(conn: sqlite3.Connection, rows: Iterable[dict], now: str) -> int:
    n = 0
    for r in rows:
        date = str(r.get("date") or "")
        sid = str(r.get("stock_id") or "")
        if not sid or len(date) != 8:
            continue
        conn.execute(
            """
            INSERT INTO daily_margin(
                stock_id, date, margin_bal, margin_limit, margin_util,
                short_bal, short_limit, short_util, source, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(stock_id, date) DO UPDATE SET
                margin_bal=excluded.margin_bal, margin_limit=excluded.margin_limit,
                margin_util=excluded.margin_util, short_bal=excluded.short_bal,
                short_limit=excluded.short_limit, short_util=excluded.short_util,
                source=excluded.source, updated_at=excluded.updated_at
            """,
            (
                sid, date, r.get("margin_bal"), r.get("margin_limit"), r.get("margin_util"),
                r.get("short_bal"), r.get("short_limit"), r.get("short_util"),
                r.get("source") or "", now,
            ),
        )
        n += 1
    return n


def _upsert_etf_nav(conn: sqlite3.Connection, rows: Iterable[dict], now: str) -> int:
    n = 0
    for r in rows:
        date = str(r.get("date") or "")
        sid = str(r.get("stock_id") or "")
        nav = r.get("nav")
        if not sid or len(date) != 8 or nav is None:
            continue
        try:
            nav_f = float(nav)
        except (TypeError, ValueError):
            continue
        if nav_f <= 0:
            continue
        conn.execute(
            """
            INSERT INTO etf_nav_snapshot(stock_id, date, nav, source, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(stock_id, date) DO UPDATE SET
                nav=excluded.nav, source=excluded.source, updated_at=excluded.updated_at
            """,
            (sid, date, nav_f, r.get("source") or "", now),
        )
        n += 1
    return n


def _upsert_etf_div(conn: sqlite3.Connection, rows: Iterable[dict], now: str) -> int:
    n = 0
    for r in rows:
        sid = str(r.get("stock_id") or "").strip()
        ex = str(r.get("ex_date") or "").replace("-", "")[:8]
        if not sid or len(ex) != 8:
            continue
        amount = r.get("amount")
        if amount is not None:
            try:
                amount = float(amount)
            except (TypeError, ValueError):
                amount = None
            if amount is not None and amount < 0:
                amount = None
        conn.execute(
            """
            INSERT INTO etf_div_event(stock_id, ex_date, amount, pay_date, record_date, source, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(stock_id, ex_date) DO UPDATE SET
                amount=CASE
                    WHEN excluded.amount IS NOT NULL THEN excluded.amount
                    ELSE etf_div_event.amount END,
                pay_date=CASE
                    WHEN excluded.pay_date != '' THEN excluded.pay_date
                    ELSE etf_div_event.pay_date END,
                record_date=CASE
                    WHEN excluded.record_date != '' THEN excluded.record_date
                    ELSE etf_div_event.record_date END,
                source=excluded.source,
                updated_at=excluded.updated_at
            """,
            (
                sid,
                ex,
                amount,
                str(r.get("pay_date") or ""),
                str(r.get("record_date") or ""),
                r.get("source") or "twse_etfDiv",
                now,
            ),
        )
        n += 1
    return n


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (name,),
        ).fetchone()
    except sqlite3.OperationalError:
        return False
    return bool(row)


def _ymd8(raw: Any) -> str:
    text = str(raw or "").replace("-", "")[:8]
    return text if len(text) == 8 and text.isdigit() else ""


def _tdcc_range_lo(range_text: str) -> Optional[int]:
    raw = str(range_text or "").strip()
    if not raw or raw in ("合計", "異動"):
        return None
    digits: List[str] = []
    for ch in raw:
        if ch.isdigit():
            digits.append(ch)
        elif digits:
            break
    if not digits:
        return None
    return int("".join(digits))


def summarize_tdcc_week(week: dict) -> Optional[dict]:
    """集保級距單位＝股；400 張＝400,000 股、1,000 張＝1,000,000 股。"""
    if not isinstance(week, dict):
        return None
    day = _ymd8(week.get("date") or week.get("week_date"))
    dist = week.get("distributions") or week.get("data") or []
    if not day or not isinstance(dist, list):
        return None
    pct_400 = 0.0
    pct_1000 = 0.0
    holders = None
    any_bucket = False
    for bucket in dist:
        if not isinstance(bucket, dict):
            continue
        label = str(bucket.get("range") or "")
        if label == "合計":
            try:
                holders = int(bucket.get("holders"))
            except (TypeError, ValueError):
                holders = holders
            continue
        lo = _tdcc_range_lo(label)
        if lo is None:
            continue
        try:
            prop = float(bucket.get("proportion") if bucket.get("proportion") is not None else bucket.get("percent"))
        except (TypeError, ValueError):
            continue
        any_bucket = True
        if lo >= 400_000:
            pct_400 += prop
        if lo >= 1_000_000:
            pct_1000 += prop
    if not any_bucket:
        return None
    return {
        "week_date": day,
        "total_holders": holders,
        "pct_400_plus": round(pct_400, 4),
        "pct_1000_plus": round(pct_1000, 4),
    }


def _upsert_tdcc_holder_weekly(conn: sqlite3.Connection, rows: Iterable[dict], now: str) -> int:
    if not _has_table(conn, "tdcc_holder_weekly"):
        log.warning("tdcc_holder_weekly 表不存在，略過寫入")
        return 0
    n = 0
    for r in rows:
        sid = str(r.get("stock_id") or "").strip()
        week = _ymd8(r.get("week_date"))
        if not sid or not week:
            continue
        raw = r.get("raw_json")
        if raw is not None and not isinstance(raw, str):
            try:
                raw = json.dumps(raw, ensure_ascii=False)
            except (TypeError, ValueError):
                raw = None
        try:
            conn.execute(
                """
                INSERT INTO tdcc_holder_weekly(
                    week_date, stock_id, total_holders, pct_400_plus, pct_1000_plus,
                    pct_le_10, raw_json, source, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(week_date, stock_id) DO UPDATE SET
                    total_holders=excluded.total_holders,
                    pct_400_plus=excluded.pct_400_plus,
                    pct_1000_plus=excluded.pct_1000_plus,
                    pct_le_10=excluded.pct_le_10,
                    raw_json=excluded.raw_json,
                    source=excluded.source,
                    updated_at=excluded.updated_at
                """,
                (
                    week,
                    sid,
                    r.get("total_holders"),
                    r.get("pct_400_plus"),
                    r.get("pct_1000_plus"),
                    r.get("pct_le_10"),
                    raw,
                    r.get("source") or "fugle_tdcc",
                    now,
                ),
            )
        except sqlite3.OperationalError:
            return n
        n += 1
    return n


def _upsert_etf_holdings_snapshot(conn: sqlite3.Connection, rows: Iterable[dict], now: str) -> int:
    if not _has_table(conn, "etf_holdings_snapshot"):
        return 0
    n = 0
    for r in rows:
        etf = str(r.get("etf_id") or "").strip()
        cid = str(r.get("constituent_id") or "").strip()
        day = _ymd8(r.get("trade_date"))
        if not etf or not cid or not day:
            continue
        try:
            conn.execute(
                """
                INSERT INTO etf_holdings_snapshot(
                    trade_date, etf_id, constituent_id, constituent_name,
                    weight_pct, weight_change, shares, source, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_date, etf_id, constituent_id) DO UPDATE SET
                    constituent_name=excluded.constituent_name,
                    weight_pct=excluded.weight_pct,
                    weight_change=excluded.weight_change,
                    shares=excluded.shares,
                    source=excluded.source,
                    updated_at=excluded.updated_at
                """,
                (
                    day,
                    etf,
                    cid,
                    str(r.get("constituent_name") or ""),
                    r.get("weight_pct"),
                    r.get("weight_change"),
                    r.get("shares"),
                    r.get("source") or "fugle_etf_holdings",
                    now,
                ),
            )
        except sqlite3.OperationalError:
            return n
        n += 1
    return n


def _upsert_fugle_dividends(conn: sqlite3.Connection, rows: Iterable[dict], now: str) -> int:
    if not _has_table(conn, "fugle_dividends"):
        return 0
    n = 0
    for r in rows:
        sid = str(r.get("stock_id") or "").strip()
        ex = _ymd8(r.get("ex_date"))
        if not sid or not ex:
            continue
        try:
            conn.execute(
                """
                INSERT INTO fugle_dividends(
                    stock_id, ex_date, cash_dividend, stock_dividend,
                    pay_date, record_date, source, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(stock_id, ex_date) DO UPDATE SET
                    cash_dividend=excluded.cash_dividend,
                    stock_dividend=excluded.stock_dividend,
                    pay_date=excluded.pay_date,
                    record_date=excluded.record_date,
                    source=excluded.source,
                    updated_at=excluded.updated_at
                """,
                (
                    sid,
                    ex,
                    r.get("cash_dividend"),
                    r.get("stock_dividend"),
                    str(r.get("pay_date") or ""),
                    str(r.get("record_date") or ""),
                    r.get("source") or "fugle_dividends",
                    now,
                ),
            )
        except sqlite3.OperationalError:
            return n
        n += 1
    return n


def _iso_ymd(raw: str) -> str:
    day = _ymd8(raw)
    if not day:
        return ""
    return f"{day[:4]}-{day[4:6]}-{day[6:8]}"


def _updated_within_days(conn: sqlite3.Connection, table: str, stock_id: str, days: int) -> bool:
    if not _has_table(conn, table):
        return False
    col = "stock_id" if table != "etf_holdings_snapshot" else "etf_id"
    try:
        row = conn.execute(
            f"SELECT MAX(updated_at) FROM {table} WHERE {col}=?",
            (stock_id,),
        ).fetchone()
    except sqlite3.OperationalError:
        return False
    stamp = str(row[0] or "") if row else ""
    if len(stamp) < 8:
        return False
    try:
        dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
        now = datetime.now(timezone(timedelta(hours=8)))
        return (now - dt).days < int(days)
    except ValueError:
        day = _ymd8(stamp)
        if not day:
            return False
        try:
            then = datetime.strptime(day, "%Y%m%d")
        except ValueError:
            return False
        now = datetime.now(timezone(timedelta(hours=8)))
        return (now.replace(tzinfo=None) - then).days < int(days)


def _core_etf_list(conn: sqlite3.Connection) -> List[str]:
    out: List[str] = []
    seen = set()
    if _has_table(conn, "stock_universe"):
        try:
            rows = conn.execute(
                """
                SELECT stock_id FROM stock_universe
                WHERE UPPER(COALESCE(asset_type,'')) LIKE 'ETF%'
                LIMIT ?
                """,
                (FUGLE_ENRICH_ETF_MAX,),
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for row in rows:
            sid = str(row[0] or "").strip()
            if sid and sid not in seen:
                seen.add(sid)
                out.append(sid)
    for sid in FUGLE_CORE_ETFS:
        if len(out) >= FUGLE_ENRICH_ETF_MAX:
            break
        if sid not in seen:
            seen.add(sid)
            out.append(sid)
    return out[:FUGLE_ENRICH_ETF_MAX]


def _priority_stock_ids(conn: sqlite3.Connection, cap: int) -> List[str]:
    """成交量熱門 ＋ 權值／金控／主流 ETF 種子 ＋ 處置／強勢名單，去重後嚴守上限。"""
    limit = max(1, int(cap))
    out: List[str] = []
    seen = set()

    def _add(sid: Any) -> None:
        text = str(sid or "").strip().upper()
        if not text or text in seen or len(out) >= limit:
            return
        seen.add(text)
        out.append(text)

    if _has_table(conn, "daily_quotes"):
        try:
            rows = conn.execute(
                """
                SELECT stock_id FROM daily_quotes
                WHERE replace(CAST(date AS TEXT), '-', '')=(
                    SELECT MAX(replace(CAST(date AS TEXT), '-', '')) FROM daily_quotes
                )
                ORDER BY COALESCE(volume, 0) DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for row in rows:
            _add(row[0])
    for sid in FUGLE_CORE_WEIGHTS + FUGLE_CORE_FINANCIALS + FUGLE_CORE_SEED_ETFS:
        _add(sid)
    if _has_table(conn, "disposition_notices"):
        try:
            rows = conn.execute(
                """
                SELECT DISTINCT stock_id FROM disposition_notices
                ORDER BY COALESCE(end_ymd, start_ymd, '') DESC
                LIMIT 12
                """
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for row in rows:
            _add(row[0])
    if _has_table(conn, "daily_quotes"):
        try:
            rows = conn.execute(
                """
                SELECT stock_id FROM daily_quotes
                WHERE replace(CAST(date AS TEXT), '-', '')=(
                    SELECT MAX(replace(CAST(date AS TEXT), '-', '')) FROM daily_quotes
                )
                ORDER BY COALESCE(pct_change, 0) DESC
                LIMIT 8
                """
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for row in rows:
            _add(row[0])
    return out[:limit]


def _parse_tdcc_body(symbol: str, body: Any) -> List[dict]:
    if not isinstance(body, dict):
        return []
    weeks = body.get("data")
    if not isinstance(weeks, list):
        return []
    out: List[dict] = []
    for week in weeks:
        summary = summarize_tdcc_week(week if isinstance(week, dict) else {})
        if not summary:
            continue
        summary["stock_id"] = str(symbol).strip()
        summary["source"] = "fugle_tdcc"
        summary["raw_json"] = week
        out.append(summary)
    return out


def _parse_etf_holdings_body(etf_id: str, body: Any) -> List[dict]:
    if not isinstance(body, dict):
        return []
    days = body.get("data")
    if not isinstance(days, list) or not days:
        return []
    latest = days[0] if isinstance(days[0], dict) else None
    if not latest:
        return []
    trade_date = _ymd8(latest.get("date"))
    comps = latest.get("components") or latest.get("data") or []
    if not trade_date or not isinstance(comps, list):
        return []
    out: List[dict] = []
    for item in comps:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("symbol") or item.get("constituent_id") or "").strip()
        if not cid:
            continue
        out.append(
            {
                "trade_date": trade_date,
                "etf_id": str(etf_id).strip(),
                "constituent_id": cid,
                "constituent_name": str(item.get("name") or item.get("constituent_name") or ""),
                "weight_pct": item.get("weight") if item.get("weight") is not None else item.get("weight_pct"),
                "weight_change": item.get("weightChange") if item.get("weightChange") is not None else item.get("weight_change"),
                "shares": item.get("quantity") if item.get("quantity") is not None else item.get("shares"),
                "source": "fugle_etf_holdings",
            }
        )
    return out


def _parse_dividends_body(symbol: str, body: Any) -> List[dict]:
    if not isinstance(body, dict):
        return []
    rows = body.get("data")
    if not isinstance(rows, list):
        return []
    out: List[dict] = []
    want = str(symbol or "").strip()
    for item in rows:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("symbol") or item.get("stock_id") or want).strip()
        if want and sid and sid != want:
            continue
        ex = _ymd8(item.get("date") or item.get("exDate") or item.get("ex_date"))
        if not sid or not ex:
            continue
        cash = item.get("cashDividend")
        if cash is None:
            cash = item.get("cash_dividend")
        stock = item.get("stockDividendShares")
        if stock is None:
            stock = item.get("stock_dividend")
        out.append(
            {
                "stock_id": sid,
                "ex_date": ex,
                "cash_dividend": cash,
                "stock_dividend": stock,
                "pay_date": str(item.get("payDate") or item.get("pay_date") or ""),
                "record_date": str(item.get("recordDate") or item.get("record_date") or ""),
                "source": "fugle_dividends",
            }
        )
    return out


def sync_fugle_enrichment_batch(
    db_path: str,
    *,
    client: Any = None,
    now: Optional[str] = None,
) -> Dict[str, Any]:
    """盤後增量：富果 3 表；無 Key／停權／限流早退；不建表、不混官方除權息。"""
    import fugle_client as fc

    report: Dict[str, Any] = {
        "ok": True,
        "tdcc": 0,
        "etf_holdings": 0,
        "dividends": 0,
        "skipped": "",
        "priority_n": 0,
        "timed_out": 0,
    }
    if fc.is_auth_revoked() or fc.limiter_tripped() or not fc.configured():
        report["ok"] = False
        report["skipped"] = "auth_or_limit" if (fc.is_auth_revoked() or fc.limiter_tripped()) else "no_key"
        log.info("富果盤後增量略過：%s", report["skipped"])
        return report
    path = db_path or get_db_path()
    stamp = now or datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%dT%H:%M:%S")
    cli = client or fc.client()
    today = datetime.now(timezone(timedelta(hours=8))).date()
    from_d = (today - timedelta(days=90)).isoformat()
    to_d = today.isoformat()
    started = datetime.now(timezone.utc)
    conn = _connect_rw(path)
    try:
        etfs = _core_etf_list(conn)
        stocks = _priority_stock_ids(conn, FUGLE_ENRICH_STOCK_MAX)
        report["priority_n"] = len(stocks)
        report["priority_preview"] = list(stocks[:12])
        for etf in etfs:
            if fc.is_auth_revoked() or fc.limiter_tripped():
                report["ok"] = False
                report["skipped"] = "auth_or_limit"
                return report
            status, body = cli.ownership_etf_holdings(etf)
            if status != "ok":
                continue
            report["etf_holdings"] += _upsert_etf_holdings_snapshot(
                conn, _parse_etf_holdings_body(etf, body), stamp
            )
        for sid in stocks:
            elapsed = (datetime.now(timezone.utc) - started).total_seconds()
            if elapsed >= float(FUGLE_BATCH_BUDGET_S):
                report["timed_out"] += 1
                report["skipped"] = report["skipped"] or "batch_budget"
                log.warning("富果盤後增量達批次預算 %.1fs，提早結束", elapsed)
                break
            if fc.is_auth_revoked() or fc.limiter_tripped():
                report["ok"] = False
                report["skipped"] = "auth_or_limit"
                return report
            one_t0 = datetime.now(timezone.utc)
            if not _updated_within_days(conn, "tdcc_holder_weekly", sid, FUGLE_ENRICH_SKIP_DAYS):
                status, body = cli.ownership_tdcc_distribution(sid, from_d, to_d)
                if status == "ok":
                    report["tdcc"] += _upsert_tdcc_holder_weekly(
                        conn, _parse_tdcc_body(sid, body), stamp
                    )
            if (datetime.now(timezone.utc) - one_t0).total_seconds() >= float(FUGLE_STOCK_TIMEOUT_S):
                report["timed_out"] += 1
                continue
            if fc.is_auth_revoked() or fc.limiter_tripped():
                report["ok"] = False
                report["skipped"] = "auth_or_limit"
                return report
            if not _updated_within_days(conn, "fugle_dividends", sid, FUGLE_ENRICH_SKIP_DAYS):
                status, body = cli.corporate_actions_dividends(sid)
                if status == "ok":
                    report["dividends"] += _upsert_fugle_dividends(
                        conn, _parse_dividends_body(sid, body), stamp
                    )
        conn.commit()
    except sqlite3.OperationalError as exc:
        report["ok"] = False
        report["skipped"] = type(exc).__name__
        log.info("富果盤後增量略過：%s", type(exc).__name__)
    finally:
        conn.close()
    return report


def _upsert_daytrade(conn: sqlite3.Connection, rows: Iterable[dict], now: str) -> int:
    n = 0
    for r in rows:
        date = str(r.get("date") or "")
        sid = str(r.get("stock_id") or "")
        if not sid or len(date) != 8:
            continue
        conn.execute(
            """
            INSERT INTO daytrade_status(stock_id, date, suspended, source, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(stock_id, date) DO UPDATE SET
                suspended=excluded.suspended, source=excluded.source, updated_at=excluded.updated_at
            """,
            (sid, date, int(r.get("suspended") or 0), r.get("source") or "", now),
        )
        n += 1
    return n


def overlay_fmtqik(db_path: str, rows: Sequence[dict]) -> int:
    """把 FMTQIK 全日量寫進 index_daily.volume（張）。有收盤價的日子一併補上。"""
    from taiwan_market import _INDEX_SYMBOL, ensure_index_daily_table

    ensure_index_daily_table(db_path)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = _connect_index_db(db_path)
    n = 0
    try:
        for r in rows:
            date = str(r.get("date") or "")
            vol = int(r.get("volume") or 0)
            if len(date) != 8 or vol <= 0:
                continue
            close = float(r.get("close") or 0)
            pct = r.get("pct_change")
            conn.execute(
                """
                INSERT INTO index_daily(date, symbol, close, volume, pct_change, regime, updated_at)
                VALUES (?, ?, ?, ?, ?, 'unknown', ?)
                ON CONFLICT(date, symbol) DO UPDATE SET
                    volume=excluded.volume,
                    close=CASE WHEN excluded.close > 0 THEN excluded.close ELSE index_daily.close END,
                    pct_change=COALESCE(excluded.pct_change, index_daily.pct_change),
                    updated_at=excluded.updated_at
                """,
                (date, _INDEX_SYMBOL, close, float(vol), pct, now),
            )
            n += 1
        conn.commit()
    finally:
        conn.close()
    if n:
        from taiwan_market import recompute_index_moving_averages

        recompute_index_moving_averages(
            db_path, _INDEX_SYMBOL, [str(r.get("date") or "") for r in rows]
        )
    return n


def overlay_index_ohlc(db_path: str, rows: Sequence[dict]) -> int:
    """把 MI_5MINS_HIST 開高低收寫進 index_daily。沒有真數不上。"""
    from taiwan_market import _INDEX_SYMBOL, ensure_index_daily_table

    ensure_index_daily_table(db_path)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = _connect_index_db(db_path)
    n = 0
    try:
        for r in rows:
            date = str(r.get("date") or "")
            o, h, lo, c = r.get("open"), r.get("high"), r.get("low"), r.get("close")
            if len(date) != 8 or o is None or h is None or lo is None or c is None:
                continue
            conn.execute(
                """
                INSERT INTO index_daily(date, symbol, open, high, low, close, volume, pct_change, regime, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, NULL, 'unknown', ?)
                ON CONFLICT(date, symbol) DO UPDATE SET
                    open=excluded.open,
                    high=excluded.high,
                    low=excluded.low,
                    close=CASE WHEN excluded.close > 0 THEN excluded.close ELSE index_daily.close END,
                    updated_at=excluded.updated_at
                """,
                (date, _INDEX_SYMBOL, float(o), float(h), float(lo), float(c), now),
            )
            n += 1
        conn.commit()
    finally:
        conn.close()
    if n:
        from taiwan_market import recompute_index_moving_averages

        recompute_index_moving_averages(
            db_path, _INDEX_SYMBOL, [str(r.get("date") or "") for r in rows]
        )
    return n


def overlay_industry(db_path: str, pairs: Sequence[Tuple[str, str]]) -> int:
    if not pairs:
        return 0
    conn = _connect_rw(db_path)
    n = 0
    try:
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_universe'"
        ).fetchone()
        if not has:
            return 0
        now = datetime.now().isoformat(timespec="seconds")
        for sid, name in pairs:
            cur = conn.execute(
                """
                UPDATE stock_universe
                SET industry=?, updated_at=?
                WHERE stock_id=? AND TRIM(COALESCE(industry,'')) != ?
                """,
                (name, now, sid, name),
            )
            if cur.rowcount:
                n += 1
            conn.execute(
                """
                UPDATE stock_universe
                SET industry=?
                WHERE stock_id=? AND TRIM(COALESCE(industry,'')) = ''
                """,
                (name, sid),
            )
        conn.commit()
    finally:
        conn.close()
    return n


def inspect_inst_detail_gap(db_path: str | None = None) -> Dict[str, Any]:
    """唯讀：daily_inst_detail 末日 vs daily_quotes 末日，列出缺日。不寫庫、不打外網。"""
    path = db_path or get_db_path()
    out: Dict[str, Any] = {
        "quotes_max": "",
        "inst_max": "",
        "missing": [],
        "skipped": "",
    }
    try:
        conn = _connect_ro(path)
    except (FileNotFoundError, sqlite3.OperationalError, OSError) as exc:
        out["skipped"] = type(exc).__name__
        return out
    try:
        if not _has_table(conn, "daily_quotes"):
            out["skipped"] = "no_quotes"
            return out
        qmax = conn.execute(
            "SELECT MAX(replace(CAST(date AS TEXT), '-', '')) FROM daily_quotes"
        ).fetchone()
        out["quotes_max"] = str((qmax or [""])[0] or "")
        if not _has_table(conn, "daily_inst_detail"):
            out["skipped"] = "no_inst_table"
            log.warning("daily_inst_detail 表不存在，無法對齊 %s", out["quotes_max"])
            return out
        imax = conn.execute(
            "SELECT MAX(replace(CAST(date AS TEXT), '-', '')) FROM daily_inst_detail"
        ).fetchone()
        out["inst_max"] = str((imax or [""])[0] or "")
        if not out["quotes_max"]:
            return out
        rows = conn.execute(
            """
            SELECT DISTINCT replace(CAST(date AS TEXT), '-', '')
            FROM daily_quotes
            WHERE replace(CAST(date AS TEXT), '-', '')>?
              AND replace(CAST(date AS TEXT), '-', '')<=?
            ORDER BY 1
            """,
            (out["inst_max"] or "00000000", out["quotes_max"]),
        ).fetchall()
        out["missing"] = [str(r[0]) for r in rows if str(r[0] or "").isdigit()]
        if out["missing"]:
            log.warning(
                "daily_inst_detail 停在 %s，quotes 已到 %s，缺 %s",
                out["inst_max"], out["quotes_max"], ",".join(out["missing"]),
            )
        return out
    except sqlite3.OperationalError as exc:
        out["skipped"] = type(exc).__name__
        log.warning("daily_inst_detail 缺口檢查略過：%s", type(exc).__name__)
        return out
    finally:
        conn.close()


def sync_daily_inst_detail_gap(
    db_path: str,
    *,
    fetch_chips_for_date: Any = None,
    session: Any = None,
    max_days: int = 3,
    timeout_s: float = 8.0,
) -> Dict[str, Any]:
    """把缺日的 daily_inst_detail 寫進指定庫。測試注入 fetch；正式路徑可選允許外網。"""
    report: Dict[str, Any] = {"ok": True, "wrote": 0, "days": [], "skipped": ""}
    gap = inspect_inst_detail_gap(db_path)
    report.update({k: gap.get(k) for k in ("quotes_max", "inst_max", "missing")})
    missing = list(gap.get("missing") or [])[: max(0, int(max_days))]
    if gap.get("skipped"):
        report["ok"] = False
        report["skipped"] = gap["skipped"]
        return report
    if not missing:
        report["skipped"] = "already_current"
        return report
    fetcher = fetch_chips_for_date
    if fetcher is None:
        report["ok"] = False
        report["skipped"] = "no_fetcher"
        log.warning("daily_inst_detail 缺 %s 但未提供 fetcher，不打外網", ",".join(missing))
        return report
    conn = _connect_rw(db_path)
    try:
        from chips import ensure_daily_inst_detail_table, upsert_daily_inst_detail

        ensure_daily_inst_detail_table(conn)
        started = datetime.now(timezone.utc)
        for day in missing:
            if (datetime.now(timezone.utc) - started).total_seconds() >= float(timeout_s):
                report["skipped"] = "timeout"
                break
            chips = fetcher(session, day) if session is not None else fetcher(day)
            if not chips:
                continue
            n = upsert_daily_inst_detail(conn, day, chips)
            report["wrote"] += int(n or 0)
            report["days"].append(day)
        conn.commit()
    except Exception as exc:
        report["ok"] = False
        report["skipped"] = type(exc).__name__
        log.warning("daily_inst_detail 補洞略過：%s", type(exc).__name__)
    finally:
        conn.close()
    return report


def sync_official_snapshots(db_path: str | None = None) -> Dict[str, Any]:
    """盤後：平行抓官方 JSON，寫估值／融資餘額／暫停當沖／ETF 前一日淨值與配息／加權量與開高低／產業名。"""
    path = ensure_schema(db_path)
    jobs = {
        "bwibbu": TWSE_BWIBBU,
        "tpex_pe": TPEX_PE,
        "margn": TWSE_MARGN,
        "tpex_margin": TPEX_MARGN,
        "twtb4u": TWSE_TWTB4U,
        "fmtqik": TWSE_FMTQIK,
        "mi5mins": TWSE_MI5MINS,
        "twse_co": TWSE_COMPANY,
        "tpex_co": TPEX_COMPANY,
    }
    fetched: Dict[str, Any] = {}
    errors: Dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=11) as pool:
        futs = {pool.submit(fetch_json, url): name for name, url in jobs.items()}
        futs[pool.submit(fetch_mis_etf_payload)] = "etf_nav"
        futs[pool.submit(fetch_etf_div_payload)] = "etf_div"
        for fut in as_completed(futs):
            name = futs[fut]
            try:
                fetched[name] = fut.result()
            except Exception as exc:
                errors[name] = str(exc)
                fetched[name] = {} if name in ("etf_nav", "etf_div") else []
                log.warning("官方快照 %s 失敗：%s", name, exc)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    fmt_rows = parse_fmtqik(fetched.get("fmtqik") or [])
    try:
        from trading_calendar import fuse_end_trading_date

        fuse_cap = str(fuse_end_trading_date() or "").replace("-", "")[:8]
    except Exception:
        fuse_cap = ""
    fmt_dates = {str(r.get("date") or "") for r in fmt_rows}
    if fuse_cap and fuse_cap not in fmt_dates:
        try:
            rwd_rows = fetch_fmtqik_rwd(fuse_cap)
            if rwd_rows:
                fmt_rows = merge_fmtqik_prefer_openapi(fmt_rows, rwd_rows)
                log.info(
                    "OpenAPI FMTQIK 尚未含 %s，已併入 rwd 月表 %s 日",
                    fuse_cap,
                    len(rwd_rows),
                )
        except Exception as exc:
            errors["fmtqik_rwd"] = str(exc)
            log.warning("rwd FMTQIK 補 %s 失敗：%s", fuse_cap, exc)
    fallback = max((r["date"] for r in fmt_rows), default="")
    if len(fallback) != 8:
        fallback = fuse_cap
    bwibbu_rows = parse_bwibbu(fetched.get("bwibbu") or [])
    tpex_pe_rows = parse_tpex_pe(fetched.get("tpex_pe") or [])
    bwibbu_dates = sorted({str(r.get("date") or "") for r in bwibbu_rows if r.get("date")})
    tpex_pe_dates = sorted({str(r.get("date") or "") for r in tpex_pe_rows if r.get("date")})
    val_n = mar_n = dt_n = nav_n = div_n = 0
    margin_target = fuse_cap or fallback
    margin_date = ""
    conn = _connect_rw(path)
    try:
        val_n += _upsert_valuation(conn, bwibbu_rows, now)
        val_n += _upsert_valuation(conn, tpex_pe_rows, now)
        twse_margin_rows = filter_stale_twse_margin(
            conn,
            parse_twse_margin(fetched.get("margn") or [], fallback_date=fallback),
            margin_target,
        )
        twse_target_n = sum(
            1 for r in twse_margin_rows
            if str(r.get("date") or "").replace("-", "")[:8] == str(margin_target or "")
        )
        if margin_target and twse_target_n <= 0:
            rwd_rows = fetch_twse_stock_margin_rwd(margin_target)
            if rwd_rows:
                twse_margin_rows = filter_stale_twse_margin(
                    conn, list(twse_margin_rows) + rwd_rows, margin_target
                )
        tpex_margin_rows = parse_tpex_margin(fetched.get("tpex_margin") or [])
        mar_n += _upsert_margin(conn, twse_margin_rows, now)
        mar_n += _upsert_margin(conn, tpex_margin_rows, now)
        dt_n += _upsert_daytrade(conn, parse_twtb4u(fetched.get("twtb4u") or []), now)
        nav_n += _upsert_etf_nav(conn, parse_mis_etf_nav(fetched.get("etf_nav") or {}), now)
        div_n += _upsert_etf_div(conn, parse_etf_div(fetched.get("etf_div") or {}), now)
        conn.commit()
        margin_date = _margin_date_from_conn(conn)
        try:
            row = conn.execute(
                "SELECT MAX(date) FROM daily_valuation"
            ).fetchone()
            val_max = str(row[0] or "") if row else ""
        except sqlite3.Error:
            val_max = ""
    finally:
        conn.close()
    margin_incomplete = bool(
        margin_target and (not margin_date or str(margin_date) < str(margin_target))
    )
    # 估值落後 fuse_end：記進 errors，呼叫端可重試；不准默默當成功新數
    if fuse_cap:
        tw_max = bwibbu_dates[-1] if bwibbu_dates else ""
        two_max = tpex_pe_dates[-1] if tpex_pe_dates else ""
        if two_max and two_max < fuse_cap:
            errors["valuation_tpex_lag"] = f"tpex_pe max={two_max} < fuse_end={fuse_cap}"
            log.warning("櫃買本益落後：%s", errors["valuation_tpex_lag"])
        if tw_max:
            try:
                from datetime import datetime as _dt
                from trading_calendar import last_open_calendar_day_on_or_before

                prev = (_dt.strptime(fuse_cap, "%Y%m%d") - timedelta(days=1)).strftime(
                    "%Y%m%d"
                )
                prev_open = last_open_calendar_day_on_or_before(prev)
            except Exception:
                prev_open = ""
            if tw_max < fuse_cap and (not prev_open or tw_max < prev_open):
                errors["valuation_twse_lag"] = (
                    f"bwibbu max={tw_max} < fuse_end={fuse_cap} (允許T-1={prev_open})"
                )
                log.warning("上市本益過舊：%s", errors["valuation_twse_lag"])
    else:
        val_max = bwibbu_dates[-1] if bwibbu_dates else (
            tpex_pe_dates[-1] if tpex_pe_dates else ""
        )

    if nav_n < 50:
        try:
            extra = fill_missing_etf_nav(path)
            nav_n += extra
        except Exception as exc:
            log.warning("e添富／櫃買淨值補抓略過：%s", exc)
            errors["etf_nav_web"] = str(exc)

    fmt_n = overlay_fmtqik(path, fmt_rows) if fmt_rows else 0
    ohlc_n = overlay_index_ohlc(path, parse_mi5mins_hist(fetched.get("mi5mins") or []))
    if fuse_cap:
        try:
            ensured = ensure_index_fmtqik_through(path, fuse_cap)
            if int(ensured.get("wrote") or 0) > 0:
                fmt_n += int(ensured["wrote"])
        except Exception as exc:
            errors["fmtqik_ensure"] = str(exc)
            log.warning("加權 fuse_end 補齊失敗：%s", exc)
    industry_pairs = parse_company_industry(fetched.get("twse_co") or [], source="twse")
    industry_pairs += parse_company_industry(fetched.get("tpex_co") or [], source="tpex")
    ind_n = overlay_industry(path, industry_pairs)

    mkt_mar_n = 0
    try:
        mkt_res = sync_market_margin_daily(path, ymd=fallback or fuse_cap)
        mkt_mar_n = int(mkt_res.get("wrote") or 0)
        for k, msg in (mkt_res.get("errors") or {}).items():
            errors[f"market_margin_{k}"] = msg
    except Exception as exc:
        errors["market_margin"] = str(exc)
        log.warning("大盤融資統計寫庫略過：%s", exc)

    fugle_rep: Dict[str, Any] = {}
    try:
        fugle_rep = sync_fugle_enrichment_batch(path)
        if fugle_rep.get("skipped"):
            log.info("官方快照附掛富果增量：%s", fugle_rep.get("skipped"))
    except Exception as exc:
        fugle_rep = {"ok": False, "skipped": type(exc).__name__}
        log.warning("官方快照附掛富果增量略過：%s", type(exc).__name__)

    inst_gap = inspect_inst_detail_gap(path)
    inst_heal: Dict[str, Any] = {"skipped": "pytest" if os.environ.get("PYTEST_CURRENT_TEST") else "no_fetcher"}
    if inst_gap.get("missing") and not os.environ.get("PYTEST_CURRENT_TEST"):
        try:
            import requests
            from chips import fetch_chips_for_date as _fetch_chips

            inst_heal = sync_daily_inst_detail_gap(
                path,
                fetch_chips_for_date=_fetch_chips,
                session=requests.Session(),
            )
        except Exception as exc:
            inst_heal = {"ok": False, "skipped": type(exc).__name__}
            log.warning("官方快照附掛法人明細補洞略過：%s", type(exc).__name__)

    return {
        "ok": not errors
        or val_n + mar_n + dt_n + fmt_n + ohlc_n + nav_n + div_n + mkt_mar_n > 0,
        "valuation": val_n,
        "valuation_max": val_max,
        "bwibbu_max": bwibbu_dates[-1] if bwibbu_dates else "",
        "tpex_pe_max": tpex_pe_dates[-1] if tpex_pe_dates else "",
        "fuse_cap": fuse_cap,
        "margin": mar_n,
        "margin_date": margin_date,
        "margin_incomplete": margin_incomplete,
        "market_margin": mkt_mar_n,
        "daytrade": dt_n,
        "etf_nav": nav_n,
        "etf_div": div_n,
        "fmtqik": fmt_n,
        "index_ohlc": ohlc_n,
        "industry": ind_n,
        "errors": errors,
        "fugle_enrichment": fugle_rep,
        "inst_detail_gap": inst_gap,
        "inst_detail_heal": inst_heal,
    }


def latest_valuation(stock_id: str, db_path: str | None = None) -> Optional[Dict[str, Any]]:
    path = db_path or get_db_path()
    ensure_schema(path)
    conn = _connect_rw(path)
    try:
        row = conn.execute(
            """
            SELECT date, pe, pb, dividend_yield, source
            FROM daily_valuation WHERE stock_id=? ORDER BY date DESC LIMIT 1
            """,
            (str(stock_id).strip(),),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return {"date": row[0], "pe": row[1], "pb": row[2], "dividend_yield": row[3], "source": row[4]}


def latest_margin(stock_id: str, db_path: str | None = None) -> Optional[Dict[str, Any]]:
    path = db_path or get_db_path()
    ensure_schema(path)
    conn = _connect_rw(path)
    try:
        row = conn.execute(
            """
            SELECT date, margin_bal, margin_limit, margin_util,
                   short_bal, short_limit, short_util, source
            FROM daily_margin WHERE stock_id=? ORDER BY date DESC LIMIT 1
            """,
            (str(stock_id).strip(),),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return {
        "date": row[0],
        "margin_bal": row[1],
        "margin_limit": row[2],
        "margin_util": row[3],
        "short_bal": row[4],
        "short_limit": row[5],
        "short_util": row[6],
        "source": row[7],
    }


def paused_daytrade_ids(db_path: str | None = None, as_of: str | None = None) -> set:
    """最新一日本官方標 Suspension=Y 的代號。表空就回空集合，不誤殺當沖桶。"""
    path = db_path or get_db_path()
    if not path or not os.path.isfile(path):
        return set()
    ensure_schema(path)
    conn = _connect_rw(path)
    try:
        if as_of:
            day = str(as_of).replace("-", "")[:8]
        else:
            row = conn.execute("SELECT MAX(date) FROM daytrade_status").fetchone()
            day = str(row[0] or "") if row else ""
        if len(day) != 8:
            return set()
        rows = conn.execute(
            "SELECT stock_id FROM daytrade_status WHERE date=? AND suspended=1",
            (day,),
        ).fetchall()
    except sqlite3.OperationalError:
        return set()
    finally:
        conn.close()
    return {str(r[0]) for r in rows}


def latest_etf_nav(stock_id: str, db_path: str | None = None, as_of: str | None = None) -> Optional[Dict[str, Any]]:
    path = db_path or get_db_path()
    if not path:
        return None
    cap = str(as_of or "").replace("-", "")[:8]
    try:
        conn = _connect_ro(path)
    except (FileNotFoundError, sqlite3.OperationalError, OSError):
        return None
    try:
        if len(cap) == 8:
            row = conn.execute(
                """
                SELECT date, nav, source
                FROM etf_nav_snapshot WHERE stock_id=? AND date<=?
                ORDER BY date DESC LIMIT 1
                """,
                (str(stock_id).strip(), cap),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT date, nav, source
                FROM etf_nav_snapshot WHERE stock_id=? ORDER BY date DESC LIMIT 1
                """,
                (str(stock_id).strip(),),
            ).fetchone()
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()
    if not row:
        return None
    return {"date": row[0], "nav": row[1], "source": row[2]}


def _quote_close_on(stock_id: str, date: str, db_path: str | None = None) -> Optional[float]:
    """折溢價只跟同一天官方收盤比；對不到就不上。"""
    path = db_path or get_db_path()
    if not path:
        return None
    try:
        conn = _connect_ro(path)
    except (FileNotFoundError, sqlite3.OperationalError, OSError):
        return None
    try:
        row = conn.execute(
            "SELECT close FROM daily_quotes WHERE stock_id=? AND date=? LIMIT 1",
            (str(stock_id).strip(), str(date).strip()),
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()
    if not row:
        return None
    try:
        close = float(row[0] or 0)
    except (TypeError, ValueError):
        return None
    return close if close > 0 else None


def etf_nav_plain_rows(stock_id: str, db_path: str | None = None) -> List[Tuple[str, str]]:
    """單位淨值＝前一營業日官方結算。折溢價＝該日收盤 vs 該日淨值。沒有真數不上。"""
    nav_row = latest_etf_nav(stock_id, db_path)
    if not nav_row:
        return []
    nav = nav_row.get("nav")
    date = str(nav_row.get("date") or "")
    try:
        nav_f = float(nav)
    except (TypeError, ValueError):
        return []
    if nav_f <= 0 or len(date) != 8:
        return []
    md = f"{date[4:6]}/{date[6:8]}"
    rows: List[Tuple[str, str]] = [("淨值", f"{nav_f:.2f}（{md}）")]
    close = _quote_close_on(stock_id, date, db_path)
    if close is not None:
        prem = (close - nav_f) / nav_f * 100.0
        rows.append(("折溢價", f"{prem:+.2f}%"))
    return rows


def etf_price_nav(
    stock_id: str,
    db_path: str | None = None,
    *,
    close: float | None = None,
    as_of: str | None = None,
    allow_refresh: bool = False,
) -> Optional[Dict[str, Any]]:
    """收盤旁用：已結算淨值＋相對畫面收盤的折溢價。不用盤中預估淨值。

    預設純唯讀。allow_refresh=True 才在缺列時走盤後寫入／HTTP（排程或明確呼叫端）。
    """
    nav_row = latest_etf_nav(stock_id, db_path, as_of=as_of)
    if not nav_row and allow_refresh:
        try:
            refresh_one_etf_nav(stock_id, db_path)
        except Exception as exc:
            log.warning("查股補昨淨值 %s 略過：%s", stock_id, exc)
        nav_row = latest_etf_nav(stock_id, db_path, as_of=as_of)
    if not nav_row:
        return None
    try:
        nav_f = float(nav_row.get("nav"))
    except (TypeError, ValueError):
        return None
    date = str(nav_row.get("date") or "")
    if nav_f <= 0 or len(date) != 8:
        return None
    px = None
    if close is not None:
        try:
            px = float(close)
        except (TypeError, ValueError):
            px = None
        if px is not None and px <= 0:
            px = None
    if px is None:
        px = _quote_close_on(stock_id, date, db_path)
    out: Dict[str, Any] = {"nav": nav_f, "date": date, "source": nav_row.get("source") or ""}
    if px is not None:
        out["close"] = px
        out["premium"] = (px - nav_f) / nav_f * 100.0
    return out


def _fmt_etf_div_amt(n: float) -> str:
    s = f"{float(n):.4f}".rstrip("0").rstrip(".")
    if "." not in s:
        return s + ".00"
    if len(s.split(".", 1)[1]) == 1:
        return s + "0"
    return s


def etf_div_cadence_label(ex_dates: Sequence[str]) -> str:
    """用官方除息日距：月配／季配／半年配。對不準就不上。"""
    uniq = sorted(
        {str(d or "").replace("-", "")[:8] for d in ex_dates if len(str(d or "").replace("-", "")[:8]) == 8}
    )
    if len(uniq) < 2:
        return ""
    gaps = []
    for a, b in zip(uniq, uniq[1:]):
        try:
            gaps.append((datetime.strptime(b, "%Y%m%d") - datetime.strptime(a, "%Y%m%d")).days)
        except ValueError:
            continue
    if not gaps:
        return ""
    med = sorted(gaps)[len(gaps) // 2]
    if 20 <= med <= 45:
        return "月配"
    if 70 <= med <= 110:
        return "季配"
    if 150 <= med <= 220:
        return "半年配"
    return ""


def etf_div_plain_rows(
    stock_id: str,
    db_path: str | None = None,
    *,
    today: str | None = None,
) -> List[Tuple[str, str]]:
    """第一次看：配息節奏、上次配、下次除息。金額只上已公告，不預估。"""
    path = db_path or get_db_path()
    sid = str(stock_id or "").strip()
    if not sid or not path:
        return []
    ensure_schema(path)
    day = str(today or "").replace("-", "")[:8]
    if len(day) != 8:
        try:
            from config import taipei_today_str

            day = taipei_today_str()
        except Exception:
            day = datetime.now().strftime("%Y%m%d")
    conn = _connect_rw(path)
    try:
        rows = conn.execute(
            """
            SELECT ex_date, amount FROM etf_div_event
            WHERE stock_id=? ORDER BY ex_date ASC
            """,
            (sid,),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()
    events = []
    for ex, amt in rows:
        ex_s = str(ex or "").replace("-", "")[:8]
        if len(ex_s) != 8:
            continue
        events.append({"ex_date": ex_s, "amount": amt})
    if not events:
        return []
    out: List[Tuple[str, str]] = []
    cadence = etf_div_cadence_label([e["ex_date"] for e in events])
    if cadence:
        out.append(("配息", cadence))
    past = [e for e in events if e["ex_date"] < day]
    nxt = [e for e in events if e["ex_date"] >= day]
    last = None
    for e in reversed(past):
        if e.get("amount") is not None:
            try:
                if float(e["amount"]) >= 0:
                    last = e
                    break
            except (TypeError, ValueError):
                continue
    if last:
        md = f"{last['ex_date'][4:6]}/{last['ex_date'][6:8]}"
        out.append(("上次配", f"{_fmt_etf_div_amt(float(last['amount']))}（{md}）"))
    if nxt:
        n = nxt[0]
        md = f"{n['ex_date'][4:6]}/{n['ex_date'][6:8]}"
        amt = n.get("amount")
        if amt is not None:
            try:
                out.append(("下次除息", f"{md} 配 {_fmt_etf_div_amt(float(amt))}"))
            except (TypeError, ValueError):
                out.append(("下次除息", md))
        else:
            out.append(("下次除息", md))
    return out


def valuation_plain_rows(
    stock_id: str,
    db_path: str | None = None,
    *,
    quote_as_of: str | None = None,
) -> List[Tuple[str, str]]:
    """介紹圖／查股：有官方數才上列。ETF 不上公司本益／股價淨值比。

    估值／資券日若落後收盤日，列尾標「（資料日 M/D）」，不准把昨官方當今日。
    """
    from universe import is_etf_asset

    rows: List[Tuple[str, str]] = []
    etf = is_etf_asset(stock_id=str(stock_id).strip())
    if etf:
        rows.extend(etf_nav_plain_rows(stock_id, db_path))
    quote = str(quote_as_of or "").replace("-", "")[:8]
    if len(quote) != 8:
        try:
            from quote_integrity import db_as_of_trading_date

            quote = str(db_as_of_trading_date(db_path or get_db_path()) or "").replace("-", "")[:8]
        except Exception:
            quote = ""

    def _lag_note(data_ymd: str) -> str:
        d = str(data_ymd or "").replace("-", "")[:8]
        if len(d) != 8 or len(quote) != 8 or d == quote:
            return ""
        return f"（資料日 {int(d[4:6])}/{int(d[6:8])}）"

    val = latest_valuation(stock_id, db_path)
    if val:
        bits = []
        if not etf:
            if val.get("pe") is not None:
                src = str(val.get("source") or "")
                if src == "twse_bwibbu":
                    pe_name = "證交所本益"
                elif src == "tpex_pe":
                    pe_name = "櫃買本益"
                else:
                    pe_name = "本益比"
                bits.append(f"{pe_name} {val['pe']:.2f}")
            if val.get("pb") is not None:
                bits.append(f"淨值 {val['pb']:.2f}")
        if val.get("dividend_yield") is not None:
            bits.append(f"殖利率 {val['dividend_yield']:.2f}%")
        if bits:
            note = _lag_note(str(val.get("date") or ""))
            rows.append(("估值", "　".join(bits) + note))
    mar = latest_margin(stock_id, db_path)
    if mar:
        mbits = []
        if mar.get("margin_bal") is not None:
            util = f"（{mar['margin_util']:.1f}%）" if mar.get("margin_util") is not None else ""
            mbits.append(f"融資 {int(mar['margin_bal']):,}張{util}")
        if mar.get("short_bal") is not None:
            util = f"（{mar['short_util']:.1f}%）" if mar.get("short_util") is not None else ""
            mbits.append(f"融券 {int(mar['short_bal']):,}張{util}")
        if mbits:
            note = _lag_note(str(mar.get("date") or ""))
            rows.append(("資券餘額", "　".join(mbits) + note))
    return rows


def drop_paused_daytrade(results: Dict[str, Any], db_path: str | None = None) -> Dict[str, Any]:
    banned = paused_daytrade_ids(db_path)
    if not banned:
        return results
    out = dict(results)
    items = out.get("day_trade")
    if isinstance(items, list):
        out["day_trade"] = [
            it for it in items
            if not (isinstance(it, dict) and str(it.get("stock_id") or it.get("code") or "") in banned)
        ]
    return out
