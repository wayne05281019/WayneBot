# -*- coding: utf-8 -*-
"""ew-v7 加權三窗：超近 60/30 時間不重疊、短波段連線、八浪縮圖事件觸發、遠窗連動條件。"""
import matplotlib

matplotlib.use("Agg")

import biaoke_level_learn as bl


def _rows(days, per_day):
    out = []
    for d in days:
        for k in range(per_day):
            out.append({"date": d, "ts": f"{d}{900 + k * 100:04d}", "open": 1, "high": 2, "low": 0.5, "close": 1})
    return out


def test_micro_windows_do_not_overlap():
    days = [f"202612{d:02d}" for d in (1, 2, 3, 4, 7, 8, 9, 10)]
    w60, w30 = bl._micro_split_windows(_rows(days, 5), _rows(days, 9))
    d60 = {r["date"] for r in w60}
    d30 = {r["date"] for r in w30}
    assert d30 == {"20261209", "20261210"}
    assert d60 == {"20261201", "20261202", "20261203", "20261204", "20261207", "20261208"}
    assert not d60 & d30
    assert max(d60) < min(d30)


def test_short_swing_pivots_alternate_and_skip_noise():
    highs = [100, 101, 103, 102, 99, 97, 98, 101, 104, 103]
    lows = [h - 1 for h in highs]
    pv = bl._short_swing_pivots(highs, lows, pct=0.02)
    kinds = [p[2] for p in pv]
    assert all(a != b for a, b in zip(kinds, kinds[1:]))
    assert (2, 103.0, "H") in pv and (5, 96.0, "L") in pv


def test_wave8_inset_shows_only_on_state_change(tmp_path, monkeypatch):
    db = str(tmp_path / "x.db")
    monkeypatch.delenv("WAYNE_WAVE8_THUMB", raising=False)
    assert bl.wave8_inset_should_show(db, "w8:C", as_of="20261210") is True
    assert bl.wave8_inset_should_show(db, "w8:C", as_of="20261210") is True
    assert bl.wave8_inset_should_show(db, "w8:C", as_of="20261211") is False
    assert bl.wave8_inset_should_show(db, "c9:C-8", as_of="20261211") is True
    monkeypatch.setenv("WAYNE_WAVE8_THUMB", "off")
    assert bl.wave8_inset_should_show(db, "w8:new", as_of="20261212") is False
    monkeypatch.setenv("WAYNE_WAVE8_THUMB", "on")
    assert bl.wave8_inset_should_show(db, "c9:C-8", as_of="20261215") is True


def test_far_linkage_lines_use_existing_levels_only():
    out = bl._far_linkage_lines(
        tw_r1=39767.0, tw_s1=37837.0,
        sox_now=9228.0, sox_sup=8997.0, sox_res=9838.0,
        tx_now=38722.0, tx_sup=37730.0, tx_res=None,
    )
    assert out["sox"] == "費半連動加權（現 9,228）｜收站上 9,838 → 加權挑戰 39,767；收破 8,997 → 加權先防 37,837"
    assert out["tx"] == "夜盤連動加權（現 38,722）｜收破 37,730 → 加權先防 37,837"
    assert bl._far_linkage_lines(tw_r1=None, tw_s1=None, sox_now=1, sox_sup=1, sox_res=2,
                                 tx_now=None, tx_sup=None, tx_res=None) == {}


def test_nudge_moves_text_out_from_under_stamp():
    import matplotlib.pyplot as plt
    from matplotlib.offsetbox import AnchoredOffsetbox, TextArea

    fig, ax = plt.subplots(figsize=(6, 4), dpi=100)
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 10)
    box = AnchoredOffsetbox(loc="upper left", child=TextArea("STAMP STAMP STAMP"), frameon=True)
    box.set_zorder(40)
    ax.add_artist(box)
    t = ax.text(0.5, 9.6, "hidden", va="top")
    assert bl._nudge_ax_texts_off_stamp(fig, ax) == 1
    fig.canvas.draw()
    rend = fig.canvas.get_renderer()
    assert not t.get_window_extent(rend).overlaps(box.get_window_extent(rend))
    plt.close(fig)
