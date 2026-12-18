"""雙劇本單一資料來源：主圖、60分K放大鏡、右欄紀律框、Telegram 階梯都讀 res.dual_scenario，不准各自重算。

只讀引擎既有欄（主浪轉折、第4浪子浪、黃金分割、目標、失效線、爆量撐），不改浪型判定。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from elliott_wave_engine import fmt_px

PRIMARY_COL = "#FACC15"
ALTERNATE_COL = "#FB923C"
_UP_GATE = 1.003
_DN_GATE = 0.997


@dataclass
class ScenarioBranch:
    role: str
    label: str
    condition_text: str
    start_price: float
    target_prices: List[float] = field(default_factory=list)
    next_defense: Optional[float] = None
    arrow_color: str = PRIMARY_COL
    rising: bool = True


@dataclass
class DualScenarioPlan:
    enabled: bool
    pivot_price: float
    pivot_label: str
    pivot_source: str
    hard_invalidation: float
    primary: ScenarioBranch
    alternate: ScenarioBranch


def guard_targets(targets: Iterable[float], start: float, up: bool) -> List[float]:
    """方向防護：往上只留 > 起點×1.003、往下只留 < 起點×0.997；去重後由近到遠。"""
    out: List[float] = []
    for t in targets:
        if t is None:
            continue
        t = float(t)
        ok = t > start * _UP_GATE if up else t < start * _DN_GATE
        if ok and all(abs(t - u) > max(abs(t), 1e-6) * 1e-4 for u in out):
            out.append(t)
    return sorted(out, reverse=not up)


def lift_broke_alternate(res: Any, broken: float) -> None:
    """破原防守後主劇本下看時，備用改為站回該價的向上回測。沒有上方關卡就留空目標。"""
    dual = getattr(res, "dual_scenario", None)
    if dual is None:
        return
    broken = float(broken)
    pool: List[float] = []
    for lab, piv in getattr(res, "major_pivots", None) or []:
        name = str(lab)
        if name.startswith("A") or name.startswith("B") or "前高" in name:
            try:
                pool.append(float(piv.price))
            except (TypeError, ValueError):
                pass
    for raw in list((getattr(res, "fib_levels", None) or {}).values()) + list((getattr(res, "targets", None) or {}).values()):
        try:
            pool.append(float(raw))
        except (TypeError, ValueError):
            pass
    alt = dual.alternate
    alt.rising = True
    alt.start_price = broken
    alt.target_prices = guard_targets(pool, broken, True)[:2]
    alt.label = f"備用劇本 (站回 {fmt_px(broken)})"


def live_targets(branch: ScenarioBranch, price: float) -> List[float]:
    """畫圖當下再過一次方向防護：起點與現價都要在目標的正確一側（盤中現價已越過的目標不畫箭頭）。"""
    start = float(price) if branch.role == "PRIMARY" else float(branch.start_price)
    out = guard_targets(branch.target_prices, start, branch.rising)
    return guard_targets(out, float(price), branch.rising) if branch.role == "PRIMARY" else [
        t for t in out if (t > price) == branch.rising
    ]


def reached_marks(res: Any, close: float) -> Dict[float, str]:
    """已越過／已跌破的目標：多頭目標在現價下＝已達標；空頭目標在現價上＝▼已破。只標字，不畫箭頭。"""
    mode = str(getattr(res, "mode", ""))
    bear = mode == "IMPULSE_BEAR"
    if mode not in ("IMPULSE_BULL", "IMPULSE_BEAR"):
        return {}
    out: Dict[float, str] = {}
    for v in (getattr(res, "targets", None) or {}).values():
        if not v:
            continue
        v = float(v)
        if bear and v > close * _UP_GATE:
            out[v] = "▼已破"
        elif not bear and v < close * _DN_GATE:
            out[v] = "已達標"
    return out


def _major(res: Any, prefix: str) -> Optional[float]:
    for lab, p in getattr(res, "major_pivots", None) or []:
        if str(lab).startswith(prefix):
            return float(p.price)
    return None


def _get(d: Dict[str, float], *keys: str) -> Optional[float]:
    for k in keys:
        if d.get(k):
            return float(d[k])
    return None


def _between(v: Optional[float], lo: float, hi: float) -> bool:
    return v is not None and lo < v < hi


def _plan(pivot: float, source: str, inv: float, primary: ScenarioBranch, alternate: ScenarioBranch) -> DualScenarioPlan:
    return DualScenarioPlan(
        enabled=bool(primary.target_prices or alternate.target_prices),
        pivot_price=float(pivot), pivot_label=f"劇本分界 {fmt_px(pivot)}", pivot_source=source,
        hard_invalidation=float(inv), primary=primary, alternate=alternate,
    )


def _bull_w4(res: Any, close: float) -> Optional[DualScenarioPlan]:
    inv = getattr(res, "invalidation_price", None)
    if not inv:
        return None
    inv = float(inv)
    fibs, tg = dict(res.fib_levels or {}), dict(res.targets or {})
    w4 = getattr(res, "wave4_state", None)
    subs = [(lab, float(p.price)) for lab, p in (getattr(w4, "subs", None) or [])]
    lows = [px for lab, px in subs if lab in ("4-c", "4-e")]
    pivot, src = None, ""
    if w4 is not None and getattr(w4, "state", "") == "STATE_BROKEN":
        boundary = next((px for lab, px in reversed(subs) if "分界" in str(lab)), None)
        if boundary and inv < float(boundary) < close:
            pivot, src = float(boundary), "短線分界"
    for px in ([] if pivot is not None else reversed(lows)):
        if _between(px, inv, close):
            pivot, src = px, f"第4浪子浪低點（{'4-e' if px == dict(subs).get('4-e') else '4-c'}）"
            break
    p4 = _major(res, "(4)")
    if pivot is None and _between(p4, inv, close):
        pivot, src = float(p4), "第4浪低"
    if pivot is None and _between(getattr(res, "vol_support_price", None), inv, close):
        pivot, src = float(res.vol_support_price), f"60日爆量撐（{res.vol_support_date}）"
    w382 = _get(fibs, "W4回測 0.382")
    if pivot is None and _between(w382, inv, close):
        pivot, src = w382, "W4回測 0.382"
    if pivot is None:
        return None
    p3 = _major(res, "(3)")
    up_pool = [tg.get("4-b確認"), tg.get("三角噴出目標"), p3, tg.get("W5_0.618x"), tg.get("W5_1.00x")]
    up_pool += [v for k, v in tg.items() if str(k).startswith("W5_")]
    ups = guard_targets(up_pool, close, True)[:3]
    if w382 and pivot > w382 * 1.01:
        dn_pool = [w382]
    else:
        dn_pool = [_get(fibs, "W4回測 0.500"), dict(subs).get("4-a")]
    dns = guard_targets(dn_pool, pivot, False)[:1] or guard_targets([inv], pivot, False)
    prim = ScenarioBranch(
        "PRIMARY", f"主劇本 (守穩 {fmt_px(pivot)})",
        f"守穩 {fmt_px(pivot)}" + (f" → 上看 {' / '.join(fmt_px(t) for t in ups[:2])}" if ups else ""),
        close, ups, next_defense=pivot, arrow_color=PRIMARY_COL,
    )
    alt = ScenarioBranch(
        "ALTERNATE", f"備用劇本 (破 {fmt_px(pivot)})",
        f"收破 {fmt_px(pivot)}" + (f" → 下看 {fmt_px(dns[0])}" if dns else "") + f"；破 {fmt_px(inv)} 失效",
        pivot, dns, next_defense=inv, arrow_color=ALTERNATE_COL, rising=False,
    )
    return _plan(pivot, src, inv, prim, alt)


def _major_w2(res: Any, close: float) -> Optional[DualScenarioPlan]:
    fibs = dict(res.fib_levels or {})
    top = _get(fibs, "大浪(1)頂點 (1.00)", "大浪(I)頂點 (1.00)")
    if not top:
        for key, val in (getattr(res, "targets", None) or {}).items():
            if "大(1)" in str(key) and "頂" in str(key):
                top = float(val)
                break
    base = _get(fibs, "大浪(1)起點 (0.00)", "大浪(I)起點 (0.00)") or getattr(res, "invalidation_price", None)
    f618 = _get(fibs, "大浪(2)深回 (0.618)", "大浪(II)深回 (0.618)")
    if f618 is None:
        for key, val in fibs.items():
            if "0.618" in str(key):
                f618 = float(val)
                break
    if not (top and base and f618):
        return None
    base = float(base)
    f500 = None
    for key, val in fibs.items():
        if "0.500" in str(key):
            f500 = float(val)
            break
    f786 = top - 0.786 * (top - base)
    pivot, src = (f786, "大浪(II) 0.786") if f786 < close < f618 else (f618, "大浪(II) 0.618")
    ups = guard_targets([
        f500,
        _get(fibs, "大浪(2)中回 (0.500)", "大浪(II)中回 (0.500)"),
        _get(fibs, "大浪(2)淺回 (0.382)", "大浪(II)淺回 (0.382)"),
        top,
    ], close, True)[:3]
    dns = guard_targets([f786 if pivot == f618 else base, base], close, False)[:1]
    prim = ScenarioBranch("PRIMARY", f"主劇本 (守穩 {fmt_px(pivot)})",
                          f"守穩 {fmt_px(pivot)}" + (f" → 上看 {' / '.join(fmt_px(t) for t in ups[:2])}" if ups else ""),
                          close, ups, next_defense=pivot, arrow_color=PRIMARY_COL)
    alt = ScenarioBranch("ALTERNATE", f"備用劇本 (破 {fmt_px(pivot)})",
                         f"收破 {fmt_px(pivot)}" + (f" → 下看 {fmt_px(dns[0])}" if dns else "") + f"；破 {fmt_px(base)} 失效",
                         pivot, dns, next_defense=base, arrow_color=ALTERNATE_COL, rising=False)
    return _plan(pivot, src, base, prim, alt)


def _bounce(res: Any, close: float) -> Optional[DualScenarioPlan]:
    inv = getattr(res, "invalidation_price", None)
    fibs, tg = dict(res.fib_levels or {}), dict(res.targets or {})
    b618 = _get(fibs, "B回測 0.618")
    b_low = _major(res, "B")
    if not inv or b618 is None:
        return None
    inv = float(inv)
    if close >= b618:
        pivot, src = b618, "B回測 0.618（已站回）"
    elif b_low is not None and inv < b_low <= close:
        pivot, src = b_low, "B 波低點"
    else:
        return None
    a_high = _major(res, "A")
    c_ext = []
    for key, val in tg.items():
        if not str(key).startswith("C波_"):
            continue
        try:
            c_ext.append(float(val))
        except (TypeError, ValueError):
            continue
    pool = list(c_ext)
    if a_high and float(a_high) > close:
        pool.append(float(a_high))
    ups = guard_targets(pool, close, True)[:3]
    dns = guard_targets([inv], pivot, False)
    prim = ScenarioBranch("PRIMARY", f"主劇本 (守穩 {fmt_px(pivot)})",
                          f"守穩 {fmt_px(pivot)}" + (f" → 上看 {' / '.join(fmt_px(t) for t in ups[:2])}" if ups else ""),
                          close, ups, next_defense=pivot, arrow_color=PRIMARY_COL)
    break_px = b_low if b_low else pivot
    alt_txt = f"收破 B低 {fmt_px(break_px)} → 下看失效線 {fmt_px(inv)}"
    alt = ScenarioBranch("ALTERNATE", f"備用劇本 (收破 B低 {fmt_px(break_px)})",
                         alt_txt,
                         break_px, dns, next_defense=inv, arrow_color=ALTERNATE_COL, rising=False)
    return _plan(pivot, src, inv, prim, alt)


def _bear(res: Any, close: float) -> Optional[DualScenarioPlan]:
    inv = getattr(res, "invalidation_price", None)
    p3 = _major(res, "(3)")
    if not inv or p3 is None:
        return None
    inv = float(inv)
    fibs, tg = dict(res.fib_levels or {}), dict(res.targets or {})
    w382 = _get(fibs, "W4反彈壓 0.382")
    if close < p3:
        pivot, src = p3, "第 3 浪低（跌破後轉壓）"
    elif _between(w382, close, inv):
        pivot, src = w382, "W4反彈壓 0.382"
    else:
        pivot, src = p3, "第 3 浪低"
    dn_pool = [p3 if close > p3 else None] + sorted((float(v) for k, v in tg.items() if str(k).startswith("W5")), reverse=True)
    dns = guard_targets(dn_pool, close, False)[:3]
    press = inv if inv > close else pivot
    ups = guard_targets([w382, inv], press, True)[:2]
    prim = ScenarioBranch("PRIMARY", f"主劇本 (壓 {fmt_px(press)})",
                          f"反彈不過 {fmt_px(press)}" + (f" → 下看 {' / '.join(fmt_px(t) for t in dns[:2])}" if dns else "")
                          + (f"；跌破前低 {fmt_px(p3)} 是確認空頭第 5 浪，不是結構失效" if close < p3 else ""),
                          close, dns, next_defense=press, arrow_color=PRIMARY_COL, rising=False)
    alt = ScenarioBranch("ALTERNATE", f"備用劇本 (站回 {fmt_px(press)})",
                         f"帶量站回 {fmt_px(press)} 才算空頭化解",
                         press, ups, next_defense=inv, arrow_color=ALTERNATE_COL)
    return _plan(pivot, src, inv, prim, alt)


def build_dual_scenario(res: Any, close: float) -> Optional[DualScenarioPlan]:
    """四波型（多頭第4浪／大浪第2浪／底部A-B-C／空頭推動）出雙劇本；其他波型回 None 走原畫法。"""
    mode = str(getattr(res, "mode", ""))
    try:
        if mode == "IMPULSE_BULL":
            plan = _bull_w4(res, close)
        elif mode == "MAJOR_WAVE2_PULLBACK":
            plan = _major_w2(res, close)
        elif mode == "BOTTOM_ABC_BOUNCE":
            plan = _bounce(res, close)
        elif mode == "IMPULSE_BEAR":
            plan = _bear(res, close)
        else:
            plan = None
    except Exception:
        plan = None
    return plan if plan is not None and plan.enabled else None


def build_core_scenario(res: Any, close: float, scan: Optional[Dict[str, Any]] = None) -> Optional[DualScenarioPlan]:
    """核心型態、向下 A-B-C、楔形與貼軌。既有四種波型仍走 build_dual_scenario。"""
    mode = str(getattr(res, "mode", ""))
    if mode in ("IMPULSE_BULL", "IMPULSE_BEAR", "MAJOR_WAVE2_PULLBACK", "BOTTOM_ABC_BOUNCE"):
        return None
    scan = scan or {}
    primary = scan.get("primary") or {}
    code = str(primary.get("code") or "")
    wedge = code.startswith("WEDGE") or code.startswith("TRI_")
    box = code.startswith("BOX_")
    abc = getattr(res, "downward_abc", None)
    bull_abc = getattr(res, "bull_done_abc", None)
    if not (wedge or box or abc or bull_abc or code.startswith("BROKEN_") or code.startswith("V_")):
        return None
    try:
        inv = float(primary.get("invalidation_level") or getattr(res, "invalidation_price", None) or 0)
        start = float(primary.get("defense_level") or close)
        target = primary.get("target_1x")
        targets = [float(target)] if target else []
        if bull_abc and bull_abc.get("c_targets"):
            targets.extend(float(v) for v in bull_abc["c_targets"].values())
        if abc and abc.get("c_target"):
            targets.append(float(abc["c_target"]))
        rising = str(primary.get("direction") or "") != "bear" and not abc
        branch = ScenarioBranch("PRIMARY", code or "核心型態", "結構界線", start, guard_targets(targets, start, rising), inv or None, rising=rising)
        alt = ScenarioBranch("ALTERNATE", "貼軌失效", "收盤穿越失效線", inv or start, [], None, arrow_color=ALTERNATE_COL, rising=not rising)
        if inv <= 0:
            return None
        plan = _plan(start, code or mode or "core", inv, branch, alt)
        return plan if plan.enabled else None
    except (TypeError, ValueError):
        return None
