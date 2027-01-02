# -*- coding: utf-8 -*-
"""PR 6D-6H1：風報比分母、輪動急漲閘門、方向敘述、還原價口徑、籌碼冷載入與說明文字。全離線、正式庫唯讀。"""
from __future__ import annotations

import hashlib
import inspect
import json
import re
import sqlite3
import subprocess
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import chart_payload_v2 as cp2
import intraday_coverage as ic
import setup_scanner as ss
import stock_risk_brief as srb
import structure_readout as sr
import terminal_v2_api as api
from test_phase4a_terminal_v2 import _bar, _payload
from test_pr_2b_mtf_15m import DAYS, _wave_bars
from test_pr_6c4_rotation_tab_a_and_fixes import DAY as ROT_DAY, _seed, _sessions
from test_pr_6d2b0_risk_chips_15m import _bars_payload
from test_pr_6d_6c2_v2_cache_rev_and_sparkline_bridge import AFTER, DAY, _empty_db, _rich_payload, _wire

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
SELF = "tests/test_pr_6d_6h1_v2_backend_gate2_fixes.py"
PROD_DB = ROOT / "data" / "wayne_market.db"
PROD = {"setup_scanner.py", "stock_risk_brief.py", "terminal_v2_api.py", "chart_payload_v2.py"}
LEAVE_ZERO = {"decision_card_signals.py", "leave_zero_layers.py", "winrate_buypoint.py"}
PATCHES = ("if symbol ==", 'mode="floor"', "invalidation_separated_by_tick")
EX_SCHEMA = ("CREATE TABLE ex_rights (stock_id TEXT, ex_date TEXT, kind TEXT, close_before REAL, "
             "ref_price REAL, factor REAL, source TEXT)")


def _sha256(path: Path):
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _days(n: int, end: str = "20261231") -> list:
    d, out = datetime.strptime(end, "%Y%m%d"), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return out[::-1]


def _why(payload) -> str:
    return "".join(i["text"] for i in api.build_presentation_model(payload)["why_chain"]["items"])


def _clear_caches():
    for cache in (api._LEVELS, api.PAYLOAD_CACHE, api.SCANNER_CACHE, api._WATCH_SYNC):
        cache.clear()
    api._CHIP_JOBS.clear()


# ---------------------------------------------------------------- P1-1
def test_p1_1_scanner_rr_uses_same_denominator_as_chart():
    row = ss._stamp_row_levels({"entry_ref_px": 124.5, "defense_px": 119.5, "invalidation_px": 108.0,
                                "target_px": 137.0, "direction": "bull"})
    assert row["rr1"] == 0.76 and row["rr_warning"] is True
    assert row["rr1"] == round(sr._rr(124.5, 137.0, 108.0, bull=True), 2)
    assert row["rr1"] == round(api._target_rr(124.5, 137.0, 108.0, False, False), 2)
    bear = ss._stamp_row_levels({"entry_ref_px": 100.0, "defense_px": 105.0, "invalidation_px": 110.0,
                                 "target_px": 80.0, "direction": "bear"})
    assert bear["rr1"] == 2.0 == round(sr._rr(100.0, 80.0, 110.0, bull=False), 2)
    synced = ss.apply_chart_levels({"entry_ref_px": 124.5}, {
        "levels": {"defense_px": 119.5, "invalidation_px": 108.0, "confirm_px": 131.0,
                   "targets": [{"target_px": 137.0, "status": "open"}]},
        "verdict": {"direction": "bull"}})
    assert synced["rr1"] == 0.76
    assert len(ss.PUBLIC_FIELDS) == len(set(ss.PUBLIC_FIELDS)) == 35
    assert {"rr1", "rr_warning", "invalidation_px", "defense_px"} <= set(ss.PUBLIC_FIELDS)


def test_p1_1_stale_scanner_file_is_restamped_and_rotation_rebuilt(tmp_path, monkeypatch):
    path = _empty_db(tmp_path, "stale.db")
    _clear_caches()
    jobs = []
    monkeypatch.setattr(api, "_busy_gate", lambda *_a, **_k: False)
    monkeypatch.setattr(ss, "scan_rotation_unfired_candidates", lambda *_a, **_k: [{"symbol": "A302"}])
    monkeypatch.setattr(api.threading, "Thread", lambda target, args, **_k: SimpleNamespace(start=lambda: jobs.append((target, args))))
    old_row = {"symbol": "A301", "entry_ref_px": 124.5, "defense_px": 119.5, "invalidation_px": 108.0,
               "target_px": 137.0, "rr1": 2.5, "rr_warning": False, "direction": "bull"}
    old = {"status": "ready", "as_of_date": DAY, "tabs": {"WAVE_2_TO_3": [old_row]},
           "rotation_unfired_meta": {"verified_days": 488, "levels_source": ss.LEVELS_SOURCE},
           "rotation_unfired": [{"symbol": "A399"}]}
    first = api._with_chart_levels(path, dict(old))
    assert first["tabs"]["WAVE_2_TO_3"][0]["rr1"] == 0.76 and old_row["rr1"] == 2.5
    assert first["rotation_unfired"] == [] and first["rotation_unfired_meta"]["pending"] is True
    target, args = jobs.pop()
    target(*args)
    second = api._with_chart_levels(path, dict(old))
    assert second["rotation_unfired"] == [{"symbol": "A302"}]
    assert second["rotation_unfired_meta"]["gate_rev"] == ss.ROTATION_GATE_REV
    fresh = api._with_chart_levels(path, {**old, "rotation_unfired_meta": dict(ss.ROTATION_UNFIRED_META)})
    assert fresh["rotation_unfired"] == [{"symbol": "A399"}] and not jobs
    _clear_caches()


