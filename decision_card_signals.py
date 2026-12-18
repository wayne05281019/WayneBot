# -*- coding: utf-8 -*-
"""高低決策卡欄位語意 — 海選／高低卡須跟這套一致，勿另寫平行公式。

對照來源：
- wayne_navigator.get_decision_card（獲利／預警／高低）
- profit_cell_style（獲利格：貼零、剛離零實綠底）
- scan_double_green_breakout（雙綠脫離掃描，已併入黃金買點／leave_zero）

使用者傳過的範本卡（南亞 8234 等）是驗收標準；細節殘差見 形態學/未完成對齊.md
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

_TAIPEI = ZoneInfo("Asia/Taipei")

# 黃金買點桶（leave_zero）：卡片綠底雖在 >5% 時仍可能成立，但海選不收已噴段（使用者回饋 5%+ 不像剛起步）
LEAVE_ZERO_SCREEN_MAX_PCT = 5.0
# 創中長線新高時，溫度計 ≥80 要少追（CaryBot：溫度是領先指標）。
TEMP_ATH_WATCH = 80.0
# K20高：收盤須貼近 20 日收盤高（CaryBot 9/2 穩懋 469.5 / 492 ≈ 95.4%）。
K20_HIGH_NEAR = 0.95


def taipei_now(now: datetime | None = None) -> datetime:
    """決策卡產出時鐘：台北時間。"""
    if now is None:
        now = datetime.now(_TAIPEI)
    if now.tzinfo is None:
        return now.replace(tzinfo=_TAIPEI)
    return now.astimezone(_TAIPEI)


def _ymd8(date_val) -> str:
    d = str(date_val or "").strip().replace("-", "").replace("/", "")
    return d[:8] if len(d) >= 8 and d[:8].isdigit() else ""


def format_ymd_slash(date_val) -> str:
    d = str(date_val or "").strip()
    if len(d) == 8 and d.isdigit():
        return f"{d[0:4]}/{d[4:6]}/{d[6:8]}"
    if len(d) >= 10 and d[4] in "-/" and d[7] in "-/":
        return f"{d[0:4]}/{d[5:7]}/{d[8:10]}"
    return d


def format_ymd_slash_weekday(date_val) -> str:
    """20260910 → 2026/09/10（四）。圖戳日期一律帶星期。"""
    ymd = _ymd8(date_val)
    if ymd:
        try:
            from trading_calendar import format_trading_date_zh

            return format_trading_date_zh(ymd)
        except Exception:
            pass
    return format_ymd_slash(date_val)


def _parse_stamp_dt(generated_at: datetime | str | None) -> datetime:
    if isinstance(generated_at, datetime):
        return taipei_now(generated_at)
    raw = str(generated_at or "").strip()
    if raw:
        blob = raw.replace("T", " ").replace("／", "/").replace("－", "-")
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M"):
            try:
                return taipei_now(datetime.strptime(blob[:19], fmt))
            except ValueError:
                continue
        parts = blob.split()
        if parts and ":" in parts[-1]:
            clock = parts[-1][:8]
            try:
                today = taipei_now().strftime("%Y-%m-%d")
                return taipei_now(datetime.strptime(f"{today} {clock}", "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                try:
                    today = taipei_now().strftime("%Y-%m-%d")
                    return taipei_now(datetime.strptime(f"{today} {clock[:5]}", "%Y-%m-%d %H:%M"))
                except ValueError:
                    pass
    return taipei_now()


# 上市／上櫃現股 13:30 收；興櫃 15:00 收。圖戳收盤標籤分開，不准互套。
_REGULAR_CLOSE_LABEL = "13:30收盤"
_EMERGING_CLOSE_LABEL = "15:00收盤"


def stamp_emerging_flag(
    *,
    emerging: bool | None = None,
    quote_source: str = "",
    listing: str = "",
    market: str = "",
    stock_id: str = "",
    db_path: str | None = None,
) -> bool:
    """共用：這張有股價的圖要不要走興櫃收盤規則。線索優先於布林預設。"""
    qs = str(quote_source or "").strip().lower()
    if qs in ("emerging_quotes", "em", "emerging", "esb"):
        return True
    face = str(listing or market or "").strip()
    if face.startswith("興櫃") or face.upper() in ("EM", "EMERGING", "ESB"):
        return True
    if emerging is True:
        return True
    sid = str(stock_id or "").strip()
    if sid:
        try:
            from universe import stock_is_emerging

            if stock_is_emerging(sid, db_path, quote_source=quote_source):
                return True
        except Exception:
            pass
    if emerging is False:
        return False
    return False


def board_close_clock_label(*, emerging: bool = False) -> str:
    """收盤後圖戳：一般股 13:30；興櫃 15:00。"""
    return _EMERGING_CLOSE_LABEL if emerging else _REGULAR_CLOSE_LABEL


def _in_board_session(dt: datetime, *, emerging: bool = False) -> bool:
    """上市櫃 09:00～未滿 13:30；興櫃 09:00～未滿 15:00。收盤當下不算盤中。

    須為台股開市日（週一～五且非國定假／補假／北市停班）。
    只看 weekday 會把國慶補假等平日休市誤判成盤中。
    """
    dt = taipei_now(dt)
    ymd = dt.strftime("%Y%m%d")
    try:
        from trading_calendar import is_tw_open_calendar_day

        if not is_tw_open_calendar_day(ymd):
            return False
    except Exception:
        if dt.weekday() >= 5:
            return False
    hm = dt.hour * 60 + dt.minute
    end = 15 * 60 if emerging else 13 * 60 + 30
    return 9 * 60 <= hm < end


def _in_cash_session(dt: datetime) -> bool:
    """上市櫃現股 09:00～13:30；13:30 當下已收盤。"""
    return _in_board_session(dt, emerging=False)


def format_card_query_stamp(
    *,
    is_live: bool,
    latest_date="",
    generated_at: datetime | str | None = None,
    emerging: bool = False,
    quote_source: str = "",
    listing: str = "",
    market: str = "",
    stock_id: str = "",
    db_path: str | None = None,
) -> Tuple[str, str]:
    """有股價的出圖右上角／頭欄：日期帶星期，永遠配查詢產出時刻（Asia/Taipei）。

    該板盤中一律寫當下 HH:MM（一般股未滿 13:30；興櫃未滿 15:00），
    與 is_live（價欄是不是即時列）分開：盤中不准改成收盤標籤。
    興櫃 15:00 前不准套「13:30收盤」。
    已過該板收盤或週末：寫該板收盤標籤，不要寫晚上牆鐘。
    """
    em = stamp_emerging_flag(
        emerging=emerging,
        quote_source=quote_source,
        listing=listing,
        market=market,
        stock_id=stock_id,
        db_path=db_path,
    )
    dt = _parse_stamp_dt(generated_at)
    date_s = format_ymd_slash_weekday(latest_date)
    if not date_s:
        date_s = format_ymd_slash_weekday(dt.strftime("%Y%m%d"))
    in_sess = _in_board_session(dt, emerging=em)
    if in_sess:
        # 該板盤中：一律查詢當下（一般股未滿 13:30；興櫃未滿 15:00）。
        # is_live 只影響價欄是不是即時列，不准把盤中查詢時間改成收盤標籤。
        clock = f"盤中 {dt.strftime('%H:%M')}"
    else:
        clock = board_close_clock_label(emerging=em)
    date_s = re.sub(r"[（(](.)[）)]\s*[（(]\1[）)]", r"（\1）", str(date_s or ""))
    return date_s, clock


def format_produced_clock(
    *,
    generated_at: datetime | str | None = None,
    emerging: bool = False,
    quote_source: str = "",
    listing: str = "",
    market: str = "",
    stock_id: str = "",
    db_path: str | None = None,
) -> str:
    """這張圖產出時刻：盤中 HH:MM，否則該板收盤標籤。"""
    _, clock = format_card_query_stamp(
        is_live=True,
        generated_at=generated_at,
        emerging=emerging,
        quote_source=quote_source,
        listing=listing,
        market=market,
        stock_id=stock_id,
        db_path=db_path,
    )
    return clock


def _quote_datetimes(df) -> pd.Series:
    return pd.to_datetime(df["date"].astype(str), format="%Y%m%d", errors="coerce")


def _cal60_lows_array(df, *, close_col: str = "close") -> np.ndarray:
    """逐日 60 曆日收盤低。只 parse 一次日期，結果須與逐列 cal60_low_close_at 相同。

    窗是日曆日不是交易日：連假後（例如 2026 中秋＋教師節，表列 9/24→9/29）
    舊谷底滾出窗外會讓獲利％斷崖，這是正確行為，不准改成 20 日低或 60 根低去「修」。
    """
    dts = _quote_datetimes(df)
    closes = pd.to_numeric(df[close_col], errors="coerce").to_numpy(dtype=float)
    n = len(closes)
    if n == 0:
        return np.zeros(0, dtype=float)
    d = dts.to_numpy(dtype="datetime64[ns]")
    window_lo = d - np.timedelta64(60, "D")
    dj = d[None, :]
    mask = (dj >= window_lo[:, None]) & (dj <= d[:, None])
    # 無量 0 元假 K 不能當 60 曆日低。算進 min 會得到 0，後面再把壞地板改成
    # 當天收盤，整段獲利變 0.0%（2438 翔耀 7/6 假K → 9/4 以前全綠零）。
    valid = np.isfinite(closes) & (closes > 0)
    cj = np.where(valid, closes, np.nan)[None, :]
    usable = mask & np.isfinite(cj)
    filled = np.where(usable, cj, np.inf)
    floors = filled.min(axis=1)
    floors = np.where(np.isfinite(floors), floors, np.nan)
    row_close = np.where(valid, closes, 0.0)
    bad = ~np.isfinite(floors) | (floors <= 0)
    floors = np.where(bad, row_close, floors)
    return floors.astype(float)


def cal60_profit_bundle(df, *, close_col: str = "close"):
    """一次算出逐日 60 曆日低與獲利％，決策卡／海選共用，避免重算 n×n。"""
    floors = _cal60_lows_array(df, close_col=close_col)
    closes = pd.to_numeric(df[close_col], errors="coerce").to_numpy(dtype=float)
    c = np.where(np.isfinite(closes), closes, 0.0)
    floor = np.where(floors > 0, floors, np.where(c > 0, c, 1.0))
    floor = np.where(floor > 0, floor, 1.0)
    pct = np.round((c - floor) / floor * 100.0, 1)
    return floors, pd.Series(pct, index=df.index)


def cal60_low_close_at(df, idx: int = -1, *, close_col: str = "close") -> float:
    """該日往前 60 個日曆日收盤最低（決策卡獲利欄、海選同一條）。"""
    floors = _cal60_lows_array(df, close_col=close_col)
    if len(floors) == 0:
        return 0.0
    return float(floors[idx])


def profit_floor_at(
    df,
    idx: int = -1,
    *,
    close_col: str = "close",
    cal60_lows: np.ndarray | None = None,
) -> float:
    """獲利地板：max(60曆日收盤低, 20日收盤低)。整理期貼月低仍顯示 0.0%（2633 範本）。"""
    if cal60_lows is None:
        cal = cal60_low_close_at(df, idx, close_col=close_col)
    else:
        if len(cal60_lows) == 0:
            cal = 0.0
        else:
            cal = float(cal60_lows[idx])
    closes = df[close_col].astype(float)
    l20 = float(closes.rolling(20, min_periods=1).min().iloc[idx] or 0)
    if l20 <= 0:
        return cal
    return max(cal, l20)


def profit_pct_series(df, *, close_col: str = "close") -> pd.Series:
    """逐日獲利 %：相對 profit_floor_at（60曆日低與20日收盤低取高）。

    僅供需要「貼月低顯示 0%」的內部分析；決策卡／海選顯示與黃金買點（leave_zero）條件用
    ``profit_pct_cal60_series``（對齊 CaryBot）。
    """
    closes = pd.to_numeric(df[close_col], errors="coerce").to_numpy(dtype=float)
    cal = _cal60_lows_array(df, close_col=close_col)
    l20 = (
        pd.to_numeric(df[close_col], errors="coerce")
        .rolling(20, min_periods=1)
        .min()
        .to_numpy(dtype=float)
    )
    c = np.where(np.isfinite(closes), closes, 0.0)
    floor = np.where(l20 > 0, np.maximum(cal, l20), cal)
    floor = np.where(floor > 0, floor, np.where(c > 0, c, 1.0))
    floor = np.where(floor > 0, floor, 1.0)
    pct = np.round((c - floor) / floor * 100.0, 1)
    return pd.Series(pct, index=df.index)


def profit_pct_cal60_series(df, *, close_col: str = "close") -> pd.Series:
    """決策卡／海選獲利欄：只用 60 曆日收盤低（對齊 CaryBot；貼 20 日低不歸零）。"""
    _floors, pct = cal60_profit_bundle(df, close_col=close_col)
    return pct


def profit_pct_card_series(df, *, close_col: str = "close") -> pd.Series:
    """決策卡顯示別名：一律 60 曆日低（舊版貼 20 日低歸零已廢止，避免 2383 型誤顯 0%）。"""
    return profit_pct_cal60_series(df, close_col=close_col)


def finite_pct(value) -> Optional[float]:
    """官方漲跌幅：0 是平盤，不能當成缺值。"""
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v != v:
        return None
    return v


def prev_close_from_change_pct(close: float, change_pct: Optional[float]) -> float:
    """用官方漲跌幅反推參考價（昨收）。缺日／還原列不能拿上一根庫內收盤替代。"""
    c = float(close or 0)
    pct = finite_pct(change_pct)
    if c <= 0 or pct is None:
        return 0.0
    denom = 1.0 + pct / 100.0
    if denom <= 1e-12:
        return 0.0
    return round(c / denom, 4)


def session_reference_price(
    close: float,
    *,
    open_px: float = 0.0,
    bar_prev: float = 0.0,
    stored_pct: Optional[float] = None,
    emerging: bool = False,
) -> float:
    """表頭漲跌的基準價。

    興櫃圖上「昨均」是當根開盤欄，漲跌必須跟那一欄，不准拿上一筆庫內收盤。
    上市櫃用官方漲跌幅反推昨收；庫內上一根對不上官方％時，不拿缺日的舊收盤充數。
    """
    if emerging:
        prev_avg = float(open_px or 0)
        if prev_avg > 0:
            return prev_avg
    return display_prev_close_for_card(
        close, stored_pct=stored_pct, bar_prev_close=bar_prev,
    )


def display_prev_close_for_card(
    close: float,
    *,
    stored_pct: Optional[float] = None,
    bar_prev_close: float = 0.0,
) -> float:
    """盤後卡昨收：官方％反推為準；庫內昨收推得％同到兩位時改用庫內昨收畫金額。

    缺日／還原時庫內上一根跟證交所對不上，仍用 ``prev_close_from_change_pct``。
    連兩根官方收都在、且推得％＝官方％時，用庫內昨收，避免 6000／+0.84% 反推
    成 5950.0198 → 畫面 ▲49.98（實際收差 50）。
    """
    c = float(close or 0)
    bar = float(bar_prev_close or 0)
    if c <= 0:
        return 0.0
    stored = finite_pct(stored_pct)
    if bar > 0 and stored is not None:
        from_bar = round((c - bar) / bar * 100.0, 2)
        if from_bar == round(stored, 2):
            return bar
    official = prev_close_from_change_pct(c, stored)
    if official > 0:
        if official < 10:
            tick = 0.01
        elif official < 50:
            tick = 0.05
        elif official < 100:
            tick = 0.1
        elif official < 500:
            tick = 0.5
        elif official < 1000:
            tick = 1.0
        else:
            tick = 5.0
        snapped = round(official / tick) * tick
        if stored is not None and snapped > 0 and abs(snapped - official) <= tick:
            back = round((c - snapped) / snapped * 100.0, 2)
            if back == round(float(stored), 2):
                return round(snapped, 2)
        return official
    return bar if bar > 0 else 0.0


def resolve_daily_change_pct(
    close: float,
    *,
    stored_pct: Optional[float] = None,
    yesterday_close: float = 0.0,
    prev_close: float = 0.0,
    prefer_stored: bool = False,
) -> float:
    """日漲跌幅：盤中優先昨收→現價；收盤列優先官方 pct_change（含平盤 0）。

    冷門／KY／分割股日 K 常缺無量日或被還原，用上一根庫內收盤會跟證交所／櫃買對不上。
    """
    c = float(close or 0)
    y = float(yesterday_close or 0)
    if y > 0 and c > 0:
        return round((c - y) / y * 100.0, 2)
    stored = finite_pct(stored_pct)
    if prefer_stored and stored is not None:
        return round(stored, 2)
    p = float(prev_close or 0)
    if p > 0 and c > 0:
        return round((c - p) / p * 100.0, 2)
    return round(stored or 0.0, 2)


def calc_volume_rank(
    volumes,
    window: int = 120,
    *,
    closes=None,
    turnovers=None,
) -> int:
    """近 window 根量排名：1＝區間內最大。優先 turnover_k，其次收盤×量。"""
    if volumes is None:
        return 99
    if turnovers is not None and len(turnovers) == len(volumes):
        vals = [float(t or 0) for t in turnovers]
    else:
        vals = [float(v or 0) for v in volumes]
        if closes is not None and len(closes) == len(vals):
            vals = [float(c or 0) * float(v or 0) for c, v in zip(closes, vals)]
    if not vals:
        return 99
    last = vals[-1]
    start = max(0, len(vals) - window)
    sub = vals[start:]
    return int(sum(1 for x in sub if x > last) + 1)


def compute_ma60s(ma0: float, ma7: float, close: float) -> float:
    """MA60S：7 個交易日前後均線差。高價股用 %，中價股用元（達發型），超高價用 %。"""
    try:
        m0, m7, c = float(ma0 or 0), float(ma7 or 0), float(close or ma0 or 0)
    except (TypeError, ValueError):
        return 0.0
    if m7 <= 0:
        return 0.0
    delta = m0 - m7
    pct = delta / m7 * 100.0
    if c >= 500 or m0 >= 200:
        return round(pct, 1)
    if c >= 80:
        if abs(pct) >= 6.0:
            return round(pct, 1)
        return round(delta, 1)
    if abs(pct) >= 5.0:
        return round(pct, 1)
    return round(delta, 1)


def compute_card_temperature(
    close: float,
    high20: float,
    low20: float,
    bias_monthly: float,
    *,
    high60: float = 0.0,
    low60: float = 0.0,
    ma60: float = 0.0,
) -> float:
    """溫度計：冷股可到個位數；大波動股仍可上 70°C+（對齊 CaryBot 範本尺度）。

    決策卡 °C 對的是作者技術表 VAM 欄的數字，公式沒公開，這裡只用公開日 K
    做尺度近似，不抄 PWave／VAM／ATRB。

    跌破季線後在 60 日區間下半盤整、又不是 20 高／20 低／60 低：改走窄尺，
    避免舊高把溫度撐到 40°C+（中石化 8 月 VAM 0.5、長榮 7 月底 VAM 3.5）。
    貼 20 高且 60 日空間仍 ≥12% 時，窄尺至少拉到 40°C 一段（萬海 8/13 VAM 56.8）。
    20 高熱尺（8234 76.9、致伸 9/4 69.3）不變。貼 20 高但 VAM 只有 50～55
    （6547／台塑）對 8234／大成鋼 100 同一把尺對不上，不整表改熱尺、不抄 VAM。
    """
    try:
        c, h20, l20 = float(close), float(high20), float(low20)
        bias = float(bias_monthly or 0)
        h60, l60 = float(high60 or h20), float(low60 or l20)
        m60 = float(ma60 or 0)
    except (TypeError, ValueError):
        return 0.0
    span = max(h20 - l20, c * 0.002 if c > 0 else 0.01)
    p20 = max(0.0, min(1.0, (c - l20) / span))
    rf = p20 ** 0.94
    space60 = (h60 - l60) / l60 * 100.0 if l60 > 0 else (span / c * 100.0 if c > 0 else 10.0)
    p60 = (c - l60) / (h60 - l60) if (h60 - l60) > 1e-12 else p20
    space20 = (h20 - l20) / l20 * 100.0 if l20 > 0 else space60
    at_60_low = l60 > 0 and c <= l60 * 1.005
    at_20_high = h20 > 0 and c >= h20 * 0.998
    at_20_low = l20 > 0 and c <= l20 * 1.002
    below_ma60 = m60 > 0 and c < m60
    # 20 日還算寬、60 日舊高還掛著：才是「跌完在盤」不是 60 低附近的窄幅彈（致伸／華建）。
    dumped_chop = (
        below_ma60
        and (not at_60_low)
        and (not at_20_high)
        and (not at_20_low)
        and p60 < 0.42
        and space20 >= 11.0
        and (space60 - space20) >= 18.0
    )
    if dumped_chop:
        t_min, t_span, bias_k = 1.0, 14.0, 0.18
    elif space60 < 8:
        t_min, t_span, bias_k = 6.0, 4.5, 0.22
    elif space60 < 16:
        t_min, t_span, bias_k = 8.0, 22.0, 0.27
    elif space60 >= 24:
        t_min, t_span, bias_k = 10.0, 63.0, 0.26
    else:
        t_min, t_span, bias_k = 10.0, 68.0, 0.28
    # 貼 20 高但 60 日區間不算大：作者 VAM 仍可到 50～60（萬海 8/13），不要卡在 30°C。
    if at_20_high and space60 >= 12.0 and t_span < 40.0:
        t_span = 40.0
    t = t_min + t_span * rf + bias_k * bias
    return round(max(0.0, min(99.9, t)), 1)


def card_bias_and_temperature(closes: Sequence[float]) -> Tuple[Optional[float], Optional[float]]:
    """高低卡口徑的月線乖離％與溫度計（°C），各卡共用。

    ``closes`` 末根＝現價（盤中就是今日即時價，已併入月線）。20／60 高低與季均都取收盤，
    對齊高低卡 ``hl_src`` 滾動窗。少於 20 根回 (None, None)。
    """
    cs = [float(c) for c in (closes or []) if c is not None and float(c) == float(c) and float(c) > 0]
    if len(cs) < 20:
        return None, None
    c = cs[-1]
    w20, w60 = cs[-20:], cs[-60:]
    ma20 = sum(w20) / len(w20)
    bias = round((c - ma20) / ma20 * 100.0, 1) if ma20 > 0 else 0.0
    temp = compute_card_temperature(
        c, max(w20), min(w20), bias, high60=max(w60), low60=min(w60), ma60=sum(w60) / len(w60),
    )
    return bias, temp


def card_regime_label(
    close: float,
    ma20: float,
    ma60: float,
    *,
    space_60: float = 0.0,
    monthly_kind: str = "",
) -> str:
    """格局徽章：貼月線不到 0.8%、或月K已走空，不要喊多頭。"""
    try:
        c, m20, m60 = float(close), float(ma20 or 0), float(ma60 or 0)
        sp = float(space_60 or 0)
    except (TypeError, ValueError):
        return "整理格局"
    if m20 > 0 and m60 > 0 and c >= m20 * 1.008 and m20 >= m60 and sp >= 16:
        if str(monthly_kind or "") == "down":
            return "整理格局"
        return "多頭格局"
    return "整理格局"


def format_profit_pct(profit_pct: float) -> str:
    """與決策卡「獲利」欄相同：一位小數 + %。"""
    try:
        return f"{float(profit_pct):.1f}%"
    except (TypeError, ValueError):
        return "—"


def is_profit_display_zero(profit_pct: float) -> bool:
    """獲利欄顯示 0.0%（貼近 60 曆日低）。"""
    return format_profit_pct(profit_pct) == "0.0%"


def profit_display_leave_zero_band(profit_pct: float) -> bool:
    """作者獲利格淺綠：顯示 0.1%～0.9%（零點幾也算脫離零，不看昨天是不是剛好 0.0%）。"""
    shown = format_profit_pct(profit_pct)
    return shown.startswith("0.") and shown != "0.0%"


def parse_profit_display(cell: str) -> Optional[float]:
    """從卡片「獲利」欄字串反推數值（OCR／人工校準用）。"""
    s = str(cell or "").strip().replace("％", "%")
    if not s or s in ("—", "-", "No"):
        return None
    s = s.rstrip("%").strip()
    try:
        return float(s)
    except ValueError:
        return None


def profit_display_stepped_up(prev_profit_pct: float, today_profit_pct: float) -> bool:
    """肉眼讀表：今獲利顯示數字比昨高（一位小數）。"""
    try:
        return format_profit_pct(today_profit_pct) != format_profit_pct(prev_profit_pct) and float(
            today_profit_pct
        ) > float(prev_profit_pct)
    except (TypeError, ValueError):
        return False


def card_row_leave_zero(
    yest_profit_pct: float,
    today_profit_pct: float,
    *,
    yest_alert: str = "",
    today_alert: str = "",
) -> Tuple[bool, str]:
    """依你傳的範本卡「讀兩列」：實綠底 → 雙綠脫離 → 昨 0.0% 今跳升。"""
    if profit_left_zero_highlight(yest_profit_pct, today_profit_pct):
        return True, "獲利格實綠（剛離零）"
    if double_green_breakout(yest_profit_pct, yest_alert, today_profit_pct, today_alert):
        return True, "雙綠脫離"
    if is_profit_display_zero(yest_profit_pct) and profit_display_stepped_up(
        yest_profit_pct, today_profit_pct
    ):
        return True, "昨獲利 0.0%、今數字跳升"
    return False, "卡片兩列未達黃金買點獲利型態"


def profit_left_zero_highlight(prev_profit_pct: float, today_profit_pct: float) -> bool:
    """獲利格「剛離零」實綠底 — 與 profit_cell_style 同一條。

    昨 ≤0.05%（貼零）、今 >0.05%。上限不在此函式；海選另用 LEAVE_ZERO_SCREEN_MAX_PCT。
    """
    try:
        prev = float(prev_profit_pct)
        today = float(today_profit_pct)
    except (TypeError, ValueError):
        return False
    return prev <= 0.05 and today > 0.05


def relative_buy_kind(
    *,
    profit_pct: float,
    hl: str = "",
    alert: str = "",
    prev_profit_pct: float | None = None,
) -> Tuple[str, str]:
    """現在是不是相對最低買點帶。只認高低卡＋60曆日獲利，不是紅箭頭、不是下單。

    kind：at_floor＝在谷底獲利還沒離零；just_left＝剛離零；pullback＝貼20低但離谷底已有一段；空字串＝不標。
    """
    hl = str(hl or "")
    alert = str(alert or "")
    try:
        p = float(profit_pct or 0)
    except (TypeError, ValueError):
        p = 0.0
    at_table_low = hl in ("20低", "10低") or alert in ("60低", "K20低")
    at_short_high = hl in ("20高", "10高", "5高")
    if at_short_high:
        return "", ""
    if at_table_low and p > 5.0:
        return "pullback", "貼20低、不是相對最低"
    just_left = False
    if prev_profit_pct is not None:
        just_left = bool(profit_left_zero_highlight(prev_profit_pct, p) and p <= LEAVE_ZERO_SCREEN_MAX_PCT)
    if at_table_low and p <= 2.5:
        if just_left:
            return "just_left", "相對最低剛離零，不同步就減碼"
        if is_profit_display_zero(p):
            return "at_floor", "在相對最低，獲利還沒離零"
        return "at_floor", "在相對最低帶，先看表"
    if just_left:
        return "just_left", "相對最低剛離零，不同步就減碼"
    return "", ""


# 黃金買點進場時預告如何賣。不是買訊、不改桶、不自動賣。
LEAVE_ZERO_EXIT_HINT = "出場　最高價＝20高 vs 最高溫，不同步就直接減碼"
LEAVE_ZERO_BUCKET_LABELS = frozenset(
    {"黃金買點", "剛離零", "剛脫離零", "leave_zero", "買點"}
)


def leave_zero_exit_hint(*, bucket_label: str = "") -> str:
    """黃金買點名單才預告出場。其他桶空字串。"""
    key = str(bucket_label or "").strip()
    if key in LEAVE_ZERO_BUCKET_LABELS:
        return LEAVE_ZERO_EXIT_HINT
    return ""


def _fmt_trade_px(val) -> str:
    try:
        v = float(val)
    except (TypeError, ValueError):
        return ""
    if v <= 0:
        return ""
    if v >= 100:
        return f"{v:.1f}".rstrip("0").rstrip(".")
    return f"{v:.2f}"


def leave_zero_trade_plan(
    *,
    close=None,
    hi20_close=None,
    bucket_label: str = "",
    entry_stage: str = "",
) -> tuple[str, str]:
    """買點才給切入價／出場價。還在零與其他桶空。進場＝昨收限價；出場＝如何賣。"""
    stage = str(entry_stage or "").strip()
    if stage == "watch":
        return "", ""
    label = str(bucket_label or "").strip()
    if stage != "buy" and label not in LEAVE_ZERO_BUCKET_LABELS:
        return "", ""
    entry = _fmt_trade_px(close)
    hi20 = _fmt_trade_px(hi20_close)
    cut_in = f"切入　≤ {entry}（昨收）" if entry else ""
    if hi20:
        cut_out = f"出場　20高 {hi20}；不同步就直接減碼"
    else:
        cut_out = leave_zero_exit_hint(bucket_label=label or "買點")
    return cut_in, cut_out


def card_daily_stance(
    *,
    profit_pct: float,
    alert: str = "",
    hl: str = "",
    temp: float = 0.0,
    trend_note: str = "",
    bias: float = 0.0,
    badges: list | None = None,
    near_high: bool = False,
    prev_profit_pct: float | None = None,
) -> Tuple[str, str]:
    """今日態度：高低卡表為主；未確認 Cary 紅箭頭不當買訊、也不是下單指令。

    進場另見 leave_zero 與 ma60_lower 確認（藍▲紅框）。回傳 (文案, kind)，
    kind ∈ avoid / watch / wait。near_high＝貼近 20 日收盤高（少追）。
    """
    badges = [str(x) for x in (badges or [])]
    alert = str(alert or "")
    hl = str(hl or "")
    note = str(trend_note or "")
    try:
        p = float(profit_pct or 0)
    except (TypeError, ValueError):
        p = 0.0
    try:
        t = float(temp or 0)
    except (TypeError, ValueError):
        t = 0.0
    try:
        b = float(bias or 0)
    except (TypeError, ValueError):
        b = 0.0
    at_high = (
        bool(near_high)
        or hl in ("20高", "10高")
        or alert in ("K20高", "最高價")
    )
    at_60_low = alert == "60低" or hl == "60低"
    rel_kind, rel_txt = relative_buy_kind(
        profit_pct=p, hl=hl, alert=alert, prev_profit_pct=prev_profit_pct
    )
    if (
        any("溫度≥80" in x or "價溫背離" in x for x in badges)
        or (t >= TEMP_ATH_WATCH and at_high)
        or note == "價溫背離"
    ):
        return "今天別追高", "avoid"
    if at_high and p >= 15:
        return "漲多了，今天別追", "avoid"
    if p >= 40:
        return "漲多了，今天別追", "avoid"
    if at_high:
        return "貼著高檔，先等", "wait"
    if rel_kind == "pullback" and rel_txt:
        return rel_txt, "wait"
    if rel_kind in ("at_floor", "just_left") and rel_txt:
        return rel_txt, "watch"
    if at_60_low and -1.5 <= p <= 2.5 and b < -10:
        return "靠近低點，先看表", "watch"
    if at_60_low:
        return "在低點附近，先看表", "watch"
    if p > 20:
        return "離低點有一段了，先等", "wait"
    return "今天先看表，先等", "wait"


MONTHLY_STAGE_UP = "月K還在往上"
MONTHLY_STAGE_DOWN = "月K已走空"
MONTHLY_STAGE_SIDE = "月K在整理"
_MONTHLY_STAGE_SHORT = {
    "up": "還在往上",
    "down": "已走空",
    "side": "在整理",
}
# 本月收比上月低超過這比例，即使 12 月均線還在爬也不喊往上（均線會慢一拍）。
_MONTHLY_PULLBACK = 0.08


def monthly_last_closes(dates, closes) -> list[float]:
    """每個日曆月最後一根有效收盤。無量／停牌 0 元略過。"""
    last: dict[str, tuple[str, float]] = {}
    for raw_d, raw_c in zip(dates or [], closes or []):
        ds = str(raw_d or "").replace("-", "").replace("/", "")[:8]
        if len(ds) < 6:
            continue
        try:
            cv = float(raw_c)
        except (TypeError, ValueError):
            continue
        if cv != cv or cv <= 0:
            continue
        ym = ds[:6]
        prev = last.get(ym)
        if prev is None or ds >= prev[0]:
            last[ym] = (ds, cv)
    return [last[k][1] for k in sorted(last)]


def monthly_stage_from_ohlc(dates, closes) -> tuple[str, str, str]:
    """每月收盤相對近 12 個月均線：往上／走空／整理。不是買訊，不改海選。

    回傳 (kind, 全句, 短句)。資料不足三個月就空白，不上卡。
    """
    series = monthly_last_closes(dates, closes)
    if len(series) < 3:
        return "", "", ""
    cur = float(series[-1])
    prev = float(series[-2])
    kind = "side"
    if len(series) >= 13:
        arr = np.asarray(series, dtype=float)
        sma = pd.Series(arr).rolling(12, min_periods=12).mean().to_numpy()
        sma_now = float(sma[-1])
        sma_prev = float(sma[-2])
        if sma_now == sma_now and sma_prev == sma_prev and sma_now > 0:
            above = cur > sma_now
            rising = sma_now + 1e-12 >= sma_prev
            drop = (cur - prev) / prev if prev > 0 else 0.0
            if above and rising and drop >= -_MONTHLY_PULLBACK:
                kind = "up"
            elif (not above) and (not rising) and drop <= _MONTHLY_PULLBACK:
                kind = "down"
            else:
                kind = "side"
    else:
        older = float(series[-3])
        if cur > prev > older:
            kind = "up"
        elif cur < prev < older:
            kind = "down"
    label = {
        "up": MONTHLY_STAGE_UP,
        "down": MONTHLY_STAGE_DOWN,
        "side": MONTHLY_STAGE_SIDE,
    }[kind]
    return kind, label, _MONTHLY_STAGE_SHORT[kind]


def ma_matches_price(close, ma, *, max_ratio: float = 3.0) -> bool:
    """均線跟現價差超過這倍，多半是缺列／減資沒還原，不上卡、不進重點觀察。"""
    try:
        c = float(close)
        m = float(ma)
    except (TypeError, ValueError):
        return False
    if c <= 0 or m <= 0:
        return False
    return max(c, m) / min(c, m) <= float(max_ratio)


def close_gap_broken(prev, cur, *, max_move: float = 0.45) -> bool:
    """跟上根收盤差超過這成數，當缺列／分割，月乖離不能信。"""
    try:
        p = float(prev)
        c = float(cur)
    except (TypeError, ValueError):
        return False
    if p <= 0 or c <= 0:
        return False
    return abs(c / p - 1.0) > float(max_move)


def last_table_facts(card: Dict[str, Any] | None) -> Dict[str, Any]:
    """最新一列＋卡面數字，給態度第二行對表。沒有表就用卡上現成欄。"""
    card = card or {}
    row: Dict[str, Any] = {}
    try:
        from sell_discipline import latest_table_row

        row = latest_table_row(card)
    except Exception:
        row = {}
    if not row:
        tbl = card.get("table")
        if tbl is not None and hasattr(tbl, "iloc") and len(tbl):
            try:
                row = tbl.iloc[0].to_dict()
            except Exception:
                row = {}
        elif isinstance(tbl, (list, tuple)) and tbl and isinstance(tbl[0], dict):
            row = dict(tbl[0])

    def _num(*keys) -> float | None:
        for k in keys:
            for src in (card, row):
                if k not in src or src.get(k) in (None, ""):
                    continue
                try:
                    return float(src.get(k))
                except (TypeError, ValueError):
                    continue
        return None

    def _txt(*keys) -> str:
        for k in keys:
            for src in (card, row):
                v = src.get(k)
                if v not in (None, ""):
                    return str(v)
        return ""

    out = {
        "gain": _num("gain_pct", "profit_pct", "profit"),
        "space": _num("space_20"),
        "bias": _num("bias_monthly", "bias"),
        "temp": _num("temp_num", "temp", "temperature"),
        "hl": _txt("高低", "hl"),
        "alert": _txt("預警", "alert"),
        "lift": _txt("升降"),
        "badges": [str(x) for x in (card.get("badges") or [])],
        "dist_h20": _num("dist_h20"),
        "near_high": bool(card.get("chase_warning")),
    }
    dist_h20 = out["dist_h20"]
    if dist_h20 is not None:
        try:
            if float(dist_h20) >= -1.5:
                out["near_high"] = True
        except (TypeError, ValueError):
            pass
    if not out["near_high"]:
        close = _num("close")
        h20 = _num("hi20_close", "h20")
        if close is not None and h20 is not None and h20 > 0 and close >= h20 * 0.985:
            out["near_high"] = True
    return out


def table_reads_as_low(card: Dict[str, Any] | None) -> bool:
    """表在畫長線低／近低時，減碼句會跟格子打架，不上那句。"""
    facts = last_table_facts(card)
    badges = facts["badges"]
    hl = facts["hl"]
    alert = facts["alert"]
    gain = facts["gain"]
    space = facts["space"]
    at_high = hl in {"20高", "10高"} or alert in ("K20高", "最高價")
    g = 99.0 if gain is None else gain
    if any(
        str(b).startswith(
            ("近480日低", "近240日低", "近120日低", "創480日新低", "創240日新低", "創120日新低")
        )
        for b in badges
    ):
        return (not at_high) and g < 15
    if space is not None and space < 8 and g < 8 and not at_high:
        return True
    if (alert in {"60低", "K20低"} or hl in {"60低", "20低", "10低"}) and g < 8:
        return True
    return False


def _look_table(on_list: bool) -> str:
    return "先看高低卡再決定。" if on_list else "看下面這張表再決定。"


def clip_stance_note(note: str, *, max_chars: int = 42) -> str:
    """今日態度正文：一句為主，超過格子就切。數字在下面表，這裡不堆前波高低日期。"""
    note = str(note or "").strip()
    if not note:
        return ""
    if len(note) <= int(max_chars):
        return note
    cap = int(max_chars)
    for sep in ("。", "；"):
        i = note.find(sep)
        if 8 <= i + 1 <= cap:
            return note[: i + 1]
    cut = note[:cap]
    for sep in ("，", "、", " "):
        j = cut.rfind(sep)
        if j >= 16:
            return cut[:j].rstrip("，、 ") + "。"
    return cut.rstrip("，、 ") + "。"


def trim_stance_echo(title: str, note: str) -> str:
    """標題已講的開頭／結尾，正文不要再抄一次。"""
    title = str(title or "").strip()
    note = str(note or "").strip()
    if not note:
        return note
    if title and note.startswith(title):
        note = note[len(title) :].lstrip("。").strip()
    lead = title.split("，")[0] if title else ""
    if lead and len(lead) >= 4 and note.startswith(lead):
        note = note[len(lead) :].lstrip("，。；").strip()
    # 結尾又抄完整標題（例：日線還偏空…。今天先看表，先等。）
    if title and len(title) >= 4:
        for tail in (title + "。", title):
            if note.endswith(tail):
                note = note[: -len(tail)].rstrip("。，； ")
                break
        if note and not note.endswith(("。", "！", "？")):
            note = note + "。"
    if title and "別追" in title:
        for tail in ("今天別追。", "今天別追"):
            if note.endswith(tail):
                note = note[: -len(tail)].rstrip("。，")
                break
        if note:
            note = note.rstrip("。") + "。"
    return note


def _fact_gain(g: float) -> str:
    return f"獲利 {format_profit_pct(g)}"


def _fact_bias(bias: float) -> str:
    return f"月乖離 {float(bias):+.1f}%"


def _fact_space(space: float) -> str:
    try:
        return f"空間 {int(round(float(space)))}%"
    except (TypeError, ValueError):
        return ""


def _fact_temp(temp) -> str:
    if temp is None:
        return ""
    try:
        return f"溫度 {float(temp):.0f}°C"
    except (TypeError, ValueError):
        return ""


def _paren(*bits: str) -> str:
    parts = [str(b).strip() for b in bits if b]
    return f"（{'、'.join(parts)}）" if parts else ""


def _stance_from_table(kind: str, card: Dict[str, Any] | None, *, on_list: bool = False) -> str:
    """依這張卡最新列數字組一句，對齊底色，不講月K。"""
    facts = last_table_facts(card)
    gain = facts["gain"]
    space = facts["space"]
    bias = facts["bias"]
    temp = facts["temp"]
    hl = facts["hl"]
    alert = facts["alert"]
    lift = facts["lift"]
    badges = facts["badges"]
    k = str(kind or "wait")
    g = 0.0 if gain is None else gain
    has_bias = bias is not None
    has_space = space is not None
    at_high = hl in {"20高", "10高"} or alert in ("K20高", "最高價") or bool(facts.get("near_high"))
    try:
        dist_h = facts.get("dist_h20")
        if dist_h is not None and float(dist_h) >= -1.5:
            at_high = True
    except (TypeError, ValueError):
        pass
    at_near_low = alert in {"60低", "K20低"} or hl in {"60低", "20低", "10低"}
    long_low = any(
        str(b).startswith(("近480日低", "近240日低", "近120日低", "創480日新低", "創240日新低", "創120日新低"))
        for b in badges
    )
    bear = any(any(x in b for x in ("空頭排列", "空頭整理", "弱勢破底")) for b in badges)
    weak_daily = bear or (has_bias and bias < -1) or at_near_low
    mark = hl if hl in {"20高", "10高", "20低", "10低", "60低"} else (alert if alert not in {"", "No", "—"} else "")
    heat = lift if lift and lift not in {"No", "—"} else ""
    tbit = _fact_temp(temp)
    gbit = _fact_gain(g)
    sbit = _fact_space(space) if has_space else ""
    bbit = _fact_bias(bias) if has_bias else ""

    if at_high:
        if has_space and space < 8:
            return f"表貼在這段小區間的高{_paren(mark, sbit, gbit)}。空間很小，先別追。"
        if k == "avoid" or g >= 15:
            if has_bias and bias >= 8:
                return f"表貼在高檔{_paren(mark, gbit)}，也高出月線一截{_paren(bbit)}。今天別追。"
            return f"表貼在高檔{_paren(mark, gbit, tbit, heat)}。今天別追。"
        return f"表貼在高檔{_paren(mark, gbit, tbit)}。先別追，" + _look_table(on_list)

    if long_low and g < 15:
        if has_space and space < 8:
            return f"表還壓在長線低附近{_paren(gbit, sbit)}，這段空間很小。先看、先別急著買。"
        return f"表還壓在長線低附近{_paren(gbit, mark)}。先看、先別急著買。"

    if at_near_low and g < 8:
        if g < 1.0:
            return f"表壓在低附近{_paren(mark)}、獲利還沒離開0{_paren(gbit)}。先看、先別急著買。"
        if has_bias and bias < -8:
            return f"表壓在低檔{_paren(mark, gbit)}、{bbit}偏負。先看、先別急著買。"
        if bear or (has_bias and bias < -3):
            return f"日線偏空、表壓在低附近{_paren(mark, gbit, bbit)}。先看、先別急著買。"
        return f"表還壓在低附近{_paren(mark, gbit)}。先看、先別急著買。"

    if k == "avoid" or g >= 40:
        if has_bias and bias >= 8:
            return f"獲利已經拉很開{_paren(gbit)}，也高出月線一截{_paren(bbit, tbit)}。今天別追。"
        return f"獲利已經拉很開{_paren(gbit, tbit)}。今天別追。"

    if g > 20 and weak_daily:
        if has_bias and bias < -0.5:
            return f"離低點有一段了{_paren(gbit)}，但表還偏空、收在月線下{_paren(bbit)}。先等。"
        return f"離低點有一段了{_paren(gbit)}，但表還偏空。先等。"

    if k == "watch":
        if has_bias and bias < -8:
            return f"靠近低點{_paren(gbit)}、{bbit}偏負。可以放進觀察，先別急著買。"
        return f"靠近低點{_paren(gbit)}可以放進觀察，先別急著買。"

    if has_space and space < 8:
        if has_bias and abs(bias) < 1:
            return f"這段空間很小{_paren(sbit, gbit)}，貼著月線。先看表再決定。"
        return f"這段空間很小{_paren(sbit, gbit)}。先看表再決定。"

    if has_bias and abs(bias) < 0.5 and 8 <= g <= 25:
        return f"離低點有一段了{_paren(gbit)}，表貼著月線{_paren(bbit)}。先看再決定。"

    if bear or (has_bias and bias < -3):
        extra = _paren(gbit, bbit)
        return f"日線還偏空{extra}。今天先看表，先等。"

    if g > 20:
        return f"離低點有一段了{_paren(gbit, tbit)}。今天沒有急著買或賣，" + _look_table(on_list)

    extra = _paren(gbit, tbit, heat)
    if extra:
        if on_list:
            return f"今天沒有急著買或賣{extra}。"
        return f"今天沒有急著買或賣{extra}。看下面這張20日表再決定。"
    return _stance_kind_fallback(k, on_list=on_list)


def _stance_kind_fallback(kind: str, *, on_list: bool = False) -> str:
    k = str(kind or "wait")
    if k == "avoid":
        return "現在偏高或過熱，追進去容易挨打。"
    if k == "watch":
        return "靠近低點可以放進觀察，先別急著買。"
    if on_list:
        return "今天沒有急著買或賣。"
    return "今天沒有急著買或賣。看下面這張20日表再決定。"


def kotei_to_window_extreme(
    dates: Sequence[Any],
    values: Sequence[Any],
    period: int,
    *,
    kind: str = "low",
) -> Dict[str, Any]:
    """均線扣抵：n 日前那根是今天的扣抵值；窗內極值還要幾根交易日才被扣到。

    月線 n=20、季線 n=60。對齊 CaryBot：
    - 3630 2026-09-04「季線扣抵再過五天通過最高點」→ 季線距窗內高 = 5
    - 4739 2026-09-10「月線一個月／季線兩個月」→ 月線 19 日、季線 30 日（約 1／2 個月）
    不是買訊、不進海選。
    """
    empty: Dict[str, Any] = {"ok": False, "remain": None, "period": int(period or 0)}
    n = int(period or 0)
    if n < 5:
        return empty
    ds: List[str] = []
    vs: List[float] = []
    for raw_d, raw_v in zip(list(dates or []), list(values or [])):
        d = _ymd8(raw_d)
        try:
            v = float(raw_v)
        except (TypeError, ValueError):
            continue
        if len(d) != 8 or v != v or v <= 0:
            continue
        ds.append(d)
        vs.append(v)
    if len(ds) <= n:
        return empty
    t = len(ds) - 1
    kote_i = t - n
    if kote_i < 0:
        return empty
    win = range(kote_i + 1, t + 1)
    if kind == "high":
        ext_i = max(win, key=lambda i: vs[i])
    else:
        ext_i = min(win, key=lambda i: vs[i])
    remain = int(ext_i - kote_i)
    return {
        "ok": True,
        "period": n,
        "kind": "high" if kind == "high" else "low",
        "kotei_date": ds[kote_i],
        "kotei_value": vs[kote_i],
        "extreme_date": ds[ext_i],
        "extreme": vs[ext_i],
        "remain": remain,
    }


def kotei_wait_label(td: Any) -> str:
    """交易日 → 等多久。13 日以上用約 N 個月（20 日≈1 個月），對齊康普 19／30。"""
    try:
        n = int(td)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return "已通過"
    if n <= 5:
        return f"再{n}個交易日"
    months = int(round(n / 20.0))
    if n >= 13 and months >= 1:
        return f"{n}個交易日（約{months}個月）"
    weeks = max(1, int(round(n / 5.0)))
    return f"{n}個交易日（約{weeks}週）"


def kotei_remain_phrase(td: Any) -> str:
    """接到「還有」後面：不要寫成「還有再3個交易日」。"""
    lab = kotei_wait_label(td)
    if lab.startswith("再"):
        return lab[1:]
    return lab


def format_kotei_note(
    *,
    close: float = 0.0,
    ma60: float = 0.0,
    hl: str = "",
    m20_low: Optional[int] = None,
    m60_low: Optional[int] = None,
    m60_high: Optional[int] = None,
    gain_pct: Optional[float] = None,
) -> str:
    """高低卡說明用。過高點只在站上季線且即將扣到高點時寫；否則寫距低點要等多久。"""
    try:
        c = float(close or 0)
        q = float(ma60 or 0)
    except (TypeError, ValueError):
        c, q = 0.0, 0.0
    hi = str(hl or "")
    above_q = q > 0 and c >= q * 0.998
    near_high = hi in ("20高", "10高")
    try:
        rh = int(m60_high) if m60_high is not None else None
    except (TypeError, ValueError):
        rh = None
    if above_q and near_high and rh is not None and 0 < rh <= 15:
        return f"季線扣抵{kotei_wait_label(rh)}過高點。"
    bits: List[str] = []
    try:
        rq = int(m60_low) if m60_low is not None else None
    except (TypeError, ValueError):
        rq = None
    try:
        rm = int(m20_low) if m20_low is not None else None
    except (TypeError, ValueError):
        rm = None
    if rq is not None and rq > 0:
        bits.append("季線扣抵距低點還有" + kotei_remain_phrase(rq))
    if rm is not None and rm > 0:
        bits.append("月線還有" + kotei_remain_phrase(rm))
    if not bits:
        return ""
    body = "；".join(bits) + "。"
    try:
        g = float(gain_pct) if gain_pct is not None else None
    except (TypeError, ValueError):
        g = None
    if g is not None and g >= 12:
        return body + "這是均線把舊高低扣掉的時間。"
    return body + "這是等多久打底。"


def attach_kotei_note(
    card: Dict[str, Any],
    dates: Sequence[Any],
    closes: Sequence[Any],
    highs: Optional[Sequence[Any]] = None,
) -> Dict[str, Any]:
    """寫進決策卡。不改黃金買點、不進海選。"""
    if not card or card.get("error"):
        return card
    m20 = kotei_to_window_extreme(dates, closes, 20, kind="low")
    m60l = kotei_to_window_extreme(dates, closes, 60, kind="low")
    m60h = kotei_to_window_extreme(dates, highs if highs is not None else closes, 60, kind="high")
    card["kotei_m20_low_days"] = m20.get("remain") if m20.get("ok") else None
    card["kotei_m60_low_days"] = m60l.get("remain") if m60l.get("ok") else None
    card["kotei_m60_high_days"] = m60h.get("remain") if m60h.get("ok") else None
    card["kotei_m20_low_date"] = m20.get("extreme_date") or ""
    card["kotei_m60_low_date"] = m60l.get("extreme_date") or ""
    card["kotei_m60_high_date"] = m60h.get("extreme_date") or ""
    last_hl = ""
    tbl = card.get("table")
    try:
        if tbl is not None and hasattr(tbl, "iloc") and len(tbl) and "高低" in tbl.columns:
            last_hl = str(tbl.iloc[0].get("高低") or "")
    except Exception:
        last_hl = str(card.get("hl") or "")
    card["kotei_note"] = format_kotei_note(
        close=float(card.get("close") or 0),
        ma60=float(card.get("ma60") or 0),
        hl=last_hl,
        m20_low=card.get("kotei_m20_low_days"),
        m60_low=card.get("kotei_m60_low_days"),
        m60_high=card.get("kotei_m60_high_days"),
        gain_pct=card.get("gain_pct", card.get("dist_l60")),
    )
    return card


def stance_explain(
    kind: str,
    *,
    sell_note: str = "",
    card: Dict[str, Any] | None = None,
    monthly_stage: str = "",
    surface: str = "card",
) -> str:
    """今日態度後面那句：對這張20日表的數字和底色。

    讀者主要看獲利有沒有離零、現在這張表的狀況。季線／月線扣抵倒數不改這兩件事，不上畫面。
    """
    del monthly_stage  # 月K只掛徽章，避免跟表上「月乖離」撞名。
    on_list = str(surface or "card") == "list"
    note = str(sell_note or "").strip()
    if note and not table_reads_as_low(card):
        return note
    if card:
        return _stance_from_table(kind, card, on_list=on_list)
    return _stance_kind_fallback(kind, on_list=on_list)


def alert_tag(
    close: float,
    *,
    low60: float,
    high20: float,
    low20: float = 0.0,
    bias_monthly: float,
    rsv: float | None = None,
) -> str:
    """預警欄：60低 / K20低 / K20高 / No（K20 用 RSV，不用單獨月乖離≥4%）。"""
    try:
        c = float(close)
        l60 = float(low60 or 0)
        h20 = float(high20 or 0)
        l20 = float(low20 or 0)
        bias = float(bias_monthly or 0)
        k = float(rsv) if rsv is not None else None
    except (TypeError, ValueError):
        return "No"
    if l60 > 0 and c <= l60 * 1.005:
        return "60低"
    if k is not None:
        # 6770 9/4：RSV 低、月乖離負，但離 20 低還有一段；Cary 預警 No，不能只因乖離標 K20低。
        if k <= 35.0 and l20 > 0 and c <= l20 * 1.005:
            return "K20低"
        if k >= 70.0 and h20 > 0 and c >= h20 * K20_HIGH_NEAR:
            return "K20高"
        return "No"
    if l20 > 0 and c <= l20 * 1.005:
        return "K20低"
    if bias < 0.0:
        return "K20低"
    if h20 > 0 and c >= h20 * K20_HIGH_NEAR:
        return "K20高"
    return "No"


def hi_lo_tag(close, h20, h10, h5, l20, l10, l5) -> str:
    """高低格：20 高／20 低允許 0.2% 貼齊；10／5 要收盤碰到當日極值。

    6526 9/9 收 643、5 日高 644：Cary 預警 No，不能因 0.998 誤標 5高。
    6770 9/7 收 72.9、10 日高 73.0：Cary 寫 5高，0.998 會誤標 10高。
    """
    try:
        c = float(close)
    except (TypeError, ValueError):
        return "No"

    def _px(v) -> float:
        try:
            x = float(v or 0)
            return x if x == x else 0.0
        except (TypeError, ValueError):
            return 0.0

    h20, h10, h5 = _px(h20), _px(h10), _px(h5)
    l20, l10, l5 = _px(l20), _px(l10), _px(l5)
    if h20 > 0 and c >= h20 * 0.998:
        return "20高"
    if h10 > 0 and c >= h10:
        return "10高"
    if h5 > 0 and c >= h5:
        return "5高"
    if l20 > 0 and c <= l20 * 1.002:
        return "20低"
    if l10 > 0 and c <= l10 * 1.002:
        return "10低"
    if l5 > 0 and c <= l5:
        return "5低"
    return "No"


def display_alert_cell(alert: str, hi_lo: str) -> str:
    """預警欄呈現：No 時仍露出高低；K20 與 20高／10低重疊時優先顯示高低（CaryBot 同欄）。

    作者公開：最高價＝20高（如何賣）。高低格已是 20高 → 畫面寫「最高價」，
    不要留 K20高。5高／5低不蓋過反向 K20（6526 8/17 Cary 是 K20高，不是 5低）。
    """
    a = str(alert or "").strip()
    h = str(hi_lo or "").strip()
    if a == "60低":
        return a
    if h == "20高":
        if a in ("", "No", "—") or a.startswith("K20") or a == "最高價":
            return "最高價"
    if h in ("10高", "20低", "10低"):
        if a in ("", "No", "—") or a.startswith("K20"):
            return h
    if h in ("5高", "5低"):
        if a in ("", "No", "—"):
            return h
        if a.startswith("K20"):
            a_high = "高" in a and "低" not in a
            h_high = "高" in h
            if a_high != h_high:
                return a
            return h
    if a and a not in ("No", "—"):
        return a
    return "No"


def candle_up_taiwan(close, prev_close=None, open_=None) -> bool:
    """漲跌（相對昨收）：報價／連跌／箭頭訊號用。無昨收時退回收≥開。平盤視為漲。"""
    try:
        c = float(close)
    except (TypeError, ValueError):
        return True
    try:
        p = float(prev_close) if prev_close is not None else 0.0
    except (TypeError, ValueError):
        p = 0.0
    if p == p and p > 0:
        return c >= p
    try:
        o = float(open_) if open_ is not None else c
    except (TypeError, ValueError):
        o = c
    return c >= o


def candle_body_up_taiwan(close, prev_close=None, open_=None) -> bool:
    """K／量顯示色：陽紅陰綠＝收相對開（對齊籌碼K線）。無開盤才退回昨收。平盤當陽。

    參數順序與 candle_up_taiwan 相同，方便畫圖 callback 直接替換。
    """
    try:
        c = float(close)
    except (TypeError, ValueError):
        return True
    try:
        o = float(open_) if open_ is not None else float("nan")
    except (TypeError, ValueError):
        o = float("nan")
    if o == o and o > 0:
        return c >= o
    try:
        p = float(prev_close) if prev_close is not None else 0.0
    except (TypeError, ValueError):
        p = 0.0
    if p == p and p > 0:
        return c >= p
    return True


def volume_headline_rank(vol_rank_480=99, vol_rank_120=99, vol_rank_60=99) -> tuple[str, int]:
    """表頭量能：480 → 120 → 60，前 10 名才亮；否則退回 120 日量。"""
    try:
        r480, r120, r60 = int(vol_rank_480 or 99), int(vol_rank_120 or 99), int(vol_rank_60 or 99)
    except (TypeError, ValueError):
        return "120日量", 99
    if r480 <= 10:
        return "480日量", r480
    if r120 <= 10:
        return "120日量", r120
    if r60 <= 10:
        return "60日量", r60
    return "120日量", r120


def volume_rank_pair_text(vol_rank_480=99, vol_rank_120=99, vol_rank_60=99) -> str:
    """表頭短窗與 120 日並列，避免一張第 7、一張第 25 以為算錯。"""
    lab, n = volume_headline_rank(vol_rank_480, vol_rank_120, vol_rank_60)
    try:
        r120 = int(vol_rank_120 or 99)
    except (TypeError, ValueError):
        r120 = 99
    if lab == "120日量":
        return f"120日第 {n} 名"
    short = str(lab).replace("量", "")
    return f"{short}第{n} · 120日第{r120}"


def double_green_breakout(
    yest_profit_pct: float,
    yest_alert: str,
    today_profit_pct: float,
    today_alert: str,
) -> bool:
    """scan_double_green_breakout 同一套（雙綠脫離）。"""
    was_green = is_profit_display_zero(yest_profit_pct) or str(yest_alert or "") in ("60低", "K20低")
    breakout = (not is_profit_display_zero(today_profit_pct)) and str(today_alert or "") != "60低"
    return bool(was_green and breakout)


def leave_zero_screen_ok(
    yest_profit_pct: float,
    today_profit_pct: float,
    *,
    yest_alert: str = "",
    today_alert: str = "",
) -> Tuple[bool, str]:
    """黃金買點海選（leave_zero）：以獲利格實綠為主，雙綠脫離為輔；今日獲利 ≤5%。"""
    try:
        pt = float(today_profit_pct)
        py = float(yest_profit_pct)
    except (TypeError, ValueError):
        return False, "獲利無法計算"
    if pt > LEAVE_ZERO_SCREEN_MAX_PCT:
        return False, f"今日獲利 {format_profit_pct(pt)} 已超過海選上限 {LEAVE_ZERO_SCREEN_MAX_PCT:.0f}%"
    hit, reason = card_row_leave_zero(py, pt, yest_alert=yest_alert, today_alert=today_alert)
    if hit:
        return True, reason
    return False, "未達黃金買點獲利條件"


def leave_zero_from_quote_df(df) -> bool:
    """官方日 K：昨／今獲利是否達黃金買點（與海選 leave_zero_screen_ok、查股同一條）。

    盤中未收柱不准塞進 df。缺列／算不出＝False，不准回落海選桶快取。
    """
    idxs = leave_zero_bar_indices(df)
    if not idxs:
        return False
    n = len(df)
    return bool(idxs and int(idxs[-1]) == n - 1)


def leave_zero_bar_indices(df) -> List[int]:
    """可見窗內每根達黃金買點（leave_zero_screen_ok）的柱 index。

    與 leave_zero_from_quote_df／海選同一條公式；還在零不算。空／不足回 []。
    盤中未收柱不准塞進 df。
    """
    if df is None or len(df) < 2:
        return []
    try:
        profits = profit_pct_cal60_series(df)
    except Exception:
        return []
    if profits is None or len(profits) < 2:
        return []
    close_s = df["close"].astype(float)
    n = len(close_s)
    low60 = close_s.rolling(60, min_periods=20).min()
    high20 = close_s.rolling(20, min_periods=5).max()
    low20 = close_s.rolling(20, min_periods=5).min()
    ma20 = close_s.rolling(20, min_periods=1).mean()
    bias = pd.Series(0.0, index=close_s.index)
    ok_ma = ma20 > 0
    bias.loc[ok_ma] = (
        (close_s.loc[ok_ma] - ma20.loc[ok_ma]) / ma20.loc[ok_ma] * 100.0
    ).round(1)
    span = (high20 - low20).clip(lower=close_s * 0.002)
    rsv = ((close_s - low20) / span * 100.0).clip(0, 100).round(1)

    def tag_at(i: int) -> str:
        return alert_tag(
            float(close_s.iloc[i]),
            low60=float(low60.iloc[i] or 0),
            high20=float(high20.iloc[i] or 0),
            low20=float(low20.iloc[i] or 0),
            bias_monthly=float(bias.iloc[i] if pd.notna(bias.iloc[i]) else 0),
            rsv=float(rsv.iloc[i]) if pd.notna(rsv.iloc[i]) else None,
        )

    tags = [tag_at(i) for i in range(n)]
    halt = None
    if "is_halt" in df.columns:
        halt = df["is_halt"].fillna(False).astype(bool)
    out: List[int] = []
    for i in range(1, n):
        if halt is not None and bool(halt.iloc[i]):
            continue
        try:
            py = float(profits.iloc[i - 1])
            pt = float(profits.iloc[i])
        except (TypeError, ValueError):
            continue
        if py != py or pt != pt:  # NaN
            continue
        ok, _ = leave_zero_screen_ok(
            py, pt, yest_alert=tags[i - 1], today_alert=tags[i]
        )
        if ok:
            out.append(i)
    return out


def card_alerts_for_df(df, today_iloc: int = -1) -> Tuple[str, str]:
    """回傳 (昨預警, 今預警)，對齊決策卡預警欄。today_iloc 可指歷史那一根。"""
    import pandas as pd

    close_s = df["close"].astype(float)
    if len(close_s) < 2:
        return "No", "No"
    low60 = close_s.rolling(60, min_periods=20).min()
    high20 = close_s.rolling(20, min_periods=5).max()
    low20 = close_s.rolling(20, min_periods=5).min()
    ma20 = close_s.rolling(20, min_periods=1).mean()
    bias = pd.Series(0.0, index=close_s.index)
    ok = ma20 > 0
    bias.loc[ok] = ((close_s.loc[ok] - ma20.loc[ok]) / ma20.loc[ok] * 100.0).round(1)
    span = (high20 - low20).clip(lower=close_s * 0.002)
    rsv = ((close_s - low20) / span * 100.0).clip(0, 100).round(1)

    def tag_at(i: int) -> str:
        return alert_tag(
            float(close_s.iloc[i]),
            low60=float(low60.iloc[i] or 0),
            high20=float(high20.iloc[i] or 0),
            low20=float(low20.iloc[i] or 0),
            bias_monthly=float(bias.iloc[i] if pd.notna(bias.iloc[i]) else 0),
            rsv=float(rsv.iloc[i]) if pd.notna(rsv.iloc[i]) else None,
        )

    try:
        t = int(today_iloc)
    except (TypeError, ValueError):
        t = -1
    n = len(close_s)
    ti = t if t >= 0 else n + t
    yi = ti - 1
    if yi < 0 or ti >= n:
        return "No", "No"
    return tag_at(yi), tag_at(ti)
