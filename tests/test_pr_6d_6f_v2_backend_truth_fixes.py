# -*- coding: utf-8 -*-
"""PR 6D-6F：Fib 錨點、冷載入產業鏈、型態邊界、解說一致、選股防守同源、15 分量差說明。全離線、正式庫唯讀。"""
from __future__ import annotations

import hashlib
import inspect
import json
import re
import sqlite3
import subprocess
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import chart_payload_v2 as cp2
import setup_scanner as ss
import structure_readout as sr
import terminal_v2_api as api
from test_pr_6c4_rotation_tab_a_and_fixes import DAY as ROT_DAY, _seed, _sessions
from test_pr_6d_6c2_v2_cache_rev_and_sparkline_bridge import AFTER, DAY, _empty_db, _rich_payload, _wire

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
SELF = "tests/test_pr_6d_6f_v2_backend_truth_fixes.py"
PROD_DB = ROOT / "data" / "wayne_market.db"
PROD = {"chart_payload_v2.py", "structure_readout.py", "terminal_v2_api.py", "setup_scanner.py"}
LEAVE_ZERO = {"decision_card_signals.py", "leave_zero_layers.py", "winrate_buypoint.py"}
AS_OF = "20261231"
FIB_SYMS = ("2330", "2359", "2891", "3711", "4904", "TWII", "TWOII", "0050")
READ_SYMS = ("2330", "3596", "6470", "6870", "7819", "5388", "7765", "3259", "4904")
JARGON = ("引擎", "標成", "標在", "官方柱", "測底", "這段標籤", "樞紐")
PATCHES = ("if symbol ==", 'mode="floor"', "invalidation_separated_by_tick")


def _sha256(path: Path):
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _days(n: int, end: str = DAY) -> list:
    d, out = datetime.strptime(end, "%Y%m%d"), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return out[::-1]


def _bars(closes, *, flags=None) -> list:
    out = []
    for i, (day, c) in enumerate(zip(_days(len(closes)), closes)):
        ohlc = {"o": c, "h": c + 1.0, "l": c - 1.0, "c": c}
        raw = {k: v * 2 for k, v in ohlc.items()}
        out.append({"trade_date": day, "ohlc_adj": ohlc, "ohlc_raw": raw, "volume": 1000.0,
                    "event_flags": list(flags or []) if i == len(closes) - 1 else []})
    return out


def _frame(closes) -> pd.DataFrame:
    return pd.DataFrame([{"date": b["trade_date"], "open": b["ohlc_adj"]["o"], "high": b["ohlc_adj"]["h"],
                          "low": b["ohlc_adj"]["l"], "close": b["ohlc_adj"]["c"], "volume": 1000.0}
                         for b in _bars(closes)])


def _text(guide) -> str:
    return "".join(str(v) for v in (guide or {}).values())


def _check_fib(fib, bars):
    by_day = {b["trade_date"]: b["ohlc_adj"] for b in bars}
    assert fib["anchor_low_px"] == by_day[fib["anchor_low_date"]]["l"]
    assert fib["anchor_high_px"] == by_day[fib["anchor_high_date"]]["h"]
    assert f"{fib['anchor_low_date']} 低點 {fib['anchor_low_px']:.2f}" in fib["fib_guide"]
    assert f"{fib['anchor_high_date']} 高點 {fib['anchor_high_px']:.2f}" in fib["fib_guide"]
    for px in fib["ratios"].values():
        assert fib["anchor_low_px"] <= px <= fib["anchor_high_px"]


