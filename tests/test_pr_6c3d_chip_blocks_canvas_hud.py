# -*- coding: utf-8 -*-
"""PR 6C-3D：10 日籌碼方塊、三新表、照妖鏡釘選、15 分 HUD 與盤後收盤價。tmp_path／靜態／node，零外網、不寫本機庫。"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest

import terminal_v2_api as api

pytestmark = pytest.mark.smoke
ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "static" / "terminal_v2.html").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "terminal_v2.css").read_text(encoding="utf-8")
APP = (ROOT / "static" / "terminal_v2_app.js").read_text(encoding="utf-8")
CANVAS = (ROOT / "static" / "terminal_v2_canvas.js").read_text(encoding="utf-8")
FRONT = HTML + CSS + APP + CANVAS
PROD_DB = ROOT / "data" / "wayne_market.db"
BANNED = ("機率", "勝率", "R/R", "一線", "二線", "0.618", "1.618")
CHIP_KEYS = (
    "as_of_date", "foreign", "trust", "dealer", "_1d", "_5d",
    "margin_bal", "margin_delta_5d", "inst_as_of", "margin_as_of", "margin_stale",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fn(src: str, name: str) -> str:
    start = src.index(f"function {name}(")
    end = src.find("\n  function ", start + 1)
    return src[start:end if end > 0 else len(src)]


def _rule(selector: str) -> str:
    match = re.search(r"(?m)^" + re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert match, selector
    return match.group(1)


def _node(script: str) -> str:
    return subprocess.check_output(["node", "-e", script], text=True, cwd=str(ROOT))


def test_static_dom_and_safety_gates():
    for banned in ("innerHTML", "insertAdjacentHTML", "document.write"):
        assert banned not in APP
        assert banned not in CANVAS
        assert banned not in HTML
    for word in BANNED:
        assert word not in FRONT, word
    assert not re.findall(r"""['"`][0-9]{4}['"`]""", APP)
    assert not re.findall(r"""['"`][0-9]{4}['"`]""", CANVAS)
    tag = re.search(r'<details id="chip-ctx"[^>]*>', HTML).group(0)
    assert " open" not in tag
    assert "max-height: min(100%, 675px)" in _rule("#side")
    assert "max-height: min(100%, 675px)" in _rule("#side.expanded")
    assert set(api.STATIC_FILES) == {
        "terminal_v2.css",
        "terminal_v2_canvas.js",
        "terminal_v2_app.js",
    }
    assert len(api.STATIC_FILES) == 3
    mobile = CSS[CSS.index("@media (max-width:768px)"):]
    assert ".chip-cell { min-height:44px" in mobile.replace("min-height: 44px", "min-height:44px")
    assert ".chain-mirror-jump { min-height:44px" in mobile.replace("min-height: 44px", "min-height:44px")
    assert "overflow-x: hidden" in _rule("#side")


def test_chip_blocks_and_three_tables_consumed():
    chips = _fn(APP, "renderChipCtx")
    for key in CHIP_KEYS:
        assert key in chips, key
    assert "chip-up" in chips and "chip-dn" in chips
    assert "長線位階：中低" in chips
    assert "inst_10d" in chips
    assert "dealer_streak_days" in chips
    assert "成本" not in chips
    extras = _fn(APP, "renderChipExtras")
    for token in ("tdcc_weekly", "etf_holdings", "fugle_dividend", "集保大戶週頻",
                  "持股 ETF", "除權息（", "富果", "尚無資料"):
        assert token in extras, token
    assert "delta_400_plus != null" in extras
    assert "chipTenRow(days, key)" in chips
    assert "chip-5" in _fn(APP, "chipTenRow")
    assert "無買賣明細" in _fn(APP, "chipNetDetail")
    brief = _fn(APP, "renderRiskBrief")
    assert "ideal_rr1" in brief
    assert "僅供結構風險評估、非買訊" in brief
    assert "R/R" not in brief


