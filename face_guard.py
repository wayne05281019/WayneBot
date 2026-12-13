"""圖、診斷、說明共用的一口徑。

第 2／3／4 層與大浪(II) 不沿用第 1 層第 4 浪狀態。
多頭／反彈：失效線 <= 移動防守 <= 主劇本守穩價 < 現價。
劇本乙區間必須 min < max，劇本丙突破價必須高於現價。
"""
from __future__ import annotations

from typing import Any, List, Optional

from elliott_wave_engine import fmt_px

_BULL = {"IMPULSE_BULL", "MAJOR_WAVE2_PULLBACK", "BOTTOM_ABC_BOUNCE", "CORRECTIVE_ABC"}


def _f(v: Any) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x > 0 else None


def _clear_foreign_w4(res: Any) -> None:
    mode = str(getattr(res, "mode", ""))
    layer = int(getattr(res, "layer", 1) or 1)
    keep = mode == "IMPULSE_BULL" and layer == 1
    if keep:
        return
    res.wave4_state = None
    res.stage_lines = [ln for ln in (getattr(res, "stage_lines", None) or []) if not str(ln).startswith("第4浪狀態")]


def _levels_below(res: Any, close: float, floor: float) -> List[float]:
    out: List[float] = []
    bags = [getattr(res, "fib_levels", None) or {}, getattr(res, "targets", None) or {}]
    for bag in bags:
        for v in bag.values():
            x = _f(v)
            if x is None or not floor < x < close * 0.997:
                continue
            if all(abs(x - u) > max(x, 1.0) * 0.004 for u in out):
                out.append(x)
    inv = _f(getattr(res, "invalidation_price", None))
    if inv is not None and floor < inv < close * 0.997 and all(abs(inv - u) > max(inv, 1) * 0.004 for u in out):
        out.append(inv)
    return sorted(out)


def _align_bull(res: Any, close: float) -> None:
    inv = _f(getattr(res, "invalidation_price", None)) or 0.0
    if inv >= close:
        inv = 0.0
        res.invalidation_price = None
    dual = getattr(res, "dual_scenario", None)
    plan = getattr(res, "plan", None)
    pivot = _f(getattr(dual, "pivot_price", None)) if dual is not None else None
    if pivot is None or pivot >= close * 0.997:
        below = _levels_below(res, close, inv)
        pivot = below[-1] if below else None
    if pivot is None or not inv < pivot < close:
        if dual is not None:
            dual.enabled = False
        if plan is not None and _f(plan.trail_stop) and float(plan.trail_stop) >= close:
            plan.trail_stop = None
        return
    if inv and inv > pivot:
        inv = min(inv, pivot * 0.985)
        res.invalidation_price = round(inv, 2)
    trail = _f(getattr(plan, "trail_stop", None)) if plan is not None else None
    lo = inv if inv else pivot * 0.985
    if trail is None or trail > pivot or trail < lo or trail >= close:
        trail = pivot
    if plan is not None:
        plan.trail_stop = round(trail, 2)
    if dual is not None:
        dual.pivot_price = float(pivot)
        dual.hard_invalidation = float(res.invalidation_price or lo)
        dual.pivot_label = f"劇本分界 {fmt_px(pivot)}"
        prim = dual.primary
        prim.next_defense = float(pivot)
        prim.label = f"主劇本 (守穩 {fmt_px(pivot)})"
        ups = [t for t in (prim.target_prices or []) if t > close * 1.003]
        prim.target_prices = ups
        prim.condition_text = f"守穩 {fmt_px(pivot)}" + (
            f" → 上看 {' / '.join(fmt_px(t) for t in ups[:2])}" if ups else ""
        )
        alt = dual.alternate
        dns = [t for t in (alt.target_prices or []) if t < pivot * 0.997]
        hard = _f(res.invalidation_price)
        if hard and hard < pivot * 0.997 and all(abs(hard - t) > hard * 0.004 for t in dns):
            dns.append(hard)
        dns = sorted(dns, reverse=True)
        if len(dns) >= 2 and abs(dns[0] - dns[-1]) < max(dns[0], 1) * 0.004:
            dns = dns[:1]
        alt.target_prices = dns
        alt.start_price = float(pivot)
        alt.next_defense = hard
        alt.label = f"備用劇本 (破 {fmt_px(pivot)})"
        alt.condition_text = f"收破 {fmt_px(pivot)}" + (
            f" → 下看 {fmt_px(dns[0])}" if dns else ""
        ) + (f"；破 {fmt_px(hard)} 失效" if hard else "")
        dual.enabled = bool(prim.target_prices or alt.target_prices or pivot)


