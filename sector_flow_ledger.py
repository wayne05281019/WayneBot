# -*- coding: utf-8 -*-
"""CMoney 144 鏈五態連續性資金帳本（PIT）。非買訊；GET 一律 persist=False。"""
from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import statistics
import threading
import time
from collections import OrderedDict
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

TAIPEI = ZoneInfo("Asia/Taipei")
ROOT = Path(__file__).resolve().parent
SEED_TAGS = ROOT / "docs" / "expert_notes" / "產業鏈" / "seed_tags.yaml"
THEME_JSON = ROOT / "docs" / "expert_notes" / "產業鏈" / "theme_consensus_dict_202612.json"

FLOW_STATE_ZH = {
    "ignite": "啟動擴散",
    "buildup": "蓄勢",
    "rotate_out": "舊主流輪出",
    "safe_haven": "紅燈避風港",
    "neutral": "一般／降溫",
}
TABS = ("buildup", "ignite", "safe_haven", "rotate_out")
OVERHEAT_20D_PCT = 25.0
SHARE_IGNITE = 1.3
ADV_IGNITE = 0.60
EXCESS_IGNITE = 1.5
SHARE_BUILD = 1.05
ADV_BUILD = 0.50
MIN_FLOW_TURNOVER_SHARE = 0.003
MIN_FLOW_STOCK_COUNT = 3
PRIOR_MEAN_RATIO_FLOOR = 0.001
ROTATE_OUT_ADV_CAP = 0.80
TWII_COUNTER = -1.0
TWII_HAVEN = -2.0
EXCESS_HAVEN = 1.0
ADV_HAVEN = 0.50
LIMIT_UP_PCT = 9.5
STRONG_PCT = 5.0
LEADER_VOL_MULT = 3.0
OTF_WINDOW = 10
BACKFILL_DAYS = 60
LEADER_LOOKBACK = 120

# CMoney 鏈末段／關鍵詞 → yaml 既有組名。缺組誠實 None，不准改 yaml、不准個股硬接。
_US_ALIASES: Tuple[Tuple[str, str], ...] = (
    ("PCB-材料設備", "PCB"),
    ("PCB-製造", "PCB"),
    ("PCB", "PCB"),
    ("記憶體製造", "記憶體"),
    ("記憶體", "記憶體"),
    ("光通訊", "光通訊"),
    ("被動元件", "被動元件"),
    ("IC-設計", "IC設計"),
    ("IC設計", "IC設計"),
    ("低軌衛星", "低軌衛星"),
    ("AI半導體", "AI半導體"),
    ("功率半導體", "功率半導體"),
    ("半導體設備", "設備"),
    ("散熱", "散熱"),
    ("重電", "重電"),
    ("航運", "航運"),
    ("鋼鐵", "鋼鐵"),
    ("金控", "金控"),
    ("品牌電腦", "品牌電腦"),
    ("太陽能", "太陽能"),
    ("汽車零組件", "汽車"),
    ("汽車", "汽車"),
    ("電信", "電信"),
    ("機器人", "機器人"),
    ("檢測驗證", "檢測驗證"),
    ("電源供應器", "電源"),
    ("電源", "電源"),
    ("電池", "電池"),
    ("塑膠", "塑化"),
    ("塑化", "塑化"),
    ("航空", "航空"),
    ("ASIC", "ASIC"),
    ("光學", "光學"),
    ("電子中游-網通", "網通"),
    ("軟體-系統整合", "系統整合"),
    ("電子下游-工業電腦", "工業電腦"),
)

_COLS = (
    "trade_date", "chain", "stock_count", "turnover_twd", "turnover_share",
    "share_ratio_5d", "adv_ratio", "excess_ret", "limit_up_count", "flow_state",
    "streak_days", "heat_slope_3d", "counter_trend_ignite", "leader_symbol",
    "leader_broken", "wash_dish_warning", "us_anchor_group", "us_anchor_ret_3d",
    "updated_at", "vanguard_symbol", "chain_rotation_zh",
)


def _ymd(raw: Any) -> str:
    text = str(raw or "").replace("-", "")[:8]
    return text if len(text) == 8 and text.isdigit() else ""


def _now() -> str:
    return datetime.now(TAIPEI).isoformat(timespec="seconds")


_RO_TIMEOUT_S = 0.4
_RO_BUSY_MS = 400
_HEAT_FLIGHT_WAIT_S = 1.5


def _ro(db_path: str) -> sqlite3.Connection:
    raw = os.fspath(db_path)
    if isinstance(raw, bytes):
        raw = os.fsdecode(raw)
    raw = str(raw or "")
    if raw == ":memory:" or raw.startswith(":memory:"):
        conn = sqlite3.connect(raw, timeout=_RO_TIMEOUT_S)
    else:
        if raw.startswith("file:"):
            uri = raw
            if "mode=" not in uri:
                uri += ("&" if "?" in uri else "?") + "mode=ro"
        else:
            uri = Path(raw).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=_RO_TIMEOUT_S)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={int(_RO_BUSY_MS)}")
    conn.execute("PRAGMA query_only=ON")
    return conn


