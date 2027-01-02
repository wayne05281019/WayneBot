# -*- coding: utf-8 -*-
"""PR 2B：15 分時段鐘、興櫃 1 分當場聚合、有量興櫃不誤凍、60→30→15 細微波降階、meta.is_etf。全程離線。"""
from __future__ import annotations

import hashlib
import math
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pandas as pd
import pytest

import chart_payload_v2 as cp
import headless_core as hc
import intraday_coverage as ic
import terminal_v2_api as tv2

pytestmark = pytest.mark.smoke

DAY = "20261223"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _minute_rows(day: str, clocks, base: float = 100.0, amp: float = 0.0, vol: float = 10.0):
    rows = []
    for n, hm in enumerate(clocks):
        mid = base + amp * math.sin(n / 2.0)
        rows.append({"t": f"{day}{hm}", "o": mid, "h": mid + 0.5, "l": mid - 0.5, "c": mid + 0.1, "v": vol})
    return rows


def _one_minute_clocks(start=(9, 0), end=(15, 0)):
    out = []
    h, m = start
    while (h, m) <= end:
        out.append(f"{h:02d}{m:02d}")
        m += 1
        if m == 60:
            h, m = h + 1, 0
    return out


@pytest.fixture
def em_db(tmp_path: Path) -> Path:
    path = tmp_path / "wayne_market.db"
    with closing(sqlite3.connect(path)) as con:
        con.executescript(
            """
            CREATE TABLE emerging_quotes (date TEXT, stock_id TEXT, stock_name TEXT, market TEXT, open REAL, high REAL,
                low REAL, close REAL, volume REAL, PRIMARY KEY(date, stock_id));
            CREATE TABLE emerging_intraday_1m (stock_id TEXT, ymd TEXT, ts TEXT, o REAL, h REAL, l REAL, c REAL,
                v REAL DEFAULT 0, source TEXT DEFAULT '', PRIMARY KEY(stock_id, ymd, ts));
            CREATE TABLE minute_bars (stock_id TEXT, interval TEXT, ts TEXT, o REAL, h REAL, l REAL, c REAL,
                v REAL DEFAULT 0, source TEXT DEFAULT 'yahoo', PRIMARY KEY(stock_id, interval, ts));
            CREATE TABLE stock_universe (stock_id TEXT PRIMARY KEY, stock_name TEXT, market_type TEXT, asset_type TEXT,
                industry TEXT DEFAULT '', is_active INTEGER DEFAULT 1, updated_at TEXT);
            CREATE TABLE stock_directory (stock_id TEXT PRIMARY KEY, stock_name TEXT, market TEXT DEFAULT '');
            """
        )
        con.execute("INSERT INTO emerging_quotes VALUES (?,?,?,?,?,?,?,?,?)", (DAY, "9901", "測興", "EM", 1, 1, 1, 1, 3275.0))
        con.execute("INSERT INTO emerging_quotes VALUES (?,?,?,?,?,?,?,?,?)", ("20261222", "9901", "TESTCO", "EM", 1, 1, 1, 1, 2716.0))
        for n, hm in enumerate(_one_minute_clocks()):
            px = 100 + (n % 7)
            con.execute(
                "INSERT INTO emerging_intraday_1m VALUES (?,?,?,?,?,?,?,?,?)",
                ("9901", DAY, DAY + hm, px, px + 1, px - 1, px + 0.5, 2.0, "yahoo"),
            )
        con.execute("INSERT INTO stock_universe VALUES ('9902','名錄名','EM','STOCK','',1,'x')")
        con.execute("INSERT INTO stock_directory VALUES ('9903','目錄名','EM')")
        con.execute("INSERT INTO stock_universe VALUES ('00631L','正2','TW','ETF_LEVERAGED','ETF',1,'x')")
        con.execute("INSERT INTO stock_universe VALUES ('2330','台積電','TW','STOCK','',1,'x')")
        con.commit()
    return path


# ---------------------------------------------------------------------------
# intraday_coverage
# ---------------------------------------------------------------------------
def test_15m_session_clocks_listed_and_emerging():
    assert ic.LISTED_15[0] == "0900" and ic.LISTED_15[-1] == "1315" and len(ic.LISTED_15) == 18
    assert ic.EMERGING_15[0] == "0900" and ic.EMERGING_15[-1] == "1445" and len(ic.EMERGING_15) == 24
    assert ic.session_clocks("15m", "EM") == ic.EMERGING_15
    assert ic.session_clocks("15", "") == ic.LISTED_15


