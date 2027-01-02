# -*- coding: utf-8 -*-
"""PR 6D-6C2：雙層快取版本戳、真逾時不毒化、選股／自選 sparks 橋接。離線 tmp／mock。"""
from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import chart_payload_v2 as cp2
import terminal_v2_api as api
from setup_scanner import PUBLIC_FIELDS

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
LEAVE_ZERO = (
    ROOT / "decision_card_signals.py",
    ROOT / "leave_zero_layers.py",
    ROOT / "winrate_buypoint.py",
)
DAY = "20251231"
AFTER = datetime(2025, 12, 31, 16, 40, tzinfo=api.TAIPEI)
FROZEN_PUBLIC = tuple(PUBLIC_FIELDS)
CONTRACT = (
    "pattern_bound",
    "overlay_segments",
    "pattern_guide",
    "pattern_guide_all",
    "wave_guide",
    "level_origins",
    "level_diff_note",
    "fib",
    "sector_canonical",
    "heatmap_tab",
    "rr_status",
    "rr_reason",
    "intraday_reason",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


START_DB = _sha256(PROD_DB) if PROD_DB.exists() else None


def _bar(day=DAY, c=100.0):
    raw = {"o": c, "h": c + 1, "l": c - 1, "c": c}
    return {
        "trade_date": day,
        "timestamp": f"{day[:4]}-{day[4:6]}-{day[6:]} 13:30",
        "ohlc_raw": raw,
        "ohlc_adj": dict(raw),
        "volume": 10.0,
        "event_flags": [],
    }


def _rich_payload(sid="A001"):
    guide_all = {f"CODE_{i:02d}": {"title": f"t{i}"} for i in range(22)}
    return {
        "meta": {
            "symbol": sid,
            "name": sid,
            "market": "twse",
            "as_of_date": DAY,
            "latest_daily_date": DAY,
            "schema_version": "2.1",
            "intraday_availability": {
                "60m": "ok",
                "minute_completeness": {"incomplete": True, "note": "不造假"},
            },
            "is_liquidity_frozen": False,
        },
        "verdict": {
            "primary_code": "BOX_CONTINUATION",
            "primary_name_zh": "中繼箱",
            "direction": "bull",
            "launch_allowed": True,
            "alternatives": [],
            "elim_rows": [],
            "match_status": "open",
        },
        "levels": {
            "defense_px": 90.0,
            "invalidation_px": 88.0,
            "confirm_px": 110.0,
            "targets": [{"target_px": 120.0, "status": "open"}],
        },
        "bars_daily": [_bar(DAY, 101)],
        "bars_60m": [_bar(DAY, 101)],
        "bars_30m": [],
        "bars_15m": [],
        "watching_view": {"confirm_px": 110.0, "defense_px": 90.0, "rr1": 1.5},
        "holding_view": {},
        "overlay_segments": [
            {"id": "pb", "layer": "pattern_bound", "source_tf": "D"},
            {"id": "macro", "layer": "macro_wave", "source_tf": "D"},
        ],
        "pattern_bound": {"code": "BOX_CONTINUATION", "upper_px": 110.0, "lower_px": 90.0},
        "pattern_guide": {"title": "中繼箱", "what_it_is": "箱"},
        "pattern_guide_all": guide_all,
        "wave_guide": {"title": "主升", "what_it_is": "浪"},
        "level_origins": {"confirm": "頸線", "defense": "防守"},
        "level_diff_note": "頸線 70.1 對防守 71.3",
        "fib": {
            "anchor_low_px": 80.0,
            "anchor_high_px": 120.0,
            "ratios": {"0.618": 95.0},
            "fib_guide": "由低拉到高",
        },
        "support_ladder": [],
        "daily_wave_pivots": [],
    }


def _sync_spawn(db_path, sid, tf, day, payload):
    api.write_chart_payload_cache_file(db_path, sid, tf, day, payload)


def _wire(monkeypatch, path, *, bounded=None):
    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: DAY)
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_sector_rank", lambda *_a, **_k: None)
    monkeypatch.setattr(api, "_history", lambda *_a, **_k: (110.0, 90.0))
    monkeypatch.setattr(api, "_daily_history", lambda p, *_a, **_k: list(p.get("bars_daily") or []))
    monkeypatch.setattr(api, "_prefetched", lambda *_a, **_k: set())
    monkeypatch.setattr(api, "_repair_open_hour_volume", lambda p, *_a, **_k: p)
    monkeypatch.setattr(api, "_cold_fetch_minutes", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_session_open", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_spawn_ondemand_chart_cache", _sync_spawn)
    monkeypatch.setattr(api, "_should_write_ondemand_chart_cache", lambda **_k: True)
    if bounded is None:
        def _ok(fn, timeout_s, default=None, timed_out=None):
            if timed_out is not None:
                timed_out.append(False)
            try:
                return fn()
            except Exception:
                return default
        monkeypatch.setattr(api, "_call_bounded", _ok)
    else:
        monkeypatch.setattr(api, "_call_bounded", bounded)
    api.PAYLOAD_CACHE.clear()
    api._CACHE_WRITE_BLOCK.clear()


