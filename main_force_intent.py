"""全層級「裸K＋價量主力意圖」覆核：不論結構落在哪一層都掛載，輸出【主力意圖判讀（裸K＋價量）】。

六大判別：攻擊吃貨（真突破）、高檔派發／誘多（假突破一票否決）、低檔承接／甩轎、
籌碼鎖定洗盤、棄守／破線殺盤、近 3～5 日連續量價背離。處置中量能基準改比處置期均量。
只描述量價，不產生買訊；往下只寫減碼／停損。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Optional, Tuple

import numpy as np
import pandas as pd

from elliott_wave_engine import _in_disp_window, fmt_px, is_bearish_marubozu, naked_k_features

_PULLBACK_MODES = ("IMPULSE_BULL", "MAJOR_WAVE2_PULLBACK", "BOTTOM_ABC_BOUNCE", "CORRECTIVE_ABC")
_STAGE_ZH = {
    "A": "創高回測／第4浪整理",
    "B": "中繼箱型／橫盤整理",
    "C": "主升急漲／高乖離末端",
    "D": "頭部成形／空頭破位",
    "E": "處置分盤／流動性凍結／量薄",
}
_BEAR_PRIMARY = frozenset({
    "V_TOP", "HS_TOP", "BROKEN_TOP", "DOUBLE_TOP", "TRIPLE_TOP",
    "APPROACHING_DOWN_BREAKOUT", "IMPULSE_BEAR",
})
_BULL_PRIMARY = frozenset({
    "IMPULSE_BULL", "MAJOR_WAVE2_PULLBACK", "BROKEN_BOTTOM", "BOTTOM_ABC_BOUNCE",
})
_BOX_PRIMARY = frozenset({
    "BOX_CONTINUATION", "BOX_RANGE", "FLAT", "FALLBACK_FIB_BOX",
})
_THIN_MV20_LOTS = 500.0
_HIGH_BIAS_PCT = 15.0
_CLIMAX_VR20 = 3.0


@dataclass
class IntentReadout:
    lines: List[str] = field(default_factory=list)
    veto_green: bool = False
    abandon: str = ""
    attack: bool = False
    absorb_level: Optional[float] = None


def _vol_base(df: pd.DataFrame, disp: Any) -> Tuple[float, str]:
    v = df["volume"].astype(float).values
    n = len(v)
    if _in_disp_window(df, n - 1, disp):
        idx = [i for i in range(n - 1) if _in_disp_window(df, i, disp)]
        if len(idx) >= 2:
            return float(v[idx].mean()), "處置期均量"
    return (float(v[-6:-1].mean()) if n >= 6 else float(v[:-1].mean() if n > 1 else 0.0)), "5日均量"


def _levels(res: Any, ref: float) -> Tuple[List[Tuple[float, str]], List[Tuple[float, str]]]:
    lv: List[Tuple[float, str]] = []
    for k, v in list((getattr(res, "fib_levels", None) or {}).items()) + list((getattr(res, "targets", None) or {}).items()):
        if v:
            lv.append((float(v), str(k)))
    inv = getattr(res, "invalidation_price", None)
    if inv:
        lv.append((float(inv), "失效線"))
    dfn = getattr(res, "defense_level", None)
    if dfn:
        lv.append((float(dfn[0]), str(dfn[1])))
    plan = getattr(res, "plan", None)
    if plan is not None and plan.trail_stop:
        lv.append((float(plan.trail_stop), "移動防守"))
    above = sorted([t for t in lv if t[0] > ref], key=lambda t: t[0])
    below = sorted([t for t in lv if t[0] <= ref], key=lambda t: -t[0])
    return above, below


def read_intent(df: pd.DataFrame, res: Any, disp: Any = None, open_is_ref: bool = False) -> IntentReadout:
    """open_is_ref：開盤欄只是參考價（興櫃＝前日均價），實體／影線／開高走低一律不判。"""
    out = IntentReadout()
    n = len(df)
    if n < 8:
        out.lines.append("日K不足 8 根，不判主力意圖")
        return out
    o, h, lo, c = (df[k].astype(float).values for k in ("open", "high", "low", "close"))
    v = df["volume"].astype(float).values
    f = naked_k_features(df, -1)
    base, base_name = _vol_base(df, disp)
    vr = float(v[-1] / base) if base > 0 else 0.0
    pc = float(c[-2])
    above, below = _levels(res, pc)
    ma20 = pd.Series(c).rolling(20).mean().values
    if n >= 25 and ma20[-1] < ma20[-6] * 0.995 and ma20[-1] > pc * 0.995:
        above = sorted(above + [(float(ma20[-1]), "下彎月線（MA20）")], key=lambda t: t[0])
    prior_hi = float(h[-21:-1].max())
    k_txt = f"實體 {f['body_ratio'] * 100:.0f}%、上影 {f['upper_wick'] * 100:.0f}%、下影 {f['lower_wick'] * 100:.0f}%、收在 K 棒 {f['close_pos'] * 100:.0f}% 處"
    if open_is_ref:
        k_txt = f"興櫃無官方開盤價，實體／影線不判讀；收在當日高低區間 {f['close_pos'] * 100:.0f}% 處"
    out.lines.append(f"當日裸K：{k_txt}；量為{base_name} {vr:.2f} 倍")

    hit_res = [t for t in above if h[-1] >= t[0] * 0.995] or ([(prior_hi, "前高")] if h[-1] >= prior_hi * 0.995 else [])
    hit_sup = [t for t in below if lo[-1] <= t[0] * 1.01]
    bear_mode = str(getattr(res, "mode", "")) == "IMPULSE_BEAR"

    if not open_is_ref and not bear_mode and hit_res and vr >= 1.3 and f["body"] > 0 and f["body_ratio"] >= 0.6 and f["close_pos"] >= 0.75 and c[-1] >= hit_res[0][0]:
        out.attack = True
        out.lines.append(
            f"主力攻擊吃貨（真突破）：{hit_res[0][1]} {fmt_px(hit_res[0][0])} 帶量 {vr:.2f} 倍實體長紅收高檔 → 突破有效，可上移移動防守"
        )
    gap_fade = o[-1] > pc and c[-1] < o[-1] and c[-1] < pc
    low_box = "低檔" in str(getattr(res, "title_badge", "") or "") or "低檔" in " ".join(str(x) for x in (getattr(res, "stage_lines", None) or [])[:8])
    mode = str(getattr(res, "mode", "") or "")
    low_leg = mode in ("BOTTOM_ABC_BOUNCE", "MAJOR_WAVE2_PULLBACK")
    if not open_is_ref and not low_box and not bear_mode and not low_leg and hit_res and vr >= 1.5 and (f["upper_wick"] >= 0.35 or gap_fade):
        out.veto_green = True
        why = f"留長上影 {f['upper_wick'] * 100:.0f}%" if f["upper_wick"] >= 0.35 else "開高走低收黑"
        out.lines.append(
            f"高檔派發／誘多：{hit_res[0][1]} {fmt_px(hit_res[0][0])} 爆量 {vr:.2f} 倍卻{why} → 主力逢高倒貨／假突破疑慮（一票否決，不亮趨勢綠徽章）"
        )
    elif low_leg and hit_res and vr >= 1.5 and (f["upper_wick"] >= 0.35 or gap_fade):
        why = f"留長上影 {f['upper_wick'] * 100:.0f}%" if f["upper_wick"] >= 0.35 else "開高走低收黑"
        out.lines.append(
            f"反彈遇壓派發疑慮：{hit_res[0][1]} {fmt_px(hit_res[0][0])} 爆量 {vr:.2f} 倍卻{why}"
        )
    if not open_is_ref and hit_sup and c[-1] > hit_sup[0][0] and vr >= 1.2 and f["lower_wick"] >= 0.4 and f["close_pos"] >= 0.5:
        out.absorb_level = hit_sup[0][0]
        out.lines.append(
            f"低檔承接／甩轎洗盤：測 {hit_sup[0][1]} {fmt_px(hit_sup[0][0])} 破線拉回、帶量 {vr:.2f} 倍長下影 {f['lower_wick'] * 100:.0f}% → 低檔有買盤承接，強化該低點防守"
        )
    prev = float(c[-2]) if n >= 2 else float(c[-1])
    chg = (float(c[-1]) - prev) / prev if prev else 0.0
    locked_dn = (not open_is_ref) and chg <= -0.095 and float(c[-1]) <= float(lo[-1]) * 1.004
    one_word = (not open_is_ref) and (float(h[-1]) - float(lo[-1])) <= max(float(c[-1]) * 0.004, 0.05)
    if locked_dn:
        out.lines.append(
            f"收盤鎖死跌停（約 {chg * 100:.1f}%）：洗盤與控盤健康句不採用；"
            + ("仍鎖在跌停，量能不足以稱打開" if one_word or vr < 1.5 else f"量 {vr:.2f} 倍，跌停尚未打開")
            + "。原因：跌停鎖死隔日續殺風險高"
        )
    long_black = (not open_is_ref) and is_bearish_marubozu(f["body"], f["body_ratio"], f["close_pos"], chg)
    if long_black:
        out.lines.append(f"實體長黑空方主導（實體 {f['body_ratio'] * 100:.0f}% 收低）：空方主導，洗盤健康句不採用")
    if (not open_is_ref) and f["upper_wick"] >= 0.45 and f["close_pos"] <= 0.55:
        vol_word = "爆量" if vr >= 1.5 else "量能"
        post = int(getattr(disp, "post_disposition_days", 0) or 0) if disp is not None else 0
        mode = str(getattr(res, "mode", ""))
        near_high = n > 21 and float(c[-1]) >= float(h[-21:-1].max()) * 0.97
        if mode == "IMPULSE_BEAR":
            prefix = "反彈"
        elif mode in ("MAJOR_WAVE2_PULLBACK", "BOTTOM_ABC_BOUNCE"):
            prefix = "回測"
        elif mode in ("FALLBACK_FIB_BOX",) or "箱" in str(getattr(res, "title_badge", "") or ""):
            prefix = "區間"
        elif 1 <= post <= 3:
            prefix = "出關"
        elif near_high:
            prefix = "高檔"
        else:
            prefix = "區間"
        out.lines.append(
            f"{prefix}{vol_word}長上影換手遇壓（量 {vr:.2f} 倍、上影 {f['upper_wick'] * 100:.0f}%）：原因是衝高留影、收不上去"
        )
    pull = str(getattr(res, "mode", "")) in _PULLBACK_MODES and c[-1] <= float(c[-6:-1].max())
    if not open_is_ref and not locked_dn and not long_black and pull and vr <= 0.7 and f["body_ratio"] <= 0.35:
        out.lines.append(f"籌碼鎖定洗盤：拉回量急縮至 {vr:.2f} 倍＋小實體／十字星止穩 → 健康回測，非出貨結構。原因：價跌且量縮、實體小")
    broke = [t for t in below if pc >= t[0] > c[-1]]
    if not open_is_ref and broke and f["body"] < 0 and f["body_ratio"] >= 0.6 and f["close_pos"] <= 0.15 and f["lower_wick"] <= 0.1 and vr >= 1.3:
        out.abandon = f"主力棄守：帶量 {vr:.2f} 倍長黑貫破{broke[0][1]} {fmt_px(broke[0][0])} → 減碼／停損防守"
        out.lines.append(f"破線殺盤（最高優先）：{out.abandon}")

    k = 4
    dc = np.diff(c[-k - 1:])
    dv = np.diff(v[-k - 1:])
    up_vol_up = sum(1 for a, b in zip(dc, dv) if a > 0 and b > 0)
    dn_vol_dn = sum(1 for a, b in zip(dc, dv) if a < 0 and b < 0)
    up_vol_dn = sum(1 for a, b in zip(dc, dv) if a > 0 and b < 0)
    dn_vol_up = sum(1 for a, b in zip(dc, dv) if a < 0 and b > 0)
    if open_is_ref and float(v[-1]) <= 0:
        out.lines = ["無成交／量價不判（0 張，不標漲跌、不判帶量）"]
        return out
    if open_is_ref and float(v[-1]) < 20:
        out.lines.append("興櫃量能 < 20 張：不判帶量")
    if disp is not None and getattr(disp, "is_disposition", False):
        div = "處置分盤期間量能受撮合制度壓抑，量價背離不判"
    elif f["body"] < 0 and (locked_dn or long_black):
        div = "當日空方主導，價跌量縮不算健康洗盤"
    elif bear_mode:
        div = "空頭結構裡的價漲不當多頭控盤健康"
    elif up_vol_up + dn_vol_dn >= 3:
        div = "價漲量增 → 多頭控盤健康" if c[-1] >= c[-2] else "價跌量縮 → 整理觀察"
    elif up_vol_dn + dn_vol_up >= 3:
        div = "價漲量縮／價跌量增 → 反彈無力、防再探底"
    else:
        div = "量價互有消長，無連續背離"
    v20 = float(v[-21:-1].mean()) if n >= 21 else float(v[:-1].mean())
    near_hi = c[-1] >= float(h[-21:].max()) * 0.95
    stall = [i for i in (-1, -2, -3) if v[i] > 1.5 * v20 and c[i] <= c[i - 1] * 1.005]
    if near_hi and len(stall) >= 2 and not getattr(disp, "is_disposition", False):
        div += f"；高檔連續 {len(stall)} 日爆量不漲（>20日均量1.5倍）→ 籌碼鬆動"
        out.veto_green = True
    out.lines.append(f"近 {k} 日量價：{div}")
    joined = "\n".join(out.lines)
    if any(s in joined for s in ("上影線出貨", "長上影", "空方主導", "跌停", "派發")):
        out.lines = [ln for ln in out.lines if "→ 多頭控盤健康" not in ln]
    if len(out.lines) == 2:
        out.lines.insert(
            1,
            "六大判別：興櫃無開盤價，攻擊／派發／承接／鎖碼／棄守（需實體／影線）不判，只看量價背離"
            if open_is_ref
            else "六大判別：今日未觸發攻擊／派發／承接／鎖碼／棄守條件，維持結構判讀",
        )
    return out


def project_session_volume(volume: float, now: Optional[Any] = None) -> float:
    """盤中累計量換成預估全日量。開盤前與 13:30 後不放大。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    clock = now or datetime.now(ZoneInfo("Asia/Taipei"))
    # 帶時區的時刻一律換成台北時間；不帶時區的照舊視為台北時間。
    if isinstance(clock, datetime) and clock.utcoffset() is not None:
        clock = clock.astimezone(ZoneInfo("Asia/Taipei"))
    minutes = clock.hour * 60 + clock.minute
    open_m, close_m = 9 * 60, 13 * 60 + 30
    if minutes <= open_m or minutes >= close_m or volume <= 0:
        return float(volume)
    elapsed = max(15, minutes - open_m)
    return float(volume) * ((close_m - open_m) / elapsed)


