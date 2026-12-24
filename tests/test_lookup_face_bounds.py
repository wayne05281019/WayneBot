# -*- coding: utf-8 -*-
"""表頭走廊：圓圈垂直間距、成交量整數刻度、文字不得裁出圖框。"""
import os

import pytest


def test_spread_ys_keeps_gap():
    from lookup_capsule import spread_ys

    placed = spread_ys([682, 677, 673.6, 729, 867], 300, 1000, 0.07)
    gap = (1000 - 300) * 0.07
    ordered = sorted(placed)
    for a, b in zip(ordered, ordered[1:]):
        assert b - a >= gap - 1e-6
    assert min(placed) >= 300 - 1e-6
    assert max(placed) <= 1000 + 1e-6


def test_volume_ticks_are_friendly_integers():
    from lookup_capsule import friendly_vol_ylim

    _lo, top, ticks = friendly_vol_ylim(4340)
    assert ticks[0] == 0
    assert ticks[-1] <= top + 1e-6
    assert 1500 in ticks and 3000 in ticks and 4500 in ticks
    assert all(abs(t - round(t)) < 1e-6 for t in ticks)
    for banned in (8295, 3687, 2074):
        assert banned not in ticks


def _overflow(fig, pad=4):
    fig.canvas.draw()
    w = float(fig.bbox.width)
    h = float(fig.bbox.height)
    bad = []
    arts = list(fig.texts)
    for ax in fig.axes:
        arts.extend(list(ax.texts))
    for t in arts:
        if not t.get_visible():
            continue
        bb = t.get_window_extent()
        if bb.width <= 0 and bb.height <= 0:
            continue
        if bb.x0 < -pad or bb.y0 < -pad or bb.x1 > w + pad or bb.y1 > h + pad:
            bad.append(str(t.get_text() or "")[:40])
    return bad


def _circle_hits(fig):
    fig.canvas.draw()
    boxes = []
    for ax in fig.axes:
        for t in ax.texts:
            s = str(t.get_text() or "").strip()
            if s in list("123456"):
                boxes.append(t.get_window_extent())
    hits = []
    for i, a in enumerate(boxes):
        for b in boxes[i + 1 :]:
            if a.overlaps(b):
                hits.append((i, a, b))
    return hits


@pytest.mark.production_db
def test_nav_7717_text_inside_and_circles_apart(tmp_path, monkeypatch):
    from wayne_navigator import generate_chart

    db = "data/wayne_market.db"
    out = str(tmp_path / "nav.png")
    import matplotlib.pyplot as plt
    import wayne_navigator as wn

    found = {}
    real = plt.Figure.savefig
    memo_get = wn._lookup_render_memo_get

    def _wrap(self, *args, **kwargs):
        self.canvas.draw()
        found["overflow"] = _overflow(self)
        found["hits"] = _circle_hits(self)
        return real(self, *args, **kwargs)

    # 只替這次版面檢查強制重畫，後續暖路徑仍須讀到真正的快取。
    with monkeypatch.context() as patch:
        patch.setattr(wn, "_lookup_render_memo_get", lambda *a, **k: "")
        patch.setattr(plt.Figure, "savefig", _wrap)
        path = generate_chart("7717", "萊德光電-KY", db, out)
    assert wn._lookup_render_memo_get is memo_get
    assert path and os.path.getsize(path) > 1000
    assert "overflow" in found
    assert not found.get("overflow"), found.get("overflow")
    assert not found.get("hits")
