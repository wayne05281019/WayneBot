# -*- coding: utf-8 -*-
"""38 大一級輪動看板（CONCEPT 橫向層）定義、掛載與查詢。

不改動 12×44 CORE_CHAIN 底層；不覆寫 SEED_YAML／is_manual_override。
股本單位：stocks.capital_twd＝新台幣元；股本(億)＝capital_twd/1e8。
總市值(億)＝(capital_twd/10)×最新收盤／1e8（面額 10 元假設）。
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from theme_taxonomy import (
    SRC_HEURISTIC,
    SRC_MANUAL,
    SRC_SEED,
    TAG_CONCEPT,
    TAG_CORE,
    _connect,
    _now_iso,
    ensure_theme_taxonomy_tables,
    upsert_mapping,
)

# ---------------------------------------------------------------------------
# 38 CONCEPT 定義
# ---------------------------------------------------------------------------

WARZONE = {
    1: "戰區1_實體AI與前沿科技",
    2: "戰區2_AI算力高速互連與機櫃",
    3: "戰區3_PCB全鏈與上游缺料",
    4: "戰區4_半導體全段拆解",
    5: "戰區5_能源太陽能儲能與循環",
    6: "戰區6_電子零組件生技與傳產防禦",
}


@dataclass(frozen=True)
class ConceptDef:
    code: str
    name: str
    warzone: int
    order: int
    mode: str  # direct | fine
    # direct: 由 CORE major / sub 映射
    direct_majors: Tuple[str, ...] = ()
    direct_subs: Tuple[str, ...] = ()
    # fine: 關鍵字（命中 business_summary / rationale / IC鏈）
    include_re: str = ""
    exclude_re: str = ""
    # 可選：額外強制納入／排除的 CORE sub
    boost_subs: Tuple[str, ...] = ()
    block_subs: Tuple[str, ...] = ()


CONCEPTS: Tuple[ConceptDef, ...] = (
    # 戰區 1
    ConceptDef("CONCEPT_SPACE_AI", "太空 AI 與低軌衛星", 1, 1, "direct",
               direct_majors=("01_太空AI與低軌衛星",)),
    ConceptDef("CONCEPT_ROBOTICS", "機器人、邊緣 IPC 與工具機", 1, 2, "direct",
               direct_majors=("02_機器人與實體AI",)),
    ConceptDef(
        "CONCEPT_AI_GLASSES", "AI 眼鏡、AR 與微顯示光學", 1, 3, "fine",
        include_re=r"AI眼鏡|AR眼鏡|智慧眼鏡|波導|MicroLED|微顯示|光學鍍膜|濾光片|透明PI|光機模組|AR/VR|XR光學|頭戴顯示|光波導|近眼顯示|LCoS|光引擎",
        exclude_re=r"餐飲|博弈|社區物業",
    ),
    ConceptDef("CONCEPT_DRONE_DEFENSE", "無人機、無人艇與國防軍工", 1, 4, "direct",
               direct_majors=("06_無人機_反無人機與國防軍工",)),
    ConceptDef("CONCEPT_CYBER_AI_AGENT", "資安、後量子密碼與 AI Agent／主權算力", 1, 5, "direct",
               direct_majors=("07_資安_AI軟體代理與雲端服務",)),
    # 戰區 2
    ConceptDef("CONCEPT_CPO", "CPO 矽光子與高速光通訊", 2, 6, "direct",
               direct_majors=("03_矽光子與高速光通訊CPO",)),
    ConceptDef(
        "CONCEPT_ASIC_IP", "ASIC 客製化晶片與矽智財（IP）", 2, 7, "direct",
        direct_subs=("晶片代工與ASIC矽智財",),
    ),
    ConceptDef(
        "CONCEPT_AI_SERVER", "AI 伺服器組裝與機櫃導軌機構", 2, 8, "direct",
        direct_subs=("AI伺服器系統組裝ODM", "伺服器機殼_滑軌與高速線束連接器"),
    ),
    ConceptDef(
        "CONCEPT_LIQUID_COOLING", "液冷與高階散熱", 2, 9, "direct",
        direct_subs=("液冷與高階散熱",),
    ),
    ConceptDef(
        "CONCEPT_BBU_HVDC", "BBU 備援電池與 800V 高壓電源（HVDC）", 2, 10, "direct",
        direct_subs=("AI高瓦數電源與BBU備援電池",),
    ),
    ConceptDef(
        "CONCEPT_AEC_CONNECTOR", "高速銅纜（AEC/ACC）與高速連接器", 2, 11, "fine",
        include_re=r"AEC|ACC|高速銅纜|DAC銅纜|CPU.?Socket|GPU.?Socket|高頻連接器|大電流連接器|高速線束|銅纜模組|DAC/AEC",
        exclude_re=r"一般排線僅消費電子且無高速",
        boost_subs=("伺服器機殼_滑軌與高速線束連接器",),
    ),
    # 戰區 3
    ConceptDef(
        "CONCEPT_ABF_BT", "ABF 與 BT 載板", 3, 12, "fine",
        # 嚴格允許名單為主（IC鏈「硬板、軟板、IC載板」路徑會誤傷一般 PCB）
        include_re=r"(?:ABF|BT\s*載板|FC-?BGA\s*載板|封裝載板本業)",
        exclude_re=r"銅箔基板|CCL|一般PCB|硬板、軟板|鑽針|載板設備",
    ),
    ConceptDef(
        "CONCEPT_CCL", "高頻高速 CCL（銅箔基板）", 3, 13, "fine",
        include_re=r"(?:銅箔基板|高頻\s*CCL|高速\s*CCL|覆銅板本業)",
        exclude_re=r"僅ABF|IC載板|一般PCB成型|玻纖布|銅箔製造|導電漿",
    ),
    ConceptDef(
        "CONCEPT_AI_PCB", "AI 高階 PCB 與 HDI 主板", 3, 14, "fine",
        include_re=r"高階PCB|HDI|AI伺服器主板|伺服器PCB|高多層板|類載板|金像電|華通|健鼎|博智|定穎|高階印刷電路",
        exclude_re=r"一般PCB與傳統電子零組件|單雙面板|低階板",
        boost_subs=("AI高階PCB_CCL與玻纖布材料",),
    ),
    ConceptDef(
        "CONCEPT_PCB_MATERIALS", "PCB 上游材料與鑽針設備", 3, 15, "fine",
        include_re=r"玻纖布|Low-?Dk|HVLP|銅箔|特用樹脂|鑽針|成型機|PCB鑽孔|微鑽|電子玻璃紗",
        exclude_re=r"僅成衣|餐飲",
    ),
    # 戰區 4
    ConceptDef(
        "CONCEPT_COWOS_FOPLP", "CoWoS、FOPLP 與玻璃基板設備", 4, 16, "direct",
        direct_subs=("CoWoS濕製程_點膠與挑揀設備", "FOPLP面板級封裝與玻璃基板設備"),
        block_subs=("晶片代工與ASIC矽智財", "一般IC設計與感測晶片"),
    ),
    ConceptDef(
        "CONCEPT_AOI_METROLOGY", "AOI 光學檢測與精密量測設備", 4, 17, "fine",
        include_re=r"(?:AOI|自動光學|光學檢測設備|精密量測設備|缺陷檢測機)",
        exclude_re=r"廠務統包|無塵室|探針卡本業|封測代工",
    ),
    ConceptDef(
        "CONCEPT_FAB_FACILITY", "晶圓廠務工程與無塵室機電", 4, 18, "fine",
        include_re=r"(?:無塵室|廠務工程|氣體管路|機電統包|廠務自動化|潔淨室|特氣配管)",
        exclude_re=r"AOI光學|探針卡|封測代工|測試座",
    ),
    ConceptDef(
        "CONCEPT_OSAT_PROBE", "先進封測（OSAT）與探針卡測試介面", 4, 19, "fine",
        # 不再 boost「晶圓廠務_探針卡…」以免廠務桶灌進 OSAT
        include_re=r"(?:封測代工|OSAT|探針卡|測試座|Burn-?in|MA/FA|成品測試|封裝測試服務)",
        exclude_re=r"無塵室|廠務工程|機電統包|AOI光學|一般精密零件",
    ),
    ConceptDef(
        "CONCEPT_SEMI_CHEM_CONSUMABLE", "半導體特用化學與再生晶圓耗材", 4, 20, "fine",
        include_re=r"特用化學|光阻|靶材|ALD|前驅物|鑽石碟|光罩盒|再生晶圓|CMP漿料|濕化學|矽晶圓",
        exclude_re=r"餐飲|博弈",
        boost_subs=("半導體特用化學與矽晶圓",),
    ),
    ConceptDef(
        "CONCEPT_MEMORY_HBM", "記憶體、HBM 與工控 SSD", 4, 21, "direct",
        direct_subs=("記憶體製造_模組與封測",),
        include_re=r"HBM|高頻寬記憶體|工控SSD|DRAM模組|NAND",
    ),
    ConceptDef(
        "CONCEPT_MATURE_FOUNDRY", "成熟製程晶圓代工", 4, 22, "fine",
        include_re=r"晶圓代工|成熟製程|聯電|世界先進|力積電|8吋|12吋代工|Foundry",
        exclude_re=r"僅先進封裝設備|僅IC設計無晶圓廠|台積電先進製程邏輯為主且非成熟",
    ),
    ConceptDef(
        "CONCEPT_SIC_GAN_POWER", "第三代半導體（SiC/GaN）與功率元件", 4, 23, "fine",
        include_re=r"碳化矽|氮化鎵|SiC/GaN|第三代半導體|寬能隙|功率MOSFET|車用IGBT|SiC磊晶|GaN功率|功率二極體|整流二極體|蕭特基|功率半導體",
        exclude_re=r"ASIC|矽智財|旗艦SoC|僅消費音訊IC",
    ),
    ConceptDef(
        "CONCEPT_FLAGSHIP_SOC_AIPC", "旗艦 SoC、邊緣 AI、AI PC 與大型 IC 設計", 4, 24, "fine",
        include_re=r"旗艦SoC|應用處理器|AI.?PC|邊緣AI晶片|大型IC設計|手機晶片平台|智慧手機AP|Wi-?Fi.?SoC|聯發科|瑞昱|聯詠|慧榮|信驊|奇景|義隆",
        exclude_re=r"僅中小PMIC|僅封測服務|僅ASIC設計服務無自有品牌SoC",
    ),
    ConceptDef(
        "CONCEPT_HIGHSPEED_PMIC", "高速傳輸、Wi-Fi 7 與 PMIC 電源管理 IC", 4, 25, "fine",
        include_re=r"PCIe|USB4|USB.?4|Wi-?Fi.?7|PMIC|電源管理IC|高速傳輸IC|Retimer|Redriver|Type-C控制|祥碩|譜瑞|創惟|矽力|致新|茂達|偉詮電",
        exclude_re=r"僅大型旗艦SoC平台無高速介面IC",
    ),
    # 戰區 5
    ConceptDef(
        "CONCEPT_SOLAR_PEROVSKITE", "太陽能、鈣鈦礦與太空太陽能", 5, 26, "fine",
        # 嚴格允許名單；泛提 ESG／屋頂太陽能／導電漿被動元件不進
        include_re=r"(?:太陽能電池|太陽能模組|鈣鈦礦|太陽光電案場|太空太陽能|太陽能矽晶圓|太陽能導電漿)",
        exclude_re=r"僅風電|天然氣|瓦斯|僅ESG|屋頂裝設|被動元件導電漿",
    ),
    ConceptDef(
        "CONCEPT_POWER_GRID", "重電變壓器、電網與電線電纜", 5, 27, "direct",
        direct_subs=("重電變壓器與配電設備", "電線電纜"),
    ),
    ConceptDef(
        "CONCEPT_WIND_GEOTHERMAL", "離岸風電、地熱與綠電交易", 5, 28, "fine",
        include_re=r"離岸風電|風電|地熱|綠電|售電|水下基礎|葉片|複材葉片|再生能源憑證",
        exclude_re=r"僅太陽能模組無風電",
    ),
    ConceptDef(
        "CONCEPT_STORAGE_SOFC", "儲能系統、固態電池與燃料電池（SOFC）", 5, 29, "fine",
        include_re=r"儲能|固態電池|燃料電池|SOFC|BESS|能源管理系統|熱盒|ESS",
        exclude_re=r"僅鉛酸汽電瓶零售",
    ),
    ConceptDef(
        "CONCEPT_WATER_RECYCLE", "水資源、半導體再生水與循環經濟", 5, 30, "fine",
        include_re=r"再生水|超純水|廢水|海水淡化|貴金屬回收|循環經濟|水資源|廢液回收",
        exclude_re=r"餐飲|博弈",
    ),
    # 戰區 6
    ConceptDef(
        "CONCEPT_PASSIVE_QUARTZ", "被動元件與石英元件", 6, 31, "fine",
        include_re=r"被動元件>|電容器|電感器|電阻器|濾波器、振盪器|MLCC|積層陶瓷|石英晶體|晶振|鋁電解電容|晶片電阻",
        exclude_re=r"星間雷射|衛星通訊|僅面板驅動IC無被動|僅代理通路無製造",
    ),
    ConceptDef(
        "CONCEPT_CONSUMER_EPD_HINGE", "消費電子、蘋果鏈、折疊軸承、砷化鎵 PA 與電子紙", 6, 32, "fine",
        include_re=r"蘋果鏈|折疊|轉軸|鉸鏈|砷化鎵|GaAs|PA功率放大器|電子紙|EPD|消費電子代工|AirPods|iPhone供應",
        exclude_re=r"僅重電變壓器",
        boost_subs=("蘋果與折疊機供應鏈",),
    ),
    ConceptDef(
        "CONCEPT_IC_DISTRIBUTOR", "電子通路與 IC 代理商", 6, 33, "fine",
        include_re=r"IC代理|電子通路|半導體通路|元件代理|記憶體通路|代理銷售晶片",
        exclude_re=r"自有品牌IC設計製造為主",
    ),
    ConceptDef(
        "CONCEPT_EV_AUTO_AM", "電動車、自駕車與 AM 汽車零組件", 6, 34, "direct",
        direct_subs=("電動車_車用電子與AM售後零組件",),
    ),
    ConceptDef(
        "CONCEPT_BIOTECH", "生技醫療（新藥、細胞治療、CDMO 與高階醫材）", 6, 35, "direct",
        direct_subs=("指標新藥與細胞治療", "CDMO委託開發製造與學名藥外銷", "高階醫材與隱形眼鏡"),
        exclude_re=r"保健食品與農業生技",
    ),
    ConceptDef(
        "CONCEPT_SHIPPING_AVIATION", "航運、航空與冷鏈物流", 6, 36, "direct",
        direct_subs=("貨櫃與散裝航運", "航空客貨運"),
    ),
    ConceptDef(
        "CONCEPT_METALS_COMMODITIES", "金屬原物料、貴金屬與鋼鐵塑化", 6, 37, "fine",
        include_re=r"煉鋼|鋼鐵|銅箔原料|電解銅|稀土|貴金屬回收冶煉|石化上游|塑膠原料|鋁擠型|鎳礦|鈦合金原料",
        exclude_re=r"電子通路|IC代理|PCB銅箔基板CCL|僅電子零組件",
        boost_subs=("鋼鐵_塑化與營建資產",),
    ),
    ConceptDef(
        "CONCEPT_DEFENSIVE_TRAD", "防禦型傳產、營建資產與金控電信", 6, 38, "direct",
        direct_subs=(
            "金控雙雄與泛壽險銀行",
            "電信三雄",
            "成衣紡織與製鞋出口",
            "鋼鐵_塑化與營建資產",
            "傳統內需_食品餐飲",
            "傳統內需_通路零售",
            "傳統製造_塑化紡織建材",
            "傳統製造_鋼鐵機械零件",
            "金融與一般服務",
            "傳產其他_未歸屬科技鏈",
            "電子支付與一般金融服務",
            "博弈娛樂_觀光餐飲與文創",
        ),
    ),
)

assert len(CONCEPTS) == 38
assert {c.code for c in CONCEPTS} == {c.code for c in CONCEPTS}

# 跨界標竿（手動鎖定 CONCEPT；不改 CORE SEED）
BENCHMARKS: Dict[str, List[Tuple[str, str, str]]] = {
    # stock_id -> [(concept_code, purity, rationale)]
    "2454": [
        ("CONCEPT_FLAGSHIP_SOC_AIPC", "A", "聯發科旗艦SoC與邊緣AI／AI PC平台"),
        ("CONCEPT_ASIC_IP", "A", "聯發科客製化ASIC與矽智財佈局"),
        ("CONCEPT_CPO", "B", "高速光互連／CPO相關平台協同"),
        ("CONCEPT_HIGHSPEED_PMIC", "B", "高速介面與連網電源管理周邊"),
        ("CONCEPT_EV_AUTO_AM", "B", "車用晶片與智慧座艙平台"),
    ],
    "3443": [
        ("CONCEPT_ASIC_IP", "A", "創意ASIC設計服務與矽智財本業"),
        ("CONCEPT_MEMORY_HBM", "B", "HBM介面IP與先進記憶體介面設計"),
        ("CONCEPT_CPO", "C", "高速SerDes／光互連介面相關IP觀察"),
    ],
    "7898": [
        ("CONCEPT_ASIC_IP", "A", "乾瞻高速互連矽智財設計服務"),
    ],
}

# 禁止掛上 CoWoS 設備看板的標竿（設計／IP）
COWOS_BAN = {"3443", "2454", "3661", "7898"}

# 細拆看板保底名單（業務原文缺關鍵字時仍可精準掛）
CONCEPT_ALLOWLIST = {
    "CONCEPT_SIC_GAN_POWER": {
        "3707", "2481", "5425", "3317", "8261", "8255", "2426", "2340", "8086", "5299",
    },
    "CONCEPT_PASSIVE_QUARTZ": {
        "2327", "2492", "3042", "2375", "2456", "6173", "6286", "3090", "2420", "6438",
    },
    # ABF／BT 載板本業（約 6 檔；不含一般 PCB／設備）
    "CONCEPT_ABF_BT": {
        "3037",  # 欣興
        "8046",  # 南電
        "3189",  # 景碩
        "4958",  # 臻鼎-KY
        "6552",  # 易華電
        "6920",  # 恆勁科技
    },
    # CCL 銅箔基板本業（約 10 檔；銅箔／玻纖布改留 PCB_MATERIALS）
    "CONCEPT_CCL": {
        "2383",  # 台光電
        "6274",  # 台燿
        "6213",  # 聯茂
        "6672",  # 騰輝電子-KY
        "8291",  # 尚茂
        "3354",  # 律勝
        "8039",  # 台虹
        "4939",  # 亞電
        "3585",  # 聯致
        "1303",  # 南亞（CCL／材料）
    },
    # OSAT／探針卡／Socket／Burn-in／MA-FA（不含廠務／AOI）
    "CONCEPT_OSAT_PROBE": {
        "3711",  # 日月光投控
        "2449",  # 京元電子
        "6239",  # 力成
        "3264",  # 欣銓
        "6257",  # 矽格
        "3374",  # 精材
        "6223",  # 旺矽
        "6515",  # 穎崴
        "6510",  # 精測
        "6683",  # 雍智科技
        "6217",  # 中探針
        "3587",  # 閎康
        "6830",  # 汎銓
        "3289",  # 宜特
        "7815",  # 新特
        "2441",  # 超豐
        "8131",  # 福懋科
        "8110",  # 華東
        "2369",  # 菱生
        "3372",  # 典範
        "6147",  # 頎邦
        "8150",  # 南茂
        "6525",  # 捷敏-KY
        "3265",  # 台星科
        "3444",  # 利機
    },
    # 無塵室／廠務機電／氣體化學管路（志聖改掛 CoWoS／先進封裝設備）
    "CONCEPT_FAB_FACILITY": {
        "2404",  # 漢唐
        "6196",  # 帆宣
        "6139",  # 亞翔
        "6691",  # 洋基工程
        "5536",  # 聖暉*
        "6613",  # 朋億*
        "6667",  # 信紘科
        "7703",  # 銳澤
        "3402",  # 漢科
        "7813",  # 宇辰系統
        "6829",  # 千附精密
        "8383",  # 千附
        "6750",  # 泰創工程
    },
    # AOI／量測／測試機台設備（意德士改掛特用化學／密封耗材）
    "CONCEPT_AOI_METROLOGY": {
        "3563",  # 牧德
        "3030",  # 德律
        "3455",  # 由田
        "3535",  # 晶彩科
        "2360",  # 致茂
        "7822",  # 倍利科
        "5443",  # 均豪
        "3167",  # 大量
        "6640",  # 均華
        "6812",  # 梭特
        "7954",  # 鑫詮科技
    },
    # 太陽能電池／模組／矽晶圓／EPC／鈣鈦礦／導電漿本業（綠電改掛水資源／循環經濟）
    "CONCEPT_SOLAR_PEROVSKITE": {
        "6244",  # 茂迪
        "6443",  # 元晶
        "3576",  # 聯合再生
        "4934",  # 太極
        "5483",  # 中美晶
        "6477",  # 安集
        "6869",  # 雲豹能源
        "6806",  # 森崴能源
        "6839",  # 開陽能源
        "6987",  # 寶晶能源*
        "7842",  # 天能綠電
        "7833",  # 綠岩能源
        "6946",  # 三地能源
        "8087",  # 麗升能源
        "7914",  # 碩明綠能
        "7931",  # 續升綠能
        "1529",  # 樂事綠能
        "3018",  # 隆銘綠能
        "6729",  # 機光科技（OPV／鈣鈦礦材料）
        "3713",  # 新晶投控
        "4760",  # 勤凱科技（導電漿）
        "4765",  # 磐采（導電漿）
        "3388",  # 崇越電
        "3686",  # 達能
        "1343",  # 旭東環保（浮力太陽能）
        "7911",  # 阿波羅電力
        "7921",  # 台普威
        "7897",  # 禾迅綠電
        "7859",  # 翰可能源
        "6639",  # 源大環能
    },
    "CONCEPT_WATER_RECYCLE": {
        "8473",
        "8472",
        "6803",
        "7584",
        "8440",  # 綠電｜廢家電與電子廢棄物回收
    },
    "CONCEPT_SEMI_CHEM_CONSUMABLE": {
        "7556",  # 意德士科技｜全氟橡膠密封材與耗材
        "8028",  # 昇陽半導體｜再生晶圓與晶圓薄化
    },
    "CONCEPT_COWOS_FOPLP": {
        "2467",  # 志聖｜熱處理烤箱與先進封裝壓膜設備
    },
    "CONCEPT_FLAGSHIP_SOC_AIPC": {"2454", "2379", "3034", "8299", "4966", "5274"},
    "CONCEPT_HIGHSPEED_PMIC": {"5269", "4966", "6104", "6415", "3228", "8081", "3554", "8131"},
    "CONCEPT_AI_GLASSES": {"3362", "3406", "3450", "3135", "6432", "6560"},
}

# 這幾組只准允許名單（禁止 IC鏈路徑／boost_subs 灌水）
STRICT_ALLOWLIST_ONLY = {
    "CONCEPT_ABF_BT",
    "CONCEPT_CCL",
    "CONCEPT_OSAT_PROBE",
    "CONCEPT_FAB_FACILITY",
    "CONCEPT_AOI_METROLOGY",
    "CONCEPT_SOLAR_PEROVSKITE",
}


def capital_yi(capital_twd: Optional[int]) -> Optional[float]:
    if capital_twd is None:
        return None
    return round(float(capital_twd) / 1e8, 4)


def market_cap_yi(capital_twd: Optional[int], close: Optional[float]) -> Optional[float]:
    if capital_twd is None or close is None:
        return None
    try:
        return round((float(capital_twd) / 10.0) * float(close) / 1e8, 4)
    except (TypeError, ValueError):
        return None


def ensure_concept_columns(conn: sqlite3.Connection) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(taxonomy_tags)")}
    alters = []
    if "concept_code" not in cols:
        alters.append("ALTER TABLE taxonomy_tags ADD COLUMN concept_code TEXT")
    if "concept_group" not in cols:
        alters.append("ALTER TABLE taxonomy_tags ADD COLUMN concept_group TEXT")
    if "display_order" not in cols:
        alters.append("ALTER TABLE taxonomy_tags ADD COLUMN display_order INTEGER")
    for sql in alters:
        conn.execute(sql)
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_taxonomy_concept_code "
        "ON taxonomy_tags(concept_code) WHERE concept_code IS NOT NULL"
    )
    # 選股快照欄：最新收盤／總市值（億）／快照版本
    scols = {r[1] for r in conn.execute("PRAGMA table_info(stocks)")}
    stock_alters = []
    if "latest_close" not in scols:
        stock_alters.append("ALTER TABLE stocks ADD COLUMN latest_close REAL")
    if "market_cap_billion" not in scols:
        stock_alters.append("ALTER TABLE stocks ADD COLUMN market_cap_billion REAL")
    for sql in stock_alters:
        conn.execute(sql)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS screener_snapshot_meta (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL,
          updated_at TEXT NOT NULL
        )
        """
    )
    conn.commit()


