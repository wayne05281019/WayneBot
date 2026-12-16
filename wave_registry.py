# -*- coding: utf-8 -*-
"""波浪與型態的唯一編碼表。引擎、靜態圖、網頁左右欄與編碼庫都讀這份。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional


def _row(
    code: str,
    name: str,
    side: str,
    confirm: str,
    measure: str,
    midway: str,
    kind: str,
) -> Dict[str, str]:
    return {
        "code": code,
        "name": name,
        "side": side,
        "confirm": confirm,
        "measure": measure,
        "midway": midway,
        "kind": kind,
    }


_PATTERNS: List[Dict[str, str]] = [
    _row("DOUBLE_BOTTOM", "W底／雙重底", "bull", "兩低接近，收盤站上頸線且量能放大", "頸線到極值的垂直高度 H，目標 1.00x／1.382x／1.618x", "突破頸線後中途走 a-b-c 回測頸線，守穩再攻", "pattern"),
    _row("TRIPLE_BOTTOM", "三重底", "bull", "三低接近，收盤站上頸線", "同上，H＝頸線到極值", "突破後 a-b-c 回測或 3-3-5 橫盤", "pattern"),
    _row("HNS_BOTTOM", "頭肩底", "bull", "頭低於兩肩，收盤站上頸線", "H＝頸線到頭部", "突破後 a-b-c 回測頸線", "pattern"),
    _row("COMPOUND_HNS_B", "複合頭肩底", "bull", "頭部在中、左右各兩肩；頸線取肩與頭之間的反向轉折連線", "H＝該頸線到頭部", "突破後 a-b-c 回測頸線", "pattern"),
    _row("ROUNDING_BOTTOM", "圓弧底", "bull", "弧底量縮、右緣放量站上弧緣", "H＝弧緣到弧底", "站上弧緣後 a-b-c 回測", "pattern"),
    _row("CUP_WITH_HANDLE", "杯柄", "bull", "杯緣回撤後柄部量縮，放量站上杯緣", "H＝杯緣到杯底；旗桿另計 1.0x", "突破杯緣後 a-b-c 回測", "pattern"),
    _row("V_BOTTOM", "V轉底", "bull", "急跌後短日收回大部分跌幅", "H＝左高到極值", "站回左高後 3-3-5 整理", "pattern"),
    _row("ISLAND_BOTTOM", "島狀反轉底", "bull", "向下與向上跳空都大於 1.2%", "H＝頸線到島底", "跳空回來後 a-b-c 回測缺口", "pattern"),
    _row("DOUBLE_TOP", "M頭／雙重頂", "bear", "兩高接近，收盤跌破頸線", "H＝頸線到極值，下看 1.00x／1.382x／1.618x", "跌破後 a-b-c／W-X-Y 弱勢反彈，不過頸線才進空頭浪 3", "pattern"),
    _row("TRIPLE_TOP", "三重頂", "bear", "三高接近，收盤跌破頸線", "同上", "跌破後弱勢反彈不過頸線", "pattern"),
    _row("HNS_TOP", "頭肩頂", "bear", "頭高於兩肩，收盤跌破頸線", "H＝頸線到頭部", "跌破後 a-b-c 反抽頸線", "pattern"),
    _row("COMPOUND_HNS_T", "複合頭肩頂", "bear", "頸線取左右肩與頭部之間的反向轉折連線", "H＝該頸線到頭部", "跌破後弱勢反彈不過頸線", "pattern"),
    _row("ROUNDING_TOP", "圓弧頂", "bear", "弧頂量縮，收盤跌破弧緣", "H＝弧頂到弧緣", "跌破後 a-b-c 反抽", "pattern"),
    _row("DIAMOND_TOP", "鑽石頂", "bear", "振幅先擴後收", "下軌為第一目標", "跌破下軌後弱勢反彈", "pattern"),
    _row("BROADENING", "擴散喇叭", "bear", "振幅逐段放大", "下軌為觀察", "區間內 W-X-Y，跌破下軌才當空", "pattern"),
    _row("INVERTED_V", "倒V頂", "bear", "急漲後短日吐回大部分漲幅", "H＝極值到左低", "跌破左低後 a-b-c 反抽", "pattern"),
    _row("ISLAND_TOP", "島狀反轉頂", "bear", "向上與向下跳空都大於 1.2%", "H＝島頂到頸線", "跳空離開後 a-b-c 反抽缺口", "pattern"),
    _row("TRIANGLE_SYM", "對稱三角", "both", "高低點收斂，內部 3-3-3-3-3", "突破方向的等幅＝三角最寬處", "區間走到總長 2/3～3/4 才表態", "pattern"),
    _row("TRIANGLE_ASC", "上升三角", "bull", "高點平、低點墊高", "箱高為等幅", "內部 3-3-3-3-3", "pattern"),
    _row("TRIANGLE_DESC", "下降三角", "bear", "低點平、高點下移", "箱高為等幅", "內部 3-3-3-3-3", "pattern"),
    _row("LEADING_DIAGONAL", "引導楔形", "both", "只出現在浪 1 或浪 A，允許 1-4 重疊", "走完後看浪 2／B 深回測", "楔形內五小波", "pattern"),
    _row("ENDING_DIAGONAL", "終結楔形", "both", "只出現在浪 5 或浪 C，量縮且背離", "破軌目標 100% 回到楔形起點", "楔形內五小波後破軌", "pattern"),
    _row("BULL_FLAG", "多頭旗型", "bull", "旗桿後回撤不超過 50% 且量縮", "1.0x 旗桿等幅", "突破旗面後 a-b-c 回測", "pattern"),
    _row("BEAR_FLAG", "空頭旗型", "bear", "旗桿後反彈不超過 50% 且量縮", "1.0x 旗桿等幅", "跌破旗面後弱勢反彈", "pattern"),
    _row("BOX_RANGE", "兩分盤箱型", "both", "區間內高低反覆，內部 W-X-Y", "上緣／下緣，不追突破", "區間內 W-X-Y 到 2/3～3/4 表態", "pattern"),
    _row("BROKEN_BOTTOM", "破底翻觀察", "bull", "跌破前低後迅速收復", "回到跌破前的平台上緣", "收復後 a-b-c 回測破底處", "pattern"),
]

_WAVES: List[Dict[str, str]] = [
    _row("IMPULSE_BULL", "多頭五浪推動", "bull", "第 3 浪不是最短，浪 1 與浪 4 不重疊", "浪 1 幅度的 0.618x／1.000x／1.618x", "第 1／3 浪中途遇次級 4 小波；第 4 浪走完 a-b-c 或收斂三角再攻第 5 浪", "wave"),
    _row("EXTENDED_WAVE", "延伸浪", "bull", "帶量站上 1.618x、沒有頂背離、高檔已有次級第 4 小波", "2.00x／2.618x／3.618x，停利墊到次級第 4 小波低點", "延伸段中途仍有次級 4 小波整理", "wave"),
    _row("TRUNCATED_5TH", "失敗第五浪", "bear", "內部走滿 5 小波但未過第 3 浪極值，帶量跌破 5-4", "跌破 5-4 後看回吐", "失敗後中途 a-b-c 反抽 5-4", "wave"),
    _row("IMPULSE_BEAR", "空頭五浪主跌", "bear", "第 3 浪不是最短", "浪 1 跌幅的 0.618x／1.000x／1.618x", "主跌初段嚴守停損，禁止攤平", "wave"),
    _row("MAJOR_WAVE2_PULLBACK", "大浪(2)回測", "bull", "大浪(1)完成後的回測", "回測 0.500～0.618，極限 0.786", "回測帶內 b-a／b-b／b-c", "wave"),
    _row("BOTTOM_ABC_BOUNCE", "底部 A-B-C 反彈", "bull", "空頭五浪走完後的反彈", "A 波幅度的 0.618x／1.000x", "B 波走完 b-a／b-b／b-c 後，C 波中途 5 小波", "wave"),
    _row("CORRECTIVE_ABC", "三波段修正 A-B-C", "both", "修正三段", "A 波幅度", "B 波回測後 C 波中途 5 小波", "wave"),
    _row("B_SPRING_C_BREAKOUT", "B波量縮假跌破後穿頭", "bull", "B 波跌破前低不超過 5% 且量能小於 A 波 0.8 倍，再站回前低", "C 波看 A 波高點與 1.0x", "站回後中途 5 小波脈動", "wave"),
    _row("DIAGONAL_LEAD", "引導楔形", "both", "僅浪 1 或浪 A，允許 1-4 重疊", "走完後浪 2／B 深回測", "楔形內五小波", "wave"),
    _row("DIAGONAL_END", "終結楔形", "both", "僅浪 5 或浪 C，量縮背離", "破軌回到楔形起點", "破軌前五小波", "wave"),
    _row("FALLBACK_FIB_BOX", "黃金分割箱型", "both", "起點未過，不標 1-2-3-4-5", "箱型上緣與下緣", "區間內 W-X-Y 或 3-3-3-3-3", "wave"),
    _row("FALLBACK_VPA", "爆量區間防線", "both", "波動受限或爆量守價", "爆量日的高低", "區間內 W-X-Y", "wave"),
    _row("EX_RIGHTS_HOLD", "除權息跳空豁免", "both", "除權息缺口，不當破防、不當空頭起跌", "缺口補償後的原結構目標", "沿原結構的中途路徑，缺口本身不是轉折", "wave"),
    _row("CHART_PATTERN", "經典型態", "both", "型態條件見各編碼", "頸線到極值的 H", "突破或跌破頸線後的 a-b-c", "wave"),
]

_SUBS: List[Dict[str, str]] = [
    _row("5-3-5", "鋸齒修正", "both", "A、C 為五波，B 為三波", "C 常接近 A 的 1.0x", "C 波中途五小波", "sub"),
    _row("3-3-5 [FLAT_REGULAR]", "一般平台", "both", "B 回到 A 起點附近", "C 接近 A 的 1.0x", "平台內三段", "sub"),
    _row("3-3-5 [FLAT_EXPANDED]", "擴張平台", "both", "B 越過 A 起點，C 越過 A 終點", "C 超過 A", "穿頭後的回測", "sub"),
    _row("3-3-5 [FLAT_RUNNING]", "奔走平台", "bull", "B 強、C 不創新低", "沿趨勢方向的保守目標", "失敗 C 後沿原趨勢", "sub"),
    _row("5-3-5-3-5-3-5", "雙鋸齒", "both", "兩段鋸齒以 X 連接", "Y 接近 W", "Y 波中途五小波", "sub"),
    _row("3-3-3-3-3", "收斂三角 a-b-c-d-e", "both", "五段收斂", "突破方向的三角寬度", "e 浪附近表態", "sub"),
    _row("5-3-5-3-5", "五小波 i-ii-iii-iv-v", "both", "推動、延伸或楔形的內部", "第 iii 不是最短", "iv 小波整理後 v", "sub"),
    _row("W-X-Y", "雙三複合", "both", "兩段三波以 X 連接", "Y 接近 W", "Y 段內部三波", "sub"),
    _row("W-X-Y-X-Z", "三三複合", "both", "三段三波", "Z 接近 W", "Z 段內部三波", "sub"),
]

_W4: List[Dict[str, str]] = [
    _row("STATE_A_STANDARD", "標準 A-B-C", "both", "第 4 浪三段修正", "不與浪 1 重疊", "c 完成後看第 5 浪", "wave4"),
    _row("STATE_B_TRUNCATED_C", "失敗 C", "bull", "4-c 高於 4-a，賣壓衰竭", "站上 4-b 才確認第 5 浪", "失敗 C 後的回測", "wave4"),
    _row("STATE_C_TRIANGLE", "收斂三角 4-a～4-e", "both", "五段收斂", "e 後看第 5 浪", "三角內部", "wave4"),
    _row("STATE_FLAT", "3-3-5 平台", "both", "平台修正", "C 接近 A", "平台三段", "wave4"),
    _row("STATE_BROKEN", "測底已撤", "both", "b-a／b-b／b-c 守不住", "改看失效線", "撤守後的 a-b-c", "wave4"),
]

WAVE_AND_PATTERN_REGISTRY: List[Dict[str, str]] = _PATTERNS + _WAVES + _SUBS + _W4
_BY_CODE = {row["code"]: row for row in WAVE_AND_PATTERN_REGISTRY}


def entry(code: str) -> Optional[Dict[str, str]]:
    return _BY_CODE.get(str(code or ""))


def name_of(code: str, default: str = "") -> str:
    row = entry(code)
    if row:
        return row["name"]
    return default or str(code or "")


def midway_for(code: str) -> str:
    row = entry(code)
    return str(row["midway"]) if row else ""


def catalog() -> List[Dict[str, str]]:
    rows: List[Dict[str, str]] = []
    for row in WAVE_AND_PATTERN_REGISTRY:
        item = dict(row)
        item["zh_name"] = row["name"]
        item["direction"] = row["side"]
        item["confirm_rule"] = row["confirm"]
        item["target_formula"] = row["measure"]
        item["midway_template"] = row["midway"]
        rows.append(item)
    return rows


def display_name(mode: str, pattern_name: str = "") -> str:
    if pattern_name:
        return pattern_name
    return name_of(mode, "結構觀察")
