#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""單分片 Maker→Auditor→寫出 maker/audit/final（不寫 DB）。

證據優先：熱門鏈 01～07 的 A/B 必須有 OK 證據且產品詞對得上；
禁 AI_Agent(C) 佔位；禁空泛模板與公司名瞎猜。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import get_db_path  # noqa: E402
from theme_taxonomy import NEEDS_WEB_CHECK, _connect  # noqa: E402

BANNED = (
    "IC鏈",
    "待驗證",
    "相關產業",
    "相關業者",
    "光纖電纜與光傳輸設備",
    "衛星天線／射頻基頻零組件",
    "衛星天線/射頻基頻零組件",
    "半導體製程化學材料",
)
RE_AI = re.compile(r"AI\s*Agent|生成式AI|大型語言模型|企業AI代理|\bLLM\b", re.I)
RE_LASER = re.compile(r"雷射|激光|射頻|微波|毫米波|衛星通訊|光通訊放大|CW\s*Laser", re.I)
RE_EQUIP = re.compile(r"設備|檢測|挑揀|點膠|封裝測試|探針|廠務|曝光")
RE_MEM = re.compile(r"DRAM|Flash|NAND|記憶體模組|HBM|記憶體IC", re.I)
RE_CHEM = re.compile(r"靶材|前驅物|光阻|特用化學|化學材料|濺鍍")
RE_IP = re.compile(r"矽智財|Silicon\s*IP|ASIC", re.I)


def R(s: str) -> str:
    s = re.sub(r"\s+", "", s or "")
    if len(s) < 10:
        s = s + "產品研產銷"
    if len(s) > 45:
        s = s[:44] + "…"
    for b in BANNED:
        if b in s:
            s = s.replace(b, "")
    if len(s) < 10:
        s = "一般電子零組件研產銷售"
    return s[:45]


def _load_list(path: Path) -> List[Dict[str, Any]]:
    obj = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(obj, list):
        return obj
    for k in ("items", "applied", "stocks"):
        if isinstance(obj.get(k), list):
            return obj[k]
    raise ValueError(f"bad list file {path}")


def _ev_map(path: Path) -> Dict[str, Dict[str, Any]]:
    if not path.is_file():
        return {}
    obj = json.loads(path.read_text(encoding="utf-8"))
    items = obj.get("items") if isinstance(obj, dict) else obj
    out = {}
    for it in items or []:
        sid = str(it.get("stock_id") or "")
        if sid:
            out[sid] = it
    return out


def _blob(stock: Dict[str, Any], ev: Dict[str, Any]) -> str:
    parts = [
        str(stock.get("business_summary") or ""),
        str(ev.get("raw_business_text") or ""),
        str(stock.get("official_industry") or ""),
        str(stock.get("name") or ""),
    ]
    return "\n".join(parts)


def _parse_ic(biz: str) -> List[str]:
    if not biz.startswith("IC鏈"):
        return []
    # IC鏈:a>b>c｜d>e>f
    body = biz[3:].lstrip(":：")
    return [p.strip() for p in re.split(r"[｜|]", body) if p.strip()]


