# -*- coding: utf-8 -*-
"""奇兵選股 HTTP 處理（掛在 main.HealthHandler）。"""
from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from types import FunctionType
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs

logger = logging.getLogger("WayneBot.ThemeScreenerHttp")


def _json_bytes(payload: Any, code: int = 200) -> Tuple[int, bytes, str]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return code, body, "application/json; charset=utf-8"


def _csv_list(qs: Dict[str, List[str]], key: str) -> Optional[List[str]]:
    raw = qs.get(key) or []
    if not raw:
        return None
    out: List[str] = []
    for item in raw:
        for part in str(item).split(","):
            p = part.strip()
            if p:
                out.append(p)
    return out or None


def _f(qs: Dict[str, List[str]], key: str) -> Optional[float]:
    raw = (qs.get(key) or [None])[0]
    if raw is None or raw == "":
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _i(qs: Dict[str, List[str]], key: str, default: int = 0) -> int:
    raw = (qs.get(key) or [None])[0]
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _connect_readonly(db_path: str) -> sqlite3.Connection:
    """mode=ro：庫檔不存在就拋錯，不建空檔、不寫任何列。"""
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _readonly_queries() -> Tuple[Callable[..., Any], Callable[..., Any], Callable[..., Any]]:
    """theme_concepts 的查詢函式一進場就 ensure_concept_tags（建表＋逐列 UPDATE）。

    同一份函式碼綁到私有命名空間：寫庫入口換成 no-op、連線換成唯讀。
    theme_concepts 模組本身不動，寫入端點與排程照舊。
    """
    import theme_concepts

    ns = dict(vars(theme_concepts))
    ns["ensure_concept_tags"] = lambda _db_path: {}
    ns["_connect"] = _connect_readonly
    for name in ("list_concepts", "screen_stocks", "run_preset"):
        fn = ns[name]
        bound = FunctionType(fn.__code__, ns, name, fn.__defaults__, fn.__closure__)
        bound.__kwdefaults__ = fn.__kwdefaults__
        ns[name] = bound
    return ns["list_concepts"], ns["screen_stocks"], ns["run_preset"]


def _degraded(route: str, exc: Exception, empty: Dict[str, Any]) -> Tuple[int, bytes, str]:
    """庫不存在／缺表／鎖住：誠實回空清單並標 degraded，不回 500。"""
    logger.warning("screener 唯讀降級 route=%s: %s", route, exc)
    return _json_bytes({"ok": True, "degraded": True, **empty})


def handle_screener_get(route: str, path_with_qs: str, db_path: str) -> Optional[Tuple[int, bytes, str]]:
    """回傳 (code, body, content_type)；非選股路由回 None。

    GET 一律唯讀；建表與 bootstrap 由開機背景、行情庫復原與 /ops/theme-bootstrap 負責。
    """
    if route == "/screener":
        html_path = Path(__file__).resolve().parent / "static" / "screener.html"
        if not html_path.is_file():
            return _json_bytes({"ok": False, "error": "screener.html missing"}, 500)
        return 200, html_path.read_bytes(), "text/html; charset=utf-8"

    if route == "/api/screener/concepts":
        list_concepts = _readonly_queries()[0]
        try:
            warzones = _group_warzones(list_concepts(db_path))
        except sqlite3.Error as exc:
            return _degraded(route, exc, {"warzones": []})
        return _json_bytes({"ok": True, "warzones": warzones})

    if route == "/api/screener/presets":
        from theme_concepts import PRESETS

        return _json_bytes(
            {
                "ok": True,
                "presets": [
                    {"id": k, "label": v.get("label") or k} for k, v in PRESETS.items()
                ],
            }
        )

    if route == "/api/screener/stocks":
        _list, screen_stocks, run_preset = _readonly_queries()
        qs = parse_qs(path_with_qs.split("?", 1)[1]) if "?" in path_with_qs else {}
        preset = ((qs.get("preset") or [""])[0] or "").strip()
        limit = _i(qs, "limit", 200)
        if preset:
            try:
                rows = run_preset(db_path, preset, limit=limit)
            except sqlite3.Error as exc:
                return _degraded(route, exc, {"preset": preset, "count": 0, "stocks": []})
            return _json_bytes({"ok": True, "preset": preset, "count": len(rows), "stocks": rows})
        exclude_nc = ((qs.get("exclude_needs_check") or ["true"])[0] or "true").lower() not in (
            "0",
            "false",
            "no",
        )
        try:
            rows = screen_stocks(
                db_path,
                concept_codes=_csv_list(qs, "concept_codes"),
                major_sectors=_csv_list(qs, "major_sectors"),
                sub_sectors=_csv_list(qs, "sub_sectors"),
                purity_grades=_csv_list(qs, "purity_grades"),
                min_capital_b=_f(qs, "min_capital_b"),
                max_capital_b=_f(qs, "max_capital_b"),
                min_market_cap_b=_f(qs, "min_market_cap_b"),
                max_market_cap_b=_f(qs, "max_market_cap_b"),
                markets=_csv_list(qs, "markets"),
                min_hot_tags=_i(qs, "min_hot_tags", 0),
                exclude_needs_check=exclude_nc,
                keyword=((qs.get("keyword") or [""])[0] or "").strip(),
                concept_mode=((qs.get("concept_mode") or ["any"])[0] or "any").strip(),
                limit=limit,
            )
        except sqlite3.Error as exc:
            return _degraded(route, exc, {"count": 0, "stocks": []})
        return _json_bytes({"ok": True, "count": len(rows), "stocks": rows})

    return None


def handle_screener_post(route: str, raw_body: bytes, db_path: str) -> Optional[Tuple[int, bytes, str]]:
    if route != "/api/screener/override":
        return None
    from theme_concepts import override_stock_tags

    try:
        data = json.loads(raw_body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return _json_bytes({"ok": False, "error": "invalid json"}, 400)
    sid = str(data.get("stock_id") or "").strip()
    if not sid:
        return _json_bytes({"ok": False, "error": "stock_id required"}, 400)
    concepts = data.get("concepts") or []
    # [{code, purity, rationale}]
    concept_tuples = []
    for c in concepts:
        if not isinstance(c, dict):
            continue
        code = str(c.get("code") or "").strip()
        if not code:
            continue
        concept_tuples.append(
            (
                code,
                str(c.get("purity") or "B"),
                str(c.get("rationale") or ""),
            )
        )
    try:
        out = override_stock_tags(
            db_path,
            stock_id=sid,
            concept_codes=concept_tuples or None,
            core_major=(str(data.get("core_major") or "").strip() or None),
            core_sub=(str(data.get("core_sub") or "").strip() or None),
            core_purity=str(data.get("core_purity") or "B"),
            rationale=str(data.get("rationale") or ""),
        )
        return _json_bytes(out)
    except Exception as exc:
        return _json_bytes({"ok": False, "error": str(exc)}, 400)


def _group_warzones(concepts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    buckets: Dict[int, Dict[str, Any]] = {}
    for c in concepts:
        wz = int(c.get("warzone") or 0)
        if wz not in buckets:
            buckets[wz] = {
                "warzone": wz,
                "name": c.get("concept_group") or "",
                "concepts": [],
            }
        buckets[wz]["concepts"].append(c)
    return [buckets[k] for k in sorted(buckets)]
