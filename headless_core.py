"""Phase 2B 無頭契約。只加 JSON 欄，不改主判回傳順序，不畫圖。"""
from __future__ import annotations

import copy
import os
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from fib_projection_engine import (
    confluence_clusters,
    conservative_rr,
    filter_w4_overlap,
    flat_b_band,
    measured_targets,
    retrace_levels,
)
from wave_price_basis import round_tw_tick

SCALES = {
    "low": ((0.10, 1.8), (0.08, 1.5), (0.06, 1.3), (0.05, 1.1)),
    "mid": ((0.16, 1.8), (0.13, 1.5), (0.10, 1.3), (0.08, 1.1)),
    "high": ((0.18, 2.0), (0.16, 1.7), (0.14, 1.4), (0.12, 1.2)),
}
INDEX_MARKETS = {"TWII", "OTC", "INDEX"}
LOW_ETF = {"0050", "0056", "006208", "00878"}
KINETIC_SLOW = "動能異常／提防平台整理或假突破"
REBOUND_C = "反彈 C 波"
MINUTE_MISSING = "分K暫缺，僅日K單段"
BULL_LEVEL_NOTE = "多方 defense 是先碰到的支撐，invalidation 是更深的取消線"

NONWAVE_ORDER = (
    "LIQUIDITY_FROZEN",
    "DISPOSITION_RANGE",
    "EX_RIGHTS_RESET",
    "INSUFFICIENT_DATA",
    "PARABOLIC_RUN",
    "PANIC_CAPITULATION",
    "APPROACHING_DOWN_BREAKOUT",
    "APPROACHING_UP_BREAKDOWN",
    "COILING_SQUEEZE_WAIT",
    "BOX_ACCUMULATION",
    "BOX_CONTINUATION",
    "BOX_DISTRIBUTION",
    "CHANNEL_DRIFT",
    "TREND_DRIFT",
    "GAP_DISLOCATION_DIGEST",
    "POST_BREAK_UNDECIDED",
    "FAILED_PATTERN_DIGEST",
    "CHOP_WHIPSAW",
    "NO_CLEAR_STRUCTURE",
)


EMERGING_FROZEN_LOTS = 20.0
EMERGING_LIQUID_WINDOW = 20
_PRIOR_CACHE_MAX = 128
_PRIOR_TTL_LIVE_S = 60.0
_PRIOR_TTL_FIXED_S = 300.0
_PRIOR_LOCK = threading.Lock()
_PRIOR_CACHE: "OrderedDict[tuple, Tuple[float, Any]]" = OrderedDict()


