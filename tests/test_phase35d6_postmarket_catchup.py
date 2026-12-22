# -*- coding: utf-8 -*-
"""Phase 3.5D-6：盤後下游冪等補跑、台股指數週末列。全用臨時庫與 mock。"""
from __future__ import annotations

import inspect
import io
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import data_hygiene
import intraday_coverage
import main_runner
import taiwan_market
from intraday_coverage import CORE_SIDS
from main_runner import MainRunner

ROOT = Path(__file__).resolve().parents[1]
DAY = "20261218"
TOP = "3008"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setenv("WAYNE_SKIP_POLLING", "1")
    monkeypatch.setattr("trading_calendar.fuse_end_trading_date", lambda now=None: DAY)
    intraday_coverage._COVERAGE_CACHE.update({"at": 0.0, "key": None, "payload": None})
    before = dict(data_hygiene._LAST)
    yield
    data_hygiene._LAST.clear()
    data_hygiene._LAST.update(before)


def _market_db(path: Path, days=("20261217", DAY)) -> str:
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, market TEXT, volume REAL,"
        " foreign_net REAL, trust_net REAL, dealer_net REAL)"
    )
    for day in days:
        con.executemany(
            "INSERT INTO daily_quotes VALUES (?,?,?,100,1,0,0)",
            [(day, str(1000 + i), "TW" if i < 900 else "TWO") for i in range(1600)],
        )
    con.execute("CREATE TABLE daily_sector_flow (date TEXT, industry TEXT)")
    con.execute(
        "CREATE TABLE minute_bars (stock_id TEXT, interval TEXT, ts TEXT, o REAL, h REAL,"
        " l REAL, c REAL, v REAL)"
    )
    con.commit()
    con.close()
    return str(path)


def _add_minutes(db: str, sids) -> None:
    con = sqlite3.connect(db)
    for sid in sids:
        for interval in ("30", "60"):
            con.execute("INSERT INTO minute_bars VALUES (?,?,?,1,1,1,1,5)", (sid, interval, DAY + "0900"))
    con.commit()
    con.close()


def _write_live_rows(db: str) -> None:
    dest = Path(db).parent / "shadow_eval"
    dest.mkdir(exist_ok=True)
    for name, sid in (("snapshots.jsonl", "2330"), ("scanner_snapshots.jsonl", TOP)):
        (dest / name).write_text(
            json.dumps({"as_of": DAY, "symbol": sid, "is_live": True}) + "\n", encoding="utf-8"
        )


@pytest.fixture()
def rig(tmp_path, monkeypatch):
    """臨時庫上的 MainRunner：下游三步換成只寫臨時檔的假件，其餘走真程式。"""
    db = _market_db(tmp_path / "m.db")
    calls: list = []

    def fake_flow(path, ymd=None, lookback=8, dates=None):
        calls.append(("sector_flow", tuple(dates)))
        con = sqlite3.connect(path)
        con.execute("INSERT INTO daily_sector_flow VALUES (?, 'x')", (dates[0],))
        con.commit()
        con.close()
        return 1

    def fake_persist(self, as_of):
        calls.append(("snapshots", as_of))
        _write_live_rows(self.db_path)

    def fake_refresh(path, *, as_of="", symbols=None):
        calls.append(("minutes", as_of))
        _add_minutes(path, list(CORE_SIDS) + intraday_coverage.scanner_top10_from_snapshots(path, as_of))
        return {"ok": True, "saved": 0, "as_of": as_of}

    monkeypatch.setattr("money_flow.recompute_sector_flow", fake_flow)
    monkeypatch.setattr(MainRunner, "_persist_live_eval_snapshots", fake_persist)
    monkeypatch.setattr("intraday_coverage.refresh_coverage_minutes", fake_refresh)

    runner = MainRunner.__new__(MainRunner)
    runner.db_path = db
    runner.today_str = DAY
    runner.fetcher = None
    runner.demote_premature_increment_success = lambda **_k: 0
    runner._refresh_official_sidecars = lambda: None
    runner._run_post_fuse_silent_tracks = lambda *_a, **_k: {}
    runner._refresh_screener_market_fields = lambda **_k: None
    runner._mark_pipeline = lambda *_a, **_k: None
    monkeypatch.setattr("tw_holidays.closed_tw_session", lambda *a, **k: None)
    return runner, db, calls


