# -*- coding: utf-8 -*-
"""Phase 4A：/terminal-v2 唯讀 API、共用表現層與快取。

`build_presentation_model` 只吃 ChartPayload v2 字典、不依賴網頁框架或繪圖庫，
網頁與之後的靜態直式圖都從這裡 import，避免兩端各算一套價位文案。
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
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
    if ref is None or ref <= 0 or market in ("emerging", "index"):
        return None, None
    from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

    def _snap(value: float, rounding: str) -> float:
        tick = Decimal(str(_tick_size(value)))
        units = (Decimal(str(value)) / tick).quantize(Decimal(1), rounding=rounding)
        return float(units * tick)

    up = _snap(ref * 1.1, ROUND_FLOOR)
    down = _snap(ref * 0.9, ROUND_CEILING)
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
    if str(verdict.get("primary_code") or "") == "PARABOLIC_RUN" or "parabolic_exhaust_warn" in (verdict.get("secondary_flags") or []):
        out.append({"code": "high_deviation", "label": "高乖離轉黑", "level": "caution"})
    return out


def _regime(payload: Dict[str, Any]) -> Dict[str, Any]:
    ctx = (payload.get("meta") or {}).get("market_regime_context") or {}
    twii = str(ctx.get("twii_regime") or "")
    sox = str(ctx.get("us_sox_night_flag") or "")
    headwind = bool(ctx.get("headwind_warning"))
    parts = []
    if twii:
        parts.append("TWII " + {"bear": "空", "bull": "多"}.get(twii, "盤整" if twii else "—"))
    if sox:
        parts.append("SOX " + ("逆風" if sox == "headwind" else "順風" if sox == "tailwind" else "持平"))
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
        disp = meta.get("disposition_info") or {}
        span = f"{_ymd(disp.get('start_date'))}～{_ymd(disp.get('end_date'))}" if disp.get("start_date") else ""
        banner = {
            "code": "disposition",
            "level": "stop",
            "title": "處置分盤區間" + (f"（{span}）" if span else ""),
            "honesty": "禁判主力・停用常規量比",
        }
    elif meta.get("is_liquidity_frozen"):
        banner = {"code": "liquidity_frozen", "level": "stop", "title": "興櫃流動性凍結", "honesty": "禁判主力・停用常規量比"}
    elif primary == "PARABOLIC_RUN" or "parabolic_exhaust_warn" in (verdict.get("secondary_flags") or []):
        banner = {"code": "high_deviation", "level": "caution", "title": "高乖離轉黑警戒", "honesty": str(verdict.get("risk_note") or "高乖離不追高")}
    elif regime.get("headwind"):
        banner = {"code": "market_headwind", "level": "caution", "title": "大盤逆風", "honesty": regime.get("label")}
    if banner is None:
        return None
    ref = None
    if primary in GUARDED_PRIMARIES:
        alts = _alt_names(payload, limit=1)
        anchors = ((payload.get("anchors_vs_view_extremes") or {}).get("structural_anchors") or {})
        lo = _num((anchors.get("low") or {}).get("price"))
        hi = _num((anchors.get("high") or {}).get("price"))
        defense = _num(levels.get("defense_px"))
        alt_text = alts[0]["name"] if alts else "無次候選"
        text = f"底層結構參考：{alt_text}"
        if defense is not None and lo is not None:
            text += f"・防守 {fmt_px(defense, index=index)} vs 錨低 {fmt_px(lo, index=index)}"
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
    return {
        "direction": direction,
        "defense_equals_invalidation": bool(same),
        "rows": rows,
        "dual_basis": fill,
        "dual_basis_note": levels.get("dual_basis_note") or meta.get("dual_basis_note"),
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
        anchor = f"{family} {ratio:g}x" if ratio is not None else family
        if start is not None and end is not None:
            anchor += f"（{fmt_px(start, index=index)}→{fmt_px(end, index=index)}）"
        rows.append({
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
        "suppressed_reason": levels.get("targets_suppressed_reason"),
        "basis": levels.get("targets_basis") or "adj",
        "rr_note": "保守 R/R＝目標距離÷失效距離",
    }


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
    if suppressed or defense is None:
        reason = {"liquidity_frozen": "流動性凍結"}.get(str(suppressed or ""), str(suppressed or "缺結構價位"))
        return {"lines": [f"暫不給條件劇本（{reason}）", "等待結構與量能恢復可判讀"], "suppressed_reason": suppressed}
    fx = lambda v: fmt_px(v, index=index)  # noqa: E731
    if bear:
        first = f"壓在 {fx(defense)} 之下 → 觀察 {fx(confirm) if confirm is not None else (nxt or '下一支撐')}"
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
        text += f"（{_REASON_ZH.get(str(reason), str(reason))}）"
    return {"text": text, "prev": prev, "now": verdict.get("primary_code"), "reason": reason}


def _health_warnings(payload: Dict[str, Any], intraday_status: Optional[str]) -> List[Dict[str, Any]]:
    meta = payload.get("meta") or {}
    macro = payload.get("macro_weekly_levels") or {}
    intra = meta.get("intraday_availability") or {}
    out: List[Dict[str, Any]] = []
    if intra and not intra.get("intraday_vol_reliable", True):
        out.append({"code": "intraday_vol_unreliable", "text": str(intra.get("vol_coverage_note") or "分 K 量不可靠")})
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
            out.append({"code": code, "text": "盤後需重新覆核：" + str(alert.get("reason") or code)})
    return out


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
    vol_text = f"vr5 {vr5:.2f}" if reliable and vr5 is not None else "不可靠"
    rank_text = "—"
    if sector_rank and sector_rank.get("rank") is not None:
        rank_text = f"第 {sector_rank['rank']} 名"
    elif sector_rank and sector_rank.get("stale"):
        rank_text = "資金表過期"
    return [
        {"key": "mtf", "label": "MTF", "value": mtf_text, "note": verdict.get("mtf_reason")},
        {"key": "naked_k", "label": "裸K", "value": str(last.get("naked_k_tag") or "—"), "note": last.get("bar_role")},
        {"key": "volume", "label": "有效量能", "value": vol_text, "reliable": reliable},
        {"key": "sector", "label": "產業資金", "value": rank_text, "note": (sector_rank or {}).get("sector")},
    ]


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
    ts = quote_ts or (str(last.get("timestamp") or meta.get("as_of_date") or "") + (" 13:30" if quote_mode == "close_fixed" else ""))
    header = {
        "symbol": meta.get("symbol"),
        "name": meta.get("name"),
        "market": market,
        "is_index": index,
        "price_raw": quote["price_raw"],
        "price_text": fmt_px(quote["price_raw"], index=index),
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
                "reject_reasons": list(r.get("reject_reasons") or []),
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
    """冷門股單次補抓，最多等 timeout_s；抓不到 60 秒內不再試。"""
    now = time.monotonic()
    with _COLD_LOCK:
        until = _COLD_NEG.get(symbol)
        if until and until > now:
            return False
        _COLD_NEG[symbol] = now + COLD_NEG_TTL_S
    result: Dict[str, Any] = {}

    def _run() -> None:
        try:
            from intraday_coverage import refresh_coverage_minutes

            result["stats"] = refresh_coverage_minutes(db_path, as_of=as_of, symbols=[symbol])
        except Exception as exc:
            result["error"] = type(exc).__name__

    worker = threading.Thread(target=_run, name=f"tv2-cold-{symbol}", daemon=True)
    worker.start()
    worker.join(timeout=max(0.1, float(timeout_s)))
    stats = result.get("stats") or {}
    ok = bool(not worker.is_alive() and int(stats.get("saved") or 0) > 0)
    if ok:
        with _COLD_LOCK:
            _COLD_NEG.pop(symbol, None)
    return ok


def _latest_date(db_path: str) -> str:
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

    query = parse_qs(urlparse(handler.path).query)
    first = lambda name, default="": (query.get(name) or [default])[0]  # noqa: E731
    if route == "/api/v2/chart-payload":
        code, payload = chart_payload_view(first("symbol"), first("tf", "60m"), first("mode", "auto"), as_of=first("as_of") or None)
        cache = "public, max-age=300" if payload.get("quote_mode") == "close_fixed" else "public, max-age=15"
        _send_json(handler, code, payload, cache)
        return
    if route == "/api/v2/scanner":
        code, payload = scanner_view(first("as_of") or None)
        _send_json(handler, code, payload, "public, max-age=60")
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
