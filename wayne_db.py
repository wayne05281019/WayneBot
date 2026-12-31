"""
WayneBot 台股量化交易系統 - Phase 1：資料庫底層與資料結構模組
模組名稱：wayne_db.py
說明：
1. 採用 SQLite3 + threading.Lock() 保證多執行緒安全。
2. 強制開啟 WAL 模式 (PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;) 支援高併發讀寫。
3. 實作 get_db_connection() 上下文管理器，自動處理交易 commit 與例外 rollback。
4. 提供 5 張核心資料表建立與完整 CRUD 介面。
5. 預留 stock_map.json 快取載入與記憶體注入介面。
"""

import os
import json
import re
import sqlite3
import threading
import time
import traceback
import unicodedata
from datetime import datetime
from contextlib import contextmanager
from typing import NamedTuple, Optional, Dict, Any, List, Union, Tuple


def _is_transient_db_lock(exc: BaseException) -> bool:
    msg = str(exc or "").lower()
    return "database is locked" in msg or "database is busy" in msg

_CODE_THEN_NAME_RE = re.compile(
    r"^(?P<code>\d{3,6}[A-Za-z]?)[\s\u3000]*(?P<name>[\u4e00-\u9fff].+)$",
    re.I,
)
_NAME_THEN_CODE_RE = re.compile(
    r"^(?P<name>[\u4e00-\u9fff].+?)[\s\u3000]*(?P<code>\d{3,6}[A-Za-z]?)$",
    re.I,
)


def listing_zh(market: str | dict | None) -> str:
    """市場碼 → 上市／上櫃／興櫃。沒對上就空字串，不要猜。"""
    if isinstance(market, dict):
        market = (
            (market or {}).get("market")
            or (market or {}).get("market_type")
            or (market or {}).get("universe")
            or ""
        )
    m = str(market or "").strip().upper()
    if m in ("EM", "EMERGING", "ESB", "興櫃"):
        return "興櫃"
    if m in ("TWO", "TPEX", "OTC", "ROCO", "上櫃"):
        return "上櫃"
    if m in ("TW", "TWSE", "TSE", "上市"):
        return "上市"
    return ""


def listing_is_emerging(hit: dict | None) -> bool:
    mkt = str((hit or {}).get("market") or "").strip().upper()
    return mkt in ("EM", "EMERGING", "興櫃") or listing_zh(hit) == "興櫃"


def payload_is_emerging(item: dict | None) -> bool:
    """海選／LINE／查股 payload：興櫃沒有三大法人，不要印 +0。"""
    if listing_is_emerging(item):
        return True
    raw = item or {}
    for key in ("universe", "market_type", "market"):
        mkt = str(raw.get(key) or "").strip().upper()
        if mkt in ("EM", "EMERGING", "興櫃"):
            return True
    return str(raw.get("quote_source") or "").strip() == "emerging_quotes"


def split_lookup_code_name(query: str) -> tuple[str, str]:
    """「2330台積電／00631L元大正2／２３３０」拆成代號；其餘當名稱。"""
    from universe import canonical_lookup_ticker, is_lookup_ticker

    q = unicodedata.normalize("NFKC", (query or "").strip())
    tick = canonical_lookup_ticker(q)
    if tick:
        return tick, ""
    m = _CODE_THEN_NAME_RE.match(q) or _NAME_THEN_CODE_RE.match(q)
    if m:
        raw = (m.group("code") or "").strip()
        tick = canonical_lookup_ticker(raw) or (raw.upper() if is_lookup_ticker(raw) else raw)
        return tick, (m.group("name") or "").strip()
    return "", q


class SellResult(NamedTuple):
    message: str
    ok: bool = False
    stock_code: str = ""
    stock_name: str = ""
    lots: float = 0.0
    price: float = 0.0
    cost_price: float = 0.0
    realized_pnl: float = 0.0
    pnl_pct: float = 0.0

# ==============================================================================
# 全域變數與線程鎖配置
# ==============================================================================
DEFAULT_DB_PATH: str = (
    os.getenv("WAYNE_DB_PATH") or os.getenv("DB_PATH") or "data/wayne_market.db"
)
DB_LOCK: threading.Lock = threading.Lock()
_SCHEMA_READY: set = set()
_SCHEMA_READY_LOCK: threading.Lock = threading.Lock()

# 靜態股票對照表記憶體快取與保護鎖
_STOCK_MAP_CACHE: Dict[str, Any] = {}
_STOCK_MAP_LOCK: threading.Lock = threading.Lock()


# ==============================================================================
# 連線上下文管理器 (Context Manager)
# ==============================================================================
@contextmanager
def get_db_connection(db_path: str = DEFAULT_DB_PATH, write: bool = True):
    """
    資料庫連線上下文管理器 (Context Manager)
    - 寫入才拿全域線程鎖；純讀走 WAL 並行，避免查股名卡住海選
    - 開啟 WAL 模式與 NORMAL 同步模式
    - 寫入正常結束時自動 commit，發生例外時自動 rollback
    """
    if write:
        DB_LOCK.acquire()
    conn = None
    try:
        conn = sqlite3.connect(
            db_path,
            timeout=30.0,
            detect_types=sqlite3.PARSE_DECLTYPES | sqlite3.PARSE_COLNAMES
        )
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA busy_timeout=5000;")
        cursor.close()
        try:
            yield conn
            if write:
                conn.commit()
        except Exception as e:
            if write:
                conn.rollback()
            try:
                err_cursor = conn.cursor()
                err_cursor.execute(
                    """
                    INSERT INTO system_logs (module_name, error_message, stack_trace, created_at)
                    VALUES (?, ?, ?, ?);
                    """,
                    ("wayne_db.context_manager", str(e), traceback.format_exc(), datetime.now().isoformat())
                )
                conn.commit()
            except Exception:
                pass
            raise e
    finally:
        if conn is not None:
            conn.close()
        if write:
            DB_LOCK.release()