def _check_bound(bound, segs):
    drawn = [s for s in segs if s.get("layer") == "pattern_bound"]
    if not bound or bound.get("missing_coords"):
        assert drawn == []
        return
    assert bound["upper_px"] >= bound["lower_px"]
    roles = [e["role"] for e in bound["edges"]]
    assert len(roles) == len(set(roles)) and roles.count("頸線") <= 1
    assert len(set(bound["line_roles"])) == 2
    if bound.get("neck_px") is not None:
        assert bound["lower_px"] <= bound["neck_px"] <= bound["upper_px"]
    assert [s["role"] for s in drawn] == roles
    for seg, e in zip(drawn, bound["edges"]):
        for k in ("start_date", "end_date", "start_px", "end_px"):
            assert seg[k] == e[k]
        assert seg["start_point"]["price"] == e["start_px"] and seg["end_point"]["price"] == e["end_px"]
    assert drawn[0]["end_px"] == bound["upper_px"] and drawn[1]["end_px"] == bound["lower_px"]
    if bound["code"].startswith("TRI_"):
        assert bound["shape"] == "sloped" and bound["line_roles"] == ["上軌", "下軌"]
        assert all(s["start_date"] < s["end_date"] for s in drawn)
        assert any(s["start_px"] != s["end_px"] for s in drawn)


# ---------------------------------------------------------------- #5 Fib
@pytest.mark.parametrize("bull", [True, False])
@pytest.mark.parametrize("rising", [True, False])
def test_fib_anchors_come_from_canvas_bars(bull, rising):
    closes = [100.0 + (i if rising else -i) * 0.8 + (i % 7) for i in range(70)]
    closes[-6] += 9
    closes[-11] -= 9
    bars = _bars(closes)
    wrong = {"anchor_low_date": bars[0]["trade_date"], "anchor_low_px": 1.0,
             "anchor_high_date": bars[-1]["trade_date"], "anchor_high_px": 9999.0,
             "direction": "回檔觀察" if bull else "反彈壓力", "ratios": {"0.618": 5.0}, "fib_guide": "舊"}
    fib = cp2.fib_from_bars(wrong, bars, bull=bull)
    _check_fib(fib, bars)
    assert fib["direction"] == wrong["direction"]
    assert (fib["ratios"]["0.382"] > fib["ratios"]["0.618"]) is bull
    leg = sr.recent_swing_leg(_frame(closes), bull=bull)
    by_day = {b["trade_date"]: b["ohlc_adj"] for b in bars}
    a, b = ("l", "h") if bull else ("h", "l")
    assert by_day[leg["start_date"]][a] == leg["leg_start"]
    assert by_day[leg["end_date"]][b] == leg["leg_end"]


def test_fib_without_pack_or_bars_is_none():
    assert cp2.fib_from_bars({}, _bars([10.0] * 30), bull=True) is None
    assert cp2.fib_from_bars({"direction": "回檔觀察"}, _bars([10.0, 11.0]), bull=True) is None


# ---------------------------------------------------------------- #8 產業鏈與快取
def _chain_db(tmp_path):
    path = _empty_db(tmp_path, "chain.db")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE stock_fine_industry (stock_id TEXT, chain TEXT)")
    con.execute("INSERT INTO stock_fine_industry VALUES ('A101', '電子中游-網通')")
    con.commit()
    con.close()
    return path


def _wire_ctx(monkeypatch, path, *, industry, chips=None, bounded=None):
    _wire(monkeypatch, path, bounded=bounded)
    monkeypatch.setattr(api, "_build_payload", lambda *_a, **_k: _rich_payload("A101"))
    monkeypatch.setattr("sector_flow_ledger.get_stock_industry_context", lambda *_a, **_k: industry)
    monkeypatch.setattr("chip_context.build_chip_context", lambda *_a, **_k: chips or {"symbol": "A101"})
    monkeypatch.setattr("chip_context.build_event_badges", lambda *_a, **_k: [])


def _view(path):
    code, body = api.chart_payload_view("A101", "60m", "close", as_of=DAY, db_path=path, now=AFTER)
    assert code == 200
    return body


