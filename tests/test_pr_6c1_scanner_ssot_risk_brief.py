# -*- coding: utf-8 -*-
"""PR 6C-1：選股 L1／SSOT、鏈內換手、stock_risk_brief 契約。合成庫可跑；真庫抽驗有檔才跑。"""
from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
from pathlib import Path

import pytest

import decision_card_signals
import main_runner
import screen_buckets
import sector_flow_ledger as sfl
import setup_scanner
import stock_risk_brief as srb
import terminal_v2_api as tv2
from setup_scanner import PUBLIC_FIELDS, scan_setup_candidates
from test_pr_6b1_sector_flow_ledger import (
    CORE19,
    NINE_TRACKS,
    SCHEMA,
    _days,
    _q,
    _tmp_db,
)
from test_setup_scanner import _bars, _db, _trend

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
BANNED = ("一線", "二線", "機率", "勝率")
FROZEN_PUBLIC = (
    "symbol", "name", "market", "sector", "as_of_date",
    "setup_type", "sub_tag", "match_score", "score_breakdown", "matched_factors",
    "close_px", "entry_ref_px", "defense_px", "invalidation_px", "confirm_px",
    "target_px", "target_1_px", "rr1", "rr_warning", "next_stage",
    "trigger_mode", "in_fill_window", "dual_basis_note", "heatmap_as_of",
    "heatmap_stale", "heatmap_rank", "chip_summary", "vol_reliable",
    "mtf_unavailable", "headwind_warning", "risk_note",
    "primary_code", "direction", "match_status", "launch_allowed",
)
FROZEN_TABS = (
    ("WAVE_2_TO_3", "2轉3"),
    ("WAVE_4_TO_5", "4轉5延伸"),
    ("BOTTOM_REBOUND", "落底反彈"),
    ("BREAKOUT_READY", "準備突破"),
)
FROZEN_FLOW = ("ignite", "buildup", "rotate_out", "safe_haven", "neutral")
FROZEN_COLS = (
    "trade_date", "chain", "stock_count", "turnover_twd", "turnover_share",
    "share_ratio_5d", "adv_ratio", "excess_ret", "limit_up_count", "flow_state",
    "streak_days", "heat_slope_3d", "counter_trend_ignite", "leader_symbol",
    "leader_broken", "wash_dish_warning", "us_anchor_group", "us_anchor_ret_3d",
    "updated_at", "vanguard_symbol", "chain_rotation_zh",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _wave_bull(*_a, **_k):
    class _Wave:
        single_verdict = {
            "primary_code": "IMPULSE_BULL",
            "direction": "bull",
            "match_status": "open",
            "launch_allowed": False,
            "defense_px": 90.0,
            "invalidation_px": 88.0,
            "confirm_px": 110.0,
            "entry_ref_px": 100.0,
            "next_stage": "確認向上突破",
            "trigger_mode": "intraday_alert",
        }
    return _Wave()


def test_contracts_frozen():
    assert tuple(PUBLIC_FIELDS) == FROZEN_PUBLIC
    assert tv2.SCANNER_TABS == FROZEN_TABS
    assert screen_buckets.BUCKET_TITLE["leave_zero"] == "剛離零"
    assert screen_buckets.BUCKET_TITLE["golden_buy"] == "還在零"
    assert inspect.getsource(decision_card_signals.leave_zero_from_quote_df)
    assert inspect.getsource(decision_card_signals.leave_zero_screen_ok)
    assert tuple(sfl.FLOW_STATE_ZH) == FROZEN_FLOW
    assert sfl._COLS == FROZEN_COLS
    src = inspect.getsource(main_runner.MainRunner._run_post_fuse_silent_tracks)
    for name in NINE_TRACKS:
        assert name in src
    from silent_track_runs import CORE_AFTER_FUSE
    assert tuple(CORE_AFTER_FUSE) == CORE19


def test_l1_rejects_skip_wave_and_payload(tmp_path, monkeypatch):
    db = tmp_path / "l1.db"
    good = _bars(_trend(), volume=900)
    thin = _bars(_trend(), volume=120)
    down = _bars(list(reversed(_trend())), volume=900)
    _db(db, [
        {"id": "2330", "name": "台積電", "market": "TW", "sector": "半導體業", "frame": good},
        {"id": "2317", "name": "鴻海", "market": "TW", "sector": "其他電子業", "frame": thin},
        {"id": "2010", "name": "春源", "market": "TW", "sector": "鋼鐵工業", "frame": down},
        {"id": "8046", "name": "南電", "market": "TW", "sector": "電子零組件業", "frame": good},
    ])
    con = sqlite3.connect(db)
    con.execute("INSERT INTO disposition_notices VALUES ('8046','20260160','20260180')")
    con.commit()
    con.close()
    wave_hits: list = []
    payload_hits: list = []

    def wave(frame, sid, *a, **k):
        wave_hits.append(str(sid))
        return _wave_bull()

    def payload(symbol, *a, **k):
        payload_hits.append(str(symbol))
        return {
            "verdict": {
                "primary_code": "IMPULSE_BULL",
                "direction": "bull",
                "match_status": "open",
                "launch_allowed": False,
            },
            "levels": {
                "entry_ref_px": 127.6,
                "defense_px": 121.5,
                "invalidation_px": 119.0,
                "confirm_px": 130.0,
                "next_stage": "確認向上突破",
                "trigger_mode": "intraday_alert",
            },
        }

    monkeypatch.setattr("elliott_wave_engine.analyze_wave_structure", wave)
    monkeypatch.setattr("headless_core.attach_headless", lambda *a, **k: None)
    monkeypatch.setattr("chart_payload_v2.build_chart_payload_v2", payload)
    result = scan_setup_candidates(str(db), as_of_date="20260170", limit=10, per_setup_limit=4)
    blocked = {"2317", "2010", "8046"}
    assert not (set(wave_hits) & blocked)
    assert not (set(payload_hits) & blocked)
    assert "2330" in wave_hits
    assert result["excluded"]["thin"] >= 1
    assert result["excluded"]["DISPOSITION_RANGE"] >= 1
    assert all(row["symbol"] not in blocked for row in result["candidates"])


def _wave_code(code, direction="bull"):
    class _Wave:
        single_verdict = {
            "primary_code": code,
            "direction": direction,
            "match_status": "open",
            "launch_allowed": False,
            "defense_px": 90.0,
            "invalidation_px": 88.0,
            "confirm_px": 110.0,
            "entry_ref_px": 100.0,
            "next_stage": "確認向上突破",
            "trigger_mode": "intraday_alert",
        }
    return _Wave()


def test_double_bottom_verdict_not_attack(tmp_path, monkeypatch):
    db = tmp_path / "dbtm.db"
    good = _bars(_trend(), volume=900)
    _db(db, [{"id": "8046", "name": "南電", "market": "TW", "sector": "電子零組件業", "frame": good}])
    monkeypatch.setattr("elliott_wave_engine.analyze_wave_structure", lambda *a, **k: _wave_code("DOUBLE_BOTTOM"))
    monkeypatch.setattr("headless_core.attach_headless", lambda *a, **k: None)
    monkeypatch.setattr(
        "chart_payload_v2.build_chart_payload_v2",
        lambda *a, **k: {
            "verdict": {
                "primary_code": "DOUBLE_BOTTOM", "direction": "bull",
                "match_status": "open", "launch_allowed": False,
            },
            "levels": {
                "entry_ref_px": 100.0, "defense_px": 90.0, "invalidation_px": 88.0,
                "confirm_px": 110.0, "next_stage": "確認向上突破", "trigger_mode": "intraday_alert",
            },
        },
    )
    result = scan_setup_candidates(str(db), as_of_date="20260170", limit=10, per_setup_limit=4)
    attack = setup_scanner.ATTACK_SETUPS
    rows = list(result["candidates"]) + list(result["exhaust_warnings"])
    assert all(row.get("setup_type") not in attack for row in rows)
    assert any("DOUBLE_BOTTOM" in str(c.get("reason") or "") for c in result["bear_conflict_watchlist"])


def test_payload_overwrite_double_bottom_drops_attack(tmp_path, monkeypatch):
    db = tmp_path / "align.db"
    good = _bars(_trend(), volume=900)
    _db(db, [{"id": "2330", "name": "台積電", "market": "TW", "sector": "半導體業", "frame": good}])
    monkeypatch.setattr("elliott_wave_engine.analyze_wave_structure", _wave_bull)
    monkeypatch.setattr("headless_core.attach_headless", lambda *a, **k: None)
    monkeypatch.setattr(
        "chart_payload_v2.build_chart_payload_v2",
        lambda *a, **k: {
            "verdict": {
                "primary_code": "DOUBLE_BOTTOM", "direction": "bull",
                "match_status": "open", "launch_allowed": False,
            },
            "levels": {
                "entry_ref_px": 100.0, "defense_px": 90.0, "invalidation_px": 88.0,
                "confirm_px": 110.0, "next_stage": "確認向上突破", "trigger_mode": "intraday_alert",
            },
        },
    )
    result = scan_setup_candidates(str(db), as_of_date="20260170", limit=10, per_setup_limit=4)
    attack = setup_scanner.ATTACK_SETUPS
    rows = list(result["candidates"]) + list(result["exhaust_warnings"])
    assert all(row.get("setup_type") not in attack for row in rows)
    assert any("DOUBLE_BOTTOM" in str(c.get("reason") or "") for c in result["bear_conflict_watchlist"])


def test_align_payload_only_top_n(tmp_path, monkeypatch):
    db = tmp_path / "topn.db"
    stocks = []
    for i, sid in enumerate(["2330", "2454", "2303", "2412", "1301", "2002"]):
        stocks.append({
            "id": sid, "name": f"名{sid}", "market": "TW", "sector": "半導體業",
            "frame": _bars(_trend(start=100 + i), volume=900),
        })
    _db(db, stocks)
    payload_hits: list = []

    def payload(symbol, *a, **k):
        payload_hits.append(str(symbol))
        return {
            "verdict": {"primary_code": "IMPULSE_BULL", "direction": "bull", "match_status": "open", "launch_allowed": False},
            "levels": {
                "entry_ref_px": 127.6, "defense_px": 121.5, "invalidation_px": 119.0,
                "confirm_px": 130.0, "next_stage": "確認向上突破", "trigger_mode": "intraday_alert",
            },
        }

    monkeypatch.setattr("elliott_wave_engine.analyze_wave_structure", _wave_bull)
    monkeypatch.setattr("headless_core.attach_headless", lambda *a, **k: None)
    monkeypatch.setattr("chart_payload_v2.build_chart_payload_v2", payload)
    result = scan_setup_candidates(str(db), as_of_date="20260170", limit=2, per_setup_limit=2)
    assert len(payload_hits) <= 2 + 2
    assert len(result["candidates"]) <= 2
    for row in result["candidates"]:
        assert set(row) <= set(PUBLIC_FIELDS) or set(PUBLIC_FIELDS) <= set(row)


def test_chain_rotation_not_wash(tmp_path):
    days = _days(30)
    bits = [SCHEMA]
    sids = [
        ("A1", "甲", "測鏈R"), ("A2", "乙", "測鏈R"), ("A3", "丙", "測鏈R"), ("A4", "丁", "測鏈R"),
        ("B1", "戊", "測鏈S"), ("B2", "己", "測鏈S"), ("B3", "庚", "測鏈S"), ("B4", "辛", "測鏈S"),
    ]
    for sid, name, chain in sids:
        bits.append(f"INSERT INTO stock_fine_industry VALUES ('{sid}','{chain}','[]','','t','t');")
        bits.append(f"INSERT INTO stock_universe VALUES ('{sid}','{name}','TWSE','STOCK','x');")
    for i, day in enumerate(days):
        bits.append(f"INSERT INTO index_daily VALUES ('{day}','TWII',100,101,99,100,0,0.2);")
        for sid, name, chain in sids:
            if chain != "測鏈R":
                bits.append(_q(day, sid, name, 100.0, 1000, -0.4, 4000, opn=101.0))
                continue
            if sid == "A1":
                px = 100.0 if i < len(days) - 2 else (80.0 if i == len(days) - 2 else 70.0)
                pct = 0.2 if i < len(days) - 2 else -8.0
                bits.append(_q(day, sid, name, px, 5000, pct, 9000, opn=px + 1))
            elif sid in ("A2", "A3"):
                px = 80.0 + i * 1.2
                pct = 9.6 if i >= len(days) - 3 else 1.2
                tk = 5000 if sid == "A2" else 4500
                bits.append(_q(day, sid, name, px, 3000, pct, tk, opn=px * 0.96))
            else:
                bits.append(_q(day, sid, name, 100.0, 800, 0.1, 400, opn=100.0))
    path = _tmp_db(tmp_path / "rot2", "\n".join(bits))
    rows = sfl.compute_sector_flow_window(path, days[-1], lookback_days=25, persist=False)
    a = next(r for r in rows if r["trade_date"] == days[-1] and r["chain"] == "測鏈R")
    assert a["leader_symbol"] == "A1"
    assert a["leader_broken"] is True
    assert a["wash_dish_warning"] is False
    assert a["chain_rotation_zh"] == "鏈內換手"
    assert a["vanguard_symbol"] in {"A2", "A3"}
    ctx = sfl.get_stock_industry_context(path, "A2", as_of=days[-1], persist=False)
    assert ctx["wash_dish_warning"] is False
    assert ctx["chain_rotation_zh"] == "鏈內換手"
    assert ctx["vanguard_symbol"] in {"A2", "A3"}
    heat = sfl.build_sector_heatmap_payload(path, as_of=days[-1], persist=False)
    blob = json.dumps(heat, ensure_ascii=False)
    assert "鏈內換手" in blob
    for bad in BANNED:
        assert bad not in blob
        assert bad not in json.dumps(ctx, ensure_ascii=False)


def _bars_payload(closes, vols=None, **extra):
    n = len(closes)
    vols = vols or [1000.0] * n
    bars = []
    for i, c in enumerate(closes):
        bars.append({
            "trade_date": f"202601{i+1:02d}",
            "ohlc_raw": {"o": c, "h": c * 1.01, "l": c * 0.99, "c": c},
            "volume": vols[i],
        })
    payload = {
        "meta": {"symbol": extra.get("symbol", "2330"), "is_disposition": extra.get("disposed", False),
                 "is_liquidity_frozen": extra.get("frozen", False)},
        "verdict": {
            "primary_code": extra.get("primary", "IMPULSE_BULL"),
            "direction": extra.get("direction", "bull"),
            "sub_tag": extra.get("sub_tag"),
        },
        "levels": {
            "defense_px": extra.get("defense", 96.0),
            "short_defense_px": extra.get("short", 96.0),
            "confirm_px": extra.get("confirm", 106.0),
            "targets": [{"px": extra.get("target", 106.0), "status": "open", "rr_ratio": extra.get("rr", 1.6)}],
        },
        "bars_daily": bars,
        "watching_view": {"rr1": extra.get("rr", 1.6), "confirm_px": extra.get("confirm", 106.0)},
        "holding_view": {"short_defense_px": extra.get("short", 96.0)},
    }
    return payload


def test_risk_brief_t_ladder_and_floor():
    mild = [90 + i * 0.2 for i in range(60)]
    mild[-1] = 100.0
    vols = [2000.0] * 59 + [800.0]
    t1 = srb.build_stock_risk_brief(
        payload=_bars_payload(mild, vols, short=96.0, target=106.0, confirm=106.0, rr=1.6),
        chip_context={"foreign_streak_days": 3, "margin_bal": None, "margin_util": None},
    )
    assert t1["t_ladder"] == "T1"
    assert t1["track"] == "A"
    assert t1["gate"] == "hint_only"
    assert "外資連買3日" in t1["advantages"]

    hot = [100.0] * 54 + [100, 108, 116, 125, 134, 144, 155]
    t3 = srb.build_stock_risk_brief(payload=_bars_payload(hot, primary="PARABOLIC_RUN", short=140.0, target=170.0))
    assert t3["t_ladder"] == "T3"
    assert t3["overheat_px_proxy"] is True
    assert t3["track"] == "C"

    down = [120 - i * 0.4 for i in range(60)]
    t4 = srb.build_stock_risk_brief(payload=_bars_payload(down, direction="bear", primary="V_TOP"))
    assert t4["t_ladder"] == "T4"
    assert t4["ideal_watch_zone"] == {"low": None, "high": None, "ideal_rr1": None}
    assert t4["short_defense_rr1"] is None or t4["short_defense_rr1"] > 0

    t2 = srb.build_stock_risk_brief(
        payload=_bars_payload(mild, [2000.0] * 60, short=80.0, target=101.0, rr=0.4),
    )
    assert t2["t_ladder"] == "T2"

    floor = srb.build_stock_risk_brief(
        payload=_bars_payload([100.0] * 60, short=99.0, target=112.0, rr=12.0),
    )
    assert floor["short_defense_rr1"] is not None
    assert floor["short_defense_rr1"] == pytest.approx(4.0, rel=1e-6)
    assert floor["wave_rr1"] == 12.0

    digest_closes = [100.0] * 60
    digest_vols = [1000.0] * 58 + [2500.0, 900.0]
    d = srb.build_stock_risk_brief(payload=_bars_payload(digest_closes, digest_vols))
    assert d["digest_0930_hint"] is True
    assert d["shrink_threshold"]["vs_v_peak"] == 0.55
    assert d["shrink_threshold"]["vs_mv5"] == 0.65

    none_m = srb.build_stock_risk_brief(
        payload=_bars_payload(mild),
        chip_context={"margin_bal": None, "margin_util": None, "margin_delta_5d": None},
    )
    blob = json.dumps(none_m, ensure_ascii=False)
    assert "margin" not in blob
    assert none_m["gate"] == "hint_only"
    for bad in BANNED:
        assert bad not in blob
        assert bad not in "".join(none_m["advantages"])
        assert bad not in "".join(none_m["must_see"])
    scan = srb.build_scanner_risk_brief({
        "symbol": "2330", "setup_type": "WAVE_2_TO_3", "direction": "bull",
        "primary_code": "IMPULSE_BULL", "entry_ref_px": 100, "defense_px": 96, "confirm_px": 108,
    })
    assert scan["gate"] == "hint_only"
    assert scan["t_ladder"] in {"T1", "T2", "T3", "T4"}


def test_bear_rr_not_negative_and_t4_zone_blank():
    down = [120 - i * 0.4 for i in range(60)]
    close = down[-1]
    bear_ok = srb.build_stock_risk_brief(payload=_bars_payload(
        down, direction="bear", primary="IMPULSE_BEAR",
        short=close + 12.0, target=close - 20.0, confirm=close - 20.0,
    ))
    assert bear_ok["t_ladder"] == "T4"
    assert bear_ok["short_defense_rr1"] is not None
    assert bear_ok["short_defense_rr1"] > 0
    assert bear_ok["ideal_watch_zone"] == {"low": None, "high": None, "ideal_rr1": None}

    bear_wrong_side = srb.build_stock_risk_brief(payload=_bars_payload(
        down, direction="bear", primary="IMPULSE_BEAR",
        short=close + 12.0, target=close + 40.0, confirm=close + 40.0,
    ))
    assert bear_wrong_side["t_ladder"] == "T4"
    assert bear_wrong_side["short_defense_rr1"] is None
    assert bear_wrong_side["ideal_watch_zone"]["low"] is None
    assert bear_wrong_side["ideal_watch_zone"]["high"] is None

    mild = [90 + i * 0.2 for i in range(60)]
    mild[-1] = 100.0
    disp = srb.build_stock_risk_brief(payload=_bars_payload(
        mild, disposed=True, primary="DISPOSITION_RANGE", direction="",
    ))
    assert disp["t_ladder"] == "T4"
    assert disp["short_defense_rr1"] is None
    assert disp["ideal_watch_zone"] == {"low": None, "high": None, "ideal_rr1": None}

    frozen = srb.build_stock_risk_brief(payload=_bars_payload(
        mild, frozen=True, primary="LIQUIDITY_FROZEN", direction="",
    ))
    assert frozen["t_ladder"] == "T4"
    assert frozen["short_defense_rr1"] is None
    assert frozen["ideal_watch_zone"] == {"low": None, "high": None, "ideal_rr1": None}

    inv_payload = _bars_payload(mild, [2000.0] * 60, short=96.0, target=101.0, rr=0.4)
    inv_payload["watching_view"]["pullback_watch_zone"] = {"zone_low": 110.0, "zone_high": 90.0}
    inv = srb.build_stock_risk_brief(payload=inv_payload)
    assert inv["t_ladder"] != "T4"
    zone = inv["ideal_watch_zone"]
    assert zone["low"] is not None and zone["high"] is not None
    assert zone["low"] <= zone["high"]
    if inv["short_defense_rr1"] is not None:
        assert inv["short_defense_rr1"] > 0


def test_scanner_and_chart_attach_risk_brief(tmp_path, monkeypatch):
    shaped = tv2._shape_scanner({
        "as_of_date": "20261224",
        "candidates": [{
            "symbol": "2330", "setup_type": "WAVE_2_TO_3", "name": "台積電",
            "direction": "bull", "primary_code": "IMPULSE_BULL",
            "entry_ref_px": 100, "defense_px": 96, "confirm_px": 108,
            "match_score": 70,
        }],
        "exhaust_warnings": [],
    }, status="ready", source="precomputed")
    assert "risk_briefs" in shaped
    assert "2330" in shaped["risk_briefs"]
    assert shaped["risk_briefs"]["2330"]["gate"] == "hint_only"
    assert set(shaped["tabs"]) == {c for c, _ in tv2.SCANNER_TABS}

    db = tmp_path / "chart.db"
    _db(db, [{"id": "2330", "name": "台積電", "market": "TW", "sector": "半導體業", "frame": _bars(_trend(), volume=900)}])
    fake = {
        "meta": {
            "symbol": "2330", "name": "台積電", "market": "twse",
            "as_of_date": "20260170", "latest_daily_date": "20260170",
            "intraday_availability": {"60m": "ok", "30m": "ok", "intraday_vol_reliable": True},
        },
        "verdict": {"primary_code": "WAVE_2_TO_3", "primary_name_zh": "2轉3", "direction": "bull",
                    "launch_allowed": True, "alternatives": [], "elim_rows": [], "prev_day_primary": "",
                    "mtf_resonance": "aligned"},
        "levels": {"defense_px": 98.0, "invalidation_px": 95.0, "confirm_px": 108.0, "short_defense_px": 98.0,
                   "targets": [{"px": 112.0, "status": "open", "rr_ratio": 1.8}]},
        "watching_view": {"rr1": 1.8, "confirm_px": 108.0},
        "holding_view": {"short_defense_px": 98.0},
        "bars_daily": [{
            "trade_date": "20260170", "timestamp": "20260170",
            "ohlc_raw": {"o": 100, "h": 102, "l": 99, "c": 101},
            "ohlc_adj": {"o": 100, "h": 102, "l": 99, "c": 101},
            "volume": 1000, "vol_reliable": True, "vr5": 1.0, "naked_k_tag": "STRONG_RED", "event_flags": [],
        }],
        "bars_60m": [{
            "trade_date": "20260170", "timestamp": "20260170",
            "ohlc_raw": {"o": 100, "h": 102, "l": 99, "c": 101},
            "ohlc_adj": {"o": 100, "h": 102, "l": 99, "c": 101},
            "volume": 100, "vol_reliable": True, "vr5": 1.0, "naked_k_tag": "STRONG_RED", "event_flags": [],
        }],
        "bars_30m": [], "bars_15m": [],
    }

    def builder(sid, day, dbp):
        return json.loads(json.dumps(fake))

    tv2.PAYLOAD_CACHE.clear()
    code, out = tv2.chart_payload_view(
        "2330", "60m", "close", as_of="20260170", db_path=str(db),
        builder=builder, cold_fetch=lambda *a: False,
    )
    assert code == 200
    assert out.get("risk_brief")
    assert out["risk_brief"]["gate"] == "hint_only"
    assert "chip_context" in out and "industry_context" in out


def test_anti_patch_new_lines():
    files = [
        ROOT / "setup_scanner.py",
        ROOT / "sector_flow_ledger.py",
        ROOT / "stock_risk_brief.py",
        ROOT / "terminal_v2_api.py",
    ]
    blob = "\n".join(p.read_text(encoding="utf-8") for p in files)
    assert 'mode="floor"' not in blob
    assert "invalidation_separated_by_tick" not in blob
    assert "disposition_for(" not in blob
    for src in (
        inspect.getsource(setup_scanner.scan_setup_candidates),
        inspect.getsource(sfl.vanguard_of) if hasattr(sfl, "vanguard_of") else inspect.getsource(sfl._compute_days),
        inspect.getsource(srb.build_stock_risk_brief),
        inspect.getsource(tv2.chart_payload_view),
        inspect.getsource(tv2._shape_scanner),
    ):
        assert "if symbol ==" not in src
        assert "if sid ==" not in src
    for bad in ("一線", "二線"):
        assert bad not in inspect.getsource(srb.build_stock_risk_brief)
        assert bad not in inspect.getsource(srb.build_scanner_risk_brief)


@pytest.mark.production_db
def test_prod_sample_risk_brief_readonly():
    if not PROD_DB.exists():
        pytest.skip("無正式庫，略過抽驗")
    before = _sha256(PROD_DB)
    uri = PROD_DB.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    as_of = "20261224"
    sample = ("6285", "2395", "5388", "6214", "2408", "5009", "2010", "7717")
    table = {}
    try:
        for sid in sample:
            rows = con.execute(
                "SELECT date, open, high, low, close, volume FROM daily_quotes "
                "WHERE stock_id=? AND replace(CAST(date AS TEXT),'-','')<=? "
                "ORDER BY date DESC LIMIT 80",
                (sid, as_of),
            ).fetchall()
            bars = []
            for rec in reversed(rows):
                bars.append({
                    "trade_date": rec[0],
                    "ohlc_raw": {"o": rec[1], "h": rec[2], "l": rec[3], "c": rec[4]},
                    "volume": rec[5],
                })
            payload = {
                "meta": {"symbol": sid, "is_disposition": False, "is_liquidity_frozen": False},
                "verdict": {},
                "levels": {},
                "bars_daily": bars,
                "watching_view": {},
                "holding_view": {},
            }
            brief = srb.build_stock_risk_brief(payload=payload, chip_context={"margin_bal": None})
            assert brief["gate"] == "hint_only"
            assert brief["t_ladder"] in {"T1", "T2", "T3", "T4"}
            assert brief["track"] in {"A", "B", "C"}
            rr = brief["short_defense_rr1"]
            assert rr is None or rr > 0
            zone = brief["ideal_watch_zone"] or {}
            if brief["t_ladder"] == "T4":
                assert zone.get("low") is None and zone.get("high") is None
            elif zone.get("low") is not None and zone.get("high") is not None:
                assert zone["low"] <= zone["high"]
            blob = json.dumps(brief, ensure_ascii=False)
            for bad in BANNED:
                assert bad not in blob
            table[sid] = {
                "t_ladder": brief["t_ladder"],
                "track": brief["track"],
                "overheat_px_proxy": brief["overheat_px_proxy"],
                "digest_0930_hint": brief["digest_0930_hint"],
                "short_defense_rr1": brief["short_defense_rr1"],
                "n_bars": len(bars),
            }
    finally:
        con.close()
    after = _sha256(PROD_DB)
    assert after == before
    Path("/tmp/pr6c1_sample.json").write_text(json.dumps(table, ensure_ascii=False, indent=2), encoding="utf-8")
    assert set(table) == set(sample)
