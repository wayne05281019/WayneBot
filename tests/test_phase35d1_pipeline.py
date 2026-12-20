"""Phase 3.5D-1：分K日期、缺檔分母、持久刷新時間、熱力圖差集。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from intraday_coverage import (
    catch_up_intraday_if_missing,
    intraday_coverage_summary,
    table_freshness_summary,
)
from money_flow import recompute_sector_flow, sector_flow_missing_dates


def _minute_db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE minute_bars (stock_id TEXT, interval TEXT, ts TEXT, o REAL, h REAL, l REAL, c REAL, v REAL)"
    )
    con.execute(
        "CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, volume REAL, close REAL)"
    )
    con.execute(
        "CREATE TABLE emerging_quotes (date TEXT, stock_id TEXT, volume REAL, close REAL)"
    )
    for i in range(1000):
        con.execute(
            "INSERT INTO daily_quotes VALUES ('20261218', ?, 100, 10)",
            (f"{i:04d}",),
        )
    con.execute("INSERT INTO daily_quotes VALUES ('20261218', '2330', 5000, 100)")
    con.execute("INSERT INTO emerging_quotes VALUES ('20261218', '6488', 5, 20)")
    con.execute("INSERT INTO minute_bars VALUES ('2330','30','202612180900',1,1,1,1,5)")
    con.execute("INSERT INTO minute_bars VALUES ('2330','60','202612180900',1,1,1,1,5)")
    con.execute("INSERT INTO minute_bars VALUES ('SOX','30','202612190900',1,1,1,1,5)")
    con.execute("INSERT INTO minute_bars VALUES ('SOX','60','202612191000',1,1,1,1,5)")
    con.commit()
    con.close()


def test_summary_uses_complete_day_not_saturday_us_bar(tmp_path):
    db = tmp_path / "m.db"
    _minute_db(db)
    got = intraday_coverage_summary(str(db), target_date="20261218")
    assert got["latest_date"] == "20261218"
    assert got["raw_max_minute_date"] == "20261219"
    assert got["symbols_30m"] == 1
    assert got["symbols_60m"] == 1
    assert got["last_refresh_at"] is None
    blob = json.dumps(got, ensure_ascii=False)
    assert "wayne_market" not in blob
    assert str(db) not in blob


def test_summary_without_target_ignores_us_max_date(tmp_path):
    db = tmp_path / "m.db"
    _minute_db(db)
    got = intraday_coverage_summary(str(db))
    assert got["latest_date"] == "20261218"
    assert got["raw_max_minute_date"] == "20261219"


def test_thin_emerging_excluded_by_volume_not_symbol(tmp_path):
    db = tmp_path / "m.db"
    _minute_db(db)
    src = Path("intraday_coverage.py").read_text(encoding="utf-8")
    assert '!= "1260"' not in src
    assert "!= '1260'" not in src
    import intraday_coverage as ic

    ic._COVERAGE_CACHE["at"] = 0
    thin = intraday_coverage_summary(str(db), target_date="20261218")
    # 核心上市櫃缺 30m 或 60m 都算缺；低量興櫃不進分母。
    assert thin["core_missing_30m"] >= 1
    assert thin["missing_symbols_count"] == len(
        set()
    ) or thin["missing_symbols_count"] >= thin["core_missing_30m"]
    con = sqlite3.connect(db)
    con.execute("UPDATE emerging_quotes SET volume=25 WHERE stock_id='6488'")
    con.execute("INSERT INTO daily_quotes VALUES ('20261218', '6488', 25, 20)")
    con.commit()
    con.close()
    # 6488 不在核心清單，核心缺檔數不因它改變。另用同一規則：把核心裡的興櫃代號改成有量才要求分K。
    con = sqlite3.connect(db)
    con.execute("INSERT INTO emerging_quotes VALUES ('20261218', '8046', 3, 10)")
    con.commit()
    con.close()
    ic._COVERAGE_CACHE["at"] = 0
    low = intraday_coverage_summary(str(db), target_date="20261218")
    con = sqlite3.connect(db)
    con.execute("UPDATE emerging_quotes SET volume=30 WHERE stock_id='8046'")
    con.commit()
    con.close()
    ic._COVERAGE_CACHE["at"] = 0
    high = intraday_coverage_summary(str(db), target_date="20261218")
    assert high["core_missing_30m"] == low["core_missing_30m"] + 1
    assert high["missing_symbols_count"] >= low["missing_symbols_count"]


def test_last_refresh_at_reads_persisted_file(tmp_path):
    db = tmp_path / "m.db"
    _minute_db(db)
    state = tmp_path / "intraday_coverage_refresh.json"
    state.write_text(
        json.dumps({"last_refresh_at": "2026-12-18T16:40:00+08:00", "as_of": "20261218"}),
        encoding="utf-8",
    )
    got = intraday_coverage_summary(str(db), target_date="20261218")
    assert got["last_refresh_at"] == "2026-12-18T16:40:00+08:00"


def test_core_missing_counts_60m_union(tmp_path):
    db = tmp_path / "m.db"
    _minute_db(db)
    con = sqlite3.connect(db)
    con.execute("INSERT INTO minute_bars VALUES ('2317','30','202612180900',1,1,1,1,5)")
    con.commit()
    con.close()
    import intraday_coverage as ic

    ic._COVERAGE_CACHE["at"] = 0
    got = intraday_coverage_summary(str(db), target_date="20261218")
    assert got["core_missing_60m"] >= 1
    assert got["missing_symbols_count"] >= got["core_missing_30m"]
    assert got["missing_symbols_count"] >= 1


def test_catch_up_skips_only_when_30m_and_60m_ready(tmp_path, monkeypatch, caplog):
    db = tmp_path / "m.db"
    _minute_db(db)
    con = sqlite3.connect(db)
    for sid in ("2330", "2317", "2408", "7717", "8046", "1260", "TWII"):
        con.execute("INSERT INTO minute_bars VALUES (?,'30','202612180900',1,1,1,1,5)", (sid,))
        con.execute("INSERT INTO minute_bars VALUES (?,'60','202612180900',1,1,1,1,5)", (sid,))
    con.commit()
    con.close()
    monkeypatch.setattr("setup_scanner.latest_complete_date", lambda _p: "20261218")
    monkeypatch.setattr("intraday_coverage.wait_for_boot_writes", lambda timeout_s=900.0: True)
    called = {}

    def fake_refresh(path, as_of=""):
        called["as_of"] = as_of
        return {"ok": True, "saved": 1, "failed": 0, "as_of": as_of}

    monkeypatch.setattr("intraday_coverage.refresh_coverage_minutes", fake_refresh)
    import intraday_coverage as ic

    ic._COVERAGE_CACHE["at"] = 0
    with caplog.at_level("INFO"):
        got = catch_up_intraday_if_missing(str(db))
    assert got.get("skipped") == "already_covered"
    assert "as_of" not in called
    assert "分K補抓略過" in caplog.text


def test_catch_up_skip_requires_60m_and_logs(tmp_path, monkeypatch, caplog):
    db = tmp_path / "m.db"
    _minute_db(db)
    monkeypatch.setattr("setup_scanner.latest_complete_date", lambda _p: "20261218")
    monkeypatch.setattr("intraday_coverage.wait_for_boot_writes", lambda timeout_s=900.0: True)
    called = {}

    def fake_refresh(path, as_of=""):
        called["as_of"] = as_of
        return {"ok": True, "saved": 1, "failed": 0, "as_of": as_of}

    monkeypatch.setattr("intraday_coverage.refresh_coverage_minutes", fake_refresh)
    with caplog.at_level("INFO"):
        got = catch_up_intraday_if_missing(str(db))
    assert called.get("as_of") == "20261218"
    assert got.get("saved") == 1
    assert "分K補抓進入" in caplog.text


def test_sector_flow_gap_recompute_is_idempotent(tmp_path):
    db = tmp_path / "flow.db"
    con = sqlite3.connect(db)
    con.execute(
        """CREATE TABLE daily_quotes (
            date TEXT, stock_id TEXT, stock_name TEXT, volume REAL, turnover_k REAL,
            foreign_net REAL, trust_net REAL, dealer_net REAL, pct_change REAL
        )"""
    )
    con.execute("CREATE TABLE stock_universe (stock_id TEXT, industry TEXT, asset_type TEXT)")
    for day in ("20261209", "20261210", "20261218"):
        for sid, industry in (("2330", "半導體"), ("2317", "電子")):
            con.execute(
                "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?)",
                (day, sid, sid, 100, 10, 1, 1, 1, 0.1),
            )
            con.execute(
                "INSERT OR IGNORE INTO stock_universe VALUES (?,?,?)",
                (sid, industry, "股票"),
            )
    con.commit()
    con.close()
    recompute_sector_flow(str(db), dates=["20261209"])
    missing = sector_flow_missing_dates(str(db), ["20261209", "20261210", "20261218"])
    assert missing == ["20261210", "20261218"]
    recompute_sector_flow(str(db), dates=missing)
    con = sqlite3.connect(db)
    n1 = con.execute("SELECT COUNT(*) FROM daily_sector_flow").fetchone()[0]
    con.close()
    recompute_sector_flow(str(db), dates=missing)
    con = sqlite3.connect(db)
    n2 = con.execute("SELECT COUNT(*) FROM daily_sector_flow").fetchone()[0]
    days = [r[0] for r in con.execute("SELECT DISTINCT date FROM daily_sector_flow ORDER BY date")]
    con.close()
    assert n1 == n2
    assert days == ["20261209", "20261210", "20261218"]


def test_table_freshness_missing_tables_are_safe(tmp_path):
    db = tmp_path / "empty.db"
    sqlite3.connect(db).close()
    got = table_freshness_summary(str(db))
    assert got["disposition_table_exists"] is False
    assert got["daily_sector_flow_max_date"] is None
    assert got["ex_rights_official_max_date"] is None
    assert got["shadow_live_days_count"] == 0
    assert "wayne_market" not in json.dumps(got)


def test_official_ex_rights_max_ignores_heuristic_gap(tmp_path):
    db = tmp_path / "ex.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE ex_rights (stock_id TEXT, ex_date TEXT, source TEXT)")
    con.execute("INSERT INTO ex_rights VALUES ('2330','20261106','TWT49U')")
    con.execute("INSERT INTO ex_rights VALUES ('2330','20261124','TWT48U')")
    con.execute("INSERT INTO ex_rights VALUES ('2330','20261209','heuristic_gap')")
    con.commit()
    con.close()
    import intraday_coverage as ic

    ic._FRESHNESS_CACHE["at"] = 0
    got = table_freshness_summary(str(db))
    assert got["ex_rights_official_max_date"] == "20261124"
