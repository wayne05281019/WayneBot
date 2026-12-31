# -*- coding: utf-8 -*-
"""schema 版本與遷移。

在這之前，schema 是靠散在各處的 CREATE TABLE IF NOT EXISTS 加上臨時的
PRAGMA/ALTER 檢查演進的，而且好幾處包在 except Exception: pass 裡：
升級到底做了什麼、有沒有成功，事後查不出來，失敗也只會在很久之後
以奇怪的查詢錯誤浮現。

這裡把演進變成有版本、有記錄、失敗會講話的東西：

* 每個遷移都寫成可重複執行（先問 PRAGMA 再動手）。既有生產庫已經被
  舊的即時 ALTER 補過欄位，第一次跑到這裡會是無動作但仍記上版本，
  等於自動完成 baseline，不需要手動標記。
* 每個遷移各自一個 transaction，失敗就往外丟並指出是哪一號，
  不再靜默跳過。
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3
from datetime import datetime
from typing import Any, Callable, Dict, List, Tuple

logger = logging.getLogger(__name__)


def _columns(conn: sqlite3.Connection, table: str) -> set:
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return bool(row)


def _add_columns(conn: sqlite3.Connection, table: str, specs: Tuple[Tuple[str, str], ...]) -> None:
    """表還不存在就跳過——建表歸 ensure_core_schema，這裡只管演進。"""
    if not _table_exists(conn, table):
        return
    have = _columns(conn, table)
    for name, spec in specs:
        if name not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {spec}")


def _m001_daily_quotes_lineage(conn: sqlite3.Connection) -> None:
    _add_columns(
        conn,
        "daily_quotes",
        (("source", "TEXT DEFAULT ''"), ("fetched_at", "TEXT DEFAULT ''")),
    )


def _m002_sector_flow_top_sell(conn: sqlite3.Connection) -> None:
    _add_columns(
        conn,
        "daily_sector_flow",
        (
            ("top_sell_id", "TEXT DEFAULT ''"),
            ("top_sell_name", "TEXT DEFAULT ''"),
            ("top_sell_three", "INTEGER DEFAULT 0"),
        ),
    )


def _m003_ai_fills_user_id(conn: sqlite3.Connection) -> None:
    _add_columns(conn, "ai_fills", (("user_id", "TEXT DEFAULT 'wayne_ai'"),))


def _m004_ai_nav_log_user_id(conn: sqlite3.Connection) -> None:
    _add_columns(conn, "ai_nav_log", (("user_id", "TEXT DEFAULT 'wayne_ai'"),))


def _m005_ops_watchdog_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ops_heartbeat (
            kind TEXT PRIMARY KEY,
            beat_at TEXT NOT NULL,
            note TEXT DEFAULT ''
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ops_alerts (
            kind TEXT NOT NULL,
            run_date TEXT NOT NULL,
            alerted_at TEXT NOT NULL,
            PRIMARY KEY (kind, run_date)
        );
        """
    )


def _m006_clear_journal_holdings(conn: sqlite3.Connection) -> None:
    """手記持股一次清空。觀察清單／AI 模擬倉不動。只跑一次。"""
    if not _table_exists(conn, "user_holdings"):
        return
    conn.execute("DELETE FROM user_holdings")


