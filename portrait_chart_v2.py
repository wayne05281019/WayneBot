# -*- coding: utf-8 -*-
"""Telegram 直式圖 SSOT 橋接、七道推播安全閘門、file_id LRU、Deep Link。

只讀 chart_payload_v2／terminal_v2_api，不重算波浪或三線。永遠不是買訊。
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import struct
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urlparse

SAFE_PARSE_MODE = "HTML"
TELEGRAM_CAPTION_MAX = 1024
TELEGRAM_PHOTO_MAX_BYTES = 10 * 1024 * 1024
TELEGRAM_DOCUMENT_MAX_BYTES = 50 * 1024 * 1024
TELEGRAM_WH_SUM_MAX = 10_000
TELEGRAM_ASPECT_MAX = 20.0
FILE_ID_CACHE_MAX = 256
PNG_SIG = b"\x89PNG\r\n\x1a\n"
_ALLOWED_HTML_TAG = re.compile(r"</?(?:b|i|code)>", re.IGNORECASE)
_ENTITY_TAIL = re.compile(r"&(?:[a-zA-Z]+|#\d+|#x[0-9a-fA-F]+);?\s*$")
_CLUB_SOURCE_MARKERS = ("biaoke_club", "private_club", "club")
_CLUB_BODY_MARKERS = ("社團原文", "內部社團", "biaoke_club", "private_club")
_PUBLIC_SAFE_HINT = "公開頻道不發送內部社團原文。"
_DIR_OK = frozenset({"bull", "bear", "neutral"})
_SESSION_INTRADAY = "intraday"
_SESSION_CLOSE = "close"


def _as_text(val: Any) -> str:
    return "" if val is None else str(val)


def _norm_as_of(as_of: str) -> str:
    raw = _as_text(as_of).strip().replace("/", "").replace("-", "")
    digits = "".join(ch for ch in raw if ch.isdigit())[:8]
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return _as_text(as_of).strip()


def _safe_symbol(symbol: str) -> str:
    return "".join(ch for ch in _as_text(symbol).strip() if ch.isalnum())[:8]


def _finite(val: Any) -> Optional[float]:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num != num or num in (float("inf"), float("-inf")):
        return None
    return num


def content_signature(data: bytes) -> str:
    return hashlib.sha256(data or b"").hexdigest()[:32]


def file_id_cache_key(
    symbol: str,
    *,
    session_kind: str,
    as_of: str,
    content_sig: str,
) -> Tuple[str, str, str, str]:
    kind = _SESSION_INTRADAY if str(session_kind).lower() == _SESSION_INTRADAY else _SESSION_CLOSE
    return (_safe_symbol(symbol), kind, _as_text(as_of).strip(), _as_text(content_sig).strip())


def _png_wh(img_bytes: bytes) -> Optional[Tuple[int, int]]:
    if len(img_bytes) < 24 or img_bytes[:8] != PNG_SIG or img_bytes[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", img_bytes[16:24])
    if width < 1 or height < 1:
        return None
    return int(width), int(height)


def _protect_allowed_tags(text: str) -> Tuple[str, List[str]]:
    slots: List[str] = []

    def _keep(match: re.Match) -> str:
        slots.append(match.group(0))
        return f"\x00{len(slots) - 1}\x01"

    return _ALLOWED_HTML_TAG.sub(_keep, text), slots


def _restore_allowed_tags(text: str, slots: Sequence[str]) -> str:
    out = text
    for idx, tag in enumerate(slots):
        out = out.replace(f"\x00{idx}\x01", tag)
    return out


def _truncate_caption(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    ell = "…"
    budget = max(1, max_len - len(ell))
    cut = text[:budget]
    amp = cut.rfind("&")
    if amp >= 0 and ";" not in cut[amp:]:
        cut = cut[:amp]
    lt = cut.rfind("<")
    if lt >= 0 and ">" not in cut[lt:]:
        cut = cut[:lt]
    cut = cut.rstrip()
    if _ENTITY_TAIL.search(cut) and not cut.rstrip().endswith(";"):
        cut = cut[: cut.rfind("&")]
    return (cut + ell)[:max_len]


def _close_simple_tags(text: str, max_len: int) -> str:
    out = text
    for tag in ("code", "i", "b"):
        opens = len(re.findall(fr"<{tag}>", out, flags=re.IGNORECASE))
        closes = len(re.findall(fr"</{tag}>", out, flags=re.IGNORECASE))
        while opens > closes:
            extra = f"</{tag}>"
            if len(out) + len(extra) <= max_len:
                out += extra
                closes += 1
            else:
                pos = out.lower().rfind(f"<{tag}>")
                if pos >= 0:
                    out = out[:pos].rstrip()
                    opens -= 1
                else:
                    break
    if len(out) > max_len:
        return _truncate_caption(out, max_len)
    return out


def _escape_keep_entities(text: str) -> str:
    text = re.sub(r"&(?![a-zA-Z]+;|#\d+;|#x[0-9a-fA-F]+;)", "&amp;", text)
    return text.replace("<", "&lt;").replace(">", "&gt;")


def sanitize_telegram_caption(
    text: str,
    *,
    max_len: int = TELEGRAM_CAPTION_MAX,
    already_html: bool = False,
) -> str:
    """標準 html.escape；總長 <= min(max_len, 1024)。parse_mode 只用 HTML。"""
    cap = min(int(max_len or TELEGRAM_CAPTION_MAX), TELEGRAM_CAPTION_MAX)
    raw = _as_text(text)
    if already_html:
        protected, slots = _protect_allowed_tags(raw)
        escaped = _escape_keep_entities(protected)
        body = _restore_allowed_tags(escaped, slots)
    else:
        body = html.escape(raw, quote=False)
    body = _truncate_caption(body, cap)
    if already_html:
        body = _close_simple_tags(body, cap)
    return body


def validate_telegram_photo_spec(img_bytes: bytes) -> Dict[str, Any]:
    data = img_bytes or b""
    size_n = len(data)
    reasons: List[str] = []
    parsed = _png_wh(data)
    width = parsed[0] if parsed else 0
    height = parsed[1] if parsed else 0
    if parsed is None:
        reasons.append("not_png")
    else:
        if width + height > TELEGRAM_WH_SUM_MAX:
            reasons.append("wh_sum")
        side_max, side_min = max(width, height), min(width, height)
        if side_min > 0 and (side_max / side_min) > TELEGRAM_ASPECT_MAX:
            reasons.append("aspect")
    use_document = False
    if size_n > TELEGRAM_PHOTO_MAX_BYTES:
        if size_n <= TELEGRAM_DOCUMENT_MAX_BYTES:
            use_document = True
            reasons.append("over_10mb")
        else:
            reasons.append("over_50mb")
    ok = parsed is not None and not any(r in reasons for r in ("wh_sum", "aspect", "over_50mb"))
    return {
        "ok": ok,
        "use_document": use_document,
        "width": width,
        "height": height,
        "size_bytes": size_n,
        "reasons": reasons,
    }


class TelegramFileIdCache:
    """執行緒安全 file_id LRU；key 必含 symbol／盤中或收盤／as_of／content_sig。"""

    def __init__(self, maxsize: int = FILE_ID_CACHE_MAX) -> None:
        self.maxsize = max(1, int(maxsize or FILE_ID_CACHE_MAX))
        self._lock = threading.Lock()
        self._data: "OrderedDict[Tuple[str, str, str, str], str]" = OrderedDict()

    def _norm(self, key: Any) -> Tuple[str, str, str, str]:
        if isinstance(key, Mapping):
            return file_id_cache_key(
                _as_text(key.get("symbol")),
                session_kind=_as_text(key.get("session_kind")),
                as_of=_as_text(key.get("as_of")),
                content_sig=_as_text(key.get("content_sig")),
            )
        if isinstance(key, (tuple, list)) and len(key) >= 4:
            return file_id_cache_key(
                key[0], session_kind=key[1], as_of=key[2], content_sig=key[3]
            )
        raise TypeError("file_id cache key 必須含 symbol／session_kind／as_of／content_sig")

    def get(self, key: Any) -> Optional[str]:
        with self._lock:
            nk = self._norm(key)
            hit = self._data.get(nk)
            if hit is None:
                return None
            self._data.move_to_end(nk)
            return hit

    def set(self, key: Any, file_id: str) -> None:
        fid = _as_text(file_id).strip()
        if not fid:
            return
        with self._lock:
            nk = self._norm(key)
            self._data[nk] = fid
            self._data.move_to_end(nk)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def size(self) -> int:
        with self._lock:
            return len(self._data)


def _read_retry_after(exc_or_headers: Any) -> Optional[float]:
    if exc_or_headers is None:
        return None
    if isinstance(exc_or_headers, (int, float)):
        return _finite(exc_or_headers)
    if hasattr(exc_or_headers, "retry_after"):
        return _finite(getattr(exc_or_headers, "retry_after", None))
    if isinstance(exc_or_headers, Mapping):
        for key, val in exc_or_headers.items():
            if str(key).lower() == "retry-after":
                return _finite(val)
        params = exc_or_headers.get("parameters") if isinstance(exc_or_headers.get("parameters"), Mapping) else None
        if params is not None:
            hit = _finite(params.get("retry_after"))
            if hit is not None:
                return hit
        nested = exc_or_headers.get("headers")
        if isinstance(nested, Mapping):
            return _read_retry_after(nested)
        return None
    if isinstance(exc_or_headers, (bytes, str)):
        raw = exc_or_headers.decode("utf-8", "ignore") if isinstance(exc_or_headers, bytes) else exc_or_headers
        try:
            blob = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            return _finite(raw)
        if isinstance(blob, Mapping):
            return _read_retry_after(blob)
        return None
    headers = getattr(exc_or_headers, "headers", None)
    if headers is not None:
        hit = _read_retry_after(headers)
        if hit is not None:
            return hit
    params = getattr(exc_or_headers, "parameters", None)
    if isinstance(params, Mapping):
        return _finite(params.get("retry_after"))
    return None


def parse_retry_after_seconds(
    exc_or_headers: Any,
    *,
    default: float = 1.5,
    cap: float = 30.0,
) -> float:
    """讀 RetryAfter.retry_after／Retry-After／parameters.retry_after，夾限 [0.5, cap]。"""
    cap_n = max(0.5, float(cap if cap is not None else 30.0))
    default_n = float(default if default is not None else 1.5)
    got = _read_retry_after(exc_or_headers)
    sec = default_n if got is None else got
    if sec < 0.5:
        sec = 0.5
    if sec > cap_n:
        sec = cap_n
    return float(sec)


class GlobalRateLimitGate:
    """全域 429 冷卻：依伺服器回傳秒數退避。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._until = 0.0

    def record_retry_after(self, sec: float) -> None:
        wait = parse_retry_after_seconds(sec)
        with self._lock:
            self._until = max(self._until, time.monotonic() + wait)

    def remaining_cooldown(self) -> float:
        with self._lock:
            left = self._until - time.monotonic()
        return left if left > 0 else 0.0