def _lots(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None


def emerging_liquidity_frozen(volumes: Optional[Sequence[Any]], last_lots: Optional[float]) -> bool:
    """興櫃流動性凍結：末日量或近 20 日任一日不足 20 張（單位：張），或沒有有效量能。

    興櫃無漲跌幅、成交零星，只看末日量會讓偶爾放量的冷門股被當成活躍；要近窗每日都達標才算有量。
    """
    last = _lots(last_lots)
    if last is None or last < EMERGING_FROZEN_LOTS:
        return True
    tail = list(volumes if volumes is not None else [])[-EMERGING_LIQUID_WINDOW:]
    if not tail:
        return True
    for raw in tail:
        lots = _lots(raw)
        if lots is None or lots < EMERGING_FROZEN_LOTS:
            return True
    return False


def _tick(px: float) -> float:
    return float(round_tw_tick(px)) if px and px > 0 else 0.0


def atr_pct(df: pd.DataFrame) -> Optional[float]:
    if df is None or len(df) < 15:
        return None
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    prev = close.shift(1)
    tr = pd.concat([(high - low), (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    atr = float(tr.tail(14).mean())
    last = float(close.iloc[-1])
    if last <= 0 or not np.isfinite(atr):
        return None
    return atr / last * 100.0


def raw_scale_tier(atr: Optional[float], market: str = "") -> str:
    code = str(market or "").upper()
    if code in INDEX_MARKETS or code in LOW_ETF:
        return "low"
    if atr is None:
        return "mid"
    if atr < 1.8:
        return "low"
    if atr <= 3.5:
        return "mid"
    return "high"


def scale_tier(atr: Optional[float], market: str = "", prev: Optional[str] = None, hold_days: int = 0) -> str:
    """跨門檻要超過 ±0.25 個百分點，或新側連續 5 日，才換檔。大盤鎖低波動。"""
    code = str(market or "").upper()
    if code in INDEX_MARKETS:
        return "low"
    raw = raw_scale_tier(atr, market)
    if prev not in SCALES or prev == raw or atr is None:
        return raw
    if int(hold_days) >= 5:
        return raw
    if prev == "low" and atr >= 2.05:
        return "mid"
    if prev == "mid" and atr <= 1.55:
        return "low"
    if prev == "mid" and atr >= 3.75:
        return "high"
    if prev == "high" and atr <= 3.25:
        return "mid"
    return prev


def _level_num(value: Any) -> Optional[float]:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num <= 0:
        return None
    return num


def align_levels(close: float, defense: Optional[float], invalidation: Optional[float], *, bull: bool) -> Dict[str, Any]:
    """多方：較近的支撐當 defense，較深的取消線當 invalidation。空方對稱。原始兩欄照留。"""
    px = float(close)
    raw = {"raw_defense": defense, "raw_invalidation": invalidation, "semantics": BULL_LEVEL_NOTE if bull else "空方 defense 是先碰到的壓力，invalidation 是更遠的取消線"}
    vals = []
    for v in (defense, invalidation):
        num = _level_num(v)
        if num is not None:
            vals.append(num)
    ordered_def = defense
    ordered_inv = invalidation
    if bull:
        # 下檔防守只收 <= 收盤的價位。高於收盤的阻力或空方失效價不得回填成防守價。
        below = [v for v in vals if v <= px]
        if len(below) >= 2:
            ordered_def = max(below)
            ordered_inv = min(below)
        elif len(below) == 1:
            ordered_def = below[0]
            ordered_inv = below[0]
        else:
            ordered_def = None
            ordered_inv = None
    else:
        # 上檔防守只收 >= 收盤的價位。低於收盤的支撐不得回填成空方防守價。
        above = [v for v in vals if v >= px]
        if len(above) >= 2:
            ordered_def = min(above)
            ordered_inv = max(above)
        elif len(above) == 1:
            ordered_def = above[0]
            ordered_inv = above[0]
        else:
            ordered_def = None
            ordered_inv = None
    d_num = _level_num(ordered_def)
    i_num = _level_num(ordered_inv)
    if d_num is not None and i_num is not None:
        if bull and i_num > d_num:
            ordered_def, ordered_inv = i_num, d_num
        elif (not bull) and d_num > i_num:
            ordered_def, ordered_inv = i_num, d_num
    raw["defense_level"] = ordered_def
    raw["invalidation_level"] = ordered_inv
    raw["defense_px"] = ordered_def
    raw["invalidation_px"] = ordered_inv
    return raw


def mtf_resonance_label(direction: Any, mtf_dir: Any, *, bars_present: bool, nonwave: str = "") -> Optional[str]:
    """共振標只從單一判定出口產生。凍結或缺少 60 分 K 回 unavailable。"""
    from single_verdict import mtf_decision

    return mtf_decision(direction, mtf_dir, bars_present=bars_present, nonwave=nonwave).get("mtf_resonance")


def leg_kinetics(start_px: float, end_px: float, bars: int, vol_leg: Optional[float], vol_base: Optional[float], *, role: str = "") -> Dict[str, Any]:
    bars = max(int(bars), 1)
    slope = ((float(end_px) - float(start_px)) / max(abs(float(start_px)), 1e-9) * 100.0) / bars
    vr = None
    if vol_leg is not None and vol_base and vol_base > 0:
        vr = float(vol_leg) / float(vol_base)
    slow = role in ("W3", "ZIGZAG_C") and abs(slope) < 0.35 and vr is not None and vr < 0.8
    return {
        "role": role,
        "slope_pct_per_day": round(slope, 4),
        "vol_ratio": None if vr is None else round(vr, 4),
        "flag": KINETIC_SLOW if slow else None,
    }


def bull_done_abc(df: pd.DataFrame, wave5_idx: int) -> Optional[Dict[str, Any]]:
    """多頭五波走完後：A 下、B 上、C 下。B 站上第5浪高且沒放量＝破頭翻。"""
    if df is None or wave5_idx < 5 or wave5_idx >= len(df) - 6:
        return None
    top = float(df["high"].iloc[wave5_idx])
    after = df.iloc[wave5_idx + 1 :]
    if len(after) < 6:
        return None
    a_idx = wave5_idx + 1 + int(np.argmin(after["low"].to_numpy()))
    a_px = float(df["low"].iloc[a_idx])
    if a_idx >= len(df) - 2 or a_px >= top:
        return None
    mid = df.iloc[a_idx + 1 :]
    if len(mid) < 2:
        return None
    b_idx = a_idx + 1 + int(np.argmax(mid["high"].to_numpy()))
    b_px = float(df["high"].iloc[b_idx])
    c_idx = len(df) - 1
    c_px = float(df["close"].iloc[c_idx])
    a_vol = float(df["volume"].iloc[wave5_idx + 1 : a_idx + 1].mean())
    b_vol = float(df["volume"].iloc[a_idx + 1 : b_idx + 1].mean()) if b_idx > a_idx else a_vol
    upthrust = b_px > top * 1.001 and b_vol < a_vol * 0.9
    targets = measured_targets(b_px, a_px, bull=False)
    return {
        "kind": "BULL_DONE_ABC",
        "A": {"idx": a_idx, "price": _tick(a_px)},
        "B": {"idx": b_idx, "price": _tick(b_px), "upthrust": upthrust},
        "C": {"idx": c_idx, "price": _tick(c_px)},
        "c_targets": targets["linear_target"],
        "label": "破頭翻" if upthrust else "A下B上C下",
    }


def downward_corrective(df: pd.DataFrame) -> Optional[Dict[str, Any]]:
    """自高點 H 抓 H-L-H，與向上 L-H-L 對稱。回撤 0.30–0.85 才算。"""
    if df is None or len(df) < 30:
        return None
    high = df["high"].astype(float).to_numpy()
    low = df["low"].astype(float).to_numpy()
    h1 = int(np.argmax(high[:-8]))
    seg = low[h1 + 1 :]
    if len(seg) < 4:
        return None
    l_idx = h1 + 1 + int(np.argmin(seg[:-2]))
    h2 = l_idx + 1 + int(np.argmax(high[l_idx + 1 :]))
    drop = float(high[h1] - low[l_idx])
    bounce = float(high[h2] - low[l_idx])
    if drop <= 0:
        return None
    ratio = bounce / drop
    if not (0.30 <= ratio <= 0.85):
        return None
    if high[h2] >= high[h1]:
        return None
    c_target = _tick(high[h2] - drop)
    return {
        "kind": "CORRECTIVE_ABC_DOWN",
        "H": _tick(float(high[h1])),
        "L": _tick(float(low[l_idx])),
        "B": _tick(float(high[h2])),
        "retrace": round(ratio, 4),
        "c_target": c_target if c_target > 0 else None,
    }


def c_follow_state(
    *,
    clean_five: bool,
    volume_break: bool,
    pullback_three_holds: bool,
) -> str:
    """三關都過才離開反彈 C 波。"""
    if clean_five and volume_break and pullback_three_holds:
        return "新推動"
    return REBOUND_C


def split_subwaves(done: bool, minute_bars: Optional[Sequence[Any]], nodes: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """走完的大浪釘端點；進行中的浪才用 60 分 K。沒有分 K 不拿日 K 充數。"""
    if done:
        kinds = [str(n.get("kind") or "") for n in nodes]
        alt = all(kinds[i] != kinds[i + 1] for i in range(len(kinds) - 1)) if len(kinds) >= 2 else True
        return {
            "confirmed_subwaves": list(nodes),
            "active_subwaves": [],
            "alternation_ok": alt,
            "minute_note": None,
        }
    if not minute_bars:
        return {
            "confirmed_subwaves": [],
            "active_subwaves": [],
            "alternation_ok": False,
            "minute_note": MINUTE_MISSING,
        }
    active = [dict(n, status="進行中暫定") for n in nodes]
    return {
        "confirmed_subwaves": [],
        "active_subwaves": active,
        "alternation_ok": True,
        "minute_note": "進行中暫定",
    }


def rail_fit(df: pd.DataFrame) -> Optional[Dict[str, float]]:
    """近 30 根高低點迴歸軌：最後一根價位、斜率、窗首擬合價。"""
    if df is None or len(df) < 20:
        return None
    n = min(30, len(df))
    y = np.arange(len(df))
    high = df["high"].astype(float).to_numpy()
    low = df["low"].astype(float).to_numpy()
    up = np.polyfit(y[-n:], high[-n:], 1)
    dn = np.polyfit(y[-n:], low[-n:], 1)
    last = len(df) - 1
    first = last - n + 1
    return {
        "up_px": float(np.polyval(up, last)),
        "dn_px": float(np.polyval(dn, last)),
        "up_slope": float(up[0]),
        "dn_slope": float(dn[0]),
        "up_start": float(np.polyval(up, first)),
        "dn_start": float(np.polyval(dn, first)),
    }


def rail_prices(df: pd.DataFrame) -> Tuple[Optional[float], Optional[float]]:
    """近 30 根高低點迴歸軌在最後一根的價位。"""
    fit = rail_fit(df)
    if not fit:
        return None, None
    return fit["up_px"], fit["dn_px"]


def _rail_distance(df: pd.DataFrame) -> Tuple[Optional[float], Optional[float]]:
    up_px, dn_px = rail_prices(df)
    if up_px is None or dn_px is None:
        return None, None
    close = float(df["close"].iloc[-1])
    above = (up_px - close) / close if up_px > close else None
    below = (close - dn_px) / close if close > dn_px else None
    return above, below


def _limit_locked(df: pd.DataFrame, idx: int, *, up: bool) -> bool:
    if df is None or idx < 1 or idx >= len(df):
        return False
    from wave_core_guard import _limit_pair

    prev = float(df["close"].iloc[idx - 1])
    hi = float(df["high"].iloc[idx])
    lo = float(df["low"].iloc[idx])
    close = float(df["close"].iloc[idx])
    limit_up, limit_dn = _limit_pair(prev)
    if up:
        return limit_up > 0 and close >= limit_up - 1e-6 and abs(close - hi) <= max(close * 0.001, 0.02)
    return limit_dn > 0 and close <= limit_dn + 1e-6 and abs(close - lo) <= max(close * 0.001, 0.02)


def _long_body(df: pd.DataFrame, idx: int, *, bull: bool) -> bool:
    from wave_core_guard import BODY_LONG_MIN

    o = float(df["open"].iloc[idx])
    h = float(df["high"].iloc[idx])
    lo = float(df["low"].iloc[idx])
    c = float(df["close"].iloc[idx])
    rng = max(h - lo, 1e-9)
    body = abs(c - o) / rng
    if bull:
        return c > o and body >= BODY_LONG_MIN
    return c < o and body >= BODY_LONG_MIN


def parabolic_run_hit(df: pd.DataFrame) -> bool:
    """§8.3 高乖離：連漲停、MA20 乖離加連續長紅，或 20 日漲幅達 40%。

    MA20、乖離、20 日漲幅都讀傳入框的 close。attach_headless 傳入 structure_df，
    也就是點時前復權收盤。未對上當日原始跳空的 heuristic_gap 不進入還原，
    避免把假缺口算成假過熱。
    """
    if df is None or len(df) < 20:
        return False
    close = df["close"].astype(float)
    chg = float(close.iloc[-1] / close.iloc[-20] - 1.0)
    if chg >= 0.40:
        return True
    if _limit_locked(df, len(df) - 1, up=True) and _limit_locked(df, len(df) - 2, up=True):
        return True
    ma20 = float(close.tail(20).mean())
    bias = float(close.iloc[-1] / ma20 - 1.0) if ma20 else 0.0
    if bias >= 0.18 and _long_body(df, len(df) - 1, bull=True) and _long_body(df, len(df) - 2, bull=True):
        return True
    return False


def panic_capitulation_hit(df: pd.DataFrame) -> bool:
    """與 PARABOLIC_RUN 對稱的恐慌殺盤，不得計入一般多空啟動。

    20 日跌幅、MA20、乖離都讀傳入框的 close，與 parabolic_run_hit 同一口徑。
    """
    if df is None or len(df) < 20:
        return False
    close = df["close"].astype(float)
    chg = float(close.iloc[-1] / close.iloc[-20] - 1.0)
    if chg <= -0.25:
        return True
    if _limit_locked(df, len(df) - 1, up=False) and _limit_locked(df, len(df) - 2, up=False):
        return True
    ma20 = float(close.tail(20).mean())
    bias = float(close.iloc[-1] / ma20 - 1.0) if ma20 else 0.0
    if bias <= -0.18 and _long_body(df, len(df) - 1, bull=False) and _long_body(df, len(df) - 2, bull=False):
        return True
    return False


def parabolic_sub_tag(df: pd.DataFrame) -> str:
    """連漲停或強勢紅 K 為延續；當日轉黑、長上影或吞噬則警戒。"""
    if df is None or len(df) < 2:
        return "PARABOLIC_CONTINUATION"
    from wave_core_guard import naked_k_classify

    last = naked_k_classify(df, -1)
    o = float(df["open"].iloc[-1])
    c = float(df["close"].iloc[-1])
    prev_c = float(df["close"].iloc[-2])
    prev_o = float(df["open"].iloc[-2])
    code = str(last.get("code") or "")
    engulf = c < o and o >= max(prev_o, prev_c) and c <= min(prev_o, prev_c)
    exhaust = (
        c < o
        or c < prev_c
        or code in {"UPPER_WICK", "LONG_BLACK", "STRONG_BLACK"}
        or engulf
    )
    if exhaust and not bool(last.get("locked_up")):
        return "PARABOLIC_EXHAUST_WARN"
    return "PARABOLIC_CONTINUATION"


QUANT_MV20_MIN_LOTS = 500.0
QUANT_BIAS_HARD = 0.20
QUANT_BIAS_SOFT = 0.15
QUANT_CLIMAX_X = 3.0
QUANT_CLIMAX_SEVERE_X = 4.0
BEAR_BARE_K = frozenset({"LONG_BLACK", "STRONG_BLACK", "UPPER_WICK", "locked_dn"})
QUANT_HARD_TARGET_FLAGS = ("target_inverted", "target_rr_too_low")


def _vol_series(df: pd.DataFrame) -> Optional[pd.Series]:
    if df is None or "volume" not in getattr(df, "columns", []):
        return None
    vol = pd.to_numeric(df["volume"], errors="coerce")
    if vol.isna().all() or float(vol.fillna(0).abs().sum()) <= 0:
        return None
    return vol.astype(float)


def quant_downgrade(
    df: pd.DataFrame,
    *,
    direction: Any,
    market: str = "",
    res: Any = None,
    target_flags: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """§10.6 量化降權雙閘的唯一出口。只讀到 T 為止的日K，量能單位是張；缺欄就略過該條，不拋例外。

    硬旗標任一成立即壓 launch；軟旗標只記錄。不改主判、不改 match_status。
    """
    hard: List[str] = []
    soft: List[str] = []
    side = str(direction or "")
    index_market = str(market or "").upper() in INDEX_MARKETS
    n = 0 if df is None else len(df)
    if n >= 2 and {"close", "open", "high", "low"}.issubset(getattr(df, "columns", [])):
        close = df["close"].astype(float)
        last = float(close.iloc[-1])
        vol = None if index_market else _vol_series(df)
        if vol is None and not index_market:
            soft.append("volume_missing")
        if vol is not None and n >= 20:
            mv20 = float(vol.tail(20).fillna(0).mean())
            if mv20 < QUANT_MV20_MIN_LOTS:
                hard.append("thin_liquidity_mv20_lt_500")
        if vol is not None and n >= 21:
            base = float(vol.iloc[-21:-1].fillna(0).mean())
            today = float(vol.iloc[-1] if vol.iloc[-1] == vol.iloc[-1] else 0.0)
            if base > 0 and today >= QUANT_CLIMAX_X * base:
                hard.append("climax_vol_3x")
                if today >= QUANT_CLIMAX_SEVERE_X * base:
                    hard.append("climax_vol_4x_severe")
        if side == "bull" and n >= 20:
            ma20 = float(close.tail(20).mean())
            if n >= 60:
                ma60 = float(close.tail(60).mean())
                if last < ma20 and last < ma60:
                    hard.append("below_ma20_and_ma60")
            bias = last / ma20 - 1.0 if ma20 > 0 else 0.0
            if bias >= QUANT_BIAS_HARD - 1e-12:
                hard.append("ma20_bias_ge_20pct")
            elif bias >= QUANT_BIAS_SOFT - 1e-12:
                soft.append("ma20_bias_15_20_soft")
        if side == "bull":
            try:
                from wave_core_guard import naked_k_classify

                bar = naked_k_classify(df, -1)
                if bool(bar.get("locked_dn")) or str(bar.get("code") or "") in BEAR_BARE_K:
                    hard.append("bare_k_bear_conflict")
            except Exception:
                pass
            if res is not None and n >= 8:
                try:
                    from main_force_intent import read_intent

                    intent = read_intent(df, res)
                    if bool(intent.veto_green) or bool(intent.abandon):
                        hard.append("intent_distribution_conflict")
                except Exception:
                    pass
    for flag in target_flags or []:
        if flag in QUANT_HARD_TARGET_FLAGS:
            hard.append(flag)
        elif flag:
            soft.append(flag)
    hard = list(dict.fromkeys(hard))
    soft = list(dict.fromkeys(soft))
    return {"quant_downgrade_flags": hard, "quant_soft_flags": soft, "quant_launch_blocked": bool(hard)}


def classify_nonwave(df: pd.DataFrame, *, vol_reliable: bool = True, disposition: bool = False, ex_rights: bool = False, emerging_lots: Optional[float] = None, failed: bool = False, post_break: bool = False, emerging: bool = False, reclaim_watch: bool = False) -> str:
    if df is None or len(df) < 20:
        return "INSUFFICIENT_DATA"
    if emerging and not vol_reliable:
        return "LIQUIDITY_FROZEN"
    if emerging_lots is not None and emerging_lots < 20:
        return "LIQUIDITY_FROZEN"
    if not vol_reliable and float(df["volume"].iloc[-1] or 0) <= 0:
        return "LIQUIDITY_FROZEN"
    if disposition:
        return "DISPOSITION_RANGE"
    if ex_rights:
        return "EX_RIGHTS_RESET"
    close = df["close"].astype(float)
    # 規格 §8.3：PARABOLIC_RUN 任一成立即歸入，且不得當啟動買訊。
    # (a) 連 2 日漲停鎖死；(b) MA20 正乖離 >= 18% 且近端連續長紅實體；
    # (c) 近 20 交易日漲幅 >= 40%（既有實碼條件）。PANIC 對稱用跌停／負乖離／-25%。
    if parabolic_run_hit(df):
        return "PARABOLIC_RUN"
    if panic_capitulation_hit(df):
        return "PANIC_CAPITULATION"
    if reclaim_watch:
        return "POST_BREAK_RECLAIM_WATCH"
    # §8.3 Priority 3／4：下降壓力軌下方準備向上突破；上升支撐軌上方準備向下跌破。
    # 距離用 (upper_rail - close) / close 與 (close - lower_rail) / close。
    fit = rail_fit(df)
    if fit:
        close_px = float(close.iloc[-1])
        high_px = float(df["high"].iloc[-1])
        low_px = float(df["low"].iloc[-1])
        up_px = float(fit["up_px"])
        dn_px = float(fit["dn_px"])
        if fit["up_slope"] < 0 and close_px > 0 and up_px > close_px:
            dist_below = (up_px - close_px) / close_px
            # 影線刺穿仍須收盤離壓力軌不超過 6%，避免長上影爆殺後誤標準備突破。
            pierced = high_px >= up_px and dist_below <= 0.06
            prior_low = float(df["low"].astype(float).iloc[-21:-1].min()) if len(df) >= 21 else low_px
            prior_high = float(df["high"].astype(float).iloc[-21:-1].max()) if len(df) >= 21 else high_px
            # §8.3：未破近期低點，且高點未再創高。影線可以刺軌，收盤與高點仍受這兩條約束。
            structure_ok = low_px >= prior_low and high_px <= prior_high
            if structure_ok and dist_below <= 0.06 and (dist_below <= 0.030 or pierced):
                return "APPROACHING_DOWN_BREAKOUT"
        if fit["dn_slope"] > 0 and dn_px > 0 and close_px > dn_px:
            dist_above = (close_px - dn_px) / close_px
            pierced = low_px <= dn_px and dist_above <= 0.06
            prior_low = float(df["low"].astype(float).iloc[-21:-1].min()) if len(df) >= 21 else low_px
            prior_high = float(df["high"].astype(float).iloc[-21:-1].max()) if len(df) >= 21 else high_px
            structure_ok = high_px <= prior_high and low_px >= prior_low
            if structure_ok and dist_above <= 0.06 and (dist_above <= 0.030 or pierced):
                return "APPROACHING_UP_BREAKDOWN"
    # 跌破後若仍落在貼軌窗之外，不可掉進趨勢漂移，否則未確認反彈會遞補主判。
    if post_break:
        return "POST_BREAK_UNDECIDED"
    above, below = _rail_distance(df)
    span = float(close.tail(20).max() / max(close.tail(20).min(), 1e-9) - 1.0)
    ma5 = float(close.tail(5).mean())
    ma10 = float(close.tail(10).mean())
    ma20 = float(close.tail(20).mean())
    tangle = max(ma5, ma10, ma20) / max(min(ma5, ma10, ma20), 1e-9) - 1.0
    if span <= 0.06 and tangle <= 0.02:
        return "COILING_SQUEEZE_WAIT"
    if 0.04 <= span <= 0.25 and len(df) >= 20:
        pos = (float(close.iloc[-1]) - float(close.tail(20).min())) / max(float(close.tail(20).max() - close.tail(20).min()), 1e-9)
        if pos <= 0.33:
            return "BOX_ACCUMULATION"
        if pos >= 0.67:
            return "BOX_DISTRIBUTION"
        return "BOX_CONTINUATION"
    if above is not None and below is not None and above > 0.03 and below > 0.03:
        return "CHANNEL_DRIFT"
    if abs(float(close.iloc[-1] / close.iloc[-10] - 1.0)) >= 0.08:
        gap = abs(float(df["open"].iloc[-1]) - float(close.iloc[-2])) / max(float(close.iloc[-2]), 1e-9)
        if gap >= 0.03:
            return "GAP_DISLOCATION_DIGEST"
        return "TREND_DRIFT"
    if failed:
        return "FAILED_PATTERN_DIGEST"
    if span > 0.12:
        return "CHOP_WHIPSAW"
    return "NO_CLEAR_STRUCTURE"


def thumbnail_def(res: Any, minute_bars: Optional[Sequence[Any]]) -> Dict[str, Any]:
    nodes = []
    for lab, piv in getattr(res, "major_pivots", None) or []:
        nodes.append({"label": str(lab), "idx": int(getattr(piv, "idx", 0)), "price": float(getattr(piv, "price", 0))})
    markers = []
    for name, px in (getattr(res, "targets", None) or {}).items():
        try:
            markers.append({"name": str(name), "price": float(px)})
        except (TypeError, ValueError):
            continue
    has_min = bool(minute_bars)
    return {
        "macro_tf": "D",
        "macro_waves_done": bool(nodes) and str(getattr(res, "structure_role", "")) != "CANDIDATE",
        "macro_wave_label": str(getattr(res, "stage_label", "") or getattr(res, "title", "") or ""),
        "sub_tf_source": "60m" if has_min else None,
        "sub_waves_count": len(getattr(res, "active_subwaves", None) or []) if has_min else 0,
        "macro_nodes": nodes,
        "projection_markers": markers,
        "minute_note": None if has_min else MINUTE_MISSING,
    }


def _candidate(res: Any) -> str:
    mode = str(getattr(res, "mode", ""))
    labels = [str(lab) for lab, _ in (getattr(res, "major_pivots", None) or [])]
    has4 = any(lab.startswith("(4)") or lab.startswith("空(4)") for lab in labels)
    if mode in ("IMPULSE_BULL", "IMPULSE_BEAR") and not has4:
        return "CANDIDATE"
    if mode in ("IMPULSE_BULL", "IMPULSE_BEAR", "BOTTOM_ABC_BOUNCE", "CORRECTIVE_ABC"):
        return "CONFIRMED"
    return "UNSET"


def state_match(res: Any, df: pd.DataFrame, scan: Dict[str, Any], nonwave: str) -> Dict[str, Any]:
    primary = scan.get("primary")
    prev = getattr(res, "prev_day_primary", None)
    frozen = nonwave == "LIQUIDITY_FROZEN"
    if frozen:
        code = "LIQUIDITY_FROZEN"
        name = "LIQUIDITY_FROZEN"
        direction = None
        matched = "nonwave"
        status = "open"
    else:
        code = primary["code"] if primary else nonwave
        name = (primary.get("name") or primary.get("code")) if primary else nonwave
        direction = (primary or {}).get("direction") or getattr(res, "direction", None)
        matched = "pattern" if primary else "nonwave"
        status = "confirmed" if primary and primary.get("price_confirmed") else "open"
    changed = prev is not None and prev != code
    return {
        "matched_layer": matched,
        "primary_code": code,
        "primary_name_zh": name,
        "match_status": status,
        "direction": direction,
        "summary_1line": str(getattr(res, "stage_label", "") or name),
        "prev_day_primary": prev,
        "state_change_reason": "主判更換" if changed else None,
        "vol_tag": scan.get("vol_tag"),
        "near_miss": (scan.get("near_miss") or [None])[0],
        "alternatives": [] if frozen else (scan.get("alternatives") or [])[:2],
        "elim_rows": scan.get("elim_rows") or [],
    }


def _ymd_cell(df: pd.DataFrame, idx: Any) -> str:
    if df is None or "date" not in getattr(df, "columns", []):
        return ""
    try:
        return "".join(ch for ch in str(df.loc[idx, "date"]) if ch.isdigit())[:8]
    except Exception:
        return ""


def projection_pack(df: pd.DataFrame, *, bull: bool, wave1_extreme: Optional[float] = None, unlocked: bool = False) -> Dict[str, Any]:
    if df is None or len(df) < 10:
        return {}
    from structure_readout import recent_swing_leg

    leg = recent_swing_leg(df, bull=bull)
    low_date = high_date = ""
    if leg is None:
        start = float(df["low"].iloc[-20:].min()) if bull else float(df["high"].iloc[-20:].max())
        end = float(df["high"].iloc[-20:].max()) if bull else float(df["low"].iloc[-20:].min())
        anchor = end
        try:
            if bull:
                low_date = _ymd_cell(df, df["low"].iloc[-20:].idxmin())
                high_date = _ymd_cell(df, df["high"].iloc[-20:].idxmax())
            else:
                high_date = _ymd_cell(df, df["high"].iloc[-20:].idxmax())
                low_date = _ymd_cell(df, df["low"].iloc[-20:].idxmin())
        except (ValueError, KeyError, TypeError):
            low_date = high_date = ""
    else:
        start, end, anchor = float(leg["leg_start"]), float(leg["leg_end"]), float(leg["anchor"])
        low_date = str(leg.get("start_date") or "") if bull else str(leg.get("end_date") or "")
        high_date = str(leg.get("end_date") or "") if bull else str(leg.get("start_date") or "")
    if start > end:
        low_px, high_px = float(end), float(start)
        low_date, high_date = high_date, low_date
    else:
        low_px, high_px = float(start), float(end)
    # 只用傳入這段的近端波段，不用全窗最低到最高，避免把歷史振幅再加一次。
    w4 = filter_w4_overlap(retrace_levels(start, end, kind="w4"), wave1_extreme, bull=bull)
    ext = measured_targets(start, end, bull=bull, unlocked=unlocked, anchor=anchor)
    retr = retrace_levels(start, end)
    marks = [{"price": px, "family": "retrace", "anchor": f"{start:.4f}-{end:.4f}", "name": f"回撤{k}"} for k, px in retr.items()]
    marks += [{"price": px, "family": "extension", "anchor": f"{start:.4f}-{end:.4f}", "name": f"等幅{k}"} for k, px in ext["linear_target"].items()]
    atr = None
    pct = atr_pct(df)
    if pct is not None:
        atr = pct / 100.0 * float(df["close"].iloc[-1])
    clusters = confluence_clusters(marks, float(df["close"].iloc[-1]), atr)
    direction = "回檔觀察" if bull else "反彈壓力"
    guide = (
        f"由 {low_date or '近低'} {low_px:.2f} 拉到 {high_date or '近高'} {high_px:.2f} 的黃金切割；"
        f"{'多頭回檔' if bull else '空頭反彈'}守住 0.618 視為結構仍在，跌破／越過 0.618 則這段測距失效改看更深一檔。"
    )
    return {
        "w4": w4,
        "extension": ext,
        "clusters": clusters,
        "flat_b": flat_b_band(start, end),
        "anchor_low_date": low_date or None,
        "anchor_low_px": round(low_px, 4),
        "anchor_high_date": high_date or None,
        "anchor_high_px": round(high_px, 4),
        "direction": direction,
        "ratios": {k: retr.get(k) for k in ("0.382", "0.500", "0.618", "0.786")},
        "fib_guide": guide,
    }


def _readonly_db_mtime() -> float:
    path = (os.getenv("WAYNE_DB_PATH") or os.getenv("DB_PATH") or "data/wayne_market.db").strip()
    try:
        return float(os.stat(path).st_mtime)
    except OSError:
        return 0.0


def _bar_sig(df: pd.DataFrame, idx: int) -> tuple:
    if df is None or getattr(df, "empty", True):
        return ("", 0.0, 0.0)
    row = df.iloc[idx]
    date = str(row["date"]) if "date" in df.columns else ""
    try:
        close = float(row["close"])
    except (TypeError, ValueError, KeyError):
        close = 0.0
    try:
        vol = float(row["volume"]) if "volume" in df.columns else 0.0
    except (TypeError, ValueError):
        vol = 0.0
    return (date, round(close, 6), round(vol, 4))


def _session_close_fixed(df: pd.DataFrame) -> bool:
    if df is None or getattr(df, "empty", True) or "date" not in getattr(df, "columns", []):
        return True
    as_of = "".join(ch for ch in str(df["date"].iloc[-1]) if ch.isdigit())[:8]
    now = datetime.now(timezone(timedelta(hours=8)))
    if as_of != now.strftime("%Y%m%d"):
        return True
    return (now.hour * 60 + now.minute) >= 13 * 60 + 30


def _prior_ttl(df: pd.DataFrame) -> float:
    return _PRIOR_TTL_FIXED_S if _session_close_fixed(df) else _PRIOR_TTL_LIVE_S


def _window_sig(df: pd.DataFrame, n: int = 6) -> tuple:
    if df is None or getattr(df, "empty", True):
        return ()
    tail = df.tail(n).reset_index(drop=True)
    return tuple(_bar_sig(tail, i) for i in range(len(tail)))


def _prior_key(df: pd.DataFrame, *, stock_id: str, market: Any, disposition: Any, cut_len: Optional[int] = None) -> tuple:
    last = _bar_sig(df, -1)
    first = _bar_sig(df, 0)
    as_of = last[0]
    length = int(len(df) if cut_len is None else cut_len)
    return (
        str(stock_id or ""),
        str(as_of),
        length,
        last,
        first,
        _window_sig(df, 6),
        _readonly_db_mtime(),
        bool(disposition),
        str(market or ""),
    )


def clear_prior_verdicts_cache() -> None:
    with _PRIOR_LOCK:
        _PRIOR_CACHE.clear()


def _prior_cache_get(key: tuple) -> Any:
    now = time.monotonic()
    with _PRIOR_LOCK:
        hit = _PRIOR_CACHE.get(key)
        if hit is None:
            return None
        exp, value = hit
        if now >= exp:
            _PRIOR_CACHE.pop(key, None)
            return None
        _PRIOR_CACHE.move_to_end(key)
        return copy.deepcopy(value)


def _prior_cache_put(key: tuple, value: Any, ttl: float) -> None:
    exp = time.monotonic() + max(1.0, float(ttl))
    with _PRIOR_LOCK:
        _PRIOR_CACHE[key] = (exp, copy.deepcopy(value))
        _PRIOR_CACHE.move_to_end(key)
        while len(_PRIOR_CACHE) > _PRIOR_CACHE_MAX:
            _PRIOR_CACHE.popitem(last=False)


def _prior_verdicts(df: pd.DataFrame, *, minute_bars, market, disposition, ex_rights, emerging_lots, ex_rights_rows, stock_id: str):
    from elliott_wave_engine import analyze_wave_structure

    use_cache = bool(str(stock_id or "").strip())
    whole_key = ("whole",) + _prior_key(df, stock_id=stock_id, market=market, disposition=disposition)
    if use_cache:
        cached = _prior_cache_get(whole_key)
        if cached is not None:
            return cached

    def _one(cut: pd.DataFrame):
        item_key = ("cut",) + _prior_key(cut, stock_id=stock_id, market=market, disposition=disposition)
        if use_cache:
            hit = _prior_cache_get(item_key)
            if hit is not None:
                return hit
        kwargs = {"bars60": None}
        if ex_rights_rows is not None:
            kwargs["ex_rights_rows"] = ex_rights_rows
        prev_res = analyze_wave_structure(cut, stock_id, stock_id, **kwargs)
        attach_headless(
            prev_res, cut, minute_bars=None, market=market, disposition=disposition,
            ex_rights=ex_rights, emerging_lots=emerging_lots, anti_flap=False, ex_rights_rows=ex_rights_rows,
            stock_id=stock_id, lite=True,
        )
        verdict = getattr(prev_res, "single_verdict", None)
        if use_cache:
            _prior_cache_put(item_key, verdict, _prior_ttl(cut))
        return verdict

    # 沿近窗把已接受主判往前推，避免只拿昨天 raw 造成單日雜訊隔日翻盤。
    from single_verdict import apply_hysteresis

    held = None
    prev_raw = None
    yesterday_raw_verdict = None
    start = max(2, len(df) - 6)
    for end in range(start, len(df)):
        cut = df.iloc[:end].reset_index(drop=True)
        raw_verdict = _one(cut)
        if end == len(df) - 1:
            yesterday_raw_verdict = raw_verdict
        if raw_verdict is None:
            continue
        if held is None:
            held = raw_verdict
        else:
            held = apply_hysteresis(
                raw_verdict,
                held,
                prev_raw,
                cut,
                str(raw_verdict.get("nonwave_state") or ""),
                released=str(raw_verdict.get("post_break_phase") or "") == "released",
            )
        prev_raw = {
            "raw_primary": raw_verdict.get("raw_primary"),
            "raw_direction": raw_verdict.get("raw_direction"),
            "primary_code": raw_verdict.get("raw_primary"),
            "direction": raw_verdict.get("raw_direction"),
        }
    raw = None
    if yesterday_raw_verdict is not None:
        raw = {
            "raw_primary": yesterday_raw_verdict.get("raw_primary"),
            "raw_direction": yesterday_raw_verdict.get("raw_direction"),
            "primary_code": yesterday_raw_verdict.get("raw_primary"),
            "direction": yesterday_raw_verdict.get("raw_direction"),
        }
    out = (held, raw)
    if use_cache:
        _prior_cache_put(whole_key, out, _prior_ttl(df))
    return out


def attach_headless(res: Any, df: pd.DataFrame, *, minute_bars: Optional[Sequence[Any]] = None, market: str = "", prev_tier: Optional[str] = None, hold_days: int = 0, disposition: bool = False, ex_rights: bool = False, emerging_lots: Optional[float] = None, anti_flap: bool = True, ex_rights_rows: Optional[Sequence[Any]] = None, stock_id: str = "", lite: Optional[bool] = None) -> Any:
    """把 2B 契約掛到既有結果上。主 mode 與既有目標數字不動。

    lite=True（近窗 hysteresis 重跑）：仍算出主判，略過縮圖／Fib／雙劇本等展示層，避免全史重複掃描。
    """
    from chart_patterns import detect_chart_pattern, scan_patterns_v1
    skip_extras = bool(not anti_flap) if lite is None else bool(lite)

    sid = str(stock_id or getattr(res, "stock_id", "") or "")
    if sid:
        try:
            res.stock_id = sid
        except Exception:
            pass
    raw_df = df
    if df is not None and "raw_close" in getattr(df, "columns", []):
        raw_df = df.copy()
        for col in ("open", "high", "low", "close"):
            raw_df[col] = df[f"raw_{col}"]
    structure = getattr(res, "structure_df", None)
    if structure is not None and len(structure):
        df = structure
    vol_ok = True
    if str(market).upper() in ("EM", "EMERGING"):
        vols = raw_df["volume"].tolist() if raw_df is not None and "volume" in getattr(raw_df, "columns", []) else None
        vol_ok = not emerging_liquidity_frozen(vols, emerging_lots)
    elif emerging_lots is not None and emerging_lots < EMERGING_FROZEN_LOTS:
        vol_ok = False
    from structure_readout import detect_post_break, evaluate_c_follow

    scan = scan_patterns_v1(df, vol_reliable=vol_ok and not disposition, disposition=disposition, emerging_lots=emerging_lots)
    if getattr(res, "chart_pattern", None) is None:
        try:
            found = detect_chart_pattern(df, vol_reliable=vol_ok and not disposition)
        except Exception:
            found = None
        primary_code = str((scan.get("primary") or {}).get("code") or "")
        if found is not None and (not primary_code or str(getattr(found, "code", "")) == primary_code):
            res.chart_pattern = found
    broken = detect_post_break(df)
    res.post_break = broken
    scan["post_break"] = bool(broken.get("active")) and broken.get("phase") != "reclaim_watch"
    scan["reclaim_watch"] = broken.get("phase") == "reclaim_watch"
    scan["post_break_level"] = broken.get("broken_level")
    follow = evaluate_c_follow(df)
    res.c_follow = c_follow_state(
        clean_five=bool(follow.get("clean_five")),
        volume_break=bool(follow.get("volume_break")),
        pullback_three_holds=bool(follow.get("pullback_three_holds")),
    )
    atr = atr_pct(df)
    tier = scale_tier(atr, market, prev_tier, hold_days)
    role = _candidate(res)
    res.structure_role = role
    try:
        from chart_audit import defense_price as _defense_price

        raw_defense = _defense_price(res)
    except Exception:
        raw_defense = getattr(res, "trailing_stop", None)
    try:
        raw_defense = float(raw_defense)
    except (TypeError, ValueError):
        raw_defense = None
    if raw_defense is not None and raw_defense <= 0:
        raw_defense = None
    res.level_contract = align_levels(
        float(df["close"].iloc[-1]),
        raw_defense,
        getattr(res, "invalidation_price", None),
        bull=str(getattr(res, "direction", "")) != "bear",
    )
    res.scale_tier = tier
    res.scale_ladder = list(SCALES[tier])
    res.atr_pct = None if atr is None else round(atr, 4)
    nonwave = classify_nonwave(
        df,
        vol_reliable=vol_ok,
        disposition=disposition,
        ex_rights=ex_rights,
        emerging_lots=emerging_lots,
        failed=bool(scan.get("failed")),
        post_break=bool(scan.get("post_break")),
        emerging=str(market).upper() in ("EM", "EMERGING") or emerging_lots is not None,
        reclaim_watch=bool(scan.get("reclaim_watch")),
    )
    res.nonwave_state = nonwave
    try:
        abc = bull_done_abc(df, int(np.argmax(df["high"].astype(float).to_numpy()[:-5]))) if len(df) > 20 else None
    except Exception:
        abc = None
    res.bull_done_abc = abc
    bars_present = bool(minute_bars) or bool(getattr(res, "bars60", None))
    if bars_present and not str(getattr(res, "mtf_60_dir", "") or ""):
        try:
            from wave_confirm_60m import recent_structure
            from wave_pipeline import fmt_px

            kind, _line, _used = recent_structure(list(minute_bars or getattr(res, "bars60", None) or []), fmt_px)
            res.mtf_60_dir = {"上升": "up", "下降": "down"}.get(kind, "flat")
        except Exception:
            res.mtf_60_dir = "flat"
    from single_verdict import resolve_single_verdict

    prev = None
    yesterday_raw = None
    if anti_flap and len(df) > 45:
        prev, yesterday_raw = _prior_verdicts(
            raw_df, minute_bars=minute_bars, market=market, disposition=disposition,
            ex_rights=ex_rights, emerging_lots=emerging_lots, ex_rights_rows=ex_rights_rows,
            stock_id=sid,
        )
    verdict = resolve_single_verdict(
        res, df, scan, nonwave,
        defense=raw_defense,
        invalidation=getattr(res, "invalidation_price", None),
        minute_bars=minute_bars if bars_present else None,
        prev=prev,
        prev_raw=yesterday_raw,
        market=market,
    )
    base = state_match(res, df, scan, nonwave)
    base.update({
        "matched_layer": verdict.get("layer"),
        "primary_code": verdict.get("primary_code"),
        "primary_name_zh": verdict.get("primary_name_zh") or verdict.get("primary_code"),
        "summary_1line": verdict.get("summary_1line") or verdict.get("primary_name_zh") or verdict.get("primary_code"),
        "direction": verdict.get("direction"),
        "alternatives": verdict.get("alternatives") or [],
        "elim_rows": verdict.get("elim_rows") or [],
        "mtf_resonance": verdict.get("mtf_resonance"),
        "mtf_reason": verdict.get("mtf_reason"),
        "quant_downgrade_flags": list(verdict.get("quant_downgrade_flags") or []),
        "quant_soft_flags": list(verdict.get("quant_soft_flags") or []),
        "quant_launch_blocked": bool(verdict.get("quant_launch_blocked")),
    })
    res.single_verdict = verdict
    res.quant_downgrade_flags = base["quant_downgrade_flags"]
    res.quant_soft_flags = base["quant_soft_flags"]
    res.quant_launch_blocked = base["quant_launch_blocked"]
    res.state_match = base
    res.level_contract = verdict.get("level_contract") or {}
    res.direction = verdict.get("direction")
    res.mtf_resonance = verdict.get("mtf_resonance")
    res.mtf_reason = verdict.get("mtf_reason")
    if skip_extras:
        return res
    res.thumbnail_def = thumbnail_def(res, minute_bars)
    res.subwave_split = split_subwaves(role == "CONFIRMED", minute_bars, [])
    try:
        abc = bull_done_abc(df, int(np.argmax(df["high"].astype(float).to_numpy()[:-5]))) if len(df) > 20 else None
    except Exception:
        abc = None
    res.bull_done_abc = abc
    res.downward_abc = downward_corrective(df)
    res.fib_pack = projection_pack(df, bull=str(getattr(res, "direction", "")) != "bear")
    if getattr(res, "dual_scenario", None) is None:
        try:
            from dual_scenario import build_core_scenario

            res.dual_scenario = build_core_scenario(res, float(df["close"].iloc[-1]), scan)
        except Exception:
            pass
    return res
