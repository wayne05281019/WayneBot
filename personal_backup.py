# -*- coding: utf-8 -*-
"""PR 6D-2D：個人帳本原子加密備份與還原演練。

金鑰只從環境變數讀（WAYNE_BACKUP_KEY，否則衍生自 WAYNE_OPS_SECRET）。
缺密鑰安全略過、不炸服務、日誌不印明文。寫檔一律先暫存再 os.replace。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Sequence
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

TAIPEI = ZoneInfo("Asia/Taipei")
MAGIC = b"WB1B"
VERSION = 1
SALT_LEN = 16
NONCE_LEN = 16
TAG_LEN = 32
PBKDF2_ROUNDS = 120_000
PERSONAL_TABLES: Sequence[str] = (
    "user_entry_snapshots",
    "user_watchlist_notes",
    "user_holdings",
    "user_watchlist",
    "user_watchlist_categories",
)
REQUIRED_FIELDS = {
    "user_entry_snapshots": ("symbol", "avg_cost", "shares", "status"),
    "user_watchlist_notes": ("symbol", "star_level"),
    "user_holdings": ("symbol",),
    "user_watchlist": ("symbol",),
    "user_watchlist_categories": ("name",),
}


def _now_iso(now: Optional[datetime] = None) -> str:
    stamp = now or datetime.now(TAIPEI)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=TAIPEI)
    return stamp.astimezone(TAIPEI).isoformat(timespec="seconds")


def resolve_backup_key(explicit: Optional[str] = None) -> Optional[str]:
    """回傳密鑰字串；缺則 None。永不把值寫進 log。"""
    if explicit is not None:
        text = str(explicit).strip()
        return text or None
    for name in ("WAYNE_BACKUP_KEY", "WAYNE_OPS_SECRET"):
        raw = str(os.getenv(name) or "").strip()
        if raw:
            return raw
    return None


def derive_key(secret: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac(
        "sha256",
        str(secret).encode("utf-8"),
        salt,
        PBKDF2_ROUNDS,
        dklen=32,
    )


def _xor_stream(key: bytes, nonce: bytes, data: bytes) -> bytes:
    out = bytearray(len(data))
    offset = 0
    counter = 0
    while offset < len(data):
        block = hashlib.sha256(key + nonce + counter.to_bytes(8, "big")).digest()
        take = min(len(block), len(data) - offset)
        for i in range(take):
            out[offset + i] = data[offset + i] ^ block[i]
        offset += take
        counter += 1
    return bytes(out)


def encrypt_bytes(plain: bytes, secret: str) -> bytes:
    salt = os.urandom(SALT_LEN)
    nonce = os.urandom(NONCE_LEN)
    key = derive_key(secret, salt)
    cipher = _xor_stream(key, nonce, plain)
    tag = hmac.new(key, salt + nonce + cipher, hashlib.sha256).digest()
    return MAGIC + bytes([VERSION]) + salt + nonce + tag + cipher


def decrypt_bytes(blob: bytes, secret: str) -> bytes:
    if not blob or len(blob) < 5 + SALT_LEN + NONCE_LEN + TAG_LEN:
        raise ValueError("backup_truncated")
    if blob[:4] != MAGIC:
        raise ValueError("backup_magic")
    if blob[4] != VERSION:
        raise ValueError("backup_version")
    salt = blob[5:21]
    nonce = blob[21:37]
    tag = blob[37:69]
    cipher = blob[69:]
    key = derive_key(secret, salt)
    expect = hmac.new(key, salt + nonce + cipher, hashlib.sha256).digest()
    if not hmac.compare_digest(expect, tag):
        raise ValueError("backup_auth")
    return _xor_stream(key, nonce, cipher)


def atomic_write_bytes(path: str, data: bytes) -> None:
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".wb1b-", suffix=".tmp", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, str(dest))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return bool(row)


def dump_personal_tables(db_path: str) -> Dict[str, Any]:
    """唯讀匯出個人表。缺檔／缺表回空列，不建表、不寫庫。"""
    from personal_ledger import dump_personal_tables_readonly

    return dump_personal_tables_readonly(db_path)


def plaintext_snapshot(bundle: Dict[str, Any]) -> str:
    """去敏純文字摘要：只列表名與筆數，不含密鑰與全文筆記。"""
    tables = (bundle or {}).get("tables") or {}
    lines = [
        "個人帳本去敏摘要",
        f"匯出時間 {(bundle or {}).get('exported_at') or '—'}",
    ]
    for name in PERSONAL_TABLES:
        block = tables.get(name) or {}
        n = int(block.get("count") or len(block.get("rows") or []) or 0)
        lines.append(f"{name} {n} 筆")
    return "\n".join(lines)


def backup_personal_ledger(
    db_path: str,
    dest_path: str,
    *,
    key: Optional[str] = None,
    plaintext_snapshot_path: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """加密備份。缺密鑰略過。plaintext_snapshot_path 僅在明確指定時寫去敏摘要。"""
    secret = resolve_backup_key(key)
    out: Dict[str, Any] = {
        "ok": False,
        "skipped": "",
        "path": dest_path,
        "counts": {},
    }
    if not secret:
        out["skipped"] = "missing_key"
        logger.info("個人加密備份略過：未設定備份密鑰")
        return out
    if not db_path or not Path(db_path).is_file():
        out["skipped"] = "missing_db"
        logger.info("個人加密備份略過：資料庫檔不存在")
        return out
    bundle = dump_personal_tables(db_path)
    bundle["exported_at"] = bundle.get("exported_at") or _now_iso(now)
    counts = {
        name: int((bundle.get("tables") or {}).get(name, {}).get("count") or 0)
        for name in PERSONAL_TABLES
    }
    out["counts"] = counts
    payload = json.dumps(bundle, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    blob = encrypt_bytes(payload, secret)
    atomic_write_bytes(dest_path, blob)
    if plaintext_snapshot_path:
        atomic_write_bytes(
            plaintext_snapshot_path,
            plaintext_snapshot(bundle).encode("utf-8"),
        )
        out["snapshot"] = plaintext_snapshot_path
    out["ok"] = True
    try:
        prune_old_personal_backups(str(Path(dest_path).parent), keep=30)
    except Exception:
        logger.warning("個人備份清理舊檔失敗（主備份仍成功）", exc_info=True)
    logger.info("個人加密備份完成 tables=%s", ",".join(f"{k}:{v}" for k, v in counts.items()))
    return out


def decrypt_backup_file(backup_path: str, key: str) -> Dict[str, Any]:
    raw = Path(backup_path).read_bytes()
    plain = decrypt_bytes(raw, key)
    return json.loads(plain.decode("utf-8"))


def verify_backup_restore_drill(backup_path: str, key: str) -> Dict[str, Any]:
    """純函式：解密到記憶體／暫存核對筆數與欄位，不寫回正式庫。"""
    result: Dict[str, Any] = {
        "ok": False,
        "reason": "",
        "counts": {},
        "missing_fields": [],
    }
    secret = resolve_backup_key(key)
    if not secret:
        result["reason"] = "missing_key"
        return result
    try:
        bundle = decrypt_backup_file(backup_path, secret)
    except (ValueError, json.JSONDecodeError, OSError, UnicodeDecodeError):
        result["reason"] = "bad_key"
        return result
    from personal_ledger import verify_exported_bundle

    check = verify_exported_bundle(bundle)
    result.update(check)
    return result


def default_backup_path(db_path: str, *, now: Optional[datetime] = None) -> str:
    stamp = now or datetime.now(TAIPEI)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=TAIPEI)
    day = stamp.astimezone(TAIPEI).strftime("%Y%m%d")
    parent = Path(db_path).resolve().parent
    return str(parent / "personal_backups" / f"personal-{day}.wb1b")


def _backup_name_affixes() -> tuple[str, str]:
    """與 default_backup_path 同源：前綴 personal-、副檔名 .wb1b。"""
    sample = Path(default_backup_path("wayne_market.db"))
    suffix = sample.suffix or ".wb1b"
    stem = sample.stem
    prefix = stem.rsplit("-", 1)[0] + "-" if "-" in stem else "personal-"
    return prefix, suffix


def _resolved_under(path: Path, root: Path) -> bool:
    try:
        dest = path.resolve()
        base = root.resolve()
    except OSError as exc:
        raise ValueError("backup_path_escape") from exc
    dest_s = str(dest)
    base_s = str(base)
    return dest_s == base_s or dest_s.startswith(base_s + os.sep)


def restore_personal_backup_bytes(
    db_path: str,
    encrypted_bytes: bytes,
    passphrase: str,
    *,
    user_id: str = "owner",
) -> Dict[str, Any]:
    secret = str(passphrase or "").strip()
    if not secret:
        raise ValueError("missing_key")
    try:
        plain = decrypt_bytes(encrypted_bytes, secret)
        bundle = json.loads(plain.decode("utf-8"))
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("bad_key") from exc
    if not isinstance(bundle, dict):
        raise ValueError("integrity")
    from personal_ledger import restore_personal_tables_from_bundle

    con = sqlite3.connect(str(db_path), timeout=5.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=5000")
    try:
        out = restore_personal_tables_from_bundle(con, bundle, user_id=user_id)
    finally:
        con.close()
    return {
        "ok": True,
        "user_id": out.get("user_id"),
        "restored": out.get("restored") or {},
        "verify": out.get("verify") or {},
    }


def restore_personal_backup_file(
    db_path: str,
    backup_path: str,
    passphrase: str,
    *,
    user_id: str = "owner",
    allowed_dir: Optional[str] = None,
) -> Dict[str, Any]:
    raw = str(backup_path or "")
    if ".." in Path(raw).parts or ".." in raw:
        raise ValueError("backup_path_escape")
    if allowed_dir:
        name = Path(raw).name
        if not name or name != raw.replace("\\", "/").rstrip("/").split("/")[-1]:
            raise ValueError("backup_path_escape")
        if name != raw:
            raise ValueError("backup_path_escape")
        root = Path(allowed_dir)
        candidate = root / name
        if not _resolved_under(candidate, root) or candidate.resolve().parent != root.resolve():
            raise ValueError("backup_path_escape")
        raw_path = candidate
    else:
        raw_path = Path(raw)
    if not raw_path.is_file():
        raise ValueError("backup_missing")
    blob = raw_path.read_bytes()
    return restore_personal_backup_bytes(db_path, blob, passphrase, user_id=user_id)


def list_encrypted_personal_backups(backup_dir: str) -> list:
    folder = Path(backup_dir)
    if not folder.is_dir():
        return []
    prefix, suffix = _backup_name_affixes()
    out = []
    try:
        entries = list(folder.iterdir())
    except OSError:
        return []
    for path in entries:
        try:
            if not path.is_file():
                continue
            name = path.name
            if not name.startswith(prefix) or not name.endswith(suffix):
                continue
            if ".." in name or "/" in name:
                continue
            stat = path.stat()
            out.append(
                {
                    "filename": name,
                    "size": int(stat.st_size),
                    "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                }
            )
        except OSError:
            continue
    out.sort(key=lambda row: row.get("mtime") or "", reverse=True)
    return out


def prune_old_personal_backups(backup_dir: str, keep: int = 30) -> int:
    """只刪本模組備份檔中超過 keep 份的較舊者。目錄／正式庫／損毀檔一律不碰。"""
    folder = Path(backup_dir)
    if keep < 0 or not folder.is_dir():
        return 0
    prefix, suffix = _backup_name_affixes()
    candidates: list[Path] = []
    try:
        entries = list(folder.iterdir())
    except OSError:
        logger.warning("個人備份目錄讀取失敗 path=%s", folder, exc_info=True)
        return 0
    for path in entries:
        try:
            if not path.is_file():
                continue
            name = path.name
            if name == "wayne_market.db" or ".corrupt-" in name:
                continue
            if not name.startswith(prefix) or not name.endswith(suffix):
                continue
            if not path.is_file():
                continue
            candidates.append(path)
        except OSError:
            continue
    candidates.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    removed = 0
    for stale in candidates[keep:]:
        try:
            if stale.name == "wayne_market.db" or not stale.is_file():
                continue
            stale.unlink()
            removed += 1
        except OSError:
            logger.warning("個人備份舊檔刪除失敗 path=%s", stale, exc_info=True)
    return removed
