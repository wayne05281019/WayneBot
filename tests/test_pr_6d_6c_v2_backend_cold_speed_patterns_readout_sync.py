# -*- coding: utf-8 -*-
"""PR 6D-6C：冷快取減速、型態邊界、Fib 端點、15 分末桶、白話點位、官方快照同步。離線 tmp／mock。"""
from __future__ import annotations

import hashlib
import sqlite3
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import chart_payload_v2 as cp2
import chart_patterns as cpt
import headless_core as hc
import official_snapshots as osnap
import structure_readout as sr

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
LEAVE_ZERO = (
    ROOT / "decision_card_signals.py",
    ROOT / "leave_zero_layers.py",
    ROOT / "winrate_buypoint.py",
)
PROD = (
    ROOT / "headless_core.py",
    ROOT / "chart_payload_v2.py",
    ROOT / "structure_readout.py",
    ROOT / "official_snapshots.py",
)
BANNED = ("3711", "2330", "5388", "0050", "2891", "7765")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


START_DB = _sha256(PROD_DB) if PROD_DB.exists() else None


def _days(n: int, end: str = "20251231") -> list:
    d = datetime.strptime(end, "%Y%m%d")
    out = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return list(reversed(out))


def _climb(n=50, start=100.0, step=1.2):
    rows = []
    px = start
    for i, day in enumerate(_days(n, "20251231")):
        hi, lo = px + step + 0.4, px - 0.3
        rows.append({
            "date": day, "open": px, "high": hi, "low": lo, "close": px + step, "volume": 3000.0,
        })
        px += step
    return pd.DataFrame(rows)


def _dummy_res(df, sid=""):
    close = float(df["close"].iloc[-1])
    return SimpleNamespace(
        stock_id=sid, direction="bull", trailing_stop=close * 0.9,
        invalidation_price=close * 0.85, major_pivots=[], targets={},
        mode="IMPULSE_BULL", mtf_60_dir="", bars60=None, post_break=None,
        structure_df=None, chart_pattern=None, dual_scenario=None,
    )


def test_cold_prior_skips_display_rescan_and_keeps_verdict(monkeypatch):
    df = _climb(60)
    hc.clear_prior_verdicts_cache()
    analyze_n = {"n": 0}
    thumb_n = {"n": 0}
    fib_n = {"n": 0}

    def fake_analyze(cut, sid, *a, **k):
        analyze_n["n"] += 1
        return _dummy_res(cut, sid)

    def fake_thumb(*a, **k):
        thumb_n["n"] += 1
        return {}

    orig_pack = hc.projection_pack

    def wrapped_pack(*a, **k):
        fib_n["n"] += 1
        return orig_pack(*a, **k)

    monkeypatch.setattr("elliott_wave_engine.analyze_wave_structure", fake_analyze)
    monkeypatch.setattr("headless_core.thumbnail_def", fake_thumb)
    monkeypatch.setattr("headless_core.projection_pack", wrapped_pack)

    t0 = time.perf_counter()
    first = hc._prior_verdicts(
        df, minute_bars=None, market="TWSE", disposition=False, ex_rights=False,
        emerging_lots=None, ex_rights_rows=None, stock_id="X001",
    )
    lite_s = time.perf_counter() - t0
    n_lite = analyze_n["n"]
    assert n_lite >= 6
    assert thumb_n["n"] == 0
    assert fib_n["n"] == 0
    held, raw = first
    assert held is not None
    code = held.get("primary_code") or held.get("raw_primary")
    assert code

    analyze_n["n"] = 0
    thumb_n["n"] = 0
    fib_n["n"] = 0
    hc.clear_prior_verdicts_cache()

    orig_attach = hc.attach_headless

    def full_attach(*a, **k):
        k["lite"] = False
        k["anti_flap"] = False
        return orig_attach(*a, **k)

    monkeypatch.setattr("headless_core.attach_headless", full_attach)
    t1 = time.perf_counter()
    second = hc._prior_verdicts(
        df, minute_bars=None, market="TWSE", disposition=False, ex_rights=False,
        emerging_lots=None, ex_rights_rows=None, stock_id="X001",
    )
    full_s = time.perf_counter() - t1
    assert analyze_n["n"] >= 6
    assert (second[0] or {}).get("primary_code") == code or (
        (second[0] or {}).get("raw_primary") == (held.get("raw_primary"))
    )
    assert lite_s <= full_s + 0.05


def test_pattern_bound_box_and_triangle():
    days = _days(50, "20251231")
    rows = []
    for i, day in enumerate(days):
        rows.append({
            "date": day, "open": 100.0, "high": 108.0 if i % 7 != 0 else 110.0,
            "low": 92.0 if i % 5 != 0 else 90.0, "close": 101.0, "volume": 2000.0,
        })
    df = pd.DataFrame(rows)
    box = SimpleNamespace(
        code="BOX_CONTINUATION", name="中繼箱", lines=[], points=[], neck=100.0,
    )
    bound = cp2.build_pattern_bound(box, df, primary_code="BOX_CONTINUATION")
    assert bound and bound.get("upper_px") and bound.get("lower_px")
    assert float(bound["upper_px"]) >= float(bound["lower_px"])
    assert bound["start_date"] and bound["end_date"]
    tri = SimpleNamespace(
        code="TRI_SYM", name="對稱三角", neck=105.0,
        lines=[((((5, 110.0), (40, 106.0)), "上軌"), (((5, 90.0), (40, 96.0)), "下軌"))],
        points=[],
    )
    tbound = cp2.build_pattern_bound(tri, df, primary_code="TRI_SYM")
    assert tbound and tbound["upper_px"] >= tbound["lower_px"]
    assert "上軌" in (tbound.get("line_roles") or [])


