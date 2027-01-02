# -*- coding: utf-8 -*-
"""PR 6D-6H2：啟動燈號把關、點位高低極性、三角名稱與防守、破底翻基準量、解說一致、當沖只算整張。全離線、正式庫唯讀。"""
from __future__ import annotations

import hashlib
import inspect
import re
import subprocess
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import chart_patterns as cpt
import chart_payload_v2 as cp2
import position_sizer as ps
import single_verdict as sv
import stock_risk_brief as srb
import structure_readout as sr
import terminal_v2_api as api
from phase3_eval import launch_allowed

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
SELF = "tests/test_pr_6d_6h2_v2_backend_verdict_patterns_sizer.py"
PROD_DB = ROOT / "data" / "wayne_market.db"
PROD = {"single_verdict.py", "structure_readout.py", "chart_patterns.py", "position_sizer.py"}
LEAVE_ZERO = {"decision_card_signals.py", "leave_zero_layers.py", "winrate_buypoint.py"}
PATCHES = ("if symbol ==", 'mode="floor"', "invalidation_separated_by_tick")
AS_OF = "20261231"
LIVE = ("TWII", "0050", "2891", "3711", "3596", "6870", "2330")


def _sha256(path: Path):
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _days(n: int) -> list:
    d, out = datetime.strptime(AS_OF, "%Y%m%d"), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return out[::-1]


def _frame(closes, vol=2000.0) -> pd.DataFrame:
    c = np.asarray(closes, dtype=float)
    return pd.DataFrame({"date": _days(len(c)), "open": c - 0.2, "high": c + 0.6, "low": c - 0.6,
                         "close": c, "volume": vol})


def _path(points) -> pd.DataFrame:
    xs, ys = zip(*points)
    return _frame(np.interp(np.arange(xs[-1] + 1), xs, ys))


def _bars(df) -> list:
    return [{"trade_date": r.date, "ohlc_adj": {"o": r.open, "h": r.high, "l": r.low, "c": r.close},
             "volume": r.volume, "event_flags": []} for r in df.itertuples()]


def _text(guide) -> str:
    return "".join(str(v) for v in (guide or {}).values())


def _res(**over):
    base = dict(structure_role="UNSET", c_follow="", major_pivots=[], targets={}, mode="FALLBACK",
                invalidation_price=None, post_break={}, mtf_60_dir=None, bars60=None)
    base.update(over)
    return SimpleNamespace(**base)


def _verdict(df, code="DOUBLE_BOTTOM"):
    close = float(df["close"].iloc[-1])
    row = {"code": code, "direction": "bull", "tier": "core_v1", "confirmed": True, "price_confirmed": True}
    return sv.resolve_single_verdict(_res(), df, {"primary": row, "alternatives": [], "elim_rows": []},
                                     "NO_CLEAR_STRUCTURE", defense=close * 0.95, invalidation=close * 0.90,
                                     market="TWSE")


def _gate(monkeypatch, confirm, rr1):
    monkeypatch.setattr(sv, "_quant_gate", lambda *a, **k: {
        "quant_downgrade_flags": [], "quant_soft_flags": [], "quant_launch_blocked": False,
        "launch_basis": {"confirm_px": confirm, "rr1": rr1}})


UP = _frame([100 + 0.3 * i for i in range(70)])
# 先跌後小彈，收盤仍在季線之下。
DOWN = _frame([140 - 0.6 * i for i in range(60)] + [105 + 0.5 * i for i in range(10)])


# ---------------------------------------------------------------- P1-11
def test_low_rr_after_crossing_blocks_launch_everywhere(monkeypatch):
    close = float(UP["close"].iloc[-1])
    _gate(monkeypatch, close - 2, 0.77)
    v = _verdict(UP)
    assert v["match_status"] == "confirmed"
    assert v["launch_allowed"] is False and v["quant_launch_blocked"] is True
    assert v["quant_downgrade_flags"] == ["target_rr_too_low"]
    assert "賺賠比偏低" in v["risk_note"]
    res = SimpleNamespace(structure_role="CONFIRMED", c_follow="", single_verdict=v,
                          state_match={"primary_code": v["primary_code"], "match_status": v["match_status"]})
    assert launch_allowed(res) is False