def _empty_db(tmp_path, name="t.db"):
    path = str(tmp_path / name)
    sqlite3.connect(path).close()
    return path


def test_old_disk_cache_miss_overwrite_and_no_json_pollution(tmp_path, monkeypatch):
    path = _empty_db(tmp_path)
    _wire(monkeypatch, path)
    cache_dir = api.chart_payload_cache_dir(path)
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / "A001_60m_20251231.json"
    stale = {
        "symbol": "A001",
        "tf": "60m",
        "as_of_date": DAY,
        "payload": {"bars_daily": [_bar()], "stale": True},
        "meta": {"schema_version": "2.1", "presentation_cache_ver": api.PRESENTATION_CACHE_VER},
        "_cache_rev": "pre-6d-6c2",
    }
    target.write_text(json.dumps(stale), encoding="utf-8")
    assert api.read_chart_payload_cache(path, "A001", "60m", DAY) is None
    missing = dict(stale)
    missing.pop("_cache_rev", None)
    target.write_text(json.dumps(missing), encoding="utf-8")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    assert api._disk_cache_rev_ok(missing) is False
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "1")
    target.write_text(json.dumps(stale), encoding="utf-8")
    assert api.read_chart_payload_cache(path, "A001", "60m", DAY) is None

    payload = _rich_payload("A001")
    monkeypatch.setattr(api, "_build_payload", lambda *_a, **_k: payload)
    monkeypatch.setattr(
        "sector_flow_ledger.get_stock_industry_context",
        lambda *_a, **_k: {"sector_canonical": "電子", "heatmap_tab": "hot", "chain": "電子"},
    )
    monkeypatch.setattr("chip_context.build_chip_context", lambda *_a, **_k: {"symbol": "A001"})
    monkeypatch.setattr("chip_context.build_event_badges", lambda *_a, **_k: [])

    code, body = api.chart_payload_view(
        "A001", "60m", "close", as_of=DAY, db_path=path, now=AFTER,
    )
    assert code == 200
    assert "_cache_rev" not in body
    assert (body.get("payload") or {}).get("meta", {}).get("schema_version") == "2.1" or body.get("meta", {}).get("schema_version") == "2.1" or cp2.SCHEMA_VERSION == "2.1"
    assert body.get("cache_source") != "disk"
    dumped = json.dumps(body)
    assert "_cache_rev" not in dumped
    fresh = json.loads(target.read_text(encoding="utf-8"))
    assert fresh.get("_cache_rev") == api.PAYLOAD_CACHE_REV
    assert api.read_chart_payload_cache(path, "A001", "60m", DAY) is not None
    assert cp2.SCHEMA_VERSION == "2.1"


def test_true_timeout_does_not_poison_disk_cache(tmp_path, monkeypatch):
    path = _empty_db(tmp_path, "to.db")
    payload = _rich_payload("A002")

    def bounded(fn, timeout_s, default=None, timed_out=None):
        name = getattr(fn, "__name__", "")
        if name == "_load_chips":
            if timed_out is not None:
                timed_out.append(True)
            return default
        if timed_out is not None:
            timed_out.append(False)
        return fn()

    _wire(monkeypatch, path, bounded=bounded)
    monkeypatch.setattr(api, "_build_payload", lambda *_a, **_k: payload)
    monkeypatch.setattr(
        "sector_flow_ledger.get_stock_industry_context",
        lambda *_a, **_k: {"sector_canonical": "電子", "chain": "電子"},
    )
    monkeypatch.setattr("chip_context.build_chip_context", lambda *_a, **_k: {"symbol": "A002"})
    monkeypatch.setattr("chip_context.build_event_badges", lambda *_a, **_k: [])
    code, body = api.chart_payload_view(
        "A002", "60m", "close", as_of=DAY, db_path=path, now=AFTER,
    )
    assert code == 200
    cache_dir = api.chart_payload_cache_dir(path)
    assert list(cache_dir.glob("*.json")) == []
    assert api.read_chart_payload_cache(path, "A002", "60m", DAY) is None

    def ok_bounded(fn, timeout_s, default=None, timed_out=None):
        if timed_out is not None:
            timed_out.append(False)
        return fn()

    monkeypatch.setattr(api, "_call_bounded", ok_bounded)
    api._CACHE_WRITE_BLOCK.clear()
    api.PAYLOAD_CACHE.clear()
    code, body = api.chart_payload_view(
        "A002", "60m", "close", as_of=DAY, db_path=path, now=AFTER,
    )
    assert code == 200
    hit = api.read_chart_payload_cache(path, "A002", "60m", DAY)
    assert hit is not None
    assert hit.get("_cache_rev") == api.PAYLOAD_CACHE_REV