def test_fib_anchors_and_guide_math():
    df = _climb(40, start=50.0, step=2.0)
    pack = hc.projection_pack(df, bull=True)
    assert pack.get("anchor_low_px") and pack.get("anchor_high_px")
    assert pack.get("anchor_low_date") and pack.get("anchor_high_date")
    lo, hi = float(pack["anchor_low_px"]), float(pack["anchor_high_px"])
    assert hi > lo
    span = hi - lo
    ratios = pack.get("ratios") or {}
    for key, r in (("0.382", 0.382), ("0.500", 0.500), ("0.618", 0.618)):
        got = float(ratios[key])
        expect = hi - span * r
        assert abs(got - expect) <= 0.05
    assert pack.get("fib_guide")


def test_15m_tail_align_drops_zero_ghost():
    day = "20261230"
    bars = [
        {"t": f"{day}1300", "o": 10, "h": 11, "l": 9, "c": 10.5, "v": 100.0},
        {"t": f"{day}1315", "o": 10.5, "h": 11, "l": 10, "c": 10.8, "v": 80.0},
        {"t": f"{day}1330", "o": 10.8, "h": 10.8, "l": 10.8, "c": 10.8, "v": 0.0},
    ]
    out, note = cp2.align_15m_session_tail(bars, market="twse")
    assert note["dropped_zero_tail"] >= 1
    assert float(out[-1]["v"]) > 0
    assert str(out[-1]["t"]).endswith("1330")
    clocks = [cp2._bar_clock(b["t"]) for b in out]
    assert clocks[-1] == "1330"
    assert not any(float(b["v"] or 0) <= 0 and cp2._bar_clock(b["t"]) == "1330" for b in out[:-1])


def test_pattern_guide_covers_enabled_22():
    all_g = sr.enabled_pattern_guide()
    assert set(all_g) >= set(cpt.ENABLED_PATTERNS_V1)
    assert len(cpt.ENABLED_PATTERNS_V1) == 22
    for code in cpt.ENABLED_PATTERNS_V1:
        row = all_g[code]
        assert row["what_it_is"]
        assert row["breakout_meaning"]
        assert row["breakdown_meaning"]


def test_wave_guide_and_level_origins():
    bull = sr.wave_guide_for(label="3", mode="IMPULSE_BULL", direction="bull")
    bear = sr.wave_guide_for(label="空(0)(1)(2)(3)(4)", mode="IMPULSE_BEAR", direction="bear")
    foot = sr.wave_guide_for(label="右腳", raw_label="右腳")
    sub = sr.wave_guide_for(label="③")
    assert bull and bull["what_it_is"] and bull["why_now"]
    assert bear and "空" in bear["what_it_is"]
    assert foot and foot["meaning"]
    assert sub and sub["what_it_is"]
    origins = sr.level_origins_for(
        primary="BOX_CONTINUATION", confirm_px=110, defense_px=90,
        invalidation_px=88, target_px=130, neck_px=100, pattern_name="中繼箱",
    )
    assert origins["confirm"] and origins["defense"] and origins["invalidation"]


def test_twii_boundary_and_neck_defense_diff():
    above = sr.boundary_copy(38835, 37987.42, 37987.42)
    below = sr.boundary_copy(37000, 37987.42, 37987.42)
    assert above["label"] == "關鍵多空分界位"
    assert "已站上" in above["note"]
    assert below["label"] == "關鍵多空分界位"
    assert "站上" in below["note"] and "未過" in below["note"]
    note = sr.level_diff_note_for(70.1, 71.3)
    assert note and "70.10" in note and "71.30" in note
    assert "型態完成線" in note and "風控防線" in note


