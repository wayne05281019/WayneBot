# -*- coding: utf-8 -*-
"""PR 6D-6H3：區分推估跳空與官方除息、逐根判斷填息、處置顯示實際分盤數、升版快取。全離線、正式庫唯讀。"""
from __future__ import annotations

import hashlib
import inspect
import json
import re
import sqlite3
import subprocess
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

import chart_payload_v2 as cp2
import main_force_intent as mfi
import terminal_v2_api as api
import wave_core_guard as wcg
import wave_price_basis as wpb
from test_pr_6d_6c2_v2_cache_rev_and_sparkline_bridge import AFTER, DAY, _bar, _empty_db, _rich_payload, _wire

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
SELF = "tests/test_pr_6d_6h3_v2_backend_final_polish.py"
PROD_DB = ROOT / "data" / "wayne_market.db"
PROD = {"wave_price_basis.py", "wave_core_guard.py", "main_force_intent.py", "terminal_v2_api.py"}
LEAVE_ZERO = {"decision_card_signals.py", "leave_zero_layers.py", "winrate_buypoint.py"}
PATCHES = ("if symbol ==", 'mode="floor"', "invalidation_separated_by_tick")
OLD_KEYS = {"in_fill_window", "days_since_ex", "latest_ex_date", "kind", "close_before", "ref_price", "dual_basis_note"}
AS_OF = "20261231"
LIVE = (("6870", AS_OF), ("5205", "20261218"), ("2330", AS_OF), ("3259", AS_OF), ("7717", "20261218"))


def _sha256(path: Path):
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _days(n: int) -> list:
    d, out = datetime.strptime(AS_OF, "%Y%m%d"), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= timedelta(days=1)
    return out[::-1]


def _frame(closes) -> pd.DataFrame:
    return pd.DataFrame([{"date": d, "open": c - 0.2, "high": c + 0.5, "low": c - 0.5, "close": c, "volume": 2000.0}
                         for d, c in zip(_days(len(closes)), closes)])


def _gap_frame(before=110, after=10, post=90.0):
    return _frame([100.0] * before + [post] * after)


def _official(df, i=110, **over):
    return {"ex_date": df["date"].iloc[i], "kind": "息", "close_before": 100.0, "ref_price": 90.0,
            "factor": 0.9, "source": "TWT49U", **over}


def _heuristic(df, i=110, **over):
    return {"ex_date": df["date"].iloc[i], "kind": "啟發式", "close_before": 0, "ref_price": 0,
            "factor": 0.9, "source": "heuristic_gap", **over}


def _window(df, *events):
    return wpb.ex_rights_window(wpb.structure_frame(df, list(events)))


def _tags(df, window):
    return [b["naked_k_tag"] for b in cp2._daily_bars(df, df, market="twse", disposition=False, window=window)]


def _payload(window, tag):
    p = _rich_payload()
    p["meta"].update(in_fill_window=window["in_fill_window"], dual_basis_note=window["dual_basis_note"])
    p["bars_daily"][-1]["naked_k_tag"] = tag
    return p


# ---------------------------------------------------------------- 1. 事件來源
@pytest.mark.parametrize("kind", ("啟發式", "分割", "減資", "除權"))
def test_heuristic_gap_is_neutral_and_keeps_numbers(kind):
    df = _gap_frame()
    adj = wpb.structure_frame(df, [_heuristic(df, kind=kind)])
    w = wpb.ex_rights_window(adj)
    assert OLD_KEYS <= set(w)
    assert w["source"] == "heuristic_gap" and w["official_ex"] is False
    assert w["in_fill_window"] is True and w["days_since_ex"] == 9 and w["latest_ex_date"] == df["date"].iloc[110]
    assert adj["close"].iloc[0] == pytest.approx(90.0) and adj["raw_close"].iloc[0] == 100.0
    assert w["dual_basis_note"].startswith("價格基準調整後第 9 日")
    assert not re.search("除息|除權|填息", w["dual_basis_note"])


@pytest.mark.parametrize("source", ("TWT49U", "TWT48U", "tpex_exDailyQ", ""))
def test_official_event_keeps_fill_note(source):
    df = _gap_frame()
    w = _window(df, _official(df, source=source))
    assert w["official_ex"] is True and w["in_fill_window"] is True
    assert w["dual_basis_note"] == "除息後第 9 日（填息觀察窗），結構採還原價、防守同步對照原價"


