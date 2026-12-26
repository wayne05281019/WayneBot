"""日K＋60分K兩段式確認。

第一段（日K）：大級別與重疊鐵律已在 `elliott_wave_engine._analyze_core` 判完。
第二段（60分K）：近 36～60 根看細微轉折；日K箱型但 60分K 證實「大一級第 1 浪五波走完、
現處第 2 浪修正」才升級浪級。兩段矛盾一律取較保守（修正級別），不硬套浪號。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

RECENT_MAX = 60
RECENT_MIN = 36
# 台股日盤 60 分 K 只留整點時段。1033 這類零量快照不是一根 K。
_SESSION_CLOCK = {"0900", "1000", "1100", "1200", "1300"}


def clean_60m(bars: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """13:30 收盤撮合柱併入當日最後一根；非整點、零量空棒丟掉。"""
    out: List[Dict[str, Any]] = []
    for b in bars:
        t = str(b.get("t") or "")
        try:
            row = {
                "t": t,
                "o": round(float(b["o"]), 2),
                "h": round(float(b["h"]), 2),
                "l": round(float(b["l"]), 2),
                "c": round(float(b["c"]), 2),
                "v": float(b.get("v") or 0.0),
            }
        except (TypeError, ValueError, KeyError):
            continue
        clock = t[8:12] if len(t) >= 12 else ""
        if t.endswith("1330") and out and out[-1]["t"][:8] == t[:8]:
            prev = out[-1]
            prev["h"] = max(prev["h"], row["h"])
            prev["l"] = min(prev["l"], row["l"])
            prev["c"] = row["c"]
            prev["v"] += row["v"]
            continue
        if clock and clock not in _SESSION_CLOCK:
            continue
        if row["v"] <= 0 and row["h"] == row["l"] == row["o"] == row["c"] and out and out[-1]["t"][:8] == t[:8]:
            continue
        out.append(row)
    return out


def _alternate(swings: List[Tuple[int, float, str]], pct: float) -> List[Dict[str, Any]]:
    kept: List[Dict[str, Any]] = []
    for idx, price, kind in swings:
        if kept and kept[-1]["kind"] == kind:
            better = (kind == "H" and price >= kept[-1]["price"]) or (kind == "L" and price <= kept[-1]["price"])
            if better:
                kept[-1] = {"i": idx, "price": float(price), "kind": kind}
            continue
        if kept and abs(float(price) - kept[-1]["price"]) / max(abs(kept[-1]["price"]), 1.0) < pct:
            continue
        kept.append({"i": idx, "price": float(price), "kind": kind})
    return kept


def core_swings(bars: Sequence[Dict[str, Any]], pct: float = 0.045) -> List[Dict[str, Any]]:
    """60 分 K 細微波：先洗掉雜訊，從窗內最高的那個高點起算，之後嚴格高低交替。"""
    clean = clean_60m(bars)
    zz = zigzag(clean, pct)
    if len(zz) < 2:
        return []
    highs = [i for i, item in enumerate(zz) if item[2] == "H"]
    start = max(highs, key=lambda i: zz[i][1]) if highs else 0
    tail = zz[start:]
    kept: List[Dict[str, Any]] = []
    for pct_try in (pct, 0.06, 0.08, 0.10, 0.14):
        kept = _alternate(tail, pct_try)
        if len(kept) <= 8:
            break
    while len(kept) > 8:
        moves = [
            abs(kept[i]["price"] - kept[i - 1]["price"])
            for i in range(1, len(kept))
        ]
        drop = 1 + moves.index(min(moves))
        del kept[drop]
        kept = _alternate([(item["i"], item["price"], item["kind"]) for item in kept], 0.0)
    names = "abcdefg"
    try:
        from elliott_wave_engine import fmt_px
    except Exception:
        fmt_px = lambda v: f"{float(v):.1f}"
    out: List[Dict[str, Any]] = []
    for n, item in enumerate(kept[:8]):
        i = int(item["i"])
        px_str = fmt_px(item["price"])
        label = f"起點 {px_str}" if n == 0 else f"{names[n - 1]} {px_str}"
        out.append({
            "i": i,
            "t": str(clean[i].get("t") or ""),
            "price": float(item["price"]),
            "kind": str(item["kind"]),
            "label": label,
        })
    return out


def zigzag(bars: Sequence[Dict[str, Any]], pct: float) -> List[Tuple[int, float, str]]:
    """高低點轉折：反向超過 pct 才確認；最後一段的極值以暫定點收尾。"""
    n = len(bars)
    if n < 2:
        return []
    h = [float(b["h"]) for b in bars]
    lo = [float(b["l"]) for b in bars]
    piv: List[Tuple[int, float, str]] = []
    trend, ext, hi_i, lo_i = 0, 0, 0, 0
    for i in range(1, n):
        if trend == 0:
            if h[i] > h[hi_i]:
                hi_i = i
            if lo[i] < lo[lo_i]:
                lo_i = i
            if lo_i < hi_i and h[hi_i] >= lo[lo_i] * (1 + pct):
                piv.append((lo_i, lo[lo_i], "L"))
                trend, ext = 1, hi_i
            elif hi_i < lo_i and lo[lo_i] <= h[hi_i] * (1 - pct):
                piv.append((hi_i, h[hi_i], "H"))
                trend, ext = -1, lo_i
        elif trend == 1:
            if h[i] >= h[ext]:
                ext = i
            elif lo[i] <= h[ext] * (1 - pct):
                piv.append((ext, h[ext], "H"))
                trend, ext = -1, i
        else:
            if lo[i] <= lo[ext]:
                ext = i
            elif h[i] >= lo[ext] * (1 + pct):
                piv.append((ext, lo[ext], "L"))
                trend, ext = 1, i
    if trend == 1:
        piv.append((ext, h[ext], "H"))
    elif trend == -1:
        piv.append((ext, lo[ext], "L"))
    return piv


def zz60(bars60: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """近 36～60 根 60分K 唯一一組 ZigZag 轉折；文字「60分K確認」與放大鏡標註共用這一組。

    k＝在近窗（最後 ≤60 根）內的位置；不足 36 根回空陣列。
    """
    seg = list(bars60)[-RECENT_MAX:]
    if len(seg) < RECENT_MIN:
        return []
    rng = [(float(b["h"]) - float(b["l"])) / max(float(b["c"]), 1e-6) for b in seg]
    pct = float(max(0.015, 1.5 * float(np.median(rng))))
    out = [
        {"k": i, "t": str(seg[i]["t"]), "price": float(p), "kind": kd}
        for i, p, kd in zigzag(seg, pct)
    ]
    # 寬幅那根同時有低點與更高的高點時，下一根較小高點不能蓋掉它（7717 的 717 不能寫成 710）。
    for i, p in enumerate(out):
        k = int(p["k"])
        prev_k = int(out[i - 1]["k"]) if i else -1
        if p["kind"] == "H":
            start = prev_k if prev_k >= 0 else k
            window = seg[start: k + 1]
            if not window:
                continue
            best = max(window, key=lambda b: float(b["h"]))
            if float(best["h"]) > float(p["price"]):
                p["price"] = float(best["h"])
        else:
            start = prev_k + 1 if prev_k >= 0 else k
            window = seg[start: k + 1]
            if not window:
                continue
            best = min(window, key=lambda b: float(b["l"]))
            if float(best["l"]) < float(p["price"]):
                p["price"] = float(best["l"])
    return out


_CMP_WORD = {1: "墊高", 0: "持平", -1: "降低"}


def _cmp_px(a: float, b: float) -> int:
    """b 相對 a：差在一個升降單位以內算持平（0），否則 1 墊高／-1 降低。"""
    from intraday_dual_track import tick_size

    d = float(b) - float(a)
    if abs(d) <= tick_size(max(float(a), float(b))) + 1e-9:
        return 0
    return 1 if d > 0 else -1


def snap_to_daily(bars: Sequence[Dict[str, Any]], df: pd.DataFrame, tol: float = 0.025) -> List[Dict[str, Any]]:
    """同一日分 K 極值貼齊官方日高／日低（差距在 tol 以內才貼，不發明價）。"""
    rows = [dict(b) for b in bars]
    if not rows or df is None or len(df) == 0 or "date" not in df.columns:
        return rows
    ymd = pd.to_datetime(df["date"]).dt.strftime("%Y%m%d").tolist()
    hi = {d: float(h) for d, h in zip(ymd, df["high"].astype(float))}
    lo = {d: float(v) for d, v in zip(ymd, df["low"].astype(float))}
    by: Dict[str, List[Dict[str, Any]]] = {}
    kept: List[Dict[str, Any]] = []
    for b in rows:
        day = str(b.get("t") or "")[:8]
        if day not in hi and day not in lo:
            continue
        kept.append(b)
        by.setdefault(day, []).append(b)
    for day, group in by.items():
        dh, dl = hi.get(day), lo.get(day)
        for b in group:
            if dh and float(b["h"]) > dh:
                b["h"] = round(dh, 2)
            elif dh and 0 < dh - float(b["h"]) <= max(dh, 1.0) * tol:
                b["h"] = round(dh, 2)
            if dl and float(b["l"]) < dl:
                b["l"] = round(dl, 2)
            elif dl and 0 < float(b["l"]) - dl <= max(dl, 1.0) * tol:
                b["l"] = round(dl, 2)
            if float(b["h"]) < float(b["l"]):
                b["h"] = b["l"]
        if dh:
            top = max(group, key=lambda b: float(b["h"]))
            gap = dh - float(top["h"])
            if 0 < gap <= max(dh, 1.0) * tol:
                top["h"] = round(dh, 2)
        if dl:
            bot = min(group, key=lambda b: float(b["l"]))
            gap = float(bot["l"]) - dl
            if 0 < gap <= max(dl, 1.0) * tol:
                bot["l"] = round(dl, 2)
    return kept


def recent_structure(
    bars60: Sequence[Dict[str, Any]], fmt, zz: Optional[List[Dict[str, Any]]] = None
) -> Tuple[str, str, List[Dict[str, Any]]]:
    """回 (上升/下降/整理, 說明行, 說明行用到的轉折)。不足 36 根回 ("", "", [])。"""
    seg = list(bars60)[-RECENT_MAX:]
    if len(seg) < RECENT_MIN:
        return "", "", []
    pv = zz if zz is not None else zz60(seg)
    hs = [p for p in pv if p["kind"] == "H"][-2:]
    ls = [p for p in pv if p["kind"] == "L"][-2:]
    if len(hs) < 2 or len(ls) < 2:
        return "整理", f"60分K確認（近 {len(seg)} 根）：轉折不足兩高兩低 → 區間整理，不判細浪", []
    h, lo = _cmp_px(hs[0]["price"], hs[1]["price"]), _cmp_px(ls[0]["price"], ls[1]["price"])
    if h > 0 and lo > 0:
        kind, tail = "上升", "短線高低點同步墊高"
    elif h < 0 and lo < 0:
        kind, tail = "下降", "短線高低點同步降低（修正級別）"
    elif h >= 0 and lo >= 0 and (h or lo):
        kind, tail = "上升", "上升（偏多整理）"
    elif h <= 0 and lo <= 0 and (h or lo):
        kind, tail = "下降", "下降（偏空整理）"
    elif h == 0 and lo == 0:
        kind, tail = "整理", "高低點持平 → 區間整理"
    else:
        kind, tail = "整理", "高低點一升一降 → 區間整理"
    def _md(p: Dict[str, Any]) -> str:
        t = str(p.get("t") or "")
        return f"{t[4:6]}/{t[6:8]} " if len(t) >= 8 else ""

    line = (
        f"60分K確認（近 {len(seg)} 根）：高點 {_md(hs[0])}{fmt(hs[0]['price'])}→{_md(hs[1])}{fmt(hs[1]['price'])}"
        f"{_CMP_WORD[h]}、低點 {_md(ls[0])}{fmt(ls[0]['price'])}→{_md(ls[1])}{fmt(ls[1]['price'])}{_CMP_WORD[lo]} → {tail}"
    )
    return kind, line, sorted(hs + ls, key=lambda p: p["k"])


def find_five_up(seg: Sequence[Dict[str, Any]]) -> Optional[List[Tuple[int, float]]]:
    """60分K 段內（起點＝段內最低、終點＝段內最高）找五波推動：(2)>起點、(4)>(1)、(3)非最短。"""
    if len(seg) < 8:
        return None
    h = [float(b["h"]) for b in seg]
    lo = [float(b["l"]) for b in seg]
    i0 = int(np.argmin(lo))
    i5 = int(np.argmax(h))
    if i5 <= i0 + 3:
        return None
    pv = zigzag(seg[i0 : i5 + 1], 0.012)
    hs = [(i + i0, p) for i, p, k in pv if k == "H" and 0 < i < i5 - i0]
    ls = [(i + i0, p) for i, p, k in pv if k == "L" and 0 < i < i5 - i0]
    best, best_score = None, -1.0
    p0, p5 = lo[i0], h[i5]
    for a1, v1 in hs:
        for a2, v2 in ls:
            if a2 <= a1 or v2 <= p0 or v2 >= v1:
                continue
            for a3, v3 in hs:
                if a3 <= a2 or v3 <= v1 or v3 >= p5:
                    continue
                for a4, v4 in ls:
                    if a4 <= a3 or a4 >= i5 or v4 <= v1 or v4 >= v3:
                        continue
                    w1, w3, w5 = v1 - p0, v3 - v2, p5 - v4
                    if w3 < min(w1, w5):
                        continue
                    score = min(v1 - v2, v3 - v4)
                    if score > best_score:
                        best_score = score
                        best = [(i0, p0), (a1, v1), (a2, v2), (a3, v3), (a4, v4), (i5, p5)]
    return best


def _day_index(df: pd.DataFrame) -> Dict[str, int]:
    ymd = pd.to_datetime(df["date"]).dt.strftime("%Y%m%d").tolist()
    return {d: i for i, d in enumerate(ymd)}


def promote_major_wave2(
    res: Any, df: pd.DataFrame, bars60: Sequence[Dict[str, Any]], fmt
) -> Optional[Any]:
    """日K箱型＋60分K證實大一級第 1 浪五波走完 → 改判大第 2 浪修正（洗盤／換手觀察期）。"""
    from elliott_wave_engine import Pivot, WaveAnalysisResult, WaveLegReport, _compute_vol_zone, _rp

    if str(getattr(res, "mode", "")) not in ("FALLBACK_FIB_BOX", "FALLBACK_VPA") or len(df) < 40:
        return None
    n = len(df)
    dates = pd.to_datetime(df["date"])
    md = dates.dt.strftime("%m/%d").tolist()
    ymd = dates.dt.strftime("%Y%m%d").tolist()
    hi = df["high"].astype(float).values
    lo = df["low"].astype(float).values
    close = float(df["close"].iloc[-1])
    look = 25
    h_idx = n - look + int(np.argmax(hi[-look:]))
    if h_idx > n - 3:
        return None
    daily = [{"h": hi[i], "l": lo[i]} for i in range(n - 40, n)]
    dpiv = [(i + n - 40, p, k) for i, p, k in zigzag(daily, 0.08)]
    if not any(k == "H" and abs(p - float(hi[h_idx])) < 1e-9 for _, p, k in dpiv):
        return None
    base0 = max(0, h_idx - 12)
    l_idx = base0 + int(np.argmin(lo[base0:h_idx]))
    l_px = float(lo[l_idx])
    h_px = float(hi[h_idx])
    p_idx = h_idx + 1 + int(np.argmin(lo[h_idx + 1 :]))
    p_px = float(lo[p_idx])
    span = h_px - l_px
    if span / l_px < 0.25 or p_px <= l_px or close <= p_px:
        return None
    ret = (h_px - p_px) / span
    if not 0.236 <= ret <= 0.786:
        return None
    bars = clean_60m(bars60)
    seg = [b for b in bars if ymd[l_idx] <= b["t"][:8] <= ymd[h_idx]]
    five = find_five_up(seg)
    if five is None:
        return None
    # 第一段重疊鐵律：前一組 L0→H0 若當 (1)，回檔低已跌破 H0 → 不成 (3)-(4)，改以本段低點為大一級起點
    overlap_line = ""
    prev_h = [(i, p) for i, p, k in dpiv if k == "H" and i < l_idx and p > l_px]
    if prev_h:
        h0_i, h0 = prev_h[-1]
        b0 = max(0, h0_i - 15)
        l0_i = b0 + int(np.argmin(lo[b0:h0_i])) if h0_i > b0 else h0_i
        l0 = float(lo[l0_i])
        if l0 < l_px and l_px < h0:
            if p_px >= h0:
                return None
            overlap_line = (
                f"第一段（日K）重疊檢查：若以 {md[l0_i]} 低 {fmt(l0)} → {md[h0_i]} 高 {fmt(h0)} 為 (1)、"
                f"{md[l_idx]} 低 {fmt(l_px)} 為 (2)，回檔低 {fmt(p_px)} 已跌破 (1) 高 {fmt(h0)}"
                f"（浪4不得與浪1重疊）→ 不成 (3)-(4)；改以 {md[l_idx]} 低 {fmt(l_px)} 為大一級起點"
            )
    p_bar = next((k for k, b in enumerate(bars) if b["t"][:8] == ymd[p_idx] and float(b["l"]) <= p_px), None)
    turn = None
    if p_bar is not None and p_bar + 1 < len(bars):
        turn = max(float(b["h"]) for b in bars[p_bar + 1 :])
    if turn is not None and (turn >= h_px or turn <= close):
        turn = None
    # 大第 2 浪 a-b-c：60分K 段內取最大反彈 a→b（a 高於 c、b 低於大(1)頂）
    subs: List[Tuple[str, Any]] = []
    day_idx = {d: i for i, d in enumerate(ymd)}
    h_bar = next((k for k, b in enumerate(bars) if b["t"][:8] == ymd[h_idx] and float(b["h"]) >= h_px), None)
    if h_bar is not None and p_bar is not None and p_bar - h_bar >= 3:
        mid = sorted(bars[h_bar + 1 : p_bar], key=lambda b: str(b.get("t") or ""))
        best_ab, best_up = None, 0.0
        run_lo = None
        for k, bb in enumerate(mid):
            if run_lo is None or float(bb["l"]) < float(mid[run_lo]["l"]):
                run_lo = k
            up = float(bb["h"]) - float(mid[run_lo]["l"])
            if (
                k > run_lo and up > best_up
                and str(mid[run_lo].get("t") or "") < str(bb.get("t") or "")
                and float(mid[run_lo]["l"]) > p_px and float(bb["h"]) < h_px
            ):
                best_ab, best_up = (run_lo, k), up
        if best_ab is not None:
            ba, bb_ = mid[best_ab[0]], mid[best_ab[1]]
            ia, ib = day_idx.get(ba["t"][:8]), day_idx.get(bb_["t"][:8])
            if ia is not None and ib is not None:
                subs = [
                    ("2-a", Pivot(ia, md[ia], float(ba["l"]), "L")),
                    ("2-b", Pivot(ib, md[ib], float(bb_["h"]), "H")),
                ]
    pv_l = Pivot(l_idx, md[l_idx], l_px, "L")
    pv_h = Pivot(h_idx, md[h_idx], h_px, "H")
    pv_p = Pivot(p_idx, md[p_idx], p_px, "L")
    if subs:
        subs.append(("2-c", pv_p))
    seg_t = [seg[k]["t"] for k, _ in five]
    five_txt = (
        f"{seg_t[0][4:6]}/{seg_t[0][6:8]} 低 {fmt(five[0][1])} → (1) {fmt(five[1][1])} → (2) {fmt(five[2][1])} → "
        f"(3) {fmt(five[3][1])} → (4) {fmt(five[4][1])} → (5) {fmt(five[5][1])}"
    )
    abc_txt = (
        f"{fmt(h_px)} → a {fmt(subs[0][1].price)} → b {fmt(subs[1][1].price)} → c {fmt(p_px)}"
        if subs else f"{fmt(h_px)} → {fmt(p_px)}"
    )
    fibs = {
        "大(2)回測 0.382": _rp(h_px - 0.382 * span),
        "大(2)回測 0.500": _rp(h_px - 0.500 * span),
        "大(2)低點防守": _rp(p_px),
        "大(2)回測 0.618": _rp(h_px - 0.618 * span),
    }
    targets: Dict[str, float] = {}
    if turn is not None:
        targets["轉強確認"] = _rp(turn)
    targets["大(1)頂"] = _rp(h_px)
    stage = [
        f"日K＋60分K兩段式確認：大一級第 1 浪 {md[l_idx]} 低 {fmt(l_px)} → {md[h_idx]} 高 {fmt(h_px)} 已走完；現處大第 2 浪修正",
    ]
    if overlap_line:
        stage.append(overlap_line)
    stage.append(
        f"第二段（60分K）：{five_txt}；(4) {fmt(five[4][1])} 未跌破 (1) {fmt(five[1][1])}、(3) 非最短 → 內部五波走完"
    )
    stage.append(
        f"大第 2 浪：{abc_txt}（回撤大(1) {ret * 100:.1f}%）"
        + (f"；60分K反彈高 {fmt(turn)}" if turn is not None else "")
    )
    flips = []
    if turn is not None:
        flips.append(f"帶量站上 60分K反彈高 {fmt(turn)} → 大第 2 浪結束訊號、醞釀大第 3 浪")
    flips += [
        f"收破大(2)低點 {fmt(p_px)} → 第 2 浪延伸，下看失效線 {fmt(l_px)}",
        f"跌破大一級起點 {fmt(l_px)} → 大浪結構失效",
    ]
    leg = WaveLegReport(
        "大第 2 浪修正(現況)", pv_h, pv_p, subs, f"回撤大(1) {ret * 100:.1f}%", abc_txt
    )
    return WaveAnalysisResult(
        mode="MAJOR_WAVE2_PULLBACK",
        title_badge="大一級(1)走完・大(2)修正觀察",
        confidence_note="日K＋60分K兩段式確認",
        anchor_start=pv_l,
        major_pivots=[("(0)起漲", pv_l), ("(1)大一級", pv_h), ("(2)修正中", pv_p)],
        all_leg_reports=[leg],
        fib_levels=fibs,
        targets=targets,
        invalidation_price=l_px,
        vol_zone=_compute_vol_zone(df, 60),
        stage_lines=stage,
        flip_lines=flips,
        anchor_note=f"大一級起點 {md[l_idx]} 低 {fmt(l_px)}｜60分K五波走完 → 大(2)修正",
        defense_level=(_rp(p_px), "大(2)低點"),
    )


def _day_extreme_t(bars: Sequence[Dict[str, Any]], day: str, want_hi: bool) -> Optional[str]:
    cand = [b for b in bars if str(b["t"])[:8] == day]
    if not cand:
        return None
    b = max(cand, key=lambda x: float(x["h"])) if want_hi else min(cand, key=lambda x: float(x["l"]))
    return str(b["t"])


def upgrade_failed_c_triangle(
    w4: Any, df: pd.DataFrame, bars: Sequence[Dict[str, Any]], zz: Sequence[Dict[str, Any]], p3_price: float
) -> Optional[Any]:
    """失敗C（4-c 高於 4-a）之後，60分K 再走出 4-d（低於 4-b 高）、4-e（高於 4-a 低），
    且 4-c 之後收盤不過 (3)、不破 4-a → 升級為收斂三角 4-a～4-e，回新的 Wave4State；不成立回 None。"""
    from elliott_wave_engine import Pivot, Wave4State, fmt_px

    if w4 is None or getattr(w4, "label", "") != "失敗C":
        return None
    subs = dict(getattr(w4, "subs", None) or [])
    pa, pb, pc = subs.get("4-a"), subs.get("4-b"), subs.get("4-c")
    if pa is None or pb is None or pc is None or pc.price <= pa.price:
        return None
    ymd = [pd.to_datetime(d).strftime("%Y%m%d") for d in df["date"]]
    t_a, t_b, t_c = (
        _day_extreme_t(bars, ymd[p.idx], hi) for p, hi in ((pa, False), (pb, True), (pc, False))
    )
    if t_c is None or t_b is None:
        return None
    after = [z for z in zz if str(z["t"]) > t_c]
    hs = [z for z in after if z["kind"] == "H"]
    if not hs:
        return None
    zd = hs[0]
    ls = [z for z in after if z["kind"] == "L" and str(z["t"]) > str(zd["t"])]
    if not ls:
        return None
    ze = ls[0]
    if not (float(zd["price"]) < pb.price and float(ze["price"]) > pa.price):
        return None
    closes = [float(b["c"]) for b in bars if str(b["t"]) > t_c]
    if not closes or max(closes) > p3_price or min(closes) < pa.price:
        return None
    idx_of = {d: i for i, d in enumerate(ymd)}
    pd_ = Pivot(idx_of.get(str(zd["t"])[:8], pc.idx), f"{str(zd['t'])[4:6]}/{str(zd['t'])[6:8]}", float(zd["price"]), "H")
    pe = Pivot(idx_of.get(str(ze["t"])[:8], pc.idx), f"{str(ze['t'])[4:6]}/{str(ze['t'])[6:8]}", float(ze["price"]), "L")
    return Wave4State(
        "STATE_C_TRIANGLE",
        "收斂三角",
        f"失敗C 後 60分K 4-d {fmt_px(pd_.price)} 低於 4-b {fmt_px(pb.price)}、4-e {fmt_px(pe.price)} 高於 4-a {fmt_px(pa.price)}"
        "：升級收斂三角 4-a～4-e，等帶量突破上緣",
        confirm_price=getattr(w4, "confirm_price", None),
        subs=[("4-a", pa), ("4-b", pb), ("4-c", pc), ("4-d", pd_), ("4-e", pe)],
        upper60=((t_b, float(pb.price)), (str(zd["t"]), float(zd["price"]))),
        lower60=((t_c, float(pc.price)), (str(ze["t"]), float(ze["price"]))),
    )


def macd_hist(closes: Sequence[float]) -> List[float]:
    s = pd.Series([float(c) for c in closes])
    dif = s.ewm(span=12, adjust=False).mean() - s.ewm(span=26, adjust=False).mean()
    return (dif - dif.ewm(span=9, adjust=False).mean()).tolist()


def macd_divergence_note(bars: Sequence[Dict[str, Any]], zz: Sequence[Dict[str, Any]], top: bool, fmt) -> str:
    """60分K MACD 柱狀體背離（純輔助）：top＝第5浪創高看頂背離；否則第4浪測底看底背離。"""
    if len(bars) < 35:
        return ""
    hist = macd_hist([b["c"] for b in bars])
    t_idx = {str(b["t"]): i for i, b in enumerate(bars)}
    kind = "H" if top else "L"
    pv = [z for z in zz if z["kind"] == kind and str(z["t"]) in t_idx][-2:]
    if len(pv) < 2:
        return ""
    (p0, h0), (p1, h1) = ((float(z["price"]), hist[t_idx[str(z["t"])]]) for z in pv)
    if top and p1 > p0 and 0 < h1 < h0:
        return (
            f"60分K MACD 頂背離（輔助）：高點 {fmt(p0)}→{fmt(p1)} 墊高、紅柱縮小 → 第5浪動能鈍化，只當輔助、非賣訊"
        )
    if not top and p1 < p0 and h0 < h1 < 0:
        return (
            f"60分K MACD 底背離（輔助）：低點 {fmt(p0)}→{fmt(p1)} 降低、綠柱縮小 → 第4浪下殺動能減弱，只當輔助、非買訊"
        )
    return ""