def ensure_concept_tags(db_path: str) -> Dict[str, int]:
    """建立／更新 38 個 CONCEPT 列，回傳 code→tag_id。"""
    ensure_theme_taxonomy_tables(db_path)
    conn = _connect(db_path)
    try:
        ensure_concept_columns(conn)
        out: Dict[str, int] = {}
        for c in CONCEPTS:
            group = WARZONE[c.warzone]
            row = conn.execute(
                "SELECT tag_id FROM taxonomy_tags WHERE concept_code=?", (c.code,)
            ).fetchone()
            if row:
                tid = int(row["tag_id"])
                conn.execute(
                    """
                    UPDATE taxonomy_tags
                       SET major_sector=?, sub_sector=?, tag_type=?,
                           concept_group=?, display_order=?
                     WHERE tag_id=?
                    """,
                    (group, c.name, TAG_CONCEPT, group, c.order, tid),
                )
            else:
                # 避免撞 UNIQUE(major,sub)
                exist = conn.execute(
                    "SELECT tag_id FROM taxonomy_tags WHERE major_sector=? AND sub_sector=?",
                    (group, c.name),
                ).fetchone()
                if exist:
                    tid = int(exist["tag_id"])
                    conn.execute(
                        """
                        UPDATE taxonomy_tags
                           SET tag_type=?, concept_code=?, concept_group=?, display_order=?
                         WHERE tag_id=?
                        """,
                        (TAG_CONCEPT, c.code, group, c.order, tid),
                    )
                else:
                    cur = conn.execute(
                        """
                        INSERT INTO taxonomy_tags(
                          major_sector, sub_sector, tag_type,
                          concept_code, concept_group, display_order
                        ) VALUES (?,?,?,?,?,?)
                        """,
                        (group, c.name, TAG_CONCEPT, c.code, group, c.order),
                    )
                    tid = int(cur.lastrowid)
            out[c.code] = tid
        conn.commit()
        return out
    finally:
        conn.close()


