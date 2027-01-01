# -*- coding: utf-8 -*-
"""處置有價證券狀態（證交所上市＋櫃買上櫃）：是否處置中、分盤撮合間隔、處置起迄。

撮合間隔照公告內文「約每 N 分鐘撮合一次」解析，不寫死 5／20 分。
同日行程內快取＋庫內落檔；抓不到就回 checked=False，不准編處置狀態。
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

_TZ = ZoneInfo("Asia/Taipei")
TWSE_URL = "https://openapi.twse.com.tw/v1/announcement/punish"
TPEX_URL = "https://www.tpex.org.tw/www/zh-tw/bulletin/disposal?response=json"
_CACHE_TTL_SEC = 1800.0
_FETCH_TIMEOUT_SEC = 4.0
_CACHE: Dict[str, Any] = {}
_CACHE_LOCK = threading.Lock()

_ZH_NUM = {"一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_FW_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
_INTERVAL_RE = re.compile(r"約?每\s*([0-9０-９一二兩三四五六七八九十]{1,4})\s*分鐘")
_ROC_RE = re.compile(r"(\d{2,3})\D+(\d{1,2})\D+(\d{1,2})\D+(\d{2,3})\D+(\d{1,2})\D+(\d{1,2})")
_DATE_FULL_RE = re.compile(r"(?<!\d)(\d{2,4})\D+(\d{1,2})\D+(\d{1,2})(?!\d)")
_DATE_MD_RE = re.compile(r"(?<!\d)(\d{1,2})\D+(\d{1,2})(?!\d)")


@dataclass
class DispositionInfo:
    is_disposition: bool = False
    match_interval_min: int = 0  # 0＝正常；其餘＝公告寫的分盤撮合間隔（分鐘）
    period_str: str = ""  # 例 "12/04~12/10"
    start_ymd: str = ""
    end_ymd: str = ""
    measure: str = ""  # 第一次處置／第二次處置／再次處置
    market: str = ""  # TWSE／TPEX
    checked: bool = False  # 名單有成功取得（含庫內落檔）才算有查
    post_disposition_days: int = 0  # 出關後第 1～3 個交易日；超過 3 日或未曾處置＝0

    @property
    def post_tag(self) -> str:
        n = int(self.post_disposition_days or 0)
        return f"出關第{n}日・換手震盪期" if 1 <= n <= 3 else ""

    @property
    def tag(self) -> str:
        if not self.is_disposition:
            return ""
        mins = f"{self.match_interval_min}分盤" if self.match_interval_min else "分盤"
        return f"{mins}處置 {self.period_str}".strip()


def _zh_to_int(raw: str) -> int:
    s = str(raw or "").translate(_FW_DIGITS).strip()
    if s.isdigit():
        return int(s)
    if not s:
        return 0
    if "十" in s:
        head, _, tail = s.partition("十")
        tens = _ZH_NUM.get(head, 1) if head else 1
        ones = _ZH_NUM.get(tail, 0) if tail else 0
        return tens * 10 + ones
    return _ZH_NUM.get(s, 0)


def parse_match_interval(text: str) -> int:
    """公告內文 → 撮合間隔分鐘；同段多個取最大（第二次處置常較長）。抓不到回 0。"""
    vals = [_zh_to_int(m.group(1)) for m in _INTERVAL_RE.finditer(str(text or ""))]
    vals = [v for v in vals if 0 < v <= 60]
    return max(vals) if vals else 0


def _ce_ymd(year: int, month: int, day: int) -> str:
    """民國 2～3 碼或西元 4 碼 → YYYYMMDD；月份／日期不合法回空。"""
    if not (1 <= int(month) <= 12 and 1 <= int(day) <= 31):
        return ""
    y = int(year)
    ce = y if y >= 1911 else 1911 + y
    if ce < 1990 or ce > 2100:
        return ""
    return f"{ce:04d}{int(month):02d}{int(day):02d}"


def parse_roc_period(period: str) -> Tuple[str, str]:
    """民國／西元起迄 → YYYYMMDD。含跨年 115→116、省略迄年、西元四碼。"""
    text = str(period or "").translate(_FW_DIGITS)
    found = [
        (m.start(), m.end(), int(m.group(1)), int(m.group(2)), int(m.group(3)))
        for m in _DATE_FULL_RE.finditer(text)
    ]
    start_ymd = end_ymd = ""
    if len(found) >= 2:
        start_ymd = _ce_ymd(found[0][2], found[0][3], found[0][4])
        end_ymd = _ce_ymd(found[1][2], found[1][3], found[1][4])
    elif len(found) == 1:
        _s, end0, y1, mo1, d1 = found[0]
        start_ymd = _ce_ymd(y1, mo1, d1)
        md = _DATE_MD_RE.search(text[end0:])
        if md and start_ymd:
            end_ymd = _ce_ymd(y1, int(md.group(1)), int(md.group(2)))
            if end_ymd and end_ymd < start_ymd:
                end_ymd = _ce_ymd(y1 + 1, int(md.group(1)), int(md.group(2)))
    if start_ymd and end_ymd:
        return start_ymd, end_ymd
    m = _ROC_RE.search(text)
    if not m:
        return "", ""
    y1, mo1, d1, y2, mo2, d2 = (int(x) for x in m.groups())
    return _ce_ymd(y1, mo1, d1), _ce_ymd(y2, mo2, d2)


def parse_twse_rows(raw: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    for r in raw:
        if not isinstance(r, dict):
            continue
        sid = re.sub(r"\D", "", str(r.get("Code") or ""))
        s, e = parse_roc_period(str(r.get("DispositionPeriod") or ""))
        if not sid or not s or not e:
            continue
        out.append(
            {
                "stock_id": sid,
                "start_ymd": s,
                "end_ymd": e,
                "interval_min": parse_match_interval(str(r.get("Detail") or "")),
                "measure": str(r.get("DispositionMeasures") or "").strip(),
                "market": "TWSE",
            }
        )
    return out


def parse_tpex_rows(raw: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    tables = raw.get("tables") if isinstance(raw, dict) else None
    for t in tables or []:
        for r in (t or {}).get("data") or []:
            if not isinstance(r, (list, tuple)) or len(r) < 8:
                continue
            m = re.match(r"\s*(\d{4,6})", str(r[2] or ""))
            s, e = parse_roc_period(str(r[5] or ""))
            if not m or not s or not e:
                continue
            out.append(
                {
                    "stock_id": m.group(1),
                    "start_ymd": s,
                    "end_ymd": e,
                    "interval_min": parse_match_interval(str(r[8] if len(r) > 8 else "")),
                    "measure": str(r[7] or "").strip(),
                    "market": "TPEX",
                }
            )
    return out


def _get_json(url: str, timeout: float) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def fetch_disposition_rows(timeout: float = _FETCH_TIMEOUT_SEC) -> Tuple[List[Dict[str, Any]], bool]:
    """兩所並行抓；任一所成功即算有查（另一所失敗照記 log）。"""
    jobs = ((TWSE_URL, parse_twse_rows, "TWSE"), (TPEX_URL, parse_tpex_rows, "TPEX"))
    rows: List[Dict[str, Any]] = []
    ok_n = 0
    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = [(ex.submit(_get_json, u, timeout), parse, lab) for u, parse, lab in jobs]
        for fut, parse, lab in futs:
            try:
                raw = fut.result(timeout=timeout + 1.0)
                parsed = parse(raw)
                if not parsed:
                    n_raw = len(raw) if isinstance(raw, list) else (
                        len((raw or {}).get("tables") or []) if isinstance(raw, dict) else 0
                    )
                    logger.warning("處置名單 %s 有回傳但 0 列可解析 raw_n=%s", lab, n_raw)
                rows.extend(parsed)
                ok_n += 1
            except Exception as exc:
                logger.warning("處置名單 %s 抓取失敗：%s", lab, exc)
    return rows, ok_n == len(jobs)


def ensure_disposition_table(db_path: str) -> None:
    con = sqlite3.connect(db_path, timeout=15.0)
    try:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS disposition_notices (
                stock_id TEXT NOT NULL,
                start_ymd TEXT NOT NULL,
                end_ymd TEXT NOT NULL,
                interval_min INTEGER DEFAULT 0,
                measure TEXT DEFAULT '',
                market TEXT DEFAULT '',
                fetched_at TEXT DEFAULT '',
                PRIMARY KEY (stock_id, start_ymd, end_ymd)
            )
            """
        )
        con.commit()
    finally:
        con.close()


