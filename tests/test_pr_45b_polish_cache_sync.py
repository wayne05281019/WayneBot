# -*- coding: utf-8 -*-
"""PR 4.5B：高乖離下檔回退、中文化漏碼、prior LRU、terminal_v2 三項收口。全離線。"""
from __future__ import annotations

import hashlib
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import chart_patterns as cpt
import headless_core as hc
import single_verdict as sv
import terminal_v2_api as tv2

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
SHADOW_15 = (
    "ROUNDING_TOP", "ROUNDING_BOTTOM", "CUP_HANDLE", "FLAG_BULL", "FLAG_BEAR",
    "ISLAND_BOTTOM", "ISLAND_TOP", "COMPOUND_HNS_B", "COMPOUND_HNS_T",
    "DIAMOND_TOP", "DIAMOND_BOTTOM", "BROADENING", "CHANNEL", "N_UP", "N_DOWN",
)
HOLD_6 = (
    "post_break_quiet", "parabolic_cooled", "parabolic_priority",
    "price_moved", "await_second_day", "confirmed_two_days",
)


def _bar(i, o, h, lo, c, v=2000.0):
    return {"date": f"2026{(i // 28) + 1:02d}{(i % 28) + 1:02d}", "open": o, "high": h, "low": lo, "close": c, "volume": v}


def _climb(n=40, start=100.0, step=3.0):
    rows = []
    px = start
    for i in range(n):
        rows.append(_bar(i, px, px + step + 0.5, px - 0.4, px + step, 3000.0))
        px += step
    return pd.DataFrame(rows)


def _res(**over):
    base = dict(
        direction="bull", trailing_stop=None, invalidation_price=None,
        major_pivots=[], targets={}, mode="IMPULSE_BULL", mtf_60_dir="",
        bars60=None, post_break=None, structure_df=None,
    )
    base.update(over)
    return SimpleNamespace(**base)


# ── (a) 高乖離下檔 ──────────────────────────────────────────────


def test_parabolic_bull_above_close_levels_fall_back_below_close():
    df = _climb(30, 50.0, 4.0)
    close = float(df["close"].iloc[-1])
    assert close / float(df["close"].iloc[-20]) - 1.0 >= 0.40
    high_def, high_inv = close + 40.0, close + 80.0
    scan = {"primary": None, "alternatives": [], "elim_rows": []}
    out = sv.resolve_single_verdict(
        _res(invalidation_price=high_inv), df, scan, "PARABOLIC_RUN",
        defense=high_def, invalidation=high_inv,
    )
    assert out["primary_code"] == "PARABOLIC_RUN"
    assert out["defense_px"] is not None and out["invalidation_px"] is not None
    assert out["defense_px"] <= close and out["invalidation_px"] <= close
    floor = float(df["low"].iloc[-20:].min())
    assert min(out["defense_px"], out["invalidation_px"]) >= floor - 1e-6


def test_parabolic_none_direction_also_keeps_real_support():
    df = _climb(28, 40.0, 5.0)
    close = float(df["close"].iloc[-1])
    d, i = sv._source_levels(
        close, close + 12.0, close + 25.0, None,
        {"primary_code": "PARABOLIC_RUN"}, {"primary": None, "elim_rows": []}, df,
    )
    assert d is not None and i is not None
    assert d <= close and i <= close


def test_source_levels_do_not_use_tick_split():
    src = Path(sv.__file__).read_text(encoding="utf-8")
    assert "invalidation_separated_by_tick" not in src
    assert 'mode="floor"' not in src


# ── (b) 中文漏碼 ────────────────────────────────────────────────


def test_name_zh_covers_shadow_and_chart_pattern_codes():
    missing = [code for code in SHADOW_15 if sv.primary_name_zh(code) == code]
    assert missing == []
    leftover = [c for c in sorted(cpt.SHADOW_PATTERNS | cpt.ENABLED_PATTERNS_V1) if sv.primary_name_zh(c) == c]
    assert leftover == []


