"""ChartPayload 共用讀出：處置點時、測距錨、確認價、防守階梯、週線背景。

只讀已載入的日 K 與單一真相，不改 daily_quotes，不寫個股特判。
"""
from __future__ import annotations

import logging
import math
import re
import sqlite3
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd

from fib_projection_engine import fib_projection_engine
from wave_price_basis import round_tw_tick

logger = logging.getLogger(__name__)

PRICE_BASIS_NOTE = (
    "結構／波浪／型態／均線／Fib 測距／overlay_segments 皆採截至當日 T 之點時前復權還原價（adj）；"
    "現價／漲跌停／掛單參考／60 日爆量區顯示採原始價（raw）；"
    "除權息後 20 個交易日填息觀察窗強制並列還原與原始雙口徑與價差。"
)
INDEX_IDS = {"TWII", "OTC", "TWOII", "^TWII", "INDEX"}


def _ymd(value: Any) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())[:8]


def _tick(value: Any, market: str = "") -> Optional[float]:
    try:
        px = float(value)
    except (TypeError, ValueError):
        return None
    if px <= 0 or px != px:
        return None
    out = float(round_tw_tick(px, market=market))
    return out if out > 0 else None


def is_index_symbol(symbol: str) -> bool:
    return str(symbol or "").strip().upper() in INDEX_IDS


def lookup_disposition_pit(symbol: str, as_of: str, db_path: str) -> Dict[str, Any]:
    """點時處置：只認 start_ymd <= as_of <= end_ymd。T+1 才開始的列不影響 T。"""
    empty = {
        "is_disposition": False,
        "start_date": None,
        "end_date": None,
        "match_interval_min": None,
        "reason": None,
        "post_disposition_day": 0,
    }
    day = _ymd(as_of)
    sid = str(symbol or "").strip()
    if not day or not sid or not db_path or is_index_symbol(sid):
        return empty
    rows: List[Tuple[Any, ...]] = []
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            try:
                rows = con.execute(
                    "SELECT start_ymd, end_ymd, interval_min, measure FROM disposition_notices WHERE stock_id=?",
                    (sid,),
                ).fetchall()
            except sqlite3.Error as exc:
                logger.warning("處置點時 disposition_notices 讀取失敗 sid=%s as_of=%s：%s", sid, day, exc)
                rows = []
            have = {(_ymd(a), _ymd(b)) for a, b, _i, _m in rows}
            try:
                for a, b, _z, title in con.execute(
                    "SELECT start_ymd, end_ymd, 0, title FROM recovery_punish WHERE stock_id=? AND kind='punish'",
                    (sid,),
                ):
                    key = (_ymd(a), _ymd(b))
                    if key[0] and key not in have:
                        rows.append((a, b, 0, title))
            except sqlite3.Error as exc:
                logger.info("處置點時 recovery_punish 備援不可用 sid=%s：%s", sid, exc)
        finally:
            con.close()
    except sqlite3.Error as exc:
        logger.warning("處置點時連線失敗 sid=%s as_of=%s：%s", sid, day, exc)
        return empty
    hits = [r for r in rows if _ymd(r[0]) and _ymd(r[0]) <= day <= _ymd(r[1])]
    if hits:
        start, end, interval, measure = max(hits, key=lambda r: (int(r[2] or 0), _ymd(r[0])))
        return {
            "is_disposition": True,
            "start_date": _ymd(start),
            "end_date": _ymd(end),
            "match_interval_min": int(interval or 0) or None,
            "reason": str(measure or "") or None,
            "post_disposition_day": 0,
        }
    ended = [r for r in rows if _ymd(r[1]) and _ymd(r[1]) < day]
    if not ended:
        return empty
    start, end, interval, measure = max(ended, key=lambda r: _ymd(r[1]))
    post = 0
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            days = [
                _ymd(r[0])
                for r in con.execute(
                    "SELECT DISTINCT date FROM daily_quotes WHERE stock_id=? AND date>? AND date<=? ORDER BY date",
                    (sid, _ymd(end), day),
                )
            ]
        finally:
            con.close()
        post = len([d for d in days if d])
    except sqlite3.Error:
        post = 0
    if 1 <= post <= 3:
        return {
            "is_disposition": False,
            "start_date": _ymd(start),
            "end_date": _ymd(end),
            "match_interval_min": int(interval or 0) or None,
            "reason": str(measure or "") or None,
            "post_disposition_day": post,
        }
    return empty


def disposition_volume_stats(df: pd.DataFrame, info: Dict[str, Any]) -> Dict[str, Optional[float]]:
    """處置自身均量比 dvr，以及相對處置前 20 日均量的 shrink。算不出就 null。"""
    if df is None or df.empty or not info.get("is_disposition"):
        return {"dvr": None, "shrink": None}
    start = _ymd(info.get("start_date"))
    dates = df["date"].map(_ymd) if "date" in df.columns else pd.Series([""] * len(df))
    vol = df["volume"].astype(float)
    in_win = [i for i, d in enumerate(dates) if start and start <= d <= _ymd(df["date"].iloc[-1])]
    pre = [i for i, d in enumerate(dates) if start and d < start]
    last = float(vol.iloc[-1] or 0)
    dvr = None
    shrink = None
    if in_win:
        base = [float(vol.iloc[i]) for i in in_win[:-1] if float(vol.iloc[i]) > 0]
        if base:
            dvr = last / (sum(base) / len(base))
    if len(pre) >= 5:
        prev = [float(vol.iloc[i]) for i in pre[-20:]]
        avg = sum(prev) / len(prev)
        if avg > 0:
            shrink = last / avg
    return {"dvr": None if dvr is None else round(dvr, 4), "shrink": None if shrink is None else round(shrink, 4)}


def detect_post_break(df: pd.DataFrame) -> Dict[str, Any]:
    """上升支撐跌破後追蹤收回。連 2 日收盤站回就解除；只站回 1 日標收回觀察。"""
    out = {"active": False, "broken_level": None, "bars_since": None, "reclaim_days": 0, "phase": None}
    if df is None or len(df) < 30:
        return out
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    n = len(df)
    # 破位當日往回算，第 1–5 個交易日都留在過渡態；支撐取破位前 7 根低點。
    for end in range(n - 1, max(n - 7, 12) - 1, -1):
        support = float(low.iloc[end - 7:end].min())
        if float(close.iloc[end]) < support:
            bars_since = (n - 1) - end
            if bars_since > 5:
                return out
            reclaim = 0
            for j in range(n - 1, end, -1):
                if float(close.iloc[j]) >= support:
                    reclaim += 1
                else:
                    break
            if reclaim >= 2:
                out.update({"active": False, "broken_level": support, "bars_since": bars_since, "reclaim_days": reclaim, "phase": "released"})
                return out
            phase = "reclaim_watch" if reclaim == 1 else "undecided"
            out.update({"active": True, "broken_level": support, "bars_since": bars_since, "reclaim_days": reclaim, "phase": phase})
            return out
    return out


def evaluate_c_follow(df: pd.DataFrame) -> Dict[str, Any]:
    """C 後分流三關。任一關無法用已收盤柱證實，就維持反彈 C 波。"""
    flags = {"clean_five": False, "volume_break": False, "pullback_three_holds": False}
    if df is None or len(df) < 40:
        return flags
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    vol = df["volume"].astype(float)
    # 近段低點之後的反彈。
    c_idx = int(low.iloc[-25:].idxmin()) if len(df) >= 25 else int(low.idxmin())
    after = df.loc[c_idx:]
    if len(after) < 8:
        return flags
    # ① 反彈段內部高低交替至少走出可數的推動，且第 4 段低點不回到起漲低點之上的重疊區：用收盤創新高次數近似，不足 5 個轉折就不算乾淨 5 波。
    turns = 0
    direction = 0
    prev = float(after["close"].iloc[0])
    for px in after["close"].astype(float).iloc[1:]:
        step = 1 if px > prev else (-1 if px < prev else 0)
        if step and step != direction:
            turns += 1
            direction = step
        prev = px
    flags["clean_five"] = turns >= 5 and float(after["low"].min()) >= float(low.loc[c_idx]) - 1e-9
    decline_high = float(high.iloc[max(0, c_idx - 20):c_idx + 1].max())
    decline_low = float(low.loc[c_idx])
    fib = decline_low + (decline_high - decline_low) * 0.618
    avg5 = float(vol.iloc[-6:-1].mean() or 0)
    flags["volume_break"] = float(close.iloc[-1]) > decline_high and float(close.iloc[-1]) > fib and avg5 > 0 and float(vol.iloc[-1]) > avg5 * 1.3
    # ③ 上漲後第一段回撤：近 4 根收低、量縮、低點仍高於反彈起點。
    if len(df) >= 6:
        pull = close.iloc[-4:]
        flags["pullback_three_holds"] = (
            float(pull.iloc[-1]) < float(pull.iloc[0])
            and float(vol.iloc[-3:].mean()) < float(vol.iloc[-8:-3].mean() or 1)
            and float(low.iloc[-4:].min()) > decline_low
            and flags["volume_break"]
        )
    return flags


def _pivot_price(piv: Any) -> Optional[float]:
    try:
        px = float(getattr(piv, "price", None))
    except (TypeError, ValueError):
        return None
    return px if px > 0 else None