def _abc_notes(res: Any, df: Any, close: float) -> List[str]:
    if str(getattr(res, "mode", "")) != "BOTTOM_ABC_BOUNCE":
        return []
    majors = {str(k): p for k, p in (getattr(res, "major_pivots", None) or [])}
    a = majors.get("A")
    b = majors.get("B")
    start = None
    for k, p in majors.items():
        if k not in ("A", "B") and getattr(p, "kind", "") == "L":
            start = p
            break
    notes: List[str] = []
    if a is not None and start is not None and len(df) > int(start.idx) + 2:
        prior = float(df["high"].iloc[: int(start.idx) + 1].max())
        if float(a.price) > prior * 1.005:
            notes.append(
                f"A 高 {fmt_px(a.price)} 已突破前段空頭起跌高 {fmt_px(prior)}，不是普通反彈；B 波以已走出的回測看待，不再寫尚待 B 波"
            )
    if a is not None and b is not None and start is not None:
        leg = float(a.price) - float(start.price)
        if leg > 0:
            ret = (float(a.price) - float(b.price)) / leg
            if ret > 0.786:
                notes.append(
                    f"B 波回撤 {ret * 100:.1f}% > 78.6%：瀕臨破底，防轉平台破底或原空頭續殺"
                )
            bb = [p for lab, p in (getattr(getattr(res, "wave4_state", None), "subs", None) or []) if "b-b" in str(lab)]
            if bb and abs(float(bb[0].price) - float(a.price)) / max(float(a.price), 1) < 0.012:
                notes.append(f"b-b {fmt_px(bb[0].price)} 逼近 A 高 {fmt_px(a.price)}：雙頭／平台風險")
    return notes


def _pattern_notes(res: Any, df: Any) -> List[str]:
    cp = getattr(res, "chart_pattern", None)
    if cp is None or len(df) < 2:
        return []
    notes: List[str] = []
    name = str(getattr(cp, "name", ""))
    if "破底翻" in name:
        notes.append("右腳跌破左腳：破底翻觀察（高風險）。減分價與失效價分開，未確認前不當型態完成")
    o = float(df["open"].iloc[-1])
    h = float(df["high"].iloc[-1])
    lo = float(df["low"].iloc[-1])
    c = float(df["close"].iloc[-1])
    v = float(df["volume"].iloc[-1])
    base = float(df["volume"].iloc[-6:-1].mean()) if len(df) >= 6 else 0.0
    rng = max(h - lo, 1e-9)
    body = abs(c - o) / rng
    vr = v / base if base > 0 else 0.0
    if c < o and body >= 0.65 and lo >= min(o, c) - rng * 0.08 and vr >= 1.2 and not getattr(res, "open_is_ref", False):
        notes.append(f"右腳帶量光腳長黑（量 {vr:.2f} 倍、實體 {body * 100:.0f}%）：扣分，不可只寫右腳須量縮")
    return notes


def apply_structure_guard(res: Any, df: Any) -> None:
    if df is None or len(df) < 5:
        return
    _clear_foreign_w4(res)
    close = float(df["close"].iloc[-1])
    mode = str(getattr(res, "mode", ""))
    side = str(getattr(getattr(res, "chart_pattern", None), "side", "") or "")
    if mode in _BULL or (mode == "CHART_PATTERN" and side == "bull") or mode in ("FALLBACK_FIB_BOX", "FALLBACK_VPA"):
        _align_bull(res, close)
    notes = _abc_notes(res, df, close) + _pattern_notes(res, df)
    seen = set(getattr(res, "stage_lines", None) or [])
    for n in notes:
        if n not in seen:
            res.stage_lines.append(n)
            res.flip_lines.append(n)
    intent = getattr(res, "intent", None)
    if intent is not None and not intent.lines:
        intent.lines.append("六大判別：今日未另列攻擊／派發，原因見當日裸K與量能")


