# -*- coding: utf-8 -*-
"""PR 6B-1：sector_flow_daily 五態帳本、唯讀 heatmap、單股產業對比。"""
from __future__ import annotations

import hashlib
import inspect
import io
import json
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import db_migrations
import main_runner
import sector_flow_ledger as sfl
import terminal_v2_api as tv2

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
LOCKED_SHA = "b94cd611a976be967a490ab019bb92a268ce922c97443c1c73b3e3e0a8899509"
PROD_FILES = (
    ROOT / "db_migrations.py",
    ROOT / "sector_flow_ledger.py",
    ROOT / "main_runner.py",
    ROOT / "terminal_v2_api.py",
)
NINE_TRACKS = (
    "dongzhu-refresh",
    "twii-forecast",
    "screen-review",
    "snapshot_button_lists",
    "score-live",
    "biaoke-postfuse",
    "undervalue",
    "recovery-funnel",
    "narrative-fresh",
)
CORE19 = (
    "screen-buckets",
    "streak",
    "dongzhu",
    "market-aux",
    "pressure",
    "volzone-ma60",
    "buy-exclude",
    "winrate-vz-filter",
    "lookup-chart",
    "stabilize",
    "biaoke-diverge",
    "fear",
    "foreign-sell-escalate",
    "foreign-sell-extreme",
    "foreign-sell-calm",
    "money-flow",
    "book-hold",
    "book-watch",
    "book-buy",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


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


class _FakeHandler:
    def __init__(self, path, accept=""):
        self.path = path
        self.headers = {"Accept-Encoding": accept}
        self.code = None
        self.sent = {}
        self.wfile = io.BytesIO()

    def send_response(self, code):
        self.code = code

    def send_header(self, key, value):
        self.sent[key] = value

    def end_headers(self):
        pass


def _base_members():
    return [
        ("2383", "台光電", "電子上游-PCB-材料設備"),
        ("2313", "華通", "電子上游-PCB-材料設備"),
        ("2367", "燿華", "電子上游-PCB-材料設備"),
        ("6274", "台燿", "電子上游-PCB-材料設備"),
        ("2395", "研華", "電子下游-工業電腦"),
        ("6166", "凌華", "電子下游-工業電腦"),
        ("6277", "宏正", "電子下游-工業電腦"),
        ("6414", "樺漢", "電子下游-工業電腦"),
        ("3704", "合勤控", "電子中游-網通"),
        ("3596", "智易", "電子中游-網通"),
        ("5388", "中磊", "電子中游-網通"),
        ("7765", "走著瞧", "軟體-系統整合"),
        ("6112", "邁達特", "軟體-系統整合"),
        ("4994", "傳奇", "軟體-系統整合"),
        ("5203", "訊連", "軟體-系統整合"),
        ("3130", "一零四", "軟體-系統整合"),
        ("7717", "萊德光電", "電子上游-LED照明及光元件"),
        ("4956", "光鋐", "電子上游-LED照明及光元件"),
        ("2426", "鼎元", "電子上游-LED照明及光元件"),
        ("2340", "光磊", "電子上游-LED照明及光元件"),
    ]


def _seed_flow_db(tmp_path, *, last_twii=-0.2, last_hot_pct=2.2, last_hot_tk=8000, last_cold_tk=3000):
    days = _days(28)
    members = _base_members()
    bits = [SCHEMA]
    for sid, name, chain in members:
        bits.append(
            f"INSERT INTO stock_fine_industry VALUES ('{sid}','{chain}','[]','','t','t');"
        )
        bits.append(
            f"INSERT INTO stock_universe VALUES ('{sid}','{name}','TWSE','STOCK','電子');"
        )
    pcb = {sid for sid, _, c in members if "PCB" in c}
    ipc = {sid for sid, _, c in members if "工業電腦" in c}
    net = {sid for sid, _, c in members if "網通" in c}
    sw = {sid for sid, _, c in members if "系統整合" in c}
    led = {sid for sid, _, c in members if "LED" in c}
    close = 100.0
    for i, day in enumerate(days):
        last = i == len(days) - 1
        tw = last_twii if last else 0.1
        bits.append(
            f"INSERT INTO index_daily VALUES ('{day}','TWII',100,101,99,100,0,{tw});"
        )
        for sid, name, chain in members:
            if sid in pcb:
                tk = last_hot_tk if last else 2500
                pct = last_hot_pct if last else 0.4
            elif sid in ipc:
                tk = last_cold_tk if last else 2500
                pct = 0.2
            elif sid in net:
                tk = 2000
                pct = 0.1
            elif sid in sw:
                tk = 1800
                pct = 0.15
            else:
                tk = 1600
                pct = 0.05
            vol = 1000 + i
            px = close + (0.2 if sid in pcb else 0)
            bits.append(_q(day, sid, name, px, vol, pct, tk, opn=px - 0.3))
    return _tmp_db(tmp_path, "\n".join(bits)), days[-1]


def test_migration_idempotent_and_60d_backfill(tmp_path):
    path, as_of = _seed_flow_db(tmp_path)
    first = db_migrations.run_migrations(path)
    assert 16 in first["applied"] or first["version"] >= 16
    again = db_migrations.run_migrations(path)
    assert again["applied"] == []
    conn = sqlite3.connect(path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(sector_flow_daily)")}
    conn.close()
    for col in (
        "trade_date", "chain", "stock_count", "turnover_twd", "turnover_share",
        "share_ratio_5d", "adv_ratio", "excess_ret", "limit_up_count", "flow_state",
        "streak_days", "heat_slope_3d", "counter_trend_ignite", "leader_symbol",
        "leader_broken", "wash_dish_warning", "us_anchor_group", "us_anchor_ret_3d",
        "updated_at",
    ):
        assert col in cols
    a = sfl.persist_sector_flow_daily(path, as_of)
    b = sfl.persist_sector_flow_daily(path, as_of)
    assert a["ok"] and b["ok"]
    conn = sqlite3.connect(path)
    n1 = conn.execute("SELECT COUNT(*) FROM sector_flow_daily").fetchone()[0]
    conn.close()
    sfl.persist_sector_flow_daily(path, as_of)
    conn = sqlite3.connect(path)
    n2 = conn.execute("SELECT COUNT(*) FROM sector_flow_daily").fetchone()[0]
    pk = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='sector_flow_daily'"
    ).fetchone()[0]
    conn.close()
    assert n1 == n2 and n1 > 0 and pk == 1


def test_state_machine_ignite_counter_safe_rotate_buildup(tmp_path):
    path, as_of = _seed_flow_db(tmp_path, last_twii=-1.2, last_hot_pct=2.5, last_hot_tk=9000, last_cold_tk=2000)
    rows = sfl.compute_sector_flow_window(path, as_of, lookback_days=20, persist=False)
    last = [r for r in rows if r["trade_date"] == as_of]
    pcb = next(r for r in last if r["chain"] == "電子上游-PCB-材料設備")
    assert pcb["flow_state"] == "ignite"
    assert pcb["counter_trend_ignite"] is True
    assert pcb["streak_days"] >= 1
    assert pcb["us_anchor_group"] == "PCB"
    assert pcb["leader_symbol"] in {"2383", "2313", "2367", "6274"}

    path2, as_of2 = _seed_flow_db(tmp_path / "haven", last_twii=-2.4, last_hot_pct=0.8, last_hot_tk=4000, last_cold_tk=3500)
    rows2 = sfl.compute_sector_flow_window(path2, as_of2, lookback_days=20, persist=False)
    last2 = [r for r in rows2 if r["trade_date"] == as_of2]
    pcb2 = next(r for r in last2 if r["chain"] == "電子上游-PCB-材料設備")
    assert pcb2["flow_state"] == "safe_haven"
    assert pcb2["excess_ret"] >= 1.0 and pcb2["adv_ratio"] >= 0.50

    # 龍頭連兩日收破 MA5 → rotate_out + wash
    days = _days(30)
    bits = [SCHEMA]
    sids = [("A1", "甲", "測鏈A"), ("A2", "乙", "測鏈A"), ("A3", "丙", "測鏈A"), ("A4", "丁", "測鏈A"),
            ("B1", "戊", "測鏈B"), ("B2", "己", "測鏈B"), ("B3", "庚", "測鏈B"), ("B4", "辛", "測鏈B")]
    for sid, name, chain in sids:
        bits.append(f"INSERT INTO stock_fine_industry VALUES ('{sid}','{chain}','[]','','t','t');")
        bits.append(f"INSERT INTO stock_universe VALUES ('{sid}','{name}','TWSE','STOCK','x');")
    for i, day in enumerate(days):
        tw = 0.2
        bits.append(f"INSERT INTO index_daily VALUES ('{day}','TWII',100,101,99,100,0,{tw});")
        for sid, name, chain in sids:
            if chain == "測鏈A":
                px = 100.0 if i < len(days) - 2 else (80.0 if i == len(days) - 2 else 70.0)
                pct = 0.2 if i < len(days) - 2 else -8.0
                tk = 9000 if sid == "A1" else 1000
                vol = 5000 if (sid == "A1" and i == len(days) - 1) else 1000
            else:
                px, pct, tk, vol = 100.0, -0.4, 4000, 1000
            bits.append(_q(day, sid, name, px, vol, pct, tk, opn=px + 1))
    path3 = _tmp_db(tmp_path / "rot", "\n".join(bits))
    rows3 = sfl.compute_sector_flow_window(path3, days[-1], lookback_days=25, persist=False)
    a = next(r for r in rows3 if r["trade_date"] == days[-1] and r["chain"] == "測鏈A")
    assert a["leader_symbol"] == "A1"
    assert a["leader_broken"] is True
    assert a["flow_state"] == "rotate_out"
    assert a["wash_dish_warning"] is True

    # buildup：佔比緩升、未達 ignite
    path4, as_of4 = _seed_flow_db(tmp_path / "bu", last_twii=0.3, last_hot_pct=0.6, last_hot_tk=4200, last_cold_tk=3800)
    rows4 = sfl.compute_sector_flow_window(path4, as_of4, lookback_days=20, persist=False)
    last4 = [r for r in rows4 if r["trade_date"] == as_of4]
    assert {r["flow_state"] for r in last4} <= set(sfl.FLOW_STATE_ZH)
    assert any(r["flow_state"] in {"buildup", "neutral", "ignite"} for r in last4)


def test_us_anchor_mapping_and_honest_null():
    assert sfl.map_us_anchor_group("電子上游-PCB-材料設備") == "PCB"
    assert sfl.map_us_anchor_group("電子上游-記憶體製造") == "記憶體"
    assert sfl.map_us_anchor_group("電子下游-工業電腦") == "工業電腦"
    assert sfl.map_us_anchor_group("電子中游-網通") == "網通"
    assert sfl.map_us_anchor_group("軟體-系統整合") == "系統整合"
    assert sfl.map_us_anchor_group("電子上游-LED照明及光元件") is None
    g, ret = sfl.us_anchor_for_chain("電子下游-工業電腦")
    assert g == "工業電腦"
    assert ret is None
    g2, ret2 = sfl.us_anchor_for_chain("電子上游-LED照明及光元件")
    assert g2 is None and ret2 is None


def test_peer_insufficient_no_cross_chain(tmp_path):
    path, as_of = _seed_flow_db(tmp_path)
    ctx = sfl.get_stock_industry_context(path, "3704", as_of=as_of, persist=False)
    assert ctx["chain"] == "電子中游-網通"
    assert ctx["peer_insufficient"] is True
    assert ctx["peer_note_zh"] == "同鏈不足"
    assert ctx["peers"] == []
    blob = json.dumps(ctx, ensure_ascii=False)
    assert "一線" not in blob and "二線" not in blob
    ctx2 = sfl.get_stock_industry_context(path, "7765", as_of=as_of, persist=False)
    assert ctx2["peer_insufficient"] is False
    assert 3 <= len(ctx2["peers"]) <= 5
    assert all(p["symbol"] != "7765" for p in ctx2["peers"])
    ctx3 = sfl.get_stock_industry_context(path, "2383", as_of=as_of, persist=False)
    assert ctx3["us_anchor"] and ctx3["us_anchor"]["group"] == "PCB"
    ctx4 = sfl.get_stock_industry_context(path, "2395", as_of=as_of, persist=False)
    assert ctx4["us_anchor"] and ctx4["us_anchor"]["group"] == "工業電腦"


def test_heatmap_and_chart_payload_readonly(tmp_path, monkeypatch):
    path, as_of = _seed_flow_db(tmp_path)
    before = _sha256(Path(path))
    monkeypatch.setattr(tv2, "_db_path", lambda: path)
    h = _FakeHandler(f"/api/v2/sector-heatmap?as_of={as_of}")
    tv2.handle_request(h, "/api/v2/sector-heatmap")
    after = _sha256(Path(path))
    assert h.code == 200 and after == before
    body = json.loads(h.wfile.getvalue().decode("utf-8"))
    assert body["ok"] is True
    assert body["source"] in {"table", "on_the_fly_ro"}
    assert set(body["tabs"]) == {"buildup", "ignite", "safe_haven", "rotate_out"}
    assert "一線" not in json.dumps(body, ensure_ascii=False)
    src = inspect.getsource(tv2.sector_heatmap_view)
    assert "persist=False" in src
    assert "persist=True" not in src

    tv2.PAYLOAD_CACHE.clear()
    fake_payload = {
        "meta": {
            "symbol": "2383", "name": "台光電", "market": "twse",
            "as_of_date": as_of, "latest_daily_date": as_of,
            "intraday_availability": {"60m": "ok", "30m": "ok", "intraday_vol_reliable": True},
        },
        "verdict": {"primary_code": "WAVE_2_TO_3", "primary_name_zh": "2轉3", "direction": "bull",
                    "launch_allowed": True, "alternatives": [], "elim_rows": [], "prev_day_primary": "",
                    "mtf_resonance": "aligned"},
        "levels": {"defense_px": 98.0, "invalidation_px": 95.0, "confirm_px": 108.0, "targets": []},
        "bars_daily": [{
            "trade_date": as_of, "timestamp": as_of,
            "ohlc_raw": {"o": 100, "h": 102, "l": 99, "c": 101},
            "ohlc_adj": {"o": 100, "h": 102, "l": 99, "c": 101},
            "volume": 1000, "vol_reliable": True, "vr5": 1.0, "naked_k_tag": "STRONG_RED", "event_flags": [],
        }],
        "bars_60m": [{
            "trade_date": as_of, "timestamp": as_of,
            "ohlc_raw": {"o": 100, "h": 102, "l": 99, "c": 101},
            "ohlc_adj": {"o": 100, "h": 102, "l": 99, "c": 101},
            "volume": 100, "vol_reliable": True, "vr5": 1.0, "naked_k_tag": "STRONG_RED", "event_flags": [],
        }],
        "bars_30m": [], "bars_15m": [],
    }

    def builder(sid, day, dbp):
        return json.loads(json.dumps(fake_payload))

    before2 = _sha256(Path(path))
    code, out = tv2.chart_payload_view("2383", "60m", "close", as_of=as_of, db_path=path, builder=builder,
                                      cold_fetch=lambda *a: False)
    after2 = _sha256(Path(path))
    assert code == 200 and after2 == before2
    assert out.get("industry_context")
    assert out["industry_context"]["chain"] == "電子上游-PCB-材料設備"
    view_src = inspect.getsource(tv2.chart_payload_view)
    assert "persist=False" in view_src


def test_nine_tracks_preserved_and_new_track_appended():
    src = inspect.getsource(main_runner.MainRunner._run_post_fuse_silent_tracks)
    for name in NINE_TRACKS:
        assert name in src
    assert "sector-flow-daily" in src
    assert "persist_sector_flow_daily" in src
    assert src.find('_maybe("narrative-fresh"') < src.find("sector-flow-daily")
    from silent_track_runs import CORE_AFTER_FUSE

    assert tuple(CORE_AFTER_FUSE) == CORE19


def test_anti_patch_negative_assertions():
    blob = "\n".join(p.read_text(encoding="utf-8") for p in PROD_FILES)
    assert 'mode="floor"' not in blob
    assert "invalidation_separated_by_tick" not in blob
    assert "一線" not in blob
    assert "二線" not in blob
    for src in (
        inspect.getsource(sfl.get_stock_industry_context),
        inspect.getsource(sfl.build_sector_heatmap_payload),
        inspect.getsource(sfl._classify),
        inspect.getsource(tv2.sector_heatmap_view),
    ):
        assert "if symbol ==" not in src
        assert "if sid ==" not in src
    live = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "/api/live-sector-heatmap" in live


def test_no_face_banned_words_in_outputs(tmp_path):
    path, as_of = _seed_flow_db(tmp_path)
    heat = sfl.build_sector_heatmap_payload(path, as_of=as_of, persist=False)
    ctx = sfl.get_stock_industry_context(path, "2383", as_of=as_of, persist=False)
    blob = json.dumps({"h": heat, "c": ctx}, ensure_ascii=False)
    assert "一線" not in blob and "二線" not in blob
    assert heat["ok"] is True
    assert ctx["leader"]["symbol"]


def test_macro_regime_uses_dual_safety_light_not_swing_bear():
    src = inspect.getsource(tv2.sector_heatmap_view)
    assert "classify_macro" in src and 'classify_macro(ctx.get("twii_pct")' in src
    assert 'globals()["macro_regime"]' in src
    assert "swing_structure_light" not in src
    ctx = {
        "twii_pct": 2.06,
        "systemic_risk_off": False,
        "swing_structure_light": "bear",
        "twii_regime": "bear",
        "tx_night_pct": 0.2,
        "sox_pct": 0.3,
    }
    assert tv2.macro_regime(ctx["twii_pct"], ctx) == "chop"


def test_heatmap_does_not_shadow_dual_light_risk_off(monkeypatch, tmp_path):
    """參數名 macro_regime 不可把雙層安全燈函式蓋成字串，否則永遠 except→chop。"""
    path, as_of = _seed_flow_db(tmp_path)

    def _risk_off(_db):
        return {
            "twii_pct": 0.4,
            "systemic_risk_off": True,
            "swing_structure_light": "bull",
            "twii_regime": "bull",
            "tx_night_pct": 0.1,
            "sox_pct": 0.1,
        }

    monkeypatch.setattr("wave_core_guard.load_market_regime_context", _risk_off)
    code, heat = tv2.sector_heatmap_view(as_of, path)
    assert code == 200
    assert heat["macro_regime"] == "risk_off"


def test_heatmap_20261224_macro_chop_matches_overview(monkeypatch):
    if not PROD_DB.exists():
        pytest.skip("no production db")
    sfl.clear_heatmap_cache()
    ctx = __import__("wave_core_guard", fromlist=["load_market_regime_context"]).load_market_regime_context(str(PROD_DB))
    want = tv2.macro_regime(ctx.get("twii_pct"), ctx) or "chop"
    code, heat = tv2.sector_heatmap_view("20261224", str(PROD_DB))
    assert code == 200
    assert heat["macro_regime"] == want
    assert heat["macro_regime"] == "chop"


def test_broad_strong_leader_broken_is_not_rotate_out(tmp_path):
    days = _days(30)
    bits = [SCHEMA]
    sids = [
        ("A1", "甲", "測鏈強"), ("A2", "乙", "測鏈強"), ("A3", "丙", "測鏈強"), ("A4", "丁", "測鏈強"),
        ("B1", "戊", "測鏈弱"), ("B2", "己", "測鏈弱"), ("B3", "庚", "測鏈弱"), ("B4", "辛", "測鏈弱"),
        ("C1", "壬", "測鏈旁"), ("C2", "癸", "測鏈旁"), ("C3", "子", "測鏈旁"), ("C4", "丑", "測鏈旁"),
    ]
    for sid, name, chain in sids:
        bits.append(f"INSERT INTO stock_fine_industry VALUES ('{sid}','{chain}','[]','','t','t');")
        bits.append(f"INSERT INTO stock_universe VALUES ('{sid}','{name}','TWSE','STOCK','x');")
    for i, day in enumerate(days):
        bits.append(f"INSERT INTO index_daily VALUES ('{day}','TWII',100,101,99,100,0,0.2);")
        for sid, name, chain in sids:
            if chain == "測鏈強":
                if sid == "A1" and i >= len(days) - 2:
                    px, pct, tk = (90.0 if i == len(days) - 2 else 88.0), -8.0, 12000
                else:
                    px, pct, tk = 100.0, 2.2, (12000 if sid == "A1" else 2000)
            elif chain == "測鏈弱":
                px, pct, tk = 100.0, -0.8, 800
            else:
                px, pct, tk = 100.0, 0.1, 700
            bits.append(_q(day, sid, name, px, 1000, pct, tk, opn=px + 0.5))
    path = _tmp_db(tmp_path / "strong", "\n".join(bits))
    rows = sfl.compute_sector_flow_window(path, days[-1], lookback_days=25, persist=False)
    strong = next(r for r in rows if r["trade_date"] == days[-1] and r["chain"] == "測鏈強")
    weak = next(r for r in rows if r["trade_date"] == days[-1] and r["chain"] == "測鏈旁")
    assert strong["leader_symbol"] == "A1"
    assert strong["leader_broken"] is True
    assert strong["flow_state"] != "rotate_out"
    assert strong["wash_dish_warning"] is False
    assert weak["wash_dish_warning"] is False


def test_lru_cache_second_call_hits(tmp_path):
    path, as_of = _seed_flow_db(tmp_path)
    sfl.clear_heatmap_cache()
    t0 = time.monotonic()
    a = sfl.build_sector_heatmap_payload(path, as_of=as_of, persist=False)
    cold = time.monotonic() - t0
    t1 = time.monotonic()
    b = sfl.build_sector_heatmap_payload(path, as_of=as_of, persist=False)
    warm = time.monotonic() - t1
    assert a["as_of"] == b["as_of"] and a["source"] == b["source"]
    assert warm < cold
    assert warm < 0.05
    with sfl._HEAT_LOCK:
        assert len(sfl._HEAT_LRU) >= 1
