#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分批 Agent 貼標（依 IC鏈／business_summary；不動 SEED／已標）。

階段一：科技／奇兵池每批 150
階段二：傳產／金融每批 250
階段三：無底稿孤兒 → source=AGENT_LLM_NEEDS_CHECK
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import get_db_path
from theme_taxonomy import (
    NEEDS_WEB_CHECK,
    SRC_AGENT,
    TAG_CORE,
    _connect,
    _migrate_mapping_source_agent,
    _now_iso,
    _row_get,
    ensure_safety_bucket_tags,
    ensure_tag,
    ensure_theme_taxonomy_tables,
    upsert_mapping,
)

SRC_NEEDS = "AGENT_LLM_NEEDS_CHECK"

P1_INDUSTRY_KEYS = (
    "半導體",
    "電子零組件",
    "光電",
    "通信網路",
    "電機機械",
    "電腦及週邊",
    "資訊服務",
    "其他電子",
    "生技醫療",
    "電子通路",
)

HOT_MAJORS = (
    "01_太空AI與低軌衛星",
    "02_機器人與實體AI",
    "03_矽光子與高速光通訊CPO",
    "05_半導體先進封裝_設備與記憶體",
    "07_資安_AI軟體代理與雲端服務",
)


def _ensure_needs_source(db_path: str) -> None:
    """擴充 source CHECK 含 AGENT_LLM_NEEDS_CHECK。"""
    ensure_theme_taxonomy_tables(db_path)
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='stock_tag_mapping'"
        ).fetchone()
        sql = str(_row_get(row, "sql", 0) or "")
        if "AGENT_LLM_NEEDS_CHECK" in sql:
            return
        # rebuild like AGENT_LLM migrate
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
              source TEXT NOT NULL CHECK (source IN ('SEED_YAML','LLM_AUTO','MANUAL','HEURISTIC','AGENT_LLM','AGENT_LLM_NEEDS_CHECK')),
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
    finally:
        conn.close()


def _has_draft(biz: str) -> bool:
    s = str(biz or "").strip()
    return bool(s) and s != NEEDS_WEB_CHECK


def _phase_of(row: Dict[str, Any]) -> int:
    biz = str(row.get("business_summary") or "")
    ind = str(row.get("official_industry") or "")
    mkt = str(row.get("market") or "")
    if not _has_draft(biz):
        return 3
    if mkt == "EMERGING" and _has_draft(biz):
        return 1
    if any(k in ind for k in P1_INDUSTRY_KEYS):
        return 1
    tech_keys = (
        "半導體",
        "光電",
        "通信",
        "印刷電路板",
        "電腦週邊",
        "被動元件",
        "觸控",
        "自動化",
        "人工智慧",
        "太空",
        "連接器",
        "平面顯示",
        "資通訊",
        "雲端",
        "區塊鏈",
        "金融科技",
        "生技",
        "醫療",
        "製藥",
    )
    if any(k in biz for k in tech_keys):
        return 1
    return 2


