# -*- coding: utf-8 -*-
"""他教過怎麼找還沒點名的族群：洞燭先機＋次族群第一名誰先過前高＋從底部找落後。

資金流騙不了人：單位＝CMoney 產業鏈佔當日法人買超％、％怎麼變。流入＝佔比升，流出＝佔比降。
佔比如實主判，飆大找法只參考、不是唯一。張數會被當下熱門族蓋過，不拿來排名。對五件只落在族群：底部這層（不數浪）、形態還沒過前高、
量價落後檔量起來、關鍵K＝官方收、碎形＝第一名還沒先過。
量起來若是轉弱／還要再跌的量價（爆量長上影／爆量收在當日下半）不准當發動。個股不數 5／9。盤中未收不當官方收。
不是買訊、不進海選。這顆推出這型最落後次級兩到三檔；真正下單進場仍只認高低卡黃金買點。
"""
from __future__ import annotations

import copy
import json
import re
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from industry_fine import TAUGHT_GROUPS

_TP = ZoneInfo("Asia/Taipei")

WANT_ASK = re.compile(
    r"(新族群|蠢蠢欲動|怎麼找|根據我的指引|找族群|還沒點名|底部蠢蠢|指引去找)"
)
SHARE_ASK = re.compile(
    r"(哪族|哪個族群|現在哪族|什麼族|先機|資金輪動|佔比|洞燭|"
    r"還沒當第一|升還沒第一)"
)

_DONGZHU_PICKS_TTL = 45.0
_DONGZHU_PICKS_LOCK = threading.Lock()
_DONGZHU_PICKS_CACHE: Dict[Tuple[Any, ...], Tuple[float, Dict[str, Any]]] = {}


def clear_dongzhu_picks_cache() -> None:
    with _DONGZHU_PICKS_LOCK:
        _DONGZHU_PICKS_CACHE.clear()


def _gmem(tag: str) -> Tuple[Tuple[str, str], ...]:
    return tuple((str(sid), "") for sid in (TAUGHT_GROUPS.get(tag) or ()))


# 教過的次族群：名稱／龍頭／落後檔對得上才沿用。排名掃全部 CMoney 三層鏈，不准發明一族、不准發明 5／9。
# needles＝籌碼K細項鏈裡他教過的次族群字，用來把族內成員從庫裡補齊。沒有準字就空，不准拿代工／通訊設備去灌。
_GROUPS: Tuple[Dict[str, Any], ...] = (
    {
        "key": "asic",
        "field": "ASIC",
        "names": ("ASIC", "創意", "世芯", "智原"),
        "needles": ("IP/ASIC", "ASIC"),
        "layers": ("電子上游", "IP/ASIC"),
        "leaders": (("3443", "創意"), ("3661", "世芯-KY"), ("3035", "智原")),
    },
    {
        "key": "cool",
        "field": "散熱",
        "names": ("散熱", "健策", "奇鋐"),
        "needles": ("散熱",),
        "layers": ("電子中游", "散熱零組件"),
        "leaders": (("3653", "健策"), ("3017", "奇鋐")),
        "members": _gmem("散熱"),
    },
    {
        "key": "inp",
        "field": "光通訊",
        # 近窗主流他釘 InP；光聖／波若威屬連接／舊題材側，仍認字但不當第一領袖
        "names": ("光通訊", "矽光子", "InP", "聯亞", "全新", "IET", "光聖", "波若威", "穩懋", "上詮"),
        "needles": (),
        "layers": (),
        "leaders": (("3081", "聯亞"), ("2455", "全新"), ("4971", "IET-KY")),
        "members": _gmem("光通訊"),
    },
    {
        "key": "sat",
        "field": "低軌衛星",
        "names": ("低軌衛星", "低軌", "昇達科", "耀登", "華通", "穩懋"),
        "needles": (),
        "layers": (),
        "leaders": (("3491", "昇達科"), ("3105", "穩懋")),
        "members": _gmem("低軌衛星"),
    },
    {
        "key": "mature",
        "field": "成熟製程",
        "names": ("成熟製程", "聯電", "力積電", "世界"),
        "needles": (),
        "layers": (),
        "leaders": (("2303", "聯電"),),
        "members": _gmem("成熟製程"),
    },
    {
        "key": "robot",
        "field": "機器人",
        "names": ("機器人", "上銀", "研華", "精銳", "工業電腦"),
        "needles": (),
        "layers": (),
        "leaders": (("2049", "上銀"), ("2395", "研華")),
        "members": _gmem("機器人"),
    },
    {
        "key": "mem",
        "field": "記憶體製造",
        "names": ("記憶體製造", "記憶體原料", "南亞科", "華邦電", "旺宏"),
        "needles": ("記憶體製造",),
        "layers": ("電子上游", "記憶體製造"),
        "leaders": (("2408", "南亞科"),),
        "members": _gmem("記憶體製造"),
    },
    {
        "key": "memctl",
        "field": "記憶體控制",
        "names": ("記憶體控制", "控制晶片", "群聯", "點序"),
        "needles": (),
        "layers": (),
        "leaders": (("8299", "群聯"),),
        "members": _gmem("記憶體控制"),
    },
    {
        "key": "memmod",
        "field": "記憶體模組",
        "names": ("記憶體模組", "宜鼎", "威剛", "創見"),
        "needles": ("記憶體銷售",),
        "layers": ("電子上游", "記憶體銷售"),
        "leaders": (("5289", "宜鼎"),),
        "members": _gmem("記憶體模組"),
    },
    {
        "key": "memdist",
        "field": "記憶體通路",
        "names": ("記憶體通路", "至上", "增你強"),
        "needles": (),
        "layers": ("電子上游", "IC", "通路"),
        "leaders": (("8112", "至上"),),
        "members": _gmem("記憶體通路"),
    },
    {
        "key": "pcb",
        "field": "PCB",
        "names": ("PCB", "台光電", "CCL"),
        "needles": ("PCB", "印刷電路板", "銅箔基板"),
        "layers": ("電子上游", "PCB", "材料設備"),
        "leaders": (("2383", "台光電"),),
        "members": _gmem("PCB"),
    },
    {
        "key": "abf",
        "field": "ABF",
        "names": ("ABF", "欣興", "南電", "景碩"),
        "needles": ("ABF", "載板", "IC載板"),
        "layers": ("電子上游", "ABF"),
        "leaders": (("3037", "欣興"),),
        "members": _gmem("ABF"),
    },
    {
        "key": "pass",
        "field": "被動元件",
        "names": ("被動元件", "被動", "國巨"),
        "needles": ("被動元件",),
        "layers": ("電子上游", "被動元件"),
        "leaders": (("2327", "國巨"),),
    },
    {
        "key": "test",
        "field": "高階測試／封測",
        "names": ("高階測試", "封測", "穎崴", "旺矽", "汎銓"),
        "needles": ("封測", "IC封裝測試"),
        "layers": ("電子上游", "IC", "封測"),
        "leaders": (("6515", "穎崴"), ("6223", "旺矽")),
        "laggards": (
            ("6257", "矽格"),
            ("3264", "欣銓"),
            ("2449", "京元電子"),
            ("2441", "超豐"),
        ),
    },
    {
        "key": "hitest",
        "field": "高階測試",
        "names": ("高階測試", "F4", "穎崴", "旺矽", "精測"),
        "needles": (),
        "layers": (),
        "leaders": (("6515", "穎崴"), ("6223", "旺矽")),
        "members": _gmem("高階測試"),
    },
    {
        "key": "mempack",
        "field": "記憶體封測",
        "names": ("記憶體封測", "力成", "南茂"),
        "needles": (),
        "layers": (),
        "leaders": (("6239", "力成"),),
        "members": _gmem("記憶體封測"),
    },
    {
        "key": "lab",
        "field": "檢測驗證",
        "names": ("檢測驗證", "汎銓", "閎康", "宜特"),
        "needles": (),
        "layers": (),
        "leaders": (("6830", "汎銓"),),
        "members": _gmem("檢測驗證"),
    },
    {
        "key": "solar",
        "field": "太陽能",
        "names": ("太陽能", "元晶", "茂迪"),
        "needles": ("太陽能",),
        "layers": ("電子下游", "太陽能"),
        "leaders": (("6443", "元晶"),),
        "members": _gmem("太陽能"),
    },
    {
        "key": "chem",
        "field": "特用化學",
        "names": ("特用化學", "台特化", "新應材"),
        "needles": (),
        "layers": (),
        "leaders": (("4772", "台特化"),),
        "members": _gmem("特用化學"),
    },
    {
        "key": "fab",
        "field": "無塵室",
        "names": ("無塵室", "聖暉", "漢唐", "亞翔"),
        "needles": (),
        "layers": (),
        "leaders": (("5536", "聖暉*"), ("2404", "漢唐")),
        "members": _gmem("無塵室"),
    },
    {
        "key": "air",
        "field": "航空",
        "names": ("航空", "華航", "長榮航", "星宇"),
        "needles": (),
        "layers": (),
        "leaders": (("2610", "華航"),),
        "members": _gmem("航空"),
    },
    {
        "key": "power",
        "field": "重電",
        "names": ("重電", "華城", "中興電", "士電"),
        "needles": (),
        "layers": (),
        "leaders": (("1519", "華城"),),
        "members": _gmem("重電"),
    },
)


def _is_flow_group(g: Dict[str, Any]) -> bool:
    """流入只認對得上 CMoney 三層的。機器人／低軌等聯想族不當另一套掃描。"""
    return bool(
        tuple(x for x in (g.get("layers") or ()) if str(x).strip())
        or tuple(x for x in (g.get("needles") or ()) if str(x).strip())
    )


def _flow_groups() -> Tuple[Dict[str, Any], ...]:
    return tuple(g for g in _GROUPS if _is_flow_group(g))


_HOW = (
    "他教過怎麼找：①次族群還沒熱、很少人提；②次族群第一名誰先過前高，不比絕對漲跌；"
    "③高點整理的從底部找落後。不是猜新聞。"
)
_HOW_LINES = (
    "他教過怎麼找：",
    "① 次族群還沒熱",
    "② 誰先過前高，不比絕對漲跌",
    "③ 從底部找落後，不是猜新聞。",
)
_PAGE_RULES = (
    "佔比如實主判：主／次／細項佔當日法人買超％升降。",
    "每天資金進哪條主／次／細項。",
    "輪動寫清到哪一層，再分龍頭與次級。",
    "不比張數、不發明一族。",
    "微弱可察也算進駐。",
    "每檔先寫買或不買。",
    "已持有寫留或不加碼。",
    "龍頭來不及買。比價下次級落後檔。",
    "股民追漲不追跌。先機不追當天第一名。",
    "點火後抓同鏈比價落後。",
    "捕捉只收近季有賺的。",
    "60低當嚴重低估觀察。",
    "連動名單只認對得上籌碼K的龍頭／落後。",
    "自選歸類只參考，不准整份覆蓋。",
    "聯想名單不當流入主判。",
    "推薦＝最落後次級兩到三檔。",
    "剛好剛離零才標黃金買點。",
    "盤中未收不當官方收。",
)
_PAGE_NOTES = (
    "不是整層電子。",
    "先機＝佔比升還沒第一",
    "次級距20高≤−8%",
    "這型次級2～3檔約八成有人漲",
    "追第一名約五成六",
    "追當天第一名容易人去樓空。",
    "抓資金脈絡，不是猜新聞。",
    "金控／銀行當資金暫時停泊處。",
    "電子細項先機較穩。",
    "貼20高＝偏晚。",
)
_RULE_LINES = (
    "佔比如實主判。",
    "資金輪動要比到主產業／次產業／產業鏈，再分龍頭與次級。",
    "龍頭來不及買，比價下次級落後檔。",
    "捕捉名單＝最落後次級兩到三檔。",
    "盤中未收不當官方收。",
    "這顆推出這型最落後次級兩到三檔給你選。",
    "剛好剛離零才標黃金買點。",
    "打股名沒打準會列出相近的請你點。",
)
# 五天太薄。兩個月仍薄。官方資金窗＝近 100 個有法人日，每天只記流入／流出第一名。
# 100 日簇內首漲停前一收：次級距20高中位 −8.6% → 簡化門檻 −8%。不鎖起點％、不發明 5／9。
# 進場前徵兆（scripts/dongzhu_precursor.py，窗 20260428–20260917，次級 vs20≤−8% 且仍低於60高，後10個交易日官方收）：
# 佔比升還沒當第一：漲停 54.3%／漲停或≥8% 71.4% n=70 套 4.3%
# 同上且略過金控／銀行停車格：62.7%／80.0% n=75 套 1.3% ← 編碼
# 電子細項：83.0% n=47 套 0；教過電子次族群：82.6% n=69 ← 編碼
# 航運 50% n=20、塑化 74.3% n=35、建築 54.5% n=11、電信 n=2、ASIC／散熱近100 n=0 → 不編碼
# 軍工沒有 CMoney 細項，不發明一族。
# 追當天流入第一名：29.7%／54.7% n=64
# 昨天第一名今天佔比在退：29.1%／54.5% n=55＝人去樓空，不推買
# 升還沒第一 ∩ 黃金買點：漲停或≥8% 70.8% ← 話筒買點旁標的勝率（型別鎖死，不是個股自己回測）
# 未編碼（n≥20 但沒贏基線）：佔比升最多 67.1%；升≥1pt 67.1%；連升兩日 63.2%；volr≥1.2 51.1%；vs20≤−12 70.5%；龍頭未過20高 71.4%
FLOW_LOOKBACK = 100
SHARE_DAYS = 5
MIN_CHAIN_N = 3
PRE_VS20 = -8.0
# 確定細項後捕捉名單＝距20高最深次級 n 檔。回測 1 檔約四成四、2 檔約七成、3 檔約八成有人漲；1 檔不准當買訊。
LAG_CAPTURE_N = 3
PREFER_NOT_LEAD = True
SKIP_LEAVING_HOT = True
SKIP_PARKING = True
PREFER_ELEC = True
PREFER_TAUGHT = True
# 最近輪入＝佔比短窗觀察偏壓（加層不換底）：只重排 _consider 輸入，不准 REPLACE 先機母體、不准混張數榜。
PREFER_ROTATE_IN = True
ROTATE_BOARD_N = 4
PARKING_NEEDLES = ("金控", "銀行")
PRE_BUY_WIN_PCT = 70.8  # 後10日漲停或≥8%；只標在先機∩黃金買點
PRE_BUY_WIN_LABEL = f"勝率 {PRE_BUY_WIN_PCT:g}%"
PRE_BUY_WIN_BTN = f"勝{PRE_BUY_WIN_PCT:.0f}%"
# 話筒／海選共用：資金輪動要注意（100法人日走查鎖死）。
ROTATION_NOTES = (
    "看主產業／次產業／產業鏈，不是整層電子。",
    "近100日多數流入第一名只當1天；追當天第一名容易買在人去樓空。",
    "先機＝佔比升還沒當第一、次級距20高≤−8%，金控／銀行當資金暫時停泊處不拿來當先機（回測略過停泊處後產業鏈次級有人後10日漲停或≥8%約八成；電子產業鏈這型約八成三；含停泊處約七成；追第一名約五成五）。這是產業鏈、不是單檔保證。航運／塑化／建築當先機沒贏過電子產業鏈。軍工沒有 CMoney 產業鏈、不發明一族。",
    "昨天第一名今天佔比在退，或單日掉超過1pt＝不留不買。貼20高＝偏晚。",
    "確定產業鏈後看最落後次級兩到三檔（2檔約七成、3檔約八成有人漲）；1檔不到五成，不准當買訊。虧損／沒季報不能比價／EPS，不上捕捉。",
    "洞燭推薦＝這型次級落後檔。剛好剛離零才標黃金買點。盤中未收不當官方收。",
)


def rotation_notice_lines(db_path: str = "") -> List[str]:
    notes = list(ROTATION_NOTES)
    d = load_dongzhu_precursor(db_path) if db_path else {}
    rates = (d or {}).get("rates") or {}
    np_ = rates.get("no_park") or {}
    pre = rates.get("pre") or {}
    ch = rates.get("chase") or {}
    el = rates.get("elec") or {}
    if int(np_.get("n") or 0) < 20:
        return notes
    g = float(np_.get("gain") or 0)
    gpre = float(pre.get("gain") or 0)
    gch = float(ch.get("gain") or 0)
    notes[2] = (
        "先機＝佔比升還沒當第一、次級距20高≤−8%，金控／銀行當資金暫時停泊處不拿來當先機"
        f"（回測略過停泊處後產業鏈次級有人後10日漲停或≥8%約{g:.0f}%；"
        f"含停泊處約{gpre:.0f}%；追第一名約{gch:.0f}%"
        + (
            f"；電子產業鏈這型約{float(el.get('gain') or 0):.0f}%"
            if int(el.get("n") or 0) >= 20
            else ""
        )
        + "）。"
        f"這{g:.0f}%是產業鏈、不是單檔保證。"
        "航運／塑化／建築當先機沒贏過電子產業鏈。軍工沒有 CMoney 產業鏈、不發明一族。"
    )
    lag1 = rates.get("lag1") or {}
    lag2 = rates.get("lag2") or {}
    lag3 = rates.get("lag3") or {}
    if int(lag2.get("n") or 0) >= 20 and int(lag3.get("n") or 0) >= 20:
        notes[4] = (
            "確定產業鏈後看最落後次級兩到三檔"
            f"（2檔約{float(lag2.get('gain') or 0):.0f}%、"
            f"3檔約{float(lag3.get('gain') or 0):.0f}%有人漲）；"
            f"1檔約{float(lag1.get('gain') or 0):.0f}%，不准當買訊。"
        )
    return notes


def want_field_scan(ask: str) -> bool:
    return bool(WANT_ASK.search(str(ask or "")))


def want_share_cross(ask: str) -> bool:
    """飆大問哪族／先機才帶官方佔比。個股怎麼看不灌。"""
    q = str(ask or "")
    if want_field_scan(q):
        return True
    return bool(SHARE_ASK.search(q))


def _cap(db_path: str) -> str:
    try:
        from import_health import latest_complete_quote_date

        return str(latest_complete_quote_date(db_path) or "").replace("-", "")[:8]
    except Exception:
        return ""


def _day_zh(ymd: str) -> str:
    raw = str(ymd or "").replace("-", "")[:8]
    try:
        from trading_calendar import format_trading_date_zh

        s = format_trading_date_zh(raw)
        if s:
            return s
    except Exception:
        pass
    return str(ymd or "")


def _chip_cap(db_path: str, cap: str = "") -> str:
    """法人還沒寫進當日柱（全日 0）不當資金日。盤中未收不當官方收。"""
    cap = _ymd(cap) or _cap(db_path)
    if not db_path or not cap:
        return cap
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        if not _has_chip_cols(conn):
            return cap
        row = conn.execute(
            """
            SELECT MAX(REPLACE(CAST(date AS TEXT),'-','')) FROM daily_quotes
            WHERE REPLACE(CAST(date AS TEXT),'-','') <= ?
              AND IFNULL(foreign_net,0)+IFNULL(trust_net,0)+IFNULL(dealer_net,0) != 0
            """,
            (cap,),
        ).fetchone()
    except sqlite3.Error:
        return cap
    finally:
        conn.close()
    day = _ymd(row[0] if row else "")
    return day or cap


def _ymd(raw: Any) -> str:
    return str(raw or "").replace("-", "")[:8]


def _split_chain_text(chain: str) -> List[str]:
    return [p.strip() for p in str(chain or "").replace("／", "-").split("-") if p.strip()]


def _taught_for_chain(parts: Sequence[str]) -> Optional[Dict[str, Any]]:
    """三層鏈對得上教過的次族群才沿用龍頭／落後檔名稱。對不上不准硬套。"""
    want = [str(x) for x in parts if str(x)]
    if not want:
        return None
    for g in _GROUPS:
        layers = [str(x) for x in (g.get("layers") or ()) if str(x)]
        if layers and want == layers:
            return g
    return None


def _bars(db_path: str, sid: str, cap: str) -> List[Tuple[str, float, float, float, float]]:
    if not db_path or not sid:
        return []
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        rows = conn.execute(
            "SELECT date, high, low, close, volume FROM daily_quotes "
            "WHERE stock_id=? ORDER BY REPLACE(CAST(date AS TEXT),'-','')",
            (sid,),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    out: List[Tuple[str, float, float, float, float]] = []
    for d, h, l, c, v in rows:
        day = _ymd(d)
        if cap and day > cap:
            continue
        try:
            out.append((day, float(h), float(l), float(c), float(v or 0)))
        except (TypeError, ValueError):
            continue
    return out


def _stats(rows: Sequence[Tuple[str, float, float, float, float]]) -> Optional[Dict[str, Any]]:
    if len(rows) < 21:
        return None
    last = rows[-1]
    w20 = rows[-20:]
    w60 = rows[-60:] if len(rows) >= 60 else rows
    from rolling_hl import compute_rolling_high_low

    # 洞燭捕捉門檻維持日內高（次級距20高≤−8% 是這套）。
    # 溫度表／空間卡／連動雷達顯示改走 vs20_close（近 20 根收盤高）。
    h20_bar = max(x[1] for x in w20)
    hl20 = compute_rolling_high_low(w20, window=20, include_today=True)
    h20_close = hl20["high"] if hl20["high"] is not None else max(x[3] for x in w20)
    h60 = max(x[1] for x in w60)
    avg_v = sum(x[4] for x in w20) / 20.0
    prior = rows[-45:-5] if len(rows) >= 25 else rows[:-5]
    prior_h = max(x[1] for x in prior) if prior else h60
    last5_h = max(x[1] for x in rows[-5:])
    fake = {}
    try:
        from biaoke_vol_fake import classify_volume_fake

        fake = classify_volume_fake(rows) or {}
    except Exception:
        fake = {}
    return {
        "date": last[0],
        "close": last[3],
        "vs20": (last[3] / h20_bar - 1.0) * 100.0 if h20_bar else 0.0,
        "vs20_close": (last[3] / h20_close - 1.0) * 100.0 if h20_close else 0.0,
        "vs60": (last[3] / h60 - 1.0) * 100.0 if h60 else 0.0,
        "volr": (last[4] / avg_v) if avg_v else 0.0,
        "broke": last5_h > prior_h,
        "vol_fake": str(fake.get("kind") or "none"),
    }


def _px(val: float) -> str:
    if abs(val - round(val)) < 1e-9:
        return str(int(round(val)))
    return f"{val:.2f}".rstrip("0").rstrip(".")


def _pct(val: float) -> str:
    if val > 0:
        return f"＋{val:.1f}%"
    if val < 0:
        return f"{val:.1f}%".replace("-", "−")
    return "0.0%"


def latest_spoken(db_path: str) -> str:
    if not db_path:
        return ""
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        hit = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='biaoke_posts'"
        ).fetchone()
        if not hit:
            return ""
        row = conn.execute(
            "SELECT text FROM biaoke_posts "
            "WHERE IFNULL(kind,'post')!='reply' "
            "ORDER BY date DESC, time DESC, id DESC LIMIT 1"
        ).fetchone()
    except sqlite3.Error:
        return ""
    finally:
        conn.close()
    return str(row[0] or "") if row else ""


def week_range_taipei(now: Optional[datetime] = None) -> Tuple[str, str]:
    """本自然週一～今天（Asia/Taipei）。週日算上一週一～日。"""
    dt = now.astimezone(_TP) if now and now.tzinfo else (now or datetime.now(_TP))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_TP)
    else:
        dt = dt.astimezone(_TP)
    monday = dt - timedelta(days=dt.weekday())
    return monday.strftime("%Y-%m-%d"), dt.strftime("%Y-%m-%d")


def recent_spoken_range(
    db_path: str,
    *,
    now: Optional[datetime] = None,
    days: int = 7,
) -> Tuple[str, str]:
    """近窗有他正文的區間：先本自然週；空了就用庫內最新主文日往回 days 天。

    休市／還沒抓到本週文時，仍要用最近一週主文＋自回去推論，不准空轉只記。
    """
    a, b = week_range_taipei(now)
    if not db_path:
        return a, b
    try:
        conn = sqlite3.connect(db_path, timeout=8.0)
        try:
            hit = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='biaoke_posts'"
            ).fetchone()
            if not hit:
                return a, b
            n = conn.execute(
                "SELECT COUNT(*) FROM biaoke_posts "
                "WHERE IFNULL(kind,'post')!='reply' AND date>=? AND date<=?",
                (a, b),
            ).fetchone()
            if n and int(n[0] or 0) > 0:
                return a, b
            row = conn.execute(
                "SELECT MAX(date) FROM biaoke_posts WHERE IFNULL(kind,'post')!='reply'"
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return a, b
    last = str((row or (None,))[0] or "").strip()[:10]
    if not last or len(last) < 10:
        return a, b
    try:
        end_dt = datetime.strptime(last[:10], "%Y-%m-%d").replace(tzinfo=_TP)
    except ValueError:
        return a, b
    start_dt = end_dt - timedelta(days=max(1, int(days) - 1))
    return start_dt.strftime("%Y-%m-%d"), end_dt.strftime("%Y-%m-%d")


def week_spoken(
    db_path: str,
    *,
    start: str = "",
    end: str = "",
    now: Optional[datetime] = None,
) -> str:
    """近窗主文＋他自己回文正文串起來（路人楼不當判斷）。給聯想推論用。"""
    if not db_path:
        return ""
    if start and end:
        a, b = str(start)[:10], str(end)[:10]
    else:
        a, b = recent_spoken_range(db_path, now=now)
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        hit = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='biaoke_posts'"
        ).fetchone()
        if not hit:
            return ""
        mains = conn.execute(
            "SELECT id, text FROM biaoke_posts "
            "WHERE IFNULL(kind,'post')!='reply' AND date>=? AND date<=? "
            "ORDER BY date ASC, time ASC, id ASC",
            (a, b),
        ).fetchall()
        if not mains:
            return ""
        root_ids = [str(r[0]) for r in mains if r and r[0]]
        texts = [str(r[1] or "") for r in mains if r and r[1]]
        # 樓中樓：自回 parent 可能是主文或上一層自回 id
        parents = set(root_ids)
        for _ in range(4):
            if not parents:
                break
            q = ",".join("?" * len(parents))
            kids = conn.execute(
                f"SELECT id, text FROM biaoke_posts "
                f"WHERE kind='reply' AND parent IN ({q})",
                tuple(parents),
            ).fetchall()
            nxt = set()
            for kid in kids:
                kid_id = str(kid[0] or "")
                if kid_id and kid_id not in parents:
                    nxt.add(kid_id)
                blob = str(kid[1] or "").strip()
                if blob:
                    texts.append(blob)
            parents |= nxt
        return "\n".join(t for t in texts if t).strip()
    except sqlite3.Error:
        return ""
    finally:
        conn.close()


# 光通訊次層：教過的整組成員展開＋他回文次層（觸類旁通；不是買訊）
# 名冊＝industry_fine.TAUGHT_GROUPS["光通訊"]；次層只拆 InP／連接／其他。
_OPT_ROSTER_NAMES = {
    "3081": "聯亞",
    "2455": "全新",
    "3105": "穩懋",
    "6442": "光聖",
    "3163": "波若威",
    "3234": "光環",
    "4979": "華星光",
    "4991": "環宇-KY",
    "4971": "IET-KY",
    "3363": "上詮",
    "4977": "眾達-KY",
    "3450": "聯鈞",
    "2345": "智邦",  # 光通訊交換器龍頭；近窗他點年前約25%
}
# 話筒介紹鎖死序：聯亞龍頭 → IET → 全新 → 環宇 → 穩懋（低軌衛星附註）
_OPT_INP = {
    "3081": "聯亞",
    "4971": "IET-KY",
    "2455": "全新",
    "4991": "環宇-KY",
    "3105": "穩懋",
}
_OPT_INP_LEADERS = frozenset({"3081"})  # 聯亞＝InP 龍頭（橘標）
_OPT_INP_NOTES = {
    "3105": "另有低軌衛星題材",
}
_OPT_CONNECT = {
    "3363": "上詮",
    "3163": "波若威",
    "6442": "光聖",
}
# FAU＝光纖陣列／微光學；大立光一次列這裡（不准重複光聖、不准再塞 CPO）
_OPT_FAU = {
    "3363": "上詮",
    "6442": "光聖",
    "3163": "波若威",
    "3008": "大立光",
}
# 場內細掃仍可認近窗「CPO 敘事主角＝大立光」；話筒介紹 CPO 改先進封測族
_OPT_CPO_FACE = {
    "3008": "大立光",
}
# CPO／先進封測：台積＋訊芯＋日月光＋聯鈞(3450 非 3550)＋眾達
_OPT_CPO = {
    "2330": "台積電",
    "6451": "訊芯-KY",
    "3711": "日月光投控",
    "3450": "聯鈞",
    "4977": "眾達-KY",
}
_OPT_TRIGGER = (
    "InP",
    "CPO",
    "FAU",
    "光通訊",
    "矽光子",
    "聯亞",
    "全新",
    "上詮",
    "智邦",
    "交換器",
)