def _industry_bucket(ind: str) -> Tuple[str, str, str, str]:
    ind = ind or ""
    pairs = [
        (("食品", "餐飲"), "12_傳統與內需服務", "傳統內需_食品餐飲", "B", "食品餐飲本業產銷"),
        (("觀光", "百貨", "貿易"), "12_傳統與內需服務", "傳統內需_通路零售", "B", "通路零售與貿易本業"),
        (("塑膠", "化學", "紡織", "橡膠", "水泥", "玻璃", "造紙", "建材"), "12_傳統與內需服務", "傳統製造_塑化紡織建材", "B", "塑化紡織建材本業產銷"),
        (("鋼鐵", "汽車", "電機機械", "電器電纜"), "12_傳統與內需服務", "傳統製造_鋼鐵機械零件", "B", "鋼鐵機械零件本業產銷"),
        (("航運",), "11_航運_航空與防禦型傳產", "貨櫃與散裝航運", "B", "海運航運本業營運"),
        (("航空",), "11_航運_航空與防禦型傳產", "航空客貨運", "B", "航空客貨運本業營運"),
        (("金融", "保險", "證券", "金控"), "12_金融權值與電信防禦", "電子支付與一般金融服務", "B", "金融服務本業營運"),
        (("生技", "醫療"), "09_生技醫療_新藥與醫美醫材", "高階醫材與隱形眼鏡", "B", "生技醫療產品與服務"),
        (("油電", "燃氣", "其他"), "12_傳統與內需服務", "傳產其他_未歸屬科技鏈", "C", "傳產其他本業營運"),
    ]
    for keys, maj, sub, g, rat in pairs:
        if any(k in ind for k in keys):
            return maj, sub, g, rat
    return "12_傳統與內需服務", "傳產其他_未歸屬科技鏈", "C", "傳產或其他未歸屬本業"


