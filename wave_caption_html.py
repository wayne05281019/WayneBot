"""情境預估圖下 Telegram HTML 階梯說明（parse_mode=HTML）。

只組字、不改結構：關卡全取引擎既有欄（目標／費波／失效線／移動防守），爆量撐只在這裡併入顯示，
不寫回 fib_levels／targets／t1_levels。
"""
from __future__ import annotations

import html
import re
from typing import Any, List, Optional, Sequence, Tuple

from elliott_wave_engine import FOOTER, fmt_close, fmt_px

CAPTION_LIMIT = 1024
ENTRY_NOTE = "進場仍看高低卡買點"
_VOL_DEDUPE_PCT = 0.002
_MAX_LADDER = 12


def html_to_plain(text: str) -> str:
    return html.unescape(re.sub(r"</?(?:b|code|i)>", "", str(text or "")))


def _e(s: Any) -> str:
    return html.escape(str(s or ""), quote=False)


def ladder_items(
    res: Any, price: float, *, price_word: str = "當前收盤"
) -> List[Tuple[float, str, bool]]:
    """(價, 說明, 醒目) 由高到低；同價（顯示字相同）併說明，爆量撐離結構關卡 0.2% 內就讓位。"""
    from dual_scenario import reached_marks

    marks = reached_marks(res, float(price))
    struct: List[Tuple[float, str, bool]] = []
    for k, v in (getattr(res, "targets", None) or {}).items():
        if v:
            mk = marks.get(float(v))
            struct.append((float(v), f"{mk} {k}" if mk else str(k), False))
    for k, v in (getattr(res, "fib_levels", None) or {}).items():
        if v:
            struct.append((float(v), str(k), False))
    plan = getattr(res, "plan", None)
    if plan is not None and getattr(plan, "trail_stop", None):
        struct.append((float(plan.trail_stop), "原防守", False))
    dual = getattr(res, "dual_scenario", None)
    if dual is not None and getattr(dual, "enabled", False) and getattr(dual, "pivot_price", None):
        struct.append((float(dual.pivot_price), "劇本分界", True))
    inv = getattr(res, "invalidation_price", None)
    if inv:
        struct.append((float(inv), "結構失效線", False))
    vsp = getattr(res, "vol_support_price", None)
    if vsp and not any(abs(float(vsp) - v) <= max(abs(v), 1e-6) * _VOL_DEDUPE_PCT for v, _, _ in struct):
        word = "爆量撐" if float(vsp) <= float(price) else "爆量壓"
        struct.append((float(vsp), f"{word}（{getattr(res, 'vol_support_date', '')}）", False))
    struct.append((float(price), price_word, True))

    merged: List[List[Any]] = []
    for v, lab, hot in sorted(struct, key=lambda t: -t[0]):
        if merged and fmt_px(merged[-1][0]) == fmt_px(v):
            if lab not in merged[-1][1]:
                merged[-1][1].append(lab)
            merged[-1][2] = merged[-1][2] or hot
            if lab == price_word:
                merged[-1][0] = v
            continue
        merged.append([v, [lab], hot])
    return [(v, "／".join(labs), hot) for v, labs, hot in merged]


def _trim_ladder(items: List[Tuple[float, str, bool]], price: float, keep: int) -> List[Tuple[float, str, bool]]:
    """太長時先丟離現價最遠的非醒目關卡；醒目（現價／劇本分界）永遠保留。"""
    if len(items) <= keep:
        return items
    cold = sorted((t for t in items if not t[2]), key=lambda t: abs(t[0] - price))
    drop = {id(t) for t in cold[max(0, keep - sum(1 for t in items if t[2])):]}
    return [t for t in items if id(t) not in drop]


def _ladder_lines(items: Sequence[Tuple[float, str, bool]]) -> List[str]:
    w = max(len(fmt_px(v)) for v, _, _ in items)
    out = []
    for v, lab, hot in items:
        px = f"<code>{fmt_px(v).rjust(max(w, 6))}</code>"
        out.append(f"<b>{px} ── {_e(lab)} ◀</b>" if hot else f"{px} ── {_e(lab)}")
    return out


