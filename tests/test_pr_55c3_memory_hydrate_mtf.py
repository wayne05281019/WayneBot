# -*- coding: utf-8 -*-
"""PR 5.5C-3：記憶體補 60m／30m／15m 後同步筆數、重算細微波與 MTF。全離線。"""
from __future__ import annotations

import hashlib
import math
from pathlib import Path

import pytest

import intraday_coverage as ic
import terminal_v2_api as tv2

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "wayne_market.db"
DAY = "20261224"
DAYS = [f"202612{d:02d}" for d in (14, 15, 16, 17, 18, 21, 22, 23, 24)]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _wave_bars(day_list, clocks, amp, period=1.5, base=100.0):
    rows = []
    n = 0
    for day in day_list:
        for hm in clocks:
            mid = base * (1 + amp * math.sin(n / period))
            rows.append({"t": f"{day}{hm}", "o": mid, "h": mid * 1.02, "l": mid * 0.98, "c": mid, "v": 12.0})
            n += 1
    return rows


def _payload(**over):
    meta = {
        "market": "twse",
        "is_liquidity_frozen": False,
        "is_disposition": False,
        "subwave_tf": None,
        "subwave_downgrade_reason": "no_minute_bars",
        "intraday_availability": {
            "60m": "unavailable", "30m": "unavailable", "15m": "unavailable",
            "count_60m": 0, "count_30m": 0, "count_15m": 0, "source_60m": "unavailable",
        },
    }
    meta.update(over.pop("meta", {}))
    base = {
        "meta": meta,
        "verdict": {
            "direction": "bull",
            "primary_code": "TREND_DRIFT",
            "primary_name_zh": "趨勢漂移",
            "mtf_resonance": "unavailable",
            "mtf_reason": "missing_60m",
            "match_status": "confirmed",
            "launch_allowed": True,
        },
        "levels": {
            "defense_px": 90.0,
            "invalidation_px": 85.0,
            "confirm_px": 110.0,
            "targets": [{"px": 120.0, "role": "T1"}],
        },
        "structure_observations": {},
        "holding_view": {},
        "overlay_segments": [{"id": "macro-0", "layer": "macro_wave", "source_tf": "D"}],
        "bars_daily": [{"trade_date": DAY, "ohlc_raw": {"o": 100, "h": 101, "l": 99, "c": 100}, "volume": 1000}],
        "bars_60m": [],
        "bars_30m": [],
        "bars_15m": [],
    }
    base.update(over)
    base["meta"] = meta
    return base


def _mem_by_interval(bars60=None, bars30=None, bars15=None):
    pack = {"60": list(bars60 or []), "30": list(bars30 or []), "15": list(bars15 or []), "1": []}

    def _mem(sid, interval, market=""):
        key = str(interval).replace("m", "")
        return list(pack.get(key) or [])

    return _mem


def _mtf_text(payload):
    cells = {c["key"]: c for c in tv2._mtf_cells(payload, None)}
    return cells["mtf"]["value"]


def _levels_snapshot(payload):
    lv = payload.get("levels") or {}
    v = payload.get("verdict") or {}
    return (
        v.get("primary_code"), v.get("direction"),
        lv.get("defense_px"), lv.get("invalidation_px"), lv.get("confirm_px"),
        list(lv.get("targets") or []),
    )


def test_hydrate_60m_syncs_counts_subwave_and_mtf(monkeypatch):
    live60 = _wave_bars(DAYS * 2, ic.LISTED_60, 0.12)
    live30 = _wave_bars(DAYS, ic.LISTED_30, 0.06, period=2.0)
    monkeypatch.setattr(tv2, "_mem_bars", _mem_by_interval(live60, live30))
    payload = _payload()
    before = _levels_snapshot(payload)
    out = tv2._hydrate_minutes_from_memory(payload, "X060", DAY, "60m")
    honesty = out["meta"]["intraday_availability"]
    assert honesty["count_60m"] == len(out["bars_60m"]) > 0
    assert honesty["count_30m"] == len(out["bars_30m"]) > 0
    assert honesty["source_60m"] == "memory_yahoo"
    assert out["meta"]["subwave_tf"] is not None
    assert out["verdict"]["mtf_resonance"] != "unavailable"
    assert _mtf_text(out) != "缺分K"
    assert _levels_snapshot(out) == before