def _text_blob(conn: sqlite3.Connection, stock_id: str) -> str:
    s = conn.execute(
        "SELECT business_summary, name, official_industry FROM stocks WHERE stock_id=?",
        (stock_id,),
    ).fetchone()
    rats = conn.execute(
        "SELECT rationale FROM stock_tag_mapping WHERE stock_id=?", (stock_id,)
    ).fetchall()
    if s is None:
        parts = ["", "", ""]
    else:
        parts = [
            str(s["business_summary"] or ""),
            str(s["name"] or ""),
            str(s["official_industry"] or ""),
        ]
    parts.extend(str(r["rationale"] or "") for r in rats)
    return "\n".join(parts)


def _core_rows(conn: sqlite3.Connection, stock_id: str) -> List[sqlite3.Row]:
    return list(
        conn.execute(
            """
            SELECT m.stock_id, m.purity_grade, m.rationale, m.is_manual_override, m.source,
                   t.major_sector, t.sub_sector, t.tag_id
              FROM stock_tag_mapping m
              JOIN taxonomy_tags t ON t.tag_id=m.tag_id
             WHERE m.stock_id=? AND t.tag_type=?
            """,
            (stock_id, TAG_CORE),
        )
    )


def _match_direct(cdef: ConceptDef, cores: Sequence[sqlite3.Row]) -> Optional[Tuple[str, str]]:
    for r in cores:
        if cdef.block_subs and r["sub_sector"] in cdef.block_subs:
            continue
        if cdef.direct_majors and r["major_sector"] in cdef.direct_majors:
            return str(r["purity_grade"] or "B"), str(r["rationale"] or cdef.name)[:45]
        if cdef.direct_subs and r["sub_sector"] in cdef.direct_subs:
            return str(r["purity_grade"] or "B"), str(r["rationale"] or cdef.name)[:45]
    return None


