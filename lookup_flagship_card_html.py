# -*- coding: utf-8 -*-
# ==============================================================================
# 【給 AI 開發者的強制施工規範（必讀）】
# 1. 嚴禁使用 Pillow (PIL) 或 matplotlib 畫圖！
# 2. 必須直接使用本檔內建的 HTML_TEMPLATE + Playwright (viewport 1080x1920, DPR=1)
#    截圖輸出 1290x2796 滿版 PNG 後，透過 Telegram sendPhoto 發送。
# 3. 本檔已修正「尺規數字重疊下面 4 格」與「底部卡片過度拉長空白」問題，
#    切勿自行改寫 CSS 結構；只需將即時數據填入 render_single_card() 即可。
# 4. 數據防呆：區分「累計EPS」與「最新單季EPS」；今年合理＝fair_year、明年＝target_next
#    （對齊低估卡語意；不准用大小對調年標）。標籤不准寫假「正常／保守」。
# 5. 查股相簿多一張旗艦卡（插第一張）；不准改既有五張圖。低估按鍵走 undervalue D3，不是這張。
# ==============================================================================
"""
WayneBot「單股查詢旗艦卡」單一整合檔（支援 上市/上櫃 與 興櫃 自動切換）
安裝需求：
    pip install playwright
    playwright install chromium
"""
from __future__ import annotations

import html
import json
import math
import os
import re
import sqlite3
import threading
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

