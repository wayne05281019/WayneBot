# -*- coding: utf-8 -*-
"""PR 6D-4A：WebAuthn Face ID／Passkey 真驗簽與 Session Cookie。tmp_path，零寫本機庫。"""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from webauthn.helpers import bytes_to_base64url, encode_cbor
from webauthn.helpers.cose import COSEAlgorithmIdentifier, COSECRV, COSEKTY, COSEKey

import db_migrations
import personal_webauthn as wa
import terminal_v2_api as api
from db_migrations import MIGRATIONS, run_migrations

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
SECRET = "ops-6d4a-secret"
ORIGIN = "https://waynebot-service.onrender.com"
RP_ID = "waynebot-service.onrender.com"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.exists() else None


class _Handler:
    def __init__(self, path, method="GET", body=None, secret=None, cookie=None):
        raw = b""
        if body is not None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Length": str(len(raw))}
        if secret is not None:
            headers["X-Wayne-Ops-Secret"] = secret
        if cookie is not None:
            headers["Cookie"] = cookie
        self.path = path
        self.command = method
        self.headers = headers
        self.rfile = io.BytesIO(raw)
        self.wfile = io.BytesIO()
        self.code = None
        self.sent = []
        self.sent_map = {}

    def send_response(self, code):
        self.code = code

    def send_header(self, key, value):
        self.sent.append((key, value))
        self.sent_map[key] = value

    def end_headers(self):
        return None


def _body(h):
    return json.loads(h.wfile.getvalue() or b"{}")


def _call(route, method="GET", body=None, secret=None, cookie=None):
    h = _Handler(route, method, body, secret=secret, cookie=cookie)
    api.handle_request(h, route)
    return h


def _set_cookie(h):
    for key, value in h.sent:
        if str(key).lower() == "set-cookie":
            return str(value)
    return ""


def _token_from_set_cookie(header: str) -> str:
    first = header.split(";")[0]
    return first.split("=", 1)[1].strip()


class FakePasskey:
    def __init__(self):
        self.private_key = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = hashlib.sha256(b"wayne-6d4a-cred").digest()[:16]

    def cose_public_key(self) -> bytes:
        nums = self.private_key.public_key().public_numbers()
        return encode_cbor(
            {
                int(COSEKey.KTY): int(COSEKTY.EC2),
                int(COSEKey.ALG): int(COSEAlgorithmIdentifier.ECDSA_SHA_256),
                int(COSEKey.CRV): int(COSECRV.P256),
                int(COSEKey.X): nums.x.to_bytes(32, "big"),
                int(COSEKey.Y): nums.y.to_bytes(32, "big"),
            }
        )

    def client_data(self, typ: str, challenge_b64: str) -> bytes:
        payload = {
            "type": typ,
            "challenge": challenge_b64,
            "origin": ORIGIN,
            "crossOrigin": False,
        }
        return json.dumps(payload, separators=(",", ":")).encode("utf-8")

    def auth_data(self, sign_count: int = 0, attested: bool = False) -> bytes:
        rp_hash = hashlib.sha256(RP_ID.encode("utf-8")).digest()
        flags = 0x05
        if attested:
            flags |= 0x40
        body = rp_hash + bytes([flags]) + int(sign_count).to_bytes(4, "big")
        if attested:
            cred = self.credential_id
            body += bytes(16) + len(cred).to_bytes(2, "big") + cred + self.cose_public_key()
        return body

    def registration(self, challenge_b64: str) -> dict:
        cd = self.client_data("webauthn.create", challenge_b64)
        ad = self.auth_data(0, attested=True)
        att = encode_cbor({"fmt": "none", "attStmt": {}, "authData": ad})
        cid = bytes_to_base64url(self.credential_id)
        return {
            "id": cid,
            "rawId": cid,
            "type": "public-key",
            "authenticatorAttachment": "platform",
            "response": {
                "clientDataJSON": bytes_to_base64url(cd),
                "attestationObject": bytes_to_base64url(att),
                "transports": ["internal"],
            },
            "clientExtensionResults": {},
        }

    def assertion(self, challenge_b64: str, sign_count: int = 0) -> dict:
        cd = self.client_data("webauthn.get", challenge_b64)
        ad = self.auth_data(sign_count, attested=False)
        signed = ad + hashlib.sha256(cd).digest()
        sig = self.private_key.sign(signed, ec.ECDSA(hashes.SHA256()))
        cid = bytes_to_base64url(self.credential_id)
        return {
            "id": cid,
            "rawId": cid,
            "type": "public-key",
            "authenticatorAttachment": "platform",
            "response": {
                "clientDataJSON": bytes_to_base64url(cd),
                "authenticatorData": bytes_to_base64url(ad),
                "signature": bytes_to_base64url(sig),
                "userHandle": bytes_to_base64url(wa.USER_ID),
            },
            "clientExtensionResults": {},
        }


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = str(tmp_path / "pr6d4a.db")
    sqlite3.connect(path).close()
    run_migrations(path)
    monkeypatch.setattr(api, "_db_path", lambda: path)
    monkeypatch.setenv("WAYNE_OPS_SECRET", SECRET)
    monkeypatch.delenv("WAYNE_WEBAUTHN_RP_ID", raising=False)
    monkeypatch.delenv("WAYNE_WEBAUTHN_ORIGIN", raising=False)
    yield path