def _rsi(closes: List[float], n: int = 14) -> List[float]:
    if len(closes) <= n:
        return []
    out: List[float] = []
    gain = loss = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gain += max(d, 0.0)
        loss += max(-d, 0.0)
    ag, al = gain / n, loss / n
    out.append(100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al))
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0.0)) / n
        al = (al * (n - 1) + max(-d, 0.0)) / n
        out.append(100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al))
    return out


def read_tape(df: pd.DataFrame, *, ex_dividend: bool = False) -> str:
    """裸 K 七形、量價九結構、主力六意圖、缺口三類與 RSI 背離。只描述，非買訊。"""
    if df is None or len(df) < 8 or "volume" not in df.columns:
        return ""
    c = df["close"].astype(float)
    v = df["volume"].astype(float)
    f = naked_k_features(df, -1)
    prev = naked_k_features(df, -2)
    last, prev_c = float(c.iloc[-1]), float(c.iloc[-2])
    mv5 = float(v.iloc[-6:-1].mean()) if len(v) >= 6 else 0.0
    mv20 = float(v.iloc[-21:-1].mean()) if len(v) >= 21 else mv5
    mv60 = float(v.iloc[-61:-1].mean()) if len(v) >= 61 else mv20
    vol = float(v.iloc[-1])
    if "is_live" in df.columns and str(df["is_live"].iloc[-1]).lower() == "true":
        vol = project_session_volume(vol)
    up = last > prev_c * 1.003
    dn = last < prev_c * 0.997
    if vol <= 0 or mv5 <= 0:
        vol_name = "零成交"
    elif mv60 and vol < 0.5 * mv60:
        vol_name = "地量"
    elif vol >= 1.8 * mv5 and not up:
        vol_name = "爆量滯漲"
    elif up and vol >= mv5:
        vol_name = "價漲量增"
    elif up and vol < mv5:
        vol_name = "價漲量縮"
    elif dn and vol >= mv5:
        vol_name = "價跌量增"
    elif dn and vol < mv5:
        vol_name = "價跌量縮"
    elif vol >= 1.3 * max(mv20, 1e-6):
        vol_name = "量能偏高"
    elif vol <= 0.8 * max(mv20, 1e-6):
        vol_name = "量能溫和"
    else:
        vol_name = "量能中性"
    shape = ""
    if f["lower_wick"] >= 0.55 and f["close_pos"] >= 0.6 and f["lower_wick"] > f["upper_wick"] * 2:
        shape = "探底針"
    elif f["upper_wick"] >= 0.55 and f["close_pos"] <= 0.4 and f["upper_wick"] > f["lower_wick"] * 2:
        shape = "避雷針"
    elif abs(f["body"]) > abs(prev["body"]) and (
        (f["body"] > 0 and prev["body"] < 0 and last > float(df["open"].iloc[-2]))
        or (f["body"] < 0 and prev["body"] > 0 and last < float(df["open"].iloc[-2]))
    ):
        shape = "破底翻吞噬" if f["gap_pct"] <= -1 and f["body"] > 0 else "多空吞噬"
    elif abs(prev["body"]) > 0 and abs(f["body"]) < abs(prev["body"]) * 0.5 and last > float(df["high"].iloc[-2]):
        shape = "母子收斂突破"
    elif len(df) >= 3:
        b0, b2 = naked_k_features(df, -3), f
        if b0["body"] < 0 and b2["body"] > 0 and float(c.iloc[-2]) < float(c.iloc[-3]):
            shape = "晨星"
        elif b0["body"] > 0 and b2["body"] < 0 and float(c.iloc[-2]) > float(c.iloc[-3]):
            shape = "夜星"
    if not shape and f["body_ratio"] >= 0.85 and f["upper_wick"] < 0.08 and f["lower_wick"] < 0.08:
        shape = "光頭光腳實體"
    hi20 = float(df["high"].astype(float).iloc[-21:-1].max()) if len(df) >= 21 else float(df["high"].iloc[:-1].max())
    lo20 = float(df["low"].astype(float).iloc[-21:-1].min()) if len(df) >= 21 else float(df["low"].iloc[:-1].min())
    if last > hi20 and vol >= 1.5 * max(mv5, 1e-6) and f["body"] > 0:
        intent = "點火突破"
    elif last < lo20 and f["close_pos"] >= 0.55 and f["lower_wick"] >= 0.35:
        intent = "破底洗盤甩轎"
    elif f["upper_wick"] >= 0.4 and vol >= 1.5 * max(mv5, 1e-6) and last >= hi20 * 0.99:
        intent = "拉高派發"
    elif last > hi20 and float(df["close"].iloc[-1]) < hi20:
        intent = "誘多假突破"
    elif shape == "探底針" and vol <= max(mv20, 1e-6):
        intent = "低檔吸籌"
    elif vol <= 0.7 * max(mv20, 1e-6) and f["body_ratio"] <= 0.4:
        intent = "控盤第4浪鎖碼"
    else:
        intent = ""
    gap = ""
    if abs(f["gap_pct"]) >= 1.0:
        if ex_dividend:
            gap = "除權息跳空，不當破位"
        elif vol >= 1.5 * max(mv20, 1e-6) and (last > hi20 or last < lo20):
            gap = "突破缺口"
        elif f["body_ratio"] < 0.35 and vol >= 1.8 * max(mv5, 1e-6):
            gap = "竭盡缺口"
        else:
            gap = "測量缺口"
    rsi = _rsi([float(x) for x in c.tolist()])
    div = ""
    if len(rsi) >= 10 and len(c) >= 24:
        window = c.iloc[-12:]
        older = c.iloc[-24:-12]
        if float(window.max()) > float(older.max()) and rsi[-1] < rsi[-12]:
            div = "RSI 頂背離（輔助，非賣訊）"
        elif float(window.min()) < float(older.min()) and rsi[-1] > rsi[-12]:
            div = "RSI 底背離（輔助，非買訊）"
    parts = [p for p in (
        f"裸K {shape}" if shape else "",
        f"量價 {vol_name}（MV5 {vol / mv5:.2f} 倍）" if mv5 else "",
        f"主力 {intent}" if intent else "",
        gap,
        div,
    ) if p]
    return "｜".join(parts)


