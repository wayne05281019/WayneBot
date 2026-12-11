"""
月營收 YoY/MoM 與季報毛利率：只吃證交所／櫃買官方 OpenAPI 最新一期快照。
歷史深度靠每次盤後寫入 SQLite 累積，不臆造公式、不抓第三方付費源。
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Sequence, Tuple

import requests

try:
    from config import get_db_path
except Exception:
    def get_db_path():
        return os.getenv("WAYNE_DB_PATH") or os.getenv("DB_PATH") or "data/wayne_market.db"

logger = logging.getLogger("WayneBot.Fundamentals")

# 不准帶 br：證交所 OpenAPI 回 brotli 時 urllib3/brotli 會解碼炸掉，
# 上市月營收整批寫不進庫，介紹卡近窗就少掉最新月（例：2383 十月）。
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept-Encoding": "gzip, deflate",
}

TWSE_MONTHLY = "https://openapi.twse.com.tw/v1/opendata/t187ap05_L"
TPEX_MONTHLY = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O"
TPEX_EMERGING_MONTHLY = "https://www.tpex.org.tw/openapi/v1/t187ap05_R"
TWSE_INCOME = "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci"
TPEX_INCOME = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap06_O_ci"
# 公開資訊觀測站「已公告」月營收彙總（無驗證碼）。OpenAPI 月營收是全市場同一期，
# 10 號前仍停在上上月時，先公告的公司（例如緯穎 8 月）只出現在這份表。
# 興櫃月營收：櫃買 OpenAPI t187ap05_R（免驗證碼快照）＋ NAS `/rotc/` 彙總表補歷史（rot／emg 404）。
# 上市櫃季報／月營收：OpenAPI 只有最新一期；歷史走 mopsov ajax_t163sb04（sii／otc）
# ＋ NAS 月營收彙總回補。興櫃季報：無 OpenAPI；ajax_t163sb04 TYPEK=rotc（多半半年／全年）。

# 個股驗證碼頁不抓。
MOPS_NAS_MONTHLY = "https://mopsov.twse.com.tw/nas/t21/{ex}/t21sc03_{roc}_{month}_{kind}.html"
MOPS_INCOME_AJAX = "https://mopsov.twse.com.tw/mops/web/ajax_t163sb04"


def _num(val) -> float:
    s = str(val if val is not None else "").replace(",", "").replace("%", "").replace("＋", "+").strip()
    if s in ("", "-", "--", "－", "N/A", "null", "None"):
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def roc_period_to_yyyymm(raw: str) -> str:
    """11507 → 202607；民國年資料年月。"""
    s = str(raw or "").strip()
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) == 5:
        return f"{int(digits[:3]) + 1911}{digits[3:]}"
    if len(digits) == 6 and int(digits[:3]) < 200:
        return f"{int(digits[:3]) + 1911}{digits[3:]}"
    return digits[-6:] if len(digits) >= 6 else digits


def roc_year_to_ad(raw: str) -> int:
    n = int(_num(raw))
    return n + 1911 if n < 1911 else n


def ensure_fundamentals_tables(db_path: str) -> None:
    parent = os.path.dirname(db_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS monthly_revenue (
            stock_id TEXT NOT NULL,
            yyyymm TEXT NOT NULL,
            stock_name TEXT DEFAULT '',
            market TEXT DEFAULT '',
            industry TEXT DEFAULT '',
            revenue REAL DEFAULT 0,
            revenue_prev_month REAL DEFAULT 0,
            revenue_prev_year REAL DEFAULT 0,
            mom_pct REAL DEFAULT 0,
            yoy_pct REAL DEFAULT 0,
            ytd_revenue REAL DEFAULT 0,
            ytd_prev_year REAL DEFAULT 0,
            ytd_yoy_pct REAL DEFAULT 0,
            published_roc TEXT DEFAULT '',
            updated_at TEXT DEFAULT '',
            PRIMARY KEY (stock_id, yyyymm)
        );
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS quarterly_income (
            stock_id TEXT NOT NULL,
            year INTEGER NOT NULL,
            season INTEGER NOT NULL,
            stock_name TEXT DEFAULT '',
            market TEXT DEFAULT '',
            revenue REAL DEFAULT 0,
            cogs REAL DEFAULT 0,
            gross_profit REAL DEFAULT 0,
            gross_margin_pct REAL DEFAULT 0,
            operating_income REAL DEFAULT 0,
            non_operating REAL,
            net_income REAL DEFAULT 0,
            eps REAL DEFAULT 0,
            published_roc TEXT DEFAULT '',
            updated_at TEXT DEFAULT '',
            PRIMARY KEY (stock_id, year, season)
        );
        """
    )
    # 舊庫補營業外（官方綜合損益欄）；無真數保持 NULL，不准填 0 假成無業外
    cols = {str(r[1]) for r in cur.execute("PRAGMA table_info(quarterly_income)")}
    if "non_operating" not in cols:
        cur.execute("ALTER TABLE quarterly_income ADD COLUMN non_operating REAL")
    conn.commit()
    conn.close()


def _get(url: str) -> list:
    last = None
    for i in range(3):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=40)
            resp.raise_for_status()
            data = resp.json()
            return data if isinstance(data, list) else []
        except Exception as e:
            last = e
            time.sleep(1.2 * (i + 1))
    raise last


def _get_bytes(url: str) -> bytes:
    last = None
    for i in range(3):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=40)
            if getattr(resp, "status_code", 0) == 404:
                return b""
            resp.raise_for_status()
            return resp.content or b""
        except Exception as e:
            last = e
            time.sleep(1.2 * (i + 1))
    raise last


