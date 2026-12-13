from __future__ import annotations

import sqlite3
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from elliott_wave_engine import _ensure_cjk_font, analyze_wave_structure
from industry_fine import save_fine_industry
from scenario_forecast_chart import _paint_industry_tags, industry_tags_for, render_scenario_layout
from universe import ensure_universe_table


def _db(tmp_path: Path) -> str:
    db = str(tmp_path / "t.db")
    ensure_universe_table(db)
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO stock_universe(stock_id, stock_name, market_type, asset_type, industry, updated_at) VALUES (?,?,?,?,?,?)",
        [
            ("5274", "信驊", "TPEX", "STOCK", "半導體業", "2026-12-10"),
            ("7853", "政美應用", "EMERGING", "STOCK", "半導體業", "2026-12-10"),
            ("9999", "無標", "TWSE", "STOCK", "", "2026-12-10"),
        ],
    )
    conn.commit()
    conn.close()
    save_fine_industry(db, {"stock_id": "5274", "chain": "電子上游-IC-設計", "tags": ["電子上游", "IC", "設計"]})
    return db


def test_tags_fine_chain_then_official_then_empty(tmp_path: Path):
    db = _db(tmp_path)
    assert industry_tags_for("5274", db) == ["電子上游", "IC", "設計"]
    assert industry_tags_for("7853", db) == ["半導體業"]
    assert industry_tags_for("9999", db) == []
    assert industry_tags_for("", db) == []


def _ext(fig, t):
    r = fig.canvas.get_renderer()
    e = t.get_window_extent(r)
    pad = 0.32 * t.get_fontsize() * fig.dpi / 72
    return e.from_extents(e.x0 - pad, e.y0 - pad, e.x1 + pad, e.y1 + pad)


def _header(title: str):
    _ensure_cjk_font()
    fig = plt.figure(figsize=(16, 9), dpi=160)
    t = fig.text(0.055, 0.945, title, fontsize=17, fontweight="bold")
    foot = fig.text(0.985, 0.945, "滾動推論・非買訊", fontsize=10.5, ha="right")
    fig.canvas.draw()
    r = fig.canvas.get_renderer()
    inv = fig.transFigure.inverted()
    left = inv.transform((t.get_window_extent(r).x1, 0))[0] + 0.012
    right = inv.transform((foot.get_window_extent(r).x0, 0))[0] - 0.012
    return fig, t, foot, left, right


def test_multi_tags_right_aligned_without_overlap():
    fig, title, foot, left, right = _header("5274 信驊｜艾略特波浪位階與 60分K 細微波推演")
    made = _paint_industry_tags(fig, ["電子上游", "IC", "設計"], left_x=left, right_x=right, y=0.945)
    assert [t.get_text() for t in made] == ["設計", "IC", "電子上游"]
    boxes = [_ext(fig, t) for t in made] + [_ext(fig, title), _ext(fig, foot)]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert not a.overlaps(b)
    for t in made:
        assert t.get_color().upper() == "#F8FAFC"
        assert t.get_bbox_patch() is not None
    plt.close(fig)


def test_long_title_drops_coarse_tags_or_hides():
    long_title = "7853 政美應用超長名稱測試股份有限公司｜艾略特波浪位階與 60分K（暫缺） 細微波推演"
    fig, title, foot, left, right = _header(long_title)
    made = _paint_industry_tags(
        fig, ["半導體先進封裝設備與記憶體", "晶圓廠務探針卡測試", "驗證分析服務"],
        left_x=left, right_x=right, y=0.945,
    )
    assert len(made) < 3
    if made:
        assert made[0].get_text() == "驗證分析服務"
        assert _ext(fig, made[-1]).x0 > _ext(fig, title).x1
    fig2, _t, _f, left2, right2 = _header("X" * 200)
    assert _paint_industry_tags(fig2, ["電子上游", "IC"], left_x=left2, right_x=right2, y=0.945) == []
    assert len(fig2.texts) == 2
    plt.close(fig)
    plt.close(fig2)


def test_no_tags_leaves_blank():
    fig, *_rest, left, right = _header("9999 無標｜艾略特波浪位階與 日K 細微波推演")
    assert _paint_industry_tags(fig, [], left_x=left, right_x=right, y=0.945) == []
    assert len(fig.texts) == 2
    plt.close(fig)


def _df():
    pts = [80, 60, 70, 64, 90, 80, 120, 108, 115]
    closes = []
    for a, b in zip(pts, pts[1:]):
        closes.extend(np.linspace(a, b, 9)[:-1].tolist())
    closes.append(pts[-1])
    d = [x.strftime("%Y-%m-%d") for x in pd.bdate_range(start="2026-06-01", periods=len(closes))]
    return pd.DataFrame(
        [(d[i], c, c + 0.2, c - 0.2, c, 3000.0) for i, c in enumerate(closes)],
        columns=["date", "open", "high", "low", "close", "volume"],
    )


def _tag_clashes(fig):
    r = fig.canvas.get_renderer()
    fb = fig.bbox
    figtx = [t for t in fig.texts if t.get_text().strip() and not t.get_text().startswith("\n")]
    tags = [t for t in figtx if t.get_text() in ("設計", "IC", "電子上游")]
    bad = []
    for t in tags:
        e = _ext(fig, t)
        if e.x0 < fb.x0 or e.x1 > fb.x1 or e.y1 > fb.y1:
            bad.append(("出框", t.get_text()))
        for o in figtx:
            if o is not t:
                eo = _ext(fig, o) if o.get_bbox_patch() else o.get_window_extent(r)
                if e.overlaps(eo):
                    bad.append((t.get_text(), o.get_text()[:20]))
    return [t.get_text() for t in tags], bad


def test_render_layout_tags_on_header_no_collision(tmp_path: Path, monkeypatch):
    df = _df()
    res = analyze_wave_structure(df, "T9", "測試")
    seen = []
    real_close = plt.close

    def _grab(fig=None):
        if fig is not None and hasattr(fig, "texts"):
            fig.canvas.draw()
            seen.append(_tag_clashes(fig))
        return real_close(fig)

    monkeypatch.setattr(plt, "close", _grab)
    for tags in (["電子上游", "IC", "設計"], []):
        out = str(tmp_path / f"t{len(tags)}.png")
        assert render_scenario_layout(
            df, res, stock_id="T9", stock_name="測試", out_path=out, sub_tf="none", industry_tags=tags,
        ) == out
    (full_tags, full_bad), (empty_tags, _eb) = seen[-2], seen[-1]
    # 表頭徽章已有產業，不再另畫一排膠囊壓到放大鏡標題。
    assert full_tags == [] and full_bad == []
    assert empty_tags == []
