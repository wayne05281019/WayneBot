"""當天走勢卡時間戳跟報價快照走；分時線落後 ≥5 分標「分時線資料至 HH:MM（延遲）」（2408 12/11 09:47 對 10:09）。"""
from datetime import datetime
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")
from matplotlib.figure import Figure
from matplotlib.text import Text

from intraday_open_close_chart import (
    OfficialDay,
    PathSeries,
    _live_clock,
    apply_live_quote_to_series,
    path_lag_note,
    render_path,
)

TP = ZoneInfo("Asia/Taipei")


def test_live_clock_parses_hhmm():
    assert _live_clock({"update_time": "10:09:12"}) == "10:09"
    assert _live_clock({"update_time": ""}) == ""
    assert _live_clock({"update_time": "bad"}) == ""
    assert _live_clock(None) == ""


def test_path_lag_note_threshold():
    pe = datetime(2026, 12, 11, 9, 47, tzinfo=TP)
    assert path_lag_note(pe, "10:09") == "分時線資料至 09:47（延遲）"
    assert path_lag_note(pe, "09:51") == ""
    assert path_lag_note(pe, "09:52") == "分時線資料至 09:47（延遲）"
    assert path_lag_note(pe, "") == ""
    assert path_lag_note(None, "10:09") == ""


def _series():
    off = OfficialDay(
        stock_id="2408", open=306.0, high=307.5, low=298.5, close=301.0, prev_close=325.0,
        volume_lots=15000.0, turnover_k=None, avg_price=None, pct_change=-7.4, change=-24.0,
        amplitude_pct=2.8, q_avg_vol_lots=46827.0, w52_high=569.0, w52_low=154.5,
        source="twse:stock_day", close_label="收盤",
    )
    times = [datetime(2026, 12, 11, 9, m, tzinfo=TP) for m in range(0, 48)]
    closes = [306.0 - (i % 7) * 0.5 for i in range(len(times))]
    return PathSeries(
        stock_id="2408", name="南亞科", market="TW", times=times, closes=closes,
        volumes_lots=[100.0] * len(times), opens=closes, highs=closes, lows=closes,
        path_source="test", path_end=times[-1], gap_after=None, official=off,
    )


_LIVE = {
    "stock_id": "2408", "open": 306.0, "high": 307.5, "low": 298.5, "close": 299.5,
    "volume": 15420.0, "change": -25.5, "pct_change": -7.85, "yesterday_close": 325.0,
    "update_time": "10:09:30", "is_realtime": True, "source": "mis",
}


def test_overlay_carries_quote_clock_and_volume():
    s = apply_live_quote_to_series(_series(), _LIVE)
    assert s.official.quote_clock == "10:09"
    assert s.official.volume_lots == 15420.0


def _render_texts(tmp_path, monkeypatch, series):
    seen = []
    orig = Figure.savefig

    def _spy(self, *a, **k):
        r = self.canvas.get_renderer()
        for t in self.findobj(Text):
            if t.get_visible() and t.get_text().strip():
                seen.append((t.get_text(), t.get_window_extent(renderer=r)))
        return orig(self, *a, **k)

    monkeypatch.setattr(Figure, "savefig", _spy)
    render_path(series, str(tmp_path / "t.png"))
    return seen


def test_stamp_uses_quote_clock_and_lag_note_no_overlap(tmp_path, monkeypatch):
    s = apply_live_quote_to_series(_series(), _LIVE)
    seen = _render_texts(tmp_path, monkeypatch, s)
    texts = [t for t, _ in seen]
    assert any("盤中 10:09" in t for t in texts)
    assert not any("盤中 09:47" in t for t in texts)
    note = [(t, b) for t, b in seen if t == "分時線資料至 09:47（延遲）"]
    assert len(note) == 1
    nb = note[0][1]
    for t, b in seen:
        if t == note[0][0]:
            continue
        ox = min(nb.x1, b.x1) - max(nb.x0, b.x0)
        oy = min(nb.y1, b.y1) - max(nb.y0, b.y0)
        assert not (ox > 1 and oy > 1), f"延遲註壓到「{t}」"


def test_no_lag_note_when_path_fresh(tmp_path, monkeypatch):
    s = apply_live_quote_to_series(_series(), {**_LIVE, "update_time": "09:49:00"})
    texts = [t for t, _ in _render_texts(tmp_path, monkeypatch, s)]
    assert any("盤中 09:49" in t for t in texts)
    assert not any("延遲" in t and "分時線" in t for t in texts)
