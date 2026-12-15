"""台股收盤基準日：跳過週末；國定假日／北市停班見 tw_holidays。"""
from __future__ import annotations

import threading
from datetime import datetime, time as dt_time, timedelta
from typing import Dict, Optional, Tuple
from zoneinfo import ZoneInfo

TAIPEI = ZoneInfo("Asia/Taipei")

_WEEKDAY_ZH = "一二三四五六日"

# 開市日序列：同區間重問很多次（壓撐名單／對齊），記住結果。
_OPEN_DAYS_LOCK = threading.Lock()
_OPEN_DAYS_CACHE: Dict[Tuple[str, str], list] = {}
_OPEN_DAYS_CACHE_MAX = 256


def clear_tw_open_days_cache() -> None:
    with _OPEN_DAYS_LOCK:
        _OPEN_DAYS_CACHE.clear()


def is_tw_market_holiday(ymd: str) -> bool:
    """平日國定假／補假／僅結算／北市停班。週末請用 weekday，不走這份表。"""
    s = normalize_ymd(ymd)
    if len(s) != 8:
        return False
    try:
        datetime.strptime(s, "%Y%m%d")
    except ValueError:
        return False
    from tw_holidays import lookup_tw_session

    return lookup_tw_session(s)["kind"] == "full_close"


def is_tw_open_calendar_day(ymd: str) -> bool:
    """週一～五且不是國定休市／北市停班。"""
    return is_trading_weekday(ymd) and not is_tw_market_holiday(ymd)


def normalize_ymd(val) -> str:
    return str(val or "").replace("-", "").strip()[:8]


def is_trading_weekday(ymd: str) -> bool:
    """週六日一定不是台股開盤日（其餘靠庫裡有無完整收盤判斷）。"""
    s = normalize_ymd(ymd)
    if len(s) != 8:
        return False
    try:
        return datetime.strptime(s, "%Y%m%d").weekday() < 5
    except ValueError:
        return False


def last_weekday_on_or_before(ymd: str) -> str:
    """往回跳過週六日，停在最近一個週一～五的日曆日。"""
    d = datetime.strptime(normalize_ymd(ymd), "%Y%m%d")
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.strftime("%Y%m%d")


def last_open_calendar_day_on_or_before(ymd: str) -> str:
    """往回跳過週末與台股休市（年曆／北市停班）。"""
    d = datetime.strptime(normalize_ymd(ymd), "%Y%m%d")
    for _ in range(20):
        s = d.strftime("%Y%m%d")
        if is_trading_weekday(s) and not is_tw_market_holiday(s):
            return s
        d -= timedelta(days=1)
    return d.strftime("%Y%m%d")


def next_open_calendar_day_after(ymd: str) -> str:
    """嚴格晚於 ymd 的下一個台股開市日（跳過週末／國定休市）。"""
    d = datetime.strptime(normalize_ymd(ymd), "%Y%m%d") + timedelta(days=1)
    for _ in range(20):
        s = d.strftime("%Y%m%d")
        if is_trading_weekday(s) and not is_tw_market_holiday(s):
            return s
        d += timedelta(days=1)
    return d.strftime("%Y%m%d")


def futures_night_date_cap(now=None) -> str:
    """期貨夜盤官方 date 上限（台北）。

    歷史／OpenAPI 的盤後 date＝夜盤結束後的日曆日（平日）或下一開市日（週末夜盤）。
    05:00 後才認「今晨結束的夜盤」可齊；05:00 前仍停在昨日標籤。

    週末／休市牆鐘：週五夜官方標在「下一開市日」（例週一）。若 cap 停在六／日，
    會把已齊的週五夜整列擋掉（話筒末K／戳吃到更舊崩盤夜）。休市日 cap 提到下一開市日。
    """
    from config import taipei_now

    now = now or taipei_now()
    if getattr(now, "tzinfo", None) is None:
        now = now.replace(tzinfo=TAIPEI)
    else:
        now = now.astimezone(TAIPEI)
    if int(now.hour) >= 5:
        raw = now.strftime("%Y%m%d")
    else:
        raw = (now - timedelta(days=1)).strftime("%Y%m%d")
    if is_tw_open_calendar_day(raw):
        return raw
    # 六日／國定：已完成的週五夜標在下一開市日
    return next_open_calendar_day_after(last_open_calendar_day_on_or_before(raw))