def _early_return_path(runner, monkeypatch, path_name: str) -> None:
    if path_name == "already_completed":
        runner.already_completed_today = lambda *_a: True
        return
    runner.already_completed_today = lambda *_a: False
    runner._increment_ok = lambda _h: True
    monkeypatch.setattr("import_health.audit_import", lambda *a, **k: {"tw": 900, "two": 700, "em": 300})

    def no_claim(*_a, **_k):
        raise AssertionError("柱齊路徑不應認領融合")

    runner.try_claim_pipeline = no_claim


@pytest.mark.parametrize("path_name", ["already_completed", "bars_ready"])
def test_early_return_paths_fill_gaps_in_order_then_skip(rig, monkeypatch, path_name):
    runner, db, calls = rig
    _early_return_path(runner, monkeypatch, path_name)
    _add_minutes(db, CORE_SIDS)
    # 60 秒快取裡是「沒有掃描前排＝已齊」；快照補寫後不可沿用
    assert intraday_coverage.intraday_coverage_summary(db, target_date=DAY)["scanner_top10_expected"] == 0

    assert runner.run_increment_job(skip_if_done=True, notify=False) is True
    assert calls == [("sector_flow", (DAY,)), ("snapshots", DAY), ("minutes", DAY)]
    summary = intraday_coverage.intraday_coverage_summary(db, target_date=DAY, fresh=True)
    assert summary["scanner_top10_expected"] == 1
    assert summary["scanner_top10_covered_60m"] == 1

    calls.clear()
    snap = Path(db).parent / "shadow_eval" / "scanner_snapshots.jsonl"
    before = snap.read_bytes()
    assert runner.run_increment_job(skip_if_done=True, notify=False) is True
    assert calls == []
    assert snap.read_bytes() == before
    assert intraday_coverage._read_last_refresh_at(db) is None


def test_only_missing_step_runs(rig):
    runner, db, calls = rig
    _write_live_rows(db)
    con = sqlite3.connect(db)
    con.execute("INSERT INTO daily_sector_flow VALUES (?, 'x')", (DAY,))
    con.commit()
    con.close()
    report = runner._ensure_postmarket_downstream()
    assert report["ran"] == ["minutes"]
    assert calls == [("minutes", DAY)]


def test_no_chips_means_sector_flow_not_applicable(rig):
    runner, db, calls = rig
    con = sqlite3.connect(db)
    con.execute("UPDATE daily_quotes SET foreign_net=0")
    con.commit()
    con.close()
    runner._ensure_postmarket_downstream()
    assert [c[0] for c in calls] == ["snapshots", "minutes"]


def test_main_fuse_refetches_minutes_even_when_covered(rig):
    runner, db, calls = rig
    _write_live_rows(db)
    _add_minutes(db, list(CORE_SIDS) + [TOP])
    con = sqlite3.connect(db)
    con.execute("INSERT INTO daily_sector_flow VALUES (?, 'x')", (DAY,))
    con.commit()
    con.close()
    assert runner._ensure_postmarket_downstream()["skipped"] == "complete"
    assert calls == []
    assert runner._ensure_postmarket_downstream(refresh_minutes=True)["ran"] == ["minutes"]
    assert calls == [("minutes", DAY)]
    src = inspect.getsource(MainRunner.run_daily_increment)
    assert "_ensure_postmarket_downstream(refresh_minutes=True)" in src
    assert "refresh_coverage_minutes(" not in src
    assert "_persist_live_eval_snapshots(" not in src


