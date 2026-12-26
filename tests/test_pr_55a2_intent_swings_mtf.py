# -*- coding: utf-8 -*-
"""PR 5.5A-2：五階段主力意圖、細微波起點標、區間中段風報、mtf 中文接通。全離線合成。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd
import pytest

import chart_payload_v2 as cpv2
import terminal_v2_api as tv2
from main_force_intent import build_stage_adaptive_intent
from wave_confirm_60m import core_swings

pytestmark = pytest.mark.smoke


def _dates(n: int, start: str = "2026-01-02") -> list:
    return [d.strftime("%Y%m%d") for d in pd.bdate_range(start, periods=n)]


def _frame(closes, *, opens=None, highs=None, lows=None, vols=None) -> pd.DataFrame:
    n = len(closes)
    c = [float(x) for x in closes]
    o = [float(x) for x in (opens or c)]
    h = [float(x) for x in (highs or [max(o[i], c[i]) * 1.01 for i in range(n)])]
    lo = [float(x) for x in (lows or [min(o[i], c[i]) * 0.99 for i in range(n)])]
    v = [float(x) for x in (vols or [2000.0] * n)]
    return pd.DataFrame({"date": _dates(n), "open": o, "high": h, "low": lo, "close": c, "volume": v})


def _uptrend(n: int = 40, start: float = 80.0, step: float = 1.0, vol: float = 2000.0) -> list:
    return [start + i * step for i in range(n)]


# ── 五階段 ─────────────────────────────────────────────────────


def test_stage_e_frozen_disables_volume():
    out = build_stage_adaptive_intent(_frame(_uptrend()), is_liquidity_frozen=True, primary_mode="IMPULSE_BULL")
    assert out["stage"] == "E" and out["non_signal"] is True and out["volume_inference_disabled"] is True
    assert "流動性凍結" in out["diagnosis_zh"] and "停用量能" in out["diagnosis_zh"]


def test_stage_e_disposition_and_20m_alert():
    base = build_stage_adaptive_intent(_frame(_uptrend()), is_disposition=True, disposition_interval_min=5)
    assert base["stage"] == "E" and base["volume_inference_disabled"] is True
    assert "處置分盤期間量能受撮合制度壓抑" in base["diagnosis_zh"]
    assert "處置量縮禁止誤判為量價背離" in base["diagnosis_zh"]
    assert "disposition_volume_distorted" in base["tags"]
    alert = build_stage_adaptive_intent(
        _frame(_uptrend()), is_disposition=True, disposition_interval_min=20,
    )
    assert "20 分盤二度警示" in alert["diagnosis_zh"]
    assert "disposition_20m_alert" in alert["tags"]


def test_stage_e_thin_liquidity():
    out = build_stage_adaptive_intent(_frame(_uptrend(), vols=[100.0] * 40), thin_liquidity=True)
    assert out["stage"] == "E" and out["volume_inference_disabled"] is True
    assert "20 日均量偏薄" in out["diagnosis_zh"]


def test_stage_d_platform_sell_side_not_wash():
    closes = _uptrend(30, 120, -1.5)
    n = len(closes)
    opens = list(closes)
    highs = [c * 1.01 for c in closes]
    lows = [c * 0.99 for c in closes]
    # 最後一根：反彈逼近平台 90 留上影收黑
    opens[-1], highs[-1], lows[-1], closes[-1] = 88.0, 90.2, 86.5, 87.0
    df = _frame(closes, opens=opens, highs=highs, lows=lows, vols=[2500.0] * n)
    out = build_stage_adaptive_intent(
        df, primary_mode="BROKEN_TOP", direction="bear", resistance_px=90.0, box_high=90.0,
    )
    assert out["stage"] == "D" and out["non_signal"] is True
    assert "跌破平台後再上平台遇壓" in out["diagnosis_zh"]
    assert "偏賣方防守節奏" in out["diagnosis_zh"]
    assert "洗盤" not in out["diagnosis_zh"]
    assert "retest_platform_sell_side" in out["tags"]


def test_stage_d_volume_break_and_lower_wick_not_wash():
    closes = _uptrend(30, 100, -1.0)
    n = len(closes)
    opens = [c + 1.2 for c in closes]
    highs = [o + 0.3 for o in opens]
    lows = [c - 0.2 for c in closes]
    opens[-1], highs[-1], lows[-1], closes[-1] = 72.0, 72.4, 64.0, 64.2
    vols = [2000.0] * (n - 1) + [8000.0]
    df = _frame(closes, opens=opens, highs=highs, lows=lows, vols=vols)
    out = build_stage_adaptive_intent(df, primary_mode="IMPULSE_BEAR", direction="bear")
    assert out["stage"] == "D"
    assert "帶量摜破前低" in out["diagnosis_zh"]
    wick = _frame(
        _uptrend(24, 90, -0.8),
        opens=_uptrend(24, 89, -0.8),
        highs=_uptrend(24, 90.5, -0.8),
        lows=[x - 4 for x in _uptrend(24, 89, -0.8)],
        vols=[1800.0] * 24,
    )
    wick.loc[wick.index[-1], ["open", "high", "low", "close"]] = [70.0, 70.4, 64.0, 69.6]
    down = build_stage_adaptive_intent(wick, direction="bear", primary_mode="HS_TOP")
    assert down["stage"] == "D"
    assert "護盤" not in down["diagnosis_zh"]
    assert "洗盤" not in down["diagnosis_zh"]


def test_stage_c_climax_and_ma_rail():
    closes = _uptrend(40, 50, 2.0)
    vols = [1000.0] * 39 + [5000.0]
    opens = [c - 0.5 for c in closes]
    highs = list(closes)
    highs[-1] = closes[-1] + 8
    lows = [c - 0.4 for c in closes]
    opens[-1], closes[-1] = closes[-1] + 1, closes[-1] - 2
    df = _frame(closes, opens=opens, highs=highs, lows=lows, vols=vols)
    hot = build_stage_adaptive_intent(df, primary_mode="PARABOLIC_RUN")
    assert hot["stage"] == "C"
    assert "高檔天量派發" in hot["diagnosis_zh"] or "逢高調節警戒" in hot["diagnosis_zh"]
    calm = build_stage_adaptive_intent(
        _frame(_uptrend(40, 50, 1.2), vols=[1200.0] * 40), primary_mode="PARABOLIC_RUN",
    )
    assert calm["stage"] == "C"
    assert "沿短期均線強勢推進" in calm["diagnosis_zh"]


def test_impulse_bull_stays_stage_a_even_if_ma20_bias_high():
    closes = _uptrend(40, 50, 2.0)
    out = build_stage_adaptive_intent(
        _frame(closes, vols=[2000.0] * 40),
        primary_mode="IMPULSE_BULL", direction="bull", short_defense_px=closes[-5],
    )
    assert out["stage"] == "A"
    para = build_stage_adaptive_intent(
        _frame(closes, vols=[2000.0] * 40), primary_mode="PARABOLIC_RUN",
    )
    assert para["stage"] == "C"


def test_stage_a_shrink_wash_and_abandon():
    base = _uptrend(30, 90, 1.0)
    base[-4:] = [118.0, 117.0, 116.5, 116.8]
    opens = [c - 0.2 for c in base]
    highs = [c + 0.3 for c in base]
    lows = [c - 0.3 for c in base]
    opens[-1], highs[-1], lows[-1], base[-1] = 116.6, 117.0, 114.0, 116.5
    vols = [2500.0] * 29 + [800.0]
    hold = build_stage_adaptive_intent(
        _frame(base, opens=opens, highs=highs, lows=lows, vols=vols),
        primary_mode="IMPULSE_BULL", direction="bull", short_defense_px=114.0,
    )
    assert hold["stage"] == "A"
    assert "偏量縮洗盤整理" in hold["diagnosis_zh"] and "主力未棄守" in hold["diagnosis_zh"]
    brk = list(base)
    opens2, highs2, lows2 = list(opens), list(highs), list(lows)
    opens2[-1], highs2[-1], lows2[-1], brk[-1] = 116.5, 116.8, 110.0, 110.2
    vols2 = [2500.0] * 29 + [4000.0]
    drop = build_stage_adaptive_intent(
        _frame(brk, opens=opens2, highs=highs2, lows=lows2, vols=vols2),
        primary_mode="IMPULSE_BULL", direction="bull", short_defense_px=115.0,
    )
    assert drop["stage"] == "A"
    assert "帶量長黑跌破近期整理低點" in drop["diagnosis_zh"]


def test_stage_b_box_volume_phrases():
    n = 24
    closes = [100.0 + (i % 6 - 3) * 0.4 for i in range(n)]
    mid = build_stage_adaptive_intent(
        _frame(closes, vols=[800.0] * n),
        primary_mode="BOX_CONTINUATION", box_high=104.0, box_low=96.0,
    )
    assert mid["stage"] == "B" and mid["non_signal"] is True
    assert any(k in mid["diagnosis_zh"] for k in ("箱內量縮換手", "箱型區間整理", "回測箱底縮量守穩"))
    top_c = [102.8] * (n - 1) + [103.6]
    top = build_stage_adaptive_intent(
        _frame(top_c, vols=[800.0] * (n - 1) + [1600.0]),
        primary_mode="BOX_RANGE", box_high=104.0, box_low=96.0,
    )
    assert top["stage"] == "B"
    assert "逼近箱頂量增試攻" in top["diagnosis_zh"] or "箱" in top["diagnosis_zh"]


# ── 細微波起點 ────────────────────────────────────────────────


def _session_bars() -> list:
    seq = [
        (110.0, 125.0, 108.0, 120.0),
        (120.0, 122.0, 95.0, 98.0),
        (98.0, 140.0, 97.0, 135.0),
        (135.0, 136.0, 88.0, 92.0),
        (92.0, 150.0, 90.0, 145.0),
        (145.0, 146.0, 100.0, 105.0),
        (105.0, 160.0, 104.0, 155.0),
        (155.0, 156.0, 110.0, 118.0),
        (118.0, 170.0, 117.0, 165.0),
        (165.0, 166.0, 120.0, 128.0),
    ]
    clocks = ["0900", "1000", "1100", "1200", "1300"]
    bars = []
    for i, (o, h, lo, c) in enumerate(seq):
        day = 20261201 + i // 5
        t = f"{day}{clocks[i % 5]}"
        bars.append({"t": t, "o": o, "h": h, "l": lo, "c": c, "v": 10.0})
    return bars


def test_core_swings_start_label_then_a_b():
    swings = core_swings(_session_bars(), pct=0.04)
    assert swings
    assert swings[0]["label"].startswith("起點 ")
    assert not swings[0]["label"].startswith("a ")
    assert " a " not in f" {swings[0]['label']}"
    if len(swings) >= 2:
        assert swings[1]["label"].startswith("a ")
    if len(swings) >= 3:
        assert swings[2]["label"].startswith("b ")
    kinds = [m["kind"] for m in swings]
    assert all(kinds[i] != kinds[i + 1] for i in range(len(kinds) - 1))
    assert len(swings) <= 8


# ── payload 雙視角與主力意圖 ───────────────────────────────────


def _write_db(path: Path, symbol: str, frame: pd.DataFrame) -> None:
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE daily_quotes (stock_id TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, stock_name TEXT, market TEXT)"
    )
    for row in frame.itertuples(index=False):
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?)",
            (symbol, row.date, row.open, row.high, row.low, row.close, row.volume, symbol, "TWSE"),
        )
    con.commit()
    con.close()


def test_payload_main_force_intent_non_signal(tmp_path):
    n = 80
    px = [100 + i * 0.2 for i in range(n)]
    frame = _frame(px)
    db = tmp_path / "mfi.db"
    _write_db(db, "2330", frame)
    payload = cpv2.build_chart_payload_v2("2330", str(frame["date"].iloc[-1]), db_path=str(db))
    mfi = payload["main_force_intent"]
    assert mfi["non_signal"] is True
    assert mfi["stage"] in {"A", "B", "C", "D", "E"}
    assert set(mfi) >= {
        "stage", "stage_zh", "window_basis_zh", "diagnosis_zh", "tags",
        "volume_inference_disabled", "non_signal",
    }


def test_watching_range_mid_poor_rr_keeps_pure_ratio():
    levels = {
        "defense_px": 95.0, "invalidation_px": 90.0, "confirm_px": 112.0, "short_defense_px": 95.0,
        "targets": [{"rr_ratio": 0.47, "status": "open"}],
    }
    _, watching = cpv2.build_dual_views(
        levels=levels,
        verdict={"primary_code": "BOX_CONTINUATION", "direction": "bull"},
        observations={}, close=103.5, market="TWSE", launch_ok=False, disposition=False, frozen=False,
    )
    assert watching["rr1"] == pytest.approx(0.47)
    assert watching["rr_pass_1_5"] is False
    assert watching["range_mid_poor_rr"] is True
    assert watching["range_mid_note_zh"] == "區間中段・風報比不佳（待回測下緣或突破確認）"
    _, pass_view = cpv2.build_dual_views(
        levels={**levels, "targets": [{"rr_ratio": 1.6, "status": "open"}]},
        verdict={"primary_code": "BOX_CONTINUATION", "direction": "bull"},
        observations={}, close=103.5, market="TWSE", launch_ok=False, disposition=False, frozen=False,
    )
    assert pass_view["rr_pass_1_5"] is True
    assert pass_view["range_mid_poor_rr"] is False
    assert pass_view["range_mid_note_zh"] is None
    _, bear = cpv2.build_dual_views(
        levels=levels,
        verdict={"primary_code": "IMPULSE_BEAR", "direction": "bear"},
        observations={}, close=103.5, market="TWSE", launch_ok=False, disposition=False, frozen=False,
    )
    assert bear["range_mid_poor_rr"] is False
    _, frozen = cpv2.build_dual_views(
        levels=levels,
        verdict={"primary_code": "BOX_CONTINUATION"},
        observations={}, close=103.5, market="TWSE", launch_ok=False, disposition=False, frozen=True,
    )
    assert frozen["rr_pass_1_5"] is False
    assert frozen["range_mid_poor_rr"] is False


# ── mtf 中文接通 ───────────────────────────────────────────────


def test_mtf_cells_subwave_zh_and_conflict_lock():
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
    mapping = {
        "subwave_pending": "細微待確認",
        "subwave_consolidating": "細微整理中",
        "subwave_disposition_watch": "處置降級觀望",
    }
    for code, zh in mapping.items():
        payload["verdict"] = {"mtf_resonance": code, "mtf_label_zh": zh, "mtf_reason": "neutral_both"}
        cells = {c["key"]: c for c in tv2._mtf_cells(payload, None)}
        assert cells["mtf"]["value"] == zh
        assert cells["mtf"]["value"] != "未判"
