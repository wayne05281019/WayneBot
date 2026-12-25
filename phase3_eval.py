"""Phase 3 盲測與對質的共用計分。只讀傳入的 K 棒，不偷看切片之後的資料。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import pandas as pd

QUOTA_CLASSES = ("bull", "bear", "chop", "reversal", "exception")
SHADOW_CODES = (
    "ROUNDING_TOP", "ROUNDING_BOTTOM", "CUP_HANDLE", "FLAG_BULL", "FLAG_BEAR",
    "ISLAND_BOTTOM", "ISLAND_TOP", "COMPOUND_HNS_B", "COMPOUND_HNS_T",
    "DIAMOND_TOP", "DIAMOND_BOTTOM", "BROADENING",
)
BASELINE_DEFENSE_PCT = 0.08


def ymd(value: Any) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())[:8]


def slice_frame(df: pd.DataFrame, as_of: str) -> pd.DataFrame:
    """只留 as_of 當天與之前。"""
    if df is None or df.empty:
        return df
    out = df.copy()
    out["_ymd"] = out["date"].map(ymd)
    out = out[out["_ymd"] <= ymd(as_of)].drop(columns=["_ymd"]).reset_index(drop=True)
    return out


def future_frame(df: pd.DataFrame, as_of: str, horizon: int) -> pd.DataFrame:
    out = df.copy()
    out["_ymd"] = out["date"].map(ymd)
    later = out[out["_ymd"] > ymd(as_of)].drop(columns=["_ymd"]).head(int(horizon))
    return later.reset_index(drop=True)


def baseline_levels(df: pd.DataFrame) -> Dict[str, float]:
    """極簡對照：60 日爆量高低、20 日高低、收盤下方 8% 防守。"""
    close = float(df["close"].iloc[-1])
    win60 = df.tail(60)
    win20 = df.tail(20)
    vol_i = int(win60["volume"].astype(float).idxmax())
    vol_row = df.loc[vol_i]
    return {
        "vol_high": float(vol_row["high"]),
        "vol_low": float(vol_row["low"]),
        "high20": float(win20["high"].max()),
        "low20": float(win20["low"].min()),
        "defense": close * (1.0 - BASELINE_DEFENSE_PCT),
        "close": close,
    }


def excursion(close: float, future: pd.DataFrame, *, bull: bool) -> Dict[str, Optional[float]]:
    if future is None or future.empty or close <= 0:
        return {"mfe": None, "mae": None, "max_drawdown": None}
    high = float(future["high"].max())
    low = float(future["low"].min())
    if bull:
        mfe = high / close - 1.0
        mae = low / close - 1.0
        dd = low / close - 1.0
    else:
        mfe = 1.0 - low / close
        mae = 1.0 - high / close
        dd = high / close - 1.0
    return {"mfe": mfe, "mae": mae, "max_drawdown": dd}


def horizon_scores(close: float, future: pd.DataFrame, *, bull: bool) -> Dict[str, Dict[str, Optional[float]]]:
    out = {}
    for h in (5, 10, 20):
        out[str(h)] = excursion(close, future.head(h) if future is not None else future, bull=bull)
    return out


def negative_prices(values: Iterable[Any]) -> List[float]:
    bad = []
    for raw in values:
        try:
            px = float(raw)
        except (TypeError, ValueError):
            continue
        if px <= 0:
            bad.append(px)
    return bad


def collect_targets(res: Any) -> List[float]:
    vals: List[float] = []
    for raw in (getattr(res, "targets", None) or {}).values():
        try:
            vals.append(float(raw))
        except (TypeError, ValueError):
            continue
    pack = getattr(res, "fib_pack", None) or {}
    ext = pack.get("extension") or {}
    for bucket in ("linear_target", "log_target"):
        for raw in (ext.get(bucket) or {}).values():
            try:
                vals.append(float(raw))
            except (TypeError, ValueError):
                continue
    return vals


def launch_allowed(res: Any) -> bool:
    """未確認就不准當成已確認突破。"""
    role = str(getattr(res, "structure_role", "") or "")
    match = getattr(res, "state_match", None) or {}
    primary = str(match.get("primary_code") or "")
    if primary in ("PARABOLIC_RUN", "PANIC_CAPITULATION", "LIQUIDITY_FROZEN", "DISPOSITION_RANGE", "INSUFFICIENT_DATA", "EX_RIGHTS_RESET", "POST_BREAK_UNDECIDED"):
        return False
    if primary in ("BOTTOM_ABC_BOUNCE", "CORRECTIVE_ABC") and str(getattr(res, "c_follow", "") or "") != "新推動":
        return False
    if role == "CANDIDATE":
        return False
    if quant_launch_blocked(res):
        return False
    return str(match.get("match_status") or "") == "confirmed"


def quant_launch_blocked(res: Any) -> bool:
    """與 single_verdict 同一個量化降權出口：先讀已掛載的判定，沒有才用 structure_df 現算；都沒有就不擋。"""
    for holder in (getattr(res, "single_verdict", None), getattr(res, "state_match", None)):
        if isinstance(holder, dict) and "quant_launch_blocked" in holder:
            return bool(holder.get("quant_launch_blocked"))
    flag = getattr(res, "quant_launch_blocked", None)
    if isinstance(flag, bool):
        return flag
    frame = getattr(res, "structure_df", None)
    if not isinstance(frame, pd.DataFrame) or len(frame) < 2:
        return False
    try:
        from headless_core import quant_downgrade

        match = getattr(res, "state_match", None) or {}
        direction = match.get("direction") if isinstance(match, dict) else None
        return bool(quant_downgrade(frame, direction=direction, res=res)["quant_launch_blocked"])
    except Exception:
        return False


def fingerprint(res: Any) -> Dict[str, Any]:
    match = getattr(res, "state_match", None) or {}
    levels = getattr(res, "level_contract", None) or {}
    return {
        "mode": getattr(res, "mode", None),
        "primary": match.get("primary_code"),
        "defense": levels.get("defense_level"),
        "invalidation": levels.get("invalidation_level"),
        "nonwave": getattr(res, "nonwave_state", None),
        "role": getattr(res, "structure_role", None),
        "targets": [round(v, 4) for v in collect_targets(res)],
    }


def primary_key(res: Any) -> str:
    match = getattr(res, "state_match", None) or {}
    return f"{getattr(res, 'mode', '')}|{match.get('primary_code') or ''}"


def unexplained_flip(prev_key: str, key: str, prev_close: float, close: float, defense: Optional[float]) -> bool:
    if prev_key == key:
        return False
    if prev_close <= 0:
        return False
    moved = abs(close / prev_close - 1.0) >= 0.02
    broke = defense is not None and defense > 0 and close < float(defense)
    return (not moved) and (not broke)


def shadow_false_positive(side: str, close: float, future_close: Optional[float]) -> Optional[bool]:
    if future_close is None or close <= 0:
        return None
    if side == "bull":
        return future_close < close
    if side == "bear":
        return future_close > close
    return None


def recommend_shadow(stats: Dict[str, Dict[str, Any]]) -> Dict[str, List[str]]:
    keep, drop = [], []
    for code in SHADOW_CODES:
        row = stats.get(code) or {}
        n = int(row.get("n") or 0)
        rate = row.get("false_positive_rate")
        if n >= 8 and rate is not None and float(rate) >= 0.55:
            drop.append(code)
        else:
            keep.append(code)
    return {"keep_shadow": keep, "drop": drop}


def classify_quota(df: pd.DataFrame, *, exception: bool) -> Optional[str]:
    if exception:
        return "exception"
    if df is None or len(df) < 60:
        return None
    close = df["close"].astype(float)
    last = float(close.iloc[-1])
    ma60 = float(close.tail(60).mean())
    ret60 = last / float(close.iloc[-60]) - 1.0
    ret20 = last / float(close.iloc[-20]) - 1.0
    prev20 = float(close.iloc[-20]) / float(close.iloc[-40]) - 1.0
    span20 = float(close.tail(20).max() / max(float(close.tail(20).min()), 1e-9) - 1.0)
    if ret20 * prev20 < 0 and abs(ret20) >= 0.04:
        return "reversal"
    if last > ma60 and ret60 >= 0.08:
        return "bull"
    if last < ma60 and ret60 <= -0.08:
        return "bear"
    if abs(ret60) < 0.06 and span20 < 0.12:
        return "chop"
    return None


def balanced_pick(candidates: Sequence[Dict[str, Any]], per_class: int) -> List[Dict[str, Any]]:
    """每類先取 per_class 筆，並盡量跨年度。"""
    picked: List[Dict[str, Any]] = []
    for name in QUOTA_CLASSES:
        rows = [r for r in candidates if r.get("quota") == name]
        years: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            years.setdefault(str(row.get("as_of"))[:4], []).append(row)
        chosen: List[Dict[str, Any]] = []
        used: Dict[str, int] = {}
        while len(chosen) < per_class and any(years.values()):
            for year in sorted(years):
                bucket = years[year]
                if not bucket or len(chosen) >= per_class:
                    continue
                bucket.sort(key=lambda r: (used.get(str(r.get("symbol")), 0), str(r.get("as_of")), str(r.get("symbol"))))
                row = bucket.pop(0)
                used[str(row.get("symbol"))] = used.get(str(row.get("symbol")), 0) + 1
                chosen.append(row)
        picked.extend(chosen)
    return picked


def row_is_live(row: Dict[str, Any]) -> bool:
    """歷史盲測切片不算上線日。舊列沒有 is_live 時，2026-12 起且非盲測年才視為上線。"""
    if "is_live" in row:
        return bool(row.get("is_live"))
    as_of = "".join(ch for ch in str(row.get("as_of") or "") if ch.isdigit())[:8]
    return bool(row.get("written_before_peek")) and as_of >= "20261201"


def shadow_live_summary(
    snap_path: Path,
    scanner_path: Path,
) -> Dict[str, Any]:
    snaps = load_jsonl(snap_path)
    scans = load_jsonl(scanner_path)
    live_dates = sorted({str(r.get("as_of")) for r in snaps if row_is_live(r)})
    scan_dates = sorted({str(r.get("as_of")) for r in scans if row_is_live(r)})
    shadow_counts: Dict[str, int] = {}
    shadow_codes = set(SHADOW_CODES) if "SHADOW_CODES" in globals() else set()
    for row in snaps:
        hits = list(row.get("shadow_hits") or [])
        if not hits:
            hits = [alt for alt in (row.get("alternatives") or []) if str((alt or {}).get("code") or "") in shadow_codes]
        for hit in hits:
            code = str((hit or {}).get("code") or "")
            if code and (not shadow_codes or code in shadow_codes):
                shadow_counts[code] = shadow_counts.get(code, 0) + 1
    return {
        "live_independent_days_count": len(live_dates),
        "live_dates": live_dates,
        "live_scanner_days_count": len(scan_dates),
        "blind_anti_flap_ratio": None,
        "live_anti_flap_ratio": None if len(live_dates) < 20 else None,
        "shadow_pattern_counts": shadow_counts,
        "shadow_ready": any(n >= 8 for n in shadow_counts.values()),
    }


def load_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def upsert_snapshots(path: Path, incoming: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """同日同代號重跑只留一列。"""
    rows = load_jsonl(path)
    index = {(str(r.get("as_of")), str(r.get("symbol"))): i for i, r in enumerate(rows)}
    for row in incoming:
        key = (str(row.get("as_of")), str(row.get("symbol")))
        if key in index:
            rows[index[key]] = row
        else:
            index[key] = len(rows)
            rows.append(row)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return rows


def score_snapshot(snap: Dict[str, Any], future: pd.DataFrame) -> Dict[str, Any]:
    close = float(snap["close"])
    bull = str(snap.get("direction") or "bull") != "bear"
    engine = horizon_scores(close, future, bull=bull)
    base = snap.get("baseline") or {}
    base_def = float(base.get("defense") or close * (1.0 - BASELINE_DEFENSE_PCT))
    engine_def = snap.get("defense")
    def _hit(level: Optional[float]) -> Optional[bool]:
        if level is None or future is None or future.empty:
            return None
        return bool(float(future["low"].min()) < float(level))
    return {
        "as_of": snap.get("as_of"),
        "symbol": snap.get("symbol"),
        "engine": engine,
        "baseline_defense_hit_20": _hit(base_def),
        "engine_defense_hit_20": _hit(None if engine_def is None else float(engine_def)),
        "horizon_bars": 0 if future is None else int(len(future)),
    }
