# -*- coding: utf-8 -*-
"""官方快照：估值／資券餘額／暫停當沖／加權量／產業代碼。沒有真數不上欄。"""
from __future__ import annotations

import sqlite3

import pytest

from official_snapshots import (
    drop_paused_daytrade,
    ensure_schema,
    industry_name,
    overlay_fmtqik,
    overlay_index_ohlc,
    overlay_industry,
    parse_bwibbu,
    parse_fmtqik,
    parse_mi5mins_hist,
    parse_tpex_margin,
    parse_tpex_pe,
    parse_twse_margin,
    parse_twtb4u,
    paused_daytrade_ids,
    roc_to_ymd,
    sync_official_snapshots,
    valuation_plain_rows,
)
from wayne_db import ensure_core_schema


def test_roc_and_industry_codes():
    assert roc_to_ymd("1150904") == "20260904"
    assert industry_name("24") == "半導體業"
    assert industry_name("28") == "電子零組件業"
    assert industry_name("半導體業") == "半導體業"
    assert industry_name("") == ""


def test_bwibbu_skips_empty_pe_keeps_yield_and_pb():
    rows = parse_bwibbu(
        [
            {"Date": "1150904", "Code": "1101", "Name": "台泥", "PEratio": "", "DividendYield": "3.25", "PBratio": "0.80"},
            {"Date": "1150904", "Code": "2330", "Name": "台積電", "PEratio": "27.94", "DividendYield": "0.91", "PBratio": "9.72"},
            {"Date": "1150904", "Code": "9999", "Name": "空", "PEratio": "", "DividendYield": "", "PBratio": ""},
        ]
    )
    by_id = {r["stock_id"]: r for r in rows}
    assert "9999" not in by_id
    assert by_id["1101"]["pe"] is None
    assert by_id["1101"]["pb"] == 0.80
    assert by_id["1101"]["dividend_yield"] == 3.25
    assert by_id["2330"]["pe"] == 27.94


def test_tpex_pe_and_margin_fields():
    pe = parse_tpex_pe(
        [
            {
                "Date": "1150904",
                "SecuritiesCompanyCode": "6488",
                "PriceEarningRatio": "18.50",
                "PriceBookRatio": "2.10",
                "YieldRatio": "1.20",
            }
        ]
    )
    assert pe[0]["stock_id"] == "6488"
    assert pe[0]["pe"] == 18.5
    mar = parse_tpex_margin(
        [
            {
                "Date": "1150904",
                "SecuritiesCompanyCode": "6488",
                "MarginPurchaseBalance": "1234",
                "MarginPurchaseQuota": "10000",
                "MarginPurchaseUtilizationRate": "12.34",
                "ShortSaleBalance": "10",
                "ShortSaleQuota": "10000",
                "ShortSaleUtilizationRate": "0.10",
            }
        ]
    )
    assert mar[0]["margin_bal"] == 1234
    assert mar[0]["margin_util"] == 12.34


def test_twse_margin_util_from_limit_not_cost():
    rows = parse_twse_margin(
        [
            {
                "股票代號": "2330",
                "融資今日餘額": "28381",
                "融資限額": "6483092",
                "融券今日餘額": "25",
                "融券限額": "6483092",
            }
        ],
        fallback_date="20260904",
    )
    r = rows[0]
    assert r["date"] == "20260904"
    assert r["margin_bal"] == 28381
    assert abs(r["margin_util"] - 28381 / 6483092 * 100) < 0.05
    src = __import__("inspect").getsource(parse_twse_margin)
    assert "成本" not in src


def test_twtb4u_suspension_flag():
    rows = parse_twtb4u(
        [
            {"Date": "1150907", "Code": "2330", "Name": "台積電", "Suspension": ""},
            {"Date": "1150907", "Code": "0053", "Name": "元大電子", "Suspension": "Y"},
        ]
    )
    by_id = {r["stock_id"]: r for r in rows}
    assert by_id["2330"]["suspended"] == 0
    assert by_id["0053"]["suspended"] == 1


def test_fmtqik_shares_to_lots():
    rows = parse_fmtqik(
        [
            {
                "Date": "1150904",
                "TradeVolume": "9267046831",
                "TradeValue": "858244966564",
                "TAIEX": "46551.13",
                "Change": "693.47",
            }
        ]
    )
    assert rows[0]["date"] == "20260904"
    assert rows[0]["volume"] == 9267047
    assert rows[0]["close"] == 46551.13


