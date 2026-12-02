#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本機預覽：話筒「結論置頂」中等密度（不上 Render／不搶 getUpdates）。

密度原則：第一行結論 → 必要事實 3～8 行 → 規則／免責一行收尾。
不多到要翻半頁，不少到只剩標題。
"""
from __future__ import annotations

import html as html_lib
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path("/opt/cursor/artifacts/phone_focus_preview")
FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
FONT_B = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"

PHONE_W = 420
PAD = 18
BUBBLE_MAX = 18  # 全形字寬


SAMPLES: dict[str, dict[str, str]] = {
    "leave_zero": {
        "title": "剛脫離零",
        "before": """剛脫離零
高低卡昨獲利貼零、今天離開 0（實綠第一天），上市櫃興櫃都算。趨勢已向上的排前面。滿五星＝按表該買。四星＝趨勢已向上且獲利還在帶、沒少追。還沒向上最高兩星。只列前8檔。未收盤不寫進官方收。
早報＝昨收掃描＋量≥1000張。
查股藍▲＝現在查（可含盤中）。
剛脫離零＝全市場雷達。
圖上有箭，早報不一定有。
1. 2880 華南金　★★☆☆☆
現價 41.55（-0.50 / -1.19%）
格局　剛脫離零
今天先看表，先等
日線還偏空（獲利 -2.8%、月乖離 -9.3%）。今天先看表，先等。
收盤　44.20　漲跌　—
量能　12,256張　量比　0.73×
2. 2887 台新金　★★☆☆☆
現價 19.85
格局　剛脫離零
今天先看表，先等
日線還偏空。今天先看表，先等。""",
        "after": """剛脫離零　8檔　★最高2
滿五星才按表買；沒向上最多兩星。先看名單。
1. 2880 華南金　★★☆☆☆　41.55（-1.19%）
　剛脫離零｜先等｜日線偏空（獲利-2.8%）
　量 12,256張　0.73×
2. 2887 台新金　★★☆☆☆　19.85
　剛脫離零｜先等｜日線偏空
3. 2891 中信金　★★☆☆☆　39.20
　剛脫離零｜先等
規則：昨零今離；只列前8；未收不進官方。""",
    },
    "dongzhu": {
        "title": "洞燭先機",
        "before": """還在洞燭。同一顆「離開洞燭先機」回主選單。
洞燭先機
┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈
官方收 2026/11/26（四）
法人日 2026/11/03（二）
查詢 2026/12/02（三）
盤中 11:03
┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈
近100日流入第一名
金控 42天
LCD／TFT面板 13天
航運 12天
…
┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈
此刻最像
電信服務
層級 主→次
主產業 電子下游
次產業 電信服務 ·輪動
輪動進次產業 電信服務
流入第一 2天
佔比升還沒第一＝先機
次級距20高 −10.7%
還沒點名
金控／銀行當停車格，略過""",
        "after": """洞燭　此刻最像　電信服務
輪動進次產業｜流入第一 2天｜次級距20高 −10.7%｜還沒點名
主→次：電子下游 → 電信服務
近100日流入第一：金控42／面板13／航運12／塑膠7
金控／銀行當停車格，略過。
官方收11/26｜法人日11/03
（觀察佔比升降，不是買訊；切入仍看黃金買點）""",
    },
    "biaoke": {
        "title": "飆大",
        "before": """還在飆大。同一顆「離開飆大」回主選單。
飆大現在在講
最新　11/26 晚上 20:03
他文 2026-11-28 10:43　加權已收 2026-12-01（台北）
⚠ 主述可能已脫離現況—他文落後加權2開市日；他文距今3開市日。請先對圖上現價／最新柱，勿當今日現況。

大盤
台積電量價結構昨天開始出現初步籌碼沉澱訊號，排除最差波浪規劃結構abc-x-abc會持續破底到3萬以下的走勢波浪位階規劃可能性。如果能完全理解我的邏輯思維，你在股市贏95~99%的交易者……（後略長文）
非買訊。非買訊。勿當操作句。""",
        "after": """飆大現在在講　12/02
