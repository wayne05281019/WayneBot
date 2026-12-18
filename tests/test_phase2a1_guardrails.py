"""Phase 2A-1：前復權、升降單位、裸 K、預估量、防閃爍。記憶體資料，不打網路。"""
import pandas as pd

from wave_core_guard import (
    BODY_LONG_MIN,
    GAP_PCT_MIN,
    get_effective_volume,
    naked_k_classify,
)
from wave_price_basis import build_pit_adjusted_ohlc, round_tw_tick


def _frame(rows):
    return pd.DataFrame(rows)


def _day(i, base=20260101):
    from datetime import datetime, timedelta
    d = datetime.strptime(str(base), "%Y%m%d") + timedelta(days=i)
    return d.strftime("%Y%m%d")


def test_five_kinds_scale_before_ex_and_ignore_the_future():
    kinds = (
        ("息", 100.0, 80.0),
        ("權", 50.0, 40.0),
        ("權息", 20.0, 15.0),
        ("減資", 30.0, 10.0),
        ("分割", 200.0, 20.0),
    )
    for kind, before, ref in kinds:
        rows = []
        for i in range(6):
            px = before if i < 3 else ref
            rows.append({
                "date": _day(i), "open": px, "high": px + 1, "low": px - 1, "close": px, "volume": 1000,
            })
        future = {"ex_date": _day(9), "kind": "息", "close_before": ref, "ref_price": ref / 2, "factor": 0.5}
        event = {
            "ex_date": _day(3), "kind": kind, "close_before": before, "ref_price": ref, "factor": ref / before,
        }
        out = build_pit_adjusted_ohlc(pd.DataFrame(rows), [event, future], as_of_date=_day(5))
        assert out["adj_close"].iloc[-1] == out["raw_close"].iloc[-1]
        assert abs(out["adj_close"].iloc[2] - ref) < 1e-6
        assert abs(out["adj_close"].iloc[3] - ref) < 1e-6


def test_pit_adjust_removes_gap_and_ignores_future_ex():
    rows = []
    for i in range(6):
        px = 100 if i < 3 else 80
        rows.append({
            "date": _day(i), "open": px, "high": px + 1, "low": px - 1, "close": px, "volume": 1000,
        })
    event = {
        "ex_date": _day(3), "kind": "息", "close_before": 100, "ref_price": 80, "factor": 0.8,
    }
    future = {
        "ex_date": _day(9), "kind": "息", "close_before": 80, "ref_price": 40, "factor": 0.5,
    }
    out = build_pit_adjusted_ohlc(pd.DataFrame(rows), [event, future], as_of_date=_day(5))
    assert out["adj_close"].iloc[-1] == out["raw_close"].iloc[-1]
    assert abs(out["adj_close"].iloc[2] - 80) < 1e-6
    assert abs(out["adj_close"].iloc[3] - 80) < 1e-6
    window = out.attrs["ex_rights_window"]
    assert window["in_fill_window"] is True
    assert window["days_since_ex"] == 2


def test_fill_window_day5_true_day25_false():
    rows = [{"date": _day(i), "open": 10, "high": 11, "low": 9, "close": 10, "volume": 100} for i in range(30)]
    early = build_pit_adjusted_ohlc(
        pd.DataFrame(rows[:10]),
        [{"ex_date": _day(4), "kind": "權", "close_before": 10, "ref_price": 9, "factor": 0.9}],
        as_of_date=_day(9),
    )
    assert early.attrs["ex_rights_window"]["days_since_ex"] == 5
    assert early.attrs["ex_rights_window"]["in_fill_window"] is True
    late = build_pit_adjusted_ohlc(
        pd.DataFrame(rows),
        [{"ex_date": _day(1), "kind": "分割", "close_before": 20, "ref_price": 10, "factor": 0.5}],
        as_of_date=_day(26),
    )
    assert late.attrs["ex_rights_window"]["days_since_ex"] == 25
    assert late.attrs["ex_rights_window"]["in_fill_window"] is False


