# -*- coding: utf-8 -*-
"""盤中即時 vs 盤後官方雙軌隔離＋30/60分K動態銜接：驗收清單 (a)～(p) 永久單元測試。"""
import re
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402

import intraday_dual_track as idt  # noqa: E402

TZ = ZoneInfo("Asia/Taipei")
DAY = "20261211"


def _now(h, m, d=11):
    return datetime(2026, 12, d, h, m, tzinfo=TZ)


def _mode(h, m, market=idt.MKT_TW, **kw):
    kw.setdefault("trading_day", True)
    kw.setdefault("index_traded", True)
    return idt.market_mode(_now(h, m), market, **kw)


def _snap(price, *, h=10, m=30, market=idt.MKT_TW, ref=100.0, hi=None, lo=None, cum=1000.0,
          t1_high=0.0, t1_low=0.0, b60=(), b30=(), **kw):
    mode = kw.pop("mode", None) or _mode(h, m, market)
    return idt.IntradaySnapshot(
        symbol="1234", name="測試", market=market, mode=mode, today=DAY,
        quote_ts=f"{h:02d}:{m:02d}", quote_min=h * 60 + m, price=price, open=kw.pop("open", ref),
        high=hi if hi is not None else max(price, ref), low=lo if lo is not None else min(price, ref),
        cum_lots=cum, ref_price=ref, t1_close=ref, t1_high=t1_high, t1_low=t1_low,
        bars60=tuple(b60), bars30=tuple(b30), built_min=h * 60 + m, **kw,
    )


def _bull_lv(close=100.0):
    return idt.T1Levels(
        close=close, defense=95.0, defense_name="防守", inv=90.0, side="bull",
        ladder=[(90.0, "失效線"), (95.0, "防守"), (105.0, "前高"), (110.0, "目標1"), (120.0, "目標2")],
    )


def _bear_lv(close=167.5):
    return idt.T1Levels(
        close=close, defense=155.0, defense_name="前低測試", inv=181.5, side="bear",
        ladder=[(115.0, "W5_1.00x"), (135.6, "W5_0.618x"), (155.0, "前低測試"), (181.5, "失效線")],
    )


def _bars(day, starts, base=100.0, v=100.0):
    return [{"t": f"{day}{s // 60:02d}{s % 60:02d}", "o": base, "h": base + 1, "l": base - 1, "c": base, "v": v}
            for s in starts]


# ---------------------------------------------------------------- 渲染整合用假資料（不連網、不讀正式庫）


def _synthetic_rows(n=180, scale=1.0):
    d = pd.bdate_range("2026-04-01", periods=n)
    x = np.arange(n)
    c = (100 + 12 * np.sin(x / 9.0) + x * 0.15) * scale
    rows = []
    for i in range(n):
        o = c[i - 1] if i else c[i]
        rows.append({"date": d[i].strftime("%Y%m%d"), "stock_name": "仁新*", "open": float(o),
                     "high": float(max(o, c[i]) * 1.01), "low": float(min(o, c[i]) * 0.99),
                     "close": float(c[i]), "volume": 1500.0 + 300 * (i % 5), "turnover_k": 0.0})
    return rows


def _layout_issues(fig):
    r = fig.canvas.get_renderer()
    fb = fig.bbox
    bad = []
    main = fig.axes[0]
    texts = list(fig.texts) + [t for a in fig.axes for t in a.texts]
    for t in texts:
        if not t.get_text().strip() or not t.get_visible():
            continue
        e = t.get_window_extent(r)
        if e.x0 < fb.x0 - 1 or e.x1 > fb.x1 + 1 or e.y0 < fb.y0 - 1 or e.y1 > fb.y1 + 1:
            bad.append(("出框", t.get_text()))
    right = [t for t in main.texts if t.get_position()[0] > 1.0 and t.get_transform() != main.transData]
    for i, a in enumerate(right):
        for b in right[i + 1:]:
            if a.get_window_extent(r).overlaps(b.get_window_extent(r)):
                bad.append(("右軸互壓", a.get_text(), b.get_text()))
    ys = [t.get_position()[1] for t in right]
    return bad, [t.get_text() for t in right], ys


def _make_env(monkeypatch, tmp_path, rows):
    import disposition_status as ds
    import scenario_forecast_chart as sfc
    import vol_zone_chart as vz

    df = pd.DataFrame(rows)
    monkeypatch.setattr(vz, "load_official_ohlc", lambda *a, **k: df.copy())
    monkeypatch.setattr(ds, "disposition_for", lambda *a, **k: None)
    sfc._SF_LIVE_MEMO.clear()
    grab = {}
    orig_close = sfc.plt.close

    def _grab(fig=None):
        if fig is not None and hasattr(fig, "texts") and fig.axes:
            grab["all"] = [t.get_text() for t in fig.texts] + [t.get_text() for a in fig.axes for t in a.texts]
            grab["layout"] = _layout_issues(fig)
        return orig_close(fig)

    monkeypatch.setattr(sfc.plt, "close", _grab)
    last = rows[-1]
    day = (pd.Timestamp(last["date"]) + pd.offsets.BDay(1)).strftime("%Y%m%d")
    return SimpleNamespace(sfc=sfc, rows=rows, t1=last, day=day, grab=grab, tmp=tmp_path)