def _store_rows(db_path: str, rows: List[Dict[str, Any]]) -> None:
    if not db_path or not rows:
        return
    ensure_disposition_table(db_path)
    stamp = datetime.now(_TZ).isoformat(timespec="seconds")
    con = sqlite3.connect(db_path, timeout=15.0)
    try:
        con.executemany(
            "INSERT OR REPLACE INTO disposition_notices VALUES (?,?,?,?,?,?,?)",
            [
                (r["stock_id"], r["start_ymd"], r["end_ymd"], int(r["interval_min"] or 0),
                 r["measure"], r["market"], stamp)
                for r in rows
            ],
        )
        con.commit()
    finally:
        con.close()


def _load_stored(db_path: str) -> List[Dict[str, Any]]:
    if not db_path or not os.path.isfile(db_path):
        return []
    try:
        ensure_disposition_table(db_path)
        con = sqlite3.connect(db_path, timeout=15.0)
        try:
            cur = con.execute(
                "SELECT stock_id, start_ymd, end_ymd, interval_min, measure, market FROM disposition_notices"
            )
            out = [
                {"stock_id": a, "start_ymd": b, "end_ymd": c, "interval_min": int(d or 0),
                 "measure": e or "", "market": f or ""}
                for a, b, c, d, e, f in cur.fetchall()
            ]
            # 處置結束後交易所名單就不列了；出關後 1～3 日要靠 recovery_punish 的歷史窗
            have = {(r["stock_id"], r["start_ymd"], r["end_ymd"]) for r in out}
            try:
                for a, b, c, t in con.execute(
                    "SELECT stock_id, start_ymd, end_ymd, title FROM recovery_punish WHERE kind='punish'"
                ):
                    if (a, b, c) not in have:
                        out.append({"stock_id": a, "start_ymd": b, "end_ymd": c, "interval_min": 0,
                                    "measure": t or "", "market": ""})
            except sqlite3.Error as exc:
                logger.info("處置名單 recovery_punish 備援略過：%s", exc)
            return out
        finally:
            con.close()
    except sqlite3.Error as exc:
        logger.warning("處置名單庫讀取失敗：%s", exc)
        return []