def test_concurrent_second_entry_skips_and_lock_is_released(rig):
    runner, db, calls = rig
    lock = main_runner._POSTMARKET_DOWNSTREAM_LOCK
    assert lock.acquire(blocking=False)
    try:
        assert runner._ensure_postmarket_downstream()["skipped"] == "busy"
        assert calls == []
        assert lock.locked()
    finally:
        lock.release()
    nested = []
    original = MainRunner._persist_live_eval_snapshots

    def reentrant(self, as_of):
        nested.append(self._ensure_postmarket_downstream()["skipped"])
        original(self, as_of)

    runner._persist_live_eval_snapshots = reentrant.__get__(runner)
    runner._ensure_postmarket_downstream()
    assert nested == ["busy"]
    assert [c[0] for c in calls] == ["sector_flow", "snapshots", "minutes"]
    assert not lock.locked()


def test_failing_step_does_not_block_the_rest_and_releases_lock(rig):
    runner, db, calls = rig

    def boom(_as_of):
        raise RuntimeError("scan failed")

    runner._persist_live_eval_snapshots = boom
    report = runner._ensure_postmarket_downstream()
    assert report["failed"] == ["snapshots"]
    assert report["ran"] == ["sector_flow", "minutes"]
    assert not main_runner._POSTMARKET_DOWNSTREAM_LOCK.locked()


def test_unfillable_gap_is_not_retried_every_minute(rig, monkeypatch):
    runner, _db, calls = rig
    clock = [1000.0]
    monkeypatch.setattr(main_runner.time, "monotonic", lambda: clock[0])
    runner._persist_live_eval_snapshots = lambda as_of: calls.append(("snapshots", as_of))  # 掃描 0 檔
    runner._ensure_postmarket_downstream()

    calls.clear()
    clock[0] += 60
    report = runner._ensure_postmarket_downstream()
    assert report["ran"] == [] and calls == []

    clock[0] += main_runner._POSTMARKET_RETRY_COOLDOWN_SEC
    assert runner._ensure_postmarket_downstream()["ran"] == ["snapshots"]

    calls.clear()
    runner._ensure_postmarket_downstream(refresh_minutes=True)
    assert [c[0] for c in calls] == ["snapshots", "minutes"]


@pytest.mark.parametrize("reason", ["closed", "claim_failed"])
def test_closed_day_and_claim_failure_never_backfill(rig, monkeypatch, reason):
    runner, db, calls = rig
    if reason == "closed":
        monkeypatch.setattr(
            "tw_holidays.closed_tw_session", lambda *a, **k: {"ymd": "20261219", "zh": "休市"}
        )
        monkeypatch.setattr("tw_holidays.refresh_tw_holiday_calendar", lambda *_a: {})
        monkeypatch.setattr("tw_holidays.refresh_tw_typhoon_halt", lambda *_a: {})
        monkeypatch.setattr("emerging_quotes.sync_emerging_quotes", lambda *a, **k: {})
        monkeypatch.setattr("import_health.audit_import", lambda *a, **k: {})
        runner._increment_ok = lambda _h: True
    else:
        runner.already_completed_today = lambda *_a: False
        runner._increment_ok = lambda _h: False
        monkeypatch.setattr("import_health.audit_import", lambda *a, **k: {})
        runner.try_claim_pipeline = lambda *a, **k: False
    before = Path(db).read_bytes()
    assert runner.run_increment_job(skip_if_done=True, notify=False) is True
    assert calls == []
    assert Path(db).read_bytes() == before
    assert not (Path(db).parent / "shadow_eval").exists()


@pytest.mark.parametrize("target", ["20261219", "20261220", "20261221", "20261216"])
def test_target_day_must_be_a_completed_tw_session(rig, target):
    runner, db, calls = rig
    assert runner._ensure_postmarket_downstream(target)["skipped"] == "no_completed_session"
    assert calls == []


def test_intraday_partial_day_is_never_the_target(rig):
    runner, db, calls = rig
    con = sqlite3.connect(db)
    con.execute("INSERT INTO daily_quotes VALUES ('20261221','2330','TW',1,1,0,0)")
    con.commit()
    con.close()
    assert runner._postmarket_target_day() == DAY


