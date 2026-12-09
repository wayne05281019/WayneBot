# -*- coding: utf-8 -*-
"""奇兵選股 HTTP 處理（掛在 main.HealthHandler）。"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs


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


def handle_screener_get(route: str, path_with_qs: str, db_path: str) -> Optional[Tuple[int, bytes, str]]:
    """回傳 (code, body, content_type)；非選股路由回 None。"""
    from theme_concepts import ensure_concept_tags, list_concepts, run_preset, screen_stocks

    if route.startswith("/api/screener") or route == "/screener":
        # 確保 38 列；若全庫 CONCEPT 映射為 0 則同步 bootstrap 一次（Render 冷啟）
        try:
            ensure_concept_tags(db_path)
            from theme_taxonomy import TAG_CONCEPT, _connect

            conn = _connect(db_path)
            try:
                n = int(
                    conn.execute(
                        """
                        SELECT COUNT(*) FROM stock_tag_mapping m
                          JOIN taxonomy_tags t ON t.tag_id=m.tag_id
                         WHERE t.tag_type=?
                        """,
                        (TAG_CONCEPT,),
                    ).fetchone()[0]
                )
                stock_n = int(conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0])
                cap_n = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM stocks WHERE capital_twd IS NOT NULL AND capital_twd > 0"
                    ).fetchone()[0]
                )
            finally:
                conn.close()
            # CONCEPT 映射空，或已是全市場規模卻股本覆蓋過低（行情庫復原蓋掉快照）→ 重跑
            # 小測試庫（<1500）不自動全量 bootstrap，避免單元測卡住打官方總表
            need_boot = n == 0 or (
                stock_n >= 1500 and stock_n > 0 and (cap_n / stock_n) < 0.95
            )
            if need_boot:
                import importlib.util
                from pathlib import Path as _P

                spec = importlib.util.spec_from_file_location(
                    "bootstrap_theme_for_screener",
                    _P(__file__).resolve().parent
                    / "scripts"
                    / "bootstrap_theme_for_screener.py",
                )
                mod = importlib.util.module_from_spec(spec)
                assert spec and spec.loader
                spec.loader.exec_module(mod)
                mod.bootstrap(db_path)
        except Exception:
            pass

    if route == "/screener":
        from pathlib import Path

        html_path = Path(__file__).resolve().parent / "static" / "screener.html"
        if not html_path.is_file():
            return _json_bytes({"ok": False, "error": "screener.html missing"}, 500)
        return 200, html_path.read_bytes(), "text/html; charset=utf-8"

    if route == "/api/screener/concepts":
        return _json_bytes({"ok": True, "warzones": _group_warzones(list_concepts(db_path))})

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
        qs = parse_qs(path_with_qs.split("?", 1)[1]) if "?" in path_with_qs else {}
        preset = ((qs.get("preset") or [""])[0] or "").strip()
        limit = _i(qs, "limit", 200)
        if preset:
            rows = run_preset(db_path, preset, limit=limit)
            return _json_bytes({"ok": True, "preset": preset, "count": len(rows), "stocks": rows})
        exclude_nc = ((qs.get("exclude_needs_check") or ["true"])[0] or "true").lower() not in (
            "0",
            "false",
            "no",
        )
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