def wave_leg(res: Any, close: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """從主浪轉折取最近一段可測距的腿，不用全窗高低點。"""
    pivots = list(getattr(res, "major_pivots", None) or [])
    pts = []
    for lab, piv in pivots:
        px = _pivot_price(piv)
        if px is None:
            continue
        pts.append((str(lab), px, int(getattr(piv, "idx", 0) or 0)))
    if len(pts) < 2:
        return None
    # W5：有 (1) 與 (4) 時，用第 1 浪長度從第 4 浪錨點外推。
    labels = {lab: px for lab, px, _ in pts}
    w1_end = next((px for lab, px, _ in pts if lab.startswith("(1)") or lab == "1"), None)
    w0 = next((px for lab, px, _ in pts if lab.startswith("(0)") or lab in {"0", "起"}), None)
    w4 = next((px for lab, px, _ in pts if lab.startswith("(4)")), None)
    w3 = next((px for lab, px, _ in pts if lab.startswith("(3)")), None)
    w2 = next((px for lab, px, _ in pts if lab.startswith("(2)")), None)
    bull = w1_end >= w0 if (w0 and w1_end) else str(getattr(res, "direction", "") or "") != "bear"
    last = close
    if last is None:
        last = getattr(res, "close", None)
    try:
        last_px = float(last) if last is not None else None
    except (TypeError, ValueError):
        last_px = None
    if w0 and w1_end and w4:
        passed = bool(
            w3 is not None and last_px is not None
            and ((bull and last_px > w3) or ((not bull) and last_px < w3))
        )
        # 已過 (3)：腿是第 1 浪。未過：腿是 (0→3) 全推幅。W3 長度只拿來在短於 W1 時封頂。
        leg_end = w1_end if passed or w3 is None else w3
        return {
            "leg_start": w0,
            "leg_end": leg_end,
            "anchor": w4,
            "bull": bull,
            "family": "w5_equal",
            "w1_span": abs(w1_end - w0),
            "w3_span": None if w3 is None or w2 is None else abs(w3 - w2),
            "w5_passed_w3": passed,
        }
    a, b = pts[-2], pts[-1]
    return {
        "leg_start": a[1],
        "leg_end": b[1],
        "anchor": b[1],
        "bull": b[1] >= a[1],
        "family": "swing_equal",
        "w1_span": None,
        "w3_span": None,
        "w5_passed_w3": True,
    }


def wave_structure_anchors(res: Any, close: Optional[float]) -> Optional[Dict[str, Any]]:
    """主浪 (4) 當防守、其前的 (1) 當失效，與 support_ladder 的 wave_anchor／structure_floor 同源。

    只收多方排序 (0) < (1) <= (4) <= 收盤；(4) 已被收盤跌破或 1-4 重疊就視為無效，回 None。
    """
    try:
        last = float(close)
    except (TypeError, ValueError):
        return None
    pts = []
    for lab, piv in list(getattr(res, "major_pivots", None) or []):
        px = _pivot_price(piv)
        if px is not None:
            pts.append((str(lab), px, int(getattr(piv, "idx", 0) or 0)))
    k4 = next((k for k in range(len(pts) - 1, -1, -1) if pts[k][0].startswith("(4)")), None)
    if k4 is None:
        return None
    k1 = next((k for k in range(k4 - 1, -1, -1) if pts[k][0].startswith("(1)")), None)
    if k1 is None:
        return None
    k0 = next((k for k in range(k1 - 1, -1, -1) if pts[k][0].startswith("(0)")), None)
    w4, w1 = pts[k4][1], pts[k1][1]
    if k0 is not None and not pts[k0][1] < w1:
        return None
    if not (w1 <= w4 <= last):
        return None
    return {
        "defense": w4,
        "invalidation": w1,
        "defense_idx": pts[k4][2],
        "invalidation_idx": pts[k1][2],
        "source": "wave_structure",
    }


def _ordered_leg(high: pd.Series, low: pd.Series, *, bull: bool) -> Optional[Tuple[Any, Any]]:
    """視窗內起點早於終點、幅度最大的一段，回傳 (起點索引, 終點索引)。"""
    both = pd.concat({"h": high, "l": low}, axis=1, join="inner")
    first = list(both["l"] if bull else both["h"])
    second = list(both["h"] if bull else both["l"])
    sign = 1.0 if bull else -1.0
    best, pair, head = 0.0, None, 0
    for i in range(1, len(both)):
        if sign * (first[head] - first[i - 1]) > 0:
            head = i - 1
        span = sign * (second[i] - first[head])
        if span > best:
            best, pair = span, (both.index[head], both.index[i])
    return pair


def recent_swing_leg(df: pd.DataFrame, *, bull: bool) -> Optional[Dict[str, Any]]:
    """最近一段擺盪腿，起點一定不晚於終點；找不到順向的一段就回 None。"""
    return _swing_span(df, bull=bull, ordered=True)


def _range_span(df: pd.DataFrame, *, bull: bool) -> Optional[Dict[str, Any]]:
    """目標推估用的測距幅度：近 20 根高低反序時沿用區間寬度，不附日期。"""
    span = _swing_span(df, bull=bull, ordered=False)
    if span and span["start_date"] and span["end_date"] and span["start_date"] > span["end_date"]:
        return {**span, "start_date": None, "end_date": None}
    return span


def _swing_span(df: pd.DataFrame, *, bull: bool, ordered: bool) -> Optional[Dict[str, Any]]:
    if df is None or len(df) < 15:
        return None
    close = pd.to_numeric(df["close"], errors="coerce") if "close" in df.columns else pd.Series(dtype=float)
    high = pd.to_numeric(df["high"], errors="coerce") if "high" in df.columns else close.copy()
    low = pd.to_numeric(df["low"], errors="coerce") if "low" in df.columns else close.copy()
    if close is not None and len(close):
        high = high.fillna(close)
        low = low.fillna(close)
    high = high.dropna()
    low = low.dropna()
    if high.empty or low.empty:
        return None
    look = min(len(df), len(high), len(low), 60)
    window_h = high.iloc[-look:]
    window_l = low.iloc[-look:]
    if window_h.empty or window_l.empty or window_h.isna().all() or window_l.isna().all():
        return None
    try:
        hi_i = int(window_h.idxmax())
        lo_i = int(window_l.idxmin())
    except (ValueError, KeyError, TypeError):
        return None
    if ordered and (lo_i >= hi_i if bull else hi_i >= lo_i):
        near_h, near_l = high.iloc[-20:], low.iloc[-20:]
        near_hi_i, near_lo_i = near_h.index.get_loc(near_h.idxmax()), near_l.index.get_loc(near_l.idxmin())
        if (near_lo_i > near_hi_i) if bull else (near_hi_i > near_lo_i):
            pair = _ordered_leg(near_h, near_l, bull=bull)
            if pair is None:
                return None
            lo_i, hi_i = pair if bull else pair[::-1]
    try:
        if bull:
            # 最近一段上漲：低點在高點之前才用；否則用近 20 根低到高。
            if lo_i < hi_i:
                start, end = float(low.loc[lo_i]), float(high.loc[hi_i])
            else:
                start, end = float(low.iloc[-20:].min()), float(high.iloc[-20:].max())
            anchor = float(low.iloc[-10:].min())
        else:
            if hi_i < lo_i:
                start, end = float(high.loc[hi_i]), float(low.loc[lo_i])
            else:
                start, end = float(high.iloc[-20:].max()), float(low.iloc[-20:].min())
            anchor = float(high.iloc[-10:].max())
    except (ValueError, KeyError, TypeError):
        return None
    if start <= 0 or end <= 0 or abs(end - start) / max(start, 1e-9) < 0.01:
        return None
    start_date = end_date = ""
    if "date" in getattr(df, "columns", []):
        try:
            if bull and lo_i < hi_i:
                start_date, end_date = _ymd(df.loc[lo_i, "date"]), _ymd(df.loc[hi_i, "date"])
            elif (not bull) and hi_i < lo_i:
                start_date, end_date = _ymd(df.loc[hi_i, "date"]), _ymd(df.loc[lo_i, "date"])
            else:
                # 日期必須是實際創出該高／低價的那一天。
                near_lo = _ymd(df.loc[low.iloc[-20:].idxmin(), "date"])
                near_hi = _ymd(df.loc[high.iloc[-20:].idxmax(), "date"])
                start_date, end_date = (near_lo, near_hi) if bull else (near_hi, near_lo)
        except (ValueError, KeyError, TypeError, IndexError):
            start_date = end_date = ""
    return {
        "leg_start": start, "leg_end": end, "anchor": anchor, "bull": bull,
        "family": "swing_equal", "w1_span": None, "w3_span": None, "w5_passed_w3": True,
        "start_date": start_date or None, "end_date": end_date or None,
    }


BEAR_TARGET_MAX_DROP = 0.50
TARGET_RR_MIN = 0.25


def _sanitize_targets(
    rows: List[Dict[str, Any]], *, close: float, side: Optional[str], invalidation: Optional[float], market: str,
    confirm_px: Optional[float] = None, leg_span: Optional[float] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """空方等幅腿比錨點還長時，線性外推會落到現價一半以下甚至負值；整組改用同腿百分比幅度（對數），仍失真就不出。

    出口保證多方 close < t1 < t2、空方 t2 < t1 < close；給了確認價時再保證多方 t1 >= 確認、空方 t1 <= 確認。
    回報倒置與報酬風險比過低。
    """
    flags: List[str] = []
    if side not in ("bull", "bear") or close <= 0:
        return list(rows), flags
    floor = close * (1.0 - BEAR_TARGET_MAX_DROP)
    distorted = side == "bear" and any(
        r.get("status") != "reached" and float(r.get("target_px") or 0) < floor for r in rows
    )
    kept: List[Dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        if distorted and item.get("status") != "reached":
            log_px = _tick(item.get("log_target"), market)
            lin_px = float(item.get("target_px") or 0)
            if log_px is not None and floor <= log_px < close:
                item["target_px"] = log_px
                item["linear_target"] = log_px
                item["projection_basis"] = "log_proportional"
                item["rr_ratio"] = _rr(close, log_px, invalidation, bull=False)
                flags.append("target_projection_capped")
            elif not (floor <= lin_px < close):
                flags.append("target_projection_dropped")
                continue
        kept.append(item)
    open_rows = [r for r in kept if r.get("status") != "reached"]
    done_rows = [r for r in kept if r.get("status") == "reached"]
    if any((side == "bull" and float(r["target_px"]) <= close) or (side == "bear" and float(r["target_px"]) >= close) for r in open_rows):
        flags.append("target_inverted")
        open_rows = [r for r in open_rows if (side == "bull" and float(r["target_px"]) > close) or (side == "bear" and float(r["target_px"]) < close)]
    open_rows.sort(key=lambda r: float(r["target_px"]), reverse=(side == "bear"))
    uniq: List[Dict[str, Any]] = []
    for row in open_rows:
        if uniq and abs(float(uniq[-1]["target_px"]) - float(row["target_px"])) < 1e-9:
            continue
        uniq.append(row)
    uniq, confirm_flag = _calibrate_to_confirm(
        uniq, close=close, side=side, confirm_px=confirm_px, leg_span=leg_span,
        invalidation=invalidation, market=market,
    )
    if confirm_flag:
        flags.append(confirm_flag)
    if side == "bear" and uniq:
        recapped: List[Dict[str, Any]] = []
        for row in uniq:
            item = dict(row)
            px = float(item.get("target_px") or 0)
            if item.get("status") == "reached" or (floor <= px < close):
                recapped.append(item)
                continue
            log_px = _tick(item.get("log_target"), market)
            if log_px is not None and floor <= log_px < close:
                item["target_px"] = log_px
                item["linear_target"] = log_px
                item["projection_basis"] = "log_proportional"
                item["rr_ratio"] = _rr(close, log_px, invalidation, bull=False)
                flags.append("target_projection_capped")
                recapped.append(item)
            else:
                flags.append("target_projection_dropped")
        uniq = recapped
    if uniq:
        rr = uniq[0].get("rr_ratio")
        if rr is not None and float(rr) < TARGET_RR_MIN:
            flags.append("target_rr_too_low")
    return done_rows + uniq, list(dict.fromkeys(flags))


CONFIRM_EXT_RATIOS = (0.618, 1.000, 1.272)


def _calibrate_to_confirm(
    rows: List[Dict[str, Any]],
    *,
    close: float,
    side: str,
    confirm_px: Optional[float],
    leg_span: Optional[float],
    invalidation: Optional[float],
    market: str,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """目標 1 不得在確認價之前到：多方 t1 >= 確認、空方 t1 <= 確認。
    落在確認價內側的列移除；剩不到兩列時，以確認價加前波幅 0.618／1.000／1.272 補足。"""
    try:
        conf = float(confirm_px) if confirm_px is not None else None
    except (TypeError, ValueError):
        conf = None
    if conf is None or conf <= 0 or not rows:
        return rows, None
    bull = side == "bull"
    if (bull and conf <= close) or ((not bull) and conf >= close):
        return rows, None
    beyond = [r for r in rows if (float(r["target_px"]) >= conf if bull else float(r["target_px"]) <= conf)]
    if len(beyond) == len(rows) and len(beyond) >= 2:
        return rows, None
    try:
        span = abs(float(leg_span)) if leg_span is not None else 0.0
    except (TypeError, ValueError):
        span = 0.0
    if len(beyond) < 2 and span > 0:
        template = dict(rows[0])
        seen = {float(r["target_px"]) for r in beyond}
        floor = close * (1.0 - BEAR_TARGET_MAX_DROP)
        for ratio in CONFIRM_EXT_RATIOS:
            if len(beyond) >= 2:
                break
            if bull:
                raw = conf + ratio * span
            elif conf > 0 and span > 0:
                raw = conf * math.exp(-ratio * math.log(1.0 + span / conf))
            else:
                raw = conf - ratio * span
            px = _tick(raw, market)
            if px is None or px in seen or (bull and px <= conf) or ((not bull) and px >= conf):
                continue
            if (not bull) and not (floor <= px < close):
                continue
            seen.add(px)
            item = dict(template)
            item.update({
                "target_px": px, "linear_target": px, "log_target": None, "ratio": ratio,
                "method_family": "confirm_extension", "projection_basis": "confirm_px",
                "rr_ratio": _rr(close, px, invalidation, bull=bull), "status": "open",
            })
            beyond.append(item)
        beyond.sort(key=lambda r: float(r["target_px"]), reverse=not bull)
    return beyond, "target_recalibrated_to_confirm"


def _rr(close: float, target: float, invalidation: Optional[float], *, bull: bool) -> Optional[float]:
    try:
        inv = float(invalidation)
    except (TypeError, ValueError):
        return None
    risk = abs(close - inv)
    reward = (target - close) if bull else (close - target)
    if risk <= 1e-9 or reward <= 0:
        return None
    return round(reward / risk, 4)


def _structure_side(direction: Any, close: float, defense: Optional[float]) -> Optional[str]:
    side = str(direction or "")
    if side in ("bull", "bear"):
        return side
    try:
        d = float(defense)
    except (TypeError, ValueError):
        return None
    if d <= 0 or abs(d - float(close)) < 1e-9:
        return None
    return "bull" if d < float(close) else "bear"


def _project_leg(leg: Dict[str, Any], *, close: float, invalidation: Optional[float], market: str) -> List[Dict[str, Any]]:
    return fib_projection_engine(
        leg["leg_start"],
        leg["leg_end"],
        anchor=float(leg["anchor"]),
        bull=bool(leg["bull"]),
        trigger_px=float(close),
        invalidation_px=invalidation,
        market=market,
        method_family=str(leg["family"]),
        w1_span=leg.get("w1_span"),
        w3_span=leg.get("w3_span"),
        w5_passed_w3=bool(leg.get("w5_passed_w3", True)),
    )


def _aligned_rows(rows: List[Dict[str, Any]], side: Optional[str], defense: Optional[float]) -> List[Dict[str, Any]]:
    """目標必須與現行結構同向，且不得落在防守線另一側（那是已脫離現行結構的舊腿）。"""
    if side not in ("bull", "bear"):
        return list(rows)
    try:
        d = float(defense) if defense is not None else None
    except (TypeError, ValueError):
        d = None
    kept = []
    for row in rows:
        if row.get("direction") != side:
            continue
        px = float(row.get("target_px") or 0)
        if d is not None and ((side == "bull" and px < d) or (side == "bear" and px > d)):
            continue
        kept.append(row)
    return kept


def build_targets(
    res: Any,
    df: pd.DataFrame,
    *,
    close: float,
    invalidation: Optional[float],
    market: str,
    frozen: bool,
    direction: Any = None,
    defense: Optional[float] = None,
    confirm_px: Optional[float] = None,
) -> Dict[str, Any]:
    if frozen:
        return {"targets": [], "markers": [], "suppressed": "liquidity_frozen", "target_flags": []}
    side = _structure_side(direction, close, defense)
    locked_dn = _session_locked_dn(df)
    if locked_dn and side != "bear":
        # 跌停鎖死但結構側不是空頭：清空目標，禁止翻邊硬造空頭、也不留多方遠目標。
        return {
            "targets": [],
            "markers": [],
            "suppressed": LOCKED_DN_TARGETS_SUPPRESSED,
            "target_flags": [LOCKED_DN_TARGETS_SUPPRESSED],
        }
    extra_flags: List[str] = []
    leg = wave_leg(res, close=close) if res is not None else None
    rows: List[Dict[str, Any]] = []
    if leg is not None:
        raw = _project_leg(leg, close=close, invalidation=invalidation, market=market)
        rows = _aligned_rows(raw, side, defense)
        if raw and not rows:
            leg = None
    if leg is None:
        bull = side != "bear" if side else str(getattr(res, "direction", "") or "") != "bear"
        leg = _range_span(df, bull=bull)
        if leg is not None:
            rows = _aligned_rows(_project_leg(leg, close=close, invalidation=invalidation, market=market), side, defense)
    if leg is None:
        return {"targets": [], "markers": [], "suppressed": None, "target_flags": []}
    rows, target_flags = _sanitize_targets(
        rows, close=float(close), side=side or ("bear" if not leg.get("bull") else "bull"), invalidation=invalidation, market=market,
        confirm_px=confirm_px, leg_span=abs(float(leg["leg_end"]) - float(leg["leg_start"])),
    )
    target_flags = list(dict.fromkeys(list(extra_flags) + list(target_flags)))
    if locked_dn:
        floor = float(close) * (1.0 - BEAR_TARGET_MAX_DROP)
        kept_ld = []
        for row in rows:
            px = float(row.get("target_px") or 0)
            if row.get("status") == "reached":
                kept_ld.append(row)
            elif floor <= px < float(close):
                kept_ld.append(row)
            else:
                target_flags.append("target_limit_down_converged")
        rows = kept_ld
        target_flags = list(dict.fromkeys(target_flags))
    markers = [{"name": f"{row['method_family']}_{row['ratio']:.2f}x", "price": row["target_px"]} for row in rows if row.get("ratio") is not None]
    return {"targets": rows, "markers": markers, "suppressed": None, "leg": leg, "target_flags": target_flags}


def _atr14(df: pd.DataFrame) -> Optional[float]:
    """14 日 ATR：只吃傳入日 K，不看 as_of 之後的柱。"""
    if df is None or len(df) < 15 or not {"high", "low", "close"}.issubset(df.columns):
        return None
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    prev = close.shift(1)
    tr = pd.concat([(high - low), (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    val = float(tr.iloc[-14:].mean())
    if val != val or val <= 0:
        return None
    return val


def _max_sep_pct(df: pd.DataFrame, close: float) -> float:
    atr = _atr14(df)
    if atr is None or close <= 0:
        return 0.12
    atr_pct = atr / close
    if atr_pct <= 0:
        return 0.12
    return min(0.15, max(0.08, 3.0 * atr_pct))


def _local_pivots(values: Sequence[float], *, peak: bool) -> List[float]:
    out: List[float] = []
    for i in range(1, len(values) - 1):
        left, mid, right = values[i - 1], values[i], values[i + 1]
        if peak and mid >= left and mid >= right:
            out.append(mid)
        elif (not peak) and mid <= left and mid <= right:
            out.append(mid)
    return out


def _bear_candidate_ok(cand: float, defense: float, close: float, max_sep: float) -> bool:
    if cand <= defense or close <= 0 or defense <= 0:
        return False
    if (cand - defense) / defense > max_sep + 1e-12:
        return False
    return cand <= close * 1.25 + 1e-12


def _bull_candidate_ok(cand: float, defense: float, close: float, max_sep: float) -> bool:
    if cand >= defense or close <= 0 or defense <= 0:
        return False
    if (defense - cand) / defense > max_sep + 1e-12:
        return False
    return cand >= close * 0.75 - 1e-12


def _pick_bear_invalidation(
    candidates: Sequence[float],
    defense: float,
    close: float,
    max_sep: float,
    market: str,
) -> Optional[float]:
    valid: List[float] = []
    cap = close * 1.25
    for cand in candidates:
        if not _bear_candidate_ok(float(cand), defense, close, max_sep):
            continue
        rounded = _tick(cand, market)
        if rounded is None:
            continue
        if defense < rounded <= cap + 1e-12 and (rounded - defense) / defense <= max_sep + 1e-12:
            valid.append(rounded)
    return min(valid) if valid else None


def _pick_bull_invalidation(
    candidates: Sequence[float],
    defense: float,
    close: float,
    max_sep: float,
    market: str,
) -> Optional[float]:
    valid: List[float] = []
    floor = close * 0.75
    for cand in candidates:
        if not _bull_candidate_ok(float(cand), defense, close, max_sep):
            continue
        rounded = _tick(cand, market)
        if rounded is None:
            continue
        if floor - 1e-12 <= rounded < defense and (defense - rounded) / defense <= max_sep + 1e-12:
            valid.append(rounded)
    return max(valid) if valid else None


def _invalidation_within_cap(
    invalidation: float,
    defense: float,
    close: float,
    *,
    bull: bool,
    max_sep: float,
) -> bool:
    if bull:
        return _bull_candidate_ok(invalidation, defense, close, max_sep)
    return _bear_candidate_ok(invalidation, defense, close, max_sep)


def _nearest_capped_invalidation(
    df: pd.DataFrame,
    defense_px: float,
    close: float,
    max_sep: float,
    market: str,
    *,
    bull: bool,
) -> Tuple[Optional[float], Optional[str]]:
    window = df.iloc[-60:]
    if bull:
        lows = [float(x) for x in window["low"].astype(float).tolist()]
        picked = _pick_bull_invalidation(_local_pivots(lows, peak=False), defense_px, close, max_sep, market)
        if picked is None:
            recent = [float(x) for x in df["low"].astype(float).iloc[-20:].tolist()]
            picked = _pick_bull_invalidation(recent, defense_px, close, max_sep, market)
        return picked, ("invalidation_deepened_to_swing_low" if picked is not None else None)
    highs = [float(x) for x in window["high"].astype(float).tolist()]
    picked = _pick_bear_invalidation(_local_pivots(highs, peak=True), defense_px, close, max_sep, market)
    if picked is None:
        recent = [float(x) for x in df["high"].astype(float).iloc[-20:].tolist()]
        picked = _pick_bear_invalidation(recent, defense_px, close, max_sep, market)
    return picked, ("invalidation_raised_to_swing_high" if picked is not None else None)


def clamp_invalidation_distance(
    df: pd.DataFrame,
    defense: Optional[float],
    invalidation: Optional[float],
    *,
    bull: bool,
    market: str,
    primary_code: str = "",
    liquidity_frozen: bool = False,
) -> Tuple[Optional[float], Optional[float], Optional[str]]:
    """已分層但超距的失效價收到上限內最近轉折；沒有合規轉折就與防守同價。同價不在這裡拆。"""
    if liquidity_frozen or str(primary_code or "") in {"LIQUIDITY_FROZEN", "INSUFFICIENT_DATA", "EX_RIGHTS_RESET", "GAP_EXHAUSTION"}:
        return defense, invalidation, None
    if defense is None or invalidation is None or df is None or df.empty:
        return defense, invalidation, None
    defense_px = float(defense)
    inv_px = float(invalidation)
    if abs(defense_px - inv_px) <= 1e-9:
        return defense, invalidation, None
    close = float(df["close"].iloc[-1])
    max_sep = _max_sep_pct(df, close)
    if _invalidation_within_cap(inv_px, defense_px, close, bull=bull, max_sep=max_sep):
        return defense, invalidation, None
    picked, note = _nearest_capped_invalidation(df, defense_px, close, max_sep, market, bull=bull)
    if picked is not None:
        return defense, picked, note
    return defense, defense, "defense_equals_invalidation_same_structure"


FAR_DEFENSE_MIN_CAP = 0.20
FAR_DEFENSE_MAX_CAP = 0.30
STRUCTURE_LOOKBACK = 40
MIN_SEP_ATR = 0.25
STOCK_ZERO_DIST = 1e-6
# 處置股合理距內維持原錨；僅極端失真遠錨（嚴格大於 40%）才放行重錨。
EXTREME_DISPOSITION_DIST_CAP = 0.40
LOCKED_DN_TARGETS_SUPPRESSED = "locked_dn_targets_suppressed"
NO_RESHAPE_CODES = frozenset({"LIQUIDITY_FROZEN", "INSUFFICIENT_DATA", "EX_RIGHTS_RESET", "GAP_EXHAUSTION", "DISPOSITION_RANGE"})


def _session_locked_dn(df: pd.DataFrame) -> bool:
    if df is None or df.empty or len(df) < 2:
        return False
    try:
        from wave_core_guard import naked_k_classify

        last = naked_k_classify(df, -1)
    except Exception:
        return False
    return bool(last.get("locked_dn")) or str(last.get("code") or "") == "locked_dn"


def _far_cap(df: pd.DataFrame, close: float) -> float:
    """防守距現價的結構上限：至少 20%，高波動放寬到 2 倍 ATR，最多 30%。"""
    atr = _atr14(df)
    pct = atr / close if atr is not None and close > 0 else 0.0
    return min(FAR_DEFENSE_MAX_CAP, max(FAR_DEFENSE_MIN_CAP, 2.0 * pct))


def _unbroken_pivots(df: pd.DataFrame, *, peak: bool, look: int = STRUCTURE_LOOKBACK) -> List[Tuple[int, float]]:
    """近窗三根樞紐，且之後的柱沒有越過它（空方高點未被站上、多方低點未被跌破）。

    至少要嚴格高（低）於一側鄰柱，平盤橫線不算轉折；末根沒有右鄰，不當樞紐。
    """
    col = "high" if peak else "low"
    vals = [float(x) for x in df[col].astype(float).tolist()]
    n = len(vals)
    start = max(1, n - look)
    out: List[Tuple[int, float]] = []
    for i in range(start, n - 1):
        left, mid, right = vals[i - 1], vals[i], vals[i + 1]
        if peak and mid >= left and mid >= right and (mid > left or mid > right) and max(vals[i + 1:]) <= mid + 1e-9:
            out.append((i, mid))
        elif (not peak) and mid <= left and mid <= right and (mid < left or mid < right) and min(vals[i + 1:]) >= mid - 1e-9:
            out.append((i, mid))
    return out


def reanchor_far_defense(
    df: pd.DataFrame,
    defense: Optional[float],
    invalidation: Optional[float],
    *,
    bull: bool,
    market: str,
    primary_code: str = "",
    liquidity_frozen: bool = False,
) -> Tuple[Optional[float], Optional[float], Optional[str]]:
    """防守距現價超過結構上限時，改錨最近一個未被越過的近端樞紐；失效取同側更遠、未超距的樞紐，沒有就與防守同價。"""
    code = str(primary_code or "")
    if liquidity_frozen or (code in NO_RESHAPE_CODES and code != "DISPOSITION_RANGE"):
        return defense, invalidation, None
    if defense is None or df is None or len(df) < 15:
        return defense, invalidation, None
    close = float(df["close"].iloc[-1])
    d_px = float(defense)
    if close <= 0 or d_px <= 0:
        return defense, invalidation, None
    cap = _far_cap(df, close)
    dist = (close - d_px) / close if bull else (d_px - close) / close
    if code == "DISPOSITION_RANGE" and dist <= EXTREME_DISPOSITION_DIST_CAP + 1e-12:
        return defense, invalidation, None
    is_index = str(market or "").upper() in INDEX_IDS
    # 個股 dist≈0% 已在上游 _source_levels 改錨真實樞紐；此處只當「非遠距」的退化護欄，不當新生成源。
    if (not is_index) and abs(dist) <= STOCK_ZERO_DIST:
        dist = cap + 1.0
    if dist <= cap + 1e-12:
        return defense, invalidation, None
    # 處置極端遠錨：近端搜尋窗至少 40%，否則 20% 結構帽會漏掉真實近低（例如 25% 處）。
    search_cap = max(cap, EXTREME_DISPOSITION_DIST_CAP) if code == "DISPOSITION_RANGE" else cap
    pivots = _unbroken_pivots(df, peak=not bull)
    if bull:
        near = [(i, p) for i, p in pivots if close * (1.0 - search_cap) - 1e-12 <= p < close]
    else:
        near = [(i, p) for i, p in pivots if close < p <= close * (1.0 + search_cap) + 1e-12]
    if not near:
        return defense, invalidation, "defense_far_no_near_structure"
    new_d = _tick(max(near, key=lambda t: t[0])[1], market)
    if new_d is None:
        return defense, invalidation, "defense_far_no_near_structure"
    atr = _atr14(df) or 0.0
    max_sep = _max_sep_pct(df, close)
    deeper = []
    for _, p in near:
        q = _tick(p, market)
        if q is None or abs(q - new_d) < MIN_SEP_ATR * atr - 1e-9:
            continue
        if bull and q < new_d and (new_d - q) / new_d <= max_sep + 1e-12:
            deeper.append(q)
        elif (not bull) and q > new_d and (q - new_d) / new_d <= max_sep + 1e-12:
            deeper.append(q)
    if deeper:
        new_i = min(deeper) if bull else max(deeper)
    else:
        new_i = new_d
    return new_d, new_i, "defense_reanchored_near_structure"


def natural_secondary_split(
    df: pd.DataFrame,
    level: Optional[float],
    *,
    bull: bool,
    market: str,
) -> Optional[float]:
    """防守＝失效時，在該極值之後找次一級未被越過的轉折當短線防守；失效價不動。找不到回 None，不拿 tick 硬湊。"""
    if level is None or df is None or len(df) < 15:
        return None
    lv = float(level)
    close = float(df["close"].iloc[-1])
    col = "low" if bull else "high"
    vals = [float(x) for x in df[col].astype(float).tolist()]
    n = len(vals)
    tol = max(lv * 0.002, 1e-6)
    origin = None
    for i in range(n - 1, max(-1, n - 61), -1):
        if abs(vals[i] - lv) <= tol or (_tick(vals[i], market) is not None and abs(float(_tick(vals[i], market)) - lv) < 1e-9):
            origin = i
            break
    if origin is None:
        return None
    atr = _atr14(df) or 0.0
    picks = []
    for i, p in _unbroken_pivots(df, peak=not bull, look=n - origin):
        if i <= origin:
            continue
        q = _tick(p, market)
        if q is None or abs(q - lv) < max(MIN_SEP_ATR * atr, 1e-9):
            continue
        if bull and lv < q < close:
            picks.append((i, q))
        elif (not bull) and close < q < lv:
            picks.append((i, q))
    if not picks:
        return None
    return max(picks, key=lambda t: t[0])[1]


def separate_defense(
    df: pd.DataFrame,
    defense: Optional[float],
    invalidation: Optional[float],
    *,
    bull: bool,
    market: str,
    primary_code: str = "",
    liquidity_frozen: bool = False,
) -> Tuple[Optional[float], Optional[float], Optional[str]]:
    """遠端脫鉤的防守先改錨近端樞紐；同價防守／失效拆到最近且未超界的結構轉折，再找極值後的次一級轉折；都沒有就維持同價。"""
    if liquidity_frozen or str(primary_code or "") in {"LIQUIDITY_FROZEN", "INSUFFICIENT_DATA", "EX_RIGHTS_RESET", "GAP_EXHAUSTION"}:
        return defense, invalidation, None
    if defense is None or invalidation is None or df is None or df.empty:
        return defense, invalidation, None
    defense, invalidation, far_note = reanchor_far_defense(
        df, defense, invalidation, bull=bull, market=market,
        primary_code=primary_code, liquidity_frozen=liquidity_frozen,
    )
    close = float(df["close"].iloc[-1])
    defense_px = float(defense)
    inv_px = float(invalidation)
    max_sep = _max_sep_pct(df, close)
    if abs(defense_px - inv_px) > 1e-9:
        rel = abs(defense_px - inv_px) / close if close > 1e-9 else abs(defense_px - inv_px)
        if rel < 0.01:
            return defense, invalidation, "defense_invalidation_same_structure_near"
        d2, i2, note = clamp_invalidation_distance(
            df, defense, invalidation, bull=bull, market=market,
            primary_code=primary_code, liquidity_frozen=liquidity_frozen,
        )
        return d2, i2, note or far_note
    picked, note = _nearest_capped_invalidation(df, defense_px, close, max_sep, market, bull=bull)
    if picked is not None:
        return defense, picked, note
    if str(primary_code or "") not in NO_RESHAPE_CODES:
        nearer = natural_secondary_split(df, inv_px, bull=bull, market=market)
        if nearer is not None:
            return nearer, invalidation, "defense_split_secondary_structure"
    if far_note == "defense_far_no_near_structure":
        return defense, invalidation, far_note
    return defense, invalidation, "defense_equals_invalidation_same_structure"


DISPOSITION_NEAR_DISCONNECT = 0.15
DISPOSITION_VOL_SHRINK = 0.85
SUBWAVE_DISP_NOTE = "分盤搓合期間不採計 15 分細微波，以日線型態與防守位為準"


def _disposition_bar_rows(daily_bars) -> List[Dict[str, float]]:
    """把日 K 列或 DataFrame 收成 date／close／low／volume，缺欄就跳過。"""
    rows: List[Dict[str, float]] = []
    if daily_bars is None:
        return rows
    if isinstance(daily_bars, pd.DataFrame):
        if daily_bars.empty:
            return rows
        dates = daily_bars["date"] if "date" in daily_bars.columns else daily_bars.index
        closes = daily_bars["close"] if "close" in daily_bars.columns else None
        lows = daily_bars["low"] if "low" in daily_bars.columns else closes
        vols = daily_bars["volume"] if "volume" in daily_bars.columns else None
        for i in range(len(daily_bars)):
            day = _ymd(dates.iloc[i] if hasattr(dates, "iloc") else dates[i])
            try:
                close = float(closes.iloc[i]) if closes is not None else None
            except (TypeError, ValueError, AttributeError):
                close = None
            try:
                low = float(lows.iloc[i]) if lows is not None else close
            except (TypeError, ValueError, AttributeError):
                low = close
            try:
                vol = float(vols.iloc[i]) if vols is not None else None
            except (TypeError, ValueError, AttributeError):
                vol = None
            if day and close is not None and close > 0:
                rows.append({"date": day, "close": close, "low": low if low and low > 0 else close, "volume": vol or 0.0})
        return rows
    for bar in daily_bars or []:
        if not isinstance(bar, dict):
            continue
        day = _ymd(bar.get("trade_date") or bar.get("date") or bar.get("timestamp"))
        ohlc = bar.get("ohlc_adj") if isinstance(bar.get("ohlc_adj"), dict) else None
        if not ohlc:
            ohlc = bar.get("ohlc_raw") if isinstance(bar.get("ohlc_raw"), dict) else {}
        try:
            close = float(ohlc.get("c") if ohlc.get("c") is not None else bar.get("close"))
        except (TypeError, ValueError):
            continue
        try:
            low = float(ohlc.get("l") if ohlc is not None and ohlc.get("l") is not None else bar.get("low") or close)
        except (TypeError, ValueError):
            low = close
        try:
            vol = float(bar.get("volume") or 0.0)
        except (TypeError, ValueError):
            vol = 0.0
        if day and close > 0:
            rows.append({"date": day, "close": close, "low": low if low > 0 else close, "volume": vol})
    return rows


def evaluate_disposition_control(
    daily_bars,
    disposition_meta: Optional[Dict[str, Any]],
    defense_px: Optional[float],
) -> Optional[Dict[str, Any]]:
    """處置期間才給客觀控盤狀態；非處置或資料不足回 None。不寫代號特判。"""
    meta = disposition_meta if isinstance(disposition_meta, dict) else {}
    if not meta.get("is_disposition"):
        return None
    rows = _disposition_bar_rows(daily_bars)
    if not rows:
        return None
    last = rows[-1]
    last_close = float(last["close"])
    start = _ymd(meta.get("start_date") or meta.get("start_ymd"))
    end = _ymd(meta.get("end_date") or meta.get("end_ymd"))
    interval = meta.get("match_interval_min") or meta.get("interval_min")
    try:
        interval_min = int(interval) if interval not in (None, "") else None
    except (TypeError, ValueError):
        interval_min = None
    near = rows[-10:]
    near_low = min(float(r["low"]) for r in near)
    ma5 = sum(float(r["close"]) for r in rows[-5:]) / max(1, min(5, len(rows)))
    near_ref = max(near_low, min(ma5, last_close))
    try:
        structure_px = float(defense_px) if defense_px is not None else None
    except (TypeError, ValueError):
        structure_px = None
    detached = bool(
        structure_px is not None
        and near_low > 0
        and structure_px < near_low * (1.0 - DISPOSITION_NEAR_DISCONNECT)
    )
    if detached or structure_px is None:
        defense_ref = float(round_tw_tick(near_ref))
    else:
        defense_ref = float(structure_px)
    in_win = [r for r in rows if start and start <= r["date"] <= (end or r["date"])] if start else rows[-10:]
    pre = [r for r in rows if start and r["date"] < start] if start else rows[:-10]
    pre10 = pre[-10:]
    def _avg_vol(items: List[Dict[str, float]]) -> Optional[float]:
        vals = [float(r["volume"]) for r in items if float(r.get("volume") or 0) > 0]
        if not vals:
            return None
        return sum(vals) / len(vals)

    disp_avg = _avg_vol(in_win)
    pre_avg = _avg_vol(pre10)
    vol_ratio = round(disp_avg / pre_avg, 4) if disp_avg and pre_avg and pre_avg > 0 else None
    held = last_close >= defense_ref - 1e-9
    if not held:
        status, status_zh = "weakening", "處置控盤鬆動・跌破防守轉弱"
    elif vol_ratio is not None and vol_ratio < DISPOSITION_VOL_SHRINK:
        status, status_zh = "strong_control", "處置強勢控盤・量縮守穩防守"
    else:
        status, status_zh = "range_hold", "處置區間控盤・守穩防守"
    return {
        "active": True,
        "status": status,
        "status_zh": status_zh,
        "defense_ref_px": defense_ref,
        "structure_defense_px": structure_px,
        "near_defense_px": defense_ref if detached else None,
        "detached_structure_defense": detached,
        "vol_ratio": vol_ratio,
        "last_close": last_close,
        "window": {
            "start_date": start or None,
            "end_date": end or None,
            "interval_min": interval_min,
        },
        "subwave_note": SUBWAVE_DISP_NOTE,
    }


SHORT_DEFENSE_TRIGGER = 0.08
SHORT_DEFENSE_LOOKBACK = 15


def short_structure_defense(
    df: pd.DataFrame,
    *,
    defense: Optional[float],
    invalidation: Optional[float],
    bull: bool,
    market: str,
    primary_code: str = "",
    frozen: bool = False,
) -> Dict[str, Any]:
    """第 1 道短線結構防守，與第 2 道波段失效線分層。

    既有防守距收盤超過 8% 時，從近 15 根日 K 找最近一個嚴格樞紐（多方低點、空方高點），
    須之後未被越過、夾在收盤與既有防守之間。凍結、處置或近端沒有真樞紐，就維持原結構位。
    """
    out: Dict[str, Any] = {
        "short_defense_px": defense, "short_defense_source": "structure_defense",
        "short_defense_date": None, "short_defense_body_px": None,
    }
    # payload 的 levels 用 **short 展開：接通 chart_payload 只在凍結時抄 pack.suppressed 的斷鏈。
    if (
        not frozen
        and defense is not None
        and df is not None
        and not getattr(df, "empty", True)
        and bull
        and _session_locked_dn(df)
    ):
        try:
            close_px = float(df["close"].iloc[-1])
            if float(defense) < close_px:
                out["targets_suppressed_reason"] = LOCKED_DN_TARGETS_SUPPRESSED
                out["target_flags"] = [LOCKED_DN_TARGETS_SUPPRESSED]
        except (TypeError, ValueError, IndexError):
            pass
    if frozen or str(primary_code or "") in NO_RESHAPE_CODES or defense is None or df is None or len(df) < SHORT_DEFENSE_LOOKBACK + 2:
        return out
    close = float(df["close"].iloc[-1])
    d_px = float(defense)
    if close <= 0 or d_px <= 0:
        return out
    dist = (close - d_px) / close if bull else (d_px - close) / close
    col = "low" if bull else "high"
    if dist <= SHORT_DEFENSE_TRIGGER + 1e-12:
        for i in range(len(df) - 1, max(-1, len(df) - 1 - SHORT_DEFENSE_LOOKBACK), -1):
            if _tick(df[col].iloc[i], market) == _tick(d_px, market):
                o, c = float(df["open"].iloc[i]), float(df["close"].iloc[i])
                out["short_defense_date"] = _ymd(df["date"].iloc[i]) if "date" in df.columns else None
                out["short_defense_body_px"] = _tick(min(o, c) if bull else max(o, c), market)
                break
        return out
    vals = [float(x) for x in df[col].astype(float).tolist()]
    n = len(vals)
    inv = None if invalidation is None else float(invalidation)
    pick = None
    for i in range(n - 2, max(0, n - 1 - SHORT_DEFENSE_LOOKBACK), -1):
        left, mid, right = vals[i - 1], vals[i], vals[i + 1]
        if bull:
            pivot = mid <= left and mid <= right and (mid < left or mid < right) and min(vals[i + 1:]) >= mid - 1e-9
        else:
            pivot = mid >= left and mid >= right and (mid > left or mid > right) and max(vals[i + 1:]) <= mid + 1e-9
        q = _tick(mid, market) if pivot else None
        if q is None:
            continue
        if bull and d_px < q < close and (inv is None or q > inv):
            pick = (i, q)
            break
        if (not bull) and close < q < d_px and (inv is None or q < inv):
            pick = (i, q)
            break
    if pick is None:
        out["short_defense_source"] = "no_near_structure"
        return out
    i, q = pick
    o, c = float(df["open"].iloc[i]), float(df["close"].iloc[i])
    out.update({
        "short_defense_px": q,
        "short_defense_source": "near_pivot_low" if bull else "near_pivot_high",
        "short_defense_date": _ymd(df["date"].iloc[i]) if "date" in df.columns else None,
        "short_defense_body_px": _tick(min(o, c) if bull else max(o, c), market),
    })
    return out


def _winning_pattern_row(primary: str, scan: Dict[str, Any]) -> Dict[str, Any]:
    pattern = scan.get("primary") if isinstance(scan.get("primary"), dict) else {}
    if pattern and str(pattern.get("code") or "") in ("", primary) and str(pattern.get("tier") or "") != "shadow_only":
        if pattern.get("neckline") or pattern.get("confirm") or pattern.get("neck") or str(pattern.get("code") or "") == primary:
            if not primary or str(pattern.get("code") or primary) == primary:
                return pattern
    for row in scan.get("elim_rows") or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("code") or "") != primary:
            continue
        if str(row.get("tier") or "") == "shadow_only":
            continue
        if primary.startswith("TRI_") and str(row.get("phase") or "") == "rejected":
            continue
        return row
    return {}


def _pattern_confirm_copy(primary: str, direction: Any) -> Tuple[str, str]:
    """型態確認價的名稱與條件，依型態種類和方向各說各的，與點位由來同一套用詞。"""
    bear = direction == "bear"
    act = "收盤跌破" if bear else "收盤站穩"
    if primary in ("BOX_CONTINUATION", "BOX_ACCUMULATION", "BOX_DISTRIBUTION"):
        return f"箱體中軸・箱內轉{'弱' if bear else '強'}", f"{act}箱體中軸代表箱內轉{'弱' if bear else '強'}，真正突破要另看箱體上下緣"
    if primary.startswith(("TRI_", "WEDGE_")):
        return ("確認向下跌破" if bear else "等待收斂表態"), f"{act}收斂軌道延伸到今天的位置才算表態"
    if primary.startswith("GAP_"):
        return "缺口觀察", f"{act}跳空前一日收盤價"
    if bear:
        return "確認向下轉弱", "收盤跌破頸線才確認轉弱"
    return ("確認型態啟動" if direction == "bull" else "突破待變區間"), "收盤站穩頸線才確認"


def _confirm_stage_core(
    primary: str,
    direction: Any,
    df: pd.DataFrame,
    scan: Dict[str, Any],
    post_break: Dict[str, Any],
    market: str,
    *,
    vol_reliable: bool = True,
    disposition: bool = False,
) -> Dict[str, Any]:
    frozen = primary in {"LIQUIDITY_FROZEN", "INSUFFICIENT_DATA"}
    if frozen or df is None or df.empty:
        return {"confirm_px": None, "next_stage": None, "confirm_reason": "frozen_or_insufficient", "trigger_mode": None}
    close = float(df["close"].iloc[-1])
    pattern = _winning_pattern_row(primary, scan if isinstance(scan, dict) else {})
    neck = pattern.get("neckline") or pattern.get("confirm") or pattern.get("neck")
    confirm = _tick(neck, market) if neck else None
    stage = None
    reason = None
    if primary == "DISPOSITION_RANGE":
        return {"confirm_px": None, "next_stage": None, "confirm_reason": "disposition_range_no_launch", "trigger_mode": None}
    if primary == "POST_BREAK_RECLAIM_WATCH" and post_break.get("broken_level"):
        confirm = _tick(post_break.get("broken_level"), market)
        stage = "收回觀察"
        reason = "收盤剛站回破位軌，尚未連續兩日"
        return {"confirm_px": confirm, "next_stage": stage, "confirm_reason": reason, "trigger_mode": "reclaim_watch"}
    if primary == "POST_BREAK_UNDECIDED" and post_break.get("broken_level"):
        confirm = _tick(post_break.get("broken_level"), market)
        stage = "脫離破位警戒"
        reason = "站回破位軌"
    elif primary in ("APPROACHING_DOWN_BREAKOUT", "APPROACHING_UP_BREAKDOWN"):
        from headless_core import rail_prices

        up_px, dn_px = rail_prices(df)
        index_market = str(market or "").upper() in INDEX_IDS or str(market or "").upper() in {"TWII", "OTC", "INDEX", "TWOII"}
        if primary == "APPROACHING_DOWN_BREAKOUT":
            confirm = _tick(up_px, market)
            stage = "確認向上突破壓力軌"
            if index_market:
                reason = "收盤站穩壓力軌（觀察成交金額放大）"
            elif disposition or not vol_reliable:
                reason = "收盤實體站穩壓力軌"
            else:
                reason = "收盤帶量站穩壓力軌"
        else:
            confirm = _tick(dn_px, market)
            stage = "確認向下跌破"
            reason = "收盤跌破支撐軌"
        mode = "intraday_alert"
        if primary == "APPROACHING_DOWN_BREAKOUT" and confirm and close >= float(confirm):
            vol_ok = True
            if (not index_market) and vol_reliable and not disposition and "volume" in df.columns and len(df) >= 6:
                avg5 = float(df["volume"].astype(float).iloc[-6:-1].mean() or 0)
                last_vol = float(df["volume"].iloc[-1] or 0)
                vol_ok = avg5 > 0 and last_vol >= avg5 * 1.3
            body_ok = True
            if (disposition or not vol_reliable) and not index_market and "open" in df.columns:
                body_ok = close > float(df["open"].iloc[-1])
            if vol_ok and body_ok:
                mode = "close_confirmed"
        if primary == "APPROACHING_UP_BREAKDOWN" and confirm and close <= float(confirm):
            mode = "close_confirmed"
        return {"confirm_px": confirm, "next_stage": stage, "confirm_reason": reason, "trigger_mode": mode}
    elif primary == "PARABOLIC_RUN":
        ma5 = _tick(float(df["close"].astype(float).tail(5).mean()), market)
        confirm = ma5
        stage = "回測觀察線・不追高"
        reason = "5 日均線只當回測觀察線，乖離過大不追高；等拉回守穩、乖離收斂再評估"
    elif confirm and primary == "BOX_RANGE":
        stage = "突破待變區間"
        reason = "收盤站穩箱頂"
    elif confirm:
        stage, reason = _pattern_confirm_copy(primary, direction)
    else:
        hi = _tick(float(df["high"].astype(float).iloc[-20:].max()), market)
        lo = _tick(float(df["low"].astype(float).iloc[-20:].min()), market)
        if direction == "bear":
            confirm, stage, reason = lo, "確認向下破底", "收盤跌破近 20 日低"
        else:
            confirm, stage, reason = hi, "確認向上突破", "收盤站上近 20 日高"
    mode = "close_confirmed" if confirm and close >= float(confirm) and direction != "bear" else "intraday_alert"
    if direction == "bear" and confirm and close <= float(confirm):
        mode = "close_confirmed"
    return {"confirm_px": confirm, "next_stage": stage, "confirm_reason": reason, "trigger_mode": mode}


def drop_inverted_parabolic_confirm(
    stage: Dict[str, Any],
    *,
    primary: str,
    direction: Any,
    defense_px: Optional[float],
) -> Dict[str, Any]:
    """多方高乖離急噴：確認價（MA5／頸線）不得 <= 近端防守；倒置或撞價時誠實不提供追高確認。"""
    if str(primary or "") != "PARABOLIC_RUN" or str(direction or "") == "bear":
        return stage
    confirm = stage.get("confirm_px")
    if confirm is None or defense_px is None:
        return stage
    try:
        if float(confirm) > float(defense_px) + 1e-12:
            return stage
    except (TypeError, ValueError):
        return stage
    out = dict(stage)
    out["confirm_px"] = None
    out["next_stage"] = "回測防守觀察"
    out["confirm_reason"] = "高乖離急噴不追高，改盯回測防守"
    return out


def confirm_stage(
    primary: str,
    direction: Any,
    df: pd.DataFrame,
    scan: Dict[str, Any],
    post_break: Dict[str, Any],
    market: str,
    *,
    vol_reliable: bool = True,
    disposition: bool = False,
    defense_px: Optional[float] = None,
) -> Dict[str, Any]:
    """空方確認價是下方續弱觸發點。頸線已在收盤上方（已破），改看近 20 日低，不與上方止損同價。"""
    out = _confirm_stage_core(
        primary, direction, df, scan, post_break, market,
        vol_reliable=vol_reliable, disposition=disposition,
    )
    out = drop_inverted_parabolic_confirm(
        out, primary=primary, direction=direction, defense_px=defense_px,
    )
    confirm = out.get("confirm_px")
    if str(direction or "") != "bear" or confirm is None or df is None or df.empty:
        return out
    if str(primary or "") in NO_RESHAPE_CODES:
        return out
    close = float(df["close"].iloc[-1])
    if float(confirm) <= close:
        return out
    lo = _tick(float(df["low"].astype(float).iloc[-20:].min()), market)
    if lo is None:
        return out
    out = dict(out)
    out["broken_neck_px"] = confirm
    out["confirm_px"] = lo
    out["next_stage"] = "確認續弱破底"
    out["confirm_reason"] = "頸線已破，收盤跌破近 20 日低才確認續弱"
    out["trigger_mode"] = "close_confirmed" if close <= float(lo) else "intraday_alert"
    return out


def _extreme_on_bar(df: pd.DataFrame, i: int, px: float, market: str = "") -> str:
    """這個價是該根 K 棒的高點（H）還是低點（L）；都不是或分不出就回空字串。"""
    if df is None or not 0 <= i < len(df) or not {"high", "low"}.issubset(df.columns):
        return ""
    hi, lo = _tick(df["high"].iloc[i], market), _tick(df["low"].iloc[i], market)
    at_hi, at_lo = _same_px(hi, px), _same_px(lo, px)
    if at_hi == at_lo:
        return ""
    return "H" if at_hi else "L"


def _pivot_polarity(label: Any, kind: Any, on_bar: str = "", prev_px: Any = None, px: Any = None, next_px: Any = None) -> str:
    """轉折點本身是高點還是低點，與主判多空無關。依序看軌道名稱、當日 K 棒、前後轉折，最後才看標記。"""
    text = str(label or "")
    if text.startswith(("上軌", "起跌")):
        return "H"
    if text.startswith(("下軌", "起漲")):
        return "L"
    if on_bar:
        return on_bar
    here = _num_or_none(px)
    for other in (_num_or_none(prev_px), _num_or_none(next_px)):
        if here is not None and other is not None and not _same_px(here, other):
            return "H" if here > other else "L"
    mark = str(kind or "").upper()[:1]
    return mark if mark in ("H", "L") else ""


def _recent_extreme(df: pd.DataFrame, px: float, market: str, *, prefer_high: bool, look: int = 120) -> Tuple[str, str]:
    """在近期 K 棒找出這個價出現在哪一天、是高點還是低點。先找慣用的一側，找不到再找另一側。"""
    sides = (("high", "H"), ("low", "L")) if prefer_high else (("low", "L"), ("high", "H"))
    for n, (col, pol) in enumerate(sides):
        # 另一側只認最近 60 根，避免很久以前剛好同價的巧合。
        span = look if n == 0 else min(look, 60)
        if col not in df.columns:
            continue
        vals = pd.to_numeric(df[col], errors="coerce").astype(float).tolist()
        for i in range(len(vals) - 1, max(-1, len(vals) - 1 - span), -1):
            if _same_px(_tick(vals[i], market), px):
                return (_ymd(df["date"].iloc[i]) if "date" in df.columns else ""), pol
    return "", ""


def support_ladder(df: pd.DataFrame, res: Any, *, market: str, defense: Optional[float], invalidation: Optional[float]) -> List[Dict[str, Any]]:
    if df is None or df.empty:
        return []
    rows = []
    polarity: Dict[float, str] = {}

    def add(price, role, label, date, source, pol=""):
        px = _tick(price, market)
        if px is None:
            return
        if any(abs(px - float(r["price"])) < 1e-9 for r in rows):
            return
        polarity[px] = pol
        rows.append({"price": px, "price_basis": "adj", "role": role, "label": label, "date": date, "source": source})

    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    # 近 20 日高點轉支撐候選
    hi_i = int(high.iloc[-20:].idxmax())
    add(float(high.loc[hi_i]), "wash_mid", "近期前高轉支撐", _ymd(df["date"].loc[hi_i]) if "date" in df.columns else None, "prior_swing_high", "H")
    # 近端長紅實體低點
    for i in range(len(df) - 1, max(-1, len(df) - 15), -1):
        o = float(df["open"].iloc[i])
        c = float(close.iloc[i])
        if c > o and (c - o) / max(o, 1e-9) >= 0.03:
            add(float(low.iloc[i]), "wash_mid", "長紅實體低點", _ymd(df["date"].iloc[i]) if "date" in df.columns else None, "breakout_candle_low", "L")
            break
    floor_px = None
    w4_idx = None
    w4_px = None
    for lab, piv in list(getattr(res, "major_pivots", None) or []):
        if str(lab).startswith("(1)"):
            floor_px = _pivot_price(piv)
    majors = list(getattr(res, "major_pivots", None) or [])
    for k, (lab, piv) in enumerate(majors):
        px = _pivot_price(piv)
        if px is None:
            continue
        idx = int(getattr(piv, "idx", 0) or 0)
        day = _ymd(df["date"].iloc[max(0, min(idx, len(df) - 1))]) if "date" in df.columns else None
        label = str(lab)
        here = _tick(px, market)
        pol = _pivot_polarity(
            label, getattr(piv, "kind", ""), _extreme_on_bar(df, idx, here, market) if here else "",
            _pivot_price(majors[k - 1][1]) if k else None, px,
            _pivot_price(majors[k + 1][1]) if k + 1 < len(majors) else None,
        )
        if label.startswith("(1)"):
            floor_px = px
            # 空頭第 1 浪終點是低點，不能沿用會被讀成「第1浪高點」的名稱。
            add(px, "structure_floor", f"主浪錨點 {label} 低點" if label == "(1)" and pol == "L" else f"主浪錨點 {lab}", day, "wave_anchor", pol)
        elif label.startswith("(4)"):
            w4_idx, w4_px = idx, px
            add(px, "wave_anchor", f"主浪錨點 {lab}", day, "wave_anchor", pol)
        elif floor_px is not None and px < floor_px:
            add(px, "historical_prior_wave", f"歷史前波 {lab}", day, "wave_anchor", pol)
        elif label.startswith(("上軌", "下軌")):
            add(px, "wash_mid", f"{label[:2]}{'高' if pol == 'H' else '低'}點", day, "wave_anchor", pol)
        else:
            add(px, "wash_mid", f"主浪錨點 {lab}", day, "wave_anchor", pol)
    # 第 4 浪之後、高於第 4 浪低點的近端轉折，才是次低。
    if w4_idx is not None and w4_px is not None and w4_idx + 2 < len(df):
        higher_i = None
        for i in range(len(df) - 2, w4_idx, -1):
            lo = float(low.iloc[i])
            if lo <= float(w4_px):
                continue
            prev_lo = float(low.iloc[i - 1])
            next_lo = float(low.iloc[i + 1])
            if lo <= prev_lo and lo <= next_lo:
                higher_i = i
                break
        if higher_i is not None:
            add(float(low.iloc[higher_i]), "higher_low_pivot", "回檔次低", _ymd(df["date"].iloc[higher_i]) if "date" in df.columns else None, "higher_low_pivot", "L")
    if invalidation:
        add(invalidation, "structure_floor", "結構失效底線", None, "iron_invalidation_floor")
    if defense:
        # 與點位由來用同一個出處：找得到實際高低點就照實寫。
        d_px = _tick(defense, market)
        overhead = d_px is not None and d_px > float(close.iloc[-1])
        verdict = getattr(res, "single_verdict", None)
        verdict = verdict if isinstance(verdict, dict) else {}
        pattern = getattr(res, "chart_pattern", None)
        code = str(verdict.get("primary_code") or "")
        side = str(verdict.get("direction") or "") if verdict else ("bear" if overhead else "bull")
        note = None
        if verdict.get("defense_px") is not None:
            note = separate_defense(
                df, verdict.get("defense_px"), verdict.get("invalidation_px"), bull=side != "bear", market=market,
                primary_code=code, liquidity_frozen=code == "LIQUIDITY_FROZEN",
            )[2]
        src = defense_source_for(
            d_px, df=df, market=market, primary=code, level_note=note,
            direction=side, contract=getattr(res, "level_contract", None),
            pattern_defense=getattr(pattern, "defense", None),
        ) if d_px is not None else {}
        d_pol = str(src.get("polarity") or "")
        d_word = {"H": "前高", "L": "前低"}.get(d_pol, "")
        if src.get("kind") == "pattern" and src.get("label") == "頸線":
            d_word = "頸線"
        add(defense, "wash_mid", f"{d_word}防守位", src.get("date") or None, "defense", d_pol)
    vol = df["volume"].astype(float)
    if len(df) >= 20:
        window = vol.iloc[-60:] if len(df) >= 60 else vol
        gi = int(window.idxmax())
        add(float(low.loc[gi]), "wash_mid", "巨量K低點", _ymd(df["date"].loc[gi]) if "date" in df.columns else None, "gigavol_level", "L")
    last_close = float(close.iloc[-1])
    for row in rows:
        if float(row["price"]) > last_close:
            row["role"] = "overhead_reference"
            if row["source"] == "iron_invalidation_floor":
                row["label"] = "上方結構失效線"
            elif row["source"] == "defense":
                pass
            elif polarity.get(row["price"]) == "L":
                row["label"] = "上方壓力（已跌破的前低）"
            else:
                row["label"] = "上方壓力／前高參考"
    rows.sort(key=lambda r: float(r["price"]), reverse=True)
    return rows


def wave_anchor_note(res: Any, df: pd.DataFrame, market: str, targets: Optional[Sequence[Dict[str, Any]]] = None) -> Optional[str]:
    close = float(df["close"].iloc[-1]) if df is not None and not df.empty else None
    leg = wave_leg(res, close=close)
    if not leg or leg.get("family") != "w5_equal" or df is None or df.empty:
        return None
    w4 = float(leg["anchor"])
    rows = list(targets or [])
    one = next((row for row in rows if row.get("ratio") == 1.0), None)
    span = abs(float(leg["leg_end"]) - float(leg["leg_start"]))
    higher = None
    w4_idx = None
    for lab, piv in list(getattr(res, "major_pivots", None) or []):
        if str(lab).startswith("(4)"):
            w4_idx = int(getattr(piv, "idx", 0) or 0)
    if w4_idx is not None:
        low = df["low"].astype(float)
        for i in range(len(df) - 2, w4_idx, -1):
            lo = float(low.iloc[i])
            if lo <= w4:
                continue
            if lo <= float(low.iloc[i - 1]) and lo <= float(low.iloc[i + 1]):
                higher = lo
                break
    eq_w4 = one.get("target_px") if one else _tick(w4 + span, market)
    eq_hi = _tick(float(higher) + span, market) if higher is not None else None
    hi_txt = f"近端次低 {_tick(higher, market)}，以次低外推同一腿長為 {eq_hi}。" if higher is not None else "近端尚無高於第4浪的次低。"
    return (
        f"主浪第4浪錨點 {_tick(w4, market)}，{hi_txt}"
        f"以第4浪錨點外推同一條腿為 {eq_w4}。"
        "跌破次低失效的是細浪假設，跌破第4浪錨點失效的是第4浪定位，跌破第1浪高才違反 1-4 不重疊鐵律。"
    )


def macro_weekly_levels(full: pd.DataFrame, adj: pd.DataFrame, *, market: str, close_raw: Optional[float]) -> Dict[str, Any]:
    if full is None or full.empty:
        return {"history_start": None, "history_end": None, "total_daily_bars": 0, "window_400_covers_all": False, "is_truncated_history": True, "all_time_db_high": None, "all_time_db_low": None, "weekly_pivots": []}
    # 下面用位置取值，先把索引換成 0 起算的位置。
    full = full.reset_index(drop=True)
    raw_hi_i = int(full["high"].astype(float).idxmax())
    raw_lo_i = int(full["low"].astype(float).idxmin())
    close = float(close_raw or full["close"].iloc[-1])

    def pack(frame, idx, col):
        px = float(frame[col].iloc[idx]) if idx < len(frame) else float(full[col].iloc[idx])
        raw_px = float(full[col].iloc[idx])
        day = _ymd(full["date"].iloc[idx])
        return {
            "price_raw": round(raw_px, 2),
            "price_adj": round(px, 2),
            "date": day,
            "dist_from_close_pct": None if close <= 0 else round((raw_px / close - 1.0) * 100.0, 2),
        }

    adj_frame = adj if adj is not None and len(adj) == len(full) else full
    pivots = []
    weekly = full.copy()
    weekly["date"] = weekly["date"].map(_ymd)
    weekly["_w"] = pd.to_datetime(weekly["date"], format="%Y%m%d", errors="coerce").dt.strftime("%Y-%W")
    for _, grp in weekly.groupby("_w"):
        pivots.append({
            "week": str(grp["_w"].iloc[0]),
            "high": _tick(float(grp["high"].max()), market),
            "low": _tick(float(grp["low"].min()), market),
            "close": _tick(float(grp["close"].iloc[-1]), market),
        })
    n = int(len(full))
    return {
        "history_start": _ymd(full["date"].iloc[0]),
        "history_end": _ymd(full["date"].iloc[-1]),
        "total_daily_bars": n,
        "window_400_covers_all": n <= 400,
        "is_truncated_history": n < 400,
        "all_time_db_high": pack(adj_frame, raw_hi_i, "high"),
        "all_time_db_low": pack(adj_frame, raw_lo_i, "low"),
        "weekly_pivots": pivots[-12:],
    }


def dual_scenarios_payload(res: Any, *, frozen: bool, targets: Sequence[Dict[str, Any]], defense: Optional[float], invalidation: Optional[float], anchored: bool = False) -> Dict[str, Any]:
    if frozen:
        return {"primary_case": None, "alt_or_bear_case": None, "suppressed_reason": "liquidity_frozen"}
    dual = getattr(res, "dual_scenario", None) if res is not None else None
    primary = getattr(dual, "primary", None)
    alt = getattr(dual, "alternate", None)
    tpx = [row.get("target_px") for row in targets if row.get("target_px")]
    # 防守／失效已對齊主浪錨點時，劇本文字改由同一組價位生成，不沿用引擎另一套樞紐。
    if anchored and defense is not None and invalidation is not None:
        from elliott_wave_engine import fmt_px

        d_txt, i_txt = fmt_px(defense), fmt_px(invalidation)
        ups = list(tpx)[:3]
        return {
            "primary_case": {
                "title": f"主劇本 (守穩 {d_txt})",
                "condition_px": defense,
                "invalidation_px": invalidation,
                "targets": ups,
                "status": "open",
                "note": f"守穩 {d_txt}" + (f" → 上看 {' / '.join(fmt_px(t) for t in ups[:2])}" if ups else ""),
            },
            "alt_or_bear_case": {
                "title": f"備用劇本 (破 {d_txt})",
                "condition_px": defense,
                "invalidation_px": invalidation,
                "targets": [invalidation],
                "note": f"收破 {d_txt} → 下看 {i_txt}；收破 {i_txt} 結構失效",
            },
            "suppressed_reason": None,
        }
    return {
        "primary_case": {
            "title": getattr(primary, "label", None) or "主劇本",
            "condition_px": defense,
            "invalidation_px": invalidation,
            "targets": list(tpx)[:3],
            "status": "open",
            "note": getattr(primary, "condition_text", None) or "",
        },
        "alt_or_bear_case": {
            "title": getattr(alt, "label", None) or "備用劇本",
            "condition_px": getattr(alt, "start_price", None) or defense,
            "invalidation_px": invalidation,
            "targets": list(getattr(alt, "target_prices", None) or [])[:3],
            "note": getattr(alt, "condition_text", None) or "",
        },
        "suppressed_reason": None,
    }


def split_elim_rows(rows: Sequence[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    core, shadow = [], []
    for row in rows or []:
        item = dict(row)
        reasons = [r for r in (item.get("reject_reasons") or []) if r]
        if not reasons:
            reasons = ["not_primary"]
        item["reject_reasons"] = reasons
        tier = str(item.get("tier") or item.get("role") or "")
        if tier == "shadow_only" or item.get("role") == "shadow_only":
            item["tier"] = "shadow_only"
            shadow.append(item)
        else:
            item["tier"] = "core_v1"
            core.append(item)
    return core, shadow


def _guide(title: str, what: str, brk: str, brn: str) -> Dict[str, str]:
    return {"title": title, "what_it_is": what, "breakout_meaning": brk, "breakdown_meaning": brn}


PATTERN_GUIDE: Dict[str, Dict[str, str]] = {
    "DOUBLE_BOTTOM": _guide("W底", "兩個相近低點中間夾一次反彈，像英文字 W。", "收盤站穩頸線＝底部成立，回測頸線不破可看成多方接手。", "跌破右腳低點＝這套底部作廢，先當成跌勢還沒走完。"),
    "DOUBLE_TOP": _guide("M頭", "兩個相近高點中間夾一次回落，像英文字 M。", "反抽頸線不過＝頭部壓力仍在。", "收盤跌破頸線＝頭部成立，反抽不過就減碼。"),
    "TRIPLE_BOTTOM": _guide("三重底", "三次在相近低檔止跌，比 W 底多一次確認。", "帶量站穩頸線＝底部轉強。", "跌破第三次低點＝支撐失效。"),
    "TRIPLE_TOP": _guide("三重頂", "三次在相近高檔過不去，比 M 頭多一次確認。", "反抽頸線不過＝壓力仍在。", "收破頸線＝頭部成立。"),
    "HS_BOTTOM": _guide("頭肩底", "左肩、更低的頭、右肩，頸線連兩肩高點。", "站穩頸線＝底部反轉啟動。", "跌破右肩低點＝型態失效。"),
    "HS_TOP": _guide("頭肩頂", "左肩、更高的頭、右肩，頸線連兩肩低點。", "反抽頸線不過＝頭部壓力。", "收破頸線＝頭部成立，不需放量。"),
    "TRI_SYM": _guide("對稱三角", "高低點同時收斂，多空暫時均衡。", "向上帶量突破上緣＝整理結束偏多。", "跌破下緣＝整理結束偏空。"),
    "TRI_ASC": _guide("上升三角", "高點接近、低點抬高，多方較積極。", "站穩上緣＝偏多表態。", "跌破上升下緣＝這套落空。"),
    "TRI_DESC": _guide("下降三角", "低點接近、高點壓低，空方較積極。", "站回上緣＝空方受阻。", "跌破平底＝偏空表態。"),
    "WEDGE_FALLING": _guide("下降楔型", "高低點都往下但幅度收斂，常是跌深後的消化。", "向上突破上緣＝跌勢消化偏多。", "再破下緣＝續跌。"),
    "WEDGE_RISING": _guide("上升楔型", "高低點都往上但幅度收斂，常是漲多後的消化。", "再過上緣＝續強但要防末升。", "跌破下緣＝漲勢消化偏空。"),
    "BOX_RANGE": _guide("箱型", "一段時間在固定高低之間來回。", "站穩箱頂＝突破待變。", "跌破箱底＝轉弱。"),
    "BOX_CONTINUATION": _guide("中繼箱", "漲／跌一段後在中間高度做箱型整理，不是底部也不是頭部。", "站穩箱體中軸＝箱內轉強；站穩箱頂＝中繼結束續原方向偏多。", "跌破箱底＝中繼失敗改方向。"),
    "BOX_ACCUMULATION": _guide("低檔箱", "靠近近期低檔的箱型，像在底部換手。", "站穩箱體中軸＝箱內轉強；站穩箱頂＝離開低檔區。", "再破箱底＝低檔還沒守住。"),
    "BOX_DISTRIBUTION": _guide("高檔箱", "靠近近期高檔的箱型，像在高檔換手。", "再過箱頂＝高檔續強。", "跌破箱體中軸＝箱內轉弱；跌破箱底＝高檔出貨成立。"),
    "GAP_BREAKAWAY": _guide("突破缺口", "跳空離開原區間，中間沒有成交。", "缺口不補＝突破有效。", "快速回補＝假突破。"),
    "GAP_MEASURING": _guide("測量缺口", "趨勢中段的跳空，常出現在走勢半路。", "缺口保留＝中段仍在。", "回補＝力道減弱。"),
    "GAP_EXHAUSTION": _guide("竭盡缺口", "末端放量跳空後立刻走弱，像力氣用盡。", "不適用追高突破。", "回補並走弱＝這段力道結束。"),
    "V_BOTTOM": _guide("V轉", "急跌後幾乎對稱急彈，底部很尖。", "站回下跌起點附近＝V 轉完成。", "再破尖底＝只是反彈。"),
    "V_TOP": _guide("V型頂", "急漲後幾乎對稱急跌，頂部很尖。", "反抽尖頂不過＝頭部。", "跌破頸線＝V 頂完成。"),
    "BROKEN_BOTTOM": _guide("破底翻", "先跌破前低再快速拉回，像洗掉停損後翻多。", "站回破位並站穩前低＝破底翻觀察。", "再破新低＝洗盤失敗。"),
    "BROKEN_TOP": _guide("破頭翻", "先突破前高再快速跌回，像誘多後翻空。", "再創高＝這次翻空失敗。", "跌回前高之下＝破頭翻成立。"),
    "IMPULSE_BULL": _guide("多頭五浪推動", "上升趨勢裡較完整的 1-2-3-4-5 推動。", "第 3 或第 5 段創新高＝推動仍在。", "跌破防守價先轉弱，收盤跌破失效價＝這組推動結束。"),
    "IMPULSE_BEAR": _guide("空頭五浪推動", "下跌趨勢裡較完整的 (1)-(2)-(3)-(4)-(5) 推動。", "收盤站上失效價＝這組空頭推動結束；只站回防守價算止跌觀察。", "收盤跌破確認價＝空頭推動延續。"),
    "DISPOSITION_RANGE": _guide("處置分盤區間", "官方處置分盤期間，撮合制度改變，量價不能用平常方式讀。", "分盤結束後才看突破。", "分盤結束後才看跌破。"),
    "PARABOLIC_RUN": _guide("高乖離急漲", "價格離均線過遠的急噴，容易先回測。", "乖離過大不追高；若有列出 5 日均線，只當回測觀察線。", "拉回 5 日均線附近守穩＝降溫，再破防守才轉弱。"),
}


def pattern_guide_for(code: Any) -> Optional[Dict[str, str]]:
    key = str(code or "").strip().upper()
    row = PATTERN_GUIDE.get(key)
    if not row:
        return None
    return dict(row)


def enabled_pattern_guide() -> Dict[str, Dict[str, str]]:
    from chart_patterns import ENABLED_PATTERNS_V1

    out = {}
    for code in sorted(ENABLED_PATTERNS_V1):
        guide = pattern_guide_for(code)
        if guide:
            out[code] = guide
    return out


def _num_or_none(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) and out > 0 else None


def _same_px(a: Any, b: Any) -> bool:
    x, y = _num_or_none(a), _num_or_none(b)
    return x is not None and y is not None and abs(x - y) <= 1e-6


def _px_text(value: Any) -> str:
    px = _num_or_none(value)
    if px is None:
        return ""
    return f"{px:.2f}".rstrip("0").rstrip(".")


def _day_text(value: Any) -> str:
    day = _ymd(value)
    return f"{day[4:6]}/{day[6:8]}" if len(day) == 8 else ""


def _bar_rows(bars: Any) -> List[Dict[str, Any]]:
    """把畫布用的 bars_daily（還原價）收成 date／h／l／c。"""
    rows: List[Dict[str, Any]] = []
    for bar in bars or []:
        if not isinstance(bar, dict):
            continue
        ohlc = bar.get("ohlc_adj") if isinstance(bar.get("ohlc_adj"), dict) else {}
        h, lo, c = _num_or_none(ohlc.get("h")), _num_or_none(ohlc.get("l")), _num_or_none(ohlc.get("c"))
        day = _ymd(bar.get("trade_date"))
        if day and h and lo and c:
            rows.append({"date": day, "h": h, "l": lo, "c": c, "flags": list(bar.get("event_flags") or [])})
    return rows


def _wave_no(text: str) -> Optional[int]:
    m = re.match(r"^\(?([0-9]{1,2})\)?", text.strip())
    return int(m.group(1)) if m else None


def _wg(title: str, what: str, why: str, meaning: str) -> Dict[str, str]:
    return {"title": title, "what_it_is": what, "why_now": why, "meaning": meaning}


_IMPULSE_WHAT = {
    True: "上升趨勢常分五段走：第 1、3、5 段上漲，第 2、4 段回檔。",
    False: "空頭下跌常分五段走：第 1、3、5 段下跌，第 2、4 段反彈。",
}
_IMPULSE_MEANING = {
    True: "回檔守住前一個低點，上升趨勢就還在；跌破就先觀望。",
    False: "反彈壓在防守價之下，跌勢就還沒結束；收盤站上失效價，這組空頭走勢才算結束。",
}
_IMPULSE_STEP = {
    True: {1: "第一段上漲", 2: "上漲後的第一次回檔", 3: "第二段上漲", 4: "上漲後的第二次回檔", 5: "第三段上漲"},
    False: {1: "第一段下跌", 2: "下跌後的第一次反彈", 3: "第二段下跌", 4: "下跌後的第二次反彈", 5: "第三段下跌"},
}
SURGE_3D_PCT = 0.08


def _surge_text(rows: List[Dict[str, Any]], bull: bool) -> str:
    """近 3 個交易日急漲／急跌或當日漲跌停時，回一句實際漲跌幅。"""
    if len(rows) < 2:
        return ""
    base = rows[max(0, len(rows) - 4)]["c"]
    move = rows[-1]["c"] / base - 1.0
    days = min(3, len(rows) - 1)
    flags = rows[-1]["flags"]
    if bull and ("locked_up" in flags or move >= SURGE_3D_PCT):
        lock = "當日漲停，" if "locked_up" in flags else ""
        return f"{lock}近 {days} 個交易日{'上漲' if move >= 0 else '下跌'} {abs(move) * 100:.1f}%"
    if (not bull) and ("locked_dn" in flags or move <= -SURGE_3D_PCT):
        lock = "當日跌停，" if "locked_dn" in flags else ""
        return f"{lock}近 {days} 個交易日{'下跌' if move < 0 else '上漲'} {abs(move) * 100:.1f}%"
    return ""


def _impulse_guide(text: str, bull: bool, pivots: List[Dict[str, Any]], rows: List[Dict[str, Any]]) -> Dict[str, str]:
    title = "多頭走勢" if bull else "空頭走勢"
    what, meaning = _IMPULSE_WHAT[bull], _IMPULSE_MEANING[bull]
    no = _wave_no(text)
    step = _IMPULSE_STEP[bull].get(no or 0, "")
    if not step:
        return _wg(title, what, "目前走勢偏多，高低點逐步墊高。" if bull else "目前走勢偏空，高低點逐步下移。", meaning)
    if len(pivots) < 2 or not rows:
        return _wg(title, what, f"最近一個轉折點是第 {no} 段（{step}）。", meaning)
    last, prev = pivots[-1], pivots[-2]
    last_px, prev_px = float(last["price"]), float(prev["price"])
    close = rows[-1]["c"]
    when = _day_text(last.get("date"))
    sign = 1.0 if bull else -1.0
    go, back = ("上漲", "回檔") if bull else ("下跌", "反彈")
    extreme, pivot_word = ("前高", "低點") if bull else ("前低", "高點")
    cross, hold = ("站上", "守住") if bull else ("跌破", "壓在")
    surge = _surge_text(rows, bull)
    lead = f"{surge}，" if surge else ""
    if no in (2, 4):
        moved = sign * (close - last_px) / last_px * 100.0
        guard = (
            f"只要守住 {when} 低點 {_px_text(last_px)}，上升趨勢就還在；跌破就先觀望。" if bull
            else meaning
        )
        if sign * (close - prev_px) > 0:
            why = (
                f"{when} 第 {no} 段{back}在 {_px_text(last_px)} 結束。{lead}"
                f"現價 {_px_text(close)} 已{cross}{extreme} {_px_text(prev_px)}，正走下一段{go}。"
            )
            return _wg(f"{title}・續{'漲' if bull else '跌'}", what, why, guard)
        if sign * (close - last_px) < 0:
            why = f"現價 {_px_text(close)} 已{'跌破' if bull else '站上'} {when} 第 {no} 段{pivot_word} {_px_text(last_px)}，原本的走勢{'轉弱' if bull else '出現短線止跌'}。"
            return _wg(f"{title}・轉折", what, why, "等重新站回這個價位，再看原本的走勢能否延續。" if bull else f"站回單一反彈高點只算短線止跌；{meaning}")
        span = abs(prev_px - last_px)
        if surge or (span > 0 and abs(close - last_px) >= span * 0.5):
            why = (
                f"{when} 第 {no} 段{back}在 {_px_text(last_px)} 止住。{lead}"
                f"現價 {_px_text(close)} 已從該點{go} {moved:.1f}%，接下來觀察能否{cross}{extreme} {_px_text(prev_px)}。"
            )
            return _wg(title, what, why, guard)
        why = f"{when} 第 {no} 段{back}到 {_px_text(last_px)}，現價 {_px_text(close)} 仍在這附近整理，{extreme}在 {_px_text(prev_px)}。"
        return _wg(title, what, why, guard)
    off = sign * (last_px - close) / last_px * 100.0
    if off <= 0:
        why = f"{lead}第 {no} 段（{step}）仍在進行，現價 {_px_text(close)}。"
    else:
        why = f"{when} 第 {no} 段（{step}）走到 {_px_text(last_px)}，現價 {_px_text(close)}，距該點 {off:.1f}%。"
    return _wg(title, what, why, meaning)


def _swing_position(rows: List[Dict[str, Any]]) -> str:
    """近 20 日區間位置與近期漲跌，給沒有完整波浪的走勢用。"""
    if len(rows) < 2:
        return ""
    win = rows[-20:]
    hi, lo, close = max(r["h"] for r in win), min(r["l"] for r in win), rows[-1]["c"]
    move = (close / win[0]["c"] - 1.0) * 100.0
    pos = (close - lo) / (hi - lo) if hi > lo else 0.5
    where = "高檔" if pos >= 0.7 else "低檔" if pos <= 0.3 else "中段"
    surge = _surge_text(rows, True) or _surge_text(rows, False)
    lead = f"{surge}；" if surge else ""
    return (
        f"{lead}近 {len(win)} 個交易日{'上漲' if move >= 0 else '下跌'} {abs(move):.1f}%，"
        f"現價 {_px_text(close)} 位在區間 {_px_text(lo)}～{_px_text(hi)} 的{where}。"
    )


def _wave_guide_core(
    *,
    label: Any = "",
    mode: Any = "",
    direction: Any = "",
    raw_label: Any = "",
    primary: Any = "",
    pattern_name: Any = "",
    pivots: Optional[Sequence[Dict[str, Any]]] = None,
    bars: Optional[Sequence[Dict[str, Any]]] = None,
) -> Optional[Dict[str, str]]:
    """白話說明目前走到哪一段；有日 K 時依現價相對最後轉折點的位置描述。"""
    text = str(raw_label or label or "").strip()
    mode_s = str(mode or "")
    dir_s = str(direction or "")
    code = str(primary or "")
    name = str(pattern_name or "").strip()
    pts = [p for p in (pivots or []) if isinstance(p, dict) and _num_or_none(p.get("price"))]
    rows = _bar_rows(bars)
    position = _swing_position(rows)
    if code in ("LIQUIDITY_FROZEN", "INSUFFICIENT_DATA"):
        return _wg("暫不判讀", "成交太少或資料不足時，不判斷走勢段落。", "目前成交量或歷史資料不夠，先不判斷走勢。", "等成交恢復、資料補齊後再看。")
    if mode_s == "MAJOR_WAVE2_PULLBACK":
        why = "前一輪五段上漲已經走完，現在進入較大級別的回檔。"
        if pts and rows:
            top = float(pts[-1]["price"])
            why = f"{_day_text(pts[-1].get('date'))} 在 {_px_text(top)} 走完前一輪五段上漲，現價 {_px_text(rows[-1]['c'])}，目前是較大級別的回檔。"
        return _wg("大級別回檔", "一整輪上漲走完後，常見一段時間較長的回檔。", why, "等回檔止穩、重新站回前高，再看下一段。")
    if mode_s in ("IMPULSE_BULL", "IMPULSE_BEAR") and (pts or not rows):
        return _impulse_guide(text, mode_s == "IMPULSE_BULL", pts, rows)
    letter = re.fullmatch(r"(修)?\(?([ABCabc])\)?", text)
    if letter and mode_s in ("BOTTOM_ABC_BOUNCE", "CORRECTIVE_ABC", ""):
        leg = letter.group(2).upper()
        bounce = mode_s == "BOTTOM_ABC_BOUNCE" and not letter.group(1)
        if bounce:
            title, what = "落底後反彈", "跌勢落底後，反彈常分三段：先上漲（A）、再回檔（B）、再上漲（C）。"
            meaning = "回檔守住前低，反彈才有機會延續；跌破前低就當作反彈結束。"
            step = {"A": "第一段上漲", "B": "反彈中的回檔", "C": "第二段上漲"}[leg]
        else:
            title, what = "三段整理", "逆著原趨勢的整理常分三段：A 先反向、B 拉回、C 再走一段。"
            meaning = "三段整理走完前，先當作整理看待。"
            step = {"A": "第一段整理", "B": "整理中的拉回", "C": "第三段整理"}[leg]
        if not pts or not rows:
            return _wg(title, what, f"最近一個轉折點是 {leg} 段（{step}）。", meaning)
        last = pts[-1]
        last_px, close = float(last["price"]), rows[-1]["c"]
        move = (close / last_px - 1.0) * 100.0
        why = f"{_day_text(last.get('date'))} {leg} 段（{step}）走到 {_px_text(last_px)}"
        surge = _surge_text(rows, move >= 0)
        if abs(move) < 0.05:
            why += "，現價仍在這附近。"
        else:
            why += f"，之後{'上漲' if move > 0 else '下跌'} {abs(move):.1f}% 到 {_px_text(close)}。"
        if surge:
            why += f"{surge}。"
        return _wg(title, what, why, meaning)
    if mode_s.startswith("FALLBACK"):
        return _wg(
            "區間與轉折", "改看區間高低與最近的轉折點，判斷現價偏高或偏低。",
            position + "這段走勢排不出標準的五段，圖上編號只代表轉折點的先後順序。",
            "以區間高低點和防守價為準，不必套用波浪段數。",
        )
    guide = PATTERN_GUIDE.get(code)
    if guide and code not in ("DISPOSITION_RANGE", "IMPULSE_BULL", "IMPULSE_BEAR") and (rows or mode_s == "CHART_PATTERN"):
        if code == "PARABOLIC_RUN":
            meaning = guide["breakout_meaning"]
        elif code.startswith(("TRI_", "BOX_", "WEDGE_", "GAP_")) and code != "GAP_EXHAUSTION":
            meaning = guide["breakout_meaning"] + guide["breakdown_meaning"]
        else:
            meaning = guide["breakdown_meaning"]
        shown = name if code.startswith("TRI_") and "觀察中" in name else guide["title"]
        return _wg(guide["title"], guide["what_it_is"], f"目前以「{shown}」觀察。{position or guide['what_it_is']}", meaning)
    if any(token in text for token in ("左腳", "右腳")):
        side = "左腳" if "左腳" in text else "右腳"
        return _wg(side, f"{side}是底部型態的其中一個低點，用來量出型態高度與頸線。", f"圖上的{side}是這段走勢的轉折低點。{position}", "守住右腳低點，底部才有機會成立；跌破就先觀望。")
    if mode_s == "CHART_PATTERN" or "主升" in text or "主跌" in text:
        up = "主升" in text
        down = "主跌" in text
        if len(rows) >= 2:
            move20 = rows[-1]["c"] / rows[-20:][0]["c"] - 1.0
            up, down = move20 >= 0.03, move20 <= -0.03
        title = "近期上漲段" if up else "近期下跌段" if down else "近期轉折"
        what = "依最近幾個高低轉折點觀察走勢。"
        why = position or ("最近一段走勢向上。" if up else "最近一段走勢向下。" if down else "最近一段走勢在轉折點附近。")
        meaning = "守住最近的低點就維持偏多，跌破就先觀望。" if up else "站回最近的高點前維持偏空。" if down else "以最近的高低轉折點和防守價為準。"
        return _wg(title, what, why, meaning)
    circled = "①②③④⑤"
    digit = next((ch for ch in circled if ch in text), "")
    if digit:
        no = circled.index(digit) + 1
        return _wg(f"短線第 {no} 段", "大波段裡較小的漲跌段落。", f"現價附近走到短線第 {no} 段。", "短線段落只用來輔助觀察，不能單獨當進出場依據。")
    if not rows:
        if "空" in text or (dir_s == "bear" and "(" in text):
            return _impulse_guide(text, False, [], [])
        if _wave_no(text) in (1, 2, 3, 4, 5) and dir_s != "bear":
            return _impulse_guide(text, True, [], [])
    if text or mode_s or code:
        shown = name if re.search("[一-鿿]", name) else ""
        lead = f"目前狀態是「{shown}」。" if shown else ""
        return _wg("近期走勢", "目前沒有完整的五段走勢，改看近期漲跌與區間位置。", f"{lead}{position or '目前沒有完整的五段走勢可判讀。'}", "以近期高低點和防守價為準。")
    return None


def wave_guide_for(
    *,
    label: Any = "",
    mode: Any = "",
    direction: Any = "",
    raw_label: Any = "",
    primary: Any = "",
    pattern_name: Any = "",
    pivots: Optional[Sequence[Dict[str, Any]]] = None,
    bars: Optional[Sequence[Dict[str, Any]]] = None,
) -> Optional[Dict[str, str]]:
    """白話說明目前走到哪一段；結論句跟主判同一口徑，不另立一套轉強或失效標準。"""
    guide = _wave_guide_core(
        label=label, mode=mode, direction=direction, raw_label=raw_label, primary=primary,
        pattern_name=pattern_name, pivots=pivots, bars=bars,
    )
    code, dir_s = str(primary or ""), str(direction or "")
    if not guide or code in ("LIQUIDITY_FROZEN", "INSUFFICIENT_DATA", "DISPOSITION_RANGE"):
        return guide
    out = dict(guide)
    if code == "PARABOLIC_RUN":
        out["meaning"] = "目前乖離過大，不追高；等拉回守穩再評估，收盤跌破防守價就轉弱。"
    elif code.startswith("BOX") and out["title"] in ("落底後反彈", "三段整理"):
        box = PATTERN_GUIDE.get(code)
        if box:
            out["meaning"] = f"目前主判是{box['title']}。{box['breakout_meaning']}{box['breakdown_meaning']}"
    elif dir_s == "bear" and "失效價" not in out["meaning"]:
        own = PATTERN_GUIDE.get(code)
        lead = own["breakdown_meaning"] if own else "目前主判偏空。"
        out["meaning"] = f"{lead}有列出失效價時，收盤站上失效價才算空方判斷不成立。"
    elif dir_s == "bull" and out["title"].startswith("空頭"):
        out["meaning"] = "目前主判偏多；守住防守價就續看，收盤跌破失效價才算判斷不成立。"
    return out


def defense_source_for(
    defense_px: Any,
    *,
    df: Optional[pd.DataFrame] = None,
    market: str = "",
    primary: Any = "",
    direction: Any = "",
    level_note: Any = "",
    contract: Optional[Dict[str, Any]] = None,
    short_source: Any = "",
    pivots: Optional[Sequence[Dict[str, Any]]] = None,
    ratios: Optional[Dict[str, Any]] = None,
    pattern_defense: Any = None,
) -> Dict[str, Any]:
    """查出防守價實際來自哪裡，以及離現價多遠。只描述，不改價。"""
    px = _num_or_none(defense_px)
    if px is None or df is None or getattr(df, "empty", True):
        return {}
    contract = contract if isinstance(contract, dict) else {}
    bull = str(direction or "") != "bear"
    code = str(primary or "")
    notes = {str(level_note or ""), str(contract.get("level_note") or "")}
    closes = pd.to_numeric(df["close"], errors="coerce").astype(float)
    close = float(closes.iloc[-1])
    dist = ((close - px) if bull else (px - close)) / close if close > 0 else 0.0
    out: Dict[str, Any] = {
        "kind": "structure", "date": "", "label": "",
        "dist_pct": round(dist * 100.0, 1),
        "far": bool(dist > SHORT_DEFENSE_TRIGGER + 1e-12),
        "no_near": "defense_far_no_near_structure" in notes or str(short_source or "") == "no_near_structure",
    }
    if code in ("LIQUIDITY_FROZEN", "INSUFFICIENT_DATA"):
        out["kind"] = "frozen"
        return out
    if "defense_split_secondary_structure" in notes:
        out["kind"] = "secondary"
    elif "defense_reanchored_near_structure" in notes:
        out["kind"] = "reanchored"
    else:
        pts = [p for p in (pivots or []) if isinstance(p, dict)]
        k = next((i for i in range(len(pts) - 1, -1, -1) if _same_px(pts[i].get("price"), px)), None)
        if k is not None:
            hit = pts[k]
            day = _ymd(hit.get("date"))
            label = str(hit.get("raw_label") or hit.get("label") or "")
            on_bar = ""
            if day and "date" in df.columns:
                days = [_ymd(d) for d in df["date"].tolist()]
                if day in days:
                    on_bar = _extreme_on_bar(df, days.index(day), px, market)
            pol = _pivot_polarity(
                label, hit.get("kind"), on_bar,
                pts[k - 1].get("price") if k else None, px,
                pts[k + 1].get("price") if k + 1 < len(pts) else None,
            )
            out.update(kind="pivot", date=day, polarity=pol, label="下軌" if label.startswith("下軌") else "上軌" if label.startswith("上軌") else "")
            return out
        if isinstance(pattern_defense, (list, tuple)) and len(pattern_defense) >= 2 and _same_px(_tick(pattern_defense[0], market), px):
            out.update(kind="pattern", label=str(pattern_defense[1] or ""))
            return out
        for key, val in (ratios or {}).items():
            if _same_px(_tick(val, market), px):
                out.update(kind="fib", label=str(key))
                return out
        for n in (5, 10, 20, 60):
            if len(closes) >= n and _same_px(_tick(float(closes.tail(n).mean()), market), px):
                out.update(kind="ma", label=f"{n} 日均線")
                return out
        if contract.get("anchor_source") == "range_fallback":
            out["kind"] = "range_fallback"
    day, pol = _recent_extreme(df, px, market, prefer_high=not bull)
    if pol:
        out.update(date=day, polarity=pol)
        if out["kind"] == "structure":
            out["kind"] = "prior_extreme"
    return out


def _defense_origin(src: Dict[str, Any], bear: bool) -> str:
    kind = str(src.get("kind") or "")
    pol = str(src.get("polarity") or "")
    high = pol == "H" if pol in ("H", "L") else bear
    word = "前高" if high else "前低"
    flip = "（已跌破，轉為上方壓力）" if bear and not high else "（已站回，轉為下方支撐）" if high and not bear else ""
    when = _day_text(src.get("date"))
    when = f" {when} " if when else ""
    label = str(src.get("label") or "")
    rail = label if kind == "pivot" and label in ("上軌", "下軌") else ""
    label = {"刺破極值": "刺破低點" if not bear else "刺破高點", "極值": "高點" if bear else "低點", "減分價": "轉折高點" if bear else "轉折低點",
             "上軌": "上軌延伸價", "下軌": "下軌延伸價"}.get(label, label)
    base = {
        "frozen": "成交不足，這個價位只當區間參考",
        "secondary": f"取{when}{word}當防守位，比型態極值更靠近現價",
        "reanchored": f"原本的防守太遠，改用較近的{when}{word}",
        "pivot": f"取{when}的{rail or '轉折'}{'高' if high else '低'}點{flip}",
        "pattern": f"取型態的{label or '防守位'}",
        "fib": f"沒有合適的轉折點，改用這段漲跌幅回撤 {label} 的位置",
        "ma": f"沒有合適的轉折點，改用{label}",
        "range_fallback": f"沒有可用的波浪轉折點，改用{when}{word}區間參考" if when else "沒有可用的波浪轉折點，改用區間參考價",
        "prior_extreme": f"取{when}{word}{flip}",
    }.get(kind, "依目前走勢結構推算的防守參考")
    if kind == "frozen":
        return base
    dist = src.get("dist_pct")
    if src.get("far") and dist is not None:
        gap = "附近沒有更近的轉折點，" if src.get("no_near") else ""
        return f"{base}；{gap}距現價 {float(dist):.1f}%，屬較遠的防守"
    return base


def _confirm_origin(
    code: str, confirm: float, *, bear: bool, box: bool, hs: bool, neck: Optional[float],
    upper: Optional[float], lower: Optional[float], reason: str, defense: Optional[float],
) -> str:
    act = "收盤跌破" if bear else "收盤站穩"
    if code == "PARABOLIC_RUN":
        return f"{_px_text(confirm)} 是 5 日均線，只當回測觀察線；目前乖離過大，不追高"
    if box:
        if upper is not None and _same_px(confirm, upper):
            return f"箱頂上緣壓力 {_px_text(upper)}，{act}才算{'轉弱' if bear else '突破'}"
        if lower is not None and _same_px(confirm, lower):
            return f"箱底下緣支撐 {_px_text(lower)}，{act}才算表態"
        if upper is not None and lower is not None and lower < confirm < upper:
            where = "箱體中軸（圖上畫成頸線）" if _same_px(confirm, neck) else "箱體內的確認位"
            return f"{where}{'' if where.endswith('）') else ' '}{_px_text(confirm)}，{act}代表箱內轉{'弱' if bear else '強'}；真正的箱頂壓力在 {_px_text(upper)}"
        if code == "BOX_RANGE" or "箱頂" in reason:
            return "箱頂上緣壓力，收盤站穩才算突破"
        return f"箱體中軸，{act}代表箱內轉{'弱' if bear else '強'}；箱頂壓力另看上緣"
    if _same_px(confirm, defense):
        return "關鍵多空分界位（確認與防守同一價）"
    if code.startswith(("TRI_", "WEDGE_")) and "近 20 日" not in reason:
        return f"收斂軌道延伸到今天的位置 {_px_text(confirm)}，{act}才算表態"
    if code.startswith("GAP_") and "近 20 日" not in reason:
        return f"跳空缺口前一日的收盤價 {_px_text(confirm)}"
    if _same_px(confirm, neck) or (hs and neck is None and not reason):
        return f"型態頸線，{act}才算型態成立"
    if "近 20 日高" in reason:
        return "近 20 個交易日的最高價，收盤站上才算突破"
    if "近 20 日低" in reason:
        return "近 20 個交易日的最低價，收盤跌破才算續弱"
    if "壓力軌" in reason:
        return "下降壓力線今天的位置，收盤站穩才算突破"
    if "支撐軌" in reason:
        return "上升支撐線今天的位置，收盤跌破代表轉弱"
    if "破位軌" in reason:
        return "先前跌破的支撐線，收盤站回才算收復"
    if "頸線" in reason:
        return f"同一型態另一種畫法的頸線 {_px_text(confirm)}（圖上頸線在 {_px_text(neck)}），{act}才算確認" if neck is not None else f"型態確認價 {_px_text(confirm)}，{act}才算確認"
    return f"依近期走勢訂出的確認價，{act}才算表態"


def level_origins_for(
    *,
    primary: Any = "",
    confirm_px: Any = None,
    defense_px: Any = None,
    invalidation_px: Any = None,
    target_px: Any = None,
    neck_px: Any = None,
    pattern_name: Any = "",
    direction: Any = "",
    upper_px: Any = None,
    lower_px: Any = None,
    confirm_reason: Any = "",
    defense_source: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    code = str(primary or "")
    name = str(pattern_name or "")
    box = code.startswith("BOX") or "箱" in name
    hs = code.startswith("HS_") or "頭肩" in name
    fib = "等幅" in name or code in {"IMPULSE_BULL", "IMPULSE_BEAR"}
    bear = str(direction or "") == "bear"
    confirm, defense = _num_or_none(confirm_px), _num_or_none(defense_px)
    neck, upper, lower = _num_or_none(neck_px), _num_or_none(upper_px), _num_or_none(lower_px)
    src = defense_source if isinstance(defense_source, dict) else {}
    out: Dict[str, str] = {}
    if confirm is not None:
        out["confirm"] = _confirm_origin(
            code, confirm, bear=bear, box=box, hs=hs, neck=neck, upper=upper, lower=lower,
            reason=str(confirm_reason or ""), defense=defense,
        )
    if defense is not None:
        if _same_px(defense, confirm):
            out["defense"] = "關鍵多空分界位，也是最新風控防線"
        elif _same_px(defense, neck) or (hs and not src):
            text = f"型態頸線，當作{'壓力' if bear else '支撐'}"
            if src.get("far") and src.get("dist_pct") is not None:
                text += f"；距現價 {float(src['dist_pct']):.1f}%，屬較遠的防守"
            out["defense"] = text
        elif box and (_same_px(defense, lower) or _same_px(defense, upper)):
            out["defense"] = "箱底下緣支撐" if _same_px(defense, lower) else "箱頂上緣壓力"
        elif src:
            out["defense"] = _defense_origin(src, bear)
        elif box:
            out["defense"] = "箱體內或箱緣的防守參考"
        else:
            out["defense"] = "依目前走勢結構推算的防守參考"
    if invalidation_px is not None:
        if src.get("kind") == "frozen":
            out["invalidation"] = "成交不足，這個價位只當區間參考"
        else:
            out["invalidation"] = f"收盤{'站上' if bear else '跌破'}這裡，原本的走勢判斷就不成立"
    if target_px is not None:
        out["target"] = "等幅滿足目標" if (fib or box or hs) else "結構延伸目標"
    return out


def level_diff_note_for(neck_px: Any, defense_px: Any) -> Optional[str]:
    """neck_px 只接受圖上實際畫出的頸線；沒畫就不產生說明。"""
    neck, defense = _num_or_none(neck_px), _num_or_none(defense_px)
    if neck is None or defense is None or abs(neck - defense) <= 1e-6:
        return None
    return (
        f"圖上頸線 {neck:.2f} 是觀察轉強轉弱的確認位（一般型態是型態完成線，箱型則是箱體中軸）；"
        f"防守 {defense:.2f} 是目前的風控防線。兩者用途不同，控管風險以 {defense:.2f} 為準。"
    )


def fib_guide_for(
    *, low_date: str, low_px: float, high_date: str, high_px: float, ratios: Dict[str, Any], bull: bool,
    close: Any = None,
) -> str:
    """黃金切割白話：日期一律由早到晚；支撐或壓力只看 ratios 實際數值的高低。"""
    low_txt, high_txt = f"{low_date} 低點 {low_px:.2f}", f"{high_date} 高點 {high_px:.2f}"
    rising, falling = low_date < high_date, high_date < low_date
    r382, r618 = _num_or_none((ratios or {}).get("0.382")), _num_or_none((ratios or {}).get("0.618"))
    split = r382 is not None and r618 is not None and r382 != r618
    if split and rising and bull and r618 < r382:
        return f"由 {low_txt} 漲到 {high_txt} 的黃金切割；回檔守住 0.618（{r618:.2f}）代表漲勢結構仍在，跌破就改看更深一檔。"
    if split and falling and not bull and r618 > r382:
        return f"由 {high_txt} 跌到 {low_txt} 的黃金切割；反彈壓在 0.618（{r618:.2f}）之下代表跌勢結構仍在，站上就改看更高一檔。"

    # 時間先後與比例方向不一致，或高低點同一天：當成震盪區間。
    span = f"{high_txt} 至 {low_txt}" if falling else f"{low_txt} 至 {high_txt}"
    head = f"取近期震盪區間（{span}）的黃金切割；"
    if not split:
        return f"{head}區間幅度太窄，各比例價位分不開，直接看區間低點 {low_px:.2f} 與區間高點 {high_px:.2f}。"
    (sup_k, sup), (res_k, res) = sorted((("0.382", r382), ("0.618", r618)), key=lambda kv: kv[1])
    sup_txt, res_txt = f"{sup_k}（{sup:.2f}）", f"{res_k}（{res:.2f}）"
    now = _num_or_none(close)
    if now is not None and now < sup:
        return f"{head}目前在 {sup_txt}之下偏弱整理，重新站回結構才轉穩，續弱則看區間低點 {low_px:.2f}；上方壓力看 {res_txt}。"
    if now is not None and now > res:
        return f"{head}目前已在 {res_txt}之上偏向轉強，上方看區間高點 {high_px:.2f}；拉回守住區間支撐位 {sup_txt}結構較穩。"
    state = "目前在區間內反彈整理" if falling else "目前在區間內拉回整理" if rising else "目前在區間內整理"
    return f"{head}{state}，守住區間支撐位 {sup_txt}結構較穩，站上 {res_txt}偏向轉強，跌破則改看區間低點 {low_px:.2f}。"


def boundary_copy(close: Any, confirm_px: Any, defense_px: Any) -> Optional[Dict[str, str]]:
    try:
        c = float(close)
        conf = float(confirm_px)
        dfn = float(defense_px)
    except (TypeError, ValueError):
        return None
    if abs(conf - dfn) > 1e-6:
        return None
    if c > conf:
        return {
            "label": "關鍵多空分界位",
            "stance": "above",
            "note": f"已站上關鍵分界位 {conf:.2f}，回測守穩續偏多／失守轉弱",
        }
    return {
        "label": "關鍵多空分界位",
        "stance": "below",
        "note": f"站上 {conf:.2f} 轉強／未過續整理",
    }