def test_clean_session_bars_15m_listed_merges_close_and_drops_after_hours():
    rows = _minute_rows(DAY, ic.LISTED_15) + [
        {"t": f"{DAY}1330", "o": 101, "h": 120, "l": 90, "c": 111, "v": 50},
        {"t": f"{DAY}1400", "o": 1, "h": 1, "l": 1, "c": 1, "v": 0},
    ]
    out = ic.clean_session_bars(rows, interval="15", market="")
    assert [r["t"][-4:] for r in out] == list(ic.LISTED_15)
    last = out[-1]
    assert last["t"].endswith("1315") and last["c"] == 111 and last["h"] == 120 and last["l"] == 90
    assert last["v"] == 10 + 50


def test_clean_session_bars_15m_emerging_keeps_afternoon_session():
    rows = _minute_rows(DAY, ic.EMERGING_15)
    out = ic.clean_session_bars(rows, interval="15m", market="EM")
    clocks = [r["t"][-4:] for r in out]
    assert "1330" in clocks and "1445" in clocks and len(out) == 24


def test_aggregate_15m_to_30m_and_60m_conserves_ohlcv():
    rows = _minute_rows(DAY, ic.LISTED_15, amp=3.0, vol=7.0)
    bars30 = ic.aggregate_session_bars(rows, interval="30", market="")
    bars60 = ic.aggregate_session_bars(rows, interval="60", market="")
    assert [b["t"][-4:] for b in bars30] == list(ic.LISTED_30)
    assert [b["t"][-4:] for b in bars60] == list(ic.LISTED_60)
    for agg in (bars30, bars60):
        assert sum(b["v"] for b in agg) == pytest.approx(7.0 * len(rows))
        assert max(b["h"] for b in agg) == pytest.approx(max(r["h"] for r in rows))
        assert min(b["l"] for b in agg) == pytest.approx(min(r["l"] for r in rows))
        assert agg[-1]["c"] == pytest.approx(rows[-1]["c"])
    ladder = ic.resolve_mtf_bars([], [], rows, market="")
    assert ladder["source_60m"] == "aggregated_from_15m" and len(ladder["bars_60m"]) == 5
    assert ladder["source_30m"] == "aggregated_from_15m" and len(ladder["bars_15m"]) == 18


def test_emerging_1m_aggregated_in_memory_without_writing(em_db: Path):
    before = _sha(em_db)
    got = ic.emerging_minutes_from_1m("9901", em_db)
    assert got["source"] == "aggregated_from_emerging_1m" and got["missing_reason"] is None
    assert [b["t"][-4:] for b in got["60"]] == list(ic.EMERGING_60)
    assert [b["t"][-4:] for b in got["30"]] == list(ic.EMERGING_30)
    assert [b["t"][-4:] for b in got["15"]] == list(ic.EMERGING_15)
    total = 2.0 * len(_one_minute_clocks())
    for key in ("60", "30", "15"):
        assert sum(b["v"] for b in got[key]) == pytest.approx(total)
    # 15:00 收盤撮合併入最後一桶，不另立 15:00 柱。
    assert not any(b["t"].endswith("1500") for b in got["15"])
    assert _sha(em_db) == before
    with closing(sqlite3.connect(em_db)) as con:
        assert con.execute("SELECT COUNT(*) FROM minute_bars").fetchone()[0] == 0


def test_emerging_1m_missing_returns_honest_empty_not_daily(em_db: Path, tmp_path: Path):
    got = ic.emerging_minutes_from_1m("9999", em_db)
    assert got["60"] == got["30"] == got["15"] == []
    assert got["missing_reason"] == "emerging_no_minute_source"
    ghost = tmp_path / "nope.db"
    assert ic.emerging_minutes_from_1m("9901", ghost)["60"] == []
    assert ic.load_native_minutes("9901", "15", str(ghost)) == []
    assert not ghost.exists()


def test_load_native_minutes_15m_reads_interval_15(em_db: Path):
    with closing(sqlite3.connect(em_db)) as con:
        con.execute("INSERT INTO minute_bars VALUES ('2330','15',?,1,2,0.5,1.5,9,'yahoo')", (DAY + "0915",))
        con.commit()
    before = _sha(em_db)
    rows = ic.load_native_minutes("2330", "15m", str(em_db))
    assert [r["t"] for r in rows] == [DAY + "0915"]
    assert _sha(em_db) == before