def recent_true_breakout(df: pd.DataFrame, look: int = 10, open_is_ref: bool = False) -> bool:
    """近 look 根內是否有一根「帶量（>5日均量1.3倍）＋實體≥60%＋收在 K 棒 75% 以上＋收創 20 日新高」的真突破K。"""
    n = len(df)
    if n < 26 or open_is_ref:
        return False
    c = df["close"].astype(float).values
    v = df["volume"].astype(float).values
    for i in range(n - look, n):
        base = float(v[i - 5:i].mean())
        f = naked_k_features(df, i)
        if (
            base > 0 and v[i] >= 1.3 * base and f["body"] > 0 and f["body_ratio"] >= 0.6
            and f["close_pos"] >= 0.75 and c[i] >= float(c[i - 20:i].max())
        ):
            return True
    return False


def _finite_px(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out and abs(out) != float("inf") else None


def _ma_last(closes: np.ndarray, n: int) -> Optional[float]:
    if len(closes) < n:
        return None
    val = float(pd.Series(closes).rolling(n).mean().iloc[-1])
    return val if val == val else None


def _mean_vol(vol: np.ndarray, look: int) -> float:
    if len(vol) < 2:
        return float(vol[-1]) if len(vol) else 0.0
    window = vol[-look - 1:-1] if len(vol) > look else vol[:-1]
    return float(window.mean()) if len(window) else 0.0


def _box_position_zh(close: float, box_low: Optional[float], box_high: Optional[float]) -> str:
    lo, hi = _finite_px(box_low), _finite_px(box_high)
    if lo is None or hi is None or hi <= lo:
        return "箱內"
    pos = (close - lo) / (hi - lo)
    if pos >= 0.75:
        return "箱頂"
    if pos <= 0.25:
        return "箱底"
    return "箱中"


def _red_black_vol_ratio(df: pd.DataFrame, look: int = 20) -> Optional[float]:
    if df is None or len(df) < 4 or "volume" not in df.columns:
        return None
    tail = df.tail(look)
    red = tail.loc[tail["close"].astype(float) >= tail["open"].astype(float), "volume"].astype(float)
    black = tail.loc[tail["close"].astype(float) < tail["open"].astype(float), "volume"].astype(float)
    if red.empty or black.empty or float(black.mean()) <= 0:
        return None
    return float(red.mean()) / float(black.mean())


_SECOND_DISPOSITION_MARKERS = ("再次處置", "第二次處置", "二度處置", "全額圈存", "30日內再處置")


def build_stage_adaptive_intent(
    df: Optional[pd.DataFrame] = None,
    *,
    primary_mode: Optional[str] = None,
    direction: Optional[str] = None,
    is_disposition: bool = False,
    disposition_interval_min: Optional[int] = None,
    disposition_reason: Optional[str] = None,
    is_liquidity_frozen: bool = False,
    thin_liquidity: bool = False,
    short_defense_px: Optional[float] = None,
    resistance_px: Optional[float] = None,
    box_high: Optional[float] = None,
    box_low: Optional[float] = None,
    subwave_tf: Optional[str] = None,
    subwave_segments_count: Optional[int] = None,
) -> Dict[str, Any]:
    """五階段自適應量價／裸K／細微波診斷。純客觀描述，non_signal 固定 True。"""
    del subwave_tf, subwave_segments_count
    mode = str(primary_mode or "")
    bearish = str(direction or "") == "bear" or mode in _BEAR_PRIMARY
    tags: List[str] = []
    o = h = lo = c = v = None
    n = 0
    if df is not None and len(df) and {"open", "high", "low", "close"}.issubset(df.columns):
        o, h, lo, c = (df[k].astype(float).values for k in ("open", "high", "low", "close"))
        v = df["volume"].astype(float).values if "volume" in df.columns else np.zeros(len(df))
        n = len(c)
    mv20 = _mean_vol(v, 20) if v is not None else 0.0
    mv5 = _mean_vol(v, 5) if v is not None else 0.0
    last_v = float(v[-1]) if v is not None and n else 0.0
    vr5 = (last_v / mv5) if mv5 > 0 else 0.0
    vr20 = (last_v / mv20) if mv20 > 0 else 0.0
    if not thin_liquidity and mv20 > 0 and mv20 < _THIN_MV20_LOTS:
        thin_liquidity = True
    feat = naked_k_features(df, -1) if df is not None and n >= 1 else {
        "body": 0.0, "body_ratio": 0.0, "upper_wick": 0.0, "lower_wick": 0.0, "close_pos": 0.5,
    }
    close = float(c[-1]) if n else 0.0
    bias = None
    ma20 = _ma_last(c, 20) if c is not None else None
    if ma20 and ma20 > 0 and n:
        bias = (close / ma20 - 1.0) * 100.0
    high_bias = bool(bias is not None and bias >= _HIGH_BIAS_PCT)
    wave5_end = "第5" in mode or mode == "PARABOLIC_RUN"

    def _pack(stage: str, window_zh: str, diagnosis: str, *, vol_off: bool, extra: Optional[List[str]] = None) -> Dict[str, Any]:
        return {
            "stage": stage,
            "stage_zh": _STAGE_ZH[stage],
            "window_basis_zh": window_zh,
            "diagnosis_zh": diagnosis,
            "tags": list(dict.fromkeys(tags + (extra or []))),
            "volume_inference_disabled": bool(vol_off),
            "non_signal": True,
        }

    if is_liquidity_frozen:
        tags.append("liquidity_frozen")
        return _pack(
            "E",
            "凍結結構價位與風控紅線（停用量比視窗）",
            "流動性凍結，停用量能主力意圖推斷，僅鎖定結構價位與風控紅線",
            vol_off=True,
        )
    if is_disposition:
        tags.append("disposition_volume_distorted")
        parts = ["處置分盤期間量能受撮合制度壓抑，處置量縮禁止誤判為量價背離"]
        interval = _finite_px(disposition_interval_min)
        reason = str(disposition_reason or "")
        second_by_reason = any(mark in reason for mark in _SECOND_DISPOSITION_MARKERS)
        second_by_old_rule = interval is not None and interval >= 20
        if second_by_old_rule or second_by_reason:
            tags.append("disposition_20m_alert")
            if second_by_old_rule:
                parts.append(f"{int(interval)} 分盤二度警示・優先警戒")
            else:
                minutes = int(interval) if interval is not None and interval >= 1 else 2
                parts.append(f"再次處置（{minutes} 分盤全額圈存）二度警戒・優先風控")
        return _pack(
            "E",
            "處置分盤自身撮合節奏（不以常規 2–3 日量比）",
            "；".join(parts),
            vol_off=True,
        )
    if thin_liquidity:
        tags.append("thin_liquidity")
        return _pack(
            "E",
            "20 日均量偏薄樣本（停用常規量比）",
            "20 日均量偏薄，量能訊號易失真，停用常規主力意圖推斷",
            vol_off=True,
        )

    if bearish:
        tags.append("bear_structure")
        platform = _finite_px(resistance_px) or _finite_px(box_high)
        prior_lo = float(lo[-6:-1].min()) if n >= 6 else (float(lo.min()) if n else None)
        long_black = bool(feat["body"] < 0 and feat["body_ratio"] >= 0.55 and feat["close_pos"] <= 0.3)
        upper_reject = bool(feat["upper_wick"] >= 0.35 or (feat["body"] < 0 and feat["close_pos"] <= 0.45))
        near_cap = bool(platform is not None and n and float(h[-1]) >= platform * 0.995 and close < platform)
        broke_low = bool(prior_lo is not None and n and close < prior_lo and vr20 >= 1.3 and long_black)
        if broke_low:
            tags.append("volume_break_prior_low")
            diag = "帶量摜破前低，偏主力棄守撤退"
        elif near_cap and upper_reject:
            tags.append("retest_platform_sell_side")
            diag = "跌破平台後再上平台遇壓，偏賣方防守節奏"
        else:
            diag = "空頭結構延續，以下檔破位與反壓區作觀察；下跌途中的短窗低點或長下影不視為多方承接"
        return _pack(
            "D",
            "頸線／前平台反壓與空方防守線（非 2 日雜訊低點）",
            diag,
            vol_off=False,
        )

    if mode == "PARABOLIC_RUN" or (high_bias and mode not in _BULL_PRIMARY) or (wave5_end and mode not in _BULL_PRIMARY):
        tags.append("high_extension")
        ma5 = _ma_last(c, 5) if c is not None else None
        climax_idx = [
            i for i in range(max(0, n - 10), n)
            if mv20 > 0 and float(v[i]) >= _CLIMAX_VR20 * mv20
        ] if v is not None else []
        climax_low = min((float(lo[i]) for i in climax_idx), default=None)
        stall = bool(
            vr20 >= _CLIMAX_VR20 and (feat["upper_wick"] >= 0.3 or feat["body"] < 0 or feat["close_pos"] <= 0.45)
        )
        broke_climax = bool(climax_low is not None and close < climax_low)
        if stall or broke_climax:
            tags.append("climax_distribution_watch")
            diag = "高檔天量派發／逢高調節警戒，留意跌破 MA5/爆量低點風險"
        else:
            rail = "、".join(x for x in (
                f"MA5 {ma5:.2f}" if ma5 else "",
                f"爆量低點 {climax_low:.2f}" if climax_low else "",
            ) if x) or "MA5/MA10 與爆量低點"
            diag = f"沿短期均線強勢推進，以 MA5/MA10 與爆量低點作移動觀察（{rail}）"
        return _pack(
            "C",
            "MA5／MA10／近期爆量 K 低點與 MV20（末端延伸窗）",
            diag,
            vol_off=False,
        )

    bullish = mode in _BULL_PRIMARY or str(direction or "") == "bull"
    if bullish:
        recent_lo = float(lo[-5:-1].min()) if n >= 5 else (float(lo.min()) if n else None)
        defense = _finite_px(short_defense_px) or recent_lo
        hold = bool(recent_lo is not None and close >= recent_lo * 0.995)
        long_lower = bool(feat["lower_wick"] >= 0.4)
        shrink = bool(vr5 <= 0.7)
        vol_surge = bool(vr5 >= 1.5 or vr20 >= 3.0)
        climax_conflict = bool(mv20 > 0 and last_v >= _CLIMAX_VR20 * mv20)
        long_black = bool(feat["body"] < 0 and feat["body_ratio"] >= 0.55)
        broke = bool(recent_lo is not None and close < recent_lo and long_black and vr5 >= 1.1)
        if broke:
            tags.append("short_abandon")
            diag = "帶量長黑跌破近期整理低點，偏短線主力轉弱棄守"
        elif vol_surge or climax_conflict:
            tags.append("high_vol_turnover_warn")
            bits = ["高檔爆量換手／派發警戒"]
            if hold:
                bits.append("回測近期低點支撐未破")
            if long_lower:
                bits.append("留長下影承接")
            else:
                bits.append("防守位置仍觀察近 2–5 日低點")
            diag = "、".join(bits)
        elif hold and shrink and not climax_conflict:
            tags.append("shrink_wash")
            how = "量能萎縮"
            diag = f"回測近期低點支撐未破、{how}，偏量縮洗盤整理、主力未棄守"
        else:
            diag = "多方回測觀察：近 2–5 日低點與短線結構防守尚未確認棄守"
        return _pack(
            "A",
            "近 2–5 日回測低點與短線結構／細微波支撐（非全市場固定窗）",
            diag,
            vol_off=False,
        )

    rb = _red_black_vol_ratio(df) if df is not None else None
    seat = _box_position_zh(close, box_low if box_low is not None else (float(lo[-20:].min()) if n >= 5 else None),
                            box_high if box_high is not None else (float(h[-20:].max()) if n >= 5 else None))
    vol_up = bool(vr5 >= 1.1 or (rb is not None and rb >= 1.15))
    vol_dn = bool(vr5 <= 0.85 or (rb is not None and rb < 0.9))
    broke_box = bool(_finite_px(box_low) is not None and close < float(box_low) and feat["body"] < 0 and vr5 >= 1.1)
    if broke_box:
        diag = "帶量跌破箱底轉弱"
        tags.append("box_breakdown")
    elif seat == "箱頂" and vol_up:
        diag = "逼近箱頂量增試攻"
    elif seat == "箱底" and vol_dn:
        diag = "回測箱底縮量守穩"
    else:
        diag = "箱內量縮換手" if vol_dn or seat == "箱中" else "箱型區間整理，紅黑量比作換手觀察"
    if mode.startswith("TRI_") or mode.startswith("WEDGE_") or mode in _BOX_PRIMARY:
        tags.append("range_structure")
    return _pack(
        "B",
        "近 10–20 日箱頂／箱底與區間紅黑均量（濾 2–3 日雜訊）",
        diag,
        vol_off=False,
    )


def apply_intent(res: Any, df: pd.DataFrame, disp: Any = None, open_is_ref: bool = False) -> None:
    from wave_plan_v7 import PERIOD_TREND, PERIOD_WASH

    it = read_intent(df, res, disp, open_is_ref)
    res.intent = it
    plan = getattr(res, "plan", None)
    if plan is None:
        return
    if getattr(it, "lines", None) and any("空方主導" in str(x) for x in it.lines):
        plan.period = "空方主導防守期"
        plan.period_note = "實體長黑收在下段，不寫中性整理或洗盤"
    if it.abandon and not plan.alert:
        plan.alert = it.abandon
    base = (getattr(res, "pattern", None) or (None, None))[0]
    if it.attack and base is not None and base.code == "PATTERN_BULL" and plan.period == PERIOD_WASH and not it.veto_green:
        plan.period = PERIOD_TREND
        plan.period_note = "型態頸線帶量真突破：趨勢續抱，頸線為移動防守"
    if it.veto_green and plan.period == PERIOD_TREND:
        plan.period = PERIOD_WASH
        plan.period_note = "主力派發／爆量不漲疑慮：一票否決趨勢續抱，先守下檔支撐"
    elif plan.period == PERIOD_TREND and not it.attack and not recent_true_breakout(df, open_is_ref=open_is_ref):
        plan.period = PERIOD_WASH
        plan.period_note = "近 10 日未見帶量真突破K：趨勢綠燈暫不點亮，以回測防守看待"
    if it.absorb_level and plan.trail_stop and it.absorb_level < float(df["close"].iloc[-1]):
        plan.extra.append(f"低檔承接點 {fmt_px(it.absorb_level)} 為有效防守")