def test_cold_timeout_keeps_sector_and_skips_disk_cache(tmp_path, monkeypatch):
    path = _chain_db(tmp_path)

    def bounded(fn, timeout_s, default=None, timed_out=None):
        late = getattr(fn, "__name__", "") == "_load_industry"
        if timed_out is not None:
            timed_out.append(late)
        return default if late else fn()

    _wire_ctx(monkeypatch, path, industry=None, bounded=bounded)
    body = _view(path)
    assert body["sector_canonical"] == "電子中游-網通"
    assert body["industry_context"]["sector_canonical"] == "電子中游-網通"
    assert body["industry_context"]["timed_out"] is True
    assert body["industry_context"]["flow_state"] is None
    assert list(api.chart_payload_cache_dir(path).glob("*.json")) == []

    _wire_ctx(monkeypatch, path, industry={"chain": "電子中游-網通", "sector_canonical": "電子中游-網通"})
    body = _view(path)
    assert "_cache_rev" not in json.dumps(body)
    assert api.read_chart_payload_cache(path, "A101", "60m", DAY)["_cache_rev"] == "6d-6f-1"
    api.PAYLOAD_CACHE.clear()


@pytest.mark.parametrize("which", ["industry", "chips"])
def test_self_reported_timeout_never_reaches_disk(tmp_path, monkeypatch, which):
    path = _chain_db(tmp_path)
    industry = {"chain": "電子中游-網通", "sector_canonical": "電子中游-網通"}
    chips = {"symbol": "A101"}
    (industry if which == "industry" else chips)["timed_out"] = True
    _wire_ctx(monkeypatch, path, industry=industry, chips=chips)
    assert _view(path)["sector_canonical"] == "電子中游-網通"
    api._CACHE_WRITE_BLOCK.clear()
    api.PAYLOAD_CACHE.clear()
    key = "industry_context" if which == "industry" else "chip_context"
    assert api.write_chart_payload_cache_file(path, "A101", "60m", DAY, {"payload": {}, key: {"timed_out": True}}) is False
    assert list(api.chart_payload_cache_dir(path).glob("*.json")) == []


def test_lookup_is_single_key_and_cache_rev_bumped(tmp_path):
    path = _chain_db(tmp_path)
    assert api.lookup_sector_canonical(path, "A101") == "電子中游-網通"
    assert api.lookup_sector_canonical(path, "ZZZZ9") == ""
    src = inspect.getsource(api.lookup_sector_canonical)
    assert "heatmap" not in src and "get_stock_industry_context" not in src
    assert api.PAYLOAD_CACHE_REV == "6d-6f-1" and cp2.SCHEMA_VERSION == "2.1"
    assert api._disk_cache_rev_ok({"_cache_rev": "6d-6c2-1"}) is False


# ---------------------------------------------------------------- #9 型態邊界
def _pat(code, neck, points=(), lines=(), **kw):
    return SimpleNamespace(code=code, name=code, neck=neck, points=list(points), lines=list(lines), **kw)


def test_sloped_hs_neck_gives_one_neck_above_support():
    df = _frame([100.0] * 50)
    pat = _pat("HS_BOTTOM", 95.0, [(10, 92.0, "左肩"), (25, 87.0, "頭"), (40, 93.0, "右肩")],
               [(((15, 107.0), (30, 99.0)), "頸線")])
    bound = cp2.build_pattern_bound(pat, df, primary_code="HS_BOTTOM")
    assert (bound["upper_px"], bound["neck_px"], bound["lower_px"]) == (95.0, 95.0, 87.0)
    assert bound["line_roles"] == ["頸線", "下緣支撐"]
    _check_bound(bound, cp2.pattern_bound_segments(bound))


@pytest.mark.parametrize("pat", [
    _pat("BROKEN_BOTTOM", 101.0, [(45, 99.0, "刺破低")]),
    _pat("V_TOP", 90.0, [(40, 110.0, "尖頂")]),
    _pat("BOX_CONTINUATION", 100.0),
    _pat("BOX_RANGE", 110.0, [], [(((10, 110.0), (49, 110.0)), "箱頂"), (((10, 90.0), (49, 90.0)), "箱底")]),
])
def test_roles_are_unique(pat):
    df = _frame([95.0 + i % 10 for i in range(50)])
    bound = cp2.build_pattern_bound(pat, df, primary_code=pat.code)
    assert not bound["missing_coords"]
    _check_bound(bound, cp2.pattern_bound_segments(bound))


