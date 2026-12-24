# -*- coding: utf-8 -*-
"""P35D10：跌停鎖死不得維持多方急漲、V_TOP 失效距上限、主判與五浪來源同步。"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from headless_core import parabolic_run_hit
from single_verdict import resolve_single_verdict
from structure_readout import _max_sep_pct, separate_defense
from terminal_v2_api import build_presentation_model
from wave_core_guard import _limit_pair, naked_k_classify

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD = ("single_verdict.py", "structure_readout.py", "terminal_v2_api.py", "chart_audit.py")
# 檔數白名單只屬於 P35D10 當次提交；後續 PR 的 HEAD 不准再拿來誤殺。
_P35D10_HEADS = frozenset(
    {
        "e53d1b7574ae6582ffc8137a6083304776c7b91d",
        "c6e2efe8e9db28cc7aa8b6594f4a7d18cd9fad01",
        "882c1ff90dcb8d5fc1ab7be413a1ffc099eb05ba",
    }
)


def _head_is_p35d10() -> bool:
    sha = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True
    ).strip()
    last = subprocess.check_output(
        ["git", "-C", str(ROOT), "log", "-1", "--no-merges", "--format=%H"],
        text=True,
    ).strip()
    return sha in _P35D10_HEADS or last in _P35D10_HEADS


def _res(**over):
    base = dict(
        structure_role="UNSET",
        c_follow="",
        major_pivots=[],
        targets={},
        mode="FALLBACK",
        invalidation_price=100.0,
        post_break={},
        mtf_60_dir=None,
        bars60=None,
    )
    base.update(over)
    return SimpleNamespace(**base)


def _scan(primary=None):
    return {"primary": primary, "alternatives": [], "elim_rows": []}


def _climb_rows(n: int = 24, start: float = 100.0, step: float = 5.0):
    rows = []
    px = start
    for i in range(n):
        rows.append({
            "date": f"202603{(i % 27) + 1:02d}",
            "open": px,
            "high": px + 0.4,
            "low": px - 0.2,
            "close": px + 0.2,
            "volume": 2000.0,
        })
        px += step
    return rows


def _verdict(df, nonwave="PARABOLIC_RUN", prev=None, scan=None, **levels):
    close = float(df["close"].iloc[-1])
    return resolve_single_verdict(
        _res(),
        df,
        scan or _scan(),
        nonwave,
        defense=levels.get("defense", close * 0.92),
        invalidation=levels.get("invalidation", close * 0.88),
        prev=prev,
        market="TWSE",
    )


def test_locked_dn_drops_parabolic_run_and_cools_next_day():
    rows = _climb_rows()
    prev_close = float(rows[-1]["close"])
    _, dn = _limit_pair(prev_close)
    rows.append({
        "date": "20260401",
        "open": dn,
        "high": dn,
        "low": dn,
        "close": dn,
        "volume": 8000.0,
    })
    locked = pd.DataFrame(rows)
    assert naked_k_classify(locked, -1)["code"] == "locked_dn"
    assert parabolic_run_hit(locked) is True
    got = _verdict(locked)
    assert got["primary_code"] != "PARABOLIC_RUN"
    assert got["primary_name_zh"] != "高乖離急漲"
    assert "高乖離急漲" not in str(got.get("summary_1line") or "")
    assert got["launch_allowed"] is False

    last = float(locked["close"].iloc[-1])
    cool_rows = locked.to_dict("records")
    for i in range(21):
        cool_rows.append({
            "date": f"202605{(i % 27) + 1:02d}",
            "open": last,
            "high": last + 0.3,
            "low": last - 0.2,
            "close": last + 0.05,
            "volume": 1500.0,
        })
    cooled = pd.DataFrame(cool_rows)
    assert parabolic_run_hit(cooled) is False
    assert naked_k_classify(cooled, -1)["code"] != "locked_dn"
    after = _verdict(cooled, nonwave="NO_CLEAR_STRUCTURE", prev=got)
    assert after["primary_code"] != "PARABOLIC_RUN"
    assert after.get("hold_reason") != "await_second_day" or after["primary_code"] != "PARABOLIC_RUN"


def test_v_top_far_invalidation_is_capped_or_same_as_defense():
    close = 288.5
    rows = []
    for i in range(60):
        rows.append({
            "date": f"202610{(i % 27) + 1:02d}",
            "open": close,
            "high": close + 1.5,
            "low": close - 1.2,
            "close": close,
            "volume": 4000.0,
        })
    df = pd.DataFrame(rows)
    df.loc[8, ["high", "low", "open", "close"]] = (497.5, 480.0, 490.0, 488.0)
    defense, invalidation, note = separate_defense(
        df, 350.5, 497.5, bull=False, market="TWSE", primary_code="V_TOP",
    )
    assert defense == 350.5
    assert invalidation != 497.5
    assert float(invalidation) <= close * 1.25 + 1e-9
    assert (float(invalidation) / close - 1.0) < 0.70
    max_sep = _max_sep_pct(df, close)
    if note == "defense_equals_invalidation_same_structure":
        assert invalidation == defense
    else:
        assert note == "invalidation_raised_to_swing_high"
        assert defense < float(invalidation) <= close * 1.25 + 1e-9
        assert (float(invalidation) - defense) / defense <= max_sep + 1e-12

    pattern = {
        "code": "V_TOP",
        "direction": "bear",
        "tier": "core_v1",
        "confirmed": True,
        "price_confirmed": True,
        "defense_level": 350.5,
        "invalidation_level": 497.5,
        "neckline": 350.5,
    }
    verdict = _verdict(
        df, nonwave="NO_CLEAR_STRUCTURE", scan=_scan(pattern),
        defense=350.5, invalidation=497.5,
    )
    assert verdict["invalidation_px"] != 497.5
    assert float(verdict["invalidation_px"]) <= close * 1.25 + 1e-9
    assert (float(verdict["invalidation_px"]) / close - 1.0) < 0.70


def test_presentation_syncs_abc_bounce_with_wave4_source():
    from test_phase4a_terminal_v2 import _payload

    payload = _payload(
        verdict={
            "primary_code": "BOTTOM_ABC_BOUNCE",
            "primary_name_zh": "底部 A-B-C 反彈",
            "direction": "bull",
            "launch_allowed": False,
            "match_status": "open",
        },
        levels={"defense_px": 69.3, "invalidation_px": 60.0, "confirm_px": None, "targets": []},
        support_ladder=[{
            "price": 69.3,
            "label": "主浪錨點 (4)測底",
            "source": "wave_anchor",
            "role": "wave_anchor",
            "date": "20261218",
        }],
    )
    pm = build_presentation_model(payload)
    blob = json.dumps(pm, ensure_ascii=False)
    why = json.dumps(pm["why_chain"], ensure_ascii=False)
    assert "底部三段反彈" in why
    assert "第4浪測底" in why
    assert "分層並列" in why
    assert "BOTTOM_ABC_BOUNCE" not in why
    assert "機率" not in blob and "勝率" not in blob
    notes = [str(r.get("note") or "") for r in pm["three_lines"]["rows"]]
    assert any("第4浪測底" in n for n in notes)


def test_head_commit_files_have_no_symbol_or_tick_patches():
    if _head_is_p35d10():
        listed = subprocess.check_output(
            ["git", "-C", str(ROOT), "log", "-1", "--no-merges", "--name-only", "--pretty=format:"],
            text=True,
        )
        names = [ln.strip() for ln in listed.splitlines() if ln.strip()]
        prod = [n for n in names if n.endswith(".py") and not n.startswith("tests/")]
        # CI 的 PR checkout 常是 merge commit；git show HEAD 會倒出整棵樹。檔數異常就改核鎖定白名單。
        if len(names) > 12:
            prod = list(PROD)
        elif prod:
            assert set(prod) <= set(PROD)
            assert len(prod) <= 4
    for rel in PROD:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "invalidation_separated_by_tick" not in text
        assert 'mode="floor"' not in text
        assert not re.search(r"if\s+(sid|symbol|stock_id)\s*==", text)
        for code in ("8996", "2408", "8374"):
            assert f'"{code}"' not in text and f"'{code}'" not in text