def futures_night_query_ceiling(cash_as_of: Optional[str] = None, now=None) -> str:
    """夜盤查詢上限：現況窗可讀到牆鐘已完成的夜盤標籤；歷史 as_of 不往後漂。

    期貨夜盤官方 date 常＝下一開市日（平日隔晨／週末→週一）。早報現金 as_of 仍是
    昨收時，必須讀得到「今晨結束」那根。距離牆鐘太遠的歷史查詢維持 date<=cash，
    避免回測／單測被活檔夜盤蓋掉。
    """
    wall = futures_night_date_cap(now)
    cash = normalize_ymd(cash_as_of)
    if len(cash) != 8:
        return wall
    try:
        wall_dt = datetime.strptime(wall, "%Y%m%d")
        cash_dt = datetime.strptime(cash, "%Y%m%d")
    except ValueError:
        return wall
    # 5 曆日：涵蓋週五→週一＋現金 as_of 略落後一天的補齊窗。
    if 0 <= (wall_dt - cash_dt).days <= 5:
        return wall
    return cash if cash <= wall else wall


def fuse_end_trading_date(now=None) -> str:
    """16:30 前不算今天；結果必為可開市的週一～五。"""
    from config import taipei_now

    now = now or taipei_now()
    cutoff = now.replace(hour=16, minute=30, second=0, microsecond=0)
    if now >= cutoff:
        raw = now.strftime("%Y%m%d")
    else:
        raw = (now - timedelta(days=1)).strftime("%Y%m%d")
    return last_open_calendar_day_on_or_before(raw)


def format_trading_date_zh(ymd: str) -> str:
    """20260828 → 2026/08/28（五）"""
    s = normalize_ymd(ymd)
    if len(s) != 8:
        return str(ymd or "")
    try:
        d = datetime.strptime(s, "%Y%m%d")
    except ValueError:
        return s
    wd = _WEEKDAY_ZH[d.weekday()]
    return f"{s[:4]}/{s[4:6]}/{s[6:8]}（{wd}）"


def taipei_calendar_ymd(now=None) -> str:
    """這則海選／早報的日曆日：現在打開的那一天，不是庫內上一根收盤。"""
    dt = now
    if dt is None:
        try:
            from config import taipei_now

            dt = taipei_now()
        except Exception:
            dt = datetime.now(TAIPEI)
    if getattr(dt, "tzinfo", None) is None:
        dt = dt.replace(tzinfo=TAIPEI)
    else:
        dt = dt.astimezone(TAIPEI)
    return dt.strftime("%Y%m%d")


def format_md_weekday(ymd: str) -> str:
    """20260909 → 9/9（三）。籌碼表頭用短日期＋星期。"""
    s = normalize_ymd(ymd)
    if len(s) != 8:
        return str(ymd or "")
    try:
        d = datetime.strptime(s, "%Y%m%d")
    except ValueError:
        return s
    wd = _WEEKDAY_ZH[d.weekday()]
    return f"{int(s[4:6])}/{int(s[6:8])}（{wd}）"


def resolve_screen_as_of(db_path: str, now=None) -> Optional[str]:
    """
    海選／盤後顯示基準日：
    1. 庫裡最近一個上市＋上櫃都齊的日期
    2. 不得晚於 fuse_end_trading_date
    3. 不得是週六日（庫裡若有殘留假資料也跳過）
    國定假日、颱風停市：官方無收盤 → 庫裡不會齊 → 自動往前找。
    """
    if not db_path:
        # 無庫＝無完整日；不准用 fuse 日曆日冒充齊庫 as_of
        return None
    try:
        from import_health import latest_complete_quote_date

        complete = latest_complete_quote_date(db_path, now=now)
        if complete:
            return complete
    except Exception:
        pass
    # 無齊庫日＝空；不准退回 fuse 日曆日（急殺／半套會蓋錯海選基準）
    return None


def morning_screen_pipeline_key(db_path: str, now=None) -> str:
    """早上海選 pipeline_runs 鍵：用 06:35 當下的基準日，避免盤後 fuse 後誤查 screen-{今日}。"""
    from config import taipei_now

    ref = now or taipei_now()
    morning = ref.replace(hour=6, minute=35, second=0, microsecond=0)
    as_of = resolve_screen_as_of(db_path, now=morning)
    return f"screen-{as_of or 'none'}"