@pytest.fixture
def env(monkeypatch, tmp_path):
    return _make_env(monkeypatch, tmp_path, _synthetic_rows())


def _env_snap(env, price, *, h=10, m=30, cum=900.0, with_30m=False, market=idt.MKT_TW, mode=None,
              hi=None, lo=None, sim=None, ref=None):
    t1c = float(env.t1["close"])
    ref = ref or t1c
    b60, b30 = [], []
    for r in env.rows[-8:]:
        for j, s0 in enumerate((540, 600, 660, 720, 780)):
            b60.append({"t": f"{r['date']}{s0 // 60:02d}{s0 % 60:02d}", "o": r["open"], "h": r["high"],
                        "l": r["low"], "c": r["close"] + 0.01 * j * ref / 100, "v": 200.0})
        if with_30m:
            for j, s0 in enumerate(range(540, 810, 30)):
                b30.append({"t": f"{r['date']}{s0 // 60:02d}{s0 % 60:02d}", "o": r["open"], "h": r["high"],
                            "l": r["low"], "c": r["close"] + 0.02 * (j % 3) * ref / 100, "v": 100.0})
    mode = mode or idt.MarketMode(idt.MODE_LIVE, "盤中即時", market, early=h * 60 + m < 555,
                                  auction=market == idt.MKT_TW and h * 60 + m >= 805)
    s = idt.IntradaySnapshot(
        symbol="6696", name="仁新*", market=market, mode=mode, today=env.day,
        quote_ts=f"{h:02d}:{m:02d}", quote_min=h * 60 + m, price=price, open=ref,
        high=hi if hi is not None else max(price, ref), low=lo if lo is not None else min(price, ref),
        cum_lots=cum, ref_price=ref, t1_close=t1c, t1_high=float(env.t1["high"]), t1_low=float(env.t1["low"]),
        sim_price=sim, bars60=tuple(b60), bars30=tuple(b30), built_min=h * 60 + m, source="test",
    )
    return idt.finalize_snapshot(s)


def _render(env, snap, name="x"):
    return env.sfc.render_scenario_forecast("6696", "x.db", str(env.tmp / f"{name}.png"), snapshot=snap)


# (a) 盤中 vs 盤後雙軌隔離 & 興櫃「盤中即時成交價 vs 盤後官方均價」切換
def test_a_dual_track_isolation_and_emerging_price_switch(env, monkeypatch):
    rt = {"close": 318.0, "avg_price": 318.0, "last_price": 322.5, "high": 323.0, "low": 311.0,
          "volume": 90, "yesterday_close": 310.05, "update_time": "14:15:00"}
    m = _mode(14, 15, idt.MKT_EM, official_ymd="20261210")
    s = idt.snapshot_from_quote(rt, symbol="7853", market=idt.MKT_EM, mode=m, now=_now(14, 15),
                                t1={"close": 310.05, "high": 312, "low": 305})
    assert m.mode == idt.MODE_LIVE and s.price == 322.5 and s.avg_price == 318.0
    assert s.price_word == "興櫃即時成交價"
    monkeypatch.setattr(idt, "official_latest_ymd", lambda *a, **k: DAY)
    mode_c, snap_c = idt.build_snapshot("7853", "x.db", now=_now(15, 30), emerging=True,
                                        fetch_quote=lambda: rt, index_traded=True)
    assert mode_c.mode == idt.MODE_OFFICIAL and snap_c is None  # 官方均價落地 → 走盤後官方，不碰即時
    em = _env_snap(env, round(float(env.t1["close"]) * 1.03, 2), h=14, m=15, market=idt.MKT_EM)
    p, cap, meta = _render(env, em, "a")
    assert p and meta["market_mode"] == idt.MODE_LIVE
    assert "盤中快照・未收盤時間戳" in cap.splitlines()[0]
    assert "興櫃即時成交價" in cap
    assert "收盤後改櫃買官方當日均價" in meta["report"]


