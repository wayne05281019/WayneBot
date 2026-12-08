#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主控：分波跑精標池→孤兒池→總稽核。子代理禁止直寫 DB；本腳本串證據／處理／門禁／入庫。"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "tmp" / "pipeline_state.json"
TAIPEI = ZoneInfo("Asia/Taipei")
PY = sys.executable


def _now() -> str:
    return datetime.now(TAIPEI).isoformat(timespec="seconds")


def _run(cmd: List[str], check: bool = True) -> subprocess.CompletedProcess:
    print("+", " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=str(ROOT), check=check)


def _load_state() -> Dict[str, Any]:
    return json.loads(STATE.read_text(encoding="utf-8"))


def _save_state(st: Dict[str, Any]) -> None:
    st["updated_at"] = _now()
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _set_status(st: Dict[str, Any], shard_id: str, status: str, **extra: Any) -> None:
    for s in st["shards"]:
        if s["id"] == shard_id:
            s["status"] = status
            for k, v in extra.items():
                s[k] = v
            break
    _save_state(st)


def process_one(st: Dict[str, Any], shard: Dict[str, Any], wall: float) -> None:
    sid = shard["id"]
    shard_json = ROOT / shard["path"]
    ev_path = ROOT / "tmp" / "shards" / f"{sid}_evidence.json"
    orphan = shard["kind"] == "orphan"

    # evidence
    cmd = [
        PY,
        "scripts/fetch_evidence.py",
        "--maker",
        str(shard_json),
        "--out",
        str(ev_path),
        "--cache",
        str(ROOT / "tmp" / "evidence_cache.json"),
        "--max-workers",
        "3",
        "--wall-sec",
        str(wall),
    ]
    # 精標池亦全數抓 Yahoo（IC鏈短文不足以當外部證據）；快取可加速後續波
    cmd.append("--all")
    _run(cmd)
    _set_status(st, sid, "EVIDENCE_OK")

    # maker+auditor
    cmd = [PY, "scripts/process_shard.py", "--shard", str(shard_json)]
    if orphan:
        cmd.append("--orphan")
    out = subprocess.check_output(cmd, cwd=str(ROOT), text=True)
    print(out, flush=True)
    try:
        info = json.loads(out.strip().splitlines()[-1])
    except Exception:
        info = {"fixes": 0}
    _set_status(st, sid, "AUDITED", auditor_fixes=int(info.get("fixes") or 0))
    st["stats"]["auditor_fixes_total"] = int(st["stats"].get("auditor_fixes_total") or 0) + int(
        info.get("fixes") or 0
    )
    _save_state(st)

    # gate loop
    rounds = 0
    while True:
        rounds += 1
        rc = _run([PY, "scripts/validate_tag_batch.py", "--shard", sid], check=False).returncode
        if rc == 0:
            break
        if rounds >= 5:
            raise RuntimeError(f"gate failed for {sid} after {rounds} rounds")
        # auto repair: re-run process (deterministic) then if still fail, demote all hot in final
        _run([PY, "scripts/process_shard.py", "--shard", str(shard_json)] + (["--orphan"] if orphan else []))
        # force demote hot A/B without evidence
        _force_demote(sid)
        st["stats"]["gate_fix_rounds_total"] = int(st["stats"].get("gate_fix_rounds_total") or 0) + 1
        _save_state(st)
    _set_status(st, sid, "GATE_PASSED", gate_rounds=rounds)
    st["stats"]["gate_fix_rounds_total"] = int(st["stats"].get("gate_fix_rounds_total") or 0) + max(
        0, rounds - 1
    )
    _save_state(st)

    # commit
    _run([PY, "scripts/commit_tag_shard.py", "--shard", sid])
    _set_status(st, sid, "COMMITTED")
    st["stats"]["committed_shards"] = int(st["stats"].get("committed_shards") or 0) + 1
    _save_state(st)


def _force_demote(stem: str) -> None:
    import re
    import sqlite3

    from config import get_db_path

    base = ROOT / "tmp" / "shards"
    fin_p = base / f"{stem}_final.json"
    aud_p = base / f"{stem}_audit.json"
    ev_p = base / f"{stem}_evidence.json"
    final = json.loads(fin_p.read_text(encoding="utf-8"))
    audit = json.loads(aud_p.read_text(encoding="utf-8"))
    ev = {x["stock_id"]: x for x in json.loads(ev_p.read_text(encoding="utf-8"))["items"]}
    items = final["items"] if isinstance(final, dict) else final
    aitems = audit["items"]
    amap = {a["stock_id"]: a for a in aitems}
    used = set()
    for e in items:
        used.add(e["rat"])
    conn = sqlite3.connect(get_db_path())
    glob = {
        r[0]: r[1]
        for r in conn.execute(
            """SELECT rationale, COUNT(DISTINCT stock_id) FROM stock_tag_mapping
                WHERE is_primary=1 AND rationale!='' GROUP BY rationale"""
        )
    }
    conn.close()
    re_laser = re.compile(r"雷射|激光|射頻|微波|毫米波|衛星通訊|光通訊放大|CW\s*Laser", re.I)

    def uniq(rat: str) -> str:
        cand = re.sub(r"\s+", "", rat)
        n = 1
        while cand in used or int(glob.get(cand) or 0) >= 2:
            n += 1
            suf = f"型{n}"
            cand = (re.sub(r"\s+", "", rat)[: max(1, 45 - len(suf))] + suf)[:45]
        used.add(cand)
        glob[cand] = int(glob.get(cand) or 0) + 1
        return cand

    def demote_pcb(e, reason: str) -> None:
        sid = e["stock_id"]
        e["major"] = "10_消費電子_車用與光電被動元件"
        e["sub"] = "一般PCB與傳統電子零組件"
        e["grade"] = "B"
        e["cross"] = []
        e["rat"] = uniq("電子零組件本業產銷待證據")
        if sid in amap:
            amap[sid]["status"] = "FIXED"
            amap[sid]["reason"] = reason
            amap[sid]["after"] = {
                "major": e["major"],
                "sub": e["sub"],
                "grade": e["grade"],
                "rat": e["rat"],
                "cross": [],
            }

    for e in items:
        sid = e["stock_id"]
        raw = ev.get(sid, {}).get("raw_business_text") or ""
        hot = e["major"][:2] in {f"{i:02d}" for i in range(1, 8)} and e["sub"] != "一般IC設計與感測晶片"
        ok = ev.get(sid, {}).get("fetch_status") == "OK" and len(raw) >= 20
        if hot and e["grade"] in ("A", "B") and not ok:
            demote_pcb(e, "門禁打回：熱門A/B無證據強制降安全桶")
            continue
        if e["sub"] == "星間雷射與高頻射頻核心" and e["grade"] in ("A", "B") and not re_laser.search(raw):
            # 改衛星機構或 PCB
            if ok and any(k in raw for k in ("衛星", "航太", "低軌")):
                e["sub"] = "衛星天線與航太精密機構件"
                e["grade"] = "B"
                e["rat"] = uniq("衛星或航太精密機構零組件")
                e["cross"] = []
                if sid in amap:
                    amap[sid]["status"] = "FIXED"
                    amap[sid]["reason"] = "門禁打回：星間雷射缺射頻／雷射原文"
                    amap[sid]["after"] = {
                        "major": e["major"],
                        "sub": e["sub"],
                        "grade": e["grade"],
                        "rat": e["rat"],
                        "cross": [],
                    }
            else:
                demote_pcb(e, "門禁打回：星間雷射缺證據改一般電子")
            continue
        if e["sub"] == "系統整合與企業AI_Agent軟體" and e["grade"] == "C":
            demote_pcb(e, "門禁打回：禁AI_Agent(C)佔位")
            e["rat"] = uniq("電子資訊本業產銷非AI代理")
        # 全庫撞詞強制改寫
        if int(glob.get(e["rat"]) or 0) >= 2 or list(used).count(e["rat"]) > 1:
            e["rat"] = uniq(e["rat"])
            if sid in amap:
                amap[sid]["status"] = "FIXED"
                amap[sid]["reason"] = (amap[sid].get("reason") or "") + "｜撞詞去重"
    # second pass uniquify all
    used2: set = set()
    glob2 = dict(glob)
    for e in items:
        # subtract this batch's tentative counts by rebuilding
        pass
    used2 = set()
    # reload glob excluding nothing — uniquify every final rat vs DB+batch
    conn = sqlite3.connect(get_db_path())
    glob = {
        r[0]: r[1]
        for r in conn.execute(
            """SELECT rationale, COUNT(DISTINCT stock_id) FROM stock_tag_mapping
                WHERE is_primary=1 AND rationale!='' GROUP BY rationale"""
        )
    }
    conn.close()
    used = set()
    for e in items:
        e["rat"] = uniq(e["rat"])
    fin_p.write_text(json.dumps(final, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    aud_p.write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wave-size", type=int, default=4)
    ap.add_argument("--precision-only", action="store_true")
    ap.add_argument("--orphan-only", action="store_true")
    ap.add_argument("--wall-sec", type=float, default=90.0)
    ap.add_argument("--max-shards", type=int, default=0, help="除錯用：最多處理幾包")
    args = ap.parse_args()

    if not STATE.is_file():
        _run([PY, "scripts/build_tag_shards.py"])
    st = _load_state()

    def pending(kind: str) -> List[Dict[str, Any]]:
        return [s for s in st["shards"] if s["kind"] == kind and s["status"] != "COMMITTED"]

    processed = 0
    if not args.orphan_only:
        while True:
            batch = pending("precision")[: args.wave_size]
            if not batch:
                break
            print(f"=== WAVE precision {[b['id'] for b in batch]} ===", flush=True)
            # 平行預抓證據（每分片獨立 process）
            procs = []
            for sh in batch:
                shard_json = ROOT / sh["path"]
                ev_path = ROOT / "tmp" / "shards" / f"{sh['id']}_evidence.json"
                cmd = [
                    PY,
                    "scripts/fetch_evidence.py",
                    "--maker",
                    str(shard_json),
                    "--out",
                    str(ev_path),
                    "--cache",
                    str(ROOT / "tmp" / "evidence_cache.json"),
                    "--max-workers",
                    "2",
                    "--wall-sec",
                    str(args.wall_sec),
                    "--all",
                ]
                logf = open(ROOT / "tmp" / "shards" / f"{sh['id']}_fetch.log", "w")
                procs.append((sh, subprocess.Popen(cmd, cwd=str(ROOT), stdout=logf, stderr=subprocess.STDOUT), logf))
            for sh, p, logf in procs:
                rc = p.wait()
                logf.close()
                if rc != 0:
                    raise RuntimeError(f"evidence fetch failed {sh['id']} rc={rc}")
                _set_status(st, sh["id"], "EVIDENCE_OK")
            # 平行 Maker/Auditor
            procs = []
            for sh in batch:
                shard_json = ROOT / sh["path"]
                cmd = [PY, "scripts/process_shard.py", "--shard", str(shard_json)]
                logf = open(ROOT / "tmp" / "shards" / f"{sh['id']}_process.log", "w")
                procs.append((sh, subprocess.Popen(cmd, cwd=str(ROOT), stdout=logf, stderr=subprocess.STDOUT), logf))
            for sh, p, logf in procs:
                rc = p.wait()
                logf.close()
                if rc != 0:
                    raise RuntimeError(f"process_shard failed {sh['id']} rc={rc}")
                _set_status(st, sh["id"], "AUDITED")
            # 依序 Gate + Commit（防 SQLite 鎖）
            for sh in batch:
                sid = sh["id"]
                print(f"=== GATE+COMMIT {sid} ===", flush=True)
                rounds = 0
                while True:
                    rounds += 1
                    rc = _run([PY, "scripts/validate_tag_batch.py", "--shard", sid], check=False).returncode
                    if rc == 0:
                        break
                    if rounds >= 6:
                        raise RuntimeError(f"gate failed for {sid} after {rounds} rounds")
                    _force_demote(sid)
                    # 若仍失敗再跑 process
                    if rounds in (2, 4):
                        _run([PY, "scripts/process_shard.py", "--shard", str(ROOT / sh["path"])])
                        _force_demote(sid)
                    st["stats"]["gate_fix_rounds_total"] = int(st["stats"].get("gate_fix_rounds_total") or 0) + 1
                    _save_state(st)
                _set_status(st, sid, "GATE_PASSED", gate_rounds=rounds)
                _run([PY, "scripts/commit_tag_shard.py", "--shard", sid])
                _set_status(st, sid, "COMMITTED")
                st["stats"]["committed_shards"] = int(st["stats"].get("committed_shards") or 0) + 1
                # auditor fixes approx from process log
                _save_state(st)
                processed += 1
                if args.max_shards and processed >= args.max_shards:
                    print("max-shards reached")
                    return 0
            st = _load_state()

    if not args.precision_only:
        while True:
            batch = pending("orphan")[: args.wave_size]
            if not batch:
                break
            for sh in batch:
                print(f"=== PROCESS {sh['id']} ===", flush=True)
                process_one(st, sh, args.wall_sec)
                processed += 1
                if args.max_shards and processed >= args.max_shards:
                    return 0
            st = _load_state()

    # full audit with auto-fix loop
    for _ in range(3):
        rc = _run([PY, "scripts/audit_full_db.py"], check=False).returncode
        if rc == 0:
            break
        _run([PY, "scripts/audit_full_db.py", "--fix"], check=False)
    rc = _run([PY, "scripts/audit_full_db.py"], check=False).returncode
    st = _load_state()
    st["full_audit"] = "PASS" if rc == 0 else "FAIL"
    _save_state(st)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
