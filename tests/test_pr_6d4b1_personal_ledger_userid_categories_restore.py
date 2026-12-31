# -*- coding: utf-8 -*-
"""PR 6D-4B-1：user_id 無損隔離、無限分類、加密備份交易還原。tmp_path，零寫正式庫。"""
from __future__ import annotations

import base64
import hashlib
import inspect
import io
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import db_migrations
import personal_backup as pb
import personal_ledger as ledger
import terminal_v2_api as api
from db_migrations import MIGRATIONS, run_migrations

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
SECRET = "ops-6d4b1-secret"
BACKUP_KEY = "backup-6d4b1-not-printed"
BANNED = ("if symbol ==", 'mode="floor"', "invalidation_separated_by_tick")
NOW = datetime(2026, 12, 31, 10, 0, tzinfo=api.TAIPEI)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.is_file() else None


def _handler(path, method="GET", body=None, secret=None, extra_headers=None):
    raw = b""
    if body is not None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Length": str(len(raw))}
    if secret is not None:
        headers["X-Wayne-Ops-Secret"] = secret
    if extra_headers:
        headers.update(extra_headers)
    h = SimpleNamespace(
        path=path,
        command=method,
        wfile=io.BytesIO(),
        rfile=io.BytesIO(raw),
        headers=headers,
        code=None,
        send_response=lambda code: setattr(h, "code", code),
        send_header=lambda *_: None,
        end_headers=lambda: None,
    )
    return h


def _body(h):
    return json.loads(h.wfile.getvalue() or b"{}")


def _call(route, method="GET", body=None, secret=None, extra_headers=None):
    h = _handler(route, method, body, secret=secret, extra_headers=extra_headers)
    api.handle_request(h, route)
    return h


def _legacy_personal_tables(con: sqlite3.Connection) -> None:
    con.executescript(
        """
        CREATE TABLE user_entry_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            avg_cost REAL NOT NULL,
            shares INTEGER NOT NULL,
            entry_date TEXT,
            note TEXT DEFAULT '',
            status TEXT DEFAULT 'active',
            closed_price REAL,
            closed_at TEXT,
            created_at TEXT,
            updated_at TEXT
        );
        CREATE TABLE user_watchlist_notes (
            symbol TEXT PRIMARY KEY,
            star_level TEXT DEFAULT 'watch',
            custom_group TEXT DEFAULT '',
            custom_industry TEXT DEFAULT '',
            lock_price REAL,
            note TEXT DEFAULT '',
            updated_at TEXT
        );
        CREATE TABLE daily_quotes (
            stock_id TEXT,
            date TEXT,
            close REAL
        );
        """
    )


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = str(tmp_path / "pr6d4b1.db")
    con = sqlite3.connect(path)
    _legacy_personal_tables(con)
    con.execute(
        "INSERT INTO user_entry_snapshots(symbol,avg_cost,shares,status,created_at,updated_at)"
        " VALUES (?,?,?,?,?,?)",
        ("2330", 100.0, 1000, "active", "t", "t"),
    )
    con.execute(
        "INSERT INTO user_watchlist_notes(symbol,star_level,custom_group,updated_at)"
        " VALUES (?,?,?,?)",
        ("2330", "watch", "半導體", "t"),
    )
    con.execute("INSERT INTO daily_quotes VALUES (?,?,?)", ("2330", "20261231", 500.0))
    con.commit()
    con.close()
    monkeypatch.setattr(api, "_db_path", lambda: path)
    monkeypatch.setenv("WAYNE_OPS_SECRET", SECRET)
    monkeypatch.setenv("WAYNE_BACKUP_KEY", BACKUP_KEY)
    yield path


