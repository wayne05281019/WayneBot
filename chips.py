# ==============================================================================
# 三大法人籌碼：盤後寫入、歷史回補、三大法人買賣超表（含買賣超比／10日累計）
# 「主力」＝券商分點買超成本，不是這張表。這張只有外資／投信／自營，禁止叫主力。
# ==============================================================================
from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import requests

try:
    from config import get_db_path
except Exception:
    def get_db_path():
        return os.getenv("WAYNE_DB_PATH") or os.getenv("DB_PATH") or "data/wayne_market.db"

logger = logging.getLogger("WayneBot.Chips")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
}

# 20261217 官方實測：上市 T86 約 1340、上櫃約 880。低於這條就是斷檔，不准當成功。
MIN_TW_CHIPS = 1000
MIN_TP_CHIPS = 600
MIN_CHIP_NAMES = 1000
CHIP_FILLED_MIN = 100  # 與 import_health.MIN_CHIPS_NONZERO 對齊：達標就不重抓


class ChipsCoverageError(RuntimeError):
    """法人來源或落檔家數不夠。呼叫端不准把這次當成成功。"""

    def __init__(self, day: str, message: str, *, tw: int = 0, tpex: int = 0, written: int = 0):
        self.day = str(day or "")
        self.tw = int(tw or 0)
        self.tpex = int(tpex or 0)
        self.written = int(written or 0)
        super().__init__(message)


def _clean_int(val) -> int:
    s = str(val).replace(",", "").replace("+", "").replace("X", "").strip()
    if s in ("--", "-", "", "N/A", "null", "None"):
        return 0
    try:
        return int(float(s))
    except Exception:
        return 0


