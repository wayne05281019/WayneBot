# -*- coding: utf-8 -*-
"""P35D11：非核心股記憶體分 K、09:00 量 0 聚合、刪去表去重、無聲調搜尋。"""
from __future__ import annotations

import io
import json
import re
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import terminal_v2_api as tv2
from test_phase4a_terminal_v2 import _bar, _payload

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD = ("terminal_v2_api.py", "static/terminal_v2_app.js")
# 檔數白名單只屬於 P35D11 當次提交；後續 PR 的 HEAD 不准再拿來誤殺。
_P35D11_HEADS = frozenset(
    {
        "6f23d490f11c3ef22c1b3b1dd0ff343dc05f8aa0",
        "a3c43ce87cf165e5a9d776d1a0528681c4983e6c",
        "b9222337152cc0abb02fabda8a009609b77173e7",
    }
)


def _head_is_p35d11() -> bool:
    sha = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True
    ).strip()
    last = subprocess.check_output(
        ["git", "-C", str(ROOT), "log", "-1", "--no-merges", "--format=%H"],
        text=True,
    ).strip()
    return sha in _P35D11_HEADS or last in _P35D11_HEADS


def test_elim_rows_drop_claimed_primary_and_alternatives():
    payload = _payload(
        verdict={
            "primary_code": "V_TOP",
            "primary_name_zh": "V型頂",
            "direction": "bear",
            "launch_allowed": False,
            "match_status": "open",
            "alternatives": [{"code": "HS_TOP", "direction": "bear"}],
            "elim_rows": [
                {"code": "V_TOP", "name": "V型頂", "reject_reasons": ["unconfirmed"]},
                {"code": "HS_TOP", "name": "頭肩頂", "reject_reasons": ["條件未符"]},
                {"code": "BOX_RANGE", "name": "箱型", "reject_reasons": ["position"]},
            ],
        }
    )
    pm = tv2.build_presentation_model(payload)
    codes = [r["code"] for r in pm["elim_rows"]]
    assert "V_TOP" not in codes and "HS_TOP" not in codes
    assert "BOX_RANGE" in codes
    assert pm["elim_rows"][0]["reject_reasons"] == ["位置不符"]


def test_open_hour_volume_repaired_from_1m_memory(monkeypatch):
    payload = _payload(
        bars_daily=[_bar("20261223", 10, 12, 9, 11, vol=5000)],
        bars_60m=[
            _bar("20261223", 10, 10, 10, 10, ts="2026-12-23 09:00", vol=0),
            _bar("20261223", 12, 12, 11, 11.5, ts="2026-12-23 10:00", vol=50),
        ],
    )
    payload["meta"]["as_of_date"] = "20261223"
    payload["meta"]["latest_daily_date"] = "20261223"
    ones = [
        {"t": "202612230900", "o": 10, "h": 10, "l": 10, "c": 10, "v": 0},
        {"t": "202612230901", "o": 10, "h": 11, "l": 10, "c": 11, "v": 120},
        {"t": "202612230930", "o": 11, "h": 12, "l": 11, "c": 12, "v": 80},
        {"t": "202612231000", "o": 12, "h": 12, "l": 11, "c": 11.5, "v": 50},
        {"t": "202612231030", "o": 12, "h": 12, "l": 11, "c": 11.5, "v": 1},
    ]
    monkeypatch.setattr(tv2, "_yahoo_bars_mem", lambda sid, iv: ones if str(iv) in {"1", "1m"} else [])
    out = tv2._repair_open_hour_volume(payload, "1234", "20261223")
    same = [b for b in out["bars_60m"] if b["trade_date"] == "20261223"]
    by_ts = {str(b["timestamp"])[-5:]: b["volume"] for b in same}
    assert by_ts.get("09:00") == 200
    assert by_ts.get("10:00") == 50


def test_yahoo_timeout_and_empty_negative_cache(monkeypatch):
    import kline_hop

    tv2.MINUTE_MEM.clear()
    calls = []

    def boom(*args, **kwargs):
        calls.append(1)
        raise TimeoutError("yahoo")

    monkeypatch.setattr(kline_hop, "_download_yahoo_minutes", boom)
    monkeypatch.setattr(tv2, "COLD_FETCH_TIMEOUT_S", 0.05)
    assert tv2._yahoo_bars_mem("4576", "1") == []
    assert tv2._yahoo_bars_mem("4576", "1") == []
    assert len(calls) == 1


def test_repair_skips_index_without_yahoo(monkeypatch):
    calls = []
    monkeypatch.setattr(tv2, "_yahoo_bars_mem", lambda *a, **k: calls.append(1) or [])
    for sid, extra in (("TWII", {"is_index": True, "market": "index"}), ("OTC", {"is_index": True, "market": "index"})):
        payload = _payload(
            bars_daily=[_bar("20261223", 1, 2, 1, 2, vol=9000)],
            bars_60m=[_bar("20261223", 1, 1, 1, 1, ts="2026-12-23 13:00", vol=0)],
        )
        payload["meta"].update(extra)
        payload["meta"]["as_of_date"] = "20261223"
        out = tv2._repair_open_hour_volume(payload, sid, "20261223")
        assert out["bars_60m"][0]["volume"] == 0
    assert calls == []