def test_no_event_and_expired_event():
    df = _gap_frame(after=30)
    empty = _window(df)
    assert empty["official_ex"] is False and empty["source"] is None and empty["in_fill_window"] is False
    for event in (_official(df), _heuristic(df)):
        w = _window(df, event)
        assert w["in_fill_window"] is False and w["dual_basis_note"].startswith("不在填息觀察窗")


# ---------------------------------------------------------------- 2. 填息中
def test_heuristic_gap_never_tagged_as_filling():
    df = _gap_frame()
    tags = _tags(df, _window(df, _heuristic(df)))
    assert not {"EX_RIGHTS_FILL", "EX_RIGHTS_GAP"} & set(tags)
    assert tags[110] == "BASIS_ADJUST_GAP" and api._k_text(tags[110], {}) == "基準調整缺口"
    bare = {"in_fill_window": True, "latest_ex_date": df["date"].iloc[110], "source": "heuristic_gap"}
    got = wcg.naked_k_classify(df, -1, ex_rights_window=bare)
    assert got["code"] != "EX_RIGHTS_FILL" and "填息" not in str(got.get("note"))


def test_official_fill_only_after_ex_date():
    df = _gap_frame()
    tags = _tags(df, _window(df, _official(df)))
    assert "EX_RIGHTS_FILL" not in tags[:110]
    assert tags[110] == "EX_RIGHTS_GAP"
    assert tags[111:] == ["EX_RIGHTS_FILL"] * 9
    assert api._k_text(tags[-1], {}) == "填息中"


def test_stale_window_expires_per_bar():
    df = _gap_frame(after=40)
    stale = {"in_fill_window": True, "latest_ex_date": df["date"].iloc[110], "close_before": 100.0, "ref_price": 90.0}
    assert wcg.naked_k_classify(df, 129, ex_rights_window=stale)["code"] == "EX_RIGHTS_FILL"
    assert wcg.naked_k_classify(df, 130, ex_rights_window=stale)["code"] != "EX_RIGHTS_FILL"
    assert wcg.naked_k_classify(df, -1, ex_rights_window=stale)["code"] != "EX_RIGHTS_FILL"
    old = {"in_fill_window": True, "days_since_ex": 119}
    assert wcg.naked_k_classify(df, -1, ex_rights_window=old)["code"] != "EX_RIGHTS_FILL"


def test_filled_dividend_stops_filling_label():
    df = _frame([100.0] * 110 + [90.0, 93.0, 96.0, 100.0, 98.0])
    w = _window(df, _official(df))
    tags = _tags(df, w)
    assert tags[111:113] == ["EX_RIGHTS_FILL"] * 2
    assert "EX_RIGHTS_FILL" not in tags[113:]
    assert w["in_fill_window"] is True


def test_presentation_wording_follows_source():
    df = _gap_frame()
    heur = _payload(_window(df, _heuristic(df)), "REGULAR")
    real = _payload(_window(df, _official(df)), "EX_RIGHTS_FILL")
    text = lambda p: json.dumps([api._badges(p), api._why_chain(p, {"rows": []}, 101.0)], ensure_ascii=False)
    assert "價格基準調整" in text(heur) and not re.search("除權息|填息", text(heur))
    assert "除權息填息窗" in text(real) and "除權息後，結構看還原價。" in text(real)
    assert api._still_filling(real) is True and api._still_filling(heur) is False
    assert api._still_filling(_payload(_window(df, _official(df)), "REGULAR")) is False
    q = {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5, "volume": 1000, "yesterday_close": 100.0}
    assert api._live_k_text(q, "TWSE", False, False, {"fill": api._still_filling(real)}) == "填息中"
    assert api._live_k_text(q, "TWSE", False, False, {"fill": api._still_filling(heur)}) != "填息中"


def test_live_quote_ignores_heuristic_event(tmp_path):
    path = str(tmp_path / "q.db")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE daily_quotes(stock_id TEXT, date TEXT, market TEXT)")
    con.execute("CREATE TABLE ex_rights(stock_id TEXT, ex_date TEXT, source TEXT)")
    for sid, src in (("A801", "heuristic_gap"), ("A802", "TWT49U")):
        con.execute("INSERT INTO daily_quotes VALUES (?, '20261230', 'TW')", (sid,))
        con.execute("INSERT INTO ex_rights VALUES (?, ?, ?)", (sid, AS_OF, src))
    con.commit()
    con.close()
    bus = api.QuoteBus(AS_OF, path)
    assert api._instrument(bus, "A801", "20261230")[3] is False
    assert api._instrument(bus, "A802", "20261230")[3] is True