def test_avoid_grade_blocks_launch_even_with_good_rr(monkeypatch):
    close = float(DOWN["close"].iloc[-1])
    _gate(monkeypatch, close - 2, 2.5)
    v = _verdict(DOWN)
    assert v["launch_allowed"] is False
    assert v["quant_downgrade_flags"] == ["avoid_grade_below_ma60"]
    brief = srb.build_stock_risk_brief(payload={"bars_daily": _bars(DOWN), "verdict": v, "levels": {}})
    assert brief["t_ladder"] == "T4"


def test_healthy_setup_still_launches(monkeypatch):
    close = float(UP["close"].iloc[-1])
    _gate(monkeypatch, close - 2, srb.RR1_MIN)
    v = _verdict(UP)
    assert v["launch_allowed"] is True and v["quant_launch_blocked"] is False
    assert v["summary_1line"] == v["primary_name_zh"]


def test_gate_reports_same_first_open_rr():
    close = float(UP["close"].iloc[-1])
    chosen = {"primary_code": "DOUBLE_BOTTOM", "direction": "bull"}
    basis = sv._quant_gate(_res(), UP, chosen, {"defense_px": close * 0.95, "invalidation_px": close * 0.9},
                           "TWSE", scan={})["launch_basis"]
    assert basis["confirm_px"] and basis["rr1"] is not None
    assert sv.launch_holds(UP, {"primary_code": "V_TOP", "direction": "bear"}, {"confirm_px": close, "rr1": 0.5}) == []


# ---------------------------------------------------------------- P1-12
def _bear_case():
    df = _path([(0, 80), (10, 62), (20, 70), (30, 51), (40, 58.5), (42, 57.5)])
    idx = [(0, "(0)起跌", "H"), (10, "(1)", "L"), (20, "(2)", "H"), (30, "(3)", "L"), (40, "(4)反彈", "H")]
    pivots = [{"date": df["date"][i], "price": sr._tick(df["high" if k == "H" else "low"][i]), "raw_label": lab,
               "kind": k} for i, lab, k in idx]
    return df, pivots, idx


def test_bear_defense_on_a_low_is_called_a_low():
    df, pivots, _ = _bear_case()
    low, high = pivots[1]["price"], pivots[2]["price"]
    src = sr.defense_source_for(low, df=df, direction="bear", pivots=pivots)
    text = sr.level_origins_for(defense_px=low, direction="bear", defense_source=src)["defense"]
    assert src["polarity"] == "L" and "低點" in text and "高點" not in text
    src = sr.defense_source_for(high, df=df, direction="bear", pivots=pivots)
    assert "轉折高點" in sr.level_origins_for(defense_px=high, direction="bear", defense_source=src)["defense"]
    # 沒有轉折清單時，也照實際 K 棒判斷。
    src = sr.defense_source_for(low, df=df, direction="bear")
    assert src["polarity"] == "L"
    assert "前低" in sr.level_origins_for(defense_px=low, direction="bear", defense_source=src)["defense"]


def test_polarity_ignores_wrong_kind_mark():
    df, pivots, _ = _bear_case()
    wrong = [dict(p, kind="L") for p in pivots]
    assert sr.defense_source_for(pivots[2]["price"], df=df, direction="bear", pivots=wrong)["polarity"] == "H"
    assert sr._pivot_polarity("上軌1 100", "L") == "H" and sr._pivot_polarity("下軌1 90", "H") == "L"


def test_ladder_keeps_polarity_for_broken_low():
    df, pivots, idx = _bear_case()
    res = _res(major_pivots=[(lab, SimpleNamespace(idx=i, price=p["price"], kind=k))
                             for (i, lab, k), p in zip(idx, pivots)])
    rows = {r["price"]: r for r in sr.support_ladder(df, res, market="", defense=pivots[1]["price"], invalidation=69.0)}
    row = rows[pivots[1]["price"]]
    assert row["role"] == "overhead_reference" and "前低" in row["label"] and "前高" not in row["label"]
    assert "前高" in rows[pivots[2]["price"]]["label"]


