# -*- coding: utf-8 -*-
"""PR C1：讀路徑零寫庫／零 HTTP；chip_context 與 event_badges 唯讀契約。"""
from __future__ import annotations

import hashlib
import inspect
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import chip_context as cc
import company_events as ce
import official_snapshots as osnap
import terminal_v2_api as tv2

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
PROD_FILES = (
    ROOT / "official_snapshots.py",
    ROOT / "company_events.py",
    ROOT / "chip_context.py",
    ROOT / "terminal_v2_api.py",
)
BANNED = (
    r'if symbol ==',
    r'if sid ==',
    r'mode="floor"',
    "invalidation_separated_by_tick",
    "一線",
    "二線",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _weekdays(n: int, end: str = "20261224") -> list[str]:
    d = datetime.strptime(end, "%Y%m%d")
    out: list[str] = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return list(reversed(out))


def _block_http(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("讀路徑不准 HTTP")

    monkeypatch.setattr("urllib.request.urlopen", boom)
    monkeypatch.setattr(osnap, "urlopen", boom)
    monkeypatch.setattr(ce, "_http_json", boom)
    monkeypatch.setattr(osnap, "refresh_one_etf_nav", boom)


def _seed_chip_db(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE daily_quotes(
            date TEXT, stock_id TEXT, stock_name TEXT, market TEXT,
            open REAL, high REAL, low REAL, close REAL, volume INTEGER,
            pct_change REAL, foreign_net INTEGER, trust_net INTEGER, dealer_net INTEGER,
            PRIMARY KEY(date, stock_id)
        );
        CREATE TABLE index_daily(
            date TEXT, symbol TEXT, close REAL, pct_change REAL,
            PRIMARY KEY(date, symbol)
        );
        CREATE TABLE daily_margin(
            stock_id TEXT, date TEXT, margin_bal INTEGER, margin_util REAL,
            PRIMARY KEY(stock_id, date)
        );
        CREATE TABLE daytrade_status(
            stock_id TEXT, date TEXT, suspended INTEGER, source TEXT, updated_at TEXT,
            PRIMARY KEY(stock_id, date)
        );
        CREATE TABLE stock_universe(
            stock_id TEXT PRIMARY KEY, stock_name TEXT, asset_type TEXT
        );
        CREATE TABLE etf_nav_snapshot(
            stock_id TEXT, date TEXT, nav REAL, source TEXT, updated_at TEXT,
            PRIMARY KEY(stock_id, date)
        );
        CREATE TABLE company_events(
            stock_id TEXT, event_date TEXT, kind TEXT, title TEXT, source TEXT,
            PRIMARY KEY(stock_id, event_date, kind, source)
        );
        CREATE TABLE ex_rights(
            stock_id TEXT, ex_date TEXT, kind TEXT,
            PRIMARY KEY(stock_id, ex_date)
        );
        CREATE TABLE etf_div_event(
            stock_id TEXT, ex_date TEXT, amount REAL,
            PRIMARY KEY(stock_id, ex_date)
        );
        CREATE TABLE tw_holidays(ymd TEXT PRIMARY KEY, kind TEXT, name_zh TEXT, source TEXT);
        """
    )
    days = _weekdays(25, "20261224")
    conn.execute(
        "INSERT INTO stock_universe VALUES ('3704','合勤投控','STOCK')"
    )
    conn.execute(
        "INSERT INTO stock_universe VALUES ('0050','元大台灣50','ETF_PASSIVE')"
    )
    conn.execute(
        "INSERT INTO stock_universe VALUES ('2383','台光電','STOCK')"
    )
    for i, day in enumerate(days):
        close = 80 + i * 0.4
        o = close - 0.3 if i % 2 == 0 else close + 0.3
        vol = 1000 + i * 10
        if day == "20261224":
            vol = 20000
        fn = 100 if i >= len(days) - 5 else -40
        tn = 10 if i >= len(days) - 2 else -5
        dn = 3
        conn.execute(
            """INSERT INTO daily_quotes VALUES
               (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                day, "3704", "合勤投控", "TW",
                o, close + 1, close - 1, close, vol,
                0.5 if i % 2 == 0 else -0.4, fn, tn, dn,
            ),
        )
        twii_pct = -1.5 if i >= len(days) - 4 and i % 2 == 1 else 0.2
        conn.execute(
            "INSERT INTO index_daily VALUES (?,?,?,?)",
            (day, "TWII", 28000 + i, twii_pct),
        )
        conn.execute(
            "INSERT INTO daily_margin VALUES (?,?,?,?)",
            ("3704", day, 5000 + i * 10, 12.5),
        )
    # 高單價
    for i, day in enumerate(days):
        conn.execute(
            """INSERT INTO daily_quotes VALUES
               (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                day, "2383", "台光電", "TW",
                5200, 5300, 4100, 5295, 3000,
                0.1, 50, 10, 0,
            ),
        )
    conn.execute(
        "INSERT INTO daytrade_status VALUES ('3704','20261224',1,'twse','t')"
    )
    conn.execute(
        "INSERT INTO etf_nav_snapshot VALUES ('0050','20261223',100.0,'mis','t')"
    )
    conn.execute(
        """INSERT INTO daily_quotes VALUES
           ('20261223','0050','元大台灣50','TW',100,102,99,101,80000,0.2,0,0,0)"""
    )
    conn.execute(
        """INSERT INTO daily_quotes VALUES
           ('20261224','0050','元大台灣50','TW',101,111,101,110,90000,8.9,0,0,0)"""
    )
    conn.execute(
        "INSERT INTO company_events VALUES ('3704','20261230','法說','法人說明會','t')"
    )
    conn.execute(
        "INSERT INTO company_events VALUES ('3704','20270106','常會','股東常會','t')"
    )
    conn.execute("INSERT INTO ex_rights VALUES ('3704','20261228','息')")
    conn.execute(
        "INSERT INTO tw_holidays VALUES ('20261225','full_close','行憲紀念日','seed')"
    )
    conn.commit()
    conn.close()


def test_latest_etf_nav_and_events_read_path_no_write_no_http(tmp_path, monkeypatch):
    _block_http(monkeypatch)
    missing = str(tmp_path / "no.db")
    assert osnap.latest_etf_nav("0050", missing) is None
    assert osnap.etf_price_nav("0050", missing) is None
    assert ce.list_upcoming_events_ro("2330", missing) == []
    assert ce.load_events_ro(missing) == []
    assert ce.nearest_company_event("2330", db_path=missing) is None

    db = str(tmp_path / "ro.db")
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE etf_nav_snapshot(stock_id, date, nav, source)")
    conn.execute("INSERT INTO etf_nav_snapshot VALUES ('0050','20261223',109.4,'mis')")
    conn.execute(
        "CREATE TABLE company_events(stock_id, event_date, kind, title, source)"
    )
    conn.execute(
        "INSERT INTO company_events VALUES ('1101','20261230','法說','法人說明會','t')"
    )
    conn.commit()
    conn.close()
    before = _sha256(Path(db))
    nav = osnap.latest_etf_nav("0050", db, as_of="20261224")
    assert nav["date"] == "20261223" and nav["nav"] == pytest.approx(109.4)
    assert osnap.etf_price_nav("0050", db, as_of="20261224")["nav"] == pytest.approx(109.4)
    rows = ce.list_upcoming_events_ro("1101", db, as_of="20261224", horizon_days=14)
    assert rows and rows[0]["kind"] == "法說"
    after = _sha256(Path(db))
    assert before == after


def test_etf_price_nav_default_skips_refresh(tmp_path, monkeypatch):
    db = str(tmp_path / "empty_nav.db")
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE etf_nav_snapshot(stock_id, date, nav, source)")
    conn.commit()
    conn.close()
    called = {"n": 0}

    def boom(*_a, **_k):
        called["n"] += 1
        raise AssertionError("讀路徑不准 refresh")

    monkeypatch.setattr(osnap, "refresh_one_etf_nav", boom)
    assert osnap.etf_price_nav("0050", db) is None
    assert called["n"] == 0
    src = inspect.getsource(osnap.etf_price_nav)
    assert "allow_refresh: bool = False" in src


def test_chip_context_institution_margin_daytrade_levels(tmp_path, monkeypatch):
    _block_http(monkeypatch)
    db = str(tmp_path / "chip.db")
    _seed_chip_db(db)
    before = _sha256(Path(db))
    ctx = cc.build_chip_context(db, "3704", as_of="20261224", persist=False)
    assert ctx["daytrade_ratio_5d"] is None
    assert ctx["daytrade_suspended"] is True
    assert ctx["foreign_1d"] == 100
    assert ctx["foreign_5d"] == 500
    assert ctx["foreign_10d"] is not None
    assert ctx["inst_total_5d"] == ctx["foreign_5d"] + ctx["trust_5d"] + ctx["dealer_5d"]
    assert ctx["foreign_streak_days"] == 5
    assert ctx["trust_streak_days"] == 2
    assert ctx["margin_bal"] == 5000 + 24 * 10
    assert ctx["margin_util"] == pytest.approx(12.5)
    assert ctx["margin_delta_5d"] is not None
    assert ctx["is_high_price"] is False
    assert ctx["gain_from_500d_low_pct"] is not None
    assert ctx["gain_60d_pct"] is not None
    assert ctx["is_low_base"] is True
    assert ctx["red_black_vol_ratio_10d"] is not None
    assert ctx["major_holder_distribution_warn"] is True
    hi = cc.build_chip_context(db, "2383", as_of="20261224", persist=False)
    assert hi["is_high_price"] is True
    after = _sha256(Path(db))
    assert before == after


def test_etf_premium_same_nav_date_close(tmp_path, monkeypatch):
    _block_http(monkeypatch)
    db = str(tmp_path / "chip.db")
    _seed_chip_db(db)
    ctx = cc.build_chip_context(db, "0050", as_of="20261224", persist=False)
    assert ctx["etf_nav_date"] == "20261223"
    assert ctx["etf_premium_discount_pct"] == pytest.approx(1.0)
    assert ctx["etf_premium_alert"] == "偏高"
    # 不准誤用 20261224 close=110 → 溢價 10%
    assert ctx["etf_premium_discount_pct"] != pytest.approx(10.0)
    stock = cc.build_chip_context(db, "3704", as_of="20261224", persist=False)
    assert stock["etf_premium_discount_pct"] is None
    assert stock["etf_nav_date"] is None


def test_event_badges_ir_exdiv_holiday(tmp_path, monkeypatch):
    _block_http(monkeypatch)
    db = str(tmp_path / "chip.db")
    _seed_chip_db(db)
    badges = cc.build_event_badges(
        db, "3704", as_of="20261223", existing_badges=["處置分盤"], persist=False
    )
    assert badges[0] == "處置分盤"
    assert "[法說 D-7]" in badges
    assert "[除息 D-5]" in badges
    assert "[連假前 2 日]" in badges
    again = cc.build_event_badges(
        db, "3704", as_of="20261223", existing_badges=["處置分盤"], persist=False
    )
    assert again.count("處置分盤") == 1
    later = cc.build_event_badges(db, "3704", as_of="20261224", persist=False)
    assert "[法說 D-6]" in later
    assert "[連假前 1 日]" in later
    assert "[連假前 2 日]" not in later
    eve = cc.build_event_badges(db, "3704", as_of="20261217", persist=False)
    assert all("連假前" not in x for x in eve)


def test_plain_weekend_does_not_light_holiday_badge(tmp_path, monkeypatch):
    _block_http(monkeypatch)
    db = str(tmp_path / "wk.db")
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE tw_holidays(ymd TEXT PRIMARY KEY, kind TEXT, name_zh TEXT, source TEXT)"
    )
    conn.commit()
    conn.close()
    # 不寫入任何國定休市；僅週末兩日不構成連假
    fri = cc.build_event_badges(db, "2330", as_of="20261218", persist=False)
    thu = cc.build_event_badges(db, "2330", as_of="20261217", persist=False)
    assert all("連假前" not in x for x in fri + thu)


def test_chart_payload_attaches_chip_and_badges(tmp_path, monkeypatch):
    db = tmp_path / "wayne_market.db"
    _seed_chip_db(str(db))
    tv2.PAYLOAD_CACHE.clear()

    def builder(*_a, **_k):
        return {
            "meta": {
                "as_of_date": "20261224",
                "latest_daily_date": "20261224",
                "is_disposition": True,
                "intraday_availability": {"60m": "ok"},
            },
            "levels": {},
            "bars_daily": [
                {"trade_date": "20261224", "ohlc_raw": {"o": 1, "h": 1, "l": 1, "c": 1},
                 "ohlc_adj": {"o": 1, "h": 1, "l": 1, "c": 1}},
            ],
            "bars_60m": [
                {"trade_date": "20261224", "ohlc_raw": {"o": 1, "h": 1, "l": 1, "c": 1},
                 "ohlc_adj": {"o": 1, "h": 1, "l": 1, "c": 1}},
            ],
            "bars_30m": [],
            "bars_15m": [],
        }

    monkeypatch.setattr(tv2, "_bar_info", lambda *a, **k: None)
    monkeypatch.setattr(tv2, "build_presentation_model", lambda *a, **k: {
        "verdict": {"direction": "bull"},
        "overlays": {},
        "show_order_book": False,
    })
    code, out = tv2.chart_payload_view(
        "3704", "60m", "close", as_of="20261224", db_path=str(db), builder=builder,
        cold_fetch=lambda *_a: False,
    )
    assert code == 200
    assert out["chip_context"]["symbol"] == "3704"
    assert out["chip_context"]["daytrade_ratio_5d"] is None
    assert "處置分盤" in out["event_badges"]
    assert any(x.startswith("[法說") for x in out["event_badges"])
    assert "[連假前 1 日]" in out["event_badges"]
    src = inspect.getsource(tv2.chart_payload_view)
    assert "chip_context" in src and "build_event_badges" in src
    assert "existing_badges=existing_badges" in src
    live_src = inspect.getsource(tv2.handle_request)
    assert live_src.count("/api/v2/live-tick") >= 1
    tv2.PAYLOAD_CACHE.clear()

    def boom(*_a, **_k):
        raise RuntimeError("chip 失敗不得吃掉處置徽章")

    monkeypatch.setattr("chip_context.build_chip_context", boom)
    code2, out2 = tv2.chart_payload_view(
        "3704", "60m", "close", as_of="20261224", db_path=str(db), builder=builder,
        cold_fetch=lambda *_a: False,
    )
    assert code2 == 200
    assert "處置分盤" in out2["event_badges"]


def test_anti_patch_and_dynamic_prod_sha_unchanged():
    blob = "\n".join(p.read_text(encoding="utf-8") for p in PROD_FILES)
    for token in BANNED:
        assert token not in blob, token
    chip_src = Path(ROOT / "chip_context.py").read_text(encoding="utf-8")
    assert "均價 ×" not in blob and "均價×" not in blob
    avg_lines = [ln for ln in chip_src.splitlines() if "均價" in ln]
    assert avg_lines and all("成交量加權均價參考" in ln and "非法人" in ln for ln in avg_lines)
    assert "主力成本" not in chip_src
    assert "daytrade_ratio_5d" in Path(ROOT / "chip_context.py").read_text(encoding="utf-8")
    assert "None" in Path(ROOT / "chip_context.py").read_text(encoding="utf-8")
    if not PROD_DB.is_file():
        pytest.skip("無正式庫")
    before = _sha256(PROD_DB)
    cc.build_chip_context(str(PROD_DB), "2330", as_of="20261224", persist=False)
    cc.build_event_badges(str(PROD_DB), "2330", as_of="20261224", persist=False)
    osnap.latest_etf_nav("0050", str(PROD_DB), as_of="20261224")
    osnap.etf_price_nav("0050", str(PROD_DB), as_of="20261224")
    ce.list_upcoming_events_ro("2330", str(PROD_DB), as_of="20261224")
    after = _sha256(PROD_DB)
    assert before == after


def test_persist_true_rejected(tmp_path):
    db = str(tmp_path / "x.db")
    sqlite3.connect(db).close()
    with pytest.raises(ValueError):
        cc.build_chip_context(db, "2330", persist=True)
    with pytest.raises(ValueError):
        cc.build_event_badges(db, "2330", persist=True)