def _match_fine(
    cdef: ConceptDef, cores: Sequence[sqlite3.Row], blob: str, stock_id: str = ""
) -> Optional[Tuple[str, str]]:
    if stock_id and stock_id in CONCEPT_ALLOWLIST.get(cdef.code, ()):
        return "B", cdef.name[:45]
    # ABF／CCL／OSAT／廠務／AOI／太陽能：禁止關鍵字／boost 灌水，只認允許名單
    if cdef.code in STRICT_ALLOWLIST_ONLY:
        return None
    if cdef.block_subs:
        for r in cores:
            if r["sub_sector"] in cdef.block_subs and not cdef.direct_subs:
                # 僅當完全靠 blocked core 且無其他證據時才擋；IP 設計禁入 CoWoS 另處理
                pass
    # boost by core sub
    for r in cores:
        if cdef.block_subs and r["sub_sector"] in cdef.block_subs:
            continue
        if cdef.boost_subs and r["sub_sector"] in cdef.boost_subs:
            return str(r["purity_grade"] or "B"), str(r["rationale"] or cdef.name)[:45]
        if cdef.direct_subs and r["sub_sector"] in cdef.direct_subs:
            return str(r["purity_grade"] or "B"), str(r["rationale"] or cdef.name)[:45]
    if cdef.exclude_re and re.search(cdef.exclude_re, blob, re.I):
        # soft exclude only if no include
        pass
    if cdef.include_re and re.search(cdef.include_re, blob, re.I):
        if cdef.exclude_re and re.search(cdef.exclude_re, blob, re.I):
            return None
        # grade: A if strong product words else B
        grade = "B"
        if re.search(r"本業|主力|專精|全球領先|市占", blob):
            grade = "A"
        snip = re.sub(r"\s+", "", blob)[:40]
        return grade, (snip or cdef.name)[:45]
    return None