def list_untagged(db_path: str, phase: int) -> List[Dict[str, Any]]:
    ensure_theme_taxonomy_tables(db_path)
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT s.stock_id, s.name, s.market, s.official_industry, s.business_summary
              FROM stocks s
             WHERE NOT EXISTS (
                   SELECT 1 FROM stock_tag_mapping m WHERE m.stock_id=s.stock_id
             )
             ORDER BY CASE s.market WHEN 'EMERGING' THEN 0 WHEN 'TPEX' THEN 1 ELSE 2 END,
                      s.stock_id
            """
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if _phase_of(d) == phase:
                out.append(d)
        return out
    finally:
        conn.close()


def _decide(row: Dict[str, Any]) -> Tuple[str, str, str, str, List[Dict[str, str]], str]:
    """回傳 major, sub, grade, rationale, cross, source。"""
    sid = str(row.get("stock_id") or "")
    name = str(row.get("name") or "")
    biz = str(row.get("business_summary") or "")
    ind = str(row.get("official_industry") or "")
    source = SRC_AGENT
    cross: List[Dict[str, str]] = []

    if not _has_draft(biz):
        # phase3 orphan — industry only, no hot AI
        source = SRC_NEEDS
        if any(k in ind for k in ("生技", "醫療")):
            return (
                "09_生技醫療_新藥與醫美醫材",
                "保健食品與農業生技",
                "C",
                "無底稿｜官方生技醫療",
                [],
                source,
            )
        if any(k in ind for k in ("金融", "保險", "證券")):
            return (
                "12_金融權值與電信防禦",
                "電子支付與一般金融服務",
                "C",
                "無底稿｜官方金融",
                [],
                source,
            )
        if any(k in ind for k in ("食品", "觀光", "餐旅", "文化", "運動", "居家")):
            return (
                "12_傳統與內需服務",
                "博弈娛樂_觀光餐飲與文創",
                "C",
                "無底稿｜官方內需",
                [],
                source,
            )
        if any(k in ind for k in ("半導體",)):
            return (
                "05_半導體先進封裝_設備與記憶體",
                "一般IC設計與感測晶片",
                "C",
                "無底稿｜官方半導體",
                [],
                source,
            )
        if any(k in ind for k in ("電子零組件", "其他電子", "光電", "電腦")):
            return (
                "10_消費電子_車用與光電被動元件",
                "一般PCB與傳統電子零組件",
                "C",
                "無底稿｜官方電子",
                [],
                source,
            )
        if "電機" in ind:
            return (
                "12_傳統與內需服務",
                "傳統製造_鋼鐵機械零件",
                "C",
                "無底稿｜官方電機機械",
                [],
                source,
            )
        return (
            "12_傳統與內需服務",
            "傳產其他_未歸屬科技鏈",
            "C",
            "無底稿｜待人工檢視",
            [],
            source,
        )

    ic = biz
    # ---- hot gates (strict) ----
    if "太空衛星" in ic or "太空衛星科技" in ic:
        sub = "地面接收終端與網通設備"
        if any(k in ic for k in ("天線", "機構")):
            sub = "衛星天線與航太精密機構件"
        if any(k in ic for k in ("PCB", "印刷電路", "材料")):
            sub = "衛星高階PCB與材料"
        return ("01_太空AI與低軌衛星", sub, "B", f"IC鏈太空衛星｜{name}"[:35], cross, source)

    if "矽光子" in ic or ("光通訊" in ic and "半導體" in ic and "光通" in ic):
        # 光通訊 IC under semi design → silicon photonics-ish only if 光通訊IC node
        if "光通訊IC" in ic or "矽光子" in ic:
            return (
                "03_矽光子與高速光通訊CPO",
                "中游FAU光纖陣列_被動元件與光模組",
                "B",
                "IC鏈光通訊／矽光子"[:35],
                cross,
                source,
            )

    # CoWoS / advanced packaging equipment — semi 生產製程及檢測設備 or 封裝測試設備
    if "半導體" in ic and (
        "生產製程及檢測設備" in ic or "生產製程及檢測設備" in ic.replace(" ", "")
    ):
        if any(k in ic for k in ("封裝測試", "IC封裝")) and "設備" in ic:
            return (
                "05_半導體先進封裝_設備與記憶體",
                "CoWoS濕製程_點膠與挑揀設備",
                "B",
                "IC鏈半導體封測／製程設備"[:35],
                cross,
                source,
            )
        if "生產製程及檢測設備" in ic.replace(" ", "") or "生產製程及檢測設備" in ic:
            return (
                "05_半導體先進封裝_設備與記憶體",
                "CoWoS濕製程_點膠與挑揀設備",
                "B",
                "IC鏈半導體製程檢測設備"[:35],
                cross,
                source,
            )

    # 機器人 — only 自動化 chain with clear robot-ish nodes, else mechanical
    if "自動化" in ic and any(
        k in ic for k in ("機器手臂", "協作機器人", "減速機", "機器人", "運動控制", "工業機器人")
    ):
        if any(k in ic for k in ("減速", "傳動", "線性")):
            sub = "機器人關節_減速機與精密傳動"
        elif any(k in ic for k in ("視覺", "鏡頭", "影像")):
            sub = "機器人眼睛_AI視覺鏡頭與影像擷取"
        elif any(k in ic for k in ("工控", "IPC", "控制器", "運動控制")):
            sub = "機器人大腦_邊緣AI與工業電腦IPC"
        else:
            sub = "整機_協作手臂與系統整合"
        return ("02_機器人與實體AI", sub, "B", "IC鏈自動化明確節點"[:35], cross, source)

    # AI Agent / 資安 — software/security/cloud AI only; block ecommerce/culture/leisure
    if any(k in ic for k in ("資通訊安全", "資安")):
        return (
            "07_資安_AI軟體代理與雲端服務",
            "資安防護與SOC監控",
            "B",
            "IC鏈資安"[:35],
            cross,
            source,
        )
    if any(k in ic for k in ("人工智慧",)) and not any(
        k in ic for k in ("休閒娛樂", "文化創意", "電子商務", "食品", "觀光", "餐飲")
    ):
        if "軟體" in ic or "雲端" in ic or "大數據" in ic:
            return (
                "07_資安_AI軟體代理與雲端服務",
                "系統整合與企業AI_Agent軟體",
                "B",
                "IC鏈人工智慧／軟體"[:35],
                cross,
                source,
            )

    # ---- safety / general buckets ----
    if any(k in ic for k in ("休閒娛樂", "文化創意", "觀光", "餐飲", "廣播電視", "電影")):
        return (
            "12_傳統與內需服務",
            "博弈娛樂_觀光餐飲與文創",
            "B",
            "IC鏈休閒／文創／餐飲"[:35],
            cross,
            source,
        )
    if "電子商務" in ic and "人工智慧" not in ic:
        return (
            "12_傳統與內需服務",
            "博弈娛樂_觀光餐飲與文創",
            "B",
            "IC鏈電子商務／內容"[:35],
            cross,
            source,
        )
    if any(k in biz for k in ("電子支付", "票證")) or (
        "金融科技" in ic and "支付" in (biz + ind)
    ):
        return (
            "12_金融權值與電信防禦",
            "電子支付與一般金融服務",
            "B",
            "支付／金融服務"[:35],
            cross,
            source,
        )
    if "金融" in ic and "人工智慧" not in ic:
        return (
            "12_金融權值與電信防禦",
            "金控雙雄與泛壽險銀行",
            "B",
            "IC鏈金融"[:35],
            cross,
            source,
        )
    if any(k in ic for k in ("食品生技",)) or any(
        k in biz for k in ("保健食品", "紅麴", "益生菌")
    ):
        return (
            "09_生技醫療_新藥與醫美醫材",
            "保健食品與農業生技",
            "B",
            "保健／食品生技"[:35],
            cross,
            source,
        )
    if "製藥" in ic:
        if "原料" in ic or "CDMO" in biz.upper():
            sub = "CDMO委託開發製造與學名藥外銷"
        elif "新藥" in biz or "細胞" in ic or "再生醫療" in ic:
            sub = "指標新藥與細胞治療"
        else:
            sub = "高階醫材與隱形眼鏡"
        return ("09_生技醫療_新藥與醫美醫材", sub, "B", "IC鏈製藥／醫材"[:35], cross, source)
    if "醫療器材" in ic or "再生醫療" in ic:
        return (
            "09_生技醫療_新藥與醫美醫材",
            "高階醫材與隱形眼鏡",
            "B",
            "IC鏈醫材"[:35],
            cross,
            source,
        )
    if "印刷電路板" in ic:
        return (
            "10_消費電子_車用與光電被動元件",
            "一般PCB與傳統電子零組件",
            "A",
            "IC鏈PCB"[:35],
            cross,
            source,
        )
    if any(k in ic for k in ("被動元件", "連接器", "電腦週邊", "觸控面板", "平面顯示器")):
        if "車用" in ic or "汽車" in ic:
            sub = "電動車_車用電子與AM售後零組件"
        elif "面板" in ic or "顯示" in ic or "觸控" in ic:
            sub = "面板_驅動IC與被動元件"
        else:
            sub = "一般PCB與傳統電子零組件"
        return (
            "10_消費電子_車用與光電被動元件",
            sub,
            "B",
            "IC鏈電子零組件／週邊"[:35],
            cross,
            source,
        )

    # semiconductor general
    if "半導體" in ic:
        if "IC設計" in ic or "上游>IC設計" in ic:
            return (
                "05_半導體先進封裝_設備與記憶體",
                "一般IC設計與感測晶片",
                "B",
                "IC鏈IC設計"[:35],
                cross,
                source,
            )
        if "化學品" in ic or "光罩" in ic or "矽晶圓" in ic or "化學" in ic:
            return (
                "05_半導體先進封裝_設備與記憶體",
                "半導體特用化學與矽晶圓",
                "B",
                "IC鏈半導體材料"[:35],
                cross,
                source,
            )
        if "IC封裝測試" in ic or "封測" in ic:
            return (
                "05_半導體先進封裝_設備與記憶體",
                "記憶體製造_模組與封測",
                "B",
                "IC鏈封測"[:35],
                cross,
                source,
            )
        if "晶圓製造" in ic:
            return (
                "05_半導體先進封裝_設備與記憶體",
                "記憶體製造_模組與封測",
                "B",
                "IC鏈晶圓製造"[:35],
                cross,
                source,
            )
        if "IC通路" in ic:
            return (
                "10_消費電子_車用與光電被動元件",
                "一般PCB與傳統電子零組件",
                "C",
                "IC鏈IC通路"[:35],
                cross,
                source,
            )
        return (
            "05_半導體先進封裝_設備與記憶體",
            "一般IC設計與感測晶片",
            "C",
            "IC鏈半導體一般"[:35],
            cross,
            source,
        )

    # 一般通信網通 ≠ 太空AI（除非前面已命中「太空衛星」）
    if "通信網路" in ic or "通信" in ind:
        return (
            "10_消費電子_車用與光電被動元件",
            "一般PCB與傳統電子零組件",
            "B",
            "IC鏈／官方通信網通"[:35],
            cross,
            source,
        )

    if "自動化" in ic or "電機機械" in ind or "電機" in ic:
        return (
            "12_傳統與內需服務",
            "傳統製造_鋼鐵機械零件",
            "B",
            "自動化／電機機械（非明確機器人）"[:35],
            cross,
            source,
        )

    if any(k in ic for k in ("雲端運算", "軟體服務", "大數據", "區塊鏈")):
        # 無「人工智慧」節點＝不准掛 AI_Agent 熱門鏈
        return (
            "12_傳統與內需服務",
            "傳產其他_未歸屬科技鏈",
            "B",
            "IC鏈軟體／雲端（非AI熱門）"[:35],
            cross,
            source,
        )

    if any(k in ic for k in ("重電", "綠能", "油電", "電線", "儲能", "太陽能", "風電")):
        return (
            "08_重電_電網升級與綠能儲能",
            "綠能風電_太陽能與儲能案場",
            "B",
            "IC鏈綠能／油電"[:35],
            cross,
            source,
        )

    if any(k in ic for k in ("鋼鐵", "石化", "塑橡膠", "紡織", "水泥", "造紙", "建材", "營造")):
        if "鋼鐵" in ic:
            return ("11_航運_航空與防禦型傳產", "鋼鐵_塑化與營建資產", "B", "IC鏈鋼鐵／營建"[:35], cross, source)
        return (
            "12_傳統與內需服務",
            "傳統製造_塑化紡織建材",
            "B",
            "IC鏈傳產製造"[:35],
            cross,
            source,
        )
    if any(k in ic for k in ("航運", "交通運輸", "航空", "汽車")):
        if "汽車" in ic:
            return (
                "10_消費電子_車用與光電被動元件",
                "電動車_車用電子與AM售後零組件",
                "C",
                "IC鏈汽車"[:35],
                cross,
                source,
            )
        return ("11_航運_航空與防禦型傳產", "貨櫃與散裝航運", "B", "IC鏈航運運輸"[:35], cross, source)
    if "食品" in ic:
        return ("12_傳統與內需服務", "傳統內需_食品餐飲", "B", "IC鏈食品"[:35], cross, source)
    if "貿易百貨" in ic:
        return ("12_傳統與內需服務", "傳統內需_通路零售", "B", "IC鏈百貨貿易"[:35], cross, source)

    # industry fallback
    if any(k in ind for k in ("生技", "醫療")):
        return ("09_生技醫療_新藥與醫美醫材", "高階醫材與隱形眼鏡", "C", f"官方產業｜{ind}"[:35], cross, source)
    if any(k in ind for k in ("半導體",)):
        return (
            "05_半導體先進封裝_設備與記憶體",
            "一般IC設計與感測晶片",
            "C",
            f"官方產業｜{ind}"[:35],
            cross,
            source,
        )
    if any(k in ind for k in ("電子", "光電", "電腦", "通信")):
        return (
            "10_消費電子_車用與光電被動元件",
            "一般PCB與傳統電子零組件",
            "C",
            f"官方產業｜{ind}"[:35],
            cross,
            source,
        )
    if "電機" in ind:
        return (
            "12_傳統與內需服務",
            "傳統製造_鋼鐵機械零件",
            "C",
            f"官方產業｜{ind}"[:35],
            cross,
            source,
        )
    if any(k in ind for k in ("金融",)):
        return (
            "12_金融權值與電信防禦",
            "金控雙雄與泛壽險銀行",
            "C",
            f"官方產業｜{ind}"[:35],
            cross,
            source,
        )
    return (
        "12_傳統與內需服務",
        "傳產其他_未歸屬科技鏈",
        "C",
        f"底稿一般歸類｜{ind or name}"[:35],
        cross,
        source,
    )


def apply_batch(
    db_path: str,
    rows: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    ensure_safety_bucket_tags(db_path)
    _ensure_needs_source(db_path)
    # also ensure CREATE allows NEEDS — migrate done
    conn = _connect(db_path)
    applied = []
    skipped_manual = 0
    errors = 0
    try:
        # refresh migrate on this conn's schema via ensure
        for row in rows:
            sid = str(row.get("stock_id") or "").strip()
            if not sid:
                errors += 1
                continue
            man = conn.execute(
                "SELECT 1 FROM stock_tag_mapping WHERE stock_id=? AND is_manual_override=1 LIMIT 1",
                (sid,),
            ).fetchone()
            if man:
                skipped_manual += 1
                continue
            exists = conn.execute(
                "SELECT 1 FROM stock_tag_mapping WHERE stock_id=? LIMIT 1", (sid,)
            ).fetchone()
            if exists:
                # 已標（含他源）跳過
                skipped_manual += 1
                continue
            major, sub, grade, rat, cross, source = _decide(row)
            # hard block: 通信網路 must not land on 01 unless 太空衛星 already handled
            if major.startswith("01_") and "太空衛星" not in str(row.get("business_summary") or ""):
                major, sub, grade, rat, cross, source = (
                    "10_消費電子_車用與光電被動元件",
                    "一般PCB與傳統電子零組件",
                    "B",
                    "一般網通／非太空鏈",
                    [],
                    SRC_AGENT,
                )
            tid = ensure_tag(conn, major_sector=major, sub_sector=sub, tag_type=TAG_CORE)
            # allow NEEDS source in upsert — extend upsert if needed
            if source == SRC_NEEDS:
                # direct SQL insert to avoid upsert source check rejecting
                now = _now_iso()
                conn.execute(
                    """
                    INSERT INTO stock_tag_mapping(
                      stock_id, tag_id, purity_grade, is_primary, is_manual_override,
                      rationale, source, updated_at
                    ) VALUES (?,?,?,?,0,?,?,?)
                    """,
                    (sid, tid, grade, 1, rat[:35], source, now),
                )
                rc = "applied"
            else:
                rc = upsert_mapping(
                    conn,
                    stock_id=sid,
                    tag_id=tid,
                    purity_grade=grade,
                    is_primary=True,
                    is_manual_override=False,
                    rationale=rat,
                    source=SRC_AGENT,
                )
            if rc != "applied" and source != SRC_NEEDS:
                errors += 1
                continue
            for c in cross[:3]:
                cid = ensure_tag(
                    conn,
                    major_sector=c["major_sector"],
                    sub_sector=c["sub_sector"],
                    tag_type=TAG_CORE,
                )
                upsert_mapping(
                    conn,
                    stock_id=sid,
                    tag_id=cid,
                    purity_grade=c.get("purity_grade") or "C",
                    is_primary=False,
                    is_manual_override=False,
                    rationale=c.get("rationale") or "",
                    source=SRC_AGENT,
                )
            conn.execute(
                """
                INSERT INTO theme_tag_batch_progress(stock_id, last_tagged_at, last_source, last_ok, note)
                VALUES (?,?,?,?,?)
                ON CONFLICT(stock_id) DO UPDATE SET
                  last_tagged_at=excluded.last_tagged_at,
                  last_source=excluded.last_source,
                  last_ok=1,
                  note=excluded.note
                """,
                (sid, _now_iso(), source, 1, "phase_batch"),
            )
            applied.append(
                {
                    "stock_id": sid,
                    "name": row.get("name"),
                    "market": row.get("market"),
                    "major_sector": major,
                    "sub_sector": sub,
                    "purity_grade": grade,
                    "rationale": rat,
                    "cross_tags": cross,
                    "source": source,
                }
            )
        conn.commit()
    finally:
        conn.close()
    return {"applied_n": len(applied), "applied": applied, "skipped": skipped_manual, "errors": errors}


def progress(db_path: str) -> Dict[str, int]:
    conn = _connect(db_path)
    try:
        n = conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0]
        tagged = conn.execute(
            "SELECT COUNT(DISTINCT stock_id) FROM stock_tag_mapping"
        ).fetchone()[0]
        return {"stocks_n": n, "tagged": tagged, "untagged": n - tagged}
    finally:
        conn.close()


def sample_report(applied: List[Dict[str, Any]], n: int = 12) -> List[str]:
    hot = []
    for a in applied:
        maj = a["major_sector"]
        sub = a["sub_sector"]
        is_hot = False
        if maj.startswith("01_") or maj.startswith("02_") or maj.startswith("03_"):
            is_hot = True
        if maj.startswith("05_") and "CoWoS" in sub:
            is_hot = True
        if maj.startswith("07_") and "AI_Agent" in sub:
            is_hot = True
        if is_hot:
            hot.append(a)
    rest = [a for a in applied if a not in hot]
    random.seed(20261208)
    pick = hot[:n]
    if len(pick) < n:
        need = n - len(pick)
        pick.extend(random.sample(rest, min(need, len(rest))) if rest else [])
    lines = []
    for a in pick[:n]:
        cross = a.get("cross_tags") or []
        cross_txt = (
            "；".join(f"{c['sub_sector']}({c.get('purity_grade','C')})" for c in cross)
            if cross
            else "（無）"
        )
        lines.append(
            f"{a['stock_id']}｜{a['name']}｜{a['market']}｜{a['sub_sector']}｜{cross_txt}｜{a['purity_grade']}｜{a['rationale']}"
        )
    return lines


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", type=int, default=1, choices=[1, 2, 3])
    ap.add_argument("--batch-size", type=int, default=0, help="0=default by phase")
    ap.add_argument("--db", default="")
    args = ap.parse_args()
    db = args.db.strip() or get_db_path()
    default_size = {1: 150, 2: 250, 3: 250}[args.phase]
    size = int(args.batch_size) if args.batch_size > 0 else default_size
    ensure_safety_bucket_tags(db)
    _ensure_needs_source(db)
    cand = list_untagged(db, args.phase)
    batch = cand[:size]
    result = apply_batch(db, batch)
    prog = progress(db)
    out = {
        "phase": args.phase,
        "batch_size_requested": size,
        "batch_done": result["applied_n"],
        "candidates_left_in_phase": max(0, len(cand) - result["applied_n"]),
        "progress": prog,
        "sample_lines": sample_report(result["applied"], 12),
        "hot_n": sum(
            1
            for a in result["applied"]
            if a["major_sector"].startswith(("01_", "02_", "03_"))
            or ("CoWoS" in a["sub_sector"])
            or ("AI_Agent" in a["sub_sector"])
        ),
    }
    conn = _connect(db)
    try:
        out["seed_maps"] = conn.execute(
            "SELECT COUNT(*) FROM stock_tag_mapping WHERE source='SEED_YAML'"
        ).fetchone()[0]
    finally:
        conn.close()
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
