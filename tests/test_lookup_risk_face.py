"""查股風險／高檔回檔臉：無假機率％、無發明頂價。"""
from __future__ import annotations


def test_high_zone_observe_and_levels():
    from lookup_risk_face import high_zone_observe_bits, lookup_risk_level

    card = {
        "gain_pct": 28.0,
        "hl": "20高",
        "k20_high_streak": 2,
        "close": 100,
        "high": 103,
        "sell_action": "",
        "stance": "漲多了，今天別追",
        "stance_kind": "avoid",
    }
    bits = high_zone_observe_bits(card)
    assert any("60低" in b for b in bits)
    assert any("20" in b for b in bits)
    assert lookup_risk_level(card, {"regime": "ok"}) in ("watch", "alert", "observe")

    sell = dict(card, sell_action="直接減碼")
    assert lookup_risk_level(sell, {"regime": "ok"}) == "alert"
    assert lookup_risk_level({"gain_pct": 1}, {"regime": "ok", "alert": False}) == "silent"


def test_build_lookup_risk_html_has_zone_not_fake_pct(monkeypatch):
    from lookup_risk_face import build_lookup_risk_html

    monkeypatch.setattr(
        "lookup_risk_face._env_bits",
        lambda db: {
            "regime": "caution",
            "sox_pct": -0.57,
            "dji_pct": -0.2,
            "spx_pct": -0.4,
            "ixic_pct": -1.35,
            "vix": 19.2,
            "worst_pct": -1.35,
            "worst_name": "那指",
            "alert": False,
            "night_line": "夜盤對照　費半-0.57%",
            "label": "大盤偏空",
        },
    )
    monkeypatch.setattr("sell_discipline.attach_sell", lambda c: c)
    monkeypatch.setattr(
        "sell_discipline.sell_note_short",
        lambda c: "現在價到高了、熱度沒跟上，先出一點、不要追",
    )
    html = build_lookup_risk_html(
        "/tmp/x.db",
        {
            "stock_id": "2383",
            "sell_action": "直接減碼",
            "gain_pct": 29.1,
            "hl": "20高",
            "k20_high_streak": 1,
            "close": 500,
            "high": 520,
            "stance": "漲多了，今天別追",
            "stance_kind": "avoid",
        },
        code="2383",
    )
    assert "2383" in html
    assert "出場" in html
    assert "高檔／回檔" in html
    assert "假機率" in html or "非假機率" in html
    assert "發明" in html or "頂價" in html
    # 不准出現像「下跌機率 73%」這種假句
    assert "下跌機率" not in html
    assert "%" in html  # 費半／獲利事實％可以有
    # 偏空列必須帶驅動漲跌幅，不准只掛溫和費半
    assert "那指-1.35%" in html
    assert "VIX 19.2" in html
    assert "費半-0.57%" in html


def test_env_regime_driver_bits_align_with_caution():
    from lookup_risk_face import env_regime_driver_bits

    # 費半只 -0.57% 不夠解釋偏空；要露出最弱美指／VIX
    bits = env_regime_driver_bits(
        {
            "regime": "caution",
            "sox_pct": -0.57,
            "worst_pct": -1.35,
            "worst_name": "那指",
            "vix": 19.2,
        }
    )
    assert bits[0] == "那指-1.35%"
    assert "VIX 19.2" in bits
    assert "費半-0.57%" in bits

    mild = env_regime_driver_bits(
        {"regime": "ok", "sox_pct": -0.57, "worst_pct": -0.2, "worst_name": "道瓊", "vix": 14.0}
    )
    assert mild[0] == "道瓊-0.20%"
    assert not any(b.startswith("VIX") for b in mild)
    assert "費半-0.57%" in mild

    # 指數全紅／費半大漲、僅 VIX 過閘：先寫 VIX，費半必須仍是正％＋點
    vix_only = env_regime_driver_bits(
        {
            "regime": "caution",
            "sox_pct": 4.69,
            "sox_chg": 440.0,
            "worst_pct": 1.18,
            "worst_chg": 100.0,
            "worst_name": "道瓊",
            "vix": 23.8,
        }
    )
    assert vix_only[0] == "VIX 23.8"
    assert any(b.startswith("費半+4.69%") and "點" in b for b in vix_only)


def test_effective_sox_pct_cash_not_polluted_by_soxx_post():
    from us_overnight import effective_sox_pct, should_alert_us_drop

    snap = {
        "us_phase": "overnight",
        "sox_pct": 4.693517536169836,
        "soxx_post_pct": -0.5819108663097168,
        "dji_pct": 1.18,
        "spx_pct": 1.60,
        "ixic_pct": 2.31,
        "vix": 23.8,
        "regime": "caution",
    }
    assert abs(effective_sox_pct(snap) - 4.693517536169836) < 1e-6
    # 盤後 ETF 小跌不准把費半改成負
    assert effective_sox_pct(snap) > 0
    # 警報仍可看 SOXX 盤後夠深才吵；-0.58 不夠
    assert should_alert_us_drop(snap) is False
    deep = dict(snap, soxx_post_pct=-2.5, sox_pct=1.0, vix=10.0, regime="ok")
    assert should_alert_us_drop(deep) is True


def test_huang_wave_progress_has_peak_pullback():
    import json
    from pathlib import Path

    data = json.loads(
        Path("docs/expert_notes/黃培碩/huang_days/_TEMPLATE.json").read_text(
            encoding="utf-8"
        )
    )
    wp = data["wave_progress"]
    assert "peak_claim" in wp
    assert "pullback_band" in wp
    assert "rebound_band" in wp
    assert "confront_peak_zh" in wp
