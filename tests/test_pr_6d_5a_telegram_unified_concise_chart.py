# -*- coding: utf-8 -*-
"""PR 6D-5A：Telegram 統一精簡單圖只吃 build_telegram_ssot_bundle。臨時檔／mock，零寫正式庫、零外網、不送 Telegram。"""
from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pytest

import portrait_chart_v2 as pcv2

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
PROD_DB = ROOT / "data" / "wayne_market.db"
LEAVE_ZERO = (
    ROOT / "decision_card_signals.py",
    ROOT / "leave_zero_layers.py",
    ROOT / "winrate_buypoint.py",
)
LEAVE_ZERO_MAIN_SHA256 = {
    "decision_card_signals.py": "546d2880177e304eec7b8b52d6e43ae17065de00ecc74769999404be4597dc9d",
    "leave_zero_layers.py": "4405835a1bfface84052bc39d673780c96487e6c246a92cccba332125608ab51",
    "winrate_buypoint.py": "1887b530807462087173764ba6dd0a5d440f7ec94dcc50ade6f2402fc60a810c",
}
PROD_PY = (
    ROOT / "portrait_chart_v2.py",
    ROOT / "bot_servers.py",
)
BANNED = ("if symbol ==", 'mode="floor"', "invalidation_separated_by_tick")
FORBIDDEN = "盤中已過確認：等收盤站穩"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


_INITIAL_PROD_DB_SHA = _sha256(PROD_DB) if PROD_DB.is_file() else None


def _bar(day: str, c: float, vol: float = 1000.0) -> dict:
    raw = {"o": c - 0.5, "h": c + 1.0, "l": c - 1.0, "c": c}
    return {
        "trade_date": day,
        "date": day,
        "ohlc_raw": dict(raw),
        "ohlc_adj": dict(raw),
        "volume": vol,
    }


def _bars(n: int = 30, last: float = 100.0, start: int = 20261201) -> list:
    out = []
    day = start
    px = last - n
    for i in range(n):
        px += 1.2
        out.append(_bar(str(day + i), px if i < n - 1 else last, 800 + i * 10))
    return out


def _pres(*, phase="盤後定格｜次日觀察回測支撐與續強", confirm=90.0, defense=80.0, invalid=70.0, target=130.0, disp=None, trim=False, name="示範", symbol="2330", as_of="20261231", pct="+1.0%"):
    same = abs(confirm - defense) < 1e-9
    rows = [
        {"key": "confirm", "label": "確認", "px_adj": confirm, "px_text": str(confirm), "dist_text": "-10.0%" if confirm < 100 else "+0.0%"},
    ]
    if same:
        rows.append({"key": "defense_invalidation", "label": "防守=失效", "px_adj": defense, "px_text": str(defense), "dist_text": "-20.0%"})
    else:
        rows.append({"key": "defense", "label": "防守", "px_adj": defense, "px_text": str(defense), "dist_text": "-20.0%"})
        rows.append({"key": "invalidation", "label": "失效", "px_adj": invalid, "px_text": str(invalid), "dist_text": "-30.0%"})
    return {
        "header": {
            "symbol": symbol,
            "name": name,
            "price_text": str(100),
            "change_pct_text": pct,
            "as_of_date": as_of,
            "market_phase_label": phase,
        },
        "market_phase_label": phase,
        "primary_target_px": target,
        "primary_target_text": f"主目標 {target:g}",
        "log_reference_target_px": 161.8,
        "log_reference_target_text": "等比例參考目標 161.8",
        "disposition_control": disp or {"active": False},
        "subwave_15m_trim_observation": trim,
        "verdict": {"primary_name_zh": "多頭推進", "direction": "bull"},
        "three_lines": {"rows": rows, "defense_equals_invalidation": False},
    }


def _bundle(*, symbol="2330", name="台積電", disp=False, same_cd=False, index=False, trim=True, high_ext=False):
    confirm, defense = (100.0, 100.0) if same_cd else (90.0, 80.0)
    last = 180.0 if high_ext else 100.0
    pivots = [
        {"date": "20261210", "price": 70.0, "label": "[1] 70", "raw_label": "[1] 70"},
        {"date": "20261218", "price": 85.0, "label": "[2] 85", "raw_label": "[2] 85"},
        {"date": "20261231", "price": last, "label": "主升", "raw_label": "主升"},
    ]
    if disp:
        pivots = [
            {"date": "20261125", "price": 65.5, "label": "左腳 65.5", "raw_label": "左腳 65.5"},
            {"date": "20261207", "price": 66.0, "label": "右腳 66.0", "raw_label": "右腳 66.0"},
            {"date": "20261231", "price": 121.0, "label": "主升", "raw_label": "主升"},
        ]
    payload = {
        "meta": {
            "symbol": "IX0001" if index else symbol,
            "name": "加權指數" if index else name,
            "as_of_date": "20261231",
            "is_disposition": disp,
            "is_index": index,
        },
        "levels": {"confirm_px": confirm, "defense_px": defense, "invalidation_px": 70.0, "targets": [{"target_px": 130.0}]},
        "verdict": {"primary_name_zh": "多頭推進", "direction": "bull", "launch_allowed": False},
        "bars_daily": _bars(30, last=last),
        "daily_wave_pivots": pivots,
        "overlay_segments": [
            {
                "layer": "pattern_bound",
                "start_date": "20261210",
                "end_date": "20261231",
                "start_point": {"trade_date": "20261210", "price": 70.0},
                "end_point": {"trade_date": "20261231", "price": last},
            }
        ],
        "watching_view": {"rr1": 1.6},
        "holding_view": {},
        "structure_observations": {"subwave_15m_trim_hint": trim and not disp},
    }
    disp_ctrl = {
        "active": True,
        "status_zh": "處置強勢控盤・量縮守穩防守",
        "window": {"start_date": "20261230", "end_date": "20270108"},
        "subwave_note": "分盤搓合期間不採計 15 分細微波，以日線型態與防守位為準",
    } if disp else {"active": False}
    pres = _pres(
        confirm=confirm,
        defense=defense,
        symbol="IX0001" if index else symbol,
        name="加權指數" if index else name,
        disp=disp_ctrl,
        trim=trim and not disp,
        pct="+8.5%" if high_ext else "+1.0%",
    )
    if same_cd:
        pres["three_lines"]["rows"][0]["dist_text"] = "+0.0%"
        pres["three_lines"]["rows"][0]["px_adj"] = 100.0
    return {
        "confirm_px": confirm,
        "defense_px": defense,
        "invalidation_px": 70.0,
        "rr1": 1.6,
        "primary_name_zh": "多頭推進",
        "payload": payload,
        "presentation": pres,
        "meta": payload["meta"],
        "targets": payload["levels"]["targets"],
    }


