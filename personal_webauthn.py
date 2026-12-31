# -*- coding: utf-8 -*-
"""iPhone Face ID／Passkey（WebAuthn）註冊、登入與 Session Cookie。

RP ID／Origin 只認公開網址或環境覆寫，不採伺服器內埠。資料庫只存 Session 的
SHA-256，不存明文 Token。Apple Passkey 的 sign_count 可一直是 0。
"""
from __future__ import annotations

import base64
import hashlib
import os
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import bytes_to_base64url, options_to_json_dict
from webauthn.helpers.base64url_to_bytes import base64url_to_bytes
from webauthn.helpers.parse_authentication_credential_json import (
    parse_authentication_credential_json,
)
from webauthn.helpers.parse_client_data_json import parse_client_data_json
from webauthn.helpers.parse_registration_credential_json import (
    parse_registration_credential_json,
)
from webauthn.helpers.structs import (
    AuthenticatorAttachment,
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

TAIPEI = timezone(timedelta(hours=8))
COOKIE_NAME = "wayne_auth_session"
RP_NAME = "WayneBot"
USER_NAME = "wayne"
USER_ID = b"waynebot-family-owner"
CHALLENGE_TTL_MAX_S = 300
SESSION_TTL_DEFAULT_S = 7 * 24 * 3600
PURPOSE_REGISTER = "register"
PURPOSE_LOGIN = "login"


def _now_iso() -> str:
    return datetime.now(TAIPEI).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000;")
    return conn


def rp_id_and_origin() -> Tuple[str, str]:
    """公開網址推 RP ID／Origin；環境變數可覆寫。不採內埠 http。"""
    rp_override = (os.getenv("WAYNE_WEBAUTHN_RP_ID") or "").strip()
    origin_override = (os.getenv("WAYNE_WEBAUTHN_ORIGIN") or "").strip().rstrip("/")
    from config import get_public_base_url

    parsed = urlparse(get_public_base_url())
    rp_id = rp_override or (parsed.hostname or "")
    origin = origin_override or f"{parsed.scheme}://{parsed.netloc}"
    if not rp_id or not origin:
        raise ValueError("webauthn_rp_unconfigured")
    return rp_id, origin


def challenge_ttl_s() -> int:
    try:
        raw = int((os.getenv("WAYNE_WEBAUTHN_CHALLENGE_TTL_S") or str(CHALLENGE_TTL_MAX_S)).strip())
    except ValueError:
        raw = CHALLENGE_TTL_MAX_S
    return max(1, min(CHALLENGE_TTL_MAX_S, raw))


def session_ttl_s() -> int:
    try:
        raw = int((os.getenv("WAYNE_AUTH_SESSION_TTL_S") or str(SESSION_TTL_DEFAULT_S)).strip())
    except ValueError:
        raw = SESSION_TTL_DEFAULT_S
    return max(60, raw)


def _hash_token(token: str) -> str:
    return hashlib.sha256(str(token or "").encode("ascii")).hexdigest()


def session_cookie_header(token: str, *, ttl: Optional[int] = None) -> str:
    age = int(ttl if ttl is not None else session_ttl_s())
    return (
        f"{COOKIE_NAME}={token}; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age={age}"
    )


def clear_session_cookie_header() -> str:
    return f"{COOKIE_NAME}=; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age=0"


def parse_session_token_from_cookie(cookie_header: str) -> str:
    raw = str(cookie_header or "")
    for part in raw.split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name.strip() == COOKIE_NAME:
            return value.strip()
    return ""


def has_registered_credentials(db_path: str) -> bool:
    try:
        conn = _connect(db_path)
        try:
            row = conn.execute("SELECT 1 FROM user_webauthn_credentials LIMIT 1").fetchone()
            return bool(row)
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def _purge_expired_challenges(conn: sqlite3.Connection, now: int) -> None:
    conn.execute("DELETE FROM user_webauthn_challenges WHERE expires_at < ?", (now,))


def _store_challenge(db_path: str, challenge_b64: str, purpose: str) -> None:
    now = int(time.time())
    conn = _connect(db_path)
    try:
        _purge_expired_challenges(conn, now)
        conn.execute(
            "INSERT OR REPLACE INTO user_webauthn_challenges"
            "(challenge, purpose, expires_at, created_at) VALUES (?,?,?,?)",
            (challenge_b64, purpose, now + challenge_ttl_s(), _now_iso()),
        )
        conn.commit()
    finally:
        conn.close()


def _consume_challenge(db_path: str, challenge_b64: str, purpose: str) -> Optional[bytes]:
    """原子取出並立刻刪除：單次有效，purpose 必須相符，過期即廢。"""
    now = int(time.time())
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _purge_expired_challenges(conn, now)
        row = conn.execute(
            "SELECT challenge FROM user_webauthn_challenges"
            " WHERE challenge=? AND purpose=? AND expires_at>=?",
            (challenge_b64, purpose, now),
        ).fetchone()
        if not row:
            conn.commit()
            return None
        conn.execute(
            "DELETE FROM user_webauthn_challenges WHERE challenge=?",
            (challenge_b64,),
        )
        conn.commit()
        return base64url_to_bytes(challenge_b64)
    except sqlite3.Error:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        return None
    finally:
        conn.close()


def _list_descriptors(db_path: str) -> list:
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "SELECT credential_id, transports FROM user_webauthn_credentials"
        ).fetchall()
    finally:
        conn.close()
    out = []
    for row in rows or []:
        transports = []
        for item in str(row["transports"] or "").split(","):
            item = item.strip()
            if not item:
                continue
            try:
                transports.append(AuthenticatorTransport(item))
            except ValueError:
                continue
        out.append(
            PublicKeyCredentialDescriptor(
                id=base64url_to_bytes(str(row["credential_id"])),
                transports=transports or [AuthenticatorTransport.INTERNAL],
            )
        )
    return out