def test_invalid_bound_is_omitted():
    df = _frame([100.0] * 50)
    for pat in (_pat("HS_BOTTOM", 80.0, [(20, 90.0, "頭")]), _pat("BOX_CONTINUATION", 100.0)):
        flat = df.assign(high=100.0, low=100.0)
        bound = cp2.build_pattern_bound(pat, flat, primary_code=pat.code)
        assert bound["missing_coords"] is True and "upper_px" not in bound
        assert cp2.pattern_bound_segments(bound) == []


def test_triangle_uses_two_real_pivots_per_rail():
    df = _frame([500.0] * 50)
    days = list(df["date"])
    pat = _pat("TRI_SYM", 513.0,
               [(20, 451.0, "起漲底 451.0"), (28, 619.0, "上軌1 619.0"), (36, 446.0, "下軌1 446.0"),
                (38, 560.0, "上軌2 560.0"), (45, 483.0, "下軌2 483.0")],
               [(((28, 619.0), (38, 560.0)), "上軌"), (((20, 445.9), (45, 470.6)), "下軌")])
    bound = cp2.build_pattern_bound(pat, df, primary_code="TRI_SYM")
    segs = cp2.pattern_bound_segments(bound)
    _check_bound(bound, segs)
    assert [(s["start_date"], s["start_px"], s["end_date"], s["end_px"]) for s in segs] == [
        (days[28], 619.0, days[38], 560.0), (days[36], 446.0, days[45], 483.0)]
    assert (bound["upper_px"], bound["lower_px"], bound["neck_px"]) == (560.0, 483.0, None)


# ---------------------------------------------------------------- #10 #11 #15 解說
def test_box_midpoint_is_not_called_box_top():
    out = sr.level_origins_for(primary="BOX_CONTINUATION", confirm_px=2175, defense_px=2090,
                               neck_px=2175, upper_px=2385, lower_px=1960, pattern_name="中繼箱")
    assert "箱體上緣壓力" not in out["confirm"]
    assert "中軸" in out["confirm"] and "2175" in out["confirm"] and "箱頂壓力在 2385" in out["confirm"]
    top = sr.level_origins_for(primary="BOX_RANGE", confirm_px=110, defense_px=90, upper_px=110, lower_px=90)
    assert "箱頂" in top["confirm"] and top["defense"] == "箱底下緣支撐"


def test_parabolic_confirm_copy_is_consistent():
    guide = sr.pattern_guide_for("PARABOLIC_RUN")
    out = sr.level_origins_for(primary="PARABOLIC_RUN", confirm_px=127, defense_px=108.5, direction="bull")
    for text in (guide["breakout_meaning"], out["confirm"]):
        assert "不追高" in text and "回測觀察線" in text and "不提供" not in text
    payload = _rich_payload()
    payload["verdict"]["primary_code"] = "PARABOLIC_RUN"
    text = api._discipline(payload, 112.0)["text"]
    assert "不追高" in text and "才執行" not in text


def test_defense_origin_tells_real_source():
    df = _frame([100.0 + i * 0.5 for i in range(60)])
    ma20 = sr._tick(float(df["close"].tail(20).mean()))
    src = sr.defense_source_for(ma20, df=df, direction="bull")
    assert src["kind"] == "ma"
    assert "20 日均線" in sr.level_origins_for(defense_px=ma20, defense_source=src)["defense"]
    src = sr.defense_source_for(99.3, df=df, direction="bull", ratios={"0.618": 99.3})
    assert "0.618" in sr.level_origins_for(defense_px=99.3, defense_source=src)["defense"]
    src = sr.defense_source_for(100.0, df=df, direction="bull", level_note="defense_far_no_near_structure",
                                pivots=[{"date": df["date"][2], "price": 100.0}])
    text = sr.level_origins_for(defense_px=100.0, defense_source=src)["defense"]
    assert "附近沒有更近的轉折點" in text and "較遠" in text and "近端結構" not in text
    src = sr.defense_source_for(77.7, df=df, direction="bull", contract={"anchor_source": "range_fallback"})
    assert "區間參考" in sr.level_origins_for(defense_px=77.7, defense_source=src)["defense"]


