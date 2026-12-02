#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本機預覽：話筒「結論置頂」改版前後對照（不上 Render／不搶 getUpdates）。"""
from __future__ import annotations

import html as html_lib
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path("/opt/cursor/artifacts/phone_focus_preview")
FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
FONT_B = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"

# 手機對話框約 18 全形字寬（≈360px @ 20px/字）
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
先看名單；滿五星才按表買，沒向上最多兩星。
1. 2880 華南金　★★☆☆☆　41.55
　格局剛脫離零　先等（日線偏空）
2. 2887 台新金　★★☆☆☆　19.85
　格局剛脫離零　先等（日線偏空）
3. 2891 中信金　★★☆☆☆　39.20
　格局剛脫離零　先等
規則：昨零今離；只列前8；未收不進官方。""",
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
最強族　玻璃陶瓷　法人 +71,899張
1. 1802 台玻　上市　龍頭
2. 1806 冠軍
3. 1815 …
賣超居首　電子零組件　法人 −xx張
1. …　2. …
單位：張＝證交所產業三大法人合計（非分點）
用途：大盤輪動對照；個股同業請看產業卡
現貨齊到 11/26；名單只認法人日，不排空殼 0 張。""",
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
輪動進次產業｜次級距20高 −10.7%｜還沒點名
近100日流入第一：金控42／面板13／航運12
（觀察佔比升降，不是買訊；切入仍看黃金買點）
官方收11/26｜法人日11/03""",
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
結論：今天沒有過閘可買；先看復原觀察（買訊被擋 19）。
regime=bear｜加權 11/17 收 40,092
真可買：（空）
復原觀察前8：
2317鴻海〔leave_zero/winrate〕
3135凌航〔winrate〕
4967十銓〔winrate〕
4973廣穎〔winrate〕
5471松翰〔winrate〕
6136富爾特〔winrate〕
6409旭隼〔winrate〕
7805威聯通〔winrate〕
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
大方向　空方壓力　｜　短線　還在往下
月線下 4.8%。季線下。離年高 21.4%。
個股站上月線 10%。前一日融資減 491.4 億
夜盤對照　費半+4.71%(12/01)　台指夜+0.71%　電子夜+1.05%
環境：盤中不怕；今天沒有外資賣得更兇；害怕沒特別變化
（觀察／預警還在測試；非買訊）""",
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
跟台積電：過頸線、量縮＝大盤答案；個股買回測、勿追。
絕對低 11/23 35442（他自己釘）。
⚠ 他文若落後加權開市日，先對圖上現價／最新柱。
（非買訊；選股仍看高低卡黃金買點）""",
    },
}


def _disp_w(s: str) -> int:
    return sum(2 if ord(c) > 127 else 1 for c in s)


def wrap_phone(text: str, width: int = BUBBLE_MAX) -> list[str]:
    lines: list[str] = []
    for raw in str(text or "").splitlines():
        if not raw.strip():
            lines.append("")
            continue
        buf = ""
        for ch in raw:
            trial = buf + ch
            if _disp_w(trial) > width * 2:
                if buf:
                    lines.append(buf)
                buf = ch
            else:
                buf = trial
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
    # estimate heights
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
        "左＝現在　右＝未來（結論置頂；尚未上話筒）",
        font=f_meta,
        fill="#9aa3b2",
    )

    def bubble(x0: int, y0: int, lines: list[str], label: str, accent: str) -> None:
        h = 28 + len(lines) * line_h + 28
        # label
        dr.text((x0, y0 - 22), label, font=f_lab, fill=accent)
        # bubble
        dr.rounded_rectangle(
            (x0, y0, x0 + col_w, y0 + h),
            radius=16,
            fill="#2a2f3a",
            outline="#3d4554",
        )
        y = y0 + 14
        for ln in lines:
            fill = "#f2f4f8"
            if ln.startswith("結論") or "此刻最像" in ln or "最強族" in ln:
                fill = "#7ddea0"
            if ln.startswith("⚠") or "非買訊" in ln:
                fill = "#c9b48a"
            dr.text((x0 + 14, y), ln, font=f_body, fill=fill)
            y += line_h

    y0 = header_h + 10
    bubble(PAD, y0, before_lines, "現在（難抓重點）", "#e8a0a0")
    bubble(PAD + col_w + gap, y0, after_lines, "未來（結論置頂）", "#7ddea0")

    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"preview_{key}.png"
    im.save(path, "PNG", optimize=True)
    return path


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    paths = []
    for key, sample in SAMPLES.items():
        p = render_pair(key, sample)
        paths.append(p)
        print("wrote", p)

    # overview strip: titles only pointing to files
    md = OUT / "README.md"
    lines = [
        "# 話筒「結論置頂」預覽（未上話筒）",
        "",
        "原則：第一行＝鈕名＋結論／檔數；名單緊接；規則／免責縮最後一行。",
        "分隔線少用；同一句「先等／非買訊」不每檔重貼。",
        "",
    ]
    for key, sample in SAMPLES.items():
        lines.append(f"## {sample['title']}")
        lines.append(f"![{key}](preview_{key}.png)")
        lines.append("")
        lines.append("**未來文案（可改）：**")
        lines.append("```")
        lines.append(sample["after"].rstrip())
        lines.append("```")
        lines.append("")
    md.write_text("\n".join(lines), encoding="utf-8")
    print("wrote", md)


if __name__ == "__main__":
    main()