def _stamp(day: str) -> int:
    return int(datetime.strptime(day + "0900", "%Y%m%d%H%M").replace(tzinfo=ZoneInfo("Asia/Taipei")).timestamp())


# 2019-01-19 是 2020 前的週六；20261219/20 是週六日
_FEED_DAYS = ["20190118", "20190119", "20261217", "20261218", "20261219", "20261220", "20261221"]


def _offline_sync(monkeypatch) -> None:
    monkeypatch.setattr(taiwan_market, "_fetch_twse_index_close", lambda _d: None)
    monkeypatch.setattr(taiwan_market, "_backfill_zero_index_volumes", lambda *a, **k: 0)
    monkeypatch.setattr("official_snapshots.ensure_index_fmtqik_through", lambda *a, **k: {})


def _index_rows(db: str, symbol: str):
    con = sqlite3.connect(db)
    rows = con.execute(
        "SELECT date, close, pct_change FROM index_daily WHERE symbol=? ORDER BY date", (symbol,)
    ).fetchall()
    con.close()
    return rows


def test_sync_index_daily_blocks_weekend_stamps_and_leaves_fx(tmp_path, monkeypatch):
    db = str(tmp_path / "ix.db")
    taiwan_market.ensure_index_daily_table(db)
    con = sqlite3.connect(db)
    for day in ("20261219", "20261220"):
        con.execute("INSERT INTO index_daily(date,symbol,close,updated_at) VALUES (?, 'USDJPY', 150, 't')", (day,))
    con.commit()
    con.close()
    closes = [100.0, 101.0, 110.0, 120.0, 999.0, 998.0, 132.0]

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            quote = {k: list(closes) for k in ("open", "high", "low", "close", "volume")}
            block = {"timestamp": [_stamp(d) for d in _FEED_DAYS], "indicators": {"quote": [quote]}}
            return {"chart": {"result": [block]}}

    monkeypatch.setattr(taiwan_market._SESSION, "get", lambda *a, **k: _Resp())
    _offline_sync(monkeypatch)
    assert taiwan_market.sync_index_daily(db)["ok"] is True

    twii = _index_rows(db, "TWII")
    assert [r[0] for r in twii] == ["20190118", "20190119", "20261217", "20261218", "20261221"]
    assert twii[-1][2] == pytest.approx(10.0)
    assert [(r[0], r[1]) for r in _index_rows(db, "USDJPY")] == [("20261219", 150), ("20261220", 150)]


def test_sync_index_daily_write_point_rejects_weekend_frame(tmp_path, monkeypatch):
    import pandas as pd

    db = str(tmp_path / "ix.db")
    frame = pd.DataFrame(
        [
            {"date": d, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0, "pct_change": 0.0}
            for d in ("20261218", "20261219", "20261220", "20261221")
        ]
    )
    monkeypatch.setattr(taiwan_market, "_fetch_index_daily", lambda *_a, **_k: frame)
    _offline_sync(monkeypatch)
    assert taiwan_market.sync_index_daily(db)["rows"] == 2
    assert [r[0] for r in _index_rows(db, "TWII")] == ["20261218", "20261221"]


@pytest.mark.parametrize(
    "symbol,day,blocked",
    [
        ("TWII", "20261220", True),
        ("OTC", "20261219", True),
        ("TPEX", "20261220", True),
        ("TWII", "20190119", False),
        ("TWII", "20261218", False),
        ("USDJPY", "20261220", False),
        ("USDTWD", "20261220", False),
        ("SOX", "20261220", False),
    ],
)
def test_off_session_predicate(symbol, day, blocked):
    assert taiwan_market.is_tw_index_off_session(symbol, day) is blocked