def format_session_stamp_header(
    is_intraday: bool,
    *,
    as_of: str = "",
    ts_label: str = "",
) -> str:
    stamp = _norm_as_of(as_of)
    clock = _as_text(ts_label).strip()
    if is_intraday:
        when = " ".join(p for p in (stamp, clock) if p)
        return f"盤中快照・未收盤時間戳｜{when}" if when else "盤中快照・未收盤時間戳"
    return f"16:30 官方收盤｜{stamp}" if stamp else "16:30 官方收盤"


def build_chart_cache_filename(symbol: str, *, is_intraday: bool, as_of: str) -> str:
    sid = _safe_symbol(symbol) or "chart"
    day = "".join(ch for ch in _as_text(as_of) if ch.isdigit())[:8] or "unknown"
    if is_intraday:
        return f"{sid}_{day}_intraday.png"
    return f"{sid}_{day}_close_official.png"


def can_overwrite_official_close(target_is_official: bool, incoming_is_intraday: bool) -> bool:
    if bool(target_is_official) and bool(incoming_is_intraday):
        return False
    return True


def guard_public_group_no_club_leak(
    text: str,
    *,
    is_public_chat: bool,
    source_tag: str = "",
) -> str:
    if not is_public_chat:
        return _as_text(text)
    tag = _as_text(source_tag).strip().lower()
    body = _as_text(text)
    if any(mark in tag for mark in _CLUB_SOURCE_MARKERS):
        return _PUBLIC_SAFE_HINT
    blob = body.lower()
    if any(mark.lower() in blob for mark in _CLUB_BODY_MARKERS):
        return _PUBLIC_SAFE_HINT
    return body