# ---------------------------------------------------------------------------
# headless_core
# ---------------------------------------------------------------------------
def test_emerging_liquidity_threshold_is_lots_and_window():
    assert hc.emerging_liquidity_frozen([3000.0] * 25, 3275.0) is False
    assert hc.emerging_liquidity_frozen([3000.0] * 25, 18.0) is True
    assert hc.emerging_liquidity_frozen([3000.0] * 25, None) is True
    assert hc.emerging_liquidity_frozen([3000.0] * 25, float("nan")) is True
    assert hc.emerging_liquidity_frozen([3000.0] * 19 + [0.01] + [30.0], 30.0) is True
    assert hc.emerging_liquidity_frozen([], 3275.0) is True
    assert hc.emerging_liquidity_frozen([None] * 20, 3275.0) is True


def _em_frame(lots: float, n: int = 120) -> pd.DataFrame:
    rows = []
    px = 100.0
    for i in range(n):
        px *= 1.0 + 0.012 * math.sin(i / 6.0)
        day = pd.Timestamp("2026-06-01") + pd.Timedelta(days=i)
        rows.append({"date": day.strftime("%Y%m%d"), "open": px * 0.995, "high": px * 1.02, "low": px * 0.98,
                     "close": px, "volume": lots})
    return pd.DataFrame(rows)


def _headless(frame: pd.DataFrame, lots: float):
    from elliott_wave_engine import analyze_wave_structure

    res = analyze_wave_structure(frame, "9901", "9901", bars60=None)
    hc.attach_headless(res, frame, minute_bars=None, market="EM", emerging_lots=lots, anti_flap=False)
    return res


def test_liquid_emerging_not_liquidity_frozen():
    res = _headless(_em_frame(3275.0), 3275.0)
    assert res.nonwave_state != "LIQUIDITY_FROZEN"
    assert res.single_verdict.get("primary_code") != "LIQUIDITY_FROZEN"


def test_thin_emerging_stays_liquidity_frozen():
    res = _headless(_em_frame(18.0), 18.0)
    assert res.nonwave_state == "LIQUIDITY_FROZEN"
    assert res.single_verdict.get("primary_code") == "LIQUIDITY_FROZEN"


def test_sporadic_emerging_spike_day_stays_frozen():
    frame = _em_frame(3275.0)
    frame.loc[frame.index[-10], "volume"] = 3.0
    res = _headless(frame, 3275.0)
    assert res.nonwave_state == "LIQUIDITY_FROZEN"


# ---------------------------------------------------------------------------
# chart_payload_v2
# ---------------------------------------------------------------------------
def test_name_reads_stock_name_and_directory_fallbacks(em_db: Path, tmp_path: Path):
    assert cp._name("9901", str(em_db)) == "測興"
    assert cp._name("9902", str(em_db)) == "名錄名"
    assert cp._name("9903", str(em_db)) == "目錄名"
    assert cp._name("9999", str(em_db)) == "9999"
    bare = tmp_path / "bare.db"
    with closing(sqlite3.connect(bare)) as con:
        con.execute("CREATE TABLE emerging_quotes (date TEXT, stock_id TEXT, stock_name TEXT)")
        con.execute("INSERT INTO emerging_quotes VALUES (?,?,?)", (DAY, "9904", "只有興櫃"))
        con.commit()
    assert cp._name("9904", str(bare)) == "只有興櫃"


def _wave_bars(day_list, clocks, amp, period=3.0, base=100.0):
    rows = []
    n = 0
    for day in day_list:
        for hm in clocks:
            mid = base * (1 + amp * math.sin(n / period))
            rows.append({"t": f"{day}{hm}", "o": mid, "h": mid * 1.001, "l": mid * 0.999, "c": mid, "v": 10.0})
            n += 1
    return rows


DAYS = [f"202612{d:02d}" for d in (14, 15, 16, 17, 18, 21, 22, 23)]


def _flat(day_list, clocks):
    return _wave_bars(day_list, clocks, 0.0)


def test_subwave_downgrades_60_to_30_to_15():
    flat60 = _flat(DAYS, ic.LISTED_60)
    flat30 = _flat(DAYS, ic.LISTED_30)
    live15 = _wave_bars(DAYS, ic.LISTED_15, 0.012)
    got = cp.resolve_subwave_tf(flat60, flat30, live15)
    assert got["subwave_tf"] == "15m" and got["subwave_downgrade_reason"] == "subwave_structure_unclear"
    assert got["subwave_segments_count"] >= cp.SUBWAVE_MIN_SEGS
    live30 = _wave_bars(DAYS, ic.LISTED_30, 0.06, period=2.0)
    assert cp.resolve_subwave_tf(flat60, live30, live15)["subwave_tf"] == "30m"
    live60 = _wave_bars(DAYS * 2, ic.LISTED_60, 0.12, period=1.5)
    assert cp.resolve_subwave_tf(live60, live30, live15)["subwave_tf"] == "60m"
    none = cp.resolve_subwave_tf([], [], [])
    assert none["subwave_tf"] is None and none["subwave_downgrade_reason"] == "no_minute_bars"


