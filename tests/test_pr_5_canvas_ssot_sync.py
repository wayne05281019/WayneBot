# -*- coding: utf-8 -*-
"""PR 5-CANVAS：畫布讀欄對齊 telegram_ssot。零 PNG 落盤。"""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from chart_audit import painted_badge
from conftest import require_production_db
import portrait_chart_v2 as pcv2
import scenario_forecast_chart as sfc

pytestmark = pytest.mark.smoke

ROOT = Path(__file__).resolve().parents[1]
AS_OF = "20261224"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stub(mode: str = "CHART_PATTERN") -> SimpleNamespace:
    return SimpleNamespace(
        mode=mode,
        single_verdict={"direction": "bull"},
        plan=SimpleNamespace(trail_stop=120.0),
        invalidation_price=1.0,
        targets={"舊目標": 999.0},
        face={},
        dual_scenario=SimpleNamespace(
            enabled=True,
            primary=SimpleNamespace(rising=True, target_prices=[412.0], label="舊"),
            alternate=SimpleNamespace(rising=False, target_prices=[255.5]),
        ),
        scenario_view=SimpleNamespace(defense=120.0),
    )


def _src(mod) -> str:
    return Path(mod.__file__).read_text(encoding="utf-8")


def test_anti_patch_two_prod_files():
    blob = _src(pcv2) + "\n" + _src(sfc)
    assert "if symbol ==" not in blob
    assert "if sid ==" not in blob
    assert 'mode="floor"' not in blob
    assert "invalidation_separated_by_tick" not in blob


def test_dynamic_db_sha256_readonly(tmp_path):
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


def test_apply_ssot_never_rewrites_mode_when_frozen():
    res = _stub("CHART_PATTERN")
    bundle = {
        "primary_code": "LIQUIDITY_FROZEN",
        "primary_name_zh": "流動性凍結",
        "defense_px": 29.35,
        "invalidation_px": 29.35,
        "targets": [],
        "meta": {"is_liquidity_frozen": True},
    }
    pcv2.apply_ssot_to_wave_result(res, bundle)
    assert res.mode == "CHART_PATTERN"
    assert res.mode != "LIQUIDITY_FROZEN"
    assert res.invalidation_price == 29.35
    assert res.plan.trail_stop == 29.35
    assert res.targets == {}
    assert res.face["badge_override"][0] == "流動性凍結"
    badge = painted_badge(res)
    assert badge and badge[0]
    assert "流動性凍結" in str(badge[0])


def test_apply_ssot_nonfrozen_writes_canvas_fields():
    res = _stub("IMPULSE_BULL")
    bundle = {
        "direction": "bear",
        "primary_code": "V_TOP",
        "defense_px": 142.0,
        "invalidation_px": 143.5,
        "confirm_px": 120.0,
        "targets": [{"ratio": 0.618, "target_px": 104.5, "status": "open"}],
        "meta": {"is_liquidity_frozen": False},
    }
    pcv2.apply_ssot_to_wave_result(res, bundle)
    got = pcv2.aligned_canvas_prices(res)
    assert res.mode == "IMPULSE_BULL"
    assert got["defense_px"] == 142.0
    assert got["invalidation_px"] == 143.5
    assert got["targets"]
    assert 104.5 in got["targets"].values()
    assert res.scenario_view.defense == 142.0
    assert res.dual_scenario.primary.target_prices == [104.5]


def test_key_levels_prefers_ssot_and_drops_empty_targets():
    ax = SimpleNamespace(_wayne_target=(255.5, "舊", "#FB923C"), _wayne_ssot={
        "defense_px": 308.5,
        "invalidation_px": 322.0,
        "targets": [],
    })
    levels = [(412.0, "失效線 412.0", getattr(sfc, "_INV_COL", "#ef4444"))]
    out = sfc._key_levels(ax, levels, 255.5)
    assert out
    assert abs(out[0][0] - 308.5) < 1e-9
    assert "防守" in out[0][1]
    assert all("目標" not in str(row[1]) for row in out)


@pytest.mark.production_db
def test_six_symbols_canvas_matches_ssot():
    db = require_production_db()
    expect = {
        "3019": (142.0, 143.5, False),
        "2395": (785.0, 754.0, False),
        "2408": (308.5, 322.0, False),
        "5009": (30.85, 31.05, False),
        "6263": (195.5, 173.0, False),
        "1260": (29.35, 29.35, True),
    }
    empty_tgt = {"6263", "1260"}
    for sid, (defense, inval, frozen) in expect.items():
        bundle = pcv2.build_telegram_ssot_bundle(sid, db_path=db, as_of=AS_OF, mode="close")
        res = _stub("CHART_PATTERN")
        pcv2.apply_ssot_to_wave_result(res, bundle)
        got = pcv2.aligned_canvas_prices(res)
        assert res.mode == "CHART_PATTERN"
        assert res.mode != "LIQUIDITY_FROZEN"
        assert got["defense_px"] == defense
        assert got["invalidation_px"] == inval
        assert got["ssot_defense"] == defense
        assert got["ssot_invalidation"] == inval
        if sid in empty_tgt:
            assert got["targets"] == {}
            assert list(bundle.get("targets") or []) == []
        else:
            assert len(got["targets"]) == len(list(bundle.get("targets") or []))
        if frozen:
            assert got["frozen"] is True
            assert got["badge_override"] and got["badge_override"][0] == "流動性凍結"
            badge = painted_badge(res)
            assert badge and badge[0]


@pytest.mark.production_db
def test_live_db_sha256_unchanged():
    db = Path(require_production_db())
    before = _sha(db)
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        con.execute(
            "SELECT date FROM daily_quotes WHERE stock_id=? AND date=? LIMIT 1",
            ("2330", AS_OF),
        ).fetchone()
    finally:
        con.close()
    after = _sha(db)
    assert len(before) == 64 and after == before
