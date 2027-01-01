# -*- coding: utf-8 -*-
"""PR 6D-SSOT-5A：型態後主升／主跌樞紐延伸、跨年處置解析與查詢、開機／休市補同步。

臨時庫／合成 K／monkeypatch；零寫正式庫、不打外網。
"""
from __future__ import annotations

import hashlib
import inspect
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import pandas as pd
import pytest

import disposition_status as ds
import elliott_wave_engine as ew
import structure_readout as sr
from main_runner import MainRunner

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
LEAVE_ZERO = (
    ROOT / "decision_card_signals.py",
    ROOT / "leave_zero_layers.py",
    ROOT / "winrate_buypoint.py",
)
PROD_PY = (
    ROOT / "elliott_wave_engine.py",
    ROOT / "structure_readout.py",
    ROOT / "disposition_status.py",
    ROOT / "main_runner.py",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.exists() else None


@pytest.fixture(autouse=True)
def _reset_disp_cache():
    ds.clear_disposition_cache()
    yield
    ds.clear_disposition_cache()


def _bdate(n: int, start: str) -> list:
    return [d.strftime("%Y%m%d") for d in pd.bdate_range(start, periods=n)]


def _frame_from_closes(dates, closes) -> pd.DataFrame:
    rows = []
    for day, c in zip(dates, closes):
        c = float(c)
        rows.append(
            {
                "date": day,
                "open": c,
                "high": c * 1.01,
                "low": c * 0.99,
                "close": c,
                "volume": 1000.0,
            }
        )
    return pd.DataFrame(rows)


def _w_then_impulse() -> tuple:
    """W 底（左腳／右腳）後接主升，對齊 11/25、12/07 → 年底。"""
    dates = _bdate(28, "2026-11-16")
    closes = []
    for i, day in enumerate(dates):
        if day <= "20261125":
            closes.append(72.0 - i * 0.4)
        elif day < "20261207":
            closes.append(67.5 + (i % 3) * 0.3)
        elif day == "20261207":
            closes.append(67.1)
        else:
            step = dates.index(day) - dates.index("20261207")
            closes.append(67.1 + step * 3.2)
    df = _frame_from_closes(dates, closes)
    left = dates.index("20261125")
    right = dates.index("20261207")
    return df, left, right


def _m_then_decline() -> tuple:
    dates = _bdate(24, "2026-11-16")
    closes = []
    for i, day in enumerate(dates):
        if day <= "20261125":
            closes.append(90.0 + i * 0.5)
        elif day < "20261207":
            closes.append(98.0 - (i % 2) * 0.4)
        elif day == "20261207":
            closes.append(100.0)
        else:
            step = dates.index(day) - dates.index("20261207")
            closes.append(100.0 - step * 2.8)
    df = _frame_from_closes(dates, closes)
    left = dates.index("20261125")
    right = dates.index("20261207")
    return df, left, right


def test_w_bottom_impulse_extends_past_pattern_points():
    df, left, right = _w_then_impulse()
    res = ew.WaveAnalysisResult(mode="CHART_PATTERN", title_badge="W底", confidence_note="型態")
    res.chart_pattern = SimpleNamespace(
        points=[
            (left, float(df["low"].iloc[left]), "左腳"),
            (right, float(df["low"].iloc[right]), "右腳"),
        ],
        context=[],
    )
    ew.attach_structure_reference_pivots(res, ew._normalize_ohlcv(df))
    assert res.is_reference is True
    assert len(res.major_pivots) >= 3
    idxs = [int(p.idx) for _lab, p in res.major_pivots]
    kinds = [p.kind for _lab, p in res.major_pivots]
    dates = [p.date_str for _lab, p in res.major_pivots]
    assert idxs == sorted(idxs)
    assert idxs[-1] > right
    assert kinds[:2] == ["L", "L"] or kinds[0] == "L"
    assert any(k == "H" for k in kinds[2:]) or res.major_pivots[-1][1].kind == "H"
    assert any(lab in ("主升", "左腳", "右腳") or str(lab).startswith("(延") for lab, _p in res.major_pivots)
    assert dates == sorted(dates)
    assert kinds[-1] != kinds[-2]


def test_m_top_decline_extends_past_pattern_points():
    df, left, right = _m_then_decline()
    res = ew.WaveAnalysisResult(mode="CHART_PATTERN", title_badge="M頭", confidence_note="型態")
    res.chart_pattern = SimpleNamespace(
        points=[
            (left, float(df["high"].iloc[left]), "左頂"),
            (right, float(df["high"].iloc[right]), "右頂"),
        ],
        context=[],
    )
    ew.attach_structure_reference_pivots(res, ew._normalize_ohlcv(df))
    assert res.is_reference is True
    assert len(res.major_pivots) >= 3
    idxs = [int(p.idx) for _lab, p in res.major_pivots]
    assert idxs == sorted(idxs) and idxs[-1] > right
    assert res.major_pivots[-1][1].kind == "L"
    assert any(lab == "主跌" or str(lab).startswith("(延") for lab, _p in res.major_pivots)


@pytest.mark.parametrize(
    "raw,start,end",
    [
        ("115/12/30～116/01/08", "20261230", "20270108"),
        ("115/12/30~116/01/08", "20261230", "20270108"),
        ("115年12月30日至116年1月8日", "20261230", "20270108"),
        ("115/12/30～01/08", "20261230", "20270108"),
        ("2026/12/30～2027/01/08", "20261230", "20270108"),
        ("115/12/08～115/12/16", "20261208", "20261216"),
    ],
)
def test_parse_roc_period_cross_year_and_western(raw, start, end):
    assert ds.parse_roc_period(raw) == (start, end)


def test_parse_twse_cross_year_row():
    rows = ds.parse_twse_rows(
        [
            {
                "Code": "5388",
                "Name": "中電",
                "DispositionPeriod": "115/12/30～116/01/08",
                "DispositionMeasures": "第一次處置",
                "Detail": "約每二分鐘撮合一次",
            }
        ]
    )
    assert rows[0]["stock_id"] == "5388"
    assert rows[0]["start_ymd"] == "20261230"
    assert rows[0]["end_ymd"] == "20270108"
    assert rows[0]["interval_min"] == 2


def _notices_db(tmp_path, rows, fetched_at="2026-12-31T16:40:00+08:00"):
    path = str(tmp_path / "disp.db")
    ds.ensure_disposition_table(path)
    con = sqlite3.connect(path)
    con.executemany(
        "INSERT OR REPLACE INTO disposition_notices VALUES (?,?,?,?,?,?,?)",
        [
            (sid, s, e, int(iv), meas, mkt, fetched_at)
            for sid, s, e, iv, meas, mkt in rows
        ],
    )
    con.commit()
    con.close()
    return path


def test_lookup_and_control_cross_year_and_hyphen_dates(tmp_path):
    path = _notices_db(
        tmp_path,
        [("5388", "2026-12-30", "2027-01-08", 2, "第一次處置", "TWSE")],
    )
    for as_of in ("20261231", "2026-12-31", "20270101", "2027-01-01", "20261230"):
        hit = sr.lookup_disposition_pit("5388", as_of, path)
        assert hit["is_disposition"] is True, as_of
        assert hit["start_date"] == "20261230"
        assert hit["end_date"] == "20270108"
    miss = sr.lookup_disposition_pit("5388", "20261229", path)
    assert miss["is_disposition"] is False
    empty = sr.lookup_disposition_pit("2330", "20261231", path)
    assert empty["is_disposition"] is False
    info = ds.disposition_from_rows(
        [{"stock_id": "5388", "start_ymd": "20261230", "end_ymd": "20270108",
          "interval_min": 2, "measure": "第一次處置", "market": "TWSE"}],
        "5388",
        "20270101",
    )
    assert info.is_disposition is True
    bars = []
    day = datetime(2026, 12, 1)
    for i in range(22):
        d = (day + timedelta(days=i)).strftime("%Y%m%d")
        close = 110.0 + i * 0.2
        bars.append(
            {
                "trade_date": d,
                "ohlc_adj": {"o": close, "h": close + 1, "l": close - 1, "c": close},
                "volume": 80.0 if i >= 12 else 200.0,
            }
        )
    ctrl = sr.evaluate_disposition_control(
        bars,
        {"is_disposition": True, "start_date": "20261230", "end_date": "20270108", "match_interval_min": 2},
        71.3,
    )
    assert ctrl is not None and ctrl["active"] is True
    assert ctrl["status"] in ("strong_control", "range_hold", "weakening")


def test_lookup_falls_back_to_recovery_punish(tmp_path):
    path = str(tmp_path / "only_recovery.db")
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE recovery_punish (stock_id TEXT, kind TEXT, start_ymd TEXT, end_ymd TEXT, title TEXT, fetched_at TEXT)"
    )
    con.execute(
        "INSERT INTO recovery_punish VALUES ('5388','punish','20261230','20270108','第一次處置','')"
    )
    con.commit()
    con.close()
    hit = sr.lookup_disposition_pit("5388", "20270101", path)
    assert hit["is_disposition"] is True
    assert hit["end_date"] == "20270108"


