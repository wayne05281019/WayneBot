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
    """只讀 SQLite 多標籤；切斷舊 JSON 備援（全市場 CONCEPT／CORE 已進庫）。"""
    sid = str(sid or "").strip()
    if not sid:
        return []
    if not db_path:
        try:
            from config import get_db_path

            db_path = str(get_db_path() or "")
        except Exception:
            db_path = ""
    return _tags_from_db(sid, db_path)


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
    """只讀 SQLite；切斷舊 JSON 備援。"""
    _ = path
    face = str(face or "").strip()
    if not face:
        return []
    if not db_path:
        try:
            from config import get_db_path

            db_path = str(get_db_path() or "")
        except Exception:
            db_path = ""
    if not db_path:
        return []
    try:
        from theme_taxonomy import theme_members_for_face

        return list(theme_members_for_face(db_path, face) or [])
    except Exception:
        return []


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


# 口語族群 → CONCEPT_*（洞燭主題雷達；非買訊、不與資金輪動合成一榜）
_CONCEPT_ORAL_ALIASES: Dict[str, str] = {
    "太空ai": "CONCEPT_SPACE_AI",
    "太空 a i": "CONCEPT_SPACE_AI",
    "太空": "CONCEPT_SPACE_AI",
    "低軌": "CONCEPT_SPACE_AI",
    "衛星": "CONCEPT_SPACE_AI",
    "低軌衛星": "CONCEPT_SPACE_AI",
    "星鏈": "CONCEPT_SPACE_AI",
    "機器人": "CONCEPT_ROBOTICS",
    "人形機器人": "CONCEPT_ROBOTICS",
    "工具機": "CONCEPT_ROBOTICS",
    "ipc": "CONCEPT_ROBOTICS",
    "矽光子": "CONCEPT_CPO",
    "光通訊": "CONCEPT_CPO",
    "cpo": "CONCEPT_CPO",
    "高速光": "CONCEPT_CPO",
    "液冷": "CONCEPT_LIQUID_COOLING",
    "散熱": "CONCEPT_LIQUID_COOLING",
    "bbu": "CONCEPT_BBU_HVDC",
    "備援電池": "CONCEPT_BBU_HVDC",
    "hvdc": "CONCEPT_BBU_HVDC",
    "無人機": "CONCEPT_DRONE_DEFENSE",
    "軍工": "CONCEPT_DRONE_DEFENSE",
    "國防": "CONCEPT_DRONE_DEFENSE",
    "abf": "CONCEPT_ABF_BT",
    "bt載板": "CONCEPT_ABF_BT",
    "載板": "CONCEPT_ABF_BT",
    "ccl": "CONCEPT_CCL",
    "銅箔基板": "CONCEPT_CCL",
    "ai伺服器": "CONCEPT_AI_SERVER",
    "伺服器": "CONCEPT_AI_SERVER",
    "asic": "CONCEPT_ASIC_IP",
    "矽智財": "CONCEPT_ASIC_IP",
    "hbm": "CONCEPT_MEMORY_HBM",
    "記憶體": "CONCEPT_MEMORY_HBM",
    "cowos": "CONCEPT_COWOS_FOPLP",
    "先進封裝": "CONCEPT_COWOS_FOPLP",
    "aoi": "CONCEPT_AOI_METROLOGY",
    "太陽能": "CONCEPT_SOLAR_PEROVSKITE",
    "鈣鈦礦": "CONCEPT_SOLAR_PEROVSKITE",
    "儲能": "CONCEPT_STORAGE_SOFC",
    "重電": "CONCEPT_POWER_GRID",
    "電網": "CONCEPT_POWER_GRID",
    "ai眼鏡": "CONCEPT_AI_GLASSES",
    "資安": "CONCEPT_CYBER_AI_AGENT",
    "aec": "CONCEPT_AEC_CONNECTOR",
    "高速銅纜": "CONCEPT_AEC_CONNECTOR",
}


def _norm_oral(q: str) -> str:
    s = str(q or "").strip().lower()
    for a, b in (
        (" ", ""),
        ("　", ""),
        ("-", ""),
        ("_", ""),
        ("／", ""),
        ("/", ""),
        ("與", ""),
        ("和", ""),
        ("的", ""),
    ):
        s = s.replace(a, b)
    return s