def test_elim_rows_public_zh_shadow_gt_and_primary_flag():
    rows = tv2._elim_rows_public({
        "primary_code": "IMPULSE_BULL",
        "alternatives": [],
        "elim_rows": [
            {
                "code": "ROUNDING_TOP", "name": "ROUNDING_TOP", "tier": "shadow_only",
                "role": "shadow_only", "direction": "bear",
                "reject_reasons": ["shadow_only", ">5日均量"],
            },
            {
                "code": "BOX_RANGE", "name": "區間箱型", "tier": "core_v1",
                "direction": "both", "reject_reasons": ["position"],
            },
        ],
    })
    by_code = {r["code"]: r for r in rows}
    assert "圓弧" in by_code["ROUNDING_TOP"]["name"]
    assert "影子觀察型態（不作主判）" in by_code["ROUNDING_TOP"]["reject_reasons"]
    assert any("超過 5 日均量" in x for x in by_code["ROUNDING_TOP"]["reject_reasons"])
    assert ">" not in "".join(by_code["ROUNDING_TOP"]["reject_reasons"])
    assert by_code["ROUNDING_TOP"]["primary"] is False
    assert by_code["BOX_RANGE"]["primary"] is True
    assert by_code["BOX_RANGE"]["reject_reasons"] == ["位置不符"]


def test_mtf_conflict_labels_and_hold_reasons_zh():
    payload = {
        "meta": {"is_liquidity_frozen": False, "is_disposition": False},
        "verdict": {"mtf_resonance": "conf60_conflict_bear", "mtf_reason": "directional"},
        "bars_daily": [{"vol_reliable": True, "vr5": 1.0, "naked_k_tag": "REGULAR"}],
    }
    cells = {c["key"]: c for c in tv2._mtf_cells(payload, None)}
    assert cells["mtf"]["value"] == "60分偏空衝突"
    payload["verdict"]["mtf_resonance"] = "conf60_conflict_bull"
    cells = {c["key"]: c for c in tv2._mtf_cells(payload, None)}
    assert cells["mtf"]["value"] == "60分偏多衝突"
    for key in HOLD_6:
        assert key in tv2._REASON_ZH
        assert any("\u4e00" <= ch <= "\u9fff" for ch in tv2._REASON_ZH[key])


# ── (c) LRU + stock_id ──────────────────────────────────────────


def _dummy_res(df, sid=""):
    close = float(df["close"].iloc[-1])
    return SimpleNamespace(
        stock_id=sid, direction="bull", trailing_stop=close * 0.9,
        invalidation_price=close * 0.85, major_pivots=[], targets={},
        mode="IMPULSE_BULL", mtf_60_dir="", bars60=None, post_break=None,
        structure_df=None,
    )


def test_attach_headless_stock_id_optional_and_passed():
    df = _climb(50)
    res = _dummy_res(df)
    hc.attach_headless(res, df, anti_flap=False)
    res2 = _dummy_res(df)
    hc.attach_headless(res2, df, anti_flap=False, stock_id="X001")
    assert getattr(res2, "stock_id", "") == "X001"


def test_prior_verdicts_lru_hit_miss_and_thread_safe(monkeypatch):
    df = _climb(50)
    calls = {"n": 0}
    def fake_analyze(cut, sid, *a, **k):
        calls["n"] += 1
        return _dummy_res(cut, sid)

    monkeypatch.setattr("elliott_wave_engine.analyze_wave_structure", fake_analyze)
    hc.clear_prior_verdicts_cache()
    kw = dict(minute_bars=None, market="TWSE", disposition=False, ex_rights=False,
              emerging_lots=None, ex_rights_rows=None, stock_id="X001")
    first = hc._prior_verdicts(df, **kw)
    n1 = calls["n"]
    assert n1 >= 6
    second = hc._prior_verdicts(df, **kw)
    assert calls["n"] == n1
    assert first == second
    dirty = df.copy()
    dirty.loc[dirty.index[-2], "close"] = float(dirty["close"].iloc[-2]) + 1.5
    dirty.loc[dirty.index[-2], "volume"] = float(dirty["volume"].iloc[-2]) + 9
    hc._prior_verdicts(dirty, **kw)
    assert calls["n"] > n1
    hc.clear_prior_verdicts_cache()
    third = hc._prior_verdicts(df, **kw)
    assert first == third
    hc.clear_prior_verdicts_cache()
    bag = []

    def worker():
        bag.append(hc._prior_verdicts(df, **kw))

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(item == bag[0] for item in bag)