頸線 41500｜本週 41500～43000 整理｜不易大拉回
台積電：過頸線、量縮＝大盤答案；個股買回測、勿追
絕對低 11/23 35442（他自己釘）
⚠ 他文若落後加權開市日，先對圖上現價／最新柱
（非買訊；選股仍看高低卡黃金買點）""",
    },
    "money_flow": {
        "title": "資金輪動",
        "before": """現貨齊到 2026/11/26（四），但法人淨額停在 2026/11/03（二）；輪動／買賣超只認法人日，不准用空殼現貨日排出 0 張假排名。
┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈
盤後資金輪動　2026/11/03（二）
┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈
現貨齊到 2026/11/26（四），但法人淨額停在 2026/11/03（二）；輪動／買賣超只認法人日，不准用空殼現貨日排出 0 張假排名。
┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈
單位：張（證交所產業別加總三大法人，非分點）
用途：大盤輪動對照，不是個股同業鏈；個股比價請看產業卡
┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈
盤後最強族｜玻璃陶瓷法人買超居首
玻璃陶瓷
法人 +71,899張
1. 1802 台玻　龍頭
2. 1815 …
前幾名買超
前幾名賣超""",
        "after": """資金輪動　法人日 11/03（盤後）
最強族　玻璃陶瓷　+71,899張
1. 1802 台玻　龍頭　2. 1806 冠軍　3. 1815 …
賣超居首　電子零組件　−xx張
1. …　2. …
單位：張＝產業三大法人合計（非分點）｜對照大盤輪動，個股同業看產業卡
現貨齊到 11/26；名單只認法人日，不排空殼 0 張。""",
    },
    "combo": {
        "title": "綜合篩選",
        "before": """綜合篩選・復原路　11/17 漏斗
regime=bear｜加權 11/17 收 40,092
真可買 n=0｜復原觀察 n=24｜處置擋 0
┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈
真可買（過硬閘＋三種買訊；可空）
（空）
┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈
復原觀察
·買訊被擋 19：2317 鴻海〔leave_zero/winrate〕
3135 凌航〔winrate〕
4967 十銓〔winrate〕
…
┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈
進場節點對質
…""",
        "after": """綜合篩選　11/17　真可買 0｜觀察 24｜處置擋 0
結論：今天沒有過閘可買；先看復原觀察（買訊被擋 19）
regime=bear｜加權收 40,092
真可買：（空）
復原觀察前6：2317鴻海｜3135凌航｜4967十銓｜4973廣穎｜5471松翰｜6136富爾特
（非買訊；熊市漏斗；不准合成總分）""",
    },
    "market": {
        "title": "台股大盤",
        "before": """📊 台股大盤
截至　　　2026/11/26（四）　盤中
漲跌家數、法人仍依庫內最近完整日
夜盤對照　費半+4.71%　台指夜+0.71%　電子夜+1.05%（費半12/01／台指夜11/26／電子夜11/26；美股時區標費半來源）

────────────────
環境觀察｜觀察／預警（還在測試）
盤中，市場不怕。
今天沒有外資賣得更兇的股票。
害怕這件事今天沒特別變化。
大方向　　🔴 空方壓力
短線　　　🔴 還在往下
下跌風險　🔴 往下跌的風險偏高，75 分，100 分最危險。
月線下 4.8%。季線下。
近5日 +1.9%。
離年高 21.4%。
量是平常的 0.86 倍。
個股站上月線 10%。
前一日融資 減 491.4 億
加權指數
收盤　　　41,120""",
        "after": """台股大盤　11/26收 41,120　短線仍偏空