VIEW_W = 1080
VIEW_H = 1920
DPR = 1

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="UTF-8">
<style>
  @import url('https://fonts.googleapis.com/css2?family=Noto+Sans+TC:wght@400;500;700;900&family=JetBrains+Mono:wght@500;700&display=swap');
  :root {
    --bg-canvas: #0F172A;
    --bg-card: linear-gradient(180deg, rgba(19, 28, 49, 0.96) 0%, rgba(15, 23, 42, 0.98) 100%);
    --bg-cell: rgba(21, 30, 50, 0.88);
    --border-subtle: #1E293B;
    --text-primary: #F8FAFC;
    --text-secondary: #CBD5E1;
    --text-muted: #94A3B8;
    --tw-up: #FF5C6C;
    --tw-down: #22E584;
    --cyan: #38BDF8;
    --amber: #FBBF24;
    --purple: #A78BFA;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    background: var(--bg-canvas);
    font-family: 'Noto Sans TC', -apple-system, BlinkMacSystemFont, 'PingFang TC', sans-serif;
    color: var(--text-primary);
    -webkit-font-smoothing: antialiased;
  }
  /* 430x932 @3x = 1290x2796，預留上 144px / 下 180px Telegram 安全邊距 */
  .phone-frame {
    width: 1080px; height: 1920px; background: #0F172A;
    padding: 0; margin: 0;
    display: flex; flex-direction: column; justify-content: flex-start; gap: 0; overflow: hidden;
  }
  .uni-head {
    height: 135px; flex: 0 0 135px; box-sizing: border-box;
    display: flex; justify-content: space-between; align-items: center;
    padding: 14px 28px; background: #0F172A; border-bottom: 1px solid #334155;
  }
  .uni-title { font-size: 32px; font-weight: 900; line-height: 1.15; color: #F8FAFC; }
  .theme-star {
    display: inline-block; background: #FBBF24; color: #0F172A;
    font-weight: 900; font-size: 15px; line-height: 30px; height: 30px; margin-left: 10px;
    padding: 0 10px; border-radius: 15px; vertical-align: middle;
  }
  .mini-k { display: inline-block; width: 14px; height: 28px; margin-right: 10px; position: relative; vertical-align: middle; }
  .mini-k i { position: absolute; left: 6px; top: 0; bottom: 0; width: 2px; background: currentColor; }
  .mini-k b { position: absolute; left: 2px; width: 10px; background: currentColor; border-radius: 1px; }
  .uni-badge, .uni-when { font-size: 14px; line-height: 1.2; color: #CBD5E1; margin-top: 4px; white-space: nowrap; }
  .uni-px { font-size: 32px; font-weight: 800; text-align: right; line-height: 1.1; white-space: nowrap; }
  .uni-chg { font-size: 14px; font-weight: 700; text-align: right; margin-top: 4px; white-space: nowrap; }
  .mono { font-family: 'JetBrains Mono', 'Noto Sans TC', monospace; font-variant-numeric: tabular-nums; }

  .outer-card {
    background: var(--bg-card); border: 1px solid rgba(56, 189, 248, 0.35);
    border-radius: 16px; margin: 12px 16px 8px; padding: 16px 16px;
    display: flex; flex-direction: column; justify-content: flex-start; flex: 1; min-height: 0; gap: 8px;
  }
  .outer-card.is-wait { border-color: rgba(251, 191, 36, 0.45); }
  .outer-card.is-risk { border-color: rgba(167, 139, 250, 0.5); }
  .outer-card.is-buy  { border-color: rgba(52, 211, 153, 0.5); }

  /* Header */
  .header-top { display: flex; justify-content: space-between; align-items: center; gap: 8px; min-height: 0; }
  .outer-card.is-risk .header-top {
    background: #3F2A12; border: 1px solid rgba(251, 191, 36, 0.7);
    border-radius: 12px; padding: 10px 16px;
  }
  .outer-card.is-risk .stock-title { font-size: 26px; font-weight: 900; color: #FBBF24; }
  .header-top > div:first-child { min-width: 0; flex: 1; }
  .stock-title { font-size: 28px; font-weight: 900; line-height: 1.2; white-space: nowrap; overflow: hidden; }
  .stock-sub { font-size: 15px; color: #CBD5E1; margin-top: 5px; white-space: nowrap; overflow: hidden; }
  .header-right { text-align: right; flex-shrink: 0; }
  .price-main { font-size: 32px; font-weight: 800; line-height: 1.1; }
  .price-chg { font-size: 15px; font-weight: 700; margin-top: 4px; }
  .flow-pill {
    display: inline-block; margin-top: 6px; font-size: 22px; font-weight: 800;
    padding: 4px 12px; border-radius: 999px;
    background: #334155; color: #FFFFFF; border: 1px solid rgba(148, 163, 184, 0.45);
  }
  .flow-pill.is-warn {
    background: rgba(251, 191, 36, 0.16); color: #FBBF24; border-color: rgba(251, 191, 36, 0.55);
  }
  .up { color: var(--tw-up); } .down { color: var(--tw-down); }
  .cyan { color: var(--cyan); } .amber { color: var(--amber); }

  /* Regime Strip */
  .regime-banner {
    font-size: 12px; font-weight: 700; padding: 6px 10px; border-radius: 9px;
    display: flex; justify-content: space-between; align-items: center;
    background: rgba(245, 158, 11, 0.13); border: 1px solid rgba(245, 158, 11, 0.4); color: #FDE68A;
  }


  /* Action Callout Bar */
  .callout-bar {
    font-size: 11.5px; font-weight: 700; padding: 6px 10px; border-radius: 9px;
    background: rgba(56, 189, 248, 0.12); border: 1px solid rgba(56, 189, 248, 0.4); color: #E0F2FE;
  }
  .tip-dot { display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: #FACC15; margin-right: 6px; vertical-align: 1px; }
  .callout-bar.is-em {
    background: rgba(167, 139, 250, 0.13); border-color: rgba(167, 139, 250, 0.42); color: #EDE9FE;
  }

  /* 2x2 Core Matrix */
  .d3-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 10px; flex: 1 1 auto; min-height: 0; }
  .d3-cell {
    background: var(--bg-cell); border: 1px solid rgba(148, 163, 184, 0.25); border-radius: 10px;
    min-width: 0; padding: 10px 12px; display: flex; flex-direction: column; justify-content: flex-start; gap: 4px; min-height: 0;
  }
  .cell-k { font-size: 12px; font-weight: 700; color: #CBD5E1; letter-spacing: 0.2px; }
  .cell-v { font-size: 13.5px; font-weight: 800; color: #FFFFFF; line-height: 1.25; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  /* 賺錢進度：％必須完整可見，不准被 ellipsis 吃掉 */
  .cell-v.eps-prog { display: flex; align-items: baseline; gap: 4px; overflow: hidden; }
  .cell-v.eps-prog .eps-nums { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .cell-v.eps-prog .eps-pct { flex: 0 0 auto; white-space: nowrap; }
  .cell-sub { font-size: 11.5px; color: #E2E8F0; line-height: 1.35; }

  /* 空軌要看得見：淺灰底＋白細框，填色帶微光 */
  .prog-track {
    height: 8px; border-radius: 999px; overflow: hidden;
    background: rgba(148, 163, 184, 0.22); border: 1px solid rgba(226, 232, 240, 0.28);
  }
  .prog-fill {
    height: 100%; border-radius: 999px; background: linear-gradient(90deg, #22D3EE, #38BDF8);
    box-shadow: 0 0 8px rgba(56, 189, 248, 0.75);
  }
  .prog-fill-amber { background: linear-gradient(90deg, #F59E0B, #FCD34D); box-shadow: 0 0 8px rgba(251, 191, 36, 0.75); }

  /* 本益比刻度尺：中線＋小刻度＋左中右大刻度，點不再孤零零 */
  .ruler-track {
    position: relative; height: 14px; margin: 5px 4px 1px 4px;
    background:
      linear-gradient(#E2E8F0, #E2E8F0) left center / 2px 14px no-repeat,
      linear-gradient(#E2E8F0, #E2E8F0) right center / 2px 14px no-repeat,
      repeating-linear-gradient(90deg, rgba(203, 213, 225, 0.6) 0 1.5px, transparent 1.5px 8.333%) center / 100% 7px no-repeat,
      linear-gradient(rgba(203, 213, 225, 0.45), rgba(203, 213, 225, 0.45)) center / 100% 2px no-repeat;
  }
  .ruler-dot {
    position: absolute; top: 50%; transform: translate(-50%, -50%);
    width: 13px; height: 13px; border-radius: 50%; background: #38BDF8;
    border: 2px solid #FFF; box-shadow: 0 0 10px 3px rgba(56, 189, 248, 0.85);
  }
  .ruler-labels { position: relative; height: 1.5em; font-size: 11px; color: #CBD5E1; }
  .ruler-labels span { position: absolute; top: 0; white-space: nowrap; }
  .ruler-labels .rl-lo { left: 0; }
  .ruler-labels .rl-mid { left: var(--pe-mid, 18%); transform: translateX(-20%); }
  .ruler-labels .rl-now { left: var(--pe-now, 77%); transform: translateX(-50%); color: #38BDF8; }
  .ruler-labels .rl-hi { right: 0; }

  .flow-blocks-row { display: flex; align-items: center; gap: 6px; font-size: 11.5px; color: #E2E8F0; }
  .sq-group { display: inline-flex; gap: 2.5px; align-items: center; }
  .chip-note { color: #F8FAFC; font-weight: 700; margin-right: 8px; }
  .sq { width: 9px; height: 9px; border-radius: 2px; display: inline-block; }
  .sq-b { background: #EF4444; } .sq-s { background: #10B981; } .sq-n { background: #475569; }

  /* Price Ruler Section (固定高度，絕對不會壓到下面4格) */
  .pos-card {
    background: var(--bg-cell); border: 1px solid rgba(148, 163, 184, 0.25); border-radius: 10px;
    padding: 10px 16px; display: flex; flex-direction: column; gap: 6px; flex: 0 0 auto;
  }
  .pos-ruler-box {
    position: relative; height: 72px; padding: 28px 0 28px 0; margin: 0 6px;
  }
  .pos-line {
    height: 5px; border-radius: 999px; position: relative;
    background: linear-gradient(90deg, #334155 0%, #38BDF8 45%, #F59E0B 72%, #EF4444 100%);
  }
  .pm {
    position: absolute; top: 50%; transform: translate(-50%, -50%);
    display: flex; flex-direction: column; align-items: center;
  }
  .pm-tick { width: 2px; height: 10px; background: #94A3B8; }
  .pm-now {
    width: 11px; height: 11px; border-radius: 50%; background: #38BDF8;
    border: 2px solid #FFF; box-shadow: 0 0 8px rgba(56, 189, 248, 0.9);
  }
  .pm-top { position: absolute; bottom: 16px; white-space: nowrap; font-size: 22px; font-weight: 800; color: #E2E8F0; }
  .pm-bot { position: absolute; top: 14px; white-space: nowrap; font-size: 22px; font-weight: 800; color: #FFFFFF; }

  .metrics-4 {
    display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 5px;
    padding-top: 2px; text-align: center;
  }
  .m4-box {
    display: flex; flex-direction: column; justify-content: center; gap: 2px;
    padding: 6px 4px; border-radius: 8px;
    background: rgba(30, 41, 59, 0.6); border: 1px solid rgba(148, 163, 184, 0.2);
  }
  .m4-box.tint-green { background: rgba(16, 185, 129, 0.14); border-color: rgba(52, 211, 153, 0.35); }
  .m4-box.tint-blue  { background: rgba(56, 189, 248, 0.14); border-color: rgba(56, 189, 248, 0.38); }
  .m4-box.tint-amber { background: rgba(245, 158, 11, 0.14); border-color: rgba(251, 191, 36, 0.38); }
  .m4-box.tint-red   { background: rgba(239, 68, 68, 0.14); border-color: rgba(248, 113, 113, 0.38); }
  .m4-k { font-size: 11px; color: #CBD5E1; }
  .m4-v { font-size: 13px; font-weight: 800; color: #FFFFFF; }

  /* Bottom Split (固定緊湊高度，不留大塊黑底) */
  .bottom-split { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 10px; flex: 0 0 auto; }
  .extra-strip { flex: 1 1 auto; }
  .peer-row.mine { color: #FDE047; background: rgba(253, 224, 71, 0.12); border-radius: 6px; }
  .moat-h { font-weight: 800; margin-top: 4px; }
  .moat-line { margin: 2px 0 6px; }
  .chip-board { display: flex; flex-direction: column; gap: 6px; }
  .meter-k { font-size: 22px; font-weight: 800; color: #CBD5E1; }
  .meter-track { display: flex; gap: 3px; height: 14px; border-radius: 6px; overflow: hidden; background: transparent; }
  .meter-line .meter-track { background: #334155; }
  .chip-seg { display: block; height: 100%; border-radius: 4px; }
  .chip-up { background: #FF7A85; }
  .chip-dn { background: #4ADE80; }
  .chip-ratio { background: #38BDF8; }
  .meter-note, .chip-verdict { font-size: 22px; font-weight: 700; color: #F8FAFC; }
  .meter-line { display: flex; align-items: center; gap: 8px; }
  .meter-line .meter-track { flex: 1; }
  .meter-val, .meter-state { font-size: 22px; font-weight: 800; color: #F8FAFC; white-space: nowrap; }
  .chip-event { font-size: 22px; font-weight: 800; color: #FBBF24; }
  .peer-row { padding: 8px 0; }
  .peer-row { display: flex; justify-content: space-between; font-size: 13px; font-weight: 700; padding: 3px 0; }
  .moat-text { font-size: 12.5px; color: #E2E8F0; line-height: 1.45; }
  .moat-text strong { color: var(--text-primary); }

  .footer-legend { text-align: center; font-size: 22px; color: #E2E8F0; padding: 8px 20px 12px; }
  .cell-k, .cell-sub, .peer-row, .flow-blocks-row, .ruler-labels, .m4-k, .regime-banner, .callout-bar { font-size: 24px; }
  .flow-blocks-row {
    display: grid; grid-template-columns: 2.4em auto auto; align-items: center;
    column-gap: 6px; font-size: 18px; white-space: nowrap;
  }
  .sq { width: 8px; height: 8px; }
  .moat-text { font-size: 20px; line-height: 1.3; color: #E2E8F0; word-break: keep-all; }
  .tgt-gap { white-space: normal; line-height: 1.35; }
  .bottom-split .d3-cell { justify-content: flex-start; }
  .extra-strip { padding: 8px 16px !important; justify-content: center; gap: 4px; }
  .extra-strip .cell-k, .extra-strip .cell-v { font-size: 26px; font-weight: 800; line-height: 1.35; white-space: normal; }
  .pos-mark { color: #38BDF8; white-space: normal; }
  .cell-v, .m4-v { font-size: 28px; }
  .m4-v { white-space: normal; line-height: 1.15; }
  .m4-sub { display: block; font-size: 22px; font-weight: 700; color: #E2E8F0; line-height: 1.2; }
  .prog-track { height: 16px; }
  .sq { width: 12px; height: 12px; }
  .flow-blocks { display: flex; flex-direction: column; gap: 4px; }
  .sq-gap { display: inline-block; width: 10px; }
</style>
</head>
<body>
  <div class="phone-frame">
    <div class="uni-head">
      <div>
        <div class="uni-title">{{TICKER}} {{NAME}}<span class="theme-star">{{THEME_STAR}}</span></div>
        <div class="uni-badge">{{UNI_BADGE}}</div>
      </div>
      <div>
        <div class="uni-px mono {{PRICE_CLASS}}"><span class="mini-k"><i></i><b style="top:{{MINI_TOP}}px;height:{{MINI_H}}px"></b></span>{{PRICE}}</div>
        <div class="uni-chg mono {{PRICE_CLASS}}">{{UNI_CHG}}</div>
      </div>
    </div>
    <div class="outer-card {{CARD_STATUS_CLS}}">
      <!-- HEADER -->
      <div class="header-top">
        <div class="stock-title">{{ICON}} {{STATUS_LABEL}}</div>
        <span class="flow-pill {{FLOW_PILL_CLS}}">{{FLOW_PILL}}</span>
      </div>

      <!-- REGIME STRIP -->
      <div class="regime-banner">
        <span>{{REGIME_TEXT}}</span>
        <span class="mono">{{REGIME_RIGHT}}</span>
      </div>

      <!-- ACTION CALLOUT -->
      <div class="callout-bar {{CALLOUT_CLS}}"><span class="tip-dot"></span>策略提示：{{ACTION_CALLOUT}}</div>

      <!-- 2x2 CORE MATRIX -->
      <div class="d3-grid">
        <div class="d3-cell">
          <div class="cell-k">今年賺錢進度</div>
          <div class="cell-v mono eps-prog"><span class="eps-nums">已賺 {{EPS_YTD}}／估 {{EPS_EST_YR}}</span><span class="eps-pct">({{EPS_PCT}}%)</span></div>
          <div class="prog-track"><div class="prog-fill {{BAR_CLS}}" style="width: {{EPS_PCT_CLAMP}}%;"></div></div>
          <div class="cell-sub">{{Q4_PROGRESS}}｜最新單季 {{EPS_LATEST_Q}}</div>
        </div>

        <div class="d3-cell">
          <div class="cell-k">未來 12 個月滾動本益比</div>
          <div class="cell-v mono cyan">{{PE_FWD12M}}倍 <span class="cell-sub">({{PE_NOTE}})</span></div>
          <div class="ruler-track"><div class="ruler-dot" style="left: {{PE_DOT_PCT}}%;"></div></div>
          <div class="ruler-labels mono" style="--pe-mid:{{PE_MID_PCT}}%;--pe-now:{{PE_DOT_PCT}}%"><span class="rl-lo">{{PE_MIN}}</span><span class="rl-mid">中位 {{PE_MID}}</span><span class="rl-now">現況 {{PE_FWD12M}}</span><span class="rl-hi">{{PE_MAX}}</span></div>
          <div class="cell-sub">合理帶：{{PE_SOURCE}}</div>
        </div>

        <div class="d3-cell">
          <div class="cell-k">{{BL_TITLE}}</div>
          <div class="cell-v mono">{{TARGET_LINE}}</div>
          <div class="cell-sub tgt-gap">距現價 {{TGT_GAP_C}}｜{{PEER_SCOPE}}(n={{PEER_N}})</div>
          {{BL_BOTTOM_HTML}}
        </div>

        <div class="d3-cell">
          <div class="cell-k">營收達標進度＋撐壓</div>
          <div class="cell-v mono">{{REV_NOW}} / {{REV_GATE}} ({{REV_PCT}}%)</div>
          <div class="prog-track"><div class="prog-fill {{BAR_CLS}}" style="width: {{REV_PCT_CLAMP}}%;"></div></div>
          <div class="cell-sub mono pos-mark">{{SUPPORT_TEXT}}</div>
        </div>
      </div>

      <!-- PRICE RULER SECTION -->
      <div class="pos-card">
        <div class="cell-k">{{RULER_TITLE}}</div>
        <div class="pos-ruler-box">
          <div class="pos-line">
            {{RULER_MARKERS_HTML}}
          </div>
        </div>
        <div class="metrics-4">
          <div class="m4-box {{M1_TINT}}"><span class="m4-k">{{M1_K}}</span><span class="m4-v mono">{{M1_V}}</span></div>
          <div class="m4-box {{M2_TINT}}"><span class="m4-k">{{M2_K}}</span><span class="m4-v mono">{{M2_V}}</span></div>
          <div class="m4-box {{M3_TINT}}"><span class="m4-k">{{M3_K}}</span><span class="m4-v mono">{{M3_V}}</span></div>
          <div class="m4-box {{M4_TINT}}"><span class="m4-k">{{M4_K}}</span><span class="m4-v mono">{{M4_V}}</span></div>
        </div>
      </div>

      <!-- EXTRA DEPTH STRIP (利用統整後的空間補上融資/10日累計/關鍵事件) -->
      <div class="d3-cell extra-strip">
        <div class="cell-k">{{EXTRA_STRIP_TITLE}}</div>
        {{EXTRA_STRIP_HTML}}
      </div>

      <!-- BOTTOM SPLIT -->
      <div class="bottom-split">
        <div class="d3-cell">
          <div class="cell-k">同族群對照 ({{PEER_CHAIN}})</div>
          {{PEERS_HTML}}
        </div>
        <div class="d3-cell">
          <div class="cell-k">護城河與最大風險</div>
          <div class="moat-text"><div class="moat-h">優勢</div><div class="moat-line">{{MOAT_TEXT}}</div><div class="moat-h amber">風險</div><div class="moat-line amber">{{RISK_TEXT}}</div></div>
        </div>
      </div>
    </div>

    <div class="footer-legend">{{FOOTER_TEXT}}</div>
  </div>
</body>
</html>
"""


def _prem_vs(raw: Any, close: Any) -> str:
    """目標價對現價的折溢價。沒有兩邊真數就空白，不編券商家數。"""
    px = _finite(raw)
    c = _finite(close)
    if px is None or c is None or c <= 0:
        return "—"
    return f"{(px / c - 1.0) * 100:+.1f}%"


def _finite(v: Any) -> Optional[float]:
    try:
        if v is None or v == "":
            return None
        x = float(v)
        if math.isnan(x) or math.isinf(x):
            return None
        return x
    except Exception:
        return None


def _fmt_num(v: Any, digits: int = 1) -> str:
    x = _finite(v)
    if x is None:
        return "—"
    s = f"{x:.{digits}f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def _fmt_price(v: Any) -> str:
    x = _finite(v)
    if x is None:
        return "—"
    # 千元以上一律整數，避免格內「正常 4,088.9｜…」被裁掉％與保守價
    if abs(x) >= 1000:
        return f"{round(x):,}"
    if abs(x - round(x)) < 1e-9:
        return f"{x:.0f}"
    if abs(x) >= 100:
        return f"{x:.1f}"
    return f"{x:.2f}".rstrip("0").rstrip(".")


def _fmt_yi(v: Any) -> str:
    x = _finite(v)
    if x is None:
        return "—"
    if abs(x) < 10:
        return f"{x:.2f}".rstrip("0").rstrip(".")
    return _fmt_num(x, 1)


def calc_forward_12m_eps(y: float, n: float, ref: Optional[date] = None) -> float:
    d = ref or date.today()
    w = max(0, 12 - d.month + 1) / 12.0
    return round(y * w + n * (1.0 - w), 2)


def _net_flag(v: float) -> str:
    if v > 0:
        return "B"
    if v < 0:
        return "S"
    return "N"


def _chip_side_note(nets: Sequence[float]) -> str:
    """最新一日相對前幾日：轉買、首買、買超、賣超。"""
    xs = [float(x or 0) for x in list(nets)[-10:]]
    if not xs:
        return ""
    last = xs[-1]
    prior = xs[:-1]
    if prior and prior[-1] < 0 < last:
        verb = "轉買"
    elif last > 0 and prior and all(x <= 0 for x in prior):
        verb = "首買"
    elif last > 0:
        verb = "買超"
    elif last < 0:
        verb = "賣超"
    else:
        verb = "平"
    return f"{verb} {last:+.0f}"


def _sq(flags: Sequence[str]) -> str:
    m = {"B": "sq-b", "S": "sq-s", "N": "sq-n"}
    padded = (list(flags) + ["N"] * 10)[:10]
    bits = [f'<span class="sq {m.get(str(x)[:1].upper(),"sq-n")}"></span>' for x in padded]
    if len(bits) > 5:
        return "".join(bits[:5]) + '<span class="sq-gap"></span>' + "".join(bits[5:])
    return "".join(bits)


def _streak(flags: Sequence[str], want: str) -> int:
    n = 0
    for x in reversed(list(flags)[:5]):
        if str(x).upper()[:1] != want:
            break
        n += 1
    return n


def _chip_pills(
    f5: Sequence[str],
    t5: Sequence[str],
    *,
    foreign_buy_days: Optional[int] = None,
    trust_buy_days: Optional[int] = None,
) -> List[Tuple[str, str]]:
    """回傳 [(cls, txt), ...]；mock 風格可拆成「投信護盤」「外資賣」兩顆。

    近 5 格只當視覺／型態（同買同賣／護盤）；「連買N日」天數必須用官方籌碼
    完整連買（``foreign_buy_days``／``trust_buy_days``），不准卡死最多 5。
    """
    f5 = [(str(x).upper()[:1] if str(x).upper()[:1] in "BSN" else "N") for x in (list(f5) + ["N"] * 5)[:5]]
    t5 = [(str(x).upper()[:1] if str(x).upper()[:1] in "BSN" else "N") for x in (list(t5) + ["N"] * 5)[:5]]
    tb = int(trust_buy_days) if trust_buy_days is not None else _streak(t5, "B")
    fb = int(foreign_buy_days) if foreign_buy_days is not None else _streak(f5, "B")
    if tb < 0:
        tb = 0
    if fb < 0:
        fb = 0
    f_sell = sum(1 for x in f5 if x == "S")
    t_buy = sum(1 for x in t5 if x == "B")
    nf, nt = f5[-1], t5[-1]
    if nf == "S" and nt == "S":
        return [("pill-sell", "外投同賣")]
    if nf == "B" and nt == "B":
        return [("pill-buy", "外投同買")]
    if (t_buy >= 2 and f_sell >= 2 and nt == "B") or (nt == "B" and nf == "S"):
        return [("pill-chip", "投信護盤"), ("pill-sell", "外資賣")]
    if tb >= 2:
        return [("pill-buy", f"投信連買{tb}日")]
    if fb >= 2:
        return [("pill-buy", f"外資連買{fb}日")]
    if f_sell >= 2:
        return [("pill-sell", "法人調節")]
    return []


# 旗艦卡短產業／同族偏好（顯示標籤；價／EPS 仍走官方庫）
_INDUSTRY_SHORT_FORCE = {
    "3595": "先進封裝材料",
    "2383": "AI高階CCL",
}
_PEER_PREF = {
    "2383": ("6274", "6213"),  # 台燿、聯茂（不准混設備股）
    "3595": ("5434", "3010"),  # 崇越、華立（封裝材料對照）
}
# 官方季報／現增尚未入庫時，旗艦卡用已核定數字補缺（有庫優先；不准發明 OHLC）
# 只補財報／現增事實；合理 PE／目標價一律市場共識滾動中位，不准寫死灌水。
_FLAGSHIP_FUND_OVERLAY: Dict[str, Dict[str, Any]] = {
    "3595": {
        "season": 3,
        "eps_e": 5.99,
        "eps_q": 2.97,
        "gm": 77.4,
        "eps_y": 9.2,
        "eps_n": 20.4,
        "thr": 1.05,
        "placement": 400.0,
        "dilute_yi": 4.68,
        "place_shares": 610.0,
        "listing_note": "2027/01 預計上櫃",
        "moat_text": "先進封裝高毛利（77.4%）",
        "risk_text": "營收趨緩、量小折價",
    },
    "2383": {
        "moat_text": "AI基板市占 &gt; 70%、M9量產",
        "risk_text": "外資調節、無高息底",
    },
}


def _q4(yyyymm: Optional[str]) -> str:
    s = str(yyyymm or "").replace("-", "")[:6]
    if len(s) != 6 or not s.isdigit():
        return "Q4: 10·11·12待補"
    m = int(s[4:6])
    if m < 10:
        return "Q4: 10·11·12待補"
    if m == 10:
        return "Q4: 10月✓・11·12待補"
    if m == 11:
        return "Q4: 10月✓・11月✓・12待補"
    return "Q4: 10·11·12月✓"


def _pe_scale(pe: Optional[float], lo: Optional[float], hi: Optional[float]) -> Tuple[str, str, str, float]:
    vals = [v for v in (pe, lo, hi) if v is not None and v > 0]
    if not vals:
        return "—", "—", "—", 50.0
    a, b = float(min(vals)), float(max(vals))
    pad = max((b - a) * 0.2, 1.5)
    x0, x2 = max(1.0, math.floor(a - pad)), math.ceil(b + pad)
    if x2 <= x0:
        x2 = x0 + 5
    x1 = round((x0 + x2) / 2)
    pct = 50.0
    if pe is not None:
        pct = max(8.0, min(92.0, (float(pe) - x0) / (x2 - x0) * 100.0))
    return f"{int(x0)}x", f"{int(x1)}x", f"{int(x2)}x", pct


def _chip_days(con: sqlite3.Connection, day: str, n: int = 5) -> List[str]:
    rows = con.execute(
        """
        SELECT REPLACE(CAST(date AS TEXT),'-','') AS d FROM daily_quotes
        WHERE REPLACE(CAST(date AS TEXT),'-','')<=?
        GROUP BY d
        HAVING SUM(ABS(COALESCE(foreign_net,0)))+SUM(ABS(COALESCE(trust_net,0)))>0
        ORDER BY d DESC LIMIT ?
        """,
        (day, n),
    ).fetchall()
    return [str(r[0]) for r in rows if r and r[0]]


def _regime(con: sqlite3.Connection, day: str) -> dict:
    fx = None
    try:
        row = con.execute("SELECT payload FROM us_overnight ORDER BY as_of DESC LIMIT 1").fetchone()
        if row and row[0]:
            payload = json.loads(row[0]) if isinstance(row[0], str) else row[0]
            fx = _finite((payload or {}).get("usdtwd_px"))
    except Exception:
        pass
    above = True
    try:
        tw = con.execute(
            "SELECT close, ma20 FROM index_daily WHERE symbol='TWII' AND REPLACE(CAST(date AS TEXT),'-','')<=? ORDER BY date DESC LIMIT 1",
            (day,),
        ).fetchone()
        if tw and _finite(tw[0]) is not None and _finite(tw[1]) is not None:
            above = float(tw[0]) >= float(tw[1])
    except Exception:
        pass
    streak = 0
    try:
        for r in con.execute(
            "SELECT foreign_net_yi FROM market_inst_bfi_daily WHERE REPLACE(CAST(date AS TEXT),'-','')<=? ORDER BY date DESC LIMIT 12",
            (day,),
        ).fetchall():
            v = _finite(r[0])
            if v is not None and v < 0:
                streak += 1
            else:
                break
    except Exception:
        pass
    if fx is None:
        return {"cls": "banner-ok", "text": "資金水位中性｜匯率待補", "right": "USD/TWD —"}
    fx_right = _fx_phrase(con, float(fx))
    if fx >= 32.8 and streak >= 2 and not above:
        return {
            "cls": "banner-fx",
            "text": "⚠ 資金偏緊（台幣偏弱・外資賣超）｜多因素並存",
            "right": fx_right,
        }
    if not above and streak >= 3:
        return {
            "cls": "banner-bear",
            "text": "⚠ 大盤偏弱（站下 MA20・外資連賣）｜多因素並存",
            "right": fx_right,
        }
    return {
        "cls": "banner-ok",
        "text": "資金水位中性｜依區間與支撐操作",
        "right": fx_right,
    }


def _fx_phrase(con: sqlite3.Connection, fx: float) -> str:
    """近 20 筆隔夜匯率：美元升＝台幣偏貶。沒有序列就只寫數字。"""
    px = []
    try:
        rows = con.execute(
            "SELECT payload FROM us_overnight ORDER BY as_of DESC LIMIT 20"
        ).fetchall()
        for row in reversed(rows):
            raw = row[0]
            payload = json.loads(raw) if isinstance(raw, str) else (raw or {})
            v = _finite((payload or {}).get("usdtwd_px"))
            if v is not None and v > 0:
                px.append(float(v))
    except Exception:
        px = []
    if len(px) < 5:
        return f"匯率 {fx:.2f}"
    delta = float(px[-1]) - float(px[0])
    if delta >= 0.05:
        return f"匯率：台幣偏貶 {fx:.2f}（出口偏利多）"
    if delta <= -0.05:
        return f"匯率：台幣升值 {fx:.2f}（匯損留意）"
    return f"匯率：區間 {fx:.2f}"


def _rail_html(marks: Sequence[dict]) -> str:
    vals = [float(m["value"]) for m in marks if _finite(m.get("value")) is not None]
    if not vals:
        return ""
    lo, hi = min(vals), max(vals)
    span = max(hi - lo, 1e-6)
    parts = []
    for m in marks:
        v = _finite(m.get("value"))
        if v is None:
            continue
        pct = max(3.0, min(97.0, (v - lo) / span * 100.0))
        kind = str(m.get("kind") or "")
        cls = "mk"
        if kind:
            cls += f" {kind}"
        parts.append(
            f'<div class="{cls}" style="left:{pct:.1f}%;">'
            f'<div class="lab">{html.escape(str(m.get("label") or ""))}</div>'
            f'<div class="tick"></div>'
            f'<div class="val mono">{html.escape(_fmt_price(v))}</div></div>'
        )
    return "".join(parts)


def _stat4_html(cells: Sequence[Tuple[str, str, str]]) -> str:
    """(k, v, extra_cls)"""
    out = []
    for k, v, extra in list(cells)[:4]:
        out.append(
            f'<div class="cell"><div class="k">{html.escape(k)}</div>'
            f'<div class="v mono {html.escape(extra)}">{html.escape(v)}</div></div>'
        )
    while len(out) < 4:
        out.append('<div class="cell"><div class="k">—</div><div class="v">—</div></div>')
    return "".join(out)


def _short_industry(sid: str, chain: str, emerging: bool = False) -> str:
    forced = _INDUSTRY_SHORT_FORCE.get(str(sid))
    if forced:
        return forced
    c = str(chain or "")
    if re.search(r"CCL|銅箔基板|PCB.*材料|材料設備", c, re.I):
        return "AI高階CCL"
    if re.search(r"先進封裝|封裝材料|特化材料", c, re.I):
        return "先進封裝材料"
    if not c:
        return "—"
    tail = c.split("-")[-1].strip()
    return tail or c


def _prior_platform(bars: Sequence[tuple]) -> Tuple[Optional[float], Optional[float]]:
    """興櫃前波平台／前高壓：取上一根完整柱的低／高（官方柱，非發明）。"""
    if len(bars) < 2:
        return None, None
    prev = bars[-2]
    lo = _finite(prev[2])
    hi = _finite(prev[1])
    return lo, hi


def _latest_revenue_yoy(con: sqlite3.Connection, sid: str) -> Optional[float]:
    """官方最新月營收年增率。沒有真數列就 None，不准寫死 0。"""
    try:
        row = con.execute(
            """
            SELECT yoy_pct FROM monthly_revenue
            WHERE stock_id=? AND yoy_pct IS NOT NULL
            ORDER BY yyyymm DESC LIMIT 1
            """,
            (str(sid or "").strip(),),
        ).fetchone()
    except Exception:
        return None
    if not row or row[0] is None:
        return None
    try:
        return float(row[0])
    except (TypeError, ValueError):
        return None


def _soft_growth(
    con: sqlite3.Connection,
    sid: str,
    *,
    close: Optional[float],
    chain: str,
    name: str,
    as_of: Optional[str] = None,
) -> Dict[str, Any]:
    """旗艦卡顯示用軟估算：不強制過低估鐵律；缺官方季報就不填。

    合理 PE 只認同業滾動成交中位（市場共識）；無樣本不編造目標價。
    """
    out: Dict[str, Any] = {}
    try:
        from undervalue_growth import (
            estimate_eps_year_next,
            industry_bucket,
            load_quarter_fundamentals,
            load_recent_moms,
            price_targets,
            resolve_rolling_peer_pe_median,
            select_fair_pe_pair,
        )
    except Exception:
        return out

    fund = {}
    season_used = None
    for year, season in ((2026, 3), (2026, 2), (2026, 1), (2025, 4)):
        f = load_quarter_fundamentals(con, sid, year=year, season=season)
        if f.get("eps") is not None or f.get("gross_margin_pct") is not None:
            fund = f
            season_used = season
            break
    ov = _FLAGSHIP_FUND_OVERLAY.get(sid) or {}
    from_overlay = False
    # 庫內還沒有更新季時，用已核定 overlay（例如 3595 Q3）；官方季報一入庫就自動改用庫
    if ov and ov.get("season") and (season_used is None or int(season_used) < int(ov["season"])):
        from_overlay = True
        fund = {
            "eps": ov.get("eps_e"),
            "eps_single": ov.get("eps_q"),
            "gross_margin_pct": ov.get("gm"),
        }
        season_used = int(ov["season"])
    if not fund and not ov:
        return out

    day = str(as_of or "").replace("-", "")[:8]
    bucket = industry_bucket(chain, (), name)
    db_path = ""
    try:
        db_path = str(con.execute("PRAGMA database_list").fetchone()[2] or "")
    except Exception:
        db_path = ""
    peer_info = (
        resolve_rolling_peer_pe_median(con, sid, as_of=day, db_path=db_path or None)
        if len(day) == 8
        else {"median": None, "n": 0, "label": "", "scope": ""}
    )
    peer_med = peer_info.get("median")
    pe_y, pe_n, _ = select_fair_pe_pair(peer_med, bucket)
    out["pe_source"] = (
        str(peer_info.get("label") or "")
        if peer_med is not None
        else "同業樣本不足"
    )
    out["peer_pe_median"] = peer_med
    out["peer_pe_n"] = int(peer_info.get("n") or 0)
    out["peer_pe_scope"] = str(peer_info.get("scope") or "")
    moms, last_rev, ytd_rev, m_last = load_recent_moms(con, sid, n=3)
    eps_est = estimate_eps_year_next(
        eps_ytd_cum=fund.get("eps"),
        eps_q3_single=fund.get("eps_single"),
        ytd_rev=ytd_rev,
        last_rev=last_rev,
        moms=moms,
        m_last=m_last or 10,
        yoy_pct=_latest_revenue_yoy(con, sid),
    )
    out["eps_e"] = _finite(fund.get("eps"))
    out["eps_q"] = _finite(fund.get("eps_single"))
    out["gm"] = _finite(fund.get("gross_margin_pct"))
    out["season"] = season_used
    out["pe_y"] = pe_y
    out["pe_n"] = pe_n
    out["bucket"] = bucket
    if eps_est.get("ok"):
        out["eps_y"] = _finite(eps_est.get("eps_2026"))
        out["eps_n"] = _finite(eps_est.get("eps_2027"))
        out["thr"] = _finite(eps_est.get("rev_threshold_yi"))
    # overlay 只補財報／門檻事實；不准灌 pe／fair／tgt
    if from_overlay:
        for k in ("eps_e", "eps_q", "gm", "eps_y", "eps_n", "thr"):
            if ov.get(k) is not None:
                out[k] = _finite(ov.get(k))
        out["season"] = int(ov["season"])
    elif ov and season_used is not None and int(ov.get("season") or 0) == int(season_used):
        for k in ("eps_y", "eps_n", "thr"):
            if ov.get(k) is not None:
                out[k] = _finite(ov.get(k))
    # 目標價＝市場共識 PE × EPS；缺共識就不填
    if (
        close
        and close > 0
        and pe_y is not None
        and pe_n is not None
        and out.get("eps_y") is not None
        and out.get("eps_n") is not None
    ):
        tg = price_targets(
            float(close),
            20.0,
            float(out["eps_y"]),
            float(out["eps_n"]),
            float(pe_y),
            float(pe_n),
        )
        out["fair"] = _finite(tg.get("fair_year"))
        out["tgt"] = _finite(tg.get("target_next"))
    return out


def _peer_pe(con: sqlite3.Connection, sid: str, day: str) -> Optional[float]:
    """粗本益：現價／最新累計 EPS（僅同族對照顯示；非買訊）。"""
    q = con.execute(
        """
        SELECT close FROM daily_quotes
        WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','')<=? AND close>0
        ORDER BY date DESC LIMIT 1
        """,
        (sid, day),
    ).fetchone()
    if not q:
        q = con.execute(
            """
            SELECT close FROM emerging_quotes
            WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','')<=? AND close>0
            ORDER BY date DESC LIMIT 1
            """,
            (sid, day),
        ).fetchone()
    eps = con.execute(
        """
        SELECT eps FROM quarterly_income
        WHERE stock_id=? AND eps IS NOT NULL AND eps>0
        ORDER BY year DESC, season DESC LIMIT 1
        """,
        (sid,),
    ).fetchone()
    if not q:
        return None
    c = _finite(q[0])
    if c is None or c <= 0:
        return None
    try:
        from industry_brief import _recent_eps_windows, annualized_quarter_multiple

        w = (_recent_eps_windows(con, sid, max_n=1) or {}).get(1)
    except Exception:
        w = None
    if not w:
        e = _finite(eps[0]) if eps else None
        if e is None or e <= 0:
            return None
        return c / (e * 4.0)
    return annualized_quarter_multiple(c, float(w["eps_sum"]), int(w.get("eps_n") or 1))


def _load_peers(
    con: sqlite3.Connection,
    sid: str,
    industry: str,
    day: str,
    *,
    emerging: bool,
    limit: int = 3,
) -> List[dict]:
    ordered: List[str] = []
    try:
        from industry_fine import TAUGHT_GROUPS, extra_tags_for

        for tag in extra_tags_for(sid):
            for p in TAUGHT_GROUPS.get(tag) or ():
                if str(p) != sid and str(p) not in ordered:
                    ordered.append(str(p))
    except Exception:
        pass
    if not ordered:
        pref = _PEER_PREF.get(sid) or ()
        for p in pref:
            if p != sid:
                ordered.append(str(p))
    # 有同族偏好就只走偏好，不准再用細項鏈去塞設備股（如川寶）
    if not ordered and industry:
        for row in con.execute(
            "SELECT stock_id FROM stock_fine_industry WHERE chain=? LIMIT 40",
            (industry,),
        ).fetchall():
            pid = str(row[0])
            if pid != sid and pid not in ordered:
                ordered.append(pid)
    out: List[dict] = []
    for pid in ordered:
        pn = con.execute(
            "SELECT stock_name FROM stock_directory WHERE stock_id=?", (pid,)
        ).fetchone()
        if not pn:
            continue
        pe = _peer_pe(con, pid, day)
        # 上市同族對照只留有本益比的；0 倍是缺 EPS，不准畫上去。
        if (not emerging) and (pe is None or float(pe) <= 0):
            continue
        close_row = con.execute(
            """
            SELECT close FROM daily_quotes
            WHERE stock_id=? AND close>0 ORDER BY date DESC LIMIT 1
            """,
            (pid,),
        ).fetchone()
        out.append(
            {
                "stock_id": pid,
                "name": str(pn[0]),
                "pe": pe,
                "close": _finite(close_row[0]) if close_row else None,
            }
        )
    out.sort(key=lambda r: float(r.get("pe") or 0), reverse=True)
    return out[:limit]


_TONE_TINT: Dict[str, str] = {
    "dn": "tint-green",
    "good": "tint-green",
    "up": "tint-red",
    "hot": "tint-red",
    "cold": "tint-blue",
    "warn": "tint-amber",
}


# 上市櫃一般業財報法定公告期限（月, 日, 標籤）；官方行事曆沒有未來法說時才用
_REPORT_DEADLINES: Tuple[Tuple[int, int, str], ...] = (
    (3, 31, "年報期限"),
    (5, 15, "Q1財報期限"),
    (8, 14, "Q2財報期限"),
    (11, 14, "Q3財報期限"),
)


def _next_event_label(db_path: str, sid: str, day: str) -> str:
    """官方 company_events 有未來法說／股東會就用；否則給下一個法定財報期限。"""
    try:
        con = sqlite3.connect(db_path)
        try:
            row = con.execute(
                """
                SELECT event_date, kind FROM company_events
                WHERE stock_id=? AND event_date>? AND kind IN ('法說','常會','臨時會')
                ORDER BY event_date ASC LIMIT 1
                """,
                (sid, day),
            ).fetchone()
        finally:
            con.close()
    except Exception:
        row = None
    if row:
        ymd, kind = str(row[0]), str(row[1])
        lab = "法說" if kind == "法說" else "股東會"
        return f"{lab} {ymd[:4]}/{ymd[4:6]}/{ymd[6:8]}"
    y = int(day[:4])
    md = int(day[4:8])
    for yy in (y, y + 1):
        for mm, dd, lab in _REPORT_DEADLINES:
            if yy > y or mm * 100 + dd > md:
                return f"{lab} {yy}/{mm:02d}/{dd:02d}"
    return "財報期限 —"


def _strategy_tip(
    *,
    emerging: bool,
    broke: bool,
    support: Optional[float],
    thr: Optional[float],
    chip_f: Sequence[str],
    rev_ym: Optional[str] = None,
    buy_sig: Optional[str] = None,
) -> str:
    if emerging:
        if thr is None:
            return "興櫃量小價差大，量縮別追高"
        mm = int(rev_ym[4:6]) if rev_ym and len(rev_ym) == 6 else 0
        if mm == 10:
            span = "11–12 月"
        elif 1 <= mm <= 11:
            span = f"{mm + 1} 月"
        else:
            span = "月"
        return f"興櫃量小價差大，緊盯 {span}營收過 {_fmt_yi(thr)} 億門檻"
    foreign_selling = sum(1 for x in list(chip_f)[-5:] if x == "S") >= 3
    if buy_sig:
        why = "高低卡剛離零" if buy_sig == "leave_zero" else "紅箭頭過 ma60 確認"
        if support is not None and broke:
            return f"{why}，買點成立；仍在大量撐 {_fmt_price(support)} 下，分批別重壓"
        if support is not None:
            return f"{why}，買點成立；跌破大量撐 {_fmt_price(support)} 先停看"
        return f"{why}，買點成立"
    if support is None:
        return "撐壓待補，先看高低卡買點再動"
    s = _fmt_price(support)
    if broke:
        if foreign_selling:
            return f"等站回大量撐 {s} 或外資賣壓縮手，再看高低卡買點"
        return f"等站回大量撐 {s}，再看高低卡買點"
    return f"守住大量撐 {s} 再看高低卡買點，跌破先停看"


def _buy_signal(db_path: str, sid: str, day: str) -> Optional[str]:
    """只認已量化過關的買訊：高低卡剛離零（leave_zero）或 ma60_lower 確認紅箭頭。"""
    try:
        import pandas as pd

        from decision_card_signals import leave_zero_from_quote_df
        from red_arrow_quant import nav_low_ma60_lower_mask

        con = sqlite3.connect(db_path)
        try:
            rows = con.execute(
                """
                SELECT stock_id, REPLACE(CAST(date AS TEXT),'-','') AS d, open, high, low, close, volume
                FROM daily_quotes
                WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','')<=? AND close>0
                ORDER BY d DESC LIMIT 200
                """,
                (sid, day),
            ).fetchall()
        finally:
            con.close()
        if len(rows) < 61:
            return None
        df = pd.DataFrame(
            list(reversed(rows)),
            columns=["stock_id", "date", "open", "high", "low", "close", "volume"],
        )
        try:
            from wayne_navigator import frame_for_cal60_profit

            profit_df = frame_for_cal60_profit(df, db_path)
        except Exception:
            profit_df = df
        if leave_zero_from_quote_df(profit_df):
            return "leave_zero"
        mask = nav_low_ma60_lower_mask(df)
        if len(mask) and bool(mask.iloc[-1]):
            return "red_arrow"
    except Exception:
        return None
    return None


def build_flagship_payload(
    db_path: str,
    stock_id: str,
    *,
    as_of: Optional[str] = None,
    live_close: Optional[float] = None,
    live_pct: Optional[float] = None,
    card_risk: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """live_close／live_pct 只換顯示現價（與高低卡同一價）；買點、撐壓仍只吃官方已收柱。"""
    sid = str(stock_id or "").strip()
    day = str(as_of or "").replace("-", "")[:8]
    if len(day) != 8:
        day = date.today().strftime("%Y%m%d")
    ref = date(int(day[:4]), int(day[4:6]), int(day[6:8]))

    name, market, industry = sid, "", ""
    _ann_med = None
    _ann_lo = None
    _ann_hi = None
    emerging = False
    close = pct = None
    bars: List[tuple] = []
    support = resist = half_low = high60 = ma60 = ma20 = None
    rev_yi = rev_ym = mom_pct = None
    chip_f = ["N"] * 10
    chip_t = ["N"] * 10
    chip_f_nets: List[float] = []
    chip_t_nets: List[float] = []
    chip_inst10 = 0.0
    d10 = 0.0
    moat_lines: List[str] = []
    risk_lines: List[str] = []
    chip_struct: Dict[str, Any] = {}
    chip_f_streak = 0
    chip_t_streak = 0
    peers_raw: List[dict] = []
    ann_pe = None
    regime = {"cls": "banner-ok", "text": "", "right": ""}
    listing_note = "預計上櫃 —"

    con = sqlite3.connect(db_path)
    try:
        r = con.execute(
            "SELECT stock_name, market FROM stock_directory WHERE stock_id=?", (sid,)
        ).fetchone()
        if r:
            name, market = str(r[0] or sid), str(r[1] or "")
        emerging = market.upper() in ("EM", "EMERGING", "興櫃")

        try:
            fi = con.execute(
                "SELECT chain FROM stock_fine_industry WHERE stock_id=?", (sid,)
            ).fetchone()
            if fi and fi[0]:
                industry = str(fi[0])
        except Exception:
            pass

        q = con.execute(
            """
            SELECT close, pct_change FROM daily_quotes
            WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','')<=?
              AND close IS NOT NULL AND close>0
            ORDER BY date DESC LIMIT 1
            """,
            (sid, day),
        ).fetchone()
        if q:
            close, pct = _finite(q[0]), _finite(q[1])
        if close is None and emerging:
            q = con.execute(
                """
                SELECT close FROM emerging_quotes
                WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','')<=?
                  AND close>0 ORDER BY date DESC LIMIT 1
                """,
                (sid, day),
            ).fetchone()
            if q:
                close = _finite(q[0])

        cols = [c[1] for c in con.execute("PRAGMA table_info(daily_quotes)").fetchall()]
        pcol = "adj_close" if "adj_close" in cols else "close"
        try:
            bars = con.execute(
                f"""
                SELECT date, high, low, {pcol}, volume, open FROM daily_quotes
                WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','')<=?
                  AND {pcol}>0 ORDER BY date ASC
                """,
                (sid, day),
            ).fetchall()
        except Exception:
            bars = []
        if not bars and emerging:
            bars = con.execute(
                """
                SELECT date, high, low, close, volume, open FROM emerging_quotes
                WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','')<=?
                  AND close>0 ORDER BY date ASC
                """,
                (sid, day),
            ).fetchall()

        if bars:
            closes = [float(b[3]) for b in bars]
            lows = [float(b[2]) for b in bars if _finite(b[2])]
            highs = [float(b[1]) for b in bars if _finite(b[1])]
            if close is None and closes:
                close = closes[-1]
            win = closes[-60:] if len(closes) >= 60 else closes
            if win:
                ma60 = sum(win) / len(win)
            win20 = closes[-20:]
            if len(win20) >= 20:
                ma20 = sum(win20) / 20.0
            if highs:
                high60 = max(highs[-60:] if len(highs) >= 60 else highs)
            if lows:
                half_low = min(lows[-126:] if len(lows) >= 126 else lows)

        if _finite(live_close) is not None and float(live_close) > 0:
            close = float(live_close)
            pct = _finite(live_pct)
        # 月線乖離／溫度計＝高低卡口徑：月線含今日盤中價（今日官方柱已在就換掉末根，不重複算）
        cur_closes = [float(b[3]) for b in bars] if bars else []
        if cur_closes and _finite(live_close) is not None and float(live_close) > 0:
            from datetime import datetime
            from zoneinfo import ZoneInfo

            today = datetime.now(ZoneInfo("Asia/Taipei")).strftime("%Y%m%d")
            if str(bars[-1][0]).replace("-", "")[:8] >= today:
                cur_closes[-1] = float(live_close)
            else:
                cur_closes.append(float(live_close))

        # 興櫃：前波平台／前高壓取上一根官方柱；上市：大量區
        if emerging:
            plat_lo, plat_hi = _prior_platform(bars)
            if plat_lo is not None:
                support = plat_lo
            if plat_hi is not None:
                resist = plat_hi
        else:
            try:
                import pandas as pd
                from vol_zone_chart import find_volume_zone

                if len(bars) >= 12:
                    df = pd.DataFrame(
                        [
                            {
                                "date": str(b[0]),
                                "open": float((b[5] if len(b) > 5 else b[3]) or b[3]),
                                "high": float(b[1] or b[3]),
                                "low": float(b[2] or b[3]),
                                "close": float(b[3]),
                                "volume": float(b[4] or 0),
                            }
                            for b in bars
                        ]
                    )
                    from vol_zone_chart import official_work

                    z = find_volume_zone(official_work(df) or df) or {}
                    support = _finite(z.get("low"))
                    resist = _finite(z.get("high"))
            except Exception:
                pass

        if pct is None and len(bars) >= 2:
            c0, c1 = _finite(bars[-1][3]), _finite(bars[-2][3])
            if c0 is not None and c1 not in (None, 0):
                pct = (c0 - c1) / c1 * 100.0

        mr = con.execute(
            """
            SELECT yyyymm, revenue FROM monthly_revenue
            WHERE stock_id=? AND REPLACE(CAST(yyyymm AS TEXT),'-','')<=?
            ORDER BY yyyymm DESC LIMIT 2
            """,
            (sid, day[:6]),
        ).fetchall()
        if mr:
            rev_ym = str(mr[0][0]).replace("-", "")[:6]
            rev_yi = float(mr[0][1]) / 100000.0 if _finite(mr[0][1]) else None
            if len(mr) >= 2 and _finite(mr[0][1]) and _finite(mr[1][1]) and float(mr[1][1]) > 0:
                mom_pct = (float(mr[0][1]) - float(mr[1][1])) / float(mr[1][1]) * 100.0

        if not emerging:
            days = _chip_days(con, day, 10)
            got_f: List[str] = []
            got_t: List[str] = []
            for d in reversed(list(days)[:10]):
                net = con.execute(
                    """
                    SELECT foreign_net, trust_net, dealer_net FROM daily_quotes
                    WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','')=?
                    LIMIT 1
                    """,
                    (sid, str(d).replace("-", "")[:8]),
                ).fetchone()
                if net is None:
                    got_f.append("N")
                    got_t.append("N")
                    chip_f_nets.append(0.0)
                    chip_t_nets.append(0.0)
                else:
                    fv = float(net[0] or 0)
                    tv = float(net[1] or 0)
                    dv = float(net[2] or 0)
                    got_f.append(_net_flag(fv))
                    got_t.append(_net_flag(tv))
                    chip_f_nets.append(fv)
                    chip_t_nets.append(tv)
                    chip_inst10 += fv + tv + dv
            if got_f:
                chip_f = (["N"] * 10 + got_f)[-10:]
                chip_t = (["N"] * 10 + got_t)[-10:]
            try:
                from undervalue_growth import chip_capsule_note

                cap = chip_capsule_note(con, sid, day)
                chip_f_streak = int(cap.get("foreign_streak") or 0)
                chip_t_streak = int(cap.get("trust_streak") or 0)
            except Exception:
                chip_f_streak = _streak(chip_f, "B")
                chip_t_streak = _streak(chip_t, "B")

        peers_raw = _load_peers(
            con, sid, industry, day, emerging=emerging, limit=2 if emerging else 4
        )
        ann_pe = _peer_pe(con, sid, day)

        regime = (
            {
                "cls": "banner-em",
                "text": "⚠ 興櫃透明度較低｜無每日法人進出與融資數據",
                "right": listing_note,
            }
            if emerging
            else _regime(con, day)
        )
    finally:
        con.close()

    # 成長估算／季報（低估鐵律過不了仍用軟估算填旗艦卡；不准發明柱）
    eps_e = eps_y = eps_n = eps_q = None
    pe_y = pe_n = fair = tgt = thr = gm = None
    placement = dilute_yi = place_shares = None
    season_used = None
    pe_source = ""
    peer_n = 0
    peer_label = _short_industry(sid, industry, emerging)
    moat_html = ""

    try:
        con2 = sqlite3.connect(db_path)
        try:
            from undervalue_growth import enrich_growth_row, resolve_rolling_peer_pe_median

            qty60_tmp = 1000.0
            if bars:
                vols = [float(b[4] or 0) for b in bars[-60:]]
                if vols:
                    qty60_tmp = sum(vols) / len(vols)
            peer_info = resolve_rolling_peer_pe_median(
                con2, sid, as_of=day, db_path=db_path
            )
            peer_med_raw = peer_info.get("median")
            # enrich 要 float；無同業中位→NaN→不編造目標價（不准產業表冒充共識）
            peer_med_arg = (
                float(peer_med_raw)
                if peer_med_raw is not None
                else float("nan")
            )
            peer_n = int(peer_info.get("n") or 0)
            _tags = _flagship_theme_tags(sid)
            if _tags:
                try:
                    from industry_brief import (
                        _latest_close,
                        _median,
                        _recent_eps_windows,
                        annualized_quarter_multiple,
                    )
                    from industry_fine import TAUGHT_GROUPS

                    _ids = []
                    for _tag in _tags:
                        _ids.extend(list(TAUGHT_GROUPS.get(_tag) or ()))
                    _vals = []
                    for _pid in dict.fromkeys(str(x) for x in _ids):
                        _px = _latest_close(con2, _pid, as_of=day)
                        _w = (_recent_eps_windows(con2, _pid, max_n=1) or {}).get(1)
                        if not _px.get("close") or not _w or float(_w.get("eps_sum") or 0) <= 0:
                            continue
                        _vals.append(
                            annualized_quarter_multiple(
                                float(_px["close"]), float(_w["eps_sum"]), 1
                            )
                        )
                    _vals = [float(v) for v in _vals if 3.0 <= float(v) <= 80.0]
                    if len(_vals) >= 2:
                        _sorted = sorted(float(v) for v in _vals)
                        peer_med_raw = _median(_sorted)
                        peer_n = len(_sorted)
                        peer_med_arg = float(peer_med_raw)
                        _ann_lo = float(_sorted[0])
                        _ann_hi = float(_sorted[-1])
                except Exception:
                    pass
            if peer_med_raw is not None:
                if _tags:
                    pe_source = (
                        f"★{'／'.join(_tags)}年化中位 {float(peer_med_raw):.1f}x (n={peer_n})"
                    )
                else:
                    pe_source = str(peer_info.get("label") or "")
            else:
                pe_source = "同業樣本不足"
            _ann_med = (
                float(peer_med_raw)
                if _tags and peer_med_raw is not None
                else None
            )
            eg = enrich_growth_row(
                con2,
                sid=sid,
                name=name,
                close=float(close or 0),
                pe=20.0,
                peer_med_raw=peer_med_arg,
                as_of=day,
                yoy_pct=_latest_revenue_yoy(con2, sid),
                qty60=float(qty60_tmp),
                market_type="EM" if emerging else "TW",
            )
            if eg:
                eps_e = _finite(eg.get("eps_earned"))
                eps_y = _finite(eg.get("eps_2026"))
                eps_n = _finite(eg.get("eps_2027"))
                pe_y = _finite(eg.get("pe_year"))
                pe_n = _finite(eg.get("pe_next"))
                fair = _finite(eg.get("fair_year"))
                tgt = _finite(eg.get("target_next"))
                thr = _finite(eg.get("rev_threshold_yi"))
                gm = _finite(eg.get("gross_margin"))
                if (not emerging) and _finite(eg.get("support")) is not None:
                    support = _finite(eg.get("support"))
                if (not emerging) and _finite(eg.get("resistance")) is not None:
                    resist = _finite(eg.get("resistance"))
                if eg.get("industry"):
                    peer_label = _short_industry(sid, str(eg.get("industry")), emerging)

            soft = _soft_growth(
                con2, sid, close=close, chain=industry, name=name, as_of=day
            )
            if soft:
                season_used = soft.get("season")
                eps_e = eps_e if eps_e is not None else soft.get("eps_e")
                eps_q = soft.get("eps_q") if soft.get("eps_q") is not None else eps_q
                gm = soft.get("gm") if soft.get("gm") is not None else gm
                # soft／overlay 若季別更新，允許蓋過 enrich 的舊季數字
                if soft.get("eps_e") is not None and (
                    season_used is not None
                    and int(season_used) >= 3
                    and (eps_e is None or float(soft["eps_e"]) > float(eps_e or 0))
                ):
                    eps_e = soft.get("eps_e")
                if soft.get("eps_y") is not None:
                    eps_y = soft.get("eps_y")
                if soft.get("eps_n") is not None:
                    eps_n = soft.get("eps_n")
                if soft.get("pe_y") is not None:
                    pe_y = soft.get("pe_y")
                if soft.get("pe_n") is not None:
                    pe_n = soft.get("pe_n")
                if soft.get("fair") is not None:
                    fair = soft.get("fair")
                if soft.get("tgt") is not None:
                    tgt = soft.get("tgt")
                if soft.get("thr") is not None:
                    thr = soft.get("thr")
                if soft.get("pe_source") and not _flagship_theme_tags(sid):
                    pe_source = str(soft.get("pe_source"))

            if _ann_med is not None:
                pe_y = float(_ann_med)
                pe_n = float(_ann_med)
                if eps_y is not None:
                    fair = float(eps_y) * pe_y
                if eps_n is not None:
                    tgt = float(eps_n) * pe_n

            row = con2.execute(
                """
                SELECT detail_json FROM undervalue_picks
                WHERE stock_id=? AND REPLACE(CAST(as_of AS TEXT),'-','')=?
                LIMIT 1
                """,
                (sid, day),
            ).fetchone()
            if row and row[0]:
                d = json.loads(row[0]) if isinstance(row[0], str) else (row[0] or {})
                placement = _finite(d.get("placement_price") or d.get("offer_price"))
                dilute_yi = _finite(d.get("dilute_capital_yi") or d.get("dilution_yi"))
                place_shares = _finite(d.get("placement_shares_wan") or d.get("offer_shares_wan"))
                if d.get("listing_eta"):
                    listing_note = str(d.get("listing_eta"))
                    if emerging:
                        regime["right"] = listing_note
                if d.get("industry_short"):
                    peer_label = str(d.get("industry_short"))
                if d.get("moat_text"):
                    moat_html = str(d.get("moat_text"))
                if (not emerging) and _finite(d.get("support")) is not None:
                    support = _finite(d.get("support"))
                if (not emerging) and _finite(d.get("resistance")) is not None:
                    resist = _finite(d.get("resistance"))

            # 現增／上櫃核定 overlay（庫缺才補）
            ov = _FLAGSHIP_FUND_OVERLAY.get(sid) or {}
            if emerging and ov:
                if placement is None and ov.get("placement") is not None:
                    placement = float(ov["placement"])
                if dilute_yi is None and ov.get("dilute_yi") is not None:
                    dilute_yi = float(ov["dilute_yi"])
                if place_shares is None and ov.get("place_shares") is not None:
                    place_shares = float(ov["place_shares"])
                if ov.get("listing_note") and listing_note == "預計上櫃 —":
                    listing_note = str(ov["listing_note"])
                    regime["right"] = listing_note
        finally:
            con2.close()
    except Exception:
        pass

    # 營收月門檻：軟估若低於「近月營收×溫和成長」就抬到這條（避免需需／門檻過低）
    if rev_yi is not None and rev_yi > 0:
        gate_floor = float(rev_yi) * (1.10 if emerging else 1.08)
        if thr is None or float(thr) < gate_floor:
            thr = gate_floor

    broke = close is not None and support is not None and close < support
    qty60 = None
    if bars:
        vols = [float(b[4] or 0) for b in bars[-60:]]
        if vols:
            qty60 = sum(vols) / len(vols)

    buy_sig = None if emerging else _buy_signal(db_path, sid, day)
    from market_face import (
        RISK_GATE_LABEL,
        market_zh,
        render_market_industry_badges,
        risk_gate_active,
        risk_gate_tip,
    )

    gate_on = (not emerging) and risk_gate_active(pct)
    if emerging:
        status, icon, status_label = "risk", "⚠", "興櫃量小"
    elif gate_on:
        status, icon, status_label = "risk", "⚠", RISK_GATE_LABEL
    elif buy_sig:
        status, icon, status_label = "buy", "★", "可買"
    elif broke:
        status, icon, status_label = "wait", "☆", "等止穩"
    else:
        status, icon, status_label = "wait", "☆", "等買點"
    risk = card_risk if isinstance(card_risk, dict) else {}
    if risk.get("hot") and status_label == "等買點":
        status, icon, status_label = "risk", "⚠", "高檔警戒｜暫不等買點"
    if (
        not (isinstance(card_risk, dict) and card_risk.get("hot"))
        and close is not None and tgt is not None and float(tgt) > 0
        and float(close) > float(tgt) * 1.4 and peer_label
    ):
        status_label = "題材溢價｜不以傳統PE反推目標價（估值≠買訊）"

    # pills：市場短標 + 籌碼／興櫃警示（可多顆）
    short_ind = _short_industry(sid, industry, emerging)
    pills: List[Tuple[str, str]] = []
    if emerging:
        pills.append(("", f"興櫃・{short_ind}"))
        pills.append(
            (
                "pill-warn",
                "興櫃無法人・60日量小" if (qty60 is None or qty60 < 400) else "興櫃無法人",
            )
        )
    else:
        mkt_lab = market_zh(market) or "上市"
        pills.append(("", mkt_lab))
        if short_ind and short_ind != "—":
            pills.append(("", short_ind))
        pills.extend(
            _chip_pills(
                chip_f,
                chip_t,
                foreign_buy_days=chip_f_streak,
                trust_buy_days=chip_t_streak,
            )
        )

    fwd = None
    if eps_y is not None and eps_n is not None:
        fwd = calc_forward_12m_eps(eps_y, eps_n, ref)
    elif eps_n is not None:
        fwd = eps_n
    elif eps_y is not None:
        fwd = eps_y
    pe_fwd = (close / fwd) if (close and fwd and fwd > 0) else None
    pe_year_now = (close / eps_y) if (close and eps_y and eps_y > 0) else None
    fair_lo = pe_n if pe_n is not None else pe_y
    fair_hi = pe_y if pe_y is not None else pe_n
    if fair_lo is not None and fair_hi is not None and fair_lo > fair_hi:
        fair_lo, fair_hi = fair_hi, fair_lo
    if _ann_med is not None and _ann_lo and _ann_hi and float(_ann_hi) > float(_ann_lo):
        pe_min = f"{int(round(float(_ann_lo)))}x"
        pe_mid = f"{int(round(float(_ann_med)))}x"
        pe_max = f"{int(round(float(_ann_hi)))}x"
        pe_dot = 50.0
        if pe_fwd is not None:
            pe_dot = max(
                4.0,
                min(96.0, (float(pe_fwd) - float(_ann_lo)) / (float(_ann_hi) - float(_ann_lo)) * 100.0),
            )
        pe_mid_pct = (float(_ann_med) - float(_ann_lo)) / (float(_ann_hi) - float(_ann_lo)) * 100.0
    else:
        pe_min, pe_mid, pe_max, pe_dot = _pe_scale(pe_fwd, fair_lo, fair_hi)
        pe_mid_pct = 50.0
    if pe_fwd is not None and fair_lo is not None and fair_hi is not None:
        if pe_fwd < fair_lo:
            pe_note = "偏低"
        elif pe_fwd > fair_hi * 1.25:
            pe_note = "遠高於同業共識"
        elif pe_fwd > fair_hi:
            pe_note = "偏貴"
        else:
            pe_note = "合理帶"
    elif pe_fwd is not None:
        pe_note = "滾動"
    else:
        pe_note = ""
    if pe_year_now is not None and pe_year_now > 40:
        pe_note = f"今年{_fmt_num(pe_year_now,1)}x偏高"
    if pe_fwd is None:
        pe_line = "—"
    elif pe_note:
        pe_line = f"{_fmt_num(pe_fwd, 1)}倍 ({pe_note})"
    else:
        pe_line = f"{_fmt_num(pe_fwd, 1)}倍"

    eps_pct = int(round(eps_e / eps_y * 100)) if (eps_e and eps_y and eps_y > 0) else 0
    month_lab = f"{int(rev_ym[4:6])}月" if rev_ym and len(rev_ym) == 6 else ""
    if rev_yi is not None and thr is not None and thr > 0:
        rev_pct = int(round(rev_yi / thr * 100))
        # 壓縮空白，避免一行被截斷
        # 對齊 mock 一行：月營收 / 門檻億 (％)；興櫃不加「年底」以免裁％
        thr_s = _fmt_yi(thr) if thr < 100 else _fmt_num(thr, 0)
        if emerging:
            rev_line = f"{month_lab} {_fmt_yi(rev_yi)} / {thr_s}億 ({rev_pct}%)"
        else:
            rev_line = f"{month_lab} {_fmt_yi(rev_yi)} / 需{thr_s}億 ({rev_pct}%)"
    elif rev_yi is not None:
        rev_pct = 0
        rev_line = f"{month_lab} {_fmt_yi(rev_yi)}億"
    else:
        rev_pct = 0
        rev_line = "—"

    def _vs_close(px: Any) -> str:
        if _finite(px) is None or _finite(close) is None or float(close) == 0:
            return ""
        return f" ({(float(px) / float(close) - 1.0) * 100:+.1f}%)"

    sr_text = (
        f"▲破撐 {_fmt_price(support)}{_vs_close(support)}｜壓 {_fmt_price(resist)}{_vs_close(resist)}"
        if broke
        else f"撐 {_fmt_price(support)}{_vs_close(support)}｜壓 {_fmt_price(resist)}{_vs_close(resist)}"
    )

    # 對齊低估卡語意：今年合理＝fair_year、明年＝target_next（不准用大小對調年標）
    # 明年 PE 壓縮時明年目標可低於今年合理，那是真數，不准改標籤硬抬。
    if fair is not None and tgt is not None:
        tgt_lo, tgt_hi = float(fair), float(tgt)
    elif fair is not None:
        tgt_lo = tgt_hi = float(fair)
    elif tgt is not None:
        tgt_lo = tgt_hi = float(tgt)
    else:
        tgt_hi = tgt_lo = None

    if emerging:
        mid_title = "興櫃防線與流動性警示"
        marks = []
        if placement is not None:
            marks.append({"label": "現增暫定", "value": placement, "kind": ""})
        if close is not None:
            marks.append({"label": "現價", "value": close, "kind": "broke" if broke else "now"})
        if support is not None:
            marks.append(
                {"label": "前波平台", "value": support, "kind": "broke" if broke else ""}
            )
        if resist is not None:
            marks.append({"label": "前高壓", "value": resist, "kind": "up"})
        elif high60 is not None:
            marks.append({"label": "前高壓", "value": high60, "kind": "up"})
        if mom_pct is None:
            mom_s, mom_tone = "—", ""
        else:
            mom_tag = "強" if mom_pct >= 10 else ("緩" if mom_pct >= 0 else "減")
            mom_s = f"{mom_pct:+.1f}%{mom_tag}"
            mom_tone = "up" if mom_pct >= 10 else ("dn" if mom_pct < 0 else "warn")
        shares_s = f"{place_shares:.0f}萬股" if place_shares is not None else "—"
        gm_lab = f"Q{season_used or 3}毛利"
        stat4 = [
            ("現增股數", shares_s, "cold" if place_shares is not None else ""),
            (gm_lab, f"{gm:.1f}%" if gm is not None else "—", "good" if (gm or 0) >= 40 else ""),
            (f"{month_lab or '近月'}MoM", mom_s, mom_tone),
            ("⚠ 價差大", "難出脫", "warn"),
        ]
        bl_k = "目標價與現增防線"
        if placement is None and dilute_yi is None:
            bl_bottom = '<div class="sub amber">現增暫定 —｜稀釋股本 —</div>'
        else:
            place_s = f"{_fmt_price(placement)}元" if placement is not None else "—"
            dilute_s = f"{_fmt_yi(dilute_yi)}億" if dilute_yi is not None else "—"
            bl_bottom = (
                f'<div class="sub amber">現增暫定 {html.escape(place_s)}｜'
                f"稀釋股本 {html.escape(dilute_s)}</div>"
            )
        foot = "★折價大 ☆等止穩 ⚠興櫃量小｜興櫃不適用法人與融資指標｜估值≠買訊"
    else:
        mid_title = "股價位置與防線（還原權息）"
        marks = []
        if close is not None:
            marks.append({"label": "現價", "value": close, "kind": "now"})
        if half_low is not None:
            marks.append({"label": "半年低", "value": half_low, "kind": "dn"})
        if support is not None:
            marks.append(
                {"label": "大量撐", "value": support, "kind": "broke" if broke else ""}
            )
        if resist is not None:
            marks.append({"label": "大量壓", "value": resist, "kind": "up"})
        if high60 is not None:
            marks.append({"label": "60日高", "value": high60, "kind": ""})
        pull = (
            (close - high60) / high60 * 100.0
            if close is not None and high60 not in (None, 0)
            else None
        )
        from decision_card_signals import card_bias_and_temperature

        bias, temp_n = card_bias_and_temperature(cur_closes)
        temp = "—"
        temp_tone = ""
        if temp_n is not None:
            if temp_n < 15:
                temp_tag, temp_tone = "極冷", "cold"
            elif temp_n < 35:
                temp_tag, temp_tone = "偏冷", "cold"
            elif temp_n <= 65:
                temp_tag = "中性"
            elif temp_n <= 85:
                temp_tag, temp_tone = "偏熱", "hot"
            else:
                temp_tag, temp_tone = "過熱", "hot"
            if _finite(live_close) is not None and len(day) == 8:
                temp = (
                    f"{temp_n:.1f}°C<br><span class=\"m4-sub\">"
                    f"{int(day[4:6])}/{int(day[6:8])}即時</span>"
                )
            else:
                temp = f"{temp_n:.1f}°C（{temp_tag}）"
        # 官方殖利率（daily_valuation）；沒有就標無底，不准假造
        dy = None
        try:
            con_dy = sqlite3.connect(db_path)
            try:
                row_dy = con_dy.execute(
                    """
                    SELECT dividend_yield FROM daily_valuation
                    WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','')<=?
                      AND dividend_yield IS NOT NULL
                    ORDER BY date DESC LIMIT 1
                    """,
                    (sid, day),
                ).fetchone()
                if row_dy:
                    dy = _finite(row_dy[0])
            finally:
                con_dy.close()
        except Exception:
            dy = None
        if dy is None:
            yield_s, yield_tone = "—（無底）", ""
        elif dy >= 4.0:
            yield_s, yield_tone = f"{dy:.1f}%（息撐）", "warn"
        else:
            yield_s, yield_tone = f"{dy:.1f}%（無底）", ""

        def _signed_tone(v: Optional[float]) -> str:
            if v is None or abs(v) < 0.05:
                return ""
            return "up" if v > 0 else "dn"

        stat4 = [
            ("60日回檔", f"{pull:+.1f}%" if pull is not None else "—", _signed_tone(pull)),
            ("月線乖離", f"{bias:+.1f}%" if bias is not None else "—", _signed_tone(bias)),
            ("殖利率", yield_s, yield_tone),
            ("溫度計", temp, temp_tone),
        ]
        bl_k = "目標價（推／估／明年）＋近10日"
        bl_bottom = (
            f'<div class="chips">'
            f'<div class="chip-row"><span>外資</span><span class="sqs">{_sq(chip_f)}</span></div>'
            f'<div class="chip-row"><span>投信</span><span class="sqs">{_sq(chip_t)}</span></div>'
            f"</div>"
        )
        foot = '★折價大 ☆等止穩 ⚠興櫃量小｜10日(2週)籌碼(左→右)：<span class="sq sq-b"></span>買 <span class="sq sq-s"></span>賣｜估值≠買訊'

    # peers html（對齊 mock：名 + 倍數）
    peer_lines = []
    if emerging:
        self_pe = _fmt_num(pe_fwd, 1) if pe_fwd is not None else "—"
        peer_lines.append(
            f'<div class="peer mono">{html.escape(name)} {html.escape(self_pe)}x '
            f"<span>(興櫃)</span></div>"
        )
    else:
        self_pe = _fmt_num(pe_fwd, 1) if pe_fwd is not None else "—"
        peer_lines.append(
            f'<div class="peer mono">{html.escape(name)} {html.escape(self_pe)}x</div>'
        )
    for p in peers_raw[: 2 if emerging else 4]:
        if p.get("pe") is not None:
            ppe = f"{_fmt_num(p.get('pe'), 1)}x"
        elif p.get("close") is not None:
            ppe = f"收 {_fmt_price(p.get('close'))}"
        else:
            ppe = "—"
        peer_lines.append(
            f'<div class="peer mono">{html.escape(str(p["name"]))} '
            f"<span>{html.escape(ppe)}</span></div>"
        )
    if len(peer_lines) <= 1 and not peers_raw:
        peer_lines = ['<div class="peer">同族群對照待補</div>']

    ov_moat = _FLAGSHIP_FUND_OVERLAY.get(sid) or {}
    if not moat_html and ov_moat.get("moat_text") and ov_moat.get("risk_text"):
        moat_html = (
            f"{ov_moat['moat_text']}｜"
            f"<span class=\"risk\">風險：{ov_moat['risk_text']}</span>"
        )
    elif not moat_html:
        if emerging:
            gm_s = f"毛利 {gm:.1f}%" if gm is not None else "毛利待補"
            moat_html = (
                f"{html.escape(short_ind or industry or '本業')}<span>（{html.escape(gm_s)}）</span>"
                f"｜<span class=\"risk\">風險：興櫃量小折價、價差大</span>"
            )
        else:
            moat_lines = [short_ind or industry or "本業"]
            risk_lines = []
            try:
                from industry_brief import attach_fine_industry, industry_snapshot

                snap = attach_fine_industry(
                    industry_snapshot(db_path, sid), db_path, allow_fetch=False
                )
                theme = "、".join(str(t) for t in (snap.get("extra_tags") or []) if str(t))
                if gm is not None and snap.get("gm_med") is not None:
                    diff = float(gm) - float(snap["gm_med"])
                    gm_scope = f"★{theme}毛利中位" if theme else "同業毛利中位"
                    moat_lines.append(
                        f"毛利 {gm:.1f}%｜{gm_scope} {float(snap['gm_med']):.1f}%（{diff:+.1f}pt）"
                    )
                elif gm is not None:
                    moat_lines.append(f"毛利 {gm:.1f}%")
                bij = snap.get("bijia") or {}
                mine = bij.get("mine") or {}
                if mine.get("mult") and bij.get("mult_med") is not None:
                    risk_lines.append(
                        f"本族群年化 {float(mine['mult']):.1f}倍，中位 {float(bij['mult_med']):.1f}倍"
                    )
            except Exception:
                if gm is not None:
                    moat_lines.append(f"毛利 {gm:.1f}%")
            if pct is not None and float(pct) <= -5:
                risk_lines.insert(0, f"單日 {float(pct):+.2f}% 觸發減碼")
            elif not risk_lines:
                risk_lines.append("景氣／客戶集中與估值波動")
            moat_html = (
                "。".join(moat_lines)
                + "｜風險："
                + "。".join(risk_lines)
            )

    # EXTRA 條：上市＝10日籌碼＋融資；興櫃＝量能／現增／上櫃
    if emerging:
        extra_title = "興櫃量能與進度"
        qty_note = (
            "60日均量偏低"
            if (qty60 is None or float(qty60) < 400)
            else f"60日均量 {float(qty60):.0f}張"
        )
        shares_note = (
            f"上櫃現增 {place_shares:.0f}萬股"
            if place_shares is not None
            else "上櫃現增 —"
        )
        m_list = re.search(r"(\d{4})/(\d{1,2})", listing_note or "")
        list_note = (
            f"預計上櫃 {m_list.group(1)}/{int(m_list.group(2)):02d}" if m_list else "預計上櫃 —"
        )
        extra_val = f"{qty_note}｜{shares_note}｜{list_note}"
    else:
        extra_title = "融資・近2週籌碼"
        f10 = t10 = None
        m5 = None
        ratio_row = None
        try:
            con_x = sqlite3.connect(db_path)
            try:
                rows10 = con_x.execute(
                    """
                    SELECT foreign_net, trust_net, dealer_net FROM daily_quotes
                    WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','')<=?
                    ORDER BY date DESC LIMIT 10
                    """,
                    (sid, day),
                ).fetchall()
                d10 = 0.0
                if rows10:
                    f10 = sum(float(r[0] or 0) for r in rows10)
                    t10 = sum(float(r[1] or 0) for r in rows10)
                    d10 = sum(float(r[2] or 0) for r in rows10)
                mrows = con_x.execute(
                    """
                    SELECT margin_bal FROM daily_margin
                    WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','')<=?
                      AND margin_bal IS NOT NULL
                    ORDER BY date DESC LIMIT 6
                    """,
                    (sid, day),
                ).fetchall()
                if len(mrows) >= 2:
                    newest = float(mrows[0][0])
                    older = float(mrows[min(5, len(mrows) - 1)][0])
                    m5 = newest - older
                ratio_row = con_x.execute(
                    """
                    SELECT margin_bal, short_bal FROM daily_margin
                    WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','')<=?
                      AND margin_bal IS NOT NULL AND margin_bal>0
                    ORDER BY date DESC LIMIT 1
                    """,
                    (sid, day),
                ).fetchone()
            finally:
                con_x.close()
        except Exception:
            pass

        def _lot(v: Optional[float]) -> str:
            if v is None:
                return "—"
            # daily_quotes foreign_net 多為張
            return f"{v:+,.0f}張"

        f_s = _lot(f10)
        t_s = _lot(t10)
        ratio_s = ""
        try:
            if ratio_row and ratio_row[1] is not None and float(ratio_row[0]) > 0:
                ratio_s = f" (券資比{float(ratio_row[1]) / float(ratio_row[0]) * 100:.1f}%)"
        except (TypeError, ValueError, ZeroDivisionError):
            ratio_s = ""
        m_s = "融資 —" if m5 is None else f"融資 {_lot(m5)}{ratio_s}"
        ev = _next_event_label(db_path, sid, day)
        # 法定期限是「最晚」日，不是公司公告日，標「前」；年報不准縮成泛稱「財報」
        ev = re.sub(
            r"^(年報|Q\d財報)期限 (\S+)$",
            lambda m: f"{m.group(1)} {m.group(2)}前",
            ev,
        )
        inst_lots = float(f10 or 0) + float(t10 or 0) + float(d10 or 0)
        inst_s = f"法人合計 {inst_lots:+,.0f}張"
        extra_val = f"近2週外資 {f_s}、投信 {t_s}、自營 {d10:+,.0f}張、{inst_s}｜{m_s}｜{ev}"
        ratio_pct = None
        try:
            if ratio_row and ratio_row[1] is not None and float(ratio_row[0]) > 0:
                ratio_pct = float(ratio_row[1]) / float(ratio_row[0]) * 100.0
        except (TypeError, ValueError, ZeroDivisionError):
            ratio_pct = None
        if inst_lots >= 500 and m5 is not None and m5 < 0:
            chip_verdict = "近2週法人大買＋融資續減，屬良性籌碼換手"
        elif inst_lots >= 500:
            chip_verdict = "近2週法人買超"
        elif inst_lots <= -500:
            chip_verdict = "近2週法人賣超"
        else:
            chip_verdict = "近2週籌碼中性"
        if m5 is None:
            margin_state = ""
        elif m5 < 0:
            margin_state = "籌碼沉澱"
        elif m5 > 0:
            margin_state = "融資增加"
        else:
            margin_state = "融資持平"
        chip_struct = {
            "foreign": float(f10 or 0),
            "trust": float(t10 or 0),
            "dealer": float(d10 or 0),
            "inst": inst_lots,
            "margin": m5,
            "margin_state": margin_state,
            "ratio": ratio_pct,
            "ratio_state": (
                "安全" if ratio_pct is not None and ratio_pct < 10 else ("偏高" if ratio_pct is not None else "")
            ),
            "verdict": chip_verdict,
            "event": ev,
        }

    day_low = float(bars[-1][2]) if bars else None
    tip = risk_gate_tip(support) if gate_on else _strategy_tip(
        emerging=emerging,
        broke=broke,
        buy_sig=buy_sig,
        support=support,
        thr=thr,
        chip_f=chip_f,
        rev_ym=rev_ym,
    )
    if day_low and support and float(day_low) < float(support) - 0.4:
        bound = f"{float(day_low):.0f}" if float(day_low) == int(float(day_low)) else f"{float(day_low):.1f}"
        if "劇本分界" in tip:
            tip = tip.replace("劇本分界", f"劇本分界 {bound}", 1)
        else:
            tip = f"{tip}。劇本分界 {bound}"

    chg_cls = "chg-up" if (pct is not None and pct >= 0) else "chg-dn"
    if pct is None:
        chg_txt = ""
    else:
        arrow = "▲" if pct >= 0 else "▼"
        chg_txt = f"{arrow}{abs(pct):.2f}%"

    season_note = ""
    qlab = f"Q{season_used}" if season_used else "最新"
    if eps_q is not None:
        season_note = f"{qlab}單季: {_fmt_num(eps_q, 2)}元"
        if (not emerging) and eps_q and eps_e and abs(float(eps_e)) > 0:
            if float(eps_q) >= 0.35 * abs(float(eps_e)):
                season_note += "（創高）"

    if emerging and season_used == 3:
        eps_k = "今年賺錢進度（已出Q3）"
    elif emerging and season_used:
        eps_k = f"今年賺錢進度（已出Q{season_used}）"
    else:
        eps_k = "今年賺錢進度"

    return {
        "emerging": emerging,
        "chip_f": chip_f,
        "chip_t": chip_t,
        "chip_f_note": _chip_side_note(chip_f_nets),
        "chip_t_note": _chip_side_note(chip_t_nets),
        "chip_bias": (
            f"法人{'買超' if chip_inst10 > 0 else '賣超'} {chip_inst10:+,.0f}張"
            if abs(chip_inst10) >= 500
            else ""
        ),
        "chip_struct": chip_struct,
        "moat_lines": moat_lines,
        "risk_lines": risk_lines,
        "peers_raw": peers_raw,
        "ann_pe": ann_pe,
        "icon": icon,
        "status": status,
        "status_label": status_label,
        "asof_line": f"{day[0:4]}/{day[4:6]}/{day[6:8]} 收盤" if len(day) == 8 else "",
        "stock_id": sid,
        "name": name,
        "close": close,
        "pct": pct,
        "chg_cls": chg_cls,
        "chg_txt": chg_txt,
        "pills": pills,
        "market_badges": _flagship_badge_line(db_path, sid, market),
        "regime": regime,
        "eps_k": eps_k,
        "eps_e": eps_e,
        "eps_y": eps_y,
        "eps_pct": max(0, min(999, eps_pct)),
        "q4": _q4(rev_ym),
        "eps_q_line": season_note or "最新單季 —",
        "pe_fwd": pe_fwd,
        "pe_line": pe_line,
        "pe_note": pe_note,
        "pe_source": pe_source or "—",
        "peer_n": int(peer_n or 0),
        "pe_min": pe_min,
        "pe_mid": pe_mid,
        "pe_max": pe_max,
        "pe_dot": pe_dot,
        "pe_mid_pct": pe_mid_pct,
        "pe_hot": bool(pe_fwd is not None and fair_hi is not None and pe_fwd > fair_hi),
        "bl_k": bl_k,
        "tgt_n": _fmt_price(tgt_hi),
        "tgt_c": _fmt_price(tgt_lo),
        "ann_med": _ann_med,
        "eps_for_tgt": eps_y,
        "eps_n": eps_n,
        "bl_bottom": bl_bottom,
        "rev_line": rev_line,
        "rev_pct": max(0, min(999, rev_pct)),
        "broke": broke,
        "sr_text": sr_text,
        "mid_title": mid_title,
        "marks": marks,
        "stat4": stat4,
        "peer_k": f"同族群對照（{peer_label}）",
        "peers_html": "".join(peer_lines),
        "moat_html": moat_html,
        "foot": foot,
        "bar_amber": emerging or broke,
        "extra_title": extra_title,
        "extra_val": extra_val,
        "tip": tip,
    }




def _flagship_theme_tags(sid: str) -> list:
    try:
        from industry_fine import extra_tags_for

        return [str(t) for t in extra_tags_for(sid) if str(t)][:2]
    except Exception:
        return []


def _flagship_badge_line(db_path: str, sid: str, market: str) -> str:
    official = ""
    try:
        con = sqlite3.connect(db_path, timeout=4)
        try:
            row = con.execute(
                "SELECT industry FROM stock_universe WHERE stock_id=?",
                (str(sid),),
            ).fetchone()
        finally:
            con.close()
        if row:
            official = str(row[0] or "").strip()
    except Exception:
        official = ""
    from market_face import render_market_industry_badges

    return render_market_industry_badges(
        {
            "market": market,
            "chain": official,
            "finest": _flagship_finest(db_path, sid),
        }
    )


def _flagship_target_line(p, tgt_c: str, tgt_n: str) -> str:
    base = f"推／估 {tgt_c}｜明年 {tgt_n}"
    same = tgt_c == tgt_n and tgt_c not in ("", "—")
    if not same:
        return base
    eps = p.get("eps_for_tgt")
    med = p.get("ann_med")
    try:
        eps_s = f"{float(eps):.2f}"
        med_s = f"{float(med):.1f}"
    except (TypeError, ValueError):
        return base
    return f"{base}（EPS {eps_s} × {med_s}x）"


def _flagship_finest(db_path: str, sid: str) -> str:
    try:
        from industry_fine import load_cached_fine_industry

        row = load_cached_fine_industry(db_path, [str(sid)], max_age_days=3650).get(str(sid)) or {}
        return str(row.get("finest") or "").strip()
    except Exception:
        return ""


def _flagship_theme_star(sid: str) -> str:
    tags = _flagship_theme_tags(sid)
    return ("★" + "／".join(tags)) if tags else ""


def _flagship_peer_scope(sid: str) -> str:
    tags = _flagship_theme_tags(sid)
    if tags:
        return f"★{'／'.join(tags)}族群估值"
    return "同鏈估值"


def _render_5day_squares(flags: Sequence[str]) -> str:
    padded = (list(flags) + ["N"] * 10)[:10]
    cls_map = {"B": "sq-b", "S": "sq-s", "N": "sq-n"}
    bits = [f'<span class="sq {cls_map.get(x, "sq-n")}"></span>' for x in padded]
    if len(bits) > 5:
        return "".join(bits[:5]) + '<span class="sq-gap"></span>' + "".join(bits[5:])
    return "".join(bits)


def _build_ruler_markers(markers: Sequence[dict]) -> str:
    """自動防止相鄰標記重疊（最小間距 18%），確保數字不撞車。"""
    sorted_m = sorted(markers, key=lambda x: float(x["pct"]))
    merged: List[dict] = []
    for m in sorted_m:
        if merged and str(merged[-1]["val"]) == str(m["val"]):
            if merged[-1].get("is_now"):
                continue
            if m.get("is_now"):
                merged[-1] = dict(m)
            continue
        merged.append(dict(m))
    gap = 18.0 if len(merged) <= 5 else 88.0 / max(1, len(merged) - 1)
    placed: List[dict] = []
    for m in merged:
        pct = max(6.0, min(94.0, float(m["pct"])))
        if placed and pct - placed[-1]["pct"] < gap:
            pct = placed[-1]["pct"] + gap
        placed.append({**m, "pct": pct})
    for i in range(len(placed) - 1, -1, -1):
        cap = 94.0 if i == len(placed) - 1 else placed[i + 1]["pct"] - gap
        placed[i]["pct"] = min(placed[i]["pct"], cap)

    out = []
    for m in placed:
        dot_html = (
            '<div class="pm-now"></div>' if m.get("is_now") else '<div class="pm-tick"></div>'
        )
        top_cls = "cyan" if m.get("is_now") else ""
        out.append(
            f'<div class="pm" style="left:{m["pct"]}%;">'
            f'<span class="pm-top {top_cls}">{html.escape(str(m["label"]))}</span>'
            f"{dot_html}"
            f'<span class="pm-bot mono {top_cls}">{html.escape(str(m["val"]))}</span>'
            f"</div>"
        )
    return "\n".join(out)


def payload_to_card(p: Dict[str, Any]) -> Dict[str, Any]:
    """把 build_flagship_payload 輸出轉成 render_single_card 的 d。"""
    emerging = bool(p.get("emerging"))
    close = p.get("close")
    marks = list(p.get("marks") or [])
    vals = [float(m["value"]) for m in marks if _finite(m.get("value")) is not None]
    lo = min(vals) if vals else 0.0
    hi = max(vals) if vals else 1.0
    span = (hi - lo) or 1.0
    ruler = []
    for m in marks:
        v = _finite(m.get("value"))
        if v is None:
            continue
        kind = str(m.get("kind") or "")
        is_now = kind in ("now", "broke") and str(m.get("label")) == "現價"
        if not is_now and kind == "now":
            is_now = True
        ruler.append(
            {
                "label": str(m.get("label") or ""),
                "val": _fmt_price(v),
                "pct": (float(v) - lo) / span * 100.0,
                "is_now": is_now or (str(m.get("label")) == "現價"),
            }
        )

    # m4 from stat4 tuples (k, v, cls)
    m4 = []
    for row in (p.get("stat4") or [])[:4]:
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            val = re.sub(r"（([^）]*)）$", r"(\1)", str(row[1]))
            tone = str(row[2]) if len(row) >= 3 and row[2] else ""
            m4.append((str(row[0]), val, _TONE_TINT.get(tone, "")))
    while len(m4) < 4:
        m4.append(("—", "—", ""))

    # 同業按本益比由高到低。本股插在自己的位置，不固定置頂。
    peers = []
    ann_self = p.get("ann_pe")
    if ann_self is not None and float(ann_self) > 0:
        self_pe = f"{float(ann_self):.1f}x"
        self_num = float(ann_self)
    else:
        pe_fwd = p.get("pe_fwd")
        if pe_fwd is not None:
            self_pe = f"{_fmt_num(pe_fwd, 1)}x" + (" (興櫃)" if emerging else "")
            self_num = float(pe_fwd)
        else:
            self_pe = "— (興櫃)" if emerging else "—"
            self_num = -1.0
    peers.append({"name": str(p.get("name") or ""), "val": self_pe, "mine": True, "pe": self_num})
    for raw in p.get("peers_raw") or []:
        if raw.get("pe") is not None:
            num = float(raw.get("pe"))
            val = f"{num:.1f}x"
        elif emerging and raw.get("close") is not None:
            num = -1.0
            val = f"收 {_fmt_price(raw.get('close'))}"
        else:
            continue
        peers.append({"name": str(raw.get("name") or ""), "val": val, "mine": False, "pe": num})
    peers.sort(key=lambda row: float(row.get("pe") or -1), reverse=True)
    if len(peers) == 1 and peers[0]["val"] in ("—", "— (興櫃)"):
        pe_line = str(p.get("pe_line") or "—")
        peers = [{"name": str(p.get("name") or ""), "val": pe_line.replace("倍", "x"), "mine": True, "pe": -1}]

    # flow pill：近 10 日三大法人合計先於單日型態，避免跟籌碼圖唱反調。
    flow_pill = "興櫃量小" if emerging else (str(p.get("chip_bias") or "") or "籌碼中性")
    if not p.get("chip_bias"):
        for _cls, txt in p.get("pills") or []:
            t = str(txt)
            if "投信" in t or "外資" in t or "興櫃" in t:
                flow_pill = t
                break

    # market_sector：有共用徽章就用徽章，否則退回同族標
    market_sector = str(p.get("market_badges") or "").strip()
    if not market_sector:
        market_sector = str(p.get("peer_k") or "").replace("同族群對照（", "").replace("）", "")
    if p.get("market_badges"):
        market_sector = str(p.get("market_badges"))
    elif emerging:
        market_sector = f"興櫃・{market_sector}" if market_sector else "興櫃"
    else:
        bits = [str(t) for _, t in (p.get("pills") or []) if t and "興櫃" not in str(t) and "投信" not in str(t) and "外資" not in str(t)]
        if bits:
            market_sector = "・".join(bits[:2])

    # rev split
    rev_line = str(p.get("rev_line") or "—")
    rev_now, rev_gate = rev_line, "—"
    if " / " in rev_line:
        left, right = rev_line.split(" / ", 1)
        rev_now = left.strip()
        # strip (pct%)
        if "(" in right:
            rev_gate = right.split("(")[0].strip()
        else:
            rev_gate = right.strip()
        rev_gate = rev_gate.lstrip("需").strip()

    # moat / risk：一重點一列。有拆好的列就不再把標籤接成一段。
    if p.get("moat_lines"):
        moat_text = "<br>".join(html.escape(str(x)) for x in p.get("moat_lines") or [])
        risk_text = "<br>".join(html.escape(str(x)) for x in p.get("risk_lines") or []) or "—"
    else:
        moat_html = str(p.get("moat_html") or "")
        moat_text, risk_text = moat_html, "—"
        if "風險" in moat_html:
            plain = re.sub(r"<[^>]+>", "", moat_html)
            parts = re.split(r"風險[：:]", plain, maxsplit=1)
            moat_text = parts[0].strip("｜| ")
            risk_text = parts[1].strip() if len(parts) > 1 else "—"
        else:
            moat_text = re.sub(r"<[^>]+>", "", moat_html).strip() or "—"

    pe_fwd = p.get("pe_fwd")
    pe_note = str(p.get("pe_note") or "")
    if pe_fwd is None:
        pe_fwd_s = "—"
    else:
        pe_fwd_s = _fmt_num(pe_fwd, 1)

    # foreign/trust 5d from bl_bottom squares is awkward; store on payload if available
    foreign_5d = list(p.get("chip_f") or ["N"] * 5)
    trust_5d = list(p.get("chip_t") or ["N"] * 5)

    emerging_note = "現增暫定 —｜稀釋股本 —"
    bl_bottom = str(p.get("bl_bottom") or "")
    if emerging:
        plain = re.sub(r"<[^>]+>", "", bl_bottom)
        if plain:
            emerging_note = plain

    status = str(p.get("status") or "")
    if not status:
        status = "risk" if emerging else ("wait" if p.get("broke") else "buy")
    # icon already on payload
    icon = str(p.get("icon") or ("⚠" if emerging else ("☆" if p.get("broke") else "★")))

    pct = p.get("pct")
    uni_chg = ""
    if pct is None:
        chg = ""
        is_up = False
    else:
        arrow = "▲" if float(pct) >= 0 else "▼"
        chg = f"{arrow} {abs(float(pct)):.2f}%"
        is_up = float(pct) >= 0
        try:
            prev = float(close) / (1.0 + float(pct) / 100.0)
            delta = float(close) - prev
            uni_chg = f"{arrow} {abs(delta):.2f} ({float(pct):+.2f}%)"
        except (TypeError, ValueError, ZeroDivisionError):
            uni_chg = chg
    stamp = str(p.get("asof_line") or "")
    if stamp:
        from lookup_capsule import format_close_stamp

        uni_chg = f"{uni_chg or chg} ｜ {format_close_stamp(stamp)}"

    price = f"{float(close):.1f}" if close is not None else "—"

    # ensure target_norm >= target_cons numerically when both parse
    tgt_n = str(p.get("tgt_n") or "—")
    tgt_c = str(p.get("tgt_c") or "—")

    # Q4 / latest quarter
    q4 = str(p.get("q4") or "Q4進度 —")
    eps_q = str(p.get("eps_q_line") or "—")
    # eps_q_line may be "Q3單季: 40.47元（創高）" — card wants just the number part after label
    eps_latest = eps_q
    if ":" in eps_q:
        eps_latest = eps_q.split(":", 1)[1].strip()
    # 格寬只夠一行數字，「創高」標記不上卡
    eps_latest = eps_latest.replace("（創高）", "")
    # 模板後面固定接「｜最新單季 xx元」，Q4 前綴省掉才放得下一行
    q4 = q4.replace("Q4: ", "").replace("・", " ")

    # peer_chain short
    peer_chain = str(p.get("peer_k") or "")
    if "（" in peer_chain and peer_chain.endswith("）"):
        peer_chain = peer_chain.split("（", 1)[1][:-1]
    elif "(" in peer_chain and peer_chain.endswith(")"):
        peer_chain = peer_chain.split("(", 1)[1][:-1]
    _theme_bits = _flagship_theme_tags(str(p.get("stock_id") or ""))
    if _theme_bits:
        peer_chain = "★" + "／".join(_theme_bits)

    return {
        "status": status,
        "icon": icon,
        "status_label": str(p.get("status_label") or ""),
        "ticker": str(p.get("stock_id") or ""),
        "name": str(p.get("name") or ""),
        "market_sector": market_sector,
        "price": price,
        "change_pct": chg,
        "uni_chg": uni_chg or chg,
        "uni_badge": (
            (str(p.get("market_badges") or market_sector or "") + "｜基本面健檢")
            if str(p.get("market_badges") or market_sector or "")
            else "基本面健檢"
        ),
        "theme_star": _flagship_theme_star(str(p.get("stock_id") or "")),
        "peer_scope": _flagship_peer_scope(str(p.get("stock_id") or "")),
        "asof_line": str(p.get("asof_line") or ""),
        "is_up": is_up,
        "flow_pill": flow_pill,
        "regime_text": str((p.get("regime") or {}).get("text") or ""),
        "regime_right": str((p.get("regime") or {}).get("right") or ""),
        "eps_k": str(p.get("eps_k") or "今年賺錢進度"),
        "eps_ytd": _fmt_num(p.get("eps_e"), 2 if (_finite(p.get("eps_e")) or 99) < 10 else 1),
        # 百元以上估 EPS 用整數，避免「已賺…／估… (xx%)」一行被 ellipsis 吃掉％
        "eps_est_yr": _fmt_num(
            p.get("eps_y"),
            0 if (_finite(p.get("eps_y")) or 0) >= 100 else 1,
        ),
        "eps_pct": int(p.get("eps_pct") or 0),
        "q4_progress": q4,
        "eps_latest_q": eps_latest,
        "pe_fwd12m": pe_fwd_s,
        "pe_note": pe_note or "—",
        "pe_source": str(p.get("pe_source") or "—"),
        "pe_dot_pct": int(round(float(p.get("pe_dot") or 50))),
        "pe_mid_pct": int(round(float(p.get("pe_mid_pct") or 50))),
        "pe_min": str(p.get("pe_min") or "—"),
        "pe_mid": str(p.get("pe_mid") or "—"),
        "pe_max": str(p.get("pe_max") or "—"),
        "target_norm": tgt_n,
        "target_cons": tgt_c,
        "target_line": _flagship_target_line(p, tgt_c, tgt_n),
        "tgt_gap_n": _prem_vs(tgt_n, p.get("close")),
        "tgt_gap_c": _prem_vs(tgt_c, p.get("close")),
        "peer_n": int(p.get("peer_n") or 0),
        "foreign_5d": foreign_5d,
        "trust_5d": trust_5d,
        "is_emerging": emerging,
        "emerging_note": emerging_note,
        "rev_now": rev_now,
        "rev_gate": rev_gate,
        "rev_pct": int(p.get("rev_pct") or 0),
        "support_ok": not bool(p.get("broke")),
        "support_text": str(p.get("sr_text") or ""),
        "ruler_markers": ruler,
        "m4": m4,
        "peer_chain": peer_chain or "—",
        "peers": peers[:5],
        "moat_text": moat_text,
        "risk_text": risk_text,
        "extra_title": str(
            p.get("extra_title")
            or ("興櫃量能與進度" if emerging else "融資與10日籌碼・關鍵日")
        ),
        "extra_val": str(p.get("extra_val") or "—"),
        "chip_f_note": str(p.get("chip_f_note") or ""),
        "chip_t_note": str(p.get("chip_t_note") or ""),
        "chip_struct": p.get("chip_struct") or {},
        "action_callout": str(p.get("tip") or "先看高低卡買點再動"),
        "m4_tints": [m[2] for m in m4[:4]],
    }


def _extra_strip_html(d: Dict[str, Any], *, emerging: bool) -> str:
    struct = d.get("chip_struct") or {}
    if emerging or not struct:
        return f'<div class="cell-v mono">{html.escape(str(d.get("extra_val") or "—"))}</div>'
    parts = [
        ("外資", float(struct.get("foreign") or 0)),
        ("投信", float(struct.get("trust") or 0)),
        ("自營", float(struct.get("dealer") or 0)),
    ]
    span = sum(abs(v) for _, v in parts) or 1.0
    segs = []
    for lab, val in parts:
        width = max(abs(val) / span * 100.0, 0.0)
        tone = "chip-up" if val >= 0 else "chip-dn"
        segs.append(
            f'<span class="chip-seg {tone}" style="width:{width:.1f}%"></span>'
        )
    note = "　".join(f"{lab} {val:+,.0f}" for lab, val in parts)
    note += f"　合計 {float(struct.get('inst') or 0):+,.0f}張"
    margin = struct.get("margin")
    if margin is None:
        m_txt, m_w, m_tone = "—", 0.0, "chip-dn"
    else:
        m_txt = f"{float(margin):+,.0f}張"
        m_w = min(100.0, abs(float(margin)) / 500.0 * 100.0)
        m_tone = "chip-dn" if float(margin) < 0 else "chip-up"
    ratio = struct.get("ratio")
    if ratio is None:
        r_txt, r_w = "—", 0.0
    else:
        r_txt = f"{float(ratio):.1f}%"
        r_w = min(100.0, float(ratio) / 30.0 * 100.0)
    state = str(struct.get("margin_state") or "")
    ratio_state = str(struct.get("ratio_state") or "")
    return (
        '<div class="chip-board">'
        '<div class="meter-k">三大法人 10日</div>'
        f'<div class="meter-track">{"".join(segs)}</div>'
        f'<div class="meter-note">{html.escape(note)}</div>'
        '<div class="meter-k">融資 10日</div>'
        f'<div class="meter-line"><div class="meter-track"><span class="chip-seg {m_tone}" style="width:{m_w:.1f}%"></span></div>'
        f'<span class="meter-val">{html.escape(m_txt)}</span>'
        f'<span class="meter-state">{html.escape(state)}</span></div>'
        '<div class="meter-k">券資比</div>'
        f'<div class="meter-line"><div class="meter-track"><span class="chip-seg chip-ratio" style="width:{r_w:.1f}%"></span></div>'
        f'<span class="meter-val">{html.escape(r_txt)}</span>'
        f'<span class="meter-state">{html.escape(ratio_state)}</span></div>'
        f'<div class="chip-verdict">{html.escape(str(struct.get("verdict") or ""))}</div>'
        f'<div class="chip-event">{html.escape(str(struct.get("event") or ""))}</div>'
        "</div>"
    )


def fill_flagship_html(d: Dict[str, Any]) -> str:
    """只填 HTML，不出圖（CI／單元測試用）。"""
    is_em = bool(d.get("is_emerging", False))
    if is_em:
        bl_title = "目標價與現增防線"
        bl_bottom = (
            f'<div class="cell-sub amber">{html.escape(d.get("emerging_note", "現增與流動性待補"))}</div>'
        )
        footer = "★折價大 ☆等止穩 ⚠興櫃量小｜興櫃不適用法人與融資指標｜估值≠買訊"
        ruler_title = "興櫃防線與流動性警示"
    else:
        bl_title = "族群年化估值 ＋ 近10日籌碼"
        f_sq = _render_5day_squares(d.get("foreign_5d", ["N"] * 5))
        t_sq = _render_5day_squares(d.get("trust_5d", ["N"] * 5))
        bl_bottom = (
            f'<div class="flow-blocks">'
            f'<div class="flow-blocks-row">'
            f'<span>外資</span><span class="sq-group">{f_sq}</span>'
            f'<span class="chip-note">{html.escape(str(d.get("chip_f_note") or ""))}</span>'
            f"</div>"
            f'<div class="flow-blocks-row">'
            f'<span>投信</span><span class="sq-group">{t_sq}</span>'
            f'<span class="chip-note">{html.escape(str(d.get("chip_t_note") or ""))}</span>'
            f"</div>"
            f"</div>"
        )
        footer = '★折價大 ☆等止穩 ⚠興櫃量小｜10日(2週)籌碼(左→右)：<span class="sq sq-b"></span>買 <span class="sq sq-s"></span>賣｜估值≠買訊'
        ruler_title = "股價位置與防線 (還原權息)"

    peers_html = "\n".join(
        f'<div class="peer-row{" mine" if p.get("mine") else ""}">'
        f'<span>{html.escape(("▶ " if p.get("mine") else "") + str(p["name"]))}</span>'
        f'<span class="mono">{html.escape(p["val"])}</span></div>'
        for p in (d.get("peers") or [])[:5]
    )
    tints = (list(d.get("m4_tints") or []) + [""] * 4)[:4]

    rep = {
        "CARD_STATUS_CLS": {"buy": "is-buy", "wait": "is-wait", "risk": "is-risk"}.get(
            d.get("status", "wait"), "is-wait"
        ),
        "ICON": d["icon"],
        "STATUS_LABEL": d["status_label"],
        "TICKER": d["ticker"],
        "NAME": d["name"],
        "MARKET_SECTOR": d["market_sector"],
        "PRICE": d["price"],
        "CHANGE_PCT": d["change_pct"],
        "UNI_CHG": d.get("uni_chg") or d["change_pct"],
        "UNI_BADGE": d.get("uni_badge") or d.get("market_sector") or "",
        "THEME_STAR": html.escape(str(d.get("theme_star") or "")),
        "PEER_SCOPE": html.escape(str(d.get("peer_scope") or "同鏈估值")),
        "ASOF_LINE": d.get("asof_line") or "",
        "PRICE_CLASS": "up" if d.get("is_up") else "down",
        "MINI_TOP": str(d.get("mini_top") or 6),
        "MINI_H": str(d.get("mini_h") or 16),
        "FLOW_PILL": d["flow_pill"],
        "FLOW_PILL_CLS": "" if d.get("flow_pill") == "籌碼中性" else "is-warn",
        "REGIME_TEXT": d["regime_text"],
        "REGIME_RIGHT": d["regime_right"],
        "EPS_K": d.get("eps_k") or "今年賺錢進度",
        "EPS_YTD": d["eps_ytd"],
        "EPS_EST_YR": d["eps_est_yr"],
        "EPS_PCT": str(int(d["eps_pct"])),
        "EPS_PCT_CLAMP": str(min(100, int(d["eps_pct"]))),
        "BAR_CLS": "prog-fill-amber" if is_em else "",
        "Q4_PROGRESS": d["q4_progress"],
        "EPS_LATEST_Q": d["eps_latest_q"],
        "PE_FWD12M": d["pe_fwd12m"],
        "PE_NOTE": d["pe_note"],
        "PE_SOURCE": html.escape(str(d.get("pe_source") or "—")),
        "PE_DOT_PCT": str(max(5, min(95, int(d["pe_dot_pct"])))),
        "PE_MID_PCT": str(max(4, min(96, int(d.get("pe_mid_pct") or 18)))),
        "PE_MIN": d["pe_min"],
        "PE_MID": d["pe_mid"],
        "PE_MAX": d["pe_max"],
        "BL_TITLE": bl_title,
        "BL_BOTTOM_HTML": bl_bottom,
        "TARGET_NORM": d["target_norm"],
        "TARGET_CONS": d["target_cons"],
        "TARGET_LINE": d.get("target_line") or f"推／估 {d['target_cons']}｜明年 {d['target_norm']}",
        "TGT_GAP_N": d.get("tgt_gap_n") or "—",
        "TGT_GAP_C": d.get("tgt_gap_c") or "—",
        "PEER_N": str(int(d.get("peer_n") or 0)),
        "REV_NOW": d["rev_now"],
        "REV_GATE": d["rev_gate"],
        "REV_PCT": str(int(d["rev_pct"])),
        "REV_PCT_CLAMP": str(min(100, int(d["rev_pct"]))),
        "SUPPORT_CLASS": "down" if d.get("support_ok") else "amber",
        "SUPPORT_TEXT": d["support_text"],
        "RULER_TITLE": ruler_title,
        "RULER_MARKERS_HTML": _build_ruler_markers(d.get("ruler_markers") or []),
        "M1_K": d["m4"][0][0],
        "M1_V": d["m4"][0][1],
        "M2_K": d["m4"][1][0],
        "M2_V": d["m4"][1][1],
        "M3_K": d["m4"][2][0],
        "M3_V": d["m4"][2][1],
        "M4_K": d["m4"][3][0],
        "M4_V": d["m4"][3][1],
        "M1_TINT": tints[0],
        "M2_TINT": tints[1],
        "M3_TINT": tints[2],
        "M4_TINT": tints[3],
        "CALLOUT_CLS": "is-em" if is_em else "",
        "ACTION_CALLOUT": html.escape(
            str(d.get("action_callout") or ("興櫃量小價差大，緊盯月營收門檻" if is_em else "等待站回大量支撐或外資賣壓縮手"))
        ),
        "PEER_CHAIN": d["peer_chain"],
        "PEERS_HTML": peers_html,
        "MOAT_TEXT": d["moat_text"],
        "RISK_TEXT": d["risk_text"],
        "EXTRA_STRIP_TITLE": d.get("extra_title")
        or ("興櫃量能與進度" if is_em else "融資與10日籌碼・關鍵日"),
        "EXTRA_STRIP_HTML": _extra_strip_html(d, emerging=is_em),
        "FOOTER_TEXT": footer,
    }
    page_html = HTML_TEMPLATE
    for k, v in rep.items():
        page_html = page_html.replace("{{" + k + "}}", str(v))
    return page_html


def render_flagship_html(p: Dict[str, Any]) -> str:
    """單元測試／預覽：payload → HTML。"""
    return fill_flagship_html(payload_to_card(p))


# 模板字級不動；只有真的溢出（數字／％會被 ellipsis 吃掉）的那一行才逐 0.5px 縮，下限 9.5px
_AUTOFIT_JS = """async () => {
  await document.fonts.ready;
  // 籌碼列：一行放不下時改兩列「外資 ■■■■■／投信 ■■■■■」，標籤不跟方塊拆開
  for (const row of document.querySelectorAll('.flow-blocks-row')) {
    for (const s of row.children) s.style.whiteSpace = 'nowrap';
    if (row.scrollWidth > row.clientWidth + 1) {
      row.style.flexWrap = 'nowrap';
    }
  }
  // 2×2 格的副行是單行資訊，不准把「元」「億」擠成孤字行
  for (const el of document.querySelectorAll('.d3-grid .cell-sub')) {
    el.style.whiteSpace = 'nowrap';
  }
  for (const el of document.querySelectorAll('.stock-title, .stock-sub, .cell-v, .cell-sub, .m4-v, .callout-bar')) {
    let fs = parseFloat(getComputedStyle(el).fontSize);
    while (el.scrollWidth > el.clientWidth + 0.5 && fs > 22) {
      fs -= 0.5;
      el.style.fontSize = fs + 'px';
    }
  }
}"""


def render_single_card(d: Dict[str, Any], output_png: str) -> str:
    page_html = fill_flagship_html(d)
    out = str(output_png)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    from playwright.sync_api import sync_playwright

    # 2GB 機：兩人同時查股也只准一顆 chromium
    with _CHROMIUM_LOCK, sync_playwright() as p:
        browser = p.chromium.launch(
            args=["--disable-dev-shm-usage", "--no-sandbox", "--disable-gpu"]
        )
        try:
            page = browser.new_page(
                viewport={"width": VIEW_W, "height": VIEW_H},
                device_scale_factor=DPR,
            )
            page.set_content(page_html, wait_until="networkidle", timeout=15000)
            page.evaluate(_AUTOFIT_JS)
            page.screenshot(path=out, full_page=False)
        finally:
            browser.close()
    return out


_CHROMIUM_LOCK = threading.Lock()


def render_flagship_png(
    stock_id: str,
    save_path: str,
    *,
    db_path: Optional[str] = None,
    as_of: Optional[str] = None,
    payload: Optional[Dict[str, Any]] = None,
    live_close: Optional[float] = None,
    live_pct: Optional[float] = None,
    card_risk: Optional[Dict[str, Any]] = None,
) -> str:
    path = db_path or os.environ.get("WAYNE_DB_PATH") or "data/wayne_market.db"
    data = payload or build_flagship_payload(
        path, stock_id, as_of=as_of, live_close=live_close, live_pct=live_pct,
        card_risk=card_risk,
    )
    return render_single_card(payload_to_card(data), save_path)


def main() -> None:
    db = os.environ.get("WAYNE_DB_PATH") or "data/wayne_market.db"
    out = Path("/opt/cursor/artifacts/lookup-flagship")
    out.mkdir(parents=True, exist_ok=True)
    for sid in ("2383", "3595"):
        path = out / f"flagship_{sid}.png"
        render_flagship_png(sid, str(path), db_path=db, as_of="20261118")
        print(path, path.stat().st_size)


if __name__ == "__main__":
    main()