def _m007_official_snapshots(conn: sqlite3.Connection) -> None:
    """本益淨值殖利率、融資融券餘額、暫停當沖。CREATE IF NOT EXISTS，可重跑。"""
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
        CREATE TABLE IF NOT EXISTS daytrade_status (
            stock_id TEXT NOT NULL,
            date TEXT NOT NULL,
            suspended INTEGER NOT NULL DEFAULT 0,
            source TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            PRIMARY KEY (stock_id, date)
        );
        CREATE INDEX IF NOT EXISTS idx_valuation_date ON daily_valuation(date);
        CREATE INDEX IF NOT EXISTS idx_margin_date ON daily_margin(date);
        CREATE INDEX IF NOT EXISTS idx_daytrade_date ON daytrade_status(date, suspended);
        """
    )


def _m008_reset_ai_desk(conn: sqlite3.Connection) -> None:
    """虛擬倉一次清空：50 萬本金重開。手記持股／觀察清單不動。只跑一次。"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ai_users: List[str] = []
    seen: set[str] = set()
    for table in ("user_funds", "user_positions", "trade_logs"):
        if not _table_exists(conn, table):
            continue
        rows = conn.execute(
            f"SELECT user_id FROM {table} WHERE user_id = 'wayne_ai' OR user_id LIKE 'ai_%'"
        ).fetchall()
        for r in rows:
            uid = str(r[0] or "")
            if uid and uid not in seen:
                seen.add(uid)
                ai_users.append(uid)
    for uid in ai_users:
        if _table_exists(conn, "user_positions"):
            conn.execute("DELETE FROM user_positions WHERE user_id=?", (uid,))
        if _table_exists(conn, "trade_logs"):
            conn.execute("DELETE FROM trade_logs WHERE user_id=?", (uid,))
        conn.execute(
            "UPDATE user_funds SET cash=500000, initial_capital=500000, updated_at=? WHERE user_id=?",
            (now, uid),
        )
    if _table_exists(conn, "ai_fills"):
        conn.execute("DELETE FROM ai_fills")
    if _table_exists(conn, "ai_nav_log"):
        conn.execute("DELETE FROM ai_nav_log")
    if _table_exists(conn, "ai_params"):
        conn.execute("DELETE FROM ai_params WHERE k='size_mult' OR k LIKE 'size_mult:%'")
    if _table_exists(conn, "simulated_positions"):
        conn.execute("DELETE FROM simulated_positions")


def _m009_etf_nav_snapshot(conn: sqlite3.Connection) -> None:
    """ETF 前一營業日單位淨值。CREATE IF NOT EXISTS，可重跑。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS etf_nav_snapshot (
            stock_id TEXT NOT NULL,
            date TEXT NOT NULL,
            nav REAL NOT NULL,
            source TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            PRIMARY KEY (stock_id, date)
        );
        CREATE INDEX IF NOT EXISTS idx_etf_nav_date ON etf_nav_snapshot(date);
        """
    )


def _m010_etf_div_event(conn: sqlite3.Connection) -> None:
    """證交所 ETF 收益分配（除息日／每單位金額）。CREATE IF NOT EXISTS，可重跑。"""
    conn.executescript(
        """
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
        CREATE INDEX IF NOT EXISTS idx_etf_div_date ON etf_div_event(ex_date);
        """
    )


def _m011_biaoke_posts(conn: sqlite3.Connection) -> None:
    """飆大公開文 overlay。同一顆行情庫，不是私人表。CREATE IF NOT EXISTS，可重跑。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS biaoke_posts (
            id TEXT PRIMARY KEY,
            n INTEGER NOT NULL DEFAULT 0,
            date TEXT NOT NULL DEFAULT '',
            time TEXT NOT NULL DEFAULT '',
            parent TEXT NOT NULL DEFAULT '',
            layer INTEGER NOT NULL DEFAULT 0,
            kind TEXT NOT NULL DEFAULT 'post',
            tags TEXT NOT NULL DEFAULT '[]',
            text TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_biaoke_posts_date ON biaoke_posts(date, time);
        """
    )


def _m012_minute_bars(conn: sqlite3.Connection) -> None:
    """15／60 分 K 歷史。Yahoo 單次 range 不夠長，開過的檔下次從庫接。CREATE IF NOT EXISTS，可重跑。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS minute_bars (
            stock_id TEXT NOT NULL,
            interval TEXT NOT NULL,
            ts TEXT NOT NULL,
            o REAL NOT NULL,
            h REAL NOT NULL,
            l REAL NOT NULL,
            c REAL NOT NULL,
            v REAL NOT NULL DEFAULT 0,
            source TEXT NOT NULL DEFAULT 'yahoo',
            PRIMARY KEY (stock_id, interval, ts)
        );
        CREATE INDEX IF NOT EXISTS idx_minute_bars_sid_iv ON minute_bars(stock_id, interval, ts);
        """
    )


def _m013_taifex_tick_zips(conn: sqlite3.Connection) -> None:
    """期交所每日成交 zip 已抓過的檔名。週五夜盤柱時間≠zip 檔名日期。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS taifex_tick_zips (
            ymd TEXT PRIMARY KEY,
            n INTEGER,
            updated_at TEXT
        )
        """
    )