# ---------------------------------------------------------------- P1-5
def _rot_bars(closes):
    return [(d, c, c * 1.005, c * 0.995, c, 1000.0, 0.0) for d, c in zip(_days(len(closes)), closes)]


def test_p1_5_runup_gate():
    flat = [100.0] * 20
    assert not ss.rotation_runup_fired(_rot_bars(flat + [101.0, 102.0, 103.0]))
    assert ss.rotation_runup_fired(_rot_bars(flat + [108.0, 110.0]))
    assert ss.rotation_runup_fired(_rot_bars(flat + [104.0, 108.0, 111.0]))
    assert ss.rotation_runup_fired(_rot_bars(flat + [104.0, 108.0, 111.0, 114.0, 116.0]))
    low_rebound = _rot_bars(flat + [110.0, 112.0, 112.0])
    low_rebound[-3] = (*low_rebound[-3][:3], 95.0, *low_rebound[-3][4:])
    assert ss.rotation_runup_fired(low_rebound)


def test_p1_5_rotation_drops_runup_on_adjusted_prices(tmp_path, monkeypatch):
    db = tmp_path / "rot.db"
    _seed(db)
    codes = {}
    monkeypatch.setattr("chart_payload_v2.build_chart_payload_v2", lambda sid, *_a, **_k: {
        "levels": {"defense_px": 95.0, "invalidation_px": 94.0, "confirm_px": 110.0},
        "verdict": {"primary_code": codes.get(sid, "IMPULSE_BULL"), "direction": "bull"}})
    pick = lambda: {r["symbol"] for r in ss.scan_rotation_unfired_candidates(str(db), as_of=ROT_DAY)}  # noqa: E731
    assert "8808" in pick()
    codes["8808"] = "PARABOLIC_RUN"
    assert "8808" not in pick()
    codes.clear()

    # 分割前的原始價是四倍，只看原始價會把兩日急漲看成大跌。
    days = _sessions(40)
    con = sqlite3.connect(db)
    base = con.execute("SELECT close FROM daily_quotes WHERE stock_id='8808' AND date=?", (days[-3],)).fetchone()[0]
    con.execute("UPDATE daily_quotes SET open=open*4, high=high*4, low=low*4, close=close*4 WHERE stock_id='8808' AND date<?", (days[-2],))
    for d, mult in ((days[-2], 1.09), (days[-1], 1.10)):
        px = base * mult
        con.execute("UPDATE daily_quotes SET open=?, high=?, low=?, close=? WHERE stock_id='8808' AND date=?",
                    (px * 0.99, px * 1.005, px * 0.985, px, d))
    con.execute(EX_SCHEMA)
    con.execute("INSERT INTO ex_rights VALUES ('8808', ?, '分割', ?, ?, 0.25, 'test')", (days[-2], base * 4, base))
    con.commit()
    con.close()
    assert "8808" not in pick()
    monkeypatch.setattr(ss, "rotation_runup_fired", lambda _bars: False)
    assert "8808" in pick()


def test_p1_5_rotation_rejects_bear_and_inverted_guard():
    ok = {"entry_ref_px": 100.0, "defense_px": 95.0, "invalidation_px": 92.0,
          "primary_code": "IMPULSE_BULL", "direction": "bull"}
    assert ss.rotation_long_ok(ok)
    assert ss.rotation_long_ok({**ok, "primary_code": "COILING_SQUEEZE_WAIT", "direction": None})
    assert ss.rotation_long_ok({"entry_ref_px": 100.0, "defense_px": None})
    for bad in ({"direction": "bear"}, {"primary_code": "WEDGE_RISING", "direction": None},
                {"primary_code": "IMPULSE_BEAR", "direction": None}, {"primary_code": "DOUBLE_TOP", "direction": "both"},
                {"primary_code": "APPROACHING_UP_BREAKDOWN", "direction": None},
                {"defense_px": 100.0}, {"defense_px": 104.0}, {"defense_px": None, "invalidation_px": 110.0}):
        assert not ss.rotation_long_ok({**ok, **bad}), bad
    assert not ss.rotation_long_ok(ok, {"levels": {"short_defense_px": 101.0}})
    assert ss.rotation_long_ok(ok, {"levels": {"short_defense_px": 97.0}})


def test_p1_5_rotation_scan_drops_bear_rows(tmp_path, monkeypatch):
    db = tmp_path / "rot.db"
    _seed(db)
    bull = {"levels": {"defense_px": 95.0, "invalidation_px": 94.0, "confirm_px": 110.0},
            "verdict": {"primary_code": "IMPULSE_BULL", "direction": "bull"}}
    bear = {"levels": {"defense_px": 108.0, "invalidation_px": 110.0, "confirm_px": 100.0},
            "verdict": {"primary_code": "WEDGE_RISING", "direction": "bear"}}
    charts = {}
    monkeypatch.setattr("chart_payload_v2.build_chart_payload_v2", lambda sid, *_a, **_k: charts.get(sid, bull))
    pick = lambda: [r["symbol"] for r in ss.scan_rotation_unfired_candidates(str(db), as_of=ROT_DAY)]  # noqa: E731
    everyone = pick()
    assert len(everyone) >= 2
    charts[everyone[0]] = bear
    assert pick() == everyone[1:]
    charts.update({sid: bear for sid in everyone})
    assert pick() == []


