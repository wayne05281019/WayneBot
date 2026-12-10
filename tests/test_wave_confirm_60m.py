from datetime import date, timedelta

import pandas as pd

import wave_confirm_60m as wc
from elliott_wave_engine import analyze_wave_structure, fmt_px

_HOURS = ("0900", "1000", "1100", "1200", "1300")


def _days(n):
    d, out = date(2026, 9, 1), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d += timedelta(days=1)
    return out


def _path(points):
    """[(價, 根數), ...] 線性內插成 60分K 收盤路徑。"""
    out = [float(points[0][0])]
    for (a, _), (b, k) in zip(points, points[1:]):
        out += [a + (b - a) * (i + 1) / k for i in range(k)]
    return out


def _bars_and_daily(points):
    px = _path(points)
    px += [px[-1]] * (-len(px) % 5)
    days = _days(len(px) // 5)
    bars = []
    for i, c in enumerate(px):
        prev = px[i - 1] if i else c
        bars.append({
            "t": days[i // 5] + _HOURS[i % 5], "o": prev, "h": max(prev, c), "l": min(prev, c), "c": c, "v": 100.0,
        })
    rows = []
    for d in range(len(days)):
        seg = bars[d * 5 : d * 5 + 5]
        rows.append({
            "date": pd.Timestamp(days[d]), "open": seg[0]["o"], "high": max(b["h"] for b in seg),
            "low": min(b["l"] for b in seg), "close": seg[-1]["c"], "volume": 1000.0,
        })
    return bars, pd.DataFrame(rows)


def _sanda():
    lead = [(1300, 1)] + [(1300 + (40 if i % 2 else -40), 6) for i in range(36)]
    return lead + [
        (1065, 10), (1585, 25), (1105, 15),
        (1385, 5), (1250, 4), (1785, 12), (1695, 3), (1845, 4),
        (1595, 4), (1795, 4), (1435, 8), (1630, 4), (1555, 3),
    ]


def test_clean_60m_merges_closing_auction_and_rounds():
    raw = [
        {"t": "202612101300", "o": 36.5499999, "h": 36.8, "l": 36.4, "c": 36.55, "v": 10},
        {"t": "202612101330", "o": 36.6, "h": 36.6, "l": 36.6, "c": 36.6, "v": 0},
    ]
    out = wc.clean_60m(raw)
    assert len(out) == 1
    assert out[0]["o"] == 36.55 and out[0]["c"] == 36.6


def test_zigzag_alternates_kinds():
    bars, _ = _bars_and_daily([(100, 1), (120, 10), (105, 8), (130, 10), (118, 6)])
    pv = wc.zigzag(bars, 0.03)
    kinds = [k for _, _, k in pv]
    assert all(a != b for a, b in zip(kinds, kinds[1:]))
    assert max(p for _, p, _ in pv) == 130


def test_find_five_up_respects_overlap_rule():
    bars, _ = _bars_and_daily([(1105, 1), (1385, 5), (1250, 4), (1785, 12), (1695, 3), (1845, 4)])
    five = wc.find_five_up(bars)
    assert five is not None
    prices = [round(p) for _, p in five]
    assert prices == [1105, 1385, 1250, 1785, 1695, 1845]
    assert prices[4] > prices[1]


def test_promote_major_wave2_from_box_with_60m_five_waves():
    from types import SimpleNamespace

    bars, df = _bars_and_daily(_sanda())
    res = wc.promote_major_wave2(SimpleNamespace(mode="FALLBACK_FIB_BOX"), df, bars, fmt_px)
    assert res is not None and res.mode == "MAJOR_WAVE2_PULLBACK"
    assert res.defense_level == (1435.0, "大(2)低點")
    assert res.targets["轉強確認"] == 1630.0 and res.invalidation_price == 1105.0
    txt = "\n".join(res.stage_lines + res.flip_lines)
    assert "大一級第 1 浪" in txt and "內部五波走完" in txt
    assert "浪4不得與浪1重疊" in txt and "1585.0" in txt
    assert "買進" not in txt and "加碼" not in txt
    assert [lab for lab, _ in res.all_leg_reports[0].sub_waves] == ["2-a", "2-b", "2-c"]
    assert wc.promote_major_wave2(SimpleNamespace(mode="IMPULSE_BULL"), df, bars, fmt_px) is None


def test_plan_uses_wave2_low_as_defense():
    from types import SimpleNamespace

    import wave_plan_v7 as wp

    bars, df = _bars_and_daily(_sanda())
    res = wc.promote_major_wave2(SimpleNamespace(mode="FALLBACK_FIB_BOX"), df, bars, fmt_px)
    wp.apply_v7(res, df)
    assert res.plan is not None and res.plan.trail_stop == 1435.0


def test_analyze_without_60m_bars_has_no_defense_override():
    _, df = _bars_and_daily(_sanda())
    res = analyze_wave_structure(df, "T3491", "測試")
    assert res.defense_level is None and res.bars60 == []
