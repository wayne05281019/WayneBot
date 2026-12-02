# -*- coding: utf-8 -*-
"""sample expand audit helpers（非買訊）。"""
from scripts.biaoke_huang_sample_expand_audit import scan_events, stitch_listed_with_emerging


def test_scan_events_short_rejected():
    bars = [
        {"date": f"202501{i:02d}", "open": 10, "high": 11, "low": 9, "close": 10, "volume": 100}
        for i in range(1, 50)
    ]
    sc = scan_events(bars, lookback=250, dedup=5)
    assert sc["ok"] is False
    assert sc["reason"] == "short"


def test_scan_events_emits_with_explode():
    bars = []
    for i in range(200):
        v = 100.0
        if i in (150, 160, 170):
            v = 5000.0
        bars.append(
            {
                "date": f"2025{(i // 28) + 1:02d}{(i % 28) + 1:02d}",
                "open": 50.0,
                "high": 52.0,
                "low": 48.0,
                "close": 50.0,
                "volume": v,
            }
        )
    sc = scan_events(bars, lookback=180, dedup=5)
    assert sc["ok"] is True
    assert sc["funnel"]["vol_hits"] >= sc["funnel"]["emitted"]
    assert sc["funnel"]["emitted"] >= 1


def test_stitch_listed_with_emerging_prefix(tmp_path):
    import sqlite3

    db = tmp_path / "t.db"
    con = sqlite3.connect(str(db))
    con.execute(
        "CREATE TABLE emerging_quotes (date TEXT, stock_id TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, turnover_k REAL)"
    )
    for i, day in enumerate(["20250102", "20250103", "20250201"]):
        con.execute(
            "INSERT INTO emerging_quotes VALUES (?,?,?,?,?,?,?,?)",
            (day, "7856", 10, 11, 9, 10, 100, 1),
        )
    con.commit()
    listed = [
        {
            "date": "20250201",
            "open": 12,
            "high": 13,
            "low": 11,
            "close": 12,
            "volume": 200,
        },
        {
            "date": "20250202",
            "open": 12,
            "high": 13,
            "low": 11,
            "close": 12,
            "volume": 200,
        },
    ]
    out, meta = stitch_listed_with_emerging(con, "7856", listed)
    con.close()
    assert meta["stitched"] is True
    assert meta["prefix_n"] == 2
    assert out[0]["date"] == "20250102"
    assert out[-1]["date"] == "20250202"