def test_disposition_need_sync_aligns_latest_complete_not_calendar(tmp_path, monkeypatch):
    path = _notices_db(
        tmp_path,
        [("5388", "20261230", "20270108", 2, "第一次處置", "TWSE")],
        fetched_at="2026-12-31T16:40:00+08:00",
    )
    monkeypatch.setattr(ds, "_today", lambda: "20270101")
    assert ds.disposition_notices_need_sync(path, "20261231") is False
    other = tmp_path / "stale"
    other.mkdir()
    stale = _notices_db(
        other,
        [("2330", "20261220", "20261224", 5, "第一次處置", "TWSE")],
        fetched_at="2026-12-29T10:00:00+08:00",
    )
    assert ds.disposition_notices_need_sync(stale, "20261231") is True
    missing = str(tmp_path / "empty.db")
    sqlite3.connect(missing).close()
    assert ds.disposition_notices_need_sync(missing, "20261231") is True


def test_maybe_sync_triggers_and_skips_pytest_net(tmp_path, monkeypatch):
    db = str(tmp_path / "n.db")
    sqlite3.connect(db).close()
    called = []
    monkeypatch.setattr(ds, "_load_blocking", lambda path: called.append(path) or ([{"stock_id": "1"}], True))
    monkeypatch.delenv("WAYNE_DISPOSITION_LIVE", raising=False)
    out = ds.maybe_sync_disposition_notices(db, as_of="20261231", blocking=True)
    assert out["needed"] is True
    assert out.get("skipped") == "pytest"
    assert called == []
    monkeypatch.setenv("WAYNE_DISPOSITION_LIVE", "1")
    out2 = ds.maybe_sync_disposition_notices(db, as_of="20261231", blocking=True)
    assert out2["needed"] is True and out2["started"] is True
    assert called == [db]
    ds._store_rows(
        db,
        [{"stock_id": "5388", "start_ymd": "20261230", "end_ymd": "20270108",
          "interval_min": 2, "measure": "第一次處置", "market": "TWSE"}],
    )
    called.clear()
    out3 = ds.maybe_sync_disposition_notices(db, as_of="20261231", blocking=True)
    assert out3["needed"] is False
    assert called == []