def test_mi5mins_hist_skips_incomplete_ohlc():
    rows = parse_mi5mins_hist(
        [
            {
                "Date": "1150904",
                "OpeningIndex": "45991.28",
                "HighestIndex": "46620.96",
                "LowestIndex": "45966.86",
                "ClosingIndex": "46551.13",
            },
            {
                "Date": "1150903",
                "OpeningIndex": "",
                "HighestIndex": "46517.45",
                "LowestIndex": "45839.36",
                "ClosingIndex": "45857.66",
            },
        ]
    )
    assert len(rows) == 1
    assert rows[0]["date"] == "20260904"
    assert rows[0]["open"] == 45991.28
    assert rows[0]["high"] == 46620.96
    assert rows[0]["low"] == 45966.86
    assert rows[0]["close"] == 46551.13


def test_roundtrip_and_plain_rows_omit_empty(tmp_path):
    db = str(tmp_path / "off.db")
    ensure_core_schema(db)
    ensure_schema(db)
    conn = sqlite3.connect(db)
    now = "2026-09-04T16:00:00Z"
    conn.execute(
        "INSERT INTO daily_valuation VALUES ('2330','20260904',27.94,9.72,0.91,'twse_bwibbu',?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO daily_valuation VALUES ('1101','20260904',NULL,0.80,3.25,'twse_bwibbu',?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO daily_margin VALUES ('2330','20260904',18185,5516875,0.33,585,5516875,0.01,'twse_margn',?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO daytrade_status VALUES ('9999','20260907',1,'twse_twtb4u',?)",
        (now,),
    )
    conn.commit()
    conn.close()
    tsmc = " ".join(f"{a} {b}" for a, b in valuation_plain_rows("2330", db))
    assert "證交所本益 27.94" in tsmc
    assert "淨值 9.72" in tsmc
    assert "殖利率 0.91%" in tsmc
    assert "融資 18,185張（0.3%）" in tsmc
    assert "融券 585張（0.0%）" in tsmc
    assert "使用率" not in tsmc
    assert "成本" not in tsmc
    cement = " ".join(f"{a} {b}" for a, b in valuation_plain_rows("1101", db))
    assert "本益" not in cement
    assert "淨值 0.80" in cement
    assert "殖利率 3.25%" in cement
    assert paused_daytrade_ids(db) == {"9999"}
    out = drop_paused_daytrade(
        {"day_trade": [{"stock_id": "2330"}, {"stock_id": "9999"}], "overnight": [{"stock_id": "9999"}]},
        db,
    )
    assert [x["stock_id"] for x in out["day_trade"]] == ["2330"]
    assert [x["stock_id"] for x in out["overnight"]] == ["9999"]


