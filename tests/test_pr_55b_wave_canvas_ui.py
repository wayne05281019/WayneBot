# -*- coding: utf-8 -*-
"""PR 5.5B：日 K 波浪骨架、細微波起點標、30m/15m 凍結防誤、雙視角與主力意圖 UI。全離線。"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import chart_payload_v2 as cpv2
from test_pr_45a2_pattern_ssot_views import _rising, _write_db

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
HTML = (STATIC / "terminal_v2.html").read_text(encoding="utf-8")
CSS = (STATIC / "terminal_v2.css").read_text(encoding="utf-8")
APP = (STATIC / "terminal_v2_app.js").read_text(encoding="utf-8")
CANVAS = (STATIC / "terminal_v2_canvas.js").read_text(encoding="utf-8")
JS = APP + CANVAS
FRONT = HTML + CSS + JS

BANNED_WORDS = ("機率", "勝率", "R/R", "一線", "二線")
BANNED_TOKENS = ("0.618", "1.618", "Math.log(", "rr_ratio =", "primary_code =", "if symbol ==", "if sid ==")


def test_four_frontend_files_have_no_banned_tokens():
    for word in BANNED_WORDS:
        assert word not in FRONT, word
    for token in BANNED_TOKENS:
        assert token not in JS, token
    assert "innerHTML" not in JS
    assert not re.findall(r"""['"`][0-9]{4}['"`]""", JS)
    assert "const FONT_SMALL = '13px' + FAMILY;" in CANVAS
    assert "function safeToken(val, allowSet, fallback)" in APP
    sizes = [float(v) for v in re.findall(r"font(?:-size)?:\s*(?:[0-9]{3}\s+)?([0-9.]+)px", CSS)]
    assert sizes and min(sizes) >= 13


def test_daily_wave_skeleton_consumes_backend_pivots():
    assert "function drawDailyWaveSkeleton" in CANVAS
    assert "opts.wavePivots" in CANVAS
    assert "payload.daily_wave_pivots" in APP
    assert "wavePivots: payload.daily_wave_pivots" in APP
    assert "if (daily && opts.layers.macro && !opts.tape)" in CANVAS
    assert "drawDailyWaveSkeleton(ctx, opts, bars, start, end, xOf, yOf, price, labelReq, hasMacroWave)" in CANVAS
    assert "s.layer === 'macro_wave' && s.start_point && s.end_point" in CANVAS
    assert "pivots.length < 2" in CANVAS
    fn = CANVAS[CANVAS.index("function drawDailyWaveSkeleton"):CANVAS.index("function drawTimeAxis")]
    assert "0.618" not in fn and "1.618" not in fn


def test_subwave_start_label_keeps_origin():
    assert "if (raw.indexOf('起點') === 0) name = '起點';" in CANVAS
    body = CANVAS[CANVAS.index("function pointText"):CANVAS.index("var field = daily")]
    assert "起點" in body
    assert "letter[1].toLowerCase()" in body


def test_liquidity_freeze_copy_requires_meta_flag():
    assert "meta.is_liquidity_frozen === true" in APP
    assert "payload.meta?.is_liquidity_frozen === true" in APP
    start = 0
    while True:
        hit = APP.find("流動性凍結", start)
        if hit < 0:
            break
        window = APP[max(0, hit - 360): hit + 40]
        assert "is_liquidity_frozen === true" in window or "STATUS_NOTE" in window, APP[hit:hit + 24]
        start = hit + 1
    charts = APP[APP.index("function renderCharts"):APP.index("function renderAll")]
    assert "此週期暫無分K資料" in charts
    assert "frozenMeta && status === 'unavailable_frozen'" in charts
    assert "|| !minute.length ? STATUS_TEXT[status]" not in charts
    assert "function barShape(b, frozen)" in CANVAS
    assert "if (!frozen && shape.indexOf('凍結') >= 0) return '';" in CANVAS