# 起始低點被下一個低點跌破，其後高低點仍對稱收斂。
LEAD_BROKEN = [(20, 451.0, "L"), (29, 619.0, "H"), (37, 446.0, "L"), (39, 560.0, "H"), (44, 483.0, "L")]


def _tri(pivots=LEAD_BROKEN, last=511.0):
    return _path([(0, 520.0)] + [(i, p) for i, p, _ in pivots] + [(47, last)])


def test_triangle_defense_not_below_rising_rail():
    df = _tri()
    tri = cpt._converging(df, LEAD_BROKEN)
    assert tri.code == "TRI_SYM" and tri.side == "both"
    bound = cp2.build_pattern_bound(tri, df, primary_code="TRI_SYM")
    assert tri.defense[0] == bound["lower_px"] == 483.0
    assert tri.invalidation <= tri.defense[0] < 511.0
    assert tri.alt_target == pytest.approx(tri.defense[0] - (tri.target - tri.neck), abs=0.05)
    src = sr.defense_source_for(483.0, df=df, direction="both", pattern_defense=tri.defense,
                                pivots=[{"date": df["date"][44], "price": 483.0, "raw_label": "下軌2 483.0", "kind": "L"}])
    assert "下軌低點" in sr.level_origins_for(defense_px=483.0, defense_source=src)["defense"]


# ---------------------------------------------------------------- P1-13
def _scan(tri):
    row = cpt._elim_row(tri, eligible=True)
    return {"primary": row, "alternatives": [], "elim_rows": [dict(row, reject_reasons=["unconfirmed"])]}


def test_triangle_name_is_shared_inside_and_out():
    df = _tri()
    tri = cpt._converging(df, LEAD_BROKEN)
    assert tri.confirmed is False and tri.phase == "tri_watch"
    assert "尚未突破確認" in tri.name and "不確認三角" not in tri.name
    assert cpt.TRIANGLE_PHASE_NOTES["tri_watch"] in tri.notes
    v = sv.resolve_single_verdict(_res(), df, _scan(tri), "NO_CLEAR_STRUCTURE", market="TWSE")
    assert v["primary_code"] == "TRI_SYM"
    assert v["primary_name_zh"] == v["summary_1line"] == tri.name
    assert v["launch_allowed"] is False
    for code, name in cpt.TRIANGLE_NAMES.items():
        assert sv.NAME_ZH[code] == name


def test_triangle_with_broken_rail_is_rejected(monkeypatch):
    # 最後一個低點跌破前低，圖上下軌往下走，不是對稱三角。
    pivots = [(20, 100.0, "L"), (28, 160.0, "H"), (34, 130.0, "L"), (40, 150.0, "H"), (45, 99.0, "L")]
    df = _tri(pivots, last=125.0)
    tri = cpt._converging(df, pivots)
    assert tri is not None and tri.phase == "rejected" and not tri.confirmed
    assert cpt._primary_hit([tri]) is None
    monkeypatch.setattr(cpt, "_collect_hits", lambda *a, **k: [tri])
    scan = cpt.scan_patterns_v1(df)
    assert scan["primary"] is None
    assert cpt.TRIANGLE_REJECT in scan["elim_rows"][0]["reject_reasons"]
    assert sv._core_pattern(scan, tri.code) is None


# ---------------------------------------------------------------- 破底翻基準量
def _spring(n=60, poke_at=53, poke_vol=600.0):
    df = pd.DataFrame({"date": _days(n), "open": 101.0, "high": 102.0, "low": 100.0, "close": 101.0, "volume": 1000.0})
    df.loc[poke_at, ["close", "low", "high", "volume"]] = [100.4, 97.5, 101.0, poke_vol]
    return df