# ==============================================================================
# 資料庫初始化函式
# ==============================================================================
def init_database(db_path: str = DEFAULT_DB_PATH) -> None:
    """
    初始化資料庫，自動建立 5 張核心資料表與對應索引
    1. user_states: 使用者對話與狀態表
    2. cached_data: 結構化分析內容與章節快取表
    3. system_logs: 模組例外與系統日誌表
    4. simulated_positions: AI 模擬持倉表
    5. trade_history: 覆盤交易歷史表
    """
    schema_statements = [
        # 1. user_states 表
        """
        CREATE TABLE IF NOT EXISTS user_states (
            user_id TEXT NOT NULL,
            platform TEXT NOT NULL,
            state TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (user_id, platform)
        );
        """,
        # 2. cached_data 表
        """
        CREATE TABLE IF NOT EXISTS cached_data (
            chapter_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            is_valid INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );
        """,
        # 3. system_logs 表
        """
        CREATE TABLE IF NOT EXISTS system_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            module_name TEXT NOT NULL,
            error_message TEXT NOT NULL,
            stack_trace TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """,
        # 4. simulated_positions 表 (AI 模擬持倉)
        """
        CREATE TABLE IF NOT EXISTS simulated_positions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_id TEXT NOT NULL,
            entry_date TEXT NOT NULL,
            buy_price REAL NOT NULL,
            quantity INTEGER NOT NULL,
            strategy_factor TEXT NOT NULL,
            stop_loss_price REAL NOT NULL,
            take_profit_price REAL NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('holding', 'closed')) DEFAULT 'holding',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """,
        # 5. trade_history 表 (覆盤交易表)
        """
        CREATE TABLE IF NOT EXISTS trade_history (
            trade_id INTEGER PRIMARY KEY AUTOINCREMENT,
            stock_id TEXT NOT NULL,
            buy_date TEXT NOT NULL,
            sell_date TEXT NOT NULL,
            buy_price REAL NOT NULL,
            sell_price REAL NOT NULL,
            return_rate REAL NOT NULL,
            exit_reason TEXT NOT NULL,
            review_analysis TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    ]
    
    with get_db_connection(db_path) as conn:
        cursor = conn.cursor()
        for stmt in schema_statements:
            cursor.execute(stmt)
        
        # 建立常用查詢索引
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_positions_stock_status ON simulated_positions(stock_id, status);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_trade_stock ON trade_history(stock_id);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_cached_valid ON cached_data(chapter_id, is_valid);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_logs_created ON system_logs(created_at);")


def ensure_core_schema(db_path: str = None) -> None:
    """行情、流水線、母體、使用者持股／觀察清單。同一路徑只跑一次，查詢不再重做 hygiene。"""
    path = db_path or DEFAULT_DB_PATH
    if path in _SCHEMA_READY and os.path.exists(path):
        return
    with _SCHEMA_READY_LOCK:
        if path in _SCHEMA_READY and os.path.exists(path):
            return
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        init_database(path)
        with get_db_connection(path) as conn:
            cur = conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS daily_quotes (
                    date TEXT NOT NULL,
                    stock_id TEXT NOT NULL,
                    stock_name TEXT NOT NULL,
                    market TEXT NOT NULL,
                    open REAL NOT NULL,
                    high REAL NOT NULL,
                    low REAL NOT NULL,
                    close REAL NOT NULL,
                    volume INTEGER NOT NULL,
                    turnover_k REAL NOT NULL,
                    pct_change REAL NOT NULL,
                    avg_price REAL NOT NULL,
                    foreign_net INTEGER DEFAULT 0,
                    trust_net INTEGER DEFAULT 0,
                    dealer_net INTEGER DEFAULT 0,
                    PRIMARY KEY (date, stock_id)
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_stock_date ON daily_quotes(stock_id, date);")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_date ON daily_quotes(date);")
            # 溯源：index_daily 與 ex_rights 早就有 source，日K 這張核心表反而沒有，
            # 出現可疑數字時查不出是哪個來源、哪一輪寫進來的。
            cols = {r[1] for r in cur.execute("PRAGMA table_info(daily_quotes)")}
            for name, spec in (
                ("source", "TEXT DEFAULT ''"),
                ("fetched_at", "TEXT DEFAULT ''"),
            ):
                if name not in cols:
                    cur.execute(f"ALTER TABLE daily_quotes ADD COLUMN {name} {spec}")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS pipeline_runs (
                    run_date TEXT PRIMARY KEY,
                    finished_at TEXT,
                    status TEXT,
                    notes TEXT
                );
                """
            )
            # Telegram 白名單寄出回執（與 pipeline_runs success 並列；蓋戳失敗仍防重寄）
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS pipeline_deliveries (
                    run_date TEXT PRIMARY KEY,
                    delivered_at TEXT NOT NULL,
                    kind TEXT DEFAULT '',
                    n_ok INTEGER DEFAULT 0,
                    notes TEXT DEFAULT ''
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS stock_universe (
                    stock_id TEXT PRIMARY KEY,
                    stock_name TEXT NOT NULL,
                    market_type TEXT NOT NULL,
                    asset_type TEXT NOT NULL,
                    industry TEXT DEFAULT '',
                    is_active INTEGER DEFAULT 1,
                    updated_at TEXT NOT NULL
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS daily_sector_flow (
                    date TEXT NOT NULL,
                    industry TEXT NOT NULL,
                    stock_n INTEGER DEFAULT 0,
                    volume INTEGER DEFAULT 0,
                    turnover_k REAL DEFAULT 0,
                    foreign_net INTEGER DEFAULT 0,
                    trust_net INTEGER DEFAULT 0,
                    dealer_net INTEGER DEFAULT 0,
                    three_net INTEGER DEFAULT 0,
                    prev_three_net INTEGER DEFAULT 0,
                    three_delta INTEGER DEFAULT 0,
                    avg_pct REAL DEFAULT 0,
                    top_buy_id TEXT DEFAULT '',
                    top_buy_name TEXT DEFAULT '',
                    top_buy_three INTEGER DEFAULT 0,
                    top_sell_id TEXT DEFAULT '',
                    top_sell_name TEXT DEFAULT '',
                    top_sell_three INTEGER DEFAULT 0,
                    PRIMARY KEY (date, industry)
                );
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_sector_flow_date ON daily_sector_flow(date);")
            try:
                from emerging_quotes import ensure_emerging_table

                ensure_emerging_table(path)
            except Exception:
                pass
            cols = {r[1] for r in cur.execute("PRAGMA table_info(daily_sector_flow)")}
            for name, spec in (
                ("top_sell_id", "TEXT DEFAULT ''"),
                ("top_sell_name", "TEXT DEFAULT ''"),
                ("top_sell_three", "INTEGER DEFAULT 0"),
            ):
                if name not in cols:
                    cur.execute(f"ALTER TABLE daily_sector_flow ADD COLUMN {name} {spec}")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_watchlist (
                    user_id TEXT NOT NULL,
                    stock_code TEXT NOT NULL,
                    stock_name TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, stock_code)
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_holdings (
                    user_id TEXT NOT NULL,
                    stock_code TEXT NOT NULL,
                    stock_name TEXT DEFAULT '',
                    shares REAL NOT NULL,
                    cost_price REAL NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, stock_code)
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS tg_users (
                    user_id TEXT PRIMARY KEY,
                    display_name TEXT DEFAULT '',
                    first_seen TEXT NOT NULL,
                    last_seen TEXT NOT NULL
                );
                """
            )
        # 建表步驟多數會自己開連線；必須在外層寫入連線／DB_LOCK 釋放後再跑，
        # 否則 quote_hygiene 這類 bulk UPDATE 會撞上「database is locked」並永遠卡在 schema_errors。
        _run_schema_steps(path)
        _SCHEMA_READY.add(path)


def _schema_steps():
    """各模組自己的建表。原本每一項都包在 except Exception: pass 裡，
    失敗完全無聲，之後才以奇怪的查詢錯誤浮現。"""

    def _index_daily(path):
        from taiwan_market import ensure_index_daily_table

        ensure_index_daily_table(path)

    def _fundamentals(path):
        from fundamentals import ensure_fundamentals_tables

        ensure_fundamentals_tables(path)

    def _ex_rights(path):
        from ex_rights import ensure_ex_rights_table

        ensure_ex_rights_table(path)

    def _screen_review(path):
        from screen_review import ensure_screen_review_table

        ensure_screen_review_table(path)

    def _us_overnight(path):
        from us_overnight import ensure_us_overnight_table

        ensure_us_overnight_table(path)

    def _us_holidays(path):
        from us_holidays import ensure_us_holidays_table

        ensure_us_holidays_table(path)

    def _tw_holidays(path):
        from tw_holidays import ensure_tw_holidays_table

        ensure_tw_holidays_table(path)

    def _screen_sessions(path):
        from screen_sessions import ensure_screen_session_table

        ensure_screen_session_table(path)

    def _portfolio(path):
        from portfolio_engine import PortfolioEngine

        PortfolioEngine(path)

    def _ai_tables(path):
        from ai_trader import ensure_ai_tables

        ensure_ai_tables(path)

    def _broker_points(path):
        from broker_points import ensure_schema

        ensure_schema(path)

    def _official_snapshots(path):
        from official_snapshots import ensure_schema

        ensure_schema(path)

    def _issue_reports(path):
        from issue_reports import ensure_issue_reports_table

        ensure_issue_reports_table(path)

    def _biaoke_posts(path):
        from biaoke_desk import ensure_biaoke_posts_table

        ensure_biaoke_posts_table(path)

    return (
        ("index_daily", _index_daily),
        ("fundamentals", _fundamentals),
        ("ex_rights", _ex_rights),
        ("screen_review", _screen_review),
        ("us_overnight", _us_overnight),
        ("us_holidays", _us_holidays),
        ("tw_holidays", _tw_holidays),
        ("screen_sessions", _screen_sessions),
        ("portfolio", _portfolio),
        ("ai_tables", _ai_tables),
        ("broker_points", _broker_points),
        ("official_snapshots", _official_snapshots),
        ("issue_reports", _issue_reports),
        ("biaoke_posts", _biaoke_posts),
        ("quote_hygiene", normalize_quote_hygiene),
    )


def _run_schema_steps(path: str) -> None:
    from db_migrations import clear_schema_error, record_schema_error, run_migrations

    for step, fn in _schema_steps():
        for attempt in range(3):
            try:
                fn(path)
                clear_schema_error(path, step)
                break
            except Exception as exc:
                # 開機不能因為單一模組建表失敗就整個掛掉，但也不能無聲：
                # 記下來讓 /inventory 與巡檢看得到。偶發 lock 先重試再落檔。
                if _is_transient_db_lock(exc) and attempt < 2:
                    time.sleep(0.35 * (attempt + 1))
                    continue
                record_schema_error(path, step, str(exc))
                break

    try:
        run_migrations(path)
        clear_schema_error(path, "migrations")
    except Exception as exc:
        if _is_transient_db_lock(exc):
            for attempt in range(2):
                time.sleep(0.35 * (attempt + 1))
                try:
                    run_migrations(path)
                    clear_schema_error(path, "migrations")
                    return
                except Exception as retry_exc:
                    exc = retry_exc
        record_schema_error(path, "migrations", str(exc))


def normalize_quote_hygiene(db_path: str) -> Dict[str, int]:
    """本機已做過、補進程式：日期改 YYYYMMDD；量=0 時用成交金額／收盤估張數。"""
    # 不用 get_db_connection：開機 ensure 可能仍在同執行緒；自行設 timeout／busy。
    last_exc: Optional[BaseException] = None
    for attempt in range(3):
        conn = None
        try:
            conn = sqlite3.connect(db_path, timeout=30.0)
            conn.execute("PRAGMA busy_timeout=15000;")
            cur = conn.cursor()
            cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='daily_quotes'"
            )
            if not cur.fetchone():
                conn.close()
                return {"date_fixed": 0, "volume_filled": 0}
            cur.execute(
                """
                UPDATE daily_quotes
                SET date = replace(date, '-', '')
                WHERE length(date) = 10 AND instr(date, '-') > 0
                  AND NOT EXISTS (
                      SELECT 1 FROM daily_quotes AS other
                      WHERE other.stock_id = daily_quotes.stock_id
                        AND other.date = replace(daily_quotes.date, '-', '')
                  );
                """
            )
            date_fixed = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            cur.execute(
                "DELETE FROM daily_quotes WHERE length(date) = 10 AND instr(date, '-') > 0;"
            )
            cur.execute(
                """
                UPDATE daily_quotes
                SET volume = CAST(turnover_k / close AS INTEGER)
                WHERE (volume IS NULL OR volume = 0) AND close > 0 AND turnover_k > 0;
                """
            )
            volume_filled = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            name_scrubbed = 0
            try:
                from universe import clean_stock_name, name_or_sid

                dirty = cur.execute(
                    """
                    SELECT DISTINCT stock_id, stock_name FROM daily_quotes
                    WHERE substr(stock_name, 1, 1) = '['
                       OR instr(stock_name, '<p') > 0
                       OR instr(stock_name, 'style=') > 0
                    """
                ).fetchall()
                dir_map: Dict[str, str] = {}
                try:
                    for sid, n in cur.execute(
                        "SELECT stock_id, stock_name FROM stock_directory"
                    ):
                        if clean_stock_name(n):
                            dir_map[str(sid)] = n
                except sqlite3.OperationalError:
                    dir_map = {}
                for sid, name in dirty:
                    if clean_stock_name(name):
                        continue
                    good = dir_map.get(str(sid)) or name_or_sid(name, sid)
                    cur.execute(
                        "UPDATE daily_quotes SET stock_name=? WHERE stock_id=? AND stock_name=?",
                        (good, sid, name),
                    )
                    name_scrubbed += int(cur.rowcount or 0)
            except Exception:
                name_scrubbed = 0
            conn.commit()
            conn.close()
            return {
                "date_fixed": int(date_fixed),
                "volume_filled": int(volume_filled),
                "name_scrubbed": int(name_scrubbed),
            }
        except Exception as exc:
            last_exc = exc
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            if _is_transient_db_lock(exc) and attempt < 2:
                time.sleep(0.35 * (attempt + 1))
                continue
            raise
    if last_exc is not None:
        raise last_exc
    return {"date_fixed": 0, "volume_filled": 0, "name_scrubbed": 0}


def get_user_watchlist(db_path: str, user_id: str) -> List[Dict[str, Any]]:
    ensure_core_schema(db_path)
    with get_db_connection(db_path, write=False) as conn:
        rows = conn.execute(
            "SELECT stock_code, stock_name, created_at FROM user_watchlist "
            "WHERE user_id = ? ORDER BY stock_code;",
            (str(user_id),),
        ).fetchall()
        return [dict(r) for r in rows]


def parse_watch_join_ymd(created_at: Any) -> Optional[str]:
    """觀察加入日（Asia/Taipei 日曆日 YYYYMMDD）。空／無法解析＝無加入日。"""
    raw = str(created_at or "").strip()
    if not raw:
        return None
    try:
        from trading_calendar import normalize_ymd
        from zoneinfo import ZoneInfo

        taipei = ZoneInfo("Asia/Taipei")
        if "T" in raw or " " in raw:
            text = raw.replace("Z", "+00:00")
            try:
                dt = datetime.fromisoformat(text)
            except ValueError:
                digits = re.sub(r"\D", "", raw)[:8]
                return normalize_ymd(digits) if len(digits) == 8 else None
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=taipei)
            else:
                dt = dt.astimezone(taipei)
            return dt.strftime("%Y%m%d")
        return normalize_ymd(raw) or None
    except Exception:
        digits = re.sub(r"\D", "", raw)[:8]
        return digits if len(digits) == 8 and digits.isdigit() else None


def _watch_close_on(conn: sqlite3.Connection, stock_id: str, day: str) -> Optional[float]:
    """該日官方收；上市櫃 daily_quotes，沒有再查興櫃 emerging_quotes。0／缺＝無。"""
    from trading_calendar import normalize_ymd

    sid = str(stock_id or "").strip()
    ymd = normalize_ymd(day)
    if not sid or len(ymd) != 8:
        return None
    for table in ("daily_quotes", "emerging_quotes"):
        try:
            row = conn.execute(
                f"SELECT close FROM {table} WHERE stock_id=? "
                f"AND REPLACE(CAST(date AS TEXT),'-','')=? AND close > 0 LIMIT 1",
                (sid, ymd),
            ).fetchone()
        except sqlite3.OperationalError:
            continue
        if not row:
            continue
        try:
            px = float(row[0])
        except (TypeError, ValueError):
            continue
        if px > 0:
            return px
    return None


def _watch_first_official_close_on_or_after(
    conn: sqlite3.Connection, stock_id: str, day: str, *, now=None
) -> Tuple[Optional[str], Optional[float]]:
    """加入日當日或之後第一根「已收」官方收。盤中未收不當收。"""
    from trading_calendar import is_official_daily_bar, normalize_ymd

    sid = str(stock_id or "").strip()
    ymd = normalize_ymd(day)
    if not sid or len(ymd) != 8:
        return None, None
    for table in ("daily_quotes", "emerging_quotes"):
        try:
            rows = conn.execute(
                f"SELECT date, close FROM {table} WHERE stock_id=? "
                f"AND REPLACE(CAST(date AS TEXT),'-','') >= ? AND close > 0 "
                f"ORDER BY REPLACE(CAST(date AS TEXT),'-','') ASC LIMIT 12",
                (sid, ymd),
            ).fetchall()
        except sqlite3.OperationalError:
            continue
        for row in rows or []:
            d = normalize_ymd(row[0])
            if not d or not is_official_daily_bar(d, now=now):
                continue
            try:
                px = float(row[1])
            except (TypeError, ValueError):
                continue
            if px > 0:
                return d, px
    return None, None


def _watch_latest_official_close_on_or_before(
    conn: sqlite3.Connection, stock_id: str, day: str, *, now=None
) -> Tuple[Optional[str], Optional[float]]:
    """查看基準日（含）以前最近一根已收官方收。"""
    from trading_calendar import is_official_daily_bar, normalize_ymd

    sid = str(stock_id or "").strip()
    ymd = normalize_ymd(day)
    if not sid or len(ymd) != 8:
        return None, None
    for table in ("daily_quotes", "emerging_quotes"):
        try:
            rows = conn.execute(
                f"SELECT date, close FROM {table} WHERE stock_id=? "
                f"AND REPLACE(CAST(date AS TEXT),'-','') <= ? AND close > 0 "
                f"ORDER BY REPLACE(CAST(date AS TEXT),'-','') DESC LIMIT 12",
                (sid, ymd),
            ).fetchall()
        except sqlite3.OperationalError:
            continue
        for row in rows or []:
            d = normalize_ymd(row[0])
            if not d or not is_official_daily_bar(d, now=now):
                continue
            try:
                px = float(row[1])
            except (TypeError, ValueError):
                continue
            if px > 0:
                return d, px
    return None, None


def format_watch_join_md(ymd: str, *, with_year: bool = False) -> str:
    """20260915 → 9/15；跨年或必要時 2025/12/30。"""
    from trading_calendar import normalize_ymd

    s = normalize_ymd(ymd)
    if len(s) != 8:
        return str(ymd or "")
    md = f"{int(s[4:6])}/{int(s[6:8])}"
    if with_year:
        return f"{s[:4]}/{md}"
    return md


def watch_display_cap(now=None) -> str:
    """觀察清單可顯示的最新日。

    上市收盤後（13:30，is_official_daily_bar）開市日可到今日；
    未收／休市仍走 fuse_end（16:30 前不算今日）。不准用盤中未收當完整日。
    """
    from config import taipei_now
    from trading_calendar import (
        fuse_end_trading_date,
        is_official_daily_bar,
        is_tw_open_calendar_day,
    )

    stamp = now or taipei_now()
    today = stamp.strftime("%Y%m%d")
    if is_tw_open_calendar_day(today) and is_official_daily_bar(today, now=stamp):
        return today
    return fuse_end_trading_date(stamp)


def resolve_watch_view_as_of(
    db_path: str, now=None
) -> Tuple[str, Optional[str]]:
    """觀察清單查看基準日＋落後說明。

    回傳 (as_of, lag_html)。as_of＝庫內最近完整官方收（上市＋上櫃齊），
    上限＝watch_display_cap（收盤後可到今日，不卡 16:30 fuse）。
    收盤後若今日尚未進庫＝如實寫 lag，不准假數。
    """
    from config import taipei_now
    from trading_calendar import format_trading_date_zh, is_official_daily_bar

    stamp = now or taipei_now()
    want = watch_display_cap(stamp)
    complete = ""
    try:
        from import_health import latest_complete_quote_date

        complete = str(latest_complete_quote_date(db_path, now=stamp, cap=want) or "")
    except Exception:
        complete = ""
    # 只認完整官方收；無齊庫不准退回 want（可能無柱）
    as_of = complete or ""
    if want and as_of and as_of > want:
        as_of = want
    lag: Optional[str] = None
    if (
        want
        and is_official_daily_bar(want, now=stamp)
        and (not complete or complete < want)
    ):
        have = complete or "—"
        have_s = (
            format_trading_date_zh(complete)
            if complete and len(complete) == 8
            else str(have)
        )
        lag = (
            f"<i>應顯示 {format_trading_date_zh(want)} 收盤，"
            f"目前僅有 {have_s}（盤後更新中或尚未寫入）。</i>"
        )
    return as_of, lag


def watchlist_join_pnl(
    db_path: str,
    rows: List[Dict[str, Any]],
    *,
    now=None,
) -> Dict[str, Dict[str, Any]]:
    """觀察股：加入日官方收 → 最近完整官方收的損益％。

    回傳 {stock_code: {join_ymd, view_ymd, join_close, view_close, pnl_pct, status}}。
    status: ok / no_join / no_join_close / no_view_close。
    不准假數：缺官方收就不算％。
    """
    out: Dict[str, Dict[str, Any]] = {}
    codes = [str(r.get("stock_code") or "").strip() for r in (rows or [])]
    codes = [c for c in codes if c]
    if not db_path or not codes:
        return out
    as_of = None
    try:
        as_of, _lag = resolve_watch_view_as_of(db_path, now=now)
    except Exception:
        as_of = None
    # 無完整日＝不算查看收；不准退回 want／cap 無柱日
    ensure_core_schema(db_path)
    with get_db_connection(db_path, write=False) as conn:
        for r in rows or []:
            code = str(r.get("stock_code") or "").strip()
            if not code:
                continue
            join_ymd = parse_watch_join_ymd(r.get("created_at"))
            if not join_ymd:
                out[code] = {
                    "join_ymd": "",
                    "view_ymd": "",
                    "join_close": None,
                    "view_close": None,
                    "pnl_pct": None,
                    "status": "no_join",
                }
                continue
            j_day, j_px = _watch_first_official_close_on_or_after(
                conn, code, join_ymd, now=now
            )
            # 優先用加入日當天收；若加入日尚無完整收（盤中／假日）則用之後第一根已收
            same_day = _watch_close_on(conn, code, join_ymd)
            from trading_calendar import is_official_daily_bar

            if same_day is not None and is_official_daily_bar(join_ymd, now=now):
                j_day, j_px = join_ymd, same_day
            if j_px is None or not j_day:
                out[code] = {
                    "join_ymd": join_ymd,
                    "view_ymd": "",
                    "join_close": None,
                    "view_close": None,
                    "pnl_pct": None,
                    "status": "no_join_close",
                }
                continue
            view_cap = as_of or j_day
            v_day, v_px = _watch_latest_official_close_on_or_before(
                conn, code, view_cap, now=now
            )
            if v_px is None or not v_day:
                out[code] = {
                    "join_ymd": join_ymd,
                    "view_ymd": "",
                    "join_close": j_px,
                    "view_close": None,
                    "pnl_pct": None,
                    "status": "no_view_close",
                }
                continue
            pnl = (float(v_px) / float(j_px) - 1.0) * 100.0
            out[code] = {
                "join_ymd": join_ymd,
                "view_ymd": v_day,
                "join_close": float(j_px),
                "view_close": float(v_px),
                "pnl_pct": round(pnl, 2),
                "status": "ok",
            }
    return out


def format_watch_join_pnl_line(info: Optional[Dict[str, Any]]) -> str:
    """觀察清單一行：9/15→9/24　+3.2%／無加入日／尚無官方收。"""
    from tg_layout import html_escape, html_pct_tight

    if not info:
        return ""
    status = str(info.get("status") or "")
    join_ymd = str(info.get("join_ymd") or "")
    view_ymd = str(info.get("view_ymd") or "")
    if status == "no_join" or not join_ymd:
        return html_escape("無加入日")
    need_year = False
    if view_ymd and join_ymd[:4] != view_ymd[:4]:
        need_year = True
    try:
        from config import taipei_now

        now_y = (taipei_now()).strftime("%Y")
        if join_ymd[:4] != now_y:
            need_year = True
    except Exception:
        pass
    left = format_watch_join_md(join_ymd, with_year=need_year)
    if status == "ok" and view_ymd and info.get("pnl_pct") is not None:
        right = format_watch_join_md(view_ymd, with_year=need_year and join_ymd[:4] != view_ymd[:4])
        return f"{html_escape(left)}→{html_escape(right)}　{html_pct_tight(info.get('pnl_pct'))}"
    if status == "no_join_close":
        return f"{html_escape(left)}→—　{html_escape('尚無官方收')}"
    if status == "no_view_close":
        return f"{html_escape(left)}→—　{html_escape('尚無查看收')}"
    return f"{html_escape(left)}→—"


def _resolve_lookup_quote_date(db_path: str) -> Optional[str]:
    """搜尋結果用的行情基準日：最後完整收盤日，不用 MAX(date) 以免假 K 殘列。"""
    try:
        from quote_integrity import db_as_of_trading_date

        return db_as_of_trading_date(db_path)
    except Exception:
        return None


def _hydrate_lookup_hits(
    conn: sqlite3.Connection,
    drows: List[Any],
    latest: Optional[str],
    *,
    fuzzy: bool = False,
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    ids = [str(r["stock_id"]) for r in drows]
    quotes: Dict[str, Any] = {}
    if latest and ids:
        qmarks = ",".join("?" * len(ids))
        for qr in conn.execute(
            f"""SELECT stock_id, close, pct_change, volume FROM daily_quotes
                WHERE date=? AND stock_id IN ({qmarks})""",
            (latest, *ids),
        ):
            quotes[str(qr["stock_id"])] = qr
        missing = [sid for sid in ids if sid not in quotes]
        if missing:
            try:
                conn.execute("SELECT 1 FROM emerging_quotes LIMIT 1")
                have_em = True
            except sqlite3.OperationalError:
                have_em = False
            if have_em:
                em_marks = ",".join("?" * len(missing))
                em_date = ""
                try:
                    row = conn.execute("SELECT MAX(date) FROM emerging_quotes").fetchone()
                    em_date = str(row[0] or "") if row else ""
                except sqlite3.OperationalError:
                    em_date = ""
                if em_date:
                    for qr in conn.execute(
                        f"""SELECT stock_id, close, pct_change, volume FROM emerging_quotes
                            WHERE date=? AND stock_id IN ({em_marks})""",
                        (em_date, *missing),
                    ):
                        quotes[str(qr["stock_id"])] = qr
        still = [sid for sid in ids if sid not in quotes]
        # 缺 fuse_end／as_of 當日列＝先官方補洞再讀；不准 ORDER BY DESC 拿舊收
        # 卻標成 latest（Cursor／查股會報錯價）。興櫃不走 STOCK_DAY。
        if still and latest:
            try:
                from agent_quote_truth import heal_stock_official

                db_path = ""
                try:
                    db_path = str(conn.execute("PRAGMA database_list").fetchone()[2] or "")
                except Exception:
                    db_path = ""
                em_ids = {
                    str(r["stock_id"])
                    for r in drows
                    if str(
                        (r["market"] if "market" in r.keys() else "")
                        or (r["market_type"] if "market_type" in r.keys() else "")
                        or ""
                    )
                    .strip()
                    .upper()
                    in ("EM", "EMERGING", "興櫃")
                }
                for sid in list(still):
                    if sid in em_ids:
                        continue
                    try:
                        heal_stock_official(sid, db_path=db_path or None)
                    except Exception:
                        continue
                    qr = conn.execute(
                        """SELECT stock_id, close, pct_change, volume FROM daily_quotes
                           WHERE stock_id=? AND date=? LIMIT 1;""",
                        (sid, latest),
                    ).fetchone()
                    if qr and qr["close"] is not None:
                        quotes[str(qr["stock_id"])] = qr
                still = [sid for sid in ids if sid not in quotes]
            except Exception:
                pass
        # 仍缺：寧可無價，不准用更舊收冒充 latest
        for sid in still:
            try:
                qr = conn.execute(
                    """SELECT close, pct_change, volume, date FROM emerging_quotes
                       WHERE stock_id=? AND date=? LIMIT 1;""",
                    (sid, latest),
                ).fetchone()
            except sqlite3.OperationalError:
                qr = None
            if qr and qr["close"] is not None:
                quotes[sid] = qr
    # 整庫 as_of 落後 fuse_end：上市櫃有舊日列也不准當現況；興櫃保留 emerging 價，不准清掉
    quote_dates: Dict[str, Optional[str]] = {}
    try:
        from agent_quote_truth import ensure_stocks_at_fuse_end, _fuse_cap

        db_path = ""
        try:
            db_path = str(conn.execute("PRAGMA database_list").fetchone()[2] or "")
        except Exception:
            db_path = ""
        cap = str(_fuse_cap() or "").replace("-", "")[:8]
        em_ids = {
            str(r["stock_id"])
            for r in drows
            if str(
                (r["market"] if "market" in r.keys() else "")
                or (r["market_type"] if "market_type" in r.keys() else "")
                or ""
            )
            .strip()
            .upper()
            in ("EM", "EMERGING", "興櫃")
        }
        listed_ids = [sid for sid in ids if sid not in em_ids]
        if db_path and cap and listed_ids and (not latest or str(latest) < cap):
            ensure_stocks_at_fuse_end(listed_ids, db_path=db_path)
            qmarks = ",".join("?" * len(listed_ids))
            for qr in conn.execute(
                f"""SELECT stock_id, close, pct_change, volume FROM daily_quotes
                    WHERE date=? AND stock_id IN ({qmarks})""",
                (cap, *listed_ids),
            ):
                quotes[str(qr["stock_id"])] = qr
                quote_dates[str(qr["stock_id"])] = cap
            for sid in listed_ids:
                if sid not in quotes:
                    quotes.pop(sid, None)
                    quote_dates[sid] = None
                elif sid not in quote_dates:
                    quote_dates[sid] = cap
            # 上市櫃標到 fuse_end；興櫃仍用原 latest／emerging 日
            if not em_ids:
                latest = cap
    except Exception:
        pass
    for r in drows:
        item = dict(r)
        sid = str(item["stock_id"])
        quote = quotes.get(sid)
        if quote:
            item["close"] = quote["close"]
            item["pct_change"] = quote["pct_change"]
            item["volume"] = quote["volume"] if "volume" in quote.keys() else None
            item["quote_date"] = quote_dates.get(sid, latest)
        else:
            item["close"] = None
            item["pct_change"] = None
            item["quote_date"] = None
        item["fuzzy"] = bool(fuzzy)
        out.append(item)
    return out


def _rank_exact_name_hits(hits: List[Dict[str, Any]], q: str) -> List[Dict[str, Any]]:
    from lookup_fuzzy import cjk_only, strip_lookup_name

    qn = strip_lookup_name(q)
    qc = cjk_only(qn)

    def key(h: Dict[str, Any]) -> tuple:
        name = strip_lookup_name(str(h.get("stock_name") or ""))
        nc = cjk_only(name)
        if name == qn or (qc and nc == qc):
            rank = 0
        elif name.startswith(qn) or (qc and nc.startswith(qc)):
            rank = 1
        else:
            rank = 2
        try:
            vol = -float(h["volume"] or 0)
        except (TypeError, ValueError, KeyError):
            vol = 0.0
        return (rank, vol, str(h.get("stock_id") or ""))

    hits.sort(key=key)
    return hits


def _lookup_prefer_name(existing: str, incoming: str, sid: str = "") -> str:
    """查股顯示名：漢字優於英文代號／CSV 殘渣。"""
    from universe import prefer_display_stock_name

    return prefer_display_stock_name(existing, incoming, sid) or str(
        existing or incoming or sid or ""
    ).strip()


def _merge_lookup_name_rows(
    rows: List[Any], *, prefer_market: bool = True
) -> Dict[str, Dict[str, Any]]:
    """同代號只留一列；漢字股名蓋英文。"""
    out: Dict[str, Dict[str, Any]] = {}
    for raw in rows:
        item = dict(raw)
        sid = str(item.get("stock_id") or "").strip()
        if not sid:
            continue
        name = str(item.get("stock_name") or "").strip()
        mkt = str(item.get("market") or item.get("market_type") or "").strip()
        prev = out.get(sid)
        if prev is None:
            out[sid] = {"stock_id": sid, "stock_name": name, "market": mkt}
            continue
        prev["stock_name"] = _lookup_prefer_name(
            str(prev.get("stock_name") or ""), name, sid
        )
        if prefer_market and mkt and not str(prev.get("market") or "").strip():
            prev["market"] = mkt
        elif prefer_market and mkt.upper() in ("EM", "EMERGING", "興櫃"):
            # 興櫃名冊標市別，避免被空 market 蓋掉
            if str(prev.get("market") or "").strip().upper() not in (
                "TW",
                "TWO",
                "TWSE",
                "TPEX",
            ):
                prev["market"] = mkt
    return out


def _load_lookup_name_catalog(conn: sqlite3.Connection, latest: Optional[str]) -> List[Dict[str, Any]]:
    """上市櫃當日日K＋名冊（含興櫃），給字形／讀音一起掃。"""
    rows: List[Any] = []
    if latest:
        try:
            rows.extend(
                conn.execute(
                    """SELECT stock_id, stock_name, market FROM daily_quotes
                       WHERE date=? AND stock_name IS NOT NULL AND stock_name != ''""",
                    (latest,),
                ).fetchall()
            )
        except sqlite3.OperationalError:
            pass
    try:
        rows.extend(
            conn.execute(
                """SELECT stock_id, stock_name, market FROM stock_directory
                   WHERE stock_name IS NOT NULL AND stock_name != ''"""
            ).fetchall()
        )
    except sqlite3.OperationalError:
        pass
    try:
        rows.extend(
            conn.execute(
                """SELECT stock_id, stock_name, market_type AS market FROM stock_universe
                   WHERE is_active=1 AND stock_name IS NOT NULL AND stock_name != ''"""
            ).fetchall()
        )
    except sqlite3.OperationalError:
        pass
    return list(_merge_lookup_name_rows(rows).values())


def _lookup_etf_div_ids(conn) -> set:
    """證交所 etfDiv 有除息日的代號。沒表或沒列＝沒有配息型名單，不拿股名猜。"""
    try:
        rows = conn.execute("SELECT DISTINCT stock_id FROM etf_div_event").fetchall()
    except sqlite3.OperationalError:
        return set()
    return {str(r[0]) for r in rows if r and r[0]}


def _lookup_etf_cadence_map(conn) -> Dict[str, str]:
    try:
        rows = conn.execute(
            "SELECT stock_id, ex_date FROM etf_div_event ORDER BY stock_id, ex_date"
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    by: Dict[str, list] = {}
    for sid, ex in rows:
        by.setdefault(str(sid), []).append(str(ex or ""))
    try:
        from official_snapshots import etf_div_cadence_label
    except Exception:
        return {}
    return {sid: etf_div_cadence_label(dates) for sid, dates in by.items()}


def _lookup_etf_by_kinds(
    db_path: str,
    kinds: Tuple[str, ...],
    limit: int,
    latest: Optional[str],
    *,
    cadence: str = "",
    needles: Tuple[str, ...] = (),
    has_div: bool = False,
    label: str = "",
) -> List[Dict[str, Any]]:
    """依官方 asset_type／除息日距／股名列出當日成交量較大的 ETF，不要用讀音去撞現股。"""
    from universe import classify_target, etf_kind_label

    want = {str(k) for k in kinds}
    show = str(label or "").strip() or etf_kind_label(kinds)
    cap = max(1, int(limit))
    out: List[Dict[str, Any]] = []
    with get_db_connection(db_path, write=False) as conn:
        rows: List[Any] = []
        from_universe = False
        cadence_map = _lookup_etf_cadence_map(conn) if cadence else {}
        div_ids = _lookup_etf_div_ids(conn) if has_div else set()
        if latest:
            try:
                qmarks = ",".join("?" * len(want))
                rows = conn.execute(
                    f"""
                    SELECT q.stock_id, q.stock_name, q.close, q.pct_change, q.volume
                    FROM daily_quotes q
                    JOIN stock_universe u ON u.stock_id = q.stock_id
                    WHERE q.date=? AND u.asset_type IN ({qmarks})
                    ORDER BY q.volume DESC
                    """,
                    (latest, *sorted(want)),
                ).fetchall()
                from_universe = bool(rows)
            except sqlite3.OperationalError:
                rows = []
            if not rows:
                try:
                    rows = conn.execute(
                        """SELECT stock_id, stock_name, close, pct_change, volume
                           FROM daily_quotes
                           WHERE date=? AND (stock_id LIKE '00%' OR stock_id LIKE '01%')
                           ORDER BY volume DESC""",
                        (latest,),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
        for r in rows:
            if not from_universe:
                kind, ok = classify_target(r["stock_id"], r["stock_name"] or "")
                if not ok or kind not in want:
                    continue
            name = str(r["stock_name"] or "")
            if needles and not any(n in name for n in needles):
                continue
            if cadence and cadence_map.get(str(r["stock_id"])) != cadence:
                continue
            if has_div and str(r["stock_id"]) not in div_ids:
                continue
            item = dict(r)
            item["quote_date"] = latest
            item["fuzzy"] = False
            item["category"] = True
            item["category_label"] = show
            out.append(item)
            if len(out) >= cap:
                break
    return out


def _lookup_name_like_hits(
    db_path: str, like_q: str, latest: Optional[str], cap: int
) -> List[Dict[str, Any]]:
    """字形 LIKE：上市櫃日K＋興櫃名冊／母體，漢字名優先。"""
    ensure_stock_directory(db_path)
    like_rows: List[Any] = []
    with get_db_connection(db_path, write=False) as conn:
        if latest:
            try:
                like_rows.extend(
                    conn.execute(
                        """SELECT stock_id, stock_name, close, pct_change, volume, market
                           FROM daily_quotes
                           WHERE date=? AND stock_name LIKE ?
                           ORDER BY volume DESC LIMIT ?;""",
                        (latest, f"%{like_q}%", cap * 3),
                    ).fetchall()
                )
            except sqlite3.OperationalError:
                like_rows.extend(
                    conn.execute(
                        """SELECT stock_id, stock_name, close, pct_change, volume
                           FROM daily_quotes
                           WHERE date=? AND stock_name LIKE ?
                           ORDER BY volume DESC LIMIT ?;""",
                        (latest, f"%{like_q}%", cap * 3),
                    ).fetchall()
                )
        try:
            like_rows.extend(
                conn.execute(
                    """SELECT stock_id, stock_name, market FROM stock_directory
                       WHERE stock_name LIKE ? ORDER BY stock_id LIMIT ?;""",
                    (f"%{like_q}%", cap * 3),
                ).fetchall()
            )
        except sqlite3.OperationalError:
            pass
        try:
            like_rows.extend(
                conn.execute(
                    """SELECT stock_id, stock_name, market_type AS market
                       FROM stock_universe
                       WHERE is_active=1 AND stock_name LIKE ?
                       ORDER BY stock_id LIMIT ?;""",
                    (f"%{like_q}%", cap * 3),
                ).fetchall()
            )
        except sqlite3.OperationalError:
            pass
        merged = list(_merge_lookup_name_rows(like_rows).values())
        exact = _hydrate_lookup_hits(conn, merged[: cap * 2], latest, fuzzy=False)
    for h in exact:
        h["quote_date"] = latest
        h["fuzzy"] = False
        if h.get("stock_name"):
            h["stock_name"] = _lookup_prefer_name(
                str(h.get("stock_name") or ""), "", str(h.get("stock_id") or "")
            )
    return exact


def _lookup_ticker_directory_hits(
    db_path: str, raw: str, latest: Optional[str], cap: int
) -> List[Dict[str, Any]]:
    """代號不在上市櫃日K時，改查名冊／母體（興櫃）。"""
    ensure_stock_directory(db_path)
    with get_db_connection(db_path, write=False) as conn:
        pref: List[Dict[str, Any]] = []
        if latest and len(raw) >= 4:
            try:
                from universe import classify_target

                prow = conn.execute(
                    """SELECT stock_id, stock_name, close, pct_change, volume FROM daily_quotes
                       WHERE date=? AND UPPER(stock_id) LIKE ?
                       ORDER BY volume DESC LIMIT ?;""",
                    (latest, raw.upper() + "%", cap),
                ).fetchall()
                for r in prow:
                    item = dict(r)
                    kind, ok = classify_target(
                        str(item.get("stock_id") or ""),
                        str(item.get("stock_name") or ""),
                    )
                    if not ok or not str(kind).startswith("ETF"):
                        continue
                    item["quote_date"] = latest
                    item["fuzzy"] = str(item.get("stock_id") or "").upper() != raw.upper()
                    pref.append(item)
            except sqlite3.OperationalError:
                pref = []
        if pref:
            return pref
        drows: List[Any] = []
        try:
            drows = conn.execute(
                "SELECT stock_id, stock_name, market FROM stock_directory WHERE UPPER(stock_id)=? LIMIT 1;",
                (raw.upper(),),
            ).fetchall()
        except sqlite3.OperationalError:
            drows = []
        if not drows:
            try:
                drows = conn.execute(
                    """SELECT stock_id, stock_name, market_type AS market
                       FROM stock_universe WHERE UPPER(stock_id)=? LIMIT 1;""",
                    (raw.upper(),),
                ).fetchall()
            except sqlite3.OperationalError:
                return []
        hits = _hydrate_lookup_hits(conn, drows, latest, fuzzy=False)
        for h in hits:
            h["stock_name"] = _lookup_prefer_name(
                str(h.get("stock_name") or ""), "", str(h.get("stock_id") or "")
            )
        return hits


def lookup_stocks(db_path: str, query: str, limit: int = 8) -> List[Dict[str, Any]]:
    """用代號、中文名或 ETF 分類詞查標的（兩倍槓桿／主被動ETF／配息型／月配／高股息／0050／00631L）。

    名稱多檔（南亞／南亞科）原樣列出。字形對不到或只對到別檔子字串時，
    再用讀音／近似拼音補候選；fuzzy／partial 列必須請使用者點確認，不可直接出圖。
    興櫃與上市櫃同一套入口：代號精確、名稱／簡稱、常見錯字。
    """
    from lookup_fuzzy import (
        FUZZY_MIN_SCORE,
        cjk_only,
        name_is_exact_hit,
        name_match_score,
        strip_lookup_name,
    )
    from universe import is_lookup_ticker

    ensure_core_schema(db_path)
    code, name_q = split_lookup_code_name(query)
    raw = code or name_q
    if not raw:
        return []
    ticker = is_lookup_ticker(raw)
    name_q = strip_lookup_name(name_q or ("" if ticker else raw))
    like_q = raw if ticker else (name_q or raw)
    cap = int(limit)
    latest = _resolve_lookup_quote_date(db_path)
    if not ticker:
        from universe import parse_etf_lookup_spec, suggest_etf_lookup_specs

        spec = parse_etf_lookup_spec(raw)
        if not spec:
            guessed = suggest_etf_lookup_specs(raw)
            if len(guessed) == 1:
                spec = guessed[0]
            elif len(guessed) >= 2:
                choices = []
                for item in guessed[:8]:
                    pick = str(item.get("pick") or "").strip()
                    if not pick:
                        continue
                    choices.append(
                        {
                            "stock_id": pick,
                            "stock_name": str(item.get("label") or pick),
                            "category": True,
                            "category_choice": True,
                            "category_pick": pick,
                            "category_label": str(item.get("label") or "ETF"),
                            "fuzzy": True,
                        }
                    )
                if choices:
                    return choices
        if spec:
            return _lookup_etf_by_kinds(
                db_path,
                spec["kinds"],
                cap,
                latest,
                cadence=str(spec.get("cadence") or ""),
                needles=tuple(spec.get("needles") or ()),
                has_div=bool(spec.get("has_div")),
                label=str(spec.get("label") or ""),
            )

    exact: List[Dict[str, Any]] = []
    if ticker:
        if latest:
            with get_db_connection(db_path, write=False) as conn:
                rows = conn.execute(
                    """SELECT stock_id, stock_name, close, pct_change, volume FROM daily_quotes
                       WHERE date=? AND UPPER(stock_id)=? LIMIT 1;""",
                    (latest, raw.upper()),
                ).fetchall()
                exact = [dict(r) for r in rows]
                for h in exact:
                    h["quote_date"] = latest
                    h["fuzzy"] = False
        if exact:
            return exact
        return _lookup_ticker_directory_hits(db_path, raw, latest, cap)

    exact = _lookup_name_like_hits(db_path, like_q, latest, cap)
    want_fuzzy = len(cjk_only(like_q)) >= 2
    if exact:
        exact = _rank_exact_name_hits(exact, like_q)
        # 有全名命中時：全名＋前綴延伸（南亞→南亞科）可列；
        # 中嵌子字串（聯亞→主動安聯亞半導體）不准夾帶，否則 picker／錯檔。
        if any(
            name_is_exact_hit(like_q, str(h.get("stock_name") or "")) for h in exact
        ):
            qn = strip_lookup_name(like_q)
            qc = cjk_only(qn)

            def _keep_exact_or_prefix(h: Dict[str, Any]) -> bool:
                name = strip_lookup_name(str(h.get("stock_name") or ""))
                if name_is_exact_hit(like_q, name):
                    return True
                nc = cjk_only(name)
                if qn and name.startswith(qn):
                    return True
                return bool(qc) and bool(nc) and nc.startswith(qc)

            exact = [h for h in exact if _keep_exact_or_prefix(h)]
            return exact[:cap]
    elif not want_fuzzy:
        return []

    def _fuzzy_from_catalog(
        conn: sqlite3.Connection, catalog: List[Any], min_score: int
    ) -> List[Dict[str, Any]]:
        have = {str(h.get("stock_id")) for h in exact}
        scored: List[tuple] = []
        for row in catalog:
            sid = str(row["stock_id"] if hasattr(row, "keys") else row.get("stock_id"))
            if sid in have:
                continue
            name = str(
                row["stock_name"] if hasattr(row, "keys") else row.get("stock_name") or ""
            )
            score = name_match_score(like_q, name)
            if score >= min_score:
                scored.append((score, row if isinstance(row, dict) else dict(row)))
        scored.sort(key=lambda x: (-x[0], str(x[1]["stock_id"])))
        room = max(0, cap - len(exact))
        return _hydrate_lookup_hits(
            conn, [row for _s, row in scored[:room]], latest, fuzzy=True
        )

    if not want_fuzzy:
        return exact[:cap]
    with get_db_connection(db_path, write=False) as conn:
        catalog = _load_lookup_name_catalog(conn, latest)
        extra = _fuzzy_from_catalog(
            conn, catalog, 90 if exact else FUZZY_MIN_SCORE
        )
    out = (exact + extra)[:cap]
    # 少字／錯字／讀音猜：即使只剩一檔也要點確認，不准默默選錯。
    if out and not any(
        name_is_exact_hit(like_q, str(h.get("stock_name") or "")) for h in out
    ):
        for h in out:
            if h.get("fuzzy"):
                continue
            h["partial"] = True
    return out


def ensure_stock_directory(db_path: str) -> None:
    """名稱目錄：日K＋興櫃行情／母體漢字名，讓東佑達／政美應用打得到。"""
    from universe import has_cjk, prefer_display_stock_name

    with get_db_connection(db_path) as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS stock_directory (
                stock_id TEXT PRIMARY KEY,
                stock_name TEXT NOT NULL,
                market TEXT DEFAULT ''
            );"""
        )
        as_of = _resolve_lookup_quote_date(db_path)
        if as_of:
            conn.execute(
                """INSERT OR REPLACE INTO stock_directory (stock_id, stock_name, market)
                   SELECT stock_id, stock_name, market FROM daily_quotes
                   WHERE date = ?;""",
                (as_of,),
            )
        try:
            # 興櫃 CSV 有時寫英文代碼；先 IGNORE 補缺，再以漢字覆寫。
            conn.execute(
                """INSERT OR IGNORE INTO stock_directory (stock_id, stock_name, market)
                   SELECT stock_id, stock_name, 'EM' FROM emerging_quotes
                   WHERE date=(SELECT MAX(date) FROM emerging_quotes);"""
            )
        except sqlite3.OperationalError:
            pass
        try:
            for sid, name, mkt in conn.execute(
                """SELECT stock_id, stock_name, market_type
                   FROM stock_universe
                   WHERE is_active=1 AND market_type='EM'"""
            ).fetchall():
                cur = conn.execute(
                    "SELECT stock_name, market FROM stock_directory WHERE stock_id=?",
                    (sid,),
                ).fetchone()
                prefer = prefer_display_stock_name(
                    (cur["stock_name"] if cur else ""), name or "", sid
                )
                if cur is None:
                    conn.execute(
                        """INSERT INTO stock_directory (stock_id, stock_name, market)
                           VALUES (?, ?, ?)""",
                        (sid, prefer or name or sid, mkt or "EM"),
                    )
                else:
                    conn.execute(
                        """UPDATE stock_directory
                           SET stock_name=?, market=CASE
                             WHEN market='' OR market IS NULL THEN ?
                             ELSE market END
                           WHERE stock_id=?""",
                        (prefer or cur["stock_name"], mkt or "EM", sid),
                    )
        except sqlite3.OperationalError:
            pass
        # 最新興櫃日若已是漢字，仍覆寫英文殘渣
        try:
            for sid, name in conn.execute(
                """SELECT stock_id, stock_name FROM emerging_quotes
                   WHERE date=(SELECT MAX(date) FROM emerging_quotes)"""
            ).fetchall():
                if not has_cjk(name or ""):
                    continue
                cur = conn.execute(
                    "SELECT stock_name FROM stock_directory WHERE stock_id=?",
                    (sid,),
                ).fetchone()
                if cur is None:
                    conn.execute(
                        """INSERT INTO stock_directory (stock_id, stock_name, market)
                           VALUES (?, ?, 'EM')""",
                        (sid, name),
                    )
                elif not has_cjk(cur["stock_name"] or ""):
                    conn.execute(
                        "UPDATE stock_directory SET stock_name=? WHERE stock_id=?",
                        (name, sid),
                    )
        except sqlite3.OperationalError:
            pass
        n_em = conn.execute(
            "SELECT COUNT(*) FROM stock_directory WHERE market='EM';"
        ).fetchone()[0]
    if n_em >= 20:
        return
    try:
        from universe import fetch_isin_universe

        items = fetch_isin_universe()
        with get_db_connection(db_path) as conn:
            for u in items:
                conn.execute(
                    """INSERT INTO stock_directory (stock_id, stock_name, market)
                       VALUES (?, ?, ?)
                       ON CONFLICT(stock_id) DO UPDATE SET
                         stock_name=CASE
                           WHEN excluded.stock_name != '' THEN excluded.stock_name
                           ELSE stock_directory.stock_name END,
                         market=CASE WHEN stock_directory.market='' THEN excluded.market
                                     ELSE stock_directory.market END;""",
                    (u["stock_id"], u["stock_name"], u.get("market_type") or ""),
                )
    except Exception:
        pass
    # 興櫃常見漏網：ISIN 解析失敗時仍能打到名稱
    with get_db_connection(db_path) as conn:
        conn.execute(
            """INSERT OR IGNORE INTO stock_directory (stock_id, stock_name, market)
               VALUES ('3595', '山太士', 'EM');"""
        )



def add_to_watchlist(db_path: str, user_id: str, stock_code: str, stock_name: str = "") -> None:
    ensure_core_schema(db_path)
    code = str(stock_code).strip()
    name = (stock_name or "").strip()
    if not name or name == code:
        hits = lookup_stocks(db_path, code, limit=1)
        if hits:
            name = hits[0].get("stock_name") or code
    try:
        from config import taipei_now

        now = taipei_now().isoformat(timespec="seconds")
    except Exception:
        now = datetime.now().isoformat(timespec="seconds")
    with get_db_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO user_watchlist (user_id, stock_code, stock_name, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, stock_code) DO UPDATE SET stock_name=excluded.stock_name;
            """,
            (str(user_id), code, name or code, now),
        )


def remove_from_watchlist(db_path: str, user_id: str, stock_code: str) -> bool:
    """從自選觀察清單刪掉這一檔。回傳是否真的刪到列。"""
    ensure_core_schema(db_path)
    code = str(stock_code or "").strip()
    if not code:
        return False
    with get_db_connection(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM user_watchlist WHERE user_id = ? AND stock_code = ?;",
            (str(user_id), code),
        )
        return int(cur.rowcount or 0) > 0


def touch_tg_user(db_path: str, user_id: str, display_name: str = "") -> None:
    """記錄曾與 Bot 互動的 Telegram 使用者，供排程為每人更新 AI 模擬倉。"""
    uid = str(user_id or "").strip()
    if not uid:
        return
    ensure_core_schema(db_path)
    now = datetime.now().isoformat(timespec="seconds")
    name = str(display_name or "").strip()
    with get_db_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO tg_users (user_id, display_name, first_seen, last_seen)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                display_name=CASE WHEN excluded.display_name!='' THEN excluded.display_name ELSE tg_users.display_name END,
                last_seen=excluded.last_seen;
            """,
            (uid, name, now, now),
        )


