#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""精標道外部證據擷取器：Yahoo／MoneyDJ 公開公司簡介（禁 MOPS）。

讀 tmp/batch_maker.json，對高風險股抓主要業務原文，寫 tmp/batch_evidence.json。
高風險＝主／副標落在 01～07，或 7xxx／興櫃且資料庫僅有簡短 IC鏈。
每檔 timeout 6 秒、間隔約 0.4 秒，總牆鐘壓在 25 秒內。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import get_db_path  # noqa: E402
from theme_taxonomy import _connect, NEEDS_WEB_CHECK  # noqa: E402

TAIPEI = ZoneInfo("Asia/Taipei")
HOT_PREFIXES = tuple(f"{i:02d}_" for i in range(1, 8))
UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)
MAX_WALL_SEC = 25.0
PER_TIMEOUT = 6.0
GAP_SEC = 0.4
TARGET_MIN = 15
TARGET_MAX = 25
CACHE_PATH_DEFAULT = ROOT / "tmp" / "evidence_cache.json"


def _now() -> str:
    return datetime.now(TAIPEI).isoformat(timespec="seconds")


def _decode_js_str(raw: str) -> str:
    try:
        return json.loads(f'"{raw}"')
    except Exception:
        return (
            raw.replace("\\u002F", "/")
            .replace("\\/", "/")
            .replace("\\r\\n", "\n")
            .replace("\\n", "\n")
            .replace("\\r", "\n")
        )


def _http_get(url: str, timeout: float = PER_TIMEOUT) -> Tuple[int, str]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "zh-TW,zh;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", "ignore")
        return int(getattr(resp, "status", 200) or 200), body


def _extract_yahoo_business(html: str) -> str:
    m = re.search(r'"business"\s*:\s*"((?:\\.|[^"\\])*)"', html)
    if m:
        return _decode_js_str(m.group(1)).strip()
    m = re.search(
        r"主要經營業務</span></span><div[^>]*>\s*([^<]{6,800})\s*</div>",
        html,
    )
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip()
    return ""


def _extract_moneydj_business(html: str) -> str:
    # MoneyDJ 公司基本資料頁常見「主要經營業務」列
    m = re.search(
        r"主要經營業務</[^>]+>\s*<[^>]+>\s*([^<]{10,800})",
        html,
        re.I,
    )
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip()
    m = re.search(r"主要營業項目[：:\s]*([^<\n]{10,400})", html)
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip()
    return ""


def fetch_one(stock_id: str, market: str) -> Dict[str, Any]:
    sid = str(stock_id).strip()
    suffixes: List[str] = []
    mkt = (market or "").upper()
    if mkt == "TWSE":
        suffixes = [".TW", ".TWO"]
    elif mkt in ("TPEX", "EMERGING"):
        suffixes = [".TWO", ".TW"]
    else:
        suffixes = [".TW", ".TWO"]

    last_err = ""
    for suf in suffixes:
        url = f"https://tw.stock.yahoo.com/quote/{sid}{suf}/profile"
        try:
            code, html = _http_get(url)
            if code >= 400:
                last_err = f"http_{code}"
                continue
            biz = _extract_yahoo_business(html)
            if len(biz) >= 20:
                return {
                    "stock_id": sid,
                    "source_url": url,
                    "fetched_at": _now(),
                    "raw_business_text": biz,
                    "fetch_status": "OK",
                }
            if biz:
                # 太短：記起來，續試其他來源
                last_err = f"short:{biz}"
            else:
                last_err = "no_business_field"
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}:{e}"

    # MoneyDJ fallback（同樣公開簡介，非 MOPS）
    mdj = f"https://www.moneydj.com/z/zc/zca/zca.djhtm?a={sid}"
    try:
        code, html = _http_get(mdj)
        if code < 400:
            biz = _extract_moneydj_business(html)
            if len(biz) >= 20:
                return {
                    "stock_id": sid,
                    "source_url": mdj,
                    "fetched_at": _now(),
                    "raw_business_text": biz,
                    "fetch_status": "OK",
                }
            if biz:
                last_err = f"mdj_short:{biz}"
    except Exception as e:  # noqa: BLE001
        last_err = f"mdj_{type(e).__name__}:{e}"

    # 短文仍留下（供人工／Web Search 補強），但標記 NOT_FOUND
    short = ""
    if last_err.startswith("short:"):
        short = last_err[6:]
    elif last_err.startswith("mdj_short:"):
        short = last_err[10:]
    return {
        "stock_id": sid,
        "source_url": f"https://tw.stock.yahoo.com/quote/{sid}.TW/profile",
        "fetched_at": _now(),
        "raw_business_text": short or "",
        "fetch_status": "NOT_FOUND",
        "error": last_err,
    }