def build_terminal_v2_deep_link(base_url: str, symbol: str) -> str:
    base = _as_text(base_url).strip().rstrip("/")
    if not base:
        return ""
    parsed = urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    sid = _safe_symbol(symbol)
    if not sid:
        return ""
    return f"{base}/terminal-v2/{sid}"


def extract_telegram_file_id(payload: Any) -> str:
    blob = payload if isinstance(payload, Mapping) else {}
    result = blob.get("result") if isinstance(blob.get("result"), Mapping) else blob
    photos = result.get("photo") if isinstance(result, Mapping) else None
    if isinstance(photos, list) and photos:
        last = photos[-1] if isinstance(photos[-1], Mapping) else {}
        return _as_text(last.get("file_id")).strip()
    doc = result.get("document") if isinstance(result, Mapping) else None
    if isinstance(doc, Mapping):
        return _as_text(doc.get("file_id")).strip()
    return ""


def is_public_chat_type(chat_type: str) -> bool:
    return _as_text(chat_type).strip().lower() in {"group", "supergroup", "channel"}


def format_holding_watch_summary(ssot_bundle: Optional[Mapping[str, Any]]) -> str:
    bundle = dict(ssot_bundle or {})
    holding = dict(bundle.get("holding_view") or {})
    watching = dict(bundle.get("watching_view") or {})
    defense = _finite(holding.get("short_defense_px"))
    if defense is None:
        defense = _finite(bundle.get("defense_px"))
    invalidation = _finite(holding.get("swing_invalidation_px"))
    if invalidation is None:
        invalidation = _finite(bundle.get("invalidation_px"))
    confirm = _finite(watching.get("confirm_px"))
    if confirm is None:
        confirm = _finite(bundle.get("confirm_px"))
    bits: List[str] = []
    if defense is not None:
        bits.append(f"已持有防守 {defense:g}")
    if invalidation is not None:
        bits.append(f"失效 {invalidation:g}")
    if confirm is not None:
        bits.append(f"未持有觀察確認 {confirm:g}")
    return "｜".join(bits)


def _rr1_from(levels: Mapping[str, Any], watching: Mapping[str, Any]) -> Optional[float]:
    hit = _finite(watching.get("rr1"))
    if hit is not None:
        return hit
    for item in levels.get("targets") or []:
        if not isinstance(item, Mapping):
            continue
        if _as_text(item.get("status")) == "reached":
            continue
        rr = _finite(item.get("rr_ratio"))
        if rr is not None:
            return rr
    return None