def resolve_concept_theme(db_path: str, query: str) -> Optional[Dict[str, Any]]:
    """口語族群名／CONCEPT 代碼 → 命中的 CONCEPT 看板。純數字代號回 None（走個股能不能留）。"""
    raw = str(query or "").strip()
    if not raw or not db_path:
        return None
    # 台股代號／興櫃：不准當主題名
    compact = raw.replace(" ", "")
    if compact.isdigit() and 3 <= len(compact) <= 6:
        return None
    if len(compact) <= 6 and compact.upper().isalnum() and any(ch.isdigit() for ch in compact):
        # 如 00631L ETF／7717 已在上面；其餘含數字短碼偏個股
        if sum(ch.isdigit() for ch in compact) >= 3:
            return None

    try:
        from theme_concepts import CONCEPTS, ensure_concept_tags
        from theme_taxonomy import TAG_CONCEPT, _connect
    except Exception:
        return None

    ensure_concept_tags(db_path)
    qn = _norm_oral(raw)
    code_hit = ""
    alias = _CONCEPT_ORAL_ALIASES.get(qn) or _CONCEPT_ORAL_ALIASES.get(
        _norm_oral(raw.replace("AI", "ai").replace("Ai", "ai"))
    )
    if alias:
        code_hit = alias
    else:
        # CONCEPT_SPACE_AI 直打
        up = raw.upper().replace(" ", "").replace("-", "_")
        if up.startswith("CONCEPT_"):
            code_hit = up
        else:
            for c in CONCEPTS:
                if up == c.code.upper():
                    code_hit = c.code
                    break

    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT tag_id, concept_code, sub_sector AS concept_name
              FROM taxonomy_tags
             WHERE tag_type=? AND concept_code IS NOT NULL AND concept_code != ''
            """,
            (TAG_CONCEPT,),
        ).fetchall()
        catalog = [
            {
                "tag_id": int(r["tag_id"]),
                "concept_code": str(r["concept_code"] or ""),
                "concept_name": str(r["concept_name"] or ""),
            }
            for r in rows
            if r["concept_code"]
        ]
    finally:
        conn.close()
    if not catalog:
        return None

    if code_hit:
        for row in catalog:
            if row["concept_code"] == code_hit:
                return row

    # 模糊：名稱／代碼子字串（較長優先，避免「AI」亂撞）
    scored: List[Tuple[int, Dict[str, Any]]] = []
    for row in catalog:
        code = row["concept_code"]
        name = row["concept_name"]
        cn = _norm_oral(name)
        cc = _norm_oral(code.replace("CONCEPT_", ""))
        score = 0
        if qn and (qn == cn or qn == cc):
            score = 100
        elif qn and len(qn) >= 2 and (qn in cn or cn in qn):
            score = 80 + min(len(qn), 10)
        elif qn and len(qn) >= 3 and (qn in cc or cc in qn):
            score = 70 + min(len(qn), 10)
        else:
            # 口語別名子字串反查
            for oral, code_a in _CONCEPT_ORAL_ALIASES.items():
                if oral in qn or qn in oral:
                    if code_a == code:
                        score = max(score, 60 + min(len(oral), 10))
        if score:
            scored.append((score, row))
    if not scored:
        return None
    scored.sort(key=lambda x: (-x[0], x[1]["concept_code"]))
    return scored[0][1]


def concepts_for_stock(db_path: str, sid: str) -> List[Dict[str, Any]]:
    """個股 → 所屬 CONCEPT_*（僅 A/B；is_primary DESC、純度 A 優先）。"""
    stock_id = str(sid or "").strip()
    if not db_path or not stock_id:
        return []
    try:
        from theme_concepts import ensure_concept_tags
        from theme_taxonomy import TAG_CONCEPT, _connect
    except Exception:
        return []

    ensure_concept_tags(db_path)
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT t.concept_code, t.sub_sector AS concept_name,
                   m.purity_grade, m.is_primary
              FROM stock_tag_mapping m
              JOIN taxonomy_tags t ON t.tag_id = m.tag_id
             WHERE m.stock_id = ?
               AND t.tag_type = ?
               AND t.concept_code IS NOT NULL AND t.concept_code != ''
               AND m.purity_grade IN ('A', 'B')
             ORDER BY m.is_primary DESC,
                      CASE m.purity_grade WHEN 'A' THEN 0 ELSE 1 END,
                      t.concept_code
            """,
            (stock_id, TAG_CONCEPT),
        ).fetchall()
        out: List[Dict[str, Any]] = []
        seen = set()
        for r in rows:
            code = str(r["concept_code"] or "").strip()
            if not code or code in seen:
                continue
            seen.add(code)
            out.append(
                {
                    "concept_code": code,
                    "concept_name": str(r["concept_name"] or ""),
                    "purity_grade": str(r["purity_grade"] or "").upper(),
                    "is_primary": int(r["is_primary"] or 0),
                }
            )
        return out
    finally:
        conn.close()