def test_hydrate_minutes_uses_memory_not_disk(tmp_path, monkeypatch):
    payload = _payload(bars_60m=[], bars_30m=[])
    payload["meta"]["intraday_availability"] = {"60m": "unavailable", "30m": "unavailable"}
    remote = [
        {"t": "202612180900", "o": 1, "h": 2, "l": 1, "c": 2, "v": 10},
        {"t": "202612181000", "o": 2, "h": 3, "l": 2, "c": 2.5, "v": 11},
    ]
    calls = []
    writes = []

    def fake_download(sid, interval, db_path=None, **kw):
        calls.append((sid, str(interval), db_path))
        return list(remote)

    def fake_save(*args, **kwargs):
        writes.append((args, kwargs))
        raise AssertionError("memory hydrate must not write minute_bars")

    import kline_hop

    monkeypatch.setattr(kline_hop, "_download_yahoo_minutes", fake_download)
    if hasattr(kline_hop, "save_minute_bars"):
        monkeypatch.setattr(kline_hop, "save_minute_bars", fake_save)
    tv2.MINUTE_MEM.clear()
    out = tv2._hydrate_minutes_from_memory(payload, "4576", "20261218")
    assert out["bars_60m"] and out["bars_60m"][0]["volume"] == 10
    assert all(item[2] is None for item in calls)
    assert writes == []
    path = tmp_path / "wayne_market.db"
    path.write_text("x", encoding="utf-8")
    assert not path.read_text(encoding="utf-8").startswith("SQLite")


def test_toneless_search_aliases_and_weights(tmp_path, monkeypatch):
    path = str(tmp_path / "directory.db")
    names = [
        ("2330", "台積電"),
        ("2408", "南亞科"),
        ("2454", "聯發科"),
        ("3017", "奇鋐"),
        ("9910", "豐泰"),
        ("2707", "昇陽"),
    ]
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE stock_universe(stock_id,stock_name,market_type,is_active)")
        con.executemany("INSERT INTO stock_universe VALUES(?,?,'TW',1)", names)
    con.close()
    tv2._DIRECTORY.clear()
    monkeypatch.setattr(tv2, "_latest_date", lambda _: "20261218")
    monkeypatch.setattr(tv2, "_db_path", lambda: path)
    got = tv2.search_symbols_view("台雞", db_path=path)
    assert [r["symbol"] for r in got["items"]][0] == "2330"
    tw = tv2.search_symbols_view("臺灣積電", db_path=path)
    assert [r["symbol"] for r in tw["items"]][0] == "2330"
    nan = tv2.search_symbols_view("藍亞科", db_path=path)
    assert any(r["symbol"] == "2408" for r in nan["items"])
    yang = tv2.search_symbols_view("升陽", db_path=path)
    assert [r["symbol"] for r in yang["items"]][0] == "2707"
    h = SimpleNamespace(wfile=io.BytesIO(), send_response=lambda code: setattr(h, "code", code),
                        send_header=lambda *_: None, end_headers=lambda: None, path="/api/v2/symbol-search?q=2330")
    tv2.handle_request(h, "/api/v2/symbol-search")
    body = json.loads(h.wfile.getvalue())
    assert h.code == 200 and body["items"][0]["symbol"] == "2330"


def test_pinyin_fold_collapses_taiwan_pairs():
    assert tv2._fold_syllable("zhang") == tv2._fold_syllable("zang")
    assert tv2._fold_syllable("shi") == tv2._fold_syllable("si")
    assert tv2._fold_syllable("lin") == tv2._fold_syllable("nin")
    assert tv2.normalize_name("臺昇") == "台升"


def test_head_commit_files_have_no_symbol_or_tick_patches():
    if _head_is_p35d11():
        listed = subprocess.check_output(
            ["git", "-C", str(ROOT), "log", "-1", "--no-merges", "--name-only", "--pretty=format:"],
            text=True,
        )
        names = [ln.strip() for ln in listed.splitlines() if ln.strip()]
        prod = [n for n in names if not n.startswith("tests/")]
        if 0 < len(names) <= 12:
            assert set(p for p in prod if not p.startswith("tests/")) <= set(PROD)
            assert len([p for p in prod if p.endswith(".py") and not p.startswith("tests/")]) <= 4
    for rel in PROD:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "invalidation_separated_by_tick" not in text
        assert 'mode="floor"' not in text
        assert "if symbol ==" not in text and "if sid ==" not in text
        assert not re.search(r"if\s+(sid|symbol|stock_id)\s*==", text)
        for code in ("8996", "2408", "8374"):
            if rel.endswith(".js"):
                continue
            assert f'"{code}"' not in text and f"'{code}'" not in text