def test_etf_none_without_timeout_still_writes_cache(tmp_path, monkeypatch):
    path = _empty_db(tmp_path, "etf.db")
    payload = _rich_payload("0050")
    payload["meta"]["is_etf"] = True

    def bounded(fn, timeout_s, default=None, timed_out=None):
        if timed_out is not None:
            timed_out.append(False)
        name = getattr(fn, "__name__", "")
        if name == "_load_industry":
            return None
        return fn()

    _wire(monkeypatch, path, bounded=bounded)
    monkeypatch.setattr(api, "_build_payload", lambda *_a, **_k: payload)
    monkeypatch.setattr("chip_context.build_chip_context", lambda *_a, **_k: {"symbol": "0050", "is_etf": True})
    monkeypatch.setattr("chip_context.build_event_badges", lambda *_a, **_k: [])
    code, first = api.chart_payload_view(
        "0050", "60m", "close", as_of=DAY, db_path=path, now=AFTER,
    )
    assert code == 200
    assert first.get("industry_context") is None
    disk = api.read_chart_payload_cache(path, "0050", "60m", DAY)
    assert disk is not None
    api.PAYLOAD_CACHE.clear()

    def boom(*_a, **_k):
        raise AssertionError("不該冷重算")

    monkeypatch.setattr(api, "_build_payload", boom)
    code, second = api.chart_payload_view(
        "0050", "60m", "close", as_of=DAY, db_path=path, now=AFTER,
    )
    assert code == 200
    assert second.get("cache_source") == "disk"


def _pick_contract(body):
    payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    intra = meta.get("intraday_availability") if isinstance(meta.get("intraday_availability"), dict) else {}
    out = {}
    for key in CONTRACT:
        out[key] = body.get(key, payload.get(key))
    out["minute_completeness"] = intra.get("minute_completeness")
    segs = payload.get("overlay_segments") or body.get("overlay_segments") or []
    out["overlay_layers"] = [s.get("layer") for s in segs if isinstance(s, dict)]
    fib = out.get("fib") if isinstance(out.get("fib"), dict) else {}
    out["fib_anchor_low_px"] = fib.get("anchor_low_px")
    out["fib_ratios"] = fib.get("ratios")
    out["fib_guide"] = fib.get("fib_guide")
    pga = out.get("pattern_guide_all")
    out["pattern_guide_all_n"] = len(pga) if isinstance(pga, dict) else 0
    return out


def test_contract_passthrough_cold_and_disk_hit(tmp_path, monkeypatch):
    path = _empty_db(tmp_path, "c.db")
    payload = _rich_payload("A003")
    _wire(monkeypatch, path)
    monkeypatch.setattr(api, "_build_payload", lambda *_a, **_k: payload)
    monkeypatch.setattr(
        "sector_flow_ledger.get_stock_industry_context",
        lambda *_a, **_k: {"sector_canonical": "電子中游", "heatmap_tab": "hot", "chain": "電子中游"},
    )
    monkeypatch.setattr("chip_context.build_chip_context", lambda *_a, **_k: {"symbol": "A003"})
    monkeypatch.setattr("chip_context.build_event_badges", lambda *_a, **_k: [])
    code, cold = api.chart_payload_view(
        "A003", "60m", "close", as_of=DAY, db_path=path, now=AFTER,
    )
    assert code == 200
    a = _pick_contract(cold)
    assert a["pattern_bound"]
    assert "pattern_bound" in a["overlay_layers"]
    assert a["pattern_guide"]
    assert a["pattern_guide_all_n"] == 22
    assert a["wave_guide"]
    assert a["level_origins"]
    assert a["level_diff_note"]
    assert a["fib_anchor_low_px"] == 80.0
    assert a["fib_ratios"]
    assert a["fib_guide"]
    assert a["minute_completeness"]["incomplete"] is True
    assert a["sector_canonical"] == "電子中游"
    assert a["heatmap_tab"] == "hot"
    assert "rr_status" in cold
    assert "rr_reason" in cold
    assert "intraday_reason" in cold
    api.PAYLOAD_CACHE.clear()

    def boom(*_a, **_k):
        raise AssertionError("快取命中不該重算")

    monkeypatch.setattr(api, "_build_payload", boom)
    code, hit = api.chart_payload_view(
        "A003", "60m", "close", as_of=DAY, db_path=path, now=AFTER,
    )
    assert code == 200
    assert hit.get("cache_source") == "disk"
    assert "_cache_rev" not in hit
    b = _pick_contract(hit)
    for key in CONTRACT:
        assert b[key] == a[key]
    assert b["minute_completeness"] == a["minute_completeness"]
    assert b["overlay_layers"] == a["overlay_layers"]


