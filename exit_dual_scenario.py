# -*- coding: utf-8 -*-
"""出場雙情勢保障層（高低卡主判之上）。

只做出場加嚴／觀望濾網：不准當買訊、不准發明個股 1～5 段號當操作令。
錨點來自官方日 K。開市日融合前，最後一根用當下開高低收＋量（不寫庫）；已有今日官方收不蓋。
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


def _apply_session_quote(
    bars: Sequence[Dict[str, Any]],
    rt: Optional[Dict[str, Any]],
    *,
    today: str = "",
) -> List[Dict[str, Any]]:
    """把當下開高低收量貼上最後一根。已有今日官方收就不蓋。不寫庫。"""
    series = [dict(b) for b in bars]
    if not series or not rt:
        return series
    try:
        from live_quote import session_bar_from_mis, taipei_today_str
    except Exception:
        return series
    sess = session_bar_from_mis(rt)
    if not sess or float(sess.get("close") or 0) <= 0:
        return series
    day = _ymd(today) or _ymd(taipei_today_str())
    if not day:
        return series
    last = series[-1]
    if str(last.get("date") or "") > day:
        return series
    if str(last.get("date") or "") == day and not last.get("is_live"):
        return series
    bar = {
        "date": day,
        "open": sess.get("open"),
        "high": float(sess["high"]),
        "low": float(sess["low"]),
        "close": float(sess["close"]),
        "volume": float(sess.get("volume") or 0),
        "is_live": True,
    }
    if str(last.get("date") or "") == day:
        return series[:-1] + [bar]
    return series + [bar]


def with_session_bar(
    db_path: str,
    stock_id: str,
    bars: Sequence[Dict[str, Any]],
    *,
    merge_session: bool = True,
) -> List[Dict[str, Any]]:
    """開市日 08:50 起、庫還沒今天官方收：合併當下 K＋量。失敗維持原柱。"""
    series = [dict(b) for b in bars]
    if not merge_session or not series:
        return series
    try:
        from datetime import time as dt_time

        from live_quote import fetch_lookup_quote, taipei_now
        from trading_calendar import is_tw_open_calendar_day
    except Exception:
        return series
    try:
        now = taipei_now()
        today = now.strftime("%Y%m%d")
        # 08:50 起到當日結束都貼當下。16:30 融合若還沒寫進庫，縮圖不能停在昨日。
        if (
            now.weekday() >= 5
            or now.time() < dt_time(8, 50)
            or not is_tw_open_calendar_day(today)
        ):
            return series
    except Exception:
        return series
    market = ""
    try:
        con = sqlite3.connect(str(db_path), timeout=15.0)
        try:
            sid = str(stock_id or "").strip()
            row = con.execute(
                "SELECT market FROM daily_quotes WHERE stock_id=? ORDER BY date DESC LIMIT 1",
                (sid,),
            ).fetchone()
            if not row:
                row = con.execute(
                    "SELECT '興櫃' FROM emerging_quotes WHERE stock_id=? LIMIT 1",
                    (sid,),
                ).fetchone()
            market = str(row[0] or "") if row else ""
        finally:
            con.close()
    except sqlite3.Error:
        market = ""
    try:
        rt = fetch_lookup_quote(str(stock_id or "").strip(), market, db_path)
    except Exception:
        return series
    return _apply_session_quote(series, rt)


def load_daily_bars(
    db_path: str, stock_id: str, *, since_ymd: str = ""
) -> List[Dict[str, Any]]:
    sid = str(stock_id or "").strip()
    if not sid or not db_path:
        return []
    since = _ymd(since_ymd)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    rows = []
    try:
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
            rows = []
        if not rows:
            try:
                if since:
                    rows = conn.execute(
                        """
                        SELECT date, open, high, low, close, volume
                        FROM emerging_quotes
                        WHERE stock_id=? AND date>=?
                        ORDER BY date ASC
                        """,
                        (sid, since),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT date, open, high, low, close, volume
                        FROM emerging_quotes
                        WHERE stock_id=?
                        ORDER BY date ASC
                        """,
                        (sid,),
                    ).fetchall()
            except sqlite3.Error:
                rows = []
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


def _usable_name(sid: str, raw: str) -> str:
    """股名。空的、或只剩代號，不當名字。"""
    code = str(sid or "").strip()
    nm = str(raw or "").strip()
    if code and nm.startswith(code):
        nm = nm[len(code):].strip(" 　-|｜")
    if not nm or nm == code:
        return ""
    return nm


def _stock_name(db_path: str, stock_id: str) -> str:
    sid = str(stock_id or "").strip()
    if not sid:
        return ""
    try:
        from universe import official_stock_name

        got = _usable_name(sid, official_stock_name(sid, db_path))
        if got:
            return got
    except Exception:
        pass
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    try:
        row = conn.execute(
            "SELECT stock_name FROM stock_directory WHERE stock_id=? LIMIT 1",
            (sid,),
        ).fetchone()
        got = _usable_name(sid, str(row[0]) if row and row[0] else "")
        if got:
            return got
        row = conn.execute(
            """
            SELECT stock_name FROM daily_quotes
            WHERE stock_id=? AND COALESCE(stock_name,'')!=''
            ORDER BY date DESC LIMIT 1
            """,
            (sid,),
        ).fetchone()
        return _usable_name(sid, str(row[0]) if row and row[0] else "")
    except sqlite3.Error:
        return ""
    finally:
        conn.close()


