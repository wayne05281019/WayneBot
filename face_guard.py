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
        if plan is not None and _f(plan.trail_stop) and float(plan.trail_stop) > close * 1.003:
            plan.trail_stop = None
        if plan is not None and not _f(plan.trail_stop) and inv and inv < close * 0.997:
            plan.trail_stop = round(inv, 2)
            plan.trail_name = "失效線"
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


def _mark_deep_retrace(res: Any, close: float) -> None:
    """回撤超過 78.6% 才標瀕臨破底。底部 ABC 只用 A 高到 A 起點，空頭推動浪不套這條。"""
    mode = str(getattr(res, "mode", ""))
    if mode == "IMPULSE_BEAR":
        return
    majors = list(getattr(res, "major_pivots", None) or [])
    top_px = floor_px = None
    if mode == "BOTTOM_ABC_BOUNCE":
        by = {str(k): p for k, p in majors}
        a = by.get("A")
        if a is None:
            return
        lows_before = [p for _k, p in majors if getattr(p, "kind", "") == "L" and int(p.idx) < int(a.idx)]
        start = lows_before[-1] if lows_before else None
        if start is None:
            return
        top_px, floor_px = float(a.price), float(start.price)
    elif mode == "MAJOR_WAVE2_PULLBACK":
        highs = [p for _lab, p in majors if getattr(p, "kind", "") == "H"]
        lows = [p for _lab, p in majors if getattr(p, "kind", "") == "L"]
        if not highs or not lows:
            return
        top_px = float(max(highs, key=lambda p: float(p.price)).price)
        floor_px = float(min(lows, key=lambda p: float(p.price)).price)
    else:
        return
    span = top_px - floor_px
    if span <= 0 or close >= top_px * 0.9:
        return
    ret = (top_px - close) / span
    if ret <= 0.786:
        return
    note = f"深回破防線・瀕臨破底 {fmt_px(floor_px)} 高風險警示（回撤 {ret * 100:.0f}%）"
    lines = getattr(res, "stage_lines", None)
    if isinstance(lines, list) and note not in lines:
        lines.append(note)
    dual = getattr(res, "dual_scenario", None)
    if dual is not None:
        prim = getattr(dual, "primary", None)
        if prim is not None:
            prim.target_prices = [t for t in (prim.target_prices or []) if t < close * 1.08]
            prim.condition_text = note
            if _f(getattr(prim, "next_defense", None)) and float(prim.next_defense) >= close:
                prim.next_defense = float(floor_px)
        alt = getattr(dual, "alternate", None)
        if alt is not None:
            alt.condition_text = f"破 {fmt_px(floor_px)} 結構失效"
            alt.target_prices = []
            alt.label = f"備用劇本 (破 {fmt_px(floor_px)} 結構失效)"
        if _f(getattr(dual, "pivot_price", None)) and float(dual.pivot_price) >= close:
            dual.pivot_price = float(floor_px)
    face = getattr(res, "face", None)
    if isinstance(face, dict):
        bound = _f(face.get("boundary"))
        if bound and bound >= close:
            face.pop("boundary", None)
        face["deep"] = note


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
    cp0 = getattr(res, "chart_pattern", None)
    if cp0 is not None and "下降楔" in str(getattr(cp0, "name", "")):
        rail = _f(cp0.defense[0]) if getattr(cp0, "defense", None) else None
        inv0 = _f(getattr(res, "invalidation_price", None))
        if rail and inv0 and inv0 > rail:
            res.invalidation_price = rail
            try:
                cp0.invalidation = rail
            except Exception:
                pass
            old, new = fmt_px(inv0), fmt_px(rail)
            plan0 = getattr(res, "plan", None)
            if plan0 is not None and getattr(plan0, "down_lines", None):
                plan0.down_lines = [str(ln).replace(old, new) for ln in plan0.down_lines]
            if plan0 is not None and getattr(plan0, "extra", None):
                plan0.extra = [str(ln).replace(old, new) for ln in plan0.extra]
            for attr in ("flip_lines", "stage_lines"):
                lines = getattr(res, attr, None)
                if isinstance(lines, list):
                    setattr(res, attr, [str(ln).replace(old, new) for ln in lines])
            intent0 = getattr(res, "intent", None)
            if intent0 is not None and getattr(intent0, "lines", None):
                intent0.lines = [str(ln).replace(old, new) for ln in intent0.lines]
            fibs = getattr(res, "fib_levels", None)
            if isinstance(fibs, dict) and fibs.get("失效線") and float(fibs["失效線"]) > rail:
                fibs["失效線"] = rail
    close = float(df["close"].iloc[-1])
    cp_w = getattr(res, "chart_pattern", None)
    if cp_w is not None and "楔" in str(getattr(cp_w, "name", "")):
        hi = float(df["high"].tail(40).max())
        lo = float(df["low"].tail(40).min())
        if hi > lo and (close - lo) / (hi - lo) >= 0.92:
            note = "楔形已拖至尖端（區間 92% 上），防尖端假突破"
            if note not in (res.stage_lines or []):
                res.stage_lines.append(note)
    mode = str(getattr(res, "mode", ""))
    side = str(getattr(getattr(res, "chart_pattern", None), "side", "") or "")
    if mode in _BULL or (mode == "CHART_PATTERN" and side == "bull") or mode in ("FALLBACK_FIB_BOX", "FALLBACK_VPA"):
        _align_bull(res, close)
    _mark_deep_retrace(res, close)
    notes = _abc_notes(res, df, close) + _pattern_notes(res, df)
    seen = set(getattr(res, "stage_lines", None) or [])
    for n in notes:
        if n not in seen:
            res.stage_lines.append(n)
            res.flip_lines.append(n)
    intent = getattr(res, "intent", None)
    if intent is not None and not intent.lines:
        intent.lines.append("六大判別：今日未另列攻擊／派發，原因見當日裸K與量能")