def _break_above(res: Any, close: float) -> Optional[float]:
    mode = str(getattr(res, "mode", ""))
    if mode == "IMPULSE_BEAR":
        inv = _f(getattr(res, "invalidation_price", None))
        return inv if inv and inv > close * 1.003 else None
    cands: List[float] = []
    cp = getattr(res, "chart_pattern", None)
    neck = _f(getattr(cp, "neck", None)) if cp is not None else None
    if neck and neck > close * 1.003:
        cands.append(neck)
    for lab, piv in getattr(res, "major_pivots", None) or []:
        if str(lab) in ("A", "(1)", "(3)") and float(piv.price) > close * 1.003:
            cands.append(float(piv.price))
    for k, v in (getattr(res, "fib_levels", None) or {}).items():
        x = _f(v)
        if x and x > close * 1.003 and any(s in str(k) for s in ("箱", "上緣", "頸", "1.00", "前高")):
            cands.append(x)
    return min(cands) if cands else None


def apply_script_guard(res: Any, df: Any) -> None:
    if df is None or len(df) < 2:
        return
    face = getattr(res, "face", None)
    if not isinstance(face, dict):
        return
    close = float(df["close"].iloc[-1])
    mode = str(getattr(res, "mode", ""))
    dual = getattr(res, "dual_scenario", None)
    pivot = _f(getattr(dual, "pivot_price", None)) if dual is not None and getattr(dual, "enabled", False) else None
    if pivot is not None and pivot >= close * 0.997:
        pivot = None
    inv = _f(getattr(res, "invalidation_price", None))
    brk = _break_above(res, close)
    if mode == "IMPULSE_BEAR":
        c_body = (
            f"帶量站回失效線 {fmt_px(inv)} → 空頭化解"
            if inv and inv > close
            else "失效線未在現價之上，不寫破前低啟動第5浪"
        )
        c_cond = "站回失效線才算空頭化解"
        a_body = f"反彈不過 {fmt_px(inv)}，續看下檔" if inv and inv > close else "空頭壓力未在現價之上"
        b_body = "空頭結構不寫同價區間"
        face["scripts"] = [
            ("甲〔主觀察〕", "反彈不過失效線", a_body),
            ("乙〔次觀察〕", "不追反彈", b_body),
            ("丙〔條件翻多〕", c_cond, c_body),
        ]
        return
    else:
        c_body = (
            f"帶量突破 {fmt_px(brk)} 確認轉強｜帶量站穩前不提前追價"
            if brk
            else "上緣未高於現價，不寫突破價"
        )
        c_cond = "突破價高於現價"
    dns = []
    if dual is not None:
        dns = [t for t in (dual.alternate.target_prices or []) if pivot is None or t < pivot]
    if inv and (pivot is None or inv < pivot) and all(abs(inv - t) > max(inv, 1) * 0.004 for t in dns):
        dns = [inv] + dns
    a_body = "主劇本守穩價未定"
    if pivot:
        a_body = f"守穩 {fmt_px(pivot)}"
        if dns:
            a_body += f"｜失守回測 {' / '.join(fmt_px(t) for t in dns[:2])}｜未止穩不接刀"
    lo, hi = pivot, brk
    if lo and hi and lo > hi:
        lo, hi = hi, lo
    if lo and hi and abs(hi - lo) <= max(hi, 1) * 0.004:
        hi = None
    b_body = f"{fmt_px(lo)}～{fmt_px(hi)} 區間內不追價" if lo and hi and lo < hi else "區間上下緣未分開，不寫同價區間"
    face["scripts"] = [
        ("甲〔主觀察〕", "守穩分界" if pivot else "分界未定", a_body),
        ("乙〔次觀察〕", "區間不追" if lo and hi else "區間未定", b_body),
        ("丙〔條件翻多〕", c_cond, c_body),
    ]
    if pivot:
        face["boundary"] = pivot