def _header_identity(sid: str, name: str, db_path: str = "") -> str:
    """頂欄「代號 股名」。名稱空了或等於代號，再查一次。"""
    code = str(sid or "").strip()
    nm = _usable_name(code, name)
    if not nm and db_path:
        nm = _stock_name(db_path, code)
    return f"{code} {nm}".strip()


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
    merge_session: bool = True,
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
    raw = list(bars) if bars is not None else load_daily_bars(db_path, sid)
    series = with_session_bar(db_path, sid, raw, merge_session=merge_session)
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
    mid_hi = _f(mid.get("high"))
    if action == "exit_tighten" and mid_hi and last > float(mid_hi) * 1.01:
        action = "observe_dual"
        action_zh = "收盤已站上中繼反壓，不喊加速離。進出仍跟高低卡"
    if s2_resist and last > float(s2_resist) * 1.01:
        action_zh = "已站上跌段 0.5 反壓區（處於過壓獲利了結帶，跌回則加速撤）"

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
            "last_volume": core.get("last_volume"),
            "session_live": bool(series and series[-1].get("is_live")),
            "note": "非買訊；不自動賣；不准發明段號",
        }
    )
    return out


def _vs_level_pct(last: Any, level: Any) -> Optional[float]:
    """距現價％。高於現價為正、低於現價為負，分母是現價。"""
    try:
        spot = float(last)
        level_px = float(level)
    except (TypeError, ValueError):
        return None
    if spot == 0:
        return None
    return round((level_px - spot) / abs(spot) * 100.0, 1)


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
        f"{sid} {name}｜as_of {as_of} 收 {last}"
        f"{' 當下' if snap.get('session_live') else ''}｜"
        f"量 {int(float(snap.get('last_volume') or 0))}｜"
        f"頂 {peak}→底 {trough}→彈 {reb}｜"
        f"{snap.get('action_zh')}｜"
        f"回測觀察 {band_s}｜破位升離 {guard if guard else '—'}"
    )


def _action_zh_short(snap: Dict[str, Any]) -> str:
    """話筒圖說用短句（約一螢幕行）；完整句仍在 snap['action_zh']。"""
    act = str(snap.get("action") or "")
    return {
        "must_exit_no_catch": "必須離／禁接刀",
        "exit_tighten": "宜減／離開（偏反壓）",
        "exit_assist_hi20": "貼近20高：出場協助",
        "observe_dual": "雙情勢並陳；破防守才升離",
        "observe": "觀察；進出場看高低卡",
    }.get(act, str(snap.get("action_zh") or "觀察")[:22])


def format_exit_dual_caption(
    snap: Dict[str, Any], *, buy: Optional[Dict[str, Any]] = None
) -> str:
    """Telegram 圖說：出場狀態＋距破位／反壓；非買訊。能一行就一行。"""
    if not snap.get("ok"):
        return f"出場雙情勢暫略｜{snap.get('note') or '無狀態'}。不是買訊。"
    a = snap.get("anchors") or {}
    last = a.get("last_close")
    mid = a.get("mid_box") or {}
    focus = _exit_dual_focus_levels(snap)
    mid_lv = next((px for px, _, lab, _st in focus if lab.startswith("中繼")), None)
    if mid_lv is None and mid.get("ok"):
        mid_lv = mid.get("low")
    guard = next((px for px, _, lab, _st in focus if lab.startswith("真防守")), None)
    if guard is None:
        guard = snap.get("guard_price")
    resist = next((px for px, _, lab, _st in focus if lab.startswith("反壓")), None)
    vs_m = _vs_level_pct(last, mid_lv)
    vs_g = _vs_level_pct(last, guard)
    vs_r = _vs_level_pct(last, resist)
    broke = bool(a.get("broke_prev_mid_low"))
    px = _fmt_price_safe
    bits = [
        f"{snap.get('stock_id')} {snap.get('stock_name') or ''}｜{snap.get('as_of')} 收 {px(last)}"
        f"{' 當下' if snap.get('session_live') else ''}"
        f"｜量 {int(float(snap.get('last_volume') or 0))}",
        f"出場｜{_action_zh_short(snap)}",
    ]
    if mid_lv is not None and vs_m is not None:
        bits.append(
            f"中繼箱底 {px(mid_lv)}｜距 {vs_m:+.1f}%｜"
            f"{'現在下方' if vs_m < 0 else '現在上方'}"
            f"{'｜中繼曾破' if broke else ''}"
        )
    if guard is not None and vs_g is not None:
        bits.append(
            f"真防守 {px(guard)}｜距 {vs_g:+.1f}%｜"
            f"{'現在下方' if vs_g < 0 else '現在上方'}"
        )
    elif guard is not None:
        bits.append(f"真防守 {px(guard)}")
    if resist is not None and vs_r is not None:
        bits.append(f"反壓 {px(resist)}｜距 {vs_r:+.1f}%")
    if buy and buy.get("ok"):
        if buy.get("leave_zero"):
            bits.append(
                f"買觸發｜地板 {px(buy.get('cal60_low'))}｜獲利 {buy.get('profit_pct')}%"
            )
        else:
            bits.append(
                f"獲利地板（觀察）｜{px(buy.get('cal60_low'))}｜獲利 {buy.get('profit_pct')}%"
            )
    bits.append("※中繼箱底／真防守≠買點；高低卡主判；不自動賣、不報段號。")
    return "\n".join(bits)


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