def build_telegram_ssot_bundle(
    symbol: str,
    db_path: str = "",
    as_of: str = "",
    mode: str = "close",
) -> Dict[str, Any]:
    """唯讀呼叫單一引擎，抽出 Telegram 與 /terminal-v2 同源字典。"""
    from chart_payload_v2 import build_chart_payload_v2
    from terminal_v2_api import build_presentation_model

    sid = _as_text(symbol).strip()
    if not sid:
        return {}
    path = _as_text(db_path).strip()
    if not path:
        try:
            from config import get_db_path

            path = _as_text(get_db_path()).strip()
        except Exception:
            path = ""
    if not path or not os.path.isfile(path):
        return {}
    as_of_raw = "".join(ch for ch in _as_text(as_of) if ch.isdigit())[:8] or None
    quote_mode = "intraday_live" if str(mode).lower() == _SESSION_INTRADAY else "close_fixed"
    payload = build_chart_payload_v2(sid, as_of_raw, db_path=path)
    presentation = build_presentation_model(payload, quote_mode=quote_mode)
    verdict = dict(payload.get("verdict") or {})
    levels = dict(payload.get("levels") or {})
    meta_in = dict(payload.get("meta") or {})
    pres_verdict = dict((presentation or {}).get("verdict") or {})
    direction = verdict.get("direction")
    if direction not in _DIR_OK:
        direction = pres_verdict.get("direction") if pres_verdict.get("direction") in _DIR_OK else None
    watching = dict(payload.get("watching_view") or {})
    holding = dict(payload.get("holding_view") or {})
    return {
        "direction": direction,
        "primary_code": verdict.get("primary_code") or pres_verdict.get("primary_code"),
        "primary_name_zh": verdict.get("primary_name_zh") or pres_verdict.get("primary_name_zh"),
        "match_status": verdict.get("match_status") or pres_verdict.get("match_status"),
        "launch_allowed": bool(verdict.get("launch_allowed") if "launch_allowed" in verdict else pres_verdict.get("launch_allowed")),
        "confirm_px": _finite(levels.get("confirm_px")),
        "defense_px": _finite(levels.get("defense_px")),
        "invalidation_px": _finite(levels.get("invalidation_px")),
        "targets": list(levels.get("targets") or []),
        "rr1": _rr1_from(levels, watching),
        "holding_view": holding,
        "watching_view": watching,
        "structure_observations": dict(payload.get("structure_observations") or {}),
        "payload": payload,
        "presentation": presentation,
        "meta": {
            "subwave_tf": meta_in.get("subwave_tf"),
            "is_etf": bool(meta_in.get("is_etf")),
            "is_disposition": bool(meta_in.get("is_disposition")),
            "is_liquidity_frozen": bool(meta_in.get("is_liquidity_frozen")),
            "as_of": meta_in.get("as_of_date") or as_of_raw,
        },
    }


def _ssot_frozen(bundle: Mapping[str, Any]) -> bool:
    meta = dict(bundle.get("meta") or {})
    if bool(meta.get("is_liquidity_frozen")):
        return True
    return str(bundle.get("primary_code") or "") == "LIQUIDITY_FROZEN"


def _ssot_target_map(bundle: Mapping[str, Any]) -> Dict[str, float]:
    """SSOT targets 列 → 畫布 res.targets 字典。空列就是空圖，不准留舊目標。"""
    out: Dict[str, float] = {}
    raw = bundle.get("targets")
    if not raw:
        return out
    items = raw.items() if isinstance(raw, Mapping) else enumerate(raw)
    for idx, item in items:
        name = ""
        px = None
        if isinstance(item, Mapping):
            px = _finite(item.get("target_px") if item.get("target_px") is not None else item.get("linear_target"))
            ratio = item.get("ratio")
            name = _as_text(item.get("label") or item.get("name") or "")
            if not name and ratio is not None:
                name = f"{ratio:g}x"
        else:
            px = _finite(item)
            name = _as_text(idx)
        if px is None or px <= 0:
            continue
        key = name or f"目標{len(out) + 1}"
        if key in out:
            key = f"{key}#{len(out) + 1}"
        out[key] = px
    return out


def _try_set(obj: Any, name: str, value: Any) -> None:
    if obj is None:
        return
    try:
        setattr(obj, name, value)
    except Exception:
        pass


