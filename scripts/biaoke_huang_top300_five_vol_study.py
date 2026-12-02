#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""市值前300 × 一年：飆大五件 × 黃培碩 THRUST-EXTEND／量優先 靜默對質。

硬邊界：
- Asia/Taipei；官方日 K／量；未收不當收
- phone_sync blocked；非買訊；不准改 leave_zero／黃金買點
- 個股不准發明 5／9（波浪件只做大盤／台積錨對照；個股用碎形線＝撐壓樞軸）
- 禁稱「一年級」→近一年前巨量級距

五件代理（個股）：
  1) 量價結構＝近一年前巨量 × 低／高位 × 沉澱（biaoke 三原則）
  2) 形態＝近窗雙底／頸線回測（無浪號）
  3) 關鍵K＝爆量日實體／影線結構
  4) 碎形線＝左右2根樞軸高低（撐壓，不當浪號）
  5) 波浪＝僅 TWII／2330 骨架對照；個股 wave_stock=blocked

黃培碩叠加：
  - ONLY_CHOP／震盪高機率日若隔日 TWII 或個股 ≥+0.8% → miss_need_thrust_extend_parallel
  - 台積量價骨架：個股 RS 對 2330／TWII
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from scripts.biaoke_bottom_vol_observe_screen import (
    YEAR_LOOKBACK,
    load_bars,
    year_grade_floor,
)
from scripts.biaoke_leader_vol_tracks import (
    HIGH_ZONE_PCT,
    LOW_ZONE_PCT,
    classify_phase,
)
from scripts.biaoke_vol_position_return_backtest import position_zone

TAIPEI = ZoneInfo("Asia/Taipei")
ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "docs" / "expert_notes" / "飆客" / "decade_lab"
DB_DEFAULT = ROOT / "data" / "wayne_market.db"
TWSE_COMPANY = "https://openapi.twse.com.tw/v1/opendata/t187ap03_L"
TPEX_COMPANY = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O"
THRUST_PCT = 0.8
FWD = (1, 3, 5, 10)


def _now() -> str:
    return datetime.now(TAIPEI).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _ymd(raw: Any) -> str:
    t = str(raw or "").replace("-", "")[:8]
    return t if len(t) == 8 and t.isdigit() else ""


def _num(x: Any) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def _is_etf(sid: str) -> bool:
    s = str(sid)
    if len(s) == 4 and s.startswith("00"):
        return True
    return s.startswith(("006", "007", "008", "009", "004"))


def _par_tw(raw: str) -> float:
    s = str(raw or "")
    if "壹元" in s or "一元" in s or "1元" in s or "1.0000" in s:
        return 1.0
    return 10.0


