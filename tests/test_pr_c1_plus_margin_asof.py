# -*- coding: utf-8 -*-
"""PR C1-PLUS-A：晚間融資補抓與 chip_context inst_as_of／margin_as_of。tmp_path＋mock，零外網。"""
from __future__ import annotations

import inspect
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import chip_context as cc
import main_runner
import official_snapshots as osnap

pytestmark = pytest.mark.smoke
TW = ZoneInfo("Asia/Taipei")
DAY = "20261228"
PRIOR = "20261224"
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
BANNED = (
    r'if symbol ==',
    r'if sid ==',
    "一線",
    "二線",
    "均價 ×",
    "均價×",
    "主力成本",
    "外資成本",
    "投信成本",
    "融資成本",
)


def _dt(hour: int, minute: int, ymd: str = DAY) -> datetime:
    y, m, d = int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8])
    return datetime(y, m, d, hour, minute, tzinfo=TW)


def _chip_db(path: Path) -> str:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE daily_quotes(
            date TEXT, stock_id TEXT, stock_name TEXT, market TEXT,
            open REAL, high REAL, low REAL, close REAL, volume INTEGER,
            pct_change REAL, foreign_net INTEGER, trust_net INTEGER, dealer_net INTEGER,
            PRIMARY KEY(date, stock_id)
        );
        CREATE TABLE daily_margin(
            stock_id TEXT, date TEXT, margin_bal INTEGER, margin_util REAL,
            PRIMARY KEY(stock_id, date)
        );
        CREATE TABLE index_daily(
            date TEXT, symbol TEXT, close REAL, pct_change REAL,
            PRIMARY KEY(date, symbol)
        );
        CREATE TABLE stock_universe(
            stock_id TEXT PRIMARY KEY, stock_name TEXT, asset_type TEXT
        );
        """
    )
    conn.execute("INSERT INTO stock_universe VALUES ('3704','合勤投控','STOCK')")
    conn.execute(
        """INSERT INTO daily_quotes VALUES
           ('20261228','3704','合勤投控','TW',10,11,9,10.5,1000,1.0,50,10,5)"""
    )
    conn.execute(
        """INSERT INTO daily_quotes VALUES
           ('20261224','3704','合勤投控','TW',10,11,9,10,900,0.5,40,8,4)"""
    )
    conn.commit()
    conn.close()
    return str(path)


def test_chip_context_same_day_not_stale(tmp_path):
    db = _chip_db(tmp_path / "c.db")
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO daily_margin VALUES ('3704','20261228',100,12.0)")
    conn.commit()
    conn.close()
    ctx = cc.build_chip_context(db, "3704", as_of=DAY, persist=False)
    assert ctx["as_of"] == DAY
    assert ctx["inst_as_of"] == DAY
    assert ctx["margin_as_of"] == DAY
    assert ctx["margin_stale"] is False


def test_chip_context_margin_behind_inst_stale(tmp_path):
    db = _chip_db(tmp_path / "c.db")
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO daily_margin VALUES ('3704','20261224',80,11.0)")
    conn.commit()
    conn.close()
    ctx = cc.build_chip_context(db, "3704", as_of=DAY, persist=False)
    assert ctx["inst_as_of"] == DAY
    assert ctx["margin_as_of"] == PRIOR
    assert ctx["margin_stale"] is True


def test_chip_context_missing_table_none(tmp_path):
    db = str(tmp_path / "empty.db")
    sqlite3.connect(db).close()
    ctx = cc.build_chip_context(db, "3704", as_of=DAY, persist=False)
    assert ctx["inst_as_of"] is None
    assert ctx["margin_as_of"] is None
    assert ctx["margin_stale"] is False


def test_chip_context_query_only_readonly(tmp_path):
    db = _chip_db(tmp_path / "ro.db")
    src = inspect.getsource(cc._connect_ro)
    assert "query_only" in src and "ON" in src
    conn = cc._connect_ro(db)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("CREATE TABLE blocked(x INTEGER)")
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO daily_quotes(date, stock_id) VALUES ('x','y')")
    finally:
        conn.close()


def _seed_margin(db: str, day: str, n: int, bal0: int = 100) -> None:
    osnap.ensure_schema(db)
    conn = sqlite3.connect(db)
    now = "t"
    for i in range(n):
        sid = str(1000 + i)
        bal = bal0 + i
        conn.execute(
            """
            INSERT OR REPLACE INTO daily_margin(
                stock_id, date, margin_bal, margin_limit, margin_util,
                short_bal, short_limit, short_util, source, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (sid, day, bal, 10000, 1.0, 0, 10000, 0.0, "twse_margn", now),
        )
    conn.commit()
    conn.close()