def apply_concept_overlays(db_path: str, *, dry_run: bool = False) -> Dict[str, Any]:
    """冪等掛載 38 CONCEPT；不改 SEED／manual CORE。"""
    code_to_tid = ensure_concept_tags(db_path)
    conn = _connect(db_path)
    stats = {
        "direct_links": 0,
        "fine_links": 0,
        "benchmarks": 0,
        "skipped_seed_protect": 0,
        "cowos_blocked": 0,
    }
    try:
        seed_before = conn.execute(
            "SELECT COUNT(*) FROM stock_tag_mapping WHERE source=?", (SRC_SEED,)
        ).fetchone()[0]
        stocks = [r["stock_id"] for r in conn.execute("SELECT stock_id FROM stocks")]
        by_code = {c.code: c for c in CONCEPTS}

        for sid in stocks:
            cores = _core_rows(conn, sid)
            blob = _text_blob(conn, sid)
            for cdef in CONCEPTS:
                tid = code_to_tid[cdef.code]
                hit: Optional[Tuple[str, str]] = None
                if sid in CONCEPT_ALLOWLIST.get(cdef.code, ()):
                    hit = ("B", cdef.name[:45])
                elif cdef.mode == "direct":
                    hit = _match_direct(cdef, cores)
                    # MEMORY 可額外 keyword
                    if hit is None and cdef.include_re and re.search(cdef.include_re, blob, re.I):
                        hit = ("B", cdef.name[:45])
                else:
                    hit = _match_fine(cdef, cores, blob, sid)
                    if hit is None and cdef.direct_subs:
                        hit = _match_direct(cdef, cores)

                if cdef.code == "CONCEPT_COWOS_FOPLP" and sid in COWOS_BAN:
                    # 清掉誤掛
                    if not dry_run:
                        conn.execute(
                            "DELETE FROM stock_tag_mapping WHERE stock_id=? AND tag_id=?",
                            (sid, tid),
                        )
                    stats["cowos_blocked"] += 1
                    continue

                if not hit:
                    continue
                grade, rat = hit
                if dry_run:
                    continue
                # CONCEPT 一律非 primary；來源 HEURISTIC（標竿改 MANUAL）
                upsert_mapping(
                    conn,
                    stock_id=sid,
                    tag_id=tid,
                    purity_grade=grade,
                    is_primary=False,
                    is_manual_override=False,
                    rationale=rat,
                    source=SRC_HEURISTIC,
                )
                if cdef.mode == "direct":
                    stats["direct_links"] += 1
                else:
                    stats["fine_links"] += 1

        # 清掉已不符的 HEURISTIC CONCEPT（保留 MANUAL／override）
        for sid in stocks:
            cores = _core_rows(conn, sid)
            blob = _text_blob(conn, sid)
            for cdef in CONCEPTS:
                tid = code_to_tid[cdef.code]
                row = conn.execute(
                    """SELECT source, is_manual_override FROM stock_tag_mapping
                        WHERE stock_id=? AND tag_id=?""",
                    (sid, tid),
                ).fetchone()
                if not row:
                    continue
                if int(row["is_manual_override"] or 0) == 1 or str(row["source"]) == "MANUAL":
                    continue
                if str(row["source"]) != "HEURISTIC":
                    continue
                hit = None
                if sid in CONCEPT_ALLOWLIST.get(cdef.code, ()):
                    hit = ("B", cdef.name[:45])
                elif cdef.mode == "direct":
                    hit = _match_direct(cdef, cores)
                    if hit is None and cdef.include_re and re.search(cdef.include_re, blob, re.I):
                        hit = ("B", cdef.name[:45])
                else:
                    hit = _match_fine(cdef, cores, blob, sid)
                    if hit is None and cdef.direct_subs:
                        hit = _match_direct(cdef, cores)
                if cdef.code == "CONCEPT_COWOS_FOPLP" and sid in COWOS_BAN:
                    hit = None
                if not hit and not dry_run:
                    conn.execute(
                        "DELETE FROM stock_tag_mapping WHERE stock_id=? AND tag_id=?",
                        (sid, tid),
                    )
                    stats["cowos_blocked"] += 0  # keep key
                    stats["direct_links"] += 0

        # 標竿覆寫（MANUAL + override）；不碰 CORE SEED 列
        for sid, items in BENCHMARKS.items():
            for code, grade, rat in items:
                tid = code_to_tid[code]
                if code == "CONCEPT_COWOS_FOPLP":
                    continue
                if not dry_run:
                    upsert_mapping(
                        conn,
                        stock_id=sid,
                        tag_id=tid,
                        purity_grade=grade,
                        is_primary=False,
                        is_manual_override=True,
                        rationale=rat,
                        source=SRC_MANUAL,
                    )
                stats["benchmarks"] += 1
            # 確保創意等未掛 CoWoS
            cowos_tid = code_to_tid["CONCEPT_COWOS_FOPLP"]
            if not dry_run:
                conn.execute(
                    "DELETE FROM stock_tag_mapping WHERE stock_id=? AND tag_id=?",
                    (sid, cowos_tid),
                )

        if not dry_run:
            conn.commit()
        seed_after = conn.execute(
            "SELECT COUNT(*) FROM stock_tag_mapping WHERE source=?", (SRC_SEED,)
        ).fetchone()[0]
        if seed_after != seed_before:
            raise RuntimeError(f"SEED mutated {seed_before}->{seed_after}")
        stats["seed_n"] = seed_after
        # per-concept counts
        counts = {}
        for c in CONCEPTS:
            tid = code_to_tid[c.code]
            n = conn.execute(
                "SELECT COUNT(DISTINCT stock_id) FROM stock_tag_mapping WHERE tag_id=?",
                (tid,),
            ).fetchone()[0]
            ab = conn.execute(
                """
                SELECT COUNT(DISTINCT m.stock_id)
                  FROM stock_tag_mapping m
                  JOIN stocks s ON s.stock_id=m.stock_id
                 WHERE m.tag_id=? AND m.purity_grade IN ('A','B')
                   AND s.capital_twd IS NOT NULL AND s.capital_twd <= 1000000000
                """,
                (tid,),
            ).fetchone()[0]
            counts[c.code] = {"n": n, "ab_cap10": ab, "name": c.name}
        stats["concepts"] = counts
        return stats
    finally:
        conn.close()