def list_tg_user_ids(db_path: str) -> List[str]:
    """所有曾用 Bot 的 Telegram uid（持股／觀察／成交紀錄也算）。"""
    ensure_core_schema(db_path)
    ids: set[str] = set()
    with get_db_connection(db_path, write=False) as conn:
        for sql in (
            "SELECT user_id FROM tg_users;",
            "SELECT user_id FROM user_holdings;",
            "SELECT user_id FROM user_watchlist;",
            "SELECT user_id FROM user_trade_logs;",
        ):
            try:
                for row in conn.execute(sql):
                    uid = str(row[0] or "").strip()
                    if uid and not uid.startswith("ai_") and uid != "wayne_ai":
                        ids.add(uid)
            except sqlite3.OperationalError:
                pass
    return sorted(ids)


# 公開 GitHub Release zip 不准帶走的表。行情／財報／海選名單／飆大公開文 overlay 留著；持股／觀察／成交／AI 倉／話筒帳號清掉。
PRIVATE_USER_TABLES: tuple[str, ...] = (
    "tg_users",
    "user_watchlist",
    "user_holdings",
    "user_trade_logs",
    "user_states",
    "tg_actor_pending",
    "user_funds",
    "user_positions",
    "user_watchlists",
    "trade_logs",
    "trade_history",
    "simulated_positions",
    "ai_params",
    "ai_nav_log",
    "ai_fills",
    "ai_lessons",
    "tg_issue_reports",
    "tg_bot_outbound",
    # PR 6D-3K：個人自選筆記／持股快照與 WebAuthn 認證表，公開 Release zip 必須剔除。
    "user_watchlist_notes",
    "user_entry_snapshots",
    "user_webauthn_credentials",
    "user_webauthn_challenges",
    "user_auth_sessions",
)


