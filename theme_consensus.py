# -*- coding: utf-8 -*-
"""市場共識多標籤產業鏈字典（觀察層）。

用途：洞燭／輪入時把「官方 CMoney 鏈」翻譯成眼睛主題（機器人／太空AI／矽光子…）。
硬邊界：
- 非買訊；不准改 leave_zero／黃金買點
- 不准當 CMoney 佔比掃描母體（不發明一族、不取代 fine_share_table）
- 1 檔可多標籤；字典版本見 JSON
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent
DICT_PATH = ROOT / "docs" / "expert_notes" / "產業鏈" / "theme_consensus_dict_202612.json"


@lru_cache(maxsize=2)
def load_theme_consensus(path: str = "") -> Dict[str, Any]:
    p = Path(path) if path else DICT_PATH
    if not p.is_file():
        return {"version": "", "themes": [], "by_sid": {}, "buy_signal": False}
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return {"version": "", "themes": [], "by_sid": {}, "buy_signal": False}
    data.setdefault("by_sid", {})
    data.setdefault("themes", [])
    data["buy_signal"] = False
    return data


def clear_theme_consensus_cache() -> None:
    load_theme_consensus.cache_clear()


def _tags_from_db(sid: str, db_path: str) -> List[Dict[str, str]]:
    if not db_path:
        return []
    try:
        import sqlite3

        conn = sqlite3.connect(db_path, timeout=8.0)
        try:
            rows = conn.execute(
                """
                SELECT t.major_sector, t.sub_sector
                  FROM stock_tag_mapping m
                  JOIN taxonomy_tags t ON t.tag_id=m.tag_id
                 WHERE m.stock_id=?
                 ORDER BY m.is_primary DESC, m.purity_grade ASC
                """,
                (sid,),
            ).fetchall()
        finally:
            conn.close()
        out: List[Dict[str, str]] = []
        for major, minor in rows:
            maj = str(major or "").strip()
            if maj:
                out.append({"major": maj, "minor": str(minor or "").strip()})
        return out
    except Exception:
        return []


def theme_tags_for(sid: str, *, path: str = "", db_path: str = "") -> List[Dict[str, str]]:
    sid = str(sid or "").strip()
    if not sid:
        return []
    db_tags = _tags_from_db(sid, db_path)
    if db_tags:
        return db_tags
    row = (load_theme_consensus(path).get("by_sid") or {}).get(sid) or {}
    tags = row.get("tags") or []
    out: List[Dict[str, str]] = []
    for t in tags:
        if not isinstance(t, dict):
            continue
        major = str(t.get("major") or "").strip()
        minor = str(t.get("minor") or "").strip()
        if major:
            out.append({"major": major, "minor": minor})
    return out


def theme_faces_for(sid: str, *, path: str = "", db_path: str = "") -> List[str]:
    faces: List[str] = []
    seen = set()
    for t in theme_tags_for(sid, path=path, db_path=db_path):
        m = t.get("major") or ""
        # 對話顯示用短臉（去編號前綴）
        face = m
        if "_" in m and m.split("_", 1)[0].isdigit():
            face = m.split("_", 1)[1]
        # 與洞燭 prefer 對齊的別名
        aliases = {
            "太空AI與低軌衛星": "太空AI／低軌",
            "機器人與實體AI": "機器人",
            "矽光子與光通訊": "矽光子／光通訊",
        }
        for k, v in aliases.items():
            if k in face:
                face = v
                break
        if face and face not in seen:
            seen.add(face)
            faces.append(face)
    return faces


def sids_for_face(face: str, *, path: str = "", db_path: str = "") -> List[str]:
    face = str(face or "").strip()
    if not face:
        return []
    # 優先讀 SQLite 多標籤表（種子＋批次）；失敗再退 JSON 字典
    if db_path:
        try:
            from theme_taxonomy import theme_members_for_face

            db_hits = theme_members_for_face(db_path, face)
            if db_hits:
                return db_hits
        except Exception:
            pass
    out: List[str] = []
    seen = set()
    for sid, row in (load_theme_consensus(path).get("by_sid") or {}).items():
        for t in row.get("tags") or []:
            major = str((t or {}).get("major") or "").strip()
            minor = str((t or {}).get("minor") or "").strip()
            if (major == face or face in major or face in minor) and sid not in seen:
                seen.add(sid)
                out.append(str(sid))
                break
    return out


def bridge_hits_for_sids(
    sid_names: Sequence[Tuple[str, str]],
    *,
    path: str = "",
    db_path: str = "",
    prefer_faces: Optional[Sequence[str]] = None,
    max_faces: int = 2,
    max_names: int = 3,
) -> List[str]:
    """把一組官方鏈成員翻成「跟××有關：代號 名」白話行（不含「官方叫」句）。"""
    prefer = [str(x) for x in (prefer_faces or ()) if str(x)]
    if not db_path:
        try:
            from config import get_db_path

            db_path = str(get_db_path() or "")
        except Exception:
            db_path = ""
    buckets: Dict[str, List[Tuple[str, str]]] = {}
    for sid, name in sid_names:
        s = str(sid or "").strip()
        if not s:
            continue
        nm = str(name or "").strip()
        for face in theme_faces_for(s, path=path, db_path=db_path):
            buckets.setdefault(face, []).append((s, nm))
    if not buckets:
        return []
    order = list(prefer)
    order.extend(sorted(k for k in buckets.keys() if k not in order))
    lines: List[str] = []
    for face in order:
        if len(lines) >= max(0, int(max_faces)):
            break
        hits = buckets.get(face) or []
        if not hits:
            continue
        # 去重保序
        seen = set()
        uniq: List[Tuple[str, str]] = []
        for s, n in hits:
            if s in seen:
                continue
            seen.add(s)
            uniq.append((s, n))
        bits = [f"{s} {n}".strip() if n else s for s, n in uniq[: max(1, int(max_names))]]
        more = f"等{len(uniq)}檔" if len(uniq) > max_names else ""
        lines.append(f"跟{face}有關：{'、'.join(bits)}{more}")
    return lines
