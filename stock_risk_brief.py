# -*- coding: utf-8 -*-
"""確定性白話切入引擎。只組已算完物件，不重算浪、不呼叫 disposition_for。gate 固定 hint_only。"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

GATE = "hint_only"
BANNED = ("一" + "線", "二" + "線", "機" + "率", "勝" + "率")
T4_CODES = {
    "DISPOSITION_RANGE", "LIQUIDITY_FROZEN", "EX_RIGHTS_RESET", "INSUFFICIENT_DATA",
    "V_TOP", "HS_TOP", "BROKEN_TOP", "DOUBLE_TOP", "TRIPLE_TOP",
    "IMPULSE_BEAR", "PANIC_CAPITULATION", "APPROACHING_DOWN_BREAKOUT",
}
# 這幾類只代表暫避，本身沒有空方方向。
NEUTRAL_T4_CODES = {"DISPOSITION_RANGE", "LIQUIDITY_FROZEN", "EX_RIGHTS_RESET", "INSUFFICIENT_DATA"}
FLOW_GOOD_STATES = {"ignite", "buildup", "safe_haven"}
FLOW_GOOD_WORDS = ("啟動", "擴散", "蓄勢", "避風港", "輪入", "流入", "點火", "升溫")
FLOW_WEAK_WORDS = ("降溫", "一般", "輪出", "輸出", "流出", "退潮", "計算中", "換手", "轉弱", "過熱")
# 台股全市場單日成交量遠低於 1 億張；指數日量到這個量級就是以股為單位。
INDEX_SHARE_SCALE = 1e8
T3_CODES = {"PARABOLIC_RUN"}
T3_TAGS = {"PARABOLIC_EXHAUST_WARN", "W4_TO_5_EXHAUST_WARN"}
BULL_SETUPS = {"WAVE_2_TO_3", "WAVE_4_TO_5", "BREAKOUT_READY", "BOTTOM_REBOUND"}
SHRINK_VS_PEAK = 0.55
SHRINK_VS_MV5 = 0.65
FLOOR_PCT = 0.03
OVERHEAT_6D = 0.32
LIMIT_UP = 0.095
MA20_BIAS = 0.20
SHORT_DEF_PCT = 0.08
RR1_MIN = 1.5
LOW_PE = 15.0


def _num(value: Any) -> Optional[float]:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num:
        return None
    return num


def _map(obj: Any) -> Dict[str, Any]:
    if obj is None:
        return {}
    if isinstance(obj, Mapping):
        return dict(obj)
    to_dict = getattr(obj, "to_dict", None)
    if callable(to_dict):
        try:
            got = to_dict()
            if isinstance(got, Mapping):
                return dict(got)
        except Exception:
            pass
    out = {}
    for key in ("pe", "shown_pe", "ps", "diagnosis_zh", "stage", "stage_zh", "primary_code", "direction"):
        if hasattr(obj, key):
            out[key] = getattr(obj, key)
    return out


def _clean(text: str) -> str:
    out = str(text or "").strip()
    for bad in BANNED:
        out = out.replace(bad, "")
    return out


def _ohlc_bars(payload: Mapping[str, Any]) -> List[Dict[str, Any]]:
    bars = list(payload.get("bars_daily") or [])
    out = []
    for bar in bars:
        ohlc = bar.get("ohlc_adj") or bar.get("ohlc_raw") or bar
        close = _num(ohlc.get("c") if isinstance(ohlc, Mapping) else None)
        if close is None:
            close = _num(ohlc.get("close") if isinstance(ohlc, Mapping) else None)
        high = _num(ohlc.get("h") if isinstance(ohlc, Mapping) else None)
        if high is None:
            high = _num(ohlc.get("high") if isinstance(ohlc, Mapping) else None)
        low = _num(ohlc.get("l") if isinstance(ohlc, Mapping) else None)
        if low is None:
            low = _num(ohlc.get("low") if isinstance(ohlc, Mapping) else None)
        vol = _num(bar.get("volume"))
        out.append({"c": close, "h": high, "l": low, "v": vol})
    return [b for b in out if b.get("c") is not None]


def _is_index(meta: Mapping[str, Any]) -> bool:
    return bool(meta.get("is_index")) or str(meta.get("market") or "").lower() == "index"


def _index_lots(vol: Optional[float]) -> Optional[float]:
    """指數日量統一成張：以股記錄的來源先除以 1000。"""
    if vol is None:
        return None
    return vol / 1000.0 if vol >= INDEX_SHARE_SCALE else vol


def _volume_text(lots: int, *, index: bool) -> str:
    if index and lots >= 10000:
        return f"{lots / 10000.0:.1f}萬張"
    return f"{lots}張"


def _flow_advantage(industry: Mapping[str, Any]) -> Optional[str]:
    """只有資金轉強的產業狀態才算優勢；降溫、一般、計算中與換手都不列。"""
    state = str(industry.get("flow_state") or "")
    flow_zh = str(industry.get("flow_state_zh") or "")
    rot = str(industry.get("chain_rotation_zh") or "")
    if state in ("rotate_out", "neutral") or flow_zh == "rotate_out":
        return None
    if any(w in flow_zh for w in FLOW_WEAK_WORDS):
        return None
    if rot and not any(w in rot for w in FLOW_WEAK_WORDS) and any(w in rot for w in FLOW_GOOD_WORDS):
        return rot
    if flow_zh and (state in FLOW_GOOD_STATES or any(w in flow_zh for w in FLOW_GOOD_WORDS)):
        return f"產業鏈{flow_zh}"
    return None


def _guard_text(close: Optional[float], guard: float, *, bear: bool, neutral: bool) -> str:
    """依現價與價位的實際上下關係敘述。"""
    if close is None:
        return f"反彈受壓於空方防守價{guard:g}（站回前不做多）" if bear else f"收盤需守短線防守價{guard:g}"
    if bear:
        if close > guard:
            return f"現價已站上空方防守價{guard:g}，空方壓力待確認"
        return f"反彈受壓於空方防守價{guard:g}（站回前不做多）"
    if close < guard:
        return f"現價低於短線防守價{guard:g}，站回前先觀察"
    if neutral:
        return f"現價在短線防守價{guard:g}之上，暫避期間只觀察"
    return f"收盤需守短線防守價{guard:g}"


def _mean(vals: Sequence[Optional[float]]) -> Optional[float]:
    clean = [float(v) for v in vals if v is not None]
    if not clean:
        return None
    return sum(clean) / len(clean)


def _overheat_px_proxy(bars: Sequence[Mapping[str, Any]]) -> bool:
    if len(bars) >= 7:
        a = _num(bars[-7].get("c"))
        b = _num(bars[-1].get("c"))
        if a and a > 0 and b and (b / a - 1.0) >= OVERHEAT_6D:
            return True
    if len(bars) >= 4:
        ups = 0
        for i in (-3, -2, -1):
            prev = _num(bars[i - 1].get("c"))
            cur = _num(bars[i].get("c"))
            if not prev or prev <= 0 or not cur:
                return False
            if cur / prev - 1.0 >= LIMIT_UP:
                ups += 1
        if ups >= 3:
            return True
    return False


def _digest_0930(bars: Sequence[Mapping[str, Any]], mv20: Optional[float]) -> bool:
    if len(bars) < 2:
        return False
    prev = bars[-2]
    vol = _num(prev.get("v"))
    if mv20 and mv20 > 0 and vol is not None and vol >= 2.0 * mv20:
        return True
    if len(bars) >= 3:
        a = _num(bars[-3].get("c"))
        b = _num(prev.get("c"))
        if a and a > 0 and b and (b / a - 1.0) >= LIMIT_UP:
            return True
    return False


def _limit_lock(bars: Sequence[Mapping[str, Any]]) -> bool:
    if len(bars) < 3:
        return False
    flags = []
    for i in (-1, -2):
        prev = _num(bars[i - 1].get("c"))
        close = _num(bars[i].get("c"))
        low = _num(bars[i].get("l"))
        if not prev or prev <= 0 or not close:
            return False
        down = close <= prev * (1.0 - LIMIT_UP) and (low is None or close <= float(low) * 1.001)
        flags.append(down)
    return all(flags)


def _target1(levels: Mapping[str, Any], watching: Mapping[str, Any]) -> Optional[float]:
    for item in levels.get("targets") or []:
        if not isinstance(item, Mapping):
            continue
        if item.get("status") == "reached":
            continue
        px = _num(item.get("px") or item.get("price") or item.get("target_px"))
        if px:
            return px
    return _num(watching.get("confirm_px")) or _num(levels.get("confirm_px"))


def _short_defense_rr1(
    close: Optional[float],
    short_px: Optional[float],
    target: Optional[float],
    *,
    direction: str,
    frozen: bool,
) -> Optional[float]:
    """多方／空方對稱 RR；凍結或無方向不估。回傳 >0 或 None，絕不為負。"""
    if frozen or not direction:
        return None
    if close is None or short_px is None or target is None:
        return None
    if close <= 0:
        return None
    if direction == "bull":
        if not (target > close and short_px < close):
            return None
        risk = max(close - short_px, close * FLOOR_PCT)
        if risk <= 0:
            return None
        rr = (target - close) / risk
    elif direction == "bear":
        if not (target < close and short_px > close):
            return None
        risk = max(short_px - close, close * FLOOR_PCT)
        if risk <= 0:
            return None
        rr = (close - target) / risk
    else:
        return None
    if rr <= 0:
        return None
    return rr


def _pe(valuation: Mapping[str, Any]) -> Optional[float]:
    for key in ("shown_pe", "pe"):
        val = _num(valuation.get(key))
        if val is not None:
            return val
    official = valuation.get("official_valuation") or {}
    if isinstance(official, Mapping):
        return _num(official.get("pe"))
    return None


def _track(
    *,
    overheat: bool,
    parabolic: bool,
    pe: Optional[float],
    undervalue: bool,
) -> str:
    if overheat or parabolic:
        return "C"
    if undervalue or (pe is not None and 0 < pe <= LOW_PE):
        return "B"
    return "A"


def _t_ladder(
    *,
    t4: bool,
    t3: bool,
    t1: bool,
) -> str:
    if t4:
        return "T4"
    if t3:
        return "T3"
    if t1:
        return "T1"
    return "T2"


def build_stock_risk_brief(
    payload: Optional[Mapping[str, Any]] = None,
    presentation: Optional[Mapping[str, Any]] = None,
    chip_context: Optional[Mapping[str, Any]] = None,
    industry_context: Optional[Mapping[str, Any]] = None,
    valuation: Optional[Any] = None,
    main_force_intent: Optional[Any] = None,
    watching_view: Optional[Mapping[str, Any]] = None,
    holding_view: Optional[Mapping[str, Any]] = None,
    scanner_row: Optional[Mapping[str, Any]] = None,
    event_badges: Optional[Sequence[Any]] = None,
) -> Dict[str, Any]:
    payload = dict(payload or {})
    presentation = dict(presentation or {})
    chip = dict(chip_context or {})
    industry = dict(industry_context or {})
    val = _map(valuation)
    intent = _map(main_force_intent)
    row = dict(scanner_row or {})
    watching = dict(watching_view or payload.get("watching_view") or {})
    holding = dict(holding_view or payload.get("holding_view") or {})
    levels = dict(payload.get("levels") or presentation.get("levels") or {})
    verdict = dict(payload.get("verdict") or presentation.get("verdict") or {})
    meta = dict(payload.get("meta") or {})
    banner = dict(presentation.get("regime_banner") or {})

    bars = _ohlc_bars(payload)
    close = _num(row.get("entry_ref_px"))
    if close is None and bars:
        close = _num(bars[-1].get("c"))
    index = _is_index(meta)
    if index:
        for b in bars:
            b["v"] = _index_lots(b.get("v"))
    vols = [b.get("v") for b in bars]
    mv20 = _mean(vols[-20:]) if vols else _num(row.get("_avg_vol20"))
    mv5 = _mean(vols[-5:]) if vols else None
    ma20 = _mean([b.get("c") for b in bars[-20:]]) if len(bars) >= 20 else None
    ma60 = _mean([b.get("c") for b in bars[-60:]]) if len(bars) >= 60 else None
    peak = max((v for v in vols[-20:] if v is not None), default=None)

    primary = str(verdict.get("primary_code") or row.get("primary_code") or "")
    direction = str(verdict.get("direction") or row.get("direction") or "")
    sub_tag = str(verdict.get("sub_tag") or row.get("sub_tag") or "")
    setup_type = str(row.get("setup_type") or "")
    disposed = bool(
        meta.get("is_disposition")
        or banner.get("code") == "disposition"
        or banner.get("title") == "處置分盤"
        or primary == "DISPOSITION_RANGE"
    )
    frozen = bool(meta.get("is_liquidity_frozen") or primary == "LIQUIDITY_FROZEN")
    thin = bool(mv20 is not None and mv20 < 500)
    below_ma60 = bool(close is not None and ma60 is not None and close <= ma60)
    lock = _limit_lock(bars)
    bear = direction == "bear" or primary in T4_CODES
    t4 = bool(bear or below_ma60 or disposed or frozen or thin or lock)

    overheat = _overheat_px_proxy(bars)
    ma20_bias = None
    if close is not None and ma20 and ma20 > 0:
        ma20_bias = close / ma20 - 1.0
    parabolic = primary in T3_CODES or sub_tag in T3_TAGS
    t3 = bool(parabolic or (ma20_bias is not None and ma20_bias >= MA20_BIAS) or overheat)

    short_px = _num(holding.get("short_defense_px")) or _num(levels.get("short_defense_px")) or _num(
        row.get("defense_px") or levels.get("defense_px")
    )
    target = _target1(levels, watching)
    wave_rr1 = _num(watching.get("rr1"))
    short_rr = _short_defense_rr1(
        close, short_px, target, direction=direction, frozen=frozen,
    )
    dist_def = None
    if close and short_px and close > 0:
        dist_def = abs(close - short_px) / close
    last_vol = _num(bars[-1].get("v")) if bars else None
    shrink = False
    if last_vol is not None and peak:
        shrink = last_vol <= SHRINK_VS_PEAK * peak
    if last_vol is not None and mv5:
        shrink = shrink or last_vol <= SHRINK_VS_MV5 * mv5
    retest = bool(short_px and close and close >= short_px and dist_def is not None and dist_def <= SHORT_DEF_PCT)
    bull_struct = direction == "bull" or setup_type in BULL_SETUPS or (
        primary.startswith("BOX") or primary.startswith("TRI_") or primary.startswith("WEDGE_")
        or primary in {"IMPULSE_BULL", "FLAT", "FALLBACK_FIB_BOX", "MAJOR_WAVE2_PULLBACK"}
    )
    t1 = (not t4 and not t3 and bull_struct
          and dist_def is not None and dist_def <= SHORT_DEF_PCT
          and short_rr is not None and short_rr >= RR1_MIN
          and (shrink or retest))

    pe = _pe(val)
    undervalue = bool(val.get("in_undervalue_picks") or val.get("undervalue_mark"))
    track = _track(overheat=overheat, parabolic=parabolic, pe=pe, undervalue=undervalue)
    digest = _digest_0930(bars, mv20)
    target_lots = None
    if peak is not None and mv5 is not None:
        target_lots = int(min(SHRINK_VS_PEAK * peak, SHRINK_VS_MV5 * mv5))
    elif peak is not None:
        target_lots = int(SHRINK_VS_PEAK * peak)
    elif mv5 is not None:
        target_lots = int(SHRINK_VS_MV5 * mv5)

    ladder = _t_ladder(t4=t4, t3=t3, t1=t1)
    if ladder == "T4":
        ideal = {"low": None, "high": None, "ideal_rr1": None}
    else:
        zone_src = watching.get("pullback_watch_zone") or {}
        zone_low = _num(zone_src.get("zone_low")) or short_px
        zone_high = _num(zone_src.get("zone_high"))
        if zone_high is None and short_px and close:
            zone_high = min(close, short_px * 1.03) if close > short_px else close
        if zone_low is None or zone_high is None:
            ideal = {"low": zone_low, "high": zone_high, "ideal_rr1": short_rr}
        else:
            lo, hi = (zone_low, zone_high) if zone_low <= zone_high else (zone_high, zone_low)
            ideal = {"low": lo, "high": hi, "ideal_rr1": short_rr}

    advantages: List[str] = []
    if bull_struct and not t4:
        advantages.append(_clean("結構仍有效，先對照防守與確認價"))
    streak = chip.get("foreign_streak_days")
    if track == "A" and streak is not None:
        try:
            n = int(streak)
        except (TypeError, ValueError):
            n = 0
        if n >= 2:
            advantages.append(_clean(f"外資連買{n}日"))
    flow_good = _flow_advantage(industry)
    if flow_good:
        advantages.append(_clean(flow_good))
    if track == "B" and pe is not None:
        advantages.append(_clean(f"本益比{pe:g}倍，低估觀察"))
    diag = _clean(str(intent.get("diagnosis_zh") or ""))
    if diag and len(advantages) < 3:
        advantages.append(diag)
    advantages = [a for a in advantages if a][:3]

    must_see: List[str] = []
    if short_px:
        neutral = direction != "bear" and primary in NEUTRAL_T4_CODES
        must_see.append(_clean(_guard_text(close, short_px, bear=bear and not neutral, neutral=neutral)))
    if digest:
        must_see.append(_clean("早盤09:00–09:30隔日沖消化，不追"))
    elif overheat or t3:
        must_see.append(_clean("過熱，等2–5日拉回再看"))
    elif target_lots is not None and ladder != "T4":
        must_see.append(_clean(f"量縮對照約{_volume_text(target_lots, index=index)}"))
    badges = [str(x) for x in (event_badges or []) if x]
    for badge in badges:
        if "D-" in badge or badge.startswith("D"):
            must_see.append(_clean(badge))
            break
    must_see = [m for m in must_see if m][:2]

    brief = {
        "track": track,
        "t_ladder": ladder,
        "wave_rr1": None if wave_rr1 is None else float(wave_rr1),
        "short_defense_rr1": None if short_rr is None else float(short_rr),
        "ideal_watch_zone": ideal,
        "overheat_px_proxy": bool(overheat),
        "digest_0930_hint": bool(digest),
        "shrink_threshold": {
            "vs_v_peak": SHRINK_VS_PEAK,
            "vs_mv5": SHRINK_VS_MV5,
            "target_lots": target_lots,
        },
        "advantages": advantages,
        "must_see": must_see,
        "gate": GATE,
    }
    blob = str(brief)
    for bad in BANNED:
        if bad in blob:
            brief["advantages"] = [a.replace(bad, "") for a in brief["advantages"]]
            brief["must_see"] = [a.replace(bad, "") for a in brief["must_see"]]
    return brief


def build_scanner_risk_brief(
    row: Optional[Mapping[str, Any]] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """選股榜單列旁路，不寫入 PUBLIC_FIELDS。"""
    return build_stock_risk_brief(scanner_row=row, **kwargs)
