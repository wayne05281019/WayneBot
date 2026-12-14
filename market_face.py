# -*- coding: utf-8 -*-
"""市場別與產業標籤、風控閘門。圖卡頂部與健檢卡狀態走這裡。"""
from __future__ import annotations

from typing import Any, Mapping, Optional

_MARKET_ZH = {
    "TW": "上市",
    "TSE": "上市",
    "TWSE": "上市",
    "上市": "上市",
    "TWO": "上櫃",
    "TPEX": "上櫃",
    "OTC": "上櫃",
    "ROCO": "上櫃",
    "上櫃": "上櫃",
    "EM": "興櫃",
    "EMERGING": "興櫃",
    "ROTC": "興櫃",
    "興櫃": "興櫃",
}

RISK_GATE_LABEL = "減碼／觀望（風控觸發）"
# 短線操作定調。健檢卡策略列、溫度表今日態度共用這一句。
SHORT_RISK_LINE = "短線先降風險，空手勿追"
RISK_GATE_TIP = SHORT_RISK_LINE + "。觀察 {support} 爆量撐與劇本分界"


def market_zh(code: Any) -> str:
    raw = str(code or "").strip()
    if not raw:
        return ""
    return _MARKET_ZH.get(raw.upper(), _MARKET_ZH.get(raw, raw if raw in ("上市", "上櫃", "興櫃") else ""))


def render_market_industry_badges(stock: Optional[Mapping[str, Any]]) -> str:
    """[市場別]｜[產業鏈主類]｜[產業鏈細類]。沒有的段不留空柱。"""
    src = dict(stock or {})
    market = market_zh(src.get("market") or src.get("market_type") or src.get("listing"))
    chain = str(src.get("chain") or src.get("fine_chain") or "").strip()
    fine = str(src.get("fine") or src.get("finest") or src.get("fine_finest") or "").strip()
    industry = str(src.get("industry") or "").strip()
    if not chain and not fine and "-" in industry:
        chain, fine = [p.strip() for p in industry.split("-", 1)]
    elif not fine:
        fine = industry
    parts = [p for p in (market, chain, fine) if p and p not in ("—",)]
    # 細類不要再重複主類
    if len(parts) >= 2 and parts[-1] == parts[-2]:
        parts = parts[:-1]
    return "｜".join(parts)


def risk_gate_active(pct: Any = None, market_headwind: bool = False) -> bool:
    """單日跌超過 5%，或大盤逆風閘門開著。"""
    try:
        if pct is not None and float(pct) <= -5.0:
            return True
    except (TypeError, ValueError):
        pass
    return bool(market_headwind)


def risk_gate_tip(support: Any = None) -> str:
    if support is None:
        bit = "大量撐"
    else:
        try:
            x = float(support)
            bit = f"{x:.0f}" if abs(x - round(x)) < 1e-6 else f"{x:.1f}"
        except (TypeError, ValueError):
            bit = str(support)
    return RISK_GATE_TIP.format(support=bit)


def glue_pct(text: str) -> str:
    """數字與 % 之間用不換行空格，手機窄寬不准在 % 前斷行。"""
    import re

    raw = str(text or "")
    return re.sub(r"(\d)\s*%", lambda m: m.group(1) + "\u00a0%", raw)


def compose_lookup_push(conclusion: str, levels: str, tape: str) -> str:
    """文字推播三段：結論與風控、關鍵價位、量能與大盤（量能段最多兩行）。"""
    def _clean(block: str) -> str:
        lines = []
        for raw in str(block or "").splitlines():
            line = raw.strip()
            if not line:
                continue
            kept = []
            skip = False
            for old in lines:
                if line in old or old in line:
                    if len(line) > len(old):
                        continue
                    skip = True
                    break
                kept.append(old)
            if skip:
                continue
            lines = [old for old in lines if old not in line]
            lines.append(line)
        return "\n".join(lines)

    tape_lines = [ln for ln in _clean(tape).splitlines() if ln][:2]
    parts = [
        "結論與風控閘門\n" + _clean(conclusion),
        "關鍵多空價位\n" + _clean(levels),
        "量能與大盤環境\n" + "\n".join(tape_lines),
    ]
    return "\n\n".join(p for p in parts if not p.endswith("\n") or True)