def test_disposition_and_frozen_never_downgrade_to_15m():
    flat60 = _flat(DAYS, ic.LISTED_60)
    flat30 = _flat(DAYS, ic.LISTED_30)
    live15 = _wave_bars(DAYS, ic.LISTED_15, 0.012)
    disp = cp.resolve_subwave_tf(flat60, flat30, live15, disposition=True, prefer="15m")
    assert disp["subwave_tf"] != "15m" and disp["subwave_downgrade_reason"] == "disposition_no_15m"
    assert disp["subwave_segments_count"] is None and disp["zigzag_pct_15m"] is None
    frozen = cp.resolve_subwave_tf(flat60, flat30, live15, frozen=True, prefer="15m")
    assert frozen["subwave_tf"] is None and frozen["subwave_downgrade_reason"] == "liquidity_frozen"


def test_15m_zigzag_threshold_is_independent_and_alternates():
    from wave_confirm_60m import zigzag

    calm = _wave_bars(DAYS[-3:], ic.LISTED_15, 0.004)
    pct = cp.zigzag_pct_15m(calm)
    assert pct is not None and cp.ZZ15_FLOOR <= pct < 0.015
    piv = zigzag(calm[-cp.SUBWAVE_WINDOW["15m"]:], pct)
    kinds = [k for _, _, k in piv]
    assert len(kinds) >= 4 and all(a != b for a, b in zip(kinds, kinds[1:]))
    wild = _wave_bars(DAYS[-3:], ic.LISTED_15, 0.2)
    for b in wild:
        b["h"], b["l"] = b["c"] * 1.05, b["c"] * 0.95
    assert cp.zigzag_pct_15m(wild) == pytest.approx(cp.ZZ15_CAP)
    segs = cp._subwave_segments(calm[-48:], source_tf="15m", pct=pct)
    assert segs and all(s["source_tf"] == "15m" and s["layer"] == "subwave_60m_30m" for s in segs)
    assert all(segs[i]["end_point"]["kind"] != segs[i]["start_point"]["kind"] for i in range(len(segs)))


def test_is_etf_matches_terminal_rule(em_db: Path):
    db = str(em_db)
    assert cp.is_etf_symbol("00631L", db, "twse") is True
    assert cp.is_etf_symbol("0050", db, "twse") is True
    assert cp.is_etf_symbol("2330", db, "twse") is False
    assert cp.is_etf_symbol("9901", db, "emerging") is False
    assert cp.is_etf_symbol("TWII", db, "index") is False


# ---------------------------------------------------------------------------
# terminal_v2_api
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _fresh_minute_mem():
    tv2.MINUTE_MEM.clear()
    yield
    tv2.MINUTE_MEM.clear()


def _payload(**meta):
    base = {"market": "twse", "is_liquidity_frozen": False, "is_disposition": False, "intraday_availability": {}}
    base.update(meta)
    return {"meta": base, "bars_60m": [], "bars_30m": [], "bars_15m": [], "bars_daily": [{"trade_date": DAY}]}


def test_tf_allowed_includes_15m_and_sanitize_keeps_only_15m():
    assert tv2.TF_ALLOWED == ("60m", "30m", "15m")
    p = {"bars_60m": [{"trade_date": DAY}], "bars_30m": [{"trade_date": DAY}], "bars_15m": [{"trade_date": DAY}]}
    out = tv2._sanitize(p, "15m", DAY)
    assert out["bars_60m"] == [] and out["bars_30m"] == [] and len(out["bars_15m"]) == 1
    assert out["omitted_minute_tfs"] == ["60m", "30m"]
    assert tv2._sanitize(p, "60m", DAY)["omitted_minute_tf"] == "30m"
    assert tv2._sanitize(p, "30m", DAY)["omitted_minute_tf"] == "60m"


