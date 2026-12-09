"""超近窗上60下30：15分合30分；缺分K才退回舊窗。"""

from __future__ import annotations


def test_aggregate_twii15_to_30_pairs():
    from biaoke_level_learn import _aggregate_twii15_to_30

    rows15 = [
        {
            "date": "20261204",
            "ts": "202612040900",
            "open": 100.0,
            "high": 110.0,
            "low": 95.0,
            "close": 105.0,
            "volume": 1.0,
        },
        {
            "date": "20261204",
            "ts": "202612040915",
            "open": 105.0,
            "high": 112.0,
            "low": 100.0,
            "close": 108.0,
            "volume": 2.0,
        },
        {
            "date": "20261204",
            "ts": "202612041330",
            "open": 90.0,
            "high": 91.0,
            "low": 89.0,
            "close": 90.5,
            "volume": 0.5,
        },
    ]
    got = _aggregate_twii15_to_30(rows15)
    assert len(got) == 2
    first = got[0]
    assert first["ts"] == "202612040900"
    assert first["open"] == 100.0
    assert first["close"] == 108.0
    assert first["high"] == 112.0
    assert first["low"] == 95.0
    assert first["from_15n"] == 2
    last = got[1]
    assert last["ts"] == "202612041330"
    assert last["from_15n"] == 1


def test_super_near_points_to_60_30():
    import inspect

    from biaoke_level_learn import (
        _render_twii_micro_60_30_dark,
        _render_twii_super_near_dark,
    )

    src = inspect.getsource(_render_twii_super_near_dark)
    assert "_render_twii_micro_60_30_dark" in src
    body = inspect.getsource(_render_twii_micro_60_30_dark)
    assert "上＝60分K" in body
    assert "30分" in body
    assert "_load_twii30_day_rows" in body
    assert "_paint_odd_calendar_day_bands" in body
    assert "_micro_tf_xticks" in body
    assert "60分軸" in body and "30分軸" in body
    assert 'kind="micro"' in body
    assert "_paint_micro_thin_vol_and_keys" in body
    assert "薄黃帶" in body
    # 超近不准灌完整 dual_zones（下一層灰／青雙軌）
    assert "_paint_window_dual_zones" not in body


def test_micro_attention_keys_cap_two():
    from biaoke_level_learn import _micro_attention_key_levels

    pack = {
        "pred_levels": {
            "tw": [
                {"level": 40828.0, "role": "橫台觀察", "label": "橫台觀察／40828", "tag": ""},
                {"level": 42000.0, "role": "頸線", "label": "頸線約42000", "tag": ""},
                {"level": 45000.0, "role": "觀察", "label": "遠方", "tag": ""},
                {"level": 35000.0, "role": "已破底", "label": "舊", "tag": "已破"},
            ]
        }
    }
    keys = _micro_attention_key_levels(
        pack, y_lo=40000.0, y_hi=42500.0, y_now=41200.0, max_n=2
    )
    assert len(keys) <= 2
    levels = [k[0] for k in keys]
    assert 40828.0 in levels
    assert 35000.0 not in levels


