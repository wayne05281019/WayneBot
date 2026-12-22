# -*- coding: utf-8 -*-
"""Phase 3.5D-3：髒漲跌幅、假 heuristic_gap、keep_best、寫入防呆。"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

from data_fetcher import DataFetcher
from data_hygiene import (
    clean_dirty_pct_change,
    clean_fake_heuristic_gaps,
    cleanup_old_corrupt_dbs,
    health_hygiene_summary,
    run_boot_data_hygiene,
)
from ex_rights import ensure_ex_rights_table, load_ex_rights, upsert_events, upsert_heuristic_event

ROOT = Path(__file__).resolve().parents[1]


def _quote_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE daily_quotes (
            date TEXT, stock_id TEXT, open REAL, high REAL, low REAL, close REAL,
            volume REAL, pct_change REAL, source TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE ex_rights (
            stock_id TEXT, ex_date TEXT, stock_name TEXT, market TEXT, kind TEXT,
            close_before REAL, ref_price REAL, right_plus_div REAL, factor REAL,
            source TEXT, updated_at TEXT,
            PRIMARY KEY (stock_id, ex_date)
        )
        """
    )
    conn.commit()
    conn.close()


def test_dirty_pct_cleanup_is_idempotent_and_keeps_official_ref(tmp_path):
    db = tmp_path / "q.db"
    _quote_db(db)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO daily_quotes VALUES ('20250219','8046',142,147,141.5,144,100,3.23,'twse')")
    conn.execute("INSERT INTO daily_quotes VALUES ('20250220','8046',145,146,142.5,144.5,100,-21.89,'')")
    conn.execute("INSERT INTO daily_quotes VALUES ('20250402','3078',80,82,79,81.91,100,3.25,'tpex')")
    conn.execute("INSERT INTO daily_quotes VALUES ('20250408','3078',66.44,66.44,66.44,66.44,100,-18.89,'tpex')")
    conn.execute(
        "INSERT INTO ex_rights VALUES ('3078','20250408','','','減資',81.91,66.44,0,0.811134,'TWT49U','')"
    )
    conn.commit()
    conn.close()

    dry = clean_dirty_pct_change(str(db), apply=False)
    assert dry["dirty_before"] == 1
    assert dry["sample"][0]["stock_id"] == "8046"
    applied = clean_dirty_pct_change(str(db), apply=True)
    assert applied["updated"] == 1
    assert applied["dirty_remaining"] == 0
    again = clean_dirty_pct_change(str(db), apply=True)
    assert again["updated"] == 0
    conn = sqlite3.connect(db)
    pct_8046 = conn.execute("SELECT pct_change FROM daily_quotes WHERE stock_id='8046' AND date='20250220'").fetchone()[0]
    pct_3078 = conn.execute("SELECT pct_change FROM daily_quotes WHERE stock_id='3078' AND date='20250408'").fetchone()[0]
    conn.close()
    assert abs(float(pct_8046) - 0.35) < 1e-9
    assert abs(float(pct_3078) - (-18.89)) < 1e-9


def test_fake_heuristic_cleanup_keeps_real_events_and_official(tmp_path):
    db = tmp_path / "q.db"
    _quote_db(db)
    conn = sqlite3.connect(db)
    rows = [
        ("20250219", "8046", 144.0),
        ("20250220", "8046", 144.5),
        ("20250402", "3078", 81.91),
        ("20250408", "3078", 66.44),
        ("20250402", "9958", 180.0),
        ("20250408", "9958", 146.0),
        ("20260211", "3529", 1972.16),
        ("20260224", "3529", 2369.58),
    ]
    for day, sid, close in rows:
        conn.execute(
            "INSERT INTO daily_quotes VALUES (?,?,?,?,?,?,?,?,?)",
            (day, sid, close, close, close, close, 100, 0, "twse"),
        )
    conn.execute("INSERT INTO ex_rights VALUES ('8046','20250220','','','啟發式',0,0,0,0.73,'heuristic_gap','')")
    conn.execute("INSERT INTO ex_rights VALUES ('3078','20250408','','','減資',0,0,0,0.8111341716518129,'heuristic_gap','')")
    conn.execute("INSERT INTO ex_rights VALUES ('9958','20250408','','','減資',0,0,0,0.8111111111111111,'heuristic_gap','')")
    conn.execute("INSERT INTO ex_rights VALUES ('3529','20260224','','','分割',0,0,0,1.2015150900535452,'heuristic_gap','')")
    conn.execute("INSERT INTO ex_rights VALUES ('2330','20250611','','','息',100,95,5,0.95,'TWT49U','')")
    conn.commit()
    conn.close()

    dry = clean_fake_heuristic_gaps(str(db), apply=False)
    assert dry["would_remove"] == 1
    assert dry["official_before"] == 1
    applied = clean_fake_heuristic_gaps(str(db), apply=True)
    assert applied["removed"] == 1
    assert applied["official_after"] == 1
    again = clean_fake_heuristic_gaps(str(db), apply=True)
    assert again["removed"] == 0
    conn = sqlite3.connect(db)
    left = {r[0] for r in conn.execute("SELECT stock_id FROM ex_rights WHERE source='heuristic_gap'")}
    official = conn.execute("SELECT COUNT(*) FROM ex_rights WHERE source='TWT49U'").fetchone()[0]
    conn.close()
    assert left == {"3078", "9958", "3529"}
    assert official == 1


