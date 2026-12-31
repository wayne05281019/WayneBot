"""PR 6D-3K：PRIVATE_USER_TABLES 必須含個人筆記／持股快照／WebAuthn 認證表。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from wayne_db import PRIVATE_USER_TABLES, strip_private_user_data

PR_6D3K_TABLES = (
    "user_watchlist_notes",
    "user_entry_snapshots",
    "user_webauthn_credentials",
    "user_webauthn_challenges",
    "user_auth_sessions",
)

LEGACY_PRIVATE_TABLES = (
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
)


def test_private_user_tables_lists_legacy_and_6d3k_names():
    for name in LEGACY_PRIVATE_TABLES:
        assert name in PRIVATE_USER_TABLES, name
    for name in PR_6D3K_TABLES:
        assert name in PRIVATE_USER_TABLES, name


def test_strip_skips_missing_6d3k_tables(tmp_path):
    db = str(tmp_path / "old.db")
    conn = sqlite3.connect(db)
    try:
        conn.execute("CREATE TABLE daily_quotes (stock_id TEXT, close REAL)")
        conn.execute("INSERT INTO daily_quotes VALUES ('2330', 500)")
        conn.commit()
    finally:
        conn.close()
    deleted = strip_private_user_data(db, vacuum=False)
    for name in PR_6D3K_TABLES:
        assert name not in deleted
    conn = sqlite3.connect(db)
    try:
        n = conn.execute("SELECT COUNT(*) FROM daily_quotes").fetchone()[0]
    finally:
        conn.close()
    assert n == 1


def test_strip_clears_6d3k_tables_when_present(tmp_path):
    db = str(tmp_path / "mkt.db")
    conn = sqlite3.connect(db)
    try:
        conn.execute("CREATE TABLE daily_quotes (stock_id TEXT, close REAL)")
        conn.execute("INSERT INTO daily_quotes VALUES ('2330', 500)")
        conn.execute(
            "CREATE TABLE user_watchlist_notes (user_id TEXT, stock_code TEXT, note TEXT)"
        )
        conn.execute(
            "INSERT INTO user_watchlist_notes VALUES ('9001','2330','自選筆記機密')"
        )
        conn.execute(
            "CREATE TABLE user_entry_snapshots (user_id TEXT, stock_code TEXT, qty INTEGER)"
        )
        conn.execute("INSERT INTO user_entry_snapshots VALUES ('9001','2330',1000)")
        conn.execute(
            "CREATE TABLE user_webauthn_credentials (credential_id TEXT, public_key_b64 TEXT)"
        )
        conn.execute(
            "INSERT INTO user_webauthn_credentials VALUES ('cred-secret','pk-secret')"
        )
        conn.execute(
            "CREATE TABLE user_webauthn_challenges (challenge TEXT, purpose TEXT)"
        )
        conn.execute(
            "INSERT INTO user_webauthn_challenges VALUES ('chal-secret','login')"
        )
        conn.execute(
            "CREATE TABLE user_auth_sessions (token_hash TEXT, credential_id TEXT)"
        )
        conn.execute(
            "INSERT INTO user_auth_sessions VALUES ('sess-secret','cred-secret')"
        )
        conn.commit()
    finally:
        conn.close()

    deleted = strip_private_user_data(db, vacuum=True)
    for name in PR_6D3K_TABLES:
        assert deleted.get(name, 0) == 1, name

    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT COUNT(*) FROM daily_quotes").fetchone()[0] == 1
        for name in PR_6D3K_TABLES:
            n = conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            assert n == 0, name
    finally:
        conn.close()

    blob = Path(db).read_bytes()
    assert "自選筆記機密".encode("utf-8") not in blob
    assert b"cred-secret" not in blob
    assert b"pk-secret" not in blob
    assert b"chal-secret" not in blob
    assert b"sess-secret" not in blob