# 飆大介紹：ASIC 年到主軸＝三龍頭＋同鏈相關（不要只列龍頭）
# 近窗主文釘創意／聯發；世芯仍是教過 IP/ASIC 龍頭；智原／達發／巨有走相關鏈
_ASIC_LEADERS = (
    ("3443", "創意"),
    ("3661", "世芯-KY"),
    ("2454", "聯發科"),
)
_ASIC_RELATED = (
    ("6526", "達發"),  # 聯發科子公司（IC 設計）
    ("3035", "智原"),  # IP/ASIC 同鏈；教過龍頭，近窗當相關鏈補齊
    ("8227", "巨有科技"),  # IP/ASIC 同鏈
    ("3529", "力旺"),
    ("6643", "M31"),
    ("6533", "晶心科"),
)
_ASIC_CHAIN_NOTE = {
    "6526": "聯發科子公司",
    "8227": "IP/ASIC同鏈",
    "3035": "IP/ASIC同鏈",
}
# 話筒粗體表頭（鎖死；不寫上市／上櫃）
_ASIC_INTRO_HEADER = "ASIC｜IC設計全鏈（到年前主軸）"
_OPT_INP_HEADER = "InP（磷化銦）：發光光源與晶片磊晶材料"
_OPT_FAU_HEADER = "FAU（光纖陣列）與微光學元件"
_OPT_CPO_HEADER = "CPO（共同封裝光學）與先進封測族群"
# 光通訊交換器：近窗點名才上話筒（智邦）；不准塞進 InP／FAU／CPO 混桶
_OPT_SWITCH = {
    "2345": "智邦",
}
_OPT_SWITCH_NOTES = {
    "2345": "年前約25%；突破季線回測再介入",
}
_OPT_SWITCH_HEADER = "光通訊交換器"