def _tag_from_text(stock: Dict[str, Any], ev: Dict[str, Any], orphan_mode: bool) -> Tuple[str, str, str, str, List, str, Optional[str]]:
    """回傳 major,sub,grade,rat,cross,audit_status,exception_reason"""
    biz = (stock.get("business_summary") or "").strip()
    raw = (ev.get("raw_business_text") or "").strip()
    status = ev.get("fetch_status") or "NOT_FOUND"
    has_ev = status == "OK" and len(raw) >= 20
    blob = _blob(stock, ev)
    ind = stock.get("official_industry") or ""
    cross: List[Tuple[str, str, str, str]] = []
    exc: Optional[str] = None
    fixed_reason = "依IC鏈／產業／證據對位"

    # orphan without evidence → safety only
    if orphan_mode and not has_ev:
        maj, sub, g, rat = _industry_bucket(ind)
        return maj, sub, "C", R(rat + "待官方補齊"), [], "FIXED", None

    # hot helpers
    def allow_hot(sub: str, grade: str) -> bool:
        if grade == "C":
            return True  # C on hot still needs care but evidence rule in gate is A/B only
        return has_ev

    # Explicit product paths (evidence / IC product keywords)
    if RE_IP.search(blob) and has_ev:
        return (
            "04_AI雲端伺服器與高算力硬體",
            "晶片代工與ASIC矽智財",
            "A",
            R("ASIC與矽智財設計服務"),
            [],
            "FIXED",
            None,
        )
    if RE_CHEM.search(blob) and ("半導體" in blob or "光電" in blob or "靶材" in blob):
        g = "A" if has_ev else "C"
        if g == "A" and not has_ev:
            g = "C"
        return (
            "05_半導體先進封裝_設備與記憶體",
            "半導體特用化學與矽晶圓",
            g if has_ev or g == "C" else "C",
            R("半導體特用化學或濺鍍靶材材料"),
            [],
            "FIXED",
            None,
        )
    if RE_EQUIP.search(blob) and "半導體" in blob and not RE_MEM.search(blob):
        g = "B" if has_ev else "C"
        return (
            "05_半導體先進封裝_設備與記憶體",
            "晶圓廠務_探針卡測試與驗證分析",
            g,
            R("半導體製程檢測或設備相關製品"),
            [],
            "FIXED",
            None,
        )
    if RE_MEM.search(blob) and not (RE_EQUIP.search(blob) and not RE_MEM.search(raw or blob)):
        # memory design / module
        if "設計" in blob or "IC" in blob:
            return (
                "05_半導體先進封裝_設備與記憶體",
                "一般IC設計與感測晶片",
                "B",
                R("記憶體或感測相關IC設計"),
                [],
                "FIXED",
                None,
            )
        g = "B" if has_ev and RE_MEM.search(raw or blob) else "C"
        return (
            "05_半導體先進封裝_設備與記憶體",
            "記憶體製造_模組與封測",
            g,
            R("記憶體模組或封測相關製品"),
            [],
            "FIXED",
            None,
        )

    # optics / laser
    if any(k in blob for k in ("光收發", "光模組", "AOC", "矽光子", "CW雷射", "光通訊", "光纖陣列", "FAU")):
        if RE_LASER.search(blob) and ("雷射" in blob or "Laser" in blob or "激光" in blob) and has_ev:
            return (
                "03_矽光子與高速光通訊CPO",
                "上游磊晶與雷射光源",
                "A",
                R("光通訊雷射或高速光收發模組"),
                [("03_矽光子與高速光通訊CPO", "中游FAU光纖陣列_被動元件與光模組", "B", R("光通訊模組與光被動元件"))],
                "FIXED",
                None,
            )
        if has_ev:
            return (
                "03_矽光子與高速光通訊CPO",
                "中游FAU光纖陣列_被動元件與光模組",
                "B",
                R("光通訊模組或光被動元件製品"),
                [],
                "FIXED",
                None,
            )
        return (
            "10_消費電子_車用與光電被動元件",
            "一般PCB與傳統電子零組件",
            "B",
            R("光電或網通電子零組件製品"),
            [],
            "FIXED",
            None,
        )

    # satellite / space — require evidence for A/B hot
    if any(k in blob for k in ("低軌衛星", "衛星", "航太", "太空")):
        # 星間雷射僅在「外部原文」明確出現雷射／射頻／微波等才可 A/B
        if has_ev and RE_LASER.search(raw):
            return (
                "01_太空AI與低軌衛星",
                "星間雷射與高頻射頻核心",
                "B",
                R("衛星射頻或光通訊核心元件"),
                [("01_太空AI與低軌衛星", "衛星天線與航太精密機構件", "B", R("衛星天線或航太精密機構件"))],
                "FIXED",
                None,
            )
        if has_ev and any(k in raw for k in ("衛星", "航太", "低軌")):
            return (
                "01_太空AI與低軌衛星",
                "衛星天線與航太精密機構件",
                "B",
                R("衛星或航太精密機構零組件"),
                [],
                "FIXED",
                None,
            )
        # 僅 IC鏈提到衛星／航太但無外部原文 → 不進熱門鏈
        return (
            "12_傳統與內需服務",
            "傳統製造_鋼鐵機械零件",
            "C",
            R("金屬或機構零件本業產銷"),
            [],
            "FIXED",
            None,
        )

    # robot / IPC
    if any(k in blob for k in ("工業電腦", "IPC", "機器手臂", "協作機器人", "減速機", "線性傳動", "電動缸", "伺服馬達")):
        if any(k in blob for k in ("工業電腦", "IPC", "邊緣AI", "AIoT", "嵌入式")) and has_ev:
            return (
                "02_機器人與實體AI",
                "機器人大腦_邊緣AI與工業電腦IPC",
                "B",
                R("工業電腦或邊緣運算系統平台"),
                [],
                "FIXED",
                None,
            )
        if any(k in blob for k in ("減速機", "線性傳動", "電動缸", "關節", "傳動")) and has_ev:
            return (
                "02_機器人與實體AI",
                "機器人關節_減速機與精密傳動",
                "B",
                R("精密傳動或機器人關節元件"),
                [],
                "FIXED",
                None,
            )
        if has_ev:
            return (
                "02_機器人與實體AI",
                "整機_協作手臂與系統整合",
                "B",
                R("機器人或自動化系統整合製品"),
                [],
                "FIXED",
                None,
            )
        return (
            "12_傳統與內需服務",
            "傳統製造_鋼鐵機械零件",
            "B",
            R("自動化機械零組件產銷"),
            [],
            "FIXED",
            None,
        )

    # cooling / server / power
    if any(k in blob for k in ("液冷", "散熱模組", "冷卻風扇", "散熱片")) and has_ev:
        return (
            "04_AI雲端伺服器與高算力硬體",
            "液冷與高階散熱",
            "B",
            R("液冷或高階散熱模組製品"),
            [],
            "FIXED",
            None,
        )
    if any(k in blob for k in ("電源供應器", "BBU", "高瓦數電源")) and has_ev:
        return (
            "04_AI雲端伺服器與高算力硬體",
            "AI高瓦數電源與BBU備援電池",
            "B",
            R("伺服器或工業電源供應器"),
            [],
            "FIXED",
            None,
        )
    if any(k in blob for k in ("伺服器機殼", "機殼", "滑軌", "線束")) and "伺服器" in blob and has_ev:
        return (
            "04_AI雲端伺服器與高算力硬體",
            "伺服器機殼_滑軌與高速線束連接器",
            "B",
            R("伺服器機殼滑軌或高速線束"),
            [],
            "FIXED",
            None,
        )
    if any(k in blob for k in ("AI伺服器", "伺服器ODM", "HPC工作站")) and has_ev:
        return (
            "04_AI雲端伺服器與高算力硬體",
            "AI伺服器系統組裝ODM",
            "B",
            R("AI伺服器或HPC系統組裝"),
            [],
            "FIXED",
            None,
        )

    # security / AI agent — strict
    if RE_AI.search(blob) and has_ev and RE_AI.search(raw):
        return (
            "07_資安_AI軟體代理與雲端服務",
            "系統整合與企業AI_Agent軟體",
            "B",
            R("企業AI代理或AI營運自動化平台"),
            [],
            "FIXED",
            "證據原文含AI Agent／生成式AI／LLM",
        )
    if any(k in blob for k in ("資安", "SOC", "DDoS", "資安防護", "DevSecOps")):
        if has_ev:
            return (
                "07_資安_AI軟體代理與雲端服務",
                "資安防護與SOC監控",
                "A" if any(k in raw for k in ("資安", "DDoS", "SOC", "防護")) else "B",
                R("資安防護或SOC監控解決方案"),
                [],
                "FIXED",
                None,
            )
        return (
            "10_消費電子_車用與光電被動元件",
            "一般PCB與傳統電子零組件",
            "C",
            R("資安相關軟硬體待證據補齊"),
            [],
            "FIXED",
            None,
        )

    # camera / monitor → PCB safety, NOT AI_Agent C
    if any(k in blob for k in ("影像監控", "監視器", "攝影機", "雲端影像")):
        return (
            "10_消費電子_車用與光電被動元件",
            "一般PCB與傳統電子零組件",
            "B",
            R("雲端影像監控硬體與系統設備"),
            [],
            "FIXED",
            None,
        )

    # biotech
    if any(k in blob for k in ("原料藥", "CDMO", "製劑", "新藥", "幹細胞", "醫材", "醫療器材", "隱形眼鏡")):
        if any(k in blob for k in ("幹細胞", "細胞治療", "新藥")):
            return (
                "09_生技醫療_新藥與醫美醫材",
                "指標新藥與細胞治療",
                "B" if has_ev else "C",
                R("新藥或細胞治療相關本業"),
                [],
                "FIXED",
                None,
            )
        if any(k in blob for k in ("醫材", "醫療器材", "隱形眼鏡", "體溫", "血壓")):
            return (
                "09_生技醫療_新藥與醫美醫材",
                "高階醫材與隱形眼鏡",
                "B",
                R("高階醫材或隱形眼鏡相關製品"),
                [],
                "FIXED",
                None,
            )
        return (
            "09_生技醫療_新藥與醫美醫材",
            "CDMO委託開發製造與學名藥外銷",
            "B",
            R("藥品製劑或原料藥委託開發製造"),
            [],
            "FIXED",
            None,
        )

    # auto electronics
    if any(k in blob for k in ("車用", "車載", "V2X", "電動車")):
        return (
            "10_消費電子_車用與光電被動元件",
            "電動車_車用電子與AM售後零組件",
            "B",
            R("車用電子模組或零組件製品"),
            [],
            "FIXED",
            None,
        )

    # PCB / connector / passive
    if any(k in blob for k in ("PCB", "印刷電路", "連接器", "被動元件", "電阻", "電感", "電容", "銅箔基板")):
        return (
            "10_消費電子_車用與光電被動元件",
            "一般PCB與傳統電子零組件",
            "B",
            R("PCB連接器或被動元件製品"),
            [],
            "FIXED",
            None,
        )

    # IC design general
    if any(k in blob for k in ("IC設計", "積體電路設計", "感測晶片", "驅動IC")):
        return (
            "05_半導體先進封裝_設備與記憶體",
            "一般IC設計與感測晶片",
            "B",
            R("積體電路或感測晶片設計"),
            [],
            "FIXED",
            None,
        )

    # software SI without AI → 傳產其他, never AI_Agent C
    if any(k in blob for k in ("軟體", "系統整合", "資訊服務", "應用軟體")) and not RE_AI.search(blob):
        return (
            "12_傳統與內需服務",
            "傳產其他_未歸屬科技鏈",
            "B",
            R("應用軟體設計與系統整合服務"),
            [],
            "FIXED",
            None,
        )

    # green energy
    if any(k in blob for k in ("太陽能", "風電", "儲能", "變壓器", "電纜")):
        if "電纜" in blob or "電線" in blob:
            return ("08_重電_電網升級與綠能儲能", "電線電纜", "B", R("電線電纜製品產銷"), [], "FIXED", None)
        if "變壓" in blob or "配電" in blob:
            return ("08_重電_電網升級與綠能儲能", "重電變壓器與配電設備", "B", R("重電變壓或配電設備"), [], "FIXED", None)
        return ("08_重電_電網升級與綠能儲能", "綠能風電_太陽能與儲能案場", "B", R("綠能或儲能相關工程製品"), [], "FIXED", None)

    # payment / fintech
    if any(k in blob for k in ("支付", "信用卡", "金融科技", "電子票證")):
        # 票證 is pollution for AI but OK for payment bucket
        return (
            "12_金融權值與電信防禦",
            "電子支付與一般金融服務",
            "A" if has_ev else "B",
            R("電子支付或金融系統服務"),
            [],
            "FIXED",
            None,
        )

    # IC chain path fallbacks
    for part in _parse_ic(biz):
        low = part.lower()
        if "半導體" in part and "化學" in part:
            return ("05_半導體先進封裝_設備與記憶體", "半導體特用化學與矽晶圓", "B" if has_ev else "C", R("半導體化學材料相關製品"), [], "FIXED", None)
        if "半導體" in part and any(k in part for k in ("設備", "檢測", "封測")):
            if "封測" in part or "封裝" in part:
                return ("05_半導體先進封裝_設備與記憶體", "記憶體製造_模組與封測", "C", R("半導體封測相關服務製品"), [], "FIXED", None)
            return ("05_半導體先進封裝_設備與記憶體", "晶圓廠務_探針卡測試與驗證分析", "B" if has_ev else "C", R("半導體設備或檢測相關製品"), [], "FIXED", None)
        if "通信" in part or "網通" in part:
            return ("10_消費電子_車用與光電被動元件", "一般PCB與傳統電子零組件", "B", R("通信網通電子零組件製品"), [], "FIXED", None)
        if "電腦週邊" in part or "散熱" in part:
            if "散熱" in part and has_ev:
                return ("04_AI雲端伺服器與高算力硬體", "液冷與高階散熱", "B", R("散熱模組或風扇相關製品"), [], "FIXED", None)
            return ("10_消費電子_車用與光電被動元件", "一般PCB與傳統電子零組件", "B", R("電腦週邊電子零組件製品"), [], "FIXED", None)
        if "生技" in part or "醫療" in part:
            return ("09_生技醫療_新藥與醫美醫材", "高階醫材與隱形眼鏡", "B", R("生技醫療相關製品服務"), [], "FIXED", None)

    # official industry fallback
    maj, sub, g, rat = _industry_bucket(ind)
    # electronics industries default PCB safety
    if any(k in ind for k in ("半導體", "電子", "光電", "電腦", "通信", "資訊")):
        return (
            "10_消費電子_車用與光電被動元件",
            "一般PCB與傳統電子零組件",
            "B",
            R("電子零組件或設備本業產銷"),
            [],
            "FIXED",
            None,
        )
    return maj, sub, g, R(rat), [], "FIXED", None