def _today() -> str:
    return datetime.now(_TZ).strftime("%Y%m%d")


def clear_disposition_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _fetched_ymd(db_path: str) -> str:
    if not db_path or not os.path.isfile(db_path):
        return ""
    try:
        con = sqlite3.connect(db_path, timeout=5.0)
        try:
            row = con.execute("SELECT MAX(fetched_at) FROM disposition_notices").fetchone()
        finally:
            con.close()
    except sqlite3.Error as exc:
        logger.warning("處置名單 fetched_at 讀取失敗：%s", exc)
        return ""
    return str(row[0] or "")[:10].replace("-", "")[:8] if row and row[0] else ""


def session_anchor_ymd(db_path: str = "", as_of: str = "") -> str:
    """對齊最新已收交易日（fuse_end／latest_complete），休市不用日曆日 0101。"""
    day = re.sub(r"\D", "", str(as_of or ""))[:8]
    if len(day) == 8:
        return day
    try:
        from config import fuse_end_date

        cap = str(fuse_end_date() or "").replace("-", "")[:8]
        if len(cap) == 8:
            return cap
    except Exception:
        logger.debug("處置名單 fuse_end 讀取失敗", exc_info=True)
    if db_path and os.path.isfile(db_path):
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                row = con.execute(
                    "SELECT MAX(REPLACE(date,'-','')) FROM daily_quotes"
                ).fetchone()
            finally:
                con.close()
            cap = re.sub(r"\D", "", str(row[0] or ""))[:8] if row else ""
            if len(cap) == 8:
                return cap
        except sqlite3.Error:
            pass
    return _today()