# ── (d) terminal_v2 三項 ────────────────────────────────────────


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_instrument_emerging_20d_window_matches_headless(tmp_path):
    path = tmp_path / "em.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE emerging_quotes(stock_id TEXT, date TEXT, volume REAL)")
    days = pd.bdate_range("2026-11-24", periods=20).strftime("%Y%m%d")
    for i, day in enumerate(days):
        vol = 5.0 if i == 3 else 40.0
        con.execute("INSERT INTO emerging_quotes VALUES (?,?,?)", ("9901", day, vol))
    for i, day in enumerate(days):
        con.execute("INSERT INTO emerging_quotes VALUES (?,?,?)", ("9902", day, 40.0))
    con.commit()
    con.close()
    before = _sha(path)
    bus = tv2.QuoteBus("20261223", str(path))
    _, frozen_spike, *_ = tv2._instrument(bus, "9901", "20261223")
    _, frozen_ok, *_ = tv2._instrument(bus, "9902", "20261223")
    assert frozen_spike is True
    assert frozen_ok is False
    assert _sha(path) == before


def test_hydrate_15m_syncs_subwave_and_skips_frozen(monkeypatch):
    payload = {
        "meta": {
            "market": "twse", "is_liquidity_frozen": False, "is_disposition": False,
            "subwave_tf": None, "subwave_downgrade_reason": "no_minute_bars",
            "intraday_availability": {},
        },
        "verdict": {"direction": "bull"},
        "structure_observations": {},
        "holding_view": {},
        "bars_60m": [],
        "bars_30m": [],
    }
    mem = [{"t": f"20261223{h:02d}{m:02d}", "o": 10, "h": 11, "l": 9, "c": 10.5, "v": 3}
           for h in range(9, 14) for m in (0, 15, 30, 45)]

    monkeypatch.setattr(tv2, "_mem_bars", lambda *a, **k: list(mem))

    def fake_sub(*a, **k):
        return {"subwave_tf": "15m", "subwave_downgrade_reason": "60m_missing,30m_sparse", "subwave_segments_count": 6}

    import chart_payload_v2 as cpv2
    monkeypatch.setattr(cpv2, "resolve_subwave_tf", fake_sub)
    out = tv2._hydrate_15m_from_memory(payload, "X001", "20261223")
    assert out["meta"]["subwave_tf"] == "15m"
    assert out["meta"]["subwave_segments_count"] == 6
    assert out["structure_observations"]["subwave_15m_trim_hint"] is True
    assert out["holding_view"]["subwave_trim_hint"] is True

    frozen = dict(payload)
    frozen["meta"] = dict(payload["meta"], is_liquidity_frozen=True)
    called = {"n": 0}

    def boom(*a, **k):
        called["n"] += 1
        raise AssertionError("frozen must not resolve subwave")

    monkeypatch.setattr(cpv2, "resolve_subwave_tf", boom)
    same = tv2._hydrate_15m_from_memory(frozen, "X001", "20261223")
    assert called["n"] == 0
    assert same is frozen or same["meta"].get("subwave_tf") is None

    disp = dict(payload)
    disp["meta"] = dict(payload["meta"], is_disposition=True)
    same_d = tv2._hydrate_15m_from_memory(disp, "X001", "20261223")
    assert called["n"] == 0
    assert same_d["meta"].get("subwave_tf") is None


def test_observe_exposes_price_source():
    now = datetime(2026, 12, 23, 10, 1, tzinfo=tv2.TAIPEI)
    bus = SimpleNamespace(day="20261223", record=lambda *a, **k: None)
    q = {"close": 100.0, "update_time": "10:01:00", "volume": 10, "yesterday_close": 99.0, "price_source": "fugle"}
    out = tv2._observe(bus, "X001", q, now)
    assert out["live_status"] == "ok"
    assert out["price_source"] == "fugle"


def test_production_files_have_no_symbol_patches():
    needles = (
        "if symbol ==", "if sid ==", "if stock_id ==",
        'mode="floor"', "invalidation_separated_by_tick",
        "ALTER TABLE", "/live/terminal", "leave_zero", "golden_buy",
    )
    for name in ("single_verdict.py", "headless_core.py", "chart_payload_v2.py", "terminal_v2_api.py"):
        added = Path(name).read_text(encoding="utf-8")
        for needle in needles:
            assert needle not in added, needle