def apply_ssot_to_wave_result(res: Any, ssot_bundle: Optional[Mapping[str, Any]]) -> Any:
    """把 SSOT 方向／三線／目標掛上畫布 res；無包則原樣回傳。

    不准改 res.mode（凍結股尤其不准寫成 LIQUIDITY_FROZEN，否則膠囊變空白）。
    非凍結：防守／失效／目標寫進畫布實際讀的欄。凍結：凍結價＋badge_override。
    """
    if res is None:
        return res
    bundle = dict(ssot_bundle or {})
    if not bundle:
        return res
    keep_mode = getattr(res, "mode", None)
    direction = bundle.get("direction") if bundle.get("direction") in _DIR_OK else None
    verdict = dict(getattr(res, "single_verdict", None) or {})
    if direction:
        verdict["direction"] = direction
    incoming = str(bundle.get("primary_code") or "")
    frozen = _ssot_frozen(bundle)
    if incoming not in {"LIQUIDITY_FROZEN", "INSUFFICIENT_DATA", ""}:
        for key in ("primary_code", "primary_name_zh", "match_status", "launch_allowed"):
            if bundle.get(key) is not None:
                verdict[key] = bundle[key]
    defense = _finite(bundle.get("defense_px"))
    invalidation = _finite(bundle.get("invalidation_px"))
    confirm = _finite(bundle.get("confirm_px"))
    if frozen:
        if invalidation is None:
            invalidation = defense
        if defense is None:
            defense = invalidation
        target_map: Dict[str, float] = {}
    else:
        target_map = _ssot_target_map(bundle)
        for key, val in (("confirm_px", confirm), ("defense_px", defense), ("invalidation_px", invalidation)):
            if val is not None:
                verdict[key] = val
    try:
        res.single_verdict = verdict
    except Exception:
        pass
    try:
        res.telegram_ssot = bundle
    except Exception:
        pass
    if invalidation is not None:
        _try_set(res, "invalidation_price", invalidation)
    _try_set(res, "targets", dict(target_map))
    plan = getattr(res, "plan", None)
    if defense is not None:
        if plan is not None:
            _try_set(plan, "trail_stop", defense)
        vm = getattr(res, "scenario_view", None)
        if vm is not None:
            _try_set(vm, "defense", defense)
    dual = getattr(res, "dual_scenario", None)
    if dual is not None:
        px_list = list(target_map.values())
        for br in (getattr(dual, "primary", None), getattr(dual, "alternate", None)):
            if br is None:
                continue
            _try_set(br, "target_prices", list(px_list))
    if frozen:
        face = getattr(res, "face", None)
        if not isinstance(face, dict):
            face = {}
            _try_set(res, "face", face)
        face["badge_override"] = ("流動性凍結", "成交不足・量價不判", "#334155", "#E2E8F0")
    if keep_mode is not None:
        _try_set(res, "mode", keep_mode)
    return res


def aligned_canvas_prices(res: Any) -> Dict[str, Any]:
    """畫布實際取用欄（套用 SSOT 後）給測試對質，不渲 PNG。"""
    ssot = dict(getattr(res, "telegram_ssot", None) or {})
    plan = getattr(res, "plan", None)
    face = getattr(res, "face", None) or {}
    override = face.get("badge_override") if isinstance(face, Mapping) else None
    return {
        "mode": getattr(res, "mode", None),
        "defense_px": _finite(getattr(plan, "trail_stop", None) if plan is not None else None),
        "invalidation_px": _finite(getattr(res, "invalidation_price", None)),
        "targets": dict(getattr(res, "targets", None) or {}),
        "badge_override": override,
        "frozen": _ssot_frozen(ssot) if ssot else False,
        "ssot_defense": _finite(ssot.get("defense_px")),
        "ssot_invalidation": _finite(ssot.get("invalidation_px")),
    }


INTRADAY_WAIT_FORBIDDEN = "盤中已過確認：等收盤站穩"
_CONCISE_MA = (5, 20, 60)
_CONCISE_BAR_MAX = 80


def _cjk_fontprop(bold: bool = False):
    try:
        from ui_theme import cjk_font

        return cjk_font(bold=bold)
    except Exception:
        pass
    from matplotlib import font_manager

    root = os.path.dirname(os.path.abspath(__file__))
    names = ("NotoSansTC-w860.ttf", "NotoSansTC-w560.ttf") if bold else ("NotoSansTC-w560.ttf",)
    candidates = [os.path.join(root, "fonts", name) for name in names]
    candidates.extend(
        [
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        ]
    )
    for path in candidates:
        if os.path.isfile(path):
            return font_manager.FontProperties(fname=path)
    return font_manager.FontProperties()


def _bar_ohlc(bar: Mapping[str, Any]) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float], Optional[float], str]:
    adj = bar.get("ohlc_adj") if isinstance(bar.get("ohlc_adj"), Mapping) else None
    raw = bar.get("ohlc_raw") if isinstance(bar.get("ohlc_raw"), Mapping) else None
    src = adj or raw or bar
    day = _as_text(bar.get("trade_date") or bar.get("date") or "").replace("-", "")[:8]
    return (
        _finite(src.get("o") if isinstance(src, Mapping) else None),
        _finite(src.get("h") if isinstance(src, Mapping) else None),
        _finite(src.get("l") if isinstance(src, Mapping) else None),
        _finite(src.get("c") if isinstance(src, Mapping) else None),
        _finite(bar.get("volume") or bar.get("est_volume")),
        day,
    )


def _sma(values: Sequence[Optional[float]], window: int) -> List[Optional[float]]:
    out: List[Optional[float]] = []
    buf: List[float] = []
    for val in values:
        if val is None:
            buf = []
            out.append(None)
            continue
        buf.append(float(val))
        if len(buf) > window:
            buf.pop(0)
        out.append(sum(buf) / len(buf) if len(buf) == window else None)
    return out