def _query_connect(db_path: str, *, readonly: bool = False) -> sqlite3.Connection:
    """排程／CLI 預設可寫；readonly=True 用 URI mode=ro，缺檔不建空庫。"""
    if not readonly:
        return _connect(db_path)
    raw = Path(db_path)
    if not raw.is_file():
        raise sqlite3.OperationalError("readonly_missing_db")
    path = str(raw.resolve())
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def list_concepts(db_path: str, *, readonly: bool = False) -> List[Dict[str, Any]]:
    if not readonly:
        ensure_concept_tags(db_path)
    conn = _query_connect(db_path, readonly=readonly)
    try:
        rows = conn.execute(
            """
            SELECT t.concept_code AS code, t.sub_sector AS name, t.concept_group AS concept_group,
                   t.display_order AS display_order,
                   (SELECT COUNT(DISTINCT m.stock_id) FROM stock_tag_mapping m WHERE m.tag_id=t.tag_id) AS n,
                   (SELECT COUNT(DISTINCT m.stock_id) FROM stock_tag_mapping m
                      JOIN stocks s ON s.stock_id=m.stock_id
                     WHERE m.tag_id=t.tag_id AND m.purity_grade IN ('A','B')
                       AND s.capital_twd IS NOT NULL AND s.capital_twd <= 1000000000) AS ab_cap10
              FROM taxonomy_tags t
             WHERE t.tag_type=? AND t.concept_code IS NOT NULL
             ORDER BY t.display_order
            """,
            (TAG_CONCEPT,),
        ).fetchall()
        out = []
        for r in rows:
            wz = 0
            for k, v in WARZONE.items():
                if v == r["concept_group"]:
                    wz = k
                    break
            out.append(
                {
                    "code": r["code"],
                    "name": r["name"],
                    "concept_group": r["concept_group"],
                    "warzone": wz,
                    "display_order": r["display_order"],
                    "total": int(r["n"] or 0),
                    "ab_cap10": int(r["ab_cap10"] or 0),
                }
            )
        return out
    finally:
        conn.close()