def _register(db_path, key=None):
    key = key or FakePasskey()
    begin = _call("/api/v2/auth/webauthn/register/begin", "POST", {}, secret=SECRET)
    assert begin.code == 200, _body(begin)
    challenge = _body(begin)["options"]["challenge"]
    finish = _call(
        "/api/v2/auth/webauthn/register/finish",
        "POST",
        {"credential": key.registration(challenge)},
        secret=SECRET,
    )
    assert finish.code == 200, _body(finish)
    return key, _body(finish)


def _login(key):
    begin = _call("/api/v2/auth/webauthn/login/begin", "POST", {})
    assert begin.code == 200, _body(begin)
    challenge = _body(begin)["options"]["challenge"]
    finish = _call(
        "/api/v2/auth/webauthn/login/finish",
        "POST",
        {"credential": key.assertion(challenge, sign_count=0)},
    )
    return begin, finish, challenge


def test_m019_tables_and_latest_version(tmp_path):
    path = str(tmp_path / "m019.db")
    sqlite3.connect(path).close()
    versions = [v for v, _, _ in MIGRATIONS]
    assert 19 in versions
    assert MIGRATIONS[-1][0] >= 19
    src = db_migrations._m018_personal_ledger_and_tug_eod
    assert "user_webauthn" not in src.__name__
    first = run_migrations(path)
    assert first["version"] >= 19
    second = run_migrations(path)
    assert second["applied"] == []
    con = sqlite3.connect(path)
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    cred_cols = {r[1] for r in con.execute("PRAGMA table_info(user_webauthn_credentials)")}
    ch_cols = {r[1] for r in con.execute("PRAGMA table_info(user_webauthn_challenges)")}
    sess_cols = {r[1] for r in con.execute("PRAGMA table_info(user_auth_sessions)")}
    con.close()
    assert {
        "user_webauthn_credentials",
        "user_webauthn_challenges",
        "user_auth_sessions",
        "user_entry_snapshots",
        "user_watchlist_notes",
    } <= names
    assert {"credential_id", "public_key_b64", "sign_count", "transports", "label", "created_at", "last_used_at"} <= cred_cols
    assert {"challenge", "purpose", "expires_at", "created_at"} <= ch_cols
    assert {"token_hash", "credential_id", "expires_at", "created_at", "last_seen_at"} <= sess_cols


def test_register_unauthorized_with_zero_or_one_credential(db):
    for route in (
        "/api/v2/auth/webauthn/register/begin",
        "/api/v2/auth/webauthn/register/finish",
    ):
        h = _call(route, "POST", {"credential": {}})
        assert h.code == 401, route
        assert _body(h) == {"ok": False, "error": "unauthorized"}
        dumped = json.dumps(_body(h))
        assert SECRET not in dumped
        assert "token" not in dumped.lower() or "unauthorized" in dumped
    _register(db)
    for route in (
        "/api/v2/auth/webauthn/register/begin",
        "/api/v2/auth/webauthn/register/finish",
    ):
        h = _call(route, "POST", {"credential": {}})
        assert h.code == 401, route
        assert _body(h)["error"] == "unauthorized"


def test_register_with_ops_secret_then_session_has_credentials(db):
    key, out = _register(db)
    assert out["ok"] is True
    assert out["credential_id"]
    sess = _call("/api/v2/auth/session")
    assert sess.code == 200
    payload = _body(sess)
    assert payload["ok"] is True
    assert payload["has_credentials"] is True
    assert payload["authenticated"] is False
    assert payload["auth_method"] is None
    assert sess.sent_map.get("Cache-Control") == "no-store"