def test_m020_lossless_userid_and_two_user_isolation(db):
    path = db
    versions = [v for v, _, _ in MIGRATIONS]
    assert 20 in versions
    first = run_migrations(path)
    assert 20 in first["applied"] or first["version"] >= 20
    second = run_migrations(path)
    assert second["applied"] == []
    con = sqlite3.connect(path)
    snap_cols = {r[1] for r in con.execute("PRAGMA table_info(user_entry_snapshots)")}
    note_cols = {r[1] for r in con.execute("PRAGMA table_info(user_watchlist_notes)")}
    sql = con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='user_watchlist_notes'"
    ).fetchone()[0]
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    snap = con.execute("SELECT user_id, symbol, avg_cost, shares FROM user_entry_snapshots").fetchone()
    note = con.execute(
        "SELECT user_id, symbol, custom_group FROM user_watchlist_notes"
    ).fetchone()
    cats = list(
        con.execute(
            "SELECT user_id, name FROM user_watchlist_categories WHERE name=?",
            ("半導體",),
        )
    )
    quote = con.execute("SELECT close FROM daily_quotes WHERE stock_id='2330'").fetchone()
    con.close()
    assert "user_id" in snap_cols
    assert "user_id" in note_cols
    assert "PRIMARY KEY (user_id, symbol)" in sql.replace("  ", " ")
    assert "user_watchlist_categories" in names
    assert tuple(snap) == ("owner", "2330", 100.0, 1000)
    assert tuple(note) == ("owner", "2330", "半導體")
    assert cats == [("owner", "半導體")]
    assert quote[0] == 500.0

    owner_note = ledger.upsert_watchlist_note(
        path, {"symbol": "2330", "star_level": "holding", "note": "owner"}, user_id="owner"
    )
    other_note = ledger.upsert_watchlist_note(
        path, {"symbol": "2330", "star_level": "watch", "note": "member2"}, user_id="member2"
    )
    assert owner_note["note"] == "owner"
    assert other_note["note"] == "member2"
    owner_h = ledger.create_holding(
        path, {"symbol": "2330", "avg_cost": 101, "shares": 2000}, user_id="owner"
    )
    other_h = ledger.create_holding(
        path, {"symbol": "2330", "avg_cost": 202, "shares": 3000}, user_id="member2"
    )
    assert ledger.list_watchlist_notes(path, user_id="owner")[0]["note"] == "owner"
    assert ledger.list_watchlist_notes(path, user_id="member2")[0]["note"] == "member2"
    assert all(r["user_id"] == "owner" for r in ledger.list_holdings_bundle(path, user_id="owner")["active"])
    assert all(r["user_id"] == "member2" for r in ledger.list_holdings_bundle(path, user_id="member2")["active"])
    assert ledger.delete_watchlist_note(path, "2330", user_id="owner") is True
    assert ledger.list_watchlist_notes(path, user_id="member2")[0]["symbol"] == "2330"
    assert ledger.delete_holding(path, owner_h["id"], user_id="member2") is False
    assert ledger.delete_holding(path, other_h["id"], user_id="member2") is True
    leftover = ledger.list_holdings_bundle(path, user_id="owner")["active"]
    assert leftover and leftover[0]["shares"] in {1000, 2000}


def test_unlimited_categories_rename_delete_and_401(db, monkeypatch):
    path = db
    run_migrations(path)
    h401 = _call("/api/v2/personal/categories")
    assert h401.code == 401
    names = [f"分類{i:02d}" for i in range(1, 12)]
    for i, name in enumerate(names):
        h = _call(
            "/api/v2/personal/categories",
            "POST",
            {"name": name, "color": "#111", "sort_order": i},
            secret=SECRET,
        )
        assert h.code == 200, _body(h)
    listed = _call("/api/v2/personal/categories", secret=SECRET)
    assert listed.code == 200
    assert len(_body(listed)["categories"]) >= 11
    _call(
        "/api/v2/personal/watchlist",
        "POST",
        {"symbol": "2454", "star_level": "watch", "custom_group": "分類01"},
        secret=SECRET,
        extra_headers={"X-Wayne-User-Id": "owner"},
    )
    con = sqlite3.connect(path)
    ledger.create_watchlist_category(con, "分類01", user_id="member2")
    con.execute(
        "INSERT INTO user_watchlist_notes(user_id,symbol,star_level,custom_group,updated_at)"
        " VALUES (?,?,?,?,?)",
        ("member2", "2454", "watch", "分類01", "t"),
    )
    con.commit()
    con.close()
    renamed = _call(
        "/api/v2/personal/categories",
        "PUT",
        {"old_name": "分類01", "new_name": "龍頭組"},
        secret=SECRET,
    )
    assert renamed.code == 200
    notes = ledger.list_watchlist_notes(path, user_id="owner")
    owner_2454 = [n for n in notes if n["symbol"] == "2454"]
    assert owner_2454 and owner_2454[0]["custom_group"] == "龍頭組"
    other = ledger.list_watchlist_notes(path, user_id="member2")
    assert other[0]["custom_group"] == "分類01"
    deleted = _call(
        "/api/v2/personal/categories",
        "DELETE",
        {"name": "龍頭組"},
        secret=SECRET,
    )
    assert deleted.code == 200
    notes2 = ledger.list_watchlist_notes(path, user_id="owner")
    owner_2454b = [n for n in notes2 if n["symbol"] == "2454"]
    assert owner_2454b and owner_2454b[0]["custom_group"] == ""
    assert ledger.list_watchlist_notes(path, user_id="member2")[0]["custom_group"] == "分類01"
    blank = _call("/api/v2/personal/categories", "POST", {"name": "  "}, secret=SECRET)
    assert blank.code == 400


