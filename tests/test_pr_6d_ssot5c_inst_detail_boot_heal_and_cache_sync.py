# -*- coding: utf-8 -*-
"""PR 6D-SSOT-5C：開機／休市法人買賣明細非阻塞自癒與快取競態淘汰。

臨時 SQLite／monkeypatch；零寫正式庫、不打外網。
"""
from __future__ import annotations

import hashlib
import inspect
import json
import logging
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

import agent_quote_truth as aqt
import chips
import terminal_v2_api as api
from main_runner import MainRunner

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
LEAVE_ZERO = (
    ROOT / "decision_card_signals.py",
    ROOT / "leave_zero_layers.py",
    ROOT / "winrate_buypoint.py",
)
LEAVE_ZERO_MAIN_SHA256 = {
    "decision_card_signals.py": "546d2880177e304eec7b8b52d6e43ae17065de00ecc74769999404be4597dc9d",
    "leave_zero_layers.py": "4405835a1bfface84052bc39d673780c96487e6c246a92cccba332125608ab51",
    "winrate_buypoint.py": "1887b530807462087173764ba6dd0a5d440f7ec94dcc50ade6f2402fc60a810c",
}
PROD_PY = (
    ROOT / "main_runner.py",
    ROOT / "agent_quote_truth.py",
    ROOT / "chips.py",
    ROOT / "terminal_v2_api.py",
)
DAY = "20261231"
BANNED = ("if symbol ==", 'mode="floor"', "invalidation_separated_by_tick")
DETAIL_DDL = """
CREATE TABLE daily_inst_detail (
    date TEXT NOT NULL, stock_id TEXT NOT NULL,
    foreign_buy REAL, foreign_sell REAL, foreign_net REAL,
    trust_buy REAL, trust_sell REAL, trust_net REAL,
    dealer_buy REAL, dealer_sell REAL, dealer_net REAL,
    source TEXT, updated_at TEXT, PRIMARY KEY(date, stock_id)
)
"""
QUOTES_DDL = """
CREATE TABLE daily_quotes (
    date TEXT NOT NULL, stock_id TEXT NOT NULL, stock_name TEXT, market TEXT,
    open REAL, high REAL, low REAL, close REAL, volume REAL,
    turnover_k REAL, pct_change REAL, avg_price REAL,
    foreign_net REAL, trust_net REAL, dealer_net REAL,
    source TEXT, fetched_at TEXT,
    PRIMARY KEY(date, stock_id)
)
"""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.is_file() else None


def _sid(i: int) -> str:
    return f"{i:04d}"


def _open_tmp(tmp_path, name="ssot5c.db"):
    path = str(tmp_path / name)
    con = sqlite3.connect(path)
    con.execute(QUOTES_DDL)
    return path, con


def _insert_quote_nets(con, day: str, n: int, *, with_net: bool = True) -> None:
    fn = 8 if with_net else 0
    for i in range(n):
        con.execute(
            "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                day,
                _sid(i),
                "測",
                "TW",
                10,
                11,
                9,
                10,
                1,
                10,
                0,
                10,
                fn,
                1 if with_net else 0,
                0,
                "twse",
                "",
            ),
        )


