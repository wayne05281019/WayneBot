"""族群美股雙錨點。設定在 config/us_sector_anchors.yaml，報價走已收盤日 K。"""
from __future__ import annotations

import json
import time
from pathlib import Path

_CACHE = Path("/tmp/wayne_us_anchor_cache.json")
_TTL = 6 * 3600


def _load_groups() -> dict:
    path = Path(__file__).resolve().parent / "config" / "us_sector_anchors.yaml"
    text = path.read_text(encoding="utf-8")
    try:
        import yaml
    except Exception:
        yaml = None
    if yaml is not None:
        data = yaml.safe_load(text) or {}
    else:
        data = _tiny_yaml(text)
    return dict((data or {}).get("groups") or {})


def _tiny_yaml(text: str) -> dict:
    groups: dict = {}
    cur = None
    bucket = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if line.startswith("groups:"):
            continue
        if not line.startswith(" ") and line.endswith(":"):
            continue
        if line.startswith("  ") and not line.startswith("    ") and line.strip().endswith(":"):
            cur = line.strip()[:-1]
            groups[cur] = {}
            bucket = None
            continue
        if cur is None:
            continue
        body = line.strip()
        if body.startswith("primary:"):
            groups[cur]["primary"] = _syms(body.split(":", 1)[1])
        elif body.startswith("verify:"):
            groups[cur]["verify"] = _syms(body.split(":", 1)[1])
        elif body.startswith("note:"):
            groups[cur]["note"] = body.split(":", 1)[1].strip()
    return {"groups": groups}


def _syms(blob: str) -> list:
    s = blob.strip().strip("[]")
    return [p.strip() for p in s.split(",") if p.strip()]


def _cache_get() -> dict:
    try:
        data = json.loads(_CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if time.time() - float(data.get("ts") or 0) > _TTL:
        return {}
    return dict(data.get("rows") or {})


def _cache_put(rows: dict) -> None:
    try:
        _CACHE.write_text(
            json.dumps({"ts": time.time(), "rows": rows}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass


def _quote(sym: str, cached: dict):
    hit = cached.get(sym)
    if isinstance(hit, dict) and hit.get("pct") is not None:
        return hit
    try:
        from us_overnight import _fetch_symbol

        row = _fetch_symbol(sym) or {}
    except Exception:
        row = {}
    pct = row.get("pct")
    if pct is None:
        return None
    out = {"pct": float(pct), "px": row.get("price"), "session": row.get("session") or ""}
    cached[sym] = out
    return out


def anchor_line(theme: str) -> str:
    """一行雙錨點。單檔缺資料就略過該檔，整組都沒有才說這組暫缺。"""
    name = str(theme or "").replace("★", "").strip()
    groups = _load_groups()
    spec = groups.get(name) or {}
    if not spec:
        return "美股雙錨點：這組沒有對照設定"
    primary = list(spec.get("primary") or [])
    verify = list(spec.get("verify") or [])
    note = str(spec.get("note") or "").strip()
    cached = _cache_get()
    bits = []
    for sym in primary + verify:
        q = _quote(sym, cached)
        if not q:
            bits.append(f"{sym} 暫無")
            continue
        role = "主錨" if sym in primary else "驗證"
        bits.append(f"{sym}{role} {q['pct']:+.1f}%")
    _cache_put(cached)
    if not bits or all("暫無" in b for b in bits):
        return "美股雙錨點：這組報價暫缺"
    extra = f"（{note}）" if note else ""
    return "美股雙錨點：" + "｜".join(bits) + extra
