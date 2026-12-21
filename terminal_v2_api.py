# -*- coding: utf-8 -*-
"""Phase 4B：/terminal-v2 唯讀 API、共用表現層與快取。

`build_presentation_model` 只吃 ChartPayload v2 字典、不依賴網頁框架或繪圖庫，
網頁與之後的靜態直式圖都從這裡 import，避免兩端各算一套價位文案。
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import re
import sqlite3
import struct
import threading
import time
from bisect import bisect_right
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

TAIPEI = timezone(timedelta(hours=8))
TF_ALLOWED = ("60m", "30m")
MODES = ("auto", "close")
PAYLOAD_TTL_S = 60.0
CLOSE_TTL_S = 300.0
SCANNER_TTL_S = 120.0
SCANNER_FAIL_TTL_S = 600.0
COLD_FETCH_TIMEOUT_S = 3.0
COLD_NEG_TTL_S = 60.0
CACHE_MAX_ITEMS = 48
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_FILES = {
    "terminal_v2.css": "text/css; charset=utf-8",
    "terminal_v2_canvas.js": "application/javascript; charset=utf-8",
    "terminal_v2_app.js": "application/javascript; charset=utf-8",
}
SCANNER_TABS = (
    ("WAVE_2_TO_3", "2轉3"),
    ("WAVE_4_TO_5", "4轉5延伸"),
    ("BOTTOM_REBOUND", "落底反彈"),
    ("BREAKOUT_READY", "準備突破"),
)
GUARDED_PRIMARIES = {"DISPOSITION_RANGE", "LIQUIDITY_FROZEN", "PARABOLIC_RUN", "EX_RIGHTS_RESET", "INSUFFICIENT_DATA"}
_SYMBOL_RE = re.compile(r"^[0-9A-Za-z]{2,8}$")
INDEX_NAMES = {"TWII": "加權指數", "OTC": "櫃買指數", "TWOII": "櫃買指數"}


# ---------------------------------------------------------------------------
# 快取：TTL + single-flight（同一鍵同時只算一次，其餘等結果）
# ---------------------------------------------------------------------------
class TTLSingleFlight:
    def __init__(self, max_items: int = CACHE_MAX_ITEMS) -> None:
        self._data: "OrderedDict[Any, Tuple[float, Any]]" = OrderedDict()
        self._locks: Dict[Any, threading.Lock] = {}
        self._guard = threading.Lock()
        self._max = int(max_items)
        self.compute_calls = 0

    def _peek(self, key: Any, ttl: float) -> Tuple[bool, Any]:
        with self._guard:
            hit = self._data.get(key)
            if hit is not None and time.monotonic() - hit[0] < ttl:
                self._data.move_to_end(key)
                return True, hit[1]
        return False, None

    def peek(self, key: Any, ttl: float) -> Tuple[bool, Any]:
        return self._peek(key, ttl)

    def put(self, key: Any, value: Any) -> None:
        with self._guard:
            self._data[key] = (time.monotonic(), value)
            self._data.move_to_end(key)
            while len(self._data) > self._max:
                old, _ = self._data.popitem(last=False)
                self._locks.pop(old, None)

    def get(self, key: Any, ttl: float, fn: Callable[[], Any]) -> Any:
        ok, value = self._peek(key, ttl)
        if ok:
            return value
        with self._guard:
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            ok, value = self._peek(key, ttl)
            if ok:
                return value
            self.compute_calls += 1
            value = fn()
            self.put(key, value)
            return value

    def clear(self) -> None:
        with self._guard:
            self._data.clear()
            self._locks.clear()
            self.compute_calls = 0


PAYLOAD_CACHE = TTLSingleFlight()
SCANNER_CACHE = TTLSingleFlight(max_items=8)
_MISC_CACHE = TTLSingleFlight(max_items=16)
_COLD_NEG: Dict[str, float] = {}
_COLD_LOCK = threading.Lock()
_SCAN_STATE: Dict[str, Any] = {"running": set(), "failed": {}}
_SCAN_LOCK = threading.Lock()


def _db_path() -> str:
    from config import get_db_path

    return str(get_db_path() or "")


def _ymd(value: Any) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())[:8]


def _num(value: Any) -> Optional[float]:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None


# ---------------------------------------------------------------------------
# 表現層
# ---------------------------------------------------------------------------
_NAME_ZH: Optional[Dict[str, str]] = None


def primary_name_zh(code: Any) -> str:
    """主判中文名。single_verdict 會連帶載入 chart_patterns→matplotlib.pyplot，
    表現層要能給靜態圖與網頁共用而不拖進繪圖庫，所以直接讀同一份 NAME_ZH 字面值。"""
    global _NAME_ZH
    if _NAME_ZH is None:
        import ast

        tree = ast.parse((Path(__file__).resolve().parent / "single_verdict.py").read_text(encoding="utf-8"))
        found: Dict[str, str] = {}
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "NAME_ZH" for t in node.targets):
                found = dict(ast.literal_eval(node.value))
                break
        _NAME_ZH = found
    key = str(code or "")
    return _NAME_ZH.get(key, key)


def _is_index(payload: Dict[str, Any]) -> bool:
    meta = payload.get("meta") or {}
    return bool(meta.get("is_index")) or str(meta.get("market") or "") == "index"


def fmt_px(value: Any, *, index: bool = False) -> str:
    px = _num(value)
    if px is None:
        return "—"
    if index:
        return f"{px:,.2f}"
    return f"{px:.2f}".rstrip("0").rstrip(".")


def fmt_pct(value: Optional[float]) -> str:
    if value is None:
        return "—"
    return f"{value:+.1f}%"


def _dist_pct(px: Optional[float], base: Optional[float]) -> Optional[float]:
    if px is None or base is None or base == 0:
        return None
    return round((float(px) / float(base) - 1.0) * 100.0, 2)


def _tick_size(price: float) -> float:
    from wave_price_basis import tw_tick_size

    return float(tw_tick_size(price))


def _limit_prices(ref: Optional[float], market: str) -> Tuple[Optional[float], Optional[float]]:
    """上市櫃 ±10% 漲跌停，依升降單位往內取整；興櫃與指數沒有漲跌停。"""
    if ref is None or ref <= 0 or market in ("emerging", "index", "EM", "INDEX"):
        return None, None
    from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

    def _snap(value: float, rounding: str) -> float:
        tick = Decimal(str(_tick_size(value)))
        units = (Decimal(str(value)) / tick).quantize(Decimal(1), rounding=rounding)
        return float(units * tick)

    up = _snap(round(ref * 1.1, 8), ROUND_FLOOR)
    down = _snap(round(ref * 0.9, 8), ROUND_CEILING)
    return up, down


def _last_bars(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    bars = payload.get("bars_daily") or []
    last = bars[-1] if bars else {}
    prev = bars[-2] if len(bars) >= 2 else {}
    return last, prev


def _quote_numbers(payload: Dict[str, Any]) -> Dict[str, Any]:
    last, prev = _last_bars(payload)
    raw_c = _num((last.get("ohlc_raw") or {}).get("c"))
    adj_c = _num((last.get("ohlc_adj") or {}).get("c"))
    adj_prev = _num((prev.get("ohlc_adj") or {}).get("c"))
    ref = None
    if raw_c is not None and adj_c and adj_prev:
        # 參考價換到當期原始口徑，除權息當天的漲跌才不會把配息算成跌幅。
        ref = raw_c * adj_prev / adj_c
    change = None if ref is None or raw_c is None else raw_c - ref
    pct = None if ref in (None, 0) or change is None else change / ref * 100.0
    return {"price_raw": raw_c, "price_adj": adj_c, "ref_raw": ref, "change": change, "change_pct": pct}


def _badges(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    meta = payload.get("meta") or {}
    verdict = payload.get("verdict") or {}
    out: List[Dict[str, Any]] = []
    disp = meta.get("disposition_info") or {}
    if meta.get("is_disposition"):
        span = f"{_ymd(disp.get('start_date'))[4:]}～{_ymd(disp.get('end_date'))[4:]}" if disp.get("start_date") else ""
        minutes = disp.get("match_interval_min")
        label = "處置" + (f" {minutes} 分盤" if minutes else "") + (f" {span}" if span else "")
        out.append({"code": "disposition", "label": label.strip(), "level": "stop"})
    if meta.get("is_liquidity_frozen"):
        out.append({"code": "liquidity_frozen", "label": "興櫃凍結", "level": "stop"})
    if meta.get("in_fill_window"):
        out.append({"code": "fill_window", "label": "除權息填息窗", "level": "caution"})
    if meta.get("high_vol_reversal_recheck") or verdict.get("high_vol_reversal_recheck") or any(
        a.get("code") == "high_vol_reversal_recheck" for a in meta.get("freshness_alerts") or []
    ):
        out.append({"code": "high_vol_reversal_recheck", "label": "爆量長黑警戒", "level": "caution"})
    if str(verdict.get("primary_code") or "") == "PARABOLIC_RUN" or "parabolic_exhaust_warn" in (verdict.get("secondary_flags") or []):
        out.append({"code": "high_deviation", "label": "高乖離轉黑", "level": "caution"})
    return out


def _regime(payload: Dict[str, Any]) -> Dict[str, Any]:
    ctx = (payload.get("meta") or {}).get("market_regime_context") or {}
    twii = str(ctx.get("twii_regime") or "")
    sox = str(ctx.get("us_sox_night_flag") or "")
    direction = (payload.get("verdict") or {}).get("direction")
    headwind = bool(ctx.get("headwind_warning")) and direction in ("bull", "both") and not _is_index(payload)
    parts = []
    if twii and not _is_index(payload):
        parts.append("加權" + {"bear": "偏空", "bull": "偏多"}.get(twii, "盤整"))
    if sox:
        parts.append("費半" + ("偏弱" if sox == "headwind" else "偏強" if sox == "tailwind" else "持平"))
    return {
        "twii_regime": twii or None,
        "sox_flag": sox or None,
        "headwind": headwind,
        "label": "・".join(parts) if parts else "大盤資料缺",
        "level": "caution" if headwind else "neutral",
        "as_of": ctx.get("as_of"),
    }


def _alt_names(payload: Dict[str, Any], limit: int = 2) -> List[Dict[str, Any]]:
    rows = []
    for alt in ((payload.get("verdict") or {}).get("alternatives") or [])[:limit]:
        code = str(alt.get("code") or "")
        rows.append({
            "code": code,
            "name": primary_name_zh(code),
            "direction": alt.get("direction"),
            "role": alt.get("role"),
            "reason": alt.get("reason"),
        })
    return rows


def _regime_banner(payload: Dict[str, Any], regime: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    meta = payload.get("meta") or {}
    verdict = payload.get("verdict") or {}
    levels = payload.get("levels") or {}
    primary = str(verdict.get("primary_code") or "")
    index = _is_index(payload)
    banner = None
    if meta.get("is_disposition"):
        banner = {
            "code": "disposition",
            "level": "stop",
            "title": "處置分盤",
            "honesty": "禁判主力・停用常規量比",
        }
    elif meta.get("is_liquidity_frozen"):
        banner = {"code": "liquidity_frozen", "level": "stop", "title": "興櫃流動性凍結", "honesty": "禁判主力・停用常規量比"}
    elif primary == "PARABOLIC_RUN" or "parabolic_exhaust_warn" in (verdict.get("secondary_flags") or []):
        banner = {"code": "high_deviation", "level": "caution", "title": "高乖離轉黑警戒", "honesty": str(verdict.get("risk_note") or "高乖離不追高")}
    elif regime.get("headwind"):
        banner = {"code": "market_headwind", "level": "caution", "title": "大盤逆風", "honesty": regime.get("label")}
    elif not index and verdict.get("direction") == "bear" and regime.get("twii_regime"):
        banner = {"code": "market_context", "level": "neutral", "title": "市場環境", "honesty": regime["label"]}
    if banner is None:
        return None
    ref = None
    if primary in GUARDED_PRIMARIES and primary != "LIQUIDITY_FROZEN" and not meta.get("is_liquidity_frozen"):
        alts = [] if meta.get("is_disposition") else _alt_names(payload, limit=1)
        anchors = ((payload.get("anchors_vs_view_extremes") or {}).get("structural_anchors") or {})
        lo = _num((anchors.get("low") or {}).get("price"))
        hi = _num((anchors.get("high") or {}).get("price"))
        defense = _num(levels.get("defense_px"))
        alt_text = alts[0]["name"] if alts else "區間"
        text = f"底層結構參考：{alt_text}"
        if defense is not None and lo is not None:
            text += f"・防守 {fmt_px(defense, index=index)}／錨低 {fmt_px(lo, index=index)}"
        context = payload.get("wave_context") or verdict.get("wave_context") or {}
        note = payload.get("wave_anchor_note") or (context.get("wave_anchor_note") if isinstance(context, dict) else context)
        if meta.get("is_disposition") and isinstance(note, str) and note:
            legs = re.search(r"第4浪錨點 ([\d.]+)，近端次低 ([\d.]+)，.*?腿長為 ([\d.]+)。.*?腿為 ([\d.]+)。", note)
            if legs:
                low, higher, upper, base = map(lambda n: fmt_px(n, index=index), legs.groups())
                note = f"五浪 {low}→{base}／{higher}→{upper}"
            text = "底層結構參考：" + note
        ref = {
            "alt": alts[0] if alts else None,
            "defense_px": defense,
            "anchor_low": lo,
            "anchor_high": hi,
            "text": text,
        }
    banner["underlying_structure_ref"] = ref
    return banner


def _three_lines(payload: Dict[str, Any], close_adj: Optional[float]) -> Dict[str, Any]:
    meta = payload.get("meta") or {}
    levels = payload.get("levels") or {}
    verdict = payload.get("verdict") or {}
    index = _is_index(payload)
    fill = bool(meta.get("in_fill_window"))
    direction = str(verdict.get("direction") or "") or None
    defense = _num(levels.get("defense_px"))
    invalidation = _num(levels.get("invalidation_px"))
    confirm = _num(levels.get("confirm_px"))
    raw_of = {
        "defense": _num(levels.get("defense_raw")),
        "invalidation": _num(levels.get("invalidation_raw")),
        "confirm": _num(levels.get("confirm_raw")),
    }
    same = defense is not None and invalidation is not None and abs(defense - invalidation) < 1e-9
    distances = _line_state(close_adj, {**levels, "direction": direction})[1]

    def _row(key: str, label: str, px: Optional[float], note: str) -> Dict[str, Any]:
        raw = raw_of.get(key) if fill else None
        show_raw = raw is not None and px is not None and abs(raw - px) > 1e-9
        return {
            "key": key,
            "label": label,
            "px_adj": px,
            "px_raw": raw if show_raw else None,
            "px_text": fmt_px(px, index=index),
            "raw_text": f"原{fmt_px(raw, index=index)}" if show_raw else None,
            "dist_pct": _dist_pct(px, close_adj),
            "dist_text": fmt_pct(_dist_pct(px, close_adj)),
            "distance_text": distances.get(key, "—"),
            "note": note,
        }

    rows = []
    if confirm is not None:
        rows.append(_row("confirm", "確認", confirm, str(levels.get("next_stage") or levels.get("confirm_reason") or "站穩升格")))
    if same:
        merged = _row("defense", "防守=失效", defense, "同價結構界線")
        merged["key"] = "defense_invalidation"
        merged["merged_text"] = f"防守=失效 {fmt_px(defense, index=index)}"
        rows.append(merged)
    else:
        if defense is not None:
            rows.append(_row("defense", "防守", defense, "第一防守"))
        if invalidation is not None:
            rows.append(_row("invalidation", "失效", invalidation, "結構失效"))
    equal_basis = fill and any(v is not None for v in raw_of.values()) and not any(r["raw_text"] for r in rows)
    return {
        "direction": direction,
        "confirm_raw": raw_of["confirm"],
        "defense_equals_invalidation": bool(same),
        "rows": rows,
        "dual_basis": fill,
        "dual_basis_note": "當期還原=原始" if equal_basis else ("還原價／原始價並列" if fill else None),
        "trigger_mode": levels.get("trigger_mode"),
    }


def _targets_view(payload: Dict[str, Any], price_adj: Optional[float]) -> Dict[str, Any]:
    levels = payload.get("levels") or {}
    verdict = payload.get("verdict") or {}
    index = _is_index(payload)
    bear = str(verdict.get("direction") or "") == "bear"
    rows = []
    for item in levels.get("targets") or []:
        target = _num(item.get("target_px"))
        linear = _num(item.get("linear_target"))
        log = _num(item.get("log_target"))
        start = _num(item.get("wave_start_px"))
        end = _num(item.get("wave_end_px"))
        leg = None
        if start and end:
            leg = abs(end - start) / min(abs(start), abs(end))
        dual_track = bool(log is not None and linear is not None and leg is not None and leg >= 0.40 and abs(log - linear) > 1e-9)
        status = str(item.get("status") or "open")
        if target is not None and price_adj is not None:
            if (not bear and target <= price_adj) or (bear and target >= price_adj):
                status = "reached"
        rr = _num(item.get("rr_ratio"))
        ratio = _num(item.get("ratio"))
        family = str(item.get("method_family") or "")
        family = {"swing_equal": "波段等長", "w5_equal": "五浪等長", "w3_extension": "三浪延伸",
                  "abc_equal": "修正等長"}.get(family, family if re.search("[一-鿿]", family) else "波段推估")
        anchor = f"{family} {ratio:g}倍" if ratio is not None else family
        if start is not None and end is not None:
            anchor += f"（{fmt_px(start, index=index)}→{fmt_px(end, index=index)}）"
        rows.append({
            "label": f"T{len(rows) + 1}",
            "target_px": target,
            "px_text": fmt_px(target, index=index),
            "linear_px": linear,
            "log_px": log if dual_track else None,
            "linear_text": fmt_px(linear, index=index),
            "log_text": fmt_px(log, index=index) if dual_track else None,
            "dual_track": dual_track,
            "rr": rr,
            "rr_text": f"{rr:.2f}" if rr is not None else "—",
            "status": status,
            "status_text": "已達標" if status == "reached" else "未達",
            "dist_pct": _dist_pct(target, price_adj),
            "anchor_note": anchor.strip(),
        })
    return {
        "rows": rows,
        "empty_text": None if rows else "目前無可用目標價",
        "suppressed_reason": levels.get("targets_suppressed_reason"),
        "basis": levels.get("targets_basis") or "adj",
        "rr_note": "保守 R/R＝目標距離÷失效距離",
    }


def _bear_hold(payload, price_adj):
    verdict, levels = payload.get("verdict") or {}, payload.get("levels") or {}
    confirm, defense = _num(levels.get("confirm_px")), _num(levels.get("defense_px"))
    if confirm and defense and (verdict.get("match_status") == "confirmed" or (price_adj and price_adj < confirm)):
        index = _is_index(payload)
        return f"已破確認價 {fmt_px(confirm, index=index)}，守壓力 {fmt_px(defense, index=index)} 下維持空方防守"
    return None


def _scenarios(payload: Dict[str, Any], lines: Dict[str, Any], targets: Dict[str, Any]) -> Dict[str, Any]:
    levels = payload.get("levels") or {}
    verdict = payload.get("verdict") or {}
    dual = payload.get("dual_scenarios") or {}
    index = _is_index(payload)
    defense = _num(levels.get("defense_px"))
    invalidation = _num(levels.get("invalidation_px"))
    confirm = _num(levels.get("confirm_px"))
    bear = str(verdict.get("direction") or "") == "bear"
    suppressed = dual.get("suppressed_reason") or levels.get("targets_suppressed_reason")
    open_targets = [r for r in targets.get("rows") or [] if r.get("status") != "reached"]
    nxt = open_targets[0]["px_text"] if open_targets else None
    confirmed = _bear_hold(payload, _quote_numbers(payload)["price_adj"]) if bear else None
    if (suppressed and not confirmed) or defense is None:
        reason = {"liquidity_frozen": "流動性凍結"}.get(str(suppressed or "").lower(), "缺結構價位")
        return {"lines": [f"暫不給條件劇本（{reason}）", "等待結構與量能恢復可判讀"], "suppressed_reason": suppressed}
    fx = lambda v: fmt_px(v, index=index)  # noqa: E731
    if bear:
        first = confirmed or f"壓在 {fx(defense)} 之下 → 觀察 {fx(confirm) if confirm is not None else (nxt or '下一支撐')}"
        second = f"收上 {fx(invalidation)} → 空方結構失效，轉看多方重估"
    else:
        hold_to = fx(confirm) if confirm is not None else (nxt or "上方壓力")
        first = f"守住 {fx(defense)} → 觀察 {hold_to}"
        below = None
        for row in payload.get("support_ladder") or []:
            px = _num(row.get("price"))
            if px is not None and invalidation is not None and px < invalidation - 1e-9:
                below = px
                break
        second = f"收破 {fx(invalidation)} → 轉看 {fx(below) if below is not None else '下一層支撐重估'}"
    return {"lines": [first, second], "suppressed_reason": None}


def _discipline(payload: Dict[str, Any], price_adj: Optional[float]) -> Dict[str, Any]:
    meta = payload.get("meta") or {}
    verdict = payload.get("verdict") or {}
    levels = payload.get("levels") or {}
    index = _is_index(payload)
    fx = lambda v: fmt_px(v, index=index)  # noqa: E731
    defense = _num(levels.get("defense_px"))
    invalidation = _num(levels.get("invalidation_px"))
    confirm = _num(levels.get("confirm_px"))
    direction = str(verdict.get("direction") or "")
    if meta.get("is_liquidity_frozen"):
        return {"text": "流動性凍結：不進場，只觀察成交恢復", "level": "stop"}
    if price_adj is not None and invalidation is not None:
        broken = (direction == "bear" and price_adj > invalidation) or (direction != "bear" and price_adj < invalidation)
        if broken:
            return {"text": f"已越過失效 {fx(invalidation)}：結構作廢，不加碼", "level": "stop"}
    if meta.get("is_disposition"):
        guard = f"只看防守 {fx(defense)} 守不守" if defense is not None else "只觀察"
        return {"text": f"處置分盤：{guard}，不追價", "level": "caution"}
    if direction == "bear":
        confirmed = _bear_hold(payload, price_adj)
        if confirmed:
            return {"text": confirmed, "level": "caution"}
        hold = f"站回 {fx(defense)} 前不做多" if defense is not None else "不做多"
        tail = f"，收破 {fx(confirm)} 確認轉弱" if confirm is not None else ""
        return {"text": hold + tail, "level": "caution"}
    if verdict.get("launch_allowed") and confirm is not None and defense is not None:
        return {"text": f"站穩 {fx(confirm)} 才執行，跌破 {fx(defense)} 停損", "level": "action"}
    if confirm is not None and defense is not None:
        return {"text": f"等待：站穩 {fx(confirm)} 升格，失守 {fx(defense)} 轉弱", "level": "neutral"}
    if defense is not None:
        return {"text": f"觀察：守住 {fx(defense)} 前不動作", "level": "neutral"}
    return {"text": "資料不足：不動作", "level": "neutral"}


_REASON_ZH = {
    "break_or_regime": "突破或制度切換",
    "post_break_released": "破位後釋放",
    "reverse_risk_release": "反向風險釋放",
}


def _quick_read(payload: Dict[str, Any]) -> Dict[str, Any]:
    verdict = payload.get("verdict") or {}
    prev = verdict.get("prev_day_primary")
    now_name = verdict.get("primary_name_zh") or primary_name_zh(verdict.get("primary_code"))
    reason = verdict.get("state_change_reason")
    prev_name = primary_name_zh(prev) if prev else "—"
    text = f"昨 {prev_name} → 今 {now_name}"
    if reason:
        text += f"（{_REASON_ZH.get(str(reason), '結構更新')}）"
    return {"text": text, "prev": prev, "now": verdict.get("primary_code"), "reason": reason}


def _health_warnings(payload: Dict[str, Any], intraday_status: Optional[str]) -> List[Dict[str, Any]]:
    meta = payload.get("meta") or {}
    macro = payload.get("macro_weekly_levels") or {}
    intra = meta.get("intraday_availability") or {}
    out: List[Dict[str, Any]] = []
    if intra and not intra.get("intraday_vol_reliable", True):
        note = str(intra.get("vol_coverage_note") or "分 K 量不可靠").replace("vr5/vr20", "五／二十日量比")
        out.append({"code": "intraday_vol_unreliable", "text": note})
    if intraday_status in ("missing", "unavailable_frozen", "stale_prev_day"):
        text = {
            "missing": "分 K 缺資料，不以日 K 充數",
            "unavailable_frozen": "凍結或興櫃無分 K 來源",
            "stale_prev_day": "分 K 只到前一交易日",
        }[intraday_status]
        out.append({"code": f"intraday_{intraday_status}", "text": text})
    if macro.get("is_truncated_history"):
        out.append({"code": "truncated_history", "text": f"歷史自 {macro.get('history_start') or '—'} 起，長期結構可能不完整"})
    if str(meta.get("data_status") or "complete") != "complete":
        out.append({"code": "data_partial", "text": "資料不完整，部分欄位缺"})
    for alert in meta.get("freshness_alerts") or []:
        code = str(alert.get("code") or "")
        if code == "intraday_vol_low_coverage":
            continue
        if alert.get("recheck_required"):
            reason = {"high_vol_reversal_recheck": "爆量長黑", "stale_daily": "日線落後"}.get(code, "行情異動")
            out.append({"code": code, "text": "盤後需重新覆核：" + reason})
    return out


_K_NAMES = {
    "REGULAR": "一般線", "UPPER_WICK": "上影線", "LOWER_WICK": "下影線",
    "STRONG_BLACK": "強勢長黑", "STRONG_RED": "強勢長紅", "LONG_BLACK": "長黑", "LONG_RED": "長紅",
    "DISPOSITION_BAR": "處置分盤", "LIQUIDITY_FROZEN": "流動凍結", "EX_RIGHTS_FILL": "填息中",
    "EX_RIGHTS_GAP": "除權息缺口", "EMERGING_AVG_ONLY": "僅有均價", "POST_DISPOSITION_TURNOVER": "解禁換手",
    "locked_up": "漲停", "locked_dn": "跌停",
}


def _mtf_cells(payload: Dict[str, Any], sector_rank: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    verdict = payload.get("verdict") or {}
    meta = payload.get("meta") or {}
    last, _ = _last_bars(payload)
    frozen = bool(meta.get("is_liquidity_frozen"))
    disp = bool(meta.get("is_disposition"))
    mtf = verdict.get("mtf_resonance")
    mtf_text = {"aligned": "共振", "conflict": "衝突", "unavailable": "缺分K"}.get(str(mtf or ""), "未判")
    reliable = bool(last.get("vol_reliable")) and not frozen and not disp
    vr5 = _num(last.get("vr5"))
    vol_text = f"{vr5:.2f} 倍" if reliable and vr5 is not None else "不可靠"
    notes = {"candidate_unconfirmed": "候選未確認", "no_direction": "無明確方向", "neutral_both": "雙向待變",
             "directional": "方向明確", "liquidity_frozen": "流動性凍結"}
    rank_text = "—"
    if sector_rank and sector_rank.get("stale"):
        rank_text = "資金表過期"
    elif sector_rank and sector_rank.get("rank") is not None:
        rank_text = f"第 {sector_rank['rank']} 名"
    return [
        {"key": "mtf", "label": "跨週期", "value": mtf_text, "note": notes.get(verdict.get("mtf_reason"))},
        {"key": "naked_k", "label": "裸K", "value": _K_NAMES.get(last.get("naked_k_tag"), "未判"), "note": None},
        {"key": "volume", "label": "五日量比" if reliable else "有效量能", "value": vol_text, "reliable": reliable},
        {"key": "sector", "label": "產業資金", "value": rank_text, "note": (sector_rank or {}).get("sector")},
    ]


def _ladder_preview(rows, close, index):
    if not close:
        return []
    prices = {_num(r.get("price")) for r in rows}
    nearest = sorted((p for p in prices if p and p > 0), key=lambda p: (abs(p - close), p))[:3]
    return [{"px_text": fmt_px(p, index=index), "role": "壓力" if p > close else "支撐" if p < close else "平價"}
            for p in nearest]


def build_presentation_model(
    payload: Dict[str, Any],
    *,
    quote_mode: str = "close_fixed",
    quote_ts: Optional[str] = None,
    intraday_status: Optional[str] = None,
    sector_rank: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """ChartPayload v2 → 終端／靜態圖共用的表現物件。只讀不改 payload。"""
    meta = payload.get("meta") or {}
    verdict = payload.get("verdict") or {}
    index = _is_index(payload)
    market = str(meta.get("market") or "")
    quote = _quote_numbers(payload)
    up, down = _limit_prices(quote["ref_raw"], market)
    regime = _regime(payload)
    lines = _three_lines(payload, quote["price_adj"])
    targets = _targets_view(payload, quote["price_adj"])
    last, _ = _last_bars(payload)
    close_time = " 15:00" if market == "emerging" else " 13:30"
    ts = quote_ts or (str(last.get("timestamp") or meta.get("as_of_date") or "") + (close_time if quote_mode == "close_fixed" else ""))
    header = {
        "symbol": meta.get("symbol"),
        "name": INDEX_NAMES.get(meta.get("symbol"), meta.get("name") if meta.get("name") != meta.get("symbol") else ""),
        "market": market,
        "is_index": index,
        "price_raw": quote["price_raw"],
        "price_text": fmt_px(quote["price_raw"], index=index),
        "volume": last.get("volume"),
        "naked_k_text": _K_NAMES.get(last.get("naked_k_tag"), "未判"),
        "change": quote["change"],
        "change_text": "—" if quote["change"] is None else (("+" if quote["change"] >= 0 else "") + fmt_px(quote["change"], index=index)),
        "change_pct": None if quote["change_pct"] is None else round(quote["change_pct"], 2),
        "change_pct_text": fmt_pct(quote["change_pct"]),
        "limit_up": up,
        "limit_down": down,
        "limit_up_text": fmt_px(up) if up is not None else None,
        "limit_down_text": fmt_px(down) if down is not None else None,
        "at_limit": bool(quote["price_raw"] is not None and ((up is not None and quote["price_raw"] >= up - 1e-9) or (down is not None and quote["price_raw"] <= down + 1e-9))),
        "badges": _badges(payload),
        "quote_mode": quote_mode,
        "quote_ts": ts.strip(),
        "market_regime": regime,
        "as_of_date": meta.get("as_of_date"),
    }
    return {
        "schema": "presentation.v1",
        "header": header,
        "regime_banner": _regime_banner(payload, regime),
        "quick_read": _quick_read(payload),
        "discipline_1line": _discipline(payload, quote["price_adj"]),
        "verdict": {
            "primary_code": verdict.get("primary_code"),
            "primary_name_zh": verdict.get("primary_name_zh"),
            "direction": verdict.get("direction"),
            "match_status": verdict.get("match_status"),
            "launch_allowed": bool(verdict.get("launch_allowed")),
        },
        "three_lines": lines,
        "targets_view": targets,
        "conditional_scenarios": _scenarios(payload, lines, targets),
        "scenario_tones": ["down", "up"] if verdict.get("direction") == "bear" else ["up", "down"],
        "ladder_preview": _ladder_preview(payload.get("support_ladder") or [], quote["price_adj"], index),
        "support_ladder": [
            {
                "price": _num(r.get("price")),
                "px_text": fmt_px(r.get("price"), index=index),
                "label": r.get("label"),
                "role": r.get("role"),
                "date": r.get("date"),
                "basis": r.get("price_basis"),
                "dist_text": fmt_pct(_dist_pct(_num(r.get("price")), quote["price_adj"])),
            }
            for r in payload.get("support_ladder") or []
        ],
        "status_cells": _mtf_cells(payload, sector_rank),
        "alternatives": _alt_names(payload, limit=2),
        "elim_rows": [
            {
                "code": r.get("code"),
                "name": r.get("name"),
                "direction": r.get("direction"),
                "reject_reasons": [{"unconfirmed": "未確認", "volume": "量能不足", "not_primary": "非主判",
                                    "position": "位置不符", "direction": "方向不符"}.get(reason, reason if re.search("[一-鿿]", reason) else "條件未符")
                                   for reason in r.get("reject_reasons") or []],
            }
            for r in verdict.get("elim_rows") or []
        ],
        "health_warnings": _health_warnings(payload, intraday_status),
        "show_order_book": quote_mode == "intraday_live",
        "overlays": _overlays(payload),
    }


def _ma(values: Sequence[Optional[float]], n: int) -> List[Optional[float]]:
    out: List[Optional[float]] = []
    window: List[float] = []
    total = 0.0
    for value in values:
        if value is None:
            window, total = [], 0.0
            out.append(None)
            continue
        window.append(value)
        total += value
        if len(window) > n:
            total -= window.pop(0)
        out.append(round(total / n, 4) if len(window) == n else None)
    return out


def _overlays(payload: Dict[str, Any]) -> Dict[str, Any]:
    closes = [_num((b.get("ohlc_adj") or {}).get("c")) for b in payload.get("bars_daily") or []]
    spikes = [
        {"price": _num(r.get("price")), "date": r.get("date"), "label": r.get("label")}
        for r in payload.get("support_ladder") or []
        if "gigavol" in str(r.get("source") or "")
    ]
    fib = [
        {"low": _num(z.get("zone_low")), "high": _num(z.get("zone_high")), "label": "／".join(z.get("sources") or [])}
        for z in (payload.get("levels") or {}).get("confluence_zones") or []
    ]
    return {"ma20": _ma(closes, 20), "ma60": _ma(closes, 60), "volume_spike_levels": spikes, "fib_zones": fib}


# ---------------------------------------------------------------------------
# 分 K 狀態、冷門股有界補抓
# ---------------------------------------------------------------------------
def intraday_status_of(payload: Dict[str, Any], tf: str) -> Tuple[str, Optional[str]]:
    meta = payload.get("meta") or {}
    intra = meta.get("intraday_availability") or {}
    bars = payload.get(f"bars_{tf}") or []
    last_day = _ymd(bars[-1].get("trade_date")) if bars else None
    if meta.get("is_liquidity_frozen") or str(intra.get("missing_reason") or "") == "emerging_no_minute_source":
        return "unavailable_frozen", last_day
    if not bars:
        return "missing", None
    as_of = _ymd(meta.get("latest_daily_date") or meta.get("as_of_date"))
    if last_day and as_of and last_day < as_of:
        return "stale_prev_day", last_day
    if str(intra.get(tf) or "") == "partial":
        return "partial_today", last_day
    return "ok", last_day


def _prefetched(db_path: str, as_of: str) -> set:
    def _load() -> set:
        from intraday_coverage import CORE_SIDS, KEEP_SIDS, scanner_top10_from_snapshots

        names = set(CORE_SIDS) | set(KEEP_SIDS)
        try:
            names |= set(scanner_top10_from_snapshots(db_path, as_of))
        except Exception:
            logger.warning("terminal-v2 讀選股快照失敗，只用核心名單")
        return names

    return _MISC_CACHE.get(("prefetched", db_path, as_of), 300.0, _load)


def _cold_fetch_minutes(symbol: str, db_path: str, as_of: str, timeout_s: float = COLD_FETCH_TIMEOUT_S) -> bool:
    """冷門股只檢查排程是否已補齊歷史，禁止由 HTTP 觸發寫庫。"""
    now = time.monotonic()
    with _COLD_LOCK:
        until = _COLD_NEG.get(symbol)
        if until and until > now:
            return False
        if len(_COLD_NEG) >= 256:
            _COLD_NEG.pop(next(iter(_COLD_NEG)))
        _COLD_NEG[symbol] = now + COLD_NEG_TTL_S
    try:
        with _read(db_path, timeout=min(0.25, timeout_s)) as con:
            return bool(_row(con, "SELECT 1 FROM minute_bars WHERE stock_id=? AND ts BETWEEN ? AND ? LIMIT 1",
                             symbol, as_of + "0900", as_of + "1500"))
    except sqlite3.Error:
        return False


def _latest_date(db_path: str) -> str:
    if not db_path or not Path(db_path).is_file():
        raise sqlite3.OperationalError("行情庫尚未就緒")

    def _load() -> str:
        from setup_scanner import latest_complete_date

        return _ymd(latest_complete_date(db_path) or "")

    return _MISC_CACHE.get(("latest", db_path), 60.0, _load)


def _session_open(now: datetime) -> bool:
    local = now.astimezone(TAIPEI)
    if local.weekday() >= 5:
        return False
    minutes = local.hour * 60 + local.minute
    return 9 * 60 <= minutes <= 13 * 60 + 30


def _sanitize(payload: Dict[str, Any], tf: str, as_of: str) -> Dict[str, Any]:
    out = dict(payload)
    other = "30m" if tf == "60m" else "60m"
    out[f"bars_{other}"] = []
    out["omitted_minute_tf"] = other
    # 收盤定格只看 as_of 當日以前的分 K，隔日盤前或盤中資料一律切掉。
    out[f"bars_{tf}"] = [b for b in payload.get(f"bars_{tf}") or [] if _ymd(b.get("trade_date")) <= as_of]
    return out


def _build_payload(symbol: str, as_of: str, db_path: str) -> Dict[str, Any]:
    from chart_payload_v2 import build_chart_payload_v2

    return build_chart_payload_v2(symbol, as_of, db_path=db_path)


def chart_payload_view(
    symbol: str,
    tf: str = "60m",
    mode: str = "auto",
    *,
    as_of: Optional[str] = None,
    db_path: Optional[str] = None,
    now: Optional[datetime] = None,
    builder: Optional[Callable[[str, str, str], Dict[str, Any]]] = None,
    cold_fetch: Optional[Callable[[str, str, str], bool]] = None,
) -> Tuple[int, Dict[str, Any]]:
    sid = str(symbol or "").strip().upper()
    if not _SYMBOL_RE.match(sid):
        return 400, {"error": "bad_symbol"}
    tf = tf if tf in TF_ALLOWED else "60m"
    mode = mode if mode in MODES else "auto"
    path = db_path or _db_path()
    if not path or not Path(path).exists():
        return 503, {"error": "db_unavailable"}
    day = _ymd(as_of) or _latest_date(path)
    build = builder or _build_payload
    clock = now or datetime.now(TAIPEI)
    ttl = CLOSE_TTL_S if mode == "close" else PAYLOAD_TTL_S
    key = (sid, day, path)
    try:
        payload = PAYLOAD_CACHE.get(key, ttl, lambda: build(sid, day, path))
    except Exception:
        logger.exception("terminal-v2 payload 失敗 sid=%s", sid)
        return 500, {"error": "payload_failed"}
    meta = payload.get("meta") or {}
    if not payload.get("bars_daily"):
        return 404, {"error": "no_data", "symbol": sid}
    status, status_day = intraday_status_of(payload, tf)
    cold_tried = False
    if status == "missing" and not _is_index(payload) and sid not in _prefetched(path, day):
        cold_tried = True
        fetch = cold_fetch or _cold_fetch_minutes
        if fetch(sid, path, day):
            payload = build(sid, day, path)
            PAYLOAD_CACHE.put(key, payload)
            status, status_day = intraday_status_of(payload, tf)
    live = mode == "auto" and _session_open(clock) and _ymd(clock.astimezone(TAIPEI).strftime("%Y%m%d")) == _ymd(meta.get("latest_daily_date"))
    quote_mode = "intraday_live" if live else "close_fixed"
    view = _sanitize(payload, tf, _ymd(meta.get("as_of_date")) or day)
    sector = _sector_rank(path, day, sid)
    presentation = build_presentation_model(view, quote_mode=quote_mode, intraday_status=status, sector_rank=sector)
    if not builder:
        raw = view["bars_daily"][-1]["ohlc_raw"]
        market = {"index": "INDEX", "emerging": "EM"}.get(meta.get("market"), "TWSE")
        presentation["ranges"] = _ranges(raw["c"], raw["h"], raw["l"], _history(path, sid, market, day))
    if not as_of:
        _LEVELS.put((path, day, sid), {**payload.get("levels", {}), "direction": presentation["verdict"]["direction"],
                                      "fill": bool(meta.get("in_fill_window")),
                                      "frozen": bool(meta.get("is_liquidity_frozen")),
                                      "disposition": bool(meta.get("is_disposition"))})
    return 200, {
        "symbol": sid,
        "tf": tf,
        "mode": mode,
        "as_of_date": meta.get("as_of_date"),
        "intraday_status": status,
        "intraday_as_of_date": status_day,
        "cold_fetch_attempted": cold_tried,
        "quote_mode": quote_mode,
        "payload": view,
        "presentation": presentation,
    }


# ---------------------------------------------------------------------------
# 選股：預算檔 → 記憶體 TTL → 背景 single-flight 單次計算
# ---------------------------------------------------------------------------
def _scanner_dir(db_path: str) -> Path:
    return Path(os.path.dirname(os.path.abspath(db_path)) or ".") / "shadow_eval"


def _scanner_file(db_path: str, as_of: str) -> Path:
    return _scanner_dir(db_path) / f"terminal_v2_scanner_{as_of}.json"


def _scan_compute(db_path: str, as_of: str) -> Dict[str, Any]:
    from setup_scanner import scan_setup_candidates

    return scan_setup_candidates(db_path, as_of_date=as_of)


SCAN_COMPUTE: Callable[[str, str], Dict[str, Any]] = _scan_compute


def _scan_worker(db_path: str, as_of: str) -> None:
    try:
        result = SCAN_COMPUTE(db_path, as_of)
        target = _scanner_file(db_path, as_of)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, ensure_ascii=False, default=str), encoding="utf-8")
        os.replace(tmp, target)
    except Exception:
        logger.exception("terminal-v2 選股背景計算失敗 as_of=%s", as_of)
        with _SCAN_LOCK:
            _SCAN_STATE["failed"][as_of] = time.monotonic()
    finally:
        with _SCAN_LOCK:
            _SCAN_STATE["running"].discard(as_of)


def _start_scan(db_path: str, as_of: str) -> str:
    with _SCAN_LOCK:
        if as_of in _SCAN_STATE["running"]:
            return "computing"
        failed_at = _SCAN_STATE["failed"].get(as_of)
        if failed_at and time.monotonic() - failed_at < SCANNER_FAIL_TTL_S:
            return "failed"
        _SCAN_STATE["running"].add(as_of)
    threading.Thread(target=_scan_worker, args=(db_path, as_of), name=f"tv2-scan-{as_of}", daemon=True).start()
    return "computing"


def _read_scanner_file(db_path: str, as_of: str) -> Optional[Dict[str, Any]]:
    target = _scanner_file(db_path, as_of)
    if not target.is_file():
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        logger.warning("terminal-v2 選股預算檔壞掉：%s", target.name)
        return None


def _snapshot_rows(db_path: str, as_of: str) -> List[Dict[str, Any]]:
    try:
        from intraday_coverage import _live_snapshot_rows, _row_is_live, _snapshot_paths

        _shadow, paths = _snapshot_paths(db_path)
        keep = ("symbol", "setup_type", "sub_tag", "match_score", "defense", "invalidation", "confirm_px")
        return [
            {k: row.get(k) for k in keep}
            for row in _live_snapshot_rows(paths)
            if _ymd(row.get("as_of")) == as_of and _row_is_live(row)
        ]
    except Exception:
        return []


def _shape_scanner(result: Dict[str, Any], *, status: str, source: str) -> Dict[str, Any]:
    tabs = {code: [] for code, _ in SCANNER_TABS}
    for row in result.get("candidates") or []:
        code = str(row.get("setup_type") or "")
        if code in tabs:
            tabs[code].append(row)
    return {
        "as_of_date": result.get("as_of_date"),
        "status": status,
        "source": source,
        "tab_labels": [{"code": code, "label": label, "count": len(tabs[code])} for code, label in SCANNER_TABS],
        "tabs": tabs,
        "exhaust_warnings": list(result.get("exhaust_warnings") or []),
        "disposition_watchlist": list(result.get("disposition_watchlist") or []),
        "bear_conflict_watchlist": list(result.get("bear_conflict_watchlist") or []),
        "excluded": dict(result.get("excluded") or {}),
        "heatmap_as_of": result.get("heatmap_as_of"),
        "heatmap_stale": result.get("heatmap_stale"),
        "regime": result.get("regime"),
        "score_note": "match_score 是型態吻合分數，不是勝率",
    }


def scanner_view(as_of: Optional[str] = None, *, db_path: Optional[str] = None) -> Tuple[int, Dict[str, Any]]:
    path = db_path or _db_path()
    if not path or not Path(path).exists():
        return 503, {"error": "db_unavailable"}
    day = _ymd(as_of) or _latest_date(path)
    if not day:
        return 404, {"error": "no_trading_day"}
    ok, cached = SCANNER_CACHE.peek(("scan", path, day), SCANNER_TTL_S)
    if ok:
        return 200, cached
    found = _read_scanner_file(path, day)
    if found is not None:
        shaped = _shape_scanner(found, status="ready", source="precomputed")
        for row in found.get("candidates", []) + found.get("exhaust_warnings", []):
            _LEVELS.put(("scanner", path, day, row["symbol"]), row)
        SCANNER_CACHE.put(("scan", path, day), shaped)
        return 200, shaped
    state = _start_scan(path, day)
    partial = {"as_of_date": day, "candidates": [
        {**row, "defense_px": row.get("defense"), "invalidation_px": row.get("invalidation")}
        for row in _snapshot_rows(path, day)
    ]}
    return 200, _shape_scanner(partial, status=state, source="snapshot_partial")


def _sector_rank(db_path: str, as_of: str, symbol: str) -> Optional[Dict[str, Any]]:
    ok, cached = SCANNER_CACHE.peek(("scan", db_path, as_of), SCANNER_TTL_S * 30)
    result = cached if ok else None
    if result is None:
        raw = _read_scanner_file(db_path, as_of)
        if raw is None:
            return None
        result = _shape_scanner(raw, status="ready", source="precomputed")
    for rows in (result.get("tabs") or {}).values():
        for row in rows:
            if str(row.get("symbol")) == symbol:
                return {"rank": row.get("heatmap_rank"), "stale": bool(row.get("heatmap_stale")), "sector": row.get("sector")}
    return None


# Live data never enters PAYLOAD_CACHE. Epoch replacement also isolates late
# completions of yesterday's network requests from today's observations.
_LEVELS = TTLSingleFlight(256)
_HISTORY = TTLSingleFlight(128)
_IO = ThreadPoolExecutor(8, thread_name_prefix="v2-quote")
_PATH_IO = ThreadPoolExecutor(4, thread_name_prefix="v2-path")
_BUS_LOCK = threading.Lock()
_BUS = None
_MINUTE = struct.Struct("<H5d")  # minute, OHLC, cumulative lots; 756 kB for 60×300
_MARKETS = {"TW": "TWSE", "TWSE": "TWSE", "TWO": "OTC", "TPEX": "OTC", "OTC": "OTC", "EM": "EM"}


class QuoteBus:
    def __init__(self, day, path):
        self.day, self.path = day, path
        self.quotes = TTLSingleFlight(160)
        self.jobs = TTLSingleFlight(200)
        self.info = TTLSingleFlight(256)
        self.active = OrderedDict()
        self.rings = OrderedDict()
        self.lock = threading.Lock()

    def record(self, sid, minute, price, cumulative):
        with self.lock:
            if sid not in self.rings:
                if len(self.rings) >= 60:
                    self.rings.popitem(last=False)
                self.rings[sid] = bytearray(300 * _MINUTE.size)
            ring = self.rings[sid]
            self.rings.move_to_end(sid)
            offset = minute % 300 * _MINUTE.size
            m, o, h, low, _, v = _MINUTE.unpack_from(ring, offset)
            if m > minute or (m == minute and cumulative < v):
                return
            if m != minute:
                o = h = low = price
            _MINUTE.pack_into(ring, offset, minute, o, max(h, price), min(low, price), price, cumulative)

    def samples(self, sid):
        with self.lock:
            raw = bytes(self.rings.get(sid, b""))
        return sorted(r for r in _MINUTE.iter_unpack(raw) if r[0])

    def job(self, key, ttl, fn, pool=_IO):
        # Cache the future itself: a timeout must not release the single flight.
        return self.jobs.get(key, ttl, lambda: pool.submit(fn))


def _bus(now, path):
    global _BUS
    day = now.strftime("%Y%m%d")
    with _BUS_LOCK:
        if not _BUS or (_BUS.day, _BUS.path) != (day, path):
            _BUS = QuoteBus(day, path)
        return _BUS


def _read(path, timeout=0.25):
    return closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=timeout))


def _row(con, sql, *args):
    try:
        return con.execute(sql, args).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return None


def _market_open(bus, now):
    from tw_holidays import _SEED_CLOSED

    def check():
        with _read(bus.path) as con:
            return not _row(con, "SELECT 1 FROM tw_holidays WHERE ymd=? AND kind='full_close'", bus.day)

    return now.weekday() < 5 and bus.day not in _SEED_CLOSED and bus.info.get("open", 300, check)


def _instrument(bus, sid, latest):
    def load():
        if sid in INDEX_NAMES:
            return "INDEX", False, False, False
        with _read(bus.path) as con:
            row = _row(con, "SELECT market FROM daily_quotes WHERE stock_id=? ORDER BY date DESC LIMIT 1", sid)
            if not row:
                row = _row(con, "SELECT market FROM stock_directory WHERE stock_id=? LIMIT 1", sid)
            em = _row(con, "SELECT volume FROM emerging_quotes WHERE stock_id=? ORDER BY date DESC LIMIT 1", sid) if not row or row[0] == "EM" else None
            market = "EM" if em else _MARKETS.get(row[0]) if row else None
            disp = _row(con, "SELECT 1 FROM disposition_notices WHERE stock_id=? AND ? BETWEEN start_ymd AND end_ymd", sid, bus.day)
            ex = _row(con, "SELECT 1 FROM ex_rights WHERE stock_id=? AND ex_date=?", sid, bus.day)
            return market, bool(em and float(em[0] or 0) < 20), bool(disp), bool(ex)

    market, frozen, disp, ex = bus.info.get((sid, latest), 300, load)
    key = (bus.path, latest, sid)
    levels = _LEVELS.peek(key, 86400)[1] or _LEVELS.peek(("scanner", *key), 86400)[1] or {}
    return market, frozen or levels.get("frozen", False), disp or levels.get("disposition", False), ex, levels


_SOURCE_DATE = threading.local()


def _capture_quote_day(response, **kwargs):
    """Legacy single-quote parsers keep HH:MM:SS but discard the session date."""
    if response.ok and ("getStockInfo" in response.url or "/chart/" in response.url):
        payload = response.json()
        for item in payload.get("msgArray") or []:
            _SOURCE_DATE.day = item.get("d")
        for item in (payload.get("chart") or {}).get("result") or []:
            epoch = (item.get("meta") or {}).get("regularMarketTime")
            if epoch:
                _SOURCE_DATE.day = datetime.fromtimestamp(epoch, TAIPEI).strftime("%Y%m%d")


@lru_cache(maxsize=1)
def _quote_source():
    # The legacy fallback calls ensure_tw_holidays_table, and its MIS cache
    # holds a quote for 20s. Bind a private instance, never patch the bot.
    import importlib.util
    import live_quote

    spec = importlib.util.spec_from_file_location("_terminal_quote", live_quote.__file__)
    source = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(source)
    # Both callers already passed the read-only _market_open gate.
    source.is_lookup_trading_day = lambda now: True
    source._SESSION.hooks["response"].append(_capture_quote_day)
    source._QUOTE_TTL_SEC = 0
    return source


def _lookup(sid, market):
    live_quote = _quote_source()
    if market == "INDEX":
        if sid in {"OTC", "TWOII"}:
            return live_quote.fetch_mis_otc_index_quote(fresh=True)
        return live_quote.fetch_mis_index_quote(fresh=True, require_session=False)
    _SOURCE_DATE.day = None
    q = live_quote.fetch_lookup_quote(sid, market=market)
    return {**q, "trade_date": _SOURCE_DATE.day} if q and _SOURCE_DATE.day else q


def _result(job, deadline):
    try:
        return job.result(timeout=max(0, deadline - time.monotonic()))
    except Exception as exc:
        logger.debug("terminal quote fallback: %s", type(exc).__name__)
        return None


def _quote_time(q, now):
    stamp = str(q.get("update_time") or "").strip()
    try:
        if len(stamp) > 8:
            dt = datetime.fromisoformat(stamp.replace("/", "-"))
            dt = dt.astimezone(TAIPEI) if dt.tzinfo else dt.replace(tzinfo=TAIPEI)
        else:
            dt = datetime.combine(now.date(), datetime.strptime(stamp, "%H:%M:%S" if len(stamp) > 5 else "%H:%M").time(), TAIPEI)
        day = now.strftime("%Y%m%d")
        if any(q.get(k) and _ymd(q[k]) != day for k in ("date", "trade_date", "as_of", "live_date")):
            return None
        if dt.date() == now.date() and dt <= now + timedelta(minutes=5):
            return dt
    except ValueError:
        pass
    return None


def _observe(bus, sid, q, now):
    px = _num((q or {}).get("close"))
    if not px or px <= 0:
        return {"live_status": "unavailable"}
    dt = _quote_time(q, now)
    if not dt:
        return {"live_status": "stale_prev_day"}
    volume = _num(q.get("volume"))
    minute = dt.hour * 60 + dt.minute
    if 540 <= minute <= 900:
        bus.record(sid, minute, px, volume or 0)
    ref = _num(q.get("yesterday_close"))
    pct = _dist_pct(px, ref) if ref else _num(q.get("pct_change", q.get("pct")))
    return {"live_status": "ok", "live_date": bus.day, "update_time": dt.strftime("%H:%M:%S"),
            "price": px, "close": px, "volume": volume, "pct_change": pct, "change_pct_text": fmt_pct(pct),
            "change": round(px - ref, 2) if ref else _num(q.get("change"))}


def _line_state(price, levels):
    """共用收盤與即時口徑：從目前參考價出發，方向只決定觸價語意。"""
    state, distances = "normal", {}
    sign = -1 if levels.get("direction") == "bear" else 1
    for key, event in (("confirm", "confirm_touched"), ("defense", "defense_breached"), ("invalidation", "invalidation_breached")):
        line = _num(levels.get(key + "_px"))
        if not line or not price or price <= 0:
            continue
        delta = sign * (price - line) / price * 100
        if key != "confirm":
            delta = -delta
        if delta >= 0:
            state = event
            text = f"已穿 +{delta:.1f}%" if delta else "已觸價"
        else:
            text = ("尚距" if key == "confirm" else "緩衝") + f" {-delta:.1f}%"
        distances[key] = text
    return state, distances


def _trigger(price, levels, now):
    state, distances = _line_state(price, levels)
    note = "盤中暫觸・待 13:00 後尾盤確認" if state != "normal" and 9 <= now.hour < 13 else None
    return {"trigger_state": state, "distances": distances, "session_confirm_note": note}


def _yahoo_minutes(sid, market, day):
    from intraday_open_close_chart import fetch_yahoo_1m_path, fetch_yahoo_price_by_times

    if market == "INDEX":
        # Index ticks may all have zero volume. Do not run the stock path's
        # _trim_trailing_zero_vol, which would retain only the opening tick.
        import requests
        from kline_hop import parse_yahoo_chart_bars

        code = "%5ETWII" if sid in {"TWII"} else "%5ETWOII"
        resp = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{code}",
                            params={"interval": "1m", "range": "1d"}, headers={"User-Agent": "Mozilla/5.0"}, timeout=2.8)
        return {int(b["t"][8:10]) * 60 + int(b["t"][10:12]): (b["o"], b["h"], b["l"], b["c"], b["v"])
                for b in parse_yahoo_chart_bars(resp.json()) if b["t"][:8] == day}
    path = (fetch_yahoo_price_by_times(sid, ymd=day) if market == "EM" else fetch_yahoo_1m_path(sid, market, ymd=day)) or {}
    return {t.hour * 60 + t.minute: (o, h, low, c, v) for t, o, h, low, c, v in zip(
        *(path.get(k, []) for k in ("times", "opens", "highs", "lows", "closes", "volumes_lots"))
    ) if t.strftime("%Y%m%d") == day}


def _overlay(day, hm, ohlc, volume):
    date = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    return {"trade_date": day, "timestamp": date + (f" {hm[:2]}:{hm[2:]}" if hm else ""),
            "ohlc_raw": ohlc, "ohlc_adj": ohlc, "volume": volume, "is_live_overlay": True, "event_flags": []}


def _aggregate(day, points, buckets):
    bars = {}
    for p in points:
        key = buckets[bisect_right(buckets, p["time"].replace(":", "")) - 1]
        if key not in bars:
            bars[key] = _overlay(day, key, {k: p[k] for k in "ohlc"}, 0)
        bar = bars[key]
        raw = bar["ohlc_raw"]
        raw.update(h=max(raw["h"], p["h"]), l=min(raw["l"], p["l"]), c=p["c"])
        bar["volume"] += p["volume"] or 0
    return list(bars.values())


def _stitch(bus, sid, market, yahoo, now):
    from intraday_coverage import LISTED_30, LISTED_60

    end = min(900 if market == "EM" else 810, now.hour * 60 + now.minute)
    data = {m: r for m, r in (yahoo or {}).items() if 540 <= m <= end}
    if market == "EM" and len(data) < 2:
        return {"intraday_points": [], "intraday_note": "興櫃分時不足兩筆"}
    tail = max(data, default=-1)
    last_m = last_v = None
    for minute, o, h, low, c, cumulative in bus.samples(sid):
        if tail < minute <= end:
            # Do not book the whole morning's turnover at a cold start.
            v = max(0, cumulative - last_v) if last_m == minute - 1 else (cumulative if minute == 540 else 0)
            data[minute] = (o, h, low, c, v)
        elif minute == tail and minute in data:
            yo, yh, yl, _, yv = data[minute]
            data[minute] = (yo, max(yh, h), min(yl, low), c, yv)
        last_m, last_v = minute, cumulative
    points, qty, amount, prev = [], 0, 0, None
    for m, (o, h, low, c, v) in sorted(data.items()):
        qty += v
        amount += c * v
        points.append({"time": f"{m // 60:02d}:{m % 60:02d}", "minute": m, "o": o, "h": h, "l": low, "c": c,
                       "volume": v or None, "vwap": round(amount / qty, 3) if qty else None,
                       "gap_bridged": prev is not None and m > prev + 1})
        prev = m
    return {"intraday_points": points, "gap_bridged": any(p["gap_bridged"] for p in points),
            "session_end_minute": 900 if market == "EM" else 810,
            "path_ohlc": {"o": points[0]["o"], "h": max(p["h"] for p in points),
                          "l": min(p["l"] for p in points), "c": points[-1]["c"]} if points else None,
            "live_bars_30m": _aggregate(bus.day, points, LISTED_30),
            "live_bars_60m": _aggregate(bus.day, points, LISTED_60)}


def _history(path, sid, market, latest):
    def load():
        if market == "INDEX":
            start = (datetime.strptime(latest, "%Y%m%d") - timedelta(days=365)).strftime("%Y%m%d")
            with _read(path) as con:
                return _row(con, "SELECT MAX(high),MIN(low) FROM index_daily WHERE symbol=? AND date BETWEEN ? AND ?", sid, start, latest) or (None, None)
        from intraday_open_close_chart import _hist_stats
        return _hist_stats(sid, market, path, ymd=latest)[1:]

    return _HISTORY.get((path, sid, latest), 86400, load) if latest else (None, None)


def _ranges(px, high, low, history):
    hi, lo = history
    def bounds(a, b):
        if not a or not b or not px:
            return None
        return {"low": round(a, 2), "high": round(b, 2),
                "position": round((px - a) / (b - a) * 100, 1) if b > a else 50}

    return {"today": bounds(low, high), "year": bounds(min(low, lo), max(high, hi)) if lo and hi and high and low else None}


def _live_k_text(q, market, disp, ex, levels):
    """Only classify the current candle, without invoking a wave or volume forecast."""
    if disp or ex or levels.get("fill"):
        return _K_NAMES["DISPOSITION_BAR" if disp else "EX_RIGHTS_GAP" if ex else "EX_RIGHTS_FILL"]
    up, down = _limit_prices(_num(q.get("yesterday_close")), market)
    if q["close"] == up or q["close"] == down:
        return _K_NAMES["locked_up" if q["close"] == up else "locked_dn"]
    if not q.get("volume"):
        return "未判"
    import pandas as pd
    from wave_core_guard import naked_k_classify

    frame = pd.DataFrame([{k: q[k] for k in ("open", "high", "low", "close", "volume")}])
    return _K_NAMES.get(naked_k_classify(frame, market_type=market)["code"], "未判")


def live_tick_view(symbol, include_intraday=False, *, db_path=None, now=None):
    sid = symbol.strip().upper()
    if not _SYMBOL_RE.fullmatch(sid):
        return 400, {"error": "bad_symbol"}
    now = (now or datetime.now(TAIPEI)).astimezone(TAIPEI)
    bus = _bus(now, db_path or _db_path())
    latest = _latest_date(bus.path)
    market, frozen, disp, ex, levels = _instrument(bus, sid, latest)
    minute = now.hour * 60 + now.minute
    opened = _market_open(bus, now)
    result = {"symbol": sid, "market": market, "official_date": latest, "live_status": "unavailable",
              "skip_polling": frozen or not opened or not market or not 540 <= minute < (900 if market == "EM" else 810),
              "estimated_volume": None, "ex_rights_note": "今日除權息" if ex else None,
              **_trigger(None, levels, now)}
    if not market or frozen or not opened or minute < 540:
        result["intraday_note"] = "流動性凍結" if frozen else "休市或尚無今日分時"
        return 200, result
    with bus.lock:
        bus.active[sid] = time.monotonic()
        bus.active.move_to_end(sid)
        if len(bus.active) > 60:
            bus.active.popitem(last=False)
    start = time.monotonic()
    quote = bus.job(("quote", sid), 3, lambda: _lookup(sid, market))
    if include_intraday:
        path = bus.job(("path", sid), 45, lambda: _yahoo_minutes(sid, market, bus.day), _PATH_IO)
    q = _result(quote, start + 2)
    result.update(_observe(bus, sid, q, now))
    if result["live_status"] != "ok":
        if include_intraday and result["live_status"] == "unavailable" and path.done():
            result.update(_stitch(bus, sid, market, _result(path, start + 3), now))
            result["live_date"] = bus.day
        return 200, result
    bus.quotes.put(sid, q)
    px = result["price"]
    result.update(_trigger(px, levels, now))
    up, down = _limit_prices(_num(q.get("yesterday_close")), market)
    change = result["change"]
    result.update(limit_up=up, limit_down=down, price_text=fmt_px(px, index=market == "INDEX"),
                  change_text=("+" if change is not None and change >= 0 else "") + fmt_px(change, index=market == "INDEX"))
    if not result["skip_polling"] and market in ("TWSE", "OTC") and not disp and result["volume"] is not None:
        from main_force_intent import project_session_volume
        result["estimated_volume"] = round(project_session_volume(result["volume"], now))
    o, h, low = (_num(q.get(k)) for k in ("open", "high", "low"))
    if o and h and low:
        result["session_ohlc"] = dict(o=o, h=h, l=low, c=px)
        result["naked_k_text"] = _live_k_text(q, market, disp, ex, levels)
        result["ranges"] = _ranges(px, h, low, _history(bus.path, sid, market, latest))
        if (not latest or latest < bus.day) and minute < 990:
            bar = _overlay(bus.day, "", result["session_ohlc"], result["volume"])
            if up and px == h == up:
                bar["event_flags"].append("locked_up")
            if down and px == low == down:
                bar["event_flags"].append("locked_dn")
            result["live_daily_bar"] = bar
    if include_intraday:
        result.update(_stitch(bus, sid, market, _result(path, start + 3), now))
    return 200, result


def _batch(bus, ids, now):
    from midday_review import fetch_mis_batch

    found = fetch_mis_batch(list(ids), bus.path, timeout=1.7)
    for sid, q in found.items():
        if sid in ids and _observe(bus, sid, q, now)["live_status"] == "ok":
            bus.quotes.put(sid, q)
    return found


def watchlist_quotes_view(symbols, *, db_path=None, now=None):
    ids = list(dict.fromkeys(s.strip().upper() for s in symbols.split(",") if s.strip()))
    if not 1 <= len(ids) <= 40 or not all(_SYMBOL_RE.fullmatch(s) for s in ids):
        return 400, {"error": "bad_symbols"}
    now = (now or datetime.now(TAIPEI)).astimezone(TAIPEI)
    bus = _bus(now, db_path or _db_path())
    latest = _latest_date(bus.path)
    info = {s: _instrument(bus, s, latest) for s in ids}
    rows = {s: bus.quotes.peek(s, 12)[1] for s in ids}
    missing = [s for s in ids if not rows[s] and info[s][0] and not info[s][1]]
    if missing and _market_open(bus, now) and now.hour >= 9:
        deadline = time.monotonic() + 2
        batch = tuple(sorted(s for s in missing if info[s][0] in ("TWSE", "OTC")))
        job = bus.job(("batch", batch), 12, lambda: _batch(bus, batch, now)) if batch else None
        single = {s: bus.job(("quote", s), 3, lambda s=s: _lookup(s, info[s][0])) for s in missing if s not in batch}
        if job:
            rows.update(_result(job, deadline) or {})
        for s, future in single.items():
            rows[s] = _result(future, deadline)
            if rows[s]:
                bus.quotes.put(s, rows[s])
    quotes = []
    for s in ids:
        item = _observe(bus, s, rows[s], now)
        quotes.append({"symbol": s, **item, **_trigger(item.get("price"), info[s][-1], now)})
    return 200, {"quotes": quotes, "skip_polling": not _market_open(bus, now) or now.hour < 9 or
                 all(frozen or now.hour * 60 + now.minute >= (900 if market == "EM" else 810)
                     for market, frozen, *_ in info.values())}


def _warm_once(bus, now):
    from intraday_coverage import CORE_SIDS, scanner_top10_from_snapshots

    if not 539 <= now.hour * 60 + now.minute < 815 or not _market_open(bus, now):
        return
    with bus.lock:
        active = [s for s, t in reversed(bus.active.items()) if time.monotonic() - t < 1800]
    latest = _latest_date(bus.path)
    scanned = scanner_top10_from_snapshots(bus.path, bus.day)
    if not scanned:
        saved = _read_scanner_file(bus.path, latest) or {}
        scanned = [r["symbol"] for r in saved.get("candidates", [])[:10]]
    names = dict.fromkeys([*CORE_SIDS, *scanned, *active])
    ids = []
    for s in names:
        market, frozen, *_ = _instrument(bus, s, latest)
        if not frozen and market in ("TWSE", "OTC"):
            ids.append(s)
        if len(ids) == 40:
            break
    if ids and not _batch(bus, ids, now):
        raise RuntimeError("MIS batch empty")


_WARMER = None


def start_live_warmer():
    global _WARMER
    if "PYTEST_CURRENT_TEST" in os.environ or os.getenv("WAYNE_TEST_MODE") == "1" or os.getenv("WAYNE_SKIP_POLLING") == "1":
        return

    def run():
        delay = 60
        while True:
            start = time.monotonic()
            try:
                now = datetime.now(TAIPEI)
                _warm_once(_bus(now, _db_path()), now)
                delay = 60
            except Exception:
                delay = min(900, delay * 2)
                logger.warning("MIS 預熱失敗，%s 秒後重試", delay)
            time.sleep(max(1, delay - (time.monotonic() - start)))

    with _BUS_LOCK:
        if _WARMER is None:
            _WARMER = threading.Thread(target=run, name="tv2-mis", daemon=True)
            _WARMER.start()


def handle_live_request(handler, route):
    from urllib.parse import parse_qs, urlparse

    params = parse_qs(urlparse(handler.path).query)
    try:
        if route.endswith("/live-tick"):
            code, data = live_tick_view(params.get("symbol", [""])[0], params.get("include_intraday") == ["1"])
        else:
            code, data = watchlist_quotes_view(params.get("symbols", [""])[0])
    except sqlite3.Error:
        code, data = 503, {"live_status": "unavailable"}
    _send_json(handler, code, data, "no-store")


# ---------------------------------------------------------------------------
# HTTP：掛在既有 BaseHTTPRequestHandler 上
# ---------------------------------------------------------------------------
def page_html(symbol: str = "") -> str:
    safe = "".join(ch for ch in str(symbol or "") if ch.isalnum())[:8].upper()
    raw = (STATIC_DIR / "terminal_v2.html").read_text(encoding="utf-8")
    return raw.replace("__SID__", safe)


def _send(handler: Any, code: int, body: bytes, content_type: str, cache: str) -> None:
    accept = str(handler.headers.get("Accept-Encoding") or "") if getattr(handler, "headers", None) else ""
    gz = "gzip" in accept and len(body) > 2048
    if gz:
        body = gzip.compress(body, compresslevel=5)
    handler.send_response(code)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", cache)
    handler.send_header("X-Robots-Tag", "noindex, nofollow")
    handler.send_header("X-Content-Type-Options", "nosniff")
    if gz:
        handler.send_header("Content-Encoding", "gzip")
        handler.send_header("Vary", "Accept-Encoding")
    handler.end_headers()
    try:
        handler.wfile.write(body)
    except BrokenPipeError:
        pass


def _send_json(handler: Any, code: int, payload: Dict[str, Any], cache: str) -> None:
    body = json.dumps(payload, ensure_ascii=False, default=str, separators=(",", ":")).encode("utf-8")
    _send(handler, code, body, "application/json; charset=utf-8", cache if code == 200 else "no-store")


def handle_request(handler: Any, route: str) -> None:
    from urllib.parse import parse_qs, urlparse

    if route in ("/api/v2/live-tick", "/api/v2/watchlist-quotes"):
        return handle_live_request(handler, route)
    query = parse_qs(urlparse(handler.path).query)
    first = lambda name, default="": (query.get(name) or [default])[0]  # noqa: E731
    if route == "/api/v2/chart-payload":
        code, payload = chart_payload_view(first("symbol"), first("tf", "60m"), first("mode", "auto"), as_of=first("as_of") or None)
        cache = "public, max-age=300" if payload.get("quote_mode") == "close_fixed" else "public, max-age=15"
        _send_json(handler, code, payload, cache)
        return
    if route == "/api/v2/scanner":
        code, payload = scanner_view(first("as_of") or None)
        _send_json(handler, code, payload, "public, max-age=60" if payload.get("status") == "ready" else "no-store")
        return
    if route.startswith("/terminal-v2/static/"):
        name = route[len("/terminal-v2/static/"):]
        if name not in STATIC_FILES:
            _send_json(handler, 404, {"error": "not_found"}, "no-store")
            return
        _send(handler, 200, (STATIC_DIR / name).read_bytes(), STATIC_FILES[name], "public, max-age=300")
        return
    if route in ("/terminal-v2", "/terminal-v2/") or route.startswith("/terminal-v2/"):
        tail = route[len("/terminal-v2"):].strip("/")
        if tail and not _SYMBOL_RE.match(tail):
            _send_json(handler, 404, {"error": "not_found"}, "no-store")
            return
        _send(handler, 200, page_html(tail).encode("utf-8"), "text/html; charset=utf-8", "no-cache")
        return
    _send_json(handler, 404, {"error": "not_found"}, "no-store")