# ---------------------------------------------------------------- 3. 處置分盤
def _intent(minutes, reason=None):
    return mfi.build_stage_adaptive_intent(_frame([80.0] * 40), is_disposition=True,
                                           disposition_interval_min=minutes, disposition_reason=reason)


@pytest.mark.parametrize("minutes", (20, 25, 45, 60))
@pytest.mark.parametrize("reason", (None, "再次處置"))
def test_disposition_shows_actual_minutes(minutes, reason):
    got = _intent(minutes, reason)
    assert "disposition_20m_alert" in got["tags"]
    assert re.findall(r"(\d+) 分盤", got["diagnosis_zh"]) == [str(minutes)]
    assert f"{minutes} 分盤二度警示・優先警戒" in got["diagnosis_zh"]


@pytest.mark.parametrize("reason", ("再次處置", "全額圈存"))
def test_new_rule_second_disposition_unchanged(reason):
    for minutes in (2, None):
        got = _intent(minutes, reason)
        assert "disposition_20m_alert" in got["tags"]
        assert "再次處置（2 分盤全額圈存）二度警戒・優先風控" in got["diagnosis_zh"]
    assert "再次處置（5 分盤全額圈存）" in _intent(5, reason)["diagnosis_zh"]


@pytest.mark.parametrize("minutes", (2, 5, 10))
def test_first_disposition_has_no_alert(minutes):
    got = _intent(minutes, "第一次處置")
    assert "disposition_20m_alert" not in got["tags"] and "二度" not in got["diagnosis_zh"]


# ---------------------------------------------------------------- 4. 快取版號
def test_old_cache_rev_is_rebuilt(tmp_path, monkeypatch):
    assert api.PAYLOAD_CACHE_REV == "6d-6h3-1" and cp2.SCHEMA_VERSION == "2.1"
    path = _empty_db(tmp_path)
    _wire(monkeypatch, path)
    folder = api.chart_payload_cache_dir(path)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"A801_60m_{DAY}.json"
    stale = {"symbol": "A801", "tf": "60m", "as_of_date": DAY, "payload": {"bars_daily": [_bar()], "stale": True},
             "meta": {"schema_version": "2.1", "presentation_cache_ver": api.PRESENTATION_CACHE_VER}}
    target.write_text(json.dumps({**stale, "_cache_rev": "6d-6h3-1"}), encoding="utf-8")
    assert api.read_chart_payload_cache(path, "A801", "60m", DAY) is not None
    target.write_text(json.dumps({**stale, "_cache_rev": "6d-6h1-1"}), encoding="utf-8")
    assert api.read_chart_payload_cache(path, "A801", "60m", DAY) is None

    calls = []
    monkeypatch.setattr(api, "_build_payload", lambda *_a, **_k: calls.append(1) or _rich_payload("A801"))
    monkeypatch.setattr("sector_flow_ledger.get_stock_industry_context",
                        lambda *_a, **_k: {"sector_canonical": "電子", "heatmap_tab": "hot", "chain": "電子"})
    monkeypatch.setattr("chip_context.build_chip_context", lambda *_a, **_k: {"symbol": "A801"})
    monkeypatch.setattr("chip_context.build_event_badges", lambda *_a, **_k: [])
    code, body = api.chart_payload_view("A801", "60m", "close", as_of=DAY, db_path=path, now=AFTER)
    api.PAYLOAD_CACHE.clear()
    assert code == 200 and calls and body.get("cache_source") != "disk"
    fresh = json.loads(target.read_text(encoding="utf-8"))
    assert fresh["_cache_rev"] == "6d-6h3-1" and "stale" not in fresh["payload"]


# ---------------------------------------------------------------- 真庫唯讀
def _build(job):
    sid, day = job
    db = api._ReadOnlyDB(str(PROD_DB))
    p = cp2.build_chart_payload_v2(sid, day, db_path=db)
    raw = cp2._load_daily(sid, db, day)
    window = wpb.ex_rights_window(wpb.structure_frame(raw, cp2._events(sid, db, day), as_of_date=day)) \
        if not raw.empty else {}
    return job, {"meta": p.get("meta") or {}, "levels": p.get("levels") or {}, "bars": p.get("bars_daily") or [],
                 "intent": p.get("main_force_intent") or {}, "window": window, "badges": api._badges(p)}


@pytest.fixture(scope="module")
def live():
    from conftest import require_production_db

    require_production_db()
    before = _sha256(PROD_DB)
    with ProcessPoolExecutor(max_workers=4) as pool:
        got = dict(pool.map(_build, LIVE))
    yield got
    assert _sha256(PROD_DB) == before


