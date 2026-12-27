# -*- coding: utf-8 -*-
"""PR5：Telegram 直式圖 SSOT 同源、七道推播閘門、/terminal-v2 Deep Link。全離線。"""
from __future__ import annotations

import inspect
import os
import struct
import zlib
from types import SimpleNamespace

import pytest

import portrait_chart_v2 as pcv2

pytestmark = pytest.mark.smoke

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _png_ihdr(width: int, height: int, extra: int = 0) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    crc = zlib.crc32(b"IHDR" + ihdr) & 0xFFFFFFFF
    blob = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + struct.pack(">I", crc)
    if extra:
        blob += b"\x00" * extra
    return blob


def _payload_bundle():
    return {
        "verdict": {
            "direction": "bear",
            "primary_code": "V_TOP",
            "primary_name_zh": "V頂",
            "match_status": "confirmed",
            "launch_allowed": False,
        },
        "levels": {
            "confirm_px": 140.0,
            "defense_px": 142.0,
            "invalidation_px": 143.5,
            "targets": [{"target_px": 120.0, "rr_ratio": 1.8, "status": "open"}],
        },
        "holding_view": {"short_defense_px": 142.0, "swing_invalidation_px": 143.5},
        "watching_view": {"confirm_px": 140.0, "rr1": 1.8},
        "structure_observations": {"end_wave_pe_risk": None},
        "meta": {
            "subwave_tf": "60m",
            "is_etf": False,
            "is_disposition": False,
            "is_liquidity_frozen": False,
            "as_of_date": "20261224",
        },
    }


def test_ssot_bundle_matches_payload_mock(tmp_path, monkeypatch):
    db = tmp_path / "ssot.db"
    db.write_bytes(b"")
    payload = _payload_bundle()

    def fake_payload(symbol, as_of_date=None, *, db_path="", **_kw):
        assert db_path == str(db)
        return payload

    monkeypatch.setattr("chart_payload_v2.build_chart_payload_v2", fake_payload)
    monkeypatch.setattr(
        "terminal_v2_api.build_presentation_model",
        lambda p, **_kw: {"verdict": dict(p.get("verdict") or {}), "three_lines": {}},
    )
    bundle = pcv2.build_telegram_ssot_bundle("ABCD", db_path=str(db), as_of="20261224", mode="close")
    assert bundle["direction"] == payload["verdict"]["direction"]
    assert bundle["primary_code"] == payload["verdict"]["primary_code"]
    assert bundle["primary_name_zh"] == payload["verdict"]["primary_name_zh"]
    assert bundle["match_status"] == payload["verdict"]["match_status"]
    assert bundle["launch_allowed"] is False
    assert bundle["defense_px"] == payload["levels"]["defense_px"]
    assert bundle["invalidation_px"] == payload["levels"]["invalidation_px"]
    assert bundle["confirm_px"] == payload["levels"]["confirm_px"]
    assert bundle["rr1"] == 1.8
    res = SimpleNamespace(
        mode="IMPULSE_BULL",
        single_verdict={"direction": "bull"},
        dual_scenario=SimpleNamespace(primary=SimpleNamespace(rising=True)),
        plan=SimpleNamespace(trail_stop=99.0),
        invalidation_price=1.0,
        targets={},
    )
    pcv2.apply_ssot_to_wave_result(res, bundle)
    assert res.single_verdict["direction"] == "bear"
    assert res.single_verdict["defense_px"] == 142.0
    assert res.single_verdict["invalidation_px"] == 143.5
    assert res.mode == "IMPULSE_BULL"
    assert res.dual_scenario.primary.rising is True
    assert res.invalidation_price == 143.5
    assert res.plan.trail_stop == 142.0
    assert res.telegram_ssot["primary_code"] == "V_TOP"


def test_ssot_missing_db_does_not_create_file(tmp_path):
    missing = str(tmp_path / "no-such.db")
    assert pcv2.build_telegram_ssot_bundle("ABCD", db_path=missing, as_of="20261224") == {}
    assert not os.path.exists(missing)


def test_apply_ssot_noop_without_bundle():
    res = SimpleNamespace(mode="IMPULSE_BULL", single_verdict={"direction": "bull"})
    out = pcv2.apply_ssot_to_wave_result(res, {})
    assert out.mode == "IMPULSE_BULL"
    assert out.single_verdict["direction"] == "bull"