def test_login_sets_cookie_and_personal_routes_accept_session_only(db):
    key, _out = _register(db)
    _begin, finish, _ch = _login(key)
    assert finish.code == 200, _body(finish)
    body = _body(finish)
    assert body["ok"] is True
    assert body["authenticated"] is True
    assert "token" not in body
    cookie = _set_cookie(finish)
    assert cookie
    assert "HttpOnly" in cookie
    assert "Secure" in cookie
    assert "SameSite=Lax" in cookie
    assert "Path=/" in cookie
    assert "Max-Age=" in cookie
    token = _token_from_set_cookie(cookie)
    jar = f"{wa.COOKIE_NAME}={token}"
    hold = _call("/api/v2/personal/holdings", cookie=jar)
    watch = _call("/api/v2/personal/watchlist", cookie=jar)
    assert hold.code == 200, _body(hold)
    assert watch.code == 200, _body(watch)
    con = sqlite3.connect(db)
    hashes = [r[0] for r in con.execute("SELECT token_hash FROM user_auth_sessions")]
    con.close()
    assert hashes
    assert token not in hashes
    assert hashlib.sha256(token.encode("ascii")).hexdigest() in hashes


def test_apple_passkey_sign_count_zero_twice(db):
    key, _out = _register(db)
    first = _login(key)[1]
    assert first.code == 200, _body(first)
    second = _login(key)[1]
    assert second.code == 200, _body(second)


def test_replay_expiry_and_cross_purpose_challenge(db):
    key, _out = _register(db)
    begin = _call("/api/v2/auth/webauthn/login/begin", "POST", {})
    challenge = _body(begin)["options"]["challenge"]
    cred = key.assertion(challenge, sign_count=0)
    first = _call("/api/v2/auth/webauthn/login/finish", "POST", {"credential": cred})
    assert first.code == 200, _body(first)
    replay = _call("/api/v2/auth/webauthn/login/finish", "POST", {"credential": cred})
    assert replay.code in (400, 401)
    assert _body(replay)["ok"] is False
    assert _body(replay)["error"] in {"challenge_invalid", "auth_failed"}

    expired_ch = bytes_to_base64url(b"expired-6d4a-challenge-bytes!!!!")
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO user_webauthn_challenges(challenge, purpose, expires_at, created_at)"
        " VALUES (?,?,?,?)",
        (expired_ch, "login", 1, "2020-01-01T00:00:00+08:00"),
    )
    con.commit()
    con.close()
    expired = _call(
        "/api/v2/auth/webauthn/login/finish",
        "POST",
        {"credential": key.assertion(expired_ch, sign_count=0)},
    )
    assert expired.code in (400, 401)
    assert _body(expired)["error"] in {"challenge_invalid", "auth_failed"}

    reg_begin = _call("/api/v2/auth/webauthn/register/begin", "POST", {}, secret=SECRET)
    reg_ch = _body(reg_begin)["options"]["challenge"]
    crossed = _call(
        "/api/v2/auth/webauthn/login/finish",
        "POST",
        {"credential": key.assertion(reg_ch, sign_count=0)},
    )
    assert crossed.code in (400, 401)
    assert _body(crossed)["ok"] is False
    assert _body(crossed)["error"] in {"challenge_invalid", "auth_failed"}


def test_logout_revokes_cookie_back_to_401(db):
    key, _out = _register(db)
    finish = _login(key)[1]
    token = _token_from_set_cookie(_set_cookie(finish))
    jar = f"{wa.COOKIE_NAME}={token}"
    assert _call("/api/v2/personal/holdings", cookie=jar).code == 200
    bye = _call("/api/v2/auth/logout", "POST", {}, cookie=jar)
    assert bye.code == 200
    assert _body(bye)["ok"] is True
    clear = _set_cookie(bye)
    assert "Max-Age=0" in clear
    after = _call("/api/v2/personal/holdings", cookie=jar)
    assert after.code == 401
    assert _body(after) == {"ok": False, "error": "unauthorized"}


def test_personal_still_401_without_secret_or_cookie_and_sessions_store_hash_only(db):
    for route in (
        "/api/v2/personal/holdings",
        "/api/v2/personal/watchlist",
        "/api/v2/personal/export",
    ):
        h = _call(route)
        assert h.code == 401, route
        assert _body(h) == {"ok": False, "error": "unauthorized"}
        dumped = json.dumps(_body(h))
        assert SECRET not in dumped
    none = _call("/api/v2/auth/webauthn/login/begin", "POST", {})
    assert none.code == 404
    assert _body(none) == {"ok": False, "error": "no_credentials"}
    key, _out = _register(db)
    finish = _login(key)[1]
    token = _token_from_set_cookie(_set_cookie(finish))
    con = sqlite3.connect(db)
    rows = list(con.execute("SELECT token_hash, credential_id FROM user_auth_sessions"))
    dumped_db = " ".join(" ".join(str(x) for x in row) for row in rows)
    con.close()
    assert token not in dumped_db
    assert hashlib.sha256(token.encode("ascii")).hexdigest() in dumped_db


def test_prod_db_untouched():
    if _INITIAL_PROD_DB_SHA is None:
        return
    assert PROD_DB.exists()
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