def test_round_tw_tick_brackets_and_2408_limits():
    from decimal import Decimal

    from wave_price_basis import tw_tick_size

    assert [tw_tick_size(p) for p in (9.99, 10, 49.95, 50, 99.9, 100, 499.5, 500, 999, 1000)] == [
        0.01, 0.05, 0.05, 0.1, 0.1, 0.5, 0.5, 1.0, 1.0, 5.0,
    ]
    assert round_tw_tick(9.994) == 9.99
    assert round_tw_tick(10.03) == 10.05
    assert round_tw_tick(49.97) == 49.95
    assert round_tw_tick(50.04) == 50.0
    assert round_tw_tick(100.2) == 100.0
    assert round_tw_tick(500.4) == 500.0
    assert round_tw_tick(1002) == 1000.0
    assert round_tw_tick(Decimal("300") * Decimal("1.1"), "floor") == 330.0
    assert round_tw_tick(Decimal("300") * Decimal("0.9"), "ceil") == 270.0
    assert round_tw_tick(10.01, "ceil") == 10.05
    assert round_tw_tick(10.04, "floor") == 10.0


def test_naked_k_priority_lock_and_gap():
    class Disp:
        is_disposition = False
        post_disposition_days = 1

    thin = _frame([
        {"date": "20261216", "open": 10, "high": 11, "low": 9, "close": 10, "volume": 100},
        {"date": "20261217", "open": 9, "high": 10, "low": 8, "close": 8.5, "volume": 8},
    ])
    frozen = naked_k_classify(thin, market_type="興櫃", disp_info=Disp(), open_is_ref=True)
    assert frozen["code"] == "LIQUIDITY_FROZEN"
    assert frozen["allow_wick"] is False

    avg = _frame([
        {"date": "20261216", "open": 10, "high": 11, "low": 9, "close": 10, "volume": 100},
        {"date": "20261217", "open": 8, "high": 12, "low": 7, "close": 11, "volume": 30},
    ])
    emerging = naked_k_classify(avg, market_type="興櫃", open_is_ref=True)
    assert emerging["code"] == "EMERGING_AVG_ONLY"
    assert emerging["allow_wick"] is False

    prev = 300.0
    locked = _frame([
        {"date": "20261216", "open": prev, "high": prev, "low": prev, "close": prev, "volume": 1000},
        {"date": "20261217", "open": 330, "high": 330, "low": 330, "close": 330, "volume": 1000},
    ])
    up = naked_k_classify(locked)
    assert up["code"] == "locked_up"
    assert up["allow_wick"] is False
    assert up["note"].startswith("鎖死無換手")

    locked_dn = _frame([
        {"date": "20261216", "open": prev, "high": prev, "low": prev, "close": prev, "volume": 1000},
        {"date": "20261217", "open": 270, "high": 270, "low": 270, "close": 270, "volume": 1000},
    ])
    dn = naked_k_classify(locked_dn)
    assert dn["code"] == "locked_dn"

    long_red = _frame([
        {"date": "20261216", "open": 10, "high": 10.2, "low": 9.8, "close": 10, "volume": 1000},
        {"date": "20261217", "open": 10, "high": 11.2, "low": 9.95, "close": 11.1, "volume": 1000},
    ])
    red = naked_k_classify(long_red)
    assert red["body"] >= BODY_LONG_MIN
    assert red["code"] in {"LONG_RED", "STRONG_RED"}

    gap_rows = _frame([
        {"date": "20261216", "open": 10, "high": 10.2, "low": 9.8, "close": 10, "volume": 1000},
        {"date": "20261217", "open": 10.4, "high": 10.6, "low": 10.35, "close": 10.5, "volume": 1000},
    ])
    gap = naked_k_classify(gap_rows)
    assert gap["gap_dir"] == "up"
    assert (10.5 - 10) / 10 >= GAP_PCT_MIN

    black = _frame([
        {"date": "20261216", "open": 10, "high": 10.2, "low": 9.8, "close": 10, "volume": 1000},
        {"date": "20261217", "open": 11, "high": 11.05, "low": 9.9, "close": 10, "volume": 1000},
    ])
    assert naked_k_classify(black)["code"] in {"LONG_BLACK", "STRONG_BLACK"}
    upper = _frame([
        {"date": "20261216", "open": 10, "high": 10.2, "low": 9.8, "close": 10, "volume": 1000},
        {"date": "20261217", "open": 10.2, "high": 12, "low": 10, "close": 10.3, "volume": 1000},
    ])
    assert naked_k_classify(upper)["code"] == "UPPER_WICK"
    lower = _frame([
        {"date": "20261216", "open": 10, "high": 10.2, "low": 9.8, "close": 10, "volume": 1000},
        {"date": "20261217", "open": 10, "high": 10.2, "low": 8, "close": 10.05, "volume": 1000},
    ])
    assert naked_k_classify(lower)["code"] == "LOWER_WICK"


