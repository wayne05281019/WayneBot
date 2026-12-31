# -*- coding: utf-8 -*-
"""PR 5.5E-2：階段 A 爆量誤印洗盤、前端行動燈／觀察文案分流、sector_flow lookback。"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path

import pandas as pd
import pytest

import db_migrations
import sector_flow_ledger as sfl
from main_force_intent import build_stage_adaptive_intent
from test_pr_6b1_sector_flow_ledger import _seed_flow_db

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
APP = (ROOT / "static" / "terminal_v2_app.js").read_text(encoding="utf-8")
PROD_FILES = (
    ROOT / "main_force_intent.py",
    ROOT / "static" / "terminal_v2_app.js",
    ROOT / "sector_flow_ledger.py",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


@pytest.fixture(scope="module")
def prod_db_sha_before():
    if not PROD_DB.is_file():
        return None
    return _sha256(PROD_DB)


@pytest.fixture(scope="module", autouse=True)
def _assert_prod_db_unchanged(prod_db_sha_before):
    yield
    if prod_db_sha_before is None:
        return
    assert _sha256(PROD_DB) == prod_db_sha_before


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


def _uptrend(n: int = 30, start: float = 90.0, step: float = 1.0) -> list:
    return [start + i * step for i in range(n)]


def test_stage_a_surge_not_shrink_wash_and_true_shrink_kept():
    base = _uptrend(30, 90, 1.0)
    base[-4:] = [118.0, 117.0, 116.5, 116.8]
    opens = [c - 0.2 for c in base]
    highs = [c + 0.3 for c in base]
    lows = [c - 0.3 for c in base]
    opens[-1], highs[-1], lows[-1], base[-1] = 116.6, 117.0, 114.0, 116.5
    surge = build_stage_adaptive_intent(
        _frame(base, opens=opens, highs=highs, lows=lows, vols=[1000.0] * 29 + [5000.0]),
        primary_mode="IMPULSE_BULL", direction="bull", short_defense_px=114.0,
    )
    assert surge["stage"] == "A"
    assert "偏量縮洗盤整理" not in surge["diagnosis_zh"]
    assert "高檔爆量換手／派發警戒" in surge["diagnosis_zh"]
    assert "留長下影承接" in surge["diagnosis_zh"]
    calm_vols = [2500.0] * 29 + [800.0]
    hold = build_stage_adaptive_intent(
        _frame(base, opens=opens, highs=highs, lows=lows, vols=calm_vols),
        primary_mode="IMPULSE_BULL", direction="bull", short_defense_px=114.0,
    )
    assert hold["stage"] == "A"
    assert "偏量縮洗盤整理" in hold["diagnosis_zh"] and "主力未棄守" in hold["diagnosis_zh"]


def test_replica_6214_surge_and_2395_shrink_phrases():
    """用 20261224 官方柱量比複製樣本，不連本機庫（conftest 會把未標記測導向空庫）。"""
    vols_6214 = [337, 343, 977, 592, 908, 737, 4175, 1130, 413, 410, 237, 528, 1211, 801, 507, 999, 963, 2987, 5134, 6019, 7982]
    closes = _uptrend(len(vols_6214), 210.0, 1.2)
    opens = [c - 0.5 for c in closes]
    highs = [c + 1.0 for c in closes]
    lows = [c - 1.0 for c in closes]
    opens[-1], highs[-1], lows[-1], closes[-1] = 235.0, 245.5, 226.5, 235.5
    hot = build_stage_adaptive_intent(
        _frame(closes, opens=opens, highs=highs, lows=lows, vols=vols_6214),
        primary_mode="IMPULSE_BULL", direction="bull", short_defense_px=226.5,
    )
    assert hot["stage"] == "A"
    assert "偏量縮洗盤整理" not in hot["diagnosis_zh"]
    assert "高檔爆量換手／派發警戒" in hot["diagnosis_zh"]
    vols_2395 = [2206, 1628, 4581, 2723, 1806, 1751, 1818, 1677, 3751, 6424, 2377, 2776, 6165, 4732, 5724, 5792, 10595, 11081, 11608, 6631, 3739]
    calm_c = _uptrend(len(vols_2395), 790.0, 1.0)
    calm_o = [c - 2 for c in calm_c]
    calm_h = [c + 3 for c in calm_c]
    calm_l = [c - 8 for c in calm_c]
    calm_o[-1], calm_h[-1], calm_l[-1], calm_c[-1] = 827.0, 828.0, 790.0, 807.0
    calm = build_stage_adaptive_intent(
        _frame(calm_c, opens=calm_o, highs=calm_h, lows=calm_l, vols=vols_2395),
        primary_mode="IMPULSE_BULL", direction="bull", short_defense_px=790.0,
    )
    assert calm["stage"] == "A"
    assert "偏量縮洗盤整理" in calm["diagnosis_zh"] and "主力未棄守" in calm["diagnosis_zh"]


def test_flag_zh_locked_dn_and_action_parabolic_amber():
    labelled = set(re.findall(r"(\w+): '", APP[APP.index("const FLAG_ZH"):APP.index("const CHASE_FLAGS")]))
    assert "locked_dn_targets_suppressed" in labelled
    assert "跌停鎖死，暫收斂上方目標" in APP
    body = APP[APP.index("function actionState"):APP.index("function structureCheck")]
    assert "PARABOLIC_EXHAUST_WARN" in body
    assert "高乖離警示・觀望" in body
    assert body.index("PARABOLIC_EXHAUST_WARN") < body.index("if (!w || !['bull', 'bear'].includes(v.direction))")
    assert "['gray', '結構未明・暫不做']" in body


def test_watching_guide_three_state_and_disposition_rr_face():
    view = APP[APP.index("function renderView"):APP.index("function renderIntent")]
    assert "高乖離急噴・不追高，改盯回測防守" in view
    assert "已穿確認價・因量價／乖離過熱暫鎖切入" in view
    assert "尚未突破確認：先觀察，不追價" in view
    assert "wv.launch_allowed ? '啟動條件具備：仍照確認價與防守執行' : '尚未突破確認" not in view
    assert "賺賠比達標（處置觀望）" in view
    assert "disposition_range" in view
    assert "rr1) >= 1.5" in view
    assert "WATCHING_KEYS" not in APP


def test_frontend_anti_patch_and_banned_words():
    blob = "\n".join(p.read_text(encoding="utf-8") for p in PROD_FILES)
    assert "if symbol ==" not in blob
    assert "if sid ==" not in blob
    assert "innerHTML" not in APP
    for word in ("機率", "勝率", "R/R", "一線", "二線"):
        assert word not in APP
        assert word not in blob
    assert "disposition_for" not in (ROOT / "main_force_intent.py").read_text(encoding="utf-8")
    src = (ROOT / "sector_flow_ledger.py").read_text(encoding="utf-8")
    assert "lookback_days=look" in src
    assert "else 1" not in src.split("persist_sector_flow_daily", 1)[1][:800]


def test_incremental_persist_share_ratio_not_one(tmp_path):
    path, as_of = _seed_flow_db(tmp_path / "inc", last_twii=-1.2, last_hot_pct=2.5, last_hot_tk=9000, last_cold_tk=2000)
    db_migrations.run_migrations(path)
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO sector_flow_daily (trade_date, chain, stock_count, flow_state, share_ratio_5d, updated_at) "
        "VALUES (?,?,?,?,?,?)",
        (as_of, "殘缺鏈", 1, "neutral", 1.0, "t"),
    )
    conn.commit()
    conn.close()
    out = sfl.persist_sector_flow_daily(path, as_of)
    assert out["ok"]
    conn = sqlite3.connect(path)
    rows = conn.execute(
        "SELECT chain, share_ratio_5d, flow_state FROM sector_flow_daily WHERE trade_date=?",
        (as_of,),
    ).fetchall()
    conn.close()
    pcb = next(r for r in rows if r[0] == "電子上游-PCB-材料設備")
    assert float(pcb[1]) != 1.0
    assert pcb[2] == "ignite"
    chains = {r[0] for r in rows}
    assert "電子上游-PCB-材料設備" in chains
    assert "電子下游-工業電腦" in chains


def test_incomplete_87_chain_heatmap_readonly_otf(tmp_path):
    path, as_of = _seed_flow_db(tmp_path / "thin", last_twii=-1.2, last_hot_pct=2.5, last_hot_tk=9000, last_cold_tk=2000)
    db_migrations.run_migrations(path)
    sfl.persist_sector_flow_daily(path, as_of)
    conn = sqlite3.connect(path)
    mapping_n = conn.execute("SELECT COUNT(DISTINCT chain) FROM stock_fine_industry").fetchone()[0]
    all_chains = [r[0] for r in conn.execute(
        "SELECT DISTINCT chain FROM sector_flow_daily WHERE trade_date=?", (as_of,),
    )]
    keep = all_chains[: max(1, int(len(all_chains) * 0.4))]
    conn.execute(
        "DELETE FROM sector_flow_daily WHERE trade_date=? AND chain NOT IN ("
        + ",".join("?" * len(keep)) + ")",
        [as_of, *keep],
    )
    conn.execute("UPDATE sector_flow_daily SET share_ratio_5d=1.0 WHERE trade_date=?", (as_of,))
    conn.commit()
    left = conn.execute("SELECT COUNT(DISTINCT chain) FROM sector_flow_daily WHERE trade_date=?", (as_of,)).fetchone()[0]
    conn.close()
    assert left < 0.9 * mapping_n
    before = _sha256(Path(path))
    heat = sfl.get_sector_heatmap(path, as_of=as_of, persist=False)
    after = _sha256(Path(path))
    assert before == after
    assert heat["source"] == "on_the_fly_ro"
    ranked = heat.get("all_chains") or []
    tabs = heat.get("tabs") or {}
    seen = {r["chain"] for r in ranked}
    for rows in tabs.values():
        seen.update(r["chain"] for r in rows)
    assert len(seen) == mapping_n
    pcb = next((r for r in ranked if r["chain"] == "電子上游-PCB-材料設備"), None)
    assert pcb is not None
    assert float(pcb["share_ratio_5d"]) != 1.0
    assert pcb["flow_state"] == "ignite"


NINE_TRACKS = (
    "dongzhu-refresh", "twii-forecast", "screen-review", "snapshot_button_lists",
    "score-live", "biaoke-postfuse", "undervalue", "recovery-funnel", "narrative-fresh",
)


def _assert_nine_tracks_untouched() -> None:
    src = (ROOT / "main_runner.py").read_text(encoding="utf-8")
    for name in NINE_TRACKS:
        assert name in src


def test_nine_tracks_untouched_and_prod_db_sha(prod_db_sha_before):
    _assert_nine_tracks_untouched()
    if prod_db_sha_before is None:
        pytest.skip("no local prod db")
    assert _sha256(PROD_DB) == prod_db_sha_before


def test_nine_tracks_still_locked_when_prod_db_missing(monkeypatch, tmp_path):
    missing = tmp_path / "wayne_market.db"
    monkeypatch.setattr("test_pr_55e2_intent_ui_sector_fix.PROD_DB", missing)
    assert not missing.exists()
    _assert_nine_tracks_untouched()
