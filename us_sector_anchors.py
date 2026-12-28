"""族群美股雙錨點。設定在 config/us_sector_anchors.yaml，報價走已收盤日 K。"""
from __future__ import annotations

import json
import os
import statistics
import time
from pathlib import Path
from typing import Dict, Iterable, Optional

ROOT = Path(__file__).resolve().parent
_TMP_CACHE = Path("/tmp/wayne_us_anchor_cache.json")
_DATA_CACHE = ROOT / "data" / "us_anchor_cache.json"
_TTL = 6 * 3600
_GROUP_KEY = "group_ret_3d"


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


def _offline_cache() -> bool:
    for key in ("PYTEST_CURRENT_TEST", "WAYNE_TEST_MODE"):
        val = os.environ.get(key)
        if val and val != "0":
            return True
    return False


def _data_cache_writable() -> bool:
    try:
        parent = _DATA_CACHE.parent
        return parent.is_dir() and os.access(str(parent), os.W_OK)
    except Exception:
        return False


def _cache_file(*, for_write: bool = False) -> Path:
    """測試走 /tmp。讀徑不 mkdir。寫入才選永久碟（不可寫再 /tmp）。"""
    if _offline_cache():
        return _TMP_CACHE
    if for_write:
        return _DATA_CACHE if _data_cache_writable() else _TMP_CACHE
    if _DATA_CACHE.is_file():
        return _DATA_CACHE
    if _TMP_CACHE.is_file():
        return _TMP_CACHE
    return _DATA_CACHE if _data_cache_writable() else _TMP_CACHE


def _load_blob() -> dict:
    path = _cache_file(for_write=False)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _save_blob(data: dict) -> None:
    try:
        path = _cache_file(for_write=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _cache_get() -> dict:
    data = _load_blob()
    if time.time() - float(data.get("ts") or 0) > _TTL:
        return {}
    return dict(data.get("rows") or {})


def _cache_put(rows: dict) -> None:
    data = _load_blob()
    data["ts"] = time.time()
    data["rows"] = rows
    _save_blob(data)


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


def _symbol_ret_3d(sym: str) -> Optional[float]:
    """與 us_overnight._fetch_symbol 同一條 Yahoo 日 K（1d／10d），算近 3 交易日漲跌。"""
    try:
        from us_overnight import _SESSION, _chart_url

        url = _chart_url(sym, interval="1d", range_="10d")
        resp = _SESSION.get(url, timeout=20)
        resp.raise_for_status()
        result = (resp.json().get("chart") or {}).get("result") or []
        if not result:
            return None
        qblock = ((result[0].get("indicators") or {}).get("quote") or [{}])[0]
        closes = [float(x) for x in (qblock.get("close") or []) if x is not None]
        if len(closes) < 4:
            return None
        last = closes[-1]
        prev = closes[-4]
        if prev <= 0:
            return None
        return (last / prev - 1.0) * 100.0
    except Exception:
        return None


def read_cached_group_ret_3d(group_name: str, max_age_hours: float = 72) -> Optional[float]:
    """純唯讀、絕不打外網。回該美股組近 3 交易日漲跌幅或 None。"""
    name = str(group_name or "").strip()
    if not name:
        return None
    rec = (_load_blob().get(_GROUP_KEY) or {}).get(name)
    if isinstance(rec, (int, float)):
        return float(rec)
    if not isinstance(rec, dict):
        return None
    try:
        ts = float(rec.get("ts") or 0)
    except (TypeError, ValueError):
        return None
    if ts <= 0 or time.time() - ts > float(max_age_hours) * 3600.0:
        return None
    try:
        val = rec.get("ret")
        if val is None:
            return None
        out = float(val)
    except (TypeError, ValueError):
        return None
    if out != out:
        return None
    return out


def warm_anchor_ret_3d_cache(groups: Optional[Iterable[str]] = None) -> Dict[str, float]:
    """盤後寫入各組近 3 日漲跌。失敗略過，不炸呼叫端。"""
    all_groups = _load_groups()
    names = list(groups) if groups is not None else list(all_groups)
    blob = _load_blob()
    store = dict(blob.get(_GROUP_KEY) or {})
    written: Dict[str, float] = {}
    now = time.time()
    for name in names:
        spec = all_groups.get(name) or {}
        primary = list(spec.get("primary") or [])
        rets = []
        for sym in primary:
            try:
                val = _symbol_ret_3d(str(sym))
            except Exception:
                val = None
            if val is not None:
                rets.append(float(val))
        if not rets:
            continue
        mean = round(float(statistics.mean(rets)), 4)
        store[str(name)] = {"ret": mean, "ts": now}
        written[str(name)] = mean
    blob[_GROUP_KEY] = store
    _save_blob(blob)
    return written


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