def test_paint_micro_thin_vol_labels_only_top_axis():
    from biaoke_level_learn import _paint_micro_thin_vol_and_keys

    class _Ax:
        def __init__(self):
            self.hspans = []
            self.hlines = []
            self.texts = []

        def axhspan(self, a, b, **kw):
            self.hspans.append((a, b, kw.get("alpha")))

        def axhline(self, y, **kw):
            self.hlines.append(float(y))

        def text(self, *args, **kwargs):
            self.texts.append((args, kwargs))

        def get_yaxis_transform(self):
            return None

    rows = [
        {
            "date": "20261201",
            "ts": "202612011000",
            "open": 41000,
            "high": 41500,
            "low": 40800,
            "close": 41200,
            "volume": 100,
        },
        {
            "date": "20261202",
            "ts": "202612021100",
            "open": 41200,
            "high": 41800,
            "low": 41000,
            "close": 41600,
            "volume": 500,  # max vol → primary
        },
        {
            "date": "20261203",
            "ts": "202612031000",
            "open": 41600,
            "high": 41700,
            "low": 41100,
            "close": 41300,
            "volume": 80,
        },
    ]
    highs = [float(r["high"]) for r in rows]
    lows = [float(r["low"]) for r in rows]
    vols = [float(r["volume"]) for r in rows]
    ax60, ax30 = _Ax(), _Ax()
    pack = {
        "pred_levels": {
            "tw": [
                {"level": 40828.0, "role": "橫台觀察", "label": "盯40828", "tag": ""},
            ]
        }
    }
    out = _paint_micro_thin_vol_and_keys(
        ax60,
        ax30,
        rows60=rows,
        highs60=highs,
        lows60=lows,
        vols60=vols,
        y_now=41300.0,
        pack=pack,
        fp=lambda *_a, **_k: None,
    )
    assert out.get("primary")
    assert len(ax60.hspans) == 1 and len(ax30.hspans) == 1
    assert ax60.hspans[0][2] == 0.14  # thin
    assert ax60.texts  # 標籤只在上軸
    assert not ax30.texts
    assert 40828.0 in ax60.hlines and 40828.0 in ax30.hlines


def test_odd_day_bands_only_odd_calendar():
    from biaoke_level_learn import _paint_odd_calendar_day_bands

    class _Ax:
        def __init__(self):
            self.spans = []

        def axvspan(self, a, b, **kw):
            self.spans.append((a, b, kw.get("facecolor"), kw.get("alpha")))

    rows = [
        {"date": "20261201"},  # odd
        {"date": "20261201"},
        {"date": "20261202"},  # even
        {"date": "20261203"},  # odd
        {"date": "20261204"},  # even
    ]
    ax = _Ax()
    _paint_odd_calendar_day_bands(ax, rows, alpha=0.05)
    assert len(ax.spans) == 2
    assert ax.spans[0][0] == -0.5 and ax.spans[0][1] == 1.5
    assert ax.spans[1][0] == 2.5 and ax.spans[1][1] == 3.5


def test_micro_xticks_30_adds_intraday():
    from biaoke_level_learn import _micro_tf_xticks

    class _Ax:
        def __init__(self):
            self.xticks = None
            self.xlabels = None

        def set_xticks(self, ticks):
            self.xticks = list(ticks)

        def set_xticklabels(self, labs, **_kw):
            self.xlabels = list(labs)

        def get_yticklabels(self):
            return []

    rows = [
        {"date": "20261201", "ts": "202612010900"},
        {"date": "20261201", "ts": "202612011030"},
        {"date": "20261201", "ts": "202612011200"},
        {"date": "20261201", "ts": "202612011330"},
        {"date": "20261202", "ts": "202612020900"},
        {"date": "20261202", "ts": "202612021030"},
        {"date": "20261202", "ts": "202612021200"},
        {"date": "20261202", "ts": "202612021330"},
    ]
    ax60 = _Ax()
    _micro_tf_xticks(ax60, rows, tf="60", fp=lambda *_a, **_k: None)
    ax30 = _Ax()
    _micro_tf_xticks(ax30, rows, tf="30", fp=lambda *_a, **_k: None)
    assert ax60.xticks is not None and ax30.xticks is not None
    assert len(ax30.xticks) > len(ax60.xticks)
    assert any(":" in str(x) for x in (ax30.xlabels or []))


def test_near_drops_eight_wave_inset():
    import inspect

    from biaoke_level_learn import _render_twii_live_dark

    src = inspect.getsource(_render_twii_live_dark)
    assert "近窗・日盤日K＋量" in src
    assert "_paint_eight_wave_inset" not in src
    assert "_near_inset = None" in src


def test_near_title_marks_daily_vol():
    import inspect

    from biaoke_level_learn import _render_twii_live_dark

    src = inspect.getsource(_render_twii_live_dark)
    assert "近窗・日盤日K＋量" in src
