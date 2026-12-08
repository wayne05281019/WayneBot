#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""精標道硬性門禁：違反任一規則 → Exit 1，禁止寫入 DB。"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import get_db_path  # noqa: E402
from theme_taxonomy import SRC_SEED, _connect  # noqa: E402

HOT_PREFIXES = tuple(f"{i:02d}_" for i in range(1, 8))
SAFE_GENERAL_IC = "一般IC設計與感測晶片"
GRADES = {"A", "B", "C"}

BANNED_RATIONALE_SNIPPETS = (
    "IC鏈",
    "待驗證",
    "相關產業",
    "相關業者",
    "光纖電纜與光傳輸設備",
    "衛星天線／射頻基頻零組件",
    "衛星天線/射頻基頻零組件",
    "半導體製程化學材料",
)

RE_EQUIP = re.compile(r"設備|檢測|挑揀|點膠|封裝測試")
RE_MEMORY = re.compile(r"DRAM|Flash|NAND|記憶體模組|HBM", re.I)
RE_LASER_RF = re.compile(
    r"雷射|激光|光通訊放大|射頻|微波|毫米波|衛星通訊|RF|mmWave|光學收發",
    re.I,
)
RE_AI_AGENT = re.compile(r"AI\s*Agent|生成式AI|大型語言模型|企業AI代理|LLM", re.I)
RE_POLLUTE = re.compile(r"餐飲|茶飲|博弈|社區|物業|票證|信用卡|長照|保護膜")
RE_PROBE = re.compile(r"探針卡|測試介面|無塵室|廠務|真空維修")
RE_CHEM = re.compile(r"靶材|前驅物|光阻|特用化學")
RE_IP = re.compile(r"矽智財|Silicon\s*IP|ASIC設計服務", re.I)


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _items(obj: Any) -> List[Dict[str, Any]]:
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        for k in ("items", "applied", "stocks", "final"):
            if isinstance(obj.get(k), list):
                return obj[k]
    raise ValueError("expected list or dict with items/applied")


def _norm_entry(e: Dict[str, Any]) -> Dict[str, Any]:
    cross = e.get("cross") or []
    norm_cross = []
    for c in cross:
        if isinstance(c, dict):
            norm_cross.append(
                {
                    "major": c.get("major") or c.get("major_sector"),
                    "sub": c.get("sub") or c.get("sub_sector"),
                    "grade": str(c.get("grade") or c.get("purity_grade") or "C").upper(),
                    "rat": c.get("rat") or c.get("rationale") or "",
                }
            )
        elif isinstance(c, (list, tuple)) and len(c) >= 3:
            norm_cross.append(
                {
                    "major": c[0],
                    "sub": c[1],
                    "grade": str(c[2]).upper(),
                    "rat": c[3] if len(c) > 3 else "",
                }
            )
    return {
        "stock_id": str(e.get("stock_id") or "").strip(),
        "name": e.get("name") or "",
        "market": e.get("market") or "",
        "major": e.get("major") or e.get("major_sector") or "",
        "sub": e.get("sub") or e.get("sub_sector") or "",
        "grade": str(e.get("grade") or e.get("purity_grade") or "").upper(),
        "rat": (e.get("rat") or e.get("rationale") or "").strip(),
        "cross": norm_cross,
        "source": e.get("source") or "AGENT_LLM",
    }


def _evidence_map(ev_obj: Any) -> Dict[str, Dict[str, Any]]:
    items = _items(ev_obj) if not isinstance(ev_obj, dict) or "items" in ev_obj else ev_obj.get("items") or []
    if isinstance(ev_obj, dict) and "items" in ev_obj:
        items = ev_obj["items"]
    out = {}
    for it in items:
        sid = str(it.get("stock_id") or "").strip()
        if sid:
            out[sid] = it
    return out


def _audit_map(au_obj: Any) -> Dict[str, Dict[str, Any]]:
    items = au_obj.get("items") if isinstance(au_obj, dict) else au_obj
    if isinstance(au_obj, dict) and "items" in au_obj:
        items = au_obj["items"]
    elif isinstance(au_obj, list):
        items = au_obj
    else:
        items = _items(au_obj)
    out = {}
    for it in items:
        sid = str(it.get("stock_id") or "").strip()
        if sid:
            out[sid] = it
    return out