# (b) 非交易日、08:45 盤前試撮排除、颱風假（09:05 後大盤無量）→ 模式 C
def test_b_non_trading_preopen_typhoon_force_official():
    sat = idt.market_mode(_now(10, 0, d=12), idt.MKT_TW)
    assert sat.mode == idt.MODE_OFFICIAL and "非交易日" in sat.reason
    pre = _mode(8, 45)
    assert pre.mode == idt.MODE_OFFICIAL and "試撮價排除" in pre.reason
    night = _mode(0, 37)
    assert night.mode == idt.MODE_OFFICIAL and "尚未開盤" in night.reason and "試撮" not in night.reason
    typ = _mode(9, 30, index_traded=False)
    assert typ.mode == idt.MODE_OFFICIAL and "颱風" in typ.reason
    assert _mode(9, 3, index_traded=False).mode == idt.MODE_LIVE  # 09:05 前不判颱風
    assert idt.market_mode(_now(10, 0), idt.MKT_TW, trading_day=False).mode == idt.MODE_OFFICIAL


# (c) 13:45 盤後空窗定格不倒退昨收 & 模式 B 短 TTL，官方落地後自動切 C
def test_c_frozen_window_and_short_ttl_switch(monkeypatch):
    rt = {"close": 329.5, "high": 330.0, "low": 326.0, "volume": 31000, "yesterday_close": 325.0,
          "update_time": "13:30:00"}
    monkeypatch.setattr(idt, "official_latest_ymd", lambda *a, **k: "20261210")
    monkeypatch.setattr(idt, "_t1_bar", lambda *a, **k: {"close": 325.0, "high": 330, "low": 320})
    monkeypatch.setattr(idt, "_daily_count", lambda *a, **k: 5)
    mode_b, snap_b = idt.build_snapshot("2408", "x.db", now=_now(13, 45), fetch_quote=lambda: rt,
                                        fetch_minutes=lambda iv: [], index_traded=True)
    assert mode_b.mode == idt.MODE_FROZEN
    assert snap_b.price == 329.5 and snap_b.price != snap_b.t1_close  # 不倒退昨收
    assert snap_b.price_word == "盤後定格" and snap_b.quote_ts == "13:30"
    assert 180 <= idt.ttl_for(idt.MODE_FROZEN) <= 300
    assert idt.ttl_for(idt.MODE_FROZEN) < idt.ttl_for(idt.MODE_OFFICIAL)
    monkeypatch.setattr(idt, "official_latest_ymd", lambda *a, **k: DAY)
    mode_c, snap_c = idt.build_snapshot("2408", "x.db", now=_now(14, 30), fetch_quote=lambda: rt,
                                        fetch_minutes=lambda iv: [], index_traded=True)
    assert mode_c.mode == idt.MODE_OFFICIAL and snap_c is None


# (d) 13:27 尾盤試撮：標註「尾盤試撮中」、鎖 13:25 實際成交、模擬價不觸發四象限警報
def test_d_closing_auction_label_and_no_alarm(env):
    auc = _mode(13, 27)
    assert auc.mode == idt.MODE_LIVE and auc.auction
    idt._LAST_REAL.clear()
    t1 = {"close": 100.0, "high": 101, "low": 99}
    idt.snapshot_from_quote({"close": 101.5, "last_trade": 101.5, "yesterday_close": 100.0, "update_time": "13:24:50"},
                            symbol="9999", market=idt.MKT_TW, mode=_mode(13, 24), now=_now(13, 24), t1=t1)
    s = idt.snapshot_from_quote({"close": 106.0, "last_trade": 0, "yesterday_close": 100.0, "update_time": "13:27:00"},
                                symbol="9999", market=idt.MKT_TW, mode=auc, now=_now(13, 27), t1=t1)
    assert s.price == 101.5 and s.sim_price == 106.0
    w = idt.four_quadrant(s, _bull_lv())
    assert w.scenario == "S1" and not w.marks  # 106 模擬價越過 105 也不觸發越線
    t1c = float(env.t1["close"])
    live = _env_snap(env, round(t1c * 1.01, 2), h=13, m=27, sim=round(t1c * 1.05, 2))
    p, cap, meta = _render(env, live, "d")
    assert p and "尾盤試撮中" in cap and "不觸發越線／破線警報" in cap
    assert any("尾盤試撮中" in t for t in env.grab["all"])