def test_user_notes_removed_and_old_bundle_compatible(db):
    assert "user_notes" not in ledger.PERSONAL_EXPORT_TABLES
    assert "user_notes" not in ledger._BUNDLE_REQUIRED
    assert "user_watchlist_categories" in ledger.PERSONAL_EXPORT_TABLES
    assert "user_notes" not in pb.PERSONAL_TABLES
    old = {
        "schema_version": 1,
        "tables": {
            "user_entry_snapshots": {
                "count": 1,
                "rows": [{"symbol": "2330", "avg_cost": 1, "shares": 1, "status": "active"}],
            },
            "user_watchlist_notes": {
                "count": 1,
                "rows": [{"symbol": "2330", "star_level": "watch"}],
            },
            "user_holdings": {"count": 0, "rows": []},
            "user_watchlist": {"count": 0, "rows": []},
        },
    }
    check = ledger.verify_exported_bundle(old)
    assert check["ok"] is True
    assert check["counts"]["user_watchlist_categories"] == 0


def test_encrypted_restore_safety_and_rollback(db, tmp_path):
    path = db
    run_migrations(path)
    ledger.upsert_watchlist_note(
        path, {"symbol": "2303", "star_level": "watch", "note": "keep-other"}, user_id="member2"
    )
    dest_dir = Path(path).parent / "personal_backups"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = str(dest_dir / "personal-20261231.wb1b")
    bak = pb.backup_personal_ledger(path, dest, now=NOW)
    assert bak["ok"] is True
    ledger.upsert_watchlist_note(
        path, {"symbol": "2330", "star_level": "watch", "note": "wiped"}, user_id="owner"
    )
    con = sqlite3.connect(path)
    con.execute("DELETE FROM user_entry_snapshots WHERE user_id='owner'")
    con.commit()
    con.close()

    blocked = _call(
        "/api/v2/personal/restore",
        "POST",
        {"confirm": False, "filename": "personal-20261231.wb1b"},
        secret=SECRET,
    )
    assert blocked.code == 400
    bad_pw = _call(
        "/api/v2/personal/restore",
        "POST",
        {"confirm": True, "filename": "personal-20261231.wb1b", "passphrase": "wrong"},
        secret=SECRET,
    )
    assert bad_pw.code in (400, 403)
    escape = _call(
        "/api/v2/personal/restore",
        "POST",
        {"confirm": True, "filename": "../personal-20261231.wb1b", "passphrase": BACKUP_KEY},
        secret=SECRET,
    )
    assert escape.code == 400
    assert _body(escape)["error"] == "backup_path_escape"

    listed = _call("/api/v2/personal/backups", secret=SECRET)
    assert listed.code == 200
    names = [row["filename"] for row in _body(listed)["backups"]]
    assert "personal-20261231.wb1b" in names

    ok = _call(
        "/api/v2/personal/restore",
        "POST",
        {"confirm": True, "filename": "personal-20261231.wb1b", "passphrase": BACKUP_KEY},
        secret=SECRET,
    )
    assert ok.code == 200, _body(ok)
    notes = ledger.list_watchlist_notes(path, user_id="owner")
    assert any(n["symbol"] == "2330" and n.get("custom_group") == "半導體" for n in notes)
    other = ledger.list_watchlist_notes(path, user_id="member2")
    assert other and other[0]["note"] == "keep-other"
    con = sqlite3.connect(path)
    quote = con.execute("SELECT close FROM daily_quotes WHERE stock_id='2330'").fetchone()
    assert quote[0] == 500.0
    n_other = con.execute(
        "SELECT COUNT(*) FROM user_watchlist_notes WHERE user_id='member2'"
    ).fetchone()[0]
    assert n_other == 1

    con.execute(
        "CREATE TRIGGER fail_mid AFTER INSERT ON user_watchlist_notes "
        "BEGIN SELECT RAISE(ABORT, 'boom'); END"
    )
    con.commit()
    before_owner = con.execute(
        "SELECT COUNT(*) FROM user_entry_snapshots WHERE user_id='owner'"
    ).fetchone()[0]
    bundle = {
        "schema_version": 1,
        "tables": {
            "user_entry_snapshots": {
                "count": 1,
                "rows": [{"symbol": "9999", "avg_cost": 1, "shares": 1, "status": "active"}],
            },
            "user_watchlist_notes": {
                "count": 1,
                "rows": [{"symbol": "9999", "star_level": "watch"}],
            },
        },
    }
    with pytest.raises(sqlite3.Error):
        ledger.restore_personal_tables_from_bundle(con, bundle, user_id="owner")
    after_owner = con.execute(
        "SELECT COUNT(*) FROM user_entry_snapshots WHERE user_id='owner'"
    ).fetchone()[0]
    fake = con.execute(
        "SELECT COUNT(*) FROM user_entry_snapshots WHERE symbol='9999'"
    ).fetchone()[0]
    other_still = con.execute(
        "SELECT COUNT(*) FROM user_watchlist_notes WHERE user_id='member2'"
    ).fetchone()[0]
    quote2 = con.execute("SELECT close FROM daily_quotes WHERE stock_id='2330'").fetchone()
    con.close()
    assert after_owner == before_owner
    assert fake == 0
    assert other_still == 1
    assert quote2[0] == 500.0