def test_spring_baseline_ignores_volume_after_poke():
    calm = _spring()
    loud = _spring()
    loud.loc[54:, "volume"] = 50000.0
    quiet = _spring()
    quiet.loc[54:, "volume"] = 1.0
    for df in (calm, loud, quiet):
        hit = cpt._spring_break(df, bull=True)
        assert hit is not None and hit.vol_confirmed is True
    # 刺穿量與事前均量相同；事後爆量不得把它襯成量縮。
    fake = _spring(poke_vol=1000.0)
    fake.loc[54:, "volume"] = 50000.0
    assert cpt._spring_break(fake, bull=True) is None


def test_spring_baseline_uses_exactly_twenty_prior_bars():
    df = _spring(poke_vol=1000.0)
    df.loc[:32, "volume"] = 1e6  # 第 21 根以前不算
    assert cpt._spring_break(df, bull=True) is None
    df.loc[33, "volume"] = 20000.0  # 剛好第 20 根要算
    assert cpt._spring_break(df, bull=True) is not None
    short = _spring(n=25, poke_at=17)  # 前置不足 20 根就用現有的
    assert cpt._spring_break(short, bull=True) is not None


# ---------------------------------------------------------------- P2-20/23/27/29
def test_parabolic_copy_never_reads_as_breakout():
    df = _frame([100.0] * 50 + [100 + 3.0 * i for i in range(20)])
    stage = sr.confirm_stage("PARABOLIC_RUN", "bull", df, {}, {}, "TWSE", defense_px=120.0)
    origin = sr.level_origins_for(primary="PARABOLIC_RUN", confirm_px=stage["confirm_px"], defense_px=120.0,
                                  direction="bull", confirm_reason=stage["confirm_reason"])["confirm"]
    for text in (stage["next_stage"], stage["confirm_reason"], origin):
        assert "回測觀察線" in text and "不追高" in text and "突破" not in text
    guide = sr.wave_guide_for(label="B", mode="BOTTOM_ABC_BOUNCE", primary="PARABOLIC_RUN", direction="bull",
                              pivots=[{"date": df["date"][55], "price": 110.0}], bars=_bars(df))
    assert "不追高" in guide["meaning"]


def test_parabolic_without_bias_flag_still_warns(monkeypatch):
    _gate(monkeypatch, None, None)
    df = _frame([100.0] * 50 + [100 + 3.0 * i for i in range(20)])
    v = sv.resolve_single_verdict(_res(), df, {"primary": None, "alternatives": [], "elim_rows": []},
                                  "PARABOLIC_RUN", market="TWSE")
    assert v["primary_code"] == "PARABOLIC_RUN" and v["launch_allowed"] is False
    assert "parabolic_chase_warn" in v["quant_soft_flags"]


def test_bear_guide_defers_to_invalidation():
    df, pivots, _ = _bear_case()
    for last in (57.5, 54.0, 50.0, 60.0):
        bars = _bars(df)
        bars[-1]["ohlc_adj"]["c"] = last
        g = sr.wave_guide_for(label="(4)反彈", mode="IMPULSE_BEAR", primary="IMPULSE_BEAR", direction="bear",
                              pivots=pivots, bars=bars)
        assert "失效價" in g["meaning"] and "轉強" not in g["meaning"]
    guide = sr.pattern_guide_for("IMPULSE_BEAR")
    assert "失效價" in guide["breakout_meaning"] and "第 4 段高點" not in _text(guide)
    other = sr.wave_guide_for(label="B", mode="BOTTOM_ABC_BOUNCE", primary="PANIC_CAPITULATION", direction="bear",
                              pivots=pivots, bars=_bars(df))
    assert "失效價" in other["meaning"]