def _shares_to_lots(n: int) -> int:
    """T86／櫃買單位是股。1 張＝1000 股，四捨五入到張。

    舊寫法把 |股|<1000 原樣當張，6526 自營 -65 股會畫成 -65 張。
    """
    n = int(n)
    if n >= 0:
        return (n + 500) // 1000
    return -((-n + 500) // 1000)


def _pick_col(headers: List[str], row: list, keywords: List[str], fallback: Optional[int] = None, forbid: str = "") -> int:
    for i, h in enumerate(headers):
        hs = str(h)
        if forbid and forbid in hs:
            continue
        if all(k in hs for k in keywords):
            if i < len(row):
                return _clean_int(row[i])
    if fallback is not None and fallback < len(row):
        return _clean_int(row[fallback])
    return 0


def _pick_shares_opt(
    headers: List[str], row: list, keywords: List[str], *, forbid: str = ""
) -> Optional[int]:
    """欄位存在才取值；找不到欄就 None，不准拿淨額欄硬填。"""
    for i, h in enumerate(headers):
        hs = str(h)
        if forbid and forbid in hs:
            continue
        if all(k in hs for k in keywords):
            if i < len(row):
                return _clean_int(row[i])
            return None
    return None


def _sum_shares(*parts: Optional[int]) -> Optional[int]:
    if all(p is None for p in parts):
        return None
    return sum(int(p or 0) for p in parts)


def _lots_opt(shares: Optional[int]) -> Optional[int]:
    if shares is None:
        return None
    return _shares_to_lots(int(shares))


def _taipei_now() -> str:
    return datetime.now(ZoneInfo("Asia/Taipei")).isoformat(timespec="seconds")


def _tpex_fields_have_buy_sell(fields: Any) -> bool:
    names = [str(h) for h in (fields or [])]
    return any("買進" in h for h in names) and any("賣出" in h for h in names)


def parse_twse_t86(payload: dict) -> Dict[str, Dict[str, int]]:
    fields = payload.get("fields") or []
    data = payload.get("data") or []
    out: Dict[str, Dict[str, int]] = {}
    for r in data:
        if not r:
            continue
        sid = str(r[0]).strip()
        if not sid:
            continue
        foreign = _pick_col(fields, r, ["外陸資買賣超"], 4)
        trust = _pick_col(fields, r, ["投信買賣超"], 10)
        dealer = _pick_col(fields, r, ["自營商買賣超股數"], 11, forbid="外資自營")
        if dealer == 0:
            dealer = _pick_col(fields, r, ["自營商買賣超"], 11, forbid="外資自營")
        three = _pick_col(fields, r, ["三大法人買賣超"], None)
        f_lot, t_lot, d_lot = _shares_to_lots(foreign), _shares_to_lots(trust), _shares_to_lots(dealer)
        three_lot = _shares_to_lots(three) if three else (f_lot + t_lot + d_lot)
        foreign_buy = _lots_opt(
            _sum_shares(
                _pick_shares_opt(fields, r, ["外陸資買進"]),
                _pick_shares_opt(fields, r, ["外資自營商買進"]),
            )
        )
        foreign_sell = _lots_opt(
            _sum_shares(
                _pick_shares_opt(fields, r, ["外陸資賣出"]),
                _pick_shares_opt(fields, r, ["外資自營商賣出"]),
            )
        )
        trust_buy = _lots_opt(_pick_shares_opt(fields, r, ["投信買進"]))
        trust_sell = _lots_opt(_pick_shares_opt(fields, r, ["投信賣出"]))
        dealer_buy = _lots_opt(
            _sum_shares(
                _pick_shares_opt(fields, r, ["自營商買進", "自行買賣"], forbid="外資自營"),
                _pick_shares_opt(fields, r, ["自營商買進", "避險"], forbid="外資自營"),
            )
        )
        dealer_sell = _lots_opt(
            _sum_shares(
                _pick_shares_opt(fields, r, ["自營商賣出", "自行買賣"], forbid="外資自營"),
                _pick_shares_opt(fields, r, ["自營商賣出", "避險"], forbid="外資自營"),
            )
        )
        out[sid] = {
            "foreign_net": f_lot,
            "trust_net": t_lot,
            "dealer_net": d_lot,
            "three_net": three_lot,
            "foreign_buy": foreign_buy,
            "foreign_sell": foreign_sell,
            "trust_buy": trust_buy,
            "trust_sell": trust_sell,
            "dealer_buy": dealer_buy,
            "dealer_sell": dealer_sell,
            "source": "twse_t86",
        }
    return out


def _tpex_buy_sell(fields: Any, r: list) -> Dict[str, Optional[int]]:
    empty = {
        "foreign_buy": None,
        "foreign_sell": None,
        "trust_buy": None,
        "trust_sell": None,
        "dealer_buy": None,
        "dealer_sell": None,
    }
    if not _tpex_fields_have_buy_sell(fields) or len(r) < 24:
        return empty
    return {
        "foreign_buy": _lots_opt(_clean_int(r[2])),
        "foreign_sell": _lots_opt(_clean_int(r[3])),
        "trust_buy": _lots_opt(_clean_int(r[11])),
        "trust_sell": _lots_opt(_clean_int(r[12])),
        "dealer_buy": _lots_opt(_clean_int(r[20])),
        "dealer_sell": _lots_opt(_clean_int(r[21])),
    }


def parse_tpex_t86(payload: dict) -> Dict[str, Dict[str, int]]:
    out: Dict[str, Dict[str, int]] = {}
    tables = payload.get("tables") or []
    if tables and isinstance(tables[0], dict):
        for tb in tables:
            fields = tb.get("fields") or []
            for r in tb.get("data") or []:
                if not r or len(r) < 5:
                    continue
                sid = str(r[0]).strip()
                if not sid or not sid[0].isdigit():
                    continue
                if len(r) >= 24:
                    foreign, trust, dealer, three = _clean_int(r[4]), _clean_int(r[13]), _clean_int(r[22]), _clean_int(r[23])
                else:
                    foreign = _clean_int(r[4])
                    trust = _clean_int(r[13]) if len(r) > 13 else 0
                    dealer = _clean_int(r[22]) if len(r) > 22 else 0
                    three = _clean_int(r[-1])
                f_lot, t_lot, d_lot = _shares_to_lots(foreign), _shares_to_lots(trust), _shares_to_lots(dealer)
                detail = _tpex_buy_sell(fields, r)
                out[sid] = {
                    "foreign_net": f_lot,
                    "trust_net": t_lot,
                    "dealer_net": d_lot,
                    "three_net": _shares_to_lots(three) if three else (f_lot + t_lot + d_lot),
                    **detail,
                    "source": "tpex_t86",
                }
        return out

    fields = payload.get("fields") or []
    if not isinstance(fields, list):
        fields = []
    data = payload.get("aaData") or payload.get("data") or []
    if data and isinstance(data[0], dict):
        for item in data:
            sid = str(item.get("SecuritiesCompanyCode") or item.get("code") or "").strip()
            if not sid:
                continue
            foreign = _clean_int(item.get("ForeignerNetBuySell") or 0)
            trust = _clean_int(item.get("InvestmentTrustNetBuySell") or 0)
            dealer = _clean_int(item.get("DealerNetBuySell") or 0)
            out[sid] = {
                "foreign_net": _shares_to_lots(foreign),
                "trust_net": _shares_to_lots(trust),
                "dealer_net": _shares_to_lots(dealer),
                "three_net": _shares_to_lots(foreign) + _shares_to_lots(trust) + _shares_to_lots(dealer),
                "foreign_buy": None,
                "foreign_sell": None,
                "trust_buy": None,
                "trust_sell": None,
                "dealer_buy": None,
                "dealer_sell": None,
                "source": "tpex_t86",
            }
        return out
    for r in data:
        if not r or len(r) < 8:
            continue
        sid = str(r[0]).strip()
        foreign = _clean_int(r[4])
        trust = _clean_int(r[10]) if len(r) > 10 else 0
        dealer = _clean_int(r[13]) if len(r) > 13 else 0
        f_lot, t_lot, d_lot = _shares_to_lots(foreign), _shares_to_lots(trust), _shares_to_lots(dealer)
        detail = _tpex_buy_sell(fields, r)
        out[sid] = {
            "foreign_net": f_lot,
            "trust_net": t_lot,
            "dealer_net": d_lot,
            "three_net": f_lot + t_lot + d_lot,
            **detail,
            "source": "tpex_t86",
        }
    return out


def roc_date(yyyymmdd: str) -> str:
    return f"{int(yyyymmdd[:4]) - 1911}/{yyyymmdd[4:6]}/{yyyymmdd[6:]}"


def _payload_closed(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    stat = str(payload.get("stat") or "")
    return "沒有符合" in stat or "很抱歉" in stat


def _get_json(session: requests.Session, url: str, *, tries: int = 3) -> Optional[dict]:
    """來源偶發 5xx／空包就重試。最後仍失敗回 None，並留下錯誤，不准假裝抓到了。"""
    last: Any = None
    for i in range(max(1, int(tries))):
        try:
            resp = session.get(url, timeout=40)
            if resp.status_code != 200:
                last = f"HTTP {resp.status_code}"
            else:
                body = resp.json()
                if isinstance(body, dict):
                    return body
                last = "非 JSON 物件"
        except Exception as e:
            last = e
        if i + 1 < tries:
            time.sleep(0.4 * (i + 1))
    logger.error("法人來源失敗 %s：%s", url.split("?")[0], last)
    return None


def fetch_chips_for_date(
    session: requests.Session,
    yyyymmdd: str,
    *,
    min_tw: int = MIN_TW_CHIPS,
    min_tpex: int = MIN_TP_CHIPS,
    tries: int = 3,
) -> Dict[str, Dict[str, int]]:
    """上市＋上櫃都要達全市場家數才回傳。一邊不夠就丟 ChipsCoverageError，不准回個位數當成功。"""
    day = str(yyyymmdd or "").replace("-", "")[:8]
    tw_url = f"https://www.twse.com.tw/rwd/zh/fund/T86?date={day}&selectType=ALLBUT0999&response=json"
    tw_payload = _get_json(session, tw_url, tries=tries)
    tw_map = parse_twse_t86(tw_payload) if isinstance(tw_payload, dict) else {}
    roc = roc_date(day)
    yyyy, mm, dd = day[:4], day[4:6], day[6:]
    two_urls = [
        f"https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?date={yyyy}/{mm}/{dd}&type=Daily&id=&response=json",
        (
            "https://www.tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php"
            f"?l=zh-tw&d={roc}&se=EW&t=D&_={int(time.time() * 1000)}"
        ),
    ]
    tp_payload = None
    tp_map: Dict[str, Dict[str, int]] = {}
    for two_url in two_urls:
        payload = _get_json(session, two_url, tries=tries)
        parsed = parse_tpex_t86(payload) if isinstance(payload, dict) else {}
        if payload is not None:
            tp_payload = payload
        if len(parsed) > len(tp_map):
            tp_map = parsed
        if len(tp_map) >= int(min_tpex):
            break
    n_tw, n_tp = len(tw_map), len(tp_map)
    tw_closed = _payload_closed(tw_payload)
    tp_closed = _payload_closed(tp_payload)
    if n_tw < int(min_tw) or n_tp < int(min_tpex):
        if tw_closed and tp_closed and n_tw == 0 and n_tp == 0:
            logger.info("法人 %s 兩邊官方都說沒有資料，當休市", day)
            return {}
        msg = f"法人 {day} 未達全市場：上市 {n_tw}/{min_tw}、上櫃 {n_tp}/{min_tpex}"
        logger.error(msg)
        raise ChipsCoverageError(day, msg, tw=n_tw, tpex=n_tp)
    merged = dict(tw_map)
    merged.update(tp_map)
    logger.info("法人 %s 上市 %s 檔、上櫃 %s 檔，合併 %s 檔", day, n_tw, n_tp, len(merged))
    return merged


def _connect(db_path: str, *, timeout_s: float = 30.0, busy_ms: int = 30000) -> sqlite3.Connection:
    """寫籌碼要等 busy：開機／早報窗常跟海選搶鎖，不准立刻 locked 炸掉。"""
    conn = sqlite3.connect(str(db_path), timeout=max(30.0, float(timeout_s)))
    try:
        conn.execute(f"PRAGMA busy_timeout={int(busy_ms)}")
        conn.execute("PRAGMA journal_size_limit=67108864")
    except sqlite3.Error:
        pass
    return conn


def _readonly_connect(db_path: str, *, timeout_s: float = 15.0) -> sqlite3.Connection:
    """純唯讀連線：不准 PRAGMA 寫入、不准建表。"""
    from urllib.parse import quote

    path = os.path.abspath(str(db_path))
    uri = "file:" + quote(path, safe="/") + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=max(1.0, float(timeout_s)))


def _chip_day_keys(day: str) -> Tuple[str, str]:
    compact = str(day or "").replace("-", "")[:8]
    dashed = compact
    if len(compact) == 8 and compact.isdigit():
        dashed = f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
    return compact, dashed


def _has_daily_inst_detail(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_inst_detail'"
    ).fetchone()
    return bool(row)


def ensure_daily_inst_detail_table(conn: sqlite3.Connection) -> None:
    """建表入口：開機／自癒／fuse_end 補齊明確呼叫。低層 upsert 不准偷偷建表。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_inst_detail (
            date TEXT NOT NULL,
            stock_id TEXT NOT NULL,
            foreign_buy REAL,
            foreign_sell REAL,
            foreign_net REAL,
            trust_buy REAL,
            trust_sell REAL,
            trust_net REAL,
            dealer_buy REAL,
            dealer_sell REAL,
            dealer_net REAL,
            source TEXT,
            updated_at TEXT,
            PRIMARY KEY(date, stock_id)
        )
        """
    )