def disposition_notices_need_sync(db_path: str, as_of: str = "") -> bool:
    """fetched_at 日曆日 < 最新有效交易日，或表不存在／無落檔時間 → 需要補同步。"""
    anchor = session_anchor_ymd(db_path, as_of)
    got = _fetched_ymd(db_path)
    if not got:
        return True
    return got < anchor


def _stored_today(db_path: str) -> bool:
    """相容舊名：已對齊最新有效交易日（含跨年休市）即視為當日已落檔。"""
    return not disposition_notices_need_sync(db_path)


def _refresh_bg(db_path: str) -> None:
    with _CACHE_LOCK:
        if _CACHE.get("refreshing"):
            return
        _CACHE["refreshing"] = True

    def _go() -> None:
        try:
            _load_blocking(db_path)
        except Exception:
            logger.debug("處置名單背景更新失敗", exc_info=True)
        finally:
            with _CACHE_LOCK:
                _CACHE["refreshing"] = False

    threading.Thread(target=_go, daemon=True).start()


def maybe_sync_disposition_notices(
    db_path: str, as_of: str = "", *, blocking: bool = False, force: bool = False
) -> Dict[str, Any]:
    """表相對最新有效交易日過期才補抓。測試預設不打外網；非阻塞走背景執行緒。"""
    anchor = session_anchor_ymd(db_path, as_of)
    needed = force or disposition_notices_need_sync(db_path, anchor)
    out: Dict[str, Any] = {"needed": needed, "as_of": anchor, "blocking": blocking, "started": False}
    if not needed:
        return out
    allow_net = not os.getenv("PYTEST_CURRENT_TEST") or os.getenv("WAYNE_DISPOSITION_LIVE") == "1"
    if not allow_net:
        out["skipped"] = "pytest"
        logger.info("處置名單補同步略過（測試不打外網） as_of=%s", anchor)
        return out
    if blocking:
        rows, checked = _load_blocking(db_path)
        out.update({"started": True, "checked": checked, "rows": len(rows or [])})
        logger.info("處置名單同步 as_of=%s checked=%s rows=%s", anchor, checked, len(rows or []))
        return out
    _refresh_bg(db_path)
    out["started"] = True
    logger.info("處置名單背景補同步已排 as_of=%s", anchor)
    return out


def load_disposition_rows(db_path: str = "", *, force: bool = False) -> Tuple[List[Dict[str, Any]], bool]:
    """同日快取：過期先回舊名單、背景更新（查股不等網路）；當日沒任何名單才同步抓。回 (rows, checked)。"""
    now = time.time()
    anchor = session_anchor_ymd(db_path)
    with _CACHE_LOCK:
        hit = dict(_CACHE)
    if not force and hit.get("day") == anchor:
        if now - float(hit.get("at") or 0) >= _CACHE_TTL_SEC and _today() == anchor:
            _refresh_bg(db_path)
        return list(hit.get("rows") or []), bool(hit.get("checked"))
    if not force and not disposition_notices_need_sync(db_path, anchor):
        stored = _load_stored(db_path)
        with _CACHE_LOCK:
            _CACHE.update({"day": anchor, "at": now, "rows": stored, "checked": bool(stored)})
        if _today() == anchor:
            _refresh_bg(db_path)
        return stored, bool(stored)
    return _load_blocking(db_path)