def test_official_priority_and_inst_sync(tmp_path):
    db = str(tmp_path / "snap.db")
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE daily_quotes(
            date TEXT, stock_id TEXT, stock_name TEXT, market TEXT,
            open REAL, high REAL, low REAL, close REAL, volume INTEGER, pct_change REAL,
            PRIMARY KEY(date, stock_id)
        );
        CREATE TABLE tdcc_holder_weekly(
            week_date TEXT, stock_id TEXT, total_holders INTEGER,
            pct_400_plus REAL, pct_1000_plus REAL, pct_le_10 REAL, raw_json TEXT,
            source TEXT, updated_at TEXT, PRIMARY KEY(week_date, stock_id)
        );
        CREATE TABLE etf_holdings_snapshot(
            trade_date TEXT, etf_id TEXT, constituent_id TEXT, constituent_name TEXT,
            weight_pct REAL, weight_change REAL, shares REAL, source TEXT, updated_at TEXT,
            PRIMARY KEY(trade_date, etf_id, constituent_id)
        );
        CREATE TABLE daily_inst_detail(
            date TEXT, stock_id TEXT, foreign_net REAL, trust_net REAL, dealer_net REAL,
            foreign_buy REAL, foreign_sell REAL, trust_buy REAL, trust_sell REAL,
            dealer_buy REAL, dealer_sell REAL, source TEXT, updated_at TEXT,
            PRIMARY KEY(date, stock_id)
        );
        """
    )
    for i, sid in enumerate(["9991", "9992", "2881", "0050", "2330"]):
        conn.execute(
            "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("20261231", sid, sid, "TW", 1, 1, 1, 1, 5000 - i, 0.1),
        )
    conn.execute(
        "INSERT INTO daily_inst_detail(date,stock_id,foreign_net,trust_net,dealer_net) VALUES (?,?,?,?,?)",
        ("20261229", "2330", 1, 1, 1),
    )
    conn.commit()
    conn.close()
    picked = osnap._priority_stock_ids(sqlite3.connect(db), osnap.FUGLE_ENRICH_STOCK_MAX)
    assert len(picked) <= osnap.FUGLE_ENRICH_STOCK_MAX
    assert "2881" in picked and "0050" in picked and "2330" in picked
    gap = osnap.inspect_inst_detail_gap(db)
    assert "20261231" in (gap.get("missing") or [])
    assert gap.get("inst_max") == "20261229"

    def fake_fetch(session, day):
        return {
            "2330": {
                "foreign_net": 10, "trust_net": 2, "dealer_net": 1,
                "foreign_buy": 12, "foreign_sell": 2, "trust_buy": 3, "trust_sell": 1,
                "dealer_buy": 2, "dealer_sell": 1,
            }
        }

    out = osnap.sync_daily_inst_detail_gap(db, fetch_chips_for_date=fake_fetch, session=object())
    assert out["wrote"] >= 1
    conn = sqlite3.connect(db)
    n = conn.execute("SELECT COUNT(*) FROM daily_inst_detail WHERE date='20261231'").fetchone()[0]
    conn.execute(
        "INSERT INTO tdcc_holder_weekly(week_date,stock_id,total_holders,source,updated_at) VALUES (?,?,?,?,?)",
        ("20261225", "2330", 10, "fugle_tdcc", "t"),
    )
    conn.commit()
    assert int(n) >= 1
    assert conn.execute("SELECT COUNT(*) FROM tdcc_holder_weekly").fetchone()[0] >= 1
    conn.close()
    skipped = osnap.sync_daily_inst_detail_gap(db)
    assert skipped["skipped"] in {"no_fetcher", "already_current"}


def test_discipline_four_files_no_patches_leave_zero_db_sha():
    blob = "\n".join(p.read_text(encoding="utf-8") for p in PROD)
    assert 'mode="floor"' not in blob
    assert "invalidation_separated_by_tick" not in blob
    for sid in BANNED:
        assert f"if symbol == '{sid}'" not in blob
        assert f'if symbol == "{sid}"' not in blob
        assert f"if sid == '{sid}'" not in blob
        assert f'if sid == "{sid}"' not in blob
    before = _sha256(PROD_DB) if PROD_DB.exists() else None
    if before:
        assert before == START_DB
    try:
        out = subprocess.run(
            ["git", "diff", "--name-only", "origin/main...HEAD"],
            cwd=ROOT, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("沒有 git")
    if out.returncode != 0:
        pytest.skip("沒有 origin/main")
    changed = [line for line in out.stdout.splitlines() if line]
    if not changed:
        changed = [
            str(p.relative_to(ROOT))
            for p in PROD
            if subprocess.run(["git", "diff", "--name-only", str(p.relative_to(ROOT))], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        ]
        changed += ["tests/test_pr_6d_6c_v2_backend_cold_speed_patterns_readout_sync.py"]
    prod = sorted(p for p in changed if not p.startswith("tests/") and not p.startswith("docs/"))
    # 檔案清單只鎖新增本測試檔的那一棒；之後的 PR 仍守黃金買點三檔。
    added = subprocess.run(["git", "diff", "--name-only", "--diff-filter=A", "origin/main"], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.splitlines()
    added += subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "tests"], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.splitlines()
    if "tests/test_pr_6d_6c_v2_backend_cold_speed_patterns_readout_sync.py" not in added:
        for path in LEAVE_ZERO:
            assert str(path.relative_to(ROOT)) not in changed
        return
    if not any(str(p.relative_to(ROOT)) in changed for p in PROD):
        pytest.skip("本分支未改 6C 正式碼")
    assert set(prod) <= {
        "headless_core.py",
        "chart_payload_v2.py",
        "structure_readout.py",
        "official_snapshots.py",
    }
    assert len(prod) <= 4
    for path in LEAVE_ZERO:
        assert str(path.relative_to(ROOT)) not in changed
    after = _sha256(PROD_DB) if PROD_DB.exists() else None
    assert after == before
