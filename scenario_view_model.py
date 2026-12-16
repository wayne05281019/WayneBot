# -*- coding: utf-8 -*-
"""情境預估唯一只讀視圖。波浪算完、下筆之前組好，圖與說明只讀這一份。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple


@dataclass(frozen=True)
class ScriptPath:
    name: str
    probability: int
    trigger: str
    prices: str
    discipline: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "probability": int(self.probability),
            "trigger": self.trigger,
            "prices": self.prices,
            "discipline": self.discipline,
        }


@dataclass(frozen=True)
class ScenarioViewModel:
    industry_line: str
    market_zh: str
    official_industry: str
    fine_chain: str
    primary_theme: str
    cause: str
    scripts: Tuple[ScriptPath, ...]
    entry: str
    period: str
    defense: Optional[float]
    invalidation: Optional[float]
    prev_close: float
    last_close: float
    change_pts: float
    change_pct: float
    sub_tf: str
    bars_n: int
    risk_hot: bool
    risk_alerts: Tuple[str, ...] = field(default_factory=tuple)
    lead_family: str = ""
    lead_prob: int = 0
    structure_code: str = ""
    proofs: Tuple[str, ...] = field(default_factory=tuple)
    intent: str = ""
    buy_zone: str = ""
    win_rate: int = 0
    wait_days: int = 0
    up_pct: float = 0.0
    down_pct: float = 0.0
    regime: str = ""
    midway_plan: str = ""
    sub_progress: str = ""
    resonance: str = ""
    rr: float = 0.0
    bear_note: str = ""
    pattern_code: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "industry_line": self.industry_line,
            "market_zh": self.market_zh,
            "official_industry": self.official_industry,
            "fine_chain": self.fine_chain,
            "primary_theme": self.primary_theme,
            "cause": self.cause,
            "scripts": [s.to_dict() for s in self.scripts],
            "entry": self.entry,
            "period": self.period,
            "defense": self.defense,
            "invalidation": self.invalidation,
            "prev_close": self.prev_close,
            "last_close": self.last_close,
            "change_pts": self.change_pts,
            "change_pct": self.change_pct,
            "sub_tf": self.sub_tf,
            "bars_n": self.bars_n,
            "risk_hot": self.risk_hot,
            "risk_alerts": list(self.risk_alerts),
            "lead_family": self.lead_family,
            "lead_prob": self.lead_prob,
            "structure_code": self.structure_code,
            "proofs": list(self.proofs),
            "intent": self.intent,
            "buy_zone": self.buy_zone,
            "win_rate": self.win_rate,
            "wait_days": self.wait_days,
            "up_pct": self.up_pct,
            "down_pct": self.down_pct,
            "regime": self.regime,
            "midway_plan": self.midway_plan,
            "sub_progress": self.sub_progress,
            "resonance": self.resonance,
            "rr": self.rr,
            "bear_note": self.bear_note,
            "pattern_code": self.pattern_code,
        }


def _f(raw: Any) -> float:
    try:
        return float(raw or 0)
    except (TypeError, ValueError):
        return 0.0


def _px(v: float) -> str:
    if v <= 0:
        return "—"
    return f"{v:.2f}" if v < 1000 else f"{v:.1f}"


def _spread_probs(a: int, b: int, c: int) -> Tuple[int, int, int]:
    vals = [int(a), int(b), int(c)]
    if max(vals) - min(vals) >= 8 and sum(vals) == 100:
        return vals[0], vals[1], vals[2]
    # 近乎均分沒有資訊。用序位拉開，仍合計 100。
    vals = [46, 32, 22]
    return vals[0], vals[1], vals[2]


def _period_line(sub_tf: str, n_bars: int) -> str:
    n = max(int(n_bars or 0), 0)
    if sub_tf == "30m" and n:
        return f"週期：日K定大級別 → 30分K近{n}根確認轉折"
    if sub_tf == "60m" and n:
        return f"週期：日K定大級別 → 60分K近{n}根確認轉折"
    if n:
        return f"週期：日K定大級別 → 分K近{n}根確認轉折"
    return "週期：日K定大級別 → 分K未齊，只以日K確認轉折"


def _entry_line(res: Any, risk: Dict[str, Any]) -> str:
    from unified_wave_contract import entry_discipline

    return entry_discipline(res, risk)


def _cause_line(res: Any, last: Dict[str, float]) -> str:
    face = getattr(res, "face", None) or {}
    wave = str(getattr(getattr(res, "active", None), "wave_name", "") or getattr(res, "title_badge", "") or "浪位未定")
    o, h, lo, c = last["open"], last["high"], last["low"], last["close"]
    vol = last.get("volume") or 0
    live = bool(face.get("is_live")) or bool(last.get("is_live"))
    px_word = "現價" if live else "收"
    fact = f"今開{_px(o)} 高{_px(h)} 低{_px(lo)} {px_word}{_px(c)}"
    if vol:
        fact += f" 量{vol:,.0f}張"
    prior = 0.0
    for lab, piv in getattr(res, "major_pivots", None) or []:
        if str(lab).startswith("(3)") or "前高" in str(lab):
            prior = max(prior, _f(getattr(piv, "price", 0)))
    if prior and h > prior and c < prior:
        fact += f"；盤中過前高{_px(prior)}未站穩"
    elif str(face.get("live_k") or ""):
        fact += "；" + str(face.get("live_k"))
    return f"前因：{wave}。{fact}"


def _scripts(res: Any, probs: Tuple[int, int, int], defense: float, invalid: float, last_c: float) -> Tuple[ScriptPath, ...]:
    face = getattr(res, "face", None) or {}
    raw = list(face.get("scripts") or [])
    names = ("劇本甲", "劇本乙", "劇本丙")
    dual = getattr(res, "dual_scenario", None)
    primary = getattr(dual, "primary", None) if dual is not None else None
    alt = getattr(dual, "alternate", None) if dual is not None else None
    targets = list(getattr(primary, "target_prices", None) or [])
    alt_tg = list(getattr(alt, "target_prices", None) or [])
    t_main = _f(targets[0]) if targets else 0.0
    t_alt = _f(alt_tg[0]) if alt_tg else 0.0
    defaults = (
        (f"收盤站上{_px(t_main)}" if t_main else "收盤站穩前高", f"目標{_px(t_main)}｜防守{_px(defense)}", "收盤確認才切主路徑"),
        (f"卡在{_px(defense)}與{_px(t_main or last_c)}之間", f"上{_px(t_main or last_c)}｜下守{_px(defense)}", "區間不追，等收盤"),
        (f"收盤跌破{_px(invalid or defense)}", f"失效{_px(invalid)}｜防守{_px(defense)}", "破失效減碼，不摸"),
    )
    out: List[ScriptPath] = []
    for i, name in enumerate(names):
        if i < len(raw) and len(raw[i]) >= 2:
            title = str(raw[i][0] or name)
            trigger = str(raw[i][1] or defaults[i][0])
            prices = str(raw[i][2] if len(raw[i]) > 2 else defaults[i][1])
            rule = str(raw[i][3] if len(raw[i]) > 3 else defaults[i][2])
            if not prices.strip():
                prices = defaults[i][1]
            if not rule.strip():
                rule = defaults[i][2]
            label = title.split("〔")[0]
            if not str(label).startswith("劇本"):
                label = name
        else:
            label = name
            trigger, prices, rule = defaults[i]
        out.append(ScriptPath(label, probs[i], trigger, prices, rule))
    return tuple(out)


def build_scenario_view(
    res: Any,
    *,
    db_path: str,
    stock_id: str,
    quote_source: str = "",
    sub_tf: str = "",
    bars_n: int = 0,
    prev_close: float = 0.0,
    last_bar: Optional[Dict[str, float]] = None,
    card: Optional[Dict[str, Any]] = None,
) -> ScenarioViewModel:
    from cross_card_risk import build_cross_card_risk_state
    from industry_fine import resolve_unified_industry_identity, unified_industry_header

    ident = resolve_unified_industry_identity(db_path, stock_id, quote_source=quote_source)
    line = unified_industry_header(ident)
    last = dict(last_bar or {})
    last_c = _f(last.get("close"))
    prev = _f(prev_close)
    chg_pts = last_c - prev if prev and last_c else 0.0
    chg_pct = (chg_pts / prev * 100.0) if prev else 0.0
    plan = getattr(res, "plan", None)
    defense = _f(getattr(plan, "trail_stop", None))
    invalid = _f(getattr(res, "invalidation_price", None))
    face = getattr(res, "face", None) or {}
    audit = face.get("audit") or {}
    risk = build_cross_card_risk_state(card, scenario_audit=audit if isinstance(audit, dict) else None)
    probs_raw = tuple((audit.get("script_probs") or (34, 33, 33))[:3])
    while len(probs_raw) < 3:
        probs_raw = tuple(list(probs_raw) + [0])
    probs = _spread_probs(int(probs_raw[0]), int(probs_raw[1]), int(probs_raw[2]))
    from unified_wave_contract import build_contract

    contract = build_contract(res, None, last_c=last_c)
    zone = f"{contract.buy_low:.2f}～{contract.buy_high:.2f}" if contract.buy_low and contract.buy_high else ""
    return ScenarioViewModel(
        industry_line=line,
        market_zh=str(ident.get("market_zh") or ""),
        official_industry=str(ident.get("official_industry") or ""),
        fine_chain=str(ident.get("fine_chain") or ""),
        primary_theme=str(ident.get("primary_theme") or ""),
        cause=_cause_line(res, last),
        scripts=_scripts(res, probs, defense, invalid, last_c),
        entry=_entry_line(res, risk),
        period=_period_line(sub_tf, bars_n),
        defense=defense or None,
        invalidation=invalid or None,
        prev_close=prev,
        last_close=last_c,
        change_pts=chg_pts,
        change_pct=chg_pct,
        sub_tf=str(sub_tf or ""),
        bars_n=int(bars_n or 0),
        risk_hot=bool(risk.get("hot")),
        risk_alerts=tuple(str(x) for x in (risk.get("alerts") or [])),
        lead_family=contract.family,
        lead_prob=int(contract.probability),
        structure_code=contract.structure_code,
        proofs=tuple(contract.proofs),
        intent=contract.intent,
        buy_zone=zone,
        win_rate=int(contract.win_rate),
        wait_days=int(contract.wait_days),
        up_pct=float(contract.up_pct),
        down_pct=float(contract.down_pct),
        regime=contract.regime,
        midway_plan=contract.midway_plan,
        sub_progress=contract.sub_progress,
        resonance=contract.resonance,
        rr=float(contract.rr),
        bear_note=contract.bear_note,
        pattern_code=contract.pattern_code,
    )