def test_sanitize_telegram_caption_escape_and_limit():
    out = pcv2.sanitize_telegram_caption("A <B> & C")
    assert out == "A &lt;B&gt; &amp; C"
    long = "字" * 2000
    clipped = pcv2.sanitize_telegram_caption(long)
    assert len(clipped) <= 1024
    assert clipped.endswith("…")
    kept = pcv2.sanitize_telegram_caption("<b>守 142</b> 與 <x>", already_html=True)
    assert "<b>守 142</b>" in kept
    assert "&lt;x&gt;" in kept
    src = inspect.getsource(pcv2)
    assert "MarkdownV2" not in src
    assert pcv2.SAFE_PARSE_MODE == "HTML"


def test_sanitize_does_not_cut_entity_or_tag():
    raw = "<b>" + ("甲" * 1010) + "</b>"
    out = pcv2.sanitize_telegram_caption(raw, already_html=True)
    assert len(out) <= 1024
    assert "<b>" not in out[-4:]
    assert "&" not in out[-3:] or out.endswith(";") or out.endswith("…")


def test_validate_telegram_photo_spec_gates():
    ok = pcv2.validate_telegram_photo_spec(_png_ihdr(1200, 1800))
    assert ok["ok"] is True and ok["use_document"] is False
    assert ok["width"] == 1200 and ok["height"] == 1800
    big = pcv2.validate_telegram_photo_spec(_png_ihdr(10, 10, extra=10 * 1024 * 1024 + 8))
    assert big["use_document"] is True and big["ok"] is True
    wide = pcv2.validate_telegram_photo_spec(_png_ihdr(6000, 5001))
    assert wide["ok"] is False and "wh_sum" in wide["reasons"]
    ratio = pcv2.validate_telegram_photo_spec(_png_ihdr(2100, 100))
    assert ratio["ok"] is False and "aspect" in ratio["reasons"]


def test_file_id_cache_lru_and_session_isolation():
    cache = pcv2.TelegramFileIdCache(maxsize=256)
    for i in range(300):
        cache.set(("X", "close", "20261224", f"sig{i}"), f"id-{i}")
    assert cache.size() <= 256
    assert cache.get(("X", "close", "20261224", "sig0")) is None
    assert cache.get(("X", "close", "20261224", "sig299")) == "id-299"
    cache.set(("X", "intraday", "20261224", "same"), "live")
    cache.set(("X", "close", "20261224", "same"), "official")
    assert cache.get(("X", "intraday", "20261224", "same")) == "live"
    assert cache.get(("X", "close", "20261224", "same")) == "official"


def test_retry_after_and_global_gate():
    class RetryAfter(Exception):
        def __init__(self, retry_after):
            self.retry_after = retry_after

    assert pcv2.parse_retry_after_seconds(RetryAfter(7)) == 7.0
    assert pcv2.parse_retry_after_seconds({"Retry-After": "12"}) == 12.0
    assert pcv2.parse_retry_after_seconds({"retry-after": "12"}) == 12.0
    assert pcv2.parse_retry_after_seconds({"parameters": {"retry_after": 999}}, cap=30.0) == 30.0
    gate = pcv2.GlobalRateLimitGate()
    gate.record_retry_after(0.6)
    left = gate.remaining_cooldown()
    assert 0.0 < left <= 0.6


def test_session_stamp_and_official_close_isolation():
    intra = pcv2.format_session_stamp_header(True, as_of="20261225", ts_label="10:15")
    close = pcv2.format_session_stamp_header(False, as_of="20261224")
    assert "盤中快照・未收盤時間戳" in intra
    assert "2026-12-25" in intra and "10:15" in intra
    assert "16:30 官方收盤" in close and "2026-12-24" in close
    a = pcv2.build_chart_cache_filename("ABCD", is_intraday=True, as_of="20261224")
    b = pcv2.build_chart_cache_filename("ABCD", is_intraday=False, as_of="20261224")
    assert a != b and a.endswith("_intraday.png") and b.endswith("_close_official.png")
    assert pcv2.can_overwrite_official_close(True, True) is False
    assert pcv2.can_overwrite_official_close(True, False) is True


def test_guard_public_group_no_club_leak():
    body = "這是社團原文內部筆記"
    blocked = pcv2.guard_public_group_no_club_leak(body, is_public_chat=True, source_tag="biaoke_club")
    assert blocked == "公開頻道不發送內部社團原文。"
    tagged = pcv2.guard_public_group_no_club_leak("一般說明", is_public_chat=True, source_tag="private_club")
    assert tagged == "公開頻道不發送內部社團原文。"
    private = pcv2.guard_public_group_no_club_leak(body, is_public_chat=False, source_tag="biaoke_club")
    assert private == body