def test_payload_restore_and_market_tables_ignored(db):
    run_migrations(db)
    dest = str(Path(db).parent / "x.wb1b")
    pb.backup_personal_ledger(db, dest, now=NOW)
    blob = Path(dest).read_bytes()
    payload = base64.b64encode(blob).decode("ascii")
    h = _call(
        "/api/v2/personal/restore",
        "POST",
        {"confirm": True, "payload_b64": payload, "passphrase": BACKUP_KEY},
        secret=SECRET,
        extra_headers={"X-Wayne-User-Id": "owner"},
    )
    assert h.code == 200, _body(h)
    poison = {
        "schema_version": 1,
        "tables": {
            "daily_quotes": {"count": 1, "rows": [{"stock_id": "2330", "close": 1}]},
            "user_entry_snapshots": {"count": 0, "rows": []},
            "user_watchlist_notes": {"count": 0, "rows": []},
        },
    }
    con = sqlite3.connect(db)
    out = ledger.restore_personal_tables_from_bundle(con, poison, user_id="owner")
    close = con.execute("SELECT close FROM daily_quotes WHERE stock_id='2330'").fetchone()[0]
    con.close()
    assert out["ok"] is True
    assert close == 500.0
    assert "daily_quotes" not in (out.get("restored") or {})


def test_anti_patch_and_prod_db_untouched():
    files = [
        ROOT / "db_migrations.py",
        ROOT / "personal_ledger.py",
        ROOT / "personal_backup.py",
        ROOT / "terminal_v2_api.py",
    ]
    for path in files:
        src = path.read_text(encoding="utf-8")
        for token in BANNED:
            assert token not in src
        assert "git add ." not in src
    src_m = inspect.getsource(db_migrations._m020_personal_userid_and_categories)
    assert "ALTER TABLE daily_quotes" not in src_m
    assert "user_id" in src_m
    assert ledger.normalize_user_id("") == "owner"
    assert ledger.normalize_user_id("bad id") == "owner"
    assert ledger.normalize_user_id("member2") == "member2"
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
    if _INITIAL_PROD_DB_SHA is None:
        pytest.skip("本機正式庫不存在")
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