def test_memory_15m_hydrate_bounded_and_negative_cached(monkeypatch, em_db: Path):
    calls = []

    def fake_fetch(sid, interval, market=""):
        calls.append((sid, interval))
        if sid == "3333":
            return []
        return _minute_rows(DAY, ic.LISTED_15)

    monkeypatch.setattr(tv2, "_fetch_yahoo_minutes_bounded", fake_fetch)
    before = _sha(em_db)
    out = tv2._hydrate_minutes_from_memory(_payload(), "4444", DAY, "15m")
    assert len(out["bars_15m"]) == 18
    assert out["meta"]["intraday_availability"]["15m"] == "ok"
    assert out["meta"]["intraday_availability"]["source_15m"] == "memory_yahoo"
    tv2._hydrate_minutes_from_memory(_payload(), "4444", DAY, "15m")
    assert calls.count(("4444", "15")) == 1
    assert tv2._hydrate_minutes_from_memory(_payload(), "3333", DAY, "15m")["bars_15m"] == []
    tv2._hydrate_minutes_from_memory(_payload(), "3333", DAY, "15m")
    assert calls.count(("3333", "15")) == 1
    for i in range(tv2.MINUTE_MEM_MAX + 10):
        tv2._mem_bars(f"9{i:03d}", "15", "twse")
    assert len(tv2.MINUTE_MEM._data) <= tv2.MINUTE_MEM_MAX
    assert tv2.MINUTE_MEM_NEG_TTL_S == tv2.COLD_NEG_TTL_S == 60.0
    assert _sha(em_db) == before


def test_disposition_and_frozen_never_fetch_15m(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("不得打遠端 15 分")

    monkeypatch.setattr(tv2, "_fetch_yahoo_minutes_bounded", boom)
    monkeypatch.setattr(tv2, "_mem_bars", boom)
    for meta in ({"is_disposition": True}, {"is_liquidity_frozen": True}):
        p = _payload(**meta)
        assert tv2._hydrate_minutes_from_memory(p, "5555", DAY, "15m") is p


def test_bounded_15m_fetch_hard_timeout(monkeypatch):
    import fugle_client
    import kline_hop

    def slow(sid, interval, db_path=None, **kw):
        time.sleep(2.0)
        return _minute_rows(DAY, ic.LISTED_15)

    fugle_seen = []
    monkeypatch.setattr(kline_hop, "_download_yahoo_minutes", slow)
    monkeypatch.setattr(fugle_client, "market_clock", lambda *a, **k: {"taipei_ts": "2026-12-25T10:00:00+08:00"})
    monkeypatch.setattr(fugle_client, "fetch_minutes", lambda *a, **k: fugle_seen.append(a) or None)
    monkeypatch.setattr(tv2, "COLD_FETCH_TIMEOUT_S", 0.2)
    started = time.monotonic()
    assert tv2._fetch_yahoo_minutes_bounded("6666", "15", "twse") == []
    assert time.monotonic() - started < 1.5
    assert fugle_seen, "15 分也先問富果（無 Key 時 fetch_minutes 自行回 None）"


def test_fugle_today_1m_rebucketed_to_15m(monkeypatch):
    import fugle_client
    import kline_hop
    from concurrent.futures import Future

    today = "20261225"
    prior = _minute_rows(DAY, ic.LISTED_15)
    fut: Future = Future()
    fut.set_result([{"t": f"{today}{hm}", "o": 10, "h": 11, "l": 9, "c": 10.5, "v": 1, "src": "fugle"}
                    for hm in _one_minute_clocks(end=(13, 30))])
    monkeypatch.setattr(kline_hop, "_download_yahoo_minutes", lambda *a, **k: list(prior))
    monkeypatch.setattr(fugle_client, "market_clock", lambda *a, **k: {"taipei_ts": "2026-12-25T13:40:00+08:00"})
    monkeypatch.setattr(fugle_client, "fetch_minutes", lambda *a, **k: fut)
    got = tv2._fetch_yahoo_minutes_bounded("6667", "15", "twse")
    today_bars = [b for b in got if b["t"].startswith(today)]
    assert [b["t"][-4:] for b in today_bars] == list(ic.LISTED_15)
    assert sum(b["v"] for b in today_bars) == pytest.approx(len(_one_minute_clocks(end=(13, 30))))
    assert len([b for b in got if b["t"].startswith(DAY)]) == 18


def test_terminal_is_etf_uses_same_rule(em_db: Path):
    class Bus:
        path = str(em_db)
        info = tv2.TTLSingleFlight(8)

    for sid, market in (("00631L", "TWSE"), ("2330", "TWSE"), ("9901", "EM"), ("TWII", "INDEX")):
        cp_market = {"TWSE": "twse", "EM": "emerging", "INDEX": "index"}[market]
        assert tv2._is_etf(Bus, sid, market) == cp.is_etf_symbol(sid, str(em_db), cp_market)
