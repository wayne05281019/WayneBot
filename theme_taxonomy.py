# -*- coding: utf-8 -*-
"""台股全市場多標籤產業鏈（觀察用；非買訊；不改 CMoney 佔比母體）。

三表：stocks / taxonomy_tags / stock_tag_mapping
種子庫 is_manual_override=true 嚴禁自動覆寫。
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

logger = logging.getLogger("WayneBot.ThemeTaxonomy")

TAIPEI = "Asia/Taipei"

MARKET_TWSE = "TWSE"
MARKET_TPEX = "TPEX"
MARKET_EMERGING = "EMERGING"
_MARKETS = (MARKET_TWSE, MARKET_TPEX, MARKET_EMERGING)

# stock_universe.market_type → 本表 market
_UNIVERSE_MARKET = {
    "TW": MARKET_TWSE,
    "TWO": MARKET_TPEX,
    "EM": MARKET_EMERGING,
    "TWSE": MARKET_TWSE,
    "TPEX": MARKET_TPEX,
    "EMERGING": MARKET_EMERGING,
}

PURITY_A = "A"
PURITY_B = "B"
PURITY_C = "C"
_PURITIES = (PURITY_A, PURITY_B, PURITY_C)

TAG_CORE = "CORE_CHAIN"
TAG_CONCEPT = "CONCEPT"

SRC_SEED = "SEED_YAML"
SRC_LLM = "LLM_AUTO"
SRC_MANUAL = "MANUAL"
SRC_HEURISTIC = "HEURISTIC"
SRC_AGENT = "AGENT_LLM"

NEEDS_WEB_CHECK = "NEEDS_WEB_CHECK"

# 防汙染安全桶（非熱門科技鏈主流股優先歸此）
SAFETY_BUCKET_TAGS: Tuple[Tuple[str, str], ...] = (
    ("05_半導體先進封裝_設備與記憶體", "一般IC設計與感測晶片"),
    ("10_消費電子_車用與光電被動元件", "一般PCB與傳統電子零組件"),
    ("09_生技醫療_新藥與醫美醫材", "保健食品與農業生技"),
    ("12_金融權值與電信防禦", "電子支付與一般金融服務"),
    ("12_傳統與內需服務", "博弈娛樂_觀光餐飲與文創"),
)

_SEED_CANDIDATES = (
    Path(__file__).resolve().parent / "data" / "seed_tags.yaml",
    Path(__file__).resolve().parent / "docs" / "expert_notes" / "產業鏈" / "seed_tags.yaml",
)
_SEED_DEFAULT = next((p for p in _SEED_CANDIDATES if p.is_file()), _SEED_CANDIDATES[-1])
_SUGGEST_LOG = Path(__file__).resolve().parent / "logs" / "suggested_themes.jsonl"

# 官方產業關鍵字 → 傳統小面向（嚴禁硬塞熱門 AI）
_INDUSTRY_HEURISTIC: Tuple[Tuple[str, str, str], ...] = (
    ("食品", "12_傳統與內需服務", "傳統內需_食品餐飲"),
    ("餐飲", "12_傳統與內需服務", "傳統內需_食品餐飲"),
    ("觀光", "12_傳統與內需服務", "傳統內需_通路零售"),
    ("貿易百貨", "12_傳統與內需服務", "傳統內需_通路零售"),
    ("百貨", "12_傳統與內需服務", "傳統內需_通路零售"),
    ("油電燃氣", "12_傳統與內需服務", "傳產其他_未歸屬科技鏈"),
    ("塑膠", "12_傳統與內需服務", "傳統製造_塑化紡織建材"),
    ("化學", "12_傳統與內需服務", "傳統製造_塑化紡織建材"),
    ("紡織", "12_傳統與內需服務", "傳統製造_塑化紡織建材"),
    ("橡膠", "12_傳統與內需服務", "傳統製造_塑化紡織建材"),
    ("水泥", "12_傳統與內需服務", "傳統製造_塑化紡織建材"),
    ("玻璃", "12_傳統與內需服務", "傳統製造_塑化紡織建材"),
    ("造紙", "12_傳統與內需服務", "傳統製造_塑化紡織建材"),
    ("鋼鐵", "12_傳統與內需服務", "傳統製造_鋼鐵機械零件"),
    ("航運", "12_傳統與內需服務", "傳產其他_未歸屬科技鏈"),
    ("汽車", "12_傳統與內需服務", "傳統製造_鋼鐵機械零件"),
    ("電機機械", "12_傳統與內需服務", "傳統製造_鋼鐵機械零件"),
    ("金融", "12_傳統與內需服務", "金融與一般服務"),
    ("保險", "12_傳統與內需服務", "金融與一般服務"),
    ("證券", "12_傳統與內需服務", "金融與一般服務"),
    ("金控", "12_傳統與內需服務", "金融與一般服務"),
    ("建材營造", "12_傳統與內需服務", "傳統製造_塑化紡織建材"),
    ("生技醫療", "12_傳統與內需服務", "傳產其他_未歸屬科技鏈"),
    ("電器電纜", "12_傳統與內需服務", "傳統製造_鋼鐵機械零件"),
    ("其他", "12_傳統與內需服務", "傳產其他_未歸屬科技鏈"),
)


def _now_iso() -> str:
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo(TAIPEI)).isoformat(timespec="seconds")
    except Exception:
        return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=60000")
    return conn


def _row_get(row: Any, key: str, idx: int = 0, default: Any = None) -> Any:
    """相容 sqlite3.Row 與 tuple。"""
    if row is None:
        return default
    try:
        if isinstance(row, sqlite3.Row):
            return row[key]
        if isinstance(row, dict):
            return row.get(key, default)
        return row[idx]
    except Exception:
        return default


def ensure_theme_taxonomy_tables(db_path: str) -> None:
    """建立／補齊多標籤三表＋批次進度表。"""
    conn = _connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS stocks (
              stock_id TEXT PRIMARY KEY,
              name TEXT NOT NULL DEFAULT '',
              market TEXT NOT NULL CHECK (market IN ('TWSE','TPEX','EMERGING')),
              capital_twd INTEGER,
              official_industry TEXT,
              business_summary TEXT,
              updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_stocks_market ON stocks(market);
            CREATE INDEX IF NOT EXISTS idx_stocks_capital ON stocks(capital_twd);

            CREATE TABLE IF NOT EXISTS taxonomy_tags (
              tag_id INTEGER PRIMARY KEY AUTOINCREMENT,
              major_sector TEXT NOT NULL,
              sub_sector TEXT NOT NULL,
              tag_type TEXT NOT NULL CHECK (tag_type IN ('CORE_CHAIN','CONCEPT')),
              UNIQUE(major_sector, sub_sector)
            );
            CREATE INDEX IF NOT EXISTS idx_taxonomy_major ON taxonomy_tags(major_sector);
            CREATE INDEX IF NOT EXISTS idx_taxonomy_sub ON taxonomy_tags(sub_sector);

            CREATE TABLE IF NOT EXISTS stock_tag_mapping (
              stock_id TEXT NOT NULL,
              tag_id INTEGER NOT NULL,
              purity_grade TEXT NOT NULL CHECK (purity_grade IN ('A','B','C')),
              is_primary INTEGER NOT NULL DEFAULT 0,
              is_manual_override INTEGER NOT NULL DEFAULT 0,
              rationale TEXT,
              source TEXT NOT NULL CHECK (source IN ('SEED_YAML','LLM_AUTO','MANUAL','HEURISTIC','AGENT_LLM')),
              updated_at TEXT NOT NULL,
              PRIMARY KEY (stock_id, tag_id),
              FOREIGN KEY (stock_id) REFERENCES stocks(stock_id),
              FOREIGN KEY (tag_id) REFERENCES taxonomy_tags(tag_id)
            );
            CREATE INDEX IF NOT EXISTS idx_stm_tag ON stock_tag_mapping(tag_id);
            CREATE INDEX IF NOT EXISTS idx_stm_primary ON stock_tag_mapping(stock_id, is_primary);
            CREATE INDEX IF NOT EXISTS idx_stm_override ON stock_tag_mapping(is_manual_override);

            CREATE TABLE IF NOT EXISTS theme_tag_batch_progress (
              stock_id TEXT PRIMARY KEY,
              last_tagged_at TEXT NOT NULL,
              last_source TEXT,
              last_ok INTEGER NOT NULL DEFAULT 1,
              note TEXT
            );
            """
        )
        conn.commit()
        _migrate_mapping_source_agent(conn)
    finally:
        conn.close()