def is_official_daily_bar(ymd: str, *, now=None, emerging: bool = False) -> bool:
    """這根日 K 算不算已收官方柱。上市櫃當天 13:30 前、興櫃 15:00 前不算官方收。

    飆大 tape／對質共用：盤中未收不當官方收。
    """
    day = normalize_ymd(ymd)
    if len(day) != 8 or not day.isdigit():
        return False
    from config import taipei_now

    stamp = now or taipei_now()
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=TAIPEI)
    else:
        stamp = stamp.astimezone(TAIPEI)
    today = stamp.strftime("%Y%m%d")
    if day < today:
        return True
    if day > today:
        return False
    close_hm = (15, 0) if emerging else (13, 30)
    return (stamp.hour, stamp.minute) >= close_hm


def is_tw_equity_session(now=None) -> bool:
    """台股現股連續撮合：交易日 09:00–13:30。國定假日平日不當盤中。"""
    from config import taipei_now

    now = now or taipei_now()
    if now.weekday() >= 5:
        return False
    if is_tw_market_holiday(now.strftime("%Y%m%d")):
        return False
    t = now.time()
    return dt_time(9, 0) <= t <= dt_time(13, 30)


def is_tw_tail_session(now=None) -> bool:
    """尾盤：交易日 12:45–13:30。當沖不該再新進，改對照已進場或看隔日沖。"""
    from config import taipei_now

    now = now or taipei_now()
    if not is_tw_equity_session(now):
        return False
    return now.time() >= dt_time(12, 45)


def tw_session_phase(now=None) -> str:
    """pre＝開盤前；open＝盤中；after＝收盤後；weekend＝週末或台股休市。"""
    from config import taipei_now

    now = now or taipei_now()
    if now.weekday() >= 5 or is_tw_market_holiday(now.strftime("%Y%m%d")):
        return "weekend"
    t = now.time()
    if t < dt_time(9, 0):
        return "pre"
    if t <= dt_time(13, 30):
        return "open"
    return "after"


def tw_cash_session_open(now=None) -> bool:
    """上市櫃現貨盤中：開市日 09:00 ≤ t < 13:30（13:30 整已收，不算盤中）。"""
    from config import taipei_now

    now = now or taipei_now()
    ymd = now.strftime("%Y%m%d")
    if not is_tw_open_calendar_day(ymd):
        return False
    hm = now.hour * 60 + now.minute
    return 9 * 60 <= hm < 13 * 60 + 30


def tw_post_cash_pre_fuse(now=None) -> bool:
    """開市日現貨已收、16:30 盤後融合前（行情可收、法人／輪動常仍昨）。"""
    from config import taipei_now

    now = now or taipei_now()
    ymd = now.strftime("%Y%m%d")
    if not is_tw_open_calendar_day(ymd):
        return False
    t = now.time()
    return dt_time(13, 30) <= t < dt_time(16, 30)


def tw_cash_bars_fetch_ready(now=None) -> bool:
    """開市日約 13:40 起可抓加權當日走勢（日K／分時），不必等 16:30 融合。

    現貨 13:30 收；給資料源約 10 分落地。16:30 仍管法人／產業等重融合。
    """
    from config import taipei_now

    now = now or taipei_now()
    ymd = now.strftime("%Y%m%d")
    if not is_tw_open_calendar_day(ymd):
        return False
    return now.time() >= dt_time(13, 40)


def speak_when_for_press(now=None) -> str:
    """話筒用詞時段：pre／open／after／weekend（依按下台北時；現貨窗對齊 tw_cash_session_open）。"""
    from config import taipei_now

    now = now or taipei_now()
    ymd = now.strftime("%Y%m%d")
    if now.weekday() >= 5 or is_tw_market_holiday(ymd) or not is_tw_open_calendar_day(ymd):
        return "weekend"
    if tw_cash_session_open(now):
        return "open"
    t = now.time()
    if t < dt_time(9, 0):
        return "pre"
    return "after"


def next_tw_session_when(now=None) -> str:
    """給人看：今天盤中或下個交易日 09:00–13:30。"""
    from config import taipei_now

    now = now or taipei_now()
    if tw_session_phase(now) == "pre":
        return f"今天 {format_trading_date_zh(now.strftime('%Y%m%d'))} 09:00–13:30"
    d = now.date() + timedelta(days=1)
    for _ in range(16):
        ymd = d.strftime("%Y%m%d")
        if is_tw_open_calendar_day(ymd):
            return f"{format_trading_date_zh(ymd)} 09:00–13:30"
        d += timedelta(days=1)
    return "下個交易日 09:00–13:30"


def leave_zero_closed_message(now=None) -> str:
    """非盤中按剛脫離零：不抓現價，改用官方收。"""
    when = next_tw_session_when(now)
    return (
        "目前非盤中，不抓現價，名單用官方收。\n"
        "剛脫離零＝昨獲利貼零、今天離開 0。含興櫃，不限海選桶。\n"
        f"{when} 開盤後再按，才用現價複核。"
    )