def ensure_daily_inst_detail_table_at(db_path: str) -> bool:
    """路徑版建表；失敗記 warning，回 False。"""
    path = str(db_path or "")
    if not path:
        logger.warning("確保 daily_inst_detail 表失敗：無資料庫路徑")
        return False
    conn = None
    try:
        conn = _connect(path)
        ensure_daily_inst_detail_table(conn)
        conn.commit()
        return True
    except sqlite3.Error as exc:
        logger.warning("確保 daily_inst_detail 表失敗 path=%s：%s", path, exc)
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass


def _inst_detail_row_count(conn: sqlite3.Connection, date_str: str) -> int:
    """該日 daily_inst_detail 具買賣張明細的列數。表不存在回 -1。"""
    if not _has_daily_inst_detail(conn):
        return -1
    compact, dashed = _chip_day_keys(date_str)
    row = conn.execute(
        """
        SELECT COUNT(*) FROM daily_inst_detail
        WHERE date IN (?, ?)
          AND (
            COALESCE(foreign_buy,0)+COALESCE(foreign_sell,0)
            +COALESCE(trust_buy,0)+COALESCE(trust_sell,0)
            +COALESCE(dealer_buy,0)+COALESCE(dealer_sell,0)
          ) > 0
        """,
        (compact, dashed),
    ).fetchone()
    return int(row[0] or 0) if row else 0


def _inst_detail_filled(
    conn: sqlite3.Connection,
    date_str: str,
    *,
    min_rows: int = CHIP_FILLED_MIN,
) -> bool:
    """買賣明細是否齊。表存在但列不足／查詢例外＝未齊並記 warning。

    表不存在於 sqlite_master 回 False（正式庫自癒用）。舊庫無表跳過
    只准在 backfill_chips(skip_filled=True) 退回淨張判斷，不走這條當已齊。
    """
    try:
        n = _inst_detail_row_count(conn, date_str)
    except sqlite3.Error as exc:
        logger.warning("讀 daily_inst_detail 失敗 date=%s：%s", date_str, exc)
        return False
    if n < 0:
        return False
    if n < int(min_rows):
        logger.warning(
            "daily_inst_detail 未齊 date=%s rows=%s min=%s",
            date_str,
            n,
            min_rows,
        )
        return False
    return True


def inst_detail_covers_date(
    db_path: str,
    date_str: str,
    *,
    min_rows: int = CHIP_FILLED_MIN,
) -> bool:
    """路徑版：fuse_end 日是否已有合理筆數買賣張明細。

    表存在但缺列／查詢例外＝未齊並記 warning，不准靜默當已齊。
    """
    path = str(db_path or get_db_path() or "")
    day = str(date_str or "").replace("-", "")[:8]
    if not path or len(day) != 8:
        return True
    conn = None
    try:
        conn = _connect(path)
        return _inst_detail_filled(conn, day, min_rows=min_rows)
    except sqlite3.Error as exc:
        logger.warning("讀 daily_inst_detail 失敗 date=%s：%s", day, exc)
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass


def inst_detail_heal_gap_readonly(
    db_path: str,
    date_str: str,
    *,
    min_rows: int = CHIP_FILLED_MIN,
) -> Tuple[bool, bool]:
    """純唯讀：(明細已齊, 日K已有淨張)。不建表、不改 SQLite 檔。"""
    path = str(db_path or "")
    day = str(date_str or "").replace("-", "")[:8]
    if not path or not os.path.isfile(path) or len(day) != 8:
        return True, False
    conn = None
    try:
        conn = _readonly_connect(path)
        covers = _inst_detail_filled(conn, day, min_rows=min_rows)
        try:
            nets = _chip_nonzero(conn, day)
        except sqlite3.Error:
            nets = 0
        return bool(covers), int(nets) >= int(min_rows)
    except sqlite3.Error as exc:
        logger.warning("唯讀檢查法人明細缺漏失敗 date=%s：%s", day, exc)
        return False, False
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass


def _opt_chip_num(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def upsert_daily_inst_detail(
    conn: sqlite3.Connection,
    yyyymmdd: str,
    chips: Dict[str, Dict[str, Any]],
) -> int:
    """寫入買賣原值明細。表不在 sqlite_master 就記 warning 回 0，不准偷偷建表。"""
    if not chips:
        logger.warning("法人買賣明細無資料可寫 date=%s", yyyymmdd)
        return 0
    if not _has_daily_inst_detail(conn):
        logger.warning(
            "daily_inst_detail 表不存在，略過寫入 date=%s", yyyymmdd
        )
        return 0
    day = str(yyyymmdd or "").replace("-", "")[:8]
    now = _taipei_now()
    n = 0
    for sid, c in chips.items():
        stock_id = str(sid or "").strip()
        if not stock_id:
            continue
        conn.execute(
            """
            INSERT OR REPLACE INTO daily_inst_detail(
                date, stock_id,
                foreign_buy, foreign_sell, foreign_net,
                trust_buy, trust_sell, trust_net,
                dealer_buy, dealer_sell, dealer_net,
                source, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                day,
                stock_id,
                _opt_chip_num(c.get("foreign_buy")),
                _opt_chip_num(c.get("foreign_sell")),
                _opt_chip_num(c.get("foreign_net")),
                _opt_chip_num(c.get("trust_buy")),
                _opt_chip_num(c.get("trust_sell")),
                _opt_chip_num(c.get("trust_net")),
                _opt_chip_num(c.get("dealer_buy")),
                _opt_chip_num(c.get("dealer_sell")),
                _opt_chip_num(c.get("dealer_net")),
                str(c.get("source") or ""),
                now,
            ),
        )
        n += 1
    return n


def apply_chips_to_quotes(db_path: str, yyyymmdd: str, chips: Dict[str, Dict[str, int]]) -> int:
    if not chips:
        return 0
    day = str(yyyymmdd or "").replace("-", "")[:8]
    compact, dashed = _chip_day_keys(day)
    last_err: Optional[BaseException] = None
    for attempt in range(6):
        conn = None
        try:
            conn = _connect(db_path)
            cur = conn.cursor()
            updated = 0
            for sid, c in chips.items():
                cur.execute(
                    """UPDATE daily_quotes SET foreign_net=?, trust_net=?, dealer_net=?
                       WHERE stock_id=? AND date IN (?, ?)""",
                    (
                        int(c.get("foreign_net", 0) or 0),
                        int(c.get("trust_net", 0) or 0),
                        int(c.get("dealer_net", 0) or 0),
                        sid,
                        compact,
                        dashed,
                    ),
                )
                updated += cur.rowcount
            upsert_daily_inst_detail(conn, day, chips)
            conn.commit()
            return updated
        except sqlite3.OperationalError as e:
            last_err = e
            if "locked" not in str(e).lower():
                raise
            time.sleep(0.35 * (attempt + 1))
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
    if last_err is not None:
        raise last_err
    return 0


def update_chips_for_date(
    db_path: str,
    yyyymmdd: str,
    session: Optional[requests.Session] = None,
    *,
    min_names: int = MIN_CHIP_NAMES,
) -> int:
    """寫進 daily_quotes 既有列（同鍵覆蓋，不新增列、不改表）。家數不夠就丟錯。"""
    sess = session or requests.Session()
    sess.headers.update(HEADERS)
    day = str(yyyymmdd or "").replace("-", "")[:8]
    chips = fetch_chips_for_date(sess, day)
    if not chips:
        logger.warning("法人 %s 官方無資料，不寫庫", day)
        return 0
    n = apply_chips_to_quotes(db_path, day, chips)
    logger.info("籌碼寫入 %s：API %s 檔，更新 quotes %s 列", day, len(chips), n)
    if n < int(min_names):
        msg = f"法人 {day} 抓到 {len(chips)} 檔，只寫進 {n} 列（日K沒有全市場列，不能當成功）"
        logger.error(msg)
        raise ChipsCoverageError(day, msg, tw=len(chips), written=n)
    return n


def _chip_nonzero(conn: sqlite3.Connection, day: str) -> int:
    compact, dashed = _chip_day_keys(day)
    row = conn.execute(
        """
        SELECT COUNT(*) FROM daily_quotes
        WHERE date IN (?, ?)
          AND (ABS(COALESCE(foreign_net,0))+ABS(COALESCE(trust_net,0))+ABS(COALESCE(dealer_net,0)))>0
        """,
        (compact, dashed),
    ).fetchone()
    return int(row[0] or 0) if row else 0


def check_institutional_coverage(
    db_path: str,
    yyyymmdd: str,
    *,
    min_ratio: float = 0.8,
    min_names: int = MIN_CHIP_NAMES,
    baseline_days: int = 5,
) -> Dict[str, Any]:
    """交易日法人家數對前幾個正常日的中位數。不夠就是 ALERT，休市是 SKIP。"""
    day = str(yyyymmdd or "").replace("-", "")[:8]
    out: Dict[str, Any] = {
        "date": day,
        "expected_baseline": 0,
        "actual_count": 0,
        "coverage_ratio": 0.0,
        "status": "ALERT",
        "message": "",
    }
    if len(day) != 8:
        out["status"] = "SKIP"
        out["message"] = "日期無效，不判法人覆蓋"
        return out
    try:
        from trading_calendar import is_tw_open_calendar_day

        open_day = bool(is_tw_open_calendar_day(day))
    except Exception:
        open_day = datetime_weekday_open(day)
    if not open_day:
        out["status"] = "SKIP"
        out["message"] = f"{day} 非交易日，不報法人斷檔"
        return out
    path = db_path or get_db_path()
    conn = sqlite3.connect(path, timeout=15.0)
    try:
        actual = _chip_nonzero(conn, day)
        rows = conn.execute(
            """
            SELECT replace(date,'-','') AS d,
                   SUM(CASE WHEN (ABS(COALESCE(foreign_net,0))+ABS(COALESCE(trust_net,0))+ABS(COALESCE(dealer_net,0)))>0
                        THEN 1 ELSE 0 END) AS n
            FROM daily_quotes
            WHERE replace(date,'-','') < ?
            GROUP BY d
            ORDER BY d DESC
            LIMIT 40
            """,
            (day,),
        ).fetchall()
    finally:
        conn.close()
    normals = [int(n or 0) for _d, n in rows if int(n or 0) >= int(min_names)]
    normals = normals[: max(1, int(baseline_days))]
    baseline = 0
    if normals:
        ordered = sorted(normals)
        baseline = int(ordered[len(ordered) // 2])
    ratio = (actual / baseline) if baseline else (1.0 if actual >= int(min_names) else 0.0)
    status = "OK"
    if actual < int(min_names) or (baseline and actual < baseline * float(min_ratio)):
        status = "ALERT"
    if status == "ALERT":
        message = (
            f"{day} 法人 {actual} 檔，基準 {baseline}，覆蓋 {ratio:.0%}，低於門檻"
        )
        logger.error(message)
    else:
        message = f"{day} 法人 {actual} 檔，基準 {baseline}，覆蓋 {ratio:.0%}"
        logger.info(message)
    out.update({
        "expected_baseline": baseline,
        "actual_count": actual,
        "coverage_ratio": round(ratio, 4),
        "status": status,
        "message": message,
    })
    return out


def datetime_weekday_open(day: str) -> bool:
    try:
        from datetime import datetime as _dt

        return _dt.strptime(day, "%Y%m%d").weekday() < 5
    except ValueError:
        return False


def backfill_chips(
    db_path: str = None,
    days: int = 30,
    sleep_s: float = 0.45,
    *,
    skip_filled: bool = True,
    min_filled: int = CHIP_FILLED_MIN,
    max_fetch: Optional[int] = None,
    max_dates: Optional[int] = 5,
) -> Dict[str, Any]:
    path = db_path or get_db_path()
    conn = _connect(path)
    try:
        seen = set()
        dates: List[str] = []
        for r in conn.execute(
            "SELECT DISTINCT date FROM daily_quotes ORDER BY date DESC LIMIT ?",
            (days,),
        ):
            d = str(r[0] or "").replace("-", "")[:8]
            if d and d not in seen:
                seen.add(d)
                dates.append(d)
        filled_n = {d: _chip_nonzero(conn, d) for d in dates} if skip_filled else {}
        # 無表最小舊庫：退回僅依淨張判斷，不阻擋 skip_filled 跳過。
        # 表已存在：該日明細不足＝未齊，必須再抓。
        has_detail_table = _has_daily_inst_detail(conn) if skip_filled else False
        detail_ok = (
            {
                d: (
                    True
                    if not has_detail_table
                    else _inst_detail_filled(conn, d, min_rows=min_filled)
                )
                for d in dates
            }
            if skip_filled
            else {}
        )
    finally:
        conn.close()
    sess = requests.Session()
    sess.headers.update(HEADERS)
    total = 0
    done = []
    failed: List[str] = []
    skipped: List[str] = []
    deferred: List[str] = []
    fetched = 0
    wrote_any = False
    work_cap = None if max_dates is None else max(0, int(max_dates))
    fetch_cap = None if max_fetch is None else max(0, int(max_fetch))
    for d in dates:
        if (
            skip_filled
            and int(filled_n.get(d) or 0) >= int(min_filled)
            and detail_ok.get(d)
        ):
            skipped.append(d)
            done.append((d, 0))
            continue
        if work_cap is not None and fetched >= work_cap:
            deferred.append(d)
            continue
        if fetch_cap is not None and fetched >= fetch_cap:
            deferred.append(d)
            continue
        try:
            n = update_chips_for_date(path, d, sess)
        except ChipsCoverageError as e:
            logger.error("法人回補 %s 未達全市場：%s", d, e)
            failed.append(str(d))
            n = 0
        total += n
        done.append((d, n))
        fetched += 1
        wrote_any = True
        logger.info("法人回補進度 %s 本輪已抓 %s 日 寫入 %s 列", d, fetched, n)
        if sleep_s:
            time.sleep(sleep_s)
    if wrote_any and sleep_s:
        time.sleep(min(0.5, max(0.2, float(sleep_s))))
    sector = {"ok": True, "dates": [], "written": 0}
    try:
        from money_flow import recompute_sector_flow, sector_flow_missing_dates

        missing = sector_flow_missing_dates(path, dates)
        affected = []
        for day, n in done:
            if int(n or 0) > 0 and day not in affected:
                affected.append(day)
        todo = []
        for day in missing + affected:
            if day not in todo:
                todo.append(day)
        written = recompute_sector_flow(path, dates=todo) if todo else 0
        sector = {"ok": True, "dates": todo, "written": written}
        logger.info("法人回補後產業資金重算 dates=%s written=%s", len(todo), written)
    except Exception as exc:
        sector = {"ok": False, "dates": [], "written": 0, "error": str(exc)[:160]}
        logger.warning("法人回補後產業資金重算失敗：%s", exc)
    return {
        "dates": len(dates),
        "updated_rows": total,
        "detail": done[:8],
        "failed_dates": failed[:12],
        "failed_n": len(failed),
        "skipped_n": len(skipped),
        "skipped_dates": skipped[:12],
        "deferred_n": len(deferred),
        "fetched_n": fetched,
        "ok": not failed,
        "sector_flow": sector,
    }


def major_player_rows(db_path: str, stock_id: str, limit: int = 15) -> List[Dict[str, Any]]:
    sid = str(stock_id).strip()
    need = max(int(limit), 1) + 10
    conn = sqlite3.connect(db_path, timeout=30.0)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        cur = conn.cursor()
        cur.execute(
            """SELECT date, stock_name, close, volume, foreign_net, trust_net, dealer_net
               FROM daily_quotes WHERE stock_id=? ORDER BY date DESC LIMIT ?""",
            (sid, need),
        )
        raw = list(reversed(cur.fetchall()))
        ready = None
        if raw:
            try:
                from chip_tape import dates_with_market_t86

                ready = dates_with_market_t86(conn, [r[0] for r in raw])
            except Exception:
                ready = None
    finally:
        conn.close()
    if not raw:
        return []
    window: List[int] = []
    acc = 0
    built = []
    for date, sname, close, vol, f, t, d in raw:
        three = int(f or 0) + int(t or 0) + int(d or 0)
        window.append(three)
        acc += three
        if len(window) > 10:
            acc -= window.pop(0)
        vol_i = int(vol or 0)
        ratio = round(three / vol_i * 100.0, 1) if vol_i > 0 else 0.0
        built.append({
            "date": date, "stock_name": sname, "close": close, "volume": vol_i,
            "foreign_net": int(f or 0), "trust_net": int(t or 0), "dealer_net": int(d or 0),
            "three_net": three, "ratio_pct": ratio, "acc_10d": acc,
        })
    built.reverse()
    if ready:
        while built and str(built[0].get("date") or "") not in ready:
            built.pop(0)
    elif ready is not None:
        built = []
    return built[:limit]


def _looks_like_share_as_lot(volume: int, three_net: int, *, vol_mult: int = 3) -> bool:
    """舊寫法把 |股|<1000 原樣當張：合計約 50–999 且遠大於當日成交量。

    vol_mult=3：掃描／重抓門檻。vol_mult=20：離線先歸零的嚴門檻（避免誤清真張數）。
    """
    three = abs(int(three_net or 0))
    vol = int(volume or 0)
    return 50 <= three <= 999 and three > max(vol, 1) * max(1, int(vol_mult))


def _share_as_lot_verified_path(db_path: str) -> str:
    """與 SQLite 同目錄的輕量標記檔；不改既有資料表。"""
    p = Path(str(db_path or ""))
    return str(p.with_name(p.name + ".share_as_lot_verified.json"))


def load_share_as_lot_verified_dates(db_path: str) -> List[str]:
    path = _share_as_lot_verified_path(db_path)
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return []
    days = raw.get("dates") if isinstance(raw, dict) else raw
    out: List[str] = []
    seen = set()
    for item in days or []:
        day = str(item or "").replace("-", "")[:8]
        if len(day) == 8 and day.isdigit() and day not in seen:
            seen.add(day)
            out.append(day)
    return out


def mark_share_as_lot_verified_dates(db_path: str, dates: List[str]) -> List[str]:
    """把已官方重抓仍觸發 ×3 的日期記成豁免；同日不重複。"""
    path = str(db_path or "")
    if not path:
        return []
    have = set(load_share_as_lot_verified_dates(path))
    added: List[str] = []
    for item in dates or []:
        day = str(item or "").replace("-", "")[:8]
        if len(day) != 8 or not day.isdigit() or day in have:
            continue
        have.add(day)
        added.append(day)
    if not added:
        return []
    payload = {
        "dates": sorted(have),
        "updated_at": datetime.now(ZoneInfo("Asia/Taipei")).isoformat(timespec="seconds"),
    }
    dest = Path(_share_as_lot_verified_path(path))
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(str(tmp), str(dest))
    except OSError:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        logger.warning("法人殘值豁免標記寫入失敗 path=%s", dest)
        return []
    return added


def dates_with_share_as_lot_residue(
    db_path: str,
    *,
    since_ymd: str = "20260101",
    ignore_verified: bool = False,
) -> List[str]:
    """回傳仍有「股當張」列的交易日（上市＋上櫃 daily_quotes）。"""
    path = db_path or get_db_path()
    since = str(since_ymd or "20260101").replace("-", "")[:8]
    if not path or not os.path.isfile(path):
        return []
    conn = sqlite3.connect(path, timeout=8.0)
    try:
        rows = conn.execute(
            """
            SELECT replace(date,'-',''), volume,
                   COALESCE(foreign_net,0)+COALESCE(trust_net,0)+COALESCE(dealer_net,0)
            FROM daily_quotes
            WHERE replace(date,'-','') >= ?
            """,
            (since,),
        ).fetchall()
    finally:
        conn.close()
    days: List[str] = []
    seen = set()
    for d, vol, three in rows:
        day = str(d or "").replace("-", "")[:8]
        if len(day) != 8 or day in seen:
            continue
        if _looks_like_share_as_lot(int(vol or 0), int(three or 0)):
            seen.add(day)
            days.append(day)
    days.sort()
    if not ignore_verified:
        skip = set(load_share_as_lot_verified_dates(path))
        if skip:
            days = [d for d in days if d not in skip]
    return days


def scrub_share_as_lot_residue_offline(db_path: str) -> int:
    """離線先把「幾乎不可能是真張數」的法人欄歸零，避免話筒再秀 -382 張這種錯。

    嚴門檻（合計 ≫ 量×20）。真張數近窗仍靠官方重抓覆寫。
    """
    path = db_path or get_db_path()
    if not path or not os.path.isfile(path):
        return 0
    conn = sqlite3.connect(path, timeout=30.0)
    n = 0
    try:
        rows = conn.execute(
            """
            SELECT rowid, volume,
                   COALESCE(foreign_net,0)+COALESCE(trust_net,0)+COALESCE(dealer_net,0)
            FROM daily_quotes
            WHERE ABS(COALESCE(foreign_net,0))+ABS(COALESCE(trust_net,0))+ABS(COALESCE(dealer_net,0)) > 0
            """
        ).fetchall()
        for rowid, vol, three in rows:
            if not _looks_like_share_as_lot(int(vol or 0), int(three or 0), vol_mult=20):
                continue
            conn.execute(
                """
                UPDATE daily_quotes
                SET foreign_net=0, trust_net=0, dealer_net=0
                WHERE rowid=?
                """,
                (rowid,),
            )
            n += 1
        if n:
            conn.commit()
    finally:
        conn.close()
    if n:
        logger.warning("籌碼股當張殘值離線歸零 %s 列（待官方重抓覆寫）", n)
    return n


def rebake_share_as_lot_chip_dates(
    db_path: str = None,
    *,
    since_ymd: str = "20260101",
    sleep_s: float = 0.45,
    max_dates: int = 5,
    ignore_verified: bool = False,
) -> Dict[str, Any]:
    """對仍有股當張殘值的交易日，整日重抓上市＋上櫃 T86 覆寫成張。

    單日仍 locked／busy（重試用盡）不准整段中止；記失敗日、續下一日。
    官方重抓成功後若低量股仍觸發 ×3，記豁免，開機不再重寫。
    ignore_verified=True 時略過豁免、強制再驗。
    """
    path = db_path or get_db_path()
    days = dates_with_share_as_lot_residue(
        path, since_ymd=since_ymd, ignore_verified=ignore_verified
    )
    if max_dates > 0:
        days = days[-int(max_dates) :]
    sess = requests.Session()
    sess.headers.update(HEADERS)
    total = 0
    done: List[Tuple[str, int]] = []
    failed: List[str] = []
    for i, d in enumerate(days):
        try:
            n = update_chips_for_date(path, d, sess)
            total += n
            done.append((d, n))
            logger.info("法人殘值日重抓進度 %s %s/%s 寫入 %s 列", d, i + 1, len(days), n)
        except sqlite3.OperationalError as e:
            msg = str(e).lower()
            if "locked" not in msg and "busy" not in msg:
                raise
            logger.warning("法人殘值日 %s 寫入仍 locked，續下一日：%s", d, e)
            failed.append(str(d))
        if i < len(days) - 1:
            time.sleep(max(0.0, float(sleep_s)))
    left_raw = dates_with_share_as_lot_residue(
        path, since_ymd=since_ymd, ignore_verified=True
    )
    left_raw_set = set(left_raw)
    exempt = [
        d for d, n in done if int(n or 0) > 0 and str(d) in left_raw_set
    ]
    if exempt and not ignore_verified:
        mark_share_as_lot_verified_dates(path, exempt)
    left = dates_with_share_as_lot_residue(
        path, since_ymd=since_ymd, ignore_verified=ignore_verified
    )
    return {
        "dates": len(days),
        "updated_rows": total,
        "detail": done[:12],
        "failed_dates": failed[:12],
        "failed_n": len(failed),
        "still_residue_dates": len(left),
        "exempted_n": len(exempt),
    }


def load_major_player_rows(db_path: str, stock_id: str, limit: int = 15, allow_fetch: bool = True) -> List[Dict[str, Any]]:
    """讀籌碼列；近日全 0、或列上仍像「股當張」殘值時，允許連網才回補 T86。

    看這檔出圖不要連網（allow_fetch=False），否則會卡住後面的圖。
    """
    path = db_path or get_db_path()
    sid = str(stock_id).strip()
    rows = major_player_rows(path, sid, limit=limit)
    if allow_fetch and rows:
        recent = rows[:5]
        need_latest = all(int(r.get("three_net") or 0) == 0 for r in recent)
        stale_days = [
            str(r.get("date") or "").replace("-", "")[:8]
            for r in rows
            if _looks_like_share_as_lot(int(r.get("volume") or 0), int(r.get("three_net") or 0))
        ]
        stale_days = [d for d in dict.fromkeys(stale_days) if len(d) == 8]
        if need_latest or stale_days:
            try:
                if need_latest:
                    from quote_integrity import db_as_of_trading_date

                    latest = db_as_of_trading_date(path)
                    if latest:
                        update_chips_for_date(path, str(latest))
                for day in stale_days[:8]:
                    update_chips_for_date(path, day)
            except Exception as e:
                logger.warning("即時回補籌碼失敗: %s", e)
            rows = major_player_rows(path, sid, limit=limit)
    return rows


def fetch_major_player_html(stock_id: str, db_path: str = None, limit: int = 15) -> str:
    path = db_path or get_db_path()
    sid = str(stock_id).strip()
    rows = load_major_player_rows(path, sid, limit=limit)
    return format_major_player_html(rows, sid) if rows else ""


def format_major_player_html(rows: List[Dict[str, Any]], stock_id: str) -> str:
    if not rows:
        return f"⚠️ 找不到 {stock_id} 的三大法人買賣超（請先完成盤後法人回補）。"
    name = rows[0].get("stock_name") or stock_id
    try:
        from stock_links import html_stock_anchor

        title = html_stock_anchor(stock_id, name)
    except Exception:
        title = f"{stock_id} {name}"
    lines = [
        f"📊 <b>【三大法人買賣超】{title}</b>",
        "完整虛線格子見下一則圖（外資／投信／自營分欄，避免對不齊）。",
        "買賣超＝本檔三大法人合計（張），不是成交量、不是季營收；超比＝法人合計／成交量。",
    ]
    return "\n".join(lines)


def _fmt_ymd_short(date_val) -> str:
    d = str(date_val or "").replace("-", "")
    if len(d) == 8 and d.isdigit():
        return f"{int(d[4:6])}/{int(d[6:8])}"
    return d


def _chips_header_stamp(date_val, *, generated_at=None, stock_id: str = "") -> str:
    """資料日＋星期＋這張圖產出時刻。"""
    try:
        from trading_calendar import format_md_weekday

        date_s = format_md_weekday(date_val) or _fmt_ymd_short(date_val)
    except Exception:
        date_s = _fmt_ymd_short(date_val)
    try:
        from decision_card_signals import format_produced_clock

        clock = format_produced_clock(generated_at=generated_at, stock_id=str(stock_id or ""))
    except Exception:
        clock = ""
    return f"{date_s}  {clock}".strip() if clock else date_s


def _chips_signed_style(v, C):
    if v > 0:
        return C["hi_fill"], C["hi_ink"]
    if v < 0:
        return C["lo_fill"], C["lo_ink"]
    return C["panel"], C["ink_mute"]


def fit_table_cols(headers, col_vals, fig_w, span, *, fs=11.5, hdr_fs=11.5,
                   weight=800, pad=2.4, min_fs=9.0):
    """表列共用字級：每欄寬＝該欄最寬字＋留白；加總超過 span 就整表等比縮，數字才對齊。

    回傳 (xs 左緣列表含右端, 內文字級, 表頭字級)。
    """
    from wayne_navigator import _text_w

    def widths(body_fs, head_fs):
        out = []
        for i, h in enumerate(headers):
            w = _text_w(h, head_fs, fig_w, weight)
            for val in col_vals[i]:
                w = max(w, _text_w(val, body_fs, fig_w, weight))
            out.append(w + pad)
        return out

    body_fs, head_fs = fs, hdr_fs
    cols = widths(body_fs, head_fs)
    while sum(cols) > span and body_fs > min_fs:
        body_fs *= 0.95
        head_fs = min(head_fs, body_fs + 0.2)
        cols = widths(body_fs, head_fs)
    total = sum(cols)
    if total > span and total > 0:
        cols = [w * span / total for w in cols]
    elif total < span and total > 0:
        extra = (span - total) / len(cols)
        cols = [w + extra for w in cols]
    xs = [0.0]
    for w in cols:
        xs.append(xs[-1] + w)
    return xs, body_fs, head_fs


def render_chips_png(
    rows: List[Dict[str, Any]],
    save_path: str,
    stock_id: str = "",
    *,
    generated_at=None,
    quote_price: float = None,
    quote_change: float = None,
    quote_pct: float = None,
    quote_day: str = "",
) -> str:
    """籌碼表：色票與決策卡同一套，欄寬依真實字寬算，同一張表共用字級。"""
    if not rows:
        return ""
    os.makedirs(os.path.dirname(save_path) or ".", exist_ok=True)
    from wayne_navigator import (
        CARD_PNG_DPI,
        _CARD,
        _fp,
        _savefig_lookup_png,
        _text_w,
        mpl_render,
    )

    with mpl_render():
        import matplotlib.pyplot as plt
        from matplotlib.patches import FancyBboxPatch, Rectangle

        from ui_theme import (
            CANVAS,
            DN,
            DPI,
            INK,
            LABEL,
            SURFACE,
            UP,
            ZEBRA_EVEN,
            ZEBRA_ODD,
            cjk_font,
            mono_font,
            render_unified_header,
            standard_figure,
        )

        def _pt(px: float) -> float:
            return px * 72.0 / 150.0

        def _sign_color(v) -> str:
            try:
                n = float(v)
            except (TypeError, ValueError):
                return INK
            if n > 0:
                return UP
            if n < 0:
                return DN
            return "#E2E8F0"

        show = list(rows)[:15]
        sid = str(stock_id or show[0].get("stock_id") or "").strip()
        name = str(show[0].get("stock_name") or sid)
        newest = float(quote_price) if quote_price else float(show[0].get("close") or 0)
        older = float(show[1].get("close") or 0) if len(show) > 1 else 0
        chg = float(quote_change) if quote_change is not None else (newest - older if older else 0.0)
        pct = float(quote_pct) if quote_pct is not None else ((newest / older - 1.0) * 100.0 if older else 0.0)
        as_of = str(show[0].get("date") or "").replace("-", "")[:8]
        # 抬頭跟表列最新日走。報價日比法人列新時，不准把表標成還沒進列的日子。
        head_day = as_of if len(as_of) == 8 else str(quote_day or "").replace("-", "")[:8]
        when = None
        if len(head_day) == 8 and head_day.isdigit():
            from datetime import datetime
            from zoneinfo import ZoneInfo

            when = datetime(int(head_day[:4]), int(head_day[4:6]), int(head_day[6:8]), 13, 30, tzinfo=ZoneInfo("Asia/Taipei"))
        fig = standard_figure("landscape")
        face_parts = []
        try:
            from config import get_db_path
            from universe import listing_industry_face

            face_parts = [p.strip() for p in (listing_industry_face(sid, get_db_path()) or "").split("｜") if p.strip()]
        except Exception:
            face_parts = []
        stock = {"sid": sid, "name": name}
        for key, part in zip(("market", "chain", "fine"), face_parts):
            stock[key] = part
        render_unified_header(
            fig,
            stock=stock,
            module="三大法人買賣超",
            price=newest,
            change=chg,
            pct=pct,
            when=when,
            closed=True,
        )
        ax = fig.add_axes((0.018, 0.04, 0.58, 0.80))
        ax.set_xlim(0, 100)
        table_px = max(fig.get_dpi() * fig.get_size_inches()[1] * 0.80, 1.0)
        ypad = 28.0 / table_px * 100.0
        ax.set_ylim(-ypad, 100 + ypad)
        ax.axis("off")
        ax.set_facecolor(CANVAS)
        rim = (148 / 255, 163 / 255, 184 / 255, 0.25)
        ax.add_patch(FancyBboxPatch(
            (0.4, 0.6), 99.2, 98.6, boxstyle="round,pad=0,rounding_size=1.2",
            facecolor=SURFACE, edgecolor=rim, linewidth=0.48, zorder=1,
        ))
        headers = ["日期", "收盤", "漲跌%", "量", "外資", "投信", "自營", "法人超", "超比%", "10日累"]
        table = []
        signed = []
        for i, r in enumerate(show):
            prev = show[i + 1] if i + 1 < len(show) else None
            c = float(r.get("close") or 0)
            p = float(prev.get("close") or 0) if prev else 0
            day_pct = (c / p - 1.0) * 100.0 if p else None
            f_n = int(r.get("foreign_net") or 0)
            t_n = int(r.get("trust_net") or 0)
            d_n = int(r.get("dealer_net") or 0)
            three = int(r.get("three_net") or 0)
            ratio = float(r.get("ratio_pct") or 0)
            acc = int(r.get("acc_10d") or 0)
            table.append([
                _fmt_ymd_short(r.get("date")),
                f"{c:,.2f}",
                "—" if day_pct is None else f"{day_pct:+.1f}%",
                f"{int(r.get('volume') or 0):,}",
                f"{f_n:+,d}",
                f"{t_n:+,d}",
                f"{d_n:+,d}",
                f"{three:+,d}",
                f"{ratio:+.1f}%",
                f"{acc:+,d}",
            ])
            signed.append([None, None, day_pct, None, f_n, t_n, d_n, three, ratio, acc])
        top_n = show[:10]
        sum_f = sum(int(r.get("foreign_net") or 0) for r in top_n)
        sum_t = sum(int(r.get("trust_net") or 0) for r in top_n)
        sum_d = sum(int(r.get("dealer_net") or 0) for r in top_n)
        def _net(n: int) -> int:
            return sum(int(r.get("three_net") or 0) for r in show[:n])

        nets = [(5, _net(5)), (10, _net(10)), (15, _net(min(15, len(show))))]
        net_txt = "　".join(f"{n}日 {v:+,d}" for n, v in nets)
        day_tag = f"{as_of[4:6]}/{as_of[6:8]}" if len(as_of) == 8 else ""
        note = f"近{len(top_n)}日　外資 {sum_f:+,d}　投信 {sum_t:+,d}　自營 {sum_d:+,d}張　截至 {day_tag}".rstrip()
        ax.text(2.2, 96.2, note, fontproperties=cjk_font(True), fontsize=_pt(21), color="#E2E8F0", va="center", zorder=4)
        n = max(len(table), 1)
        hdr_top, hdr_h = 92.4, 4.2
        body_h = (hdr_top - hdr_h - 2.0) / n
        weights = [11, 12, 10, 11, 11, 10, 11, 12, 10, 12]
        span = 96.0
        xs = [2.0]
        total_w = sum(weights)
        for w in weights:
            xs.append(xs[-1] + span * w / total_w)
        for i, h in enumerate(headers):
            ax.add_patch(Rectangle((xs[i], hdr_top - hdr_h), xs[i + 1] - xs[i], hdr_h, facecolor="#334155", edgecolor="#1E293B", lw=0.3, zorder=2))
            ax.text((xs[i] + xs[i + 1]) / 2, hdr_top - hdr_h / 2, h, fontproperties=cjk_font(True), fontsize=_pt(21), color=INK, ha="center", va="center", zorder=3)
        ry = hdr_top - hdr_h
        for row_i, vals in enumerate(table):
            y1 = ry - body_h
            zebra = ZEBRA_EVEN if row_i % 2 == 0 else ZEBRA_ODD
            for i, val in enumerate(vals):
                ax.add_patch(Rectangle((xs[i], y1), xs[i + 1] - xs[i], body_h, facecolor=zebra, edgecolor="#334155", lw=0.2, zorder=2))
                raw = signed[row_i][i]
                color = _sign_color(raw) if raw is not None else INK
                ax.text(xs[i + 1] - 0.35, y1 + body_h / 2, val, fontproperties=mono_font(True), fontsize=_pt(21), color=color, ha="right", va="center", zorder=3)
            ry = y1
        bx = fig.add_axes((0.62, 0.18, 0.35, 0.58))
        bx.set_facecolor(SURFACE)
        for sp in bx.spines.values():
            sp.set_color((148 / 255, 163 / 255, 184 / 255, 0.25))
        order = list(reversed(show))
        import numpy as np

        x = np.arange(len(order))
        series = [
            ("外資", [int(r.get("foreign_net") or 0) for r in order]),
            ("投信", [int(r.get("trust_net") or 0) for r in order]),
            ("自營", [int(r.get("dealer_net") or 0) for r in order]),
        ]
        pos_bottom = np.zeros(len(order))
        neg_bottom = np.zeros(len(order))
        hatches = {"外資": "", "投信": "//", "自營": ".."}
        for lab, vals in series:
            arr = np.array(vals, dtype=float)
            pos = np.clip(arr, 0, None)
            neg = np.clip(arr, None, 0)
            bx.bar(x, pos, bottom=pos_bottom, color=UP, width=0.72, hatch=hatches[lab], edgecolor="#0F172A", linewidth=0.4, zorder=3)
            bx.bar(x, neg, bottom=neg_bottom, color=DN, width=0.72, hatch=hatches[lab], edgecolor="#0F172A", linewidth=0.4, zorder=3)
            pos_bottom += pos
            neg_bottom += neg
        bx.axhline(0, color="#F8FAFC", lw=1.15, zorder=4)
        bx.yaxis.grid(True, linestyle="-", linewidth=0.35, color="#334155", zorder=0)
        top = float(pos_bottom.max()) if len(pos_bottom) else 1.0
        bot = float(neg_bottom.min()) if len(neg_bottom) else -1.0
        span = max(top - bot, 1.0)
        ax_px = max(fig.get_dpi() * fig.get_size_inches()[1] * 0.58, 1.0)
        pad = 28.0 / ax_px * span
        bx.set_ylim(bot - pad, top + pad)
        from matplotlib.patches import Patch

        bx.legend(
            handles=[
                Patch(facecolor=UP, edgecolor="#0F172A", label="外資"),
                Patch(facecolor=UP, hatch="//", edgecolor="#0F172A", label="投信"),
                Patch(facecolor=UP, hatch="..", edgecolor="#0F172A", label="自營"),
            ],
            loc="upper left", frameon=False, prop=cjk_font(False), labelcolor="#E2E8F0",
        )
        three = [int(r.get("three_net") or 0) for r in order]
        if three:
            latest = len(three) - 1
            imax = max(range(len(three)), key=lambda i: three[i])
            imin = min(range(len(three)), key=lambda i: three[i])
            latest_txt = "最新"
            if imax == latest:
                latest_txt = f"最新・最大買超 {three[latest]:+,}"
            elif imin == latest:
                latest_txt = f"最新・最大賣超 {three[latest]:+,}"
            bx.annotate(
                latest_txt, xy=(latest, three[latest]),
                xytext=(8 if three[latest] >= 0 else 8, 0), textcoords="offset points",
                fontsize=_pt(16), color="#FDE047", fontproperties=cjk_font(True),
                ha="left", va="center", clip_on=False,
            )
            if imax != latest:
                bx.annotate(
                    f"最大買超 {three[imax]:+,}", xy=(imax, three[imax]),
                    xytext=(-9, 0), textcoords="offset points",
                    fontsize=_pt(16), color="#FF5C6C", fontproperties=cjk_font(True),
                    ha="right", va="top", clip_on=False,
                )
            if imin != latest:
                bx.annotate(
                    f"最大賣超 {three[imin]:+,}", xy=(imin, three[imin]),
                    xytext=(8, 6), textcoords="offset points",
                    fontsize=_pt(16), color="#22E584", fontproperties=cjk_font(True),
                    ha="left", va="bottom", clip_on=False,
                )
        bx.set_xticks(x)
        last_i = len(order) - 1
        bx.set_xticklabels(
            [
                _fmt_ymd_short(r.get("date")) if i % 3 == 0 or i == last_i else ""
                for i, r in enumerate(order)
            ],
            fontproperties=cjk_font(False),
            fontsize=_pt(20),
            color=LABEL,
            rotation=0,
            ha="center",
        )
        bx.tick_params(axis="y", labelsize=_pt(20), colors=LABEL)
        bx.set_title("近15日堆疊　實心外資　斜線投信　點紋自營", fontproperties=cjk_font(True), fontsize=_pt(21), color="#E2E8F0", pad=8)
        fig.text(0.62, 0.105, f"法人累計 {net_txt} 張", fontproperties=cjk_font(True), fontsize=_pt(21), color="#E2E8F0")
        fig.text(0.62, 0.045, "買超珊瑚、賣超薄荷。柱是當日張數，不是累計成本。", fontproperties=cjk_font(False), fontsize=_pt(20), color=LABEL)
        _savefig_lookup_png(fig, save_path, DPI)
        plt.close(fig)
    return save_path


def _chips_memo_key(sid: str, rows: List[Dict[str, Any]], limit: int) -> tuple:
    """籌碼圖 memo 指紋：列日／筆數／首列券商＋買超；變了必 miss。"""
    from wayne_navigator import CARD_PNG_DPI, LOOKUP_JPEG_QUALITY

    as_of = str(rows[0].get("date") or rows[0].get("as_of") or "")
    broker0 = str(rows[0].get("broker") or rows[0].get("name") or "")
    buy0 = str(rows[0].get("buy") or rows[0].get("buy_lots") or "")
    return (
        "chips",
        str(sid or ""),
        as_of,
        int(limit or 15),
        len(rows),
        broker0,
        buy0,
        int(CARD_PNG_DPI),
        int(LOOKUP_JPEG_QUALITY),
    )


def try_chips_memo(
    stock_id: str,
    db_path: str = None,
    save_path: str = None,
    limit: int = 15,
) -> str:
    """暖路徑：同分點指紋命中就複製檔，不進 mpl 佇列。"""
    path = db_path or get_db_path()
    sid = str(stock_id or "").strip()
    rows = load_major_player_rows(path, sid, limit=limit, allow_fetch=False)
    if not rows:
        return ""
    try:
        from config import get_charts_dir

        charts = get_charts_dir()
    except Exception:
        charts = os.path.join("data", "charts")
    out = save_path or os.path.join(charts, f"{sid}_chips.png")
    try:
        from wayne_navigator import _lookup_render_memo_get

        return _lookup_render_memo_get(_chips_memo_key(sid, rows, limit), out) or ""
    except Exception:
        return ""


def generate_chips_image(stock_id: str, db_path: str = None, save_path: str = None, limit: int = 15) -> str:
    path = db_path or get_db_path()
    sid = str(stock_id or "").strip()
    rows = load_major_player_rows(path, sid, limit=limit, allow_fetch=False)
    if not rows:
        return ""
    try:
        from config import get_charts_dir
        charts = get_charts_dir()
    except Exception:
        charts = os.path.join("data", "charts")
    out = save_path or os.path.join(charts, f"{sid}_chips.png")
    # 短快取：同分點列指紋＋查股 JPEG 參數
    try:
        from wayne_navigator import (
            _lookup_render_memo_get,
            _lookup_render_memo_put,
        )

        key = _chips_memo_key(sid, rows, limit)
        hit = _lookup_render_memo_get(key, out)
        if hit:
            return hit
        path_out = render_chips_png(rows, out, stock_id=sid)
        if path_out:
            _lookup_render_memo_put(key, path_out)
        return path_out
    except Exception:
        return render_chips_png(rows, out, stock_id=sid)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    path = get_db_path()
    print(backfill_chips(path, days=20))
    print(format_major_player_html(major_player_rows(path, "2383", 10), "2383"))