def _date_idx(bars: Sequence[Dict[str, Any]], ymd: str) -> Optional[int]:
    want = _ymd(ymd)
    if not want:
        return None
    for i, b in enumerate(bars):
        if str(b.get("date")) == want:
            return i
    return None


def _exit_dual_focus_levels(snap: Dict[str, Any]) -> List[Tuple[float, str, str, str]]:
    """依當前 bias 只留該看的線：回傳 (價, 色, 短標, 線型)。

    線型：solid／dash／band_lo／band_hi。不准一次畫滿全部費波。
    """
    a = snap.get("anchors") or {}
    mid = a.get("mid_box") or {}
    s1 = (snap.get("fib") or {}).get("scenario1_retrace") or {}
    s2 = (snap.get("fib") or {}).get("scenario2_targets") or {}
    bias = str(snap.get("bias") or "")
    action = str(snap.get("action") or "")
    hi20 = snap.get("hi20_close")
    out: List[Tuple[float, str, str, str]] = []

    def _add(lv: Any, col: str, lab: str, style: str) -> None:
        if lv is None:
            return
        try:
            out.append((float(lv), col, lab, style))
        except (TypeError, ValueError):
            return

    guard = snap.get("guard_price")
    # 必須離：中繼箱底＋真防守＋20高（禁接刀），不准再疊回測帶
    if action == "must_exit_no_catch":
        if mid.get("ok"):
            _add(mid.get("low"), "#1565c0", "中繼箱底", "solid")
        _add(guard, "#0d47a1", "真防守", "solid")
        _add(hi20, "#c62828", "20高", "dash")
        return _dedupe_focus(out)

    # 決策 B：中繼箱底與真防守分開畫（真防守＝max(fib618, mid低)）
    show_floor = action in {
        "exit_tighten",
        "exit_assist_hi20",
        "observe_dual",
        "observe",
        "must_exit_no_catch",
    } or bias in {
        "scenario2_exit_tighten",
        "hi20_exit_assist",
        "dual_watch",
        "observe",
        "scenario1_observe",
    }
    if show_floor:
        if mid.get("ok") and mid.get("low") is not None:
            _add(mid["low"], "#1565c0", "中繼箱底", "solid")
        _add(guard, "#0d47a1", "真防守", "solid")

    # 情勢二加嚴：反壓 0.5 跌幅帶（主線）；不再另畫 20高搶視線
    if bias == "scenario2_exit_tighten" or action == "exit_tighten":
        _add(s2.get("rebound_500"), "#C084FC", "反壓", "solid")

    # 情勢一／雙看／純觀望：回測帶一條色帶（0.382～0.5）
    if bias in {"scenario1_observe", "observe", "dual_watch"} or action in {
        "observe_dual",
        "observe",
    }:
        lo = s1.get("fib_500")
        hi = s1.get("fib_382")
        if lo is not None and hi is not None:
            _add(min(float(lo), float(hi)), "#ef6c00", "回測帶下", "band_lo")
            _add(max(float(lo), float(hi)), "#ef6c00", "回測帶上", "band_hi")
        else:
            _add(s1.get("fib_500"), "#FBBF24", "回測0.5", "dash")

    # 20高協助才畫 20高
    if action == "exit_assist_hi20" or bias == "hi20_exit_assist":
        _add(hi20, "#c62828", "20高", "dash")

    return _dedupe_focus(out)


def _dedupe_focus(
    rows: List[Tuple[float, str, str, str]],
) -> List[Tuple[float, str, str, str]]:
    """同價合併標名（破位＝20高時寫成「破位／20高」），避免雙線互蓋。"""
    by_px: Dict[float, Tuple[float, str, str, str]] = {}
    order: List[float] = []
    for px, col, lab, style in rows:
        key = round(float(px), 4)
        if key not in by_px:
            by_px[key] = (float(px), col, lab, style)
            order.append(key)
            continue
        old_px, old_col, old_lab, old_style = by_px[key]
        names = []
        for part in (old_lab, lab):
            for bit in str(part).split("／"):
                if bit and bit not in names:
                    names.append(bit)
        # solid 優先於 dash
        new_style = old_style if old_style == "solid" or style != "solid" else style
        new_col = old_col if new_style == old_style else (col if style == "solid" else old_col)
        by_px[key] = (old_px, new_col, "／".join(names), new_style)
    return [by_px[k] for k in order]