def _db_summary(conn, sid: str) -> Tuple[str, str]:
    row = conn.execute(
        "SELECT market, business_summary FROM stocks WHERE stock_id=?",
        (sid,),
    ).fetchone()
    if not row:
        return "", ""
    return str(row["market"] or ""), str(row["business_summary"] or "")


def _is_short_ic(biz: str) -> bool:
    s = (biz or "").strip()
    if not s or s == NEEDS_WEB_CHECK:
        return True
    if s.startswith("IC鏈") and len(s) < 80:
        return True
    return False


def _tag_hot(entry: Dict[str, Any]) -> bool:
    maj = str(entry.get("major") or entry.get("major_sector") or "")
    if maj.startswith(HOT_PREFIXES):
        return True
    for c in entry.get("cross") or []:
        if isinstance(c, (list, tuple)) and c and str(c[0]).startswith(HOT_PREFIXES):
            return True
        if isinstance(c, dict) and str(c.get("major") or "").startswith(HOT_PREFIXES):
            return True
    return False


def select_targets(maker: List[Dict[str, Any]], conn) -> List[Tuple[str, str]]:
    """回傳 (stock_id, market)，約 15～25 檔。"""
    scored: List[Tuple[int, str, str]] = []
    for e in maker:
        sid = str(e.get("stock_id") or "").strip()
        if not sid:
            continue
        market, biz = _db_summary(conn, sid)
        score = 0
        if _tag_hot(e):
            score += 10
            grade = str(e.get("grade") or e.get("purity_grade") or "B").upper()
            if grade in ("A", "B"):
                score += 5
            sub = str(e.get("sub") or e.get("sub_sector") or "")
            if sub != "一般IC設計與感測晶片":
                score += 3
        if (sid.startswith("7") or market == "EMERGING") and _is_short_ic(biz):
            score += 8
        if score > 0:
            scored.append((score, sid, market or e.get("market") or "EMERGING"))
    scored.sort(key=lambda x: (-x[0], x[1]))
    # 去重保序
    seen: Set[str] = set()
    out: List[Tuple[str, str]] = []
    for _sc, sid, market in scored:
        if sid in seen:
            continue
        seen.add(sid)
        out.append((sid, market))
        if len(out) >= TARGET_MAX:
            break
    if len(out) < TARGET_MIN:
        # 不足時補興櫃 7xxx
        for e in maker:
            sid = str(e.get("stock_id") or "").strip()
            if not sid or sid in seen:
                continue
            market, _biz = _db_summary(conn, sid)
            if sid.startswith("7") or market == "EMERGING":
                seen.add(sid)
                out.append((sid, market or "EMERGING"))
            if len(out) >= TARGET_MIN:
                break
    return out


def _load_cache(path: Path) -> Dict[str, Dict[str, Any]]:
    if not path.is_file():
        return {}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        items = obj.get("items") if isinstance(obj, dict) else obj
        out: Dict[str, Dict[str, Any]] = {}
        for it in items or []:
            sid = str(it.get("stock_id") or "")
            if sid and it.get("fetch_status") == "OK" and len(it.get("raw_business_text") or "") >= 20:
                out[sid] = it
        return out
    except Exception:
        return {}