_OVERNIGHT_RATIO_NOTE = (
    "卡片上的尾盤區間、開高、+7%是用收盤乘比例的推算，不是現價、不是成交價。"
)


def overnight_list_heading(phase: str) -> tuple[str, str]:
    """非盤中隔日沖標題／副標。盤中維持「盤中即時」。"""
    if phase == "pre":
        return (
            "⚡ 隔日沖候選（開盤前預覽）",
            "開盤前預覽：昨收強勢節奏名單，不是進場表。"
            "09:00 後再依盤中價複核。未持倉僅供觀察。"
            + _OVERNIGHT_RATIO_NOTE,
        )
    if phase == "weekend":
        return (
            "⚡ 隔日沖候選（休市參考）",
            "休市參考：上個交易日強勢收盤節奏名單，不是叫你現在買。"
            + _OVERNIGHT_RATIO_NOTE,
        )
    return (
        "⚡ 隔日沖候選（收盤後參考）",
        "收盤後參考：今日強勢收盤節奏名單，不是進場表。"
        "尾盤買進時段已過；若未持倉僅供觀察。"
        + _OVERNIGHT_RATIO_NOTE,
    )


def daytrade_closed_title(phase: str) -> str:
    """非盤中當沖標題：不要再寫盤中即時。"""
    label = {"pre": "尚未開盤", "after": "已收盤", "weekend": "休市"}.get(phase, "非盤中")
    return f"⚡ 當沖候選（{label}）"


def daytrade_closed_message(phase: str) -> str:
    label = {"pre": "尚未開盤", "after": "已收盤", "weekend": "休市"}.get(phase, "非盤中")
    return (
        f"{label}。當沖只在平日 <b>09:00–13:30</b> 盤中即時複核；此刻不應再進當沖。"
        "尾盤想佈局明早，請看「隔日沖」；長線佈局請看「海選」。"
    )


def iter_tw_open_days(start_ymd: str, end_ymd: str) -> list[str]:
    """台股開市日連續序列（含端點）。週末／國定假不進軸，不算缺洞。"""
    a = normalize_ymd(start_ymd)
    b = normalize_ymd(end_ymd)
    if len(a) != 8 or len(b) != 8:
        return []
    try:
        d0 = datetime.strptime(a, "%Y%m%d")
        d1 = datetime.strptime(b, "%Y%m%d")
    except ValueError:
        return []
    if d1 < d0:
        d0, d1 = d1, d0
        a, b = b, a
    key = (a, b)
    with _OPEN_DAYS_LOCK:
        hit = _OPEN_DAYS_CACHE.get(key)
        if hit is not None:
            return list(hit)
    out: list[str] = []
    cur = d0
    while cur <= d1:
        s = cur.strftime("%Y%m%d")
        if is_tw_open_calendar_day(s):
            out.append(s)
        cur += timedelta(days=1)
    with _OPEN_DAYS_LOCK:
        if len(_OPEN_DAYS_CACHE) >= _OPEN_DAYS_CACHE_MAX:
            # 丟最舊一半，避免無限長
            for old in list(_OPEN_DAYS_CACHE.keys())[: _OPEN_DAYS_CACHE_MAX // 2]:
                _OPEN_DAYS_CACHE.pop(old, None)
        _OPEN_DAYS_CACHE[key] = list(out)
    return list(out)


def daytrade_list_heading(kind: str) -> tuple[str, str]:
    """盤中／尾盤當沖標題與「現在要做什麼」。數字怎麼讀寫在卡片上。"""
    if kind == "tail":
        return (
            "⚡ 當沖候選（尾盤）",
            "現在已過 12:45。這是盤中節奏名單，不是黃金買點。"
            "沒進場的不要再進當沖。"
            "下面的＋3%、＋6%、均價停損，是用收盤乘比例的推算，不是現價、不是成交價。"
            "尾盤想佈局明早，請按「隔日沖」。",
        )
    return (
        "⚡ 當沖候選（盤中）",
        "現在盤中。這是盤中節奏名單，不是黃金買點、不是記買入建議。"
        "下面的＋3%、＋6%、均價停損，是用收盤乘比例的推算，不是現價、不是成交價。"
        "只列此刻漲幅 2%～8.5%；對不上現價的不列。現價旁邊小字是報價幾點幾分。",
    )
