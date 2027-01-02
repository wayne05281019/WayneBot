"""量能、裸 K、大盤環境。處置與無量興櫃不套上市櫃的 5 日／20 日量比。"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional

SYSTEMIC_TX_NIGHT_PCT = -1.0
SYSTEMIC_SOX_PCT = -1.5
SYSTEMIC_TWII_PCT = -2.0
FUTURES_OI_NEUTRAL_NOTE = "對沖中性（不當獨立空訊）"

BODY_LONG_MIN = 0.55
BODY_STRONG_MIN = 0.65
CLOSE_EXTREME_MAX = 0.25
UPPER_WICK_MIN = 0.45
UPPER_WICK_PRESSURE_MIN = 0.35
WICK_DOMINANCE_RATIO = 1.6
UPPER_CLOSE_POS_MAX = 0.45
LOWER_WICK_MIN = 0.45
LOWER_CLOSE_POS_MIN = 0.50
GAP_PCT_MIN = 0.012
THIN_LOTS = 20.0


def _vols(df) -> list:
    if df is None or "volume" not in getattr(df, "columns", []):
        return []
    return [float(x or 0) for x in df["volume"].tolist()]


def _at(vols: list, idx: int) -> tuple:
    if not vols:
        return 0, 0.0
    i = idx if idx >= 0 else len(vols) + idx
    i = max(0, min(len(vols) - 1, i))
    return i, float(vols[i] or 0)


def _emerging(market_type: str) -> bool:
    return str(market_type or "").upper() in {"EM", "EMG", "EMERGING", "興櫃"}


def _live_flag(df, idx: int, is_live: bool) -> bool:
    if is_live:
        return True
    if df is None or "is_live" not in getattr(df, "columns", []):
        return False
    i = idx if idx >= 0 else len(df) + idx
    try:
        return str(df["is_live"].iloc[i]).lower() in {"1", "true", "yes"}
    except Exception:
        return False


def get_effective_volume(
    df,
    idx: int = -1,
    disp_info=None,
    is_live: bool = False,
    market_type: str = "TWSE",
    now_tw=None,
) -> Dict[str, Any]:
    """上市櫃盤中用預估全日量。處置、興櫃、不足 20 張維持實際量，量比留空。"""
    vols = _vols(df)
    i, raw = _at(vols, idx)
    prev5 = vols[max(0, i - 5):i]
    prev20 = vols[max(0, i - 20):i]
    disposition = bool(getattr(disp_info, "is_disposition", False))
    emerging = _emerging(market_type)
    reliable = not disposition and not emerging and raw >= THIN_LOTS
    projected = False
    effective = raw
    if reliable and _live_flag(df, i, is_live):
        from main_force_intent import project_session_volume

        effective = float(project_session_volume(raw, now_tw))
        projected = True
    def _vr(base: list) -> Optional[float]:
        if not reliable or not base or sum(base) <= 0:
            return None
        return effective / (sum(base) / len(base))
    dvr = shrink = None
    if disposition:
        # 處置 dvr 只比處置窗內先前交易日；首日沒有前一日就留空。不准拿常規 vr5 冒充。
        start = ""
        if isinstance(disp_info, dict):
            start = str(disp_info.get("start_date") or disp_info.get("start_ymd") or "")
        else:
            start = str(getattr(disp_info, "start_date", "") or getattr(disp_info, "start_ymd", "") or "")
        start = "".join(ch for ch in start if ch.isdigit())[:8]
        dates = []
        if "date" in getattr(df, "columns", []):
            dates = ["".join(ch for ch in str(v) if ch.isdigit())[:8] for v in df["date"].tolist()]
        if start and dates and i < len(dates):
            prior = [vols[j] for j in range(i) if dates[j] >= start and vols[j] > 0]
            if prior:
                dvr = raw / (sum(prior) / len(prior))
            pre = [vols[j] for j in range(i) if dates[j] < start and vols[j] > 0][-20:]
            if len(pre) >= 5 and sum(pre) > 0:
                shrink = raw / (sum(pre) / len(pre))
        elif not start:
            dvr = None
            shrink = None
    return {
        "raw_vol": raw,
        "effective_vol": float(effective),
        "is_projected": projected,
        "vol_reliable": reliable,
        "vr5": _vr(prev5),
        "vr20": _vr(prev20),
        "dvr": dvr,
        "shrink": shrink,
    }


def _bar(df, idx: int) -> Dict[str, float]:
    i = idx if idx >= 0 else len(df) + idx
    row = df.iloc[i]
    o = float(row["open"])
    h = float(row["high"])
    lo = float(row["low"])
    c = float(row["close"])
    rng = max(h - lo, 1e-9)
    body = abs(c - o) / rng
    return {
        "o": o, "h": h, "l": lo, "c": c,
        "body": body,
        "upper": (h - max(o, c)) / rng,
        "lower": (min(o, c) - lo) / rng,
        "close_pos": (c - lo) / rng,
        "prev_c": float(df["close"].iloc[i - 1]) if i >= 1 else c,
        "prev_h": float(df["high"].iloc[i - 1]) if i >= 1 else h,
        "prev_l": float(df["low"].iloc[i - 1]) if i >= 1 else lo,
    }


def _limit_pair(prev: float) -> tuple:
    from decimal import Decimal

    from wave_price_basis import round_tw_tick

    if prev <= 0:
        return 0.0, 0.0
    up = round_tw_tick(Decimal(str(prev)) * Decimal("1.1"), "floor")
    dn = round_tw_tick(Decimal(str(prev)) * Decimal("0.9"), "ceil")
    return up, dn


def _day_of(value: Any) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())[:8]


def _price(value: Any) -> float:
    try:
        num = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return num if num > 0 else 0.0


def _unofficial_event(window: Dict[str, Any]) -> bool:
    from wave_price_basis import is_heuristic_event

    return window.get("official_ex") is False or is_heuristic_event(window)


def _filling_dividend(df, idx: int, window: Dict[str, Any], ex_day: str, day: str) -> bool:
    """這一根是否還在填息。視窗是以最新一日算的，逐根判讀要各自重算距離與是否已填完。"""
    from wave_price_basis import FILL_WINDOW_DAYS

    if not window.get("in_fill_window") or _unofficial_event(window):
        return False
    if _price(window.get("days_since_ex")) >= FILL_WINDOW_DAYS:
        return False
    if not ex_day or not day:
        return True
    if day < ex_day:
        return False
    i = idx if idx >= 0 else len(df) + idx
    dates = df["date"]
    start = i
    while start >= 0 and _day_of(dates.iloc[start]) > ex_day:
        start -= 1
        if i - start >= FILL_WINDOW_DAYS:
            return False
    before, ref = _price(window.get("close_before")), _price(window.get("ref_price"))
    if before and ref >= before:
        return False
    if before:
        first = start if start >= 0 and _day_of(dates.iloc[start]) == ex_day else start + 1
        if any(_price(c) >= before for c in df["close"].iloc[first:i + 1]):
            return False
    return True


def naked_k_classify(
    df,
    idx: int = -1,
    market_type: str = "TWSE",
    disp_info=None,
    ex_rights_window: Optional[Dict[str, Any]] = None,
    is_live: bool = False,
    open_is_ref: bool = False,
) -> Dict[str, Any]:
    """七階閘門。前面的凍結、均價、除權、鎖死，蓋過後面的裸 K。"""
    bar = _bar(df, idx)
    vol = get_effective_volume(df, idx, disp_info, is_live, market_type)
    day = ""
    if "date" in df.columns:
        i = idx if idx >= 0 else len(df) + idx
        day = "".join(ch for ch in str(df["date"].iloc[i]) if ch.isdigit())[:8]
    window = ex_rights_window or {}
    chg = (bar["c"] - bar["prev_c"]) / bar["prev_c"] if bar["prev_c"] else 0.0
    strong_body = BODY_STRONG_MIN
    strong_pos = CLOSE_EXTREME_MAX
    if abs(chg) >= 0.07:
        strong_body, strong_pos = 0.60, 0.30
    gap = None
    move = abs(bar["c"] - bar["prev_c"]) / bar["prev_c"] if bar["prev_c"] else 0.0
    if move >= GAP_PCT_MIN and (bar["l"] > bar["prev_h"] or bar["h"] < bar["prev_l"]):
        gap = "up" if bar["l"] > bar["prev_h"] else "down"
    up, dn = _limit_pair(bar["prev_c"])
    locked_up = up > 0 and bar["c"] >= up - 1e-6 and abs(bar["c"] - bar["h"]) <= max(bar["c"] * 0.001, 0.02)
    locked_dn = dn > 0 and bar["c"] <= dn + 1e-6 and abs(bar["c"] - bar["l"]) <= max(bar["c"] * 0.001, 0.02)
    post = int(getattr(disp_info, "post_disposition_days", 0) or 0)
    base = {
        "body": bar["body"], "upper_wick": bar["upper"], "lower_wick": bar["lower"],
        "close_pos": bar["close_pos"], "gap_dir": gap, "locked_up": locked_up, "locked_dn": locked_dn,
        "allow_wick": True, "allow_force": True, "vol_reliable": vol["vol_reliable"],
    }
    if vol["raw_vol"] <= 0 or (_emerging(market_type) and vol["raw_vol"] < THIN_LOTS):
        return {**base, "code": "LIQUIDITY_FROZEN", "allow_wick": False, "allow_force": False,
                "gap_dir": None, "note": "零成交或興櫃不足 20 張，禁判主力、實體與影線"}
    if _emerging(market_type) and open_is_ref:
        return {**base, "code": "EMERGING_AVG_ONLY", "allow_wick": False, "gap_dir": None,
                "note": "興櫃開盤是昨均，只看均價位移與量"}
    ex_day = _day_of(window.get("latest_ex_date"))
    if ex_day and day and ex_day == day:
        if _unofficial_event(window):
            return {**base, "code": "BASIS_ADJUST_GAP", "gap_dir": None,
                    "note": "當日價格基準調整（依跳空推估，未經官方確認），不當常規缺口"}
        return {**base, "code": "EX_RIGHTS_GAP", "gap_dir": None,
                "note": "當日除權息或減資，不當常規缺口"}
    if _filling_dividend(df, idx, window, ex_day, day):
        return {**base, "code": "EX_RIGHTS_FILL", "gap_dir": None,
                "note": "除權息後 20 日填息觀察窗，並列還原與原始價"}
    if locked_up or locked_dn:
        side = "locked_up" if locked_up else "locked_dn"
        return {**base, "code": side, "allow_wick": False, "gap_dir": None,
                "note": "鎖死無換手，禁標洗盤或換手"}
    if bool(getattr(disp_info, "is_disposition", False)):
        return {**base, "code": "DISPOSITION_BAR", "vol_reliable": False,
                "note": "處置分盤，不套常規 5 日量比"}
    if 1 <= post <= 3:
        return {**base, "code": "POST_DISPOSITION_TURNOVER",
                "note": f"出關第 {post} 日，放量換手先看收盤"}
    long_red = bar["c"] >= bar["o"] and bar["body"] >= BODY_LONG_MIN
    long_black = bar["c"] < bar["o"] and bar["body"] >= BODY_LONG_MIN
    strong = bar["body"] >= strong_body and (
        (bar["c"] >= bar["o"] and bar["close_pos"] >= 1 - strong_pos)
        or (bar["c"] < bar["o"] and bar["close_pos"] <= strong_pos)
    )
    upper = (
        bar["upper"] >= UPPER_WICK_MIN
        and bar["upper"] >= WICK_DOMINANCE_RATIO * max(bar["lower"], 0.01)
        and bar["close_pos"] <= UPPER_CLOSE_POS_MAX
    )
    lower = (
        bar["lower"] >= LOWER_WICK_MIN
        and bar["lower"] >= WICK_DOMINANCE_RATIO * max(bar["upper"], 0.01)
        and bar["close_pos"] >= LOWER_CLOSE_POS_MIN
    )
    if upper:
        code = "UPPER_WICK"
    elif lower:
        code = "LOWER_WICK"
    elif strong and long_red:
        code = "STRONG_RED"
    elif strong and long_black:
        code = "STRONG_BLACK"
    elif long_red:
        code = "LONG_RED"
    elif long_black:
        code = "LONG_BLACK"
    else:
        code = "REGULAR"
    return {**base, "code": code, "note": "常規裸K"}


def _swing_structure_light(twii_regime: str) -> str:
    """TWII vs ma20：bull／chop／bear 只標波段背景，不當日內反彈否決。"""
    if twii_regime == "bull":
        return "bull"
    if twii_regime in {"bear", "broken"}:
        return "bear"
    if twii_regime == "neutral":
        return "chop"
    return "unavailable"


def _readonly_sqlite_uri(db_path: Any) -> str:
    """只讀 URI：已是 file: 就不再 Path.as_uri()，避免雙包導致連庫失敗。"""
    raw = os.fspath(db_path) if not isinstance(db_path, str) else db_path
    if isinstance(raw, bytes):
        raw = os.fsdecode(raw)
    raw = str(raw or "")
    if raw.startswith("file:"):
        if "mode=" not in raw:
            raw = raw + ("&" if "?" in raw else "?") + "mode=ro"
        return raw
    return Path(raw).resolve().as_uri() + "?mode=ro"


def load_market_regime_context(db_path: str = "") -> Dict[str, Any]:
    """加權對月線、費半夜盤漲跌。缺表或缺列就標 unavailable，不擋主流程。"""
    out = {
        "twii_regime": "unavailable",
        "us_sox_night_flag": "unavailable",
        "headwind_warning": False,
        "as_of": None,
        "systemic_risk_off": False,
        "systemic_risk_light": "green",
        "swing_structure_light": "unavailable",
        "tx_night_pct": None,
        "sox_pct": None,
        "twii_pct": None,
        "futures_oi_note": None,
        "futures_oi_neutral": True,
    }
    if not db_path:
        return out
    con = None
    try:
        uri = _readonly_sqlite_uri(db_path)  # file:...mode=ro
        con = sqlite3.connect(uri, uri=True, timeout=2)
        con.row_factory = sqlite3.Row
    except Exception:
        return out
    try:
        tw_rows = con.execute(
            "SELECT date, close, ma20 FROM index_daily WHERE symbol='TWII' "
            "AND close>0 ORDER BY date DESC LIMIT 2"
        ).fetchall()
        tw = tw_rows[0] if tw_rows else None
        if tw and tw["close"] and tw["ma20"]:
            close, ma = float(tw["close"]), float(tw["ma20"])
            if close < ma * 0.95:
                out["twii_regime"] = "broken"
            elif close < ma * 0.995:
                out["twii_regime"] = "bear"
            elif close > ma * 1.005:
                out["twii_regime"] = "bull"
            else:
                out["twii_regime"] = "neutral"
            out["as_of"] = str(tw["date"])
        if tw and tw["close"] and len(tw_rows) > 1 and tw_rows[1]["close"]:
            prev = float(tw_rows[1]["close"])
            if prev > 0:
                out["twii_pct"] = round((float(tw["close"]) / prev - 1.0) * 100.0, 2)
        row = con.execute("SELECT as_of, payload FROM us_overnight ORDER BY as_of DESC LIMIT 1").fetchone()
        if row and row["payload"]:
            payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
            pct = payload.get("sox_pct")
            if pct is None:
                pct = payload.get("soxx_post_pct")
            if pct is not None:
                pct = float(pct)
                out["sox_pct"] = pct
                if pct >= 0.5:
                    out["us_sox_night_flag"] = "tailwind"
                elif pct <= -0.5:
                    out["us_sox_night_flag"] = "headwind"
                else:
                    out["us_sox_night_flag"] = "neutral"
                out["as_of"] = out["as_of"] or str(row["as_of"])
        try:
            tx = con.execute(
                "SELECT date, pct_change FROM futures_daily WHERE symbol='TX' AND session='night' "
                "AND close>0 ORDER BY date DESC LIMIT 1"
            ).fetchone()
            if tx is not None and tx["pct_change"] is not None:
                out["tx_night_pct"] = float(tx["pct_change"])
                out["as_of"] = out["as_of"] or str(tx["date"])
        except sqlite3.OperationalError:
            pass
        try:
            oi = con.execute(
                "SELECT oi_net FROM futures_inst_oi WHERE contract='臺股期貨' AND item='外資及陸資' "
                "ORDER BY date DESC LIMIT 1"
            ).fetchone()
            if oi is not None and oi["oi_net"] is not None and int(oi["oi_net"]) < 0:
                out["futures_oi_note"] = FUTURES_OI_NEUTRAL_NOTE
        except sqlite3.OperationalError:
            pass
    except Exception:
        pass
    finally:
        if con is not None:
            con.close()
    out["swing_structure_light"] = _swing_structure_light(out["twii_regime"])
    systemic = (
        (out["tx_night_pct"] is not None and out["tx_night_pct"] <= SYSTEMIC_TX_NIGHT_PCT)
        or (out["sox_pct"] is not None and out["sox_pct"] <= SYSTEMIC_SOX_PCT)
        or (out["twii_pct"] is not None and out["twii_pct"] <= SYSTEMIC_TWII_PCT)
    )
    out["systemic_risk_off"] = bool(systemic)
    out["systemic_risk_light"] = "red" if systemic else "green"
    out["headwind_warning"] = bool(systemic)
    return out