def _decode_mops_html(raw: bytes) -> str:
    for enc in ("cp950", "big5", "utf-8"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("cp950", "replace")


def previous_calendar_yyyymm(today_ymd: str = "") -> str:
    raw = str(today_ymd or "").replace("-", "")[:8]
    if len(raw) == 8 and raw.isdigit():
        y, m = int(raw[:4]), int(raw[4:6])
    else:
        from datetime import datetime

        now = datetime.now()
        y, m = now.year, now.month
    m -= 1
    if m <= 0:
        m = 12
        y -= 1
    return f"{y:04d}{m:02d}"


def mops_monthly_urls(yyyymm: str) -> List[Tuple[str, str]]:
    """上市／上櫃 × 本國／外國；興櫃走 rotc。kind 0=本國、1=外國（KY）。"""
    s = str(yyyymm or "").replace("-", "")[:6]
    if len(s) != 6 or not s.isdigit():
        return []
    roc = int(s[:4]) - 1911
    month = int(s[4:6])
    if roc < 1 or month < 1 or month > 12:
        return []
    out: List[Tuple[str, str]] = []
    for ex, market in (("sii", "TW"), ("otc", "TWO")):
        for kind in (0, 1):
            out.append(
                (
                    MOPS_NAS_MONTHLY.format(ex=ex, roc=roc, month=month, kind=kind),
                    market,
                )
            )
    # 興櫃：只認 rotc（rot／emg 404）；本國＋外國 KY
    for kind in (0, 1):
        out.append(
            (
                MOPS_NAS_MONTHLY.format(ex="rotc", roc=roc, month=month, kind=kind),
                "EM",
            )
        )
    return out


def _shift_yyyymm(yyyymm: str, months_back: int) -> str:
    s = str(yyyymm or "").replace("-", "")[:6]
    if len(s) != 6 or not s.isdigit():
        return ""
    y, m = int(s[:4]), int(s[4:6])
    m -= int(months_back)
    while m <= 0:
        m += 12
        y -= 1
    return f"{y:04d}{m:02d}"


def mops_emerging_monthly_urls(yyyymm: str) -> List[Tuple[str, str]]:
    """只興櫃 rotc 月營收彙總 URL（本國＋KY）。"""
    return [(u, m) for u, m in mops_monthly_urls(yyyymm) if m == "EM"]


class _T21sc03Parser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows: List[Tuple[str, List[str]]] = []
        self.industry = ""
        self._tr: Optional[List[str]] = None
        self._cell: Optional[List[str]] = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._tr = []
        elif tag in ("td", "th") and self._tr is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._tr is not None and self._cell is not None:
            text = "".join(self._cell).strip()
            self._tr.append(text)
            if tag == "th" and text.startswith("產業別："):
                self.industry = text.split("：", 1)[-1].strip()
            self._cell = None
        elif tag == "tr" and self._tr is not None:
            cells = self._tr
            self._tr = None
            if (
                cells
                and cells[0].isdigit()
                and len(cells[0]) in (4, 5, 6)
                and len(cells) >= 10
            ):
                self.rows.append((self.industry, cells))

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def parse_t21sc03_html(html: str, yyyymm: str, market: str) -> List[Dict[str, Any]]:
    """公開資訊觀測站已公告月營收彙總表。金額單位千元，與 OpenAPI 相同。"""
    yyyymm = str(yyyymm or "").replace("-", "")[:6]
    if len(yyyymm) != 6:
        return []
    parser = _T21sc03Parser()
    parser.feed(html or "")
    out: List[Dict[str, Any]] = []
    for industry, cells in parser.rows:
        sid = cells[0]
        if sid in ("合計",):
            continue
        out.append(
            {
                "stock_id": sid,
                "yyyymm": yyyymm,
                "stock_name": cells[1],
                "market": market,
                "industry": industry,
                "revenue": _num(cells[2]),
                "revenue_prev_month": _num(cells[3]),
                "revenue_prev_year": _num(cells[4]),
                "mom_pct": _num(cells[5]),
                "yoy_pct": _num(cells[6]),
                "ytd_revenue": _num(cells[7]),
                "ytd_prev_year": _num(cells[8]),
                "ytd_yoy_pct": _num(cells[9]),
                "published_roc": "",
            }
        )
    return out


def fetch_mops_monthly_filings(yyyymm: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    rows: List[Dict[str, Any]] = []
    errors: List[str] = []
    for url, market in mops_monthly_urls(yyyymm):
        try:
            html = _decode_mops_html(_get_bytes(url))
            if not html.strip():
                continue
            parsed = parse_t21sc03_html(html, yyyymm, market)
            rows.extend(parsed)
            logger.info("MOPS 月營收 %s %s 解析 %s 筆", yyyymm, market, len(parsed))
        except Exception as e:
            msg = f"mops {yyyymm} {market}: {e}"
            errors.append(msg)
            logger.warning(msg)
    return rows, errors


def fetch_mops_emerging_monthly_history(
    latest_yyyymm: str,
    *,
    months: int = 12,
    only_yyyymm: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """興櫃月營收歷史：NAS rotc 往回補（OpenAPI 只有最新一期快照）。"""
    rows: List[Dict[str, Any]] = []
    errors: List[str] = []
    if only_yyyymm is not None:
        targets = [str(x).replace("-", "")[:6] for x in only_yyyymm if str(x).replace("-", "")[:6].isdigit()]
    else:
        n = max(1, min(int(months or 1), 24))
        targets = []
        for i in range(n):
            yyyymm = _shift_yyyymm(latest_yyyymm, i)
            if yyyymm:
                targets.append(yyyymm)
    for yyyymm in targets:
        for url, market in mops_emerging_monthly_urls(yyyymm):
            try:
                html = _decode_mops_html(_get_bytes(url))
                if not html.strip():
                    continue
                parsed = parse_t21sc03_html(html, yyyymm, market)
                rows.extend(parsed)
                logger.info("MOPS 興櫃月營收 %s 解析 %s 筆", yyyymm, len(parsed))
            except Exception as e:
                msg = f"mops EM {yyyymm}: {e}"
                errors.append(msg)
                logger.warning(msg)
            time.sleep(0.35)
    return rows, errors


def emerging_monthly_gap_months(
    conn: sqlite3.Connection,
    latest_yyyymm: str,
    *,
    months: int = 12,
    min_rows: int = 30,
) -> List[str]:
    """庫裡興櫃月營收筆數不足的年月（略過本檔期：已由 mops_monthly_urls 抓過）。"""
    out: List[str] = []
    n = max(1, min(int(months or 1), 24))
    for i in range(1, n):  # 從上上月起；本檔期已含在 fetch_mops_monthly_filings
        yyyymm = _shift_yyyymm(latest_yyyymm, i)
        if not yyyymm:
            continue
        cnt = conn.execute(
            "SELECT COUNT(*) FROM monthly_revenue WHERE market=? AND yyyymm=?",
            ("EM", yyyymm),
        ).fetchone()[0]
        if int(cnt or 0) < int(min_rows):
            out.append(yyyymm)
    return out


def _post_form(url: str, form: Dict[str, str]) -> bytes:
    last = None
    for i in range(3):
        try:
            resp = requests.post(
                url,
                data=form,
                headers={
                    **HEADERS,
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                timeout=60,
            )
            resp.raise_for_status()
            return resp.content or b""
        except Exception as e:
            last = e
            time.sleep(1.2 * (i + 1))
    raise last


class _MopsIncomeTableParser(HTMLParser):
    """ajax_t163sb04 綜合損益表：多種行業表頭共用同一頁。"""

    def __init__(self):
        super().__init__()
        self.tables: List[Dict[str, Any]] = []
        self._headers: Optional[List[str]] = None
        self._rows: Optional[List[List[str]]] = None
        self._tr: Optional[List[str]] = None
        self._cell: Optional[List[str]] = None
        self._in_table = False

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._in_table = True
            self._headers = None
            self._rows = []
        elif not self._in_table:
            return
        elif tag == "tr":
            self._tr = []
        elif tag in ("td", "th") and self._tr is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag == "table" and self._in_table:
            if self._headers and self._rows is not None:
                self.tables.append({"headers": self._headers, "rows": self._rows})
            self._in_table = False
            self._headers = None
            self._rows = None
            self._tr = None
            self._cell = None
            return
        if not self._in_table:
            return
        if tag in ("td", "th") and self._tr is not None and self._cell is not None:
            text = "".join(self._cell).strip()
            text = " ".join(text.split())
            self._tr.append(text)
            self._cell = None
        elif tag == "tr" and self._tr is not None:
            cells = self._tr
            self._tr = None
            if not cells:
                return
            if cells[0] == "公司代號":
                self._headers = cells
                self._rows = []
            elif (
                self._headers
                and self._rows is not None
                and cells[0].isdigit()
                and len(cells[0]) in (4, 5, 6)
            ):
                self._rows.append(cells)

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def _pick_cell(row: Dict[str, str], *names: str) -> str:
    for name in names:
        if name in row and str(row[name]).strip() not in ("", "-", "--", "－"):
            return row[name]
    for name in names:
        if name in row:
            return row[name]
    return ""


def parse_mops_income_html(
    html: str,
    *,
    year: int,
    season: int,
    market: str,
) -> List[Dict[str, Any]]:
    """公開資訊觀測站綜合損益彙總（ajax_t163sb04）。金額千元；EPS 元。"""
    if year < 1990 or season not in (1, 2, 3, 4):
        return []
    parser = _MopsIncomeTableParser()
    parser.feed(html or "")
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for table in parser.tables:
        headers = table.get("headers") or []
        if not headers or headers[0] != "公司代號":
            continue
        for cells in table.get("rows") or []:
            if len(cells) < 3:
                continue
            row = {
                headers[i]: cells[i]
                for i in range(min(len(headers), len(cells)))
            }
            sid = str(row.get("公司代號") or "").strip()
            if not sid or sid in seen:
                continue
            # 一般業：營業收入＋毛利；證券／金控等：收益／利息淨收益，無毛利也收 EPS
            revenue = _num(
                _pick_cell(row, "營業收入", "收益", "利息淨收益")
            )
            gp_raw = _pick_cell(row, "營業毛利（毛損）淨額", "營業毛利（毛損）")
            gp = _num(gp_raw) if gp_raw else 0.0
            has_gross = bool(gp_raw)
            op = _num(
                _pick_cell(row, "營業利益（損失）", "營業利益")
            )
            net = _num(
                _pick_cell(
                    row,
                    "本期淨利（淨損）",
                    "本期稅後淨利（淨損）",
                    "淨利（淨損）歸屬於母公司業主",
                    "淨利（損）歸屬於母公司業主",
                    "繼續營業單位本期淨利（淨損）",
                    "繼續營業單位本期稅後淨利（淨損）",
                )
            )
            eps = _num(_pick_cell(row, "基本每股盈餘（元）"))
            # 整列空數＝沒申報，跳過
            if revenue == 0 and gp == 0 and op == 0 and net == 0 and eps == 0:
                # 允許營收為 0 但有費用／虧損（生技常態）：看營業利益或淨利或 EPS 有非零
                if not any(
                    str(row.get(k) or "").strip() not in ("", "-", "--", "－")
                    for k in (
                        "營業利益（損失）",
                        "營業利益",
                        "本期淨利（淨損）",
                        "基本每股盈餘（元）",
                    )
                    if k in row
                ):
                    continue
            margin = round(gp / revenue * 100.0, 2) if has_gross and revenue else 0.0
            non_op_raw = _pick_cell(row, "營業外收入及支出")
            non_op = _num(non_op_raw) if non_op_raw not in ("", None) else None
            if non_op_raw in ("", None) or str(non_op_raw).strip() in ("", "-", "--", "－"):
                non_op = None
            seen.add(sid)
            out.append(
                {
                    "stock_id": sid,
                    "year": int(year),
                    "season": int(season),
                    "stock_name": str(row.get("公司名稱") or sid).strip(),
                    "market": market,
                    "revenue": revenue,
                    "cogs": _num(_pick_cell(row, "營業成本")) if "營業成本" in row else 0.0,
                    "gross_profit": gp if has_gross else 0.0,
                    "gross_margin_pct": margin,
                    "operating_income": op,
                    "non_operating": non_op,
                    "net_income": net,
                    "eps": eps,
                    "published_roc": "",
                }
            )
    return out


def emerging_income_seasons(today_ymd: str = "") -> List[Tuple[int, int]]:
    """興櫃綜合損益要抓的（年, 季）。一般業多半只申報 02／04；仍附帶試 01／03。"""
    raw = str(today_ymd or "").replace("-", "")[:8]
    if len(raw) == 8 and raw.isdigit():
        y, m = int(raw[:4]), int(raw[4:6])
    else:
        from datetime import datetime

        now = datetime.now()
        y, m = now.year, now.month
    # 申報粗門檻（月）：Q1≥5、Q2≥8、Q3≥11、Q4 要隔年（當前年永不抓 Q4）
    min_month = {1: 5, 2: 8, 3: 11, 4: 13}
    out: List[Tuple[int, int]] = []
    for year in (y, y - 1, y - 2, y - 3):
        for season in (4, 2, 3, 1):
            if year == y and m < min_month[season]:
                continue
            out.append((year, season))
            if len(out) >= 8:
                return out
    return out


def emerging_income_gap_seasons(
    conn: sqlite3.Connection,
    seasons: Optional[List[Tuple[int, int]]] = None,
    *,
    min_rows: int = 30,
) -> List[Tuple[int, int]]:
    need: List[Tuple[int, int]] = []
    for year, season in seasons or emerging_income_seasons():
        cnt = conn.execute(
            "SELECT COUNT(*) FROM quarterly_income WHERE market=? AND year=? AND season=?",
            ("EM", int(year), int(season)),
        ).fetchone()[0]
        if int(cnt or 0) < int(min_rows):
            need.append((int(year), int(season)))
    return need


def fetch_mops_emerging_income(
    seasons: Optional[List[Tuple[int, int]]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """興櫃綜合損益：ajax_t163sb04 TYPEK=rotc（免驗證碼）。"""
    rows: List[Dict[str, Any]] = []
    errors: List[str] = []
    for year, season in seasons or emerging_income_seasons():
        roc_year = year - 1911
        form = {
            "encodeURIComponent": "1",
            "step": "1",
            "firstin": "1",
            "off": "1",
            "isQuery": "Y",
            "TYPEK": "rotc",
            "year": str(roc_year),
            "season": f"{int(season):02d}",
        }
        try:
            html = _decode_mops_html(_post_form(MOPS_INCOME_AJAX, form))
            if not html.strip() or "查無資料" in html:
                logger.info("MOPS 興櫃季報 %sQ%s 無資料", year, season)
                continue
            parsed = parse_mops_income_html(html, year=year, season=season, market="EM")
            rows.extend(parsed)
            logger.info("MOPS 興櫃季報 %sQ%s 解析 %s 筆", year, season, len(parsed))
        except Exception as e:
            msg = f"mops income EM {year}Q{season}: {e}"
            errors.append(msg)
            logger.warning(msg)
        time.sleep(0.45)
    return rows, errors


def listed_income_seasons(today_ymd: str = "", *, n: int = 12) -> List[Tuple[int, int]]:
    """上市櫃綜合損益要回補的（年, 季）。價值三圖窗 8 季＋YoY 需再往前。"""
    raw = str(today_ymd or "").replace("-", "")[:8]
    if len(raw) == 8 and raw.isdigit():
        y, m = int(raw[:4]), int(raw[4:6])
    else:
        from datetime import datetime

        now = datetime.now()
        y, m = now.year, now.month
    # 粗門檻：Q1≥5、Q2≥8、Q3≥11、Q4 隔年才齊
    min_month = {1: 5, 2: 8, 3: 11, 4: 13}
    out: List[Tuple[int, int]] = []
    for year in range(y, y - 6, -1):
        for season in (4, 3, 2, 1):
            if year == y and m < min_month[season]:
                continue
            out.append((year, season))
            if len(out) >= max(1, min(int(n or 1), 16)):
                return out
    return out


def listed_income_gap_seasons(
    conn: sqlite3.Connection,
    seasons: Optional[List[Tuple[int, int]]] = None,
    *,
    min_rows_tw: int = 400,
    min_rows_two: int = 300,
) -> List[Tuple[int, int]]:
    """上市／櫃買任一市場筆數不足的季 → 要抓。"""
    need: List[Tuple[int, int]] = []
    for year, season in seasons or listed_income_seasons():
        tw = conn.execute(
            "SELECT COUNT(*) FROM quarterly_income WHERE market=? AND year=? AND season=?",
            ("TW", int(year), int(season)),
        ).fetchone()[0]
        two = conn.execute(
            "SELECT COUNT(*) FROM quarterly_income WHERE market=? AND year=? AND season=?",
            ("TWO", int(year), int(season)),
        ).fetchone()[0]
        if int(tw or 0) < int(min_rows_tw) or int(two or 0) < int(min_rows_two):
            need.append((int(year), int(season)))
    return need


def fetch_mops_listed_income(
    seasons: Optional[List[Tuple[int, int]]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """上市／櫃買綜合損益歷史：ajax_t163sb04 TYPEK=sii／otc（OpenAPI 只有最新一期）。"""
    rows: List[Dict[str, Any]] = []
    errors: List[str] = []
    for year, season in seasons or listed_income_seasons():
        roc_year = year - 1911
        for typek, market in (("sii", "TW"), ("otc", "TWO")):
            form = {
                "encodeURIComponent": "1",
                "step": "1",
                "firstin": "1",
                "off": "1",
                "isQuery": "Y",
                "TYPEK": typek,
                "year": str(roc_year),
                "season": f"{int(season):02d}",
            }
            try:
                html = _decode_mops_html(_post_form(MOPS_INCOME_AJAX, form))
                if not html.strip() or "查無資料" in html:
                    logger.info("MOPS %s 季報 %sQ%s 無資料", market, year, season)
                    continue
                parsed = parse_mops_income_html(
                    html, year=year, season=season, market=market
                )
                rows.extend(parsed)
                logger.info(
                    "MOPS %s 季報 %sQ%s 解析 %s 筆", market, year, season, len(parsed)
                )
            except Exception as e:
                msg = f"mops income {market} {year}Q{season}: {e}"
                errors.append(msg)
                logger.warning(msg)
            time.sleep(0.45)
    return rows, errors


def mops_listed_monthly_urls(yyyymm: str) -> List[Tuple[str, str]]:
    """只上市／上櫃 NAS 月營收（不含興櫃）。"""
    return [(u, m) for u, m in mops_monthly_urls(yyyymm) if m in ("TW", "TWO")]


def listed_monthly_gap_months(
    conn: sqlite3.Connection,
    latest_yyyymm: str,
    *,
    months: int = 14,
    min_rows_tw: int = 800,
    min_rows_two: int = 600,
) -> List[str]:
    """庫裡上市／櫃買月營收筆數不足的年月（略過本檔期）。"""
    out: List[str] = []
    n = max(1, min(int(months or 1), 24))
    for i in range(1, n):
        yyyymm = _shift_yyyymm(latest_yyyymm, i)
        if not yyyymm:
            continue
        tw = conn.execute(
            "SELECT COUNT(*) FROM monthly_revenue WHERE market=? AND yyyymm=?",
            ("TW", yyyymm),
        ).fetchone()[0]
        two = conn.execute(
            "SELECT COUNT(*) FROM monthly_revenue WHERE market=? AND yyyymm=?",
            ("TWO", yyyymm),
        ).fetchone()[0]
        if int(tw or 0) < int(min_rows_tw) or int(two or 0) < int(min_rows_two):
            out.append(yyyymm)
    return out


def fetch_mops_listed_monthly_history(
    latest_yyyymm: str,
    *,
    months: int = 14,
    only_yyyymm: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """上市／櫃買月營收歷史：NAS sii／otc 往回補（OpenAPI 只有最新一期）。"""
    rows: List[Dict[str, Any]] = []
    errors: List[str] = []
    if only_yyyymm is not None:
        targets = [
            str(x).replace("-", "")[:6]
            for x in only_yyyymm
            if str(x).replace("-", "")[:6].isdigit()
        ]
    else:
        n = max(1, min(int(months or 1), 24))
        targets = []
        for i in range(n):
            yyyymm = _shift_yyyymm(latest_yyyymm, i)
            if yyyymm:
                targets.append(yyyymm)
    for yyyymm in targets:
        for url, market in mops_listed_monthly_urls(yyyymm):
            try:
                html = _decode_mops_html(_get_bytes(url))
                if not html.strip():
                    continue
                parsed = parse_t21sc03_html(html, yyyymm, market)
                rows.extend(parsed)
                logger.info(
                    "MOPS 上市櫃月營收 %s %s 解析 %s 筆", yyyymm, market, len(parsed)
                )
            except Exception as e:
                msg = f"mops listed {yyyymm} {market}: {e}"
                errors.append(msg)
                logger.warning(msg)
            time.sleep(0.35)
    return rows, errors


def parse_monthly_row(item: dict, market: str) -> Optional[Dict[str, Any]]:
    sid = str(item.get("公司代號") or item.get("SecuritiesCompanyCode") or "").strip()
    if not sid:
        return None
    yyyymm = roc_period_to_yyyymm(item.get("資料年月") or "")
    if len(yyyymm) != 6:
        return None
    return {
        "stock_id": sid,
        "yyyymm": yyyymm,
        "stock_name": str(item.get("公司名稱") or item.get("CompanyName") or sid).strip(),
        "market": market,
        "industry": str(item.get("產業別") or "").strip(),
        "revenue": _num(item.get("營業收入-當月營收")),
        "revenue_prev_month": _num(item.get("營業收入-上月營收")),
        "revenue_prev_year": _num(item.get("營業收入-去年當月營收")),
        "mom_pct": _num(item.get("營業收入-上月比較增減(%)")),
        "yoy_pct": _num(item.get("營業收入-去年同月增減(%)")),
        "ytd_revenue": _num(item.get("累計營業收入-當月累計營收")),
        "ytd_prev_year": _num(item.get("累計營業收入-去年累計營收")),
        "ytd_yoy_pct": _num(item.get("累計營業收入-前期比較增減(%)")),
        "published_roc": str(item.get("出表日期") or "").strip(),
    }


def parse_income_row(item: dict, market: str) -> Optional[Dict[str, Any]]:
    sid = str(item.get("公司代號") or item.get("SecuritiesCompanyCode") or "").strip()
    if not sid:
        return None
    year = roc_year_to_ad(item.get("年度") or item.get("Year") or 0)
    season = int(_num(item.get("季別") or item.get("Season") or 0))
    if year < 1990 or season not in (1, 2, 3, 4):
        return None
    revenue = _num(item.get("營業收入"))
    gp = _num(item.get("營業毛利（毛損）淨額") or item.get("營業毛利（毛損）"))
    margin = round(gp / revenue * 100.0, 2) if revenue else 0.0
    non_raw = item.get("營業外收入及支出")
    non_s = str(non_raw if non_raw is not None else "").strip()
    non_operating = None if non_s in ("", "-", "--", "－") else _num(non_raw)
    return {
        "stock_id": sid,
        "year": year,
        "season": season,
        "stock_name": str(item.get("公司名稱") or item.get("CompanyName") or sid).strip(),
        "market": market,
        "revenue": revenue,
        "cogs": _num(item.get("營業成本")),
        "gross_profit": gp,
        "gross_margin_pct": margin,
        "operating_income": _num(item.get("營業利益（損失）")),
        "non_operating": non_operating,
        "net_income": _num(item.get("本期淨利（淨損）") or item.get("淨利（淨損）歸屬於母公司業主")),
        "eps": _num(item.get("基本每股盈餘（元）")),
        "published_roc": str(item.get("出表日期") or item.get("Date") or "").strip(),
    }


def _upsert_monthly(conn: sqlite3.Connection, rows: List[Dict[str, Any]]) -> int:
    from datetime import datetime

    now = datetime.now().isoformat(timespec="seconds")
    cur = conn.cursor()
    n = 0
    for r in rows:
        cur.execute(
            """
            INSERT INTO monthly_revenue (
                stock_id, yyyymm, stock_name, market, industry, revenue, revenue_prev_month,
                revenue_prev_year, mom_pct, yoy_pct, ytd_revenue, ytd_prev_year, ytd_yoy_pct,
                published_roc, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(stock_id, yyyymm) DO UPDATE SET
                stock_name=excluded.stock_name, market=excluded.market,
                industry=CASE WHEN excluded.industry!='' THEN excluded.industry ELSE monthly_revenue.industry END,
                revenue=excluded.revenue, revenue_prev_month=excluded.revenue_prev_month,
                revenue_prev_year=excluded.revenue_prev_year, mom_pct=excluded.mom_pct,
                yoy_pct=excluded.yoy_pct, ytd_revenue=excluded.ytd_revenue,
                ytd_prev_year=excluded.ytd_prev_year, ytd_yoy_pct=excluded.ytd_yoy_pct,
                published_roc=excluded.published_roc, updated_at=excluded.updated_at;
            """,
            (
                r["stock_id"], r["yyyymm"], r["stock_name"], r["market"], r["industry"],
                r["revenue"], r["revenue_prev_month"], r["revenue_prev_year"], r["mom_pct"],
                r["yoy_pct"], r["ytd_revenue"], r["ytd_prev_year"], r["ytd_yoy_pct"],
                r["published_roc"], now,
            ),
        )
        n += 1
    return n


def _upsert_income(conn: sqlite3.Connection, rows: List[Dict[str, Any]]) -> int:
    from datetime import datetime

    now = datetime.now().isoformat(timespec="seconds")
    cur = conn.cursor()
    n = 0
    for r in rows:
        cur.execute(
            """
            INSERT INTO quarterly_income (
                stock_id, year, season, stock_name, market, revenue, cogs, gross_profit,
                gross_margin_pct, operating_income, non_operating, net_income, eps,
                published_roc, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(stock_id, year, season) DO UPDATE SET
                stock_name=excluded.stock_name, market=excluded.market, revenue=excluded.revenue,
                cogs=excluded.cogs, gross_profit=excluded.gross_profit,
                gross_margin_pct=excluded.gross_margin_pct, operating_income=excluded.operating_income,
                -- 官方業外有真數才覆寫；NULL／缺欄不准蓋掉已有列（否則 Q2／Q3 業外變 —）
                non_operating=COALESCE(excluded.non_operating, quarterly_income.non_operating),
                net_income=excluded.net_income, eps=excluded.eps,
                published_roc=excluded.published_roc, updated_at=excluded.updated_at;
            """,
            (
                r["stock_id"], r["year"], r["season"], r["stock_name"], r["market"],
                r["revenue"], r["cogs"], r["gross_profit"], r["gross_margin_pct"],
                r["operating_income"], r.get("non_operating"), r["net_income"], r["eps"],
                r["published_roc"], now,
            ),
        )
        n += 1
    return n


def sync_fundamentals(db_path: str = None) -> Dict[str, Any]:
    path = db_path or get_db_path()
    ensure_fundamentals_tables(path)
    monthly_rows: List[Dict[str, Any]] = []
    income_rows: List[Dict[str, Any]] = []
    errors: List[str] = []

    for url, market, kind in (
        (TWSE_MONTHLY, "TW", "monthly"),
        (TPEX_MONTHLY, "TWO", "monthly"),
        (TPEX_EMERGING_MONTHLY, "EM", "monthly"),
        (TWSE_INCOME, "TW", "income"),
        (TPEX_INCOME, "TWO", "income"),
    ):
        try:
            payload = _get(url)
            if kind == "monthly":
                monthly_rows.extend([p for p in (parse_monthly_row(x, market) for x in payload) if p])
            else:
                income_rows.extend([p for p in (parse_income_row(x, market) for x in payload) if p])
            logger.info("%s %s 解析 %s 筆", market, kind, len(payload))
        except Exception as e:
            msg = f"{market}/{kind}: {e}"
            errors.append(msg)
            logger.warning(msg)

    conn = sqlite3.connect(path)
    m_n = _upsert_monthly(conn, monthly_rows)
    i_n = _upsert_income(conn, income_rows)
    conn.commit()
    filing_month = previous_calendar_yyyymm()
    mops_n = 0
    try:
        mops_rows, mops_err = fetch_mops_monthly_filings(filing_month)
        errors.extend(mops_err)
        if mops_rows:
            mops_n = _upsert_monthly(conn, mops_rows)
            conn.commit()
            monthly_rows.extend(mops_rows)
            logger.info("已公告月營收 %s 寫入 %s 筆（OpenAPI 尚未換期也要每天對）", filing_month, mops_n)
    except Exception as e:
        msg = f"mops {filing_month}: {e}"
        errors.append(msg)
        logger.warning(msg)
    em_hist_n = 0
    try:
        # 興櫃 OpenAPI 只有最新一期；rotc 缺口月往回補。
        # 本檔期＋上一月每天強制重抓：月初公司陸續公告，不能因筆數夠就停。
        gap_m = emerging_monthly_gap_months(conn, filing_month, months=12)
        force = [filing_month]
        prev2 = _shift_yyyymm(filing_month, 1)
        if prev2:
            force.append(prev2)
        refresh_ym = list(dict.fromkeys([*force, *gap_m]))
        if refresh_ym:
            em_rows, em_err = fetch_mops_emerging_monthly_history(
                filing_month, only_yyyymm=refresh_ym
            )
            errors.extend(em_err)
            if em_rows:
                em_hist_n = _upsert_monthly(conn, em_rows)
                conn.commit()
                monthly_rows.extend(em_rows)
                logger.info(
                    "興櫃月營收 rotc 寫入 %s 筆（強制近窗 %s＋缺口）",
                    em_hist_n,
                    force,
                )
    except Exception as e:
        msg = f"mops EM history: {e}"
        errors.append(msg)
        logger.warning(msg)
    listed_m_hist_n = 0
    try:
        # 上市櫃 OpenAPI 月營收也只有最新一期；NAS sii／otc 往回補 12+ 月。
        force_ym = [filing_month]
        prev2 = _shift_yyyymm(filing_month, 1)
        if prev2:
            force_ym.append(prev2)
        gap_lm = listed_monthly_gap_months(conn, filing_month, months=14)
        refresh_lm = list(dict.fromkeys([*force_ym, *gap_lm]))
        # 本檔期已在 fetch_mops_monthly_filings；歷史從缺口月補
        hist_only = [ym for ym in refresh_lm if ym != filing_month]
        if hist_only:
            lm_rows, lm_err = fetch_mops_listed_monthly_history(
                filing_month, only_yyyymm=hist_only
            )
            errors.extend(lm_err)
            if lm_rows:
                listed_m_hist_n = _upsert_monthly(conn, lm_rows)
                conn.commit()
                monthly_rows.extend(lm_rows)
                logger.info(
                    "上市櫃月營收 NAS 歷史寫入 %s 筆（%s）",
                    listed_m_hist_n,
                    hist_only[:6],
                )
    except Exception as e:
        msg = f"mops listed monthly history: {e}"
        errors.append(msg)
        logger.warning(msg)
    listed_income_n = 0
    try:
        gap_lq = listed_income_gap_seasons(conn)
        if gap_lq:
            lq_rows, lq_err = fetch_mops_listed_income(gap_lq)
            errors.extend(lq_err)
            if lq_rows:
                listed_income_n = _upsert_income(conn, lq_rows)
                conn.commit()
                income_rows.extend(lq_rows)
                logger.info(
                    "上市櫃綜合損益 MOPS 寫入 %s 筆（缺口 %s）",
                    listed_income_n,
                    gap_lq[:4],
                )
    except Exception as e:
        msg = f"mops listed income: {e}"
        errors.append(msg)
        logger.warning(msg)
    em_income_n = 0
    try:
        gap_q = emerging_income_gap_seasons(conn)
        if gap_q:
            em_q_rows, em_q_err = fetch_mops_emerging_income(gap_q)
            errors.extend(em_q_err)
            if em_q_rows:
                em_income_n = _upsert_income(conn, em_q_rows)
                conn.commit()
                income_rows.extend(em_q_rows)
                logger.info("興櫃綜合損益 rotc 寫入 %s 筆（缺口 %s）", em_income_n, gap_q[:4])
    except Exception as e:
        msg = f"mops EM income: {e}"
        errors.append(msg)
        logger.warning(msg)
    months = sorted({r["yyyymm"] for r in monthly_rows})
    quarters = sorted({f"{r['year']}Q{r['season']}" for r in income_rows})
    m_max = conn.execute("SELECT COUNT(*), MAX(yyyymm) FROM monthly_revenue").fetchone()
    q_latest = conn.execute(
        "SELECT year, season FROM quarterly_income ORDER BY year DESC, season DESC LIMIT 1"
    ).fetchone()
    q_count = conn.execute("SELECT COUNT(*) FROM quarterly_income").fetchone()
    q_max = (
        int(q_count[0] or 0) if q_count else 0,
        int(q_latest[0]) if q_latest else 0,
        int(q_latest[1]) if q_latest else 0,
    )
    conn.close()
    stats = {
        "monthly_rows": m_n,
        "mops_filing_month": filing_month,
        "mops_rows": mops_n,
        "emerging_monthly_history_rows": em_hist_n,
        "listed_monthly_history_rows": listed_m_hist_n,
        "listed_income_rows": listed_income_n,
        "emerging_income_rows": em_income_n,
        "income_rows": i_n,
        "errors": errors,
        "months_in_feed": months[-3:],
        "quarters_in_feed": quarters[-4:],
        "db_monthly": int(m_max[0] or 0),
        "db_latest_month": m_max[1] or "",
        "db_income": int(q_max[0] or 0),
        "db_latest_quarter": f"{q_max[1]}Q{q_max[2]}" if q_max[1] else "",
        "note": (
            "OpenAPI 月營收／季報是全市場最新一期快照；"
            "歷史月營收從公開資訊觀測站 NAS（sii／otc／rotc）回補；"
            "歷史季報從 mopsov ajax_t163sb04（sii／otc／rotc）回補。"
        ),
    }
    logger.info("基本面同步完成 %s", stats)
    _note_filing_sync(filing_month, ok=not errors)
    return stats


# 查股／休市略過日 K 時仍要能補已公告月營收／季報。全市場抓有成本，用進程鎖＋TTL。
_FILING_SYNC_LOCK = threading.Lock()
_FILING_SYNC_STATE: Dict[str, Any] = {
    "monthly_ym": "",
    "monthly_at": 0.0,
    "income_at": 0.0,
    # 薄檔期背景補專用：佔槽防連續 ensure 開兩條 thread（≠ monthly TTL 本體）
    "thin_bg_ym": "",
    "thin_bg_at": 0.0,
}
_FILING_MONTHLY_TTL_SEC = 20 * 60
_FILING_INCOME_TTL_SEC = 45 * 60


def _note_filing_sync(yyyymm: str, *, ok: bool = True) -> None:
    with _FILING_SYNC_LOCK:
        if ok and yyyymm:
            _FILING_SYNC_STATE["monthly_ym"] = str(yyyymm)
            _FILING_SYNC_STATE["monthly_at"] = time.monotonic()


def stock_month_row(
    db_path: str, stock_id: str, yyyymm: str
) -> Optional[Dict[str, Any]]:
    ensure_fundamentals_tables(db_path)
    ym = str(yyyymm or "").replace("-", "")[:6]
    sid = str(stock_id or "").strip()
    if len(ym) != 6 or not sid:
        return None
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT * FROM monthly_revenue WHERE stock_id=? AND yyyymm=?",
        (sid, ym),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def filing_month_coverage(db_path: str, yyyymm: str = "") -> Dict[str, Any]:
    """靜默檢查：本檔期相對上一月列數是否明顯偏薄（連假漏抓訊號）。"""
    ensure_fundamentals_tables(db_path)
    ym = str(yyyymm or previous_calendar_yyyymm()).replace("-", "")[:6]
    prev = _shift_yyyymm(ym, 1)
    conn = sqlite3.connect(db_path)
    cur = conn.execute(
        "SELECT COUNT(*) FROM monthly_revenue WHERE yyyymm=?", (ym,)
    ).fetchone()
    n = int(cur[0] or 0) if cur else 0
    prev_n = 0
    if prev:
        p = conn.execute(
            "SELECT COUNT(*) FROM monthly_revenue WHERE yyyymm=?", (prev,)
        ).fetchone()
        prev_n = int(p[0] or 0) if p else 0
    by_m: Dict[str, int] = {}
    for market, cnt in conn.execute(
        "SELECT market, COUNT(*) FROM monthly_revenue WHERE yyyymm=? GROUP BY market",
        (ym,),
    ):
        by_m[str(market or "")] = int(cnt or 0)
    conn.close()
    # 上一月足夠多時，本檔期低於六成＝疑似漏同步（不准當假資料補）
    thin = bool(prev_n >= 500 and n < int(prev_n * 0.6))
    return {
        "yyyymm": ym,
        "prev_yyyymm": prev,
        "n": n,
        "prev_n": prev_n,
        "by_market": by_m,
        "thin": thin,
        "ok": (not thin) and n > 0,
    }


def stock_fundamentals_fingerprint(db_path: str, stock_id: str) -> tuple:
    """介紹圖 memo 要吃營收／季報指紋，否則補月後仍吐舊圖。

    只鎖畫面上會變的數（期別／營收／EPS），不准吃 updated_at：
    ensure 每次碰庫會刷新時戳，吃進去會讓暖路徑必 miss。
    """
    m = get_latest_monthly(db_path, stock_id) or {}
    q = get_latest_income(db_path, stock_id) or {}
    try:
        rev = round(float(m.get("revenue") or 0), 2)
    except (TypeError, ValueError):
        rev = 0.0
    try:
        eps = round(float(q.get("eps") or 0), 4)
    except (TypeError, ValueError):
        eps = 0.0
    try:
        mom = round(float(m.get("mom_pct") or 0), 2) if m.get("mom_pct") is not None else None
    except (TypeError, ValueError):
        mom = None
    try:
        yoy = round(float(m.get("yoy_pct") or 0), 2) if m.get("yoy_pct") is not None else None
    except (TypeError, ValueError):
        yoy = None
    return (
        str(m.get("yyyymm") or ""),
        rev,
        mom,
        yoy,
        int(q.get("year") or 0),
        int(q.get("season") or 0),
        eps,
    )


def refresh_announced_monthly(
    db_path: str,
    yyyymm: str = "",
    *,
    force: bool = False,
    reason: str = "",
) -> Dict[str, Any]:
    """只補「已公告」月營收檔期（OpenAPI 當期＋MOPS NAS＋興櫃近窗）。

    給查股 ensure／休市側車用；不准發明數字。
    """
    path = db_path or get_db_path()
    ensure_fundamentals_tables(path)
    filing = str(yyyymm or previous_calendar_yyyymm()).replace("-", "")[:6]
    if len(filing) != 6:
        return {"ok": False, "skipped": "bad_yyyymm", "yyyymm": filing}
    now = time.monotonic()
    with _FILING_SYNC_LOCK:
        same = _FILING_SYNC_STATE.get("monthly_ym") == filing
        age = now - float(_FILING_SYNC_STATE.get("monthly_at") or 0)
        if (
            not force
            and same
            and age < _FILING_MONTHLY_TTL_SEC
        ):
            return {
                "ok": True,
                "skipped": "ttl",
                "yyyymm": filing,
                "age_s": round(age, 1),
                "reason": reason or "",
            }
    errors: List[str] = []
    monthly_rows: List[Dict[str, Any]] = []
    for url, market in (
        (TWSE_MONTHLY, "TW"),
        (TPEX_MONTHLY, "TWO"),
        (TPEX_EMERGING_MONTHLY, "EM"),
    ):
        try:
            payload = _get(url)
            monthly_rows.extend(
                [p for p in (parse_monthly_row(x, market) for x in payload) if p]
            )
        except Exception as e:
            errors.append(f"{market}/monthly: {e}")
            logger.warning("查股補月營收 OpenAPI %s 失敗：%s", market, e)
    mops_n = 0
    em_hist_n = 0
    listed_hist_n = 0
    conn = sqlite3.connect(path)
    try:
        if monthly_rows:
            _upsert_monthly(conn, monthly_rows)
            conn.commit()
        try:
            mops_rows, mops_err = fetch_mops_monthly_filings(filing)
            errors.extend(mops_err)
            if mops_rows:
                mops_n = _upsert_monthly(conn, mops_rows)
                conn.commit()
        except Exception as e:
            errors.append(f"mops {filing}: {e}")
            logger.warning("查股補 MOPS 月營收失敗：%s", e)
        try:
            force_ym = [filing]
            prev2 = _shift_yyyymm(filing, 1)
            if prev2:
                force_ym.append(prev2)
            gap_m = emerging_monthly_gap_months(conn, filing, months=12)
            refresh_ym = list(dict.fromkeys([*force_ym, *gap_m]))
            if refresh_ym:
                em_rows, em_err = fetch_mops_emerging_monthly_history(
                    filing, only_yyyymm=refresh_ym
                )
                errors.extend(em_err)
                if em_rows:
                    em_hist_n = _upsert_monthly(conn, em_rows)
                    conn.commit()
            gap_lm = listed_monthly_gap_months(conn, filing, months=14)
            hist_only = [ym for ym in dict.fromkeys([*force_ym, *gap_lm]) if ym != filing]
            if hist_only:
                lm_rows, lm_err = fetch_mops_listed_monthly_history(
                    filing, only_yyyymm=hist_only
                )
                errors.extend(lm_err)
                if lm_rows:
                    listed_hist_n = _upsert_monthly(conn, lm_rows)
                    conn.commit()
        except Exception as e:
            errors.append(f"mops monthly history: {e}")
            logger.warning("查股補月營收歷史失敗：%s", e)
    finally:
        conn.close()
    _note_filing_sync(filing, ok=True)
    cover = filing_month_coverage(path, filing)
    stats = {
        "ok": True,
        "yyyymm": filing,
        "mops_rows": mops_n,
        "openapi_rows": len(monthly_rows),
        "emerging_monthly_history_rows": em_hist_n,
        "listed_monthly_history_rows": listed_hist_n,
        "errors": errors,
        "coverage": cover,
        "reason": reason or "",
    }
    logger.info("已公告月營收補齊 %s", stats)
    return stats


def refresh_announced_income(
    db_path: str,
    *,
    force: bool = False,
    reason: str = "",
) -> Dict[str, Any]:
    """補上市櫃 OpenAPI 最新季報＋興櫃缺口季。"""
    path = db_path or get_db_path()
    ensure_fundamentals_tables(path)
    now = time.monotonic()
    with _FILING_SYNC_LOCK:
        age = now - float(_FILING_SYNC_STATE.get("income_at") or 0)
        if not force and age < _FILING_INCOME_TTL_SEC:
            return {
                "ok": True,
                "skipped": "ttl",
                "age_s": round(age, 1),
                "reason": reason or "",
            }
    errors: List[str] = []
    income_rows: List[Dict[str, Any]] = []
    for url, market in ((TWSE_INCOME, "TW"), (TPEX_INCOME, "TWO")):
        try:
            payload = _get(url)
            income_rows.extend(
                [p for p in (parse_income_row(x, market) for x in payload) if p]
            )
        except Exception as e:
            errors.append(f"{market}/income: {e}")
            logger.warning("查股補季報 OpenAPI %s 失敗：%s", market, e)
    em_n = 0
    listed_n = 0
    i_n = 0
    conn = sqlite3.connect(path)
    try:
        if income_rows:
            i_n = _upsert_income(conn, income_rows)
            conn.commit()
        try:
            gap_lq = listed_income_gap_seasons(conn)
            if gap_lq:
                lq_rows, lq_err = fetch_mops_listed_income(gap_lq)
                errors.extend(lq_err)
                if lq_rows:
                    listed_n = _upsert_income(conn, lq_rows)
                    conn.commit()
        except Exception as e:
            errors.append(f"mops listed income: {e}")
            logger.warning("查股補上市櫃季報歷史失敗：%s", e)
        try:
            gap_q = emerging_income_gap_seasons(conn)
            if gap_q:
                em_rows, em_err = fetch_mops_emerging_income(gap_q)
                errors.extend(em_err)
                if em_rows:
                    em_n = _upsert_income(conn, em_rows)
                    conn.commit()
        except Exception as e:
            errors.append(f"mops EM income: {e}")
            logger.warning("查股補興櫃季報失敗：%s", e)
    finally:
        conn.close()
    with _FILING_SYNC_LOCK:
        _FILING_SYNC_STATE["income_at"] = time.monotonic()
    stats = {
        "ok": True,
        "income_rows": i_n,
        "listed_income_rows": listed_n,
        "emerging_income_rows": em_n,
        "errors": errors,
        "reason": reason or "",
    }
    logger.info("已公告季報補齊 %s", stats)
    return stats


def ensure_stock_fundamentals(
    db_path: str,
    stock_id: str,
    *,
    force: bool = False,
) -> Dict[str, Any]:
    """查股／介紹圖前：缺本檔期月營收或季報就自動對官方補，不准等使用者提醒。

    只吃 OpenAPI／MOPS 已公告列；沒公告的不造假。TTL 避免每檔重抓全市場。
    """
    path = db_path or get_db_path()
    sid = str(stock_id or "").strip()
    out: Dict[str, Any] = {"stock_id": sid, "monthly": None, "income": None}
    if not sid:
        out["skipped"] = "empty"
        return out
    try:
        from universe import card_asset_type, is_etf_asset

        if is_etf_asset(card_asset_type(sid, path), sid):
            out["skipped"] = "etf"
            return out
    except Exception:
        pass
    ensure_fundamentals_tables(path)
    filing = previous_calendar_yyyymm()
    has_month = stock_month_row(path, sid, filing) is not None
    cover = filing_month_coverage(path, filing)
    latest_m = get_latest_monthly(path, sid)
    has_any_month = latest_m is not None
    # thin＝檔期偏薄仍要補，但不准把 thin 升成 force（會拆 TTL）。
    # 本檔已有近月、只是當期全市場未齊：同步全抓會堵介紹圖 10～30s，畫質無關。
    # → 同步略過，背景補；缺任何月營收／force 才同步擋。
    thin = bool(cover.get("thin"))
    need_month = force or (not has_month)
    if need_month and thin and has_any_month and not force:
        out["monthly"] = {
            "ok": True,
            "skipped": "thin_has_recent",
            "yyyymm": filing,
            "reason": f"ensure {sid} thin defer; latest={latest_m.get('yyyymm')}",
        }
        # 背景補：專用佔槽防連續 ensure 雙開；不准提早寫 monthly_at（會讓 refresh 誤 TTL skip）
        spawn_thin_bg = False
        with _FILING_SYNC_LOCK:
            same_bg = _FILING_SYNC_STATE.get("thin_bg_ym") == filing
            age_bg = time.monotonic() - float(
                _FILING_SYNC_STATE.get("thin_bg_at") or 0
            )
            same_m = _FILING_SYNC_STATE.get("monthly_ym") == filing
            age_m = time.monotonic() - float(
                _FILING_SYNC_STATE.get("monthly_at") or 0
            )
            if (same_m and age_m < _FILING_MONTHLY_TTL_SEC) or (
                same_bg and age_bg < _FILING_MONTHLY_TTL_SEC
            ):
                out["monthly"]["skipped"] = "thin_has_recent_ttl"
                out["deferred_thin_refresh"] = False
            else:
                _FILING_SYNC_STATE["thin_bg_ym"] = str(filing)
                _FILING_SYNC_STATE["thin_bg_at"] = time.monotonic()
                spawn_thin_bg = True
                out["deferred_thin_refresh"] = True
        if spawn_thin_bg:
            try:

                def _bg_thin() -> None:
                    try:
                        refresh_announced_monthly(
                            path,
                            filing,
                            force=False,
                            reason=f"bg thin {sid} filing={filing}",
                        )
                    except Exception:
                        logger.debug("背景補薄檔期月營收略過", exc_info=True)

                threading.Thread(
                    target=_bg_thin, name=f"fund-thin-{sid}", daemon=True
                ).start()
            except Exception:
                logger.debug("背景薄檔期 thread 略過", exc_info=True)
    elif need_month:
        out["monthly"] = refresh_announced_monthly(
            path,
            filing,
            force=force,
            reason=f"ensure {sid} filing={filing} has={has_month} thin={thin}",
        )
        has_month = stock_month_row(path, sid, filing) is not None
    out["has_filing_month"] = has_month
    out["filing_month"] = filing
    out["coverage"] = cover
    q = get_latest_income(path, sid)
    behind = bool(q) and income_row_behind_filing_target(q)
    latest_q_label = (
        f"{int(q['year'])}Q{int(q['season'])}" if q else ""
    )
    if force or q is None:
        # 缺季報／force：同步補。落後日曆季有現列時改背景（不准堵介紹圖 8～30s）
        out["income"] = refresh_announced_income(
            path,
            force=bool(force or q is None),
            reason=(
                f"ensure {sid} income missing={q is None} behind={behind}"
                f" latest={latest_q_label}"
            ),
        )
        q = get_latest_income(path, sid)
    elif behind:
        out["income"] = {
            "ok": True,
            "skipped": "behind_deferred",
            "reason": f"ensure {sid} income behind defer; latest={latest_q_label}",
        }
        out["deferred_income_refresh"] = True
        try:

            def _bg_income() -> None:
                try:
                    refresh_announced_income(
                        path,
                        force=True,
                        reason=(
                            f"bg behind {sid} latest={latest_q_label}"
                        ),
                    )
                except Exception:
                    logger.debug("背景補落後季報略過", exc_info=True)

            threading.Thread(
                target=_bg_income, name=f"fund-income-{sid}", daemon=True
            ).start()
        except Exception:
            logger.debug("背景落後季報 thread 略過", exc_info=True)
    out["latest_month"] = (get_latest_monthly(path, sid) or {}).get("yyyymm") or ""
    out["latest_quarter"] = (
        f"{int(q['year'])}Q{int(q['season'])}" if q else ""
    )
    out["income_behind_target"] = bool(
        q and income_row_behind_filing_target(q)
    )
    return out


def filing_income_target_season(today_ymd: str = "") -> Tuple[int, int]:
    """日曆上目前應開始公告的最新累計季（與 emerging_income_seasons 門檻同一套）。"""
    seasons = emerging_income_seasons(today_ymd)
    if not seasons:
        return (0, 0)
    return max((int(y), int(s)) for y, s in seasons)


def income_row_behind_filing_target(
    row: Optional[Dict[str, Any]],
    today_ymd: str = "",
) -> bool:
    """本檔最新季報是否落後於日曆應公告季（有 Q2 仍要補已開窗的前三季）。"""
    if not row:
        return True
    ty, ts = filing_income_target_season(today_ymd)
    if ty <= 0 or ts <= 0:
        return False
    try:
        y, s = int(row.get("year") or 0), int(row.get("season") or 0)
    except (TypeError, ValueError):
        return True
    if y <= 0 or s <= 0:
        return True
    return (y, s) < (ty, ts)


def get_latest_monthly(db_path: str, stock_id: str) -> Optional[Dict[str, Any]]:
    ensure_fundamentals_tables(db_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT * FROM monthly_revenue WHERE stock_id=? ORDER BY yyyymm DESC LIMIT 1",
        (str(stock_id).strip(),),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_latest_income(db_path: str, stock_id: str) -> Optional[Dict[str, Any]]:
    ensure_fundamentals_tables(db_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT * FROM quarterly_income WHERE stock_id=? ORDER BY year DESC, season DESC LIMIT 1",
        (str(stock_id).strip(),),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def list_quarterly_income(
    db_path: str, stock_id: str, *, limit: int = 16
) -> List[Dict[str, Any]]:
    """該檔綜合損益列（新→舊）；興櫃季框右半 EPS 只認這裡，不准造假。"""
    ensure_fundamentals_tables(db_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT * FROM quarterly_income
        WHERE stock_id=?
        ORDER BY year DESC, season DESC
        LIMIT ?
        """,
        (str(stock_id).strip(), max(1, int(limit))),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def expand_ytd_income_eps_to_single(
    income_rows: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[Tuple[int, int], float]:
    """把綜合損益「年初至該期累計 EPS」還原成真實單季 EPS。

    規則（山太士範本）：Q1＝累計；Q2＝H1−Q1；Q3＝前三季−H1；Q4＝全年−前三季。
    寫庫來源（OpenAPI t187ap06／觀測站 t163sb04）一律是累計列，不靠營收猜：
    零營收公司（6976 Q1 −0.32／上半年 −0.71）照樣還原成單季 −0.39。
    缺前期累計時該季不上單季（不准瞎減）。
    """
    by_year: Dict[int, Dict[int, Dict[str, Any]]] = {}
    for r in income_rows or ():
        try:
            y, s = int(r["year"]), int(r["season"])
        except (KeyError, TypeError, ValueError):
            continue
        if y < 1990 or s not in (1, 2, 3, 4):
            continue
        by_year.setdefault(y, {})[s] = dict(r)

    out: Dict[Tuple[int, int], float] = {}
    for y, by_s in by_year.items():
        prev_cum: Optional[float] = None
        prev_season = 0
        for s in (1, 2, 3, 4):
            row = by_s.get(s)
            if row is None:
                continue
            try:
                cum = float(row.get("eps") or 0)
            except (TypeError, ValueError):
                continue
            if s == 1 or prev_cum is None:
                # 缺更早累計：第1季＝本身；若首列就是 Q2/Q3 無法還原單季
                if s == 1:
                    out[(y, s)] = cum
                    prev_cum = cum
                    prev_season = s
                else:
                    # 沒有 Q1 累計錨 → 不上假單季（仍記 cum 供後續差分若之後有）
                    prev_cum = cum
                    prev_season = s
                continue
            # 只准相鄰季差分（Q2−Q1／Q3−Q2／Q4−Q3）；中間缺季不准跨季瞎減成假單季
            if s == prev_season + 1 and prev_cum is not None:
                out[(y, s)] = cum - prev_cum
            prev_cum = cum
            prev_season = s
    return out


def recent_eps_windows(
    income_rows: Optional[Sequence[Dict[str, Any]]] = None,
    *,
    max_n: int = 2,
) -> Dict[int, Dict[str, Any]]:
    """近 n 季 EPS 合計（n＝1～max_n），只認以「最新已公告季」收尾的精確累計窗。

    觀測站／OpenAPI 列皆為年初至該季累計：
    同年度 cum(y,s)−cum(y,s−n)；s＝n 時累計本身就是近 n 季（上半年＝近2季）。
    跨年度 cum(y,s)＋[全年(y−1)−cum(y−1,4−(n−s))]。
    缺任何一個錨就沒有那個 n；不准拿更舊的季或孤列湊「近季」。
    """
    cum: Dict[Tuple[int, int], float] = {}
    for r in income_rows or ():
        try:
            y, s = int(r["year"]), int(r["season"])
            v = float(r.get("eps") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if y < 1990 or s not in (1, 2, 3, 4):
            continue
        cum[(y, s)] = v
    if not cum:
        return {}
    ly, ls = max(cum.keys())
    out: Dict[int, Dict[str, Any]] = {}
    for n in range(1, max(1, int(max_n)) + 1):
        if ls > n:
            base = cum.get((ly, ls - n))
            if base is None:
                continue
            total = cum[(ly, ls)] - base
        elif ls == n:
            total = cum[(ly, ls)]
        else:
            fy_prev = cum.get((ly - 1, 4))
            if fy_prev is None:
                continue
            cut = 4 - (n - ls)
            if cut < 0:
                continue
            if cut == 0:
                prev_part = fy_prev
            else:
                base = cum.get((ly - 1, cut))
                if base is None:
                    continue
                prev_part = fy_prev - base
            total = cum[(ly, ls)] + prev_part
        seasons: List[str] = []
        y, s = ly, ls
        for _ in range(n):
            seasons.append(f"{y}Q{s}")
            y, s = (y, s - 1) if s > 1 else (y - 1, 4)
        out[n] = {"eps_sum": float(total), "eps_n": n, "eps_seasons": seasons}
    return out


def attach_quarter_box_eps(
    boxes: List[Dict[str, Any]],
    income_rows: Optional[Sequence[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """季框併官方「真實單季」EPS；該年季無綜合損益列 → eps 空，不准填假數。

    觀測站 02/03/04 常為累計：先還原再上框（3595 Q2 累計 3.02／Q1 1.27 → 單季 1.75）。
    eps_better＝有上季真實單季且本季＞上季（話筒紅字）。
    """
    single = expand_ytd_income_eps_to_single(income_rows)
    out: List[Dict[str, Any]] = []
    for raw in boxes or ():
        b = dict(raw)
        b.setdefault("rev_better", False)
        b["eps_better"] = False
        try:
            key = (int(b["year"]), int(b["season"]))
        except (KeyError, TypeError, ValueError):
            b["eps"] = None
            b["eps_lab"] = ""
            out.append(b)
            continue
        y, s = key
        if s == 1:
            prev_key = (y - 1, 4)
        else:
            prev_key = (y, s - 1)
        if key not in single:
            b["eps"] = None
            b["eps_lab"] = ""
        else:
            eps_v = float(single[key])
            b["eps"] = eps_v
            b["eps_lab"] = f"{eps_v:.2f}"
            if prev_key in single and eps_v > float(single[prev_key]):
                b["eps_better"] = True
        out.append(b)
    return out


def list_monthly_revenue(db_path: str, stock_id: str, *, limit: int = 36) -> List[Dict[str, Any]]:
    """近 N 個月營收列（新→舊）。興櫃＝t187ap05_R 當期＋NAS rotc 歷史。"""
    ensure_fundamentals_tables(db_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT * FROM monthly_revenue
        WHERE stock_id=?
        ORDER BY yyyymm DESC
        LIMIT ?
        """,
        (str(stock_id).strip(), int(limit)),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _yyyymm_to_quarter(yyyymm: str) -> Optional[Tuple[int, int]]:
    s = str(yyyymm or "").replace("-", "")[:6]
    if len(s) != 6 or not s.isdigit():
        return None
    y, m = int(s[:4]), int(s[4:6])
    if m < 1 or m > 12:
        return None
    return y, (m - 1) // 3 + 1


def quarterly_revenue_from_monthly(months: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """月營收合成季營收。三個月齊才算完整季；缺月不硬湊假數。"""
    buckets: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
    for row in months or []:
        key = _yyyymm_to_quarter(str(row.get("yyyymm") or ""))
        if not key:
            continue
        buckets.setdefault(key, []).append(row)
    out: List[Dict[str, Any]] = []
    for (year, season), rows in sorted(buckets.items(), reverse=True):
        if len(rows) < 3:
            continue  # 未滿季不准當完整季營收
        rev = sum(float(r.get("revenue") or 0) for r in rows)
        out.append(
            {
                "year": year,
                "season": season,
                "revenue": rev,
                "months": sorted(str(r.get("yyyymm") or "") for r in rows),
                "complete": True,
            }
        )
    return out


def revenue_trend_label(pct: Optional[float], *, kind: str = "yoy") -> str:
    """營收增減白話標。kind=mom／yoy／qoq／yoy_q。不准發明假％。"""
    if pct is None:
        return "—"
    try:
        p = float(pct)
    except (TypeError, ValueError):
        return "—"
    if p != p:  # NaN
        return "—"
    prefix = {
        "mom": "較上月",
        "yoy": "較去年同月",
        "qoq": "較上季",
        "yoy_q": "較去年同季",
    }.get(kind, "較去年同月")
    if p >= 20:
        return f"{prefix}大增・越來越好"
    if p >= 5:
        return f"{prefix}改善"
    if p > -5:
        return f"{prefix}持平"
    if p > -20:
        return f"{prefix}走弱"
    return f"{prefix}大減"


def _fmt_signed_pct(pct) -> str:
    try:
        p = float(pct)
    except (TypeError, ValueError):
        return "—"
    if p != p:
        return "—"
    return f"{p:+.1f}%"


def _mom_phrase_and_tone(pct) -> Tuple[str, str]:
    """月增紅／月減黑。回傳 (文案, tone=up|down|flat)。"""
    try:
        p = float(pct)
    except (TypeError, ValueError):
        return ("月增—", "flat")
    if p != p:
        return ("月增—", "flat")
    if p > 0:
        return (f"月增+{p:.1f}%", "up")
    if p < 0:
        return (f"月減{abs(p):.1f}%", "down")
    return ("月增+0.0%", "flat")


def _month_face_label(yyyymm: str) -> str:
    """8月'26（月營收用，不是日）。"""
    s = str(yyyymm or "").replace("-", "")[:6]
    if len(s) < 6 or not s.isdigit():
        return s or "—"
    return f"{int(s[4:6])}月'{s[2:4]}"


def _months_jan_through_latest(months: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    最新月所屬西元年的 1–12 月槽（顯示時上→下＝1→12，與折線左→右同向）。
    有官方營收才填金額；尚未公告的月留空槽（不造假），之後同步直接補進同槽。
    """
    if not months:
        return []
    latest = str(months[0].get("yyyymm") or "").replace("-", "")[:6]
    if len(latest) != 6 or not latest.isdigit():
        return list(months)[:12]
    year = latest[:4]
    by_ym: Dict[str, Dict[str, Any]] = {}
    for m in months:
        ym = str(m.get("yyyymm") or "").replace("-", "")[:6]
        if len(ym) == 6 and ym.isdigit() and ym.startswith(year):
            by_ym[ym] = m
    out: List[Dict[str, Any]] = []
    for mon in range(1, 13):
        ym = f"{year}{mon:02d}"
        if ym in by_ym:
            row = dict(by_ym[ym])
            row["placeholder"] = False
            out.append(row)
        else:
            out.append(
                {
                    "yyyymm": ym,
                    "revenue": None,
                    "mom_pct": None,
                    "yoy_pct": None,
                    "ytd_yoy_pct": None,
                    "placeholder": True,
                }
            )
    return out


def _quarter_qoq_short(
    qq: Dict[str, Any],
    by_key: Dict[Tuple[int, int], Dict[str, Any]],
) -> str:
    """季框第三行：短句，不准拖到「・越來越好」把格子撐爆。"""
    y, s = int(qq["year"]), int(qq["season"])
    rev = float(qq.get("revenue") or 0)
    if s == 1:
        prev_key = (y - 1, 4)
    else:
        prev_key = (y, s - 1)
    qoq_q = by_key.get(prev_key)
    qoq_pct = None
    if qoq_q and float(qoq_q.get("revenue") or 0) > 0:
        qoq_pct = (rev - float(qoq_q["revenue"])) / float(qoq_q["revenue"]) * 100.0
    tag = revenue_trend_label(qoq_pct, kind="qoq")
    if not tag or tag == "—":
        return ""
    # 框內只留「較上季…」主句；去掉・後續，避免溢出
    return tag.split("・", 1)[0].strip()


def _quarter_right_label(
    qq: Dict[str, Any],
    by_key: Dict[Tuple[int, int], Dict[str, Any]],
) -> str:
    s = int(qq["season"])
    rev = float(qq.get("revenue") or 0)
    body = f"第{s}季合計　{format_yi(rev)}"
    tag = _quarter_qoq_short(qq, by_key)
    if tag:
        return f"{body}　{tag}"
    return body


def _quarter_rev_better(
    qq: Dict[str, Any],
    by_key: Dict[Tuple[int, int], Dict[str, Any]],
) -> bool:
    """本季營收＞上季官方季營收才算更好（話筒紅字）。"""
    y, s = int(qq["year"]), int(qq["season"])
    rev = float(qq.get("revenue") or 0)
    if s == 1:
        prev_key = (y - 1, 4)
    else:
        prev_key = (y, s - 1)
    prev = by_key.get(prev_key)
    if not prev:
        return False
    try:
        prev_rev = float(prev.get("revenue") or 0)
    except (TypeError, ValueError):
        return False
    return prev_rev > 0 and rev > prev_rev


def _quarter_box_parts(
    qq: Dict[str, Any],
    by_key: Dict[Tuple[int, int], Dict[str, Any]],
) -> Dict[str, Any]:
    """季框三行分開：標／金額／較上季；rev_better 供金額紅字。"""
    s = int(qq["season"])
    return {
        "title": f"第{s}季合計",
        "amount": format_yi(float(qq.get("revenue") or 0)),
        "trend": _quarter_qoq_short(qq, by_key),
        "rev_better": _quarter_rev_better(qq, by_key),
        "season": s,
    }


def month_quarter_split_rows(
    months: List[Dict[str, Any]],
    q_from_m: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    介紹卡基本面左右分欄：
    左＝該年 1→12 月槽（有數填數、無數留 —）；右＝完整季各一個框（滿三個月才有）。
    回傳 {month_rows, quarter_boxes}。
    """
    win = _months_jan_through_latest(months)
    by_key = {(int(x["year"]), int(x["season"])): x for x in (q_from_m or [])}
    # 季框只認「有官方營收」的月；空槽不算齊季
    data_ym = {
        str(m.get("yyyymm") or "").replace("-", "")[:6]
        for m in win
        if not m.get("placeholder") and m.get("revenue") is not None
        and len(str(m.get("yyyymm") or "")) >= 6
    }
    quarter_boxes: List[Dict[str, Any]] = []
    for qq in q_from_m or []:
        ms = sorted(
            str(x).replace("-", "")[:6]
            for x in (qq.get("months") or [])
            if len(str(x).replace("-", "")[:6]) == 6
        )
        if len(ms) < 3:
            continue
        if not all(m in data_ym for m in ms):
            continue
        parts = _quarter_box_parts(qq, by_key)
        quarter_boxes.append(
            {
                "year": int(qq["year"]),
                "season": int(qq["season"]),
                "yyyymms": ms,
                "text": _quarter_right_label(qq, by_key),
                "title": parts["title"],
                "amount": parts["amount"],
                "trend": parts["trend"],
                "rev_better": bool(parts.get("rev_better")),
                # 預設空；glance 再併官方 quarterly_income EPS
                "eps": None,
                "eps_lab": "",
                "eps_better": False,
            }
        )
    # 與左列 1→12 同向：Q1 在上、Q2 在下
    quarter_boxes.sort(key=lambda b: (b["year"], b["season"]))
    month_rows: List[Dict[str, Any]] = []
    for m in win:
        yyyymm = str(m.get("yyyymm") or "").replace("-", "")[:6]
        date_lab = _month_face_label(yyyymm)
        has_data = (not m.get("placeholder")) and m.get("revenue") is not None
        if not has_data:
            month_rows.append(
                {
                    "yyyymm": yyyymm,
                    "date_lab": date_lab,
                    "yi_lab": "—",
                    "left_head": f"{date_lab}　—",
                    "mom_phrase": "",
                    "mom_tone": "flat",
                    "left": f"{date_lab}　—",
                    "right": "",
                    "has_data": False,
                }
            )
            continue
        mom = m.get("mom_pct")
        try:
            mom_f = float(mom) if mom is not None else None
        except (TypeError, ValueError):
            mom_f = None
        phrase, tone = _mom_phrase_and_tone(mom_f)
        yi_lab = format_yi(m.get("revenue") or 0)
        month_rows.append(
            {
                "yyyymm": yyyymm,
                "date_lab": date_lab,
                "yi_lab": yi_lab,
                "left_head": f"{date_lab}　{yi_lab}",
                "mom_phrase": phrase,
                "mom_tone": tone,
                "left": f"{date_lab}　{yi_lab}　{phrase}",
                "right": "",
                "has_data": True,
            }
        )
    return {"month_rows": month_rows, "quarter_boxes": quarter_boxes}


def monthly_revenue_window_rows(months: List[Dict[str, Any]], *, limit: int = 12) -> List[Tuple[str, str]]:
    """近窗月營收表列（新→舊）：年月｜億｜月增%｜年增%｜累年增%｜狀態。一行一列。"""
    out: List[Tuple[str, str]] = []
    for i, m in enumerate((months or [])[: max(1, int(limit))]):
        yyyymm = str(m.get("yyyymm") or "")
        if len(yyyymm) >= 6:
            lab_m = f"{yyyymm[4:6]}月'{yyyymm[2:4]}"
        else:
            lab_m = yyyymm or "—"
        mom = m.get("mom_pct")
        yoy = m.get("yoy_pct")
        ytd = m.get("ytd_yoy_pct")
        try:
            mom_f = float(mom) if mom is not None else None
        except (TypeError, ValueError):
            mom_f = None
        try:
            yoy_f = float(yoy) if yoy is not None else None
        except (TypeError, ValueError):
            yoy_f = None
        status = "；".join(
            t
            for t in (
                revenue_trend_label(mom_f, kind="mom"),
                revenue_trend_label(yoy_f, kind="yoy"),
            )
            if t and t != "—"
        )
        # 表頭已是「9月營收」：值不再重複 09月'26，上行金額／下行增減，方便右緣對齊
        yi = format_yi(m.get("revenue") or 0)
        growth = (
            f"月增{_fmt_signed_pct(mom)}　年增{_fmt_signed_pct(yoy)}　"
            f"累年增{_fmt_signed_pct(ytd)}"
        )
        val = f"{yi}　{growth}"
        if status and i == 0:
            # 狀態只掛最新月，避免每列過長互壓
            val = f"{val}　{status}"
        # 表頭跟資料月走：9月營收／8月營收…（不准寫死近窗／月營收2）
        if len(yyyymm) >= 6 and yyyymm[:6].isdigit():
            lab = f"{int(yyyymm[4:6])}月營收"
        else:
            lab = "月營收"
        out.append((lab, val))
    return out


def glance_fund_split_layout(stock_id: str, db_path: str = None) -> Optional[Dict[str, Any]]:
    """
    僅興櫃介紹卡：月營收折線（該年 1–12 月槽）＋左月列 1→12／右季合計＋底列季別＋毛利／營益／淨利／EPS。
    尚未公告的月留空槽，之後同步直接補進；上市櫃回 None。
    """
    path = db_path or get_db_path()
    sid = str(stock_id).strip()
    try:
        from universe import card_asset_type, is_etf_asset

        if is_etf_asset(card_asset_type(sid, path), sid):
            return None
    except Exception:
        pass
    emerging = False
    try:
        from universe import stock_is_emerging

        emerging = bool(stock_is_emerging(sid, path))
    except Exception:
        emerging = False
    if not emerging:
        return None
    try:
        # 缺本檔期月營收時當場對官方補（連假漏抓／未部署也要能自癒）
        ensure_stock_fundamentals(path, sid)
    except Exception:
        logger.debug("興櫃介紹卡 ensure 月營收略過", exc_info=True)
    months = list_monthly_revenue(path, sid, limit=36)
    if not months:
        return None
    q_from_m = quarterly_revenue_from_monthly(months)
    split = month_quarter_split_rows(months, q_from_m)
    month_rows = list((split or {}).get("month_rows") or [])
    if not month_rows:
        return None
    # 折線圖點：與左列同向 1→12（左→右），空槽 revenue=None 供後續補月
    chart_points: List[Dict[str, Any]] = []
    for mr in month_rows:
        yyyymm = str(mr.get("yyyymm") or "")
        has = bool(mr.get("has_data"))
        rev = None
        if has:
            for src in months:
                if str(src.get("yyyymm") or "").replace("-", "")[:6] == yyyymm:
                    rev = float(src.get("revenue") or 0)
                    break
        chart_points.append(
            {
                "yyyymm": yyyymm,
                "date_lab": str(mr.get("date_lab") or _month_face_label(yyyymm)),
                "month_lab": f"{int(yyyymm[4:6])}月" if len(yyyymm) >= 6 else "",
                "revenue": rev,
                "yi_lab": str(mr.get("yi_lab") or "") if has else "",
                "has_data": has,
            }
        )
    q = get_latest_income(path, sid)
    income_rows = list_quarterly_income(path, sid, limit=16)
    quarter_boxes = attach_quarter_box_eps(
        list((split or {}).get("quarter_boxes") or []),
        income_rows,
    )
    bottom: List[Tuple[str, str]] = []
    bottom_season = ""
    if q:
        try:
            from industry_brief import format_season_zh

            bottom_season = format_season_zh(q["year"], q["season"])
        except Exception:
            bottom_season = f"{int(q['year'])}年第{int(q['season'])}季"
        rev_q = float(q.get("revenue") or 0)
        opm = round(float(q.get("operating_income") or 0) / rev_q * 100.0, 1) if rev_q else None
        npm = round(float(q.get("net_income") or 0) / rev_q * 100.0, 1) if rev_q else None
        if float(q.get("gross_profit") or 0) or float(q.get("gross_margin_pct") or 0):
            bottom.append(("毛利", format_yi(q.get("gross_profit") or 0)))
        if opm is not None:
            bottom.append(("營益", f"{opm:.1f}%"))
        if npm is not None:
            bottom.append(("淨利", f"{npm:.1f}%"))
        bottom.append(("EPS", f"{float(q['eps']):.2f}"))
    else:
        bottom.append(("季毛利／EPS", "觀測站尚未見此檔綜合損益列"))
    return {
        "emerging": True,
        "month_rows": month_rows,
        "quarter_boxes": quarter_boxes,
        "chart_points": chart_points,
        "bottom": bottom,
        "bottom_season": bottom_season,
        "incomplete_quarter": bool(not q_from_m),
    }



def prior_income(db_path: str, latest: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        """
        SELECT * FROM quarterly_income
        WHERE stock_id=? AND (year < ? OR (year=? AND season < ?))
        ORDER BY year DESC, season DESC LIMIT 1
        """,
        (latest["stock_id"], latest["year"], latest["year"], latest["season"]),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def _yi_from_thousand(amount_k: float) -> float:
    """官方金額單位是千元 → 億元。1 億元 = 100_000 千元。"""
    return float(amount_k or 0) / 100_000.0


def format_yi(amount_k: float, *, signed: bool = False, unit: bool = True) -> str:
    """千元金額改顯示為億元（例：1,146,434 千元 → 11.46億元）。"""
    v = _yi_from_thousand(amount_k)
    suffix = "億元" if unit else "億"
    if signed:
        return f"{v:+.2f}{suffix}"
    return f"{v:.2f}{suffix}"


def _mom_delta_k(m: Dict[str, Any]) -> float:
    rev = float(m.get("revenue") or 0)
    prev = float(m.get("revenue_prev_month") or 0)
    if prev > 0:
        return rev - prev
    pct = float(m.get("mom_pct") or 0)
    if abs(pct + 100.0) < 1e-9:
        return 0.0
    if pct:
        return rev - rev / (1.0 + pct / 100.0)
    return 0.0


def _yoy_delta_k(m: Dict[str, Any]) -> float:
    rev = float(m.get("revenue") or 0)
    prev = float(m.get("revenue_prev_year") or 0)
    if prev > 0:
        return rev - prev
    pct = float(m.get("yoy_pct") or 0)
    if abs(pct + 100.0) < 1e-9:
        return 0.0
    if pct:
        return rev - rev / (1.0 + pct / 100.0)
    return 0.0


def _ytd_yoy_delta_k(m: Dict[str, Any]) -> float:
    ytd = float(m.get("ytd_revenue") or 0)
    prev = float(m.get("ytd_prev_year") or 0)
    if prev > 0:
        return ytd - prev
    pct = float(m.get("ytd_yoy_pct") or 0)
    if abs(pct + 100.0) < 1e-9:
        return 0.0
    if pct:
        return ytd - ytd / (1.0 + pct / 100.0)
    return 0.0


def glance_fundamentals_plain(
    stock_id: str,
    db_path: str = None,
    *,
    skip_ensure: bool = False,
    dense: bool = False,
) -> list:
    """[(標籤, 值), ...] 給第一眼圖／文字共用。金額一律億元。

    dense=False（預設＝改版後）：介紹卡一瞥——近 2 月營收＋最新季 EPS／毛利率＋估值／資券；
    長表改走「價值」三圖，避免與價值圖重複互壓。
    dense=True：改版前完整基本面列（對比用）。

    skip_ensure=True：查股已在 paint 外 ensure（或薄檔期已放行近月），
    這裡不准再同步重抓全市場堵出圖。
    """
    path = db_path or get_db_path()
    sid = str(stock_id).strip()
    try:
        from universe import card_asset_type, etf_card_kind_label, is_etf_asset

        asset = card_asset_type(sid, path)
        if is_etf_asset(asset, sid):
            rows = []
            kind = etf_card_kind_label(asset, sid)
            if kind:
                rows.append(("類型", kind))
            try:
                from official_snapshots import etf_div_plain_rows

                rows.extend(etf_div_plain_rows(sid, path))
            except Exception:
                pass
            if not rows:
                rows.append(("ETF", "沒有公司月營收／毛利率"))
            return rows
    except Exception:
        pass
    if not skip_ensure:
        try:
            ensure_stock_fundamentals(path, sid)
        except Exception:
            logger.debug("介紹卡 ensure 月營收／季報略過", exc_info=True)
    emerging = False
    try:
        from universe import stock_is_emerging

        emerging = bool(stock_is_emerging(sid, path))
    except Exception:
        emerging = False
    m = get_latest_monthly(path, sid)
    q = get_latest_income(path, sid)
    months = list_monthly_revenue(path, sid, limit=36)
    q_from_m = quarterly_revenue_from_monthly(months)
    rows = []
    split = None
    try:
        split = glance_fund_split_layout(sid, path)
    except Exception:
        split = None
    if split and split.get("month_rows"):
        # 文字路徑：月列＋季框文案（不再寫近窗標籤）
        for mr in split["month_rows"]:
            rows.append((str(mr.get("left") or ""), "　"))
        for qb in split.get("quarter_boxes") or []:
            rows.append((f"第{qb.get('season')}季", str(qb.get("text") or "")))
        if split.get("incomplete_quarter"):
            rows.append(("季營收", "月數未滿三個月齊，暫不彙季（不造假）"))
        for lab, val in split.get("bottom") or []:
            rows.append((lab, val))
    else:
        # 上市櫃：改版後近 2 月；dense 近 4／興櫃 6
        if months:
            if dense:
                win_n = 6 if emerging else 4
            else:
                win_n = 2
            rows.extend(monthly_revenue_window_rows(months, limit=win_n))
        elif m:
            rows.extend(monthly_revenue_window_rows([m], limit=1))
        # 有綜合損益：季營收只認損益表營收（與毛利／EPS 同口徑）。
        # 月彙季不准再用 format_season_zh（會把單季 3 誤標成「前三季」）。
        if q_from_m and not q:
            by_key = {(int(x["year"]), int(x["season"])): x for x in q_from_m}
            show = q_from_m[:8] if dense else q_from_m[:1]
            for i, qq in enumerate(show):
                y, s = int(qq["year"]), int(qq["season"])
                rev = float(qq.get("revenue") or 0)
                q_lab = f"{y}年第{s}季合計"
                yoy_q = by_key.get((y - 1, s))
                if s == 1:
                    prev_key = (y - 1, 4)
                else:
                    prev_key = (y, s - 1)
                qoq_q = by_key.get(prev_key)
                yoy_pct = None
                qoq_pct = None
                if yoy_q and float(yoy_q.get("revenue") or 0) > 0:
                    yoy_pct = (rev - float(yoy_q["revenue"])) / float(yoy_q["revenue"]) * 100.0
                if qoq_q and float(qoq_q.get("revenue") or 0) > 0:
                    qoq_pct = (rev - float(qoq_q["revenue"])) / float(qoq_q["revenue"]) * 100.0
                tag = "；".join(
                    t
                    for t in (
                        revenue_trend_label(yoy_pct, kind="yoy_q"),
                        revenue_trend_label(qoq_pct, kind="qoq"),
                    )
                    if t and t != "—"
                )
                lab = "季營收" if i == 0 else f"季營收{i + 1}"
                q_val = f"{q_lab}　{format_yi(rev)}"
                if tag:
                    q_val = f"{q_val}　{tag}"
                rows.append((lab, q_val))
        elif emerging and (months or m) and not q:
            rows.append(("季營收", "月數未滿三個月齊，暫不彙季（不造假）"))
        if q:
            rev = float(q.get("revenue") or 0)
            opm = round(float(q.get("operating_income") or 0) / rev * 100.0, 1) if rev else 0.0
            npm = round(float(q.get("net_income") or 0) / rev * 100.0, 1) if rev else 0.0
            try:
                from industry_brief import format_ytd_card_label

                q_lab = format_ytd_card_label(q["year"], q["season"])
            except Exception:
                q_lab = f"{q['year']}Q{q['season']} 累計"
            # 季營收＝綜合損益年初至今累計；與毛利／毛利率／EPS 同一列來源
            rows.append(("季營收", f"{q_lab}　{format_yi(rev)}"))
            if dense:
                if float(q.get("gross_profit") or 0) or float(q.get("gross_margin_pct") or 0):
                    rows.append(("毛利", format_yi(q.get("gross_profit") or 0)))
                    rows.append(("毛利率", f"{float(q['gross_margin_pct']):.1f}%"))
                if rev:
                    rows.append(("營益率", f"{opm:.1f}%"))
                    rows.append(("淨利率", f"{npm:.1f}%"))
            else:
                # 與價值・總覽同口徑：毛利率＋營益率＋EPS（長表仍走價值三圖）
                if float(q.get("gross_margin_pct") or 0) or float(q.get("gross_profit") or 0):
                    rows.append(("毛利率", f"{float(q['gross_margin_pct']):.1f}%"))
                if rev:
                    rows.append(("營益率", f"{opm:.1f}%"))
            rows.append(("EPS", f"{float(q['eps']):.2f}"))
        elif emerging and (months or m):
            rows.append(("季毛利／EPS", "觀測站尚未見此檔綜合損益列"))
    # split 路徑已含底列；非 split 才補官方季報（上面 else 已處理）
    if split and q and not any(a == "EPS" for a, _ in rows):
        # 保底
        rows.append(("EPS", f"{float(q['eps']):.2f}"))
    try:
        from official_snapshots import valuation_plain_rows

        rows.extend(valuation_plain_rows(sid, path))
    except Exception:
        pass
    try:
        from industry_brief import stock_peer_plain_rows

        rows.extend(stock_peer_plain_rows(sid, path))
    except Exception:
        pass
    if not dense and not emerging and rows:
        rows.append(("價值", "點圖下「價值」→點開打橫看三張"))
    if not rows:
        if emerging:
            rows.append(("基本面", "興櫃月營收尚未同步到庫（櫃買 OpenAPI）"))
        else:
            rows.append(("基本面", "尚無月營收／季報"))
    return rows


def glance_fundamentals_rows(stock_id: str, db_path: str = None, *, skip_labels=()) -> list:
    """第一眼用的短基本面：月營收／增減（億元）、季報營收毛利。"""
    from tg_layout import kv_compact

    skip = {str(x) for x in (skip_labels or ())}
    return [
        kv_compact(lab, val)
        for lab, val in glance_fundamentals_plain(stock_id, db_path)
        if lab not in skip
    ]


def format_fundamentals_html(stock_id: str, db_path: str = None) -> str:
    path = db_path or get_db_path()
    sid = str(stock_id).strip()
    try:
        from universe import card_asset_type, etf_card_kind_label, is_etf_asset

        asset = card_asset_type(sid, path)
        if is_etf_asset(asset, sid):
            from tg_layout import title_line, kv_compact, section, join_sections

            kind = etf_card_kind_label(asset, sid)
            name = sid
            try:
                conn = sqlite3.connect(path)
                row = conn.execute(
                    "SELECT stock_name FROM stock_universe WHERE stock_id=?",
                    (sid,),
                ).fetchone()
                conn.close()
                if row and row[0]:
                    name = str(row[0])
            except Exception:
                name = sid
            kind_txt = f"{kind} ETF" if kind else "ETF"
            blocks = [title_line("ETF", sid, name)]
            blocks.append(
                section(
                    f"這檔是{kind_txt}，沒有公司月營收／季報毛利率。",
                    "公司本益不上卡。折溢價看收盤旁；配息只上已公告金額。",
                )
            )
            kv = []
            if kind:
                kv.append(kv_compact("類型", kind))
            try:
                from official_snapshots import etf_div_plain_rows, etf_nav_plain_rows

                kv.extend(kv_compact(a, b) for a, b in etf_nav_plain_rows(sid, path))
                kv.extend(kv_compact(a, b) for a, b in etf_div_plain_rows(sid, path))
            except Exception:
                pass
            if kv:
                blocks.append(section(*kv))
            return join_sections(*blocks)
    except Exception:
        pass
    try:
        ensure_stock_fundamentals(path, sid)
    except Exception:
        logger.debug("/fund ensure 月營收／季報略過", exc_info=True)
    m = get_latest_monthly(path, sid)
    q = get_latest_income(path, sid)
    if not m and not q:
        return f"⚠️ 尚無 <code>{sid}</code> 月營收／季報（官方尚未見此檔；查股會自動對已公告月補庫）。"
    name = (m or q or {}).get("stock_name") or sid
    face = ""
    try:
        from universe import listing_industry_face

        face = listing_industry_face(sid, path)
    except Exception:
        face = ""
    if not face:
        try:
            from stock_links import quote_market
            from wayne_db import listing_zh

            face = listing_zh(quote_market(sid, path))
        except Exception:
            face = ""
    title_name = f"{name}　{face}" if face else name
    from tg_layout import title_line, kv_compact, section, join_sections

    blocks = [title_line("基本面", sid, title_name)]
    if m:
        yyyymm = m["yyyymm"]
        try:
            from industry_brief import format_month_zh

            label = format_month_zh(yyyymm)
        except Exception:
            label = f"{yyyymm[:4]}/{yyyymm[4:]}"
        blocks.append(
            section(
                kv_compact("期間", label),
                kv_compact("月營收", format_yi(m.get("revenue") or 0)),
                kv_compact("較上月", format_yi(_mom_delta_k(m), signed=True)),
                kv_compact("較去年同月", format_yi(_yoy_delta_k(m), signed=True)),
                kv_compact("較去年累計", format_yi(_ytd_yoy_delta_k(m), signed=True)),
            )
        )
    if q:
        prev = prior_income(path, q)
        gm_note = ""
        try:
            from industry_brief import format_season_zh

            q_lab = format_season_zh(q["year"], q["season"])
            prev_lab = format_season_zh(prev["year"], prev["season"]) if prev else ""
        except Exception:
            q_lab = f"{q['year']}Q{q['season']}"
            prev_lab = f"{prev['year']}Q{prev['season']}" if prev else ""
        if prev and prev.get("gross_margin_pct") is not None:
            diff = q["gross_margin_pct"] - prev["gross_margin_pct"]
            gm_note = f"（較{prev_lab} {diff:+.1f}pt）"
        opm = (
            (q["operating_income"] / q["revenue"] * 100.0) if q.get("revenue") else 0.0
        )
        q_bits = [
            kv_compact("季報", q_lab),
            kv_compact("季營收", format_yi(q.get("revenue") or 0)),
            kv_compact("毛利", format_yi(q.get("gross_profit") or 0)),
            kv_compact("毛利率", f"{q['gross_margin_pct']:.1f}%{gm_note}"),
            kv_compact("營益率", f"{opm:.1f}%"),
        ]
        if q.get("non_operating") is not None:
            q_bits.append(kv_compact("營業外", format_yi(q.get("non_operating") or 0)))
        q_bits.extend(
            [
                kv_compact("EPS", f"{q['eps']:.2f}"),
                kv_compact("稅後淨利", format_yi(q.get("net_income") or 0)),
            ]
        )
        blocks.append(section(*q_bits))
    try:
        from official_snapshots import latest_valuation

        val = latest_valuation(sid, path) or {}
        if val.get("pe") is not None or val.get("pb") is not None:
            vbits = []
            if val.get("date"):
                vbits.append(kv_compact("本益資料日", str(val.get("date"))))
            if val.get("pe") is not None:
                vbits.append(kv_compact("本益比", f"{float(val['pe']):.2f}"))
            if val.get("pb") is not None:
                vbits.append(kv_compact("淨值比", f"{float(val['pb']):.2f}"))
            if val.get("dividend_yield") is not None:
                vbits.append(
                    kv_compact("殖利率", f"{float(val['dividend_yield']):.2f}%")
                )
            if vbits:
                blocks.append(section(*vbits))
    except Exception:
        pass
    try:
        from industry_brief import stock_peer_plain_rows

        peer_rows = stock_peer_plain_rows(sid, path)
    except Exception:
        peer_rows = []
    if peer_rows:
        blocks.append(section(*[kv_compact(a, b) for a, b in peer_rows]))
    try:
        from stock_links import yahoo_income_url

        yurl = yahoo_income_url(sid, path)
        blocks.append(f'<a href="{yurl}">奇摩損益表（人工核對用）</a>')
    except Exception:
        pass
    return join_sections(*blocks)


def hot_revenue_names(db_path: str, min_yoy: float = 20.0, min_mom: float = 0.0, limit: int = 12) -> List[Dict[str, Any]]:
    ensure_fundamentals_tables(db_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    latest = conn.execute("SELECT MAX(yyyymm) FROM monthly_revenue").fetchone()[0]
    if not latest:
        conn.close()
        return []
    rows = conn.execute(
        """
        SELECT stock_id, stock_name, yyyymm, yoy_pct, mom_pct, ytd_yoy_pct, revenue
        FROM monthly_revenue
        WHERE yyyymm=? AND yoy_pct >= ? AND yoy_pct <= 200 AND mom_pct >= ?
          AND revenue >= 5000
        ORDER BY yoy_pct DESC LIMIT ?
        """,
        (latest, min_yoy, min_mom, limit),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def format_hot_revenue_html(db_path: str) -> str:
    from stock_links import html_stock_anchor
    from tg_layout import join_dashed

    rows = hot_revenue_names(db_path)
    if not rows:
        return ""
    yyyymm = rows[0]["yyyymm"]
    try:
        from industry_brief import format_month_zh

        label = format_month_zh(yyyymm)
    except Exception:
        label = f"{yyyymm[:4]}/{yyyymm[4:]}"
    head = "\n".join(
        [
            "＝＝月營收轉強＝＝",
            str(label),
            "年增≥20%　且月增≥0",
        ]
    )
    body: list = []
    for r in rows:
        body.append("• " + html_stock_anchor(r["stock_id"], r["stock_name"], db_path))
        body.append(f"年增 {r['yoy_pct']:+.1f}%　月增 {r['mom_pct']:+.1f}%")
    return join_dashed(head, "\n".join(body))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    path = get_db_path()
    print(sync_fundamentals(path))
    print(format_fundamentals_html("2330", path))
    print(format_hot_revenue_html(path))
