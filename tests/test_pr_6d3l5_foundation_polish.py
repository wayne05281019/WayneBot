# -*- coding: utf-8 -*-
"""PR 6D-3L-5：15 分 K 鎖庫重試、個人備份留近 30 份、前端 JS 版號、富果續約日間單次告警。"""
from __future__ import annotations

import hashlib
import io
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

import bot_servers as bs
import kline_hop
import personal_backup as pb
import terminal_v2_api as api

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
TAIPEI = ZoneInfo("Asia/Taipei")
BANNED = ("if symbol ==", 'mode="floor"', "invalidation_separated_by_tick")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.is_file() else None


def _handler(path: str):
    h = SimpleNamespace(
        path=path,
        command="GET",
        wfile=io.BytesIO(),
        rfile=io.BytesIO(b""),
        headers={},
        code=None,
        sent={},
        send_response=lambda code: setattr(h, "code", code),
        send_header=lambda k, v: h.sent.__setitem__(k, v),
        end_headers=lambda: None,
    )
    return h


def test_save_minute_bars_retries_locked_then_writes(tmp_path, monkeypatch):
    db = str(tmp_path / "minute.db")
    kline_hop.ensure_minute_bars_table(db)
    real_connect = kline_hop._connect
    hits = {"n": 0}

    class _FlakyConn:
        def __init__(self, conn):
            object.__setattr__(self, "_conn", conn)
            object.__setattr__(self, "_wrote", False)

        def __getattr__(self, name):
            return getattr(self._conn, name)

        def execute(self, *args, **kwargs):
            sql = str(args[0] if args else "")
            if "INSERT INTO minute_bars" in sql:
                object.__setattr__(self, "_wrote", True)
            return self._conn.execute(*args, **kwargs)

        def commit(self):
            if self._wrote:
                hits["n"] += 1
                if hits["n"] <= 2:
                    raise sqlite3.OperationalError("database is locked")
            return self._conn.commit()

        def close(self):
            return self._conn.close()

    def flaky(path, *, readonly=False):
        return _FlakyConn(real_connect(path, readonly=readonly))

    monkeypatch.setattr(kline_hop, "_connect", flaky)
    monkeypatch.setattr(kline_hop.time, "sleep", lambda _s: None)
    n = kline_hop.save_minute_bars(
        "2330",
        "15",
        [{"t": "202701010900", "o": 1, "h": 2, "l": 1, "c": 1.5, "v": 3}],
        db,
    )
    assert n == 1
    assert hits["n"] == 3
    rows = kline_hop.load_minute_bars("2330", "15", db)
    assert len(rows) == 1
    assert rows[0]["c"] == 1.5
    assert PROD_DB.resolve() != Path(db).resolve()


def test_personal_backup_tables_and_prune_keep_30(tmp_path):
    assert "user_notes" not in pb.PERSONAL_TABLES
    assert "user_notes" not in pb.REQUIRED_FIELDS
    folder = tmp_path / "personal_backups"
    folder.mkdir()
    untouched = tmp_path / "wayne_market.db"
    untouched.write_bytes(b"official-db-must-stay")
    extra = folder / "wayne_market.db"
    extra.write_bytes(b"not-a-backup")
    corrupt = folder / "personal-old.wb1b.corrupt-1"
    corrupt.write_text("nope", encoding="utf-8")
    nested = folder / "subdir"
    nested.mkdir()
    (nested / "personal-20990101.wb1b").write_text("dir-child", encoding="utf-8")
    prefix, suffix = pb._backup_name_affixes()
    created = []
    for i in range(35):
        path = folder / f"{prefix}202501{i + 1:02d}{suffix}"
        path.write_bytes(b"bak-%d" % i)
        os.utime(path, (1_700_000_000 + i, 1_700_000_000 + i))
        created.append(path)
    removed = pb.prune_old_personal_backups(str(folder), keep=30)
    assert removed == 5
    left = sorted(p.name for p in folder.iterdir() if p.is_file() and p.name.startswith(prefix) and p.name.endswith(suffix))
    assert len(left) == 30
    assert extra.is_file() and extra.read_bytes() == b"not-a-backup"
    assert untouched.is_file() and untouched.read_bytes() == b"official-db-must-stay"
    assert corrupt.is_file()
    assert nested.is_dir()
    assert (nested / "personal-20990101.wb1b").is_file()
    gone = {p.name for p in created[:5]}
    assert not gone.intersection(left)


def test_terminal_v2_scripts_have_version_query_and_static_200():
    html = (ROOT / "static" / "terminal_v2.html").read_text(encoding="utf-8")
    assert 'src="/terminal-v2/static/terminal_v2_canvas.js?v=' in html
    assert 'src="/terminal-v2/static/terminal_v2_app.js?v=' in html
    for raw in (
        "/terminal-v2/static/terminal_v2_canvas.js?v=20270101",
        "/terminal-v2/static/terminal_v2_app.js?v=20270101",
    ):
        route = raw.split("?")[0]
        h = _handler(raw)
        api.handle_request(h, route)
        assert h.code == 200, raw


def test_fugle_renew_alert_quiet_daytime_once_and_night(tmp_path, monkeypatch):
    db = tmp_path / "wayne_market.db"
    db.write_bytes(b"x")
    monkeypatch.setattr(bs, "get_db_path", lambda: str(db))
    sent = []
    monkeypatch.setattr(bs, "_sync_send_whitelist_text", lambda text: sent.append(text) or 1)

    def flags(*, warning, days, day="2027-01-23"):
        return {"fugle_renew_warning": warning, "fugle_renew_days_left": days, "fugle_renew_day": day}

    monkeypatch.setattr("fugle_client.health_flags", lambda: flags(warning=False, days=20))
    day = datetime(2027, 1, 10, 10, 0, tzinfo=TAIPEI)
    assert bs._maybe_push_fugle_renew_alert(now=day) is False
    assert sent == []

    monkeypatch.setattr("fugle_client.health_flags", lambda: flags(warning=True, days=5))
    assert bs._maybe_push_fugle_renew_alert(now=day) is True
    assert len(sent) == 1
    assert "5" in sent[0] and "2027-01-23" in sent[0]

    assert bs._maybe_push_fugle_renew_alert(now=day) is False
    assert len(sent) == 1

    night = datetime(2027, 1, 10, 2, 0, tzinfo=TAIPEI)
    assert bs._maybe_push_fugle_renew_alert(now=night) is False
    assert len(sent) == 1
    marker = Path(bs._fugle_renew_alert_marker_path())
    assert marker.is_file()
    assert marker.read_text(encoding="utf-8").strip() == "20270110"
    assert marker.name != "wayne_market.db"


def test_anti_patch_and_prod_db_untouched():
    files = (
        ROOT / "kline_hop.py",
        ROOT / "personal_backup.py",
        ROOT / "static" / "terminal_v2.html",
        ROOT / "bot_servers.py",
    )
    for path in files:
        src = path.read_text(encoding="utf-8")
        for word in BANNED:
            assert word not in src, (path.name, word)
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
    if _INITIAL_PROD_DB_SHA is None:
        pytest.skip("本機正式庫不存在")
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