# (e) T-1 基準鎖定（突破不被盤中高點拉走、情境 2 遞進）& 多頭四象限（等號邊界、一次越過全數目標）
def test_e_t1_lock_and_bull_quadrants(env):
    t1c = float(env.t1["close"])
    _, cap1, m1 = _render(env, _env_snap(env, round(t1c * 1.08, 2), hi=round(t1c * 1.09, 2)), "e1")
    _, cap2, m2 = _render(env, _env_snap(env, round(t1c * 0.95, 2)), "e2")
    assert m1["targets"] == m2["targets"] and m1["invalidation_price"] == m2["invalidation_price"]
    assert m1["title_badge"] == m2["title_badge"]
    assert f"鎖定 T-1 {env.t1['date'][4:6]}/{env.t1['date'][6:]} 收盤" in cap1
    assert "【盤中即時盯盤與後續關卡注意】" in cap1 and "【持股週期與上下雙向防守】" not in cap1
    lv = _bull_lv()
    assert idt.four_quadrant(_snap(90.0), lv).scenario == "S4"
    s3 = idt.four_quadrant(_snap(93.0), lv)
    assert s3.scenario == "S3" and "警戒：盤中已跌破原防守 95.0（目前低於防守 -2.1%" in s3.lines[0]
    eq = idt.four_quadrant(_snap(95.0), lv)
    assert eq.scenario == "S1" and "正在測試原防守 95.0" in eq.lines[0]
    s2 = idt.four_quadrant(_snap(112.0), lv)
    assert s2.scenario == "S2" and "越過原壓力 105.0、110.0" in s2.lines[0]
    assert s2.up_watch == [(120.0, "目標2")] and s2.marks == {105.0: "▲越過", 110.0: "▲越過"}
    top = idt.four_quadrant(_snap(125.0), lv)
    assert any("已越過全數既有目標 120.0" in ln and "待收盤重算級別" in ln for ln in top.lines)


# (f) 空頭雙向隔離：3036 盤中 167.5 不誤報停損、183.0 站回失效線 181.5 顯示化解試探
def test_f_bear_3036_no_false_stop():
    lv = _bear_lv()
    rng = idt.four_quadrant(_snap(167.5, ref=167.5), lv)
    assert rng.scenario == "B-RANGE" and "非停損訊號" in rng.lines[0]
    assert not any("停損" in ln.replace("非停損", "") for ln in rng.lines)
    up = idt.four_quadrant(_snap(183.0, ref=167.5), lv)
    assert up.scenario == "B-UP" and "空頭失效線 181.5" in up.lines[0] and "化解試探" in up.lines[0]
    assert not any("停損" in ln.replace("非停損", "") for ln in up.lines)
    dn = idt.four_quadrant(_snap(150.0, ref=167.5), lv)
    assert dn.scenario == "B-DOWN" and dn.down_watch == [(135.6, "W5_0.618x")]


# (g) 影線（今高突破拉回、今低破線拉腳）& 向上／向下未回補跳空缺口
def test_g_wick_and_gap_detection():
    lv = _bull_lv()
    up = idt.wick_gap_notes(_snap(103.0, hi=106.0, lo=100.0), lv)
    assert any("曾越過原壓力 105.0（今高 106.0）" in t and "上影線" in t for t in up)
    dn = idt.wick_gap_notes(_snap(97.0, hi=98.0, lo=94.0), lv)
    assert any("曾破原防守 95.0（今低 94.0）" in t and "拉回守住" in t for t in dn)
    assert any("向上跳空缺口" in t for t in idt.wick_gap_notes(_snap(104.0, hi=104.5, lo=102.5, t1_high=101.0), lv))
    assert any("向下跳空缺口" in t for t in idt.wick_gap_notes(_snap(96.0, hi=97.0, lo=95.5, t1_low=98.0), lv))


# (h) 單一快照圖文零價差、同日／同小時 upsert 不重複、日K／分K隔離
def test_h_single_snapshot_upsert_and_isolation(env):
    rows = [{"date": "20261210", "open": 99, "high": 101, "low": 98, "close": 100, "volume": 900}]
    out = idt.upsert_daily(rows, _snap(103.0, hi=104.0, lo=99.5, cum=1200))
    again = idt.upsert_daily(out + [dict(out[-1])], _snap(102.0, hi=103.5, lo=99.0, cum=1500))
    today = [r for r in again if str(r["date"]).replace("-", "") == DAY]
    assert len(today) == 1 and (today[0]["high"], today[0]["low"], today[0]["close"]) == (104.0, 99.0, 102.0)
    bars = [{"t": f"{DAY}0900", "o": 100, "h": 106, "l": 99, "c": 104, "v": 300},
            {"t": f"{DAY}1000", "o": 104, "h": 104.5, "l": 103, "c": 104, "v": 50},
            {"t": f"{DAY}1000", "o": 104, "h": 104.5, "l": 103, "c": 104, "v": 40}]
    m60 = idt.upsert_minute(bars, _snap(103.5, h=10, m=40, hi=106.0, lo=99.0, cum=500), "60m")
    assert [b["t"] for b in m60] == [f"{DAY}0900", f"{DAY}1000"]
    assert (m60[-1]["h"], m60[-1]["l"], m60[-1]["v"]) == (104.5, 103.0, 200.0)  # 全日高低／總量不灌入
    t1c = float(env.t1["close"])
    s = _env_snap(env, round(t1c * 1.02, 2), h=11, m=5)
    p, cap, meta = _render(env, s, "h")
    px = env.sfc.fmt_close(s.price)
    assert p and meta["price"] == s.price and meta["quote_ts"] == "11:05"
    assert "盤中快照・未收盤時間戳" in cap.splitlines()[0]
    assert any(ln.endswith(f"11:05 盤中現價 {px}】") for ln in cap.splitlines())
    fig = "\n".join(env.grab["all"])
    assert f"盤中現價 {px}" in fig and "盤中即時" in fig and "11:05" in fig and "未收盤" in fig