def test_heuristic_upsert_uses_raw_close_ratio_not_pct(tmp_path):
    db = tmp_path / "q.db"
    _quote_db(db)
    ensure_ex_rights_table(str(db))
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO daily_quotes VALUES ('20250219','8046',142,147,141.5,144,100,-1,'twse')")
    conn.execute("INSERT INTO daily_quotes VALUES ('20250220','8046',145,146,142.5,144.5,100,-21.89,'')")
    conn.execute("INSERT INTO daily_quotes VALUES ('20250402','3078',80,82,79,81.91,100,1,'tpex')")
    conn.execute("INSERT INTO daily_quotes VALUES ('20250408','3078',66.44,66.44,66.44,66.44,100,-18.89,'tpex')")
    conn.commit()
    conn.close()
    upsert_heuristic_event(str(db), "8046", "20250220", 0.73)
    upsert_heuristic_event(str(db), "3078", "20250408", 66.44 / 81.91)
    assert load_ex_rights("8046", str(db)) == []
    rows = load_ex_rights("3078", str(db))
    assert rows and abs(float(rows[0]["factor"]) - (66.44 / 81.91)) < 1e-9


def test_write_guard_recomputes_divergent_pct(tmp_path):
    db = tmp_path / "q.db"
    _quote_db(db)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO daily_quotes VALUES ('20250219','8046',142,147,141.5,144,100,3.23,'twse')")
    conn.commit()
    conn.close()
    fetcher = DataFetcher.__new__(DataFetcher)
    fetcher.db_path = str(db)
    guarded = fetcher._guard_quote_pct([
        {"date": "20250220", "stock_id": "8046", "close": 144.5, "pct_change": -21.89}
    ])
    assert abs(float(guarded[0]["pct_change"]) - 0.35) < 1e-9


def test_corrupt_keep_best_requires_quick_check_and_keeps_largest(tmp_path):
    db = tmp_path / "wayne_market.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.commit()
    conn.close()
    old = time.time() - 10 * 86400
    keep = tmp_path / "wayne_market.db.corrupt-keep"
    drop = tmp_path / "wayne_market.db.corrupt-drop"
    recent = tmp_path / "wayne_market.db.corrupt-recent"
    keep.write_bytes(b"k" * 4000)
    drop.write_bytes(b"d" * 1000)
    recent.write_bytes(b"r" * 8000)
    os.utime(keep, (old, old))
    os.utime(drop, (old, old))
    preview = cleanup_old_corrupt_dbs(str(db), apply=False, min_age_days=7, quick_check_passed=True)
    assert preview["kept"] == "wayne_market.db.corrupt-keep"
    assert drop.exists()
    result = cleanup_old_corrupt_dbs(str(db), apply=True, min_age_days=7, quick_check_passed=True)
    assert result["kept"] == "wayne_market.db.corrupt-keep"
    assert "wayne_market.db.corrupt-drop" in result["deleted"]
    assert keep.exists()
    assert not drop.exists()
    assert recent.exists()
    assert db.exists()


def test_boot_hygiene_aborts_when_quick_check_fails(tmp_path):
    db = tmp_path / "wayne_market.db"
    db.write_bytes(b"not a sqlite database")
    victim = tmp_path / "wayne_market.db.corrupt-old"
    victim.write_bytes(b"x" * 100)
    old = time.time() - 10 * 86400
    os.utime(victim, (old, old))
    result = run_boot_data_hygiene(str(db))
    assert result.get("aborted") is True
    assert victim.exists()


def test_health_summary_has_no_paths_or_symbols(tmp_path):
    db = tmp_path / "wayne_market.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.commit()
    conn.close()
    summary = health_hygiene_summary(str(db))
    assert set(summary) == {
        "dirty_pct_remaining",
        "fake_heuristic_remaining",
        "corrupt_files_count",
        "last_hygiene_ok",
        "last_hygiene_at",
        "twii_sunday_rows_remaining",
        "last_twii_sunday_removed",
    }
    blob = str(summary)
    assert "wayne_market" not in blob
    assert "8046" not in blob


def test_no_symbol_special_case_in_hygiene_sources():
    text = (ROOT / "data_hygiene.py").read_text(encoding="utf-8")
    text += (ROOT / "ex_rights.py").read_text(encoding="utf-8")
    text += (ROOT / "data_fetcher.py").read_text(encoding="utf-8")
    for sid in ("8046", "5205", "3078", "9958", "3529"):
        assert f'symbol == "{sid}"' not in text
        assert f"stock_id == '{sid}'" not in text
        assert f'stock_id == "{sid}"' not in text
        assert f'"stock_id") == "{sid}"' not in text


def test_apply_cleanup_refuses_when_quick_check_fails(tmp_path):
    db = tmp_path / "broken.db"
    db.write_bytes(b"not a sqlite database")
    pct = clean_dirty_pct_change(str(db), apply=True)
    heur = clean_fake_heuristic_gaps(str(db), apply=True)
    assert pct.get("aborted") is True
    assert heur.get("aborted") is True
    assert db.read_bytes() == b"not a sqlite database"


def test_official_row_not_deleted_by_heuristic_cleaner(tmp_path):
    db = tmp_path / "q.db"
    _quote_db(db)
    upsert_events(
        str(db),
        [{
            "stock_id": "2330",
            "ex_date": "20250611",
            "kind": "息",
            "factor": 0.95,
            "close_before": 100,
            "ref_price": 95,
            "source": "TWT49U",
        }],
    )
    clean_fake_heuristic_gaps(str(db), apply=True)
    conn = sqlite3.connect(db)
    n = conn.execute("SELECT COUNT(*) FROM ex_rights WHERE source='TWT49U'").fetchone()[0]
    conn.close()
    assert n == 1
