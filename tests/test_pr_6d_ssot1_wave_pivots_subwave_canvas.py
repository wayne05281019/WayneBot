# -*- coding: utf-8 -*-
"""PR 6D-SSOT-1：多型態結構樞紐、15 分細微波座標浪號、畫布浪號可視化。臨時庫／合成 K，零寫正式庫。"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import chart_payload_v2 as cpv2
import elliott_wave_engine as ew
import single_verdict as sv

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
CANVAS = (ROOT / "static" / "terminal_v2_canvas.js").read_text(encoding="utf-8")
NODE = shutil.which("node")
PROD_DB = ROOT / "data" / "wayne_market.db"


def _dates(n: int, start: str = "2025-06-02") -> list:
    return [d.strftime("%Y%m%d") for d in pd.bdate_range(start, periods=n)]


def _path_frame(knots, n: int = 400, surge=None) -> pd.DataFrame:
    px = np.interp(np.arange(n), [k for k, _ in knots], [v for _, v in knots])
    vol = np.full(n, 1000.0)
    if surge:
        vol[surge[0]:surge[1]] = 3000.0
    return pd.DataFrame({
        "date": _dates(n), "open": px, "high": px * 1.01, "low": px * 0.99, "close": px, "volume": vol,
    })


def _bull_frame() -> pd.DataFrame:
    return _path_frame(
        [(0, 110), (150, 130), (200, 100), (280, 170), (320, 115), (385, 190), (392, 176), (399, 181)],
        surge=(340, 386),
    )


def _chop_frame(seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    chop = 100 + np.cumsum(rng.normal(0, 0.2, 400))
    return pd.DataFrame({
        "date": _dates(400), "open": chop, "high": chop + 0.5, "low": chop - 0.5, "close": chop, "volume": 1000.0,
    })


def _bear_frame() -> pd.DataFrame:
    return _path_frame(
        [(0, 180), (80, 175), (140, 210), (200, 120), (250, 145), (320, 70), (360, 95), (399, 55)],
        surge=(300, 330),
    )


def _node(script: str):
    if not NODE:
        pytest.skip("此環境沒有 node")
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr + out.stdout
    return json.loads(out.stdout)


def _overlay(tf: str, n: int) -> list:
    segs = []
    for i in range(n):
        segs.append({
            "layer": "subwave_60m_30m",
            "source_tf": tf,
            "wave_label": chr(0x2460 + min(i + 1, 19)),
            "start_point": {"wave_label": chr(0x2460 + min(i, 19)), "price": 10.0 + i, "kind": "BOTTOM"},
            "end_point": {"wave_label": chr(0x2460 + min(i + 1, 19)), "price": 11.0 + i, "kind": "TOP"},
        })
    return segs


def test_schema_version_is_2_1():
    assert cpv2.SCHEMA_VERSION == "2.1"
    assert cpv2.SCHEMA == "2.1"


def test_bull_bear_box_pattern_pivots_and_bear_not_relabeled_bull():
    bull_df = ew._normalize_ohlcv(_bull_frame())
    bull = ew._analyze_core(bull_df, "9999", "測多")
    ew.attach_structure_reference_pivots(bull, bull_df)
    assert bull.mode == "IMPULSE_BULL"
    assert len(bull.major_pivots) >= 3
    assert bull.is_reference is False
    bull_pts = cpv2.daily_wave_pivots(bull, bull_df, "TWSE")
    assert bull_pts and all(p.get("date") and p.get("price") and p.get("label") and p.get("kind") for p in bull_pts)

    bear_df = ew._normalize_ohlcv(_bear_frame())
    bear = ew._analyze_core(bear_df, "9998", "測空")
    ew.attach_structure_reference_pivots(bear, bear_df)
    assert bear.mode != "IMPULSE_BULL"
    if bear.mode == "IMPULSE_BEAR":
        assert any("起跌" in str(lab) or str(lab).startswith("(0") for lab, _ in bear.major_pivots)
    else:
        assert len(bear.major_pivots) >= 2
        assert bear.is_reference is True
    bear_pts = cpv2.daily_wave_pivots(bear, bear_df, "TWSE")
    assert bear_pts and all(p.get("label") for p in bear_pts)

    box_df = ew._normalize_ohlcv(_chop_frame())
    box = ew._analyze_core(box_df, "9997", "測箱")
    ew.attach_structure_reference_pivots(box, box_df)
    assert box.mode not in ("IMPULSE_BULL", "IMPULSE_BEAR")
    assert box.mode in ("FALLBACK_FIB_BOX", "CHART_PATTERN", "CORRECTIVE_ABC", "BOTTOM_ABC_BOUNCE")
    assert len(box.major_pivots) >= 2
    box_pts = cpv2.daily_wave_pivots(box, box_df, "TWSE")
    assert box_pts and all(p.get("date") and p.get("label") and p.get("kind") for p in box_pts)

    frame = _chop_frame(3)
    pat = ew.WaveAnalysisResult(mode="CHART_PATTERN", title_badge="W底醞釀", confidence_note="經典型態")
    pat.chart_pattern = SimpleNamespace(
        points=[(20, float(frame["low"].iloc[20]), "A"), (40, float(frame["high"].iloc[40]), "B"),
                (60, float(frame["low"].iloc[60]), "C")],
        context=[],
    )
    ew.attach_structure_reference_pivots(pat, ew._normalize_ohlcv(frame))
    assert pat.is_reference is True
    assert [lab for lab, _ in pat.major_pivots] == ["A", "B", "C"]
    pat_pts = cpv2.daily_wave_pivots(pat, frame, "TWSE")
    assert [p["label"] for p in pat_pts] == ["a", "b", "c"]


def test_parabolic_and_disposition_keep_underlying_structure():
    frame = ew._normalize_ohlcv(_bull_frame())
    res = ew._analyze_core(frame, "9999", "測多")
    ew.attach_structure_reference_pivots(res, frame)
    scan = {"primary": None, "elim_rows": [], "alternatives": []}
    para = sv.resolve_single_verdict(res, frame, scan, "PARABOLIC_RUN")
    assert para["primary_code"] == "PARABOLIC_RUN"
    assert para["launch_allowed"] is False
    assert para["underlying_wave_mode"] == res.mode
    assert cpv2.daily_wave_pivots(res, frame, "TWSE")

    disp = sv.resolve_single_verdict(res, frame, scan, "DISPOSITION_RANGE")
    assert disp["primary_code"] == "DISPOSITION_RANGE"
    assert disp["launch_allowed"] is False
    assert disp["underlying_wave_mode"] == res.mode
    assert disp.get("risk_note")

    frozen = sv.underlying_wave(SimpleNamespace(mode="FALLBACK_FIB_BOX", major_pivots=[], title_badge="x"))
    assert frozen["underlying_wave_mode"] is None


def test_subwave_15m_trim_requires_written_15m_coords():
    kw = dict(direction="bull", disposition=False, frozen=False, primary_code="IMPULSE_BULL")
    sub = {"subwave_tf": "15m", "subwave_segments_count": 9}
    assert cpv2.subwave_15m_trim_observation(sub, overlay_segments=_overlay("15m", 5), **kw) is True
    assert cpv2.subwave_15m_trim_observation(sub, overlay_segments=_overlay("15m", 4), **kw) is False
    assert cpv2.subwave_15m_trim_observation(sub, overlay_segments=_overlay("30m", 9), **kw) is False
    assert cpv2.subwave_15m_trim_observation(sub, overlay_segments=[], **kw) is False
    assert cpv2.subwave_15m_trim_observation(
        {"subwave_tf": "30m", "subwave_segments_count": 9}, overlay_segments=_overlay("15m", 5), **kw
    ) is False


def test_subwave_segments_carry_circled_wave_labels():
    from tests.test_pr_2b_mtf_15m import DAYS, _wave_bars
    import intraday_coverage as ic

    bars = _wave_bars(DAYS, ic.LISTED_15, 0.012)
    pct = cpv2.zigzag_pct_15m(bars[-cpv2.SUBWAVE_WINDOW["15m"]:])
    segs = cpv2._subwave_segments(bars[-cpv2.SUBWAVE_WINDOW["15m"]:], source_tf="15m", pct=pct)
    assert segs
    assert all(s.get("wave_label") for s in segs)
    assert all(s["start_point"].get("wave_label") and s["end_point"].get("wave_label") for s in segs)
    assert segs[0]["start_point"]["wave_label"] == "①"
    assert segs[0]["end_point"]["wave_label"] == "②"


def test_canvas_point_text_keeps_wave_label_and_macro_not_mutex():
    assert "drawDailyWaveSkeleton(ctx, opts, bars, start, end, xOf, yOf, price, labelReq, hasMacroWave)" in CANVAS
    assert "if (daily && opts.layers.macro && !opts.tape && !hasMacroWave)" not in CANVAS
    assert "opts.layers.sub || opts.layers.expand" in CANVAS
    body = CANVAS[CANVAS.index("function pointText"):CANVAS.index("var field = daily")]
    result = _node(
        "function fmtPx(p){ return String(p); }\nvar index=false;\n"
        + body
        + """
    console.log(JSON.stringify({
      wave: pointText({wave_label:'③', label:'H', price:116.5}),
      bracket: pointText({label:'[3]', price:35442}),
      high: pointText({label:'H', price:10})
    }));
    """
    )
    assert result["wave"].startswith("③ ")
    assert "高" not in result["wave"]
    assert result["bracket"].startswith("[3] ")
    assert result["high"].startswith("高 ")


def test_canvas_left_edge_keeps_cross_window_wave():
    fn = CANVAS[CANVAS.index("function drawDailyWaveSkeleton"):CANVAS.index("function drawTimeAxis")]
    ymd = CANVAS[CANVAS.index("function ymdKey"):CANVAS.index("function drawDailyWaveSkeleton")]
    result = _node(
        "var C={macro:'#fff'};\n"
        + ymd
        + fn
        + r"""
    const moves=[]; const labels=[];
    const ctx={save(){}, restore(){}, beginPath(){}, rect(){}, clip(){}, setLineDash(){},
      moveTo(x,y){ moves.push(['M',x,y]); }, lineTo(x,y){ moves.push(['L',x,y]); }, stroke(){} };
    const bars=[];
    for (let i=0;i<120;i++){
      const d = String(20261001 + i);
      bars.push({trade_date:d, ohlc_adj:{h:120,l:80}, ohlc_raw:{h:120,l:80}});
    }
    const opts={wavePivots:[
      {date:'20260901', price:90, label:'0', kind:'L'},
      {date:'20261015', price:110, label:'1', kind:'H'},
      {date:'20261040', price:95, label:'2', kind:'L'}
    ]};
    const price={x0:8, x1:400, y0:0, y1:200};
    const labelReq=[];
    drawDailyWaveSkeleton(ctx, opts, bars, 0, 120, i=>10+i, p=>p, price, labelReq, false);
    console.log(JSON.stringify({moves:moves.length, labels:labelReq.map(x=>x.text), first:moves[0]}));
    """
    )
    assert result["moves"] >= 2
    assert "1" in result["labels"] and "2" in result["labels"]
    assert result["first"][0] == "M"
    assert result["first"][1] == 8


def test_node_syntax_and_no_prod_db_touch():
    before = PROD_DB.stat().st_mtime_ns if PROD_DB.exists() else 0
    chk = subprocess.run([NODE or "node", "--check", str(ROOT / "static" / "terminal_v2_canvas.js")],
                         capture_output=True, text=True)
    assert chk.returncode == 0, chk.stderr
    after = PROD_DB.stat().st_mtime_ns if PROD_DB.exists() else 0
    assert after == before