# (i) 30分K兩根合成進行中 60分K & 早盤 30分K 補位（圖文同步＋magnifier_tf 快取隔離）
def test_i_30m_heal_and_early_magnifier(env):
    assert idt.bars_per_day(idt.MKT_TW, "60m") == 5 and idt.bars_per_day(idt.MKT_TW, "30m") == 9
    assert idt.bars_per_day(idt.MKT_EM, "60m") == 6 and idt.bars_per_day(idt.MKT_EM, "30m") == 12
    b30 = [{"t": f"{DAY}0900", "o": 10, "h": 11, "l": 9.5, "c": 10.5, "v": 100},
           {"t": f"{DAY}0930", "o": 10.5, "h": 12, "l": 10, "c": 11.5, "v": 50},
           {"t": f"{DAY}1300", "o": 11.5, "h": 11.8, "l": 11.2, "c": 11.6, "v": 30}]
    healed = idt.heal_60_from_30([], b30, DAY)
    assert healed[0] == {"t": f"{DAY}0900", "o": 10, "h": 12, "l": 9.5, "c": 11.5, "v": 150}
    assert healed[-1]["t"] == f"{DAY}1300"
    full = _bars("20261210", range(0, 25))
    assert idt.choose_magnifier(565, _mode(9, 25), full, full) == "30m"
    assert idt.choose_magnifier(630, _mode(10, 30), full, full) == "60m"
    assert idt.choose_magnifier(660, _mode(11, 0), full[:12], full) == "30m"
    assert idt.choose_magnifier(660, _mode(11, 0), [], []) == "none"
    assert idt.cache_key("3609", "A", "30m", 1) != idt.cache_key("3609", "A", "60m", 1)
    s = _env_snap(env, round(float(env.t1["close"]) * 1.01, 2), h=9, m=25, with_30m=True)
    assert s.magnifier_tf == "30m"
    p, cap, meta = _render(env, s, "i")
    assert p and meta["magnifier_tf"] == "30m"
    fig = "\n".join(env.grab["all"])
    # 放大鏡實際是 30 分 K 時，近端抬頭用同一週期。
    assert "近端細微結構：30分K" in fig
    assert "近端細微結構：60分K" not in fig
    assert "60分K細浪放大鏡" not in fig
    assert "30分K確認（早盤／缺檔補位）" in meta["report"]


# (j) 開盤前 15 分鐘不判量能倍數、不入 4 日背離 & 09:15 後分段 U 型預估量
def test_j_early_volume_and_u_curve(env):
    assert idt.projected_volume(500, 9 * 60 + 10) is None and idt.u_curve_frac(9 * 60 + 14) is None
    pts = {(9, 30): 0.25, (10, 0): 0.40, (11, 0): 0.58, (12, 0): 0.74, (13, 0): 0.88, (13, 30): 1.0}
    for (h, m), f in pts.items():
        assert idt.u_curve_frac(h * 60 + m) == pytest.approx(f)
    assert idt.projected_volume(250, 9 * 60 + 30) == pytest.approx(1000.0)
    assert idt.u_curve_frac(15 * 60, idt.MKT_EM) == pytest.approx(1.0)
    assert idt.u_curve_frac(9 * 60 + 40, idt.MKT_EM) == pytest.approx(0.25)
    s = _env_snap(env, round(float(env.t1["close"]) * 1.01, 2), h=9, m=10, cum=120.0)
    p, cap, meta = _render(env, s, "j")
    vol = next(ln for ln in meta["report"].splitlines() if ln.startswith("量能："))
    assert "早盤試探期（量能待穩定）" in vol and "倍數不判" in vol and "不納入近 4 日量價背離" in vol
    assert "預估" not in vol and not re.search(r"\d\s*倍", vol)


# (k) 股／張正規化、5／20 日均量只取 T-5～T-1 & 盤中近 4 日背離用預估全日量
def test_k_units_t1_average_and_projected_divergence(env, monkeypatch):
    assert idt.to_lots(2_500_000, "shares") == 2500.0 and idt.to_lots(2500, "lots") == 2500.0
    hist = [float(v) for v in range(1, 21)]
    assert idt.avg_volume_t1(hist, 5) == pytest.approx(18.0)
    assert idt.avg_volume_t1(hist, 20) == pytest.approx(10.5)
    import main_force_intent as mfi

    seen = {}
    orig = mfi.read_intent

    def spy(df, *a, **k):
        seen["last_vol"] = float(df["volume"].iloc[-1])
        seen["n"] = len(df)
        return orig(df, *a, **k)

    monkeypatch.setattr(mfi, "read_intent", spy)
    s = _env_snap(env, round(float(env.t1["close"]) * 1.01, 2), h=11, m=0, cum=580.0)
    p, cap, meta = _render(env, s, "k")
    assert seen["last_vol"] == pytest.approx(1000.0)  # 580 ÷ 58%
    vol = next(ln for ln in meta["report"].splitlines() if ln.startswith("量能："))
    assert "累計量 580 張（預估 1,000 張）" in vol and "均量只取 T-5～T-1" in vol
    t1_avg = idt.avg_volume_t1([r["volume"] for r in env.rows], 5)
    assert f"5 日均量 {1000.0 / t1_avg:.1f} 倍" in vol