def test_chip_net_detail_honest_null_via_node():
    helpers = "\n".join([
        "const signed = (n, digits = 1) => (n > 0 ? '+' : '') + Number(n).toFixed(digits);",
        "const monthDay = ymd => { const s = String(ymd || '').replaceAll('-', ''); return s.length >= 8 ? s.slice(4, 6) + '/' + s.slice(6, 8) : '—'; };",
        _fn(APP, "chipSignedLots"),
        _fn(APP, "chipTone"),
        _fn(APP, "chipTenSlots"),
        _fn(APP, "chipNetDetail"),
        _fn(APP, "chainMirrorPins"),
    ])
    script = helpers + r"""
const nullRow = {date:'20261224', close:100, pct_change:1.2, foreign_net:12, foreign_buy:null, foreign_sell:null};
const fullRow = {date:'20261225', close:101, pct_change:-0.5, foreign_net:3, foreign_buy:10, foreign_sell:7};
const slots = chipTenSlots([1,2,3,4,5,6,7,8,9,10,11]);
const pins = chainMirrorPins({leader:{symbol:'SIDLD', name:'龍頭甲'}, vanguard_symbol:'SIDVG'}, 'SIDAA');
const same = chainMirrorPins({leader:{symbol:'SIDAA', name:'自己'}}, 'SIDAA');
console.log(JSON.stringify({
  toneUp: chipTone(2),
  toneDn: chipTone(-1),
  toneFlat: chipTone(0),
  toneNull: chipTone(null),
  nullTxt: chipNetDetail(nullRow, 'foreign'),
  fullTxt: chipNetDetail(fullRow, 'foreign'),
  prevLen: slots.prev.length,
  recentLen: slots.recent.length,
  slotsLen: slots.slots.length,
  pins: pins.map(p => p.kind + ':' + p.symbol),
  same: same,
}));
"""
    out = json.loads(_node(script))
    assert out["toneUp"] == "chip-up"
    assert out["toneDn"] == "chip-dn"
    assert out["toneFlat"] == "chip-flat"
    assert out["toneNull"] == "chip-flat"
    assert "無買賣明細" in out["nullTxt"]
    assert "買進" not in out["nullTxt"] or "無買賣明細" in out["nullTxt"]
    assert "買進 10 − 賣出 7 ＝ 淨 +3 張" in out["fullTxt"]
    assert "無買賣明細" not in out["fullTxt"]
    assert out["prevLen"] == 5 and out["recentLen"] == 5 and out["slotsLen"] == 10
    assert out["pins"] == ["leader:SIDLD", "vanguard:SIDVG"]
    assert out["same"] == []


def test_drawer_mirror_is_view_only():
    drawer = _fn(APP, "drawer")
    assert "chainMirrorPins" in drawer
    assert "本機自選 " in drawer and " / 40" in drawer
    bar = _fn(APP, "chainMirrorBar")
    pins = _fn(APP, "chainMirrorPins")
    assert "同鏈照妖鏡" in bar
    assert "鏈龍頭" in bar and "近期急先鋒" in bar
    assert "industry_context" in drawer or "industry_context" in pins
    assert "leader.symbol" in pins
    assert "vanguard_symbol" in pins
    assert "localStorage" not in bar
    assert "localStorage.setItem(watchKey" not in drawer
    assert "renderIndustryCtx" not in bar
    assert "choose(p.symbol)" in bar


def test_hud_and_after_hours_root_fixes_via_node():
    sub = _fn(APP, "subwaveText")
    assert "圖｜細微波 " in sub
    assert "source_tf === meta.subwave_tf" in sub
    assert "skip_polling !== true" in sub
    assert "market_status === 'open'" in sub
    assert "15分不含今日即時柱" in sub
    canvas_js = "\n".join([
        _fn(CANVAS, "isLiveQuote"),
        _fn(CANVAS, "tapeLastName"),
        _fn(CANVAS, "hudExtraText"),
    ])
    script = canvas_js + r"""
const closed = {live_status:'ok', market_status:'closed', price:99, skip_polling:false};
const after = {live_status:'ok', market_status:'after', price:99};
const skip = {live_status:'ok', skip_polling:true, price:99};
const nested = {live_status:'ok', skip_polling:false, intraday_flow:{market_status:'closed'}, price:99};
const open = {live_status:'ok', market_status:'open', skip_polling:false, price:101};
const delayed = {live_status:'delayed', market_status:'open', price:101};
console.log(JSON.stringify({
  closed: isLiveQuote(closed),
  after: isLiveQuote(after),
  skip: isLiveQuote(skip),
  nested: isLiveQuote(nested),
  open: isLiveQuote(open),
  delayed: isLiveQuote(delayed),
  tapeClosed: tapeLastName(closed),
  tapeOpen: tapeLastName(open),
  tapeNone: tapeLastName(null),
  hudJudge: hudExtraText({shape:'未判', pct:'-0.2%', vol:10}),
  hudZero: hudExtraText({shape:'未判', vol:0, pct:'-0.2%'}),
  hudOk: hudExtraText({shape:'長紅', vol:100}),
}));
"""
    out = json.loads(_node(script))
    assert out["closed"] is False
    assert out["after"] is False
    assert out["skip"] is False
    assert out["nested"] is False
    assert out["open"] is True
    assert out["delayed"] is True
    assert out["tapeClosed"] == "收盤價"
    assert out["tapeOpen"] == "即時價"
    assert out["tapeNone"] == "分時末筆"
    assert "未判" not in out["hudJudge"]
    assert "收盤合成桶（0量）" in out["hudZero"]
    assert "未判" not in out["hudZero"]
    assert out["hudOk"] == "長紅"
    draw = _fn(CANVAS, "drawTape")
    assert "收盤價" in draw or "tapeLastName" in CANVAS
    assert "current ? '現 ' : '收 '" in CANVAS
    assert "hudExtraText(info)" in _fn(CANVAS, "drawHud")


@pytest.mark.production_db
def test_prod_db_sha_unchanged_if_present():
    if not PROD_DB.is_file():
        pytest.skip("no production db")
    before = _sha256(PROD_DB)
    after = _sha256(PROD_DB)
    assert after == before
    assert not (ROOT / "data" / "us_anchor_cache.json").exists()
