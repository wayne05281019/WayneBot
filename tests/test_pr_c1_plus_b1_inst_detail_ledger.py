# -*- coding: utf-8 -*-
"""PR C1-PLUS-B1：daily_inst_detail／chip_context inst_10d／sector_flow_daily 雙欄。tmp_path＋mock，零外網、零寫本機 DB。"""
from __future__ import annotations

import hashlib
import inspect
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import chip_context as cc
import chips
import db_migrations
import sector_flow_ledger as sfl
from db_migrations import LATEST_VERSION, run_migrations
from test_chips_t86 import _T86_FIELDS

SCHEMA = """
CREATE TABLE stock_fine_industry (
    stock_id TEXT PRIMARY KEY, chain TEXT NOT NULL, tags_json TEXT, cat_id TEXT,
    source TEXT, fetched_at TEXT
);
CREATE TABLE stock_universe (stock_id TEXT, stock_name TEXT, market_type TEXT, asset_type TEXT, industry TEXT);
CREATE TABLE daily_quotes (
    date TEXT, stock_id TEXT, stock_name TEXT, market TEXT,
    open REAL, high REAL, low REAL, close REAL, volume INTEGER, turnover_k REAL,
    pct_change REAL, avg_price REAL, foreign_net INTEGER, trust_net INTEGER, dealer_net INTEGER,
    source TEXT, fetched_at TEXT
);
CREATE TABLE index_daily (
    date TEXT, symbol TEXT, open REAL, high REAL, low REAL, close REAL,
    volume REAL, pct_change REAL, PRIMARY KEY(date, symbol)
);
"""


def _days(n: int, end: str = "20261224") -> list:
    d = datetime.strptime(end, "%Y%m%d")
    out = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return list(reversed(out))


def _tmp_db(tmp_path, script: str) -> str:
    folder = Path(tmp_path)
    folder.mkdir(parents=True, exist_ok=True)
    path = str(folder / "v6b1.db")
    conn = sqlite3.connect(path)
    conn.executescript(script)
    conn.commit()
    conn.close()
    return path