def _sunday_db(path: Path) -> str:
    """20261012 週一是假日（日 K 前後有、當天沒有）；20261101 週日有週一列。"""
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, close REAL, open REAL, pct_change REAL, source TEXT)")
    con.executemany(
        "INSERT INTO daily_quotes (date, stock_id, close, open) VALUES (?, '2330', 100, 100)",
        [(d,) for d in ("20261008", "20261013", "20261030", "20261102", "20261103")],
    )
    con.execute("CREATE TABLE ex_rights (stock_id TEXT, ex_date TEXT, kind TEXT, factor REAL, ref_price REAL, source TEXT)")
    con.execute("CREATE TABLE index_daily (date TEXT, symbol TEXT, close REAL, pct_change REAL)")
    rows = [("20261030", "TWII"), ("20261101", "TWII"), ("20261102", "TWII"), ("20261011", "TWII"),
            ("20261101", "OTC"), ("20261102", "OTC"), ("20261101", "USDJPY"), ("20261101", "USDTWD")]
    con.executemany("INSERT INTO index_daily VALUES (?,?,1,0)", rows)
    con.commit()
    con.close()
    return str(path)


def _health_body(db: str, monkeypatch) -> dict:
    import main

    monkeypatch.setenv("WAYNE_DB_PATH", db)
    handler = main.HealthHandler.__new__(main.HealthHandler)
    handler.path = "/health"
    handler.wfile = io.BytesIO()
    handler.send_response = lambda *_a: None
    handler.send_header = lambda *_a: None
    handler.end_headers = lambda: None
    handler.do_GET()
    return json.loads(handler.wfile.getvalue().decode("utf-8"))


def test_boot_hygiene_clears_tw_sunday_rows_idempotently(tmp_path, monkeypatch):
    db = _sunday_db(tmp_path / "wayne.db")
    first = data_hygiene.run_boot_data_hygiene(db)
    assert first["twii_sunday"] == {"removed": 3, "remaining": 0}
    assert data_hygiene.health_hygiene_summary(db)["last_twii_sunday_removed"] == 3
    second = data_hygiene.run_boot_data_hygiene(db)
    assert second["twii_sunday"] == {"removed": 0, "remaining": 0}

    assert [r[0] for r in _index_rows(db, "TWII")] == ["20261030", "20261102"]
    assert [r[0] for r in _index_rows(db, "OTC")] == ["20261102"]
    assert [r[0] for r in _index_rows(db, "USDJPY")] == ["20261101"]
    assert [r[0] for r in _index_rows(db, "USDTWD")] == ["20261101"]

    body = _health_body(db, monkeypatch)["data_hygiene"]
    assert body["twii_sunday_rows_remaining"] == 0
    assert body["last_twii_sunday_removed"] == 0
    for key in ("dirty_pct_remaining", "fake_heuristic_remaining", "corrupt_files_count",
                "last_hygiene_ok", "last_hygiene_at"):
        assert key in body
    assert body["last_hygiene_ok"] is True


def test_sunday_row_without_monday_on_a_trading_monday_is_kept(tmp_path, caplog):
    db = _sunday_db(tmp_path / "wayne.db")
    con = sqlite3.connect(db)
    con.execute("DELETE FROM index_daily WHERE symbol='TWII' AND date='20261102'")
    con.commit()
    with caplog.at_level("WARNING"):
        got = data_hygiene.clean_twii_sunday_rows(con)
    con.close()
    assert got == {"removed": 2, "remaining": 1}
    assert "20261101" in [r[0] for r in _index_rows(db, "TWII")]
    assert "週日列保留" in caplog.text


def test_no_symbol_special_case_or_fake_stamp_patches():
    for name in ("main_runner.py", "taiwan_market.py", "data_hygiene.py", "intraday_coverage.py", "main.py"):
        text = (ROOT / name).read_text(encoding="utf-8")
        for banned in ('symbol == "TWII"', "symbol == 'TWII'", 'mode="floor"', "invalidation_separated_by_tick"):
            assert banned not in text, (name, banned)
    for fn in (MainRunner._ensure_postmarket_downstream, MainRunner._postmarket_target_day):
        src = inspect.getsource(fn)
        assert "last_refresh" not in src
        assert "sleep(" not in src