_DEBUG_SCRIPT = (
    "主劇本守穩價未定",
    "區間上下緣未分開",
    "上緣未高於現價",
    "空頭結構不寫同價區間",
    "不寫突破價",
    "不寫同價區間",
)


def _card(title: str, pill: str, price: str, rule: str) -> tuple:
    if price.strip() == rule.strip():
        rule = "條件與中列不同步時，以收盤確認為準"
    blob = price + rule
    for bad in _DEBUG_SCRIPT:
        if bad in blob:
            price = price.replace(bad, "價位待收盤")
            rule = rule.replace(bad, "以收盤確認")
    return (title, pill, price, rule)


def _break_above(res: Any, close: float) -> Optional[float]:
    """現價上方最近的結構價：頸線、A／浪高、失效線、斐波那契。不拿歷史爆量上緣。"""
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
        if str(lab) in ("A", "(1)", "(3)", "(5)") and float(piv.price) > close * 1.003:
            cands.append(float(piv.price))
    inv = _f(getattr(res, "invalidation_price", None))
    if inv and inv > close * 1.003:
        cands.append(inv)
    for val in (getattr(res, "fib_levels", None) or {}).values():
        fv = _f(val)
        if fv and fv > close * 1.003:
            cands.append(fv)
    return min(cands) if cands else None


def box_tier(res: Any, close: float) -> str:
    """箱型位階只看收盤相對 0.500 多空與 0.618 強勢。"""
    strong = mid = None
    for key, val in (getattr(res, "fib_levels", None) or {}).items():
        ks = str(key)
        fv = _f(val)
        if fv is None:
            continue
        if "0.618" in ks and strong is None:
            strong = fv
        elif "0.500" in ks and mid is None:
            mid = fv
    if strong and close >= strong:
        return "高檔箱型"
    if mid and close >= mid:
        return "中檔箱型"
    return "低檔箱型"


