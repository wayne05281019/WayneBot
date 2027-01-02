"""四類型態共振掃描。只讀 as_of 當天與之前的資料，分數是 match_score，不是勝率。"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd

from phase3_eval import upsert_snapshots, ymd
from wave_core_guard import get_effective_volume
from wave_price_basis import build_pit_adjusted_ohlc, round_tw_tick, structure_frame

logger = logging.getLogger(__name__)

SETUP_TYPES = ("WAVE_2_TO_3", "WAVE_4_TO_5", "BOTTOM_REBOUND", "BREAKOUT_READY")
EXHAUST_NOTE = "末段耗盡警戒，勿追高"
SNAPSHOT = "artifacts/shadow_eval/scanner_snapshots.jsonl"
PUBLIC_FIELDS = (
    "symbol", "name", "market", "sector", "as_of_date",
    "setup_type", "sub_tag", "match_score", "score_breakdown", "matched_factors",
    "close_px", "entry_ref_px", "defense_px", "invalidation_px", "confirm_px",
    "target_px", "target_1_px", "rr1", "rr_warning", "next_stage",
    "trigger_mode", "in_fill_window", "dual_basis_note", "heatmap_as_of",
    "heatmap_stale", "heatmap_rank", "chip_summary", "vol_reliable",
    "mtf_unavailable", "headwind_warning", "risk_note",
    "primary_code", "direction", "match_status", "launch_allowed",
)

LEVELS_SOURCE = "chart_payload_v2"
# 輪動閘門或風報比口徑改版時換這個值，服務端看到舊預算檔就重算。
ROTATION_GATE_REV = "6d-6h5-1"
# 整份選股預算檔的版號；目標價、風報比或梯隊口徑改版時換值，舊檔由服務端在背景重算。
SCANNER_CACHE_REV = "6d-6h5-1"
ROTATION_RUNUP_CAPS = ((2, 8.0), (3, 10.0), (5, 15.0))
ROTATION_LOW_RUNUP_CAP = 15.0
ROTATION_HOT_CODES = {"PARABOLIC_RUN", "GAP_EXHAUSTION"}
# 未放行且當日跌幅達這個幅度，視為轉弱。
ROTATION_DROP_PCT = -4.0
ROTATION_WEAK_FLAGS = {
    "bare_k_bear_conflict", "intent_distribution_conflict", "high_vol_distribution",
    "below_ma20_and_ma60", "avoid_grade_structure", "avoid_grade_limit_lock",
}
ROTATION_WEAK_WORDS = ("警戒避開", "轉弱")
# 主判本身就是空頭型態或空頭波；就算方向欄缺漏也不進多方輪動池。
ROTATION_BEAR_CODES = {
    "IMPULSE_BEAR", "CORRECTIVE_ABC", "PANIC_CAPITULATION", "FLAG_BEAR", "N_DOWN",
    "WEDGE_RISING", "COMPOUND_HNS_T", "V_TOP", "HS_TOP", "BROKEN_TOP", "DOUBLE_TOP",
    "TRIPLE_TOP", "ROUNDING_TOP", "ISLAND_TOP", "DIAMOND_TOP",
}
ROTATION_UNFIRED_META = {
    "gate": "pit_verified",
    "levels_source": LEVELS_SOURCE,
    "gate_rev": ROTATION_GATE_REV,
    "verified_days": 488,
    "note": (
        "獨立通道；驗證門檻：大盤單日絕對漲跌幅未滿 2.5% 且非急跌落地、"
        "族群佔比與上漲家數與超額報酬達標、排除成交額前段權值、未噴防追高、"
        "月營收與量價吸籌、此外資連買濾網僅此通道。無標的不放寬。"
    ),
}


def _rr1(entry: Any, defense: Any, target: Any, *, bear: bool = False) -> Optional[float]:
    """風報比＝目標空間 ÷ 風險，與個股頁同一條公式。風險或空間不為正就不編造。"""
    try:
        entry_px = float(entry)
        defense_px = float(defense)
        target_px = float(target)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (entry_px, defense_px, target_px)):
        return None
    if min(entry_px, defense_px, target_px) <= 0:
        return None
    sign = -1.0 if bear else 1.0
    risk = sign * (entry_px - defense_px)
    gain = sign * (target_px - entry_px)
    if not (risk > 0 and gain > 0):
        return None
    rr = gain / risk
    return round(rr, 2) if math.isfinite(rr) else None


def _first_open_target_px(levels: Any) -> Optional[float]:
    if not isinstance(levels, dict):
        return None
    rows = levels.get("targets") or []
    if not isinstance(rows, list):
        return None
    open_px = None
    for item in rows:
        if not isinstance(item, dict):
            continue
        px = _px(item.get("target_px"))
        if px is None:
            continue
        if str(item.get("status") or "") != "reached":
            return px
        if open_px is None:
            open_px = px
    return open_px


def _stamp_row_levels(row: Dict[str, Any]) -> Dict[str, Any]:
    """補齊展示欄與透明風報比，不改黃金買點公式。"""
    # NaN／Inf 一律當缺值，避免風報比警示失效或寫出不合法的 JSON。
    for key in ("close_px", "entry_ref_px", "defense_px", "invalidation_px", "confirm_px", "target_px", "target_1_px"):
        if row.get(key) is not None and _f(row.get(key)) is None:
            row[key] = None
    if row.get("close_px") is None and row.get("entry_ref_px") is not None:
        row["close_px"] = row.get("entry_ref_px")
    if row.get("entry_ref_px") is None and row.get("close_px") is not None:
        row["entry_ref_px"] = row.get("close_px")
    if row.get("target_px") is None and row.get("target_1_px") is not None:
        row["target_px"] = row.get("target_1_px")
    if row.get("target_1_px") is None and row.get("target_px") is not None:
        row["target_1_px"] = row.get("target_px")
    # 分母與個股頁一致：以失效價為準；只有完全沒有失效價的舊列才退回防守價。
    stop = row.get("invalidation_px")
    if _f(stop) is None or _f(stop) <= 0:
        stop = row.get("defense_px")
    entry = row.get("entry_ref_px") or row.get("close_px")
    target = row.get("target_px") or row.get("target_1_px")
    bear = str(row.get("direction") or "") == "bear" or (
        row.get("direction") not in ("bull", "bear")
        and None not in (_f(entry), _f(stop), _f(target)) and _f(stop) > _f(entry) > _f(target)
    )
    rr = _rr1(entry, stop, target, bear=bear)
    if rr is not None and not math.isfinite(rr):
        rr = None
    row["rr1"] = rr
    row["rr_warning"] = bool(rr is not None and rr < 1.0)
    return row


def _fill_levels_from_frame(row: Dict[str, Any], frame: Any, as_of: str) -> None:
    """處置／輪動缺欄時，用既有 classify_setup／四價接點補；缺資料保持 None。"""
    if frame is None or getattr(frame, "empty", True):
        _stamp_row_levels(row)
        return
    work = frame.copy()
    if "date" in work.columns:
        work = work[work["date"].map(ymd) <= as_of].tail(80)
    if work is None or work.empty:
        _stamp_row_levels(row)
        return
    try:
        raw_close = float(work["close"].iloc[-1])
    except (TypeError, ValueError, KeyError, IndexError):
        _stamp_row_levels(row)
        return
    row["close_px"] = row.get("close_px") or _px(raw_close)
    row["entry_ref_px"] = row.get("entry_ref_px") or _px(raw_close)
    setup = classify_setup(work) if len(work) >= 60 else None
    if setup:
        levels = _apply_verdict_ssot(setup=setup, verdict=None, raw_close=raw_close)
        for key in ("defense_px", "invalidation_px", "confirm_px", "entry_ref_px"):
            if row.get(key) is None:
                row[key] = levels.get(key)
        if row.get("target_px") is None:
            row["target_px"] = _px(setup.get("confirm"))
    _stamp_row_levels(row)


def _px(value: Any) -> Optional[float]:
    try:
        px = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(px) or px <= 0:
        return None
    tick = float(round_tw_tick(px))
    return tick if tick > 0 else None


def _f(value: Any) -> Optional[float]:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


_LAST_COMPLETE_DATE: Optional[str] = None
_LAST_COMPLETE_LOCK = threading.Lock()


def _complete_date_uri(db_path: str) -> str:
    raw = os.fspath(db_path)
    text = str(raw)
    if text.startswith("file:"):
        uri = text
        if "mode=" not in uri:
            uri += ("&" if "?" in uri else "?") + "mode=ro"
        return uri
    return Path(text).resolve().as_uri() + "?mode=ro"


def latest_complete_date(db_path: str) -> Optional[str]:
    """唯讀短逾時查完整交易日；寫鎖時立刻回保底日。仍須當日 >=1000 筆才算完整。"""
    global _LAST_COMPLETE_DATE
    try:
        con = sqlite3.connect(_complete_date_uri(db_path), uri=True, timeout=0.5)
        try:
            con.execute("PRAGMA query_only=ON")
            con.execute("PRAGMA busy_timeout=500")
            rows = con.execute(
                "SELECT date, COUNT(*) FROM daily_quotes GROUP BY date ORDER BY date DESC LIMIT 12"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        with _LAST_COMPLETE_LOCK:
            return _LAST_COMPLETE_DATE
    found = None
    for day, n in rows:
        if int(n) >= 1000:
            found = ymd(day)
            break
    if found:
        with _LAST_COMPLETE_LOCK:
            _LAST_COMPLETE_DATE = found
    return found


def order_bull_levels(defense: Optional[float], invalidation: Optional[float]) -> tuple:
    """多方恆滿足 invalidation_px <= defense_px。缺一邊就維持缺值。"""
    if defense is None or invalidation is None:
        return defense, invalidation
    if invalidation > defense:
        return invalidation, defense
    return defense, invalidation


def mtf_points(daily_up: bool, bars60: Optional[Sequence[Any]], conflict: bool = False) -> Dict[str, Any]:
    if conflict:
        return {"points": 0, "mtf_unavailable": False, "warning": "conf60_conflict"}
    if not bars60 or len(bars60) < 2:
        return {"points": 0, "mtf_unavailable": True, "warning": "mtf_unavailable"}
    def _close(bar: Any) -> Optional[float]:
        if isinstance(bar, dict):
            return _f(bar.get("c", bar.get("close")))
        return _f(bar)
    first, last = _close(bars60[0]), _close(bars60[-1])
    if first is None or last is None:
        return {"points": 0, "mtf_unavailable": True, "warning": "mtf_unavailable"}
    if (last >= first) == bool(daily_up):
        return {"points": 10, "mtf_unavailable": False, "warning": None}
    return {"points": 0, "mtf_unavailable": False, "warning": "conf60_conflict"}


def volume_points(df: pd.DataFrame, *, vol_reliable: bool) -> Dict[str, Any]:
    empty = {"points": 0, "factors": [], "confirm_zeroed": False}
    if not vol_reliable or df is None or len(df) < 21:
        return empty
    vol = df["volume"].astype(float)
    close = float(df["close"].iloc[-1])
    high = float(df["high"].iloc[-1])
    low = float(df["low"].iloc[-1])
    open_ = float(df["open"].iloc[-1])
    prev_close = float(df["close"].iloc[-2])
    prev_open = float(df["open"].iloc[-2])
    avg5 = float(vol.iloc[-6:-1].mean() or 0)
    avg20 = float(vol.iloc[-21:-1].mean() or 0)
    last_vol = float(vol.iloc[-1])
    vr5 = last_vol / avg5 if avg5 > 0 else None
    vr20 = last_vol / avg20 if avg20 > 0 else None
    span = max(high - low, 1e-9)
    upper = (high - max(open_, close)) / span
    lower = (min(open_, close) - low) / span
    prior_high = float(df["high"].iloc[-21:-1].max())
    low60 = float(df["low"].tail(min(60, len(df))).min())
    high_zone = high >= prior_high * 0.97
    climax_wick = high_zone and upper >= 0.45 and vr20 is not None and vr20 >= 1.8
    engulf = (
        high_zone and close < open_ and prev_close > prev_open
        and open_ >= prev_close and close <= prev_open
    )
    factors: List[str] = []
    confirm = 12 if ((vr5 is not None and vr5 >= 1.3) or (vr20 is not None and vr20 >= 1.2)) else 0
    if climax_wick or engulf:
        confirm = 0
    elif confirm:
        factors.append("量能確認")
    pull = 0
    shrink = avg5 > 0 and float(vol.tail(3).mean()) < avg5 * 0.8
    low_wick = close <= low60 * 1.08 and lower >= 0.45 and vr20 is not None and vr20 >= 1.5
    if shrink or low_wick:
        pull = 8
        factors.append("回撤量縮或低位承接")
    gap = abs(open_ - prev_close) / prev_close if prev_close else 0.0
    clean = 0
    if gap < 0.04 and not climax_wick:
        clean = 5
        factors.append("無竭盡缺口與高檔長上影")
    return {
        "points": confirm + pull + clean,
        "factors": factors,
        "confirm_zeroed": bool(climax_wick or engulf),
        "vr5": vr5,
        "vr20": vr20,
    }


def heatmap_points(
    *,
    sector_rank: Optional[int],
    sector_n: int,
    inflow_today: Optional[float],
    overnight_sign: bool,
    stale: bool,
) -> Dict[str, Any]:
    if stale or sector_rank is None or sector_n <= 0:
        return {"points": 0, "heatmap_stale": True, "factors": []}
    factors: List[str] = []
    points = 0
    cutoff = max(1, int(sector_n * 0.25 + 0.999))
    if sector_rank <= cutoff:
        points += 12
        factors.append("產業資金前25%")
    if inflow_today is not None and inflow_today > 0 and not overnight_sign:
        points += 8
        factors.append("當日正流入")
    return {"points": points, "heatmap_stale": False, "factors": factors}


def chip_points(nets: Sequence[Optional[float]], regime: str) -> Dict[str, Any]:
    points = 0
    factors: List[str] = []
    last5 = list(nets)[-5:]
    known5 = [v for v in last5 if v is not None]
    buys = sum(1 for v in known5 if v > 0)
    if len(known5) == 5 and buys >= 3:
        points += 10
        factors.append("近5日法人買超至少3日")
    last3 = list(nets)[-3:]
    known3 = len(last3) == 3 and all(v is not None for v in last3)
    continuous_sell = known3 and all(float(v) < 0 for v in last3)
    if known3 and not continuous_sell:
        points += 5
        factors.append("近3日無連續大賣")
    headwind = str(regime or "") in ("bear", "broken")
    if not headwind and str(regime or "") in ("bull", "neutral"):
        points += 5
        factors.append("大盤非空頭")
    summary = f"近5日買超{buys}日" if known5 else None
    return {"points": points, "factors": factors, "headwind_warning": headwind, "chip_summary": summary}


def overnight_sign(df: pd.DataFrame) -> bool:
    """漲停收在最高，視為明顯隔日沖跡象。缺前收就不判。"""
    if df is None or len(df) < 2:
        return False
    prev = float(df["close"].iloc[-2])
    close = float(df["close"].iloc[-1])
    high = float(df["high"].iloc[-1])
    if prev <= 0:
        return False
    return close >= prev * 1.095 and close >= high * 0.999


def classify_setup(df: pd.DataFrame) -> Optional[Dict[str, Any]]:
    if df is None or len(df) < 60:
        return None
    close = df["close"].astype(float)
    last = float(close.iloc[-1])
    ma20 = float(close.tail(20).mean())
    ma60 = float(close.tail(60).mean())
    high20 = float(df["high"].tail(20).max())
    low60 = float(df["low"].tail(60).min())
    low10 = float(df["low"].tail(10).min())
    low40 = float(df["low"].tail(40).min())
    base = float(close.iloc[-60])
    if base <= 0 or high20 <= 0 or last <= 0:
        return None
    ret60 = last / base - 1.0
    pull = (high20 - last) / high20
    span10 = (float(df["high"].tail(10).max()) - float(df["low"].tail(10).min())) / last
    vol = df["volume"].astype(float)
    avg20 = float(vol.tail(20).mean() or 0)
    vr = float(vol.iloc[-1]) / avg20 if avg20 > 0 else 0.0
    span = max(float(df["high"].iloc[-1]) - float(df["low"].iloc[-1]), 1e-9)
    upper = (float(df["high"].iloc[-1]) - max(float(df["open"].iloc[-1]), last)) / span
    prior_high = float(df["high"].iloc[-21:-1].max())
    last_high = float(df["high"].iloc[-1])
    climax = last_high >= prior_high * 0.97 and ((upper >= 0.45 and vr >= 1.8) or vr >= 1.8)
    exhaust = (ret60 >= 0.25 or last >= ma60 * 1.15) and (climax or (ret60 >= 0.40 and last >= high20 * 0.98))
    if last > ma60 and ret60 >= 0.08 and 0.03 <= pull <= 0.15 and low10 > low40:
        tag = "W4_TO_5_EXHAUST_WARN" if exhaust else "W4_TO_5_EXTEND"
        return {
            "setup_type": "WAVE_4_TO_5",
            "sub_tag": tag,
            "confirm": high20,
            "defense": low10,
            "invalidation": low40,
        }
    if last >= high20 * 0.97 and span10 <= 0.08 and last > ma20:
        return {
            "setup_type": "BREAKOUT_READY",
            "sub_tag": None,
            "confirm": high20,
            "defense": float(df["low"].tail(10).min()),
            "invalidation": float(df["low"].tail(20).min()),
        }
    if last > ma20 and low10 > low40 and 0.02 <= pull <= 0.12 and last > float(df["low"].tail(5).min()):
        return {
            "setup_type": "WAVE_2_TO_3",
            "sub_tag": None,
            "confirm": high20,
            "defense": low10,
            "invalidation": low40,
        }
    if last <= low60 * 1.08 and last > float(close.iloc[-4]) and float(df["low"].tail(5).min()) <= low60 * 1.02:
        return {
            "setup_type": "BOTTOM_REBOUND",
            "sub_tag": None,
            "confirm": float(df["high"].tail(10).max()),
            "defense": low60,
            "invalidation": low60 * 0.97,
        }
    return None


def rank_candidates(rows: List[Dict[str, Any]], *, limit: int = 10, per_setup_limit: int = 4) -> List[Dict[str, Any]]:
    def key(row: Dict[str, Any]):
        close = float(row.get("entry_ref_px") or 0) or 1.0
        confirm = row.get("confirm_px")
        dist = abs(float(confirm) - close) / close if confirm else 9.0
        vol = float(row.get("_avg_vol20") or 0)
        return (-int(row.get("match_score") or 0), dist, -vol)

    ordered = sorted(rows, key=key)
    kept: List[Dict[str, Any]] = []
    used: Dict[str, int] = {}
    for row in ordered:
        setup = str(row.get("setup_type") or "")
        if used.get(setup, 0) >= int(per_setup_limit):
            continue
        used[setup] = used.get(setup, 0) + 1
        kept.append(row)
        if len(kept) >= int(limit):
            break
    return kept


def _limit_locked(df: pd.DataFrame) -> bool:
    if len(df) < 3:
        return False
    flags = []
    for i in (-1, -2):
        prev = float(df["close"].iloc[i - 1])
        close = float(df["close"].iloc[i])
        high = float(df["high"].iloc[i])
        low = float(df["low"].iloc[i])
        if prev <= 0:
            return False
        up = close >= prev * 1.095 and close >= high * 0.999
        down = close <= prev * 0.905 and close <= low * 1.001
        flags.append(up or down)
    return all(flags)


def regime_as_of(db_path: str, as_of: str) -> Dict[str, Any]:
    """只讀 as_of 當天與之前的加權。缺列標 unavailable。"""
    out = {"twii_regime": "unavailable", "headwind_warning": False, "as_of": None}
    con = _connect_ro(db_path)
    try:
        row = con.execute(
            "SELECT date, close, ma20 FROM index_daily WHERE symbol='TWII' AND date<=? AND close>0 "
            "ORDER BY date DESC LIMIT 1",
            (as_of,),
        ).fetchone()
    except sqlite3.OperationalError:
        return out
    finally:
        con.close()
    if not row or not row[1] or not row[2]:
        return out
    close, ma = float(row[1]), float(row[2])
    if close < ma * 0.95:
        regime = "broken"
    elif close < ma * 0.995:
        regime = "bear"
    elif close > ma * 1.005:
        regime = "bull"
    else:
        regime = "neutral"
    out.update({"twii_regime": regime, "headwind_warning": regime in ("bear", "broken"), "as_of": ymd(row[0])})
    return out


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    row = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
    return row is not None


def _master(con: sqlite3.Connection) -> List[Dict[str, Any]]:
    rows = con.execute(
        "SELECT stock_id, stock_name, market_type, industry FROM stock_universe "
        "WHERE is_active=1 AND asset_type='STOCK'"
    ).fetchall()
    out = []
    for sid, name, market, sector in rows:
        sid = str(sid or "").strip()
        name = str(name or "").strip()
        bad = (not sid.isdigit()) or len(sid) != 4 or (not name)
        out.append({
            "symbol": sid,
            "name": name or None,
            "market": str(market or "") or None,
            "sector": str(sector or "").strip() or None,
            "mapping_unverified": bad,
        })
    return out


def _nets(frame: pd.DataFrame) -> List[Optional[float]]:
    nets: List[Optional[float]] = []
    for rec in frame.tail(5).itertuples():
        parts = [_f(getattr(rec, col, None)) for col in ("foreign_net", "trust_net", "dealer_net")]
        if all(p is None for p in parts):
            nets.append(None)
        else:
            nets.append(sum(p or 0.0 for p in parts))
    return nets


def _public(row: Dict[str, Any]) -> Dict[str, Any]:
    return {key: row.get(key) for key in PUBLIC_FIELDS}


def bear_conflict_reason(verdict: Optional[Dict[str, Any]]) -> Optional[str]:
    """多方 setup 不得與空方主判或向下跌破警戒同時留在多方主榜。"""
    if not isinstance(verdict, dict):
        return None
    code = str(verdict.get("primary_code") or "")
    if str(verdict.get("direction") or "") == "bear":
        return f"single_verdict_bear_conflict: {code or 'bear'}"
    # APPROACHING_UP_BREAKDOWN 的 direction 固定是 null，但下一階是向下跌破，不能留在多方主榜。
    if code == "APPROACHING_UP_BREAKDOWN":
        return f"single_verdict_downside_conflict: {code}"
    if code == "BOX_DISTRIBUTION":
        return "single_verdict_distribution_conflict: BOX_DISTRIBUTION"
    if code == "POST_BREAK_UNDECIDED":
        return "single_verdict_post_break_conflict: POST_BREAK_UNDECIDED"
    if code == "GAP_EXHAUSTION":
        return "single_verdict_exhaustion_conflict: GAP_EXHAUSTION"
    return None


def _drop_payload_conflicts(
    rows: List[Dict[str, Any]],
    bear_conflicts: List[Dict[str, Any]],
    excluded: Dict[str, int],
) -> List[Dict[str, Any]]:
    """payload 對齊後若仍是空方，或多方四價順序與主判不符，移出多方主榜。"""
    kept = []
    for row in rows:
        reason = bear_conflict_reason(row)
        if reason is None and row.get("primary_code"):
            reason = unclear_attack_reason(row, str(row.get("setup_type") or ""))
        defense = row.get("defense_px")
        invalidation = row.get("invalidation_px")
        close = row.get("entry_ref_px")
        confirm = row.get("confirm_px")
        trigger = str(row.get("trigger_mode") or "")
        if reason is None and (defense is None or invalidation is None or close is None):
            reason = "payload_level_missing"
        elif reason is None and not (float(invalidation) <= float(defense) <= float(close)):
            reason = "payload_level_inversion"
        elif (
            reason is None
            and confirm is not None
            and float(confirm) < float(close)
            and trigger not in ("reclaim_watch", "close_confirmed")
        ):
            reason = "payload_confirm_below_close"
        elif (
            reason is None
            and str(row.get("direction") or "") == "bull"
            and defense is not None
            and invalidation is not None
            and float(invalidation) > float(defense)
        ):
            reason = "payload_level_order_conflict"
        if reason:
            excluded["single_verdict_bear_conflict"] = excluded.get("single_verdict_bear_conflict", 0) + 1
            bear_conflicts.append({
                "symbol": row.get("symbol"),
                "name": row.get("name"),
                "setup_type": row.get("setup_type"),
                "sub_tag": row.get("sub_tag"),
                "primary_code": row.get("primary_code"),
                "direction": row.get("direction"),
                "match_status": row.get("match_status"),
                "launch_allowed": row.get("launch_allowed"),
                "reason": reason,
            })
            continue
        kept.append(row)
    return kept


def chart_risk_brief(payload: Any) -> Optional[Dict[str, Any]]:
    """用個股頁同一份 payload 與同一組卡片價位算梯隊；沒有日 K 就不算。"""
    if not isinstance(payload, dict) or not payload.get("bars_daily"):
        return None
    levels = payload.get("levels") or {}
    defense, invalidation = _f(levels.get("defense_px")), _f(levels.get("invalidation_px"))
    watching = {**(payload.get("watching_view") or {}), "confirm_px": _f(levels.get("confirm_px")),
                "defense_px": defense, "invalidation_px": invalidation}
    holding = {**(payload.get("holding_view") or {}), "defense_px": defense, "short_defense_px": defense,
               "invalidation_px": invalidation, "swing_invalidation_px": invalidation,
               "structure_protect_px": defense}
    try:
        from stock_risk_brief import build_stock_risk_brief

        return build_stock_risk_brief(payload=payload, watching_view=watching, holding_view=holding)
    except Exception:
        logger.warning("選股梯隊計算失敗", exc_info=True)
        return None


def _align_payload_levels(rows: List[Dict[str, Any]], db_path: str, as_of: str) -> None:
    """僅終榜 Top N 補齊 payload 四價。全市場入圍股禁止重入 build_chart_payload_v2。"""
    if not rows:
        return
    try:
        from chart_payload_v2 import build_chart_payload_v2
    except Exception:
        return
    for row in rows:
        try:
            payload = build_chart_payload_v2(str(row.get("symbol") or ""), as_of, db_path=db_path)
        except Exception:
            continue
        levels = payload.get("levels") or {}
        verdict = payload.get("verdict") or {}
        for key in ("entry_ref_px", "defense_px", "invalidation_px", "confirm_px", "next_stage", "trigger_mode"):
            if key in levels:
                row[key] = levels.get(key)
        if row.get("close_px") is None and levels.get("entry_ref_px") is not None:
            row["close_px"] = levels.get("entry_ref_px")
        target = _first_open_target_px(levels)
        if target is not None:
            row["target_px"] = target
            row["target_1_px"] = target
        for key in ("primary_code", "direction", "match_status", "launch_allowed"):
            if key in verdict:
                row[key] = verdict.get(key)
        row["_risk_brief"] = chart_risk_brief(payload)
        _stamp_row_levels(row)


def refresh_scanner_rows(result: Dict[str, Any], db_path: str, as_of: str, build: Any = None) -> Dict[str, Any]:
    """舊版預算檔：名單沿用，價位、主判、目標與梯隊整組改取個股頁，輪動名單整批重算。"""
    if build is None:
        from chart_payload_v2 import build_chart_payload_v2 as build
    excluded = dict(result.get("excluded") or {})
    conflicts = list(result.get("bear_conflict_watchlist") or [])
    briefs: Dict[str, Any] = {}
    tried = failed = 0

    def refresh(rows: Any) -> List[Dict[str, Any]]:
        nonlocal tried, failed
        fresh = []
        for old in rows or []:
            if not isinstance(old, dict) or not old.get("symbol"):
                continue
            tried += 1
            try:
                payload = build(str(old["symbol"]), as_of, db_path=db_path)
            except Exception:
                logger.warning("舊預算檔重算個股頁失敗 sid=%s", old.get("symbol"), exc_info=True)
                payload = None
            if not _has_chart_levels(payload):
                failed += 1
                continue
            row = apply_chart_levels(dict(old), payload)
            brief = chart_risk_brief(payload)
            if brief:
                briefs[str(row["symbol"])] = brief
            fresh.append(row)
        return [_public(r) for r in _drop_payload_conflicts(fresh, conflicts, excluded)]

    picked = refresh(result.get("candidates"))
    warned = refresh(result.get("exhaust_warnings"))
    if tried and failed == tried:
        raise RuntimeError("scanner_refresh_failed")
    try:
        rotation = scan_rotation_unfired_candidates(db_path, as_of=as_of)
    except Exception:
        logger.warning("舊預算檔重算輪動名單失敗 as_of=%s", as_of, exc_info=True)
        rotation = []
    kept = {str(r.get("symbol")) for r in picked + warned}
    return {
        **result,
        "as_of_date": as_of,
        "scanner_cache_rev": SCANNER_CACHE_REV,
        "candidates": picked,
        "exhaust_warnings": warned,
        "bear_conflict_watchlist": conflicts,
        "excluded": excluded,
        "chart_risk_briefs": {k: v for k, v in briefs.items() if k in kept},
        "rotation_unfired": rotation,
        "rotation_unfired_meta": dict(ROTATION_UNFIRED_META),
    }


ATTACK_SETUPS = ("WAVE_2_TO_3", "WAVE_4_TO_5", "BREAKOUT_READY")
NON_ATTACK_PRIMARY = {
    "DOUBLE_BOTTOM", "TRIPLE_BOTTOM", "HS_BOTTOM", "BOTTOM_ABC_BOUNCE", "V_BOTTOM",
    "BOX_RANGE", "BOX_DISTRIBUTION", "TRI_SYM", "TRI_ASC", "TRI_DESC",
    "IMPULSE_BEAR", "V_TOP", "HS_TOP", "BROKEN_TOP", "DOUBLE_TOP", "TRIPLE_TOP",
    "PANIC_CAPITULATION", "APPROACHING_DOWN_BREAKOUT",
    "DISPOSITION_RANGE", "LIQUIDITY_FROZEN", "EX_RIGHTS_RESET", "INSUFFICIENT_DATA",
    "POST_BREAK_UNDECIDED", "GAP_EXHAUSTION",
}
L1_MV20_LOTS = 500.0


def _vector_l1_stats(
    quotes: pd.DataFrame,
    emerging: pd.DataFrame,
    as_of: str,
) -> Dict[str, Dict[str, Any]]:
    """groupby 之後一次算完 MV20／MA60／距季線，供 L1 硬閘，不重算浪。"""
    frames = []
    if quotes is not None and not quotes.empty:
        frames.append(quotes)
    if emerging is not None and not emerging.empty:
        frames.append(emerging)
    if not frames:
        return {}
    allq = pd.concat(frames, ignore_index=True)
    allq = allq[allq["date"].map(ymd) <= as_of].copy()
    if allq.empty:
        return {}
    allq["stock_id"] = allq["stock_id"].map(lambda x: str(x))
    allq["volume"] = pd.to_numeric(allq["volume"], errors="coerce")
    allq["close"] = pd.to_numeric(allq["close"], errors="coerce")
    allq["high"] = pd.to_numeric(allq["high"], errors="coerce") if "high" in allq.columns else allq["close"]
    allq = allq.sort_values(["stock_id", "date"]).reset_index(drop=True)
    grouped = allq.groupby("stock_id", sort=False)
    allq["mv20"] = grouped["volume"].transform(lambda s: s.rolling(20, min_periods=20).mean())
    allq["ma60"] = grouped["close"].transform(lambda s: s.rolling(60, min_periods=60).mean())
    last = grouped.tail(1)
    last = last[last["date"].map(ymd) == as_of]
    out: Dict[str, Dict[str, Any]] = {}
    for rec in last.itertuples(index=False):
        sid = str(getattr(rec, "stock_id", "") or "")
        mv20 = _f(getattr(rec, "mv20", None))
        ma60 = _f(getattr(rec, "ma60", None))
        close = _f(getattr(rec, "close", None))
        dist = None
        if close is not None and ma60 is not None and ma60 != 0:
            dist = (close - ma60) / abs(ma60)
        out[sid] = {
            "mv20": mv20,
            "ma60": ma60,
            "close": close,
            "dist_ma60": dist,
            "l1_ok": bool(mv20 is not None and mv20 >= L1_MV20_LOTS),
        }
    return out


def _apply_verdict_ssot(
    *,
    setup: Dict[str, Any],
    verdict: Optional[Dict[str, Any]],
    raw_close: float,
) -> Dict[str, Any]:
    """四價與方向只認 single_verdict；缺欄才回退 classify_setup。"""
    defense, invalidation = order_bull_levels(_px(setup.get("defense")), _px(setup.get("invalidation")))
    confirm = _px(setup.get("confirm"))
    entry = _px(raw_close)
    next_stage = setup.get("sub_tag") or setup.get("setup_type")
    trigger = None
    bear = False
    if isinstance(verdict, dict):
        bear = str(verdict.get("direction") or "") == "bear"
        if verdict.get("defense_px") and verdict.get("invalidation_px"):
            defense, invalidation = verdict.get("defense_px"), verdict.get("invalidation_px")
            if str(verdict.get("direction") or "") != "bear":
                defense, invalidation = order_bull_levels(defense, invalidation)
        if verdict.get("confirm_px") is not None:
            confirm = _px(verdict.get("confirm_px"))
        if verdict.get("entry_ref_px") is not None:
            entry = _px(verdict.get("entry_ref_px"))
        if verdict.get("next_stage"):
            next_stage = verdict.get("next_stage")
        trigger = verdict.get("trigger_mode") or None
        if trigger == "close_confirmed" and confirm is None:
            trigger = None
    # 確認價與方向都合併完才判斷觸發；缺有效確認價就不留過期的已確認。
    if trigger is None:
        close = _f(raw_close)
        hit = confirm is not None and close is not None and (
            close <= float(confirm) if bear else close >= float(confirm)
        )
        trigger = "close_confirmed" if hit else "intraday_alert"
    return {
        "entry_ref_px": entry,
        "defense_px": defense,
        "invalidation_px": invalidation,
        "confirm_px": confirm,
        "next_stage": next_stage,
        "trigger_mode": trigger,
    }


def unclear_attack_reason(verdict: Optional[Dict[str, Any]], setup_type: str) -> Optional[str]:
    """空方、落底／整理或結構未明不得進多頭突破／2 轉 3／4 轉 5。"""
    if setup_type not in ATTACK_SETUPS:
        return None
    if not isinstance(verdict, dict):
        return None
    code = str(verdict.get("primary_code") or "unclear")
    direction = str(verdict.get("direction") or "")
    if code in NON_ATTACK_PRIMARY or direction == "bear":
        return f"single_verdict_unclear_conflict: {code}"
    if direction == "bull":
        return None
    if setup_type in ("BREAKOUT_READY", "WAVE_2_TO_3"):
        return f"single_verdict_unclear_conflict: {code}"
    return None


def scan_setup_candidates(
    db_path: str,
    *,
    as_of_date: Optional[str] = None,
    limit: int = 10,
    per_setup_limit: int = 4,
    bars60: Optional[Dict[str, List[Any]]] = None,
) -> Dict[str, Any]:
    as_of = ymd(as_of_date) or latest_complete_date(db_path)
    if not as_of:
        return {
            "as_of_date": None, "scanner_cache_rev": SCANNER_CACHE_REV, "candidates": [], "exhaust_warnings": [],
            "disposition_watchlist": [], "bear_conflict_watchlist": [], "excluded": {},
            "rotation_unfired": [], "rotation_unfired_meta": dict(ROTATION_UNFIRED_META),
        }
    con = _connect_ro(db_path)
    try:
        master = _master(con)
        sessions = [ymd(r[0]) for r in con.execute(
            "SELECT DISTINCT date FROM daily_quotes WHERE date<=? ORDER BY date", (as_of,)
        )]
        start = sessions[-90] if len(sessions) >= 90 else (sessions[0] if sessions else as_of)
        quotes = pd.read_sql_query(
            "SELECT stock_id, date, open, high, low, close, volume, foreign_net, trust_net, dealer_net "
            "FROM daily_quotes WHERE date<=? AND date>=?",
            con,
            params=(as_of, start),
        )
        emerging = pd.DataFrame()
        if _table_exists(con, "emerging_quotes"):
            emerging = pd.read_sql_query(
                "SELECT stock_id, date, open, high, low, close, volume, foreign_net, trust_net, dealer_net "
                "FROM emerging_quotes WHERE date<=? AND date>=?",
                con,
                params=(as_of, start),
            )
        disp = set()
        if _table_exists(con, "disposition_notices"):
            disp = {
                str(r[0])
                for r in con.execute(
                    "SELECT stock_id FROM disposition_notices WHERE start_ymd<=? AND end_ymd>=?",
                    (as_of, as_of),
                )
                if str(r[0]).isdigit() and len(str(r[0])) == 4
            }
        events = []
        ex_rows: Dict[str, List[Dict[str, Any]]] = {}
        if _table_exists(con, "ex_rights"):
            events = con.execute(
                "SELECT stock_id, ex_date, kind FROM ex_rights WHERE ex_date<=? AND kind IN ('減資','分割')",
                (as_of,),
            ).fetchall()
            for rec in con.execute(
                "SELECT stock_id, ex_date, kind, close_before, ref_price, factor, source FROM ex_rights WHERE ex_date<=?",
                (as_of,),
            ):
                ex_rows.setdefault(str(rec[0]), []).append({
                    "ex_date": rec[1], "kind": rec[2], "close_before": rec[3],
                    "ref_price": rec[4], "factor": rec[5], "source": rec[6],
                })
        flow = pd.DataFrame()
        if _table_exists(con, "daily_sector_flow"):
            flow = pd.read_sql_query(
                "SELECT date, industry, three_net FROM daily_sector_flow WHERE date<=?",
                con,
                params=(as_of,),
            )
        minute: Dict[str, List[Dict[str, Any]]] = {}
        if bars60 is None and _table_exists(con, "minute_bars"):
            prev = sessions[-2] if len(sessions) >= 2 else as_of
            for sid, ts, close in con.execute(
                "SELECT stock_id, ts, c FROM minute_bars WHERE interval='60' AND substr(ts,1,8)<=? AND substr(ts,1,8)>=? ORDER BY ts",
                (as_of, prev),
            ):
                minute.setdefault(str(sid), []).append({"ts": str(ts), "c": close})
        else:
            minute = bars60 or {}
    finally:
        con.close()

    quotes["date"] = quotes["date"].map(ymd)
    quotes = quotes[quotes["date"] <= as_of]
    if not emerging.empty:
        emerging["date"] = emerging["date"].map(ymd)
        emerging = emerging[emerging["date"] <= as_of]
    regime = regime_as_of(db_path, as_of)
    heat_as_of = None if flow.empty else ymd(flow["date"].max())
    gap = 99
    if heat_as_of and heat_as_of in sessions and as_of in sessions:
        gap = sessions.index(as_of) - sessions.index(heat_as_of)
    elif heat_as_of and as_of in sessions:
        earlier = [d for d in sessions if d <= heat_as_of]
        gap = sessions.index(as_of) - sessions.index(earlier[-1]) if earlier else 99
    stale = heat_as_of is None or gap > 2
    rank_map: Dict[str, int] = {}
    inflow_map: Dict[str, float] = {}
    sector_n = 0
    if not flow.empty and not stale and as_of in sessions:
        flow = flow.copy()
        flow["date"] = flow["date"].map(ymd)
        window = sessions[max(0, sessions.index(as_of) - 4): sessions.index(as_of) + 1]
        part = flow[flow["date"].isin(window)]
        if not part.empty:
            summed = part.groupby("industry")["three_net"].sum().sort_values(ascending=False)
            sector_n = int(len(summed))
            rank_map = {str(k): i + 1 for i, k in enumerate(list(summed.index))}
        today = flow[flow["date"] == heat_as_of]
        inflow_map = {str(r.industry): float(r.three_net or 0) for r in today.itertuples()}
    recent_cut = sessions[-20] if len(sessions) >= 20 else (sessions[0] if sessions else as_of)
    unverified = {str(sid) for sid, day, _kind in events if ymd(day) >= recent_cut}
    grouped = {str(k): g.sort_values("date") for k, g in quotes.groupby("stock_id")} if not quotes.empty else {}
    em_grouped = {str(k): g.sort_values("date") for k, g in emerging.groupby("stock_id")} if not emerging.empty else {}
    l1_stats = _vector_l1_stats(quotes, emerging, as_of)
    scored: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []
    watch: List[Dict[str, Any]] = []
    excluded = {"mapping_unverified": 0, "LIQUIDITY_FROZEN": 0, "DISPOSITION_RANGE": 0, "limit_lock": 0, "thin": 0, "no_setup": 0, "single_verdict_bear_conflict": 0}
    bear_conflicts: List[Dict[str, Any]] = []
    names = {item["symbol"]: item for item in master}
    for sid in sorted(disp):
        item = names.get(sid) or {}
        rec = {"symbol": sid, "name": item.get("name"), "reason": "DISPOSITION_RANGE", "as_of_date": as_of}
        frame = grouped.get(sid)
        if frame is None:
            frame = em_grouped.get(sid)
        else:
            frame = _adjusted_frame(frame, ex_rows.get(sid) or [], as_of)
        _fill_levels_from_frame(rec, frame, as_of)
        watch.append(rec)
    for item in master:
        sid = item["symbol"]
        if item["mapping_unverified"] or sid in unverified or not item["name"]:
            excluded["mapping_unverified"] += 1
            continue
        market = str(item["market"] or "")
        frame = grouped.get(sid)
        if frame is None and market in ("EM", "EMERGING"):
            frame = em_grouped.get(sid)
        if frame is None or len(frame) < 60:
            excluded["no_setup"] += 1
            continue
        frame = frame[frame["date"] <= as_of].tail(80).reset_index(drop=True)
        if frame.empty or ymd(frame["date"].iloc[-1]) != as_of:
            excluded["no_setup"] += 1
            continue
        last_vol = float(frame["volume"].iloc[-1] or 0)
        if market in ("EM", "EMERGING") and last_vol < 20:
            excluded["LIQUIDITY_FROZEN"] += 1
            continue
        if sid in disp:
            excluded["DISPOSITION_RANGE"] += 1
            continue
        if _limit_locked(frame):
            excluded["limit_lock"] += 1
            continue
        stats = l1_stats.get(sid) or {}
        avg20 = _f(stats.get("mv20"))
        if avg20 is None:
            avg20 = float(frame["volume"].astype(float).tail(20).mean() or 0)
        if market not in ("EM", "EMERGING") and avg20 < 300:
            excluded["thin"] += 1
            continue
        if avg20 < L1_MV20_LOTS:
            excluded["thin"] += 1
            continue
        raw_close = float(frame["close"].iloc[-1])
        pit = build_pit_adjusted_ohlc(frame, ex_rows.get(sid) or [], as_of)
        work = frame.copy()
        for col in ("open", "high", "low", "close"):
            if f"adj_{col}" in pit.columns:
                work[col] = pit[f"adj_{col}"]
        setup = classify_setup(work)
        if setup is None:
            excluded["no_setup"] += 1
            continue
        adj_close = float(work["close"].iloc[-1])
        # 有除權息或分割事件時，季線改用同一套還原價。
        adjusted = bool(ex_rows.get(sid))
        ma60 = None if adjusted else _f(stats.get("ma60"))
        if ma60 is None:
            ma60 = float(work["close"].astype(float).tail(60).mean())
        dist = None if adjusted else _f(stats.get("dist_ma60"))
        if dist is None and ma60:
            dist = (adj_close - ma60) / abs(ma60)
        confirm_px = _px(setup.get("confirm"))
        confirm_dist = abs(float(confirm_px) - adj_close) / adj_close if confirm_px and adj_close else None
        if setup["setup_type"] in ATTACK_SETUPS:
            if not (adj_close > ma60 and dist is not None and dist > 0):
                excluded["no_setup"] += 1
                continue
            if confirm_dist is not None and confirm_dist <= 0:
                excluded["no_setup"] += 1
                continue
        verdict = None
        verdict_error = None
        try:
            from elliott_wave_engine import analyze_wave_structure
            from headless_core import attach_headless

            known = [e for e in (ex_rows.get(sid) or []) if ymd(e.get("ex_date")) <= as_of]
            wave = analyze_wave_structure(frame, sid, str(item.get("name") or sid), bars60=None, ex_rights_rows=known)
            attach_headless(wave, frame, minute_bars=minute.get(sid) or None, market=market, disposition=sid in disp, emerging_lots=last_vol if market in ("EM", "EMERGING") else None, ex_rights_rows=known)
            verdict = getattr(wave, "single_verdict", None) or {}
        except Exception as exc:
            verdict = None
            verdict_error = f"single_verdict_error: {type(exc).__name__}"
            excluded["single_verdict_error"] = excluded.get("single_verdict_error", 0) + 1
            logger.warning("選股主判計算失敗 sid=%s as_of=%s", sid, as_of, exc_info=True)
        if verdict and verdict.get("primary_code") in ("LIQUIDITY_FROZEN", "DISPOSITION_RANGE", "EX_RIGHTS_RESET", "INSUFFICIENT_DATA"):
            excluded[str(verdict.get("primary_code"))] = excluded.get(str(verdict.get("primary_code")), 0) + 1
            continue
        conflict = bear_conflict_reason(verdict) or unclear_attack_reason(verdict, setup["setup_type"])
        if conflict:
            excluded["single_verdict_bear_conflict"] += 1
        elif verdict_error and setup["setup_type"] in ATTACK_SETUPS:
            # 主判算不出來不等於沒有衝突，需要主判確認的進攻型態不放行。
            conflict = verdict_error
        if conflict:
            bear_conflicts.append({
                "symbol": sid,
                "name": item["name"],
                "setup_type": setup["setup_type"],
                "sub_tag": setup["sub_tag"],
                "primary_code": (verdict or {}).get("primary_code"),
                "direction": (verdict or {}).get("direction"),
                "match_status": (verdict or {}).get("match_status"),
                "launch_allowed": (verdict or {}).get("launch_allowed"),
                "reason": conflict,
            })
            continue
        vol = get_effective_volume(
            frame, -1, market_type="EM" if market in ("EM", "EMERGING") else "TWSE"
        )
        daily_up = float(work["close"].iloc[-1]) >= float(work["close"].iloc[-2])
        bars = minute.get(sid) or []
        if bars and isinstance(bars[0], dict) and bars[0].get("ts"):
            last_day = ymd(str(bars[-1].get("ts"))[:8])
            prev_day = sessions[-2] if len(sessions) >= 2 else as_of
            if last_day not in (as_of, prev_day):
                bars = []
        mtf = mtf_points(daily_up, bars)
        vol_score = volume_points(work, vol_reliable=bool(vol.get("vol_reliable")))
        sector = str(item["sector"] or "")
        heat = heatmap_points(
            sector_rank=rank_map.get(sector),
            sector_n=sector_n,
            inflow_today=inflow_map.get(sector),
            overnight_sign=overnight_sign(frame),
            stale=stale,
        )
        chips = chip_points(_nets(frame), str(regime.get("twii_regime") or ""))
        structure = 15 + 10 + int(mtf["points"])
        breakdown = {
            "structure_score": structure,
            "vol_naked_k_score": int(vol_score["points"]),
            "heatmap_score": int(heat["points"]),
            "chip_regime_score": int(chips["points"]),
        }
        levels = _apply_verdict_ssot(setup=setup, verdict=verdict, raw_close=raw_close)
        factors = ["型態吻合", "結構完整", *vol_score["factors"], *heat["factors"], *chips["factors"]]
        if mtf["points"] == 10:
            factors.append("跨時框一致")
        risk = None
        parabolic = str((verdict or {}).get("primary_code") or "") == "PARABOLIC_RUN"
        if parabolic:
            risk = str((verdict or {}).get("risk_note") or "高乖離不追高")
        elif setup["sub_tag"] == "W4_TO_5_EXHAUST_WARN":
            risk = EXHAUST_NOTE
        elif verdict_error:
            risk = "主判暫無法計算"
        elif mtf["warning"]:
            risk = mtf["warning"]
        dual = None
        if abs(adj_close - raw_close) > 1e-6:
            dual = "還原價與成交價並列"
        row = {
            "symbol": sid,
            "name": item["name"],
            "market": market or None,
            "sector": item["sector"],
            "as_of_date": as_of,
            "setup_type": setup["setup_type"],
            "sub_tag": setup["sub_tag"],
            "match_score": min(100, sum(breakdown.values())),
            "score_breakdown": breakdown,
            "matched_factors": factors,
            "entry_ref_px": levels["entry_ref_px"],
            "defense_px": levels["defense_px"],
            "invalidation_px": levels["invalidation_px"],
            "confirm_px": levels["confirm_px"],
            "next_stage": levels["next_stage"],
            "trigger_mode": levels["trigger_mode"],
            "in_fill_window": bool((verdict or {}).get("in_fill_window")),
            "dual_basis_note": ((verdict or {}).get("dual_basis") or {}).get("dual_basis_note") or dual,
            "primary_code": (verdict or {}).get("primary_code"),
            "direction": (verdict or {}).get("direction"),
            "match_status": (verdict or {}).get("match_status"),
            "launch_allowed": (verdict or {}).get("launch_allowed"),
            "heatmap_as_of": heat_as_of,
            "heatmap_stale": bool(stale),
            "heatmap_rank": None if stale else rank_map.get(sector),
            "chip_summary": chips["chip_summary"],
            "vol_reliable": bool(vol.get("vol_reliable")),
            "mtf_unavailable": bool(mtf["mtf_unavailable"]),
            "headwind_warning": bool(chips["headwind_warning"]),
            "risk_note": risk,
            "_avg_vol20": avg20,
        }
        if parabolic or setup["sub_tag"] == "W4_TO_5_EXHAUST_WARN":
            warnings.append(row)
        else:
            scored.append(row)
    scored = _drop_payload_conflicts(scored, bear_conflicts, excluded)
    warnings = _drop_payload_conflicts(warnings, bear_conflicts, excluded)
    picked = rank_candidates(scored, limit=limit, per_setup_limit=per_setup_limit)
    warned = rank_candidates(warnings, limit=limit, per_setup_limit=per_setup_limit)
    _align_payload_levels(picked, db_path, as_of)
    _align_payload_levels(warned, db_path, as_of)
    picked = _drop_payload_conflicts(picked, bear_conflicts, excluded)
    warned = _drop_payload_conflicts(warned, bear_conflicts, excluded)
    try:
        rotation = scan_rotation_unfired_candidates(db_path, as_of=as_of)
    except Exception:
        rotation = []
    # 輪動終榜已在通道內對齊個股頁價位；處置名單維持不在掃描內重算浪，由服務端用個股頁快取對齊。
    for row in picked:
        _stamp_row_levels(row)
    for row in warned:
        _stamp_row_levels(row)
    for row in watch:
        _stamp_row_levels(row)
    for row in rotation:
        _stamp_row_levels(row)
    return {
        "as_of_date": as_of,
        "scanner_cache_rev": SCANNER_CACHE_REV,
        "chart_risk_briefs": {str(r["symbol"]): r["_risk_brief"] for r in picked + warned if r.get("_risk_brief")},
        "candidates": [_public(r) for r in picked],
        "exhaust_warnings": [_public(r) for r in warned],
        "disposition_watchlist": watch,
        "bear_conflict_watchlist": bear_conflicts,
        "excluded": excluded,
        "heatmap_as_of": heat_as_of,
        "heatmap_stale": stale,
        "regime": regime,
        "rotation_unfired": rotation,
        "rotation_unfired_meta": dict(ROTATION_UNFIRED_META),
    }


def _connect_ro(db_path: str) -> sqlite3.Connection:
    raw = os.fspath(db_path)
    text = str(raw)
    if text.startswith("file:"):
        uri = text
        if "mode=" not in uri:
            uri += ("&" if "?" in uri else "?") + "mode=ro"
    else:
        uri = Path(text).resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=30.0)
    con.execute("PRAGMA query_only=ON")
    con.execute("PRAGMA busy_timeout=5000")
    return con


def _as_pct(value: Any) -> Optional[float]:
    num = _f(value)
    if num is None:
        return None
    if abs(num) <= 2.0:
        return num * 100.0
    return num


def _columns(con: sqlite3.Connection, table: str) -> set:
    try:
        return {str(row[1]) for row in con.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _roc_to_ymd(raw: Any) -> Optional[str]:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if len(digits) == 7:
        year = int(digits[:3]) + 1911
        return f"{year:04d}{digits[3:]}"
    if len(digits) == 8 and digits[:4].isdigit():
        return digits
    return None


def _monthly_statutory_ymd(yyyymm: str) -> Optional[str]:
    text = str(yyyymm or "").strip()
    if len(text) != 6 or not text.isdigit():
        return None
    year, month = int(text[:4]), int(text[4:6])
    if month < 1 or month > 12:
        return None
    if month == 12:
        return f"{year + 1}0110"
    return f"{year}{month + 1:02d}10"


def _quarter_statutory_ymd(year: Any, season: Any) -> Optional[str]:
    try:
        yv, sv = int(year), int(season)
    except (TypeError, ValueError):
        return None
    if sv == 1:
        return f"{yv}0515"
    if sv == 2:
        return f"{yv}0814"
    if sv == 3:
        return f"{yv}1114"
    if sv == 4:
        return f"{yv + 1}0331"
    return None


def _pit_visible(as_of: str, published_roc: Any, statutory: Optional[str]) -> bool:
    day = ymd(as_of)
    if not day:
        return False
    actual = _roc_to_ymd(published_roc)
    gate = actual or statutory
    if not gate:
        return False
    return gate <= day


def _twii_day_pct(con: sqlite3.Connection, as_of: str) -> Optional[float]:
    if not _table_exists(con, "index_daily"):
        return None
    rows = con.execute(
        "SELECT date, close, pct_change FROM index_daily "
        "WHERE (symbol='TWII' OR symbol='^TWII') AND date<=? AND close>0 "
        "ORDER BY date DESC LIMIT 2",
        (as_of,),
    ).fetchall()
    if not rows:
        return None
    day, close, pct = rows[0]
    if ymd(day) != as_of:
        return None
    got = _f(pct)
    if got is not None:
        return got
    if len(rows) < 2:
        return None
    prev = _f(rows[1][1])
    last = _f(close)
    if not prev or prev <= 0 or last is None:
        return None
    return (last / prev - 1.0) * 100.0


def _rotation_hot_chains(con: sqlite3.Connection, as_of: str) -> List[Dict[str, Any]]:
    if not _table_exists(con, "sector_flow_daily"):
        return []
    out: List[Dict[str, Any]] = []
    for rec in con.execute(
        "SELECT chain, share_ratio_5d, adv_ratio, excess_ret, leader_symbol "
        "FROM sector_flow_daily WHERE trade_date=?",
        (as_of,),
    ):
        share, adv, excess = _f(rec[1]), _f(rec[2]), _f(rec[3])
        if share is None or adv is None or excess is None:
            continue
        if share >= 1.3 and adv >= 0.60 and excess >= 1.5:
            out.append({
                "chain": str(rec[0] or "").strip(),
                "share_ratio_5d": share,
                "adv_ratio": adv,
                "excess_ret": excess,
                "leader_symbol": str(rec[4] or "").strip(),
            })
    return [row for row in out if row["chain"]]


def _rotation_members(con: sqlite3.Connection, chains: Sequence[str]) -> Dict[str, List[Dict[str, str]]]:
    grouped: Dict[str, List[Dict[str, str]]] = {c: [] for c in chains}
    if not chains:
        return grouped
    if _table_exists(con, "stock_fine_industry"):
        return _rotation_members_from_fine(con, chains, grouped)
    if not _table_exists(con, "stock_universe"):
        return grouped
    marks = ",".join("?" * len(chains))
    sql = (
        "SELECT stock_id, stock_name, market_type, industry FROM stock_universe "
        f"WHERE industry IN ({marks})"
    )
    for rec in con.execute(sql, tuple(chains)):
        _append_rotation_member(grouped, rec[0], rec[3], rec[1], rec[2])
    return grouped


def _append_rotation_member(
    grouped: Dict[str, List[Dict[str, str]]],
    sid_raw: Any,
    chain_raw: Any,
    name_raw: Any,
    market_raw: Any,
) -> None:
    sid = str(sid_raw or "").strip()
    chain = str(chain_raw or "").strip()
    if chain not in grouped:
        return
    if not sid.isdigit() or len(sid) != 4:
        return
    if any(row["symbol"] == sid for row in grouped[chain]):
        return
    grouped[chain].append({
        "symbol": sid,
        "name": str(name_raw or "").strip(),
        "market": str(market_raw or "").strip(),
    })


def _rotation_member_labels(
    con: sqlite3.Connection, sids: Sequence[str],
) -> Dict[str, Tuple[str, str]]:
    out: Dict[str, Tuple[str, str]] = {}
    if not sids:
        return out
    marks = ",".join("?" * len(sids))
    if _table_exists(con, "stock_universe"):
        ucols = _columns(con, "stock_universe")
        pick_name = "stock_name" if "stock_name" in ucols else ""
        pick_mkt = "market_type" if "market_type" in ucols else ("market" if "market" in ucols else "")
        fields = ["stock_id"]
        if pick_name:
            fields.append(pick_name)
        if pick_mkt:
            fields.append(pick_mkt)
        for rec in con.execute(
            f"SELECT {', '.join(fields)} FROM stock_universe WHERE stock_id IN ({marks})",
            tuple(sids),
        ):
            sid = str(rec[0] or "").strip()
            name = market = ""
            cursor = 1
            if pick_name:
                name = str(rec[cursor] or "").strip()
                cursor += 1
            if pick_mkt:
                market = str(rec[cursor] or "").strip()
            out[sid] = (name, market)
    need = [sid for sid in sids if not (out.get(sid) or ("", ""))[0]]
    if need and _table_exists(con, "daily_quotes"):
        qcols = _columns(con, "daily_quotes")
        q_name = "stock_name" if "stock_name" in qcols else ""
        q_mkt = "market" if "market" in qcols else ""
        q_marks = ",".join("?" * len(need))
        fields = ["stock_id"]
        if q_name:
            fields.append(q_name)
        if q_mkt:
            fields.append(q_mkt)
        for rec in con.execute(
            f"SELECT {', '.join(fields)} FROM daily_quotes WHERE stock_id IN ({q_marks}) ORDER BY date DESC",
            tuple(need),
        ):
            sid = str(rec[0] or "").strip()
            prev = out.get(sid) or ("", "")
            if prev[0]:
                continue
            cursor = 1
            name = prev[0]
            market = prev[1]
            if q_name:
                name = str(rec[cursor] or "").strip() or name
                cursor += 1
            if q_mkt:
                market = str(rec[cursor] or "").strip() or market
            out[sid] = (name, market)
    return out


def _rotation_members_from_fine(
    con: sqlite3.Connection,
    chains: Sequence[str],
    grouped: Dict[str, List[Dict[str, str]]],
) -> Dict[str, List[Dict[str, str]]]:
    cols = _columns(con, "stock_fine_industry")
    sid_col = "stock_id" if "stock_id" in cols else ("symbol" if "symbol" in cols else "")
    chain_col = "chain" if "chain" in cols else ""
    if not sid_col or not chain_col:
        return grouped
    marks = ",".join("?" * len(chains))
    pairs: List[Tuple[str, str]] = []
    for rec in con.execute(
        f"SELECT {sid_col}, {chain_col} FROM stock_fine_industry WHERE {chain_col} IN ({marks})",
        tuple(chains),
    ):
        sid = str(rec[0] or "").strip()
        chain = str(rec[1] or "").strip()
        if chain in grouped and sid.isdigit() and len(sid) == 4:
            pairs.append((sid, chain))
    labels = _rotation_member_labels(con, [sid for sid, _ in pairs])
    for sid, chain in pairs:
        name, market = labels.get(sid) or ("", "")
        _append_rotation_member(grouped, sid, chain, name, market)
    return grouped


def _rotation_disp(con: sqlite3.Connection, as_of: str) -> set:
    if not _table_exists(con, "disposition_notices"):
        return set()
    return {
        str(r[0])
        for r in con.execute(
            "SELECT stock_id FROM disposition_notices WHERE start_ymd<=? AND end_ymd>=?",
            (as_of, as_of),
        )
        if str(r[0]).isdigit() and len(str(r[0])) == 4
    }


def _rotation_quotes(
    con: sqlite3.Connection, as_of: str, sids: Sequence[str], lookback: int = 120,
) -> Dict[str, List[Tuple[str, float, float, float, float, float, Optional[float]]]]:
    out: Dict[str, List[Tuple[str, float, float, float, float, float, Optional[float]]]] = defaultdict(list)
    if not sids or not _table_exists(con, "daily_quotes"):
        return out
    days = [
        ymd(r[0])
        for r in con.execute(
            "SELECT DISTINCT date FROM daily_quotes WHERE date<=? ORDER BY date DESC LIMIT ?",
            (as_of, lookback),
        )
    ]
    if not days:
        return out
    start = days[-1]
    marks = ",".join("?" * len(sids))
    rows = con.execute(
        f"SELECT stock_id, date, open, high, low, close, volume, foreign_net "
        f"FROM daily_quotes WHERE date>=? AND date<=? AND stock_id IN ({marks}) ORDER BY date",
        tuple([start, as_of, *sids]),
    )
    for rec in rows:
        sid = str(rec[0] or "").strip()
        day = ymd(rec[1])
        o, h, lo, c, v = _f(rec[2]), _f(rec[3]), _f(rec[4]), _f(rec[5]), _f(rec[6])
        if not day or None in (o, h, lo, c, v):
            continue
        out[sid].append((day, float(o), float(h), float(lo), float(c), float(v), _f(rec[7])))
    return out


def _rotation_fundamentals(
    con: sqlite3.Connection, as_of: str, sids: Sequence[str],
) -> Dict[str, Dict[str, Any]]:
    fund: Dict[str, Dict[str, Any]] = {s: {"eps_ok": False, "yoy": None, "mom": None} for s in sids}
    if not sids:
        return fund
    marks = ",".join("?" * len(sids))
    if _table_exists(con, "quarterly_income"):
        qcols = _columns(con, "quarterly_income")
        pub_col = "published_roc" if "published_roc" in qcols else ""
        fields = "stock_id, year, season, operating_income, net_income, eps"
        if pub_col:
            fields += f", {pub_col}"
        qrows = con.execute(
            f"SELECT {fields} FROM quarterly_income WHERE stock_id IN ({marks}) "
            f"ORDER BY year DESC, season DESC",
            tuple(sids),
        )
        buckets: Dict[str, List[Tuple[float, float]]] = defaultdict(list)
        for rec in qrows:
            sid = str(rec[0] or "").strip()
            if len(buckets[sid]) >= 4:
                continue
            statutory = _quarter_statutory_ymd(rec[1], rec[2])
            published = rec[6] if pub_col else ""
            if not _pit_visible(as_of, published, statutory):
                continue
            opi, neti, eps = _f(rec[3]), _f(rec[4]), _f(rec[5])
            if opi is None:
                opi = neti
            if opi is None or eps is None:
                buckets[sid].append((-1.0, -1.0))
            else:
                buckets[sid].append((opi, eps))
        for sid, pairs in buckets.items():
            fund[sid]["eps_ok"] = len(pairs) >= 4 and all(a > 0 and b > 0 for a, b in pairs[:4])
    if _table_exists(con, "monthly_revenue"):
        yyyymm = as_of[:6]
        mcols = _columns(con, "monthly_revenue")
        pub_col = "published_roc" if "published_roc" in mcols else ""
        fields = "stock_id, yyyymm, yoy_pct, mom_pct"
        if pub_col:
            fields += f", {pub_col}"
        mrows = con.execute(
            f"SELECT {fields} FROM monthly_revenue "
            f"WHERE stock_id IN ({marks}) AND yyyymm<=? ORDER BY yyyymm DESC",
            tuple([*sids, yyyymm]),
        )
        seen = set()
        for rec in mrows:
            sid = str(rec[0] or "").strip()
            if sid in seen:
                continue
            statutory = _monthly_statutory_ymd(str(rec[1] or ""))
            published = rec[4] if pub_col else ""
            if not _pit_visible(as_of, published, statutory):
                continue
            seen.add(sid)
            fund[sid]["yoy"] = _as_pct(rec[2])
            fund[sid]["mom"] = _as_pct(rec[3])
    return fund


def _rb_vol_ratio(bars: Sequence[Tuple]) -> Optional[float]:
    if len(bars) < 6:
        return None
    win = bars[-11:-1] if len(bars) >= 11 else bars[:-1]
    if len(win) < 5:
        return None
    up = dn = 0.0
    prev_c = None
    for rec in win:
        close, vol = rec[4], rec[5]
        if prev_c is not None:
            if close > prev_c:
                up += vol
            elif close < prev_c:
                dn += vol
        prev_c = close
    if dn <= 0:
        return None if up <= 0 else 99.0
    return up / dn


def _median(vals: Sequence[float]) -> Optional[float]:
    arr = sorted(v for v in vals if v is not None and v == v)
    if not arr:
        return None
    mid = len(arr) // 2
    if len(arr) % 2:
        return arr[mid]
    return (arr[mid - 1] + arr[mid]) / 2.0


def _ex_events(con: sqlite3.Connection, as_of: str, sids: Sequence[str]) -> Dict[str, List[Dict[str, Any]]]:
    """一次讀出候選股截至當日的除權息／分割事件，欄位與個股頁相同。"""
    out: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    cols = ("stock_id", "ex_date", "kind", "close_before", "ref_price", "factor", "source")
    if not sids or not _table_exists(con, "ex_rights") or not set(cols) <= _columns(con, "ex_rights"):
        return out
    marks = ",".join("?" * len(sids))
    for rec in con.execute(f"SELECT {', '.join(cols)} FROM ex_rights WHERE stock_id IN ({marks})", tuple(sids)):
        row = dict(zip(cols, rec))
        row["ex_date"] = ymd(row["ex_date"])
        if row["ex_date"] and row["ex_date"] <= as_of:
            out[str(row["stock_id"])].append(row)
    return out


def _adjusted_bars(bars: List[Tuple], events: Sequence[Dict[str, Any]], as_of: str) -> List[Tuple]:
    """把 (日, 開, 高, 低, 收, 量, 外資) 換成與個股頁相同的還原價；量與外資不動。"""
    if not events or not bars:
        return bars
    frame = pd.DataFrame([b[:6] for b in bars], columns=["date", "open", "high", "low", "close", "volume"])
    try:
        adj = structure_frame(frame, list(events), as_of_date=as_of)
        vals = adj[["open", "high", "low", "close"]].astype(float).to_numpy().tolist()
    except Exception:
        return bars
    if len(vals) != len(bars) or any(v != v or v <= 0 for r in vals for v in r):
        return bars
    return [(b[0], *r, b[5], b[6]) for b, r in zip(bars, vals)]


def _adjusted_frame(frame: Any, events: Sequence[Dict[str, Any]], as_of: str) -> Any:
    if not events or frame is None or getattr(frame, "empty", True):
        return frame
    try:
        work = frame[frame["date"].map(ymd) <= as_of].tail(80).reset_index(drop=True)
        return structure_frame(work, list(events), as_of_date=as_of)
    except Exception:
        return frame


def _has_chart_levels(payload: Any) -> bool:
    return isinstance(payload, dict) and isinstance(payload.get("levels"), dict) and bool(payload["levels"])


def apply_chart_levels(row: Dict[str, Any], payload: Dict[str, Any]) -> Dict[str, Any]:
    """觀察名單的價位整組照抄個股頁；個股頁沒有的價就留空，摘要裡的防守參考同步改寫。

    整份 payload 缺價位時不動原列，另回一份標了同步失敗的副本。
    """
    if not _has_chart_levels(payload):
        return {**row, "levels_sync_failed": True}
    row.pop("levels_sync_failed", None)
    return _copy_chart_levels(row, payload)


def clear_chart_levels(row: Dict[str, Any]) -> Dict[str, Any]:
    """明確清空價位與主判，給呼叫端自己持有的列使用。"""
    return _copy_chart_levels(row, {})


def _copy_chart_levels(row: Dict[str, Any], payload: Dict[str, Any]) -> Dict[str, Any]:
    levels = payload.get("levels") or {}
    verdict = payload.get("verdict") or {}
    for key in ("defense_px", "invalidation_px", "confirm_px", "next_stage", "trigger_mode"):
        row[key] = levels.get(key)
    if levels.get("entry_ref_px") is not None:
        row["entry_ref_px"] = levels.get("entry_ref_px")
    target = _first_open_target_px(levels)
    row["target_px"] = row["target_1_px"] = target
    for key in ("primary_code", "direction", "match_status", "launch_allowed"):
        row[key] = verdict.get(key)
    if isinstance(row.get("summary"), str) and "防守參考" in row["summary"]:
        defense = _f(row.get("defense_px"))
        text = f"防守參考{defense:.2f}" if defense else "防守參考暫無"
        row["summary"] = re.sub(r"防守參考(?:[0-9.]+|暫無)", text, row["summary"])
    return _stamp_row_levels(row)


def _sync_chart_levels(
    rows: List[Dict[str, Any]], db_path: str, as_of: str, keep: Any = None,
) -> List[Dict[str, Any]]:
    """只對最終入選的少數幾檔取個股頁價位；取不到就清空價位，不留另一套算法的數字。"""
    if not rows:
        return rows
    try:
        from chart_payload_v2 import build_chart_payload_v2
    except Exception:
        build_chart_payload_v2 = None
    kept: List[bool] = []
    for row in rows:
        payload: Dict[str, Any] = {}
        if build_chart_payload_v2 is not None:
            try:
                payload = build_chart_payload_v2(str(row.get("symbol") or ""), as_of, db_path=db_path) or {}
            except Exception:
                payload = {}
        if _has_chart_levels(payload):
            apply_chart_levels(row, payload)
        else:
            clear_chart_levels(row)
        if keep is not None:
            kept.append(bool(keep(row, payload)))
    return rows if keep is None else [r for r, ok in zip(rows, kept) if ok]


def rotation_runup_fired(bars: Sequence[Tuple]) -> bool:
    """近期已急漲：多日累積漲幅、或從近 4 根低點拉起的幅度超過上限。bars 須為還原價。"""
    if len(bars) < 2:
        return False
    close = float(bars[-1][4])
    for span, cap in ROTATION_RUNUP_CAPS:
        if len(bars) > span:
            base = float(bars[-1 - span][4])
            if base > 0 and (close / base - 1.0) * 100.0 >= cap:
                return True
    lows = [float(b[3]) for b in bars[-4:] if b[3] and float(b[3]) > 0]
    return bool(lows) and (close / min(lows) - 1.0) * 100.0 >= ROTATION_LOW_RUNUP_CAP


def _day_change_pct(row: Dict[str, Any], payload: Dict[str, Any]) -> Optional[float]:
    bars = payload.get("bars_daily") or []
    if len(bars) >= 2:
        prev, last = (_f(((b or {}).get("ohlc_adj") or (b or {}).get("ohlc_raw") or {}).get("c")) for b in bars[-2:])
        if prev and last:
            return (last / prev - 1.0) * 100.0
    return _f(row.get("change_pct"))


def rotation_red_light(row: Dict[str, Any], payload: Optional[Dict[str, Any]] = None) -> bool:
    """個股頁亮紅燈「警戒避開」，或未放行且已轉弱的標的。"""
    body = payload if isinstance(payload, dict) else {}
    verdict, watching = body.get("verdict") or {}, body.get("watching_view") or {}
    holding, meta = body.get("holding_view") or {}, body.get("meta") or {}
    brief = body.get("risk_brief") or chart_risk_brief(body) or {}
    sources = (row, verdict, watching)
    if any(str(src.get("action_signal") or "").lower() == "avoid" for src in sources):
        return True
    if any(str(src.get(k) or "").upper() == "T4" for src in (*sources, brief) for k in ("tier", "t_ladder")):
        return True
    # 與個股頁燈號同一套：凍結、量化硬擋都是紅燈。
    if meta.get("is_liquidity_frozen") or verdict.get("quant_launch_blocked"):
        return True
    if watching.get("chase_hard") or verdict.get("quant_downgrade_flags") or holding.get("distribution_alert"):
        return True
    texts = [str(src.get(k) or "") for src in sources for k in ("action_text", "risk_note", "status_note")]
    if any("警戒避開" in t for t in texts):
        return True
    launch = row.get("launch_allowed", verdict.get("launch_allowed"))
    if launch is not False:
        return False
    flags = [f for src in sources for k in ("quant_soft_flags", "chase_soft", "secondary_flags")
             for f in (src.get(k) or [])]
    if any(str(f) in ROTATION_WEAK_FLAGS for f in flags) or any(w in t for t in texts for w in ROTATION_WEAK_WORDS):
        return True
    change = _day_change_pct(row, body)
    return change is not None and change <= ROTATION_DROP_PCT


def rotation_long_ok(row: Dict[str, Any], payload: Optional[Dict[str, Any]] = None) -> bool:
    """多方輪動池只收非空方、沒亮紅燈、且防守價在現價下方的標的。"""
    code = str(row.get("primary_code") or "")
    if code in ROTATION_HOT_CODES or code in ROTATION_BEAR_CODES or bear_conflict_reason(row):
        return False
    if rotation_red_light(row, payload):
        return False
    close = _f(row.get("entry_ref_px") or row.get("close_px"))
    if close is None or close <= 0:
        return True
    levels = (payload or {}).get("levels") or {}
    guards = (row.get("defense_px"), row.get("invalidation_px"), levels.get("short_defense_px"))
    return not any((_f(g) or 0.0) >= close for g in guards)


def scan_rotation_unfired_candidates(
    db_path: str,
    as_of: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """頁籤 A：輪動未噴獨立通道。只讀、不過 SETUP_TYPES／PUBLIC_FIELDS、不放寬硬湊。"""
    day = ymd(as_of) or latest_complete_date(db_path)
    if not day:
        return []
    try:
        con = _connect_ro(db_path)
    except sqlite3.Error:
        return []
    try:
        twii = _twii_day_pct(con, day)
        if twii is None or abs(twii) >= 2.5 or twii <= -2.0:
            return []
        hot = _rotation_hot_chains(con, day)
        if not hot:
            return []
        chain_names = [h["chain"] for h in hot]
        members = _rotation_members(con, chain_names)
        sids: List[str] = []
        seen = set()
        for rows in members.values():
            for row in rows:
                sid = row["symbol"]
                if sid in seen:
                    continue
                seen.add(sid)
                sids.append(sid)
        if not sids:
            return []
        quotes = _rotation_quotes(con, day, sids)
        ex_events = _ex_events(con, day, sids)
        disp = _rotation_disp(con, day)
        fund = _rotation_fundamentals(con, day, sids)
        by_chain: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for pack in hot:
            chain = pack["chain"]
            rows = members.get(chain) or []
            scored: List[Dict[str, Any]] = []
            turns: List[Tuple[str, float]] = []
            for row in rows:
                sid = row["symbol"]
                bars = quotes.get(sid) or []
                if not bars or bars[-1][0] != day or len(bars) < 21:
                    continue
                last = bars[-1]
                prev = bars[-2]
                avg20 = sum(b[5] for b in bars[-21:-1]) / 20.0
                if avg20 < 500:
                    continue
                med_turn_vals = [b[4] * b[5] for b in bars[-120:]]
                med = _median(med_turn_vals)
                if med is None:
                    continue
                turns.append((sid, med))
                scored.append({
                    "row": row, "bars": bars, "last": last, "prev": prev,
                    "avg20": avg20, "med": med, "pack": pack,
                })
            n_cut = max(3, int((len(turns) * 0.25) + 0.999))
            ranked_turn = sorted(turns, key=lambda x: x[1], reverse=True)
            leaders = {sid for sid, _ in ranked_turn[:n_cut]}
            lead_sym = pack.get("leader_symbol") or ""
            if lead_sym:
                leaders.add(lead_sym)
            amt20 = []
            kept: List[Dict[str, Any]] = []
            for item in scored:
                sid = item["row"]["symbol"]
                if sid in leaders or sid in disp:
                    continue
                turn20 = sum(b[4] * b[5] for b in item["bars"][-21:-1]) / 20.0
                # 漲跌幅、乖離與量價方向都用還原價，避免分割或除權造成假跌幅。
                bars = _adjusted_bars(item["bars"], ex_events.get(sid) or [], day)
                last, prev = bars[-1], bars[-2]
                close, high, prev_c = last[4], last[2], prev[4]
                if prev_c <= 0:
                    continue
                chg = (close / prev_c - 1.0) * 100.0
                if chg >= 4.0:
                    continue
                if close >= prev_c * 1.095 and close >= high * 0.999:
                    continue
                if rotation_runup_fired(bars):
                    continue
                ma20 = sum(b[4] for b in bars[-20:]) / 20.0
                if ma20 <= 0:
                    continue
                bias = (close / ma20 - 1.0) * 100.0
                if bias >= 20.0:
                    continue
                fin = fund.get(sid) or {}
                if not fin.get("eps_ok"):
                    continue
                yoy, mom = fin.get("yoy"), fin.get("mom")
                if yoy is None and mom is None:
                    continue
                if not ((yoy is not None and yoy >= 20.0) or (mom is not None and mom >= 5.0)):
                    continue
                rb = _rb_vol_ratio(bars)
                if rb is None or rb < 1.15:
                    continue
                foreign = [b[6] for b in bars[-2:] if b[6] is not None]
                if len(foreign) >= 2 and all(v > 0 for v in foreign):
                    continue
                amt20.append(turn20)
                kept.append({
                    **item,
                    "chg": chg,
                    "bias": bias,
                    "yoy": yoy or 0.0,
                    "mom": mom or 0.0,
                    "rb": rb,
                    "turn20": turn20,
                    "defense": ma20,
                })
            if not kept:
                continue
            ordered_amt = sorted(amt20)
            n_amt = len(ordered_amt)
            pool: List[Dict[str, Any]] = []
            for item in kept:
                rank = sum(1 for x in ordered_amt if x <= item["turn20"])
                pctile = rank / float(n_amt) if n_amt else 0.0
                if pctile < 0.40:
                    continue
                mix = item["mom"] + 0.5 * item["yoy"]
                pool.append({**item, "mix": mix, "pctile": pctile})
            pool.sort(key=lambda x: (x["mix"], x["rb"]), reverse=True)
            by_chain[chain].extend(pool[:3])
        flat: List[Dict[str, Any]] = []
        for chain, pool in by_chain.items():
            for item in pool:
                row = item["row"]
                pack = item["pack"]
                summary = (
                    f"{pack['chain']}　超額{pack['excess_ret']:+.1f}%　"
                    f"乖離{item['bias']:+.1f}%　營收MoM{item['mom']:+.1f}%／YoY{item['yoy']:+.1f}%　"
                    f"紅黑量比{item['rb']:.2f}　防守參考{item['defense']:.2f}"
                )
                flat.append({
                    "symbol": row["symbol"],
                    "name": row["name"],
                    "market": row["market"],
                    "sector": pack["chain"],
                    "as_of_date": day,
                    "gate": "pit_verified",
                    "summary": summary,
                    "excess_ret": pack["excess_ret"],
                    "bias_ma20_pct": round(item["bias"], 2),
                    "rev_mom": round(item["mom"], 2),
                    "rev_yoy": round(item["yoy"], 2),
                    "rb_vol_ratio": round(item["rb"], 3),
                    "defense_px": _px(item["defense"]),
                    "entry_ref_px": _px(item["last"][4]),
                    "close_px": _px(item["last"][4]),
                    "invalidation_px": None,
                    "confirm_px": None,
                    "target_px": None,
                    "target_1_px": None,
                })
                _stamp_row_levels(flat[-1])
        flat.sort(key=lambda r: (r.get("rev_mom", 0) + 0.5 * r.get("rev_yoy", 0), r.get("rb_vol_ratio", 0)), reverse=True)
        return _sync_chart_levels(flat[:3], db_path, day, keep=rotation_long_ok)
    except sqlite3.Error:
        return []
    finally:
        con.close()


def write_scanner_snapshot(rows: Sequence[Dict[str, Any]], path: str = SNAPSHOT) -> List[Dict[str, Any]]:
    incoming = []
    for row in rows:
        incoming.append({
            "as_of": row.get("as_of_date"),
            "symbol": row.get("symbol"),
            "written_before_peek": True,
            "is_live": True,
            "setup_type": row.get("setup_type"),
            "sub_tag": row.get("sub_tag"),
            "match_score": row.get("match_score"),
            "defense": row.get("defense_px"),
            "invalidation": row.get("invalidation_px"),
            "confirm_px": row.get("confirm_px"),
        })
    return upsert_snapshots(Path(path), incoming)


def snapshot_text(path: str) -> str:
    return Path(path).read_text(encoding="utf-8") if Path(path).exists() else ""


def dumps_result(result: Dict[str, Any]) -> str:
    return json.dumps(result, ensure_ascii=False, indent=2)
