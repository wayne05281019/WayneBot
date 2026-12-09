#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全量選股快照：讀 data/screener_full_snapshot.json.gz → 冪等同步進 DB。

保護 is_manual_override=true／MANUAL 列不被覆蓋。
"""
from __future__ import annotations

import gzip
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from zoneinfo import ZoneInfo

from theme_concepts import ensure_concept_columns
from theme_taxonomy import (
    SRC_MANUAL,
    TAG_CONCEPT,
    TAG_CORE,
    _connect,
    ensure_tag,
    ensure_theme_taxonomy_tables,
    upsert_mapping,
    upsert_stock,
)

ROOT = Path(__file__).resolve().parent
# Render 永久碟掛在 data/，會蓋住 git 版控檔；快照主路徑改放 assets/
_SNAPSHOT_CANDIDATES = (
    ROOT / "assets" / "screener_full_snapshot.json.gz",
    ROOT / "data" / "screener_full_snapshot.json.gz",
)
TP = ZoneInfo("Asia/Taipei")


def resolve_snapshot_path() -> Path:
    for p in _SNAPSHOT_CANDIDATES:
        if p.is_file():
            return p
    return _SNAPSHOT_CANDIDATES[0]


SNAPSHOT_PATH = resolve_snapshot_path()


def _now() -> str:
    return datetime.now(TP).strftime("%Y-%m-%dT%H:%M:%S%z")


def load_snapshot(path: Path | None = None) -> Dict[str, Any]:
    p = path or resolve_snapshot_path()
    with gzip.open(p, "rb") as f:
        return json.loads(f.read().decode("utf-8"))


def db_snapshot_version(conn: sqlite3.Connection) -> Optional[str]:
    try:
        row = conn.execute(
            "SELECT value FROM screener_snapshot_meta WHERE key='snapshot_version'"
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if not row:
        return None
    return str(row[0])


def set_db_snapshot_version(conn: sqlite3.Connection, version: str) -> None:
    conn.execute(
        """
        INSERT INTO screener_snapshot_meta(key, value, updated_at)
        VALUES('snapshot_version', ?, ?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
        """,
        (version, _now()),
    )


def _tag_key(tag_type: str, major: str, sub: str, concept_code: Optional[str]) -> Tuple:
    if tag_type == TAG_CONCEPT and concept_code:
        return ("CONCEPT", concept_code)
    return ("CORE", major, sub)


def sync_screener_snapshot(
    db_path: str,
    *,
    snapshot_path: Path | None = None,
    force: bool = False,
) -> Dict[str, Any]:
    """版本不同或空庫 → 單一交易同步全量；保留 manual override。"""
    ensure_theme_taxonomy_tables(db_path)
    path = snapshot_path or resolve_snapshot_path()
    if not path.is_file():
        return {
            "ok": False,
            "error": "snapshot_missing",
            "path": str(path),
            "tried": [str(p) for p in _SNAPSHOT_CANDIDATES],
        }

    snap = load_snapshot(path)
    version = str(snap.get("snapshot_version") or "")
    if not version:
        return {"ok": False, "error": "snapshot_version_missing"}

    conn = _connect(db_path)
    try:
        ensure_concept_columns(conn)
        cur_ver = db_snapshot_version(conn)
        stock_n = int(conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0])
        map_n = int(conn.execute("SELECT COUNT(*) FROM stock_tag_mapping").fetchone()[0])
        if not force and cur_ver == version and stock_n >= 2300 and map_n >= 2000:
            return {
                "ok": True,
                "skipped": True,
                "reason": "version_match",
                "snapshot_version": version,
                "stocks": stock_n,
                "mappings": map_n,
            }

        # --- 單一交易同步 ---
        stocks = snap.get("stocks") or []
        tags = snap.get("taxonomy_tags") or []
        maps = snap.get("stock_tag_mapping") or []

        for s in stocks:
            sid = str(s.get("stock_id") or "").strip()
            if not sid:
                continue
            mkt = str(s.get("market") or "TWSE").upper()
            if mkt not in ("TWSE", "TPEX", "EMERGING"):
                mkt = "TWSE"
            upsert_stock(
                conn,
                stock_id=sid,
                name=str(s.get("name") or sid),
                market=mkt,
                capital_twd=s.get("capital_twd"),
                official_industry=s.get("official_industry"),
                business_summary=s.get("business_summary"),
            )
            conn.execute(
                """
                UPDATE stocks
                   SET latest_close=?, market_cap_billion=?
                 WHERE stock_id=?
                """,
                (s.get("latest_close"), s.get("market_cap_billion"), sid),
            )

        # 重建 tag_id 對照（依 major/sub 或 concept_code；CONCEPT 先認既有 code）
        code_to_tid: Dict[str, int] = {}
        core_to_tid: Dict[Tuple[str, str], int] = {}
        for t in tags:
            tag_type = str(t.get("tag_type") or TAG_CORE)
            major = str(t.get("major_sector") or "")
            sub = str(t.get("sub_sector") or "")
            code = t.get("concept_code")
            if tag_type == TAG_CONCEPT and code:
                row = conn.execute(
                    "SELECT tag_id FROM taxonomy_tags WHERE concept_code=?",
                    (str(code),),
                ).fetchone()
                if row:
                    tid = int(row[0])
                    conn.execute(
                        """
                        UPDATE taxonomy_tags
                           SET major_sector=?, sub_sector=?, concept_group=?, display_order=?
                         WHERE tag_id=?
                        """,
                        (
                            major or "CONCEPT",
                            sub or str(code),
                            t.get("concept_group"),
                            t.get("display_order"),
                            tid,
                        ),
                    )
                else:
                    tid = ensure_tag(
                        conn,
                        major_sector=major or "CONCEPT",
                        sub_sector=sub or str(code),
                        tag_type=TAG_CONCEPT,
                    )
                    conn.execute(
                        """
                        UPDATE taxonomy_tags
                           SET concept_code=?, concept_group=?, display_order=?
                         WHERE tag_id=?
                        """,
                        (
                            str(code),
                            t.get("concept_group"),
                            t.get("display_order"),
                            tid,
                        ),
                    )
                code_to_tid[str(code)] = tid
            else:
                tid = ensure_tag(conn, major_sector=major, sub_sector=sub, tag_type=tag_type)
                core_to_tid[(major, sub)] = tid

        # 既有 manual 保護鍵
        protected = set()
        for r in conn.execute(
            """
            SELECT m.stock_id, t.tag_type, t.major_sector, t.sub_sector, t.concept_code
              FROM stock_tag_mapping m
              JOIN taxonomy_tags t ON t.tag_id=m.tag_id
             WHERE m.is_manual_override=1 OR m.source=?
            """,
            (SRC_MANUAL,),
        ):
            protected.add(
                (
                    str(r["stock_id"]),
                    _tag_key(
                        str(r["tag_type"]),
                        str(r["major_sector"]),
                        str(r["sub_sector"]),
                        r["concept_code"],
                    ),
                )
            )

        # 刪除非人工 mapping，再寫入快照（人工列保留）
        conn.execute(
            """
            DELETE FROM stock_tag_mapping
             WHERE is_manual_override=0 AND source != ?
            """,
            (SRC_MANUAL,),
        )

        applied = 0
        skipped_manual = 0
        for m in maps:
            sid = str(m.get("stock_id") or "").strip()
            if not sid:
                continue
            tag_type = str(m.get("tag_type") or TAG_CORE)
            major = str(m.get("major_sector") or "")
            sub = str(m.get("sub_sector") or "")
            code = m.get("concept_code")
            key = _tag_key(tag_type, major, sub, code)
            if (sid, key) in protected:
                skipped_manual += 1
                continue
            if tag_type == TAG_CONCEPT and code:
                tid = code_to_tid.get(str(code))
                if tid is None:
                    row = conn.execute(
                        "SELECT tag_id FROM taxonomy_tags WHERE concept_code=?",
                        (str(code),),
                    ).fetchone()
                    if row:
                        tid = int(row[0])
                    else:
                        tid = ensure_tag(
                            conn,
                            major_sector=major or "CONCEPT",
                            sub_sector=sub or str(code),
                            tag_type=TAG_CONCEPT,
                        )
                        conn.execute(
                            "UPDATE taxonomy_tags SET concept_code=? WHERE tag_id=?",
                            (code, tid),
                        )
                    code_to_tid[str(code)] = tid
            else:
                tid = core_to_tid.get((major, sub))
                if tid is None:
                    tid = ensure_tag(conn, major_sector=major, sub_sector=sub, tag_type=TAG_CORE)
                    core_to_tid[(major, sub)] = tid
            is_manual = bool(int(m.get("is_manual_override") or 0))
            src = str(m.get("source") or "HEURISTIC")
            upsert_mapping(
                conn,
                stock_id=sid,
                tag_id=tid,
                purity_grade=str(m.get("purity_grade") or "B"),
                is_primary=bool(int(m.get("is_primary") or 0)),
                is_manual_override=is_manual,
                rationale=str(m.get("rationale") or "")[:200],
                source=src if src else "HEURISTIC",
            )
            applied += 1

        set_db_snapshot_version(conn, version)
        conn.commit()

        stock_n = int(conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0])
        map_n = int(conn.execute("SELECT COUNT(*) FROM stock_tag_mapping").fetchone()[0])
        return {
            "ok": True,
            "skipped": False,
            "snapshot_version": version,
            "stocks": stock_n,
            "mappings": map_n,
            "applied_mappings": applied,
            "skipped_manual": skipped_manual,
            "file_stocks": len(stocks),
            "file_mappings": len(maps),
        }
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        return {"ok": False, "error": str(exc)}
    finally:
        conn.close()