# ---------------------------------------------------------------- P1-2 / P1-16 / P2-24
def _brief(payload, **kw):
    return srb.build_stock_risk_brief(payload=payload, **kw)


@pytest.mark.parametrize("code,flag", [("DISPOSITION_RANGE", {"disposed": True}), ("LIQUIDITY_FROZEN", {"frozen": True})])
def test_p1_2_guard_text_follows_actual_side(code, flag):
    up = [80 + i * 0.5 for i in range(59)] + [120.0]
    text = " ".join(_brief(_bars_payload(up, primary=code, direction=None, short=71.3, defense=71.3, **flag))["must_see"])
    assert "71.3" in text and "之上" in text and "受壓" not in text
    below = " ".join(_brief(_bars_payload(up, primary=code, direction=None, short=130.0, defense=130.0, **flag))["must_see"])
    assert "低於短線防守價130" in below


def test_p1_2_bear_guard_only_when_price_below():
    down = [120 - i * 0.4 for i in range(60)]
    held = " ".join(_brief(_bars_payload(down, primary="IMPULSE_BEAR", direction="bear", short=110.0))["must_see"])
    assert "反彈受壓於空方防守價110" in held
    broken = " ".join(_brief(_bars_payload(down, primary="IMPULSE_BEAR", direction="bear", short=90.0))["must_see"])
    assert "已站上空方防守價90" in broken and "受壓" not in broken


def _mild():
    return [90 + i * 0.2 for i in range(59)] + [100.0]


def test_p1_16_index_volume_unit():
    def lots_text(scale, **meta):
        p = _bars_payload(_mild(), [2_000_000.0 * scale] * 59 + [800_000.0 * scale])
        p["meta"].update(meta)
        return next(m for m in _brief(p)["must_see"] if "量縮對照" in m)

    shares = lots_text(1000, market="index", is_index=True)
    assert shares == lots_text(1, market="index", is_index=True)
    assert shares.endswith("萬張") and float(re.search(r"([0-9.]+)萬張", shares).group(1)) < 200
    stock = next(m for m in _brief(_bars_payload(_mild(), [2000.0] * 59 + [800.0]))["must_see"] if "量縮對照" in m)
    assert re.fullmatch(r"量縮對照約[0-9]+張", stock)


@pytest.mark.parametrize("ctx", [
    {"flow_state": "neutral", "flow_state_zh": "一般／降溫"},
    {"flow_state_zh": "降溫"},
    {"flow_state": "neutral", "flow_state_zh": "一般／降溫", "chain_rotation_zh": "鏈內換手"},
    {"flow_state_zh": "資金狀態計算中"},
])
def test_p2_24_cooling_is_not_an_advantage(ctx):
    adv = " ".join(_brief(_bars_payload(_mild()), industry_context=ctx)["advantages"])
    assert "產業鏈" not in adv and "降溫" not in adv and "換手" not in adv
    good = _brief(_bars_payload(_mild()), industry_context={"flow_state": "ignite", "flow_state_zh": "啟動擴散"})
    assert "產業鏈啟動擴散" in good["advantages"]


# ---------------------------------------------------------------- P1-3 / K5
def _t(px, side="bull", **kw):
    return {"target_px": px, "linear_target": px, "status": "open", "direction": side, "ratio": 1.0,
            "method_family": "swing_equal", "anchor_px": 99.1, "wave_start_px": 99.1, "wave_end_px": 108.5, **kw}


def test_p1_3_below_confirm_is_not_called_crossed():
    p = _payload(verdict={"match_status": "confirmed"}, levels={"confirm_px": 108.5})
    text = _why(p)
    assert "等收盤站上 108.5" in text and "已站上" not in text
    p["levels"]["confirm_px"] = 104.0
    assert "已站上 104" in _why(p)
    bear = _payload(verdict={"match_status": "confirmed", "direction": "bear"},
                    levels={"confirm_px": 100.0, "defense_px": 110.0, "invalidation_px": 112.0, "targets": []})
    assert "已跌破" not in _why(bear) and api._bear_hold(bear, 105.0) is None


def test_k5_target_must_pass_confirm():
    kw = dict(close=103.0, confirm_px=108.5, invalidation=99.1, market="TWSE")
    leg = {"leg_start": 99.1, "leg_end": 108.5}
    out = cp2.targets_beyond_confirm({"targets": [_t(108.5), _t(111.0), _t(114.5)], "leg": leg}, **kw)
    assert [t["target_px"] for t in out["targets"]] == [111.0, 114.5]
    assert [m["price"] for m in out["markers"]] == [111.0, 114.5]
    refilled = cp2.targets_beyond_confirm({"targets": [_t(108.5)], "leg": leg}, **kw)["targets"]
    assert len(refilled) == 2 and all(t["target_px"] > 108.5 and t["anchor_px"] == 108.5 for t in refilled)
    bear = cp2.targets_beyond_confirm(
        {"targets": [_t(100.0, "bear"), _t(95.0, "bear"), _t(90.0, "bear")], "leg": leg},
        close=105.0, confirm_px=100.0, invalidation=110.0, market="TWSE")["targets"]
    assert [t["target_px"] for t in bear] == [95.0, 90.0]
    assert "targets_beyond_confirm(" in inspect.getsource(cp2.build_chart_payload_v2)