def _live(live, sid, day=AS_OF):
    p = live[(sid, day)]
    if p["meta"].get("latest_daily_date") != day or not p["bars"]:
        pytest.skip(f"{sid} 在這份庫沒有 {day} 的日 K")
    return p


@pytest.mark.production_db
@pytest.mark.parametrize("sid,day", LIVE[:3])
def test_live_fill_labels_follow_source_and_date(live, sid, day):
    p = _live(live, sid, day)
    w = p["window"]
    if not w.get("in_fill_window"):
        pytest.skip("這份庫沒有近期調整事件")
    assert p["meta"]["in_fill_window"] is True
    if p["levels"].get("defense_px") is not None:
        assert p["levels"].get("defense_raw") is not None
    filling = [b["trade_date"] for b in p["bars"] if b["naked_k_tag"] == "EX_RIGHTS_FILL"]
    assert all(d > w["latest_ex_date"] for d in filling) and len(filling) < wpb.FILL_WINDOW_DAYS
    if wpb.is_heuristic_event(w):
        assert not filling
        assert wpb.is_basis_adjust_note(p["meta"]["dual_basis_note"])
        assert "價格基準調整" in [b["label"] for b in p["badges"]]
    else:
        assert p["meta"]["dual_basis_note"].startswith("除息後第")
        assert "除權息填息窗" in [b["label"] for b in p["badges"]]


@pytest.mark.production_db
@pytest.mark.parametrize("sid,day", LIVE[3:])
def test_live_disposition_minutes(live, sid, day):
    p = _live(live, sid, day)
    info, intent = p["meta"].get("disposition_info") or {}, p["intent"]
    minutes = info.get("match_interval_min")
    if not minutes or "disposition_20m_alert" not in (intent.get("tags") or []):
        pytest.skip("這份庫沒有二度處置紀錄")
    assert re.findall(r"(\d+) 分盤", intent["diagnosis_zh"]) == [str(int(minutes))]


# ---------------------------------------------------------------- 紀律
def _git(*args):
    try:
        out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def test_discipline_and_anti_patch():
    before = _sha256(PROD_DB)
    blob = "\n".join((ROOT / n).read_text(encoding="utf-8") for n in sorted(PROD))
    for word in PATCHES:
        assert word not in blob, word
    new_src = "\n".join(inspect.getsource(f) for f in (
        wpb.is_heuristic_event, wpb.is_basis_adjust_note, wpb.build_pit_adjusted_ohlc, wpb.ex_rights_window,
        wcg._unofficial_event, wcg._filling_dividend, wcg.naked_k_classify, mfi.build_stage_adaptive_intent,
        api._basis_adjusted, api._still_filling, api._badges))
    assert not re.findall(r"""["'][0-9]{4,6}[A-Z]?["']""", new_src)
    assert not re.search(r"\b(sid|symbol|stock_id)\s*(==|in)\s*[\"'({]", new_src)
    for gone in ('"20 分盤二度警示', '（2 分盤全額圈存）', 'if window.get("in_fill_window"):', '"6d-6h1-1"'):
        assert gone not in blob, gone
    assert not re.search(r"""["'][0-9a-f]{64}["']""", (ROOT / SELF).read_text(encoding="utf-8"))
    assert _sha256(PROD_DB) == before

    # 淺克隆沒有 origin/main 或共同祖先時略過；只在新增本檔的這一棒檢查範圍。
    if _git("rev-parse", "--verify", "--quiet", "origin/main") is None:
        return
    committed = _git("diff", "--name-only", "origin/main...HEAD")
    if committed is None:
        return
    added = set((_git("diff", "--name-only", "--diff-filter=A", "origin/main") or "").splitlines())
    added |= set((_git("ls-files", "--others", "--exclude-standard", "tests") or "").splitlines())
    if SELF not in added:
        return
    dirty = {n for n in (_git("-c", "core.quotepath=off", "diff", "--name-only", "HEAD") or "").splitlines()
             if not n.startswith("docs/expert_notes/")}
    prod = {n for n in set(committed.splitlines()) | dirty if not n.startswith("tests/")}
    assert prod <= PROD, prod
    assert not any(n.startswith("static/") for n in prod) and not prod & LEAVE_ZERO
    diff = _git("diff", "-U0", "origin/main", "--", *sorted(PROD)) or ""
    plus = "\n".join(ln for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
    for word in PATCHES:
        assert word not in plus, word