def _load_blocking(db_path: str) -> Tuple[List[Dict[str, Any]], bool]:
    now = time.time()
    live_ok = False
    rows: List[Dict[str, Any]] = []
    allow_net = not os.getenv("PYTEST_CURRENT_TEST") or os.getenv("WAYNE_DISPOSITION_LIVE") == "1"
    if allow_net:
        rows, live_ok = fetch_disposition_rows()
        if rows:
            try:
                _store_rows(db_path, rows)
            except sqlite3.Error:
                logger.debug("處置名單落檔失敗", exc_info=True)
    stored = _load_stored(db_path)
    merged = {(r["stock_id"], r["start_ymd"], r["end_ymd"]): r for r in stored}
    for r in rows:
        merged[(r["stock_id"], r["start_ymd"], r["end_ymd"])] = r
    out = list(merged.values())
    checked = live_ok or bool(stored)
    with _CACHE_LOCK:
        _CACHE.update({"day": _today(), "at": now, "rows": out, "checked": checked})
    return out, checked


def _open_days_after(end_ymd: str, as_of: str, cap: int = 4) -> int:
    """end_ymd 之後到 as_of（含）共有幾個台股開市日；最多數到 cap。"""
    from datetime import timedelta

    try:
        from trading_calendar import is_tw_open_calendar_day
    except Exception:  # pragma: no cover
        is_tw_open_calendar_day = None
    d = datetime.strptime(end_ymd, "%Y%m%d")
    stop = datetime.strptime(as_of, "%Y%m%d")
    n = 0
    while d < stop and n < cap:
        d += timedelta(days=1)
        ymd = d.strftime("%Y%m%d")
        is_open = is_tw_open_calendar_day(ymd) if is_tw_open_calendar_day else d.weekday() < 5
        if is_open:
            n += 1
    return n


def disposition_from_rows(
    rows: List[Dict[str, Any]], stock_id: str, as_of: str, *, checked: bool = True
) -> DispositionInfo:
    sid = str(stock_id or "").strip()
    day = re.sub(r"\D", "", str(as_of or ""))[:8] or _today()
    mine = [r for r in rows if r.get("stock_id") == sid]
    hits = [r for r in mine if r.get("start_ymd", "") <= day <= r.get("end_ymd", "")]
    if not hits:
        ended = [r for r in mine if str(r.get("end_ymd", "")) and str(r["end_ymd"]) < day]
        if ended:
            r = max(ended, key=lambda x: str(x["end_ymd"]))
            try:
                post = _open_days_after(str(r["end_ymd"]), day)
            except ValueError:
                post = 0
            if 1 <= post <= 3:
                s, e = str(r["start_ymd"]), str(r["end_ymd"])
                return DispositionInfo(
                    is_disposition=False,
                    match_interval_min=int(r.get("interval_min") or 0),
                    period_str=f"{s[4:6]}/{s[6:8]}~{e[4:6]}/{e[6:8]}",
                    start_ymd=s,
                    end_ymd=e,
                    measure=str(r.get("measure") or ""),
                    market=str(r.get("market") or ""),
                    checked=True,
                    post_disposition_days=post,
                )
        return DispositionInfo(checked=checked)
    r = max(hits, key=lambda x: (int(x.get("interval_min") or 0), x.get("start_ymd", "")))
    s, e = str(r["start_ymd"]), str(r["end_ymd"])
    return DispositionInfo(
        is_disposition=True,
        match_interval_min=int(r.get("interval_min") or 0),
        period_str=f"{s[4:6]}/{s[6:8]}~{e[4:6]}/{e[6:8]}",
        start_ymd=s,
        end_ymd=e,
        measure=str(r.get("measure") or ""),
        market=str(r.get("market") or ""),
        checked=True,
    )


def disposition_for(stock_id: str, db_path: str = "", as_of: str = "") -> DispositionInfo:
    """查股用：as_of＝圖上最後一根日K日期（YYYYMMDD）。失敗不拋。"""
    try:
        rows, checked = load_disposition_rows(db_path)
    except Exception:
        logger.debug("處置名單讀取失敗 sid=%s", stock_id, exc_info=True)
        return DispositionInfo()
    return disposition_from_rows(rows, stock_id, as_of, checked=checked)