def test_main_runner_wires_holiday_and_boot_sync():
    init_src = inspect.getsource(MainRunner.__init__)
    incr_src = inspect.getsource(MainRunner.run_increment_job)
    daily_src = inspect.getsource(MainRunner.run_daily_increment)
    assert "_maybe_sync_disposition_notices" in init_src
    assert "blocking=False" in init_src
    assert "_maybe_sync_disposition_notices" in incr_src
    assert "cap_closed" in incr_src
    assert "force=True" in daily_src
    dummy = SimpleNamespace(db_path=":memory:")
    monkey_calls = []

    def _fake(db_path, as_of="", blocking=False, force=False):
        monkey_calls.append({"as_of": as_of, "blocking": blocking, "force": force})
        return {"needed": True, "as_of": as_of, "started": False}

    import main_runner as mr

    orig = ds.maybe_sync_disposition_notices
    try:
        ds.maybe_sync_disposition_notices = _fake  # type: ignore
        mr.maybe_sync_disposition_notices = _fake  # type: ignore
        out = MainRunner._maybe_sync_disposition_notices(dummy, as_of="20261231", blocking=True)
        assert out["needed"] is True
        assert monkey_calls[-1]["as_of"] == "20261231"
        assert monkey_calls[-1]["blocking"] is True
    finally:
        ds.maybe_sync_disposition_notices = orig