def test_overlay_fmtqik_and_industry(tmp_path):
    db = str(tmp_path / "ix.db")
    from taiwan_market import ensure_index_daily_table

    ensure_index_daily_table(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO index_daily(date,symbol,close,volume,pct_change,ma20,ma60,regime,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        ("20260904", "TWII", 46000.0, 0.0, 1.0, 0, 0, "unknown", "t"),
    )
    conn.execute(
        "CREATE TABLE stock_universe (stock_id TEXT PRIMARY KEY, stock_name TEXT, market_type TEXT, asset_type TEXT, industry TEXT, is_active INT, updated_at TEXT)"
    )
    conn.execute(
        "INSERT INTO stock_universe VALUES ('2330','台積電','TW','STOCK','電子工業',1,'t')"
    )
    conn.commit()
    conn.close()
    n = overlay_fmtqik(db, parse_fmtqik([{"Date": "1150904", "TradeVolume": "9267046831", "TAIEX": "46551.13", "Change": "693.47"}]))
    assert n == 1
    conn = sqlite3.connect(db)
    vol, close, ma20, ma60 = conn.execute(
        "SELECT volume, close, ma20, ma60 FROM index_daily WHERE date='20260904'"
    ).fetchone()
    conn.close()
    assert int(vol) == 9267047
    assert close == 46551.13
    assert ma20 == 46551.13
    assert ma60 == 46551.13
    overlay_index_ohlc(
        db,
        parse_mi5mins_hist(
            [
                {
                    "Date": "1150904",
                    "OpeningIndex": "45991.28",
                    "HighestIndex": "46620.96",
                    "LowestIndex": "45966.86",
                    "ClosingIndex": "46551.13",
                }
            ]
        ),
    )
    conn = sqlite3.connect(db)
    o, h, lo, close2, vol2 = conn.execute(
        "SELECT open, high, low, close, volume FROM index_daily WHERE date='20260904'"
    ).fetchone()
    conn.close()
    assert o == 45991.28
    assert h == 46620.96
    assert lo == 45966.86
    assert close2 == 46551.13
    assert int(vol2) == 9267047
    overlay_industry(db, [("2330", "半導體業")])
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT industry FROM stock_universe WHERE stock_id='2330'").fetchone()[0] == "半導體業"
    conn.close()


def test_parse_fmtqik_rwd_and_ensure_through(tmp_path, monkeypatch):
    from official_snapshots import (
        ensure_index_fmtqik_through,
        merge_fmtqik_prefer_openapi,
        parse_fmtqik,
        parse_fmtqik_rwd,
    )
    from taiwan_market import ensure_index_daily_table

    payload = {
        "stat": "OK",
        "fields": ["日期", "成交股數", "成交金額", "成交筆數", "發行量加權股價指數", "漲跌點數"],
        "data": [
            ["115/10/02", "11,017,717,304", "938,222,196,327", "4,612,433", "48,475.74", "122.25"],
            ["115/10/05", "14,490,437,804", "1,211,041,395,113", "5,843,674", "49,712.04", "1,236.30"],
        ],
    }
    rwd = parse_fmtqik_rwd(payload)
    by = {r["date"]: r for r in rwd}
    assert by["20261005"]["close"] == 49712.04
    assert by["20261005"]["volume"] == 14490438
    assert abs(by["20261005"]["pct_change"] - 2.55) < 0.01

    openapi = parse_fmtqik(
        [{"Date": "1151002", "TradeVolume": "11017717304", "TAIEX": "48475.74", "Change": "122.25"}]
    )
    merged = merge_fmtqik_prefer_openapi(openapi, rwd)
    dates = [r["date"] for r in merged]
    assert dates == ["20261002", "20261005"]
    assert next(r for r in merged if r["date"] == "20261002")["source"] == "twse_fmtqik"

    db = str(tmp_path / "ix2.db")
    ensure_index_daily_table(db)
    # 關掉 MI5／OpenAPI，只測 rwd 月表路徑
    monkeypatch.setattr(
        "official_snapshots.fetch_json",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("skip openapi")),
    )
    monkeypatch.setattr(
        "official_snapshots.fetch_fmtqik_rwd",
        lambda ymd, timeout=45: rwd,
    )
    out = ensure_index_fmtqik_through(db, "20261005")
    assert out["ok"] is True
    assert out["wrote"] >= 1
    assert "rwd=" in str(out.get("reason") or "")
    conn = sqlite3.connect(db)
    close, vol = conn.execute(
        "SELECT close, volume FROM index_daily WHERE date='20261005'"
    ).fetchone()
    conn.close()
    assert close == 49712.04
    assert int(vol) == 14490438
    again = ensure_index_fmtqik_through(db, "20261005")
    assert again["reason"] == "already"
    assert again["wrote"] == 0


def test_fetch_twii_official_daily_bars_merges_mi5_fmtqik(monkeypatch):
    from official_snapshots import fetch_twii_official_daily_bars

    mi_rows = [
        {
            "Date": "1151113",
            "OpeningIndex": "43719.75",
            "HighestIndex": "44489.48",
            "LowestIndex": "43534.12",
            "ClosingIndex": "43675.12",
        }
    ]
    fmt_rows = [
        {
            "Date": "1151113",
            "TradeVolume": "12361787000",
            "TAIEX": "43675.12",
            "Change": "583.25",
        }
    ]

    def _fj(url, timeout=45):
        u = str(url or "")
        if "MI_5MINS" in u:
            return mi_rows
        if "FMTQIK" in u:
            return fmt_rows
        return []

    monkeypatch.setattr("official_snapshots.fetch_json", _fj)
    monkeypatch.setattr(
        "official_snapshots.fetch_fmtqik_rwd",
        lambda *_a, **_k: [],
    )
    by = fetch_twii_official_daily_bars(timeout=5)
    assert "20261113" in by
    assert float(by["20261113"]["close"]) == 43675.12
    assert float(by["20261113"]["open"]) > 0
    assert float(by["20261113"]["volume"]) > 0


def test_ensure_index_fmtqik_through_mi5_openapi_when_rwd_blocked(
    tmp_path, monkeypatch
):
    """Render 擋 www rwd 時：OpenAPI MI5＋FMTQIK 仍能補到 cap。"""
    from official_snapshots import ensure_index_fmtqik_through
    from taiwan_market import ensure_index_daily_table

    db = str(tmp_path / "ix_mi5.db")
    ensure_index_daily_table(db)
    mi_rows = [
        {
            "Date": "1151113",
            "OpeningIndex": "43719.75",
            "HighestIndex": "44489.48",
            "LowestIndex": "43534.12",
            "ClosingIndex": "43675.12",
        }
    ]
    fmt_rows = [
        {
            "Date": "1151113",
            "TradeVolume": "12361787000",
            "TAIEX": "43675.12",
            "Change": "583.25",
        }
    ]

    def _fj(url, timeout=45):
        u = str(url or "")
        if "MI_5MINS" in u:
            return mi_rows
        if "FMTQIK" in u and "openapi" in u:
            return fmt_rows
        if "FMTQIK" in u:
            return fmt_rows
        raise RuntimeError(u)

    monkeypatch.setattr("official_snapshots.fetch_json", _fj)
    monkeypatch.setattr(
        "official_snapshots.fetch_fmtqik_rwd",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("www blocked")),
    )
    # parse_mi5mins expects list of dicts from fetch_json — already shaped
    out = ensure_index_fmtqik_through(db, "20261113")
    assert out["ok"] is True
    assert out["close"] == 43675.12
    assert "mi5=" in str(out.get("reason") or "")
    conn = sqlite3.connect(db)
    o, h, lo, c, v = conn.execute(
        "SELECT open, high, low, close, volume FROM index_daily WHERE date='20261113'"
    ).fetchone()
    conn.close()
    assert float(c) == 43675.12
    assert float(o) > 0 and float(h) > 0 and float(lo) > 0
    assert float(v) > 0