def test_diff_note_only_from_drawn_neck():
    note = sr.level_diff_note_for(70.1, 71.3)
    assert "70.10" in note and "71.30" in note
    assert sr.level_diff_note_for(None, 623.0) is None
    assert sr.level_diff_note_for(71.3, 71.3) is None
    gap = SimpleNamespace(chart_pattern=_pat("GAP_BREAKAWAY", 777.0, side="bull"))
    assert cp2._bound_pattern(gap, _frame([700.0] * 50), "DISPOSITION_RANGE", None, disposition=True, lots=None) is None
    assert 'getattr(pattern_obj, "neck", None)' not in inspect.getsource(cp2.build_chart_payload_v2)


def test_wave_guide_plain_language():
    bars = _bars([100.0 + i for i in range(30)])
    cases = [
        dict(label="(7)", mode="FALLBACK_FIB_BOX", primary="DISPOSITION_RANGE"),
        dict(label="破底翻觀察", mode="DIAGONAL", primary="BROKEN_BOTTOM", direction="bull"),
        dict(label="B", mode="BOTTOM_ABC_BOUNCE", pivots=[{"date": bars[-5]["trade_date"], "price": 120.0}]),
        dict(label="X", mode="SOMETHING", primary="TREND_DRIFT", pattern_name="趨勢緩行"),
    ]
    for case in cases:
        text = _text(sr.wave_guide_for(bars=bars, **case))
        assert text and not any(w in text for w in JARGON), text
        assert "(7)" not in text and "破底翻觀察" not in text


def test_wave_guide_follows_actual_price_after_wave4():
    bars = _bars([500.0] * 20 + [600.0, 700.0, 770.0, 850.0], flags=["locked_up"])
    pivots = [{"date": bars[-8]["trade_date"], "price": 730.0}, {"date": bars[-4]["trade_date"], "price": 600.0}]
    g = sr.wave_guide_for(label="(4)測底", mode="IMPULSE_BULL", direction="bull", pivots=pivots, bars=bars)
    assert "測底" not in _text(g) and "漲停" in g["why_now"] and "已站上前高 730" in g["why_now"]
    calm = _bars([650.0] * 20 + [605.0, 610.0, 612.0, 615.0])
    g = sr.wave_guide_for(label="(4)測底", mode="IMPULSE_BULL", direction="bull", pivots=pivots, bars=calm)
    assert "整理" in g["why_now"] and "測底" not in _text(g)


# ---------------------------------------------------------------- #16 選股防守
def test_rotation_levels_follow_chart_payload_after_split(tmp_path, monkeypatch):
    db = tmp_path / "rot.db"
    _seed(db)
    split = _sessions(40)[-4]
    con = sqlite3.connect(db)
    before = con.execute("SELECT close FROM daily_quotes WHERE stock_id='8808' AND date<? ORDER BY date DESC", (split,)).fetchone()[0]
    con.execute("UPDATE daily_quotes SET open=open*4, high=high*4, low=low*4, close=close*4 WHERE stock_id='8808' AND date<?", (split,))
    con.execute("CREATE TABLE ex_rights (stock_id TEXT, ex_date TEXT, kind TEXT, close_before REAL, ref_price REAL, factor REAL, source TEXT)")
    con.execute("INSERT INTO ex_rights VALUES ('8808', ?, '分割', ?, ?, 0.25, 'test')", (split, before * 4, before))
    con.commit()
    con.close()
    calls = []

    def fake(sid, as_of, db_path=None):
        calls.append(sid)
        return {"levels": {"defense_px": 95.5, "invalidation_px": 94.0, "confirm_px": 105.0},
                "verdict": {"primary_code": "IMPULSE_BULL", "direction": "bull"}}

    monkeypatch.setattr("chart_payload_v2.build_chart_payload_v2", fake)
    rows = ss.scan_rotation_unfired_candidates(str(db), as_of=ROT_DAY)
    hit = next(r for r in rows if r["symbol"] == "8808")
    assert 0 < hit["bias_ma20_pct"] < 5
    assert hit["defense_px"] == 95.5 and "防守參考95.50" in hit["summary"]
    assert sorted(calls) == sorted(r["symbol"] for r in rows) and len(calls) <= 3

    def boom(*_a, **_k):
        raise RuntimeError("x")

    monkeypatch.setattr("chart_payload_v2.build_chart_payload_v2", boom)
    for r in ss.scan_rotation_unfired_candidates(str(db), as_of=ROT_DAY):
        assert r["defense_px"] is None and "防守參考暫無" in r["summary"]


