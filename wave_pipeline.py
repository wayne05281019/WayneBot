"""七階段檢查流水線的結構路由（第 1～2 階段）：日K＋60分K 共用前處理 → 四層由嚴到寬判定。

第一層：完整艾略特波浪（推動／楔形／延長／失敗第五浪；修正浪型態補判；60分K 升級大第 2 浪）。
第二層：同類型「底部 A-B-C 反彈」逆向回溯統一歸類。
第三層：11 類經典技術型態。
第四層：純黃金比例箱型（引擎原有）。
日K與60分K矛盾一律以修正級別保守看待；不發明浪號、不產生買訊。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from elliott_wave_engine import (
    Pivot,
    WaveAnalysisResult,
    WaveLegReport,
    _compute_vol_zone,
    _rp,
    decompose_corrective_subwaves,
    fmt_px,
)
from ew_patterns import classify_correction, detect_diagonal, detect_extension, detect_truncation, is_bear_five
from wave_confirm_60m import (
    clean_60m,
    macd_divergence_note,
    promote_major_wave2,
    recent_structure,
    upgrade_failed_c_triangle,
    zigzag,
    zz60,
)

_BOX_MODES = ("FALLBACK_FIB_BOX", "FALLBACK_VPA", "CORRECTIVE_ABC")
_LAYER_NAME = {1: "完整艾略特波浪", 2: "A-B-C 修正／反彈", 3: "經典技術型態", 4: "純黃金比例箱型"}


def _md(df: pd.DataFrame) -> List[str]:
    return pd.to_datetime(df["date"]).dt.strftime("%m/%d").tolist()


def _daily_pivots(df: pd.DataFrame, i0: int, i1: int, pct: float) -> List[Tuple[int, float, str]]:
    rows = [{"h": float(df["high"].iloc[i]), "l": float(df["low"].iloc[i])} for i in range(i0, i1 + 1)]
    return [(i + i0, p, k) for i, p, k in zigzag(rows, pct)]


# ---------------------------------------------------------------- 第二層：底部 A-B-C


def _prior_pivots(df: pd.DataFrame, h0: int, low_i: int, pct: float) -> List[Tuple[int, float, str]]:
    pv = _daily_pivots(df, h0, low_i, pct)
    pv = [(h0, float(df["high"].iloc[h0]), "H")] + [p for p in pv if h0 < p[0] < low_i]
    pv.append((low_i, float(df["low"].iloc[low_i]), "L"))
    out: List[Tuple[int, float, str]] = []
    for p in pv:
        if out and out[-1][2] == p[2]:
            if (p[1] > out[-1][1]) if p[2] == "H" else (p[1] < out[-1][1]):
                out[-1] = p
            continue
        out.append(p)
    return out


def _describe_prior(pts: List[Tuple[int, float]]) -> Optional[str]:
    if len(pts) == 6 and is_bear_five(pts):
        extra = []
        if detect_truncation(pts, bull=False):
            extra.append("含失敗第五浪")
        if detect_diagonal(pts, bull=False, after_trend=True) is not None:
            extra.append("第5浪終結楔形")
        return "空頭五浪下殺完成" + (f"（{'、'.join(extra)}）" if extra else "")
    if len(pts) == 6 and pts[2][1] >= pts[4][1]:
        pts = [pts[0], pts[1], pts[2], pts[5]]
    if len(pts) == 4:
        a = pts[0][1] - pts[1][1]
        r = (pts[2][1] - pts[1][1]) / a if a > 0 else 0.0
        if 0.8 <= r <= 1.382:
            return f"3-3-5 平台型修正完成（B 回撤 A {r * 100:.1f}%）"
        info = classify_correction(pts, position="prior")
        return f"三波段 A-B-C 修正完成（{info.name}：{info.detail}）"
    info = classify_correction(pts, position="prior")
    if info.code in ("DOUBLE_ZIGZAG", "DOUBLE_THREE", "TRIPLE_ZIGZAG", "TRIPLE_THREE"):
        return f"{info.name}修正落底（{info.detail}）"
    return None


def _prior_structure(df: pd.DataFrame, h0: int, low_i: int) -> Tuple[str, List[Tuple[int, float, str]]]:
    """從落底低點往左逆向回溯：前段下殺屬空頭五浪／平台／鋸齒／複合修正哪一種（由細到粗取第一個標準結構）。"""
    first: List[Tuple[int, float, str]] = []
    for pct in (0.07, 0.10, 0.13, 0.16, 0.20):
        pv = _prior_pivots(df, h0, low_i, pct)
        first = first or pv
        if len(pv) < 4:
            continue
        txt = _describe_prior([(i, p) for i, p, _ in pv])
        if txt:
            return txt, pv
    return f"複合修正（{max(len(first) - 1, 1)} 段）落底", first


def build_bottom_abc(df: pd.DataFrame, stock_id: str = "", stock_name: str = "") -> Optional[WaveAnalysisResult]:
    """近端：前段修正落底 → 明顯 A 波反彈 → 守穩底部的 B 波回測中。不符回 None。"""
    n = len(df)
    if n < 60:
        return None
    hi = df["high"].astype(float).values
    lo = df["low"].astype(float).values
    close = float(df["close"].iloc[-1])
    md = _md(df)
    s0 = n - 35
    low_i = s0 + int(np.argmin(lo[s0: n - 2]))
    if low_i > n - 6:
        return None
    a_i = low_i + 1 + int(np.argmax(hi[low_i + 1:]))
    a_px, l_px = float(hi[a_i]), float(lo[low_i])
    if a_i - low_i < 3 or a_i > n - 3 or a_px < l_px * 1.10:
        return None
    b_i = a_i + 1 + int(np.argmin(lo[a_i + 1:]))
    b_px = float(lo[b_i])
    leg_a = a_px - l_px
    ret = (a_px - b_px) / leg_a
    from elliott_wave_engine import _b_volume_spring

    spring_kind = _b_volume_spring(df, low_i, a_i, b_i, l_px, b_px)
    if spring_kind == "fail" or close >= a_px:
        return None
    if spring_kind == "hold" and not (b_px > l_px and close > l_px and 0.5 <= ret <= 0.9):
        return None
    if spring_kind == "spring" and not (close > l_px and close < a_px):
        return None
    w0 = max(0, low_i - 80)
    h0 = w0 + int(np.argmax(hi[w0:low_i]))
    if low_i - h0 < 5 or (hi[h0] - l_px) / hi[h0] < 0.18:
        return None
    prior_txt, prior_pv = _prior_structure(df, h0, low_i)
    pv_l = Pivot(low_i, md[low_i], l_px, "L")
    pa = Pivot(a_i, md[a_i], a_px, "H")
    pb = Pivot(b_i, md[b_i], b_px, "L")
    names = _elliott_prior_names(len(prior_pv))
    if len(prior_pv) == 6 and "空頭五浪" not in prior_txt:
        prior_txt = "空頭五浪下殺完成"
    major = [
        (names[k], Pivot(i, md[i], p, kd))
        for k, (i, p, kd) in enumerate(prior_pv)
    ]
    if not prior_pv or prior_pv[-1][0] != low_i:
        major.append(("空(5)" if len(prior_pv) == 6 else "修C", pv_l))
    major += [("A", pa), ("B", pb)]
    fibs = {f"B回測 {r:.3f}": _rp(a_px - r * leg_a) for r in (0.382, 0.5, 0.618)}
    targets = {
        "A波前高": _rp(a_px),
        "C波_0.618x": _rp(b_px + 0.618 * leg_a),
        "C波_1.00x": _rp(b_px + 1.0 * leg_a),
    }
    b_subs, b_desc = decompose_corrective_subwaves(df, pa, pb, "b", bull_trend=True)
    leg = WaveLegReport(
        "B 波回測(現況)", pa, pb, b_subs, f"B 波回測 {ret * 100:.1f}%（{pb.date_str} 低 {fmt_px(b_px)}），觀察 C 波", b_desc
    )
    res = WaveAnalysisResult(
        mode="BOTTOM_ABC_BOUNCE",
        title_badge="前段修正落底・底部 A-B-C 反彈觀察",
        confidence_note="反彈觀察",
        anchor_start=pv_l,
        major_pivots=major,
        active_sub_pivots=b_subs,
        all_leg_reports=[leg],
        fib_levels=fibs,
        targets=targets,
        invalidation_price=l_px,
        vol_zone=_compute_vol_zone(df, 60),
        stage_lines=[],
        flip_lines=[],
        anchor_note=f"反彈起點 {pv_l.date_str} 低 {fmt_px(l_px)}＝反彈結構失效線｜A-B-預期C，非新多頭起點",
    )
    res.bottom_prior = (
        f"{md[h0]} 高 {fmt_px(float(hi[h0]))} → {pv_l.date_str} 低 {fmt_px(l_px)}"
        f"（-{(hi[h0] - l_px) / hi[h0] * 100:.1f}%），{prior_txt}"
    )
    return res


def _elliott_prior_names(n: int) -> List[str]:
    """前段轉折只用艾略特浪號。五波空頭是空(0)…空(5)，三波修正是修(0)／修A／修B／修C。"""
    if n == 6:
        return [f"空({i})" for i in range(6)]
    if n == 4:
        return ["修(0)", "修A", "修B", "修C"]
    return ["修(0)"] + [f"修{i}" for i in range(1, n)]


def _prior_wave_pivots(res: Any) -> List[Any]:
    return [
        p for k, p in (getattr(res, "major_pivots", None) or [])
        if str(k).startswith("空(") or str(k).startswith("(")
    ]


def _abc_pivots(res: Any) -> Tuple[Optional[Pivot], Optional[Pivot], Optional[Pivot]]:
    majors = list(getattr(res, "major_pivots", None) or [])
    keys = [str(k) for k, _ in majors]
    if "A" not in keys:
        return None, None, None
    ia = keys.index("A")
    floor = majors[ia - 1][1] if ia >= 1 else None
    pa = majors[ia][1]
    pb = majors[keys.index("B")][1] if "B" in keys else None
    return floor, pa, pb


def unify_bottom_abc(res: Any, df: pd.DataFrame) -> None:
    """所有底部 A-B-C（含引擎的空頭五浪完成）統一位階文字、預期 C 目標、b-b 提醒與升格條件。"""
    floor, pa, pb = _abc_pivots(res)
    if floor is None or pa is None:
        return
    leg_a = pa.price - floor.price
    prior = getattr(res, "bottom_prior", "")
    if not prior:
        majors = _prior_wave_pivots(res)
        five = [(p.idx, p.price) for p in majors]
        extra = []
        if len(five) == 6 and detect_truncation(five, bull=False):
            extra.append("含失敗第五浪")
        if len(five) == 6 and detect_diagonal(five, bull=False, after_trend=True) is not None:
            extra.append("第5浪終結楔形")
        if majors:
            prior = (
                f"{majors[0].date_str} 高 {fmt_px(majors[0].price)} → {floor.date_str} 低 {fmt_px(floor.price)}，"
                "空頭五浪下殺完成" + (f"（{'、'.join(extra)}）" if extra else "")
            )
    lines = [
        "現況：底部 A-B-C 反彈（B 波回測・觀察 C 波）" if pb is not None
        else "現況：底部 A-B-C 反彈（A 波完成、B 波尚未展開）"
    ]
    if prior:
        lines.append(f"前段落底：{prior}；{floor.date_str} 低 {fmt_px(floor.price)} 定錨為反彈結構失效線")
    lines.append(
        f"A 波：{floor.date_str} 低 {fmt_px(floor.price)} → {pa.date_str} 高 {fmt_px(pa.price)}"
        f"（+{fmt_px(leg_a)}，+{leg_a / floor.price * 100:.1f}%）"
    )
    if pb is not None:
        ret = (pa.price - pb.price) / leg_a if leg_a > 0 else 0.0
        b_line = f"B 波（進行中）：{pa.date_str} 高 {fmt_px(pa.price)} → {pb.date_str} 低 {fmt_px(pb.price)}（回撤 A 波 {ret * 100:.1f}%）"
        bb, bb_piv = _bb_stall(df, pa, pb)
        if bb:
            b_line += f"；{bb}"
        lines.append(b_line)
        _sync_b_micro(res, pb, bb_piv, "提防 b-c" in bb)
        c618, c100 = res.targets.get("C波_0.618x"), res.targets.get("C波_1.00x")
        if c618 and c100:
            lines.append(f"預期 C：0.618x {fmt_px(c618)}／1.00x {fmt_px(c100)}（自 B 低起算 A 波等幅）")
        lines.append(
            f"位階：前段修正已落底，現處 B 波回測消化期，只要守穩反彈結構失效線 {fmt_px(floor.price)}，"
            "結構仍屬反彈向上波段（觀察 C 波展開）"
        )
    else:
        abc_majors = _prior_wave_pivots(res)
        prior_high = abc_majors[0].price if abc_majors else 0.0
        if prior_high and pa.price > prior_high:
            lines.append(
                f"位階：A 高 {fmt_px(pa.price)} 已突破前段空頭起跌高 {fmt_px(prior_high)}，"
                f"不再當普通反彈；B 波尚未展開。守穩反彈結構失效線 {fmt_px(floor.price)}"
            )
        else:
            lines.append(f"位階：A 波反彈中、尚待 B 波回測；守穩反彈結構失效線 {fmt_px(floor.price)}")
    keep = [ln for ln in res.stage_lines if not ln.startswith(("現況：底部反彈", "A 波："))]
    res.stage_lines = lines + keep
    up = (
        f"升格條件：帶量站穩並突破 A 波前高 {fmt_px(pa.price)}、且 60分K 走出乾淨五小浪 → 才升格為新多頭推動浪 (1)-(2)-(3)"
    )
    flips = [ln for ln in res.flip_lines if not ln.startswith("升格條件")]
    if not any("C 波展開" in ln for ln in flips):
        flips.insert(0, f"B 守住回測位、帶量過 A 波高 {fmt_px(pa.price)} → C 波展開")
    if not any("反彈結構失效線" in ln for ln in flips):
        flips.append(f"跌破反彈結構失效線 {fmt_px(floor.price)} → 底部反彈結構取消")
    flips.insert(1, up)
    res.flip_lines = flips


def _bb_stall(df: pd.DataFrame, pa: Pivot, pb: Pivot) -> Tuple[str, Optional[Pivot]]:
    """A 頂到 B 低是 b-a／b-b／b-c。B 低之後尚未確認的反彈標反彈觀察，確認後才是 c-i。"""
    n = len(df)
    if pb.idx >= n - 1:
        return "B 低剛出現，反彈觀察未展開", None
    hi = df["high"].astype(float).values
    v = df["volume"].astype(float).values
    k = pb.idx + 1 + int(np.argmax(hi[pb.idx + 1:]))
    bb_hi = float(hi[k])
    bb_piv = Pivot(idx=k, date_str=_md(df)[k], price=bb_hi, kind="H")
    gate = pb.price + 0.618 * (pa.price - pb.price)
    v_bb = float(v[pb.idx + 1: k + 1].mean())
    v_ref = float(v[max(0, pb.idx - 5): pb.idx + 1].mean())
    if bb_hi < gate and v_ref > 0 and v_bb <= 0.8 * v_ref:
        return (
            f"反彈觀察 {fmt_px(bb_hi)} 量縮（{v_bb / v_ref:.2f} 倍）受阻 0.618 關卡 {fmt_px(gate)} → 提防 b-c 再探底",
            bb_piv,
        )
    return f"c-i 已啟動 {fmt_px(bb_hi)}（0.618 關卡 {fmt_px(gate)}）", bb_piv


def _sync_b_micro(res: Any, pb: Pivot, bb_piv: Optional[Pivot], stall: bool) -> None:
    """B 低是 b-c 端點。其後反彈未確認標反彈觀察，確認啟動才標 c-i。"""
    leg = next(
        (
            lr
            for lr in getattr(res, "all_leg_reports", None) or []
            if "現況" in str(lr.wave_name) and "B" in str(lr.wave_name)
        ),
        None,
    )
    if leg is None:
        return
    parts = [f"B 端點 {pb.date_str} 低 {fmt_px(pb.price)}（b-c）"]
    subs: List[Tuple[str, Pivot]] = [("b-c", pb)]
    if bb_piv is None:
        parts.append("反彈觀察未展開")
    elif stall:
        parts.append(f"反彈觀察 {bb_piv.date_str} 高 {fmt_px(bb_piv.price)}（量縮受阻）")
    else:
        parts.append(f"c-i {bb_piv.date_str} 高 {fmt_px(bb_piv.price)}")
        subs.append(("c-i", bb_piv))
    leg.structure_note = "B 波內部（同第 2 層口徑）：" + " → ".join(parts)
    leg.sub_waves = subs
    res.active_sub_pivots = list(subs)


# ---------------------------------------------------------------- 第一層補判


def _majors_pts(res: Any) -> List[Tuple[int, float]]:
    return [(p.idx, p.price) for p in _prior_wave_pivots(res)]


def impulse_notes(res: Any) -> None:
    mode = str(getattr(res, "mode", ""))
    if mode not in ("IMPULSE_BULL", "IMPULSE_BEAR"):
        return
    pts = _majors_pts(res)
    ext = detect_extension(pts)
    if ext:
        res.stage_lines.append(f"延長浪：{ext}")
    if len(pts) == 6 and detect_truncation(pts, bull=mode == "IMPULSE_BULL"):
        res.stage_lines.append(
            f"失敗第五浪（Truncation）：第 5 浪 {fmt_px(pts[5][1])} 未過第 3 浪極值 {fmt_px(pts[3][1])} 即反轉 → 收緊防守"
        )


def correction_note(res: Any, bars60: Sequence[Dict[str, Any]], df: pd.DataFrame) -> None:
    """現況修正腳（浪2／浪4／B／大2）內部結構拆解；日K子浪不足三段才改用 60分K 轉折。"""
    leg = None
    for lr in res.all_leg_reports or []:
        if "現況" in str(lr.wave_name):
            leg = lr
    if leg is None:
        return
    name = str(leg.wave_name)
    if "第 2" in name or "第2" in name:
        pos = "2"
    elif "第 4" in name or "第4" in name or "第 4 浪" in name:
        pos = "4"
    elif "B" in name:
        pos = "B"
    else:
        return
    pts = [(leg.start_piv.idx, leg.start_piv.price)] + [(p.idx, p.price) for _, p in leg.sub_waves]
    src = "日K"
    if len(pts) < 4 and bars60:
        md = pd.to_datetime(df["date"]).dt.strftime("%Y%m%d").tolist()
        day0 = md[leg.start_piv.idx]
        seg = [b for b in bars60 if b["t"][:8] >= day0]
        if len(seg) >= 8:
            rng = [(b["h"] - b["l"]) / max(b["c"], 1e-6) for b in seg]
            thresh = max(0.04, 2.2 * float(np.median(rng)))
            pv = zigzag(seg, thresh)
            if pv and len(pv) > 7:
                for _ in range(3):
                    thresh = min(thresh * 1.7, 0.12)
                    pv = zigzag(seg, thresh)
                    if len(pv) <= 7:
                        break
            if pv:
                first_kind = "H" if leg.start_piv.kind == "H" else "L"
                pv = [p for p in pv if p[0] > 0]
                p60 = [(0, leg.start_piv.price)] + [(i, p) for i, p, k in pv]
                if len(p60) >= 4 and (pv[0][2] != first_kind):
                    pts, src = p60, "60分K"
    info = classify_correction(pts, position=pos)
    w4s = getattr(res, "wave4_state", None)
    if w4s is not None and getattr(w4s, "state", "") in ("STATE_FLAT", "STATE_BROKEN", "DONE"):
        line = f"修正型態（{src}・浪{pos}）：{w4s.label}｜{w4s.note}"
    elif info.code == "COMBO":
        line = f"修正型態（{src}・浪{pos}）：箱型整理｜細碎轉折已合併，不拆成標準浪號"
    else:
        line = f"修正型態（{src}・浪{pos}）：{info.name}｜{info.detail}"
    res.stage_lines.append(line)
    if info.thrust_target and pos in ("4", "B"):
        res.targets["三角噴出目標"] = _rp(info.thrust_target)
    elif info.code.startswith("TRI") and info.in_progress and pos in ("4", "B") and len(pts) >= 4:
        width = abs(pts[1][1] - pts[0][1])
        c_end = pts[3][1]
        up = pts[1][1] < pts[0][1]
        est = c_end + width if up else c_end - width
        res.stage_lines.append(
            f"三角後噴出目標：E 浪結束點 {'+' if up else '−'} 最寬處 {fmt_px(width)}"
            f"（E 守在 C 浪 {fmt_px(c_end)} {'之上' if up else '之下'} → 目標{'至少' if up else '至多'} {fmt_px(est)}）"
        )


def _diagonal_result(df: pd.DataFrame) -> Optional[WaveAnalysisResult]:
    """日K被重疊鐵律打回箱型時，檢查是否為引導／終結楔形（豁免浪4與浪1重疊）。"""
    n = len(df)
    if n < 60:
        return None
    pv = _daily_pivots(df, n - 80 if n > 80 else 0, n - 1, 0.06)
    if len(pv) < 6:
        return None
    md = _md(df)
    for bull in (True, False):
        six = pv[-6:]
        start = "L" if bull else "H"
        if six[0][2] != start or six[-1][0] < n - 10:
            continue
        pts = [(i, p) for i, p, _ in six]
        i0 = six[0][0]
        before = float(df["close"].iloc[max(0, i0 - 40)])
        after_trend = (pts[0][1] / before - 1) >= 0.15 if bull else (before / pts[0][1] - 1) >= 0.15
        info = detect_diagonal(pts, bull=bull, after_trend=after_trend)
        if info is None:
            continue
        piv = [Pivot(i, md[i], p, k) for i, p, k in six]
        span = abs(pts[5][1] - pts[0][1])
        sgn = 1 if bull else -1
        fibs = {f"楔形回撤 {r:.3f}": _rp(pts[5][1] - sgn * r * span) for r in (0.382, 0.5, 0.618)}
        vol = df["volume"].astype(float).values
        v3 = float(vol[six[2][0]: six[3][0] + 1].mean())
        v5 = float(vol[six[4][0]: six[5][0] + 1].mean())
        shrink = v5 < v3
        stage = [f"{info.name}：{info.detail}"]
        if info.kind == "ENDING":
            stage.append(
                f"量能：浪5均量為浪3的 {v5 / max(v3, 1e-6):.2f} 倍" + ("（背離萎縮）" if shrink else "")
                + "｜趨勢竭盡、嚴防劇烈反轉回楔形起點"
            )
            targets = {"楔形起點": _rp(pts[0][1])}
            inv = pts[5][1]
            title = "終結楔形・趨勢竭盡警戒"
        else:
            targets = {"楔形頂" if bull else "楔形底": _rp(pts[5][1])}
            inv = pts[0][1]
            title = "引導楔形・第1浪完成觀察"
            stage.append("引導楔形後預期第 2 浪回撤 0.5～0.618，守穩楔形起點才續看第 3 浪")
        majors = [(f"({k})" if k else "(0)起點", p) for k, p in enumerate(piv)]
        return WaveAnalysisResult(
            mode="DIAGONAL",
            title_badge=title,
            confidence_note=info.kind,
            anchor_start=piv[0],
            major_pivots=majors,
            fib_levels=fibs,
            targets=targets,
            invalidation_price=inv,
            vol_zone=_compute_vol_zone(df, 60),
            stage_lines=stage,
            flip_lines=(
                [f"跌破楔形下軌、回落 {fmt_px(fibs['楔形回撤 0.618'])} → 反轉確認，往楔形起點 {fmt_px(pts[0][1])}"]
                if info.kind == "ENDING" and bull else
                [f"守住楔形起點 {fmt_px(pts[0][1])} → 第 2 浪回撤後續看第 3 浪", f"跌破楔形起點 {fmt_px(pts[0][1])} → 楔形失效"]
            ),
            anchor_note=f"楔形起點 {piv[0].date_str} {fmt_px(pts[0][1])}",
        )
    return None


# ---------------------------------------------------------------- 第三層：經典型態


def pattern_result(df: pd.DataFrame, cp: Any) -> WaveAnalysisResult:
    bull = cp.side == "bull"
    fibs: Dict[str, float] = {"頸線": _rp(cp.neck)}
    if abs(cp.defense[0] - cp.neck) > max(cp.neck, 1e-6) * 0.002:
        fibs[cp.defense[1]] = _rp(cp.defense[0])
    close = float(df["close"].iloc[-1])
    primary = float(cp.target)
    targets: Dict[str, float] = {}
    # 未確認三角的 1.618 延伸會落到頸線下方，不能當成多頭目標。跌破測幅另記在 alt_target，不進卡片。
    if (bull or cp.side == "both") and primary > close:
        targets["型態目標 1.0x"] = _rp(primary)
    elif cp.side == "bear" and primary < close:
        targets["型態目標 1.0x"] = _rp(primary)
    pts_txt = " → ".join(lab for _, _, lab in cp.points)
    if cp.confirmed:
        status = f"【{cp.name}】已確認（{'站穩' if bull else '收破'}頸線 {fmt_px(cp.neck)}）"
        tgt_line = f"{'看漲' if bull else '看跌'}目標 {fmt_px(cp.target)}（1.0x 等幅測距）"
        if bull:
            tgt_line += f"；頸線升級為移動防守 {fmt_px(cp.neck)}"
    else:
        status = f"潛在【{cp.name}】醞釀中（觀察頸線 {fmt_px(cp.neck)}）"
        if cp.side == "both":
            tgt_line = f"站穩上軌後看漲目標 {fmt_px(cp.target)}（等幅）"
        else:
            tgt_line = f"{'站穩' if bull else '收破'}頸線後{'看漲' if bull else '看跌'}目標 {fmt_px(cp.target)}（1.0x 等幅測距）"
    # 箱型、缺口這類型態沒有具名轉折點，不留空白欄。
    stage = [f"經典型態：{status}"] + ([f"型態轉折：{pts_txt}"] if pts_txt else []) + [f"目標：{tgt_line}"]
    stage += [f"注意：{t}" for t in cp.notes]
    flips: List[str] = []
    if cp.side in ("bull", "both"):
        flips.append(f"收盤帶量（>5日均量1.3倍）站穩頸線 {fmt_px(cp.neck)} → 型態確認，看 {fmt_px(cp.target)}")
        flips.append(f"跌破{cp.defense[1]} {fmt_px(cp.defense[0])} → 型態減分；破 {fmt_px(cp.invalidation)} 型態失效")
    else:
        head = cp.code.startswith(("HS_TOP", "DOUBLE_TOP", "TRIPLE_TOP", "M_TOP"))
        flips.append(f"收破頸線 {fmt_px(cp.neck)}（不需放量）→ {'頭部' if head else '型態'}成立，看 {fmt_px(cp.target)}")
        flips.append(f"反抽頸線 {fmt_px(cp.neck)} 不過 → 嚴格減碼或停損；站回 {fmt_px(cp.invalidation)} 型態失效")
    res = WaveAnalysisResult(
        mode="CHART_PATTERN",
        title_badge=f"{cp.name}{'確認' if cp.confirmed else '醞釀'}",
        confidence_note="經典型態",
        fib_levels=fibs,
        targets=targets,
        invalidation_price=_rp(cp.invalidation),
        vol_zone=_compute_vol_zone(df, 60),
        stage_lines=stage,
        flip_lines=flips,
        anchor_note=f"{cp.name}｜頸線 {fmt_px(cp.neck)}",
        defense_level=(_rp(cp.defense[0]), cp.defense[1]),
    )
    res.chart_pattern = cp
    from chart_patterns import point_kind

    subs = []
    for i, y, kind in list(getattr(cp, "context", None) or []):
        word = "前高" if str(kind) == "H" else "前低"
        subs.append((f"{word} {fmt_px(float(y))}", Pivot(int(i), "", float(y), str(kind))))
    for i, y, lab in list(getattr(cp, "points", None) or []):
        kind = point_kind(str(lab))
        subs.append((str(lab), Pivot(int(i), "", float(y), kind)))
    res.active_sub_pivots = subs
    neck = float(cp.neck)
    if bull:
        res.midway_subwave_plan = f"突破頸線 {fmt_px(neck)} 後，中途預判 a-b-c 回測頸線或 3-3-5 橫盤再攻，終點 {fmt_px(cp.target)}"
    else:
        res.midway_subwave_plan = f"跌破頸線 {fmt_px(neck)} 後，中途預判 a-b-c／W-X-Y 弱勢反彈，不過頸線才進空頭浪3，終點 {fmt_px(cp.target)}"
    return res


def _w4_triangle_upgrade(res: Any, df: pd.DataFrame, bars: Sequence[Dict[str, Any]], zz: Sequence[Dict[str, Any]]) -> None:
    """失敗C → 60分K 收斂三角 4-a～4-e：寫回第4浪狀態、現況腿子浪與狀態行（主浪 (0)～(3) 不動）。"""
    p3 = next((float(p.price) for lab, p in res.major_pivots if str(lab).startswith("(3)")), None)
    if p3 is None or not bars:
        return
    up = upgrade_failed_c_triangle(getattr(res, "wave4_state", None), df, bars, zz, p3)
    if up is None:
        return
    res.wave4_state = up
    res.active_sub_pivots = list(up.subs)
    for leg in getattr(res, "all_leg_reports", None) or []:
        if "現況" in str(leg.wave_name) and "4" in str(leg.wave_name):
            leg.sub_waves = list(up.subs)
            leg.structure_note = f"{up.label}：{up.note}"
    res.stage_lines = [
        f"第4浪狀態：{up.label}｜{up.note}" if ln.startswith("第4浪狀態：") else ln for ln in res.stage_lines
    ]


# ---------------------------------------------------------------- 主控


def route_layers(
    res: Any,
    df: pd.DataFrame,
    bars60: Optional[Sequence[Dict[str, Any]]],
    stock_id: str = "",
    stock_name: str = "",
    disposition: Any = None,
) -> Any:
    bars = clean_60m(bars60) if bars60 else []
    if res.mode in _BOX_MODES and bars:
        promoted = promote_major_wave2(res, df, bars, fmt_px)
        if promoted is not None:
            res = promoted
    if res.mode in _BOX_MODES:
        diag = _diagonal_result(df)
        if diag is not None:
            res = diag
    layer = 1
    if res.mode in _BOX_MODES:
        bottom = build_bottom_abc(df, stock_id, stock_name)
        if bottom is not None:
            res = bottom
    if res.mode == "BOTTOM_ABC_BOUNCE":
        unify_bottom_abc(res, df)
        layer = 2
    elif res.mode == "CORRECTIVE_ABC":
        layer = 2
    elif res.mode in ("FALLBACK_FIB_BOX", "FALLBACK_VPA"):
        from chart_patterns import detect_chart_pattern

        from elliott_wave_engine import _disp_live

        cp = detect_chart_pattern(df, vol_reliable=not _disp_live(disposition))
        if cp is not None and "W底" in str(getattr(cp, "name", "")) and len(df) >= 2:
            prev = float(df["close"].iloc[-2])
            last = float(df["close"].iloc[-1])
            lo = float(df["low"].iloc[-1])
            if prev and (last - prev) / prev <= -0.095 and last <= lo * 1.004:
                cp = None
        if cp is not None:
            res = pattern_result(df, cp)
            layer = 3
        else:
            layer = 4
    if layer == 1:
        impulse_notes(res)
        correction_note(res, bars, df)
    res.bars60 = bars
    res.layer = layer
    zz = zz60(bars)
    res.zz60 = zz
    kind, line, used = recent_structure(bars, fmt_px, zz)
    res.zz60_used = used
    if res.mode == "IMPULSE_BULL":
        _w4_triangle_upgrade(res, df, bars, zz)
        p3 = next((float(p.price) for lab, p in res.major_pivots if str(lab).startswith("(3)")), None)
        top = "第5浪" in str(res.title_badge) or (p3 is not None and float(df["close"].iloc[-1]) > p3)
        div = macd_divergence_note(bars, zz, top, fmt_px)
        if div:
            res.stage_lines.append(div)
    if line:
        res.stage_lines.append(line)
    elif not bars:
        res.stage_lines.append("60分K確認：資料暫缺（不以日K充數，僅日K單段判讀）")
    res.mtf_60_dir = {"上升": "up", "下降": "down"}.get(kind, "flat" if kind else "")
    daily_bear = res.mode == "IMPULSE_BEAR"
    if kind == "下降" and not daily_bear:
        res.conf60_conflict = True
        res.conf60_conflict_bull = True
        res.stage_lines.append("日K與60分K矛盾（日K偏多、60分K高低點轉弱）→ 以修正級別保守看待")
    elif kind == "上升" and daily_bear:
        res.conf60_conflict = True
        res.conf60_conflict_bear = True
        res.stage_lines.append("日K與60分K矛盾（日K偏空、60分K轉強）→ 以修正級別保守看待")
    res.stage_lines.insert(0, f"結構路由：第{layer}層・{_LAYER_NAME[layer]}")
    return res