def test_increment_and_glance_wire_official():
    import inspect

    from main_runner import MainRunner
    from wayne_navigator import render_first_glance_png
    from screening_engine import execute_full_screening

    src = inspect.getsource(MainRunner.run_daily_increment)
    assert "sync_official_snapshots" in src
    from official_snapshots import sync_official_snapshots as sync_fn

    sync_src = inspect.getsource(sync_fn)
    assert "overlay_index_ohlc" in sync_src
    assert "TWSE_MI5MINS" in sync_src
    assert "fetch_mis_etf_payload" in sync_src
    assert "parse_mis_etf_nav" in sync_src
    assert "fill_missing_etf_nav" in sync_src
    assert "fetch_etf_div_payload" in sync_src
    assert "parse_etf_div" in sync_src
    glance = inspect.getsource(render_first_glance_png)
    assert "fmt_lots_align" not in glance
    assert "lots_right" not in glance
    assert "_paint_lr_box" in glance
    assert 'ha="left"' in glance
    assert 'ha="right"' in glance
    scan = inspect.getsource(execute_full_screening)
    assert "drop_paused_daytrade" in scan


def test_overlay_fmtqik_new_row_does_not_write_ma20_zero(tmp_path):
    """反補丁：新列不准 INSERT ma20=0；CONFLICT 後必須用庫內收重算。"""
    import inspect

    import official_snapshots as osnap
    from taiwan_market import ensure_index_daily_table

    src = inspect.getsource(osnap.overlay_fmtqik) + inspect.getsource(osnap.overlay_index_ohlc)
    assert "0, 0, 'unknown'" not in src
    assert "recompute_index_moving_averages" in src
    db = str(tmp_path / "ma.db")
    ensure_index_daily_table(db)
    conn = sqlite3.connect(db)
    for i, close in enumerate([100.0, 101.0, 102.0, 103.0, 104.0]):
        day = f"2026090{i + 1}"
        conn.execute(
            "INSERT INTO index_daily(date,symbol,close,volume,pct_change,ma20,ma60,regime,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (day, "TWII", close, 1.0, 0.1, 0.0, 0.0, "unknown", "t"),
        )
    conn.commit()
    conn.close()
    n = overlay_fmtqik(
        db,
        parse_fmtqik(
            [{"Date": "1150906", "TradeVolume": "1000000000", "TAIEX": "110.0", "Change": "6.0"}]
        ),
    )
    assert n == 1
    conn = sqlite3.connect(db)
    ma20, ma60, close = conn.execute(
        "SELECT ma20, ma60, close FROM index_daily WHERE date='20260906'"
    ).fetchone()
    conn.close()
    assert close == 110.0
    assert ma20 == pytest.approx((100 + 101 + 102 + 103 + 104 + 110) / 6.0)
    assert ma60 == ma20
    assert ma20 > 0


def test_overlay_index_ohlc_recomputes_ma_on_new_day(tmp_path):
    from taiwan_market import ensure_index_daily_table

    db = str(tmp_path / "ohlc.db")
    ensure_index_daily_table(db)
    overlay_index_ohlc(
        db,
        parse_mi5mins_hist(
            [
                {
                    "Date": "1150904",
                    "OpeningIndex": "100",
                    "HighestIndex": "110",
                    "LowestIndex": "90",
                    "ClosingIndex": "105",
                }
            ]
        ),
    )
    conn = sqlite3.connect(db)
    ma20, close = conn.execute(
        "SELECT ma20, close FROM index_daily WHERE date='20260904'"
    ).fetchone()
    conn.close()
    assert close == 105.0
    assert ma20 == 105.0


def test_help_topics_cancelled():
    from bot_servers import HELP_TOPICS

    assert HELP_TOPICS == {}