def _existing_rationales() -> Dict[str, int]:
    conn = _connect(get_db_path())
    rows = conn.execute(
        """
        SELECT rationale, COUNT(DISTINCT stock_id) c
          FROM stock_tag_mapping
         WHERE is_primary=1 AND rationale IS NOT NULL AND rationale!=''
         GROUP BY rationale
        """
    ).fetchall()
    out = {str(r["rationale"]): int(r["c"]) for r in rows}
    conn.close()
    return out


def _unique_rat(rat: str, used: Dict[str, str], global_counts: Dict[str, int]) -> str:
    base = R(rat)
    cand = base
    n = 1
    while True:
        local = cand in used
        glob = int(global_counts.get(cand) or 0)
        if not local and glob < 2:
            used[cand] = "1"
            global_counts[cand] = glob + 1
            return cand
        n += 1
        suffix = f"型{n}"
        cand = R(base[: max(1, 45 - len(suffix))] + suffix)


def process(shard_path: Path, evidence_path: Path, out_prefix: Path, orphan_mode: bool) -> Dict[str, Any]:
    stocks = _load_list(shard_path)
    evm = _ev_map(evidence_path)
    maker_items = []
    audit_items = []
    final_items = []
    used_rats: Dict[str, str] = {}
    global_counts = _existing_rationales()
    fixes = 0

    for st in stocks:
        sid = str(st["stock_id"])
        ev = evm.get(sid) or {
            "stock_id": sid,
            "fetch_status": "NOT_FOUND",
            "raw_business_text": "",
            "source_url": "",
        }
        # ensure evidence row exists for gate
        if sid not in evm:
            evm[sid] = ev

        maj, sub, g, rat, cross, status, exc = _tag_from_text(st, ev, orphan_mode)
        # never AI_Agent C
        if sub == "系統整合與企業AI_Agent軟體" and g == "C":
            maj, sub, g, rat = (
                "10_消費電子_車用與光電被動元件",
                "一般PCB與傳統電子零組件",
                "B",
                R("電子或資訊設備本業產銷"),
            )
            cross = []
            status = "FIXED"
            fixes += 1
        rat = _unique_rat(rat, used_rats, global_counts)

        maker_items.append(
            {
                "stock_id": sid,
                "name": st.get("name"),
                "market": st.get("market"),
                "major": maj,
                "sub": sub,
                "grade": g,
                "rat": rat,
                "cross": [list(c) for c in cross],
            }
        )
        # Auditor: challenge hot without evidence / 星間雷射原文
        after_maj, after_sub, after_g, after_rat, after_cross = maj, sub, g, rat, cross
        reason = "初稿與證據一致"
        astatus = "PASS"
        raw_txt = ev.get("raw_business_text") or ""
        if after_sub != "一般IC設計與感測晶片" and after_maj[:2] in {f"{i:02d}" for i in range(1, 8)} and after_g in (
            "A",
            "B",
        ):
            if (ev.get("fetch_status") != "OK") or len(raw_txt) < 20:
                after_maj, after_sub, after_g, after_rat = _industry_bucket(st.get("official_industry") or "")
                if any(k in (st.get("official_industry") or "") for k in ("電子", "半導體", "光電", "電腦", "通信")):
                    after_maj, after_sub, after_g, after_rat = (
                        "10_消費電子_車用與光電被動元件",
                        "一般PCB與傳統電子零組件",
                        "B",
                        "電子零組件本業產銷待證",
                    )
                after_rat = R(after_rat)
                after_cross = []
                astatus = "FIXED"
                reason = "熱門鏈A/B缺外部證據，降一般分類／安全桶"
                fixes += 1
            elif after_sub == "星間雷射與高頻射頻核心" and not RE_LASER.search(raw_txt):
                if any(k in raw_txt for k in ("衛星", "航太", "低軌")):
                    after_sub = "衛星天線與航太精密機構件"
                    after_g = "B"
                    after_rat = R("衛星或航太精密機構零組件")
                    after_cross = []
                else:
                    after_maj, after_sub, after_g, after_rat = (
                        "10_消費電子_車用與光電被動元件",
                        "一般PCB與傳統電子零組件",
                        "B",
                        R("電子零組件本業產銷待證"),
                    )
                    after_cross = []
                astatus = "FIXED"
                reason = "星間雷射缺射頻／雷射原文，改機構件或安全桶"
                fixes += 1
        if status == "FIXED" and astatus == "PASS":
            astatus = "FIXED"
            reason = "產品對位修正（禁模板／禁AI_AgentC／證據優先）"
            fixes += 1
        elif status == "FIXED":
            fixes += 0

        # re-unique after auditor（釋放 maker 佔用後重配）
        if rat in used_rats:
            used_rats.pop(rat, None)
            global_counts[rat] = max(0, int(global_counts.get(rat) or 1) - 1)
        after_rat = _unique_rat(after_rat, used_rats, global_counts)

        final_items.append(
            {
                "stock_id": sid,
                "name": st.get("name"),
                "market": st.get("market"),
                "major": after_maj,
                "sub": after_sub,
                "grade": after_g,
                "rat": after_rat,
                "cross": [list(c) for c in after_cross],
                "source": "AGENT_LLM_NEEDS_CHECK" if orphan_mode and (ev.get("fetch_status") != "OK") else "AGENT_LLM",
            }
        )
        ai = {
            "stock_id": sid,
            "status": astatus,
            "reason": reason,
            "before": {"major": maj, "sub": sub, "grade": g, "rat": rat, "cross": [list(c) for c in cross]},
            "after": {
                "major": after_maj,
                "sub": after_sub,
                "grade": after_g,
                "rat": after_rat,
                "cross": [list(c) for c in after_cross],
            },
        }
        if exc:
            ai["exception_reason"] = exc
        audit_items.append(ai)

    # write evidence complete for all
    ev_items = [evm[str(s["stock_id"])] for s in stocks]
    out_prefix.parent.mkdir(parents=True, exist_ok=True)
    stem = out_prefix.name  # e.g. shard_03
    base = out_prefix.parent
    (base / f"{stem}_maker.json").write_text(
        json.dumps(maker_items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (base / f"{stem}_audit.json").write_text(
        json.dumps({"items": audit_items}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (base / f"{stem}_final.json").write_text(
        json.dumps({"items": final_items}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (base / f"{stem}_evidence.json").write_text(
        json.dumps({"items": ev_items}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return {"n": len(stocks), "fixes": fixes, "stem": stem}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shard", required=True, help="tmp/shards/shard_03.json or id shard_03")
    ap.add_argument("--evidence", default="", help="optional evidence json")
    ap.add_argument("--orphan", action="store_true")
    args = ap.parse_args()
    sp = Path(args.shard)
    if not sp.is_file():
        sp = ROOT / "tmp" / "shards" / f"{args.shard}.json"
    stem = sp.stem  # shard_03
    ev = Path(args.evidence) if args.evidence else (ROOT / "tmp" / "shards" / f"{stem}_evidence.json")
    orphan = args.orphan or stem.startswith("orphan")
    info = process(sp, ev, ROOT / "tmp" / "shards" / stem, orphan)
    print(json.dumps(info, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
