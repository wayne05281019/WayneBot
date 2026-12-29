# -*- coding: utf-8 -*-
"""PR 6D-2B0：M-3 空方句型、daily_chips 240、15m interval／過期補柱、盤後 quote_freshness。tmp_path，零寫本機庫。"""
from __future__ import annotations

import hashlib
import inspect
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import chip_context as cc
import stock_risk_brief as srb
import terminal_v2_api as tv2

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
BULL_GUARD = "收盤需守短線防守價"
BEAR_GUARD = "反彈受壓於空方防守價"
FAKE_COST = ("外資成本", "投信成本", "融資成本", "主力成本", "foreign_cost", "trust_cost")
CHIP_ROW_KEYS = (
    "date", "foreign_net", "trust_net", "dealer_net",
    "foreign_buy", "foreign_sell", "trust_buy", "trust_sell",
    "dealer_buy", "dealer_sell", "margin_balance", "margin_chg", "mkt_vwap_20d",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _weekdays(n: int, end: str = "20261228") -> list[str]:
    d = datetime.strptime(end, "%Y%m%d")
    out: list[str] = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return list(reversed(out))


def _bars_payload(closes, vols=None, **extra):
    n = len(closes)
    vols = vols or [1000.0] * n
    bars = []
    for i, c in enumerate(closes):
        bars.append({
            "trade_date": f"202601{i + 1:02d}",
            "ohlc_raw": {"o": c, "h": c * 1.01, "l": c * 0.99, "c": c},
            "volume": vols[i],
        })
    return {
        "meta": {
            "symbol": extra.get("symbol", "2330"),
            "is_disposition": extra.get("disposed", False),
            "is_liquidity_frozen": extra.get("frozen", False),
        },
        "verdict": {
            "primary_code": extra.get("primary", "IMPULSE_BULL"),
            "direction": extra.get("direction", "bull"),
            "sub_tag": extra.get("sub_tag"),
        },
        "levels": {
            "defense_px": extra.get("defense", 96.0),
            "short_defense_px": extra.get("short", 96.0),
            "confirm_px": extra.get("confirm", 106.0),
            "targets": [{"px": extra.get("target", 106.0), "status": "open", "rr_ratio": extra.get("rr", 1.6)}],
        },
        "bars_daily": bars,
        "watching_view": {"rr1": extra.get("rr", 1.6), "confirm_px": extra.get("confirm", 106.0)},
        "holding_view": {"short_defense_px": extra.get("short", 96.0)},
    }


def _minute_bar(day: str, hm: str = "1300", px: float = 100.0) -> dict:
    return {
        "trade_date": day,
        "timestamp": f"{day[:4]}-{day[4:6]}-{day[6:8]} {hm[:2]}:{hm[2:]}",
        "ohlc_raw": {"o": px, "h": px + 1, "l": px - 1, "c": px},
        "ohlc_adj": {"o": px, "h": px + 1, "l": px - 1, "c": px},
        "volume": 10,
    }


def test_m3_bear_t4_must_see_not_bull_guard():
    down = [120 - i * 0.4 for i in range(60)]
    close = down[-1]
    bear = srb.build_stock_risk_brief(payload=_bars_payload(
        down, direction="bear", primary="IMPULSE_BEAR", symbol="2408",
        short=close + 12.0, target=close - 20.0, confirm=close - 20.0,
    ))
    blob = " ".join(bear["must_see"])
    assert BEAR_GUARD in blob
    assert f"{BEAR_GUARD}{close + 12:g}" in blob or any(BEAR_GUARD in m for m in bear["must_see"])
    assert BULL_GUARD not in blob
    t4 = srb.build_stock_risk_brief(payload=_bars_payload(
        down, direction="bear", primary="V_TOP", short=close + 8.0,
    ))
    assert t4["t_ladder"] == "T4"
    assert BULL_GUARD not in "".join(t4["must_see"])
    assert any(BEAR_GUARD in m for m in t4["must_see"])


def test_m3_bull_t1_t3_keep_close_guard():
    mild = [90 + i * 0.2 for i in range(60)]
    mild[-1] = 100.0
    vols = [2000.0] * 59 + [800.0]
    t1 = srb.build_stock_risk_brief(
        payload=_bars_payload(mild, vols, short=96.0, target=106.0, confirm=106.0, rr=1.6),
        chip_context={"foreign_streak_days": 3, "margin_bal": None, "margin_util": None},
    )
    assert t1["t_ladder"] == "T1"
    assert any(BULL_GUARD in m for m in t1["must_see"])
    assert BEAR_GUARD not in "".join(t1["must_see"])
    t2 = srb.build_stock_risk_brief(
        payload=_bars_payload(mild, [2000.0] * 60, short=80.0, target=101.0, rr=0.4),
    )
    assert t2["t_ladder"] == "T2"
    assert any(BULL_GUARD in m for m in t2["must_see"])
    hot = [100.0] * 54 + [100, 108, 116, 125, 134, 144, 155]
    t3 = srb.build_stock_risk_brief(payload=_bars_payload(hot, primary="PARABOLIC_RUN", short=140.0, target=170.0))
    assert t3["t_ladder"] == "T3"
    assert any(BULL_GUARD in m for m in t3["must_see"])
    assert BEAR_GUARD not in "".join(t3["must_see"])


def _seed_chip_series(path: str, sid: str = "3704", n: int = 30) -> list[str]:
    days = _weekdays(n)
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE daily_quotes(
            date TEXT, stock_id TEXT, stock_name TEXT, market TEXT,
            open REAL, high REAL, low REAL, close REAL, volume INTEGER,
            pct_change REAL, foreign_net INTEGER, trust_net INTEGER, dealer_net INTEGER
        );
        CREATE TABLE daily_inst_detail(
            date TEXT, stock_id TEXT,
            foreign_buy INTEGER, foreign_sell INTEGER, foreign_net INTEGER,
            trust_buy INTEGER, trust_sell INTEGER, trust_net INTEGER,
            dealer_buy INTEGER, dealer_sell INTEGER, dealer_net INTEGER
        );
        CREATE TABLE daily_margin(
            stock_id TEXT, date TEXT, margin_bal INTEGER, margin_util REAL
        );
        CREATE TABLE stock_universe(
            stock_id TEXT, stock_name TEXT, market_type TEXT, asset_type TEXT
        );
        """
    )
    conn.execute("INSERT INTO stock_universe VALUES (?,?,?,?)", (sid, "合勤投控", "TW", "STOCK"))
    skip_margin = days[5]
    for i, day in enumerate(days):
        close = 100.0 + i
        vol = 0 if i == 2 else 1000
        conn.execute(
            "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (day, sid, "合勤投控", "TW", close, close + 1, close - 1, close, vol,
             0.1, 10 + i, 2, -1),
        )
        if i >= n - 5:
            conn.execute(
                "INSERT INTO daily_inst_detail VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (day, sid, 20, 8, 12, 5, 1, 4, None, None, -1),
            )
        if day != skip_margin:
            conn.execute(
                "INSERT INTO daily_margin VALUES (?,?,?,?)",
                (sid, day, 5000 + i * 10, 12.5),
            )
    conn.commit()
    conn.close()
    return days


def test_daily_chips_240_order_keys_none_and_vwap(tmp_path):
    db = str(tmp_path / "chips.db")
    days = _seed_chip_series(db, n=30)
    before = _sha256(Path(db))
    t0 = time.perf_counter()
    ctx = cc.build_chip_context(db, "3704", as_of=days[-1], persist=False)
    elapsed = time.perf_counter() - t0
    after = _sha256(Path(db))
    assert before == after
    assert elapsed < 0.15
    series = ctx["daily_chips"]
    assert isinstance(series, list)
    assert len(series) == 30
    assert [row["date"] for row in series] == days
    assert series[0]["date"] < series[-1]["date"]
    assert list(series[-1]) == list(CHIP_ROW_KEYS)
    assert series[-1]["foreign_buy"] == 20
    assert series[-1]["foreign_sell"] == 8
    assert series[0]["foreign_buy"] is None
    assert series[0]["dealer_sell"] is None
    skip = days[5]
    missing = next(row for row in series if row["date"] == skip)
    assert missing["margin_balance"] is None
    assert missing["margin_chg"] is None
    newest = series[-1]
    assert newest["margin_balance"] == 5000 + 29 * 10
    assert newest["margin_chg"] == 10
    chunk = days[-20:]
    closes = [100.0 + days.index(d) for d in chunk]
    vwap = sum(c * 1000 for c in closes) / (1000 * 20)
    assert newest["mkt_vwap_20d"] == pytest.approx(vwap, rel=1e-6)
    old = series[0]
    assert old["mkt_vwap_20d"] is None
    assert ctx["daily_chips_meta"]["window_days"] == 240
    assert "非法人或融資真實持倉成本" in ctx["daily_chips_meta"]["vwap_basis_zh"]
    assert isinstance(ctx["inst_10d"], list) and 1 <= len(ctx["inst_10d"]) <= 10
    assert ctx["inst_10d"][-1]["date"] == days[-1]
    blob = str(ctx)
    for bad in FAKE_COST:
        assert bad not in blob
        assert bad not in series[-1]


def test_daily_chips_empty_etf_missing_table_safe(tmp_path):
    empty = str(tmp_path / "empty.db")
    conn = sqlite3.connect(empty)
    conn.execute("CREATE TABLE daily_quotes(date TEXT, stock_id TEXT, close REAL, volume INTEGER)")
    conn.commit()
    conn.close()
    ctx = cc.build_chip_context(empty, "9999", as_of="20261228", persist=False)
    assert ctx["daily_chips"] == []
    assert ctx["daily_chips_meta"]["window_days"] == 240
    assert ctx["inst_10d"] == []
    missing = str(tmp_path / "no_table.db")
    sqlite3.connect(missing).close()
    ctx2 = cc.build_chip_context(missing, "2330", as_of="20261228", persist=False)
    assert ctx2 is None or ctx2.get("daily_chips") in ([], None)
    etf = str(tmp_path / "etf.db")
    days = _seed_chip_series(etf, sid="0050", n=8)
    conn = sqlite3.connect(etf)
    conn.execute("UPDATE stock_universe SET asset_type='ETF', stock_name='元大台灣50' WHERE stock_id='0050'")
    conn.commit()
    conn.close()
    ctx3 = cc.build_chip_context(etf, "0050", as_of=days[-1], persist=False)
    assert isinstance(ctx3["daily_chips"], list)
    assert ctx3["daily_chips_meta"]["window_days"] == 240
    src = inspect.getsource(cc._connect_ro)
    assert "query_only" in src and "busy_timeout" in src


def test_cold_fetch_minutes_requires_interval(tmp_path):
    db = str(tmp_path / "mins.db")
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE minute_bars(stock_id TEXT, interval TEXT, ts TEXT, o REAL, h REAL, l REAL, c REAL, v REAL)")
    conn.execute("INSERT INTO minute_bars VALUES ('2395','60','202612281300',1,1,1,1,1)")
    conn.execute("INSERT INTO minute_bars VALUES ('2395','30','202612281000',1,1,1,1,1)")
    conn.execute("INSERT INTO minute_bars VALUES ('2395','15','202612241300',1,1,1,1,1)")
    conn.commit()
    conn.close()
    tv2._COLD_NEG.clear()
    assert tv2._cold_fetch_minutes("2395", db, "20261228", interval="15") is False
    tv2._COLD_NEG.clear()
    assert tv2._cold_fetch_minutes("2395", db, "20261228", interval="60") is True
    tv2._COLD_NEG.clear()
    assert tv2._cold_fetch_minutes("2395", db, "20261228", interval="30") is True
    tv2._COLD_NEG.clear()
    assert tv2._cold_fetch_minutes("2395", db, "20261224", interval="15") is True
    src = inspect.getsource(tv2._cold_fetch_minutes)
    assert "CAST(interval AS TEXT)" in src
    assert "interval" in src


def _stale_15m_payload():
    days = ["20261224", "20261225", "20261226", "20261228"]
    daily = [
        {
            "trade_date": d,
            "timestamp": f"{d[:4]}-{d[4:6]}-{d[6:]} 13:00",
            "ohlc_raw": {"o": 100, "h": 101, "l": 99, "c": 100},
            "ohlc_adj": {"o": 100, "h": 101, "l": 99, "c": 100},
            "volume": 10,
        }
        for d in days
    ]
    bars60 = [_minute_bar(d) for d in days]
    bars15 = [_minute_bar("20261224", hm) for hm in ("0915", "0930", "1300")]
    return {
        "meta": {
            "market": "twse",
            "as_of_date": "20261228",
            "latest_daily_date": "20261228",
            "is_liquidity_frozen": False,
            "is_disposition": False,
            "intraday_availability": {"60m": "ok", "15m": "ok"},
        },
        "verdict": {"direction": "bull", "primary_code": "TREND_DRIFT", "mtf_resonance": "unavailable"},
        "levels": {"defense_px": 90.0, "invalidation_px": 85.0, "confirm_px": 110.0, "targets": []},
        "structure_observations": {},
        "holding_view": {},
        "overlay_segments": [],
        "bars_daily": daily,
        "bars_60m": bars60,
        "bars_30m": [_minute_bar(d, "1000") for d in days],
        "bars_15m": bars15,
    }


def test_15m_stale_not_blocked_by_60m_cover(monkeypatch):
    payload = _stale_15m_payload()
    assert tv2._60m_covers_recent_days(payload, "20261228") is True
    assert tv2._15m_needs_memory_fill(payload, "20261228") is True
    mem15 = [
        {"t": f"{d}{hm}", "o": 10, "h": 11, "l": 9, "c": 10.5, "v": 3}
        for d in ("20261224", "20261225", "20261226", "20261228")
        for hm in ("0915", "0930", "0945", "1000", "1300")
    ]
    monkeypatch.setattr(tv2, "_mem_bars", lambda *a, **k: list(mem15))
    out = tv2._hydrate_minutes_from_memory(payload, "2395", "20261228", "15m")
    got = {
        tv2._ymd(b.get("trade_date") or b.get("timestamp") or b.get("t"))
        for b in out.get("bars_15m") or []
    }
    assert "20261228" in got
    assert "20261224" in got
    src = inspect.getsource(tv2.chart_payload_view)
    assert "_15m_needs_memory_fill" in src
    assert "_60m_covers_recent_days" in src
    empty = dict(payload)
    empty["bars_15m"] = []
    assert tv2._15m_needs_memory_fill(empty, "20261228") is True


def test_15m_disposition_and_1260_frozen_skip_hydrate(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("凍結／處置不得記憶體補 15m")

    monkeypatch.setattr(tv2, "_mem_bars", boom)
    frozen = _stale_15m_payload()
    frozen["meta"] = dict(frozen["meta"], is_liquidity_frozen=True)
    same_f = tv2._hydrate_15m_from_memory(frozen, "1260", "20261228")
    assert same_f is frozen or not tv2._15m_needs_memory_fill(frozen, "20261228")
    disp = _stale_15m_payload()
    disp["meta"] = dict(disp["meta"], is_disposition=True)
    same_d = tv2._hydrate_15m_from_memory(disp, "X771", "20261228")
    assert same_d is disp or not (same_d.get("bars_15m") and "20261228" in {
        tv2._ymd(b.get("trade_date")) for b in same_d["bars_15m"]
    } and same_d is not disp)


def _watch_db(tmp_path) -> str:
    path = str(tmp_path / "watch.db")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE stock_universe(stock_id, stock_name, market_type, is_active, asset_type)")
    con.execute(
        "CREATE TABLE daily_quotes(stock_id, date, market, stock_name, close, foreign_net, trust_net, dealer_net)"
    )
    con.execute("CREATE TABLE stock_fine_industry(stock_id TEXT, chain TEXT)")
    con.execute("INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?)",
                ("2330", "20261229", "TW", "台積電", 95.0, 10, 0, 0))
    con.execute("INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?)",
                ("2330", "20261228", "TW", "台積電", 94.0, 8, 0, 0))
    con.execute("INSERT INTO stock_universe VALUES (?,?,?,?,?)", ("2330", "台積電", "TW", 1, "STOCK"))
    con.commit()
    con.close()
    return path


def test_watchlist_quote_freshness_open_vs_after(tmp_path, monkeypatch):
    path = _watch_db(tmp_path)
    monkeypatch.setattr(tv2, "_lookup", lambda *_a, **_k: None)
    monkeypatch.setattr(tv2, "_batch", lambda *_a, **_k: {})
    monkeypatch.setattr(tv2, "_market_open", lambda *_a, **_k: True)
    tv2._BUS = None
    open_now = datetime(2026, 12, 29, 10, 1, tzinfo=tv2.TAIPEI)
    after_now = datetime(2026, 12, 29, 15, 40, tzinfo=tv2.TAIPEI)
    closed_now = datetime(2026, 12, 29, 18, 10, tzinfo=tv2.TAIPEI)
    code, data = tv2.watchlist_quotes_view("2330", now=open_now, db_path=path)
    assert code == 200
    assert data["quotes"][0]["quote_freshness"] == "pending_live"
    tv2._BUS = None
    code2, data2 = tv2.watchlist_quotes_view("2330", now=after_now, db_path=path)
    assert code2 == 200
    assert data2["quotes"][0]["quote_freshness"] == "official_close"
    tv2._BUS = None
    monkeypatch.setattr(tv2, "_market_open", lambda *_a, **_k: False)
    code3, data3 = tv2.watchlist_quotes_view("2330", now=closed_now, db_path=path)
    assert code3 == 200
    assert data3["quotes"][0]["quote_freshness"] == "official_close"
    tv2._BUS = None


def test_anti_patch_new_lines():
    files = (
        ROOT / "stock_risk_brief.py",
        ROOT / "chip_context.py",
        ROOT / "terminal_v2_api.py",
    )
    blob = "\n".join(p.read_text(encoding="utf-8") for p in files)
    for bad in ("if symbol ==", "innerHTML", "一線", "二線", "二三線"):
        assert bad not in blob
    chip_src = (ROOT / "chip_context.py").read_text(encoding="utf-8")
    for bad in FAKE_COST:
        assert bad not in chip_src
    ctx_fn = inspect.getsource(cc.build_chip_context) + inspect.getsource(cc._build_daily_chips)
    assert "if sid ==" not in ctx_fn
    assert "CREATE TABLE" not in inspect.getsource(cc.build_chip_context)
    assert "persist=False" in inspect.getsource(tv2.chart_payload_view)
    src = inspect.getsource(tv2.watchlist_quotes_view)
    assert "_session_open" in src
    assert "pending_live" in src