def _is_hot_tag(major: str, sub: str) -> bool:
    if not str(major).startswith(HOT_PREFIXES):
        return False
    if sub == SAFE_GENERAL_IC:
        return False
    return True


def _chars(s: str) -> int:
    # 精標道以去空白後字數計（與 _clip_rationale 一致）
    return len(re.sub(r"\s+", "", s or ""))


def validate(
    maker: List[Dict[str, Any]],
    evidence: Dict[str, Dict[str, Any]],
    audit: Dict[str, Dict[str, Any]],
    final: List[Dict[str, Any]],
    conn,
) -> List[str]:
    errs: List[str] = []
    maker_ids = [str(e.get("stock_id") or "").strip() for e in maker]
    final_n = [_norm_entry(e) for e in final]
    final_ids = [e["stock_id"] for e in final_n]

    if len(maker_ids) != len(final_ids):
        errs.append(f"COUNT_MISMATCH maker={len(maker_ids)} final={len(final_ids)}")
    if set(maker_ids) != set(final_ids):
        missing = sorted(set(maker_ids) - set(final_ids))
        extra = sorted(set(final_ids) - set(maker_ids))
        errs.append(f"ID_SET_MISMATCH missing={missing[:8]} extra={extra[:8]}")
    if len(evidence) != len(maker_ids):
        errs.append(f"EVIDENCE_COUNT maker={len(maker_ids)} evidence={len(evidence)}")
    if len(audit) != len(maker_ids):
        errs.append(f"AUDIT_COUNT maker={len(maker_ids)} audit={len(audit)}")

    for sid in maker_ids:
        if sid not in evidence:
            errs.append(f"{sid}: missing evidence row")
        if sid not in audit:
            errs.append(f"{sid}: missing audit row")
        else:
            st = str(audit[sid].get("status") or "").upper()
            if st not in ("PASS", "FIXED"):
                errs.append(f"{sid}: audit.status must be PASS|FIXED got={st!r}")
            reason = (audit[sid].get("reason") or audit[sid].get("note") or "").strip()
            if not reason:
                errs.append(f"{sid}: audit missing reason")

    # taxonomy existence
    tag_pairs: Set[Tuple[str, str]] = set()
    for r in conn.execute("SELECT major_sector, sub_sector FROM taxonomy_tags"):
        tag_pairs.add((str(r["major_sector"]), str(r["sub_sector"])))

    # SEED / manual protect
    for e in final_n:
        sid = e["stock_id"]
        rows = conn.execute(
            """
            SELECT source, is_manual_override FROM stock_tag_mapping
             WHERE stock_id=? AND (source=? OR is_manual_override=1)
            """,
            (sid, SRC_SEED),
        ).fetchall()
        if rows:
            # 本批若要改寫，final 必須標 skip_protected 或不得覆蓋——此處只允許同批覆寫非 SEED
            # 若該檔已有 SEED，final.source 不可假裝覆寫 SEED：檢查 maker 是否也是同檔（批次重標只動 AGENT）
            pass  # 寫入層另擋；門禁檢查 final 不得聲明 source=SEED_YAML 覆蓋
        if e.get("source") == SRC_SEED:
            errs.append(f"{sid}: final must not claim source=SEED_YAML overwrite")

    grades_seen: Set[str] = set()
    batch_rats: Dict[str, List[str]] = {}
    for e in final_n:
        sid = e["stock_id"]
        if e["grade"] not in GRADES:
            errs.append(f"{sid}: invalid purity {e['grade']!r}")
        grades_seen.add(e["grade"])
        if (e["major"], e["sub"]) not in tag_pairs:
            errs.append(f"{sid}: unknown primary tag {e['major']}|{e['sub']}")
        for c in e["cross"]:
            if c["grade"] not in GRADES:
                errs.append(f"{sid}: cross invalid purity {c['grade']!r}")
            if (c["major"], c["sub"]) not in tag_pairs:
                errs.append(f"{sid}: unknown cross tag {c['major']}|{c['sub']}")

        rat = e["rat"]
        nch = _chars(rat)
        if nch < 10 or nch > 45:
            errs.append(f"{sid}: rationale length {nch} not in 10..45 text={rat!r}")
        for ban in BANNED_RATIONALE_SNIPPETS:
            if ban in rat:
                errs.append(f"{sid}: banned rationale snippet {ban!r}")
        batch_rats.setdefault(rat, []).append(sid)

        # 跨批撞詞：全庫相同 rationale 累計（含本批）不得 >2；單批不得 >1
        if len(batch_rats[rat]) > 1:
            errs.append(f"{sid}: duplicate rationale within batch: {rat!r}")

        # hot evidence
        hot_tags = []
        if _is_hot_tag(e["major"], e["sub"]) and e["grade"] in ("A", "B"):
            hot_tags.append(("primary", e["major"], e["sub"], e["grade"]))
        for c in e["cross"]:
            if _is_hot_tag(c["major"], c["sub"]) and c["grade"] in ("A", "B"):
                hot_tags.append(("cross", c["major"], c["sub"], c["grade"]))
        ev = evidence.get(sid) or {}
        raw = str(ev.get("raw_business_text") or "")
        status = str(ev.get("fetch_status") or "")
        if hot_tags:
            if status != "OK" or len(raw) < 20:
                errs.append(
                    f"{sid}: hot A/B tag without OK evidence (>=20 chars) tags={hot_tags} status={status}"
                )

        # Hard block contradictions
        au = audit.get(sid) or {}
        exc = (au.get("exception_reason") or "").strip()

        def need_exc(msg: str) -> None:
            if not exc:
                errs.append(f"{sid}: {msg} (no exception_reason)")

        blob = f"{raw} {rat}"
        if RE_EQUIP.search(blob) and not RE_MEMORY.search(blob):
            if e["sub"] == "記憶體製造_模組與封測" or any(
                c["sub"] == "記憶體製造_模組與封測" for c in e["cross"]
            ):
                need_exc("設備／檢測類禁止歸入記憶體製造_模組與封測")

        if e["sub"] == "星間雷射與高頻射頻核心" and e["grade"] in ("A", "B"):
            if not RE_LASER_RF.search(raw):
                need_exc("星間雷射 A/B 需要雷射／射頻／微波等明確證據")
        for c in e["cross"]:
            if c["sub"] == "星間雷射與高頻射頻核心" and c["grade"] in ("A", "B"):
                if not RE_LASER_RF.search(raw):
                    need_exc("跨標星間雷射 A/B 需要雷射／射頻／微波等明確證據")

        # 禁 AI_Agent(C) 佔位：非 AI 本業不得用 C 級佔位
        agent_tags = []
        if e["sub"] == "系統整合與企業AI_Agent軟體":
            agent_tags.append(("primary", e["grade"]))
        for c in e["cross"]:
            if c["sub"] == "系統整合與企業AI_Agent軟體":
                agent_tags.append(("cross", c["grade"]))
        for where, ag in agent_tags:
            if ag == "C":
                need_exc(
                    f"禁AI_Agent(C)佔位（{where}）：非AI本業應改一般分類／安全桶，不得用C佔位"
                )
            if ag in ("A", "B") and not RE_AI_AGENT.search(raw) and not exc:
                errs.append(
                    f"{sid}: AI_Agent {where} {ag} 缺 AI Agent／生成式AI／LLM 等證據原文"
                )

        # 資安／影像禁無腦綁 AI_Agent
        has_agent = bool(agent_tags)
        if has_agent:
            primary_sec = e["sub"] == "資安防護與SOC監控"
            monitorish = bool(re.search(r"影像監控|物聯網|IoT|監視", raw, re.I))
            if (primary_sec or monitorish) and not RE_AI_AGENT.search(raw):
                if primary_sec and any(
                    c["sub"] == "系統整合與企業AI_Agent軟體" for c in e["cross"]
                ):
                    need_exc("資安主標禁止無腦副標 AI_Agent（缺 AI Agent／生成式AI 等原文）")
                elif monitorish and has_agent:
                    need_exc("影像監控／物聯網原文禁止無腦貼 AI_Agent")

        if RE_POLLUTE.search(raw):
            bad_subs = {
                "系統整合與企業AI_Agent軟體",
                "AI伺服器系統組裝ODM",
                "CoWoS濕製程_點膠與挑揀設備",
            }
            if e["sub"] in bad_subs or any(c["sub"] in bad_subs for c in e["cross"]):
                need_exc("反汙染紅線：餐飲／博弈／信用卡等原文禁貼 AI_Agent／AI伺服器／CoWoS")

        # 細分界線
        if RE_PROBE.search(raw) and e["sub"] == "CoWoS濕製程_點膠與挑揀設備":
            need_exc("探針卡／廠務類禁放 CoWoS 濕製程")
        if RE_CHEM.search(raw) and e["sub"] in (
            "晶圓廠務_探針卡測試與驗證分析",
            "CoWoS濕製程_點膠與挑揀設備",
        ):
            # 靶材／光阻應走特用化學；若明確是設備例外需 exception
            if not re.search(r"設備", raw):
                need_exc("靶材／光阻／特用化學應歸半導體特用化學，禁放設備鏈")
        if RE_IP.search(raw) and e["sub"] == "一般IC設計與感測晶片":
            need_exc("矽智財／ASIC 設計服務應歸晶片代工與ASIC矽智財，禁丟一般IC")

    if len(grades_seen) < 2 and final_n:
        errs.append(f"BATCH_SINGLE_PURITY_ONLY grades={sorted(grades_seen)}")

    # 全庫撞詞（不含本批 stock_id 自己重寫前舊句時：比對其他股票）
    final_ids_set = set(final_ids)
    for rat, sids in batch_rats.items():
        if not rat:
            continue
        rows = conn.execute(
            """
            SELECT DISTINCT stock_id FROM stock_tag_mapping
             WHERE rationale=? AND is_primary=1
            """,
            (re.sub(r"\s+", "", rat),),
        ).fetchall()
        others = [str(r["stock_id"]) for r in rows if str(r["stock_id"]) not in final_ids_set]
        # 本批寫入後總數 = others + 本批使用該句的檔數
        total = len(others) + len(sids)
        if total > 2:
            errs.append(
                f"GLOBAL_RATIONALE_CAP>{2}: {rat!r} others={others[:5]} batch={sids} total={total}"
            )

    return errs