def _block_snap_net(monkeypatch, margn_rows):
    def fake_fetch(url, **_k):
        u = str(url)
        if "MI_MARGN" in u and "rwd" not in u.lower():
            return margn_rows
        return []

    monkeypatch.setattr(osnap, "fetch_json", fake_fetch)
    monkeypatch.setattr(osnap, "fetch_mis_etf_payload", lambda: {})
    monkeypatch.setattr(osnap, "fetch_etf_div_payload", lambda: {})
    monkeypatch.setattr(osnap, "fetch_fmtqik_rwd", lambda *_a, **_k: [])
    monkeypatch.setattr(osnap, "fill_missing_etf_nav", lambda *_a, **_k: 0)
    monkeypatch.setattr(
        osnap, "sync_market_margin_daily", lambda *_a, **_k: {"wrote": 0, "errors": {}}
    )
    monkeypatch.setattr(
        osnap, "ensure_index_fmtqik_through", lambda *_a, **_k: {"wrote": 0}
    )
    monkeypatch.setattr(
        "trading_calendar.fuse_end_trading_date", lambda now=None: DAY
    )


def test_official_stale_margin_not_stamped_as_target(tmp_path, monkeypatch):
    db = str(tmp_path / "m.db")
    _seed_margin(db, PRIOR, 12, bal0=50)
    rows = [
        {
            "股票代號": str(1000 + i),
            "融資今日餘額": str(50 + i),
            "融資限額": "10000",
            "融券今日餘額": "0",
            "融券限額": "10000",
        }
        for i in range(12)
    ]
    _block_snap_net(monkeypatch, rows)
    out = osnap.sync_official_snapshots(db)
    assert out["margin_incomplete"] is True
    assert out["margin_date"] == PRIOR
    conn = sqlite3.connect(db)
    n_today = conn.execute(
        "SELECT COUNT(*) FROM daily_margin WHERE date=?", (DAY,)
    ).fetchone()[0]
    conn.close()
    assert int(n_today) == 0
    assert osnap.is_daily_margin_current(db, DAY) is False


def test_official_current_margin_and_is_current(tmp_path, monkeypatch):
    db = str(tmp_path / "m.db")
    osnap.ensure_schema(db)
    rows = [
        {
            "股票代號": str(1000 + i),
            "Date": "1151228",
            "融資今日餘額": str(200 + i),
            "融資限額": "10000",
            "融券今日餘額": "0",
            "融券限額": "10000",
        }
        for i in range(500)
    ]
    _block_snap_net(monkeypatch, rows)
    out = osnap.sync_official_snapshots(db)
    assert out["margin_incomplete"] is False
    assert out["margin_date"] == DAY
    assert osnap.is_daily_margin_current(db, DAY) is True


def _bare_runner(tmp_path) -> main_runner.MainRunner:
    runner = main_runner.MainRunner.__new__(main_runner.MainRunner)
    runner.db_path = str(tmp_path / "r.db")
    Path(runner.db_path).write_bytes(b"")
    sqlite3.connect(runner.db_path).close()
    return runner


@pytest.fixture(autouse=True)
def _reset_margin_state():
    main_runner._EVENING_MARGIN_STATE.clear()
    yield
    main_runner._EVENING_MARGIN_STATE.clear()


def test_evening_catchup_skips_1630_and_2010(tmp_path, monkeypatch):
    runner = _bare_runner(tmp_path)
    monkeypatch.setattr("tw_holidays.closed_tw_session", lambda *a, **k: None)
    called = {"n": 0}

    def boom(*_a, **_k):
        called["n"] += 1
        raise AssertionError("不該抓")

    monkeypatch.setattr("official_snapshots.sync_official_snapshots", boom)
    a = runner._maybe_evening_margin_catchup(now=_dt(16, 30))
    b = runner._maybe_evening_margin_catchup(now=_dt(20, 10))
    assert a["ran"] is False and a["skipped"] == "blackout"
    assert b["ran"] is False and b["skipped"] == "before_2040"
    assert called["n"] == 0


def test_evening_catchup_skips_closed_and_current(tmp_path, monkeypatch):
    runner = _bare_runner(tmp_path)
    monkeypatch.setattr(
        "tw_holidays.closed_tw_session",
        lambda *a, **k: {"ymd": DAY, "zh": "假日"},
    )
    called = {"n": 0}
    monkeypatch.setattr(
        "official_snapshots.sync_official_snapshots",
        lambda *_a, **_k: called.__setitem__("n", called["n"] + 1) or {},
    )
    closed = runner._maybe_evening_margin_catchup(now=_dt(20, 45))
    assert closed["ran"] is False and closed["skipped"] == "closed"

    monkeypatch.setattr("tw_holidays.closed_tw_session", lambda *a, **k: None)
    monkeypatch.setattr(
        "official_snapshots.is_daily_margin_current", lambda *_a, **_k: True
    )
    cur = runner._maybe_evening_margin_catchup(now=_dt(20, 45))
    assert cur["ran"] is False and cur["skipped"] == "current"
    assert called["n"] == 0