def _m014_tg_actor_pending(conn: sqlite3.Connection) -> None:
    """話筒步驟落盤：pending＋飆大短對話，按 actor 分開。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tg_actor_pending (
            actor_key TEXT PRIMARY KEY,
            user_id TEXT NOT NULL DEFAULT '',
            purpose TEXT NOT NULL DEFAULT '',
            hist_json TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_tg_actor_pending_uid ON tg_actor_pending(user_id)"
    )


def _m015_market_margin_daily(conn: sqlite3.Connection) -> None:
    """證交所信用交易統計：大盤融資金額（仟元）前日／今日餘額與增減。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS market_margin_daily (
            date TEXT NOT NULL PRIMARY KEY,
            margin_bal_prev_k INTEGER,
            margin_bal_k INTEGER,
            margin_delta_k INTEGER,
            source TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_market_margin_date ON market_margin_daily(date);
        """
    )


def _m016_sector_flow_daily(conn: sqlite3.Connection) -> None:
    """CMoney 144 鏈五態連續性資金帳本。CREATE IF NOT EXISTS，可重跑。不改既有表。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sector_flow_daily (
            trade_date TEXT NOT NULL,
            chain TEXT NOT NULL,
            stock_count INTEGER NOT NULL DEFAULT 0,
            turnover_twd REAL,
            turnover_share REAL,
            share_ratio_5d REAL,
            adv_ratio REAL,
            excess_ret REAL,
            limit_up_count INTEGER NOT NULL DEFAULT 0,
            flow_state TEXT NOT NULL DEFAULT 'neutral',
            streak_days INTEGER NOT NULL DEFAULT 0,
            heat_slope_3d REAL,
            counter_trend_ignite INTEGER NOT NULL DEFAULT 0,
            leader_symbol TEXT,
            leader_broken INTEGER NOT NULL DEFAULT 0,
            wash_dish_warning INTEGER NOT NULL DEFAULT 0,
            us_anchor_group TEXT,
            us_anchor_ret_3d REAL,
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (trade_date, chain)
        );
        """
    )


def _m017_inst_detail_and_ledger_cols(conn: sqlite3.Connection) -> None:
    """官方法人買賣明細＋下棒 B2 預建表；sector_flow_daily 雙欄冪等補齊。不建 daily_quotes。"""
    conn.executescript(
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
        );
        CREATE TABLE IF NOT EXISTS tdcc_holder_weekly (
            week_date TEXT NOT NULL,
            stock_id TEXT NOT NULL,
            total_holders INTEGER,
            pct_400_plus REAL,
            pct_1000_plus REAL,
            pct_le_10 REAL,
            raw_json TEXT,
            source TEXT,
            updated_at TEXT,
            PRIMARY KEY(week_date, stock_id)
        );
        CREATE TABLE IF NOT EXISTS etf_holdings_snapshot (
            trade_date TEXT NOT NULL,
            etf_id TEXT NOT NULL,
            constituent_id TEXT NOT NULL,
            constituent_name TEXT,
            weight_pct REAL,
            weight_change REAL,
            shares REAL,
            source TEXT,
            updated_at TEXT,
            PRIMARY KEY(trade_date, etf_id, constituent_id)
        );
        CREATE TABLE IF NOT EXISTS fugle_dividends (
            stock_id TEXT NOT NULL,
            ex_date TEXT NOT NULL,
            cash_dividend REAL,
            stock_dividend REAL,
            pay_date TEXT,
            record_date TEXT,
            source TEXT,
            updated_at TEXT,
            PRIMARY KEY(stock_id, ex_date)
        );
        """
    )
    _add_columns(
        conn,
        "sector_flow_daily",
        (("vanguard_symbol", "TEXT"), ("chain_rotation_zh", "TEXT")),
    )


def _m018_personal_ledger_and_tug_eod(conn: sqlite3.Connection) -> None:
    """個人持股進場快照／雲端自選鎖價筆記／收盤拔河定格。不改 user_holdings、daily_quotes。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS user_entry_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            avg_cost REAL NOT NULL,
            shares INTEGER NOT NULL,
            entry_date TEXT,
            market_regime TEXT,
            wave_stage TEXT,
            defense_px REAL,
            invalidation_px REAL,
            confirm_px REAL,
            vwap_at_entry REAL,
            outer_ratio_at_entry REAL,
            note TEXT DEFAULT '',
            status TEXT DEFAULT 'active',
            closed_price REAL,
            closed_at TEXT,
            created_at TEXT,
            updated_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_user_entry_snapshots_status_symbol
            ON user_entry_snapshots(status, symbol);
        CREATE TABLE IF NOT EXISTS user_watchlist_notes (
            symbol TEXT PRIMARY KEY,
            star_level TEXT DEFAULT 'watch',
            custom_group TEXT DEFAULT '',
            custom_industry TEXT DEFAULT '',
            lock_price REAL,
            lock_date TEXT,
            target_review_date TEXT,
            target_pullback_low REAL,
            target_pullback_high REAL,
            target_vol_lots REAL,
            note TEXT DEFAULT '',
            updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS intraday_tug_eod_snapshot (
            trade_date TEXT NOT NULL,
            symbol TEXT NOT NULL,
            outer_ratio REAL,
            inner_ratio REAL,
            net_buy_5m REAL,
            vwap REAL,
            large_buy_cnt INTEGER,
            large_sell_cnt INTEGER,
            close_px REAL,
            source TEXT,
            captured_at TEXT,
            PRIMARY KEY (trade_date, symbol)
        );
        """
    )


