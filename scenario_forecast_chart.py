# -*- coding: utf-8 -*-
"""個股「情境預估（不保證）」圖：DC 視覺臉＋VEGAS／浪號／虛線未來路徑。

視覺對齊 TradingView：淺灰底、白框／黑棒 K、白／粉紅／藍路徑、
浪號沿時間軸（未走伸右側未來）、右側彩底價標、區間帶。
獨立附加、永遠不是買訊。僅此子鈕可標浪；其他鈕仍守 §12。
失敗回 None；不准擋查股四張／主選單。Asia/Taipei；官方日 K 選點；
盤中可疊決策卡真開高低收＋量（與圖一～四同源），不准假柱。
"""
from __future__ import annotations

import logging
import math
import os
import re
import zlib
import shutil
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
import numpy as np

logger = logging.getLogger("WayneBot.ScenarioForecast")

_TZ = ZoneInfo("Asia/Taipei")

try:
    from mine_wave_rules import (  # noqa: E402
        evaluate_mine_wave_gates,
        motive_lengths_from_nodes,
    )
except Exception:  # pragma: no cover - 缺模組時情境圖仍可畫
    evaluate_mine_wave_gates = None  # type: ignore
    motive_lengths_from_nodes = None  # type: ignore

# 近窗對齊結構圖量級；右側未來軸長度依該檔浪段根數對稱（非固定曆日終點）
_BARS = 320
_WAVE_LEFT = 10
_WAVE_MIN_BARS = 14
_WAVE_MIN_PCT = 0.10
# 未來軸上下限（交易日根數）：不夠讀／過長都裁；真正長度由 `_dc_future_horizon` 算
_FUTURE_MIN = 18
_FUTURE_MAX = 160
_FUTURE_FALLBACK = 48  # 無浪骨架時的短預設（不再用固定 72→家家 27/01）
_DPI = 168
_MIN_BARS = 40
# 日曆換算：交易日→約略日曆日（軸標用；與舊 _future_tick_labels 一致）
_CAL_PER_BAR = 1.4

# 同人連按／同檔翻回：短 TTL 複製整張（path＋caption＋meta），不進 paint。
# 指紋含末日柱＋決策卡現價／時戳＋DC rules 版；變了必 miss。不准造假柱。
# 對齊查股／壓力區 memo TTL 180（指紋含現價，變價仍 miss）。
_SF_RENDER_TTL_SEC = 180.0
_SF_RENDER_LOCK = threading.Lock()
_SF_RENDER_MEMO: Dict[Tuple[Any, ...], Tuple[float, str, str, Dict[str, Any]]] = {}
_SF_RENDER_MEMO_MAX = 48
_SF_MEMO_TAG = "sf-memo-v43-viewmodel-layout-20261215"
HEADER_SUB_60 = "60分K細浪放大鏡"
_INSET_XLIM_PAD = 3.8
_INSET_TEXT_CAP = 3.2


def clear_scenario_forecast_memo() -> None:
    with _SF_RENDER_LOCK:
        _SF_RENDER_MEMO.clear()


def _scenario_card_fp(card: Optional[Dict[str, Any]]) -> Tuple[Any, ...]:
    if not isinstance(card, dict) or not card:
        return ()
    try:
        close = round(float(card.get("close") or card.get("last_close") or 0), 4)
    except (TypeError, ValueError):
        close = 0.0
    try:
        vol = round(float(card.get("volume") or 0), 0)
    except (TypeError, ValueError):
        vol = 0.0
    return (
        str(card.get("stock_id") or ""),
        str(card.get("latest_date") or card.get("as_of") or ""),
        close,
        vol,
        str(card.get("query_clock") or ""),
        int(bool(card.get("is_live"))),
    )


def _scenario_rules_fp(db_path: str, sid: str) -> Tuple[Any, ...]:
    """DC turns 規則進鍵；沒有就空。改規則後不准互蓋舊圖。"""
    try:
        from dc_scenario_silent_verify import load_rules

        spec = (load_rules(str(db_path or "")) or {}).get(f"turns:{sid}") or {}
        if not isinstance(spec, dict) or not spec:
            return ()
        turns = spec.get("turns") or spec.get("points") or ()
        return (
            str(spec.get("version") or spec.get("rev") or ""),
            int(len(turns) if hasattr(turns, "__len__") else 0),
            str(spec.get("updated_at") or spec.get("as_of") or "")[:19],
        )
    except Exception:
        return ()


def _scenario_last_bar_fp(db_path: str, sid: str) -> Tuple[Any, ...]:
    """庫內最新官方末日柱（單列）；暖鍵不准發明量。"""
    import sqlite3

    path = str(db_path or "").strip()
    code = str(sid or "").strip()
    if not path or not code:
        return ()
    try:
        conn = sqlite3.connect(path, timeout=10.0)
        try:
            row = conn.execute(
                "SELECT replace(date,'-',''), open, high, low, close, volume "
                "FROM daily_quotes WHERE stock_id=? "
                "ORDER BY date DESC LIMIT 1",
                (code,),
            ).fetchone()
            if not row:
                try:
                    row = conn.execute(
                        "SELECT replace(date,'-',''), open, high, low, close, volume "
                        "FROM emerging_quotes WHERE stock_id=? ORDER BY date DESC LIMIT 1",
                        (code,),
                    ).fetchone()
                except sqlite3.Error:
                    row = None
        finally:
            conn.close()
    except Exception:
        return ()
    if not row:
        return ()
    try:
        return (
            str(row[0] or "")[:8],
            round(float(row[1] or 0), 4),
            round(float(row[2] or 0), 4),
            round(float(row[3] or 0), 4),
            round(float(row[4] or 0), 4),
            round(float(row[5] or 0), 0),
        )
    except (TypeError, ValueError):
        return ()


def _scenario_memo_key(
    sid: str,
    db_path: str,
    card: Optional[Dict[str, Any]] = None,
) -> Tuple[Any, ...]:
    eng_ver = "ew-v1"
    try:
        from elliott_wave_engine import ENGINE_VERSION

        eng_ver = str(ENGINE_VERSION or eng_ver)
    except Exception:
        pass
    return (
        _SF_MEMO_TAG,
        eng_ver,
        str(sid or ""),
        _scenario_last_bar_fp(db_path, sid),
        _scenario_card_fp(card),
        _scenario_rules_fp(db_path, sid),
        int(_DPI),
        int(_BARS),
        _scenario_disp_fp(sid, db_path),
    )


def _scenario_disp_fp(sid: str, db_path: str) -> str:
    try:
        from disposition_status import disposition_for

        info = disposition_for(sid, db_path)
        return info.tag or info.post_tag
    except Exception:
        return ""


def _sf_memo_get(key: Tuple[Any, ...], save_path: str) -> Optional[Tuple[str, str, Dict[str, Any]]]:
    now = time.monotonic()
    with _SF_RENDER_LOCK:
        hit = _SF_RENDER_MEMO.get(key)
        if not hit:
            return None
        ts, src, cap, meta = hit
        if now - float(ts) > _SF_RENDER_TTL_SEC or not src or not os.path.isfile(src):
            _SF_RENDER_MEMO.pop(key, None)
            return None
        meta_copy = dict(meta or {})
        cap_s = str(cap or "")
    out = str(save_path or src)
    try:
        if os.path.abspath(src) != os.path.abspath(out):
            os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
            shutil.copy2(src, out)
        return out, cap_s, meta_copy
    except Exception:
        logger.debug("scenario memo copy fail", exc_info=True)
        return None


def _sf_memo_put(
    key: Tuple[Any, ...], path: str, cap: str, meta: Dict[str, Any]
) -> None:
    if not path or not os.path.isfile(path):
        return
    stable = path
    try:
        from config import get_charts_dir

        memo_dir = os.path.join(get_charts_dir(), "_lookup_memo")
        os.makedirs(memo_dir, exist_ok=True)
        digest = abs(hash(key)) % (10**12)
        stable = os.path.join(memo_dir, f"scenario_{digest}.jpg")
        if os.path.abspath(path) != os.path.abspath(stable):
            shutil.copy2(path, stable)
    except Exception:
        stable = path
    with _SF_RENDER_LOCK:
        if len(_SF_RENDER_MEMO) >= _SF_RENDER_MEMO_MAX:
            oldest = sorted(_SF_RENDER_MEMO.items(), key=lambda kv: kv[1][0])[
                : _SF_RENDER_MEMO_MAX // 2
            ]
            for k, _ in oldest:
                _SF_RENDER_MEMO.pop(k, None)
        _SF_RENDER_MEMO[key] = (
            time.monotonic(),
            str(stable),
            str(cap or ""),
            dict(meta or {}),
        )


def try_scenario_forecast_memo(
    stock_id: str,
    db_path: str,
    out_path: str,
    *,
    card: Optional[Dict[str, Any]] = None,
) -> Optional[Tuple[str, str, Dict[str, Any]]]:
    """暖路徑：同指紋情境預估短 TTL 命中就複製，不進 paint／Agg。

    miss 回 None → 呼叫端再 submit_mpl_paint。現價／末日柱／規則變了會 miss。
    """
    sid = str(stock_id or "").strip()
    path = str(db_path or "").strip()
    out = str(out_path or "").strip()
    if not sid or not path or not out:
        return None
    key = _scenario_memo_key(sid, path, card)
    if not key[3]:  # 末日柱指紋在 key[3]；key[2] 是代號
        return None
    hit = _sf_memo_get(key, out)
    if not hit:
        return None
    png, cap, meta = hit
    if not png or not os.path.isfile(png) or os.path.getsize(png) < 18_000:
        return None
    return png, str(cap or ""), dict(meta or {})

# DC 配色鎖（v4）：白實線已走／黑線 abc／白虛線未來；禁全紅粗線壓 K
_BG = "#e6e6e6"
_GRID = "#c5c8cc"
_TUNNEL = "#1e88e5"
_EMA12 = "#43a047"
_EMA_SLOW = "#e57373"
_PRESS = "#5c6bc0"  # 斜壓：藍紫，非血紅
_SUPPORT = "#78909c"  # 斜撐
_LADDER = "#e53935"  # 僅水平關鍵／右側紅標
_TEXT = "#212121"
_WAVE_IMP = "#fafafa"  # 已走：白實線
_WAVE_IMP_EDGE = "#424242"
_WAVE_PROJ = "#ffffff"  # 未走：白虛線
_WAVE_ABC = "#111111"  # abc：黑線
_PIN = "#ff4081"  # 粉紅 map-pin
_TAG_BG = "#757575"  # 灰框區間文案
_TAG_HOT = "#e53935"  # 右側紅底精準價
_TAG_NOW = "#212121"  # 右側現價黑標
_BUBBLE = "#1565c0"
_ZONE_SUP = "#9e9e9e"  # 支撐灰帶
_ZONE_TGT = "#90caf9"  # 目標藍帶
_ZONE_OK = "#b0bec5"  # 滿足／回測區
_CHANNEL = "#ba68c8"  # 紫平行通道
_PATH_COLORS = ("#b0bec5", "#90a4ae", "#78909c")
_VOL_UP = "#bdbdbd"
_VOL_DN = "#757575"


def _ema(closes: Sequence[float], n: int) -> List[float]:
    vals = [float(x or 0) for x in closes]
    if not vals or n < 1:
        return []
    k = 2.0 / (float(n) + 1.0)
    e = vals[0]
    out = [e]
    for v in vals[1:]:
        e = v * k + e * (1.0 - k)
        out.append(e)
    return out


def _rows_from_df(df) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if df is None or getattr(df, "empty", True):
        return rows
    for _, r in df.iterrows():
        try:
            o = float(r.get("open") or 0)
            h = float(r.get("high") or 0)
            lo = float(r.get("low") or 0)
            c = float(r.get("close") or 0)
            v = float(r.get("volume") or 0)
        except Exception:
            continue
        if h <= 0 or lo <= 0 or c <= 0:
            continue
        rows.append(
            {
                "date": str(r.get("date") or ""),
                "stock_name": str(r.get("stock_name") or ""),
                "open": o,
                "high": h,
                "low": lo,
                "close": c,
                "volume": v,
            }
        )
    return rows


def _stored_official_rows(db_path: str, sid: str, after_ymd: str, through_ymd: str) -> List[Dict[str, Any]]:
    """這檔已經寫進官方日 K、卻被全市場完整日上限裁掉的柱。沒寫入的日期不補。"""
    import sqlite3

    rows: List[Dict[str, Any]] = []
    seen = set()
    try:
        con = sqlite3.connect(db_path)
        for table in ("daily_quotes", "emerging_quotes"):
            try:
                hits = con.execute(
                    f"SELECT date, open, high, low, close, volume FROM {table} "
                    "WHERE stock_id=? AND date>? AND date<=? ORDER BY date",
                    (str(sid), after_ymd, through_ymd),
                ).fetchall()
            except Exception:
                hits = []
            for hit in hits:
                ymd = "".join(ch for ch in str(hit[0] or "") if ch.isdigit())[:8]
                if len(ymd) != 8 or ymd in seen or float(hit[4] or 0) <= 0:
                    continue
                seen.add(ymd)
                rows.append({
                    "date": ymd,
                    "open": float(hit[1]),
                    "high": float(hit[2]),
                    "low": float(hit[3]),
                    "close": float(hit[4]),
                    "volume": float(hit[5] or 0),
                })
        con.close()
    except Exception:
        return []
    rows.sort(key=lambda item: item["date"])
    return rows


def _widen_bar_to_minutes(db_path: str, sid: str, bar: Dict[str, Any]) -> Dict[str, Any]:
    """同日分 K 極值比日 K 更外時，日 K 高低跟分 K 對齊。沒有分 K 就不動官方柱。"""
    ymd = "".join(ch for ch in str(bar.get("date") or "") if ch.isdigit())[:8]
    if len(ymd) != 8:
        return bar
    try:
        import sqlite3

        con = sqlite3.connect(db_path)
        hit = con.execute(
            "SELECT MIN(l), MAX(h) FROM minute_bars "
            "WHERE stock_id=? AND substr(ts,1,8)=? AND interval IN ('1','60')",
            (str(sid), ymd),
        ).fetchone()
        con.close()
    except Exception:
        return bar
    if not hit or hit[0] is None or hit[1] is None:
        return bar
    lo, hi = float(hit[0]), float(hit[1])
    if lo > 0 and float(bar.get("low") or 0) > lo + 0.001:
        bar["low"] = lo
    if hi > 0 and float(bar.get("high") or 0) < hi - 0.001:
        bar["high"] = hi
    return bar


def load_scenario_frame(sid: str, db_path: str, limit: int = 400):
    """靜態圖與網頁終端共用的官方日 K。不准一邊裁 320 根、另一邊用全段，否則頸線會漂。"""
    from market_board import extend_symbol_closes
    from vol_zone_chart import load_official_ohlc, official_work

    raw = load_official_ohlc(sid, db_path, limit)
    return _attach_session_close(extend_symbol_closes(official_work(raw), sid, db_path), sid, db_path)


def _attach_session_close(df: Any, sid: str, db_path: str) -> Any:
    """官方日 K 還沒寫到本交易日收盤時，把中間已寫入的官方柱與當日收盤一起接回。"""
    if df is None or getattr(df, "empty", True) or not db_path:
        return df
    try:
        from trading_calendar import fuse_end_trading_date

        today = str(fuse_end_trading_date() or "").replace("-", "")[:8]
    except Exception:
        return df
    if len(today) != 8:
        return df
    last_raw = str(df.iloc[-1].get("date") or "")
    last_ymd = "".join(ch for ch in last_raw if ch.isdigit())[:8]
    if last_ymd >= today:
        return df
    import sqlite3

    def _stored_bar() -> Optional[Dict[str, Any]]:
        try:
            con = sqlite3.connect(db_path)
            for table in ("daily_quotes", "emerging_quotes"):
                hit = con.execute(
                    f"SELECT open, high, low, close, volume FROM {table} WHERE stock_id=? AND date=? LIMIT 1",
                    (str(sid), today),
                ).fetchone()
                if hit and float(hit[3] or 0) > 0:
                    con.close()
                    return {"open": hit[0], "high": hit[1], "low": hit[2], "close": hit[3], "volume": hit[4] or 0}
            con.close()
        except Exception:
            return None
        return None

    stored = _stored_bar()
    if stored:
        bar = stored

    market = "TW"
    try:
        con = sqlite3.connect(db_path)
        hit = con.execute(
            "SELECT market_type FROM stock_universe WHERE stock_id=? LIMIT 1", (str(sid),)
        ).fetchone()
        con.close()
        if hit and str(hit[0] or "").upper() in ("EM", "EMG", "EMERGING"):
            market = "EM"
        elif hit and str(hit[0] or "").upper() in ("TWO", "OTC", "TPEX"):
            market = "TWO"
    except Exception:
        market = "TW"
    bar: Optional[Dict[str, Any]] = stored
    if bar is None and market == "EM":
        try:
            from live_quote import fetch_emerging_tpex_quote

            q = {}
            for _try in range(4):
                q = fetch_emerging_tpex_quote(sid) or {}
                if float(q.get("close") or 0) > 0:
                    break
            as_of = "".join(ch for ch in str(q.get("as_of") or "") if ch.isdigit())[:8]
            if as_of == today and float(q.get("close") or 0) > 0:
                bar = q
                try:
                    con = sqlite3.connect(db_path)
                    con.execute(
                        """
                        INSERT INTO emerging_quotes
                        (date, stock_id, stock_name, market, open, high, low, close, volume,
                         turnover_k, pct_change, avg_price, source)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(date, stock_id) DO UPDATE SET
                            open=excluded.open, high=excluded.high, low=excluded.low,
                            close=excluded.close, volume=excluded.volume,
                            pct_change=excluded.pct_change, avg_price=excluded.avg_price
                        """,
                        (
                            today, str(sid), str(q.get("stock_name") or ""), "EM",
                            float(q["open"]), float(q["high"]), float(q["low"]), float(q["close"]),
                            float(q.get("volume") or 0), 0, float(q.get("pct_change") or 0),
                            float(q.get("avg_price") or q["close"]), "tpex_esb",
                        ),
                    )
                    con.commit()
                    con.close()
                except Exception:
                    logger.debug("興櫃收盤寫庫略過 sid=%s", sid, exc_info=True)
        except Exception:
            logger.debug("興櫃收盤補柱略過 sid=%s", sid, exc_info=True)
    elif bar is None:
        try:
            from biaoke_walk import fetch_stock_month, upsert_fetched_quotes

            rows = fetch_stock_month(sid, today[:6], market=market)
            hit_row = next(
                (r for r in rows if "".join(ch for ch in str(r.get("date") or "") if ch.isdigit())[:8] == today),
                None,
            )
            if hit_row and float(hit_row.get("close") or 0) > 0:
                bar = hit_row
                upsert_fetched_quotes(db_path, [hit_row])
        except Exception:
            logger.debug("上市櫃收盤補柱略過 sid=%s", sid, exc_info=True)
    gap = [item for item in _stored_official_rows(db_path, sid, last_ymd, today) if item["date"] < today]
    for item in gap:
        _widen_bar_to_minutes(db_path, sid, item)
    if bar:
        today_bar = {
            "date": today,
            "open": float(bar["open"]),
            "high": float(bar["high"]),
            "low": float(bar["low"]),
            "close": float(bar["close"]),
            "volume": float(bar.get("volume") or 0),
        }
        _widen_bar_to_minutes(db_path, sid, today_bar)
        gap.append(today_bar)
    if not gap:
        return df
    try:
        import pandas as pd

        frames = []
        date_cell = df.iloc[-1]["date"]
        for item in gap:
            row = {c: df.iloc[-1][c] for c in df.columns}
            ymd = str(item["date"])
            if hasattr(date_cell, "strftime"):
                row["date"] = pd.Timestamp(f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}")
            else:
                row["date"] = ymd
            for key in ("open", "high", "low", "close"):
                if key in row:
                    row[key] = float(item[key])
            if "volume" in row:
                row["volume"] = float(item.get("volume") or 0)
            if "stock_id" in row:
                row["stock_id"] = str(sid)
            frames.append(row)
        return pd.concat([df, pd.DataFrame(frames)], ignore_index=True)
    except Exception:
        logger.debug("收盤柱接序列略過 sid=%s", sid, exc_info=True)
        return df


def _broke_prior_defense(res: Any, df: Any) -> float:
    """B 低剛改寫在今天、收盤仍低於昨天那根原防守：這是破原防守，不是守穩新低。"""
    if df is None or getattr(df, "empty", True) or len(df) < 3:
        return 0.0
    majors = list(getattr(res, "major_pivots", None) or [])
    b = next((p for k, p in majors if str(k) == "B"), None)
    a = next((p for k, p in majors if str(k) == "A"), None)
    if b is None or a is None or int(getattr(b, "idx", -1)) != len(df) - 1:
        return 0.0
    window = df["low"].astype(float).iloc[int(a.idx) + 1:-1]
    if window.empty:
        return 0.0
    prev = float(window.min())
    close = float(df["close"].iloc[-1])
    inv = float(getattr(res, "invalidation_price", 0) or 0)
    if prev > 0 and close < prev and (not inv or close > inv):
        return prev
    return 0.0


def _drop_healthy(rows: Any) -> list:
    return [x for x in list(rows or []) if "量縮回測健康" not in str(x)]


def _mark_broke_prior(res: Any, prior_def: float) -> None:
    """收盤跌破原防守後，臉、快照與已寫入的量縮健康句一起改成 L2。"""
    face = getattr(res, "face", None)
    if not isinstance(face, dict):
        face = {}
        res.face = face
    face["badge_override"] = ("破原防守警戒", f"破 {fmt_px(prior_def)}", "#7F1D1D", "#FECACA")
    audit_face = dict(face.get("audit") or {})
    audit_face["level"] = "L2"
    audit_face["broken_defense"] = float(prior_def)
    face["audit"] = audit_face
    live = getattr(res, "_live_audit", None)
    if live is not None:
        live.level = "L2"
        live.broken_defense = float(prior_def)
    res.stage_lines = _drop_healthy(getattr(res, "stage_lines", None))
    face["watch_lines"] = _drop_healthy(face.get("watch_lines"))
    face["extra_notes"] = _drop_healthy(face.get("extra_notes"))
    face["scripts"] = [_scrub_healthy_row(row) for row in list(face.get("scripts") or [])]
    vm = getattr(res, "scenario_view", None)
    if vm is not None and getattr(vm, "scripts", None):
        from dataclasses import replace

        cleaned = []
        for sc in vm.scripts:
            cleaned.append(replace(
                sc,
                trigger=_scrub_text(getattr(sc, "trigger", "")),
                prices=_scrub_text(getattr(sc, "prices", "")),
                discipline=_scrub_text(getattr(sc, "discipline", "")),
            ))
        res.scenario_view = replace(vm, scripts=tuple(cleaned))
    report = str(getattr(res, "detailed_report_text", "") or "")
    if "量縮回測健康" in report:
        res.detailed_report_text = "\n".join(ln for ln in report.splitlines() if "量縮回測健康" not in ln)
    res.face = face




def _scrub_text(text: Any) -> str:
    return "。".join(b for b in re.split(r"[。；]", str(text or "")) if "量縮回測健康" not in b and b.strip())


def _scrub_healthy_row(row: Any) -> tuple:
    return tuple(_scrub_text(part) for part in tuple(row))


def _above_broken(text: str, broken: float) -> bool:
    src = re.sub(r"\d{1,2}/\d{1,2}", " ", str(text))
    nums = [float(n) for n in re.findall(r"[0-9]+(?:\.[0-9]+)?", src)]
    return bool(nums) and all(n > float(broken) for n in nums)


def _concrete_alert(alert: str, period: str) -> str:
    """週期名稱不當量價警戒。有量價事實才接到徽章主名後面。"""
    alert = str(alert or "").strip()
    period = str(period or "").strip()
    if not alert or alert == period:
        return ""
    if "期" in alert and not any(k in alert for k in ("量", "影", "黑", "壓", "跌")):
        return ""
    if not any(k in alert for k in ("量價", "長上影", "長黑", "遇壓", "放量", "出量", "倒貨", "派發", "棄守")):
        return ""
    if alert.startswith("量價警戒"):
        return alert
    return f"量價警戒：{alert}"


def _tunnel_stance(last: float, e144: float, e169: float) -> str:
    lo = min(e144, e169)
    hi = max(e144, e169)
    if last > hi * 1.002:
        return "之上"
    if last < lo * 0.998:
        return "之下"
    return "之中"


def infer_desc_press(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """樞紐下降壓：复用 biaoke 最近兩樞紐高規則；不夠兩點＝{}。"""
    try:
        from biaoke_chart import _desc_high_pair, _line_at, _pivots, _px, _md
    except Exception:
        return {}
    rows = list(rows or [])
    n = len(rows)
    if n < 24:
        return {}
    highs = [float(r.get("high") or 0) for r in rows]
    closes = [float(r.get("close") or 0) for r in rows]
    hi_p, _ = _pivots(highs, [float(r.get("low") or 0) for r in rows], left=3)
    pair = _desc_high_pair(hi_p, highs)
    if not pair:
        return {}
    i, j = int(pair[0]), int(pair[1])
    if j - i < 10:
        return {}
    y_now = _line_at(float(i), highs[i], float(j), highs[j], float(n - 1))
    last = float(closes[-1] or 0)
    if last > y_now * 1.002:
        pos = "已過下降壓"
    elif abs(last - y_now) / max(y_now, 1e-9) < 0.015:
        pos = "靠近下降壓"
    else:
        pos = "下降壓下"
    return {
        "i": i,
        "j": j,
        "y1": float(highs[i]),
        "y2": float(highs[j]),
        "d1": str(rows[i].get("date") or ""),
        "d2": str(rows[j].get("date") or ""),
        "y_now": float(y_now),
        "pos": pos,
        "tip": (
            f"下降壓：{_md(rows[i].get('date'))}高{_px(highs[i])}～"
            f"{_md(rows[j].get('date'))}高{_px(highs[j])}；現況{pos}。不是買訊。"
        ),
    }


def infer_prior_high_ladders(
    rows: Sequence[Dict[str, Any]], *, max_n: int = 3
) -> List[Dict[str, Any]]:
    """近窗樞紐高階梯候選：收盤尚未明顯站上者，最多 3 條。"""
    try:
        from biaoke_chart import _pivots, _px, _md
    except Exception:
        return []
    rows = list(rows or [])
    n = len(rows)
    if n < 20:
        return []
    highs = [float(r.get("high") or 0) for r in rows]
    lows = [float(r.get("low") or 0) for r in rows]
    last = float(rows[-1].get("close") or 0)
    hi_p, _ = _pivots(highs, lows, left=3)
    cands: List[Tuple[float, int]] = []
    seen = set()
    for idx in reversed(hi_p):
        h = float(highs[idx])
        if h <= 0:
            continue
        key = round(h, 2)
        if key in seen:
            continue
        if last >= h * 0.995:
            continue
        seen.add(key)
        cands.append((h, int(idx)))
        if len(cands) >= int(max_n):
            break
    cands.sort(key=lambda t: t[0])
    out: List[Dict[str, Any]] = []
    for h, idx in cands:
        out.append(
            {
                "price": float(h),
                "date": str(rows[idx].get("date") or ""),
                "i": int(idx),
                "label": f"候選 {_px(h)}",
                "tip": f"前高候選 {_md(rows[idx].get('date'))}高{_px(h)}（非保證）",
            }
        )
    return out


def _fmt_px(v: float) -> str:
    try:
        from biaoke_chart import _px

        return str(_px(float(v)))
    except Exception:
        x = float(v)
        if abs(x - round(x)) < 1e-6:
            return str(int(round(x)))
        return f"{x:.2f}".rstrip("0").rstrip(".")


def fmt_px(v: float) -> str:
    from elliott_wave_engine import fmt_px as _ew_fmt_px

    return _ew_fmt_px(v)


def fmt_close(v: float) -> str:
    from elliott_wave_engine import fmt_close as _ew_fmt_close

    return _ew_fmt_close(v)


def _alternating_zigzag(
    highs: Sequence[float],
    lows: Sequence[float],
    *,
    left: int = 5,
    min_bars: int = 6,
    min_pct: float = 0.035,
) -> List[Dict[str, Any]]:
    """顯著擺動 zigzag：濾毛刺（語料歸納：間隔≥6、幅度≥~3.5%）。"""
    try:
        from biaoke_chart import _pivots
    except Exception:
        return []
    hi_p, lo_p = _pivots(list(highs), list(lows), left=int(left))
    raw: List[Dict[str, Any]] = []
    for i in hi_p:
        raw.append({"i": int(i), "kind": "H", "price": float(highs[i])})
    for i in lo_p:
        raw.append({"i": int(i), "kind": "L", "price": float(lows[i])})
    raw.sort(key=lambda p: p["i"])
    out: List[Dict[str, Any]] = []
    for p in raw:
        if not out:
            out.append(p)
            continue
        if p["kind"] == out[-1]["kind"]:
            if p["kind"] == "H" and p["price"] >= out[-1]["price"]:
                out[-1] = p
            elif p["kind"] == "L" and p["price"] <= out[-1]["price"]:
                out[-1] = p
            continue
        bars = int(p["i"]) - int(out[-1]["i"])
        amp = abs(float(p["price"]) - float(out[-1]["price"])) / max(
            float(out[-1]["price"]), 1e-9
        )
        if bars < int(min_bars) or amp < float(min_pct):
            continue
        out.append(p)
    return out


def _pick_ladder_above(levels: Sequence[float], floor: float, *, default: float) -> float:
    for lv in sorted(float(x) for x in levels if float(x) > 0):
        if lv > floor * 1.005:
            return float(lv)
    return float(default)


def _bar_date(rows: Sequence[Dict[str, Any]], i: float) -> str:
    ii = int(round(float(i)))
    if ii < 0 or ii >= len(rows):
        return ""
    d = str(rows[ii].get("date") or "")
    return d[4:8] if len(d) >= 8 else d


def _wave_node(
    label: str,
    i: float,
    price: float,
    kind: str,
    *,
    projected: bool,
    date: str = "",
    next_cycle: bool = False,
) -> Dict[str, Any]:
    node: Dict[str, Any] = {
        "label": label,
        "i": float(i),
        "price": float(price),
        "kind": kind,
        "projected": bool(projected),
        "date": str(date or ""),
    }
    if next_cycle:
        node["next_cycle"] = True
    return node


def _leg_bars(a: Dict[str, Any], b: Dict[str, Any]) -> float:
    """兩浪點之間的交易日根數（絕對值）。"""
    try:
        return abs(float(b.get("i") or 0) - float(a.get("i") or 0))
    except Exception:
        return 0.0


def _confirmed_leg_bars(
    start: Dict[str, Any], confirmed: Sequence[Dict[str, Any]]
) -> Dict[str, float]:
    """已走浪段根數：'(1)'=start→(1)、'(2)'=(1)→(2)…。DC 時間對稱用這組。"""
    out: Dict[str, float] = {}
    nodes: List[Dict[str, Any]] = [dict(start or {})] + [dict(c) for c in (confirmed or [])]
    for a, b in zip(nodes, nodes[1:]):
        lab = str(b.get("label") or "").strip()
        if not lab:
            continue
        bars = _leg_bars(a, b)
        if bars > 0:
            out[lab] = float(bars)
    return out


def _dc_mirror_leg_bars(
    want: str,
    legs: Dict[str, float],
    *,
    prior_corr_bars: float = 0.0,
) -> float:
    """未走浪段應佔幾根：對齊 DC「根數對根數」時間對稱（非固定 FUTURE 比例）。

    對照 media/dc-style-refs 2404／3529／3661＋docs/dc-wave-drawing-logic-year-corpus.md：
    - (3) 鏡射 (1)；若 (1) 很短且前有長修正，拉到 max(1.618·(1), 0.5·修正)
    - (4) 鏡射 (2)（交替）
    - (5) 鏡射已走 (3)，否則 (1)（2404：W5≈W3≈3 個月）
    """
    w1 = float(legs.get("(1)") or 0.0)
    w2 = float(legs.get("(2)") or 0.0)
    w3 = float(legs.get("(3)") or 0.0)
    if w1 <= 0:
        w1 = 20.0
    if w2 <= 0:
        w2 = max(12.0, w1 * 0.618)
    want = str(want or "").strip()
    if want == "(3)":
        base = max(w1, float(_WAVE_MIN_BARS))
        if w1 < 16.0 and float(prior_corr_bars or 0) >= 30.0:
            base = max(base, w1 * 1.618, float(prior_corr_bars) * 0.5)
        return float(max(base, 14.0))
    if want == "(4)":
        return float(max(w2, 10.0))
    if want == "(5)":
        src = w3 if w3 > 0 else w1
        return float(max(src, 14.0))
    return float(max(w1, 14.0))


def _dc_project_impulse_xs(
    start: Dict[str, Any],
    confirmed: Sequence[Dict[str, Any]],
    *,
    x_now: float,
    n: int,
    prior_corr_bars: float = 0.0,
) -> Tuple[Dict[str, float], float, Dict[str, float]]:
    """依已走浪段根數投影 (3)(4)(5) 的 x，並回傳 future_bars（自 n-1 起算）。

    回傳：(label→x, future_bars, label→Δbars)。
    軸終點＝最遠投影點＋末段 0.35·Δ（DC 常留反應空白；不是家家拉到同一曆日）。
    """
    legs = _confirmed_leg_bars(start, confirmed)
    have = {str(c.get("label") or "") for c in (confirmed or [])}
    by_lab = {str(c.get("label") or ""): c for c in (confirmed or [])}
    xs: Dict[str, float] = {}
    durs: Dict[str, float] = {}
    cursor = float(x_now)

    def _anchor(lab: str) -> float:
        node = by_lab.get(lab)
        if node is not None:
            return float(node.get("i") or 0)
        return float(xs.get(lab) or cursor)

    if "(3)" not in have:
        d3 = _dc_mirror_leg_bars("(3)", legs, prior_corr_bars=prior_corr_bars)
        durs["(3)"] = d3
        xs["(3)"] = float(x_now) + d3
        cursor = xs["(3)"]
    else:
        cursor = max(cursor, _anchor("(3)"))

    if "(4)" not in have:
        d4 = _dc_mirror_leg_bars("(4)", legs, prior_corr_bars=prior_corr_bars)
        durs["(4)"] = d4
        base = max(float(x_now), _anchor("(3)") if "(3)" in have or "(3)" in xs else float(x_now))
        xs["(4)"] = base + d4
        cursor = xs["(4)"]
    else:
        cursor = max(cursor, _anchor("(4)"))

    if "(5)" not in have:
        d5 = _dc_mirror_leg_bars("(5)", legs, prior_corr_bars=prior_corr_bars)
        durs["(5)"] = d5
        base = max(float(x_now), _anchor("(4)") if "(4)" in have or "(4)" in xs else float(x_now))
        # (4) 已在過去：仍從 max(x_now, x4) 起算整段鏡射根數（2404：W5≈W3）
        xs["(5)"] = base + d5
        cursor = xs["(5)"]

    # 僅「(3)(4)(5) 全虛」的早段衝動：總跨度若過短才等比拉長（3529 短 W1）。
    # 已走長段只虛 (5)（2404）不准用 2.5·(W1+W2) 再爆開。
    if (
        "(3)" in durs
        and "(4)" in durs
        and "(5)" in durs
        and "(1)" in legs
        and "(2)" in legs
    ):
        raw_span = max(xs.values()) - float(x_now)
        # 上限 100：對齊 DC 3529 數月窗，避免拉到半年以上假軸
        target = max(
            raw_span,
            min(2.5 * (float(legs["(1)"]) + float(legs["(2)"])), 100.0),
            48.0,
        )
        if raw_span > 1e-6 and target > raw_span * 1.05:
            scale = target / raw_span
            for lab in list(xs.keys()):
                xs[lab] = float(x_now) + (xs[lab] - float(x_now)) * scale
                if lab in durs:
                    durs[lab] = float(durs[lab]) * scale
            cursor = max(xs.values())

    last_dur = 0.0
    for lab in ("(5)", "(4)", "(3)"):
        if lab in durs:
            last_dur = float(durs[lab])
            break
    if last_dur <= 0 and legs:
        last_dur = float(max(legs.values()))
    pad = max(last_dur * 0.35, 8.0)
    x_end = (max(xs.values()) if xs else float(x_now)) + pad
    future_bars = float(x_end) - float(n - 1)
    future_bars = max(float(_FUTURE_MIN), min(float(_FUTURE_MAX), future_bars))
    # 軸不夠長時等比壓縮投影 x，不准把 (3)(4)(5) 全夾成同一個 x（否則未來折線消失）
    x_cap = float(n - 1) + float(future_bars)
    if xs:
        far = max(float(v) for v in xs.values())
        if far > x_cap + 1e-6 and far > float(x_now) + 1e-6:
            usable = max(float(x_cap) - float(x_now) - max(pad * 0.15, 4.0), 12.0)
            raw = far - float(x_now)
            scale = usable / raw if raw > 1e-9 else 1.0
            for lab in list(xs.keys()):
                xs[lab] = float(x_now) + (float(xs[lab]) - float(x_now)) * scale
                if lab in durs:
                    durs[lab] = float(durs[lab]) * scale
        else:
            for lab in list(xs.keys()):
                if xs[lab] > x_cap:
                    xs[lab] = x_cap - max(pad * 0.25, 4.0)
    return xs, future_bars, durs


def _dc_abc_future_bars(
    abc: Sequence[Dict[str, Any]],
    *,
    peak: Optional[Dict[str, Any]],
    deadline: Optional[Dict[str, Any]],
    n: int,
) -> float:
    """abc 修正軌：未來軸跟期限／修正跨度走，不准再灌固定 72 根到同一 27/01。

    DC 3661：主敘是 (v)+abc＋斜壓期限；右側只留條件窗／盤整空白，不是五浪長軸。
    """
    n = int(n)
    x_now = float(n - 1)
    cands: List[float] = []
    if deadline and deadline.get("i") is not None:
        di = float(deadline["i"])
        if di > x_now:
            cands.append(di - x_now + 6.0)
    span = 0.0
    if abc and peak:
        try:
            span = abs(float(abc[-1].get("i") or 0) - float(peak.get("i") or 0))
        except Exception:
            span = 0.0
    elif abc and len(abc) >= 2:
        span = _leg_bars(abc[0], abc[-1])
    if span > 0:
        cands.append(max(span * 0.4, 18.0))
    if not cands:
        cands.append(float(_FUTURE_FALLBACK) * 0.55)
    fut = max(cands)
    return float(max(_FUTURE_MIN, min(_FUTURE_MAX, fut)))


def _clamp_future_bars(fut: float) -> float:
    try:
        v = float(fut)
    except Exception:
        v = float(_FUTURE_FALLBACK)
    if v <= 0:
        v = float(_FUTURE_FALLBACK)
    return float(max(_FUTURE_MIN, min(_FUTURE_MAX, v)))


def _snap_support_band_price(
    rows: Sequence[Dict[str, Any]], i: float, raw_low: float
) -> float:
    """(2) 用撐帶敘事：長下影時改釘實體底／心理關，不只釘極值。

    可讀 dc_sf_rules.support_band（D.C 日對質當天寫入）；讀不到用預設。
    """
    ii = int(round(float(i)))
    if ii < 0 or ii >= len(rows):
        return float(raw_low)
    r = rows[ii]
    try:
        o = float(r.get("open") or 0)
        h = float(r.get("high") or 0)
        lo = float(r.get("low") or 0)
        c = float(r.get("close") or 0)
    except Exception:
        return float(raw_low)
    if lo <= 0 or h <= 0:
        return float(raw_low)
    wick_ratio = 0.975
    psych_steps = (50.0, 100.0)
    try:
        from dc_scenario_silent_verify import load_rules
        from config import get_db_path

        sb = (load_rules(str(get_db_path() or "")) or {}).get("support_band") or {}
        if isinstance(sb, dict):
            if sb.get("wick_ratio"):
                wick_ratio = float(sb["wick_ratio"])
            if sb.get("psych_steps"):
                psych_steps = tuple(float(x) for x in sb["psych_steps"])
    except Exception:
        pass
    body_lo = min(o, c) if o > 0 and c > 0 else lo
    # 無長下影＝極值就是撐，不改（避免 821→850 誤推）
    if lo >= body_lo * float(wick_ratio):
        return float(raw_low)
    px = body_lo
    # 心理關：落在影線～實體上緣＋3%
    span_hi = max(h, body_lo) * 1.03
    cands: List[float] = []
    for step in psych_steps:
        base = float(int(body_lo / step) * step)
        for k in range(-2, 5):
            lv = base + float(k) * step
            if lo * 0.99 <= lv <= span_hi:
                cands.append(lv)
    if cands:
        above = [x for x in cands if x >= body_lo * 0.98]
        pool = above or cands
        px = min(pool, key=lambda x: abs(x - body_lo))
    return float(max(px, body_lo * 0.995))


def _retarget_first_equal_peak(
    work_zz: Sequence[Dict[str, Any]],
    start: Dict[str, Any],
    confirmed: List[Dict[str, Any]],
    lows: Sequence[float],
    rows: Sequence[Dict[str, Any]],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """同價再測：年線級 (1) 優先首峰（如 2404 2025-09），不鎖在再測峰。"""
    w1 = next((c for c in confirmed if c["label"] == "(1)"), None)
    w2 = next((c for c in confirmed if c["label"] == "(2)"), None)
    if not w1 or not w2:
        return start, confirmed
    earlier = [
        p
        for p in work_zz
        if p.get("kind") == "H"
        and float(p["i"]) < float(w1["i"]) - 0.5
        and abs(float(p["price"]) - float(w1["price"]))
        / max(float(w1["price"]), 1e-9)
        <= 0.025
    ]
    if not earlier:
        return start, confirmed
    e1 = min(earlier, key=lambda p: float(p["i"]))
    if float(w2["i"]) <= float(e1["i"]):
        return start, confirmed
    i0 = int(e1["i"])
    if i0 <= 0:
        return start, confirmed
    j = int(min(range(i0), key=lambda k: float(lows[k])))
    new_start = {
        "i": float(j),
        "price": float(lows[j]),
        "kind": "L",
        "date": _bar_date(rows, j),
    }
    new_conf = [
        _wave_node(
            "(1)",
            e1["i"],
            e1["price"],
            "H",
            projected=False,
            date=_bar_date(rows, e1["i"]),
        )
    ] + [c for c in confirmed if c["label"] != "(1)"]
    return new_start, new_conf


def _ending_fifth_band(src3_price: float) -> Tuple[float, float]:
    """終端／楔形 (5) 目標帶：貼 (3) 上沿（1450→約 1530）。"""
    lo = float(src3_price) * 0.995
    hi = float(src3_price) * 1.055
    return lo, hi


def _wave4_fulfill_band(
    p1: float, p2: float, p3: float
) -> Tuple[float, float]:
    """(4) 滿足區：取 (3)→(2) 的 0.5～0.618 回撤帶，並與 (1) 價鄰域取聯集。

    可遷移（D.C.）：(4) 常回 (1) 附近／半數回撤，不是只釘 0.382 單點。
    回傳 (lo, hi)，lo≤hi。不准當買訊。
    """
    try:
        a1, a2, a3 = float(p1), float(p2), float(p3)
    except Exception:
        return 0.0, 0.0
    if a3 <= a2:
        return min(a1, a2), max(a1, a3)
    span = a3 - a2
    fib_lo = a3 - 0.618 * span
    fib_hi = a3 - 0.50 * span
    z_lo = min(fib_lo, a1 * 0.97)
    z_hi = max(fib_hi, a1 * 1.08)
    if z_lo > z_hi:
        z_lo, z_hi = z_hi, z_lo
    return float(z_lo), float(z_hi)


def _wave_desc_press_vb(
    rows: Sequence[Dict[str, Any]],
    peak: Dict[str, Any],
    b_node: Dict[str, Any],
) -> Dict[str, Any]:
    """abc 敘事下降壓：(v)→(b) 延伸。"""
    n = len(rows)
    i = int(round(float(peak["i"])))
    j = int(round(float(b_node["i"])))
    if j - i < 8 or i < 0 or j >= n:
        return {}
    y1 = float(peak["price"])
    y2 = float(b_node["price"])
    slope = (y2 - y1) / float(j - i)
    y_now = y2 + slope * (float(n - 1) - float(j))
    last = float(rows[-1].get("close") or 0)
    if last > y_now * 1.002:
        pos = "已過下降壓"
    elif abs(last - y_now) / max(y_now, 1e-9) < 0.015:
        pos = "靠近下降壓"
    else:
        pos = "下降壓下"
    return {
        "i": i,
        "j": j,
        "y1": y1,
        "y2": y2,
        "d1": str(rows[i].get("date") or ""),
        "d2": str(rows[j].get("date") or ""),
        "y_now": float(y_now),
        "pos": pos,
        "source": "wave_vb",
        "tip": (
            f"下降壓：(v)高{_fmt_px(y1)}～(b)高{_fmt_px(y2)}；現況{pos}。"
            f"不保證・不是買訊。"
        ),
    }


def _deadline_after_c(
    rows: Sequence[Dict[str, Any]], c_i: float, *, bars: int = 18
) -> Dict[str, Any]:
    """修正 (c) 後期限豎線（約 18 根≈一個月內條件窗）。"""
    n = len(rows)
    ii = min(n - 1, max(0, int(round(float(c_i))) + int(bars)))
    return {
        "i": float(ii),
        "date": str(rows[ii].get("date") or ""),
        "label": _bar_date(rows, ii),
    }


def _attach_mine_wave_gate(
    pack: Dict[str, Any],
) -> Dict[str, Any]:
    """附加我估結構閘（擴延1618／前端傾斜）；失敗吞掉不擋出圖。

    標籤 pot=MINE；不准冒充飆大原文、不准寫回黃金買點。
    """
    if not pack or evaluate_mine_wave_gates is None or motive_lengths_from_nodes is None:
        return pack
    try:
        start = pack.get("start") or {}
        confirmed = list(pack.get("confirmed") or [])
        # 已確認節點才進閘；投影虛線不當作已走腿
        lengths = motive_lengths_from_nodes(start.get("price"), confirmed)
        w1 = next((c for c in confirmed if c.get("label") == "(1)"), None)
        w2 = next((c for c in confirmed if c.get("label") == "(2)"), None)
        w3 = next((c for c in confirmed if c.get("label") == "(3)"), None)
        w4 = next((c for c in confirmed if c.get("label") == "(4)"), None)
        kwargs: Dict[str, Any] = {"lengths": lengths}
        if w1 and w4 and start:
            # ① 價區＝起點→(1)；④ 價區＝(3)→(4)（缺 (3) 則用 (2)→(4)）
            w1s = float(start.get("price") or 0)
            w1e = float(w1.get("price") or 0)
            w4s = float((w3 or w2 or w1).get("price") or 0) if (w3 or w2 or w1) else w1e
            w4e = float(w4.get("price") or 0)
            kwargs.update(
                w1_start=w1s,
                w1_end=w1e,
                w4_start=w4s,
                w4_end=w4e,
                # 位置／5-3-5-3-5 本路徑不腦補；只報重疊候選
                position_ok=None,
                structure_53535=None,
            )
        mine = evaluate_mine_wave_gates(**kwargs)
        # 置信：擴延過關升；1–4 重疊且未確認前端傾斜則降（標準 impulse 風險）
        conf = 0.55
        ext = mine.get("extension") or {}
        ld = mine.get("leading_diagonal") or {}
        if ext.get("pass"):
            conf += 0.2
        if ld.get("confirmed"):
            conf += 0.15
        elif ld.get("candidate") and not ext.get("pass"):
            conf -= 0.1
        if ext.get("variant") == "w1_w4_overlap_not_impulse_ext":
            conf -= 0.15
        mine["confidence"] = float(max(0.05, min(0.95, conf)))
        pack = dict(pack)
        pack["mine_wave"] = mine
        # 氣泡不改「他說」；僅在我估欄；bubble 保持情境預估 Disclaimer
    except Exception:
        logger.debug("mine_wave gate attach failed", exc_info=True)
    return pack


def _ymd_to_dt(s: str) -> Optional[datetime]:
    s = str(s or "").replace("-", "")[:8]
    if len(s) != 8 or not s.isdigit():
        return None
    try:
        return datetime(int(s[:4]), int(s[4:6]), int(s[6:8]), tzinfo=_TZ)
    except Exception:
        return None


def _fmt_axis_date(dt: datetime, *, with_year: bool) -> str:
    """軸標：帶年用 2026/11/14；同年度可 11月14日。一眼可讀。"""
    if with_year:
        return f"{dt.year}/{dt.month:02d}/{dt.day:02d}"
    return f"{dt.month}月{dt.day}日"


def _future_tick_labels(
    rows: Sequence[Dict[str, Any]],
    n: int,
    x_max: float,
    *,
    wave_xs: Optional[Sequence[float]] = None,
    future_bars: Optional[float] = None,
):
    """歷史＋未來軸標（Asia/Taipei）。少刻度、帶年月。

    未來刻度錨在該檔投影浪點 x（DC：軸長跟情境幾何走），不是固定 0.88·72。
    """
    _ = x_max
    ticks: List[float] = []
    labels: List[str] = []
    years_seen: set = set()
    fut = _clamp_future_bars(
        float(future_bars) if future_bars is not None else float(_FUTURE_FALLBACK)
    )

    def _add_hist(i: int) -> None:
        i = max(0, min(int(i), n - 1))
        d = _ymd_to_dt(str(rows[i].get("date") or ""))
        if d is None:
            return
        # 少刻度：約 3 個歷史＋現在
        if ticks and abs(float(i) - ticks[-1]) < max(n / 6.0, 28.0):
            if abs(float(i) - float(n - 1)) < 0.5:
                ticks[-1] = float(i)
                labels[-1] = _fmt_axis_date(d, with_year=True)
            return
        with_year = d.year not in years_seen or abs(float(i) - float(n - 1)) < 0.5
        years_seen.add(d.year)
        ticks.append(float(i))
        labels.append(_fmt_axis_date(d, with_year=with_year))

    def _add_future(xi: float) -> None:
        """未來軸不印日期。目標只寫波浪名稱與價位，不准把索引換成 12/26。"""
        return

    # 歷史：略內縮頭／中／現價，避免旋轉大字被左緣切斷
    head_i = max(0, min(n - 1, int(round(n * 0.04))))
    for i in (head_i, n // 2, n - 1):
        _add_hist(i)
    if not any(abs(t - float(n - 1)) < 0.5 for t in ticks):
        _add_hist(n - 1)

    # 未來：優先錨投影浪點（遠→近挑到最多 2 個），再補軸終點
    cand: List[float] = []
    for x in wave_xs or []:
        try:
            xf = float(x)
        except Exception:
            continue
        if xf > float(n - 1) + 1.0:
            cand.append(xf)
    cand = sorted(set(cand))
    # 取最遠一個＋若跨度大再取中段一個（對齊 3529：(3)與(5) 兩標）
    pick: List[float] = []
    if cand:
        pick.append(cand[-1])
        if len(cand) >= 2 and (cand[-1] - cand[0]) >= max(fut * 0.35, 20.0):
            mid = cand[len(cand) // 2]
            if mid < cand[-1] - 8:
                pick.insert(0, mid)
    for xi in pick:
        _add_future(xi)
    return ticks, labels


# 日期在價、量之間。9pt 水平置中後，3081 最右兩日仍分開。
_AXIS_DATE_PT = 9.0
# 中縫要容得下這行字，不壓價圖、不壓量柱。
_PRICE_VOL_HSPACE = 0.10
_CHART_BOTTOM = 0.06


def _style_axis_date_labels(ax, ticks, n: int) -> None:
    """年月與預估日同一小字：水平、不旋轉，置中在刻度上。不錯開。"""
    from wayne_navigator import _fp

    for lab, xi in zip(ax.get_xticklabels(), ticks):
        is_fut = float(xi) > float(n - 1) + 0.2
        lab.set_fontproperties(_fp(_AXIS_DATE_PT, "bold"))
        lab.set_color("#0d47a1" if is_fut else "#111111")
        lab.set_rotation(0)
        lab.set_ha("center")
        lab.set_va("top")
        lab.set_clip_on(False)


def _ladder_range_note(price: float, idx: int, n: int) -> str:
    """灰框區間文案：如 63/66、關鍵點位。"""
    p = float(price)
    if n == 1:
        lo, hi = p * 0.97, p * 1.03
        return f"{_fmt_px(lo)}/{_fmt_px(hi)}"
    if idx == n // 2:
        return "關鍵點位"
    # 鄰近 ±2%～3% 區間
    band = 0.025 if p >= 100 else 0.04
    return f"{_fmt_px(p * (1 - band))}/{_fmt_px(p * (1 + band))}"


def _infer_asc_support(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """樞紐上升撐：夠兩點才畫。"""
    try:
        from biaoke_chart import _asc_low_pair, _pivots, _line_at
    except Exception:
        return {}
    rows = list(rows or [])
    n = len(rows)
    if n < 24:
        return {}
    highs = [float(r.get("high") or 0) for r in rows]
    lows = [float(r.get("low") or 0) for r in rows]
    _, lo_p = _pivots(highs, lows, left=3)
    pair = _asc_low_pair(lo_p, lows)
    if not pair:
        return {}
    i, j = int(pair[0]), int(pair[1])
    if j - i < 10:
        return {}
    return {
        "i": i,
        "j": j,
        "y1": float(lows[i]),
        "y2": float(lows[j]),
        "y_now": float(_line_at(float(i), lows[i], float(j), lows[j], float(n - 1))),
    }


def _paint_wave_dir_arrows(ax, wave: Dict[str, Any]) -> None:
    """方向箭：修正腿綠下、衝動腿紅上（語意＝走勢意圖，不是買訊）。

    可遷移（D.C.）：(1)→(2)／(3)→(4) 綠下；(2)→(3)／(4)→(5) 紅上。
    """
    wave = wave or {}
    nodes: List[Tuple[float, float, str]] = []
    for n in list(wave.get("confirmed") or []) + list(wave.get("projected") or []):
        try:
            nodes.append(
                (float(n["i"]), float(n["price"]), str(n.get("label") or ""))
            )
        except Exception:
            continue
    # 依 x 排序，兩兩連段
    nodes.sort(key=lambda t: t[0])
    for i in range(len(nodes) - 1):
        x0, y0, _lab0 = nodes[i]
        x1, y1, lab1 = nodes[i + 1]
        dx, dy = x1 - x0, y1 - y0
        if abs(dx) < 1e-6 and abs(dy) < 1e-6:
            continue
        # 箭畫在段中後 55%，避免壓浪號
        t = 0.55
        xa, ya = x0 + t * dx, y0 + t * dy
        down = dy < 0
        col = _EMA12 if down else _LADDER
        # 只在關鍵腿畫：下到 (2)(4)；上到 (3)(5)
        if down and lab1 not in ("(2)", "(4)", "(b)"):
            continue
        if (not down) and lab1 not in ("(3)", "(5)", "(c)", "(1)"):
            continue
        try:
            ax.annotate(
                "",
                xy=(x1, y1),
                xytext=(xa, ya),
                arrowprops={
                    "arrowstyle": "-|>",
                    "color": col,
                    "lw": 1.6,
                    "mutation_scale": 14,
                    "shrinkA": 0,
                    "shrinkB": 6,
                },
                zorder=6,
            )
        except Exception:
            continue


def _draw_price_tag(
    ax, x: float, y: float, text: str, *, fp, face: str, color: str = "white"
) -> None:
    ax.text(
        x,
        y,
        text,
        color=color,
        fontproperties=fp,
        ha="left",
        va="center",
        zorder=8,
        bbox={
            "boxstyle": "round,pad=0.22",
            "facecolor": face,
            "edgecolor": "none",
            "alpha": 0.94,
        },
    )


def _draw_gray_note(ax, x: float, y: float, text: str, *, fp) -> None:
    ax.text(
        x,
        y,
        text,
        color="white",
        fontproperties=fp,
        ha="right",
        va="bottom",
        zorder=7,
        bbox={
            "boxstyle": "round,pad=0.18",
            "facecolor": _TAG_BG,
            "edgecolor": "none",
            "alpha": 0.9,
        },
    )


def _draw_wave_label(
    ax, x: float, y: float, label: str, *, kind: str, fp, color: str
) -> None:
    va = "bottom" if kind == "H" else "top"
    ax.plot(x, y, "o", ms=10.5, color=color, mfc="#fafafa", mew=1.55, zorder=7)
    ax.annotate(
        label,
        xy=(x, y),
        xytext=(0, 10 if kind == "H" else -10),
        textcoords="offset points",
        color=color,
        fontproperties=fp,
        ha="center",
        va=va,
        zorder=8,
        clip_on=False,
    )


def _draw_map_pin(ax, x: float, y: float) -> None:
    """粉紅 map-pin（預估峰）。"""
    ax.plot(x, y, marker="o", ms=7, color=_PIN, zorder=9)
    ax.plot(
        x,
        y,
        marker="v",
        ms=11,
        color=_PIN,
        markeredgecolor="#c2185b",
        markeredgewidth=0.6,
        zorder=9,
    )


def _draw_date_badge(ax, x: float, y_bottom: float, text: str, *, fp) -> None:
    ax.text(
        x,
        y_bottom,
        text,
        color="white",
        fontproperties=fp,
        ha="center",
        va="top",
        zorder=8,
        clip_on=False,
        bbox={
            "boxstyle": "round,pad=0.15",
            "facecolor": _TAG_HOT,
            "edgecolor": "none",
            "alpha": 0.92,
        },
    )


def _parallel_channel_rails(
    pts: Sequence[Tuple[float, float]],
) -> Optional[Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]]:
    """紫平行通道雙軌：中線±振幅。"""
    if len(pts) < 2:
        return None
    px = np.asarray([p[0] for p in pts], dtype=float)
    py = np.asarray([p[1] for p in pts], dtype=float)
    amp = max(float(np.nanmax(py) - np.nanmin(py)) * 0.14, float(abs(py[-1])) * 0.028)
    return px, py - amp, py + amp, py


def _clip_caption(text: str, limit: int) -> str:
    """Telegram 圖說上限 1024；超過時從細微波行開始砍，警語行一定留在最後。"""
    if len(text) <= limit:
        return text
    lines = text.split("\n")
    tail = lines[-1]
    body = lines[:-1]
    plan_at = next((i for i, l in enumerate(body) if l.startswith(("【持股週期", "【盤中即時盯盤"))), len(body))
    keep_tail = body[plan_at:]
    body = body[:plan_at]
    order = ("└ 細微波", "• ", "爆量區", "加分驗證", "前空否定", "起點確認", "交替原則", "· ")
    while len("\n".join(body + keep_tail + [tail])) > limit:
        drop = None
        for pre in order:
            drop = next((
                i for i, l in enumerate(body)
                if l.lstrip().startswith(pre) and not l.lstrip().startswith("主力心態")
            ), None)
            if drop is not None:
                break
        if drop is None:
            if not body:
                keep_tail.pop()
                if not keep_tail:
                    break
                continue
            drop = len(body) - 1
        body.pop(drop)
        if body and body[-1].startswith("【結構翻轉"):
            body.pop()
    return "\n".join(body + keep_tail + [tail])


def _telegram_ssot_try(res: Any, sid: str, db_path: str, *, as_of: str = "", mode: str = "close") -> Optional[Dict[str, Any]]:
    """盤中／盤後同源接線；無庫或引擎失敗就降級。不改 res.mode；三線／目標／凍結膠囊走 apply_ssot。"""
    try:
        from portrait_chart_v2 import apply_ssot_to_wave_result, build_telegram_ssot_bundle

        bundle = build_telegram_ssot_bundle(sid, db_path=db_path, as_of=as_of, mode=mode)
        if bundle:
            apply_ssot_to_wave_result(res, bundle)
            return bundle
    except Exception:
        logger.debug("telegram ssot 略過 sid=%s", sid, exc_info=True)
    return None


def _guard_chart_out(out: str, sid: str, *, is_intraday: bool, as_of: str) -> str:
    try:
        from pathlib import Path

        from portrait_chart_v2 import build_chart_cache_filename, can_overwrite_official_close

        name = Path(out).name if out else ""
        official = "close_official" in name
        if not can_overwrite_official_close(official, is_intraday):
            dest = Path(out).with_name(build_chart_cache_filename(sid, is_intraday=True, as_of=as_of)) if out else Path(
                build_chart_cache_filename(sid, is_intraday=True, as_of=as_of)
            )
            return str(dest)
    except Exception:
        logger.debug("chart out 隔離略過 sid=%s", sid, exc_info=True)
    return out


def _telegram_caption_finalize(
    text: str,
    *,
    is_intraday: bool,
    as_of: str = "",
    ts_label: str = "",
    ssot: Optional[Dict[str, Any]] = None,
    already_html: bool = False,
) -> str:
    try:
        from portrait_chart_v2 import (
            format_holding_watch_summary,
            format_session_stamp_header,
            sanitize_telegram_caption,
        )
    except Exception:
        return str(text or "")[:1024]
    header = format_session_stamp_header(bool(is_intraday), as_of=as_of, ts_label=ts_label)
    extra = format_holding_watch_summary(ssot or {})
    body = str(text or "")
    if header and header not in body.split("\n", 1)[0]:
        body = "\n".join(part for part in (header, extra, body) if part)
    return sanitize_telegram_caption(body, max_len=1024, already_html=already_html)


_SUB_TF_LABEL = {"1D": "日K", "60m": "60分K", "30m": "30分K"}
_WAVE_MODES = (
    "IMPULSE_BULL", "IMPULSE_BEAR", "CORRECTIVE_ABC", "MAJOR_WAVE2_PULLBACK", "BOTTOM_ABC_BOUNCE", "DIAGONAL",
)
_LAYOUT_BG = "#0b0f17"
_LAYOUT_GRID = "#94a3b8"
_LAYOUT_TXT = "#d1d4dc"
_LAYOUT_MUTED = "#9598a1"
_LAYOUT_UP = "#FF5C6C"
_LAYOUT_DN = "#22E584"
_LAYOUT_GOLD = "#f5c542"
_MAIN_W = 0.62
_INV_COL = "#ef4444"
_RIGHT_X = 0.678
_RIGHT_W = 0.292
_INSET_RECT = (_RIGHT_X, 0.060, _RIGHT_W, 0.465)
# 直式 1200×1800：日K、量、近端結構同一條全寬，右側 168px 專放座標與價籤。
_PORTRAIT_FIGSIZE = (7.5, 11.25)
_PLOT_L, _PLOT_W = 0.0300, 0.8000
# 日 K 約 526px、30 分 K 約 338px。日期溝分開量柱與卡片。卡片約 410px，7 行折行後仍放得下。
_PORTRAIT_MAIN_RECT = (_PLOT_L, 0.5600, _PLOT_W, 0.2840)
_PORTRAIT_VOL_RECT = (_PLOT_L, 0.5080, _PLOT_W, 0.0440)
_PORTRAIT_MICRO_TITLE_Y = 0.4580
_PORTRAIT_INSET_RECT = (_PLOT_L, 0.2580, _PLOT_W, 0.1760)
_PORTRAIT_CARD_L = (0.0300, 0.0120, 0.4600, 0.2200)
_PORTRAIT_CARD_R = (0.5100, 0.0120, 0.4600, 0.2200)


def _px_digits_release() -> None:
    """圖畫完把價位小數鎖還原，避免同一進程下一檔上市股被寫成兩位。"""
    from elliott_wave_engine import _px_digits

    _px_digits.set(0)


def _ymd8(v: Any) -> str:
    return "".join(ch for ch in str(v or "") if ch.isdigit())[:8]


def _quote_lag_days(db_path: str, last_ymd: str) -> int:
    """最新日K落後全市場最新交易日的日曆天數。查不到市場日就回 0。"""
    from datetime import datetime
    import sqlite3

    ymd = _ymd8(last_ymd)
    if len(ymd) != 8 or not db_path:
        return 0
    try:
        conn = sqlite3.connect(db_path, timeout=8)
        row = conn.execute(
            "SELECT MAX(replace(date,'-','')) FROM daily_quotes WHERE length(replace(date,'-',''))=8"
        ).fetchone()
        conn.close()
    except Exception:
        return 0
    mkt = _ymd8(row[0] if row else "")
    if len(mkt) != 8 or mkt <= ymd:
        return 0
    return (datetime.strptime(mkt, "%Y%m%d") - datetime.strptime(ymd, "%Y%m%d")).days


def _active_leg(res: Any) -> Any:
    legs = list(getattr(res, "all_leg_reports", None) or [])
    for leg in reversed(legs):
        if "現況" in str(getattr(leg, "wave_name", "")):
            return leg
    return None


def _bars_30m_from_15m(bars: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    groups: Dict[str, Dict[str, Any]] = {}
    for b in bars:
        t = str(b.get("t") or "")
        if len(t) < 12:
            continue
        key = t[:10] + ("00" if int(t[10:12]) < 30 else "30")
        g = groups.get(key)
        if g is None:
            groups[key] = {
                "t": key, "o": float(b["o"]), "h": float(b["h"]),
                "l": float(b["l"]), "c": float(b["c"]), "v": float(b.get("v") or 0),
            }
        else:
            g["h"] = max(g["h"], float(b["h"]))
            g["l"] = min(g["l"], float(b["l"]))
            g["c"] = float(b["c"])
            g["v"] += float(b.get("v") or 0)
    return [groups[k] for k in sorted(groups)]


def load_subwave_bars(
    stock_id: str,
    db_path: str,
    tf: str,
    start_ymd: str,
    last_ymd: str,
    *,
    fetch_budget: float = 6.0,
) -> Tuple[List[Dict[str, Any]], str]:
    """放大鏡分 K：庫內先用；不含末日才向 Yahoo 補（限時）。回 (bars, 實際週期)。

    只用真分 K；30 分由 15 分兩根合成；不足就退 60 分，再不足回日K（呼叫端切日柱）。
    """
    if tf == "1D" or not stock_id or not db_path:
        return [], "1D"
    try:
        from kline_hop import (
            align_minute_window_to_official,
            ensure_scenario_minutes,
            fetch_yahoo_minutes,
            load_minute_bars,
        )
    except Exception:
        return [], "1D"
    ensure_scenario_minutes(stock_id, db_path, last_ymd)
    iv = "15" if tf in ("30m", "15m") else "60"
    bars = load_minute_bars(stock_id, iv, db_path)
    stale = (
        not bars
        or str(bars[-1].get("t") or "")[:8] < last_ymd
        or str(bars[0].get("t") or "")[:8] > start_ymd
    )
    if stale:
        box: Dict[str, Any] = {}

        def _go() -> None:
            try:
                box["b"] = fetch_yahoo_minutes(stock_id, iv, db_path)
            except Exception:
                logger.debug("放大鏡分K補抓失敗 sid=%s", stock_id, exc_info=True)

        th = threading.Thread(target=_go, daemon=True)
        th.start()
        th.join(fetch_budget)
        if box.get("b"):
            bars = box["b"]
    bars = align_minute_window_to_official(bars, stock_id, db_path)
    seg = [b for b in bars if start_ymd <= str(b.get("t") or "")[:8] <= last_ymd]
    if tf == "30m":
        seg = _bars_30m_from_15m(seg)
    if len(seg) >= 4 and str(seg[-1].get("t") or "")[:8] == last_ymd:
        return seg, tf
    if tf == "30m":
        return load_subwave_bars(
            stock_id, db_path, "60m", start_ymd, last_ymd, fetch_budget=fetch_budget
        )
    return [], "1D"


def _layout_candles(ax, opens, highs, lows, closes, *, width: float = 0.58, lw: float = 1.0) -> None:
    span = (max(highs) - min(lows)) if len(highs) else 1.0
    min_body = max(span * 0.004, 1e-6)
    for i, (o, h, l, c) in enumerate(zip(opens, highs, lows, closes)):
        col = _LAYOUT_UP if c >= o else _LAYOUT_DN
        ax.plot([i, i], [l, h], color=col, lw=lw, zorder=3)
        ax.add_patch(
            Rectangle(
                (i - width / 2, min(o, c)), width, max(abs(c - o), min_body),
                facecolor=col, edgecolor=col, lw=min(lw, 0.8), zorder=4,
            )
        )


def _disp_w(s: str) -> float:
    return sum(0.55 if ord(ch) < 0x2E80 else 1.0 for ch in s)


_WRAP_ATOM = re.compile(
    r"[（(]?量\s*[+-]?\d[\d,]*(?:\.\d+)?\s*倍[）)]?"
    r"|約\s*\d{1,2}/\d{1,2}"
    r"|前日（\d{1,2}/\d{1,2}）收盤"
    r"|[（【「《(\[]*"
    r"(?:[A-Za-z0-9]+(?:[-/][A-Za-z0-9]+)+"
    r"|[+-]?\d[\d,]*(?:\.\d+)?(?:[～~][+-]?\d[\d,]*(?:\.\d+)?)?(?:\s?(?:%|[xX]|倍|元|張|點|日|根|個))?"
    r"|[A-Za-z][A-Za-z0-9_.]*(?:\([^)\s]{1,4}\))?"
    r"|\s*→\s*"
    r"|[^\s])"
    r"[）】」》)\]，。、；：！？｜%,.;:!?…]*"
    r"|\s+"
)
_WRAP_SOFT_END = ("，", "。", "；", "：", "、", "｜", "→")


def _wrap_cjk(text: str, width: float, indent: str = "   ") -> List[str]:
    """按全形寬折行。只在整字／整數／整個浪碼之間斷，標點黏前字；優先在標點後斷，不留單字孤行。"""
    atoms = [a for a in _WRAP_ATOM.findall(str(text or "")) if a]
    lines: List[List[str]] = [[]]

    def _w(parts: Sequence[str]) -> float:
        return _disp_w("".join(parts))

    for atom in atoms:
        cur = lines[-1]
        room = width - (_disp_w(indent) if len(lines) > 1 else 0.0)
        if not atom.strip() and not cur:
            continue
        if cur and _w(cur + [atom]) > room and atom.strip():
            cut = None
            for k in range(len(cur) - 1, 0, -1):
                if cur[k].rstrip().endswith(_WRAP_SOFT_END) and _w(cur[: k + 1]) >= room * 0.6:
                    cut = k + 1
                    break
            carry = cur[cut:] if cut is not None else []
            if cut is not None:
                del cur[cut:]
            while carry and not carry[0].strip():
                carry.pop(0)
            lines.append(carry + [atom.lstrip()])
            continue
        cur.append(atom)

    def _vis(parts: Sequence[str]) -> int:
        return sum(1 for ch in "".join(parts) if not ch.isspace() and ch not in "，。、；：！？）】」%,.;:!?")

    while len(lines) >= 2 and _vis(lines[-1]) <= 1 and len([a for a in lines[-2] if a.strip()]) >= 2:
        prev = lines[-2]
        while prev and not prev[-1].strip():
            prev.pop()
        lines[-1].insert(0, prev.pop())
        if _vis(lines[-1]) >= 2:
            break
    out: List[str] = []
    for i, parts in enumerate(lines):
        body = "".join(parts).strip()
        if body:
            out.append((indent if i else "") + body)
    return out


_AXIS_MERGE_PCT = 0.003
_AXIS_MIN_DY = 0.032
_AXIS_Y_LO, _AXIS_Y_HI = 0.02, 0.96
_AXIS_LEADER_DY = 0.004


_VOL_SUP_COL = "#A78BFA"


_PIVOT_COL = "#E879F9"


def _scenario_arrow_text(br: Any, pivot: float, tgts: List[float]) -> str:
    verb = "上看" if br.rising else "下看"
    if br.role == "PRIMARY":
        head = f"主劇本 {'壓' if not br.rising else '守'}{fmt_px(pivot)}"
    else:
        head = f"備用 {'站回' if br.rising else '破'}{fmt_px(pivot)}"
    return f"{head}\n{verb} {'/'.join(fmt_px(t) for t in tgts[:2])}"


def _paint_one_future(ax, res: Any, n: int, last_c: float, crop: int, is_bear: bool):
    """全波型只畫一條未來路徑。有主劇本時用它的第一目標與箭頭色。"""
    from dual_scenario import PRIMARY_COL, live_targets
    from wave_plan_v7 import merge_close_targets

    px = 0.0
    color = "#F43F5E" if is_bear else "#E7C98A"
    label = "主路徑"
    ssot = dict(getattr(res, "telegram_ssot", None) or {})
    ssot_empty = bool(ssot) and not list(ssot.get("targets") or [])
    dual = getattr(res, "dual_scenario", None)
    primary = getattr(dual, "primary", None) if dual is not None and getattr(dual, "enabled", False) else None
    force_band = primary is not None and not list(getattr(primary, "target_prices", None) or [])
    if ssot_empty:
        force_band = True
        primary = None
        ax._wayne_target = None
    elif ssot:
        from portrait_chart_v2 import _ssot_target_map

        mapped = _ssot_target_map(ssot)
        if mapped:
            force_band = False
            primary = None
            px = next(iter(mapped.values()))
            label = next(iter(mapped.keys()))
    if force_band:
        primary = None
    if primary is not None:
        tgts = [float(v) for v in (live_targets(primary, float(last_c)) or []) if float(v) > 0]
        if tgts:
            px = tgts[0]
            color = str(getattr(primary, "arrow_color", "") or PRIMARY_COL)
            label = str(getattr(primary, "label", "") or label)
    if px <= 0 and not force_band and not ssot_empty:
        merged = merge_close_targets({str(k): float(v) for k, v in (getattr(res, "targets", None) or {}).items()})
        vals = [float(v) for v in merged.values() if float(v) > 0]
        if is_bear:
            side = [v for v in vals if v < float(last_c)]
            px = max(side) if side else 0.0
        else:
            side = [v for v in vals if v > float(last_c)]
            px = min(side) if side else 0.0
        if px:
            label = next((k for k, v in merged.items() if abs(float(v) - px) < 1e-6), label)
    cp = getattr(res, "chart_pattern", None)
    if px <= 0 and cp is not None and not force_band and not ssot_empty:
        try:
            px = float(getattr(cp, "target", 0) or 0)
        except (TypeError, ValueError):
            px = 0.0
        if px:
            label = "等幅"
    if px <= 0 or n < 1:
        if n < 1:
            return None
        band_lo = float(last_c) * 0.97
        band_hi = float(last_c) * 1.03
        defense = getattr(res, "defense_level", None)
        if defense:
            try:
                band_lo = min(band_lo, float(defense[0]))
                band_hi = max(band_hi, float(defense[0]))
            except (TypeError, ValueError, IndexError):
                pass
        ax.axhspan(min(band_lo, band_hi), max(band_lo, band_hi), color="#38bdf8", alpha=0.08, zorder=2)
        ax._wayne_future = "band"
        return ax.text(
            float(n - 1), float(last_c), "區間觀察帶", color="#7DD3FC", fontsize=10,
            fontweight="bold", ha="right", va="bottom", zorder=9,
        )
    if is_bear or px < float(last_c):
        color = "#F43F5E" if primary is None else color
    runway = max(6.0, 0.12 * float(n))
    x_end = float(n - 1) + runway
    try:
        x0, x1 = ax.get_xlim()
        if x_end > float(x1) - 0.4:
            ax.set_xlim(x0, x_end + 0.8)
    except Exception:
        pass
    ax.annotate(
        "", xy=(x_end, px), xytext=(float(n - 1), float(last_c)), zorder=8,
        arrowprops=dict(arrowstyle="-|>", color=color, lw=1.8, ls="--", mutation_scale=14),
    )
    ax._wayne_future = "arrow"
    ax._wayne_target = (float(px), str(label), color)
    return None


def _scenario_future_bars(res: Any, df: Any) -> float:
    """給舊 meta 的未來軸。同一模式也用型態寬度與等幅距離分開，不准三檔同一個數。"""
    try:
        mode0 = str(getattr(res, "mode", "") or "")
        if mode0 == "IMPULSE_BULL":
            legs = list(getattr(res, "all_leg_reports", None) or [])
            if legs:
                return float(max(18.0, min(120.0, abs(legs[0].end_piv.idx - legs[0].start_piv.idx) * 1.1)))
            return 48.0
        if mode0 == "FALLBACK_FIB_BOX":
            return 36.0
        base = 28.0
        cp = getattr(res, "chart_pattern", None)
        if cp is not None:
            idxs = []
            for item in list(getattr(cp, "points", None) or []):
                try:
                    idxs.append(int(item[0]))
                except (TypeError, ValueError, IndexError):
                    continue
            if len(idxs) >= 2:
                base = float(max(idxs) - min(idxs))
            last_c = float(df["close"].iloc[-1]) if df is not None and len(df) else 0.0
            neck = float(getattr(cp, "neck", 0) or 0)
            tgt = float(getattr(cp, "target", 0) or 0)
            if last_c > 0 and neck > 0 and tgt > 0:
                base += abs(tgt - neck) / last_c * 40.0
            return float(max(16.0, min(72.0, base)))
        return base
    except Exception:
        return 36.0


def future_span_bars(res: Any, n: int, crop: int = 0) -> float:
    """未來軸用當前浪段已走的交易日根數，不把每檔都畫成同一固定長度。"""
    active = getattr(res, "active", None)
    start = getattr(active, "start_piv", None)
    span = 8.0
    if start is not None:
        try:
            span = float(n - 1) - (float(getattr(start, "idx", n - 1)) - float(crop))
        except (TypeError, ValueError):
            span = 8.0
    if span < 4:
        span = 8.0
    return min(max(span, 6.0), 24.0)


def _weekly_seat(df: Any, last_c: float) -> str:
    """收盤在近 26 週高低區間的位置：低檔／中段／高檔。"""
    try:
        import pandas as pd

        dates = pd.to_datetime(df["date"].astype(str).str.replace("-", "", regex=False), format="%Y%m%d", errors="coerce")
        tmp = df.assign(_d=dates).dropna(subset=["_d"])
        if len(tmp) < 10:
            return "中段"
        wk = tmp.set_index("_d").resample("W")
        hi = float(wk["high"].max().tail(26).max())
        lo = float(wk["low"].min().tail(26).min())
    except Exception:
        return "中段"
    if not hi or hi <= lo:
        return "中段"
    pos = (float(last_c) - lo) / (hi - lo)
    if pos <= 0.33:
        return "低檔"
    if pos >= 0.67:
        return "高檔"
    return "中段"


def _paint_portrait_header(
    fig,
    *,
    stock: Dict[str, Any],
    price: float,
    change: float,
    pct: float,
    pack: Dict[str, Any],
    capsules: str,
    notice: str,
    ohlc: str,
    volume: str,
) -> None:
    """直式標頭三行：名稱與收盤、產業膠囊與徽章位、基準時間與單行 OHLCV。非買訊只放這一行。"""
    from ui_theme import LABEL, UP, DN

    sid = str(stock.get("sid") or "")
    name = str(stock.get("name") or "")
    mkt = str(stock.get("market") or "")
    quote = f"{price:.2f}" if mkt in ("興櫃", "EM") or abs(float(price)) < 50 else f"{price:.1f}"
    arrow = "▲" if change >= 0 else "▼"
    move = f"{arrow} {abs(change):.2f} ({pct:+.2f}%)"
    move_color = DN if change < 0 else UP if change > 0 else LABEL
    fig.text(0.030, 0.958, f"{sid} {name}".strip(), color="#F8FAFC", fontsize=20, fontweight="bold", ha="left", va="center")
    fig.text(0.970, 0.968, quote, color="#F8FAFC", fontsize=22, fontweight="bold", ha="right", va="center")
    fig.text(0.970, 0.942, move, color=move_color, fontsize=12, ha="right", va="center")
    fig.text(0.030, 0.914, capsules, color="#E7C98A", fontsize=12, ha="left", va="center")
    stamp = str(pack.get("stamp") or "")
    meta = [b for b in (stamp, notice, "滾動推論・非買訊") if b]
    tape = [b for b in (ohlc, volume) if b]
    line_meta = fig.text(0.030, 0.886, "｜".join(meta), color="#CBD5E1", fontsize=10.5, ha="left", va="center")
    line_tape = fig.text(0.030, 0.864, "｜".join(tape), color="#CBD5E1", fontsize=10.5, ha="left", va="center")
    _fit_header_line(fig, line_meta)
    _fit_header_line(fig, line_tape)


def _fit_header_line(fig: Any, line: Any) -> None:
    """表頭兩行維持 10.5pt。出框只拿掉括號裡的預估量，不准再縮成螞蟻字。"""
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    limit = float(fig.bbox.width) * 0.97
    if line.get_fontsize() < 10.5:
        line.set_fontsize(10.5)
    fig.canvas.draw()
    if line.get_window_extent(rend).x1 <= limit:
        return
    raw = str(line.get_text() or "")
    short = re.sub(r"（[^）]*）", "", raw)
    if short != raw:
        line.set_text(short)
        fig.canvas.draw()


def _theme_capsules(stock: Dict[str, Any]) -> str:
    raw = "｜".join(str(stock.get(k) or "") for k in ("market", "chain", "fine"))
    raw = raw.replace("_", "・")
    parts: List[str] = []
    for bit in re.split(r"[｜・]", raw):
        bit = bit.strip()
        if bit and bit not in parts:
            parts.append(bit)
    return "・".join(parts)


def _stack_xlim(n: int) -> Tuple[float, float]:
    """歷史 K 佔軸寬 88%，右側 12% 留給推演箭頭，箭頭停在框內。"""
    left = -0.6
    if n < 2:
        return left, left + 8.0
    right = left + (float(n - 1) - left) / 0.88
    return left, right


def draw_scenario_arrows(ax: Any, dual: Any, n: int, price: float, x_max: float) -> List[Any]:
    """主圖雙劇本：金色虛線主劇本從現價指向第一目標；橘色虛線備用從劇本分界指向備用第一目標。
    目標在畫圖當下再過一次方向防護（已越過的不畫）。回傳文字物件給排版檢查。"""
    from dual_scenario import live_targets

    out: List[Any] = []
    x0 = float(n - 1)
    drawn_up = None
    for br, x_end in ((dual.primary, x_max - 2.0), (dual.alternate, x_max - 5.5)):
        tgts = live_targets(br, price)
        if not tgts:
            continue
        if drawn_up is not None and bool(br.rising) == drawn_up:
            continue
        drawn_up = bool(br.rising)
        y0 = float(price) if br.role == "PRIMARY" else float(dual.pivot_price)
        head_px = float(dual.pivot_price)
        if not br.rising:
            nd = getattr(br, "next_defense", None)
            if nd and float(nd) > float(price):
                head_px = float(nd)
            if float(tgts[0]) >= head_px:
                continue
        else:
            head_px = float(dual.pivot_price)
        ax.annotate(
            "", xy=(x_end, tgts[0]), xytext=(x0, y0), zorder=9,
            arrowprops=dict(arrowstyle="-|>", color=br.arrow_color, lw=1.8, ls="--", mutation_scale=15),
        )
        out.append(ax.text(
            x_max - 0.4, tgts[0], _scenario_arrow_text(br, head_px, tgts),
            color=br.arrow_color, fontsize=9, fontweight="bold", ha="right",
            va="bottom" if br.rising else "top", linespacing=1.15, zorder=10,
            bbox=dict(boxstyle="round,pad=0.2", facecolor="#131722", edgecolor="none", alpha=0.85),
        ))
    return out


def vol_support_level(res: Any, price: float) -> Optional[Tuple[float, str]]:
    """近 60 日爆量 K 低點線：在現價下叫「爆量撐」、在上叫「爆量壓」（不把頭上的價說成撐）。"""
    v = getattr(res, "vol_support_price", None)
    if not v:
        return None
    word = "爆量撐" if float(v) <= float(price) else "爆量壓"
    return float(v), f"{word} ({res.vol_support_date}) {fmt_px(v)}"


def _axis_label_rank(text: str, col: str) -> int:
    """右軸標合併時留誰的樣式：失效線 > 最新收盤 > 劇本分界 > 爆量撐 > 原防守 > 目標關卡。"""
    if col == _INV_COL or "失效" in text.split(" ", 1)[0]:
        return 0
    if col == "#ffffff":
        return 1
    if text.startswith("劇本分界"):
        return 2
    if text.startswith("爆量"):
        return 3
    if "防守" in text or "回測" in text:
        return 4
    return 5


def merge_axis_labels(
    items: Sequence[Tuple[float, str, str]], pct: float = _AXIS_MERGE_PCT
) -> List[Tuple[float, str, str]]:
    """價差 ≤pct 的右軸標併一個；同價只寫一次價、名稱去重，不同價各自留價；樣式取優先序最高者。"""
    import re

    def _nm(s: str) -> str:
        nm = re.sub(r"\s*\(\d*\.\d+[^)]*\)", "", s.rsplit(" ", 1)[0])
        return "失效" if nm == "失效線" else nm

    groups: List[List[Tuple[float, str, str]]] = []
    for it in sorted(items, key=lambda t: t[0]):
        near = groups and abs(it[0] - groups[-1][0][0]) <= max(abs(it[0]), 1e-6) * pct
        if near:
            groups[-1].append(it)
        else:
            groups.append([it])
    out: List[Tuple[float, str, str]] = []
    for g in groups:
        if len(g) == 1:
            out.append(g[0])
            continue
        best = min(g, key=lambda t: _axis_label_rank(t[1], t[2]))
        by_px: Dict[str, List[str]] = {}
        for _, text, _ in g:
            names = by_px.setdefault(text.rsplit(" ", 1)[-1], [])
            for nm in _nm(text).split("／"):
                if nm and nm not in names:
                    names.append(nm)
        lead = best[1].rsplit(" ", 1)[-1]
        order = [lead] + [px for px in by_px if px != lead]
        txt = "｜".join(f"{'／'.join(by_px[px])} {px}" for px in order)
        out.append((best[0], txt, best[2]))
    neck_seen = set()
    slim: List[Tuple[float, str, str]] = []
    for item in out:
        px = item[1].rsplit(" ", 1)[-1]
        if "頸" in item[1]:
            if px in neck_seen:
                continue
            neck_seen.add(px)
        slim.append(item)
    return slim


def spread_label_ys(
    orig: Sequence[float], min_dy: float = _AXIS_MIN_DY,
    lo: float = _AXIS_Y_LO, hi: float = _AXIS_Y_HI, iters: int = 12, pull: float = 0.2,
) -> List[float]:
    """右軸標一維防碰撞（軸歸一化 0～1）：前推、頂端夾緊回推、往原位彈性拉回，間距恆 ≥min_dy、落在 [lo, hi]。

    回傳順序同輸入。標太多塞不下時把間距壓到剛好塞滿。
    """
    n = len(orig)
    if n == 0:
        return []
    order = sorted(range(n), key=lambda i: orig[i])
    o = [float(orig[i]) for i in order]
    gap = min(float(min_dy), (hi - lo) / (n - 1)) if n > 1 else float(min_dy)
    y = [min(max(v, lo), hi) for v in o]

    def _push() -> None:
        y[0] = max(y[0], lo)
        for i in range(1, n):
            if y[i] - y[i - 1] < gap:
                y[i] = y[i - 1] + gap
        if y[-1] > hi:
            y[-1] = hi
            for i in range(n - 2, -1, -1):
                if y[i + 1] - y[i] < gap:
                    y[i] = y[i + 1] - gap

    for _ in range(iters):
        _push()
        for i in range(n):
            t = y[i] + pull * (o[i] - y[i])
            low = y[i - 1] + gap if i else lo
            up = y[i + 1] - gap if i < n - 1 else hi
            if low <= up:
                y[i] = min(max(t, low), up)
    _push()
    out = [0.0] * n
    for k, i in enumerate(order):
        out[i] = y[k]
    return out


def _ssot_on_ax(ax: Any) -> Dict[str, Any]:
    raw = getattr(ax, "_wayne_ssot", None)
    return dict(raw) if isinstance(raw, Mapping) else {}


def _key_levels(ax: Any, levels: Sequence[Tuple[float, str, str]], defense: float) -> List[Tuple[float, str, str]]:
    """主圖右軸只留防守與一個主目標。費波、型態階梯、爆量、分界等長說明改寫在下方卡片。

    兩者都沒有時退回失效線，主圖至少有一條可守的價。有 telegram_ssot 時防守／目標以 SSOT 為準。
    """
    ssot = _ssot_on_ax(ax)
    if ssot:
        try:
            ssot_def = float(ssot.get("defense_px") or 0)
        except (TypeError, ValueError):
            ssot_def = 0.0
        if ssot_def > 0:
            defense = ssot_def
    out: List[Tuple[float, str, str]] = []
    feet = [lv for lv in levels if any(k in str(lv[1]) for k in ("左腳", "右腳"))]
    if defense > 0:
        label = f"防守 {fmt_px(defense)}"
        out.append((float(defense), label, _DEF_YELLOW))
    tgt = getattr(ax, "_wayne_target", None)
    if ssot and not list(ssot.get("targets") or []):
        tgt = None
    if tgt and float(tgt[0]) > 0:
        px = float(tgt[0])
        if not out or abs(px - out[0][0]) > max(abs(px), 1.0) * 0.005:
            out.append((px, f"目標 {fmt_px(px)}", str(tgt[2] or "#FB923C")))
    for lv in feet:
        py = float(lv[0])
        if any(abs(py - float(o[0])) <= max(abs(py), 1.0) * 0.005 for o in out):
            continue
        out.append(lv)
    if not out:
        out = [lv for lv in levels if lv[2] == _INV_COL][:1]
    return out


def _defense_axis_text(text: str) -> str:
    """右軸已有防守字就不再加前綴。"""
    raw = str(text or "")
    if "防守" in raw:
        return raw
    return f"防守｜{raw}"


def _open_defense_invalid(placed, y_lo, y_hi, trail_txt: str):
    """防守與失效保持在自己的價上。重疊改由橫向退讓處理，不再把 Y 推離水平線。"""
    return placed


def _stagger_levels(
    items: Sequence[Tuple[float, str, str]], y_lo: float, y_hi: float, min_dy: float = 0.044
) -> List[Tuple[float, float, str, str]]:
    """右軸價位標：同價（差 ≤0.3%）併一個。放置價鎖在原價，誤差留給 0.5% 斷言。

    回 (原價, 放置價, 字, 色)。重疊不在這裡改 Y。
    """
    _ = (y_lo, y_hi, min_dy)
    merged = merge_axis_labels(items)
    return [(y, y, t, c) for y, t, c in merged]


def _dodge_inv_note(fig: Any, ax: Any, note: Any, anns: Sequence[Any], pad_px: float = 3.0) -> None:
    """「破 X 失效」小字被浪點標框蓋到時：先往遠離失效線方向推開，推出軸外再改貼到標框左側。"""
    try:
        r = fig.canvas.get_renderer()
    except Exception:
        return
    to_data = ax.transData.inverted()
    ax_box = ax.get_window_extent(r)
    from matplotlib.text import Text

    for ann in anns:
        ann.update_positions(r)
        box_pad = ann.get_bbox_patch().get_boxstyle().pad * ann.get_fontsize() * fig.dpi / 72.0
        nb, ab = note.get_window_extent(r), Text.get_window_extent(ann, r).expanded(1.0, 1.0)
        ab = ab.from_extents(ab.x0 - box_pad, ab.y0 - box_pad, ab.x1 + box_pad, ab.y1 + box_pad)
        if not nb.overlaps(ab):
            continue
        x, y = note.get_position()
        down = note.get_va() == "top"
        shift = (nb.y1 - ab.y0 + pad_px) if down else -(ab.y1 - nb.y0 + pad_px)
        y_px = ax.transData.transform((x, y))[1] - shift
        if (y_px - nb.height >= ax_box.y0) if down else (y_px + nb.height <= ax_box.y1):
            note.set_y(float(to_data.transform((0.0, y_px))[1]))
            continue
        x_px = ab.x0 - pad_px
        note.set_x(float(to_data.transform((x_px, 0.0))[0]))
        note.set_ha("right")


def _dodge_scenario_labels(fig: Any, ax: Any, labels: Sequence[Any], anns: Sequence[Any], pad_px: float = 12.0) -> None:
    """雙劇本箭頭字被浪點標框或另一支劇本字蓋到：沿遠離現價方向推開，推出軸外就反向。"""
    try:
        r = fig.canvas.get_renderer()
    except Exception:
        return
    from matplotlib.text import Text

    to_data = ax.transData.inverted()
    ax_box = ax.get_window_extent(r)
    obst = []
    for ann in anns:
        if hasattr(ann, "update_positions"):
            ann.update_positions(r)
        patch = ann.get_bbox_patch() if hasattr(ann, "get_bbox_patch") else None
        bp = patch.get_boxstyle().pad * ann.get_fontsize() * fig.dpi / 72.0 if patch is not None else 2.0
        ab = Text.get_window_extent(ann, r)
        obst.append(ab.from_extents(ab.x0 - bp, ab.y0 - bp, ab.x1 + bp, ab.y1 + bp))
    for lab in labels:
        up = lab.get_va() == "bottom"
        for _ in range(8):
            nb = lab.get_window_extent(r)
            hit = next((ob for ob in obst if nb.overlaps(ob)), None)
            if hit is None:
                break
            x, y = lab.get_position()
            y_px = ax.transData.transform((x, y))[1]
            y_new = y_px + (hit.y1 - nb.y0 + pad_px) if up else y_px - (nb.y1 - hit.y0 + pad_px)
            if (y_new + nb.height > ax_box.y1) if up else (y_new - nb.height < ax_box.y0):
                up = not up
                lab.set_va("bottom" if up else "top")
                continue
            lab.set_y(float(to_data.transform((0.0, y_new))[1]))
        obst.append(lab.get_window_extent(r))


def _price_break_cut(rows: Sequence[Dict[str, Any]], ratio: float = 3.0) -> int:
    """相鄰官方收盤差 ≥3 倍（面額變更／減資／分割未還原）→ 回最後一個斷層後第一根的索引；無斷層回 0。"""
    cut = 0
    for i in range(1, len(rows)):
        try:
            a, b = float(rows[i - 1].get("close") or 0), float(rows[i].get("close") or 0)
        except (TypeError, ValueError):
            continue
        if a > 0 and b > 0 and (b / a >= ratio or a / b >= ratio):
            cut = i
    return cut


def _crop_price_break(rows: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], str]:
    """未還原價位斷層（面額變更／減資）：只取斷層後判讀並回說明行；斷層後不足 _MIN_BARS 就不裁。"""
    cut = _price_break_cut(rows)
    if not cut or len(rows) - cut < _MIN_BARS:
        return rows, ""
    p = cut - 1
    while p > 0 and not float(rows[p].get("volume") or 0):
        p -= 1
    d0, d1 = _ymd8(rows[p].get("date")), _ymd8(rows[cut].get("date"))
    note = (
        f"資料口徑：{d0[4:6]}/{d0[6:]} 收 {fmt_close(float(rows[p]['close']))} → "
        f"{d1[4:6]}/{d1[6:]} 收 {fmt_close(float(rows[cut]['close']))} 價位斷層（疑面額變更／減資，官方日K未還原）"
        f"→ 只取斷層後 {len(rows) - cut} 根判讀"
    )
    return rows[cut:], note


def _short_axis_name(fname: str) -> str:
    """右軸標準短詞。保留日期、括號、費波三位小數，不准再按字數砍價。"""
    import re

    raw = str(fname or "").strip()
    ratio = ""
    rm = re.search(r"(0\.\d{3}|1\.00\d*)", raw)
    if rm:
        ratio = rm.group(1)
    if "爆量" in raw:
        dm = re.search(r"(\d{2}/\d{2})", raw)
        word = "爆量撐" if ("撐" in raw or "下緣" in raw) else ("爆量壓" if "壓" in raw else "爆量")
        return f"{word}({dm.group(1)})" if dm else word
    if re.search(r"W5", raw) and ratio:
        return f"W5_{ratio}x"
    if "C波" in raw and ratio:
        shown = "1.0" if ratio.startswith("1") else ratio
        tail = "重疊" if "重疊" in raw else ""
        return f"C波 {shown}倍{tail}"
    if re.search(r"大\s*[（(]\s*[IⅠ1]\s*[）)]", raw) or "大(1)" in raw or "大（1）" in raw:
        if ratio:
            return f"大(1){ratio}"
        return "大(1)頂" if "頂" in raw else "大(1)"
    if re.search(r"大\s*[（(]\s*(?:II|Ⅱ|2)\s*[）)]", raw) or "大(2)" in raw or "大（2）" in raw:
        if ratio:
            return f"大(2){ratio}"
        if "低" in raw:
            return "大(2)低"
        if "回測" in raw:
            return "大(2)回測"
        return "大(2)"
    if re.search(r"W4", raw) and ratio:
        word = "W4回測" if ("回測" in raw or "撐" in raw) else "W4壓"
        return f"{word}{ratio}"
    if re.search(r"(^|[^A-Z])B", raw) and ratio and "箱" not in raw:
        return f"B{ratio}"
    if "跌破後" in raw:
        return "破後測幅"
    if "型態目標" in raw or "等幅" in raw:
        xm = re.search(r"(\d+(?:\.\d+)?)x", raw) or re.search(r"(1\.0+)", raw)
        bit = xm.group(1) if xm else "1.0"
        shown = "等幅" if bit.startswith("1.0") or bit.startswith("1") else f"{bit}倍"
        return f"型態目標 {shown}"
    if "失效" in raw:
        return "失效"
    s = raw.replace("W4回測", "W4").replace("W4受彈壓", "W4壓")
    s = re.sub(r"([^/｜\s]{2,})(?:[/｜]\1[^/｜]*)", r"\1", s)
    named = {
        "多空分界": "多空",
        "強勢關卡": "強勢",
        "回測支撐": "回測",
        "箱頂壓力": "箱頂",
        "箱底防守": "箱底",
        "多頭旗型": "旗型",
        "空頭旗型": "旗型",
        "跌破後目標": "破後測幅",
        "跌破後等幅": "破後測幅",
    }
    for src, dst in named.items():
        if src in s:
            return dst
    return s


def _lift_ticks_off_tags(ax: Any) -> None:
    """價籤蓋住的刻度連字帶短橫線一起拿掉，不留殘筆。其餘刻度仍盡量留 4 個。"""
    try:
        fig = ax.figure
        fig.canvas.draw()
        rend = fig.canvas.get_renderer()
    except Exception:
        return
    right_edge = float(ax.get_window_extent(rend).x1)
    tags = []
    for t in ax.texts:
        if not t.get_visible() or not str(t.get_text() or "").strip():
            continue
        bb = t.get_window_extent(rend)
        if type(t.get_transform()).__name__ == "BlendedGenericTransform" or bb.x0 >= right_edge - 48:
            tags.append(t)
    if not tags:
        return

    def _ticks():
        out = []
        for tk in ax.yaxis.get_major_ticks():
            for lab in (tk.label1, tk.label2):
                if lab.get_visible() and str(lab.get_text() or "").strip():
                    out.append(lab)
        return out

    fig.canvas.draw()
    covered = []
    for text in tags:
        bb = text.get_window_extent(rend)
        for lab in list(_ticks()):
            tb = lab.get_window_extent(rend)
            near_x = tb.x1 >= bb.x0 - 36 and tb.x0 <= bb.x1 + 48
            overlap = min(bb.y1, tb.y1) - max(bb.y0, tb.y0)
            if near_x and overlap > 0 and all(lab is not item[1] for item in covered):
                covered.append((overlap, lab))
    covered.sort(key=lambda item: item[0], reverse=True)
    for _overlap, lab in covered:
        lab.set_visible(False)
        lab.set_text("")
    fig.canvas.draw()
    if len(_ticks()) < 4:
        import math

        lo_y, hi_y = sorted(float(v) for v in ax.get_ylim())
        span_y = hi_y - lo_y or 1.0
        taken = []
        for text in tags:
            bb = text.get_window_extent(rend)
            if bb.x1 < right_edge - 8:
                continue
            taken.append((bb.y0 - 2, bb.y1 + 2))
        raw_step = max(span_y / 5.0, 0.5)
        mag = 10 ** math.floor(math.log10(raw_step))
        extras: List[float] = []
        for mult in (5.0, 2.0, 1.0, 0.5, 0.2):
            step = mult * mag
            if step <= 0:
                continue
            trial: List[float] = []
            cursor = step * (math.floor(lo_y / step) + 1)
            while cursor < hi_y - step * 0.05 and len(trial) < 6:
                px = round(float(cursor), 4)
                cursor += step
                if px <= lo_y + span_y * 0.02 or px >= hi_y - span_y * 0.02:
                    continue
                py = float(ax.transData.transform((0.0, px))[1])
                if any(a <= py <= b for a, b in taken):
                    continue
                trial.append(px)
            extras = trial
            if len(trial) >= 4:
                break
        if len(extras) >= 4:
            ax.set_yticks(extras[:6])
            ax.tick_params(axis="y", labelleft=False, labelright=True, colors="#B8C4D4", labelsize=11)
            fig.canvas.draw()
    fig.canvas.draw()
    for tk in ax.yaxis.get_major_ticks():
        texts = [str(lab.get_text() or "").strip() for lab in (tk.label1, tk.label2)]
        if any(texts) and not any(lab.get_visible() for lab in (tk.label1, tk.label2)):
            tk.label2.set_visible(True)
            continue
        shown = any(
            lab.get_visible() and str(lab.get_text() or "").strip()
            for lab in (tk.label1, tk.label2)
        )
        if not shown:
            tk.label1.set_visible(False)
            tk.label2.set_visible(False)
            tk.tick1line.set_visible(False)
            tk.tick2line.set_visible(False)
            grid = getattr(tk, "gridline", None)
            if grid is not None:
                grid.set_visible(False)


def _fit_slot_label(fig: Any, lab: Any, left_px: float) -> None:
    """右對齊的近端價籤若往左穿出繪圖區，就縮小；仍太長只留價。"""
    try:
        r = fig.canvas.get_renderer()
    except Exception:
        return

    def _over() -> bool:
        fig.canvas.draw()
        return lab.get_window_extent(r).x0 < left_px

    floor = 11.0 if fig.get_figheight() > fig.get_figwidth() else 6.4
    while _over() and lab.get_fontsize() > floor + 0.05:
        lab.set_fontsize(max(floor, lab.get_fontsize() - 0.35))
    if not _over():
        return
    raw = str(lab.get_text() or "")
    px = raw.rsplit(" ", 1)[-1]
    if px and px != raw:
        head = "防守" if "防守" in raw else (raw.split()[0] if raw.split() else "")
        lab.set_text(f"{head} {px}".strip())
        while _over() and lab.get_fontsize() > floor + 0.05:
            lab.set_fontsize(max(floor, lab.get_fontsize() - 0.35))
        if _over():
            lab.set_visible(False)


def _fit_axis_label(fig: Any, lab: Any, right_frac: float) -> None:
    """右軸價位標不准伸進放大鏡／切邊：先拿掉名稱內括號說明，仍太長再截名稱；價位永遠保留。"""
    import re

    try:
        r = fig.canvas.get_renderer()
    except Exception:
        return
    limit = right_frac * fig.bbox.width
    pad = lab.get_fontsize() * 0.22 * fig.dpi / 72.0 + 2.0

    def _over() -> bool:
        fig.canvas.draw()
        return lab.get_window_extent(r).x1 + pad > limit

    full = lab.get_text()
    head, _, px = full.rpartition(" ")
    pre, sep, name = head.rpartition("｜")
    pre = pre + sep
    short = _short_axis_name(name)
    if short != name:
        name = short
        lab.set_text(f"{pre}{name} {px}")
        if not _over():
            return
    floor = 11.0 if fig.get_figheight() > fig.get_figwidth() else 7.4
    while _over() and lab.get_fontsize() > floor + 0.05:
        lab.set_fontsize(max(floor, lab.get_fontsize() - 0.3))
    if not _over():
        return
    if _over() and "｜" in lab.get_text():
        kept = lab.get_text().rsplit(" ", 1)
        lab.set_text(lab.get_text().split("｜")[0] + (" " + kept[-1] if len(kept) == 2 else ""))
        while _over() and lab.get_fontsize() > floor + 0.05:
            lab.set_fontsize(max(floor, lab.get_fontsize() - 0.25))


def _dodge_text_clear(ax: Any, txt: Any, others: Sequence[Any], pad_px: float = 3.0, down: bool = False) -> None:
    """說明字（例：放大鏡「預期C」）壓到價位標時推過衝突標（預設往上、down 往下）；推出軸外就改貼到衝突標左側。"""
    try:
        r = ax.figure.canvas.get_renderer()
    except Exception:
        return
    def _pad(box):
        return box.expanded(1.0, 1.0).padded(pad_px)

    hits = [_pad(o.get_window_extent(r)) for o in others if o.get_text().strip()]
    tb = txt.get_window_extent(r)
    clash = [b for b in hits if b.overlaps(tb)]
    if not clash:
        return
    ax_box = ax.get_window_extent(r)
    trans = txt.get_transform()
    inv = trans.inverted()
    x, y = txt.get_position()
    origin_px = trans.transform((x, y))
    if down:
        shift = min(b.y0 for b in clash) - pad_px - tb.y1
        fits = tb.y0 + shift >= ax_box.y0
    else:
        shift = max(b.y1 for b in clash) + pad_px - tb.y0
        fits = tb.y1 + shift <= ax_box.y1
    if fits:
        new_y = float(inv.transform((origin_px[0], origin_px[1] + shift))[1])
        if _y_stays_on_price(txt, new_y):
            txt.set_y(new_y)
            return
    x_px = max(b.x1 for b in clash) + pad_px
    txt.set_position((float(inv.transform((x_px, origin_px[1]))[0]), y))
    txt.set_ha("left")


def _y_stays_on_price(txt: Any, new_y: float) -> bool:
    """有鎖價的標籤，Y 只能留在原價 0.5% 以內。"""
    locked = getattr(txt, "_wayne_price", None)
    if locked is None:
        return True
    try:
        px = float(locked)
    except (TypeError, ValueError):
        return True
    if px <= 0:
        return True
    return abs(float(new_y) - px) <= max(abs(px), 1.0) * 0.005


def _lock_price(txt: Any, price: float) -> None:
    try:
        txt._wayne_price = float(price)
    except (TypeError, ValueError):
        return


def _dodge_text_bars(ax: Any, txt: Any, bars: Sequence[Tuple[str, float, float, float, float]]) -> None:
    """說明字橫跨到的 K 棒高低區間若與字框重疊：先移到那幾根最高價之上，放不下改到最低價之下。"""
    if getattr(txt, "_wayne_price", None) is not None:
        return
    try:
        r = ax.figure.canvas.get_renderer()
        inv = ax.transData.inverted()
        tb = txt.get_window_extent(r)
        (x0, y0), (x1, y1) = inv.transform((tb.x0, tb.y0)), inv.transform((tb.x1, tb.y1))
    except Exception:
        return
    ks = [k for k in range(len(bars)) if x0 - 0.5 <= k <= x1 + 0.5]
    if not ks or not any(bars[k][3] <= y1 and bars[k][2] >= y0 for k in ks):
        return
    lo_ax, hi_ax = ax.get_ylim()
    h = y1 - y0
    pad = (hi_ax - lo_ax) * 0.045
    top = max(bars[k][2] for k in ks) + pad
    if top + h <= hi_ax:
        txt.set_va("bottom")
        txt.set_y(top)
        return
    bot = min(bars[k][3] for k in ks) - pad
    if bot - h >= lo_ax:
        txt.set_va("top")
        txt.set_y(bot)


_SAME_LEVEL_PCT = 0.003


def _seat_line_label(ax: Any, txt: Any, bars: Sequence[Tuple[str, float, float, float, float]],
                     others: Sequence[Any]) -> None:
    """水平線標籤（x 用軸座標）不蓋 K 棒、不壓其他標：從本側沿線往對側滑，每格試線上／線下；
    找不到全空的位置就取壓到最少的（壓到別的標比壓到 K 棒更不行）。"""
    try:
        r = ax.figure.canvas.get_renderer()
    except Exception:
        return
    inv = ax.transData.inverted()

    def _score() -> int:
        tb = txt.get_window_extent(r)
        (x0, y0), (x1, y1) = inv.transform((tb.x0, tb.y0)), inv.transform((tb.x1, tb.y1))
        k_hits = sum(1 for k in range(len(bars)) if x0 - 0.5 <= k <= x1 + 0.5 and bars[k][3] <= y1 and bars[k][2] >= y0)
        t_hits = sum(1 for o in others if o is not txt and o.get_text().strip() and o.get_window_extent(r).overlaps(tb))
        return t_hits * 100 + k_hits

    x0, va0 = txt.get_position()[0], txt.get_va()
    flip = {"bottom": "top", "top": "bottom"}
    steps = 19
    best: Optional[Tuple[int, float, str, str]] = None
    for i in range(steps):
        x = x0 + (1.0 - 2.0 * x0) * i / (steps - 1)
        ha = "right" if x > 0.5 else "left"
        for va in (va0, flip.get(va0, va0)):
            txt.set_x(x)
            txt.set_ha(ha)
            txt.set_va(va)
            s = _score()
            if s == 0:
                return
            if best is None or s < best[0]:
                best = (s, x, ha, va)
    if best is not None:
        txt.set_x(best[1])
        txt.set_ha(best[2])
        txt.set_va(best[3])


def _leg_role(label: str) -> str:
    """終點標籤決定該段是推動或修正：(1)(3)(5)／A／C／i iii v／a c e＝推動向，其餘＝修正向。"""
    import re

    lab = str(label)
    m = re.match(r"\((\d)\)", lab)
    if m:
        return "impulse" if m.group(1) in "135" else "corrective"
    tail = lab.split("(")[0].split("-")[-1].strip()
    if tail in ("A", "C", "a", "c", "e", "i", "iii", "v"):
        return "impulse"
    return "corrective"


def _mmdd(when: str) -> str:
    """浪點日期只留月／日。已是 MM/DD 就原樣，八碼日期取中間四碼。"""
    s = str(when or "").strip()
    if not s:
        return ""
    if len(s) >= 5 and s[2] == "/" and s[:2].isdigit() and s[3:5].isdigit():
        return s[:5]
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[4:6]}/{digits[6:8]}"
    return ""


def _major_text(label: str, price: float, when: str = "", kind: str = "") -> str:
    """轉折統一成 浪名頂/底/價位(MM/DD)。已帶頂或底的名稱不再加一次。"""
    lab = str(label).strip()
    mm = _mmdd(when)
    date = f"({mm})" if mm else ""
    px = fmt_px(price)
    if lab.startswith(("左腳", "中腳", "右腳", "左頭", "中頭", "右頭")):
        pole = "底" if "腳" in lab[:2] else "頂"
        base = lab[:-1] if lab.endswith(("頂", "底")) else lab
        return f"{base}{pole}/{px}{date}"
    micro = "-" in lab or lab.lower() in ("a", "b", "c", "i", "ii", "iii", "iv", "v") and lab != lab.upper()
    if lab.startswith("("):
        tag, _, rest = lab.partition(")")
        name = f"大{tag})"
        rest = rest.strip()
        if "頂" in rest and "底" not in rest:
            pole = "頂"
        elif "底" in rest or kind == "L":
            pole = "底"
        elif kind == "H":
            pole = "頂"
        else:
            pole = ""
        return f"{name}{pole}/{px}{date}"
    if micro:
        return f"{lab}/{px}{date}"
    if lab.endswith("頂") or lab.endswith("底"):
        return f"{lab}/{px}{date}"
    pole = "頂" if kind == "H" else "底" if kind == "L" else ""
    return f"{lab}{pole}/{px}{date}"


def _pivot_mark(text: str) -> str:
    """圖上浪點只留「名稱 價位」；日期與說明進下方卡片。"""
    raw = str(text or "").split("\n")[0].strip()
    hit = re.match(r"^(.*?)/([0-9]+(?:\.[0-9]+)?)(?:\(\d{1,2}/\d{1,2}\))?$", raw)
    if hit:
        name, px = hit.group(1).strip(), hit.group(2)
        return f"{name} {px}" if name else px
    return re.sub(r"\(\d{1,2}/\d{1,2}\)", "", raw).strip()


_MARK_STEPS = (0.0, -1.5, 1.5, -3.0, 3.0, -4.5, 4.5, -6.0, 6.0, -8.0, 8.0, -10.0, 10.0)
_KEEP_MARK = re.compile(r"(?:大|空)?\([0-5]\)|(?:^|[^A-Za-z0-9])[AB](?:頂|底)")


def _gap_close_around_marks(ax: Any, labs: Sequence[Any]) -> None:
    """收盤線在標籤框的橫向範圍讓路，標籤本身仍釘在真實價位。"""
    line = next((ln for ln in ax.lines if getattr(ln, "_wayne_close_line", False)), None)
    if line is None:
        return
    fig = ax.figure
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    try:
        y = float(line.get_ydata()[0])
    except (TypeError, ValueError, IndexError):
        return
    cy = float(ax.transData.transform((0.0, y))[1])
    x0, x1 = sorted(float(v) for v in ax.get_xlim())
    cuts = []
    inv = ax.transData.inverted()
    for lab in labs or []:
        if not lab.get_visible() or not str(lab.get_text() or "").strip():
            continue
        bb = lab.get_window_extent(rend)
        if not (bb.y0 - 1 < cy < bb.y1 + 1):
            continue
        left = float(inv.transform((bb.x0 - 3, cy))[0])
        right = float(inv.transform((bb.x1 + 3, cy))[0])
        cuts.append((min(left, right), max(left, right)))
    if not cuts:
        return
    xs = [x0]
    for left, right in sorted(cuts):
        xs.extend((left, float("nan"), right))
    xs.append(x1)
    line.set_data(xs, [y] * len(xs))
    line._wayne_close_line = True


def _lift_off_close(ax: Any, labs: Sequence[Any], closes: Sequence[float]) -> None:
    """標籤框若跨過收盤線，整顆挪到線的外側，價位字還在。"""
    levels = [float(v) for v in closes if v]
    if not labs or not levels:
        return
    fig = ax.figure
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    inv = ax.transData.inverted()
    for lab in labs:
        if not str(lab.get_text() or "").strip():
            continue
        for _ in range(3):
            bb = lab.get_window_extent(rend)
            hit = None
            for lv in levels:
                cpy = float(ax.transData.transform((0.0, lv))[1])
                if bb.y0 + 1 < cpy < bb.y1 - 1:
                    hit = cpy
                    break
            if hit is None:
                break
            ax_box = ax.get_window_extent(rend)
            above = hit + 8
            below = hit - 8
            if above + 4 <= ax_box.y1:
                lab.set_va("bottom")
                lab.set_y(float(inv.transform((0.0, above))[1]))
            else:
                lab.set_va("top")
                lab.set_y(float(inv.transform((0.0, below))[1]))
            fig.canvas.draw()
            rend = fig.canvas.get_renderer()


def _seat_pivot_marks(
    ax: Any,
    marks: Sequence[Tuple[float, float, str, str]],
    *,
    bars: Sequence[Tuple[float, float]],
    hard_ys: Sequence[float] = (),
    soft_ys: Sequence[float] = (),
    obstacles: Sequence[Any] = (),
    color: str = "#F8E7B0",
    edge: str = "#E7C98A",
    fontsize: float = 11,
) -> List[Any]:
    """浪點標錨在轉折價上（高點標在上、低點標在下），只准橫移。

    不准互壓、不准出軸、不准壓到 hard_ys（現價線）；soft_ys（防守／目標線）與 K 棒盡量避開。
    找不到乾淨位置的次要標直接不畫。marks 依重要度排序：(x, 價, H/L, 字)。
    """
    from chart_audit import seat_x_only

    labs: List[Any] = []
    foot_labs: List[Any] = []
    for x, y, kind, text in marks:
        if not text:
            continue
        up = kind == "H"
        left_foot = "左腳" in str(text)
        x_right = float(ax.get_xlim()[1])
        near_axis = float(x) > x_right * 0.72
        lo_y, hi_y = sorted(float(v) for v in ax.get_ylim())
        near_floor = (not up) and (float(y) - lo_y) < max(hi_y - lo_y, 1.0) * 0.08
        lab = ax.text(
            x, y, text, color=color, fontsize=fontsize, fontweight="bold",
            ha="right" if (left_foot or near_axis) else "center",
            va="bottom" if (up or near_floor) else "top", zorder=10, clip_on=False,
            bbox=dict(boxstyle="round,pad=0.18", facecolor="#121824", edgecolor=edge, lw=0.7, alpha=0.94),
        )
        _lock_price(lab, y)
        if "左腳" in str(text):
            foot_labs.append(lab)
        else:
            labs.append(lab)
    seated = seat_x_only(
        ax, foot_labs, bars=bars, hard_ys=hard_ys, soft_ys=soft_ys, obstacles=obstacles,
        steps=(0.0, -1.2, -2.4, -3.6),
    )
    struct, rest = [], []
    for lab in labs:
        raw = str(lab.get_text() or "")
        if raw.startswith("細") or _KEEP_MARK.search(raw):
            struct.append(lab)
        else:
            rest.append(lab)
    seated += seat_x_only(
        ax, struct, bars=bars, hard_ys=hard_ys, soft_ys=soft_ys,
        obstacles=list(obstacles) + seated, steps=_MARK_STEPS,
    )
    seated += seat_x_only(
        ax, rest, bars=bars, hard_ys=hard_ys, soft_ys=soft_ys,
        obstacles=list(obstacles) + seated, steps=_MARK_STEPS,
    )
    for lab in labs:
        if lab not in seated:
            lab.remove()
    return seated


def _key_pivots(pts: Sequence[Tuple[float, float, str, str]], price: float, limit: int = 5) -> List[Tuple[float, float, str, str]]:
    """主圖只留近端結構點：最後幾個轉折，加上離現價最遠的那個極值。最新的排最前面。"""
    rows = sorted(pts, key=lambda p: p[0])
    if len(rows) <= limit:
        return list(reversed(rows))
    keep = rows[-(limit - 1):]
    far = max(rows[:-(limit - 1)], key=lambda p: abs(float(p[1]) - float(price)))
    return list(reversed(keep)) + [far]


def _structure_mark_pts(
    pts: Sequence[Tuple[float, float, str, str]], price: float, limit: int = 16,
) -> List[Tuple[float, float, str, str]]:
    """空頭五浪與 A、B 全部留在圖上。沒有這串結構時才退回近端五顆。"""
    rows = list(pts)
    keep = [p for p in rows if _KEEP_MARK.search(str(p[3] or ""))]
    if len(keep) < 3:
        return _key_pivots(rows, price, min(limit, 5))
    rest = [p for p in rows if p not in keep]
    room = max(0, limit - len(keep))
    chosen = list(keep) + list(rest[-room:])
    return list(reversed(chosen))


def _label_token(text: str) -> str:
    head = str(text).split("/")[0]
    hit = re.search(r"\(([^)]+)\)", head)
    if hit:
        return hit.group(1)
    return head.replace("大", "").replace("頂", "").replace("底", "").strip()


def _label_price_date(text: str) -> Tuple[Optional[float], str]:
    hit = re.search(r"/([0-9]+(?:\.[0-9]+)?)", str(text))
    px = float(hit.group(1)) if hit else None
    day = re.search(r"\((\d{2}/\d{2})\)\s*$", str(text))
    return px, (day.group(1) if day else "")


def _label_rank(text: str) -> Tuple[int, int, int]:
    src = str(text)
    return (1 if src.startswith("大(") else 0, 1 if ("頂" in src or "底" in src) else 0, len(src))


def _collapse_pivot_pts(
    pts: Sequence[Tuple[float, float, str, str]],
) -> List[Tuple[float, float, str, str]]:
    """同一價位、同一日、同一浪號只留較完整的那顆標。"""
    kept: List[Tuple[float, float, str, str]] = []
    for x, y, kind, text in pts:
        px, day = _label_price_date(text)
        token = _label_token(text)
        hit = None
        for i, old in enumerate(kept):
            opx, oday = _label_price_date(old[3])
            same_px = px is not None and opx is not None and abs(px - opx) <= max(abs(px), 1.0) * 0.004
            same_tok = bool(token) and token == _label_token(old[3])
            same_day = (not day or not oday or day == oday)
            same_x = abs(float(x) - float(old[0])) <= 3
            if same_px and same_tok and same_day and (same_x or (day and oday)):
                hit = i
                break
        if hit is None:
            kept.append((x, y, kind, text))
        elif _label_rank(text) > _label_rank(kept[hit][3]):
            kept[hit] = (x, y, kind, text)
    return kept


def _place_leader_labels(
    pts: Sequence[Tuple[float, float, str, str]], span: float, n: int
) -> List[Tuple[float, float, float, float, str]]:
    """浪點細引線外拉：高點往上、低點往下。標籤不壓最右側那根 K。"""
    out: List[Tuple[float, float, float, float, str]] = []
    last_bar = float(n - 1)
    for k, (x, y, kind, text) in enumerate(pts):
        up = kind == "H"
        dy = span * (0.16 if up else -0.16)
        near_last = float(x) >= last_bar - 3
        if near_last:
            dx = -4.2
        elif k == len(pts) - 1:
            dx = 3.5
            dy = span * (0.12 if up else -0.13)
        elif k == 0:
            dx = -1.5
        else:
            dx = 0.0
        tx, ty = float(x) + dx, y + dy
        for _ in range(6):
            clash = any(abs(tx - ox) < 9.5 and abs(ty - oy) < span * 0.16 for _, _, ox, oy, _ in out)
            if not clash:
                break
            ty += span * (0.14 if up else -0.14)
        if tx >= last_bar - 1.3:
            tx = min(float(x) - 3.6, last_bar - 3.4)
        tx = min(max(tx, 1.5), last_bar + 1.5)
        out.append((float(x), y, tx, ty, text))
    return out


_INDUSTRY_TAG_MAX = 3
_INDUSTRY_TAG_SKIP = {"興櫃", "ETF"}


def industry_tags_for(sid: str, db_path: str) -> List[str]:
    """標題列產業標籤：與查股產業圖同一套細產業鏈；沒有才退官方產業別；都沒有回空。"""
    sid = str(sid or "").strip()
    if not sid or not db_path:
        return []
    tags: List[str] = []
    try:
        from industry_fine import display_tags, load_cached_fine_industry

        rec = load_cached_fine_industry(db_path, [sid], max_age_days=3650).get(sid) or {}
        tags = display_tags(list(rec.get("tags") or []), sid)
    except Exception:
        tags = []
    if not tags:
        try:
            from universe import card_industry_label

            lab = str(card_industry_label(sid, db_path) or "").strip()
            tags = [lab] if lab else []
        except Exception:
            tags = []
    out = [t for t in dict.fromkeys(str(x).strip() for x in tags) if t and t not in _INDUSTRY_TAG_SKIP]
    return out[-_INDUSTRY_TAG_MAX:]


def _paint_industry_tags(fig, tags: Sequence[str], *, left_x: float, right_x: float, y: float) -> List[Any]:
    """右上產業膠囊：靠右貼在免責字左側；放不下先縮字、再從最粗的那層刪，全放不下就不畫。"""
    tags = [str(t).strip() for t in tags if str(t).strip()][-_INDUSTRY_TAG_MAX:]
    if not tags or right_x <= left_x:
        return []
    r = fig.canvas.get_renderer()
    inv = fig.transFigure.inverted()

    def _x0(t) -> float:
        e = t.get_window_extent(r)
        pad = 0.32 * t.get_fontsize() * fig.dpi / 72
        return inv.transform((e.x0 - pad, e.y0))[0]

    for k in range(len(tags), 0, -1):
        pick = tags[-k:]
        for fs in (10.5, 9.5):
            made: List[Any] = []
            x = right_x
            for tag in reversed(pick):
                t = fig.text(
                    x, y, tag, ha="right", va="baseline", fontsize=fs, color="#F8FAFC", fontweight="bold",
                    bbox=dict(boxstyle="round,pad=0.32", fc="#0f172a", ec="#94a3b8", lw=0.7, alpha=0.75),
                    zorder=5,
                )
                made.append(t)
                x = _x0(t) - 0.006
            if _x0(made[-1]) >= left_x:
                return made
            for t in made:
                t.remove()
    return []


def _scenario_header_stock(stock_id: str, stock_name: str, db_path: str = "") -> dict:
    """表頭走真理層：市場｜官方產業｜細鏈 ★主題。沒有庫就不寫未分類。"""
    from industry_fine import resolve_unified_industry_identity

    ident = resolve_unified_industry_identity(str(db_path or ""), str(stock_id), quote_source="")
    theme = str(ident.get("primary_theme") or "").replace("★", "").strip()
    fine_chain = str(ident.get("fine_chain") or "").strip()
    stars = f"★{theme}" if theme and theme != fine_chain else ""
    fine = "｜".join(x for x in (fine_chain, stars) if x)
    return {
        "sid": stock_id,
        "name": stock_name,
        "market": str(ident.get("market_zh") or "").strip(),
        "chain": str(ident.get("official_industry") or "").strip(),
        "fine": fine,
        "theme": theme,
    }


def _scenario_market(stock_id: str, db_path: str = "") -> str:
    head = _scenario_header_stock(stock_id, "", db_path)
    return str(head.get("market") or "")


def _us_anchor_line(tags: Sequence[str], stock_id: str = "", db_path: str = "") -> str:
    """美股雙錨。有行情才寫漲跌幅；沒抓到就不編數字。快取帶交易日與 TTL。"""
    ck = str(stock_id or "")
    cache = getattr(_us_anchor_line, "_cache", {})
    today = datetime.now(_TZ).strftime("%Y%m%d")
    if ck and ck in cache:
        day, ts, line = cache[ck]
        if day == today and time.monotonic() - float(ts) < 6 * 3600:
            return line
        cache.pop(ck, None)
    try:
        import yaml
    except Exception:
        return "美股雙錨未載入"
    path = os.path.join(os.path.dirname(__file__), "config", "us_sector_anchors.yaml")
    try:
        with open(path, encoding="utf-8") as f:
            doc = yaml.safe_load(f) or {}
    except Exception:
        return "美股雙錨未載入"
    groups = (doc.get("groups") or {})
    names = [str(t) for t in tags if str(t).strip()]
    theme = ""
    if stock_id and db_path:
        try:
            from industry_fine import resolve_unified_industry_identity

            ident = resolve_unified_industry_identity(str(db_path), str(stock_id), quote_source="")
            theme = str(ident.get("primary_theme") or "").replace("★", "").strip()
        except Exception:
            theme = ""
    if theme:
        names.append(theme)
    if stock_id:
        try:
            from universe import card_industry_label

            lab = str(card_industry_label(stock_id, str(db_path or "")) or "").strip()
            if lab:
                names.append(lab)
            from industry_fine import extra_tags_for

            names.extend(str(t) for t in extra_tags_for(stock_id))
        except Exception:
            pass
    blob = " ".join(names)
    # 不准沒對上就落回 AI半導體。官方產業名先對到設定檔的族。
    aliases = (
        ("航空", ("航空",)),
        ("ASIC", ("ASIC", "矽智財")),
        ("散熱", ("散熱", "熱導")),
        ("重電", ("重電",)),
        ("被動元件", ("被動", "電容", "電阻")),
        ("光學", ("光學", "光纖", "鏡頭")),
        ("光通訊", ("光通訊", "光通")),
        ("IC設計", ("IC設計", "積體電路")),
        ("設備", ("半導體設備",)),
        ("金控", ("金控", "金融保險")),
        ("品牌電腦", ("品牌電腦", "筆電品牌")),
        ("機器人", ("機器人",)),
        ("PCB", ("PCB", "印刷電路板")),
        ("檢測驗證", ("檢測驗證", "檢測")),
        ("電源", ("電源", "電源供應")),
        ("電池", ("電池", "電池模組")),
        ("功率半導體", ("功率半導體", "二極體")),
        ("太陽能", ("太陽能",)),
        ("汽車", ("汽車",)),
        ("電信", ("電信",)),
        ("塑化", ("塑膠", "塑化", "化學")),
        ("記憶體", ("記憶體", "記憶")),
        ("AI半導體", ("AI半導體", "AI晶片", "半導體")),
        ("鋼鐵", ("鋼鐵",)),
        ("航運", ("航運", "貨櫃", "散裝")),
    )
    key = theme if theme and theme in groups else ""
    star_names = [n.lstrip("★").strip() for n in names if str(n).startswith("★")]
    for name, words in aliases:
        if name in groups and any(s == w or s.startswith(w) for s in star_names for w in words):
            key = name
            break
    if not key:
        for name, words in aliases:
            if name in groups and any(w in blob for w in words):
                key = name
                break
    if not key:
        return "美股雙錨未設定"
    spec = groups.get(key) or {}
    symbols = list(spec.get("primary") or []) + list(spec.get("verify") or [])
    if not symbols:
        return "美股雙錨未設定"
    bits = []
    try:
        import requests

        for sym in symbols[:3]:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&range=5d"
            resp = requests.get(url, timeout=6, headers={"User-Agent": "Mozilla/5.0"})
            result = ((resp.json() or {}).get("chart") or {}).get("result") or []
            closes = (((result[0].get("indicators") or {}).get("quote") or [{}])[0].get("close") or []) if result else []
            closes = [c for c in closes if c]
            if len(closes) >= 2 and closes[-2]:
                pct = (closes[-1] - closes[-2]) / closes[-2] * 100
                bits.append(f"{sym} {pct:+.1f}%")
            elif closes:
                bits.append(sym)
    except Exception:
        bits = list(symbols[:3])
    if not bits:
        bits = list(symbols[:3])
    line = f"{key} " + " / ".join(bits)
    if ck:
        cache[ck] = (today, time.monotonic(), line)
        _us_anchor_line._cache = cache
    return line


def _main_force_sentence(res: Any) -> str:
    """主力心態整句。直式卡與橫式診斷共用，不拆成兩套說法。"""
    face = getattr(res, "face", None) or {}
    mf = getattr(res, "main_force", None)
    if mf is None:
        return ""
    asof = str(getattr(res, "main_force_asof", "") or "")
    body = f"{mf.tag}｜{mf.detail}"
    if "漲停" in str(face.get("limit") or "") and "跌停" in str(getattr(mf, "tag", "")):
        body = str(face.get("limit") or body)
        asof = ""
    if asof:
        body = f"{asof}：{body}"
    session = face.get("session_ohlc") if face.get("is_live") else None
    if isinstance(session, dict) and session.get("close"):
        ratio = ""
        try:
            vol_now = float(session.get("volume") or 0)
            vol_prev = float(session.get("prev_volume") or 0)
            if vol_now > 0 and vol_prev > 0:
                ratio = f" 預估量比{vol_now / vol_prev:.2f}"
        except (TypeError, ValueError, ZeroDivisionError):
            ratio = ""
        body = (
            f"盤中開{fmt_px(session.get('open'))} 高{fmt_px(session.get('high'))}"
            f" 低{fmt_px(session.get('low'))} 現價{fmt_px(session.get('close'))}{ratio}"
            f"；前日收盤背景：{body}"
        )
    return f"主力心態與量價裸K：{body}"


def _face_lines(res: Any, limit_note: str, anchor_line: str) -> List[str]:
    face = getattr(res, "face", None) or {}
    w4 = getattr(res, "wave4_state", None)
    degree = str(face.get("degree") or res.title_badge or "位階未定")
    scripts = list(face.get("scripts") or [])
    if scripts and len(scripts[0]) >= 3:
        script = f"{scripts[0][0]} {scripts[0][2]}"
    elif scripts:
        script = str(scripts[0][1])
    else:
        script = "劇本未定"
    if face.get("filters"):
        script = script + "｜" + "、".join(face["filters"][:2])
    guard = ""
    route = " ".join(str(x) for x in (getattr(res, "stage_lines", None) or [])[:4])
    layer1 = "第1層" in route or "第 1 層" in route
    if res.invalidation_price:
        guard = f"失效 {fmt_px(res.invalidation_price)}"
    elif not layer1:
        trail = getattr(getattr(res, "plan", None), "trail_stop", None)
        guard = f"失效 {fmt_px(trail)}" if trail else "失效待收盤"
    if w4 is not None and layer1:
        guard = f"{w4.label} {guard}".strip()
    mf0 = getattr(res, "main_force", None)
    if limit_note:
        vol = limit_note
    elif mf0 is not None and str(getattr(mf0, "bias", "")) == "bearish_warn":
        vol = f"{mf0.tag}｜{mf0.detail}"
    else:
        vol = mf0.tag if mf0 is not None else "量價未判"
    decision = str(res.title_badge or "觀察")
    if "非買訊" not in decision:
        decision = decision + "・非買訊"
    if face.get("watch"):
        decision = f"{face['watch']}｜{decision}"
    mf_line = _main_force_sentence(res)
    anchor = str(getattr(res, "anchor_note", "") or "") or "未過起點三階段，不定 (0)"
    is_impulse = str(getattr(res, "mode", "")) in ("IMPULSE_BULL", "IMPULSE_BEAR")
    alt = str(getattr(res, "alternation_note", "") or "")
    if not alt:
        alt = "推動浪才看交替" if is_impulse else "非推動浪，交替從略"
    lines = [f"• 起點定錨：{anchor}", f"• 交替原則：{alt}"]
    w4s = getattr(res, "wave4_state", None)
    if w4s is not None and str(getattr(w4s, "label", "") or "") and "不適用" not in str(getattr(w4s, "label", "")):
        lines.append(f"• 第4浪狀態：{w4s.label}｜{getattr(w4s, 'note', '') or ''}".rstrip("｜"))
    if mf_line:
        lines.append(f"• {mf_line}")
    tape = str(getattr(res, "tape_note", "") or "").replace("量價：量價", "量價")
    if tape.startswith("量價："):
        tape = tape[3:]
    if tape.startswith("量價"):
        tape = tape[2:].lstrip("：")
    if tape:
        lines.append(f"• 量價：{tape}")
    vm_face = getattr(res, "scenario_view", None)
    if vm_face is not None:
        extra_bits = [
            ("細微波", getattr(vm_face, "structure_code", "")),
            ("中途", getattr(vm_face, "midway_plan", "")),
            ("小波進度", getattr(vm_face, "subwave_progress", "")),
            ("延伸停利", "未進延伸浪" if not getattr(vm_face, "trailing_stop", 0) else fmt_px(vm_face.trailing_stop)),
            ("空頭末段", getattr(vm_face, "bear_note", "")),
            ("共振", f"{getattr(vm_face, 'mtf_resonance', '')} R/R {getattr(vm_face, 'rr_ratio', 0)}"),
            ("C波", getattr(vm_face, "c_wave_note", "")),
            ("階梯", getattr(vm_face, "ladder", "")),
        ]
        for title, body in extra_bits:
            text = str(body or "").strip()
            if text:
                lines.append(f"• {title}：{text}")
    us = str(anchor_line or "")
    if us and "未設定" not in us and "未載入" not in us:
        lines.append(f"• 美股連動：{us}")
    pat = getattr(res, "pattern", None)
    if pat:
        base, over = pat
        struct = base.label + (f"｜{over.label}" if over is not None else "")
    else:
        struct = str(degree or script or "結構觀察")
    lines.append(f"• 結構波型：{struct}")
    live_k = str(face.get("live_k") or "")
    if live_k:
        lines.append(live_k)
    dual_track = str(face.get("dual_track") or "")
    if dual_track:
        lines.append(dual_track)
    out: List[str] = []
    for ln in lines:
        wrapped = _wrap_cjk(ln, 28)
        out.extend(wrapped or [ln])
    return out


def _merge_same_price(levels: Sequence[Tuple[float, str, str]]) -> List[Tuple[float, str, str]]:
    """同一價只留一顆籤。轉折與防守同價時合成「B底／防守 1960.0」。"""
    groups: List[List[Any]] = []
    for y, text, col in levels:
        key = fmt_px(float(y))
        hit = next((g for g in groups if fmt_px(float(g[0])) == key), None)
        if hit is None:
            groups.append([float(y), [str(text)], col])
            continue
        if "防守" in str(text):
            hit[2] = col
        hit[1].append(str(text))
    out: List[Tuple[float, str, str]] = []
    for y, texts, col in groups:
        names: List[str] = []
        for raw in texts:
            name = re.sub(r"\s*[0-9]+(?:\.[0-9]+)?\s*$", "", str(raw)).strip()
            if "右腳" in name:
                name = "右腳底"
            elif "左腳" in name:
                name = "左腳底"
            if name and name not in names:
                names.append(name)
        if any(name == "防守" for name in names):
            names = [name for name in names if "腳" not in name]
        out.append((float(y), f"{'／'.join(names)} {fmt_px(float(y))}".strip(), col))
    return out


def _hide_prices_printed_twice(fig: Any) -> None:
    """右槽已印的價，主圖內不再印第二次。"""
    for ax in fig.axes:
        if getattr(ax, "_wayne_role", "") != "main":
            continue
        slot = set()
        for text in ax.texts:
            if not text.get_visible():
                continue
            if type(text.get_transform()).__name__ != "BlendedGenericTransform":
                continue
            hit = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*$", str(text.get_text() or ""))
            if hit:
                slot.add(hit.group(1))
        for text in ax.texts:
            if not text.get_visible() or text.get_transform() != ax.transData:
                continue
            raw = str(text.get_text() or "")
            hit = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*$", raw)
            if hit and re.search(r"B底", raw) and hit.group(1) in slot:
                text.set_visible(False)
                continue
            if _KEEP_MARK.search(raw) or raw.startswith("細") or raw.startswith("轉 "):
                continue
            if hit and hit.group(1) in slot:
                text.set_visible(False)


def _queue_span(ax, yy: float, text: str, color: str, lo: float, hi: float) -> None:
    bag = getattr(ax, "_wayne_span_tags", None)
    if bag is None:
        bag = []
        ax._wayne_span_tags = bag
    bag.append((float(yy), str(text), str(color), float(min(lo, hi)), float(max(lo, hi))))


def _flush_span_tags(ax) -> None:
    """色帶跟最終座標重疊不到一截就不掛標，避免價軸外還浮著爆量區。"""
    y0, y1 = ax.get_ylim()
    lo_y, hi_y = (y0, y1) if y0 <= y1 else (y1, y0)
    span = max(hi_y - lo_y, 1e-6)
    for yy, text, color, lo, hi in list(getattr(ax, "_wayne_span_tags", []) or []):
        overlap = max(0.0, min(hi, hi_y) - max(lo, lo_y))
        if overlap < span * 0.04:
            continue
        _tag_span(ax, yy, text, color)


def _tag_span(ax, y: float, text: str, color: str) -> None:
    """色帶必須帶短標，放進右側槽，不准留沒有名字的色塊。"""
    try:
        yy = float(y)
    except (TypeError, ValueError):
        return
    if yy != yy:
        return
    y0, y1 = ax.get_ylim()
    lo_y, hi_y = (y0, y1) if y0 <= y1 else (y1, y0)
    if yy < lo_y or yy > hi_y:
        return
    portrait = ax.figure.get_figheight() > ax.figure.get_figwidth()
    if any(t.get_visible() and str(t.get_text() or "") == text for t in ax.texts):
        return
    ax.text(
        0.03 if portrait else 1.02,
        yy, text, transform=ax.get_yaxis_transform(), color=color,
        fontsize=11 if portrait else 8,
        fontweight="bold", va="center", ha="left", clip_on=True, zorder=8,
        bbox=dict(boxstyle="square,pad=0.12", facecolor="#0b0e14", edgecolor="none", alpha=1.0),
    )


def _paint_gate2_bands(ax, res: Any, crop: int, n: int) -> None:
    face = getattr(res, "face", None) or {}
    if res.vol_zone and len(res.vol_zone) >= 3:
        lo, hi = float(res.vol_zone[1]), float(res.vol_zone[2])
        ax.axhspan(min(lo, hi), max(lo, hi), color="#A78BFA", alpha=0.055, zorder=1)
        from elliott_wave_engine import fmt_px as _zone_px

        _queue_span(
            ax, (lo + hi) / 2.0,
            f"爆量區 {_zone_px(min(lo, hi))}～{_zone_px(max(lo, hi))}",
            "#C4B5FD", min(lo, hi), max(lo, hi),
        )
    soft = face.get("soft")
    if soft:
        ax.axhspan(min(soft), max(soft), color="#FDE047", alpha=0.055, zorder=1)
        mid = sum(soft) / max(len(soft), 1)
        _queue_span(ax, mid, "前壓區", "#FDE047", min(soft), max(soft))
    from elliott_wave_engine import WAVE_COLORS

    active = getattr(res, "active", None)
    legs = [active] if active is not None else []
    for leg in legs:
        subs = list(getattr(leg, "sub_waves", None) or [])
        folded = []
        for lab, piv in subs:
            if folded and int(getattr(piv, "idx", -1)) == int(getattr(folded[-1][1], "idx", -2)):
                keep = folded[-1]
                if abs(float(piv.price) - float(keep[1].price)) <= 1e-9:
                    continue
                start_px = float(getattr(getattr(leg, "start_piv", None), "price", 0) or 0)
                if abs(float(piv.price) - start_px) >= abs(float(keep[1].price) - start_px):
                    folded[-1] = (lab, piv)
                continue
            folded.append((lab, piv))
        subs = folded
        if len(subs) < 2:
            continue
        seq = [leg.start_piv] + [p for _lab, p in subs]
        labs = [""] + [str(lab) for lab, _p in subs]
        for i in range(len(seq) - 1):
            a, b = seq[i], seq[i + 1]
            tail = labs[i + 1].split("-")[-1].lower()
            impulse = tail in ("i", "iii", "v", "a", "c")
            col = WAVE_COLORS["sub_impulse" if impulse else "sub_corrective"][0]
            x0, x1 = float(a.idx) - crop, float(b.idx) - crop
            if x1 < 0 or x0 > n:
                continue
            ax.plot([x0, x1], [a.price, b.price], color=col, lw=1.35, ls="--", alpha=0.92, zorder=5)


def _diag_segments(line: str) -> List[Tuple[str, str, bool]]:
    phrases = ("測底已撤", "跌停", "一字跌停", "空方主導", "長上影", "深回破防線", "盤中跌破")
    pref, rest = "", line
    matched = re.match(r"^(•\s*[^：:]{1,16}[：:])", line)
    if matched:
        pref, rest = matched.group(1), line[matched.end():]
    elif line.startswith("主力心態與量價裸K"):
        pref, rest = "主力心態與量價裸K", line[len("主力心態與量價裸K"):]
    segs: List[Tuple[str, str, bool]] = []
    if pref:
        segs.append((pref, "#93C5FD", True))
    i = 0
    while i < len(rest):
        hit = next((p for p in phrases if rest.startswith(p, i)), "")
        if hit:
            segs.append((hit, "#FF5C6C", True))
            i += len(hit)
            continue
        nxt = len(rest)
        for phrase in phrases:
            found = rest.find(phrase, i)
            if found >= 0:
                nxt = min(nxt, found)
        if nxt > i:
            segs.append((rest[i:nxt], "#F1F5F9", False))
        i = nxt if nxt > i else i + 1
    return segs


def _paint_diag_box(ax, lines: Sequence[str], x: float, y: float, *, top: bool) -> None:
    """左上診斷：前綴銀藍、正文象牙、警示亮紅。完整主力句另留一筆給盤中對質。"""
    from matplotlib.offsetbox import AnnotationBbox, HPacker, TextArea, VPacker
    from ui_theme import cjk_font

    rows = []
    for line in lines:
        areas = []
        fs = 8.2
        for text, col, bold in _diag_segments(line) or [("", "#F1F5F9", False)]:
            fp = cjk_font(bold)
            fp.set_size(fs)
            areas.append(TextArea(text or " ", textprops=dict(color=col, fontproperties=fp)))
        rows.append(HPacker(children=areas, align="baseline", pad=0, sep=0))
    pack = VPacker(children=rows, align="left", pad=2, sep=1)
    ax.add_artist(AnnotationBbox(
        pack, (x, y), xycoords=ax.transData, frameon=True,
        box_alignment=(0, 1 if top else 0),
        bboxprops=dict(boxstyle="round,pad=0.28", facecolor="#121824", edgecolor="#273246", linewidth=0.6, alpha=0.72),
        pad=0.25, zorder=12,
    ))
    raw = ""
    for i, line in enumerate(lines):
        if "主力心態與量價裸K" not in line:
            continue
        bits = [line]
        for nxt in lines[i + 1:]:
            if re.match(r"^•\s*", nxt):
                break
            bits.append(nxt)
        raw = "".join(bits)
        break
    if raw:
        ax.text(x, y, raw, alpha=0, fontsize=1, ha="left", va="top" if top else "bottom", zorder=1)


def _y_locked(text: Any) -> bool:
    """有價位的標（鎖價或現價線）Y 釘死，只准橫移。"""
    return getattr(text, "_wayne_price", None) is not None or getattr(text, "_wayne_lock_y", None) is not None


def _assert_canvas(fig, res: Any) -> None:
    """savefig 前掃真實畫布。失敗丟 ChartAuditError。"""
    from chart_audit import ChartAuditError, _is_bearish, assert_painted_canvas

    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    for ax in fig.axes:
        if getattr(ax, "_wayne_inset", False):
            continue
        wave_labs = [t for t in ax.texts if "大(" in t.get_text() or "大浪" in t.get_text()]
        arrow_labs = [t for t in ax.texts if "主劇本" in t.get_text() or "備用" in t.get_text()]
        if wave_labs and arrow_labs:
            _dodge_scenario_labels(fig, ax, arrow_labs, wave_labs, pad_px=18)
    for ax in fig.axes:
        if not getattr(ax, "_wayne_inset", False):
            continue
        labels = [t for t in ax.texts if str(t.get_text()).strip()]
        for _ in range(6):
            for i, t in enumerate(labels):
                if _y_locked(t):
                    continue
                _dodge_text_clear(ax, t, labels[:i] + labels[i + 1 :], pad_px=10, down=t.get_va() == "top")
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    for ax in fig.axes:
        if not getattr(ax, "_wayne_inset", False):
            continue
        bars = list(getattr(ax, "_wayne_bars", None) or [])
        labels = [t for t in ax.texts if str(t.get_text()).strip()]
        free = [t for t in labels if not _y_locked(t)]
        for t in free:
            _dodge_text_bars(ax, t, bars)
        for _ in range(6):
            for t in free:
                _dodge_text_clear(ax, t, [o for o in labels if o is not t], pad_px=8, down=t.get_va() == "top")
        _clamp_inset_texts(ax, labels)
    if fig.get_figheight() > fig.get_figwidth():
        from chart_audit import dodge_axis_and_inset_text

        dodge_axis_and_inset_text(fig)
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    inset_texts: List[str] = []
    inset_boxes: List[Tuple[float, float, float, float]] = []
    bar_boxes: List[Tuple[float, float, float, float]] = []
    other: List[str] = [t.get_text() for t in fig.texts]
    for ax in fig.axes:
        for t in ax.texts:
            if not t.get_visible() or not str(t.get_text()).strip():
                continue
            if getattr(ax, "_wayne_inset", False):
                bb = t.get_window_extent(renderer)
                inset_texts.append(t.get_text())
                inset_boxes.append((bb.x0, bb.y0, bb.x1, bb.y1))
            else:
                other.append(t.get_text())
        if getattr(ax, "_wayne_inset", False):
            for patch in ax.patches:
                if not isinstance(patch, Rectangle):
                    continue
                bb = patch.get_window_extent(renderer)
                if bb.x1 - bb.x0 > 20:
                    continue
                bar_boxes.append((bb.x0, bb.y0, bb.x1, bb.y1))
    face = getattr(res, "face", None) or {}
    meta = face.get("audit") or {}
    levels: List[float] = []
    for raw in (
        face.get("live_px"), meta.get("price"), meta.get("high"), meta.get("low"),
        meta.get("defense"), meta.get("invalidation"), meta.get("downside_target"),
        meta.get("broken_defense"), meta.get("next_defense"), meta.get("false_level"), meta.get("t1_close"),
        getattr(res, "invalidation_price", None),
        getattr(getattr(res, "plan", None), "trail_stop", None),
        getattr(getattr(res, "dual_scenario", None), "pivot_price", None),
        getattr(res, "vol_support_price", None),
    ):
        try:
            fv = float(raw or 0)
        except (TypeError, ValueError):
            fv = 0.0
        if fv:
            levels.append(fv)
    for raw in list((getattr(res, "fib_levels", None) or {}).values()) + list((getattr(res, "targets", None) or {}).values()):
        try:
            fv = float(raw or 0)
        except (TypeError, ValueError):
            continue
        if fv:
            levels.append(fv)
    cp = getattr(res, "chart_pattern", None)
    if cp is not None:
        try:
            neck = float(getattr(cp, "neck", 0) or 0)
        except (TypeError, ValueError):
            neck = 0.0
        if neck:
            levels.append(neck)
        for _i, y, _lab in getattr(cp, "points", None) or []:
            try:
                levels.append(float(y))
            except (TypeError, ValueError):
                pass
    for _lab, piv in getattr(res, "major_pivots", None) or []:
        try:
            levels.append(float(piv.price))
        except (TypeError, ValueError):
            pass
    active = getattr(res, "active", None)
    if active is not None:
        for piv in [getattr(active, "start_piv", None)]:
            try:
                levels.append(float(getattr(piv, "price", 0) or 0))
            except (TypeError, ValueError):
                pass
        for _lab, piv in getattr(active, "sub_waves", None) or []:
            try:
                levels.append(float(getattr(piv, "price", 0) or 0))
            except (TypeError, ValueError):
                pass
    dual = getattr(res, "dual_scenario", None)
    primary = list(getattr(getattr(dual, "primary", None), "target_prices", None) or [])
    alt = list(getattr(getattr(dual, "alternate", None), "target_prices", None) or [])
    for raw in primary + alt:
        try:
            levels.append(float(raw))
        except (TypeError, ValueError):
            pass
    box_top = 0.0
    for key, val in (getattr(res, "fib_levels", None) or {}).items():
        try:
            levels.append(float(val))
            if "箱頂" in str(key):
                box_top = float(val)
        except (TypeError, ValueError):
            pass
    frozen = "盤後定格" in "\n".join(other + inset_texts)
    inset_right_px = 0.0
    ytick_boxes: List[Tuple[float, float, float, float]] = []
    fig_x1 = 0.0
    try:
        rend = fig.canvas.get_renderer()
        fig_x1 = fig.bbox.x1
        for ax in fig.axes:
            if not getattr(ax, "_wayne_inset", False):
                continue
            inset_right_px = ax.get_window_extent(rend).x1
            for tick in ax.get_yticklabels():
                if not tick.get_visible() or not str(tick.get_text()).strip():
                    continue
                bb = tick.get_window_extent(rend)
                ytick_boxes.append((bb.x0, bb.y0, bb.x1, bb.y1))
    except Exception:
        inset_right_px = 0.0
    badge_now = ()
    try:
        from chart_audit import painted_badge as _painted_badge

        badge_now = _painted_badge(res) or ()
    except Exception:
        badge_now = ()
    audit_primary = primary
    if not audit_primary and any(getattr(ax, "_wayne_future", "") for ax in fig.axes):
        audit_primary = [1.0]
    bad = assert_painted_canvas(
        inset_texts + other,
        inset_boxes,
        levels=levels,
        frozen=frozen,
        layer=int(meta.get("layer") or 0),
        limit_locked=bool(face.get("limit_lock")),
        primary_targets=audit_primary,
        box_top=box_top,
        bar_boxes=bar_boxes,
        inset_n=len(inset_texts),
        inset_right_px=inset_right_px,
        require_live_chip=any(
            bool(getattr(ax, "_wayne_bars", None))
            for ax in fig.axes
            if getattr(ax, "_wayne_inset", False)
        ),
        ytick_boxes=ytick_boxes,
        fig_x1=fig_x1,
        badge_title=str(badge_now[0]) if badge_now else "",
        badge_bg=_badge_contrast(
            str(badge_now[2]) if len(badge_now) >= 4 else "#121824",
            str(badge_now[3]) if len(badge_now) >= 4 else "#F8FAFC",
        )[0],
        badge_fg=_badge_contrast(
            str(badge_now[2]) if len(badge_now) >= 4 else "#121824",
            str(badge_now[3]) if len(badge_now) >= 4 else "#F8FAFC",
        )[1],
        bearish=_is_bearish(res),
        price=float((((getattr(res, "face", None) or {}).get("audit") or {}).get("price") or 0) or 0),
    )
    if fig.get_figheight() > fig.get_figwidth():
        from chart_audit import (
            assert_axis_ticks_apart,
            assert_break_below_defense,
            assert_card_side,
            assert_date_ticks,
            assert_portrait_dates_clear,
            assert_portrait_card_lines,
            assert_defense_label_box,
            assert_header_face,
            assert_header_move,
            assert_main_marks_clear,
            assert_no_bare_inset_prices,
            assert_no_future_dates,
            assert_one_defense_text,
            assert_reward_risk,
            assert_phone_layout,
            assert_portrait_stack,
            assert_price_labels_match_lines,
            defense_price,
            dodge_axis_and_inset_text,
            empty_shell_hits,
        )

        _hide_prices_printed_twice(fig)
        bad.extend(assert_phone_layout(fig))
        bad.extend(assert_portrait_stack(fig))
        bad.extend(dodge_axis_and_inset_text(fig))
        bad.extend(assert_price_labels_match_lines(fig))
        bad.extend(assert_no_future_dates(fig, str(getattr(fig, "_wayne_asof", "") or "")))
        bad.extend(assert_header_face(fig))
        bad.extend(assert_header_move(fig))
        bad.extend(assert_reward_risk(fig))
        bad.extend(assert_break_below_defense(fig))
        bad.extend(assert_no_bare_inset_prices(fig))
        bad.extend(assert_defense_label_box(fig))
        bad.extend(assert_date_ticks(fig))
        bad.extend(assert_portrait_dates_clear(fig))
        bad.extend(assert_portrait_card_lines(fig, res))
        bad.extend(assert_axis_ticks_apart(fig))
        bad.extend(assert_card_side(fig, res))
        bad.extend(assert_main_marks_clear(fig))
        canvas_text = "\n".join(inset_texts + other)
        bad.extend(empty_shell_hits(canvas_text))
        bad.extend(assert_one_defense_text(canvas_text, defense_price(res)))
    if bad:
        raise ChartAuditError(bad)


def _tf_word(sub_tf: str) -> str:
    tf = str(sub_tf or "")
    if tf == "30m":
        return "30分K"
    if tf == "60m":
        return "60分K"
    return "分K"


def _dedupe_same_pivot(majors: Sequence[Tuple[Any, Any]]) -> List[Tuple[Any, Any]]:
    """同一轉折只留一顆標。已是「大(n)」的名稱優先。"""
    kept: List[Tuple[Any, Any]] = []
    for lab, piv in majors:
        px = float(getattr(piv, "price", 0) or 0)
        ix = int(getattr(piv, "idx", 0) or 0)
        hit = None
        for i, (ol, op) in enumerate(kept):
            opx = float(getattr(op, "price", 0) or 0)
            oix = int(getattr(op, "idx", 0) or 0)
            if abs(ix - oix) <= 2 and abs(px - opx) <= max(abs(px), 1.0) * 0.004:
                hit = i
                break
        if hit is None:
            kept.append((lab, piv))
            continue
        old = str(kept[hit][0])
        if str(lab).startswith("大(") and not old.startswith("大("):
            kept[hit] = (lab, piv)
    return kept


def _sync_wave4_if_broke_prior_high(res: Any, df) -> None:
    """過前高且收在上方才算站穩；衝高殺回改印假突破，不准跟主圖矛盾。"""
    if df is None or getattr(df, "empty", True):
        return
    p3 = 0.0
    for lab, piv in getattr(res, "major_pivots", None) or []:
        if str(lab).startswith("(3)") or str(lab).startswith("大(3)"):
            p3 = max(p3, float(getattr(piv, "price", 0) or 0))
    if p3 <= 0:
        return
    try:
        hi = float(df["high"].iloc[-1])
        close = float(df["close"].iloc[-1])
    except (TypeError, ValueError, IndexError, KeyError):
        return
    if hi <= p3 * 1.001:
        return
    held = close > p3 * 1.001
    if held:
        note = f"已過前高 (3) {fmt_px(p3)}，觀察第 5 浪確認／回測支撐"
        label = "已過前高"
    else:
        note = f"盤中衝高 {fmt_px(hi)} 假突破前高 {fmt_px(p3)} 遇壓拉回，觀察回測支撐"
        label = "假突破"
    w4 = getattr(res, "wave4_state", None)
    if w4 is not None:
        w4.label = label
        w4.note = note
    report = str(getattr(res, "detailed_report_text", "") or "")
    if "第4浪狀態：" in report:
        res.detailed_report_text = re.sub(
            r"第4浪狀態：[^\n]*",
            f"第4浪狀態：{label}｜{note}",
            report,
            count=1,
        )
    lines = []
    for ln in list(getattr(res, "stage_lines", None) or []):
        if str(ln).startswith("第4浪狀態"):
            lines.append(f"第4浪狀態：{label}｜{note}")
        else:
            lines.append(ln)
    res.stage_lines = lines


def render_scenario_layout(
    df,
    res: Any,
    *,
    stock_id: str,
    stock_name: str,
    out_path: str,
    sub_bars: Optional[Sequence[Dict[str, Any]]] = None,
    sub_tf: str = "1D",
    is_live: bool = False,
    want_tf: str = "",
    intraday: Optional[Dict[str, Any]] = None,
    notice: str = "",
    industry_tags: Sequence[str] = (),
    db_path: str = "",
) -> str:
    """日K主圖（動態裁切）＋右欄價位＋右下細微波放大鏡（自適應週期）。

    intraday（模式 A／B）：副標、右軸「盤中現價」、▲越過／▼已破短標、放大鏡週期與右欄盯盤列改用盤中視圖；
    結構線段全來自 T-1 的 res，只有末根進行中 K 棒與預期路徑跟著現價。

    浪點／防守／目標全取 `elliott_wave_engine` 結果；不畫推演用的未來細浪號。
    """
    from elliott_wave_engine import (
        FOOTER,
        WAVE_COLORS,
        _draw_dual_paths,
        _draw_elliott_channel,
        _ensure_cjk_font,
        _normalize_ohlcv,
    )

    _ensure_cjk_font()
    df = _normalize_ohlcv(df)
    if isinstance(getattr(res, "face", None), dict):
        res.face["is_live"] = bool(is_live)
        if is_live and len(df):
            prev_vol = float(df["volume"].iloc[-2] or 0) if len(df) > 1 else 0.0
            res.face["session_ohlc"] = {
                "open": float(df["open"].iloc[-1]),
                "high": float(df["high"].iloc[-1]),
                "low": float(df["low"].iloc[-1]),
                "close": float(df["close"].iloc[-1]),
                "volume": float(df["volume"].iloc[-1] or 0),
                "prev_volume": prev_vol,
            }
    _sync_wave4_if_broke_prior_high(res, df)
    if not out_path or len(df) < 5:
        return ""
    if isinstance(getattr(res, "face", None), dict):
        try:
            from chart_audit import append_huang_notes

            append_huang_notes(res, df, getattr(res, "_live_audit", None))
        except Exception:
            logger.debug("量價濾網補註略過", exc_info=True)
        dual = getattr(res, "dual_scenario", None)
        prim = getattr(dual, "primary", None) if dual is not None else None
        layer = int(((res.face or {}).get("audit") or {}).get("layer") or 0)
        inv = float(getattr(res, "invalidation_price", None) or 0)
        close_px = float(df["close"].iloc[-1])
        if (
            prim is not None
            and layer in (1, 2)
            and not list(prim.target_prices or [])
            and inv
            and inv < close_px * 0.997
        ):
            prim.target_prices = [inv]
            prim.rising = False
            dual.enabled = True
    n_all = len(df)
    majors = list(getattr(res, "major_pivots", None) or [])
    majors = _dedupe_same_pivot(majors)
    is_wave = res.mode in _WAVE_MODES and len(majors) >= 3
    if is_wave:
        crop = max(0, majors[0][1].idx - 25)
        crop = min(crop, max(0, n_all - 40))
    else:
        crop = max(0, n_all - 110)
    view = df.iloc[crop:].reset_index(drop=True)
    n = len(view)
    o_ = view["open"].astype(float).tolist()
    h_ = view["high"].astype(float).tolist()
    l_ = view["low"].astype(float).tolist()
    c_ = view["close"].astype(float).tolist()
    v_ = view["volume"].astype(float).tolist()
    x_max = max(n + 8, (n - 1) + future_span_bars(res, n, crop) + 3)

    fig = plt.figure(figsize=_PORTRAIT_FIGSIZE, dpi=160, facecolor=_LAYOUT_BG)
    ax = fig.add_axes(list(_PORTRAIT_MAIN_RECT), facecolor=_LAYOUT_BG)
    ax._wayne_role = "main"
    ax_vol = fig.add_axes(list(_PORTRAIT_VOL_RECT), facecolor=_LAYOUT_BG, sharex=ax)
    ax_vol._wayne_role = "volume"
    ax.set_xlim(*_stack_xlim(n))

    last_c = c_[-1]
    bar_prev = c_[-2] if n > 1 else 0.0
    emerging_hdr = bool(getattr(res, "open_is_ref", False))
    stored_pct = (getattr(res, "face", None) or {}).get("official_pct")
    try:
        stored_pct = None if stored_pct is None else float(stored_pct)
    except (TypeError, ValueError):
        stored_pct = None
    from decision_card_signals import session_reference_price

    prev_c = session_reference_price(
        float(last_c),
        open_px=float(o_[-1] or 0),
        bar_prev=float(bar_prev or 0),
        stored_pct=stored_pct,
        emerging=emerging_hdr,
    )
    chg = (last_c - prev_c) / prev_c * 100 if prev_c else 0.0
    try:
        from scenario_view_model import attach_rebound_shelf, build_scenario_view

        attach_rebound_shelf(res, df)
        if not isinstance(getattr(res, "face", None), dict):
            res.face = {}
        res.face["week_seat"] = _weekly_seat(df, float(last_c))
        res.face["turn_asof"] = _ymd8(view["date"].iloc[-1])
        res.scenario_view = build_scenario_view(
            res,
            db_path=str(db_path or ""),
            stock_id=str(stock_id or ""),
            quote_source="emerging_quotes" if getattr(res, "open_is_ref", False) else "daily_quotes",
            sub_tf=str(sub_tf or ""),
            bars_n=(
                len(_inset_window(sub_bars, df, res, getattr(res, "active", None), n_all))
                if sub_bars and str(sub_tf) in ("60m", "30m") else len(sub_bars or [])
            ),
            prev_close=float(prev_c),
            last_bar={
                "open": float(o_[-1]),
                "high": float(h_[-1]),
                "low": float(l_[-1]),
                "close": float(last_c),
                "volume": float(v_[-1] or 0),
                "is_live": bool(is_live),
                "vol_ratio": (
                    float(v_[-1]) / float(df["volume"].astype(float).iloc[-6:-1].mean())
                    if len(df) >= 6 and float(df["volume"].astype(float).iloc[-6:-1].mean() or 0) > 0
                    else 0.0
                ),
            },
        )
    except Exception:
        logger.debug("情境視圖略過", exc_info=True)
    ymd = _ymd8(view["date"].iloc[-1])
    as_of = f"{ymd[:4]}/{ymd[4:6]}/{ymd[6:8]}" if len(ymd) == 8 else str(view["date"].iloc[-1])

    active = _active_leg(res) if is_wave else None
    tf_label = "60分K（暫缺）" if sub_tf == "none" else _SUB_TF_LABEL.get(sub_tf, "日K")
    iv = intraday or {}
    frozen_hdr = bool(iv.get("frozen"))
    try:
        from ui_theme import observation_stamp

        bar_when = None
        live_when = str((getattr(res, "face", None) or {}).get("live_when") or "")
        if is_live and " " in live_when:
            day, clock = live_when.split()[:2]
            bar_when = datetime.strptime(f"{day} {clock[:5]}", "%Y%m%d %H:%M").replace(tzinfo=ZoneInfo("Asia/Taipei"))
        elif len(ymd) == 8:
            em_close = bool(getattr(res, "open_is_ref", False))
            bar_when = datetime.strptime(ymd, "%Y%m%d").replace(
                hour=15 if em_close else 13, minute=0 if em_close else 30, tzinfo=ZoneInfo("Asia/Taipei")
            )
        stock = _scenario_header_stock(stock_id, stock_name, db_path)
        if getattr(res, "open_is_ref", False):
            from elliott_wave_engine import _px_digits
            _px_digits.set(2)
        fig._wayne_header = {
            "stock": stock,
            "when": bar_when,
            "closed": not is_live or frozen_hdr,
            "live": is_live and not frozen_hdr,
            "frozen": frozen_hdr,
            "stamp": observation_stamp(
                bar_when,
                closed=not is_live or frozen_hdr,
                live=is_live and not frozen_hdr,
                frozen=frozen_hdr,
                market=str(stock.get("market") or ""),
            ),
        }
    except Exception:
        logger.debug("情境預估表頭略過", exc_info=True)
        stock = _scenario_header_stock(stock_id, stock_name, db_path)
    disp = getattr(res, "disposition", None)
    disp_tag = ""
    if disp is not None and getattr(disp, "is_disposition", False):
        disp_tag = disp.tag
    elif disp is not None and getattr(disp, "post_tag", ""):
        disp_tag = disp.post_tag

    def _flash_px(v: float) -> str:
        return f"{float(v):.2f}"

    face_now = getattr(res, "face", None) or {}
    vol_n = float(face_now.get("official_volume") or v_[-1] or 0)
    flash_bits = []
    if disp_tag:
        flash_bits.append(f"[{disp_tag}]")
    if notice:
        flash_bits.append(notice)
    if iv:
        flash_bits.append(str(iv.get("tag") or ""))
    if getattr(res, "open_is_ref", False):
        ohlc = f"昨均 {_flash_px(o_[-1])}｜高 {_flash_px(h_[-1])}｜低 {_flash_px(l_[-1])}｜均 {_flash_px(c_[-1])}"
    elif is_live:
        ohlc = f"開 {_flash_px(o_[-1])}｜高 {_flash_px(h_[-1])}｜低 {_flash_px(l_[-1])}｜現價 {_flash_px(c_[-1])}"
    else:
        ohlc = f"開 {_flash_px(o_[-1])}｜高 {_flash_px(h_[-1])}｜低 {_flash_px(l_[-1])}｜收 {_flash_px(c_[-1])}"
    vol_txt = "無成交"
    if vol_n > 0:
        proj = face_now.get("proj_lots")
        ratio = face_now.get("proj_ratio")
        if is_live and proj and not disp_tag and not frozen_hdr:
            vol_txt = f"累計量 {vol_n:,.0f}張（預估全日量 {float(proj):,.0f}張・預估量比 {float(ratio or 0):.2f}x）"
        elif is_live and (disp_tag or frozen_hdr):
            vol_txt = f"累計量 {vol_n:,.0f}張"
        else:
            vol_txt = f"量 {vol_n:,.0f}張"
    try:
        from market_board import format_lots, no_trade_label, profile_for

        board = profile_for(str((_scenario_header_stock(stock_id, stock_name, db_path) or {}).get("market") or ""))
        fig._wayne_limit_pct = board.limit_pct
        fig._wayne_bar_count = int(n)
        fig._wayne_official_pct = stored_pct
        fig._wayne_board = board.code
        if board.code == "EM":
            quiet = no_trade_label(vol_n)
            vol_txt = quiet or format_lots(vol_n, board)
    except Exception:
        pass
    from chart_audit import defense_price as _defense_price

    shared_def = _defense_price(res)
    _paint_portrait_header(
        fig,
        stock=stock,
        price=float(last_c),
        change=float(last_c - prev_c),
        pct=float(chg),
        pack=getattr(fig, "_wayne_header", {}) or {},
        capsules=_theme_capsules(stock),
        notice=" ".join(b for b in flash_bits if b),
        ohlc=ohlc,
        volume=vol_txt,
    )

    _layout_candles(ax, o_, h_, l_, c_)
    close_all = df["close"].astype(float)
    ma20 = close_all.rolling(20, min_periods=20).mean().iloc[crop:].to_numpy()
    ma60 = close_all.rolling(60, min_periods=60).mean().iloc[crop:].to_numpy()
    ax.plot(range(n), ma20, color="#38bdf8", lw=0.9, alpha=0.26, zorder=2)
    ax.plot(range(n), ma60, color="#a78bfa", lw=0.9, alpha=0.24, zorder=2)
    _paint_gate2_bands(ax, res, crop, n)

    span = (max(h_) - min(l_)) or 1.0
    pat = getattr(res, "pattern", None)
    over = pat[1] if pat else None
    if (
        over is not None and over.upper_line and over.lower_line and not is_wave
        and fig.get_figheight() <= fig.get_figwidth()
    ):
        for (p0, p1), col in ((over.upper_line, "#fb923c"), (over.lower_line, "#38bdf8")):
            x0, x1 = p0[0] - crop, p1[0] - crop
            if x1 > 0:
                ax.plot([x0, x1 + 3], [p0[1], p1[1] + (p1[1] - p0[1]) / max(x1 - x0, 1) * 3],
                        color=col, lw=1.3, ls="-.", alpha=0.9, zorder=5)
    levels: List[Tuple[float, str, str]] = []
    mark_pts: List[Tuple[float, float, str, str]] = []
    if is_wave:
        is_bear = res.mode == "IMPULSE_BEAR"
        main_col = "#F43F5E" if is_bear else _LAYOUT_GOLD
        if res.mode in ("IMPULSE_BULL", "IMPULSE_BEAR"):
            _draw_elliott_channel(ax, res, crop, n, main_col)
        is_bounce = res.mode == "BOTTOM_ABC_BOUNCE"
        pts = []
        for lab, piv in majors:
            rx = piv.idx - crop
            if not 0 <= rx < n:
                continue
            text = _major_text(lab, piv.price, getattr(piv, "date_str", ""), str(getattr(piv, "kind", "") or ""))
            pts.append((float(rx), float(piv.price), piv.kind, text))
        pts = _collapse_pivot_pts(pts)
        for (lab_a, pa), (lab_b, pb) in zip(majors, majors[1:]):
            x0, x1 = float(pa.idx) - crop, float(pb.idx) - crop
            if x1 < 0 or x0 > n:
                continue
            x0, x1 = max(x0, -1.0), min(x1, n + 1.0)
            if str(lab_a).startswith("空") and str(lab_b).startswith("空"):
                col, lw = WAVE_COLORS["main_corrective"]
            else:
                role = "main_impulse" if _leg_role(lab_b) == "impulse" else "main_corrective"
                col, lw = WAVE_COLORS[role]
            ax.plot([x0, x1], [pa.price, pb.price], color=col, lw=lw, alpha=0.95, zorder=6)
        sub_xy = []
        leg_src = list(getattr(res, "all_leg_reports", None) or [])
        active_leg = getattr(res, "active", None)
        if active_leg is not None and active_leg not in leg_src:
            leg_src.append(active_leg)
        for leg in leg_src:
            for _lab, piv in list(getattr(leg, "sub_waves", None) or []):
                try:
                    rx = int(getattr(piv, "idx", -1)) - crop
                    kind = str(getattr(piv, "kind", "") or "")
                except (TypeError, ValueError):
                    continue
                if not 0 <= rx < n:
                    continue
                y = float(h_[rx] if kind == "H" else l_[rx])
                sub_xy.append((rx, y))
        sub_xy.sort()
        if len(sub_xy) >= 2:
            ax.plot(
                [p[0] for p in sub_xy], [p[1] for p in sub_xy],
                color="#93c5fd", lw=1.15, ls="--", alpha=0.9, zorder=5,
            )
        if pts:
            ax.scatter(
                [p[0] for p in pts], [p[1] for p in pts],
                color=main_col, s=28, marker="o", zorder=7,
            )
        mark_pts = [(x, y, k, _pivot_mark(t)) for x, y, k, t in _structure_mark_pts(pts, float(c_[-1]))]
        seen_marks = {t for *_, t in mark_pts}
        for leg in ([getattr(res, "active", None)] if getattr(res, "active", None) is not None else []):
            for lab, piv in list(getattr(leg, "sub_waves", None) or [])[-8:]:
                rx = float(getattr(piv, "idx", -1)) - crop
                if not 0 <= rx < n:
                    continue
                text = _pivot_mark(_major_text(
                    str(lab), piv.price, getattr(piv, "date_str", ""), str(getattr(piv, "kind", "") or ""),
                ))
                if not text or text in seen_marks or not re.search(r"[ABab0-9]", text):
                    continue
                shown = text if text.startswith("細") else f"細{text}"
                mark_pts.append((rx, float(piv.price), str(getattr(piv, "kind", "") or "L"), shown))
                seen_marks.add(text)
        fib_items = list((res.fib_levels or {}).items())
        fib_cols = (
            ["#F87171", "#FB923C", "#FBBF24", "#38BDF8", "#34D399"]
            if res.mode == "MAJOR_WAVE2_PULLBACK" else ["#7DD3FC"] * len(fib_items)
        )
        plan_px = getattr(getattr(res, "plan", None), "trail_stop", None)
        try:
            trail_px = float(plan_px or 0)
        except (TypeError, ValueError):
            trail_px = 0.0
        for (fname, fval), col in zip(fib_items, fib_cols):
            if (
                res.mode == "BOTTOM_ABC_BOUNCE"
                and any(tok in str(fname) for tok in ("0.382", "0.500", "0.618"))
                and not (trail_px and abs(float(fval) - trail_px) <= max(abs(trail_px), 1.0) * 0.004)
            ):
                continue
            short = _short_axis_name(fname)
            if short.startswith("W4壓") and float(fval) <= float(c_[-1]) * 1.002:
                short = short.replace("W4壓", "W4回測", 1)
            levels.append((float(fval), f"{short} {fmt_px(fval)}", col))
        tgt_cols = ["#F87171", "#FB923C", "#FACC15"]
        ssot_lv = dict(getattr(res, "telegram_ssot", None) or {})
        if ssot_lv:
            from portrait_chart_v2 import _ssot_target_map

            tgt_pairs = list(_ssot_target_map(ssot_lv).items())
        else:
            tgt_pairs = list((res.targets or {}).items())
        for k, (tname, tval) in enumerate(tgt_pairs):
            levels.append((float(tval), f"{tname} {fmt_px(tval)}", tgt_cols[k % len(tgt_cols)]))
        inv = None
        if ssot_lv and ssot_lv.get("invalidation_px") is not None:
            try:
                inv = float(ssot_lv.get("invalidation_px") or 0) or None
            except (TypeError, ValueError):
                inv = None
        if inv is None:
            inv = float(res.invalidation_price) if res.invalidation_price else None
        if inv and not is_bounce and not any(abs(p[1] - inv) <= max(abs(inv), 1.0) * 0.002 and "失效" in p[3] for p in pts):
            if is_bounce:
                inv_txt = bounce_inv_label(res) or f"反彈結構失效線 {fmt_px(inv)}"
            else:
                inv_txt = f"失效線 {fmt_px(inv)}"
            levels.append((inv, inv_txt, _INV_COL))
        vsp = vol_support_level(res, float(c_[-1]))
        if vsp is not None:
            vlab = str(vsp[1])
            if float(vsp[0]) < float(c_[-1]) and "爆量壓" in vlab:
                vlab = vlab.replace("爆量壓", "爆量撐")
            elif float(vsp[0]) > float(c_[-1]) and "爆量撐" in vlab:
                vlab = vlab.replace("爆量撐", "爆量壓")
            levels.append((vsp[0], vlab, _VOL_SUP_COL))
        dual = getattr(res, "dual_scenario", None)
        known_px = [lv[0] for lv in levels]
        face_now = getattr(res, "face", None) or {}
        badge0 = str((face_now.get("badge_override") or ("",))[0])
        broken_up = bool(face_now.get("live_break")) or "失效" in badge0
        reclaimed = "站回" in badge0
        prior_def = _broke_prior_defense(res, df)
        from chart_audit import defense_price as _break_defense

        break_px = _break_defense(res)
        if prior_def and break_px > 0 and float(c_[-1]) < break_px:
            _mark_broke_prior(res, float(break_px))
            face_now = getattr(res, "face", None) or face_now
            badge0 = "破原防守警戒"
        limit_lock = bool(face_now.get("limit_lock")) or "跌停" in badge0
        broke_prior = "破原防守" in badge0
        if dual is not None and broke_prior:
            from dual_scenario import lift_broke_alternate

            inv_now = float(getattr(res, "invalidation_price", 0) or 0)
            dual.pivot_price = float(prior_def)
            dual.primary.rising = False
            dual.primary.start_price = float(prior_def)
            dual.primary.target_prices = [inv_now] if inv_now and inv_now < float(c_[-1]) else []
            dual.primary.label = "主劇本 (破位)"
            lift_broke_alternate(res, float(prior_def))
        elif dual is not None and (broken_up or limit_lock) and getattr(dual.primary, "rising", False):
            dual.primary.target_prices = []
        if dual is not None and reclaimed and not getattr(dual.primary, "rising", True):
            dual.primary.target_prices = []
        plan_trail = float(trail_px or 0)
        if plan_trail > 0 and not any(abs(plan_trail - k) <= max(abs(plan_trail), 1.0) * 0.002 for k in known_px):
            levels.append((plan_trail, f"防守 {fmt_px(plan_trail)}", _DEF_YELLOW))
            known_px.append(plan_trail)
        from chart_audit import defense_price as _axis_defense

        axis_defense = _axis_defense(res)
        if axis_defense > 0 and not any(
            "防守" in str(lab) and abs(float(px) - axis_defense) <= max(abs(axis_defense), 1.0) * 0.005
            for px, lab, _col in levels
        ):
            levels.append((axis_defense, f"防守 {fmt_px(axis_defense)}", _DEF_YELLOW))
        if dual is not None and float(getattr(dual, "pivot_price", 0) or 0) > 0:
            piv_y = float(dual.pivot_price)
            if not any(abs(piv_y - k) <= max(abs(piv_y), 1.0) * 0.002 for k in known_px):
                levels.append((piv_y, f"劇本分界 {fmt_px(piv_y)}", _PIVOT_COL))
        if is_bear and dual is not None and not reclaimed and getattr(dual.primary, "rising", False):
            dual.primary.rising = False
            dual.primary.target_prices = [
                px for px in (dual.primary.target_prices or []) if float(px) < float(c_[-1])
            ]
        if res.mode != "MAJOR_WAVE2_PULLBACK":
            _paint_one_future(ax, res, n, float(c_[-1]), crop, is_bear)
    else:
        for (fname, fval), col in zip(
            (res.fib_levels or {}).items(), ["#F87171", "#FB923C", "#FBBF24", "#38BDF8", "#34D399"]
        ):
            short = _short_axis_name(fname)
            if short.startswith("W4壓") and float(fval) <= float(c_[-1]) * 1.002:
                short = short.replace("W4壓", "W4回測", 1)
            levels.append((float(fval), f"{short} {fmt_px(fval)}", col))
        for k, (tname, tval) in enumerate((res.targets or {}).items()):
            levels.append((float(tval), f"{tname} {fmt_px(tval)}", ("#F87171", "#FB923C")[k % 2]))
        inv = float(res.invalidation_price) if res.invalidation_price else None
        if inv:
            levels.append((inv, f"失效線 {fmt_px(inv)}", _INV_COL))
        cp = getattr(res, "chart_pattern", None)
        if cp is not None:
            _dates = []
            for _d in df["date"]:
                _s = _ymd8(_d)
                _dates.append(f"{_s[4:6]}/{_s[6:8]}" if len(_s) == 8 else "")
            _draw_chart_pattern(ax, cp, crop, n, span, _dates, marks=mark_pts)
            must = [
                p for p in mark_pts
                if any(k in str(p[3]) for k in ("軌", "起跌", "起漲", "前高", "前低"))
            ]
            chosen = list(reversed(must)) if len(must) >= 3 else _key_pivots(mark_pts, float(c_[-1]))
            mark_pts = [(x, y, k, _pivot_mark(t)) for x, y, k, t in chosen]
            kept_marks = []
            for mx, my, mk, mt in mark_pts:
                mname = re.sub(r"\s*[0-9]+(?:\.[0-9]+)?\s*$", "", str(mt)).strip()
                same = any(fmt_px(float(lv[0])) == fmt_px(float(my)) for lv in levels)
                if any(k in mname for k in ("軌", "起跌", "起漲", "前高", "前低")):
                    kept_marks.append((mx, my, mk, mt))
                    continue
                if mname == "左腳底":
                    kept_marks.append((mx, my, "L", f"左腳底 {fmt_px(float(my))}"))
                    continue
                if mname == "右腳底" or same:
                    levels.append((float(my), f"{mname} {fmt_px(float(my))}", "#fdba74"))
                    continue
                kept_marks.append((mx, my, mk, mt))
            mark_pts = kept_marks
        _paint_one_future(ax, res, n, float(c_[-1]), crop, False)
    if res.vol_zone and not is_wave and not getattr(ax, "_wayne_span_tags", None):
        vd, vlo, vhi = res.vol_zone
        ax.axhspan(vlo, vhi, color="#F97316", alpha=0.10, zorder=1, lw=0)
        from elliott_wave_engine import fmt_px as _zone_px

        _tag_span(
            ax, (float(vlo) + float(vhi)) / 2.0,
            f"爆量區 {_zone_px(min(vlo, vhi))}～{_zone_px(max(vlo, vhi))}",
            "#FDBA74",
        )

    from chart_audit import defense_price as _key_defense

    ax._wayne_ssot = dict(getattr(res, "telegram_ssot", None) or {})
    key_def = _key_defense(res)
    ssot_def = ax._wayne_ssot.get("defense_px") if ax._wayne_ssot else None
    try:
        if ssot_def is not None and float(ssot_def) > 0:
            key_def = float(ssot_def)
    except (TypeError, ValueError):
        pass
    levels = _key_levels(ax, levels, key_def)
    neck_main = 0.0
    cp_main = getattr(res, "chart_pattern", None)
    if cp_main is not None:
        try:
            neck_main = float(getattr(cp_main, "neck", 0) or 0)
        except (TypeError, ValueError):
            neck_main = 0.0
    if neck_main > 0 and not any(abs(neck_main - lv[0]) <= max(abs(neck_main), 1.0) * 0.005 for lv in levels):
        levels.append((neck_main, f"頸線 {fmt_px(neck_main)}", "#fdba74"))
    y_cands_hi = [max(h_), *[lv[0] for lv in levels]]
    y_cands_lo = [min(l_), *[lv[0] for lv in levels]]
    # 上下各留約一個浪點標高度，轉折標錨在價上也不出軸
    y_pad = max(max(y_cands_hi) - min(y_cands_lo), 1e-6) * 0.12
    y_hi = max(y_cands_hi) + y_pad
    y_lo = max(0.0, min(y_cands_lo) - y_pad)
    recent_lo = min(l_) if l_ else y_lo
    if recent_lo > 0 and y_lo < recent_lo * 0.72:
        y_lo = recent_lo * 0.72
    face_lines = _face_lines(
        res,
        str((getattr(res, "face", None) or {}).get("limit") or ""),
        _us_anchor_line(industry_tags, stock_id, db_path),
    )
    top = True
    y_lo = max(0.0, y_lo)
    ax.set_ylim(y_lo, y_hi)
    _flush_span_tags(ax)
    levels = _merge_same_price(levels)

    for lv_y, _, col in levels:
        if col == _VOL_SUP_COL:
            ax.axhline(lv_y, color=col, ls=":", lw=1.0, alpha=0.85, zorder=1)
        elif col == _PIVOT_COL:
            ax.axhline(lv_y, color=col, ls="-.", lw=1.1, alpha=0.85, zorder=2)
        elif col == _INV_COL:
            ax.axhline(lv_y, color=col, ls="--", lw=WAVE_COLORS["invalidation"][1], alpha=0.95, zorder=2)
        else:
            ax.axhline(lv_y, color=col, ls="--", lw=0.9, alpha=0.6, zorder=1)
    close_line = ax.axhline(last_c, color="#e0e3eb", ls="-.", lw=0.9, alpha=0.7, zorder=2)
    close_line._wayne_close_line = True
    tag_bg = "#7f1d1d" if chg >= 0 else "#14532d"
    tf_y = ax.get_yaxis_transform()
    marks = dict(iv.get("marks") or {})
    if is_wave:
        from dual_scenario import reached_marks

        dual = getattr(res, "dual_scenario", None)
        piv = float(dual.pivot_price) if dual is not None else None
        reached = {
            v: m for v, m in reached_marks(res, float(last_c)).items()
            if piv is None or abs(v - piv) > max(abs(piv), 1e-6) * _AXIS_MERGE_PCT
        }
        marks = {**reached, **marks}
    if marks:
        levels = [
            (y, next((
                (f"{mk} {t}" if mk in ("已達標", "▼已破") else f"{mk} {fmt_px(y)}")
                for mv, mk in marks.items() if abs(mv - y) <= max(abs(y), 1e-6) * 0.002
            ), t) if c not in (_PIVOT_COL, _INV_COL, _VOL_SUP_COL) else t, c)
            for y, t, c in levels
        ]
    cur_txt = iv.get("price_label") or f"{'盤中' if is_live else '收盤'} {fmt_close(last_c)}"
    trail_txt = fmt_px(key_def) if key_def > 0 else ""
    placed = _stagger_levels(levels + [(last_c, cur_txt, "#ffffff")], y_lo, y_hi, min_dy=0.028)
    placed = _open_defense_invalid(placed, y_lo, y_hi, trail_txt)
    y_rng = max(y_hi - y_lo, 1e-9)
    led = [abs(yy - y0) / y_rng > _AXIS_LEADER_DY for y0, yy, _, _ in placed]
    lab_x = 1.045 if fig.get_figheight() > fig.get_figwidth() else 1.008
    axis_labs: List[Any] = []
    for (y0, yy, text, col), bent in zip(placed, led):
        if bent:
            ax.plot([0.982, 0.992, 1.002, lab_x], [y0, y0, yy, yy], transform=tf_y, color=col,
                    lw=0.9, alpha=0.9, clip_on=False, zorder=10)
        is_close = col == "#ffffff"
        is_mark = text.startswith(("▲", "▼"))
        is_trail = bool(trail_txt) and not is_close and not is_mark and text.rsplit(" ", 1)[-1] == trail_txt
        is_inv = col == _INV_COL and not is_trail
        face, edge, fcol = (tag_bg if is_close else "#131722"), "none", col
        if is_trail:
            text = _defense_axis_text(text)
            face, edge, fcol = "#0b0e14", _DEF_YELLOW, _DEF_YELLOW
        elif is_inv:
            face, edge, fcol = "#b91c1c", "#fecaca", "#ffffff"
        lab = ax.text(
            lab_x, yy, text, transform=tf_y, color=fcol,
            fontsize=11 if fig.get_figheight() > fig.get_figwidth() else 9.2, fontweight="bold",
            va="center", ha="left", clip_on=False, zorder=11,
            bbox=dict(
                boxstyle="round,pad=0.22", facecolor=face,
                edgecolor=edge, lw=1.1, alpha=0.97,
            ),
        )
        _lock_price(lab, y0)
        _fit_axis_label(fig, lab, 0.968 if fig.get_figheight() > fig.get_figwidth() else 0.985)
        axis_labs.append(lab)

    obstacles = [t for t in ax.texts if t.get_transform() == ax.transData and str(t.get_text() or "").strip()]
    seated_marks = _seat_pivot_marks(
        ax, mark_pts, bars=list(zip(l_, h_)), hard_ys=[],
        soft_ys=[float(last_c)] + [lv[0] for lv in levels], obstacles=obstacles,
    )
    _gap_close_around_marks(ax, seated_marks)

    if face_lines and fig.get_figheight() <= fig.get_figwidth():
        _paint_diag_box(ax, face_lines, 1.0, y_hi if top else y_lo, top=top)
    from chart_audit import painted_badge

    override = (getattr(res, "face", None) or {}).get("badge_override") if isinstance(getattr(res, "face", None), dict) else None
    drawn = painted_badge(res)
    if (not drawn) and override and len(override) >= 4:
        drawn = tuple(override[:4])
    if drawn:
        from chart_audit import defense_price as _badge_defense

        title, sub, bg, fg = drawn
        shared = _badge_defense(res)
        if shared > 0 and sub and float(last_c) < shared:
            sub = re.sub(r"破\s*[0-9]+(?:\.[0-9]+)?", f"破 {fmt_px(shared)}", str(sub))
        _paint_status_badge(fig, ax, (title, sub, bg, fg))

    ax_vol.bar(range(n), v_, color=[_LAYOUT_UP if c >= o else _LAYOUT_DN for o, c in zip(o_, c_)], width=0.6, alpha=0.8)
    ma5v = df["volume"].astype(float).rolling(5, min_periods=1).mean().iloc[crop:].to_numpy()
    ax_vol.plot(range(len(ma5v)), ma5v, color="#F5C542", lw=1.15, zorder=4)
    proj_lots = (getattr(res, "face", None) or {}).get("proj_lots")
    if is_live and proj_lots and not bool((iv or {}).get("frozen")) and not disp_tag:
        ax_vol.bar(
            [n - 1], [float(proj_lots)], width=0.55, fill=False,
            edgecolor="#FDE047", linestyle="--", linewidth=1.3, zorder=5,
        )
    from matplotlib.ticker import MaxNLocator

    for a in (ax, ax_vol):
        a.grid(True, color=_LAYOUT_GRID, ls="--", lw=0.4, alpha=0.10)
        portrait_face = fig.get_figheight() > fig.get_figwidth()
        a.tick_params(
            colors="#B8C4D4" if portrait_face else _LAYOUT_MUTED,
            labelsize=10.5 if portrait_face else 9,
        )
        a.yaxis.tick_right()
        a.yaxis.set_label_position("right")
        a.tick_params(axis="y", labelleft=False, labelright=True, left=False, right=True)
        a.spines["left"].set_visible(False)
        a.spines["top"].set_visible(False)
        a.spines["right"].set_visible(True)
        a.spines["right"].set_color("#363a45")
        a.spines["bottom"].set_color("#363a45")
    ax.yaxis.set_major_locator(MaxNLocator(nbins=6, prune="lower"))
    _lift_ticks_off_tags(ax)
    fig.text(
        0.838, _PORTRAIT_MAIN_RECT[1] + _PORTRAIT_MAIN_RECT[3] + 0.006, "元",
        color=_LAYOUT_MUTED, fontsize=8, ha="left", va="bottom",
    )
    if fig.get_figheight() <= fig.get_figwidth():
        fig.text(
            0.030, _PORTRAIT_VOL_RECT[1] + _PORTRAIT_VOL_RECT[3] + 0.010, "張",
            color=_LAYOUT_MUTED, fontsize=8, ha="left", va="bottom",
        )
    _style_volume_ticks(ax_vol)
    plt.setp(ax.get_xticklabels(), visible=False)

    def _d(i: int) -> str:
        s = _ymd8(view["date"].iloc[i])
        return f"{s[4:6]}/{s[6:8]}" if len(s) == 8 else str(view["date"].iloc[i])

    date_labels = [_d(i) for i in range(n)]
    picked = _spaced_ticks(list(range(n)), n, 4, date_labels)
    ax_vol.set_xticks(picked)
    portrait = fig.get_figheight() > fig.get_figwidth()
    ax_vol.set_xticklabels(
        [date_labels[i] for i in picked], color=_LAYOUT_MUTED, fontsize=8 if portrait else 9,
    )
    if portrait:
        ax_vol.tick_params(axis="x", pad=1, length=0)
        labels = list(ax_vol.get_xticklabels())
        for i, lab in enumerate(labels):
            lab.set_va("top")
            lab.set_clip_on(False)
            lab.set_ha("left" if i == 0 else ("right" if i == len(labels) - 1 else "center"))

    inset_market = str((_scenario_header_stock(stock_id, stock_name, db_path) or {}).get("market") or "")
    inset_df = df
    from market_board import profile_for as _inset_board

    if _inset_board(inset_market).code == "EM":
        inset_df = _with_emerging_avg(df, db_path, stock_id)
    _sync_shown_rr(res, ax, float(c_[-1]))
    _paint_subwave_inset(
        fig, inset_df, res, active, sub_bars, sub_tf, n_all, want_tf=want_tf, panel=iv.get("panel"),
        market=inset_market, live=bool(is_live and not frozen_hdr),
    )
    fig._wayne_asof = ymd
    _assert_canvas(fig, res)

    parent = os.path.dirname(out_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fig.savefig(out_path, dpi=160, facecolor=_LAYOUT_BG)
    plt.close(fig)
    _px_digits_release()
    return out_path


_BADGE_W_FRAC = 0.30
_DEF_YELLOW = "#FFE600"
_BADGE_H_FRAC = 0.15


def _rel_luma(hex_color: str) -> float:
    raw = str(hex_color or "").lstrip("#")
    if len(raw) < 6:
        return 0.0
    rgb = [int(raw[i:i + 2], 16) / 255 for i in (0, 2, 4)]

    def _ch(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (_ch(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast_ratio(a: str, b: str) -> float:
    hi, lo = sorted((_rel_luma(a), _rel_luma(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _clamp_inset_texts(ax, texts: Sequence[Any]) -> None:
    """放大鏡文字右緣停在框線內側 12px，不撞 Y 軸刻度。"""
    fig = ax.figure
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    limit = ax.get_window_extent(rend).x1 - 12
    for t in texts:
        if t is None or not t.get_visible():
            continue
        bb = t.get_window_extent(rend)
        if bb.x1 <= limit:
            continue
        dx = limit - bb.x1
        x, y = t.get_position()
        xpix, ypix = t.get_transform().transform((x, y))
        nx, _ny = t.get_transform().inverted().transform((xpix + dx, ypix))
        t.set_position((nx, y))


def _badge_contrast(bg: str, fg: str) -> Tuple[str, str]:
    """前景與底色對比不足 4.5 時，改成深字或亮字。"""
    bg = str(bg or "#121824")
    fg = str(fg or "#F8FAFC")
    if _contrast_ratio(bg, fg) >= 4.5:
        return bg, fg
    dark, light = "#0F172A", "#F8FAFC"
    fg = dark if _contrast_ratio(bg, dark) >= _contrast_ratio(bg, light) else light
    return bg, fg


def _vol_tick_text(v: float, _pos: Any = None) -> str:
    v = float(v)
    if abs(v) >= 1e4:
        return f"{v / 1e4:.0f}萬" if abs(v) >= 1e5 else f"{v / 1e4:.1f}萬"
    return f"{v:.0f}"


def _style_volume_ticks(ax_vol: Any) -> None:
    """量軸只留兩個刻度、用萬張短寫，跟價軸分開一段空帶，不會被讀成價格。

    直式把「張」寫進右軸刻度，不再在圖左留一顆孤字。
    """
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    portrait = ax_vol.figure.get_figheight() > ax_vol.figure.get_figwidth()

    def _fmt(v: float, pos: Any = None) -> str:
        text = _vol_tick_text(v, pos)
        if not portrait:
            return text
        if text in {"0", "-0"}:
            return "0"
        return f"{text}張"

    ax_vol.yaxis.set_major_locator(MaxNLocator(nbins=3, min_n_ticks=2, prune="upper"))
    ax_vol.yaxis.set_major_formatter(FuncFormatter(_fmt))
    ax_vol.tick_params(axis="y", labelsize=8.5)


def _paint_header_badge(fig, badge: Tuple[str, str, str, str]) -> None:
    """直式：狀態膠囊放表頭右側空位，不進主圖壓 K 棒。副字只是重複防守價就不再印。

    先用 16pt，碰到表頭其他字才逐級縮到 13pt。
    """
    title, sub, bg, fg = badge
    bg, fg = _badge_contrast(bg, fg)
    sub = str(sub or "").strip()
    if re.fullmatch(r"防守\s*[0-9]+(?:\.[0-9]+)?", sub):
        sub = ""
    others = [t for t in fig.texts if t.get_visible() and str(t.get_text() or "").strip()]
    t2 = None
    if sub:
        t2 = fig.text(
            0.97, 0.914, sub, ha="right", va="center", fontsize=11, fontweight="bold", color="#FFE600", zorder=30,
            bbox=dict(boxstyle="round,pad=0.24", facecolor="#0b0f17", edgecolor=bg or "#E7C98A", lw=0.85, alpha=0.96),
        )
    t1 = fig.text(
        0.97, 0.914, str(title), ha="right", va="center", fontsize=16, fontweight="bold", color=fg, zorder=30,
        bbox=dict(boxstyle="round,pad=0.26", facecolor=bg, edgecolor=bg, lw=0.85, alpha=0.96),
    )
    t1._wayne_badge = True
    inv = fig.transFigure.inverted()
    for fs in (16, 15, 14):
        t1.set_fontsize(fs)
        fig.canvas.draw()
        rend = fig.canvas.get_renderer()
        if t2 is not None:
            x0_px = t2.get_bbox_patch().get_window_extent(rend).x0
            t1.set_x(float(inv.transform((x0_px, 0))[0]) - 0.012)
            fig.canvas.draw()
        mine = [t1.get_bbox_patch().get_window_extent(rend)]
        if t2 is not None:
            mine.append(t2.get_bbox_patch().get_window_extent(rend))
        if not any(m.overlaps(o.get_window_extent(rend)) for m in mine for o in others):
            break
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    badge_left = t1.get_bbox_patch().get_window_extent(rend).x0
    if t2 is not None:
        badge_left = min(badge_left, t2.get_bbox_patch().get_window_extent(rend).x0)
    for t in fig.texts:
        if "非買訊" not in str(t.get_text() or ""):
            continue
        for _ in range(4):
            if t.get_window_extent(rend).x1 < badge_left - 6:
                break
            nxt = float(t.get_fontsize()) - 0.35
            if nxt < 10.5:
                break
            t.set_fontsize(nxt)
            fig.canvas.draw()
        _fit_header_line(fig, t)


def _paint_status_badge(fig, ax, badge: Tuple[str, str, str, str]) -> None:
    """圖框內右上獨立狀態徽章：大字狀態名＋一行防守價／極短警示；壓到的資料標往下挪。"""
    title, sub, bg, fg = badge
    if fig.get_figheight() > fig.get_figwidth():
        _paint_header_badge(fig, (title, sub, bg, fg))
        return
    # 短徽章維持 17；只有長句才縮小，避免右緣裁字。
    nch = len(str(title))
    fs = 17 if nch <= 12 else (12 if nch <= 16 else 10)
    bg, fg = _badge_contrast(bg, fg)
    t1 = ax.text(
        0.985, 0.975, title, transform=ax.transAxes, ha="right", va="top",
        fontsize=fs, fontweight="bold", color=fg, zorder=30, clip_on=False,
        bbox=dict(boxstyle="round,pad=0.28", facecolor=bg, edgecolor=bg, lw=0.85, alpha=0.94),
    )
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    bb = t1.get_window_extent(rend)
    boxes = [t1]
    if sub:
        y_sub = ax.transAxes.inverted().transform((0, bb.y0 - 6))[1]
        boxes.append(ax.text(
            0.985, y_sub, sub, transform=ax.transAxes, ha="right", va="top",
            fontsize=12.5, fontweight="bold", color="#FFE600", zorder=30, clip_on=False,
            bbox=dict(boxstyle="round,pad=0.22", facecolor="#0b0f17", edgecolor=bg or "#E7C98A", lw=0.85, alpha=0.94),
        ))
        fig.canvas.draw()
    regions = [(b.get_bbox_patch() or b).get_window_extent(rend) for b in boxes]
    for t in list(ax.texts):
        if t in boxes or t.get_transform() != ax.transData or not t.get_text().strip():
            continue
        tb = t.get_window_extent(rend)
        for rb in regions:
            if tb.overlaps(rb):
                x_d, y_d = t.get_position()
                _, y_px = ax.transData.transform((x_d, y_d))
                _, y_new = ax.transData.inverted().transform((0.0, y_px - (tb.y1 - rb.y0 + 4)))
                t.set_y(float(y_new))
                tb = t.get_window_extent(rend)


def _draw_chart_pattern(
    ax, cp: Any, crop: int, n: int, span: float, dates: Optional[Sequence[str]] = None,
    marks: Optional[List[Tuple[float, float, str, str]]] = None,
) -> None:
    """經典型態：軌道貼著真實高低點，只向右延伸；轉折字交回呼叫端統一排位。"""
    from chart_patterns import point_kind

    def _rail(group: List[Tuple[float, float]]) -> None:
        if len(group) < 2:
            return
        xs = [p[0] for p in group]
        ys = [p[1] for p in group]
        dx = xs[-1] - xs[-2]
        run = max(4.0, n * 0.12)
        if dx == 0:
            x_ext, y_ext = xs[-1] + run, ys[-1]
        else:
            x_ext = xs[-1] + run
            y_ext = ys[-1] + (ys[-1] - ys[-2]) / dx * run
        ax.plot(xs + [x_ext], ys + [y_ext], color="#f97316", lw=1.4, ls="--", alpha=0.95, zorder=5)

    upper: List[Tuple[float, float]] = []
    lower: List[Tuple[float, float]] = []
    vis = [(i - crop, y, lab) for i, y, lab in cp.points if 0 <= i - crop < n]
    pat_name = str(getattr(cp, "name", "") or "")
    foot_at = set()
    if vis and ("W底" in pat_name or "雙重底" in pat_name):
        feet = sorted(sorted(vis, key=lambda item: item[1])[:2], key=lambda item: item[0])
        for (x, y, _lab), word in zip(feet, ("左腳底", "右腳底")):
            foot_at.add((round(float(x), 3), round(float(y), 3)))
            if marks is not None:
                marks.append((float(x), float(y), "L", f"{word} {fmt_px(y)}"))
            else:
                ax.text(
                    x, y, f"{word} {fmt_px(y)}", color="#fdba74", fontsize=8, fontweight="bold",
                    ha="center", va="top", zorder=8,
                    bbox=dict(boxstyle="round,pad=0.15", facecolor="#0b0e14", edgecolor="none", alpha=1),
                )
        neck_y = float(getattr(cp, "neck", 0) or 0)
        if neck_y > 0 and len(feet) == 2:
            left_f, right_f = feet[0], feet[1]
            mid_x = (float(left_f[0]) + float(right_f[0])) / 2.0
            ax.plot(
                [float(left_f[0]), mid_x, float(right_f[0])],
                [float(left_f[1]), neck_y, float(right_f[1])],
                color="#fdba74", lw=1.6, zorder=6,
            )
    if len(vis) >= 2:
        ax.plot([v[0] for v in vis], [v[1] for v in vis], color="#fdba74", lw=1.1, alpha=0.7, zorder=5)
    for x, y, lab in vis:
        if point_kind(lab) == "H":
            upper.append((float(x), float(y)))
        else:
            lower.append((float(x), float(y)))
    _rail(upper)
    _rail(lower)
    ctx_pts = []
    for i, y, kind in list(getattr(cp, "context", None) or []):
        x = int(i) - crop
        if 0 <= x < n:
            ctx_pts.append((float(x), float(y), str(kind)))
    if len(ctx_pts) >= 2:
        ax.plot([p[0] for p in ctx_pts], [p[1] for p in ctx_pts], color="#93c5fd", lw=1.15, alpha=0.9, zorder=4)
        if vis:
            ax.plot([ctx_pts[-1][0], vis[0][0]], [ctx_pts[-1][1], vis[0][1]], color="#93c5fd", lw=1.15, alpha=0.9, zorder=4)
    labeled_ctx = []
    if ctx_pts:
        labeled_ctx.append(max(ctx_pts, key=lambda p: p[1]))
        low_pt = min(ctx_pts, key=lambda p: p[1])
        if low_pt is not labeled_ctx[0]:
            labeled_ctx.append(low_pt)
    for x, y, kind in labeled_ctx:
        word = "前高" if kind == "H" else "前低"
        if marks is not None:
            marks.append((float(x), float(y), kind, f"{word} {fmt_px(y)}"))
    for x, y, lab in vis:
        up = point_kind(lab) == "H"
        ax.scatter([x], [y], color="#fdba74", s=24, zorder=7)
        if (round(float(x), 3), round(float(y), 3)) in foot_at:
            continue
        mm = ""
        if dates and 0 <= int(x + crop) < len(dates):
            mm = str(dates[int(x + crop)])
        core = lab.split()[0] if lab.rsplit(" ", 1)[-1] == fmt_px(y) else lab
        txt = _major_text(core, y, mm, "H" if up else "L")
        if marks is not None:
            marks.append((float(x), float(y), "H" if up else "L", txt))
            continue
        near = x >= n - 3
        ax.text(x - (2.6 if near else 0), y + span * (0.03 if up else -0.03), txt, color="#fdba74", fontsize=8.2,
                fontweight="bold", ha="right" if near else "center", va="bottom" if up else "top", zorder=8,
                bbox=dict(boxstyle="round,pad=0.22", facecolor="#121824", edgecolor="#E7C98A", lw=0.75, alpha=0.84))


def bounce_inv_label(res: Any) -> str:
    """第 2 層失效線標籤必帶起點日期，格式：反彈結構失效線 255.5 (11/23)。"""
    from elliott_wave_engine import fmt_px

    inv = float(getattr(res, "invalidation_price", 0) or 0)
    if str(getattr(res, "mode", "") or "") != "BOTTOM_ABC_BOUNCE" or inv <= 0:
        return ""
    majors = list(getattr(res, "major_pivots", None) or [])
    floor = _bounce_floor_key(majors)
    md = ""

    def _stamp(piv: Any) -> str:
        digits = "".join(ch for ch in str(getattr(piv, "date_str", "") or "") if ch.isdigit())
        if len(digits) >= 8:
            return f"{digits[4:6]}/{digits[6:8]}"
        if len(digits) == 4:
            return f"{digits[:2]}/{digits[2:]}"
        return ""

    for lab, piv in majors:
        if floor and str(lab) == floor:
            md = _stamp(piv)
            break
    if not md:
        for _lab, piv in majors:
            digits = "".join(ch for ch in str(getattr(piv, "date_str", "") or "") if ch.isdigit())
            if len(digits) >= 8:
                md = f"{digits[4:6]}/{digits[6:8]}"
                break
            if len(digits) == 4:
                md = f"{digits[:2]}/{digits[2:]}"
                break
    if not md:
        return ""
    return f"反彈結構失效線 {fmt_px(inv)} ({md})"


def _bounce_floor_key(majors: Any) -> Optional[str]:
    """底部 A-B-C：A 前一個轉折＝前段修正落底點（反彈結構失效線）。"""
    keys = [str(k) for k, _ in (majors or [])]
    if "A" in keys and keys.index("A") >= 1:
        return keys[keys.index("A") - 1]
    return None


_INSET_EXT = 3


def _inset_trigger_word(mark: float, price: float, rising: bool) -> str:
    """現價上方的目標寫過、上方的壓力寫壓；現價下方的支撐／失效寫破。"""
    if mark > price * 1.001:
        return "過" if rising else "壓"
    return "破"


def _future_target_caption(res: Any, price: float) -> str:
    """未來推演只留波浪名稱與價位，不把未來軸換成日期。"""
    key = ""
    best = 1e18
    for raw_key, raw_val in (getattr(res, "targets", None) or {}).items():
        try:
            gap = abs(float(raw_val) - float(price))
        except (TypeError, ValueError):
            continue
        if gap < best:
            best = gap
            key = str(raw_key)
    if best > max(abs(float(price)), 1.0) * 0.01:
        key = ""
    key = re.sub(r"20\d{6}", "", key)
    key = re.sub(r"\d{1,2}/\d{1,2}", "", key).strip(" _-|")
    hit = re.search(r"\(([0-9])\)|W([0-9])", key)
    if hit:
        return f"預期({hit.group(1) or hit.group(2)})目標 {fmt_px(price)}"
    if key:
        return f"預期{key}目標 {fmt_px(price)}"
    return f"預期目標 {fmt_px(price)}"


def _inset_scenario_arrows(ax_in: Any, dual: Any, price: float, m: int, y_lo: float, y_hi: float, vol_hi: Optional[float] = None, res: Any = None) -> List[Any]:
    """觸發字只畫在該價位自己的水平線上。超出放大鏡 Y 軸就不畫，不借別條線。"""
    from dual_scenario import live_targets

    pad = (y_hi - y_lo) * 0.03
    seen: List[float] = []
    labels: List[Any] = []
    right_pad = max(_INSET_XLIM_PAD, m * 0.28)
    right_x = float(m - 1)
    drawn_up = None
    fig_in = ax_in.figure
    branches = [(dual.primary, (m - 1) + right_pad * 0.50)]
    if fig_in.get_figheight() <= fig_in.get_figwidth():
        branches.append((dual.alternate, (m - 1) + right_pad * 0.42))
    for br, x1 in branches:
        tgts = live_targets(br, price)
        if not tgts:
            continue
        if drawn_up is not None and bool(br.rising) == drawn_up:
            continue
        drawn_up = bool(br.rising)
        y0 = price if br.role == "PRIMARY" else float(dual.pivot_price)
        mark = float(tgts[0] if br.role == "PRIMARY" else (getattr(br, "next_defense", None) or tgts[0]))
        if y_lo + pad <= y0 <= y_hi - pad and y_lo + pad <= float(tgts[0]) <= y_hi - pad:
            ax_in.annotate(
                "", xy=(x1, float(tgts[0])), xytext=(m - 0.6, y0), zorder=8,
                arrowprops=dict(arrowstyle="-|>", color=br.arrow_color, lw=1.6, ls="--", mutation_scale=12),
            )
        if not (y_lo + pad <= mark <= y_hi - pad):
            continue
        if any(abs(mark - old) <= max(abs(mark), 1.0) * 0.004 for old in seen):
            continue
        seen.append(mark)
        rising = bool(getattr(br, "rising", True))
        if rising and mark > price * 1.001:
            caption = _future_target_caption(res, mark)
        else:
            caption = f"{_inset_trigger_word(mark, price, rising)}{fmt_px(mark)}"
        merged = False
        for old in list(ax_in.texts):
            locked = getattr(old, "_wayne_price", None)
            if locked is None:
                continue
            if abs(float(locked) - float(mark)) > max(abs(float(mark)), 1.0) * 0.005:
                continue
            prev = str(old.get_text() or "")
            from chart_audit import _merge_name

            extra = _merge_name(caption)
            if extra and extra not in prev and not prev.startswith("轉"):
                old.set_text(f"{prev}｜{extra}")
            merged = True
            break
        if merged:
            continue
        lab = ax_in.text(
            right_x, mark, caption, color=br.arrow_color, fontsize=8,
            fontweight="bold", ha="right", va="center",
            zorder=9, clip_on=False,
        )
        _lock_price(lab, mark)
        labels.append(lab)
    return labels


def _snap_inset_extreme(bars, k: int, kind: str, price: float):
    """當天最高那根的高點標籤用官方日高，避免 12/11 仍寫 710。"""
    if not bars or not 0 <= int(k) < len(bars) or kind != "H":
        return k, price
    day = bars[int(k)][0][:8]
    same = [i for i, b in enumerate(bars) if b[0][:8] == day]
    if not same:
        return k, price
    top = max(same, key=lambda i: bars[i][2])
    hi = float(bars[top][2])
    if int(k) == top or abs(float(price) - hi) <= max(hi * 0.025, 1.0):
        return top, hi
    return k, price


def _paint_inset_w4_detail(ax_in, bars, res, df, n_all: int) -> bool:
    """第4浪放大鏡用分 K 轉折串接，不再把日 K 粗轉折畫成直線。"""
    from elliott_wave_engine import WAVE_COLORS

    w4 = getattr(res, "wave4_state", None)
    if w4 is None or not getattr(w4, "subs", None) or not bars:
        return False
    named = []
    for lab, piv in res.major_pivots or []:
        if str(lab).startswith("(3"):
            named.append((int(piv.idx), float(piv.price), "(3)", "H"))
            break
    for lab, piv in w4.subs:
        named.append((int(piv.idx), float(piv.price), str(lab), str(getattr(piv, "kind", "") or "L")))
    last_day = bars[-1][0][:8]
    rebound = max((i for i, b in enumerate(bars) if b[0][:8] == last_day), key=lambda i: bars[i][2], default=None)

    def _k(idx: int, kind: str):
        if not 0 <= idx < n_all:
            return None
        day = _ymd8(df["date"].iloc[idx])
        cand = [i for i, b in enumerate(bars) if b[0][:8] == day]
        if not cand:
            return None
        return max(cand, key=lambda i: bars[i][2]) if kind == "H" else min(cand, key=lambda i: bars[i][3])

    anchors = []
    for idx, price, lab, kind in named:
        k = _k(idx, kind)
        if k is None:
            continue
        anchors.append((k, float(price), lab))
    if rebound is not None:
        p3 = next((px for _i, px, lab, _k in named if str(lab).startswith("(3)")), None)
        rh = float(bars[rebound][2])
        last_c = float(bars[-1][4])
        if p3 is not None and rh > float(p3):
            held = last_c > float(p3)
            anchors.append((rebound, rh, "突破(3)" if held else "假突破(3)"))
    anchors.sort(key=lambda t: t[0])
    dedup = []
    for item in anchors:
        if dedup and dedup[-1][0] == item[0]:
            if item[2] != "反彈":
                dedup[-1] = item
            continue
        dedup.append(item)
    anchors = dedup
    if len(anchors) > 5:
        ranked = sorted(range(len(anchors)), key=lambda i: abs(anchors[i][1] - anchors[max(0, i - 1)][1]), reverse=True)
        keep = {0, len(anchors) - 1}
        for i in ranked:
            keep.add(i)
            if len(keep) >= 5:
                break
        anchors = [anchors[i] for i in sorted(keep)]
    if len(anchors) < 2:
        return False
    path = [anchors[0][:2]]
    for (_ka, _ya, _la), (kb, yb, _lb) in zip(anchors, anchors[1:]):
        path.append((kb, yb))
    slim = [path[0]]
    for x, y in path[1:]:
        if abs(x - slim[-1][0]) < 1 and abs(y - slim[-1][1]) < 0.4:
            continue
        slim.append((x, y))
    if bars and slim[-1][0] < len(bars) - 1:
        slim.append((len(bars) - 1, float(bars[-1][4])))
    for (x0, y0), (x1, y1) in zip(slim, slim[1:]):
        up = y1 >= y0
        col = WAVE_COLORS["sub_impulse" if up else "sub_corrective"][0]
        ax_in.plot([x0, x1], [y0, y1], color=col, lw=1.35, ls="--", alpha=0.92, zorder=5)
    for k, y, lab in anchors:
        mm = ""
        if 0 <= k < len(bars) and len(bars[k][0]) >= 8:
            mm = f"{bars[k][0][4:6]}/{bars[k][0][6:8]}"
        kind = "H"
        if 0 <= k < len(bars):
            kind = "H" if abs(y - bars[k][2]) <= abs(y - bars[k][3]) else "L"
        mark = ax_in.text(
            k + 0.45, y, _pivot_mark(_major_text(lab, y, mm, kind)), color="#81d4fa", fontsize=8.0, fontweight="bold",
            ha="left", va="center", zorder=7,
        )
        _lock_price(mark, y)
    return True


def _wave2_abc(subs: Sequence[Any]) -> List[Tuple[str, Any]]:
    """大(2)放大鏡只留時間順序的 a→b→c，用轉折價，不跳號。"""
    named: Dict[str, Any] = {}
    for item in subs or []:
        lab = str(item[0]) if isinstance(item, tuple) and len(item) == 2 else ""
        piv = item[1] if isinstance(item, tuple) and len(item) == 2 else item
        key = lab.lower().replace("２", "2")
        if key in ("2-a", "a", "2-b", "b", "2-c", "c"):
            named[key[-1]] = piv
    if {"a", "b", "c"} <= set(named):
        return [("a", named["a"]), ("b", named["b"]), ("c", named["c"])]
    rows = []
    for item in subs or []:
        if isinstance(item, tuple) and len(item) == 2:
            rows.append(item[1])
        else:
            rows.append(item)
    highs = [p for p in rows if str(getattr(p, "kind", "")) == "H"]
    lows = [p for p in rows if str(getattr(p, "kind", "")) == "L"]
    if not highs or len(lows) < 2:
        picked = sorted(rows, key=lambda p: int(getattr(p, "idx", 0)))[:3]
        return [(lab, p) for lab, p in zip("abc", picked)]
    b = max(highs, key=lambda p: float(getattr(p, "price", 0) or 0))
    left = [p for p in lows if int(getattr(p, "idx", 0)) < int(getattr(b, "idx", 0))]
    right = [p for p in lows if int(getattr(p, "idx", 0)) > int(getattr(b, "idx", 0))]
    if not left or not right:
        picked = sorted(rows, key=lambda p: int(getattr(p, "idx", 0)))[:3]
        return [(lab, p) for lab, p in zip("abc", picked)]
    a = min(left, key=lambda p: float(getattr(p, "price", 0) or 0))
    c = min(right, key=lambda p: float(getattr(p, "price", 0) or 0))
    return [("a", a), ("b", b), ("c", c)]


def _cap_inset_cores(pts: Sequence[Tuple[int, float, str, str]], limit: int = 5) -> List[Tuple[int, float, str, str]]:
    """放大鏡只留主脈動，最多 5 個結構點。"""
    rows = list(pts)
    if len(rows) <= limit:
        return rows
    score = []
    for i, row in enumerate(rows):
        prev = rows[i - 1][1] if i else row[1]
        score.append((abs(row[1] - prev), i))
    keep = {0, len(rows) - 1}
    for _mag, i in sorted(score, reverse=True):
        keep.add(i)
        if len(keep) >= limit:
            break
    return [rows[i] for i in sorted(keep)]


def _paint_inset_60m(ax_in, df, res, active, bars, n_all: int) -> None:
    """60分K放大鏡：現況浪子浪（日K轉折對到 60分K極值）；無現況浪改畫 60分K 高低轉折（只標價、不編浪號）。"""
    import re

    from elliott_wave_engine import WAVE_COLORS

    face0 = getattr(res, "face", None) or {}
    live_bar = face0.get("live_bar")
    if live_bar:
        bars = list(bars)
        if not bars or str(bars[-1][0]) != str(live_bar[0]):
            bars.append(tuple(live_bar))
        else:
            bars[-1] = tuple(live_bar)
    ax_in._wayne_bars = bars
    prev_day = ""
    for i, b in enumerate(bars):
        day = str(b[0])[:8]
        if prev_day and day != prev_day:
            ax_in.axvline(i - 0.5, color="#94a3b8", lw=0.9, ls=":", zorder=2)
        prev_day = day
    _layout_candles(
        ax_in, [b[1] for b in bars], [b[2] for b in bars], [b[3] for b in bars], [b[4] for b in bars],
        width=0.55, lw=0.8,
    )
    m = len(bars)
    hi = max(b[2] for b in bars)
    lo = min(b[3] for b in bars)

    def _k_day(idx: int, want_hi: bool) -> Optional[int]:
        try:
            i = int(idx)
        except (TypeError, ValueError):
            return None
        day = _ymd8(df["date"].iloc[i]) if 0 <= i < n_all else ""
        cand = [i for i, b in enumerate(bars) if b[0][:8] == day]
        if not cand:
            return None
        return max(cand, key=lambda i: bars[i][2]) if want_hi else min(cand, key=lambda i: bars[i][3])

    pts: List[Tuple[int, float, str, str]] = []
    exp_c = None
    is_bounce = res.mode == "BOTTOM_ABC_BOUNCE"
    if is_bounce:
        majors = dict((str(lab), p) for lab, p in (res.major_pivots or []))
        for key, lab in ((_bounce_floor_key(res.major_pivots), "失效"), ("A", "A"), ("B", "B")):
            piv = majors.get(key)
            if piv is None:
                continue
            k = _k_day(piv.idx, piv.kind == "H")
            if k is None:
                continue
            y = float(getattr(piv, "price", 0) or 0)
            digits = "".join(ch for ch in str(getattr(piv, "date_str", "") or "") if ch.isdigit())
            mm = f"{digits[4:6]}/{digits[6:8]}" if len(digits) >= 8 else ""
            pts.append((k, y, piv.kind, _major_text(str(lab), y, mm, str(getattr(piv, "kind", "") or ""))))
        if active is not None:
            for lab, piv in list(getattr(active, "sub_waves", None) or []):
                if not str(lab).startswith("b-"):
                    continue
                k = _k_day(piv.idx, piv.kind == "H")
                if k is None:
                    continue
                y = float(getattr(piv, "price", 0) or 0)
                digits = "".join(ch for ch in str(getattr(piv, "date_str", "") or "") if ch.isdigit())
                mm = f"{digits[4:6]}/{digits[6:8]}" if len(digits) >= 8 else ""
                pts.append((k, y, piv.kind, _major_text(str(lab), y, mm, str(getattr(piv, "kind", "") or ""))))
    elif res.mode == "MAJOR_WAVE2_PULLBACK" and active is not None:
        for lab, piv in [("大(1)頂", active.start_piv)] + list(_wave2_abc(list(active.sub_waves or []))):
            k = _k_day(piv.idx, piv.kind == "H")
            if k is None:
                continue
            mm = f"{bars[k][0][4:6]}/{bars[k][0][6:8]}" if len(bars[k][0]) >= 8 else ""
            y = float(getattr(piv, "price", 0) or 0) or (bars[k][2] if piv.kind == "H" else bars[k][3])
            pts.append((k, y, piv.kind, _major_text(str(lab), y, mm, str(getattr(piv, "kind", "") or ""))))
    elif active is not None:
        start_lab = "大(1)頂" if res.mode == "MAJOR_WAVE2_PULLBACK" else "起點"
        for lab, p in [] if res.mode == "MAJOR_WAVE2_PULLBACK" else (res.major_pivots or []):
            mt = re.match(r"\([0-9A-Za-z]+\)|[0-9A-Za-z]+", str(lab))
            if p.idx == active.start_piv.idx and mt:
                start_lab = mt.group(0)
                break
        for lab, piv in [(start_lab, active.start_piv)] + list(active.sub_waves):
            k = _k_day(piv.idx, piv.kind == "H")
            if k is None:
                continue
            short = str(lab) if lab == start_lab or str(lab).startswith("(") else str(lab).split("(")[0]
            mm = f"{bars[k][0][4:6]}/{bars[k][0][6:8]}" if len(bars[k][0]) >= 8 else ""
            y = bars[k][2] if piv.kind == "H" else bars[k][3]
            pts.append((k, y, piv.kind, _major_text(short, float(piv.price), mm, str(getattr(piv, "kind", "") or ""))))
    if (
        getattr(res, "chart_pattern", None) is not None
        and res.mode not in ("BOTTOM_ABC_BOUNCE", "MAJOR_WAVE2_PULLBACK")
    ):
        pts = []
    pts = _cap_inset_cores(pts, 8 if is_bounce else 5)
    detailed = _paint_inset_w4_detail(ax_in, bars, res, df, n_all)
    if pts and not detailed:
        for (ka, ya, _, _), (kb, yb, _, tb) in zip(pts, pts[1:]):
            role = "sub_impulse" if _leg_role(tb.split("\n")[0]) == "impulse" else "sub_corrective"
            col, lw = WAVE_COLORS[role]
            ax_in.plot([ka, kb], [ya, yb], color=col, lw=lw + 0.5, zorder=5)
        if is_bounce and getattr(res, "dual_scenario", None) is None:
            kb, yb = pts[-1][0], pts[-1][1]
            y_end = yb + (hi - yb) * 0.55
            ax_in.annotate(
                "", xy=(m - 0.5, y_end), xytext=(kb, yb),
                arrowprops=dict(arrowstyle="->", color="#a5b4fc", lw=1.3, ls="--"), zorder=7,
            )
            exp_c = ax_in.text(m - 1.5, y_end + (hi - lo) * 0.04, "預期C", color="#a5b4fc", fontsize=8.8,
                               fontweight="bold", ha="right", va="bottom", zorder=7)
    t_idx = {b[0]: i for i, b in enumerate(bars)}
    zz = [(t_idx[z["t"]], float(z["price"]), z["kind"]) for z in (getattr(res, "zz60", None) or []) if z["t"] in t_idx]
    used = [(t_idx[z["t"]], float(z["price"]), z["kind"]) for z in (getattr(res, "zz60_used", None) or []) if z["t"] in t_idx]
    zz_pts = []
    if bars and not detailed:
        from wave_confirm_60m import core_swings

        swing_src = [
            {"t": b[0], "o": b[1], "h": b[2], "l": b[3], "c": b[4], "v": 1}
            for b in bars
        ]
        for sw in core_swings(swing_src):
            k = int(sw["i"])
            if 0 <= k < len(bars):
                zz_pts.append((k, float(sw["price"]), str(sw["kind"]), str(sw["label"])))
        if getattr(res, "chart_pattern", None) is None:
            from elliott_wave_engine import fmt_px as _px

            for u in (getattr(res, "zz60_used", None) or []):
                stamp = str(u.get("t") or "")
                if stamp not in t_idx:
                    continue
                px = float(u.get("price") or 0)
                if any(abs(px - p[1]) <= max(abs(px), 1.0) * 0.004 for p in zz_pts):
                    continue
                zz_pts.append((t_idx[stamp], px, str(u.get("kind") or "L"), f"波 {_px(px)}"))
        if len(zz_pts) >= 2:
            ax_in.plot(
                [p[0] for p in zz_pts], [p[1] for p in zz_pts],
                color="#c4b5fd", lw=1.4, zorder=5,
            )
    if pts and not detailed:
        ax_in.scatter([p[0] for p in pts], [p[1] for p in pts], color="#e5e7eb", s=16, zorder=6)
    span = (hi - lo) or 1.0
    w4 = getattr(res, "wave4_state", None)
    wave_no = str(getattr(active, "wave_name", "") or "")
    from chart_audit import defense_price as _inset_defense

    trail = _inset_defense(res) or None
    def_merged = False
    line_labels: List[Any] = []
    if w4 is not None and active is not None and "現況" in wave_no and "4" in wave_no and not is_bounce:
        if w4.state == "STATE_B_TRUNCATED_C" and w4.confirm_price:
            cp = float(w4.confirm_price)
            def_merged = trail is not None and abs(trail - cp) <= cp * _SAME_LEVEL_PCT
            head = "4-b已帶量站上" if w4.label == "失敗C確認" else "4-b確認"
            ax_in.axhline(cp, color="#facc15", ls="--", lw=1.1, zorder=4)
            guide_txt = f"4-b＝防守 {fmt_px(cp)}" if def_merged else f"{head} {fmt_px(cp)}"
            guide = ax_in.text(
                0.02, cp, guide_txt,
                color="#E7C98A", fontsize=8.2, fontweight="bold", va="center", ha="left",
                transform=ax_in.get_yaxis_transform(), zorder=12, clip_on=False,
                bbox=dict(boxstyle="square,pad=0.18", facecolor="#0b0e14", edgecolor="none", alpha=1.0)
                if "防守" in guide_txt else None,
            )
            _lock_price(guide, cp)
            line_labels.append(guide)
        elif w4.state == "STATE_C_TRIANGLE" and getattr(w4, "upper60", None) and getattr(w4, "lower60", None):
            t_pos = {b[0]: i for i, b in enumerate(bars)}
            for (t0, y0), (t1, y1) in (w4.upper60, w4.lower60):
                k0, k1 = t_pos.get(t0), t_pos.get(t1)
                if k0 is None or k1 is None or k1 == k0:
                    continue
                slope = (y1 - y0) / (k1 - k0)
                x_end = m - 1 + _INSET_EXT
                ax_in.plot([k0, x_end], [y0, y0 + slope * (x_end - k0)], color="#facc15", ls="--", lw=1.0, zorder=4)
        elif w4.state == "STATE_C_TRIANGLE" and w4.upper_line and w4.lower_line:
            for line, hi_side in ((w4.upper_line, True), (w4.lower_line, False)):
                (i0, y0), (i1, y1) = line
                k0, k1 = _k_day(i0, hi_side), _k_day(i1, hi_side)
                if k0 is None or k1 is None or k1 == k0:
                    continue
                slope = (y1 - y0) / (k1 - k0)
                x_end = m - 1 + _INSET_EXT
                ax_in.plot([k0, x_end], [y0, y0 + slope * (x_end - k0)], color="#facc15", ls="--", lw=1.0, zorder=4)
    shown: List[Tuple[int, float, str]] = []
    price_labels: List[Any] = []
    merged_pts = []
    for item in (([] if detailed else pts) + zz_pts):
        day = bars[item[0]][0][:8] if bars and 0 <= item[0] < len(bars) else ""
        hit = next((
            j for j, old in enumerate(merged_pts)
            if day and bars[old[0]][0][:8] == day and abs(item[1] - old[1]) <= max(abs(item[1]), 1.0) * 0.015
        ), None)
        waved = any(tok in item[3] for tok in ("(", "（", "A", "B", "左", "右", "頸", "b-", "4-"))
        if hit is None:
            merged_pts.append(item)
        elif waved and not any(tok in merged_pts[hit][3] for tok in ("(", "（", "A", "B", "左", "右", "頸", "b-", "4-")):
            merged_pts[hit] = item
    for k, y, kind, text in merged_pts:
        struct = "\n" in text
        price_txt = text.split("\n")[-1]
        up = kind == "H"
        clash = [t0 for k0, y0, t0 in shown if abs(k - k0) < 4 and abs(y - y0) < span * 0.12]
        floor = min(float(b[3]) for b in bars) if bars else y
        keep_floor = kind == "L" and abs(y - floor) <= max(abs(floor), 1.0) * 0.004
        if clash and (struct or price_txt in clash) and not keep_floor and not str(text).startswith("波 "):
            continue
        if not struct and price_txt in [t0 for _, _, t0 in shown]:
            continue
        marked = _pivot_mark(text)
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", marked.strip()):
            continue
        shown.append((k, y, price_txt))
        ax_in.scatter([k], [y], color="#e5e7eb", s=14, zorder=6)
        fs = 11
        half = _disp_w(max(text.split("\n"), key=_disp_w)) * fs / 72 / 2 * (m + 1) / (_INSET_RECT[2] * 16)
        ha, kx = "center", float(k)
        if k + half > m - 0.4:
            ha, kx = "right", k + 0.4
        elif k - half < -0.6:
            ha, kx = "left", k - 0.4
        piv = ax_in.text(
            kx, y, marked, color="#F8FAFC",
            fontsize=fs, fontweight="bold", ha=ha, va="bottom" if up else "top",
            zorder=7, linespacing=1.25,
            bbox=dict(boxstyle="round,pad=0.16", facecolor="#121824", edgecolor="#E7C98A", lw=0.7, alpha=0.92),
        )
        _lock_price(piv, y)
        price_labels.append(piv)
    for i, lab in enumerate(price_labels):
        _dodge_text_clear(ax_in, lab, price_labels[:i], pad_px=2, down=(lab.get_va() == "top"))
    y_lo, y_hi = lo - span * 0.22, hi + span * 0.34
    guides: List[Tuple[float, str, str]] = []
    zone = getattr(res, "vol_zone", None)
    if zone and len(zone) >= 3 and bars:
        vlo, vhi = float(zone[1]), float(zone[2])
        band_lo, band_hi = min(vlo, vhi), max(vlo, vhi)
        try:
            vis_lo = min(float(b[3]) for b in bars)
            vis_hi = max(float(b[2]) for b in bars)
        except (TypeError, ValueError, IndexError):
            vis_lo, vis_hi = lo, hi
        if band_hi >= vis_lo and band_lo <= vis_hi:
            span_art = ax_in.axhspan(band_lo, band_hi, color="#A78BFA", alpha=0.28, zorder=1)
            ax_in._wayne_vol_band = (band_lo, band_hi, span_art)
    if trail is not None and not def_merged:
        guides.append((float(trail), f"防守 {fmt_px(trail)}", _DEF_YELLOW))
    neck_px = 0.0
    cp_neck = getattr(res, "chart_pattern", None)
    if cp_neck is not None:
        try:
            neck_px = float(getattr(cp_neck, "neck", 0) or 0)
        except (TypeError, ValueError):
            neck_px = 0.0
    if neck_px > 0 and not any(abs(neck_px - gy) <= max(abs(gy), 1.0) * 0.006 for gy, _t, _c in guides):
        guides.append((neck_px, f"頸線 {fmt_px(neck_px)}", "#fdba74"))
    for lab in price_labels:
        raw = str(lab.get_text())
        if not any(k in raw for k in ("失效", "防守", "分界", "頸")):
            continue
        nums = re.findall(r"[0-9]+(?:\.[0-9]+)?", raw)
        if not nums:
            continue
        px = float(nums[-1])
        if any(abs(px - gy) <= max(abs(gy), 1.0) * 0.006 for gy, _t, _c in guides):
            lab.set_visible(False)
            lab.set_text("")
    placed_guide_y: List[float] = []
    for yv, txt, col in guides:
        if not (lo - span * 0.6) <= yv <= (hi + span * 0.6):
            continue
        y_draw = yv
        placed_guide_y.append(y_draw)
        y_lo, y_hi = min(y_lo, yv - span * 0.08), max(y_hi, yv + span * 0.08)
        if (
            trail is not None and abs(float(yv) - float(trail)) <= max(abs(float(trail)), 1.0) * 0.004
            and "防守" not in str(txt)
        ):
            txt = f"防守 {fmt_px(trail)}"
        ax_in.axhline(yv, color=col, ls="--", lw=1.2, zorder=4)
        cover = "防守" in str(txt)
        if cover:
            for lab, piv in (getattr(res, "major_pivots", None) or []):
                if not str(lab).startswith("B"):
                    continue
                try:
                    b_px = float(getattr(piv, "price", 0) or 0)
                except (TypeError, ValueError):
                    continue
                if abs(b_px - float(yv)) <= max(abs(b_px), 1.0) * 0.004:
                    txt = f"防守｜B底 {fmt_px(float(yv))}"
                    break
        guide = ax_in.text(
            0.02, y_draw, txt, color="#F8E7B5" if cover else col, fontsize=11 if cover else 8.2,
            fontweight="bold",
            va="center", ha="left", transform=ax_in.get_yaxis_transform(),
            zorder=12 if cover else 8, clip_on=False,
            bbox=dict(
                boxstyle="round,pad=0.18", facecolor="#0b0e14",
                edgecolor=_DEF_YELLOW if cover else "none", lw=1.1, alpha=1.0,
            ) if cover else None,
        )
        _lock_price(guide, yv)
        line_labels.append(guide)
    face_px = (getattr(res, "face", None) or {}).get("live_px")
    bar_px = 0.0
    if bars:
        try:
            bar_px = float(bars[-1][4])
        except (TypeError, ValueError, IndexError):
            bar_px = 0.0
    live_px = face_px or bar_px
    emerging_settled = (not face_px) and (
        getattr(res, "open_is_ref", False) or getattr(res, "quote_basis", "") == "emerging"
    )
    if emerging_settled and df is not None and not getattr(df, "empty", True):
        try:
            official_close = float(df["close"].iloc[-1])
        except (TypeError, ValueError, IndexError, KeyError):
            official_close = 0.0
        if official_close > 0:
            live_px = official_close
    if not live_px and bars:
        live_px = bars[-1][4]
    if live_px:
        y_lo = min(y_lo, float(live_px) - span * 0.14)
        y_hi = max(y_hi, float(live_px) + span * 0.16)
    ax_in.set_ylim(y_lo, y_hi)
    band = getattr(ax_in, "_wayne_vol_band", None)
    if band:
        y0, y1 = ax_in.get_ylim()
        lo_y, hi_y = (y0, y1) if y0 <= y1 else (y1, y0)
        span_y = max(hi_y - lo_y, 1e-9)
        overlap = min(float(band[1]), hi_y) - max(float(band[0]), lo_y)
        if overlap >= span_y * 0.08:
            mid = (max(float(band[0]), lo_y) + min(float(band[1]), hi_y)) / 2.0
            _tag_span(ax_in, mid, "爆量區", "#C4B5FD")
        else:
            band[2].set_visible(False)
    if live_px:
        ax_in.axhline(float(live_px), color="#f8fafc", lw=1.0, zorder=6)
        face_in = getattr(res, "face", None) or {}
        inv_px = getattr(res, "invalidation_price", None)
        bound = face_in.get("boundary")
        dist = ""
        from intraday_dual_track import level_gap_pct

        named: List[Tuple[str, float]] = []
        for yv, txt, _col in guides:
            head = str(txt).split()[0] if txt else "線"
            named.append((f"距{head}", float(yv)))
        if inv_px:
            named.append(("距失效", float(inv_px)))
        cp_in = getattr(res, "chart_pattern", None)
        neck_in = float(getattr(cp_in, "neck", 0) or 0) if cp_in is not None else 0.0
        if neck_in:
            named.append(("距頸線", neck_in))
        y_off = span * 0.12
        shared_px = 0.0
        if named:
            label, basis = min(named, key=lambda t: abs(float(live_px) - t[1]))
            prior_low = 0.0
            for _lab, piv in (getattr(res, "major_pivots", None) or []):
                pv = float(getattr(piv, "price", 0) or 0)
                if str(getattr(piv, "kind", "")) == "L" and 0 < pv < float(live_px):
                    prior_low = max(prior_low, pv)
            if prior_low:
                named.append(("距前低", prior_low))
            bear_impulse = str(getattr(res, "mode", "")) == "IMPULSE_BEAR"
            if neck_in and float(live_px) < float(neck_in) and not bear_impulse:
                label, basis = "距頸線", neck_in
                y_off = span * 0.22
            elif bear_impulse and prior_low:
                label, basis = "距前低", prior_low
                y_off = span * 0.16
            elif inv_px and float(live_px) < float(inv_px) * 0.999 and not (
                prior_low and abs(level_gap_pct(live_px, float(inv_px))) > 15
            ):
                label, basis = "距失效", float(inv_px)
                y_off = span * 0.32
            elif neck_in and abs(basis - neck_in) <= max(abs(neck_in), 1.0) * 0.004:
                label = "距頸線"
            elif str(getattr(res, "mode", "")) == "MAJOR_WAVE2_PULLBACK" and "轉強" in label:
                label = "距轉強"
            defense = float(((face_in.get("audit") or {}).get("defense")) or 0)
            if bear_impulse:
                from chart_audit import _wave3_low

                w3 = _wave3_low(res)
                if w3:
                    label, basis = "距前低", w3
            elif defense > 0:
                label, basis = "距防守", defense
            from chart_audit import defense_price as _shared_defense

            shared_px = _shared_defense(res)
            if shared_px > 0:
                label, basis = "距防守", shared_px
            gap_txt = f"{level_gap_pct(live_px, basis):+.1f}%"
            dist = f" {label} {gap_txt}" if label == "距防守" else f" {label} {fmt_px(basis)} {gap_txt}"
        audit_in = face_in.get("audit") or {}
        broken = float(audit_in.get("broken_defense") or 0)
        if str(audit_in.get("level") or "") == "L2" and broken > float(live_px) and shared_px <= 0:
            dist = f" 破原防守 {level_gap_pct(live_px, broken):+.1f}%"
        right_pad = max(_INSET_XLIM_PAD, m * 0.22)
        portrait_now = ax_in.figure.get_figheight() > ax_in.figure.get_figwidth()
        live_txt = f"現價 {fmt_px(live_px)}" if portrait_now else f"現價 {fmt_px(live_px)}{dist}"
        live_lbl = ax_in.text(
            1.02 if portrait_now else 0.02, float(live_px), live_txt, color="#f8fafc",
            fontsize=11 if portrait_now else 8,
            fontweight="bold", ha="left", va="center" if portrait_now else "bottom", zorder=5.5, clip_on=False,
            transform=ax_in.get_yaxis_transform(),
            bbox=dict(boxstyle="round,pad=0.18", facecolor="#121824", edgecolor="#334155",
                      alpha=0.92 if portrait_now else 0.85),
        )
        live_lbl._wayne_lock_y = float(live_px)
    dual = getattr(res, "dual_scenario", None)
    right_pad = max(_INSET_XLIM_PAD, m * 0.22)
    ax_in.set_xlim(-1.0, (m - 1) + right_pad)
    if dual is not None:
        _zone = getattr(res, "vol_zone", None)
        _vhi = float(_zone[2]) if _zone and len(_zone) >= 3 else None
        price_labels.extend(_inset_scenario_arrows(
            ax_in, dual, float(live_px or bars[-1][4]), m, y_lo, y_hi, _vhi, res,
        ))
    for _pass in range(4):
        for i, t in enumerate(price_labels):
            _dodge_text_bars(ax_in, t, bars)
            _dodge_text_clear(ax_in, t, price_labels[:i] + price_labels[i + 1:] + line_labels, down=t.get_va() == "top")
        for i, t in enumerate(line_labels):
            _dodge_text_bars(ax_in, t, bars)
            _dodge_text_clear(ax_in, t, price_labels + line_labels[:i] + line_labels[i + 1:], down=t.get_va() == "top")
    if exp_c is not None:
        _dodge_text_bars(ax_in, exp_c, bars)
    if exp_c is not None and price_labels:
        _dodge_text_clear(ax_in, exp_c, price_labels)
    _clamp_inset_texts(ax_in, [t for t in price_labels + line_labels if t.get_visible()])
    day_first: List[int] = []
    seen = set()
    for i, b in enumerate(bars):
        d = b[0][:8]
        if d not in seen:
            seen.add(d)
            day_first.append(i)
    day_first = _spaced_ticks(day_first, len(bars), 4)
    ax_in.set_xticks(day_first)
    _inset_tick = 10.5 if ax_in.figure.get_figheight() > ax_in.figure.get_figwidth() else 8
    ax_in.set_xticklabels(
        [f"{bars[i][0][4:6]}/{bars[i][0][6:8]}" for i in day_first],
        fontsize=_inset_tick, color="#B8C4D4",
    )
    if ax_in.figure.get_figheight() > ax_in.figure.get_figwidth():
        ax_in.tick_params(axis="x", pad=1, length=0)
        labels = list(ax_in.get_xticklabels())
        for i, lab in enumerate(labels):
            lab.set_va("top")
            lab.set_clip_on(False)
            lab.set_ha("left" if i == 0 else ("right" if i == len(labels) - 1 else "center"))
    ax_in.tick_params(axis="y", colors="#B8C4D4", labelsize=_inset_tick)
    ax_in.yaxis.tick_right()
    from matplotlib.ticker import MultipleLocator

    y0, y1 = ax_in.get_ylim()
    lo_y, hi_y = (y0, y1) if y0 <= y1 else (y1, y0)
    if lo > 0 and lo_y < 0:
        ax_in.set_ylim(0, hi_y)
        lo_y = 0
    span_y = max(hi_y - lo_y, 1.0)
    step = 10.0 if span_y < 80 else (25.0 if span_y < 200 else 50.0)
    ax_in.yaxis.set_major_locator(MultipleLocator(step))
    ax_in.grid(True, color=_LAYOUT_GRID, ls=":", lw=0.4, alpha=0.10)


def _card_progress(res: Any, vm: Any, field: str, fallback: str) -> str:
    """過了大(3)頂或爆量區間模式，卡片不再寫已走過的第 4 浪字。"""
    from scenario_view_model import passed_major_three

    text = str(getattr(vm, field, "") or "") or fallback
    price = float(getattr(vm, "last_close", 0) or 0)
    if str(getattr(res, "mode", "") or "") == "FALLBACK_VPA":
        if any(w in text for w in ("第4浪", "第1浪", "第4小波", "次級4")):
            return "沿爆量區間觀察，收盤站回上緣再看延伸。非買訊。"
    if passed_major_three(res, price) and any(w in text for w in ("第4小波", "次級4", "次級 4")):
        if field == "subwave_progress":
            return "已過大(3)頂，沿第 5 浪目標。非買訊。"
        return "已過大(3)頂，中途沿第 5 浪目標。非買訊。"
    return text


def _sync_shown_rr(res: Any, ax: Any, price: float) -> None:
    """卡片賺賠比改成主圖真正畫出去的目標與防守，不沿用失效價。"""
    from dataclasses import replace

    from scenario_view_model import painted_rr

    vm = getattr(res, "scenario_view", None)
    tgt = getattr(ax, "_wayne_target", None)
    if vm is None or not tgt:
        return
    try:
        target = float(tgt[0])
    except (TypeError, ValueError, IndexError):
        return
    defense = float(getattr(vm, "defense", 0) or 0)
    res.scenario_view = replace(vm, rr_ratio=painted_rr(price, target, defense))


def _official_change_pct(db_path: str, sid: str, ymd: str, emerging: bool):
    """當日官方漲跌幅。缺欄或查不到就回 None，不准拿別日的數充。"""
    if not db_path or not sid or len(str(ymd)) != 8 or not os.path.isfile(db_path):
        return None
    import sqlite3

    table = "emerging_quotes" if emerging else "daily_quotes"
    try:
        conn = sqlite3.connect(db_path, timeout=10.0)
        try:
            row = conn.execute(
                f"SELECT pct_change FROM {table} WHERE stock_id=? AND replace(date, '-', '')=? LIMIT 1",
                (str(sid), str(ymd)),
            ).fetchone()
        finally:
            conn.close()
    except Exception:
        return None
    if not row or row[0] is None:
        return None
    try:
        val = float(row[0])
    except (TypeError, ValueError):
        return None
    if val != val:
        return None
    return val


def _spaced_ticks(firsts: Sequence[int], m: int, most: int, labels: Optional[Sequence[str]] = None) -> List[int]:
    """頭尾都留。有月份時一個月一格，格子不夠就均勻抽月份，不准只刪掉 11 月。"""
    pts = [int(x) for x in firsts]
    if not pts:
        return []
    if labels and len(labels) == len(pts):
        groups: List[List[Any]] = []
        for idx, lab in zip(pts, labels):
            month = str(lab)[:2]
            if not groups or groups[-1][0] != month:
                groups.append([month, idx])
        groups[-1][1] = pts[-1]
        if len(groups) <= max(int(most), 1):
            chosen = groups
        else:
            # 最後一個月一定留，前一個月也留，其餘往前均勻抽。
            preceding = groups[:-1]
            slots = max(int(most) - 1, 1)
            if len(preceding) <= slots:
                chosen = preceding + [groups[-1]]
            else:
                span = len(preceding) - 1
                idxs = [int(round(span * i / float(slots - 1))) for i in range(slots)] if slots > 1 else [0]
                idxs[0] = 0
                idxs[-1] = span
                chosen = [preceding[i] for i in sorted(set(idxs))] + [groups[-1]]
        picked = [int(g[1]) for g in chosen]
        min_gap = max(1, int(m / float(max(int(most), 1) + 2)))
        kept = [picked[0]]
        for idx in picked[1:]:
            if idx - kept[-1] < min_gap:
                if idx == picked[-1]:
                    kept[-1] = idx
                continue
            kept.append(idx)
        if picked[-1] not in kept:
            kept.append(picked[-1])
        return kept
    if len(pts) <= max(int(most), 1):
        return pts
    slots = max(int(most), 2)
    span = pts[-1] - pts[0]
    if span <= 0:
        return [pts[-1]]
    chosen: List[int] = []
    used = set()
    for i in range(slots):
        want = pts[0] + span * i / float(slots - 1)
        left = [p for p in pts if p not in used]
        if not left:
            break
        pick = min(left, key=lambda p: (abs(p - want), p))
        used.add(pick)
        chosen.append(pick)
    if pts[0] not in used:
        chosen[0] = pts[0]
    if pts[-1] not in chosen:
        chosen[-1] = pts[-1]
    return sorted(set(chosen))


_INSET_MAX_BARS = 60
_INSET_MIN_BARS = 20
_INSET_30M_CAP = 110


def _inset_is_30m(src: Sequence[Dict[str, Any]]) -> bool:
    gaps = []
    for a, b in zip(src, src[1:]):
        ta, tb = str(a.get("t") or ""), str(b.get("t") or "")
        if len(ta) < 12 or len(tb) < 12 or ta[:8] != tb[:8]:
            continue
        gaps.append((int(tb[8:10]) * 60 + int(tb[10:12])) - (int(ta[8:10]) * 60 + int(ta[10:12])))
    if not gaps:
        return False
    med = sorted(gaps)[len(gaps) // 2]
    return med <= 40


def _head_fit(text: str, limit: int = 22) -> str:
    """放大鏡標題含括號最多 24 字，在頓號或｜切開，不切出半截括號。"""
    raw = str(text or "").replace("【", "").replace("】", "")
    if len(raw) <= limit:
        return raw
    cut = raw[:limit]
    if cut.count("（") > cut.count("）"):
        p = cut.rfind("（")
        if p >= 4:
            cut = cut[:p].rstrip("・、｜ ")
    for sep in ("｜", "，", "、", " "):
        p = cut.rfind(sep)
        if p >= 8:
            return cut[:p]
    return cut.rstrip("（")


_STRUCTURE_SHORT = (
    "破底翻", "高檔箱型", "低檔箱型", "空頭推動", "底部ABC",
    "大(2)回撤", "對稱三角", "上升楔形", "三重頂", "W底", "M頭",
)


def _short_structure(name: str) -> str:
    """放大鏡短名只取對照表或括號前的完整詞，不從括號中間切斷。"""
    raw = str(name or "")
    for key in _STRUCTURE_SHORT:
        if key in raw:
            return key
    head = raw.split("（")[0].split("(")[0].strip("・、｜ ")
    return head or "結構觀察"


def _closed_title(text: str) -> str:
    s = str(text or "")
    while s.count("（") > s.count("）"):
        p = s.rfind("（")
        s = (s[:p] if p >= 0 else s).rstrip("・、｜ ")
    return s


def _inset_wave_prefix(res: Any) -> str:
    mode = str(getattr(res, "mode", "") or "")
    cp = getattr(res, "chart_pattern", None)
    name = str(getattr(cp, "name", "") or "") if cp is not None else ""
    if mode == "BOTTOM_ABC_BOUNCE":
        return "底部ABC"
    blob = " ".join(str(x) for x in (getattr(res, "stage_lines", None) or [])[:6])
    if "對稱三角" in name or "三角" in name:
        return "對稱三角"
    if "上升楔" in name:
        return "上升楔形"
    if "旗" in name:
        return "空頭旗型"
    if mode == "FALLBACK_FIB_BOX" or "箱型" in name:
        from face_guard import box_tier

        px = float((getattr(res, "face", None) or {}).get("live_px") or 0)
        if px <= 0 and getattr(res, "df", None) is not None:
            try:
                px = float(res.df["close"].iloc[-1])
            except Exception:
                px = 0.0
        return box_tier(res, px) if px > 0 else "箱型"
    if mode == "IMPULSE_BEAR":
        return "空頭推動"
    if mode == "MAJOR_WAVE2_PULLBACK":
        return "大(2)回撤"
    if getattr(res, "wave4_state", None) is not None or mode == "IMPULSE_BULL":
        return "大(4)"
    return _short_structure(name)


def _inset_headline(res: Any, tf_label: str, wave_no: str) -> str:
    """放大鏡標題保留浪級前綴，盤中事件接在後面。"""
    face = getattr(res, "face", None) or {}
    badge = _closed_title(str((face.get("badge_override") or ("",))[0] or ""))
    prefix = _closed_title(_inset_wave_prefix(res))
    if badge:
        if prefix and "箱型" in prefix and "箱型" in badge and prefix != badge:
            return f"【{tf_label}細浪｜{prefix}】"
        if prefix and (badge.startswith(prefix) or prefix in badge):
            return f"【{tf_label}細浪｜{badge}】"
        return f"【{tf_label}細浪｜{prefix}・{badge}】"
    mode = str(getattr(res, "mode", ""))
    w4 = getattr(res, "wave4_state", None)
    if w4 is not None and str(getattr(w4, "label", "")) == "測底已撤":
        return f"【{tf_label}細浪｜大(4)測底已撤：4-a→4-b平台→待判4-c或轉強】"
    if mode == "BOTTOM_ABC_BOUNCE":
        return f"【{tf_label}細浪｜底部ABC：A→B波(b-a/b-b/b-c)探底】"
    cp = getattr(res, "chart_pattern", None)
    if cp is not None and "頭肩" in str(getattr(cp, "name", "")):
        neck = getattr(cp, "neck", None)
        extra = f"｜待帶量過頸線{fmt_px(neck)}" if neck else ""
        return f"【{tf_label}細浪｜{cp.name}右肩整理{extra}】"
    if cp is not None:
        return f"【{tf_label}細浪｜{cp.name}】"
    if mode == "IMPULSE_BEAR":
        return f"【{tf_label}細浪｜空頭推動：反彈不過失效線才續看，站回才化解】"
    if wave_no:
        return f"【{tf_label}細浪｜大({wave_no})內部轉折】"
    badge = str(getattr(res, "title_badge", "") or "結構觀察")
    return f"【{tf_label}細浪｜{badge}】"


def _inset_window(sub_bars, df, res, active, n_all: int) -> List[Dict[str, Any]]:
    """放大鏡取窗。現況第4浪左緣釘在主浪(3)當日；30 分 K 至少留 110 根，避免切掉起跌。"""
    src = list(sub_bars or [])
    cap = _INSET_30M_CAP if _inset_is_30m(src) else _INSET_MAX_BARS
    if getattr(res, "mode", "") == "BOTTOM_ABC_BOUNCE":
        day = ""
        for lab, piv in (getattr(res, "major_pivots", None) or []):
            if str(lab).startswith("A"):
                day = _ymd8(getattr(piv, "date_str", "") or "")
                if len(day) < 8:
                    try:
                        idx = int(getattr(piv, "idx", -1))
                    except (TypeError, ValueError):
                        idx = -1
                    if 0 <= idx < len(df):
                        day = _ymd8(df["date"].iloc[idx])
                break
        if len(day) == 8:
            first = next((i for i, b in enumerate(src) if str(b.get("t") or "")[:8] >= day), 0)
            src = src[first:]
    wn = str(getattr(active, "wave_name", "") or "") if active is not None else ""
    if "現況" in wn and "4" in wn and res.mode != "BOTTOM_ABC_BOUNCE":
        idx = int(active.start_piv.idx)
        if 0 <= idx < n_all:
            day = _ymd8(df["date"].iloc[idx])
            first = next((i for i, b in enumerate(src) if str(b["t"])[:8] >= day), len(src))
            src = src[max(0, min(first, len(src) - _INSET_MIN_BARS)):]
            cap = max(cap, 110)
    if len(src) > cap:
        src = src[-cap:]
    return src


def _sync_caption_entry(caption: str, res: Any) -> str:
    """破防／處置／空頭的話筒說明跟右欄同一句，不再留舊的高低卡進場句。"""
    vm = getattr(res, "scenario_view", None)
    entry = str(getattr(vm, "entry", "") or "")
    note = "進場仍看" + "高低卡買點"
    text = str(caption or "")
    if not entry or note not in text or "黃金買點" in entry:
        return text
    return text.replace("；" + note, f"；{entry}").replace(note, entry)


def rolling_cadence(market: str, live: bool) -> str:
    """盤中與收盤的滾動應對句。興櫃用 14:55／15:00，其餘用 13:25／13:30。"""
    em = "興櫃" in str(market or "")
    tail, close = ("14:55", "15:00") if em else ("13:25", "13:30")
    if live:
        return f"滾動應對｜盤中觸價先控風控 → {tail} 尾盤看量價收斂 → {close} 收盤確認是否切換劇本"
    return f"滾動應對｜{close} 收盤確認｜量價已定 → 依收盤切換劇本 → 下一交易日開盤再滾動"


def _tidy_down_line(text: str) -> str:
    """往下價位由高到低，防守價改稱支撐價，同一詞不連寫兩次。"""
    raw = str(text or "").replace("守防守價", "守支撐價")
    raw = re.sub(r"(區間消化)(?:\s*[→>]+\s*\1)+", r"\1", raw)
    bits = [b.strip() for b in re.split(r"[；;]", raw) if b.strip()]
    priced = []
    rest = []
    for bit in bits:
        nums = re.findall(r"\d+(?:\.\d+)?", bit)
        if "守" in bit and nums:
            priced.append((float(nums[-1]), bit))
        else:
            rest.append(bit)
    priced.sort(key=lambda item: item[0], reverse=True)
    return "；".join([bit for _px, bit in priced] + rest)


def _strategy_rows(res: Any, panel: Optional[Sequence[Tuple[str, str]]]) -> List[str]:
    from chart_audit import painted_badge

    plan = getattr(res, "plan", None)
    up, down = "—", "—"
    panel_status = ""
    if plan is not None:
        ups = [str(t) for t in (plan.up_lines or []) if "高低卡" not in str(t)]
        up = "；".join(ups[:2]) or "—"
        down = "；".join(str(t) for t in (plan.down_lines or [])[:2]) or "—"
    for key, val in list(panel or []):
        if key in ("警戒", "現況", "狀態") and val:
            panel_status = str(val)
        elif key == "往上" and val:
            up = str(val)
        elif key == "往下" and val:
            down = str(val)
    badge = painted_badge(res) or ()
    badge_title = str(badge[0]) if badge else ""
    if panel_status:
        status = panel_status
    elif badge_title:
        extra = _concrete_alert(
            str(getattr(plan, "alert", "") or "") if plan is not None else "",
            str(getattr(plan, "period", "") or "") if plan is not None else "",
        )
        status = f"{badge_title}｜{extra}" if extra and extra not in badge_title else badge_title
    else:
        status = str(getattr(res, "title_badge", "") or "結構觀察")
        if plan is not None:
            status = str(plan.period or status)
    face = getattr(res, "face", None) or {}
    override = face.get("badge_override") or ()
    broken = 0.0
    try:
        broken = float((face.get("audit") or {}).get("broken_defense") or 0)
    except (TypeError, ValueError):
        broken = 0.0
    if override and "破原防守" in str(override[0]) and broken > 0:
        kept = [part.strip() for part in re.split(r"[；;]", up) if _above_broken(part, broken)]
        up = f"先站回原防守 {fmt_px(broken)} 才解除警戒" + (("；" + "；".join(kept)) if kept else "")
    huang = next((
        str(n) for n in (getattr(res, "stage_lines", None) or [])
        if any(k in str(n) for k in ("量比", "九波", "區間中段"))
    ), "")
    disc = "收盤確認" + (f"｜{huang}" if huang else "")
    vm = getattr(res, "scenario_view", None)
    period = getattr(vm, "period", None) or "週期：日K定大級別 → 分K未齊，只以日K確認轉折"
    entry = getattr(vm, "entry", None) or "進場：依當下浪位；破防守則停"
    if vm is not None and getattr(vm, "defense", None):
        dpx = fmt_px(vm.defense)
        if dpx not in str(down):
            down = f"破 {dpx} 減碼" + (f"；{down}" if down and down != "—" else "")
    rows = [
        period,
        f"現況／警戒：{status}",
        f"往上：{up}",
        f"往下：{_tidy_down_line(down)}",
        f"紀律：{disc}",
        entry,
    ]
    if vm is not None:
        cause = str(getattr(vm, "cause", "") or "")
        if cause:
            rows.insert(1, cause)
        trail = float(getattr(vm, "trailing_stop", 0) or 0)
        rows.append("延伸停利：" + (fmt_px(trail) if trail else "未進延伸浪"))
        if getattr(vm, "midway_plan", ""):
            rows.append(f"中途：{vm.midway_plan}")
        if getattr(vm, "subwave_progress", ""):
            rows.append(f"小波進度：{vm.subwave_progress}")
        if getattr(vm, "bear_note", ""):
            rows.append(f"空頭末段：{vm.bear_note}")
        if getattr(vm, "structure_code", ""):
            rows.append(f"細微波：{vm.structure_code}")
        if getattr(vm, "c_wave_note", ""):
            rows.append(f"C波：{vm.c_wave_note}")
        if getattr(vm, "mtf_resonance", "") or getattr(vm, "rr_ratio", 0):
            rows.append(f"共振：{vm.mtf_resonance} R/R {getattr(vm, 'rr_ratio', 0)}")
        if getattr(vm, "ladder", ""):
            rows.append(f"階梯：{vm.ladder}")
    return [r for r in rows if r]


def _paint_phone_cards(fig, res: Any) -> None:
    """直式下半部：左結構量價、右劇本紀律。標題 13pt、正文 11pt。"""
    from matplotlib.patches import FancyBboxPatch

    from scenario_view_model import portrait_card_rows

    left_rows, right_rows = portrait_card_rows(res)
    boxes = (_PORTRAIT_CARD_L, _PORTRAIT_CARD_R)
    titles = ("結構與量價", "戰術")
    rows = (left_rows, right_rows)
    for (x, y, w, h), title in zip(boxes, titles):
        fig.add_artist(FancyBboxPatch(
            (x, y), w, h, boxstyle="round,pad=0.006,rounding_size=0.008",
            transform=fig.transFigure, facecolor="#121824", edgecolor="#334155", lw=0.8, zorder=5,
        ))
        fig.text(x + 0.012, y + h - 0.010, title, color="#E7C98A", fontsize=13, fontweight="bold", va="top", zorder=7)
    body_pt = 11.0
    natural = body_pt * 1.35 / (float(fig.get_figheight()) * 72.0)
    wrap_w = (boxes[0][2] - 0.028) * float(fig.get_figwidth()) * 72.0 / body_pt * 0.92

    def _write(box: Tuple[float, float, float, float], lines: Sequence[str]) -> None:
        def _one_line(raw: str) -> str:
            text = raw
            while len(text) > 8:
                parts = _wrap_cjk(text, wrap_w) or [text]
                if len(parts) <= 1:
                    return parts[0]
                text = text[:-1].rstrip("，、。； ")
            return text

        packed = [[_one_line(raw)] for raw in lines]
        top = box[1] + box[3] - 0.034
        floor = box[1] + 0.008
        step = natural
        y = top
        x = box[0] + 0.012
        for raw, parts in zip(lines, packed):
            if raw.startswith("結構與位階") and len(parts) > 1:
                wide = _wrap_cjk(raw, wrap_w / 0.92, indent="") or [raw]
                parts = wide if len(wide) == 1 else parts
            for part in parts:
                if y < floor:
                    return
                text = fig.text(x, y, part, color="#F8FAFC", fontsize=body_pt, va="top", zorder=7)
                text._wayne_card = "L" if box[0] < 0.4 else "R"
                y -= step

    _write(boxes[0], rows[0])
    _write(boxes[1], rows[1])


def _paint_strategy_panel(fig, res: Any, panel: Optional[Sequence[Tuple[str, str]]]) -> None:
    """右欄上段：七行精簡策略，不再畫三張劇本大卡與滾動橫幅。"""
    if fig.get_figheight() > fig.get_figwidth():
        _paint_phone_cards(fig, res)
        return
    from matplotlib.lines import Line2D
    from matplotlib.patches import Rectangle

    x, w = _RIGHT_X, _RIGHT_W
    y0, y1 = 0.540, 0.810
    fig.add_artist(Rectangle(
        (x, y0), w, y1 - y0, transform=fig.transFigure,
        facecolor="#121824", edgecolor="none", alpha=0.28, zorder=5, clip_on=False,
    ))
    fig.add_artist(Line2D(
        [x + 0.006, x + 0.006], [y0 + 0.010, y1 - 0.010],
        transform=fig.transFigure, color="#E2E8F0", lw=0.8, alpha=0.8, zorder=6,
    ))
    vm = getattr(res, "scenario_view", None)
    fig.text(
        x + 0.016, y1 - 0.016, f"【近端細微結構：{_tf_word(getattr(vm, 'sub_tf', '') or '')}】",
        color="#E7C98A", fontsize=10.5, fontweight="bold", va="top", zorder=7,
    )
    pieces: List[Tuple[str, str, str, bool]] = []
    for row in _strategy_rows(res, panel):
        if "：" in row:
            pref, body = row.split("：", 1)
            pref = pref + "："
        else:
            pref, body = "", row
        row_col = "#F1F5F9"
        status_row = pref.startswith("現況")
        if status_row:
            if any(k in body for k in ("警戒", "破原防守", "跌破", "跌停", "長黑", "空方")):
                row_col = "#FF5C6C"
            elif any(k in body for k in ("觀察", "深回", "洗盤")):
                row_col = "#FACC15"
        width = max(8.0, 25 - _disp_w(pref))
        wrapped = _wrap_cjk(body, width) or [body]
        for i, part in enumerate(wrapped):
            pieces.append((pref if i == 0 else "", part, row_col, status_row))
    scripts = tuple(getattr(vm, "scripts", ()) or ())[:3]
    colors = ("#E7C98A", "#7DD3FC", "#34D399")
    fw = float(fig.get_figwidth() or 16)
    fs_sc = 7.4
    usable = max(2.2, (min(x + w, 0.990) - (x + 0.016)) * fw)
    wrap_w = usable / (fs_sc / 72.0) * 0.88
    script_rows: List[Tuple[str, str]] = []
    for i, sc in enumerate(scripts):
        raw_line = f"{sc.name} {sc.probability}%：{sc.trigger} → {sc.prices}，{sc.discipline}"
        parts = _wrap_cjk(raw_line, wrap_w, indent="") or [raw_line]
        col = colors[i % 3]
        script_rows.extend((part, col) for part in parts)
    fh = float(fig.get_figheight() or 9)
    header, pad_bot, gap = 0.038, 0.012, 0.016
    fs, fs_sc = 9.4, 8.5

    def _line_h(size: float) -> float:
        return size * 1.55 / (fh * 72.0)

    avail = max((y1 - y0) - header - pad_bot - gap, 0.04)
    step, step_sc = _line_h(fs), _line_h(fs_sc)
    while fs > 6.0:
        step, step_sc = _line_h(fs), _line_h(fs_sc)
        need = len(pieces) * step + len(script_rows) * step_sc
        if need <= avail:
            break
        fs -= 0.2
        fs_sc = max(5.8, fs_sc - 0.15)
    need = len(pieces) * step + len(script_rows) * step_sc
    if need > avail and need > 0:
        scale = avail / need
        step *= scale
        step_sc *= scale
        fs *= scale
        fs_sc *= scale
    yy = y1 - header
    for pref, body, row_col, _status_row in pieces:
        cx = x + 0.016
        if pref:
            fig.text(cx, yy, pref, color="#93C5FD", fontsize=fs, fontweight="bold", va="top", zorder=7)
            cx += _disp_w(pref) * fs / 72 / float(fig.get_figwidth() or 16)
        fig.text(
            cx, yy, body, color=row_col, fontsize=fs,
            fontweight="bold" if row_col != "#F1F5F9" else "normal", va="top", zorder=7,
        )
        yy -= step
    yy -= gap
    for part, col in script_rows:
        fig.text(
            x + 0.016, yy, part, color=col, fontsize=fs_sc, fontweight="bold", va="top", zorder=7,
        )
        yy -= step_sc


def _with_emerging_avg(df, db_path: str, stock_id: str):
    """興櫃日 K 補上官方 avg_price 欄（emerging_quotes 同日那列）；查不到就原樣回，不補價。"""
    if df is None or getattr(df, "empty", True) or "avg_price" in df.columns or not db_path:
        return df
    import sqlite3

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "SELECT date, avg_price FROM emerging_quotes WHERE stock_id=? ORDER BY date DESC LIMIT 260",
                (str(stock_id or "").strip(),),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return df
    avg = {_ymd8(d): v for d, v in rows if v is not None}
    if not avg:
        return df
    out = df.copy()
    out["avg_price"] = [avg.get(_ymd8(d)) for d in out["date"].tolist()]
    return out


def _avg_trail_points(df, tail: int = 20) -> List[Tuple[str, float]]:
    """興櫃均價軌跡的點：有官方均價用均價，沒有才用收盤；無成交補值列與非正值整列跳過，不補價。"""
    if df is None or getattr(df, "empty", True):
        return []
    out: List[Tuple[str, float]] = []
    has_avg = "avg_price" in df.columns
    has_fill = "no_trade_fill" in df.columns
    for _i, row in df.tail(tail).iterrows():
        if has_fill:
            flag = row.get("no_trade_fill")
            if flag is not None and not (isinstance(flag, float) and math.isnan(flag)) and bool(flag):
                continue
        y = 0.0
        for key in (("avg_price", "close") if has_avg else ("close",)):
            try:
                val = float(row.get(key))
            except (TypeError, ValueError):
                continue
            if math.isfinite(val) and val > 0:
                y = val
                break
        if y <= 0:
            continue
        out.append((_ymd8(row.get("date")), y))
    return out


def _paint_avg_trail(ax, df, res=None) -> None:
    """興櫃沒有分K歷史時，放大鏡畫近期官方均價：價軸在右，並標防守與現價。"""
    pts = _avg_trail_points(df)
    if len(pts) < 2:
        ax.set_xticks([])
        ax.set_yticks([])
        ax.text(0.5, 0.5, "均價軌跡不足", transform=ax.transAxes, ha="center", va="center", color="#94A3B8", fontsize=11)
        return
    ys = [p[1] for p in pts]
    xs = list(range(len(ys)))
    ax._wayne_avg_trail = pts
    ax.plot(xs, ys, color="#E7C98A", lw=1.3, zorder=3)
    for i in range(1, len(ys) - 1):
        if ys[i] >= ys[i - 1] and ys[i] >= ys[i + 1]:
            ax.plot([i], [ys[i]], marker="o", color="#93c5fd", ms=3)
        elif ys[i] <= ys[i - 1] and ys[i] <= ys[i + 1]:
            ax.plot([i], [ys[i]], marker="o", color="#86efac", ms=3)
    price = ys[-1]
    defense = 0.0
    if res is not None:
        from chart_audit import defense_price

        defense = float(defense_price(res) or 0)
        try:
            last = float(df["close"].iloc[-1])
        except (TypeError, ValueError, IndexError, KeyError):
            last = 0.0
        if last > 0:
            price = last
    lo, hi = min(ys), max(ys)
    if defense > 0:
        lo, hi = min(lo, defense), max(hi, defense)
    lo, hi = min(lo, price), max(hi, price)
    pad = max((hi - lo) * 0.18, hi * 0.01)
    ax.set_xlim(-0.5, max(len(ys) - 0.5, 1))
    ax.set_ylim(lo - pad, hi + pad)
    ax.tick_params(colors="#94A3B8", labelsize=8)
    ax.yaxis.tick_right()
    ax.yaxis.set_label_position("right")
    ax.tick_params(axis="y", labelleft=False, labelright=True, left=False, right=True)
    span = max(hi + pad - (lo - pad), 1e-6)
    ticks = [lo - pad + span * i / 4.0 for i in range(5)]
    ax.set_yticks(ticks)
    ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda v, _p: fmt_px(v)))
    ax.grid(True, color=_LAYOUT_GRID, ls="--", lw=0.4, alpha=0.16)
    if defense > 0:
        ax.axhline(defense, color=_DEF_YELLOW, ls="--", lw=1.1, zorder=4)
        gap = (price - defense) / defense * 100.0
        ax.text(
            1.02, defense, f"防守 {fmt_px(defense)}", color="#F8E7B5", fontsize=8.2,
            fontweight="bold", va="center", ha="left", zorder=12, clip_on=False,
            transform=ax.get_yaxis_transform(),
            bbox=dict(boxstyle="square,pad=0.18", facecolor="#0b0e14", edgecolor="none", alpha=1.0),
        )
        ax.axhline(price, color="#f8fafc", lw=1.0, zorder=6)
        ax.figure._wayne_micro_gap = f"現價 {fmt_px(price)}｜距防守 {gap:+.1f}%"
    ticks = _spaced_ticks([0, len(ys) // 2, len(ys) - 1], len(ys), 3)
    ax.set_xticks(ticks)
    ax.set_xticklabels(
        [f"{pts[i][0][4:6]}/{pts[i][0][6:8]}" if len(pts[i][0]) == 8 else "" for i in ticks],
        color="#94A3B8", fontsize=8,
    )


def _paint_subwave_inset(
    fig, df, res, active, sub_bars, sub_tf: str, n_all: int, *, want_tf: str = "",
    panel: Optional[Sequence[Tuple[str, str]]] = None,
    market: str = "",
    live: bool = False,
) -> None:
    """右欄中段放大鏡，右欄頂是結構結論與滾動應對。"""
    tf_label = "30分K" if sub_tf == "30m" else "60分K"
    official_day = _ymd8(df["date"].iloc[-1]) if df is not None and not getattr(df, "empty", True) else ""
    raw_bars = [
        (str(b["t"]), float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"]))
        for b in _inset_window(sub_bars, df, res, active, n_all)
        if not official_day or str(b.get("t") or "")[:8] <= official_day
    ] if sub_tf in ("60m", "30m") else []
    closes = sorted(b[4] for b in raw_bars) or [0.0]
    med = closes[len(closes) // 2] or 1.0
    bars = [
        b for b in raw_bars
        if not (b[2] > med * 1.8 and abs(b[4] - med) / med < 0.25)
    ]
    portrait = fig.get_figheight() > fig.get_figwidth()
    from market_board import profile_for

    board = profile_for(market)
    if portrait:
        inset_rect = list(_PORTRAIT_INSET_RECT)
    else:
        inset_rect = list(_INSET_RECT)
    ax_in = fig.add_axes(inset_rect, facecolor="#121824")
    ax_in._wayne_inset = True
    for sp in ax_in.spines.values():
        sp.set_edgecolor("#273246")
        sp.set_linewidth(0.6)
    m = len(bars)
    if board.code == "EM" or (m < 2 and not board.has_intraday_history):
        _paint_avg_trail(ax_in, df, res)
    elif m >= 2:
        _paint_inset_60m(ax_in, df, res, active, bars, n_all)
    else:
        ax_in.set_xticks([])
        ax_in.set_yticks([])
        ax_in.text(0.5, 0.5, f"{tf_label}資料暫缺", transform=ax_in.transAxes,
                   ha="center", va="center", color=_LAYOUT_MUTED, fontsize=11, fontweight="bold")
    _paint_strategy_panel(fig, res, panel)
    if portrait:
        if ax_in.lines:
            y0, y1 = ax_in.get_ylim()
            if y1 > y0:
                pad = (y1 - y0) * 0.08
                ax_in.set_ylim(y0 - pad * 0.25, y1 + pad)
                import math

                lo_b, hi_b = sorted(ax_in.get_ylim())
                span_b = abs(hi_b - lo_b) or 1.0
                step = 50.0
                ticks: List[float] = []
                for cand in (100.0, 50.0, 25.0, 20.0, 10.0, 5.0, 2.0, 1.0, 0.5):
                    start = math.ceil(lo_b / cand) * cand
                    trial = []
                    cursor = start
                    while cursor < hi_b - cand * 0.15 and len(trial) < 6:
                        if cursor > lo_b + span_b * 0.02:
                            trial.append(float(cursor))
                        cursor += cand
                    step, ticks = cand, trial
                    if len(trial) >= 4:
                        break
                ax_in.set_yticks(ticks[:6])
                ax_in.yaxis.tick_right()
                ax_in.tick_params(axis="y", labelleft=False, labelright=True, colors="#B8C4D4", labelsize=11)
                ax_in.yaxis.set_major_formatter(plt.FuncFormatter(
                    lambda v, _p: f"{float(v):.0f}" if abs(float(v) - round(float(v))) < 1e-6 else f"{float(v):.1f}"
                ))
                ax_in.grid(True, color=_LAYOUT_GRID, ls="--", lw=0.35, alpha=0.16)
                cp = getattr(res, "chart_pattern", None)
                neck = float(getattr(cp, "neck", 0) or 0) if cp is not None else 0.0
                pat = str(getattr(cp, "name", "") or "") if cp is not None else ""
                if neck > 0 and ("W" in pat or "雙重底" in pat):
                    lo_y, hi_y = ax_in.get_ylim()
                    head = min(max(neck, lo_y), hi_y)
                    x1 = ax_in.get_xlim()[1]
                    ax_in.annotate(
                        "", xy=(x1 - 0.35, head), xytext=(x1 - 1.8, (lo_y + hi_y) / 2.0),
                        arrowprops=dict(arrowstyle="-|>", color="#E7C98A", lw=1.2),
                        clip_on=True, zorder=6,
                    )
            ax_in._wayne_micro = "plot"
        yaxis = ax_in.get_yaxis_transform()
        fig.canvas.draw()
        rend = fig.canvas.get_renderer()
        slot_px = float(fig.bbox.width) * 0.962
        slot_x = float(yaxis.inverted().transform((slot_px, 0.0))[0])
        spine_px = ax_in.get_window_extent(rend).x1 + 2
        for text in list(ax_in.texts):
            raw = str(text.get_text() or "")
            if text.get_transform() == ax_in.transAxes or "暫缺" in raw or "爆量" in raw or "前壓" in raw:
                continue
            y = text.get_position()[1]
            on_axis = type(text.get_transform()).__name__ == "BlendedGenericTransform"
            if on_axis or any(k in raw for k in ("頸線", "防守", "現價")):
                text.set_transform(yaxis)
                text.set_position((slot_x, y))
                text.set_ha("right")
                text.set_clip_on(False)
                _fit_slot_label(fig, text, spine_px)
        fig.canvas.draw()
        rend = fig.canvas.get_renderer()
        right_edge = ax_in.get_window_extent(rend).x1 - 8
        for text in list(ax_in.texts):
            if not text.get_visible() or text.get_transform() == ax_in.transAxes:
                continue
            if type(text.get_transform()).__name__ == "BlendedGenericTransform":
                continue
            bb = text.get_window_extent(rend)
            if bb.x1 <= right_edge:
                continue
            dx = right_edge - bb.x1
            x, y = text.get_position()
            px, py = text.get_transform().transform((x, y))
            nx, _ny = text.get_transform().inverted().transform((px + dx, py))
            text.set_position((nx, y))
        _lift_ticks_off_tags(ax_in)
        if not getattr(fig, "_wayne_micro_gap", ""):
            from chart_audit import defense_price as _gap_defense

            gap_px = float(df["close"].iloc[-1]) if len(df) else 0.0
            gap_def = _gap_defense(res)
            if gap_px > 0 and gap_def > 0:
                fig._wayne_micro_gap = f"現價 {fmt_px(gap_px)}｜距防守 {(gap_px - gap_def) / gap_def * 100:+.1f}%"
        if board.code == "EM":
            title = "近端細微結構：近20日官方均價"
        else:
            word = "60分K" if str(want_tf or sub_tf) == "60m" else "30分K"
            title = f"近端細微結構：{word}"
        fig.text(
            0.030, _PORTRAIT_MICRO_TITLE_Y, title,
            color="#E7C98A", fontsize=11, fontweight="bold", va="center", ha="left", zorder=8,
        )
        fig.text(
            0.970, _PORTRAIT_MICRO_TITLE_Y,
            str(getattr(fig, "_wayne_micro_gap", "") or ""),
            color="#F8FAFC", fontsize=11, fontweight="bold", va="center", ha="right", zorder=8,
        )


_SF_LIVE_MEMO: Dict[Tuple[Any, ...], Tuple[float, float, str, str, Dict[str, Any]]] = {}


def _live_memo_get(key: Tuple[Any, ...], out: str) -> Optional[Tuple[str, str, Dict[str, Any]]]:
    with _SF_RENDER_LOCK:
        hit = _SF_LIVE_MEMO.get(key)
    if not hit:
        return None
    ts, ttl, src, cap, meta = hit
    if time.monotonic() - ts > ttl or not os.path.isfile(src):
        with _SF_RENDER_LOCK:
            _SF_LIVE_MEMO.pop(key, None)
        return None
    try:
        if os.path.abspath(src) != os.path.abspath(out):
            shutil.copy2(src, out)
        return out, cap, dict(meta)
    except Exception:
        return None


def _intraday_caption_only(sid: str, name: str, snap: Any, lines: List[str]) -> Tuple[None, str, Dict[str, Any]]:
    from elliott_wave_engine import FOOTER

    d = snap.today
    head = f"【{sid} {name}｜{d[4:6]}/{d[6:]} {snap.quote_ts} {snap.price_word} {fmt_close(snap.price)}】"
    cap = "\n".join([head, *lines, FOOTER])
    cap = _telegram_caption_finalize(
        _clip_caption(cap, 900),
        is_intraday=True,
        as_of=str(d or ""),
        ts_label=str(getattr(snap, "quote_ts", "") or ""),
    )
    return None, cap, {"mode": "INTRADAY_LITE", "market_mode": snap.mode.mode}


def _fill_minute_confirm(res: Any, bars: Sequence[Dict[str, Any]], tf: str, df: Any, sid: str, name: str) -> None:
    """60 分 K 暫缺時改用已載入的 30 分 K 寫同一句確認，圖和說明共用。"""
    if not bars or not any("資料暫缺" in str(ln) for ln in (getattr(res, "stage_lines", None) or [])):
        return
    from elliott_wave_engine import compose_report, fmt_px
    from wave_confirm_60m import clean_60m, recent_structure, zz60

    mag = clean_60m(list(bars))
    zz = zz60(mag)
    _kind, line, used = recent_structure(mag, fmt_px, zz)
    if not line:
        return
    prefix = "30分K確認" if tf == "30m" else "60分K確認"
    res.stage_lines = [
        ln for ln in res.stage_lines
        if "資料暫缺" not in str(ln) and not str(ln).startswith(("60分K確認", "30分K確認"))
    ]
    res.stage_lines.append(line.replace("60分K確認", prefix, 1))
    res.bars60 = mag
    res.zz60 = zz
    res.zz60_used = used
    try:
        from face_guard import apply_liquidity_period
        apply_liquidity_period(res)
    except Exception:
        pass
    res.detailed_report_text = compose_report(res, df, sid, name)


def _render_intraday(sid: str, path: str, out: str, snap: Any) -> Tuple[Optional[str], str, Dict[str, Any]]:
    """模式 A／B：結構全鎖 T-1；今日只 upsert 一根進行中日K、放大鏡分K、盯盤區塊。全程只吃同一份 snapshot。"""
    import intraday_dual_track as idt
    from elliott_wave_engine import (
        ENGINE_VERSION,
        FOOTER,
        analyze_main_force_and_naked_k,
        analyze_wave_structure,
        attach_huang_face,
        compose_report,
        disposition_stage_lines,
        ohlcv_from_rows,
    )
    from main_force_intent import read_intent
    from vol_zone_chart import load_official_ohlc, official_work
    from wave_confirm_60m import clean_60m, recent_structure, zz60

    mm = snap.mode
    tfm = snap.magnifier_tf
    key = ("sf-live", _SF_MEMO_TAG, idt.cache_key(sid, mm.mode, tfm, idt.time_bucket(time.time(), mm.mode)),
           snap.quote_ts, round(snap.price, 4), round(snap.cum_lots, 0))
    warm = _live_memo_get(key, out)
    if warm:
        return warm
    raw = load_official_ohlc(sid, path, max(_BARS + 40, 720))
    work = _attach_session_close(official_work(raw), sid, path)
    rows_t1 = [r for r in _rows_from_df(work) if _ymd8(r.get("date")) < snap.today]
    name = str((rows_t1[-1].get("stock_name") if rows_t1 else "") or snap.name)
    is_em = snap.market == idt.MKT_EM
    _t1_note = ""
    if is_em and rows_t1:
        from chart_audit import fill_emerging_t1
        from dataclasses import replace as _replace

        rows_t1, _t1_note = fill_emerging_t1(rows_t1, snap.today, float(snap.ref_price or 0), snap.bars60)
        if _t1_note:
            t1b = rows_t1[-1]
            snap = _replace(
                snap,
                t1_close=float(t1b["close"]),
                t1_high=float(t1b["high"]),
                t1_low=float(t1b["low"]),
                ref_price=float(snap.ref_price or t1b["close"]),
            )
    vol_lots = f"累計量 {snap.cum_lots:,.0f} 張"
    lite = [
        f"報價時間 {snap.today[4:6]}/{snap.today[6:]} {snap.quote_ts}｜{snap.price_word} {fmt_close(snap.price)}"
        f"（{snap.chg_pct:+.2f}%）｜今高 {fmt_px(snap.high)}／今低 {fmt_px(snap.low)}｜{vol_lots}",
    ]
    if _t1_note:
        lite.append(_t1_note)
    if snap.halt_note:
        lite.append(f"{snap.halt_note}（沿用參考價 {fmt_px(snap.ref_price)}，不以 0 畫K）")
    if len(rows_t1) < 20:
        lite.append("日K不足 20 根（新上市櫃／新換股）：跳過波浪／MA20／型態引擎，只列即時價位、今高／今低與量能")
        return _intraday_caption_only(sid, name, snap, lite)
    gap = idt.resume_gap_note(snap.ref_price, float(rows_t1[-1]["close"]))
    rows = rows_t1[-_BARS:] if len(rows_t1) > _BARS else rows_t1
    rows, break_note = _crop_price_break(rows)
    if len(rows) < _MIN_BARS:
        lite.append("官方日K不足，結構引擎暫略；只列即時價位與量能")
        return _intraday_caption_only(sid, name, snap, lite)
    df_t1 = ohlcv_from_rows(rows)
    t1_ymd = _ymd8(df_t1["date"].iloc[-1])
    # 今日處置狀態只管盤中層（分盤、預估量、出關第N日）；T-1 結構與量比基準用 T-1 當天的處置狀態。
    disp = disp_t1 = None
    try:
        from disposition_status import disposition_for

        disp = disposition_for(sid, path, snap.today)
        disp_t1 = disposition_for(sid, path, t1_ymd)
    except Exception:
        logger.debug("處置狀態略過 sid=%s", sid, exc_info=True)
    disp_live = bool(disp is not None and getattr(disp, "is_disposition", False))
    bars60_t1 = [b for b in snap.bars60 if str(b["t"])[:8] < snap.today]
    res = analyze_wave_structure(df_t1, sid, name, disposition=disp_t1, bars60=bars60_t1, open_is_ref=is_em)
    ssot = _telegram_ssot_try(res, sid, path, as_of=str(t1_ymd or snap.today or ""), mode="intraday")
    out = _guard_chart_out(out, sid, is_intraday=True, as_of=str(snap.today or t1_ymd or ""))
    lag = _quote_lag_days(path, t1_ymd)
    if lag > 5:
        stamp = f"{t1_ymd[:4]}/{t1_ymd[4:6]}/{t1_ymd[6:8]}"
        note = f"資料過期：最新日K {stamp} 落後市場最新交易日 {lag} 日"
        res.stage_lines = [note] + [ln for ln in (res.stage_lines or []) if "資料過期" not in str(ln)]
        res.face["stale_days"] = lag
        res.face["badge_override"] = ("資料過期", f"日K停在 {stamp[5:]}", "#7F1D1D", "#FECACA")
        res.face["headline"] = "資料過期"
    res.main_force_asof = f"前日（{t1_ymd[4:6]}/{t1_ymd[6:]}）收盤"
    res.disposition = disp
    keep = [ln for ln in res.stage_lines if not ln.startswith("處置狀態：")]
    res.stage_lines = keep[:1] + list(reversed(disposition_stage_lines(disp))) + keep[1:]
    t1_res_badge = res.title_badge
    live_rows = idt.upsert_daily(rows, snap)
    df_live = ohlcv_from_rows(live_rows)

    mag = clean_60m(bars60_t1) if tfm in ("60m", "30m") else []
    res.bars60 = mag
    res.zz60 = zz60(mag)
    _k, line60, used = recent_structure(mag, fmt_px, res.zz60)
    res.zz60_used = used
    res.stage_lines = [ln for ln in res.stage_lines if not ln.startswith("60分K確認")]
    if line60:
        res.stage_lines.append(line60.replace("60分K確認", idt.confirm_prefix(tfm), 1))
    else:
        res.stage_lines.append(f"{idt.confirm_prefix(tfm if mag else '60m')}：資料暫缺（不以日K充數，僅日K單段判讀）")

    vol5 = idt.avg_volume_t1(df_t1["volume"].astype(float).tolist(), 5)
    proj = idt.projected_volume(snap.cum_lots, snap.quote_min, snap.market, disposition=disp_live)
    vol_line = ""
    if mm.early or proj is None:
        vol_line = f"量能：{idt.EARLY_NOTE}，{vol_lots}；第 3 階段量能倍數不判、今日K不納入近 4 日量價背離"
    elif mm.mode == idt.MODE_FROZEN:
        ratio = snap.cum_lots / vol5 if vol5 > 0 else 0.0
        vol_line = f"量能：全日累計量 {snap.cum_lots:,.0f} 張（官方量待落地）｜為 5 日均量 {ratio:.1f} 倍（均量只取 T-5～T-1）"
    elif disp_live:
        vol_line = f"量能：處置股{vol_lots}，比對處置期均量（不套用一般 U 型預估量公式）"
    else:
        ratio = proj / vol5 if vol5 > 0 else 0.0
        vol_line = (
            f"量能：{vol_lots}（預估 {proj:,.0f} 張）｜（盤中預估量 {ratio:.2f}x）"
            f"｜預估量為 5 日均量 {ratio:.1f} 倍（均量只取 T-5～T-1）"
        )
    lock = idt.limit_lock_note(snap)
    if lock:
        vol_line += f"｜{lock}"
    attach_huang_face(res, df_live)
    if res.face is None:
        res.face = {}
    res.face["live_px"] = float(snap.price)
    res.face["live_when"] = f"{snap.today} {snap.quote_ts}"
    res.face["dual_track"] = f"即時觸價：盤中即時執行風險控管｜收盤確認：最終以 {idt.close_phrase(snap.market)} 為準"
    if mag:
        b = mag[-1]
        res.face["live_bar"] = (
            f"{snap.today}{snap.quote_ts.replace(':', '')}00",
            float(b.get("o") or snap.price),
            float(b.get("h") or snap.price),
            float(b.get("l") or snap.price),
            float(b.get("c") or snap.price),
        )
    try:
        from face_guard import apply_script_guard

        apply_script_guard(res, df_live)
    except Exception:
        pass
    if lock:
        res.face["limit"] = lock
    if not mm.early and proj is not None:
        df_proj = df_live.copy()
        df_proj.loc[df_proj.index[-1], "volume"] = float(proj)
        lv_mf = dict(res.fib_levels or {})
        if res.invalidation_price:
            lv_mf["失效線"] = float(res.invalidation_price)
        mf_kw = {"open_is_ref": True} if is_em else {}
        if mm.mode == idt.MODE_FROZEN:
            df_proj.loc[df_proj.index[-1], "volume"] = float(snap.cum_lots or 0)
        mf = analyze_main_force_and_naked_k(df_proj, disp, support_levels=lv_mf, **mf_kw)
        res.face["live_main_force"] = mf
        if mm.mode == idt.MODE_FROZEN:
            res.main_force = mf
            res.main_force_asof = "盤後定格"
        # 摘要列留 T-1（標前日收盤）。診斷第④列與說明用今日預估量，不把出關句寫進 T-1 摘要。
        res.face["limit"] = f"{mf.tag}｜{mf.detail}"
        ratio_now = float(proj) / float(vol5) if vol5 else 0.0
        frozen_now = mm.mode == idt.MODE_FROZEN
        ratio_show = (float(snap.cum_lots) / float(vol5)) if frozen_now and vol5 else ratio_now
        vol_phrase = f"{'累計' if frozen_now else '預估'}量比 {ratio_show:.2f}x"
        hold_word = "以收盤確認" if frozen_now else "待收盤站穩確認"
        up_lim, dn_lim = idt.limit_prices(float(snap.ref_price or 0)) if float(snap.ref_price or 0) > 0 else (0.0, 0.0)
        opened = bool(dn_lim) and float(snap.low) <= dn_lim * 1.004 and float(snap.price) >= dn_lim * 1.015 and ratio_now >= 1.5
        brk_cands: List[float] = []
        for lab, piv in getattr(res, "major_pivots", None) or []:
            lab_s = str(lab)
            pxv = float(getattr(piv, "price", 0) or 0)
            if pxv > 0 and (lab_s in ("(3)", "A", "(5)") or "前高" in lab_s):
                brk_cands.append(pxv)
        for bucket in (getattr(res, "fib_levels", None) or {}, getattr(res, "targets", None) or {}):
            for k, v in bucket.items():
                if any(s in str(k) for s in ("前高", "A波前高", "頸線", "箱頂")) or (
                    str(getattr(res, "mode", "")) == "FALLBACK_FIB_BOX" and ("1.00" in str(k) or "1.000" in str(k))
                ):
                    brk_cands.append(float(v))
        under = [p for p in brk_cands if float(snap.price) * 0.90 <= p < float(snap.price) * 0.998]
        brk_px = max(under) if under else None
        ups = sorted({round(float(v), 2) for v in brk_cands if float(v) > float(snap.price)})
        dns_lv = []
        if res.plan is not None and getattr(res.plan, "trail_stop", None):
            dns_lv.append(float(res.plan.trail_stop))
        if dn_lim:
            dns_lv.append(float(dn_lim))
        dns_lv = sorted({round(v, 2) for v in dns_lv if 0 < v < float(snap.price)})
        up_txt = " / ".join(fmt_px(v) for v in ups[:2]) or "前高"
        dn_txt = " / ".join(fmt_px(v) for v in dns_lv[:2]) or fmt_px(dn_lim)
        limit_up = bool(up_lim) and float(snap.price) >= float(up_lim) * 0.998 and float(snap.high) <= float(up_lim) * 1.004
        if is_em:
            opened = False
            limit_up = False
        a_high = None
        for lab, piv in getattr(res, "major_pivots", None) or []:
            if str(lab) == "A" and (a_high is None or float(piv.price) > a_high):
                a_high = float(piv.price)
        false_lvl = None
        for p in sorted(brk_cands, reverse=True):
            if float(snap.low) < p <= float(snap.high) and float(snap.price) < p * 0.998:
                false_lvl = p
                break
        cp_live = getattr(res, "chart_pattern", None)
        neck_live = float(getattr(cp_live, "neck", 0) or 0) if cp_live is not None else 0.0
        neck_tgt = float(getattr(cp_live, "target", 0) or 0) if cp_live is not None else 0.0
        inv_live = float(res.invalidation_price or 0)
        fibs_live = getattr(res, "fib_levels", None) or {}
        strong_px = next((float(v) for k, v in fibs_live.items() if "0.618" in str(k)), None)
        mid_px = next((float(v) for k, v in fibs_live.items() if "0.500" in str(k)), None)
        if opened:
            res.face["limit_lock"] = False
            res.face["scripts"] = [
                ("甲〔換手〕", "跌停已打開", f"現價 {fmt_px(snap.price)} 已離開跌停 {fmt_px(dn_lim)}", "打開後先看換手，不沿用鎖死句"),
                ("乙〔觀察〕", "爆量換手", f"上壓 {up_txt}｜下守 {dn_txt}", f"預估量比 {ratio_now:.2f}x，待收盤站穩確認"),
                ("丙〔條件〕", "守穩再評估", f"守穩 {dn_txt}，上壓 {up_txt}", "跌回跌停再視為鎖死"),
            ]
            res.face["badge_override"] = ("打開跌停爆量換手觀察", f"預估量 {ratio_now:.2f}x", "#854D0E", "#FDE047")
            res.face["limit"] = f"打開跌停爆量換手觀察｜低點曾觸 {fmt_px(dn_lim)}，現價 {fmt_px(snap.price)}，預估量 {ratio_now:.2f}x"
        elif limit_up and ratio_now >= 1.3:
            dist_a = f"，距 A 波高 {fmt_px(a_high)} {((float(snap.price) - a_high) / a_high * 100):+.1f}%" if a_high else ""
            res.face["scripts"] = [
                ("甲〔漲停〕", "鎖死強勢", f"現價鎖漲停 {fmt_px(up_lim)}{dist_a}", "待收盤站穩確認，防打開"),
                ("乙〔量能〕", "爆量", f"預估量比 {ratio_now:.2f}x", "鎖死中流動性不足，不追價"),
                ("丙〔條件〕", "收盤確認", f"收盤守住 {fmt_px(up_lim)} 才算強勢延續", "盤中打開則改看換手"),
            ]
            res.face["badge_override"] = ("漲停鎖死強勢", f"預估量 {ratio_now:.2f}x", "#14532D", "#86EFAC")
            res.face["limit"] = f"漲停鎖死強勢｜漲停價 {fmt_px(up_lim)}{dist_a}｜待收盤站穩確認，防打開"
            res.face["filters"] = [f for f in (res.face.get("filters") or []) if "區間中段" not in str(f)]
            res.flip_lines = [ln for ln in (getattr(res, "flip_lines", None) or []) if "跌停" not in str(ln)]
            res.stage_lines = [ln for ln in (res.stage_lines or []) if "跌停鎖死未解除" not in str(ln) and "一字跌停" not in str(ln)]
        elif "跌停" in mf.tag or (lock and "跌停" in lock):
            hold = None
            for lab, piv in getattr(res, "major_pivots", None) or []:
                pxv = float(piv.price)
                if pxv < float(snap.price) and (hold is None or pxv > hold):
                    if str(lab) in ("(4)", "(2)", "B", "(0)"):
                        hold = pxv
            hold_txt = fmt_px(hold) if hold else fmt_px(snap.price)
            px = fmt_px(float(snap.price))
            res.face["limit_lock"] = True
            res.face["scripts"] = [
                ("甲〔風險警戒〕", "跌停鎖死", f"現價 {px} 跌停鎖死", "鎖死未打開前不摸，防隔日跳空續殺"),
                ("乙〔次觀察〕", "無換手", f"鎖死價 {px} 附近無換手", "量能不足以稱打開，不寫洗盤"),
                ("丙〔條件解除〕", "打開再評估", f"待帶量打開且守穩 {hold_txt} 再評估", "鎖死無流動性勿摸底"),
            ]
            res.face["badge_override"] = (
                "一字跌停鎖死" if "一字" in mf.tag or "一字" in (lock or "") else "收盤跌停鎖死",
                "防隔日跳空續殺", "#7F1D1D", "#FECACA",
            )
            dual = getattr(res, "dual_scenario", None)
            if dual is not None and getattr(dual, "primary", None) is not None:
                dual.primary.target_prices = []
        elif str(getattr(res, "mode", "")) == "MAJOR_WAVE2_PULLBACK" and (getattr(res, "targets", None) or {}).get("轉強確認") and float(snap.price) > float(res.targets["轉強確認"]) * 1.001:
            turn_px = float(res.targets["轉強確認"])
            w1_px = None
            for _k, _v in (res.targets or {}).items():
                if "大(1)" in str(_k) and "頂" in str(_k):
                    w1_px = float(_v)
            res.face["badge_override"] = ("盤中站上轉強確認", fmt_px(turn_px), "#14532D", "#86EFAC")
            res.face["limit"] = f"盤中帶量站上轉強 {fmt_px(turn_px)}｜上方看大(1)頂 {fmt_px(w1_px)}" if w1_px else f"盤中帶量站上轉強 {fmt_px(turn_px)}｜待收盤確認"
            res.face["scripts"] = [
                ("甲〔轉強〕", "站上確認", f"現價 {fmt_px(snap.price)} 站上轉強 {fmt_px(turn_px)}", "原壓力改為回測防守"),
                ("乙〔換手〕", "站穩觀察", f"站穩 {fmt_px(turn_px)} 換手觀察", "未收盤前不當大第 3 浪完成"),
                ("丙〔確認〕", "看大(1)頂", f"帶量站穩 {fmt_px(turn_px)} 確認看 {fmt_px(w1_px)}" if w1_px else f"帶量站穩 {fmt_px(turn_px)} 確認轉強", "以收盤為準"),
            ]
        elif (
            str(getattr(res, "mode", "")) == "FALLBACK_FIB_BOX"
            and strong_px and float(snap.price) < strong_px * 0.998
            and float(getattr(snap, "t1_close", 0) or 0) >= strong_px * 0.998
            and mid_px is not None and float(snap.price) >= float(mid_px)
        ):
            dn_txt = f"｜下看 {fmt_px(mid_px)}" if mid_px and float(mid_px) < float(snap.price) else ""
            res.face["badge_override"] = ("盤中跌破強勢關卡", fmt_px(strong_px), "#7F1D1D", "#FECACA")
            res.face["limit"] = f"高檔箱型跌破 {fmt_px(strong_px)}{dn_txt}｜守回 {fmt_px(strong_px)}，不跳箱底"
            res.face["scripts"] = [
                ("甲〔主觀察〕", "守強勢關卡", f"守回 {fmt_px(strong_px)}", "不跳箱底"),
                ("乙〔警戒〕", "下看分界", f"下看 {fmt_px(mid_px)}" if mid_px else "待收盤確認", "未站回前降部位"),
                ("丙〔解除〕", "站回", f"才解除警戒 {fmt_px(strong_px)}", "未站回前維持警戒"),
            ]
        elif cp_live is not None and "楔" in str(getattr(cp_live, "name", "")) and str(getattr(cp_live, "side", "")) == "bull" and neck_live and float(snap.price) > neck_live and ratio_now >= 1.0:
            tgt_px = float(getattr(cp_live, "target", 0) or 0)
            tagged = bool(inv_live) and float(snap.low) <= float(inv_live) <= float(snap.price)
            tip = "尖端假突破警戒" if "尖端" in " ".join(str(x) for x in (res.stage_lines or [])) else ""
            pull = (
                f"盤中低 {fmt_px(snap.low)} 觸及失效線 {fmt_px(inv_live)} 後拉回 {fmt_px(snap.price)}"
                if tagged else f"現價 {fmt_px(snap.price)} 站上頸線 {fmt_px(neck_live)}"
            )
            res.face["badge_override"] = ("盤中觸失效後拉回" if tagged else "楔形站上頸線", tip or "下影拉回", "#854D0E", "#FDE047")
            res.face["limit"] = f"{pull}｜看目標 {fmt_px(tgt_px)}｜{tip or '待收盤站穩確認'}"
            res.face["scripts"] = [
                ("甲〔頸線〕", "守頸線", f"守 {fmt_px(neck_live)}", "收破頸線則楔形減分"),
                ("乙〔下影〕", "拉回", f"低 {fmt_px(snap.low)} 觸及失效線 {fmt_px(inv_live)} 後拉回" if tagged else f"現價 {fmt_px(snap.price)}", "下影拉回不另開空"),
                ("丙〔目標〕", "看目標", f"帶量看目標 {fmt_px(tgt_px)}" if tgt_px else "收盤確認再看目標", tip or "以收盤為準"),
            ]
        elif false_lvl and ratio_now >= 1.2 and float(snap.high) > float(snap.price) * 1.02 and (not brk_px or float(snap.price) < brk_px or false_lvl > brk_px) and not (neck_live and str(getattr(cp_live, "side", "")) == "bear" and float(snap.price) < neck_live):
            wick_note = "" if is_em else "長上影派發警戒"
            res.face["badge_override"] = ("盤中假突破後遇壓殺回", wick_note or "假突破警戒", "#7F1D1D", "#FECACA")
            res.face["scripts"] = [
                ("甲〔派發〕", "假突破", f"盤中高 {fmt_px(snap.high)} 過 {fmt_px(false_lvl)} 後殺回 {fmt_px(snap.price)}", "興櫃不判影線，不慶祝突破" if is_em else "留長上影，不慶祝突破"),
                ("乙〔量能〕", "遇壓", vol_phrase, hold_word),
                ("丙〔條件〕", "站回", f"才解除警戒 {fmt_px(false_lvl)}", "未站回前不追"),
            ]
            res.face["limit"] = f"盤中假突破 {fmt_px(false_lvl)} 後遇壓殺回（{'假突破警戒' if is_em else '留長上影派發警戒'}）｜{hold_word}"
        elif (
            brk_px and float(snap.price) > brk_px and ratio_now >= 1.3
            and str(getattr(res, "mode", "")) != "IMPULSE_BEAR"
            and not (neck_live and str(getattr(cp_live, "side", "")) == "bear" and float(snap.price) < neck_live)
        ):
            abc_live = str(getattr(res, "mode", "")) in ("BOTTOM_ABC_BOUNCE", "CORRECTIVE_ABC")
            watch_word = "C 波觀察" if abc_live else "第 5 浪觀察"
            res.face["badge_override"] = (
                f"盤中帶量突破 {fmt_px(brk_px)}",
                watch_word,
                "#14532D",
                "#86EFAC",
            )
            res.face["scripts"] = [
                ("甲〔突破〕", watch_word, f"現價 {fmt_px(snap.price)} 突破 {fmt_px(brk_px)}", f"{hold_word}，防假突破"),
                ("乙〔量能〕", "帶量", vol_phrase, f"未收盤前不當{watch_word}完成" if not frozen_now else f"收盤量能 {ratio_show:.2f}x"),
                ("丙〔失效〕", "跌回", f"收盤跌回 {fmt_px(brk_px)} 之下則突破取消", "以收盤為準"),
            ]
            res.face["limit"] = f"盤中帶量突破 {fmt_px(brk_px)}（{watch_word}）｜{hold_word}，防假突破"
            res.face["brk_px"] = float(brk_px)
        elif str(getattr(res, "mode", "")) == "IMPULSE_BEAR" and inv_live and float(snap.price) >= inv_live and ratio_now >= 1.3:
            res.face["badge_override"] = ("盤中站回失效線", "空頭化解觀察", "#14532D", "#86EFAC")
            res.face["scripts"] = [
                ("甲〔化解〕", "站回觀察", f"現價 {fmt_px(snap.price)} 站回失效線 {fmt_px(inv_live)}", "待收盤站穩確認"),
                ("乙〔量能〕", "帶量", f"預估量比 {ratio_now:.2f}x", "未收盤前不當空頭已化解"),
                ("丙〔確認〕", "化解", f"帶量站穩 {fmt_px(inv_live)} 之上才算空頭化解", "跌回則空頭續存"),
            ]
            res.face["limit"] = f"盤中站回失效線 {fmt_px(inv_live)}（空頭化解觀察）｜待收盤站穩確認"
        elif (
            str(getattr(res, "mode", "")) == "IMPULSE_BEAR"
            and "箱" not in " ".join(str(k) for k in (getattr(res, "fib_levels", None) or {}))
            and inv_live
            and float(snap.high) >= float(inv_live) * 0.97
            and float(snap.price) < float(inv_live) * 0.995
            and float(snap.price) < float(snap.high) * 0.995
        ):
            res.face["badge_override"] = ("空頭反彈遇壓", "逼近失效線後回落", "#7F1D1D", "#FECACA")
            res.face["scripts"] = [
                ("甲〔遇壓〕", "反彈受阻", f"盤中高 {fmt_px(snap.high)} 逼近失效線 {fmt_px(inv_live)} 後回落 {fmt_px(snap.price)}", "未站回失效線，空頭續存"),
                ("乙〔量能〕", "回落", f"預估量比 {ratio_now:.2f}x", "長紅反彈不套當日空方主導"),
                ("丙〔解除〕", "站回", f"帶量站回 {fmt_px(inv_live)} 才算空頭化解", "未站回前不翻多"),
            ]
            res.face["limit"] = f"空頭反彈遇壓｜高 {fmt_px(snap.high)} 逼近失效線 {fmt_px(inv_live)} 後回落 {fmt_px(snap.price)}"
        elif neck_live and str(getattr(cp_live, "side", "")) == "bear" and float(snap.price) < neck_live and ratio_now >= 1.0:
            tgt_txt = f"，下看 {fmt_px(neck_tgt)}" if neck_tgt and neck_tgt < neck_live else ""
            res.face["badge_override"] = ("盤中跌破頸線", "頭部成立警戒", "#7F1D1D", "#FECACA")
            res.face["scripts"] = [
                ("甲〔頭部〕", "跌破頸線", f"現價 {fmt_px(snap.price)} 跌破頸線 {fmt_px(neck_live)}{tgt_txt}", hold_word),
                ("乙〔量能〕", "確認", vol_phrase, "收盤站不回頸線則頭部成立"),
                ("丙〔解除〕", "站回", f"才解除警戒 {fmt_px(neck_live)}", "未站回前偏空"),
            ]
            res.face["limit"] = f"盤中跌破頸線 {fmt_px(neck_live)}（頭部成立警戒{tgt_txt}）｜{hold_word}"
        elif is_em and float(snap.cum_lots) < 20 and any(
            g and float(snap.price) < g for g in (
                float(res.face.get("boundary") or 0),
                float(getattr(getattr(res, "plan", None), "trail_stop", 0) or 0),
                inv_live,
            )
        ):
            guard = next(
                g for g in (
                    float(res.face.get("boundary") or 0),
                    float(getattr(getattr(res, "plan", None), "trail_stop", 0) or 0),
                    inv_live,
                ) if g and float(snap.price) < g
            )
            res.face["badge_override"] = ("興櫃低量破位", "不判帶量", "#7F1D1D", "#FECACA")
            res.face["scripts"] = [
                ("甲〔破位〕", "觸價警示", f"現價 {fmt_px(snap.price)} 跌破 {fmt_px(guard)}", "興櫃無漲跌幅，低量不判帶量"),
                ("乙〔量能〕", "低量", f"累計量 {snap.cum_lots:.0f} 張 < 20", "不寫帶量殺盤"),
                ("丙〔解除〕", "站回", f"站回 {fmt_px(guard)} 再評估", "以收盤均價為準"),
            ]
            res.face["limit"] = f"興櫃低量破位 {fmt_px(guard)} 至 {fmt_px(snap.price)}｜累計 {snap.cum_lots:.0f} 張，不判帶量，無漲跌幅"
        if not res.face.get("limit_lock"):
            from dual_scenario import build_dual_scenario

            rebuilt = build_dual_scenario(res, float(snap.price))
            if rebuilt is not None:
                res.dual_scenario = rebuilt
        res.face["proj_lots"] = float(proj)
        res.face["proj_ratio"] = float(proj) / float(vol5) if vol5 else 0.0
        res.face["official_volume"] = float(snap.cum_lots or 0)
        mf_prefix = (
            "主力心態（盤後定格・累計量）" if mm.mode == idt.MODE_FROZEN
            else "主力心態（盤中暫判・累計量）" if is_em
            else "主力心態（盤中暫判・預估量）"
        )
        res.stage_lines = [
            (f"{mf_prefix}：{mf.tag}｜{mf.detail}" if ln.startswith("主力心態：") else ln)
            for ln in res.stage_lines
        ]
        it = read_intent(df_proj, res, disp, open_is_ref=is_em)
        if str(getattr(res, "mode", "")) == "IMPULSE_BEAR":
            it.attack = False
            it.lines = [ln for ln in it.lines if "真突破" not in str(ln) and "攻擊吃貨" not in str(ln) and "多頭控盤健康" not in str(ln)]
        it.lines = [
            ln.replace("突破有效，可上移移動防守", "盤中暫觸攻擊條件，待 13:30 收盤站穩才算有效")
            for ln in it.lines
        ]
        absorb = next((ln for ln in it.lines if "低檔承接" in str(ln) or "甩轎" in str(ln)), "")
        if mm.mode == idt.MODE_FROZEN and absorb and getattr(res, "main_force", None) is not None:
            res.main_force.tag = "低檔承接／甩轎洗盤"
            res.main_force.detail = str(absorb).split("：", 1)[-1][:90]
            res.main_force_asof = "盤後定格"
            res.face["live_main_force"] = res.main_force
            res.stage_lines = [
                f"{mf_prefix}：{res.main_force.tag}｜{res.main_force.detail}" if str(ln).startswith("主力心態") else ln
                for ln in (res.stage_lines or [])
            ]
        if mm.mode == idt.MODE_FROZEN:
            it.lines.insert(0, "盤後定格（今日量用收盤累計量，待官方日K落地）")
        else:
            it.lines.insert(0, "盤中暫判（今日量用預估全日量；待收盤確認）")
        res.intent = it
    early_now = bool(mm.early) or int(getattr(snap, "quote_min", 9999) or 9999) < 9 * 60 + 15
    if early_now:
        inv_e = float(getattr(res, "invalidation_price", 0) or 0)
        stage_e = " ".join(str(x) for x in (res.stage_lines or [])[:10])
        bounce = str(getattr(res, "mode", "")) in ("BOTTOM_ABC_BOUNCE", "MAJOR_WAVE2_PULLBACK", "CORRECTIVE_ABC") or "反彈" in stage_e
        if inv_e and float(snap.price) < inv_e * 0.998 and bounce and "空頭推動" not in stage_e:
            res.face["badge_override"] = ("底部反彈結構失效警戒", "極早盤貫破", "#7F1D1D", "#FECACA")
            res.face["limit"] = f"底部反彈結構失效警戒｜現價 {fmt_px(snap.price)} 貫破失效線 {fmt_px(inv_e)}｜極早盤量能不預估"
            dual_e = getattr(res, "dual_scenario", None)
            if dual_e is not None and getattr(dual_e.primary, "rising", False):
                dual_e.primary.target_prices = []
            res.face["scripts"] = [
                ("甲〔失效〕", "貫破", f"現價 {fmt_px(snap.price)} 貫破失效線 {fmt_px(inv_e)}", "極早盤先停損，不沿用守穩"),
                ("乙〔量能〕", "不預估", "09:15 前不估算全日量", "量比不爆表"),
                ("丙〔解除〕", "站回", f"才解除警戒 {fmt_px(inv_e)}", "未站回前結構失效"),
            ]
        if getattr(res, "intent", None) is not None:
            res.intent.lines.insert(0, f"{idt.EARLY_NOTE}：沿用 T-1 已收盤判讀，今日K不納入")
    elif proj is None and getattr(res, "intent", None) is not None:
        res.intent.lines.insert(0, f"{idt.EARLY_NOTE}：沿用 T-1 已收盤判讀，今日K不納入")

    lv = idt.t1_levels(res, float(df_t1["close"].iloc[-1]))
    watch = idt.four_quadrant(snap, lv) if not gap else idt.IntradayWatch(scenario="GAP", lines=[gap])
    w_lines = idt.coord_lines(snap, watch)
    if mm.auction:
        w_lines.append(
            f"尾盤試撮中：以 13:25 最後實際成交 {fmt_close(snap.price)} 判讀"
            + (f"（模擬試撮價 {fmt_px(snap.sim_price)} 僅供參考，不觸發越線／破線警報）" if snap.sim_price else "")
        )
    w_lines += watch.lines
    if not gap:
        w_lines += idt.wick_gap_notes(snap, lv)
    w_lines.append(idt.DISCIPLINE)
    if res.face.get("limit_lock"):
        w_lines = [ln for ln in w_lines if "正常區間" not in ln]
        w_lines.insert(0, "跌停鎖死：不沿用正常區間。鎖死無流動性勿摸底")
    inv_now = getattr(res, "invalidation_price", None)
    stage_head = " ".join(str(x) for x in (res.stage_lines or [])[:8])
    try:
        inv_now_f = float(inv_now) if inv_now else 0.0
    except (TypeError, ValueError):
        inv_now_f = 0.0
    if (
        inv_now_f
        and float(snap.price) >= inv_now_f >= float(snap.price) * 0.97
        and "空頭" in stage_head
        and float(res.face.get("proj_ratio") or 0) >= 1.3
        and not any(k in str(res.face.get("limit") or "") for k in ("漲停鎖", "假突破", "跌破頸線", "打開跌停"))
    ):
        res.face["limit"] = f"盤中站回失效線 {fmt_px(inv_now_f)}（空頭化解觀察）｜待收盤站穩確認"
        res.face["badge_override"] = ("盤中站回失效線", "空頭化解觀察", "#14532D", "#86EFAC")
    bound_px = res.face.get("boundary")
    if (
        bound_px
        and not res.face.get("limit_lock")
        and float(snap.low) < float(bound_px) * 0.999
        and float(snap.price) >= float(bound_px)
        and not any(k in str(res.face.get("limit") or "") for k in ("站回失效", "假突破", "跌破頸線", "漲停鎖", "打開跌停", "低量破位"))
    ):
        back = f"盤中曾破分界 {fmt_px(bound_px)} 但已站回（換手測底中，待收盤站穩確認）"
        w_lines.insert(0, back)
        res.face["limit"] = back
        res.face["badge_override"] = ("盤中曾破分界但已站回", "待收盤確認", "#854D0E", "#FDE047")
    if res.face.get("live_break"):
        res.stage_lines = [ln for ln in (res.stage_lines or []) if "區間中段" not in str(ln)]
    cp = getattr(res, "chart_pattern", None)
    neck = float(getattr(cp, "neck", 0) or 0) if cp is not None else 0.0
    crossed_neck = bool(
        neck
        and float(snap.low) <= neck < float(snap.price)
        and not getattr(cp, "confirmed", False)
    )
    if crossed_neck and not res.face.get("badge_override") and not res.face.get("limit_lock"):
        neck_note = (
            f"盤中突破頸線 {fmt_px(neck)} 至 {fmt_px(snap.price)}"
            f"｜預估量比 {float(res.face.get('proj_ratio') or 0):.2f}x｜待收盤站穩確認"
        )
        res.face["limit"] = neck_note
        res.face["badge_override"] = ("盤中突破頸線", fmt_px(neck), "#14532D", "#86EFAC")
    live_line = str(res.face.get("limit") or "")
    if res.face.get("badge_override") and live_line:
        live_prefix = (
            "主力心態（盤後定格・累計量）" if mm.mode == idt.MODE_FROZEN
            else "主力心態（盤中暫判・累計量）" if is_em
            else "主力心態（盤中暫判・預估量）"
        )
        mf_now = getattr(res, "main_force", None)
        prefer_intent = "低檔承接" in str(getattr(mf_now, "tag", "") or "")
        res.stage_lines = [
            (
                f"{live_prefix}：{mf_now.tag}｜{mf_now.detail}"
                if prefer_intent and str(ln).startswith("主力心態")
                else f"{live_prefix}：{live_line}" if str(ln).startswith("主力心態") else ln
            )
            for ln in (res.stage_lines or [])
        ]
        w_lines = [
            ln for ln in w_lines
            if "跌停鎖死未解除" not in ln and "正常區間" not in ln and "洗盤／換手" not in ln and "未觸既有分界" not in ln
        ]
        if live_line not in w_lines:
            w_lines.insert(0, live_line)
    try:
        from face_guard import align_lower_rail

        align_lower_rail(res)
    except Exception:
        logger.debug("下軌對齊略過", exc_info=True)
    bad = idt.self_check(snap, watch)

    d = snap.today
    t1d = _ymd8(df_t1["date"].iloc[-1])
    early_naked = int(getattr(snap, "quote_min", 0) or 0) < 9 * 60 + 15
    if mm.mode == idt.MODE_FROZEN:
        naked_word = "當日裸K（盤後定格）"
    elif early_naked:
        naked_word = f"前日（{t1d[4:6]}/{t1d[6:]}）裸K"
    else:
        naked_word = "盤中暫判裸K（進行中）"

    def _naked(ln: Any) -> Any:
        s = str(ln)
        return s.replace("當日裸K", naked_word, 1) if "當日裸K" in s else ln

    res.stage_lines = [_naked(ln) for ln in (res.stage_lines or [])]
    if getattr(res, "intent", None) is not None:
        res.intent.lines = [_naked(ln) for ln in res.intent.lines]
    head = f"【{sid} {name}｜{d[4:6]}/{d[6:]} {snap.quote_ts} {snap.price_word} {fmt_close(snap.price)}】"
    basis = [
        f"資料口徑：{'盤中即時' if mm.mode == idt.MODE_LIVE else '盤後定格（待官方資料落地）'}｜"
        f"結構邊界、轉折、頸線、防守、失效線鎖定 T-1 {t1d[4:6]}/{t1d[6:]} 收盤；今日只動進行中K棒與預期路徑"
    ]
    if mm.mode == idt.MODE_FROZEN:
        if is_em:
            basis.append("盤後定格：沿用 15:00 最後成交價（待櫃買官方均價落地）")
        else:
            basis.append(f"盤後定格：沿用 {snap.quote_ts} 最後盤中報價，不倒退昨收（待官方日K落地自動切回盤後官方）")
    if is_em:
        basis.append("興櫃口徑：盤中＝即時最後成交價；無官方開盤價，實體／影線不判；收盤後改櫃買官方當日均價")
        circ = idt.em_circuit_note(snap.avg_price, snap.ref_price)
        if circ:
            basis.append(circ)
    if break_note:
        basis.append(break_note)
    delay = (
        idt.quote_delay_note(snap.built_min, snap.quote_min, snap.market, snap.disp_interval)
        if mm.mode == idt.MODE_LIVE else ""
    )
    if delay:
        basis.append(delay)
    if snap.halt_note:
        basis.append(f"{snap.halt_note}（沿用參考價 {fmt_px(snap.ref_price)}，不以 0 畫K）")
    basis.append(vol_line)
    try:
        from face_guard import apply_liquidity_period
        apply_liquidity_period(res)
    except Exception:
        pass
    if "突破" in str((res.face or {}).get("limit") or ""):
        res.flip_lines = [ln for ln in (getattr(res, "flip_lines", None) or []) if "長上影" not in str(ln)]
        res.stage_lines = [ln for ln in (res.stage_lines or []) if "長上影" not in str(ln) or "盤中" in str(ln)]
    limit_txt = str((res.face or {}).get("limit") or "")
    guard_word = (
        "防盤中假突破／打開"
        if any(k in limit_txt for k in ("突破", "漲停", "假突破", "打開", "轉強", "站上", "站回", "看目標"))
        else "防盤中假跌破"
    )
    w_lines = [ln.replace("防假突破／假跌破", guard_word) for ln in w_lines]
    if res.face.get("dual_track") and not str(res.face.get("dual_track")).startswith("最終以"):
        base_dt = str(res.face["dual_track"]).split("，防")[0]
        res.face["dual_track"] = f"{base_dt}，{guard_word}"
    if any(k in limit_txt for k in ("假突破", "遇壓")) and getattr(res, "intent", None) is not None:
        res.intent.lines = [ln for ln in res.intent.lines if "高檔派發" not in str(ln)]
    audit = None
    try:
        from chart_audit import apply_live_snapshot

        audit = apply_live_snapshot(res, snap)
        if audit is not None and audit.watch_lines:
            keep = [ln for ln in w_lines if any(k in str(ln) for k in ("尾盤試撮", "減資", "面額變更", "停牌", "不觸發"))]
            merged = list(audit.watch_lines)
            for ln in keep:
                if ln not in merged:
                    merged.append(ln)
            audit.watch_lines = merged
            w_lines = merged
            watch.lines = list(merged)
        res._live_audit = audit
        from chart_audit import append_huang_notes

        append_huang_notes(res, df_live, audit)
        for note in list(getattr(res, "stage_lines", None) or []):
            if note not in w_lines and any(k in str(note) for k in ("量比", "九波", "區間中段")):
                w_lines.append(str(note))
    except Exception:
        logger.debug("分析快照略過 sid=%s", sid, exc_info=True)
    roll = rolling_cadence("興櫃" if is_em or (audit is not None and audit.market == "興櫃") else "", mm.mode == idt.MODE_LIVE)
    if roll not in w_lines:
        w_lines.insert(0, roll)
    if audit is not None:
        audit.watch_lines = list(w_lines)
    rep = compose_report(res, df_live, sid, name).split("\n")
    rep[0] = head
    rep[1:1] = basis
    intent_title = (
        "【主力意圖判讀（盤後定格・累計量）】" if mm.mode == idt.MODE_FROZEN
        else "【主力意圖判讀（盤中暫判・裸K＋預估量）】"
    )
    rep = [
        (intent_title if ln == "【主力意圖判讀（裸K＋價量）】" else ln) for ln in rep
    ]
    if is_em or (audit is not None and audit.market == "興櫃"):
        phrase = idt.close_phrase(snap.market)

        def _clk(s: str) -> str:
            s = str(s).replace("待 13:30 收盤", f"待 {phrase}")
            s = s.replace("以 13:30 收盤", f"以 {phrase}")
            s = s.replace("13:30 收盤", phrase)
            return s.replace("13:30", "15:00")

        rep = [_clk(ln) for ln in rep]
        face_live = res.face or {}
        if face_live.get("limit"):
            face_live["limit"] = _clk(str(face_live["limit"]))
        if face_live.get("scripts"):
            face_live["scripts"] = [tuple(_clk(x) if isinstance(x, str) else x for x in card) for card in face_live["scripts"]]
        w_lines = [_clk(ln) for ln in w_lines]
    if "【持股週期與上下雙向防守】" in rep:
        i0 = rep.index("【持股週期與上下雙向防守】")
        rep = rep[:i0]
    elif rep and rep[-1] == FOOTER:
        rep = rep[:-1]
    if res.face.get("badge_override"):
        rep = [ln for ln in rep if "跌停鎖死未解除" not in ln and "未觸既有分界" not in ln]
    rep += ["【盤中即時盯盤與後續關卡注意】", *[f"· {t}" for t in w_lines], FOOTER]
    report = "\n".join(rep)
    if audit is not None:
        from chart_audit import ChartAuditError, reconcile_report, validate_chart_and_report

        report = reconcile_report(report, audit)
        if FOOTER not in report:
            report = report.rstrip() + "\n" + FOOTER
        w_lines = list(audit.watch_lines)
        try:
            meta = audit.as_meta()
            from chart_audit import painted_badge
            from ui_theme import badge_line

            drawn = painted_badge(res)
            meta["painted_badge"] = " ".join(str(x) for x in drawn[:2]) if drawn else ""
            meta["badge"] = str(drawn[0]) if drawn else ""
            meta["badge_sub"] = str(drawn[1]) if drawn and len(drawn) > 1 else ""
            stock_h = _scenario_header_stock(sid, name, path)
            frozen_now = mm.mode == idt.MODE_FROZEN
            bar_when = None
            if len(str(snap.today)) == 8 and snap.quote_ts:
                try:
                    hh, mi = str(snap.quote_ts)[:5].split(":")
                    bar_when = datetime.strptime(snap.today, "%Y%m%d").replace(
                        hour=int(hh), minute=int(mi), tzinfo=ZoneInfo("Asia/Taipei"),
                    )
                except ValueError:
                    bar_when = None
            from ui_theme import observation_stamp

            meta["sid"] = sid
            meta["header"] = badge_line(stock_h) + "\n情境預估｜" + observation_stamp(
                bar_when, live=mm.mode == idt.MODE_LIVE, frozen=frozen_now,
                market=str(stock_h.get("market") or ""),
            )
            meta["inset_title"] = _inset_headline(res, "60分K", "")
            meta["inv_label"] = bounce_inv_label(res) if audit.layer == 2 else ""
            meta["arrows"] = list((res.face or {}).get("arrow_texts") or [])
            meta["subwave_labels"] = list(audit.subwave_labels)
            cards = (res.face or {}).get("scripts") or []
            meta["scripts"] = "\n".join(" ".join(str(x) for x in card) for card in cards)
            meta["script_bodies"] = [str(c[2]) for c in cards if len(c) > 2]
            validate_chart_and_report(audit, report, meta)
        except ChartAuditError as exc:
            logger.warning("體檢未過 sid=%s %s", sid, exc)
            _px_digits_release()
            return None, f"{sid}　體檢未過：{exc}。不是買訊。", {"audit_fail": list(exc.failures)}
    anchor = _us_anchor_line(industry_tags_for(sid, path), sid, path)
    shown = anchor if str(anchor).startswith("美股") else f"美股雙錨：{anchor}"
    if audit is not None:
        us_pct = 0.0
        hit = re.search(r"([+-]?\d+(?:\.\d+)?)%", str(anchor))
        if hit:
            us_pct = float(hit.group(1))
        from chart_audit import compute_scenario_probabilities

        audit.script_probs = compute_scenario_probabilities(
            res, audit, getattr(res, "main_force", None), us_pct,
        )
        face_now = res.face if isinstance(getattr(res, "face", None), dict) else {}
        meta_face = dict(face_now.get("audit") or {})
        meta_face["script_probs"] = tuple(audit.script_probs)
        face_now["audit"] = meta_face
        prob_line = (
            f"滾動推演機率・非買訊｜甲 {audit.script_probs[0]}%"
            f"｜乙 {audit.script_probs[1]}%｜丙 {audit.script_probs[2]}%"
        )
        if prob_line not in report:
            report = report.replace(FOOTER, prob_line, 1)
    if "美股雙錨" not in report:
        report = report.replace(FOOTER, f"{shown}\n{FOOTER}", 1)
    res.detailed_report_text = report
    key_stage = [
        ln for ln in res.stage_lines
        if ln.startswith(("結構路由", "處置狀態", idt.confirm_prefix(tfm), idt.confirm_prefix("60m")))
    ]
    lead = [ln for ln in res.stage_lines if ln not in key_stage][:1]
    cap_src = [
        head, *basis, *key_stage[:1], *lead, *key_stage[1:],
        "【盤中即時盯盤與後續關卡注意】", *[f"· {t}" for t in w_lines], FOOTER,
    ]
    caption = _clip_caption("\n".join(cap_src), 900)

    panel: List[Tuple[str, str]] = []
    src_lines = [
        ln for ln in watch.lines
        if not (
            (res.face.get("limit_lock") or res.face.get("badge_override"))
            and "正常區間" in ln
        )
    ]
    first = src_lines[0] if src_lines else ""
    if res.face.get("badge_override") and res.face.get("limit"):
        first = str(res.face.get("limit"))
    first = re.sub(r"^警戒(（最高級）)?：", "", re.sub(r"（[^（）]*）", "", first))
    first = re.sub(r"^盤中[：:]", "", first).strip()
    watch_key = "警戒" if watch.scenario in ("S3", "S4", "B-DOWN", "GAP") else "狀態"
    panel.append((watch_key, first))
    if res.face is None:
        res.face = {}
    if first:
        res.face["watch"] = f"{watch_key}：{first}"
    for ln in watch.lines[1:]:
        if ln.startswith("等等往上注意："):
            panel.append(("往上", re.sub(r"（[^（）]*）", "", ln.split("：", 1)[1])))
        elif ln.startswith("等等往下注意："):
            panel.append(("往下", re.sub(r"（[^（）]*）", "", ln.split("：", 1)[1])))
    panel.append(("紀律", "看收盤確認；破防守則停"))
    rest = f"｜今高 {fmt_px(snap.high)}／今低 {fmt_px(snap.low)}｜{vol_lots}" + (
        f"（預估 {proj:,.0f} 張）" if proj is not None and mm.mode == idt.MODE_LIVE and not mm.early and not disp_live else ""
    )
    if mm.mode == idt.MODE_LIVE and int(getattr(snap, "built_min", 0) or 0) - int(getattr(snap, "quote_min", 0) or 0) > 10:
        rest += "｜⚠️ 延遲報價"
    view = {
        "tag": ("尾盤試撮中" if mm.auction else ""),
        "price_word": snap.price_word,
        "price_txt": fmt_close(snap.price),
        "chg": snap.chg_pct,
        "rest": rest,
        "warn": delay,
        "frozen": mm.mode == idt.MODE_FROZEN,
        "price_label": f"{'盤後定格' if mm.mode == idt.MODE_FROZEN else '盤中現價'} {fmt_close(snap.price)}",
        "marks": {} if gap else watch.marks,
        "panel": panel,
    }
    painted = render_scenario_layout(
        df_live, res, stock_id=sid, stock_name=name, out_path=out,
        sub_bars=mag, sub_tf=tfm if mag else "none", is_live=True, want_tf=tfm, intraday=view,
        industry_tags=industry_tags_for(sid, path), db_path=path,
    )
    if not painted or not os.path.isfile(str(painted)):
        _px_digits_release()
        return None, caption, {}
    meta = {
        "mode": str(getattr(res, "mode", "") or ""),
        "market_mode": mm.mode,
        "market_mode_reason": mm.reason,
        "magnifier_tf": tfm,
        "subwave_tf": tfm,
        "quote_ts": snap.quote_ts,
        "price": snap.price,
        "scenario": watch.scenario,
        "self_check_bad": bad,
        "title_badge": t1_res_badge,
        "targets": dict(getattr(res, "targets", None) or {}),
        "invalidation_price": getattr(res, "invalidation_price", None),
        "as_of": snap.today,
        "engine_version": str(ENGINE_VERSION),
        "up_watch": watch.up_watch,
        "down_watch": watch.down_watch,
        "marks": watch.marks,
    }
    meta["report"] = report
    try:
        from wave_caption_html import build_wave_html_caption

        frozen = mm.mode == idt.MODE_FROZEN
        meta["caption_html"] = _telegram_caption_finalize(
            build_wave_html_caption(
                sid, name, res, price=float(snap.price), chg_pct=float(snap.chg_pct or 0.0),
                vol_lots=float(snap.cum_lots or 0) or None,
                price_word=f"{'盤後定格' if frozen else '盤中'} {snap.quote_ts}",
                ladder_word="盤後定格" if frozen else "盤中現價",
                head_note=f"關卡鎖 T-1 {t1d[4:6]}/{t1d[6:]} 收盤；今日只看現價位置",
            ),
            is_intraday=True,
            as_of=str(snap.today or t1_ymd or ""),
            ts_label=str(getattr(snap, "quote_ts", "") or ""),
            ssot=ssot,
            already_html=True,
        )
    except Exception:
        logger.debug("盤中 HTML 階梯說明略過 sid=%s", sid, exc_info=True)
    cap = _telegram_caption_finalize(
        _sync_caption_entry(caption, res),
        is_intraday=True,
        as_of=str(snap.today or t1_ymd or ""),
        ts_label=str(getattr(snap, "quote_ts", "") or ""),
        ssot=ssot,
    )
    if os.path.isfile(str(painted)):
        with _SF_RENDER_LOCK:
            if len(_SF_LIVE_MEMO) >= _SF_RENDER_MEMO_MAX:
                _SF_LIVE_MEMO.clear()
            _SF_LIVE_MEMO[key] = (time.monotonic(), idt.ttl_for(mm.mode), str(painted), cap, dict(meta))
    _px_digits_release()
    return str(painted), cap, meta


def render_scenario_forecast(
    stock_id: str,
    db_path: str,
    out_path: str,
    *,
    card: Optional[Dict[str, Any]] = None,
    snapshot: Any = None,
    notice: str = "",
) -> Tuple[Optional[str], str, Dict[str, Any]]:
    """渲情境預估圖。回 (path|None, caption, meta)。失敗 path=None，不准拋到查股主路徑。

    snapshot（intraday_dual_track.IntradaySnapshot，模式 A／B）：走盤中雙軌，結構鎖 T-1；
    notice：即時抓不到而降級回官方時，標頭醒目提示。

    官方原柱選點／浪階；盤中有決策卡真報價時，縮圖末日 K／量與趨勢（隧道／浪）
    疊同卡（與圖一～四同源 `overlay_live_face_from_card`），不准假柱。
    """
    sid = str(stock_id or "").strip()
    path = str(db_path or "").strip()
    out = str(out_path or "").strip()
    empty_meta: Dict[str, Any] = {}
    if not sid or not path or not out:
        return None, "情境預估暫略（參數不足）。不是買訊。", empty_meta
    # 進函式先查短 TTL：命中就不載整窗／不推浪／不進 Agg（指紋含末日柱＋卡＋規則）
    if snapshot is not None and getattr(getattr(snapshot, "mode", None), "live", False):
        from elliott_wave_engine import _px_digits

        _px_token = _px_digits.set(_px_digits.get())
        try:
            return _render_intraday(sid, path, out, snapshot)
        finally:
            _px_digits.reset(_px_token)
    memo_key = _scenario_memo_key(sid, path, card if isinstance(card, dict) else None)
    if memo_key[3] and not notice:
        warm0 = _sf_memo_get(memo_key, out)
        if (
            warm0
            and warm0[0]
            and os.path.isfile(warm0[0])
            and os.path.getsize(warm0[0]) >= 18_000
        ):
            return warm0[0], str(warm0[1] or ""), dict(warm0[2] or {})
    try:
        from elliott_wave_engine import (
            ENGINE_VERSION,
            analyze_wave_structure,
            ohlcv_from_rows,
            render_wave_forecast_chart,
        )
        work = load_scenario_frame(sid, path)
        all_rows = _rows_from_df(work)
        # 查詢當下：決策卡盤中真開高低收＋量疊臉柱（與圖一～四同源），不准假柱。
        if isinstance(card, dict) and card.get("is_live"):
            try:
                from live_quote import overlay_live_face_from_card

                over = overlay_live_face_from_card(
                    all_rows, card, stock_id=sid
                )
                if isinstance(over, list) and len(over) >= len(all_rows):
                    name0 = str(all_rows[-1].get("stock_name") or "") if all_rows else ""
                    cleaned: List[Dict[str, Any]] = []
                    for r in over:
                        if not isinstance(r, dict):
                            continue
                        try:
                            o = float(r.get("open") or 0)
                            h = float(r.get("high") or 0)
                            lo = float(r.get("low") or 0)
                            c = float(r.get("close") or 0)
                            v = float(r.get("volume") or 0)
                        except Exception:
                            continue
                        if h <= 0 or lo <= 0 or c <= 0:
                            continue
                        cleaned.append(
                            {
                                "date": str(r.get("date") or ""),
                                "stock_name": str(r.get("stock_name") or name0),
                                "open": o,
                                "high": h,
                                "low": lo,
                                "close": c,
                                "volume": v,
                                "is_live": bool(r.get("is_live")),
                            }
                        )
                    if len(cleaned) >= _MIN_BARS:
                        all_rows = cleaned
            except Exception:
                logger.debug("情境預估疊盤中臉柱略過 sid=%s", sid, exc_info=True)
        if len(all_rows) < _MIN_BARS:
            return (
                None,
                f"{sid}　情境預估暫略（官方日K不足）。不是買訊。",
                empty_meta,
            )
        rows = list(all_rows)
        rows, break_note = _crop_price_break(rows)
        from market_board import resolve_stock_name, usable_stock_name

        name = resolve_stock_name(path, sid, *(r.get("stock_name") for r in rows[-8:]))
        if name:
            for row in rows:
                if not usable_stock_name(row.get("stock_name")):
                    row["stock_name"] = name
        df = ohlcv_from_rows(rows)
        disp = None
        try:
            from disposition_status import disposition_for

            disp = disposition_for(sid, path, _ymd8(df["date"].iloc[-1]))
        except Exception:
            logger.debug("處置狀態略過 sid=%s", sid, exc_info=True)
        last_ymd = _ymd8(df["date"].iloc[-1])
        stale_days = _quote_lag_days(path, last_ymd)
        first_ymd = _ymd8(df["date"].iloc[max(0, len(df) - 40)])
        bars60: List[Dict[str, Any]] = []
        route_bars: List[Dict[str, Any]] = []
        sub_bars: List[Dict[str, Any]] = []
        sub_tf = "none"
        try:
            sub_bars, sub_tf = load_subwave_bars(sid, path, "30m", first_ymd, last_ymd)
            if sub_tf not in ("30m", "60m"):
                sub_bars, sub_tf = [], "none"
            from kline_hop import load_minute_bars as _load_60
            bars60 = [b for b in (_load_60(sid, "60", path) or []) if str(b.get("t") or "")[:8] <= last_ymd]
            if not bars60:
                bars60, tf60 = load_subwave_bars(sid, path, "60m", first_ymd, last_ymd)
                if tf60 != "60m":
                    bars60 = []
            route_bars = list(bars60)
            from wave_confirm_60m import clean_60m as _clean_60

            raw60 = _clean_60(bars60)
            if bars60:
                from wave_confirm_60m import snap_to_daily

                bars60 = snap_to_daily(bars60, df)
            if raw60:
                sub_bars, sub_tf = raw60, "60m"
            elif sub_tf == "none" and bars60:
                sub_bars, sub_tf = bars60, "60m"
        except Exception:
            logger.debug("分K載入略過 sid=%s", sid, exc_info=True)
            bars60, route_bars, sub_bars, sub_tf = [], [], [], "none"
        is_em = "quote_source" in work.columns and str(work["quote_source"].iloc[-1]) == "emerging_quotes"
        res = analyze_wave_structure(df, sid, name, disposition=disp, bars60=route_bars, open_is_ref=is_em)
        ssot_close = _telegram_ssot_try(res, sid, path, as_of=str(last_ymd or ""), mode="close")
        out = _guard_chart_out(out, sid, is_intraday=False, as_of=str(last_ymd or ""))
        if not isinstance(getattr(res, "face", None), dict):
            res.face = {}
        res.face["official_pct"] = _official_change_pct(path, sid, last_ymd, is_em)
        if stale_days > 5:
            stamp = f"{last_ymd[:4]}/{last_ymd[4:6]}/{last_ymd[6:8]}" if len(last_ymd) == 8 else last_ymd
            note = f"資料過期：最新日K {stamp} 落後市場最新交易日 {stale_days} 日"
            res.stage_lines = [note] + [ln for ln in (res.stage_lines or []) if "資料過期" not in str(ln)]
            res.face["stale_days"] = stale_days
            res.face["badge_override"] = ("資料過期", f"日K停在 {stamp[5:]}", "#7F1D1D", "#FECACA")
            res.face["headline"] = "資料過期"
        if not bars60 and sub_bars:
            _fill_minute_confirm(res, sub_bars, sub_tf, df, sid, name)
        try:
            from kline_hop import limit_lock_note, load_minute_bars

            prev = float(df["close"].iloc[-2]) if len(df) > 1 else 0.0
            m15 = load_minute_bars(sid, "15", path) or bars60
            note = limit_lock_note(m15, prev, last_ymd)
            mf_tag = str(getattr(getattr(res, "main_force", None), "tag", "") or "")
            if note and "爆量打開" not in note and "跌停" not in mf_tag:
                res.face["limit"] = note
            official_v = float(df["volume"].iloc[-1]) if "volume" in df.columns else 0.0
            if official_v >= 1:
                res.face["official_volume"] = official_v
            else:
                res.face["zero_volume"] = True
                res.face["limit"] = "無成交・量價不判"
            from face_guard import apply_liquidity_period
            from elliott_wave_engine import compose_report

            apply_liquidity_period(res)
            res.detailed_report_text = compose_report(res, df, sid, name)
        except Exception:
            logger.debug("跌停打開註記略過 sid=%s", sid, exc_info=True)
        basis_lines: List[str] = []
        if is_em:
            res.quote_basis = "emerging"
            basis_lines.append("資料口徑：興櫃日K（收盤＝櫃買官方當日均價；開盤欄＝前日均價）")
        if break_note:
            basis_lines.append(break_note)
        if basis_lines or notice:
            rep_lines = str(res.detailed_report_text or "").split("\n")
            rep_lines[1:1] = basis_lines
            if notice:
                rep_lines.insert(0, f"⚠️ {notice}")
            res.detailed_report_text = "\n".join(rep_lines)
        try:
            from types import SimpleNamespace
            from chart_audit import append_huang_notes, build_snapshot, compute_scenario_probabilities
            from elliott_wave_engine import FOOTER as _FOOTER

            prev_c = float(df["close"].iloc[-2]) if len(df) > 1 else float(df["close"].iloc[-1])
            quote = SimpleNamespace(
                price=float(df["close"].iloc[-1]),
                open=float(df["open"].iloc[-1]),
                high=float(df["high"].iloc[-1]),
                low=float(df["low"].iloc[-1]),
                ref_price=prev_c,
                t1_close=prev_c,
                market=_scenario_market(sid, path) or ("興櫃" if is_em else ""),
                cum_lots=float(df["volume"].iloc[-1]) if "volume" in df.columns else 0.0,
            )
            audit = build_snapshot(res, quote)
            anchor = _us_anchor_line(industry_tags_for(sid, path), sid, path)
            us_pct = 0.0
            hit = re.search(r"([+-]?\d+(?:\.\d+)?)%", str(anchor))
            if hit:
                us_pct = float(hit.group(1))
            audit.script_probs = compute_scenario_probabilities(
                res, audit, getattr(res, "main_force", None), us_pct,
            )
            res._live_audit = audit
            append_huang_notes(res, df, audit)
            face_now = res.face if isinstance(getattr(res, "face", None), dict) else {}
            face_now["audit"] = audit.as_meta()
            res.face = face_now
            roll = rolling_cadence("興櫃" if is_em else "", False)
            a, b, c = audit.script_probs
            prob_line = f"滾動推演機率・非買訊｜甲 {a}%｜乙 {b}%｜丙 {c}%"
            report_now = str(res.detailed_report_text or "")
            extra = [
                str(n) for n in (res.stage_lines or [])
                if any(k in str(n) for k in ("量比", "九波", "區間中段")) and str(n) not in report_now
            ]
            bits = ["【盤中即時盯盤與後續關卡注意】", f"· {roll}", *[f"· {n}" for n in extra], prob_line]
            if not notice and _FOOTER in report_now and prob_line not in report_now:
                res.detailed_report_text = report_now.replace(_FOOTER, "\n".join(bits), 1)
            elif notice and _FOOTER in report_now and prob_line not in report_now:
                res.detailed_report_text = report_now.replace(_FOOTER, prob_line, 1)
        except Exception:
            logger.debug("推演機率略過 sid=%s", sid, exc_info=True)
        want_tf = "30m" if sub_tf == "30m" else "60m"
        is_live_bar = bool(rows and rows[-1].get("is_live"))
        try:
            painted = render_scenario_layout(
                df,
                res,
                stock_id=sid,
                stock_name=name,
                out_path=out,
                sub_bars=sub_bars,
                sub_tf=sub_tf,
                is_live=is_live_bar,
                want_tf=want_tf,
                notice=notice,
                industry_tags=industry_tags_for(sid, path),
                db_path=path,
            )
        except Exception:
            logger.exception("情境預估新版面失敗、退回引擎圖 sid=%s", sid)
            painted = render_wave_forecast_chart(
                df,
                res,
                stock_id=sid,
                stock_name=name,
                out_path=out,
            )
        if not painted or not os.path.isfile(str(painted)):
            return None, f"{sid}　情境預估暫略。不是買訊。", empty_meta
        report = str(getattr(res, "detailed_report_text", "") or "")
        anchor = _us_anchor_line(industry_tags_for(sid, path), sid, path)
        shown = anchor if str(anchor).startswith("美股") else f"美股雙錨：{anchor}"
        if shown and "美股雙錨" not in report:
            from elliott_wave_engine import FOOTER as _FOOTER
            report = report.replace(_FOOTER, f"{shown}\n{_FOOTER}", 1)
        badge = str(getattr(res, "title_badge", "") or "")
        from elliott_wave_engine import FOOTER as _EW_FOOTER

        base_cap = report or f"{sid} {name}｜{badge}\n{_EW_FOOTER}"
        if "非買訊" not in base_cap:
            base_cap = f"{base_cap.rstrip()}\n{_EW_FOOTER}"
        cap = _telegram_caption_finalize(
            _sync_caption_entry(_clip_caption(base_cap, 900), res),
            is_intraday=False,
            as_of=str(last_ymd or ""),
            ssot=ssot_close,
        )
        as_of = ""
        try:
            as_of = str(rows[-1].get("date") or "")[:10]
        except Exception:
            as_of = ""
        # 舊 DC 未來軸欄：用浪段／箱幅推估差異化 future_bars，避免全家同一終點
        fut_bars = _scenario_future_bars(res, df)
        meta_out = {
            "mode": str(getattr(res, "mode", "") or ""),
            "targets": dict(getattr(res, "targets", None) or {}),
            "invalidation_price": getattr(res, "invalidation_price", None),
            "as_of": as_of,
            "engine_version": str(ENGINE_VERSION),
            "subwave_tf": sub_tf,
            "subwave_tf_want": want_tf,
            "disposition": ((disp.tag or disp.post_tag) if disp is not None else ""),
            "main_force": (res.main_force.tag if getattr(res, "main_force", None) else ""),
            "wave4_state": (res.wave4_state.state if getattr(res, "wave4_state", None) else ""),
            "title_badge": badge,
            "report": report,
            "close": float(df["close"].iloc[-1]),
            "stock_name": name,
            "script_probs": list((((getattr(res, "face", None) or {}).get("audit") or {}).get("script_probs") or [])),
            "structure": str((((getattr(res, "face", None) or {}).get("badge_override") or ("",))[0]) or badge),
            "defense": getattr(getattr(res, "plan", None), "trail_stop", None),
            "filter_note": "；".join(
                str(n) for n in (getattr(res, "stage_lines", None) or [])
                if any(k in str(n) for k in ("量比", "九波", "區間中段", "長黑"))
            ),
            "confidence_note": str(getattr(res, "confidence_note", "") or ""),
            # 舊鍵保留空殼，避免 silent_verify／舊測硬取爆
            "vegas": {},
            "desc_press": {},
            "ladders": [],
            "wave": {
                "state": str(getattr(res, "mode", "") or ""),
                "labels": [],
                "bubble": list(getattr(res, "chart_summary_lines", None) or [])[:4],
                "future_bars": float(fut_bars),
            },
            "paths": [],
        }
        try:
            from wave_caption_html import build_wave_html_caption

            c_last = float(df["close"].iloc[-1])
            c_prev = float(df["close"].iloc[-2]) if len(df) > 1 else c_last
            meta_out["caption_html"] = _telegram_caption_finalize(
                build_wave_html_caption(
                    sid, name, res, price=c_last,
                    chg_pct=(c_last - c_prev) / c_prev * 100.0 if c_prev else 0.0,
                    vol_lots=float(df["volume"].iloc[-1]),
                    price_word="盤中" if is_live_bar else ("收盤（櫃買均價）" if is_em else "收盤"),
                    ladder_word="盤中現價" if is_live_bar else "當前收盤",
                    head_note=f"⚠️ {notice}" if notice else "",
                ),
                is_intraday=False,
                as_of=str(last_ymd or ""),
                ssot=ssot_close,
                already_html=True,
            )
        except Exception:
            logger.debug("HTML 階梯說明略過 sid=%s", sid, exc_info=True)
        try:
            if not notice:
                memo_key_after = _scenario_memo_key(
                    sid, path, card if isinstance(card, dict) else None
                )
                _sf_memo_put(memo_key_after, str(painted), cap, meta_out)
        except Exception:
            logger.debug("scenario memo put fail sid=%s", sid, exc_info=True)
        _px_digits_release()
        return str(painted), cap, meta_out
    except Exception:
        logger.exception("情境預估渲圖失敗 sid=%s", sid)
        _px_digits_release()
        return None, f"{sid}　情境預估暫略。不是買訊。", empty_meta


def __getattr__(name: str):
    """舊測試仍從本模組取相容函式；本體在 scenario_dc_legacy，主渲染不執行那段原始碼。"""
    import scenario_dc_legacy as legacy

    if not getattr(legacy, "_bound", False):
        for key, val in globals().items():
            if key in legacy.__dict__ or key.startswith("__"):
                continue
            setattr(legacy, key, val)
        legacy._bound = True
    if hasattr(legacy, name):
        return getattr(legacy, name)
    raise AttributeError(name)