def telegram_concise_card_copy(bundle: Optional[Mapping[str, Any]]) -> str:
    """從 SSOT presentation／payload 組圖卡中繼文字，不准另算價位或波浪。"""
    data = dict(bundle or {})
    pres = dict(data.get("presentation") or {})
    payload = dict(data.get("payload") or {})
    header = dict(pres.get("header") or {})
    meta = dict(payload.get("meta") or data.get("meta") or {})
    lines = dict(pres.get("three_lines") or {})
    disp = dict(pres.get("disposition_control") or {})
    phase = _as_text(pres.get("market_phase_label") or header.get("market_phase_label"))
    bits: List[str] = []
    sid = _as_text(header.get("symbol") or meta.get("symbol") or "")
    name = _as_text(header.get("name") or "")
    as_of = _as_text(header.get("as_of_date") or meta.get("as_of") or meta.get("as_of_date") or "")
    bits.append(" ".join(x for x in (sid, name, as_of) if x))
    px_txt = _as_text(header.get("price_text") or "")
    chg = _as_text(header.get("change_pct_text") or "")
    if px_txt or chg:
        bits.append(" ".join(x for x in (px_txt, chg) if x))
    verdict = dict(pres.get("verdict") or {})
    primary = _as_text(verdict.get("primary_name_zh") or data.get("primary_name_zh") or "")
    if primary:
        bits.append(primary)
    if phase:
        bits.append(phase)
    if bool(disp.get("active")):
        bits.append(_as_text(disp.get("status_zh") or "處置控盤"))
        window = dict(disp.get("window") or {})
        start = _as_text(window.get("start_date") or "")
        end = _as_text(window.get("end_date") or "")
        if start or end:
            bits.append(f"處置期間 {start}–{end}".strip("–"))
        note = _as_text(disp.get("subwave_note") or "")
        if note:
            bits.append(note)
    confirm = _finite(data.get("confirm_px"))
    defense = _finite(data.get("defense_px"))
    same_cd = confirm is not None and defense is not None and abs(confirm - defense) < 1e-9
    if same_cd:
        bits.append("關鍵多空分界位")
    for row in lines.get("rows") or []:
        if not isinstance(row, Mapping):
            continue
        label = _as_text(row.get("label") or "")
        px_text = _as_text(row.get("px_text") or "")
        dist = _as_text(row.get("dist_text") or "")
        bits.append(" ".join(x for x in (label, px_text, dist) if x))
    tgt_px = _finite(pres.get("primary_target_px"))
    tgt_txt = _as_text(pres.get("primary_target_text") or "")
    if tgt_txt:
        bits.append(tgt_txt)
    elif tgt_px is not None:
        bits.append(f"主目標 {tgt_px:g}")
    log_txt = _as_text(pres.get("log_reference_target_text") or "")
    if log_txt:
        bits.append(log_txt)
    elif _finite(pres.get("log_reference_target_px")) is not None:
        bits.append("等比例參考")
    for piv in payload.get("daily_wave_pivots") or []:
        if not isinstance(piv, Mapping):
            continue
        lab = _as_text(piv.get("label") or piv.get("raw_label") or "")
        if lab:
            bits.append(lab)
    trim = bool(pres.get("subwave_15m_trim_observation"))
    if trim and not bool(disp.get("active")):
        bits.append("15分五小波短線調節觀察")
    rr1 = _finite(data.get("rr1"))
    if rr1 is not None:
        bits.append(f"風報比 {rr1:g}")
    chip_day = _as_text((payload.get("chip_context") or {}).get("inst_as_of") if isinstance(payload.get("chip_context"), Mapping) else "")
    if not chip_day:
        chip_day = _as_text(meta.get("inst_as_of") or "")
    if chip_day:
        bits.append(f"法人 {chip_day}")
    blob = "｜".join(x for x in bits if x)
    return blob.replace(INTRADAY_WAIT_FORBIDDEN, "")


def _level_lines(bundle: Mapping[str, Any]) -> List[Tuple[str, float, str]]:
    pres = dict(bundle.get("presentation") or {})
    rows: List[Tuple[str, float, str]] = []
    confirm = _finite(bundle.get("confirm_px"))
    defense = _finite(bundle.get("defense_px"))
    same_cd = confirm is not None and defense is not None and abs(confirm - defense) < 1e-9
    seen: set = set()
    for row in (dict(pres.get("three_lines") or {}).get("rows") or []):
        if not isinstance(row, Mapping):
            continue
        px = _finite(row.get("px_adj"))
        if px is None:
            continue
        label = _as_text(row.get("label") or row.get("key") or "線")
        if same_cd and _as_text(row.get("key")) in {"confirm", "defense", "defense_invalidation"}:
            label = "關鍵多空分界位"
        key = round(px, 6)
        if key in seen:
            continue
        seen.add(key)
        rows.append((label, px, _as_text(row.get("dist_text") or "")))
    tgt = _finite(pres.get("primary_target_px"))
    if tgt is not None and round(tgt, 6) not in seen:
        rows.append(("主目標", tgt, _as_text(pres.get("primary_target_text") or "")))
    log_px = _finite(pres.get("log_reference_target_px"))
    if log_px is not None and round(log_px, 6) not in seen:
        rows.append(("等比例參考", log_px, _as_text(pres.get("log_reference_target_text") or "等比例參考")))
    return rows


