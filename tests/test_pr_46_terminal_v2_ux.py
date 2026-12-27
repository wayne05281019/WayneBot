# -*- coding: utf-8 -*-
"""PR 4.6：/terminal-v2 決策終端前端合約。全離線：讀靜態檔＋用暫存庫對後端欄位。"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import chart_payload_v2 as cpv2
import fugle_client
import terminal_v2_api as tv2
from test_pr_45a2_pattern_ssot_views import _rising, _write_db

pytestmark = pytest.mark.smoke
STATIC = Path(__file__).resolve().parents[1] / "static"
HTML = (STATIC / "terminal_v2.html").read_text(encoding="utf-8")
CSS = (STATIC / "terminal_v2.css").read_text(encoding="utf-8")
APP = (STATIC / "terminal_v2_app.js").read_text(encoding="utf-8")
CANVAS = (STATIC / "terminal_v2_canvas.js").read_text(encoding="utf-8")
JS = APP + CANVAS


def _mobile_css() -> str:
    start = re.search(r"@media \(max-width:\s*768px\)", CSS).start()
    depth = 0
    for i in range(CSS.index("{", start), len(CSS)):
        depth += {"{": 1, "}": -1}.get(CSS[i], 0)
        if depth == 0:
            return CSS[start:i]
    raise AssertionError("手機媒體查詢沒有收尾")


def test_15m_is_wired_from_button_to_canvas():
    assert 'data-tf="15m">15分</button>' in HTML
    assert "const CHART_TFS = ['60m', '30m', '15m'];" in APP
    assert "CHART_TFS.includes(state.tf) ? state.tf : '60m'" in APP
    assert "['30m', '15m', 'intraday'].includes(qs.get('tf'))" in APP
    assert "const SUB_TFS = ['60m', '30m', '15m'];" in CANVAS
    assert "s.layer === 'subwave_60m_30m' && SUB_TFS.includes(s.source_tf) && s.source_tf === opts.tf" in CANVAS
    for key in ("subwave_tf", "subwave_downgrade_reason", "subwave_segments_count"):
        assert "meta." + key in APP
    assert "const TF_CYCLE = ['60m', '30m', 'intraday'];" in APP
    assert "delete state.viewport[state.tf];" in APP


def test_canvas_and_css_type_floor():
    assert "const FONT_SMALL = '13px' + FAMILY;" in CANVAS
    sizes = [float(v) for v in re.findall(r"font(?:-size)?:\s*(?:[0-9]{3}\s+)?([0-9.]+)px", CSS)]
    assert sizes and min(sizes) >= 13


def test_mobile_single_chart_and_touch_targets():
    mobile = _mobile_css()
    assert '#panes[data-mobile="daily"] #pane-daily' in mobile and '#panes[data-mobile="minute"] #pane-minute' in mobile
    assert "visibility:hidden" in mobile
    assert "min-height:44px" in mobile.replace("min-height: 44px", "min-height:44px")
    assert "min-width:44px" in mobile.replace("min-width: 44px", "min-width:44px")
    assert "env(safe-area-inset-top" in CSS and "env(safe-area-inset-bottom" in CSS
    for side in ("left", "right"):
        assert "env(safe-area-inset-" + side in CSS
    assert 'id="pane-switch"' in HTML
    for pane in ("pane-daily", "pane-minute"):
        assert f'id="{pane}"' in HTML


def test_asymmetric_desktop_and_single_chart_toggle():
    assert '#panes[data-view="55"] #pane-daily { flex: 0 0 62%; }' in CSS
    for view in ("55", "35", "daily", "minute"):
        assert f'data-view="{view}"' in HTML


def test_only_action_light_breathes_and_respects_reduced_motion():
    selectors = [m.group(1).strip() for m in re.finditer(r"([^{}]+)\{[^{}]*?\banimation\s*:\s*breathe", CSS)]
    assert selectors and all(s.split()[-1].startswith(".action-light.tone-") for s in selectors)
    assert "2.8s" in CSS and "2.4s" in CSS
    assert "@media (prefers-reduced-motion: reduce) { .action-light { animation: none !important; } }" in CSS
    for colour in ("#10B981", "#F59E0B", "#EF4444", "#64748B"):
        assert colour in CSS


def test_decision_blocks_and_data_sources():
    for node in ("fresh-bar", "tug-bar", "action-light", "tri-check", "dual-view", "sizer-form", "hdr-regime"):
        assert f'id="{node}"' in HTML
    assert HTML.count("data-check=") == 3
    assert 'data-side="holding"' in HTML and 'data-side="watching"' in HTML
    assert "payload.holding_view" in APP and "payload.watching_view" in APP and "payload.structure_observations" in APP
    for name in ("max_loss_twd", "entry_px", "defense_px", "kind", "fee_discount"):
        assert f'name="{name}"' in HTML
    assert 'value="10000"' in HTML and 'value="0.6"' in HTML
    assert "'/api/v2/position-size?'" in APP and "'/api/v2/market-overview'" in APP
    assert "price_source" in APP and "large_order_summary" in APP
    # 空陣列在 JS 是 truthy，風控燈一定要看長度。
    assert "!(w.chase_hard || []).length" in APP
    assert "!w.chase_hard &&" not in APP


def test_stability_and_safety_pack():
    assert "function safeToken(val, allowSet, fallback)" in APP
    for call in (
        "safeToken(b.level, BADGE_LEVELS", "safeToken(tone(h.change), TONES", "safeToken(cls, DOTS",
        "safeToken(d.level, DISCIPLINE_LEVELS", "safeToken(b.level, BANNER_LEVELS", "safeToken(hit[1], REGIME_LEVELS",
        "safeToken(fallback.level, REGIME_LEVELS", "safeToken(light, LIGHTS", "safeToken(q.trigger_state, TRIGGERS",
        "safeToken(r.key, LINE_KEYS", "safeToken(t.status, TARGET_STATUS", "safeToken(p.scenario_tones[i], TONES",
    ):
        assert call in APP, call
    for raw in ("'badge ' + b.level", "bar.className = q.trigger_state", "'banner ' + b.level",
                "'discipline ' + (d.level", "'regime-light ' + (reg.level", "'touch ' + q.trigger_state",
                "'t-row ' + t.status"):
        assert raw not in APP, raw
    assert "searchAbortController" in APP and "searchAbortController?.abort()" in APP
    assert "{signal:ctrl.signal}" in APP
    assert "addEventListener('visibilitychange', onVisibility)" in APP
    hidden = APP[APP.index("function onVisibility()"):]
    assert "clearTimeout(state.tickTimer)" in hidden[:300] and "state.tickAbort?.abort()" in hidden[:300]
    assert "if (document.hidden) return;" in APP
    assert "innerHTML" not in JS


def test_copy_has_no_banned_words_or_hardcoded_symbols():
    for word in ("機率", "勝率", "R/R", "一線", "二線"):
        assert word not in HTML + JS, word
    for token in ("0.618", "1.618", "Math.log(", "rr_ratio =", "primary_code =", "if symbol ==", "if sid =="):
        assert token not in JS, token
    assert not re.findall(r"""['"`][0-9]{4}['"`]""", JS)