def test_terminal_v2_deep_link_and_live_markup():
    url = pcv2.build_terminal_v2_deep_link("https://waynebot-service.onrender.com/", "2330")
    assert url == "https://waynebot-service.onrender.com/terminal-v2/2330"
    assert pcv2.build_terminal_v2_deep_link("", "2330") == ""
    assert pcv2.build_terminal_v2_deep_link("ftp://x", "2330") == ""
    from bot_servers import WayneTelegramBot
    from live_scenario_terminal import terminal_url

    src = inspect.getsource(WayneTelegramBot._scenario_live_markup)
    send = inspect.getsource(WayneTelegramBot._send_scenario_forecast)
    assert "build_terminal_v2_deep_link" in src
    assert "/live/terminal/" not in src
    assert "即時終端" in src
    assert "_scenario_live_markup" in send
    old = inspect.getsource(terminal_url)
    assert "/live/terminal/" in old


def test_send_scenario_forecast_keeps_contract():
    from bot_servers import WayneTelegramBot
    from scenario_forecast_chart import render_scenario_forecast, render_scenario_layout

    src = inspect.getsource(WayneTelegramBot._send_scenario_forecast)
    assert "情境預估進行中" in src
    assert "WAYNE_SCENARIO_FORECAST_TIMEOUT" in src
    assert "情境預估暫略" in src
    assert "leave_zero" not in src
    assert "不是買訊" in src
    assert "merge_live=True" in src
    assert "sanitize_telegram_caption" in src
    assert "guard_public_group_no_club_leak" in src
    assert "overlay_live_face_from_card" in inspect.getsource(render_scenario_forecast)
    sig = inspect.signature(render_scenario_layout)
    for name in ("stock_id", "stock_name", "out_path"):
        assert name in sig.parameters


def test_retry_after_uses_parser_not_hard_sleep():
    from bot_servers import WayneTelegramBot

    src = inspect.getsource(WayneTelegramBot._reply_lookup_photo)
    assert "parse_retry_after_seconds" in src
    assert "RATE_LIMIT_GATE" in src
    assert "asyncio.sleep(1.5)" not in src


def test_layout_backward_compat_direct_res(tmp_path):
    from scenario_forecast_chart import _telegram_ssot_try, render_scenario_layout

    res = SimpleNamespace(mode="IMPULSE_BULL", stage_lines=[], face={})
    assert _telegram_ssot_try(res, "ABCD", str(tmp_path / "missing.db")) is None
    assert res.mode == "IMPULSE_BULL"
    sig = inspect.signature(render_scenario_layout)
    assert list(sig.parameters)[0] == "df"
    assert list(sig.parameters)[1] == "res"


@pytest.mark.production_db
def test_ssot_3019_matches_chart_payload_v2():
    from chart_payload_v2 import build_chart_payload_v2
    from conftest import require_production_db

    db = require_production_db()
    payload = build_chart_payload_v2("3019", "20261224", db_path=db)
    bundle = pcv2.build_telegram_ssot_bundle("3019", db_path=db, as_of="20261224", mode="close")
    assert bundle["direction"] == payload["verdict"]["direction"]
    assert bundle["primary_code"] == payload["verdict"]["primary_code"]
    assert bundle["defense_px"] == payload["levels"]["defense_px"]
    assert bundle["invalidation_px"] == payload["levels"]["invalidation_px"]
    assert bundle["confirm_px"] == payload["levels"]["confirm_px"]
    res = SimpleNamespace(
        mode="IMPULSE_BULL" if bundle["direction"] == "bear" else "IMPULSE_BEAR",
        single_verdict={"direction": "bull" if bundle["direction"] == "bear" else "bear"},
        dual_scenario=SimpleNamespace(primary=SimpleNamespace(rising=bundle["direction"] != "bull")),
        plan=SimpleNamespace(trail_stop=None),
        invalidation_price=None,
        targets={},
    )
    pcv2.apply_ssot_to_wave_result(res, bundle)
    assert res.single_verdict["direction"] == bundle["direction"]
    assert res.telegram_ssot["defense_px"] == bundle["defense_px"]
    assert res.telegram_ssot["invalidation_px"] == bundle["invalidation_px"]