def _migrate_mapping_source_agent(conn: sqlite3.Connection) -> None:
    """舊庫 CHECK 無 AGENT_LLM 時重建 mapping 表（資料原樣搬）。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='stock_tag_mapping'"
    ).fetchone()
    sql = str(_row_get(row, "sql", 0) or "")
    if "AGENT_LLM" in sql:
        return
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.executescript(
        """
        CREATE TABLE stock_tag_mapping_new (
          stock_id TEXT NOT NULL,
          tag_id INTEGER NOT NULL,
          purity_grade TEXT NOT NULL CHECK (purity_grade IN ('A','B','C')),
          is_primary INTEGER NOT NULL DEFAULT 0,
          is_manual_override INTEGER NOT NULL DEFAULT 0,
          rationale TEXT,
          source TEXT NOT NULL CHECK (source IN ('SEED_YAML','LLM_AUTO','MANUAL','HEURISTIC','AGENT_LLM')),
          updated_at TEXT NOT NULL,
          PRIMARY KEY (stock_id, tag_id),
          FOREIGN KEY (stock_id) REFERENCES stocks(stock_id),
          FOREIGN KEY (tag_id) REFERENCES taxonomy_tags(tag_id)
        );
        INSERT INTO stock_tag_mapping_new SELECT * FROM stock_tag_mapping;
        DROP TABLE stock_tag_mapping;
        ALTER TABLE stock_tag_mapping_new RENAME TO stock_tag_mapping;
        CREATE INDEX IF NOT EXISTS idx_stm_tag ON stock_tag_mapping(tag_id);
        CREATE INDEX IF NOT EXISTS idx_stm_primary ON stock_tag_mapping(stock_id, is_primary);
        CREATE INDEX IF NOT EXISTS idx_stm_override ON stock_tag_mapping(is_manual_override);
        """
    )
    conn.execute("PRAGMA foreign_keys=ON")
    conn.commit()


def _normalize_market(raw: Any) -> Optional[str]:
    s = str(raw or "").strip().upper()
    if not s:
        return None
    return _UNIVERSE_MARKET.get(s) or (s if s in _MARKETS else None)


def upsert_stock(
    conn: sqlite3.Connection,
    *,
    stock_id: str,
    name: str,
    market: str,
    capital_twd: Optional[int] = None,
    official_industry: Optional[str] = None,
    business_summary: Optional[str] = None,
) -> None:
    sid = str(stock_id or "").strip()
    mkt = _normalize_market(market)
    if not sid or not mkt:
        return
    now = _now_iso()
    row = conn.execute(
        "SELECT capital_twd, official_industry, business_summary FROM stocks WHERE stock_id=?",
        (sid,),
    ).fetchone()
    if row:
        cap = capital_twd if capital_twd is not None else _row_get(row, "capital_twd", 0)
        ind = (
            official_industry
            if official_industry is not None
            else _row_get(row, "official_industry", 1)
        )
        summ = (
            business_summary
            if business_summary is not None
            else _row_get(row, "business_summary", 2)
        )
        conn.execute(
            """
            UPDATE stocks
               SET name=?, market=?, capital_twd=?, official_industry=?,
                   business_summary=?, updated_at=?
             WHERE stock_id=?
            """,
            (str(name or "").strip() or sid, mkt, cap, ind, summ, now, sid),
        )
    else:
        conn.execute(
            """
            INSERT INTO stocks(
              stock_id, name, market, capital_twd, official_industry,
              business_summary, updated_at
            ) VALUES (?,?,?,?,?,?,?)
            """,
            (
                sid,
                str(name or "").strip() or sid,
                mkt,
                capital_twd,
                official_industry,
                business_summary,
                now,
            ),
        )


def sync_stocks_from_universe(db_path: str, *, deactivate_missing: bool = True) -> Dict[str, int]:
    """優先對接現有 stock_universe（active 股票／KY）。"""
    ensure_theme_taxonomy_tables(db_path)
    from universe import ensure_universe_table

    ensure_universe_table(db_path)
    conn = _connect(db_path)
    stats = {"upserted": 0, "deactivated": 0, "skipped": 0}
    try:
        rows = conn.execute(
            """
            SELECT stock_id, stock_name, market_type, industry, is_active, asset_type
              FROM stock_universe
             WHERE COALESCE(is_active,1)=1
            """
        ).fetchall()
        active_ids: Set[str] = set()
        for r in rows:
            sid = str(r["stock_id"] or "").strip()
            mkt = _normalize_market(r["market_type"])
            if not sid or not mkt:
                stats["skipped"] += 1
                continue
            asset = str(r["asset_type"] or "").strip().upper()
            # 只收股票／KY；ETF 等跳過（若欄空則仍收）
            if asset and asset not in ("STOCK", "KY", "EQ", "普通股", ""):
                if "ETF" in asset or asset in ("REIT", "BW", "債券"):
                    stats["skipped"] += 1
                    continue
            upsert_stock(
                conn,
                stock_id=sid,
                name=str(r["stock_name"] or "").strip(),
                market=mkt,
                official_industry=str(r["industry"] or "").strip() or None,
            )
            active_ids.add(sid)
            stats["upserted"] += 1
        if deactivate_missing and active_ids:
            # 不刪列（保留歷史 mapping）；只標記 updated_at，另記 deactivated 數
            gone = conn.execute(
                "SELECT stock_id FROM stocks WHERE stock_id NOT IN (%s)"
                % (",".join("?" * len(active_ids))),
                tuple(active_ids),
            ).fetchall()
            stats["deactivated"] = len(gone)
        conn.commit()
    finally:
        conn.close()
    return stats


def _parse_capital(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    s = str(raw).strip().replace(",", "").replace("元", "")
    if not s or s in ("-", "—", "N/A"):
        return None
    try:
        v = float(s)
        if v < 0:
            return None
        return int(v)
    except Exception:
        return None


def _http_get_json(url: str, *, retries: int = 3, timeout: float = 45.0) -> Any:
    import requests

    last_err: Optional[Exception] = None
    for i in range(max(1, retries)):
        try:
            r = requests.get(
                url,
                timeout=timeout,
                headers={
                    "User-Agent": "WayneBot-theme-taxonomy/1.0",
                    "Accept": "application/json",
                    # 避開部分環境 br 解碼失敗
                    "Accept-Encoding": "gzip, deflate",
                },
            )
            r.raise_for_status()
            return r.json()
        except Exception as e:
            last_err = e
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"GET failed {url}: {last_err}")


def enrich_stocks_from_openapi(db_path: str, *, markets: Optional[Sequence[str]] = None) -> Dict[str, int]:
    """官方 OpenAPI 補實收資本／營業項目；失敗不擋主流程。"""
    ensure_theme_taxonomy_tables(db_path)
    want = set(markets or _MARKETS)
    endpoints = []
    if MARKET_TWSE in want:
        endpoints.append(
            (
                MARKET_TWSE,
                "https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
            )
        )
    if MARKET_TPEX in want:
        endpoints.append(
            (
                MARKET_TPEX,
                "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
            )
        )
    if MARKET_EMERGING in want:
        endpoints.append(
            (
                MARKET_EMERGING,
                "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_R",
            )
        )

    stats = {"fetched": 0, "updated": 0, "errors": 0}
    conn = _connect(db_path)
    try:
        for market, url in endpoints:
            try:
                payload = _http_get_json(url)
            except Exception as e:
                logger.warning("openapi %s fail: %s", market, e)
                stats["errors"] += 1
                continue
            if not isinstance(payload, list):
                stats["errors"] += 1
                continue
            stats["fetched"] += len(payload)
            for item in payload:
                if not isinstance(item, dict):
                    continue
                # 欄位名因 API 版本可能不同；盡量相容
                sid = (
                    item.get("公司代號")
                    or item.get("股票代號")
                    or item.get("SecuritiesCompanyCode")
                    or item.get("Symbol")
                    or item.get("Code")
                    or item.get("code")
                    or ""
                )
                sid = str(sid).strip()
                if not sid:
                    continue
                name = str(
                    item.get("公司簡稱")
                    or item.get("CompanyAbbreviation")
                    or item.get("公司名稱")
                    or item.get("CompanyName")
                    or item.get("Name")
                    or item.get("name")
                    or ""
                ).strip()
                industry = str(
                    item.get("產業別")
                    or item.get("產業類別")
                    or item.get("Industry")
                    or ""
                ).strip() or None
                # 櫃買／興櫃 OpenAPI 產業常是代碼，沒有中文名 → 不覆蓋 universe 既有 industry
                if not industry:
                    industry = None
                capital = _parse_capital(
                    item.get("實收資本額")
                    or item.get("實收資本額(元)")
                    or item.get("Paidin.Capital.NTDollars")
                    or item.get("Capital")
                    or item.get("capital")
                )
                summary = str(
                    item.get("主要經營業務")
                    or item.get("營業項目")
                    or item.get("Business")
                    or item.get("business")
                    or ""
                ).strip() or None
                # 終止／下市：常見狀態欄
                status = str(item.get("公司狀況") or item.get("Status") or "").strip()
                if status and any(x in status for x in ("終止", "下市", "下櫃", "停止買賣")):
                    continue
                upsert_stock(
                    conn,
                    stock_id=sid,
                    name=name or sid,
                    market=market,
                    capital_twd=capital,
                    official_industry=industry,
                    business_summary=summary,
                )
                stats["updated"] += 1
            conn.commit()
    finally:
        conn.close()
    return stats


def fetch_mops_business_summary(stock_id: str, *, timeout: float = 25.0) -> Optional[str]:
    """公開資訊觀測站公司基本資料「主要經營業務」全文。抓不到回 None（不准盲猜）。"""
    import requests

    sid = str(stock_id or "").strip()
    if not sid:
        return None
    try:
        r = requests.post(
            "https://mopsov.twse.com.tw/mops/web/ajax_t05st03",
            data={
                "encodeURIComponent": "1",
                "step": "1",
                "firstin": "1",
                "off": "1",
                "queryName": "co_id",
                "inpuType": "co_id",
                "TYPEK": "all",
                "co_id": sid,
            },
            timeout=timeout,
            headers={
                "User-Agent": "WayneBot-theme-taxonomy/1.0",
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Encoding": "gzip, deflate",
            },
        )
        r.raise_for_status()
        html = r.text or ""
    except Exception as e:
        logger.debug("mops business %s fail: %s", sid, e)
        return None
    if "主要經營業務" not in html:
        return None
    m = re.search(
        r"主要經營業務</th>\s*<td[^>]*>(.*?)</td>",
        html,
        flags=re.I | re.S,
    )
    if not m:
        return None
    raw = m.group(1) or ""
    parts = [
        re.sub(r"\s+", "", p)
        for p in re.split(r"<br\s*/?>|\n|、|／|/", raw, flags=re.I)
        if re.sub(r"<[^>]+>", "", p).strip()
    ]
    clean = [re.sub(r"<[^>]+>", "", p).strip() for p in parts if p]
    clean = [c for c in clean if c and c not in ("-", "--", "—")]
    if not clean:
        return None
    text = "／".join(clean).strip()
    return text or None


def ensure_safety_bucket_tags(db_path: str) -> int:
    """補齊 5 個防汙染安全桶小面向。"""
    ensure_theme_taxonomy_tables(db_path)
    conn = _connect(db_path)
    n = 0
    try:
        for major, sub in SAFETY_BUCKET_TAGS:
            ensure_tag(conn, major_sector=major, sub_sector=sub, tag_type=TAG_CORE)
            n += 1
        conn.commit()
    finally:
        conn.close()
    return n


def enrich_business_summaries(
    db_path: str,
    *,
    stock_ids: Optional[Sequence[str]] = None,
    limit: Optional[int] = None,
    only_missing: bool = True,
    sleep_s: float = 0.35,
) -> Dict[str, int]:
    """逐檔抓 MOPS 主要經營業務；抓不到標記 NEEDS_WEB_CHECK（不猜）。"""
    ensure_theme_taxonomy_tables(db_path)
    conn = _connect(db_path)
    stats = {"checked": 0, "filled": 0, "needs_web": 0, "kept": 0, "errors": 0}
    try:
        if stock_ids:
            ids = [str(x).strip() for x in stock_ids if str(x).strip()]
            rows = []
            for sid in ids:
                r = conn.execute(
                    "SELECT stock_id, business_summary FROM stocks WHERE stock_id=?",
                    (sid,),
                ).fetchone()
                if r:
                    rows.append(r)
        else:
            if only_missing:
                rows = conn.execute(
                    """
                    SELECT stock_id, business_summary FROM stocks
                     WHERE business_summary IS NULL
                        OR TRIM(business_summary)=''
                        OR business_summary=?
                     ORDER BY stock_id
                    """,
                    (NEEDS_WEB_CHECK,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT stock_id, business_summary FROM stocks ORDER BY stock_id"
                ).fetchall()
        if limit is not None:
            rows = list(rows)[: int(limit)]
        for r in rows:
            sid = str(_row_get(r, "stock_id", 0) or "").strip()
            old = str(_row_get(r, "business_summary", 1) or "").strip()
            if only_missing and old and old != NEEDS_WEB_CHECK:
                stats["kept"] += 1
                continue
            stats["checked"] += 1
            try:
                text = fetch_mops_business_summary(sid)
            except Exception:
                text = None
                stats["errors"] += 1
            if text:
                conn.execute(
                    "UPDATE stocks SET business_summary=?, updated_at=? WHERE stock_id=?",
                    (text, _now_iso(), sid),
                )
                stats["filled"] += 1
            else:
                conn.execute(
                    "UPDATE stocks SET business_summary=?, updated_at=? WHERE stock_id=?",
                    (NEEDS_WEB_CHECK, _now_iso(), sid),
                )
                stats["needs_web"] += 1
            if stats["checked"] % 20 == 0:
                conn.commit()
            if sleep_s > 0:
                time.sleep(sleep_s)
        conn.commit()
    finally:
        conn.close()
    return stats


def business_summary_coverage(db_path: str) -> Dict[str, Any]:
    ensure_theme_taxonomy_tables(db_path)
    conn = _connect(db_path)
    try:
        n = conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0]
        empty = conn.execute(
            """
            SELECT COUNT(*) FROM stocks
             WHERE business_summary IS NULL OR TRIM(business_summary)=''
            """
        ).fetchone()[0]
        needs = conn.execute(
            "SELECT COUNT(*) FROM stocks WHERE business_summary=?",
            (NEEDS_WEB_CHECK,),
        ).fetchone()[0]
        real = conn.execute(
            """
            SELECT COUNT(*) FROM stocks
             WHERE business_summary IS NOT NULL
               AND TRIM(business_summary)!=''
               AND business_summary!=?
            """,
            (NEEDS_WEB_CHECK,),
        ).fetchone()[0]
        return {
            "stocks_n": n,
            "filled": real,
            "empty": empty,
            "needs_web_check": needs,
            "filled_pct": round(100.0 * real / n, 1) if n else 0.0,
        }
    finally:
        conn.close()


def sync_tw_stocks(
    db_path: str,
    *,
    enrich_openapi: bool = True,
    enrich_business: bool = False,
    business_stock_ids: Optional[Sequence[str]] = None,
    business_limit: Optional[int] = None,
    markets: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """全市場母清單：universe upsert → OpenAPI 資本 → 可選 MOPS 主要經營業務。"""
    out: Dict[str, Any] = {"universe": sync_stocks_from_universe(db_path)}
    if enrich_openapi:
        try:
            out["openapi"] = enrich_stocks_from_openapi(db_path, markets=markets)
        except Exception as e:
            out["openapi_error"] = str(e)
    if enrich_business:
        try:
            out["business"] = enrich_business_summaries(
                db_path,
                stock_ids=business_stock_ids,
                limit=business_limit,
                only_missing=True,
            )
        except Exception as e:
            out["business_error"] = str(e)
    out["business_coverage"] = business_summary_coverage(db_path)
    conn = _connect(db_path)
    try:
        out["stocks_n"] = conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0]
        out["by_market"] = {
            r[0]: r[1]
            for r in conn.execute(
                "SELECT market, COUNT(*) FROM stocks GROUP BY market"
            ).fetchall()
        }
    finally:
        conn.close()
    return out


def _load_yaml(path: Path) -> dict:
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def ensure_tag(
    conn: sqlite3.Connection,
    *,
    major_sector: str,
    sub_sector: str,
    tag_type: str = TAG_CORE,
) -> int:
    major = str(major_sector or "").strip()
    sub = str(sub_sector or "").strip()
    ttype = str(tag_type or TAG_CORE).strip().upper()
    if ttype not in (TAG_CORE, TAG_CONCEPT):
        ttype = TAG_CORE
    if not major or not sub:
        raise ValueError("major/sub required")
    row = conn.execute(
        "SELECT tag_id FROM taxonomy_tags WHERE major_sector=? AND sub_sector=?",
        (major, sub),
    ).fetchone()
    if row:
        tid = int(_row_get(row, "tag_id", 0))
        conn.execute(
            "UPDATE taxonomy_tags SET tag_type=? WHERE tag_id=?",
            (ttype, tid),
        )
        return tid
    cur = conn.execute(
        """
        INSERT INTO taxonomy_tags(major_sector, sub_sector, tag_type)
        VALUES (?,?,?)
        """,
        (major, sub, ttype),
    )
    return int(cur.lastrowid)


def _clip_rationale(text: str, n: int = 35) -> str:
    s = re.sub(r"\s+", "", str(text or "").strip())
    if len(s) <= n:
        return s
    return s[: n - 1] + "…"


def upsert_mapping(
    conn: sqlite3.Connection,
    *,
    stock_id: str,
    tag_id: int,
    purity_grade: str = PURITY_A,
    is_primary: bool = False,
    is_manual_override: bool = False,
    rationale: str = "",
    source: str = SRC_MANUAL,
    allow_overwrite_manual: bool = False,
) -> str:
    """寫入 mapping。回傳 applied|skipped_manual|skipped_invalid。"""
    sid = str(stock_id or "").strip()
    grade = str(purity_grade or PURITY_A).strip().upper()
    if grade not in _PURITIES:
        grade = PURITY_C
    src = str(source or SRC_MANUAL).strip().upper()
    if src not in (SRC_SEED, SRC_LLM, SRC_MANUAL, SRC_HEURISTIC, SRC_AGENT):
        src = SRC_MANUAL
    if not sid or not tag_id:
        return "skipped_invalid"
    # 確保 stocks 列存在
    if not conn.execute("SELECT 1 FROM stocks WHERE stock_id=?", (sid,)).fetchone():
        return "skipped_no_stock"
    existing = conn.execute(
        """
        SELECT is_manual_override, source FROM stock_tag_mapping
         WHERE stock_id=? AND tag_id=?
        """,
        (sid, int(tag_id)),
    ).fetchone()
    if (
        existing
        and int(_row_get(existing, "is_manual_override", 0) or 0) == 1
        and not allow_overwrite_manual
    ):
        # 自動來源嚴禁覆蓋人工黃金標準
        if src != SRC_MANUAL and not is_manual_override:
            return "skipped_manual"
        if src in (SRC_LLM, SRC_HEURISTIC):
            return "skipped_manual"
    now = _now_iso()
    conn.execute(
        """
        INSERT INTO stock_tag_mapping(
          stock_id, tag_id, purity_grade, is_primary, is_manual_override,
          rationale, source, updated_at
        ) VALUES (?,?,?,?,?,?,?,?)
        ON CONFLICT(stock_id, tag_id) DO UPDATE SET
          purity_grade=excluded.purity_grade,
          is_primary=excluded.is_primary,
          is_manual_override=CASE
            WHEN stock_tag_mapping.is_manual_override=1 AND excluded.is_manual_override=0
              THEN 1
            ELSE excluded.is_manual_override
          END,
          rationale=excluded.rationale,
          source=CASE
            WHEN stock_tag_mapping.is_manual_override=1 AND excluded.is_manual_override=0
              THEN stock_tag_mapping.source
            ELSE excluded.source
          END,
          updated_at=excluded.updated_at
        """,
        (
            sid,
            int(tag_id),
            grade,
            1 if is_primary else 0,
            1 if is_manual_override else 0,
            _clip_rationale(rationale),
            src,
            now,
        ),
    )
    return "applied"


def import_seed_tags(
    db_path: str,
    seed_path: Optional[Path] = None,
    *,
    ensure_stocks: bool = True,
) -> Dict[str, int]:
    """解析 data/seed_tags.yaml → taxonomy_tags + stock_tag_mapping（人工鎖定）。"""
    ensure_theme_taxonomy_tables(db_path)
    path = Path(seed_path or _SEED_DEFAULT)
    doc = _load_yaml(path)
    taxonomy = doc.get("taxonomy") or []
    if ensure_stocks:
        sync_stocks_from_universe(db_path)

    stats = {
        "tags": 0,
        "maps_applied": 0,
        "maps_skipped_manual": 0,
        "maps_skipped_no_stock": 0,
        "maps_invalid": 0,
    }
    conn = _connect(db_path)
    try:
        for block in taxonomy:
            major = str(block.get("major_sector") or "").strip()
            ttype = str(block.get("tag_type") or TAG_CORE).strip().upper()
            for sub in block.get("sub_sectors") or []:
                sub_name = str(sub.get("sub_sector") or "").strip()
                if not major or not sub_name:
                    continue
                tag_id = ensure_tag(
                    conn, major_sector=major, sub_sector=sub_name, tag_type=ttype
                )
                stats["tags"] += 1
                for st in sub.get("stocks") or []:
                    sid = str(st.get("stock_id") or "").strip()
                    name = str(st.get("name") or "").strip()
                    grade = str(st.get("purity_grade") or PURITY_A).strip().upper()
                    rationale = str(st.get("rationale") or "").strip()
                    if not rationale:
                        rationale = f"{name or sid}｜{sub_name}"[:35]
                    is_primary = bool(st.get("is_primary", True))
                    # 種子沒在 stocks → 先補一列（市場未知時先 TWSE，後續 sync 會改）
                    if sid and not conn.execute(
                        "SELECT 1 FROM stocks WHERE stock_id=?", (sid,)
                    ).fetchone():
                        # 從 universe 補
                        u = conn.execute(
                            "SELECT stock_name, market_type, industry FROM stock_universe WHERE stock_id=?",
                            (sid,),
                        ).fetchone()
                        if u:
                            upsert_stock(
                                conn,
                                stock_id=sid,
                                name=str(u["stock_name"] or name or sid),
                                market=_normalize_market(u["market_type"]) or MARKET_TWSE,
                                official_industry=str(u["industry"] or "") or None,
                            )
                        else:
                            upsert_stock(
                                conn,
                                stock_id=sid,
                                name=name or sid,
                                market=MARKET_TWSE,
                            )
                    rc = upsert_mapping(
                        conn,
                        stock_id=sid,
                        tag_id=tag_id,
                        purity_grade=grade,
                        is_primary=is_primary,
                        is_manual_override=True,
                        rationale=rationale,
                        source=SRC_SEED,
                        allow_overwrite_manual=True,  # 種子重匯＝人工黃金標準刷新
                    )
                    if rc == "applied":
                        stats["maps_applied"] += 1
                    elif rc == "skipped_manual":
                        stats["maps_skipped_manual"] += 1
                    elif rc == "skipped_no_stock":
                        stats["maps_skipped_no_stock"] += 1
                    else:
                        stats["maps_invalid"] += 1
        conn.commit()
    finally:
        conn.close()
    return stats


@dataclass
class TagRef:
    tag_id: int
    major_sector: str
    sub_sector: str
    tag_type: str


def list_taxonomy(db_path: str) -> List[TagRef]:
    ensure_theme_taxonomy_tables(db_path)
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT tag_id, major_sector, sub_sector, tag_type
              FROM taxonomy_tags
             ORDER BY major_sector, sub_sector
            """
        ).fetchall()
        return [
            TagRef(
                tag_id=int(r["tag_id"]),
                major_sector=str(r["major_sector"]),
                sub_sector=str(r["sub_sector"]),
                tag_type=str(r["tag_type"]),
            )
            for r in rows
        ]
    finally:
        conn.close()


