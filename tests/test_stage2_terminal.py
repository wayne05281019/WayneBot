# -*- coding: utf-8 -*-
"""第二階段終端：估值河流、熱力圖、盤中微結構。公式用真數，不放寬。"""
import json
import sqlite3
import threading
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

_TZ = ZoneInfo("Asia/Taipei")


def _db(tmp_path):
    path = tmp_path / "stage2.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE stock_universe (
            stock_id TEXT, stock_name TEXT, market_type TEXT, asset_type TEXT, industry TEXT
        );
        CREATE TABLE stocks (stock_id TEXT, capital_twd REAL, shares REAL);
        CREATE TABLE daily_quotes (
            date TEXT, stock_id TEXT, close REAL, volume REAL,
            high REAL, low REAL, foreign_net REAL, trust_net REAL, dealer_net REAL
        );
        CREATE TABLE emerging_quotes (
            date TEXT, stock_id TEXT, close REAL, avg_price REAL, volume REAL,
            high REAL, low REAL, foreign_net REAL, trust_net REAL, dealer_net REAL
        );
        CREATE TABLE quarterly_income (
            stock_id TEXT, year INT, season INT, eps REAL, net_income REAL
        );
        CREATE TABLE monthly_revenue (stock_id TEXT, yyyymm TEXT, revenue REAL);
        CREATE TABLE forward_eps (stock_id TEXT, as_of TEXT, eps REAL);
        CREATE TABLE daily_margin (stock_id TEXT, date TEXT, margin_bal REAL, short_bal REAL);
        CREATE TABLE index_daily (date TEXT, symbol TEXT, close REAL);
        CREATE TABLE stock_fine (stock_id TEXT, chain TEXT, theme TEXT);
        """
    )
    conn.commit()
    return path, conn


def test_quarter_restore_matches_cumulative_diff():
    from valuation_river import restore_quarters

    rows = [
        {"year": 2024, "season": 1, "eps": 1.0, "net_income": 100.0},
        {"year": 2024, "season": 2, "eps": 2.5, "net_income": 250.0},
        {"year": 2024, "season": 3, "eps": 4.0, "net_income": 400.0},
        {"year": 2024, "season": 4, "eps": 5.0, "net_income": 500.0},
    ]
    got = restore_quarters(rows)
    assert [row["eps"] for row in got] == [1.0, 1.5, 1.5, 1.0]
    assert [row["net"] for row in got] == [100.0, 150.0, 150.0, 100.0]
    assert sum(row["eps"] for row in got) == 5.0


def test_share_median_ignores_tiny_eps_and_steps_only_above_five_percent():
    from valuation_river import apply_share_step, median_shares, resolve_shares

    quarters = [
        {"net": 1000.0, "eps": 1.0},
        {"net": 2200.0, "eps": 2.0},
        {"net": 500.0, "eps": 0.10},
        {"net": 1800.0, "eps": 1.5},
    ]
    assert median_shares(quarters) == 1100
    assert resolve_shares(quarters) == 1100
    assert resolve_shares(quarters, capital_shares=2000) == 2000
    assert resolve_shares(quarters, capital_shares=2060, previous=2000) == 2000
    assert resolve_shares(quarters, capital_shares=2200, previous=2000) == 2200
    assert apply_share_step(1000, 1050) == 1000
    assert apply_share_step(1100, 1140) == 1100
    assert apply_share_step(1100, 1160) == 1160


def test_ttm_revenue_is_twelve_months_and_not_scaled_by_1000():
    from valuation_river import ps_ratio, ttm_revenue

    months = [{"yyyymm": f"{year}{month:02d}", "revenue": 100.0} for year, month in (
        [(2025, 11), (2025, 12)] + [(2026, m) for m in range(1, 13)]
    )]
    assert len(months) == 14
    total = ttm_revenue(months, "202612")
    assert total == 1200
    assert total != 1200 * 1000
    assert total != 1400
    assert ps_ratio(30, 1000, total) == 25


def test_filters_and_percentile_use_the_real_cutoffs():
    from valuation_river import keep_pe, keep_ps, percentile

    assert keep_pe(150) and not keep_pe(150.01) and not keep_pe(0) and not keep_pe(-3)
    assert keep_ps(30) and not keep_ps(30.01) and not keep_ps(0)
    assert percentile([10, 20, 30, 40, 50], 50) == 30


def _seed_quotes(conn, sid, rows):
    conn.executemany(
        "INSERT INTO daily_quotes (date, stock_id, close, volume, foreign_net, trust_net, dealer_net) "
        "VALUES (?, ?, ?, ?, 0, 0, 0)",
        [(day, sid, px, 1000) for day, px in rows],
    )


def test_emerging_river_uses_avg_price_and_listed_ps_uses_twelve_month_revenue(tmp_path):
    from valuation_river import build_valuation

    path, conn = _db(tmp_path)
    conn.execute(
        "INSERT INTO stock_universe VALUES ('2330', '台積電', '上市', '股票', '半導體業')"
    )
    conn.execute(
        "INSERT INTO stock_universe VALUES ('1260', '興櫃樣本', '興櫃', '股票', '電子業')"
    )
    conn.execute(
        "INSERT INTO quarterly_income VALUES ('2330', 2024, 1, 2, 2000)"
    )
    conn.execute(
        "INSERT INTO quarterly_income VALUES ('1260', 2024, 1, 2, 200)"
    )
    for key in ["202511", "202512"] + [f"2026{m:02d}" for m in range(1, 13)]:
        conn.execute("INSERT INTO monthly_revenue VALUES ('2330', ?, 100)", (key,))
    _seed_quotes(conn, "2330", [("20240603", 20), ("20240604", 400), ("20261201", 30)])
    conn.execute(
        "INSERT INTO emerging_quotes (date, stock_id, close, avg_price, volume) VALUES ('20240603', '1260', 99, 40, 10)"
    )
    conn.commit()
    conn.close()

    listed = build_valuation(str(path), "2330", as_of="20261216")
    assert listed.ttm_rev == 1200 * 1000
    assert listed.shares == 1000
    assert listed.ps == pytest.approx(0.025)
    assert listed.price == 30
    assert 200 not in listed.pe_sample
    assert 10 in listed.pe_sample
    assert [box["name"] for box in listed.scenarios] == ["保守", "基準", "偏多", "樂觀"]

    emerging = build_valuation(str(path), "1260", as_of="20261216")
    assert emerging.price == 40
    assert emerging.pe == pytest.approx(20)
    assert emerging.price != 99


def test_five_year_window_and_7717_axis_starts_at_first_real_quarter(tmp_path):
    from valuation_river import build_valuation, within_about_five_years

    assert within_about_five_years("20200102", "20261216") is False
    assert within_about_five_years("20240603", "20261216") is True
    path, conn = _db(tmp_path)
    conn.execute("INSERT INTO stock_universe VALUES ('2408', '南亞科', '上市', '股票', '半導體業')")
    conn.execute("INSERT INTO stock_universe VALUES ('7717', '新掛牌', '上市', '股票', '電子業')")
    conn.execute("INSERT INTO quarterly_income VALUES ('2408', 2018, 1, 2, 200)")
    conn.execute("INSERT INTO quarterly_income VALUES ('7717', 2024, 3, 1.5, 150)")
    _seed_quotes(conn, "2408", [("20200102", 20), ("20240603", 20)])
    _seed_quotes(conn, "7717", [("20200102", 10), ("20241001", 30)])
    conn.commit()
    conn.close()

    old = build_valuation(str(path), "2408", as_of="20261216")
    assert "20200102" not in {row["d"] for row in old.river}

    fresh = build_valuation(str(path), "7717", as_of="20241015")
    assert fresh.axis_start == "20240930"
    assert "20200102" not in {row["d"] for row in fresh.river}
    assert fresh.river
    assert min(row["d"] for row in fresh.river) >= "20240930"
    assert fresh.pe == pytest.approx(20)


def test_loss_making_ttm_hides_pe_and_forward_draws_estimated_river(tmp_path):
    from valuation_river import build_valuation, reprice

    path, conn = _db(tmp_path)
    conn.execute("INSERT INTO stock_universe VALUES ('3000', '虧損', '上市', '股票', '電子業')")
    conn.execute("INSERT INTO quarterly_income VALUES ('3000', 2024, 1, -1, -100)")
    conn.execute("INSERT INTO forward_eps VALUES ('3000', '20261201', 2)")
    for month in range(1, 13):
        conn.execute("INSERT INTO monthly_revenue VALUES ('3000', ?, 100)", (f"2026{month:02d}",))
    _seed_quotes(conn, "3000", [("20261201", 20)])
    conn.commit()
    conn.close()
    ttm = build_valuation(str(path), "3000", as_of="20261216", mode="ttm")
    assert ttm.ttm_eps < 0
    assert ttm.pe is None and ttm.pe_hidden
    assert ttm.lead == "股價營收比主導"
    assert ttm.estimated_pe_river is False
    fwd = reprice(ttm, 20, mode="forward")
    assert fwd.forward_eps == 2
    assert fwd.pe == pytest.approx(10)
    assert fwd.estimated_pe_river is True
    assert fwd.lead == "本益比主導"
    assert fwd.river and fwd.river[-1]["pe"] == pytest.approx(10)
    assert fwd is not ttm


def test_etf_0050_is_flagged_without_error_and_financials_let_pe_lead(tmp_path):
    from valuation_river import build_valuation

    path, conn = _db(tmp_path)
    conn.execute("INSERT INTO stock_universe VALUES ('0050', '元大台灣50', '上市', 'ETF', 'ETF')")
    conn.execute("INSERT INTO stock_universe VALUES ('2882', '國泰金', '上市', '股票', '金融保險')")
    conn.execute("INSERT INTO quarterly_income VALUES ('2882', 2024, 1, 2, 200)")
    _seed_quotes(conn, "2882", [("20240603", 20)])
    conn.commit()
    conn.close()
    etf = build_valuation(str(path), "0050")
    assert etf.is_etf is True
    assert "不適用" in etf.note
    assert etf.pe is None
    bank = build_valuation(str(path), "2882", as_of="20261216")
    assert bank.is_financial is True
    assert bank.lead == "本益比主導"
    assert bank.ps_role == "reference"
    assert bank.pe == pytest.approx(10)


def test_reprice_does_not_write_sqlite_and_refuses_production(tmp_path):
    import os

    from valuation_river import PRODUCTION_DB, ValuationRiverView, build_valuation, reprice, save_bands

    path, conn = _db(tmp_path)
    conn.execute("INSERT INTO stock_universe VALUES ('2330', '台積電', '上市', '股票', '半導體業')")
    conn.execute("INSERT INTO quarterly_income VALUES ('2330', 2024, 1, 2, 200)")
    _seed_quotes(conn, "2330", [("20240603", 20)])
    conn.commit()
    conn.close()
    view = build_valuation(str(path), "2330", persist=False)
    reprice(view, 21)
    probe = sqlite3.connect(path)
    assert probe.execute(
        "SELECT 1 FROM sqlite_master WHERE name='valuation_history_bands'"
    ).fetchone() is None
    probe.close()
    save_bands(str(path), view)
    probe = sqlite3.connect(path)
    row = probe.execute(
        "SELECT stock_id, as_of, ttm_eps, is_etf FROM valuation_history_bands"
    ).fetchone()
    probe.close()
    assert row[0] == "2330" and row[2] == pytest.approx(view.ttm_eps) and row[3] == 0
    before = os.path.getmtime(PRODUCTION_DB) if os.path.exists(PRODUCTION_DB) else None
    with pytest.raises(RuntimeError):
        save_bands(PRODUCTION_DB, ValuationRiverView(stock_id="2330", as_of="20261216"))
    if before is not None:
        assert os.path.getmtime(PRODUCTION_DB) == before


def test_listed_session_return_stays_inside_ten_percent():
    from sector_heatmap_live import session_return

    assert session_return(314.5, 369.0, -4.26, listed=True) == pytest.approx(-0.0426)
    assert session_return(314.5, 328.5, None, listed=True) == pytest.approx(314.5 / 328.5 - 1.0)
    assert session_return(314.5, 369.0, None, listed=True) == pytest.approx(-0.10)
    assert session_return(314.5, 369.0, None, listed=True, exempt=True) == pytest.approx(314.5 / 369.0 - 1.0)
    assert abs(session_return(300.0, 278.5, 7.72, listed=True)) <= 0.10


def test_heatmap_yi_badges_divergence_prior_day_and_asleep_thread(tmp_path):
    from sector_heatmap_live import (
        HeatmapPump,
        aggregate,
        apply_tab,
        build_heatmap,
        cached_heatmap,
        chip_badge,
        clear_heatmap_cache,
        divergence_tag,
        heatmap_thread_asleep,
        poll_interval_ms,
        stock_bucket,
        turnover_yi,
    )
    from market_board import profile_for

    assert turnover_yi(100000, 50) == 50
    assert chip_badge(100, 40, 10, 10) == "持續加碼"
    assert chip_badge(100, 150, 10, 10) == "由賣轉買"
    assert chip_badge(100, -20, 10, 10) == "買氣降溫"
    assert chip_badge(100, 10, 20, -5) == "土洋對作"
    assert divergence_tag(100, -0.02) == "法人逆勢吸籌"
    assert divergence_tag(-11.98, -0.02) == ""
    assert divergence_tag(-100, 0.03) == "拉高調節"
    assert stock_bucket("半導體業", "電子上游-IC", "") == "電子上游"
    members = [
        {"stock_id": str(i), "name": f"N{i}", "industry": "半導體業", "chain": "電子上游",
         "theme": "晶圓", "turnover_yi": float(i), "three_net": 10, "three_net_yi": 0.4,
         "three_delta": 4, "foreign_net": 6, "trust_net": 4, "five_net": 10, "ret5": -0.01}
        for i in range(1, 7)
    ]
    grouped = aggregate(members, mode="official")
    assert len(grouped[0]["top5"]) == 5
    assert grouped[0]["top5"][0]["stock_id"] == "6"
    assert grouped[0]["badge"] == "持續加碼"
    assert grouped[0]["divergence"] == "法人逆勢吸籌"
    outflow = [dict(m, industry="通信網路", three_net_yi=-2.0, five_net=10) for m in members[:3]]
    assert aggregate(outflow)[0]["divergence"] == ""
    assert apply_tab(grouped, "電子上游") and not apply_tab(grouped, "金融")

    listed = profile_for("上市")
    emerging = profile_for("興櫃")
    assert poll_interval_ms(listed, datetime(2026, 12, 16, 9, 10, tzinfo=_TZ)) == 5000
    assert poll_interval_ms(listed, datetime(2026, 12, 16, 10, 0, tzinfo=_TZ)) == 11000
    assert poll_interval_ms(listed, datetime(2026, 12, 16, 10, 0, tzinfo=_TZ), kind="heatmap") == 30000
    assert poll_interval_ms(listed, datetime(2026, 12, 16, 13, 10, tzinfo=_TZ)) == 5000
    assert poll_interval_ms(listed, datetime(2026, 12, 16, 13, 36, tzinfo=_TZ)) == 0
    assert poll_interval_ms(emerging, datetime(2026, 12, 16, 13, 36, tzinfo=_TZ)) == 11000
    assert poll_interval_ms(emerging, datetime(2026, 12, 16, 15, 5, tzinfo=_TZ)) == 0

    asleep_at = datetime(2026, 12, 16, 16, 0, tzinfo=_TZ)
    assert heatmap_thread_asleep(asleep_at) is True
    pump = HeatmapPump()
    missing = tmp_path / "absent.db"
    assert pump.step(asleep_at, str(missing)) is None
    assert pump.asleep and pump.sqlite_opens == 0 and not missing.exists()
    sunday = datetime(2026, 12, 13, 10, 0, tzinfo=_TZ)
    assert pump.step(sunday, str(missing)) is None and not missing.exists()

    path, conn = _db(tmp_path)
    conn.execute("INSERT INTO stock_universe VALUES ('2330', '台積電', '上市', '股票', '半導體業')")
    conn.execute("INSERT INTO stock_fine VALUES ('2330', '電子上游-IC-代工', '晶圓代工')")
    conn.execute(
        "INSERT INTO daily_quotes VALUES ('20261215', '2330', 50, 1000, 51, 49, 30, -10, 0)"
    )
    conn.execute(
        "INSERT INTO daily_quotes VALUES ('20261216', '2330', 50, 100000, 51, 49, 999, 0, 0)"
    )
    conn.commit()
    conn.close()
    live = build_heatmap(str(path), now=datetime(2026, 12, 16, 10, 0, tzinfo=_TZ), mode="official")
    assert live["chips_as_of"] == "20261215"
    assert live["chips_prior_day"] is True
    assert live["rows"][0]["three_net"] == 20
    assert live["rows"][0]["badge"] == "土洋對作"
    assert live["rows"][0]["turnover_yi"] == 50
    star = build_heatmap(str(path), now=datetime(2026, 12, 16, 10, 0, tzinfo=_TZ), mode="star")
    assert star["rows"][0]["name"] == "晶圓代工"

    clear_heatmap_cache()
    calls = {"n": 0}

    def fetch():
        calls["n"] += 1
        return {"n": calls["n"]}

    assert cached_heatmap("k", fetch, now=50)["n"] == 1
    assert cached_heatmap("k", fetch, now=55)["n"] == 1
    assert calls["n"] == 1
    assert cached_heatmap("k", fetch, now=61)["n"] == 2


def test_micro_vwap_orb_ratio_alpha_margin_and_attention():
    from intraday_microstructure import (
        alpha_value,
        attention_distance,
        attention_or_disposition,
        benchmark_for,
        buy_ratio,
        disposition_countdown,
        margin_factor,
        orb_state,
        vwap_yuan,
    )

    got = vwap_yuan({"turnover": 2000, "volume": 10}, emerging=False, prev_close=200)
    assert got["vwap"] == 200
    assert got["scaled"] is False
    assert got["vwap"] != 2000 * 1000 / 10
    rejected = vwap_yuan({"turnover": 50000, "volume": 10}, emerging=False, prev_close=200)
    assert rejected["vwap"] is None and rejected["sanity"] == "reject"
    emerging = vwap_yuan({"avg_price": 30.2, "close": 99}, emerging=True, prev_close=30)
    assert emerging["vwap"] == 30.2 and emerging["vwap_kind"] == "avg_price"

    bars = [
        {"t": "202612160900", "o": 10, "h": 11, "l": 9, "c": 10.5, "v": 1},
        {"t": "202612160905", "o": 10.5, "h": 12, "l": 10, "c": 11, "v": 1},
        {"t": "202612160914", "o": 11, "h": 11.5, "l": 10.8, "c": 11.2, "v": 1},
    ]
    forming = orb_state(bars, datetime(2026, 12, 16, 9, 10, tzinfo=_TZ), 13, 8)
    assert forming["error"] == ""
    assert forming["orb15"]["status"] == "forming"
    assert forming["orb30"]["status"] == "forming"
    assert forming["yday_high"] == 13 and forming["yday_low"] == 8
    mid = orb_state(bars, datetime(2026, 12, 16, 9, 20, tzinfo=_TZ), 13, 8)
    assert mid["orb15"]["status"] == "ready"
    assert mid["orb15"]["high"] == 12 and mid["orb15"]["low"] == 9
    assert mid["orb30"]["status"] == "forming"
    done = orb_state(bars, datetime(2026, 12, 16, 9, 40, tzinfo=_TZ), 13, 8)
    assert done["orb15"]["status"] == "ready" and done["orb30"]["status"] == "ready"

    def bar(hm, buy):
        return {"t": f"20261216{hm}", "o": 10 if buy else 11, "h": 12, "l": 9, "c": 11 if buy else 10, "v": 10}

    series = [bar("0900", True), bar("0901", True), bar("0902", False), bar("0903", False), bar("0904", False)]
    rolling = buy_ratio(series, datetime(2026, 12, 16, 9, 10, tzinfo=_TZ), emerging=False, in_session=True)
    assert rolling["mode"] == "rolling5" and rolling["ratio"] == pytest.approx(0.4)
    early = buy_ratio(series[:2], datetime(2026, 12, 16, 9, 3, tzinfo=_TZ), emerging=False, in_session=True)
    assert early["mode"] == "cumulative" and early["hidden"] is False
    assert buy_ratio(series, datetime(2026, 12, 16, 9, 10, tzinfo=_TZ), emerging=True, in_session=True)["hidden"]
    settled = buy_ratio(series, datetime(2026, 12, 16, 9, 10, tzinfo=_TZ), emerging=False, in_session=False)
    assert settled["hidden"] is False and settled["mode"] == "session"

    assert benchmark_for("上市") == "TWII" and benchmark_for("TWSE") == "TWII"
    assert benchmark_for("上櫃") == "TPEx" and benchmark_for("TWO") == "TPEx"
    assert benchmark_for("興櫃") == "TPEx" and benchmark_for("EM") == "TPEx"
    assert alpha_value(0.02, 0.005) == pytest.approx(0.015)

    margin_rows = [
        {"margin_bal": 1000, "short_bal": 100},
        {"margin_bal": 1000, "short_bal": 120},
        {"margin_bal": 1100, "short_bal": 150},
        {"margin_bal": 1300, "short_bal": 200},
    ]
    hot = margin_factor(
        emerging=False, has_margin=True, margin_rows=margin_rows,
        buy_days=[True, True, True], price_ret_3d=-0.02,
    )
    assert hot["skipped"] is False
    assert "軋空動能觀察" in hot["tags"]
    assert "短線浮額鬆動警戒" in hot["tags"]
    skipped = margin_factor(
        emerging=True, has_margin=False, margin_rows=margin_rows,
        buy_days=[True, True, True], price_ret_3d=-0.02,
    )
    assert skipped["skipped"] is True and skipped["tags"] == []

    dist = attention_distance([100, 100, 100, 100, 100, 100, 110])
    assert dist["threshold"] == 32
    assert dist["cum_pct"] == pytest.approx(10)
    assert dist["distance_pct"] == pytest.approx(22)
    assert disposition_countdown("20261220", "20261216") == 4
    count = attention_or_disposition(
        is_disposition=True, end_ymd="20261220", today="20261216",
        closes=[100, 100, 100, 100, 100, 100, 110],
    )
    assert count["kind"] == "countdown" and count["days"] == 4


def test_tick_json_stays_under_5kb_and_compose_caps_minutes(tmp_path):
    from live_scenario_terminal import build_tick
    from terminal_composite import compose, stage2_tick_fields

    path, conn = _db(tmp_path)
    conn.execute("INSERT INTO stock_universe VALUES ('2330', '台積電', '上市', '股票', '半導體業')")
    conn.execute("INSERT INTO quarterly_income VALUES ('2330', 2024, 1, 2, 200)")
    _seed_quotes(conn, "2330", [("20240603", 20)])
    conn.commit()
    conn.close()
    tick = build_tick(
        "2330",
        {"close": 20, "volume": 10, "turnover": 400, "bid": "19", "ask": "21", "bid_size": "1", "ask_size": "1"},
        market="TW", emerging=False,
        bar={"t": "202612161000", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
        bar_30={"t": "202612161000", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
        bar_15={"t": "202612160945", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
        bar_1={"t": "202612161001", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
    )
    out = stage2_tick_fields(str(path), "2330", tick)
    raw = json.dumps(out, ensure_ascii=False).encode("utf-8")
    assert len(raw) < 5120
    probe = sqlite3.connect(path)
    assert probe.execute(
        "SELECT 1 FROM sqlite_master WHERE name='valuation_history_bands'"
    ).fetchone() is None
    probe.close()
    payload = compose(str(path), "2330", {
        "structure": "多頭五浪推動",
        "board": {"freeze_hhmm": "13:35", "code": "TWSE"},
        "is_emerging": False,
        "minutes": {"1": [{"t": "x"}] * 1600},
    })
    body = payload.to_dict()
    assert set(body) >= {"scenario", "board", "valuation", "micro"}
    assert body["valuation"]["wave_degree"] == "多頭五浪推動"
    assert len(body["scenario"]["minutes"]["1"]) == 1500
    assert body["inference"] == "滾動推論，非買訊"


def test_face_static_rules_and_page_load_timeout():
    html = Path("live_terminal_face.html").read_text(encoding="utf-8")
    assert "backdrop-filter" not in html
    assert "box-shadow" not in html
    assert "infinite" not in html
    assert "Math.min(dpr || 1, 2)" in html
    assert "BAR_CAP = 1500" in html
    assert "LOG_CAP = 30" in html
    assert "📈 波浪情境終端" in html
    assert 'id="tools-b"' in html
    assert 'id="heat-asof"' in html
    assert "flex-wrap: wrap" in html
    assert "#watch { display: flex; flex-wrap: wrap;" in html
    assert "13:30 收盤定格" in html
    assert "收盤定格，僅顯示當日收盤資料" in html
    assert "五檔不混入次日報價" not in html
    assert "PEG —" not in html
    assert "基準線" in html
    assert "ensureWaveWindow" in html
    assert "minute_pivots" in html
    assert " 億" in html
    assert "雙軌估值河流（PE+PS 四情境）" in html
    assert "資金輪動熱力圖" in html
    assert "ETF 不適用 PE/PS" in html
    assert "股價營收比主導" in html
    for label, color in (
        ("強勢多頭", "#00E5FF"), ("多頭漸強", "#00802B"), ("溫和偏多", "#4CAF50"),
        ("弱勢偏多", "#76FF03"), ("盤整/轉折", "#FFEB3B"), ("弱勢偏空", "#FFB74D"),
        ("溫和偏空", "#FF7043"), ("空頭漸強", "#F44336"), ("強勢空頭", "#B71C1C"),
    ):
        assert label in html and color in html
    assert "週K｜日K｜60分｜15分" in html
    assert "當日漲停" in html and "近四季" in html and "function squarify" in html
    assert "現價 " in html and "距防守" in html and "view.official_pct" in html
    assert "slice(0, 12)" in html and "localStorage" in html
    assert "new Notification" in html
    assert "visibilitychange" in html
    assert "11000" in html and "30000" in html and "5000" in html
    assert "freeze_hhmm" in html and "15:05" in html
    assert "minmax(240px, 18%) minmax(0, 1fr) minmax(480px, 42%)" in html
    assert "96px minmax(0, 1fr)" not in html
    assert "#right-rest { flex: 0 0 auto; min-height: 280px;" in html
    assert "#B8C4D4" in html
    assert "bold 12px sans-serif" in html
    assert "globalAlpha = 0.12" in html
    assert "當日結算" not in html
    micro_src = Path("intraday_microstructure.py").read_text(encoding="utf-8")
    assert "當日均價" in micro_src and "當日結算" not in micro_src
    assert "黃燈盤整" in html and "收盤 " in html and "function niceTicks" in html
    assert "中位常態區間" in html and "row.span" in html and "overflow: hidden" in html
    assert "rgba(7,56,46," in html and "white-space: nowrap" in html
    assert "spansYears" in html and "目標 " in html
    assert "sc-px" in html and 'id="heat-bar"' in html
    assert "#121824" in html
    assert "sessionStorage" in html
    assert "multiScaleSwings" in html
    assert "官方產業" in html and "★主題題材" in html
    for tab in ("全部", "電子上游", "中游", "下游", "傳產", "金融", "軟體"):
        assert tab in html
    assert "class=\"buy\"" in html and "class=\"sell\"" in html or ".buy" in html and ".sell" in html
    start = html.find("requestAnimationFrame(function")
    assert start > 0
    assert html[start:start + 500].count("requestAnimationFrame") == 1
    for token in ("tape_note", "延伸停利", "提前減碼區", "空頭雙軌", "mtf_resonance", "賺賠比", "中途路徑", "midway_plan"):
        assert token in html

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        assert "📈 波浪情境終端" in html
        return
    import http.server
    import socketserver

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(Path(".").resolve()), **kwargs)

        def log_message(self, fmt, *args):
            return

    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(headless=True)
            except Exception as exc:
                msg = str(exc)
                if "Executable doesn't exist" in msg or "Please run the following command" in msg:
                    return
                raise
            try:
                page = browser.new_page(viewport={"width": 1600, "height": 900})
                page.goto(f"http://127.0.0.1:{port}/live_terminal_face.html", wait_until="domcontentloaded", timeout=15000)
                assert page.locator("text=波浪情境終端").count() >= 1
                assert page.locator("text=資金輪動熱力圖").count() >= 1
                overflow = page.evaluate("() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
                assert overflow
            finally:
                browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_heatmap_route_requires_the_same_token(monkeypatch, tmp_path):
    monkeypatch.setenv("WAYNE_SKIP_POLLING", "1")
    monkeypatch.setenv("LIVE_TERMINAL_TOKEN", "stage2-token")
    monkeypatch.setenv("WAYNE_DB_PATH", str(tmp_path / "empty.db"))
    monkeypatch.delenv("DB_PATH", raising=False)
    import importlib
    import main

    importlib.reload(main)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), main.HealthHandler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    import urllib.error
    import urllib.parse
    import urllib.request

    def get(path, token=""):
        req = urllib.request.Request(f"http://127.0.0.1:{port}{urllib.parse.quote(path, safe='/?=&')}")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    try:
        code, body = get("/api/live-sector-heatmap")
        assert code == 401 and json.loads(body)["error"] == "unauthorized"
        code, body = get("/api/live-sector-heatmap?tab=全部", "stage2-token")
        assert code == 200
        payload = json.loads(body)
        assert payload["tab"] == "全部"
        assert "rows" in payload
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_frozen_quote_stays_inside_the_official_day():
    from intraday_microstructure import build_micro
    from live_scenario_terminal import limit_pair

    bars = [{"t": "202612170930", "o": 312, "h": 322, "l": 310, "c": 318, "v": 100}]
    view = build_micro(
        "/tmp/wayne-no-such.db", "2408", minute_bars=bars, session_day="20261216",
        day_low=260, day_high=305.5, quote={"close": 318, "prev_close": 300, "market": "TW"},
    )
    assert view.vwap.get("vwap") is None
    for key in ("orb15", "orb30"):
        box = view.orb.get(key) or {}
        assert box.get("high") is None and box.get("low") is None
    same = limit_pair(300 / 1.0772, False)
    nxt = limit_pair(300, False)
    assert same["limit_down"] < 260 < same["limit_up"]
    assert nxt["limit_down"] > 260


@pytest.mark.production_db
def test_wave_layers_and_heat_cells_stay_inside(production_db, monkeypatch):
    """真庫開終端：放大鏡有墨水、熱力圖方塊不得伸出容器、估值游標不頂死右緣。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        pytest.skip("沒有 playwright")
    monkeypatch.setenv("WAYNE_SKIP_POLLING", "1")
    monkeypatch.setenv("WAYNE_DB_PATH", str(production_db))
    monkeypatch.delenv("DB_PATH", raising=False)
    monkeypatch.setenv("LIVE_TERMINAL_TOKEN", "stage2-visual")
    import main

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), main.HealthHandler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(headless=True)
            except Exception as exc:
                if "Executable doesn't exist" in str(exc):
                    pytest.skip("沒有 chromium")
                raise
            try:
                page = browser.new_page(viewport={"width": 1680, "height": 1100})
                page.goto(
                    f"http://127.0.0.1:{port}/live/terminal/2408?tf=D&mag=30#stage2-visual",
                    wait_until="domcontentloaded",
                    timeout=120000,
                )
                page.wait_for_function(
                    """() => {
                      const n = document.getElementById('audit');
                      if (!n || !n.textContent) return false;
                      try { return JSON.parse(n.textContent).mainBars > 0; } catch (e) { return false; }
                    }""",
                    timeout=120000,
                )
                header = page.evaluate(
                    "() => (document.getElementById('vwap').textContent || '') + (document.getElementById('micro').textContent || '')"
                )
                assert "當日結算" not in header
                if "VWAP" in header and "—" not in header.split("｜")[0]:
                    assert "當日均價" in header
                scripts = page.locator("#scripts").inner_text()
                assert "劇本甲" in scripts and "劇本乙" in scripts and "劇本丙" in scripts
                audit = json.loads(page.locator("#audit").inner_text())
                assert audit["mag"]["ink"] > 0
                page.click("#tabs button[data-tab=val]")
                page.wait_for_timeout(300)
                marks = page.evaluate(
                    "() => [...document.querySelectorAll('#scenarios .markbar i')].map(i => parseFloat(i.style.left))"
                )
                assert marks and max(marks) < 98
                page.evaluate("() => { window.pullHeat = async () => {}; }")
                page.click("#tabs button[data-tab=heat]")
                page.evaluate(
                    """() => {
                      heatCache = {chips_as_of: "20261216", rows: [
                        {name: "半導體", turnover_yi: 2525, three_net_yi: 80, ret_avg: 0.02},
                        {name: "電子零組件", turnover_yi: 1444, three_net_yi: -12, ret_avg: -0.01},
                        {name: "金融保險", turnover_yi: 800, three_net_yi: 5, ret_avg: 0.004},
                        {name: "傳產", turnover_yi: 420, three_net_yi: -3, ret_avg: -0.002},
                        {name: "生技醫療", turnover_yi: 90, three_net_yi: 1, ret_avg: 0.01},
                        {name: "其他", turnover_yi: 40, three_net_yi: -1, ret_avg: -0.003}
                      ]};
                      paintHeat();
                    }"""
                )
                leaked = page.evaluate(
                    """() => {
                      const map = document.getElementById('heat-map').getBoundingClientRect();
                      return [...document.querySelectorAll('#heat-map .cell')].filter(c => {
                        const r = c.getBoundingClientRect();
                        return r.right > map.right + 1 || r.bottom > map.bottom + 1
                          || r.left < map.left - 1 || r.top < map.top - 1;
                      }).length;
                    }"""
                )
                assert leaked == 0
                assert page.evaluate(
                    "() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1"
                )
            finally:
                browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