@pytest.mark.production_db
def test_5388_readonly_pattern_extension_and_disposition(tmp_path):
    if not PROD_DB.exists():
        pytest.skip("無本機庫")
    con = sqlite3.connect(f"file:{PROD_DB}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT date, open, high, low, close, volume FROM daily_quotes "
            "WHERE stock_id='5388' AND REPLACE(date,'-','') BETWEEN '20261101' AND '20261231' "
            "ORDER BY date"
        ).fetchall()
        notice = con.execute(
            "SELECT start_ymd, end_ymd FROM disposition_notices WHERE stock_id='5388'"
        ).fetchall()
    finally:
        con.close()
    assert rows, "5388 缺日 K"
    df = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"])
    df["date"] = df["date"].map(lambda x: "".join(ch for ch in str(x) if ch.isdigit())[:8])
    by = {d: i for i, d in enumerate(df["date"])}
    assert "20261125" in by and "20261207" in by
    left, right = by["20261125"], by["20261207"]
    res = ew.WaveAnalysisResult(mode="CHART_PATTERN", title_badge="W底", confidence_note="型態")
    res.chart_pattern = SimpleNamespace(
        points=[
            (left, float(df["low"].iloc[left]), "左腳"),
            (right, float(df["low"].iloc[right]), "右腳"),
        ],
        context=[],
    )
    ew.attach_structure_reference_pivots(res, ew._normalize_ohlcv(df))
    assert len(res.major_pivots) >= 3
    last_date = "".join(ch for ch in str(res.major_pivots[-1][1].date_str) if ch.isdigit())
    if len(last_date) == 4:
        last_date = "2026" + last_date
    assert res.major_pivots[-1][1].idx > right
    pit = sr.lookup_disposition_pit("5388", "20261230", str(PROD_DB))
    if notice:
        assert pit["is_disposition"] is True
        ctrl = sr.evaluate_disposition_control(
            [
                {
                    "trade_date": r[0],
                    "ohlc_adj": {"o": r[1], "h": r[2], "l": r[3], "c": r[4]},
                    "volume": r[5],
                }
                for r in rows
            ],
            pit,
            71.3,
        )
        assert ctrl is not None and ctrl["active"] is True
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA


def test_anti_patch_and_leave_zero_untouched():
    import re

    for path in PROD_PY:
        text = path.read_text(encoding="utf-8")
        assert "invalidation_separated_by_tick" not in text
        assert 'mode="floor"' not in text
        assert not re.search(r"if\s+(sid|symbol|stock_id)\s*==", text)
    for path in LEAVE_ZERO:
        text = path.read_text(encoding="utf-8")
        assert "PR 6D-SSOT-5A" not in text
    if PROD_DB.exists() and _INITIAL_PROD_DB_SHA:
        assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