# (l) Tick Size 漲跌停（109.0 → 119.5 鎖死）& 處置股不套 U 型／除權息參考價計算
def test_l_tick_limits_disposition_and_ex_dividend():
    assert [idt.tick_size(p) for p in (9.99, 10, 49.9, 50, 99.9, 100, 499.5, 500, 999, 1000)] == [
        0.01, 0.05, 0.05, 0.1, 0.1, 0.5, 0.5, 1.0, 1.0, 5.0]
    assert idt.limit_prices(109.0) == (119.5, 98.1)
    assert idt.limit_prices(11915.0) == (13105.0, 10725.0)
    # 昨收 300 的跌停是 270.00。漲跌幅只留 5.83% 回推會變成 300.009，不能進成 270.50。
    assert idt.limit_prices(300.0) == (330.0, 270.0)
    assert idt.limit_prices(317.5 / 1.0583) == (330.0, 270.0)
    assert idt.limit_prices(9.5) == (10.45, 8.55)
    assert idt.limit_prices(10.0) == (11.0, 9.0)
    assert idt.limit_prices(49.9) == (54.8, 44.95)
    assert idt.limit_prices(50.0) == (55.0, 45.0)
    assert idt.limit_prices(99.5) == (109.0, 89.6)
    assert idt.limit_prices(100.0) == (110.0, 90.0)
    assert idt.limit_prices(499.5) == (549.0, 450.0)
    assert idt.limit_prices(500.0) == (550.0, 450.0)
    assert idt.limit_prices(999.0) == (1095.0, 900.0)
    assert idt.limit_prices(1000.0) == (1100.0, 900.0)
    assert idt.limit_lock_note(_snap(119.5, ref=109.0, hi=119.5, lo=110.0)).startswith("漲停鎖死（量能受限")
    assert idt.limit_lock_note(_snap(98.1, ref=109.0, hi=105.0, lo=98.1)).startswith("跌停鎖死（量能受限")
    assert idt.limit_lock_note(_snap(119.0, ref=109.0, hi=119.5)) == ""
    assert idt.limit_lock_note(_snap(119.5, ref=109.0, hi=119.5, new_listing=True)) == ""
    assert idt.projected_volume(300, 11 * 60, disposition=True) == 300.0
    rt = {"close": 99.0, "yesterday_close": 95.0, "high": 99.5, "low": 94.5, "volume": 100, "update_time": "10:00:00"}
    s = idt.snapshot_from_quote(rt, symbol="1234", market=idt.MKT_TW, mode=_mode(10, 0), now=_now(10, 0),
                                t1={"close": 100.0, "high": 101, "low": 99})
    assert s.ref_price == 95.0 and s.chg_pct == pytest.approx(4.2105, abs=1e-3)  # 除息參考價 95，非昨收 100


# (m) 興櫃零成交／停牌防 Y 軸歸零、50% 熔斷 & 興櫃盤中不判實體影線
def test_m_emerging_halt_circuit_and_no_body_wick(env):
    rt = {"close": 0, "last_price": 0, "high": 0, "low": 0, "volume": 0, "halted": True,
          "yesterday_close": 50.0, "update_time": "10:00:00"}
    m = _mode(10, 0, idt.MKT_EM)
    s = idt.snapshot_from_quote(rt, symbol="7853", market=idt.MKT_EM, mode=m, now=_now(10, 0),
                                t1={"close": 50.0, "high": 51, "low": 49})
    assert s.halted and s.price == s.high == s.low == 50.0 and s.halt_note == "盤中尚無成交／暫停交易"
    row = idt.upsert_daily([{"date": "20261210", "open": 49, "high": 51, "low": 48, "close": 50, "volume": 9}], s)[-1]
    assert min(row["open"], row["high"], row["low"], row["close"]) == 50.0 and row["volume"] == 0.0
    assert idt.upsert_minute([], s, "60m") == []
    assert idt.em_circuit_note(470.0, 310.0) == "興櫃觸發熔斷冷卻，暫停交易至收盤"
    assert idt.em_circuit_note(400.0, 310.0) == ""
    em = _env_snap(env, round(float(env.t1["close"]) * 1.02, 2), h=11, m=0, market=idt.MKT_EM)
    p, cap, meta = _render(env, em, "m")
    assert p and "興櫃無官方開盤價" in meta["report"] and "實體／影線不判" in meta["report"]