def taxonomy_enum_payload(db_path: str) -> List[Dict[str, Any]]:
    return [
        {
            "tag_id": t.tag_id,
            "major_sector": t.major_sector,
            "sub_sector": t.sub_sector,
            "tag_type": t.tag_type,
        }
        for t in list_taxonomy(db_path)
    ]


def query_stocks_by_theme(
    db_path: str,
    *,
    major_sector: Optional[str] = None,
    sub_sector: Optional[str] = None,
    purity_grades: Optional[Sequence[str]] = None,
    max_capital_billion: Optional[float] = None,
    markets: Optional[Sequence[str]] = None,
    primary_only: bool = False,
) -> List[Dict[str, Any]]:
    """依大／小面向查詢（含跨界多標籤）。"""
    ensure_theme_taxonomy_tables(db_path)
    grades = [str(g).upper() for g in (purity_grades or _PURITIES) if str(g).upper() in _PURITIES]
    if not grades:
        grades = list(_PURITIES)
    mkt = [_normalize_market(m) for m in (markets or [])]
    mkt = [m for m in mkt if m]
    clauses = ["m.purity_grade IN (%s)" % (",".join("?" * len(grades)))]
    params: List[Any] = list(grades)
    if major_sector:
        clauses.append("t.major_sector = ?")
        params.append(str(major_sector).strip())
    if sub_sector:
        clauses.append("t.sub_sector = ?")
        params.append(str(sub_sector).strip())
    if mkt:
        clauses.append("s.market IN (%s)" % (",".join("?" * len(mkt))))
        params.extend(mkt)
    if primary_only:
        clauses.append("m.is_primary = 1")
    if max_capital_billion is not None:
        try:
            cap = float(max_capital_billion) * 1_000_000_000
            clauses.append("(s.capital_twd IS NOT NULL AND s.capital_twd <= ?)")
            params.append(int(cap))
        except Exception:
            pass
    sql = f"""
        SELECT s.stock_id, s.name, s.market, s.capital_twd, s.official_industry,
               t.tag_id, t.major_sector, t.sub_sector, t.tag_type,
               m.purity_grade, m.is_primary, m.is_manual_override, m.rationale, m.source
          FROM stock_tag_mapping m
          JOIN taxonomy_tags t ON t.tag_id = m.tag_id
          JOIN stocks s ON s.stock_id = m.stock_id
         WHERE {' AND '.join(clauses)}
         ORDER BY t.major_sector, t.sub_sector, m.purity_grade, s.stock_id
    """
    conn = _connect(db_path)
    try:
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def manual_override_tag(
    db_path: str,
    *,
    stock_id: str,
    major_sector: str,
    sub_sector: str,
    purity_grade: str = PURITY_A,
    rationale: str = "",
    is_primary: bool = True,
    tag_type: str = TAG_CORE,
) -> Dict[str, Any]:
    """一鍵釘選人工黃金標準。"""
    ensure_theme_taxonomy_tables(db_path)
    sid = str(stock_id or "").strip()
    conn = _connect(db_path)
    try:
        if not conn.execute("SELECT 1 FROM stocks WHERE stock_id=?", (sid,)).fetchone():
            # 嘗試 universe
            u = conn.execute(
                "SELECT stock_name, market_type, industry FROM stock_universe WHERE stock_id=?",
                (sid,),
            ).fetchone()
            if not u:
                return {"ok": False, "error": "stock_not_found"}
            upsert_stock(
                conn,
                stock_id=sid,
                name=str(u["stock_name"] or sid),
                market=_normalize_market(u["market_type"]) or MARKET_TWSE,
                official_industry=str(u["industry"] or "") or None,
            )
        tag_id = ensure_tag(
            conn,
            major_sector=major_sector,
            sub_sector=sub_sector,
            tag_type=tag_type,
        )
        if is_primary:
            conn.execute(
                "UPDATE stock_tag_mapping SET is_primary=0 WHERE stock_id=?",
                (sid,),
            )
        rc = upsert_mapping(
            conn,
            stock_id=sid,
            tag_id=tag_id,
            purity_grade=purity_grade,
            is_primary=is_primary,
            is_manual_override=True,
            rationale=rationale or f"人工釘選｜{sub_sector}"[:35],
            source=SRC_MANUAL,
            allow_overwrite_manual=True,
        )
        conn.commit()
        return {"ok": rc == "applied", "result": rc, "tag_id": tag_id, "stock_id": sid}
    finally:
        conn.close()