def _http_json(url: str, timeout: int = 60) -> list:
    req = urllib.request.Request(url, headers={"User-Agent": "WayneBot-lab/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_mcap_rows() -> List[Dict[str, Any]]:
    """上市＋上櫃：實收資本／面額 × 最新收 ≈ 市值。"""
    out: List[Dict[str, Any]] = []
    # TWSE
    for row in _http_json(TWSE_COMPANY):
        sid = str(row.get("公司代號") or "").strip()
        if not sid or _is_etf(sid) or len(sid) != 4 or not sid.isdigit():
            continue
        paid = _num(row.get("實收資本額"))
        par = _par_tw(str(row.get("普通股每股面額") or ""))
        if paid <= 0 or par <= 0:
            continue
        out.append(
            {
                "stock_id": sid,
                "name": str(row.get("公司簡稱") or sid).strip(),
                "market": "TW",
                "shares": paid / par,
                "source": "twse_paid_in",
            }
        )
    # TPEx
    for row in _http_json(TPEX_COMPANY):
        sid = str(row.get("SecuritiesCompanyCode") or row.get("Symbol") or "").strip()
        if not sid or _is_etf(sid) or len(sid) != 4 or not sid.isdigit():
            continue
        paid = _num(row.get("Paidin.Capital.NTDollars"))
        shares_direct = _num(row.get("IssueShares"))
        par = _par_tw(str(row.get("ParValueOfCommonStock") or ""))
        shares = shares_direct if shares_direct > 0 else (paid / par if paid > 0 and par > 0 else 0.0)
        if shares <= 0:
            continue
        out.append(
            {
                "stock_id": sid,
                "name": str(row.get("CompanyAbbreviation") or sid).strip(),
                "market": "TWO",
                "shares": shares,
                "source": "tpex_paid_in",
            }
        )
    return out


def latest_asof_and_closes(
    con: sqlite3.Connection,
) -> Tuple[str, Dict[str, Tuple[float, str, str]]]:
    """回傳 (as_of, stock_id -> (close, market, name))."""
    as_of = con.execute(
        """
        SELECT date FROM daily_quotes
        GROUP BY date HAVING COUNT(*) >= 1500
        ORDER BY date DESC LIMIT 1
        """
    ).fetchone()
    if not as_of:
        return "", {}
    day = _ymd(as_of[0])
    rows = con.execute(
        """
        SELECT stock_id, close, market, stock_name FROM daily_quotes
        WHERE date=? AND close>0
        """,
        (day,),
    ).fetchall()
    out: Dict[str, Tuple[float, str, str]] = {}
    for sid, close, market, name in rows:
        s = str(sid)
        if _is_etf(s):
            continue
        out[s] = (_num(close), str(market or ""), str(name or "").strip())
    return day, out


def build_top300(con: sqlite3.Connection, *, n: int = 300) -> Dict[str, Any]:
    caps = fetch_mcap_rows()
    as_of, closes_raw = latest_asof_and_closes(con)
    scored: List[Dict[str, Any]] = []
    for row in caps:
        sid = row["stock_id"]
        if sid not in closes_raw:
            continue
        close, market, name = closes_raw[sid]
        mcap = row["shares"] * close
        if mcap <= 0:
            continue
        scored.append(
            {
                "stock_id": sid,
                "name": name or row["name"],
                "market": market or row["market"],
                "approx_mcap": mcap,
                "close": close,
                "shares": row["shares"],
                "cap_source": row["source"],
            }
        )
    scored.sort(key=lambda x: -x["approx_mcap"])
    top = scored[: int(n)]

    # 興櫃：無穩定股本 API → 用近20日均成交金額補進「觀察池」但不擠掉真市值前300席；另記 em_pool
    em_rows = con.execute(
        """
        SELECT stock_id, stock_name,
               AVG(CASE WHEN turnover_k>0 THEN turnover_k ELSE volume*close END) AS avg_tov
        FROM emerging_quotes
        WHERE date >= (
          SELECT date FROM emerging_quotes GROUP BY date
          ORDER BY date DESC LIMIT 1 OFFSET 40
        )
        GROUP BY stock_id
        HAVING COUNT(*) >= 20 AND avg_tov > 0
        ORDER BY avg_tov DESC
        LIMIT 50
        """
    ).fetchall()
    em_pool = [
        {
            "stock_id": str(sid),
            "name": str(nm or sid),
            "market": "EM",
            "avg_turnover_k": float(avg),
            "cap_source": "emerging_turnover_proxy_not_mcap",
        }
        for sid, nm, avg in em_rows
        if str(sid).isdigit() and len(str(sid)) == 4 and not _is_etf(str(sid))
    ]
    return {
        "as_of": as_of,
        "n": len(top),
        "rows": top,
        "emerging_observe_pool": em_pool,
        "note_zh": "前300＝上市櫃實收資本×收盤近似市值；興櫃另列成交額代理觀察池（不准假裝市值）",
    }


def fractal_pivots(
    highs: Sequence[float], lows: Sequence[float], *, left: int = 2
) -> Dict[str, List[int]]:
    """碎形線代理：左右 left 根更高／更低。"""
    n = len(highs)
    hi_i: List[int] = []
    lo_i: List[int] = []
    for i in range(left, n - left):
        h = highs[i]
        l = lows[i]
        if h <= 0 or l <= 0:
            continue
        if all(h >= highs[i - j] and h >= highs[i + j] for j in range(1, left + 1)):
            hi_i.append(i)
        if all(l <= lows[i - j] and l <= lows[i + j] for j in range(1, left + 1)):
            lo_i.append(i)
    return {"fractal_hi": hi_i, "fractal_lo": lo_i}


def morph_double_bottom(bars: Sequence[Dict[str, float]], *, win: int = 40) -> bool:
    """形態代理：近窗兩次低點接近（±2%）且中間有反彈。不准標浪號。"""
    if len(bars) < win:
        return False
    sub = list(bars[-win:])
    lows = [(i, b["low"]) for i, b in enumerate(sub) if b["low"] > 0]
    if len(lows) < 8:
        return False
    lows_sorted = sorted(lows, key=lambda t: t[1])
    a = lows_sorted[0]
    # 第二低需隔開 ≥5 根
    b = None
    for cand in lows_sorted[1:]:
        if abs(cand[0] - a[0]) >= 5:
            b = cand
            break
    if b is None:
        return False
    lo1, lo2 = a[1], b[1]
    if lo1 <= 0:
        return False
    if abs(lo2 - lo1) / lo1 > 0.02:
        return False
    mid_lo = min(a[0], b[0])
    mid_hi = max(a[0], b[0])
    mid_max = max(sub[i]["high"] for i in range(mid_lo, mid_hi + 1))
    return mid_max >= lo1 * 1.03


def key_k_on_explode(bars: Sequence[Dict[str, float]], i: int, floor: float) -> Optional[str]:
    """關鍵K代理：近一年前巨量日的 K 形。"""
    if i < 0 or i >= len(bars) or floor <= 0:
        return None
    b = bars[i]
    if b["volume"] < floor:
        return None
    o, h, l, c = b["open"], b["high"], b["low"], b["close"]
    if min(o, h, l, c) <= 0:
        return None
    body = abs(c - o)
    rng = h - l
    if rng <= 0:
        return None
    upper = h - max(o, c)
    lower = min(o, c) - l
    if c > o and body / rng >= 0.6:
        return "explode_long_red"
    if c < o and body / rng >= 0.6:
        return "explode_long_black"
    if lower >= body * 1.2 and upper <= body * 0.5:
        return "explode_hammerish"
    if upper >= body * 1.2 and lower <= body * 0.5:
        return "explode_shooting"
    return "explode_other"


def fwd_ret(bars: Sequence[Dict[str, float]], i: int, h: int) -> Optional[float]:
    if i < 0 or i + h >= len(bars):
        return None
    c0, c1 = bars[i]["close"], bars[i + h]["close"]
    if c0 <= 0 or c1 <= 0:
        return None
    return (c1 / c0 - 1.0) * 100.0


def stitch_listed_with_emerging(
    con: sqlite3.Connection, sid: str, listed: Sequence[Dict[str, float]]
) -> Tuple[List[Dict[str, float]], Dict[str, Any]]:
    """新上市柱短：興櫃官方史接到上市（日期不重疊）。不准造假柱。"""
    rows = con.execute(
        """
        SELECT date, open, high, low, close, volume, turnover_k
        FROM emerging_quotes WHERE stock_id=?
        ORDER BY date
        """,
        (sid,),
    ).fetchall()
    em: List[Dict[str, float]] = []
    for d, o, h, l, c, v, t in rows:
        day = _ymd(d)
        if not day or _num(c) <= 0:
            continue
        em.append(
            {
                "date": day,
                "open": _num(o),
                "high": _num(h),
                "low": _num(l),
                "close": _num(c),
                "volume": _num(v),
                "turnover_k": _num(t),
            }
        )
    if not em:
        return list(listed), {"stitched": False, "em_n": 0, "listed_n": len(listed)}
    listed_days = {b["date"] for b in listed}
    first_listed = min(listed_days) if listed_days else "99999999"
    prefix = [b for b in em if b["date"] < first_listed and b["date"] not in listed_days]
    out = prefix + list(listed)
    return out, {
        "stitched": bool(prefix),
        "em_n": len(em),
        "prefix_n": len(prefix),
        "listed_n": len(listed),
        "joined_n": len(out),
    }


def scan_stock(
    bars: Sequence[Dict[str, float]],
    *,
    dedup: int = 5,
    scan_lookback: Optional[int] = None,
) -> Dict[str, Any]:
    """全可用史／指定窗事件掃：滾動近一年前巨量 × 五件代理 × 黃 TE。

    floor 在每個候選日用「當日往前 YEAR_LOOKBACK」重算，不准只用末端一年門檻去掃更早柱。
    """
    if len(bars) < 130:
        return {"ok": False, "reason": "short"}
    # 末端一年門檻只當現況診斷；事件掃用滾動窗
    year = bars[-YEAR_LOOKBACK:] if len(bars) >= YEAR_LOOKBACK else bars
    floor_now, ymax_now = year_grade_floor([b["volume"] for b in year])
    if floor_now <= 0 and len(bars) < YEAR_LOOKBACK:
        return {"ok": False, "reason": "no_vol_floor"}

    events: List[Dict[str, Any]] = []
    # 掃滿可用史（或指定 lookback）；留 10 日前瞻
    if scan_lookback is None or int(scan_lookback) <= 0:
        start = 60
    else:
        start = max(60, len(bars) - int(scan_lookback))
    end = len(bars) - 10
    last_emit = -10**9
    dedup_gap = max(1, int(dedup))
    for i in range(start, end):
        # 滾動近一年前巨量門檻
        y0 = max(0, i - YEAR_LOOKBACK + 1)
        floor, ymax = year_grade_floor([b["volume"] for b in bars[y0 : i + 1]])
        if floor <= 0:
            continue
        if bars[i]["volume"] < floor:
            continue
        if i - last_emit < dedup_gap:
            continue
        win60 = bars[max(0, i - 59) : i + 1]
        win120 = bars[max(0, i - 119) : i + 1]
        low60 = min(b["low"] for b in win60 if b["low"] > 0)
        high120 = max(b["high"] for b in win120 if b["high"] > 0)
        c = bars[i]["close"]
        if low60 <= 0 or high120 <= 0 or c <= 0:
            continue
        dist_lo = (c - low60) / low60 * 100.0
        dist_hi = (high120 - c) / high120 * 100.0
        zone = position_zone(dist_lo, dist_hi)
        keyk = key_k_on_explode(bars, i, floor)
        # 沉澱（寬）：爆後 5–10 日量 < 爆量×0.65
        sediment_ok = False
        for j in range(i + 5, min(i + 11, len(bars))):
            if bars[j]["volume"] < bars[i]["volume"] * 0.65:
                sediment_ok = True
                break
        # 沉澱（嚴）：爆後 5–10 日量 < 近20日量中位×0.85（對照組才站得住）
        prior = [b["volume"] for b in bars[max(0, i - 20) : i] if b["volume"] > 0]
        med20 = statistics.median(prior) if len(prior) >= 10 else None
        sediment_strict = False
        if med20 and med20 > 0:
            for j in range(i + 5, min(i + 11, len(bars))):
                if bars[j]["volume"] < med20 * 0.85:
                    sediment_strict = True
                    break
        # 黃：隔日 thrust
        r1 = fwd_ret(bars, i, 1)
        thrust = r1 is not None and r1 >= THRUST_PCT
        # ONLY_CHOP 型 miss：低／中位爆量後若只寫震盪會 miss 連推
        miss_te = bool(thrust and zone in ("low", "mid"))
        piv = fractal_pivots(
            [b["high"] for b in bars[max(0, i - 20) : i + 6]],
            [b["low"] for b in bars[max(0, i - 20) : i + 6]],
            left=2,
        )
        five_stack = {
            "vol": True,
            "morph": morph_double_bottom(bars[: i + 1], win=40),
            "keyk": keyk is not None,
            "fractal": bool(piv["fractal_hi"] or piv["fractal_lo"]),
            "wave_stock": False,  # 個股波浪件封鎖
        }
        stack_n = sum(1 for k, v in five_stack.items() if k != "wave_stock" and v)
        events.append(
            {
                "date": bars[i]["date"],
                "zone": zone,
                "keyk": keyk,
                "sediment_5_10": sediment_ok,
                "sediment_strict": sediment_strict,
                "fwd": {f"h{h}": fwd_ret(bars, i, h) for h in FWD},
                "thrust_next": thrust,
                "miss_need_thrust_extend_parallel": miss_te,
                "five_stack_n": stack_n,
                "five_stack": five_stack,
            }
        )
        last_emit = i

    # 現況相
    phase, flags, metrics = classify_phase(bars)
    return {
        "ok": True,
        "n_events": len(events),
        "phase_now": phase,
        "flags_now": flags,
        "floor": floor_now,
        "ymax": ymax_now,
        "morph_now": morph_double_bottom(bars, win=40),
        "events": events,
        "dedup": dedup_gap,
        "scan_start_i": start,
        "bars_n": len(bars),
    }


def _summarize_fwd(rows: List[Dict[str, Any]], key: str = "h5") -> Dict[str, Any]:
    xs = []
    for r in rows:
        v = (r.get("fwd") or {}).get(key)
        if v is not None:
            xs.append(float(v))
    if not xs:
        return {"n": 0}
    xs.sort()
    return {
        "n": len(xs),
        "med": round(statistics.median(xs), 3),
        "mean": round(statistics.mean(xs), 3),
        "p25": round(xs[len(xs) // 4], 3),
        "p75": round(xs[(3 * len(xs)) // 4], 3),
    }


def _hit_rate(rows: List[Dict[str, Any]], key: str = "h5") -> Optional[float]:
    xs = [(r.get("fwd") or {}).get(key) for r in rows]
    xs = [float(v) for v in xs if v is not None]
    if not xs:
        return None
    return round(sum(1 for v in xs if v > 0) / len(xs), 4)


def _band_of_rank(rank: int) -> str:
    if rank <= 100:
        return "r1_100"
    if rank <= 300:
        return "r101_300"
    if rank <= 500:
        return "r301_500"
    return "r501_plus"


def _stock_zone_stat(events: List[Dict[str, Any]], zone: str) -> Dict[str, Any]:
    sub = [e for e in events if e.get("zone") == zone]
    sm = _summarize_fwd(sub)
    return {
        "n": sm.get("n", 0),
        "med_h5": sm.get("med"),
        "mean_h5": sm.get("mean"),
        "hit_h5": _hit_rate(sub),
        "te_rate": (
            round(sum(1 for e in sub if e.get("thrust_next")) / len(sub), 4) if sub else None
        ),
    }


def run_study(con: sqlite3.Connection, *, top_n: int = 300, include_em: int = 20) -> Dict[str, Any]:
    uni = build_top300(con, n=top_n)
    rank_by_sid = {r["stock_id"]: i + 1 for i, r in enumerate(uni["rows"])}
    ids = [(r["stock_id"], r["name"], r["market"], "mcap_top") for r in uni["rows"]]
    for r in uni["emerging_observe_pool"][:include_em]:
        ids.append((r["stock_id"], r["name"], "EM", "em_proxy"))

    by_zone: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_keyk: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_band: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_market: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_zone_keyk: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_zone_sed: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    te_rows: List[Dict[str, Any]] = []
    stack_ge3: List[Dict[str, Any]] = []
    phase_now = Counter()
    stock_ok = 0
    stock_fail = 0
    fail_rows: List[Dict[str, Any]] = []
    per_stock: List[Dict[str, Any]] = []

    stitched_n = 0
    for sid, name, market, tag in ids:
        bars = load_bars(con, sid, lookback=1600)
        stitch_meta: Dict[str, Any] = {"stitched": False}
        # 興櫃可能在 emerging_quotes
        if len(bars) < 130 and market == "EM":
            rows = con.execute(
                """
                SELECT date, open, high, low, close, volume, turnover_k
                FROM emerging_quotes WHERE stock_id=?
                ORDER BY date DESC LIMIT 1600
                """,
                (sid,),
            ).fetchall()
            bars = [
                {
                    "date": _ymd(d),
                    "open": _num(o),
                    "high": _num(h),
                    "low": _num(l),
                    "close": _num(c),
                    "volume": _num(v),
                    "turnover_k": _num(t),
                }
                for d, o, h, l, c, v, t in reversed(rows)
            ]
        # 新上市短柱：接興櫃官方史（補有效樣本；非假資料）
        if tag == "mcap_top" and len(bars) < 200:
            bars, stitch_meta = stitch_listed_with_emerging(con, sid, bars)
            if stitch_meta.get("stitched"):
                stitched_n += 1
        sc = scan_stock(bars, scan_lookback=None)  # 滿庫深＋滾動近一年前巨量
        if not sc.get("ok"):
            stock_fail += 1
            fail_rows.append(
                {
                    "stock_id": sid,
                    "name": name,
                    "market": market,
                    "tag": tag,
                    "reason": sc.get("reason"),
                    "stitch": stitch_meta,
                }
            )
            continue
        stock_ok += 1
        phase_now[sc["phase_now"]] += 1
        rank = rank_by_sid.get(sid)
        band = _band_of_rank(rank) if rank else "em_proxy"
        mk = str(market or "").upper()
        if mk in ("TW", "TSE", "LISTED"):
            mk = "TW"
        elif mk in ("TWO", "OTC", "TPEx", "TPEX"):
            mk = "TWO"
        elif mk == "EM":
            mk = "EM"
        else:
            mk = mk or "UNK"
        for ev in sc["events"]:
            ev_tagged = dict(ev)
            ev_tagged["stock_id"] = sid
            ev_tagged["name"] = name
            ev_tagged["market"] = mk
            ev_tagged["rank"] = rank
            ev_tagged["band"] = band
            by_zone[ev["zone"]].append(ev_tagged)
            by_keyk[str(ev.get("keyk") or "none")].append(ev_tagged)
            by_band[band].append(ev_tagged)
            by_market[mk].append(ev_tagged)
            by_zone_keyk[f"{ev['zone']}|{ev.get('keyk') or 'none'}"].append(ev_tagged)
            by_zone_sed[f"{ev['zone']}|sed={bool(ev.get('sediment_5_10'))}"].append(ev_tagged)
            by_zone_sed[f"{ev['zone']}|sed_strict={bool(ev.get('sediment_strict'))}"].append(
                ev_tagged
            )
            if ev.get("miss_need_thrust_extend_parallel"):
                te_rows.append(ev_tagged)
            if int(ev.get("five_stack_n") or 0) >= 3:
                stack_ge3.append(ev_tagged)
        per_stock.append(
            {
                "stock_id": sid,
                "name": name,
                "market": mk,
                "tag": tag,
                "rank": rank,
                "band": band,
                "phase_now": sc["phase_now"],
                "n_events": sc["n_events"],
                "morph_now": sc.get("morph_now"),
                "low": _stock_zone_stat(sc["events"], "low"),
                "mid": _stock_zone_stat(sc["events"], "mid"),
                "high": _stock_zone_stat(sc["events"], "high"),
                "all_h5": _summarize_fwd(sc["events"]),
                "all_hit_h5": _hit_rate(sc["events"]),
                "te_rate_low_mid": (
                    round(
                        sum(
                            1
                            for e in sc["events"]
                            if e.get("zone") in ("low", "mid") and e.get("thrust_next")
                        )
                        / max(
                            1,
                            sum(1 for e in sc["events"] if e.get("zone") in ("low", "mid")),
                        ),
                        4,
                    )
                    if any(e.get("zone") in ("low", "mid") for e in sc["events"])
                    else None
                ),
                "five_stack_ge3_n": sum(
                    1 for e in sc["events"] if int(e.get("five_stack_n") or 0) >= 3
                ),
            }
        )

    # 低位爆 vs 高位爆（三原則第2）
    low_sum = _summarize_fwd(by_zone.get("low", []))
    high_sum = _summarize_fwd(by_zone.get("high", []))
    mid_sum = _summarize_fwd(by_zone.get("mid", []))

    # 沉澱 vs 未沉澱（寬／嚴）
    sed = [e for z in by_zone.values() for e in z if e.get("sediment_5_10")]
    nosed = [e for z in by_zone.values() for e in z if not e.get("sediment_5_10")]
    sed_strict = [e for z in by_zone.values() for e in z if e.get("sediment_strict")]
    nosed_strict = [e for z in by_zone.values() for e in z if not e.get("sediment_strict")]

    # 黃 THRUST-EXTEND：低／中位爆量後隔日連推比例
    low_mid = by_zone.get("low", []) + by_zone.get("mid", [])
    te_rate = (
        sum(1 for e in low_mid if e.get("thrust_next")) / len(low_mid) if low_mid else None
    )

    def _top_by_low_med(rows: List[Dict[str, Any]], *, reverse: bool, k: int = 15) -> List[Dict[str, Any]]:
        cand = [r for r in rows if (r.get("low") or {}).get("n", 0) >= 2 and r["low"].get("med_h5") is not None]
        cand.sort(key=lambda r: r["low"]["med_h5"], reverse=reverse)
        return [
            {
                "stock_id": r["stock_id"],
                "name": r["name"],
                "market": r["market"],
                "rank": r.get("rank"),
                "band": r.get("band"),
                "low_n": r["low"]["n"],
                "low_med_h5": r["low"]["med_h5"],
                "low_hit_h5": r["low"]["hit_h5"],
                "high_med_h5": (r.get("high") or {}).get("med_h5"),
                "high_n": (r.get("high") or {}).get("n"),
            }
            for r in cand[:k]
        ]

    # 市值分帶 × 區位
    band_zone: Dict[str, Any] = {}
    for band, evs in sorted(by_band.items()):
        band_zone[band] = {
            "n_events": len(evs),
            "h5": _summarize_fwd(evs),
            "hit_h5": _hit_rate(evs),
            "by_zone": {
                z: {
                    "h5": _summarize_fwd([e for e in evs if e.get("zone") == z]),
                    "hit_h5": _hit_rate([e for e in evs if e.get("zone") == z]),
                }
                for z in ("low", "mid", "high")
            },
        }

    market_zone: Dict[str, Any] = {}
    for mk, evs in sorted(by_market.items()):
        market_zone[mk] = {
            "n_events": len(evs),
            "h5": _summarize_fwd(evs),
            "hit_h5": _hit_rate(evs),
            "by_zone": {
                z: {
                    "h5": _summarize_fwd([e for e in evs if e.get("zone") == z]),
                    "hit_h5": _hit_rate([e for e in evs if e.get("zone") == z]),
                }
                for z in ("low", "mid", "high")
            },
        }

    # 交叉：區位×關鍵K／沉澱
    zone_keyk_sum = {
        k: {"h5": _summarize_fwd(v), "hit_h5": _hit_rate(v)}
        for k, v in sorted(by_zone_keyk.items())
        if len(v) >= 15
    }
    zone_sed_sum = {
        k: {"h5": _summarize_fwd(v), "hit_h5": _hit_rate(v)}
        for k, v in sorted(by_zone_sed.items())
    }

    # 低位優於高位的個股比例（同檔；嚴＝兩邊≥2；鬆＝兩邊≥1）
    lo_beats_hi = 0
    lo_hi_cmp_n = 0
    lo_beats_hi_1 = 0
    lo_hi_cmp_n_1 = 0
    for r in per_stock:
        ln, hn = (r.get("low") or {}).get("n", 0), (r.get("high") or {}).get("n", 0)
        lm, hm = (r.get("low") or {}).get("med_h5"), (r.get("high") or {}).get("med_h5")
        if ln >= 1 and hn >= 1 and lm is not None and hm is not None:
            lo_hi_cmp_n_1 += 1
            if lm > hm:
                lo_beats_hi_1 += 1
        if ln >= 2 and hn >= 2 and lm is not None and hm is not None:
            lo_hi_cmp_n += 1
            if lm > hm:
                lo_beats_hi += 1

    verdict = {
        "lo_hi_split_zh": (
            "低位爆量後 h5 中位優於高位"
            if (low_sum.get("n", 0) >= 20 and high_sum.get("n", 0) >= 20 and (low_sum.get("med") or -999) > (high_sum.get("med") or 999))
            else "低高位分流未過敘事門或樣不足"
        ),
        "sediment_helps_zh": (
            "爆後5–10日量縮組 h5 優於未量縮"
            if (len(sed) >= 20 and len(nosed) >= 20 and (_summarize_fwd(sed).get("med") or -999) > (_summarize_fwd(nosed).get("med") or 999))
            else "沉澱（寬）分流未過敘事門或樣不足"
        ),
        "sediment_strict_zh": (
            "嚴沉澱（對近20日中位）h5 優於未嚴沉澱"
            if (
                len(sed_strict) >= 20
                and len(nosed_strict) >= 20
                and (_summarize_fwd(sed_strict).get("med") or -999)
                > (_summarize_fwd(nosed_strict).get("med") or 999)
            )
            else "沉澱（嚴）分流未過敘事門或樣不足"
        ),
        "huang_thrust_extend_zh": (
            f"低／中位近一年前巨量後隔日≥{THRUST_PCT}% 比例={te_rate:.3f}；震盪高機率必須並列再連推"
            if te_rate is not None
            else "無樣"
        ),
        "five_stack_zh": (
            f"五件代理叠≥3（量價＋形態＋關鍵K＋碎形；波浪個股封鎖）事件 n={len(stack_ge3)}；"
            f"h5={_summarize_fwd(stack_ge3)}"
        ),
        "wave_rule_zh": "個股 wave_stock=blocked（他：個股梅用波浪）；碎形線只當撐壓樞軸；波浪主判留大盤／台積錨",
        "stock_lo_beats_hi_zh": (
            f"同檔低位vs高位：嚴(n≥2)可比={lo_hi_cmp_n} 低贏高="
            f"{(lo_beats_hi / lo_hi_cmp_n) if lo_hi_cmp_n else 0:.3f}；"
            f"鬆(n≥1)可比={lo_hi_cmp_n_1} 低贏高="
            f"{(lo_beats_hi_1 / lo_hi_cmp_n_1) if lo_hi_cmp_n_1 else 0:.3f}"
        ),
    }

    breakdown = {
        "method_zh": [
            "母體＝上市櫃實收資本×收盤近似市值前N；興櫃＝近窗成交額代理觀察（非市值）",
            "事件＝近一年前巨量日（去重≥5根）；fwd h5＝爆量收盤後第5根收相對％",
            "低／中／高＝position_zone（距60低／120高）",
            "黃 TE＝低／中位爆後隔日收≥+0.8%",
            "五件叠個股波浪封鎖；非買訊",
        ],
        "hit_h5_by_zone": {
            "low": _hit_rate(by_zone.get("low", [])),
            "mid": _hit_rate(by_zone.get("mid", [])),
            "high": _hit_rate(by_zone.get("high", [])),
            "sediment": _hit_rate(sed),
            "no_sediment": _hit_rate(nosed),
            "five_stack_ge3": _hit_rate(stack_ge3),
            "low_mid_te_true": _hit_rate([e for e in low_mid if e.get("thrust_next")]),
            "low_mid_te_false": _hit_rate([e for e in low_mid if not e.get("thrust_next")]),
        },
        "fwd_h5_te_split_low_mid": {
            "te_true": _summarize_fwd([e for e in low_mid if e.get("thrust_next")]),
            "te_false": _summarize_fwd([e for e in low_mid if not e.get("thrust_next")]),
        },
        "by_mcap_band": band_zone,
        "by_market": market_zone,
        "zone_x_keyk_n_ge15": zone_keyk_sum,
        "zone_x_sediment": zone_sed_sum,
        "stock_lo_vs_hi": {
            "comparable_n_ge2": lo_hi_cmp_n,
            "low_med_beats_high_n_ge2": lo_beats_hi,
            "low_med_beats_high_rate_ge2": round(lo_beats_hi / lo_hi_cmp_n, 4) if lo_hi_cmp_n else None,
            "comparable_n_ge1": lo_hi_cmp_n_1,
            "low_med_beats_high_n_ge1": lo_beats_hi_1,
            "low_med_beats_high_rate_ge1": (
                round(lo_beats_hi_1 / lo_hi_cmp_n_1, 4) if lo_hi_cmp_n_1 else None
            ),
            "stocks_with_low_event": sum(1 for r in per_stock if (r.get("low") or {}).get("n", 0) >= 1),
            "stocks_with_high_event": sum(1 for r in per_stock if (r.get("high") or {}).get("n", 0) >= 1),
            "stocks_zero_events": sum(1 for r in per_stock if int(r.get("n_events") or 0) == 0),
        },
        "top15_low_med_h5": _top_by_low_med(per_stock, reverse=True),
        "bottom15_low_med_h5": _top_by_low_med(per_stock, reverse=False),
        "fail_rows": fail_rows,
        "per_stock_n": len(per_stock),
        # 完整檔表另寫 jsonl；此處只嵌精簡欄供覆盤
        "per_stock_slim": [
            {
                "stock_id": r["stock_id"],
                "name": r["name"],
                "market": r["market"],
                "rank": r.get("rank"),
                "band": r.get("band"),
                "n_events": r["n_events"],
                "low_n": r["low"]["n"],
                "low_med_h5": r["low"]["med_h5"],
                "mid_n": r["mid"]["n"],
                "mid_med_h5": r["mid"]["med_h5"],
                "high_n": r["high"]["n"],
                "high_med_h5": r["high"]["med_h5"],
                "hit_h5": r["all_hit_h5"],
                "te_low_mid": r["te_rate_low_mid"],
                "phase_now": r["phase_now"],
            }
            for r in per_stock
        ],
    }

    return {
        "as_of_taipei": _now(),
        "phone_sync": "blocked",
        "buy_signal": False,
        "not_buy_signal": True,
        "WAVE_NEURONS_MATCH": False,
        "universe": {
            "as_of_bar": uni["as_of"],
            "top_n": uni["n"],
            "emerging_observe_n": len(uni["emerging_observe_pool"][:include_em]),
            "note_zh": uni["note_zh"],
            "head10": [
                {
                    "rank": i + 1,
                    "stock_id": r["stock_id"],
                    "name": r["name"],
                    "market": r["market"],
                    "approx_mcap": round(r["approx_mcap"], 0),
                }
                for i, r in enumerate(uni["rows"][:10])
            ],
            "tail10": [
                {
                    "rank": uni["n"] - 9 + i,
                    "stock_id": r["stock_id"],
                    "name": r["name"],
                    "market": r["market"],
                    "approx_mcap": round(r["approx_mcap"], 0),
                }
                for i, r in enumerate(uni["rows"][-10:])
            ],
        },
        "scan": {
            "stocks_ok": stock_ok,
            "stocks_fail": stock_fail,
            "phase_now": dict(phase_now),
            "n_low_events": len(by_zone.get("low", [])),
            "n_mid_events": len(by_zone.get("mid", [])),
            "n_high_events": len(by_zone.get("high", [])),
            "n_te_miss_parallel": len(te_rows),
            "n_five_stack_ge3": len(stack_ge3),
            "n_events_total": sum(len(v) for v in by_zone.values()),
            "stitched_listed_n": stitched_n,
        },
        "fwd_h5": {
            "low": low_sum,
            "mid": mid_sum,
            "high": high_sum,
            "sediment": _summarize_fwd(sed),
            "no_sediment": _summarize_fwd(nosed),
            "sediment_strict": _summarize_fwd(sed_strict),
            "no_sediment_strict": _summarize_fwd(nosed_strict),
            "five_stack_ge3": _summarize_fwd(stack_ge3),
            "by_keyk": {k: _summarize_fwd(v) for k, v in by_keyk.items()},
        },
        "huang_overlay": {
            "thrust_pct": THRUST_PCT,
            "low_mid_next_day_thrust_rate": te_rate,
            "rule_zh": "ONLY_CHOP／震盪敘事日必須並列 THRUST-EXTEND；量優先",
        },
        "biaoke_five": {
            "tools_zh": ["波浪", "形態", "量價結構", "關鍵K", "碎形線"],
            "stock_wave": "blocked",
            "cross_rule_zh": "五件叠同一位才叫交叉；個股以量價為主、碎形＝撐壓",
        },
        "verdict_zh": verdict,
        "breakdown": breakdown,
        "learn_try_zh": [
            "落實：市值前500真實檔表＋分帶／市場／區位×關鍵K交叉拆解",
            "落實：短柱上市接興櫃史；沉澱寬／嚴分軌；補樣槓桿見 sample_expand_audit",
            "落實：黃培碩 THRUST-EXTEND — 低中位巨量後隔日連推比例量化",
            "不准：個股發明5／9；phone_sync 仍 blocked；非買訊；p85 不取代近一年前巨量主敘",
        ],
        "sample_expand_ref_zh": "docs/expert_notes/飆客/decade_lab/biaoke_huang_sample_expand_audit_latest.md",
        "_per_stock_full": per_stock,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DB_DEFAULT))
    ap.add_argument("--top-n", type=int, default=500, help="上市櫃近似市值前 N（可 300／500）")
    ap.add_argument("--include-em", type=int, default=20)
    ap.add_argument(
        "--out-json",
        default=str(LAB / f"biaoke_huang_top300_five_vol_{datetime.now(TAIPEI).strftime('%Y%m%d')}.json"),
    )
    ap.add_argument(
        "--out-md",
        default=str(LAB / f"biaoke_huang_top300_five_vol_{datetime.now(TAIPEI).strftime('%Y%m%d')}.md"),
    )
    args = ap.parse_args()
    db = Path(args.db)
    if not db.is_file():
        print(f"missing db {db}")
        return 2
    con = sqlite3.connect(str(db))
    try:
        payload = run_study(con, top_n=args.top_n, include_em=args.include_em)
    finally:
        con.close()

    out_json = Path(args.out_json)
    out_md = Path(args.out_md)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    per_full = payload.pop("_per_stock_full", [])
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    latest = LAB / "biaoke_huang_top300_five_vol_latest.json"
    latest.write_text(out_json.read_text(encoding="utf-8"), encoding="utf-8")

    day = datetime.now(TAIPEI).strftime("%Y%m%d")
    jsonl = LAB / f"biaoke_huang_top300_five_vol_per_stock_{day}.jsonl"
    with jsonl.open("w", encoding="utf-8") as fh:
        for row in per_full:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    (LAB / "biaoke_huang_top300_five_vol_per_stock_latest.jsonl").write_text(
        jsonl.read_text(encoding="utf-8"), encoding="utf-8"
    )

    v = payload["verdict_zh"]
    sc = payload["scan"]
    bd = payload.get("breakdown") or {}
    hit = bd.get("hit_h5_by_zone") or {}
    te_split = bd.get("fwd_h5_te_split_low_mid") or {}
    lines = [
        "# 市值前500 × 飆大量價／五件 × 黃 TE — 真實拆解",
        "",
        f"- as_of：{payload['as_of_taipei']}",
        f"- 母體：上市櫃近似市值前 {payload['universe']['top_n']}＋興櫃成交代理觀察 {payload['universe']['emerging_observe_n']}",
        f"- 掃過 ok={sc['stocks_ok']} fail={sc['stocks_fail']}；事件總數={sc.get('n_events_total')}",
        "- phone_sync：blocked；非買訊；個股不數浪",
        "",
        "## 對質一句",
        "",
        f"- 低／高位：{v['lo_hi_split_zh']}",
        f"- 同檔低贏高：{v.get('stock_lo_beats_hi_zh')}",
        f"- 沉澱寬：{v['sediment_helps_zh']}",
        f"- 沉澱嚴：{v.get('sediment_strict_zh')}",
        f"- 黃 TE：{v['huang_thrust_extend_zh']}",
        f"- 接興櫃史檔數：{sc.get('stitched_listed_n')}",
        f"- 五件叠：{v['five_stack_zh']}",
        f"- 波浪：{v['wave_rule_zh']}",
        "",
        "## 區位 fwd h5（事件層）",
        "",
        "| zone | n | med% | mean% | p25 | p75 | hit>0 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for z in ("low", "mid", "high"):
        s = payload["fwd_h5"][z]
        lines.append(
            f"| {z} | {s.get('n', 0)} | {s.get('med')} | {s.get('mean')} | {s.get('p25')} | {s.get('p75')} | {hit.get(z)} |"
        )
    lines += [
        "",
        "## 黃 TE 分流（低＋中位）",
        "",
        f"- te_true h5：{json.dumps(te_split.get('te_true'), ensure_ascii=False)} hit={hit.get('low_mid_te_true')}",
        f"- te_false h5：{json.dumps(te_split.get('te_false'), ensure_ascii=False)} hit={hit.get('low_mid_te_false')}",
        "",
        "## 市值分帶 × 區位",
        "",
    ]
    for band, row in (bd.get("by_mcap_band") or {}).items():
        bz = row.get("by_zone") or {}
        lines.append(
            f"- **{band}** 事件={row.get('n_events')} 全樣 h5 med={(row.get('h5') or {}).get('med')} hit={row.get('hit_h5')}"
        )
        for z in ("low", "mid", "high"):
            zs = (bz.get(z) or {}).get("h5") or {}
            lines.append(
                f"  - {z}: n={zs.get('n', 0)} med={zs.get('med')} hit={(bz.get(z) or {}).get('hit_h5')}"
            )
    lines += ["", "## 市場別 × 區位", ""]
    for mk, row in (bd.get("by_market") or {}).items():
        bz = row.get("by_zone") or {}
        lines.append(
            f"- **{mk}** 事件={row.get('n_events')} med={(row.get('h5') or {}).get('med')} hit={row.get('hit_h5')}"
        )
        for z in ("low", "mid", "high"):
            zs = (bz.get(z) or {}).get("h5") or {}
            lines.append(
                f"  - {z}: n={zs.get('n', 0)} med={zs.get('med')} hit={(bz.get(z) or {}).get('hit_h5')}"
            )
    lines += ["", "## 低位 med_h5 前15（同檔低位事件≥2）", "", "| 代號 | 名 | 市 | 排名 | low_n | low_med | low_hit | high_med |", "|---|---|---|---:|---:|---:|---:|---:|"]
    for r in bd.get("top15_low_med_h5") or []:
        lines.append(
            f"| {r['stock_id']} | {r['name']} | {r['market']} | {r.get('rank')} | {r['low_n']} | {r['low_med_h5']} | {r['low_hit_h5']} | {r.get('high_med_h5')} |"
        )
    lines += ["", "## 低位 med_h5 末15", "", "| 代號 | 名 | 市 | 排名 | low_n | low_med | low_hit | high_med |", "|---|---|---|---:|---:|---:|---:|---:|"]
    for r in bd.get("bottom15_low_med_h5") or []:
        lines.append(
            f"| {r['stock_id']} | {r['name']} | {r['market']} | {r.get('rank')} | {r['low_n']} | {r['low_med_h5']} | {r['low_hit_h5']} | {r.get('high_med_h5')} |"
        )
    lines += [
        "",
        "## 區位 × 關鍵K（n≥15）",
        "",
        "| key | n | med | hit |",
        "|---|---:|---:|---:|",
    ]
    for k, row in (bd.get("zone_x_keyk_n_ge15") or {}).items():
        s = row.get("h5") or {}
        lines.append(f"| {k} | {s.get('n', 0)} | {s.get('med')} | {row.get('hit_h5')} |")
    lines += [
        "",
        "## 區位 × 沉澱",
        "",
        "| key | n | med | hit |",
        "|---|---:|---:|---:|",
    ]
    for k, row in (bd.get("zone_x_sediment") or {}).items():
        s = row.get("h5") or {}
        lines.append(f"| {k} | {s.get('n', 0)} | {s.get('med')} | {row.get('hit_h5')} |")
    lines += [
        "",
        f"- 完整檔表：`{jsonl.name}`（{len(per_full)} 列）",
        "",
        "非買訊",
        "",
    ]
    out_md.write_text("\n".join(lines), encoding="utf-8")
    (LAB / "biaoke_huang_top300_five_vol_latest.md").write_text("\n".join(lines), encoding="utf-8")
    print(
        json.dumps(
            {
                "wrote": str(out_json),
                "per_stock_jsonl": str(jsonl),
                "stocks_ok": sc["stocks_ok"],
                "n_events": sc.get("n_events_total"),
                "verdict": v,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