def strip_private_user_data(db_path: str | None = None, *, vacuum: bool = True) -> Dict[str, int]:
    """清空私人表，行情不動。給公開 zip 用；不要對 Render 正式碟跑。"""
    path = str(db_path or DEFAULT_DB_PATH)
    deleted: Dict[str, int] = {}
    if not os.path.isfile(path):
        return deleted
    with get_db_connection(path) as conn:
        names = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        for table in PRIVATE_USER_TABLES:
            if table not in names:
                continue
            n = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] or 0)
            conn.execute(f"DELETE FROM {table}")
            deleted[table] = n
        conn.commit()
    if vacuum:
        conn = sqlite3.connect(path)
        try:
            conn.execute("VACUUM")
        finally:
            conn.close()
    return deleted


def _table_dicts(db_path: str, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    try:
        with get_db_connection(db_path, write=False) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]
    except sqlite3.OperationalError:
        return []


def export_private_user_payload(db_path: str, user_id: str) -> Dict[str, Any]:
    """某一 uid 的持股／觀察／成交／AI 倉。給私人備份；不要上傳 GitHub Release。"""
    uid = str(user_id or "").strip()
    ai_uid = f"ai_{uid}" if uid and not uid.startswith("ai_") else uid
    return {
        "user_id": uid,
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "watchlist": get_user_watchlist(db_path, uid) if uid else [],
        "holdings": get_user_portfolio(db_path, uid) if uid else [],
        "trades": _table_dicts(
            db_path,
            "SELECT * FROM user_trade_logs WHERE user_id=? ORDER BY id",
            (uid,),
        ),
        "issue_reports": _table_dicts(
            db_path,
            "SELECT * FROM tg_issue_reports WHERE user_id=? ORDER BY id",
            (uid,),
        ),
        "pending_steps": _table_dicts(
            db_path,
            "SELECT * FROM tg_actor_pending WHERE user_id=? ORDER BY updated_at",
            (uid,),
        ),
        "ai_desk": {
            "user_id": ai_uid,
            "funds": _table_dicts(
                db_path,
                "SELECT * FROM user_funds WHERE user_id=?",
                (ai_uid,),
            ),
            "positions": _table_dicts(
                db_path,
                "SELECT * FROM user_positions WHERE user_id=?",
                (ai_uid,),
            ),
            "fills": _table_dicts(
                db_path,
                "SELECT * FROM ai_fills WHERE user_id=? ORDER BY id",
                (ai_uid,),
            ),
            "lessons": _table_dicts(
                db_path,
                "SELECT * FROM ai_lessons WHERE user_id=? ORDER BY as_of",
                (ai_uid,),
            ),
            "nav_log": _table_dicts(
                db_path,
                "SELECT * FROM ai_nav_log WHERE user_id=? ORDER BY date",
                (ai_uid,),
            ),
        },
    }


