# -*- coding: utf-8 -*-
"""Phase 4B：/terminal-v2 唯讀 API、共用表現層與快取。

`build_presentation_model` 只吃 ChartPayload v2 字典、不依賴網頁框架或繪圖庫，
網頁與之後的靜態直式圖都從這裡 import，避免兩端各算一套價位文案。
"""
from __future__ import annotations

import copy
import gzip
import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import struct
import threading
import time
import unicodedata
from bisect import bisect_right
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from fib_projection_engine import target_direction, target_status

logger = logging.getLogger(__name__)

TAIPEI = timezone(timedelta(hours=8))
TF_ALLOWED = ("60m", "30m", "15m")
MODES = ("auto", "close")
PAYLOAD_TTL_S = 180.0
CLOSE_TTL_S = 180.0
CACHE_LAST_OK_S = 1800.0
BOOKS_REST_TTL_S = 8.0
SCANNER_TTL_S = 120.0
SCANNER_FAIL_TTL_S = 600.0
SCAN_WATCHDOG_S = 90.0
SNAPSHOT_TTL_S = 240.0
COLD_FETCH_TIMEOUT_S = 3.0
COLD_NEG_TTL_S = 60.0
CACHE_MAX_ITEMS = 48
CACHE_LOCK_WAIT_S = 6.0
INDUSTRY_CTX_WAIT_S = 1.2
CHIP_CTX_WAIT_S = 1.8
LATEST_COMPLETE_TTL_S = 60.0
YAHOO_MINUTES_TIMEOUT_S = 2.8
YAHOO_MINUTES_RANGE = "1d"
_DAILY_CACHE_TF = "daily"
_MIN_15M_DAY_BARS = 6
MINUTE_MEM_TTL_S = 90.0
MINUTE_MEM_NEG_TTL_S = COLD_NEG_TTL_S
MINUTE_MEM_MAX = 32
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_FILES = {
    "terminal_v2.css": "text/css; charset=utf-8",
    "terminal_v2_canvas.js": "application/javascript; charset=utf-8",
    "terminal_v2_app.js": "application/javascript; charset=utf-8",
}
SCANNER_TABS = (
    ("WAVE_2_TO_3", "2轉3"),
    ("WAVE_4_TO_5", "4轉5延伸"),
    ("BOTTOM_REBOUND", "落底反彈"),
    ("BREAKOUT_READY", "準備突破"),
)
GUARDED_PRIMARIES = {"DISPOSITION_RANGE", "LIQUIDITY_FROZEN", "PARABOLIC_RUN", "EX_RIGHTS_RESET", "INSUFFICIENT_DATA"}
_SYMBOL_RE = re.compile(r"^[0-9A-Za-z]{2,8}$")
INDEX_NAMES = {
    "TWII": "加權指數",
    "OTC": "櫃買指數",
    "TWOII": "櫃買指數",
    "TWC00": "櫃買指數",
    "TX": "台指期(日盤)",
    "TXF1": "台指期(日盤)",
}
INDEX_ALIASES = {"TXF1": "TX", "TWC00": "OTC", "TWOII": "OTC"}


def _canonical_sid(sid: str) -> str:
    return INDEX_ALIASES.get(str(sid or "").strip().upper(), str(sid or "").strip().upper())


# ---------------------------------------------------------------------------
# 快取：TTL + single-flight（同一鍵同時只算一次，其餘等結果）
# ---------------------------------------------------------------------------
class TTLSingleFlight:
    def __init__(self, max_items: int = CACHE_MAX_ITEMS) -> None:
        self._data: "OrderedDict[Any, Tuple[float, Any]]" = OrderedDict()
        self._last_ok: "OrderedDict[Any, Tuple[float, Any]]" = OrderedDict()
        self._locks: Dict[Any, threading.Lock] = {}
        self._guard = threading.Lock()
        self._max = int(max_items)
        self.compute_calls = 0

    def _peek(self, key: Any, ttl: float) -> Tuple[bool, Any]:
        with self._guard:
            hit = self._data.get(key)
            if hit is not None and time.monotonic() - hit[0] < ttl:
                self._data.move_to_end(key)
                return True, hit[1]
        return False, None

    def peek(self, key: Any, ttl: float) -> Tuple[bool, Any]:
        return self._peek(key, ttl)

    def _peek_last_ok(self, key: Any) -> Tuple[bool, Any]:
        with self._guard:
            hit = self._last_ok.get(key)
            if hit is not None and time.monotonic() - hit[0] < CACHE_LAST_OK_S:
                return True, hit[1]
        return False, None

    def put(self, key: Any, value: Any) -> None:
        with self._guard:
            stamp = time.monotonic()
            self._data[key] = (stamp, value)
            self._last_ok[key] = (stamp, value)
            self._data.move_to_end(key)
            self._last_ok.move_to_end(key)
            while len(self._data) > self._max:
                old, _ = self._data.popitem(last=False)
                self._locks.pop(old, None)
            while len(self._last_ok) > self._max:
                self._last_ok.popitem(last=False)

    def get(self, key: Any, ttl: float, fn: Callable[[], Any], *, busy: bool = False,
            used_fallback: Optional[List[bool]] = None) -> Any:
        ok, value = self._peek(key, ttl)
        if ok:
            return value
        if busy:
            held, old = self._peek_last_ok(key)
            if held:
                if used_fallback is not None:
                    used_fallback.append(True)
                return old
        with self._guard:
            lock = self._locks.setdefault(key, threading.Lock())
        acquired = lock.acquire(timeout=CACHE_LOCK_WAIT_S)
        if not acquired:
            held, old = self._peek_last_ok(key)
            if held:
                if used_fallback is not None:
                    used_fallback.append(True)
                return old
            raise TimeoutError("single_flight_timeout")
        try:
            ok, value = self._peek(key, ttl)
            if ok:
                return value
            if busy:
                held, old = self._peek_last_ok(key)
                if held:
                    if used_fallback is not None:
                        used_fallback.append(True)
                    return old
            self.compute_calls += 1
            try:
                value = fn()
            except Exception:
                held, old = self._peek_last_ok(key)
                if held:
                    if used_fallback is not None:
                        used_fallback.append(True)
                    return old
                raise
            self.put(key, value)
            return value
        finally:
            lock.release()

    def clear(self) -> None:
        with self._guard:
            self._data.clear()
            self._last_ok.clear()
            self._locks.clear()
            self.compute_calls = 0


PAYLOAD_CACHE = TTLSingleFlight()
# 全站主圖冷啟動併發上限：放在 compute() 內，同股仍共用一次計算。
_PAYLOAD_COMPUTE_SLOTS = threading.BoundedSemaphore(2)
_PAYLOAD_COMPUTE_WAIT_S = 1.8
_DIRECTORY = TTLSingleFlight(4)
SCANNER_CACHE = TTLSingleFlight(max_items=8)
SNAPSHOT_CACHE = TTLSingleFlight(max_items=4)
_MISC_CACHE = TTLSingleFlight(max_items=16)
_LCD_CACHE: Dict[str, Tuple[float, str]] = {}
_LCD_LOCK = threading.Lock()
MINUTE_MEM = TTLSingleFlight(max_items=MINUTE_MEM_MAX)
_YAHOO_EXEC = ThreadPoolExecutor(max_workers=2, thread_name_prefix="tv2-yahoo")
_COLD_NEG: Dict[str, float] = {}
_COLD_LOCK = threading.Lock()
_SCAN_STATE: Dict[str, Any] = {"running": set(), "failed": {}, "started": {}, "ready": {}}
_SCAN_LOCK = threading.Lock()
BOOKS_ACTIVE_TTL_S = 20.0
_BOOKS_REST = TTLSingleFlight(max_items=16)
_WATCH_HOLD: "OrderedDict[str, Tuple[float, Dict[str, Any]]]" = OrderedDict()
_WATCH_HOLD_LOCK = threading.Lock()
_WATCH_HOLD_MAX = 80


def _call_bounded(
    fn: Callable[[], Any],
    timeout_s: float,
    default: Any = None,
    *,
    timed_out: Optional[List[bool]] = None,
) -> Any:
    """限時呼叫。真逾時才把 timed_out 標 True；查完沒資料（ETF／無歸類）是 False。"""
    box: Dict[str, Any] = {"v": default}

    def _run() -> None:
        try:
            box["v"] = fn()
        except Exception:
            box["v"] = default

    worker = threading.Thread(target=_run, daemon=True)
    worker.start()
    worker.join(max(0.05, float(timeout_s)))
    hung = worker.is_alive()
    if timed_out is not None:
        timed_out.append(bool(hung))
    return box["v"]


_REAL_CALL_BOUNDED = _call_bounded
_CHIP_JOBS: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()
_CHIP_JOBS_LOCK = threading.Lock()
_CHIP_JOBS_MAX = 64
_CHIP_JOB_TTL_S = 300.0


def _chip_job(path: str, sid: str, day: str) -> Optional[Dict[str, Any]]:
    """籌碼和主圖同時起算；這次沒等到的結果留著給下一次請求，不重算也不丟掉。"""
    if _call_bounded is not _REAL_CALL_BOUNDED or not day or sid in INDEX_NAMES or _busy_gate(path):
        return None
    key = (str(path), sid, day)
    with _CHIP_JOBS_LOCK:
        job = _CHIP_JOBS.get(key)
        if job is not None and (not job["done"].is_set() or time.monotonic() - job["at"] < _CHIP_JOB_TTL_S):
            return job
        job = {"key": key, "done": threading.Event(), "at": time.monotonic(), "value": None}

        def _run() -> None:
            try:
                from chip_context import build_chip_context, build_event_badges

                ctx = build_chip_context(path, sid, as_of=day, persist=False)
                badges = build_event_badges(path, sid, as_of=day, existing_badges=[], persist=False)
                job["value"] = (ctx, list(badges or []))
            except Exception:
                logger.info("terminal-v2 籌碼預先載入失敗 sid=%s", sid, exc_info=True)
            finally:
                job["at"] = time.monotonic()
                job["done"].set()

        try:
            threading.Thread(target=_run, name="tv2-chips", daemon=True).start()
        except RuntimeError:
            return None
        _CHIP_JOBS[key] = job
        _CHIP_JOBS.move_to_end(key)
        while len(_CHIP_JOBS) > _CHIP_JOBS_MAX:
            _CHIP_JOBS.popitem(last=False)
        return job


def _chip_job_result(job: Dict[str, Any], existing: Sequence[str]) -> Optional[Tuple[Any, List[str]]]:
    job["done"].wait()
    if job["value"] is None:
        return None
    ctx, badges = job["value"]
    return copy.deepcopy(ctx), list(dict.fromkeys([*existing, *badges]))


def _chip_job_done(job: Optional[Dict[str, Any]]) -> None:
    """結果已交出去就收掉，下一次重新讀庫。"""
    if job is None:
        return
    with _CHIP_JOBS_LOCK:
        if _CHIP_JOBS.get(job["key"]) is job:
            del _CHIP_JOBS[job["key"]]


def _busy_gate(db_path: Optional[str] = None) -> bool:
    def _load() -> bool:
        from busy_window_notice import is_busy_window_active

        return bool(
            is_busy_window_active(
                db_path=str(db_path or _db_path() or ""), reclaim_stale=False
            )
        )

    try:
        return bool(_call_bounded(_load, 0.4, False))
    except Exception:
        return False


def _usable_books(books: Any) -> bool:
    return bool(isinstance(books, dict) and (books.get("bids") or books.get("asks")))


def _store_watch_hold(row: Dict[str, Any]) -> None:
    sid = str(row.get("symbol") or "")
    if not sid or row.get("price") in (None, ""):
        return
    with _WATCH_HOLD_LOCK:
        _WATCH_HOLD[sid] = (time.monotonic(), dict(row))
        _WATCH_HOLD.move_to_end(sid)
        while len(_WATCH_HOLD) > _WATCH_HOLD_MAX:
            _WATCH_HOLD.popitem(last=False)


def _replay_watch_hold(sid: str) -> Optional[Dict[str, Any]]:
    with _WATCH_HOLD_LOCK:
        hit = _WATCH_HOLD.get(sid)
        if not hit:
            return None
        ts, row = hit
        if time.monotonic() - ts > CACHE_LAST_OK_S:
            return None
        return dict(row)


def _db_path() -> str:
    from config import get_db_path

    return str(get_db_path() or "")


# 單字組可交疊；伺服器與瀏覽器共用同一張展開後的表。
_GROUPS = """
臺台泰太 來萊賴来莱赖 得德徳 壓亞雅押亚压 雞積機基激鸡积机 紅鴻宏弘洪鋐红鸿 光廣广
電店典墊电垫 科克客可 聯連廉練联连练 發法罰发罚 晶金精京經经 欣新興鑫星芯心信兴
華花滑話华话 茂貿帽贸 緯偉威微維纬伟维 技計紀際記计纪际记 嘉家佳加 世市士仕四
智志致治 邦幫帮 瑞銳睿锐 矽系細希熙息细 立力利麗勵丽励 達大答达 奇其旗齊啟企七期齐启
燿耀要曜 南難男楠难 海嗨 陽揚洋楊阳扬杨 漢翰瀚汉 祥翔享 碩朔數硕数 譜普浦谱 穎影盈迎颖
旺望萬万 群勤 創窗创 詮全泉诠 健建見劍见剑 鼎頂顶 元原源圓遠圆远 富福復付复 味衛位卫
鄉香相祥乡 哥歌 中忠終终 鋼剛岡钢刚冈 長常昌长 榮融容龍荣龙 航行 船傳传 國果国
玉裕育宇 山三刪删 兆照召 豐風峰封丰风 永勇詠咏 合和河賀禾贺 庫酷库 仁人任 寶保堡宝
英櫻鷹樱鹰 業葉夜业叶 昇升生聲声 研言延嚴严 伸深生申 興行 載在再载 板版 統通同统
一億益義易亿义 二爾尔 五武伍 六陸陆 八巴 九久酒 十實時石实时 百柏伯 千謙乾谦
灣湾 權权 買买 櫃柜 加嘉 指紙纸 潤润 網网 銀银 醫医 車车 運运 團团 點点 東东
"""


def _phonetics():
    table = {}
    for group in _GROUPS.split():
        keys = {table.get(c, c) for c in group}
        root = min(keys)
        for c in list(table) + list(group):
            if table.get(c, c) in keys:
                table[c] = root
    return table


_SOUNDS = _phonetics()


def normalize_name(text):
    name = unicodedata.normalize("NFKC", text).upper().replace("臺", "台").replace("昇", "升")
    return re.sub(r"[-－]KY$", "", re.sub(r"\s+", "", name))


def phonetic_key(text):
    return "".join(_SOUNDS.get(c, c) for c in normalize_name(text))


def _fold_syllable(syl: str) -> str:
    """台灣常見模糊音收成無聲調鍵：z/zh、c/ch、s/sh、an/ang、en/eng、in/ing、l/n、f/h。"""
    s = re.sub(r"[^a-z]", "", str(syl or "").lower())
    if not s:
        return ""
    for a, b in (("zh", "z"), ("ch", "c"), ("sh", "s")):
        if s.startswith(a):
            s = b + s[len(a):]
            break
    if s[:1] == "n" and not s.startswith("ng"):
        s = "l" + s[1:]
    if s[:1] == "h":
        s = "f" + s[1:]
    for a, b in (("ang", "an"), ("eng", "en"), ("ing", "in")):
        if s.endswith(a):
            s = s[: -len(a)] + b
            break
    return s


def pinyin_fold(text: str) -> str:
    core = "".join(ch for ch in normalize_name(text) if "\u4e00" <= ch <= "\u9fff")
    if not core:
        return _fold_syllable(normalize_name(text).lower())
    try:
        from pypinyin import Style, lazy_pinyin

        return "".join(_fold_syllable(x) for x in lazy_pinyin(core, style=Style.NORMAL))
    except Exception:
        return ""


def search_keys_for(name: str, symbol: str = "") -> List[str]:
    keys = [phonetic_key(name), pinyin_fold(name), normalize_name(name), str(symbol or "").upper()]
    return [k for i, k in enumerate(keys) if k and k not in keys[:i]]


def symbols_view(db_path=None):
    path = str(db_path or _db_path())
    day = _latest_date(path)

    def load():
        rows, inactive = {}, set()
        with _read(path) as con:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "stock_universe" in tables:
                for sid, name, market, active in con.execute(
                    "SELECT stock_id,stock_name,market_type,is_active FROM stock_universe"
                ):
                    if not active:
                        inactive.add(sid)
                    elif name:
                        rows[sid] = (name, market)
            for table in ("daily_quotes", "emerging_quotes"):
                if table not in tables:
                    continue
                cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
                name_col = "stock_name" if "stock_name" in cols else "name"
                market_col = "'EM'" if table == "emerging_quotes" else "market"
                if name_col not in cols:
                    continue
                sql = (f"SELECT stock_id,{name_col},{market_col} FROM {table} "
                       f"WHERE date=(SELECT MAX(date) FROM {table} WHERE date<=?)")
                for sid, name, market in con.execute(sql, (day or "99991231",)):
                    if name and sid not in inactive:
                        rows[sid] = (name, market)
        rows.update({s: (INDEX_NAMES[s], "INDEX") for s in INDEX_NAMES})
        items = [dict(symbol=s, name=n, market=_MARKETS.get(m, m), norm_name=normalize_name(n),
                      phonetic_key=phonetic_key(n), pinyin_fold=pinyin_fold(n),
                      search_keys=search_keys_for(n, s))
                 for s, (n, m) in sorted(rows.items()) if _SYMBOL_RE.fullmatch(s) and m in (*_MARKETS, "INDEX")]
        return {"meta": {"version": 1, "latest_complete": day, "count": len(items), "sounds": _SOUNDS},
                "items": items}

    return _DIRECTORY.get((path, day), 3600, load)


def symbol_names_for(ids, db_path=None) -> Dict[str, str]:
    """從 symbols_view 同一套目錄取中文股名；查無回空字串，不造假。"""
    catalog = symbols_view(db_path)
    by_sid = {str(item.get("symbol") or ""): str(item.get("name") or "")
              for item in catalog.get("items") or []}
    return {sid: by_sid.get(sid, "") for sid in ids}


def _chars_in_order(needle: str, hay: str) -> bool:
    j = 0
    for ch in hay:
        if j < len(needle) and ch == needle[j]:
            j += 1
    return bool(needle) and j == len(needle)


def _search_rank(query: str, item: Dict[str, Any]) -> Optional[int]:
    q = normalize_name(query)
    if not q:
        return None
    sid = str(item.get("symbol") or "")
    name = str(item.get("norm_name") or "")
    qk = phonetic_key(query)
    qpy = pinyin_fold(query)
    keys = list(item.get("search_keys") or []) + [str(item.get("phonetic_key") or ""), str(item.get("pinyin_fold") or "")]
    if q == sid:
        return 0
    if sid.startswith(q):
        return 1
    if q == name:
        return 2
    if name.startswith(q):
        return 3
    if q in name:
        return 4
    if len(q) >= 2 and _chars_in_order(name, q):
        return 4
    if qpy and qpy == str(item.get("pinyin_fold") or ""):
        return 5
    if qpy and str(item.get("pinyin_fold") or "").startswith(qpy) and len(qpy) >= 2:
        return 6
    if qk and qk == str(item.get("phonetic_key") or ""):
        return 7
    if qk and str(item.get("phonetic_key") or "").startswith(qk):
        return 8
    if qk and qk in str(item.get("phonetic_key") or "") and len(qk) >= 2:
        return 9
    blob = " ".join(keys)
    if qpy and len(qpy) >= 2 and qpy in blob:
        return 10
    if qk and len(qk) >= 2 and qk in blob:
        return 11
    return None


def search_symbols_view(query: str, *, db_path: Optional[str] = None, limit: int = 10) -> Dict[str, Any]:
    catalog = symbols_view(db_path)
    ranked: List[Tuple[int, int, Dict[str, Any]]] = []
    for item in catalog.get("items") or []:
        rank = _search_rank(query, item)
        if rank is None:
            continue
        ranked.append((rank, len(str(item.get("norm_name") or "")), item))
    ranked.sort(key=lambda row: (row[0], row[1], row[2].get("symbol") or ""))
    items = [row[2] for row in ranked[: max(1, min(int(limit), 20))]]
    return {"meta": {"query": query, "count": len(items), "universe": catalog.get("meta", {}).get("count")}, "items": items}


def handle_symbols(handler):
    try:
        _send_json(handler, 200, symbols_view(), "no-cache")
    except sqlite3.Error:
        _send_json(handler, 503, {"error": "db_unavailable"}, "no-store")


def handle_symbol_search(handler, query: str):
    try:
        _send_json(handler, 200, search_symbols_view(query), "no-cache")
    except sqlite3.Error:
        _send_json(handler, 503, {"error": "db_unavailable"}, "no-store")


def _ymd(value: Any) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())[:8]


def _num(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None


# ---------------------------------------------------------------------------
# 表現層
# ---------------------------------------------------------------------------
_NAME_ZH: Optional[Dict[str, str]] = None


def primary_name_zh(code: Any) -> str:
    """主判中文名。single_verdict 會連帶載入 chart_patterns→matplotlib.pyplot，
    表現層要能給靜態圖與網頁共用而不拖進繪圖庫，所以直接讀同一份 NAME_ZH 字面值。"""
    global _NAME_ZH
    if _NAME_ZH is None:
        import ast

        tree = ast.parse((Path(__file__).resolve().parent / "single_verdict.py").read_text(encoding="utf-8"))
        found: Dict[str, str] = {}
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "NAME_ZH" for t in node.targets):
                found = dict(ast.literal_eval(node.value))
                break
        _NAME_ZH = found
    key = str(code or "")
    return _NAME_ZH.get(key, key)


def _is_index(payload: Dict[str, Any]) -> bool:
    meta = payload.get("meta") or {}
    return bool(meta.get("is_index")) or str(meta.get("market") or "") == "index"


def fmt_px(value: Any, *, index: bool = False) -> str:
    px = _num(value)
    if px is None:
        return "—"
    if index:
        return f"{px:,.2f}"
    return f"{px:.2f}".rstrip("0").rstrip(".")


def fmt_pct(value: Optional[float]) -> str:
    if value is None:
        return "—"
    return f"{value:+.1f}%"


def _dist_pct(px: Optional[float], base: Optional[float]) -> Optional[float]:
    if px is None or base is None or base == 0:
        return None
    return round((float(px) / float(base) - 1.0) * 100.0, 2)


def _tick_size(price: float) -> float:
    from wave_price_basis import tw_tick_size

    return float(tw_tick_size(price))


def _limit_prices(ref: Optional[float], market: str) -> Tuple[Optional[float], Optional[float]]:
    """上市櫃 ±10% 漲跌停，依升降單位往內取整；興櫃與指數沒有漲跌停。"""
    if ref is None or ref <= 0 or market in ("emerging", "index", "EM", "INDEX"):
        return None, None
    from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

    def _snap(value: float, rounding: str) -> float:
        tick = Decimal(str(_tick_size(value)))
        units = (Decimal(str(value)) / tick).quantize(Decimal(1), rounding=rounding)
        return float(units * tick)

    up = _snap(round(ref * 1.1, 8), ROUND_FLOOR)
    down = _snap(round(ref * 0.9, 8), ROUND_CEILING)
    return up, down


