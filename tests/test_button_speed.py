"""按鍵加速不准改結果：廣度逐檔取 20 根＝舊全史版；夜盤缺日補抓節流。"""

import sqlite3

import biaoke_level_learn as bll
import taiwan_market as tm


def _mk_db(path):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE daily_quotes (date TEXT, stock_id TEXT, close REAL, PRIMARY KEY(date, stock_id))"
    )
    conn.execute("CREATE TABLE stock_universe (stock_id TEXT, is_active INTEGER)")
    conn.executemany(
        "INSERT INTO stock_universe VALUES (?,?)",
        [("1101", 1), ("2330", 1), ("2454", 1), ("9999", 0), ("00878", 1)],
    )
    rows = []
    for i in range(40):
        d = f"202601{i + 1:02d}" if i < 31 else f"202602{i - 30:02d}"
        rows.append((d, "1101", 10.0 + i))  # 一路漲 → 站上月線
        rows.append((d, "2330", 100.0 - i))  # 一路跌 → 月線下
        rows.append((d, "9999", 5.0))  # 下市不算
        rows.append((d, "00878", 20.0))  # 非 4 碼不算
        if i >= 30:
            rows.append((d, "2454", 50.0))  # 新上市不足 20 根 → 不算
    conn.executemany("INSERT INTO daily_quotes VALUES (?,?,?)", rows)
    conn.commit()
    conn.close()


def test_breadth_only_last_20_closes(tmp_path):
    db = str(tmp_path / "b.db")
    _mk_db(db)
    out = tm._breadth_from_db(db, "20260209")
    assert out == {"above_ma20_pct": 50.0, "sample_n": 2}
    assert tm._breadth_from_db(db, "20990101") == {"above_ma20_pct": 0.0, "sample_n": 0}


def test_tx_night_missing_retry_throttled(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(bll, "_TX_NIGHT_TRY_AT", {})
    monkeypatch.setattr(bll, "_load_tx_futures_daily", lambda *a, **k: [])
    monkeypatch.setattr("taiwan_market.sync_futures_daily", lambda db, dates=None, **k: calls.append(list(dates)))
    monkeypatch.setattr("trading_calendar.futures_night_date_cap", lambda: "20261209")
    bars = [{"date": "20261208"}, {"date": "20261209"}]
    db = str(tmp_path / "t.db")
    assert bll._ensure_tx_night_for_teach(db, bars) == 2
    assert bll._ensure_tx_night_for_teach(db, bars) == 0
    assert len(calls) == 1
    monkeypatch.setattr(bll, "_TX_NIGHT_RETRY_SEC", 0.0)
    assert bll._ensure_tx_night_for_teach(db, bars) == 2
    assert len(calls) == 2