def test_hydrate_15m_syncs_existing_60m_counts_and_mtf(monkeypatch):
    live60 = _wave_bars(DAYS * 2, ic.LISTED_60, 0.12)
    live15 = _wave_bars(DAYS, ic.LISTED_15, 0.012)
    payload = _payload()
    payload["bars_60m"] = live60
    payload["meta"]["intraday_availability"]["count_60m"] = 0
    monkeypatch.setattr(tv2, "_mem_bars", _mem_by_interval(bars15=live15))
    before = _levels_snapshot(payload)
    out = tv2._hydrate_15m_from_memory(payload, "X015", DAY)
    honesty = out["meta"]["intraday_availability"]
    assert honesty["count_15m"] == len(out["bars_15m"]) > 0
    assert honesty["count_60m"] == len(out["bars_60m"]) > 0
    assert out["meta"]["subwave_tf"] is not None
    assert out["verdict"]["mtf_resonance"] != "unavailable"
    assert _mtf_text(out) != "缺分K"
    assert _levels_snapshot(out) == before


def test_frozen_skips_60m_and_15m_hydrate(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("凍結標的不得記憶體補柱")

    monkeypatch.setattr(tv2, "_mem_bars", boom)
    frozen = _payload(meta={"is_liquidity_frozen": True, "intraday_availability": {"count_60m": 0}})
    same60 = tv2._hydrate_minutes_from_memory(frozen, "1260", DAY, "60m")
    same15 = tv2._hydrate_minutes_from_memory(frozen, "1260", DAY, "15m")
    assert same60 is frozen and same15 is frozen
    assert not (same60.get("bars_60m") or [])
    assert same60["verdict"]["mtf_resonance"] == "unavailable"
    assert _mtf_text(same60) == "缺分K"


def test_disposition_locks_60m_and_skips_15m(monkeypatch):
    live60 = _wave_bars(DAYS * 2, ic.LISTED_60, 0.12)
    live15 = _wave_bars(DAYS, ic.LISTED_15, 0.04)
    monkeypatch.setattr(tv2, "_mem_bars", _mem_by_interval(live60, bars15=live15))
    disp = _payload()
    disp["meta"]["is_disposition"] = True
    disp["verdict"]["direction"] = None
    disp["verdict"]["primary_code"] = "DISPOSITION_RANGE"
    out60 = tv2._hydrate_minutes_from_memory(disp, "X771", DAY, "60m")
    assert out60["bars_60m"]
    assert out60["meta"]["subwave_tf"] != "15m"
    assert out60["meta"]["subwave_downgrade_reason"] in {None, "disposition_no_15m"}
    if out60["meta"]["subwave_tf"] is None:
        assert out60["meta"]["subwave_downgrade_reason"] == "disposition_no_15m"
    same15 = tv2._hydrate_15m_from_memory(disp, "X771", DAY)
    assert same15 is disp or not (same15.get("bars_15m") or [])
    assert _mtf_text(out60) != "缺分K"


def test_hydrate_failure_stays_unavailable(monkeypatch):
    monkeypatch.setattr(tv2, "_mem_bars", lambda *a, **k: [])
    payload = _payload()
    out = tv2._hydrate_minutes_from_memory(payload, "X000", DAY, "60m")
    assert out is payload
    assert not (out.get("bars_60m") or [])
    assert (out.get("meta") or {}).get("intraday_availability", {}).get("count_60m", 0) == 0
    assert out["verdict"]["mtf_resonance"] == "unavailable"
    assert _mtf_text(out) == "缺分K"


def test_missing_minute_reps_after_60m_hydrate(monkeypatch):
    live60 = _wave_bars(DAYS * 2, ic.LISTED_60, 0.12)
    monkeypatch.setattr(tv2, "_mem_bars", _mem_by_interval(live60))
    for sid in ("8050", "6245", "8234", "3704"):
        out = tv2._hydrate_minutes_from_memory(_payload(), sid, DAY, "60m")
        assert out["meta"]["intraday_availability"]["count_60m"] > 0
        assert out["meta"]["subwave_tf"] is not None
        assert _mtf_text(out) != "缺分K"


def test_dynamic_db_sha256_readonly(tmp_path):
    import sqlite3

    path = tmp_path / "probe.db"
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE t(x INTEGER)")
        con.execute("INSERT INTO t VALUES (1)")
        con.commit()
    before = _sha(path)
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as con:
        con.execute("SELECT 1").fetchone()
    after = _sha(path)
    assert len(before) == 64 and after == before


@pytest.mark.production_db
def test_live_db_sha256_unchanged():
    assert DB.is_file()
    import sqlite3

    before = _sha(DB)
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        con.execute("SELECT date FROM daily_quotes WHERE stock_id=? AND date=? LIMIT 1", ("2330", "20261218")).fetchone()
    finally:
        con.close()
    after = _sha(DB)
    assert len(before) == 64 and after == before


def test_anti_patch_terminal_v2_api():
    text = Path(tv2.__file__).read_text(encoding="utf-8")
    for needle in ('if symbol ==', 'if sid ==', 'if stock_id ==', 'mode="floor"', "invalidation_separated_by_tick"):
        assert needle not in text, needle
    assert "resolve_subwave_tf" in text and "_mtf_core" in text
    assert "_refresh_after_minute_hydrate" in text