結論：空方壓力｜下跌風險 75｜近5日+1.9%｜量0.86×
大方向　空方｜短線往下｜月線下4.8%｜離年高21.4%
站上月線 10%｜融資減 491.4 億
夜盤　費半+4.71%(12/01)　台指夜+0.71%　電子夜+1.05%
環境：盤中不怕；外資沒更兇賣超
（觀察／預警還在測試；非買訊）""",
    },
    "lookup_risk": {
        "title": "查股・小心高檔",
        "before": """⚠ 小心＋高檔觀察　2383（非買訊・非假機率％・非發明頂價）
環境　大盤偏空　道瓊-0.98%　VIX 19.3　費半+4.71%
覆巢之下：好股票也先降風險，不要只看個股故事。
夜盤對照　費半+4.71%　台指夜+1.76%　電子夜+1.43%（費半12/01／台指夜12/02／電子夜12/02；美股時區標費半來源）
高檔／回檔帶（事實觀察・待黃回測對質浪頂後才升級）
・相對60低已＋48.8%（高檔浮盈區・回檔風險升高）
・今日高4510.00→現4180.00已回7.3%（當日給回）
・前波低點線已破（持有風險升高・非買訊）
・漲多了，今天別追
目標＝練到能標「大概衝到哪容易耗盡、回檔常見帶、哪裡像止穩反彈」；現在未過閘＝不報假頂價、不報幾天跌幾％。""",
        "after": """⚠ 小心＋高檔　2383　今天別追（非買訊）
先降風險：60低＋48.8%｜今高4510→現4180已回7.3%｜前波低點線已破
環境　大盤偏空　道瓊-0.98%　VIX19.3　費半+4.71%
夜盤　費半+4.71%(12/01)　台指夜+1.76%　電子夜+1.43%(12/02)
覆巢之下：好股票也先降風險。
（事實觀察；未過閘不報假頂價／假跌幾％）""",
    },
    "daytrade": {
        "title": "當沖",
        "before": """⚡ 當沖靈感（盤中）
現在盤中。這是盤中節奏名單，不是黃金買點、不是記買入建議。下面的＋3%、＋6%、均價停損，是用收盤乘比例的推算，不是現價、不是成交價。只列此刻漲幅 2%～8.5%；對不上現價的不列。現價旁邊小字是報價幾點幾分。
────────────────
今天沒有。盤中對不上現價。""",
        "after": """當沖靈感（盤中）　今天沒有
只列此刻漲幅 2%～8.5%；對不上現價的不列。
＋3%／＋6%／均價停損＝收盤比例推算，不是現價成交。
（盤中節奏，不是黃金買點）""",
    },
    "wave4": {
        "title": "次級四浪",
        "before": """次級四浪（觀察非買訊）
① 打代號／股名：辨識後請你確認，
一次兩張：次級四浪圖＋結構圖（同路上大量區日）。
② 實質十檔：有實質獲利，
最優先出10檔＋次級四浪圖，可翻頁。
盤中距離用現價；圖用已收日K。
買訊仍只認獲利剛離零／已過閘紅箭頭。""",
        "after": """次級四浪（觀察・非買訊）