def test_box_continuation_maps_to_amber_watch():
    body = APP[APP.index("function actionState"):APP.index("function renderAction")]
    assert "/^(BOX_|TRI_|WEDGE_)/.test(code)" in body
    assert "v.direction === 'both'" in body
    assert "['amber', '觀望等待｜等待確認']" in body
    assert "['amber', '觀望等待｜區間中段']" in body
    assert "NO_CLEAR_STRUCTURE" in body and "UNDEFINED" in body
    assert "safeToken(light, LIGHTS" in APP
    assert ".action-light.tone-amber" in CSS
    assert "animation:" not in CSS[CSS.index(".action-light.tone-amber"):CSS.index(".action-light.tone-gray")]


def test_dual_view_and_intent_fields_exist_in_backend_payload(tmp_path):
    frame = _rising()
    db = tmp_path / "pr55b.db"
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
    mfi_used = set(re.findall(r"\bmfi\.(\w+)", APP))
    assert {"stage", "stage_zh", "diagnosis_zh", "volume_inference_disabled"} <= mfi_used
    assert mfi_used <= set(payload["main_force_intent"]), mfi_used - set(payload["main_force_intent"])
    assert "daily_wave_pivots" in payload and "wave_meta" in payload
    assert "intent-panel" in HTML and "renderIntent" in APP
    assert "量能推斷停用" in APP
    assert "賺賠比" in APP
    assert "#side.expanded" in CSS and "padding-bottom: 20px" in CSS


def test_polar_lock_and_offset_cap():
    body = CANVAS[CANVAS.index("function scheduleLabels"): CANVAS.index("function levelItems")]
    assert "function labelPole" in CANVAS
    assert "var MAX_GAP = 48" in body
    assert "pole === 'up'" in body and "pole === 'down'" in body
    assert "rq.kind !== 'BOTTOM'" not in body
    assert "[16, 26, 42, 62, 82, 105, 128]" not in body
    assert "rq.hidden = true" in body
    assert "pt.kind === 'BOTTOM' || pt.kind === 'L'" in CANVAS
    assert "function labelRank" in CANVAS
    assert "cands[i].side" in body
    assert "ySide" in body
    assert "LABEL_PAD_TOP = 26" in CANVAS
    assert "LABEL_PAD_BOT = 24" in CANVAS
    assert "innerY0 = price.y0 + LABEL_PAD_TOP" in CANVAS
    assert "innerY1 = price.y1 - LABEL_PAD_BOT" in CANVAS
    assert "t.indexOf('起點')" in CANVAS and "t.indexOf('(0)')" in CANVAS


def test_structure_tri_state_machine():
    body = APP[APP.index("function structureCheck"): APP.index("function renderAction")]
    assert "w.launch_allowed === true" in body
    assert "v.direction === 'bear'" in body
    assert "w.rr_pass_1_5 === false" in body
    assert "if (meta.is_disposition) return 'wait'" in body
    assert "return 'wait'" in body
    assert "li.className = ok === true ? 'ok' : ok === false ? 'bad' : wait ? 'wait' : 'na'" in APP
    assert "#tri-check li.wait" in CSS
    assert "v.match_status === 'confirmed' && w.rr_pass_1_5 === true" not in APP


def test_soft_flags_and_stage_e_copy():
    assert "追高軟提醒：" not in APP
    assert "目標位校準：遠目標已依波動收斂" in APP
    assert "乖離偏高提醒：" in APP
    assert "function emitSoftFlags" in APP
    assert "CLAMP_SOFT" in APP and "BIAS_SOFT" in APP
    assert "階段 E｜處置分盤" in APP
    assert "階段 E｜流動性凍結" in APP
    assert "階段 E｜量薄警訊" in APP
    assert "尚未突破確認：先觀察，不追價" in APP
    assert "啟動條件未具備" not in APP
    assert "第一段風報比" not in APP
    assert "第一段風報比" not in HTML
    assert "cell('賺賠比'" in APP
    assert "wv.status_note === 'disposition_range'" in APP
    assert "opts.subwaveTf" in CANVAS
    assert "subwaveTf: (payload.meta || {}).subwave_tf" in APP
    assert "extra.slice(0, 6)" in CANVAS
    assert "風報比" not in APP
    assert "風報比" not in HTML
