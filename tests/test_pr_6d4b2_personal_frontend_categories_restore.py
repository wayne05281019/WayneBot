# -*- coding: utf-8 -*-
"""PR 6D-4B-2：前端空間切換、無限分類與加密備份二段確認還原。零寫正式庫。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
HTML = (STATIC / "terminal_v2.html").read_text(encoding="utf-8")
APP = (STATIC / "terminal_v2_app.js").read_text(encoding="utf-8")
NODE = shutil.which("node")
BANNED = ("if symbol ==", 'mode="floor"', "invalidation_separated_by_tick")
FACE = ("Face ID", "face id", "WebAuthn", "webauthn", "Passkey", "passkey", "生物辨識")


def _fn(src: str, name: str) -> str:
    start = src.index(f"function {name}(")
    end = src.find("\n  function ", start + 1)
    text = src[start : end if end > 0 else len(src)]
    return text[: text.rindex("\n  }") + 4]


def _node(script: str):
    if not NODE:
        pytest.skip("此環境沒有 node")
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr + out.stdout
    return json.loads(out.stdout)


def test_html_personal_space_categories_restore_controls():
    for ident in (
        "ledger-space",
        "space-id",
        "space-apply",
        "space-now",
        "cat-bar",
        "cat-chips",
        "cat-form",
        "cat-name",
        "restore-panel",
        "restore-warn",
        "restore-list",
        "restore-file",
        "restore-pass",
        "restore-go",
        "restore-hint",
    ):
        assert HTML.count(f'id="{ident}"') == 1, ident
    assert "帳本空間" in HTML
    assert "新增分類" in HTML
    assert "加密備份還原" in HTML
    assert 'type="file"' in HTML
    assert 'id="restore-pass" type="password"' in HTML
    assert "絕不會動到台股行情資料" in HTML
    for word in FACE:
        assert word not in HTML
        assert word not in APP
    assert 'src="/terminal-v2/static/terminal_v2_app.js?v=' in HTML
    assert 'src="/terminal-v2/static/terminal_v2_canvas.js?v=' in HTML


def test_js_personal_headers_and_endpoints():
    body = _fn(APP, "personal")
    assert "'X-Wayne-User-Id': state.userId || 'owner'" in body
    assert "'X-Wayne-Ops-Secret': key" in body
    assert "'/api/v2/personal/' + path" in body
    assert "sessionStorage.setItem(opsStore" in APP
    assert not re.search(r"localStorage\.\w+\(opsStore", APP)
    assert "userStore" in APP
    assert "localStorage.setItem(userStore" in APP
    assert "localStorage.getItem(userStore" in APP
    for call in (
        "'GET', 'categories'",
        "'POST', 'categories'",
        "'PUT', 'categories'",
        "'DELETE', 'categories'",
        "'GET', 'backups'",
        "'POST', 'restore'",
        "'POST', 'watchlist'",
    ):
        assert call in APP, call
    assert "confirm: true" in APP or "confirm: !!(opts && opts.confirm === true)" in APP
    assert "assembleRestoreBody" in APP
    assert "window.confirm(" in _fn(APP, "startRestore")
    assert "僅移除分類標籤" in APP or "只會拿掉分類標籤" in APP
    assert "custom_group" in APP
    assert "innerHTML" not in APP
    assert "insertAdjacentHTML" not in APP


def test_sanitize_userid_and_category_filter_and_restore_body():
    script = (
        _fn(APP, "sanitizeUserId")
        + "\n"
        + _fn(APP, "filterNotesByCategory")
        + "\n"
        + _fn(APP, "assembleRestoreBody")
        + r"""
    const notes = [
      {symbol:'2330', custom_group:'長抱'},
      {symbol:'2317', custom_group:''},
      {symbol:'2454', custom_group:'短打'}
    ];
    console.log(JSON.stringify({
      owner: sanitizeUserId(''),
      dirty: sanitizeUserId(' wei@權 '),
      ok: sanitizeUserId('wei-ge_1'),
      all: filterNotesByCategory(notes, 'all').map(n => n.symbol),
      none: filterNotesByCategory(notes, 'none').map(n => n.symbol),
      hold: filterNotesByCategory(notes, '長抱').map(n => n.symbol),
      body: assembleRestoreBody({confirm:true, passphrase:'x', filename:'a.wb1b'}),
      unconfirmed: assembleRestoreBody({confirm:false, filename:'a.wb1b'}),
      upload: assembleRestoreBody({confirm:true, payload_b64:'QQ==', filename:'ignored.wb1b'})
    }));
    """
    )
    result = _node(script)
    assert result["owner"] == "owner"
    assert result["dirty"] == "wei"
    assert result["ok"] == "wei-ge_1"
    assert result["all"] == ["2330", "2317", "2454"]
    assert result["none"] == ["2317"]
    assert result["hold"] == ["2330"]
    assert result["body"] == {"confirm": True, "passphrase": "x", "filename": "a.wb1b"}
    assert result["unconfirmed"]["confirm"] is False
    assert result["upload"]["payload_b64"] == "QQ=="
    assert "filename" not in result["upload"]


def test_production_diff_is_two_frontend_files():
    try:
        out = subprocess.run(
            ["git", "diff", "--name-only", "origin/main...HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("沒有 git")
    if out.returncode != 0:
        pytest.skip("沒有 origin/main 可比對")
    changed = [line for line in out.stdout.splitlines() if line]
    if "tests/test_pr_6d4b2_personal_frontend_categories_restore.py" not in changed:
        pytest.skip("非本 PR 分支")
    prod = sorted(p for p in changed if not p.startswith("tests/"))
    assert prod == [
        "setup_scanner.py",
        "static/terminal_v2.html",
        "static/terminal_v2_app.js",
        "terminal_v2_api.py",
    ]


def test_anti_patch_markers_absent_in_frontend():
    for word in BANNED:
        assert word not in HTML
        assert word not in APP