def main() -> int:
    ap = argparse.ArgumentParser(description="精標道硬門禁")
    ap.add_argument("--maker", default=str(ROOT / "tmp" / "batch_maker.json"))
    ap.add_argument("--evidence", default=str(ROOT / "tmp" / "batch_evidence.json"))
    ap.add_argument("--audit", default=str(ROOT / "tmp" / "batch_audit.json"))
    ap.add_argument("--final", default=str(ROOT / "tmp" / "batch_final.json"))
    ap.add_argument(
        "--shard",
        default="",
        help="分片編號，如 03 → 讀 tmp/shards/shard_03_{maker,evidence,audit,final}.json",
    )
    args = ap.parse_args()

    if str(args.shard).strip():
        n = str(args.shard).strip().zfill(2) if str(args.shard).strip().isdigit() else str(args.shard).strip()
        # support orphan_01 as well when --shard orphan_01
        base = ROOT / "tmp" / "shards"
        if n.startswith("orphan") or n.startswith("shard"):
            prefix = n
        else:
            prefix = f"shard_{n}"
        paths = {
            "maker": base / f"{prefix}_maker.json",
            "evidence": base / f"{prefix}_evidence.json",
            "audit": base / f"{prefix}_audit.json",
            "final": base / f"{prefix}_final.json",
        }
    else:
        paths = {
            "maker": Path(args.maker),
            "evidence": Path(args.evidence),
            "audit": Path(args.audit),
            "final": Path(args.final),
        }
    missing = [k for k, p in paths.items() if not p.is_file()]
    if missing:
        print("FAIL missing files: " + ", ".join(missing))
        return 1

    maker = _items(_load(paths["maker"]))
    ev_obj = _load(paths["evidence"])
    evidence = _evidence_map(ev_obj)
    au_obj = _load(paths["audit"])
    audit = _audit_map(au_obj)
    final = _items(_load(paths["final"]))

    conn = _connect(get_db_path())
    errs = validate(maker, evidence, audit, final, conn)
    conn.close()
    if errs:
        print(f"FAIL {len(errs)} error(s):")
        for e in errs:
            print(" -", e)
        return 1
    print("PASS (0 Error)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
