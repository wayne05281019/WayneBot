# -*- coding: utf-8 -*-
"""出場雙情勢保障層（高低卡主判之上）。

只做出場加嚴／觀望濾網：不准當買訊、不准發明個股 1～5 段號當操作令。
錨點一律來自官方日 K（開高低收＋量）；盤中未收不當收。
"""
from __future__ import annotations

import sqlite3
from dataclasses import asdict
from typing import Any, Dict, List, Optional, Sequence, Tuple

# 近窗：抓「大頂」用較長曆日，避免只看到反彈高當頂
PEAK_LOOKBACK_CAL_DAYS = 280
# 頂前中繼箱：頂點前尋找最後一段深回檔（代理「前次級第 4 浪區」）
PRE_PEAK_PULL_MIN_PCT = 12.0
# 費波
FIB_382 = 0.382
FIB_500 = 0.500
FIB_618 = 0.618


def _f(v: Any) -> Optional[float]:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    if n != n:
        return None
    return n


def _ymd(raw: Any) -> str:
    t = str(raw or "").replace("-", "")[:8]
    return t if len(t) == 8 and t.isdigit() else ""


def _pct(a: float, b: float) -> Optional[float]:
    if b == 0:
        return None
    return (a - b) / b * 100.0


def load_daily_bars(
    db_path: str, stock_id: str, *, since_ymd: str = ""
) -> List[Dict[str, Any]]:
    sid = str(stock_id or "").strip()
    if not sid or not db_path:
        return []
    since = _ymd(since_ymd)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    try:
        if since:
            rows = conn.execute(
                """
                SELECT date, open, high, low, close, volume
                FROM daily_quotes
                WHERE stock_id=? AND date>=?
                ORDER BY date ASC
                """,
                (sid, since),
            ).fetchall()
        else:
            rows = conn.execute(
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
        conn.close()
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


def _stock_name(db_path: str, stock_id: str) -> str:
    sid = str(stock_id or "").strip()
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        row = conn.execute(
            "SELECT stock_name FROM stock_directory WHERE stock_id=? LIMIT 1",
            (sid,),
        ).fetchone()
        if row and row[0]:
            return str(row[0])
        row = conn.execute(
            """
            SELECT stock_name FROM daily_quotes
            WHERE stock_id=? AND COALESCE(stock_name,'')!=''
            ORDER BY date DESC LIMIT 1
            """,
            (sid,),
        ).fetchone()
        return str(row[0]) if row and row[0] else sid
    except sqlite3.Error:
        return sid
    finally:
        conn.close()


def _hi20_close(bars: Sequence[Dict[str, Any]]) -> Optional[float]:
    if len(bars) < 2:
        return None
    win = bars[-20:] if len(bars) >= 20 else bars
    closes = [_f(b.get("close")) for b in win]
    closes = [c for c in closes if c is not None]
    return max(closes) if closes else None


def _find_peak_trough_rebound(
    bars: Sequence[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    if len(bars) < 30:
        return None
    last_day = str(bars[-1]["date"])
    # 只用到最近 PEAK_LOOKBACK_CAL_DAYS 曆日近似：取尾端最多 220 根
    win = list(bars[-220:]) if len(bars) > 220 else list(bars)
    peak_i = max(range(len(win)), key=lambda i: float(win[i]["high"]))
    peak = win[peak_i]
    after = win[peak_i:]
    if len(after) < 5:
        return None
    trough_i = min(range(len(after)), key=lambda i: float(after[i]["low"]))
    trough = after[trough_i]
    after_t = after[trough_i:]
    reb_i = max(range(len(after_t)), key=lambda i: float(after_t[i]["high"]))
    reb = after_t[reb_i]
    return {
        "peak_date": peak["date"],
        "peak_high": float(peak["high"]),
        "trough_date": trough["date"],
        "trough_low": float(trough["low"]),
        "rebound_date": reb["date"],
        "rebound_high": float(reb["high"]),
        "as_of": last_day,
        "last_close": float(win[-1]["close"]),
        "last_high": float(win[-1]["high"]),
        "last_low": float(win[-1]["low"]),
        "last_open": _f(win[-1].get("open")),
        "last_volume": float(win[-1].get("volume") or 0),
        "_win": win,
        "_peak_i": peak_i,
    }


def _prev_mid_box(
    win: Sequence[Dict[str, Any]], peak_i: int
) -> Dict[str, Any]:
    """頂前最後一段深回檔箱，代理「前次級第 4 浪區」。找不到就空。"""
    empty = {"ok": False, "high": None, "low": None, "low_date": "", "high_date": ""}
    if peak_i < 15:
        return empty
    # 自峰往前找：先見局部高，再往前一段下跌 >= PRE_PEAK_PULL_MIN_PCT
    best = None
    i = peak_i - 1
    while i >= 8:
        # local swing high before peak thrust
        h = float(win[i]["high"])
        # look back for pullback low
        left = win[max(0, i - 40) : i + 1]
        if len(left) < 6:
            i -= 1
            continue
        low_j = min(range(len(left)), key=lambda k: float(left[k]["low"]))
        pull_low = float(left[low_j]["low"])
        # high before that low
        before = left[: low_j + 1]
        if not before:
            i -= 1
            continue
        pre_high = max(float(b["high"]) for b in before)
        drop = _pct(pull_low, pre_high)
        if drop is None or drop > -PRE_PEAK_PULL_MIN_PCT:
            i -= 1
            continue
        # must recover toward peak (peak high > pre_high * 0.98)
        if float(win[peak_i]["high"]) < pre_high * 0.98:
            i -= 1
            continue
        box_high = pre_high
        box_low = pull_low
        # refine box high as max between pull low and peak
        mid = win[max(0, i - 40) + low_j : peak_i]
        if mid:
            # resistance shelf: max close/high in first half after pull
            shelf = mid[: max(3, len(mid) // 2)]
            if shelf:
                box_high = max(float(b["high"]) for b in shelf)
        best = {
            "ok": True,
            "high": round(box_high, 4),
            "low": round(box_low, 4),
            "low_date": left[low_j]["date"],
            "high_date": before[max(range(len(before)), key=lambda k: float(before[k]["high"]))][
                "date"
            ],
        }
        break
    return best or empty


def _fib_levels(peak: float, trough: float, rebound: float) -> Dict[str, Any]:
    up = rebound - trough
    down = peak - trough
    s1 = {
        "fib_382": round(rebound - up * FIB_382, 4) if up > 0 else None,
        "fib_500": round(rebound - up * FIB_500, 4) if up > 0 else None,
        "fib_618": round(rebound - up * FIB_618, 4) if up > 0 else None,
    }
    s2 = {
        "rebound_382": round(trough + down * FIB_382, 4) if down > 0 else None,
        "rebound_500": round(trough + down * FIB_500, 4) if down > 0 else None,
        "rebound_618": round(trough + down * FIB_618, 4) if down > 0 else None,
        "c_equal_target": round(trough, 4),
        "c_ext_1618": round(trough - down * 0.618, 4) if down > 0 else None,
    }
    return {"scenario1_retrace": s1, "scenario2_targets": s2}


def _near(px: float, level: Optional[float], tol_pct: float = 3.0) -> bool:
    if level is None or level == 0:
        return False
    return abs(px - level) / abs(level) * 100.0 <= tol_pct


def _lower_shadow_ratio(o: Optional[float], h: float, l: float, c: float) -> float:
    rng = h - l
    if rng <= 0:
        return 0.0
    body_low = min(o if o is not None else c, c)
    return max(0.0, (body_low - l) / rng)


def classify_exit_dual(
    db_path: str,
    stock_id: str,
    *,
    bars: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """產出單檔出場雙情勢狀態（觀察／加嚴，非買訊）。"""
    sid = str(stock_id or "").strip()
    name = _stock_name(db_path, sid) if db_path else sid
    out: Dict[str, Any] = {
        "ok": False,
        "stock_id": sid,
        "stock_name": name,
        "as_of": "",
        "note": "",
        "buy_signal": False,
        "auto_sell": False,
        "wave_labels_allowed": False,
    }
    series = list(bars) if bars is not None else load_daily_bars(db_path, sid)
    if len(series) < 40:
        out["note"] = "官方日K不足"
        return out
    core = _find_peak_trough_rebound(series)
    if not core:
        out["note"] = "抓不到頂／底／反彈錨"
        return out
    win = core.pop("_win")
    peak_i = int(core.pop("_peak_i"))
    mid = _prev_mid_box(win, peak_i)
    peak = float(core["peak_high"])
    trough = float(core["trough_low"])
    rebound = float(core["rebound_high"])
    last = float(core["last_close"])
    fib = _fib_levels(peak, trough, rebound)
    hi20 = _hi20_close(series)
    vs20 = _pct(last, hi20) if hi20 else None
    at_hi20 = bool(hi20 and last >= hi20 * 0.985)
    broke_mid = bool(mid.get("ok") and mid.get("low") is not None and trough < float(mid["low"]) * 0.995)
    # 反彈相對跌幅
    drop = peak - trough
    reb_frac = ((rebound - trough) / drop) if drop > 0 else None
    # 距反彈高
    vs_reb = _pct(last, rebound)
    # 是否靠近中繼箱反壓
    near_mid_res = bool(
        mid.get("ok")
        and (
            _near(last, _f(mid.get("high")), 3.5)
            or _near(last, _f(mid.get("low")), 3.5)
            or (
                mid.get("low") is not None
                and mid.get("high") is not None
                and float(mid["low"]) <= last <= float(mid["high"]) * 1.03
            )
        )
    )
    # 情勢偏向（克制：只給 bias，不報 1～5）
    # 已破中繼低 + 反彈撞回中繼／0.5 跌幅帶 + 收在反彈高附近轉弱 → 偏情勢二
    s2_resist = fib["scenario2_targets"].get("rebound_500")
    near_s2_res = _near(last, _f(s2_resist), 4.0) or _near(rebound, _f(s2_resist), 4.0)
    cooling = bool(vs_reb is not None and vs_reb <= -3.0)
    upper_shadow = False
    o, h, l, c = core.get("last_open"), float(core["last_high"]), float(core["last_low"]), last
    if h > l and o is not None:
        upper_shadow = ((h - max(o, c)) / (h - l)) >= 0.35 and c < o
    bias = "neutral"
    if broke_mid and (near_mid_res or near_s2_res) and (cooling or upper_shadow or at_hi20):
        bias = "scenario2_exit_tighten"  # 偏大B／反壓：出場加嚴
    elif broke_mid and reb_frac is not None and reb_frac >= 0.45 and last >= (fib["scenario1_retrace"]["fib_382"] or last):
        # 深修後強彈且仍在 0.382 之上：雙情勢並陳，但若已轉弱偏加嚴
        bias = "scenario2_exit_tighten" if (cooling and near_mid_res) else "dual_watch"
    elif not broke_mid and at_hi20:
        bias = "hi20_exit_assist"
    else:
        bias = "dual_watch"

    s1 = fib["scenario1_retrace"]
    # 破關鍵防守？
    guard = s1.get("fib_618")
    if mid.get("ok") and mid.get("low") is not None:
        # 情勢一極限防守取較高者（較緊）
        guard = max(float(guard or 0), float(mid["low"])) if guard else float(mid["low"])
    broke_guard = bool(guard and last < float(guard) * 0.995)
    shadow = _lower_shadow_ratio(o, h, l, c)
    stabilized = bool(broke_guard and shadow >= 0.40 and c > l * 1.01)
    if broke_guard and not stabilized:
        action = "must_exit_no_catch"
        action_zh = "破防守無止穩：必須離／禁接刀"
    elif bias == "scenario2_exit_tighten" or (at_hi20 and near_mid_res):
        action = "exit_tighten"
        action_zh = "高低卡宜減／離開；浪偏反壓：加速離、不回補追高"
    elif at_hi20:
        action = "exit_assist_hi20"
        action_zh = "貼近20高：做出場協助（如何賣），波浪僅加嚴不加買"
    elif bias == "dual_watch":
        action = "observe_dual"
        action_zh = "雙情勢並陳：跟高低卡節奏；破關鍵防守才升離場"
    else:
        action = "observe"
        action_zh = "觀察；進出場仍以高低卡為主"

    # 回測觀察帶
    observe_band = None
    if s1.get("fib_500") and s1.get("fib_382"):
        observe_band = (
            round(min(float(s1["fib_500"]), float(s1["fib_382"])), 2),
            round(max(float(s1["fib_500"]), float(s1["fib_382"])), 2),
        )

    out.update(
        {
            "ok": True,
            "as_of": core["as_of"],
            "anchors": {
                "peak_date": core["peak_date"],
                "peak_high": peak,
                "trough_date": core["trough_date"],
                "trough_low": trough,
                "rebound_date": core["rebound_date"],
                "rebound_high": rebound,
                "last_close": last,
                "broke_prev_mid_low": broke_mid,
                "mid_box": mid,
            },
            "hi20_close": hi20,
            "vs_hi20_pct": round(vs20, 2) if vs20 is not None else None,
            "at_hi20": at_hi20,
            "fib": fib,
            "bias": bias,
            "action": action,
            "action_zh": action_zh,
            "guard_price": round(float(guard), 2) if guard else None,
            "broke_guard": broke_guard,
            "stabilized_at_guard": stabilized,
            "observe_band": observe_band,
            "scenario2_c_targets": {
                "equal": fib["scenario2_targets"].get("c_equal_target"),
                "ext_1618": fib["scenario2_targets"].get("c_ext_1618"),
            },
            "rebound_frac_of_drop": round(reb_frac, 3) if reb_frac is not None else None,
            "cooling_from_rebound": cooling,
            "note": "非買訊；不自動賣；不准發明段號",
        }
    )
    return out


def format_exit_dual_line(snap: Dict[str, Any]) -> str:
    """一行話筒可讀摘要。"""
    if not snap.get("ok"):
        return f"{snap.get('stock_id') or ''} {snap.get('stock_name') or ''}｜{snap.get('note') or '無狀態'}"
    sid = snap.get("stock_id")
    name = snap.get("stock_name")
    as_of = snap.get("as_of")
    last = snap.get("anchors", {}).get("last_close")
    peak = snap.get("anchors", {}).get("peak_high")
    trough = snap.get("anchors", {}).get("trough_low")
    reb = snap.get("anchors", {}).get("rebound_high")
    band = snap.get("observe_band")
    guard = snap.get("guard_price")
    band_s = f"{band[0]}～{band[1]}" if band else "—"
    return (
        f"{sid} {name}｜as_of {as_of} 收 {last}｜"
        f"頂 {peak}→底 {trough}→彈 {reb}｜"
        f"{snap.get('action_zh')}｜"
        f"回測觀察 {band_s}｜破位升離 {guard if guard else '—'}"
    )


def format_exit_dual_block(snap: Dict[str, Any]) -> str:
    """多行說明（範例展示／靜默對質用）。"""
    line = format_exit_dual_line(snap)
    if not snap.get("ok"):
        return line
    a = snap.get("anchors") or {}
    mid = a.get("mid_box") or {}
    s1 = (snap.get("fib") or {}).get("scenario1_retrace") or {}
    s2 = (snap.get("fib") or {}).get("scenario2_targets") or {}
    bits = [
        line,
        f"  中繼箱(代理) {'%.2f～%.2f' % (mid['low'], mid['high']) if mid.get('ok') else '不足'}｜破中繼低={a.get('broke_prev_mid_low')}",
        f"  情勢一回測 0.382/0.5/0.618＝{s1.get('fib_382')}/{s1.get('fib_500')}/{s1.get('fib_618')}",
        f"  情勢二反壓 0.5跌幅帶＝{s2.get('rebound_500')}｜等長底＝{s2.get('c_equal_target')}｜延伸＝{s2.get('c_ext_1618')}",
        f"  20高={snap.get('hi20_close')}（距 {snap.get('vs_hi20_pct')}%）｜bias={snap.get('bias')}｜action={snap.get('action')}",
        "  ※高低卡主判；波浪只做出場加嚴。非買訊、不自動賣、不報段號。",
    ]
    return "\n".join(bits)


def classify_many(
    db_path: str, stock_ids: Sequence[str]
) -> List[Dict[str, Any]]:
    return [classify_exit_dual(db_path, sid) for sid in stock_ids]