def test_evening_catchup_2045_triggers_and_cooldown(tmp_path, monkeypatch):
    runner = _bare_runner(tmp_path)
    monkeypatch.setattr("tw_holidays.closed_tw_session", lambda *a, **k: None)
    monkeypatch.setattr(
        "official_snapshots.is_daily_margin_current", lambda *_a, **_k: False
    )
    monkeypatch.setattr(
        "trading_calendar.fuse_end_trading_date", lambda now=None: DAY
    )
    ticks = {"n": 0}

    def fail_sync(*_a, **_k):
        ticks["n"] += 1
        raise RuntimeError("twse down")

    monkeypatch.setattr("official_snapshots.sync_official_snapshots", fail_sync)
    mono = {"t": 1000.0}
    monkeypatch.setattr(main_runner.time, "monotonic", lambda: mono["t"])
    first = runner._maybe_evening_margin_catchup(now=_dt(20, 45))
    assert first["ran"] is False
    assert first["skipped"] == "error"
    assert ticks["n"] == 1
    second = runner._maybe_evening_margin_catchup(now=_dt(20, 46))
    assert second["ran"] is False and second["skipped"] == "cooldown"
    assert ticks["n"] == 1
    mono["t"] = 1000.0 + 15 * 60 + 1
    third = runner._maybe_evening_margin_catchup(now=_dt(21, 1))
    assert third["skipped"] == "error"
    assert ticks["n"] == 2
    mono["t"] = 1000.0 + 30 * 60 + 2
    fourth = runner._maybe_evening_margin_catchup(now=_dt(21, 16))
    assert ticks["n"] == 3
    mono["t"] = 1000.0 + 45 * 60 + 3
    fifth = runner._maybe_evening_margin_catchup(now=_dt(21, 31))
    assert fifth["skipped"] == "max_retries"
    assert ticks["n"] == 3


def test_evening_catchup_2045_runs_when_not_current(tmp_path, monkeypatch):
    runner = _bare_runner(tmp_path)
    monkeypatch.setattr("tw_holidays.closed_tw_session", lambda *a, **k: None)
    flags = {"current": False}

    def is_cur(*_a, **_k):
        return flags["current"]

    def sync(*_a, **_k):
        flags["current"] = True
        return {"margin_date": DAY, "margin_incomplete": False, "margin": 500}

    monkeypatch.setattr("official_snapshots.is_daily_margin_current", is_cur)
    monkeypatch.setattr("official_snapshots.sync_official_snapshots", sync)
    monkeypatch.setattr(
        "trading_calendar.fuse_end_trading_date", lambda now=None: DAY
    )
    out = runner._maybe_evening_margin_catchup(now=_dt(20, 45))
    assert out["ran"] is True
    assert out["ok"] is True
    again = runner._maybe_evening_margin_catchup(now=_dt(20, 50))
    assert again["ran"] is False
    assert again["skipped"] == "current"


def test_anti_patch_new_lines_and_no_fake_cost():
    blob = "\n".join(
        [
            (ROOT / "official_snapshots.py").read_text(encoding="utf-8"),
            (ROOT / "main_runner.py").read_text(encoding="utf-8"),
            (ROOT / "chip_context.py").read_text(encoding="utf-8"),
        ]
    )
    for token in BANNED:
        assert token not in blob, token
    catch = inspect.getsource(main_runner.MainRunner._maybe_evening_margin_catchup)
    assert "_run_post_fuse_silent_tracks" not in catch
    assert "CORE_AFTER_FUSE" not in catch
    assert "leave_zero" not in catch
    assert "golden_buy" not in catch
    assert "20 * 60 + 40" in catch or "20:40" in catch
    parse_src = inspect.getsource(osnap.parse_twse_margin)
    assert "成本" not in parse_src
    assert "query_only" in inspect.getsource(cc._connect_ro)
    assert "inst_as_of" in inspect.getsource(cc.build_chip_context)
    assert "margin_stale" in inspect.getsource(cc.build_chip_context)
    if PROD_DB.is_file():
        # 讀路徑不得寫正式庫；此測只確認函式存在。
        assert osnap.is_daily_margin_current.__name__ == "is_daily_margin_current"