def _m019_webauthn_auth_tables(conn: sqlite3.Connection) -> None:
    """Face ID／Passkey 憑證、一次性 challenge、Session 雜湊。不改既有個人五表。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS user_webauthn_credentials (
            credential_id TEXT PRIMARY KEY,
            public_key_b64 TEXT NOT NULL,
            sign_count INTEGER NOT NULL DEFAULT 0,
            transports TEXT DEFAULT '',
            label TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            last_used_at TEXT
        );
        CREATE TABLE IF NOT EXISTS user_webauthn_challenges (
            challenge TEXT PRIMARY KEY,
            purpose TEXT NOT NULL,
            expires_at INTEGER NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS user_auth_sessions (
            token_hash TEXT PRIMARY KEY,
            credential_id TEXT,
            expires_at INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            last_seen_at TEXT
        );
        """
    )


def _m020_personal_userid_and_categories(conn: sqlite3.Connection) -> None:
    """無損補 user_id、重建自選筆記複合主鍵、新增無限分類表。不改行情表。"""
    tmp_name = "user_watchlist_notes_m020_old"
    if _table_exists(conn, tmp_name):
        if _table_exists(conn, "user_watchlist_notes"):
            conn.execute("DROP TABLE user_watchlist_notes")
        conn.execute(f'ALTER TABLE "{tmp_name}" RENAME TO user_watchlist_notes')

    if _table_exists(conn, "user_entry_snapshots"):
        _add_columns(
            conn,
            "user_entry_snapshots",
            (("user_id", "TEXT NOT NULL DEFAULT 'owner'"),),
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_user_entry_snapshots_user_status_symbol "
            "ON user_entry_snapshots(user_id, status, symbol)"
        )

    if _table_exists(conn, "user_watchlist_notes"):
        have = _columns(conn, "user_watchlist_notes")
        sql_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
            ("user_watchlist_notes",),
        ).fetchone()
        sql_text = re.sub(r"\s+", "", str(sql_row[0] or "").upper()) if sql_row else ""
        has_composite = "PRIMARYKEY(USER_ID,SYMBOL)" in sql_text
        if "user_id" not in have or not has_composite:
            infos = list(conn.execute("PRAGMA table_info(user_watchlist_notes)"))
            old_cols = [str(r[1]) for r in infos]
            conn.execute(
                'ALTER TABLE user_watchlist_notes RENAME TO "user_watchlist_notes_m020_old"'
            )
            col_defs = ["user_id TEXT NOT NULL DEFAULT 'owner'"]
            seen = {"user_id"}
            for info in infos:
                name = str(info[1])
                if name in seen:
                    continue
                seen.add(name)
                decl = str(info[2] or "TEXT").strip() or "TEXT"
                notnull = " NOT NULL" if int(info[3] or 0) and name != "symbol" else ""
                default = ""
                if info[4] is not None:
                    default = f" DEFAULT {info[4]}"
                col_defs.append(f'"{name}" {decl}{notnull}{default}')
            if "symbol" not in seen:
                col_defs.append("symbol TEXT NOT NULL")
            conn.execute(
                "CREATE TABLE user_watchlist_notes ("
                + ", ".join(col_defs)
                + ", PRIMARY KEY (user_id, symbol))"
            )
            copy_cols = [c for c in old_cols if c != "user_id"]
            quoted = ", ".join(f'"{c}"' for c in copy_cols)
            conn.execute(
                "INSERT INTO user_watchlist_notes(user_id, "
                + quoted
                + ") SELECT 'owner', "
                + quoted
                + ' FROM "user_watchlist_notes_m020_old"'
            )
            conn.execute('DROP TABLE "user_watchlist_notes_m020_old"')

        _add_columns(
            conn,
            "user_watchlist_notes",
            (
                ("star_level", "TEXT DEFAULT 'watch'"),
                ("custom_group", "TEXT DEFAULT ''"),
                ("custom_industry", "TEXT DEFAULT ''"),
                ("lock_price", "REAL"),
                ("lock_date", "TEXT"),
                ("target_review_date", "TEXT"),
                ("target_pullback_low", "REAL"),
                ("target_pullback_high", "REAL"),
                ("target_vol_lots", "REAL"),
                ("note", "TEXT DEFAULT ''"),
                ("updated_at", "TEXT"),
            ),
        )

    if _table_exists(conn, "user_entry_snapshots"):
        _add_columns(
            conn,
            "user_entry_snapshots",
            (
                ("entry_date", "TEXT"),
                ("market_regime", "TEXT"),
                ("wave_stage", "TEXT"),
                ("defense_px", "REAL"),
                ("invalidation_px", "REAL"),
                ("confirm_px", "REAL"),
                ("vwap_at_entry", "REAL"),
                ("outer_ratio_at_entry", "REAL"),
                ("note", "TEXT DEFAULT ''"),
                ("status", "TEXT DEFAULT 'active'"),
                ("closed_price", "REAL"),
                ("closed_at", "TEXT"),
                ("created_at", "TEXT"),
                ("updated_at", "TEXT"),
            ),
        )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS user_watchlist_categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL DEFAULT 'owner',
            name TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0,
            color TEXT NOT NULL DEFAULT '',
            created_at TEXT,
            updated_at TEXT,
            UNIQUE(user_id, name)
        )
        """
    )
    if _table_exists(conn, "user_watchlist_notes"):
        stamp = datetime.now().isoformat(timespec="seconds")
        conn.execute(
            "INSERT OR IGNORE INTO user_watchlist_categories("
            "user_id, name, sort_order, color, created_at, updated_at"
            ") SELECT DISTINCT user_id, custom_group, 0, '', ?, ? "
            "FROM user_watchlist_notes "
            "WHERE TRIM(COALESCE(custom_group, '')) != ''",
            (stamp, stamp),
        )


MIGRATIONS: Tuple[Tuple[int, str, Callable[[sqlite3.Connection], None]], ...] = (
    (1, "daily_quotes 加 source/fetched_at 溯源", _m001_daily_quotes_lineage),
    (2, "daily_sector_flow 加 top_sell_*", _m002_sector_flow_top_sell),
    (3, "ai_fills 加 user_id", _m003_ai_fills_user_id),
    (4, "ai_nav_log 加 user_id", _m004_ai_nav_log_user_id),
    (5, "排程心跳與告警去重表", _m005_ops_watchdog_tables),
    (6, "清空手記持股", _m006_clear_journal_holdings),
    (7, "官方估值／資券餘額／暫停當沖表", _m007_official_snapshots),
    (8, "清空 AI 虛擬倉並重開 50 萬", _m008_reset_ai_desk),
    (9, "ETF 前一營業日單位淨值", _m009_etf_nav_snapshot),
    (10, "ETF 官方收益分配除息日", _m010_etf_div_event),
    (11, "飆大公開文 overlay 表", _m011_biaoke_posts),
    (12, "15／60 分 K 歷史庫", _m012_minute_bars),
    (13, "期交所成交 zip 已抓紀錄", _m013_taifex_tick_zips),
    (14, "話筒步驟落盤 tg_actor_pending", _m014_tg_actor_pending),
    (15, "大盤融資金額增減（信用交易統計）", _m015_market_margin_daily),
    (16, "sector_flow_daily 五態連續性資金帳本", _m016_sector_flow_daily),
    (17, "daily_inst_detail 與 sector_flow_daily 雙欄", _m017_inst_detail_and_ledger_cols),
    (18, "個人持股快照／雲端自選筆記／收盤拔河定格", _m018_personal_ledger_and_tug_eod),
    (19, "WebAuthn 憑證／challenge／Session 雜湊", _m019_webauthn_auth_tables),
    (20, "個人帳本 user_id 無損隔離與無限分類表", _m020_personal_userid_and_categories),
)

LATEST_VERSION = max(v for v, _, _ in MIGRATIONS)


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.execute("PRAGMA busy_timeout=10000;")
    return conn


def ensure_migration_table(db_path: str) -> None:
    conn = _connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                applied_at TEXT NOT NULL
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


def applied_versions(db_path: str) -> List[int]:
    path = str(db_path or "").strip()
    if not path or not os.path.isfile(path):
        return []
    try:
        conn = _connect(path)
        try:
            if not _table_exists(conn, "schema_migrations"):
                return []
            return [
                int(r[0])
                for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")
            ]
        finally:
            conn.close()
    except sqlite3.Error:
        return []


def current_version(db_path: str) -> int:
    versions = applied_versions(db_path)
    return max(versions) if versions else 0


def pending_migrations(db_path: str) -> List[Tuple[int, str]]:
    done = set(applied_versions(db_path))
    return [(v, name) for v, name, _ in MIGRATIONS if v not in done]


def run_migrations(db_path: str) -> Dict[str, Any]:
    """套用未執行的遷移。失敗會往外丟，並指出卡在哪一號。"""
    path = str(db_path or "").strip()
    if not path:
        return {"applied": [], "version": 0}

    ensure_migration_table(path)
    done = set(applied_versions(path))
    applied: List[int] = []

    for version, name, fn in MIGRATIONS:
        if version in done:
            continue
        conn = _connect(path)
        try:
            fn(conn)
            conn.execute(
                "INSERT OR REPLACE INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
                (version, name, datetime.now().isoformat(timespec="seconds")),
            )
            conn.commit()
            applied.append(version)
            logger.info("schema 遷移 %s 完成：%s", version, name)
        except Exception as exc:
            conn.rollback()
            raise RuntimeError(f"schema 遷移 {version}（{name}）失敗：{exc}") from exc
        finally:
            conn.close()

    return {"applied": applied, "version": current_version(path)}


def schema_health(db_path: str) -> Dict[str, Any]:
    """給 /inventory 與巡檢：版本、待辦遷移、建表時被吞掉的錯。"""
    path = str(db_path or "").strip()
    if not path or not os.path.isfile(path):
        return {
            "ok": False,
            "version": 0,
            "latest": LATEST_VERSION,
            "pending": [],
            "reason": "資料庫不存在",
        }
    version = current_version(path)
    pending = pending_migrations(path)
    # 開機偶發 lock 會永遠卡在記憶體 schema_errors；巡檢時再試一次清掉。
    _recover_transient_schema_errors(path)
    errors = schema_errors(path)
    reasons = []
    if pending:
        reasons.append("待套用遷移 " + "、".join(str(v) for v, _ in pending))
    if errors:
        reasons.append("建表失敗 " + "、".join(sorted(errors)))
    return {
        "ok": not reasons,
        "version": version,
        "latest": LATEST_VERSION,
        "pending": [{"version": v, "name": n} for v, n in pending],
        "errors": errors,
        "reasons": reasons,
    }


def _is_transient_lock_message(msg: str) -> bool:
    text = str(msg or "").lower()
    return "database is locked" in text or "database is busy" in text


def _recover_transient_schema_errors(db_path: str) -> None:
    """只重跑「database is locked／busy」的步驟；真缺模組仍保留紅燈。"""
    path = str(db_path or "").strip()
    errors = schema_errors(path)
    if not errors:
        return
    lock_steps = [s for s, m in errors.items() if _is_transient_lock_message(m)]
    if not lock_steps:
        return
    try:
        from wayne_db import _schema_steps, normalize_quote_hygiene
    except Exception:
        return
    step_map = dict(_schema_steps())
    step_map.setdefault("quote_hygiene", normalize_quote_hygiene)
    for step in lock_steps:
        fn = step_map.get(step)
        if fn is None:
            continue
        try:
            fn(path)
            clear_schema_error(path, step)
        except Exception as exc:
            record_schema_error(path, step, str(exc))


# ensure_core_schema 呼叫各模組建表時的失敗紀錄。維持開機不中斷，
# 但不能像以前那樣 except Exception: pass 完全消音。
_SCHEMA_ERRORS: Dict[str, Dict[str, str]] = {}


def record_schema_error(db_path: str, step: str, error: str) -> None:
    _SCHEMA_ERRORS.setdefault(str(db_path or ""), {})[str(step)] = str(error)
    logger.warning("schema 步驟 %s 失敗：%s", step, error)


def clear_schema_error(db_path: str, step: str) -> None:
    _SCHEMA_ERRORS.get(str(db_path or ""), {}).pop(str(step), None)


def schema_errors(db_path: str) -> Dict[str, str]:
    return dict(_SCHEMA_ERRORS.get(str(db_path or ""), {}))
