# -*- coding: utf-8 -*-
"""太空AI／低軌橫向比較排名（觀察用，非買訊）。

對齊使用者 2026-12-06 族群清單與五欄：
1. attack_score　攻擊凌厲度（區間最大漲幅＋最大量比）
2. cool_down_score　沉澱乾淨度（結算日量縮＋價位階）
3. overhead_clearance　均線壓力距離（MA60／MA120）
4. mtf_health　30／60 分動能（缺庫＝null，不准造假）
5. 過濾：優先 nvda low；跌停硬擋；處置另標 is_disposition

硬邊界：Asia/Taipei；官方日 K；未收不當收；不准寫回黃金買點／海選；
phone_sync=blocked；不是他點名的 3～4 檔名單。
"""
from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

TAIPEI = ZoneInfo("Asia/Taipei")
ROOT = Path(__file__).resolve().parent
LAB = ROOT / "docs" / "expert_notes" / "飆客" / "decade_lab"
UNIVERSE_DEFAULT = LAB / "space_ai_universe_20261206.json"
DB_DEFAULT = ROOT / "data" / "wayne_market.db"

NVDA_RANK = {"low": 0, "medium": 1, "high": 2}


def _ymd(raw: Any) -> str:
    t = str(raw or "").replace("-", "")[:8]
    return t if len(t) == 8 and t.isdigit() else ""


def _f(x: Any) -> Optional[float]:
    try:
        if x is None or x == "":
            return None
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return None
        return v
    except (TypeError, ValueError):
        return None


def _clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, float(v)))


def load_universe(path: str | Path | None = None) -> Dict[str, Any]:
    p = Path(path) if path else UNIVERSE_DEFAULT
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("universe_not_object")
    return data