# ---------------------------------------------------------------- P1-4
def _split_db(tmp_path):
    path = str(tmp_path / "split.db")
    days = _days(80)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, open REAL, high REAL, low REAL, close REAL, "
                "volume REAL, foreign_net REAL, trust_net REAL, dealer_net REAL, market TEXT)")
    con.execute(EX_SCHEMA)
    for i, d in enumerate(days):
        adj = 100.0 + i * 0.5
        raw = adj * (4 if i < 75 else 1)
        con.execute("INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (d, "A401", raw, raw * 1.01, raw * 0.99, raw, 1000, 0, 0, 0, "TW"))
        con.execute("INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (d, "A402", 50, 51, 49, 50, 1000, 0, 0, 0, "TW"))
    con.execute("INSERT INTO ex_rights VALUES ('A401', ?, '分割', 548, 137, 0.25, 'test')", (days[75],))
    con.commit()
    con.close()
    return path, days


def test_p1_4_history_ma60_and_spark_share_adjusted_basis(tmp_path):
    path, days = _split_db(tmp_path)
    before = _sha256(Path(path))
    api._HISTORY.clear()
    hi, lo = api._history(path, "A401", "TWSE", days[-1])
    assert hi == pytest.approx(139.5 * 1.01, rel=1e-3) and lo == pytest.approx(99.0, rel=1e-3)
    assert tuple(api._history(path, "A402", "TWSE", days[-1])) == (51, 49)
    snap = api._watch_chip_snapshot(path, ["A401", "A402"])
    assert snap["A401"]["below_ma60"] is False and snap["A401"]["last_close"] == 139.5
    con = sqlite3.connect(path)
    sparks = api._batch_spark_20d(con, ["A401", "A402"], days[-1])
    con.close()
    assert sparks["A401"] == sorted(sparks["A401"]) and sparks["A401"][0] == pytest.approx(130.0, abs=0.1)
    assert sparks["A402"] == [50.0] * 20
    assert _sha256(Path(path)) == before
    assert "adjusted = bool(ex_rows.get(sid))" in inspect.getsource(ss.scan_setup_candidates)


def _split_minutes(scale):
    """前 6 天原始價約 400、還原價約 100；scale 是分 K 來源相對原始價的比例。"""
    days = _days(10)
    bars = _wave_bars(days, ic.LISTED_30, 0.08, period=2.0)
    daily = []
    for i, d in enumerate(days):
        rows = [b for b in bars if b["t"].startswith(d)]
        adj = rows[-1]["c"]
        ratio = 4.0 if i < 6 else 1.0
        daily.append(_bar(d, adj * ratio, max(b["h"] for b in rows) * ratio, min(b["l"] for b in rows) * ratio,
                          adj * ratio, adj_ratio=1 / ratio))
        for b in rows:
            k = ratio * scale if i < 6 else 1.0
            for f in "ohlc":
                b[f] *= k
    return bars, daily


def _canvas_adj_ratio(bar):
    raw, adj = bar["ohlc_raw"]["c"], bar["ohlc_adj"]["c"]
    return adj / raw if raw > 0 and adj > 0 else 1


def _assert_canvas_aligned(payload, ex_day):
    """照現行 canvas.js 的畫法：分 K 圖直接畫、日 K 圖乘一次當日還原比例。"""
    daily = {b["trade_date"]: b for b in payload["bars_daily"]}
    subs = [s for s in payload["overlay_segments"] if s["layer"] == "subwave_60m_30m"]
    assert subs
    seen = set()
    for s in subs:
        assert s["price_basis"] == "raw"
        minutes = {b["timestamp"]: b for b in payload[f"bars_{s['source_tf']}"]}
        for pt in (s["start_point"], s["end_point"]):
            side = "h" if pt["kind"] == "TOP" else "l"
            bar = minutes[pt["time"]]
            assert pt["price_basis"] == "raw"
            assert pt["price"] == bar["ohlc_raw"][side]
            on_daily = pt["price"] * _canvas_adj_ratio(daily[pt["trade_date"]])
            assert on_daily == pytest.approx(bar["ohlc_adj"][side], rel=1e-5)
            day = daily[pt["trade_date"]]["ohlc_adj"]
            assert day["l"] * 0.999 <= on_daily <= day["h"] * 1.001
            seen.add(pt["trade_date"] < ex_day)
    assert seen == {True, False}
    return subs


@pytest.mark.parametrize("scale", [1.0, 0.28])
def test_p1_4_subwaves_use_adjusted_prices(scale):
    bars, daily = _split_minutes(scale)
    pairs = {b["trade_date"]: (b["ohlc_raw"]["c"], b["ohlc_adj"]["c"]) for b in daily}
    top = max(b["ohlc_adj"]["h"] for b in daily) + 0.01
    fixed = cp2.adjust_minutes(bars, cp2.minute_adj_factors(bars, pairs))
    segs = cp2._subwave_segments(fixed, source_tf="30m")
    assert segs and all(s["end_point"]["price"] <= top for s in segs)
    frame = pd.DataFrame([{"date": d, "raw_close": r, "close": a} for d, (r, a) in pairs.items()])
    built = cp2._minute_payload(bars, frame)
    assert max(b["ohlc_adj"]["h"] for b in built) <= top
    # 不論來源用哪套比例，分 K 的原始價都回到官方原始價。
    assert built[8]["ohlc_raw"]["c"] == pytest.approx(daily[0]["ohlc_raw"]["c"], rel=1e-5)

    p = _payload(bars_daily=daily, bars_60m=[], bars_30m=[])
    p["bars_30m"] = api._payload_minutes(bars, p)
    out = api._refresh_after_minute_hydrate(p)
    subs = _assert_canvas_aligned(out, daily[6]["trade_date"])
    assert out["meta"]["subwave_segments"] == subs
    # 轉折仍在還原價上找，分割缺口不會多生一段。
    assert [s["end_point"]["time"] for s in subs] == [s["end_point"]["time"] for s in segs]


def test_p1_4_builder_feeds_adjusted_minutes():
    src = inspect.getsource(cp2.build_chart_payload_v2)
    assert '_subwave_segments(sub60, source_tf="60m", drawn=raw60)' in src
    assert "_subwave_segments(bars60" not in src and "_subwave_segments(bars30" not in src
    assert 'basis="adj"' not in src and 'basis="adj"' not in inspect.getsource(api._refresh_after_minute_hydrate)


@pytest.mark.parametrize("factor,scale", [(0.9967, 1.0), (0.225, 1.0), (0.225, 0.25)])
def test_p1_4_builder_subwaves_match_canvas(tmp_path, monkeypatch, factor, scale):
    path = str(tmp_path / "cross.db")
    days = _days(120)
    ex_day = days[-1]
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, open REAL, high REAL, low REAL, close REAL, "
                "volume REAL, foreign_net REAL, trust_net REAL, dealer_net REAL, market TEXT)")
    con.execute(EX_SCHEMA)
    feed = {"60": _wave_bars(days[-20:], ic.LISTED_60, 0.08, period=3.0),
            "30": _wave_bars(days[-20:], ic.LISTED_30, 0.08, period=3.0),
            "15": _wave_bars(days[-4:], ic.LISTED_15, 0.02, period=3.0)}
    for d in days:
        k = 1 / factor if d < ex_day else 1.0
        con.execute("INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (d, "A403", 100 * k, 110 * k, 90 * k, 100 * k, 5000, 0, 0, 0, "TW"))
    con.execute("INSERT INTO ex_rights VALUES ('A403', ?, '權息', ?, 100, ?, 'test')", (ex_day, 100 / factor, factor))
    con.commit()
    con.close()
    for rows in feed.values():
        for i, b in enumerate(rows):
            if i + 1 == len(rows) or rows[i + 1]["t"][:8] != b["t"][:8]:
                b.update(c=100.0, h=max(b["h"], 100.0), l=min(b["l"], 100.0))
            if b["t"][:8] < ex_day:
                b.update({f: b[f] / factor * scale for f in "ohlc"})
    monkeypatch.setattr(cp2, "load_native_minutes", lambda _sid, tf, _db: [dict(b) for b in feed[tf]])
    out = cp2.build_chart_payload_v2("A403", days[-1], db_path=path)
    subs = _assert_canvas_aligned(out, ex_day)
    assert {s["source_tf"] for s in subs} == {"60m", "30m", "15m"}
    for tf in ("60m", "30m", "15m"):
        _assert_canvas_aligned({**out, "overlay_segments": [s for s in subs if s["source_tf"] == tf]}, ex_day)


def test_p1_4_trend_text_ignores_ex_gap():
    daily = [_bar("20261217", 400, 410, 390, 400, adj_ratio=0.25), _bar("20261218", 105, 110, 100, 105)]
    seg = {"layer": "subwave_60m_30m", "source_tf": "60m",
           "start_point": cp2._point("2026-12-17 09:00", "20261217", 400.0, "BOTTOM", "L", "raw"),
           "end_point": cp2._point("2026-12-18 09:00", "20261218", 105.0, "TOP", "H", "raw")}
    assert "60分K最近一段上升" in _why(_payload(bars_daily=daily, overlay_segments=[seg]))


# ---------------------------------------------------------------- P1-9
def _etf_wire(monkeypatch, tmp_path, chips):
    path = _empty_db(tmp_path, "etf.db")
    real = api._call_bounded
    _wire(monkeypatch, path, bounded=real)
    _clear_caches()
    payload = _rich_payload("00A1")
    payload["meta"]["is_etf"] = True
    monkeypatch.setattr(api, "_build_payload", lambda *_a, **_k: payload)
    monkeypatch.setattr("sector_flow_ledger.get_stock_industry_context", lambda *_a, **_k: None)
    monkeypatch.setattr("chip_context.build_chip_context", chips)
    monkeypatch.setattr("chip_context.build_event_badges", lambda *_a, **_k: ["[測試]"])
    return path, payload


def _load(path):
    code, body = api.chart_payload_view("00A1", "60m", "close", as_of=DAY, db_path=path, now=AFTER)
    assert code == 200
    return body


def test_p1_9_chips_start_before_chart_build(tmp_path, monkeypatch):
    started = threading.Event()

    def chips(*_a, **_k):
        started.set()
        return {"symbol": "00A1", "is_etf": True}

    path, payload = _etf_wire(monkeypatch, tmp_path, chips)
    seen = []
    monkeypatch.setattr(api, "_build_payload", lambda *_a, **_k: seen.append(started.wait(3)) or payload)
    body = _load(path)
    assert seen == [True]
    assert body["chip_context"]["is_etf"] is True and body["event_badges"] == ["[測試]"]
    assert "timed_out" not in body and not api._CHIP_JOBS
    assert api.read_chart_payload_cache(path, "00A1", "60m", DAY) is not None


def test_p1_9_late_chips_flag_response_and_serve_next_request(tmp_path, monkeypatch):
    gate, calls = threading.Event(), []

    def chips(*_a, **_k):
        calls.append(1)
        gate.wait(5)
        return {"symbol": "00A1"}

    path, _ = _etf_wire(monkeypatch, tmp_path, chips)
    monkeypatch.setattr(api, "CHIP_CTX_WAIT_S", 0.05)
    first = _load(path)
    assert first["chip_context"] is None and first["timed_out"] is True
    assert api._chart_response_partial(first)
    assert api.read_chart_payload_cache(path, "00A1", "60m", DAY) is None
    gate.set()
    monkeypatch.setattr(api, "CHIP_CTX_WAIT_S", 3.0)
    second = _load(path)
    assert second["chip_context"] == {"symbol": "00A1"} and "timed_out" not in second
    assert len(calls) == 1


def test_p1_9_cache_rev_bumped():
    assert api.PAYLOAD_CACHE_REV and cp2.SCHEMA_VERSION == "2.1"
    assert api._disk_cache_rev_ok({"_cache_rev": "6d-6f-1"}) is False
    assert api._disk_cache_rev_ok({"_cache_rev": api.PAYLOAD_CACHE_REV}) is True


def test_p1_9_daily_bars_ignore_frame_attrs():
    frame = pd.DataFrame([{"date": d, "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5, "volume": 1000.0}
                          for d in _days(25)])
    plain = cp2._daily_bars(frame, frame, market="twse", disposition=False, window={})
    tagged = frame.copy()
    tagged.attrs = {"ex_rights_window": {"x": [1, 2, 3]}}
    assert cp2._daily_bars(tagged, tagged, market="twse", disposition=False, window={}) == plain
    assert tagged.attrs


# ---------------------------------------------------------------- P2 文字
def test_p2_14_small_body_is_not_long_candle():
    small = _bar("20261218", 100.0, 100.1, 99.4, 99.5)
    small["naked_k_tag"] = "STRONG_BLACK"
    p = _payload()
    p["bars_daily"][-1] = small
    m = api.build_presentation_model(p)
    assert m["header"]["naked_k_text"] == "小黑K"
    assert next(c for c in m["status_cells"] if c["key"] == "naked_k")["value"] == "小黑K"
    bars = [dict(small)]
    api._bar_info(bars, {}, "ohlc_adj")
    assert bars[0]["shape"] == "小黑K"
    assert api._k_text("STRONG_BLACK", {"o": 100, "c": 95}) == "強勢長黑"
    assert api._k_text("STRONG_RED", {"o": 100, "c": 100.5}) == "小紅K"
    assert api._k_text("LONG_RED", {"o": 100, "c": 101}, index=True) == "長紅"


def test_p2_22_second_target_explained_from_confirm():
    base = dict(side="bear", anchor_px=391.0, wave_start_px=569.0, wave_end_px=255.5, ratio=0.618)
    pack = {"leg": {"leg_start": 569.0, "leg_end": 255.5}, "targets": [
        _t(197.5, method_family="w5_equal", **base),
        _t(159.0, method_family="confirm_extension", projection_basis="confirm_px", **base)]}
    rows = cp2.targets_beyond_confirm(pack, close=272.5, confirm_px=259.5, invalidation=322.0, market="TWSE")["targets"]
    p = _payload(verdict={"direction": "bear"}, bars_daily=[_bar("20261218", 270, 275, 268, 272.5)],
                 levels={"confirm_px": 259.5, "defense_px": 290.5, "invalidation_px": 322.0, "targets": rows})
    text = _why(p)
    assert text.count("減去 0.618 倍價差") == 1
    assert "自確認價 259.5 起算" in text and "313.5" in text
    note = api.build_presentation_model(p)["targets_view"]["rows"][1]["anchor_note"]
    assert "確認價 259.5" in note


def test_p2_31_no_empty_yesterday_and_smooth_wording():
    p = _payload(verdict={"prev_day_primary": None}, support_ladder=[])
    m = api.build_presentation_model(p)
    assert m["quick_read"]["text"] == "今 2轉3"
    assert m["conditional_scenarios"]["lines"][1] == "收破 95 → 重新評估下一層支撐"
    assert api._quick_read(_payload())["text"].startswith("昨 ")


@pytest.mark.parametrize("meta,needle", [
    ({"data_status": "stale", "market_latest_complete_date": "20261231"}, "日 K 只到 12/18（市場最新 12/31）"),
    ({"data_status": "stale"}, "缺最新日 K"),
    ({"data_status": "partial", "intraday_availability": {"60m": "missing", "count_60m": 0}}, "缺 60 分 K"),
    ({"data_status": "partial", "intraday_availability": {"60m": "partial", "count_60m": 2}}, "60 分 K 筆數不足"),
])
def test_p2_33_missing_data_is_named(meta, needle):
    warns = api._health_warnings(_payload(meta=meta), "ok")
    assert needle in next(w["text"] for w in warns if w["code"] == "data_partial")


# ---------------------------------------------------------------- P2-40
@pytest.mark.parametrize("given,want", [("20270101", "20261231"), ("20270103", "20261231"),
                                        ("20261225", "20261224"), ("20261230", "20261230")])
def test_p2_40_us_closed_day_rolls_back(given, want):
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE us_overnight (as_of TEXT, payload TEXT)")
    con.execute("CREATE TABLE index_daily (symbol TEXT, date TEXT, close REAL)")
    con.execute("INSERT INTO us_overnight VALUES (?, ?)", (given, json.dumps({"us_session": given, "sox_px": 9000, "sox_pct": -1})))
    con.execute("INSERT INTO index_daily VALUES ('IXIC', ?, 24000)", (given,))
    out = api._us_fields(con)
    con.close()
    assert out["sox"]["date"] == want and out["nasdaq"]["date"] == want and out["sox"]["value"] == 9000


# ---------------------------------------------------------------- P2-56
def test_p2_56_watchlist_reads_precomputed_chart_levels(tmp_path, monkeypatch):
    path = _empty_db(tmp_path, "watch.db")
    _wire(monkeypatch, path)
    _clear_caches()
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE user_watchlist_notes (symbol TEXT)")
    con.execute("INSERT INTO user_watchlist_notes VALUES ('A501')")
    con.commit()
    con.close()
    assert "A501" in api._precompute_symbol_pool(path, DAY)
    monkeypatch.setattr(api, "_precompute_symbol_pool", lambda *_a: ["A501"])
    monkeypatch.setattr(api, "_build_payload", lambda *_a, **_k: _rich_payload("A501"))
    monkeypatch.setattr("sector_flow_ledger.get_stock_industry_context", lambda *_a, **_k: {"chain": "電子"})
    monkeypatch.setattr("chip_context.build_chip_context", lambda *_a, **_k: {"symbol": "A501"})
    monkeypatch.setattr("chip_context.build_event_badges", lambda *_a, **_k: [])
    assert api.precompute_chart_payload_cache(path, DAY, now=AFTER)["ok"] == 1
    _clear_caches()
    monkeypatch.setattr(api, "_build_payload", lambda *_a, **_k: pytest.fail("自選不得重算"))
    monkeypatch.setattr(api, "_market_open", lambda *_a, **_k: False)
    monkeypatch.setattr(api, "_instrument", lambda *_a, **_k: ("TWSE", False, False, False, {}))
    monkeypatch.setattr(api, "_observe", lambda *_a, **_k: {"live_status": "close", "price": 101.0, "close": 101.0})
    monkeypatch.setattr(api, "_watch_chip_snapshot", lambda *_a, **_k: {})
    monkeypatch.setattr(api, "_replay_watch_hold", lambda *_a, **_k: None)
    monkeypatch.setattr(api, "_closed_quote_from_db", lambda *_a, **_k: {"price": 101.0, "close": 101.0})
    code, body = api.watchlist_quotes_view("A501,A502", db_path=path, now=AFTER)
    assert code == 200
    hit, miss = body["quotes"]
    assert (hit["confirm_px"], hit["defense_px"], hit["invalidation_px"], hit["direction"]) == (110.0, 90.0, 88.0, "bull")
    assert miss["confirm_px"] is None and miss["defense_px"] is None
    _clear_caches()


def test_p2_56_watchlist_reads_other_scanner_tabs(tmp_path):
    path = _empty_db(tmp_path, "tabs.db")
    _clear_caches()
    target = api._scanner_file(path, DAY)
    target.parent.mkdir(parents=True, exist_ok=True)
    blob = {"candidates": [], "exhaust_warnings": [{"symbol": "A601", "defense_px": 50.0}],
            "rotation_unfired": [{"symbol": "A602", "confirm_px": 60.0}],
            "rotation_unfired_meta": {"levels_source": ss.LEVELS_SOURCE}}
    target.write_text(json.dumps(blob), encoding="utf-8")
    assert api._watch_levels(path, DAY, "A601")["defense_px"] == 50.0
    assert api._watch_levels(path, DAY, "A602") == {}
    target.write_text(json.dumps({**blob, "rotation_unfired_meta": dict(ss.ROTATION_UNFIRED_META)}), encoding="utf-8")
    assert api._watch_levels(path, DAY, "A602")["confirm_px"] == 60.0


# ---------------------------------------------------------------- P1-14 / P2-2 / P2-13
def test_p1_14_mid_box_is_not_near_top():
    levels = {"confirm_px": 2175.0, "defense_px": 2090.0, "invalidation_px": 1960.0}
    bound = {"upper_px": 2385.0, "lower_px": 1960.0, "missing_coords": False}

    def hint(close):
        holding, _ = cp2.build_dual_views(
            levels=levels, verdict={"primary_code": "BOX_CONTINUATION", "direction": "both"}, observations={},
            close=close, market="TWSE", launch_ok=False, disposition=False, frozen=False, bound=bound)
        return holding["trim_reference"]

    assert hint(2150.0) is None and hint(2290.0) is None
    assert "箱頂" in hint(2320.0)["hint_zh"]
    assert "bound=pattern_bound" in inspect.getsource(cp2.build_chart_payload_v2)


def test_p2_2_subwave_numbering_is_capped():
    bars = _wave_bars(_days(60), ic.LISTED_30, 0.08, period=2.0)
    segs = cp2._subwave_segments(bars, source_tf="30m")
    assert len(segs) == cp2.SUBWAVE_MAX_SEGS == 9
    assert segs[0]["start_point"]["wave_label"] == "①" and segs[-1]["wave_label"] == "⑩"
    assert all(s["source_tf_wave_count"] == 9 for s in segs)
    assert segs[-1]["end_date"] >= bars[-20]["t"][:8]


def test_p2_13_enough_bars_is_not_sparse():
    flat60 = _wave_bars(_days(16), ic.LISTED_60, 0.0)
    flat30 = _wave_bars(DAYS, ic.LISTED_30, 0.0)
    live15 = _wave_bars(DAYS, ic.LISTED_15, 0.012)
    assert len(flat60) >= 80
    got = cp2.resolve_subwave_tf(flat60, flat30, live15)
    assert got["subwave_tf"] == "15m" and got["subwave_downgrade_reason"] == "subwave_structure_unclear"
    few = cp2.resolve_subwave_tf(flat60[:5], [], live15)
    assert few["subwave_downgrade_reason"] == "60m_sparse,30m_missing"


# ---------------------------------------------------------------- 真庫唯讀
@pytest.mark.production_db
def test_live_adjusted_range_and_readonly():
    from conftest import require_production_db

    db = require_production_db()
    before = _sha256(PROD_DB)
    con = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        day = con.execute("SELECT MAX(date) FROM daily_quotes").fetchone()[0]
        start = (datetime.strptime(day, "%Y%m%d") - timedelta(days=300)).strftime("%Y%m%d")
        hit = con.execute(
            "SELECT stock_id FROM ex_rights WHERE ex_date BETWEEN ? AND ? AND factor BETWEEN 0.1 AND 0.6 "
            "AND stock_id IN (SELECT stock_id FROM daily_quotes WHERE date=?) ORDER BY ex_date DESC LIMIT 1",
            (start, day, day)).fetchone()
        if not hit:
            pytest.skip("這份庫近期沒有大幅還原事件")
        sid = hit[0]
        year = (datetime.strptime(day, "%Y%m%d") - timedelta(days=365)).strftime("%Y%m%d")
        frame = pd.read_sql_query("SELECT date, open, high, low, close, volume FROM daily_quotes WHERE stock_id=? "
                                  "AND date BETWEEN ? AND ? AND high>0 AND low>0 AND close>0 ORDER BY date",
                                  con, params=(sid, year, day))
        events = ss._ex_events(con, day, [sid])[sid]
    finally:
        con.close()
    from wave_price_basis import structure_frame

    adj = structure_frame(frame, events, as_of_date=day)
    api._HISTORY.clear()
    hi, lo = api._history(str(db), sid, "TWSE", day)
    assert hi == pytest.approx(float(adj["high"].max()), rel=1e-3)
    assert lo == pytest.approx(float(adj["low"].min()), rel=1e-3)
    if len(adj) >= 60:
        closes = adj["close"].astype(float).tail(60)
        assert api._watch_chip_snapshot(str(db), [sid])[sid]["below_ma60"] == bool(closes.iloc[-1] < closes.mean())
    assert _sha256(PROD_DB) == before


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
        ss._rr1, ss._stamp_row_levels, ss.rotation_runup_fired, ss.rotation_long_ok,
        cp2.foreign_minute_factors, cp2._official_minutes, api._day_adj_ratio, srb._guard_text, srb._flow_advantage,
        srb._index_lots, srb._volume_text, cp2.minute_adj_factors, cp2.adjust_minutes, cp2.targets_beyond_confirm,
        cp2._trim_reference, cp2._subwave_segments, api._chip_job, api._k_text, api._missing_data_text,
        api._adjust_rows, api._history, api._watch_levels, api._us_session_day, api._payload_minutes))
    # 0900 是分 K 缺時間時的開盤時刻，不是代號。
    assert not [w for w in re.findall(r"""["']([0-9]{4,6}[A-Z]?)["']""", new_src) if w != "0900"]
    assert not re.search(r"\b(sid|symbol|stock_id)\s*(==|in)\s*[\"'({]", new_src)
    for gone in ("資料不完整，部分欄位缺", "下一層支撐重估", 'primary_name_zh(prev) if prev else "—"',
                 'v.get("match_status") == "confirmed" or (close', 'why60 = "60m_missing" if not windows["60m"]'):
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
    dirty = {n for n in (_git("-c", "core.quotepath=off", "diff", "--name-only", "HEAD") or "").splitlines()
             if not n.startswith("docs/expert_notes/")}
    prod = {n for n in set(committed.splitlines()) | dirty if not n.startswith("tests/")}
    assert prod <= PROD, prod
    assert not any(n.startswith("static/") for n in prod) and not prod & LEAVE_ZERO
    diff = _git("diff", "-U0", "origin/main", "--", *sorted(PROD)) or ""
    plus = "\n".join(ln for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
    for word in PATCHES:
        assert word not in plus, word