def _rw(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    return conn


def _num(raw: Any) -> Optional[float]:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return val


def _table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return bool(row)


def map_us_anchor_group(chain: str) -> Optional[str]:
    """鏈級對照 yaml 組名。未映射冷門鏈（如 LED）誠實 None。"""
    text = str(chain or "").strip()
    if not text:
        return None
    for needle, group in _US_ALIASES:
        if needle in text:
            return group
    return None


@lru_cache(maxsize=1)
def _us_groups() -> Dict[str, Any]:
    try:
        from us_sector_anchors import _load_groups

        return dict(_load_groups() or {})
    except Exception:
        return {}


def us_anchor_for_chain(chain: str, conn: Optional[sqlite3.Connection] = None) -> Tuple[Optional[str], Optional[float]]:
    group = map_us_anchor_group(chain)
    if not group:
        return None, None
    groups = _us_groups()
    if group not in groups:
        return None, None
    ret = _us_ret_3d(group, groups, conn)
    return group, ret


def _us_ret_3d(group: str, groups: Dict[str, Any], conn: Optional[sqlite3.Connection]) -> Optional[float]:
    try:
        from us_sector_anchors import read_cached_group_ret_3d

        hit = read_cached_group_ret_3d(group)
        if hit is not None:
            return round(float(hit), 4)
    except Exception:
        pass
    spec = groups.get(group) or {}
    primary = list(spec.get("primary") or [])
    if conn is not None:
        rets = []
        for sym in primary:
            rows = conn.execute(
                "SELECT close FROM index_daily WHERE symbol=? AND close>0 ORDER BY date DESC LIMIT 4",
                (sym,),
            ).fetchall() if _table(conn, "index_daily") else []
            if len(rows) >= 4:
                last = _num(rows[0][0])
                prev = _num(rows[3][0])
                if last and prev and prev > 0:
                    rets.append((last / prev - 1.0) * 100.0)
        if rets:
            return round(float(statistics.mean(rets)), 4)
    return None


HEATMAP_MEMBER_CAP = 24


def _load_mapping(conn: sqlite3.Connection) -> Dict[str, str]:
    if not _table(conn, "stock_fine_industry"):
        return {}
    out: Dict[str, str] = {}
    for sid, chain in conn.execute(
        "SELECT stock_id, chain FROM stock_fine_industry WHERE IFNULL(chain,'')!=''"
    ):
        key = str(sid or "").strip()
        name = str(chain or "").strip()
        if key and name:
            out[key] = name
    return out


def _mapping_get(mapping: Dict[str, str], sid: str) -> str:
    raw = str(sid or "").strip()
    if not raw:
        return ""
    return (
        str(mapping.get(raw) or "")
        or str(mapping.get(raw.upper()) or "")
        or str(mapping.get(raw.lower()) or "")
    )


def canonical_chain_name(query: str, mapping: Optional[Dict[str, str]] = None) -> str:
    """權威全名、短名或代號 → 產業鏈全名。找不到回空字串。"""
    q = str(query or "").strip()
    mapping = dict(mapping or {})
    if not q:
        return ""
    hit = _mapping_get(mapping, q)
    if hit:
        return hit
    chains = sorted({str(v) for v in mapping.values() if v}, key=len, reverse=True)
    if q in chains:
        return q
    for full, short in _US_ALIASES:
        if q == short or q == full:
            if full in chains:
                return full
            for chain in chains:
                if short in chain or full in chain:
                    return chain
    for chain in chains:
        if chain.endswith("-" + q) or chain.endswith(q) or q == chain:
            return chain
    return ""


def _disposition_ids(conn: sqlite3.Connection, as_of: str) -> set:
    day = _ymd(as_of)
    if not day or not _table(conn, "disposition_notices"):
        return set()
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(disposition_notices)")}
    if "stock_id" not in cols:
        return set()
    start_col = "start_ymd" if "start_ymd" in cols else ("start" if "start" in cols else "")
    end_col = "end_ymd" if "end_ymd" in cols else ("end" if "end" in cols else "")
    try:
        if start_col and end_col:
            rows = conn.execute(
                f"SELECT stock_id FROM disposition_notices "
                f"WHERE replace(CAST({start_col} AS TEXT),'-','')<=? "
                f"AND ({end_col} IS NULL OR {end_col}='' OR replace(CAST({end_col} AS TEXT),'-','')>=?)",
                (day, day),
            ).fetchall()
        else:
            rows = conn.execute("SELECT stock_id FROM disposition_notices").fetchall()
    except sqlite3.OperationalError:
        return set()
    return {str(r[0] or "").strip() for r in rows if r and r[0]}


def _member_card(
    sid: str,
    name: str,
    quote: Optional[Dict[str, Any]],
    *,
    disposed: bool = False,
) -> Dict[str, Any]:
    q = quote or {}
    close = _num(q.get("close"))
    chg = _num(q.get("pct"))
    if chg is None:
        chg = _num(q.get("chg_pct"))
    return {
        "symbol": sid,
        "name": name or "",
        "close": None if close is None else round(float(close), 4),
        "chg_pct": None if chg is None else round(float(chg), 4),
        "turnover": float(q.get("turnover_twd") or 0.0),
        "is_disposition": bool(disposed),
    }


def _stats_from_members(members: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    rows = list(members or [])
    adv = dec = flat = 0
    chgs: List[float] = []
    for row in rows:
        chg = _num(row.get("chg_pct"))
        if chg is None:
            flat += 1
            continue
        chgs.append(float(chg))
        if chg > 1e-9:
            adv += 1
        elif chg < -1e-9:
            dec += 1
        else:
            flat += 1
    n = len(rows)
    avg = round(sum(chgs) / len(chgs), 4) if chgs else None
    ratio = round(adv / n, 4) if n else None
    return {
        "member_count": n,
        "adv_count": adv,
        "dec_count": dec,
        "flat_count": flat,
        "adv_ratio": ratio,
        "avg_chg_pct": avg,
    }


def _chain_members_list(
    mapping: Dict[str, str],
    chain: str,
    names: Dict[str, str],
    day_q: Dict[str, Dict[str, Any]],
    disposed: set,
    *,
    cap: int = HEATMAP_MEMBER_CAP,
    include_disposition: bool = False,
) -> List[Dict[str, Any]]:
    sids = [sid for sid, name in mapping.items() if name == chain]
    seen = set()
    uniq: List[str] = []
    for sid in sids:
        key = str(sid)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(key)
    cards = [
        _member_card(sid, names.get(sid, ""), day_q.get(sid), disposed=sid in disposed)
        for sid in uniq
    ]
    cards.sort(key=lambda r: (-float(r.get("turnover") or 0), str(r.get("symbol") or "")))
    if cap and len(cards) > cap:
        cards = cards[:cap]
    if not include_disposition:
        for row in cards:
            row.pop("is_disposition", None)
    return cards


def _load_names(conn: sqlite3.Connection, sids: Sequence[str]) -> Dict[str, str]:
    names: Dict[str, str] = {}
    if not sids:
        return names
    if _table(conn, "stock_universe"):
        for i in range(0, len(sids), 400):
            chunk = list(sids[i:i + 400])
            q = ",".join("?" * len(chunk))
            for sid, name in conn.execute(
                f"SELECT stock_id, stock_name FROM stock_universe WHERE stock_id IN ({q})",
                chunk,
            ):
                names[str(sid)] = str(name or "")
    return names


def _secondary_tags(sid: str) -> List[str]:
    tags: List[str] = []
    seen = set()
    data = _theme_json()
    by_sid = (data or {}).get("by_sid") or {}
    rec = by_sid.get(str(sid)) or by_sid.get(str(sid).zfill(4)) or {}
    for item in rec.get("tags") or []:
        if not isinstance(item, dict):
            continue
        for key in ("minor", "major"):
            val = str(item.get(key) or "").strip()
            if val and val not in seen:
                seen.add(val)
                tags.append(val)
    for val in _seed_tags_for(sid):
        if val and val not in seen:
            seen.add(val)
            tags.append(val)
    return tags


_THEME_CACHE: Optional[Dict[str, Any]] = None
_SEED_CACHE: Optional[Dict[str, List[str]]] = None
_HEAT_LOCK = threading.Lock()
_HEAT_FLIGHT = threading.Lock()
_HEAT_LRU: "OrderedDict[Any, Tuple[float, float, Any]]" = OrderedDict()
_HEAT_LAST_OK: "OrderedDict[Any, Tuple[float, Any]]" = OrderedDict()
_HEAT_MAX = 16
_HEAT_LAST_OK_S = 1800.0


def _theme_json() -> Dict[str, Any]:
    global _THEME_CACHE
    if _THEME_CACHE is not None:
        return _THEME_CACHE
    if not THEME_JSON.is_file():
        _THEME_CACHE = {}
        return _THEME_CACHE
    try:
        _THEME_CACHE = json.loads(THEME_JSON.read_text(encoding="utf-8")) or {}
    except Exception:
        _THEME_CACHE = {}
    return _THEME_CACHE


def _seed_tags_for(sid: str) -> List[str]:
    table = _seed_index()
    return list(table.get(str(sid)) or [])


def _seed_index() -> Dict[str, List[str]]:
    global _SEED_CACHE
    if _SEED_CACHE is not None:
        return _SEED_CACHE
    _SEED_CACHE = {}
    if not SEED_TAGS.is_file():
        return _SEED_CACHE
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(SEED_TAGS.read_text(encoding="utf-8")) or {}
    except Exception:
        return _SEED_CACHE
    for major in data.get("taxonomy") or []:
        maj = str((major or {}).get("major_sector") or "").strip()
        for sub in (major or {}).get("sub_sectors") or []:
            minor = str((sub or {}).get("sub_sector") or "").strip()
            for stock in (sub or {}).get("stocks") or []:
                key = str((stock or {}).get("stock_id") or "").strip()
                if not key:
                    continue
                bits = [x for x in (maj, minor) if x]
                if bits:
                    _SEED_CACHE.setdefault(key, [])
                    for bit in bits:
                        if bit not in _SEED_CACHE[key]:
                            _SEED_CACHE[key].append(bit)
    return _SEED_CACHE


def _turnover_twd(turnover_k: Any, volume: Any, close: Any) -> float:
    tk = _num(turnover_k)
    if tk is not None and tk > 0:
        return tk * 1000.0
    vol = _num(volume) or 0.0
    px = _num(close) or 0.0
    return vol * px * 1000.0


def _load_quotes(
    conn: sqlite3.Connection, sids: Sequence[str], start: str, end: str
) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """一次 JOIN 撈視窗日 K，date -> sid -> 欄位。"""
    out: Dict[str, Dict[str, Dict[str, Any]]] = {}
    if not start or not end or not _table(conn, "daily_quotes"):
        return out
    old_rf = conn.row_factory
    conn.row_factory = None
    try:
        if _table(conn, "stock_fine_industry"):
            raw = conn.execute(
                "SELECT d.date, d.stock_id, d.open, d.high, d.close, d.volume, d.turnover_k, d.pct_change "
                "FROM daily_quotes d INNER JOIN stock_fine_industry f ON f.stock_id=d.stock_id "
                "WHERE d.date BETWEEN ? AND ? AND IFNULL(f.chain,'')!=''",
                (start, end),
            ).fetchall()
        else:
            if not sids:
                return out
            raw = []
            for i in range(0, len(sids), 400):
                chunk = list(sids[i:i + 400])
                q = ",".join("?" * len(chunk))
                raw.extend(
                    conn.execute(
                        f"SELECT date, stock_id, open, high, close, volume, turnover_k, pct_change "
                        f"FROM daily_quotes WHERE date BETWEEN ? AND ? AND stock_id IN ({q})",
                        [start, end, *chunk],
                    ).fetchall()
                )
    finally:
        conn.row_factory = old_rf
    for date, sid, opn, high, close, vol, tk, pct in raw:
        day = _ymd(date)
        if not day:
            continue
        out.setdefault(day, {})[str(sid)] = {
            "open": _num(opn),
            "high": _num(high),
            "close": _num(close),
            "volume": _num(vol) or 0.0,
            "turnover_twd": _turnover_twd(tk, vol, close),
            "pct": _num(pct),
        }
    return out


def _leader_avg_scores(conn: sqlite3.Connection, start: str, end: str) -> Dict[str, float]:
    """一次 SQL 聚合近窗成交額，供龍頭池排序（避免 Python 120 日雙層迴圈）。"""
    if not start or not end or not _table(conn, "daily_quotes"):
        return {}
    old = conn.row_factory
    conn.row_factory = None
    try:
        if _table(conn, "stock_fine_industry"):
            rows = conn.execute(
                "SELECT d.stock_id, AVG(CASE WHEN IFNULL(d.turnover_k,0)>0 "
                "THEN d.turnover_k ELSE IFNULL(d.volume,0)*IFNULL(d.close,0) END) "
                "FROM daily_quotes d INNER JOIN stock_fine_industry f ON f.stock_id=d.stock_id "
                "WHERE d.date BETWEEN ? AND ? AND IFNULL(f.chain,'')!='' "
                "GROUP BY d.stock_id",
                (start, end),
            ).fetchall()
        else:
            rows = []
    finally:
        conn.row_factory = old
    return {str(sid): float(val or 0) for sid, val in rows if sid}


def _trade_dates(conn: sqlite3.Connection, as_of: str, n: int) -> List[str]:
    """交易日列：優先 index_daily TWII（小表），避免掃完整 daily_quotes DISTINCT。"""
    n = max(int(n or 1), 1)
    days: List[str] = []
    if _table(conn, "index_daily"):
        days = [
            _ymd(r[0])
            for r in conn.execute(
                "SELECT DISTINCT date FROM index_daily "
                "WHERE (symbol='TWII' OR symbol='^TWII') AND date<=? "
                "ORDER BY date DESC LIMIT ?",
                (as_of, n),
            )
        ]
        days = sorted(d for d in days if d)
    if len(days) >= min(n, 5):
        return days
    if _table(conn, "daily_quotes"):
        extra = [
            _ymd(r[0])
            for r in conn.execute(
                "SELECT DISTINCT date FROM daily_quotes WHERE date<=? ORDER BY date DESC LIMIT ?",
                (as_of, n),
            )
        ]
        days = sorted(set(days) | {d for d in extra if d})
    return days[-n:] if len(days) > n else days


def _db_mtime(db_path: str) -> int:
    try:
        return int(Path(db_path).resolve().stat().st_mtime_ns)
    except OSError:
        return 0


def _heat_ttl() -> float:
    now = datetime.now(TAIPEI)
    if now.weekday() < 5:
        mins = now.hour * 60 + now.minute
        if 9 * 60 <= mins <= 13 * 60 + 30:
            return 300.0
    return 300.0


def _heat_busy(db_path: str = "") -> bool:
    try:
        from busy_window_notice import is_busy_window_active

        return bool(is_busy_window_active(db_path=str(db_path or ""), reclaim_stale=False))
    except Exception:
        return False


def _heat_last_get(key: Any) -> Any:
    now = time.monotonic()
    with _HEAT_LOCK:
        hit = _HEAT_LAST_OK.get(key)
        if not hit:
            return None
        ts, val = hit
        if now - ts > _HEAT_LAST_OK_S:
            return None
        return val


def _heat_last_put(key: Any, val: Any) -> None:
    with _HEAT_LOCK:
        _HEAT_LAST_OK[key] = (time.monotonic(), val)
        _HEAT_LAST_OK.move_to_end(key)
        while len(_HEAT_LAST_OK) > _HEAT_MAX:
            _HEAT_LAST_OK.popitem(last=False)


def _heat_last_any_for_path(path: str) -> Any:
    """同庫路徑任一合理保底；不限 busy_gate。"""
    now = time.monotonic()
    with _HEAT_LOCK:
        for key, hit in reversed(list(_HEAT_LAST_OK.items())):
            if not hit:
                continue
            ts, val = hit
            if now - ts > _HEAT_LAST_OK_S:
                continue
            if isinstance(key, tuple) and key and str(key[0]) == str(path):
                return val
    return None


def _sqlite_locked(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _empty_heatmap_bundle(as_of_day: str, regime: str) -> Dict[str, Any]:
    tabs = {k: [] for k in TABS}
    payload = {
        "ok": True,
        "as_of": as_of_day,
        "macro_regime": regime,
        "default_tab": "buildup",
        "source": "locked_fallback",
        "stale": True,
        "tabs": tabs,
        "all_chains": [],
        "counter_clusters": [],
        "counts": {**{k: 0 for k in TABS}, "neutral": 0},
        "note": "CMoney 144 鏈為唯一母體；次級標籤不改名次。非買訊。",
        "chain_tab": {},
        "chain_tab_index": {},
    }
    return {"payload": payload, "ranked": [], "mapping": {}}


def _mark_heatmap_stale(bundle: Dict[str, Any]) -> Dict[str, Any]:
    payload = dict((bundle or {}).get("payload") or {})
    payload["stale"] = True
    if not payload.get("source"):
        payload["source"] = "locked_fallback"
    return {
        "payload": payload,
        "ranked": list((bundle or {}).get("ranked") or []),
        "mapping": dict((bundle or {}).get("mapping") or {}),
    }


def _heat_held_or_empty(path: str, as_of_day: str, regime: str) -> Dict[str, Any]:
    held = (
        _heat_last_get((path, as_of_day, regime))
        or _heat_last_get((path, "", regime))
        or _heat_last_any_for_path(path)
    )
    if held is not None:
        return _mark_heatmap_stale(held)
    return _empty_heatmap_bundle(as_of_day, regime)


def clear_heatmap_cache() -> None:
    with _HEAT_LOCK:
        _HEAT_LRU.clear()


def _cache_get(key: Any) -> Any:
    now = time.monotonic()
    with _HEAT_LOCK:
        hit = _HEAT_LRU.get(key)
        if not hit:
            return None
        ts, ttl, val = hit
        if now - ts > ttl:
            _HEAT_LRU.pop(key, None)
            return None
        _HEAT_LRU.move_to_end(key)
        return val


def _cache_put(key: Any, val: Any, ttl: float) -> None:
    with _HEAT_LOCK:
        _HEAT_LRU[key] = (time.monotonic(), float(ttl), val)
        _HEAT_LRU.move_to_end(key)
        while len(_HEAT_LRU) > _HEAT_MAX:
            _HEAT_LRU.popitem(last=False)


def _load_twii(conn: sqlite3.Connection, start: str, end: str) -> Dict[str, float]:
    out: Dict[str, float] = {}
    if not _table(conn, "index_daily"):
        return out
    rows = conn.execute(
        "SELECT date, symbol, close, pct_change FROM index_daily "
        "WHERE (symbol='TWII' OR symbol='^TWII') AND date BETWEEN ? AND ? "
        "ORDER BY date, CASE WHEN symbol='TWII' THEN 0 ELSE 1 END",
        (start, end),
    )
    closes: Dict[str, float] = {}
    for date, _sym, close, pct in rows:
        day = _ymd(date)
        if not day:
            continue
        if day not in out:
            p = _num(pct)
            if p is not None:
                out[day] = p
            c = _num(close)
            if c is not None:
                closes[day] = c
    days = sorted(set(list(out) + list(closes)))
    prev = None
    for day in days:
        if day not in out and prev and closes.get(day) and prev > 0:
            out[day] = (closes[day] / prev - 1.0) * 100.0
        if closes.get(day):
            prev = closes[day]
    return out


def _session_dates(quotes: Dict[str, Dict[str, Dict[str, Any]]], as_of: str) -> List[str]:
    return sorted(d for d in quotes if d <= as_of)


def _prev_close(quotes: Dict[str, Dict[str, Dict[str, Any]]], dates: Sequence[str], i: int, sid: str) -> Optional[float]:
    for j in range(i - 1, -1, -1):
        hit = (quotes.get(dates[j]) or {}).get(sid)
        if hit and hit.get("close"):
            return float(hit["close"])
    return None


def _ret_of(q: Dict[str, Any], prev: Optional[float]) -> Optional[float]:
    if q.get("pct") is not None:
        return float(q["pct"])
    close = q.get("close")
    if close and prev and prev > 0:
        return (float(close) / float(prev) - 1.0) * 100.0
    return None


def _median(vals: Sequence[float]) -> Optional[float]:
    clean = [float(v) for v in vals if v is not None]
    if not clean:
        return None
    return float(statistics.median(clean))


def _slope(vals: Sequence[float]) -> float:
    if len(vals) < 2:
        return 0.0
    return (float(vals[-1]) - float(vals[0])) / float(len(vals) - 1)


def _ma(vals: Sequence[float], n: int) -> Optional[float]:
    if len(vals) < n:
        return None
    chunk = [v for v in vals[-n:] if v is not None]
    if len(chunk) < n:
        return None
    return sum(chunk) / float(n)


def _leader_for_chain(
    chain_sids: Sequence[str],
    quotes: Dict[str, Dict[str, Dict[str, Any]]],
    dates: Sequence[str],
    i: int,
) -> Optional[str]:
    window = dates[max(0, i - LEADER_LOOKBACK + 1): i + 1]
    medians: Dict[str, float] = {}
    for sid in chain_sids:
        turns = []
        for day in window:
            q = (quotes.get(day) or {}).get(sid)
            if q and q.get("turnover_twd"):
                turns.append(float(q["turnover_twd"]))
        if turns:
            medians[sid] = float(statistics.median(turns))
    if not medians:
        return None
    ordered = sorted(medians.values())
    cut_i = max(0, int(math.ceil(len(ordered) * 0.75)) - 1)
    thresh = ordered[cut_i]
    pool = {sid: val for sid, val in medians.items() if val >= thresh}
    if not pool:
        pool = medians
    return max(pool.items(), key=lambda kv: kv[1])[0]


def _series(quotes: Dict[str, Dict[str, Dict[str, Any]]], dates: Sequence[str], i: int, sid: str, field: str, n: int) -> List[float]:
    out: List[float] = []
    start = max(0, i - n + 1)
    for j in range(start, i + 1):
        q = (quotes.get(dates[j]) or {}).get(sid)
        if not q:
            continue
        val = q.get(field)
        if val is not None:
            out.append(float(val))
    return out


def _leader_broken(
    sid: str,
    quotes: Dict[str, Dict[str, Dict[str, Any]]],
    dates: Sequence[str],
    i: int,
) -> bool:
    if not sid or i < 0:
        return False
    q = (quotes.get(dates[i]) or {}).get(sid) or {}
    close = q.get("close")
    opn = q.get("open")
    vol = q.get("volume") or 0.0
    pct = q.get("pct")
    closes = _series(quotes, dates, i, sid, "close", 6)
    ma5 = _ma(closes, 5)
    broke_today = close is not None and ma5 is not None and float(close) < ma5
    broke_yest = False
    if i >= 1:
        y_closes = _series(quotes, dates, i - 1, sid, "close", 6)
        y_ma5 = _ma(y_closes, 5)
        y_q = (quotes.get(dates[i - 1]) or {}).get(sid) or {}
        y_c = y_q.get("close")
        broke_yest = y_c is not None and y_ma5 is not None and float(y_c) < y_ma5
    vols = _series(quotes, dates, i - 1, sid, "volume", 20)
    mv20 = _ma(vols, 20) if len(vols) >= 20 else None
    black = False
    if pct is not None:
        black = float(pct) < 0
    elif close is not None and opn is not None:
        black = float(close) < float(opn)
    blow = mv20 is not None and mv20 > 0 and float(vol) >= LEADER_VOL_MULT * mv20 and black
    return bool((broke_today and broke_yest) or blow)


def _ret_nd(
    sid: str, quotes: Dict[str, Dict[str, Dict[str, Any]]], dates: Sequence[str], i: int, n: int
) -> Optional[float]:
    q = (quotes.get(dates[i]) or {}).get(sid) or {}
    close = q.get("close")
    if not close:
        return None
    j = i - n
    if j < 0:
        return None
    prev = (quotes.get(dates[j]) or {}).get(sid) or {}
    pc = prev.get("close")
    if not pc or pc <= 0:
        return None
    return (float(close) / float(pc) - 1.0) * 100.0


def _classify(
    *,
    share_ratio_5d: float,
    adv_ratio: float,
    excess_ret: float,
    heat_slope_3d: float,
    twii_pct: float,
    limit_up_count: int,
    ret_20d: Optional[float],
    strong_front: bool,
    leader_broken: bool,
    share_top20: bool = False,
    turnover_share: float = 1.0,
    stock_count: int = 99,
) -> Tuple[str, bool, bool]:
    thin = (
        float(turnover_share) < MIN_FLOW_TURNOVER_SHARE
        or int(stock_count) < MIN_FLOW_STOCK_COUNT
    )
    ignite = (
        not thin
        and share_ratio_5d >= SHARE_IGNITE
        and adv_ratio >= ADV_IGNITE
        and excess_ret >= EXCESS_IGNITE
    )
    counter = bool(
        ignite
        and twii_pct <= TWII_COUNTER
        and (adv_ratio >= 0.65 or limit_up_count >= 2)
    )
    if ignite:
        return "ignite", counter, False
    if twii_pct <= TWII_HAVEN and excess_ret >= EXCESS_HAVEN and adv_ratio >= ADV_HAVEN:
        return "safe_haven", False, False
    broad_strong = adv_ratio >= 0.60 and excess_ret >= 1.0
    if broad_strong:
        overheated = ret_20d is not None and ret_20d >= OVERHEAT_20D_PCT
        if (
            not thin
            and heat_slope_3d > 0
            and share_ratio_5d >= SHARE_BUILD
            and not overheated
        ):
            return "buildup", False, False
        return "neutral", False, False
    old_main = bool(strong_front or share_top20)
    rotate = False
    if old_main and (share_ratio_5d >= 1.15 or share_top20) and adv_ratio < 0.50:
        rotate = True
    if old_main and leader_broken and (adv_ratio < 0.50 or excess_ret < 0.0):
        rotate = True
    if rotate and not thin and adv_ratio < ROTATE_OUT_ADV_CAP:
        return "rotate_out", False, True
    overheated = ret_20d is not None and ret_20d >= OVERHEAT_20D_PCT
    if (
        not thin
        and heat_slope_3d > 0
        and share_ratio_5d >= SHARE_BUILD
        and adv_ratio >= ADV_BUILD
        and not overheated
    ):
        return "buildup", False, False
    return "neutral", False, False


def compute_sector_flow_window(
    db_path: str,
    as_of: Optional[str] = None,
    *,
    lookback_days: int = BACKFILL_DAYS,
    persist: bool = False,
) -> List[Dict[str, Any]]:
    """純歷史 PIT 視窗。persist=False 時全程 sqlite mode=ro，不寫庫。"""
    del persist  # 寫庫只走 persist_sector_flow_daily
    as_of_day = _ymd(as_of)
    look = max(int(lookback_days or 1), 1)
    conn = _ro(db_path)
    try:
        mapping = _load_mapping(conn)
        if not mapping:
            return []
        if not as_of_day:
            row = conn.execute("SELECT MAX(date) FROM daily_quotes").fetchone() if _table(conn, "daily_quotes") else None
            as_of_day = _ymd((row or [""])[0])
        if not as_of_day:
            return []
        sids = list(mapping)
        pad = LEADER_LOOKBACK + 8
        sess = _trade_dates(conn, as_of_day, look + pad)
        if not sess:
            return []
        keep_from = sess[max(0, len(sess) - look)]
        hist_from = sess[0]
        quotes = _load_quotes(conn, sids, hist_from, as_of_day)
        dates = [d for d in sess if d in quotes] or sess
        dates = [d for d in dates if d <= as_of_day]
        twii = _load_twii(conn, hist_from, as_of_day)
        return _compute_days(mapping, quotes, dates, twii, keep_from, as_of_day, conn, leader_on=None)
    finally:
        conn.close()


def compute_sector_flow_window_with_meta(
    db_path: str,
    as_of: Optional[str] = None,
    *,
    lookback_days: int = BACKFILL_DAYS,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, str]]:
    """回傳 rows, counter_clusters, mapping；一次 JOIN，供 heatmap 免二次查庫。"""
    as_of_day = _ymd(as_of)
    look = max(int(lookback_days or 1), 1)
    conn = _ro(db_path)
    try:
        mapping = _load_mapping(conn)
        if not mapping:
            return [], [], {}
        if not as_of_day:
            row = conn.execute("SELECT MAX(date) FROM daily_quotes").fetchone() if _table(conn, "daily_quotes") else None
            as_of_day = _ymd((row or [""])[0])
        if not as_of_day:
            return [], [], mapping
        pack_n = look + 22
        sess = _trade_dates(conn, as_of_day, pack_n)
        if not sess:
            return [], [], mapping
        keep_from = sess[max(0, len(sess) - look)]
        hist_from = sess[0]
        lead_dates = _trade_dates(conn, as_of_day, LEADER_LOOKBACK)
        lead_from = lead_dates[0] if lead_dates else hist_from
        quotes = _load_quotes(conn, list(mapping), hist_from, as_of_day)
        dates = [d for d in sess if d <= as_of_day]
        twii = _load_twii(conn, hist_from, as_of_day)
        scores = _leader_avg_scores(conn, lead_from, as_of_day)
        rows = _compute_days(
            mapping, quotes, dates, twii, keep_from, as_of_day, conn,
            leader_on=as_of_day, leader_scores=scores,
        )
        last = [r for r in rows if r.get("trade_date") == as_of_day]
        twii_pct = float(twii.get(as_of_day) or 0.0)
        clusters = _counter_clusters(mapping, quotes, dates, as_of_day, twii_pct, last)
        return rows, clusters, mapping
    finally:
        conn.close()


def _compute_days(
    mapping: Dict[str, str],
    quotes: Dict[str, Dict[str, Dict[str, Any]]],
    dates: List[str],
    twii: Dict[str, float],
    keep_from: str,
    as_of: str,
    conn: sqlite3.Connection,
    leader_on: Optional[str] = None,
    leader_scores: Optional[Dict[str, float]] = None,
) -> List[Dict[str, Any]]:
    chains: Dict[str, List[str]] = {}
    for sid, chain in mapping.items():
        chains.setdefault(chain, []).append(sid)
    us_map = {c: us_anchor_for_chain(c, conn) for c in chains}
    n = len(dates)
    turn_a: Dict[str, List[float]] = {}
    close_a: Dict[str, List[Optional[float]]] = {}
    open_a: Dict[str, List[Optional[float]]] = {}
    high_a: Dict[str, List[Optional[float]]] = {}
    vol_a: Dict[str, List[float]] = {}
    for i, day in enumerate(dates):
        for sid, q in (quotes.get(day) or {}).items():
            if sid not in turn_a:
                turn_a[sid] = [0.0] * n
                close_a[sid] = [None] * n
                open_a[sid] = [None] * n
                high_a[sid] = [None] * n
                vol_a[sid] = [0.0] * n
            turn_a[sid][i] = float(q.get("turnover_twd") or 0.0)
            close_a[sid][i] = q.get("close")
            open_a[sid][i] = q.get("open")
            high_a[sid][i] = q.get("high") if q.get("high") is not None else q.get("close")
            vol_a[sid][i] = float(q.get("volume") or 0.0)

    def leader_of(members: Sequence[str], i: int) -> Optional[str]:
        medians: Dict[str, float] = {}
        if leader_scores:
            for sid in members:
                val = leader_scores.get(sid)
                if val:
                    medians[sid] = float(val)
        else:
            lo = max(0, i - LEADER_LOOKBACK + 1)
            for sid in members:
                arr = turn_a.get(sid)
                if not arr:
                    continue
                vals = [x for x in arr[lo:i + 1] if x]
                if vals:
                    medians[sid] = float(statistics.median(vals))
        if not medians:
            return None
        ordered = sorted(medians.values())
        thresh = ordered[max(0, int(math.ceil(len(ordered) * 0.75)) - 1)]
        pool = {sid: val for sid, val in medians.items() if val >= thresh} or medians
        return max(pool.items(), key=lambda kv: kv[1])[0]

    def broken_of(sid: str, i: int) -> bool:
        if not sid or i < 0:
            return False
        closes = close_a.get(sid) or []
        vols = vol_a.get(sid) or []
        opens = open_a.get(sid) or []
        if i >= len(closes):
            return False
        close = closes[i]
        opn = opens[i] if i < len(opens) else None
        vol = vols[i] if i < len(vols) else 0.0
        chunk = [c for c in closes[max(0, i - 4): i + 1] if c is not None]
        ma5 = (sum(chunk) / 5.0) if len(chunk) == 5 else None
        broke_today = close is not None and ma5 is not None and float(close) < ma5
        broke_yest = False
        if i >= 1:
            y_chunk = [c for c in closes[max(0, i - 5): i] if c is not None]
            y_ma5 = (sum(y_chunk) / 5.0) if len(y_chunk) == 5 else None
            y_c = closes[i - 1]
            broke_yest = y_c is not None and y_ma5 is not None and float(y_c) < y_ma5
        vwin = [v for v in vols[max(0, i - 20): i] if v]
        mv20 = (sum(vwin) / 20.0) if len(vwin) >= 20 else None
        q = (quotes.get(dates[i]) or {}).get(sid) or {}
        pct = q.get("pct")
        black = float(pct) < 0 if pct is not None else (close is not None and opn is not None and float(close) < float(opn))
        blow = mv20 is not None and mv20 > 0 and float(vol) >= LEADER_VOL_MULT * mv20 and black
        return bool((broke_today and broke_yest) or blow)

    def _limit_up_at(sid: str, j: int) -> bool:
        day_q = (quotes.get(dates[j]) or {}).get(sid) or {}
        pct = day_q.get("pct")
        if pct is not None:
            return float(pct) >= LIMIT_UP_PCT
        ret = _ret_of(day_q, close_a.get(sid, [None] * n)[j - 1] if j >= 1 else None)
        return bool(ret is not None and ret >= LIMIT_UP_PCT)

    def _made_20d_high(sid: str, j: int) -> bool:
        highs = high_a.get(sid) or []
        if j < 0 or j >= len(highs):
            return False
        cur = highs[j]
        if cur is None:
            return False
        prior = [h for h in highs[max(0, j - 19): j] if h is not None]
        return bool(prior) and float(cur) > max(prior)

    def _strong_recent(sid: str, i: int) -> bool:
        if broken_of(sid, i):
            return False
        lo = max(0, i - 9)
        for j in range(lo, i + 1):
            if _made_20d_high(sid, j) or _limit_up_at(sid, j):
                return True
        return False

    def _recent_avg_turn(sid: str, i: int, win: int = 10) -> float:
        arr = turn_a.get(sid) or []
        vals = [x for x in arr[max(0, i - win + 1): i + 1] if x]
        return (sum(vals) / len(vals)) if vals else 0.0

    def vanguard_of(members: Sequence[str], i: int) -> Tuple[Optional[str], List[str]]:
        strong = [sid for sid in members if _strong_recent(sid, i)]
        if not strong:
            return None, []
        turns = {sid: _recent_avg_turn(sid, i) for sid in members}
        ordered = sorted(v for v in turns.values() if v)
        if not ordered:
            return None, strong
        thresh = ordered[max(0, int(math.ceil(len(ordered) * 0.75)) - 1)]
        pool = [sid for sid in strong if turns.get(sid, 0.0) >= thresh]
        if not pool:
            return None, strong
        return max(pool, key=lambda s: turns.get(s, 0.0)), strong

    share_hist: Dict[str, List[float]] = {c: [] for c in chains}
    prev_state: Dict[str, Tuple[str, int]] = {}
    last_close: Dict[str, float] = {}
    out: List[Dict[str, Any]] = []
    now = _now()
    for i, day in enumerate(dates):
        if day > as_of:
            break
        twii_pct = float(twii.get(day) or 0.0)
        day_q = quotes.get(day) or {}
        chain_pack: Dict[str, Dict[str, Any]] = {}
        total_twd = 0.0
        ret20: Dict[str, Optional[float]] = {}
        emit = day >= keep_from
        for chain, members in chains.items():
            turns = 0.0
            rets: List[float] = []
            adv = 0
            valid = 0
            limit_n = 0
            n_stock = 0
            for sid in members:
                q = day_q.get(sid)
                if not q or not q.get("close"):
                    continue
                n_stock += 1
                turns += float(q.get("turnover_twd") or 0.0)
                ret = _ret_of(q, last_close.get(sid))
                if ret is not None:
                    valid += 1
                    rets.append(ret)
                    if ret > 0:
                        adv += 1
                    if ret >= LIMIT_UP_PCT:
                        limit_n += 1
            total_twd += turns
            r20 = None
            if emit:
                r20s = []
                for sid in members:
                    r = _ret_nd(sid, quotes, dates, i, 20)
                    if r is not None:
                        r20s.append(r)
                r20 = _median(r20s)
            ret20[chain] = r20
            chain_pack[chain] = {
                "stock_count": n_stock,
                "turnover_twd": turns,
                "adv": adv,
                "valid": valid,
                "limit_up_count": limit_n,
                "med_ret": _median(rets) or 0.0,
            }
        for sid, q in day_q.items():
            if q.get("close"):
                last_close[sid] = float(q["close"])
        shares = {
            chain: ((pack["turnover_twd"] / total_twd) if total_twd > 0 else 0.0)
            for chain, pack in chain_pack.items()
        }
        ranked_share = sorted(shares, key=lambda c: (-shares[c], c))
        top20 = set(ranked_share[:20])
        cut = None
        if emit:
            positives = [v for v in ret20.values() if v is not None]
            if positives:
                ordered = sorted(positives)
                cut = ordered[max(0, int(math.ceil(len(ordered) * 0.75)) - 1)]
        for chain, pack in chain_pack.items():
            share = shares[chain]
            hist = share_hist[chain]
            prior = hist[-5:]
            prior_mean = (sum(prior) / len(prior)) if prior else 0.0
            if prior_mean < PRIOR_MEAN_RATIO_FLOOR:
                share_ratio = 1.0
            else:
                share_ratio = share / prior_mean
            slope_src = hist[-2:] + [share]
            heat = _slope(slope_src) if len(slope_src) >= 2 else 0.0
            adv_ratio = (pack["adv"] / pack["valid"]) if pack["valid"] else 0.0
            excess = float(pack["med_ret"]) - twii_pct
            leader = None
            broken = False
            vanguard = None
            strong_sids: List[str] = []
            if emit and (leader_on is None or day == leader_on):
                leader = leader_of(chains[chain], i)
                broken = broken_of(leader, i) if leader else False
                vanguard, strong_sids = vanguard_of(chains[chain], i)
            r20 = ret20.get(chain)
            strong = bool(cut is not None and r20 is not None and r20 >= cut and r20 > 0)
            state, counter, wash = _classify(
                share_ratio_5d=share_ratio,
                adv_ratio=adv_ratio,
                excess_ret=excess,
                heat_slope_3d=heat,
                twii_pct=twii_pct,
                limit_up_count=int(pack["limit_up_count"]),
                ret_20d=r20,
                strong_front=strong,
                leader_broken=broken,
                share_top20=chain in top20,
                turnover_share=share,
                stock_count=int(pack["stock_count"]),
            )
            rotation_zh = None
            if emit and broken and len(strong_sids) >= 2:
                others_broken = any(broken_of(s, i) for s in strong_sids if s != leader)
                if not others_broken:
                    wash = False
                    rotation_zh = "鏈內換手"
            prev, streak0 = prev_state.get(chain, ("", 0))
            streak = streak0 + 1 if prev == state else 1
            prev_state[chain] = (state, streak)
            hist.append(share)
            if len(hist) > 8:
                del hist[:-8]
            if not emit:
                continue
            group, uret = us_map.get(chain, (None, None))
            out.append({
                "trade_date": day,
                "chain": chain,
                "stock_count": int(pack["stock_count"]),
                "turnover_twd": round(float(pack["turnover_twd"]), 2),
                "turnover_share": round(share, 8),
                "share_ratio_5d": round(share_ratio, 6),
                "adv_ratio": round(adv_ratio, 6),
                "excess_ret": round(excess, 6),
                "limit_up_count": int(pack["limit_up_count"]),
                "flow_state": state,
                "streak_days": int(streak),
                "heat_slope_3d": round(heat, 8),
                "counter_trend_ignite": bool(counter),
                "leader_symbol": leader,
                "leader_broken": bool(broken),
                "wash_dish_warning": bool(wash),
                "vanguard_symbol": vanguard,
                "chain_rotation_zh": rotation_zh,
                "us_anchor_group": group,
                "us_anchor_ret_3d": uret,
                "updated_at": now,
            })
    return out


def _sector_table_snapshot_incomplete(
    table_rows: Sequence[Dict[str, Any]],
    mapping: Dict[str, str],
) -> bool:
    """表有列但鏈數殘缺或 share_ratio_5d 全是 lookback=1 回退值時，heatmap 改走唯讀近窗。"""
    expected = {str(c) for c in (mapping or {}).values() if str(c or "").strip()}
    if not expected or not table_rows:
        return False
    got = {str(r.get("chain") or "") for r in table_rows if str(r.get("chain") or "").strip()}
    thin = len(got) < 0.9 * len(expected)
    ratios = []
    for row in table_rows:
        try:
            ratios.append(float(row.get("share_ratio_5d")))
        except (TypeError, ValueError):
            continue
    fake_ratio = bool(ratios) and all(abs(x - 1.0) < 1e-9 for x in ratios)
    return bool(thin or (fake_ratio and len(got) < len(expected)))


def persist_sector_flow_daily(db_path: str, as_of: Optional[str] = None) -> Dict[str, Any]:
    """盤後寫入。表空則補近 60 交易日；失敗由呼叫端隔離。"""
    from db_migrations import run_migrations

    offline = bool(
        os.environ.get("PYTEST_CURRENT_TEST")
        or os.getenv("WAYNE_TEST_MODE") == "1"
    )
    if not offline:
        try:
            from us_sector_anchors import warm_anchor_ret_3d_cache

            warm_anchor_ret_3d_cache()
        except Exception:
            logger.info("美股錨點近3日快取略過", exc_info=True)
    run_migrations(db_path)
    conn = _rw(db_path)
    try:
        n = 0
        if _table(conn, "sector_flow_daily"):
            n = int(conn.execute("SELECT COUNT(*) FROM sector_flow_daily").fetchone()[0] or 0)
    finally:
        conn.close()
    look = BACKFILL_DAYS if n == 0 else max(OTF_WINDOW, 10)
    rows = compute_sector_flow_window(db_path, as_of, lookback_days=look, persist=False)
    target = _ymd(as_of) or (str(rows[-1].get("trade_date") or "") if rows else "")
    if n > 0 and target:
        rows = [r for r in rows if str(r.get("trade_date") or "") == target]
    if not rows:
        return {"ok": True, "n": 0, "as_of": _ymd(as_of), "backfill": n == 0}
    conn = _rw(db_path)
    try:
        pk = ("trade_date", "chain")
        updates = [c for c in _COLS if c not in pk]
        conn.executemany(
            "INSERT INTO sector_flow_daily ("
            + ",".join(_COLS)
            + ") VALUES ("
            + ",".join("?" * len(_COLS))
            + ") ON CONFLICT(trade_date,chain) DO UPDATE SET "
            + ",".join(f"{c}=excluded.{c}" for c in updates),
            [
                (
                    r["trade_date"], r["chain"], r["stock_count"], r["turnover_twd"],
                    r["turnover_share"], r["share_ratio_5d"], r["adv_ratio"], r["excess_ret"],
                    r["limit_up_count"], r["flow_state"], r["streak_days"], r["heat_slope_3d"],
                    1 if r["counter_trend_ignite"] else 0, r["leader_symbol"],
                    1 if r["leader_broken"] else 0, 1 if r["wash_dish_warning"] else 0,
                    r["us_anchor_group"], r["us_anchor_ret_3d"], r["updated_at"],
                    r.get("vanguard_symbol"), r.get("chain_rotation_zh"),
                )
                for r in rows
            ],
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "ok": True,
        "n": len(rows),
        "as_of": rows[-1]["trade_date"] if rows else _ymd(as_of),
        "backfill": n == 0,
    }


def _rows_from_table(conn: sqlite3.Connection, as_of: str) -> List[Dict[str, Any]]:
    if not _table(conn, "sector_flow_daily"):
        return []
    have = {r[1] for r in conn.execute("PRAGMA table_info(sector_flow_daily)")}
    cols = [c for c in _COLS if c in have]
    if not cols:
        return []
    got = conn.execute(
        "SELECT " + ",".join(cols) + " FROM sector_flow_daily WHERE trade_date=?",
        (as_of,),
    ).fetchall()
    out = []
    for row in got:
        item = {k: (row[k] if k in have else None) for k in _COLS}
        item["counter_trend_ignite"] = bool(item.get("counter_trend_ignite"))
        item["leader_broken"] = bool(item.get("leader_broken"))
        item["wash_dish_warning"] = bool(item.get("wash_dish_warning"))
        out.append(item)
    return out


def _counter_clusters(
    mapping: Dict[str, str],
    quotes: Dict[str, Dict[str, Dict[str, Any]]],
    dates: Sequence[str],
    as_of: str,
    twii_pct: float,
    rows: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    rotate = any(r.get("flow_state") == "rotate_out" for r in rows)
    if twii_pct > TWII_COUNTER and not rotate:
        return []
    i = dates.index(as_of) if as_of in dates else -1
    if i < 0:
        return []
    buckets: Dict[str, Dict[str, List[str]]] = {}
    day_q = quotes.get(as_of) or {}
    for sid, chain in mapping.items():
        q = day_q.get(sid)
        if not q:
            continue
        ret = _ret_of(q, _prev_close(quotes, list(dates), i, sid))
        if ret is None:
            continue
        kind = None
        if ret >= LIMIT_UP_PCT:
            kind = "limit_up"
        elif ret >= STRONG_PCT:
            kind = "strong"
        if not kind:
            continue
        buckets.setdefault(chain, {"limit_up": [], "strong": []})[kind].append(sid)
    clusters = []
    for chain, kinds in sorted(buckets.items(), key=lambda kv: -(len(kv[1]["limit_up"]) + len(kv[1]["strong"]))):
        members_up = kinds["limit_up"][:8]
        members_st = kinds["strong"][:8]
        if members_up:
            clusters.append({
                "chain": chain,
                "kind": "limit_up",
                "n": len(kinds["limit_up"]),
                "symbols": members_up,
            })
        elif members_st:
            clusters.append({
                "chain": chain,
                "kind": "strong",
                "n": len(kinds["strong"]),
                "symbols": members_st,
            })
        if len(clusters) >= 12:
            break
    return clusters


def _heatmap_bundle_compute(
    db_path: str,
    as_of: Optional[str],
    macro_regime: str,
) -> Dict[str, Any]:
    path = os.path.realpath(str(db_path))
    as_of_day = _ymd(as_of)
    regime = str(macro_regime or "chop")
    mtime = _db_mtime(db_path)
    key = (path, mtime, as_of_day, regime)
    hit = _cache_get(key)
    if hit is not None:
        return hit
    rows_key = (path, mtime, as_of_day, "_rows")
    rows_hit = _cache_get(rows_key)
    conn = _ro(db_path)
    try:
        if not as_of_day and _table(conn, "daily_quotes"):
            row = conn.execute("SELECT MAX(date) FROM daily_quotes").fetchone()
            as_of_day = _ymd((row or [""])[0])
            key = (path, mtime, as_of_day, regime)
            hit = _cache_get(key)
            if hit is not None:
                return hit
            rows_key = (path, mtime, as_of_day, "_rows")
            rows_hit = _cache_get(rows_key)
        table_rows = []
        source = "on_the_fly_ro"
        mapping: Dict[str, str] = _load_mapping(conn)
        quotes: Dict[str, Dict[str, Dict[str, Any]]] = {}
        dates: List[str] = []
        twii_pct = 0.0
        names: Dict[str, str] = {}
        clusters: List[Dict[str, Any]] = []
        member_quotes: Dict[str, Dict[str, Any]] = {}
        disposed: set = set()
        if rows_hit:
            table_rows = list(rows_hit.get("table_rows") or [])
            source = rows_hit.get("source") or source
            mapping = dict(rows_hit.get("mapping") or mapping)
            names = dict(rows_hit.get("names") or {})
            clusters = list(rows_hit.get("clusters") or [])
        else:
            table_rows = _rows_from_table(conn, as_of_day) if as_of_day else []
            source = "table" if table_rows else "on_the_fly_ro"
        live_map = _load_mapping(conn)
        if live_map:
            mapping = live_map
        if (not table_rows) or _sector_table_snapshot_incomplete(table_rows, mapping):
            flow, clusters, mapping = compute_sector_flow_window_with_meta(
                db_path, as_of_day, lookback_days=OTF_WINDOW
            )
            table_rows = [r for r in flow if r.get("trade_date") == as_of_day]
            source = "on_the_fly_ro"
            names = _load_names(conn, list(mapping))
            _cache_put(
                rows_key,
                {"table_rows": table_rows, "source": source, "mapping": mapping, "names": names, "clusters": clusters},
                _heat_ttl(),
            )
        elif not rows_hit:
            names = _load_names(conn, list(mapping))
            _cache_put(
                rows_key,
                {"table_rows": table_rows, "source": source, "mapping": mapping, "names": names, "clusters": clusters},
                _heat_ttl(),
            )
        elif not names:
            names = _load_names(conn, list(mapping))
        if as_of_day and mapping:
            try:
                member_quotes = (_load_quotes(conn, list(mapping), as_of_day, as_of_day) or {}).get(as_of_day) or {}
            except sqlite3.OperationalError:
                member_quotes = {}
            disposed = _disposition_ids(conn, as_of_day)
    finally:
        conn.close()
    ranked = sorted(table_rows, key=lambda r: (-float(r.get("turnover_share") or 0), r.get("chain") or ""))
    for i, row in enumerate(ranked, 1):
        row["rank_by_share"] = i
        row["flow_state_zh"] = FLOW_STATE_ZH.get(str(row.get("flow_state") or ""), str(row.get("flow_state") or ""))
        if row.get("leader_symbol"):
            row["leader_name"] = names.get(str(row["leader_symbol"]), "")
        chain = str(row.get("chain") or "")
        members = _chain_members_list(
            mapping, chain, names, member_quotes, disposed, cap=HEATMAP_MEMBER_CAP, include_disposition=False,
        ) if chain else []
        stats = _stats_from_members(members)
        row["members"] = members
        row["member_count"] = stats["member_count"]
        row["adv_count"] = stats["adv_count"]
        row["dec_count"] = stats["dec_count"]
        row["flat_count"] = stats["flat_count"]
        if stats["adv_ratio"] is not None:
            row["adv_ratio"] = stats["adv_ratio"]
        row["avg_chg_pct"] = stats["avg_chg_pct"]
    tabs = {k: [r for r in ranked if r.get("flow_state") == k] for k in TABS}
    if regime == "risk_off":
        default_tab = "safe_haven"
    elif tabs["ignite"]:
        default_tab = "ignite"
    else:
        default_tab = "buildup"
    chain_tab: Dict[str, str] = {}
    chain_tab_index: Dict[str, int] = {}
    for idx, key in enumerate(TABS):
        for row in tabs[key]:
            name = str(row.get("chain") or "").strip()
            if name and name not in chain_tab:
                chain_tab[name] = key
                chain_tab_index[name] = idx
    payload = {
        "ok": True,
        "as_of": as_of_day,
        "macro_regime": regime,
        "default_tab": default_tab,
        "source": source,
        "tabs": {k: tabs[k] for k in TABS},
        "all_chains": ranked[:30],
        "counter_clusters": clusters,
        "counts": {
            **{k: len(tabs[k]) for k in TABS},
            "neutral": sum(1 for r in ranked if r.get("flow_state") == "neutral"),
        },
        "note": "CMoney 144 鏈為唯一母體；次級標籤不改名次。非買訊。",
        "chain_tab": chain_tab,
        "chain_tab_index": chain_tab_index,
    }
    bundle = {"payload": payload, "ranked": ranked, "mapping": mapping}
    _cache_put(key, bundle, _heat_ttl())
    return bundle


def _heatmap_bundle(
    db_path: str,
    as_of: Optional[str],
    macro_regime: str,
) -> Dict[str, Any]:
    path = os.path.realpath(str(db_path))
    as_of_day = _ymd(as_of)
    regime = str(macro_regime or "chop")
    hold_key = (path, as_of_day, regime)
    mtime = _db_mtime(db_path)
    key = (path, mtime, as_of_day, regime)
    hit = _cache_get(key)
    if hit is not None:
        return hit
    busy = _heat_busy(db_path)
    if busy:
        held = _heat_last_get(hold_key) or _heat_last_get((path, "", regime)) or _heat_last_any_for_path(path)
        if held is not None:
            return _mark_heatmap_stale(held)
    acquired = _HEAT_FLIGHT.acquire(timeout=_HEAT_FLIGHT_WAIT_S)
    if not acquired:
        return _heat_held_or_empty(path, as_of_day, regime)
    try:
        hit = _cache_get(key)
        if hit is not None:
            return hit
        if busy:
            held = _heat_last_get(hold_key) or _heat_last_get((path, "", regime)) or _heat_last_any_for_path(path)
            if held is not None:
                return _mark_heatmap_stale(held)
        try:
            bundle = _heatmap_bundle_compute(db_path, as_of, macro_regime)
        except sqlite3.OperationalError as exc:
            if _sqlite_locked(exc):
                return _heat_held_or_empty(path, as_of_day, regime)
            held = _heat_last_get(hold_key) or _heat_last_get((path, "", regime)) or _heat_last_any_for_path(path)
            if held is not None:
                return _mark_heatmap_stale(held)
            return _empty_heatmap_bundle(as_of_day, regime)
        except Exception:
            held = _heat_last_get(hold_key) or _heat_last_get((path, "", regime)) or _heat_last_any_for_path(path)
            if held is not None:
                return _mark_heatmap_stale(held)
            raise
        day = str((bundle.get("payload") or {}).get("as_of") or as_of_day)
        key = (path, _db_mtime(db_path), day or as_of_day, regime)
        _cache_put(key, bundle, _heat_ttl())
        _heat_last_put((path, day, regime), bundle)
        _heat_last_put((path, as_of_day, regime), bundle)
        return bundle
    finally:
        _HEAT_FLIGHT.release()


def locate_symbol_chain_tab(
    db_path: str,
    symbol: str,
    as_of: Optional[str] = None,
    macro_regime: str = "chop",
) -> Dict[str, Any]:
    """任意代號 → 標準產業鏈名稱與所屬熱力圖頁籤（唯讀）。"""
    sid = str(symbol or "").strip()
    chain = ""
    industry = ""
    conn = _ro(db_path)
    try:
        mapping = _load_mapping(conn)
        chain = canonical_chain_name(sid, mapping)
        if _table(conn, "stock_universe"):
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(stock_universe)")}
            if "industry" in cols and "stock_id" in cols:
                row = conn.execute(
                    "SELECT industry FROM stock_universe WHERE stock_id=? LIMIT 1",
                    (sid,),
                ).fetchone()
                if row:
                    industry = str(row[0] or "")
    finally:
        conn.close()
    payload = build_sector_heatmap_payload(
        db_path, as_of=as_of, macro_regime=macro_regime, persist=False,
    )
    tab_map = dict((payload or {}).get("chain_tab") or {})
    tab = str(tab_map.get(chain) or "")
    idx = list(TABS).index(tab) if tab in TABS else None
    return {
        "symbol": sid,
        "chain": chain,
        "industry": industry,
        "industry_chain": chain,
        "tab": tab or None,
        "heatmap_tab": tab or None,
        "sector_canonical": chain,
        "tab_index": idx,
        "tab_zh": FLOW_STATE_ZH.get(tab, "") if tab else "",
    }


def build_sector_heatmap_payload(
    db_path: str,
    as_of: Optional[str] = None,
    macro_regime: str = "chop",
    persist: bool = False,
) -> Dict[str, Any]:
    """優先讀表；無列則記憶體 sqlite mode=ro 近窗計算。GET 必須 persist=False。"""
    if persist:
        persist = False
    return dict(_heatmap_bundle(db_path, as_of, macro_regime)["payload"])


def get_sector_heatmap(
    db_path: str,
    as_of: Optional[str] = None,
    macro_regime: str = "chop",
    persist: bool = False,
) -> Dict[str, Any]:
    """heatmap 唯讀入口；等同 build_sector_heatmap_payload，persist 一律視為 False。"""
    return build_sector_heatmap_payload(db_path, as_of=as_of, macro_regime=macro_regime, persist=False)


def get_stock_industry_context(
    db_path: str,
    symbol: str,
    as_of: Optional[str] = None,
    persist: bool = False,
) -> Optional[Dict[str, Any]]:
    if persist:
        persist = False
    sid = str(symbol or "").strip()
    sid_key = sid.upper()
    if not sid:
        return None
    try:
        conn = _ro(db_path)
    except sqlite3.OperationalError:
        return None
    try:
        mapping = _load_mapping(conn)
        chain = canonical_chain_name(sid, mapping) or canonical_chain_name(sid_key, mapping)
        if not chain:
            for tag in _seed_tags_for(sid) + _seed_tags_for(sid_key):
                chain = canonical_chain_name(tag, mapping)
                if chain:
                    break
        if not chain:
            return None
        as_of_day = _ymd(as_of)
        if not as_of_day and _table(conn, "daily_quotes"):
            hit = conn.execute(
                "SELECT MAX(date) FROM daily_quotes WHERE stock_id=?", (sid,)
            ).fetchone()
            as_of_day = _ymd((hit or [""])[0])
        bundle = _heatmap_bundle(db_path, as_of_day, "chop")
        rows = list(bundle.get("ranked") or [])
        flow = next((r for r in rows if r.get("chain") == chain), None)
        members = [k for k, v in mapping.items() if v == chain] if chain else []
        names = _load_names(conn, members or [sid, sid_key])
        day_q = {}
        if as_of_day and members:
            quotes = _load_quotes(conn, members, as_of_day, as_of_day)
            day_q = quotes.get(as_of_day) or {}
        peers_src = [m for m in members if m != sid]
        peers_src.sort(key=lambda x: -float((day_q.get(x) or {}).get("turnover_twd") or 0))
        peer_insufficient = len(members) < 4
        peer_note = "同鏈不足" if peer_insufficient else ""
        peer_n = 0 if peer_insufficient else min(5, max(3, len(peers_src)))
        peers = [
            {"symbol": p, "name": names.get(p, "")}
            for p in (peers_src[:peer_n] if not peer_insufficient else [])
        ]
        wash = bool(flow and flow.get("wash_dish_warning"))
        wash_note = ""
        if wash:
            if flow and flow.get("leader_broken"):
                wash_note = "防洗碗：族群龍頭連兩日收破均線或爆量收黑"
            else:
                wash_note = "防洗碗：近窗強勢鏈高比重但上漲家數不足"
        group = (flow or {}).get("us_anchor_group")
        if group is None and chain:
            group, _uret = us_anchor_for_chain(chain, conn)
            uret = _uret
        else:
            uret = (flow or {}).get("us_anchor_ret_3d")
        us_anchor = None
        if group:
            us_anchor = {"group": group, "ret_3d": uret}
        leader_sid = (flow or {}).get("leader_symbol")
        leader = None
        if leader_sid:
            leader = {
                "symbol": leader_sid,
                "name": names.get(str(leader_sid), "") or _load_names(conn, [str(leader_sid)]).get(str(leader_sid), ""),
                "broken": bool((flow or {}).get("leader_broken")),
            }
        state = (flow or {}).get("flow_state") or "neutral"
        tab_map = dict((bundle.get("payload") or {}).get("chain_tab") or {})
        heatmap_tab = str(tab_map.get(chain) or "") or None
        return {
            "symbol": sid_key or sid,
            "as_of": as_of_day,
            "chain": chain,
            "sector_canonical": chain,
            "heatmap_tab": heatmap_tab,
            "secondary_tags": _secondary_tags(sid) or _secondary_tags(sid_key),
            "flow_state": state,
            "flow_state_zh": FLOW_STATE_ZH.get(state, state),
            "streak_days": int((flow or {}).get("streak_days") or 0),
            "heat_slope_3d": (flow or {}).get("heat_slope_3d"),
            "turnover_share": (flow or {}).get("turnover_share"),
            "share_ratio_5d": (flow or {}).get("share_ratio_5d"),
            "adv_ratio": (flow or {}).get("adv_ratio"),
            "rank_by_share": (flow or {}).get("rank_by_share"),
            "wash_dish_warning": wash,
            "wash_dish_note_zh": wash_note,
            "chain_rotation_zh": (flow or {}).get("chain_rotation_zh") or None,
            "vanguard_symbol": (flow or {}).get("vanguard_symbol") or None,
            "us_anchor": us_anchor,
            "leader": leader,
            "peers": peers,
            "peer_insufficient": peer_insufficient,
            "peer_note_zh": peer_note,
        }
    finally:
        conn.close()


def lookup_sector_members(
    db_path: str,
    *,
    symbol: str = "",
    chain: str = "",
    as_of: Optional[str] = None,
    persist: bool = False,
) -> Dict[str, Any]:
    """全產業鏈成分股清單。未入四態榜仍回傳全體同鏈；persist 一律視為 False。"""
    if persist:
        persist = False
    sid = str(symbol or "").strip()
    raw_chain = str(chain or "").strip()
    conn = _ro(db_path)
    try:
        mapping = _load_mapping(conn)
        as_of_day = _ymd(as_of)
        if not as_of_day and _table(conn, "daily_quotes"):
            row = conn.execute("SELECT MAX(date) FROM daily_quotes").fetchone()
            as_of_day = _ymd((row or [""])[0])
        canonical = canonical_chain_name(raw_chain, mapping) if raw_chain else ""
        if not canonical and sid:
            canonical = canonical_chain_name(sid, mapping)
            if not canonical:
                for tag in _seed_tags_for(sid) + _seed_tags_for(sid.upper()):
                    canonical = canonical_chain_name(tag, mapping)
                    if canonical:
                        break
        sids = [k for k, v in mapping.items() if v == canonical] if canonical else []
        names = _load_names(conn, sids)
        day_q: Dict[str, Dict[str, Any]] = {}
        if as_of_day and sids:
            day_q = (_load_quotes(conn, sids, as_of_day, as_of_day) or {}).get(as_of_day) or {}
        disposed = _disposition_ids(conn, as_of_day)
        members = _chain_members_list(
            mapping, canonical, names, day_q, disposed, cap=0, include_disposition=True,
        )
        stats = _stats_from_members(members)
    finally:
        conn.close()
    bundle = _heatmap_bundle(db_path, as_of_day, "chop") if canonical else {}
    tab_map = dict(((bundle or {}).get("payload") or {}).get("chain_tab") or {})
    tab = str(tab_map.get(canonical) or "") or None
    return {
        "ok": True,
        "as_of": as_of_day,
        "symbol": sid.upper() if sid else "",
        "query_chain": raw_chain or None,
        "sector_canonical": canonical or None,
        "heatmap_tab": tab,
        "members": members,
        **stats,
    }