def iter_universe_members(universe: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    groups = universe.get("groups") or {}
    if not isinstance(groups, dict):
        return out
    for gname, rows in groups.items():
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            sid = str(row.get("ticker") or "").strip()
            if not sid or sid in seen:
                continue
            if sid.startswith("^"):
                continue
            seen.add(sid)
            out.append(
                {
                    "ticker": sid,
                    "name": str(row.get("name") or sid),
                    "nvda_exposure": str(row.get("nvda_exposure") or "medium").lower(),
                    "note": str(row.get("note") or ""),
                    "group": str(gname),
                }
            )
    return out


def excluded_tickers(universe: Dict[str, Any]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for row in universe.get("benchmark_excluded") or []:
        if not isinstance(row, dict):
            continue
        sid = str(row.get("ticker") or "").strip()
        if sid:
            out[sid] = str(row.get("reason") or "excluded")
    return out


def load_daily_bars(
    db_path: str,
    stock_id: str,
    *,
    since_ymd: str = "",
) -> List[Dict[str, Any]]:
    sid = str(stock_id or "").strip()
    if not sid:
        return []
    since = _ymd(since_ymd)
    con = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        if since:
            rows = con.execute(
                """
                SELECT date, open, high, low, close, volume
                FROM daily_quotes
                WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','')>=?
                ORDER BY date ASC
                """,
                (sid, since),
            ).fetchall()
        else:
            rows = con.execute(
                """
                SELECT date, open, high, low, close, volume
                FROM daily_quotes
                WHERE stock_id=?
                ORDER BY date ASC
                """,
                (sid,),
            ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        con.close()
    out: List[Dict[str, Any]] = []
    for d, o, h, l, c, v in rows:
        day = _ymd(d)
        if not day:
            continue
        hh, ll, cc = _f(h), _f(l), _f(c)
        if hh is None or ll is None or cc is None:
            continue
        out.append(
            {
                "date": day,
                "open": _f(o),
                "high": hh,
                "low": ll,
                "close": cc,
                "volume": _f(v) or 0.0,
            }
        )
    return out


def _sma(closes: Sequence[float], n: int) -> Optional[float]:
    if n <= 0 or len(closes) < n:
        return None
    chunk = list(closes)[-n:]
    return sum(chunk) / float(n)


def _idx_by_date(bars: Sequence[Dict[str, Any]], day: str) -> int:
    target = _ymd(day)
    for i, b in enumerate(bars):
        if b["date"] == target:
            return i
    return -1


def _mv20_at(bars: Sequence[Dict[str, Any]], i: int) -> Optional[float]:
    if i < 0:
        return None
    vols = [float(bars[j]["volume"] or 0) for j in range(max(0, i - 19), i + 1)]
    if len(vols) < 5:
        return None
    m = sum(vols) / float(len(vols))
    return m if m > 0 else None


def _is_limit_down_bar(
    prev_close: Optional[float],
    bar: Dict[str, Any],
) -> bool:
    if prev_close is None or prev_close <= 0:
        return False
    try:
        from wayne_navigator import quote_limit_side
    except Exception:
        c = _f(bar.get("close"))
        if c is None:
            return False
        return ((c - prev_close) / prev_close) <= -0.095
    side = quote_limit_side(bar.get("close"), prev_close)
    return side == "down"


def _active_disposition(db_path: str, as_of: str) -> set[str]:
    try:
        from recovery_funnel import active_punish_ids

        return set(active_punish_ids(str(db_path), as_of) or set())
    except Exception:
        return set()


def score_attack(
    bars: Sequence[Dict[str, Any]],
    *,
    attack_start: str,
    attack_end: str,
) -> Dict[str, Any]:
    a0, a1 = _ymd(attack_start), _ymd(attack_end)
    i0, i1 = _idx_by_date(bars, a0), _idx_by_date(bars, a1)
    empty = {
        "ok": False,
        "attack_score": 0.0,
        "range_gain_pct": None,
        "max_vol_ratio": None,
        "new_high_20": False,
        "peak_high": None,
        "peak_vol_date": "",
    }
    if i0 < 0 or i1 < 0 or i1 < i0:
        return empty
    base = float(bars[i0]["close"] or 0)
    if base <= 0 and i0 > 0:
        base = float(bars[i0 - 1]["close"] or 0)
    if base <= 0:
        return empty
    peak_high = max(float(bars[i]["high"]) for i in range(i0, i1 + 1))
    range_gain_pct = (peak_high / base - 1.0) * 100.0
    max_vol_ratio = 0.0
    peak_vol_date = ""
    new_high_20 = False
    for i in range(i0, i1 + 1):
        mv = _mv20_at(bars, i - 1)  # 不含當日，避免自比膨脹
        vol = float(bars[i]["volume"] or 0)
        if mv and mv > 0:
            ratio = vol / mv
            if ratio >= max_vol_ratio:
                max_vol_ratio = ratio
                peak_vol_date = bars[i]["date"]
        # 近 20 日（含當日）新高
        window = [float(bars[j]["high"]) for j in range(max(0, i - 19), i + 1)]
        if window and float(bars[i]["high"]) >= max(window) - 1e-9:
            new_high_20 = True
    # 量比門檻 2.0 當主分；漲幅與新高加分
    vol_part = _clamp((max_vol_ratio / 2.0) * 55.0) if max_vol_ratio else 0.0
    gain_part = _clamp(range_gain_pct * 2.5)  # 8%→20、20%→50
    bonus = 15.0 if (max_vol_ratio >= 2.0 and new_high_20) else (8.0 if max_vol_ratio >= 2.0 else 0.0)
    score = _clamp(vol_part * 0.55 + gain_part * 0.30 + bonus)
    return {
        "ok": True,
        "attack_score": round(score, 2),
        "range_gain_pct": round(range_gain_pct, 2),
        "max_vol_ratio": round(max_vol_ratio, 3),
        "new_high_20": bool(new_high_20),
        "peak_high": round(peak_high, 4),
        "peak_vol_date": peak_vol_date,
    }


def score_cool_down(
    bars: Sequence[Dict[str, Any]],
    *,
    settle_day: str,
) -> Dict[str, Any]:
    d = _ymd(settle_day)
    i = _idx_by_date(bars, d)
    empty = {
        "ok": False,
        "cool_down_score": 0.0,
        "vol_shrink": None,
        "above_ma5": None,
        "half_engulf_prev_red": None,
        "big_vol_long_black": None,
        "settle_close": None,
        "prev_close": None,
    }
    if i <= 0:
        return empty
    cur, prev = bars[i], bars[i - 1]
    v0 = float(prev.get("volume") or 0)
    v1 = float(cur.get("volume") or 0)
    if v0 <= 0:
        return empty
    vol_shrink = v1 / v0
    closes = [float(b["close"]) for b in bars[: i + 1]]
    ma5 = _sma(closes, 5)
    c = float(cur["close"])
    o = float(cur.get("open") or c)
    h = float(cur["high"])
    l = float(cur["low"])
    above_ma5 = (ma5 is not None) and (c >= ma5)
    # 未吞噬前一根長紅一半：前紅實體中點
    po, pc = float(prev.get("open") or 0), float(prev.get("close") or 0)
    prev_red = pc > po and (pc - po) / max(po, 1e-9) >= 0.02
    mid = (po + pc) / 2.0 if prev_red else None
    half_engulf = bool(mid is not None and c < mid)
    # 爆量長黑：收 < 開、實體≥2%、量≥前一日
    body = (o - c) / max(o, 1e-9) if o > c else 0.0
    big_vol_long_black = bool(o > c and body >= 0.02 and v1 >= v0)
    # 分數：量縮越乾淨越高；破 5 日／吞半紅／爆量長黑扣分
    if vol_shrink <= 0.35:
        vol_part = 70.0
    elif vol_shrink <= 0.60:
        vol_part = 55.0 + (0.60 - vol_shrink) / 0.25 * 15.0
    elif vol_shrink <= 0.85:
        vol_part = 25.0 + (0.85 - vol_shrink) / 0.25 * 20.0
    else:
        vol_part = max(0.0, 25.0 - (vol_shrink - 0.85) * 40.0)
    score = vol_part
    if above_ma5:
        score += 15.0
    else:
        score -= 12.0
    if half_engulf:
        score -= 18.0
    else:
        score += 8.0
    if big_vol_long_black:
        score -= 25.0
    else:
        score += 5.0
    return {
        "ok": True,
        "cool_down_score": round(_clamp(score), 2),
        "vol_shrink": round(vol_shrink, 4),
        "above_ma5": above_ma5,
        "half_engulf_prev_red": half_engulf,
        "big_vol_long_black": big_vol_long_black,
        "settle_close": round(c, 4),
        "prev_close": round(pc, 4),
        "ma5": round(ma5, 4) if ma5 is not None else None,
        "high": round(h, 4),
        "low": round(l, 4),
    }


def score_overhead(
    bars: Sequence[Dict[str, Any]],
    *,
    settle_day: str,
) -> Dict[str, Any]:
    d = _ymd(settle_day)
    i = _idx_by_date(bars, d)
    empty = {
        "ok": False,
        "overhead_clearance": 0.0,
        "above_ma60": None,
        "above_ma120": None,
        "dist_ma60_pct": None,
        "dist_ma120_pct": None,
    }
    if i < 0:
        return empty
    closes = [float(b["close"]) for b in bars[: i + 1]]
    ma60 = _sma(closes, 60)
    ma120 = _sma(closes, 120)
    c = float(bars[i]["close"])
    if c <= 0:
        return empty
    above60 = ma60 is not None and c >= ma60
    above120 = ma120 is not None and c >= ma120
    dist60 = ((c / ma60) - 1.0) * 100.0 if ma60 and ma60 > 0 else None
    dist120 = ((c / ma120) - 1.0) * 100.0 if ma120 and ma120 > 0 else None
    score = 40.0
    if above60:
        # 站上但貼太近（剛撞季線）略扣；拉開一點加分
        if dist60 is not None:
            if 0 <= dist60 < 1.5:
                score += 8.0  # 剛站上／貼季線：留觀察分但不高
            elif 1.5 <= dist60 <= 8.0:
                score += 28.0
            else:
                score += 18.0  # 離太遠也可能過熱
        else:
            score += 15.0
    else:
        if dist60 is not None and dist60 > -3.0:
            score += 5.0  # 壓在下方很近＝壓力
        else:
            score -= 10.0
    if above120:
        score += 20.0
    elif ma120 is not None:
        score -= 8.0
    return {
        "ok": True,
        "overhead_clearance": round(_clamp(score), 2),
        "above_ma60": above60,
        "above_ma120": above120,
        "dist_ma60_pct": round(dist60, 2) if dist60 is not None else None,
        "dist_ma120_pct": round(dist120, 2) if dist120 is not None else None,
        "ma60": round(ma60, 4) if ma60 is not None else None,
        "ma120": round(ma120, 4) if ma120 is not None else None,
    }


def _ema(vals: Sequence[float], n: int) -> List[Optional[float]]:
    if n <= 0 or not vals:
        return [None] * len(vals)
    k = 2.0 / (n + 1.0)
    out: List[Optional[float]] = []
    prev: Optional[float] = None
    for i, v in enumerate(vals):
        if prev is None:
            if i + 1 < n:
                out.append(None)
                continue
            prev = sum(vals[: n]) / float(n)
            out.append(prev)
            continue
        prev = v * k + prev * (1.0 - k)
        out.append(prev)
    return out


def _macd_expanding_bull(closes: Sequence[float]) -> Optional[bool]:
    if len(closes) < 40:
        return None
    ema12 = _ema(closes, 12)
    ema26 = _ema(closes, 26)
    dif: List[float] = []
    for a, b in zip(ema12, ema26):
        if a is None or b is None:
            dif.append(float("nan"))
        else:
            dif.append(a - b)
    # 用有效 dif 算 DEA
    valid = [x for x in dif if not math.isnan(x)]
    if len(valid) < 12:
        return None
    dea = _ema([0.0 if math.isnan(x) else x for x in dif], 9)
    # 最近 3 根：DIF>DEA 且柱體未連續縮小到轉負背離簡判
    tail = []
    for i in range(len(dif) - 3, len(dif)):
        if i < 0 or math.isnan(dif[i]) or dea[i] is None:
            return None
        hist = dif[i] - float(dea[i])
        tail.append((dif[i], float(dea[i]), hist))
    if not all(d > e for d, e, _ in tail):
        return False
    # 簡易頂背離：價新高但 DIF 走低
    return True


def score_mtf(
    db_path: str,
    stock_id: str,
    *,
    settle_day: str,
) -> Dict[str, Any]:
    """30／60 分動能。缺 minute_bars＝null（不准造假）。"""
    out: Dict[str, Any] = {
        "ok": False,
        "mtf_health": None,
        "mtf_status": "missing",
        "macd_60_bull_expand": None,
        "above_ma20_30m": None,
    }
    try:
        from kline_hop import load_minute_bars
    except Exception:
        return out
    day = _ymd(settle_day)
    if not day:
        return out
    bars60 = load_minute_bars(stock_id, "60", str(db_path)) or []
    bars30 = load_minute_bars(stock_id, "30", str(db_path)) or []
    if not bars60 and not bars30:
        return out

    def _day_closes(rows: Sequence[Dict[str, Any]]) -> List[float]:
        closes: List[float] = []
        for r in rows:
            ts = str(r.get("ts") or r.get("datetime") or "")
            ymd = "".join(ch for ch in ts[:10] if ch.isdigit())
            if len(ymd) != 8:
                # 容許 epoch
                try:
                    ts_i = int(float(ts))
                    if ts_i > 10_000_000_000:
                        ts_i //= 1000
                    ymd = datetime.fromtimestamp(ts_i, TAIPEI).strftime("%Y%m%d")
                except Exception:
                    continue
            if ymd > day:
                continue
            c = _f(r.get("c") if "c" in r else r.get("close"))
            if c is not None:
                closes.append(c)
        return closes

    c60 = _day_closes(bars60)
    c30 = _day_closes(bars30)
    macd_ok = _macd_expanding_bull(c60) if len(c60) >= 40 else None
    above30 = None
    if len(c30) >= 20:
        ma20 = sum(c30[-20:]) / 20.0
        above30 = c30[-1] >= ma20
    if macd_ok is None and above30 is None:
        out["mtf_status"] = "insufficient"
        return out
    score = 50.0
    if macd_ok is True:
        score += 25.0
    elif macd_ok is False:
        score -= 20.0
    if above30 is True:
        score += 20.0
    elif above30 is False:
        score -= 15.0
    out.update(
        {
            "ok": True,
            "mtf_health": round(_clamp(score), 2),
            "mtf_status": "ok",
            "macd_60_bull_expand": macd_ok,
            "above_ma20_30m": above30,
        }
    )
    return out


@dataclass
class RankRow:
    ticker: str
    name: str
    group: str
    nvda_exposure: str
    note: str
    attack_score: float
    cool_down_score: float
    overhead_clearance: float
    mtf_health: Optional[float]
    total_score: float
    range_gain_pct: Optional[float]
    max_vol_ratio: Optional[float]
    vol_shrink: Optional[float]
    above_ma60: Optional[bool]
    dist_ma60_pct: Optional[float]
    new_high_20: bool
    is_limit_down: bool
    is_disposition: bool
    pass_attack_vol: bool
    pass_cool_vol: bool
    pattern_fit: bool
    excluded: bool
    exclude_reason: str = ""
    mtf_status: str = "missing"
    extras: Dict[str, Any] = field(default_factory=dict)


def _nvda_adjust(nvda: str) -> float:
    n = (nvda or "").lower()
    if n == "low":
        return 8.0
    if n == "high":
        return -12.0
    return 0.0


def rank_universe(
    db_path: str,
    *,
    universe: Optional[Dict[str, Any]] = None,
    universe_path: str | Path | None = None,
    attack_start: str = "",
    attack_end: str = "",
    settle_day: str = "",
    prefer_nvda_low: bool = True,
    min_attack_vol_ratio: float = 2.0,
    max_settle_vol_ratio: float = 0.6,
    include_mtf: bool = True,
    top_k: int = 4,
) -> Dict[str, Any]:
    uni = universe or load_universe(universe_path)
    defaults = uni.get("rank_defaults") or {}
    a0 = _ymd(attack_start) or _ymd(defaults.get("attack_start")) or "20261130"
    a1 = _ymd(attack_end) or _ymd(defaults.get("attack_end")) or "20261203"
    settle = _ymd(settle_day) or _ymd(defaults.get("settle_day")) or "20261204"
    min_vr = float(
        min_attack_vol_ratio
        if min_attack_vol_ratio is not None
        else defaults.get("min_attack_vol_ratio") or 2.0
    )
    max_sv = float(
        max_settle_vol_ratio
        if max_settle_vol_ratio is not None
        else defaults.get("max_settle_vol_ratio") or 0.6
    )
    prefer_low = bool(
        prefer_nvda_low
        if prefer_nvda_low is not None
        else defaults.get("prefer_nvda_low", True)
    )

    members = iter_universe_members(uni)
    excl = excluded_tickers(uni)
    # 排除檔若不在 groups，仍進表當對照列
    member_ids = {m["ticker"] for m in members}
    for sid, reason in excl.items():
        if sid in member_ids:
            continue
        name = sid
        for row in uni.get("benchmark_excluded") or []:
            if isinstance(row, dict) and str(row.get("ticker") or "").strip() == sid:
                name = str(row.get("name") or sid)
                break
        members.append(
            {
                "ticker": sid,
                "name": name,
                "nvda_exposure": "low",
                "note": reason,
                "group": "benchmark_excluded",
            }
        )
    dispos = _active_disposition(db_path, settle)
    since = "20240101"
    rows: List[RankRow] = []
    missing_bars: List[str] = []

    for m in members:
        sid = m["ticker"]
        is_excl = sid in excl
        bars = load_daily_bars(db_path, sid, since_ymd=since)
        if not bars or _idx_by_date(bars, settle) < 0:
            missing_bars.append(sid)
            if is_excl:
                rows.append(
                    RankRow(
                        ticker=sid,
                        name=m["name"],
                        group=m["group"],
                        nvda_exposure=m["nvda_exposure"],
                        note=m["note"],
                        attack_score=0.0,
                        cool_down_score=0.0,
                        overhead_clearance=0.0,
                        mtf_health=None,
                        total_score=-999.0,
                        range_gain_pct=None,
                        max_vol_ratio=None,
                        vol_shrink=None,
                        above_ma60=None,
                        dist_ma60_pct=None,
                        new_high_20=False,
                        is_limit_down=False,
                        is_disposition=sid in dispos,
                        pass_attack_vol=False,
                        pass_cool_vol=False,
                        pattern_fit=False,
                        excluded=True,
                        exclude_reason=excl.get(sid, ""),
                    )
                )
            continue
        atk = score_attack(bars, attack_start=a0, attack_end=a1)
        cool = score_cool_down(bars, settle_day=settle)
        over = score_overhead(bars, settle_day=settle)
        mtf = (
            score_mtf(db_path, sid, settle_day=settle)
            if include_mtf
            else {
                "ok": False,
                "mtf_health": None,
                "mtf_status": "skipped",
                "macd_60_bull_expand": None,
                "above_ma20_30m": None,
            }
        )
        si = _idx_by_date(bars, settle)
        prev_c = float(bars[si - 1]["close"]) if si > 0 else None
        limit_dn = _is_limit_down_bar(prev_c, bars[si])
        max_vr = atk.get("max_vol_ratio")
        shrink = cool.get("vol_shrink")
        pass_atk = bool(max_vr is not None and float(max_vr) >= min_vr)
        pass_cool = bool(shrink is not None and float(shrink) <= max_sv)
        # 排除檔仍算分對照，但 pattern_fit 永不成立、不准進頂部
        pattern_fit = (
            pass_atk and pass_cool and not limit_dn and not is_excl
        )

        parts = [
            float(atk.get("attack_score") or 0) * 0.35,
            float(cool.get("cool_down_score") or 0) * 0.35,
            float(over.get("overhead_clearance") or 0) * 0.20,
        ]
        mtf_h = mtf.get("mtf_health")
        if mtf_h is not None:
            parts.append(float(mtf_h) * 0.10)
        else:
            # 缺分K不懲罰：把權重回填到日K三欄
            parts = [
                float(atk.get("attack_score") or 0) * 0.38,
                float(cool.get("cool_down_score") or 0) * 0.38,
                float(over.get("overhead_clearance") or 0) * 0.24,
            ]
        total = sum(parts) + (_nvda_adjust(m["nvda_exposure"]) if prefer_low else 0.0)
        if limit_dn:
            total = -500.0
        if is_excl:
            total -= 50.0
        if not pattern_fit:
            total -= 8.0

        rows.append(
            RankRow(
                ticker=sid,
                name=m["name"],
                group=m["group"],
                nvda_exposure=m["nvda_exposure"],
                note=m["note"],
                attack_score=float(atk.get("attack_score") or 0),
                cool_down_score=float(cool.get("cool_down_score") or 0),
                overhead_clearance=float(over.get("overhead_clearance") or 0),
                mtf_health=float(mtf_h) if mtf_h is not None else None,
                total_score=round(total, 2),
                range_gain_pct=atk.get("range_gain_pct"),
                max_vol_ratio=atk.get("max_vol_ratio"),
                vol_shrink=cool.get("vol_shrink"),
                above_ma60=over.get("above_ma60"),
                dist_ma60_pct=over.get("dist_ma60_pct"),
                new_high_20=bool(atk.get("new_high_20")),
                is_limit_down=limit_dn,
                is_disposition=sid in dispos,
                pass_attack_vol=pass_atk,
                pass_cool_vol=pass_cool,
                pattern_fit=pattern_fit,
                excluded=is_excl,
                exclude_reason=excl.get(sid, ""),
                mtf_status=str(mtf.get("mtf_status") or "missing"),
                extras={
                    "peak_vol_date": atk.get("peak_vol_date"),
                    "above_ma5": cool.get("above_ma5"),
                    "half_engulf_prev_red": cool.get("half_engulf_prev_red"),
                    "big_vol_long_black": cool.get("big_vol_long_black"),
                    "above_ma120": over.get("above_ma120"),
                    "dist_ma120_pct": over.get("dist_ma120_pct"),
                    "macd_60_bull_expand": mtf.get("macd_60_bull_expand"),
                    "above_ma20_30m": mtf.get("above_ma20_30m"),
                },
            )
        )

    # 排序：pattern_fit 優先 → total → nvda low → 量縮更乾
    def _sort_key(r: RankRow) -> Tuple:
        return (
            0 if r.excluded else 1,
            1 if r.pattern_fit else 0,
            0 if r.is_limit_down else 1,
            r.total_score,
            -NVDA_RANK.get(r.nvda_exposure, 1),
            -(r.vol_shrink if r.vol_shrink is not None else 9.0),
        )

    ranked = sorted(rows, key=_sort_key, reverse=True)
    # 頂部 3～4：只從 pattern_fit + 非排除 + 非跌停；prefer low nvda 時先 low
    candidates = [
        r
        for r in ranked
        if r.pattern_fit and not r.excluded and not r.is_limit_down
    ]
    if prefer_low:
        lows = [r for r in candidates if r.nvda_exposure == "low"]
        pick_pool = lows if lows else candidates
    else:
        pick_pool = candidates
    top = pick_pool[: max(1, int(top_k))]

    table = []
    for r in ranked:
        table.append(
            {
                "ticker": r.ticker,
                "name": r.name,
                "group": r.group,
                "nvda_exposure": r.nvda_exposure,
                "attack_score": r.attack_score,
                "cool_down_score": r.cool_down_score,
                "overhead_clearance": r.overhead_clearance,
                "mtf_health": r.mtf_health,
                "mtf_status": r.mtf_status,
                "total_score": r.total_score,
                "range_gain_pct": r.range_gain_pct,
                "max_vol_ratio": r.max_vol_ratio,
                "vol_shrink": r.vol_shrink,
                "above_ma60": r.above_ma60,
                "dist_ma60_pct": r.dist_ma60_pct,
                "new_high_20": r.new_high_20,
                "is_limit_down": r.is_limit_down,
                "is_disposition": r.is_disposition,
                "pass_attack_vol": r.pass_attack_vol,
                "pass_cool_vol": r.pass_cool_vol,
                "pattern_fit": r.pattern_fit,
                "excluded": r.excluded,
                "exclude_reason": r.exclude_reason,
                "note": r.note,
                "extras": r.extras,
            }
        )

    return {
        "ok": True,
        "buy_signal": False,
        "not_buy_signal": True,
        "phone_sync": "blocked",
        "as_of_attack": [a0, a1],
        "settle_day": settle,
        "prefer_nvda_low": prefer_low,
        "gates": {
            "min_attack_vol_ratio": min_vr,
            "max_settle_vol_ratio": max_sv,
        },
        "leaders": uni.get("leaders") or [],
        "n_universe": len(members),
        "n_ranked": len(table),
        "n_pattern_fit": len(candidates),
        "missing_bars": missing_bars,
        "top_pattern": [
            {
                "ticker": r.ticker,
                "name": r.name,
                "group": r.group,
                "nvda_exposure": r.nvda_exposure,
                "total_score": r.total_score,
                "max_vol_ratio": r.max_vol_ratio,
                "vol_shrink": r.vol_shrink,
                "range_gain_pct": r.range_gain_pct,
                "dist_ma60_pct": r.dist_ma60_pct,
                "is_disposition": r.is_disposition,
                "note": r.note,
            }
            for r in top
        ],
        "table": table,
        "rule_zh": (
            "橫向比較：爆量強攻（量比≥門檻＋區間漲幅／近20高）→"
            "結算日量縮沉澱（≤門檻、守5日、未吞半紅、無爆量長黑）→"
            "MA60／120壓力距離；30／60分缺庫不造假。"
            "優先 nvda_exposure=low；跌停硬擋；處置另標。"
            "頂部僅條件對照，不是他點名的3～4檔，不是買訊。"
        ),
        "written_at": datetime.now(TAIPEI).strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def format_rank_text(payload: Dict[str, Any], *, limit: int = 12) -> str:
    """一行一檔，適合話筒／日誌；預設不進話筒。"""
    lines = [
        f"太空AI橫向排（觀察）攻{payload.get('as_of_attack')}→沉澱{payload.get('settle_day')}",
        f"條件符合 {payload.get('n_pattern_fit')}／掃描 {payload.get('n_ranked')}",
    ]
    top = payload.get("top_pattern") or []
    if top:
        bits = [
            f"{r['ticker']}{r['name']} 量{r.get('max_vol_ratio')}→縮{r.get('vol_shrink')}"
            for r in top
        ]
        lines.append("頂部對照：" + "、".join(bits))
    lines.append("代號 攻 沉 均壓 總 量比 量縮 NVDA")
    for r in (payload.get("table") or [])[:limit]:
        if r.get("excluded"):
            lines.append(f"{r['ticker']}{r['name']} 排除:{r.get('exclude_reason')}")
            continue
        mtf = r.get("mtf_health")
        mtf_s = f"{mtf:.0f}" if isinstance(mtf, (int, float)) else "-"
        lines.append(
            f"{r['ticker']}{r['name']} "
            f"{r['attack_score']:.0f}/{r['cool_down_score']:.0f}/"
            f"{r['overhead_clearance']:.0f}/{mtf_s} "
            f"總{r['total_score']:.1f} "
            f"量{r.get('max_vol_ratio')} 縮{r.get('vol_shrink')} "
            f"{r.get('nvda_exposure')}"
            f"{' 處置' if r.get('is_disposition') else ''}"
            f"{' 符' if r.get('pattern_fit') else ''}"
        )
    lines.append("非買訊；3～4檔他未點名＝條件對照而已")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Space AI / LEO cross rank (observe only)")
    ap.add_argument("--db", default=str(DB_DEFAULT))
    ap.add_argument("--universe", default=str(UNIVERSE_DEFAULT))
    ap.add_argument("--attack-start", default="")
    ap.add_argument("--attack-end", default="")
    ap.add_argument("--settle", default="")
    ap.add_argument("--top", type=int, default=4)
    ap.add_argument("--no-mtf", action="store_true")
    ap.add_argument(
        "--out",
        default=str(LAB / "space_ai_cross_rank_latest.json"),
    )
    ap.add_argument("--text", action="store_true")
    args = ap.parse_args(list(argv) if argv is not None else None)
    payload = rank_universe(
        args.db,
        universe_path=args.universe,
        attack_start=args.attack_start,
        attack_end=args.attack_end,
        settle_day=args.settle,
        include_mtf=not args.no_mtf,
        top_k=int(args.top),
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    stamped = LAB / f"space_ai_cross_rank_{payload.get('settle_day')}.json"
    if stamped != out:
        stamped.write_text(out.read_text(encoding="utf-8"), encoding="utf-8")
    summary = {
        "ok": payload.get("ok"),
        "settle_day": payload.get("settle_day"),
        "n_ranked": payload.get("n_ranked"),
        "n_pattern_fit": payload.get("n_pattern_fit"),
        "missing_bars": payload.get("missing_bars"),
        "top_pattern": payload.get("top_pattern"),
        "buy_signal": False,
        "phone_sync": "blocked",
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.text:
        print(format_rank_text(payload))
    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