def concept_members_with_meta(db_path: str, concept_code: str) -> List[Dict[str, Any]]:
    """CONCEPT 下純度 A/B 成員＋股本／收盤／市值。"""
    code = str(concept_code or "").strip()
    if not db_path or not code:
        return []
    try:
        from theme_concepts import ensure_concept_tags
        from theme_taxonomy import TAG_CONCEPT, _connect
    except Exception:
        return []

    ensure_concept_tags(db_path)
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT s.stock_id, s.name, s.market, m.purity_grade,
                   s.capital_twd, s.latest_close, s.market_cap_billion, m.rationale
              FROM stock_tag_mapping m
              JOIN taxonomy_tags t ON t.tag_id = m.tag_id
              JOIN stocks s ON s.stock_id = m.stock_id
             WHERE t.tag_type = ?
               AND t.concept_code = ?
               AND m.purity_grade IN ('A', 'B')
             ORDER BY CASE m.purity_grade WHEN 'A' THEN 0 ELSE 1 END,
                      CASE WHEN s.capital_twd IS NULL THEN 1 ELSE 0 END,
                      s.capital_twd ASC, s.stock_id
            """,
            (TAG_CONCEPT, code),
        ).fetchall()
        out: List[Dict[str, Any]] = []
        seen = set()
        for r in rows:
            sid = str(r["stock_id"] or "").strip()
            if not sid or sid in seen:
                continue
            seen.add(sid)
            out.append(
                {
                    "stock_id": sid,
                    "name": str(r["name"] or ""),
                    "market": str(r["market"] or ""),
                    "purity_grade": str(r["purity_grade"] or "").upper(),
                    "capital_twd": r["capital_twd"],
                    "latest_close": r["latest_close"],
                    "market_cap_billion": r["market_cap_billion"],
                    "rationale": str(r["rationale"] or ""),
                }
            )
        return out
    finally:
        conn.close()


_INTERSECTION_SKIP_CONCEPTS = frozenset({"CONCEPT_DEFENSIVE_TRAD"})


def intersection_concepts_for_stocks(
    db_path: str, sids: Sequence[str]
) -> List[Dict[str, Any]]:
    """2～4 檔個股 → 共同 CONCEPT_* 交集（命中檔數／純度排序）。"""
    ids = []
    seen = set()
    for s in list(sids or [])[:4]:
        sid = str(s or "").strip()
        if not sid or sid in seen:
            continue
        seen.add(sid)
        ids.append(sid)
    if len(ids) < 2 or not db_path:
        return []
    buckets: Dict[str, Dict[str, Any]] = {}
    for sid in ids:
        for c in concepts_for_stock(db_path, sid):
            code = str(c.get("concept_code") or "")
            if not code:
                continue
            row = buckets.setdefault(
                code,
                {
                    "concept_code": code,
                    "concept_name": str(c.get("concept_name") or ""),
                    "hit_n": 0,
                    "a_n": 0,
                    "sids": [],
                },
            )
            row["hit_n"] += 1
            row["sids"].append(sid)
            if str(c.get("purity_grade") or "").upper() == "A":
                row["a_n"] += 1
            if not row.get("concept_name"):
                row["concept_name"] = str(c.get("concept_name") or "")
    need = len(ids)
    # 只認全數命中；部分重疊或大雜燴籃子會硬湊出無關主題
    out = [
        v
        for v in buckets.values()
        if int(v.get("hit_n") or 0) >= need
        and v.get("concept_code") not in _INTERSECTION_SKIP_CONCEPTS
    ]
    out.sort(
        key=lambda x: (-int(x.get("hit_n") or 0), -int(x.get("a_n") or 0), x.get("concept_code") or "")
    )
    return out