def apply_script_guard(res: Any, df: Any) -> None:
    if df is None or len(df) < 2:
        return
    face = getattr(res, "face", None)
    if not isinstance(face, dict):
        return
    close = float(face.get("live_px") or df["close"].iloc[-1])
    plan = getattr(res, "plan", None)
    mode = str(getattr(res, "mode", ""))
    dual = getattr(res, "dual_scenario", None)
    pivot = _f(getattr(dual, "pivot_price", None)) if dual is not None and getattr(dual, "enabled", False) else None
    if pivot is not None and pivot >= close * 0.997:
        pivot = None
    inv = _f(getattr(res, "invalidation_price", None))
    cp = getattr(res, "chart_pattern", None)
    neck = _f(getattr(cp, "neck", None)) if cp is not None else None
    defense = _f(cp.defense[0]) if cp is not None and getattr(cp, "defense", None) else pivot
    brk = neck if neck and neck > close * 1.003 else _break_above(res, close)
    from chart_audit import _is_bearish
    bearish = _is_bearish(res)
    if face.get("live_px") and inv and close < inv * 0.998 and not bearish:
        face["live_break"] = True
        face["badge_override"] = (
            f"盤中跌破失效線 {fmt_px(inv)}",
            "風險警戒",
            "#7F1D1D",
            "#FECACA",
        )
        face["filters"] = [x for x in (face.get("filters") or []) if "區間中段" not in str(x)]
        face["scripts"] = [
            _card("甲〔風險警戒〕", "盤中跌破", f"現價 {fmt_px(close)} 已破失效線 {fmt_px(inv)}", "即時減碼停損，待 13:30 收盤確認"),
            _card("乙〔反抽觀察〕", "待收盤", f"盤中反抽觀察 {fmt_px(inv)}", "待 13:30 收盤，防假跌破"),
            _card("丙〔條件解除〕", "帶量站回", f"帶量站回 {fmt_px(inv)} 確認解除", "未帶量站回前維持停損"),
        ]
        return
    tag = str(getattr(getattr(res, "main_force", None), "tag", "") or "")
    if "跌停" in tag and not face.get("live_px"):
        hold = None
        for lab, piv in getattr(res, "major_pivots", None) or []:
            pxv = float(piv.price)
            if pxv < close and str(lab) in ("(4)", "(2)", "B", "(0)", "A") and (hold is None or pxv > hold):
                hold = pxv
        hold_txt = fmt_px(hold) if hold else fmt_px(close)
        face["limit_lock"] = True
        face["scripts"] = [
            _card("甲〔風險警戒〕", "跌停鎖死", f"收 {fmt_px(close)} 跌停鎖死", "鎖死未打開前不摸，防隔日跳空續殺"),
            _card("乙〔次觀察〕", "無換手", f"鎖死價 {fmt_px(close)} 附近無換手", "不寫洗盤，不沿用正常區間"),
            _card("丙〔條件解除〕", "打開再評估", f"待帶量打開且守穩 {hold_txt} 再評估", "鎖死無流動性勿摸底"),
        ]
        if dual is not None and getattr(dual, "primary", None) is not None:
            dual.primary.target_prices = []
            dual.primary.condition_text = f"跌停鎖死 {fmt_px(close)}，未打開前不沿用守穩上看"
            dual.primary.label = "主劇本 (跌停鎖死)"
        return
    if mode == "IMPULSE_BEAR":
        dns = []
        if dual is not None:
            dns = sorted(t for t in (dual.alternate.target_prices or []) if t < close * 0.997)
        p3 = None
        for lab, piv in getattr(res, "major_pivots", None) or []:
            if str(lab) in ("(3)", "3"):
                p3 = float(piv.price)
        shown = [t for t in ([p3] if p3 else []) + dns if t and t < close * 0.997]
        if not shown and df is not None and len(df):
            shown = [float(df["low"].astype(float).tail(20).min())]
        lows = " / ".join(fmt_px(t) for t in shown[:2])
        lo = p3 if p3 and p3 < close else (shown[0] if shown else None)
        ups: List[float] = []
        for bucket in (getattr(res, "fib_levels", None) or {}, getattr(res, "targets", None) or {}):
            for val in bucket.values():
                fv = _f(val)
                if fv and fv > close * 1.003:
                    ups.append(fv)
        if inv and inv > close:
            ups.append(float(inv))
        if not ups and df is not None and len(df):
            ups.append(float(df["high"].astype(float).tail(20).max()))
        ups = sorted({round(v, 2) for v in ups})
        resist = " / ".join(fmt_px(v) for v in ups[:2])
        hi = ups[0] if ups else (inv if inv and (lo is None or inv > lo) else None)
        stage_blob = " ".join(str(x) for x in (getattr(res, "stage_lines", None) or [])[:8])
        w5 = "第5浪" in stage_blob or "第 5 浪" in stage_blob
        b_txt = (
            f"{fmt_px(lo)}～{fmt_px(hi)} 末段測底壓縮" if w5 and hi and lo and lo < hi
            else f"{fmt_px(lo)}～{fmt_px(hi)} 空頭壓縮區" if hi and lo and lo < hi
            else (f"{lows} 附近壓縮" if lows else "前低附近壓縮")
        )
        face["scripts"] = [
            _card(
                "甲〔主觀察〕", "逢彈偏空",
                f"反彈不過 {resist} 續看 {lows}" if resist and lows else (f"反彈不過 {fmt_px(inv)} 續看 {lows}" if inv and lows else (f"續看 {lows}" if lows else "逢彈偏空")),
                "逢彈偏空不摸底",
            ),
            _card(
                "乙〔次觀察〕",
                "壓縮區",
                b_txt,
                "區間內不追多，防再破前低",
            ),
            _card(
                "丙〔條件翻多〕",
                "站回才化解",
                f"帶量站回失效線 {fmt_px(inv)} 才算空頭化解" if inv and inv > close else "失效線在現價之上才寫站回",
                "未帶量站回前不翻多",
            ),
        ]
        return
    if cp is not None and str(getattr(cp, "side", "")) == "bear" and (neck or inv):
        hard = inv if inv and inv > close else _f(getattr(cp, "invalidation", None))
        tgt = _f(getattr(cp, "target", None))
        neck_px = neck or defense
        a = f"反彈不過 {fmt_px(hard)} → 下看頸線 {fmt_px(neck_px)}" if hard and neck_px else f"下看頸線 {fmt_px(neck_px)}" if neck_px else "反彈不過失效線"
        if tgt and neck_px and tgt < neck_px:
            a += f"，收破頸線確認看等幅 {fmt_px(tgt)}"
        if close < (neck_px or close) * 0.998:
            a = f"已破頸線 {fmt_px(neck_px)}，下看等幅 {fmt_px(tgt)}" if tgt else f"已破頸線 {fmt_px(neck_px)}"
        lo_b, hi_b = (neck_px, hard) if neck_px and hard else (None, None)
        if lo_b and hi_b and lo_b > hi_b:
            lo_b, hi_b = hi_b, lo_b
        face["scripts"] = [
            _card("甲〔主觀察〕", "頭部偏空", a, "收破頸線才確認，反彈不過失效線"),
            _card(
                "乙〔次觀察〕", "區間偏空",
                f"{fmt_px(lo_b)}～{fmt_px(hi_b)} 頸線至失效線區間偏空消化" if lo_b and hi_b and lo_b < hi_b else "頸線至失效線區間偏空消化",
                "區間內不翻多",
            ),
            _card(
                "丙〔條件翻多〕", "站回化解",
                f"帶量站回失效線 {fmt_px(hard)} 空頭化解" if hard and hard > close else "帶量站回失效線才算空頭化解",
                "未站回前維持偏空",
            ),
        ]
        if neck_px:
            face["boundary"] = neck_px
        tgt_px = _f(getattr(cp, "target", None))
        if plan is not None and tgt_px and getattr(plan, "trail_stop", None):
            if abs(float(plan.trail_stop) - float(tgt_px)) <= max(float(tgt_px), 1) * 0.004:
                plan.trail_stop = None
                plan.trail_name = ""
        return
    if mode == "BOTTOM_ABC_BOUNCE":
        b_low = None
        a_high = None
        for lab, piv in getattr(res, "major_pivots", None) or []:
            if str(lab) == "B":
                b_low = float(piv.price)
            elif str(lab) == "A":
                a_high = float(piv.price)
        hold = b_low or pivot or defense
        first = None
        for key, val in (getattr(res, "fib_levels", None) or {}).items():
            if "0.500" in str(key) or "0.382" in str(key):
                fv = _f(val)
                if fv and hold and fv > hold and (first is None or fv < first):
                    first = fv
        upper = a_high if a_high and a_high > close else (first if first and first > close else None)
        span_hi = upper or (first if first and first > (hold or 0) else None)
        if dual is not None and hold and getattr(dual, "pivot_price", None):
            if abs(float(dual.pivot_price) - float(hold)) / max(float(hold), 1) < 0.08:
                dual.pivot_price = float(hold)
                if getattr(dual, "primary", None) is not None:
                    dual.primary.next_defense = float(hold)
                    dual.primary.condition_text = f"守穩 {fmt_px(hold)}"
        if plan is not None and hold:
            plan.trail_stop = float(hold)
            plan.trail_name = "B低"
        face["scripts"] = [
            _card(
                "甲〔主觀察〕", "守 B 低",
                f"守 {fmt_px(hold)}｜破守看失效線 {fmt_px(inv)}" if hold and inv else (f"守 {fmt_px(hold)}" if hold else "待收盤確認"),
                "未破失效線前只減碼",
            ),
            _card(
                "乙〔次觀察〕", "區間消化",
                f"{fmt_px(hold)}～{fmt_px(span_hi)} 區間內消化" if hold and span_hi and span_hi > hold else (f"守 {fmt_px(hold)} 附近整理" if hold else "先整理"),
                "區間內不追價",
            ),
            _card(
                "丙〔條件翻多〕", "C 波確認",
                (
                    f"帶量突破 {fmt_px(a_high)} 展開 C 波"
                    if a_high and a_high > close
                    else f"過 {fmt_px(first)} 只算反彈轉強測試" if first and first > close
                    else "帶量過 A 波前高才算 C 波展開"
                ),
                "未過 A 波前高前不升格",
            ),
        ]
        if hold and hold < close:
            face["boundary"] = hold
        return
    if mode == "MAJOR_WAVE2_PULLBACK":
        hold = None
        plan = getattr(res, "plan", None)
        if plan is not None and getattr(plan, "trail_stop", None) and float(plan.trail_stop) < close:
            hold = float(plan.trail_stop)
        if hold is None:
            for lab, piv in getattr(res, "major_pivots", None) or []:
                if "(2)" in str(lab):
                    hold = float(piv.price)
        w1 = None
        for key, val in (getattr(res, "targets", None) or {}).items():
            if "大(1)" in str(key) and "頂" in str(key):
                top = _f(val)
                if top and top > close:
                    w1 = top
                    break
        if w1 is None:
            for key, val in (getattr(res, "fib_levels", None) or {}).items():
                ks = str(key)
                if "大浪(1)" in ks or "大浪(I)" in ks or "大(I)" in ks:
                    top = _f(val)
                    if top and top > close and (w1 is None or top > w1):
                        w1 = top
        if w1 is None:
            highs = []
            for lab, piv in getattr(res, "major_pivots", None) or []:
                lab_s = str(lab)
                if lab_s.startswith("(1)") or lab_s.startswith("(5)"):
                    highs.append(float(piv.price))
            above = [p for p in highs if p > close]
            w1 = max(above or highs) if highs else None
        confirm = brk if brk and brk > close else w1
        same = bool(hold and inv and abs(hold - inv) <= max(hold, 1) * 0.004)
        if same:
            a_txt, a_rule = f"最後防線守起點 {fmt_px(hold)}｜收破即大浪結構失效", "收破起點即結構失效"
        else:
            a_txt = f"守大(2)低 {fmt_px(hold)}｜破守看失效線 {fmt_px(inv)}" if hold and inv else (f"守大(2)低 {fmt_px(hold)}" if hold else "待收盤確認")
            a_rule = "破大(2)低才看起點"
        turn = _f((getattr(res, "targets", None) or {}).get("轉強確認"))
        crossed = bool(turn and close > float(turn) * 1.001)
        if crossed:
            face["badge_override"] = ("盤中站上轉強確認", fmt_px(turn), "#14532D", "#86EFAC")
            face["limit"] = f"盤中帶量站上轉強 {fmt_px(turn)}｜待收盤站穩確認"
            face["headline"] = "站上轉強確認"
        fib618 = fib500 = None
        named618 = named500 = False
        for key, val in (getattr(res, "fib_levels", None) or {}).items():
            ks = str(key)
            fv = _f(val)
            if fv is None or not hold or fv <= hold:
                continue
            named = "大(2)" in ks or "大(II)" in ks or "大浪" in ks
            if "0.618" in ks and (not named618 or named):
                fib618, named618 = fv, named618 or named
            elif "0.500" in ks and (not named500 or named):
                fib500, named500 = fv, named500 or named
        hi_b = (
            float(turn) if turn and hold and float(turn) > hold and not crossed
            else fib618 if fib618 and hold and fib618 > hold
            else fib500 if fib500 and hold and fib500 > hold
            else (w1 if w1 and hold and w1 > hold else None)
        )
        c_bits = []
        for pxv in (brk, w1):
            if pxv and pxv > close * 1.003 and all(abs(pxv - old) > max(pxv, 1) * 0.004 for old in c_bits):
                c_bits.append(pxv)
        face["scripts"] = [
            _card("甲〔主觀察〕", "守大(2)低" if not same else "守起點", a_txt, a_rule),
            _card(
                "乙〔次觀察〕", "回檔整理",
                f"站穩 {fmt_px(turn)} 換手觀察" if crossed and turn else (
                    f"{fmt_px(hold)}～{fmt_px(hi_b)} {'起點至反壓區' if same else '大(2)低至轉強確認'}" if hold and hi_b and hi_b > hold else (f"守{'起點' if same else '大(2)低'} {fmt_px(hold)} 附近整理" if hold else "先整理")
                ),
                "區間內不追價",
            ),
            _card(
                "丙〔條件翻多〕", "站回轉強",
                (
                    f"帶量站穩 {fmt_px(turn)} 確認看 {fmt_px(w1)}" if turn and w1 and float(turn) > close
                    else f"帶量站穩 {fmt_px(fib618)} 確認看 {fmt_px(w1)}" if fib618 and w1 and fib618 > close
                    else f"帶量站穩 {fmt_px(fib500)} 確認看 {fmt_px(w1)}" if fib500 and w1 and fib500 > close
                    else f"帶量看 {fmt_px(w1)}" if w1 and w1 > close
                    else f"帶量站上 {' / '.join(fmt_px(p) for p in c_bits[:2])} 確認轉強" if c_bits
                    else "收盤站回轉強確認價再評估"
                ),
                "未站回前維持修正",
            ),
        ]
        if hold and hold <= close:
            face["boundary"] = hold
        res.stage_lines = [
            ln for ln in (getattr(res, "stage_lines", None) or [])
            if not any(tok in str(ln) for tok in ("4-a", "4-b", "4-c"))
        ]
        return
    if cp is not None and str(getattr(cp, "side", "")) == "bull" and defense and (neck or inv):
        pen = defense
        hard = inv if inv and inv < pen * 0.998 else None
        top = neck if neck and neck > pen else brk
        face["scripts"] = [
            _card("甲〔主觀察〕", "守支撐價", f"守 {fmt_px(pen)}" + (f"｜破 {fmt_px(hard)} 停損" if hard else ""), "未破失效線前只減碼"),
            _card(
                "乙〔次觀察〕",
                "換手觀察" if top and close > top else "區間整理",
                f"站穩 {fmt_px(top)} 換手觀察" if top and close > top else (
                    f"{fmt_px(min(pen, top))}～{fmt_px(max(pen, top))} 消化" if top and abs(top - pen) > max(pen, 1) * 0.004 else f"守 {fmt_px(pen)} 附近整理"
                ),
                "區間內不追高",
            ),
            _card(
                "丙〔條件翻多〕",
                "突破確認",
                (
                    f"收盤帶量站穩 {fmt_px(top)} 確認看 {fmt_px(_f(getattr(cp, 'target', None)))}"
                    if top and close > top and _f(getattr(cp, "target", None))
                    else f"收盤帶量站穩 {fmt_px(top)} 確認" if top and close > top
                    else f"帶量（>1.3倍）站穩頸線 {fmt_px(top)} 確認轉強" if top and top > close
                    else "收盤站回頸線再評估"
                ),
                "未帶量站穩前不提前追價",
            ),
        ]
        face["boundary"] = pen
        return
    if mode == "IMPULSE_BULL":
        w4l = w3h = None
        for lab, piv in getattr(res, "major_pivots", None) or []:
            lab_s = str(lab)
            if lab_s.startswith("(4)") and str(getattr(piv, "kind", "")) == "L":
                w4l = float(piv.price)
            if lab_s.startswith("(3)") and str(getattr(piv, "kind", "")) == "H":
                w3h = float(piv.price)
        tgt = None
        for bucket in (getattr(res, "targets", None) or {}, getattr(res, "fib_levels", None) or {}):
            for key, val in bucket.items():
                if "W5" not in str(key):
                    continue
                fv = _f(val)
                if fv and fv > close and (tgt is None or fv < tgt):
                    tgt = fv
        if w4l and w3h and w4l < close:
            iv = None
            for lab, piv in getattr(res, "active_sub_pivots", None) or []:
                token = str(lab).lower().replace(" ", "")
                if token.startswith("5-iv") or "5-iv" in token or token.startswith("5-4"):
                    px = _f(getattr(piv, "price", None))
                    if px and px < close:
                        iv = px
            if close > w3h:
                anchor = iv if iv else w4l
                anchor_name = "次級5-iv低" if iv else "第4浪低"
                c_txt = f"帶量上看 {fmt_px(tgt)}" if tgt and tgt > close else f"收盤已過前高 {fmt_px(w3h)}"
                caution = "第5浪耗盡警戒：只上移移動防守，不是賣訊"
                face["scripts"] = [
                    _card(
                        "甲〔主觀察〕",
                        f"守{anchor_name}",
                        (f"守 {fmt_px(anchor)}｜破守看失效線 {fmt_px(inv)}" if inv else f"守 {fmt_px(anchor)}") + f"。{caution}",
                        "未破移動防守前只減碼",
                    ),
                    _card("乙〔次觀察〕", "第5浪行進", f"守過 {fmt_px(anchor)} 再看前高 {fmt_px(w3h)}，不把第4浪低當唯一防守", "區間內不追價"),
                    _card("丙〔條件翻多〕", "續看目標", c_txt, "未站穩前高前不升格"),
                ]
                face["boundary"] = anchor
                face["w5_caution"] = caution
                if plan is not None:
                    plan.trail_stop = anchor
                    plan.trail_name = anchor_name
            else:
                c_txt = f"帶量突破 {fmt_px(w3h)} 上看 {fmt_px(tgt)}" if tgt else f"帶量突破 {fmt_px(w3h)}"
                face["scripts"] = [
                    _card("甲〔主觀察〕", "守第4浪低", f"守 {fmt_px(w4l)}｜破守看失效線 {fmt_px(inv)}" if inv else f"守 {fmt_px(w4l)}", "未破第4浪低前只減碼"),
                    _card("乙〔次觀察〕", "回檔整理", f"{fmt_px(w4l)}～{fmt_px(w3h)} 第4浪低至前高", "區間內不追價"),
                    _card("丙〔條件翻多〕", "續看目標", c_txt, "未站穩前高前不升格"),
                ]
                face["boundary"] = w4l
                if plan is not None:
                    plan.trail_stop = w4l
                    plan.trail_name = "第4浪低"
            return
    if mode == "FALLBACK_FIB_BOX":
        fibs = getattr(res, "fib_levels", None) or {}

        def _fib(token: str) -> Optional[float]:
            for key, val in fibs.items():
                if token in str(key):
                    return _f(val)
            return None

        box_top = _fib("箱頂")
        span_top = _fib("1.00")
        strong = _fib("0.618")
        mid = _fib("0.500")
        retest = _fib("0.382")
        box_bot = _fib("箱底") or _fib("0.00")
        trail = _f(getattr(plan, "trail_stop", None)) if plan is not None else None
        if trail and not (box_bot and trail < close):
            trail = trail if trail < close else None
        low_box = bool(mid and close < mid)
        high_box = bool(strong and close >= strong)
        hold = trail if trail and trail < close and not low_box else None
        if hold is None:
            hold = retest if low_box and retest and retest < close else (box_bot if box_bot and box_bot < close else pivot)
        at_floor = bool(box_bot and close <= float(box_bot) * 1.008)
        if at_floor:
            hold = float(box_bot)
            res.invalidation_price = float(box_bot)
            inv = float(box_bot)
            if plan is not None:
                plan.trail_stop = float(box_bot)
                plan.trail_name = "箱底"
        lo_edge = hold or box_bot
        top_px = box_top or span_top
        hi_edge = top_px if top_px and top_px > (lo_edge or 0) else None
        if low_box and mid:
            c_txt, c_rule, c_name = f"站穩 {fmt_px(mid)} / {fmt_px(strong)} 才確認轉強" if strong else f"站穩 {fmt_px(mid)} 才確認轉強", "站穩 0.500 或 0.618 才稱確認轉強", "確認轉強"
        elif high_box and top_px and top_px > close:
            c_txt, c_rule, c_name = f"帶量站穩箱頂 {fmt_px(top_px)} 才開新波段", "已在 0.618 上，箱頂才開新波段", "箱頂確認"
        elif brk and brk > close * 1.003:
            c_txt, c_rule, c_name = f"站穩 {fmt_px(brk)} 確認轉強", "站穩 0.500 或 0.618 才稱確認轉強", "確認轉強"
        else:
            c_txt, c_rule, c_name = "收盤站回結構上緣再評估", "沒有高於現價的確認價，待收盤確認", "等確認價"
        inside = bool(lo_edge and hi_edge and lo_edge < hi_edge and lo_edge <= close <= hi_edge)
        if strong and top_px and close >= strong and top_px > strong:
            b_txt = f"{fmt_px(strong)}～{fmt_px(top_px)} 箱內整理"
        elif inside:
            b_txt = f"{fmt_px(lo_edge)}～{fmt_px(hi_edge)} 箱內整理"
        elif box_top and close > box_top:
            b_txt = f"已站上箱頂 {fmt_px(box_top)}"
        elif lo_edge and lo_edge < close:
            b_txt = f"守 {fmt_px(lo_edge)} 附近整理"
        else:
            b_txt = "結構觀察"
        floor_txt = f"守穩箱底 {fmt_px(hold)}｜破即箱型失守" if at_floor and hold else ""
        face["scripts"] = [
            _card("甲〔主觀察〕", "守箱底" if at_floor else ("守移動防守" if trail and hold == trail else "守箱緣"), floor_txt or (f"守穩 {fmt_px(hold)}" if hold else (f"下檔先看 {fmt_px(inv)}" if inv else "待收盤確認")), "未破防守前只減碼"),
            _card("乙〔次觀察〕", "箱內整理", b_txt, "區間內不追價"),
            _card("丙〔條件翻多〕", c_name, c_txt, c_rule),
        ]
        if hold and hold <= close:
            face["boundary"] = hold
        res.stage_lines = [
            ln for ln in (getattr(res, "stage_lines", None) or [])
            if not any(tok in str(ln) for tok in ("4-a", "4-b", "4-c"))
        ]
        return
    dns = []
    if dual is not None:
        dns = [t for t in (dual.alternate.target_prices or []) if pivot is None or t < (pivot or close)]
    if inv and (pivot is None or inv < (pivot or close)) and all(abs(inv - t) > max(inv, 1) * 0.004 for t in dns):
        dns = [inv] + dns
    if pivot:
        a_price = f"守穩 {fmt_px(pivot)}"
        a_rule = (
            f"失守回測 {' / '.join(fmt_px(t) for t in dns[:2])}，未止穩不接刀"
            if dns else "未止穩不接刀"
        )
    else:
        a_price = f"下檔先看 {fmt_px(inv)}" if inv else f"現價 {fmt_px(close)} 附近觀察"
        a_rule = "以收盤確認，未破失效線前只減碼" if inv else "下檔用結構起點，以收盤確認"
    lo, hi = pivot, brk
    if lo and hi and lo > hi:
        lo, hi = hi, lo
    if lo and hi and abs(hi - lo) <= max(hi, 1) * 0.004:
        hi = None
    if lo and hi and lo < hi:
        b_price, b_rule = f"{fmt_px(lo)}～{fmt_px(hi)} 區間內消化", "區間內不追價"
    else:
        b_price = f"守 {fmt_px(inv)} 附近整理" if inv else f"現價 {fmt_px(close)} 附近整理"
        b_rule = "區間內不追價"
    if brk and brk > close * 1.003:
        c_price, c_rule = f"帶量突破 {fmt_px(brk)} 確認轉強", "帶量站穩前不提前追價"
    elif inv and inv < close:
        c_price, c_rule = f"守穩 {fmt_px(inv)} 後再看上方", "沒有高於現價的確認價，待收盤確認"
    else:
        c_price, c_rule = f"現價 {fmt_px(close)} 附近等收盤", "以收盤確認"
    face["scripts"] = [
        _card("甲〔主觀察〕", "守穩分界" if pivot else "待收盤確認", a_price, a_rule),
        _card("乙〔次觀察〕", "區間消化" if lo and hi else "先整理", b_price, b_rule),
        _card("丙〔條件翻多〕", "突破確認" if brk else "等確認價", c_price, c_rule),
    ]
    if pivot and pivot < close:
        face["boundary"] = pivot