def _scenario_lines(res: Any) -> Tuple[str, str]:
    dual = getattr(res, "dual_scenario", None)
    if dual is not None and getattr(dual, "enabled", False):
        return str(dual.primary.condition_text or ""), str(dual.alternate.condition_text or "")
    plan = getattr(res, "plan", None)
    up = [ln for ln in (getattr(plan, "up_lines", None) or []) if ln != ENTRY_NOTE]
    dn = [ln for ln in (getattr(plan, "down_lines", None) or []) if ln != ENTRY_NOTE]
    main, alt = (up[0] if up else ""), (dn[0] if dn else "")
    if str(getattr(res, "mode", "")) == "IMPULSE_BEAR":
        main, alt = alt, main
    return main, alt


def regime_tag(res: Any) -> str:
    w4 = getattr(res, "wave4_state", None)
    if w4 is not None and getattr(w4, "label", ""):
        return str(w4.label)
    pat = getattr(res, "pattern", None)
    if pat and pat[0] is not None and getattr(pat[0], "label", ""):
        return str(pat[0].label)
    mf = getattr(res, "main_force", None)
    return str(getattr(mf, "tag", "") or "")


def build_wave_html_caption(
    sid: str,
    name: str,
    res: Any,
    *,
    price: float,
    chg_pct: float,
    vol_lots: Optional[float],
    price_word: str = "收盤",
    ladder_word: str = "當前收盤",
    head_note: str = "",
    limit: int = CAPTION_LIMIT,
) -> str:
    """回 ≤limit 字的 HTML caption；缺的選用欄直接略過，不留空欄。"""
    plan = getattr(res, "plan", None)
    badge = str(getattr(res, "title_badge", "") or "")
    reg = regime_tag(res)
    head = [f"<b>{_e(sid)} {_e(name)}｜波浪結構與雙劇本階梯</b>"]
    if head_note:
        head.append(_e(head_note))
    st = "｜".join(f"<code>{_e(x)}</code>" for x in (badge, reg) if x)
    if st:
        head.append(f"狀態：{st}")
    vol_txt = f"｜<code>{float(vol_lots):,.0f}</code> 張" if vol_lots else ""
    px_txt = f"{_e(price_word)} <code>{fmt_close(price)}</code> 元｜<code>{float(chg_pct):+.2f}%</code>{vol_txt}"
    period = str(getattr(plan, "period", "") or "")
    head.append(f"週期：<b>{_e(period)}</b>（{px_txt}）" if period else f"現價：{px_txt}")
    main, alt = _scenario_lines(res)
    tail: List[str] = []
    if main:
        tail.append(f"🟢 <b>主劇本</b>：{_e(main)}")
    if alt:
        tail.append(f"🟠 <b>備用劇本</b>：{_e(alt)}")
    protected: List[str] = []
    for raw in list(getattr(plan, "extra", None) or []):
        text = str(raw)
        if any(k in text for k in ("MA60", "季線", "Forward", "前瞻", "向上確認", "中線警戒", "最終失效", "護城河", "高估值")):
            protected.append(f"• {_e(text)}")
    tail.append(f"{_e(FOOTER)}｜{_e(ENTRY_NOTE)}")
    tail = protected + tail

    items = ladder_items(res, price, price_word=ladder_word)
    keep = _MAX_LADDER
    while True:
        cur = _trim_ladder(items, price, keep)
        text = "\n".join([*head, "<b>【關鍵價位階梯（由高至低）】</b>", *_ladder_lines(cur), *tail])
        if len(text) <= limit or keep <= 3:
            break
        keep -= 1
    while len(text) > limit and len(tail) > 1:
        foot = tail[-1]
        mid = tail[:-1]
        drop_at = next((i for i, line in enumerate(mid) if not line.startswith("• ")), None)
        if drop_at is None:
            break
        mid.pop(drop_at)
        tail = mid + [foot]
        text = "\n".join([*head, "<b>【關鍵價位階梯（由高至低）】</b>", *_ladder_lines(cur), *tail])
    return text