def test_box_midpoint_has_one_name():
    df = _frame([100.0] * 60)
    scan = {"primary": None, "elim_rows": [{"code": "BOX_CONTINUATION", "tier": "core_v1", "neckline": 101.0}]}
    stage = sr.confirm_stage("BOX_CONTINUATION", "both", df, scan, {}, "TWSE", defense_px=95.0)
    out = sr.level_origins_for(primary="BOX_CONTINUATION", confirm_px=101.0, defense_px=95.0, neck_px=101.0,
                               upper_px=110.0, lower_px=92.0, confirm_reason=stage["confirm_reason"])
    for text in (stage["next_stage"], stage["confirm_reason"], out["confirm"], sr.level_diff_note_for(101.0, 95.0),
                 sr.pattern_guide_for("BOX_CONTINUATION")["breakout_meaning"]):
        assert "箱體中軸" in text
    bear = sr.confirm_stage("DOUBLE_TOP", "bear", df, {"elim_rows": [{"code": "DOUBLE_TOP", "neckline": 98.0}]}, {}, "TWSE")
    assert "跌破" in bear["confirm_reason"] and "站穩" not in bear["confirm_reason"]


def test_ladder_defense_matches_origin():
    df = _path([(0, 110), (20, 100), (40, 108)])
    px = sr._tick(df["low"][20])
    row = next(r for r in sr.support_ladder(df, _res(), market="", defense=px, invalidation=90.0) if r["price"] == px)
    src = sr.defense_source_for(px, df=df, direction="bull", level_note="defense_split_secondary_structure")
    text = sr.level_origins_for(defense_px=px, defense_source=src)["defense"]
    assert row["date"] == src["date"] == df["date"][20]
    assert row["label"] == "前低防守位" and "前低" in text and "防守位" in text


# ---------------------------------------------------------------- P2-38
@pytest.mark.parametrize("cap,entry,stop", [(30000, 2000, 1900), (1000, 100, 95), (1, 100, 95), (5000, 95, 100)])
def test_daytrade_never_returns_odd_lots(cap, entry, stop):
    row = ps.calculate_position_size(cap, entry, stop, kind="daytrade")
    assert (row["lots"], row["odd_shares"], row["total_shares"]) == (0, 0, 0)
    assert row["is_odd_lot_only"] is False and row["actual_risk"] == 0.0
    assert "現股當沖不支援零股" in row["reason"]


def test_daytrade_whole_lots_and_other_kinds_unchanged():
    row = ps.calculate_position_size(12000, 100, 95, kind="daytrade")
    assert row["lots"] == 2 and row["odd_shares"] == 0 and row["total_shares"] == 2000 and "reason" not in row
    code, body = api.position_size_view({"max_loss_twd": ["30000"], "entry_px": ["2000"], "defense_px": ["1900"],
                                         "kind": ["daytrade"]})
    assert code == 200 and body["odd_shares"] == 0 and body["reason"]
    for kind in ("stock", "etf"):
        high = ps.calculate_position_size(30000, 2000, 1900, kind=kind)
        assert high["lots"] == 0 and 0 < high["odd_shares"] < 1000 and high["is_odd_lot_only"] is True
        assert high["actual_risk"] <= 30000 and "reason" not in high


# ---------------------------------------------------------------- 真庫唯讀
def _build(sid):
    p = cp2.build_chart_payload_v2(sid, AS_OF, db_path=api._ReadOnlyDB(str(PROD_DB)))
    return sid, {k: p.get(k) for k in ("meta", "verdict", "levels", "bars_daily", "pattern_bound", "wave_guide",
                                       "level_origins", "level_diff_note", "daily_wave_pivots", "watching_view",
                                       "holding_view", "support_ladder")}


@pytest.fixture(scope="module")
def live():
    from conftest import require_production_db

    require_production_db()
    before = _sha256(PROD_DB)
    with ProcessPoolExecutor(max_workers=4) as pool:
        got = dict(pool.map(_build, LIVE))
    yield got
    assert _sha256(PROD_DB) == before


def _live(live, sid):
    p = live[sid]
    if p["meta"].get("latest_daily_date") != AS_OF or len(p.get("bars_daily") or []) < 60:
        pytest.skip(f"{sid} 在這份庫沒有 {AS_OF} 的日 K")
    return p