TECH_WARZONE_CODES = {
    c.code for c in CONCEPTS if c.warzone in (1, 2, 3, 4)
}


def _latest_closes(conn: sqlite3.Connection) -> Dict[str, float]:
    try:
        rows = conn.execute(
            """
            SELECT d.stock_id, d.close FROM daily_quotes d
              JOIN (
                SELECT stock_id, MAX(date) AS md FROM daily_quotes GROUP BY stock_id
              ) x ON x.stock_id=d.stock_id AND x.md=d.date
            """
        ).fetchall()
    except sqlite3.OperationalError:
        # 單元測／空殼庫可能尚無 daily_quotes；市值篩選改為略過
        return {}
    out: Dict[str, float] = {}
    for r in rows:
        try:
            out[str(r["stock_id"])] = float(r["close"])
        except (TypeError, ValueError):
            continue
    return out


def screen_stocks(
    db_path: str,
    *,
    concept_codes: Optional[Sequence[str]] = None,
    major_sectors: Optional[Sequence[str]] = None,
    sub_sectors: Optional[Sequence[str]] = None,
    purity_grades: Optional[Sequence[str]] = None,
    min_capital_b: Optional[float] = None,
    max_capital_b: Optional[float] = None,
    min_market_cap_b: Optional[float] = None,
    max_market_cap_b: Optional[float] = None,
    markets: Optional[Sequence[str]] = None,
    min_hot_tags: int = 0,
    exclude_needs_check: bool = True,
    keyword: str = "",
    concept_mode: str = "any",  # any=聯集 all=交集
    limit: int = 200,
    readonly: bool = False,
) -> List[Dict[str, Any]]:
    if not readonly:
        ensure_concept_tags(db_path)
    conn = _query_connect(db_path, readonly=readonly)
    try:
        closes = _latest_closes(conn)
        # candidate set
        sql = """
          SELECT DISTINCT s.stock_id, s.name, s.market, s.capital_twd, s.business_summary,
                 s.official_industry, s.latest_close, s.market_cap_billion
            FROM stocks s
        """
        where = ["1=1"]
        params: List[Any] = []
        if markets:
            where.append(f"s.market IN ({','.join('?'*len(markets))})")
            params.extend(markets)
        if min_capital_b is not None:
            where.append("(s.capital_twd IS NOT NULL AND s.capital_twd >= ?)")
            params.append(int(min_capital_b * 1e8))
        if max_capital_b is not None:
            # 嚴格：有設股本上限時，缺股本不可混入（防權值股／鴻海等進奇兵池）
            where.append("(s.capital_twd IS NOT NULL AND s.capital_twd <= ?)")
            params.append(int(max_capital_b * 1e8))
        if keyword:
            where.append("(s.stock_id LIKE ? OR s.name LIKE ? OR IFNULL(s.business_summary,'') LIKE ?)")
            kw = f"%{keyword}%"
            params.extend([kw, kw, kw])
        if exclude_needs_check:
            where.append(
                """NOT EXISTS (
                     SELECT 1 FROM stock_tag_mapping nx
                      WHERE nx.stock_id=s.stock_id AND nx.source='AGENT_LLM_NEEDS_CHECK')"""
            )
        sql += " WHERE " + " AND ".join(where)
        stocks = conn.execute(sql, params).fetchall()

        codes = set(concept_codes or [])
        majors = set(major_sectors or [])
        subs = set(sub_sectors or [])
        grades = set(purity_grades or [])

        results: List[Dict[str, Any]] = []
        for s in stocks:
            sid = s["stock_id"]
            maps = conn.execute(
                """
                SELECT m.purity_grade, m.is_primary, m.is_manual_override, m.rationale, m.source,
                       t.tag_type, t.major_sector, t.sub_sector, t.concept_code
                  FROM stock_tag_mapping m
                  JOIN taxonomy_tags t ON t.tag_id=m.tag_id
                 WHERE m.stock_id=?
                """,
                (sid,),
            ).fetchall()
            concepts = [m for m in maps if m["tag_type"] == TAG_CONCEPT]
            cores = [m for m in maps if m["tag_type"] == TAG_CORE]
            if codes:
                hit_codes = {m["concept_code"] for m in concepts if m["concept_code"]}
                if concept_mode == "all":
                    if not codes.issubset(hit_codes):
                        continue
                else:
                    if hit_codes.isdisjoint(codes):
                        continue
            if majors:
                if not any(m["major_sector"] in majors for m in cores):
                    continue
            if subs:
                if not any(m["sub_sector"] in subs for m in cores):
                    continue
            # purity filter：任一命中 CONCEPT（或無 CONCEPT 條件時看 primary CORE）
            if grades:
                pool = concepts if codes else (concepts or cores)
                if not any((m["purity_grade"] in grades) for m in pool):
                    continue
            hot_n = len(
                {
                    m["concept_code"]
                    for m in concepts
                    if m["concept_code"] in TECH_WARZONE_CODES
                }
            )
            if min_hot_tags and hot_n < min_hot_tags:
                continue

            # 優先用 stocks.latest_close／market_cap_billion（快照同步欄），再回落 daily_quotes
            close = None
            try:
                if "latest_close" in s.keys() and s["latest_close"] is not None:
                    close = float(s["latest_close"])
            except (TypeError, ValueError, IndexError):
                close = None
            if close is None:
                close = closes.get(sid)
            cap_b = capital_yi(s["capital_twd"])
            mcap_b = None
            try:
                if "market_cap_billion" in s.keys() and s["market_cap_billion"] is not None:
                    mcap_b = float(s["market_cap_billion"])
            except (TypeError, ValueError, IndexError):
                mcap_b = None
            if mcap_b is None:
                mcap_b = market_cap_yi(s["capital_twd"], close)
            # 有設市值上下限時：缺市值不可混入（與嚴格股本對齊）
            if min_market_cap_b is not None or max_market_cap_b is not None:
                if mcap_b is None:
                    continue
                if min_market_cap_b is not None and mcap_b < min_market_cap_b:
                    continue
                if max_market_cap_b is not None and mcap_b > max_market_cap_b:
                    continue

            primary = next((m for m in cores if m["is_primary"]), None)
            # best purity among concepts (or primary)
            best_p = "C"
            for m in concepts or cores:
                g = m["purity_grade"]
                if g == "A":
                    best_p = "A"
                    break
                if g == "B" and best_p != "A":
                    best_p = "B"
            manual = any(m["is_manual_override"] for m in maps)
            rat = ""
            if primary:
                rat = str(primary["rationale"] or "")
            elif concepts:
                rat = str(concepts[0]["rationale"] or "")

            results.append(
                {
                    "stock_id": sid,
                    "name": s["name"],
                    "market": s["market"],
                    "capital_billion": cap_b,
                    "market_cap_billion": mcap_b,
                    "close": close,
                    "purity": best_p,
                    "is_manual_override": manual,
                    "primary_major": (primary["major_sector"] if primary else None),
                    "primary_sub": (primary["sub_sector"] if primary else None),
                    "rationale": rat,
                    "business_summary": s["business_summary"] or "",
                    "concepts": [
                        {
                            "code": m["concept_code"],
                            "name": m["sub_sector"],
                            "purity": m["purity_grade"],
                        }
                        for m in concepts
                        if m["concept_code"]
                    ],
                    "core_tags": [
                        {
                            "major": m["major_sector"],
                            "sub": m["sub_sector"],
                            "purity": m["purity_grade"],
                            "is_primary": bool(m["is_primary"]),
                        }
                        for m in cores
                    ],
                    "hot_tag_count": hot_n,
                }
            )

        def sort_key(x: Dict[str, Any]):
            p_rank = {"A": 0, "B": 1, "C": 2}.get(x["purity"], 9)
            man = 0 if x["is_manual_override"] else 1
            cap = x["capital_billion"] if x["capital_billion"] is not None else 1e18
            return (p_rank, man, cap, x["stock_id"])

        results.sort(key=sort_key)
        return results[: max(1, min(int(limit or 200), 500))]
    finally:
        conn.close()