def _insert_detail(con, day: str, n: int) -> None:
    for i in range(n):
        con.execute(
            """INSERT INTO daily_inst_detail(
                date, stock_id, foreign_buy, foreign_sell, foreign_net,
                trust_buy, trust_sell, trust_net, dealer_buy, dealer_sell, dealer_net,
                source, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (day, _sid(i), 12, 4, 8, 2, 1, 1, 0, 0, 0, "t86", ""),
        )


def _runner(path: str) -> MainRunner:
    dummy = object.__new__(MainRunner)
    dummy.db_path = path
    return dummy


def test_boot_heal_triggers_when_net_filled_detail_missing(tmp_path, monkeypatch):
    path, con = _open_tmp(tmp_path)
    con.executescript(DETAIL_DDL)
    _insert_quote_nets(con, DAY, 120)
    con.commit()
    con.close()
    monkeypatch.setenv("WAYNE_CHIPS_HEAL_LIVE", "1")
    monkeypatch.setattr("trading_calendar.fuse_end_trading_date", lambda now=None: DAY)

    def fake_ensure(db_path=None, now=None, lookback_open_days=8):
        con2 = sqlite3.connect(db_path)
        _insert_detail(con2, DAY, 120)
        con2.commit()
        con2.close()
        return {"ok": True, "fuse_end": DAY, "skipped": ""}

    monkeypatch.setattr(aqt, "ensure_chips_at_fuse_end", fake_ensure)
    monkeypatch.setattr("agent_quote_truth.ensure_chips_at_fuse_end", fake_ensure)
    out = _runner(path)._maybe_heal_inst_detail_at_fuse_end(as_of=DAY, blocking=True)
    assert out["needed"] is True
    assert out["started"] is True
    assert chips.inst_detail_covers_date(path, DAY) is True
    con = sqlite3.connect(path)
    n = chips._inst_detail_row_count(con, DAY)
    con.close()
    assert n >= 100


def test_boot_heal_skips_when_net_and_detail_ready(tmp_path, monkeypatch):
    path, con = _open_tmp(tmp_path)
    con.executescript(DETAIL_DDL)
    _insert_quote_nets(con, DAY, 120)
    _insert_detail(con, DAY, 120)
    con.commit()
    con.close()
    monkeypatch.setenv("WAYNE_CHIPS_HEAL_LIVE", "1")
    calls: list[str] = []

    def fake_ensure(**kwargs):
        calls.append("hit")
        return {"ok": True}

    monkeypatch.setattr("agent_quote_truth.ensure_chips_at_fuse_end", fake_ensure)
    out = _runner(path)._maybe_heal_inst_detail_at_fuse_end(as_of=DAY, blocking=True)
    assert out["needed"] is False
    assert out.get("skipped") == "detail_covers"
    assert calls == []


def test_holiday_closed_and_boot_wiring():
    init_src = inspect.getsource(MainRunner.__init__)
    incr_src = inspect.getsource(MainRunner.run_increment_job)
    heal_src = inspect.getsource(MainRunner._maybe_heal_inst_detail_at_fuse_end)
    assert "_maybe_heal_inst_detail_at_fuse_end" in init_src
    assert "blocking=False" in init_src
    assert "ensure_daily_inst_detail_table_at" in init_src
    assert "cap_closed" in incr_src
    assert incr_src.count("_maybe_heal_inst_detail_at_fuse_end") >= 2
    assert "daemon=True" in heal_src
    assert "PYTEST_CURRENT_TEST" in heal_src
    assert "ensure_chips_at_fuse_end" in heal_src
    assert "ensure_daily_inst_detail_table_at" in heal_src


def test_missing_20261231_detail_rows_not_covered(tmp_path, caplog):
    path, con = _open_tmp(tmp_path, "missing-rows.db")
    con.executescript(DETAIL_DDL)
    _insert_quote_nets(con, DAY, 120)
    con.commit()
    con.close()
    with caplog.at_level(logging.WARNING):
        assert chips.inst_detail_covers_date(path, DAY) is False
    assert any("daily_inst_detail 未齊" in rec.getMessage() for rec in caplog.records)


def test_inst_detail_query_error_warns_and_unfilled(tmp_path, monkeypatch, caplog):
    path, con = _open_tmp(tmp_path, "query-err.db")
    con.executescript(DETAIL_DDL)
    _insert_quote_nets(con, DAY, 120)
    _insert_detail(con, DAY, 120)
    con.commit()
    con.close()

    def _boom(conn, date_str):
        raise sqlite3.OperationalError("simulated query fail")

    monkeypatch.setattr(chips, "_inst_detail_row_count", _boom)
    with caplog.at_level(logging.WARNING):
        assert chips.inst_detail_covers_date(path, DAY) is False
    assert any("讀 daily_inst_detail 失敗" in rec.getMessage() for rec in caplog.records)


def test_upsert_skips_missing_table_and_boot_ensure_creates(tmp_path, monkeypatch):
    path, con = _open_tmp(tmp_path, "legacy-no-table.db")
    payload = {
        "2330": {
            "foreign_net": 8,
            "trust_net": 1,
            "dealer_net": 0,
            "foreign_buy": 12,
            "foreign_sell": 4,
        }
    }
    n = chips.upsert_daily_inst_detail(con, DAY, payload)
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.commit()
    assert n == 0
    assert "daily_inst_detail" not in names
    chips.ensure_daily_inst_detail_table(con)
    con.commit()
    names2 = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.close()
    assert "daily_inst_detail" in names2
    init_src = inspect.getsource(MainRunner.__init__)
    heal_src = inspect.getsource(MainRunner._maybe_heal_inst_detail_at_fuse_end)
    assert "ensure_daily_inst_detail_table_at" in init_src
    assert "ensure_daily_inst_detail_table_at" in heal_src
    path2, con2 = _open_tmp(tmp_path, "legacy-heal-creates.db")
    _insert_quote_nets(con2, DAY, 120)
    con2.commit()
    con2.close()
    monkeypatch.setenv("WAYNE_CHIPS_HEAL_LIVE", "1")

    def fake_ensure(db_path=None, now=None, lookback_open_days=8):
        con3 = sqlite3.connect(db_path)
        chips.ensure_daily_inst_detail_table(con3)
        _insert_detail(con3, DAY, 120)
        con3.commit()
        con3.close()
        return {"ok": True, "fuse_end": DAY, "skipped": ""}

    monkeypatch.setattr("agent_quote_truth.ensure_chips_at_fuse_end", fake_ensure)
    dummy = _runner(path2)
    dummy._maybe_heal_inst_detail_at_fuse_end(as_of=DAY, blocking=True)
    con = sqlite3.connect(path2)
    names3 = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.close()
    assert "daily_inst_detail" in names3


def test_ensure_chips_writes_buy_sell_from_update(tmp_path, monkeypatch):
    path, con = _open_tmp(tmp_path)
    _insert_quote_nets(con, DAY, 8)
    con.commit()
    con.close()
    monkeypatch.setattr("trading_calendar.fuse_end_trading_date", lambda now=None: DAY)
    monkeypatch.setattr(
        "trading_calendar.iter_tw_open_days",
        lambda a, b: [x for x in (DAY,) if a <= x <= b],
    )
    monkeypatch.setattr(
        "trading_calendar.last_open_calendar_day_on_or_before",
        lambda ymd: str(ymd).replace("-", "")[:8],
    )
    payload = {
        "2330": {
            "foreign_net": 8,
            "trust_net": 1,
            "dealer_net": 0,
            "foreign_buy": 12,
            "foreign_sell": 4,
            "trust_buy": 3,
            "trust_sell": 2,
            "dealer_buy": 1,
            "dealer_sell": 1,
            "source": "twse_t86",
        },
        "6488": {
            "foreign_net": 5,
            "trust_net": 0,
            "dealer_net": -1,
            "foreign_buy": 9,
            "foreign_sell": 4,
            "trust_buy": 0,
            "trust_sell": 0,
            "dealer_buy": 0,
            "dealer_sell": 1,
            "source": "tpex_t86",
        },
    }
    for i in range(8):
        payload[_sid(i)] = {
            "foreign_net": 8,
            "trust_net": 1,
            "dealer_net": 0,
            "foreign_buy": 12,
            "foreign_sell": 4,
            "trust_buy": 2,
            "trust_sell": 1,
            "dealer_buy": 0,
            "dealer_sell": 0,
            "source": "twse_t86",
        }

    def fake_update(_path, day, session=None, **kwargs):
        return chips.apply_chips_to_quotes(_path, day, payload)

    monkeypatch.setattr("chips.update_chips_for_date", fake_update)
    out = aqt.ensure_chips_at_fuse_end(db_path=path)
    assert out.get("skipped") != "already_at_fuse_end"
    con = sqlite3.connect(path)
    row = con.execute(
        "SELECT foreign_buy, foreign_sell, foreign_net FROM daily_inst_detail "
        "WHERE stock_id='2330' AND date=?",
        (DAY,),
    ).fetchone()
    tpex = con.execute(
        "SELECT foreign_buy, foreign_sell FROM daily_inst_detail WHERE stock_id='6488'"
    ).fetchone()
    con.close()
    assert row == (12, 4, 8)
    assert tpex == (9, 4)
    assert chips.inst_detail_covers_date(path, DAY, min_rows=8) is True


def test_stale_ssot5b_null_buy_cache_invalidated_and_rebuilt(tmp_path):
    path, con = _open_tmp(tmp_path, "cache.db")
    con.executescript(DETAIL_DDL)
    _insert_quote_nets(con, DAY, 120)
    con.execute(
        "UPDATE daily_quotes SET stock_id='2330' WHERE stock_id='0000'"
    )
    con.commit()
    import chart_payload_v2 as cpv2

    stale = {
        "symbol": "2330",
        "tf": "60m",
        "as_of_date": DAY,
        "payload": {
            "meta": {
                "schema_version": cpv2.SCHEMA_VERSION,
                "presentation_cache_ver": "20270101-ssot5b",
            },
            "bars_daily": [{"date": DAY, "close": 100}],
        },
        "chip_context": {
            "symbol": "2330",
            "as_of": DAY,
            "inst_as_of": DAY,
            "foreign_1d": 8,
            "daily_chips": [
                {
                    "date": DAY,
                    "foreign_net": 8,
                    "trust_net": 1,
                    "dealer_net": 0,
                    "foreign_buy": None,
                    "foreign_sell": None,
                    "trust_buy": None,
                    "trust_sell": None,
                    "dealer_buy": None,
                    "dealer_sell": None,
                }
            ],
        },
        "meta": {
            "schema_version": cpv2.SCHEMA_VERSION,
            "presentation_cache_ver": "20270101-ssot5b",
        },
    }
    cache_dir = api.chart_payload_cache_dir(path)
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / f"2330_60m_{DAY}.json").write_text(json.dumps(stale), encoding="utf-8")
    hit = api.read_chart_payload_cache(path, "2330", "60m", DAY)
    assert hit is not None and hit.get("cache_source") == "disk"
    _insert_detail(con, DAY, 120)
    con.execute(
        "UPDATE daily_inst_detail SET stock_id='2330' WHERE stock_id='0000'"
    )
    con.commit()
    con.close()
    assert chips.inst_detail_covers_date(path, DAY) is True
    assert api.read_chart_payload_cache(path, "2330", "60m", DAY) is None

    from chip_context import build_chip_context

    ctx = build_chip_context(path, "2330", as_of=DAY, persist=False)
    assert ctx is not None
    last = (ctx.get("daily_chips") or [{}])[-1]
    assert last.get("foreign_buy") == 12
    rebuilt = dict(stale)
    rebuilt["chip_context"] = ctx
    assert api.write_chart_payload_cache_file(path, "2330", "60m", DAY, rebuilt)
    fresh = api.read_chart_payload_cache(path, "2330", "60m", DAY)
    assert fresh is not None
    chip = (fresh.get("chip_context") or {}).get("daily_chips") or []
    assert chip[-1].get("foreign_buy") == 12


def test_ssot5b_version_cache_without_null_buys_still_hits(tmp_path):
    path = str(tmp_path / "okcache.db")
    sqlite3.connect(path).close()
    import chart_payload_v2 as cpv2

    ok = {
        "symbol": "2330",
        "tf": "60m",
        "as_of_date": DAY,
        "payload": {
            "meta": {
                "schema_version": cpv2.SCHEMA_VERSION,
                "presentation_cache_ver": api.PRESENTATION_CACHE_VER,
            },
            "bars_daily": [{"date": DAY, "close": 100}],
        },
    }
    cache_dir = api.chart_payload_cache_dir(path)
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / f"2330_60m_{DAY}.json").write_text(json.dumps(ok), encoding="utf-8")
    hit = api.read_chart_payload_cache(path, "2330", "60m", DAY)
    assert hit is not None and hit.get("cache_source") == "disk"
    assert api.PRESENTATION_CACHE_VER == "20270101-ssot5b"


def subprocess_unchanged(path: Path) -> bool:
    import subprocess

    probe = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "origin/main"],
        cwd=str(ROOT),
        capture_output=True,
    )
    if probe.returncode == 0:
        diff = subprocess.check_output(
            ["git", "diff", "origin/main", "--", path.name],
            cwd=str(ROOT),
        )
        assert diff == b"", path.name
        return True
    assert _sha256(path) == LEAVE_ZERO_MAIN_SHA256[path.name]
    return True


def test_pytest_default_heal_leaves_sqlite_bytes_unchanged(tmp_path):
    path, con = _open_tmp(tmp_path, "closed-no-write.db")
    _insert_quote_nets(con, DAY, 120)
    con.commit()
    con.close()
    before = Path(path).read_bytes()
    out = _runner(path)._maybe_heal_inst_detail_at_fuse_end(as_of=DAY, blocking=True)
    assert out.get("skipped") == "pytest"
    assert out["needed"] is False
    assert Path(path).read_bytes() == before


def test_live_heal_creates_table_when_20261231_nets_missing_detail(tmp_path, monkeypatch):
    path, con = _open_tmp(tmp_path, "live-create.db")
    _insert_quote_nets(con, DAY, 120)
    con.commit()
    con.close()
    monkeypatch.setenv("WAYNE_CHIPS_HEAL_LIVE", "1")
    monkeypatch.setattr("trading_calendar.fuse_end_trading_date", lambda now=None: DAY)

    def fake_ensure(db_path=None, now=None, lookback_open_days=8):
        con2 = sqlite3.connect(db_path)
        _insert_detail(con2, DAY, 120)
        con2.commit()
        con2.close()
        return {"ok": True, "fuse_end": DAY, "skipped": ""}

    monkeypatch.setattr("agent_quote_truth.ensure_chips_at_fuse_end", fake_ensure)
    out = _runner(path)._maybe_heal_inst_detail_at_fuse_end(as_of=DAY, blocking=True)
    assert out["needed"] is True
    assert out["started"] is True
    con = sqlite3.connect(path)
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    n = chips._inst_detail_row_count(con, DAY)
    con.close()
    assert "daily_inst_detail" in names
    assert n >= 100


def test_anti_patch_and_leave_zero_untouched():
    import re

    for path in PROD_PY:
        src = path.read_text(encoding="utf-8")
        for token in BANNED:
            assert token not in src
        assert not re.search(r"if\s+(sid|symbol|stock_id)\s*==", src)
    for path in LEAVE_ZERO:
        assert subprocess_unchanged(path)


def test_prod_db_untouched():
    if _INITIAL_PROD_DB_SHA is None:
        pytest.skip("無正式庫")
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
    dummy = SimpleNamespace(db_path=":memory:")
    assert dummy.db_path == ":memory:"