# (n) 報價延遲 >5 分警示；處置 5 分盤 8 分、20 分盤 25 分；興櫃豁免
def test_n_quote_delay_thresholds():
    now = 11 * 60
    assert idt.quote_delay_note(now, now - 5, idt.MKT_TW) == ""
    assert idt.quote_delay_note(now, now - 6, idt.MKT_TW) == "⚠️ 即時報價延遲（最後更新 10:54）"
    assert idt.quote_delay_note(now, now - 8, idt.MKT_TW, 5) == ""
    assert idt.quote_delay_note(now, now - 9, idt.MKT_TW, 5).startswith("⚠️ 即時報價延遲")
    assert idt.quote_delay_note(now, now - 25, idt.MKT_TW, 20) == ""
    assert idt.quote_delay_note(now, now - 26, idt.MKT_TW, 20).startswith("⚠️ 即時報價延遲")
    assert idt.quote_delay_note(now, now - 90, idt.MKT_EM) == ""


# (o) 復牌斷層停用舊防守、日K<20 根降級、`6696 仁新*` 檔名淨化 & 即時 API 逾時降級回官方
def test_o_resume_gap_short_history_safe_name_fallback(env, monkeypatch, tmp_path):
    assert "疑似減資／面額變更復牌" in idt.resume_gap_note(60.0, 30.0)
    assert "暫停套用前日防守線" in idt.resume_gap_note(60.0, 30.0)
    assert idt.resume_gap_note(105.0, 100.0) == "" and idt.resume_gap_note(60.0, 30.0, ex_dividend=True) == ""
    t1c = float(env.t1["close"])
    gap = _env_snap(env, round(t1c * 1.7, 2), ref=round(t1c * 1.7, 2))
    _, cap, meta = _render(env, gap, "o1")
    assert "今日疑似減資／面額變更復牌" in cap and meta["marks"] == {}
    assert idt.safe_filename("6696 仁新*") == "6696_仁新"
    assert idt.cache_key("6696*", "A", "60m", 3)[0] == "6696"
    assert "盤中快照・未收盤時間戳" in cap.splitlines()[0]
    assert "仁新*" in cap  # 標題保留原名
    monkeypatch.setattr(idt, "official_latest_ymd", lambda *a, **k: "20261210")
    note = idt.fallback_notice("x.db", "6696")
    pc, capc, metac = env.sfc.render_scenario_forecast("6696", "x.db", str(env.tmp / "o3.png"), notice=note)
    assert pc and capc.splitlines()[0].startswith("16:30 官方收盤")
    assert f"⚠️ {note}" in capc
    assert "【盤中即時盯盤" not in capc
    assert any(note in t for t in env.grab["all"])
    short = _make_env(monkeypatch, tmp_path, _synthetic_rows(n=15))
    path, cap2, meta2 = _render(short, _env_snap(short, 101.0), "o2")
    assert path is None and meta2["mode"] == "INTRADAY_LITE"
    assert "日K不足 20 根" in cap2 and "今高" in cap2 and "累計量" in cap2
    monkeypatch.setattr(idt, "official_latest_ymd", lambda *a, **k: "20261210")
    assert idt.fallback_notice("x.db", "6696") == "即時報價暫時無法取得，以下為 12/10 官方收盤基準"
    mode, snap = idt.build_snapshot("6696", "x.db", now=_now(10, 0), fetch_quote=lambda: None,
                                    fetch_minutes=lambda iv: [], index_traded=True)
    assert mode.mode == idt.MODE_LIVE and snap is None


# (p) 五位數股價（5274）盤中右軸短標零切邊 & 盤中動態位階自檢 BAD 0
def test_p_five_digit_right_axis_and_self_check(monkeypatch, tmp_path):
    big = _make_env(monkeypatch, tmp_path, _synthetic_rows(scale=100.0))
    t1c = float(big.t1["close"])
    up, _ = idt.limit_prices(t1c)
    s = _env_snap(big, up, hi=up, lo=round(t1c * 1.01), cum=420.0)
    p, cap, meta = _render(big, s, "p")
    assert p and meta["self_check_bad"] == []
    bad, labels, ys = big.grab["layout"]
    assert bad == []
    assert any(t.startswith("盤中現價 ") for t in labels)
    assert ys == sorted(ys, reverse=True) or len(set(ys)) == len(ys)
    for v in meta["up_watch"]:
        assert v[0] > s.price
    for v in meta["down_watch"]:
        assert v[0] < s.price
    for snap, lv in ((_snap(112.0), _bull_lv()), (_snap(93.0), _bull_lv()), (_snap(89.0), _bull_lv()),
                     (_snap(183.0, ref=167.5), _bear_lv()), (_snap(150.0, ref=167.5), _bear_lv())):
        assert idt.self_check(snap, idt.four_quadrant(snap, lv)) == []


