#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""掃櫃買產業價值鏈資訊平台（ic.tpex.org.tw）官方產業鏈頁 → 寫入 stocks.business_summary。

只抓首頁列出的產業鏈總頁（約 30~40 頁），不逐檔爬 MOPS、不預設爬 2382 個股頁。
若 stocks.business_summary 已有實質營業文字，採附加保留，不清空覆蓋。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import get_db_path
from theme_taxonomy import (
    NEEDS_WEB_CHECK,
    ensure_theme_taxonomy_tables,
    _connect,
    _now_iso,
)

BASE = "https://ic.tpex.org.tw"
HOME = f"{BASE}/"
HEADERS = {
    "User-Agent": "WayneBot-ic-chains/1.0",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Encoding": "gzip, deflate",
}


def _get(url: str, timeout: float = 10.0) -> BeautifulSoup:
    r = requests.get(url, headers=HEADERS, timeout=timeout)
    r.raise_for_status()
    r.encoding = r.apparent_encoding or "utf-8"
    return BeautifulSoup(r.text, "lxml")


def list_chains(timeout: float = 10.0) -> List[Tuple[str, str]]:
    soup = _get(HOME, timeout=timeout)
    out: List[Tuple[str, str]] = []
    seen = set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "introduce.php?ic=" not in href:
            continue
        m = re.search(r"ic=([A-Za-z0-9_]+)", href)
        if not m:
            continue
        ic = m.group(1)
        name = re.sub(r"\s+", "", a.get_text(strip=True) or "")
        if not name or ic in seen:
            continue
        seen.add(ic)
        out.append((ic, name))
    return out


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", str(s or "").strip())


def parse_introduce(ic: str, chain_name: str, timeout: float = 10.0) -> Dict[str, Set[str]]:
    """回傳 stock_id -> set(路徑字串)。"""
    soup = _get(f"{BASE}/introduce.php?ic={ic}", timeout=timeout)
    stream_of: Dict[str, str] = {}
    for chain in soup.select("div.chain"):
        raw = chain.get_text(" ", strip=True)
        if raw.startswith("上游"):
            stream = "上游"
        elif raw.startswith("中游"):
            stream = "中游"
        elif raw.startswith("下游"):
            stream = "下游"
        else:
            stream = ""
        for panel in chain.select("div.company-chain-panel[id^=ic_link_]"):
            code = panel["id"].replace("ic_link_", "")
            stream_of[code] = stream

    paths: Dict[str, Set[str]] = defaultdict(set)
    for panel in soup.select("div.company-chain-panel[id^=ic_link_]"):
        node_code = panel["id"].replace("ic_link_", "")
        node_name = _norm(panel.get_text(" ", strip=True))
        stream = stream_of.get(node_code, "")
        clist = soup.find(id=f"companyList_{node_code}")
        if not clist:
            continue

        def add(sid: str, extra: str = "") -> None:
            bits = [chain_name]
            if stream:
                bits.append(stream)
            if node_name:
                bits.append(node_name)
            if extra:
                bits.append(extra)
            paths[sid].add(">".join(bits))

        for a in clist.select('a[href*="stk_code="]'):
            m = re.search(r"stk_code=(\d{4,6})", a.get("href") or "")
            if m:
                add(m.group(1))

        for hov in clist.select(".subchain-hover[id^=sc_link_]"):
            sub_code = hov["id"].replace("sc_link_", "")
            sub_name = _norm(hov.get_text(" ", strip=True))
            sub_name = re.sub(r"►", "", sub_name)
            sub_name = re.sub(r"\(\d+家\)", "", sub_name)
            tab = soup.find(id=f"sc_company_{sub_code}")
            if not tab:
                continue
            for a in tab.select('a[href*="stk_code="]'):
                m = re.search(r"stk_code=(\d{4,6})", a.get("href") or "")
                if m:
                    add(m.group(1), sub_name)
    return paths


def _is_real_summary(text: Optional[str]) -> bool:
    s = str(text or "").strip()
    if not s or s == NEEDS_WEB_CHECK:
        return False
    if s.startswith("IC鏈:"):
        return False
    return True


def merge_summary(old: Optional[str], chain_blob: str) -> str:
    """已有實質營業文字 → 附加 IC鏈；僅鏈資訊或空 → 寫入／合併鏈。"""
    chain_blob = str(chain_blob or "").strip()
    old_s = str(old or "").strip()
    if not chain_blob:
        return old_s
    marker = "IC鏈:"
    if _is_real_summary(old_s):
        if marker in old_s:
            # 併入既有 IC鏈 段
            pre, _, post = old_s.partition(marker)
            old_paths = {p.strip() for p in post.split("｜") if p.strip()}
            new_paths = {p.strip() for p in chain_blob.split("｜") if p.strip()}
            merged = "｜".join(sorted(old_paths | new_paths))
            return f"{pre.rstrip(' ｜;；')} {marker}{merged}".strip()
        return f"{old_s}｜{marker}{chain_blob}"
    # 舊的是空／NEEDS／純鏈
    if old_s.startswith(marker):
        old_paths = {p.strip() for p in old_s[len(marker) :].split("｜") if p.strip()}
        new_paths = {p.strip() for p in chain_blob.split("｜") if p.strip()}
        return marker + "｜".join(sorted(old_paths | new_paths))
    return marker + chain_blob


