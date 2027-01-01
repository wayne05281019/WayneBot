# -*- coding: utf-8 -*-
"""PR 6D-SSOT-5B：法人買賣張明細源頭入庫、齊備自癒、展示快取版號推進。

臨時 SQLite／monkeypatch；零寫正式庫、不打外網。
"""
from __future__ import annotations

import hashlib
import inspect
import json
import sqlite3
from pathlib import Path

import pytest

import agent_quote_truth as aqt
import chips
import terminal_v2_api as api
from data_fetcher import DataFetcher

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
LEAVE_ZERO = (
    ROOT / "decision_card_signals.py",
    ROOT / "leave_zero_layers.py",
    ROOT / "winrate_buypoint.py",
)
# smoke-no-db 預設淺層 checkout，沒有 origin/main；雜湊對齊目前 main 上的黃金買點三檔。
LEAVE_ZERO_MAIN_SHA256 = {
    "decision_card_signals.py": "546d2880177e304eec7b8b52d6e43ae17065de00ecc74769999404be4597dc9d",
    "leave_zero_layers.py": "4405835a1bfface84052bc39d673780c96487e6c246a92cccba332125608ab51",
    "winrate_buypoint.py": "1887b530807462087173764ba6dd0a5d440f7ec94dcc50ade6f2402fc60a810c",
}
PROD_PY = (
    ROOT / "data_fetcher.py",
    ROOT / "chips.py",
    ROOT / "agent_quote_truth.py",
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


def _open_tmp(tmp_path, name="ssot5b.db"):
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


def test_presentation_cache_ver_bumps_and_stale_ssot3_is_rejected(tmp_path):
    assert api.PRESENTATION_CACHE_VER == "20270101-ssot5b"
    path = str(tmp_path / "cache.db")
    sqlite3.connect(path).close()
    cache_dir = api.chart_payload_cache_dir(path)
    cache_dir.mkdir(parents=True, exist_ok=True)
    import chart_payload_v2 as cpv2

    stale = {
        "symbol": "2330",
        "tf": "60m",
        "as_of_date": DAY,
        "payload": {
            "meta": {
                "schema_version": cpv2.SCHEMA_VERSION,
                "presentation_cache_ver": "20270101-ssot3",
            },
            "bars_daily": [{"date": DAY, "close": 100}],
        },
    }
    (cache_dir / f"2330_60m_{DAY}.json").write_text(json.dumps(stale), encoding="utf-8")
    assert api.read_chart_payload_cache(path, "2330", "60m", DAY) is None
    stale["payload"]["meta"]["presentation_cache_ver"] = "20270101-ssot5b"
    (cache_dir / f"2330_60m_{DAY}.json").write_text(json.dumps(stale), encoding="utf-8")
    hit = api.read_chart_payload_cache(path, "2330", "60m", DAY)
    assert hit is not None and hit.get("cache_source") == "disk"


def test_backfill_does_not_skip_when_net_filled_but_detail_missing(tmp_path, monkeypatch):
    path, con = _open_tmp(tmp_path)
    con.executescript(DETAIL_DDL)
    _insert_quote_nets(con, DAY, 120)
    con.commit()
    con.close()
    calls: list[str] = []

    def _fake_update(_path, day, session=None, **kwargs):
        calls.append(str(day))
        con2 = sqlite3.connect(_path)
        _insert_detail(con2, day, 120)
        con2.commit()
        con2.close()
        return 120

    monkeypatch.setattr(chips, "update_chips_for_date", _fake_update)
    monkeypatch.setattr("money_flow.recompute_sector_flow", lambda *a, **k: 0)
    monkeypatch.setattr("money_flow.sector_flow_missing_dates", lambda *a, **k: [])
    out = chips.backfill_chips(path, days=5, sleep_s=0, skip_filled=True, max_dates=5)
    assert DAY in calls
    con = sqlite3.connect(path)
    n = chips._inst_detail_row_count(con, DAY)
    con.close()
    assert n >= 100
    assert out["fetched_n"] >= 1


def test_backfill_skips_when_net_and_detail_both_filled(tmp_path, monkeypatch):
    path, con = _open_tmp(tmp_path)
    con.executescript(DETAIL_DDL)
    _insert_quote_nets(con, DAY, 120)
    _insert_detail(con, DAY, 120)
    con.commit()
    con.close()
    calls: list[str] = []

    def _fake_update(_path, day, session=None, **kwargs):
        calls.append(str(day))
        return 3

    monkeypatch.setattr(chips, "update_chips_for_date", _fake_update)
    monkeypatch.setattr("money_flow.recompute_sector_flow", lambda *a, **k: 0)
    monkeypatch.setattr("money_flow.sector_flow_missing_dates", lambda *a, **k: [])
    out = chips.backfill_chips(path, days=5, sleep_s=0, skip_filled=True, max_dates=5)
    assert DAY not in calls
    assert DAY in (out.get("skipped_dates") or [])


def test_ensure_chips_does_not_skip_when_detail_missing(tmp_path, monkeypatch):
    path, con = _open_tmp(tmp_path)
    con.executescript(DETAIL_DDL)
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
    calls: list[str] = []

    def fake_update(_path, day, session=None, **kwargs):
        calls.append(str(day))
        con2 = sqlite3.connect(_path)
        _insert_detail(con2, day, 8)
        con2.commit()
        con2.close()
        return 8

    monkeypatch.setattr("chips.update_chips_for_date", fake_update)
    out = aqt.ensure_chips_at_fuse_end(db_path=path)
    assert DAY in calls
    assert out.get("skipped") != "already_at_fuse_end"
    assert chips.inst_detail_covers_date(path, DAY, min_rows=8) is True


def test_ensure_chips_skips_when_net_and_detail_both_ready(tmp_path, monkeypatch):
    path, con = _open_tmp(tmp_path)
    con.executescript(DETAIL_DDL)
    _insert_quote_nets(con, DAY, 120)
    _insert_detail(con, DAY, 120)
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
    calls: list[str] = []
    monkeypatch.setattr(
        "chips.update_chips_for_date",
        lambda *a, **k: calls.append(str(a[1] if len(a) > 1 else k.get("day"))) or 0,
    )
    out = aqt.ensure_chips_at_fuse_end(db_path=path)
    assert calls == []
    assert out.get("skipped") == "already_at_fuse_end"
    assert out.get("ok") is True


def test_update_daily_market_data_writes_inst_detail(tmp_path, monkeypatch):
    path, con = _open_tmp(tmp_path)
    con.executescript(DETAIL_DDL)
    con.commit()
    con.close()
    monkeypatch.setattr(DataFetcher, "_ensure_database_ready", lambda self: None)
    monkeypatch.setattr(
        "import_health.should_commit_quote_fetch",
        lambda **kwargs: True,
    )
    monkeypatch.setattr("import_health.sides_complete", lambda *a, **k: True)
    monkeypatch.setattr(
        "quote_integrity.filter_trusted_quote_tuples",
        lambda rows: (list(rows), 0),
    )
    monkeypatch.setattr("quote_integrity.ensure_quote_integrity", lambda *a, **k: {})
    monkeypatch.setattr("import_health.audit_import", lambda *a, **k: {"problems": []})
    monkeypatch.setattr(
        "chips.fetch_chips_for_date",
        lambda sess, day: {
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
        },
    )

    class _Resp:
        status_code = 200

        def json(self):
            return {
                "stat": "OK",
                "tables": [
                    {
                        "title": "收盤行情",
                        "data": [
                            [
                                "2330",
                                "台積電",
                                "1000000",
                                "1",
                                "500000000",
                                "500",
                                "510",
                                "490",
                                "505",
                                "+",
                                "5",
                            ]
                        ],
                    }
                ],
            }

    monkeypatch.setattr(
        DataFetcher,
        "_fetch_tpex_daily",
        lambda self, target_date: [
            {
                "date": target_date,
                "stock_id": "6488",
                "stock_name": "環球晶",
                "market": "TWO",
                "open": 100,
                "high": 101,
                "low": 99,
                "close": 100,
                "volume": 10,
                "turnover_k": 1000,
                "pct_change": 1.0,
                "avg_price": 100,
            }
        ],
    )
    fetcher = DataFetcher(db_path=path, github_release_url="")
    fetcher.session.get = lambda *a, **k: _Resp()
    n = fetcher.update_daily_market_data(DAY, skip_repair=True)
    assert n >= 2
    con = sqlite3.connect(path)
    q = con.execute(
        "SELECT foreign_net, trust_net FROM daily_quotes WHERE stock_id='2330'"
    ).fetchone()
    d = con.execute(
        "SELECT foreign_buy, foreign_sell, foreign_net, trust_buy, dealer_sell "
        "FROM daily_inst_detail WHERE stock_id='2330' AND date=?",
        (DAY,),
    ).fetchone()
    d2 = con.execute(
        "SELECT foreign_buy, foreign_sell FROM daily_inst_detail WHERE stock_id='6488'"
    ).fetchone()
    con.close()
    assert q == (8, 1)
    assert d == (12, 4, 8, 3, 1)
    assert d2 == (9, 4)


def test_ssot5b_no_symbol_special_case_and_leave_zero_untouched():
    for path in PROD_PY:
        src = path.read_text(encoding="utf-8")
        for token in BANNED:
            assert token not in src
    assert "upsert_daily_inst_detail(" in inspect.getsource(DataFetcher.update_daily_market_data)
    assert "_inst_detail_filled" in inspect.getsource(chips.backfill_chips)
    assert "inst_detail_covers_date" in inspect.getsource(aqt.ensure_chips_at_fuse_end)
    for path in LEAVE_ZERO:
        assert subprocess_unchanged(path)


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


def test_prod_db_untouched():
    if _INITIAL_PROD_DB_SHA is None:
        pytest.skip("無正式庫")
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
