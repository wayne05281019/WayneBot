"""單一真相仲裁。原生速讀、無頭核心與掃描器共用這一份結論。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import pandas as pd

from chart_patterns import ENABLED_PATTERNS_V1, SHADOW_PATTERNS, TRIANGLE_NAMES, triangle_name
from wave_price_basis import ex_rights_window, round_tw_tick

REGIME = ("LIQUIDITY_FROZEN", "DISPOSITION_RANGE", "EX_RIGHTS_RESET", "INSUFFICIENT_DATA")
EXTREME = ("PARABOLIC_RUN", "PANIC_CAPITULATION")
WAVE_MODES = ("IMPULSE_BULL", "IMPULSE_BEAR")
ABC_MODES = ("BOTTOM_ABC_BOUNCE", "CORRECTIVE_ABC")
NAME_ZH = {
    "DOUBLE_BOTTOM": "W底／雙重底",
    "DOUBLE_TOP": "M頭／雙重頂",
    "TRIPLE_BOTTOM": "三重底",
    "TRIPLE_TOP": "三重頂",
    "HS_BOTTOM": "頭肩底",
    "HS_TOP": "頭肩頂",
    "BROKEN_BOTTOM": "破底翻觀察",
    "BROKEN_TOP": "破頭翻",
    "V_BOTTOM": "V轉底",
    "V_TOP": "倒V頂",
    "TRI_SYM": "對稱三角收斂",
    "TRI_ASC": "上升三角",
    "TRI_DESC": "下降三角",
    "WEDGE_FALLING": "下降楔形",
    "WEDGE_RISING": "上升楔形",
    "BOX_RANGE": "區間箱型",
    "BOX_ACCUMULATION": "低檔箱",
    "BOX_CONTINUATION": "中繼箱",
    "BOX_DISTRIBUTION": "高檔出貨箱",
    "GAP_BREAKAWAY": "突破缺口",
    "GAP_MEASURING": "測量缺口",
    "GAP_EXHAUSTION": "竭盡缺口",
    "IMPULSE_BULL": "多頭五浪推動",
    "IMPULSE_BEAR": "空頭五浪主跌",
    "BOTTOM_ABC_BOUNCE": "底部 A-B-C 反彈",
    "CORRECTIVE_ABC": "三波段修正 A-B-C",
    "LIQUIDITY_FROZEN": "流動性凍結",
    "DISPOSITION_RANGE": "處置分盤區間",
    "EX_RIGHTS_RESET": "除權息重設",
    "INSUFFICIENT_DATA": "資料不足",
    "PARABOLIC_RUN": "高乖離急漲",
    "PANIC_CAPITULATION": "恐慌殺盤",
    "APPROACHING_DOWN_BREAKOUT": "接近下降壓力突破",
    "APPROACHING_UP_BREAKDOWN": "接近上升支撐跌破",
    "COILING_SQUEEZE_WAIT": "收斂待變",
    "CHANNEL_DRIFT": "通道漂移",
    "TREND_DRIFT": "趨勢漂移",
    "GAP_DISLOCATION_DIGEST": "跳空錯位消化",
    "POST_BREAK_UNDECIDED": "有效破位・方向未定",
    "POST_BREAK_RECLAIM_WATCH": "破位收回觀察",
    "FAILED_PATTERN_DIGEST": "失敗型態消化",
    "CHOP_WHIPSAW": "震盪洗盤",
    "NO_CLEAR_STRUCTURE": "無明確結構",
    "ROUNDING_TOP": "圓弧頂",
    "ROUNDING_BOTTOM": "圓弧底",
    "CUP_HANDLE": "杯柄",
    "FLAG_BULL": "多頭旗型",
    "FLAG_BEAR": "空頭旗型",
    "ISLAND_BOTTOM": "島狀反轉底",
    "ISLAND_TOP": "島狀反轉頂",
    "COMPOUND_HNS_B": "複合頭肩底",
    "COMPOUND_HNS_T": "複合頭肩頂",
    "DIAMOND_TOP": "鑽石頂",
    "DIAMOND_BOTTOM": "鑽石底",
    "BROADENING": "擴散喇叭",
    "CHANNEL": "通道",
    "N_UP": "N字上漲",
    "N_DOWN": "N字下跌",
}
FREEZE_CODES = frozenset({"LIQUIDITY_FROZEN", "INSUFFICIENT_DATA", "EX_RIGHTS_RESET"})
DOWNSIDE_CODES = frozenset({
    "BOX_RANGE", "TRI_SYM", "BOX_CONTINUATION", "BOX_ACCUMULATION",
    "APPROACHING_DOWN_BREAKOUT", "GAP_EXHAUSTION",
})


def primary_name_zh(code: Any) -> str:
    key = str(code or "")
    return NAME_ZH.get(key, key)


def verdict_name_zh(code: Any, scan: Optional[Dict[str, Any]] = None) -> str:
    """對外名稱。三角型態沿用型態庫同一份名稱與觀察狀態，內外不分家。"""
    key = str(code or "")
    if key in TRIANGLE_NAMES and isinstance(scan, dict):
        row = _core_pattern(scan, key) or {}
        return triangle_name(key, str(row.get("phase") or ""))
    return primary_name_zh(key)


NONWAVE_8 = {
    "APPROACHING_DOWN_BREAKOUT": "APPROACHING_DOWN_BREAKOUT",
    "APPROACHING_UP_BREAKDOWN": "APPROACHING_UP_BREAKDOWN",
    "COILING_SQUEEZE_WAIT": "COILING_SQUEEZE_WAIT",
    "BOX_ACCUMULATION": "BOX_RANGE",
    "BOX_CONTINUATION": "BOX_RANGE",
    "BOX_DISTRIBUTION": "BOX_RANGE",
    "CHANNEL_DRIFT": "CHANNEL_DRIFT",
    "TREND_DRIFT": "TREND_DRIFT",
    "GAP_DISLOCATION_DIGEST": "GAP_DISLOCATION_DIGEST",
    "POST_BREAK_UNDECIDED": "POST_BREAK_UNDECIDED",
    "POST_BREAK_RECLAIM_WATCH": "POST_BREAK_RECLAIM_WATCH",
    "FAILED_PATTERN_DIGEST": "NO_CLEAR_STRUCTURE",
    "CHOP_WHIPSAW": "NO_CLEAR_STRUCTURE",
    "NO_CLEAR_STRUCTURE": "NO_CLEAR_STRUCTURE",
}


def _tick(value: Any, market: str = "") -> Optional[float]:
    try:
        px = float(value)
    except (TypeError, ValueError):
        return None
    if px <= 0 or px != px:
        return None
    tick = float(round_tw_tick(px, market=market))
    return tick if tick > 0 else None


def _role(res: Any) -> str:
    mode = str(getattr(res, "mode", "") or "")
    labels = [str(lab) for lab, _ in (getattr(res, "major_pivots", None) or [])]
    # 兩長夾一短已過擴延翻轉線，(3-2) 與 (4) 同屬通過硬閘的現況修正腿。
    has4 = any(lab.startswith("(4)") or lab.startswith("空(4)") or lab.startswith("(3-2)") for lab in labels)
    if mode in WAVE_MODES and not has4:
        return "CANDIDATE"
    if mode in WAVE_MODES + ABC_MODES:
        return "CONFIRMED"
    return str(getattr(res, "structure_role", "") or "UNSET")


def _pattern_ok(row: Optional[Dict[str, Any]]) -> bool:
    if not row:
        return False
    code = str(row.get("code") or "")
    return code in ENABLED_PATTERNS_V1 and code not in SHADOW_PATTERNS


def _direction_for(primary: str, mode: str, pattern_dir: Any, nonwave: str) -> Optional[str]:
    if primary in REGIME or primary in ("INSUFFICIENT_DATA",):
        return None
    if primary == "IMPULSE_BULL" or primary == "BOTTOM_ABC_BOUNCE":
        return "bull"
    if primary == "IMPULSE_BEAR" or primary == "CORRECTIVE_ABC":
        return "bear"
    if primary == "PARABOLIC_RUN":
        return "bull"
    if primary == "PANIC_CAPITULATION":
        return "bear"
    if primary in ("APPROACHING_UP_BREAKDOWN", "POST_BREAK_UNDECIDED", "POST_BREAK_RECLAIM_WATCH"):
        return None
    side = str(pattern_dir or "")
    if side in ("bull", "bear", "both"):
        return side
    if primary in ("APPROACHING_DOWN_BREAKOUT", "TREND_DRIFT") and mode == "IMPULSE_BULL":
        return "bull"
    if nonwave in REGIME:
        return None
    return None


def _pattern_confirmed(row: Optional[Dict[str, Any]]) -> bool:
    if not row:
        return False
    return bool(row.get("price_confirmed") or row.get("confirmed"))


def _abc_confirmed(res: Any) -> bool:
    return str(getattr(res, "c_follow", "") or "") == "新推動"


def _abc_code(res: Any) -> Optional[str]:
    mode = str(getattr(res, "mode", "") or "")
    if mode in ABC_MODES:
        return mode
    if getattr(res, "bull_done_abc", None):
        return "BOTTOM_ABC_BOUNCE"
    return None


def _locked_dn_session(df: pd.DataFrame) -> bool:
    """當日裸 K 跌停鎖死：高乖離不得再當多方急漲。隔日無鎖死即不套用。"""
    if df is None or df.empty or len(df) < 2:
        return False
    try:
        from wave_core_guard import naked_k_classify

        last = naked_k_classify(df, -1)
    except Exception:
        return False
    return bool(last.get("locked_dn")) or str(last.get("code") or "") == "locked_dn"


GATED_WAVE_MODES = ("IMPULSE_BULL", "IMPULSE_BEAR", "MAJOR_WAVE2_PULLBACK")
STRUCTURE_WAVE_MODES = GATED_WAVE_MODES + (
    "BOTTOM_ABC_BOUNCE", "CORRECTIVE_ABC", "FALLBACK_FIB_BOX", "CHART_PATTERN",
)
NEAR_HIGH_MAX_GAP = 0.15
YEAR_BARS = 250


def underlying_wave(res: Any) -> Dict[str, Any]:
    """通過波浪硬閘的底層結構。制度層或高乖離蓋住主判時仍照實保留，不當買賣訊號。"""
    mode = str(getattr(res, "mode", "") or "")
    label = str(getattr(res, "title_badge", "") or "") or None
    tags = list(getattr(res, "wave_rule_tags", None) or [])
    empty = {"underlying_wave_mode": None, "underlying_wave_label": None, "wave_rule_tags": []}
    if mode in GATED_WAVE_MODES:
        return {"underlying_wave_mode": mode, "underlying_wave_label": label, "wave_rule_tags": tags}
    if mode not in STRUCTURE_WAVE_MODES:
        return empty
    if list(getattr(res, "major_pivots", None) or []) or bool(getattr(res, "is_reference", False)):
        return {"underlying_wave_mode": mode, "underlying_wave_label": label, "wave_rule_tags": tags}
    return empty


def near_year_high_bull(df: pd.DataFrame) -> bool:
    """距 52 週高 15% 內且收 > MA20 > MA60：創高回測，不是底部反彈。"""
    if df is None or len(df) < 60 or not {"high", "close"}.issubset(df.columns):
        return False
    closes = df["close"].astype(float)
    close = float(closes.iloc[-1])
    high = float(df["high"].astype(float).tail(YEAR_BARS).max())
    if close <= 0 or high <= 0 or (high - close) / high > NEAR_HIGH_MAX_GAP + 1e-12:
        return False
    ma20 = float(closes.tail(20).mean())
    ma60 = float(closes.tail(60).mean())
    return close > ma20 > ma60


def _no_bottom_at_high(raw: Dict[str, Any], res: Any, scan: Dict[str, Any], nonwave: str) -> Dict[str, Any]:
    """創高回測禁落底部三段反彈：改由合規波浪、型態或箱型承接。"""
    out = dict(raw)
    mode = str(getattr(res, "mode", "") or "")
    pattern = scan.get("primary") if _pattern_ok(scan.get("primary")) else None
    if mode in WAVE_MODES:
        out.update(primary_code=mode, layer="wave_candidate" if _role(res) == "CANDIDATE" else "wave")
    elif pattern and str(pattern.get("code") or "") not in ABC_MODES:
        out.update(primary_code=str(pattern.get("code")), layer="pattern")
    else:
        out.update(primary_code=NONWAVE_8.get(nonwave, "NO_CLEAR_STRUCTURE"), layer="nonwave")
    out["direction"] = _direction_for(out["primary_code"], mode, (pattern or {}).get("direction"), nonwave)
    out["pattern_warning"] = None
    out["near_high_guard"] = True
    return out


def _raw_choice(res: Any, scan: Dict[str, Any], nonwave: str) -> Dict[str, Any]:
    mode = str(getattr(res, "mode", "") or "")
    role = _role(res)
    pattern = scan.get("primary") if _pattern_ok(scan.get("primary")) else None
    pattern_dir = str((pattern or {}).get("direction") or "")
    abc = _abc_code(res)
    abc_ok = bool(abc) and _abc_confirmed(res)
    bear_pattern = bool(pattern) and pattern_dir == "bear"
    both_pending = bool(pattern) and pattern_dir == "both" and not bool((pattern or {}).get("price_confirmed"))
    breakdown = nonwave in ("APPROACHING_UP_BREAKDOWN", "APPROACHING_DOWN_BREAKOUT", "POST_BREAK_UNDECIDED", "POST_BREAK_RECLAIM_WATCH")
    if nonwave in REGIME:
        primary, layer = nonwave, "regime"
    elif nonwave in EXTREME:
        primary, layer = nonwave, "extreme"
    elif mode in WAVE_MODES and role == "CONFIRMED":
        impulse_dir = "bull" if mode == "IMPULSE_BULL" else "bear"
        # §12.21：未失效空頭五浪不得被反向多頭 V1 覆蓋。空頭型態蓋多頭五浪仍沿用既有 SSOT。
        reverse_bull_on_bear = mode == "IMPULSE_BEAR" and pattern_dir == "bull"
        if (
            _pattern_confirmed(pattern)
            and pattern_dir in ("bull", "bear")
            and pattern_dir != impulse_dir
            and not reverse_bull_on_bear
        ):
            primary, layer = str(pattern.get("code")), "pattern"
        else:
            primary, layer = mode, "wave"
    elif _pattern_confirmed(pattern) or abc_ok:
        if abc_ok and not _pattern_confirmed(pattern):
            primary, layer = abc, "abc"
        else:
            primary, layer = str(pattern.get("code")), "pattern"
    elif abc or (mode in WAVE_MODES and role == "CANDIDATE"):
        if bear_pattern or both_pending:
            primary, layer = str(pattern.get("code")), "pattern"
        elif breakdown:
            primary, layer = nonwave, "nonwave"
        elif abc:
            primary, layer = abc, "abc_candidate"
        else:
            primary, layer = mode, "wave_candidate"
    elif pattern:
        primary, layer = str(pattern.get("code")), "pattern"
    else:
        primary, layer = nonwave if nonwave in ("APPROACHING_UP_BREAKDOWN", "APPROACHING_DOWN_BREAKOUT", "POST_BREAK_UNDECIDED", "POST_BREAK_RECLAIM_WATCH", "CHOP_WHIPSAW") else NONWAVE_8.get(nonwave, "NO_CLEAR_STRUCTURE"), "nonwave"
    direction = _direction_for(primary, mode, (pattern or {}).get("direction"), nonwave)
    if primary == abc and not abc_ok and pattern_dir in ("bear", "both"):
        direction = pattern_dir
    if layer in ("wave", "abc") and pattern and str(pattern.get("direction") or "") not in ("", str(direction or "")):
        warning = pattern
    elif layer in ("wave", "abc") and pattern and str(pattern.get("code")) != primary:
        warning = pattern
    else:
        warning = None
    return {
        "primary_code": primary,
        "direction": direction,
        "layer": layer,
        "role": role,
        "pattern_warning": warning,
        "mode": mode,
    }


def _broken(prev: Optional[Dict[str, Any]], df: pd.DataFrame) -> bool:
    if not prev or df is None or df.empty:
        return False
    inv = prev.get("invalidation_px")
    try:
        inv_px = float(inv)
    except (TypeError, ValueError):
        return False
    if inv_px <= 0:
        return False
    low = float(df["low"].iloc[-1])
    high = float(df["high"].iloc[-1])
    close = float(df["close"].iloc[-1])
    side = str(prev.get("direction") or "")
    if side == "bear":
        return high >= inv_px or close >= inv_px
    if side == "bull":
        return low <= inv_px or close <= inv_px
    defense = prev.get("defense_px")
    try:
        defense_px = float(defense)
    except (TypeError, ValueError):
        defense_px = None
    if defense_px is not None and inv_px > defense_px:
        return high >= inv_px or close >= inv_px
    return low <= inv_px or close <= inv_px


def apply_hysteresis(today: Dict[str, Any], prev: Optional[Dict[str, Any]], yesterday_raw: Optional[Dict[str, Any]], df: pd.DataFrame, nonwave: str, *, released: bool = False) -> Dict[str, Any]:
    """未破防且非制度例外時，新主判要連續兩日才接手。"""
    out = dict(today)
    out["held"] = False
    if not prev:
        return out
    if nonwave in REGIME:
        out["hold_reason"] = "break_or_regime"
        return out
    # 破位過渡態在收盤變動未滿 2% 時維持，避免無量價理由的隔日翻盤。
    if str(prev.get("primary_code") or "") in ("POST_BREAK_UNDECIDED", "POST_BREAK_RECLAIM_WATCH") and str(today.get("primary_code") or "") not in ("POST_BREAK_UNDECIDED", "POST_BREAK_RECLAIM_WATCH"):
        if released:
            prev_close = float(df["close"].iloc[-2]) if df is not None and len(df) >= 2 else 0.0
            close = float(df["close"].iloc[-1]) if df is not None and len(df) else 0.0
            moved = prev_close > 0 and abs(close / prev_close - 1.0) >= 0.02
            if not moved and not _broken(prev, df):
                held = dict(today)
                held["primary_code"] = prev.get("primary_code")
                held["direction"] = prev.get("direction")
                held["layer"] = prev.get("layer") or "nonwave"
                held["held"] = True
                held["hold_reason"] = "post_break_quiet"
                held["raw_primary"] = today.get("primary_code")
                held["raw_direction"] = today.get("direction")
                return held
            out["hold_reason"] = "post_break_released"
            return out
        prev_close = float(df["close"].iloc[-2]) if df is not None and len(df) >= 2 else 0.0
        close = float(df["close"].iloc[-1]) if df is not None and len(df) else 0.0
        moved = prev_close > 0 and abs(close / prev_close - 1.0) >= 0.02
        if not moved and str(prev.get("primary_code") or "") == "POST_BREAK_UNDECIDED":
            held = dict(today)
            held["primary_code"] = "POST_BREAK_UNDECIDED"
            held["direction"] = None
            held["layer"] = prev.get("layer") or "nonwave"
            held["held"] = True
            held["hold_reason"] = "post_break_quiet"
            held["raw_primary"] = today.get("primary_code")
            held["raw_direction"] = today.get("direction")
            return held
    if _broken(prev, df):
        out["hold_reason"] = "break_or_regime"
        return out
    # 高乖離只看當日條件。條件消失就交棒，不因前一日是 PARABOLIC_RUN 再黏一天。
    if str(prev.get("primary_code") or "") == "PARABOLIC_RUN" and str(today.get("primary_code") or "") != "PARABOLIC_RUN":
        out["hold_reason"] = "parabolic_cooled"
        return out
    if nonwave in ("POST_BREAK_UNDECIDED", "POST_BREAK_RECLAIM_WATCH"):
        out["hold_reason"] = "break_or_regime"
        return out
    if str(today.get("primary_code") or "") == "PARABOLIC_RUN":
        out["hold_reason"] = "parabolic_priority"
        return out
    if prev and today.get("primary_code") != prev.get("primary_code"):
        prev_close = float(df["close"].iloc[-2]) if df is not None and len(df) >= 2 else 0.0
        close = float(df["close"].iloc[-1]) if df is not None and len(df) else 0.0
        if prev_close > 0 and abs(close / prev_close - 1.0) >= 0.02:
            out["hold_reason"] = "price_moved"
            return out
    if str(prev.get("primary_code") or "") == "POST_BREAK_UNDECIDED" and today.get("direction") in ("bear", "both"):
        out["hold_reason"] = "reverse_risk_release"
        return out
    prev_abc = str(prev.get("primary_code") or "") in ABC_MODES
    today_code = str(today.get("primary_code") or "")
    box_codes = ("BOX_RANGE", "BOX_CONTINUATION", "BOX_ACCUMULATION", "BOX_DISTRIBUTION")
    if str(prev.get("layer") or "") == "pattern" and str(prev.get("direction") or "") in ("bull", "bear") and today_code in box_codes:
        held = dict(today)
        held["primary_code"] = prev.get("primary_code")
        held["direction"] = prev.get("direction")
        held["layer"] = prev.get("layer")
        held["held"] = True
        held["hold_reason"] = "await_second_day"
        held["raw_primary"] = today.get("primary_code")
        held["raw_direction"] = today.get("direction")
        return held
    today_risk = today.get("direction") == "bear" or today_code == "APPROACHING_UP_BREAKDOWN" or (today.get("direction") == "both" and today_code.startswith("TRI"))
    if prev_abc and today_code not in ABC_MODES and today_risk:
        out["hold_reason"] = "reverse_risk_release"
        return out
    held_over = str(prev.get("primary_code") or "") in WAVE_MODES + ABC_MODES or str(prev.get("primary_code") or "") == "APPROACHING_UP_BREAKDOWN"
    opposite = (
        (str(prev.get("direction") or "") == "bull" and today.get("direction") == "bear")
        or (str(prev.get("direction") or "") == "bear" and today.get("direction") == "bull")
        or (today.get("direction") == "both" and str(prev.get("direction") or "") in ("bull", "bear"))
        or (str(prev.get("primary_code") or "") == "APPROACHING_UP_BREAKDOWN" and today.get("direction") == "bear")
    )
    # 多頭推動裡的單日反向型態先等第二日，避免隔日破防又翻回。空頭推動的底部確認仍即刻接手。
    impulse_bull_fade = str(prev.get("primary_code") or "") == "IMPULSE_BULL" and today.get("direction") == "bear"
    if today.get("layer") == "pattern" and held_over and opposite and not impulse_bull_fade:
        out["hold_reason"] = "reverse_risk_release"
        return out
    if today.get("primary_code") == prev.get("primary_code") and today.get("direction") == prev.get("direction"):
        return out
    y_primary = None if not yesterday_raw else yesterday_raw.get("raw_primary", yesterday_raw.get("primary_code"))
    y_direction = None if not yesterday_raw else yesterday_raw.get("raw_direction", yesterday_raw.get("direction"))
    if y_primary == today.get("primary_code") and y_direction == today.get("direction"):
        out["hold_reason"] = "confirmed_two_days"
        return out
    held = dict(today)
    held["primary_code"] = prev.get("primary_code")
    held["direction"] = prev.get("direction")
    held["layer"] = prev.get("layer") or today.get("layer")
    held["held"] = True
    held["hold_reason"] = "await_second_day"
    held["raw_primary"] = today.get("primary_code")
    held["raw_direction"] = today.get("direction")
    return held


def _core_pattern(scan: Dict[str, Any], code: str) -> Optional[Dict[str, Any]]:
    """只取 core_v1 勝出型態。shadow_only 列不得提供主判價位。"""
    if not code or code in SHADOW_PATTERNS:
        return None
    primary = scan.get("primary") if isinstance(scan.get("primary"), dict) else None
    if primary and str(primary.get("code") or "") == code and str(primary.get("tier") or "core_v1") != "shadow_only":
        return primary
    for row in scan.get("elim_rows") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("code") or "") != code:
            continue
        if str(row.get("tier") or "") == "shadow_only" or str(row.get("code") or "") in SHADOW_PATTERNS:
            continue
        if code in TRIANGLE_NAMES and str(row.get("phase") or "") == "rejected":
            continue
        return row
    return None


def _num(value: Any) -> Optional[float]:
    try:
        px = float(value)
    except (TypeError, ValueError):
        return None
    if px <= 0 or px != px:
        return None
    return px


def _below_close_levels(close: float, defense: Any, invalidation: Any) -> List[float]:
    kept: List[float] = []
    for raw in (defense, invalidation):
        px = _num(raw)
        if px is not None and px <= close:
            kept.append(px)
    return kept


def _wave_anchors(res: Any, close: float) -> Optional[Dict[str, Any]]:
    if res is None:
        return None
    try:
        from structure_readout import wave_structure_anchors

        return wave_structure_anchors(res, close)
    except Exception:
        return None


def _legal_near_wave4(anchors: Optional[Dict[str, Any]], close: float) -> bool:
    """合法近端 4 浪：有 (4) 錨且距收盤不超過遠距護欄下限，否則只是深低掛浪號。"""
    if not anchors:
        return False
    defense = _num(anchors.get("defense"))
    if defense is None or close <= 0 or defense > close:
        return False
    from structure_readout import FAR_DEFENSE_MIN_CAP

    return (close - defense) / close <= float(FAR_DEFENSE_MIN_CAP) + 1e-12


def _parabolic_near_defense(close: float, df: pd.DataFrame) -> Optional[float]:
    """階段 C：近 5 日未破平台低／三棒樞紐低，沒有再退 MA5；一律嚴格 < close。"""
    if df is None or getattr(df, "empty", True) or "low" not in getattr(df, "columns", []) or close <= 0:
        return None
    lows = df["low"].astype(float)
    closes = df["close"].astype(float)
    n = len(lows)
    if n < 3:
        return None
    start = max(0, n - 5)

    def _unbroken(i: int, px: float) -> bool:
        later = closes.iloc[i + 1 :]
        return bool(later.empty or float(later.min()) >= px - 1e-12)

    pivots: List[float] = []
    for i in range(max(1, start), n - 1):
        mid = float(lows.iloc[i])
        left, right = float(lows.iloc[i - 1]), float(lows.iloc[i + 1])
        if mid <= left and mid <= right and (mid < left or mid < right) and mid < close and _unbroken(i, mid):
            pivots.append(mid)
    if pivots:
        return pivots[-1]
    platforms: List[float] = []
    for i in range(start, n - 1):
        mid = float(lows.iloc[i])
        if mid < close and _unbroken(i, mid):
            platforms.append(mid)
    if platforms:
        return platforms[-1]
    if n >= 5:
        ma5 = float(closes.iloc[-5:].mean())
        if ma5 < close:
            return ma5
    return None


def _apply_stock_zero_dist(
    close: float,
    defense: Any,
    invalidation: Any,
    df: pd.DataFrame,
    market: str = "",
) -> tuple:
    """個股 dist≈0% 時改錨最近未被跌破的真實樞紐低；指數不處理。"""
    from structure_readout import INDEX_IDS, STOCK_ZERO_DIST, _unbroken_pivots

    if str(market or "").upper() in INDEX_IDS:
        return defense, invalidation
    d_px = _num(defense)
    if d_px is None or close <= 0 or df is None or getattr(df, "empty", True):
        return defense, invalidation
    if abs(close - d_px) / close > float(STOCK_ZERO_DIST) + 1e-18:
        return defense, invalidation
    try:
        pivots = _unbroken_pivots(df, peak=False)
    except Exception:
        return defense, invalidation
    below = [p for _, p in pivots if p < close]
    if not below:
        return defense, invalidation
    near = below[-1]
    inv = _num(invalidation)
    if inv is None or inv > near:
        inv = near
    return near, inv


def _downside_structure_supports(
    close: float,
    df: pd.DataFrame,
    res: Any = None,
    primary_code: str = "",
) -> List[float]:
    """多方／高乖離空檔時，只收集真實下檔結構：主浪錨點、近 20 日低、樞紐低。"""
    anchors = _wave_anchors(res, close)
    if str(primary_code or "") == "PARABOLIC_RUN" and not _legal_near_wave4(anchors, close):
        near = _parabolic_near_defense(close, df)
        floor = None
        if anchors:
            floor = _num(anchors.get("invalidation")) or _num(anchors.get("defense"))
        if df is not None and not getattr(df, "empty", True) and "low" in getattr(df, "columns", []):
            deep = _num(df["low"].astype(float).iloc[-20:].min())
            if floor is None:
                floor = deep
            elif deep is not None:
                floor = min(floor, deep)
        from structure_readout import FAR_DEFENSE_MIN_CAP, _far_cap

        try:
            cap = float(_far_cap(df, close)) if df is not None and len(df) else float(FAR_DEFENSE_MIN_CAP)
        except Exception:
            cap = float(FAR_DEFENSE_MIN_CAP)
        near_ok = near is not None and near < close and (close - near) / close <= cap + 1e-12
        if near_ok:
            found = [near]
            if floor is not None and floor <= close:
                found.append(floor)
            return found
    if anchors:
        found = []
        for key in ("defense", "invalidation"):
            px = _num(anchors.get(key))
            if px is not None and px <= close:
                found.append(px)
        if found:
            return found
    if df is None or getattr(df, "empty", True) or "low" not in getattr(df, "columns", []):
        return []
    lows = df["low"].astype(float).iloc[-20:]
    floor = _num(lows.min())
    if floor is not None and floor <= close:
        return [floor]
    kept: List[float] = []
    vals = list(lows)
    for i in range(1, len(vals) - 1):
        mid = float(vals[i])
        if mid <= float(vals[i - 1]) and mid <= float(vals[i + 1]):
            px = _num(mid)
            if px is not None and px <= close:
                kept.append(px)
    return kept


def _pair_from_supports(kept: List[float]) -> tuple:
    if len(kept) >= 2:
        return max(kept), min(kept)
    if len(kept) == 1:
        return kept[0], kept[0]
    return None, None


def _source_levels(
    close: float,
    defense: Any,
    invalidation: Any,
    direction: Optional[str],
    chosen: Dict[str, Any],
    scan: Dict[str, Any],
    df: pd.DataFrame,
    res: Any = None,
    market: str = "",
) -> tuple:
    code = str(chosen.get("primary_code") or "")
    pattern = _core_pattern(scan, code)
    if pattern and pattern.get("defense_level") is not None and pattern.get("invalidation_level") is not None:
        defense = pattern.get("defense_level")
        invalidation = pattern.get("invalidation_level")
    side = str(direction or "")
    if code == "APPROACHING_UP_BREAKDOWN":
        return defense, invalidation
    if side == "bear":
        return defense, invalidation
    if code == "PARABOLIC_RUN":
        stage = _downside_structure_supports(close, df, res, primary_code=code)
        near = _parabolic_near_defense(close, df)
        if stage and near is not None and any(abs(float(x) - float(near)) <= 1e-9 for x in stage):
            defense, invalidation = _pair_from_supports(stage)
            return _apply_stock_zero_dist(close, defense, invalidation, df, market)
    kept = _below_close_levels(close, defense, invalidation)
    if not kept:
        kept = _downside_structure_supports(close, df, res, primary_code="")
    defense, invalidation = _pair_from_supports(kept)
    return _apply_stock_zero_dist(close, defense, invalidation, df, market)


def _levels(
    close: float,
    defense: Any,
    invalidation: Any,
    direction: Optional[str],
    market: str = "",
    df: Optional[pd.DataFrame] = None,
    res: Any = None,
    primary_code: str = "",
) -> Dict[str, Any]:
    from headless_core import align_levels

    bull = str(direction or "") != "bear"
    if bull:
        below = _below_close_levels(close, defense, invalidation)
        if below:
            defense, invalidation = _pair_from_supports(below)
        else:
            extra = _downside_structure_supports(close, df, res, primary_code=primary_code)
            if extra:
                defense, invalidation = _pair_from_supports(extra)
    aligned = align_levels(close, defense, invalidation, bull=bull)
    defense_px = _tick(aligned.get("defense_level"), market)
    invalidation_px = _tick(aligned.get("invalidation_level"), market)
    if bull and (defense_px is None or invalidation_px is None):
        extra = _downside_structure_supports(close, df, res, primary_code=primary_code)
        if extra:
            defense, invalidation = _pair_from_supports(extra)
            aligned = align_levels(close, defense, invalidation, bull=bull)
            defense_px = _tick(aligned.get("defense_level"), market)
            invalidation_px = _tick(aligned.get("invalidation_level"), market)
    if defense_px is not None and invalidation_px is not None:
        if bull and invalidation_px > defense_px:
            defense_px, invalidation_px = invalidation_px, defense_px
        if (not bull) and direction == "bear" and invalidation_px < defense_px:
            defense_px, invalidation_px = invalidation_px, defense_px
    aligned["defense_px"] = defense_px
    aligned["invalidation_px"] = invalidation_px
    aligned["defense_level"] = defense_px
    aligned["invalidation_level"] = invalidation_px
    return aligned


def _targets(res: Any, market: str = "") -> List[Dict[str, Any]]:
    out = []
    for key, val in (getattr(res, "targets", None) or {}).items():
        px = _tick(val, market)
        if px is None:
            continue
        out.append({"name": str(key), "price": px})
    return out


_RAW_RATIO_JUMP = 0.002


def _asof_raw_ratio(frame: pd.DataFrame) -> Optional[float]:
    """as_of 最後一根有效柱的 raw/adj 比值；缺欄或缺有效柱回 None。"""
    if frame is None or frame.empty or "raw_close" not in frame.columns or "close" not in frame.columns:
        return None
    for i in range(len(frame) - 1, -1, -1):
        try:
            raw_c = float(frame["raw_close"].iloc[i])
            adj_c = float(frame["close"].iloc[i])
        except (TypeError, ValueError):
            continue
        if raw_c > 0 and adj_c > 0:
            return raw_c / adj_c
    return None


def _ratio_crosses_ex_rights(analog_ratio: float, asof_ratio: Optional[float]) -> bool:
    if asof_ratio is None or analog_ratio <= 0 or asof_ratio <= 0:
        return False
    return abs(analog_ratio - asof_ratio) / max(analog_ratio, asof_ratio) > _RAW_RATIO_JUMP


def _raw_level(frame: pd.DataFrame, adj_px: Optional[float], market: str = "") -> Optional[float]:
    if adj_px is None or frame is None or frame.empty or "raw_close" not in frame.columns:
        return adj_px
    best_i = None
    best_gap = None
    for i in range(len(frame)):
        for col in ("close", "low", "high"):
            try:
                gap = abs(float(frame[col].iloc[i]) - float(adj_px))
            except (TypeError, ValueError):
                continue
            if best_gap is None or gap < best_gap:
                best_gap = gap
                best_i = i
    if best_i is None:
        return adj_px
    try:
        raw_c = float(frame["raw_close"].iloc[best_i])
        adj_c = float(frame["close"].iloc[best_i])
    except (TypeError, ValueError):
        return adj_px
    if adj_c <= 0:
        return adj_px
    analog_ratio = raw_c / adj_c
    asof_ratio = _asof_raw_ratio(frame)
    if _ratio_crosses_ex_rights(analog_ratio, asof_ratio):
        return _tick(float(adj_px) * float(asof_ratio), market)
    return _tick(float(adj_px) * analog_ratio, market)


SUBWAVE_EFFECTIVE_SEGS = 3
SUBWAVE_FILL_REASONS = ("candidate_unconfirmed", "neutral_both", "no_direction")
SUBWAVE_STATE_ZH = {
    "subwave_pending": "細微待確認",
    "subwave_consolidating": "細微整理中",
    "subwave_disposition_watch": "處置降級觀望",
}


def mtf_decision(
    direction: Any, mtf_dir: Any, *, bars_present: bool, nonwave: str, match_status: str = "",
    launch_allowed: bool = True, primary: str = "", subwave_segs: Optional[int] = None, disposition: bool = False,
) -> Dict[str, Any]:
    """日／分 K 共振。主判未定向時，細微波已有 ≥3 段有效轉折就回細微狀態碼，不回空值讓畫面寫未判。"""
    out = _mtf_core(
        direction, mtf_dir, bars_present=bars_present, nonwave=nonwave, match_status=match_status,
        launch_allowed=launch_allowed, primary=primary,
    )
    if out["mtf_resonance"] is not None:
        return out
    return subwave_state(out, subwave_segs=subwave_segs, disposition=disposition or str(nonwave or "") == "DISPOSITION_RANGE", primary=primary)


def subwave_state(mtf: Dict[str, Any], *, subwave_segs: Optional[int], disposition: bool = False, primary: str = "") -> Dict[str, Any]:
    """共振空值時依細微波段數補狀態碼；凍結、缺分 K 與已定向結果原樣回傳，段數不足也不補。"""
    out = dict(mtf)
    if out.get("mtf_resonance") is not None or out.get("mtf_reason") not in SUBWAVE_FILL_REASONS:
        return out
    if subwave_segs is None or int(subwave_segs) < SUBWAVE_EFFECTIVE_SEGS:
        return out
    if disposition or str(primary or "") == "DISPOSITION_RANGE":
        code = "subwave_disposition_watch"
    elif out.get("mtf_reason") == "candidate_unconfirmed":
        code = "subwave_pending"
    else:
        code = "subwave_consolidating"
    out.update(mtf_resonance=code, mtf_label_zh=SUBWAVE_STATE_ZH[code])
    return out


def _mtf_core(direction: Any, mtf_dir: Any, *, bars_present: bool, nonwave: str, match_status: str = "", launch_allowed: bool = True, primary: str = "") -> Dict[str, Any]:
    if nonwave in ("LIQUIDITY_FROZEN", "INSUFFICIENT_DATA"):
        reason = "liquidity_frozen" if nonwave == "LIQUIDITY_FROZEN" else "insufficient_data"
        return {"mtf_resonance": "unavailable", "mtf_reason": reason}
    if not bars_present:
        return {"mtf_resonance": "unavailable", "mtf_reason": "missing_60m"}
    if (
        str(match_status or "") == "open"
        and not launch_allowed
        and str(direction or "") in ("bull", "bear")
        and str(primary or "") not in ("APPROACHING_UP_BREAKDOWN", "APPROACHING_DOWN_BREAKOUT", "POST_BREAK_UNDECIDED", "POST_BREAK_RECLAIM_WATCH")
    ):
        return {"mtf_resonance": None, "mtf_reason": "candidate_unconfirmed"}
    side = str(direction or "")
    if side not in ("bull", "bear"):
        reason = "neutral_both" if side == "both" else "no_direction"
        return {"mtf_resonance": None, "mtf_reason": reason}
    kind = str(mtf_dir or "")
    if side == "bear" and kind == "up":
        label = "conf60_conflict_bear"
    elif side == "bull" and kind == "down":
        label = "conf60_conflict_bull"
    else:
        label = "aligned"
    return {"mtf_resonance": label, "mtf_reason": "directional"}


def resolve_single_verdict(
    res: Any,
    df: pd.DataFrame,
    scan: Dict[str, Any],
    nonwave: str,
    *,
    defense: Any = None,
    invalidation: Any = None,
    minute_bars: Optional[Any] = None,
    prev: Optional[Dict[str, Any]] = None,
    prev_raw: Optional[Dict[str, Any]] = None,
    market: str = "",
) -> Dict[str, Any]:
    close = float(df["close"].iloc[-1])
    locked_dn = _locked_dn_session(df)
    nonwave_eff = "NO_CLEAR_STRUCTURE" if locked_dn and str(nonwave or "") == "PARABOLIC_RUN" else nonwave
    raw = _raw_choice(res, scan, nonwave_eff)
    released = str((getattr(res, "post_break", None) or {}).get("phase") or "") == "released"
    if released and raw.get("primary_code") == "BOTTOM_ABC_BOUNCE" and not _abc_confirmed(res):
        raw["primary_code"] = nonwave_eff if nonwave_eff else "NO_CLEAR_STRUCTURE"
        raw["direction"] = None
        raw["layer"] = "nonwave"
    if raw.get("primary_code") == "BOTTOM_ABC_BOUNCE" and near_year_high_bull(df):
        raw = _no_bottom_at_high(raw, res, scan, nonwave_eff)
    if nonwave_eff not in REGIME:
        try:
            from headless_core import parabolic_run_hit

            if parabolic_run_hit(df) and not locked_dn and str(getattr(res, "mode", "") or "") != "IMPULSE_BEAR":
                raw["primary_code"] = "PARABOLIC_RUN"
                raw["direction"] = "bull"
                raw["layer"] = "extreme"
        except Exception:
            pass
    raw["raw_primary"] = raw["primary_code"]
    raw["raw_direction"] = raw["direction"]
    chosen = apply_hysteresis(raw, prev, prev_raw, df, nonwave_eff, released=released)
    src_defense, src_invalidation = _source_levels(
        close,
        defense,
        invalidation if invalidation is not None else getattr(res, "invalidation_price", None),
        chosen.get("direction"),
        chosen,
        scan,
        df,
        res,
        market,
    )
    anchor_source = None
    if str(chosen.get("primary_code") or "") == "DISPOSITION_RANGE":
        from structure_readout import wave_structure_anchors

        # 處置只停用量比與啟動，不改結構：同輪引擎有有效主浪錨點就用它，沒有才退回區間支撐。
        anchors = wave_structure_anchors(res, close)
        if anchors:
            src_defense, src_invalidation = anchors["defense"], anchors["invalidation"]
            anchor_source = "wave_structure"
        else:
            anchor_source = "range_fallback"
    if str(chosen.get("primary_code") or "") == "APPROACHING_UP_BREAKDOWN":
        defense_px = _tick(src_defense, market)
        invalidation_px = _tick(src_invalidation, market)
        levels = {
            "raw_defense": src_defense,
            "raw_invalidation": src_invalidation,
            "defense_px": defense_px,
            "invalidation_px": invalidation_px,
            "defense_level": defense_px,
            "invalidation_level": invalidation_px,
        }
    else:
        levels = _levels(
            close, src_defense, src_invalidation, chosen.get("direction"), market, df, res,
            primary_code=str(chosen.get("primary_code") or ""),
        )
    try:
        from structure_readout import clamp_invalidation_distance, reanchor_far_defense

        level_kw = dict(
            bull=str(chosen.get("direction") or "") != "bear",
            market=market,
            primary_code=str(chosen.get("primary_code") or ""),
            liquidity_frozen=str(chosen.get("primary_code") or "") in FREEZE_CODES,
        )
        d1, i1, far_note = reanchor_far_defense(df, levels.get("defense_px"), levels.get("invalidation_px"), **level_kw)
        d2, i2, level_note = clamp_invalidation_distance(df, d1, i1, **level_kw)
        level_note = level_note or far_note
        levels["defense_px"] = d2
        levels["invalidation_px"] = i2
        levels["defense_level"] = d2
        levels["invalidation_level"] = i2
        if level_note:
            levels["level_note"] = level_note
    except Exception:
        pass
    if anchor_source:
        levels["anchor_source"] = anchor_source
    window = ex_rights_window(df)
    dual = {}
    if window.get("in_fill_window"):
        dual = {
            "defense_adj": levels.get("defense_px"),
            "invalidation_adj": levels.get("invalidation_px"),
            "defense_raw": _raw_level(df, levels.get("defense_px"), market),
            "invalidation_raw": _raw_level(df, levels.get("invalidation_px"), market),
            "dual_basis_note": window.get("dual_basis_note"),
            "basis_gap": None,
        }
        if dual["defense_adj"] is not None and dual["defense_raw"] is not None:
            dual["basis_gap"] = round(float(dual["defense_raw"]) - float(dual["defense_adj"]), 4)
    alternatives = []
    warning = raw.get("pattern_warning")
    abc_code = _abc_code(res)
    if abc_code and chosen.get("primary_code") != abc_code and not any(item.get("code") == abc_code for item in alternatives):
        alternatives.append({
            "code": abc_code,
            "direction": "bull" if abc_code == "BOTTOM_ABC_BOUNCE" else "bear",
            "role": "candidate_rebound",
            "reason": "unconfirmed_abc_not_primary",
        })
    if warning is None and chosen.get("layer") in ("wave", "abc", "regime", "extreme"):
        candidate = scan.get("primary") if _pattern_ok(scan.get("primary")) else None
        if candidate and str(candidate.get("code")) != str(chosen.get("primary_code")):
            warning = candidate
    if warning and chosen.get("layer") in ("wave", "abc", "regime", "extreme"):
        alternatives.append({
            "code": warning.get("code"),
            "direction": warning.get("direction"),
            "role": "secondary_pattern_warning",
            "reason": "lower_priority_than_primary",
        })
    for alt in (scan.get("alternatives") or [])[:2]:
        if len(alternatives) >= 2:
            break
        if alt.get("code") == chosen.get("primary_code"):
            continue
        if any(item.get("code") == alt.get("code") for item in alternatives):
            continue
        alternatives.append({
            "code": alt.get("code"),
            "direction": alt.get("direction"),
            "role": alt.get("role") or "alternative",
            "reason": "not_primary",
        })
    sub_tag = None
    risk_note = None
    if str(chosen.get("primary_code") or "") == "PARABOLIC_RUN":
        from headless_core import parabolic_sub_tag

        sub_tag = parabolic_sub_tag(df)
        if sub_tag == "PARABOLIC_EXHAUST_WARN":
            chosen["direction"] = None
            risk_note = "高乖離轉黑警戒・防回吐倒貨"
        else:
            risk_note = "高乖離・勿追高"
    elif str(chosen.get("primary_code") or "") == "PANIC_CAPITULATION":
        sub_tag = "PANIC_CAPITULATION"
        risk_note = "恐慌殺盤・不計入啟動"
    elif str(chosen.get("primary_code") or "") == "DISPOSITION_RANGE":
        risk_note = "處置分盤期間停用常規量比"
        chosen["direction"] = None
    elif str(chosen.get("primary_code") or "") == "POST_BREAK_UNDECIDED":
        risk_note = "有效破位・方向未定（偏空防守）"
        chosen["direction"] = None
    elif str(chosen.get("primary_code") or "") == "POST_BREAK_RECLAIM_WATCH":
        risk_note = "收盤剛站回破位軌・收回觀察"
        chosen["direction"] = None
    elif str(chosen.get("primary_code") or "") == "GAP_EXHAUSTION":
        risk_note = "末段竭盡缺口警戒・防假突破與回補反轉"
        chosen["direction"] = None
    secondary = []
    if _locked_dn_session(df):
        try:
            from structure_readout import _structure_side

            side = _structure_side(chosen.get("direction"), close, levels.get("defense_px"))
        except Exception:
            side = chosen.get("direction")
        if side != "bear":
            secondary.append("locked_dn_targets_suppressed")
    if str(chosen.get("primary_code") or "") == "DISPOSITION_RANGE":
        try:
            from headless_core import parabolic_run_hit, parabolic_sub_tag

            if parabolic_run_hit(df):
                secondary.append(str(parabolic_sub_tag(df) or "parabolic_continuation").lower())
        except Exception:
            pass
    if sub_tag == "PARABOLIC_EXHAUST_WARN":
        vol_ok = True
        try:
            vol_ok = float(df["volume"].iloc[-1] or 0) > 0
        except Exception:
            vol_ok = False
        if vol_ok and len(df) >= 6:
            avg5 = float(df["volume"].astype(float).iloc[-6:-1].mean() or 0)
            last_vol = float(df["volume"].iloc[-1] or 0)
            black = float(df["close"].iloc[-1]) < float(df["open"].iloc[-1])
            ma5 = float(df["close"].astype(float).tail(5).mean())
            if avg5 > 0 and last_vol >= avg5 * 1.5 and black:
                secondary.append("high_vol_distribution")
                risk_note = "高檔爆量長黑倒貨警戒"
            elif float(df["close"].iloc[-1]) >= ma5:
                secondary.append("low_vol_consolidation_warn")
                risk_note = "高檔量縮守均線整理警戒"
    bars_present = bool(minute_bars) or bool(getattr(res, "bars60", None))
    match_status = "confirmed" if str(chosen.get("layer") or "") in ("wave", "abc", "pattern") and _pattern_confirmed(scan.get("primary") if isinstance(scan.get("primary"), dict) else None) else "open"
    if str(chosen.get("primary_code") or "") in ABC_MODES and _abc_confirmed(res):
        match_status = "confirmed"
    match_status = _downgrade_bear_unbroken_confirm(match_status, df, chosen, scan, res, market)
    launch_ok = match_status == "confirmed" and str(chosen.get("primary_code") or "") not in REGIME + EXTREME + ("POST_BREAK_UNDECIDED", "POST_BREAK_RECLAIM_WATCH", "GAP_EXHAUSTION")
    if str(chosen.get("primary_code") or "") in ABC_MODES and not _abc_confirmed(res):
        launch_ok = False
        match_status = "open"
    quant = _quant_gate(res, df, chosen, levels, market, scan=scan if isinstance(scan, dict) else {})
    basis = quant.pop("launch_basis", None) or {}
    if quant["quant_launch_blocked"]:
        launch_ok = False
    # 個股頁只認 quant_launch_blocked，所以結構與風報比的把關也走同一個出口。
    if launch_ok:
        holds = launch_holds(df, chosen, basis)
        if holds:
            quant = dict(quant)
            # 畫面只列第一個原因；完整原因留在 risk_note。
            quant["quant_downgrade_flags"] = list(quant["quant_downgrade_flags"]) + [holds[0][0]]
            quant["quant_launch_blocked"] = True
            launch_ok = False
            risk_note = risk_note or "；".join(note for _, note in holds)
    if str(chosen.get("primary_code") or "") == "PARABOLIC_RUN":
        flags = list(quant["quant_downgrade_flags"]) + list(quant["quant_soft_flags"])
        if not any(str(f).startswith(("ma20_bias", "climax_vol")) for f in flags):
            quant = dict(quant)
            quant["quant_soft_flags"] = list(quant["quant_soft_flags"]) + ["parabolic_chase_warn"]
    mtf = mtf_decision(
        chosen.get("direction"),
        getattr(res, "mtf_60_dir", None),
        bars_present=bars_present,
        nonwave=nonwave,
        match_status=match_status,
        launch_allowed=launch_ok,
        primary=str(chosen.get("primary_code") or ""),
    )
    if sub_tag == "PARABOLIC_EXHAUST_WARN":
        mtf = {"mtf_resonance": None, "mtf_reason": "parabolic_exhaust_warn"}
    elim = []
    for row in scan.get("elim_rows") or []:
        item = dict(row)
        reasons = list(item.get("reject_reasons") or [])
        if not reasons:
            reasons = ["not_primary"]
        item["reject_reasons"] = reasons
        elim.append(item)
    name_zh = verdict_name_zh(chosen.get("primary_code"), scan if isinstance(scan, dict) else None)
    return {
        "primary_code": chosen.get("primary_code"),
        "primary_name_zh": name_zh,
        "summary_1line": name_zh,
        "direction": chosen.get("direction"),
        "launch_allowed": bool(launch_ok),
        "layer": chosen.get("layer"),
        "held": bool(chosen.get("held")),
        "hold_reason": chosen.get("hold_reason"),
        "post_break_phase": (getattr(res, "post_break", None) or {}).get("phase"),
        "raw_primary": raw.get("primary_code"),
        "raw_direction": raw.get("direction"),
        "defense_px": levels.get("defense_px"),
        "invalidation_px": levels.get("invalidation_px"),
        "level_contract": levels,
        "targets": _targets(res, market),
        "alternatives": alternatives[:2],
        "elim_rows": elim,
        "nonwave_state": nonwave,
        "in_fill_window": bool(window.get("in_fill_window")),
        "dual_basis": dual,
        "mtf_resonance": mtf["mtf_resonance"],
        "mtf_reason": mtf["mtf_reason"],
        "structure_role": raw.get("role"),
        "sub_tag": sub_tag,
        "risk_note": risk_note,
        "secondary_flags": secondary,
        "match_status": match_status,
        "quant_downgrade_flags": quant["quant_downgrade_flags"],
        "quant_soft_flags": quant["quant_soft_flags"],
        "quant_launch_blocked": quant["quant_launch_blocked"],
        "near_high_guard": bool(raw.get("near_high_guard")),
        **underlying_wave(res),
    }


def _downgrade_bear_unbroken_confirm(
    match_status: str,
    df: pd.DataFrame,
    chosen: Dict[str, Any],
    scan: Dict[str, Any],
    res: Any,
    market: str,
) -> str:
    """空方重錨後的最終確認價若尚未被收盤跌破，不得維持 confirmed。"""
    if match_status != "confirmed" or str(chosen.get("direction") or "") != "bear":
        return match_status
    if df is None or df.empty:
        return match_status
    try:
        from structure_readout import confirm_stage

        stage = confirm_stage(
            str(chosen.get("primary_code") or ""),
            chosen.get("direction"),
            df,
            scan if isinstance(scan, dict) else {},
            getattr(res, "post_break", None) or {},
            market,
        )
        confirm_px = stage.get("confirm_px")
        if confirm_px is None:
            return match_status
        if float(df["close"].iloc[-1]) > float(confirm_px):
            return "open"
    except Exception:
        return match_status
    return match_status


def _quant_gate(
    res: Any,
    df: pd.DataFrame,
    chosen: Dict[str, Any],
    levels: Dict[str, Any],
    market: str,
    scan: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """量化降權與目標合理性：與 phase3_eval.launch_allowed 同一個出口，算不出就不擋。"""
    empty = {"quant_downgrade_flags": [], "quant_soft_flags": [], "quant_launch_blocked": False}
    code = str(chosen.get("primary_code") or "")
    try:
        from headless_core import quant_downgrade
        from structure_readout import (
            build_targets,
            confirm_stage,
            drop_inverted_parabolic_confirm,
            separate_defense,
        )
    except Exception:
        return empty
    target_flags: List[str] = []
    basis: Dict[str, Any] = {}
    try:
        direction = chosen.get("direction")
        defense, invalidation, _ = separate_defense(
            df, levels.get("defense_px"), levels.get("invalidation_px"),
            bull=str(direction or "") != "bear", market=market, primary_code=code,
            liquidity_frozen=code in FREEZE_CODES,
        )
        scan_dict = scan if isinstance(scan, dict) else {}
        disposition = code == "DISPOSITION_RANGE"
        stage = confirm_stage(
            code, direction, df, scan_dict,
            getattr(res, "post_break", None) or {},
            market,
            disposition=disposition,
            defense_px=defense,
        )
        locked_confirm = code in ("LIQUIDITY_FROZEN", "INSUFFICIENT_DATA", "DISPOSITION_RANGE")
        if (not locked_confirm) and stage.get("confirm_px") is None:
            pattern = getattr(res, "chart_pattern", None)
            neck = getattr(pattern, "neck", None)
            if neck:
                stage = dict(stage)
                px = round_tw_tick(float(neck), market=market)
                stage["confirm_px"] = float(px) if px else None
        stage = drop_inverted_parabolic_confirm(
            stage, primary=code, direction=direction, defense_px=defense,
        )
        pack = build_targets(
            res, df,
            close=float(df["close"].iloc[-1]),
            invalidation=invalidation,
            market=market,
            frozen=code in ("LIQUIDITY_FROZEN", "INSUFFICIENT_DATA"),
            direction=direction,
            defense=defense,
            confirm_px=stage.get("confirm_px"),
        )
        target_flags = list(pack.get("target_flags") or [])
        first = next((t for t in pack.get("targets") or [] if isinstance(t, dict) and t.get("status") != "reached"), {})
        basis = {"confirm_px": stage.get("confirm_px"), "rr1": first.get("rr_ratio")}
    except Exception:
        target_flags = []
    try:
        out = dict(quant_downgrade(df, direction=chosen.get("direction"), market=market, res=res, target_flags=target_flags))
    except Exception:
        return empty
    out["launch_basis"] = basis
    return out


def launch_holds(df: pd.DataFrame, chosen: Dict[str, Any], basis: Dict[str, Any]) -> List[tuple]:
    """已確認的多方結構還要過兩關才放行啟動，門檻與結構檢核、暫避評級同一套。

    1. 收盤已越過確認價，但到第一目標的賺賠比不足：屬低風報不追區。
       確認價還在上方時，啟動仍是等突破的條件式觀察，不在此擋。
    2. 落在暫避評級（收盤未站上季線、連續跌停、暫避型態）。
    只有多方會亮進攻綠燈；空方與雙向觀察本來就不亮綠燈，這裡不改。
    """
    from stock_risk_brief import RR1_MIN, T4_CODES, _limit_lock

    if str(chosen.get("direction") or "") != "bull" or df is None or df.empty:
        return []
    holds: List[tuple] = []
    closes = df["close"].astype(float)
    close = float(closes.iloc[-1])
    confirm = _num(basis.get("confirm_px"))
    try:
        rr1 = float(basis["rr1"]) if basis.get("rr1") is not None else None
    except (TypeError, ValueError):
        rr1 = None
    if confirm is not None and rr1 is not None and close >= confirm and rr1 < RR1_MIN:
        holds.append(("target_rr_too_low", "賺賠比偏低・不追價"))
    if str(chosen.get("primary_code") or "") in T4_CODES:
        holds.append(("avoid_grade_structure", "暫避型態・先觀望"))
    elif len(closes) >= 60 and close <= float(closes.tail(60).mean()):
        holds.append(("avoid_grade_below_ma60", "未站上季線・先觀望"))
    elif len(closes) >= 3 and "low" in df.columns:
        tail = df.tail(3)
        if _limit_lock([{"c": c, "l": lo} for c, lo in zip(tail["close"].astype(float), tail["low"].astype(float))]):
            holds.append(("avoid_grade_limit_lock", "連續跌停・先觀望"))
    return holds