def _credential_payload(body: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(body, dict):
        return None
    inner = body.get("credential")
    if isinstance(inner, dict):
        return inner
    if "id" in body and "response" in body:
        return body
    return None


def begin_register(db_path: str) -> Dict[str, Any]:
    rp_id, _origin = rp_id_and_origin()
    options = generate_registration_options(
        rp_id=rp_id,
        rp_name=RP_NAME,
        user_name=USER_NAME,
        user_id=USER_ID,
        user_display_name=USER_NAME,
        timeout=60000,
        authenticator_selection=AuthenticatorSelectionCriteria(
            authenticator_attachment=AuthenticatorAttachment.PLATFORM,
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=_list_descriptors(db_path),
    )
    _store_challenge(db_path, bytes_to_base64url(options.challenge), PURPOSE_REGISTER)
    return {"ok": True, "options": options_to_json_dict(options)}


def finish_register(db_path: str, body: Any) -> Dict[str, Any]:
    cred = _credential_payload(body)
    if cred is None:
        return {"ok": False, "error": "register_failed"}
    try:
        parsed = parse_registration_credential_json(cred)
        client_data = parse_client_data_json(parsed.response.client_data_json)
        challenge_b64 = bytes_to_base64url(client_data.challenge)
    except Exception:
        return {"ok": False, "error": "register_failed"}
    expected = _consume_challenge(db_path, challenge_b64, PURPOSE_REGISTER)
    if expected is None:
        return {"ok": False, "error": "challenge_invalid"}
    rp_id, origin = rp_id_and_origin()
    try:
        verified = verify_registration_response(
            credential=cred,
            expected_challenge=expected,
            expected_rp_id=rp_id,
            expected_origin=origin,
            require_user_verification=True,
        )
    except Exception:
        return {"ok": False, "error": "register_failed"}
    cred_id = bytes_to_base64url(verified.credential_id)
    transports = ""
    raw_transports = (cred.get("response") or {}).get("transports") if isinstance(cred.get("response"), dict) else None
    if isinstance(raw_transports, list):
        transports = ",".join(str(x) for x in raw_transports if x)
    conn = _connect(db_path)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO user_webauthn_credentials"
            "(credential_id, public_key_b64, sign_count, transports, label, created_at, last_used_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (
                cred_id,
                base64.b64encode(verified.credential_public_key).decode("ascii"),
                int(verified.sign_count or 0),
                transports,
                "",
                _now_iso(),
                None,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "credential_id": cred_id}


def begin_login(db_path: str) -> Dict[str, Any]:
    allow = _list_descriptors(db_path)
    if not allow:
        return {"ok": False, "error": "no_credentials"}
    rp_id, _origin = rp_id_and_origin()
    options = generate_authentication_options(
        rp_id=rp_id,
        timeout=60000,
        allow_credentials=allow,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    _store_challenge(db_path, bytes_to_base64url(options.challenge), PURPOSE_LOGIN)
    return {"ok": True, "options": options_to_json_dict(options)}


def finish_login(db_path: str, body: Any) -> Dict[str, Any]:
    cred = _credential_payload(body)
    if cred is None:
        return {"ok": False, "error": "auth_failed"}
    try:
        parsed = parse_authentication_credential_json(cred)
        client_data = parse_client_data_json(parsed.response.client_data_json)
        challenge_b64 = bytes_to_base64url(client_data.challenge)
        cred_id = bytes_to_base64url(parsed.raw_id)
    except Exception:
        return {"ok": False, "error": "auth_failed"}
    expected = _consume_challenge(db_path, challenge_b64, PURPOSE_LOGIN)
    if expected is None:
        return {"ok": False, "error": "challenge_invalid"}
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT credential_id, public_key_b64, sign_count FROM user_webauthn_credentials"
            " WHERE credential_id=?",
            (cred_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return {"ok": False, "error": "auth_failed"}
    rp_id, origin = rp_id_and_origin()
    try:
        public_key = base64.b64decode(str(row["public_key_b64"]))
        verified = verify_authentication_response(
            credential=cred,
            expected_challenge=expected,
            expected_rp_id=rp_id,
            expected_origin=origin,
            credential_public_key=public_key,
            credential_current_sign_count=int(row["sign_count"] or 0),
            require_user_verification=True,
        )
    except Exception:
        return {"ok": False, "error": "auth_failed"}
    token = secrets.token_urlsafe(32)
    token_hash = _hash_token(token)
    ttl = session_ttl_s()
    now = int(time.time())
    conn = _connect(db_path)
    try:
        conn.execute(
            "UPDATE user_webauthn_credentials SET sign_count=?, last_used_at=? WHERE credential_id=?",
            (int(verified.new_sign_count), _now_iso(), cred_id),
        )
        conn.execute(
            "INSERT INTO user_auth_sessions"
            "(token_hash, credential_id, expires_at, created_at, last_seen_at)"
            " VALUES (?,?,?,?,?)",
            (token_hash, cred_id, now + ttl, _now_iso(), _now_iso()),
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "ok": True,
        "authenticated": True,
        "token": token,
        "ttl": ttl,
        "set_cookie": session_cookie_header(token, ttl=ttl),
    }


def verify_session_token(db_path: str, token: str) -> bool:
    raw = str(token or "").strip()
    if not raw:
        return False
    try:
        now = int(time.time())
        digest = _hash_token(raw)
        conn = _connect(db_path)
        try:
            row = conn.execute(
                "SELECT token_hash FROM user_auth_sessions"
                " WHERE token_hash=? AND expires_at>=?",
                (digest, now),
            ).fetchone()
            if not row:
                return False
            conn.execute(
                "UPDATE user_auth_sessions SET last_seen_at=? WHERE token_hash=?",
                (_now_iso(), digest),
            )
            conn.commit()
            return True
        finally:
            conn.close()
    except Exception:
        return False


def revoke_session_token(db_path: str, token: str) -> None:
    raw = str(token or "").strip()
    if not raw:
        return
    try:
        digest = _hash_token(raw)
        conn = _connect(db_path)
        try:
            conn.execute("DELETE FROM user_auth_sessions WHERE token_hash=?", (digest,))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        return