def apply_liquidity_period(res: Any) -> None:
    """零成交、跌停鎖死不寫洗盤／換手觀察期。"""
    plan = getattr(res, "plan", None)
    if plan is None:
        return
    tag = str(getattr(getattr(res, "main_force", None), "tag", "") or "")
    cp_name = str(getattr(getattr(res, "chart_pattern", None), "name", "") or "")
    face = getattr(res, "face", None) or {}
    badge = face.get("badge_override") if isinstance(face, dict) else None
    badge_txt = str(badge[0]) if isinstance(badge, tuple) and badge else ""
    if "零成交" in tag or (isinstance(face, dict) and face.get("zero_volume")):
        plan.period = "流動性凍結警戒期"
        plan.period_note = "無成交，量價不判，不寫洗盤或換手"
        if isinstance(face, dict):
            face["scripts"] = [
                c for c in (face.get("scripts") or [])
                if "化解" not in "".join(str(x) for x in c)
            ]
        for attr in ("stage_lines", "flip_lines"):
            lines = getattr(res, attr, None)
            if isinstance(lines, list):
                setattr(res, attr, [ln for ln in lines if "空頭結構化解" not in str(ln)])
    elif "跌停" in tag or "跌停" in badge_txt:
        plan.period = "跌停鎖死警戒期"
        plan.period_note = "鎖死未打開前不寫洗盤或換手"
    elif (isinstance(face, dict) and face.get("deep")) or any(
        ("深回破防線" in str(x)) or ("> 78.6%" in str(x)) for x in (getattr(res, "stage_lines", None) or [])
    ):
        plan.period = "深回警戒期"
        plan.period_note = "回撤超過 78.6%，不寫洗盤或換手"
    elif any(k in tag for k in ("長黑", "空方主導")):
        plan.period = "空方主導防守期"
        plan.period_note = "帶量長黑空方主導，不寫洗盤或換手"
    elif cp_name and any(k in cp_name for k in ("M頭", "雙重頂", "頭肩頂")):
        plan.period = "頭部型態觀察期"
        plan.period_note = "頂部型態觀察，不寫洗盤或換手"
    blob = " ".join(str(x) for x in (getattr(res, "stage_lines", None) or [])[:12])
    filters = list(face.get("filters") or []) if isinstance(face, dict) else []
    drop_mid = (
        "跌停" in tag or "跌停" in badge_txt or face.get("deep") or "> 78.6%" in blob or "低檔" in blob
    )
    if drop_mid and isinstance(face, dict):
        face["filters"] = [f for f in filters if "區間中段" not in str(f)]


def align_lower_rail(res: Any) -> None:
    """三角／楔形的甲乙若沒寫到下軌價，改對齊下軌，不另造價。"""
    cp = getattr(res, "chart_pattern", None)
    if cp is None or not any(k in str(getattr(cp, "name", "")) for k in ("三角", "楔形")):
        return
    lo = None
    for item in getattr(cp, "lines", None) or []:
        try:
            line, name = item
        except (TypeError, ValueError):
            continue
        if "下軌" not in str(name):
            continue
        try:
            lo = float(line[1][1])
        except (TypeError, ValueError, IndexError):
            continue
    if not lo or lo <= 0:
        return
    px = fmt_px(lo)
    scripts = list((getattr(res, "face", None) or {}).get("scripts") or [])
    if len(scripts) < 2:
        return
    blob = " ".join(str(x) for row in scripts[:2] for x in row)
    if px in blob:
        return
    a, b = scripts[0], scripts[1]
    scripts[0] = (a[0], a[1], f"守下軌 {px}", a[3])
    scripts[1] = (b[0], b[1], f"下軌 {px} 至反壓區間", b[3])
    res.face["scripts"] = scripts