def test_stale_precomputed_scanner_is_resynced(tmp_path, monkeypatch):
    path = _empty_db(tmp_path, "scan.db")
    api._WATCH_SYNC.clear()
    api.PAYLOAD_CACHE.clear()
    payload = {"levels": {"defense_px": 108.5}, "verdict": {"direction": "bull"}}
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_build_payload", lambda *_a, **_k: payload)
    monkeypatch.setattr(ss, "scan_rotation_unfired_candidates", lambda *_a, **_k: [{"symbol": "A201", "defense_px": 108.5}])
    jobs = []
    monkeypatch.setattr(api.threading, "Thread", lambda target, args, **_k: SimpleNamespace(start=lambda: jobs.append((target, args))))
    old = {"status": "ready", "as_of_date": DAY, "rotation_unfired_meta": {"gate": "pit_verified", "verified_days": 488},
           "rotation_unfired": [{"symbol": "A201", "defense_px": 483.0}],
           "disposition_watchlist": [{"symbol": "A202", "defense_px": 300.0}]}
    first = api._with_chart_levels(path, dict(old))
    assert first["rotation_unfired"] == [] and first["disposition_watchlist"][0]["defense_px"] is None
    target, args = jobs.pop()
    target(*args)
    second = api._with_chart_levels(path, dict(old))
    assert second["rotation_unfired"][0]["defense_px"] == 108.5
    assert second["disposition_watchlist"][0]["defense_px"] == 108.5
    assert second["rotation_unfired_meta"]["levels_source"] == ss.LEVELS_SOURCE and not jobs
    assert old["disposition_watchlist"][0]["defense_px"] == 300.0
    api._WATCH_SYNC.clear()


# ---------------------------------------------------------------- P1-G 15 分量
def test_15m_gap_is_explained_not_filled():
    day = "20261231"
    bars = [{"t": f"{day}1300", "o": 10, "h": 11, "l": 9, "c": 10, "v": 600.0},
            {"t": f"{day}1315", "o": 10, "h": 11, "l": 9, "c": 10, "v": 80.0},
            {"t": f"{day}1330", "o": 10, "h": 10, "l": 10, "c": 10, "v": 0.0}]
    out, note = cp2.align_15m_session_tail(bars, market="twse")
    assert note["dropped_zero_tail"] == 1 and sum(b["v"] for b in out) == 680.0
    bars[-1]["v"] = 200.0
    out, note = cp2.align_15m_session_tail(bars, market="twse")
    assert note["dropped_zero_tail"] == 0 and sum(b["v"] for b in out) == 880.0
    gap = cp2.vol_gap_15m([600.0, 80.0], 1000.0, auction_missing=True)
    assert gap["vol_15m_sum"] == 680.0 and gap["vol_15m_ratio"] == 0.68
    assert "68.0%" in gap["vol_15m_gap_note"] and "不補" in gap["vol_15m_gap_note"]
    assert cp2.vol_gap_15m([990.0], 1000.0)["vol_15m_gap_note"] is None
    honesty = {"daily_vol_raw": 1000.0}
    meta = {"market": "twse", "latest_daily_date": day}
    api._refresh_vol_coverage({"bars_daily": []}, meta, honesty, [], [], [{"trade_date": day, "volume": 100.0}] * 6)
    assert honesty["vol_15m_ratio"] == 0.6