def test_frontend_view_fields_exist_in_backend_payload(tmp_path):
    frame = _rising()
    db = tmp_path / "contract.db"
    _write_db(db, "2330", frame)
    payload = cpv2.build_chart_payload_v2("2330", str(frame["date"].iloc[-1]), db_path=str(db))
    used = {
        "holding_view": set(re.findall(r"\bhv\.(\w+)", APP)),
        "watching_view": set(re.findall(r"\bwv\.(\w+)", APP))
        | set(re.findall(r"\bw\??\.(\w+)", APP[APP.index("function actionState"):APP.index("function renderActionBadges")])),
        "structure_observations": set(re.findall(r"\bobs\.(\w+)", APP))
        | set(re.findall(r"structure_observations\?\.(\w+)", APP)),
    }
    for view, fields in used.items():
        assert fields, view
        assert fields <= set(payload[view]), (view, fields - set(payload[view]))


def test_frontend_flow_fields_and_flag_labels_match_backend():
    flow = fugle_client.intraday_flow(None, market_status="closed")
    used = set(re.findall(r"\bflow\.(\w+)", APP))
    assert used and used <= set(flow), used - set(flow)
    regimes = set(re.findall(r"(\w+): \[", APP[APP.index("const REGIME_ZH"):].split("\n", 1)[0]))
    assert regimes == {"tailwind", "chop", "risk_off"}
    labelled = set(re.findall(r"(\w+): '", APP[APP.index("const FLAG_ZH"):APP.index("const CHASE_FLAGS")]))
    emitted = {
        "climax_vol_3x", "climax_vol_4x_severe", "thin_liquidity_mv20_lt_500", "below_ma20_and_ma60",
        "ma20_bias_ge_20pct", "ma20_bias_15_20_soft", "bare_k_bear_conflict", "intent_distribution_conflict",
        "high_vol_distribution", "target_inverted", "target_rr_too_low", "target_projection_capped",
        "target_projection_dropped", "volume_missing", "locked_dn_targets_suppressed",
    }
    assert emitted <= labelled, emitted - labelled


def test_position_size_contract_for_ui_fields():
    base = {"max_loss_twd": ["10000"], "entry_px": ["270"], "defense_px": ["250"], "fee_discount": ["0.6"]}
    code, body = tv2.position_size_view({**base, "kind": ["stock"]})
    assert code == 200 and body["ok"]
    used = set(re.findall(r"\br\.(\w+)", APP[APP.index("function paintSizer"):APP.index("async function runSizer")]))
    assert used <= set(body), used - set(body)
    assert body["is_odd_lot_only"] and body["odd_shares"] > 0
    code, body = tv2.position_size_view({**base, "defense_px": ["270"]})
    assert code == 400 and body["ok"] is False
    assert "進場價與防守價相同" in APP