def _q(date, sid, name, close, vol, pct, turnover_k, opn=None):
    o = close if opn is None else opn
    return (
        f"INSERT INTO daily_quotes VALUES ('{date}','{sid}','{name}','TW',"
        f"{o},{close+1},{close-1},{close},{vol},{turnover_k},{pct},{close},0,0,0,'','');"
    )

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
NEW_TABLES = (
    "daily_inst_detail",
    "tdcc_holder_weekly",
    "etf_holdings_snapshot",
    "fugle_dividends",
)
DETAIL_KEYS = (
    "date",
    "close",
    "pct_change",
    "foreign_net",
    "trust_net",
    "dealer_net",
    "foreign_buy",
    "foreign_sell",
    "trust_buy",
    "trust_sell",
    "dealer_buy",
    "dealer_sell",
)
BANNED = (
    r'if symbol ==',
    r'if sid ==',
    'mode="floor"',
    "一線",
    "二線",
    "均價 ×",
    "均價×",
    "外資成本",
    "投信成本",
    "融資成本",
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


def _quotes_schema() -> str:
    return """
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
        CREATE TABLE stock_universe(
            stock_id TEXT PRIMARY KEY, stock_name TEXT, asset_type TEXT
        );
    """


def test_m017_idempotent_four_tables_and_no_daily_quotes(tmp_path):
    db = str(tmp_path / "m017.db")
    sqlite3.connect(db).close()
    first = run_migrations(db)
    assert LATEST_VERSION >= 17
    assert 17 in first["applied"] or first["version"] == 17
    assert first["version"] >= 17
    second = run_migrations(db)
    assert second["applied"] == []
    assert second["version"] >= 17
    conn = sqlite3.connect(db)
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    cols = {r[1] for r in conn.execute("PRAGMA table_info(sector_flow_daily)")}
    detail_cols = {r[1] for r in conn.execute("PRAGMA table_info(daily_inst_detail)")}
    conn.close()
    assert "daily_quotes" not in names
    for table in NEW_TABLES:
        assert table in names
    assert {"vanguard_symbol", "chain_rotation_zh"} <= cols
    assert {"foreign_buy", "foreign_sell", "trust_buy", "dealer_net", "source"} <= detail_cols


def test_parse_twse_t86_buy_sell_lots_and_upsert(tmp_path):
    payload = {
        "fields": _T86_FIELDS,
        "data": [
            [
                "6526",
                "達發",
                "239,282",
                "149,032",
                "90,250",
                "0",
                "0",
                "0",
                "0",
                "0",
                "0",
                "-65",
                "2,210",
                "0",
                "2,210",
                "3,497",
                "5,772",
                "-2,275",
                "90,185",
            ]
        ],
    }
    got = chips.parse_twse_t86(payload)["6526"]
    assert got["foreign_net"] == 90
    assert got["trust_net"] == 0
    assert got["dealer_net"] == 0
    assert got["three_net"] == 90
    assert got["foreign_buy"] == 239
    assert got["foreign_sell"] == 149
    assert got["trust_buy"] == 0
    assert got["trust_sell"] == 0
    assert got["dealer_buy"] == 6
    assert got["dealer_sell"] == 6
    assert got["source"] == "twse_t86"

    db = str(tmp_path / "chips.db")
    conn = sqlite3.connect(db)
    conn.execute(
        """
        CREATE TABLE daily_quotes(
            date TEXT, stock_id TEXT,
            foreign_net INTEGER, trust_net INTEGER, dealer_net INTEGER
        )
        """
    )
    conn.execute("INSERT INTO daily_quotes VALUES ('20260917','6526',0,0,0)")
    conn.commit()
    conn.close()
    run_migrations(db)
    n = chips.apply_chips_to_quotes(db, "20260917", {"6526": got})
    assert n == 1
    conn = sqlite3.connect(db)
    q = conn.execute(
        "SELECT foreign_net, trust_net, dealer_net FROM daily_quotes WHERE stock_id='6526'"
    ).fetchone()
    d = conn.execute(
        "SELECT foreign_buy, foreign_sell, foreign_net, trust_buy, dealer_buy, dealer_sell, source "
        "FROM daily_inst_detail WHERE stock_id='6526' AND date='20260917'"
    ).fetchone()
    conn.close()
    assert q == (90, 0, 0)
    assert d[0] == 239 and d[1] == 149 and d[2] == 90
    assert d[3] == 0 and d[4] == 6 and d[5] == 6
    assert d[6] == "twse_t86"


def test_apply_chips_skips_missing_inst_detail_table(tmp_path):
    db = str(tmp_path / "legacy.db")
    conn = sqlite3.connect(db)
    conn.execute(
        """
        CREATE TABLE daily_quotes(
            date TEXT, stock_id TEXT,
            foreign_net INTEGER, trust_net INTEGER, dealer_net INTEGER
        )
        """
    )
    conn.execute("INSERT INTO daily_quotes VALUES ('20261103','2330',0,0,0)")
    conn.commit()
    conn.close()
    n = chips.apply_chips_to_quotes(
        db,
        "20261103",
        {"2330": {"foreign_net": 12, "trust_net": 3, "dealer_net": -1, "foreign_buy": 20, "foreign_sell": 8}},
    )
    assert n == 1
    conn = sqlite3.connect(db)
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    row = conn.execute(
        "SELECT foreign_net, trust_net, dealer_net FROM daily_quotes WHERE stock_id='2330'"
    ).fetchone()
    conn.close()
    assert "daily_inst_detail" not in names
    assert row == (12, 3, -1)


def test_tpex_without_buy_sell_columns_stays_none():
    row = [""] * 24
    row[0] = "6223"
    row[1] = "旺矽"
    row[4] = 2000
    row[13] = 1000
    row[22] = -400
    row[23] = 2600
    got = chips.parse_tpex_t86(
        {"tables": [{"fields": ["代號"] * 24, "data": [row]}]}
    )["6223"]
    assert got["foreign_net"] == 2
    assert got["trust_net"] == 1
    assert got["dealer_net"] == 0
    assert got["foreign_buy"] is None
    assert got["foreign_sell"] is None
    assert got["trust_buy"] is None
    assert got["trust_sell"] is None
    assert got["dealer_buy"] is None
    assert got["dealer_sell"] is None
    assert got["foreign_buy"] != abs(got["foreign_net"])


def test_tpex_with_buy_sell_parses_lots():
    fields = (
        ["代號", "名稱"]
        + ["買進股數", "賣出股數", "買賣超股數"] * 7
        + ["三大法人買賣超股數合計"]
    )
    row = [""] * 24
    row[0] = "2724"
    row[1] = "藝舍-KY"
    row[2], row[3], row[4] = "2000", "1000", "1000"
    row[11], row[12], row[13] = "0", "0", "0"
    row[20], row[21], row[22] = "382", "0", "382"
    row[23] = "1382"
    got = chips.parse_tpex_t86({"tables": [{"fields": fields, "data": [row]}]})["2724"]
    assert got["foreign_buy"] == 2
    assert got["foreign_sell"] == 1
    assert got["foreign_net"] == 1
    assert got["dealer_buy"] == 0
    assert got["dealer_sell"] == 0
    assert got["source"] == "tpex_t86"


def _seed_chip_quotes(db: str, sid: str = "3704") -> list[str]:
    days = _weekdays(12)
    conn = sqlite3.connect(db)
    conn.executescript(_quotes_schema())
    conn.execute("INSERT INTO stock_universe VALUES (?,?,?)", (sid, "合勤投控", "STOCK"))
    for i, day in enumerate(days):
        foreign = 10 if i >= 9 else (0 if i == 8 else -4)
        trust = 5 if i >= 10 else -2
        dealer = -3 if i >= 7 else 1
        conn.execute(
            """INSERT INTO daily_quotes VALUES
               (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                day, sid, "合勤投控", "TW",
                10, 11, 9, 10 + i * 0.1, 1000 + i,
                0.2, foreign, trust, dealer,
            ),
        )
        conn.execute("INSERT INTO index_daily VALUES (?,?,?,?)", (day, "TWII", 100, 0.1))
    conn.commit()
    conn.close()
    return days


def test_chip_context_inst_10d_and_streaks(tmp_path):
    db = str(tmp_path / "ctx.db")
    days = _seed_chip_quotes(db)
    run_migrations(db)
    conn = sqlite3.connect(db)
    last = days[-1]
    conn.execute(
        """INSERT INTO daily_inst_detail(
            date, stock_id, foreign_buy, foreign_sell, foreign_net,
            trust_buy, trust_sell, trust_net, dealer_buy, dealer_sell, dealer_net, source, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (last, "3704", 20, 10, 10, 8, 3, 5, None, None, -3, "twse_t86", "t"),
    )
    conn.commit()
    conn.close()
    before = _sha256(Path(db))
    ctx = cc.build_chip_context(db, "3704", as_of=last, persist=False)
    after = _sha256(Path(db))
    assert before == after
    series = ctx["inst_10d"]
    assert isinstance(series, list)
    assert 1 <= len(series) <= 10
    assert [row["date"] for row in series] == sorted(row["date"] for row in series)
    assert series[0]["date"] < series[-1]["date"]
    assert series[-1]["date"] == last
    assert list(series[-1]) == list(DETAIL_KEYS)
    assert series[-1]["foreign_buy"] == 20
    assert series[-1]["foreign_sell"] == 10
    assert series[0]["foreign_buy"] is None
    assert series[0]["dealer_sell"] is None
    assert ctx["foreign_streak_days"] == 3
    assert ctx["trust_streak_days"] == 2
    assert ctx["dealer_streak_days"] == -5
    assert ctx["inst_as_of"] == last
    assert ctx["margin_stale"] is False


def test_chip_context_missing_detail_table_degrades(tmp_path):
    db = str(tmp_path / "no_detail.db")
    days = _seed_chip_quotes(db)
    ctx = cc.build_chip_context(db, "3704", as_of=days[-1], persist=False)
    assert ctx["inst_10d"]
    for row in ctx["inst_10d"]:
        assert row["foreign_buy"] is None
        assert row["foreign_sell"] is None
        assert row["trust_buy"] is None
        assert row["dealer_buy"] is None
        assert row["foreign_net"] is not None


def test_chip_context_persist_rejected_and_query_only(tmp_path):
    db = str(tmp_path / "ro.db")
    _seed_chip_quotes(db)
    with pytest.raises(ValueError):
        cc.build_chip_context(db, "3704", persist=True)
    src = inspect.getsource(cc._connect_ro)
    assert "query_only" in src and "ON" in src
    conn = cc._connect_ro(db)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("CREATE TABLE blocked(x INTEGER)")
    finally:
        conn.close()


def test_sector_flow_persist_keeps_vanguard_and_rotation(tmp_path):
    days = _days(30)
    bits = [SCHEMA]
    sids = [
        ("A1", "甲", "測鏈R"), ("A2", "乙", "測鏈R"), ("A3", "丙", "測鏈R"), ("A4", "丁", "測鏈R"),
        ("B1", "戊", "測鏈S"), ("B2", "己", "測鏈S"), ("B3", "庚", "測鏈S"), ("B4", "辛", "測鏈S"),
    ]
    for sid, name, chain in sids:
        bits.append(f"INSERT INTO stock_fine_industry VALUES ('{sid}','{chain}','[]','','t','t');")
        bits.append(f"INSERT INTO stock_universe VALUES ('{sid}','{name}','TWSE','STOCK','x');")
    for i, day in enumerate(days):
        bits.append(f"INSERT INTO index_daily VALUES ('{day}','TWII',100,101,99,100,0,0.2);")
        for sid, name, chain in sids:
            if chain != "測鏈R":
                bits.append(_q(day, sid, name, 100.0, 1000, -0.4, 4000, opn=101.0))
                continue
            if sid == "A1":
                px = 100.0 if i < len(days) - 2 else (80.0 if i == len(days) - 2 else 70.0)
                pct = 0.2 if i < len(days) - 2 else -8.0
                bits.append(_q(day, sid, name, px, 5000, pct, 9000, opn=px + 1))
            elif sid in ("A2", "A3"):
                px = 80.0 + i * 1.2
                pct = 9.6 if i >= len(days) - 3 else 1.2
                tk = 5000 if sid == "A2" else 4500
                bits.append(_q(day, sid, name, px, 3000, pct, tk, opn=px * 0.96))
            else:
                bits.append(_q(day, sid, name, 100.0, 800, 0.1, 400, opn=100.0))
    path = _tmp_db(tmp_path / "rot", "\n".join(bits))
    as_of = days[-1]
    out = sfl.persist_sector_flow_daily(path, as_of)
    assert out["ok"]
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    table_rows = sfl._rows_from_table(conn, as_of)
    conn.close()
    a = next(r for r in table_rows if r["chain"] == "測鏈R")
    assert a["chain_rotation_zh"] == "鏈內換手"
    assert a["vanguard_symbol"] in {"A2", "A3"}
    heat = sfl.build_sector_heatmap_payload(path, as_of=as_of, persist=False)
    blob = str(heat)
    assert "鏈內換手" in blob
    ctx = sfl.get_stock_industry_context(path, "A2", as_of=as_of, persist=False)
    assert ctx["chain_rotation_zh"] == "鏈內換手"
    assert ctx["vanguard_symbol"] in {"A2", "A3"}


def test_rows_from_table_old_schema_missing_cols(tmp_path):
    db = str(tmp_path / "old.db")
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE sector_flow_daily (
            trade_date TEXT NOT NULL,
            chain TEXT NOT NULL,
            stock_count INTEGER NOT NULL DEFAULT 0,
            turnover_twd REAL,
            turnover_share REAL,
            share_ratio_5d REAL,
            adv_ratio REAL,
            excess_ret REAL,
            limit_up_count INTEGER NOT NULL DEFAULT 0,
            flow_state TEXT NOT NULL DEFAULT 'neutral',
            streak_days INTEGER NOT NULL DEFAULT 0,
            heat_slope_3d REAL,
            counter_trend_ignite INTEGER NOT NULL DEFAULT 0,
            leader_symbol TEXT,
            leader_broken INTEGER NOT NULL DEFAULT 0,
            wash_dish_warning INTEGER NOT NULL DEFAULT 0,
            us_anchor_group TEXT,
            us_anchor_ret_3d REAL,
            updated_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (trade_date, chain)
        )
        """
    )
    conn.execute(
        "INSERT INTO sector_flow_daily(trade_date, chain, stock_count, flow_state, updated_at) "
        "VALUES (?,?,?,?,?)",
        ("20261224", "測鏈", 4, "neutral", "t"),
    )
    conn.commit()
    rows = sfl._rows_from_table(conn, "20261224")
    conn.close()
    assert len(rows) == 1
    assert rows[0]["chain"] == "測鏈"
    assert rows[0]["vanguard_symbol"] is None
    assert rows[0]["chain_rotation_zh"] is None


def test_anti_patch_new_lines_and_no_fake_net_reverse():
    files = [
        ROOT / "db_migrations.py",
        ROOT / "chips.py",
        ROOT / "chip_context.py",
        ROOT / "sector_flow_ledger.py",
    ]
    blob = "\n".join(p.read_text(encoding="utf-8") for p in files)
    for bad in ("一線", "二線", "均價 ×", "均價×", "外資成本", "投信成本", "融資成本"):
        assert bad not in blob
    chips_fn = inspect.getsource(chips.parse_twse_t86) + inspect.getsource(chips.parse_tpex_t86)
    assert "foreign_buy = abs(" not in chips_fn
    assert "foreign_sell = abs(" not in chips_fn
    assert "- foreign_net" not in chips_fn
    ctx_fn = inspect.getsource(cc._build_inst_10d) + inspect.getsource(cc.build_chip_context)
    assert "if symbol ==" not in ctx_fn
    assert "if sid ==" not in ctx_fn
    assert "mode=\"floor\"" not in blob
    assert "CREATE TABLE" not in inspect.getsource(cc.build_chip_context)
    mig = inspect.getsource(db_migrations._m017_inst_detail_and_ledger_cols)
    assert "CREATE TABLE" in mig and "daily_quotes" not in mig.replace("不建 daily_quotes", "")


@pytest.mark.production_db
def test_prod_db_sha_untouched_by_this_module():
    if not PROD_DB.exists():
        pytest.skip("無正式庫")
    before = _sha256(PROD_DB)
    ctx = cc.build_chip_context(str(PROD_DB), "2330", persist=False)
    assert ctx is None or "inst_10d" in ctx
    uri = PROD_DB.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.row_factory = sqlite3.Row
        rows = sfl._rows_from_table(conn, "20261224")
        assert isinstance(rows, list)
    finally:
        conn.close()
    assert _sha256(PROD_DB) == before
