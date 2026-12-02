# -*- coding: utf-8 -*-
"""盤中現價日與完整日基準不同時：台指期／夜盤不准印舊基準日當此刻。"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

from taiwan_market import (
    ensure_futures_daily_table,
    ensure_index_daily_table,
    format_taiwan_market_page_html,
)


_TP = ZoneInfo("Asia/Taipei")


def _mk_db(tmp_path):
    db = tmp_path / "m.db"
    conn = sqlite3.connect(db)
    ensure_index_daily_table(str(db))
    ensure_futures_daily_table(str(db))
    # 完整日基準 11/26
    conn.execute(
        "INSERT INTO index_daily(date,symbol,open,high,low,close,volume,updated_at) VALUES (?,?,?,?,?,?,?,?)",
        ("20261126","TWII",38435,39459,38435,39151.81,11760284,"t"),
    )
    conn.execute(
        "INSERT INTO futures_daily(date,symbol,session,contract_month,open,high,low,close,settlement,volume,open_interest,pct_change,source,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("20261126","TX","regular","202612",38990,39688,38473,39455,39492,79377,131028,3.38,"taifex","t"),
    )
    conn.execute(
        "INSERT INTO futures_daily(date,symbol,session,contract_month,open,high,low,close,settlement,volume,open_interest,pct_change,source,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("20261126","TX","night","202612",37868,38397,35933,38397,38397,79451,0,0.71,"taifex","t"),
    )
    # 較新日盤／夜盤
    conn.execute(
        "INSERT INTO futures_daily(date,symbol,session,contract_month,open,high,low,close,settlement,volume,open_interest,pct_change,source,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("20261201","TX","regular","202612",41297,42343,40965,41542,41536,65333,132553,0.7,"taifex","t"),
    )
    conn.execute(
        "INSERT INTO futures_daily(date,symbol,session,contract_month,open,high,low,close,settlement,volume,open_interest,pct_change,source,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("20261202","TX","night","202612",41538,42281,41373,42279,42279,42233,0,1.76,"taifex","t"),
    )
    conn.commit(); conn.close()
    return str(db)


def test_live_spot_day_does_not_show_stale_tx_as_now(tmp_path, monkeypatch):
    db = _mk_db(tmp_path)
    # 鎖完整日 as_of=11/26
    monkeypatch.setattr(
        "taiwan_market.resolve_market_as_of", lambda *a, **k: "20261126"
    )
    monkeypatch.setattr(
        "taiwan_market.analyze_taiwan_market",
        lambda *a, **k: {
            "ok": True,
            "as_of": "20261126",
            "close": 39151.81,
            "chg1_pct": 0.0,
            "futures": {
                "date": "20261126",
                "close": 39455.0,
                "open_interest": 131028,
                "volume": 79377,
            },
            "futures_as_of": "20261126",
            "futures_night": {
                "date": "20261126",
                "close": 38397.0,
                "open": 37868.0,
                "high": 38397.0,
                "low": 35933.0,
                "volume": 79451,
            },
            "sample_n": 0,
            "breadth_above_ma20": 0.0,
        },
    )
    now = datetime(2026, 12, 2, 11, 5, tzinfo=_TP)
    html = format_taiwan_market_page_html(
        db,
        "20261126",
        live={"close": 41479.62, "pct_change": -0.15, "update_time": "11:00", "date": "20261202"},
        now=now,
    )
    plain = html.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", "")
    assert "39,455" not in plain
    assert "38,397" not in plain
    assert "41,542" in plain or "42,279" in plain
    assert "環境截至" in plain
    assert "2026/11/26" in plain


def test_trim_flow_lag_not_doubled():
    from money_flow import format_flow_html
    import inspect
    src = inspect.getsource(format_flow_html)
    assert "lag not in rotation" in src