# ---------------------------------------------------------------- 真庫唯讀
def _build(sid):
    p = cp2.build_chart_payload_v2(sid, AS_OF, db_path=api._ReadOnlyDB(str(PROD_DB)))
    keep = {k: p.get(k) for k in ("meta", "verdict", "levels", "bars_daily", "fib", "pattern_bound", "overlay_segments",
                                  "wave_guide", "level_origins", "level_diff_note", "pattern_guide", "daily_wave_pivots")}
    keep["vol15"] = [b.get("volume") or 0.0 for b in p.get("bars_15m") or [] if b.get("trade_date") == p["meta"].get("latest_daily_date")]
    return sid, keep


@pytest.fixture(scope="module")
def live():
    from conftest import require_production_db

    require_production_db()
    before = _sha256(PROD_DB)
    syms = sorted(set(FIB_SYMS) | set(READ_SYMS))
    with ProcessPoolExecutor(max_workers=4) as pool:
        got = dict(pool.map(_build, syms))
    yield got
    assert _sha256(PROD_DB) == before


def _live(live, sid):
    p = live[sid]
    if len(p.get("bars_daily") or []) < 20:
        pytest.skip(f"{sid} 在這份庫沒有足夠日 K")
    return p


@pytest.mark.production_db
@pytest.mark.parametrize("sid", FIB_SYMS)
def test_live_fib_and_bound(live, sid):
    p = _live(live, sid)
    assert p["fib"]
    _check_fib(p["fib"], p["bars_daily"])
    _check_bound(p["pattern_bound"], p["overlay_segments"])


@pytest.mark.production_db
@pytest.mark.parametrize("sid", READ_SYMS)
def test_live_readout_consistent(live, sid):
    p = _live(live, sid)
    _check_bound(p["pattern_bound"], p["overlay_segments"])
    code, lv, origins = p["verdict"]["primary_code"], p["levels"], p["level_origins"] or {}
    bound = p["pattern_bound"] or {}
    neck, defense, confirm = bound.get("neck_px"), lv.get("defense_px"), lv.get("confirm_px")
    assert p["level_diff_note"] == sr.level_diff_note_for(neck, defense)
    if neck is None:
        assert p["level_diff_note"] is None
    assert "近端結構低／高點" not in origins.get("defense", "")
    text = _text(p["wave_guide"])
    assert text and not any(w in text for w in JARGON), text
    if code.startswith("BOX") and confirm and bound.get("upper_px") and bound["lower_px"] < confirm < bound["upper_px"]:
        assert "箱體上緣壓力" not in origins["confirm"] and "箱頂壓力在" in origins["confirm"]
    if code == "PARABOLIC_RUN" and confirm:
        assert "不追高" in origins["confirm"] and "不提供" not in _text(p["pattern_guide"])
    closes = [b["ohlc_adj"]["c"] for b in p["bars_daily"]]
    pivots = p["daily_wave_pivots"] or []
    if (code != "LIQUIDITY_FROZEN" and p["verdict"].get("underlying_wave_mode") == "IMPULSE_BULL"
            and len(pivots) >= 2 and str(pivots[-1].get("raw_label", "")).startswith("(4)")
            and p["wave_guide"]["title"].startswith("多頭") and closes[-1] > pivots[-2]["price"]):
        assert "已站上前高" in p["wave_guide"]["why_now"]