def buy_watch_overlay(
    db_path: str,
    stock_id: str,
    *,
    bars: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """高低卡買點觀察（與出場破位分開）：60曆日收盤低＋剛離零是否觸發。

    只註記觀察線／是否觸發；破位線不是買點。
    """
    out: Dict[str, Any] = {
        "ok": False,
        "cal60_low": None,
        "profit_pct": None,
        "yest_profit_pct": None,
        "leave_zero": False,
        "leave_zero_reason": "",
        "note": "",
    }
    try:
        import pandas as pd
        from decision_card_signals import (
            cal60_low_close_at,
            leave_zero_screen_ok,
            profit_pct_cal60_series,
        )
        from wayne_navigator import frame_for_cal60_profit
    except Exception as exc:  # pragma: no cover
        out["note"] = f"買點模組不可用：{exc}"
        return out
    bars = list(bars) if bars is not None else load_daily_bars(db_path, stock_id)
    if len(bars) < 40:
        out["note"] = "官方日K不足"
        return out
    pdf = frame_for_cal60_profit(
        pd.DataFrame(
            [
                {
                    "date": b["date"],
                    "open": b["open"],
                    "high": b["high"],
                    "low": b["low"],
                    "close": b["close"],
                    "volume": b["volume"],
                }
                for b in bars
            ]
        ),
        db_path,
    )
    profits = profit_pct_cal60_series(pdf)
    if len(profits) < 2:
        out["note"] = "獲利欄不足"
        return out
    floor = float(cal60_low_close_at(pdf, -1) or 0)
    pt = float(profits.iloc[-1])
    py = float(profits.iloc[-2])
    hit, reason = leave_zero_screen_ok(py, pt)
    out.update(
        {
            "ok": True,
            "cal60_low": round(floor, 4) if floor else None,
            "profit_pct": round(pt, 2),
            "yest_profit_pct": round(py, 2),
            "leave_zero": bool(hit),
            "leave_zero_reason": str(reason or ""),
            "note": (
                f"黃金買點已觸發｜{reason}"
                if hit
                else f"黃金買點未觸發｜獲利 {pt:.1f}%（昨 {py:.1f}%）｜60曆日收低 {_fmt_price_safe(floor)}"
            ),
        }
    )
    return out


def _fmt_price_safe(p: Any) -> str:
    try:
        from wayne_navigator import _fmt_price

        return _fmt_price(p)
    except Exception:
        try:
            return f"{float(p):.2f}"
        except (TypeError, ValueError):
            return "—"


def _wrap_head(text: str, width: int = 34) -> str:
    """副標依字數換行，避免蓋住下一行圖窗。"""
    raw = " ".join(str(text or "").split())
    if len(raw) <= width:
        return raw
    lines: List[str] = []
    buf = ""
    for ch in raw:
        buf += ch
        if len(buf) >= width and ch in "，、；。｜":
            lines.append(buf)
            buf = ""
            if len(lines) >= 2:
                break
    if buf and len(lines) < 3:
        lines.append(buf)
    return "\n".join(lines)


def render_exit_dual_png(
    db_path: str,
    stock_id: str,
    out_path: str,
    *,
    snap: Optional[Dict[str, Any]] = None,
    bars: Optional[Sequence[Dict[str, Any]]] = None,
    max_bars: int = 160,
    show_buy_watch: bool = True,
    merge_session: bool = True,
) -> Dict[str, Any]:
    """把頂／底／彈＋當前情勢線畫在日 K 上（本機對圖用）。

    開市日融合前最後一根是當下開高低收＋量。show_buy_watch＝同圖加高低卡買點觀察；
    破位仍只做出場，不准標成買點。字不准壓 K。
    """
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.gridspec import GridSpec
    from wayne_navigator import _fp, _fmt_price, paint_lookup_ohlc_candles

    sid = str(stock_id or "").strip()
    raw = list(bars) if bars is not None else load_daily_bars(db_path, sid)
    series = (
        list(raw)
        if bars is not None
        else with_session_bar(db_path, sid, raw, merge_session=merge_session)
    )
    if (
        snap is None
        or (
            series
            and str(series[-1].get("date") or "") != str(snap.get("as_of") or "")
        )
    ):
        snap = classify_exit_dual(db_path, sid, bars=series, merge_session=False)
    if not snap.get("ok"):
        return {"ok": False, "path": "", "note": snap.get("note") or "無狀態"}
    bars = series
    if len(bars) < 40:
        return {"ok": False, "path": "", "note": "官方日K不足"}
    buy = (
        buy_watch_overlay(db_path, sid, bars=series) if show_buy_watch else {"ok": False}
    )
    # 圖窗必須包到頂／底／彈錨點，不准裁掉頂只剩反彈
    need = max(40, int(max_bars))
    peak_day = _ymd(str((snap.get("anchors") or {}).get("peak_date") or ""))
    if peak_day:
        for i, b in enumerate(bars):
            if str(b.get("date")) == peak_day:
                need = max(need, len(bars) - max(0, i - 20))
                break
    view = list(bars[-need:]) if len(bars) > need else list(bars)
    xs = np.arange(len(view), dtype=float)
    opens = np.array([float(b["open"] or b["close"]) for b in view], dtype=float)
    highs = np.array([float(b["high"]) for b in view], dtype=float)
    lows = np.array([float(b["low"]) for b in view], dtype=float)
    closes = np.array([float(b["close"]) for b in view], dtype=float)

    a = snap.get("anchors") or {}
    peak_i = _date_idx(view, str(a.get("peak_date") or ""))
    trough_i = _date_idx(view, str(a.get("trough_date") or ""))
    reb_i = _date_idx(view, str(a.get("rebound_date") or ""))
    focus = _exit_dual_focus_levels(snap)
    last = float(a.get("last_close") or closes[-1])

    vols = np.array([float(b.get("volume") or 0) for b in view], dtype=float)
    bg = "#0b0f17"
    # 1920×1080。副標換行，左側膠囊帶價與距現價％。
    fig = plt.figure(figsize=(12.8, 7.2), dpi=150, facecolor=bg)
    gs = GridSpec(
        3,
        2,
        figure=fig,
        height_ratios=[0.16, 0.58, 0.26],
        width_ratios=[0.72, 0.28],
        hspace=0.08,
        wspace=0.02,
        left=0.05,
        right=0.98,
        top=0.97,
        bottom=0.07,
    )
    ax_head = fig.add_subplot(gs[0, :])
    ax = fig.add_subplot(gs[1, 0])
    ax_vol = fig.add_subplot(gs[2, 0], sharex=ax)
    ax_side = fig.add_subplot(gs[1:, 1])
    for a0 in (ax_head, ax, ax_vol, ax_side):
        a0.set_facecolor(bg)
    ax_head.axis("off")
    ax_side.axis("off")

    # —— 圖外狀態條（不准蓋 K）——
    name = _header_identity(sid, str(snap.get("stock_name") or ""), db_path)
    as_of = str(snap.get("as_of") or "")
    if len(as_of) == 8 and as_of.isdigit():
        as_of = f"{as_of[:4]}/{as_of[4:6]}/{as_of[6:]}"
    name_art = ax_head.text(
        0.0,
        0.84,
        name,
        transform=ax_head.transAxes,
        ha="left",
        va="center",
        fontsize=15,
        color="#F8FAFC",
        fontproperties=_fp(14, "bold"),
        clip_on=False,
        zorder=6,
    )
    meta_art = ax_head.text(
        0.36,
        0.84,
        f"｜{as_of} "
        f"{'現價' if snap.get('session_live') else '收盤'} {_fmt_price(last)}"
        f"｜量 {int(float(snap.get('last_volume') or 0))}",
        transform=ax_head.transAxes,
        ha="left",
        va="center",
        fontsize=15,
        color="#F8FAFC",
        fontproperties=_fp(14, "bold"),
        clip_on=False,
        zorder=6,
    )
    # 中繼箱底／真防守／反壓一眼讀（兩條分開）
    _mid_lv = None
    _guard_lv = None
    _resist_lv = None
    for px, _col, lab, style in focus:
        if lab.startswith("中繼"):
            _mid_lv = px
        if lab.startswith("真防守"):
            _guard_lv = px
        if lab.startswith("反壓"):
            _resist_lv = px
    mid_broke = bool(a.get("broke_prev_mid_low"))
    vs_m = _vs_level_pct(last, _mid_lv)
    vs_g = _vs_level_pct(last, _guard_lv)
    vs_r = _vs_level_pct(last, _resist_lv)
    dist_bits = []
    if _mid_lv is not None and vs_m is not None:
        now_s = "現在下方" if vs_m < 0 else "現在上方"
        hist_s = "｜中繼曾破" if mid_broke else ""
        dist_bits.append(
            f"中繼箱底 {_fmt_price(_mid_lv)}（{vs_m:+.1f}%｜{now_s}{hist_s}）"
        )
    if _guard_lv is not None and vs_g is not None:
        now_s = "現在下方" if vs_g < 0 else "現在上方"
        dist_bits.append(
            f"真防守 {_fmt_price(_guard_lv)}（{vs_g:+.1f}%｜{now_s}）"
        )
    if _resist_lv is not None and vs_r is not None:
        dist_bits.append(f"反壓 {_fmt_price(_resist_lv)}（{vs_r:+.1f}%）")
    hi20 = snap.get("hi20_close")
    vs_h = _vs_level_pct(last, hi20)
    if hi20 is not None and vs_h is not None:
        dist_bits.append(f"20高 {_fmt_price(hi20)}（{vs_h:+.1f}%）")
    reb_px = a.get("rebound_high")
    vs_reb = _vs_level_pct(last, reb_px)
    if reb_px is not None and vs_reb is not None:
        dist_bits.append(f"彈 {_fmt_price(reb_px)}（{vs_reb:+.1f}%）")
    d0 = str(view[0].get("date") or "")
    d1 = str(view[-1].get("date") or "")
    date_span = f"圖窗 {d0}～{d1}" if d0 and d1 else ""
    dist_s = "｜".join(dist_bits) if dist_bits else "※中繼箱底／真防守≠買點"
    if date_span:
        dist_s = f"{date_span}｜{dist_s}"
    action_line = (
        f"出場｜{snap.get('action_zh') or ''}｜頂 {_fmt_price(a.get('peak_high'))}"
        f"→底 {_fmt_price(a.get('trough_low'))}→彈 {_fmt_price(a.get('rebound_high'))}"
    )
    ax_head.text(
        0.0,
        0.28,
        _wrap_head(action_line, 52),
        transform=ax_head.transAxes,
        ha="left",
        va="center",
        fontsize=10,
        color="#E2E8F0",
        fontproperties=_fp(10),
        clip_on=True,
    )
    buy_line = "獲利地板｜高低卡資料不足"
    buy_col = "#78909c"
    if buy.get("ok"):
        if buy.get("leave_zero"):
            buy_line = (
                f"買觸發｜60曆日收低 {_fmt_price(buy.get('cal60_low'))}"
                f"｜獲利 {buy.get('profit_pct')}%"
            )
            buy_col = "#2e7d32"
        else:
            buy_line = (
                f"獲利地板（觀察）｜{_fmt_price(buy.get('cal60_low'))}"
                f"｜獲利 {buy.get('profit_pct')}%"
            )
            buy_col = "#CBD5E1"
    ax.grid(True, color="#334155", lw=0.5, zorder=0)
    for sp in ax.spines.values():
        sp.set_color("#64748B")
    ax.tick_params(colors="#CBD5E1")
    paint_lookup_ohlc_candles(ax, xs, opens, highs, lows, closes)

    n = len(view)
    # 水平線停在最後一根左側，避免切過最新 K 實體
    x_line_end = max(0.0, n - 1.6)

    # 回測帶（最多一條色帶）
    band_lo = next((p for p, _, _, st in focus if st == "band_lo"), None)
    band_hi = next((p for p, _, _, st in focus if st == "band_hi"), None)
    if band_lo is not None and band_hi is not None:
        ax.fill_between(
            [-0.5, x_line_end],
            [band_lo, band_lo],
            [band_hi, band_hi],
            color="#ffcc80",
            alpha=0.22,
            zorder=1,
            linewidth=0,
        )

    # 主線：只畫 focus；線停在右側空白前；破位／反壓左側內標（對齊買觀察）
    for px, col, lab, style in focus:
        if style in {"band_lo", "band_hi"}:
            continue
        ls = "-" if style == "solid" else (0, (4, 2))
        lw = 2.15 if style == "solid" else 1.3
        ax.plot(
            [-0.5, x_line_end],
            [px, px],
            color=("#38BDF8" if str(lab).startswith(("中繼", "真防守")) else col),
            lw=lw,
            ls=ls,
            zorder=4,
            solid_capstyle="butt",
        )
        # 價位膠囊改放右側圖例，不准壓在左側 K 線上。

    # 高低卡買點觀察線（60曆日收低）：綠虛線；≠破位、≠自動買
    buy_floor = None
    if buy.get("ok") and buy.get("cal60_low") is not None:
        try:
            buy_floor = float(buy["cal60_low"])
        except (TypeError, ValueError):
            buy_floor = None
    if buy_floor is not None and buy_floor > 0:
        # 買點觀察線加粗＋左側內標，跟出場藍／紫線一眼分開
        ax.plot(
            [-0.5, x_line_end],
            [buy_floor, buy_floor],
            color="#4ADE80",
            lw=2.6,
            ls=(0, (8, 2.5)),
            zorder=5,
            solid_capstyle="butt",
        )
        # 獲利地板只留右側圖例，不在 K 線左側再蓋一顆膠囊。

    # 頂／底／彈：日期豎線＋下方短標，不准在 K 上打點蓋實體
    marks = [
        (peak_i, a.get("peak_high"), "頂", "#FF7A85"),
        (trough_i, a.get("trough_low"), "底", "#4ADE80"),
        (reb_i, a.get("rebound_high"), "彈", "#e65100"),
    ]
    ys = list(highs) + list(lows) + [last]
    for _, px, _, _ in marks:
        if px is not None:
            ys.append(float(px))
    for px, _, _, _ in focus:
        ys.append(float(px))
    if buy_floor is not None:
        ys.append(buy_floor)
    lo, hi = min(ys), max(ys)
    pad = (hi - lo) * 0.08 or 1.0
    ax.set_ylim(lo - pad, hi + pad)
    y0, y1 = ax.get_ylim()
    span = max(y1 - y0, 1e-6)

    for ii, px, lab, col in marks:
        if ii is None or px is None:
            continue
        ax.axvline(ii, color=col, lw=0.9, ls=(0, (2, 2)), alpha=0.55, zorder=2)
        # 標在圖底外側（資料座標略低於 ylim），不進實體
        ax.text(
            ii,
            y0 + span * 0.015,
            lab,
            ha="center",
            va="bottom",
            fontsize=9,
            color=col,
            fontproperties=_fp(9, "bold"),
            zorder=6,
            bbox=dict(boxstyle="round,pad=0.12", facecolor="#1E293B", edgecolor="#94A3B8", linewidth=0.6),
        )

    step = max(1, n // 8)
    ticks = list(range(0, n, step))
    if ticks[-1] != n - 1:
        ticks.append(n - 1)
    if len(ticks) >= 2 and ticks[-1] - ticks[-2] < 5:
        ticks.pop(-2)
    ax.set_xticks(ticks)
    ax.tick_params(labelbottom=False)
    ax.set_xlim(-1, n + 0.2)

    # 日成交量（官方 volume）；時間軸寫清日期區間
    vol_colors = [
        "#FB7185" if closes[i] >= opens[i] else "#34D399" for i in range(n)
    ]
    ax_vol.bar(xs, vols, width=0.72, color=vol_colors, alpha=1.0, zorder=2)
    ax_vol.grid(True, color="#334155", lw=0.5, zorder=0)
    for sp in ax_vol.spines.values():
        sp.set_color("#64748B")
    ax_vol.tick_params(colors="#CBD5E1")
    ax_vol.set_xticks(ticks)
    ax_vol.set_xticklabels(
        [str(view[i]["date"])[4:6] + "/" + str(view[i]["date"])[6:8] for i in ticks],
        fontproperties=_fp(8),
    )
    ax_vol.set_xlim(-1, n + 0.2)
    ax_vol.set_ylabel("量", fontproperties=_fp(11), color="#CBD5E1")
    ax_vol.text(
        0.01,
        0.92,
        f"{'當下量' if (view and view[-1].get('is_live')) else '日成交量'}｜{d0}～{d1}",
        transform=ax_vol.transAxes,
        ha="left",
        va="top",
        fontsize=8.5,
        color="#CBD5E1",
        fontproperties=_fp(8.5),
    )

    # —— 右側專欄：固定清單高→低，單位對齊；近價也不互壓 ——
    side_rows: List[Tuple[float, str, str]] = [(last, "#F8FAFC", f"收 {_fmt_price(last)}")]
    for ii, px, lab, col in marks:
        if px is None:
            continue
        day = ""
        if ii is not None and 0 <= ii < n:
            d = str(view[ii]["date"])
            day = f" {d[4:6]}/{d[6:8]}"
        vs_m = _vs_level_pct(last, px)
        dist = f" ({vs_m:+.1f}%)" if vs_m is not None else ""
        side_rows.append((float(px), col, f"{lab} {_fmt_price(px)}{day}{dist}"))
    for px, col, lab, style in focus:
        if style == "band_lo":
            side_rows.append(
                (px, col, f"回測帶 {_fmt_price(band_lo)}～{_fmt_price(band_hi)}")
            )
        elif style == "band_hi":
            continue
        else:
            vs_lv = _vs_level_pct(last, px)
            dist = f" ({vs_lv:+.1f}%)" if vs_lv is not None else ""
            side_rows.append((px, "#38BDF8" if ("中繼" in lab or "真防守" in lab) else col, f"{lab} {_fmt_price(px)}{dist}"))
    if buy_floor is not None:
        tag = "買觸發" if buy.get("leave_zero") else "獲利地板（觀察）"
        vs_f = _vs_level_pct(last, buy_floor)
        dist = f" ({vs_f:+.1f}%)" if vs_f is not None else ""
        side_rows.append((buy_floor, "#4ADE80", f"{tag} {_fmt_price(buy_floor)}{dist}"))
    shown_px = {round(float(px), 4) for px, _c, _lab in side_rows}
    hi20_px = snap.get("hi20_close")
    try:
        hi20_f = float(hi20_px) if hi20_px is not None else None
    except (TypeError, ValueError):
        hi20_f = None
    if hi20_f and round(hi20_f, 4) not in shown_px:
        vs_h2 = _vs_level_pct(last, hi20_f)
        dist = f" ({vs_h2:+.1f}%)" if vs_h2 is not None else ""
        ax.plot(
            [-0.5, x_line_end],
            [hi20_f, hi20_f],
            color="#FF7A85",
            lw=1.15,
            ls=(0, (4, 2)),
            zorder=3,
            solid_capstyle="butt",
        )
        side_rows.append((hi20_f, "#FF7A85", f"20高 {_fmt_price(hi20_f)}{dist}"))
    seen_p = set()
    cleaned: List[Tuple[float, str, str]] = []
    for px, col, lab in sorted(side_rows, key=lambda t: -t[0]):
        key = (round(px, 4), lab.split()[0])
        if key in seen_p:
            continue
        seen_p.add(key)
        cleaned.append((px, col, lab))

    ax_side.set_xlim(0, 1)
    ax_side.set_ylim(0, 1)
    mid = a.get("mid_box") or {}
    shrink_txt = "箱型量縮比 —"
    if mid.get("ok"):
        full_vols = np.array([float(b.get("volume") or 0) for b in bars], dtype=float)
        lo_i = _date_idx(bars, str(mid.get("low_date") or ""))
        hi_i = _date_idx(bars, str(mid.get("high_date") or ""))
        if lo_i is not None and hi_i is not None:
            a0i, a1i = sorted((int(lo_i), int(hi_i)))
            box_v = full_vols[a0i : a1i + 1]
            pre_v = full_vols[max(0, a0i - max(len(box_v), 1)) : a0i]
            if len(box_v) and len(pre_v) and float(pre_v.mean()) > 0:
                shrink_txt = f"箱型量縮比 {float(box_v.mean()) / float(pre_v.mean()):.2f}x"
    conv_txt = "均線收斂度 —"
    if len(closes) >= 60 and last > 0:
        mas = [float(np.mean(closes[-w:])) for w in (5, 10, 20, 60)]
        conv_txt = f"均線收斂度 {(max(mas) - min(mas)) / last * 100:.1f}%"
    from matplotlib.patches import FancyBboxPatch

    def _side_card(y0, h, title, title_drop=0.02):
        ax_side.add_patch(
            FancyBboxPatch(
                (0.02, y0), 0.96, h,
                boxstyle="round,pad=0.006,rounding_size=0.012",
                facecolor="#1E293B",
                edgecolor="#334155",
                linewidth=1.0,
                transform=ax_side.transAxes,
                clip_on=False,
                zorder=3,
            )
        )
        ax_side.text(
            0.06, y0 + h - title_drop, title,
            ha="left", va="top", fontsize=9, color="#CBD5E1",
            fontproperties=_fp(9, "bold"), zorder=4,
        )

    ladder = []
    spot_in = False
    for px, col, lab in cleaned:
        if (not spot_in) and float(px) < float(last):
            ladder.append((None, "#0F172A", f"▶ 現價 {_fmt_price(last)}"))
            spot_in = True
        show = lab
        if "中繼" in lab or "真防守" in lab:
            col = "#38BDF8"
        ladder.append((col, col, show))
    if not spot_in:
        ladder.append((None, "#0F172A", f"▶ 現價 {_fmt_price(last)}"))
    _side_card(0.40, 0.58, "關鍵價位　括號＝距現價%")
    row_h = 0.50 / max(len(ladder), 1)
    for i, (mark, col, lab) in enumerate(ladder):
        y = 0.92 - i * row_h
        if lab.startswith("▶"):
            ax_side.text(
                0.08, y, lab, ha="left", va="center", fontsize=9,
                color="#0F172A", fontproperties=_fp(9, "bold"), zorder=6,
                bbox=dict(boxstyle="round,pad=0.18", facecolor="#F8FAFC", edgecolor="#F8FAFC", linewidth=0.4),
            )
            continue
        ax_side.plot([0.06, 0.12], [y, y], color=col, lw=3.0, solid_capstyle="butt", zorder=5)
        ax_side.text(
            0.15, y, lab, ha="left", va="center", fontsize=8.5, color=col,
            fontproperties=_fp(8.5), zorder=5, clip_on=False,
        )
    _side_card(0.20, 0.17, "箱體體質與空間", title_drop=0.012)
    ax_side.text(
        0.06, 0.285,
        f"{shrink_txt}\n{conv_txt}\n{buy_line}\n波段結構　頂 {_fmt_price(a.get('peak_high'))}→底 {_fmt_price(a.get('trough_low'))}→彈 {_fmt_price(a.get('rebound_high'))}",
        ha="left", va="top", fontsize=8.5, color="#F8FAFC",
        fontproperties=_fp(8.5), zorder=5,
    )
    where = "現在下方" if (vs_m is not None and vs_m < 0) else ("現在上方" if vs_m is not None else "")
    broke = "｜中繼曾破" if mid_broke else ""
    _side_card(0.02, 0.16, "圖窗狀態", title_drop=0.012)
    ax_side.text(
        0.06, 0.108,
        f"{date_span or '圖窗 —'}\n{where}{broke}\n不自動賣、不報段號",
        ha="left", va="top", fontsize=8.5, color="#F8FAFC",
        fontproperties=_fp(8.5), zorder=5,
    )

    try:
        from biaoke_chart import stock_nameplate

        plate = stock_nameplate(sid, str(snap.get("stock_name") or ""), db_path) or {}
    except Exception:
        plate = {}
    chips = []
    ind = str(plate.get("industry") or "").strip()
    if ind:
        chips.append((ind, "#F5C518", "#0B0B0B", "#0B0B0B"))
    if str(plate.get("leader") or "").strip() == "龍頭":
        chips.append(("龍頭", "#D45500", "#0B0B0B", "#F8FAFC"))
    if chips:
        fig.canvas.draw()
        rend = fig.canvas.get_renderer()
        inv = ax_head.transAxes.inverted()
        bb = name_art.get_window_extent(rend)
        cx, _cy = inv.transform((bb.x1, 0.5 * (bb.y0 + bb.y1)))
        cx += 0.010
        for text, fc, ec, tc in chips:
            art = ax_head.text(
                cx, 0.84, f" {text} ",
                transform=ax_head.transAxes,
                ha="left", va="center", fontsize=11, color=tc,
                fontproperties=_fp(11, "bold"), clip_on=False, zorder=8,
                bbox=dict(
                    boxstyle="round,pad=0.28", facecolor=fc, edgecolor=ec, linewidth=1.05,
                ),
            )
            fig.canvas.draw()
            eb = art.get_window_extent(rend)
            right, _yy = inv.transform((eb.x1, eb.y0))
            cx = right + 0.008
        meta_art.set_position((cx + 0.004, 0.84))
    out_path = str(out_path)
    try:
        from ink_chart_theme import apply_night_glass

        apply_night_glass(fig)
    except Exception:
        pass
    fig.savefig(out_path, facecolor=fig.get_facecolor())
    plt.close(fig)
    return {
        "ok": True,
        "path": out_path,
        "stock_id": sid,
        "as_of": snap.get("as_of"),
        "action": snap.get("action"),
        "buy_watch": buy if show_buy_watch else {},
    }


def render_exit_dual_many(
    db_path: str,
    stock_ids: Sequence[str],
    out_dir: str,
    *,
    show_buy_watch: bool = True,
) -> List[Dict[str, Any]]:
    import os

    os.makedirs(out_dir, exist_ok=True)
    out: List[Dict[str, Any]] = []
    for sid in stock_ids:
        path = os.path.join(out_dir, f"exit-dual-{sid}.png")
        out.append(
            render_exit_dual_png(
                db_path, sid, path, show_buy_watch=show_buy_watch
            )
        )
    return out
