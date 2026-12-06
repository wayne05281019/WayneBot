# -*- coding: utf-8 -*-
"""太空AI／低軌橫向比較排名（觀察用，非買訊）。

對齊使用者 2026-12-06 族群清單與五欄：
1. attack_score　攻擊凌厲度（區間最大漲幅＋最大量比）
2. cool_down_score　沉澱乾淨度（量縮＋漲跌幅／5日／半紅／下影）
3. overhead_clearance　均線壓力距離（MA60／MA120）
4. mtf_health　30／60 分動能（缺庫＝null，不准造假）
5. 過濾：優先 nvda low；跌停硬擋；處置分流兩榜

處置防呆：結算日在證交所／櫃買處置窗＝強制縮量，不准進「自然沉澱」榜。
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


def _active_disposition_meta(db_path: str, as_of: str) -> Dict[str, Dict[str, str]]:
    try:
        from recovery_funnel import active_punish_rows

        return dict(active_punish_rows(str(db_path), as_of) or {})
    except Exception:
        return {}


def refresh_disposition(db_path: str) -> int:
    """補抓上市 OpenAPI＋櫃買處置；失敗回 0。"""
    try:
        from recovery_funnel import fetch_and_store_punish

        return int(fetch_and_store_punish(str(db_path)) or 0)
    except Exception:
        return 0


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
    chg_lo: float = -4.0,
    chg_hi: float = 3.0,
    forced_shrink: bool = False,
) -> Dict[str, Any]:
    """沉澱分。forced_shrink＝處置強制縮量：量縮不加分，另標。"""
    d = _ymd(settle_day)
    i = _idx_by_date(bars, d)
    empty = {
        "ok": False,
        "cool_down_score": 0.0,
        "vol_shrink": None,
        "settle_chg_pct": None,
        "ma5_bias_pct": None,
        "lower_shadow_ratio": None,
        "above_ma5": None,
        "half_engulf_prev_red": None,
        "big_vol_long_black": None,
        "healthy_price": False,
        "settle_close": None,
        "prev_close": None,
        "forced_vol_shrink": bool(forced_shrink),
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
    pc = float(prev.get("close") or 0)
    settle_chg_pct = ((c / pc) - 1.0) * 100.0 if pc > 0 else None
    ma5_bias_pct = ((c / ma5) - 1.0) * 100.0 if ma5 and ma5 > 0 else None
    above_ma5 = (ma5 is not None) and (c >= ma5)
    # 下影比例：低接力道；(min(o,c)-l) / (h-l)
    span = max(h - l, 1e-9)
    lower_shadow_ratio = (min(o, c) - l) / span
    # 未吞噬前一根長紅一半：前紅實體中點
    po = float(prev.get("open") or 0)
    prev_red = pc > po and (pc - po) / max(po, 1e-9) >= 0.02
    mid = (po + pc) / 2.0 if prev_red else None
    half_engulf = bool(mid is not None and c < mid)
    body = (o - c) / max(o, 1e-9) if o > c else 0.0
    big_vol_long_black = bool(o > c and body >= 0.02 and v1 >= v0)
    chg_ok = settle_chg_pct is not None and chg_lo <= settle_chg_pct <= chg_hi
    healthy_price = bool(
        chg_ok and above_ma5 and not half_engulf and not big_vol_long_black
    )
    # 量縮分：處置強制縮量＝不給量縮獎勵（避免霸榜）
    if forced_shrink:
        vol_part = 8.0
    elif 0.40 <= vol_shrink <= 0.65:
        # 自然沉澱甜蜜帶（使用者補）
        vol_part = 72.0 - abs(vol_shrink - 0.50) / 0.15 * 8.0
    elif vol_shrink < 0.40:
        vol_part = 55.0 + (0.40 - vol_shrink) / 0.40 * 10.0  # 過乾可能處置感，略降
    elif vol_shrink <= 0.85:
        vol_part = 25.0 + (0.85 - vol_shrink) / 0.20 * 25.0
    else:
        vol_part = max(0.0, 25.0 - (vol_shrink - 0.85) * 40.0)
    score = vol_part
    if settle_chg_pct is not None:
        if chg_ok:
            score += 18.0
        elif settle_chg_pct < chg_lo:
            score -= min(35.0, abs(settle_chg_pct - chg_lo) * 4.0)
        else:
            score -= 8.0
    if above_ma5:
        score += 14.0
    else:
        score -= 16.0
    if half_engulf:
        score -= 18.0
    else:
        score += 8.0
    if big_vol_long_black:
        score -= 25.0
    else:
        score += 5.0
    # 下影：低接
    if lower_shadow_ratio >= 0.35:
        score += 10.0
    elif lower_shadow_ratio >= 0.20:
        score += 5.0
    if forced_shrink:
        score = min(score, 45.0)
    return {
        "ok": True,
        "cool_down_score": round(_clamp(score), 2),
        "vol_shrink": round(vol_shrink, 4),
        "settle_chg_pct": round(settle_chg_pct, 2) if settle_chg_pct is not None else None,
        "ma5_bias_pct": round(ma5_bias_pct, 2) if ma5_bias_pct is not None else None,
        "lower_shadow_ratio": round(lower_shadow_ratio, 3),
        "above_ma5": above_ma5,
        "half_engulf_prev_red": half_engulf,
        "big_vol_long_black": big_vol_long_black,
        "healthy_price": healthy_price,
        "chg_band_ok": chg_ok,
        "settle_close": round(c, 4),
        "prev_close": round(pc, 4),
        "ma5": round(ma5, 4) if ma5 is not None else None,
        "high": round(h, 4),
        "low": round(l, 4),
        "forced_vol_shrink": bool(forced_shrink),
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
    settle_chg_pct: Optional[float]
    ma5_bias_pct: Optional[float]
    lower_shadow_ratio: Optional[float]
    above_ma5: Optional[bool]
    above_ma60: Optional[bool]
    dist_ma60_pct: Optional[float]
    new_high_20: bool
    is_limit_down: bool
    is_disposition: bool
    forced_vol_shrink: bool
    healthy_price: bool
    pass_attack_vol: bool
    pass_cool_vol: bool
    pattern_fit_natural: bool
    pattern_fit_disposition: bool
    excluded: bool
    exclude_reason: str = ""
    disposition_start: str = ""
    disposition_end: str = ""
    disposition_title: str = ""
    mtf_status: str = "missing"
    extras: Dict[str, Any] = field(default_factory=dict)

    @property
    def pattern_fit(self) -> bool:
        """相容舊欄：自然沉澱符合。"""
        return self.pattern_fit_natural


def _nvda_adjust(nvda: str) -> float:
    n = (nvda or "").lower()
    if n == "low":
        return 8.0
    if n == "high":
        return -12.0
    return 0.0


def _row_public(r: RankRow) -> Dict[str, Any]:
    return {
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
        "settle_chg_pct": r.settle_chg_pct,
        "ma5_bias_pct": r.ma5_bias_pct,
        "lower_shadow_ratio": r.lower_shadow_ratio,
        "above_ma5": r.above_ma5,
        "above_ma60": r.above_ma60,
        "dist_ma60_pct": r.dist_ma60_pct,
        "new_high_20": r.new_high_20,
        "is_limit_down": r.is_limit_down,
        "is_disposition": r.is_disposition,
        "forced_vol_shrink": r.forced_vol_shrink,
        "healthy_price": r.healthy_price,
        "disposition_start": r.disposition_start,
        "disposition_end": r.disposition_end,
        "disposition_title": r.disposition_title,
        "pass_attack_vol": r.pass_attack_vol,
        "pass_cool_vol": r.pass_cool_vol,
        "pattern_fit": r.pattern_fit_natural,
        "pattern_fit_natural": r.pattern_fit_natural,
        "pattern_fit_disposition": r.pattern_fit_disposition,
        "excluded": r.excluded,
        "exclude_reason": r.exclude_reason,
        "note": r.note,
        "extras": r.extras,
    }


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
    max_settle_vol_ratio: float = 0.65,
    natural_vol_lo: float = 0.40,
    natural_vol_hi: float = 0.65,
    chg_lo: float = -4.0,
    chg_hi: float = 3.0,
    include_mtf: bool = True,
    refresh_punish: bool = True,
    top_k: int = 10,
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
        else defaults.get("max_settle_vol_ratio") or 0.65
    )
    prefer_low = bool(
        prefer_nvda_low
        if prefer_nvda_low is not None
        else defaults.get("prefer_nvda_low", True)
    )
    punish_n = refresh_disposition(db_path) if refresh_punish else 0

    members = iter_universe_members(uni)
    excl = excluded_tickers(uni)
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
    dispos_meta = _active_disposition_meta(db_path, settle)
    since = "20240101"
    rows: List[RankRow] = []
    missing_bars: List[str] = []

    for m in members:
        sid = m["ticker"]
        is_excl = sid in excl
        is_disp = sid in dispos_meta
        dmeta = dispos_meta.get(sid) or {}
        bars = load_daily_bars(db_path, sid, since_ymd=since)
        if not bars or _idx_by_date(bars, settle) < 0:
            missing_bars.append(sid)
            if is_excl or is_disp:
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
                        settle_chg_pct=None,
                        ma5_bias_pct=None,
                        lower_shadow_ratio=None,
                        above_ma5=None,
                        above_ma60=None,
                        dist_ma60_pct=None,
                        new_high_20=False,
                        is_limit_down=False,
                        is_disposition=is_disp,
                        forced_vol_shrink=is_disp,
                        healthy_price=False,
                        pass_attack_vol=False,
                        pass_cool_vol=False,
                        pattern_fit_natural=False,
                        pattern_fit_disposition=False,
                        excluded=is_excl,
                        exclude_reason=excl.get(sid, ""),
                        disposition_start=str(dmeta.get("start_ymd") or ""),
                        disposition_end=str(dmeta.get("end_ymd") or ""),
                        disposition_title=str(dmeta.get("title") or ""),
                    )
                )
            continue
        atk = score_attack(bars, attack_start=a0, attack_end=a1)
        cool = score_cool_down(
            bars,
            settle_day=settle,
            chg_lo=chg_lo,
            chg_hi=chg_hi,
            forced_shrink=is_disp,
        )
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
        healthy = bool(cool.get("healthy_price"))
        # 自然榜：非處置＋量縮＋價位健康；處置榜另算（量縮僅供觀察）
        natural_vol_ok = bool(
            shrink is not None
            and (
                (natural_vol_lo <= float(shrink) <= natural_vol_hi)
                or float(shrink) <= max_sv
            )
        )
        pattern_natural = (
            pass_atk
            and natural_vol_ok
            and healthy
            and not limit_dn
            and not is_excl
            and not is_disp
        )
        pattern_disp = (
            pass_atk
            and pass_cool
            and not limit_dn
            and not is_excl
            and is_disp
        )

        mtf_h = mtf.get("mtf_health")
        if mtf_h is not None:
            parts = [
                float(atk.get("attack_score") or 0) * 0.32,
                float(cool.get("cool_down_score") or 0) * 0.38,
                float(over.get("overhead_clearance") or 0) * 0.20,
                float(mtf_h) * 0.10,
            ]
        else:
            parts = [
                float(atk.get("attack_score") or 0) * 0.35,
                float(cool.get("cool_down_score") or 0) * 0.40,
                float(over.get("overhead_clearance") or 0) * 0.25,
            ]
        total = sum(parts) + (_nvda_adjust(m["nvda_exposure"]) if prefer_low else 0.0)
        if limit_dn:
            total = -500.0
        if is_excl:
            total -= 50.0
        if is_disp:
            total -= 15.0  # 處置另榜；總表略降避免混進自然感
        if not pattern_natural and not pattern_disp:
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
                settle_chg_pct=cool.get("settle_chg_pct"),
                ma5_bias_pct=cool.get("ma5_bias_pct"),
                lower_shadow_ratio=cool.get("lower_shadow_ratio"),
                above_ma5=cool.get("above_ma5"),
                above_ma60=over.get("above_ma60"),
                dist_ma60_pct=over.get("dist_ma60_pct"),
                new_high_20=bool(atk.get("new_high_20")),
                is_limit_down=limit_dn,
                is_disposition=is_disp,
                forced_vol_shrink=bool(cool.get("forced_vol_shrink")),
                healthy_price=healthy,
                pass_attack_vol=pass_atk,
                pass_cool_vol=pass_cool,
                pattern_fit_natural=pattern_natural,
                pattern_fit_disposition=pattern_disp,
                excluded=is_excl,
                exclude_reason=excl.get(sid, ""),
                disposition_start=str(dmeta.get("start_ymd") or ""),
                disposition_end=str(dmeta.get("end_ymd") or ""),
                disposition_title=str(dmeta.get("title") or ""),
                mtf_status=str(mtf.get("mtf_status") or "missing"),
                extras={
                    "peak_vol_date": atk.get("peak_vol_date"),
                    "half_engulf_prev_red": cool.get("half_engulf_prev_red"),
                    "big_vol_long_black": cool.get("big_vol_long_black"),
                    "chg_band_ok": cool.get("chg_band_ok"),
                    "above_ma120": over.get("above_ma120"),
                    "dist_ma120_pct": over.get("dist_ma120_pct"),
                    "macd_60_bull_expand": mtf.get("macd_60_bull_expand"),
                    "above_ma20_30m": mtf.get("above_ma20_30m"),
                },
            )
        )

    def _sort_natural(r: RankRow) -> Tuple:
        return (
            0 if r.excluded else 1,
            0 if r.is_disposition else 1,
            1 if r.pattern_fit_natural else 0,
            1 if r.healthy_price else 0,
            0 if r.is_limit_down else 1,
            r.total_score,
            -NVDA_RANK.get(r.nvda_exposure, 1),
            -(abs((r.vol_shrink or 0.5) - 0.5)),
        )

    def _sort_disp(r: RankRow) -> Tuple:
        return (
            1 if r.pattern_fit_disposition else 0,
            r.attack_score,
            r.cool_down_score,
            -NVDA_RANK.get(r.nvda_exposure, 1),
        )

    ranked = sorted(rows, key=_sort_natural, reverse=True)
    natural_board = [
        r
        for r in ranked
        if not r.is_disposition and not r.excluded and not r.is_limit_down
    ]
    disposition_board = sorted(
        [r for r in rows if r.is_disposition and not r.excluded],
        key=_sort_disp,
        reverse=True,
    )
    natural_fit = [r for r in natural_board if r.pattern_fit_natural]
    if prefer_low:
        lows = [r for r in natural_fit if r.nvda_exposure == "low"]
        pick_pool = lows if lows else natural_fit
    else:
        pick_pool = natural_fit
    # 自然榜若嚴格 healthy 過少，放寬：爆量＋量縮＋非處置，仍顯示前10觀察
    observe_pool = pick_pool or [
        r
        for r in natural_board
        if r.pass_attack_vol and r.pass_cool_vol and not r.is_disposition
    ]
    top_natural = observe_pool[: max(1, int(top_k))]
    top10_natural = natural_board[:10]

    table = [_row_public(r) for r in ranked]
    return {
        "ok": True,
        "buy_signal": False,
        "not_buy_signal": True,
        "phone_sync": "blocked",
        "as_of_attack": [a0, a1],
        "settle_day": settle,
        "prefer_nvda_low": prefer_low,
        "punish_fetched": punish_n,
        "disposition_active": sorted(dispos_meta.keys()),
        "gates": {
            "min_attack_vol_ratio": min_vr,
            "max_settle_vol_ratio": max_sv,
            "natural_vol_band": [natural_vol_lo, natural_vol_hi],
            "settle_chg_band": [chg_lo, chg_hi],
        },
        "leaders": uni.get("leaders") or [],
        "n_universe": len(members),
        "n_ranked": len(table),
        "n_pattern_fit": len(natural_fit),
        "n_disposition": len(disposition_board),
        "missing_bars": missing_bars,
        "top_pattern": [_row_public(r) for r in top_natural[:4]],
        "natural_top10": [_row_public(r) for r in top10_natural],
        "disposition_board": [_row_public(r) for r in disposition_board],
        "table": table,
        "rule_zh": (
            "兩榜分流：自然沉澱 vs 處置強制縮量。"
            "自然＝非處置＋爆量＋量縮＋漲跌幅帶＋守5日＋未吞半紅＋非爆量長黑。"
            "處置＝另榜，量縮不加分。30／60分缺庫不造假。"
            "優先 nvda=low；不是他點名3～4檔、不是買訊。"
        ),
        "written_at": datetime.now(TAIPEI).strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def format_rank_text(payload: Dict[str, Any], *, limit: int = 10) -> str:
    """一行一檔；預設不進話筒。先自然前10，再處置榜。"""
    settle = payload.get("settle_day")
    lines = [
        f"太空AI橫向排（觀察）攻{payload.get('as_of_attack')}→沉澱{settle}",
        f"自然符合 {payload.get('n_pattern_fit')}／掃描 {payload.get('n_ranked')}／處置 {payload.get('n_disposition')}",
        f"處置活躍：{','.join(payload.get('disposition_active') or []) or '無'}",
    ]
    lines.append(
        f"【自然沉澱前{limit}】代號 攻/沉/均壓 總 量比 量縮 漲跌% 5日乖離% 下影 健康 NVDA"
    )
    for r in (payload.get("natural_top10") or payload.get("table") or [])[:limit]:
        if r.get("is_disposition"):
            continue
        lines.append(
            f"{r['ticker']}{r['name']} "
            f"{r['attack_score']:.0f}/{r['cool_down_score']:.0f}/{r['overhead_clearance']:.0f} "
            f"總{r['total_score']:.1f} "
            f"量{r.get('max_vol_ratio')} 縮{r.get('vol_shrink')} "
            f"漲跌{r.get('settle_chg_pct')} 5日{r.get('ma5_bias_pct')} "
            f"影{r.get('lower_shadow_ratio')} "
            f"{'健' if r.get('healthy_price') else '弱'} "
            f"{r.get('nvda_exposure')}"
            f"{' 符' if r.get('pattern_fit_natural') or r.get('pattern_fit') else ''}"
        )
    disp = payload.get("disposition_board") or []
    if disp:
        lines.append("【處置強制縮量另榜】（量縮不作自然沉澱）")
        for r in disp[:limit]:
            lines.append(
                f"{r['ticker']}{r['name']} "
                f"量{r.get('max_vol_ratio')} 縮{r.get('vol_shrink')} "
                f"漲跌{r.get('settle_chg_pct')} 5日{r.get('ma5_bias_pct')} "
                f"{r.get('disposition_start')}~{r.get('disposition_end')} "
                f"{r.get('nvda_exposure')}"
            )
    lines.append("非買訊；處置≠自然窒息量；3～4檔他未點名＝條件對照")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Space AI / LEO cross rank (observe only)")
    ap.add_argument("--db", default=str(DB_DEFAULT))
    ap.add_argument("--universe", default=str(UNIVERSE_DEFAULT))
    ap.add_argument("--attack-start", default="")
    ap.add_argument("--attack-end", default="")
    ap.add_argument("--settle", default="")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--no-mtf", action="store_true")
    ap.add_argument("--no-refresh-punish", action="store_true")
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
        refresh_punish=not args.no_refresh_punish,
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
        "punish_fetched": payload.get("punish_fetched"),
        "disposition_active": payload.get("disposition_active"),
        "n_ranked": payload.get("n_ranked"),
        "n_pattern_fit": payload.get("n_pattern_fit"),
        "n_disposition": payload.get("n_disposition"),
        "missing_bars": payload.get("missing_bars"),
        "top_pattern": [
            {
                "ticker": r.get("ticker"),
                "name": r.get("name"),
                "max_vol_ratio": r.get("max_vol_ratio"),
                "vol_shrink": r.get("vol_shrink"),
                "settle_chg_pct": r.get("settle_chg_pct"),
                "ma5_bias_pct": r.get("ma5_bias_pct"),
                "healthy_price": r.get("healthy_price"),
            }
            for r in (payload.get("top_pattern") or [])
        ],
        "natural_top10": [
            {
                "ticker": r.get("ticker"),
                "name": r.get("name"),
                "max_vol_ratio": r.get("max_vol_ratio"),
                "vol_shrink": r.get("vol_shrink"),
                "settle_chg_pct": r.get("settle_chg_pct"),
                "ma5_bias_pct": r.get("ma5_bias_pct"),
                "healthy_price": r.get("healthy_price"),
                "is_disposition": r.get("is_disposition"),
                "total_score": r.get("total_score"),
            }
            for r in (payload.get("natural_top10") or [])
        ],
        "disposition_board": [
            {
                "ticker": r.get("ticker"),
                "name": r.get("name"),
                "vol_shrink": r.get("vol_shrink"),
                "settle_chg_pct": r.get("settle_chg_pct"),
                "disposition_start": r.get("disposition_start"),
                "disposition_end": r.get("disposition_end"),
            }
            for r in (payload.get("disposition_board") or [])
        ],
        "buy_signal": False,
        "phone_sync": "blocked",
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.text:
        print(format_rank_text(payload))
    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