@pytest.mark.production_db
def test_live_sector_lookup():
    from conftest import require_production_db

    require_production_db()
    before = _sha256(PROD_DB)
    con = sqlite3.connect(PROD_DB.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT stock_id, chain FROM stock_fine_industry WHERE stock_id IN ('3596','3711') AND IFNULL(chain,'')!=''").fetchall()
    finally:
        con.close()
    if not rows:
        pytest.skip("這份庫沒有產業鏈對照")
    for sid, chain in rows:
        assert api.lookup_sector_canonical(str(PROD_DB), sid) == chain.strip()
    assert _sha256(PROD_DB) == before


@pytest.mark.production_db
def test_live_rotation_defense_matches_chart(live):
    rows = ss.scan_rotation_unfired_candidates(api._ReadOnlyDB(str(PROD_DB)), as_of=AS_OF)
    if not rows:
        pytest.skip("這份庫當日沒有輪動名單")
    for r in rows:
        p = live.get(r["symbol"]) or _build(r["symbol"])[1]
        assert r["defense_px"] == p["levels"].get("defense_px")
        assert r["bias_ma20_pct"] > -40


@pytest.mark.production_db
def test_live_15m_volume_matches_source(live):
    p = _live(live, "2330")
    info = p["meta"]["intraday_availability"]
    if not p["vol15"] or not info.get("daily_vol_raw"):
        pytest.skip("這份庫沒有當日 15 分 K")
    assert info["vol_15m_sum"] == pytest.approx(sum(p["vol15"]), abs=0.01)
    con = sqlite3.connect(PROD_DB.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        raw = con.execute("SELECT SUM(v) FROM minute_bars WHERE stock_id='2330' AND interval='15' AND ts LIKE ?",
                          (p["meta"]["latest_daily_date"] + "%",)).fetchone()[0]
    finally:
        con.close()
    if raw and info.get("source_15m") == "native_15m":
        assert info["vol_15m_sum"] == pytest.approx(raw, rel=0.001)
    if info["vol_15m_ratio"] < 0.95:
        assert "不補" in info["vol_15m_gap_note"]


# ---------------------------------------------------------------- 紀律
def _git(*args):
    try:
        out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def test_discipline_and_anti_patch():
    before = _sha256(PROD_DB)
    blob = "\n".join((ROOT / n).read_text(encoding="utf-8") for n in sorted(PROD))
    for word in PATCHES:
        assert word not in blob, word
    new_src = "\n".join(inspect.getsource(f) for f in (
        cp2.build_pattern_bound, cp2.pattern_bound_segments, cp2._bound_pattern, cp2.fib_from_bars, cp2.vol_gap_15m,
        sr.wave_guide_for, sr._impulse_guide, sr.defense_source_for, sr.level_origins_for, sr._confirm_origin,
        api.lookup_sector_canonical, api._with_chart_levels, ss.apply_chart_levels, ss._sync_chart_levels))
    assert not re.findall(r"""["'][0-9]{4}["']""", new_src)
    assert not re.search(r"\b(sid|symbol|stock_id)\s*(==|in)\s*[\"'({]", new_src)
    # 已移除的舊寫法不得回來。
    for gone in ('roles = roles or ["頸線"]', "引擎把現段標成", "目前標成", "來自近端結構低／高點", "不提供追高突破價"):
        assert gone not in blob, gone
    assert not re.search(r"""["'][0-9a-f]{64}["']""", (ROOT / SELF).read_text(encoding="utf-8"))
    assert _sha256(PROD_DB) == before

    # 淺克隆沒有 origin/main 或共同祖先時略過；只在新增本檔的這一棒檢查範圍。
    if _git("rev-parse", "--verify", "--quiet", "origin/main") is None:
        return
    committed = _git("diff", "--name-only", "origin/main...HEAD")
    if committed is None:
        return
    added = set((_git("diff", "--name-only", "--diff-filter=A", "origin/main") or "").splitlines())
    added |= set((_git("ls-files", "--others", "--exclude-standard", "tests") or "").splitlines())
    if SELF not in added:
        return
    # 其他測試執行時會改寫 docs/expert_notes，未提交的這類變動不算；已提交的一律檢查。
    dirty = {n for n in (_git("-c", "core.quotepath=off", "diff", "--name-only", "HEAD") or "").splitlines()
             if not n.startswith("docs/expert_notes/")}
    names = set(committed.splitlines()) | dirty
    prod = {n for n in names if not n.startswith("tests/")}
    assert prod <= PROD, prod
    assert not any(n.startswith("static/") for n in prod) and not prod & LEAVE_ZERO
    diff = _git("diff", "-U0", "origin/main", "--", *sorted(PROD)) or ""
    plus = "\n".join(ln for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
    for word in PATCHES:
        assert word not in plus, word
