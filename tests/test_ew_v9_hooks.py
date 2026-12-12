# -*- coding: utf-8 -*-
"""ew-v9 外掛：季線保護傘、前瞻本益比、三道分界價、放大鏡起點、持平、圖說保留。"""
import pandas as pd

from elliott_wave_engine import ENGINE_VERSION, ma60_umbrella
from main_force_intent import forward_pe_guard
from scenario_forecast_chart import _clip_caption, _inset_window
from wave_confirm_60m import _cmp_px


def test_engine_version_is_ew_v9():
    assert ENGINE_VERSION == "ew-v9-pipeline-20261212"


def test_ma60_umbrella_needs_65_bars():
    df = pd.DataFrame({"close": [10.0] * 40})
    assert ma60_umbrella(df) is None


def test_ma60_umbrella_true_when_close_and_slope_up():
    close = [100.0] * 50 + [float(100 + i) for i in range(20)]
    df = pd.DataFrame({"close": close})
    assert ma60_umbrella(df) is True


def test_ma60_umbrella_false_when_close_under_line():
    close = [200.0] * 60 + [50.0] * 10
    df = pd.DataFrame({"close": close})
    assert ma60_umbrella(df) is False


def test_forward_pe_guard_skips_missing():
    assert forward_pe_guard(None, 10, "IMPULSE_BULL") == ""
    assert forward_pe_guard(8, None, "IMPULSE_BULL") == ""


def test_forward_pe_guard_moat_and_premium():
    moat = forward_pe_guard(8.0, 10.0, "IMPULSE_BULL")
    hot = forward_pe_guard(20.0, 10.0, "IMPULSE_BULL")
    assert "護城河" in moat
    assert "高估值" in hot
    assert forward_pe_guard(12.0, 10.0, "IMPULSE_BULL") == ""


def test_clip_keeps_ma60_and_switch_prices():
    body = ["【頭】"] + [f"• 腳 {i} " + "字" * 40 for i in range(30)]
    keep = [
        "⚠️ 季線MA60蓋頭反壓（暫視反彈，非完整多頭格局）",
        "①向上確認價 700（+2.0%）：帶量突破啟動第5浪主升",
        "②中線警戒分界價 650（-5.0%）：跌破但未破失效線",
        "③最終失效線 500（-27.0%）：跌破(1)高",
    ]
    out = _clip_caption("\n".join(body + keep + ["滾動推論・非買訊"]), 500)
    assert out.endswith("滾動推論・非買訊")
    for ln in keep:
        assert ln in out


def test_equal_price_is_flat_not_down():
    assert _cmp_px(724.0, 724.0) == 0
    assert _cmp_px(100.0, 100.0) == 0


def test_inset_window_from_start_can_exceed_60():
    from types import SimpleNamespace

    days = [f"202611{d:02d}" for d in range(1, 31)] + [f"202612{d:02d}" for d in range(1, 16)]
    bars = [{"t": f"{d}0900"} for d in days for _ in range(5)]
    df = pd.DataFrame({"date": days})
    i3 = days.index("20261105")
    active = SimpleNamespace(wave_name="現況第4浪", start_piv=SimpleNamespace(idx=i3))
    got = _inset_window(bars, df, SimpleNamespace(mode="IMPULSE_BULL"), active, len(df))
    assert got[0]["t"].startswith("20261105")
    assert len(got) == 120