# (q) 出關第1日盤中：T-1 結構／量比基準用 T-1 當天處置狀態；今日出關標只在盤中層
def test_q_t1_disposition_split_from_today(env, monkeypatch):
    import disposition_status as ds
    import elliott_wave_engine as ewe
    from disposition_status import DispositionInfo

    t1d = env.t1["date"]
    start = env.rows[-5]["date"]
    period = f"{start[4:6]}/{start[6:]}~{t1d[4:6]}/{t1d[6:]}"
    on_t1 = DispositionInfo(is_disposition=True, match_interval_min=5, period_str=period,
                            start_ymd=start, end_ymd=t1d, checked=True)
    today = DispositionInfo(is_disposition=False, match_interval_min=5, period_str=period,
                            start_ymd=start, end_ymd=t1d, checked=True, post_disposition_days=1)
    monkeypatch.setattr(ds, "disposition_for", lambda sid, path, as_of="": on_t1 if as_of == t1d else today)
    seen = []
    orig = ewe.analyze_wave_structure

    def spy(*a, **k):
        seen.append(k.get("disposition"))
        return orig(*a, **k)

    monkeypatch.setattr(ewe, "analyze_wave_structure", spy)
    p, cap, meta = _render(env, _env_snap(env, float(env.t1["close"]) * 0.99), "q")
    assert p and meta["self_check_bad"] == []
    assert seen and seen[0] is on_t1
    texts = env.grab["all"]
    assert any("[出關第1日・換手震盪期]" in t for t in texts)
    assert not any("[5分盤處置" in t for t in texts)
    summary = next(t for t in texts if t.startswith("主力判讀"))
    assert f"前日（{t1d[4:6]}/{t1d[6:]}）收盤" in summary
    assert "出關" not in summary
    assert "處置狀態：出關第1日・換手震盪期" in cap
    assert "處置狀態：5分盤處置" not in cap
    assert env.grab["layout"][0] == []


def _bot_and_msg():
    import os
    import tempfile
    from unittest.mock import AsyncMock, MagicMock

    from bot_servers import WayneTelegramBot

    bot = WayneTelegramBot.__new__(WayneTelegramBot)
    bot.db_path = ":memory:"
    bot.charts_dir = tempfile.mkdtemp()
    msg = MagicMock()
    msg.reply_text = AsyncMock()
    bot._uid_from_message = MagicMock(return_value="1")
    bot._hub_keyboard = MagicMock(return_value=None)
    bot._hit_is_emerging = MagicMock(return_value=False)
    bot._start_plain_wait = AsyncMock(return_value=(None, None, None))
    bot._stop_plain_wait = AsyncMock()
    bot._scratch_chart_path = MagicMock(return_value=os.path.join(bot.charts_dir, "x.png"))
    bot._png_looks_ok = MagicMock(return_value=False)
    bot._prefetch_mis_quote = MagicMock(return_value=None)
    return bot, msg


@pytest.mark.parametrize("live_snap", [True, False])
def test_bot_scenario_forecast_passes_single_snapshot_or_notice(live_snap, monkeypatch):
    import asyncio
    from concurrent.futures import Future
    from unittest.mock import patch

    import scenario_forecast_chart as sfc

    bot, msg = _bot_and_msg()
    snap = _snap(101.0) if live_snap else None
    monkeypatch.setattr(idt, "build_snapshot", lambda *a, **k: (_mode(10, 0), snap))
    monkeypatch.setattr(idt, "fallback_notice", lambda *a, **k: "即時報價暫時無法取得，以下為 12/10 官方收盤基準")
    seen = {}

    def fake_render(code, db, out, **kw):
        seen.update(kw)
        return None, "情境預估暫略。不是買訊。", {}

    monkeypatch.setattr(sfc, "render_scenario_forecast", fake_render)
    memo_calls = []
    monkeypatch.setattr(sfc, "try_scenario_forecast_memo", lambda *a, **k: memo_calls.append(1))

    def run_now(fn):
        f = Future()
        f.set_result(fn())
        return f

    async def _run():
        with patch("bot_servers.lookup_stocks", return_value=[{"stock_id": "2408"}]):
            with patch("wayne_navigator.submit_mpl_paint", side_effect=run_now):
                await bot._send_scenario_forecast(msg, "2408", "1")

    asyncio.run(_run())
    assert memo_calls == []
    if live_snap:
        assert seen["snapshot"] is snap and seen["notice"] == "" and seen["card"] is None
    else:
        assert seen["snapshot"] is None and seen["notice"].startswith("即時報價暫時無法取得")