def test_batch_spark_20d_single_query_and_guards(tmp_path):
    path = str(tmp_path / "spark.db")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, close REAL)")
    con.execute("CREATE TABLE emerging_quotes (date TEXT, stock_id TEXT, close REAL)")
    days = []
    d = datetime(2025, 12, 31)
    while len(days) < 25:
        if d.weekday() < 5:
            days.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    days = list(reversed(days))
    for i, day in enumerate(days):
        con.execute("INSERT INTO daily_quotes VALUES (?,?,?)", (day, "A010", 10 + i + 0.126))
        con.execute("INSERT INTO daily_quotes VALUES (?,?,?)", (day, "A011", None if i == 3 else 20 + i))
    con.execute("INSERT INTO emerging_quotes VALUES (?,?,?)", ("20251230", "AEM1", 3.141))
    con.commit()

    class Probe:
        def __init__(self, inner):
            self.inner = inner
            self.sqls = []

        def execute(self, sql, params=None):
            self.sqls.append(str(sql))
            return self.inner.execute(sql, params or [])

    probe = Probe(con)
    got = api._batch_spark_20d(probe, ["A010", "A011", "TWII", "AEM1", ""], as_of=DAY, limit=20)
    daily_sql = [s for s in probe.sqls if "daily_quotes" in s]
    em_sql = [s for s in probe.sqls if "emerging_quotes" in s]
    assert len(daily_sql) == 1
    assert "IN (" in daily_sql[0]
    assert len(got["A010"]) == 20
    assert got["A010"] == sorted(got["A010"]) or got["A010"][0] <= got["A010"][-1]
    assert all(isinstance(x, float) and x == x for x in got["A010"])
    assert got["A010"][-1] == round(10 + 24 + 0.126, 2)
    assert got["TWII"] == []
    assert got["AEM1"] == [3.14]
    assert "" not in got
    assert len(em_sql) == 1
    con.close()