def test_ssot_entry_calls_build_telegram_ssot_bundle_only(tmp_path, monkeypatch):
    calls = []
    fake = _bundle()

    def _fake_bundle(symbol, db_path="", as_of="", mode="close"):
        calls.append((symbol, db_path, as_of, mode))
        return fake

    monkeypatch.setattr(pcv2, "build_telegram_ssot_bundle", _fake_bundle)
    out = tmp_path / "ssot.png"
    path, cap, meta = pcv2.render_telegram_concise_chart("2330", db_path=str(tmp_path / "x.db"), as_of="20261231", mode="close", out_png=str(out))
    assert calls == [("2330", str(tmp_path / "x.db"), "20261231", "close")]
    assert path == str(out)
    assert meta["confirm_px"] == fake["confirm_px"]
    assert meta["defense_px"] == fake["defense_px"]
    assert meta["invalidation_px"] == fake["invalidation_px"]
    assert meta["primary_target_px"] == fake["presentation"]["primary_target_px"]
    copy = meta["card_copy"]
    assert "-10.0%" in copy and "-20.0%" in copy
    assert FORBIDDEN not in copy
    assert FORBIDDEN not in cap
    assert "主升" in copy
    assert "主目標" in copy


def _assert_png(path: str, copy: str, *, expect: tuple):
    assert path and os.path.isfile(path)
    with open(path, "rb") as fh:
        head = fh.read(8)
    assert head == pcv2.PNG_SIG
    size = os.path.getsize(path)
    assert 8_000 <= size <= 2_500_000
    assert FORBIDDEN not in copy
    for token in expect:
        assert token in copy


def test_render_png_bull_disposition_same_cd_and_index(tmp_path):
    cases = [
        (_bundle(high_ext=True, trim=True), ("主升", "+8.5%", "15分五小波短線調節觀察")),
        (_bundle(disp=True, trim=True), ("處置強勢控盤・量縮守穩防守", "左腳", "分盤搓合")),
        (_bundle(same_cd=True), ("關鍵多空分界位", "+0.0%")),
        (_bundle(index=True, symbol="IX0001", name="加權指數"), ("加權指數", "主升")),
    ]
    before = set(plt.get_fignums())
    for i, (bundle, expect) in enumerate(cases):
        out = tmp_path / f"case{i}.png"
        path, cap, meta = pcv2.render_telegram_concise_chart(
            bundle["payload"]["meta"]["symbol"],
            out_png=str(out),
            bundle=bundle,
        )
        _assert_png(path, meta["card_copy"], expect=expect)
        assert "不是買訊" in cap
        assert plt.get_fignums() == list(before) or plt.get_fignums() == []
    assert plt.get_fignums() == [] or set(plt.get_fignums()) == before


def test_close_fixed_phase_never_prints_intraday_wait():
    bundle = _bundle()
    copy = pcv2.telegram_concise_card_copy(bundle)
    assert "盤後定格" in copy
    assert FORBIDDEN not in copy


def test_figures_closed_after_failed_bundle(monkeypatch):
    monkeypatch.setattr(pcv2, "build_telegram_ssot_bundle", lambda *a, **k: {})
    before = set(plt.get_fignums())
    path, cap, meta = pcv2.render_telegram_concise_chart("2330")
    assert path == ""
    assert meta == {}
    assert "暫略" in cap
    assert set(plt.get_fignums()) == before


def test_anti_patch_and_leave_zero_untouched():
    for path in PROD_PY:
        src = path.read_text(encoding="utf-8")
        for token in BANNED:
            assert token not in src
    for path in LEAVE_ZERO:
        digest = _sha256(path)
        origin = ROOT / ".git"
        hashed = False
        if origin.exists():
            got = subprocess.run(
                ["git", "diff", "origin/main", "--", path.name],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=10,
            )
            if got.returncode == 0:
                hashed = True
                assert got.stdout.strip() == ""
        if not hashed:
            assert digest == LEAVE_ZERO_MAIN_SHA256[path.name]


def test_production_db_hash_unchanged():
    if _INITIAL_PROD_DB_SHA is None:
        pytest.skip("無正式庫")
    assert _sha256(PROD_DB) == _INITIAL_PROD_DB_SHA