def render_telegram_concise_chart(
    symbol: str,
    db_path: str = "",
    as_of: str = "",
    mode: str = "close",
    out_png: str = "",
    *,
    bundle: Optional[Mapping[str, Any]] = None,
) -> Tuple[str, str, Dict[str, Any]]:
    """Telegram 豎版精簡單圖。只吃 build_telegram_ssot_bundle，不重算價位與波浪。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    sid = _as_text(symbol).strip()
    ssot = dict(bundle) if isinstance(bundle, Mapping) and bundle else build_telegram_ssot_bundle(
        sid, db_path=db_path, as_of=as_of, mode=mode
    )
    if not ssot:
        return "", "精簡單圖暫略。不是買訊。", {}
    payload = dict(ssot.get("payload") or {})
    presentation = dict(ssot.get("presentation") or {})
    header = dict(presentation.get("header") or {})
    copy = telegram_concise_card_copy(ssot)
    caption = "精簡單圖｜與網頁主圖同源同價。不是買訊。"
    fig = None
    path = _as_text(out_png).strip()
    if not path:
        path = os.path.join("/tmp", f"wayne-ssot5a-{_safe_symbol(sid) or 'x'}.png")
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        bars = list(payload.get("bars_daily") or [])[-_CONCISE_BAR_MAX:]
        parsed = [_bar_ohlc(b) for b in bars if isinstance(b, Mapping)]
        parsed = [row for row in parsed if row[1] is not None and row[2] is not None and row[3] is not None]
        fig = plt.figure(figsize=(9.0, 16.0), dpi=120, facecolor="#0F172A")
        gs = fig.add_gridspec(4, 1, height_ratios=[0.9, 3.4, 0.7, 1.5], hspace=0.12)
        ax_h = fig.add_subplot(gs[0, 0])
        ax_k = fig.add_subplot(gs[1, 0])
        ax_v = fig.add_subplot(gs[2, 0], sharex=ax_k)
        ax_s = fig.add_subplot(gs[3, 0])
        for ax in (ax_h, ax_k, ax_v, ax_s):
            ax.set_facecolor("#0F172A")
            ax.tick_params(colors="#94A3B8")
            for spine in ax.spines.values():
                spine.set_color("#334155")
        ax_h.set_xticks([])
        ax_h.set_yticks([])
        ax_s.set_xticks([])
        ax_s.set_yticks([])
        for spine in ax_h.spines.values():
            spine.set_visible(False)
        for spine in ax_s.spines.values():
            spine.set_visible(False)
        fp = _cjk_fontprop()
        fp_b = _cjk_fontprop(True)
        title = " ".join(
            x
            for x in (
                _as_text(header.get("symbol") or sid),
                _as_text(header.get("name") or ""),
                _as_text(header.get("as_of_date") or ""),
            )
            if x
        )
        ax_h.text(0.01, 0.72, title or sid, color="#F8FAFC", fontsize=16, fontproperties=fp_b, transform=ax_h.transAxes)
        verdict_map = presentation.get("verdict") if isinstance(presentation.get("verdict"), Mapping) else {}
        px_line = " ".join(
            x
            for x in (
                _as_text(header.get("price_text") or ""),
                _as_text(header.get("change_pct_text") or ""),
                _as_text((verdict_map or {}).get("primary_name_zh") or ssot.get("primary_name_zh") or ""),
            )
            if x
        )
        ax_h.text(0.01, 0.42, px_line, color="#E2E8F0", fontsize=13, fontproperties=fp, transform=ax_h.transAxes)
        phase = _as_text(presentation.get("market_phase_label") or header.get("market_phase_label") or "")
        ax_h.text(0.01, 0.14, phase, color="#38BDF8", fontsize=12, fontproperties=fp_b, transform=ax_h.transAxes)
        disp = dict(presentation.get("disposition_control") or {})
        if bool(disp.get("active")):
            ax_h.text(
                0.99,
                0.14,
                _as_text(disp.get("status_zh") or "處置控盤"),
                color="#FBBF24",
                fontsize=11,
                fontproperties=fp_b,
                ha="right",
                transform=ax_h.transAxes,
            )
        if parsed:
            xs = list(range(len(parsed)))
            highs = [row[1] for row in parsed]
            lows = [row[2] for row in parsed]
            closes = [row[3] for row in parsed]
            opens = [row[0] if row[0] is not None else row[3] for row in parsed]
            vols = [row[4] or 0.0 for row in parsed]
            width = 0.6
            for i, (o, h, l, c, _v, _d) in enumerate(parsed):
                color = "#F87171" if (c or 0) >= (o or 0) else "#34D399"
                ax_k.vlines(i, l, h, color=color, linewidth=1.0, zorder=2)
                body_lo = min(o or c, c)
                body_hi = max(o or c, c)
                ax_k.add_patch(
                    Rectangle(
                        (i - width / 2.0, body_lo),
                        width,
                        max(body_hi - body_lo, 1e-9),
                        facecolor=color,
                        edgecolor=color,
                        zorder=3,
                    )
                )
                ax_v.add_patch(
                    Rectangle(
                        (i - width / 2.0, 0.0),
                        width,
                        max(float(vols[i]), 0.0),
                        facecolor="#475569",
                        edgecolor="none",
                    )
                )
            ma_colors = {5: "#FBBF24", 20: "#60A5FA", 60: "#C084FC"}
            for win in _CONCISE_MA:
                series = _sma(closes, win)
                ax_k.plot(
                    xs,
                    [v if v is not None else float("nan") for v in series],
                    color=ma_colors.get(win, "#94A3B8"),
                    linewidth=1.0,
                    label=f"MA{win}",
                )
            ymin = min(lows) if lows else 0.0
            ymax = max(highs) if highs else 1.0
            pad = (ymax - ymin) * 0.08 if ymax > ymin else 1.0
            ax_k.set_ylim(ymin - pad, ymax + pad)
            ax_v.set_xlim(-1, len(parsed))
            ax_k.set_xlim(-1, len(parsed))
            date_map = {row[5]: idx for idx, row in enumerate(parsed) if row[5]}
            for seg in payload.get("overlay_segments") or []:
                if not isinstance(seg, Mapping):
                    continue
                if _as_text(seg.get("layer")) != "pattern_bound":
                    continue
                a = dict(seg.get("start_point") or {})
                b = dict(seg.get("end_point") or {})
                da = _as_text(a.get("trade_date") or seg.get("start_date") or "").replace("-", "")[:8]
                db = _as_text(b.get("trade_date") or seg.get("end_date") or "").replace("-", "")[:8]
                if da not in date_map or db not in date_map:
                    continue
                pa = _finite(a.get("price"))
                pb = _finite(b.get("price"))
                if pa is None or pb is None:
                    continue
                ax_k.plot([date_map[da], date_map[db]], [pa, pb], color="#F472B6", linewidth=1.4, zorder=4)
            xs_p, ys_p, labs = [], [], []
            for piv in payload.get("daily_wave_pivots") or []:
                if not isinstance(piv, Mapping):
                    continue
                day = _as_text(piv.get("date") or "").replace("-", "")[:8]
                px = _finite(piv.get("price"))
                lab = _as_text(piv.get("label") or piv.get("raw_label") or "")
                if day not in date_map or px is None or not lab:
                    continue
                xs_p.append(date_map[day])
                ys_p.append(px)
                labs.append(lab)
            if xs_p:
                ax_k.plot(xs_p, ys_p, color="#F8FAFC", linewidth=1.2, marker="o", markersize=4, zorder=5)
                for x, y, lab in zip(xs_p, ys_p, labs):
                    ax_k.annotate(
                        lab,
                        (x, y),
                        textcoords="offset points",
                        xytext=(0, 8),
                        ha="center",
                        color="#FDE68A",
                        fontsize=9,
                        fontproperties=fp_b,
                        zorder=6,
                    )
            line_colors = {
                "確認": "#38BDF8",
                "防守": "#FBBF24",
                "失效": "#F87171",
                "防守=失效": "#FB7185",
                "關鍵多空分界位": "#F472B6",
                "主目標": "#A3E635",
                "等比例參考": "#22D3EE",
            }
            for label, px, dist in _level_lines(ssot):
                color = line_colors.get(label, "#94A3B8")
                ax_k.axhline(px, color=color, linewidth=1.0, linestyle="--", zorder=4)
                ax_k.text(
                    len(parsed) - 0.6,
                    px,
                    f"{label} {px:g} {dist}".strip(),
                    color=color,
                    fontsize=8,
                    fontproperties=fp,
                    ha="right",
                    va="bottom",
                )
            ax_k.legend(loc="upper left", fontsize=8, facecolor="#1E293B", edgecolor="#334155", labelcolor="#E2E8F0")
            ax_v.set_ylabel("量", color="#94A3B8", fontproperties=fp, fontsize=9)
            ax_k.set_ylabel("價", color="#94A3B8", fontproperties=fp, fontsize=9)
            if parsed:
                ax_k.set_xticks([0, len(parsed) // 2, len(parsed) - 1])
                ax_k.set_xticklabels(
                    [parsed[0][5], parsed[len(parsed) // 2][5], parsed[-1][5]],
                    fontproperties=fp,
                    fontsize=8,
                    color="#94A3B8",
                )
        ax_s.text(
            0.02,
            0.96,
            copy.replace("｜", "\n"),
            color="#E2E8F0",
            fontsize=10,
            fontproperties=fp,
            va="top",
            transform=ax_s.transAxes,
            wrap=True,
        )
        fig.savefig(path, format="png", facecolor=fig.get_facecolor(), bbox_inches="tight")
    except Exception:
        path = ""
        caption = "精簡單圖暫略。不是買訊。"
        copy = ""
    finally:
        if fig is not None:
            plt.close(fig)
    meta = {
        "card_copy": copy,
        "confirm_px": ssot.get("confirm_px"),
        "defense_px": ssot.get("defense_px"),
        "invalidation_px": ssot.get("invalidation_px"),
        "primary_target_px": (presentation.get("primary_target_px") if presentation else None),
        "market_phase_label": presentation.get("market_phase_label") if presentation else None,
        "ssot": True,
    }
    return path, caption, meta


FILE_ID_CACHE = TelegramFileIdCache(FILE_ID_CACHE_MAX)
RATE_LIMIT_GATE = GlobalRateLimitGate()
