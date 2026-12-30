# -*- coding: utf-8 -*-
"""PR 6D-2D：加密備份還原演練、三時段推播合規、盤後靜默對質、401 零退化。tmp_path＋mock。"""
from __future__ import annotations

import hashlib
import inspect
import io
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import bot_servers as bs
import db_migrations
import main_runner as mr
import personal_backup as pb
import personal_ledger as ledger
import terminal_v2_api as api

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
SECRET = "ops-6d2d-secret"
BACKUP_KEY = "backup-key-6d2d-not-printed"
BANNED = (
    r"if symbol ==",
    "innerHTML",
    "一線",
    "二線",
    "二三線",
    "主力成本",
    "外資成本",
    "投信成本",
    "融資成本",
)
NOW = datetime(2026, 12, 30, 10, 0, tzinfo=api.TAIPEI)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.exists() else None


def _handler(path, method="GET", body=None, secret=None):
    raw = b""
    if body is not None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Length": str(len(raw))}
    if secret is not None:
        headers["X-Wayne-Ops-Secret"] = secret
    h = SimpleNamespace(
        path=path, command=method, wfile=io.BytesIO(), rfile=io.BytesIO(raw),
        headers=headers, code=None,
        send_response=lambda code: setattr(h, "code", code),
        send_header=lambda *_: None, end_headers=lambda: None,
    )
    return h


def _body(h):
    return json.loads(h.wfile.getvalue() or b"{}")


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = str(tmp_path / "pr6d2d.db")
    con = sqlite3.connect(path)
    db_migrations._m018_personal_ledger_and_tug_eod(con)
    con.execute(
        "INSERT INTO user_entry_snapshots("
        "symbol,avg_cost,shares,entry_date,status,created_at,updated_at"
        ") VALUES (?,?,?,?,?,?,?)",
        ("2330", 100.0, 1000, "2026-12-01", "active", "t", "t"),
    )
    con.execute(
        "INSERT INTO user_watchlist_notes(symbol,star_level,updated_at) VALUES (?,?,?)",
        ("2454", "watch", "t"),
    )
    con.commit()
    con.close()
    monkeypatch.setattr(api, "_db_path", lambda: path)
    yield path


def test_atomic_encrypt_backup_and_restore_drill(db, tmp_path, monkeypatch):
    monkeypatch.setenv("WAYNE_BACKUP_KEY", BACKUP_KEY)
    dest = str(tmp_path / "personal.wb1b")
    snap = str(tmp_path / "plain.txt")
    out = pb.backup_personal_ledger(db, dest, plaintext_snapshot_path=snap, now=NOW)
    assert out["ok"] is True
    assert Path(dest).is_file()
    raw = Path(dest).read_bytes()
    assert raw.startswith(pb.MAGIC)
    assert BACKUP_KEY.encode() not in raw
    assert "backup-key" not in Path(snap).read_text(encoding="utf-8")
    drill = pb.verify_backup_restore_drill(dest, BACKUP_KEY)
    assert drill["ok"] is True
    assert drill["counts"]["user_entry_snapshots"] == 1
    assert drill["counts"]["user_watchlist_notes"] == 1
    bad = pb.verify_backup_restore_drill(dest, "wrong-key")
    assert bad["ok"] is False
    assert bad["reason"] == "bad_key"


def test_missing_key_skips_without_crash(db, tmp_path, monkeypatch):
    monkeypatch.delenv("WAYNE_BACKUP_KEY", raising=False)
    monkeypatch.delenv("WAYNE_OPS_SECRET", raising=False)
    dest = str(tmp_path / "skip.wb1b")
    out = pb.backup_personal_ledger(db, dest)
    assert out["ok"] is False
    assert out["skipped"] == "missing_key"
    assert not Path(dest).exists()
    miss = pb.verify_backup_restore_drill(dest, "")
    assert miss["ok"] is False
    assert miss["reason"] == "missing_key"


def test_session_push_text_compliant_and_dedupes(monkeypatch):
    monkeypatch.delenv("WAYNE_TG_SESSION_PUSH", raising=False)
    bs._INTRADAY_DEDUPE.clear()
    open_txt = bs.format_open_brief({
        "safety_lights": "大盤雙層安全燈：外層穩、內層觀察",
        "heatmap_lead": "盤前熱力前段：半導體",
        "holdings": [{"symbol": "2330", "defense_distance_pct": 1.2}],
    })
    assert "2330" in open_txt
    assert "/terminal-v2/2330" in open_txt
    assert len(open_txt) <= 1024
    assert "請買" not in open_txt and "請賣" not in open_txt
    assert "一線" not in open_txt and "勝率" not in open_txt.replace("勝率未校準略", "")
    close_txt = bs.format_close_roster({
        "tab_a": [{"symbol": "2454"}],
        "watchlist": [{"symbol": "2303"}],
    })
    assert "/terminal-v2/2454" in close_txt
    assert "非買賣訊號" in close_txt
    first = bs.format_intraday_alerts(
        [{"symbol": "2330", "kind": "defense_break"}], as_of="20261230"
    )
    second = bs.format_intraday_alerts(
        [{"symbol": "2330", "kind": "defense_break"}], as_of="20261230"
    )
    assert "hint_only" in first
    assert second == ""
    wave = bs.format_intraday_alerts(
        [{"symbol": "2330", "kind": "wave5_body"}], as_of="20261230"
    )
    assert "魚身滿足帶" in wave
    gated = bs.send_gated_session_push(open_txt)
    assert gated["skipped"] in {"disabled", "pytest", "no_recipients"}
    assert gated["sent"] == 0