def _last_bars(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    bars = payload.get("bars_daily") or []
    last = bars[-1] if bars else {}
    prev = bars[-2] if len(bars) >= 2 else {}
    return last, prev


def _quote_numbers(payload: Dict[str, Any]) -> Dict[str, Any]:
    last, prev = _last_bars(payload)
    raw_c = _num((last.get("ohlc_raw") or {}).get("c"))
    adj_c = _num((last.get("ohlc_adj") or {}).get("c"))
    adj_prev = _num((prev.get("ohlc_adj") or {}).get("c"))
    ref = None
    if raw_c is not None and adj_c and adj_prev:
        # 參考價換到當期原始口徑，除權息當天的漲跌才不會把配息算成跌幅。
        ref = raw_c * adj_prev / adj_c
    change = None if ref is None or raw_c is None else raw_c - ref
    pct = None if ref in (None, 0) or change is None else change / ref * 100.0
    return {"price_raw": raw_c, "price_adj": adj_c, "ref_raw": ref, "change": change, "change_pct": pct}


def _basis_adjusted(meta: Dict[str, Any]) -> bool:
    """近期價格調整來自推估跳空，不是官方除權息。"""
    from wave_price_basis import is_basis_adjust_note

    return bool(meta.get("in_fill_window")) and is_basis_adjust_note(meta.get("dual_basis_note"))


def _still_filling(payload: Dict[str, Any]) -> bool:
    """盤中 K 線沿用最後一根日 K 的判斷：官方除權息、仍在觀察窗內且還沒填完。"""
    meta = payload.get("meta") or {}
    tag = _last_bars(payload)[0].get("naked_k_tag")
    return bool(meta.get("in_fill_window")) and not _basis_adjusted(meta) and tag in ("EX_RIGHTS_FILL", "EX_RIGHTS_GAP")


def _badges(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    meta = payload.get("meta") or {}
    verdict = payload.get("verdict") or {}
    out: List[Dict[str, Any]] = []
    disp = meta.get("disposition_info") or {}
    if meta.get("is_disposition"):
        span = f"{_ymd(disp.get('start_date'))[4:]}～{_ymd(disp.get('end_date'))[4:]}" if disp.get("start_date") else ""
        minutes = disp.get("match_interval_min")
        label = "處置" + (f" {minutes} 分盤" if minutes else "") + (f" {span}" if span else "")
        out.append({"code": "disposition", "label": label.strip(), "level": "stop"})
    if meta.get("is_liquidity_frozen"):
        out.append({"code": "liquidity_frozen", "label": "興櫃凍結", "level": "stop"})
    if meta.get("in_fill_window"):
        label = "價格基準調整" if _basis_adjusted(meta) else "除權息填息窗"
        out.append({"code": "fill_window", "label": label, "level": "caution"})
    if meta.get("high_vol_reversal_recheck") or verdict.get("high_vol_reversal_recheck") or any(
        a.get("code") == "high_vol_reversal_recheck" for a in meta.get("freshness_alerts") or []
    ):
        out.append({"code": "high_vol_reversal_recheck", "label": "爆量長黑警戒", "level": "caution"})
    parabolic = _parabolic_state(verdict)
    if parabolic == "exhaust":
        out.append({"code": "high_deviation", "label": "高乖離轉黑", "level": "caution"})
    elif parabolic == "run":
        out.append({"code": "high_deviation_run", "label": "高乖離急漲", "level": "caution"})
    return out


def _parabolic_state(verdict: Dict[str, Any]) -> Optional[str]:
    """轉黑只認 PARABOLIC_EXHAUST_WARN；漲停鎖死／強勢紅 K 的 PARABOLIC_RUN 是急漲，不是轉黑。"""
    flags = verdict.get("secondary_flags") or []
    if str(verdict.get("sub_tag") or "") == "PARABOLIC_EXHAUST_WARN" or "parabolic_exhaust_warn" in flags:
        return "exhaust"
    if str(verdict.get("primary_code") or "") == "PARABOLIC_RUN":
        return "run"
    return None


def _regime(payload: Dict[str, Any]) -> Dict[str, Any]:
    ctx = (payload.get("meta") or {}).get("market_regime_context") or {}
    twii = str(ctx.get("twii_regime") or "")
    if twii == "unavailable":
        twii = ""
    sox = str(ctx.get("us_sox_night_flag") or "")
    if sox == "unavailable":
        sox = ""
    direction = (payload.get("verdict") or {}).get("direction")
    index = _is_index(payload)
    macro = macro_regime(ctx.get("twii_pct"), ctx)
    if macro is None:
        swing = ctx.get("swing_structure_light")
        if swing == "unavailable":
            swing = None
        if ctx.get("systemic_risk_off"):
            macro = "risk_off"
        elif (swing or twii) == "bull":
            macro = "tailwind"
        elif twii or swing:
            macro = "chop"
    headwind = macro == "risk_off" and direction in ("bull", "both") and not index
    parts = []
    if twii and not index:
        parts.append("加權" + {"bear": "偏空", "bull": "偏多"}.get(twii, "盤整"))
    if sox:
        parts.append("費半" + ("偏弱" if sox == "headwind" else "偏強" if sox == "tailwind" else "持平"))
    level = "caution" if macro == "risk_off" else ("tailwind" if macro == "tailwind" else "neutral")
    return {
        "twii_regime": twii or None,
        "sox_flag": sox or None,
        "headwind": headwind,
        "macro_regime": macro,
        "label": "・".join(parts) if parts else "大盤資料缺",
        "level": level,
        "as_of": ctx.get("as_of"),
        "dual_safety_light": {
            "systemic_risk_light": ctx.get("systemic_risk_light") or ("red" if macro == "risk_off" else "green"),
            "systemic_risk_off": bool(ctx.get("systemic_risk_off") or macro == "risk_off"),
            "swing_structure_light": ctx.get("swing_structure_light") or None,
            "tx_night_pct": ctx.get("tx_night_pct"),
            "sox_pct": ctx.get("sox_pct"),
            "futures_oi_neutral": True,
        },
    }


def _alt_names(payload: Dict[str, Any], limit: int = 2) -> List[Dict[str, Any]]:
    rows = []
    for alt in ((payload.get("verdict") or {}).get("alternatives") or [])[:limit]:
        code = str(alt.get("code") or "")
        rows.append({
            "code": code,
            "name": _plain(primary_name_zh(code)),
            "direction": alt.get("direction"),
            "role": alt.get("role"),
            "reason": alt.get("reason"),
        })
    return rows


def _regime_banner(payload: Dict[str, Any], regime: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    meta = payload.get("meta") or {}
    verdict = payload.get("verdict") or {}
    levels = payload.get("levels") or {}
    primary = str(verdict.get("primary_code") or "")
    index = _is_index(payload)
    banner = None
    if meta.get("is_disposition"):
        banner = {
            "code": "disposition",
            "level": "stop",
            "title": "處置分盤",
            "honesty": "禁判主力・停用常規量比",
        }
    elif meta.get("is_liquidity_frozen"):
        banner = {"code": "liquidity_frozen", "level": "stop", "title": "興櫃流動性凍結", "honesty": "禁判主力・停用常規量比"}
    elif _parabolic_state(verdict) == "exhaust":
        banner = {"code": "high_deviation", "level": "caution", "title": "高乖離轉黑警戒", "honesty": str(verdict.get("risk_note") or "防回吐倒貨").replace("高乖離轉黑警戒・", "")}
    elif _parabolic_state(verdict) == "run":
        banner = {"code": "high_deviation_run", "level": "caution", "title": "高乖離急漲警戒", "honesty": "勿追高，等量縮拉回確認支撐"}
    elif not index:
        macro = regime.get("macro_regime")
        if macro == "risk_off" or regime.get("headwind"):
            banner = {"code": "market_risk_off", "level": "caution", "title": "大盤風險警戒", "honesty": regime.get("label")}
        elif macro == "tailwind":
            banner = {"code": "market_tailwind", "level": "neutral", "title": "大盤順風", "honesty": regime.get("label")}
        elif macro == "chop" or regime.get("twii_regime"):
            banner = {
                "code": "market_chop",
                "level": "neutral",
                "title": "大盤震盪（波段偏弱・不擋反彈）",
                "honesty": regime.get("label"),
            }
    if banner is None:
        return None
    ref = None
    if primary in GUARDED_PRIMARIES and primary != "LIQUIDITY_FROZEN" and not meta.get("is_liquidity_frozen"):
        alts = [] if meta.get("is_disposition") else _alt_names(payload, limit=1)
        anchors = ((payload.get("anchors_vs_view_extremes") or {}).get("structural_anchors") or {})
        lo = _num((anchors.get("low") or {}).get("price"))
        hi = _num((anchors.get("high") or {}).get("price"))
        defense = _num(levels.get("defense_px"))
        alt_text = alts[0]["name"] if alts else "區間"
        text = f"底層結構參考：{alt_text}"
        if defense is not None and lo is not None:
            text += f"・防守 {fmt_px(defense, index=index)}／錨低 {fmt_px(lo, index=index)}"
        context = payload.get("wave_context") or verdict.get("wave_context") or {}
        note = payload.get("wave_anchor_note") or (context.get("wave_anchor_note") if isinstance(context, dict) else context)
        if meta.get("is_disposition") and isinstance(note, str) and note:
            legs = re.search(r"第4浪錨點 ([\d.]+)，近端次低 ([\d.]+)，.*?腿長為 ([\d.]+)。.*?腿為 ([\d.]+)。", note)
            if legs:
                low, higher, upper, base = map(lambda n: fmt_px(n, index=index), legs.groups())
                note = f"五浪 {low}→{base}／{higher}→{upper}"
            text = "底層結構參考：" + note
        ref = {
            "alt": alts[0] if alts else None,
            "defense_px": defense,
            "anchor_low": lo,
            "anchor_high": hi,
            "text": _plain(text),
        }
    banner["underlying_structure_ref"] = ref
    return banner


def _wave_overlay_source(payload: Dict[str, Any], px: Optional[float] = None) -> Optional[str]:
    """主圖五浪節點來源（白話）。無相符錨點就不標。"""
    matched = []
    for row in payload.get("support_ladder") or []:
        if str(row.get("source") or "") != "wave_anchor":
            continue
        price = _num(row.get("price"))
        if px is not None and (price is None or abs(price - px) > 1e-9):
            continue
        lab = str(row.get("label") or "")
        if "(4)" in lab or "測底" in lab:
            matched.append("第4浪測底")
        elif "(1)" in lab:
            matched.append("第1浪錨點")
    for segment in payload.get("overlay_segments") or []:
        for key in ("start_point", "end_point"):
            pt = segment.get(key) or {}
            lab = str(pt.get("label") or pt.get("name") or "")
            if "(4)" in lab or "測底" in lab:
                matched.append("第4浪測底")
            elif "(1)" in lab:
                matched.append("第1浪錨點")
    for name in ("第4浪測底", "第1浪錨點"):
        if name in matched:
            return name
    return None


def _three_lines(payload: Dict[str, Any], close_adj: Optional[float]) -> Dict[str, Any]:
    meta = payload.get("meta") or {}
    levels = payload.get("levels") or {}
    verdict = payload.get("verdict") or {}
    index = _is_index(payload)
    fill = bool(meta.get("in_fill_window"))
    direction = str(verdict.get("direction") or "") or None
    defense = _num(levels.get("defense_px"))
    invalidation = _num(levels.get("invalidation_px"))
    confirm = _num(levels.get("confirm_px"))
    raw_of = {
        "defense": _num(levels.get("defense_raw")),
        "invalidation": _num(levels.get("invalidation_raw")),
        "confirm": _num(levels.get("confirm_raw")),
    }
    # 只有真的同價才併成一行；價差再小也分開列，收破文案與風報比才對得到畫面上的失效價。
    same = defense is not None and invalidation is not None and abs(defense - invalidation) < 1e-9
    distances = _line_state(close_adj, {**levels, "direction": direction})[1]

    def _row(key: str, label: str, px: Optional[float], note: str) -> Dict[str, Any]:
        raw = raw_of.get(key) if fill else None
        show_raw = raw is not None and px is not None and abs(raw - px) > 1e-9
        return {
            "key": key,
            "label": label,
            "px_adj": px,
            "px_raw": raw if show_raw else None,
            "px_text": fmt_px(px, index=index),
            "raw_text": f"原{fmt_px(raw, index=index)}" if show_raw else None,
            "dist_pct": _dist_pct(px, close_adj),
            "dist_text": fmt_pct(_dist_pct(px, close_adj)),
            "distance_text": distances.get(key, "—"),
            "note": note,
        }

    rows = []
    if confirm is not None:
        rows.append(_row("confirm", "確認", confirm, str(levels.get("next_stage") or levels.get("confirm_reason") or "站穩升格")))
    if same:
        merged = _row("defense", "防守=失效", defense, "同價結構界線")
        merged["key"] = "defense_invalidation"
        merged["merged_text"] = f"防守=失效 {fmt_px(defense, index=index)}"
        rows.append(merged)
    else:
        defense_note = "第一防守"
        wave_src = _wave_overlay_source(payload, defense)
        primary = str(verdict.get("primary_code") or "")
        if primary == "BOTTOM_ABC_BOUNCE" and wave_src:
            defense_note = f"對應{wave_src}"
        if defense is not None:
            rows.append(_row("defense", "防守", defense, defense_note))
        if invalidation is not None:
            rows.append(_row("invalidation", "失效", invalidation, "結構失效"))
    equal_basis = fill and any(v is not None for v in raw_of.values()) and not any(r["raw_text"] for r in rows)
    return {
        "direction": direction,
        "confirm_raw": raw_of["confirm"],
        "defense_equals_invalidation": bool(same),
        "rows": rows,
        "dual_basis": fill,
        "dual_basis_note": "當期還原=原始" if equal_basis else ("還原價／原始價並列" if fill else None),
        "trigger_mode": levels.get("trigger_mode"),
    }


def _intraday_reason(sid: str, status: Optional[str], payload: Optional[Dict[str, Any]] = None) -> Optional[str]:
    key = str(sid or "").strip().upper()
    meta = (payload or {}).get("meta") or {}
    meta_sid = str(meta.get("symbol") or "").strip().upper()
    names = {key, meta_sid, INDEX_ALIASES.get(key, ""), INDEX_ALIASES.get(meta_sid, "")}
    if status == "missing" and names & {"OTC", "TWOII", "TWC00"}:
        return "櫃買指數目前僅提供日線與波浪結構，盤中分K尚未同步"
    return None


def _rr_status_fields(payload: Dict[str, Any], presentation: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    watching = (payload or {}).get("watching_view") or {}
    levels = (payload or {}).get("levels") or {}
    defense = _num(levels.get("defense_px"))
    if defense is None:
        defense = _num(watching.get("defense_px"))
    invalidation = _num(levels.get("invalidation_px"))
    if invalidation is None:
        invalidation = _num(watching.get("invalidation_px"))
    rr1 = _num(watching.get("rr1"))
    rows = (((presentation or {}).get("targets_view") or {}).get("rows")) or []
    if not rows:
        for item in levels.get("targets") or []:
            rows.append({"target_px": item.get("target_px"), "status": item.get("status")})
    priced = [r for r in rows if _num(r.get("target_px")) is not None]
    open_tg = [r for r in priced if str(r.get("status") or "") != "reached"]
    if defense is None and invalidation is None:
        return {
            "rr1": rr1,
            "rr_status": "no_defense",
            "rr_reason": "暫無有效防守位",
        }
    if priced and not open_tg:
        return {
            "rr1": None,
            "rr_status": "target_reached",
            "rr_reason": "已觸及目標區・暫無新風報比",
        }
    return {"rr1": rr1, "rr_status": None, "rr_reason": None}


def _target_rr(price, target, invalidation, bear, reached):
    if reached or not price or not target or not invalidation:
        return None
    sign = -1 if bear else 1
    risk = sign * (price - invalidation)
    gain = sign * (target - price)
    return round(gain / risk, 4) if risk > 0 and gain > 0 else None


def _upside_watch_label(quote_price, confirm, open_targets, ladder, fallback, fmt):
    """多方觀察位必須高於現價；過期目標改標已達標／下一階壓力。"""
    cands = []
    if confirm is not None:
        cands.append(confirm)
    for row in open_targets or []:
        px = _num(row.get("target_px"))
        if px is not None:
            cands.append(px)
    above = [p for p in cands if quote_price is None or p > quote_price]
    if above:
        return fmt(min(above))
    for row in ladder or []:
        px = _num(row.get("price"))
        if px is not None and quote_price is not None and px > quote_price:
            return fmt(px)
    return "已達標，改看下一階壓力" if quote_price is not None else (fallback or "上方壓力")


def _header_volume(volume: Any, meta: Dict[str, Any]) -> Any:
    """台股現貨指數的日量統一成張；以股記錄的來源換算，期貨與其他指數原樣。"""
    if str(meta.get("symbol") or "").upper() not in {"TWII", "OTC", "TWOII", "TWC00"}:
        return volume
    from stock_risk_brief import _index_lots

    vol = _num(volume)
    lots = _index_lots(vol)
    return volume if lots == vol else float(round(lots))


def _unify_card_levels(payload: Dict[str, Any]) -> Dict[str, Any]:
    """卡片確認／防守只認 levels 一組，避免頂部與三線印兩套價。"""
    out = dict(payload)
    levels = dict(out.get("levels") or {})
    confirm = _num(levels.get("confirm_px"))
    defense = _num(levels.get("defense_px"))
    invalidation = _num(levels.get("invalidation_px"))
    watching = dict(out.get("watching_view") or {})
    holding = dict(out.get("holding_view") or {})
    watching["confirm_px"] = confirm
    watching["defense_px"] = defense
    watching["invalidation_px"] = invalidation
    holding["defense_px"] = defense
    holding["short_defense_px"] = defense
    holding["invalidation_px"] = invalidation
    holding["swing_invalidation_px"] = invalidation
    holding["structure_protect_px"] = defense
    out["watching_view"] = watching
    out["holding_view"] = holding
    return out


def _targets_view(payload: Dict[str, Any], price_adj: Optional[float]) -> Dict[str, Any]:
    levels = payload.get("levels") or {}
    verdict = payload.get("verdict") or {}
    index = _is_index(payload)
    verdict_bear = str(verdict.get("direction") or "") == "bear"
    rows = []
    for item in levels.get("targets") or []:
        side = target_direction(item)
        bear = side == "bear" if side else verdict_bear
        target = _num(item.get("target_px"))
        linear = _num(item.get("linear_target"))
        log = _num(item.get("log_target"))
        start = _num(item.get("wave_start_px"))
        end = _num(item.get("wave_end_px"))
        leg = None
        if start and end:
            leg = abs(end - start) / min(abs(start), abs(end))
        dual_track = bool(log is not None and linear is not None and leg is not None and leg >= 0.40 and abs(log - linear) > 1e-9)
        status = str(item.get("status") or "open")
        if target is not None and price_adj is not None:
            status = target_status("bear" if bear else "bull", price_adj, target)
        rr = _target_rr(price_adj, target, _num(levels.get("invalidation_px")), bear, status == "reached")
        ratio = _num(item.get("ratio"))
        family = str(item.get("method_family") or "")
        from_confirm = family == "confirm_extension"
        family = {"swing_equal": "波段等長", "w5_equal": "五浪等長", "w3_extension": "三浪延伸",
                  "abc_equal": "修正等長"}.get(family, family if re.search("[一-鿿]", family) else "波段推估")
        anchor = f"{family} {ratio:g}倍" if ratio is not None else family
        if start is not None and end is not None:
            anchor += f"（{fmt_px(start, index=index)}→{fmt_px(end, index=index)}）"
        if from_confirm:
            base = _num(levels.get("confirm_px")) or _num(item.get("anchor_px"))
            anchor = f"自確認價 {fmt_px(base, index=index)} 外推前段價差" + (f" {ratio:g}倍" if ratio is not None else "")
        rows.append({
            "label": f"目標{len(rows) + 1}",
            "target_px": target,
            "px_text": fmt_px(target, index=index),
            "linear_px": linear,
            "log_px": log if dual_track else None,
            "linear_text": fmt_px(linear, index=index),
            "log_text": fmt_px(log, index=index) if dual_track else None,
            "dual_track": dual_track,
            "rr": rr,
            "rr_text": f"{rr:.2f}" if rr is not None else "—",
            "status": status,
            "status_text": "已達標" if status == "reached" else "未達",
            "dist_pct": _dist_pct(target, price_adj),
            "anchor_note": anchor.strip(),
        })
    return {
        "rows": rows,
        "empty_text": None if rows else "目前無可用目標價",
        "suppressed_reason": levels.get("targets_suppressed_reason"),
        "basis": levels.get("targets_basis") or "adj",
        "rr_note": "保守賺賠比＝目標空間 ÷ 失效風險",
        "method_note": "一般＝加相同價差；等比例＝乘相同漲幅％",
    }


def _bear_hold(payload, price_adj):
    verdict, levels = payload.get("verdict") or {}, payload.get("levels") or {}
    confirm, defense = _num(levels.get("confirm_px")), _num(levels.get("defense_px"))
    if confirm and defense and (price_adj < confirm if price_adj else verdict.get("match_status") == "confirmed"):
        index = _is_index(payload)
        return f"已破確認價 {fmt_px(confirm, index=index)}，守壓力 {fmt_px(defense, index=index)} 下維持空方防守"
    return None


def _scenarios(payload: Dict[str, Any], lines: Dict[str, Any], targets: Dict[str, Any]) -> Dict[str, Any]:
    levels = payload.get("levels") or {}
    verdict = payload.get("verdict") or {}
    dual = payload.get("dual_scenarios") or {}
    index = _is_index(payload)
    defense = _num(levels.get("defense_px"))
    invalidation = _num(levels.get("invalidation_px"))
    confirm = _num(levels.get("confirm_px"))
    bear = str(verdict.get("direction") or "") == "bear"
    suppressed = dual.get("suppressed_reason") or levels.get("targets_suppressed_reason")
    open_targets = [r for r in targets.get("rows") or [] if r.get("status") != "reached"]
    nxt = open_targets[0]["px_text"] if open_targets else None
    confirmed = _bear_hold(payload, _quote_numbers(payload)["price_adj"]) if bear else None
    if (suppressed and not confirmed) or defense is None:
        reason = {"liquidity_frozen": "流動性凍結"}.get(str(suppressed or "").lower(), "缺結構價位")
        return {"lines": [f"暫不給條件劇本（{reason}）", "等待結構與量能恢復可判讀"], "suppressed_reason": suppressed}
    fx = lambda v: fmt_px(v, index=index)  # noqa: E731
    if bear:
        first = confirmed or f"壓在 {fx(defense)} 之下 → 觀察 {fx(confirm) if confirm is not None else (nxt or '下一支撐')}"
        second = f"收上 {fx(invalidation)} → 空方結構失效，轉看多方重估"
    else:
        hold_to = _upside_watch_label(
            _quote_numbers(payload)["price_adj"], confirm, open_targets,
            payload.get("support_ladder") or [], nxt or "上方壓力", fx,
        )
        first = f"守住 {fx(defense)} → 觀察 {hold_to}"
        below = None
        for row in payload.get("support_ladder") or []:
            px = _num(row.get("price"))
            if px is not None and invalidation is not None and px < invalidation - 1e-9:
                below = px
                break
        second = f"收破 {fx(invalidation)} → " + (f"轉看 {fx(below)}" if below is not None else "重新評估下一層支撐")
    return {"lines": [first, second], "suppressed_reason": None}


def _discipline(payload: Dict[str, Any], price_adj: Optional[float]) -> Dict[str, Any]:
    meta = payload.get("meta") or {}
    verdict = payload.get("verdict") or {}
    levels = payload.get("levels") or {}
    index = _is_index(payload)
    fx = lambda v: fmt_px(v, index=index)  # noqa: E731
    defense = _num(levels.get("defense_px"))
    invalidation = _num(levels.get("invalidation_px"))
    confirm = _num(levels.get("confirm_px"))
    direction = str(verdict.get("direction") or "")
    if meta.get("is_liquidity_frozen"):
        return {"text": "流動性凍結：不進場，只觀察成交恢復", "level": "stop"}
    if price_adj is not None and invalidation is not None:
        broken = (direction == "bear" and price_adj > invalidation) or (direction != "bear" and price_adj < invalidation)
        if broken:
            return {"text": f"已越過失效 {fx(invalidation)}：結構作廢，不加碼", "level": "stop"}
    if meta.get("is_disposition"):
        guard = f"只看防守 {fx(defense)} 守不守" if defense is not None else "只觀察"
        return {"text": f"處置分盤：{guard}，不追價", "level": "caution"}
    if direction == "bear":
        confirmed = _bear_hold(payload, price_adj)
        if confirmed:
            return {"text": confirmed, "level": "caution"}
        hold = f"站回 {fx(defense)} 前不做多" if defense is not None else "不做多"
        tail = f"，收破 {fx(confirm)} 確認轉弱" if confirm is not None else ""
        return {"text": hold + tail, "level": "caution"}
    if str(verdict.get("primary_code") or "") == "PARABOLIC_RUN" and confirm is not None and defense is not None:
        return {"text": f"乖離過大不追高，觀察回測 {fx(confirm)}，失守 {fx(defense)} 轉弱", "level": "caution"}
    if confirm is not None and defense is not None and abs(confirm - defense) < 1e-9:
        return {"text": f"關鍵多空分界位 {fx(confirm)}（站上偏強、跌破轉弱）", "level": "neutral"}
    if verdict.get("launch_allowed") and confirm is not None and defense is not None:
        return {"text": f"站穩 {fx(confirm)} 才執行，跌破 {fx(defense)} 停損", "level": "action"}
    if confirm is not None and defense is not None:
        return {"text": f"等待：站穩 {fx(confirm)} 升格，失守 {fx(defense)} 轉弱", "level": "neutral"}
    if defense is not None:
        return {"text": f"觀察：守住 {fx(defense)} 前不動作", "level": "neutral"}
    return {"text": "資料不足：不動作", "level": "neutral"}


_REASON_ZH = {
    "break_or_regime": "突破或制度切換",
    "post_break_released": "破位後釋放",
    "reverse_risk_release": "反向風險釋放",
    "post_break_quiet": "破位後靜待確認",
    "parabolic_cooled": "高乖離降溫",
    "parabolic_priority": "高乖離優先",
    "price_moved": "價位已移動",
    "await_second_day": "待第二日確認",
    "confirmed_two_days": "連續兩日確認",
}


def _quick_read(payload: Dict[str, Any]) -> Dict[str, Any]:
    verdict = payload.get("verdict") or {}
    prev = verdict.get("prev_day_primary")
    now_name = verdict.get("primary_name_zh") or primary_name_zh(verdict.get("primary_code"))
    reason = verdict.get("state_change_reason")
    prev_name = primary_name_zh(prev) if prev else ""
    text = f"昨 {prev_name} → 今 {now_name}" if prev_name and prev_name != "—" else f"今 {now_name}"
    if reason:
        text += f"（{_REASON_ZH.get(str(reason), '結構更新')}）"
    return {"text": _plain(text), "prev": prev, "now": verdict.get("primary_code"), "reason": reason}


def _missing_data_text(meta: Dict[str, Any], intra: Dict[str, Any]) -> str:
    """把資料不完整的實際缺項講清楚。"""
    latest, market_day = _ymd(meta.get("latest_daily_date")), _ymd(meta.get("market_latest_complete_date"))
    md = lambda d: f"{d[4:6]}/{d[6:]}"  # noqa: E731
    gaps = []
    if str(meta.get("data_status")) == "stale":
        if len(latest) == 8 and len(market_day) == 8 and latest < market_day:
            gaps.append(f"日 K 只到 {md(latest)}（市場最新 {md(market_day)}）")
        else:
            gaps.append("缺最新日 K")
    state = str(intra.get("60m") or "")
    if state and state != "ok":
        gaps.append("60 分 K 筆數不足" if state == "partial" or intra.get("count_60m") else "缺 60 分 K")
    return "資料缺項：" + "、".join(gaps) if gaps else "資料缺項：60 分 K 當日筆數不足"


def _health_warnings(payload: Dict[str, Any], intraday_status: Optional[str]) -> List[Dict[str, Any]]:
    meta = payload.get("meta") or {}
    macro = payload.get("macro_weekly_levels") or {}
    intra = meta.get("intraday_availability") or {}
    out: List[Dict[str, Any]] = []
    if intra and not intra.get("intraday_vol_reliable", True):
        note = str(intra.get("vol_coverage_note") or "分 K 量不可靠").replace("vr5/vr20", "五／二十日量比")
        out.append({"code": "intraday_vol_unreliable", "text": note})
    as_of = _ymd(meta.get("latest_daily_date") or meta.get("as_of_date"))
    last_days = []
    for tf in TF_ALLOWED:
        bars = payload.get(f"bars_{tf}") or []
        if bars:
            last_days.append(_ymd(bars[-1].get("trade_date") or bars[-1].get("timestamp")))
    last_bar_day = max((d for d in last_days if d), default="")
    if last_bar_day and as_of and last_bar_day >= as_of and intraday_status == "stale_prev_day":
        pass
    elif intraday_status in ("missing", "unavailable_frozen", "stale_prev_day"):
        text = {
            "missing": "分 K 缺資料，不以日 K 充數",
            "unavailable_frozen": "凍結或興櫃無分 K 來源",
            "stale_prev_day": "分 K 只到前一交易日",
        }[intraday_status]
        out.append({"code": f"intraday_{intraday_status}", "text": text})
    if macro.get("is_truncated_history"):
        out.append({"code": "truncated_history", "text": f"歷史自 {macro.get('history_start') or '—'} 起，長期結構可能不完整"})
    if str(meta.get("data_status") or "complete") != "complete":
        out.append({"code": "data_partial", "text": _missing_data_text(meta, intra)})
    for alert in meta.get("freshness_alerts") or []:
        code = str(alert.get("code") or "")
        if code == "intraday_vol_low_coverage":
            continue
        if alert.get("recheck_required"):
            reason = {"high_vol_reversal_recheck": "爆量長黑", "stale_daily": "日線落後"}.get(code, "行情異動")
            out.append({"code": code, "text": "盤後需重新覆核：" + reason})
    return out


_K_NAMES = {
    "REGULAR": "一般線", "UPPER_WICK": "上影線", "LOWER_WICK": "下影線",
    "STRONG_BLACK": "強勢長黑", "STRONG_RED": "強勢長紅", "LONG_BLACK": "長黑", "LONG_RED": "長紅",
    "DISPOSITION_BAR": "處置分盤", "LIQUIDITY_FROZEN": "流動凍結", "EX_RIGHTS_FILL": "填息中",
    "EX_RIGHTS_GAP": "除權息缺口", "BASIS_ADJUST_GAP": "基準調整缺口", "EMERGING_AVG_ONLY": "僅有均價", "POST_DISPOSITION_TURNOVER": "解禁換手",
    "locked_up": "漲停鎖死", "locked_dn": "跌停鎖死",
}


# 實體漲跌幅不到這個比例，就不叫長紅或長黑。
LONG_BODY_MIN_PCT = {"stock": 1.5, "index": 0.8}


def _k_text(tag: Any, ohlc: Optional[Dict[str, Any]], *, index: bool = False) -> str:
    """K 線型態名稱。分類只看實體佔全幅的比例，這裡再檢查實體本身夠不夠長。"""
    text = _K_NAMES.get(tag, "未判")
    if tag not in ("STRONG_BLACK", "STRONG_RED", "LONG_BLACK", "LONG_RED"):
        return text
    o, c = _num((ohlc or {}).get("o")), _num((ohlc or {}).get("c"))
    if not o or not c or abs(c / o - 1.0) * 100.0 >= LONG_BODY_MIN_PCT["index" if index else "stock"]:
        return text
    return "小黑K" if tag.endswith("BLACK") else "小紅K"


def _last_k_text(payload: Dict[str, Any]) -> str:
    last, _ = _last_bars(payload)
    return _k_text(last.get("naked_k_tag"), last.get("ohlc_adj") or last.get("ohlc_raw"), index=_is_index(payload))


def _mtf_cells(payload: Dict[str, Any], sector_rank: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    verdict = payload.get("verdict") or {}
    meta = payload.get("meta") or {}
    last, _ = _last_bars(payload)
    frozen = bool(meta.get("is_liquidity_frozen"))
    disp = bool(meta.get("is_disposition"))
    mtf = verdict.get("mtf_resonance")
    mtf_key = str(mtf or "")
    mtf_mapped = {
        "aligned": "共振", "conflict": "衝突", "unavailable": "缺分K",
        "conf60_conflict_bear": "60分偏空衝突", "conf60_conflict_bull": "60分偏多衝突",
    }
    if mtf_key in mtf_mapped:
        mtf_text = mtf_mapped[mtf_key]
    else:
        zh = str(verdict.get("mtf_label_zh") or "").strip()
        mtf_text = zh if zh else "未判"
    reliable = bool(last.get("vol_reliable")) and not frozen and not disp
    vr5 = _num(last.get("vr5"))
    vol_text = f"{vr5:.1f}倍(5日均)" if reliable and vr5 is not None else "停用量比"
    notes = {"candidate_unconfirmed": "候選未確認", "no_direction": "無明確方向", "neutral_both": "雙向待變",
             "directional": "方向明確", "liquidity_frozen": "流動性凍結"}
    rank_text = "—"
    if sector_rank and sector_rank.get("stale"):
        rank_text = "資金表過期"
    elif sector_rank and sector_rank.get("rank") is not None:
        rank_text = f"第 {sector_rank['rank']} 名"
    return [
        {"key": "mtf", "label": "日/分K共振", "value": mtf_text, "note": notes.get(verdict.get("mtf_reason"))},
        {"key": "naked_k", "label": "K線型態", "value": _last_k_text(payload), "note": None},
        {"key": "volume", "label": "量能", "value": vol_text, "reliable": reliable},
        {"key": "sector", "label": "產業資金", "value": rank_text, "note": (sector_rank or {}).get("sector")},
    ]


def _ladder_preview(rows, close, index):
    if not close:
        return []
    prices = {_num(r.get("price")) for r in rows}
    nearest = sorted((p for p in prices if p and p > 0), key=lambda p: (abs(p - close), p))[:3]
    return [{"px_text": fmt_px(p, index=index), "role": "壓力" if p > close else "支撐" if p < close else "平價"}
            for p in nearest]


def _zh_gt(text: Any) -> str:
    s = str(text or "")
    s = re.sub(r">\s*5\s*日均量", "超過 5 日均量", s)
    return re.sub(r"(?<![<\-A-Za-z/])>(?!=)", "超過 ", s)


def _plain(text):
    s = re.sub(r"\s*A-?B-?C\s*", "三段", str(text or ""), flags=re.I).replace("對數", "等比例")
    s = s.replace("W底（雙重底）", "雙重底").replace("M頭（雙重頂）", "雙重頂")
    s = re.sub(r"\b[A-Z][A-Z_]{2,}\b", "未分類", s)
    return _zh_gt(s)


def _day_adj_ratio(payload, day) -> float:
    """該日日 K 的還原比例；查不到就當 1。"""
    key = _ymd(day)
    for bar in reversed(payload.get("bars_daily") or []):
        if key and _ymd(bar.get("trade_date")) == key:
            raw, adj = _num((bar.get("ohlc_raw") or {}).get("c")), _num((bar.get("ohlc_adj") or {}).get("c"))
            return adj / raw if raw and adj and raw > 0 and adj > 0 else 1.0
    return 1.0


def _why_chain(payload, targets, close):
    """以線價找相同的結構點；沒有相符證據時不把目標起點當防守。"""
    meta, v, lv = (payload.get(k) or {} for k in ("meta", "verdict", "levels"))
    name = _plain(v.get("primary_name_zh") or primary_name_zh(v.get("primary_code")))
    if not re.search("[一-鿿]", name):
        name = "結構尚不明確"
    bear = v.get("direction") == "bear"
    frozen = meta.get("is_liquidity_frozen")
    guard, stop, confirm = (_num(lv.get(k + "_px")) for k in ("defense", "invalidation", "confirm"))
    fx = lambda p: fmt_px(p, index=_is_index(payload))
    segs = payload.get("overlay_segments") or []
    fine = [s for s in segs if s.get("source_tf") == "60m" and s.get("layer") == "subwave_60m_30m"]
    minute = "缺少可判讀的60分K細浪"
    if frozen:
        minute = "成交稀少，暫不判讀60分K"
    elif fine:
        a, b = (fine[-1].get(k) or {} for k in ("start_point", "end_point"))
        start, end = _num(a.get("price")), _num(b.get("price"))
        if start and end:
            # 子浪座標是原始價；跨除權息的那一段改用還原價判斷升降。
            ka, kb = _day_adj_ratio(payload, a.get("trade_date")), _day_adj_ratio(payload, b.get("trade_date"))
            adj_a, adj_b = (start * ka, end * kb) if abs(ka - kb) > 1e-4 else (start, end)
            trend = "上升" if adj_b > adj_a else "下降" if adj_b < adj_a else "持平"
            minute = f"60分K最近一段{trend}（{fx(start)}→{fx(end)}，截至{b.get('time') or b.get('trade_date') or '最近一筆'}）"
    position = f"日K為{name}。{minute}。"
    primary = str(v.get("primary_code") or "")
    wave_src = _wave_overlay_source(payload, guard) or _wave_overlay_source(payload)
    if primary == "BOTTOM_ABC_BOUNCE" and wave_src:
        position += f"主圖波浪疊圖來自五浪結構的{wave_src}，與右卡主判分層並列。"
    if meta.get("in_fill_window"):
        position += "價格基準調整後，結構看還原價。" if _basis_adjusted(meta) else "除權息後，結構看還原價。"

    def source(px):
        for segment in segs:
            if segment.get("layer") != "pattern_bound":
                continue
            pivot_day = _ymd(segment.get("pivot_date"))
            pivot_role = {"TOP": "波段前高", "BOTTOM": "波段前低"}.get(segment.get("pivot_kind"))
            if pivot_role and len(pivot_day) == 8 and px and _num(segment.get("start_px")) == px:
                return f"{pivot_day[4:6]}/{pivot_day[6:]}的{pivot_role}"
            for key in ("start_point", "end_point"):
                pt = segment.get(key) or {}
                date = _ymd(pt.get("trade_date"))
                role = {"TOP": "波段前高", "BOTTOM": "波段前低"}.get(pt.get("kind"))
                if role and len(date) == 8 and _num(pt.get("price")) == px:
                    return f"{date[4:6]}/{date[6:]}的{role}"
        for r in payload.get("support_ladder") or []:
            if not px or _num(r.get("price")) != px:
                continue
            date = _ymd(r.get("date"))
            when = date[4:6] + "/" + date[6:] + "的" if len(date) == 8 else ""
            label = _plain(r.get("label"))
            if r.get("source") == "wave_anchor":
                label = {"主浪錨點 (4)測底": "第4浪回檔低點", "主浪錨點 (1)": "第1浪高點"}.get(label, label)
            label = label.replace("短線洗盤觀察中軸", "短線觀察中線").replace("上方壓力／前高參考", "前高壓力")
            if label and not re.search("[A-Z_]{2,}", label):
                return when + label
        return "目前區間的防守界線" if px == guard else "目前結構的失效界線"

    action = "收上" if bear else "收破"
    defend = "尚未提供防守價。"
    wrong = "尚無足夠資料訂出失效價。"
    if guard:
        effect = "股價仍在這裡之下，弱勢就未解除" if bear else "守住才保留原本走法"
        defend = f"{fx(guard)} 是{source(guard)}，{effect}。"
        if meta.get("is_disposition"):
            defend += "處置分盤期間只觀察，不追價。"
    if stop and guard == stop:
        wrong = f"防守與失效同為 {fx(stop)}，{action}即撤銷原假設。"
    elif stop:
        reason = source(stop)
        effect = "第4浪與第1浪重疊，原五浪推動假設不成立" if (
            not bear and "第1浪高點" in reason and "不重疊" in str(payload.get("wave_anchor_note"))
        ) else "原本的弱勢判斷不成立" if bear else "原本的支撐失效"
        if "波段前低" in reason and "收斂" in name and not bear:
            effect = "收斂區間向下跌破，原假設不成立"
        wrong = f"{fx(stop)} 是{reason}，{action}後{effect}。"
    if frozen:
        defend = (f"{fx(guard)} 只作區間參考。" if guard else "") + "成交不足，不能據此進場。"
    details = []
    dual = payload.get("dual_scenarios") or {}
    if confirm and not frozen and primary == "PARABOLIC_RUN":
        details.append(f"{fx(confirm)} 是 5 日均線回測觀察線，目前乖離過大，不追高。")
    elif confirm and not frozen and not dual.get("suppressed_reason"):
        # 有現價就看現價實際在哪一邊；型態標成已確認，不代表現價已經越過確認價。
        met = (close < confirm if bear else close > confirm) if close else v.get("match_status") == "confirmed"
        verb = ("已跌破" if met else "等收盤跌破") if bear else ("已站上" if met else "等收盤站上")
        details.append(f"{verb} {fx(confirm)} 確認{'轉弱' if bear else '轉強'}。")
    raw = lv.get("targets") or []
    last_leg = None
    suppressed = frozen or dual.get("suppressed_reason") or lv.get("targets_suppressed_reason")
    for t, r in zip(raw[:2] if not suppressed else [], targets["rows"]):
        anchor, a, b, mult = (_num(t.get(k)) for k in ("anchor_px", "wave_start_px", "wave_end_px", "ratio"))
        if t.get("method_family") == "confirm_extension" and mult and (confirm or anchor):
            base = confirm or anchor
            span = _num(t.get("projection_span")) or (abs(b - a) if a and b else None)
            down = (t.get("direction") or ("bear" if bear else "bull")) == "bear"
            size = f"前段價差 {fx(span)} 的 " if span else "前段價差的 "
            how = f"以等比例向下推算{size}{mult:g} 倍" if down else f"加上{size}{mult:g} 倍"
            details.append(f"自確認價 {fx(base)} 起算，{how}，")
            last_leg = None
        elif anchor and a and b and mult:
            if last_leg != (anchor, a, b):
                if t.get("method_family") == "w5_equal":
                    point = "第4浪高點" if bear else "第4浪低點"
                else:
                    point = ""
                details.append(f"自{point} {fx(anchor)} 起算，前段 {fx(a)}→{fx(b)} 相差 {fx(abs(b-a))}。")
                last_leg = (anchor, a, b)
            details.append(f"{'減去' if bear else '加上'} {mult:g} 倍價差，")
        details.append(f"{r['label']} {r['linear_text'] if r['linear_px'] else r['px_text']}")
        if r["log_text"]:
            details.append(f"（等比例 {r['log_text']}）")
        details.append("，已達標。" if r["status"] == "reached" else "。")
    note = str(payload.get("wave_anchor_note") or "")
    alt = re.search(r"近端次低 ([\d.]+)，以次低外推同一腿長為 ([\d.]+)。", note)
    if frozen:
        details = ["成交恢復前，不推估目標。"]
    elif suppressed:
        details.append("目前條件不足，暫停推估目標。")
    elif not raw:
        details.append("目前沒有可用的目標推算依據。")
    elif alt:
        details.append(f"若改從次低 {fx(alt[1])} 起算，等幅為 {fx(alt[2])}。")
    titles = ("現況定位", "為何守這價", "為何破這價算錯", "突破看哪與目標推導")
    summary = "成交太少，先等交易恢復" if frozen else name + (f"・{'壓力' if bear else '支撐'} {fx(guard)}" if guard else "")
    return {"summary_short": summary, "weekly_context": None, "sub60_signal": None,
            "items": [{"title": k, "text": t} for k, t in zip(titles, (position, defend, wrong, "".join(details)))]}


def build_presentation_model(
    payload: Dict[str, Any],
    *,
    quote_mode: str = "close_fixed",
    quote_ts: Optional[str] = None,
    intraday_status: Optional[str] = None,
    sector_rank: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """ChartPayload v2 → 終端／靜態圖共用的表現物件。只讀不改 payload。"""
    meta = payload.get("meta") or {}
    verdict = payload.get("verdict") or {}
    index = _is_index(payload)
    market = str(meta.get("market") or "")
    quote = _quote_numbers(payload)
    up, down = _limit_prices(quote["ref_raw"], market)
    regime = _regime(payload)
    lines = _three_lines(payload, quote["price_adj"])
    targets = _targets_view(payload, quote["price_adj"])
    last, _ = _last_bars(payload)
    close_time = " 15:00" if market == "emerging" else " 13:30"
    ts = quote_ts or (str(last.get("timestamp") or meta.get("as_of_date") or "") + (close_time if quote_mode == "close_fixed" else ""))
    header = {
        "symbol": meta.get("symbol"),
        "name": INDEX_NAMES.get(meta.get("symbol"), meta.get("name") if meta.get("name") != meta.get("symbol") else ""),
        "market": market,
        "is_index": index,
        "price_raw": quote["price_raw"],
        "price_text": fmt_px(quote["price_raw"], index=index),
        "volume": _header_volume(last.get("volume"), meta) if index else last.get("volume"),
        "naked_k_text": _last_k_text(payload),
        "change": quote["change"],
        "change_text": "—" if quote["change"] is None else (("+" if quote["change"] >= 0 else "") + fmt_px(quote["change"], index=index)),
        "change_pct": None if quote["change_pct"] is None else round(quote["change_pct"], 2),
        "change_pct_text": fmt_pct(quote["change_pct"]),
        "limit_up": up,
        "limit_down": down,
        "limit_up_text": fmt_px(up) if up is not None else None,
        "limit_down_text": fmt_px(down) if down is not None else None,
        "at_limit": bool(quote["price_raw"] is not None and ((up is not None and quote["price_raw"] >= up - 1e-9) or (down is not None and quote["price_raw"] <= down + 1e-9))),
        "badges": _badges(payload),
        "quote_mode": quote_mode,
        "quote_ts": ts.strip(),
        "market_regime": regime,
        "as_of_date": meta.get("as_of_date"),
        "market_phase_label": (
            "盤中即時價位與距離已更新｜日線主判待收盤定格"
            if quote_mode == "intraday_live"
            else "盤後定格｜次日觀察回測支撐與續強"
        ),
    }
    open_tg = [r for r in (targets.get("rows") or []) if r.get("status") != "reached" and r.get("target_px") is not None]
    primary_tg = open_tg[0] if open_tg else None
    log_tg = primary_tg if primary_tg and primary_tg.get("dual_track") and primary_tg.get("log_px") is not None else None
    disp_meta = dict(meta.get("disposition_info") or {})
    if meta.get("is_disposition"):
        disp_meta["is_disposition"] = True
    try:
        from structure_readout import evaluate_disposition_control
        disp_ctrl = evaluate_disposition_control(
            payload.get("bars_daily"), disp_meta, _num((payload.get("levels") or {}).get("defense_px"))
        )
    except Exception:
        disp_ctrl = None
    return {
        "schema": "presentation.v1",
        "header": header,
        "market_phase_label": header["market_phase_label"],
        "primary_target_px": None if not primary_tg else primary_tg.get("target_px"),
        "primary_target_text": None if not primary_tg else f"{primary_tg.get('label')} {primary_tg.get('px_text')}",
        "log_reference_target_px": None if not log_tg else log_tg.get("log_px"),
        "log_reference_target_text": None if not log_tg else f"等比例參考目標 {log_tg.get('log_text')}",
        "disposition_control": disp_ctrl,
        "subwave_15m_trim_observation": bool((payload.get("structure_observations") or {}).get("subwave_15m_trim_hint")),
        "regime_banner": _regime_banner(payload, regime),
        "quick_read": _quick_read(payload),
        "why_chain": _why_chain(payload, targets, quote["price_adj"]),
        "discipline_1line": _discipline(payload, quote["price_adj"]),
        "verdict": {
            "primary_code": verdict.get("primary_code"),
            "primary_name_zh": verdict.get("primary_name_zh"),
            "direction": verdict.get("direction"),
            "match_status": verdict.get("match_status"),
            "launch_allowed": bool(verdict.get("launch_allowed")),
        },
        "three_lines": lines,
        "targets_view": targets,
        "conditional_scenarios": _scenarios(payload, lines, targets),
        "scenario_tones": ["down", "up"] if verdict.get("direction") == "bear" else ["up", "down"],
        # 先選最近三個不同價位，再保留各組由近到遠的順序。
        "ladder_preview": sorted(_ladder_preview(payload.get("support_ladder") or [], quote["price_adj"], index),
                                 key=lambda r: r["role"] != "壓力"),
        "support_ladder": [
            {
                "price": _num(r.get("price")),
                "px_text": fmt_px(r.get("price"), index=index),
                "label": _plain(r.get("label")),
                "role": r.get("role"),
                "date": r.get("date"),
                "basis": r.get("price_basis"),
                "dist_text": fmt_pct(_dist_pct(_num(r.get("price")), quote["price_adj"])),
            }
            for r in payload.get("support_ladder") or []
        ],
        "status_cells": _mtf_cells(payload, sector_rank),
        "alternatives": _alt_names(payload, limit=2),
        "elim_rows": _elim_rows_public(verdict),
        "health_warnings": _health_warnings(payload, intraday_status),
        "show_order_book": quote_mode == "intraday_live",
        "overlays": _overlays(payload),
    }


def _elim_rows_public(verdict: Dict[str, Any]) -> List[Dict[str, Any]]:
    """刪去表不得再列已入選主判或次候選的型態碼。"""
    claimed = {str(verdict.get("primary_code") or "")}
    claimed.update(str(alt.get("code") or "") for alt in (verdict.get("alternatives") or [])[:2])
    claimed.discard("")
    reason_zh = {
        "unconfirmed": "未確認", "volume": "量能不足", "not_primary": "非主判",
        "position": "位置不符", "direction": "方向不符",
        "shadow_only": "影子觀察型態（不作主判）",
    }
    out: List[Dict[str, Any]] = []
    for r in verdict.get("elim_rows") or []:
        code = str(r.get("code") or "")
        if code and code in claimed:
            continue
        zh = primary_name_zh(code) if code else ""
        name = zh if zh and zh != code else (r.get("name") or zh or code)
        is_primary = r.get("primary") if "primary" in r else (
            str(r.get("tier") or "") != "shadow_only" and str(r.get("role") or "") != "shadow_only"
        )
        out.append({
            "code": r.get("code"),
            "name": _plain(name),
            "direction": r.get("direction"),
            "primary": bool(is_primary),
            "reject_reasons": [
                _zh_gt(reason_zh.get(reason, reason if re.search("[一-鿿]", str(reason or "")) else "條件未符"))
                for reason in r.get("reject_reasons") or []
            ],
        })
    return out


def _ma(values: Sequence[Optional[float]], n: int) -> List[Optional[float]]:
    out: List[Optional[float]] = []
    window: List[float] = []
    total = 0.0
    for value in values:
        if value is None:
            window, total = [], 0.0
            out.append(None)
            continue
        window.append(value)
        total += value
        if len(window) > n:
            total -= window.pop(0)
        out.append(round(total / n, 4) if len(window) == n else None)
    return out


def _overlays(payload: Dict[str, Any]) -> Dict[str, Any]:
    closes = [_num((b.get("ohlc_adj") or {}).get("c")) for b in payload.get("bars_daily") or []]
    spikes = [
        {"price": _num(r.get("price")), "date": r.get("date"), "label": r.get("label")}
        for r in payload.get("support_ladder") or []
        if "gigavol" in str(r.get("source") or "")
    ]
    fib = [
        {"low": _num(z.get("zone_low")), "high": _num(z.get("zone_high")), "label": "／".join(z.get("sources") or [])}
        for z in (payload.get("levels") or {}).get("confluence_zones") or []
    ]
    return {"ma20": _ma(closes, 20), "ma60": _ma(closes, 60), "volume_spike_levels": spikes, "fib_zones": fib}


# ---------------------------------------------------------------------------
# 分 K 狀態、冷門股有界補抓
# ---------------------------------------------------------------------------
def intraday_status_of(
    payload: Dict[str, Any],
    tf: str,
    *,
    tw_market_phase: Optional[str] = None,
) -> Tuple[str, Optional[str]]:
    meta = payload.get("meta") or {}
    intra = meta.get("intraday_availability") or {}
    bars = payload.get(f"bars_{tf}") or []
    last = bars[-1] if bars else {}
    last_day = _ymd(last.get("trade_date") or last.get("timestamp")) if last else None
    if meta.get("is_liquidity_frozen") or str(intra.get("missing_reason") or "") == "emerging_no_minute_source":
        return "unavailable_frozen", last_day
    if not bars:
        return "missing", None
    as_of = _ymd(meta.get("latest_daily_date") or meta.get("as_of_date"))
    settled = str(tw_market_phase or "") in {"after", "closed"}
    if last_day and as_of and last_day >= as_of:
        if settled:
            return "ok", last_day
        if str(intra.get(tf) or "") == "partial":
            return "partial_today", last_day
        return "ok", last_day
    if last_day and as_of and last_day < as_of:
        return "stale_prev_day", last_day
    if str(intra.get(tf) or "") == "partial":
        if settled and last_day and as_of and last_day == as_of:
            return "ok", last_day
        return "partial_today", last_day
    return "ok", last_day


def _prefetched(db_path: str, as_of: str) -> set:
    def _load() -> set:
        from intraday_coverage import CORE_SIDS, KEEP_SIDS, scanner_top10_from_snapshots

        names = set(CORE_SIDS) | set(KEEP_SIDS)
        try:
            names |= set(scanner_top10_from_snapshots(db_path, as_of))
        except Exception:
            logger.warning("terminal-v2 讀選股快照失敗，只用核心名單")
        return names

    return _MISC_CACHE.get(("prefetched", db_path, as_of), 300.0, _load)


def _tf_interval(tf: str) -> str:
    raw = str(tf or "60").strip().lower().replace("m", "")
    return raw if raw in {"1", "15", "30", "60"} else "60"


def _cold_fetch_minutes(
    symbol: str,
    db_path: str,
    as_of: str,
    timeout_s: float = COLD_FETCH_TIMEOUT_S,
    interval: str = "60",
) -> bool:
    """冷門股只檢查排程是否已補齊該 interval 歷史，禁止由 HTTP 觸發寫庫。"""
    iv = _tf_interval(interval)
    cache_key = f"{symbol}:{iv}"
    now = time.monotonic()
    with _COLD_LOCK:
        until = _COLD_NEG.get(cache_key)
        if until and until > now:
            return False
        if len(_COLD_NEG) >= 256:
            _COLD_NEG.pop(next(iter(_COLD_NEG)))
        _COLD_NEG[cache_key] = now + COLD_NEG_TTL_S
    try:
        with _read(db_path, timeout=min(0.25, timeout_s)) as con:
            return bool(_row(
                con,
                "SELECT 1 FROM minute_bars WHERE stock_id=? AND CAST(interval AS TEXT)=? "
                "AND ts BETWEEN ? AND ? LIMIT 1",
                symbol, iv, as_of + "0900", as_of + "1500",
            ))
    except sqlite3.Error:
        return False


def _fetch_yahoo_minutes_bounded(sid: str, interval: str, market: str = "") -> List[Dict[str, Any]]:
    """Yahoo HTTP 硬逾時 ≤ COLD_FETCH_TIMEOUT_S，失敗回空；不寫庫。

    1 分 K 另並行抓富果今日分 K，有就替換今日段，前幾日仍是 Yahoo。指數不打富果 candles。
    """
    import fugle_client

    def load() -> List[Dict[str, Any]]:
        from kline_hop import _download_yahoo_minutes

        return list(_download_yahoo_minutes(sid, interval) or [])

    clock = fugle_client.market_clock()
    today = clock["taipei_ts"][:10].replace("-", "")
    index = str(sid).upper() in INDEX_NAMES or str(market or "").upper() == "INDEX"
    is15 = str(interval) in {"15", "15m"}
    tf = str(interval or "").lower().replace("m", "")
    native_tf: List[Dict[str, Any]] = []
    if not index and tf in {"15", "30", "60"}:
        try:
            native_tf = list(fugle_client.fetch_candles(sid, tf, clock, market) or [])
        except Exception:
            native_tf = []
    fugle = (None if index else fugle_client.fetch_minutes(sid, today, clock, market)
             if str(interval) in {"1", "1m"} or is15 else None)
    deadline = time.monotonic() + COLD_FETCH_TIMEOUT_S
    try:
        bars = list(_YAHOO_EXEC.submit(load).result(timeout=COLD_FETCH_TIMEOUT_S) or [])
    except Exception:
        logger.warning("terminal-v2 記憶體分K逾時或失敗 sid=%s iv=%s", sid, interval)
        bars = []
    today_native = [b for b in native_tf if str(b.get("t") or "")[:8] == today]
    if today_native:
        return [b for b in bars if str(b.get("t") or "")[:8] != today] + today_native
    if fugle is None:
        return bars
    try:
        fresh = list(fugle.result(timeout=max(0.0, deadline - time.monotonic())) or [])
    except Exception:
        fresh = []
    fresh = [b for b in fresh if b["t"][:8] == today]
    if is15 and fresh:
        fresh = _bucket_1m(fresh, _session_clocks(market, "15"), today)
    if not fresh:
        return bars
    return [b for b in bars if str(b.get("t") or "")[:8] != today] + fresh


def _yahoo_bars_mem(symbol: str, interval: str, market: str = "") -> List[Dict[str, Any]]:
    """Yahoo 分 K 只進 TTL 記憶體，不寫 minute_bars、不碰 daily_quotes。"""
    sid = str(symbol or "").strip().upper()
    key = (sid, str(interval))
    hit, cached = MINUTE_MEM.peek(key, MINUTE_MEM_TTL_S)
    if hit and cached:
        return list(cached)
    if hit and not cached:
        neg, _ = MINUTE_MEM.peek(key, MINUTE_MEM_NEG_TTL_S)
        if neg:
            return []
        ttl = 0.0
    else:
        ttl = MINUTE_MEM_TTL_S
    return list(MINUTE_MEM.get(key, ttl, lambda: _fetch_yahoo_minutes_bounded(sid, interval, market)))


def _mem_bars(sid: str, interval: str, market: str = "") -> List[Dict[str, Any]]:
    """傳 market 給真實實作；兩參數 mock 仍可用。"""
    try:
        return _yahoo_bars_mem(sid, interval, market)
    except TypeError:
        return _yahoo_bars_mem(sid, interval)


def _bucket_1m(bars: Sequence[Dict[str, Any]], clocks: Sequence[str], day: str) -> List[Dict[str, Any]]:
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    lo, hi = (clocks[0] if clocks else "0900"), "1500"
    for raw in bars or []:
        ts = "".join(ch for ch in str(raw.get("t") or "") if ch.isdigit())
        if len(ts) < 12 or ts[:8] != day:
            continue
        hm = ts[8:12]
        if hm < lo or hm > hi:
            continue
        idx = bisect_right(list(clocks), hm) - 1
        if idx < 0:
            continue
        stamp = day + clocks[idx]
        grouped.setdefault(stamp, []).append(raw)
    out: List[Dict[str, Any]] = []
    for stamp in sorted(grouped):
        chunk = grouped[stamp]
        try:
            out.append({
                "t": stamp,
                "o": float(chunk[0]["o"]),
                "h": max(float(x["h"]) for x in chunk),
                "l": min(float(x["l"]) for x in chunk),
                "c": float(chunk[-1]["c"]),
                "v": float(sum(float(x.get("v") or 0) for x in chunk)),
            })
        except (TypeError, ValueError, KeyError):
            continue
    return out


def _session_clocks(market: str, interval: str) -> Sequence[str]:
    from intraday_coverage import EMERGING_15, EMERGING_30, EMERGING_60, LISTED_15, LISTED_30, LISTED_60

    emerging = str(market or "") in {"emerging", "EM", "EMG"}
    if str(interval) in {"15", "15m"}:
        return EMERGING_15 if emerging else LISTED_15
    if str(interval) in {"30", "30m"}:
        return EMERGING_30 if emerging else LISTED_30
    return EMERGING_60 if emerging else LISTED_60


def _payload_minutes(bars: Sequence[Dict[str, Any]], payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for bar in bars or []:
        digits = "".join(ch for ch in str(bar.get("t") or "") if ch.isdigit())
        if len(digits) < 8:
            continue
        day, hm = digits[:8], (digits[8:12] if len(digits) >= 12 else "0900")
        try:
            raw = {"o": float(bar["o"]), "h": float(bar["h"]), "l": float(bar["l"]), "c": float(bar["c"])}
            vol = float(bar.get("v") or 0)
        except (TypeError, ValueError, KeyError):
            continue
        out.append({
            "trade_date": day,
            "timestamp": f"{day[:4]}-{day[4:6]}-{day[6:8]} {hm[:2]}:{hm[2:]}",
            "ohlc_raw": raw,
            "ohlc_adj": dict(raw),
            "volume": vol,
            "est_volume": vol,
            "event_flags": [],
        })
    pairs = {
        _ymd(b.get("trade_date")): (_num((b.get("ohlc_raw") or {}).get("c")) or 0.0, _num((b.get("ohlc_adj") or {}).get("c")) or 0.0)
        for b in (payload or {}).get("bars_daily") or []
    }
    if not any(r and a and abs(a / r - 1.0) >= 1e-6 for r, a in pairs.values()):
        return out
    from chart_payload_v2 import foreign_minute_factors, minute_adj_factors

    factors = minute_adj_factors([{"t": b["trade_date"], "c": b["ohlc_raw"]["c"]} for b in out], pairs)
    foreign = foreign_minute_factors(factors, pairs)
    for b in out:
        fac = factors.get(b["trade_date"])
        if fac is None:
            continue
        if b["trade_date"] in foreign:
            b["ohlc_raw"] = {k: round(v * foreign[b["trade_date"]], 4) for k, v in b["ohlc_raw"].items()}
            raw_c, adj_c = pairs[b["trade_date"]]
            fac = adj_c / raw_c
        b["ohlc_adj"] = {k: round(v * fac, 4) for k, v in b["ohlc_raw"].items()}
    return out


def _bars_for_subwave(bars: Sequence[Dict[str, Any]], basis: str = "ohlc_adj") -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for bar in bars or []:
        if bar.get("h") is not None and bar.get("l") is not None and bar.get("c") is not None:
            out.append(bar)
            continue
        raw = bar.get(basis) or bar.get("ohlc_raw") or bar.get("ohlc_adj") or {}
        digits = "".join(ch for ch in str(bar.get("t") or bar.get("timestamp") or bar.get("trade_date") or "") if ch.isdigit())
        if not raw or len(digits) < 8:
            continue
        try:
            out.append({
                "t": digits if len(digits) >= 12 else digits[:8] + "0900",
                "o": float(raw["o"]), "h": float(raw["h"]), "l": float(raw["l"]), "c": float(raw["c"]),
                "v": float(bar.get("volume") or bar.get("v") or 0),
            })
        except (TypeError, ValueError, KeyError):
            continue
    return out


def _bar_volume(bar: Dict[str, Any]) -> float:
    try:
        return float(bar.get("volume") or 0)
    except (TypeError, ValueError):
        return 0.0


def _refresh_vol_coverage(
    payload: Dict[str, Any],
    meta: Dict[str, Any],
    honesty: Dict[str, Any],
    bars60: Sequence[Dict[str, Any]],
    bars30: Sequence[Dict[str, Any]],
    bars15: Sequence[Dict[str, Any]],
) -> None:
    """補柱後若已有足夠有量分 K，重算覆蓋比並清掉過期「分 K 量缺」警語。"""
    if bars15 and meta.get("market") not in {"index", "emerging"}:
        from chart_payload_v2 import vol_gap_15m

        last_day = _ymd(meta.get("latest_daily_date") or meta.get("as_of_date"))
        tail = list(payload.get("bars_daily") or [])[-1:]
        official = _num(honesty.get("daily_vol_raw")) or (_num(tail[0].get("volume")) if tail else None)
        honesty.update(vol_gap_15m(
            [_bar_volume(b) for b in bars15 if _ymd(b.get("trade_date") or b.get("timestamp")) == last_day],
            official, auction_missing=bool(honesty.get("closing_auction_missing")),
        ))
    pooled = list(bars60 or []) + list(bars30 or []) + list(bars15 or [])
    with_vol = [b for b in pooled if _bar_volume(b) > 0]
    if len(with_vol) < 5:
        return
    as_of = _ymd(meta.get("latest_daily_date") or meta.get("as_of_date"))
    day_src = list(bars30 or []) or list(bars60 or []) or list(bars15 or [])
    day_bars = [b for b in day_src if _ymd(b.get("trade_date") or b.get("timestamp")) == as_of]
    intra = sum(_bar_volume(b) for b in (day_bars or with_vol))
    daily = _num(honesty.get("daily_vol_raw"))
    if daily is None:
        last = list(payload.get("bars_daily") or [])[-1:]
        if last:
            daily = _num(last[0].get("volume"))
    honesty["intraday_vol_sum"] = intra
    note = str(honesty.get("vol_coverage_note") or "")
    if daily and daily > 0 and intra > 0:
        ratio = round(intra / float(daily), 4)
        honesty["vol_ratio_vs_daily"] = ratio
        honesty["daily_vol_raw"] = daily
        if ratio >= 0.85:
            honesty["intraday_vol_reliable"] = True
            honesty["vol_coverage_note"] = "分 K 量覆蓋足夠，仍以官方日量為準"
        else:
            honesty["intraday_vol_reliable"] = False
            honesty["vol_coverage_note"] = (
                f"分 K 量僅佔官方日量 {ratio * 100:.1f}%，尾盤撮合未計入，慎用分 K 五／二十日量比"
            )
    elif intra > 0 and ("量缺" in note or not note or honesty.get("intraday_vol_reliable") is False):
        honesty["intraday_vol_reliable"] = True
        honesty["vol_coverage_note"] = "分 K 量覆蓋足夠，仍以官方日量為準"


def _minute_status(count: int) -> str:
    if count <= 0:
        return "unavailable"
    return "partial" if count < 5 else "ok"


def _mtf_dir_from_minutes(bars60: Sequence[Dict[str, Any]]) -> str:
    rows = _bars_for_subwave(bars60)
    if not rows:
        return ""
    try:
        from wave_confirm_60m import recent_structure
        from wave_pipeline import fmt_px

        kind, _line, _used = recent_structure(rows, fmt_px)
        return {"上升": "up", "下降": "down"}.get(str(kind), "flat" if kind else "")
    except Exception:
        return ""


def _sync_filled_60m_status(meta: Dict[str, Any], honesty: Dict[str, Any], bars60: Sequence[Dict[str, Any]]) -> None:
    """60 分 K 補齊當日後，把只因缺 60 分 K 而標的不完整改回完整；日 K 過期不動。"""
    day = _ymd(meta.get("latest_daily_date") or meta.get("as_of_date"))
    today = sum(1 for b in bars60 if day and _ymd(b.get("trade_date") or b.get("timestamp")) == day)
    gap = honesty.get("minute_completeness")
    if isinstance(gap, dict) and today > int(gap.get("count_60m") or 0):
        honesty["minute_completeness"] = {**gap, "count_60m": today}
    if meta.get("data_status") != "partial" or honesty.get("60m") != "ok":
        return
    if _minute_status(today) != "ok":
        return
    meta["data_status"] = "complete"
    if honesty.get("30m") == "ok":
        meta["freshness_alerts"] = [
            a for a in meta.get("freshness_alerts") or []
            if not (isinstance(a, dict) and a.get("code") == "intraday_missing")
        ]


def _refresh_after_minute_hydrate(payload: Dict[str, Any]) -> Dict[str, Any]:
    """記憶體補入 60m／30m／15m 後：誠實同步筆數、重算細微波與 MTF；不重跑日線主判、不改三線價位。"""
    out = dict(payload)
    meta = dict(out.get("meta") or {})
    frozen = bool(meta.get("is_liquidity_frozen"))
    disp = bool(meta.get("is_disposition"))
    bars60 = list(out.get("bars_60m") or [])
    bars30 = list(out.get("bars_30m") or [])
    bars15 = list(out.get("bars_15m") or [])
    honesty = dict(meta.get("intraday_availability") or {})
    honesty["count_60m"] = len(bars60)
    honesty["count_30m"] = len(bars30)
    honesty["count_15m"] = len(bars15)
    if bars60:
        honesty["60m"] = honesty.get("60m") if honesty.get("60m") in {"ok", "partial"} else _minute_status(len(bars60))
        honesty["missing_reason"] = None
    else:
        honesty["60m"] = honesty.get("60m") or "unavailable"
    if bars30:
        honesty["30m"] = honesty.get("30m") if honesty.get("30m") in {"ok", "partial"} else _minute_status(len(bars30))
    if bars15:
        honesty["15m"] = honesty.get("15m") if honesty.get("15m") in {"ok", "partial"} else _minute_status(len(bars15))
    _refresh_vol_coverage(out, meta, honesty, bars60, bars30, bars15)
    if bars60:
        _sync_filled_60m_status(meta, honesty, bars60)
    meta["intraday_availability"] = honesty
    note = str(honesty.get("vol_coverage_note") or "")
    coverage_ok = "量缺" not in note and honesty.get("intraday_vol_reliable") is not False
    if coverage_ok:
        kept_alerts = []
        for alert in list(meta.get("freshness_alerts") or []):
            if not isinstance(alert, dict):
                kept_alerts.append(alert)
                continue
            code = str(alert.get("code") or "")
            reason = str(alert.get("reason") or alert.get("text") or "")
            if code == "intraday_vol_low_coverage" or "分 K 量缺" in reason:
                continue
            kept_alerts.append(alert)
        meta["freshness_alerts"] = kept_alerts
    if frozen:
        out["meta"] = meta
        return out
    from chart_payload_v2 import resolve_subwave_tf, subwave_15m_trim_observation
    from single_verdict import _mtf_core, subwave_state

    sub = resolve_subwave_tf(
        _bars_for_subwave(bars60),
        _bars_for_subwave(bars30),
        [] if disp else _bars_for_subwave(bars15),
        disposition=disp,
        frozen=False,
    )
    meta["subwave_tf"] = sub.get("subwave_tf")
    meta["subwave_downgrade_reason"] = sub.get("subwave_downgrade_reason")
    meta["subwave_segments_count"] = sub.get("subwave_segments_count")
    meta["subwave_segments"] = sub.get("subwave_segments")
    verdict = dict(out.get("verdict") or {})
    direction = verdict.get("direction")
    primary = str(verdict.get("primary_code") or "")
    hint = subwave_15m_trim_observation(
        sub, direction=direction, disposition=disp, frozen=False, primary_code=primary,
    )
    obs = dict(out.get("structure_observations") or {})
    obs["subwave_15m_trim_hint"] = hint
    out["structure_observations"] = obs
    holding = dict(out.get("holding_view") or {})
    holding["subwave_trim_hint"] = hint
    out["holding_view"] = holding
    overlays = list(out.get("overlay_segments") or [])
    try:
        from chart_payload_v2 import SUBWAVE_WINDOW, _subwave_segments

        keep = [s for s in overlays if s.get("layer") != "subwave_60m_30m"]
        tf = str(sub.get("subwave_tf") or "")
        added: List[Dict[str, Any]] = []
        if tf == "60m":
            added = _subwave_segments(_bars_for_subwave(bars60), source_tf="60m", drawn=_bars_for_subwave(bars60, "ohlc_raw"))
        elif tf == "30m":
            added = _subwave_segments(_bars_for_subwave(bars30), source_tf="30m", drawn=_bars_for_subwave(bars30, "ohlc_raw"))
        elif tf == "15m" and not disp:
            rows15 = _bars_for_subwave(bars15)[-SUBWAVE_WINDOW["15m"]:]
            drawn15 = _bars_for_subwave(bars15, "ohlc_raw")[-SUBWAVE_WINDOW["15m"]:]
            pct = sub.get("zigzag_pct_15m")
            if pct is not None:
                added = _subwave_segments(rows15, source_tf="15m", pct=pct, drawn=drawn15)
        out["overlay_segments"] = keep + added
        meta["subwave_segments"] = added
    except Exception:
        out["overlay_segments"] = overlays
    bars_present = bool(bars60)
    if bars_present:
        if primary == "INSUFFICIENT_DATA":
            nonwave = "INSUFFICIENT_DATA"
        elif disp or primary == "DISPOSITION_RANGE":
            nonwave = "DISPOSITION_RANGE"
        else:
            nonwave = ""
        core = _mtf_core(
            direction,
            _mtf_dir_from_minutes(bars60),
            bars_present=True,
            nonwave=nonwave,
            match_status=str(verdict.get("match_status") or ""),
            launch_allowed=bool(verdict.get("launch_allowed")),
            primary=primary,
        )
        fine_segs = sub.get("subwave_segments_count")
        if fine_segs is None and sub.get("subwave_tf"):
            fine_segs = sum(
                1 for s in (out.get("overlay_segments") or [])
                if s.get("layer") == "subwave_60m_30m" and s.get("source_tf") == sub.get("subwave_tf")
            )
        filled = subwave_state(core, subwave_segs=fine_segs, disposition=disp, primary=primary)
        verdict["mtf_resonance"] = filled.get("mtf_resonance")
        verdict["mtf_reason"] = filled.get("mtf_reason")
        if "mtf_label_zh" in filled:
            verdict["mtf_label_zh"] = filled.get("mtf_label_zh")
        elif filled.get("mtf_resonance"):
            verdict.pop("mtf_label_zh", None)
        out["verdict"] = verdict
    out["meta"] = meta
    return out


def _official_chart_day(payload: Dict[str, Any], day: str) -> str:
    meta = payload.get("meta") or {}
    for key in ("latest_daily_date", "as_of_date"):
        got = _ymd(meta.get(key))
        if got:
            return got
    daily = payload.get("bars_daily") or []
    if daily:
        got = _ymd(daily[-1].get("trade_date") or daily[-1].get("timestamp"))
        if got:
            return got
    return _ymd(day)


def _15m_last_day(payload: Dict[str, Any]) -> str:
    last = ""
    for bar in payload.get("bars_15m") or []:
        got = _ymd(bar.get("trade_date") or bar.get("timestamp") or bar.get("t"))
        if got > last:
            last = got
    return last


def _minute_bar_day(bar: Dict[str, Any]) -> str:
    return _ymd(bar.get("trade_date") or bar.get("timestamp") or bar.get("t"))


def _tf_has_day(payload: Dict[str, Any], tf: str, day: str) -> bool:
    if not day:
        return False
    return any(_minute_bar_day(b) == day for b in payload.get(f"bars_{tf}") or [])


def _15m_needs_memory_fill(payload: Dict[str, Any], day: str) -> bool:
    meta = payload.get("meta") or {}
    if meta.get("is_liquidity_frozen") or meta.get("is_disposition"):
        return False
    official = _official_chart_day(payload, day)
    bars15 = payload.get("bars_15m") or []
    if not bars15:
        return True
    if day and not _tf_has_day(payload, "15m", day):
        return True
    last15 = _15m_last_day(payload)
    if official and last15 < official:
        return True
    check_day = official or day
    today_n = sum(1 for b in bars15 if _minute_bar_day(b) == check_day)
    if official and today_n == 0:
        return True
    return bool(check_day and 0 < today_n < _MIN_15M_DAY_BARS)


def _hydrate_15m_from_memory(payload: Dict[str, Any], sid: str, day: str) -> Dict[str, Any]:
    """缺庫或過期 15 分只進有界 TTL 記憶體；處置分盤與流動性凍結不打遠端。"""
    meta = payload.get("meta") or {}
    if meta.get("is_liquidity_frozen") or meta.get("is_disposition"):
        return payload
    if not _15m_needs_memory_fill(payload, day):
        return payload
    market = str(meta.get("market") or "")
    bars15 = [b for b in _mem_bars(sid, "15", market) if str(b.get("t") or "")[:8] <= day]
    if not bars15:
        return payload
    out = dict(payload)
    filled = _payload_minutes(bars15, payload)
    out["bars_15m"] = _merge_minute_bars(payload.get("bars_15m") or [], filled)
    honesty = dict(meta.get("intraday_availability") or {})
    honesty["15m"] = "partial" if len([b for b in bars15 if str(b.get("t") or "")[:8] == day]) < len(_session_clocks(market, "15")) else "ok"
    honesty["count_15m"] = len(out["bars_15m"])
    honesty["source_15m"] = "memory_yahoo"
    new_meta = dict(meta)
    new_meta["intraday_availability"] = honesty
    out["meta"] = new_meta
    return _refresh_after_minute_hydrate(out)


def _60m_covers_recent_days(payload: Dict[str, Any], day: str) -> bool:
    bars = payload.get("bars_60m") or []
    if not bars:
        return False
    bar_days = {
        _ymd(b.get("trade_date") or b.get("timestamp") or b.get("t"))
        for b in bars
        if _ymd(b.get("trade_date") or b.get("timestamp") or b.get("t"))
    }
    daily_days = sorted(
        {
            _ymd(b.get("trade_date") or b.get("timestamp"))
            for b in payload.get("bars_daily") or []
            if _ymd(b.get("trade_date") or b.get("timestamp")) and _ymd(b.get("trade_date") or b.get("timestamp")) <= day
        }
    )
    recent = [d for d in daily_days if d <= day][-5:]
    if not recent:
        return True
    return all(d in bar_days for d in recent)


def _merge_minute_bars(*groups: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_ts: Dict[str, Dict[str, Any]] = {}
    for group in groups:
        for bar in group or []:
            stamp = str(bar.get("timestamp") or bar.get("t") or "")
            if not stamp:
                continue
            by_ts[stamp] = bar
    return [by_ts[k] for k in sorted(by_ts)]


def _hydrate_minutes_from_memory(payload: Dict[str, Any], sid: str, day: str, tf: str = "60m") -> Dict[str, Any]:
    if tf == "15m":
        return _hydrate_15m_from_memory(payload, sid, day)
    meta = payload.get("meta") or {}
    if meta.get("is_liquidity_frozen"):
        return payload
    if payload.get("bars_60m") and _60m_covers_recent_days(payload, day) and (
        not day or _tf_has_day(payload, "60m", day)
    ):
        return payload
    market = str((payload.get("meta") or {}).get("market") or "")
    native60 = [b for b in _mem_bars(sid, "60", market) if str(b.get("t") or "")[:8] <= day]
    native30 = [b for b in _mem_bars(sid, "30", market) if str(b.get("t") or "")[:8] <= day]
    ones: List[Dict[str, Any]] = []
    if not native60 and not native30:
        ones = [b for b in _mem_bars(sid, "1", market) if str(b.get("t") or "")[:8] <= day]
        native60 = _bucket_1m(ones, _session_clocks(market, "60"), day)
        native30 = _bucket_1m(ones, _session_clocks(market, "30"), day)
    try:
        from intraday_coverage import resolve_60m_bars, session_kind

        session = "us" if sid.upper() in {"SOX"} else session_kind(market)
        resolved = resolve_60m_bars(native60, native30, market=session)
        bars60 = resolved.get("bars") or native60
    except Exception:
        bars60 = native60
    if not bars60:
        return payload
    out = dict(payload)
    filled60 = _payload_minutes(bars60, payload)
    out["bars_60m"] = _merge_minute_bars(payload.get("bars_60m") or [], filled60)
    if native30:
        filled30 = _payload_minutes(native30, payload)
        out["bars_30m"] = _merge_minute_bars(out.get("bars_30m") or [], filled30)
    honesty = dict((out.get("meta") or {}).get("intraday_availability") or {})
    honesty["60m"] = "partial" if len(out["bars_60m"]) < 5 else "ok"
    honesty["missing_reason"] = None
    honesty["source_60m"] = "memory_fugle" if any(b.get("src") == "fugle" for b in ones) else "memory_yahoo"
    meta = dict(out.get("meta") or {})
    meta["intraday_availability"] = honesty
    out["meta"] = meta
    return _refresh_after_minute_hydrate(out)


def _repair_open_hour_volume(payload: Dict[str, Any], sid: str, day: str) -> Dict[str, Any]:
    if _is_index(payload) or str(sid or "").strip().upper() in INDEX_NAMES:
        return payload
    daily = (payload.get("bars_daily") or [None])[-1]
    if not daily:
        return payload
    d_vol = _num(daily.get("volume"))
    d_day = _ymd(daily.get("trade_date")) or day
    if d_vol is None or d_vol <= 0:
        return payload
    bars = list(payload.get("bars_60m") or [])
    same = [b for b in bars if _ymd(b.get("trade_date")) == d_day]
    market = str((payload.get("meta") or {}).get("market") or "")
    clocks = _session_clocks(market, "60")
    if not same:
        ones = _mem_bars(sid, "1", market)
        filled = _bucket_1m(ones, clocks, d_day)
        if not filled:
            return payload
        out = dict(payload)
        out["bars_60m"] = bars + _payload_minutes(filled, payload)
        meta = dict(out.get("meta") or {})
        honesty = dict(meta.get("intraday_availability") or {})
        honesty["60m"] = _minute_status(len(filled))
        honesty["source_60m"] = "memory_fugle" if any(b.get("src") == "fugle" for b in ones) else "memory_yahoo"
        meta["intraday_availability"] = honesty
        out["meta"] = meta
        return _refresh_after_minute_hydrate(out)
    first = next((b for b in same if str(b.get("timestamp") or "").endswith("09:00")), same[0])
    last = same[-1]
    if _num(first.get("volume")) not in (None, 0) and _num(last.get("volume")) not in (None, 0):
        return payload
    filled = _bucket_1m(_mem_bars(sid, "1", market), clocks, d_day)
    if not filled:
        return payload
    filled_bars = _payload_minutes(filled, payload)
    by_stamp = {str(b.get("timestamp") or ""): b for b in filled_bars}

    def _stamp_end(bar: Dict[str, Any]) -> str:
        ts = str(bar.get("timestamp") or "")
        return ts[-5:] if len(ts) >= 5 else ts

    repaired: List[Dict[str, Any]] = []
    for bar in same:
        if _num(bar.get("volume")) not in (None, 0):
            repaired.append(bar)
            continue
        alt = by_stamp.get(str(bar.get("timestamp") or ""))
        if alt is None:
            end = _stamp_end(bar)
            alt = next((row for row in filled_bars if _stamp_end(row) == end), None)
        if alt is not None and _num(alt.get("volume")) not in (None, 0):
            repaired.append(alt)
        else:
            repaired.append(bar)
    keep = [b for b in bars if _ymd(b.get("trade_date")) != d_day]
    out = dict(payload)
    out["bars_60m"] = keep + repaired
    return out


def clear_latest_complete_date_cache() -> None:
    """測試用：清掉 process 內 latest_complete_date 短 TTL，避免跨庫污染。"""
    with _LCD_LOCK:
        _LCD_CACHE.clear()


def cached_latest_complete_date(db_path: str) -> str:
    """latest_complete_date 的 process 內 60 秒快取；鍵綁定真實路徑。"""
    key = os.path.realpath(str(db_path or ""))
    now = time.monotonic()
    with _LCD_LOCK:
        hit = _LCD_CACHE.get(key)
        if hit and now - hit[0] < LATEST_COMPLETE_TTL_S:
            return hit[1]
    from setup_scanner import latest_complete_date

    day = _ymd(latest_complete_date(_ReadOnlyDB(db_path)) or "")
    with _LCD_LOCK:
        _LCD_CACHE[key] = (now, day)
    return day


def _latest_date(db_path: str) -> str:
    if not db_path or not Path(db_path).is_file():
        raise sqlite3.OperationalError("行情庫尚未就緒")
    return cached_latest_complete_date(db_path)


def _session_open(now: datetime) -> bool:
    local = now.astimezone(TAIPEI)
    if local.weekday() >= 5:
        return False
    minutes = local.hour * 60 + local.minute
    return 9 * 60 <= minutes <= 13 * 60 + 30


def _bar_clock_hm(bar: Dict[str, Any]) -> str:
    digits = "".join(ch for ch in str(bar.get("timestamp") or bar.get("t") or "") if ch.isdigit())
    if len(digits) >= 12:
        return digits[8:12]
    hm = str(bar.get("time") or "").replace(":", "")
    return hm if len(hm) == 4 and hm.isdigit() else ""


def _rewrite_bar_clock(bar: Dict[str, Any], hm: str) -> Dict[str, Any]:
    out = dict(bar)
    day = _ymd(out.get("trade_date")) or "".join(ch for ch in str(out.get("timestamp") or "") if ch.isdigit())[:8]
    if len(day) == 8 and len(hm) == 4:
        out["trade_date"] = day
        out["timestamp"] = f"{day[:4]}-{day[4:6]}-{day[6:8]} {hm[:2]}:{hm[2:]}"
    if out.get("time"):
        out["time"] = f"{hm[:2]}:{hm[2:]}"
    if out.get("t") and len("".join(ch for ch in str(out.get("t")) if ch.isdigit())) >= 12:
        digits = "".join(ch for ch in str(out.get("t")) if ch.isdigit())
        out["t"] = digits[:8] + hm + digits[12:]
    return out


def _merge_ohlc_bars(left: Dict[str, Any], right: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(left)
    for basis in ("ohlc_raw", "ohlc_adj"):
        a, b = dict(left.get(basis) or {}), dict(right.get(basis) or {})
        if not a and not b:
            continue
        if not a:
            out[basis] = b
            continue
        if b:
            a["h"] = max(a.get("h") or b.get("h"), b.get("h") or a.get("h"))
            a["l"] = min(a.get("l") or b.get("l"), b.get("l") or a.get("l"))
            a["c"] = b.get("c", a.get("c"))
            out[basis] = a
    out["volume"] = (left.get("volume") or 0) + (right.get("volume") or 0)
    return out


def _clamp_listed_60m_1400(bars: Sequence[Dict[str, Any]], market: str = "") -> List[Dict[str, Any]]:
    """上市櫃／指數 60 分尾棒不得標 14:00；13:00–13:30 收成 13:00。"""
    kind = str(market or "").strip().upper()
    if kind in {"EM", "EMG", "EMERGING"}:
        return list(bars or [])
    merged: Dict[Tuple[str, str], Dict[str, Any]] = {}
    order: List[Tuple[str, str]] = []
    for raw in bars or []:
        bar = dict(raw)
        hm = _bar_clock_hm(bar)
        if hm in {"1400", "1330"}:
            bar = _rewrite_bar_clock(bar, "1300")
            hm = "1300"
        day = _ymd(bar.get("trade_date")) or "".join(ch for ch in str(bar.get("timestamp") or "") if ch.isdigit())[:8]
        key = (day, hm)
        if key in merged:
            merged[key] = _merge_ohlc_bars(merged[key], bar)
        else:
            merged[key] = bar
            order.append(key)
    return [merged[k] for k in order]


def _sanitize(payload: Dict[str, Any], tf: str, as_of: str) -> Dict[str, Any]:
    out = dict(payload)
    others = [t for t in TF_ALLOWED if t != tf]
    for other in others:
        out[f"bars_{other}"] = []
    out["omitted_minute_tf"] = others[0]
    out["omitted_minute_tfs"] = others
    # 收盤定格只看 as_of 當日以前的分 K，隔日盤前或盤中資料一律切掉。
    bars = [b for b in payload.get(f"bars_{tf}") or [] if _ymd(b.get("trade_date")) <= as_of]
    if tf == "60m":
        bars = _clamp_listed_60m_1400(bars, (payload.get("meta") or {}).get("market"))
    out[f"bars_{tf}"] = bars
    return out


class _ReadOnlyDB(os.PathLike):
    """connect(path) 和 connect(str(path)) 用完整 URI；自行包 file:{path}?mode=ro 時只插路徑。"""
    def __init__(self, path):
        self.path = Path(path).resolve()

    def __str__(self):
        return self.__fspath__()

    def __format__(self, spec):
        return format(self.path.as_uri().removeprefix("file://"), spec)

    def __fspath__(self):
        return self.path.as_uri() + "?mode=ro"


def _build_payload(symbol: str, as_of: str, db_path: str) -> Dict[str, Any]:
    from chart_payload_v2 import build_chart_payload_v2

    return build_chart_payload_v2(symbol, as_of, db_path=_ReadOnlyDB(db_path))


def _daily_history(payload, path, sid, day):
    """只補顯示窗；既有引擎棒原樣保留，永不把長窗餵回判斷。"""
    from chart_payload_v2 import _daily_bars, _events, _load_full_daily
    from wave_price_basis import build_pit_adjusted_ohlc

    market = payload["meta"]["market"]
    recent = payload["bars_daily"]
    cutoff = datetime.strptime(day, "%Y%m%d")
    try:
        start = cutoff.replace(year=cutoff.year - 3)
    except ValueError:  # 2/29
        start = cutoff.replace(year=cutoff.year - 3, day=28)
    db = _ReadOnlyDB(path)
    frame = _load_full_daily(sid, db, day)
    first = start.strftime("%Y%m%d")
    frame = frame[(frame.date >= first) & (frame.date <= day) & (frame.close > 0)].reset_index(drop=True)
    frame = frame.drop_duplicates("date", keep="last").reset_index(drop=True)
    recent = [b for b in recent if first <= b["trade_date"] <= day]
    if _is_index(payload):
        # 部分歷史指數在休市日重複下一個交易日行情。只過濾顯示窗，不回寫或重算主判。
        with _read(path) as con:
            if _row(con, "SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_quotes'"):
                sessions = {r[0] for r in con.execute(
                    "SELECT DISTINCT date FROM daily_quotes WHERE date BETWEEN ? AND ?", (first, day))}
                if sessions:
                    lower, upper = min(sessions), max(sessions)
                    closed = {d for d in frame.date if lower <= d <= upper and d not in sessions}
                    frame = frame[~frame.date.isin(closed)].reset_index(drop=True)
                    recent = [b for b in recent if b["trade_date"] not in closed]
    if not recent:
        return []
    n = int((frame.date < recent[0]["trade_date"]).sum())
    if not n:
        return recent
    pit = build_pit_adjusted_ohlc(frame, _events(sid, db, day), as_of_date=day)
    adj = frame.copy()
    for col in ("open", "high", "low", "close"):
        adj[col] = pit["adj_" + col]
    older = _daily_bars(frame.iloc[:n], adj.iloc[:n], market=market, disposition=False, window={})
    return older + recent


def _bar_info(bars, levels, basis, index=False):
    """游標取值只讀後端資料，距離皆相對本次主判，並非歷史交易訊號。"""
    prev = raw_prev = None
    for b in bars:
        price = _num((b.get(basis) or {}).get("c"))
        if price is None:
            continue
        b["change_text_pct"] = fmt_pct(_dist_pct(price, prev))
        if basis == "ohlc_adj":
            raw = _num((b.get("ohlc_raw") or {}).get("c"))
            b["raw_change_text_pct"] = fmt_pct(_dist_pct(raw, raw_prev))
            raw_prev = raw
        b["shape"] = _k_text(b.get("naked_k_tag"), b.get(basis), index=index)
        b["line_distances"] = _line_state(price, levels)[1]
        prev = price


def _chart_data(sid, day, path, build, production):
    p = build(sid, day, path)
    bars = p.get("bars_daily")
    if not bars:
        return p, [], {}
    history = _daily_history(p, path, sid, day) if production else bars
    history = list({b["trade_date"]: dict(b) for b in history}.values())
    averages = {}
    for basis in ("adj", "raw"):
        closes = [_num((b.get("ohlc_" + basis) or {}).get("c")) for b in history]
        averages[basis] = {f"ma{n}": _ma(closes, n) for n in (5, 10, 20, 60)}
    return p, history, averages


# 出網首包近端可視窗（波浪已在伺服器算完；只裁柱、不改 overlay／樞紐）。
NEAR_DAILY_BARS = 120
NEAR_60M_BARS = 80
NEAR_30M_BARS = 80
NEAR_15M_BARS = 96
NEAR_CHIP_DAYS = 60
CHART_CACHE_DIRNAME = "chart_payload_cache"
CHART_CACHE_MAX_BYTES = 8 * 1024 * 1024
CHART_CACHE_TTL_S = 48 * 3600.0
CHART_CACHE_MAX_FILES = 400
CHART_CACHE_NAME_RE = re.compile(r"^[0-9A-Z]{2,8}_(15m|30m|60m)_\d{8}\.json$")
PRESENTATION_CACHE_VER = "20270101-ssot5b"
PAYLOAD_CACHE_REV = "6d-6h5-1"
_CACHE_WRITE_BLOCK: set = set()
CHART_PRECOMPUTE_CAP = 80
HOT_VOLUME_TOP_N = 50


def _payload_mem_key(path: str, sid: str, day: str, mode: str, quote_mode: str) -> tuple:
    return (path, sid, day, _DAILY_CACHE_TF, mode, quote_mode, PAYLOAD_CACHE_REV)


def _chart_cache_block_key(db_path: str, sid: str, tf: str, day: str) -> tuple:
    return (str(db_path), str(sid or "").upper(), str(tf), str(day))


def _publicize_chart_payload(body: Any) -> Any:
    """剝除快取內部長戳，避免污染 HTTP JSON。"""
    if not isinstance(body, dict):
        return body
    out = dict(body)
    out.pop("_cache_rev", None)
    out.pop("_skip_disk_cache", None)
    return out


def _context_timed_out(*contexts: Any) -> bool:
    """產業或籌碼內容自己標了逾時，也算缺料。"""
    return any(isinstance(c, dict) and c.get("timed_out") is True for c in contexts)


def _chart_response_partial(body: Any, as_of: Optional[str] = None) -> bool:
    """這份圖表回應是否缺產業或籌碼內容；缺料的回應不讓任何一層快取留著。"""
    if not isinstance(body, dict) or not body.get("symbol") or body.get("cache_source") == "disk":
        return False
    industry, chips = body.get("industry_context"), body.get("chip_context")
    if _context_timed_out(body, industry, chips) or (isinstance(industry, dict) and industry.get("partial") is True):
        return True
    path = _db_path()
    days = {_ymd(as_of), str(body.get("as_of_date") or "")} - {""}
    return any(_chart_cache_block_key(path, body["symbol"], body.get("tf"), d) in _CACHE_WRITE_BLOCK for d in days)


def lookup_sector_canonical(db_path: str, sid: str) -> str:
    """單股正式產業鏈：只查對照表與靜態種子，不等熱力圖。"""
    from sector_flow_ledger import _load_mapping, _seed_tags_for, canonical_chain_name

    key = str(sid or "").strip()
    if not key:
        return ""
    try:
        with _read(db_path) as con:
            hit = _row(con, "SELECT chain FROM stock_fine_industry WHERE stock_id IN (?, ?) AND IFNULL(chain,'')!='' LIMIT 1", key, key.upper())
            chain = str((hit or [""])[0] or "").strip()
            if chain:
                return chain
            tags = _seed_tags_for(key) or _seed_tags_for(key.upper())
            if not tags:
                return ""
            mapping = _load_mapping(con)
    except Exception:
        return ""
    for tag in tags:
        chain = canonical_chain_name(tag, mapping)
        if chain:
            return chain
    return ""


def _basic_industry_context(sid: str, day: str, chain: str, *, timed_out: bool) -> Dict[str, Any]:
    """熱力圖來不及算時，至少給正式產業鏈與基本歸屬；資金狀態留空不猜。"""
    try:
        from sector_flow_ledger import _secondary_tags

        tags = list(_secondary_tags(sid) or [])
    except Exception:
        tags = []
    return {
        "symbol": str(sid).upper(),
        "as_of": day,
        "chain": chain,
        "sector_canonical": chain,
        "heatmap_tab": None,
        "secondary_tags": tags,
        "flow_state": None,
        "flow_state_zh": "資金狀態計算中",
        "streak_days": 0,
        "rank_by_share": None,
        "wash_dish_warning": False,
        "wash_dish_note_zh": "",
        "chain_rotation_zh": None,
        "us_anchor": None,
        "leader": None,
        "peers": [],
        "peer_insufficient": False,
        "peer_note_zh": "",
        "partial": True,
        "timed_out": bool(timed_out),
    }


def _disk_cache_rev_ok(data: Dict[str, Any]) -> bool:
    """新版 rev 必須相符。無戳在正式服務當 miss；pytest 舊夾具才相容。"""
    got = str((data or {}).get("_cache_rev") or "")
    if got == str(PAYLOAD_CACHE_REV):
        return True
    if got:
        return False
    return bool(os.environ.get("PYTEST_CURRENT_TEST"))


def chart_payload_cache_dir(db_path: str) -> Path:
    return Path(os.path.dirname(os.path.abspath(db_path or "")) or ".") / CHART_CACHE_DIRNAME


def _safe_chart_cache_path(cache_dir: Path, name: str) -> Optional[Path]:
    """只允許快取目錄內、符合檔名規則的 JSON；拒絕路徑跳脫。"""
    if not CHART_CACHE_NAME_RE.match(str(name or "")):
        return None
    try:
        root = Path(cache_dir).resolve()
        target = (root / name).resolve()
        target.relative_to(root)
    except (OSError, ValueError):
        return None
    if target.suffix.lower() != ".json":
        return None
    return target


def chart_cache_filename(sid: str, tf: str, day: str) -> str:
    return f"{str(sid).strip().upper()}_{tf}_{day}.json"


def _trim_chart_wire(out: Dict[str, Any], *, include_history: bool) -> Dict[str, Any]:
    """出網前裁切；overlay_segments／daily_wave_pivots 原樣保留。"""
    view = out.get("payload") if isinstance(out.get("payload"), dict) else {}
    caps = {
        "bars_daily": NEAR_DAILY_BARS,
        "bars_60m": NEAR_60M_BARS,
        "bars_30m": NEAR_30M_BARS,
        "bars_15m": NEAR_15M_BARS,
    }
    trimmed: List[str] = []
    if not include_history:
        out.pop("bars_daily_history", None)
        out["history_omitted"] = True
        out["history_available"] = True
        for key, cap in caps.items():
            bars = view.get(key)
            if isinstance(bars, list) and len(bars) > cap:
                view[key] = bars[-cap:]
                trimmed.append(key)
        chips_wrap = out.get("chip_context")
        if isinstance(chips_wrap, dict):
            chips = chips_wrap.get("daily_chips")
            if isinstance(chips, list) and len(chips) > NEAR_CHIP_DAYS:
                chips_wrap["daily_chips"] = chips[-NEAR_CHIP_DAYS:]
                trimmed.append("daily_chips")
    out["wire_trim"] = {
        "include_history": bool(include_history),
        "trimmed": trimmed,
        "near_daily": NEAR_DAILY_BARS,
    }
    return out


def _chip_context_null_buys_with_nets(data: Dict[str, Any]) -> tuple:
    """快取 chip_context：最新法人日有淨張但買賣張為 null 時回 (inst_as_of, True)。"""
    wrap = data.get("chip_context")
    if not isinstance(wrap, dict):
        return "", False
    inst_as_of = str(wrap.get("inst_as_of") or "").replace("-", "")[:8]
    if len(inst_as_of) != 8 or not inst_as_of.isdigit():
        return "", False
    hit = None
    for key in ("daily_chips", "inst_10d"):
        block = wrap.get(key)
        if not isinstance(block, list):
            continue
        for row in reversed(block):
            if not isinstance(row, dict):
                continue
            if str(row.get("date") or "").replace("-", "")[:8] == inst_as_of:
                hit = row
                break
        if hit is not None:
            break
    if hit is None:
        return inst_as_of, False

    def _has_num(raw: Any) -> bool:
        if raw is None:
            return False
        try:
            return float(raw) != 0.0
        except (TypeError, ValueError):
            return False

    has_net = any(
        _has_num(hit.get(k)) for k in ("foreign_net", "trust_net", "dealer_net")
    )
    buy_keys = (
        "foreign_buy",
        "foreign_sell",
        "trust_buy",
        "trust_sell",
        "dealer_buy",
        "dealer_sell",
    )
    null_buys = all(hit.get(k) is None for k in buy_keys)
    return inst_as_of, bool(has_net and null_buys)


def read_chart_payload_cache(
    db_path: str, sid: str, tf: str, day: str
) -> Optional[Dict[str, Any]]:
    """永久碟快取唯讀；缺檔、過期、壞檔或路徑不安全即回 None。"""
    name = chart_cache_filename(sid, tf, day)
    target = _safe_chart_cache_path(chart_payload_cache_dir(db_path), name)
    if target is None or not target.is_file():
        return None
    try:
        if target.stat().st_size > CHART_CACHE_MAX_BYTES:
            return None
        age = time.time() - target.stat().st_mtime
        if age > CHART_CACHE_TTL_S:
            return None
        raw = target.read_bytes()
        data = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if str(data.get("symbol") or "").upper() != str(sid).upper():
        return None
    if str(data.get("as_of_date") or "") != str(day):
        return None
    payload = data.get("payload")
    if not isinstance(payload, dict) or not payload.get("bars_daily"):
        return None
    from chart_payload_v2 import SCHEMA_VERSION as _CHART_SCHEMA
    if not _disk_cache_rev_ok(data):
        return None
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    top = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    ver = str(meta.get("schema_version") or top.get("schema_version") or "")
    pres = str(meta.get("presentation_cache_ver") or top.get("presentation_cache_ver") or "")
    if ver != str(_CHART_SCHEMA) or pres != str(PRESENTATION_CACHE_VER):
        return None
    inst_as_of, stale_null = _chip_context_null_buys_with_nets(data)
    if stale_null and inst_as_of:
        try:
            from chips import inst_detail_covers_date

            if inst_detail_covers_date(db_path, inst_as_of):
                return None
        except Exception:
            logger.info("圖表快取法人明細覆蓋檢查略過 as_of=%s", inst_as_of)
    data["cache_source"] = "disk"
    return data


def _prune_expired_chart_cache(db_path: str) -> None:
    """檔數超過上限時，只刪已過期 JSON；不阻塞主線、不碰正式庫。"""
    cache_dir = chart_payload_cache_dir(db_path)
    try:
        files = [p for p in cache_dir.iterdir() if p.is_file() and p.suffix == ".json"]
    except OSError:
        return
    if len(files) <= CHART_CACHE_MAX_FILES:
        return
    now = time.time()
    for item in files:
        try:
            if now - item.stat().st_mtime > CHART_CACHE_TTL_S:
                item.unlink()
        except OSError:
            continue


def write_chart_payload_cache_file(
    db_path: str, sid: str, tf: str, day: str, payload: Dict[str, Any]
) -> bool:
    """原子寫入 JSON；暫存檔名含行程／執行緒／隨機碼，避免併發互踩。不碰 wayne_market.db。"""
    cache_dir = chart_payload_cache_dir(db_path)
    name = chart_cache_filename(sid, tf, day)
    target = _safe_chart_cache_path(cache_dir, name)
    if target is None or not isinstance(payload, dict):
        return False
    tmp: Optional[Path] = None
    try:
        from chart_payload_v2 import SCHEMA_VERSION as _CHART_SCHEMA
        stamped = copy.deepcopy(payload)
        inner = stamped.get("payload") if isinstance(stamped.get("payload"), dict) else None
        if inner is not None:
            meta = dict(inner.get("meta") or {})
            meta["schema_version"] = str(_CHART_SCHEMA)
            meta["presentation_cache_ver"] = str(PRESENTATION_CACHE_VER)
            inner["meta"] = meta
            stamped["payload"] = inner
        stamped_meta = dict(stamped.get("meta") or {})
        stamped_meta["schema_version"] = str(_CHART_SCHEMA)
        stamped_meta["presentation_cache_ver"] = str(PRESENTATION_CACHE_VER)
        stamped["meta"] = stamped_meta
        block_key = _chart_cache_block_key(db_path, sid, tf, day)
        skip_disk = bool(
            stamped.pop("_skip_disk_cache", False)
            or block_key in _CACHE_WRITE_BLOCK
            or _context_timed_out(stamped.get("industry_context"), stamped.get("chip_context"))
        )
        stamped["_cache_rev"] = str(PAYLOAD_CACHE_REV)
        if skip_disk:
            return False
        cache_dir.mkdir(parents=True, exist_ok=True)
        blob = json.dumps(stamped, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        unique = f"{os.getpid()}.{threading.get_ident()}.{os.urandom(8).hex()}"
        tmp = target.with_name(f"{target.name}.{unique}.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        try:
            os.write(fd, blob)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(str(tmp), str(target))
        tmp = None
        return True
    except OSError:
        logger.info("圖表快取寫入略過 sid=%s", sid)
        return False
    finally:
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass


def _spawn_ondemand_chart_cache(
    db_path: str, sid: str, tf: str, day: str, payload: Dict[str, Any]
) -> None:
    """盤後瘦身首包背景寫入永久碟；失敗只記 warning，不影響回應。"""
    snapshot = copy.deepcopy(payload)

    def _work() -> None:
        try:
            _prune_expired_chart_cache(db_path)
            write_chart_payload_cache_file(db_path, sid, tf, day, snapshot)
        except Exception:
            logger.warning("盤後圖表快取背景寫入失敗 sid=%s", sid, exc_info=True)

    threading.Thread(target=_work, name="chart-cache-ondemand", daemon=True).start()


def _should_write_ondemand_chart_cache(
    *,
    live: bool,
    quote_mode: str,
    tw_phase: str,
    builder: Optional[Callable[..., Any]],
    include_history: bool,
    used_fallback: bool,
    body: Dict[str, Any],
) -> bool:
    if live or quote_mode != "close_fixed":
        return False
    if tw_phase not in {"after", "closed"}:
        return False
    if builder is not None or include_history or used_fallback:
        return False
    if not isinstance(body, dict) or body.get("error"):
        return False
    day = str(body.get("as_of_date") or "")
    if len("".join(ch for ch in day if ch.isdigit())) != 8:
        return False
    payload = body.get("payload")
    if not isinstance(payload, dict) or not payload.get("bars_daily"):
        return False
    return True


def _precompute_volume_fill_blocked(sid: str) -> bool:
    """成交量補位不納 00 開頭 ETF／權證，避免擠掉選股池。"""
    text = str(sid or "").strip().upper()
    return text.startswith("00")


def _precompute_add_scanner_blob(blob: Any, add) -> None:
    if not isinstance(blob, dict):
        return
    buckets = [
        blob.get("candidates"),
        blob.get("exhaust"),
        blob.get("exhaust_warnings"),
        blob.get("disposition_watchlist"),
        blob.get("rotation_unfired"),
    ]
    for bucket in buckets:
        for row in bucket or []:
            if isinstance(row, dict):
                add(row.get("symbol"))
            else:
                add(row)
    tabs = blob.get("tabs") or {}
    if isinstance(tabs, dict):
        for rows in tabs.values():
            for row in rows or []:
                if isinstance(row, dict):
                    add(row.get("symbol"))
                else:
                    add(row)


def _precompute_symbol_pool(db_path: str, day: str) -> List[str]:
    """唯讀優先序：大盤核心＋自選持股 → 選股全分頁 → 成交量補位（去 ETF）。"""
    seen: List[str] = []
    got = set()

    def _add(raw: Any) -> None:
        sid = _canonical_sid(str(raw or "").strip().upper())
        if not _SYMBOL_RE.match(sid) or sid in got:
            return
        got.add(sid)
        seen.append(sid)

    for core in ("TWII", "TWOII"):
        _add(core)
    try:
        with _read(db_path) as con:
            for table, col in (
                ("user_watchlist", "stock_code"),
                ("user_holdings", "stock_code"),
                ("user_watchlist_notes", "symbol"),
                ("user_entry_snapshots", "symbol"),
            ):
                try:
                    for row in con.execute(
                        f"SELECT DISTINCT {col} FROM {table} WHERE TRIM(COALESCE({col},'')) != ''"
                    ):
                        _add(row[0])
                except sqlite3.OperationalError:
                    continue
    except Exception:
        logger.info("圖表快取名單讀庫略過", exc_info=True)
    try:
        scan_path = _scanner_file(db_path, day)
        if scan_path.is_file():
            blob = json.loads(scan_path.read_text(encoding="utf-8"))
            _precompute_add_scanner_blob(blob, _add)
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        pass
    try:
        with _read(db_path) as con:
            try:
                for row in con.execute(
                    "SELECT stock_id FROM daily_quotes WHERE date=? "
                    "AND TRIM(COALESCE(stock_id,'')) != '' "
                    "ORDER BY COALESCE(volume,0) DESC LIMIT ?",
                    (day, max(HOT_VOLUME_TOP_N * 4, 80)),
                ):
                    if len(seen) >= CHART_PRECOMPUTE_CAP:
                        break
                    sid = _canonical_sid(str(row[0] or "").strip().upper())
                    if _precompute_volume_fill_blocked(sid):
                        continue
                    _add(sid)
            except sqlite3.OperationalError:
                pass
    except Exception:
        logger.info("圖表快取成交量補位略過", exc_info=True)
    return seen[:CHART_PRECOMPUTE_CAP]


def precompute_chart_payload_cache(
    db_path: str,
    as_of: str,
    *,
    now: Optional[datetime] = None,
    builder: Optional[Callable[[str, str, str], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """盤後預計算瘦身首包 JSON。只寫 chart_payload_cache／不寫正式庫。"""
    day = _ymd(as_of)
    report: Dict[str, Any] = {"as_of": day, "ok": 0, "skip": 0, "error": 0, "n": 0}
    if not day or not db_path:
        report["skip"] = 1
        return report
    symbols = _precompute_symbol_pool(db_path, day)
    report["n"] = len(symbols)
    clock = now or datetime.now(TAIPEI)
    for sid in symbols:
        try:
            code, body = chart_payload_view(
                sid, "60m", "close", as_of=day, db_path=db_path, now=clock,
                builder=builder, include_history=False,
            )
            if code != 200 or not isinstance(body, dict):
                report["skip"] += 1
                continue
            if write_chart_payload_cache_file(db_path, sid, "60m", day, body):
                report["ok"] += 1
            else:
                report["error"] += 1
        except Exception:
            logger.info("圖表快取預計算略過 sid=%s", sid, exc_info=True)
            report["error"] += 1
    return report


def chart_payload_view(
    symbol: str,
    tf: str = "60m",
    mode: str = "auto",
    *,
    as_of: Optional[str] = None,
    db_path: Optional[str] = None,
    now: Optional[datetime] = None,
    builder: Optional[Callable[[str, str, str], Dict[str, Any]]] = None,
    cold_fetch: Optional[Callable[[str, str, str], bool]] = None,
    include_history: bool = False,
) -> Tuple[int, Dict[str, Any]]:
    sid = str(symbol or "").strip().upper()
    if not _SYMBOL_RE.match(sid):
        return 400, {"error": "bad_symbol"}
    sid = _canonical_sid(sid)
    tf = tf if tf in TF_ALLOWED else "60m"
    mode = mode if mode in MODES else "auto"
    path = db_path or _db_path()
    if not path or not Path(path).exists():
        return 503, {"error": "db_unavailable"}
    clock = now or datetime.now(TAIPEI)
    today = _ymd(clock.astimezone(TAIPEI).strftime("%Y%m%d"))
    day = _ymd(as_of) or _latest_date(path)
    hist_as_of = bool(_ymd(as_of) and _ymd(as_of) != today)
    live = mode == "auto" and _session_open(clock) and not hist_as_of
    quote_mode = "intraday_live" if live else "close_fixed"
    minute_cap = today if live else (_ymd(as_of) or day)
    if not live and not include_history and builder is None:
        disk = read_chart_payload_cache(path, sid, tf, day)
        if disk is not None:
            disk["quote_mode"] = quote_mode
            disk["tf"] = tf
            disk["mode"] = mode
            return 200, _publicize_chart_payload(disk)
    build = builder or _build_payload
    try:
        import fugle_client

        tw_phase = str(fugle_client.market_clock(clock).get("tw") or "")
    except Exception:
        tw_phase = ""
    ttl = CLOSE_TTL_S if mode == "close" else PAYLOAD_TTL_S
    key = _payload_mem_key(path, sid, day, mode, quote_mode)
    def compute():
        got = _PAYLOAD_COMPUTE_SLOTS.acquire(timeout=_PAYLOAD_COMPUTE_WAIT_S)
        if not got:
            raise TimeoutError("payload_compute_slots_busy")
        try:
            return _chart_data(sid, day, path, build, builder is None)
        finally:
            _PAYLOAD_COMPUTE_SLOTS.release()

    used_fallback: List[bool] = []
    chip_job = _chip_job(path, sid, day) if builder is None else None
    try:
        payload, history, averages = copy.deepcopy(
            PAYLOAD_CACHE.get(key, ttl, compute, busy=_busy_gate(path), used_fallback=used_fallback)
        )
    except TimeoutError:
        logger.warning("terminal-v2 payload 忙碌逾時 sid=%s", sid)
        held, old = PAYLOAD_CACHE._peek_last_ok(key)
        if held:
            payload, history, averages = copy.deepcopy(old)
            used_fallback.append(True)
        else:
            return 503, {
                "error": "busy_timeout",
                "symbol": sid,
                "message": "系統忙碌逾時，請稍後再試（不是查無此股）",
            }
    except Exception:
        logger.exception("terminal-v2 payload 失敗 sid=%s", sid)
        held, old = PAYLOAD_CACHE._peek_last_ok(key)
        if held:
            payload, history, averages = copy.deepcopy(old)
            used_fallback.append(True)
        else:
            return 500, {"error": "payload_failed"}
    if used_fallback:
        payload["cache_fallback"] = True
    meta = payload.get("meta") or {}
    payload = _unify_card_levels(payload)
    if not payload.get("bars_daily"):
        return 404, {"error": "no_data", "symbol": sid}
    status, status_day = intraday_status_of(payload, tf, tw_market_phase=tw_phase)
    cold_tried = False
    iv = _tf_interval(tf)
    frozen = bool((payload.get("meta") or {}).get("is_liquidity_frozen"))
    if status == "missing" and not _is_index(payload) and sid not in _prefetched(path, day):
        cold_tried = True
        fetch = cold_fetch or _cold_fetch_minutes
        found = (
            _cold_fetch_minutes(sid, path, day, interval=iv)
            if cold_fetch is None
            else bool(fetch(sid, path, day))
        )
        if found:
            refreshed = compute()
            PAYLOAD_CACHE.put(key, refreshed)
            payload, history, averages = copy.deepcopy(refreshed)
            status, status_day = intraday_status_of(payload, tf, tw_market_phase=tw_phase)
        if builder is None and (not found or live):
            payload = _hydrate_minutes_from_memory(payload, sid, minute_cap, tf)
            status, status_day = intraday_status_of(payload, tf, tw_market_phase=tw_phase)
    elif builder is None and not frozen:
        need_15 = tf == "15m" and _15m_needs_memory_fill(payload, minute_cap)
        need_other = tf != "15m" and not (
            _60m_covers_recent_days(payload, minute_cap) and _tf_has_day(payload, "60m", minute_cap)
        )
        if need_15 or need_other:
            payload = _hydrate_minutes_from_memory(payload, sid, minute_cap, tf)
            status, status_day = intraday_status_of(payload, tf, tw_market_phase=tw_phase)
    if live and builder is None and not frozen and not _tf_has_day(payload, tf, today):
        payload = _hydrate_minutes_from_memory(payload, sid, minute_cap, tf)
        status, status_day = intraday_status_of(payload, tf, tw_market_phase=tw_phase)
    if builder is None:
        payload = _repair_open_hour_volume(payload, sid, day)
        status, status_day = intraday_status_of(payload, tf, tw_market_phase=tw_phase)
    payload = _unify_card_levels(payload)
    view = _sanitize(payload, tf, minute_cap)
    view = _unify_card_levels(view)
    sector = _sector_rank(path, day, sid)
    presentation = build_presentation_model(payload, quote_mode=quote_mode, intraday_status=status, sector_rank=sector)
    levels = {**payload.get("levels", {}), "direction": presentation["verdict"]["direction"]}
    _bar_info(history, levels, "ohlc_adj", _is_index(payload))
    _bar_info(view["bars_" + tf], levels, "ohlc_raw", _is_index(payload))
    presentation["overlays"]["averages"] = averages
    if not builder:
        raw = view["bars_daily"][-1]["ohlc_raw"]
        market = {"index": "INDEX", "emerging": "EM"}.get(meta.get("market"), "TWSE")
        presentation["ranges"] = _ranges(raw["c"], raw["h"], raw["l"], _history(path, sid, market, day))
    if not as_of:
        tails = {basis: [b["ohlc_" + basis]["c"] for b in history[-59:]] for basis in ("adj", "raw")}
        _LEVELS.put((path, day, sid), {**levels, "targets": copy.deepcopy(levels.get("targets") or []),
                                      "ma_tails": tails,
                                      "fill": _still_filling(payload),
                                      "frozen": bool(meta.get("is_liquidity_frozen")),
                                      "disposition": bool(meta.get("is_disposition"))})
    industry_context = None
    industry_timed_out: List[bool] = []
    chip_timed_out: List[bool] = []
    skip_stock_chain = bool(_is_index(payload) or sid in INDEX_NAMES)
    if not skip_stock_chain:
        def _load_industry():
            from sector_flow_ledger import get_stock_industry_context

            return get_stock_industry_context(path, sid, as_of=day, persist=False)

        industry_context = _call_bounded(
            _load_industry, INDUSTRY_CTX_WAIT_S, None, timed_out=industry_timed_out
        )
    chip_context = None
    view_meta = (view.get("meta") or {}) if isinstance(view, dict) else {}
    banner = (presentation.get("regime_banner") or {}) if isinstance(presentation, dict) else {}
    disposed = bool(
        meta.get("is_disposition")
        or view_meta.get("is_disposition")
        or banner.get("code") == "disposition"
        or banner.get("title") == "處置分盤"
    )
    existing_badges = ["處置分盤"] if disposed else []
    event_badges = list(existing_badges)
    if not skip_stock_chain:
        def _load_chips():
            from chip_context import build_chip_context, build_event_badges

            early = _chip_job_result(chip_job, existing_badges) if chip_job is not None else None
            if early is not None:
                return early
            ctx = build_chip_context(path, sid, as_of=day, persist=False)
            badges = build_event_badges(
                path, sid, as_of=day, existing_badges=existing_badges, persist=False
            )
            return ctx, badges

        loaded = _call_bounded(_load_chips, CHIP_CTX_WAIT_S, None, timed_out=chip_timed_out)
        if isinstance(loaded, tuple) and len(loaded) == 2:
            chip_context, event_badges = loaded
        if not (chip_timed_out and chip_timed_out[0]):
            _chip_job_done(chip_job)
        else:
            chip_context = None
            event_badges = list(existing_badges)
    risk_brief = None
    try:
        from stock_risk_brief import build_stock_risk_brief

        risk_brief = build_stock_risk_brief(
            payload=payload,
            presentation=presentation,
            chip_context=chip_context,
            industry_context=industry_context,
            watching_view=(payload or {}).get("watching_view"),
            holding_view=(payload or {}).get("holding_view"),
            event_badges=event_badges,
        )
    except Exception:
        risk_brief = None
    industry_late = bool(industry_timed_out and industry_timed_out[0]) or _context_timed_out(industry_context)
    ctx_timed_out = bool(
        industry_late
        or (chip_timed_out and chip_timed_out[0])
        or _context_timed_out(chip_context)
    )
    if not skip_stock_chain and not meta.get("is_etf"):
        known = (industry_context.get("sector_canonical") or industry_context.get("chain")) if isinstance(industry_context, dict) else None
        if not known:
            chain = lookup_sector_canonical(path, sid)
            if chain:
                industry_context = _basic_industry_context(sid, day, chain, timed_out=industry_late)
                # 對照表查得到、完整內容卻沒回來，這份缺料不留長效快取。
                ctx_timed_out = True
    out = {
        "symbol": sid,
        "tf": tf,
        "mode": mode,
        "as_of_date": meta.get("as_of_date"),
        "intraday_status": status,
        "intraday_as_of_date": status_day,
        "intraday_reason": _intraday_reason(sid, status, payload),
        "cold_fetch_attempted": cold_tried,
        "quote_mode": quote_mode,
        "payload": view,
        "bars_daily_history": history,
        "presentation": presentation,
        "industry_context": industry_context,
        "chip_context": chip_context,
        "event_badges": event_badges,
        "risk_brief": risk_brief,
    }
    out.update(_rr_status_fields(payload, presentation))
    if isinstance(industry_context, dict):
        out["sector_canonical"] = industry_context.get("sector_canonical") or industry_context.get("chain")
        out["heatmap_tab"] = industry_context.get("heatmap_tab")
    if used_fallback:
        out["cache_fallback"] = True
    out = _trim_chart_wire(out, include_history=bool(include_history))
    block_key = _chart_cache_block_key(path, sid, tf, day)
    if ctx_timed_out:
        _CACHE_WRITE_BLOCK.add(block_key)
        out["_skip_disk_cache"] = True
        # ETF 沒有產業內容可掛逾時旗標，頁面要靠這一欄才不會把缺籌碼的回應留著。
        out["timed_out"] = True
    else:
        _CACHE_WRITE_BLOCK.discard(block_key)
    if (
        (not ctx_timed_out)
        and _should_write_ondemand_chart_cache(
            live=live,
            quote_mode=quote_mode,
            tw_phase=tw_phase,
            builder=builder,
            include_history=bool(include_history),
            used_fallback=bool(used_fallback),
            body=out,
        )
    ):
        _spawn_ondemand_chart_cache(path, sid, tf, day, out)
    return 200, _publicize_chart_payload(out)


# ---------------------------------------------------------------------------
# 選股：盤後預算檔（唯讀）→ 記憶體 TTL → 背景 single-flight（只寫記憶體，GET 零寫檔）
# ---------------------------------------------------------------------------
def _scanner_dir(db_path: str) -> Path:
    return Path(os.path.dirname(os.path.abspath(db_path)) or ".") / "shadow_eval"


def _scanner_file(db_path: str, as_of: str) -> Path:
    return _scanner_dir(db_path) / f"terminal_v2_scanner_{as_of}.json"


def _scan_compute(db_path: str, as_of: str) -> Dict[str, Any]:
    from setup_scanner import scan_setup_candidates

    return scan_setup_candidates(_ReadOnlyDB(db_path), as_of_date=as_of)


SCAN_COMPUTE: Callable[[str, str], Dict[str, Any]] = _scan_compute


def _scan_key(db_path: str, as_of: str) -> Tuple[str, str]:
    return (str(db_path), str(as_of))


def _cache_scan_result(db_path: str, as_of: str, result: Dict[str, Any], *, source: str) -> Dict[str, Any]:
    shaped = _shape_scanner(result, status="ready", source=source)
    for row in list(result.get("candidates") or []) + list(result.get("exhaust_warnings") or []):
        sid = row.get("symbol") if isinstance(row, dict) else None
        if sid:
            _LEVELS.put(("scanner", db_path, as_of, sid), row)
    SCANNER_CACHE.put(("scan", db_path, as_of), shaped)
    with _SCAN_LOCK:
        _SCAN_STATE["ready"][_scan_key(db_path, as_of)] = shaped
        _SCAN_STATE["failed"].pop(as_of, None)
        _SCAN_STATE["failed"].pop(_scan_key(db_path, as_of), None)
    return shaped


_SCAN_REFRESHED: Dict[Any, Dict[str, Any]] = {}


def _scanner_rev_ok(raw: Any) -> bool:
    """預算檔版號必須相符。無戳的正式預算檔一律當舊檔；pytest 手寫的簡化夾具才相容。"""
    from setup_scanner import SCANNER_CACHE_REV

    body = raw if isinstance(raw, dict) else {}
    got = str(body.get("scanner_cache_rev") or "")
    if got:
        return got == SCANNER_CACHE_REV
    if "excluded" in body and "rotation_unfired_meta" in body:
        return False
    return bool(os.environ.get("PYTEST_CURRENT_TEST"))


def _scan_refresh(db_path: str, as_of: str, stale: Dict[str, Any]) -> Dict[str, Any]:
    from setup_scanner import refresh_scanner_rows

    def build(sid: str, day: str, **_kw: Any) -> Dict[str, Any]:
        # 每推進一檔就續命，慢機器上不會被看門狗放掉又開第二條。
        key = _scan_key(db_path, as_of)
        with _SCAN_LOCK:
            if key in _SCAN_STATE["started"]:
                _SCAN_STATE["started"][key] = time.monotonic()
        if not _PAYLOAD_COMPUTE_SLOTS.acquire(timeout=_PAYLOAD_COMPUTE_WAIT_S):
            raise TimeoutError("payload_compute_slots_busy")
        try:
            return _build_payload(sid, day, db_path)
        finally:
            _PAYLOAD_COMPUTE_SLOTS.release()

    return refresh_scanner_rows(stale, _ReadOnlyDB(db_path), as_of, build=build)


def _scan_worker(db_path: str, as_of: str, stale: Optional[Dict[str, Any]] = None) -> None:
    key = _scan_key(db_path, as_of)
    try:
        result = SCAN_COMPUTE(db_path, as_of) if stale is None else _scan_refresh(db_path, as_of, stale)
        if not isinstance(result, dict):
            result = {"as_of_date": as_of, "candidates": []}
        shaped = _cache_scan_result(db_path, as_of, result, source="live_memory")
        if stale is not None:
            with _SCAN_LOCK:
                _SCAN_REFRESHED[key] = shaped
    except Exception:
        logger.exception("terminal-v2 選股背景計算失敗 as_of=%s", as_of)
        with _SCAN_LOCK:
            _SCAN_STATE["failed"][key] = time.monotonic()
            _SCAN_STATE["failed"][as_of] = time.monotonic()
    finally:
        with _SCAN_LOCK:
            _SCAN_STATE["running"].discard(key)
            _SCAN_STATE["running"].discard(as_of)
            _SCAN_STATE["started"].pop(key, None)


def _scan_timed_out(key: Any, as_of: str) -> bool:
    started = _SCAN_STATE["started"].get(key)
    if started is None:
        started = _SCAN_STATE["started"].get(as_of)
    if started is None:
        return False
    return time.monotonic() - float(started) >= SCAN_WATCHDOG_S


def _release_stale_scan(db_path: str, as_of: str) -> bool:
    """背景執行緒卡死／逾時：記失敗並從 running 釋放，避免永遠 computing。"""
    key = _scan_key(db_path, as_of)
    with _SCAN_LOCK:
        running = key in _SCAN_STATE["running"] or as_of in _SCAN_STATE["running"]
        if not running or not _scan_timed_out(key, as_of):
            return False
        logger.error("terminal-v2 選股背景計算逾時 as_of=%s watchdog=%ss", as_of, int(SCAN_WATCHDOG_S))
        _SCAN_STATE["running"].discard(key)
        _SCAN_STATE["running"].discard(as_of)
        _SCAN_STATE["started"].pop(key, None)
        now = time.monotonic()
        _SCAN_STATE["failed"][key] = now
        _SCAN_STATE["failed"][as_of] = now
        return True


def _start_scan(db_path: str, as_of: str, stale: Optional[Dict[str, Any]] = None) -> str:
    if _busy_gate(db_path):
        return "computing"
    key = _scan_key(db_path, as_of)
    _release_stale_scan(db_path, as_of)
    with _SCAN_LOCK:
        if key in _SCAN_STATE["running"] or as_of in _SCAN_STATE["running"]:
            return "computing"
        failed_at = _SCAN_STATE["failed"].get(key) or _SCAN_STATE["failed"].get(as_of)
        if failed_at and time.monotonic() - failed_at < SCANNER_FAIL_TTL_S:
            return "failed"
        _SCAN_STATE["running"].add(key)
        _SCAN_STATE["started"][key] = time.monotonic()
    try:
        args = (db_path, as_of) if stale is None else (db_path, as_of, stale)
        threading.Thread(target=_scan_worker, args=args, name=f"tv2-scan-{as_of}", daemon=True).start()
    except Exception:
        logger.exception("terminal-v2 選股執行緒啟動失敗 as_of=%s", as_of)
        with _SCAN_LOCK:
            _SCAN_STATE["running"].discard(key)
            _SCAN_STATE["failed"][key] = time.monotonic()
        return "failed"
    return "computing"


def _read_scanner_file(db_path: str, as_of: str) -> Optional[Dict[str, Any]]:
    target = _scanner_file(db_path, as_of)
    if not target.is_file():
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        logger.warning("terminal-v2 選股預算檔壞掉：%s", target.name)
        return None


def _scanner_has_candidates(raw: Any) -> bool:
    if not isinstance(raw, dict):
        return False
    if raw.get("candidates"):
        return True
    tabs = raw.get("tabs") or {}
    return any(rows for rows in tabs.values())


def _latest_disk_scanner(db_path: str) -> Optional[Dict[str, Any]]:
    folder = _scanner_dir(db_path)
    if not folder.is_dir():
        return None
    best_day = ""
    best: Optional[Dict[str, Any]] = None
    for path in folder.glob("terminal_v2_scanner_*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not _scanner_has_candidates(data):
            continue
        day = str(data.get("as_of_date") or "").replace("-", "")[:8]
        if not day:
            day = path.stem.replace("terminal_v2_scanner_", "")[:8]
        if day >= best_day:
            best_day = day
            best = data
    return best


def _memory_ready_scanner(db_path: str) -> Optional[Dict[str, Any]]:
    best_day = ""
    best: Optional[Dict[str, Any]] = None
    path = str(db_path)
    with _SCAN_LOCK:
        ready = dict(_SCAN_STATE.get("ready") or {})
    for key, payload in ready.items():
        if isinstance(key, tuple) and str(key[0]) != path:
            continue
        if not isinstance(payload, dict) or payload.get("status") != "ready":
            continue
        if not _scanner_has_candidates(payload):
            continue
        day = str(payload.get("as_of_date") or (key[1] if isinstance(key, tuple) and len(key) > 1 else ""))
        if day >= best_day:
            best_day = day
            best = payload
    return best


def _hold_scanner_payload(db_path: str) -> Optional[Dict[str, Any]]:
    mem = _memory_ready_scanner(db_path)
    disk = _latest_disk_scanner(db_path)
    if disk and not _scanner_rev_ok(disk):
        disk = None
    mem_day = str((mem or {}).get("as_of_date") or "")
    disk_day = str((disk or {}).get("as_of_date") or "")
    if disk and disk_day >= mem_day:
        return _shape_scanner(disk, status="ready", source="disk_hold")
    if mem:
        out = dict(mem)
        out["source"] = mem.get("source") or "live_memory"
        out["cache_fallback"] = True
        return out
    return None


def _snapshot_rows(db_path: str, as_of: str) -> List[Dict[str, Any]]:
    try:
        from intraday_coverage import _live_snapshot_rows, _row_is_live, _snapshot_paths

        _shadow, paths = _snapshot_paths(db_path)
        keep = ("symbol", "setup_type", "sub_tag", "match_score", "defense", "invalidation", "confirm_px")
        return [
            {k: row.get(k) for k in keep}
            for row in _live_snapshot_rows(paths)
            if _ymd(row.get("as_of")) == as_of and _row_is_live(row)
        ]
    except Exception:
        return []


def _remaining_scan_eta_s(db_path: str, as_of: str) -> int:
    """computing 倒數：對齊 SCAN_WATCHDOG_S；首輪快回仍給 8（既有抽屜輪詢），其後報剩餘秒。"""
    key = _scan_key(db_path, as_of)
    started = _SCAN_STATE["started"].get(key) or _SCAN_STATE["started"].get(as_of)
    if started is None:
        return int(SCAN_WATCHDOG_S)
    elapsed = time.monotonic() - float(started)
    if elapsed < 1.0:
        return 8
    remain = int(SCAN_WATCHDOG_S - elapsed)
    return max(1, min(int(SCAN_WATCHDOG_S), remain))


def _shape_scanner(result: Dict[str, Any], *, status: str, source: str,
                   computing_eta_s: Optional[int] = None) -> Dict[str, Any]:
    tabs = {code: [] for code, _ in SCANNER_TABS}
    for row in result.get("candidates") or []:
        code = str(row.get("setup_type") or "")
        if code in tabs:
            tabs[code].append(row)
    briefs: Dict[str, Any] = {}
    from_chart = result.get("chart_risk_briefs") or {}
    try:
        from stock_risk_brief import build_scanner_risk_brief

        for row in list(result.get("candidates") or []) + list(result.get("exhaust_warnings") or []):
            sid = str(row.get("symbol") or "")
            if not sid or sid in briefs:
                continue
            briefs[sid] = from_chart.get(sid) or build_scanner_risk_brief(row)
    except Exception:
        briefs = {}
    return {
        "as_of_date": result.get("as_of_date"),
        "status": status,
        "source": source,
        "tab_labels": [{"code": code, "label": label, "count": len(tabs[code])} for code, label in SCANNER_TABS],
        "tabs": tabs,
        "exhaust_warnings": list(result.get("exhaust_warnings") or []),
        "disposition_watchlist": list(result.get("disposition_watchlist") or []),
        "bear_conflict_watchlist": list(result.get("bear_conflict_watchlist") or []),
        "excluded": dict(result.get("excluded") or {}),
        "heatmap_as_of": result.get("heatmap_as_of"),
        "heatmap_stale": result.get("heatmap_stale"),
        "regime": result.get("regime"),
        "score_note": "match_score 是型態吻合分數，不是勝率",
        "risk_briefs": briefs,
        "rotation_unfired": list(result.get("rotation_unfired") or []),
        "rotation_unfired_meta": dict(result.get("rotation_unfired_meta") or {
            "gate": "pit_verified",
            "note": "獨立通道；無標的不放寬。",
        }),
        "computing_eta_s": (
            int(SCAN_WATCHDOG_S if computing_eta_s is None else computing_eta_s)
            if status == "computing" else 0
        ),
    }


def _snapshot_quotes_cached() -> Dict[str, Any]:
    """3 路快照獨立 TTL（180–300s），與 SCANNER_TTL_S=120s 分開。失敗回空、不造假。"""

    def load() -> Dict[str, Any]:
        import fugle_client

        merged: Dict[str, Any] = {}
        try:
            for venue in ("TSE", "OTC", "ESB"):
                rows = fugle_client.snapshot_quotes(venue) or []
                for row in rows:
                    sid = str((row or {}).get("symbol") or "").strip().upper()
                    if sid:
                        merged[sid] = row
        except Exception:
            logger.exception("terminal-v2 三路快照失敗")
        return merged

    try:
        return dict(SNAPSHOT_CACHE.get("fugle_snapshot_quotes", SNAPSHOT_TTL_S, load) or {})
    except Exception:
        return {}


def _overlay_scanner_payload(payload: Dict[str, Any], *, now: Optional[datetime] = None) -> Dict[str, Any]:
    clock = now or datetime.now(TAIPEI)
    session = _session_open(clock)
    hm = clock.hour * 60 + clock.minute if session else None
    snaps = _snapshot_quotes_cached() if session else {}
    if not snaps and not session:
        return payload
    try:
        from intraday_alerts import overlay_scanner_rows

        out = dict(payload)
        tabs = {}
        for code, rows in (payload.get("tabs") or {}).items():
            tabs[code] = overlay_scanner_rows(rows or [], snaps, now_hm=hm, session_open=session)
        out["tabs"] = tabs
        if payload.get("exhaust_warnings"):
            out["exhaust_warnings"] = overlay_scanner_rows(
                payload.get("exhaust_warnings") or [], snaps, now_hm=hm, session_open=session)
        return out
    except Exception:
        return payload


def _ex_events_for(conn, sids: Sequence[str], as_of: str) -> Dict[str, List[Dict[str, Any]]]:
    """唯讀取除權息與分割事件；沒有事件表就回空。"""
    if not sids:
        return {}
    try:
        from setup_scanner import _ex_events

        return dict(_ex_events(conn, as_of, list(sids)))
    except Exception:
        return {}


def _adjust_rows(rows: List[Tuple], events: Optional[Sequence[Dict[str, Any]]], as_of: str = "") -> List[Tuple]:
    """(日, 開, 高, 低, 收) 由舊到新，換成與個股頁相同的還原價。"""
    if not events or not rows:
        return rows
    from setup_scanner import _adjusted_bars

    end = as_of or rows[-1][0]
    live = [e for e in events if rows[0][0] < str(e.get("ex_date") or "") <= end]
    if not live:
        return rows
    return [tuple(r[:5]) for r in _adjusted_bars([(*r, 0, 0) for r in rows], live, end)]


def _adjusted_closes(series: List[Tuple[str, float]], events: Optional[Sequence[Dict[str, Any]]], as_of: str = "") -> List[float]:
    return [r[4] for r in _adjust_rows([(d, c, c, c, c) for d, c in series], events, as_of)]


def _batch_spark_20d(conn, symbols, as_of=None, limit=20) -> Dict[str, List[float]]:
    """單次批次撈近 20 日收盤；缺 daily_quotes 再補 emerging_quotes。指數／空檔回 []。"""
    wanted: List[str] = []
    seen = set()
    for raw in symbols or []:
        sid = str(raw or "").strip().upper()
        if not sid or sid in seen:
            continue
        seen.add(sid)
        wanted.append(sid)
    out: Dict[str, List[float]] = {sid: [] for sid in wanted}
    if not wanted:
        return out
    lim = max(1, int(limit or 20))
    day = "".join(ch for ch in str(as_of or "") if ch.isdigit())
    day = day if len(day) == 8 else ""

    def _fill(table: str, ids: List[str]) -> None:
        if not ids:
            return
        marks = ",".join("?" * len(ids))
        params: List[Any] = list(ids)
        extra = ""
        if day:
            extra = " AND date <= ?"
            params.append(day)
        sql = (
            f"SELECT stock_id, date, close FROM {table} "
            f"WHERE stock_id IN ({marks}) AND close IS NOT NULL{extra} "
            "ORDER BY stock_id ASC, date DESC"
        )
        try:
            rows = conn.execute(sql, params).fetchall()
        except Exception:
            return
        buckets: Dict[str, List[Tuple[str, float]]] = {sid: [] for sid in ids}
        for stock_id, _date, close in rows or []:
            sid = str(stock_id or "").strip().upper()
            if sid not in buckets or len(buckets[sid]) >= lim:
                continue
            try:
                if close is None:
                    continue
                px = float(close)
                if px != px:
                    continue
                buckets[sid].append((_ymd(_date), px))
            except (TypeError, ValueError):
                continue
        events = _ex_events_for(conn, [s for s, v in buckets.items() if v], day or "99999999") if table == "daily_quotes" else {}
        for sid, vals in buckets.items():
            if vals:
                series = list(reversed(vals))
                out[sid] = [round(px, 2) for px in _adjusted_closes(series, events.get(sid), day)]

    _fill("daily_quotes", wanted)
    missing = [sid for sid in wanted if not out[sid]]
    _fill("emerging_quotes", missing)
    return out


def _collect_scanner_symbols(payload: Dict[str, Any]) -> List[str]:
    got: List[str] = []
    seen = set()

    def _add(raw: Any) -> None:
        sid = str(raw or "").strip().upper()
        if not sid or sid in seen:
            return
        seen.add(sid)
        got.append(sid)

    tabs = payload.get("tabs") or {}
    if isinstance(tabs, dict):
        for rows in tabs.values():
            for row in rows or []:
                _add(row.get("symbol") if isinstance(row, dict) else row)
    for key in ("exhaust_warnings", "disposition_watchlist", "rotation_unfired"):
        for row in payload.get(key) or []:
            _add(row.get("symbol") if isinstance(row, dict) else row)
    return got


_WATCH_SYNC = TTLSingleFlight(512)
_WATCH_SYNC_LOCK = threading.Lock()
_WATCH_SYNC_RUNNING: set = set()
_WATCH_SYNC_TTL_S = 6 * 3600.0


def _slim_levels(payload: Any) -> Dict[str, Any]:
    body = payload if isinstance(payload, dict) else {}
    return {"levels": dict(body.get("levels") or {}), "verdict": dict(body.get("verdict") or {})}


def _cached_chart_levels(db_path: str, day: str, sid: str) -> Optional[Dict[str, Any]]:
    ok, hit = _WATCH_SYNC.peek((db_path, day, sid), _WATCH_SYNC_TTL_S)
    if ok:
        return hit
    for mode in MODES:
        ok, mem = PAYLOAD_CACHE.peek(_payload_mem_key(db_path, sid, day, mode, "close_fixed"), CLOSE_TTL_S)
        if ok and isinstance(mem, tuple) and mem and isinstance(mem[0], dict):
            got = _slim_levels(mem[0])
            _WATCH_SYNC.put((db_path, day, sid), got)
            return got
    for tf in ("60m", "15m", "30m"):
        disk = read_chart_payload_cache(db_path, sid, tf, day)
        if disk is not None:
            got = _slim_levels(disk.get("payload"))
            _WATCH_SYNC.put((db_path, day, sid), got)
            return got
    return None


def _watch_sync_worker(db_path: str, day: str, sids: List[str], rebuild_rotation: bool) -> None:
    key = (db_path, day)
    try:
        if rebuild_rotation:
            from setup_scanner import scan_rotation_unfired_candidates

            try:
                rows = scan_rotation_unfired_candidates(_ReadOnlyDB(db_path), as_of=day)
            except Exception:
                logger.warning("terminal-v2 輪動名單重算失敗 as_of=%s", day, exc_info=True)
                rows = []
            _WATCH_SYNC.put((db_path, day, "*rotation"), list(rows))
        for sid in sids:
            if not _PAYLOAD_COMPUTE_SLOTS.acquire(timeout=_PAYLOAD_COMPUTE_WAIT_S):
                return
            try:
                got = _slim_levels(_build_payload(sid, day, db_path))
            except Exception:
                got = _slim_levels({})
            finally:
                _PAYLOAD_COMPUTE_SLOTS.release()
            _WATCH_SYNC.put((db_path, day, sid), got)
    finally:
        with _WATCH_SYNC_LOCK:
            _WATCH_SYNC_RUNNING.discard(key)


def _with_chart_levels(db_path: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """觀察名單價位對齊個股頁：先讀個股頁快取，缺的交給單線背景補算；舊版預算檔的輪動名單整批重算。"""
    meta = body.get("rotation_unfired_meta") or {}
    day = _ymd(body.get("as_of_date"))
    if not day or body.get("status") != "ready" or not meta.get("verified_days"):
        return body
    from setup_scanner import LEVELS_SOURCE, ROTATION_GATE_REV, _stamp_row_levels, apply_chart_levels, clear_chart_levels

    stale = meta.get("levels_source") != LEVELS_SOURCE or meta.get("gate_rev") != ROTATION_GATE_REV
    rebuild = False
    if stale:
        def restamp(rows):
            return [_stamp_row_levels(dict(r)) if isinstance(r, dict) and "rr1" in r else r for r in rows or []]

        if isinstance(body.get("tabs"), dict):
            body["tabs"] = {code: restamp(rows) for code, rows in body["tabs"].items()}
        if body.get("exhaust_warnings"):
            body["exhaust_warnings"] = restamp(body["exhaust_warnings"])
    if stale and body.get("rotation_unfired"):
        ok, fresh = _WATCH_SYNC.peek((db_path, day, "*rotation"), _WATCH_SYNC_TTL_S)
        body["rotation_unfired"] = [dict(r) for r in fresh] if ok else []
        rebuild = not ok
        body["rotation_unfired_meta"] = (
            {**meta, "levels_source": LEVELS_SOURCE, "gate_rev": ROTATION_GATE_REV} if ok else {**meta, "pending": True}
        )
    missing: List[str] = []
    synced = []
    for row in body.get("disposition_watchlist") or []:
        if not isinstance(row, dict) or not row.get("symbol"):
            synced.append(row)
            continue
        sid = str(row["symbol"]).upper()
        got = _cached_chart_levels(db_path, day, sid)
        if got is None:
            missing.append(sid)
        # 還沒補到個股頁價位時先留空，不秀舊算法的數字。
        synced.append(apply_chart_levels(dict(row), got) if (got or {}).get("levels") else clear_chart_levels(dict(row)))
    body["disposition_watchlist"] = synced
    if (missing or rebuild) and not _busy_gate(db_path):
        with _WATCH_SYNC_LOCK:
            # 全站同時只跑一條背景補算；其他日期等下一次請求再補。
            start = not _WATCH_SYNC_RUNNING
            if start:
                _WATCH_SYNC_RUNNING.add((db_path, day))
        if start:
            try:
                threading.Thread(
                    target=_watch_sync_worker, args=(db_path, day, missing, rebuild),
                    name=f"tv2-levels-{day}", daemon=True,
                ).start()
            except Exception:
                with _WATCH_SYNC_LOCK:
                    _WATCH_SYNC_RUNNING.discard((db_path, day))
                raise
    return body


def _with_scanner_sparks(db_path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    body = dict(payload or {})
    try:
        body = _with_chart_levels(db_path, body)
    except Exception:
        logger.warning("terminal-v2 觀察名單價位對齊略過", exc_info=True)
    status = str(body.get("status") or "")
    if status == "computing" or body.get("error"):
        body["sparks"] = {}
        return body
    sids = _collect_scanner_symbols(body)
    if not sids:
        body["sparks"] = {}
        return body
    try:
        with _read(db_path) as con:
            body["sparks"] = _batch_spark_20d(con, sids, as_of=body.get("as_of_date"))
    except Exception:
        body["sparks"] = {}
    return body


def _refreshed_scanner(path: str, day: str) -> Optional[Dict[str, Any]]:
    key = _scan_key(path, day)
    with _SCAN_LOCK:
        ready = _SCAN_STATE["ready"].get(key)
        return ready if ready is not None and _SCAN_REFRESHED.get(key) is ready else None


def _stale_scanner_view(path: str, day: str, stale: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    """舊版預算檔不直接上榜：單線背景重算，期間回 computing 讓前端輪詢；結果只留記憶體。"""
    ready = _refreshed_scanner(path, day)
    if ready:
        SCANNER_CACHE.put(("scan", path, day), ready)
        return 200, _with_scanner_sparks(path, _overlay_scanner_payload(ready))
    state = _start_scan(path, day, stale)
    empty = {"as_of_date": day, "candidates": []}
    if state == "failed":
        return 200, _with_scanner_sparks(path, _shape_scanner(empty, status="failed", source="compute_failed"))
    body = _shape_scanner(empty, status="computing", source="stale_refresh",
                          computing_eta_s=_remaining_scan_eta_s(path, day))
    return 200, _with_scanner_sparks(path, _overlay_scanner_payload(body))


def scanner_view(as_of: Optional[str] = None, *, db_path: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
    path = db_path or _db_path()
    if not path or not Path(path).exists():
        return 503, {"error": "db_unavailable"}
    day = _ymd(as_of) or _latest_date(path)
    if not day:
        return 404, {"error": "no_trading_day"}
    _release_stale_scan(path, day)
    ok, cached = SCANNER_CACHE.peek(("scan", path, day), SCANNER_TTL_S)
    if ok:
        return 200, _with_scanner_sparks(path, _overlay_scanner_payload(cached))
    found = _read_scanner_file(path, day)
    if found is not None:
        if not _scanner_rev_ok(found):
            return _stale_scanner_view(path, day, found)
        shaped = _cache_scan_result(path, day, found, source="precomputed")
        return 200, _with_scanner_sparks(path, _overlay_scanner_payload(shaped))
    hold = _hold_scanner_payload(path)
    busy = _busy_gate(path)
    key = _scan_key(path, day)
    with _SCAN_LOCK:
        ready = _SCAN_STATE["ready"].get(key)
        already = key in _SCAN_STATE["running"] or day in _SCAN_STATE["running"]
        failed_at = _SCAN_STATE["failed"].get(key) or _SCAN_STATE["failed"].get(day)
    if busy:
        if ready:
            return 200, _with_scanner_sparks(path, _overlay_scanner_payload(ready))
        if hold:
            return 200, _with_scanner_sparks(path, _overlay_scanner_payload(hold))
        empty = _shape_scanner({"as_of_date": day, "candidates": []}, status="computing", source="busy_hold")
        return 200, _with_scanner_sparks(path, _overlay_scanner_payload(empty))
    if ready:
        if not already:
            _start_scan(path, day)
        return 200, _with_scanner_sparks(path, _overlay_scanner_payload(ready))
    if already:
        state = "computing"
    else:
        state = _start_scan(path, day)
    if state == "failed":
        if hold:
            return 200, _with_scanner_sparks(path, _overlay_scanner_payload(hold))
        empty = _shape_scanner({"as_of_date": day, "candidates": []}, status="failed", source="compute_failed")
        return 200, _with_scanner_sparks(path, empty)
    if hold:
        return 200, _with_scanner_sparks(path, _overlay_scanner_payload(hold))
    partial = {"as_of_date": day, "candidates": [
        {**row, "defense_px": row.get("defense"), "invalidation_px": row.get("invalidation")}
        for row in _snapshot_rows(path, day)
    ]}
    eta = _remaining_scan_eta_s(path, day) if state == "computing" else 0
    return 200, _with_scanner_sparks(
        path,
        _overlay_scanner_payload(
            _shape_scanner(partial, status=state, source="snapshot_partial", computing_eta_s=eta)
        ),
    )


def _sector_rank(db_path: str, as_of: str, symbol: str) -> Optional[Dict[str, Any]]:
    ok, cached = SCANNER_CACHE.peek(("scan", db_path, as_of), SCANNER_TTL_S * 30)
    result = cached if ok else None
    if result is None:
        raw = _read_scanner_file(db_path, as_of)
        if raw is None:
            return None
        result = _shape_scanner(raw, status="ready", source="precomputed")
    for rows in (result.get("tabs") or {}).values():
        for row in rows:
            if str(row.get("symbol")) == symbol:
                return {"rank": row.get("heatmap_rank"), "stale": bool(row.get("heatmap_stale")), "sector": row.get("sector")}
    return None


# Live data never enters PAYLOAD_CACHE. Epoch replacement also isolates late
# completions of yesterday's network requests from today's observations.
_LEVELS = TTLSingleFlight(256)
_HISTORY = TTLSingleFlight(128)
_IO = ThreadPoolExecutor(8, thread_name_prefix="v2-quote")
_PATH_IO = ThreadPoolExecutor(4, thread_name_prefix="v2-path")
_BUS_LOCK = threading.Lock()
_BUS = None
_MINUTE = struct.Struct("<H5d")  # minute, OHLC, cumulative lots; 756 kB for 60×300
_MARKETS = {"TW": "TWSE", "TWSE": "TWSE", "TWO": "OTC", "TPEX": "OTC", "OTC": "OTC", "EM": "EM"}


class QuoteBus:
    def __init__(self, day, path):
        self.day, self.path = day, path
        self.quotes = TTLSingleFlight(160)
        self.jobs = TTLSingleFlight(200)
        self.info = TTLSingleFlight(256)
        self.active = OrderedDict()
        self.rings = OrderedDict()
        self.last_ok_quote = OrderedDict()
        self.watch = OrderedDict()
        self.flow = OrderedDict()
        self.lock = threading.Lock()

    def net_buy_5m(self, sid, minute, at_bid, at_ask):
        """外盤減內盤累積量的 5 分鐘差；樣本不足 5 分鐘回 None。"""
        if at_bid is None or at_ask is None:
            return None
        net = at_ask - at_bid
        with self.lock:
            rows = self.flow.setdefault(sid, OrderedDict())
            self.flow.move_to_end(sid)
            while len(self.flow) > 60:
                self.flow.popitem(last=False)
            rows[minute] = net
            while len(rows) > 16:
                rows.popitem(last=False)
            base = [rows[m] for m in rows if minute - 7 <= m <= minute - 5]
        return round(net - base[-1], 1) if base else None

    def record(self, sid, minute, price, cumulative):
        with self.lock:
            if sid not in self.rings:
                if len(self.rings) >= 60:
                    self.rings.popitem(last=False)
                self.rings[sid] = bytearray(300 * _MINUTE.size)
            ring = self.rings[sid]
            self.rings.move_to_end(sid)
            offset = minute % 300 * _MINUTE.size
            m, o, h, low, _, v = _MINUTE.unpack_from(ring, offset)
            if m > minute or (m == minute and cumulative < v):
                return
            if m != minute:
                o = h = low = price
            _MINUTE.pack_into(ring, offset, minute, o, max(h, price), min(low, price), price, cumulative)

    def samples(self, sid):
        with self.lock:
            raw = bytes(self.rings.get(sid, b""))
        return sorted(r for r in _MINUTE.iter_unpack(raw) if r[0])

    def job(self, key, ttl, fn, pool=_IO):
        # Cache the future itself: a timeout must not release the single flight.
        return self.jobs.get(key, ttl, lambda: pool.submit(fn))


def _bus(now, path):
    global _BUS
    day = now.strftime("%Y%m%d")
    with _BUS_LOCK:
        if not _BUS or (_BUS.day, _BUS.path) != (day, path):
            _BUS = QuoteBus(day, path)
        return _BUS


def _read(path, timeout=0.25):
    return closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=timeout))


def _row(con, sql, *args):
    try:
        return con.execute(sql, args).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return None


def _rows(con, sql, *args):
    try:
        return con.execute(sql, args).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return []


def _market_open(bus, now):
    from tw_holidays import _SEED_CLOSED

    def check():
        with _read(bus.path) as con:
            return not _row(con, "SELECT 1 FROM tw_holidays WHERE ymd=? AND kind='full_close'", bus.day)

    return now.weekday() < 5 and bus.day not in _SEED_CLOSED and bus.info.get("open", 300, check)


def _instrument(bus, sid, latest):
    def load():
        if sid in INDEX_NAMES:
            return "INDEX", False, False, False
        with _read(bus.path) as con:
            row = _row(con, "SELECT market FROM daily_quotes WHERE stock_id=? ORDER BY date DESC LIMIT 1", sid)
            if not row:
                row = _row(con, "SELECT market FROM stock_directory WHERE stock_id=? LIMIT 1", sid)
            em_rows = _rows(
                con,
                "SELECT volume FROM emerging_quotes WHERE stock_id=? ORDER BY date DESC LIMIT 20",
                sid,
            ) if not row or row[0] == "EM" else []
            em = bool(em_rows)
            market = "EM" if em else _MARKETS.get(row[0]) if row else None
            from headless_core import emerging_liquidity_frozen
            vols = [item[0] for item in reversed(em_rows)] if em_rows else None
            last_lots = em_rows[0][0] if em_rows else None
            frozen = bool(em and emerging_liquidity_frozen(vols, last_lots))
            disp = _row(con, "SELECT 1 FROM disposition_notices WHERE stock_id=? AND ? BETWEEN start_ymd AND end_ymd", sid, bus.day)
            ex = _row(con, "SELECT 1 FROM ex_rights WHERE stock_id=? AND ex_date=?", sid, bus.day)
            if ex and any(col[1] == "source" for col in _rows(con, "PRAGMA table_info(ex_rights)")):
                from wave_price_basis import is_heuristic_event

                src = _row(con, "SELECT source FROM ex_rights WHERE stock_id=? AND ex_date=?", sid, bus.day)
                ex = not is_heuristic_event({"source": src[0] if src else ""})
            return market, frozen, bool(disp), bool(ex)

    market, frozen, disp, ex = bus.info.get((sid, latest), 300, load)
    key = (bus.path, latest, sid)
    levels = _LEVELS.peek(key, 86400)[1] or _LEVELS.peek(("scanner", *key), 86400)[1] or {}
    return market, frozen or levels.get("frozen", False), disp or levels.get("disposition", False), ex, levels


_SOURCE_DATE = threading.local()


def _capture_quote_day(response, **kwargs):
    """Legacy single-quote parsers keep HH:MM:SS but discard the session date."""
    if response.ok and ("getStockInfo" in response.url or "/chart/" in response.url):
        payload = response.json()
        for item in payload.get("msgArray") or []:
            _SOURCE_DATE.day = item.get("d")
        for item in (payload.get("chart") or {}).get("result") or []:
            epoch = (item.get("meta") or {}).get("regularMarketTime")
            if epoch:
                _SOURCE_DATE.day = datetime.fromtimestamp(epoch, TAIPEI).strftime("%Y%m%d")


@lru_cache(maxsize=1)
def _quote_source():
    # The legacy fallback calls ensure_tw_holidays_table, and its MIS cache
    # holds a quote for 20s. Bind a private instance, never patch the bot.
    import importlib.util
    import live_quote

    spec = importlib.util.spec_from_file_location("_terminal_quote", live_quote.__file__)
    source = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(source)
    # Both callers already passed the read-only _market_open gate.
    source.is_lookup_trading_day = lambda now: True
    source._SESSION.hooks["response"].append(_capture_quote_day)
    source._QUOTE_TTL_SEC = 0
    return source


def _lookup(sid, market):
    import fugle_client

    q = fugle_client.fetch_quote(sid, market, fugle_client.market_clock())
    if q:
        return q
    live_quote = _quote_source()
    if market == "INDEX":
        canon = _canonical_sid(sid)
        if canon in {"OTC"}:
            return live_quote.fetch_mis_otc_index_quote(fresh=True)
        if canon in {"TX"}:
            from market_ticker import fetch_tx_live

            return fetch_tx_live(night=False, timeout=fugle_client.MAX_WAIT_S)
        return live_quote.fetch_mis_index_quote(fresh=True, require_session=False)
    _SOURCE_DATE.day = None
    q = live_quote.fetch_lookup_quote(sid, market=market)
    return {**q, "trade_date": _SOURCE_DATE.day} if q and _SOURCE_DATE.day else q


def _result(job, deadline):
    try:
        return job.result(timeout=max(0, deadline - time.monotonic()))
    except Exception as exc:
        logger.debug("terminal quote fallback: %s", type(exc).__name__)
        return None


def _quote_time(q, now):
    stamp = str(q.get("update_time") or "").strip()
    try:
        if len(stamp) > 8:
            dt = datetime.fromisoformat(stamp.replace("/", "-"))
            dt = dt.astimezone(TAIPEI) if dt.tzinfo else dt.replace(tzinfo=TAIPEI)
        else:
            dt = datetime.combine(now.date(), datetime.strptime(stamp, "%H:%M:%S" if len(stamp) > 5 else "%H:%M").time(), TAIPEI)
        day = now.strftime("%Y%m%d")
        if any(q.get(k) and _ymd(q[k]) != day for k in ("date", "trade_date", "as_of", "live_date")):
            return None
        if dt.date() == now.date() and dt <= now + timedelta(minutes=5):
            return dt
    except ValueError:
        pass
    return None


def _observe(bus, sid, q, now):
    px = _num((q or {}).get("close"))
    if not px or px <= 0:
        return {"live_status": "unavailable"}
    dt = _quote_time(q, now)
    if not dt:
        return {"live_status": "stale_prev_day"}
    volume = _num(q.get("volume"))
    minute = dt.hour * 60 + dt.minute
    src = (q or {}).get("price_source")
    src_text = str(src) if src not in (None, "") else ""
    if 540 <= minute <= 900 and src_text != "yesterday":
        bus.record(sid, minute, px, volume or 0)
    ref = _num(q.get("yesterday_close"))
    pct = _dist_pct(px, ref) if ref else _num(q.get("pct_change", q.get("pct")))
    return {"live_status": "ok", "live_date": bus.day, "update_time": dt.strftime("%H:%M:%S"),
            "price": px, "close": px, "volume": volume, "pct_change": pct, "change_pct_text": fmt_pct(pct),
            "change": round(px - ref, 2) if ref else _num(q.get("change")),
            "price_source": src_text or None}


def _line_state(price, levels):
    """共用收盤與即時口徑：距離％＝(點位／基準價-1)×100；方向只決定觸價語意。"""
    state, distances = "normal", {}
    bear = levels.get("direction") == "bear"
    for key, event in (("confirm", "confirm_touched"), ("defense", "defense_breached"), ("invalidation", "invalidation_breached")):
        line = _num(levels.get(key + "_px"))
        if not line or not price or price <= 0:
            continue
        dist = _dist_pct(line, price)
        if key == "confirm":
            crossed = (price <= line) if bear else (price >= line)
        else:
            crossed = (price >= line) if bear else (price <= line)
        if crossed:
            state = event
            text = "已觸價" if dist in (None, 0) else f"已穿 {fmt_pct(dist)}"
        else:
            prefix = "尚距" if key == "confirm" else "緩衝"
            text = prefix + (f" {fmt_pct(dist)}" if dist is not None else "")
        distances[key] = text
    return state, distances


def _trigger(price, levels, now):
    state, distances = _line_state(price, levels)
    note = "盤中暫觸・待 13:00 後尾盤確認" if state != "normal" and 9 <= now.hour < 13 else None
    return {"trigger_state": state, "distances": distances, "session_confirm_note": note}


def _yahoo_minutes(sid, market, day):
    from intraday_open_close_chart import fetch_yahoo_1m_path, fetch_yahoo_price_by_times

    if market == "INDEX":
        # Index ticks may all have zero volume. Do not run the stock path's
        # _trim_trailing_zero_vol, which would retain only the opening tick.
        # 櫃買指數 Yahoo 代號必 404；安全回空，交給既有富果／本地分時。加權維持原代號。
        if sid not in {"TWII", "TX", "TXF1"}:
            return {}
        import requests
        from kline_hop import parse_yahoo_chart_bars

        code = "%5ETWII"
        resp = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{code}",
                            params={"interval": "1m", "range": YAHOO_MINUTES_RANGE},
                            headers={"User-Agent": "Mozilla/5.0"}, timeout=YAHOO_MINUTES_TIMEOUT_S)
        return {int(b["t"][8:10]) * 60 + int(b["t"][10:12]): (b["o"], b["h"], b["l"], b["c"], b["v"])
                for b in parse_yahoo_chart_bars(resp.json()) if b["t"][:8] == day}

    def _fetch():
        return (fetch_yahoo_price_by_times(sid, ymd=day) if market == "EM" else fetch_yahoo_1m_path(sid, market, ymd=day)) or {}

    path = _call_bounded(_fetch, YAHOO_MINUTES_TIMEOUT_S, {}) or {}
    return {t.hour * 60 + t.minute: (o, h, low, c, v) for t, o, h, low, c, v in zip(
        *(path.get(k, []) for k in ("times", "opens", "highs", "lows", "closes", "volumes_lots"))
    ) if t.strftime("%Y%m%d") == day}


def _overlay(day, hm, ohlc, volume, *, prev_close=None, volume_source=None):
    date = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    close = _num((ohlc or {}).get("c"))
    pct = _dist_pct(close, _num(prev_close)) if prev_close is not None else None
    bar = {"trade_date": day, "timestamp": date + (f" {hm[:2]}:{hm[2:]}" if hm else ""),
           "ohlc_raw": ohlc, "ohlc_adj": ohlc, "volume": volume, "is_live_overlay": True, "event_flags": []}
    if pct is not None:
        bar["change_pct"] = pct
        bar["change_text_pct"] = fmt_pct(pct)
    if volume_source:
        bar["volume_source"] = volume_source
    return bar


def _aggregate(day, points, buckets):
    bars = {}
    for p in points:
        hm = p["time"].replace(":", "")
        idx = bisect_right(buckets, hm) - 1
        if idx < 0:
            continue
        key = buckets[idx]
        if key not in bars:
            bars[key] = _overlay(day, key, {k: p[k] for k in "ohlc"}, 0)
        bar = bars[key]
        raw = bar["ohlc_raw"]
        raw.update(h=max(raw["h"], p["h"]), l=min(raw["l"], p["l"]), c=p["c"])
        bar["volume"] += p["volume"] or 0
    return list(bars.values())


def _stitch(bus, sid, market, yahoo, now):
    from intraday_coverage import EMERGING_15, EMERGING_30, EMERGING_60, LISTED_15, LISTED_30, LISTED_60

    emerging = market == "EM"
    clocks15 = EMERGING_15 if emerging else LISTED_15
    clocks30 = EMERGING_30 if emerging else LISTED_30
    clocks60 = EMERGING_60 if emerging else LISTED_60
    end = min(900 if emerging else 810, now.hour * 60 + now.minute)
    data = {m: r for m, r in (yahoo or {}).items() if 540 <= m <= end}
    if emerging and len(data) < 2:
        return {"intraday_points": [], "intraday_note": "興櫃分時不足兩筆"}
    tail = max(data, default=-1)
    last_m = last_v = None
    for minute, o, h, low, c, cumulative in bus.samples(sid):
        if tail < minute <= end:
            # Do not book the whole morning's turnover at a cold start.
            v = max(0, cumulative - last_v) if last_m == minute - 1 else (cumulative if minute == 540 else 0)
            data[minute] = (o, h, low, c, v)
        elif minute == tail and minute in data:
            yo, yh, yl, _, yv = data[minute]
            data[minute] = (yo, max(yh, h), min(yl, low), c, yv)
        last_m, last_v = minute, cumulative
    points, qty, amount, prev = [], 0, 0, None
    for m, (o, h, low, c, v) in sorted(data.items()):
        qty += v
        amount += c * v
        points.append({"time": f"{m // 60:02d}:{m % 60:02d}", "minute": m, "o": o, "h": h, "l": low, "c": c,
                       "volume": v or None, "vwap": round(amount / qty, 3) if qty else None,
                       "gap_bridged": prev is not None and m > prev + 1})
        prev = m
    live60 = _clamp_listed_60m_1400(_aggregate(bus.day, points, clocks60), market)
    return {"intraday_points": points, "gap_bridged": any(p["gap_bridged"] for p in points),
            "session_end_minute": 900 if emerging else 810,
            "path_ohlc": {"o": points[0]["o"], "h": max(p["h"] for p in points),
                          "l": min(p["l"] for p in points), "c": points[-1]["c"]} if points else None,
            "live_bars_15m": _aggregate(bus.day, points, clocks15),
            "live_bars_30m": _aggregate(bus.day, points, clocks30),
            "live_bars_60m": live60}

_LAST_OK_TTL_S = 30.0
_LAST_OK_MAX = 60


def _store_last_ok(bus, sid, payload):
    with bus.lock:
        bus.last_ok_quote[(sid, bus.day)] = (time.monotonic(), dict(payload))
        bus.last_ok_quote.move_to_end((sid, bus.day))
        while len(bus.last_ok_quote) > _LAST_OK_MAX:
            bus.last_ok_quote.popitem(last=False)


def _replay_delayed(bus, sid):
    with bus.lock:
        hit = bus.last_ok_quote.get((sid, bus.day))
        if not hit:
            return None
        written, payload = hit
        age = time.monotonic() - written
        if age > _LAST_OK_TTL_S:
            return None
        out = dict(payload)
    out["live_status"] = "delayed"
    out["delayed_age_s"] = round(age, 1)
    return out


def _history(path, sid, market, latest):
    def load():
        start = (datetime.strptime(latest, "%Y%m%d") - timedelta(days=365)).strftime("%Y%m%d")
        canon = _canonical_sid(sid)
        if canon in {"TX"}:
            with _read(path) as con:
                return _row(
                    con,
                    "SELECT MAX(high),MIN(low) FROM futures_daily WHERE symbol=? AND session=? "
                    "AND high>0 AND low>0 AND replace(date,'-','') BETWEEN ? AND ?",
                    "TX", "regular", start, latest,
                ) or (None, None)
        table, key = {"INDEX": ("index_daily", "symbol"), "EM": ("emerging_quotes", "stock_id")}.get(
            market, ("daily_quotes", "stock_id"))
        with _read(path) as con:
            if table == "daily_quotes":
                events = [e for e in _ex_events_for(con, [sid], latest).get(sid, []) if e["ex_date"] > start]
                if events:
                    got = con.execute(
                        "SELECT replace(date,'-',''), high, low, close FROM daily_quotes WHERE stock_id=? "
                        "AND high>0 AND low>0 AND close>0 AND replace(date,'-','') BETWEEN ? AND ? ORDER BY 1",
                        (sid, start, latest)).fetchall()
                    rows = _adjust_rows([(d, float(c), float(h), float(lo), float(c)) for d, h, lo, c in got], events, latest)
                    if rows:
                        return max(r[2] for r in rows), min(r[3] for r in rows)
            return _row(con, f"SELECT MAX(high),MIN(low) FROM {table} WHERE {key}=? AND high>0 AND low>0 "
                        "AND replace(date,'-','') BETWEEN ? AND ?", canon if market == "INDEX" else sid, start, latest) or (None, None)

    return _HISTORY.get((path, sid, latest), 86400, load) if latest else (None, None)


def _ranges(px, high, low, history):
    hi, lo = history
    def bounds(a, b):
        if not a or not b or not px:
            return None
        return {"low": round(a, 2), "high": round(b, 2),
                "position": round((px - a) / (b - a) * 100, 1) if b > a else 50}

    return {"today": bounds(low, high), "year": bounds(min(low, lo), max(high, hi)) if lo and hi and high and low else None}


def _live_k_text(q, market, disp, ex, levels):
    """Only classify the current candle, without invoking a wave or volume forecast."""
    if disp or ex or levels.get("fill"):
        return _K_NAMES["DISPOSITION_BAR" if disp else "EX_RIGHTS_GAP" if ex else "EX_RIGHTS_FILL"]
    up, down = _limit_prices(_num(q.get("yesterday_close")), market)
    if q["close"] == up or q["close"] == down:
        return _K_NAMES["locked_up" if q["close"] == up else "locked_dn"]
    if not q.get("volume"):
        return "未判"
    import pandas as pd
    from wave_core_guard import naked_k_classify

    frame = pd.DataFrame([{k: q[k] for k in ("open", "high", "low", "close", "volume")}])
    return _k_text(naked_k_classify(frame, market_type=market)["code"], {"o": q["open"], "c": q["close"]}, index=market == "INDEX")


def _is_etf(bus, sid, market):
    if market == "INDEX":
        return False

    def load():
        from chart_payload_v2 import is_etf_symbol

        return is_etf_symbol(sid, bus.path, market)

    try:
        return bool(bus.info.get(("etf", sid), 86400, load))
    except Exception:
        return False


def _large_order_bundle(sid, *, gated):
    import fugle_client

    if gated:
        return fugle_client.empty_large_order_summary(subscribed=False), None
    subscribed = fugle_client.STREAM.is_trades_subscribed(sid)
    row = fugle_client.get_large_order_summary(sid)
    summary = fugle_client.format_large_order_summary(row, subscribed=subscribed)
    return summary, (row if subscribed and row else None)


def _flow(bus, sid, q, now, clock, market, gate_off, *, large_order=None):
    import fugle_client

    raw = (q or {}).get("flow_raw") or {}
    stamp = _quote_time(q, now) if q else None
    net = None
    if stamp and (q or {}).get("feed") == "fugle" and not gate_off:
        net = bus.net_buy_5m(sid, stamp.hour * 60 + stamp.minute, raw.get("at_bid"), raw.get("at_ask"))
    rs = None
    pct = _dist_pct(_num((q or {}).get("close")), _num((q or {}).get("yesterday_close"))) if q else None
    taiex = bus.quotes.peek("TWII", 30)[1] if market != "INDEX" else None
    if pct is not None and taiex:
        ref = _dist_pct(_num(taiex.get("close")), _num(taiex.get("yesterday_close")))
        rs = round(pct - ref, 2) if ref is not None else None
    return fugle_client.intraday_flow(q, market_status=fugle_client.tw_status(market or "", clock),
                                      net_buy_5m=net, rs_vs_taiex=rs, gate_off=gate_off,
                                      as_of_ts=stamp.isoformat(timespec="seconds") if stamp else None,
                                      large_order=large_order)


def _fill_eod_tug_snapshot(result, path, sid):
    """盤後且外盤比缺值時，唯讀收盤拔河定格回填；intraday_flow 維持原 9 鍵。"""
    flow = result.get("intraday_flow")
    if not isinstance(flow, dict) or flow.get("outer_ratio") is not None:
        return
    try:
        from personal_ledger import read_latest_tug_eod_snapshot

        snap = read_latest_tug_eod_snapshot(path, sid)
    except Exception:
        return
    if not snap:
        return
    filled = dict(flow)
    if snap.get("outer_ratio") is not None:
        filled["outer_ratio"] = snap.get("outer_ratio")
    if snap.get("net_buy_5m") is not None:
        filled["net_buy_5m"] = snap.get("net_buy_5m")
    if snap.get("vwap") is not None:
        filled["vwap"] = snap.get("vwap")
    result["intraday_flow"] = filled
    result["eod_tug_snapshot"] = {
        "trade_date": snap.get("trade_date"),
        "source": snap.get("source"),
        "captured_at": snap.get("captured_at"),
        "close_px": snap.get("close_px"),
    }


_ALERT_CACHE_KEYS = (
    "pullback_low", "pullback_high", "retest_low", "retest_high",
    "wave5_zone_low", "wave5_zone_high", "fish_zone_low", "fish_zone_high",
    "wave5_target_px", "wave5_start_px", "impulse_start_px", "target_px",
    "stage", "next_stage", "is_20d_high", "high_20d", "high20", "is_wave5",
    "wave", "wave_label", "phase", "wave_phase",
    "leader", "leader_price", "leader_defense_px", "leader_symbol",
    "typical_volume", "avg_volume", "_avg_vol20", "primary_code",
)
_FUGLE_STATUS_KEYS = (
    "fugle_renew_day", "fugle_renew_days_left", "fugle_renew_warning",
    "fugle_auth_revoked", "fugle_auth_status", "fugle_auth_alert",
)


def _public_fugle_status() -> Dict[str, Any]:
    """前端可讀之續約／停權膠囊；不含金鑰。"""
    import fugle_client

    flags = fugle_client.health_flags()
    full = flags.as_full_dict() if hasattr(flags, "as_full_dict") else dict(flags)
    return {key: full.get(key) for key in _FUGLE_STATUS_KEYS}


def _heatmap_leaders_brief(path: Optional[str], day: Optional[str] = None) -> List[Dict[str, Any]]:
    """唯讀熱力圖前段龍頭摘要；缺料回空列表，不寫庫、不報 500。"""
    if not path:
        return []
    try:
        code, payload = sector_heatmap_view(as_of=day or "", db_path=path)
        if code != 200 or not isinstance(payload, dict):
            return []
        rows = payload.get("all_chains") or []
        out: List[Dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            item = {
                "chain": row.get("chain"),
                "leader_symbol": row.get("leader_symbol"),
                "leader_name": row.get("leader_name"),
                "flow_state": row.get("flow_state"),
                "turnover_share": row.get("turnover_share"),
            }
            if item.get("leader_symbol") or item.get("chain"):
                out.append(item)
            if len(out) >= 8:
                break
        return out
    except Exception:
        logger.exception("terminal-v2 簡報熱力圖龍頭讀取失敗")
        return []


def _cached_alert_fields(sid: str, levels: Optional[Dict[str, Any]], result: Dict[str, Any],
                         now: datetime, path: Optional[str] = None) -> Dict[str, Any]:
    """只讀圖表／選股快取，不重跑波浪、不寫庫。"""
    blobs: List[Dict[str, Any]] = [dict(levels or {})]
    day = str(result.get("official_date") or now.strftime("%Y%m%d"))
    dbp = path or ""
    if dbp:
        hit = _watch_levels(dbp, day, sid)
        if isinstance(hit, dict) and hit:
            blobs.append(hit)
        found = False
        for mode in MODES:
            for qmode in ("close_fixed", "intraday_live"):
                ok, cached = PAYLOAD_CACHE.peek(_payload_mem_key(dbp, sid, day, mode, qmode), CLOSE_TTL_S)
                if not ok or not cached:
                    continue
                payload = cached[0] if isinstance(cached, (tuple, list)) else cached
                if not isinstance(payload, dict):
                    continue
                lv = payload.get("levels")
                if isinstance(lv, dict):
                    blobs.append(lv)
                watching = payload.get("watching_view") or {}
                zone = watching.get("pullback_watch_zone") if isinstance(watching, dict) else None
                if isinstance(zone, dict):
                    blobs.append({
                        "pullback_low": zone.get("zone_low"),
                        "pullback_high": zone.get("zone_high"),
                    })
                verdict = payload.get("verdict") if isinstance(payload.get("verdict"), dict) else {}
                if verdict.get("primary_code"):
                    blobs.append({
                        "stage": verdict.get("primary_code"),
                        "primary_code": verdict.get("primary_code"),
                    })
                found = True
                break
            if found:
                break
    out: Dict[str, Any] = {}
    for blob in blobs:
        if not isinstance(blob, dict):
            continue
        for key in _ALERT_CACHE_KEYS:
            if out.get(key) is None and blob.get(key) is not None:
                out[key] = blob.get(key)
        if out.get("wave5_target_px") is None or out.get("wave5_start_px") is None:
            for target in blob.get("targets") or []:
                if not isinstance(target, dict):
                    continue
                family = str(target.get("method_family") or "")
                if family == "w5_equal" or "5" in str(target.get("label") or ""):
                    if out.get("wave5_target_px") is None:
                        out["wave5_target_px"] = target.get("target_px")
                    if out.get("wave5_start_px") is None:
                        out["wave5_start_px"] = target.get("wave_start_px") or target.get("anchor_px")
                    break
    leader = out.get("leader")
    if not isinstance(leader, dict) and out.get("leader_symbol"):
        leader = {
            "symbol": out.get("leader_symbol"),
            "price": out.get("leader_price"),
            "defense_px": out.get("leader_defense_px"),
        }
        out["leader"] = leader
    if isinstance(leader, dict) and leader.get("symbol"):
        ok, snaps = SNAPSHOT_CACHE.peek("fugle_snapshot_quotes", SNAPSHOT_TTL_S)
        if ok and isinstance(snaps, dict):
            snap = snaps.get(str(leader.get("symbol") or "").strip().upper())
            if isinstance(snap, dict):
                merged = dict(leader)
                if merged.get("price") is None:
                    merged["price"] = snap.get("close") if snap.get("close") is not None else snap.get("price")
                out["leader"] = merged
                if out.get("leader_price") is None:
                    out["leader_price"] = merged.get("price")
    return out


def _attach_live_extras(result: Dict[str, Any], sid: str, levels: Optional[Dict[str, Any]], now: datetime,
                        path: Optional[str] = None) -> None:
    """可選露出五檔／POC／5 大警報；不改 FLOW9。"""
    import fugle_client
    from intraday_alerts import evaluate_alerts, u_est_vol_ratio

    result.setdefault("orderbook", fugle_client.STREAM.latest_books(sid))
    try:
        cached = _cached_alert_fields(sid, levels, result, now, path=path)
        typical = _num(
            cached.get("typical_volume") if cached.get("typical_volume") is not None
            else cached.get("avg_volume") if cached.get("avg_volume") is not None
            else cached.get("_avg_vol20")
        )
        session_vol = _num(result.get("volume"))
        hm = now.hour * 60 + now.minute
        vol_ratio = u_est_vol_ratio(session_vol, typical, hm) if _session_open(now) else None
        stage = cached.get("stage") or cached.get("next_stage") or cached.get("primary_code")
        is_w5 = cached.get("is_wave5")
        if is_w5 is None and stage is not None:
            text = str(stage).upper()
            is_w5 = "WAVE_4_TO_5" in text or text in {"5", "W5"}
        row = {
            "symbol": sid,
            "price": result.get("price") or result.get("close"),
            "close": result.get("close") or result.get("price"),
            "open": (result.get("session_ohlc") or {}).get("o") or result.get("open"),
            "high": (result.get("session_ohlc") or {}).get("h"),
            "yesterday_close": None,
            "defense_px": (levels or {}).get("defense_px") if levels else cached.get("defense_px"),
            "confirm_px": (levels or {}).get("confirm_px") if levels else cached.get("confirm_px"),
            "u_est_vol_ratio": vol_ratio,
            "large_order": result.get("large_order_summary"),
            "pullback_low": cached.get("pullback_low"),
            "pullback_high": cached.get("pullback_high"),
            "retest_low": cached.get("retest_low"),
            "retest_high": cached.get("retest_high"),
            "wave5_zone_low": cached.get("wave5_zone_low"),
            "wave5_zone_high": cached.get("wave5_zone_high"),
            "fish_zone_low": cached.get("fish_zone_low"),
            "fish_zone_high": cached.get("fish_zone_high"),
            "wave5_target_px": cached.get("wave5_target_px"),
            "wave5_start_px": cached.get("wave5_start_px"),
            "impulse_start_px": cached.get("impulse_start_px"),
            "stage": stage,
            "is_20d_high": cached.get("is_20d_high"),
            "high_20d": cached.get("high_20d") if cached.get("high_20d") is not None else cached.get("high20"),
            "is_wave5": is_w5,
            "wave": cached.get("wave") or cached.get("wave_label"),
            "phase": cached.get("phase") or cached.get("wave_phase"),
            "leader": cached.get("leader"),
            "leader_price": cached.get("leader_price"),
            "leader_defense_px": cached.get("leader_defense_px"),
            "leader_symbol": cached.get("leader_symbol"),
        }
        if (levels or {}).get("defense_px") is None and cached.get("defense_px") is not None:
            row["defense_px"] = cached.get("defense_px")
        if (levels or {}).get("confirm_px") is None and cached.get("confirm_px") is not None:
            row["confirm_px"] = cached.get("confirm_px")
        pct = _num(result.get("pct_change"))
        px = _num(row["price"])
        if px is not None and pct is not None:
            row["yesterday_close"] = round(px / (1.0 + pct / 100.0), 4) if pct != -100 else None
        result["intraday_alerts"] = evaluate_alerts(row, now_hm=hm, leader=cached.get("leader"))
    except Exception:
        result.setdefault("intraday_alerts", [])


def _finish_live_tick(result: Dict[str, Any], path: str, sid: str, now: datetime,
                      levels: Optional[Dict[str, Any]] = None) -> Tuple[int, Dict[str, Any]]:
    """HTTP GET 收尾：只組裝 extras，零寫 SQLite（拔河定格改由盤後排程寫）。"""
    _attach_live_extras(result, sid, levels, now, path=path)
    return 200, result


def _fmt_ymd_dash(day: str) -> str:
    digits = "".join(ch for ch in str(day or "") if ch.isdigit())[:8]
    if len(digits) != 8:
        return str(day or "")
    return f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"


def _last_session_intraday_from_db(path: str, sid: str) -> Optional[Dict[str, Any]]:
    """休市／盤前唯讀最近一個有分時的交易日；完全沒資料回 None。"""
    if not path or not sid:
        return None
    canon = _canonical_sid(sid)
    try:
        with _read(path) as con:
            day_row = _row(
                con,
                "SELECT MAX(substr(replace(ts,'-',''),1,8)) FROM minute_bars "
                "WHERE stock_id IN (?, ?) AND CAST(interval AS TEXT) IN ('1','1m')",
                sid, canon,
            )
            day = str(day_row[0] or "") if day_row else ""
            iv = "1"
            if len("".join(ch for ch in day if ch.isdigit())) != 8:
                day_row = _row(
                    con,
                    "SELECT MAX(substr(replace(ts,'-',''),1,8)) FROM minute_bars "
                    "WHERE stock_id IN (?, ?) AND CAST(interval AS TEXT) IN ('15','15m')",
                    sid, canon,
                )
                day = str(day_row[0] or "") if day_row else ""
                iv = "15"
            digits = "".join(ch for ch in day if ch.isdigit())[:8]
            if len(digits) != 8:
                return None
            rows = _rows(
                con,
                "SELECT ts, o, h, l, c, v FROM minute_bars "
                "WHERE stock_id IN (?, ?) AND CAST(interval AS TEXT)=? "
                "AND substr(replace(ts,'-',''),1,8)=? ORDER BY ts",
                sid, canon, iv if iv != "1" else "1", digits,
            ) or []
            if not rows and iv == "1":
                rows = _rows(
                    con,
                    "SELECT ts, o, h, l, c, v FROM minute_bars "
                    "WHERE stock_id IN (?, ?) AND CAST(interval AS TEXT) IN ('1','1m') "
                    "AND substr(replace(ts,'-',''),1,8)=? ORDER BY ts",
                    sid, canon, digits,
                ) or []
    except sqlite3.Error:
        return None
    points = []
    for ts, o, h, low, c, v in rows:
        raw = "".join(ch for ch in str(ts or "") if ch.isdigit())
        if len(raw) < 12:
            continue
        minute = int(raw[8:10]) * 60 + int(raw[10:12])
        try:
            points.append({
                "time": f"{minute // 60:02d}:{minute % 60:02d}",
                "minute": minute,
                "o": float(o), "h": float(h), "l": float(low), "c": float(c),
                "volume": None if v in (None, 0) else float(v),
                "vwap": None, "gap_bridged": False,
            })
        except (TypeError, ValueError):
            continue
    if len(points) < 2:
        return None
    dash = _fmt_ymd_dash(digits)
    return {
        "intraday_points": points,
        "is_last_session": True,
        "intraday_date": dash,
        "live_date": digits,
        "intraday_note": f"休市中｜顯示最近交易日 {dash} 分時走勢",
    }


def live_tick_view(symbol, include_intraday=False, *, db_path=None, now=None):
    import fugle_client

    sid = symbol.strip().upper()
    if not _SYMBOL_RE.fullmatch(sid):
        return 400, {"error": "bad_symbol"}
    now = (now or datetime.now(TAIPEI)).astimezone(TAIPEI)
    bus = _bus(now, db_path or _db_path())
    latest = _latest_date(bus.path)
    market, frozen, disp, ex, levels = _instrument(bus, sid, latest)
    minute = now.hour * 60 + now.minute
    opened = _market_open(bus, now)
    clock = fugle_client.market_clock(now, lambda d: opened if d == now.date() else fugle_client._default_trading_day(d))
    gated = not market or frozen or not opened or minute < 540
    summary, large = _large_order_bundle(sid, gated=gated)
    result = {"symbol": sid, "market": market, "official_date": latest, "live_status": "unavailable",
              "skip_polling": frozen or not opened or not market or not 540 <= minute < (900 if market == "EM" else 810),
              "estimated_volume": None, "ex_rights_note": "今日除權息" if ex else None,
              "action_signal": "undefined", "action_reason": None, "is_etf": _is_etf(bus, sid, market),
              "event_badges": ["處置分盤"] if disp else [],
              "price_source": "unavailable",
              "large_order_summary": summary,
              "intraday_flow": fugle_client.intraday_flow(None, market_status=fugle_client.tw_status(market or "", clock)),
              **_trigger(None, levels, now)}
    if frozen:
        result["intraday_status"] = "unavailable_frozen"
    if gated:
        result["intraday_note"] = "流動性凍結" if frozen else "休市或尚無今日分時"
        if not frozen:
            last = _last_session_intraday_from_db(bus.path, sid)
            if last:
                result.update(last)
            else:
                result["is_last_session"] = False
                result["intraday_note"] = "尚無分時資料"
        _fill_eod_tug_snapshot(result, bus.path, sid)
        return _finish_live_tick(result, bus.path, sid, now, levels)
    with bus.lock:
        bus.active[sid] = time.monotonic()
        bus.active.move_to_end(sid)
        if len(bus.active) > 60:
            bus.active.popitem(last=False)
    start = time.monotonic()
    quote = bus.job(("quote", sid), 3, lambda: _lookup(sid, market))
    if include_intraday:
        path = bus.job(("path", sid), 45, lambda: _yahoo_minutes(sid, market, bus.day), _PATH_IO)
    q = _result(quote, start + 3.2)
    if not q:
        delayed = _replay_delayed(bus, sid)
        if delayed:
            result.update(delayed)
            return _finish_live_tick(result, bus.path, sid, now, levels)
    result.update(_observe(bus, sid, q, now))
    if result["live_status"] != "ok":
        if result["live_status"] == "unavailable":
            delayed = _replay_delayed(bus, sid)
            if delayed:
                result.update(delayed)
                return _finish_live_tick(result, bus.path, sid, now, levels)
        if include_intraday and result["live_status"] == "unavailable" and path.done():
            result.update(_stitch(bus, sid, market, _result(path, start + 3), now))
            result["live_date"] = bus.day
        return _finish_live_tick(result, bus.path, sid, now, levels)
    bus.quotes.put(sid, q)
    if q.get("disposition") and not result["event_badges"]:
        result["event_badges"] = ["處置分盤"]
    result["intraday_flow"] = _flow(bus, sid, q, now, clock, market, "處置分盤" in result["event_badges"],
                                     large_order=large)
    result["large_order_summary"] = summary
    px = result["price"]
    result.update(_trigger(px, levels, now))
    result["live_target_rrs"], result["live_reached"] = [], []
    for t in levels.get("targets") or []:
        target = _num(t.get("target_px"))
        side = target_direction(t)
        bear = side == "bear" if side else levels.get("direction") == "bear"
        reached = t.get("status") == "reached" or (target is not None and target_status("bear" if bear else "bull", px, target) == "reached")
        result["live_reached"].append(reached)
        result["live_target_rrs"].append(_target_rr(px, target, _num(levels.get("invalidation_px")), bear, reached))
    up, down = _limit_prices(_num(q.get("yesterday_close")), market)
    change = result["change"]
    result.update(limit_up=up, limit_down=down, price_text=fmt_px(px, index=market == "INDEX"),
                  change_text=("+" if change is not None and change >= 0 else "") + fmt_px(change, index=market == "INDEX"))
    if not result["skip_polling"] and market in ("TWSE", "OTC") and not disp and result["volume"] is not None:
        from main_force_intent import project_session_volume
        result["estimated_volume"] = round(project_session_volume(result["volume"], now))
    o, h, low = (_num(q.get(k)) for k in ("open", "high", "low"))
    if o and h and low:
        result["session_ohlc"] = dict(o=o, h=h, l=low, c=px)
        result["naked_k_text"] = _live_k_text(q, market, disp, ex, levels)
        result["ranges"] = _ranges(px, h, low, _history(bus.path, sid, market, latest))
        if (not latest or latest < bus.day) and minute < 1030:
            prev = _num(q.get("yesterday_close"))
            bar = _overlay(bus.day, "", result["session_ohlc"], result["volume"],
                           prev_close=prev, volume_source="session_cumulative_lots")
            if up and px == h == up:
                bar["event_flags"].append("locked_up")
            if down and px == low == down:
                bar["event_flags"].append("locked_dn")
            pct_text = result.get("change_pct_text")
            if not pct_text or pct_text in {"+0.0%", "—", "0.0%"}:
                pct_text = fmt_pct(_dist_pct(px, prev)) if prev else pct_text
            bar.update(change_text_pct=pct_text, shape=result["naked_k_text"],
                       line_distances=result["distances"])
            bar["averages"] = {basis: {f"ma{n}": _ma(tail + [px], n)[-1] for n in (5, 10, 20, 60)}
                               for basis, tail in levels.get("ma_tails", {}).items()}
            result["live_daily_bar"] = bar
    if include_intraday:
        result.update(_stitch(bus, sid, market, _result(path, start + 3), now))
        for tf in TF_ALLOWED:
            _bar_info(result.get("live_bars_" + tf, []), levels, "ohlc_raw")
        for point in result.get("intraday_points", []):
            point["change_text_pct"] = fmt_pct(_dist_pct(point["c"], _num(q.get("yesterday_close"))))
            point["line_distances"] = _line_state(point["c"], levels)[1]
    _store_last_ok(bus, sid, result)
    if result.get("skip_polling"):
        _fill_eod_tug_snapshot(result, bus.path, sid)
    return _finish_live_tick(result, bus.path, sid, now, levels)


def _batch(bus, ids, now):
    import fugle_client
    from midday_review import fetch_mis_batch

    # 批次不打富果 REST（40 檔×多人輪詢會吃光 480/min），只取 WS 新鮮快照，其餘走 MIS。
    found = {s: q for s in ids if (q := fugle_client.STREAM.latest(s))}
    rest = [s for s in ids if s not in found]
    if rest:
        found.update(fetch_mis_batch(rest, _ReadOnlyDB(bus.path), timeout=2.5) or {})
    for sid, q in found.items():
        if sid in ids and _observe(bus, sid, q, now)["live_status"] == "ok":
            bus.quotes.put(sid, q)
    return found


def _overheat_blocked(levels):
    """既有 levels 旁路：追高硬擋，或末段急噴且沒有確認價。"""
    blob = levels or {}
    hard = blob.get("chase_hard") or []
    if hard:
        return True
    primary = str(blob.get("primary_code") or "")
    confirm = _num(blob.get("confirm_px"))
    return primary == "PARABOLIC_RUN" and not confirm


def _industry_short(name: str) -> str:
    text = str(name or "").strip()
    if not text:
        return ""
    for sep in ("／", "/", ">", "＞", "-"):
        if sep in text:
            text = text.split(sep)[-1].strip()
    return text[:8]


def _scanner_rows_for_watch(blob: Dict[str, Any], path, day) -> List[Any]:
    """選股各分頁的列；舊版輪動名單的價位不可信，只認重算後的。"""
    from setup_scanner import LEVELS_SOURCE, ROTATION_GATE_REV

    rows: List[Any] = list(blob.get("candidates") or [])
    for group in (blob.get("tabs") or {}).values():
        rows.extend(group or [])
    rows.extend(blob.get("exhaust_warnings") or [])
    rows.extend(blob.get("bear_conflict_watchlist") or [])
    meta = blob.get("rotation_unfired_meta") or {}
    ok, fresh = _WATCH_SYNC.peek((path, day, "*rotation"), _WATCH_SYNC_TTL_S)
    if ok:
        rows.extend(fresh or [])
    elif meta.get("levels_source") == LEVELS_SOURCE and meta.get("gate_rev") == ROTATION_GATE_REV:
        rows.extend(blob.get("rotation_unfired") or [])
    return rows


def _watch_levels(path, day, sid):
    """只讀記憶體、個股頁快取與既有選股快取；未造訪自選不重跑 analyze_wave_structure。"""
    hit = _LEVELS.peek((path, day, sid), 86400)[1]
    if hit:
        return hit
    # 盤後預算與碟快取命中都不會寫進記憶體價位表，這裡補讀個股頁快取。
    chart = _cached_chart_levels(path, day, _canonical_sid(sid)) if day else None
    if chart and chart.get("levels"):
        verdict = chart.get("verdict") or {}
        return {**chart["levels"], "direction": verdict.get("direction"), "primary_code": verdict.get("primary_code")}
    hit = _LEVELS.peek(("scanner", path, day, sid), 86400)[1]
    if hit:
        return hit
    def find(blob):
        for row in _scanner_rows_for_watch(blob, path, day) if isinstance(blob, dict) else []:
            if isinstance(row, dict) and str(row.get("symbol") or "").upper() == sid:
                return row
        return None

    ok, cached = SCANNER_CACHE.peek(("scan", path, day), SCANNER_TTL_S)
    hit = find(cached) if ok else None
    if hit:
        return hit
    raw = _read_scanner_file(path, day)
    if raw is not None and not _scanner_rev_ok(raw):
        raw = _refreshed_scanner(path, day)
    return find(raw) or find({}) or {}


def _watch_chip_snapshot(path, sids):
    """單次 mode=ro + query_only 批次補季線／法人5日／PE；指數不進查。"""
    empty = {
        "below_ma60": None, "inst_5d": None, "pe": None, "is_etf": False,
        "name": "", "last_close": None, "prev_close": None, "last_date": None,
        "industry_name": "", "industry_short": "",
    }
    out = {sid: dict(empty) for sid in sids}
    if not sids:
        return out
    marks = ",".join("?" * len(sids))
    try:
        con = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error:
        return out
    try:
        con.execute("PRAGMA query_only=ON")
        con.execute("PRAGMA busy_timeout=5000")
        try:
            for sid, name, asset in con.execute(
                "SELECT stock_id, stock_name, asset_type FROM stock_universe WHERE stock_id IN (" + marks + ")",
                sids,
            ):
                if sid in out:
                    out[sid]["name"] = str(name or "")
                    out[sid]["is_etf"] = str(asset or "").upper().startswith("ETF")
        except sqlite3.OperationalError:
            try:
                for sid, name in con.execute(
                    "SELECT stock_id, stock_name FROM stock_universe WHERE stock_id IN (" + marks + ")",
                    sids,
                ):
                    if sid in out:
                        out[sid]["name"] = str(name or "")
            except sqlite3.OperationalError:
                pass
            try:
                for sid, asset in con.execute(
                    "SELECT stock_id, asset_type FROM stock_universe WHERE stock_id IN (" + marks + ")",
                    sids,
                ):
                    if sid in out:
                        out[sid]["is_etf"] = str(asset or "").upper().startswith("ETF")
            except sqlite3.OperationalError:
                pass
        bars: Dict[str, List[Tuple[Any, ...]]] = {sid: [] for sid in sids}
        try:
            rows = con.execute(
                "SELECT stock_id, date, close, foreign_net, trust_net, dealer_net FROM ("
                " SELECT stock_id, date, close, foreign_net, trust_net, dealer_net,"
                " ROW_NUMBER() OVER (PARTITION BY stock_id ORDER BY date DESC) AS rn"
                " FROM daily_quotes WHERE stock_id IN (" + marks + ") AND close > 0"
                ") WHERE rn <= 60",
                sids,
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for row in rows:
            pack = bars.get(row[0])
            if pack is not None and len(pack) < 60:
                pack.append(row)
        events = _ex_events_for(con, [s for s, pack in bars.items() if len(pack) >= 60], "99999999")
        for sid, pack in bars.items():
            if pack:
                out[sid]["last_close"] = _num(pack[0][2])
                out[sid]["last_date"] = pack[0][1]
                if len(pack) > 1:
                    out[sid]["prev_close"] = _num(pack[1][2])
                if not out[sid].get("name"):
                    pass
            if len(pack) >= 60:
                closes = [_num(r[2]) for r in pack]
                if events.get(sid):
                    series = sorted((_ymd(r[1]), _num(r[2])) for r in pack if _num(r[2]))
                    closes = _adjusted_closes(series, events[sid])[::-1]
                closes = [c for c in closes if c]
                if len(closes) >= 60:
                    mean = sum(closes[:60]) / 60.0
                    last = closes[0]
                    out[sid]["below_ma60"] = bool(last < mean) if mean else None
            nets = pack[:5]
            seen = False
            total = 0.0
            for row in nets:
                f, t, d = row[3], row[4], row[5]
                if f is None and t is None and d is None:
                    continue
                seen = True
                total += float(f or 0) + float(t or 0) + float(d or 0)
            if seen:
                out[sid]["inst_5d"] = int(round(total))
        try:
            pe_rows = con.execute(
                "SELECT stock_id, pe FROM ("
                " SELECT stock_id, pe, ROW_NUMBER() OVER (PARTITION BY stock_id ORDER BY date DESC) AS rn"
                " FROM daily_valuation WHERE stock_id IN (" + marks + ")"
                ") WHERE rn = 1",
                sids,
            ).fetchall()
        except sqlite3.OperationalError:
            pe_rows = []
        for sid, pe in pe_rows:
            if out[sid]["is_etf"]:
                continue
            n = _num(pe)
            if n is not None and 0 < n <= 150:
                out[sid]["pe"] = n
        try:
            for sid, chain in con.execute(
                "SELECT stock_id, chain FROM stock_fine_industry WHERE stock_id IN (" + marks + ")",
                sids,
            ):
                if sid in out:
                    name = str(chain or "").strip()
                    out[sid]["industry_name"] = name
                    out[sid]["industry_short"] = _industry_short(name)
        except sqlite3.OperationalError:
            pass
        missing_names = [s for s in sids if not out[s].get("name")]
        if missing_names:
            nmarks = ",".join("?" * len(missing_names))
            try:
                for sid, name in con.execute(
                    "SELECT stock_id, stock_name FROM emerging_quotes WHERE stock_id IN (" + nmarks + ") "
                    "AND IFNULL(stock_name,'')!='' GROUP BY stock_id",
                    missing_names,
                ):
                    if sid in out and name:
                        out[sid]["name"] = str(name)
            except sqlite3.OperationalError:
                pass
    except sqlite3.Error:
        return out
    finally:
        con.close()
    return out


_WATCH_LIVE_WAIT_S = 0.12


def watchlist_quotes_view(symbols, *, db_path=None, now=None):
    ids = list(dict.fromkeys(s.strip().upper() for s in symbols.split(",") if s.strip()))
    if not 1 <= len(ids) <= 40 or not all(_SYMBOL_RE.fullmatch(s) for s in ids):
        return 400, {"error": "bad_symbols"}
    now = (now or datetime.now(TAIPEI)).astimezone(TAIPEI)
    bus = _bus(now, db_path or _db_path())
    latest = _latest_date(bus.path)
    with bus.lock:
        for s in reversed(ids):
            bus.watch[s] = time.monotonic()
            bus.watch.move_to_end(s, last=False)
        while len(bus.watch) > 120:
            bus.watch.popitem()
    info = {s: _instrument(bus, s, latest) for s in ids}
    rows = {s: bus.quotes.peek(s, 12)[1] for s in ids}
    missing = [s for s in ids if not rows[s] and info[s][0] and not info[s][1]]
    pending_live = False
    session_open = _session_open(now)
    opened = _market_open(bus, now)
    allow_live = bool(opened and session_open)
    busy = _busy_gate(bus.path)
    index_sids = [s for s in ids if _canonical_sid(s) in {"TWII", "OTC", "TX"}]
    stock_missing = [s for s in missing if s not in index_sids]
    try:
        import fugle_client
        tw_phase = str(fugle_client.market_clock(now).get("tw") or "")
    except Exception:
        hm = now.hour * 60 + now.minute
        tw_phase = "open" if session_open else ("after" if 13 * 60 + 30 <= hm < 16 * 60 + 30 else "closed")
    allow_index_live = bool(opened and tw_phase in ("open", "after"))
    if stock_missing and allow_live and not busy:
        deadline = time.monotonic() + _WATCH_LIVE_WAIT_S
        batch = tuple(sorted(s for s in stock_missing if info[s][0] in ("TWSE", "OTC")))
        job = bus.job(("batch", batch), 12, lambda: _batch(bus, batch, now)) if batch else None
        single = {s: bus.job(("quote", s), 3, lambda s=s: _lookup(s, info[s][0])) for s in stock_missing if s not in batch}
        if job:
            rows.update(_result(job, deadline) or {})
        for s, future in single.items():
            rows[s] = _result(future, deadline)
            if rows[s]:
                bus.quotes.put(s, rows[s])
        pending_live = any(not rows.get(s) for s in stock_missing)
    if index_sids and allow_index_live and not busy:
        import fugle_client

        idx_deadline = time.monotonic() + fugle_client.MAX_WAIT_S
        for s in index_sids:
            if rows.get(s):
                continue
            live_q = _watch_index_live_quote(bus, s, now, idx_deadline)
            if live_q:
                rows[s] = live_q
                bus.quotes.put(s, live_q)
        pending_live = pending_live or any(not rows.get(s) for s in index_sids if s in missing or s in index_sids)
    try:
        chips = {} if busy else _watch_chip_snapshot(bus.path, ids)
    except sqlite3.Error:
        chips = {}
        busy = True
    quotes = []
    for s in ids:
        item = _observe(bus, s, rows[s], now)
        snap = chips.get(s) or {}
        canon = _canonical_sid(s)
        allow_this = allow_index_live if canon in {"TWII", "OTC", "TX"} else allow_live
        use_live = bool(allow_this and item.get("live_status") == "ok")
        freshness = "live" if use_live else "unavailable"
        if not use_live:
            reused = False
            if allow_live:
                held = _replay_delayed(bus, s) or _replay_watch_hold(s)
                held_day = _ymd((held or {}).get("live_date"))
                if held and held.get("price") not in (None, "") and held_day == bus.day:
                    keep = ("price", "close", "pct_change", "change_pct_text", "change",
                            "live_date", "live_status", "price_source", "update_time")
                    item = {**item, **{k: held.get(k) for k in keep if held.get(k) is not None}}
                    item["cache_fallback"] = True
                    freshness = "last_ok"
                    reused = True
            last = snap.get("last_close") if not reused else None
            closed = {}
            if not reused:
                if last:
                    prev = snap.get("prev_close")
                    pct = _dist_pct(last, prev) if prev else None
                    closed = {
                        "live_status": "close",
                        "live_date": _ymd(snap.get("last_date")),
                        "price": last,
                        "close": last,
                        "pct_change": pct,
                        "change_pct_text": fmt_pct(pct),
                        "change": round(last - prev, 2) if prev is not None else None,
                        "price_source": "daily_quotes",
                    }
                else:
                    try:
                        closed = _closed_quote_from_db(bus.path, s)
                    except sqlite3.Error:
                        closed = {}
                if closed:
                    item = {**item, **closed}
                    freshness = "official_close"
                if pending_live and s in missing and not rows.get(s):
                    freshness = "pending_live"
        levels = info[s][-1] or _watch_levels(bus.path, latest, s) or {}
        market = info[s][0]
        index = market == "INDEX" or s in INDEX_NAMES or _canonical_sid(s) in INDEX_NAMES
        pe = None if index or snap.get("is_etf") else snap.get("pe")
        name = snap.get("name") or INDEX_NAMES.get(s, "") or INDEX_NAMES.get(_canonical_sid(s), "")
        quotes.append({
            "symbol": s, "name": name, **item,
            **_trigger(item.get("price"), levels, now),
            "confirm_px": _num(levels.get("confirm_px")),
            "defense_px": _num(levels.get("defense_px") or levels.get("defense")),
            "invalidation_px": _num(levels.get("invalidation_px") or levels.get("invalidation")),
            "direction": levels.get("direction"),
            "overheat_blocked": _overheat_blocked(levels),
            "below_ma60": None if index else snap.get("below_ma60"),
            "inst_5d": None if index else snap.get("inst_5d"),
            "pe": pe,
            "industry_name": "" if index else (snap.get("industry_name") or ""),
            "industry_short": "" if index else (snap.get("industry_short") or ""),
            "quote_freshness": freshness,
        })
        if quotes[-1].get("price") not in (None, ""):
            _store_watch_hold(quotes[-1])
            if use_live:
                _store_last_ok(bus, s, quotes[-1])
        else:
            held = _replay_watch_hold(s)
            if held and held.get("price") not in (None, ""):
                keep = ("price", "close", "pct_change", "change_pct_text", "change",
                        "live_date", "live_status", "price_source")
                quotes[-1].update({k: held.get(k) for k in keep if held.get(k) is not None})
                quotes[-1]["quote_freshness"] = "last_ok"
                quotes[-1]["cache_fallback"] = True
    sparks: Dict[str, List[float]] = {}
    try:
        with _read(bus.path) as con:
            sparks = _batch_spark_20d(con, ids)
    except Exception:
        sparks = {}
    return 200, {"quotes": quotes, "skip_polling": not opened or now.hour < 9 or
                 all(frozen or now.hour * 60 + now.minute >= (900 if market == "EM" else 810)
                     for market, frozen, *_ in info.values()),
                 "sparks": sparks}


MACRO_RISK_OFF_PCT = -2.0
_OVERVIEW_TTL_S = 15.0
_TX_DAY_LIVE_TTL_S = 45.0
_TX_DAY_SNAP_LOCK = threading.Lock()
_TX_DAY_SNAP: Dict[str, Any] = {"date": "", "field": None, "fetched_mono": 0.0}
_US_LIVE_TTL_S = 60.0
_US_LIVE_LOCK = threading.Lock()
_US_LIVE: Dict[str, Any] = {"mono": 0.0, "quotes": None}


def _change_from_pct(value, pct):
    if value is None or pct is None:
        return None
    denom = 100.0 + float(pct)
    if abs(denom) < 1e-12:
        return None
    return float(value) * float(pct) / denom


def _field(value=None, pct=None, day=None, source=None, status="missing", change=None, **extra):
    if value is None:
        return {"value": None, "pct_change": None, "change": None, "date": None, "source": None, "status": "missing", **extra}
    if change is None:
        change = _change_from_pct(value, pct)
    return {"value": round(value, 2), "pct_change": None if pct is None else round(pct, 2),
            "change": None if change is None else round(change, 2),
            "date": day, "source": source, "status": status, **extra}


def _db_index(con, symbol):
    rows = con.execute("SELECT date, close FROM index_daily WHERE symbol=? AND close>0 ORDER BY date DESC LIMIT 2",
                       (symbol,)).fetchall() if _row(con, "SELECT 1 FROM index_daily LIMIT 1") else []
    if not rows:
        return _field()
    prev = float(rows[1][1]) if len(rows) > 1 else None
    px = float(rows[0][1])
    pct = _dist_pct(px, prev) if prev else None
    ch = (px - prev) if prev is not None else None
    return _field(px, pct, _ymd(rows[0][0]), "index_daily", "close", change=ch)


def _db_tx(con, session):
    row = _row(con, "SELECT date, close, pct_change, contract_month FROM futures_daily WHERE symbol='TX' "
               "AND session=? AND close>0 ORDER BY date DESC LIMIT 1", session)
    if not row:
        return _field()
    return _field(float(row[1]), _num(row[2]), _ymd(row[0]), "futures_daily", "close", contract_month=row[3])


def _db_stock(con, sid):
    try:
        rows = con.execute(
            "SELECT date, close FROM daily_quotes WHERE stock_id=? AND close>0 ORDER BY date DESC LIMIT 2",
            (sid,),
        ).fetchall()
    except sqlite3.Error:
        return _field()
    if not rows:
        return _field()
    prev = float(rows[1][1]) if len(rows) > 1 else None
    px = float(rows[0][1])
    pct = _dist_pct(px, prev) if prev else None
    ch = (px - prev) if prev is not None else None
    return _field(px, pct, _ymd(rows[0][0]), "daily_quotes", "close", change=ch)


def _remember_tx_day_snap(day, field):
    if not field or _num(field.get("value")) is None:
        return field
    out = dict(field)
    out["date"] = day or out.get("date")
    with _TX_DAY_SNAP_LOCK:
        _TX_DAY_SNAP["date"] = str(day or "")
        _TX_DAY_SNAP["field"] = dict(out)
        _TX_DAY_SNAP["fetched_mono"] = time.monotonic()
    return out


def _tx_day_overview_field(con, clock, now, deadline):
    today = now.strftime("%Y%m%d")
    db_field = _db_tx(con, "regular")
    db_day = _ymd((db_field or {}).get("date"))
    if db_day and db_day >= today and _num((db_field or {}).get("value")) is not None:
        return db_field
    if not clock.get("trading_day"):
        return db_field
    hm = now.hour * 60 + now.minute
    waiting_settle = hm >= 13 * 60 + 45 and hm < 16 * 60 + 30
    if str(clock.get("tx_day") or "") == "open":
        live = _live_tx(False, deadline)
        if live and _num(live.get("value")) is not None:
            live = dict(live)
            live["date"] = today
            return _remember_tx_day_snap(today, live)
        return db_field
    if waiting_settle:
        with _TX_DAY_SNAP_LOCK:
            snap_day = str(_TX_DAY_SNAP.get("date") or "")
            snap_field = dict(_TX_DAY_SNAP.get("field") or {})
            last_mono = float(_TX_DAY_SNAP.get("fetched_mono") or 0)
        if snap_day == today and _num(snap_field.get("value")) is not None:
            snap_field["status"] = "closed_today"
            snap_field["date"] = today
            return snap_field
        if last_mono <= 0 or (time.monotonic() - last_mono) >= _TX_DAY_LIVE_TTL_S:
            live = _live_tx(False, deadline)
            if live and _num(live.get("value")) is not None:
                live = dict(live)
                live["date"] = today
                live["status"] = "closed_today"
                return _remember_tx_day_snap(today, live)
        return db_field
    return db_field


def _live_stock(bus, sid, market, now, deadline):
    q = _result(bus.job(("quote", sid), 3, lambda: _lookup(sid, market)), deadline)
    seen = _observe(bus, sid, q, now)
    if seen.get("live_status") != "ok":
        return None
    bus.quotes.put(sid, q)
    return _field(seen["price"], seen.get("pct_change"), bus.day, (q or {}).get("feed") or "mis", "live",
                  change=seen.get("change"))


def _closed_quote_from_db(path, sid):
    canon = _canonical_sid(sid)
    try:
        with _read(path) as con:
            if canon in {"TX"}:
                row = _row(
                    con,
                    "SELECT date, close, pct_change FROM futures_daily WHERE symbol='TX' "
                    "AND session='regular' AND close>0 ORDER BY date DESC LIMIT 1",
                )
                if not row:
                    return {}
                px, pct = float(row[1]), _num(row[2])
                return {
                    "live_status": "close",
                    "live_date": _ymd(row[0]),
                    "price": px,
                    "close": px,
                    "pct_change": pct,
                    "change_pct_text": fmt_pct(pct),
                    "change": _change_from_pct(px, pct),
                    "price_source": "futures_daily",
                }
            if canon in INDEX_NAMES:
                rows = con.execute(
                    "SELECT date, close FROM index_daily WHERE symbol=? AND close>0 ORDER BY date DESC LIMIT 2",
                    (canon,),
                ).fetchall()
                src = "index_daily"
            else:
                rows = con.execute(
                    "SELECT date, close FROM daily_quotes WHERE stock_id=? AND close>0 ORDER BY date DESC LIMIT 2",
                    (sid,),
                ).fetchall()
                src = "daily_quotes"
    except sqlite3.Error:
        return {}
    if not rows:
        return {}
    px = float(rows[0][1])
    prev = float(rows[1][1]) if len(rows) > 1 else None
    pct = _dist_pct(px, prev) if prev else None
    return {
        "live_status": "close",
        "live_date": _ymd(rows[0][0]),
        "price": px,
        "close": px,
        "pct_change": pct,
        "change_pct_text": fmt_pct(pct),
        "change": round(px - prev, 2) if prev is not None else None,
        "price_source": src,
    }


def _yahoo_us_index_field(yid: str) -> Optional[Dict[str, Any]]:
    """Yahoo 指數即時一口，逾時 3s、失敗回 None、不寫庫。"""
    import requests

    resp = requests.get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{yid}",
        params={"interval": "1m", "range": "1d"},
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=3.0,
    )
    resp.raise_for_status()
    result = ((resp.json() or {}).get("chart") or {}).get("result") or []
    if not result:
        return None
    meta = result[0].get("meta") or {}
    px = _num(meta.get("regularMarketPrice"))
    if not px:
        return None
    prev = _num(meta.get("previousClose") or meta.get("chartPreviousClose"))
    pct = ((px - prev) / prev * 100.0) if prev else _num(meta.get("regularMarketChangePercent"))
    chg = (px - prev) if prev else _num(meta.get("regularMarketChange"))
    day = None
    ts = meta.get("regularMarketTime")
    if ts:
        try:
            from zoneinfo import ZoneInfo

            day = datetime.fromtimestamp(int(ts), tz=ZoneInfo("America/New_York")).strftime("%Y%m%d")
        except (OSError, OverflowError, TypeError, ValueError):
            day = None
    return _field(px, pct, day, "yahoo", "live", change=chg, live=True)


def _fetch_yahoo_us_index_quotes() -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for key, yid in (("sox", "^SOX"), ("nasdaq", "^IXIC")):
        try:
            hit = _yahoo_us_index_field(yid)
        except Exception:
            hit = None
        if hit:
            out[key] = hit
    return out


def _live_us_index_quote(clock: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, Any]]:
    """美股盤中 60s 純記憶體快取；休市／失敗回空，由呼叫端降級 _us_fields。"""
    if str((clock or {}).get("us") or "") != "open":
        return {}
    nowm = time.monotonic()
    with _US_LIVE_LOCK:
        cached = _US_LIVE.get("quotes")
        if cached is not None and nowm - float(_US_LIVE.get("mono") or 0) < _US_LIVE_TTL_S:
            return dict(cached)
    try:
        quotes = dict(_YAHOO_EXEC.submit(_fetch_yahoo_us_index_quotes).result(timeout=3.0) or {})
    except Exception:
        logger.warning("terminal-v2 美股指數 Yahoo 逾時或失敗")
        quotes = {}
    with _US_LIVE_LOCK:
        _US_LIVE["mono"] = time.monotonic()
        _US_LIVE["quotes"] = quotes
    return dict(quotes)


def _us_session_day(day: str) -> str:
    """美股休市日（元旦、週末等）沒有收盤，日期退回前一個交易日。"""
    if len(day or "") != 8:
        return day
    try:
        from us_holidays import lookup_us_session, previous_trading_day

        if lookup_us_session(day)["kind"] in ("full_close", "weekend"):
            return previous_trading_day(day) or day
    except Exception:
        pass
    return day


def _us_fields(con):
    row = _row(con, "SELECT as_of, payload FROM us_overnight ORDER BY as_of DESC LIMIT 1")
    try:
        payload = json.loads(row[1]) if row and isinstance(row[1], str) else (row[1] if row else None) or {}
    except ValueError:
        payload = {}
    status = "intraday_snapshot" if payload.get("us_phase") == "regular" else "close"
    day = _us_session_day(_ymd(payload.get("us_session") or (row[0] if row else None)))
    out = {}
    for key, name, fallback in (("sox", "sox", "SOX"), ("nasdaq", "ixic", "IXIC"), ("tsm_adr", "tsm", None)):
        px = _num(payload.get(name + "_px"))
        if px:
            out[key] = _field(px, _num(payload.get(name + "_pct")), day, "us_overnight", status)
        elif fallback:
            out[key] = _db_index(con, fallback)
            if out[key].get("date"):
                out[key]["date"] = _us_session_day(out[key]["date"])
        else:
            out[key] = _field()
    return out


def _live_index(bus, sid, now, deadline):
    q = _result(bus.job(("quote", sid), 3, lambda: _lookup(sid, "INDEX")), deadline)
    seen = _observe(bus, sid, q, now)
    if seen.get("live_status") != "ok":
        return None
    bus.quotes.put(sid, q)
    return _field(seen["price"], seen.get("pct_change"), bus.day, (q or {}).get("feed") or "mis", "live")


def _live_tx(night, deadline):
    import fugle_client
    from market_ticker import fetch_tx_live

    q = _result(_IO.submit(fetch_tx_live, night=night, timeout=fugle_client.MAX_WAIT_S), deadline)
    if not q or not _num(q.get("close")):
        return None
    return _field(_num(q["close"]), _num(q.get("pct_change")), None, "mis_taifex", "live",
                  update_time=q.get("update_time"))


def macro_regime(taiex_pct, context):
    """雙層安全燈：系統性風險才 risk_off；其餘依波段結構燈給 tailwind／chop，不擋反彈。"""
    ctx = context or {}
    if taiex_pct is None and ctx.get("twii_regime", "unavailable") == "unavailable":
        return None
    tx_night = ctx.get("tx_night_pct")
    sox_pct = ctx.get("sox_pct")
    if ctx.get("systemic_risk_off"):
        return "risk_off"
    if taiex_pct is not None and taiex_pct <= MACRO_RISK_OFF_PCT:
        return "risk_off"
    if tx_night is not None and tx_night <= -1.0:
        return "risk_off"
    if sox_pct is not None and sox_pct <= -1.5:
        return "risk_off"
    swing = ctx.get("swing_structure_light")
    if swing == "bull" or (not swing and ctx.get("twii_regime") == "bull"):
        return "tailwind"
    return "chop"


def _tx_active_session(clock: Dict[str, Any]) -> str:
    """日盤 08:45–13:45 與夜盤 15:00–05:00 互斥；非開盤一律 closed，不拿夜盤冒充日盤。"""
    if str((clock or {}).get("tx_day") or "") == "open":
        return "regular"
    if str((clock or {}).get("tx_night") or "") == "open":
        return "night"
    return "closed"


def market_overview_view(*, db_path=None, now=None):
    import fugle_client
    from wave_core_guard import load_market_regime_context

    now = (now or datetime.now(TAIPEI)).astimezone(TAIPEI)
    path = db_path or _db_path()
    if not path or not Path(path).exists():
        return 503, {"error": "db_unavailable"}

    def build():
        bus = _bus(now, path)
        opened = _market_open(bus, now)
        clock = fugle_client.market_clock(now, lambda d: opened if d == now.date() else fugle_client._default_trading_day(d))
        deadline = time.monotonic() + fugle_client.MAX_WAIT_S
        live = {}
        if clock["tw"] in ("open", "after"):
            live["taiex"] = _live_index(bus, "TWII", now, deadline)
            live["otc"] = _live_index(bus, "OTC", now, deadline)
            live["tsmc"] = _live_stock(bus, "2330", "TWSE", now, deadline)
        if clock.get("tx_night") == "open":
            live["tx_night"] = _live_tx(True, deadline)
        with _read(path) as con:
            fields = {"taiex": _db_index(con, "TWII"), "otc": _db_index(con, "OTC"),
                      "tx_day": _tx_day_overview_field(con, clock, now, deadline),
                      "tx_night": _db_tx(con, "night"),
                      "tsmc": _db_stock(con, "2330"),
                      **_us_fields(con)}
        live_us = _live_us_index_quote(clock)
        for key in ("sox", "nasdaq"):
            hit = live_us.get(key)
            if hit and hit.get("value") is not None:
                fields[key] = hit
            else:
                cur = dict(fields.get(key) or _field())
                cur["live"] = False
                fields[key] = cur
        fields.update({k: v for k, v in live.items() if v})
        for key, val in list(fields.items()):
            if not isinstance(val, dict):
                continue
            if "live" not in val:
                stamped = dict(val)
                stamped["live"] = stamped.get("status") == "live"
                fields[key] = stamped
        context = dict(load_market_regime_context(path))
        taiex_pct = fields["taiex"]["pct_change"]
        tx_night_pct = (fields.get("tx_night") or {}).get("pct_change")
        sox_pct = (fields.get("sox") or {}).get("pct_change")
        if taiex_pct is not None:
            context["twii_pct"] = taiex_pct
        if tx_night_pct is not None:
            context["tx_night_pct"] = tx_night_pct
        if sox_pct is not None:
            context["sox_pct"] = sox_pct
        regime = macro_regime(taiex_pct, context)
        dual = {
            "systemic_risk_light": "red" if regime == "risk_off" else (context.get("systemic_risk_light") or "green"),
            "systemic_risk_off": regime == "risk_off",
            "swing_structure_light": context.get("swing_structure_light"),
            "tx_night_pct": context.get("tx_night_pct"),
            "sox_pct": context.get("sox_pct"),
            "futures_oi_neutral": True,
            "futures_oi_note": context.get("futures_oi_note"),
        }
        return {"as_of_ts": now.isoformat(timespec="seconds"), "market_status": clock["tw"], "clock": clock,
                "fields": fields, "missing": [k for k, v in fields.items() if v["status"] == "missing"],
                "macro_regime": regime, "macro_regime_status": "ok" if regime else "missing",
                "macro_regime_basis": {"risk_off_pct": MACRO_RISK_OFF_PCT,
                                       "twii_regime": context.get("twii_regime"),
                                       "us_sox_night_flag": context.get("us_sox_night_flag"),
                                       "tx_night_pct": context.get("tx_night_pct"),
                                       "sox_pct": context.get("sox_pct")},
                "dual_safety_light": dual,
                "tx_regular": fields["tx_day"],
                "tx_night": fields["tx_night"],
                "tx_active_session": _tx_active_session(clock)}

    try:
        payload = dict(_MISC_CACHE.get(("market-overview", path), _OVERVIEW_TTL_S, build))
        payload["fugle_status"] = _public_fugle_status()
        return 200, payload
    except sqlite3.Error:
        return 503, {"error": "db_unavailable", "status": "unavailable"}


def _warm_once(bus, now):
    from intraday_coverage import CORE_SIDS, scanner_top10_from_snapshots

    if not 539 <= now.hour * 60 + now.minute < 815 or not _market_open(bus, now):
        return
    with bus.lock:
        active = [s for s, t in reversed(bus.active.items()) if time.monotonic() - t < 1800]
    latest = _latest_date(bus.path)
    scanned = scanner_top10_from_snapshots(bus.path, bus.day)
    if not scanned:
        saved = _read_scanner_file(bus.path, latest) or {}
        scanned = [r["symbol"] for r in saved.get("candidates", [])[:10]]
    names = dict.fromkeys([*CORE_SIDS, *scanned, *active])
    ids = []
    for s in names:
        market, frozen, *_ = _instrument(bus, s, latest)
        if not frozen and market in ("TWSE", "OTC"):
            ids.append(s)
        if len(ids) == 40:
            break
    if ids and not _batch(bus, ids, now):
        raise RuntimeError("MIS batch empty")


_WARMER = None


def _stream_universe(now=None):
    import fugle_client
    from intraday_coverage import CORE_SIDS, scanner_top10_from_snapshots

    now = now or datetime.now(TAIPEI)
    bus = _bus(now, _db_path())
    latest = _latest_date(bus.path)
    with bus.lock:
        active = [s for s, _ in reversed(bus.active.items())]
        watch = list(bus.watch)
    radar = [*CORE_SIDS, *(scanner_top10_from_snapshots(bus.path, bus.day) or [])]

    def blocked(sid):
        market, frozen, disp, *_ = _instrument(bus, sid, latest)
        return frozen or disp or market not in ("TWSE", "OTC")

    return active, watch, radar, blocked


def _stream_plan(now=None):
    """富果 WS 訂閱序：當前開啟標的 > 自選前排 > 雷達焦點；處置／凍結／指數／興櫃不訂。"""
    import fugle_client

    active, watch, radar, blocked = _stream_universe(now)
    trades_n = len(fugle_client.plan_trades_subscriptions(active, watch, radar, blocked))
    return fugle_client.plan_subscriptions(active, watch, radar, blocked, trades_n=trades_n)


def _stream_trades_plan(now=None):
    import fugle_client

    active, watch, radar, blocked = _stream_universe(now)
    return fugle_client.plan_trades_subscriptions(active, watch, radar, blocked)


def _stream_books_plan(now=None):
    """駐留單股 books：只訂當前 active，逾時／切走即從清單消失（WS 迴圈退訂）。"""
    import fugle_client

    now = now or datetime.now(TAIPEI)
    bus = _bus(now, _db_path())
    latest = _latest_date(bus.path)
    with bus.lock:
        active = [s for s, t in reversed(bus.active.items()) if time.monotonic() - t < BOOKS_ACTIVE_TTL_S]
    out: List[str] = []
    for sid in active:
        market, frozen, disp, *_ = _instrument(bus, sid, latest)
        if frozen or disp or market not in ("TWSE", "OTC"):
            continue
        out.append(sid)
        if len(out) >= fugle_client.WS_SUB_SOFT:
            break
    return out


def _stream_active():
    import fugle_client

    now = datetime.now(TAIPEI)
    clock = fugle_client.market_clock(now)
    return clock["tw"] in ("pre", "open") and _market_open(_bus(now, _db_path()), now)


def start_live_warmer():
    global _WARMER
    if "PYTEST_CURRENT_TEST" in os.environ or os.getenv("WAYNE_TEST_MODE") == "1" or os.getenv("WAYNE_SKIP_POLLING") == "1":
        return
    import fugle_client

    if fugle_client.configured():
        fugle_client.STREAM.start(
            _stream_plan, _stream_active, _stream_trades_plan, books_plan=_stream_books_plan
        )

    def run():
        delay = 60
        while True:
            start = time.monotonic()
            try:
                now = datetime.now(TAIPEI)
                _warm_once(_bus(now, _db_path()), now)
                delay = 60
            except Exception:
                delay = min(900, delay * 2)
                logger.warning("MIS 預熱失敗，%s 秒後重試", delay)
            time.sleep(max(1, delay - (time.monotonic() - start)))

    with _BUS_LOCK:
        if _WARMER is None:
            _WARMER = threading.Thread(target=run, name="tv2-mis", daemon=True)
            _WARMER.start()


def position_size_view(query):
    """GET /api/v2/position-size：純計算，不碰 QuoteBus／DB／外網。"""
    from position_sizer import calculate_position_size

    def first(name, default=None):
        vals = query.get(name) or ([default] if default is not None else [])
        return vals[0] if vals else None

    def need_float(name):
        raw = first(name)
        if raw is None or raw == "":
            raise ValueError(f"{name} is required")
        try:
            return float(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} is invalid") from exc

    def opt_float(name, default):
        raw = first(name)
        if raw is None or raw == "":
            return default
        try:
            return float(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} is invalid") from exc

    def opt_int(name, default):
        raw = first(name)
        if raw is None or raw == "":
            return default
        try:
            return int(float(raw))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} is invalid") from exc

    try:
        row = calculate_position_size(
            need_float("max_loss_twd"), need_float("entry_px"), need_float("defense_px"),
            kind=str(first("kind", "stock") or "stock"),
            fee_discount=opt_float("fee_discount", 1.0),
            min_fee=opt_int("min_fee", 20),
            odd_min_fee=opt_int("odd_min_fee", 1),
        )
    except ValueError as exc:
        return 400, {"ok": False, "error": str(exc)}
    return 200, {"ok": True, **row}


def valuation_view(symbol: str, as_of: str = "", db_path: Optional[str] = None):
    """GET /api/v2/valuation：sqlite mode=ro、persist=False，不寫庫。"""
    from valuation_river import PS_MIN, build_valuation, keep_ps

    sid = "".join(ch for ch in str(symbol or "") if ch.isalnum())[:8].upper()
    if not _SYMBOL_RE.match(sid):
        return 400, {"ok": False, "error": "invalid_symbol"}
    path = db_path or _db_path()
    day = "".join(ch for ch in str(as_of or "") if ch.isdigit())[:8]
    official = None
    in_uv = False
    uv_mark = ""
    try:
        with _read(path, timeout=5.0) as con:
            if not day:
                row = _row(con, "SELECT MAX(date) FROM daily_quotes WHERE stock_id=?", sid)
                day = "".join(ch for ch in str((row or [""])[0] or "") if ch.isdigit())[:8]
            got = _row(
                con,
                "SELECT date, pe, pb, dividend_yield, source FROM daily_valuation "
                "WHERE stock_id=? AND date<=? ORDER BY date DESC LIMIT 1",
                sid,
                day or "99991231",
            )
            if got:
                official = {
                    "date": got[0],
                    "pe": got[1],
                    "pb": got[2],
                    "dividend_yield": got[3],
                    "source": got[4],
                }
            if day:
                pick = _row(
                    con,
                    "SELECT mark FROM undervalue_picks WHERE stock_id=? AND as_of=? LIMIT 1",
                    sid,
                    day,
                )
                if pick:
                    in_uv = True
                    uv_mark = str(pick[0] or "")
        view = build_valuation(path, sid, as_of=day, persist=False)
    except sqlite3.Error:
        return 200, {
            "ok": True,
            "symbol": sid,
            "as_of": day,
            "is_etf": False,
            "loss_making": False,
            "pe": None,
            "ps": None,
            "shown_pe": None,
            "shown_ps": None,
            "official_valuation": None,
            "in_undervalue_picks": False,
        }
    loss = (not view.is_etf) and float(view.ttm_eps or 0) <= 0
    payload = view.to_dict()
    shown_pe = None if (view.is_etf or loss) else payload.get("shown_pe")
    shown_ps = None if (view.is_etf or loss) else payload.get("shown_ps")
    if shown_ps is not None and not keep_ps(shown_ps, floor=PS_MIN):
        shown_ps = None
    payload.update({
        "ok": True,
        "symbol": sid,
        "as_of": view.as_of or day,
        "is_etf": bool(view.is_etf),
        "loss_making": bool(loss),
        "shown_pe": shown_pe,
        "shown_ps": shown_ps,
        "official_valuation": official,
        "in_undervalue_picks": in_uv,
        "undervalue_mark": uv_mark or None,
    })
    if view.is_etf or loss:
        payload["pe"] = None
        payload["ps"] = None
    return 200, payload


def sector_heatmap_view(as_of: str = "", db_path: Optional[str] = None, macro_regime: str = ""):
    """GET /api/v2/sector-heatmap：sqlite mode=ro、persist=False，不寫庫、不發外網。"""
    from sector_flow_ledger import build_sector_heatmap_payload
    from wave_core_guard import load_market_regime_context

    path = db_path or _db_path()
    day = "".join(ch for ch in str(as_of or "") if ch.isdigit())[:8]
    # 參數名不可遮蔽模組函式 macro_regime（雙層安全燈）。
    requested = str(macro_regime or "").strip()
    classify_macro = globals()["macro_regime"]
    if not requested:
        try:
            ctx = load_market_regime_context(path)
            requested = classify_macro(ctx.get("twii_pct"), ctx) or "chop"
        except Exception:
            requested = "chop"
    regime = requested
    try:
        payload = build_sector_heatmap_payload(path, as_of=day or None, macro_regime=regime, persist=False)
    except sqlite3.Error:
        return 200, {
            "ok": False,
            "as_of": day,
            "macro_regime": regime,
            "default_tab": "buildup",
            "source": "on_the_fly_ro",
            "tabs": {k: [] for k in ("buildup", "ignite", "safe_haven", "rotate_out")},
            "all_chains": [],
            "counter_clusters": [],
            "cluster_names": {},
            "note": "db_unavailable",
        }
    payload = dict(payload or {})
    payload["cluster_names"] = _cluster_names(path, payload.get("counter_clusters") or [])
    return 200, payload


def sector_members_view(symbol: str = "", chain: str = "", as_of: str = "", db_path: Optional[str] = None):
    """GET /api/v2/sector-members：sqlite mode=ro、persist=False，不寫庫、不發外網。"""
    from sector_flow_ledger import lookup_sector_members

    sid = "".join(ch for ch in str(symbol or "") if ch.isalnum())[:8]
    query_chain = str(chain or "").strip()
    if not sid and not query_chain:
        return 400, {"ok": False, "error": "need_symbol_or_chain"}
    path = db_path or _db_path()
    day = "".join(ch for ch in str(as_of or "") if ch.isdigit())[:8]
    try:
        payload = lookup_sector_members(
            path, symbol=sid, chain=query_chain, as_of=day or None, persist=False,
        )
    except sqlite3.Error:
        return 200, {
            "ok": False,
            "symbol": sid.upper() if sid else "",
            "sector_canonical": None,
            "heatmap_tab": None,
            "members": [],
            "member_count": 0,
            "note": "db_unavailable",
        }
    return 200, dict(payload or {})


def _cluster_names(db_path: Optional[str], clusters: Sequence[Dict[str, Any]]) -> Dict[str, str]:
    sids: List[str] = []
    for pack in clusters or []:
        for sid in pack.get("symbols") or []:
            text = str(sid or "").strip().upper()
            if text and text not in sids:
                sids.append(text)
    if not db_path or not sids:
        return {}
    try:
        marks = ",".join("?" * len(sids))
        with _read(db_path) as con:
            rows = con.execute(
                f"SELECT stock_id, stock_name FROM stock_universe WHERE upper(stock_id) IN ({marks})",
                sids,
            ).fetchall()
    except sqlite3.Error:
        return {}
    out: Dict[str, str] = {}
    for sid, name in rows or []:
        key = str(sid or "").strip().upper()
        if key:
            out[key] = str(name or "")
    return out


def _header_get(handler, name: str) -> str:
    """真實 HTTP Message 不分大小寫；測試 dict 則掃鍵名。"""
    headers = getattr(handler, "headers", None)
    if headers is None:
        return ""
    want = name.lower()
    try:
        got = headers.get(name)
        if got:
            return str(got).strip()
    except Exception:
        pass
    try:
        for key, val in headers.items():
            if str(key).lower() == want:
                return str(val or "").strip()
    except Exception:
        return ""
    return ""


def _cookie_session_token(handler) -> str:
    try:
        import personal_webauthn as wa
    except Exception:
        return ""
    return wa.parse_session_token_from_cookie(_header_get(handler, "Cookie"))


def _const_secret_eq(left: str, right: str) -> bool:
    a = hashlib.sha256(str(left).encode("utf-8")).digest()
    b = hashlib.sha256(str(right).encode("utf-8")).digest()
    return hmac.compare_digest(a, b)


def _ops_user_secret_map() -> list:
    raw = str(os.getenv("WAYNE_OPS_USER_SECRETS") or "").strip()
    if not raw:
        return []
    out = []
    for part in raw.split(","):
        chunk = part.strip()
        if ":" not in chunk:
            continue
        uid, secret = chunk.split(":", 1)
        uid = uid.strip()
        secret = secret.strip()
        if uid and secret:
            out.append((uid, secret))
    return out


def _match_ops_user_secret(handler) -> Optional[str]:
    got = _header_get(handler, "X-Wayne-Ops-Secret")
    if not got:
        return None
    matched = None
    for uid, secret in _ops_user_secret_map():
        if _const_secret_eq(got, secret):
            matched = uid
    return matched


def _ops_authorized(handler) -> bool:
    """fail-closed：有效密鑰標頭或有效 Session Cookie 才過；絕不印出密鑰明文。"""
    if _match_ops_user_secret(handler):
        return True
    secret = (os.getenv("WAYNE_OPS_SECRET") or "").strip()
    got = _header_get(handler, "X-Wayne-Ops-Secret")
    if secret and got:
        try:
            if hmac.compare_digest(got, secret):
                return True
        except Exception:
            pass
    token = _cookie_session_token(handler)
    if not token:
        return False
    try:
        import personal_webauthn as wa

        return bool(wa.verify_session_token(_db_path(), token))
    except Exception:
        return False


def _personal_user_id(handler) -> str:
    from personal_ledger import normalize_user_id

    mapped = _match_ops_user_secret(handler)
    if mapped:
        return normalize_user_id(mapped)
    secret = (os.getenv("WAYNE_OPS_SECRET") or "").strip()
    got = _header_get(handler, "X-Wayne-Ops-Secret")
    if secret and got:
        try:
            if hmac.compare_digest(got, secret):
                return normalize_user_id(_header_get(handler, "X-Wayne-User-Id"))
        except Exception:
            pass
    return "owner"


def _auth_method(handler) -> Optional[str]:
    if _match_ops_user_secret(handler):
        return "secret"
    secret = (os.getenv("WAYNE_OPS_SECRET") or "").strip()
    got = _header_get(handler, "X-Wayne-Ops-Secret")
    if secret and got:
        try:
            if hmac.compare_digest(got, secret):
                return "secret"
        except Exception:
            pass
    token = _cookie_session_token(handler)
    if token:
        try:
            import personal_webauthn as wa

            if wa.verify_session_token(_db_path(), token):
                return "session"
        except Exception:
            return None
    return None


def _json_body(handler) -> Optional[Dict[str, Any]]:
    try:
        length = int(_header_get(handler, "Content-Length") or 0)
    except (TypeError, ValueError):
        length = 0
    if length <= 0:
        return {}
    rfile = getattr(handler, "rfile", None)
    if rfile is None:
        return {}
    raw = rfile.read(min(length, 1_000_000))
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _request_method(handler) -> str:
    return str(getattr(handler, "command", None) or "GET").upper()


def handle_personal_request(handler, route: str) -> bool:
    """個人持股／自選全套。未匹配回 False；匹配後已送 JSON。"""
    if not route.startswith("/api/v2/personal/"):
        return False
    if not _ops_authorized(handler):
        _send_json(handler, 401, {"ok": False, "error": "unauthorized"}, "no-store")
        return True
    method = _request_method(handler)
    path = _db_path()
    uid = _personal_user_id(handler)
    from personal_ledger import (
        create_holding,
        delete_holding,
        delete_watchlist_note,
        export_personal_bundle,
        list_holdings_bundle,
        list_watchlist_notes,
        update_holding,
        upsert_watchlist_note,
    )

    hold_m = re.fullmatch(r"/api/v2/personal/holdings(?:/(\d+))?", route)
    watch_m = re.fullmatch(r"/api/v2/personal/watchlist(?:/([0-9A-Za-z]{2,8}))?", route)
    try:
        if route == "/api/v2/personal/export" and method == "GET":
            _send_json(handler, 200, export_personal_bundle(path, user_id=uid), "no-store")
            return True
        if route == "/api/v2/personal/categories":
            return _handle_personal_categories(handler, path, uid, method)
        if route == "/api/v2/personal/backups" and method == "GET":
            return _handle_personal_backups(handler, path)
        if route == "/api/v2/personal/restore" and method == "POST":
            return _handle_personal_restore(handler, path, uid)
        if hold_m:
            hid = hold_m.group(1)
            if method == "GET" and hid is None:
                _send_json(handler, 200, list_holdings_bundle(path, user_id=uid), "no-store")
                return True
            if method == "DELETE" and hid is not None:
                ok = delete_holding(path, hid, user_id=uid)
                _send_json(handler, 200 if ok else 404, {"ok": ok, "id": int(hid), "user_id": uid}, "no-store")
                return True
            if method in {"POST", "PUT"} and hid is None:
                body = _json_body(handler)
                if body is None:
                    _send_json(handler, 400, {"ok": False, "error": "bad_json"}, "no-store")
                    return True
                if body.get("id") is not None:
                    row = update_holding(path, body, user_id=uid)
                    if row is None:
                        _send_json(handler, 404, {"ok": False, "error": "not_found"}, "no-store")
                    else:
                        _send_json(handler, 200, {"ok": True, "holding": row, "user_id": uid}, "no-store")
                    return True
                row = create_holding(path, body, user_id=uid)
                _send_json(handler, 200, {"ok": True, "holding": row, "user_id": uid}, "no-store")
                return True
        if watch_m:
            sid = watch_m.group(1)
            if method == "GET" and sid is None:
                _send_json(handler, 200, {"notes": list_watchlist_notes(path, user_id=uid), "user_id": uid}, "no-store")
                return True
            if method == "DELETE" and sid is not None:
                ok = delete_watchlist_note(path, sid, user_id=uid)
                _send_json(handler, 200 if ok else 404, {"ok": ok, "symbol": sid.upper(), "user_id": uid}, "no-store")
                return True
            if method in {"POST", "PUT"} and sid is None:
                body = _json_body(handler)
                if body is None:
                    _send_json(handler, 400, {"ok": False, "error": "bad_json"}, "no-store")
                    return True
                row = upsert_watchlist_note(path, body, user_id=uid)
                _send_json(handler, 200, {"ok": True, "note": row, "user_id": uid}, "no-store")
                return True
        _send_json(handler, 404, {"ok": False, "error": "not_found"}, "no-store")
        return True
    except ValueError as exc:
        _send_json(handler, 400, {"ok": False, "error": str(exc)}, "no-store")
        return True
    except sqlite3.Error:
        _send_json(handler, 503, {"ok": False, "error": "db_unavailable"}, "no-store")
        return True


def _personal_rw(db_path: str) -> sqlite3.Connection:
    from personal_ledger import _ensure_write_schema, _rw

    _ensure_write_schema(db_path)
    return _rw(db_path)


def _handle_personal_categories(handler, path: str, uid: str, method: str) -> bool:
    from personal_ledger import (
        create_watchlist_category,
        delete_watchlist_category,
        list_watchlist_categories,
        rename_watchlist_category,
    )

    if method == "GET":
        con = _personal_rw(path)
        try:
            rows = list_watchlist_categories(con, user_id=uid)
        finally:
            con.close()
        _send_json(handler, 200, {"ok": True, "categories": rows, "user_id": uid}, "no-store")
        return True
    body = _json_body(handler)
    if body is None:
        _send_json(handler, 400, {"ok": False, "error": "bad_json"}, "no-store")
        return True
    con = _personal_rw(path)
    try:
        if method == "POST":
            row = create_watchlist_category(
                con,
                body.get("name"),
                user_id=uid,
                color=str(body.get("color") or ""),
                sort_order=int(body.get("sort_order") or 0),
            )
            con.commit()
            _send_json(handler, 200, {"ok": True, "category": row, "user_id": uid}, "no-store")
            return True
        if method in {"PUT", "PATCH"}:
            row = rename_watchlist_category(
                con,
                body.get("old_name") or body.get("name"),
                body.get("new_name") or body.get("name"),
                user_id=uid,
                color=body.get("color"),
                sort_order=body.get("sort_order"),
            )
            con.commit()
            _send_json(handler, 200, {"ok": True, "category": row, "user_id": uid}, "no-store")
            return True
        if method == "DELETE":
            ok = delete_watchlist_category(con, body.get("name"), user_id=uid)
            con.commit()
            _send_json(handler, 200 if ok else 404, {"ok": ok, "user_id": uid}, "no-store")
            return True
    except ValueError as exc:
        con.rollback()
        _send_json(handler, 400, {"ok": False, "error": str(exc)}, "no-store")
        return True
    except sqlite3.Error:
        con.rollback()
        _send_json(handler, 503, {"ok": False, "error": "db_unavailable"}, "no-store")
        return True
    finally:
        con.close()
    _send_json(handler, 405, {"ok": False, "error": "method_not_allowed"}, "no-store")
    return True


def _handle_personal_backups(handler, path: str) -> bool:
    import personal_backup as pb

    folder = str(Path(path).resolve().parent / "personal_backups")
    items = pb.list_encrypted_personal_backups(folder)
    _send_json(handler, 200, {"ok": True, "backups": items}, "no-store")
    return True


def _handle_personal_restore(handler, path: str, uid: str) -> bool:
    import base64
    import personal_backup as pb

    body = _json_body(handler)
    if body is None:
        _send_json(handler, 400, {"ok": False, "error": "bad_json"}, "no-store")
        return True
    if body.get("confirm") is not True:
        _send_json(handler, 400, {"ok": False, "error": "confirm_required"}, "no-store")
        return True
    passphrase = str(body.get("passphrase") or "").strip()
    filename = str(body.get("filename") or "").strip()
    payload_b64 = str(body.get("payload_b64") or "").strip()
    folder = str(Path(path).resolve().parent / "personal_backups")
    try:
        if filename and payload_b64:
            _send_json(handler, 400, {"ok": False, "error": "ambiguous_source"}, "no-store")
            return True
        if filename:
            secret = passphrase or pb.resolve_backup_key() or ""
            if not secret:
                _send_json(handler, 400, {"ok": False, "error": "missing_key"}, "no-store")
                return True
            out = pb.restore_personal_backup_file(
                path, filename, secret, user_id=uid, allowed_dir=folder
            )
        elif payload_b64:
            if not passphrase:
                _send_json(handler, 400, {"ok": False, "error": "missing_key"}, "no-store")
                return True
            blob = base64.b64decode(payload_b64, validate=True)
            out = pb.restore_personal_backup_bytes(path, blob, passphrase, user_id=uid)
        else:
            _send_json(handler, 400, {"ok": False, "error": "missing_source"}, "no-store")
            return True
    except ValueError as exc:
        err = str(exc)
        code = 403 if err == "bad_key" else 400
        _send_json(handler, code, {"ok": False, "error": err}, "no-store")
        return True
    except Exception:
        _send_json(handler, 400, {"ok": False, "error": "restore_failed"}, "no-store")
        return True
    _send_json(
        handler,
        200,
        {
            "ok": True,
            "user_id": uid,
            "restored": out.get("restored") or {},
            "verify": out.get("verify") or {},
        },
        "no-store",
    )
    return True


def handle_auth_request(handler, route: str) -> bool:
    """Face ID／Passkey 與 Session。未匹配回 False；匹配後已送 JSON。"""
    if not route.startswith("/api/v2/auth/"):
        return False
    import personal_webauthn as wa

    method = _request_method(handler)
    path = _db_path()

    def _unauth():
        _send_json(handler, 401, {"ok": False, "error": "unauthorized"}, "no-store")
        return True

    try:
        if route == "/api/v2/auth/webauthn/register/begin":
            if method != "POST":
                _send_json(handler, 405, {"ok": False, "error": "method_not_allowed"}, "no-store")
                return True
            if not _ops_authorized(handler):
                return _unauth()
            _send_json(handler, 200, wa.begin_register(path), "no-store")
            return True
        if route == "/api/v2/auth/webauthn/register/finish":
            if method != "POST":
                _send_json(handler, 405, {"ok": False, "error": "method_not_allowed"}, "no-store")
                return True
            if not _ops_authorized(handler):
                return _unauth()
            body = _json_body(handler)
            if body is None:
                _send_json(handler, 400, {"ok": False, "error": "bad_json"}, "no-store")
                return True
            out = wa.finish_register(path, body)
            code = 200 if out.get("ok") else (400 if out.get("error") == "challenge_invalid" else 400)
            _send_json(handler, code, out, "no-store")
            return True
        if route == "/api/v2/auth/webauthn/login/begin":
            if method != "POST":
                _send_json(handler, 405, {"ok": False, "error": "method_not_allowed"}, "no-store")
                return True
            out = wa.begin_login(path)
            if not out.get("ok") and out.get("error") == "no_credentials":
                _send_json(handler, 404, out, "no-store")
                return True
            _send_json(handler, 200 if out.get("ok") else 400, out, "no-store")
            return True
        if route == "/api/v2/auth/webauthn/login/finish":
            if method != "POST":
                _send_json(handler, 405, {"ok": False, "error": "method_not_allowed"}, "no-store")
                return True
            body = _json_body(handler)
            if body is None:
                _send_json(handler, 400, {"ok": False, "error": "bad_json"}, "no-store")
                return True
            out = wa.finish_login(path, body)
            if out.get("ok"):
                cookie = str(out.pop("set_cookie", "") or "")
                out.pop("token", None)
                extra = [("Set-Cookie", cookie)] if cookie else None
                _send_json(handler, 200, out, "no-store", extra_headers=extra)
                return True
            err = str(out.get("error") or "auth_failed")
            code = 400 if err == "challenge_invalid" else 401
            _send_json(handler, code, {"ok": False, "error": err}, "no-store")
            return True
        if route == "/api/v2/auth/logout":
            if method != "POST":
                _send_json(handler, 405, {"ok": False, "error": "method_not_allowed"}, "no-store")
                return True
            wa.revoke_session_token(path, _cookie_session_token(handler))
            _send_json(
                handler,
                200,
                {"ok": True},
                "no-store",
                extra_headers=[("Set-Cookie", wa.clear_session_cookie_header())],
            )
            return True
        if route == "/api/v2/auth/session":
            if method != "GET":
                _send_json(handler, 405, {"ok": False, "error": "method_not_allowed"}, "no-store")
                return True
            method_name = _auth_method(handler)
            user_id = _personal_user_id(handler) if method_name else None
            _send_json(
                handler,
                200,
                {
                    "ok": True,
                    "authenticated": bool(method_name),
                    "has_credentials": wa.has_registered_credentials(path),
                    "auth_method": method_name,
                    "user_id": user_id,
                },
                "no-store",
            )
            return True
        _send_json(handler, 404, {"ok": False, "error": "not_found"}, "no-store")
        return True
    except sqlite3.Error:
        _send_json(handler, 503, {"ok": False, "error": "db_unavailable"}, "no-store")
        return True
    except Exception:
        logger.exception("auth request failed")
        _send_json(handler, 500, {"ok": False, "error": "auth_failed"}, "no-store")
        return True


def handle_live_request(handler, route):
    from urllib.parse import parse_qs, urlparse

    params = parse_qs(urlparse(handler.path).query)
    try:
        if route.endswith("/live-tick"):
            code, data = live_tick_view(params.get("symbol", [""])[0], params.get("include_intraday") == ["1"])
        else:
            code, data = watchlist_quotes_view(params.get("symbols", [""])[0])
    except sqlite3.Error:
        code, data = 503, {"live_status": "unavailable"}
    _send_json(handler, code, data, "no-store")


# ---------------------------------------------------------------------------
# HTTP：掛在既有 BaseHTTPRequestHandler 上
# ---------------------------------------------------------------------------
def page_html(symbol: str = "") -> str:
    safe = "".join(ch for ch in str(symbol or "") if ch.isalnum())[:8].upper()
    raw = (STATIC_DIR / "terminal_v2.html").read_text(encoding="utf-8")
    return raw.replace("__SID__", safe)


def _send(
    handler: Any,
    code: int,
    body: bytes,
    content_type: str,
    cache: str,
    extra_headers: Optional[Sequence[Tuple[str, str]]] = None,
) -> None:
    accept = str(handler.headers.get("Accept-Encoding") or "") if getattr(handler, "headers", None) else ""
    gz = "gzip" in accept and len(body) > 2048
    if gz:
        body = gzip.compress(body, compresslevel=5)
    handler.send_response(code)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", cache)
    handler.send_header("X-Robots-Tag", "noindex, nofollow")
    handler.send_header("X-Content-Type-Options", "nosniff")
    if gz:
        handler.send_header("Content-Encoding", "gzip")
        handler.send_header("Vary", "Accept-Encoding")
    for key, value in extra_headers or ():
        if key and value is not None:
            handler.send_header(str(key), str(value))
    handler.end_headers()
    try:
        handler.wfile.write(body)
    except BrokenPipeError:
        pass


def _send_json(
    handler: Any,
    code: int,
    payload: Dict[str, Any],
    cache: str,
    extra_headers: Optional[Sequence[Tuple[str, str]]] = None,
) -> None:
    body = json.dumps(
        _publicize_chart_payload(payload) if isinstance(payload, dict) else payload,
        ensure_ascii=False, default=str, separators=(",", ":"),
    ).encode("utf-8")
    _send(
        handler,
        code,
        body,
        "application/json; charset=utf-8",
        cache if code == 200 else "no-store",
        extra_headers=extra_headers,
    )


def _watch_index_live_quote(bus, sid: str, now: datetime, deadline: float) -> Optional[Dict[str, Any]]:
    """盤中／盤後融合前自選 TWII／TXF1／TWC00 與大盤頁同一即時口。"""
    canon = _canonical_sid(sid)
    if canon in {"TX"}:
        field = _live_tx(False, deadline)
    elif canon in {"OTC"}:
        field = _live_index(bus, "OTC", now, deadline)
    else:
        field = _live_index(bus, "TWII", now, deadline)
    px = _num((field or {}).get("value"))
    if px is None:
        return None
    stamp = str((field or {}).get("update_time") or now.strftime("%H:%M:%S"))
    return {
        "close": px,
        "pct_change": (field or {}).get("pct_change"),
        "change": (field or {}).get("change"),
        "price_source": (field or {}).get("source"),
        "update_time": stamp,
        "feed": (field or {}).get("source"),
    }


def orderbook_view(symbol: str, *, db_path: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
    sid = str(symbol or "").strip().upper()
    if not _SYMBOL_RE.fullmatch(sid):
        return 400, {"error": "bad_symbol"}
    import fugle_client

    try:
        fugle_client.STREAM.wake_resub()
    except Exception:
        pass
    ws = fugle_client.STREAM.latest_books(sid)
    books = ws if _usable_books(ws) else None
    if books is None:
        hit, cached = _BOOKS_REST.peek(sid, BOOKS_REST_TTL_S)
        rest_books = cached if hit and _usable_books(cached) else None
        if rest_books is None:
            try:
                rest_books = fugle_client.intraday_books(sid)
            except Exception:
                rest_books = None
            if _usable_books(rest_books):
                _BOOKS_REST.put(sid, rest_books)
        books = rest_books if _usable_books(rest_books) else None
        if books is None:
            held, old = _BOOKS_REST._peek_last_ok(sid)
            books = old if held and _usable_books(old) else None
    volumes = fugle_client.intraday_volumes(sid)
    return 200, {
        "symbol": sid,
        "orderbook": books,
        "volumes_poc": None if not volumes else {
            "price": volumes.get("poc_price"),
            "volume": volumes.get("poc_volume"),
            "source": volumes.get("source"),
        },
        "volumes": volumes,
    }


def daily_brief_view(*, phase: Optional[str] = None, db_path: Optional[str] = None,
                     now: Optional[datetime] = None) -> Tuple[int, Dict[str, Any]]:
    from intraday_alerts import assemble_daily_brief, evaluate_alerts

    clock = now or datetime.now(TAIPEI)
    hm = clock.hour * 60 + clock.minute
    stamp = phase or ("pre" if hm < 540 else "post" if hm >= 810 else "open")
    path = db_path or _db_path()
    day = _ymd(clock.strftime("%Y%m%d"))
    alerts: List[Dict[str, Any]] = []
    watches: List[Dict[str, Any]] = []
    try:
        code, scan = scanner_view(day, db_path=path)
        if code == 200:
            for rows in (scan.get("tabs") or {}).values():
                for row in rows or []:
                    alerts.extend(evaluate_alerts(row, now_hm=hm))
                    watches.append(row)
    except Exception:
        logger.exception("terminal-v2 簡報選股讀取失敗")
    lamp = None
    try:
        _ov_code, overview = market_overview_view()
        lamp = (overview or {}).get("dual_lamp") or (overview or {}).get("regime")
    except Exception:
        lamp = None
    brief = assemble_daily_brief(
        phase=stamp, dual_lamp=lamp if isinstance(lamp, dict) else {"regime": lamp},
        heatmap_leaders=_heatmap_leaders_brief(path, day),
        watch_defense=watches[:12], alerts=alerts[:20],
    )
    brief["fugle_status"] = _public_fugle_status()
    return 200, brief


def handle_request(handler: Any, route: str) -> None:
    from urllib.parse import parse_qs, urlparse

    if handle_auth_request(handler, route):
        return
    if handle_personal_request(handler, route):
        return
    if route == "/api/v2/symbols":
        return handle_symbols(handler)
    if route == "/api/v2/symbol-search":
        q = parse_qs(urlparse(handler.path).query)
        return handle_symbol_search(handler, (q.get("q") or [""])[0])
    if route in ("/api/v2/live-tick", "/api/v2/watchlist-quotes"):
        return handle_live_request(handler, route)
    if route == "/api/v2/market-overview":
        code, payload = market_overview_view()
        _send_json(handler, code, payload, "no-store")
        return
    query = parse_qs(urlparse(handler.path).query)
    first = lambda name, default="": (query.get(name) or [default])[0]  # noqa: E731
    if route == "/api/v2/chart-payload":
        want_hist = str(first("include_history") or "").strip().lower() in ("1", "true", "yes")
        code, payload = chart_payload_view(
            first("symbol"), first("tf", "60m"), first("mode", "auto"),
            as_of=first("as_of") or None, include_history=want_hist,
        )
        cache = "public, max-age=300" if payload.get("quote_mode") == "close_fixed" else "public, max-age=15"
        if _chart_response_partial(payload, first("as_of")):
            cache = "no-store"
        _send_json(handler, code, payload, cache)
        return
    if route == "/api/v2/scanner":
        code, payload = scanner_view(first("as_of") or None)
        _send_json(handler, code, payload, "public, max-age=60" if payload.get("status") == "ready" else "no-store")
        return
    if route == "/api/v2/orderbook":
        code, payload = orderbook_view(first("symbol"))
        _send_json(handler, code, payload, "no-store")
        return
    if route == "/api/v2/daily-brief":
        code, payload = daily_brief_view(phase=first("phase") or None)
        _send_json(handler, code, payload, "no-store")
        return
    if route == "/api/v2/position-size":
        code, payload = position_size_view(query)
        _send_json(handler, code, payload, "no-store")
        return
    if route == "/api/v2/valuation":
        code, payload = valuation_view(first("symbol"), first("as_of") or "", _db_path())
        _send_json(handler, code, payload, "no-store")
        return
    if route == "/api/v2/sector-heatmap":
        code, payload = sector_heatmap_view(first("as_of") or "", _db_path())
        _send_json(handler, code, payload, "no-store")
        return
    if route == "/api/v2/sector-members":
        code, payload = sector_members_view(
            first("symbol") or "", first("chain") or "", first("as_of") or "", _db_path(),
        )
        _send_json(handler, code, payload, "no-store")
        return
    if route.startswith("/terminal-v2/static/"):
        name = route[len("/terminal-v2/static/"):]
        if name not in STATIC_FILES:
            _send_json(handler, 404, {"error": "not_found"}, "no-store")
            return
        _send(handler, 200, (STATIC_DIR / name).read_bytes(), STATIC_FILES[name], "no-cache")
        return
    if route in ("/terminal-v2", "/terminal-v2/") or route.startswith("/terminal-v2/"):
        tail = route[len("/terminal-v2"):].strip("/")
        if tail and not _SYMBOL_RE.match(tail):
            _send_json(handler, 404, {"error": "not_found"}, "no-store")
            return
        _send(handler, 200, page_html(tail).encode("utf-8"), "text/html; charset=utf-8", "no-cache")
        return
    _send_json(handler, 404, {"error": "not_found"}, "no-store")