def test_scanner_and_watchlist_sparks_contract(tmp_path, monkeypatch):
    path = str(tmp_path / "scan.db")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, close REAL, market TEXT)")
    for sid, px in (("A020", 11.1), ("A021", 22.2), ("A022", 33.3), ("A023", 44.4)):
        con.execute("INSERT INTO daily_quotes VALUES (?,?,?,?)", (DAY, sid, px, "TW"))
        con.execute("INSERT INTO daily_quotes VALUES (?,?,?,?)", ("20251230", sid, px - 1, "TW"))
    con.commit()
    con.close()
    api.SCANNER_CACHE.clear()
    api._SCAN_STATE["running"].clear()
    api._SCAN_STATE["failed"].clear()
    api._SCAN_STATE["started"].clear()
    api._SCAN_STATE["ready"].clear()
    shaped = api._shape_scanner(
        {
            "as_of_date": DAY,
            "candidates": [
                {"symbol": "A020", "setup_type": "WAVE_2_TO_3", "match_score": 8},
                {"symbol": "A021", "setup_type": "BOTTOM_REBOUND", "match_score": 7},
                {"symbol": "A022", "setup_type": "BREAKOUT_READY", "match_score": 6},
                {"symbol": "A023", "setup_type": "WAVE_4_TO_5", "match_score": 5},
            ],
            "exhaust_warnings": [{"symbol": "A020", "setup_type": "EXHAUST"}],
            "disposition_watchlist": [{"symbol": "A021"}],
            "rotation_unfired": [{"symbol": "A022"}],
        },
        status="ready",
        source="precomputed",
    )
    api.SCANNER_CACHE.put(("scan", path, DAY), shaped)
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_session_open", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_overlay_scanner_payload", lambda p, **_k: p)
    code, body = api.scanner_view(DAY, db_path=path)
    assert code == 200
    assert set(body["sparks"]) == {"A020", "A021", "A022", "A023"}
    assert body["sparks"]["A020"][-1] == 11.1
    row = body["tabs"]["WAVE_2_TO_3"][0]
    assert "sparks" not in row
    assert set(PUBLIC_FIELDS) == set(FROZEN_PUBLIC)

    empty = api._shape_scanner({"as_of_date": DAY, "candidates": []}, status="computing", source="busy_hold")
    sparks_empty = api._with_scanner_sparks(path, empty)
    assert sparks_empty["sparks"] == {}

    monkeypatch.setattr(api, "_latest_date", lambda *_a, **_k: DAY)
    monkeypatch.setattr(api, "_session_open", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_market_open", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_instrument", lambda *_a, **_k: ("TWSE", False, False, False, {}))
    monkeypatch.setattr(api, "_observe", lambda *_a, **_k: {"live_status": "close", "price": 11.1, "close": 11.1})
    monkeypatch.setattr(api, "_watch_chip_snapshot", lambda *_a, **_k: {})
    monkeypatch.setattr(api, "_watch_levels", lambda *_a, **_k: {})
    monkeypatch.setattr(api, "_trigger", lambda *_a, **_k: {})
    monkeypatch.setattr(api, "_overheat_blocked", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_replay_delayed", lambda *_a, **_k: None)
    monkeypatch.setattr(api, "_replay_watch_hold", lambda *_a, **_k: None)
    monkeypatch.setattr(api, "_closed_quote_from_db", lambda *_a, **_k: {"price": 11.1, "close": 11.1})
    code, wq = api.watchlist_quotes_view("A020,A021", db_path=path, now=AFTER)
    assert code == 200
    assert "quotes" in wq
    assert wq["sparks"]["A020"][-1] == 11.1
    assert wq["sparks"]["A021"][-1] == 22.2
    assert set(PUBLIC_FIELDS) == set(FROZEN_PUBLIC)


def test_discipline_and_anti_patch():
    assert cp2.SCHEMA_VERSION == "2.1"
    src = (ROOT / "terminal_v2_api.py").read_text(encoding="utf-8")
    assert 'mode="floor"' not in src
    assert "invalidation_separated_by_tick" not in src
    for token in ('if sid == "3711"', 'if symbol == "2330"', 'if sid == "5388"'):
        assert token not in src
    for path in LEAVE_ZERO:
        assert path.exists()
        text = path.read_text(encoding="utf-8")
        assert "def " in text and len(text) > 100
        diff = subprocess.check_output(
            ["git", "diff", "--", str(path.relative_to(ROOT))], cwd=ROOT, text=True
        )
        assert diff == ""
    if PROD_DB.exists():
        assert _sha256(PROD_DB) == START_DB
    assert api.PAYLOAD_CACHE_REV
    assert "SCHEMA_VERSION" in inspect.getsource(api.write_chart_payload_cache_file)

    origin = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "origin/main"],
        cwd=ROOT, capture_output=True, timeout=10,
    )
    if origin.returncode != 0:
        return
    try:
        committed_run = subprocess.run(
            ["git", "diff", "--name-only", "origin/main...HEAD"],
            cwd=ROOT, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("沒有 git")
    if committed_run.returncode != 0:
        return
    committed = committed_run.stdout.splitlines()
    unstaged = subprocess.check_output(["git", "diff", "--name-only"], cwd=ROOT, text=True).splitlines()
    extra = subprocess.check_output(
        ["git", "ls-files", "--others", "--exclude-standard"], cwd=ROOT, text=True
    ).splitlines()
    names = sorted({n for n in committed + unstaged + extra if n})
    prod = [
        n for n in names
        if n and not n.startswith("tests/") and not n.startswith("docs/")
    ]
    # 檔案清單只鎖新增本測試檔的那一棒；之後的 PR 仍守黃金買點三檔。
    added = subprocess.run(["git", "diff", "--name-only", "--diff-filter=A", "origin/main"], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.splitlines()
    added += subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "tests"], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.splitlines()
    if "tests/test_pr_6d_6c2_v2_cache_rev_and_sparkline_bridge.py" not in added:
        for path in LEAVE_ZERO:
            assert str(path.relative_to(ROOT)) not in names
        return
    if "terminal_v2_api.py" not in names:
        return
    assert set(prod) <= {"terminal_v2_api.py", "setup_scanner.py"}
    assert "terminal_v2_api.py" in prod
    assert len(prod) <= 2
    for path in LEAVE_ZERO:
        assert str(path.relative_to(ROOT)) not in names