def test_session_push_sends_only_when_enabled(monkeypatch):
    monkeypatch.setenv("WAYNE_TG_SESSION_PUSH", "1")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "111")
    monkeypatch.setenv("WAYNE_FAMILY_CHAT_IDS", "222")
    sent = []

    def fake(body, chat_id):
        sent.append((chat_id, body))
        assert "api.telegram.org" not in body
        return True

    out = bs.send_gated_session_push("開盤重點 2330 /terminal-v2/2330", send_fn=fake)
    assert out["sent"] == 2
    assert {row[0] for row in sent} == {"111", "222"}
    assert all(len(row[1]) <= 1024 for row in sent)


def test_silent_reconciliation_four_faults_and_quiet_ok():
    quiet = mr.inspect_silent_reconciliation({
        "quote_lag": False, "chips_missing": False, "margin_stale": False, "db_lock": False,
    })
    assert quiet["silent"] is True
    assert quiet["alert"] == ""
    alerts = []
    for key in ("quote_lag", "chips_missing", "margin_stale", "db_lock"):
        snap = {"quote_lag": False, "chips_missing": False, "margin_stale": False, "db_lock": False}
        snap[key] = True
        hit = mr.run_silent_reconciliation(
            "/tmp/unused.db", snapshot=snap, send_fn=alerts.append, slot="1720", now=NOW
        )
        assert hit["silent"] is False
        assert key in hit["issues"]
        assert alerts[-1]
    labels = "".join(alerts)
    assert "官盤日線末日落後" in labels
    assert "三大法人明細缺漏" in labels
    assert "晚間融資仍停前日" in labels
    assert "資料庫鎖庫" in labels


def test_tick_open_and_backup_force_tmp(db, tmp_path, monkeypatch):
    monkeypatch.setenv("WAYNE_BACKUP_KEY", BACKUP_KEY)
    monkeypatch.setenv("WAYNE_TG_SESSION_PUSH", "1")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "999")
    sent = []
    out = mr.tick_pr6d2d_jobs(
        now=NOW.replace(hour=9, minute=5),
        db_path=db,
        send_fn=lambda body, chat_id: sent.append(body) or True,
        payload={"safety_lights": "雙層安全燈觀察", "holdings": [{"symbol": "2330"}]},
        force=("open", "backup"),
    )
    assert "open" in out["ran"]
    assert "backup" in out["ran"]
    bak = list((Path(db).parent / "personal_backups").glob("*.wb1b"))
    assert bak
    drill = pb.verify_backup_restore_drill(str(bak[0]), BACKUP_KEY)
    assert drill["ok"] is True


def test_personal_401_unchanged(db, monkeypatch):
    monkeypatch.delenv("WAYNE_OPS_SECRET", raising=False)
    h = _handler("/api/v2/personal/holdings")
    api.handle_request(h, "/api/v2/personal/holdings")
    assert h.code == 401
    monkeypatch.setenv("WAYNE_OPS_SECRET", SECRET)
    bad = _handler("/api/v2/personal/export", secret="wrong")
    api.handle_request(bad, "/api/v2/personal/export")
    assert bad.code == 401
    dumped = json.dumps(_body(bad))
    assert SECRET not in dumped
    ok = _handler("/api/v2/personal/export", secret=SECRET)
    api.handle_request(ok, "/api/v2/personal/export")
    assert ok.code == 200
    assert SECRET not in json.dumps(_body(ok))


def test_anti_patch_and_prod_db_untouched():
    files = [
        ROOT / "personal_backup.py",
        ROOT / "personal_ledger.py",
        ROOT / "bot_servers.py",
        ROOT / "main_runner.py",
    ]
    for path in files:
        src = path.read_text(encoding="utf-8")
        assert "if symbol ==" not in src
        assert "innerHTML" not in src
        assert "一線" not in src and "二線" not in src and "二三線" not in src
        assert "主力成本" not in src and "外資成本" not in src
        assert "git add ." not in src
    assert "print(" not in inspect.getsource(pb.resolve_backup_key)
    assert "WAYNE_BACKUP_KEY" in inspect.getsource(pb.resolve_backup_key)
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
    if _INITIAL_PROD_DB_SHA is None:
        pytest.skip("本機正式庫不存在")
    assert PROD_DB.exists()
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