def stocks_needing_tag(
    db_path: str,
    *,
    limit: Optional[int] = None,
    stock_ids: Optional[Sequence[str]] = None,
    market: Optional[str] = None,
    stale_days: int = 90,
    force: bool = False,
) -> List[Dict[str, Any]]:
    """尚未貼標，或非人工且超過 stale_days。"""
    ensure_theme_taxonomy_tables(db_path)
    mkt = _normalize_market(market) if market else None
    conn = _connect(db_path)
    try:
        clauses = ["1=1"]
        params: List[Any] = []
        if stock_ids:
            ids = [str(x).strip() for x in stock_ids if str(x).strip()]
            if not ids:
                return []
            clauses.append("s.stock_id IN (%s)" % (",".join("?" * len(ids))))
            params.extend(ids)
        if mkt:
            clauses.append("s.market = ?")
            params.append(mkt)
        sql = f"""
            SELECT s.stock_id, s.name, s.market, s.official_industry, s.business_summary,
                   s.capital_twd,
                   (SELECT COUNT(*) FROM stock_tag_mapping m WHERE m.stock_id=s.stock_id) AS tag_n,
                   (SELECT MAX(m.is_manual_override) FROM stock_tag_mapping m WHERE m.stock_id=s.stock_id) AS has_manual,
                   p.last_tagged_at
              FROM stocks s
              LEFT JOIN theme_tag_batch_progress p ON p.stock_id=s.stock_id
             WHERE {' AND '.join(clauses)}
             ORDER BY s.stock_id
        """
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()

    out: List[Dict[str, Any]] = []
    now = datetime.now(timezone.utc)
    for r in rows:
        if int(r.get("has_manual") or 0) == 1 and not (stock_ids or force):
            # 已有人工釘選：預設跳過整檔（避免 LLM 加雜標）；--stock 可強制
            continue
        tag_n = int(r.get("tag_n") or 0)
        last = str(r.get("last_tagged_at") or "").strip()
        stale = True
        if last and tag_n > 0 and not force:
            try:
                ts = datetime.fromisoformat(last.replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                stale = (now - ts.astimezone(timezone.utc)).days >= int(stale_days)
            except Exception:
                stale = True
        if tag_n == 0 or stale or force or stock_ids:
            out.append(r)
        if limit is not None and len(out) >= int(limit):
            break
    return out


def _heuristic_tag_for_stock(industry: str) -> Optional[Tuple[str, str]]:
    ind = str(industry or "").strip()
    if not ind:
        return ("12_傳統與內需服務", "傳產其他_未歸屬科技鏈")
    for key, major, sub in _INDUSTRY_HEURISTIC:
        if key in ind:
            return (major, sub)
    # 電子／半導體等留給 LLM／種子，啟發式不硬塞 AI
    tech_keys = ("半導體", "電子", "電腦", "光電", "通信", "資訊", "軟體", "文化創意")
    if any(k in ind for k in tech_keys):
        return None
    return ("12_傳統與內需服務", "傳產其他_未歸屬科技鏈")


def apply_heuristic_batch(
    db_path: str,
    stocks: Sequence[Dict[str, Any]],
) -> Dict[str, int]:
    """無 LLM 時：僅依官方產業貼傳統面；科技股跳過不硬塞 AI。"""
    ensure_theme_taxonomy_tables(db_path)
    stats = {"applied": 0, "skipped": 0, "protected": 0}
    conn = _connect(db_path)
    try:
        for st in stocks:
            sid = str(st.get("stock_id") or "").strip()
            if not sid:
                continue
            # 已有任何 manual → 跳過
            man = conn.execute(
                "SELECT 1 FROM stock_tag_mapping WHERE stock_id=? AND is_manual_override=1 LIMIT 1",
                (sid,),
            ).fetchone()
            if man:
                stats["protected"] += 1
                continue
            pair = _heuristic_tag_for_stock(str(st.get("official_industry") or ""))
            if not pair:
                stats["skipped"] += 1
                conn.execute(
                    """
                    INSERT INTO theme_tag_batch_progress(stock_id, last_tagged_at, last_source, last_ok, note)
                    VALUES (?,?,?,?,?)
                    ON CONFLICT(stock_id) DO UPDATE SET
                      last_tagged_at=excluded.last_tagged_at,
                      last_source=excluded.last_source,
                      last_ok=excluded.last_ok,
                      note=excluded.note
                    """,
                    (sid, _now_iso(), SRC_HEURISTIC, 0, "tech_needs_llm_or_seed"),
                )
                continue
            major, sub = pair
            tag_id = ensure_tag(conn, major_sector=major, sub_sector=sub, tag_type=TAG_CORE)
            # 清掉同檔非人工舊標（避免重複）
            conn.execute(
                "DELETE FROM stock_tag_mapping WHERE stock_id=? AND is_manual_override=0",
                (sid,),
            )
            rc = upsert_mapping(
                conn,
                stock_id=sid,
                tag_id=tag_id,
                purity_grade=PURITY_C,
                is_primary=True,
                is_manual_override=False,
                rationale=f"官方產業｜{st.get('official_industry') or sub}"[:35],
                source=SRC_HEURISTIC,
            )
            conn.execute(
                """
                INSERT INTO theme_tag_batch_progress(stock_id, last_tagged_at, last_source, last_ok, note)
                VALUES (?,?,?,?,?)
                ON CONFLICT(stock_id) DO UPDATE SET
                  last_tagged_at=excluded.last_tagged_at,
                  last_source=excluded.last_source,
                  last_ok=excluded.last_ok,
                  note=excluded.note
                """,
                (sid, _now_iso(), SRC_HEURISTIC, 1 if rc == "applied" else 0, rc),
            )
            if rc == "applied":
                stats["applied"] += 1
            else:
                stats["skipped"] += 1
        conn.commit()
    finally:
        conn.close()
    return stats


def append_suggested_theme(row: Dict[str, Any]) -> None:
    _SUGGEST_LOG.parent.mkdir(parents=True, exist_ok=True)
    with _SUGGEST_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def llm_configured() -> bool:
    return bool(
        (
            os.getenv("WAYNE_THEME_LLM_KEY")
            or os.getenv("WAYNE_BIAOKE_LLM_KEY")
            or os.getenv("GROQ_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or ""
        ).strip()
    )


def _llm_endpoint() -> str:
    url = (os.getenv("WAYNE_THEME_LLM_URL") or os.getenv("WAYNE_BIAOKE_LLM_URL") or "").strip()
    if url:
        return url
    key = (
        os.getenv("WAYNE_THEME_LLM_KEY")
        or os.getenv("WAYNE_BIAOKE_LLM_KEY")
        or os.getenv("GROQ_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or ""
    ).strip()
    if key.startswith("gsk_") or key == (os.getenv("GROQ_API_KEY") or "").strip():
        return "https://api.groq.com/openai/v1/chat/completions"
    return "https://api.openai.com/v1/chat/completions"


def _llm_model() -> str:
    return (
        os.getenv("WAYNE_THEME_LLM_MODEL")
        or os.getenv("WAYNE_BIAOKE_LLM_MODEL")
        or "gpt-4o-mini"
    ).strip()


def _llm_key() -> str:
    return (
        os.getenv("WAYNE_THEME_LLM_KEY")
        or os.getenv("WAYNE_BIAOKE_LLM_KEY")
        or os.getenv("GROQ_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or ""
    ).strip()


def _validate_llm_batch_payload(
    payload: Any,
    allowed: Set[Tuple[str, str]],
) -> List[Dict[str, Any]]:
    """嚴格驗證：只能選現有大／小面向。"""
    if isinstance(payload, dict) and "results" in payload:
        items = payload.get("results")
    else:
        items = payload
    if not isinstance(items, list):
        raise ValueError("LLM payload must be list or {results: list}")
    out: List[Dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        sid = str(it.get("stock_id") or "").strip()
        if not sid:
            continue
        primary = it.get("primary") or {}
        if not isinstance(primary, dict):
            continue
        pmaj = str(primary.get("major_sector") or "").strip()
        psub = str(primary.get("sub_sector") or "").strip()
        if (pmaj, psub) not in allowed:
            continue
        grade = str(primary.get("purity_grade") or PURITY_B).strip().upper()
        if grade not in _PURITIES:
            grade = PURITY_B
        crosses = []
        for c in (it.get("cross_tags") or [])[:3]:
            if not isinstance(c, dict):
                continue
            cmaj = str(c.get("major_sector") or "").strip()
            csub = str(c.get("sub_sector") or "").strip()
            if (cmaj, csub) not in allowed:
                continue
            if (cmaj, csub) == (pmaj, psub):
                continue
            cg = str(c.get("purity_grade") or PURITY_C).strip().upper()
            if cg not in _PURITIES:
                cg = PURITY_C
            crosses.append(
                {
                    "major_sector": cmaj,
                    "sub_sector": csub,
                    "purity_grade": cg,
                    "rationale": _clip_rationale(str(c.get("rationale") or "")),
                }
            )
        suggest = str(it.get("suggested_new_theme") or "").strip()
        out.append(
            {
                "stock_id": sid,
                "primary": {
                    "major_sector": pmaj,
                    "sub_sector": psub,
                    "purity_grade": grade,
                    "rationale": _clip_rationale(str(primary.get("rationale") or "")),
                },
                "cross_tags": crosses,
                "suggested_new_theme": suggest,
            }
        )
    return out


def call_llm_tag_batch(
    stocks: Sequence[Dict[str, Any]],
    taxonomy: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """呼叫 OpenAI 相容 API；回傳已驗證結構。無金鑰則拋錯。"""
    import requests

    key = _llm_key()
    if not key:
        raise RuntimeError("LLM key not configured")
    allowed = {(t["major_sector"], t["sub_sector"]) for t in taxonomy}
    enum_lines = [
        f"- {t['major_sector']} / {t['sub_sector']} ({t['tag_type']})" for t in taxonomy
    ]
    stock_lines = []
    for s in stocks:
        stock_lines.append(
            {
                "stock_id": s.get("stock_id"),
                "name": s.get("name"),
                "market": s.get("market"),
                "official_industry": s.get("official_industry"),
                "business_summary": (str(s.get("business_summary") or "")[:280]),
            }
        )
    system = (
        "你是台股產業鏈標籤員。只能從提供的「大面向/小面向」列舉中挑選。"
        "每檔 1 個主要標籤 + 0~3 個跨界標籤。傳統製造/內需無科技跨界時，"
        "必須用 12_傳統與內需服務 下的小面向，嚴禁硬塞熱門 AI/機器人/太空標籤。"
        "若現有分類裝不下，填 suggested_new_theme 字串，不要發明新的 major/sub。"
        "只輸出 JSON：{\"results\":[...]}。"
    )
    user = {
        "taxonomy": enum_lines,
        "stocks": stock_lines,
        "schema": {
            "results": [
                {
                    "stock_id": "7717",
                    "primary": {
                        "major_sector": "…",
                        "sub_sector": "…",
                        "purity_grade": "A|B|C",
                        "rationale": "≤35字",
                    },
                    "cross_tags": [
                        {
                            "major_sector": "…",
                            "sub_sector": "…",
                            "purity_grade": "B|C",
                            "rationale": "≤35字",
                        }
                    ],
                    "suggested_new_theme": "選填",
                }
            ]
        },
    }
    body = {
        "model": _llm_model(),
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
        ],
    }
    r = requests.post(
        _llm_endpoint(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json=body,
        timeout=120,
    )
    r.raise_for_status()
    data = r.json()
    content = (
        ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    )
    payload = json.loads(content)
    return _validate_llm_batch_payload(payload, allowed)


def apply_llm_results(
    db_path: str,
    results: Sequence[Dict[str, Any]],
) -> Dict[str, int]:
    ensure_theme_taxonomy_tables(db_path)
    stats = {"applied": 0, "protected": 0, "suggested": 0, "errors": 0}
    conn = _connect(db_path)
    try:
        tag_index = {
            (r["major_sector"], r["sub_sector"]): int(r["tag_id"])
            for r in conn.execute(
                "SELECT tag_id, major_sector, sub_sector FROM taxonomy_tags"
            ).fetchall()
        }
        for it in results:
            sid = str(it.get("stock_id") or "").strip()
            if not sid:
                continue
            man = conn.execute(
                "SELECT 1 FROM stock_tag_mapping WHERE stock_id=? AND is_manual_override=1 LIMIT 1",
                (sid,),
            ).fetchone()
            if man:
                stats["protected"] += 1
                continue
            primary = it.get("primary") or {}
            key = (primary.get("major_sector"), primary.get("sub_sector"))
            tag_id = tag_index.get(key)  # type: ignore[arg-type]
            if not tag_id:
                stats["errors"] += 1
                continue
            conn.execute(
                "DELETE FROM stock_tag_mapping WHERE stock_id=? AND is_manual_override=0",
                (sid,),
            )
            rc = upsert_mapping(
                conn,
                stock_id=sid,
                tag_id=tag_id,
                purity_grade=str(primary.get("purity_grade") or PURITY_B),
                is_primary=True,
                is_manual_override=False,
                rationale=str(primary.get("rationale") or ""),
                source=SRC_LLM,
            )
            for c in it.get("cross_tags") or []:
                ck = (c.get("major_sector"), c.get("sub_sector"))
                cid = tag_index.get(ck)  # type: ignore[arg-type]
                if not cid:
                    continue
                upsert_mapping(
                    conn,
                    stock_id=sid,
                    tag_id=cid,
                    purity_grade=str(c.get("purity_grade") or PURITY_C),
                    is_primary=False,
                    is_manual_override=False,
                    rationale=str(c.get("rationale") or ""),
                    source=SRC_LLM,
                )
            suggest = str(it.get("suggested_new_theme") or "").strip()
            if suggest:
                append_suggested_theme(
                    {
                        "ts": _now_iso(),
                        "stock_id": sid,
                        "suggested_new_theme": suggest,
                    }
                )
                stats["suggested"] += 1
            conn.execute(
                """
                INSERT INTO theme_tag_batch_progress(stock_id, last_tagged_at, last_source, last_ok, note)
                VALUES (?,?,?,?,?)
                ON CONFLICT(stock_id) DO UPDATE SET
                  last_tagged_at=excluded.last_tagged_at,
                  last_source=excluded.last_source,
                  last_ok=excluded.last_ok,
                  note=excluded.note
                """,
                (sid, _now_iso(), SRC_LLM, 1 if rc == "applied" else 0, rc),
            )
            if rc == "applied":
                stats["applied"] += 1
        conn.commit()
    finally:
        conn.close()
    return stats


def run_batch_auto_tagger(
    db_path: str,
    *,
    limit: Optional[int] = None,
    stock_ids: Optional[Sequence[str]] = None,
    market: Optional[str] = None,
    batch_size: int = 45,
    force: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """可重複執行批次貼標：有 LLM 用 LLM；否則啟發式傳統面。"""
    ensure_theme_taxonomy_tables(db_path)
    tax = taxonomy_enum_payload(db_path)
    if not tax:
        raise RuntimeError("taxonomy empty; run import_seed_tags first")
    todo = stocks_needing_tag(
        db_path,
        limit=limit,
        stock_ids=stock_ids,
        market=market,
        force=force or bool(stock_ids),
    )
    summary: Dict[str, Any] = {
        "todo": len(todo),
        "batches": 0,
        "mode": "llm" if llm_configured() else "heuristic",
        "applied": 0,
        "protected": 0,
        "skipped": 0,
        "suggested": 0,
        "errors": 0,
    }
    if dry_run:
        summary["sample"] = [
            {"stock_id": x["stock_id"], "name": x["name"], "market": x["market"]}
            for x in todo[:10]
        ]
        return summary

    bs = max(10, min(50, int(batch_size)))
    for i in range(0, len(todo), bs):
        chunk = todo[i : i + bs]
        summary["batches"] += 1
        if llm_configured():
            try:
                results = call_llm_tag_batch(chunk, tax)
                st = apply_llm_results(db_path, results)
                summary["applied"] += st.get("applied", 0)
                summary["protected"] += st.get("protected", 0)
                summary["suggested"] += st.get("suggested", 0)
                summary["errors"] += st.get("errors", 0)
            except Exception as e:
                logger.warning("llm batch fail → heuristic: %s", e)
                st = apply_heuristic_batch(db_path, chunk)
                summary["applied"] += st.get("applied", 0)
                summary["protected"] += st.get("protected", 0)
                summary["skipped"] += st.get("skipped", 0)
                summary["errors"] += 1
        else:
            st = apply_heuristic_batch(db_path, chunk)
            summary["applied"] += st.get("applied", 0)
            summary["protected"] += st.get("protected", 0)
            summary["skipped"] += st.get("skipped", 0)
    return summary


def theme_members_for_face(db_path: str, face_keyword: str) -> List[str]:
    """給洞燭／主題橋：關鍵字對大／小面向 → 股票代號列表。"""
    kw = str(face_keyword or "").strip()
    if not kw:
        return []
    ensure_theme_taxonomy_tables(db_path)
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT DISTINCT m.stock_id
              FROM stock_tag_mapping m
              JOIN taxonomy_tags t ON t.tag_id=m.tag_id
             WHERE t.major_sector LIKE ? OR t.sub_sector LIKE ?
                OR REPLACE(t.major_sector,'_','') LIKE ?
                OR REPLACE(t.sub_sector,'_','') LIKE ?
             ORDER BY m.stock_id
            """,
            (f"%{kw}%", f"%{kw}%", f"%{kw}%", f"%{kw}%"),
        ).fetchall()
        return [str(r[0]) for r in rows]
    finally:
        conn.close()