@pytest.mark.production_db
@pytest.mark.parametrize("sid", LIVE)
def test_live_launch_agrees_with_structure(live, sid):
    p = _live(live, sid)
    v, w, lv = p["verdict"], p["watching_view"], p["levels"]
    assert v["launch_allowed"] is w["launch_allowed"]
    if v["direction"] != "bull" or not v["launch_allowed"]:
        return
    assert srb.build_stock_risk_brief(payload=p)["t_ladder"] != "T4"
    close = p["bars_daily"][-1]["ohlc_adj"]["c"]
    if lv.get("confirm_px") and close >= lv["confirm_px"] and w["rr1"] is not None:
        assert w["rr_pass_1_5"] is True


@pytest.mark.production_db
def test_live_defense_polarity(live):
    p = _live(live, "2891")
    px, text = p["levels"]["defense_px"], (p["level_origins"] or {}).get("defense", "")
    hit = next((q for q in reversed(p["daily_wave_pivots"] or []) if q["price"] == px), None)
    bar = next((b["ohlc_adj"] for b in p["bars_daily"] if hit and b["trade_date"] == hit["date"]), None)
    if bar is None or "轉折" not in text:
        pytest.skip("防守價不是轉折點")
    if sr._same_px(sr._tick(bar["l"]), px) and not sr._same_px(sr._tick(bar["h"]), px):
        assert "低點" in text and "高點" not in text
    if p["verdict"]["direction"] == "bear":
        assert "失效價" in p["wave_guide"]["meaning"]


@pytest.mark.production_db
def test_live_triangle_consistent(live):
    p = _live(live, "3711")
    v, bound = p["verdict"], p["pattern_bound"] or {}
    if v["primary_code"] not in cpt.TRIANGLE_NAMES or bound.get("missing_coords"):
        pytest.skip("主判不是三角")
    assert bound["name_zh"] == v["primary_name_zh"] == v["summary_1line"]
    assert bound["confirmed"] or "觀察中" in v["primary_name_zh"]
    lower = next((e for e in bound.get("edges") or [] if e["side"] == "lower"), None)
    close = p["bars_daily"][-1]["ohlc_adj"]["c"]
    if lower and v["direction"] == "both" and lower["start_px"] < lower["end_px"] < close:
        assert p["levels"]["defense_px"] >= lower["end_px"]


@pytest.mark.production_db
@pytest.mark.parametrize("sid", ("3596", "6870"))
def test_live_parabolic_copy(live, sid):
    p = _live(live, sid)
    if p["verdict"]["primary_code"] != "PARABOLIC_RUN":
        pytest.skip("主判不是高乖離")
    w = p["watching_view"]
    assert w["chase_hard"] or w["chase_soft"]
    assert "不追高" in p["levels"]["confirm_reason"] and "不追高" in p["wave_guide"]["meaning"]


@pytest.mark.production_db
def test_live_box_names(live):
    p = _live(live, "2330")
    if p["verdict"]["primary_code"] != "BOX_CONTINUATION":
        pytest.skip("主判不是中繼箱")
    lv, bound = p["levels"], p["pattern_bound"] or {}
    if lv["confirm_px"] != lv["defense_px"] and lv["confirm_px"] == bound.get("neck_px"):
        assert "箱體中軸" in lv["confirm_reason"] and "箱體中軸" in p["level_origins"]["confirm"]
    assert not any("中軸" in r["label"] for r in p["support_ladder"])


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
        sv.launch_holds, sv.verdict_name_zh, sv._quant_gate, cpt._converging, cpt._spring_break, cpt.triangle_name,
        sr._pivot_polarity, sr._recent_extreme, sr._pattern_confirm_copy, sr.wave_guide_for, sr._wave_guide_core,
        sr.support_ladder, sr.defense_source_for, sr._defense_origin, ps.calculate_position_size))
    assert not re.findall(r"""["'][0-9]{4,6}[A-Z]?["']""", new_src)
    assert not re.search(r"\b(sid|symbol|stock_id)\s*(==|in)\s*[\"'({]", new_src)
    for gone in ("不確認三角", "iloc[-20:-1]", "短線洗盤觀察中軸", "站回才算轉強", "高乖離降溫確認",
                 "站穩頸線或確認價", "轉折{'高' if bear else '低'}點"):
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