① 打代號：確認後出次級四浪圖＋結構圖
② 實質十檔：有實質獲利優先，可翻頁
盤中距離用現價；圖用已收日K
買訊仍只認剛離零／已過閘紅箭頭""",
    },
}


def _disp_w(s: str) -> int:
    return sum(2 if ord(c) > 127 else 1 for c in s)


def wrap_phone(text: str, width: int = BUBBLE_MAX) -> list[str]:
    """依句讀／全形空白折行；不准從數字或股名中間硬切。"""
    max_w = width * 2
    breaks = set("　 、。；：，｜|/／（）()・·")
    lines: list[str] = []
    for raw in str(text or "").splitlines():
        if not raw.strip():
            lines.append("")
            continue
        buf = ""
        last_break = -1
        for ch in raw:
            trial = buf + ch
            if _disp_w(trial) > max_w:
                if last_break >= 0:
                    lines.append(buf[: last_break + 1].rstrip())
                    buf = buf[last_break + 1 :] + ch
                    last_break = -1
                    for i, c in enumerate(buf):
                        if c in breaks:
                            last_break = i
                else:
                    if buf:
                        lines.append(buf)
                    buf = ch
                    last_break = -1
            else:
                buf = trial
                if ch in breaks:
                    last_break = len(buf) - 1
        if buf:
            lines.append(buf)
    return lines


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    path = FONT_B if bold else FONT
    try:
        return ImageFont.truetype(path, size=size, index=0)
    except Exception:
        return ImageFont.truetype(
            "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf", size=size
        )


def strip_tags(s: str) -> str:
    return html_lib.unescape(re.sub(r"<[^>]+>", "", s))


def _line_fill(ln: str) -> str:
    if (
        ln.startswith("結論")
        or ln.startswith("先降風險")
        or "此刻最像" in ln
        or "最強族" in ln
        or "頸線" in ln
    ):
        return "#7ddea0"
    if ln.startswith("⚠") or "非買訊" in ln or ln.startswith("（"):
        return "#c9b48a"
    return "#f2f4f8"


def render_pair(key: str, sample: dict[str, str]) -> Path:
    title = sample["title"]
    before_lines = wrap_phone(strip_tags(sample["before"]))
    after_lines = wrap_phone(strip_tags(sample["after"]))

    f_title = _font(22, True)
    f_lab = _font(16, True)
    f_body = _font(15)
    f_meta = _font(13)

    col_w = PHONE_W
    gap = 24
    header_h = 70
    line_h = 24
    bh = 28 + len(before_lines) * line_h + 28
    ah = 28 + len(after_lines) * line_h + 28
    content_h = max(bh, ah)
    img_h = header_h + content_h + 50
    img_w = col_w * 2 + gap + PAD * 2

    im = Image.new("RGB", (img_w, img_h), "#1a1d24")
    dr = ImageDraw.Draw(im)
    dr.text((PAD, 16), f"話筒預覽｜{title}", font=f_title, fill="#f2f4f8")
    dr.text(
        (PAD, 44),
        "左＝現在　右＝未來（中等密度；尚未上話筒）",
        font=f_meta,
        fill="#9aa3b2",
    )

    def bubble(x0: int, y0: int, lines: list[str], label: str, accent: str) -> None:
        h = 28 + len(lines) * line_h + 28
        dr.text((x0, y0 - 22), label, font=f_lab, fill=accent)
        dr.rounded_rectangle(
            (x0, y0, x0 + col_w, y0 + h),
            radius=16,
            fill="#2a2f3a",
            outline="#3d4554",
        )
        y = y0 + 14
        for ln in lines:
            dr.text((x0 + 14, y), ln, font=f_body, fill=_line_fill(ln))
            y += line_h

    y0 = header_h + 10
    bubble(PAD, y0, before_lines, "現在", "#e8a0a0")
    bubble(PAD + col_w + gap, y0, after_lines, "未來（中等）", "#7ddea0")

    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"preview_{key}.png"
    im.save(path, "PNG", optimize=True)
    return path


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for key, sample in SAMPLES.items():
        p = render_pair(key, sample)
        print("wrote", p)

    md = OUT / "README.md"
    lines = [
        "# 話筒「結論置頂」中等密度預覽（未上話筒）",
        "",
        "原則：第一行結論 → 必要事實數行 → 規則／免責一行。",
        "六鈕＋查股小心高檔＋當沖／次級四浪補看。",
        "",
    ]
    for key, sample in SAMPLES.items():
        lines.append(f"## {sample['title']}")
        lines.append(f"![{key}](preview_{key}.png)")
        lines.append("")
        lines.append("```")
        lines.append(sample["after"].rstrip())
        lines.append("```")
        lines.append("")
    md.write_text("\n".join(lines), encoding="utf-8")
    print("wrote", md)


if __name__ == "__main__":
    main()