def _pct_chg_n(db_path: str, sid: str, n: int = 5) -> Optional[float]:
    """近 n 根官方收相對％；缺柱＝None。"""
    if not db_path or not sid:
        return None
    try:
        conn = sqlite3.connect(db_path, timeout=8.0)
        try:
            rows = conn.execute(
                "SELECT close FROM daily_quotes WHERE stock_id=? "
                "ORDER BY date DESC LIMIT ?",
                (str(sid), int(n) + 1),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    if len(rows) <= n:
        return None
    try:
        a = float(rows[0][0] or 0)
        b = float(rows[n][0] or 0)
    except (TypeError, ValueError):
        return None
    if b <= 0 or a <= 0:
        return None
    return round((a / b - 1.0) * 100.0, 1)


def _avg_chg(rows: Sequence[Any], key: str = "chg5") -> Optional[float]:
    xs: List[float] = []
    for r in rows:
        if isinstance(r, dict):
            p = r.get(key)
        elif isinstance(r, (tuple, list)) and len(r) >= 3:
            p = r[2]
        else:
            p = None
        if p is not None:
            try:
                xs.append(float(p))
            except (TypeError, ValueError):
                pass
    if not xs:
        return None
    return round(sum(xs) / len(xs), 1)


def _rank_by_chg5(
    rows: Sequence[Dict[str, Any]], *, top: int = 3
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    scored = [r for r in rows if r.get("chg5") is not None]
    scored = sorted(scored, key=lambda x: float(x["chg5"]), reverse=True)
    if not scored:
        return [], []
    return scored[:top], list(reversed(scored[-top:]))


def field_roster_bars(
    db_path: str,
    field: str,
    *,
    members: Optional[Sequence[Tuple[str, str]]] = None,
    n5: int = 5,
    n20: int = 20,
) -> Dict[str, Any]:
    """類股→教過的成員股＋近窗官方柱。缺柱仍留檔號，不准假數。"""
    field = str(field or "").strip()
    out: Dict[str, Any] = {
        "ok": False,
        "field": field,
        "members": [],
        "avg_5d": None,
        "avg_20d": None,
        "strong": [],
        "weak": [],
    }
    if not field:
        return out
    pairs: List[Tuple[str, str]] = []
    if members:
        pairs = [(str(s), str(n or "")) for s, n in members if s]
    else:
        for sid in TAUGHT_GROUPS.get(field) or ():
            pairs.append((str(sid), ""))
        if not pairs:
            for g in _GROUPS:
                if str(g.get("field") or "") == field:
                    for sid, name in list(g.get("leaders") or ()) + list(
                        g.get("members") or ()
                    ):
                        if sid:
                            pairs.append((str(sid), str(name or "")))
                    break
    seen: Dict[str, str] = {}
    for sid, name in pairs:
        if sid and sid not in seen:
            seen[sid] = name
    rows: List[Dict[str, Any]] = []
    for sid, name in seen.items():
        nm = name or _OPT_ROSTER_NAMES.get(sid) or _stock_name(db_path, sid, sid)
        rows.append(
            {
                "sid": sid,
                "name": nm,
                "chg5": _pct_chg_n(db_path, sid, n5),
                "chg20": _pct_chg_n(db_path, sid, n20),
            }
        )
    strong, weak = _rank_by_chg5(rows)
    out.update(
        {
            "ok": bool(rows),
            "members": rows,
            "avg_5d": _avg_chg(rows, "chg5"),
            "avg_20d": _avg_chg(rows, "chg20"),
            "strong": strong,
            "weak": weak,
        }
    )
    return out


def spoken_field_roster_judge(
    spoken: str,
    db_path: str = "",
    *,
    fields: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """他點到某一類股 → 展開所屬股票＋近5日柱，判斷近窗誰強誰弱。不是買訊。

    光通訊另走 optical_tier_insight（InP／連接次層）。這裡處理散熱／PCB／ASIC 等。
    """
    text = str(spoken or "")
    out: Dict[str, Any] = {"ok": False, "fields": {}, "lines": []}
    if not text and not fields:
        return out
    want: List[str] = []
    if fields:
        want = [str(f) for f in fields if f]
    else:
        for g in _GROUPS:
            fld = str(g.get("field") or "")
            if not fld or fld == "光通訊":
                continue
            needles = [fld]
            needles.extend(str(x) for x in (g.get("names") or ()) if x)
            if any(n and n in text for n in needles):
                want.append(fld)
    # 去重保序
    seen_f: List[str] = []
    for f in want:
        if f and f not in seen_f and f != "光通訊":
            seen_f.append(f)
    lines: List[str] = []
    pack: Dict[str, Any] = {}
    for fld in seen_f[:6]:
        g = next((x for x in _GROUPS if str(x.get("field") or "") == fld), None)
        mem = None
        if g:
            mem = list(g.get("leaders") or ()) + list(g.get("members") or ())
        hit = field_roster_bars(db_path, fld, members=mem)
        pack[fld] = hit
        if not hit.get("ok"):
            continue
        n = len(hit.get("members") or [])
        avg = hit.get("avg_5d")
        bits = [f"{fld}整組 {n} 檔"]
        if avg is not None:
            bits.append(f"近5日均 {avg:+.1f}%")
        st = hit.get("strong") or []
        wk = hit.get("weak") or []
        if st:
            bits.append(
                "強 "
                + "、".join(
                    f"{r['name']}{float(r['chg5']):+.1f}%" for r in st[:2]
                )
            )
        if wk:
            st_ids = {str(r.get("sid") or "") for r in st[:2]}
            wk_show = [r for r in wk[:2] if str(r.get("sid") or "") not in st_ids]
            if wk_show:
                bits.append(
                    "弱 "
                    + "、".join(
                        f"{r['name']}{float(r['chg5']):+.1f}%" for r in wk_show
                    )
                )
        lines.append("；".join(bits) + "（類股展開對質）")
    out.update({"ok": bool(lines), "fields": pack, "lines": lines})
    return out


def spoken_blob_from_events(
    events: Sequence[Dict[str, Any]], db_path: str = ""
) -> str:
    """主文＋自回＋reply_to／父文拼成聯想用正文（路人楼不當判斷）。"""
    parts: List[str] = []
    parent_ids: List[str] = []
    for ev in events or ():
        if not isinstance(ev, dict):
            continue
        t = str(ev.get("text") or "").strip()
        if t:
            parts.append(t)
        rt = str(ev.get("reply_to_text") or "").strip()
        if rt:
            parts.append(rt)
        if str(ev.get("kind") or "post") == "reply":
            par = str(ev.get("parent") or "").strip()
            if par:
                parent_ids.append(par)
    # 補父文：回文只講「上詮更弱」時，父文的光通訊／InP 才能觸發整組展開
    if db_path and parent_ids:
        uniq = list(dict.fromkeys(parent_ids))[:40]
        try:
            conn = sqlite3.connect(db_path, timeout=8.0)
            try:
                q = ",".join("?" * len(uniq))
                rows = conn.execute(
                    f"SELECT text FROM biaoke_posts WHERE id IN ({q})",
                    tuple(uniq),
                ).fetchall()
                for r in rows:
                    blob = str(r[0] or "").strip()
                    if blob:
                        parts.append(blob)
            finally:
                conn.close()
        except sqlite3.Error:
            pass
    return "\n".join(p for p in parts if p).strip()


def record_spoken_field_expand(
    db_path: str,
    events: Sequence[Dict[str, Any]] | None = None,
    *,
    spoken: str = "",
    as_of: str = "",
) -> Dict[str, Any]:
    """抓到主文／自回後：聯想類股→展開成員→凍官方柱＋判斷句。失敗吞掉。不是買訊。"""
    out: Dict[str, Any] = {
        "ok": False,
        "n": 0,
        "optical": {},
        "field_expand": {},
        "lines": [],
    }
    if not db_path:
        return out
    blob = str(spoken or "").strip() or spoken_blob_from_events(events or (), db_path)
    if not blob:
        return out
    optical = optical_tier_insight(blob, db_path)
    field_expand = spoken_field_roster_judge(blob, db_path)
    asic_ic = asic_ic_peer_insight(blob, db_path)
    lines: List[str] = []
    for ol in optical.get("lines") or []:
        if ol and ol not in lines:
            lines.append(str(ol))
    for fl in field_expand.get("lines") or []:
        if fl and fl not in lines:
            lines.append(str(fl))
    for al in asic_ic.get("lines") or []:
        if al and al not in lines:
            lines.append(str(al))
    rows: List[Dict[str, Any]] = []
    # 光通訊整組
    for r in optical.get("roster") or []:
        sid = str(r.get("sid") or "").strip()
        if not sid:
            continue
        rows.append(
            {
                "sid": sid,
                "stock_id": sid,
                "name": str(r.get("name") or ""),
                "stock_name": str(r.get("name") or ""),
                "pct_change": r.get("chg5"),
                "field": "光通訊",
                "role": str(r.get("tier") or "other"),
                "why": "類股展開對質",
            }
        )
    for r in optical.get("cpo") or []:
        sid = str(r.get("sid") or "").strip()
        if not sid:
            continue
        rows.append(
            {
                "sid": sid,
                "stock_id": sid,
                "name": str(r.get("name") or ""),
                "stock_name": str(r.get("name") or ""),
                "pct_change": r.get("chg5"),
                "field": "CPO敘事",
                "role": "cpo",
                "why": "類股展開對質",
            }
        )
    # 其他點到的類股
    for fld, pack in (field_expand.get("fields") or {}).items():
        for r in (pack or {}).get("members") or []:
            sid = str(r.get("sid") or "").strip()
            if not sid:
                continue
            rows.append(
                {
                    "sid": sid,
                    "stock_id": sid,
                    "name": str(r.get("name") or ""),
                    "stock_name": str(r.get("name") or ""),
                    "pct_change": r.get("chg5"),
                    "field": str(fld),
                    "role": "member",
                    "why": "類股展開對質",
                }
            )
    # 二軍 IC 設計：錨定＋相關池
    for r in asic_ic.get("anchors") or []:
        sid = str(r.get("sid") or "").strip()
        if not sid:
            continue
        rows.append(
            {
                "sid": sid,
                "stock_id": sid,
                "name": str(r.get("name") or ""),
                "stock_name": str(r.get("name") or ""),
                "pct_change": r.get("chg5"),
                "field": "ASIC錨定",
                "role": "anchor",
                "why": "二軍IC設計聯想",
            }
        )
    for r in asic_ic.get("peers") or []:
        sid = str(r.get("sid") or "").strip()
        if not sid:
            continue
        rows.append(
            {
                "sid": sid,
                "stock_id": sid,
                "name": str(r.get("name") or ""),
                "stock_name": str(r.get("name") or ""),
                "pct_change": r.get("chg5"),
                "field": "二軍IC設計",
                "role": str(r.get("chain") or "peer"),
                "why": "二軍IC設計聯想",
            }
        )
    n = 0
    if rows:
        try:
            from judge_tape import remember_rows

            # 同一日同一檔只留最後一筆：先去重保序
            seen: Dict[str, Dict[str, Any]] = {}
            for r in rows:
                seen[str(r["sid"])] = r
            n = int(
                remember_rows(
                    db_path,
                    "biaoke_field",
                    list(seen.values()),
                    as_of=as_of,
                    pick="expand",
                    src="biaoke_field",
                )
                or 0
            )
        except Exception:
            n = 0
    out.update(
        {
            "ok": bool(lines or n),
            "n": n,
            "optical": optical,
            "field_expand": field_expand,
            "asic_ic": asic_ic,
            "lines": lines,
        }
    )
    return out


def optical_tier_insight(spoken: str, db_path: str = "") -> Dict[str, Any]:
    """點到光通訊／InP／CPO → 展開整組教過成員＋近窗柱，對質次層說法。

    聯想規則：不是只記他點名的兩三檔；要把光通訊所屬股票全抓出來算官方柱，
    再判 InP／連接／其他誰強，對不對得上「主流是 InP 不是 CPO」。不准當買訊。
    """
    text = str(spoken or "")
    out: Dict[str, Any] = {
        "ok": False,
        "inp": [],
        "connect": [],
        "other": [],
        "cpo": [],
        "roster": [],
        "inp_avg_5d": None,
        "connect_avg_5d": None,
        "roster_avg_5d": None,
        "lines": [],
    }
    if not text:
        return out
    if not any(k in text for k in _OPT_TRIGGER):
        return out

    # 整組展開：TAUGHT 光通訊名冊，不是只抓正文點名
    roster_hit = field_roster_bars(
        db_path,
        "光通訊",
        members=[(sid, _OPT_ROSTER_NAMES.get(sid, "")) for sid in (TAUGHT_GROUPS.get("光通訊") or ())],
    )
    roster = list(roster_hit.get("members") or [])
    for r in roster:
        sid = str(r.get("sid") or "")
        if sid in _OPT_INP:
            r["tier"] = "inp"
            if not r.get("name") or r["name"] == sid:
                r["name"] = _OPT_INP[sid]
        elif sid in _OPT_CONNECT:
            r["tier"] = "connect"
            if not r.get("name") or r["name"] == sid:
                r["name"] = _OPT_CONNECT[sid]
        else:
            r["tier"] = "other"

    inp = [r for r in roster if r.get("tier") == "inp"]
    conn_l = [r for r in roster if r.get("tier") == "connect"]
    other = [r for r in roster if r.get("tier") == "other"]

    cpo: List[Dict[str, Any]] = []
    if "CPO" in text or "大立光" in text or "FAU" in text:
        for sid, name in _OPT_CPO_FACE.items():
            cpo.append(
                {
                    "sid": sid,
                    "name": name,
                    "chg5": _pct_chg_n(db_path, sid, 5),
                    "chg20": _pct_chg_n(db_path, sid, 20),
                    "tier": "cpo",
                }
            )

    inp_avg = _avg_chg(inp, "chg5")
    conn_avg = _avg_chg(conn_l, "chg5")
    roster_avg = roster_hit.get("avg_5d")
    strong, weak = _rank_by_chg5(roster)

    lines: List[str] = []
    n_all = len(roster)
    if n_all:
        avg_bit = f"；近5日均 {roster_avg:+.1f}%" if roster_avg is not None else ""
        lines.append(f"光通訊整組展開 {n_all} 檔{avg_bit}（教過名冊）")
    if inp or "InP" in text:
        names = "、".join(str(r.get("name") or "") for r in inp[:5]) or "聯亞／全新／IET"
        lines.append(f"次層 InP＝{names}≠組裝／記憶體長相清楚票（參考）")
    if cpo or ("CPO" in text and "大立光" in text):
        lines.append("CPO 敘事近窗他點大立光；主流他說過是 InP 不是 CPO（參考）")
    if conn_l:
        names = "、".join(str(r.get("name") or "") for r in conn_l[:3])
        weak_claim = "上詮" in text and (
            "更弱" in text or "專注聯亞" in text or "聯亞、全新" in text
        )
        extra = "；他近窗叫上詮更弱、先看聯亞全新" if weak_claim else ""
        lines.append(f"連接／舊矽光子側 {names}{extra}（參考）")
    if strong:
        lines.append(
            "近5日柱強 "
            + "、".join(f"{r['name']}{float(r['chg5']):+.1f}%" for r in strong[:3])
            + "（整組對質）"
        )
    if weak:
        lines.append(
            "近5日柱弱 "
            + "、".join(f"{r['name']}{float(r['chg5']):+.1f}%" for r in weak[:3])
            + "（整組對質）"
        )
    if inp_avg is not None and conn_avg is not None:
        if inp_avg > conn_avg + 1.0:
            lines.append(
                f"近5日官方柱 InP 均 {inp_avg:+.1f}%＞連接側 {conn_avg:+.1f}%（印證主流InP）"
            )
        elif conn_avg > inp_avg + 1.0:
            lines.append(
                f"近5日官方柱連接側 {conn_avg:+.1f}%＞InP 均 {inp_avg:+.1f}%（與主流InP句對質）"
            )
        else:
            lines.append(
                f"近5日官方柱 InP 均 {inp_avg:+.1f}%／連接側 {conn_avg:+.1f}%（接近）"
            )
    elif inp_avg is not None:
        lines.append(f"近5日官方柱 InP 層均 {inp_avg:+.1f}%（參考）")
    if lines:
        lines.append("觸類：點到類股就展開所屬股對柱；切入只認黃金買點")
    out.update(
        {
            "ok": bool(lines),
            "inp": inp,
            "connect": conn_l,
            "other": other,
            "cpo": cpo,
            "roster": roster,
            "inp_avg_5d": inp_avg,
            "connect_avg_5d": conn_avg,
            "roster_avg_5d": roster_avg,
            "lines": lines,
        }
    )
    return out


# 二軍 IC 設計聯想：錨定台積／創意／聯發；愛普＝記憶體IC≠這主流（他說過）
# 話筒 ASIC 介紹龍頭／相關鏈見 _ASIC_LEADERS／_ASIC_RELATED（不含台積平台）
_ASIC_IC_ANCHORS = (
    ("2330", "台積電"),
    ("3443", "創意"),
    ("2454", "聯發科"),
)
_ASIC_IC_MEM = {
    "6531": "愛普",
    "3006": "晶豪科",
    "3014": "聯陽",
    "5351": "鈺創",
    "8299": "群聯",
}
_ASIC_IC_ASK = re.compile(
    r"(二軍.{0,12}IC|IC設計.{0,24}(ASIC|台積|創意|聯發)|"
    r"(ASIC|台積電?|創意|聯發科?).{0,24}(相關.?IC|IC設計|IC 設計)|"
    r"相關的IC設計|愛普.{0,16}記憶體|主流就是和這三|"
    r"二軍IC設計|重中之重.{0,12}IC|"
    r"炒ASIC.{0,20}IC設計|ASIC\s*/\s*IC設計|最強主流是ASIC|"
    r"不是其他\s*IC設計|主流.{0,8}IC設計)"
)


def _close_by_date(db_path: str, sid: str, n: int = 22) -> List[Tuple[str, float]]:
    if not db_path or not sid:
        return []
    try:
        conn = sqlite3.connect(db_path, timeout=8.0)
        try:
            rows = conn.execute(
                "SELECT date, close FROM daily_quotes WHERE stock_id=? "
                "ORDER BY REPLACE(CAST(date AS TEXT),'-','') DESC LIMIT ?",
                (str(sid), int(n)),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    out: List[Tuple[str, float]] = []
    for d, c in reversed(rows or ()):
        try:
            px = float(c or 0)
        except (TypeError, ValueError):
            continue
        if px > 0:
            out.append((_ymd(d), px))
    return out


def _rets_aligned(
    a: Sequence[Tuple[str, float]], b: Sequence[Tuple[str, float]]
) -> Tuple[List[float], List[float]]:
    mb = {d: c for d, c in b}
    ra: List[float] = []
    rb: List[float] = []
    prev_a: Optional[float] = None
    prev_b: Optional[float] = None
    for d, ca in a:
        cb = mb.get(d)
        if cb is None:
            prev_a = ca
            continue
        if prev_a and prev_b and prev_a > 0 and prev_b > 0:
            ra.append(ca / prev_a - 1.0)
            rb.append(cb / prev_b - 1.0)
        prev_a = ca
        prev_b = cb
    return ra, rb


def _pearson(xs: Sequence[float], ys: Sequence[float]) -> Optional[float]:
    n = min(len(xs), len(ys))
    if n < 5:
        return None
    x = list(xs[:n])
    y = list(ys[:n])
    mx = sum(x) / n
    my = sum(y) / n
    num = sum((a - mx) * (b - my) for a, b in zip(x, y))
    denx = sum((a - mx) ** 2 for a in x) ** 0.5
    deny = sum((b - my) ** 2 for b in y) ** 0.5
    if denx <= 1e-12 or deny <= 1e-12:
        return None
    return round(num / (denx * deny), 2)


def _ic_design_peer_ids(db_path: str) -> List[Tuple[str, str, str]]:
    """相關 IC 設計池＝IP/ASIC＋IC-設計；排除記憶體IC設計與三錨。"""
    anchor_ids = {s for s, _ in _ASIC_IC_ANCHORS}
    out: Dict[str, Tuple[str, str]] = {}
    # 沒庫時仍有 ASIC 教過名冊
    for sid in TAUGHT_GROUPS.get("ASIC") or ():
        if sid not in anchor_ids and sid not in _ASIC_IC_MEM:
            out[str(sid)] = (_OPT_ROSTER_NAMES.get(str(sid), ""), "IP/ASIC")
    # 固定旁名：他提過、且屬 ASIC／IC 設計聯想（非記憶體）
    for sid, name, chain in (
        ("3035", "智原", "IP/ASIC"),
        ("3661", "世芯-KY", "IP/ASIC"),
        ("3529", "力旺", "IP/ASIC"),
        ("6643", "M31", "IP/ASIC"),
        ("6533", "晶心科", "IP/ASIC"),
        ("4966", "譜瑞-KY", "IC-設計"),
        ("5274", "信驊", "IC-設計"),
        ("2379", "瑞昱", "IC-設計"),
        ("3034", "聯詠", "IC-設計"),
    ):
        if sid not in anchor_ids:
            out[sid] = (name, chain)
    if db_path:
        try:
            conn = sqlite3.connect(db_path, timeout=8.0)
            try:
                hit = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='stock_fine_industry'"
                ).fetchone()
                if hit:
                    rows = conn.execute(
                        "SELECT stock_id, chain FROM stock_fine_industry "
                        "WHERE chain IN ('電子上游-IP/ASIC','電子上游-IC-設計') "
                        "OR chain LIKE '%IP/ASIC%' OR chain LIKE '%IC-設計%'"
                    ).fetchall()
                    for sid, chain in rows:
                        sid = str(sid or "").strip()
                        ch = str(chain or "")
                        if not sid or sid in anchor_ids or sid in _ASIC_IC_MEM:
                            continue
                        if "記憶體" in ch:
                            continue
                        if "IP/ASIC" in ch or ch.endswith("IC-設計") or "IC-設計" in ch:
                            tag = "IP/ASIC" if "ASIC" in ch or "IP/" in ch else "IC-設計"
                            nm = out.get(sid, ("", tag))[0]
                            out[sid] = (nm or _stock_name(db_path, sid, sid), tag)
            finally:
                conn.close()
        except sqlite3.Error:
            pass
    return [(s, n or s, c) for s, (n, c) in sorted(out.items())]


def asic_ic_peer_insight(spoken: str, db_path: str = "") -> Dict[str, Any]:
    """他說二軍 IC 設計要找跟台積／創意／聯發相關的 → 展開池、對位階／連動／空間。

    愛普＝記憶體IC設計，他說過不是這主流。不准當買訊；切入只認黃金買點。
    """
    text = str(spoken or "")
    out: Dict[str, Any] = {
        "ok": False,
        "anchors": [],
        "peers": [],
        "memory_note": [],
        "lines": [],
    }
    if not text or not _ASIC_IC_ASK.search(text):
        # 弱觸發：同時點 ASIC＋IC設計／二軍
        weak = (
            ("ASIC" in text or "創意" in text)
            and ("IC設計" in text or "IC 設計" in text or "二軍" in text)
        )
        if not weak:
            return out

    anchors: List[Dict[str, Any]] = []
    for sid, name in _ASIC_IC_ANCHORS:
        st = _stats(_bars(db_path, sid, "")) if db_path else None
        anchors.append(
            {
                "sid": sid,
                "name": name,
                "chg5": _pct_chg_n(db_path, sid, 5),
                "chg20": _pct_chg_n(db_path, sid, 20),
                "vs20": None if not st else round(float(st["vs20"]), 1),
                "vs60": None if not st else round(float(st["vs60"]), 1),
                "broke": bool(st.get("broke")) if st else None,
            }
        )
    anchor_series = {
        sid: _close_by_date(db_path, sid, 22) for sid, _n in _ASIC_IC_ANCHORS
    }
    peers_raw = _ic_design_peer_ids(db_path)
    peers: List[Dict[str, Any]] = []
    for sid, name, chain in peers_raw:
        st = _stats(_bars(db_path, sid, "")) if db_path else None
        series = _close_by_date(db_path, sid, 22)
        corrs: Dict[str, Optional[float]] = {}
        for aid, aname in _ASIC_IC_ANCHORS:
            ra, rb = _rets_aligned(series, anchor_series.get(aid) or [])
            corrs[aname] = _pearson(ra, rb)
        corr_vals = [c for c in corrs.values() if c is not None]
        max_corr = max(corr_vals) if corr_vals else None
        vs20 = None if not st else round(float(st["vs20"]), 1)
        room = None
        if vs20 is not None:
            if vs20 <= -8.0 and not (st or {}).get("broke"):
                room = "space"  # 相對還有空間（參考）
            elif vs20 >= -2.0:
                room = "thin"
            else:
                room = "mid"
        peers.append(
            {
                "sid": sid,
                "name": name or sid,
                "chain": chain,
                "chg5": _pct_chg_n(db_path, sid, 5),
                "chg20": _pct_chg_n(db_path, sid, 20),
                "vs20": vs20,
                "vs60": None if not st else round(float(st["vs60"]), 1),
                "broke": bool(st.get("broke")) if st else None,
                "corr": corrs,
                "max_corr": max_corr,
                "room": room,
            }
        )

    # 排序：連動高優先，其次位階仍低
    def _peer_key(p: Dict[str, Any]) -> Tuple[float, float]:
        mc = p.get("max_corr")
        vs = p.get("vs20")
        return (
            -(float(mc) if mc is not None else -1.0),
            float(vs) if vs is not None else 0.0,
        )

    peers.sort(key=_peer_key)
    peers = peers[:16]

    mem_note: List[Dict[str, Any]] = []
    if "愛普" in text or "6531" in text or "記憶體" in text:
        for sid, name in _ASIC_IC_MEM.items():
            if name in text or sid in text or name == "愛普":
                if name != "愛普" and name not in text and sid not in text:
                    continue
                mem_note.append(
                    {
                        "sid": sid,
                        "name": name,
                        "chg5": _pct_chg_n(db_path, sid, 5),
                        "vs20": None,
                        "note": "記憶體IC設計，他說過不是台積／創意／聯發這主流",
                    }
                )
                if name == "愛普":
                    break
        if not mem_note and ("愛普" in text or "記憶體" in text):
            mem_note.append(
                {
                    "sid": "6531",
                    "name": "愛普",
                    "chg5": _pct_chg_n(db_path, "6531", 5),
                    "vs20": None,
                    "note": "記憶體IC設計，他說過不是台積／創意／聯發這主流",
                }
            )

    lines: List[str] = []
    lines.append(
        "二軍IC設計聯想＝跟台積電／創意／聯發科相關（IP/ASIC＋IC設計）；"
        "愛普屬記憶體IC≠這主流（參考）"
    )
    a_avg = _avg_chg(
        [{"chg5": a.get("chg5")} for a in anchors],
        "chg5",
    )
    if a_avg is not None:
        drive = "龍頭近5日均偏多、有帶動條件" if a_avg > 0.5 else (
            "龍頭近5日均偏弱、二軍跟漲宜慎" if a_avg < -0.5 else "龍頭近5日均不強不弱"
        )
        bits = "、".join(
            f"{a['name']}"
            + (f"{float(a['chg5']):+.1f}%" if a.get("chg5") is not None else "")
            for a in anchors
        )
        lines.append(f"錨定 {bits}；{drive}（{a_avg:+.1f}%）")
    linked = [p for p in peers if p.get("max_corr") is not None and float(p["max_corr"]) >= 0.35]
    if linked:
        lines.append(
            "近窗與龍頭連動較高 "
            + "、".join(
                f"{p['name']}ρ{float(p['max_corr']):.2f}" for p in linked[:4]
            )
            + "（對質）"
        )
    space = [p for p in peers if p.get("room") == "space" and p.get("vs20") is not None]
    thin = [p for p in peers if p.get("room") == "thin" and p.get("vs20") is not None]
    if space:
        lines.append(
            "位階相對低、空間較厚 "
            + "、".join(f"{p['name']}距20高{float(p['vs20']):+.1f}%" for p in space[:4])
            + "（參考，切入只認黃金買點）"
        )
    if thin:
        lines.append(
            "已近20高、空間薄 "
            + "、".join(f"{p['name']}距20高{float(p['vs20']):+.1f}%" for p in thin[:3])
            + "（參考）"
        )
    # 跟漲：近5日％相對龍頭
    if a_avg is not None:
        lag = [
            p
            for p in peers
            if p.get("chg5") is not None
            and float(p["chg5"]) < a_avg - 2.0
            and p.get("max_corr") is not None
            and float(p["max_corr"]) >= 0.25
        ]
        lead_p = [
            p
            for p in peers
            if p.get("chg5") is not None and float(p["chg5"]) > a_avg + 2.0
        ]
        if lag:
            lines.append(
                "連動在、漲幅落後龍頭 "
                + "、".join(
                    f"{p['name']}{float(p['chg5']):+.1f}%" for p in lag[:3]
                )
                + "（跟不跟得上待對質）"
            )
        if lead_p:
            lines.append(
                "近5日強過錨定均 "
                + "、".join(
                    f"{p['name']}{float(p['chg5']):+.1f}%" for p in lead_p[:3]
                )
                + "（是否透支另看位階）"
            )
    for m in mem_note:
        lines.append(f"{m['name']}＝{m['note']}（參考）")
    if lines:
        lines.append("聯想對質；切入只認黃金買點")
    out.update(
        {
            "ok": bool(lines),
            "anchors": anchors,
            "peers": peers,
            "memory_note": mem_note,
            "lines": lines,
        }
    )
    return out


def biaoke_week_link(
    db_path: str,
    *,
    start: str = "",
    end: str = "",
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """洞燭聯動層：本週飆大點名族群／個股／他已點位階摘要。只參考，不准當買訊。"""
    empty: Dict[str, Any] = {
        "ok": False,
        "start": "",
        "end": "",
        "mains": 0,
        "replies": 0,
        "fields": [],
        "names": [],
        "sids": [],
        "levels": [],
        "optical": {},
        "field_expand": {},
        "asic_ic": {},
        "infer": [],
        "lines": [],
    }
    if not db_path:
        return empty
    if start and end:
        a, b = str(start)[:10], str(end)[:10]
    else:
        a, b = recent_spoken_range(db_path, now=now)
    start, end = a, b
    spoken = week_spoken(db_path, start=start, end=end, now=now)
    if not spoken:
        return {**empty, "start": start, "end": end}
    # 聯動族群：認族名／針字／他本週點名的主流詞，不因單一檔跨族別名誤觸（如穩懋→低軌）。
    fields: List[str] = []
    for g in _GROUPS:
        needles = [str(g.get("field") or "")]
        needles.extend(str(x) for x in (g.get("needles") or ()) if x)
        for n in g.get("names") or ():
            if n in (
                "ASIC",
                "散熱",
                "光通訊",
                "InP",
                "PCB",
                "CCL",
                "ABF",
                "記憶體製造",
                "記憶體",
                "封測",
                "低軌衛星",
                "低軌",
            ):
                needles.append(str(n))
        if any(n and n in spoken for n in needles):
            fields.append(str(g["field"]))
    # 點名檔：tags＋正文 named_pairs（IET＝4971）
    names: List[str] = []
    sids: List[str] = []
    try:
        from biaoke_tape import named_pairs
    except Exception:
        named_pairs = None  # type: ignore
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        mains = conn.execute(
            "SELECT id, tags, text FROM biaoke_posts "
            "WHERE IFNULL(kind,'post')!='reply' AND date>=? AND date<=?",
            (start, end),
        ).fetchall()
        main_n = len(mains)
        parents = {str(r[0]) for r in mains if r and r[0]}
        reply_n = 0
        rows = list(mains)
        seen = set(parents)
        frontier = set(parents)
        for _ in range(4):
            if not frontier:
                break
            q = ",".join("?" * len(frontier))
            kids = conn.execute(
                f"SELECT id, tags, text FROM biaoke_posts "
                f"WHERE kind='reply' AND parent IN ({q})",
                tuple(frontier),
            ).fetchall()
            nxt = set()
            for kid in kids:
                reply_n += 1
                kid_id = str(kid[0] or "")
                if kid_id and kid_id not in seen:
                    seen.add(kid_id)
                    nxt.add(kid_id)
                    rows.append(kid)
            frontier = nxt
    except sqlite3.Error:
        return {**empty, "start": start, "end": end}
    finally:
        conn.close()
    name_c: Counter = Counter()
    sid_c: Counter = Counter()
    for _id, tags_raw, text in rows:
        tags = tags_raw
        if isinstance(tags, str):
            try:
                tags = json.loads(tags)
            except Exception:
                tags = []
        if named_pairs is not None:
            try:
                pairs = named_pairs(str(text or ""), tags)
            except Exception:
                pairs = []
            for sid, name in pairs or []:
                if sid:
                    sid_c[str(sid)] += 1
                if name:
                    name_c[str(name)] += 1
        for t in tags or []:
            if t:
                name_c[str(t)] += 1
    names = [n for n, _ in name_c.most_common(8)]
    sids = [s for s, _ in sid_c.most_common(8)]
    # 他已點過的大盤位（只摘原文出現的數字＋關／破／回測語境；不准補新價）
    levels: List[str] = []
    level_pat = re.compile(
        r"(?:突破|過|回測|關卡|關前|穿刺)?\s*([9／/]?\d{1,2}[/／]\d{1,2}\s*)?(\d{4,5})"
    )
    for m in level_pat.finditer(spoken):
        num = m.group(2)
        if not num:
            continue
        try:
            v = int(num)
        except ValueError:
            continue
        if v < 40000 or v > 60000:
            continue  # 只要大盤萬點級，個股價另在 names
        ctx = spoken[max(0, m.start() - 8) : m.end() + 4]
        label = f"{v}"
        if "48601" in label or v == 48601:
            label = "9/22 48601"
        elif v == 48218:
            label = "6/23 48218"
        elif v in (48373, 48602, 48647, 47500, 47400, 48200):
            label = str(v)
        else:
            label = str(v)
        if label not in levels and any(
            k in ctx for k in ("破", "關", "回測", "穿刺", "過", "整理")
        ):
            levels.append(label)
        if len(levels) >= 6:
            break
    lines: List[str] = [
        f"本週主文 {main_n}／自回 {reply_n}（{start[5:].replace('-','/')}–{end[5:].replace('-','/')}）",
    ]
    if fields:
        lines.append("點名族群 " + "、".join(fields[:6]) + "（參考）")
    if names:
        lines.append("點名檔 " + "、".join(names[:6]) + "（參考）")
    if levels:
        lines.append("他點大盤位 " + "、".join(levels[:5]) + "（官方柱對質，不准補新價）")
    # 觸類旁通：點到類股→展開所屬股＋官方柱對質；光通訊另拆 InP／連接
    optical = optical_tier_insight(spoken, db_path)
    for ol in optical.get("lines") or []:
        if ol and ol not in lines:
            lines.append(str(ol))
    field_expand = spoken_field_roster_judge(spoken, db_path, fields=fields)
    for fl in field_expand.get("lines") or []:
        if fl and fl not in lines:
            lines.append(str(fl))
    asic_ic = asic_ic_peer_insight(spoken, db_path)
    for al in asic_ic.get("lines") or []:
        if al and al not in lines:
            lines.append(str(al))
    # 融會：從近窗正文抽出「引領找股」判斷句（不是存檔清單）
    infer = _week_inference_lines(spoken, optical, field_expand, asic_ic, fields)
    for il in infer:
        if il and il not in lines:
            lines.append(il)
    # 智囊團活用句（直接抽 why／分層，不准回呼 advisor_pack→week_link）
    try:
        from biaoke_advisor import (
            cross_db_glance,
            dual_arrow_why,
            inp_asic_tiers,
            wave_why,
        )

        for il in (dual_arrow_why(spoken) or []) + (wave_why(spoken, db_path) or []):
            if il and il not in lines and il not in infer:
                infer.append(il)
                lines.append(il)
        for il in ((inp_asic_tiers(db_path, spoken) or {}).get("lines") or [])[:2]:
            if il and il not in lines and il not in infer:
                infer.append(il)
                lines.append(il)
        for il in ((cross_db_glance(db_path, "", sids=sids) or {}).get("lines") or [])[:2]:
            if il and il not in lines:
                lines.append(il)
    except Exception:
        pass
    lines.append("佔比仍主判；飆大引領找股方向")
    lines.append("切入只認黃金買點；智囊可跨庫查閱，不准只記不活用")
    return {
        "ok": True,
        "start": start,
        "end": end,
        "mains": main_n,
        "replies": reply_n,
        "fields": fields,
        "names": names,
        "sids": sids,
        "levels": levels,
        "optical": optical,
        "field_expand": field_expand,
        "asic_ic": asic_ic,
        "infer": infer,
        "lines": lines,
    }


def _week_inference_lines(
    spoken: str,
    optical: Dict[str, Any],
    field_expand: Dict[str, Any],
    asic_ic: Dict[str, Any],
    fields: Sequence[str],
) -> List[str]:
    """把近窗正文＋柱對質收成可餵洞燭精神的推論句。"""
    text = str(spoken or "")
    out: List[str] = []
    if not text:
        return out
    # ASIC 主流＋二軍 IC 設計引領
    if asic_ic.get("ok"):
        peers = asic_ic.get("peers") or []
        space = [p for p in peers if p.get("room") == "space"][:3]
        linked = [
            p
            for p in peers
            if p.get("max_corr") is not None and float(p["max_corr"]) >= 0.35
        ][:3]
        bit = "近窗他釘 ASIC／創意／聯發為主流→二軍往相關 IC 設計找"
        if "不是其他" in text and "IC設計" in text.replace(" ", ""):
            bit += "；他說過炒 ASIC 不是其他 IC／IP"
        if linked:
            bit += "；連動 "
            bit += "、".join(str(p.get("name") or "") for p in linked)
        if space:
            bit += "；位階仍低 "
            bit += "、".join(str(p.get("name") or "") for p in space)
        out.append(bit + "（引領找股）")
    # 光通訊次層
    if optical.get("ok"):
        ia, ca = optical.get("inp_avg_5d"), optical.get("connect_avg_5d")
        if ia is not None and ca is not None:
            if float(ia) > float(ca) + 1:
                out.append("近窗柱印證光通訊次層 InP＞連接側（他主流 InP 句）")
            elif float(ca) > float(ia) + 1:
                out.append("近窗柱連接側強過 InP＝與其主流 InP 句對質中")
    # 類股展開強弱
    for fld, pack in (field_expand.get("fields") or {}).items():
        avg = pack.get("avg_5d")
        st = pack.get("strong") or []
        if avg is None:
            continue
        if fld in (fields or []) or fld in text:
            nm = "、".join(str(x.get("name") or "") for x in st[:2])
            out.append(
                f"近窗「{fld}」整組均 {float(avg):+.1f}%"
                + (f"、強 {nm}" if nm else "")
                + "（類股展開）"
            )
    return out[:6]


def _named_keys(spoken: str) -> set:
    blob = spoken or ""
    out = set()
    for g in _GROUPS:
        if any(n and n in blob for n in g["names"]):
            out.add(g["key"])
    if any(k in blob for k in ("轉弱", "減碼", "整理三個月")) and "pcb" in out:
        pass
    return out


def _stirring(st: Dict[str, Any]) -> bool:
    """底部蠢蠢：贴近 20 高、60 高仍明顯在上、量起來。不是已先過前高的主戰場。
    轉弱／還要再跌的量價（爆量長上影／收在當日下半）不准當發動。"""
    try:
        vs20 = float(st["vs20"])
        vs60 = float(st["vs60"])
        volr = float(st["volr"])
        broke = bool(st["broke"])
    except (KeyError, TypeError, ValueError):
        return False
    try:
        from biaoke_vol_fake import is_fake_stir

        if is_fake_stir(st):
            return False
    except Exception:
        pass
    return vs20 >= -5.0 and vs60 <= -8.0 and volr >= 1.5 and not broke


def _empty_pick(line: str, *, cap: str = "", named: Optional[set] = None, missing: int = 0) -> Dict[str, Any]:
    named = named or set()
    named_txt = "、".join(g["field"] for g in _GROUPS if g["key"] in named)
    return {
        "how": _HOW,
        "cap": cap,
        "field": "",
        "key": "",
        "group": None,
        "laggard": None,
        "leader": None,
        "named": [g["field"] for g in _GROUPS if g["key"] in named],
        "named_txt": named_txt,
        "missing": missing,
        "line": line,
    }


def pick_unnamed_field(db_path: str, *, ask: str = "", spoken: Optional[str] = None) -> Dict[str, Any]:
    """結構化找法。對不上就空 field，不准猜。spoken=None 才讀最新主文；空字＝他沒開口。"""
    del ask
    if not db_path:
        return _empty_pick(_HOW + " 官方日 K 還沒這列，不准猜。")
    cap = _cap(db_path)
    if not cap:
        return _empty_pick(_HOW + " 官方完整日還沒，盤中未收不當官方收。")
    if spoken is None:
        spoken = latest_spoken(db_path)
    named = _named_keys(spoken)
    hits: List[Tuple[float, Dict[str, Any], Dict[str, Any], Optional[Tuple[str, str, Dict[str, Any]]]]] = []
    missing = 0
    for g in _flow_groups():
        if g["key"] in named:
            continue
        leaders = []
        for sid, name in g["leaders"]:
            st = _stats(_bars(db_path, sid, cap))
            if st:
                leaders.append((sid, name, st))
            else:
                missing += 1
        watch = list(g.get("laggards") or g["leaders"])
        for sid, name in watch:
            st = _stats(_bars(db_path, sid, cap))
            if not st:
                missing += 1
                continue
            if not _stirring(st):
                continue
            lead = leaders[0] if leaders else None
            if lead and lead[2].get("broke"):
                continue
            hits.append((float(st["volr"]), g, {"sid": sid, "name": name, **st}, lead))
    named_txt = "、".join(g["field"] for g in _GROUPS if g["key"] in named)
    extra = " 已點名的 " + named_txt + " 不當新族群。" if named_txt else ""
    if not hits:
        if missing:
            line = (
                _HOW
                + extra
                + f" 官方收 {cap} 還沒對上「還沒熱＋贴近20高＋量起來＋第一名還沒先過前高」的次族群，不准發明。"
            )
        else:
            line = (
                _HOW
                + extra
                + f" 官方收 {cap} 還沒對上底部蠢蠢的次族群，不准發明。"
            )
        return _empty_pick(line, cap=cap, named=named, missing=missing)
    hits.sort(key=lambda x: -x[0])
    _volr, g, st, lead = hits[0]
    lead_bit = ""
    if lead:
        lead_bit = (
            f"龍頭 {lead[1]} {lead[0]} 收 {_px(lead[2]['close'])}"
            f"{' 還沒先過前高' if not lead[2]['broke'] else ' 已先過前高'}。"
        )
    named_bit = ("已點名的 " + named_txt + " 不當新族群。") if named_txt else ""
    line = (
        _HOW
        + f" 官方收 {st['date']}：最像 {g['field']}，落後檔 {st['name']} {st['sid']}"
        f" 收 {_px(st['close'])} 距20高 {_pct(st['vs20'])} 距60高 {_pct(st['vs60'])}"
        f" 量比 {st['volr']:.2f}。{lead_bit}{named_bit}"
        "不是他當下點名。"
    )
    why = (
        f"還沒點名；落後檔 {st['name']} 贴近20高、60高仍明顯在上、量起來。"
        + (f" {lead_bit}" if lead_bit else "")
        + named_bit
        + "不是他當下點名。"
    )
    return {
        "how": _HOW,
        "cap": str(st["date"]),
        "field": g["field"],
        "key": g["key"],
        "group": g,
        "laggard": st,
        "leader": {"sid": lead[0], "name": lead[1], **lead[2]} if lead else None,
        "named": [x["field"] for x in _GROUPS if x["key"] in named],
        "named_txt": named_txt,
        "missing": missing,
        "why": why.strip(),
        "line": line,
    }


def scan_unnamed_field(db_path: str, *, ask: str = "", spoken: Optional[str] = None) -> str:
    """跟洞燭鈕同一套：主推細項＋最落後次級。矽格只是範例，不是固定名單。"""
    del ask
    data = dongzhu_picks(db_path, spoken=spoken)
    field = str(data.get("field") or "")
    if not field:
        return str(
            data.get("line")
            or (_HOW + " 還沒對上底部蠢蠢的次族群，不准發明。")
        )
    cap = str(data.get("cap") or "")
    lags = [x for x in list(data.get("laggards") or []) if x.get("sid")]
    lag_txt = "還沒有過門檻的次級。"
    if lags:
        names = "、".join(f"{x.get('name')} {x.get('sid')}" for x in lags[:3])
        lag_txt = f"捕捉最落後次級 {names}"
        vs = lags[0].get("vs20")
        if vs is not None:
            lag_txt += f" 距20高 {_pct(float(vs))}"
        lag_txt += "。"
    lead = data.get("leader") if isinstance(data.get("leader"), dict) else None
    lead_bit = ""
    if lead and (lead.get("name") or lead.get("sid")):
        close = lead.get("close")
        close_s = _px(float(close)) if close is not None else "—"
        lead_bit = (
            f"龍頭 {lead.get('name') or ''} {lead.get('sid') or ''} 收 {close_s}"
            f"{' 還沒先過前高' if not lead.get('broke') else ' 已先過前高'}。"
        )
    named = [str(x) for x in (data.get("named") or []) if x]
    named_bit = ("已點名的 " + "、".join(named) + " 不當新族群。") if named else ""
    return (
        _HOW
        + f" 官方收 {cap}：最像 {field}，"
        + lag_txt
        + lead_bit
        + named_bit
        + "不是他當下點名。"
    )


def share_cross_lines(db_path: str, *, spoken: Optional[str] = None) -> List[str]:
    """飆大對話用：洞燭同一套佔比短列。不是買訊、不進海選、不改黃金買點。"""
    data = dongzhu_picks(db_path, spoken=spoken) if db_path else {}
    lines = ["官方佔比（洞燭同一套）"]
    field = str((data or {}).get("field") or "")
    if not field:
        lines.append("還沒對上先機產業鏈")
        return lines
    lines.append(f"此刻最像 {field}")
    parts = [str(x) for x in list((data or {}).get("layers") or []) if str(x)]
    if parts:
        lines.append(f"產業鏈 {parts[-1]}")
    sign = str((data or {}).get("pre_sign") or "")
    if sign == "pre":
        lines.append("佔比升還沒第一＝先機")
    elif sign == "chase":
        lines.append("已是當天第一名，偏晚")
    elif sign == "leaving":
        lines.append("佔比在退，人去樓空")
    vs = (data or {}).get("pre_vs20")
    if vs is not None and (data or {}).get("pre_ok"):
        try:
            lines.append(f"次級距20高 {_pct(float(vs))}")
        except (TypeError, ValueError):
            pass
    elif vs is not None:
        try:
            fv = float(vs)
            if abs(fv) > 1e-9:
                lines.append(f"次級距20高 {_pct(fv)}")
        except (TypeError, ValueError):
            pass
    lines.extend(_share_path_lines((data or {}).get("flow") or {}))
    return lines


def format_share_cross(db_path: str, *, spoken: Optional[str] = None) -> str:
    from tg_layout import html_escape

    return "\n".join(
        html_escape(x) for x in share_cross_lines(db_path, spoken=spoken) if x
    )


def _stock_name(db_path: str, sid: str, fallback: str = "") -> str:
    if fallback and fallback != sid:
        return fallback
    if not db_path or not sid:
        return sid
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        row = conn.execute(
            "SELECT stock_name FROM daily_quotes WHERE stock_id=? "
            "AND IFNULL(stock_name,'')!='' AND stock_name!=stock_id "
            "ORDER BY REPLACE(CAST(date AS TEXT),'-','') DESC LIMIT 1",
            (sid,),
        ).fetchone()
        if not row:
            hit = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_universe'"
            ).fetchone()
            if hit:
                row = conn.execute(
                    "SELECT stock_name FROM stock_universe WHERE stock_id=? LIMIT 1",
                    (sid,),
                ).fetchone()
    except sqlite3.Error:
        row = None
    finally:
        conn.close()
    name = str(row[0] or "").strip() if row else ""
    return name or fallback or sid


def group_members(db_path: str, group: Optional[Dict[str, Any]]) -> List[Tuple[str, str]]:
    """族內成員＝他點過的龍頭／落後檔 ＋ 籌碼K細項鏈對得上的。不准發明次族群。"""
    if not group:
        return []
    out: Dict[str, str] = {}
    for sid, name in (
        list(group.get("leaders") or ())
        + list(group.get("laggards") or ())
        + list(group.get("members") or ())
    ):
        sid = str(sid or "").strip()
        if sid:
            out[sid] = str(name or sid)
    needles = tuple(group.get("needles") or ())
    chain = str(group.get("chain") or "").strip()
    if db_path and (needles or chain):
        conn = sqlite3.connect(db_path, timeout=8.0)
        try:
            hit = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_fine_industry'"
            ).fetchone()
            if hit:
                rows: List[Any] = []
                if chain:
                    rows.extend(
                        conn.execute(
                            "SELECT stock_id, chain FROM stock_fine_industry "
                            "WHERE REPLACE(chain,'／','-')=? OR chain=?",
                            (chain, chain),
                        ).fetchall()
                    )
                if needles:
                    clauses = " OR ".join(["chain LIKE ?" for _ in needles])
                    rows.extend(
                        conn.execute(
                            f"SELECT stock_id, chain FROM stock_fine_industry WHERE {clauses}",
                            tuple(f"%{n}%" for n in needles),
                        ).fetchall()
                    )
                from industry_fine import is_catchall_finest

                for sid, raw_chain in rows:
                    sid = str(sid or "").strip()
                    if not sid or sid in out:
                        continue
                    parts = _split_chain_text(str(raw_chain or ""))
                    if parts and is_catchall_finest(parts[-1]):
                        continue
                    out[sid] = _stock_name(db_path, sid, "")
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    return [(sid, out[sid]) for sid in sorted(out)]


def _has_chip_cols(conn: sqlite3.Connection) -> bool:
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(daily_quotes)")}
    return {"foreign_net", "trust_net", "dealer_net"} <= cols


def ensure_dongzhu_flow_table(db_path: str) -> None:
    if not db_path:
        return
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS dongzhu_flow_tape (
                date TEXT NOT NULL,
                group_key TEXT NOT NULL,
                field TEXT NOT NULL,
                three_net INTEGER DEFAULT 0,
                member_n INTEGER DEFAULT 0,
                pos_member INTEGER DEFAULT 0,
                market_in INTEGER DEFAULT 0,
                market_out INTEGER DEFAULT 0,
                share_pct REAL DEFAULT 0,
                share_chg REAL DEFAULT 0,
                fine_tag TEXT DEFAULT '',
                PRIMARY KEY (date, group_key)
            )
            """
        )
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(dongzhu_flow_tape)")}
        for name, spec in (
            ("pos_member", "INTEGER DEFAULT 0"),
            ("market_in", "INTEGER DEFAULT 0"),
            ("market_out", "INTEGER DEFAULT 0"),
            ("share_pct", "REAL DEFAULT 0"),
            ("share_chg", "REAL DEFAULT 0"),
            ("fine_tag", "TEXT DEFAULT ''"),
        ):
            if name not in cols:
                conn.execute(f"ALTER TABLE dongzhu_flow_tape ADD COLUMN {name} {spec}")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_dongzhu_flow_key ON dongzhu_flow_tape(group_key, date)"
        )
        conn.commit()
    finally:
        conn.close()


_PRECURSOR_MEMO: Dict[str, Dict[str, Any]] = {}


def ensure_dongzhu_precursor_table(db_path: str) -> None:
    if not db_path:
        return
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS dongzhu_precursor (
                cap TEXT PRIMARY KEY,
                ran_at TEXT NOT NULL,
                payload TEXT NOT NULL
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def store_dongzhu_precursor(db_path: str, cap: str, payload: Dict[str, Any]) -> None:
    if not db_path or not cap:
        return
    ensure_dongzhu_precursor_table(db_path)
    blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO dongzhu_precursor (cap, ran_at, payload) VALUES (?,?,?)",
            (str(cap)[:8], datetime_now_iso(), blob),
        )
        conn.commit()
    finally:
        conn.close()
    _PRECURSOR_MEMO.pop(str(db_path), None)


def datetime_now_iso() -> str:
    from datetime import datetime

    return datetime.now().isoformat(timespec="seconds")


def load_dongzhu_precursor(db_path: str) -> Dict[str, Any]:
    if not db_path:
        return {}
    hit = _PRECURSOR_MEMO.get(str(db_path))
    if hit is not None:
        return hit
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        row = conn.execute(
            "SELECT cap, payload FROM dongzhu_precursor ORDER BY cap DESC LIMIT 1"
        ).fetchone()
    except sqlite3.Error:
        _PRECURSOR_MEMO[str(db_path)] = {}
        return {}
    finally:
        conn.close()
    if not row:
        _PRECURSOR_MEMO[str(db_path)] = {}
        return {}
    try:
        data = json.loads(row[1] or "{}")
    except (TypeError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data["cap"] = str(row[0] or data.get("cap") or "")
    _PRECURSOR_MEMO[str(db_path)] = data
    return data


def live_dongzhu_flags(db_path: str) -> Dict[str, bool]:
    d = load_dongzhu_precursor(db_path)
    def _flag(key: str, default: bool) -> bool:
        if key in d and d[key] is not None:
            return bool(d[key])
        return default

    return {
        "prefer_rising_not_lead": _flag("prefer_rising_not_lead", PREFER_NOT_LEAD),
        "skip_leaving_hot": _flag("skip_leaving_hot", SKIP_LEAVING_HOT),
        "skip_parking": _flag("skip_parking", SKIP_PARKING),
        "prefer_elec": _flag("prefer_elec", PREFER_ELEC),
        "prefer_taught": _flag("prefer_taught", PREFER_TAUGHT),
        # 短窗輪入偏壓預設開（只重排候選）；要關可在 precursor 表寫 prefer_rotate_in=0
        "prefer_rotate_in": _flag("prefer_rotate_in", PREFER_ROTATE_IN),
    }


def _quote_dates(conn: sqlite3.Connection, cap: str, n: int = 10) -> List[str]:
    cap = _ymd(cap)
    if not cap:
        return []
    rows = conn.execute(
        "SELECT DISTINCT REPLACE(CAST(date AS TEXT),'-','') AS d FROM daily_quotes "
        "WHERE REPLACE(CAST(date AS TEXT),'-','') <= ? ORDER BY d DESC LIMIT ?",
        (cap, int(n)),
    ).fetchall()
    return sorted(_ymd(r[0]) for r in rows if _ymd(r[0]))


def _chip_dates(conn: sqlite3.Connection, cap: str, n: int = FLOW_LOOKBACK) -> List[str]:
    """近 n 個「有法人」交易日。全日 0 不當資金日。沒籌碼欄就退回日 K 日。"""
    cap = _ymd(cap)
    if not cap:
        return []
    if not _has_chip_cols(conn):
        return _quote_dates(conn, cap, n)
    rows = conn.execute(
        """
        SELECT d FROM (
          SELECT REPLACE(CAST(date AS TEXT),'-','') AS d,
                 SUM(IFNULL(foreign_net,0)+IFNULL(trust_net,0)+IFNULL(dealer_net,0)) AS t
          FROM daily_quotes
          WHERE REPLACE(CAST(date AS TEXT),'-','') <= ?
            AND length(stock_id)=4
          GROUP BY 1
          HAVING t != 0
        ) ORDER BY d DESC LIMIT ?
        """,
        (cap, int(n)),
    ).fetchall()
    return sorted(_ymd(r[0]) for r in rows if _ymd(r[0]))


def record_dongzhu_flow(db_path: str, cap: str = "", lookback: int = 10) -> int:
    """把教過的次族群寫進膠帶：細項、三大法人張、佔當日買超／賣超％。來源＝日 K 的 T86，不抓分點。"""
    if not db_path:
        return 0
    cap = _ymd(cap) or _cap(db_path)
    if not cap:
        return 0
    ensure_dongzhu_flow_table(db_path)
    conn = sqlite3.connect(db_path, timeout=8.0)
    written = 0
    try:
        if not _has_chip_cols(conn):
            return 0
        dates = _chip_dates(conn, cap, lookback)
        if not dates:
            return 0
        members = {g["key"]: [sid for sid, _n in group_members(db_path, g)] for g in _flow_groups()}
        qmarks_by_key = {}
        for key, sids in members.items():
            if sids:
                qmarks_by_key[key] = ",".join("?" * len(sids))
        prev_share: Dict[str, float] = {}
        for day in dates:
            mkt = conn.execute(
                """
                SELECT
                  IFNULL(SUM(CASE WHEN t>0 THEN t ELSE 0 END),0),
                  IFNULL(SUM(CASE WHEN t<0 THEN -t ELSE 0 END),0)
                FROM (
                  SELECT IFNULL(foreign_net,0)+IFNULL(trust_net,0)+IFNULL(dealer_net,0) AS t
                  FROM daily_quotes
                  WHERE REPLACE(CAST(date AS TEXT),'-','')=? AND length(stock_id)=4
                )
                """,
                (day,),
            ).fetchone()
            market_in = int(mkt[0] or 0) if mkt else 0
            market_out = int(mkt[1] or 0) if mkt else 0
            for g in _flow_groups():
                sids = members.get(g["key"]) or []
                if not sids or g["key"] not in qmarks_by_key:
                    continue
                row = conn.execute(
                    f"""
                    SELECT COUNT(*),
                           IFNULL(SUM(t),0),
                           IFNULL(SUM(CASE WHEN t>0 THEN 1 ELSE 0 END),0)
                    FROM (
                      SELECT IFNULL(foreign_net,0)+IFNULL(trust_net,0)+IFNULL(dealer_net,0) AS t
                      FROM daily_quotes
                      WHERE REPLACE(CAST(date AS TEXT),'-','')=?
                        AND stock_id IN ({qmarks_by_key[g['key']]})
                    )
                    """,
                    [day, *sids],
                ).fetchone()
                n = int(row[0] or 0) if row else 0
                three = int(row[1] or 0) if row else 0
                pos_n = int(row[2] or 0) if row else 0
                if three > 0 and market_in > 0:
                    share = 100.0 * three / market_in
                elif three < 0 and market_out > 0:
                    share = -100.0 * abs(three) / market_out
                else:
                    share = 0.0
                chg = share - float(prev_share.get(g["key"]) or 0.0) if g["key"] in prev_share else 0.0
                prev_share[g["key"]] = share
                needles = tuple(g.get("needles") or ())
                fine = str(needles[-1] if needles else g["field"])
                conn.execute(
                    """
                    INSERT INTO dongzhu_flow_tape(
                        date, group_key, field, three_net, member_n, pos_member,
                        market_in, market_out, share_pct, share_chg, fine_tag
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(date, group_key) DO UPDATE SET
                        field=excluded.field,
                        three_net=excluded.three_net,
                        member_n=excluded.member_n,
                        pos_member=excluded.pos_member,
                        market_in=excluded.market_in,
                        market_out=excluded.market_out,
                        share_pct=excluded.share_pct,
                        share_chg=excluded.share_chg,
                        fine_tag=excluded.fine_tag
                    """,
                    (day, g["key"], g["field"], three, n, pos_n, market_in, market_out, share, chg, fine),
                )
                written += 1
        conn.commit()
    except sqlite3.Error:
        return 0
    finally:
        conn.close()
    return written


def _ignite_from_nets(nets: Sequence[int], shares: Optional[Sequence[float]] = None) -> Dict[str, Any]:
    """流入／流出看佔比升降。沒有佔比才退回連日買超張。單日暴衝張不算流入。"""
    vals = [int(n) for n in nets][-5:]
    pos = sum(1 for n in vals if n > 0)
    cum = sum(vals)
    last = vals[-1] if vals else 0
    mx = max((abs(n) for n in vals), default=0)
    lots_in = bool(vals) and pos >= 3 and cum > 0 and last > 0 and (pos >= 4 or mx * 10 <= abs(cum) * 8)
    sh = [float(x) for x in (shares or [])][-5:]
    rise = sum(1 for i in range(1, len(sh)) if sh[i] > sh[i - 1] + 1e-9)
    up = (sh[-1] - sh[0]) if len(sh) >= 2 else 0.0
    share_in = len(sh) >= 3 and rise >= 2 and up > 0 and sh[-1] > 0
    share_out = len(sh) >= 2 and up < -1e-9
    if sh:
        flowing_in = bool(share_in and not share_out)
    else:
        flowing_in = bool(lots_in)
    return {
        "nets": vals,
        "pos_days": pos,
        "cum5": cum,
        "last": last,
        "shares": sh,
        "share_last": sh[-1] if sh else 0.0,
        "share_up": up,
        "share_rise_days": rise,
        "flowing_in": flowing_in,
        "slow_in": flowing_in,
    }


def _fine_members(conn: sqlite3.Connection) -> Dict[str, List[str]]:
    hit = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_fine_industry'"
    ).fetchone()
    if not hit:
        return {}
    from industry_fine import is_catchall_finest

    out: Dict[str, List[str]] = {}
    for sid, chain in conn.execute("SELECT stock_id, chain FROM stock_fine_industry"):
        sid = str(sid or "").strip()
        parts = _split_chain_text(str(chain or ""))
        if not sid or not parts or is_catchall_finest(parts[-1]):
            continue
        out.setdefault("-".join(parts), []).append(sid)
    return out


def _turnover_leaders(
    db_path: str, sids: Sequence[str], cap: str, n: int = 2
) -> List[Tuple[str, str]]:
    if not db_path or not sids:
        return []
    cap = _ymd(cap)
    uniq = [str(s) for s in sids if str(s)]
    if not uniq:
        return []
    k = 1 if len(uniq) <= 3 else min(int(n), 2)
    q = ",".join("?" * len(uniq))
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        rows = conn.execute(
            f"""
            SELECT stock_id, SUM(IFNULL(close,0)*IFNULL(volume,0)) tv
            FROM daily_quotes
            WHERE stock_id IN ({q})
              AND REPLACE(CAST(date AS TEXT),'-','')<=?
            GROUP BY stock_id
            ORDER BY tv DESC
            LIMIT ?
            """,
            [*uniq, cap, k],
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()
    return [(str(r[0]), _stock_name(db_path, str(r[0]), "")) for r in rows]


def _group_from_chain(
    db_path: str,
    chain: str,
    sids: Sequence[str],
    cap: str,
) -> Dict[str, Any]:
    del db_path, cap
    parts = _split_chain_text(chain)
    taught = _taught_for_chain(parts)
    if taught:
        g = dict(taught)
        g["chain"] = chain
        return g
    field = "／".join(parts[1:]) if len(parts) > 1 else (parts[0] if parts else chain)
    return {
        "key": f"fine:{chain}",
        "field": field,
        "chain": chain,
        "layers": tuple(parts),
        "needles": (),
        "leaders": (),
        "laggards": (),
        "members": [(str(s), "") for s in sids],
    }


def _fill_leaders(db_path: str, group: Optional[Dict[str, Any]], cap: str) -> Dict[str, Any]:
    g = dict(group or {})
    if g.get("leaders"):
        return g
    sids = [str(s) for s, _n in list(g.get("members") or ()) if s]
    g["leaders"] = tuple(_turnover_leaders(db_path, sids, cap))
    return g


def _chain_pre_ok(
    db_path: str, group: Optional[Dict[str, Any]], cap: str
) -> Tuple[bool, float]:
    """100日首漲停前：次級距20高中位 −8.6%。簡化＝至少一檔次級 vs20≤−8% 且仍低於60高。"""
    if not group or not db_path:
        return False, 0.0
    g = _fill_leaders(db_path, group, cap)
    leads = {str(x[0]) for x in (g.get("leaders") or ()) if x}
    pool = list(g.get("laggards") or ())
    if not pool:
        pool = [(s, n) for s, n in list(g.get("members") or ()) if str(s) not in leads]
    best: Optional[float] = None
    seen = set()
    n = 0
    for sid, _name in pool:
        sid = str(sid or "")
        if not sid or sid in seen or sid in leads:
            continue
        seen.add(sid)
        st = _stats(_bars_tail(db_path, sid, cap, 80))
        n += 1
        if not st or st.get("vs20") is None:
            if n >= 8:
                break
            continue
        vs20 = float(st["vs20"])
        vs60 = float(st.get("vs60") or 0)
        if vs60 < 0 and (best is None or vs20 < best):
            best = vs20
        if n >= 8:
            break
    if best is None:
        return False, 0.0
    return best <= PRE_VS20, best


def _chain_laggards(
    db_path: str,
    group: Optional[Dict[str, Any]],
    cap: str,
    *,
    n: int = LAG_CAPTURE_N,
    group_last: int = 0,
) -> List[Dict[str, Any]]:
    """細項內非龍頭、近季有賺、vs20≤−8% 且仍低於60高，距20高最深的 n 檔。
    虧損／沒季報不能做價／EPS 比價，不上捕捉。不鎖矽格／欣銓。不是買訊。
    """
    if not group or not db_path or n <= 0:
        return []
    g = _fill_leaders(db_path, group, cap)
    leads = {str(x[0]) for x in (g.get("leaders") or ()) if x}
    scored: List[Tuple[float, Dict[str, Any]]] = []
    seen = set()
    layers = list(g.get("layers") or [])
    try:
        from industry_brief import has_positive_eps as _eps_ok
    except Exception:

        def _eps_ok(_path, _sid):
            return False
    for sid, name in group_members(db_path, g):
        sid = str(sid or "")
        if not sid or sid in seen or sid in leads:
            continue
        seen.add(sid)
        if not _eps_ok(db_path, sid):
            continue
        item = _decorate(db_path, sid, name, cap, None, group_last=group_last)
        if item.get("close") is None or item.get("vs20") is None:
            continue
        vs20 = float(item["vs20"])
        vs60 = float(item.get("vs60") or 0)
        if vs20 > PRE_VS20 or vs60 >= 0:
            continue
        item["role"] = _stock_role(g, sid)
        item["layers"] = _chain_parts(db_path, sid) or layers
        scored.append((vs20, item))
    scored.sort(key=lambda x: x[0])
    return [item for _v, item in scored[:n]]


def _bars_tail(
    db_path: str, sid: str, cap: str, n: int = 80
) -> List[Tuple[str, float, float, float, float]]:
    if not db_path or not sid:
        return []
    cap = _ymd(cap)
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        rows = conn.execute(
            "SELECT date, high, low, close, volume FROM daily_quotes "
            "WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','')<=? "
            "ORDER BY REPLACE(CAST(date AS TEXT),'-','') DESC LIMIT ?",
            (sid, cap, int(n)),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    out: List[Tuple[str, float, float, float, float]] = []
    for d, h, l, c, v in reversed(rows):
        try:
            out.append((_ymd(d), float(h), float(l), float(c), float(v or 0)))
        except (TypeError, ValueError):
            continue
    return out


def _chain_is_named(spoken: str, parts: Sequence[str], named_keys: set) -> bool:
    taught = _taught_for_chain(parts)
    if taught and taught["key"] in named_keys:
        return True
    blob = spoken or ""
    last = str(parts[-1]) if parts else ""
    if last and len(last) >= 2 and last in blob:
        return True
    if taught and any(n and n in blob for n in (taught.get("names") or ())):
        return True
    return False


def fine_share_table(
    db_path: str, cap: str = "", lookback: int = FLOW_LOOKBACK
) -> Dict[str, Dict[str, Any]]:
    """全部 CMoney 三層鏈、近 lookback 個有法人日的佔比。沒細項表就空。"""
    if not db_path:
        return {}
    cap = _ymd(cap) or _chip_cap(db_path) or _cap(db_path)
    if not cap:
        return {}
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        if not _has_chip_cols(conn):
            return {}
        dates = _chip_dates(conn, cap, lookback)
        members = _fine_members(conn)
        if not dates or not members:
            return {}
        sid_chain = {sid: chain for chain, sids in members.items() for sid in sids}
        q = ",".join("?" * len(dates))
        rows = conn.execute(
            f"""
            SELECT REPLACE(CAST(date AS TEXT),'-',''), stock_id,
                   IFNULL(foreign_net,0)+IFNULL(trust_net,0)+IFNULL(dealer_net,0)
            FROM daily_quotes
            WHERE REPLACE(CAST(date AS TEXT),'-','') IN ({q})
              AND length(stock_id)=4
            """,
            dates,
        ).fetchall()
    except sqlite3.Error:
        return {}
    finally:
        conn.close()
    mkt_in: Dict[str, int] = defaultdict(int)
    chain_net: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    chain_pos: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for day_raw, sid, three in rows:
        day = _ymd(day_raw)
        sid = str(sid or "").strip()
        try:
            three = int(three or 0)
        except (TypeError, ValueError):
            three = 0
        if three > 0:
            mkt_in[day] += three
        chain = sid_chain.get(sid)
        if not chain:
            continue
        chain_net[chain][day] += three
        if three > 0:
            chain_pos[chain][day] += 1
    out: Dict[str, Dict[str, Any]] = {}
    for chain, sids in members.items():
        parts = _split_chain_text(chain)
        taught = _taught_for_chain(parts)
        if len(sids) < MIN_CHAIN_N and not taught:
            continue
        nets = [int(chain_net[chain].get(d) or 0) for d in dates]
        shares: List[float] = []
        for d, three in zip(dates, nets):
            inn = int(mkt_in.get(d) or 0)
            if inn > 0 and three > 0:
                shares.append(100.0 * three / inn)
            else:
                shares.append(0.0)
        last_n = nets[-SHARE_DAYS:]
        last_s = shares[-SHARE_DAYS:]
        last_d = dates[-SHARE_DAYS:]
        ign = _ignite_from_nets(last_n, last_s)
        last_day = last_d[-1] if last_d else ""
        ign["dates"] = last_d
        ign["fine_tag"] = parts[-1] if parts else chain
        ign["pos_member"] = int(chain_pos[chain].get(last_day) or 0)
        ign["member_n"] = len(sids)
        ign["share_chg"] = (last_s[-1] - last_s[-2]) if len(last_s) >= 2 else 0.0
        ign["sids"] = list(sids)
        ign["layers"] = parts
        ign["chain"] = chain
        ign["_shares_all"] = shares
        _annotate_rotate_metrics(ign)
        out[chain] = ign
    lead_n: Dict[str, int] = defaultdict(int)
    daily: List[Tuple[str, str, float]] = []
    if dates:
        for i in range(len(dates)):
            best_ch = ""
            best_sh = 0.0
            for chain, ign in out.items():
                sh = float((ign.get("_shares_all") or [0.0] * len(dates))[i] or 0)
                if sh > best_sh:
                    best_sh = sh
                    best_ch = chain
            if best_ch and best_sh > 0:
                lead_n[best_ch] += 1
                daily.append((dates[i], best_ch, best_sh))
    today_ch = daily[-1][1] if daily else ""
    yest_ch = daily[-2][1] if len(daily) >= 2 else ""
    for ign in out.values():
        series = list(ign.pop("_shares_all", []) or [])
        chain = str(ign.get("chain") or "")
        ign["in_lead_n"] = int(lead_n.get(chain, 0))
        ign["share_pos_n"] = sum(1 for x in series if float(x or 0) > 0)
        ign["lookback_n"] = len(dates)
        ign["is_lead_today"] = bool(chain and chain == today_ch)
        ign["was_lead_yest"] = bool(chain and chain == yest_ch)
        chg = float(ign.get("share_chg") or 0)
        ign["leaving"] = bool(
            ign["was_lead_yest"] and (not ign["is_lead_today"] or chg < -1e-9)
        )
    return out


def group_ignite(db_path: str, group_key: str, cap: str) -> Dict[str, Any]:
    empty = {
        "nets": [],
        "pos_days": 0,
        "cum5": 0,
        "last": 0,
        "slow_in": False,
        "dates": [],
        "shares": [],
        "share_last": 0.0,
        "share_up": 0.0,
        "share_rise_days": 0,
        "flowing_in": False,
        "fine_tag": "",
        "pos_member": 0,
        "member_n": 0,
        "share_chg": 0.0,
    }
    if not db_path or not group_key:
        return empty
    ensure_dongzhu_flow_table(db_path)
    cap = _ymd(cap)
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        rows = conn.execute(
            "SELECT date, three_net, IFNULL(share_pct,0), IFNULL(fine_tag,''), "
            "IFNULL(pos_member,0), IFNULL(member_n,0), IFNULL(share_chg,0) "
            "FROM dongzhu_flow_tape WHERE group_key=? AND date<=? ORDER BY date",
            (group_key, cap),
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()
    last = rows[-5:] if rows else []
    ign = _ignite_from_nets(
        [int(r[1] or 0) for r in last],
        [float(r[2] or 0) for r in last],
    )
    ign["dates"] = [_ymd(r[0]) for r in last]
    if last:
        ign["fine_tag"] = str(last[-1][3] or "")
        ign["pos_member"] = int(last[-1][4] or 0)
        ign["member_n"] = int(last[-1][5] or 0)
        ign["share_chg"] = float(last[-1][6] or 0)
    else:
        ign["fine_tag"] = ""
        ign["pos_member"] = 0
        ign["member_n"] = 0
        ign["share_chg"] = 0.0
    return ign


def _member_nets(db_path: str, sid: str, cap: str, n: int = 5) -> List[int]:
    if not db_path or not sid:
        return []
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        if not _has_chip_cols(conn):
            return []
        rows = conn.execute(
            "SELECT IFNULL(foreign_net,0)+IFNULL(trust_net,0)+IFNULL(dealer_net,0) "
            "FROM daily_quotes WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','')<=? "
            "ORDER BY REPLACE(CAST(date AS TEXT),'-','') DESC LIMIT ?",
            (sid, _ymd(cap), int(n)),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    vals = [int(r[0] or 0) for r in rows]
    vals.reverse()
    return vals


def member_cum5(db_path: str, sid: str, cap: str) -> int:
    return int(sum(_member_nets(db_path, sid, cap, 5)))


def member_last_net(db_path: str, sid: str, cap: str) -> int:
    nets = _member_nets(db_path, sid, cap, 1)
    return int(nets[-1]) if nets else 0


def _fine_chain(db_path: str, sid: str) -> str:
    parts = _chain_parts(db_path, sid)
    return parts[-1] if parts else ""


def _chain_parts(db_path: str, sid: str) -> List[str]:
    if not db_path or not sid:
        return []
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        hit = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_fine_industry'"
        ).fetchone()
        if not hit:
            return []
        row = conn.execute(
            "SELECT chain FROM stock_fine_industry WHERE stock_id=? LIMIT 1", (sid,)
        ).fetchone()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    chain = str(row[0] or "").strip() if row else ""
    if not chain:
        return []
    try:
        from industry_fine import is_catchall_finest
    except Exception:

        def is_catchall_finest(name: str) -> bool:  # type: ignore
            return str(name or "").strip() in ("其他", "其他業") or str(name or "").startswith("其他")

    return [
        p.strip()
        for p in chain.replace("／", "-").split("-")
        if p.strip() and not is_catchall_finest(p.strip())
    ]


def _group_layers(db_path: str, group: Optional[Dict[str, Any]]) -> List[str]:
    if not group:
        return []
    declared = [str(x) for x in (group.get("layers") or ()) if str(x)]
    sid = ""
    leads = list(group.get("leaders") or ())
    if leads:
        sid = str(leads[0][0] or "")
    parts = _chain_parts(db_path, sid) if sid else []
    return parts or declared


def _layer_path_line(layers: Sequence[str]) -> str:
    """層級路徑一行：主→次→鏈（話筒不准寫「細項」）。"""
    short = ("主", "次", "鏈")
    n = min(3, len([str(x) for x in layers if str(x)]))
    if n < 2:
        return ""
    return "層級 " + "→".join(short[:n])


def _layer_active_depth(layers: Sequence[str]) -> Optional[int]:
    """輪動進的那一層＝鏈上最深（有幾層就停在最深）。"""
    parts = [str(x) for x in layers if str(x)][:3]
    if not parts:
        return None
    return len(parts) - 1


def _layer_lines(
    layers: Sequence[str], *, active_depth: Optional[int] = None
) -> List[str]:
    """三層標籤固定：主產業／次產業／產業鏈（＝CMoney 細項那層）。
    active_depth 有值時在該層加「·輪動」，一眼看出進哪一層。"""
    labs = ("主產業", "次產業", "產業鏈")
    bits = []
    for i, part in enumerate(list(layers)[:3]):
        lab = labs[i] if i < len(labs) else "層"
        line = f"{lab} {part}"
        if active_depth is not None and i == int(active_depth):
            line = f"{line} ·輪動"
        bits.append(line)
    return bits


def _layer_line(layers: Sequence[str]) -> str:
    return " → ".join(_layer_lines(layers))


def _layer_short(layers: Sequence[str]) -> str:
    return "／".join(str(x) for x in layers if x)


def _rotation_layer_lines(
    layers: Sequence[str],
    ign: Optional[Dict[str, Any]] = None,
    hot: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """寫清輪動進哪一層。先層級路徑，再點名進哪層；佔比數字留給 _share_path_lines。"""
    labs = ("主產業", "次產業", "產業鏈")
    parts = [str(x) for x in layers if str(x)][:3]
    if not parts:
        return []
    depth = len(parts) - 1
    lab = labs[depth] if depth < len(labs) else "層"
    fine = parts[-1]
    lines: List[str] = []
    path = _layer_path_line(parts)
    if path:
        lines.append(path)
    lines.append(f"輪動進{lab} {fine}")
    ign = ign or {}
    up = float(ign.get("share_up") or 0)
    hot = hot or {}
    hot_f = str(hot.get("field") or "").strip()
    hot_up = float(hot.get("share_up") or 0)
    if hot_f and hot_f != fine and hot_up < -1e-9 and up > 1e-9:
        # 不點名停車格／傳產族名，避免話筒以為那是此刻推薦。
        lines.append("佔比最高退→這鏈升")
    return lines


def _leader_ref_lines(data: Dict[str, Any]) -> List[str]:
    """龍頭只對照，不是推薦買訊；切入仍只認 leave_zero。"""
    lead = data.get("leader") if isinstance(data.get("leader"), dict) else None
    if (not lead or not lead.get("sid")) and isinstance(data.get("group"), dict):
        leads = list((data.get("group") or {}).get("leaders") or ())
        if leads:
            sid0, name0 = str(leads[0][0] or ""), str(leads[0][1] or "")
            if sid0:
                lead = {"sid": sid0, "name": name0}
    if not lead or not lead.get("sid"):
        return []
    sid = str(lead.get("sid") or "")
    name = str(lead.get("name") or sid)
    lines = [f"{sid} {name}", "龍頭・只對照", "不是捕捉名單"]
    if lead.get("vs20") is not None:
        try:
            vs = float(lead["vs20"])
            lines.append(f"距20高 {_pct(vs)}")
            if lead.get("broke") or vs >= 0:
                lines.append("已先過前高")
            else:
                lines.append("還沒過前高")
        except (TypeError, ValueError):
            pass
    buy_sids = {
        str(x.get("sid") or "")
        for x in list(data.get("buys") or [])
        if x.get("sid")
    }
    if sid in buy_sids:
        lines.append("這檔剛好黃金買點")
    return lines


def _dongzhu_role_bridge_lines(
    data: Dict[str, Any], *, has_leader: bool
) -> List[str]:
    """龍頭 vs 次級永遠寫清：對照≠捕捉；parity 有買點才補句。"""
    lines: List[str] = []
    if has_leader:
        lines.append("龍頭・上方對照・非買訊")
    else:
        lines.append("龍頭・這鏈暫無對照")
    lines.append("次級・下方落後捕捉")
    parity = str(data.get("parity") or "").strip()
    if parity:
        lines.extend(_break_sentences(parity))
    return lines


def _dongzhu_query_stamp_line(cap: str = "", *, now=None) -> str:
    """有股價／距高％時寫查詢戳（Asia/Taipei）；失敗就空。

    依**按下當下**日＋牆鐘；不准只寫死「13:30收盤」又丟日期。
    cap 僅保留相容參數（舊呼叫），戳日不再用資料日冒充查詢日。
    """
    del cap  # 查詢戳＝按下時鐘，不是官方收日
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from decision_card_signals import format_ymd_slash_weekday
        from trading_calendar import speak_when_for_press, tw_cash_session_open

        press = now
        if press is None:
            press = datetime.now(ZoneInfo("Asia/Taipei"))
        date_s = format_ymd_slash_weekday(press.strftime("%Y%m%d"))
        when = speak_when_for_press(press)
        hm = press.strftime("%H:%M")
        if tw_cash_session_open(press):
            clock = f"盤中 {hm}"
        elif when == "pre":
            clock = f"開盤前 {hm}"
        elif when == "weekend":
            clock = f"休市 {hm}"
        else:
            clock = f"{hm}（已收盤）"
        if date_s and clock:
            return f"查詢 {date_s} {clock}"
        return f"查詢 {clock}" if clock else ""
    except Exception:
        return ""


def _dongzhu_post_cash_pre_fuse_note(data_ymd: str = "", *, now=None) -> str:
    """13:30～16:30 且資料日仍昨：明白告知盤後未齊（可預期，不是假今日）。"""
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from trading_calendar import format_trading_date_zh, tw_post_cash_pre_fuse

        press = now
        if press is None:
            press = datetime.now(ZoneInfo("Asia/Taipei"))
        day = str(data_ymd or "").replace("-", "")[:8]
        today = press.strftime("%Y%m%d")
        if not (tw_post_cash_pre_fuse(press) and day and day < today):
            return ""
        return (
            f"今日盤後資料未齊，先機依 {format_trading_date_zh(day)} 完整日"
            f"（約 16:30 盤後匯入後換今日）"
        )
    except Exception:
        return ""


def _stock_role(group: Optional[Dict[str, Any]], sid: str) -> str:
    sid = str(sid or "")
    if not group or not sid:
        return ""
    leads = [str(x[0]) for x in (group.get("leaders") or ()) if x]
    if sid in leads:
        return "龍頭"
    return "次級"


def _taught_theme_bridge_lines(
    db_path: str,
    group: Optional[Dict[str, Any]],
    *,
    field: str = "",
    layers: Optional[Sequence[str]] = None,
) -> List[str]:
    """官方鏈名 vs 眼睛主題：白話對照，不改佔比母體、不發明一族。

    優先用市場共識多標籤字典（太空AI／機器人／矽光子…）；
    沒撞到再退回教過★。例：官方叫電機；跟機器人有關：2049 上銀、…
    """
    if not group:
        return []
    members = group_members(db_path, group) if db_path else list(group.get("members") or ())
    by_sid = {str(s): str(n or "") for s, n in members if str(s)}
    if not by_sid and db_path:
        for sid, _nm in list(group.get("leaders") or ()) + list(group.get("members") or ()):
            s = str(sid or "").strip()
            if s and s not in by_sid:
                by_sid[s] = _stock_name(db_path, s, str(_nm or ""))
    if not by_sid:
        return []
    chain_lab = str(field or "").strip()
    if not chain_lab:
        parts = [str(x) for x in (layers or _group_layers(db_path, group) or []) if str(x)]
        chain_lab = parts[-1] if parts else str(group.get("field") or "")
    if not chain_lab:
        return []
    sid_names = [(s, by_sid.get(s) or "") for s in by_sid]
    prefer = (
        "機器人",
        "太空AI／低軌",
        "矽光子／光通訊",
        "AI伺服器",
        "先進封裝／記憶體",
        "無人機／軍工",
        "重電／綠能",
        "資安／AI軟體",
    )
    lines: List[str] = []
    try:
        from theme_consensus import bridge_hits_for_sids

        hits = bridge_hits_for_sids(
            sid_names, prefer_faces=prefer, max_faces=2, max_names=3, db_path=db_path
        )
        if hits:
            lines.append(f"官方叫{chain_lab}")
            lines.extend(hits)
            # 機器人面仍補工業電腦連動句（對齊舊教過★行為）
            if any("機器人" in x for x in hits):
                try:
                    from industry_fine import TAUGHT_LINK_GROUPS

                    link = [str(x) for x in (TAUGHT_LINK_GROUPS.get("機器人") or ()) if str(x)]
                    link_hits = [s for s in link if s in by_sid]
                    if link_hits:
                        nm = by_sid.get(link_hits[0]) or _stock_name(
                            db_path, link_hits[0], link_hits[0]
                        )
                        lines.append(
                            f"另有工業電腦連動（不比價）：{link_hits[0]} {nm}"
                        )
                except Exception:
                    pass
            return lines
    except Exception:
        pass
    # 退回教過★（舊路徑）
    try:
        from industry_fine import TAUGHT_GROUPS, TAUGHT_LINK_GROUPS
    except Exception:
        return []
    theme_order = (
        "機器人",
        "低軌衛星",
        "光通訊",
        "散熱",
        "PCB",
        "ASIC",
    )
    themes = list(theme_order) + [
        t for t in TAUGHT_GROUPS.keys() if t not in theme_order
    ]
    shown = 0
    for theme in themes:
        if shown >= 2:
            break
        taught = [str(x) for x in (TAUGHT_GROUPS.get(theme) or ()) if str(x)]
        hits2 = [(s, by_sid[s] or _stock_name(db_path, s, s)) for s in taught if s in by_sid]
        if not hits2:
            continue
        if not lines:
            lines.append(f"官方叫{chain_lab}")
        bits = [f"{s} {n}".strip() if n else s for s, n in hits2[:3]]
        more = f"等{len(hits2)}檔" if len(hits2) > 3 else ""
        lines.append(f"跟{theme}有關：{'、'.join(bits)}{more}")
        shown += 1
    if shown and "機器人" in "".join(lines):
        link = [str(x) for x in (TAUGHT_LINK_GROUPS.get("機器人") or ()) if str(x)]
        link_hits = [s for s in link if s in by_sid]
        if link_hits:
            nm = by_sid.get(link_hits[0]) or _stock_name(db_path, link_hits[0], link_hits[0])
            lines.append(f"另有工業電腦連動（不比價）：{link_hits[0]} {nm}")
    return lines


def _sibling_txt(
    group: Optional[Dict[str, Any]],
    all_igns: Sequence[Dict[str, Any]],
    db_path: str = "",
) -> str:
    if not group or not all_igns:
        return ""
    layers = _group_layers(db_path, group)
    if not layers:
        return ""
    main = layers[0]
    by_key = {str(g["key"]): g for g in _GROUPS}
    scored: List[Tuple[float, str]] = []
    for ign in all_igns:
        gl = [str(x) for x in (ign.get("_layers") or []) if str(x)]
        if not gl:
            g = by_key.get(str(ign.get("_key") or ""))
            if not g:
                continue
            gl = _group_layers(db_path, g)
        if not gl or gl[0] != main:
            continue
        last = float(ign.get("share_last") or 0)
        up = float(ign.get("share_up") or 0)
        if last == 0 and abs(up) < 1e-9:
            continue
        sub = "／".join(gl[1:]) if len(gl) > 1 else gl[0]
        mark = "升" if up > 0 else ("退" if up < 0 else "平")
        scored.append((last, f"{sub} {_share_txt(last)}（{mark}）"))
    scored.sort(key=lambda x: -x[0])
    bits = [txt for _last, txt in scored[:8]]
    if len(bits) < 2:
        return ""
    return "同主產業 " + "｜".join(bits)


def _parity_txt(
    group: Optional[Dict[str, Any]],
    buys: Sequence[Dict[str, Any]],
    leader: Optional[Dict[str, Any]],
) -> str:
    if not group:
        return ""
    lead_sids = {str(x[0]) for x in (group.get("leaders") or ()) if x}
    buy_sids = {str(x.get("sid") or "") for x in buys}
    lead_bought = bool(lead_sids & buy_sids)
    sec_bought = any(str(x.get("role") or "") == "次級" for x in buys)
    broke = bool((leader or {}).get("broke"))
    if broke and sec_bought:
        return "龍頭已先過前高＝來不及買；比價下次級有黃金買點才切入。"
    if not lead_bought and sec_bought:
        return "龍頭這刻沒有黃金買點；比價下次級有買點才切入。"
    if lead_bought and sec_bought:
        return "龍頭有買點；次級只當比價，不是替代買訊。"
    if lead_bought:
        return "先看龍頭。次級還沒買點，不准發明比價切入。"
    return ""


def _lots_txt(val: int) -> str:
    n = int(val)
    body = f"{abs(n):,}"
    if n > 0:
        return f"＋{body}張"
    if n < 0:
        return f"−{body}張"
    return "0張"


def _share_txt(val: float) -> str:
    n = float(val)
    body = f"{abs(n):.1f}%"
    if n < 0:
        return "−" + body
    return body


def _pt_txt(val: float) -> str:
    n = float(val)
    body = f"{abs(n):.1f}pt"
    if n > 0:
        return "＋" + body
    if n < 0:
        return "−" + body
    return "0.0pt"


def _share_dir_mark(val: float) -> str:
    """佔比升降一字標：升／退／平。手機一眼讀，不准發明數字。"""
    n = float(val)
    if n > 1e-9:
        return "升"
    if n < -1e-9:
        return "退"
    return "平"


def _share_chg_line(prefix: str, val: float) -> str:
    """單日／近窗升降：前綴＋升退＋pt。例：單日升 ＋0.8pt。"""
    mark = _share_dir_mark(val)
    return f"{prefix}{mark} {_pt_txt(val)}"


def _lag_capture_count_line(n: int) -> str:
    """推薦檔數文案跟名單長度對齊；不准硬印兩到三卻只列 1 檔。"""
    n = int(n or 0)
    if n <= 0:
        return "這型此刻沒有可捕捉的次級"
    if n == 1:
        return "這型最落後次級 1 檔"
    if n == 2:
        return "這型最落後次級兩檔"
    if n == 3:
        return "這型最落後次級三檔"
    return f"這型最落後次級 {n} 檔"


def _share_path(ign: Dict[str, Any]) -> str:
    shares = list(ign.get("shares") or [])
    if len(shares) >= 2:
        body = _share_path_body(shares)
        return f"{body}（{_pt_txt(shares[-1] - shares[0])}）"
    if shares:
        return _share_txt(shares[-1])
    return ""


_PHONE_W = 18


def _pack_phone(bits: Sequence[str], sep: str = "→") -> List[str]:
    """一行最多約 18 字；數字不從中間切開。"""
    lines: List[str] = []
    buf = ""
    for bit in [str(x) for x in bits if str(x)]:
        piece = bit if not buf else f"{sep}{bit}"
        trial = bit if not buf else buf + piece
        if buf and len(trial) > _PHONE_W:
            lines.append(buf)
            buf = bit
        else:
            buf = trial
    if buf:
        lines.append(buf)
    return lines


def _share_path_body(shares: Sequence[float]) -> str:
    """近窗摘要：首→末；中間有更高／更低高峰就夾進路徑，不准抹掉。"""
    vals = [float(x) for x in list(shares or [])]
    if len(vals) < 2:
        return f"{vals[0]:.1f}%" if vals else ""
    first, last = vals[0], vals[-1]
    mid = vals[1:-1]
    if not mid:
        return f"{first:.1f}%→{last:.1f}%"
    peak = max(mid)
    trough = min(mid)
    # 只夾「比首末都顯眼」的轉折，避免每根都印成長牆。
    marks: List[float] = []
    if peak > max(first, last) + 1e-9:
        marks.append(peak)
    if trough < min(first, last) - 1e-9 and abs(trough - peak) > 1e-9:
        marks.append(trough)
    if not marks:
        return f"{first:.1f}%→{last:.1f}%"
    # 依出現順序夾入（先碰到的中間極值）
    ordered: List[float] = []
    for v in mid:
        if v in marks and v not in ordered:
            ordered.append(v)
        if len(ordered) >= 2:
            break
    bits = [f"{first:.1f}%"] + [f"{x:.1f}%" for x in ordered] + [f"{last:.1f}%"]
    return "→".join(bits)


def _share_path_lines(ign: Dict[str, Any]) -> List[str]:
    """近窗路徑＋單日升降分開標，不准把單日當近窗。升降一字標升／退。"""
    shares = list(ign.get("shares") or [])
    out: List[str] = []
    if len(shares) >= 2:
        body = _share_path_body(shares)
        win_delta = float(shares[-1] - shares[0])
        n = len(shares)
        one = f"近{n}日佔比 {body}"
        if len(one) <= _PHONE_W:
            out.append(one)
        else:
            out.append(f"近{n}日佔比")
            out.append(body)
        out.append(_share_chg_line("近窗", win_delta))
        out.append(f"佔當日 {_share_txt(shares[-1])}")
    elif shares:
        out.append(f"佔當日 {_share_txt(shares[-1])}")
    chg = float(ign.get("share_chg") or 0)
    if abs(chg) > 1e-9:
        out.append(_share_chg_line("單日", chg))
    return out


def _sibling_phone_lines(txt: str) -> List[str]:
    raw = str(txt or "").strip()
    if not raw:
        return []
    body = raw[len("同主產業 ") :] if raw.startswith("同主產業 ") else raw
    out: List[str] = []
    for item in _split_bar(body):
        if len(item) <= _PHONE_W:
            out.append(item)
            continue
        name, _, rest = item.rpartition(" ")
        if name and rest and len(name) <= _PHONE_W and len(rest) <= _PHONE_W:
            out.append(name)
            out.append(rest)
        else:
            out.extend(_pack_phone(item.split(" "), sep=" "))
    return out


def _flow_why_lines(ign: Dict[str, Any]) -> List[str]:
    nets = list(ign.get("nets") or [])
    shares = list(ign.get("shares") or [])
    if not nets and not shares:
        return ["法人佔比還沒這列", "資金進出不准猜。"]
    from industry_brief import share_flow_extra

    extra = share_flow_extra(
        flowing_in=bool(ign.get("flowing_in") or ign.get("slow_in")),
        share_last=float(ign.get("share_last") or 0),
        share_up=float(ign.get("share_up") or 0),
        last_net=int(ign.get("last") or 0),
    )
    lines: List[str] = []
    fine = str(ign.get("fine_tag") or "").strip()
    if fine:
        lines.append(fine)
    last_sh = float(ign.get("share_last") or 0)
    chg = float(ign.get("share_chg") or 0)
    up = float(ign.get("share_up") or 0)
    if shares:
        lines.append(f"佔當日 {_share_txt(last_sh)}")
        if abs(chg) > 1e-9:
            lines.append(_share_chg_line("單日", chg))
        if abs(up) > 1e-9 and abs(up - chg) > 1e-9:
            lines.append(_share_chg_line("近窗", up))
        lines.append(f"近{len(shares)}日佔比")
        lines.extend(_pack_phone([f"{x:.1f}%" for x in shares]))
    if nets:
        lines.append("張數只佐證，不排名")
        lines.append(f"近{len(nets)}日法人")
        lines.extend(_lots_txt(n) for n in nets)
        lines.append(f"累計 {_lots_txt(int(ign.get('cum5') or 0))}")
    pos_n = int(ign.get("pos_member") or 0)
    mem_n = int(ign.get("member_n") or 0)
    if mem_n:
        lines.append(f"買超 {pos_n}/{mem_n} 檔")
    lines.append(extra)
    return lines


def _flow_why(ign: Dict[str, Any]) -> str:
    out: List[str] = []
    for ln in _flow_why_lines(ign):
        s = str(ln).rstrip("。")
        out.append(s + "。")
    return "".join(out)


def _flow_rank(ign: Dict[str, Any]) -> Tuple[float, float, int]:
    """先機＝佔比升最多；同分取還比較小的佔比。不拿張數壓過。"""
    return (
        float(ign.get("share_up") or 0.0),
        -float(ign.get("share_last") or 0.0),
        int(ign.get("cum5") or 0),
    )


def _is_money_hot(ign: Dict[str, Any], all_igns: Sequence[Dict[str, Any]]) -> bool:
    """當下資金主戰場＝佔比最高的那族。用數字，不靠他有沒有點名。"""
    last = float(ign.get("share_last") or 0)
    if last <= 0:
        return False
    mx = max((float(x.get("share_last") or 0) for x in all_igns), default=0.0)
    return last + 1e-9 >= mx


def _share_falling(ign: Dict[str, Any]) -> bool:
    return float(ign.get("share_chg") or 0) < -1e-9


def _share_rotating_out(ign: Dict[str, Any]) -> bool:
    """人去樓空：昨天第一名今天在退，或佔比單日掉超過 1pt。小數點稀釋不當流出。"""
    if ign.get("leaving"):
        return True
    return float(ign.get("share_chg") or 0) <= -1.0


def _is_parking_chain(ign: Dict[str, Any]) -> bool:
    """金控／銀行常當法人停車格。回測略過後先機勝率 71.4%→80.0%，套 4.3%→1.3%。"""
    blob = " ".join(
        [
            str(ign.get("fine_tag") or ""),
            str(ign.get("_field") or ""),
            "-".join(str(x) for x in (ign.get("_layers") or ())),
            str(ign.get("chain") or ""),
        ]
    )
    return any(n in blob for n in PARKING_NEEDLES)


def _is_elec_pick(ign: Dict[str, Any]) -> bool:
    """電子細項這型近100 勝83.0% 套0 n=47，贏全部非金控 80%。傳產航運塑化建築當先機沒贏。"""
    chain = "-".join(str(x) for x in (ign.get("_layers") or ()) if str(x))
    if chain.startswith("電子"):
        return True
    blob = str(ign.get("fine_tag") or ign.get("_field") or ign.get("chain") or "")
    return blob.startswith("電子")


_TAUGHT_FINE = (
    "IP/ASIC",
    "散熱零組件",
    "記憶體製造",
    "記憶體IC設計",
    "記憶體銷售",
    "ABF",
    "被動元件",
    "封測",
    "PCB",
    "半導體元件",
    "LED照明及光元件",
    "光學鏡片",
    "LCD",
    "太陽能",
)


def _is_taught_elec(ign: Dict[str, Any]) -> bool:
    """教過電子次族群先機近100 勝82.6% n=69。不含航運／塑化／建築／電信。"""
    chain = "-".join(str(x) for x in (ign.get("_layers") or ()) if str(x))
    blob = f"{chain} {ign.get('fine_tag') or ''} {ign.get('_field') or ''}"
    return any(n in blob for n in _TAUGHT_FINE)


def _precursor_sign(
    ign: Dict[str, Any], *, has_rival: bool, prefer_not_lead: bool = PREFER_NOT_LEAD
) -> str:
    """pre＝佔比升還沒當第一；chase＝已是當天第一；leaving＝人去樓空。"""
    if ign.get("leaving"):
        return "leaving"
    if prefer_not_lead and ign.get("is_lead_today") and has_rival:
        return "chase"
    return "pre"


def _inflow_board(all_igns: Sequence[Dict[str, Any]], n: int = 8) -> str:
    """近窗每天流入第一名的天數。不是只有此刻那一族。"""
    rows: List[Tuple[int, str]] = []
    seen = set()
    for ign in all_igns:
        days = int(ign.get("in_lead_n") or 0)
        if days <= 0:
            continue
        name = str(ign.get("_field") or ign.get("fine_tag") or ign.get("chain") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        rows.append((days, name))
    rows.sort(key=lambda x: -x[0])
    bits = [f"{name} {days}天" for days, name in rows[:n]]
    return "｜".join(bits)


def _annotate_rotate_metrics(ign: Dict[str, Any]) -> Dict[str, Any]:
    """從既有 shares／share_chg 導出近1／3日輪入標（已發生形狀，不預測明日）。"""
    sh = [float(x) for x in (ign.get("shares") or [])]
    chg1 = float(ign.get("share_chg") or 0.0)
    if len(sh) >= 2 and abs(chg1) < 1e-12:
        chg1 = float(sh[-1] - sh[-2])
    chg3 = (float(sh[-1]) - float(sh[-3])) if len(sh) >= 3 else 0.0
    up5 = float(ign.get("share_up") or 0.0)
    if len(sh) >= 2 and abs(up5) < 1e-12:
        up5 = float(sh[-1] - sh[0])
    rise = int(ign.get("share_rise_days") or 0)
    if not rise and len(sh) >= 2:
        rise = sum(1 for i in range(1, len(sh)) if sh[i] > sh[i - 1] + 1e-9)
    last = float(ign.get("share_last") or (sh[-1] if sh else 0.0) or 0.0)
    # 續升＝近5日淨升且多日在升；近3日回升＝Δ1／Δ3同向（近窗淨值可仍為負＝剛轉進來）。
    continue_rise = bool(
        last > 0
        and up5 > 1e-9
        and (
            bool(ign.get("flowing_in"))
            or (chg1 > 1e-9 and chg3 > 1e-9 and rise >= 2)
        )
    )
    # rise≤1＝單日跳；rise≥2 且 Δ3＞0 才叫近3日回升（避免 0→0→0→0→暴衝被算成3日）。
    reclaim_3d = bool(
        last > 0
        and chg1 > 1e-9
        and chg3 > 1e-9
        and rise >= 2
        and not continue_rise
    )
    flash = bool(
        last > 0
        and chg1 > 1e-9
        and not continue_rise
        and not reclaim_3d
        and (rise <= 1 or abs(up5 - chg1) <= 0.15 + 1e-9)
    )
    rotate_in = bool(
        last > 0 and (chg1 > 1e-9 or chg3 > 1e-9) and not ign.get("leaving")
    )
    if continue_rise:
        horizon = "3日續升"
    elif reclaim_3d:
        horizon = "近3日回升"
    elif chg3 > 1e-9 and chg1 <= 1e-9:
        horizon = "3日升・今日平"
    elif flash or chg1 > 1e-9:
        horizon = "1日升"
    else:
        horizon = ""
    ign["share_chg_1d"] = chg1
    ign["share_chg_3d"] = chg3
    ign["flash_suspect"] = flash
    ign["continue_rise"] = continue_rise
    ign["reclaim_3d"] = reclaim_3d
    ign["rotate_in"] = rotate_in
    ign["rotate_horizon"] = horizon
    return ign


def _rotate_field_name(ign: Dict[str, Any]) -> str:
    return str(
        ign.get("_field") or ign.get("fine_tag") or ign.get("chain") or ""
    ).strip()


def _is_rotate_in_cand(ign: Dict[str, Any]) -> bool:
    """佔比短窗輪入候選（觀察用）。停車／離開另在 _consider 濾。"""
    if not isinstance(ign, dict):
        return False
    if ign.get("rotate_in") is None:
        _annotate_rotate_metrics(ign)
    return bool(ign.get("rotate_in")) and float(ign.get("share_last") or 0) > 0


def _recent_rotate_rows(
    all_igns: Sequence[Dict[str, Any]], n: int = ROTATE_BOARD_N
) -> List[Dict[str, Any]]:
    """最近輪入板：只列 CMoney 佔比升的鏈；不混證交所張數、不發明一族。"""
    rows: List[Dict[str, Any]] = []
    seen = set()
    for ign in all_igns:
        if not isinstance(ign, dict):
            continue
        _annotate_rotate_metrics(ign)
        if not _is_rotate_in_cand(ign):
            continue
        if _is_parking_chain(ign):
            continue
        name = _rotate_field_name(ign)
        chain = str(ign.get("chain") or name)
        # 以鏈去重，避免「製造」字撞掉 PCB-製造／IC-製造
        if not name or chain in seen:
            continue
        seen.add(chain)
        rows.append(
            {
                "field": name,
                "horizon": str(ign.get("rotate_horizon") or ""),
                "flash": bool(ign.get("flash_suspect")),
                "continue_rise": bool(ign.get("continue_rise")),
                "reclaim_3d": bool(ign.get("reclaim_3d")),
                "share_last": float(ign.get("share_last") or 0),
                "share_chg_1d": float(ign.get("share_chg_1d") or 0),
                "share_chg_3d": float(ign.get("share_chg_3d") or 0),
                "is_lead_today": bool(ign.get("is_lead_today")),
                "chain": str(ign.get("chain") or ""),
                "key": str(ign.get("_key") or ""),
            }
        )
    def _sk(r: Dict[str, Any]):
        return (
            0 if not r.get("is_lead_today") else 1,
            -float(r.get("share_chg_3d") or 0),
            -float(r.get("share_chg_1d") or 0),
            -float(r.get("share_last") or 0),
        )

    cont = sorted([r for r in rows if r.get("continue_rise")], key=_sk)
    reclaim = sorted([r for r in rows if r.get("reclaim_3d")], key=_sk)
    flash_rows = sorted([r for r in rows if r.get("flash")], key=_sk)
    other = sorted(
        [
            r
            for r in rows
            if not r.get("continue_rise")
            and not r.get("reclaim_3d")
            and not r.get("flash")
        ],
        key=_sk,
    )
    # 續升與近3日回升並陳，避免長續升鏈把剛轉入的鏈擠出看板／偏壓池。
    n = max(0, int(n))
    half = max(1, (n + 1) // 2)
    ordered: List[Dict[str, Any]] = []
    seen_out = set()

    def _take(pack: Sequence[Dict[str, Any]], lim: int) -> None:
        got = 0
        for r in pack:
            if len(ordered) >= n or got >= lim:
                break
            ch = str(r.get("chain") or r.get("field") or "")
            if ch in seen_out:
                continue
            seen_out.add(ch)
            ordered.append(r)
            got += 1

    _take(cont, half)
    _take(reclaim, half)
    _take(flash_rows, max(1, n - len(ordered)))
    _take(other, n - len(ordered))
    _take(cont, n - len(ordered))
    _take(reclaim, n - len(ordered))
    return ordered


def _recent_rotate_board(
    all_igns: Sequence[Dict[str, Any]], n: int = ROTATE_BOARD_N
) -> str:
    bits: List[str] = []
    for r in _recent_rotate_rows(all_igns, n=n):
        hz = str(r.get("horizon") or "")
        flash = "・一日行情嫌疑" if r.get("flash") else ""
        lead = "・已第一" if r.get("is_lead_today") else ""
        bits.append(
            f"{r['field']} {hz}{flash}{lead} "
            f"佔{_share_txt(float(r.get('share_last') or 0))} "
            f"Δ1{_pt_txt(float(r.get('share_chg_1d') or 0))} "
            f"Δ3{_pt_txt(float(r.get('share_chg_3d') or 0))}"
        )
    return "｜".join(bits)


def _rotate_in_keys(all_igns: Sequence[Dict[str, Any]], n: int = 8) -> set:
    """偏壓用：近窗輪入鏈的 key／field／chain（仍須過 _consider 閘）。"""
    out: set = set()
    for r in _recent_rotate_rows(all_igns, n=n):
        for k in (r.get("key"), r.get("field"), r.get("chain")):
            s = str(k or "").strip()
            if s:
                out.add(s)
    return out


def _cand_rotate_match(cand: Dict[str, Any], rotate_keys: set) -> bool:
    if not rotate_keys:
        return False
    ign = cand.get("ign") if isinstance(cand, dict) else None
    g = cand.get("group") if isinstance(cand, dict) else None
    bits = []
    if isinstance(ign, dict):
        bits.extend(
            [
                ign.get("_key"),
                ign.get("_field"),
                ign.get("fine_tag"),
                ign.get("chain"),
            ]
        )
    if isinstance(g, dict):
        bits.extend([g.get("key"), g.get("field")])
    return any(str(x or "").strip() in rotate_keys for x in bits)


def _hot_ref_lines(hot: Dict[str, Any], spoken_named: Sequence[str]) -> List[str]:
    if not hot.get("field"):
        named = "、".join(spoken_named)
        return [f"{named} 點名對過佔比。"] if named else []
    lines = [
        f"佔比最高的 {hot['field']} 佔當日買超 {_share_txt(float(hot.get('share_last') or 0))}"
        f"（近5日 {_pt_txt(float(hot.get('share_up') or 0))}）",
        "當下資金主戰場。",
    ]
    named = [n for n in spoken_named if n and n != hot.get("field")]
    if hot.get("field") in spoken_named or named:
        lines.append("點名 " + "、".join([hot["field"]] + named) + " 對過佔比。")
    return lines


def _hot_ref_line(hot: Dict[str, Any], spoken_named: Sequence[str]) -> str:
    out: List[str] = []
    for ln in _hot_ref_lines(hot, spoken_named):
        s = str(ln).rstrip("。")
        out.append(s + "。")
    return "".join(out)


def _five_lines(pick: Dict[str, Any], ign: Dict[str, Any], named_hot: Dict[str, Any]) -> List[str]:
    """官方柱＋佔比為主；飆大五件當參考骨架，不准數 5／9。"""
    lead = pick.get("leader") or {}
    lag = pick.get("laggard") or {}
    fine = str(ign.get("fine_tag") or pick.get("field") or "").strip()
    bits = ["波浪不數在個股，這族還在底部這層。"]
    if lead:
        bits.append(
            "形態／碎形：龍頭 "
            + str(lead.get("name") or lead.get("sid") or "")
            + (" 還沒先過前高。" if not lead.get("broke") else " 已先過前高。")
        )
    else:
        bits.append("形態／碎形：次族群第一名還沒先過前高，才從底部找落後。")
    if lag and lag.get("vs20") is not None:
        try:
            vs = float(lag["vs20"])
            vol = lag.get("volr")
            vol_s = f"、量比 {float(vol):.2f}" if vol is not None else ""
            near = "贴近20高" if vs >= -5.0 else f"距20高 {_pct(vs)}"
            bits.append(f"量價：捕捉次級{near}{vol_s}。")
        except (TypeError, ValueError):
            bits.append("量價：從底部找最落後次級，不是單檔買訊。")
    path = _share_path(ign)
    if path:
        bits.append(f"主判是佔比：{fine}佔法人買超 {path}。")
    hot = named_hot or {}
    if hot.get("field"):
        bits.append(
            f"佔比最高 {hot['field']} {_share_txt(float(hot.get('share_last') or 0))} 當下資金主戰場，只參考點名。"
        )
    bits.append("關鍵K只用官方收。")
    return bits


def _five_line(pick: Dict[str, Any], ign: Dict[str, Any], named_hot: Dict[str, Any]) -> str:
    return "對五件（參考）：" + "".join(_five_lines(pick, ign, named_hot))


def _sid_leave_zero_official(db_path: str, sid: str, quote_cap: str) -> bool:
    """單檔官方收：是否黃金買點（leave_zero），與查股決策卡／海選公式同源。"""
    if not db_path or not sid:
        return False
    try:
        import pandas as pd
        from decision_card_signals import leave_zero_from_quote_df
    except Exception:
        return False
    bars = _bars_tail(db_path, sid, quote_cap, 120)
    if len(bars) < 3:
        return False
    df = pd.DataFrame(bars, columns=["date", "high", "low", "close", "volume"])
    return bool(leave_zero_from_quote_df(df))


def _bucket_by_id(db_path: str, bucket: str) -> Dict[str, Dict[str, Any]]:
    if not db_path:
        return {}
    try:
        from screen_sessions import load_bucket_rows
        from universe import is_screen_equity
    except Exception:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    try:
        rows = load_bucket_rows(db_path, bucket) or []
    except Exception:
        return {}
    for raw in rows:
        sid = str(raw.get("stock_id") or raw.get("code") or "").strip()
        name = str(raw.get("stock_name") or raw.get("name") or "")
        if not sid:
            continue
        try:
            if not is_screen_equity(sid, name):
                continue
        except Exception:
            pass
        out[sid] = dict(raw)
    return out


def _score_member(
    st: Optional[Dict[str, Any]], row: Optional[Dict[str, Any]], role: str = ""
) -> Tuple:
    """越高越值得：先這檔佔族流入，再次級落後檔，再蠢蠢欲動的量價，只在黃金買點列上排。"""
    del row
    st = st or {}
    try:
        volr = float(st.get("volr") or 0.0)
    except (TypeError, ValueError):
        volr = 0.0
    try:
        vs20 = float(st["vs20"]) if st.get("vs20") is not None else -999.0
    except (TypeError, ValueError):
        vs20 = -999.0
    stir = 1.0 if _stirring(st) else 0.0
    try:
        gshare = float(st.get("group_share") or 0.0)
    except (TypeError, ValueError):
        gshare = 0.0
    try:
        cum = int(st.get("cum5") or 0)
    except (TypeError, ValueError):
        cum = 0
    lag = 1.0 if str(role or st.get("role") or "") == "次級" else 0.0
    return (1.0 if gshare > 0 or cum > 0 else 0.0, gshare, float(cum), stir, lag, volr, vs20)


def _decorate(
    db_path: str,
    sid: str,
    name: str,
    cap: str,
    row: Optional[Dict[str, Any]],
    *,
    group_last: int = 0,
) -> Dict[str, Any]:
    st = _stats(_bars(db_path, sid, cap)) or {}
    shown = name or str((row or {}).get("stock_name") or "")
    if not shown or shown == sid:
        shown = _stock_name(db_path, sid, shown)
    last_net = member_last_net(db_path, sid, cap)
    item = {
        "sid": sid,
        "name": shown or sid,
        "close": st.get("close"),
        "vs20": st.get("vs20"),
        "vs60": st.get("vs60"),
        "volr": st.get("volr"),
        "date": st.get("date") or cap,
        "vol_fake": str(st.get("vol_fake") or "none"),
        "stirring": bool(st) and _stirring(st),
        "broke": bool(st.get("broke")),
        "chase_warning": bool((row or {}).get("chase_warning")),
        "cum5": member_cum5(db_path, sid, cap),
        "last_net": last_net,
        "group_share": (100.0 * last_net / group_last) if group_last > 0 else 0.0,
        "fine": _fine_chain(db_path, sid),
        "face": "",
    }
    try:
        from industry_fine import membership_face

        item["face"] = membership_face(sid, chain=str(item.get("fine") or ""))
    except Exception:
        item["face"] = str(item.get("fine") or "")
    if row:
        item["pick_close"] = row.get("pick_close") or row.get("close")
        item["entry_price"] = row.get("entry_price")
    return item


def dongzhu_picks(db_path: str, *, spoken: Optional[str] = None, record_flow: bool = True) -> Dict[str, Any]:
    """洞燭先機鈕：佔比如實主判，飆大找法只參考、不是唯一。推薦＝這型最落後次級兩到三檔；剛好剛離零才標黃金買點。"""
    if spoken is None:
        spoken = latest_spoken(db_path) if db_path else ""
    spoken = str(spoken or "")
    memo_key = (str(db_path or ""), spoken)
    now = time.monotonic()
    with _DONGZHU_PICKS_LOCK:
        hit = _DONGZHU_PICKS_CACHE.get(memo_key)
        if hit and (now - float(hit[0])) < _DONGZHU_PICKS_TTL:
            return copy.deepcopy(hit[1])
    pick = pick_unnamed_field(db_path, spoken=spoken)
    cap = str(pick.get("cap") or _cap(db_path) or "")
    chip_cap = _chip_cap(db_path, cap) if db_path else cap
    if db_path and cap and record_flow:
        try:
            record_dongzhu_flow(db_path, cap)
        except Exception:
            pass
    named_keys = _named_keys(spoken)
    spoken_named = [g["field"] for g in _GROUPS if g["key"] in named_keys]
    flow_hit = None
    all_igns: List[Dict[str, Any]] = []
    named_hot: Dict[str, Any] = {
        "field": "",
        "cum5": 0,
        "share_last": 0.0,
        "share_up": 0.0,
        "share_chg": 0.0,
        "fine_tag": "",
    }
    cands: List[Dict[str, Any]] = []
    flow_cap = chip_cap or cap

    def _note_hot(field: str, ign: Dict[str, Any]) -> None:
        nonlocal named_hot
        if float(ign.get("share_last") or 0) > float(named_hot.get("share_last") or 0):
            named_hot = {
                "field": field,
                "cum5": int(ign.get("cum5") or 0),
                "share_last": float(ign.get("share_last") or 0),
                "share_up": float(ign.get("share_up") or 0),
                "share_chg": float(ign.get("share_chg") or 0),
                "fine_tag": str(ign.get("fine_tag") or ""),
            }

    def _lead_st(g: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        for sid, name in list(g.get("leaders") or ())[:1]:
            st = _stats(_bars(db_path, sid, cap)) if db_path else None
            if st:
                return {"sid": sid, "name": name, **st}
        return None

    def _has_share(ign: Dict[str, Any]) -> bool:
        return bool(
            ign.get("flowing_in")
            or ign.get("slow_in")
            or float(ign.get("share_last") or 0) > 0
            or float(ign.get("share_up") or 0) > 0
        )

    fine = fine_share_table(db_path, flow_cap) if db_path and flow_cap else {}
    if fine:
        for chain, raw in fine.items():
            parts = list(raw.get("layers") or _split_chain_text(chain))
            g = _group_from_chain(db_path, chain, raw.get("sids") or [], cap)
            ign = dict(raw)
            ign["_field"] = g["field"]
            ign["_key"] = g["key"]
            ign["_layers"] = parts
            all_igns.append(ign)
            _note_hot(g["field"], ign)
            if not _has_share(ign):
                continue
            cands.append(
                {
                    "group": g,
                    "ign": ign,
                    "leader": None,
                    "named": _chain_is_named(spoken, parts, named_keys),
                }
            )
        seen_keys = {str(ign.get("_key") or "") for ign in all_igns}
        for g in _flow_groups():
            if g["key"] in seen_keys:
                continue
            ign = group_ignite(db_path, g["key"], flow_cap) if db_path and flow_cap else {}
            ign = dict(ign or {})
            ign["_field"] = g["field"]
            ign["_key"] = g["key"]
            ign["_layers"] = list(g.get("layers") or ())
            all_igns.append(ign)
            _note_hot(g["field"], ign)
    else:
        for g in _flow_groups():
            ign = group_ignite(db_path, g["key"], flow_cap) if db_path and flow_cap else {}
            ign = dict(ign or {})
            ign["_field"] = g["field"]
            ign["_key"] = g["key"]
            ign["_layers"] = list(g.get("layers") or ())
            all_igns.append(ign)
            _note_hot(g["field"], ign)
            if not _has_share(ign):
                continue
            cands.append(
                {
                    "group": g,
                    "ign": ign,
                    "leader": _lead_st(g),
                    "named": g["key"] in named_keys,
                }
            )
    unnamed_pos = [
        c
        for c in cands
        if not c["named"] and float(c["ign"].get("share_last") or 0) > 0
    ]
    ranked: List[Dict[str, Any]] = []
    pre_sign = ""
    has_rival = False
    flags = live_dongzhu_flags(db_path)
    prefer_not = flags["prefer_rising_not_lead"]
    skip_leave = flags["skip_leaving_hot"]
    skip_park = flags["skip_parking"]
    prefer_elec = flags.get("prefer_elec", PREFER_ELEC)
    prefer_taught = flags.get("prefer_taught", PREFER_TAUGHT)
    prefer_rotate = bool(flags.get("prefer_rotate_in", PREFER_ROTATE_IN))
    for ign0 in all_igns:
        if isinstance(ign0, dict):
            _annotate_rotate_metrics(ign0)
    rotate_keys = _rotate_in_keys(all_igns, n=12) if prefer_rotate else set()
    if unnamed_pos:
        by_share = sorted(
            unnamed_pos,
            key=lambda c: float(c["ign"].get("share_last") or 0.0),
            reverse=True,
        )
        has_rival = len(by_share) >= 2
        not_lead = by_share[1:8] if prefer_not else []
        seen: set = set()
        picked = None

        def _consider(cands: Sequence[Dict[str, Any]], *, allow_leave: bool) -> None:
            nonlocal picked
            for cand in cands:
                if picked is not None:
                    return
                cid = id(cand)
                if cid in seen:
                    continue
                seen.add(cid)
                ign = cand["ign"]
                if not allow_leave and skip_leave and _share_rotating_out(ign):
                    continue
                if not allow_leave and skip_park and _is_parking_chain(ign):
                    continue
                if not allow_leave and prefer_elec and not _is_elec_pick(ign):
                    continue
                g0 = _fill_leaders(db_path, cand["group"], cap)
                cand["group"] = g0
                ok, best_vs20 = _chain_pre_ok(db_path, g0, cap)
                cand["pre_ok"] = ok
                cand["pre_vs20"] = best_vs20
                if ok:
                    picked = cand

        # 輪入偏壓：同一 not_lead 池內，佔比短窗輪入者先試；仍須過 taught／pre_ok 閘。
        def _split_rotate(pool: Sequence[Dict[str, Any]]):
            hit = [c for c in pool if _cand_rotate_match(c, rotate_keys)]
            rest = [c for c in pool if not _cand_rotate_match(c, rotate_keys)]
            return hit, rest

        if prefer_taught:
            taught_pool = [c for c in not_lead if _is_taught_elec(c["ign"])]
            other_pool = [c for c in not_lead if not _is_taught_elec(c["ign"])]
            if prefer_rotate and rotate_keys:
                a, b = _split_rotate(taught_pool)
                _consider(a, allow_leave=False)
                _consider(b, allow_leave=False)
                a, b = _split_rotate(other_pool)
                _consider(a, allow_leave=False)
                _consider(b, allow_leave=False)
            else:
                _consider(taught_pool, allow_leave=False)
                _consider(other_pool, allow_leave=False)
        else:
            if prefer_rotate and rotate_keys:
                a, b = _split_rotate(not_lead)
                _consider(a, allow_leave=False)
                _consider(b, allow_leave=False)
            else:
                _consider(not_lead, allow_leave=False)
        if picked is None:
            _consider(by_share[:1], allow_leave=False)
        if picked is None:
            _consider(by_share, allow_leave=True)
        flow_hit = picked or by_share[0]
        if picked is None:
            g0 = _fill_leaders(db_path, flow_hit["group"], cap)
            flow_hit["group"] = g0
            ok, best_vs20 = _chain_pre_ok(db_path, g0, cap)
            flow_hit["pre_ok"] = ok
            flow_hit["pre_vs20"] = best_vs20
            flow_hit["pre_late"] = True
        else:
            flow_hit["pre_late"] = False
        pre_sign = _precursor_sign(
            flow_hit["ign"], has_rival=has_rival, prefer_not_lead=prefer_not
        )
        flow_hit["pre_sign"] = pre_sign
        skipped_park = skip_park and any(
            _is_parking_chain(c["ign"]) for c in not_lead
        )
        skipped_trad = prefer_elec and any(
            not _is_elec_pick(c["ign"]) for c in not_lead
        )
        flow_hit["skipped_park"] = skipped_park
        flow_hit["skipped_trad"] = skipped_trad
        ranked = [flow_hit] + [c for c in by_share if c is not flow_hit]
    else:
        fresh = [c for c in cands if not _is_money_hot(c["ign"], all_igns)]
        pool = fresh if fresh else cands
        for cand in pool:
            if skip_park and _is_parking_chain(cand["ign"]):
                continue
            if prefer_elec and not _is_elec_pick(cand["ign"]):
                continue
            if flow_hit is None or _flow_rank(cand["ign"]) > _flow_rank(flow_hit["ign"]):
                flow_hit = cand
        if flow_hit:
            ranked = [flow_hit]
    k_ign = group_ignite(db_path, pick.get("key") or "", flow_cap) if pick.get("key") else {}
    if flow_hit:
        g = _fill_leaders(db_path, flow_hit["group"], cap)
        flow_hit["group"] = g
        if not flow_hit.get("leader"):
            flow_hit["leader"] = _lead_st(g)
        ign = flow_hit["ign"]
        path = _share_path(ign)
        rot = ""
        if float(named_hot.get("share_up") or 0) < 0 and float(ign.get("share_up") or 0) > 0:
            rot = f"佔比最高的 {named_hot['field']} 在退、這族在升＝輪動。"
        miss = "他沒點名這族。" if not flow_hit.get("named") else ""
        spoken_named = spoken_named or list(pick.get("named") or [])
        pick = {
            **pick,
            "field": g["field"],
            "key": g["key"],
            "group": g,
            "leader": flow_hit.get("leader") or pick.get("leader"),
            "why": (
                f"主判佔比；{ign.get('fine_tag') or g['field']}"
                + (f" 佔當日法人買超 {path}，資金流入。" if path else " 資金流入。")
                + rot
                + miss
                + (
                    "金控／銀行當資金暫時停泊處，不拿來當先機。"
                    if flow_hit.get("skipped_park")
                    else ""
                )
                + ("航運／塑化／建築當先機沒贏過電子細項，不拿來當先機。" if flow_hit.get("skipped_trad") else "")
                + (
                    "昨天流入第一名今天佔比在退＝人去樓空，不推買。"
                    if pre_sign == "leaving" or ign.get("leaving")
                    else (
                        "這族已是當天流入第一名；回測追第一名勝率較差，不推新買。"
                        if pre_sign == "chase"
                        else (
                            f"次級距20高 {float(flow_hit.get('pre_vs20') or 0):+.1f}%≤{PRE_VS20:.0f}%（佔比升還沒當第一＝先機）。"
                            if flow_hit.get("pre_ok")
                            else "次級已靠近20高＝偏晚，只參考佔比。"
                        )
                    )
                )
                + "不靠他有沒有說蠢蠢欲動。飆大點名只參考，不是唯一。"
            ),
            "named": spoken_named,
        }
        k_ign = ign
    pick["named"] = spoken_named or list(pick.get("named") or [])
    pick["flow"] = k_ign if pick.get("key") else (flow_hit["ign"] if flow_hit else {})
    pick["flow_named_hot"] = named_hot
    pick["hot_ref"] = _hot_ref_line(named_hot, pick.get("named") or [])
    pick["five"] = _five_line(pick, pick.get("flow") or {}, named_hot)
    # 近窗飆大聯想：推論餵進 why 精神；佔比仍主判、不准改黃金買點。
    try:
        week_ref = biaoke_week_link(db_path) if db_path else {}
    except Exception:
        week_ref = {}
    pick["biaoke_week"] = week_ref if isinstance(week_ref, dict) else {}
    infer_bits = [
        str(x)
        for x in ((week_ref or {}).get("infer") or [])
        if str(x).strip()
    ]
    if not infer_bits:
        # 沒有收成 infer 時，仍抽 asic／optical 關鍵句進精神
        for key in ("asic_ic", "optical"):
            pack = (week_ref or {}).get(key) or {}
            for x in (pack.get("lines") or [])[:2]:
                if x and str(x) not in infer_bits:
                    infer_bits.append(str(x))
    if infer_bits and pick.get("why"):
        pick["why"] = (
            str(pick["why"])
            + "聯想："
            + "；".join(infer_bits[:3])
            + "。"
        )
    # ASIC 族被佔比或近窗釘到時：把連動高／位階低的二軍 IC 設計併入 laggard 候選精神
    asic_pack = (week_ref or {}).get("asic_ic") or {}
    pick["asic_ic_peers"] = list(asic_pack.get("peers") or [])[:8]
    pick["chip_cap"] = chip_cap
    pick["flow_window"] = FLOW_LOOKBACK
    pick["pre_ok"] = bool(flow_hit.get("pre_ok")) if flow_hit else False
    pick["pre_vs20"] = float(flow_hit.get("pre_vs20") or 0) if flow_hit else 0.0
    pick["pre_late"] = bool(flow_hit.get("pre_late")) if flow_hit else False
    pick["in_lead_n"] = int((flow_hit["ign"] if flow_hit else {}).get("in_lead_n") or 0)
    pick["share_pos_n"] = int((flow_hit["ign"] if flow_hit else {}).get("share_pos_n") or 0)
    pick["inflow_board"] = _inflow_board(all_igns)
    rotate_rows = _recent_rotate_rows(all_igns, n=ROTATE_BOARD_N)
    pick["rotate_rows"] = rotate_rows
    pick["rotate_board"] = _recent_rotate_board(all_igns, n=ROTATE_BOARD_N)
    pick["rotate_bias"] = bool(prefer_rotate and rotate_keys)
    if flow_hit and prefer_rotate and _cand_rotate_match(flow_hit, rotate_keys):
        pick["rotate_driven"] = True
        hz = str((flow_hit.get("ign") or {}).get("rotate_horizon") or "")
        flash = bool((flow_hit.get("ign") or {}).get("flash_suspect"))
        note = f"近窗佔比輪入偏壓（{hz or '短窗'}"
        if flash:
            note += "・一日行情嫌疑"
        note += "）；先機閘仍要過。"
        why0 = str(pick.get("why") or "")
        if "近窗佔比輪入偏壓" not in why0:
            pick["why"] = why0 + note
    else:
        pick["rotate_driven"] = False
    pick["pre_sign"] = pre_sign or str((flow_hit or {}).get("pre_sign") or "")
    pick["leaving"] = bool((flow_hit["ign"] if flow_hit else {}).get("leaving"))
    members = group_members(db_path, pick.get("group"))
    buys_map = _bucket_by_id(db_path, "leave_zero")
    watch_map = _bucket_by_id(db_path, "golden_buy")
    group_last = int((pick.get("flow") or {}).get("last") or 0)
    group = pick.get("group")
    layers = _group_layers(db_path, group)
    buys: List[Dict[str, Any]] = []
    watches: List[Dict[str, Any]] = []
    for sid, name in members:
        if sid in buys_map:
            item = _decorate(db_path, sid, name, cap, buys_map[sid], group_last=group_last)
        elif sid in watch_map:
            item = _decorate(
                db_path, sid, name, cap, watch_map[sid], group_last=group_last
            )
            if item.get("close") is None:
                continue
        else:
            continue
        item["role"] = _stock_role(group, sid)
        item["layers"] = _chain_parts(db_path, sid) or layers
        if sid in buys_map:
            buys.append(item)
        else:
            watches.append(item)
    if pick.get("leaving") or pick.get("pre_late") or pick.get("pre_sign") in ("leaving", "chase"):
        buys = []
    if pick.get("pre_sign") == "pre":
        buys.sort(
            key=lambda x: (
                0 if str(x.get("role") or "") == "次級" else 1,
                float(x["vs20"]) if x.get("vs20") is not None else 0.0,
            )
        )
    else:
        buys.sort(key=lambda x: _score_member(x, None, str(x.get("role") or "")), reverse=True)
    watches.sort(key=lambda x: _score_member(x, None, str(x.get("role") or "")), reverse=True)
    pick["layers"] = layers
    pick["layer_txt"] = _layer_line(layers)
    pick["sibling_txt"] = _sibling_txt(group, all_igns, db_path)
    pick["taught_bridge"] = _taught_theme_bridge_lines(
        db_path, group, field=str(pick.get("field") or ""), layers=layers
    )
    pick["parity"] = _parity_txt(group, buys, pick.get("leader") if isinstance(pick.get("leader"), dict) else None)
    laggard = pick.get("laggard")
    if isinstance(laggard, dict) and laggard.get("sid"):
        lag_item = _decorate(
            db_path,
            str(laggard.get("sid")),
            str(laggard.get("name") or ""),
            cap,
            None,
            group_last=group_last,
        )
        lag_item.update({k: laggard[k] for k in ("vs20", "vs60", "volr", "close", "broke") if k in laggard})
        lag_item["role"] = _stock_role(group, str(laggard.get("sid") or ""))
        lag_item["layers"] = _chain_parts(db_path, str(laggard.get("sid") or "")) or layers
        pick["laggards_note"] = lag_item
    capture = _chain_laggards(
        db_path, group, cap, n=LAG_CAPTURE_N, group_last=group_last
    )
    alts: List[Dict[str, Any]] = []
    alt_lags: List[Dict[str, Any]] = []
    primary_key = str((pick.get("group") or {}).get("key") or "")
    for cand in ranked[1:3]:
        ag = _fill_leaders(db_path, cand["group"], cap)
        aign = cand["ign"]
        alts.append(
            {
                "field": ag.get("field") or "",
                "key": ag.get("key") or "",
                "share_last": float(aign.get("share_last") or 0),
                "share_up": float(aign.get("share_up") or 0),
                "fine_tag": str(aign.get("fine_tag") or ""),
            }
        )
        if str(ag.get("key") or "") == primary_key:
            continue
        rows = _chain_laggards(
            db_path,
            ag,
            cap,
            n=LAG_CAPTURE_N,
            group_last=int(aign.get("last") or 0),
        )
        if rows:
            alt_lags.append({"field": ag.get("field") or "", "items": rows})
    pick["laggards"] = capture
    if capture:
        pick["laggard"] = capture[0]
        pick["laggards_note"] = capture[0]
        pick["five"] = _five_line(pick, pick.get("flow") or {}, named_hot)
    recs: List[Dict[str, Any]] = []
    if (
        str(pick.get("pre_sign") or "") == "pre"
        and not pick.get("leaving")
        and not pick.get("pre_late")
    ):
        recs = list(capture)
    pick["recs"] = recs
    pick["alts"] = alts
    pick["alt_laggards"] = alt_lags
    payload = {
        **pick,
        "members": members,
        "buys": buys[:5],
        "watches": watches[:5],
        "laggards": pick.get("laggards") or [],
        "laggards_note": pick.get("laggards_note") or laggard,
        "recs": recs,
        "alts": alts,
        "alt_laggards": alt_lags,
    }
    with _DONGZHU_PICKS_LOCK:
        _DONGZHU_PICKS_CACHE[memo_key] = (time.monotonic(), copy.deepcopy(payload))
        if len(_DONGZHU_PICKS_CACHE) > 16:
            oldest = min(_DONGZHU_PICKS_CACHE.items(), key=lambda kv: float(kv[1][0]))
            _DONGZHU_PICKS_CACHE.pop(oldest[0], None)
    return payload


def _esc(val: Any) -> str:
    return (
        str(val if val is not None else "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _stock_action_lines(item: Dict[str, Any], tag: str, *, held: bool = False) -> List[str]:
    """每檔先寫動作：可買／不買／已持有怎麼做。不是猜。"""
    is_buy = str(tag or "").startswith("買點")
    vs20 = item.get("vs20")
    late = False
    try:
        late = vs20 is not None and float(vs20) >= -5.0
    except (TypeError, ValueError):
        late = False
    lines: List[str] = []
    if held:
        lines.append("已持有")
        if is_buy:
            lines.append("可留")
            lines.append("可加碼")
        elif late:
            lines.append("偏晚")
            lines.append("不加碼")
        else:
            lines.append("可留觀察")
            lines.append("不加碼")
        return lines
    if is_buy:
        # 買點＝leave_zero 交集；切入只認黃金買點。
        return ["買點・可切入", "可買"]
    if str(tag or "").startswith("先機"):
        # 先機＝這型次級落後觀察，不是買訊。
        return ["先機・只觀察"]
    return ["不買", "只觀察"]


def _face_already_in_title(title: str, face: str) -> bool:
    """標題已帶上市／上櫃＋產業標時，不准再孤一行蓋同樣字。"""
    face = str(face or "").strip()
    if not face:
        return True
    plain = re.sub(r"<[^>]+>", "", str(title or ""))
    plain = plain.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    if face in plain:
        return True
    # 標題寫電子上游-IC-通路、face 只寫通路 → 同層，不重複。
    if "-" in plain and plain.rstrip("　 ").endswith(face):
        return True
    if "／" in face:
        return all(part in plain for part in face.split("／") if part)
    return False


def _dongzhu_season_stamp(year: Any, season: Any) -> str:
    """季報時戳：短到能跟「參考」同氣泡一行。"""
    try:
        y, s = int(year), int(season)
    except (TypeError, ValueError):
        return ""
    if y <= 0 or s <= 0:
        return ""
    yy = y % 100
    if s == 1:
        return f"{yy}Q1"
    if s == 2:
        return f"{yy}上半年"
    if s == 3:
        return f"{yy}前三季"
    if s == 4:
        return f"{yy}全年"
    return f"{yy}Q{s}"


def _dongzhu_month_stamp(yyyymm: Any) -> str:
    raw = str(yyyymm or "").replace("-", "")[:6]
    if len(raw) != 6 or not raw.isdigit():
        return ""
    return f"{int(raw[4:6])}月"


def _dongzhu_phone_fit(*candidates: str) -> str:
    """選第一條 ≤18 字；都超長才退最後一條（呼叫端已壓短）。"""
    last = ""
    for raw in candidates:
        s = str(raw or "").strip()
        if not s:
            continue
        last = s
        if len(s) <= 18:
            return s
    return last


def _dongzhu_fund_ref_lines(sid: str, db_path: str) -> List[str]:
    """洞燭名單／持有頁：官方毛利率／營收YoY／證交所本益「參考」列。

    非買訊。只讀庫、不准 ensure／同步網路。缺欄就省略整列。
    """
    sid_s = str(sid or "").strip()
    path = str(db_path or "").strip()
    if not sid_s or not path:
        return []
    out: List[str] = []
    q = None
    m = None
    try:
        from fundamentals import get_latest_income, get_latest_monthly

        try:
            q = get_latest_income(path, sid_s)
        except Exception:
            q = None
        try:
            m = get_latest_monthly(path, sid_s)
        except Exception:
            m = None
    except Exception:
        q = None
        m = None
    if q:
        try:
            gm = float(q.get("gross_margin_pct") or 0)
            gp = float(q.get("gross_profit") or 0)
        except (TypeError, ValueError):
            gm, gp = 0.0, 0.0
        if gm == gm and (gm or gp):  # NaN 不上；無毛利／毛利率也不上
            stamp = _dongzhu_season_stamp(q.get("year"), q.get("season"))
            gm_s = f"{gm:.1f}%"
            line = _dongzhu_phone_fit(
                f"參考{stamp}毛利率{gm_s}" if stamp else "",
                f"參考毛利率{gm_s}",
            )
            if line:
                out.append(line)
    if m is not None and m.get("yoy_pct") is not None:
        try:
            yoy = float(m.get("yoy_pct"))
        except (TypeError, ValueError):
            yoy = None
        if yoy is not None and yoy == yoy:
            stamp = _dongzhu_month_stamp(m.get("yyyymm"))
            # 大％壓整數，避免拆數字／超 18 字
            yoy_s = f"{yoy:+.0f}%" if abs(yoy) >= 100 else f"{yoy:+.1f}%"
            line = _dongzhu_phone_fit(
                f"參考{stamp}營收YoY{yoy_s}" if stamp else "",
                f"參考營收YoY{yoy_s}",
            )
            if line:
                out.append(line)
    val = None
    try:
        from official_snapshots import latest_valuation

        val = latest_valuation(sid_s, path)
    except Exception:
        val = None
    if val and val.get("pe") is not None:
        try:
            pe = float(val.get("pe"))
        except (TypeError, ValueError):
            pe = None
        if pe is not None and pe == pe:
            d = str(val.get("date") or "").replace("-", "")[:8]
            day_stamp = (
                f"{int(d[4:6])}/{int(d[6:8])}" if len(d) == 8 and d.isdigit() else ""
            )
            pe_s = f"{pe:.2f}"
            pe_short = f"{pe:.1f}"
            line = _dongzhu_phone_fit(
                f"參考{day_stamp}證交所本益{pe_s}" if day_stamp else "",
                f"參考證交所本益{pe_s}",
                f"參考證交所本益{pe_short}",
            )
            if line:
                out.append(line)
    return out


def _stock_line(
    item: Dict[str, Any],
    idx: int,
    tag: str,
    *,
    compact: bool = True,
    held: bool = False,
    db_path: Optional[str] = None,
) -> str:
    del compact
    from stock_links import html_stock_anchor
    from tg_layout import html_face

    title = html_stock_anchor(item.get("sid"), item.get("name"))
    vs20 = item.get("vs20")
    vs60 = item.get("vs60")
    role = str(item.get("role") or "").strip()
    face = str(item.get("face") or "").strip()
    if role == "龍頭":
        rows = [f"{idx}. {html_face('龍頭')} {title}"]
    else:
        rows = [f"{idx}. {title}"]
    if face and not _face_already_in_title(title, face):
        rows.append(_esc(face))
    rows.extend(_esc(x) for x in _stock_action_lines(item, tag, held=held))
    if str(tag or "").startswith("買點"):
        rows.append(f"<b>{_esc(PRE_BUY_WIN_LABEL)}</b>")
    if role == "次級":
        rows.append(_esc("次級・落後捕捉"))
    elif role and role != "龍頭":
        rows.append(_esc(role))
    if vs20 is not None:
        rows.append(f"距20高 {html_face(_pct(float(vs20)))}")
    if vs60 is not None:
        rows.append(f"距60高 {html_face(_pct(float(vs60)))}")
    sid = str(item.get("sid") or "").strip()
    if db_path and sid:
        rows.extend(_esc(x) for x in _dongzhu_fund_ref_lines(sid, str(db_path)))
    return "\n".join(rows)


def _rec_why(pick: Dict[str, Any], item: Dict[str, Any]) -> str:
    field = str(pick.get("field") or item.get("fine") or "這產業鏈")
    role = str(item.get("role") or "次級")
    vs20 = item.get("vs20")
    vs_s = f"、距20高 {_pct(float(vs20))}" if vs20 is not None else ""
    return (
        f"{field}佔比升還沒當第一（回測這型後10日漲停或≥8% {PRE_BUY_WIN_LABEL}）。"
        f"{role}{vs_s}。這檔是黃金買點。"
    )


def _phone_note_lines(text: str) -> List[str]:
    from tg_layout import wrap_cjk_lines

    out: List[str] = []
    for sent in _break_sentences(_esc(text)):
        out.extend(wrap_cjk_lines(sent, 18, unit="chars") or [sent])
    return out


def rotation_screen_block(db_path: str, *, spoken: Optional[str] = None) -> str:
    """海選末段只寫這型是先機還是已當第一。方法論、近100日板、門檻不進話筒。"""
    from tg_layout import pack_phone_bits

    if not db_path:
        return ""
    try:
        data = dongzhu_picks(db_path, spoken=spoken)
    except Exception:
        return ""
    field = str(data.get("field") or "").strip()
    if not field:
        return ""
    sign = str(data.get("pre_sign") or "")
    tag = {
        "pre": "先機，還沒當第一",
        "chase": "當天第一，追了勝率較差",
        "leaving": "人去樓空",
    }.get(sign, "")
    now_rows = pack_phone_bits(_esc(field), _esc(tag) if tag else "")
    if sign == "pre" and data.get("pre_ok") and data.get("pre_vs20") is not None:
        now_rows.append(_esc(f"次級距20高 {float(data.get('pre_vs20') or 0):+.1f}%。"))
    recs = list(data.get("recs") or [])
    buys = list(data.get("buys") or [])
    if recs and sign == "pre":
        bits = [
            f"{x.get('sid')} {x.get('name')}".strip()
            for x in recs[:3]
            if x.get("sid")
        ]
        if bits:
            now_rows.extend(
                _phone_note_lines("這型次級落後：" + "、".join(bits) + "。按洞燭先機可選。")
            )
        buy_bits = [
            f"{x.get('sid')} {x.get('name')}".strip()
            for x in buys[:3]
            if x.get("sid")
        ]
        if buy_bits:
            now_rows.extend(_phone_note_lines("其中黃金買點：" + "、".join(buy_bits) + "。"))
    else:
        now_rows.extend(_phone_note_lines("進場只認剛離零。"))
    return _blk(*now_rows)


def _chain_key(parts: Sequence[str]) -> str:
    return "-".join(str(p) for p in parts if str(p).strip())


def _ign_for_parts(
    fine: Dict[str, Dict[str, Any]], parts: Sequence[str]
) -> Tuple[str, Optional[Dict[str, Any]]]:
    key = _chain_key(parts)
    if key and key in fine:
        return key, fine[key]
    last = str(parts[-1]) if parts else ""
    hits = []
    for k, ign in fine.items():
        layers = [str(x) for x in (ign.get("layers") or _split_chain_text(k)) if x]
        if last and layers and layers[-1] == last:
            hits.append((k, ign))
    if len(hits) == 1:
        return hits[0]
    if len(parts) >= 2:
        tail = [str(x) for x in parts[-2:]]
        hits = []
        for k, ign in fine.items():
            layers = [str(x) for x in (ign.get("layers") or _split_chain_text(k)) if x]
            if layers[-2:] == tail:
                hits.append((k, ign))
        if len(hits) == 1:
            return hits[0]
    return key, None


def dongzhu_hold(db_path: str, sid: str, *, spoken: Optional[str] = None) -> Dict[str, Any]:
    """任一檔：用它自己的主／次／產業鏈看資金還在不在，不是整層電子。"""
    del spoken
    sid = str(sid or "").strip()
    empty = {
        "sid": sid,
        "name": "",
        "face": "",
        "layers": [],
        "verdict": "還沒",
        "hold": False,
        "buy": False,
        "why": "這檔還沒產業鏈，不准猜能不能留。",
        "role": "",
        "pre_sign": "",
        "pre_ok": False,
        "leave_zero": False,
        "flow": {},
        "cap": "",
        "chip_cap": "",
    }
    if not db_path or not sid:
        return empty
    name = _stock_name(db_path, sid, sid)
    empty["name"] = name
    parts = _chain_parts(db_path, sid)
    try:
        from industry_fine import membership_face

        empty["face"] = membership_face(sid, chain=_chain_key(parts))
    except Exception:
        empty["face"] = ""
    cap = _chip_cap(db_path) or _cap(db_path)
    chip_cap = _chip_cap(db_path, cap) if cap else ""
    empty["cap"] = cap
    empty["chip_cap"] = chip_cap or cap
    if not parts:
        empty["why"] = f"{sid} {name} 還沒主產業／次產業／產業鏈，不准猜能不能留。"
        return empty
    fine = fine_share_table(db_path, chip_cap or cap) if chip_cap or cap else {}
    chain, ign = _ign_for_parts(fine, parts)
    ign = dict(ign or {})
    g = _group_from_chain(db_path, chain or _chain_key(parts), ign.get("sids") or [sid], cap)
    g = _fill_leaders(db_path, g, cap)
    role = _stock_role(g, sid)
    st = _stats(_bars_tail(db_path, sid, cap, 80)) or {}
    pre_ok, best_vs20 = _chain_pre_ok(db_path, g, cap)
    # 與查股／海選同一條官方柱算剛離零；不准用早上海選桶快取當當下結論
    quote_cap = _cap(db_path) or cap
    leave_zero = _sid_leave_zero_official(db_path, sid, quote_cap)
    sign = _precursor_sign(ign, has_rival=True) if ign else ""
    vs20 = st.get("vs20")
    vs60 = st.get("vs60")
    hold = False
    buy = False
    verdict = "還沒"
    if ign.get("leaving") or sign == "leaving" or _share_rotating_out(ign):
        verdict = "不留"
        why = "這產業鏈昨天流入第一名、今天佔比在退＝人去樓空。"
        if not (ign.get("leaving") or sign == "leaving"):
            why = "這檔產業鏈佔比單日在退，資金不像要留下。"
    elif vs20 is not None and float(vs20) >= 0:
        verdict = "偏晚"
        why = "這檔已貼近或超過20高，不是先機。"
    elif sign == "chase":
        verdict = "小心"
        why = "這產業鏈已是當天流入第一名；回測追第一名較容易接到要走的錢。"
    elif sign == "pre" and (pre_ok or (vs20 is not None and float(vs20) <= PRE_VS20)):
        hold = True
        if leave_zero:
            buy = True
            verdict = "可留"
            why = (
                "這產業鏈佔比升還沒當第一、次級距20高"
                f"{float(best_vs20 or vs20 or 0):+.1f}%≤{PRE_VS20:.0f}%，且這檔是黃金買點。"
            )
        else:
            verdict = "可留觀察"
            why = "這產業鏈資金準備留下，這檔本身不是黃金買點。"
    elif float(ign.get("share_last") or 0) > 0 and not _share_rotating_out(ign):
        verdict = "還在"
        why = "這產業鏈還有買超佔比，但不是先機徵兆。"
    elif ign:
        verdict = "沒先機"
        why = "這檔產業鏈佔比沒升或在退，不當先機。"
    else:
        why = (
            f"{sid} {name} 主產業／次產業／產業鏈是 {_layer_short(parts)}，"
            "但這產業鏈還沒進佔比表（成員太少或法人日還沒這列），不准猜能不能留。"
        )
    return {
        "sid": sid,
        "name": name,
        "face": str(empty.get("face") or ""),
        "layers": list(parts),
        "layer_txt": _layer_line(parts),
        "field": g.get("field") or (parts[-1] if parts else ""),
        "role": role,
        "verdict": verdict,
        "hold": hold,
        "buy": buy,
        "why": why,
        "pre_sign": sign,
        "pre_ok": pre_ok,
        "pre_vs20": best_vs20,
        "leave_zero": leave_zero,
        "vs20": vs20,
        "vs60": vs60,
        "volr": st.get("volr"),
        "close": st.get("close"),
        "flow": ign,
        "cap": cap,
        "chip_cap": chip_cap or cap,
        "chain": chain,
    }


def _blk(*rows: Any) -> str:
    out: List[str] = []
    for r in rows:
        if r is None:
            continue
        s = str(r).rstrip("\n")
        if not s.strip():
            continue
        out.append(s)
    return "\n".join(out)


def _break_sentences(text: str) -> List[str]:
    raw = str(text or "").strip()
    if not raw:
        return []
    parts: List[str] = []
    buf: List[str] = []
    for ch in raw:
        buf.append(ch)
        if ch in "。":
            bit = "".join(buf).strip()
            if bit:
                parts.append(bit)
            buf = []
    if buf:
        bit = "".join(buf).strip()
        if bit:
            parts.append(bit)
    return parts


def _split_bar(text: str) -> List[str]:
    return [p.strip() for p in str(text or "").split("｜") if p.strip()]


def _stock_blocks(
    items: Sequence[Dict[str, Any]],
    tag: str,
    *,
    compact: bool = True,
    held_sids: Optional[Sequence[str]] = None,
    db_path: Optional[str] = None,
) -> str:
    held = {str(x) for x in (held_sids or ()) if str(x)}
    rows = [
        _stock_line(
            item,
            i,
            tag,
            compact=compact,
            held=str(item.get("sid") or "") in held,
            db_path=db_path,
        )
        for i, item in enumerate(items, start=1)
    ]
    return "\n\n".join(r for r in rows if r)


def dongzhu_hold_page(
    db_path: str, sid: str, *, spoken: Optional[str] = None, held: bool = False
) -> str:
    """打任一檔：用這檔自己的細項回答能不能留。動作寫在最前面。"""
    from tg_layout import join_dashed

    data = dongzhu_hold(db_path, sid, spoken=spoken)
    sid_s = _esc(data.get("sid") or sid)
    name = _esc(data.get("name") or "")
    cap = _esc(data.get("cap") or "")
    chip = _esc(data.get("chip_cap") or "")
    verdict = str(data.get("verdict") or "還沒")
    buy = bool(data.get("buy"))
    act_rows: List[str] = []
    if held:
        act_rows.append(_esc("已持有"))
    act_rows.append(f"<b>{_esc(verdict)}</b>")
    if buy:
        act_rows.append(_esc("買點・可切入"))
        act_rows.append(_esc("可買"))
        act_rows.append(_esc("切入只認黃金買點"))
    elif data.get("hold"):
        # 鏈還是先機、檔本身未剛離零＝只觀察，不准當買訊。
        if held:
            act_rows.append(_esc("不買"))
            act_rows.append(_esc("不加碼"))
        else:
            act_rows.append(_esc("不買"))
        act_rows.append(_esc("鏈可留・檔未剛離零"))
        act_rows.append(_esc("只觀察"))
        act_rows.append(_esc("切入只認黃金買點"))
    elif held:
        act_rows.append(_esc("不買"))
        act_rows.append(_esc("不加碼"))
    else:
        act_rows.append(_esc("不買"))
        act_rows.append(_esc("只觀察"))
    head = [
        "<b>洞燭先機・能不能留</b>",
        f"{sid_s} {name}".strip(),
        *([_esc(data.get("face"))] if str(data.get("face") or "").strip() else []),
        *act_rows,
    ]
    if cap:
        head.append(f"官方收 {_day_zh(cap)}")
        if chip and chip != cap:
            head.append(f"法人日 {_day_zh(chip)}")
        stamp = _dongzhu_query_stamp_line(str(data.get("cap") or ""))
        if stamp and (
            data.get("close") is not None
            or data.get("vs20") is not None
            or data.get("vs60") is not None
        ):
            head.append(_esc(stamp))
        note_day = str(data.get("chip_cap") or data.get("cap") or "")
        pre_fuse_note = _dongzhu_post_cash_pre_fuse_note(note_day)
        if pre_fuse_note:
            head.append(_esc(pre_fuse_note))
    blocks = [_blk(*head)]
    parts = list(data.get("layers") or [])
    if parts:
        rot = _rotation_layer_lines(parts, data.get("flow") or {})
        active = _layer_active_depth(parts)
        layer_rows = list(_layer_lines(parts, active_depth=active))
        path_line = _layer_path_line(parts)
        layer_blk: List[str] = []
        if path_line:
            layer_blk.append(_esc(path_line))
        layer_blk.extend(_esc(x) for x in layer_rows)
        for x in rot:
            s = str(x or "")
            if not s or s == path_line or s.startswith("層級 "):
                continue
            layer_blk.append(_esc(s))
        if layer_blk:
            blocks.append(_blk(*layer_blk))
    px_rows: List[str] = []
    role = str(data.get("role") or "")
    if role == "龍頭":
        px_rows.append(_esc("這檔＝龍頭・只對照"))
    elif role:
        px_rows.append(_esc(f"這檔＝{role}・落後捕捉" if role == "次級" else f"這檔＝{role}"))
    if data.get("vs20") is not None:
        px_rows.append(_esc(f"距20高 {_pct(float(data['vs20']))}"))
    if data.get("vs60") is not None:
        px_rows.append(_esc(f"距60高 {_pct(float(data['vs60']))}"))
    if px_rows:
        blocks.append(_blk(*px_rows))
    fund_ref = _dongzhu_fund_ref_lines(str(data.get("sid") or sid), db_path)
    if fund_ref:
        blocks.append(_blk(*(_esc(x) for x in fund_ref)))
    flow = data.get("flow") or {}
    if flow.get("shares") or flow.get("nets"):
        blocks.append(
            _blk("<b>資金進出</b>", *(_esc(x) for x in _flow_why_lines(flow)))
        )
    why_lines = [_esc(x) for x in _break_sentences(str(data.get("why") or ""))]
    if why_lines:
        blocks.append(_blk(*why_lines))
    return join_dashed(*blocks)


def dongzhu_page(
    db_path: str,
    *,
    spoken: Optional[str] = None,
    held_sids: Optional[Sequence[str]] = None,
    data: Optional[Dict[str, Any]] = None,
) -> str:
    """主選單洞燭先機頁。只出實況：官方收、層級、佔比、名單。不准每次背教戰。"""
    from tg_layout import join_dashed

    if data is None:
        data = dongzhu_picks(db_path, spoken=spoken)
    held_sids = [str(x) for x in (held_sids or ()) if str(x)]
    # 中等密度・結論置頂（2026-12-02 點頭）；①②③教戰不准塞正文。
    field = str(data.get("field") or "")
    if field:
        blocks: List[str] = [
            _blk(f"<b>洞燭先機</b>　此刻最像　{_esc(field)}")
        ]
    else:
        blocks = [_blk("<b>洞燭先機</b>")]
    cap = _esc(data.get("cap") or "")
    priced = bool(
        list(data.get("recs") or [])
        or list(data.get("buys") or [])
        or list(data.get("laggards") or [])
        or (isinstance(data.get("leader"), dict) and data["leader"].get("sid"))
    )
    # 日期壓成一行；盤中戳／未齊短註另加
    date_bits: List[str] = []
    if cap:
        chip = _esc(data.get("chip_cap") or "")
        # 有場次用短月日；無場次（空洞燭）保留完整「官方收 YYYY/MM/DD（週）」對齊話筒 as_of
        def _md(raw: str) -> str:
            s = str(raw or "").replace("/", "").replace("-", "")
            if len(s) >= 8 and s[:8].isdigit():
                return f"{int(s[4:6])}/{int(s[6:8])}"
            return _day_zh(raw)

        if field:
            date_bits.append(f"官方收{_md(str(data.get('cap') or ''))}")
            if chip and chip != cap:
                date_bits.append(f"法人日{_md(str(data.get('chip_cap') or ''))}")
        else:
            date_bits.append(f"官方收 {_day_zh(str(data.get('cap') or ''))}")
            if chip and chip != cap:
                date_bits.append(f"法人日 {_day_zh(str(data.get('chip_cap') or ''))}")
        if priced:
            stamp = _dongzhu_query_stamp_line(str(data.get("cap") or ""))
            if stamp:
                date_bits.append(_esc(stamp))
        note_day = str(data.get("chip_cap") or data.get("cap") or "")
        pre_fuse_note = _dongzhu_post_cash_pre_fuse_note(note_day)
        if pre_fuse_note:
            date_bits.append(_esc(pre_fuse_note))
    board = str(data.get("inflow_board") or "").strip()
    rotate_board = str(data.get("rotate_board") or "").strip()
    if not field:
        if date_bits:
            blocks.append(_blk("｜".join(date_bits)))
        if rotate_board:
            blocks.append(
                _blk(
                    "<b>最近輪入（佔比）</b>",
                    *(_esc(x) for x in _split_bar(rotate_board)),
                    _esc("觀察短窗・不是買訊"),
                )
            )
        if board:
            win_n = int(data.get("flow_window") or FLOW_LOOKBACK)
            blocks.append(
                _blk(
                    f"<b>近{win_n}日流入第一名</b>",
                    *(_esc(x) for x in _split_bar(board)),
                )
            )
        blocks.append(
            _blk(
                f"<i>{_esc(data.get('line') or '還沒對上底部蠢蠢的次族群，不准發明。')}</i>"
            )
        )
        week0 = data.get("biaoke_week") if isinstance(data.get("biaoke_week"), dict) else {}
        week0_infer = [str(x) for x in (week0.get("infer") or []) if str(x).strip()]
        week0_lines = week0_infer or [
            str(x) for x in (week0.get("lines") or []) if str(x).strip()
        ]
        if week0_lines:
            blocks.append(
                _blk(
                    "<b>近窗飆大聯想（引領找股）</b>",
                    *(_esc(x) for x in week0_lines[:8]),
                )
            )
        return join_dashed(*blocks)
    # 有場：事實壓成少行（標題已含「此刻最像」）
    now_rows: List[str] = []
    parts = list(data.get("layers") or [])
    ign = data.get("flow") or {}
    hot = data.get("flow_named_hot") or {}
    fact_bits: List[str] = []
    if parts:
        rot = _rotation_layer_lines(parts, ign, hot)
        for x in rot:
            s = str(x or "")
            if s and "輪動進" in s:
                fact_bits.append(s.strip())
                break
        # 路徑殼＋真名＋主／次／鏈列（·輪動標進哪層）
        path_line = _layer_path_line(parts)
        if path_line:
            now_rows.append(_esc(path_line))
        names = [str(x) for x in parts if str(x)][:3]
        if len(names) >= 2:
            now_rows.append(_esc("主→次：" + " → ".join(names)))
        active = _layer_active_depth(parts)
        now_rows.extend(
            _esc(x) for x in _layer_lines(parts, active_depth=active)
        )
    lead_n = int(data.get("in_lead_n") or 0)
    if lead_n:
        fact_bits.append(f"流入第一 {lead_n}天")
    cap_vs = None
    for item in list(data.get("laggards") or []):
        if item.get("vs20") is not None:
            cap_vs = float(item["vs20"])
            break
    if cap_vs is not None:
        fact_bits.append(f"次級距20高 {_pct(cap_vs)}")
    elif data.get("pre_vs20") is not None:
        fact_bits.append(f"次級距20高 {_pct(float(data.get('pre_vs20') or 0))}")
    named = [str(x) for x in (data.get("named") or []) if x]
    if field not in named:
        fact_bits.append("還沒點名")
    if data.get("pre_sign") == "pre":
        fact_bits.append("佔比升還沒第一＝先機")
    elif data.get("pre_sign") == "chase":
        fact_bits.append("已是當天第一名，偏晚")
    elif data.get("pre_sign") == "leaving":
        fact_bits.append("佔比在退")
    if fact_bits:
        now_rows.insert(0, _esc("｜".join(fact_bits)))
    if rotate_board:
        rbar = "／".join(
            _esc(x).replace(" ", "") for x in _split_bar(rotate_board)[:4]
        )
        if rbar:
            now_rows.append(_esc("最近輪入（佔比）：") + rbar)
            if data.get("rotate_driven"):
                now_rows.append(_esc("主場偏壓自近窗輪入・先機閘仍要過"))
            now_rows.append(_esc("短窗觀察・一日嫌疑另標・不是買訊"))
    if board:
        win_n = int(data.get("flow_window") or FLOW_LOOKBACK)
        # 近100日流入第一名：金控42／面板13…
        bar = "／".join(_esc(x).replace(" ", "") for x in _split_bar(board)[:4])
        if bar:
            now_rows.append(_esc(f"近{win_n}日流入第一名：") + bar)
    why = str(data.get("why") or "")
    if (
        "金控／銀行當資金暫時停泊處" in why
        or ("資金暫時停泊處" in why and "不拿來當先機" in why)
        or ("停車格" in why and "不拿來當先機" in why)
    ):
        now_rows.append(_esc("金控／銀行當資金暫時停泊處，略過"))
    if "航運／塑化／建築" in why and "不拿來當先機" in why:
        now_rows.append(_esc("航運／塑化／建築略過"))
    if date_bits:
        now_rows.append("｜".join(date_bits))
    now_rows.append(_esc("（觀察佔比升降，不是買訊；切入仍看黃金買點）"))
    blocks.append(_blk(*now_rows))
    bridge = [str(x) for x in (data.get("taught_bridge") or []) if str(x).strip()]
    if bridge:
        blocks.append(
            _blk(
                "<b>跟你眼見主題的對照</b>",
                *(_esc(x) for x in bridge),
                _esc("只翻譯名字・各主題同理・不是另開主題榜"),
            )
        )
    lead_ref = _leader_ref_lines(data)
    if lead_ref:
        blocks.append(_blk("<b>龍頭對照</b>", *(_esc(x) for x in lead_ref)))
    role_bridge = _dongzhu_role_bridge_lines(data, has_leader=bool(lead_ref))
    if role_bridge:
        blocks.append(_blk("<b>龍頭／次級</b>", *(_esc(x) for x in role_bridge)))
    sib_lines = _sibling_phone_lines(str(data.get("sibling_txt") or ""))
    if sib_lines:
        blocks.append(_blk("<b>同主產業其他鏈</b>", *(_esc(x) for x in sib_lines)))
    if ign:
        blocks.append(
            _blk("<b>資金進出</b>", *(_esc(x) for x in _flow_why_lines(ign)))
        )
    rec_rows = ["<b>此刻推薦</b>"]
    # 先機／買點銜接：有場就寫清（空名單也一樣）；不准發明買訊。
    rec_rows.append(_esc("先機・只觀察不是買訊"))
    rec_rows.append(_esc("買點＝剛離零才可切入"))
    rec_rows.append(_esc("切入只認黃金買點"))
    buys = list(data.get("buys") or [])
    recs = list(data.get("recs") or [])
    buy_sids = {str(x.get("sid") or "") for x in buys if x.get("sid")}
    if recs:
        rec_rows.append(_esc(_lag_capture_count_line(len(recs))))
        rec_rows.append(_esc("不是單檔保證"))
        rec_rows.append(_esc("點圖下鈕選檔"))
        rec_rows.append(_esc("下列＝次級落後捕捉"))
        rec_bits: List[str] = []
        for i, item in enumerate(recs, start=1):
            # 買點＝leave_zero 桶交集；其餘只標先機，不准發明買訊。
            tag = "買點" if str(item.get("sid") or "") in buy_sids else "先機"
            rec_bits.append(
                _stock_line(
                    item,
                    i,
                    tag,
                    compact=True,
                    held=str(item.get("sid") or "") in set(held_sids),
                    db_path=db_path,
                )
            )
        rec_rows.append("\n\n".join(rec_bits))
    else:
        rec_rows.append(_esc("這型此刻沒有可捕捉的次級"))
        rec_rows.append(_esc("近季要有賺才上捕捉"))
    blocks.append(_blk(*rec_rows))
    alts = list(data.get("alts") or [])
    alt_bits: List[str] = []
    for a in alts:
        name = str(a.get("field") or "")
        if not name:
            continue
        alt_bits.append(_esc(name))
        last_a = float(a.get("share_last") or 0)
        up_a = float(a.get("share_up") or 0)
        alt_bits.append(_esc(f"佔當日 {_share_txt(last_a)}"))
        if abs(up_a) > 1e-9:
            alt_bits.append(_esc(_share_chg_line("近窗", up_a)))
    if alt_bits:
        blocks.append(_blk("<b>次熱（佔當日法人買超％）</b>", *alt_bits))
    week = data.get("biaoke_week") if isinstance(data.get("biaoke_week"), dict) else {}
    week_infer = [str(x) for x in (week.get("infer") or []) if str(x).strip()]
    week_lines = week_infer or [
        str(x) for x in (week.get("lines") or []) if str(x).strip()
    ]
    if week_lines:
        blocks.append(
            _blk(
                "<b>近窗飆大聯想（引領找股）</b>",
                *(_esc(x) for x in week_lines[:8]),
            )
        )
    # 二軍 IC 設計位階／連動：有柱才列，準進場仍只認黃金買點
    peers = list(data.get("asic_ic_peers") or [])
    if not peers:
        peers = list((week.get("asic_ic") or {}).get("peers") or [])
    peer_rows: List[str] = []
    for p in peers[:5]:
        if not isinstance(p, dict) or not p.get("name"):
            continue
        bits = [str(p.get("name"))]
        if p.get("vs20") is not None:
            bits.append(f"距20高{float(p['vs20']):+.1f}%")
        if p.get("chg5") is not None:
            bits.append(f"5日{float(p['chg5']):+.1f}%")
        if p.get("max_corr") is not None:
            bits.append(f"連動ρ{float(p['max_corr']):.2f}")
        if p.get("room") == "space":
            bits.append("空間較厚")
        elif p.get("room") == "thin":
            bits.append("空間薄")
        peer_rows.append(" ".join(bits))
    if peer_rows:
        blocks.append(
            _blk(
                "<b>相關IC設計對質</b>",
                *(_esc(x) for x in peer_rows),
                _esc("引領找股；切入只認黃金買點"),
            )
        )
    return join_dashed(*blocks)
# ---------------------------------------------------------------------------
# 洞燭主題續漲雷達（CONCEPT 多標籤庫；觀察排序，非買訊）
# ---------------------------------------------------------------------------

_SCOUT_MAX_CAPITAL_B = 10.0  # 奇兵組股本上限（億）
_LEADER_MIN_CAPITAL_B = 20.0
_LEADER_MIN_MCAP_B = 500.0
_LEADER_MIN_PRICE = 500.0


def _capital_billion(capital_twd: Any) -> Optional[float]:
    if capital_twd is None:
        return None
    try:
        return float(capital_twd) / 1e8
    except (TypeError, ValueError):
        return None


def _theme_bucket(meta: Dict[str, Any]) -> str:
    """奇兵 scout / 火車頭 leader / 其餘 other。"""
    cap_b = _capital_billion(meta.get("capital_twd"))
    mcap = meta.get("market_cap_billion")
    try:
        mcap_f = float(mcap) if mcap is not None else None
    except (TypeError, ValueError):
        mcap_f = None
    try:
        px = float(meta.get("latest_close")) if meta.get("latest_close") is not None else None
    except (TypeError, ValueError):
        px = None
    is_leader = False
    if cap_b is not None and cap_b >= _LEADER_MIN_CAPITAL_B:
        is_leader = True
    if mcap_f is not None and mcap_f >= _LEADER_MIN_MCAP_B:
        is_leader = True
    if px is not None and px >= _LEADER_MIN_PRICE:
        is_leader = True
    if is_leader:
        return "leader"
    if cap_b is not None and cap_b <= _SCOUT_MAX_CAPITAL_B:
        return "scout"
    return "other"


def _inst_nets(db_path: str, sid: str, cap: str, n: int = 5) -> List[float]:
    if not db_path or not sid:
        return []
    conn = sqlite3.connect(db_path, timeout=8.0)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(daily_quotes)")}
        if not {"foreign_net", "trust_net", "dealer_net"} <= cols:
            return []
        rows = conn.execute(
            """
            SELECT IFNULL(foreign_net,0)+IFNULL(trust_net,0)+IFNULL(dealer_net,0)
              FROM daily_quotes
             WHERE stock_id=? AND REPLACE(CAST(date AS TEXT),'-','') <= ?
               AND COALESCE(foreign_net, trust_net, dealer_net) IS NOT NULL
             ORDER BY REPLACE(CAST(date AS TEXT),'-','') DESC
             LIMIT ?
            """,
            (sid, cap, max(3, int(n))),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    out: List[float] = []
    for (v,) in reversed(rows or []):
        try:
            out.append(float(v or 0))
        except (TypeError, ValueError):
            out.append(0.0)
    return out


def _vol_support_low(rows: Sequence[Tuple[str, float, float, float, float]]) -> Optional[float]:
    """近窗爆量區下緣（最大量那根的低）。"""
    if len(rows) < 10:
        return None
    window = rows[-40:] if len(rows) >= 40 else rows
    best = max(window, key=lambda x: x[4])
    try:
        return float(best[2])
    except (TypeError, ValueError):
        return None


_THEME_FUNNEL_N = 25


def _wave_bonus(
    rows: Sequence[Tuple[str, float, float, float, float]], st: Dict[str, Any]
) -> Tuple[float, str]:
    """統一 elliott_wave_engine 口徑；失敗退回量價代理。個股不發明 5／9。"""
    vs20 = float(st.get("vs20") or 0.0)
    volr = float(st.get("volr") or 0.0)
    tag = ""
    bonus = 0.0
    try:
        from elliott_wave_engine import analyze_wave_structure, ohlcv_from_rows

        # _bars 形狀：(date, high, low, close, volume)
        recs = []
        for r in list(rows)[-120:]:
            if len(r) < 5:
                continue
            h, lo, c, v = float(r[1]), float(r[2]), float(r[3]), float(r[4] or 0)
            o = c  # 無開盤欄時用收代替
            recs.append(
                {"date": r[0], "open": o, "high": h, "low": lo, "close": c, "volume": max(v, 1.0)}
            )
        if len(recs) >= 40:
            res = analyze_wave_structure(ohlcv_from_rows(recs))
            mode = str(getattr(res, "mode", "") or "")
            report = str(getattr(res, "detailed_report_text", "") or "")
            active = list(getattr(res, "active_sub_pivots", None) or [])
            micro = str(active[-1][0]) if active else ""
            if mode == "MAJOR_WAVE2_PULLBACK":
                bonus, tag = 18.0, "大浪(II)回測承接"
            elif mode == "IMPULSE_BULL":
                if "第 4" in report or "Wave 4" in report or "4-c" in micro or "4-a" in micro:
                    label = f"第4浪縮量蓄勢({micro})" if micro else "第4浪縮量蓄勢"
                    bonus, tag = 16.0, label
                elif "第 2" in report or "Wave 2" in report:
                    label = f"第2浪回測止跌({micro})" if micro else "第2浪回測止跌"
                    bonus, tag = 18.0, label
                else:
                    bonus, tag = 10.0, "推動浪結構觀察"
            elif mode == "FALLBACK_FIB_BOX" and -15.0 <= vs20 <= -2.0:
                bonus, tag = 6.0, "箱型蓄勢區"
    except Exception:
        pass
    if not tag:
        if -25.0 <= vs20 <= -8.0 and volr <= 1.5:
            bonus, tag = 14.0, "深回測蓄勢（第2浪量價代理）"
        elif -12.0 <= vs20 <= -2.0 and volr <= 1.25:
            bonus, tag = 12.0, "第4浪縮量蓄勢代理"
        elif -15.0 <= vs20 <= -2.0:
            bonus, tag = 6.0, "蓄勢區"
    return bonus, tag


def _static_funnel_key(meta: Dict[str, Any], db_path: str, cap: str) -> Tuple:
    """靜態快篩鍵：純度 A/B、股本≤10億、距20高空間、量比（不抓盤中）。"""
    sid = str(meta.get("stock_id") or "")
    purity = str(meta.get("purity_grade") or "").upper()
    cap_b = _capital_billion(meta.get("capital_twd"))
    rows = _bars(db_path, sid, cap) if sid else []
    st = _stats(rows) if rows else None
    vs20 = float(st["vs20"]) if st and st.get("vs20") is not None else 0.0
    volr = float(st["volr"]) if st and st.get("volr") is not None else 0.0
    score = 0.0
    score += 30.0 if purity == "A" else (18.0 if purity == "B" else 0.0)
    if cap_b is not None and cap_b <= _SCOUT_MAX_CAPITAL_B:
        score += 20.0 - min(cap_b, 10.0)
    if -25.0 <= vs20 <= -2.0:
        score += 15.0 + min(10.0, abs(vs20) * 0.3)
    elif -2.0 < vs20 <= 0:
        score += 6.0
    if 0.8 <= volr <= 3.0:
        score += 8.0
    return (-score, 0 if purity == "A" else 1, cap_b if cap_b is not None else 1e18, sid)


def _batch_live_quotes(db_path: str, sids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """盤中批次抓即時報價；失敗略過單檔。"""
    out: Dict[str, Dict[str, Any]] = {}
    ids = [str(s).strip() for s in sids if str(s).strip()]
    if not ids:
        return out
    try:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        from live_quote import fetch_lookup_quote
        from trading_calendar import is_tw_equity_session

        if not is_tw_equity_session():
            return out
    except Exception:
        return out

    def _one(sid: str):
        try:
            return sid, fetch_lookup_quote(sid, db_path=db_path)
        except Exception:
            return sid, None

    try:
        with ThreadPoolExecutor(max_workers=min(8, len(ids))) as ex:
            futs = [ex.submit(_one, s) for s in ids]
            for fut in as_completed(futs, timeout=1.6):
                try:
                    sid, q = fut.result()
                    if isinstance(q, dict) and float(q.get("close") or 0) > 0:
                        out[sid] = q
                except Exception:
                    continue
    except Exception:
        pass
    return out


def _apply_live_to_rows(
    rows: List[Tuple[str, float, float, float, float]],
    quote: Optional[Dict[str, Any]],
) -> List[Tuple[str, float, float, float, float]]:
    """末端 K 疊盤中報價。_bars：(date, high, low, close, volume)。"""
    if not rows or not isinstance(quote, dict):
        return rows
    try:
        c = float(quote.get("close") or quote.get("last") or 0)
        h = float(quote.get("high") or max(float(rows[-1][1]), c))
        lo = float(quote.get("low") or min(float(rows[-1][2]), c))
        v = float(quote.get("volume") or quote.get("vol") or rows[-1][4] or 0)
    except (TypeError, ValueError):
        return rows
    if c <= 0:
        return rows
    h = max(h, c)
    lo = min(lo, c) if min(lo, c) > 0 else min(h, c)
    day = _ymd(quote.get("date") or "") or _taipei_today_ymd() or _ymd(rows[-1][0])
    out = list(rows)
    # 盤中官方柱停在昨日：即時價是今天新的一根，不准蓋掉昨日官方柱
    if day > _ymd(rows[-1][0]):
        out.append((day, h, lo, c, v))
    else:
        out[-1] = (day, h, lo, c, v)
    return out


def _taipei_today_ymd() -> str:
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Asia/Taipei")).strftime("%Y%m%d")
    except Exception:
        return ""


def _px_basis(quote: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    """報價基準：('live', 'HH:MM:SS') 或 ('official', '')。"""
    if isinstance(quote, dict):
        try:
            if float(quote.get("close") or quote.get("last") or 0) > 0:
                return "live", str(quote.get("update_time") or quote.get("_live_time") or "")
        except (TypeError, ValueError):
            pass
    return "official", ""


def _session_elapsed_frac(now: Optional[datetime] = None) -> float:
    """台股盤中已過比例（09:00～13:30 台北）；盤外回 1.0。"""
    try:
        from zoneinfo import ZoneInfo

        t = now or datetime.now(ZoneInfo("Asia/Taipei"))
        mins = (t.hour * 60 + t.minute) - 9 * 60
    except Exception:
        return 1.0
    if mins <= 0 or mins >= 270:
        return 1.0
    return max(0.1, mins / 270.0)


def _live_est_volr(st: Dict[str, Any], quote: Optional[Dict[str, Any]]) -> Optional[float]:
    """盤中預估量比：報價自帶 est_volr 優先；否則已成交量比÷盤中已過比例。"""
    if not isinstance(quote, dict):
        return None
    try:
        if quote.get("est_volr") is not None:
            return float(quote["est_volr"])
        raw = float((st or {}).get("volr") or 0.0)
    except (TypeError, ValueError):
        return None
    if raw <= 0:
        return None
    return raw / _session_elapsed_frac()


def _live_ignite_adjust(
    st: Dict[str, Any], quote: Optional[Dict[str, Any]]
) -> Tuple[float, str]:
    """盤中剛點火加分／漲停或翻黑扣分。理由帶漲幅與預估量比。"""
    if not isinstance(quote, dict) or not st:
        return 0.0, ""
    try:
        chg = quote.get("change_pct")
        if chg is None:
            prev = float(st.get("close") or 0)
            last = float(quote.get("close") or 0)
            y = float(quote.get("y_close") or quote.get("yesterday") or 0)
            if y > 0 and last > 0:
                chg = (last / y - 1.0) * 100.0
            elif prev > 0 and last > 0:
                chg = (last / prev - 1.0) * 100.0
        chg = float(chg) if chg is not None else None
    except (TypeError, ValueError):
        chg = None
    if chg is None:
        return 0.0, ""
    est = _live_est_volr(st, quote)
    volr = float(est if est is not None else (st.get("volr") or 0.0))
    vtxt = f"估量比{volr:.1f}倍"
    if chg >= 9.5:
        return -8.0, f"盤中漲停鎖死扣分（{chg:+.1f}%｜{vtxt}，追不到）"
    if chg < 0:
        return -5.0, f"盤中翻黑扣分（{chg:+.1f}%）"
    if 1.5 <= chg <= 6.5 and volr >= 1.3:
        return 8.0, f"盤中剛點火（{chg:+.1f}%｜{vtxt}）"
    return 0.0, ""


def _score_theme_member(
    db_path: str,
    meta: Dict[str, Any],
    *,
    cap: str,
    live_quote: Optional[Dict[str, Any]] = None,
    chip_cap: str = "",
) -> Dict[str, Any]:
    sid = str(meta.get("stock_id") or "")
    rows = _bars(db_path, sid, cap)
    if live_quote:
        rows = _apply_live_to_rows(rows, live_quote)
    st = _stats(rows) if rows else None
    purity = str(meta.get("purity_grade") or "").upper()
    cap_b = _capital_billion(meta.get("capital_twd"))
    bucket = _theme_bucket(meta)

    s_purity = 22.0 if purity == "A" else (14.0 if purity == "B" else 6.0)
    if bucket == "scout" and cap_b is not None:
        s_purity += 3.0 if cap_b <= 5.0 else 1.5
    s_purity = min(25.0, s_purity)

    s_flow = 8.0
    volr = float(st["volr"]) if st else 0.0
    if live_quote and st:
        est = _live_est_volr(st, live_quote)
        if est is not None:
            volr = est
    if 1.2 <= volr <= 3.0:
        s_flow += 12.0
    elif 0.8 <= volr < 1.2:
        s_flow += 6.0
    elif volr > 5.0:
        s_flow -= 4.0
    elif volr < 0.5:
        s_flow -= 2.0
    nets = _inst_nets(db_path, sid, chip_cap or cap, n=5)
    if len(nets) >= 3:
        recent = nets[-3:]
        if sum(recent) > 0 and recent[-1] >= recent[0]:
            s_flow += 10.0
        elif sum(recent) > 0:
            s_flow += 5.0
        elif sum(recent) < 0:
            s_flow -= 3.0
    ignite_adj, ignite_tag = _live_ignite_adjust(st or {}, live_quote)
    s_flow += ignite_adj
    s_flow = max(0.0, min(30.0, s_flow))

    s_space = 8.0
    vs20 = float(st["vs20"]) if st else 0.0
    if -15.0 <= vs20 <= -2.0:
        s_space += 14.0
    elif -25.0 <= vs20 < -15.0:
        s_space += 8.0
    elif -2.0 < vs20 <= 0.0:
        s_space += 6.0
    elif vs20 > 5.0:
        s_space -= 4.0
    s_space = max(0.0, min(25.0, s_space))

    s_def = 4.0
    support = _vol_support_low(rows) if rows else None
    close = float(st["close"]) if st else None
    if support is not None and close is not None and close >= support:
        s_def += 8.0
    wave_bonus, wave_tag = _wave_bonus(rows, st or {}) if rows and st else (0.0, "")
    s_def += min(8.0, wave_bonus * 0.45)
    s_def = max(0.0, min(20.0, s_def))

    total = round(s_purity + s_flow + s_space + s_def, 1)
    bits: List[str] = [f"純度{purity or '?'}"]
    if cap_b is not None:
        bits.append(f"股本{cap_b:.1f}億")
    if support is not None and close is not None and close >= support:
        bits.append(f"站穩爆量撐{_px(support)}")
    if wave_tag:
        bits.append(wave_tag)
    elif -15.0 <= vs20 <= -2.0:
        bits.append("蓄勢距20高有空間")
    if ignite_tag:
        bits.append(ignite_tag)
    reason = "｜".join(bits)

    px = close if close is not None else meta.get("latest_close")
    basis, basis_time = _px_basis(live_quote) if st else ("official", "")
    return {
        "sid": sid,
        "name": str(meta.get("name") or ""),
        "purity": purity,
        "bucket": bucket,
        "score": total,
        "close": px,
        "px_basis": basis,
        "px_time": basis_time,
        "vs20": vs20 if st else None,
        "vs20_close": (st.get("vs20_close") if st else None),
        "volr": volr if st else None,
        "support": support,
        "capital_billion": cap_b,
        "market_cap_billion": meta.get("market_cap_billion"),
        "reason": reason,
        "held": False,
    }


def _resolve_theme_for_scan(db_path: str, query_or_concept: str) -> Optional[Dict[str, Any]]:
    from theme_consensus import resolve_concept_theme
    from theme_taxonomy import TAG_CONCEPT, _connect

    raw = str(query_or_concept or "").strip()
    if not raw:
        return None
    up = raw.upper().replace(" ", "").replace("-", "_")
    if up.startswith("CONCEPT_"):
        try:
            from theme_concepts import ensure_concept_tags

            ensure_concept_tags(db_path)
            conn = _connect(db_path)
            try:
                row = conn.execute(
                    """
                    SELECT tag_id, concept_code, sub_sector AS concept_name
                      FROM taxonomy_tags
                     WHERE tag_type=? AND concept_code=?
                    """,
                    (TAG_CONCEPT, up),
                ).fetchone()
            finally:
                conn.close()
            if row:
                return {
                    "tag_id": int(row["tag_id"]),
                    "concept_code": str(row["concept_code"] or ""),
                    "concept_name": str(row["concept_name"] or ""),
                }
        except Exception:
            pass
    return resolve_concept_theme(db_path, raw)


def _trigger_status(
    db_path: str,
    sid: str,
    cap: str,
    live_quote: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """觸發股當日強弱（對照用）。報價基準與火車頭對照同一套（盤中疊同一筆即時價）。"""
    sid = str(sid or "").strip()
    out: Dict[str, Any] = {
        "sid": sid,
        "name": "",
        "close": None,
        "chg1d": None,
        "vs20": None,
        "px_basis": "official",
        "px_time": "",
    }
    if not sid:
        return out
    rows = _bars(db_path, sid, cap)
    if rows and live_quote:
        rows = _apply_live_to_rows(rows, live_quote)
        out["px_basis"], out["px_time"] = _px_basis(live_quote)
    st = _stats(rows) if rows else None
    name = ""
    try:
        conn = sqlite3.connect(db_path, timeout=8.0)
        try:
            r = conn.execute(
                "SELECT name FROM stocks WHERE stock_id=?", (sid,)
            ).fetchone()
            if r:
                name = str(r[0] or "")
            if not name:
                r2 = conn.execute(
                    "SELECT stock_name FROM daily_quotes WHERE stock_id=? "
                    "ORDER BY REPLACE(CAST(date AS TEXT),'-','') DESC LIMIT 1",
                    (sid,),
                ).fetchone()
                if r2:
                    name = str(r2[0] or "")
        finally:
            conn.close()
    except Exception:
        name = ""
    out["name"] = name
    if st:
        out["close"] = st.get("close")
        out["vs20"] = st.get("vs20")
        out["vs20_close"] = st.get("vs20_close")
    if rows and len(rows) >= 2:
        try:
            prev, last = float(rows[-2][3]), float(rows[-1][3])
            if prev:
                out["chg1d"] = (last / prev - 1.0) * 100.0
        except (TypeError, ValueError, ZeroDivisionError):
            pass
    return out


def dongzhu_theme_scan(
    db_path: str,
    query_or_concept: str,
    *,
    trigger_sid: str = "",
    held_sids: Sequence[str] = (),
) -> Dict[str, Any]:
    """族群名／CONCEPT 代碼 → 續漲機率排序；可帶 trigger_sid 以股帶族（觀察用，非買訊）。"""
    from theme_consensus import concept_members_with_meta

    held = {str(x) for x in (held_sids or ()) if str(x)}
    trig = str(trigger_sid or "").strip()
    theme = _resolve_theme_for_scan(db_path, query_or_concept)
    empty = {
        "ok": False,
        "query": str(query_or_concept or ""),
        "theme": theme,
        "trigger_sid": trig,
        "trigger": {},
        "member_n": 0,
        "leader_refs": [],
        "scout_picks": [],
        "scored_n": 0,
        "cap": "",
        "note": "找不到對應的 CONCEPT 族群。",
    }
    if not theme:
        return empty
    members = concept_members_with_meta(db_path, str(theme.get("concept_code") or ""))
    # 價格柱走最新官方收；法人另用 chip_cap，避免法人晚到拖住收盤基準
    try:
        cap = _cap(db_path) or ""
        chip_cap = _chip_cap(db_path, cap) if cap else ""
    except Exception:
        cap, chip_cap = "", ""

    scored: List[Dict[str, Any]] = []
    # 兩段式快篩：大型族群（>25）先靜態前 25，再只對這批＋觸發／火車頭跑細微波＋盤中報價
    funnel_applied = False
    if len(members) > _THEME_FUNNEL_N:
        ranked_meta = sorted(
            members, key=lambda m: _static_funnel_key(m, db_path, cap)
        )[:_THEME_FUNNEL_N]
        funnel_applied = True
    else:
        ranked_meta = sorted(
            members,
            key=lambda m: (
                0 if str(m.get("stock_id") or "") == trig else 1,
                0 if str(m.get("purity_grade") or "").upper() == "A" else 1,
                _capital_billion(m.get("capital_twd")) is None,
                _capital_billion(m.get("capital_twd")) or 1e18,
                str(m.get("stock_id") or ""),
            ),
        )

    # 火車頭對照候選（大市值／高價）即使沒進漏斗也帶 1～2 檔
    leader_metas = [m for m in members if _theme_bucket(m) == "leader"]
    leader_metas = sorted(
        leader_metas,
        key=lambda m: (
            -(float(m.get("market_cap_billion") or 0) or 0),
            str(m.get("stock_id") or ""),
        ),
    )[:2]
    by_sid = {str(m.get("stock_id") or ""): m for m in ranked_meta}
    for lm in leader_metas:
        sid_l = str(lm.get("stock_id") or "")
        if sid_l and sid_l not in by_sid:
            ranked_meta.append(lm)
            by_sid[sid_l] = lm

    have_trig = any(str(m.get("stock_id") or "") == trig for m in ranked_meta)
    if trig and not have_trig:
        try:
            conn = sqlite3.connect(db_path, timeout=8.0)
            try:
                r = conn.execute(
                    "SELECT stock_id, name, market, capital_twd, latest_close, market_cap_billion "
                    "FROM stocks WHERE stock_id=?",
                    (trig,),
                ).fetchone()
            finally:
                conn.close()
            if r:
                ranked_meta.insert(
                    0,
                    {
                        "stock_id": trig,
                        "name": str(r[1] or ""),
                        "market": str(r[2] or ""),
                        "purity_grade": "A",
                        "capital_twd": r[3],
                        "latest_close": r[4],
                        "market_cap_billion": r[5],
                        "rationale": "trigger",
                    },
                )
        except Exception:
            pass

    live_map = _batch_live_quotes(
        db_path, [str(m.get("stock_id") or "") for m in ranked_meta] + ([trig] if trig else [])
    )

    for meta in ranked_meta:
        try:
            sid_m = str(meta.get("stock_id") or "")
            row = _score_theme_member(
                db_path, meta, cap=cap, live_quote=live_map.get(sid_m), chip_cap=chip_cap
            )
        except Exception:
            continue
        row["held"] = row["sid"] in held
        row["is_trigger"] = row["sid"] == trig
        scored.append(row)

    leaders = [x for x in scored if x.get("bucket") == "leader"]
    scouts = [x for x in scored if x.get("bucket") == "scout"]
    # 無權值／火車頭混入奇兵；觸發股也不進奇兵榜
    scouts = [
        x
        for x in scouts
        if x.get("sid") != trig
        and (x.get("capital_billion") is None or float(x["capital_billion"]) <= _SCOUT_MAX_CAPITAL_B)
        and (
            x.get("capital_billion") is None
            or float(x.get("capital_billion") or 0) * 1e8 <= 1e9 + 1e-6
            or float(x["capital_billion"]) <= _SCOUT_MAX_CAPITAL_B
        )
        and not (
            x.get("market_cap_billion") is not None
            and float(x["market_cap_billion"]) >= _LEADER_MIN_MCAP_B
        )
        and not (
            x.get("close") is not None and float(x["close"]) >= _LEADER_MIN_PRICE
        )
    ]
    def _broke_defense(row: Dict[str, Any]) -> bool:
        try:
            return float(row.get("close")) < float(row.get("support"))
        except (TypeError, ValueError):
            return False

    leaders.sort(key=lambda x: (-float(x.get("score") or 0), x.get("sid") or ""))
    # 未破守優先；破守仍留在榜上，但權重放後面
    scouts.sort(
        key=lambda x: (
            1 if _broke_defense(x) else 0,
            -float(x.get("score") or 0),
            x.get("sid") or "",
        )
    )

    # 資料列仍把觸發股放在火車頭首位（既有排序）；畫面上的標竿對照另排除它
    trigger_row = next((x for x in scored if x.get("sid") == trig), None)
    if trigger_row:
        leaders = [trigger_row] + [x for x in leaders if x.get("sid") != trig]
    leaders = leaders[:2]

    trigger = (
        _trigger_status(db_path, trig, cap, live_quote=live_map.get(trig)) if trig else {}
    )
    if trigger_row:
        trigger["score"] = trigger_row.get("score")
        trigger["reason"] = trigger_row.get("reason")
        # 同畫面同一檔只准一個價：觸發區與火車頭對照同吃 trigger_row 那套柱
        for k in ("close", "vs20", "px_basis", "px_time"):
            if trigger_row.get(k) is not None:
                trigger[k] = trigger_row.get(k)
        if not trigger.get("name"):
            trigger["name"] = trigger_row.get("name") or ""

    shown = [trigger] if trigger else []
    shown += list(leaders) + list(scouts[:5])
    live_times = sorted(
        str(x.get("px_time") or "") for x in shown if x.get("px_basis") == "live"
    )
    px_basis = "live" if any(x.get("px_basis") == "live" for x in shown) else "official"
    if px_basis == "live" and any(
        x.get("px_basis") != "live" and x.get("close") is not None for x in shown
    ):
        px_basis = "mixed"

    out = {
        "ok": True,
        "query": str(query_or_concept or ""),
        "theme": theme,
        "trigger_sid": trig,
        "trigger": trigger,
        "member_n": len(members),
        "scored_n": len(scored),
        "funnel_n": _THEME_FUNNEL_N if funnel_applied else len(members),
        "funnel_applied": funnel_applied,
        "leader_refs": leaders,
        "scout_picks": scouts[:5],
        "cap": cap,
        "chip_cap": chip_cap,
        "px_basis": px_basis,
        "px_time": live_times[-1] if live_times else "",
        "note": "續漲機率僅作強弱排序，不作保證；切入仍認黃金買點／量價條件。",
        "source": "theme_radar",
    }
    try:
        from dongzhu_tape import record_theme_radar_picks

        record_theme_radar_picks(db_path, out)
    except Exception:
        pass
    return out


def dongzhu_theme_page(
    db_path: str,
    data: Dict[str, Any],
    *,
    held_sids: Sequence[str] = (),
) -> str:
    """洞燭主題／連動續漲雷達 Telegram HTML。"""
    from tg_layout import join_dashed

    _ = db_path
    _ = held_sids
    theme = (data or {}).get("theme") or {}
    name = str(theme.get("concept_name") or theme.get("concept_code") or "未知族群")
    n = int((data or {}).get("member_n") or 0)
    trigger = (data or {}).get("trigger") or {}
    trig_sid = str((data or {}).get("trigger_sid") or trigger.get("sid") or "").strip()
    if trig_sid:
        tname = str(trigger.get("name") or "")
        title = (
            f"<b>洞燭先機・連動主題雷達</b>｜由 {_esc(trig_sid)}"
            f"{(' ' + _esc(tname)) if tname else ''} 連動「{_esc(name)}」"
        )
    else:
        title = f"<b>洞燭先機・主題續漲雷達</b>｜{_esc(name)}（共 {n} 檔 A/B 純度）"
    blocks: List[str] = [_blk(title, _esc("觀察排序・非買訊"))]
    if trig_sid and n:
        blocks[0] = _blk(title, _esc(f"同族 A/B 純度共 {n} 檔"), _esc("觀察排序・非買訊"))
    inter_note = str((data or {}).get("intersection_note") or "").strip()
    if inter_note:
        blocks.append(_blk(_esc(inter_note)))
    cap = str((data or {}).get("cap") or "")
    basis = str((data or {}).get("px_basis") or "official")
    if basis in ("live", "mixed"):
        t = str((data or {}).get("px_time") or "").strip()
        head = f"價＝盤中即時{(' ' + t) if t else ''}（標「現」）"
        if basis == "mixed":
            head += "；沒取到即時的標「收」＝官方收"
        lines = [_esc(head)]
        if cap:
            lines.append(_esc(f"官方柱基準 {_day_zh(cap)}"))
        blocks.append(_blk(*lines))
    elif cap:
        blocks.append(_blk(_esc(f"官方柱基準 {_day_zh(cap)}")))

    def _px_tag(x: Dict[str, Any]) -> str:
        return "現" if str(x.get("px_basis") or "") == "live" else "收"

    if trig_sid and trigger:
        tbits = [f"{_esc(trig_sid)} {_esc(str(trigger.get('name') or ''))}".strip()]
        if trigger.get("close") is not None:
            tbits.append(f"{_px_tag(trigger)}{_esc(_px(float(trigger['close'])))}")
        from market_face import glue_pct

        if trigger.get("chg1d") is not None:
            tbits.append(glue_pct(f"日{_esc(_pct(float(trigger['chg1d'])))}"))
        shown_vs = trigger.get("vs20_close")
        if shown_vs is None:
            shown_vs = trigger.get("vs20")
        if shown_vs is not None:
            tbits.append(glue_pct(f"距20高{_esc(_pct(float(shown_vs)))}"))
        if trigger.get("score") is not None:
            tbits.append(f"分{float(trigger['score']):.0f}")
        blocks.append(
            _blk(
                "<b>觸發火車頭</b>（對照用・非買訊）",
                "　".join(tbits),
                _esc(str(trigger.get("reason") or "")),
            )
        )

    leaders = [
        x for x in list((data or {}).get("leader_refs") or [])
        if str(x.get("sid") or "") != trig_sid and not x.get("is_trigger")
    ]
    if leaders:
        rows: List[str] = []
        for i, x in enumerate(leaders, 1):
            px = x.get("close")
            vs = x.get("vs20_close")
            if vs is None:
                vs = x.get("vs20")
            mark = "★觸發　" if x.get("is_trigger") or str(x.get("sid") or "") == trig_sid else ""
            bits = [
                f"{i}. {mark}{_esc(str(x.get('sid') or ''))} {_esc(str(x.get('name') or ''))}",
                f"分{float(x.get('score') or 0):.0f}",
            ]
            if px is not None:
                bits.append(f"{_px_tag(x)}{_esc(_px(float(px)))}")
            if vs is not None:
                from market_face import glue_pct

                bits.append(glue_pct(f"距20高{_esc(_pct(float(vs)))}"))
            rows.append("　".join(bits))
            if x.get("reason"):
                rows.append(_esc(f"　{x['reason']}"))
        blocks.append(_blk("<b>同族強勢標竿對照</b>（不含觸發股）", *rows))
    else:
        blocks.append(_blk("<b>同族強勢標竿對照</b>", _esc("此族群暫無其他高價／大市值對照檔")))

    scouts = list((data or {}).get("scout_picks") or [])

    def _broke_def(row: Dict[str, Any]) -> bool:
        try:
            return float(row.get("close")) < float(row.get("support"))
        except (TypeError, ValueError):
            return False

    scouts.sort(
        key=lambda x: (
            1 if _broke_def(x) else 0,
            -float(x.get("score") or 0),
            str(x.get("sid") or ""),
        )
    )
    if scouts:
        rows = []
        for i, x in enumerate(scouts, 1):
            px = x.get("close")
            vs = x.get("vs20_close")
            if vs is None:
                vs = x.get("vs20")
            sup = x.get("support")
            line = [
                f"<b>{i}. {_esc(str(x.get('sid') or ''))} {_esc(str(x.get('name') or ''))}</b>",
                f"分{float(x.get('score') or 0):.0f}",
            ]
            if px is not None:
                line.append(f"{_px_tag(x)}{_esc(_px(float(px)))}")
            from market_face import glue_pct

            if vs is not None:
                line.append(glue_pct(f"距20高{_esc(_pct(float(vs)))}"))
            if sup is not None:
                line.append(f"守{_esc(_px(float(sup)))}")
            try:
                if px is not None and sup is not None and float(px) < float(sup):
                    line.append("⚠️已破守")
            except (TypeError, ValueError):
                pass
            rows.append("　".join(line))
            if x.get("reason"):
                rows.append(_esc(f"　{x['reason']}"))
        blocks.append(
            _blk(
                "<b>Top5 奇兵續漲評分</b>",
                *rows,
                _esc(str((data or {}).get("note") or "切入仍認黃金買點")),
            )
        )
    else:
        blocks.append(
            _blk(
                "<b>Top5 奇兵續漲評分</b>",
                _esc("此族群暫無股本≤10億且通過純度A/B的奇兵候選"),
                _esc(str((data or {}).get("note") or "")),
            )
        )
    return join_dashed(*blocks)
