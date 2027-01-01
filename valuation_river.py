# -*- coding: utf-8 -*-
"""雙軌估值河流。滾動推論，非買訊。只讀計算；寫檔只在明確要求且不是正式庫。"""
from __future__ import annotations

import json
import os
import sqlite3
import statistics
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

PRODUCTION_DB = os.path.realpath("/workspace/data/wayne_market.db")
ABOUT_FIVE_YEARS_DAYS = 5 * 366
PE_MAX = 150.0
PS_MAX = 30.0
PS_MIN = 0.05
# 月營收庫與公開觀測站同一套：金額是千元。PS 分母要元。
REVENUE_THOUSAND_TO_YUAN = 1000.0
# 季報淨利為千元、EPS 為元；implied shares 達量級才 ×1000 還原股數。
INCOME_THOUSAND_TO_SHARES = 1000.0
IMPLIED_NET_THOUSAND_FLOOR = 10_000.0
SHARE_COUNT_MAX = 1.0e12
MCAP_SANITY_MAX = 2.0e14
SHARE_STEP = 0.05
EPS_SHARE_FLOOR = 0.20
PE_CEILING_LO = 20.0
PE_CEILING_HI = 25.0
OP_INCOME_SHARE_FLOOR = 0.35
REV_DROP_Q_RATIO = 0.85
MOM_DROP_PCT = -30.0

BIAS_STEPS: Tuple[Tuple[str, str], ...] = (
    ("強勢多頭", "#00E5FF"),
    ("多頭漸強", "#00802B"),
    ("溫和偏多", "#4CAF50"),
    ("弱勢偏多", "#76FF03"),
    ("盤整/轉折", "#FFEB3B"),
    ("弱勢偏空", "#FFB74D"),
    ("溫和偏空", "#FF7043"),
    ("空頭漸強", "#F44336"),
    ("強勢空頭", "#B71C1C"),
)
_BAND_P = (5, 25, 50, 75, 95)
_ETF_NOTE = "ETF 不適用 PE/PS"
_QEND = {1: "0331", 2: "0630", 3: "0930", 4: "1231"}


def assert_writable(db_path: str) -> str:
    real = os.path.realpath(db_path)
    if real == PRODUCTION_DB:
        raise RuntimeError("refuse production sqlite write")
    return real