def _save_cache(path: Path, cache: Dict[str, Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"items": list(cache.values())}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="精標道外部證據擷取")
    ap.add_argument("--maker", default=str(ROOT / "tmp" / "batch_maker.json"))
    ap.add_argument("--out", default=str(ROOT / "tmp" / "batch_evidence.json"))
    ap.add_argument("--stock-ids", default="", help="逗號分隔；指定則略過自動挑選")
    ap.add_argument("--cache", default=str(CACHE_PATH_DEFAULT))
    ap.add_argument("--max-workers", type=int, default=3)
    ap.add_argument("--wall-sec", type=float, default=MAX_WALL_SEC)
    ap.add_argument("--all", action="store_true", help="對 maker 全數抓取（孤兒池）")
    ap.add_argument("--fetch-all-high-risk", action="store_true", help="高風險上限放到 maker 全數")
    args = ap.parse_args()

    maker_path = Path(args.maker)
    if not maker_path.is_file():
        print(f"MISSING maker: {maker_path}", file=sys.stderr)
        return 2
    maker = json.loads(maker_path.read_text(encoding="utf-8"))
    if isinstance(maker, dict) and "applied" in maker:
        maker = maker["applied"]
    if not isinstance(maker, list):
        print("maker must be list", file=sys.stderr)
        return 2

    conn = _connect(get_db_path())
    cache = _load_cache(Path(args.cache))
    if args.stock_ids.strip():
        targets = []
        for sid in args.stock_ids.split(","):
            sid = sid.strip()
            if not sid:
                continue
            market, _ = _db_summary(conn, sid)
            targets.append((sid, market or "EMERGING"))
    elif args.all:
        targets = []
        for e in maker:
            sid = str(e.get("stock_id") or "").strip()
            if not sid:
                continue
            market, _ = _db_summary(conn, sid)
            targets.append((sid, market or e.get("market") or "EMERGING"))
    else:
        targets = select_targets(maker, conn)
        if args.fetch_all_high_risk:
            # expand: all emerging/7xxx in maker
            seen = {t[0] for t in targets}
            for e in maker:
                sid = str(e.get("stock_id") or "").strip()
                market, biz = _db_summary(conn, sid)
                if sid and sid not in seen and (
                    sid.startswith("7") or market == "EMERGING" or _tag_hot(e)
                ):
                    targets.append((sid, market or "EMERGING"))
                    seen.add(sid)

    # skip cached OK
    need = [(sid, m) for sid, m in targets if sid not in cache]
    t0 = time.monotonic()
    wall = float(args.wall_sec)
    results: Dict[str, Dict[str, Any]] = dict(cache)
    workers = max(1, min(3, int(args.max_workers)))

    from concurrent.futures import ThreadPoolExecutor, as_completed

    def _job(pair: Tuple[str, str]) -> Dict[str, Any]:
        sid, market = pair
        time.sleep(GAP_SEC * 0.5)
        return fetch_one(sid, market)

    # chunk to respect wall clock
    i = 0
    while i < len(need) and (time.monotonic() - t0) < wall - 1.0:
        batch = need[i : i + workers]
        i += len(batch)
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(_job, p) for p in batch]
            for fut in as_completed(futs):
                rec = fut.result()
                results[rec["stock_id"]] = rec
                if rec.get("fetch_status") == "OK":
                    cache[rec["stock_id"]] = rec
                print(
                    f"{rec['stock_id']} {rec['fetch_status']} len={len(rec.get('raw_business_text') or '')}",
                    flush=True,
                )
        time.sleep(GAP_SEC)
    for sid, market in need[i:]:
        results[sid] = {
            "stock_id": sid,
            "source_url": "",
            "fetched_at": _now(),
            "raw_business_text": "",
            "fetch_status": "NOT_FOUND",
            "error": "wall_clock_budget",
        }

    _save_cache(Path(args.cache), cache)

    by_id = dict(results)
    for e in maker:
        sid = str(e.get("stock_id") or "").strip()
        if not sid or sid in by_id:
            continue
        market, biz = _db_summary(conn, sid)
        biz = (biz or "").strip()
        if biz and not biz.startswith("IC鏈") and len(biz) >= 20 and biz != NEEDS_WEB_CHECK:
            by_id[sid] = {
                "stock_id": sid,
                "source_url": f"db://stocks.business_summary/{sid}",
                "fetched_at": _now(),
                "raw_business_text": biz,
                "fetch_status": "OK",
                "note": "db_summary_non_ic",
            }
        else:
            by_id[sid] = {
                "stock_id": sid,
                "source_url": "",
                "fetched_at": _now(),
                "raw_business_text": biz if biz and not biz.startswith("IC鏈") else "",
                "fetch_status": "NOT_FOUND",
                "note": "not_in_high_risk_fetch",
            }

    ordered = []
    for e in maker:
        sid = str(e.get("stock_id") or "").strip()
        ordered.append(by_id[sid])

    out = {
        "fetched_at": _now(),
        "high_risk_targets": [t[0] for t in targets],
        "wall_sec": round(time.monotonic() - t0, 2),
        "items": ordered,
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ok_n = sum(1 for r in ordered if r.get("fetch_status") == "OK")
    print(f"wrote {out_path} items={len(ordered)} OK={ok_n} high_risk={len(targets)} wall={out['wall_sec']}s")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