PRESETS = {
    "space_ai": {
        "label": "太空 AI 奇兵",
        "concept_codes": ["CONCEPT_SPACE_AI"],
        "purity_grades": ["A", "B"],
        "max_capital_b": 10,
        "max_market_cap_b": 300,
    },
    "robotics": {
        "label": "機器人奇兵",
        "concept_codes": ["CONCEPT_ROBOTICS"],
        "purity_grades": ["A", "B"],
        "max_capital_b": 15,
        "max_market_cap_b": 300,
    },
    "dual_engine": {
        "label": "跨界雙引擎",
        "purity_grades": ["A", "B"],
        "max_capital_b": 15,
        "min_hot_tags": 2,
    },
    "flagship": {
        "label": "族群火車頭（方向燈）",
        "purity_grades": ["A"],
        "flagship_mode": True,
    },
    "emerging": {
        "label": "興櫃奇兵雷達",
        "markets": ["EMERGING"],
        "purity_grades": ["A", "B"],
        "concept_codes": sorted(TECH_WARZONE_CODES),
        "exclude_needs_check": True,
    },
}


def run_preset(db_path: str, preset: str, limit: int = 200, *, readonly: bool = False) -> List[Dict[str, Any]]:
    conf = PRESETS.get(preset)
    if not conf:
        raise ValueError(f"unknown preset {preset}")
    if conf.get("flagship_mode"):
        # 純度 A 且（股本≥20億 或 市值≥500億）
        rows = screen_stocks(
            db_path,
            purity_grades=["A"],
            exclude_needs_check=True,
            limit=1000,
            readonly=readonly,
        )
        out = []
        for r in rows:
            cap = r.get("capital_billion") or 0
            mcap = r.get("market_cap_billion")
            if cap >= 20 or (mcap is not None and mcap >= 500):
                out.append(r)
        return out[:limit]
    kwargs = {k: v for k, v in conf.items() if k not in ("label", "flagship_mode")}
    # 市值／股本上限改由 screen_stocks 嚴格套用（缺值不混入）
    rows = screen_stocks(db_path, limit=1000, readonly=readonly, **kwargs)
    return rows[:limit]


def override_stock_tags(
    db_path: str,
    *,
    stock_id: str,
    concept_codes: Optional[Sequence[Tuple[str, str, str]]] = None,
    # list of (code, purity, rationale)
    core_major: Optional[str] = None,
    core_sub: Optional[str] = None,
    core_purity: str = "B",
    rationale: str = "",
) -> Dict[str, Any]:
    """介面覆寫：CONCEPT／CORE 皆 MANUAL + is_manual_override。"""
    from theme_taxonomy import ensure_tag

    ensure_concept_tags(db_path)
    conn = _connect(db_path)
    try:
        sid = str(stock_id).strip()
        if not conn.execute("SELECT 1 FROM stocks WHERE stock_id=?", (sid,)).fetchone():
            raise ValueError(f"unknown stock {sid}")
        if core_major and core_sub:
            tid = ensure_tag(conn, major_sector=core_major, sub_sector=core_sub, tag_type=TAG_CORE)
            upsert_mapping(
                conn,
                stock_id=sid,
                tag_id=tid,
                purity_grade=core_purity,
                is_primary=True,
                is_manual_override=True,
                rationale=rationale or f"{sid}｜{core_sub}",
                source=SRC_MANUAL,
            )
        if concept_codes:
            code_map = {
                r["concept_code"]: r["tag_id"]
                for r in conn.execute(
                    "SELECT concept_code, tag_id FROM taxonomy_tags WHERE tag_type=?",
                    (TAG_CONCEPT,),
                )
            }
            for item in concept_codes:
                if len(item) == 3:
                    code, pur, rat = item
                else:
                    code, pur, rat = item[0], item[1], rationale
                tid = code_map.get(code)
                if not tid:
                    raise ValueError(f"unknown concept {code}")
                upsert_mapping(
                    conn,
                    stock_id=sid,
                    tag_id=int(tid),
                    purity_grade=pur,
                    is_primary=False,
                    is_manual_override=True,
                    rationale=rat or code,
                    source=SRC_MANUAL,
                )
        conn.commit()
        return {"ok": True, "stock_id": sid}
    finally:
        conn.close()