@contextmanager
def ro_connect(db_path: str):
    """既有檔走 sqlite URI mode=ro；缺檔才退回普通連線（不擋既有空庫測）。"""
    raw = os.fspath(db_path)
    if str(raw).startswith("file:"):
        uri = str(raw)
        if "mode=ro" not in uri:
            uri += ("&" if "?" in uri else "?") + "mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    else:
        real = os.path.realpath(raw)
        if os.path.exists(real):
            conn = sqlite3.connect(Path(real).as_uri() + "?mode=ro", uri=True, timeout=30.0)
        else:
            conn = sqlite3.connect(real, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def ymd(raw: Any) -> str:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return digits[:8] if len(digits) >= 8 else digits


def yyyymm(raw: Any) -> str:
    digits = "".join(ch for ch in str(raw or "") if ch.isdigit())
    if len(digits) >= 8:
        return digits[:6]
    return digits[:6] if len(digits) >= 6 else digits


def quarter_end(year: int, season: int) -> str:
    return f"{int(year):04d}{_QEND[int(season)]}"


def within_about_five_years(day: str, as_of: str) -> bool:
    if len(day) != 8 or len(as_of) != 8:
        return False
    end = datetime.strptime(as_of, "%Y%m%d")
    cur = datetime.strptime(day, "%Y%m%d")
    return end - timedelta(days=ABOUT_FIVE_YEARS_DAYS) <= cur <= end


def percentile(values: Sequence[float], p: float) -> Optional[float]:
    xs = sorted(float(v) for v in values)
    if not xs:
        return None
    if len(xs) == 1:
        return xs[0]
    rank = (len(xs) - 1) * (float(p) / 100.0)
    lo = int(rank)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (rank - lo)


def rank_pct(sample: Sequence[float], value: Optional[float]) -> Optional[float]:
    if value is None or not sample:
        return None
    return 100.0 * sum(1 for x in sample if x <= float(value)) / len(sample)


def keep_pe(pe: Optional[float]) -> bool:
    if pe is None:
        return False
    return 0 < float(pe) <= PE_MAX


def keep_ps(ps: Optional[float], *, floor: float = 0.0) -> bool:
    if ps is None:
        return False
    val = float(ps)
    if float(floor) > 0:
        return float(floor) <= val <= PS_MAX
    return 0 < val <= PS_MAX


def bands_of(values: Sequence[float]) -> Dict[str, Optional[float]]:
    return {f"p{p}": percentile(values, p) for p in _BAND_P}


def expand_cumulative_field(rows: Sequence[Dict[str, Any]], field_name: str) -> Dict[Tuple[int, int], float]:
    """年初至該季累計 → 單季。只准相鄰季差分；缺前期不上。與季報 EPS 還原同一套。"""
    by_year: Dict[int, Dict[int, Dict[str, Any]]] = {}
    for row in rows or ():
        try:
            year, season = int(row["year"]), int(row["season"])
        except (KeyError, TypeError, ValueError):
            continue
        if year < 1990 or season not in (1, 2, 3, 4):
            continue
        by_year.setdefault(year, {})[season] = dict(row)
    out: Dict[Tuple[int, int], float] = {}
    for year, by_s in by_year.items():
        prev_cum: Optional[float] = None
        prev_season = 0
        for season in (1, 2, 3, 4):
            row = by_s.get(season)
            if row is None or field_name not in row or row.get(field_name) is None:
                continue
            try:
                cum = float(row.get(field_name))
            except (TypeError, ValueError):
                continue
            if season == 1 or prev_cum is None:
                if season == 1:
                    out[(year, season)] = cum
                    prev_cum = cum
                    prev_season = season
                else:
                    prev_cum = cum
                    prev_season = season
                continue
            if season == prev_season + 1:
                out[(year, season)] = cum - prev_cum
            prev_cum = cum
            prev_season = season
    return out


def restore_quarters(rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """季報先還原單季，再拿去算 TTM。同年只有一季、沒有更早錨點時，那一季就是第一個真季。"""
    from fundamentals import expand_ytd_income_eps_to_single

    eps_map = expand_ytd_income_eps_to_single(rows)
    net_map = expand_cumulative_field(rows, "net_income")
    by_year: Dict[int, List[Dict[str, Any]]] = {}
    for row in rows or ():
        try:
            year, season = int(row["year"]), int(row["season"])
        except (KeyError, TypeError, ValueError):
            continue
        if season not in (1, 2, 3, 4):
            continue
        by_year.setdefault(year, []).append(row)
    for year, items in by_year.items():
        seasons = sorted({int(r["season"]) for r in items})
        if len(seasons) != 1 or (year, seasons[0]) in eps_map:
            continue
        row = next(r for r in items if int(r["season"]) == seasons[0])
        if row.get("eps") is not None:
            eps_map[(year, seasons[0])] = float(row["eps"])
        if row.get("net_income") is not None:
            net_map[(year, seasons[0])] = float(row["net_income"])
    out = []
    for year, season in sorted(set(eps_map) | set(net_map)):
        out.append({
            "year": year,
            "season": season,
            "eps": eps_map.get((year, season)),
            "net": net_map.get((year, season)),
            "end": quarter_end(year, season),
        })
    return out


def implied_shares(net: Optional[float], eps: Optional[float]) -> Optional[float]:
    if net is None or eps is None:
        return None
    if abs(float(eps)) < EPS_SHARE_FLOOR:
        return None
    shares = float(net) / float(eps)
    if shares <= 0:
        return None
    if abs(float(net)) >= IMPLIED_NET_THOUSAND_FLOOR:
        shares *= INCOME_THOUSAND_TO_SHARES
    if shares > SHARE_COUNT_MAX:
        return None
    return shares


def share_prints(quarters: Sequence[Dict[str, Any]]) -> List[float]:
    out = []
    for row in quarters:
        got = implied_shares(row.get("net"), row.get("eps"))
        if got is not None:
            out.append(got)
    return out


def median_shares(quarters: Sequence[Dict[str, Any]]) -> Optional[float]:
    prints = share_prints(quarters)
    if not prints:
        return None
    return float(statistics.median(prints))


def apply_share_step(previous: Optional[float], proposed: Optional[float]) -> Optional[float]:
    """步距沒有大於 5% 就沿用舊股本，避免季報雜訊把河流撥動。"""
    if proposed is None or proposed <= 0:
        return previous
    if previous is None or previous <= 0:
        return float(proposed)
    # 用股數差對 5%，剛好 5% 維持舊股本；比值會被浮點抬過門檻。
    if abs(float(proposed) - float(previous)) > float(previous) * SHARE_STEP:
        return float(proposed)
    return float(previous)


def resolve_shares(
    quarters: Sequence[Dict[str, Any]],
    capital_shares: Optional[float] = None,
    previous: Optional[float] = None,
) -> Optional[float]:
    if capital_shares is not None and float(capital_shares) > 0:
        proposed: Optional[float] = float(capital_shares)
    else:
        proposed = median_shares(quarters)
    return apply_share_step(previous, proposed)


def ttm_revenue(months: Sequence[Dict[str, Any]], as_of: str, n: int = 12) -> float:
    """近 12 個月份營收加總。單位沿用月表，不准再乘 1000。"""
    end = yyyymm(as_of)
    picked = []
    for row in months or ():
        key = yyyymm(row.get("yyyymm") or row.get("month") or "")
        if len(key) != 6 or (end and key > end):
            continue
        try:
            rev = float(row.get("revenue") or 0)
        except (TypeError, ValueError):
            continue
        picked.append((key, rev))
    picked.sort()
    return float(sum(rev for _, rev in picked[-n:]))


def revenue_yuan(stored_thousand: float) -> float:
    """庫內月營收千元 → 元。ttm_revenue 本身不加這層。"""
    return float(stored_thousand or 0) * REVENUE_THOUSAND_TO_YUAN


def ps_ratio(price: float, shares: float, revenue: float) -> Optional[float]:
    if price <= 0 or shares <= 0 or revenue <= 0:
        return None
    return float(price) * float(shares) / float(revenue)


def peg_ratio(pe: Optional[float], ttm_eps: float, forward_eps: float) -> Optional[float]:
    if pe is None or ttm_eps <= 0 or forward_eps <= 0:
        return None
    growth = (float(forward_eps) / float(ttm_eps) - 1.0) * 100.0
    if growth <= 0:
        return None
    return float(pe) / growth


def bias_from_closes(closes: Sequence[float]) -> Tuple[str, str]:
    if len(closes) < 60:
        return BIAS_STEPS[4]

    def sma(n: int, end: Optional[int] = None) -> float:
        sl = list(closes if end is None else closes[:end])
        return sum(sl[-n:]) / float(n)

    px = float(closes[-1])
    m5, m10, m20, m60 = sma(5), sma(10), sma(20), sma(60)
    m5_prev = sma(5, len(closes) - 1)
    bulls = sum((
        px > m5, px > m10, px > m20, px > m60,
        m5 > m10, m10 > m20, m20 > m60,
        m5 > m5_prev,
    ))
    return BIAS_STEPS[8 - int(bulls)]


def _table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return bool(row)


def _cols(conn: sqlite3.Connection, name: str) -> set:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({name})")}


def _is_emerging(market: str) -> bool:
    raw = str(market or "")
    return raw.upper() in {"EM", "EMG", "EMERGING", "ROTC"} or "興櫃" in raw


def _is_financial(industry: str, name: str) -> bool:
    text = f"{industry} {name}"
    return any(key in text for key in ("金融", "金控", "銀行", "保險", "證券", "票券"))


def _industry_blob(*parts: str) -> str:
    return " ".join(str(p or "") for p in parts)


def is_foundry_pe_anchor(industry: str, chain: str = "") -> bool:
    """晶圓代工 20x–25x 參照只給半導體／晶圓代工，不給網通、傳產、金融。"""
    text = _industry_blob(industry, chain)
    if any(key in text for key in ("網通", "通信", "通路", "金融", "金控", "銀行", "保險", "鋼鐵", "航運", "塑膠")):
        return False
    return "晶圓代工" in text or "半導體" in text


def _load_industry_chain(conn: sqlite3.Connection, sid: str) -> str:
    if not _table(conn, "stock_fine_industry"):
        return ""
    cols = _cols(conn, "stock_fine_industry")
    if "chain" not in cols or "stock_id" not in cols:
        return ""
    row = conn.execute(
        "SELECT chain FROM stock_fine_industry WHERE stock_id=? AND IFNULL(chain,'')!='' LIMIT 1",
        (sid,),
    ).fetchone()
    return str(row[0] or "").strip() if row else ""


def _load_official_pe(conn: sqlite3.Connection, sid: str, day: str) -> Optional[float]:
    if not _table(conn, "daily_valuation"):
        return None
    cols = _cols(conn, "daily_valuation")
    if "pe" not in cols or "stock_id" not in cols:
        return None
    stamp = ymd(day) or "99991231"
    row = conn.execute(
        "SELECT pe FROM daily_valuation WHERE stock_id=? AND date<=? ORDER BY date DESC LIMIT 1",
        (sid, stamp),
    ).fetchone()
    if not row:
        return None
    pe = _f(row[0])
    return pe if pe and pe > 0 else None


def _peer_is_etf(asset: str, name: str, sid: str) -> bool:
    return _is_etf(sid, asset, name)


def _load_peer_pe_table(
    conn: sqlite3.Connection,
    sid: str,
    chain: str,
    day: str,
    *,
    is_etf: bool,
) -> Tuple[List[Dict[str, Any]], Optional[float], int, str]:
    if is_etf or not chain:
        return [], None, 0, chain
    peers_ids: List[str] = []
    if _table(conn, "stock_fine_industry"):
        cols = _cols(conn, "stock_fine_industry")
        if "chain" in cols and "stock_id" in cols:
            peers_ids = [
                str(r[0])
                for r in conn.execute(
                    "SELECT stock_id FROM stock_fine_industry WHERE chain=? AND IFNULL(chain,'')!=''",
                    (chain,),
                )
            ]
    if sid not in peers_ids:
        peers_ids.append(sid)
    uni: Dict[str, Tuple[str, str]] = {}
    if _table(conn, "stock_universe") and peers_ids:
        ucols = _cols(conn, "stock_universe")
        want = [c for c in ("stock_id", "stock_name", "asset_type") if c in ucols]
        if "stock_id" in ucols:
            marks = ",".join("?" * len(peers_ids))
            for row in conn.execute(
                f"SELECT {', '.join(want)} FROM stock_universe WHERE stock_id IN ({marks})",
                peers_ids,
            ):
                data = {want[i]: row[i] for i in range(len(want))}
                uni[str(data.get("stock_id") or "")] = (
                    str(data.get("stock_name") or ""),
                    str(data.get("asset_type") or ""),
                )
    filtered: List[str] = []
    for pid in peers_ids:
        name, asset = uni.get(pid, ("", ""))
        if pid != sid and _peer_is_etf(asset, name, pid):
            continue
        filtered.append(pid)
    quotes: Dict[str, Tuple[Optional[float], float]] = {}
    if _table(conn, "daily_quotes") and filtered:
        marks = ",".join("?" * len(filtered))
        stamp = ymd(day) or "99991231"
        for row in conn.execute(
            f"SELECT stock_id, close, volume FROM daily_quotes "
            f"WHERE date=? AND stock_id IN ({marks})",
            [stamp, *filtered],
        ):
            quotes[str(row[0])] = (_f(row[1]), float(row[2] or 0))
    rows: List[Dict[str, Any]] = []
    for pid in filtered:
        name, asset = uni.get(pid, ("", ""))
        if pid != sid and _peer_is_etf(asset, name, pid):
            continue
        pe = _load_official_pe(conn, pid, day)
        pb = _load_official_pb(conn, pid, day)
        close, vol = quotes.get(pid, (None, 0.0))
        rows.append({
            "symbol": pid,
            "name": name,
            "pe": pe,
            "pb": pb,
            "close": close,
            "is_self": pid == sid,
            "_vol": vol,
        })
    others = [r for r in rows if not r["is_self"]]
    others.sort(key=lambda r: -float(r.get("_vol") or 0))
    self_row = next((r for r in rows if r["is_self"]), None)
    picked = []
    if self_row:
        picked.append(self_row)
    for row in others:
        if len(picked) >= 8:
            break
        picked.append(row)
    if len(picked) < 5:
        picked = picked  # 不足仍據實輸出
    clean = []
    pes: List[float] = []
    for row in picked:
        row.pop("_vol", None)
        clean.append(row)
        if row.get("pe") is not None:
            pes.append(float(row["pe"]))
    med = round(float(statistics.median(pes)), 4) if pes else None
    return clean, med, len(clean), chain


def _load_official_pb(conn: sqlite3.Connection, sid: str, day: str) -> Optional[float]:
    if not _table(conn, "daily_valuation"):
        return None
    cols = _cols(conn, "daily_valuation")
    if "pb" not in cols or "stock_id" not in cols:
        return None
    stamp = ymd(day) or "99991231"
    row = conn.execute(
        "SELECT pb FROM daily_valuation WHERE stock_id=? AND date<=? ORDER BY date DESC LIMIT 1",
        (sid, stamp),
    ).fetchone()
    if not row:
        return None
    pb = _f(row[0])
    return pb if pb and pb > 0 else None


def enrich_river_bands(
    river: Sequence[Dict[str, Any]],
    pe_bands: Dict[str, Optional[float]],
    ps_bands: Dict[str, Optional[float]],
) -> List[Dict[str, Any]]:
    """每根補低估／合理／偏高倍數與對應股價帶，並標 unit=pe|ps。"""
    out: List[Dict[str, Any]] = []
    for item in river or ():
        row = dict(item)
        pe, ps, px = row.get("pe"), row.get("ps"), row.get("px")
        unit = "pe" if pe is not None else ("ps" if ps is not None else "")
        bands = pe_bands if unit == "pe" else ps_bands
        row["unit"] = unit
        row["close"] = px
        row["undervalue"] = bands.get("p25")
        row["fair"] = bands.get("p50")
        row["elevated"] = bands.get("p75")
        base = None
        try:
            if unit == "pe" and pe and px:
                base = float(px) / float(pe)
            elif unit == "ps" and ps and px:
                base = float(px) / float(ps)
        except (TypeError, ValueError, ZeroDivisionError):
            base = None
        if base and base > 0:
            lo, mid, hi = bands.get("p25"), bands.get("p50"), bands.get("p75")
            row["undervalue_px"] = (float(lo) * base) if lo is not None else None
            row["fair_px"] = (float(mid) * base) if mid is not None else None
            row["elevated_px"] = (float(hi) * base) if hi is not None else None
        row["band_cheap_mult"] = bands.get("p25")
        row["band_fair_mult"] = bands.get("p50")
        row["band_expensive_mult"] = bands.get("p75")
        row["band_cheap_px"] = row.get("undervalue_px")
        row["band_fair_px"] = row.get("fair_px")
        row["band_expensive_px"] = row.get("elevated_px")
        out.append(row)
    return out


def _is_etf(sid: str, asset: str, name: str) -> bool:
    if str(sid) in {"0050", "0056"}:
        return True
    return "ETF" in f"{asset} {name}".upper()


def _f(raw: Any) -> Optional[float]:
    if raw is None or raw == "":
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val != val:
        return None
    return val


def sane_share_count(shares: Optional[float], price: float = 0.0) -> Optional[float]:
    """市值量級防呆：單位異常時退回未還原股數，仍不合理則不上。"""
    if shares is None or float(shares) <= 0:
        return None
    val = float(shares)
    px = float(price or 0)
    if val > SHARE_COUNT_MAX or (px > 0 and val * px > MCAP_SANITY_MAX):
        alt = val / INCOME_THOUSAND_TO_SHARES
        if alt > 0 and alt <= SHARE_COUNT_MAX and (px <= 0 or alt * px <= MCAP_SANITY_MAX):
            return alt
        return None
    return val


def non_op_inflation_flag(rows: Sequence[Dict[str, Any]], as_of: str = "") -> bool:
    op_map = expand_cumulative_field(rows, "operating_income")
    net_map = expand_cumulative_field(rows, "net_income")
    keys = sorted(set(op_map) & set(net_map))
    if as_of:
        keys = [k for k in keys if quarter_end(*k) <= as_of]
    keys = keys[-4:]
    if len(keys) < 2:
        return False
    op_sum = sum(float(op_map[k]) for k in keys)
    net_sum = sum(float(net_map[k]) for k in keys)
    if any(float(net_map[k]) > 0 and float(op_map[k]) <= 0 for k in keys):
        return True
    return bool(net_sum > 0 and op_sum < net_sum * OP_INCOME_SHARE_FLOOR)


def rev_drop_flag(months: Sequence[Dict[str, Any]], income_rows: Sequence[Dict[str, Any]], as_of: str = "") -> bool:
    end = yyyymm(as_of)
    picked: List[Tuple[str, float, Optional[float]]] = []
    for row in months or ():
        key = yyyymm(row.get("yyyymm") or row.get("month") or "")
        if len(key) != 6 or (end and key > end):
            continue
        rev = _f(row.get("revenue"))
        if rev is None:
            continue
        picked.append((key, float(rev), _f(row.get("mom_pct"))))
    picked.sort()
    if not picked:
        return False
    _key, last_rev, last_mom = picked[-1]
    if last_mom is not None and float(last_mom) <= MOM_DROP_PCT:
        return True
    rev_map = expand_cumulative_field(income_rows, "revenue")
    last_q = None
    for year, season in sorted(rev_map):
        qe = quarter_end(year, season)
        if as_of and qe > as_of:
            continue
        last_q = float(rev_map[(year, season)])
    if last_q is None or last_q <= 0:
        return False
    return float(last_rev) * 3.0 < float(last_q) * REV_DROP_Q_RATIO


def valuation_notes(*, industry: str, pe: Optional[float], is_etf: bool, chain: str = "") -> List[Dict[str, Any]]:
    if is_etf:
        return [{"kind": "etf", "text": _ETF_NOTE}]
    notes: List[Dict[str, Any]] = []
    ind = str(industry or "")
    ch = str(chain or "")
    if is_foundry_pe_anchor(ind, ch):
        notes.append({
            "kind": "foundry_pe_ceiling",
            "text": "晶圓代工龍頭常見本益比天花板參照帶約 20x–25x，僅供對照、非買訊",
        })
        if pe is not None and float(pe) > PE_CEILING_HI:
            notes.append({"kind": "pe_vs_ceiling", "text": "現況本益比高於 25x 參照上緣"})
        elif pe is not None and float(pe) < PE_CEILING_LO:
            notes.append({"kind": "pe_vs_ceiling", "text": "現況本益比低於 20x 參照下緣"})
    if "電子通路" in ind or "通路業" in ind:
        notes.append({
            "kind": "channel_low_pe",
            "text": "電子通路股常態本益比偏低，不宜用晶圓代工倍數衡量",
        })
    return notes


@dataclass
class ValuationRiverView:
    stock_id: str
    as_of: str = ""
    price: float = 0.0
    shares: float = 0.0
    ttm_eps: float = 0.0
    ttm_rev: float = 0.0
    ttm_rev_per_share: float = 0.0
    forward_eps: float = 0.0
    mode: str = "ttm"
    active_eps: float = 0.0
    pe: Optional[float] = None
    ps: Optional[float] = None
    pe_hidden: bool = True
    lead: str = "股價營收比主導"
    basis_note: str = ""
    basis_eps: float = 0.0
    pe_scenarios: List[Dict[str, Any]] = field(default_factory=list)
    ps_scenarios: List[Dict[str, Any]] = field(default_factory=list)
    ps_role: str = "primary"
    pe_role: str = "hidden"
    is_etf: bool = False
    is_financial: bool = False
    estimated_pe_river: bool = False
    peg: Optional[float] = None
    pe_bands: Dict[str, Optional[float]] = field(default_factory=dict)
    ps_bands: Dict[str, Optional[float]] = field(default_factory=dict)
    pe_pct: Optional[float] = None
    ps_pct: Optional[float] = None
    scenarios: List[Dict[str, Any]] = field(default_factory=list)
    river: List[Dict[str, Any]] = field(default_factory=list)
    bias_label: str = "盤整/轉折"
    bias_hex: str = "#FFEB3B"
    note: str = ""
    market_cap: float = 0.0
    axis_start: str = ""
    pe_sample: Tuple[float, ...] = ()
    ps_sample: Tuple[float, ...] = ()
    bias_closes: Tuple[float, ...] = ()
    wave_degree: str = ""
    pe_anomaly: str = ""
    non_op_inflation_flag: bool = False
    rev_drop_flag: bool = False
    valuation_notes: List[Dict[str, Any]] = field(default_factory=list)
    industry: str = ""
    industry_chain: str = ""
    shown_pb: Optional[float] = None
    book_value_per_share: Optional[float] = None
    peer_pe_list: List[Dict[str, Any]] = field(default_factory=list)
    peer_median_pe: Optional[float] = None
    peer_count: int = 0
    peer_sector_name: str = ""
    etf_notice: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        shown_ps = self.ps if keep_ps(self.ps, floor=PS_MIN) else None
        return {
            "stock_id": self.stock_id,
            "as_of": self.as_of,
            "price": self.price,
            "shares": self.shares,
            "ttm_eps": self.ttm_eps,
            "ttm_rev": self.ttm_rev,
            "ttm_rev_per_share": self.ttm_rev_per_share,
            "forward_eps": self.forward_eps,
            "mode": self.mode,
            "active_eps": self.active_eps,
            "pe": self.pe,
            "ps": self.ps,
            "pe_hidden": self.pe_hidden,
            "lead": self.lead,
            "basis_note": self.basis_note,
            "basis_eps": self.basis_eps,
            "pe_scenarios": self.pe_scenarios,
            "ps_scenarios": self.ps_scenarios,
            "ps_role": self.ps_role,
            "pe_role": self.pe_role,
            "is_etf": self.is_etf,
            "is_financial": self.is_financial,
            "estimated_pe_river": self.estimated_pe_river,
            "peg": self.peg,
            "pe_bands": self.pe_bands,
            "ps_bands": self.ps_bands,
            "pe_pct": self.pe_pct,
            "ps_pct": self.ps_pct,
            "scenarios": self.scenarios,
            "river": self.river[-400:],
            "bias_label": self.bias_label,
            "bias_hex": self.bias_hex,
            "note": self.note,
            "market_cap": self.market_cap,
            "axis_start": self.axis_start,
            "wave_degree": self.wave_degree,
            "inference": "滾動推論，非買訊",
            "shown_pe": self.pe,
            "shown_ps": shown_ps,
            "pe_anomaly": self.pe_anomaly or None,
            "non_op_inflation_flag": bool(self.non_op_inflation_flag),
            "rev_drop_flag": bool(self.rev_drop_flag),
            "valuation_notes": list(self.valuation_notes or []),
            "industry": self.industry or None,
            "industry_chain": self.industry_chain or None,
            "shown_pb": self.shown_pb,
            "book_value_per_share": self.book_value_per_share,
            "ttm_rev_per_share_label": "每股營收（非每股淨值）",
            "field_labels": {
                "pe": "PE（本益比）",
                "ps": "PS（股價營收比）",
                "pb": "PB（股價淨值比）",
                "ttm_rev_per_share": "每股營收（非每股淨值）",
                "book_value_per_share": "每股淨值",
            },
            **self._band_payload(),
        }

    def _band_payload(self) -> Dict[str, Any]:
        if self.is_etf:
            return {
                "band_cheap_px": None,
                "band_fair_px": None,
                "band_expensive_px": None,
                "band_cheap_mult": None,
                "band_fair_mult": None,
                "band_expensive_mult": None,
                "band_label_zh": None,
                "comparison_basis": None,
                "peer_pe_list": [],
                "peer_median_pe": None,
                "peer_count": 0,
                "peer_sector_name": None,
                "etf_notice": self.etf_notice or "ETF 為一籃子成分股組合，不適用個股本益比與同業估值對照",
            }
        last = (self.river or [{}])[-1] if self.river else {}
        cheap = _f(last.get("band_cheap_px") if last else None) or _f(last.get("undervalue_px") if last else None)
        fair = _f(last.get("band_fair_px") if last else None) or _f(last.get("fair_px") if last else None)
        exp = _f(last.get("band_expensive_px") if last else None) or _f(last.get("elevated_px") if last else None)
        cheap_m = _f(last.get("band_cheap_mult") if last else None) or _f((self.pe_bands or {}).get("p25"))
        fair_m = _f(last.get("band_fair_mult") if last else None) or _f((self.pe_bands or {}).get("p50"))
        exp_m = _f(last.get("band_expensive_mult") if last else None) or _f((self.pe_bands or {}).get("p75"))
        if cheap is not None and fair is not None and exp is not None and not (cheap < fair < exp):
            px = _f(self.price)
            if px and cheap_m and fair_m and exp_m and cheap_m < fair_m < exp_m:
                base = px / float(self.pe) if self.pe else None
                if base and base > 0:
                    cheap, fair, exp = float(cheap_m) * base, float(fair_m) * base, float(exp_m) * base
        label = None
        px = _f(self.price)
        if px is not None and cheap is not None and fair is not None and exp is not None:
            if px <= cheap:
                label = "便宜"
            elif px >= exp:
                label = "昂貴"
            else:
                label = "合理"
        elif self.pe_pct is not None:
            if self.pe_pct <= 25:
                label = "便宜"
            elif self.pe_pct >= 75:
                label = "昂貴"
            else:
                label = "合理"
        return {
            "band_cheap_px": cheap,
            "band_fair_px": fair,
            "band_expensive_px": exp,
            "band_cheap_mult": cheap_m,
            "band_fair_mult": fair_m,
            "band_expensive_mult": exp_m,
            "band_label_zh": label,
            "comparison_basis": "依自身歷史分位評估，並提供同產業鏈個股 PE 橫向對照",
            "peer_pe_list": list(self.peer_pe_list or []),
            "peer_median_pe": self.peer_median_pe,
            "peer_count": int(self.peer_count or 0),
            "peer_sector_name": self.peer_sector_name or self.industry_chain or None,
            "etf_notice": None,
        }


def _apply_mode(view: ValuationRiverView, mode: str) -> ValuationRiverView:
    use_forward = mode == "forward"
    active = float(view.forward_eps if use_forward else view.ttm_eps)
    estimated = bool(use_forward and active > 0)
    pe = (view.price / active) if (view.price > 0 and active > 0) else None
    pe_anomaly = ""
    if pe is not None and not keep_pe(pe):
        pe_anomaly = "pe_out_of_range"
        pe = None
    pe_hidden = view.is_etf or active <= 0 or pe is None
    if view.is_etf:
        lead, pe_role, ps_role = "股價營收比主導", "hidden", "hidden"
        note = _ETF_NOTE
    elif pe_hidden:
        lead, pe_role = "股價營收比主導", "hidden"
        ps_role = "reference" if view.is_financial else "primary"
        note = "股價營收比主導"
    else:
        lead, pe_role = "本益比主導", "leads"
        ps_role = "reference" if view.is_financial else "co"
        note = "預估本益比" if estimated else "本益比主導"
    shown_pe = None if pe_hidden else pe
    peg = None if pe_hidden else peg_ratio(shown_pe, view.ttm_eps, view.forward_eps)
    pe_pct = None if shown_pe is None else rank_pct(view.pe_sample, shown_pe)
    if view.is_etf:
        used_eps, cycle_note = 0.0, ""
    else:
        used_eps, cycle_note = cycle_basis_eps(active if shown_pe is not None else 0.0, view.river)
    used_sps, sps_note = cycle_basis_ps(view.ttm_rev_per_share, view.river)
    pe_boxes, pe_cap = _scenario_track(view.price, used_eps, view.pe_bands, _PE_MULT_CAP)
    ps_boxes, ps_cap = _scenario_track(view.price, used_sps, view.ps_bands, _PS_MULT_CAP)
    scenarios = pe_boxes if shown_pe is not None else ps_boxes
    if used_eps > 0 and view.price > 0 and abs(used_eps - float(active or 0)) > 0.05 and not pe_hidden:
        shown_pe = view.price / used_eps
        if not keep_pe(shown_pe):
            shown_pe = None
            pe_hidden = True
            pe_anomaly = "pe_out_of_range"
            pe_pct = None
            lead, pe_role = "股價營收比主導", "hidden"
            ps_role = "reference" if view.is_financial else "primary"
        else:
            pe_pct = rank_pct(view.pe_sample, shown_pe)
    ps_pct = view.ps_pct
    if used_sps > 0 and view.price > 0 and abs(used_sps - float(view.ttm_rev_per_share or 0)) > 0.05:
        ps_pct = rank_pct(view.ps_sample, view.price / used_sps)
    cap_note = pe_cap or ps_cap
    basis_bits = [
        f"資料日 {view.as_of}" if view.as_of else "",
        f"近四季EPS {view.ttm_eps:.2f}" if view.ttm_eps else "近四季EPS —",
        f"採用EPS {used_eps:.2f}" if used_eps else "",
        f"每股營收 {view.ttm_rev_per_share:.2f}" if view.ttm_rev_per_share else "",
        f"採用每股營收 {used_sps:.2f}" if used_sps and abs(used_sps - view.ttm_rev_per_share) > 0.01 else "",
        cycle_note,
        sps_note,
        cap_note,
    ]
    basis_note = "｜".join(bit for bit in basis_bits if bit)
    bias_label, bias_hex = _seat_bias(view.price, scenarios, view.bias_label, view.bias_hex)
    river = view.river
    if estimated:
        river = []
        for row in view.river:
            px = float(row.get("px") or 0)
            river.append({
                "d": row.get("d"),
                "px": px,
                "pe": (px / active) if px > 0 else None,
                "ps": row.get("ps"),
                "estimated": True,
            })
    return replace(
        view,
        mode="forward" if use_forward else "ttm",
        active_eps=active,
        pe=shown_pe,
        pe_hidden=pe_hidden,
        lead=lead,
        pe_role=pe_role,
        ps_role=ps_role,
        basis_note=basis_note,
        basis_eps=used_eps,
        pe_scenarios=pe_boxes,
        ps_scenarios=ps_boxes,
        bias_label=bias_label,
        bias_hex=bias_hex,
        estimated_pe_river=estimated,
        peg=peg,
        pe_pct=pe_pct,
        ps_pct=ps_pct,
        scenarios=scenarios,
        note=note if view.is_etf or pe_hidden or estimated else view.note or note,
        river=river,
        pe_anomaly=pe_anomaly,
    )


_PE_MULT_CAP = 40.0
_PS_MULT_CAP = 12.0
_PRICE_CAP = 2.5


def cycle_basis_eps(eps: float, river: Sequence[Dict[str, Any]]) -> Tuple[float, str]:
    """景氣循環股的高峰 EPS 不再乘上景氣谷底的高本益比。"""
    if eps <= 0:
        return 0.0, "近四季虧損，不給本益比目標"
    samples: List[float] = []
    for row in river or ():
        try:
            pe = float(row.get("pe") or 0)
            px = float(row.get("px") or 0)
        except (TypeError, ValueError):
            continue
        if pe > 0 and px > 0:
            samples.append(px / pe)
    if len(samples) >= 8:
        med = float(statistics.median(samples))
        if med > 0 and eps > med * 2.0:
            return med, f"極端週期：近四季EPS {eps:.2f} 高於中位 {med:.2f}，目標改用中位EPS"
    return float(eps), ""


def cycle_basis_ps(sps: float, river: Sequence[Dict[str, Any]]) -> Tuple[float, str]:
    """營收也在高峰時，不用高峰每股營收去乘景氣谷底的高股價營收比。"""
    if sps <= 0:
        return 0.0, ""
    samples: List[float] = []
    for row in river or ():
        try:
            ps = float(row.get("ps") or 0)
            px = float(row.get("px") or 0)
        except (TypeError, ValueError):
            continue
        if ps > 0 and px > 0:
            samples.append(px / ps)
    if len(samples) >= 8:
        med = float(statistics.median(samples))
        if med > 0 and sps > med * 2.0:
            return med, f"極端週期：每股營收 {sps:.2f} 高於中位 {med:.2f}，目標改用中位每股營收"
    return float(sps), ""


def _seat_bias(
    price: float,
    boxes: Sequence[Dict[str, Any]],
    fallback_label: str,
    fallback_hex: str,
) -> Tuple[str, str]:
    """橫幅跟四情境同一套價。現價高於基準就不再寫低估。"""
    by = {str(box.get("name")): float(box.get("price") or 0) for box in boxes or ()}
    base = by.get("基準") or 0.0
    cons = by.get("保守") or 0.0
    bull = by.get("偏多") or 0.0
    if price <= 0 or base <= 0:
        return fallback_label, fallback_hex
    if cons and price < cons:
        return "低估觀察", "#F6C445"
    if price < base:
        return "低於基準", "#FFB74D"
    if bull and price < bull:
        return "高於基準", "#4CAF50"
    return "偏高", "#FF7043"


def _scenario_track(
    price: float,
    basis: float,
    bands: Dict[str, Optional[float]],
    mult_cap: float,
) -> Tuple[List[Dict[str, Any]], str]:
    names = (("保守", "p25"), ("基準", "p50"), ("偏多", "p75"), ("樂觀", "p95"))
    boxes: List[Dict[str, Any]] = []
    capped = False
    ceiling = float(price) * _PRICE_CAP if price > 0 else 0.0
    mults: List[float] = []
    for _name, key in names:
        raw = bands.get(key) if bands else None
        try:
            raw_f = float(raw) if raw else 0.0
        except (TypeError, ValueError):
            raw_f = 0.0
        mult = min(raw_f, mult_cap) if raw_f > 0 else 0.0
        if raw_f > mult_cap:
            capped = True
        mults.append(mult)
    if len(mults) == 4 and mults[3] > 0 and mults[2] >= mults[3] - 1e-9 and mults[3] > mults[1] > 0:
        mults[2] = mults[1] + (mults[3] - mults[1]) * 0.5
    for name, mult in zip((item[0] for item in names), mults):
        level = mult * float(basis) if basis > 0 and mult > 0 else 0.0
        if ceiling and level > ceiling:
            level = ceiling
            capped = True
        fill = max(0.0, min(1.0, price / level)) if level > 0 and price > 0 else 0.0
        gap = ((level - price) / price * 100.0) if level > 0 and price > 0 else None
        boxes.append({
            "name": name, "price": level, "progress": fill, "multiple": mult, "gap_pct": gap,
        })
    if len(boxes) == 4 and boxes[2]["price"] and boxes[3]["price"] and boxes[2]["price"] >= boxes[3]["price"] - 0.05:
        mid = (float(boxes[1]["price"]) + float(boxes[3]["price"])) / 2.0
        if boxes[1]["price"] < mid < boxes[3]["price"]:
            boxes[2]["price"] = mid
            boxes[2]["multiple"] = (mid / float(basis)) if basis else boxes[2]["multiple"]
            boxes[2]["gap_pct"] = ((mid - price) / price * 100.0) if price else None
    lo = boxes[0]["price"]
    hi = boxes[-1]["price"]
    span = max(0.0, min(1.0, (price - lo) / (hi - lo))) if hi > lo and price > 0 else 0.0
    for box in boxes:
        box["span"] = span
    note = "極端倍數已封頂" if capped else ""
    return boxes, note


def reprice(view: ValuationRiverView, price: float, *, mode: Optional[str] = None) -> ValuationRiverView:
    """只改記憶體裡的現價與倍數。不寫 sqlite。"""
    px = float(price or 0)
    closes = list(view.bias_closes)
    if closes:
        closes[-1] = px if px > 0 else closes[-1]
    label, hex_color = bias_from_closes(closes) if closes else (view.bias_label, view.bias_hex)
    rev_ps = (view.ttm_rev / view.shares) if view.shares > 0 and view.ttm_rev > 0 else 0.0
    ps = ps_ratio(px, view.shares, view.ttm_rev)
    nxt = replace(
        view,
        price=px,
        ps=ps if keep_ps(ps) or ps is None else ps,
        ps_pct=rank_pct(view.ps_sample, ps) if keep_ps(ps) else rank_pct(view.ps_sample, ps),
        ttm_rev_per_share=rev_ps,
        market_cap=px * view.shares if px > 0 and view.shares > 0 else 0.0,
        bias_label=label,
        bias_hex=hex_color,
        bias_closes=tuple(closes),
    )
    if nxt.ps is not None and not keep_ps(nxt.ps):
        nxt = replace(nxt, ps=None, ps_pct=None)
    return _apply_mode(nxt, mode or view.mode)


def _ttm_eps_asof(quarters: Sequence[Dict[str, Any]], day: str) -> float:
    singles = [q for q in quarters if q.get("end") and q["end"] <= day and q.get("eps") is not None]
    if not singles:
        return 0.0
    return float(sum(float(q["eps"]) for q in singles[-4:]))


def _empty(sid: str, **kw: Any) -> ValuationRiverView:
    base = ValuationRiverView(stock_id=str(sid))
    if kw:
        base = replace(base, **kw)
    return base


def _load_forward(conn: sqlite3.Connection, sid: str) -> float:
    if not _table(conn, "forward_eps"):
        return 0.0
    row = conn.execute(
        "SELECT eps FROM forward_eps WHERE stock_id=? ORDER BY as_of DESC LIMIT 1",
        (sid,),
    ).fetchone()
    if not row:
        return 0.0
    return float(row[0] or 0)


def _load_capital(conn: sqlite3.Connection, sid: str) -> Optional[float]:
    if not _table(conn, "stocks"):
        return None
    cols = _cols(conn, "stocks")
    have = [c for c in ("shares", "capital_twd") if c in cols]
    if not have or "stock_id" not in cols:
        return None
    row = conn.execute(f"SELECT {', '.join(have)} FROM stocks WHERE stock_id=?", (sid,)).fetchone()
    if not row:
        return None
    data = {have[i]: row[i] for i in range(len(have))}
    shares = _f(data.get("shares"))
    if shares and shares > 0:
        return shares
    cap = _f(data.get("capital_twd"))
    if cap and cap > 0:
        return cap / 10.0
    return None


_VAL_CACHE: Dict[str, tuple] = {}


def cached_valuation(db_path: str, stock_id: str, *, ttl: float = 60.0) -> ValuationRiverView:
    """同一檔短時間重用記憶體裡的河流，/tick 只重算現價。"""
    import time

    key = f"{db_path}|{stock_id}"
    now = time.monotonic()
    hit = _VAL_CACHE.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    view = build_valuation(db_path, stock_id, persist=False)
    _VAL_CACHE[key] = (now, view)
    return view


def build_valuation(
    db_path: str,
    stock_id: str,
    *,
    as_of: str = "",
    mode: str = "ttm",
    forward_eps: Optional[float] = None,
    previous_shares: Optional[float] = None,
    persist: bool = False,
) -> ValuationRiverView:
    sid = str(stock_id)
    try:
        with ro_connect(db_path) as conn:
            view = _build_from_conn(
                conn, sid, as_of=as_of, mode=mode,
                forward_eps=forward_eps, previous_shares=previous_shares,
            )
    except sqlite3.Error:
        return _empty(sid, note="資料不足")
    if persist:
        save_bands(db_path, view)
    return view


def _build_from_conn(
    conn: sqlite3.Connection,
    sid: str,
    *,
    as_of: str,
    mode: str,
    forward_eps: Optional[float],
    previous_shares: Optional[float],
) -> ValuationRiverView:
    industry = name = asset = market = ""
    chain = _load_industry_chain(conn, sid)
    if _table(conn, "stock_universe"):
        cols = _cols(conn, "stock_universe")
        want = [c for c in ("stock_name", "market_type", "asset_type", "industry") if c in cols]
        if want and "stock_id" in cols:
            row = conn.execute(
                f"SELECT {', '.join(want)} FROM stock_universe WHERE stock_id=?",
                (sid,),
            ).fetchone()
            if row:
                data = {want[i]: row[i] for i in range(len(want))}
                name = str(data.get("stock_name") or "")
                market = str(data.get("market_type") or "")
                asset = str(data.get("asset_type") or "")
                industry = str(data.get("industry") or "")
    etf = _is_etf(sid, asset, name)
    financial = _is_financial(industry, name)
    if etf:
        label, color = BIAS_STEPS[4]
        return _empty(
            sid, is_etf=True, is_financial=financial, note=_ETF_NOTE,
            lead="股價營收比主導", pe_hidden=True, pe_role="hidden", ps_role="hidden",
            bias_label=label, bias_hex=color,
            valuation_notes=valuation_notes(industry=industry, pe=None, is_etf=True, chain=chain),
            industry=industry, industry_chain=chain,
            peer_pe_list=[], peer_median_pe=None, peer_count=0, peer_sector_name=chain,
            etf_notice="ETF 為一籃子成分股組合，不適用個股本益比與同業估值對照",
        )
    income_rows: List[Dict[str, Any]] = []
    if _table(conn, "quarterly_income"):
        icols = _cols(conn, "quarterly_income")
        iwant = [c for c in ("year", "season", "eps", "net_income", "operating_income", "revenue") if c in icols]
        if iwant:
            income_rows = [dict(r) for r in conn.execute(
                f"SELECT {', '.join(iwant)} FROM quarterly_income WHERE stock_id=? ORDER BY year, season",
                (sid,),
            )]
    months: List[Dict[str, Any]] = []
    if _table(conn, "monthly_revenue"):
        mcols = _cols(conn, "monthly_revenue")
        mwant = [c for c in ("yyyymm", "revenue", "mom_pct") if c in mcols]
        if mwant:
            months = [dict(r) for r in conn.execute(
                f"SELECT {', '.join(mwant)} FROM monthly_revenue WHERE stock_id=?",
                (sid,),
            )]
    emerging = _is_emerging(market)
    prices: List[Tuple[str, float, float]] = []
    if emerging and _table(conn, "emerging_quotes"):
        for row in conn.execute(
            "SELECT date, avg_price, close, volume FROM emerging_quotes WHERE stock_id=? ORDER BY date",
            (sid,),
        ):
            day = ymd(row[0])
            px = _f(row[1]) or 0.0
            if len(day) == 8 and px > 0:
                prices.append((day, px, float(row[3] or 0)))
    elif _table(conn, "daily_quotes"):
        for row in conn.execute(
            "SELECT date, close, volume FROM daily_quotes WHERE stock_id=? ORDER BY date",
            (sid,),
        ):
            day = ymd(row[0])
            px = _f(row[1]) or 0.0
            if len(day) == 8 and px > 0:
                prices.append((day, px, float(row[2] or 0)))
    quarters = restore_quarters(income_rows)
    axis = quarters[0]["end"] if quarters else ""
    stamp = as_of or (prices[-1][0] if prices else "")
    window_px = 0.0
    if prices:
        cand = [row for row in prices if (not stamp or row[0] <= stamp)]
        window_px = cand[-1][1] if cand else prices[-1][1]
    shares = sane_share_count(
        resolve_shares(quarters, _load_capital(conn, sid), previous_shares),
        window_px,
    ) or 0.0
    fwd = float(forward_eps) if forward_eps is not None else _load_forward(conn, sid)
    window = [row for row in prices if (not stamp or row[0] <= stamp)]
    if stamp:
        window = [row for row in window if within_about_five_years(row[0], stamp)]
    if axis:
        window = [row for row in window if row[0] >= axis]
    pe_sample: List[float] = []
    ps_sample: List[float] = []
    river: List[Dict[str, Any]] = []
    for day, px, _vol in window:
        eps = _ttm_eps_asof(quarters, day)
        rev = revenue_yuan(ttm_revenue(months, day))
        pe = (px / eps) if eps > 0 else None
        ps = ps_ratio(px, shares, rev)
        if keep_pe(pe):
            pe_sample.append(float(pe))
        else:
            pe = None
        if keep_ps(ps):
            ps_sample.append(float(ps))
        else:
            ps = None
        if pe is None and ps is None:
            continue
        river.append({"d": day, "px": px, "pe": pe, "ps": ps})
    pe_bands = bands_of(pe_sample)
    ps_bands = bands_of(ps_sample)
    river = enrich_river_bands(river, pe_bands, ps_bands)
    last_px = window[-1][1] if window else (prices[-1][1] if prices else 0.0)
    last_day = window[-1][0] if window else stamp
    ttm_eps = _ttm_eps_asof(quarters, last_day or stamp or "99991231")
    ttm_rev = revenue_yuan(ttm_revenue(months, last_day or stamp or "999912"))
    rev_ps = (ttm_rev / shares) if shares > 0 and ttm_rev > 0 else 0.0
    closes = tuple(px for _, px, _ in (window or prices)[-61:])
    label, color = bias_from_closes(closes)
    ps_now = ps_ratio(last_px, shares, ttm_rev)
    if not keep_ps(ps_now):
        ps_now = None
    flag_day = last_day or stamp
    official_pb = _load_official_pb(conn, sid, flag_day)
    book_value = None
    if official_pb and last_px > 0:
        book_value = last_px / float(official_pb)
    view = ValuationRiverView(
        stock_id=sid,
        as_of=flag_day,
        price=last_px,
        shares=float(shares or 0),
        ttm_eps=ttm_eps,
        ttm_rev=ttm_rev,
        ttm_rev_per_share=rev_ps,
        forward_eps=fwd,
        is_etf=False,
        is_financial=financial,
        pe_bands=pe_bands,
        ps_bands=ps_bands,
        ps=ps_now,
        ps_pct=rank_pct(ps_sample, ps_now),
        river=river,
        bias_label=label,
        bias_hex=color,
        market_cap=last_px * float(shares or 0),
        axis_start=axis,
        pe_sample=tuple(pe_sample),
        ps_sample=tuple(ps_sample),
        bias_closes=closes,
        note="滾動推論，非買訊",
        non_op_inflation_flag=non_op_inflation_flag(income_rows, flag_day),
        rev_drop_flag=rev_drop_flag(months, income_rows, flag_day),
        industry=industry,
        industry_chain=chain,
        shown_pb=official_pb,
        book_value_per_share=book_value,
    )
    out = _apply_mode(view, mode)
    peers, med, pcount, psector = _load_peer_pe_table(
        conn, sid, chain, flag_day, is_etf=False,
    )
    return replace(
        out,
        valuation_notes=valuation_notes(industry=industry, pe=out.pe, is_etf=False, chain=chain),
        industry=industry,
        industry_chain=chain,
        shown_pb=official_pb,
        book_value_per_share=book_value,
        peer_pe_list=peers,
        peer_median_pe=med,
        peer_count=pcount,
        peer_sector_name=psector,
    )


def ensure_bands_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS valuation_history_bands (
            stock_id TEXT NOT NULL,
            as_of TEXT NOT NULL,
            pe_p5 REAL, pe_p25 REAL, pe_p50 REAL, pe_p75 REAL, pe_p95 REAL,
            ps_p5 REAL, ps_p25 REAL, ps_p50 REAL, ps_p75 REAL, ps_p95 REAL,
            ttm_eps REAL, ttm_rev_per_share REAL, forward_eps REAL,
            river_series_json TEXT, is_etf INTEGER, is_financial INTEGER,
            PRIMARY KEY (stock_id, as_of)
        )
        """
    )


def save_bands(db_path: str, view: ValuationRiverView) -> None:
    assert_writable(db_path)
    conn = sqlite3.connect(db_path)
    try:
        ensure_bands_table(conn)
        pb, sb = view.pe_bands, view.ps_bands
        conn.execute(
            """
            INSERT INTO valuation_history_bands (
                stock_id, as_of, pe_p5, pe_p25, pe_p50, pe_p75, pe_p95,
                ps_p5, ps_p25, ps_p50, ps_p75, ps_p95,
                ttm_eps, ttm_rev_per_share, forward_eps, river_series_json,
                is_etf, is_financial
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(stock_id, as_of) DO UPDATE SET
                pe_p5=excluded.pe_p5, pe_p25=excluded.pe_p25, pe_p50=excluded.pe_p50,
                pe_p75=excluded.pe_p75, pe_p95=excluded.pe_p95,
                ps_p5=excluded.ps_p5, ps_p25=excluded.ps_p25, ps_p50=excluded.ps_p50,
                ps_p75=excluded.ps_p75, ps_p95=excluded.ps_p95,
                ttm_eps=excluded.ttm_eps, ttm_rev_per_share=excluded.ttm_rev_per_share,
                forward_eps=excluded.forward_eps, river_series_json=excluded.river_series_json,
                is_etf=excluded.is_etf, is_financial=excluded.is_financial
            """,
            (
                view.stock_id, view.as_of or "",
                pb.get("p5"), pb.get("p25"), pb.get("p50"), pb.get("p75"), pb.get("p95"),
                sb.get("p5"), sb.get("p25"), sb.get("p50"), sb.get("p75"), sb.get("p95"),
                view.ttm_eps, view.ttm_rev_per_share, view.forward_eps,
                json.dumps(view.river[-400:], ensure_ascii=False),
                1 if view.is_etf else 0, 1 if view.is_financial else 0,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def compact_valuation(view: ValuationRiverView) -> Dict[str, Any]:
    """掛在 /tick 上的倍數。沒有河流序列，維持 JSON 很小。"""
    return {
        "pe": view.pe,
        "ps": view.ps,
        "pe_pct": view.pe_pct,
        "ps_pct": view.ps_pct,
        "lead": view.lead,
        "pe_hidden": view.pe_hidden,
        "bias_label": view.bias_label,
        "bias_hex": view.bias_hex,
        "peg": view.peg,
        "estimated_pe_river": view.estimated_pe_river,
        "is_etf": view.is_etf,
    }
