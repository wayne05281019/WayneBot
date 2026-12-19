# -*- coding: utf-8 -*-
"""Phase 3：反未來函數、冪等落盤、配額與計分。合成資料，不讀正式庫。"""
from __future__ import annotations

import pandas as pd

from phase3_eval import (
    balanced_pick,
    baseline_levels,
    classify_quota,
    negative_prices,
    recommend_shadow,
    score_snapshot,
    slice_frame,
    unexplained_flip,
    upsert_snapshots,
)


def _frame(n=80, start=100.0, step=0.4):
    rows = []
    px = start
    for i in range(n):
        px = start + i * step
        rows.append({
            "date": f"2024{(i // 28) + 1:02d}{(i % 28) + 1:02d}",
            "open": px, "high": px + 1, "low": px - 1, "close": px, "volume": 1000 + i,
        })
    return pd.DataFrame(rows)


def test_slice_ignores_bars_after_as_of():
    df = _frame()
    as_of = df["date"].iloc[50]
    cut = slice_frame(df, as_of)
    mutated = df.copy()
    mutated.loc[51:, "close"] = 9999
    mutated.loc[51:, "high"] = 9999
    again = slice_frame(mutated, as_of)
    assert list(cut["close"]) == list(again["close"])
    assert float(again["close"].iloc[-1]) != 9999
    assert baseline_levels(cut) == baseline_levels(again)


def test_upsert_is_idempotent(tmp_path):
    path = tmp_path / "snapshots.jsonl"
    row = {"as_of": "20261217", "symbol": "2330", "written_before_peek": True, "close": 2090}
    upsert_snapshots(path, [row])
    upsert_snapshots(path, [{**row, "close": 2090}])
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 1
    assert "written_before_peek" in lines[0]


def test_baseline_score_and_no_negative_target():
    df = _frame()
    base = baseline_levels(df)
    assert base["defense"] == base["close"] * 0.92
    assert base["high20"] >= base["low20"]
    fut = df.iloc[60:80].reset_index(drop=True)
    scored = score_snapshot({"as_of": "20240101", "symbol": "2330", "close": float(df["close"].iloc[59]), "direction": "bull", "defense": base["defense"], "baseline": base}, fut)
    assert scored["horizon_bars"] == 20
    assert scored["engine"]["20"]["mfe"] is not None
    assert negative_prices([10, 0, -1, 3.5]) == [0.0, -1.0]


def test_quota_pick_and_anti_flap():
    rows = []
    for quota in ("bull", "bear", "chop", "reversal", "exception"):
        for year in ("2022", "2024"):
            for i in range(4):
                rows.append({"symbol": "2330", "as_of": f"{year}06{i+1:02d}", "quota": quota})
    picked = balanced_pick(rows, 4)
    counts = {q: sum(1 for r in picked if r["quota"] == q) for q in ("bull", "bear", "chop", "reversal", "exception")}
    assert counts == {q: 4 for q in counts}
    assert {r["as_of"][:4] for r in picked} >= {"2022", "2024"}
    assert classify_quota(_frame(step=0.8), exception=False) == "bull"
    assert unexplained_flip("A", "B", 100, 100.5, 90) is True
    assert unexplained_flip("A", "B", 100, 104, 90) is False
    assert unexplained_flip("A", "A", 100, 100.2, 90) is False


def test_shadow_drop_requires_eight_samples():
    thin = recommend_shadow({"CUP_HANDLE": {"n": 5, "false_positive_rate": 0.8}})
    assert "CUP_HANDLE" not in thin["drop"]
    assert "CUP_HANDLE" in thin["keep_shadow"]
    ready = recommend_shadow({"CUP_HANDLE": {"n": 8, "false_positive_rate": 0.8}})
    assert "CUP_HANDLE" in ready["drop"]