def get_user_portfolio(db_path: str, user_id: str) -> List[Dict[str, Any]]:
    ensure_core_schema(db_path)
    with get_db_connection(db_path, write=False) as conn:
        rows = conn.execute(
            "SELECT stock_code, stock_name, shares, cost_price FROM user_holdings WHERE user_id = ?;",
            (str(user_id),),
        ).fetchall()
        return [dict(r) for r in rows]


def add_to_portfolio(
    db_path: str, user_id: str, stock_code: str, stock_name: str, shares: float, cost_price: float
) -> None:
    ensure_core_schema(db_path)
    now = datetime.now().isoformat(timespec="seconds")
    with get_db_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO user_holdings (user_id, stock_code, stock_name, shares, cost_price, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, stock_code) DO UPDATE SET
                shares=user_holdings.shares + excluded.shares,
                cost_price=(
                    (user_holdings.shares * user_holdings.cost_price + excluded.shares * excluded.cost_price)
                    / NULLIF(user_holdings.shares + excluded.shares, 0)
                ),
                stock_name=excluded.stock_name,
                updated_at=excluded.updated_at;
            """,
            (str(user_id), str(stock_code).strip(), stock_name or stock_code, float(shares), float(cost_price), now),
        )


def sell_from_holdings(
    db_path: str, user_id: str, stock_code: str, shares: float, price: float
) -> SellResult:
    """從 user_holdings 賣出（與買入紀錄同一張表）。"""
    ensure_core_schema(db_path)
    code = str(stock_code).strip()
    with get_db_connection(db_path) as conn:
        row = conn.execute(
            "SELECT shares, cost_price, stock_name FROM user_holdings WHERE user_id=? AND stock_code=?;",
            (str(user_id), code),
        ).fetchone()
        if not row:
            return SellResult(message=f"持股裡沒有 {code}")
        held = float(row["shares"] or 0)
        cost = float(row["cost_price"] or 0)
        name = row["stock_name"] or code
        sell_n = held if shares <= 0 or shares >= held else float(shares)
        px = float(price)
        pnl = (px - cost) * sell_n * 1000.0
        pnl_pct = ((px - cost) / cost * 100.0) if cost > 0 else 0.0
        remain = held - sell_n
        now = datetime.now().isoformat(timespec="seconds")
        if remain <= 1e-9:
            conn.execute(
                "DELETE FROM user_holdings WHERE user_id=? AND stock_code=?;",
                (str(user_id), code),
            )
        else:
            conn.execute(
                "UPDATE user_holdings SET shares=?, updated_at=? WHERE user_id=? AND stock_code=?;",
                (remain, now, str(user_id), code),
            )
        from tg_layout import holdings_qty_text

        msg = (
            f"已賣出 {code} {name} {holdings_qty_text(sell_n)} @ {px}，"
            f"估損益 {pnl:+.0f}（成本 {cost}）"
        )
        return SellResult(
            message=msg,
            ok=True,
            stock_code=code,
            stock_name=name,
            lots=sell_n,
            price=px,
            cost_price=cost,
            realized_pnl=round(pnl, 2),
            pnl_pct=round(pnl_pct, 2),
        )


# ==============================================================================
# 靜態股票對照表 (stock_map.json) 快取與注入介面
# ==============================================================================
def inject_stock_map(stock_data: Dict[str, Any]) -> None:
    """
    手動注入股票對照表記憶體快取（支援動態注入、外部設定或單元測試）
    """
    global _STOCK_MAP_CACHE
    with _STOCK_MAP_LOCK:
        _STOCK_MAP_CACHE = stock_data.copy()


def load_stock_map(json_path: str = "stock_map.json", force_reload: bool = False) -> Dict[str, Any]:
    """
    讀取靜態對照表 stock_map.json 並寫入全域記憶體快取
    :param json_path: stock_map.json 檔案路徑
    :param force_reload: 是否強制重新從磁碟讀取
    :return: 股票代號與名稱/詳細資訊對照字典
    """
    global _STOCK_MAP_CACHE
    with _STOCK_MAP_LOCK:
        if _STOCK_MAP_CACHE and not force_reload:
            return _STOCK_MAP_CACHE

        if os.path.exists(json_path):
            try:
                with open(json_path, "r", encoding="utf-8") as f:
                    _STOCK_MAP_CACHE = json.load(f)
            except Exception as e:
                log_system_error(
                    module_name="wayne_db.load_stock_map",
                    error_message=f"讀取 {json_path} 失敗: {str(e)}",
                    stack_trace=traceback.format_exc()
                )
                _STOCK_MAP_CACHE = {}
        else:
            _STOCK_MAP_CACHE = {}
        return _STOCK_MAP_CACHE


def get_stock_name(stock_id: str, default: Optional[str] = None) -> str:
    """
    依股票代號從快取中取得股票名稱，若無則返回預設值或代號本身
    """
    with _STOCK_MAP_LOCK:
        item = _STOCK_MAP_CACHE.get(str(stock_id))
        if isinstance(item, str):
            return item
        elif isinstance(item, dict) and "name" in item:
            return str(item["name"])
        return default if default is not None else str(stock_id)


def get_all_cached_stocks() -> Dict[str, Any]:
    """
    取得目前記憶體中的全量股票對照快取副本
    """
    with _STOCK_MAP_LOCK:
        return _STOCK_MAP_CACHE.copy()


# ==============================================================================
# 業務 CRUD 操作封裝函式
# ==============================================================================

# --- 1. user_states 操作 ---
def upsert_user_state(user_id: str, platform: str, state: str, db_path: str = DEFAULT_DB_PATH) -> None:
    """
    新增或更新使用者的對話狀態
    """
    now_str = datetime.now().isoformat()
    sql = """
    INSERT INTO user_states (user_id, platform, state, updated_at)
    VALUES (?, ?, ?, ?)
    ON CONFLICT(user_id, platform) DO UPDATE SET
        state = excluded.state,
        updated_at = excluded.updated_at;
    """
    with get_db_connection(db_path) as conn:
        conn.execute(sql, (str(user_id), platform, state, now_str))


def get_user_state(user_id: str, platform: str, db_path: str = DEFAULT_DB_PATH) -> Optional[Dict[str, Any]]:
    """
    查詢指定使用者在指定平台的對話狀態
    """
    sql = "SELECT user_id, platform, state, updated_at FROM user_states WHERE user_id = ? AND platform = ?;"
    with get_db_connection(db_path) as conn:
        cursor = conn.execute(sql, (str(user_id), platform))
        row = cursor.fetchone()
        return dict(row) if row else None


# --- 2. cached_data 操作 ---
def set_cached_data(
    chapter_id: str,
    title: str,
    content: Union[str, Dict, List],
    is_valid: int = 1,
    db_path: str = DEFAULT_DB_PATH
) -> None:
    """
    快取章節或結構化分析內容 (若為 dict/list 則自動轉為 JSON 字串存儲)
    """
    content_str = json.dumps(content, ensure_ascii=False) if not isinstance(content, str) else content
    now_str = datetime.now().isoformat()
    sql = """
    INSERT INTO cached_data (chapter_id, title, content, is_valid, created_at)
    VALUES (?, ?, ?, ?, ?)
    ON CONFLICT(chapter_id) DO UPDATE SET
        title = excluded.title,
        content = excluded.content,
        is_valid = excluded.is_valid,
        created_at = excluded.created_at;
    """
    with get_db_connection(db_path) as conn:
        conn.execute(sql, (chapter_id, title, content_str, int(is_valid), now_str))


def get_cached_data(chapter_id: str, db_path: str = DEFAULT_DB_PATH) -> Optional[Dict[str, Any]]:
    """
    取得快取內容，並嘗試反序列化 parsed_content
    """
    sql = "SELECT chapter_id, title, content, is_valid, created_at FROM cached_data WHERE chapter_id = ? AND is_valid = 1;"
    with get_db_connection(db_path) as conn:
        cursor = conn.execute(sql, (chapter_id,))
        row = cursor.fetchone()
        if not row:
            return None
        res = dict(row)
        try:
            res["parsed_content"] = json.loads(res["content"])
        except Exception:
            res["parsed_content"] = res["content"]
        return res


# --- 3. system_logs 操作 ---
def log_system_error(
    module_name: str,
    error_message: str,
    stack_trace: Optional[str] = None,
    db_path: str = DEFAULT_DB_PATH
) -> int:
    """
    記錄系統例外與錯誤日誌
    """
    now_str = datetime.now().isoformat()
    trace = stack_trace if stack_trace else ""
    sql = """
    INSERT INTO system_logs (module_name, error_message, stack_trace, created_at)
    VALUES (?, ?, ?, ?);
    """
    with get_db_connection(db_path) as conn:
        cursor = conn.execute(sql, (module_name, error_message, trace, now_str))
        return int(cursor.lastrowid)


def get_recent_logs(limit: int = 20, db_path: str = DEFAULT_DB_PATH) -> List[Dict[str, Any]]:
    """
    取得最新的系統錯誤日誌
    """
    sql = "SELECT id, module_name, error_message, stack_trace, created_at FROM system_logs ORDER BY id DESC LIMIT ?;"
    with get_db_connection(db_path) as conn:
        cursor = conn.execute(sql, (int(limit),))
        return [dict(row) for row in cursor.fetchall()]


# --- 4. simulated_positions 操作 (AI 模擬持倉) ---
def add_simulated_position(
    stock_id: str,
    entry_date: str,
    buy_price: float,
    quantity: int,
    strategy_factor: str,
    stop_loss_price: float,
    take_profit_price: float,
    status: str = "holding",
    db_path: str = DEFAULT_DB_PATH
) -> int:
    """
    新增一筆模擬持倉
    """
    now_str = datetime.now().isoformat()
    sql = """
    INSERT INTO simulated_positions (
        stock_id, entry_date, buy_price, quantity,
        strategy_factor, stop_loss_price, take_profit_price,
        status, created_at, updated_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
    """
    with get_db_connection(db_path) as conn:
        cursor = conn.execute(
            sql,
            (
                str(stock_id), entry_date, float(buy_price), int(quantity),
                strategy_factor, float(stop_loss_price), float(take_profit_price),
                status, now_str, now_str
            )
        )
        return int(cursor.lastrowid)


def get_holding_positions(db_path: str = DEFAULT_DB_PATH) -> List[Dict[str, Any]]:
    """
    取得所有處於 holding (持倉中) 狀態的模擬部位
    """
    sql = """
    SELECT id, stock_id, entry_date, buy_price, quantity,
           strategy_factor, stop_loss_price, take_profit_price,
           status, created_at, updated_at
    FROM simulated_positions
    WHERE status = 'holding'
    ORDER BY entry_date DESC, id DESC;
    """
    with get_db_connection(db_path) as conn:
        cursor = conn.execute(sql)
        return [dict(row) for row in cursor.fetchall()]


def close_simulated_position(position_id: int, db_path: str = DEFAULT_DB_PATH) -> bool:
    """
    將模擬持倉狀態更新為 closed (已平倉)
    """
    now_str = datetime.now().isoformat()
    sql = "UPDATE simulated_positions SET status = 'closed', updated_at = ? WHERE id = ?;"
    with get_db_connection(db_path) as conn:
        cursor = conn.execute(sql, (now_str, int(position_id)))
        return bool(cursor.rowcount > 0)


# --- 5. trade_history 操作 (覆盤交易表) ---
def record_trade_history(
    stock_id: str,
    buy_date: str,
    sell_date: str,
    buy_price: float,
    sell_price: float,
    return_rate: float,
    exit_reason: str,
    review_analysis: str,
    db_path: str = DEFAULT_DB_PATH
) -> int:
    """
    記錄一筆已平倉的歷史交易覆盤數據
    """
    now_str = datetime.now().isoformat()
    sql = """
    INSERT INTO trade_history (
        stock_id, buy_date, sell_date, buy_price, sell_price,
        return_rate, exit_reason, review_analysis, created_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
    """
    with get_db_connection(db_path) as conn:
        cursor = conn.execute(
            sql,
            (
                str(stock_id), buy_date, sell_date, float(buy_price), float(sell_price),
                float(return_rate), exit_reason, review_analysis, now_str
            )
        )
        return int(cursor.lastrowid)


def get_trade_history(limit: int = 50, db_path: str = DEFAULT_DB_PATH) -> List[Dict[str, Any]]:
    """
    取得歷史覆盤交易紀錄清單
    """
    sql = """
    SELECT trade_id, stock_id, buy_date, sell_date, buy_price, sell_price,
           return_rate, exit_reason, review_analysis, created_at
    FROM trade_history
    ORDER BY sell_date DESC, trade_id DESC
    LIMIT ?;
    """
    with get_db_connection(db_path) as conn:
        cursor = conn.execute(sql, (int(limit),))
        return [dict(row) for row in cursor.fetchall()]


# ==============================================================================
# Google Colab / 本地獨立驗證腳本
# ==============================================================================
if __name__ == "__main__":
    import concurrent.futures

    # 指定測試資料庫路徑 (支援 Colab /tmp 或本地目錄)
    TEST_DB = "/tmp/wayne_trading_test.db" if os.path.exists("/tmp") else "wayne_trading_test.db"
    
    # 清理舊測試檔
    if os.path.exists(TEST_DB):
        os.remove(TEST_DB)
    for ext in ["-wal", "-shm"]:
        if os.path.exists(TEST_DB + ext):
            os.remove(TEST_DB + ext)

    print("=" * 65)
    print("🚀 [WayneBot Phase 1] 開始執行資料庫與資料結構模組驗證")
    print("=" * 65)

    # 1. 初始化資料庫與資料表建立
    print("\n[Step 1] 初始化資料庫並建立 5 張核心資料表...")
    init_database(TEST_DB)
    print("✅ 資料庫初始化完成，5 張資料表建立成功。")

    # 2. 驗證 SQLite PRAGMA 配置 (WAL 模式)
    print("\n[Step 2] 驗證 SQLite PRAGMA WAL 模式配置...")
    with get_db_connection(TEST_DB) as conn:
        c = conn.cursor()
        c.execute("PRAGMA journal_mode;")
        journal_mode = c.fetchone()[0]
        c.execute("PRAGMA synchronous;")
        sync_mode = c.fetchone()[0]
        print(f"  - journal_mode: {str(journal_mode).upper()} (預期: WAL)")
        print(f"  - synchronous : {sync_mode} (1=NORMAL, 預期: 1)")
        assert str(journal_mode).upper() == "WAL", "WAL 模式配置失敗！"
        assert sync_mode == 1, "Synchronous 模式配置失敗！"
    print("✅ PRAGMA WAL 模式與同步模式驗證通過。")

    # 3. 測試 1: user_states 狀態寫入與更新
    print("\n[Step 3] 測試 user_states 狀態寫入與更新 (Upsert)...")
    upsert_user_state(user_id="U888001", platform="Telegram", state="AWAITING_STOCK_CODE", db_path=TEST_DB)
    state1 = get_user_state(user_id="U888001", platform="Telegram", db_path=TEST_DB)
    print(f"  - 初始寫入狀態: {state1}")
    upsert_user_state(user_id="U888001", platform="Telegram", state="VIEWING_POSITIONS", db_path=TEST_DB)
    state2 = get_user_state(user_id="U888001", platform="Telegram", db_path=TEST_DB)
    print(f"  - 更新後狀態: {state2}")
    assert state2 is not None and state2["state"] == "VIEWING_POSITIONS"
    print("✅ user_states 模組驗證通過。")

    # 4. 測試 2: cached_data 結構化內容快取
    print("\n[Step 4] 測試 cached_data 結構化分析內容快取...")
    sample_analysis = {
        "pattern": "頭肩底頸線突破",
        "resistance": 450.0,
        "support": 412.0,
        "chip_analysis": {"foreign_investor": "連三買", "investment_trust": "買超放大"}
    }
    set_cached_data(
        chapter_id="CHP_2383_20260821",
        title="台光電型態與籌碼分析",
        content=sample_analysis,
        is_valid=1,
        db_path=TEST_DB
    )
    cache_res = get_cached_data("CHP_2383_20260821", db_path=TEST_DB)
    print(f"  - 快取讀取標題: {cache_res['title']}")
    print(f"  - 解析後籌碼指標: {cache_res['parsed_content']['chip_analysis']}")
    assert cache_res["parsed_content"]["resistance"] == 450.0
    print("✅ cached_data 模組驗證通過。")

    # 5. 測試 3: system_logs 異常堆疊記錄
    print("\n[Step 5] 測試 system_logs 系統日誌寫入...")
    try:
        raise ZeroDivisionError("模擬量化指標計算除以零異常")
    except Exception as ex:
        log_id = log_system_error(
            module_name="indicators.kd",
            error_message=str(ex),
            stack_trace=traceback.format_exc(),
            db_path=TEST_DB
        )
        print(f"  - 成功記錄錯誤日誌 ID: {log_id}")
    logs = get_recent_logs(limit=1, db_path=TEST_DB)
    print(f"  - 最新錯誤訊息: {logs[0]['error_message']}")
    assert "除以零" in logs[0]["error_message"]
    print("✅ system_logs 模組驗證通過。")

    # 6. 測試 4: simulated_positions (AI 模擬持倉)
    print("\n[Step 6] 測試 simulated_positions AI 模擬持倉新增與平倉...")
    pos_id = add_simulated_position(
        stock_id="2383",
        entry_date="2026-08-21",
        buy_price=415.5,
        quantity=2,
        strategy_factor="破底翻+頭肩底頸線突破+外資連三買",
        stop_loss_price=398.0,
        take_profit_price=460.0,
        status="holding",
        db_path=TEST_DB
    )
    print(f"  - 新增模擬持倉成功，持倉 ID: {pos_id}")
    holdings = get_holding_positions(db_path=TEST_DB)
    print(f"  - 當前持倉檔數: {len(holdings)}，標的: {holdings[0]['stock_id']}，買進價: {holdings[0]['buy_price']}")
    assert len(holdings) == 1 and holdings[0]["stock_id"] == "2383"
    
    # 模擬平倉更新
    close_success = close_simulated_position(pos_id, db_path=TEST_DB)
    holdings_after = get_holding_positions(db_path=TEST_DB)
    print(f"  - 平倉執行狀態: {close_success}，平倉後持倉檔數: {len(holdings_after)}")
    assert len(holdings_after) == 0
    print("✅ simulated_positions 模組驗證通過。")

    # 7. 測試 5: trade_history (覆盤交易表)
    print("\n[Step 7] 測試 trade_history 覆盤交易寫入與查詢...")
    trade_id = record_trade_history(
        stock_id="2383",
        buy_date="2026-08-10",
        sell_date="2026-08-21",
        buy_price=415.5,
        sell_price=462.0,
        return_rate=11.19,
        exit_reason="觸及波段滿足點停利出場",
        review_analysis="進場時機精準踩在頸線回測確認點，持有期間量能健康放大，紀律停利達成。",
        db_path=TEST_DB
    )
    print(f"  - 覆盤交易紀錄新增成功，Trade ID: {trade_id}")
    trades = get_trade_history(limit=5, db_path=TEST_DB)
    print(f"  - 歷史交易報酬率: {trades[0]['return_rate']}%，出場原因: {trades[0]['exit_reason']}")
    assert trades[0]["return_rate"] == 11.19
    print("✅ trade_history 模組驗證通過。")

    # 8. 測試 6: stock_map 快取與注入介面
    print("\n[Step 8] 測試 stock_map 快取注入與名稱查詢...")
    mock_stock_map = {
        "2330": {"name": "台積電", "market": "上市", "sector": "半導體"},
        "2383": {"name": "台光電", "market": "上市", "sector": "電子零組件"},
        "3035": {"name": "智原", "market": "上市", "sector": "半導體/IP"},
        "2344": "華邦電"
    }
    inject_stock_map(mock_stock_map)
    print(f"  - 查詢 2330 名稱: {get_stock_name('2330')}")
    print(f"  - 查詢 2383 名稱: {get_stock_name('2383')}")
    print(f"  - 查詢 2344 名稱: {get_stock_name('2344')}")
    print(f"  - 查詢 未收錄標的 9999: {get_stock_name('9999')}")
    assert get_stock_name("2383") == "台光電"
    assert get_stock_name("2344") == "華邦電"
    assert get_stock_name("9999") == "9999"
    print("✅ stock_map 模組驗證通過。")

    # 9. 測試 7: 多執行緒高併發讀寫測試
    print("\n[Step 9] 執行多執行緒高併發讀寫測試 (模擬 Telegram / LINE 同步併發存取)...")
    def worker_task(thread_id: int):
        log_system_error(f"worker_{thread_id}", f"併發測試訊息 {thread_id}", db_path=TEST_DB)
        upsert_user_state(f"user_{thread_id}", "Telegram", f"STATE_{thread_id}", db_path=TEST_DB)
        get_user_state(f"user_{thread_id}", "Telegram", db_path=TEST_DB)
        get_holding_positions(db_path=TEST_DB)
        return True

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
        futures = [executor.submit(worker_task, i) for i in range(30)]
        results = [f.result() for f in concurrent.futures.as_completed(futures)]

    assert all(results) and len(results) == 30
    print("✅ 30 筆併發讀寫任務全部順利完成，無資料庫鎖死 (Lock) 情況。")

    print("\n" + "=" * 65)
    print("🎉 [WayneBot Phase 1] 所有資料庫模組與資料結構測試全部驗證通過！")
    print("=" * 65)