def upsert_chain_summaries(db_path: str, stock_paths: Dict[str, Set[str]]) -> Dict[str, int]:
    ensure_theme_taxonomy_tables(db_path)
    stats = {"touched": 0, "inserted": 0, "appended": 0, "skipped_missing_stock": 0}
    conn = _connect(db_path)
    try:
        for sid, paths in stock_paths.items():
            blob = "｜".join(sorted(paths))
            row = conn.execute(
                "SELECT business_summary FROM stocks WHERE stock_id=?", (sid,)
            ).fetchone()
            if not row:
                stats["skipped_missing_stock"] += 1
                continue
            old = row["business_summary"] if hasattr(row, "keys") else row[0]
            was_real = _is_real_summary(old)
            new = merge_summary(old, blob)
            if new == str(old or "").strip():
                continue
            conn.execute(
                "UPDATE stocks SET business_summary=?, updated_at=? WHERE stock_id=?",
                (new, _now_iso(), sid),
            )
            stats["touched"] += 1
            if was_real:
                stats["appended"] += 1
            else:
                stats["inserted"] += 1
        conn.commit()
    finally:
        conn.close()
    return stats


def coverage(db_path: str) -> Dict[str, int]:
    conn = _connect(db_path)
    try:
        n = conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0]
        real = conn.execute(
            """
            SELECT COUNT(*) FROM stocks
             WHERE business_summary IS NOT NULL
               AND TRIM(business_summary)!=''
               AND business_summary!=?
               AND business_summary NOT LIKE 'IC鏈:%'
            """,
            (NEEDS_WEB_CHECK,),
        ).fetchone()[0]
        any_text = conn.execute(
            """
            SELECT COUNT(*) FROM stocks
             WHERE business_summary IS NOT NULL
               AND TRIM(business_summary)!=''
               AND business_summary!=?
            """,
            (NEEDS_WEB_CHECK,),
        ).fetchone()[0]
        ic_only = conn.execute(
            """
            SELECT COUNT(*) FROM stocks
             WHERE business_summary LIKE 'IC鏈:%'
            """
        ).fetchone()[0]
        return {
            "stocks_n": n,
            "with_any_text": any_text,
            "with_real_biz_text": real,
            "ic_chain_only": ic_only,
        }
    finally:
        conn.close()


def fetch_company_basic_biz(stk: str, timeout: float = 10.0) -> Optional[str]:
    """僅必要時補抓個股頁主要經營業務（禁止 MOPS）。"""
    soup = _get(f"{BASE}/company_basic.php?stk_code={stk}", timeout=timeout)
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        for i, tr in enumerate(rows):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
            if "主要經營業務" in cells:
                idx = cells.index("主要經營業務")
                if i + 1 < len(rows):
                    data = [c.get_text(" ", strip=True) for c in rows[i + 1].find_all(["th", "td"])]
                    if idx < len(data):
                        val = data[idx].strip()
                        return val or None
    return None


def sync_all(
    db_path: str,
    *,
    sleep_s: float = 0.3,
    timeout: float = 10.0,
) -> Dict:
    chains = list_chains(timeout=timeout)
    all_paths: Dict[str, Set[str]] = defaultdict(set)
    errors: List[Dict[str, str]] = []
    for i, (ic, name) in enumerate(chains):
        try:
            part = parse_introduce(ic, name, timeout=timeout)
            for sid, ps in part.items():
                all_paths[sid].update(ps)
        except Exception as e:
            errors.append({"ic": ic, "name": name, "error": str(e)[:160]})
        if sleep_s > 0 and i + 1 < len(chains):
            time.sleep(sleep_s)
    write = upsert_chain_summaries(db_path, all_paths)
    return {
        "chains_n": len(chains),
        "chains": [{"ic": ic, "name": name} for ic, name in chains],
        "stocks_on_chains": len(all_paths),
        "write": write,
        "errors": errors,
        "coverage": coverage(db_path),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Sync ic.tpex.org.tw industry chains")
    ap.add_argument("--db", default="")
    ap.add_argument("--sleep", type=float, default=0.3)
    ap.add_argument("--timeout", type=float, default=10.0)
    ap.add_argument("--list-only", action="store_true")
    args = ap.parse_args()
    db = args.db.strip() or get_db_path()
    if args.list_only:
        print(json.dumps({"chains": list_chains()}, ensure_ascii=False, indent=2))
        return 0
    out = sync_all(db, sleep_s=args.sleep, timeout=args.timeout)
    # trim chain list in stdout
    slim = dict(out)
    slim["chains"] = [c["ic"] + ":" + c["name"] for c in out["chains"]]
    print(json.dumps(slim, ensure_ascii=False, indent=2))
    return 0 if not out.get("errors") else 1


if __name__ == "__main__":
    raise SystemExit(main())
