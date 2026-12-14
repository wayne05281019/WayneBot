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