def test_effective_volume_projects_live_and_blocks_thin(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    import wave_core_guard as guard

    clock = datetime(2026, 12, 18, 10, 0, tzinfo=ZoneInfo("Asia/Taipei"))
    monkeypatch.setattr(
        "main_force_intent.project_session_volume",
        lambda volume, now=None: float(volume) * 4,
    )
    live = _frame([
        {"date": _day(i), "open": 10, "high": 11, "low": 9, "close": 10, "volume": 1000, "is_live": i == 5}
        for i in range(6)
    ])
    got = get_effective_volume(live, -1, is_live=True, now_tw=clock)
    assert got["is_projected"] is True
    assert got["effective_vol"] == 4000
    assert got["vol_reliable"] is True
    assert got["vr5"] is not None

    class Disp:
        is_disposition = True

    thin = get_effective_volume(live, -1, disp_info=Disp(), market_type="興櫃")
    assert thin["vol_reliable"] is False
    assert thin["vr5"] is None and thin["vr20"] is None
    assert thin["is_projected"] is False

    from elliott_wave_engine import _break_vol_confirmed

    thin_df = _frame([
        {"date": _day(i), "open": 10, "high": 12, "low": 9, "close": 11, "volume": 5}
        for i in range(8)
    ])
    assert get_effective_volume(thin_df, -1)["vol_reliable"] is False
    assert _break_vol_confirmed(thin_df, 10.0, 1, 6) is False
    assert guard.get_effective_volume(thin_df, -1)["vr5"] is None


def test_frozen_minutes_and_macro_lock():
    from live_scenario_terminal import clip_frozen_minutes, macro_lock_decision

    rows = [
        {"t": "202612171030", "c": 1},
        {"t": "202612180930", "c": 2},
    ]
    kept = clip_frozen_minutes(rows, "20261217", frozen=True)
    assert [r["t"] for r in kept] == ["202612171030"]
    assert len(clip_frozen_minutes(rows, "20261217", frozen=False)) == 2

    macro_lock_decision("T1", price=100, confirm=110, invalid=90, bar15="a", bar60="a", pending_macro="OLD")
    hold = macro_lock_decision(
        "T1", price=100.2, confirm=110, invalid=90, bar15="a", bar60="a", pending_macro="NEW",
    )
    assert hold["recompute"] is False
    assert hold["macro_primary"] == "OLD"
    assert hold["macro_locked_reason"] == "維持快取"

    alert = macro_lock_decision(
        "T1", price=89, confirm=110, invalid=90, bar15="a", bar60="a", pending_macro="NEW",
    )
    assert alert["intraday_trigger_alert"] == "跌破失效線"
    assert alert["recompute"] is True

    fresh = macro_lock_decision(
        "T2", price=100, confirm=110, invalid=90, bar15="a", bar60="a", pending_macro="BASE",
    )
    rolled = macro_lock_decision(
        "T2", price=100.1, confirm=110, invalid=90, bar15="b", bar60="a", pending_macro="NEXT",
    )
    assert fresh["macro_primary"] == "BASE"
    assert rolled["recompute"] is True
    assert rolled["macro_primary"] == "NEXT"

    macro_lock_decision("T3", price=100, confirm=110, invalid=90, bar15="a", bar60="a", pending_macro="KEEP")
    soft = macro_lock_decision(
        "T3", price=89.8, confirm=110, invalid=90, bar15="a", bar60="a", pending_macro="FLIP",
    )
    assert soft["intraday_trigger_alert"] == "跌破失效線"
    assert soft["recompute"] is False
    assert soft["macro_primary"] == "KEEP"
    jumped = macro_lock_decision(
        "T3", price=110.7, confirm=110, invalid=90, bar15="a", bar60="a", pending_macro="NEW",
    )
    assert jumped["recompute"] is True
    assert jumped["macro_primary"] == "NEW"


def test_ex_rights_fetch_retries_then_uses_the_good_response():
    from ex_rights import _get_ok

    class Resp:
        def raise_for_status(self):
            return None

    class Session:
        def __init__(self):
            self.calls = 0

        def get(self, url, timeout=0):
            self.calls += 1
            if self.calls == 1:
                raise OSError("ssl eof")
            return Resp()

    session = Session()
    assert _get_ok(session, "https://example.test", 1) is not None
    assert session.calls == 2
