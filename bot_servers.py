"""
WayneBot Telegram 操作層
- 三排主選單（輸入列旁邊四格鍵盤圖示；上七下七＋第三排）；直立式不再重複主選單按鈕
- 打股票代號 → 上市／上櫃／興櫃一律高低溫度卡→結構圖→大量撐壓圖→當天走勢（開→收）；一次一張、好了就送（自動四張）。介紹圖改圖下可點（不自動塞）。點開高畫質。完整圖下鈕（介紹圖／產業／報導／籌碼／價值／高低導航圖／K線／觀察／記買入）只掛最後一張當天走勢；中間張不要重複鍵盤。導航不塞進自動相簿、不送合成三合一
- 勝率買點 / 海選 / 當沖 / 隔日沖 / 壓撐觀察 / 剛脫離零 / 洞燭先機 / 持股 / 加入觀察 / 資金 / 連買區
"""
from __future__ import annotations

import asyncio
import gc
import logging
import os
import re
import struct
import tempfile
import threading
import time
import unicodedata
from contextvars import ContextVar
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

# 當下一則是誰在按。asyncio 任務各自一份，不能用 instance 全域。
# 例外頁回鍵盤也帶這，才不會哥哥出錯把偉權的兩排蓋過去。
_ACTIVE_PHONE_UID: ContextVar[str] = ContextVar("wayne_phone_uid", default="")
PHONE_BUSY = "這一步暫時沒跑完，請稍後再按一次。細節已記在後台，不會影響你其他按鈕。"
PHONE_STALE_REPLAY = "雲端剛重開，上一則操作已作廢。請再按一次該按鈕。"
PHONE_OP_CANCELLED = "已取消上一則等待。請再按一次要用的按鈕。"
# 06:30／16:30／03–04 重活窗：與 busy_window_notice 同一句；擋重鈕防 web OOM。
try:
    from busy_window_notice import BUSY_TEXT as PHONE_HEAVY_JOB
except Exception:  # pragma: no cover
    PHONE_HEAVY_JOB = "資料處理中，請稍後再用"

# Render 免費方案冷啟＋行情庫索引期間，第一檔查詢常超過 45s。
_CARD_BUILD_TIMEOUT = float(os.getenv("WAYNE_CARD_BUILD_TIMEOUT", "90"))
_CHART_RENDER_TIMEOUT = float(os.getenv("WAYNE_CHART_RENDER_TIMEOUT", "120"))
# 介紹圖／決策卡／產業圖與導航圖同一逾時。醒機時 matplotlib 冷啟，60s 會只送到介紹圖。
_LOOKUP_PNG_TIMEOUT = float(os.getenv("WAYNE_LOOKUP_PNG_TIMEOUT", str(_CHART_RENDER_TIMEOUT)))
# 飆大鍵附遠窗：活畫內含補官方柱／夜盤／飆大文，Render 單核常 >120s；兩人同按共用一次。
_BIAOKE_FAR_PAINT_TIMEOUT = float(os.getenv("WAYNE_BIAOKE_FAR_PAINT_TIMEOUT", "240"))
_BIAOKE_FAR_FRESH_S = float(os.getenv("WAYNE_BIAOKE_FAR_FRESH_S", "1200"))
# 旗艦卡（chromium）逾時就略過、照常出高低卡；不准拖住自動相簿下一張。
_LOOKUP_FLAGSHIP_TIMEOUT = float(os.getenv("WAYNE_LOOKUP_FLAGSHIP_TIMEOUT", "30"))
def _lookup_auto_glance_enabled() -> bool:
    """查股自動相簿預設不含介紹圖（改圖下可點）；WAYNE_LOOKUP_AUTO_GLANCE=1 才恢復舊自動送。"""
    return str(os.getenv("WAYNE_LOOKUP_AUTO_GLANCE", "0")).strip().lower() in (
        "1",
        "true",
        "on",
        "yes",
    )


def _lookup_flagship_enabled(code: str) -> bool:
    if str(os.getenv("WAYNE_LOOKUP_FLAGSHIP", "1")).strip().lower() in ("0", "false", "off", "no"):
        return False
    c = str(code or "").strip()
    if not c or c.startswith("00"):
        return False
    try:
        import importlib.util

        return importlib.util.find_spec("playwright") is not None
    except Exception:
        return False
# 單一 paint worker：排隊時間不准算進逾時（否則高低卡一慢，介紹／後張 wait_for 先爆，話筒缺 1／2／5）。
_LOOKUP_PAINT_POLL_S = 0.02
_LOOKUP_PAINT_SALVAGE_GRACE_S = 1.25


async def _await_lookup_paint(
    fut,
    timeout_s: float,
    *,
    path_hint: str = "",
    looks_ok=None,
):
    """等單一 mpl worker 真的開始跑才算逾時；逾時後若 hint 檔已合格仍回該路徑。"""
    while not fut.done() and not fut.running():
        await asyncio.sleep(_LOOKUP_PAINT_POLL_S)
    try:
        return await asyncio.wait_for(asyncio.wrap_future(fut), timeout=timeout_s)
    except asyncio.TimeoutError:
        hint = str(path_hint or "").strip()
        checker = looks_ok
        if hint and callable(checker) and checker(hint):
            logger.warning("paint 逾時但檔已就緒 path=%s", hint)
            return hint
        if hint:
            await asyncio.sleep(_LOOKUP_PAINT_SALVAGE_GRACE_S)
            if callable(checker) and checker(hint):
                logger.warning("paint 逾時寬限後檔就緒 path=%s", hint)
                return hint
        raise


# 海選建檔認領：補 asyncio.Lock 時必須 thread-safe，否則雙按各拿一把＝雙建（CI full-suite 紅）。
_SCREENING_CLAIM_INIT = threading.Lock()

# 名單／頁面：盤中慢路徑＋冷啟，短逾時會逼使用者重按。
_FLOW_HTML_TIMEOUT = float(os.getenv("WAYNE_FLOW_HTML_TIMEOUT", "30"))
# 大盤文字：外網（美股／CNN）必須有子逾時；總預算含冷啟 DB。
_MARKET_PAGE_TIMEOUT = float(os.getenv("WAYNE_MARKET_PAGE_TIMEOUT", "70"))
_MARKET_US_REFRESH_TIMEOUT = float(os.getenv("WAYNE_MARKET_US_REFRESH_TIMEOUT", "12"))
_MARKET_CNN_TIMEOUT = float(os.getenv("WAYNE_MARKET_CNN_TIMEOUT", "8"))
_MARKET_ANALYZE_TIMEOUT = float(os.getenv("WAYNE_MARKET_ANALYZE_TIMEOUT", "28"))
_MARKET_MIS_TIMEOUT = float(os.getenv("WAYNE_MARKET_MIS_TIMEOUT", "6"))
_DONGZHU_TIMEOUT = float(os.getenv("WAYNE_DONGZHU_TIMEOUT", "45"))
_TRADE_BUCKET_TIMEOUT = float(os.getenv("WAYNE_TRADE_BUCKET_TIMEOUT", "75"))
_LEAVE_ZERO_TIMEOUT = float(os.getenv("WAYNE_LEAVE_ZERO_TIMEOUT", "120"))
# 勝率買點按鈕：roster 缺／掃版舊會當場重掃全市場藍▲，120s 會假逾時（話筒 1:59 然後警告）。
_WINRATE_RESOLVE_TIMEOUT = float(os.getenv("WAYNE_WINRATE_RESOLVE_TIMEOUT", "300"))
_WINRATE_WAIT_MAX_S = float(os.getenv("WAYNE_WINRATE_WAIT_MAX_S", "360"))
# Telegram 相簿點開上限：寬+高 ≤10000、檔 ≤10MB、長寬比 ≤20。源圖原尺寸送，超過才縮小。
_LOOKUP_TG_MAX_WH = 10000
_LOOKUP_TG_MAX_RATIO = 20.0
_LOOKUP_TG_MAX_BYTES = 10 * 1024 * 1024
# 三合一表頭字多：q95＋永不色度抽樣；Floor 不准掉到會糊國字的區間
_LOOKUP_JPEG_QUALITY = 95
_LOOKUP_JPEG_QUALITY_FLOOR = 88
# 結構／大量撐壓（第3／4張）：PNG→JPEG 或超大檔縮 quality 時不准掉到會糊細 K／灰柱
_LOOKUP_CHART_KINDS = frozenset(
    {"struct", "vol", "chart", "three", "intraday", "exitdual", "scenario"}
)
_LOOKUP_JPEG_QUALITY_CHART_FLOOR = 92
# 查股相關圖一律原生像素送出（高低卡／介紹／結構／大量／籌碼／產業／導航）。
# 不准再 4:5 letterbox 白底外框墊版——會把內容縮成細條（籌碼橫表尤甚）。
# 並排格仍可走 4:5（_prepare_album_cell）。
_LOOKUP_ALBUM_RATIO = (4, 5)
_LOOKUP_ALBUM_CELL = (1200, 1500)
_LOOKUP_ALBUM_MAX = (1920, 2400)
_LOOKUP_ALBUM_BG = (12, 18, 28)
_LOOKUP_MIS_TIMEOUT = 2.0
# 興櫃當日行情表是全市場一包（連線 1.5 秒＋讀 3.5 秒）。
# 沿用上市櫃 2 秒會在表回來前改畫庫內舊均價，呼叫當下的價對不上。
_LOOKUP_EMERGING_QUOTE_TIMEOUT = 8.0
# 大盤／資金頁短 memo（鍵含 as_of／現價桶；雙人共用公開頁）
_PAGE_HTML_TTL_SEC = 45.0
_PAGE_HTML_CACHE: Dict[Tuple[Any, ...], Tuple[float, Any]] = {}

from config import (
    allowed_telegram_uids,
    get_charts_dir,
    get_db_path,
    get_telegram_config,
    skip_chart_warmup,
    skip_telegram_polling,
    telegram_uid_allowed,
)
from phone_update import (
    phone_code_reply,
    phone_git_sha,
    phone_update_notice,
    phone_update_starting,
)
from lookup_fuzzy import hits_need_picker, lookup_picker_lead
from wayne_db import (
    init_database,
    get_user_portfolio,
    add_to_watchlist,
    remove_from_watchlist,
    lookup_stocks,
    listing_is_emerging,
    touch_tg_user,
    export_private_user_payload,
)
from trade_journal import (
    ensure_user_trade_logs,
    format_user_review_html,
    format_user_trades_html,
    held_is_odd_lot_only,
    held_has_odd_shares,
    normalize_trade_tokens,
    parse_lots_price,
    parse_qty_to_lots,
    coerce_bare_qty_if_share_count,
    qty_token_has_unit,
    record_buy,
    record_sell,
)
from screening_engine import ScreeningEngine
from portfolio_engine import PortfolioEngine
# 2026-11-17 使用者鎖：模擬倉／AI倉整包拿掉。不准再 import 操盤路徑進話筒熱路徑。
AI_DESK_RETIRED_ZH = "模擬倉已關閉。"
from chips import generate_chips_image
from intent_router import (
    NEEDS_STOCK,
    no_cost_honest_html,
    parse_intent,
    sell_honest_html,
)

logger = logging.getLogger(__name__)


def _circled_menu_label(text: str) -> str:
    """每個字後面加圈（Telegram 鍵盤畫得出來的圈住字）。"""
    return "".join(ch + "\u20dd" for ch in str(text or "") if not ch.isspace())


def _normalize_menu_text(text: str) -> str:
    """主選單按鈕文字正規化（全形、空白、圈圈）。"""
    t = unicodedata.normalize("NFKC", (text or "").strip())
    t = "".join(ch for ch in t if unicodedata.category(ch) not in ("Mn", "Me"))
    t = t.replace("\u3000", "").strip()
    try:
        from biaoke_digest import normalize_biaoke_button

        t = normalize_biaoke_button(t)
    except Exception:
        pass
    return t


def _is_menu_slot_press(text: str) -> bool:
    """第三排空白保留格（全形空白）。strip／NFKC 會吞掉，必須在正規化前認。

    有意忽略、不回覆；不准當指令、也不准當「當機」。
    """
    s = str(text or "")
    if s == MENU_BTN_SLOT:
        return True
    # 客戶端偶發夾半形空白／只送全形空白
    if "\u3000" in s and s.replace("\u3000", "").strip() == "":
        return True
    return False


def _text_escapes_pending(text: str) -> bool:
    """連買／記買入精靈若收到平常話或代號，不要吞掉改重問步驟。

    主選單兩排鈕一律逃出 pending：不准逼先按「回主選單」。
    """
    from universe import is_lookup_ticker

    t = _normalize_menu_text(text)
    if not t:
        return False
    if t in MENU_COMPACT_ALIASES or t in MENU_FULL_ALIASES:
        return True
    if t == MENU_BTN_BACK_MAIN or t == MENU_BTN_BACK_STEP:
        return True
    if t in MENU_ROW1 or t in MENU_ROW2 or t in MENU_ROW3:
        return True
    if t in MENU_BTN_SCREEN_ALIASES or t in MENU_BTN_FLOW_ALIASES:
        return True
    if t in MENU_BTN_MARKET_ALIASES or t in MENU_BTN_WINRATE_ALIASES:
        return True
    if t in MENU_BTN_WAVE_STATUS_ALIASES or t in MENU_BTN_CHONG_ALIASES:
        return True
    if t in MENU_BTN_WATCH_ALIASES or t in MENU_BTN_PRESSURE_ALIASES:
        return True
    if t in MENU_BTN_LEAVE_ZERO_ALIASES or t in MENU_BTN_DONGZHU_ALIASES:
        return True
    if t in MENU_BTN_UNDERVALUE_ALIASES:
        return True
    if t in MENU_BTN_PIPELINE_ALIASES or t in MENU_BTN_COMBO_SCREEN_ALIASES:
        return True
    if t in MENU_BTN_WAVE4_ALIASES:
        return True
    if t in MENU_BTN_BIAOKE_ALIASES or t in MENU_BTN_LEAVE_BIAOKE_ALIASES:
        return True
    if t in MENU_BTN_LEAVE_DONGZHU_ALIASES:
        return True
    if t in (
        "當沖",
        "隔日沖",
        "隔沖",
        "隔日",
        MENU_BTN_WAVE_STATUS,
        MENU_BTN_CHONG,
        "波浪",
        "持股",
        "持倉",
        "成交",
        "復盤",
    ):
        return True
    if parse_intent(t) is not None:
        return True
    compact = t.replace(" ", "")
    return is_lookup_ticker(compact)


def html_escape(val) -> str:
    return (
        str(val if val is not None else "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def is_phone_code_query(text: str) -> bool:
    """整句問現在更新代碼。不要把「代碼」當子字去搶查股。"""
    t = unicodedata.normalize("NFKC", str(text or "").strip())
    t = t.lower().lstrip("/").replace(" ", "").replace("_", "")
    return t in {"代碼", "更新代碼", "現在代碼", "版本代碼", "gitsha", "code"}


def _notified_sha_path() -> str:
    db = get_db_path()
    parent = os.path.dirname(os.path.abspath(db)) or "data"
    return os.path.join(parent, ".wayne_notified_sha")


def _started_sha_path() -> str:
    db = get_db_path()
    parent = os.path.dirname(os.path.abspath(db)) or "data"
    return os.path.join(parent, ".wayne_update_started_sha")


def _read_notified_record() -> tuple[str, str]:
    """永久碟旁：已推過的 SHA＋口語。第一行 SHA，第二行 note。"""
    try:
        with open(_notified_sha_path(), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except Exception:
        return "", ""
    sha = (lines[0] if lines else "").strip()[:40]
    note = (lines[1] if len(lines) > 1 else "").strip()[:80]
    return sha, note


def _read_started_record() -> tuple[str, str]:
    """永久碟旁：已推過「正在更新」的 SHA＋口語。"""
    try:
        with open(_started_sha_path(), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except Exception:
        return "", ""
    sha = (lines[0] if lines else "").strip()[:40]
    note = (lines[1] if len(lines) > 1 else "").strip()[:80]
    return sha, note


def notified_sha_is(sha: str) -> bool:
    s = str(sha or "").strip()[:40]
    if not s:
        return True
    got, _note = _read_notified_record()
    return got == s


def started_sha_is(sha: str) -> bool:
    s = str(sha or "").strip()[:40]
    if not s:
        return True
    got, _note = _read_started_record()
    return got == s


def notified_note_is(note: str) -> bool:
    """同一句口語已推過就不重送（避免舊 note 檔每次 redeploy 洗版）。"""
    t = str(note or "").strip()[:80]
    if not t:
        return False
    _sha, got = _read_notified_record()
    return got == t


def _write_sha_note(path: str, sha: str, note: str = "") -> None:
    s = str(sha or "").strip()[:40]
    if not s:
        return
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    spoken = str(note or "").strip()[:80]
    if not spoken:
        try:
            from phone_update import phone_update_note

            spoken = phone_update_note()
        except Exception:
            spoken = ""
    with open(path, "w", encoding="utf-8") as f:
        f.write(s + "\n")
        if spoken:
            f.write(spoken + "\n")


def remember_notified_sha(sha: str, note: str = "") -> None:
    _write_sha_note(_notified_sha_path(), sha, note)


def remember_started_sha(sha: str, note: str = "") -> None:
    _write_sha_note(_started_sha_path(), sha, note)


def should_notify_phone_update(sha: str, note: str | None = None) -> bool:
    """同一 SHA 或同一口語不重送；Cursor／略過輪詢不送。pytest 也不送真訊息。"""
    if skip_telegram_polling():
        return False
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    s = str(sha or "").strip()[:40]
    if not s or notified_sha_is(s):
        return False
    spoken = str(note if note is not None else "").strip()[:80]
    if not spoken:
        try:
            from phone_update import phone_update_note

            spoken = phone_update_note()
        except Exception:
            spoken = ""
    if spoken and notified_note_is(spoken):
        return False
    return True


def started_note_is(note: str) -> bool:
    """同一句「正在更新」口語已推過就不重送（換 SHA 也不准洗版）。"""
    t = str(note or "").strip()[:80]
    if not t:
        return False
    _sha, got = _read_started_record()
    return got == t


def should_notify_phone_update_start(sha: str, note: str | None = None) -> bool:
    """新版開機先推「正在更新」。

    同一 SHA 不重送；已推完完成也不再推開始。
    同一口語換 SHA（redeploy 同句爛文案）也不准再推——2026-11-05 20:37／20:42 雙推根因。
    """
    if skip_telegram_polling():
        return False
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    s = str(sha or "").strip()[:40]
    if not s or started_sha_is(s) or notified_sha_is(s):
        return False
    spoken = str(note if note is not None else "").strip()[:80]
    if not spoken:
        try:
            from phone_update import phone_update_note

            spoken = phone_update_note()
        except Exception:
            spoken = ""
    # 沒有可懂產品口語 → 不准只推空的「正在更新」洗版
    if not spoken:
        return False
    if started_note_is(spoken) or notified_note_is(spoken):
        return False
    return True


def _sync_send_whitelist_text(text: str) -> int:
    """只 sendMessage，不開 getUpdates。回傳成功人數。"""
    raw = str(text or "").strip()
    if not raw:
        return 0
    try:
        from config import allowed_telegram_uids, get_telegram_token
    except Exception:
        return 0
    token = str(get_telegram_token() or "").strip()
    uids = [str(u).strip() for u in allowed_telegram_uids() if str(u).strip()]
    if not token or not uids:
        return 0
    import requests

    n = 0
    for cid in uids:
        try:
            resp = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={
                    "chat_id": cid,
                    "text": raw,
                    "disable_web_page_preview": True,
                },
                timeout=15,
            )
            if int(getattr(resp, "status_code", 0) or 0) == 200:
                n += 1
            else:
                logger.error(
                    "話筒更新推播 HTTP %s", getattr(resp, "status_code", "?")
                )
        except Exception:
            logger.exception("話筒更新推播失敗 uid 略")
    return n


def push_phone_update_starting(*, sha: str = "", note: str | None = None) -> int:
    """開機／部署：兩支話筒推「正在更新：…」。無口語／同句已推過 → 不寄。"""
    s = str(sha or phone_git_sha() or "").strip()[:40]
    try:
        from phone_update import phone_update_note

        spoken = str(note if note is not None else phone_update_note() or "").strip()
    except Exception:
        spoken = str(note or "").strip()
    if not spoken or not should_notify_phone_update_start(s, note=spoken):
        return 0
    text = phone_update_starting(s, note=spoken)
    n = _sync_send_whitelist_text(text)
    if n:
        try:
            remember_started_sha(s, note=spoken)
        except Exception:
            logger.exception("正在更新 SHA 沒寫成")
    return n


# ---------- PR 6D-2D：三時段主動推播組裝與安全發送（純文字，非買訊）----------
TG_SESSION_PUSH_MAX = 1024
_SESSION_PUSH_BANNED = (
    "請買", "請賣", "立即買", "立即賣", "買進訊號", "賣出訊號",
    "一" + "線", "二" + "線", "二三" + "線",
    "主" + "力成本", "外" + "資成本", "投" + "信成本", "融" + "資成本",
)
_INTRADAY_DEDUPE: Dict[tuple, str] = {}
_INTRADAY_DEDUPE_LOCK = threading.Lock()
_PR6D2D_TICK_STARTED = False


def session_push_enabled() -> bool:
    raw = (os.getenv("WAYNE_TG_SESSION_PUSH") or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def session_push_recipients() -> List[str]:
    try:
        from config import allowed_telegram_uids
    except Exception:
        return []
    return [str(u).strip() for u in allowed_telegram_uids() if str(u).strip()]


def terminal_v2_href(symbol: str, base_url: str = "") -> str:
    from portrait_chart_v2 import build_terminal_v2_deep_link

    base = str(base_url or os.getenv("WAYNE_PUBLIC_BASE_URL") or "").strip()
    if not base:
        base = "https://waynebot-service.onrender.com"
    return build_terminal_v2_deep_link(base, symbol)


def gate_session_push_text(text: str, *, is_public_chat: bool = False) -> str:
    """七道推播閘門中的文字側：html.escape、長度≤1024、公開群不洩社團原文、禁買賣指令／假勝率。"""
    from portrait_chart_v2 import guard_public_group_no_club_leak, sanitize_telegram_caption

    raw = str(text or "")
    for token in _SESSION_PUSH_BANNED:
        if token in raw:
            raw = raw.replace(token, "觀察")
    raw = re.sub(r"勝率\s*\d+(\.\d+)?\s*%", "勝率未校準略", raw)
    raw = guard_public_group_no_club_leak(raw, is_public_chat=is_public_chat)
    return sanitize_telegram_caption(raw, max_len=TG_SESSION_PUSH_MAX, already_html=False)


def _link_bit(symbol: str) -> str:
    href = terminal_v2_href(symbol)
    sid = str(symbol or "").strip().upper()
    if href:
        return f"{sid} {href}"
    return f"{sid} /terminal-v2/{sid}"


def format_open_brief(payload: Optional[Dict[str, Any]] = None) -> str:
    """09:05 開盤重點：大盤雙層安全燈、盤前熱力前段、持股短線防守距離。非買訊。"""
    data = dict(payload or {})
    lights = str(data.get("safety_lights") or "雙層安全燈尚未取得官方柱").strip()
    heat = str(data.get("heatmap_lead") or "盤前熱力前段族群尚未齊").strip()
    holds = list(data.get("holdings") or [])
    lines = ["09:05 開盤重點（觀察，非進出場指令）", lights, heat]
    if not holds:
        lines.append("持股短線防守：目前沒有進行中持股")
    for item in holds[:6]:
        sid = str(item.get("symbol") or "").strip().upper()
        dist = item.get("defense_distance_pct")
        dist_s = f"{float(dist):+.1f}%" if dist is not None else "尚無距離"
        lines.append(f"持股防守 {_link_bit(sid)} 距離 {dist_s}")
    return gate_session_push_text("\n".join(lines))


def format_intraday_alerts(events: Optional[List[Dict[str, Any]]] = None, *, as_of: str = "") -> str:
    """盤中即時警戒：破防 hint_only、龍頭破防照妖鏡、第5小波魚身滿足帶。同股同類當日去重。"""
    day = str(as_of or "").replace("-", "")[:8]
    kept: List[str] = []
    for ev in list(events or []):
        if not isinstance(ev, dict):
            continue
        sid = str(ev.get("symbol") or "").strip().upper()
        kind = str(ev.get("kind") or "").strip()
        if not sid or not kind:
            continue
        if not remember_intraday_alert(day, sid, kind):
            continue
        if kind == "defense_break":
            kept.append(
                f"{_link_bit(sid)} 短線防守距離已觸或低於刻度（10:00 確認 hint_only，非進出場）"
            )
        elif kind == "leader_mirror":
            kept.append(f"{_link_bit(sid)} 同族群龍頭破防照妖鏡（觀察）")
        elif kind == "wave5_body":
            kept.append(f"{_link_bit(sid)} 第5小波進入魚身滿足帶，僅作調節提醒")
    if not kept:
        return ""
    return gate_session_push_text("盤中即時警戒（去重，非買賣訊號）\n" + "\n".join(kept[:8]))


def format_close_roster(payload: Optional[Dict[str, Any]] = None) -> str:
    """12:45 尾盤達標名單：選股池頁籤 A 與自選觀察股現況摘要。"""
    data = dict(payload or {})
    pool = list(data.get("tab_a") or data.get("pool") or [])
    watch = list(data.get("watchlist") or [])
    lines = ["12:45 尾盤達標名單（現況摘要，非買賣訊號）"]
    if pool:
        bits = []
        for item in pool[:8]:
            sid = str((item.get("symbol") if isinstance(item, dict) else item) or "").strip().upper()
            if sid:
                bits.append(_link_bit(sid))
        lines.append("頁籤A " + "、".join(bits) if bits else "頁籤A 空")
    else:
        lines.append("頁籤A 今日沒有達標列")
    if watch:
        bits = []
        for item in watch[:8]:
            sid = str((item.get("symbol") if isinstance(item, dict) else item) or "").strip().upper()
            if sid:
                bits.append(_link_bit(sid))
        lines.append("自選觀察 " + "、".join(bits))
    else:
        lines.append("自選觀察：目前沒有列")
    return gate_session_push_text("\n".join(lines))


def remember_intraday_alert(day: str, symbol: str, kind: str) -> bool:
    """同股同類當日第一次回 True，之後 False（防洗版）。"""
    ymd = str(day or "").replace("-", "")[:8]
    sid = str(symbol or "").strip().upper()
    k = str(kind or "").strip()
    if not ymd or not sid or not k:
        return False
    key = (ymd, sid, k)
    with _INTRADAY_DEDUPE_LOCK:
        if key in _INTRADAY_DEDUPE:
            return False
        _INTRADAY_DEDUPE[key] = ymd
        if len(_INTRADAY_DEDUPE) > 4000:
            stale = [old for old in _INTRADAY_DEDUPE if old[0] != ymd]
            for old in stale:
                _INTRADAY_DEDUPE.pop(old, None)
        return True


def send_gated_session_push(
    text: str,
    *,
    send_fn=None,
    is_public_chat: bool = False,
) -> Dict[str, Any]:
    """僅環境變數明確啟用且有合法 chat_id 才發送。測試預設不打外網。"""
    out: Dict[str, Any] = {"sent": 0, "skipped": "", "text": ""}
    gated = gate_session_push_text(text, is_public_chat=is_public_chat)
    out["text"] = gated
    if not gated:
        out["skipped"] = "empty"
        return out
    if not session_push_enabled():
        out["skipped"] = "disabled"
        return out
    recips = session_push_recipients()
    if not recips:
        out["skipped"] = "no_recipients"
        return out
    if os.environ.get("PYTEST_CURRENT_TEST") and send_fn is None:
        out["skipped"] = "pytest"
        return out
    poster = send_fn
    if poster is None:
        poster = lambda body, chat_id: _sync_send_whitelist_one(chat_id, body)
    n = 0
    for cid in recips:
        try:
            if poster(gated, cid):
                n += 1
        except Exception:
            logger.exception("三時段推播略過 uid")
    out["sent"] = n
    return out


def _sync_send_whitelist_one(chat_id: str, text: str) -> bool:
    raw = str(text or "").strip()
    cid = str(chat_id or "").strip()
    if not raw or not cid:
        return False
    try:
        from config import get_telegram_token
    except Exception:
        return False
    token = str(get_telegram_token() or "").strip()
    if not token:
        return False
    import requests

    resp = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={
            "chat_id": cid,
            "text": raw,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=15,
    )
    return int(getattr(resp, "status_code", 0) or 0) == 200


def _fugle_renew_alert_marker_path() -> str:
    db = get_db_path()
    parent = os.path.dirname(os.path.abspath(db)) or "data"
    return os.path.join(parent, ".wayne_fugle_renew_alert_day")


def _maybe_push_fugle_renew_alert(*, now: Optional[datetime] = None) -> bool:
    """富果續約倒數：僅 7 日窗內、台北 08:30–21:00、每日最多 1 次。不寫正式庫。"""
    try:
        from fugle_client import health_flags

        flags = health_flags()
    except Exception:
        logger.warning("富果續約告警讀旗標失敗（不擋排程）", exc_info=True)
        return False
    if not bool(flags.get("fugle_renew_warning")):
        return False
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Asia/Taipei")
    stamp = now or datetime.now(tz)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=tz)
    else:
        stamp = stamp.astimezone(tz)
    minutes = stamp.hour * 60 + stamp.minute
    if minutes < 8 * 60 + 30 or minutes >= 21 * 60:
        return False
    day = stamp.strftime("%Y%m%d")
    marker = _fugle_renew_alert_marker_path()
    try:
        with open(marker, encoding="utf-8") as fh:
            if fh.read().strip() == day:
                return False
    except OSError:
        pass
    days_left = flags.get("fugle_renew_days_left")
    renew_day = str(flags.get("fugle_renew_day") or "2027-01-23").strip() or "2027-01-23"
    text = f"富果行情授權即將到期：剩餘 {days_left} 日（到期日 {renew_day}）。請於到期前續約。"
    sent = 0
    try:
        sent = int(_sync_send_whitelist_text(text) or 0)
    except Exception:
        logger.warning("富果續約告警發送失敗（不擋排程）", exc_info=True)
        return False
    if sent <= 0:
        logger.warning("富果續約告警未送達白名單")
        return False
    try:
        parent = os.path.dirname(marker)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(marker, "w", encoding="utf-8") as fh:
            fh.write(day)
    except OSError:
        logger.warning("富果續約告警去重標記寫入失敗（不擋排程）", exc_info=True)
    return True


def ensure_pr6d2d_tick_loop() -> bool:
    """常駐每 60 秒核對三時段／對質／備份。pytest 與明確關閉不啟動。"""
    global _PR6D2D_TICK_STARTED
    if _PR6D2D_TICK_STARTED:
        return True
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    if (os.getenv("WAYNE_SKIP_PR6D2D_TICK") or "").strip().lower() in ("1", "true", "yes"):
        return False
    if (os.getenv("WAYNE_SKIP_POLLING") or "").strip().lower() in ("1", "true", "yes"):
        if (os.getenv("WAYNE_PR6D2D_TICK") or "").strip().lower() not in ("1", "true", "yes"):
            return False

    def _loop():
        while True:
            try:
                from main_runner import tick_pr6d2d_jobs

                tick_pr6d2d_jobs()
            except Exception:
                logger.exception("PR6D-2D 排程核對失敗（不擋話筒）")
            try:
                _maybe_push_fugle_renew_alert()
            except Exception:
                logger.warning("富果續約告警核對失敗（不擋排程）", exc_info=True)
            time.sleep(60.0)

    t = threading.Thread(target=_loop, name="pr6d2d-tick", daemon=True)
    t.start()
    _PR6D2D_TICK_STARTED = True
    logger.info("PR6D-2D 三時段／對質／備份核對迴圈已掛上")
    return True


def _http_url(url: str) -> str:
    """Telegram URL 鈕只收 http(s)；缺 scheme 會讓整則訊息送不出去。"""
    u = str(url or "").strip()
    if u.startswith("https://") or u.startswith("http://"):
        return u
    return ""


def _stock_caption_name(card: dict | None, code: str = "") -> str:
    """決策卡圖說第一行用股名（台積電），不要寫「高低決策卡」。"""
    name = str((card or {}).get("stock_name") or "").strip()
    sid = str((card or {}).get("stock_id") or code or "").strip()
    if name and sid and (name == sid or name.startswith(sid)):
        name = name[len(sid) :].strip(" 　") if name.startswith(sid) else ""
    try:
        from universe import prefer_display_stock_name

        name = prefer_display_stock_name(name, "", sid)
    except Exception:
        pass
    return name or sid or "決策卡"


def _photo_sell_caption(base: str, card: dict | None, *, fallback: str = "當日K＋籌碼價量") -> str:
    """圖說：有如何賣就寫在最顯眼（標題前）；沒有就不硬塞網頁走勢／點縮圖講解。"""
    cap = str(base or "").strip() or str(fallback or "").strip()
    if not card:
        return cap
    gap = str((card or {}).get("ex_gap_note") or "").strip()
    if gap:
        cap = f"{gap}\n{cap}" if cap else gap
    short = ""
    act = ""
    try:
        from sell_discipline import attach_sell, sell_note_short

        if not str(card.get("sell_action") or "").strip():
            attach_sell(card)
        act = str(card.get("sell_action") or "").strip()
        short = sell_note_short(card)
    except Exception:
        short = ""
        act = ""
    if short:
        # 出場提醒置頂：查股常看圖說，不准藏在最後。此層不 escape，交給送圖路徑只轉一次。
        head = f"⚠出場提醒　{(act + '　') if act else ''}{short}"
        cap = f"{head}\n{cap}" if cap else head
    flow = str((card or {}).get("industry_flow") or "").strip()
    if flow:
        cap = f"{cap}\n{flow}" if cap else flow
    return cap


def _decision_card_photo_caption(card: dict | None, code: str = "", live_note: str = "") -> str:
    title = f"{_stock_caption_name(card, code)}{live_note}"
    # 純文字組好；HTML escape 只在送圖時做一次
    cap = _photo_sell_caption(title, card, fallback=title)
    try:
        from sanchi_clocks import append_sanchi_to_caption

        return append_sanchi_to_caption(cap, card)
    except Exception:
        return cap


def _glance_photo_caption(base: str, card: dict | None) -> str:
    """介紹圖圖說：只留如何賣；有藍▲時附三尺一句。"""
    cap = _photo_sell_caption(base, card, fallback="")
    try:
        from sanchi_clocks import append_sanchi_to_caption

        return append_sanchi_to_caption(cap, card)
    except Exception:
        return cap


def _buy_holdings_prompt(code: str, lots=None) -> str:
    """記買入：零股持股要舉 200股，不要只舉 2 68.5 讓人打成張。"""
    head = f"記買入 {code}。"
    if lots is not None:
        try:
            from tg_layout import holdings_qty_text

            head += f"現有 {holdings_qty_text(lots)}。"
        except Exception:
            pass
    if held_is_odd_lot_only(lots) or held_has_odd_shares(lots):
        return head + "請輸入：價格（1張）\n例如：631.6 或 200股 631.6"
    return head + "請輸入：價格（1張）\n例如：68.5 或 2 68.5"


def _sell_holdings_prompt(code: str, lots=None) -> str:
    """賣出手記持股：帶現有張數／股數，零股不要讓人以為是 0張。"""
    head = f"賣出 {code}。"
    if lots is not None:
        try:
            from tg_layout import holdings_qty_text

            head += f"現有 {holdings_qty_text(lots)}。"
        except Exception:
            pass
    if held_is_odd_lot_only(lots) or held_has_odd_shares(lots):
        return head + "請輸入：價格（全賣）\n例如：72 或 200股 72"
    return head + "請輸入：價格（全賣）\n例如：72 或 1 72"


try:
    from telegram import (
        Update,
        InlineKeyboardButton,
        InlineKeyboardMarkup,
        ReplyKeyboardMarkup,
        KeyboardButton,
        BotCommand,
        MenuButtonCommands,
    )
    from telegram.ext import (
        Application,
        CommandHandler,
        MessageHandler,
        CallbackQueryHandler,
        ContextTypes,
        filters,
    )
    TELEGRAM_AVAILABLE = True
except ImportError:
    TELEGRAM_AVAILABLE = False
    Update = Any  # type: ignore
    ContextTypes = type("ContextTypes", (), {"DEFAULT_TYPE": Any})  # type: ignore
    # 不准 NameError 把查股第 5 張 hub 鍵盤打成崩潰；無 telegram 套件時回 None 鍵盤。
    InlineKeyboardButton = None  # type: ignore
    InlineKeyboardMarkup = None  # type: ignore
    ReplyKeyboardMarkup = None  # type: ignore
    KeyboardButton = None  # type: ignore
    BotCommand = None  # type: ignore
    MenuButtonCommands = None  # type: ignore

# 查股：股票四碼＋ETF（被動／主動／兩倍槓桿）。海選仍不收 ETF。
LOOKUP_CODE_EXAMPLES_HTML = (
    "<code>2330</code>、<code>0050</code>、<code>0052</code>、"
    "<code>00631L</code>、<code>00981A</code>"
)

HELP_TOPICS = {}
# 說明／圖文／介紹已取消。舊氣泡 ?:／pg:／/help／打「說明」「圖文」靜音。
# 主選單兩排：拿掉刷新／回報後整排往前；下排最右洞燭先機。圈已拿掉。
MENU_BTN_WINRATE = "勝率買點"
MENU_BTN_WINRATE_ALIASES = (
    MENU_BTN_WINRATE,
    "勝率",
    "勝率買",
    "winrate",
)
MENU_BTN_SCREEN = "海選"
MENU_BTN_SCREEN_ALIASES = (
    MENU_BTN_SCREEN,
    "海選名單",
    "盤後海選",
)
MENU_BTN_WAVE_STATUS = "波浪位階"
MENU_BTN_WAVE_STATUS_ALIASES = (
    MENU_BTN_WAVE_STATUS,
    "波浪現況",  # v34 舊鈕名；仍認
    "波浪",
    "未接",
    "波浪未接",
)
MENU_BTN_CHONG = "沖區"
MENU_BTN_CHONG_ALIASES = (MENU_BTN_CHONG, "短線沖", "沖")
MENU_BTN_MARKET = "台股大盤"
MENU_BTN_MARKET_ALIASES = (
    MENU_BTN_MARKET,
    "大盤",
)
MENU_BTN_FLOW = "資金輪動"
MENU_BTN_FLOW_ALIASES = (
    MENU_BTN_FLOW,
    "資金",
    "資金移動",
    "產業輪動",
)
MENU_BTN_STREAK = "連買區"
MENU_BTN_AI = "AI倉"
MENU_BTN_UNDERVALUE = "低估名單"
MENU_BTN_UNDERVALUE_ALIASES = (
    MENU_BTN_UNDERVALUE,
    "低估",
    "低估清單",
    "估值名單",
)
MENU_BTN_REPORT = "回報"
MENU_BTN_CARD = "刷新"
MENU_BTN_BIAOKE = "飆大"
MENU_BTN_BIAOKE_FACE = MENU_BTN_BIAOKE
MENU_BTN_SLOT = "\u3000"
MENU_BTN_DONGZHU = "洞燭先機"
MENU_BTN_DONGZHU_ALIASES = (
    MENU_BTN_DONGZHU,
    "洞燭",
    "先機",
)
MENU_BTN_PIPELINE = "流水線"
MENU_BTN_PIPELINE_ALIASES = (
    MENU_BTN_PIPELINE,
    "流水線觀測",
    "今日流水線",
)
# 最終鈕（§9 鎖名）：機構式串節點篩選；第三排第 1 格。
MENU_BTN_COMBO_SCREEN = "綜合篩選"
# 次級四浪：第三排第 2 格（2026-11-26 使用者鎖名）；五波可畫母體再分級；觀察非買訊。
MENU_BTN_WAVE4 = "次級四浪"
MENU_BTN_WAVE4_ALIASES = (
    MENU_BTN_WAVE4,
    "次級四浪觀察",
    "四浪回測",
    "wave4",
)
MARKET_WAVE_ENTRY_LABEL = "看波浪位階（位階＋三張圖）"
MARKET_WAVE_ENTRY_CB = "ws:open"
MENU_WAVE4_RETIRED_TEXT = "次級四浪已拿掉。打代號查股後，按圖下「情境預估」看波浪定位。"
MENU_BTN_COMBO_SCREEN_ALIASES = (
    MENU_BTN_COMBO_SCREEN,
    "綜合",
    "機構篩選",
    "流水篩選",
)
MENU_BTN_LEAVE_DONGZHU = "離開洞燭先機"
MENU_BTN_LEAVE_DONGZHU_ALIASES = (
    MENU_BTN_LEAVE_DONGZHU,
    "離開洞燭",
    "退出洞燭先機",
    "跳出洞燭先機",
)
MENU_BTN_PRESSURE = "壓撐觀察"
MENU_BTN_PRESSURE_ALIASES = (
    MENU_BTN_PRESSURE,
    "壓撐",
    "壓力支撐",
    "壓力觀察",
    "撐壓觀察",
)
MENU_BTN_WATCH = "加入觀察"
MENU_BTN_WATCH_ALIASES = (
    MENU_BTN_WATCH,
    "觀察",  # 舊鍵盤仍認，直到版面刷新
)
MENU_BTN_LEAVE_ZERO = "剛脫離零"
MENU_BTN_LEAVE_ZERO_ALIASES = (
    MENU_BTN_LEAVE_ZERO,
    "剛離零",
    "離零",
    "盤中離零",
    "獲利剛離零",
    "獲利剛剛脫離零",
    # v30 起「獲利為零／脫離1–3」子鍵已取消；不准再當剛脫離零別名（會跟海選還在零撞名）
)
LEAVE_ZERO_PICK_LABELS = (("0", "剛脫離零"),)
LEAVE_ZERO_HUB_KEYS = ()
LEAVE_ZERO_ROW_KEYS = ()
LEAVE_ZERO_PICK_BY_TEXT = {}


def leave_zero_pick_from_text(text: str) -> str:
    t = str(text or "").strip()
    return str(LEAVE_ZERO_PICK_BY_TEXT.get(t) or "")
MENU_BTN_BIAOKE_ALIASES = (
    MENU_BTN_BIAOKE,
    MENU_BTN_BIAOKE_FACE,
    _circled_menu_label(MENU_BTN_BIAOKE),
    "飆客",
    "AI飆客",
    "期股多空雙飆客",
)
MENU_BTN_CARD_ALIASES = (MENU_BTN_CARD, "刷新上一檔", "決策卡")
MENU_BTN_BACK_MAIN = "回主選單"
MENU_BTN_LEAVE_BIAOKE = "離開飆大"
MENU_BTN_LEAVE_BIAOKE_ALIASES = (
    MENU_BTN_LEAVE_BIAOKE,
    "離開飆客",
    "退出飆大",
    "跳出飆大",
)
MENU_BTN_BACK_STEP = "上一步"
MENU_BTN_NEXT_PAGE = "下一批"
MENU_BTN_PREV_PAGE = "上一批"
MENU_ROW1 = (
    MENU_BTN_WINRATE,
    MENU_BTN_SCREEN,
    "持股",
    MENU_BTN_WATCH,
    MENU_BTN_BIAOKE_FACE,
    MENU_BTN_MARKET,
    MENU_BTN_FLOW,
)
# 第二排七格：流水線觀測已併進第三排「綜合篩選」（鍵盤隱藏；打字別名仍認）。
MENU_ROW2 = (
    MENU_BTN_WAVE_STATUS,
    MENU_BTN_CHONG,
    MENU_BTN_PRESSURE,
    MENU_BTN_UNDERVALUE,
    MENU_BTN_STREAK,
    MENU_BTN_LEAVE_ZERO,
    MENU_BTN_DONGZHU,
)
# 第三排七格：第 1＝綜合篩選；2–7 全形空白保留（v49 撤次級四浪）。
MENU_ROW3 = (
    MENU_BTN_COMBO_SCREEN,
    MENU_BTN_SLOT,
    MENU_BTN_SLOT,
    MENU_BTN_SLOT,
    MENU_BTN_SLOT,
    MENU_BTN_SLOT,
    MENU_BTN_SLOT,
)
# 話筒有字主鈕真相（去空白格）；文件／矩陣／selfcheck 對這套。
ACTIVE_MENU_LABELS = tuple(
    x for x in (MENU_ROW1 + MENU_ROW2 + MENU_ROW3) if x != MENU_BTN_SLOT
)
MENU_COMPACT_ALIASES = ("精簡選單", "精簡鍵盤")
MENU_FULL_ALIASES = ("完整選單", "完整鍵盤")
# 版面改版時遞增，讓舊客戶端自動強制刷新一次。
# v6：進度／暫態泡泡也不掛 ReplyKeyboard（刪進度時鍵盤會一起沒）。
# v7：次排「連買區」取代「選單」。
# v8：版面過期必「新發」帶 ReplyKeyboard 的訊息（edit 無法換兩排按鈕）。
# v9：次排改為隔日沖／大盤／資金／說明／連買區（少用放最後）。
# v10：兩排各加一格＝6+6；第一排最右 AI倉；第二排最右回報（文字／截圖）。
# v11：說明與連買區對調＝隔日沖／大盤／資金／連買區／說明／回報。
# v12：第一排最左「刷新上一檔」（決策卡當別名）。
# v14：精簡六顆全兩字（刷新上一檔→刷新）避免換行；完整十二顆第一排同步。
# v15：兩排各加一格＝7+7；上排最右飆客獨立區，下排最右空白格。
# v16：上排最右改「飆大」；按進去直接對話，不放裡面選單。
# v17：飆大兩個字上的圈拿掉；舊圈圈鍵盤仍認。
# v18：v17 去圈後，只按飆大不會重掛 ReplyKeyboard，手機仍顯示舊圈圈。這版任何進飆大都會帶現在的兩排（沒圈）。
# v19：進飆大時鍵盤最上加「離開飆大」，用完一鍵回兩排主選單，不必在十四顆裡找出口。
# v20：離開不再多一排；上排最右同一顆由「飆大」改成「離開飆大」。
# v21：下排最右空白格改「剛離零」（盤中現價複核獲利剛離零；★ 最佳五檔）。
# v22：剛離零→剛脫離零；等待泡泡等寬框線；飆大個股不倒舊文舊圖。
# v23：拿掉說明，整排往前；第一排最右大盤，第二排最右空白。說明／圖文／/help 取消。
# v24：取消精簡鍵盤；偉權與哥哥都固定完整兩排。
# v25：拿掉刷新／回報，後面鈕往前；兩排各六格。舊鍵盤「刷新」「回報」仍認。
# v26：下排最右空白格改「洞燭先機」（這型次級落後檔；剛好剛離零才標買點）。
# v27：進洞燭後同一顆改「離開洞燭先機」，用完回兩排主選單（對齊離開飆大）。
# v28：第一排「大盤」改「台股大盤」。
# v29：下排「剛脫離零」改「獲利為零」；進去先出獲利 0；下方鍵盤左到右脫離1／2／3。上排「資金」改「資金輪動」。
# v30：下排改回「剛脫離零」＝昨獲利貼零、今離開 0。子鍵獲利為零／脫離1／2／3取消。
# v31：下排「隔日沖」後加「壓撐觀察」＝上六下七；三標籤自選，只觀察不是買訊。
# v32：上排「觀察」改「加入觀察」；舊「觀察」仍認。
# v33：第一排最左「勝率買點」；海選右移成第 2；接 MENU_BTN_WATCH；上七下七。訊號＝leave_zero 藍▲紅框。
# v34：下排「當沖」→「波浪現況」（三張位階圖＋敘述）；「隔日沖」→「沖區」（子選當沖／隔日沖）。
#      台股大盤不再附送三張教具；打字「當沖」「隔日沖」仍可叫出。背後名單落檔照留。
# v35：下排「波浪現況」→「波浪位階」（同三張＋敘述）；沖區子選不變。
# v36：（作廢）曾誤把 AI倉換成低估名單；違功能全同／AI倉鈕留著。
# v37：下排保留 AI倉，其右加「低估名單」（估值≠買訊；融合後掃；打字別名仍認）。上七下八。
# v38：主選單拿掉「AI倉」鈕（2026-11-16 使用者鎖）；假錢倉改打字「AI倉」／「模擬倉」仍開。上七下七。
# v39：下排最左加「流水線」觀測（分層對質，非買訊）。上七下八。
# v40：第三排七格；第 1＝綜合篩選（機構式串節點：流水線／連買等）；2–7 空白保留。上七下八＋三排七。
# v41：第二排隱藏「流水線」（綜合篩選已串節點＋名單）；上七下七＋三排七，第二排名稱可完整顯示。
# v43：撤「啾哈觀盤」；第三排只留綜合篩選＋空白；上七下七＋三排七。
# v44：第三排第 2 格「次級四浪」（五波可畫母體→EPS／股性／AI鏈分級；觀察非買訊）。
# v45：次級四浪按後兩路＝打代號確認／實質十檔翻頁；盤中距離用現價（B）。
# v46：次級四浪實質十檔附次級四浪圖；單檔一次兩張（次級四浪圖＋結構圖同路上大量區）；觀察非買訊。
# v48：空白格先認／死別名收斂／start·指令列改三排；鍵盤格位同 v47。
# v49：撤「次級四浪」鍵（2026-12-09 使用者選 B）；波浪定位改看查股圖下「情境預估」。
MENU_LAYOUT_VERSION = "49"
MAX_PICK_INLINE_ROWS = 8

# 輸入列左邊三條槓（Telegram BotCommand）。跟下方兩排重複的不放，避免兩套入口。
# 兩排已有海選／持股／加入觀察／大盤／資金，橫槓不再放 screen／portfolio／watch／market／flow。
TELEGRAM_BOT_COMMANDS = (
    ("menu", "回到主選單（下方三排）"),
    ("industry", "產業說明（先打代號）"),
    ("code", "現在更新說明"),
    ("start", "開始"),
)


from tg_layout import chunk_telegram_html, chunk_telegram_text, reflow_telegram_html

# 勝率買點再按：同一張快取圖用 Telegram file_id 重送，不准每檔再上傳 1MB+。
# 鍵＝路徑＋大小＋mtime；圖一換檔就失效。上限避免長駐進程字典無限長。
_WINRATE_PHOTO_IDS: Dict[Tuple[str, int, int], str] = {}
_WINRATE_PHOTO_IDS_MAX = 256


def _winrate_photo_token(path: str) -> Tuple[str, int, int]:
    st = os.stat(path)
    return (os.path.abspath(path), int(st.st_size), int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))))


def _winrate_photo_ref(path: str):
    """未改過的快取圖回 file_id；否則回原路徑。"""
    try:
        tok = _winrate_photo_token(path)
    except OSError:
        return path
    return _WINRATE_PHOTO_IDS.get(tok) or path


def _winrate_remember_photo(path: str, sent) -> None:
    photos = getattr(sent, "photo", None) or []
    if not photos:
        return
    fid = str(getattr(photos[-1], "file_id", "") or "")
    if not fid or not path:
        return
    try:
        tok = _winrate_photo_token(path)
    except OSError:
        return
    if len(_WINRATE_PHOTO_IDS) >= _WINRATE_PHOTO_IDS_MAX and tok not in _WINRATE_PHOTO_IDS:
        _WINRATE_PHOTO_IDS.pop(next(iter(_WINRATE_PHOTO_IDS)), None)
    _WINRATE_PHOTO_IDS[tok] = fid


class WayneTelegramBot:
    def __init__(self, token: str = None, chat_id: str = None, db_path: str = None, **kwargs):
        cfg = get_telegram_config()
        self.token = token or cfg.get("token") or os.getenv("TELEGRAM_BOT_TOKEN")
        self.chat_id = chat_id or cfg.get("chat_id") or os.getenv("TELEGRAM_CHAT_ID")
        self.db_path = db_path or get_db_path()
        self.charts_dir = get_charts_dir()
        os.makedirs(self.charts_dir, exist_ok=True)
        init_database(self.db_path)
        ensure_user_trade_logs(self.db_path)
        self.screener = ScreeningEngine(self.db_path)
        self.portfolio_engine = PortfolioEngine(self.db_path)
        # 步驟落盤：Render 重開後按人接續（見 tg_pending）
        from tg_pending import BiaokeHistMap, PendingMap, ensure_tg_pending_table

        ensure_tg_pending_table(self.db_path)
        self._biaoke_hist = BiaokeHistMap(self.db_path)
        self._pending = PendingMap(self.db_path, self._biaoke_hist)
        self._biaoke_hist._pending = self._pending
        self._last_card: Dict[str, str] = {}
        self._lookup_ctx: Dict[str, dict] = {}
        # actor_key（chat_id:uid）隔離，避免同機多用戶互相刪訊息／搶快取
        self._menu_fade_msgs: Dict[str, list] = {}
        self._lookup_fade_msgs: Dict[str, list] = {}
        # actor_key → pack_id → 海選分類訊息
        self._screening_msgs: Dict[str, Dict[str, list]] = {}
        self._help_msgs: Dict[str, list] = {}
        self._lookup_locks: Dict[str, asyncio.Lock] = {}
        # actor → 查股進行到哪（介紹圖／決策卡），進度泡泡跟這裡同步
        self._lookup_op_state: Dict[str, dict] = {}
        self._pending_locks: Dict[str, asyncio.Lock] = {}
        self._screening_running: set[str] = set()
        # 槽位＝actor::kind；五顆（剛脫離零／當沖／隔日沖／勝率買點／洞燭）各一把，
        # 按人分開。同一顆連按仍擋；不同顆互不卡住。壓撐也走同一套，不准再共用 actor 一把。
        self._trade_running: set[str] = set()
        # 洞燭頁跑完前使用者已按離開 → 不准再掛離開鍵／把 pending 拉回
        self._dongzhu_cancel: set[str] = set()
        self._screening_gate = asyncio.Lock()
        # 大盤教具重渲單飛：連按不准疊三輪五張 matplotlib
        self._market_teach_paint_lock = asyncio.Lock()
        # 波浪位階：一人一次；連按不准雙開 prep／paint（第二次會全沒）
        self._wave_locks: Dict[str, asyncio.Lock] = {}
        self._screening_global_owner: str = ""
        self._screening_build_task = None
        # 建檔認領鎖：兩次按在讀快取 await 後同時醒來時，不准各開一輪全掃
        self._screening_build_claim = asyncio.Lock()
        self._menu_fade_gen: Dict[str, int] = {}
        self._menu_pin_msgs: Dict[str, object] = {}
        self._menu_pin_at: Dict[str, float] = {}
        # 重開牆鐘：Telegram 重放崩潰前舊訊時用來作廢（不准晚送海選／飆大）。
        self._boot_wall = time.time()
        # actor → 進行中操作 generation；換鍵／開始就加一，過期結果不准 edit／send。
        self._actor_op_gen: Dict[str, int] = {}
        self._actor_op_kind: Dict[str, str] = {}
        # actor → kind → {gen, wait_msg, stop, task}；海選／飆大各自一則進度，不准互搶。
        self._actor_waits: Dict[str, Dict[str, dict]] = {}
        # actor → 背景出圖／長任務 Task；回主選單必須 cancel，不准晚送。
        self._actor_bg_tasks: Dict[str, list] = {}
        # actor → 飆大多檔結構圖按需會話（名單／預渲快取）；按人才出圖、互不覆蓋。
        self._biaoke_advice_sess: Dict[str, dict] = {}
        try:
            ensure_pr6d2d_tick_loop()
        except Exception:
            logger.debug("PR6D-2D 排程核對略過", exc_info=True)

    @staticmethod
    def _actor_key(
        message=None,
        *,
        user=None,
        chat_id: int | None = None,
        uid: str = "",
    ) -> str:
        if message is not None:
            if not uid:
                uid = WayneTelegramBot._uid_from_message(message)
                ctx = str(_ACTIVE_PHONE_UID.get() or "")
                if ctx:
                    uid = ctx
            if chat_id is None:
                chat_id = int(message.chat_id)
        if user is not None:
            uid = uid or str(getattr(user, "id", "") or "")
        if chat_id is not None and uid:
            return f"{int(chat_id)}:{uid}"
        if uid:
            return str(uid)
        return str(chat_id or "0")

    @staticmethod
    def _trade_slot_key(actor: str, kind: str) -> str:
        return f"{str(actor or '')}::{str(kind or 'trade')}"

    def _ensure_trade_running(self) -> set:
        slots = getattr(self, "_trade_running", None)
        if not isinstance(slots, set):
            self._trade_running = set()
            return self._trade_running
        return slots

    def _trade_slot_try_begin(self, actor: str, kind: str) -> bool:
        """同一人同一顆進行中才擋；不同顆各一把鎖。True＝搶到。"""
        slots = self._ensure_trade_running()
        key = self._trade_slot_key(actor, kind)
        if key in slots:
            return False
        slots.add(key)
        return True

    def _trade_slot_end(self, actor: str, kind: str) -> None:
        self._ensure_trade_running().discard(self._trade_slot_key(actor, kind))

    def _op_state_map(self) -> Dict[str, dict]:
        """查股進度表。測試用 __new__ 沒跑 __init__ 時也要能寫。"""
        state = getattr(self, "_lookup_op_state", None)
        if not isinstance(state, dict):
            self._lookup_op_state = {}
            return self._lookup_op_state
        return state

    def _pending_actor(self, message=None, *, uid: str = "") -> str:
        return self._actor_key(message, uid=uid)

    def _pending_lock(self, actor: str) -> asyncio.Lock:
        lock = self._pending_locks.get(actor)
        if lock is None:
            lock = asyncio.Lock()
            self._pending_locks[actor] = lock
        return lock

    def _clear_actor_menu_state(self, actor: str) -> None:
        """只清這個人的 pending／飆大對話史；不准碰另一人。"""
        key = str(actor or "")
        if not key:
            return
        pending = getattr(self, "_pending", None)
        if pending is not None:
            try:
                pending.pop(key, None)
            except Exception:
                pass
        hist = getattr(self, "_biaoke_hist", None)
        if hist is not None:
            try:
                hist.pop(key, None)
            except Exception:
                pass
        sess = getattr(self, "_biaoke_advice_sess", None)
        if isinstance(sess, dict):
            sess.pop(key, None)

    def _ensure_actor_op_maps(self) -> None:
        if not isinstance(getattr(self, "_actor_op_gen", None), dict):
            self._actor_op_gen = {}
        if not isinstance(getattr(self, "_actor_op_kind", None), dict):
            self._actor_op_kind = {}
        if not isinstance(getattr(self, "_actor_waits", None), dict):
            self._actor_waits = {}
        if not isinstance(getattr(self, "_actor_bg_tasks", None), dict):
            self._actor_bg_tasks = {}
        if not isinstance(getattr(self, "_screening_running", None), set):
            self._screening_running = set()

    def _actor_op_alive(self, actor: str, kind: str = "", gen: int = 0) -> bool:
        """有 kind/gen 時核對兩者；只給 actor 時看是否仍有進行中 kind。"""
        self._ensure_actor_op_maps()
        key = str(actor or "")
        if not key:
            return False
        if kind:
            return (
                int(self._actor_op_gen.get(key) or 0) == int(gen)
                and str(self._actor_op_kind.get(key) or "") == str(kind)
            )
        return bool(str(self._actor_op_kind.get(key) or ""))

    def _message_is_preboot_replay(self, message) -> bool:
        """重開後 Telegram 重放崩潰前舊訊：作廢，不准再跑海選／飆大。"""
        boot = float(getattr(self, "_boot_wall", 0.0) or 0.0)
        if boot <= 0 or message is None:
            return False
        dt = getattr(message, "date", None)
        if dt is None:
            return False
        try:
            ts = float(dt.timestamp())
        except Exception:
            return False
        return ts < (boot - 1.0)

    def _track_actor_bg(self, actor: str, task) -> None:
        """登記可取消的背景 Task（飆大出圖等）。"""
        if task is None:
            return
        self._ensure_actor_op_maps()
        key = str(actor or "")
        if not key:
            return
        bucket = self._actor_bg_tasks.setdefault(key, [])
        bucket.append(task)

    async def _dismiss_progress_now(self, msg) -> None:
        """立刻清掉 LOADING：先 delete，失敗再魔法收起；不准留秒數停住的殘框。"""
        if msg is None:
            return
        try:
            await msg.delete()
            return
        except Exception:
            pass
        await self._magic_dismiss(msg)

    async def _cancel_actor_ops(self, actor: str, *, dismiss: bool = True, keep_msg=None) -> None:
        """作廢這個人進行中的等待框／背景交付；不准碰另一人。

        清舊框不准擋住下一顆鈕的第一則 LOADING：Telegram delete／RetryAfter
        頂多等一小段，其餘背景收。keep_msg＝剛送出的新 LOADING，不准誤刪。
        """
        self._ensure_actor_op_maps()
        key = str(actor or "")
        if not key:
            return
        self._actor_op_gen[key] = int(self._actor_op_gen.get(key) or 0) + 1
        self._actor_op_kind[key] = ""
        slots = (self._actor_waits.pop(key, None) or {}).copy()
        bg = list(self._actor_bg_tasks.pop(key, None) or [])
        # 讓還在跑的海選 finally 自己清；這裡先放行同人重按與飆大。
        self._screening_running.discard(key)
        if getattr(self, "_screening_global_owner", "") == key:
            self._screening_global_owner = ""
        for task in bg:
            try:
                task.cancel()
            except Exception:
                pass
        old_msgs = []
        slot_kinds: list[str] = []
        for _kind, slot in slots.items():
            if not isinstance(slot, dict):
                continue
            slot_kinds.append(str(_kind))
            stop = slot.get("stop")
            task = slot.get("task")
            if stop is not None:
                try:
                    stop.set()
                except Exception:
                    pass
            if task is not None:
                try:
                    task.cancel()
                except Exception:
                    pass
            if dismiss:
                old_msgs.append(slot.get("wait_msg"))
        # 只清「本行程記憶體有登記」的碟列；部署殺死後的 orphan 留給開機／menu delete。
        for k in slot_kinds:
            try:
                self._forget_progress_orphan(key, k)
            except Exception:
                pass
        # 換鍵／取消：清這人所有 trade slot，不准殘「進行中」黏住
        try:
            slots_run = self._ensure_trade_running()
            prefix = f"{key}::"
            for sk in list(slots_run):
                if str(sk).startswith(prefix):
                    slots_run.discard(sk)
        except Exception:
            logger.debug("cancel 清 trade slot 略過", exc_info=True)

        if not dismiss or not old_msgs:
            return

        async def _drop_old() -> None:
            try:
                await asyncio.sleep(0)
            except Exception:
                pass
            for msg in old_msgs:
                if msg is None or msg is keep_msg:
                    continue
                await self._dismiss_progress_now(msg)

        drop = asyncio.create_task(_drop_old())
        try:
            await asyncio.wait_for(asyncio.shield(drop), timeout=0.35)
        except Exception:
            pass

    async def _begin_actor_op(self, actor: str, kind: str, *, keep_msg=None) -> int:
        """換鍵／新開長任務：取消舊等待，發新 generation。"""
        await self._cancel_actor_ops(actor, dismiss=True, keep_msg=keep_msg)
        self._ensure_actor_op_maps()
        key = str(actor or "")
        gen = int(self._actor_op_gen.get(key) or 0) + 1
        self._actor_op_gen[key] = gen
        self._actor_op_kind[key] = str(kind or "")
        return gen

    def _register_actor_wait(
        self,
        actor: str,
        kind: str,
        *,
        gen: int,
        wait_msg,
        stop,
        task,
    ) -> None:
        self._ensure_actor_op_maps()
        key = str(actor or "")
        if not key or not kind:
            return
        bucket = self._actor_waits.setdefault(key, {})
        bucket[str(kind)] = {
            "gen": int(gen),
            "wait_msg": wait_msg,
            "stop": stop,
            "task": task,
        }
        self._remember_progress_orphan(key, str(kind), wait_msg)

    def _unregister_actor_wait(self, actor: str, kind: str, *, gen: int) -> None:
        self._ensure_actor_op_maps()
        key = str(actor or "")
        bucket = self._actor_waits.get(key) or {}
        slot = bucket.get(str(kind))
        if not isinstance(slot, dict):
            return
        if int(slot.get("gen") or 0) != int(gen):
            return
        bucket.pop(str(kind), None)
        if not bucket:
            self._actor_waits.pop(key, None)
        self._forget_progress_orphan(key, str(kind))

    async def _enter_main_menu(
        self,
        message,
        uid: str,
        *,
        silent_keyboard: bool = True,
        clear_pending: bool = True,
    ) -> str:
        """主選單功能入口：清 pending、刪暫態泡泡，必要時靜默刷新鍵盤（不洗版）。"""
        actor = self._actor_key(message, uid=uid)
        if clear_pending:
            self._clear_actor_menu_state(actor)
            await self._cancel_actor_ops(actor, dismiss=True)
        await self._dismiss_menu_transients(actor)
        # 離開飆大／洞燭後面貌可能 layout_ok 仍殘「離開××」→ 一律釘一次主鍵盤
        try:
            await self._pin_reply_menu(message)
            if uid:
                self._mark_menu_layout_ok(uid)
        except Exception:
            if not self._menu_layout_ok(uid):
                await self._refresh_reply_menu(message, uid=uid, silent=silent_keyboard)
        return actor

    async def _dismiss_help_msgs(self, actor_key: str) -> None:
        """重開說明頁時刪掉上一則，避免鍵盤連按堆滿聊天室。"""
        msgs = self._help_msgs.pop(str(actor_key), [])
        for msg in msgs:
            try:
                await msg.delete()
            except Exception:
                pass

    async def _dismiss_menu_transients(self, actor_key: str) -> None:
        """選單刷新提示：主功能開始時立刻刪除，像轉場消失。"""
        msgs = self._menu_fade_msgs.pop(str(actor_key), [])
        for msg in msgs:
            try:
                await msg.delete()
            except Exception:
                pass

    def _track_lookup_fade(self, actor_key: str, msg, role: str) -> None:
        if msg is None:
            return
        self._lookup_fade_msgs.setdefault(str(actor_key), []).append((msg, role))

    def _track_screening_msg(self, actor_key: str, pack_id: str, msg) -> None:
        if msg is None or not pack_id:
            return
        self._screening_msgs.setdefault(str(actor_key), {}).setdefault(str(pack_id), []).append(msg)

    async def _dismiss_screening_section(self, actor_key: str, pack_id: str) -> None:
        """海選該分類的貼紙＋文字塊。"""
        bucket = (self._screening_msgs.get(str(actor_key)) or {}).pop(str(pack_id), [])
        for msg in bucket:
            try:
                await msg.delete()
            except Exception:
                pass

    async def _dismiss_lookup_fades(self, actor_key: str, roles: set | None = None) -> None:
        """查股暫存訊息：圖出來後整批刪除（或只刪 ack／wait）。wait 走魔法消逝。"""
        items = self._lookup_fade_msgs.pop(str(actor_key), [])
        keep: list = []
        for msg, role in items:
            if roles is not None and role not in roles:
                keep.append((msg, role))
                continue
            if role == "wait":
                await self._magic_dismiss(msg)
            else:
                try:
                    await msg.delete()
                except Exception:
                    pass
        if keep:
            self._lookup_fade_msgs[str(actor_key)] = keep

    async def _delete_message(self, msg) -> None:
        if msg is None:
            return
        try:
            await msg.delete()
            try:
                from tg_message_ttl import forget_outbound

                forget_outbound(
                    getattr(msg, "chat_id", None) or getattr(getattr(msg, "chat", None), "id", None),
                    getattr(msg, "message_id", None),
                    db_path=getattr(self, "db_path", "") or "",
                )
            except Exception:
                pass
        except Exception:
            pass

    @staticmethod
    def _magic_dismiss_frames() -> list:
        """等待框收起幀：短字＋方塊溶解，不要 emoji、不要蓋住倒數數字。"""
        return [
            html_escape("\n".join(["完成", "■■■■■■■■■■", "魔法收起"])),
            html_escape("\n".join(["完成", "◆◇◆◇◆◇◆◇◆◇", "· · ·"])),
            html_escape("·"),
        ]

    async def _magic_dismiss(self, msg) -> None:
        """真實結果出來後：短幀動畫再刪，像魔法消逝。刪不掉時不准留下空白「·」。"""
        if msg is None:
            return
        for frame in self._magic_dismiss_frames():
            try:
                await msg.edit_text(frame, parse_mode="HTML")
            except Exception:
                break
            try:
                await asyncio.sleep(0.11)
            except Exception:
                pass
        try:
            await msg.delete()
            try:
                from tg_message_ttl import forget_outbound

                forget_outbound(
                    getattr(msg, "chat_id", None) or getattr(getattr(msg, "chat", None), "id", None),
                    getattr(msg, "message_id", None),
                    db_path=getattr(self, "db_path", "") or "",
                )
            except Exception:
                pass
            return
        except Exception:
            pass
        # delete 失敗時「·」看起來像沒回覆；改成可讀一句再放過。
        try:
            await msg.edit_text(
                html_escape("等待框已結束（可略過這則）"),
                parse_mode="HTML",
            )
        except Exception:
            pass
        try:
            from tg_message_ttl import unprotect_message

            unprotect_message(
                getattr(msg, "chat_id", None) or getattr(getattr(msg, "chat", None), "id", None),
                getattr(msg, "message_id", None),
                db_path=getattr(self, "db_path", "") or "",
            )
        except Exception:
            pass

    async def _transient_status(self, message, text: str, *, reply_markup=None):
        """暫時狀態；完成後呼叫 _delete_message 或 _dismiss_lookup_fades 收起。"""
        try:
            return await message.reply_text(text, reply_markup=reply_markup)
        except Exception:
            logger.debug("暫時狀態送出失敗", exc_info=True)
            return None

    def send_message(self, text: str, chat_id: str = None):
        return self._send_html(chat_id or self.chat_id, text)

    def _icon_btn(self, text: str, callback_data: str, mark_key: str = ""):
        kwargs = {}
        if mark_key:
            try:
                from telegram_cat_marks import load_mark_ids

                eid = load_mark_ids().get(mark_key) or ""
                if eid:
                    kwargs["api_kwargs"] = {"icon_custom_emoji_id": eid}
            except Exception:
                pass
        return InlineKeyboardButton(text, callback_data=callback_data, **kwargs)

    @staticmethod
    def _uid_from_message(message) -> str:
        user = getattr(message, "from_user", None)
        return str(getattr(user, "id", "") or "")

    @staticmethod
    def _uid_from_update(update) -> str:
        """正式 Update 有 effective_user；測試 callback 往往只有 callback_query.from_user。"""
        user = getattr(update, "effective_user", None)
        uid = str(getattr(user, "id", None) or "")
        if uid:
            return uid
        q = getattr(update, "callback_query", None)
        if q is not None:
            uid = str(getattr(getattr(q, "from_user", None), "id", None) or "")
            if uid:
                return uid
        msg = getattr(update, "effective_message", None) or getattr(update, "message", None)
        if msg is not None:
            return WayneTelegramBot._uid_from_message(msg)
        return ""

    def _touch_user(self, uid: str, display_name: str = "") -> None:
        if not telegram_uid_allowed(uid):
            return
        try:
            touch_tg_user(self.db_path, uid, display_name)
        except Exception:
            logger.debug("touch_tg_user failed uid=%s", uid, exc_info=True)

    def _touch_from_update(self, update: Update) -> str:
        uid = self._uid_from_update(update)
        user = getattr(update, "effective_user", None)
        if user is None:
            q = getattr(update, "callback_query", None)
            user = getattr(q, "from_user", None) if q is not None else None
        if uid:
            self._touch_user(uid, getattr(user, "first_name", "") or "")
        return uid

    async def _reject_stranger(self, update: Update) -> bool:
        """陌生人按開始只回「這是私人 Bot」，不進 tg_users、不做事。"""
        uid = self._uid_from_update(update)
        if telegram_uid_allowed(uid):
            return False
        q = getattr(update, "callback_query", None)
        if q is not None:
            try:
                await q.answer("這是私人 Bot", show_alert=True)
            except Exception:
                pass
            return True
        msg = getattr(update, "effective_message", None) or getattr(update, "message", None)
        if msg is not None and hasattr(msg, "reply_text"):
            try:
                await msg.reply_text("這是私人 Bot")
            except Exception:
                pass
        return True

    def _wrap_cmd(self, handler):
        async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE):
            if await self._reject_stranger(update):
                return
            uid = self._touch_from_update(update)
            token = _ACTIVE_PHONE_UID.set(uid)
            try:
                return await handler(update, context)
            finally:
                _ACTIVE_PHONE_UID.reset(token)

        return wrapped

    def _remember_card(self, uid: str, code: str) -> None:
        c = str(code or "").strip()
        if uid and c:
            self._last_card[uid] = c

    def _hit_is_emerging(self, code: str, hits: list | None = None) -> bool:
        rows = hits if hits is not None else lookup_stocks(self.db_path, code)
        return bool(rows) and listing_is_emerging(rows[0])

    def _lookup_quote_budget(self, code: str, hits: list | None = None) -> float:
        """上市櫃維持 2 秒。興櫃要等櫃買當日行情表，不准 2 秒就改畫庫內舊價。"""
        if self._hit_is_emerging(code, hits):
            return _LOOKUP_EMERGING_QUOTE_TIMEOUT
        return _LOOKUP_MIS_TIMEOUT

    def _em_no_listed_html(self, code: str, hits: list | None = None) -> str:
        h = (hits or lookup_stocks(self.db_path, code) or [{}])[0]
        sid = html_escape(h.get("stock_id") or code)
        name = html_escape(h.get("stock_name") or "")
        mkt = html_escape(h.get("market") or "EM")
        try:
            from stock_links import html_stock_anchor

            title = html_stock_anchor(h.get("stock_id") or code, h.get("stock_name") or "", self.db_path)
        except Exception:
            title = f"{sid} {name}".strip()
        return (
            f"{title}\n此檔是<b>興櫃</b>（市場 {mkt}）。"
            "沒有上市櫃集合競價日 K，線圖用櫃買官方<b>日均價</b>／日最高／日最低。"
            "盤後 16:30 會把當天興櫃日表寫進獨立表，不混進上市櫃海選。"
            "三大法人表興櫃沒有就不顯示。有日均價序列就出高低溫度卡＋結構圖＋大量撐壓圖＋當天走勢（非買訊）；介紹圖改圖下可點；導航不在自動相簿裡。"
        )

    def _cache_lookup_ctx(self, uid: str, code: str, ohlc) -> None:
        if not uid or not code or ohlc is None:
            return
        key = f"{uid}:{str(code).strip()}"
        self._lookup_ctx[key] = {"ohlc": ohlc, "ts": time.time()}
        if len(self._lookup_ctx) > 128:
            oldest = sorted(self._lookup_ctx.items(), key=lambda kv: kv[1].get("ts", 0))[:20]
            for k, _ in oldest:
                self._lookup_ctx.pop(k, None)

    def _get_lookup_ohlc(self, uid: str, code: str):
        key = f"{uid}:{str(code).strip()}"
        hit = self._lookup_ctx.get(key)
        if not hit:
            return None
        if time.time() - float(hit.get("ts") or 0) > 900:
            self._lookup_ctx.pop(key, None)
            return None
        return hit.get("ohlc")

    async def _prompt_decision_card(self, message, uid: str):
        from wayne_db import get_user_watchlist

        rows = get_user_watchlist(self.db_path, uid)
        kb = []
        for r in rows[:8]:
            c = str(r.get("stock_code") or "")
            n = str(r.get("stock_name") or "")
            if c:
                kb.append([InlineKeyboardButton(f"{c} {n}".strip()[:22], callback_data=f"d:{c}")])
        self._pending[self._pending_actor(message, uid=uid)] = "dcard"
        await message.reply_html(
            "還沒查過股票，沒有上一檔可重畫。\n"
            "請直接打代號，例如 "
            + LOOKUP_CODE_EXAMPLES_HTML
            + "；或點下面觀察清單。",
            reply_markup=InlineKeyboardMarkup(kb),
        )

    async def decision_card_btn(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        uid = str(update.effective_user.id)
        await self._enter_main_menu(update.message, uid)
        last = self._last_card.get(uid)
        if not last:
            await self._prompt_decision_card(update.message, uid)
            return
        # 立刻走決策卡自己的 LOADING／倒數泡泡（不要外層靜態「產製中」）。
        await self._send_decision_card_quick(update.message, last, uid, skip_wait_msg=False)

    def _menu_compact_on(self, uid: str) -> bool:
        """精簡鍵盤已取消；舊旗不論開過都當沒開。"""
        _ = uid
        return False

    def _set_menu_compact(self, uid: str, on: bool) -> None:
        """精簡鍵盤已取消；寫入無效。"""
        _ = uid, on
        return

    def _reply_menu(self, uid: str = "", *, fast: bool = False):
        """上七下七＋第三排七格（第1綜合篩選、餘空白；流水線鍵盤隱藏）。偉權與哥哥同一套，沒有精簡。

        fast=True：不打未讀庫（釘鍵盤／LOADING 後立刻用），避免空白好幾秒。
        """
        uid = str(uid or _ACTIVE_PHONE_UID.get() or "")
        biaoke_face = MENU_BTN_BIAOKE_FACE
        if not fast:
            try:
                from biaoke_digest import biaoke_button_label

                biaoke_face = biaoke_button_label(
                    str(uid or ""),
                    str(getattr(self, "db_path", "") or ""),
                ) or MENU_BTN_BIAOKE_FACE
            except Exception:
                biaoke_face = MENU_BTN_BIAOKE_FACE
        row1 = [
            KeyboardButton(biaoke_face if t == MENU_BTN_BIAOKE_FACE else t)
            for t in MENU_ROW1
        ]
        rows = [
            row1,
            [KeyboardButton(t) for t in MENU_ROW2],
            [KeyboardButton(t) for t in MENU_ROW3],
        ]
        placeholder = "打股名／代號"
        try:
            return ReplyKeyboardMarkup(
                rows,
                resize_keyboard=True,
                is_persistent=True,
                input_field_placeholder=placeholder,
            )
        except TypeError:
            return ReplyKeyboardMarkup(rows, resize_keyboard=True)

    def _biaoke_reply_menu(self, uid: str = ""):
        """還在飆大：上排「飆大」同一顆改成「離開飆大」。"""
        row1 = [
            KeyboardButton(MENU_BTN_LEAVE_BIAOKE if t == MENU_BTN_BIAOKE_FACE else t)
            for t in MENU_ROW1
        ]
        rows = [
            row1,
            [KeyboardButton(t) for t in MENU_ROW2],
            [KeyboardButton(t) for t in MENU_ROW3],
        ]
        placeholder = "還在飆大。打字＝問飆大。同一顆「離開飆大」回主選單。"
        try:
            return ReplyKeyboardMarkup(
                rows,
                resize_keyboard=True,
                is_persistent=True,
                input_field_placeholder=placeholder,
            )
        except TypeError:
            return ReplyKeyboardMarkup(rows, resize_keyboard=True)

    async def _show_biaoke_leave_key(self, message, uid: str) -> None:
        """內容／大盤鈕用 Inline；離開鈕必須另發 ReplyKeyboard，edit 換不了兩排。

        掛離開鍵＝主鍵盤暫時不是主選單；必須作廢 layout，否則之後按大盤／資金
        會因 layout_ok 跳過重掛，畫面卡在「離開飆大」。
        """
        if uid:
            try:
                self._invalidate_menu_layout(uid)
            except Exception:
                pass
        await message.reply_text(
            "還在飆大。同一顆「離開飆大」回主選單。",
            reply_markup=self._biaoke_reply_menu(uid),
        )

    async def _show_dongzhu_leave_key(self, message, uid: str) -> None:
        """洞燭離開鍵：與飆大同一套——掛離開鍵就作廢主選單 layout。"""
        if uid:
            try:
                self._invalidate_menu_layout(uid)
            except Exception:
                pass
        await message.reply_text(
            "還在洞燭。打『昇達科』自動連動太空AI奇兵，或直接打『族群名』。同一顆「離開洞燭先機」回主選單。",
            reply_markup=self._dongzhu_reply_menu(uid),
        )

    def _dongzhu_reply_menu(self, uid: str = ""):
        """還在洞燭先機：下排最右同一顆改成「離開洞燭先機」。"""
        _ = uid
        row2 = [
            KeyboardButton(MENU_BTN_LEAVE_DONGZHU if t == MENU_BTN_DONGZHU else t)
            for t in MENU_ROW2
        ]
        rows = [
            [KeyboardButton(t) for t in MENU_ROW1],
            row2,
            [KeyboardButton(t) for t in MENU_ROW3],
        ]
        placeholder = "還在洞燭。打『昇達科』自動連動太空AI奇兵，或直接打『族群名』。"
        try:
            return ReplyKeyboardMarkup(
                rows,
                resize_keyboard=True,
                is_persistent=True,
                input_field_placeholder=placeholder,
            )
        except TypeError:
            return ReplyKeyboardMarkup(rows, resize_keyboard=True)

    def _leave_zero_reply_menu(self, uid: str = ""):
        """子鍵已取消；剛脫離零用主選單兩排。"""
        return self._reply_menu(uid)

    def _pressure_tag_keyboard(self, selected: str = ""):
        """壓撐觀察：三種標籤使用者自選（Inline）。"""
        from pressure_support_watch import TAG_LABELS, TAG_ORDER

        row = []
        for tag in TAG_ORDER:
            label = TAG_LABELS[tag]
            mark = "·" if selected and selected == tag else ""
            row.append(
                InlineKeyboardButton(
                    f"{mark}{label}" if mark else label,
                    callback_data=f"ps:{tag}",
                )
            )
        return InlineKeyboardMarkup([row])

    def _pressure_pick_row(self, code: str, name: str = "", tag: str = ""):
        """點股票＝一次三張（壓力區／高低卡／籌碼）；不是一般查股兩張＋大量區。"""
        from tg_layout import stock_btn_label

        c = str(code or "").strip()[:6]
        t = str(tag or "").strip()[:16]
        label = stock_btn_label(c, name or "")
        cb = f"psk:{c}:{t}" if t else f"psk:{c}"
        if len(cb.encode("utf-8")) > 64:
            cb = f"psk:{c}"
        return [
            InlineKeyboardButton(label, callback_data=cb),
            InlineKeyboardButton(MENU_BTN_WATCH, callback_data=f"w:{c}"),
        ]

    def _pressure_hub_keyboard(self, code: str, *, em: bool = False):
        """三張之後圖下鈕：介紹／產業／導航／價值／K線自選，不要一次全塞。"""
        c = str(code or "").strip()[:6]
        k_url = ""
        try:
            from stock_links import kline_page_url

            k_url = _http_url(kline_page_url(c, getattr(self, "db_path", None)))
        except Exception:
            k_url = ""
        if em:
            top = []
            if k_url:
                top.append(InlineKeyboardButton("K線", url=k_url))
            top.append(InlineKeyboardButton("導航圖", callback_data=f"g:{c}"))
            return InlineKeyboardMarkup(
                [
                    top[:3],
                    [
                        InlineKeyboardButton(MENU_BTN_WATCH, callback_data=f"w:{c}"),
                        InlineKeyboardButton("記買入", callback_data=f"b:{c}"),
                    ],
                ]
            )
        row1 = [
            InlineKeyboardButton("介紹圖", callback_data=f"i:{c}"),
            InlineKeyboardButton("產業", callback_data=f"n:{c}"),
            InlineKeyboardButton("導航圖", callback_data=f"g:{c}"),
        ]
        row2 = []
        if k_url:
            row2.append(InlineKeyboardButton("K線", url=k_url))
        try:
            from universe import is_etf_asset

            if not is_etf_asset(stock_id=c):
                row2.append(InlineKeyboardButton("價值", callback_data=f"f:{c}"))
        except Exception:
            row2.append(InlineKeyboardButton("價值", callback_data=f"f:{c}"))
        row2.extend(
            [
                InlineKeyboardButton(MENU_BTN_WATCH, callback_data=f"w:{c}"),
                InlineKeyboardButton("記買入", callback_data=f"b:{c}"),
            ]
        )
        return InlineKeyboardMarkup([row1, row2[:3] if len(row2) > 3 else row2])

    def _pressure_section_keyboard(self, picks=None, selected: str = ""):
        rows = []
        for pair in list(picks or [])[:MAX_PICK_INLINE_ROWS]:
            if isinstance(pair, (list, tuple)):
                code = str((pair[0] if pair else "") or "").strip()
                name = str((pair[1] if len(pair) > 1 else "") or "")
            else:
                code = str(pair or "").strip()
                name = ""
            if code:
                rows.append(self._pressure_pick_row(code, name, selected))
        tag_row = self._pressure_tag_keyboard(selected).inline_keyboard[0]
        rows.append(tag_row)
        return InlineKeyboardMarkup(rows)

    async def _show_pressure_hub(self, message, uid: str = "") -> None:
        """進壓撐觀察先選標籤；不改黃金買點。"""
        uid = str(uid or _ACTIVE_PHONE_UID.get() or "")
        await self._enter_main_menu(message, uid)
        from pressure_support_watch import PRESSURE_HUB_LEAD

        body = (
            "<b>壓撐觀察</b>\n"
            f"<i>{html_escape(PRESSURE_HUB_LEAD)}</i>\n"
            "選標籤看出圖；點股一次三張。"
        )
        await message.reply_html(
            body,
            reply_markup=self._pressure_tag_keyboard(),
            disable_web_page_preview=True,
        )

    async def _run_pressure_support(self, message, tag: str) -> None:
        from pressure_support_watch import TAG_SUBTITLES, normalize_tag, tag_label

        tag = normalize_tag(tag)
        uid = str(
            _ACTIVE_PHONE_UID.get()
            or getattr(getattr(message, "from_user", None), "id", "")
            or ""
        )
        actor = self._actor_key(message, uid=uid)
        slot_kind = "pressure"
        if not tag:
            await self._show_pressure_hub(message, uid)
            return
        if not self._trade_slot_try_begin(actor, slot_kind):
            await message.reply_text(
                "壓撐觀察進行中，請稍候完成後再按。",
                reply_markup=self._reply_menu(uid),
            )
            return
        wait_h = (None, None, None)
        label = tag_label(tag) or "壓撐觀察"
        try:
            await self._enter_main_menu(message, uid)
            wait_h = await self._start_plain_wait(
                message,
                text_fn=lambda s: self._wait_bubble(
                    "壓撐觀察進行中",
                    s,
                    now=f"掃{label}",
                    rest="渲壓力區圖",
                    fill_sec=30.0,
                ),
            )
            try:
                rows = await asyncio.wait_for(
                    asyncio.to_thread(
                        lambda: self.screener.screen_pressure_support(tag)
                    ),
                    timeout=75.0,
                )
            except asyncio.TimeoutError:
                await message.reply_text(
                    "⚠️ 壓撐觀察查詢逾時。請稍後再按一次；若持續發生請回報。",
                    reply_markup=self._reply_menu(uid),
                )
                return
            await self._stop_plain_wait(*wait_h)
            wait_h = (None, None, None)
            subtitle = TAG_SUBTITLES.get(tag, "只觀察，不是買訊。")
            head = (
                f"<b>壓撐觀察・{html_escape(label)}</b>\n"
                f"<i>{html_escape(subtitle)}</i>\n"
                "<i>以下先出壓力區圖（含導航指標）。點股名一次三張。</i>"
            )
            if not rows:
                body = head + "\n<i>最近完整收沒有符合這標籤的檔。</i>"
                await message.reply_html(
                    body,
                    reply_markup=self._pressure_tag_keyboard(tag),
                    disable_web_page_preview=True,
                )
                return
            await message.reply_html(head, disable_web_page_preview=True)
            # 還原 bdda259 舊好：逐檔畫完就送。外層改走 submit_mpl_paint
            #（保留 #492／#493 FreeType 單一 worker）；不准整頁 two_phase。
            # prepare＋memo 在 worker 外：名單連按／點檔三張可命中，少重複進 paint。
            from pressure_support_watch import pressure_card_html
            from vol_zone_chart import (
                prepare_volume_zone,
                render_lookup_vol_result,
                try_lookup_vol_memo,
            )
            from wayne_navigator import submit_mpl_paint

            sent = 0
            picks: list = []
            card_lines: list = []
            show = list(rows[:MAX_PICK_INLINE_ROWS])
            for idx, r in enumerate(show, start=1):
                code = str(r.get("code") or r.get("stock_id") or "").strip()
                name = str(r.get("name") or r.get("stock_name") or "")
                if not code:
                    continue
                picks.append((code, name))
                try:
                    card_lines.append(pressure_card_html(r, idx))
                except Exception:
                    card_lines.append(
                        f"<b>{idx}.</b> {html_escape(code)} {html_escape(name)}"
                        f"　{html_escape(label)}\n<i>只觀察，不是買訊。</i>"
                    )
                out = self._scratch_chart_path(
                    self.charts_dir, code, f"ps_{tag}", uid
                )
                pack = None
                try:
                    pack = await asyncio.to_thread(
                        prepare_volume_zone, code, name, self.db_path, out
                    )
                except Exception:
                    logger.exception("壓撐名單 prepare 略過 code=%s", code)
                    pack = None
                path, cap = "", ""
                try:
                    warm = try_lookup_vol_memo(
                        pack, out, db_path=self.db_path
                    )
                    if warm and warm[0]:
                        path, cap = warm[0], warm[1]
                except Exception:
                    path, cap = "", ""
                if not path:

                    def _render(_c=code, _n=name, _p=out, _pack=pack):
                        # 與查股第 4 張同一入口（橫式＋導航＋5／10／月／季）
                        return render_lookup_vol_result(
                            _c,
                            _n,
                            self.db_path,
                            _p,
                            pack=_pack,
                        )

                    try:
                        path, cap = await asyncio.wait_for(
                            asyncio.wrap_future(submit_mpl_paint(_render)),
                            timeout=60.0,
                        )
                    except Exception:
                        logger.exception("壓撐壓力區圖失敗 code=%s", code)
                        path, cap = "", ""
                kb = InlineKeyboardMarkup(
                    [self._pressure_pick_row(code, name, tag)]
                )
                if path and os.path.isfile(path):
                    try:
                        send_path = self._prepare_lookup_album_photo(path)
                        caption = (cap or f"{code} {name}　{label}（只觀察，不是買訊）")[
                            :900
                        ]
                        with open(send_path, "rb") as f:
                            await message.reply_photo(
                                photo=f, caption=caption, reply_markup=kb
                            )
                        sent += 1
                        try:
                            import matplotlib.pyplot as plt

                            plt.close("all")
                        except Exception:
                            pass
                        gc.collect()
                        await asyncio.sleep(0.05)
                        continue
                    except Exception:
                        logger.exception("壓撐壓力區圖送出失敗 code=%s", code)
                await message.reply_html(
                    f"<b>{html_escape(code)} {html_escape(name)}</b>　"
                    f"{html_escape(label)}\n<i>壓力區圖暫無法出，仍可點檔看三張。</i>",
                    reply_markup=kb,
                    disable_web_page_preview=True,
                )
                try:
                    import matplotlib.pyplot as plt

                    plt.close("all")
                except Exception:
                    pass
                gc.collect()
                await asyncio.sleep(0.05)
            # 名單卡＋三子鈕／點股列：觀察說明與換標籤一次齊
            roster = (
                f"<i>共 {sent}/{len(show)} 張壓力區圖（含導航指標）。"
                "點股名一次三張；換標籤按最下一排。</i>"
            )
            if card_lines:
                roster = roster + "\n\n" + "\n\n".join(card_lines)
            await message.reply_html(
                roster[:3900],
                reply_markup=self._pressure_section_keyboard(picks, tag),
                disable_web_page_preview=True,
            )
        except Exception:
            logger.exception("壓撐觀察查詢失敗")
            await message.reply_text(
                PHONE_BUSY,
                reply_markup=self._reply_menu(uid),
            )
        finally:
            self._trade_slot_end(actor, slot_kind)
            await self._stop_plain_wait(*wait_h)

    async def _send_pressure_stock_trio(self, message, code: str, tag: str = "") -> None:
        """點股票一次三張：①壓力區（含導航指標）②高低溫度卡 ③籌碼。"""
        from pressure_support_watch import normalize_tag, tag_label
        from vol_zone_chart import render_lookup_vol_result
        from wayne_navigator import NavigatorEngine, render_decision_card_png

        code = str(code or "").strip()
        uid = str(
            _ACTIVE_PHONE_UID.get()
            or getattr(getattr(message, "from_user", None), "id", "")
            or ""
        )
        tag = normalize_tag(tag)
        tag_l = tag_label(tag) if tag else "壓撐觀察"
        if not code:
            return
        hits = lookup_stocks(self.db_path, code)
        is_em = self._hit_is_emerging(code, hits)
        self._remember_card(uid, code)
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "壓撐三張進行中",
                s,
                now="壓力區",
                rest="高低卡＋籌碼",
                fill_sec=35.0,
            ),
        )
        hub = self._pressure_hub_keyboard(code, em=is_em)
        try:
            name = ""
            if hits:
                name = str(hits[0].get("stock_name") or "")

            # 盤中疊價與查股同一套 MIS 預取；休市／非合併窗回 None＝官方收臉
            live_rt = None
            try:
                live_rt = await asyncio.wait_for(
                    asyncio.to_thread(self._prefetch_mis_quote, code, hits),
                    timeout=self._lookup_quote_budget(code, hits),
                )
            except Exception:
                live_rt = None

            def _build_card(_live=live_rt):
                engine = NavigatorEngine(self.db_path)
                card = engine.get_decision_card(
                    code,
                    lookback=20,
                    merge_live=True,
                    live_quote=_live,
                )
                if isinstance(card, dict):
                    try:
                        from broker_points import attach_main_cost

                        attach_main_cost(card, self.db_path, fetch=False)
                    except Exception:
                        pass
                    card.pop("_ohlc", None)
                return card

            card = {}
            try:
                card = await asyncio.wait_for(
                    asyncio.to_thread(_build_card), timeout=_CARD_BUILD_TIMEOUT
                )
            except Exception:
                logger.exception("壓撐高低卡失敗 code=%s", code)
                card = {}
            if not isinstance(card, dict) or card.get("error"):
                card = {}
            name = _stock_caption_name(card, code) if card else (name or code)
            vol_path = self._scratch_chart_path(
                self.charts_dir, code, "ps_trio_vz", uid
            )
            card_path = self._scratch_chart_path(
                self.charts_dir, code, "ps_trio_card", uid
            )
            chips_path = self._scratch_chart_path(
                self.charts_dir, code, "ps_trio_chips", uid
            )

            # 壓力區／高低卡／籌碼共用一把 FreeType 鎖＋單一 paint worker。
            # 不准 create_task 三線並行：等鎖時間會被 wait_for 算進逾時，
            # 逾時後執行緒仍占鎖，下一檔（含查股）全面掛。
            from vol_zone_chart import prepare_volume_zone, try_lookup_vol_memo
            from wayne_navigator import submit_mpl_paint, try_decision_card_memo

            vz_pack = None
            try:
                vz_pack = await asyncio.to_thread(
                    prepare_volume_zone,
                    code,
                    name,
                    self.db_path,
                    vol_path,
                )
            except Exception:
                logger.exception("壓撐三張・壓力區 prepare 略過 code=%s", code)
                vz_pack = None

            def _vz(_pack=vz_pack):
                # 與查股第 4 張同一入口（橫式＋導航＋5／10／月／季）
                return render_lookup_vol_result(
                    code,
                    name,
                    self.db_path,
                    vol_path,
                    card=card or None,
                    pack=_pack,
                )

            def _card_png():
                if not card:
                    return ""
                return render_decision_card_png(card, card_path) or ""

            def _chips():
                if is_em:
                    return ""
                return generate_chips_image(code, self.db_path, chips_path) or ""

            async def _paint_one(fn, timeout_s):
                fut = submit_mpl_paint(fn)
                return await _await_lookup_paint(fut, timeout_s)

            vz_path, vz_cap = "", ""
            try:
                warm_vz = try_lookup_vol_memo(
                    vz_pack,
                    vol_path,
                    card=card or None,
                    db_path=self.db_path,
                )
                if warm_vz and warm_vz[0]:
                    vz_path, vz_cap = warm_vz[0], warm_vz[1]
                else:
                    vz_path, vz_cap = await _paint_one(_vz, _LOOKUP_PNG_TIMEOUT)
            except Exception:
                logger.exception("壓撐三張・壓力區產圖失敗 code=%s", code)
                vz_path, vz_cap = "", ""
            await self._stop_plain_wait(*wait_h)
            wait_h = (None, None, None)
            live_note = ""
            if isinstance(card, dict) and card.get("is_live"):
                live_note = "・盤中即時"
            if (
                vz_path
                and os.path.isfile(vz_path)
                and self._png_looks_ok(vz_path, min_h=500)
            ):
                try:
                    send_path = self._prepare_lookup_album_photo(vz_path)
                    with open(send_path, "rb") as f:
                        await message.reply_photo(
                            photo=f,
                            caption=(
                                vz_cap
                                or f"{code} 壓力區・{tag_l}{live_note}（只觀察，不是買訊）"
                            )[:900],
                        )
                except Exception:
                    logger.exception("壓撐三張・壓力區送出失敗")
            else:
                await message.reply_text(
                    f"{code} 壓力區圖空白／未畫完，請再按一次。"
                )
            cpath = ""
            try:
                if card:
                    cpath = try_decision_card_memo(card, card_path) or ""
                if not cpath:
                    cpath = await _paint_one(_card_png, _LOOKUP_PNG_TIMEOUT)
            except Exception:
                logger.exception("壓撐三張・高低卡產圖失敗 code=%s", code)
                cpath = ""
            if (
                cpath
                and os.path.isfile(cpath)
                and self._png_looks_ok(cpath, min_h=500)
            ):
                try:
                    send_path = self._prepare_lookup_album_photo(cpath)
                    with open(send_path, "rb") as f:
                        await message.reply_photo(
                            photo=f,
                            caption=f"{name}　高低溫度卡{live_note}",
                        )
                except Exception:
                    logger.exception("壓撐三張・高低卡送出失敗")
            else:
                await message.reply_text(
                    f"{code} 高低溫度卡空白／未畫完，請再按一次。"
                )
            chip_img = ""
            try:
                if not is_em:
                    from chips import try_chips_memo

                    chip_img = try_chips_memo(code, self.db_path, chips_path) or ""
                if not chip_img:
                    chip_img = await _paint_one(_chips, _LOOKUP_PNG_TIMEOUT)
            except Exception:
                logger.exception("壓撐三張・籌碼產圖失敗 code=%s", code)
                chip_img = ""
            if (
                chip_img
                and os.path.isfile(chip_img)
                and self._png_looks_ok(chip_img, min_h=400)
            ):
                try:
                    send_path = self._prepare_lookup_album_photo(chip_img)
                    with open(send_path, "rb") as f:
                        await message.reply_photo(
                            photo=f,
                            caption="籌碼（張）",
                            reply_markup=hub,
                        )
                except Exception:
                    await message.reply_text("籌碼圖送出失敗", reply_markup=hub)
            else:
                note = (
                    "興櫃無三大法人籌碼圖。"
                    if is_em
                    else "籌碼圖空白／未畫完，請再按一次。"
                )
                await message.reply_text(note, reply_markup=hub)
        except Exception:
            logger.exception("壓撐三張失敗 code=%s", code)
            await message.reply_text(PHONE_BUSY, reply_markup=self._reply_menu(uid))
        finally:
            await self._stop_plain_wait(*wait_h)

    async def pressure_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        uid = str(
            _ACTIVE_PHONE_UID.get()
            or getattr(getattr(update, "effective_user", None), "id", "")
            or ""
        )
        await self._show_pressure_hub(update.message, uid)

    async def _show_leave_zero_keys(self, message, uid: str) -> None:
        del message, uid
        return

    def _menu_uid_from_message(self, message, uid: str = "") -> str:
        if uid:
            return str(uid)
        ctx = str(_ACTIVE_PHONE_UID.get() or "")
        if ctx:
            return ctx
        try:
            return str(getattr(message.from_user, "id", "") or "")
        except Exception:
            return ""

    _MENU_PIN_COOLDOWN_S = 12.0

    def _menu_pin_is_fresh(self, actor: str) -> bool:
        key = str(actor or "")
        if not key:
            return False
        stamp = (getattr(self, "_menu_pin_at", None) or {}).get(key)
        if stamp is None:
            return False
        try:
            return (time.monotonic() - float(stamp)) < float(self._MENU_PIN_COOLDOWN_S)
        except (TypeError, ValueError):
            return False

    def _note_menu_pin(self, actor: str) -> None:
        key = str(actor or "")
        if not key:
            return
        if not isinstance(getattr(self, "_menu_pin_at", None), dict):
            self._menu_pin_at = {}
        self._menu_pin_at[key] = time.monotonic()

    def _unstick_biaoke_when_pinning_main(self, actor: str) -> None:
        """釘主選單＝離開飆大視窗。不准鍵盤已是主選單、pending 還卡 biaoke:chat。"""
        key = str(actor or "")
        if not key:
            return
        pending = getattr(self, "_pending", None)
        if pending is None:
            return
        cur = str(pending.get(key) or "")
        if cur in ("biaoke:chat", "biaoke:ask"):
            try:
                pending.pop(key, None)
            except Exception:
                pass
            hist = getattr(self, "_biaoke_hist", None)
            if hist is not None:
                try:
                    hist.pop(key, None)
                except Exception:
                    pass

    async def _pin_reply_menu(self, message) -> None:
        """把兩排主選單釘在輸入框區；訊息必須留下，刪掉會讓許多客戶端把鍵盤一起收掉。

        注意：Telegram editMessageText 只能改文字／Inline，不能更新 ReplyKeyboard。
        要換兩排按鈕內容，一定要新發一則帶 reply_markup 的訊息。
        同一人冷卻內最多一則「主選單已掛上」，避免海選 LOADING 與 /menu 連刷。
        """
        actor = self._actor_key(message)
        self._unstick_biaoke_when_pinning_main(actor)
        if self._menu_pin_is_fresh(actor):
            return
        prev = getattr(self, "_menu_pin_msgs", None)
        if prev is None:
            self._menu_pin_msgs = {}
            prev = self._menu_pin_msgs
        uid = self._menu_uid_from_message(message)
        markup = self._reply_menu(uid, fast=True)
        # 「·」在手機上是空白氣泡；釘鍵盤必須有看得懂的字。
        for text in ("主選單已掛上", "主選單"):
            try:
                pin = await message.reply_text(text, reply_markup=markup)
                self._menu_pin_msgs[actor] = pin
                self._note_menu_pin(actor)
                return
            except Exception:
                continue
        logger.exception("pin reply menu 失敗")

    @staticmethod
    def _scratch_chart_path(charts_dir: str, code: str, kind: str, uid: str = "") -> str:
        """每人每次出圖用獨立檔名，避免哥哥／偉權同時查同一檔互相覆蓋。"""
        from wayne_navigator import unique_chart_path

        return unique_chart_path(charts_dir, code, kind, uid)

    def _menu_layout_ok(self, uid: str) -> bool:
        from wayne_db import get_cached_data

        row = get_cached_data(f"tg_menu_layout:{uid}", self.db_path)
        return bool(row and str(row.get("content") or "") == MENU_LAYOUT_VERSION)

    def _mark_menu_layout_ok(self, uid: str) -> None:
        from wayne_db import set_cached_data

        set_cached_data(
            f"tg_menu_layout:{uid}",
            "menu",
            MENU_LAYOUT_VERSION,
            db_path=self.db_path,
        )

    def _invalidate_menu_layout(self, uid: str) -> None:
        from wayne_db import set_cached_data

        set_cached_data(f"tg_menu_layout:{uid}", "menu", "0", db_path=self.db_path)

    async def _refresh_reply_menu(self, message, *, uid: str = "", silent: bool = False):
        """重掛兩排主選單。絕不送 Remove、也不刪帶鍵盤的訊息（刪了鍵盤會跟著消失）。

        silent 也必須新發帶 ReplyKeyboard 的訊息——edit 換不了按鈕（舊「選單」不會變「連買區」）。
        """
        await self._dismiss_menu_transients(self._actor_key(message, uid=uid))
        uid = str(uid or self._menu_uid_from_message(message))
        actor = self._actor_key(message, uid=uid)
        self._unstick_biaoke_when_pinning_main(actor)
        text = (
            "三排已更新：①勝率買點…資金輪動　②波浪位階…洞燭先機　③綜合篩選。點輸入列旁邊四格 ⌨️。"
            if silent
            else "主選單已掛上（輸入列旁邊四格鍵盤圖示展開三排；第三排有綜合篩選）。"
        )
        try:
            pin = await message.reply_text(text, reply_markup=self._reply_menu(uid))
            if getattr(self, "_menu_pin_msgs", None) is None:
                self._menu_pin_msgs = {}
            self._menu_pin_msgs[actor] = pin
            self._note_menu_pin(actor)
        except Exception:
            logger.exception("掛上新選單失敗")
            await self._pin_reply_menu(message)
        if uid:
            self._mark_menu_layout_ok(uid)

    async def _ensure_reply_menu_if_needed(
        self, message, uid: str, *, silent: bool = True
    ) -> None:
        """版面過期時刷新鍵盤；功能按鈕預設靜默，避免與專頁內容同時出現。"""
        if self._menu_layout_ok(uid):
            return
        await self._refresh_reply_menu(message, uid=uid, silent=silent)

    async def _force_reply_menu(self, message, uid: str) -> None:
        """/menu：一律重掛兩排鍵盤（不刪訊息，避免鍵盤被客戶端收掉）。"""
        self._invalidate_menu_layout(uid)
        await self._refresh_reply_menu(message, uid=uid, silent=False)

    def _streak_kind_inline(self, market: str = "ALL"):
        from buy_streak import KIND_BTN

        m = str(market or "ALL").strip() or "ALL"
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(KIND_BTN["foreign"], callback_data=f"fb:k:foreign:{m}"),
                    InlineKeyboardButton(KIND_BTN["trust"], callback_data=f"fb:k:trust:{m}"),
                    InlineKeyboardButton(KIND_BTN["both"], callback_data=f"fb:k:both:{m}"),
                ],
                [InlineKeyboardButton("回主選單", callback_data="fb:home")],
            ]
        )

    def _streak_days_inline(self, kind: str, market: str, days: list[int]):
        k = str(kind or "").strip()
        m = str(market or "").strip() or "ALL"
        rows = []
        row = []
        for n in days:
            row.append(InlineKeyboardButton(str(n), callback_data=f"fb:d:{k}:{m}:{int(n)}"))
            if len(row) == 5:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append(
            [
                InlineKeyboardButton("上一步", callback_data=f"fb:back:kind:{m}"),
                InlineKeyboardButton("回主選單", callback_data="fb:home"),
            ]
        )
        return InlineKeyboardMarkup(rows)

    def _streak_pick_inline(self, rows_data, *, kind: str, market: str, days: int, offset: int, has_prev: bool, has_next: bool):
        from buy_streak import PAGE_SIZE

        kb = []
        for item in rows_data:
            c = str(item.stock_id).strip()[:6]
            kb.append(
                [
                    InlineKeyboardButton(f"{c} {item.name}".strip()[:22], callback_data=f"k:{c}"),
                    InlineKeyboardButton("籌碼", callback_data=f"h:{c}"),
                ]
            )
        nav = []
        if has_prev:
            nav.append(
                InlineKeyboardButton(
                    "上一頁",
                    callback_data=f"fb:p:{kind}:{market}:{int(days)}:{max(0, int(offset) - PAGE_SIZE)}",
                )
            )
        if has_next:
            nav.append(
                InlineKeyboardButton(
                    "下一頁",
                    callback_data=f"fb:p:{kind}:{market}:{int(days)}:{int(offset) + PAGE_SIZE}",
                )
            )
        if nav:
            kb.append(nav)
        kb.append(
            [
                InlineKeyboardButton("上一步", callback_data=f"fb:back:days:{kind}:{market}"),
                InlineKeyboardButton("回主選單", callback_data="fb:home"),
            ]
        )
        return InlineKeyboardMarkup(kb)

    def _streak_em_inline(self):
        return InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("改看上市櫃", callback_data="fb:uni:ALL")],
                [InlineKeyboardButton("興櫃海選", callback_data="em:go")],
                [InlineKeyboardButton("回主選單", callback_data="fb:home")],
            ]
        )

    async def _streak_send_step(self, message, html: str, *, inline) -> None:
        """精靈步驟只掛訊息下方 Inline；輸入列維持兩排主選單，不要複製同一排按鈕。"""
        await message.reply_html(html, reply_markup=inline, disable_web_page_preview=True)

    async def streak_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        uid = str(update.effective_user.id)
        actor = self._actor_key(update.message, uid=uid)
        self._pending.pop(actor, None)
        await self._dismiss_menu_transients(actor)
        await self._start_buy_streak(update.message, uid)

    async def _start_buy_streak(self, message, uid: str) -> None:
        actor = self._actor_key(message, uid=uid)
        await self._streak_show_kind(message, uid, actor, "ALL")

    async def _streak_show_kind(self, message, uid: str, actor: str, market: str = "ALL") -> None:
        from buy_streak import MARKET_ALL, MARKET_EM

        market = str(market or MARKET_ALL).strip().upper() or MARKET_ALL
        if market == MARKET_EM:
            await self._streak_show_emerging(message, uid, actor)
            return
        self._pending[actor] = f"fbuy:kind:{MARKET_ALL}"
        await self._streak_send_step(
            message,
            "<b>連買區</b>\n"
            "<i>只觀察法人連買天數，不是買訊；要買看勝率買點＋藍▲紅框。</i>\n"
            "興櫃沒有官方法人表，這裡只看上市櫃。\n"
            "點訊息下方選哪一種連買。\n"
            "• <b>外資</b>＝外資連續買超\n"
            "• <b>投信</b>＝投信連續買超\n"
            "• <b>外資+投信</b>＝同一天兩家都買超，再連起來算天數",
            inline=self._streak_kind_inline(MARKET_ALL),
        )

    async def _streak_show_emerging(self, message, uid: str, actor: str) -> None:
        from buy_streak import EM_NO_CHIPS_HTML

        self._pending[actor] = "fbuy:em"
        await self._streak_send_step(
            message,
            EM_NO_CHIPS_HTML,
            inline=self._streak_em_inline(),
        )

    async def _restore_main_menu(self, message, uid: str) -> None:
        actor = self._actor_key(message, uid=uid)
        self._clear_actor_menu_state(actor)
        await self._cancel_actor_ops(actor, dismiss=True)
        text = "已回到三排主選單。"
        await message.reply_html(text, reply_markup=self._reply_menu(uid))
        if uid:
            try:
                self._mark_menu_layout_ok(uid)
            except Exception:
                pass

    async def _leave_biaoke(self, message, uid: str) -> None:
        """用完飆大：清對話狀態、把鍵盤換回三排主選單。兩人同一顆。"""
        actor = self._actor_key(message, uid=uid)
        self._clear_actor_menu_state(actor)
        await self._cancel_actor_ops(actor, dismiss=True)
        await message.reply_html(
            "已離開<b>飆大</b>。下面三排是主選單。打代號會出高低溫度卡＋結構圖＋大量撐壓圖＋當天走勢（介紹圖在圖下可點）。",
            reply_markup=self._reply_menu(uid),
        )
        if uid:
            try:
                self._mark_menu_layout_ok(uid)
            except Exception:
                pass

    async def _leave_dongzhu(self, message, uid: str) -> None:
        """用完洞燭先機：對齊離開飆大——清 pending＋取消進行中、換回三排主選單。"""
        actor = self._actor_key(message, uid=uid)
        try:
            cancel = getattr(self, "_dongzhu_cancel", None)
            if not isinstance(cancel, set):
                self._dongzhu_cancel = set()
                cancel = self._dongzhu_cancel
            cancel.add(actor)
        except Exception:
            pass
        try:
            self._trade_slot_end(actor, "dongzhu")
        except Exception:
            pass
        self._clear_actor_menu_state(actor)
        await self._cancel_actor_ops(actor, dismiss=True)
        await message.reply_html(
            "已離開<b>洞燭先機</b>。下面三排是主選單。打代號會出高低溫度卡＋結構圖＋大量撐壓圖＋當天走勢（介紹圖在圖下可點）。",
            reply_markup=self._reply_menu(uid),
        )
        if uid:
            try:
                self._mark_menu_layout_ok(uid)
            except Exception:
                pass

    async def _keep_dongzhu_shell(self, message, uid: str) -> None:
        """看產業／高低卡／介紹卡後仍留在洞燭，不准跳去查股狀態。"""
        actor = self._actor_key(message, uid=uid)
        if str(self._pending.get(actor) or "") != "dongzhu":
            return
        await self._show_dongzhu_leave_key(message, uid)

    async def _handle_buy_streak(
        self, message, uid: str, pending: str, text: str, *, actor: str
    ) -> bool:
        from buy_streak import (
            MARKET_ALL,
            MARKET_EM,
            PAGE_SIZE,
            parse_days,
            parse_kind,
            parse_stock_code,
            parse_universe,
        )

        parts = (pending or "").split(":")
        if not parts or parts[0] != "fbuy":
            return False

        if text == MENU_BTN_BACK_MAIN:
            await self._restore_main_menu(message, uid)
            return True
        if text == MENU_BTN_BACK_STEP:
            step = parts[1] if len(parts) > 1 else "uni"
            if step in ("uni",):
                await self._restore_main_menu(message, uid)
            elif step in ("kind", "em", "mkt"):
                await self._start_buy_streak(message, uid)
            elif step == "days":
                await self._streak_show_kind(message, uid, actor, MARKET_ALL)
            elif step == "pick":
                kind = parts[2] if len(parts) > 2 else ""
                market = parts[3] if len(parts) > 3 else MARKET_ALL
                await self._streak_show_days(message, uid, actor, kind, market)
            else:
                await self._start_buy_streak(message, uid)
            return True

        step = parts[1] if len(parts) > 1 else "uni"
        if step == "uni":
            uni = parse_universe(text)
            if uni == MARKET_EM:
                await self._streak_show_emerging(message, uid, actor)
                return True
            if uni == MARKET_ALL:
                await self._streak_show_kind(message, uid, actor, MARKET_ALL)
                return True
            kind = parse_kind(text)
            if kind:
                await self._streak_show_days(message, uid, actor, kind, MARKET_ALL)
                return True
            if _text_escapes_pending(text):
                return False
            await self._start_buy_streak(message, uid)
            return True

        if step == "em":
            uni = parse_universe(text)
            if uni == MARKET_ALL or text in ("改看上市櫃", "上市櫃"):
                await self._streak_show_kind(message, uid, actor, MARKET_ALL)
                return True
            if uni == MARKET_EM:
                await self._streak_show_emerging(message, uid, actor)
                return True
            if _text_escapes_pending(text):
                return False
            await self._streak_show_emerging(message, uid, actor)
            return True

        if step == "kind":
            uni = parse_universe(text)
            if uni == MARKET_EM:
                await self._streak_show_emerging(message, uid, actor)
                return True
            kind = parse_kind(text)
            if not kind:
                if _text_escapes_pending(text):
                    return False
                await self._streak_show_kind(message, uid, actor, MARKET_ALL)
                return True
            await self._streak_show_days(message, uid, actor, kind, MARKET_ALL)
            return True

        if step == "mkt":
            kind = parts[2] if len(parts) > 2 else ""
            await self._streak_show_days(message, uid, actor, kind, MARKET_ALL)
            return True

        if step == "days":
            kind = parts[2] if len(parts) > 2 else ""
            market = parts[3] if len(parts) > 3 else MARKET_ALL
            if str(market).upper() == MARKET_EM:
                await self._streak_show_emerging(message, uid, actor)
                return True
            days = parse_days(text)
            if days is None:
                if _text_escapes_pending(text):
                    return False
                await self._streak_show_days(message, uid, actor, kind, MARKET_ALL)
                return True
            await self._streak_show_stocks(
                message, uid, actor, kind, MARKET_ALL, days, offset=0
            )
            return True

        if step == "pick":
            kind = parts[2] if len(parts) > 2 else ""
            market = parts[3] if len(parts) > 3 else MARKET_ALL
            days = int(parts[4]) if len(parts) > 4 and str(parts[4]).isdigit() else 0
            offset = int(parts[5]) if len(parts) > 5 and str(parts[5]).isdigit() else 0
            if text == MENU_BTN_NEXT_PAGE:
                await self._streak_show_stocks(
                    message, uid, actor, kind, market, days, offset=offset + PAGE_SIZE
                )
                return True
            if text == MENU_BTN_PREV_PAGE:
                await self._streak_show_stocks(
                    message, uid, actor, kind, market, days, offset=max(0, offset - PAGE_SIZE)
                )
                return True
            code = parse_stock_code(text)
            if not code:
                hits = lookup_stocks(self.db_path, text.split()[0].strip()) if text else []
                if hits_need_picker(hits):
                    self._pending[actor] = f"fbuy:pick:{kind}:{market}:{days}:{offset}"
                    await message.reply_html(
                        self._hits_list_html(hits),
                        reply_markup=self._hits_keyboard(hits),
                        disable_web_page_preview=True,
                    )
                    return True
                if len(hits) == 1:
                    code = str(hits[0]["stock_id"])
            if not code:
                if _text_escapes_pending(text):
                    return False
                self._pending[actor] = f"fbuy:pick:{kind}:{market}:{days}:{offset}"
                await message.reply_html(
                    "請點名單下方的股名，或打代號。",
                    disable_web_page_preview=True,
                )
                return True
            self._pending[actor] = f"fbuy:pick:{kind}:{market}:{days}:{offset}"
            await self._send_card_to(message, code, uid)
            return True

        return False

    async def _handle_buy_streak_callback(self, q, uid: str, data: str) -> None:
        """連買精靈只掛訊息下方 Inline；輸入列維持兩排主選單。"""
        from buy_streak import MARKET_ALL, MARKET_EM

        actor = self._actor_key(q.message, uid=uid)
        parts = (data or "").split(":")
        try:
            await q.answer()
        except Exception:
            pass
        if len(parts) < 2:
            return
        op = parts[1]
        if op == "home":
            await self._restore_main_menu(q.message, uid)
            return
        if op == "uni":
            market = parts[2] if len(parts) > 2 else MARKET_ALL
            if str(market).upper() == MARKET_EM:
                await self._streak_show_emerging(q.message, uid, actor)
            else:
                await self._streak_show_kind(q.message, uid, actor, MARKET_ALL)
            return
        if op == "back":
            dest = parts[2] if len(parts) > 2 else "uni"
            if dest == "uni":
                await self._start_buy_streak(q.message, uid)
                return
            if dest == "kind":
                await self._streak_show_kind(q.message, uid, actor, MARKET_ALL)
                return
            if dest == "days":
                kind = parts[3] if len(parts) > 3 else ""
                market = parts[4] if len(parts) > 4 else MARKET_ALL
                await self._streak_show_days(q.message, uid, actor, kind, market)
                return
            if dest == "mkt":
                await self._start_buy_streak(q.message, uid)
                return
            await self._start_buy_streak(q.message, uid)
            return
        if op == "kind":
            await self._start_buy_streak(q.message, uid)
            return
        if op == "k" and len(parts) > 2:
            kind = parts[2]
            market = parts[3] if len(parts) > 3 else MARKET_ALL
            if kind not in ("foreign", "trust", "both"):
                await self._start_buy_streak(q.message, uid)
                return
            if str(market).upper() == MARKET_EM:
                await self._streak_show_emerging(q.message, uid, actor)
                return
            await self._streak_show_days(q.message, uid, actor, kind, MARKET_ALL)
            return
        if op == "m" and len(parts) > 3:
            kind = parts[2]
            await self._streak_show_days(q.message, uid, actor, kind, MARKET_ALL)
            return
        if op == "d" and len(parts) > 4:
            kind = parts[2]
            market = parts[3]
            try:
                days = int(parts[4])
            except ValueError:
                days = 0
            if days < 2:
                await self._streak_show_days(q.message, uid, actor, kind, market)
                return
            await self._streak_show_stocks(
                q.message, uid, actor, kind, market, days, offset=0
            )
            return
        if op == "p" and len(parts) > 5:
            kind = parts[2]
            market = parts[3]
            try:
                days = int(parts[4])
                offset = int(parts[5])
            except ValueError:
                await self._streak_show_days(q.message, uid, actor, kind, market)
                return
            await self._streak_show_stocks(
                q.message, uid, actor, kind, market, days, offset=max(0, offset)
            )
            return

    async def _streak_show_days(self, message, uid: str, actor: str, kind: str, market: str) -> None:
        from buy_streak import KIND_LABEL, MARKET_ALL, MARKET_EM, load_snapshot

        market = str(market or MARKET_ALL).strip().upper() or MARKET_ALL
        if market == MARKET_EM:
            await self._streak_show_emerging(message, uid, actor)
            return
        market = MARKET_ALL
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "連買區進行中", s, now="整理天數", rest="列出股票", fill_sec=20.0
            ),
        )
        try:
            snap = await asyncio.wait_for(
                asyncio.to_thread(load_snapshot, self.db_path, kind, market),
                timeout=25.0,
            )
        except Exception:
            logger.exception("連買名單失敗 kind=%s market=%s", kind, market)
            await self._stop_plain_wait(*wait_h)
            await self._streak_send_step(
                message,
                PHONE_BUSY,
                inline=self._streak_kind_inline(MARKET_ALL),
            )
            self._pending[actor] = f"fbuy:kind:{MARKET_ALL}"
            return
        await self._stop_plain_wait(*wait_h)
        self._pending[actor] = f"fbuy:days:{kind}:{market}"
        days = snap.days_menu()
        as_of = snap.as_of
        try:
            from trading_calendar import format_trading_date_zh

            as_of_s = format_trading_date_zh(as_of)
        except Exception:
            as_of_s = f"{as_of[:4]}/{as_of[4:6]}/{as_of[6:8]}" if len(as_of) == 8 else (as_of or "—")
        title = f"<b>{KIND_LABEL.get(kind, kind)} · 上市櫃</b>"
        stale_line = ""
        try:
            from buy_streak import chip_stale_warn_html

            stale_line = chip_stale_warn_html(as_of, self.db_path)
        except Exception:
            stale_line = ""
        if not days:
            body = f"{title}\n截至 {as_of_s}。目前沒有連續買超 2 天以上的股票。"
            if stale_line:
                body += f"\n<i>{stale_line}</i>"
            await self._streak_send_step(
                message,
                body,
                inline=self._streak_kind_inline(MARKET_ALL),
            )
            self._pending[actor] = f"fbuy:kind:{MARKET_ALL}"
            return
        body = (
            f"{title}\n"
            f"截至 {as_of_s} 官方籌碼。目前最長 <b>{snap.max_days}</b> 天。\n"
        )
        if stale_line:
            body += f"<i>{stale_line}</i>\n"
        body += "請點訊息下方天數。名單是「剛好連買這麼多天」（不是以上）。"
        await self._streak_send_step(
            message,
            body,
            inline=self._streak_days_inline(kind, market, days),
        )

    async def _streak_show_stocks(
        self,
        message,
        uid: str,
        actor: str,
        kind: str,
        market: str,
        days: int,
        *,
        offset: int = 0,
    ) -> None:
        from buy_streak import PAGE_SIZE, MARKET_ALL, MARKET_EM, format_list_html, load_snapshot, page_bounds

        market = str(market or MARKET_ALL).strip().upper() or MARKET_ALL
        if market == MARKET_EM:
            await self._streak_show_emerging(message, uid, actor)
            return
        market = MARKET_ALL

        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "連買區進行中", s, now="列出股票", rest="推送名單", fill_sec=20.0
            ),
        )
        try:
            snap = await asyncio.wait_for(
                asyncio.to_thread(load_snapshot, self.db_path, kind, market),
                timeout=25.0,
            )
        except Exception:
            logger.exception("連買清單失敗")
            await self._stop_plain_wait(*wait_h)
            await message.reply_html(PHONE_BUSY, reply_markup=self._keyboard())
            return
        await self._stop_plain_wait(*wait_h)
        rows = snap.stocks(days)
        off, has_prev, has_next = page_bounds(len(rows), offset, PAGE_SIZE)
        chunk = rows[off : off + PAGE_SIZE]
        self._pending[actor] = f"fbuy:pick:{kind}:{market}:{days}:{off}"
        html = format_list_html(snap, days, self.db_path, offset=off, limit=PAGE_SIZE)
        inline = self._streak_pick_inline(
            chunk,
            kind=kind,
            market=market,
            days=days,
            offset=off,
            has_prev=has_prev,
            has_next=has_next,
        )
        try:
            await message.reply_html(
                html,
                reply_markup=inline,
                disable_web_page_preview=True,
            )
        except Exception:
            logger.exception("連買清單 HTML 失敗")
            await message.reply_html(
                f"連買 {days} 天 {len(chunk)} 檔。請點訊息下方股名看圖。",
                reply_markup=inline,
                disable_web_page_preview=True,
            )

    def _q(self, topic: str):
        """說明已取消，不再畫鈕。舊氣泡 ?: 在 callback 靜音。"""
        _ = topic
        return None

    def _help_nav_keyboard(self, active: str = "guide"):
        """說明已取消；舊氣泡 hx／?: 仍靜音。"""
        _ = active
        return InlineKeyboardMarkup([])

    async def _reply_help_topic(self, message, topic: str = "guide", *, edit_target=None) -> None:
        _ = (message, topic, edit_target)
        return

    def _keyboard(self, uid: str = ""):
        """錯誤／提示改釘回兩排主選單。直立式「說明／主選單」已廢。"""
        return self._reply_menu(uid)

    def _scenario_live_markup(self, hub, code: str):
        """只加在情境預估那張圖下。其他查股圖仍用原來的圖下鈕。"""
        if not TELEGRAM_AVAILABLE or InlineKeyboardButton is None or InlineKeyboardMarkup is None:
            return hub
        try:
            from config import get_public_base_url
            from portrait_chart_v2 import build_terminal_v2_deep_link

            url = build_terminal_v2_deep_link(get_public_base_url(), code)
        except Exception:
            return hub
        if not str(url).startswith("http"):
            return hub
        rows = [list(r) for r in (getattr(hub, "inline_keyboard", None) or [])]
        rows.append([InlineKeyboardButton("即時終端", url=url)])
        return InlineKeyboardMarkup(rows)

    def _hub_keyboard(
        self,
        code: str,
        topic: str = "stock",
        *,
        em: bool = False,
        news: dict | None = None,
    ):
        """查股其餘子鍵：只掛最後一張當天走勢圖下（中間張不要重複鍵盤）。兩人同一套。

        介紹圖改圖下可點（自動相簿不再塞）；興櫃仍有介紹鈕（不再自動送）。
        """
        _ = topic
        if not TELEGRAM_AVAILABLE or InlineKeyboardButton is None or InlineKeyboardMarkup is None:
            return None
        c = str(code).strip()[:6]
        news = news or {}
        news_label = str(news.get("label") or "").strip()
        news_url = _http_url(news.get("url") or "")
        actions = [
            InlineKeyboardButton(MENU_BTN_WATCH, callback_data=f"w:{c}"),
            InlineKeyboardButton("記買入", callback_data=f"b:{c}"),
        ]
        k_url = ""
        try:
            from stock_links import kline_page_url

            k_url = _http_url(kline_page_url(c, getattr(self, "db_path", None)))
        except Exception:
            k_url = ""
        intro_btn = InlineKeyboardButton("介紹圖", callback_data=f"i:{c}")
        nav_k = [InlineKeyboardButton("高低導航圖", callback_data=f"g:{c}")]
        if k_url:
            nav_k.append(InlineKeyboardButton("K線", url=k_url))
        # 情境預估／出場雙情勢／連動族群＝獨立附加（非買訊）；圖下再叫，失敗不擋查股。兩人同一套。
        scenario_row = [
            InlineKeyboardButton("情境預估", callback_data=f"sf:{c}"),
            InlineKeyboardButton("出場雙情勢", callback_data=f"ed:{c}"),
            InlineKeyboardButton("連動族群", callback_data=f"rel:{c}"),
        ]
        if em:
            # 興櫃：介紹圖可點；介紹卡本身已含月營收／折線／毛利EPS，不再放「產業」
            return InlineKeyboardMarkup(
                [[intro_btn, *nav_k[:2]], scenario_row, actions]
            )
        etf = False
        try:
            from universe import is_etf_asset

            etf = is_etf_asset(stock_id=c)
        except Exception:
            etf = False
        top = [intro_btn, InlineKeyboardButton("產業", callback_data=f"n:{c}")]
        if news_label and news_url:
            top.append(InlineKeyboardButton(news_label[:16], url=news_url))
        listed = [InlineKeyboardButton("籌碼", callback_data=f"h:{c}")]
        if not etf:
            listed.append(InlineKeyboardButton("價值", callback_data=f"f:{c}"))
        return InlineKeyboardMarkup([top[:3], listed, nav_k[:3], scenario_row, actions])

    def _stock_action_row(self, code: str, name: str = "", idx: int = 0):
        """左鍵寫代號＋股名（點下去看這檔）；右鍵加觀察。"""
        from tg_layout import stock_btn_label

        c = str(code or "").strip()[:6]
        label = stock_btn_label(c, name or "")
        return [
            InlineKeyboardButton(label, callback_data=f"k:{c}"),
            InlineKeyboardButton("➕", callback_data=f"w:{c}"),
        ]

    def _lookup_like_action_row(self, code: str, name: str = ""):
        """剛脫離零：看這檔／觀察／記買入。洞燭推薦列用 _dongzhu_pick_rows。"""
        from tg_layout import stock_btn_label

        c = str(code or "").strip()[:6]
        label = stock_btn_label(c, name or "")
        return [
            InlineKeyboardButton(label, callback_data=f"k:{c}"),
            InlineKeyboardButton(MENU_BTN_WATCH, callback_data=f"w:{c}"),
            InlineKeyboardButton("記買入", callback_data=f"b:{c}"),
        ]

    def _dongzhu_card_row(self, code: str):
        """產業／高低溫度卡／介紹卡／連動族群。不是觀察、不是記買入。"""
        c = str(code or "").strip()[:6]
        return [
            InlineKeyboardButton("產業", callback_data=f"n:{c}"),
            InlineKeyboardButton("高低溫度卡", callback_data=f"d:{c}"),
            InlineKeyboardButton("介紹卡", callback_data=f"i:{c}"),
            InlineKeyboardButton("連動族群", callback_data=f"rel:{c}"),
        ]

    def _dongzhu_theme_switch_keyboard(
        self, concepts, trigger_sid: str, picks=None
    ):
        """多主題切換列（A 級）＋奇兵選股列。"""
        rows = []
        trig = str(trigger_sid or "").strip()[:6]
        for c in list(concepts or [])[:4]:
            code = str((c or {}).get("concept_code") or "").strip()
            if not code or not trig:
                continue
            label = str((c or {}).get("concept_name") or code).strip()
            if len(label) > 14:
                label = label[:14]
            rows.append(
                [
                    InlineKeyboardButton(
                        f"切{label}",
                        callback_data=f"dzt:{code}:{trig}",
                    )
                ]
            )
        pick_kb = self._dongzhu_picks_keyboard(picks)
        if pick_kb is not None:
            rows.extend(list(pick_kb.inline_keyboard or []))
        if not rows:
            return None
        return InlineKeyboardMarkup(rows)

    def _dongzhu_pick_rows(self, code: str, name: str = "", *, win_btn: str = ""):
        """一行四鈕：代號股名（買點可加勝％）｜產業｜高低溫度卡｜介紹卡。"""
        from tg_layout import stock_btn_label

        c = str(code or "").strip()[:6]
        if not c:
            return []
        # 四鈕並排：代號名略縮；買點才加短勝率標，觀察／落後不加。
        win = str(win_btn or "").strip()
        budget = 22 if win else 28
        label = stock_btn_label(c, name or "", max_bytes=budget)
        if win:
            label = f"{label} {win}".strip()
        return [
            [
                InlineKeyboardButton(label, callback_data=f"dzq:{c}"),
                *self._dongzhu_card_row(c),
            ]
        ]

    def _dongzhu_held_sids(self, uid: str):
        """這人持股代號。偉權／哥哥分開，功能同一套。"""
        try:
            from wayne_db import get_user_portfolio

            rows = get_user_portfolio(self.db_path, str(uid or "")) or []
        except Exception:
            return []
        out = []
        for r in rows:
            sid = str((r or {}).get("stock_code") or (r or {}).get("stock_id") or "").strip()
            if sid:
                out.append(sid)
        return out

    def _dongzhu_picks_keyboard(self, picks=None):
        rows = []
        for pair in list(picks or [])[:MAX_PICK_INLINE_ROWS]:
            win_btn = ""
            if isinstance(pair, (list, tuple)):
                code = str((pair[0] if pair else "") or "").strip()
                name = str((pair[1] if len(pair) > 1 else "") or "")
                if len(pair) > 2 and pair[2]:
                    win_btn = str(pair[2]).strip()
            else:
                code = str(pair or "").strip()
                name = ""
            rows.extend(self._dongzhu_pick_rows(code, name, win_btn=win_btn))
        if not rows:
            return None
        return InlineKeyboardMarkup(rows)

    def _dongzhu_hold_keyboard(self, code: str):
        c = str(code or "").strip()[:6]
        if not c:
            return None
        return InlineKeyboardMarkup([self._dongzhu_card_row(c)])

    @staticmethod
    def _leave_zero_case_html(
        title: str, subtitle: str, cards: str, extra: str = ""
    ) -> str:
        """結果頁純文字，不加紅角框。"""
        bits = [
            f"<b>{html_escape(title)}</b>",
            f"<i>{html_escape(subtitle)}</i>",
        ]
        if extra:
            bits.append(extra)
        bits.append(cards)
        return "\n".join(x for x in bits if x)

    def _leave_zero_pick_rows(self, selected: str = ""):
        del selected
        return []

    def _leave_zero_pick_keyboard(self, selected: str = ""):
        return InlineKeyboardMarkup(self._leave_zero_pick_rows(selected))

    def _leave_zero_section_keyboard(
        self, picks=None, include_menu: bool = False, selected: str = ""
    ):
        rows = []
        _ = include_menu, selected
        for i, pair in enumerate(list(picks or [])[:MAX_PICK_INLINE_ROWS], start=1):
            if isinstance(pair, (list, tuple)):
                code = str((pair[0] if pair else "") or "").strip()
                name = str((pair[1] if len(pair) > 1 else "") or "")
            else:
                code = str(pair or "").strip()
                name = ""
            if code:
                rows.append(self._lookup_like_action_row(code, name))
        if not rows:
            return None
        return InlineKeyboardMarkup(rows)

    def _screening_section_keyboard(
        self,
        screen_pack_id: str = None,
        include_menu: bool = False,
        picks=None,
        *,
        line_pack_id: str = None,
    ):
        """海選整區：左鍵看這檔、右鍵加觀察。line_pack_id＝舊參數名，等同 screen_pack_id。"""
        _ = screen_pack_id or line_pack_id
        rows = []
        for i, pair in enumerate(list(picks or [])[:MAX_PICK_INLINE_ROWS], start=1):
            if isinstance(pair, (list, tuple)):
                code = str((pair[0] if pair else "") or "").strip()
                name = str((pair[1] if len(pair) > 1 else "") or "")
            else:
                code = str(pair or "").strip()
                name = ""
            if code:
                rows.append(self._stock_action_row(code, name, idx=i))
        if not rows:
            return None
        return InlineKeyboardMarkup(rows)

    def _picks_keyboard(
        self,
        picks,
        include_menu: bool = False,
        topic: str = "screen",
        screen_pack_id: str = None,
        *,
        line_pack_id: str = None,
    ):
        rows = []
        pack = str(screen_pack_id or line_pack_id or "").strip()
        topic_s = str(topic or "").strip()
        rhythm = pack in ("day_trade", "overnight") or topic_s in ("daytrade", "overnight")
        for i, (code, name) in enumerate((picks or [])[:MAX_PICK_INLINE_ROWS], start=1):
            c = str(code or "").strip()
            if not c:
                continue
            if rhythm:
                from tg_layout import stock_btn_label

                rows.append(
                    [InlineKeyboardButton(stock_btn_label(c, name or ""), callback_data=f"k:{c}")]
                )
            else:
                rows.append(self._stock_action_row(c, name or "", idx=i))
        if not rows:
            return None
        return InlineKeyboardMarkup(rows)

    def _hits_keyboard(self, hits):
        """名稱撞名時當選擇器：按鈕寫代號＋股名（不是奇摩連結）。"""
        rows = []
        for h in hits[:8]:
            if h.get("category_choice"):
                pick = str(h.get("category_pick") or h.get("stock_id") or "").strip()
                label = str(h.get("stock_name") or pick).strip()[:18] or pick
                if not pick:
                    continue
                rows.append([InlineKeyboardButton(label, callback_data=f"e:{pick}")])
                continue
            c = str(h.get("stock_id") or "")
            n = str(h.get("stock_name") or "")
            if not c:
                continue
            label = f"{c} {n}".strip()[:16] or c
            rows.append(
                [
                    InlineKeyboardButton(label, callback_data=f"k:{c}"),
                    InlineKeyboardButton("➕", callback_data=f"w:{c}"),
                ]
            )
        return InlineKeyboardMarkup(rows) if rows else None

    def _dongzhu_hits_keyboard(self, hits):
        """洞燭撞名選擇器：點了仍能不能留，不准走查股／觀察。"""
        rows = []
        pair = []
        for h in (hits or [])[:8]:
            c = str(h.get("stock_id") or "").strip()
            n = str(h.get("stock_name") or "").strip()
            if not c:
                continue
            label = f"{c} {n}".strip()[:16] or c
            pair.append(InlineKeyboardButton(label, callback_data=f"dzq:{c}"))
            if len(pair) == 2:
                rows.append(pair)
                pair = []
        if pair:
            rows.append(pair)
        return InlineKeyboardMarkup(rows) if rows else None

    def _biaoke_hits_keyboard(self, hits):
        """飆大撞名選擇器：點了仍問飆大，不准走查股兩張圖。"""
        rows = []
        pair = []
        for h in (hits or [])[:8]:
            c = str(h.get("stock_id") or "").strip()
            n = str(h.get("stock_name") or "").strip()
            if not c:
                continue
            label = f"{c} {n}".strip()[:16] or c
            pair.append(InlineKeyboardButton(label, callback_data=f"bkq:{c}"))
            if len(pair) == 2:
                rows.append(pair)
                pair = []
        if pair:
            rows.append(pair)
        return InlineKeyboardMarkup(rows) if rows else None

    @staticmethod
    def _biaoke_advice_chart_btn_label(target) -> str:
        """按檔鈕文案：代號 股名 (主題)；主題對齊介紹區表頭短標。"""
        c = str((target or {}).get("sid") or "").strip()
        n = str((target or {}).get("name") or "").strip()
        theme = str((target or {}).get("theme") or "").strip()
        base = f"{c} {n}".strip() or c
        label = f"{base} ({theme})" if theme else base
        # 手機可讀；Telegram 鈕文上限 64 bytes，中文約 20 字內夠用
        return label[:28] or c

    def _biaoke_advice_charts_keyboard(self, targets):
        """多檔結構圖按需鈕：一檔一按才出圖；callback 含 actor 對應的代號。"""
        if not TELEGRAM_AVAILABLE:
            return None
        rows = []
        pair = []
        for t in (targets or [])[:40]:
            c = str((t or {}).get("sid") or "").strip()
            if not c:
                continue
            label = self._biaoke_advice_chart_btn_label(t)
            # bkac = biaoke advice chart；與 bkq（再問飆大）分開
            pair.append(InlineKeyboardButton(label, callback_data=f"bkac:{c}"))
            if len(pair) == 2:
                rows.append(pair)
                pair = []
        if pair:
            rows.append(pair)
        return InlineKeyboardMarkup(rows) if rows else None

    def _biaoke_advice_charts_list_html(self, targets) -> str:
        """多檔時先列代號＋股名（主題）；按下面鈕才出結構圖。"""
        try:
            from stock_links import html_stock_anchor
        except Exception:
            html_stock_anchor = None
        lines = ["結構圖按檔才出（沒按不出）："]
        for i, t in enumerate((targets or [])[:40], start=1):
            sid = str((t or {}).get("sid") or "").strip()
            name = str((t or {}).get("name") or "").strip()
            theme = str((t or {}).get("theme") or "").strip()
            if not sid:
                continue
            if html_stock_anchor:
                try:
                    title = html_stock_anchor(sid, name, self.db_path)
                except Exception:
                    title = html_escape(f"{sid} {name}".strip())
            else:
                title = html_escape(f"{sid} {name}".strip())
            if theme:
                title = f"{title} ({html_escape(theme)})"
            lines.append(f"{i}. {title}")
        return "\n".join(lines)

    def _biaoke_hub_markup(self, ask: str = ""):
        """進去就是對話，裡面沒有選單。舊訊息的查個股／官方日K 回調仍能答。"""
        del ask
        return None

    def _biaoke_dayk_markup(self, ask: str = ""):
        """點名個股才加官方日K結構圖。空問／大盤／波浪不加權，避免跟主選單大盤疊。"""
        if not TELEGRAM_AVAILABLE:
            return None
        q = (ask or "").strip()
        if not q:
            return None
        sid = ""
        name = ""
        try:
            from biaoke_chain import _resolve_sid

            sid, name = _resolve_sid(self.db_path, q)
        except Exception:
            logger.exception("官方日K鈕對檔略過")
            return None
        if not sid or sid.upper() == "TWII":
            return None
        label = f"官方日K {(name or sid)}".strip()[:16]
        return InlineKeyboardMarkup(
            [[InlineKeyboardButton(label, callback_data=f"bkdk:{sid}")]]
        )

    def _hits_list_html(self, hits, lead: str = "") -> str:
        """多檔時訊息裡列出藍字股名，按鈕序號才對得上。"""
        try:
            from stock_links import html_stock_anchor
        except Exception:
            html_stock_anchor = None
        lines = [
            lead or lookup_picker_lead(hits)
        ]
        for i, h in enumerate((hits or [])[:8], start=1):
            sid = str(h.get("stock_id") or "")
            sname = str(h.get("stock_name") or "")
            if h.get("category_choice"):
                lines.append(f"{i}. {html_escape(sname or sid)}")
                continue
            if not sid:
                continue
            if html_stock_anchor:
                try:
                    title = html_stock_anchor(sid, sname, self.db_path)
                except Exception:
                    title = f"{html_escape(sid)} {html_escape(sname)}"
            else:
                title = f"{html_escape(sid)} {html_escape(sname)}"
            lines.append(f"{i}. {title}")
        return "\n".join(lines)

    WATCH_LIST_LIMIT = 24

    def _watch_list_keyboard(self, rows):
        from tg_layout import stock_btn_label

        kb = []
        for r in (rows or [])[: self.WATCH_LIST_LIMIT]:
            c = str(r.get("stock_code") or "")
            if not c:
                continue
            n = str(r.get("stock_name") or "")
            kb.append(
                [
                    InlineKeyboardButton(stock_btn_label(c, n), callback_data=f"k:{c}"),
                    InlineKeyboardButton("籌碼", callback_data=f"h:{c}"),
                ]
            )
            kb.append(
                [
                    InlineKeyboardButton("記買入", callback_data=f"b:{c}"),
                    InlineKeyboardButton("刪", callback_data=f"rw:{c}"),
                ]
            )
        return InlineKeyboardMarkup(kb)

    def _render_watch(self, rows):
        shown = list(rows or [])[: self.WATCH_LIST_LIMIT]
        lines = [
            "<b>觀察清單（自選，還沒買也可以）</b>",
            "加入：打股名按 ➕，或海選名單旁的 ➕。刪除：按該檔「刪」。記買入＝手記成本，不是下單。",
            "每檔：加入日→最近官方收　損益％",
        ]
        lag_html = ""
        try:
            from wayne_db import resolve_watch_view_as_of

            if self.db_path:
                _as_of, lag_html = resolve_watch_view_as_of(self.db_path)
        except Exception:
            lag_html = ""
        if lag_html:
            lines.append(str(lag_html))
        if not shown:
            lines.append("<i>目前是空的，這很正常。請先打一檔股票名稱。</i>")
            return "\n".join(lines), None
        flows = {}
        try:
            from money_flow import industry_flows_for_stocks

            flows = industry_flows_for_stocks(
                self.db_path,
                [str(r.get("stock_code") or "") for r in shown],
            )
        except Exception:
            flows = {}
        pnls = {}
        try:
            from wayne_db import watchlist_join_pnl

            if self.db_path:
                pnls = watchlist_join_pnl(self.db_path, shown) or {}
        except Exception:
            pnls = {}
        for r in shown:
            c = str(r.get("stock_code") or "")
            n = str(r.get("stock_name") or "")
            try:
                from stock_links import html_stock_anchor

                title = html_stock_anchor(c, n, self.db_path)
            except Exception:
                title = f"{html_escape(c)} {html_escape(n)}".rstrip()
            try:
                from wayne_db import format_watch_join_pnl_line

                pnl_bit = format_watch_join_pnl_line((pnls or {}).get(c))
            except Exception:
                pnl_bit = ""
            if pnl_bit:
                lines.append(f"• {title}　{pnl_bit}")
            else:
                lines.append(f"• {title}")
            flow = str((flows or {}).get(c) or "").strip()
            if flow:
                from tg_layout import kv_compact

                lines.append(kv_compact("資金", flow.rstrip("。")))
        extra = len(rows or []) - len(shown)
        if extra > 0:
            lines.append(f"<i>只顯示前 {self.WATCH_LIST_LIMIT} 檔，其餘 {extra} 檔請先刪再加。</i>")
        lines.append("下面每檔兩排：上＝看這檔／籌碼；下＝記買入／刪。")
        return "\n".join(lines), self._watch_list_keyboard(shown)

    async def _reply_ai_desk_retired(self, message) -> None:
        """模擬倉已關：固定一句，不准再開操盤／LOADING／產圖。"""
        try:
            await message.reply_text(AI_DESK_RETIRED_ZH, reply_markup=self._keyboard())
        except Exception:
            logger.exception("模擬倉已關閉回覆失敗")

    def _ai_desk_keyboard(self, positions=None):
        """模擬倉已關：保留方法名免舊測試／鍵盤 AttributeError；回空鍵盤。"""
        del positions
        return InlineKeyboardMarkup([])

    def _portfolio_keyboard(self, holdings):
        from tg_layout import stock_btn_label

        kb = []
        for h in (holdings or [])[:8]:
            c = str(h.get("stock_code") or h.get("stock_id") or "")
            if not c:
                continue
            n = str(h.get("stock_name") or "")
            kb.append(
                [
                    InlineKeyboardButton(stock_btn_label(c, n), callback_data=f"k:{c}"),
                    InlineKeyboardButton("賣出", callback_data=f"x:{c}"),
                ]
            )
            kb.append(
                [
                    InlineKeyboardButton("情境預估", callback_data=f"sf:{c}"),
                    InlineKeyboardButton("連動族群", callback_data=f"rel:{c}"),
                ]
            )
        kb.append(
            [
                InlineKeyboardButton("成交", callback_data="tj:trades"),
                InlineKeyboardButton("復盤", callback_data="tj:review"),
            ]
        )
        return InlineKeyboardMarkup(kb)

    async def _send_trade_journal(self, message, uid: str, *, review: bool = False) -> None:
        title = "復盤進行中" if review else "成交進行中"
        now = "讀復盤" if review else "讀成交"
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                title, s, now=now, rest="推送清單", fill_sec=12.0
            ),
        )
        try:
            fn = format_user_review_html if review else format_user_trades_html
            html = await asyncio.to_thread(fn, self.db_path, uid)
            parts = chunk_telegram_html(html, reflow=True)
            holdings = get_user_portfolio(self.db_path, uid)
            for i, part in enumerate(parts):
                kb = self._portfolio_keyboard(holdings) if i == len(parts) - 1 else None
                await message.reply_html(part, reply_markup=kb, disable_web_page_preview=True)
        finally:
            await self._stop_plain_wait(*wait_h)

    def _held_lots_for(self, uid: str, code: str):
        """手記持股張數；查不到回 None。"""
        if not uid or not code:
            return None
        try:
            for h in get_user_portfolio(self.db_path, uid) or []:
                if str(h.get("stock_code") or h.get("stock_id") or "") == str(code).strip():
                    return float(h.get("shares") or 0)
        except Exception:
            return None
        return None

    def _parse_buy_text(self, text: str, code: str = "", uid: str = "") -> tuple:
        """回傳 (code, lots, price) 或 (None, None, None)。"""
        parts = normalize_trade_tokens(text)
        if code and len(parts) >= 3 and parts[0] == str(code).strip():
            parts = parts[1:]
            text = " ".join(parts)
        qty_tok = ""
        held_lots = None
        if not code and len(parts) >= 3:
            raw, lots_s, price_s = parts[0], parts[1], parts[2]
            hits = lookup_stocks(self.db_path, raw)
            code = hits[0]["stock_id"] if hits else raw
            try:
                price = float(price_s)
            except ValueError:
                return None, None, None
            if not code:
                return None, None, None
            if uid:
                held_lots = self._held_lots_for(uid, code)
            default_unit = "股" if held_is_odd_lot_only(held_lots) else "張"
            lots = parse_qty_to_lots(lots_s, default_unit=default_unit)
            if lots is None:
                return None, None, None
            qty_tok = lots_s
        else:
            if uid and code:
                held_lots = self._held_lots_for(uid, code)
            bare_shares = held_is_odd_lot_only(held_lots)
            lots, price = parse_lots_price(
                text, default_lots=1.0, bare_qty_is_shares=bare_shares
            )
            if lots is None or price is None or not code:
                return None, None, None
            if len(parts) >= 2:
                qty_tok = parts[0]
        if lots and not qty_token_has_unit(qty_tok):
            lots = coerce_bare_qty_if_share_count(
                lots, held_lots, allow_unheld=True
            )
        return code, lots, price

    def _parse_sell_text(self, text: str, code: str = "", held_lots=None, uid: str = "") -> tuple:
        """回傳 (code, lots, price)；lots=0 表示全賣。"""
        parts = normalize_trade_tokens(text)
        if code and len(parts) >= 3 and parts[0] == str(code).strip():
            parts = parts[1:]
            text = " ".join(parts)
        qty_tok = ""
        if not code and len(parts) >= 3:
            raw, lots_s, price_s = parts[0], parts[1], parts[2]
            hits = lookup_stocks(self.db_path, raw)
            code = hits[0]["stock_id"] if hits else raw
            try:
                price = float(price_s)
            except ValueError:
                return None, None, None
            if not code:
                return None, None, None
            if held_lots is None and uid:
                held_lots = self._held_lots_for(uid, code)
            default_unit = "股" if held_is_odd_lot_only(held_lots) else "張"
            lots = parse_qty_to_lots(lots_s, default_unit=default_unit)
            if lots is None:
                return None, None, None
            qty_tok = lots_s
        else:
            if held_lots is None and uid and code:
                held_lots = self._held_lots_for(uid, code)
            bare_shares = held_is_odd_lot_only(held_lots)
            lots, price = parse_lots_price(
                text, price_only_sell_all=True, bare_qty_is_shares=bare_shares
            )
            if price is None or not code:
                return None, None, None
            if len(parts) >= 2:
                qty_tok = parts[0]
        if lots and held_lots is not None and not qty_token_has_unit(qty_tok):
            lots = coerce_bare_qty_if_share_count(lots, held_lots)
        return code, float(lots or 0), price

    def _screening_payload(self, result: Dict[str, Any]) -> List[Dict[str, Any]]:
        from screening_engine import EMERGING_PUSH_SPECS, format_screening_payload

        parts = result.get("payload")
        if parts:
            return parts
        as_of = result.get("as_of") or result.get("date") or ""
        if str(result.get("universe") or "").upper() == "EM":
            # 興櫃與上市櫃同一套進場欄：黃金買點＋紅箭確認；還在零只併進黃金買點欄觀察。
            # 不准漏 ma60_lower（execute 有算、EMERGING_PUSH_SPECS 有欄）。
            return format_screening_payload(
                {
                    "leave_zero": result.get("leave_zero") or [],
                    "ma60_lower": result.get("ma60_lower") or [],
                    "golden_buy": result.get("golden_buy") or [],
                },
                as_of,
                title="WayneBot 興櫃海選",
                specs=EMERGING_PUSH_SPECS,
            )
        return format_screening_payload(result.get("results") or {}, as_of)

    async def _reply_screening_payload(self, message, result: Dict[str, Any]):
        parts = self._screening_payload(result)
        actor = self._actor_key(message)
        if not parts:
            await message.reply_html(
                result.get("message") or self._format_screening_html(result),
                reply_markup=self._keyboard(),
                disable_web_page_preview=True,
            )
            return
        last = len(parts) - 1
        for i, part in enumerate(parts):
            pack_id = str(part.get("screen_pack_id") or part.get("line_pack_id") or "")
            chunks = chunk_telegram_html(part.get("html") or "", 3500)
            if not chunks:
                continue
            for j, chunk in enumerate(chunks):
                is_last_chunk = j == len(chunks) - 1
                is_last_part = i == last
                kb = self._screening_section_keyboard(
                    screen_pack_id=pack_id if is_last_chunk else None,
                    include_menu=is_last_part and is_last_chunk,
                    picks=part.get("picks") if is_last_chunk else None,
                )
                sent = await message.reply_html(
                    chunk,
                    reply_markup=kb,
                    disable_web_page_preview=True,
                )
                if pack_id:
                    self._track_screening_msg(actor, pack_id, sent)
            await asyncio.sleep(0.25)

    def _mark_gif_path(self, key: str) -> str:
        if not key:
            return ""
        try:
            from telegram_cat_marks import ensure_mark_gif

            return ensure_mark_gif(key) or ""
        except Exception:
            return ""

    def _send_animation(self, chat_id: str, path: str):
        try:
            import requests

            with open(path, "rb") as fh:
                resp = requests.post(
                    f"https://api.telegram.org/bot{self.token}/sendAnimation",
                    data={"chat_id": chat_id},
                    files={"animation": fh},
                    timeout=30,
                )
            try:
                from tg_message_ttl import record_from_api_result

                if getattr(resp, "status_code", 0) == 200:
                    record_from_api_result(
                        resp.json() if resp.content else {},
                        chat_id=chat_id,
                        db_path=getattr(self, "db_path", "") or "",
                        kind="send_animation",
                    )
            except Exception:
                pass
        except Exception as e:
            logger.error("send_animation: %s", e)

    def _send_sticker(self, chat_id: str, file_id: str):
        try:
            import requests

            resp = requests.post(
                f"https://api.telegram.org/bot{self.token}/sendSticker",
                data={"chat_id": chat_id, "sticker": file_id},
                timeout=30,
            )
            try:
                from tg_message_ttl import record_from_api_result

                if getattr(resp, "status_code", 0) == 200:
                    record_from_api_result(
                        resp.json() if resp.content else {},
                        chat_id=chat_id,
                        db_path=getattr(self, "db_path", "") or "",
                        kind="send_sticker",
                    )
            except Exception:
                pass
        except Exception as e:
            logger.error("send_sticker: %s", e)

    def _send_html(self, chat_id: str, html: str, extra_keyboard=None, attach_menu: bool = False):
        try:
            import requests

            url = f"https://api.telegram.org/bot{self.token}/sendMessage"
            payload = {
                "chat_id": chat_id,
                "text": html,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }
            if extra_keyboard:
                payload["reply_markup"] = extra_keyboard.to_dict()
            elif attach_menu:
                payload["reply_markup"] = self._reply_menu(str(chat_id)).to_dict()
            resp = requests.post(url, json=payload, timeout=20)
            if getattr(resp, "status_code", 0) != 200:
                logger.error(
                    "send_html HTTP %s body=%s",
                    getattr(resp, "status_code", "?"),
                    (getattr(resp, "text", None) or "")[:240],
                )
                return False
            try:
                from tg_message_ttl import record_from_api_result

                record_from_api_result(
                    resp.json() if resp.content else {},
                    chat_id=chat_id,
                    db_path=getattr(self, "db_path", "") or "",
                    kind="send_html",
                )
            except Exception:
                pass
            return True
        except Exception as e:
            logger.error("send_html: %s", e)
            return False

    def _send_plain(self, chat_id: str, text: str, reply_markup=None):
        try:
            import requests

            payload = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
            if reply_markup is not None:
                payload["reply_markup"] = reply_markup.to_dict()
            resp = requests.post(
                f"https://api.telegram.org/bot{self.token}/sendMessage",
                json=payload,
                timeout=20,
            )
            try:
                from tg_message_ttl import record_from_api_result

                if getattr(resp, "status_code", 0) == 200:
                    record_from_api_result(
                        resp.json() if resp.content else {},
                        chat_id=chat_id,
                        db_path=getattr(self, "db_path", "") or "",
                        kind="send_plain",
                    )
            except Exception:
                pass
        except Exception as e:
            logger.error("send_plain: %s", e)

    def _send_text_file(self, chat_id: str, file_path: str, caption: str = ""):
        try:
            import requests

            url = f"https://api.telegram.org/bot{self.token}/sendDocument"
            with open(file_path, "rb") as f:
                resp = requests.post(
                    url,
                    data={"chat_id": chat_id, "caption": caption[:1024]},
                    files={"document": (os.path.basename(file_path), f, "text/plain; charset=utf-8")},
                    timeout=40,
                )
            try:
                from tg_message_ttl import record_from_api_result

                if getattr(resp, "status_code", 0) == 200:
                    record_from_api_result(
                        resp.json() if resp.content else {},
                        chat_id=chat_id,
                        db_path=getattr(self, "db_path", "") or "",
                        kind="send_document",
                    )
            except Exception:
                pass
        except Exception as e:
            logger.error("send_text_file: %s", e)

    @staticmethod
    def _card_photo_paths(card_img):
        if not card_img:
            return []
        if isinstance(card_img, (list, tuple)):
            return [p for p in card_img if p]
        return [card_img]

    def _send_photo(
        self,
        chat_id: str,
        photo_path: str,
        caption: str = "",
        reply_markup=None,
        *,
        chat_type: str = "",
        source_tag: str = "",
        symbol: str = "",
        session_kind: str = "close",
        as_of: str = "",
        already_html: bool = False,
    ):
        try:
            import json
            import time as _t

            import requests

            from portrait_chart_v2 import (
                FILE_ID_CACHE,
                RATE_LIMIT_GATE,
                SAFE_PARSE_MODE,
                content_signature,
                extract_telegram_file_id,
                file_id_cache_key,
                guard_public_group_no_club_leak,
                is_public_chat_type,
                parse_retry_after_seconds,
                sanitize_telegram_caption,
                validate_telegram_photo_spec,
            )

            cap = sanitize_telegram_caption(caption or "", already_html=already_html)
            cap = guard_public_group_no_club_leak(
                cap,
                is_public_chat=is_public_chat_type(chat_type),
                source_tag=source_tag,
            )
            wait = RATE_LIMIT_GATE.remaining_cooldown()
            if wait > 0:
                _t.sleep(wait)
            with open(photo_path, "rb") as fh:
                img_bytes = fh.read()
            spec = validate_telegram_photo_spec(img_bytes)
            key = file_id_cache_key(
                symbol or os.path.splitext(os.path.basename(photo_path))[0],
                session_kind=session_kind,
                as_of=as_of,
                content_sig=content_signature(img_bytes),
            )
            cached = FILE_ID_CACHE.get(key)
            data = {"chat_id": chat_id, "caption": cap, "parse_mode": SAFE_PARSE_MODE}
            if reply_markup is not None:
                data["reply_markup"] = json.dumps(reply_markup.to_dict())
            url_photo = f"https://api.telegram.org/bot{self.token}/sendPhoto"
            url_doc = f"https://api.telegram.org/bot{self.token}/sendDocument"

            def _post(use_id: str = ""):
                if use_id:
                    payload = dict(data)
                    payload["photo"] = use_id
                    return requests.post(url_photo, data=payload, timeout=40)
                if spec.get("use_document"):
                    with open(photo_path, "rb") as fh:
                        return requests.post(url_doc, files={"document": fh}, data=data, timeout=40)
                with open(photo_path, "rb") as fh:
                    return requests.post(url_photo, files={"photo": fh}, data=data, timeout=40)

            resp = _post(cached or "")
            if getattr(resp, "status_code", 0) == 429:
                sec = parse_retry_after_seconds(getattr(resp, "headers", None) or {})
                RATE_LIMIT_GATE.record_retry_after(sec)
                _t.sleep(RATE_LIMIT_GATE.remaining_cooldown() or sec)
                resp = _post(cached or "")
            try:
                from tg_message_ttl import record_from_api_result

                if getattr(resp, "status_code", 0) == 200:
                    payload = resp.json() if resp.content else {}
                    fid = extract_telegram_file_id(payload)
                    if fid:
                        FILE_ID_CACHE.set(key, fid)
                    record_from_api_result(
                        payload,
                        chat_id=chat_id,
                        db_path=getattr(self, "db_path", "") or "",
                        kind="send_photo",
                    )
            except Exception:
                pass
        except Exception as e:
            logger.error("send_photo: %s", e)

    def send_screening_report(self, result: Dict[str, Any], chat_id: str | None = None):
        dest = str(chat_id or self.chat_id or "").strip()
        if not self.token or not dest:
            logger.warning("海選未寄：token 或 chat_id 空")
            return False
        import time as _t

        parts = self._screening_payload(result)
        ok = True
        if not parts:
            ok = bool(self._send_html(dest, result.get("message") or self._format_screening_html(result)))
        else:
            last = len(parts) - 1
            n_ok = 0
            n_try = 0
            for i, part in enumerate(parts):
                chunks = chunk_telegram_html(part.get("html") or "", 3500)
                for j, chunk in enumerate(chunks):
                    is_last_chunk = j == len(chunks) - 1
                    is_last_part = i == last
                    pack = part.get("screen_pack_id") or part.get("line_pack_id")
                    kb = self._screening_section_keyboard(
                        screen_pack_id=pack if is_last_chunk else None,
                        include_menu=is_last_part and is_last_chunk,
                        picks=part.get("picks") if is_last_chunk else None,
                    )
                    n_try += 1
                    if self._send_html(
                        dest,
                        chunk,
                        extra_keyboard=kb,
                        attach_menu=False,
                    ):
                        n_ok += 1
                    else:
                        ok = False
                _t.sleep(0.25)
            logger.info("海選本文送出 %d/%d 則", n_ok, n_try)
        return ok

    def _send_stock_card_by_code(self, chat_id: str, code: str, name: str = "", uid: str = ""):
        if not code:
            return
        from wayne_navigator import generate_card_with_chart

        try:
            packed = generate_card_with_chart(
                code, self.db_path, self.charts_dir, uid=uid or str(chat_id or "0")
            )
            card_img = packed[1] if len(packed) > 1 else ""
            glance = packed[3] if len(packed) > 3 else ""
        except Exception:
            card_img = ""
            glance = ""
        if glance:
            self._send_photo(chat_id, glance, caption=html_escape(name or code))
        for path in self._card_photo_paths(card_img):
            self._send_photo(chat_id, path, caption=html_escape(name or code))
        self._send_html(
            chat_id, html_escape(name or code), extra_keyboard=self._hub_keyboard(code), attach_menu=False
        )

    def _format_screening_html(self, result: Dict[str, Any]) -> str:
        lines = [
            "<b>WayneBot 盤後報告</b>",
            f"日期：{html_escape(result.get('as_of') or '')}",
            "",
            "<b>營收轉強 × 量價突破</b>",
        ]
        for row in (result.get("revenue_cross") or [])[:10]:
            lines.append(self._fmt_row(row))
        lines.append("")
        lines.append("<b>當沖候選</b>")
        for row in (result.get("daytrade") or [])[:10]:
            lines.append(self._fmt_row(row))
        lines.append("")
        lines.append("<b>隔日沖候選</b>")
        for row in (result.get("overnight") or [])[:10]:
            lines.append(self._fmt_row(row))
        lines.append("")
        lines.append("<b>籌碼預警</b>")
        for row in (result.get("major_alerts") or [])[:10]:
            lines.append(
                f"• {html_escape(row.get('code'))} {html_escape(row.get('name') or '')} {html_escape(row.get('reason') or '')}"
            )
        return "\n".join(lines)

    def _fmt_row(self, row: Dict[str, Any]) -> str:
        return (
            f"• <code>{html_escape(row.get('code'))}</code> {html_escape(row.get('name') or '')} "
            f"{row.get('score', 0)}分  {row.get('close', 0)}"
        )

    async def start_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        uid = str(update.effective_user.id)
        self._touch_user(uid, getattr(update.effective_user, "first_name", "") or "")
        actor = self._actor_key(update.message, uid=uid)
        self._clear_actor_menu_state(actor)
        await self._cancel_actor_ops(actor, dismiss=True)
        try:
            bot = getattr(context, "bot", None) or getattr(update, "get_bot", lambda: None)()
            await self._reclaim_progress_orphans(bot, actor=actor)
        except Exception:
            logger.debug("/start 清 LOADING orphan 略過", exc_info=True)
        await update.message.reply_html(
            reflow_telegram_html(
                "<b>WayneBot</b>\n"
                "主選單在輸入列旁邊<b>四格鍵盤圖示 ⌨️</b>展開的三排（不附在訊息最下面）。\n"
                "\n"
                "<b>第一次用，先做這三步</b>\n"
                "1　點輸入列旁邊四格 ⌨️ 叫出三排（不見就打 /menu）\n"
                "2　直接打代號看圖，例如 "
                + LOOKUP_CODE_EXAMPLES_HTML
                + "\n"
                "3　一次出高低溫度卡＋結構圖＋大量撐壓圖＋當天走勢，點開高畫質。介紹圖在圖下可點；圖下鈕在最後一張當天走勢\n"
                "\n"
                "主選單不見就打 /menu。\n"
                "這是私人 Bot，只認指定帳號。偉權與哥哥已各用各的，持股各看各的。不要拉進同一個群組。不必再分享邀請。\n"
            ),
        )
        await self._force_reply_menu(update.message, str(update.effective_user.id))

    async def backup_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """把這人的持股／觀察／成交／AI 倉匯出成 JSON。不要上傳 GitHub。"""
        if not update.message:
            return
        import json
        from io import BytesIO

        uid = str(update.effective_user.id)
        if not telegram_uid_allowed(uid):
            await update.message.reply_text("這是私人 Bot")
            return
        payload = await asyncio.to_thread(export_private_user_payload, self.db_path, uid)
        raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        bio = BytesIO(raw)
        try:
            from config import taipei_today_str

            ymd = taipei_today_str()
        except Exception:
            ymd = time.strftime("%Y%m%d")
        fname = f"waynebot_private_{uid}_{ymd}.json"
        await update.message.reply_document(
            document=bio,
            filename=fname,
            caption="私人備份：持股／觀察／成交。放自己電腦或加密雲端，不要上傳 GitHub。",
        )

    async def code_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """偉權／哥哥手機回這次改了什麼；不准貼程式代碼。"""
        if not update.message:
            return
        await update.message.reply_text(phone_code_reply())

    async def menu_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """重掛兩排。失敗不准噴 PHONE_BUSY（會跟下一顆鈕的 LOADING 搶第一則）。"""
        try:
            uid = str(update.effective_user.id)
            self._touch_user(uid, getattr(update.effective_user, "first_name", "") or "")
            actor = self._actor_key(update.message, uid=uid)
            self._clear_actor_menu_state(actor)
            await self._cancel_actor_ops(actor, dismiss=True)
            try:
                bot = getattr(context, "bot", None)
                await self._reclaim_progress_orphans(bot, actor=actor)
            except Exception:
                logger.debug("/menu 清 LOADING orphan 略過", exc_info=True)
            await self._force_reply_menu(update.message, uid)
        except Exception:
            logger.exception("/menu 重掛鍵盤失敗")

    async def help_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        return

    @staticmethod
    def _message_is_photo(message) -> bool:
        """真的是圖訊息才算。MagicMock.photo 不能當真。"""
        photo = getattr(message, "photo", None)
        return isinstance(photo, (list, tuple)) and len(photo) > 0

    def _picture_guide_keyboard(self, page: int, n: int):
        _ = (page, n)
        return InlineKeyboardMarkup([])

    async def _show_picture_guide_page(
        self, message, page: int, *, edit: bool, from_page: int | None = None
    ) -> None:
        """圖文說明已取消；舊氣泡 pg: 在 callback 靜音。"""
        _ = (message, page, edit, from_page)
        return

    async def _send_picture_guide(self, message) -> None:
        """圖文說明已取消；打「圖文」靜音。"""
        _ = message
        return

    @staticmethod
    def _format_elapsed(sec: int) -> str:
        sec = max(0, int(sec))
        m, s = divmod(sec, 60)
        return f"{m}:{s:02d}" if m else f"{s} 秒"

    @classmethod
    def _screening_progress_text(
        cls, elapsed_sec: int, *, done: bool = False, phase: str = "scan"
    ) -> str:
        if done:
            return WayneTelegramBot._wait_bubble("海選完成", elapsed_sec, now="推送名單")
        if str(phase or "") == "cache":
            now = "讀取名單快取"
            rest = "剛離零／紅箭確認"
        else:
            now = "掃描全市場"
            rest = "剛離零／紅箭確認"
        return WayneTelegramBot._wait_bubble(
            "海選進行中", elapsed_sec, now=now, rest=rest, fill_sec=300.0
        )

    _SCREEN_TIMEOUT_ZH = (
        "海選這次逾時了（已超過 3 分鐘）。\n"
        "背景仍在算名單，算完會自動推給你，不必再按。\n"
        "其他鈕可以照常按，不必先回主選單。"
    )

    @staticmethod
    def _screen_wait_was_long_enough(elapsed_s: float, need_s: float) -> bool:
        """真逾時才准改口。內層 TimeoutError／短等待不准冒充「已超過 3 分鐘」。"""
        try:
            elapsed = float(elapsed_s)
            need = float(need_s)
        except (TypeError, ValueError):
            return False
        if need <= 0:
            return False
        # 至少等到前端等待的九成，且至少 2 分鐘（預設 180 秒），才准說「已超過 3 分鐘」。
        floor = min(need * 0.9, max(0.0, need - 5.0))
        if need >= 120.0:
            floor = max(floor, 120.0)
        return elapsed >= floor

    async def _speak_screen_timeout(self, status, message, hub) -> bool:
        """逾時改口：只改已送出的 LOADING。不准用逾時句當第一則。"""
        txt = self._SCREEN_TIMEOUT_ZH
        if status is not None:
            try:
                await status.edit_text(txt)
                return True
            except Exception:
                pass
        try:
            await message.reply_text(txt, reply_markup=hub)
            return False
        except Exception:
            logger.exception("海選逾時說明送出失敗")
            return True

    async def _deliver_manual_screening_result(
        self,
        message,
        result: Dict[str, Any],
        *,
        hub,
        status=None,
    ) -> None:
        """推海選名單＋快取提示（背景晚到也走這裡）。"""
        if status is not None:
            try:
                await status.edit_text(
                    self._screening_progress_text(0, done=True), parse_mode="HTML"
                )
            except Exception:
                pass
        await self._reply_screening_payload(message, result)
        as_of = str(result.get("as_of") or result.get("date") or "")
        try:
            from screen_sessions import screen_session_has_data

            if screen_session_has_data(self.db_path, as_of):
                note = "名單已寫入快取。短線可按主選單「沖區」再選當沖／隔日沖（也可直接打字）。"
                if result.get("from_cache"):
                    note = "今日海選已有快照，直接讀快取。短線可按「沖區」或打字當沖／隔日沖。"
                await message.reply_text(note, reply_markup=hub)
        except Exception:
            pass

    async def _release_screening_build_task(self, build_task) -> None:
        """建檔結束才清 latch；必須持認領鎖，且 task 已 done。進行中清掉＝第二次按會雙建。"""
        if build_task is None:
            return
        try:
            if not build_task.done():
                return
        except Exception:
            return
        claim = getattr(self, "_screening_build_claim", None)
        if not isinstance(claim, asyncio.Lock):
            with _SCREENING_CLAIM_INIT:
                claim = getattr(self, "_screening_build_claim", None)
                if not isinstance(claim, asyncio.Lock):
                    self._screening_build_claim = asyncio.Lock()
                    claim = self._screening_build_claim
        async with claim:
            if getattr(self, "_screening_build_task", None) is build_task:
                self._screening_build_task = None

    async def _run_manual_screening(self, message, uid: str = ""):
        """手動海選：進度提示 + 逾時保護 + 完成後提示當沖可用。

        失敗／逾時／進度泡泡送不出：一定要有結果或清楚錯誤句；不准只留空白 LOADING。
        換鍵／開始會 bump generation：過期結果不准 edit／send。
        主路徑第一個 await 必須是 LOADING（在 cancel／dismiss／gate／鍵盤 DB 之前）。
        有當日快照先讀快取（秒級）；無快取則背景全掃並 save_screen_session，
        逾時後仍繼續建檔，完成自動推名單（第一次不必再按）。
        """
        uid = str(uid or self._menu_uid_from_message(message) or "")
        actor = self._actor_key(message, uid=uid)
        # 第一個 await 必須是 LOADING：不准先 begin／gate／鍵盤 DB／touch。
        # 進度泡泡絕不可掛 ReplyKeyboard：刪掉時許多客戶端會把兩排主選單一起收掉。
        status = None
        try:
            status = await message.reply_text(
                self._screening_progress_text(0), parse_mode="HTML"
            )
        except Exception:
            logger.exception("海選進度泡泡送出失敗")
            status = None
        hub = self._reply_menu(uid, fast=True)
        op_kind = "screen"
        stop = asyncio.Event()
        ticker = None
        assigned_gen = {"n": 0}
        t0 = time.monotonic()
        status_consumed = False
        progress_phase = {"name": "scan"}  # cache｜scan：LOADING 文案分開，不准有快取還寫掃描全市場

        async def _tick():
            if status is None:
                return
            while not stop.is_set():
                g = int(assigned_gen["n"] or 0)
                if g and not self._actor_op_alive(actor, op_kind, g):
                    break
                elapsed = int(time.monotonic() - t0)
                # edit_text 不通／flood 不准堵死 ticker；超時就跳過這拍繼續倒數。
                await self._safe_edit_text(
                    status,
                    self._screening_progress_text(
                        elapsed, phase=str(progress_phase.get("name") or "scan")
                    ),
                    parse_mode="HTML",
                )
                try:
                    await asyncio.wait_for(stop.wait(), timeout=1.0)
                    break
                except asyncio.TimeoutError:
                    continue

        async def _stop_ticker() -> None:
            stop.set()
            task = ticker
            if task is None:
                return
            task.cancel()
            try:
                # 卡住的 edit_text 不准拖住逾時改口。
                await asyncio.wait_for(task, timeout=0.5)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass

        # LOADING 已出：立刻倒數。同一人上一輪還在建檔時改跟同一輪，不准直接丟逾時／請稍候。
        ticker = asyncio.create_task(_tick())
        deadline_hit = asyncio.Event()
        deadline_box: dict = {"task": None}
        async with self._screening_gate:
            if self._screening_global_owner and self._screening_global_owner != actor:
                await _stop_ticker()
                busy = (
                    "海選正在掃描全市場（可能是你或家人剛按的），約 2～5 分鐘。\n"
                    "算完會自動推名單；你也可以稍後再按「海選」讀快取。"
                    "名單是同一份，不會和對方的持股／觀察／連買混在一起。"
                )
                spoken = False
                try:
                    if status is not None:
                        await status.edit_text(busy)
                        spoken = True
                except Exception:
                    spoken = False
                if not spoken:
                    try:
                        await message.reply_html(busy, reply_markup=hub)
                    except Exception:
                        pass
                return
            self._screening_global_owner = actor
        # begin 只清已登記的舊等待；本則 status 用 keep_msg 保住。
        gen = await self._begin_actor_op(actor, op_kind, keep_msg=status)
        assigned_gen["n"] = int(gen)
        # 新開海選：清掉上一輪逾時晚推 expect（舊背景完成不准再灌）
        late_map0 = getattr(self, "_screening_late_gen", None)
        if not isinstance(late_map0, dict):
            self._screening_late_gen = {}
            late_map0 = self._screening_late_gen
        late_map0.pop(actor, None)
        # cancel 會清掉同人 owner；建檔期間必須再掛上，雙人閘才有效。
        async with self._screening_gate:
            if self._screening_global_owner and self._screening_global_owner != actor:
                await _stop_ticker()
                busy = (
                    "海選正在掃描全市場（可能是你或家人剛按的），約 2～5 分鐘。\n"
                    "算完會自動推名單；你也可以稍後再按「海選」讀快取。"
                    "名單是同一份，不會和對方的持股／觀察／連買混在一起。"
                )
                spoken = False
                try:
                    if status is not None:
                        await status.edit_text(busy)
                        spoken = True
                except Exception:
                    spoken = False
                if not spoken:
                    try:
                        await message.reply_html(busy, reply_markup=hub)
                    except Exception:
                        pass
                return
            self._screening_global_owner = actor
        self._screening_running.add(actor)
        delivered = False
        cancelled = False
        hold_gate = False  # 逾時必須放行下一顆鈕；建檔不掛 actor cancel
        # 快取讀／全掃前端等待：逾時只改 LOADING 口吻，建檔 thread 繼續並自動推。
        screen_timeout_s = 180.0
        try:
            override = float(getattr(self, "_screen_timeout_s", 0) or 0)
            if override > 0:
                screen_timeout_s = override
        except (TypeError, ValueError):
            pass
        build_task = None
        timeout_spoken = False
        # 第二次按：在讀快取之前就挂上進行中 latch。
        # 否則 CI 負載下「LOADING → 探測快取 → claim」空窗期，第一輪放行後會誤開第二輪建檔。
        claim = getattr(self, "_screening_build_claim", None)
        if not isinstance(claim, asyncio.Lock):
            with _SCREENING_CLAIM_INIT:
                claim = getattr(self, "_screening_build_claim", None)
                if not isinstance(claim, asyncio.Lock):
                    self._screening_build_claim = asyncio.Lock()
                    claim = self._screening_build_claim
        async with claim:
            inflight = getattr(self, "_screening_build_task", None)
            if isinstance(inflight, asyncio.Task) and not inflight.done():
                build_task = inflight
        try:
            await self._dismiss_menu_transients(actor)
            self._register_actor_wait(
                actor, op_kind, gen=gen, wait_msg=status, stop=stop, task=ticker
            )

            async def _deadline_watch() -> None:
                left = float(screen_timeout_s) - (time.monotonic() - t0)
                if left > 0:
                    try:
                        await asyncio.sleep(left)
                    except Exception:
                        return
                deadline_hit.set()

            deadline_box["task"] = asyncio.create_task(_deadline_watch())

            def _load_cache():
                from screening_engine import load_cached_full_screening

                # light：跳過展望／洞燭重活，名單秒出；鎖庫時也不准把 ticker 凍住。
                return load_cached_full_screening(self.db_path, light=True)

            def _cache_ready():
                from screening_engine import screen_cache_ready

                return screen_cache_ready(self.db_path)

            async def _try_cache(budget_s: float):
                try:
                    return await asyncio.wait_for(
                        asyncio.to_thread(_load_cache),
                        timeout=max(0.5, float(budget_s)),
                    )
                except asyncio.TimeoutError:
                    return None
                except Exception:
                    logger.exception("海選讀快取失敗")
                    return None

            # 有 sessions 就只讀快取，不准開全市場長掃（DB lock 時全掃會卡死逾時改口）。
            has_cache = False
            try:
                has_cache = bool(
                    await asyncio.wait_for(asyncio.to_thread(_cache_ready), timeout=3.0)
                )
            except Exception:
                has_cache = False
            if has_cache:
                progress_phase["name"] = "cache"
            # light 快取應秒級；給短預算即可（舊 25s 全量展望會在鎖庫時把 loop 拖死）。
            # ready 誤判／鎖庫時多給一點，避免直接開全掃再乾等 180s。
            cache_budget = 6.0 if has_cache else 8.0
            cached = await _try_cache(min(cache_budget, screen_timeout_s))
            if cached:
                stop.set()
                if not self._actor_op_alive(actor, op_kind, gen):
                    cancelled = True
                    return
                await self._deliver_manual_screening_result(
                    message, cached, hub=hub, status=status
                )
                delivered = True
                return

            async def _late_push_payload(payload) -> None:
                # 逾時必推：換鍵後仍准推（使用者不必再按）。
                # 只有「又開了一輪新海選」蓋掉 expect 才略過舊晚推。
                alive = self._actor_op_alive(actor, op_kind, gen)
                late_map = getattr(self, "_screening_late_gen", None)
                if not isinstance(late_map, dict):
                    self._screening_late_gen = {}
                    late_map = self._screening_late_gen
                expect = late_map.get(actor)
                expect_ok = expect is not None and int(expect) == int(gen)
                if not alive and not expect_ok:
                    logger.info(
                        "海選晚推略過：已被新海選取代 actor=%s gen=%s",
                        actor,
                        gen,
                    )
                    return
                try:
                    await self._deliver_manual_screening_result(
                        message,
                        payload,
                        hub=hub,
                        status=None if timeout_spoken else status,
                    )
                    try:
                        await self._pin_reply_menu(message)
                    except Exception:
                        pass
                except Exception:
                    logger.exception("海選背景完成後推播失敗")
                finally:
                    if expect_ok:
                        late_map.pop(actor, None)

            async def _late_deliver_cache_only():
                """已有 sessions：只重讀快取推卡，不准再開全掃。"""
                for _ in range(90):
                    try:
                        again = await asyncio.wait_for(
                            asyncio.to_thread(_load_cache), timeout=5.0
                        )
                    except Exception:
                        again = None
                    if again:
                        await _late_push_payload(again)
                        return
                    await asyncio.sleep(2.0)
                try:
                    await message.reply_text(PHONE_BUSY, reply_markup=hub)
                except Exception:
                    pass

            if has_cache:
                # 快取在但讀不出（多半 DB lock）：等到前端上限／deadline，改口逾時，背景續讀必推。
                async def _poll_cache_until():
                    while not deadline_hit.is_set():
                        again = await _try_cache(2.0)
                        if again:
                            return again
                        await asyncio.sleep(0.5)
                    return None

                remain = screen_timeout_s - (time.monotonic() - t0)
                if remain <= 0 or deadline_hit.is_set():
                    cached = None
                else:
                    try:
                        cached = await asyncio.wait_for(_poll_cache_until(), timeout=remain)
                    except asyncio.TimeoutError:
                        cached = None
                    except asyncio.CancelledError:
                        cancelled = True
                        return
                if cached:
                    stop.set()
                    if not self._actor_op_alive(actor, op_kind, gen):
                        cancelled = True
                        return
                    await self._deliver_manual_screening_result(
                        message, cached, hub=hub, status=status
                    )
                    delivered = True
                    return
                logger.warning("海選快取存在但前端讀逾時，改口並背景續讀 actor=%s", actor)
                await _stop_ticker()
                timeout_spoken = True
                status_consumed = await self._speak_screen_timeout(status, message, hub)
                delivered = True
                late_map = getattr(self, "_screening_late_gen", None)
                if not isinstance(late_map, dict):
                    self._screening_late_gen = {}
                    late_map = self._screening_late_gen
                late_map[actor] = int(gen)
                self._screening_late_task = asyncio.create_task(_late_deliver_cache_only())
                hold_gate = False
                return

            def _build_and_cache():
                from screening_engine import build_and_cache_full_screening

                return build_and_cache_full_screening(self.db_path)

            # 讀快取 await 後兩邊可能同時到這裡；認領必須原子，否則 CI 會建兩輪。
            # 開頭若已挂上進行中 latch 就沿用，不准另開。
            # 補 Lock 用 thread 鎖；已有鎖不准換新一把（雙按各拿一把＝雙建）。
            claim = getattr(self, "_screening_build_claim", None)
            if not isinstance(claim, asyncio.Lock):
                with _SCREENING_CLAIM_INIT:
                    claim = getattr(self, "_screening_build_claim", None)
                    if not isinstance(claim, asyncio.Lock):
                        self._screening_build_claim = asyncio.Lock()
                        claim = self._screening_build_claim
            async with claim:
                if isinstance(build_task, asyncio.Task) and not build_task.done():
                    pass
                else:
                    inflight = getattr(self, "_screening_build_task", None)
                    if isinstance(inflight, asyncio.Task) and not inflight.done():
                        build_task = inflight
                    else:
                        build_task = asyncio.create_task(
                            asyncio.to_thread(_build_and_cache)
                        )
                        self._screening_build_task = build_task

            async def _late_deliver():
                try:
                    late = await build_task
                except asyncio.CancelledError:
                    return
                except Exception:
                    logger.exception("海選背景建檔失敗")
                    try:
                        await message.reply_text(PHONE_BUSY, reply_markup=hub)
                    except Exception:
                        pass
                    return
                finally:
                    await self._release_screening_build_task(build_task)
                payload = late
                try:
                    cached_late = await asyncio.wait_for(
                        asyncio.to_thread(_load_cache), timeout=5.0
                    )
                    if cached_late:
                        payload = cached_late
                except Exception:
                    pass
                await _late_push_payload(payload)

            async def _speak_timeout_and_late() -> None:
                """前端上限到：先停 ticker 改口，再排晚推。不准卡在讀快取讓「掃描全市場」一直跑。"""
                nonlocal timeout_spoken, status_consumed, delivered, hold_gate
                await _stop_ticker()
                # 短試快取；有就出卡。無超時硬上限＝#515 live 卡 6 分鐘根因。
                cached_now = await _try_cache(3.0)
                if cached_now and self._actor_op_alive(actor, op_kind, gen):
                    await self._deliver_manual_screening_result(
                        message, cached_now, hub=hub, status=status
                    )
                    delivered = True
                    # 建檔 thread 可能還在跑：不准清 latch，否則第二次按會再開一輪
                    return
                if build_task is not None and build_task.done() and not build_task.cancelled():
                    try:
                        result = build_task.result()
                    except Exception:
                        logger.exception("海選建檔失敗")
                        if self._actor_op_alive(actor, op_kind, gen):
                            try:
                                await message.reply_text(PHONE_BUSY, reply_markup=hub)
                                delivered = True
                            except Exception:
                                logger.exception("海選失敗提示送出失敗")
                        await self._release_screening_build_task(build_task)
                        return
                    if self._actor_op_alive(actor, op_kind, gen):
                        await self._deliver_manual_screening_result(
                            message, result, hub=hub, status=status
                        )
                        delivered = True
                    await self._release_screening_build_task(build_task)
                    return
                logger.warning("手動海選前端逾時，背景續建並自動推名單 actor=%s", actor)
                timeout_spoken = True
                status_consumed = await self._speak_screen_timeout(status, message, hub)
                delivered = True
                late_map = getattr(self, "_screening_late_gen", None)
                if not isinstance(late_map, dict):
                    self._screening_late_gen = {}
                    late_map = self._screening_late_gen
                late_map[actor] = int(gen)
                late = getattr(self, "_screening_late_task", None)
                if not isinstance(late, asyncio.Task) or late.done():
                    self._screening_late_task = asyncio.create_task(_late_deliver())
                hold_gate = False

            # 不准 _track_actor_bg：換下一顆鈕不准取消快取建檔，否則永遠要再按一次。
            # 前端等待用「自 t0 起算」的剩餘秒數，並與 deadline_hit 競速。
            # 建檔期間也重試快取：ready 誤判／鎖庫解除後快取已在，不准乾等全掃到 180s。
            remain = screen_timeout_s - (time.monotonic() - t0)
            if remain <= 0 or deadline_hit.is_set():
                elapsed = time.monotonic() - t0
                if self._screen_wait_was_long_enough(elapsed, screen_timeout_s):
                    await _speak_timeout_and_late()
                else:
                    late_map = getattr(self, "_screening_late_gen", None)
                    if not isinstance(late_map, dict):
                        self._screening_late_gen = {}
                        late_map = self._screening_late_gen
                    late_map[actor] = int(gen)
                    late = getattr(self, "_screening_late_task", None)
                    if not isinstance(late, asyncio.Task) or late.done():
                        self._screening_late_task = asyncio.create_task(_late_deliver())
                    status_consumed = True
                    delivered = True
                    hold_gate = False
                return

            async def _poll_cache_during_build():
                while not deadline_hit.is_set():
                    again = await _try_cache(2.0)
                    if again:
                        return again
                    try:
                        await asyncio.wait_for(deadline_hit.wait(), timeout=0.5)
                        break
                    except asyncio.TimeoutError:
                        continue
                return None

            # shield 回 Future，直接丟進 wait；不准 create_task(shield(...))。
            build_wait = asyncio.shield(build_task)
            deadline_wait = asyncio.create_task(deadline_hit.wait())
            cache_poll = asyncio.create_task(_poll_cache_during_build())
            try:
                done, pending = await asyncio.wait(
                    {build_wait, deadline_wait, cache_poll},
                    return_when=asyncio.FIRST_COMPLETED,
                )
            except asyncio.CancelledError:
                for p in (build_wait, deadline_wait, cache_poll):
                    p.cancel()
                cancelled = True
                return
            for p in pending:
                p.cancel()
                try:
                    await p
                except (asyncio.CancelledError, Exception):
                    pass
            if cache_poll in done and not cache_poll.cancelled():
                try:
                    cached_mid = cache_poll.result()
                except (asyncio.CancelledError, Exception):
                    cached_mid = None
                if cached_mid:
                    stop.set()
                    if not self._actor_op_alive(actor, op_kind, gen):
                        cancelled = True
                        return
                    await self._deliver_manual_screening_result(
                        message, cached_mid, hub=hub, status=status
                    )
                    delivered = True
                    # 建檔 thread 可能還在跑：不准清 latch，否則第二次按會再開一輪
                    return
            if build_wait in done and not build_wait.cancelled():
                try:
                    result = build_wait.result()
                except asyncio.CancelledError:
                    cancelled = True
                    return
                except Exception:
                    logger.exception("海選建檔失敗")
                    if self._actor_op_alive(actor, op_kind, gen):
                        try:
                            await message.reply_text(PHONE_BUSY, reply_markup=hub)
                            delivered = True
                        except Exception:
                            logger.exception("海選失敗提示送出失敗")
                    await self._release_screening_build_task(build_task)
                    return
            else:
                elapsed = time.monotonic() - t0
                if not self._screen_wait_was_long_enough(elapsed, screen_timeout_s):
                    logger.warning(
                        "海選 deadline 未滿前端等待 elapsed=%.2f need=%.2f，保持 LOADING actor=%s",
                        elapsed,
                        screen_timeout_s,
                        actor,
                    )
                    late_map = getattr(self, "_screening_late_gen", None)
                    if not isinstance(late_map, dict):
                        self._screening_late_gen = {}
                        late_map = self._screening_late_gen
                    late_map[actor] = int(gen)
                    late = getattr(self, "_screening_late_task", None)
                    if not isinstance(late, asyncio.Task) or late.done():
                        self._screening_late_task = asyncio.create_task(_late_deliver())
                    status_consumed = True
                    delivered = True
                    hold_gate = False
                    return
                await _speak_timeout_and_late()
                return

            stop.set()
            if not self._actor_op_alive(actor, op_kind, gen):
                cancelled = True
                return
            await self._deliver_manual_screening_result(
                message, result, hub=hub, status=status
            )
            delivered = True
            await self._release_screening_build_task(build_task)
        except asyncio.TimeoutError:
            elapsed = time.monotonic() - t0
            logger.exception("手動海選等待逾時 elapsed=%.2f", elapsed)
            if not self._actor_op_alive(actor, op_kind, gen):
                cancelled = True
            elif self._screen_wait_was_long_enough(elapsed, screen_timeout_s):
                await _stop_ticker()
                timeout_spoken = True
                status_consumed = await self._speak_screen_timeout(status, message, hub)
                delivered = True
                if build_task is not None:
                    late_map = getattr(self, "_screening_late_gen", None)
                    if not isinstance(late_map, dict):
                        self._screening_late_gen = {}
                        late_map = self._screening_late_gen
                    late_map[actor] = int(gen)
                    late = getattr(self, "_screening_late_task", None)
                    if not isinstance(late, asyncio.Task) or late.done():

                        async def _late_outer():
                            try:
                                late = await build_task
                            except Exception:
                                return
                            await _late_push_payload(late)

                        self._screening_late_task = asyncio.create_task(_late_outer())
            else:
                logger.warning("拒絕把短等待寫成海選逾時句 elapsed=%.2f", elapsed)
                status_consumed = True
                delivered = True
        except Exception:
            logger.exception("海選失敗")
            if self._actor_op_alive(actor, op_kind, gen):
                try:
                    await message.reply_text(PHONE_BUSY, reply_markup=hub)
                    delivered = True
                except Exception:
                    logger.exception("海選失敗提示送出失敗")
            else:
                cancelled = True
        finally:
            stop.set()
            dt = deadline_box.get("task")
            if isinstance(dt, asyncio.Task) and not dt.done():
                dt.cancel()
            if ticker is not None:
                ticker.cancel()
            self._unregister_actor_wait(actor, op_kind, gen=gen)
            alive = self._actor_op_alive(actor, op_kind, gen)
            # 只放行本輪 generation：同人重按會 bump gen，不准把下一輪閘門沖掉。
            if not hold_gate and alive:
                self._screening_running.discard(actor)
                async with self._screening_gate:
                    if self._screening_global_owner == actor:
                        self._screening_global_owner = ""
            # 逾時已改口的 LOADING 不准刪成空白；取消／成功才清殘框。
            if not status_consumed:
                await self._dismiss_progress_now(status)
            if alive and not delivered and not cancelled:
                try:
                    await message.reply_text(PHONE_BUSY, reply_markup=hub)
                except Exception:
                    logger.exception("海選補送失敗提示仍失敗")
            # 成功刪進度後再釘；逾時已早釘過，不准再等 3 分鐘才掛鍵盤。
            if alive and not hold_gate and not timeout_spoken:
                try:
                    await self._pin_reply_menu(message)
                except Exception:
                    pass

    _WAIT_SQUARES = 10

    @staticmethod
    def _wait_bubble(
        title: str,
        elapsed_sec: int,
        *,
        now: str = "",
        rest: str = "",
        fill_sec: float = 45.0,
    ) -> str:
        """進行中：LOADING＋已過秒＋約剩秒＋方塊進度條。不要＋－｜框、不要第二種轉圈。好了魔法消逝。"""
        span = float(fill_sec or 45.0)
        elapsed = max(0, int(elapsed_sec or 0))
        width = int(WayneTelegramBot._WAIT_SQUARES)
        filled = int(round(min(1.0, max(0.0, float(elapsed)) / span) * width))
        bar = "■" * filled + "□" * (width - filled)
        head = str(title or "").strip() or "進行中"
        if not head.upper().startswith("LOADING"):
            head = f"LOADING · {head}"
        lines = [head, bar, f"已 {WayneTelegramBot._format_elapsed(elapsed)}"]
        # 讀秒／倒數：還沒到預估就寫約剩；超了也要明說還在跑，不准畫面像當掉
        left = int(round(span - float(elapsed)))
        if left >= 1:
            lines.append(f"約剩 {WayneTelegramBot._format_elapsed(left)}")
        elif span > 0:
            lines.append("已超過預估，還在跑")
        if now:
            lines.append(f"現在：{now}")
        if rest:
            lines.append(f"接著：{rest}")
        lines.append("好了這則會消失")
        return html_escape("\n".join(x for x in lines if x))

    @staticmethod
    def _chart_progress_text(
        elapsed_sec: int,
        *,
        sent: list | None = None,
        current: str = "",
        overtime: bool = False,
    ) -> str:
        """查股進度：跟實際階段同步，不要只停在 0 秒。"""
        labels = {
            "flagship": "旗艦卡",
            "glance": "介紹圖",
            "card": "高低溫度卡",
            "struct": "結構圖",
            "vol": "大量撐壓圖",
            "intraday": "當天走勢圖",
            "volfill": "補官方量",
            "three": "結構圖",
            "volzone": "大量撐壓圖",
            "both": "高低溫度卡",
            "chart": "導航圖",
            "quote": "現價",
            "table": "讀高低卡",
            "album": "送圖",
        }
        # 自動相簿：高低卡→結構→大量→走勢（介紹圖改圖下可點，不進自動序）
        order = ("quote", "card", "struct", "vol", "intraday")
        sent_ks = [str(k) for k in (sent or [])]
        cur = str(current or "")
        now = labels.get(cur, "")
        if not now:
            now = next((labels[k] for k in order if k not in sent_ks), "出圖")
        # 高低卡已出、後面還在渲：LOADING 寫清楚，不准只剩空白秒數
        if cur == "volfill" and "card" in sent_ks:
            now = "補官方量（結構圖）"
        if cur in ("struct", "three") and "card" in sent_ks:
            now = "結構圖"
        if cur in ("vol", "volzone") and "card" in sent_ks:
            now = "大量撐壓圖"
        if cur == "intraday" and "vol" in sent_ks:
            now = "當天走勢圖"
        if cur == "glance":
            # 僅圖下可點介紹圖時才會出現；自動相簿進度不准停在介紹
            now = "介紹圖"
        if cur == "both":
            rest = labels["album"]
        elif cur == "quote":
            rest = "讀高低卡、出圖"
        else:
            skip = set(sent_ks)
            if cur:
                skip.add(cur)
            if cur in ("struct", "three"):
                skip.update(("struct", "three"))
            if cur in ("vol", "volzone"):
                skip.update(("vol", "volzone"))
            # 已過現價階段就不要再寫「還有現價」
            if cur in (
                "card",
                "struct",
                "vol",
                "intraday",
                "volfill",
                "three",
                "volzone",
                "table",
                "album",
            ) or sent_ks:
                skip.add("quote")
            if cur == "volfill":
                # 補量與結構同一段體感：接著只寫結構／大量，不准再堆「補官方量」
                skip.update(("struct", "three"))
            rest = "、".join(labels[k] for k in order if k not in skip)
        sent_txt = "、".join(
            labels[k]
            for k in ("card", "struct", "vol", "intraday")
            if k in sent_ks and k in labels
        )
        # _wait_bubble 會加「接著：」前綴；這裡只寫已送／還有，不准再疊一個接著
        if sent_txt and rest:
            rest = f"已送{sent_txt}；還有{rest}"
        elif sent_txt:
            rest = f"已送{sent_txt}"
        title = "查股進行中"
        if overtime:
            # 逾時仍出圖：泡泡不准消失；口吻改「仍在出」，避免以為成功結束
            title = "查股逾時仍在出圖"
            # 逾時時「現在」必須跟下一張還沒送的對齊（自動序＝高低卡→結構→大量→走勢）。
            # 不准跳過高低卡直接寫結構（話筒 2 分後還在渲卡卻顯示結構＝假進度）。
            if "card" not in sent_ks:
                now = "高低溫度卡"
            elif "struct" not in sent_ks and "three" not in sent_ks:
                now = "結構圖"
            elif "vol" not in sent_ks and "volzone" not in sent_ks:
                now = "大量撐壓圖"
            elif "intraday" not in sent_ks:
                now = "當天走勢圖"
            else:
                now = "收尾送圖"
            if rest:
                rest = f"{rest}；請稍候，失敗會明示"
            else:
                rest = "請稍候，失敗會明示，不會沒圖就結束"
        return WayneTelegramBot._wait_bubble(title, elapsed_sec, now=now, rest=rest)

    @staticmethod
    def _struct_gap_line(phase: str = "") -> str:
        """第 2 張已送、第 3 張還沒好：話筒補一句在等什麼。"""
        p = str(phase or "")
        if p == "volfill":
            return "結構圖在等官方成交量，補齊就送。"
        if p == "bars":
            return "結構圖在整理官方日K，好了就送。"
        return "結構圖繪製中，好了就送。"

    @staticmethod
    def _biaoke_progress_text(
        elapsed_sec: int,
        *,
        current: str = "chart",
        done: int | None = None,
        total: int | None = None,
    ) -> str:
        """飆大產圖：方框泡泡；出圖階段帶 已完成/總檔數，好了魔法消逝。"""
        labels = {"chart": "結構圖", "reply": "回覆", "stock": "對檔", "far": "大盤遠窗圖"}
        now = labels.get(str(current or ""), "結構圖")
        rest = "回覆" if now != "回覆" else "結構圖"
        if total is not None and int(total) > 0:
            d = max(0, min(int(done or 0), int(total)))
            t = int(total)
            now = f"出圖中 {d}/{t}"
            left = max(0, t - d)
            rest = f"還剩 {left} 檔" if left else "收尾"
        return WayneTelegramBot._wait_bubble("飆大進行中", elapsed_sec, now=now, rest=rest)

    _EDIT_WAIT_TIMEOUT_S = 2.0
    # LOADING 秒數硬上限：逾時收起殘框，背景工作可繼續；部署殺死後另靠 orphan 表清。
    _WAIT_MAX_ELAPSED_S = 120.0

    async def _safe_edit_text(self, msg, text: str, **kwargs) -> bool:
        """LOADING／進度 edit：必須有硬上限，不准一則卡住凍住全部秒數。

        Telegram flood／連線掛死時跳過這拍，讓 ticker 下一秒繼續。
        「訊息未改」當成功，避免同秒重試被當成失敗而畫面假死。
        """
        if msg is None:
            return False
        try:
            await asyncio.wait_for(
                msg.edit_text(text, **kwargs),
                timeout=float(self._EDIT_WAIT_TIMEOUT_S),
            )
            return True
        except Exception as exc:
            err = str(exc or "").lower()
            if "not modified" in err or "message is not modified" in err:
                return True
            return False

    def _ensure_progress_orphan_table(self) -> None:
        path = str(getattr(self, "db_path", "") or "").strip()
        if not path:
            return
        try:
            import sqlite3

            conn = sqlite3.connect(path, timeout=8.0)
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS tg_progress_orphans (
                        actor TEXT NOT NULL,
                        kind TEXT NOT NULL,
                        chat_id INTEGER NOT NULL,
                        message_id INTEGER NOT NULL,
                        created_at TEXT NOT NULL,
                        PRIMARY KEY (actor, kind)
                    )
                    """
                )
                conn.commit()
            finally:
                conn.close()
        except Exception:
            logger.debug("tg_progress_orphans 建表略過", exc_info=True)

    def _remember_progress_orphan(self, actor: str, kind: str, wait_msg) -> None:
        """進度泡泡寫進碟：部署殺死後下一次開機才能刪殘框。"""
        key = str(actor or "")
        k = str(kind or "")
        if not key or not k or wait_msg is None:
            return
        try:
            chat_id = int(getattr(wait_msg, "chat_id", 0) or 0)
            mid = int(getattr(wait_msg, "message_id", 0) or 0)
        except Exception:
            return
        if not chat_id or not mid:
            return
        path = str(getattr(self, "db_path", "") or "").strip()
        if not path:
            return
        self._ensure_progress_orphan_table()
        try:
            import sqlite3
            from zoneinfo import ZoneInfo

            stamp = datetime.now(ZoneInfo("Asia/Taipei")).strftime("%Y-%m-%d %H:%M:%S")
            conn = sqlite3.connect(path, timeout=8.0)
            try:
                conn.execute(
                    """
                    INSERT INTO tg_progress_orphans(actor, kind, chat_id, message_id, created_at)
                    VALUES (?,?,?,?,?)
                    ON CONFLICT(actor, kind) DO UPDATE SET
                      chat_id=excluded.chat_id,
                      message_id=excluded.message_id,
                      created_at=excluded.created_at
                    """,
                    (key, k, chat_id, mid, stamp),
                )
                conn.commit()
            finally:
                conn.close()
            try:
                from tg_message_ttl import protect_message, record_outbound

                record_outbound(
                    chat_id,
                    mid,
                    db_path=path,
                    protect=True,
                    kind=f"loading:{k}",
                )
                protect_message(chat_id, mid, db_path=path, kind=f"loading:{k}")
            except Exception:
                pass
        except Exception:
            logger.debug("記住 LOADING orphan 略過", exc_info=True)

    def _forget_progress_orphan(self, actor: str, kind: str = "") -> None:
        path = str(getattr(self, "db_path", "") or "").strip()
        key = str(actor or "")
        if not path or not key:
            return
        try:
            import sqlite3

            conn = sqlite3.connect(path, timeout=8.0)
            try:
                if kind:
                    rows = conn.execute(
                        "SELECT chat_id, message_id FROM tg_progress_orphans WHERE actor=? AND kind=?",
                        (key, str(kind)),
                    ).fetchall()
                    conn.execute(
                        "DELETE FROM tg_progress_orphans WHERE actor=? AND kind=?",
                        (key, str(kind)),
                    )
                else:
                    rows = conn.execute(
                        "SELECT chat_id, message_id FROM tg_progress_orphans WHERE actor=?",
                        (key,),
                    ).fetchall()
                    conn.execute(
                        "DELETE FROM tg_progress_orphans WHERE actor=?",
                        (key,),
                    )
                conn.commit()
            finally:
                conn.close()
            try:
                from tg_message_ttl import unprotect_message

                for row in rows or []:
                    unprotect_message(row[0], row[1], db_path=path)
            except Exception:
                pass
        except Exception:
            logger.debug("清 LOADING orphan 列略過", exc_info=True)

    def _list_progress_orphans(self, actor: str = "") -> list:
        path = str(getattr(self, "db_path", "") or "").strip()
        if not path:
            return []
        self._ensure_progress_orphan_table()
        try:
            import sqlite3

            conn = sqlite3.connect(path, timeout=8.0)
            try:
                if actor:
                    rows = conn.execute(
                        "SELECT actor, kind, chat_id, message_id FROM tg_progress_orphans WHERE actor=?",
                        (str(actor),),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT actor, kind, chat_id, message_id FROM tg_progress_orphans"
                    ).fetchall()
            finally:
                conn.close()
        except Exception:
            return []
        out = []
        for row in rows or []:
            out.append(
                {
                    "actor": str(row[0] or ""),
                    "kind": str(row[1] or ""),
                    "chat_id": int(row[2] or 0),
                    "message_id": int(row[3] or 0),
                }
            )
        return out

    async def _reclaim_progress_orphans(self, bot, *, actor: str = "") -> int:
        """刪碟上殘留的 LOADING 泡泡（部署殺死後／menu／start）。兩人各清各的。"""
        if bot is None:
            return 0
        rows = self._list_progress_orphans(actor)
        n = 0
        for row in rows:
            chat_id = int(row.get("chat_id") or 0)
            mid = int(row.get("message_id") or 0)
            if not chat_id or not mid:
                self._forget_progress_orphan(row.get("actor") or "", row.get("kind") or "")
                continue
            try:
                await bot.delete_message(chat_id=chat_id, message_id=mid)
                n += 1
                try:
                    from tg_message_ttl import forget_outbound

                    forget_outbound(
                        chat_id,
                        mid,
                        db_path=getattr(self, "db_path", "") or "",
                    )
                except Exception:
                    pass
            except Exception:
                pass
            self._forget_progress_orphan(row.get("actor") or "", row.get("kind") or "")
        return n

    async def _start_plain_wait(
        self,
        message,
        *,
        text_fn,
        actor: str = "",
        kind: str = "",
        gen: int = 0,
        max_elapsed: float | None = None,
        overtime_keep: bool = False,
    ):
        """查股那種連續更新的方塊。不掛鍵盤，免得刪掉時把主選單收走。

        有 actor/kind/gen 時：過期 generation 不准再 edit；海選／飆大各自一則。
        edit_text 一律 ≤2s：海選全掃再重，飆大 LOADING 秒數也不准凍住。
        max_elapsed／overtime_keep：勝率當場重掃可超過預設 120s，不准先收框再丟假逾時。
        """
        if actor and kind and not self._actor_op_alive(actor, kind, gen):
            return None, None, None
        wait_msg = None
        try:
            wait_msg = await message.reply_text(text_fn(0), parse_mode="HTML")
        except Exception:
            return None, None, None
        # 秒數從氣泡真的送出後算：send 卡住時不准一出現就是「已 6 秒」。
        t0 = time.monotonic()
        stop = asyncio.Event()
        max_elapsed = float(
            max_elapsed
            if max_elapsed is not None
            else (getattr(self, "_WAIT_MAX_ELAPSED_S", 120.0) or 120.0)
        )
        # overtime_keep 可過預估續跳秒，但仍要絕對硬頂：不准「好了這則會消失」永遠釘在話筒
        hard_cap = float(
            getattr(self, "_WAIT_HARD_CAP_S", None)
            or max(max_elapsed * 2.5, 900.0)
        )

        async def _tick() -> None:
            while not stop.is_set():
                try:
                    chat = getattr(message, "chat", None)
                    if chat is not None and hasattr(chat, "send_action"):
                        await asyncio.wait_for(chat.send_action("typing"), timeout=1.0)
                except Exception:
                    pass
                elapsed = time.monotonic() - t0
                if elapsed >= hard_cap or (
                    elapsed >= max_elapsed and not overtime_keep
                ):
                    # 硬上限：收起殘框，不准永遠停在「已 N 秒」
                    try:
                        await self._dismiss_progress_now(wait_msg)
                    except Exception:
                        pass
                    if actor and kind:
                        self._unregister_actor_wait(actor, kind, gen=gen)
                        self._forget_progress_orphan(actor, kind)
                    break
                await self._safe_edit_text(
                    wait_msg,
                    text_fn(int(elapsed)),
                    parse_mode="HTML",
                )
                # overtime_keep：過預估上限改慢拍續跳秒，重掃／出圖仍在跑
                tick_gap = 5.0 if (elapsed >= max_elapsed and overtime_keep) else 1.0
                try:
                    await asyncio.wait_for(stop.wait(), timeout=tick_gap)
                    break
                except asyncio.TimeoutError:
                    pass
                if actor and kind and not self._actor_op_alive(actor, kind, gen):
                    break

        task = asyncio.create_task(_tick())
        if actor and kind:
            self._register_actor_wait(
                actor, kind, gen=gen, wait_msg=wait_msg, stop=stop, task=task
            )
        return wait_msg, stop, task

    async def _stop_plain_wait(
        self,
        wait_msg,
        stop,
        task,
        *,
        actor: str = "",
        kind: str = "",
        gen: int = 0,
    ) -> None:
        if stop is not None:
            stop.set()
        if task is not None:
            task.cancel()
            try:
                await asyncio.wait_for(task, timeout=0.5)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
        if actor and kind:
            self._unregister_actor_wait(actor, kind, gen=gen)
        # 過期 generation：只刪自己的等待框，不准再當成「成功收起」去蓋別鍵。
        await self._magic_dismiss(wait_msg)

    @staticmethod
    async def _silence_wait_ticker(stop, task) -> None:
        """停掉每秒 edit。出圖迴圈若繼續每秒改等待泡泡，會跟送圖搶同一聊天室，越後面越慢。"""
        if stop is not None:
            stop.set()
        if task is not None:
            task.cancel()
            try:
                await asyncio.wait_for(task, timeout=0.5)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass

    async def _reply_winrate_photo(self, message, path: str, **kwargs) -> bool:
        """快取圖再按走 file_id。file_id 失效才重傳檔案。"""
        ref = _winrate_photo_ref(path)
        use_id = isinstance(ref, str) and ref != path and not os.path.isfile(ref)

        async def _upload() -> bool:
            send_path = self._prepare_lookup_album_photo(path)
            with open(send_path, "rb") as f:
                sent = await message.reply_photo(photo=f, parse_mode="HTML", **kwargs)
            _winrate_remember_photo(path, sent)
            return True

        if use_id:
            try:
                await message.reply_photo(photo=ref, parse_mode="HTML", **kwargs)
                return True
            except Exception:
                logger.debug("勝率買點 file_id 重送失敗，改傳檔", exc_info=True)
        return await _upload()

    @staticmethod
    def _png_looks_ok(path: str, *, min_bytes: int = 24_000, min_w: int = 400, min_h: int = 500) -> bool:
        """PNG 或 JPEG 都算有效圖。查股相簿格是 .album.jpg，只認 PNG 魔術字會整組改送文字。"""
        if not path or not os.path.exists(path):
            return False
        try:
            if os.path.getsize(path) < min_bytes:
                return False
            with open(path, "rb") as f:
                head = f.read(8)
            if head == b"\x89PNG\r\n\x1a\n":
                with open(path, "rb") as f:
                    f.read(8)
                    f.read(4)
                    if f.read(4) != b"IHDR":
                        return False
                    w, h = struct.unpack(">II", f.read(8))
                return w >= min_w and h >= min_h
            if head[:3] == b"\xff\xd8\xff":
                from PIL import Image

                with Image.open(path) as im:
                    w, h = im.size
                return w >= min_w and h >= min_h
            return False
        except Exception:
            return False

    @staticmethod
    def _fit_lookup_photo_wh(w: int, h: int) -> tuple:
        """源圖像素夠就原尺寸送。只在超過 Telegram 寬+高 10000 或長寬比 20 時縮小。不准硬拉大。"""
        w = max(1, int(w))
        h = max(1, int(h))
        long_s, short_s = (w, h) if w >= h else (h, w)
        if short_s > 0 and long_s / float(short_s) > _LOOKUP_TG_MAX_RATIO:
            long_s = max(1, int(_LOOKUP_TG_MAX_RATIO * short_s))
            if w >= h:
                w = long_s
            else:
                h = long_s
        total = w + h
        if total > _LOOKUP_TG_MAX_WH:
            scale = _LOOKUP_TG_MAX_WH / float(total)
            w = max(1, int(w * scale))
            h = max(1, int(h * scale))
            while w + h > _LOOKUP_TG_MAX_WH:
                if w >= h and w > 1:
                    w -= 1
                elif h > 1:
                    h -= 1
                else:
                    break
        return w, h

    @staticmethod
    def _album_ratio_box(w: int, h: int) -> tuple[int, int]:
        """包住這張圖的最小 4:5，不拉大源圖像素。"""
        w = max(1, int(w))
        h = max(1, int(h))
        rw, rh = _LOOKUP_ALBUM_RATIO
        if w * rh >= h * rw:
            cw, ch = w, int(round(w * rh / float(rw)))
        else:
            ch, cw = h, int(round(h * rw / float(rh)))
        return WayneTelegramBot._cap_album_box(cw, ch)

    @staticmethod
    def _cap_album_box(cw: int, ch: int) -> tuple[int, int]:
        """超過 1920×2400 就等比縮小，維持 4:5。手機夠銳，傳檔才快。"""
        cw = max(1, int(cw))
        ch = max(1, int(ch))
        mw, mh = _LOOKUP_ALBUM_MAX
        scale = min(mw / float(cw), mh / float(ch), 1.0)
        if scale < 1.0:
            cw = max(1, int(round(cw * scale)))
            ch = max(1, int(round(ch * scale)))
        rw, rh = _LOOKUP_ALBUM_RATIO
        if cw * rh > ch * rw:
            ch = int(round(cw * rh / float(rw)))
        else:
            cw = int(round(ch * rw / float(rh)))
        if cw > mw or ch > mh:
            scale = min(mw / float(cw), mh / float(ch), 1.0)
            cw = max(1, int(round(cw * scale)))
            ch = max(1, int(round(ch * scale)))
        return WayneTelegramBot._fit_lookup_photo_wh(cw, ch)

    @staticmethod
    def _album_pair_box(paths: list) -> tuple[int, int]:
        """兩張同一格 4:5；大圖收到手機銳度上限再送。"""
        from PIL import Image

        cw = ch = 0
        for path in paths:
            if not path or not os.path.isfile(path):
                continue
            try:
                with Image.open(path) as im:
                    w, h = im.size
            except Exception:
                continue
            a, b = WayneTelegramBot._album_ratio_box(w, h)
            cw, ch = max(cw, a), max(ch, b)
        if cw <= 0 or ch <= 0:
            return _LOOKUP_ALBUM_CELL
        rw, rh = _LOOKUP_ALBUM_RATIO
        if cw * rh > ch * rw:
            ch = int(round(cw * rh / float(rw)))
        else:
            cw = int(round(ch * rw / float(rh)))
        return WayneTelegramBot._cap_album_box(cw, ch)

    @staticmethod
    def _prepare_album_cell(path: str, box: tuple[int, int] | None = None) -> str:
        """兩張裁成同一格 4:5 JPEG，對話框左右並排；點開原像素。不准拉大。"""
        from PIL import Image

        if not path or not os.path.isfile(path):
            return path
        try:
            im = Image.open(path)
            im.load()
            if im.mode == "RGBA":
                bg = Image.new("RGB", im.size, _LOOKUP_ALBUM_BG)
                bg.paste(im, mask=im.split()[-1])
                im = bg
            elif im.mode != "RGB":
                im = im.convert("RGB")
            w, h = im.size
            if w <= 0 or h <= 0:
                return path
            cw, ch = box or WayneTelegramBot._album_ratio_box(w, h)
            scale = min(cw / float(w), ch / float(h), 1.0)
            nw = max(1, int(w * scale))
            nh = max(1, int(h * scale))
            if (nw, nh) == (w, h) and (cw, ch) == (w, h) and str(path).lower().endswith(
                (".jpg", ".jpeg", ".album.jpg")
            ):
                im.close()
                return path
            if (nw, nh) != (w, h):
                im = im.resize((nw, nh), Image.Resampling.LANCZOS)
            canvas = Image.new("RGB", (cw, ch), _LOOKUP_ALBUM_BG)
            canvas.paste(im, ((cw - nw) // 2, (ch - nh) // 2))
            im.close()
            out = path + ".album.jpg"
            canvas.save(
                out,
                "JPEG",
                quality=_LOOKUP_JPEG_QUALITY,
                subsampling=0,
                optimize=False,
            )
            if os.path.isfile(out) and os.path.getsize(out) > 0:
                return out
        except Exception:
            logger.exception("查股相簿並排格失敗 path=%s", path)
        return WayneTelegramBot._prepare_lookup_album_photo(path)

    @staticmethod
    def _letterbox_lookup_jpeg(path: str, box: tuple[int, int]) -> str:
        """contain 置中進指定格。襯底跟圖邊同色。"""
        from PIL import Image

        if not path or not os.path.isfile(path):
            return path
        try:
            im = Image.open(path)
            im.load()
            if im.mode == "RGBA":
                bg = Image.new("RGB", im.size, (245, 247, 250))
                bg.paste(im, mask=im.split()[-1])
                im = bg
            elif im.mode != "RGB":
                im = im.convert("RGB")
            w, h = im.size
            if w <= 0 or h <= 0:
                im.close()
                return path
            cw, ch = int(box[0]), int(box[1])
            if (
                (w, h) == (cw, ch)
                and str(path).lower().endswith((".jpg", ".jpeg", ".album.jpg", ".hq.jpg"))
            ):
                im.close()
                return path
            scale = min(cw / float(w), ch / float(h))
            nw = max(1, int(round(w * scale)))
            nh = max(1, int(round(h * scale)))
            if (nw, nh) != (w, h):
                im = im.resize((nw, nh), Image.Resampling.LANCZOS)
            try:
                rgb = im.convert("RGB")
                pts = [
                    (0, 0),
                    (nw - 1, 0),
                    (0, nh - 1),
                    (nw - 1, nh - 1),
                    (nw // 2, 0),
                    (nw // 2, nh - 1),
                ]
                samples = [rgb.getpixel(p) for p in pts]
                pad = tuple(int(sorted(s[i] for s in samples)[len(samples) // 2]) for i in range(3))
            except Exception:
                pad = (245, 247, 250)
            canvas = Image.new("RGB", (cw, ch), pad)
            canvas.paste(im, ((cw - nw) // 2, (ch - nh) // 2))
            im.close()
            out = path + ".hq.jpg"
            limit = _LOOKUP_TG_MAX_BYTES - 64
            for q in (
                _LOOKUP_JPEG_QUALITY,
                92,
                90,
                _LOOKUP_JPEG_QUALITY_FLOOR,
            ):
                canvas.save(
                    out,
                    "JPEG",
                    quality=int(q),
                    subsampling=0,
                    optimize=False,
                )
                if os.path.isfile(out) and 0 < os.path.getsize(out) <= limit:
                    return out
            if os.path.isfile(out) and os.path.getsize(out) > 0:
                return out
        except Exception:
            logger.exception("查股相簿轉高解析失敗 path=%s", path)
        return path

    @staticmethod
    def _prepare_native_lookup_jpeg(
        path: str,
        *,
        quality_ladder: tuple[int, ...] | None = None,
        quality_floor: int | None = None,
    ) -> str:
        """橫式原像素 JPEG。只在超過 Telegram 寬+高／檔案上限時縮小，不准套 4:5。"""
        from PIL import Image

        if not path or not os.path.isfile(path):
            return path
        # savefig 直出 JPEG、路徑常仍叫 .png：魔術字＋容量合格就不開 PIL（第二次送圖省重解）。
        try:
            with open(path, "rb") as fh:
                magic_jpeg = fh.read(3) == b"\xff\xd8\xff"
            sz0 = os.path.getsize(path)
        except OSError:
            magic_jpeg = False
            sz0 = 0
        # 容量合格仍要核寬+高≤10000：產業長圖常已是 JPEG，早退會讓話筒 sendPhoto 直接拒。
        if magic_jpeg and 0 < sz0 <= _LOOKUP_TG_MAX_BYTES - 64:
            try:
                with Image.open(path) as probe:
                    pw, ph = probe.size
                if (pw, ph) == WayneTelegramBot._fit_lookup_photo_wh(pw, ph):
                    return path
            except Exception:
                pass
        try:
            im = Image.open(path)
            im.load()
            if im.mode == "RGBA":
                bg = Image.new("RGB", im.size, (255, 255, 255))
                bg.paste(im, mask=im.split()[-1])
                im = bg
            elif im.mode != "RGB":
                im = im.convert("RGB")
            w, h = im.size
            if w <= 0 or h <= 0:
                im.close()
                return path
            nw, nh = WayneTelegramBot._fit_lookup_photo_wh(w, h)
            # 查股 savefig 直出 JPEG、路徑常仍叫 .png；認內容／format，不准再壓一次。
            already_jpeg = str(path).lower().endswith(
                (".jpg", ".jpeg", ".album.jpg", ".hq.jpg")
            ) or (getattr(im, "format", None) or "").upper() == "JPEG"
            if (nw, nh) == (w, h) and already_jpeg:
                try:
                    sz = os.path.getsize(path)
                except OSError:
                    sz = 0
                if 0 < sz <= _LOOKUP_TG_MAX_BYTES - 64:
                    im.close()
                    return path
            if (nw, nh) != (w, h):
                im = im.resize((nw, nh), Image.Resampling.LANCZOS)
            out = path + ".hq.jpg"
            limit = _LOOKUP_TG_MAX_BYTES - 64
            floor = int(quality_floor if quality_floor is not None else _LOOKUP_JPEG_QUALITY_FLOOR)
            ladder = quality_ladder or (
                _LOOKUP_JPEG_QUALITY,
                92,
                90,
                _LOOKUP_JPEG_QUALITY_FLOOR,
            )
            qs: list[int] = []
            for q in ladder:
                qi = int(q)
                if qi < floor:
                    continue
                if qi not in qs:
                    qs.append(qi)
            if floor not in qs:
                qs.append(floor)
            work_im = im
            for shrink_pass in range(4):
                for q in qs:
                    work_im.save(
                        out,
                        "JPEG",
                        quality=int(q),
                        subsampling=0,
                        optimize=False,
                    )
                    if os.path.isfile(out) and 0 < os.path.getsize(out) <= limit:
                        im.close()
                        return out
                # 第3／4張：超 10MB 先等比縮像素，quality 仍守 chart floor
                if shrink_pass >= 3:
                    break
                ww, hh = work_im.size
                if ww <= 400 or hh <= 400:
                    break
                nw2 = max(400, int(ww * 0.92))
                nh2 = max(400, int(hh * 0.92))
                if (nw2, nh2) == (ww, hh):
                    break
                work_im = work_im.resize((nw2, nh2), Image.Resampling.LANCZOS)
            im.close()
            if os.path.isfile(out) and os.path.getsize(out) > 0:
                return out
        except Exception:
            logger.exception("查股橫式原圖像轉 JPEG 失敗 path=%s", path)
        return path

    @staticmethod
    def _prepare_lookup_album_photo(path: str, kind: str = "") -> str:
        """查股所有圖（含籌碼／產業／結構／大量／導航）：原生像素 JPEG。
        不准 4:5 letterbox 白底墊版；一張圖＝內容本身、能大就大。"""
        k = str(kind or "").strip().lower()
        if k in _LOOKUP_CHART_KINDS:
            return WayneTelegramBot._prepare_native_lookup_jpeg(
                path,
                quality_ladder=(_LOOKUP_JPEG_QUALITY, 94, 93, _LOOKUP_JPEG_QUALITY_CHART_FLOOR),
                quality_floor=_LOOKUP_JPEG_QUALITY_CHART_FLOOR,
            )
        return WayneTelegramBot._prepare_native_lookup_jpeg(path)

    @staticmethod
    def _chart_png_looks_ok(path: str) -> bool:
        """併發產圖偶發殘缺檔（只有標題、中間全白）；送出前擋掉。"""
        return WayneTelegramBot._png_looks_ok(path, min_bytes=48_000, min_w=500, min_h=900)

    @staticmethod
    def _market_landscape_chart_ok(path: str) -> bool:
        """大盤橫式走勢。不准用查股直式高 900 把已畫出的台指期盤後整張丟掉。"""
        return WayneTelegramBot._png_looks_ok(path, min_bytes=12_000, min_w=600, min_h=480)

    @staticmethod
    def _chart_reject_reason(path: str) -> str:
        """失敗句要講原因。沒有檔、太小、太扁各一句，不編 K。"""
        if not path or not os.path.exists(path):
            return "沒有畫出圖檔。"
        try:
            size = os.path.getsize(path)
        except OSError:
            return "圖檔讀不到。"
        if size < 12_000:
            return f"圖檔只有 {size} bytes，不送。"
        try:
            from PIL import Image

            with Image.open(path) as im:
                w, h = im.size
        except Exception:
            return "圖檔打不開。"
        if w < 600 or h < 480:
            return f"圖只有 {w}×{h}，不送。"
        return "圖檔檢查沒過。"

    async def screen_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        uid = str(update.effective_user.id)
        await self._run_manual_screening(update.message, uid)

    def _screen_uni_inline(self):
        return None

    async def _start_screen_pick(self, message, uid: str) -> None:
        await self._run_manual_screening(message, uid)

    async def _handle_screen_pick(self, message, uid: str, text: str, *, actor: str) -> bool:
        from buy_streak import MARKET_ALL, MARKET_EM, MARKET_TW, MARKET_TWO, parse_universe

        t = _normalize_menu_text(text)
        if t == MENU_BTN_BACK_MAIN:
            await self._restore_main_menu(message, uid)
            return True
        uni = parse_universe(t)
        if uni == MARKET_EM or t in ("興櫃海選", "興櫃名單"):
            self._pending.pop(actor, None)
            await self._run_emerging_screening(message)
            return True
        if uni in (MARKET_ALL, MARKET_TW, MARKET_TWO):
            self._pending.pop(actor, None)
            await self._run_manual_screening(message)
            return True
        if _text_escapes_pending(t):
            return False
        await self._start_screen_pick(message, uid)
        return True

    async def _handle_screen_pick_callback(self, q, uid: str, data: str) -> None:
        try:
            await q.answer()
        except Exception:
            pass
        op = (data or "").split(":")[1] if ":" in (data or "") else ""
        if op == "home":
            await self._restore_main_menu(q.message, uid)
            return
        actor = self._actor_key(q.message, uid=uid)
        self._pending.pop(actor, None)
        if op == "em":
            await self._run_emerging_screening(q.message)
            return
        if op == "listed":
            await self._run_manual_screening(q.message)
            return
        await self._start_screen_pick(q.message, uid)

    async def emerging_screen_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._run_emerging_screening(update.message)

    async def _run_emerging_screening(self, message, uid: str = ""):
        """興櫃獨立海選：不跟上市櫃海選搶同一把鎖、不寫進上市櫃快取。"""
        uid = str(uid or self._menu_uid_from_message(message) or "")
        # LOADING 先於 _reply_menu（未讀標籤會打 DB）。
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "興櫃海選進行中",
                s,
                now="櫃買日均價",
                rest="剛離零／紅箭確認",
                fill_sec=120.0,
            ),
        )
        hub = self._reply_menu(uid)
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(self.screener.run_emerging_screening, None, True),
                timeout=240.0,
            )
        except asyncio.TimeoutError:
            await self._stop_plain_wait(*wait_h)
            wait_h = (None, None, None)
            await message.reply_text(
                "興櫃海選逾時。請稍後再到連買區最底按「興櫃海選」，或直接打「興櫃海選」。",
                reply_markup=hub,
            )
            return
        except Exception:
            logger.exception("興櫃海選失敗")
            await self._stop_plain_wait(*wait_h)
            wait_h = (None, None, None)
            await message.reply_text(
                "興櫃海選失敗。請稍後再到連買區最底按「興櫃海選」，或直接打「興櫃海選」。",
                reply_markup=hub,
            )
            return
        finally:
            await self._stop_plain_wait(*wait_h)
        n = int(result.get("n") or 0)
        if n <= 0:
            await message.reply_html(
                "興櫃海選：目前沒有可用的官方日均價序列。\n"
                "請等盤後同步櫃買「興櫃股票當日行情表」後，再到連買區最底按「興櫃海選」，"
                "或直接打「興櫃海選」。",
                reply_markup=hub,
                disable_web_page_preview=True,
            )
            return
        await self._reply_screening_payload(message, result)
        await message.reply_html(
            f"以上是<b>興櫃</b>獨立名單（官方日均價 {html_escape(str(result.get('as_of') or ''))}，"
            f"掃描 {n} 檔）。上市櫃請再按「海選」，選上市櫃。",
            reply_markup=hub,
            disable_web_page_preview=True,
        )

    async def _reply_trade_list(
        self,
        message,
        rows: list,
        *,
        title: str,
        subtitle: str,
        bucket_key: str,
        topic: str,
        live_bucket: str | None = None,
    ):
        from screening_engine import LINE_BUCKET_TITLES, _stock_card_html, stamp_entry_stars
        from trade_live import apply_trade_live
        from universe import is_screen_equity

        rows = [
            r
            for r in list(rows)
            if is_screen_equity(
                str(r.get("code") or r.get("stock_id") or ""),
                str(r.get("name") or r.get("stock_name") or ""),
            )
        ]
        pre_live = len(rows)
        raw_rows = list(rows)
        live_skipped = False
        if live_bucket:
            try:
                rows = await asyncio.wait_for(
                    asyncio.to_thread(apply_trade_live, raw_rows, self.db_path, live_bucket),
                    timeout=45.0,
                )
            except asyncio.TimeoutError:
                logger.warning("%s 盤中複核逾時，今天沒有（不送昨收候選）", live_bucket)
                rows = []
                live_skipped = True
            else:
                live_skipped = False

        label = LINE_BUCKET_TITLES.get(bucket_key, "")
        rows = stamp_entry_stars(list(rows or []), bucket_key)
        cards = [_stock_card_html(r, i + 1, bucket_label=label) for i, r in enumerate(rows)]
        # 當沖／隔日沖空名單＝中等密度結論置頂（2026-12-02 點頭）
        # live_bucket 實際傳 "daytrade"（見 daytrade_cmd），不准只認 day_trade
        if not cards and live_bucket in ("day_trade", "daytrade", "overnight"):
            body = (
                f"<b>{title}</b>　今天沒有\n"
                f"<i>{subtitle}</i>\n"
                "＋3%／＋6%／均價停損＝收盤比例推算，不是現價成交。\n"
                "（盤中節奏，不是黃金買點）"
            )
        else:
            head = f"<b>{title}</b>\n<i>{subtitle}</i>\n────────────────"
            if cards:
                body = head + "\n" + "\n".join(cards)
            elif pre_live > 0 or live_skipped:
                body = head + "\n<i>今天沒有。盤中對不上現價。</i>"
            else:
                body = head + "\n<i>今日無符合</i>"
        picks = [(r.get("code") or r.get("stock_id"), r.get("name") or r.get("stock_name")) for r in rows[:12]]
        chunks = chunk_telegram_html(body, 3500) or [body]
        last = len(chunks) - 1
        for j, chunk in enumerate(chunks):
            is_last = j == last
            kb = self._picks_keyboard(
                picks,
                include_menu=is_last,
                screen_pack_id=bucket_key if is_last else None,
                topic=topic,
            )
            await message.reply_html(chunk, reply_markup=kb, disable_web_page_preview=True)

    async def _run_trade_bucket(
        self,
        message,
        *,
        bucket_key: str,
        live_bucket: str,
        title: str,
        subtitle: str,
        topic: str,
        status_text: str,
        menu_label: str,
        loader,
    ):
        from trading_calendar import (
            daytrade_closed_message,
            daytrade_closed_title,
            daytrade_list_heading,
            is_tw_equity_session,
            is_tw_tail_session,
            overnight_list_heading,
            tw_session_phase,
        )

        uid = str(
            _ACTIVE_PHONE_UID.get()
            or getattr(getattr(message, "from_user", None), "id", "")
            or ""
        )
        actor = self._actor_key(message, uid=uid)
        # 當沖／隔日沖各一把；不准跟剛脫離零／勝率／洞燭共用 actor 一把鎖。
        slot_kind = str(live_bucket or bucket_key or "trade")
        if not self._trade_slot_try_begin(actor, slot_kind):
            await message.reply_text(
                f"{menu_label}進行中，請稍候完成後再按。",
                reply_markup=self._reply_menu(uid),
            )
            return
        # 進度泡泡不掛 ReplyKeyboard，否則 delete 時兩排主選單會被客戶端收掉。
        _ = status_text  # 舊靜態文案；改走 LOADING／倒數泡泡
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                f"{menu_label}進行中",
                s,
                now="複核現價",
                rest="推送名單",
                fill_sec=25.0,
            ),
        )
        try:
            await self._enter_main_menu(message, uid)
            phase = tw_session_phase()
            display_title = title
            effective_live_bucket = live_bucket
            effective_subtitle = subtitle
            if live_bucket == "daytrade" and not is_tw_equity_session():
                await self._stop_plain_wait(*wait_h)
                wait_h = (None, None, None)
                await message.reply_html(
                    f"<b>{daytrade_closed_title(phase)}</b>\n<i>{daytrade_closed_message(phase)}</i>",
                    reply_markup=self._reply_menu(uid),
                )
                return
            if live_bucket == "daytrade" and is_tw_equity_session():
                kind = "tail" if is_tw_tail_session() else "open"
                display_title, effective_subtitle = daytrade_list_heading(kind)
            if live_bucket == "overnight" and not is_tw_equity_session():
                effective_live_bucket = None
                display_title, effective_subtitle = overnight_list_heading(phase)
            try:
                rows = await asyncio.wait_for(asyncio.to_thread(loader), timeout=_TRADE_BUCKET_TIMEOUT)
            except asyncio.TimeoutError:
                await self._stop_plain_wait(*wait_h)
                wait_h = (None, None, None)
                await message.reply_text(
                    f"⚠️ {menu_label}查詢逾時（名單讀取較久）。"
                    "請稍後再按一次；若持續發生請回報。",
                    reply_markup=self._reply_menu(uid),
                )
                return
            await self._stop_plain_wait(*wait_h)
            wait_h = (None, None, None)
            if not rows:
                # 以該桶新鮮度為準：今日有別桶海選、當沖桶卻停在多日前 → 仍算未就緒
                as_of = self.screener.get_latest_trading_date()
                if not self.screener.trade_bucket_cache_ready(bucket_key, as_of):
                    from trading_calendar import format_trading_date_zh

                    as_of_label = format_trading_date_zh(as_of)
                    await message.reply_html(
                        f"<b>{display_title}</b>\n"
                        f"<i>今日名單尚未就緒（今早海選未完成，基準日 {html_escape(as_of_label)}）。"
                        "請按主選單「海選」執行後再查；會用盤中即時現價複核。</i>",
                        reply_markup=self._reply_menu(uid),
                    )
                else:
                    await message.reply_html(
                        f"<b>{display_title}</b>\n"
                        f"<i>昨收掃描後此桶無候選，或盤中複核後無符合標的。</i>",
                        reply_markup=self._reply_menu(uid),
                    )
                return
            await self._reply_trade_list(
                message,
                rows,
                title=display_title,
                subtitle=effective_subtitle,
                bucket_key=bucket_key,
                topic=topic,
                live_bucket=effective_live_bucket,
            )
        except asyncio.TimeoutError:
            await message.reply_text(
                f"⚠️ {menu_label}盤中複核逾時，請稍後再按一次。",
                reply_markup=self._reply_menu(uid),
            )
        except Exception:
            logger.exception("%s 查詢失敗", live_bucket)
            await message.reply_text(
                PHONE_BUSY,
                reply_markup=self._reply_menu(uid),
            )
        finally:
            self._trade_slot_end(actor, slot_kind)
            await self._stop_plain_wait(*wait_h)

    async def daytrade_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._run_trade_bucket(
            update.message,
            bucket_key="day_trade",
            live_bucket="daytrade",
            title="⚡ 當沖候選（盤中）",
            subtitle="盤中節奏名單，不是黃金買點、不是記買入建議。下面的＋3%、＋6%、均價停損，是用收盤乘比例的推算，不是現價、不是成交價。對不上現價的不列。",
            topic="daytrade",
            status_text="⚡ 當沖查詢中（盤中現價複核）…",
            menu_label="當沖",
            loader=self.screener.screen_daytrade,
        )

    async def overnight_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        await self._run_trade_bucket(
            update.message,
            bucket_key="overnight",
            live_bucket="overnight",
            title="⚡ 隔日沖候選（盤中即時）",
            subtitle="盤中節奏名單，不是黃金買點。只列此刻漲幅≥2.5%；對不上現價的不列。尾盤區間、開高、+7%是用收盤乘比例的推算，不是現價、不是成交價。現價旁小字＝報價時間。",
            topic="overnight",
            status_text="⚡ 隔日沖查詢中（盤中現價複核）…",
            menu_label="隔日沖",
            loader=self.screener.screen_overnight,
        )

    def _chong_zone_keyboard(self):
        """沖區子選：當沖／隔日沖（主選單已收成一顆）。"""
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("當沖", callback_data="daytrade"),
                    InlineKeyboardButton("隔日沖", callback_data="overnight"),
                ]
            ]
        )

    async def chong_zone_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = getattr(update, "effective_message", None) or getattr(update, "message", None)
        if msg is None:
            return
        await msg.reply_text(
            "沖區（盤中節奏・非黃金買點）\n選下面一項；也可直接打字「當沖」或「隔日沖」。",
            reply_markup=self._chong_zone_keyboard(),
        )

    async def wave_status_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """波浪位階：出圖前流水線 → 現況簡述＋遠／近／超近（同口；非買訊）。"""
        msg = getattr(update, "effective_message", None) or getattr(update, "message", None)
        if msg is None:
            return
        # 大盤頁圖下鈕進來時 msg 是 Bot 自己的訊息，uid 要從點的人拿
        uid = self._uid_from_update(update) or self._uid_from_message(msg)
        actor = self._actor_key(msg, uid=uid)
        wave_lock = self._wave_locks.setdefault(actor, asyncio.Lock())
        # 原子搶鎖：不准 locked() 後 await 再 acquire（concurrent_updates 會雙開）
        try:
            await asyncio.wait_for(wave_lock.acquire(), timeout=0.05)
        except asyncio.TimeoutError:
            await msg.reply_text(
                "上一組波浪位階還在出圖，請稍候再按。",
                reply_markup=self._keyboard(),
            )
            return
        # 畫面不能沉默：流水線／敘述可能數十秒，必須先出「進行中」泡泡
        wait_h = (None, None, None)
        wave_gen = 0
        try:
            wave_gen = await self._begin_actor_op(actor, "wave_status")
            wait_h = await self._start_plain_wait(
                msg,
                text_fn=lambda s: self._wait_bubble(
                    "波浪位階進行中",
                    s,
                    now="出圖前檢查",
                    rest="敘述＋三窗",
                    fill_sec=45.0,
                ),
                actor=actor,
                kind="wave_status",
                gen=wave_gen,
                max_elapsed=180.0,
                overtime_keep=True,
            )
            # 先跑 01–08 流水線；不過＝不送文、不送圖（不准文新圖舊或只擋圖）
            try:
                from biaoke_level_learn import run_teach_trio_preflight_pipeline

                pipe = await asyncio.to_thread(
                    run_teach_trio_preflight_pipeline, self.db_path
                )
            except Exception:
                logger.exception("波浪位階流水線失敗")
                pipe = {"ok": False, "fail_bits": ["出圖前準備失敗"], "pack": {}}
            if not (pipe or {}).get("ok"):
                await self._stop_plain_wait(*wait_h)
                wait_h = (None, None, None)
                bits = "、".join(
                    str(b) for b in ((pipe or {}).get("fail_bits") or [])[:3] if b
                )
                await msg.reply_text(
                    "大盤教具出圖前檢查未過（"
                    + (bits or "加權／費半／電子盤")
                    + "），這次先不送文與圖，請稍後再按一次。",
                    reply_markup=self._keyboard(),
                )
                return
            pack = (pipe or {}).get("pack") if isinstance(pipe, dict) else {}
            if not isinstance(pack, dict):
                pack = {}
            # 滾動版：最新官方柱（盤中疊最新柱）重算位階／上下關卡／翻轉條件
            brief = ""
            try:
                from wave_status_face import format_wave_status_html

                brief = (
                    await asyncio.to_thread(
                        format_wave_status_html, self.db_path, pack
                    )
                    or ""
                )
            except Exception:
                logger.exception("波浪位階滾動敘述略過")
                brief = ""
            phone_html = brief
            await self._stop_plain_wait(*wait_h)
            wait_h = (None, None, None)
            head = phone_html
            # Q28：敘述／位階材料空＝不送空殼圖；講清缺什麼並請再按
            pred_tw = ((pack.get("pred_levels") or {}).get("tw") or []) if isinstance(pack, dict) else []
            has_levels = bool(pred_tw) or bool((pack.get("key_levels") or {}) if isinstance(pack, dict) else {})
            brief_ok = bool(str(brief or "").strip()) or bool(str(phone_html or "").strip())
            if not brief_ok and not has_levels:
                await msg.reply_text(
                    "波浪位階材料這次沒湊齊（缺敘述／位階）。"
                    "不准送空資料；請稍後再按一次。",
                    reply_markup=self._keyboard(),
                )
                return
            if not self._actor_op_alive(actor, "wave_status", wave_gen):
                return
            if head:
                try:
                    await msg.reply_html(
                        head[:3500],
                        disable_web_page_preview=True,
                        reply_markup=self._keyboard(),
                    )
                except Exception:
                    await msg.reply_text(
                        "波浪位階文字這次送不出，先送三張圖。滾動推論・非買訊",
                        reply_markup=self._keyboard(),
                    )
            elif not has_levels:
                await msg.reply_text(
                    "波浪位階敘述這次沒湊齊，位階也缺；請再按一次。",
                    reply_markup=self._keyboard(),
                )
                return
            else:
                await msg.reply_text(
                    "波浪位階文字這次沒湊齊，先送遠／近／超近三張。滾動推論・非買訊",
                    reply_markup=self._keyboard(),
                )
            if not self._actor_op_alive(actor, "wave_status", wave_gen):
                return
            await self._send_market_wave_charts(
                msg, uid=uid, pack=pack, wait_title="波浪位階進行中"
            )
        finally:
            await self._stop_plain_wait(*wait_h)
            try:
                wave_lock.release()
            except RuntimeError:
                pass

    async def leave_zero_cmd(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE, pick: str = ""
    ):
        del context, pick
        await self._run_leave_zero_now(update.message)

    async def winrate_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        del context
        await self._run_winrate_buypoint(update.message, offset=0)

    async def _run_winrate_buypoint(self, message, *, offset: int = 0) -> None:
        """勝率買點：盤後名單重看；隔日盤中只留買點仍在且現價更低。"""
        from winrate_buypoint import (
            EMPTY_MSG,
            PAGE_SIZE,
            cached_winrate_pair,
            chain_roster_slots,
            header_html,
            next_page_callback,
            page_slice,
            pair_gap_html,
            render_stock_pair,
            resolve_button_rows,
        )

        uid = str(
            _ACTIVE_PHONE_UID.get()
            or getattr(getattr(message, "from_user", None), "id", "")
            or ""
        )
        actor = self._actor_key(message, uid=uid)
        slot_kind = "winrate"
        if not self._trade_slot_try_begin(actor, slot_kind):
            await message.reply_text(
                "勝率買點進行中，請稍候完成後再按。",
                reply_markup=self._reply_menu(uid),
            )
            return
        # pause＝送圖時降頻改泡泡（仍要跳秒），避免跟 reply_photo 狂搶；不准整段停表假死
        prog = {"now": "讀／補掃藍▲名單", "rest": "壓力區＋高低卡", "pause": False}
        wait_t0 = time.monotonic()
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "勝率買點進行中",
                s,
                now=prog["now"],
                rest=prog["rest"],
                fill_sec=float(_WINRATE_WAIT_MAX_S),
            ),
            max_elapsed=float(_WINRATE_WAIT_MAX_S),
            overtime_keep=True,
        )
        paint_stop = None
        paint_task = None
        try:
            # 名單重建逾時只包 resolve：不准出圖／送圖的 TimeoutError 冒充「名單重建逾時」。
            try:
                as_of, rows, mode = await asyncio.wait_for(
                    asyncio.to_thread(resolve_button_rows, self.db_path),
                    timeout=_WINRATE_RESOLVE_TIMEOUT,
                )
            except asyncio.TimeoutError:
                await message.reply_text(
                    "⚠️ 勝率買點名單重建逾時（盤後藍▲全掃較久）。"
                    "請稍後再按一次；晚上 21:00 名單齊了會比較快。",
                    reply_markup=self._reply_menu(uid),
                )
                return
            if mode == "filter" and rows:
                try:
                    from winrate_buypoint import silent_remember_filter

                    await asyncio.to_thread(
                        silent_remember_filter,
                        self.db_path,
                        roster_as_of=as_of,
                        kept=rows,
                    )
                except Exception:
                    logger.debug("勝率買點篩結果靜默落檔略過", exc_info=True)
            if not rows:
                await self._stop_plain_wait(*wait_h)
                wait_h = (None, None, None)
                await message.reply_text(EMPTY_MSG, reply_markup=self._reply_menu(uid))
                return
            chunk, off, has_next = page_slice(rows, offset, limit=PAGE_SIZE)
            head = header_html(as_of, len(rows), mode=mode, offset=off)
            await message.reply_html(head, disable_web_page_preview=True)
            # 標題出去後：停掉開場 ticker，改派出圖專用讀秒（預估隨檔數拉長）。
            # 內層 run_mpl_paint 鎖仍留（#492／#493 FreeType）；不准整頁批次 pairs。
            wait_msg = wait_h[0] if wait_h else None
            n_chunk = len(chunk)
            # fill＝已耗（含名單重掃）＋本頁出圖預估；否則長掃後立刻「已超過預估」假逾時。
            spent = max(0.0, time.monotonic() - wait_t0)
            paint_fill = spent + max(40.0, 25.0 * max(1, n_chunk))
            if wait_msg is not None and n_chunk:
                prog["now"] = f"出圖 1/{n_chunk}"
                prog["rest"] = "壓力區＋高低卡"
            await self._silence_wait_ticker(
                wait_h[1] if wait_h else None, wait_h[2] if wait_h else None
            )
            paint_stop = asyncio.Event()

            async def _paint_tick() -> None:
                # 準備圖：每秒；送圖 pause：最多 2.5 秒一拍——讀秒仍走，不准停在 1:26／1:50
                last_edit_m = 0.0
                while paint_stop is not None and not paint_stop.is_set():
                    if wait_msg is not None:
                        now_m = time.monotonic()
                        gap = 2.5 if prog.get("pause") else 1.0
                        if last_edit_m <= 0.0 or (now_m - last_edit_m) >= gap:
                            el = int(max(0.0, now_m - wait_t0))
                            await self._safe_edit_text(
                                wait_msg,
                                self._wait_bubble(
                                    "勝率買點進行中",
                                    el,
                                    now=prog["now"],
                                    rest=prog["rest"],
                                    fill_sec=paint_fill,
                                ),
                                parse_mode="HTML",
                            )
                            last_edit_m = time.monotonic()
                    try:
                        await asyncio.wait_for(paint_stop.wait(), timeout=0.5)
                        break
                    except asyncio.TimeoutError:
                        pass

            if wait_msg is not None and n_chunk:
                paint_task = asyncio.create_task(_paint_tick())

            async def _load_slot(i: int):
                row = chunk[i] if isinstance(chunk[i], dict) else {}
                sid = str(row.get("stock_id") or "").strip()
                name = str(row.get("stock_name") or "")
                if not sid:
                    return sid, name, "", "", name
                hit_v, hit_c = cached_winrate_pair(self.charts_dir, as_of, sid)
                if hit_v and hit_c:
                    prog["now"] = f"{sid} {i + 1}/{n_chunk}（快取）"
                    return sid, name, hit_v, hit_c, name
                prog["now"] = f"{sid} {i + 1}/{n_chunk} 圖準備中"
                prog["rest"] = f"還有 {max(0, n_chunk - i - 1)} 檔"

                def _pair(code=sid, nm=name):
                    return render_stock_pair(
                        self.db_path,
                        code,
                        nm,
                        charts_dir=self.charts_dir,
                        uid=uid or "wr",
                        as_of=as_of,
                        reuse_cache=True,
                    )

                try:
                    # 舊好 timeout=45；Render 冷啟略放寬，仍是「單檔」不是整頁
                    vpath, cpath, cap_name = await asyncio.wait_for(
                        asyncio.to_thread(_pair), timeout=60.0
                    )
                except Exception:
                    logger.exception("勝率買點出圖失敗 code=%s", sid)
                    vpath, cpath, cap_name = "", "", name or sid
                return sid, name, vpath, cpath, cap_name

            async def _send_slot(i: int, loaded) -> None:
                sid, name, vpath, cpath, cap_name = loaded
                if not sid:
                    return
                is_last = i == n_chunk - 1
                markup = None
                if is_last and has_next:
                    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
                    from winrate_buypoint import NEXT_PAGE_LABEL

                    markup = InlineKeyboardMarkup(
                        [
                            [
                                InlineKeyboardButton(
                                    NEXT_PAGE_LABEL,
                                    callback_data=next_page_callback(off + PAGE_SIZE),
                                )
                            ]
                        ]
                    )
                label = html_escape(cap_name or name or sid)
                sent_volume = False
                sent_card = False
                prog["now"] = f"{sid} {i + 1}/{n_chunk} 送圖中"
                prog["pause"] = True
                try:
                    if vpath and (os.path.isfile(vpath) or _winrate_photo_ref(vpath) != vpath):
                        try:
                            sent_volume = await self._reply_winrate_photo(
                                message,
                                vpath,
                                caption=f"<b>{html_escape(sid)}</b> {label}　壓力區間",
                            )
                        except Exception:
                            logger.exception("勝率買點壓力區送出失敗 code=%s", sid)
                            sent_volume = False
                    if cpath and (os.path.isfile(cpath) or _winrate_photo_ref(cpath) != cpath):
                        try:
                            sent_card = await self._reply_winrate_photo(
                                message,
                                cpath,
                                caption=f"<b>{html_escape(sid)}</b> {label}　高低溫度卡",
                                reply_markup=markup,
                            )
                        except Exception:
                            logger.exception("勝率買點高低卡送出失敗 code=%s", sid)
                            sent_card = False
                    if sent_card:
                        return
                    if markup is not None:
                        await message.reply_html(
                            f"<b>{html_escape(sid)}</b> {label}",
                            reply_markup=markup,
                            disable_web_page_preview=True,
                        )
                    else:
                        gap = pair_gap_html(
                            sid,
                            cap_name or name,
                            is_last=is_last,
                            has_volume=bool(sent_volume),
                            has_card=bool(sent_card),
                        )
                        if gap:
                            await message.reply_html(gap, disable_web_page_preview=True)
                finally:
                    prog["pause"] = False

            await chain_roster_slots(n_chunk, _load_slot, _send_slot)
            await self._stop_plain_wait(*wait_h)
        except Exception:
            logger.exception("勝率買點查詢失敗")
            await message.reply_text(PHONE_BUSY, reply_markup=self._reply_menu(uid))
        finally:
            if paint_stop is not None:
                paint_stop.set()
            if paint_task is not None:
                await self._silence_wait_ticker(paint_stop, paint_task)
                paint_task = None
            self._trade_slot_end(actor, slot_kind)
            await self._stop_plain_wait(*wait_h)

    def push_winrate_buypoint_page(
        self,
        chat_id: str,
        rows: List[Dict[str, Any]],
        *,
        as_of: str,
        offset: int = 0,
        mode: str = "full",
        uid: str = "",
        pairs: List[Tuple[str, str, str]] | None = None,
        vol_only: bool = False,
    ) -> bool:
        """同步推播一頁勝率買點（≤15）。回傳是否至少送出開頭／空文。

        pairs：可傳已渲好的 (vz, card, name) 同序清單，雙人推播只渲一次。
        vol_only：06:30 早報只要大量撐壓圖，不附高低卡（§14 2026-11-05）。
        """
        from winrate_buypoint import (
            EMPTY_MSG,
            PAGE_SIZE,
            NEXT_PAGE_LABEL,
            header_html,
            next_page_callback,
            page_slice,
            pair_gap_html,
            render_page_pairs,
        )

        dest = str(chat_id or "").strip()
        if not dest or not self.token:
            return False
        if not rows:
            return bool(self._send_html(dest, EMPTY_MSG, attach_menu=False))
        chunk, off, has_next = page_slice(rows, offset, limit=PAGE_SIZE)
        head = header_html(as_of, len(rows), mode=mode, offset=off)
        ok = bool(self._send_html(dest, head, attach_menu=False))
        rendered = pairs
        if rendered is None:
            rendered = render_page_pairs(
                self.db_path,
                chunk,
                charts_dir=self.charts_dir,
                uid=uid or "wr_push",
                as_of=as_of,
                reuse_cache=True,
            )
        if len(rendered) < len(chunk):
            rendered = list(rendered) + [("", "", "")] * (len(chunk) - len(rendered))
        vol_caption = "大量撐壓" if vol_only else "壓力區間"
        for i, row in enumerate(chunk):
            sid = str(row.get("stock_id") or "").strip()
            name = str(row.get("stock_name") or "")
            if not sid:
                continue
            vpath, cpath, cap_name = rendered[i]
            label = html_escape(cap_name or name or sid)
            markup = None
            if i == len(chunk) - 1 and has_next:
                from telegram import InlineKeyboardButton, InlineKeyboardMarkup

                markup = InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                NEXT_PAGE_LABEL,
                                callback_data=next_page_callback(off + PAGE_SIZE),
                            )
                        ]
                    ]
                )
            has_volume = bool(vpath and os.path.isfile(vpath))
            has_card = bool(cpath and os.path.isfile(cpath)) and not vol_only
            if has_volume:
                self._send_photo(
                    dest,
                    vpath,
                    caption=f"<b>{html_escape(sid)}</b> {label}　{vol_caption}",
                    reply_markup=markup if (vol_only or not has_card) else None,
                    already_html=True,
                )
            if has_card:
                self._send_photo(
                    dest,
                    cpath,
                    caption=f"<b>{html_escape(sid)}</b> {label}　高低溫度卡",
                    reply_markup=markup,
                    already_html=True,
                )
            elif markup is not None and not has_volume:
                self._send_html(
                    dest,
                    f"<b>{html_escape(sid)}</b> {label}",
                    extra_keyboard=markup,
                    attach_menu=False,
                )
            else:
                gap = pair_gap_html(
                    sid,
                    cap_name or name,
                    is_last=(i == len(chunk) - 1),
                    has_volume=has_volume,
                    has_card=has_card,
                )
                if gap:
                    self._send_html(dest, gap, attach_menu=False)
        return ok

    async def dongzhu_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE, code: str = ""):
        del context
        q = str(code or "").strip()
        if q:
            await self._send_dongzhu_hold(update.message, q)
            return
        await self._send_dongzhu_page(update.message)

    async def _send_dongzhu_theme(
        self,
        message,
        query: str = "",
        *,
        concept_code: str = "",
        trigger_sid: str = "",
        alt_concepts=None,
        show_leave: bool = True,
    ) -> bool:
        """洞燭族群／連動主題續漲雷達。命中回 True；未命中 False。"""
        from biaoke_field_scan import dongzhu_theme_page, dongzhu_theme_scan
        from theme_consensus import resolve_concept_theme

        uid = str(
            _ACTIVE_PHONE_UID.get()
            or getattr(getattr(message, "from_user", None), "id", "")
            or ""
        )
        actor = self._actor_key(message, uid=uid)
        q = str(query or "").strip()
        code = str(concept_code or "").strip()
        trig = str(trigger_sid or "").strip()
        theme = None
        try:
            if code:
                theme = {"concept_code": code}
            elif q:
                theme = await asyncio.to_thread(resolve_concept_theme, self.db_path, q)
        except Exception:
            logger.exception("洞燭主題對照失敗 q=%s code=%s", q, code)
            theme = None
        if not theme and not code:
            return False
        scan_key = code or q or str((theme or {}).get("concept_code") or "")
        if not scan_key:
            return False
        wait_h = (None, None, None)
        try:
            wait_h = await self._start_plain_wait(
                message,
                text_fn=lambda s: self._wait_bubble(
                    "洞燭先機進行中",
                    s,
                    now="讀族群多標籤" if not trig else "以股帶族連動",
                    rest="續漲奇兵排序",
                    fill_sec=22.0,
                ),
            )
            held_sids = self._dongzhu_held_sids(uid)

            def _bundle():
                data = dongzhu_theme_scan(
                    self.db_path,
                    scan_key,
                    trigger_sid=trig,
                    held_sids=held_sids,
                )
                html = dongzhu_theme_page(self.db_path, data, held_sids=held_sids)
                return html, data

            try:
                html, data = await asyncio.wait_for(
                    asyncio.to_thread(_bundle),
                    timeout=_DONGZHU_TIMEOUT,
                )
            except asyncio.TimeoutError:
                await message.reply_text(
                    "⚠️ 洞燭主題雷達逾時。請稍後再打一次族群名或連動族群。",
                    reply_markup=self._dongzhu_reply_menu(uid),
                )
                return True
            except Exception:
                logger.exception("洞燭主題雷達失敗")
                await message.reply_text(
                    PHONE_BUSY,
                    reply_markup=self._dongzhu_reply_menu(uid),
                )
                return True
            if not (data or {}).get("ok"):
                return False
            picks = []
            try:
                seen = set()
                for bucket in (
                    list((data or {}).get("scout_picks") or []),
                    list((data or {}).get("leader_refs") or []),
                ):
                    for item in bucket:
                        sid = str((item or {}).get("sid") or "").strip()
                        if not sid or sid in seen:
                            continue
                        seen.add(sid)
                        picks.append((sid, (item or {}).get("name") or "", ""))
            except Exception:
                picks = []
            await self._stop_plain_wait(*wait_h)
            wait_h = (None, None, None)
            self._pending[actor] = "dongzhu"
            chunks = chunk_telegram_html(html, 3500, reflow=True) or [html]
            last = len(chunks) - 1
            alts = list(alt_concepts or [])
            for j, chunk in enumerate(chunks):
                if j == last and alts and trig:
                    kb = self._dongzhu_theme_switch_keyboard(alts, trig, picks)
                else:
                    kb = self._dongzhu_picks_keyboard(picks if j == last else None)
                await message.reply_html(
                    chunk,
                    reply_markup=kb,
                    disable_web_page_preview=True,
                )
            if show_leave:
                await self._show_dongzhu_leave_key(message, uid)
            return True
        finally:
            await self._stop_plain_wait(*wait_h)

    async def _send_dongzhu_ripple(
        self,
        message,
        sid: str,
        *,
        concept_code: str = "",
        show_leave: bool = True,
    ) -> bool:
        """以股帶族：反查 CONCEPT → 同族續漲奇兵。"""
        from theme_consensus import concepts_for_stock

        stock_id = str(sid or "").strip()
        if not stock_id:
            return False
        try:
            concepts = await asyncio.to_thread(
                concepts_for_stock, self.db_path, stock_id
            )
        except Exception:
            logger.exception("concepts_for_stock 失敗 sid=%s", stock_id)
            return False
        if not concepts:
            return False
        forced = str(concept_code or "").strip()
        primary = None
        if forced:
            primary = next(
                (c for c in concepts if c.get("concept_code") == forced), None
            )
            if primary is None:
                primary = {
                    "concept_code": forced,
                    "concept_name": forced,
                    "purity_grade": "A",
                    "is_primary": 1,
                }
        else:
            primary = concepts[0]
        code = str(primary.get("concept_code") or "")
        # 其他 A 級主題可切換
        alts = [
            c
            for c in concepts
            if str(c.get("purity_grade") or "").upper() == "A"
            and str(c.get("concept_code") or "") != code
        ]
        return await self._send_dongzhu_theme(
            message,
            concept_code=code,
            trigger_sid=stock_id,
            alt_concepts=alts,
            show_leave=show_leave,
        )

    async def _send_dongzhu_hold(self, message, query: str) -> None:
        from biaoke_field_scan import dongzhu_hold_page

        uid = str(
            _ACTIVE_PHONE_UID.get()
            or getattr(getattr(message, "from_user", None), "id", "")
            or ""
        )
        actor = self._actor_key(message, uid=uid)
        q = str(query or "").strip()
        # 0) 多股空白分隔（2～4 檔）→ CONCEPT 交集反推主戰場
        tokens = [t for t in q.split() if t.strip()]
        if 2 <= len(tokens) <= 4:
            try:
                from theme_consensus import intersection_concepts_for_stocks

                sids: list[str] = []
                seen = set()
                for tok in tokens:
                    hits_i = lookup_stocks(self.db_path, tok)
                    if not hits_i:
                        continue
                    sid_i = str(hits_i[0].get("stock_id") or "").strip()
                    if sid_i and sid_i not in seen:
                        seen.add(sid_i)
                        sids.append(sid_i)
                if len(sids) >= 2:
                    inter = await asyncio.to_thread(
                        intersection_concepts_for_stocks, self.db_path, sids
                    )
                    if not inter:
                        self._pending[actor] = "dongzhu"
                        await message.reply_text(
                            "這幾檔股票目前沒有共同的 A/B 級主題交集，不強行湊對。\n"
                            "可改打單一代號看連動族群，或直接打族群名。",
                            reply_markup=self._dongzhu_reply_menu(uid),
                        )
                        return
                    if inter:
                        top = inter[0]
                        code = str(top.get("concept_code") or "")
                        if code:
                            # 借用 theme scan 頁面並標註交集鎖定
                            from biaoke_field_scan import (
                                dongzhu_theme_page,
                                dongzhu_theme_scan,
                            )

                            wait_h = await self._start_plain_wait(
                                message,
                                text_fn=lambda s: self._wait_bubble(
                                    "洞燭先機進行中",
                                    s,
                                    now="多股交集鎖定主戰場",
                                    rest="續漲奇兵排序",
                                    fill_sec=18.0,
                                ),
                            )
                            try:
                                held_sids = self._dongzhu_held_sids(uid)

                                def _bundle():
                                    data = dongzhu_theme_scan(
                                        self.db_path,
                                        code,
                                        trigger_sid=sids[0],
                                        held_sids=held_sids,
                                    )
                                    data["intersection_note"] = (
                                        "由多股交集鎖定主戰場："
                                        + "、".join(sids)
                                        + f" → {top.get('concept_name') or code}"
                                    )
                                    html = dongzhu_theme_page(
                                        self.db_path, data, held_sids=held_sids
                                    )
                                    return html, data

                                html, data = await asyncio.wait_for(
                                    asyncio.to_thread(_bundle),
                                    timeout=_DONGZHU_TIMEOUT,
                                )
                            finally:
                                await self._stop_plain_wait(*wait_h)
                            if (data or {}).get("ok"):
                                self._pending[actor] = "dongzhu"
                                chunks = chunk_telegram_html(html, 3500, reflow=True) or [
                                    html
                                ]
                                picks = list((data or {}).get("scout_picks") or [])
                                kb = self._dongzhu_theme_switch_keyboard(
                                    inter[1:4], sids[0], picks=picks
                                )
                                last = len(chunks) - 1
                                for j, chunk in enumerate(chunks):
                                    await message.reply_html(
                                        chunk,
                                        reply_markup=kb if j == last else None,
                                        disable_web_page_preview=True,
                                    )
                                await self._show_dongzhu_leave_key(message, uid)
                                return
            except Exception:
                logger.exception("洞燭多股交集分流失敗 q=%s", q)
        # 1) 先族群主題（太空AI／機器人…）→ 續漲奇兵雷達
        try:
            if await self._send_dongzhu_theme(message, q):
                return
        except Exception:
            logger.exception("洞燭主題分流失敗，改走能不能留")
        hits = lookup_stocks(self.db_path, q.split()[0].strip() if q else "")
        if not hits and q:
            hits = lookup_stocks(self.db_path, q)
        if not hits:
            self._pending[actor] = "dongzhu"
            await message.reply_text(
                "找不到這檔或族群。打『昇達科』自動連動太空AI奇兵，或直接打『族群名』。",
                reply_markup=self._dongzhu_reply_menu(uid),
            )
            return
        if hits_need_picker(hits):
            self._pending[actor] = "dongzhu"
            await message.reply_html(
                self._hits_list_html(hits, lead="打股名沒打準。點下面選這檔能不能留／連動族群。"),
                reply_markup=self._dongzhu_hits_keyboard(hits),
                disable_web_page_preview=True,
            )
            return
        sid = str(hits[0].get("stock_id") or "").strip()
        wait_h = (None, None, None)
        try:
            wait_h = await self._start_plain_wait(
                message,
                text_fn=lambda s: self._wait_bubble(
                    "洞燭先機進行中",
                    s,
                    now="讀這檔三層佔比",
                    rest="能不能留",
                    fill_sec=16.0,
                ),
            )
            try:
                held = sid in set(self._dongzhu_held_sids(uid))
                html = await asyncio.wait_for(
                    asyncio.to_thread(dongzhu_hold_page, self.db_path, sid, held=held),
                    timeout=_DONGZHU_TIMEOUT,
                )
            except asyncio.TimeoutError:
                await message.reply_text(
                    "⚠️ 洞燭先機查詢逾時。請稍後再打一次代號。",
                    reply_markup=self._dongzhu_reply_menu(uid),
                )
                return
            except Exception:
                logger.exception("洞燭先機能不能留失敗")
                await message.reply_text(
                    PHONE_BUSY,
                    reply_markup=self._dongzhu_reply_menu(uid),
                )
                return
            await self._stop_plain_wait(*wait_h)
            wait_h = (None, None, None)
            self._pending[actor] = "dongzhu"
            chunks = chunk_telegram_html(html, 3500, reflow=True) or [html]
            last = len(chunks) - 1
            kb = self._dongzhu_hold_keyboard(sid)
            for j, chunk in enumerate(chunks):
                await message.reply_html(
                    chunk,
                    reply_markup=kb if j == last else None,
                    disable_web_page_preview=True,
                )
            # 2) 能不能留之後：若有 A/B CONCEPT，自動以股帶族推連動奇兵
            rippled = False
            try:
                rippled = await self._send_dongzhu_ripple(
                    message, sid, show_leave=False
                )
            except Exception:
                logger.exception("洞燭以股帶族失敗 sid=%s", sid)
            # ReplyKeyboard 與 Inline 不能同則；另發離開鈕鍵盤。
            await self._show_dongzhu_leave_key(message, uid)
            if rippled:
                self._pending[actor] = "dongzhu"
        finally:
            await self._stop_plain_wait(*wait_h)

    async def _send_dongzhu_page(self, message) -> None:
        from biaoke_field_scan import PRE_BUY_WIN_BTN, dongzhu_page, dongzhu_picks

        uid = str(
            _ACTIVE_PHONE_UID.get()
            or getattr(getattr(message, "from_user", None), "id", "")
            or ""
        )
        actor = self._actor_key(message, uid=uid)
        slot_kind = "dongzhu"
        if not self._trade_slot_try_begin(actor, slot_kind):
            await message.reply_text(
                "洞燭先機進行中，請稍候完成後再按。",
                reply_markup=self._dongzhu_reply_menu(uid),
            )
            return
        try:
            cancel = getattr(self, "_dongzhu_cancel", None)
            if not isinstance(cancel, set):
                self._dongzhu_cancel = set()
                cancel = self._dongzhu_cancel
            cancel.discard(actor)
        except Exception:
            pass
        wait_h = (None, None, None)
        try:
            await self._enter_main_menu(message, uid)
            wait_h = await self._start_plain_wait(
                message,
                text_fn=lambda s: self._wait_bubble(
                    "洞燭先機進行中",
                    s,
                    now="讀佔比升降",
                    rest="分層排次級",
                    fill_sec=20.0,
                ),
            )
            try:
                held_sids = self._dongzhu_held_sids(uid)

                def _bundle():
                    data = dongzhu_picks(self.db_path)
                    html = dongzhu_page(
                        self.db_path, held_sids=held_sids, data=data
                    )
                    return html, data

                html, data = await asyncio.wait_for(
                    asyncio.to_thread(_bundle),
                    timeout=_DONGZHU_TIMEOUT,
                )
            except asyncio.TimeoutError:
                await message.reply_text(
                    "⚠️ 洞燭先機查詢逾時。請稍後再按一次；若持續發生請回報。",
                    reply_markup=self._dongzhu_reply_menu(uid),
                )
                return
            except Exception:
                logger.exception("洞燭先機查詢失敗")
                await message.reply_text(
                    PHONE_BUSY,
                    reply_markup=self._dongzhu_reply_menu(uid),
                )
                return
            picks = []
            try:
                seen = set()
                buy_sids = {
                    str(x.get("sid") or "")
                    for x in list((data or {}).get("buys") or [])
                    if x.get("sid")
                }
                for item in list((data or {}).get("recs") or []):
                    sid = str(item.get("sid") or "")
                    if not sid or sid in seen:
                        continue
                    seen.add(sid)
                    # 這型勝率只標在剛好也是黃金買點的檔；先機落後不加，不准發明買訊。
                    win = PRE_BUY_WIN_BTN if sid in buy_sids else ""
                    picks.append((sid, item.get("name") or "", win))
            except Exception:
                picks = []
            await self._stop_plain_wait(*wait_h)
            wait_h = (None, None, None)
            chunks = chunk_telegram_html(html, 3500, reflow=True) or [html]
            last = len(chunks) - 1
            for j, chunk in enumerate(chunks):
                kb = self._dongzhu_picks_keyboard(picks if j == last else None)
                await message.reply_html(
                    chunk,
                    reply_markup=kb,
                    disable_web_page_preview=True,
                )
            # 使用者已按離開洞燭：不准再掛離開鍵、不准把 pending 拉回。
            if actor in (getattr(self, "_dongzhu_cancel", None) or set()):
                return
            await self._show_dongzhu_leave_key(message, uid)
            self._pending[actor] = "dongzhu"
            # 靜默落檔：失敗不擋話筒、不准把％講進對話。
            try:
                from dongzhu_tape import snapshot_dongzhu_picks

                asyncio.create_task(
                    asyncio.to_thread(snapshot_dongzhu_picks, self.db_path)
                )
            except Exception:
                pass
        finally:
            await self._stop_plain_wait(*wait_h)
            self._trade_slot_end(actor, slot_kind)

    async def _run_leave_zero_now(self, message, pick: str = "0"):
        from live_quote import is_live_merge_window
        from screening_engine import _stock_card_html
        from universe import is_screen_equity

        del pick
        uid = str(
            _ACTIVE_PHONE_UID.get()
            or getattr(getattr(message, "from_user", None), "id", "")
            or ""
        )
        actor = self._actor_key(message, uid=uid)
        slot_kind = "leave_zero"
        if not self._trade_slot_try_begin(actor, slot_kind):
            await message.reply_text(
                "剛脫離零進行中，請稍候完成後再按。",
                reply_markup=self._reply_menu(uid),
            )
            return
        wait_h = (None, None, None)
        try:
            from trading_calendar import is_tw_equity_session, leave_zero_closed_message

            await self._enter_main_menu(message, uid)
            wait_h = await self._start_plain_wait(
                message,
                text_fn=lambda s: self._wait_bubble(
                    "剛脫離零進行中",
                    s,
                    now="讀高低卡獲利",
                    rest="複核剛離零",
                    fill_sec=20.0,
                ),
            )
            live_on = bool(is_live_merge_window())
            try:
                rows = await asyncio.wait_for(
                    asyncio.to_thread(
                        lambda: self.screener.screen_leave_zero_pick(pick="0")
                    ),
                    timeout=_LEAVE_ZERO_TIMEOUT,
                )
            except asyncio.TimeoutError:
                await message.reply_text(
                    "⚠️ 剛脫離零查詢逾時。請稍後再按一次；若持續發生請回報。",
                    reply_markup=self._reply_menu(uid),
                )
                return
            await self._stop_plain_wait(*wait_h)
            wait_h = (None, None, None)
            rows = [
                r
                for r in list(rows or [])
                if is_screen_equity(
                    str(r.get("code") or r.get("stock_id") or ""),
                    str(r.get("name") or r.get("stock_name") or ""),
                )
            ]
            title = "剛脫離零"
            # 中等密度・結論置頂（2026-12-02 點頭）
            n_rows = len(rows)
            max_star = 0
            for r in rows:
                try:
                    max_star = max(max_star, int(r.get("entry_stars") or 0))
                except (TypeError, ValueError):
                    pass
            subtitle = (
                f"{n_rows}檔　★最高{max_star}\n"
                "全市場剛離零母體（先看名單）。要動手：勝率買點＋圖上藍▲紅框還在。"
            )
            # 話筒剛離零＝screen_leave_zero_pick 全市場高低卡掃，不靠海選 screen_sessions。
            # 空名單＝真沒有昨零今離（或基準日缺柱）；不准誤說「請按海選」。
            empty = (
                "此刻沒有昨零今離的檔。" if live_on else "最近完整收沒有昨零今離的檔。"
            )
            extra = ""
            try:
                from sanchi_clocks import sanchi_note_html

                extra = sanchi_note_html()
            except Exception:
                extra = ""
            if not is_tw_equity_session():
                closed = f"<i>{leave_zero_closed_message()}</i>"
                extra = f"{extra}\n{closed}" if extra else closed
            if not rows:
                await message.reply_html(
                    self._leave_zero_case_html(
                        title,
                        "0檔　★最高0\n全市場剛離零母體。要動手看勝率買點＋藍▲紅框。",
                        f"<i>{empty}</i>\n規則：昨獲利貼零、今天離開 0；只列前8檔；未收不進官方。",
                        extra=extra,
                    ),
                    disable_web_page_preview=True,
                )
                return
            live_skipped = bool(rows) and bool(rows[0].get("_live_skipped"))
            cards = [
                _stock_card_html(r, i + 1, bucket_label="剛脫離零")
                for i, r in enumerate(rows)
            ]
            if live_skipped:
                extra = (
                    (extra + "\n" if extra else "")
                    + "<i>⚠️ 盤中即時價暫時無法複核，以下為昨收（請自行確認現價）。</i>"
                )
            cards_txt = "\n".join(cards) + "\n規則：昨獲利貼零、今天離開 0；只列前8檔；未收不進官方。"
            body = self._leave_zero_case_html(
                title, subtitle, cards_txt, extra=extra
            )
            picks = [
                (r.get("code") or r.get("stock_id"), r.get("name") or r.get("stock_name"))
                for r in rows[:MAX_PICK_INLINE_ROWS]
            ]
            chunks = chunk_telegram_html(body, 3500) or [body]
            last = len(chunks) - 1
            for j, chunk in enumerate(chunks):
                kb = self._leave_zero_section_keyboard(
                    picks if j == last else None,
                    include_menu=(j == last),
                    selected="0",
                )
                await message.reply_html(
                    chunk, reply_markup=kb, disable_web_page_preview=True
                )
        except Exception:
            logger.exception("剛脫離零查詢失敗")
            await message.reply_text(
                PHONE_BUSY,
                reply_markup=self._reply_menu(uid),
            )
        finally:
            self._trade_slot_end(actor, slot_kind)
            await self._stop_plain_wait(*wait_h)

    async def _send_market_page(self, message, *, status=None, wait_h=None) -> None:
        """大盤專頁：庫內結構 + 盤中 MIS 指數（不寫庫）。"""
        own_wait = False
        if wait_h is None and status is None:
            # v34：遠／近／超近改走「波浪位階」；大盤只讀指數＋盤後對照圖。
            wait_h = await self._start_plain_wait(
                message,
                text_fn=lambda s: self._wait_bubble(
                    "大盤進行中",
                    s,
                    now="讀指數",
                    rest="盤後對照圖",
                    fill_sec=20.0,
                ),
            )
            own_wait = True
        elif wait_h is None and status is not None:
            wait_h = (status, None, None)

        async def _end_wait() -> None:
            nonlocal wait_h
            if wait_h is None:
                return
            await self._stop_plain_wait(*wait_h)
            wait_h = None

        html = ""
        live_quote = None
        try:

            def _build():
                from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout

                from live_quote import fetch_mis_index_quote
                from phone_data_fresh import ensure_desk_fresh, lag_line_for_phone
                from taiwan_market import analyze_taiwan_market, format_taiwan_market_page_html

                # 大盤頁也要連最新：現貨／法人／美股／夜盤缺就補；不准靜默舊日
                try:
                    fresh = ensure_desk_fresh(
                        self.db_path, budget_sec=40.0, heal_us=True
                    )
                except Exception:
                    fresh = None
                live = None
                snap: dict = {}
                with ThreadPoolExecutor(max_workers=2) as ex:
                    live_f = ex.submit(fetch_mis_index_quote)
                    snap_f = ex.submit(
                        analyze_taiwan_market, self.db_path, None, db_only=True, page_light=True
                    )
                    try:
                        live = live_f.result(timeout=_MARKET_MIS_TIMEOUT)
                    except FutTimeout:
                        logger.warning("大盤 MIS 子逾時 %.0fs", _MARKET_MIS_TIMEOUT)
                        live = None
                    except Exception:
                        logger.debug("大盤 MIS 略過", exc_info=True)
                        live = None
                    try:
                        snap = snap_f.result(timeout=_MARKET_ANALYZE_TIMEOUT) or {}
                    except FutTimeout:
                        logger.warning("大盤 analyze 子逾時 %.0fs", _MARKET_ANALYZE_TIMEOUT)
                        snap = {"ok": False, "regime": "unknown", "brief": "加權讀取較慢"}
                    except Exception:
                        logger.exception("大盤 analyze 失敗")
                        snap = {"ok": False, "regime": "unknown", "brief": "加權讀取異常"}
                as_of = str((snap or {}).get("as_of") or "")[:8]
                from us_overnight import load_us_overnight, refresh_us_for_market_page

                us_press: dict = {}
                try:
                    with ThreadPoolExecutor(max_workers=1) as us_ex:
                        us_f = us_ex.submit(refresh_us_for_market_page, self.db_path, as_of)
                        us_press = us_f.result(timeout=_MARKET_US_REFRESH_TIMEOUT) or {}
                except FutTimeout:
                    logger.warning(
                        "大盤美股刷新子逾時 %.0fs → 改用庫內列", _MARKET_US_REFRESH_TIMEOUT
                    )
                    try:
                        us_press = load_us_overnight(self.db_path, as_of) or {}
                    except Exception:
                        us_press = {}
                    if not us_press:
                        us_press = {
                            "ok": False,
                            "_press_miss": True,
                            "_fallback": True,
                            "regime": "unknown",
                            "us_session": "",
                        }
                except Exception:
                    logger.exception("大盤美股刷新失敗")
                    try:
                        us_press = load_us_overnight(self.db_path, as_of) or {}
                    except Exception:
                        us_press = {
                            "ok": False,
                            "_press_miss": True,
                            "_fallback": True,
                            "regime": "unknown",
                        }
                try:
                    from cnn_fear import fetch_cnn_fear_greed

                    with ThreadPoolExecutor(max_workers=1) as cnn_ex:
                        fg_f = cnn_ex.submit(
                            fetch_cnn_fear_greed,
                            str((us_press or {}).get("us_session") or ""),
                        )
                        fg = fg_f.result(timeout=_MARKET_CNN_TIMEOUT)
                    if fg and isinstance(us_press, dict):
                        us_press = dict(us_press)
                        us_press["cnn_fear"] = fg
                except FutTimeout:
                    logger.warning("大盤 CNN 子逾時 %.0fs", _MARKET_CNN_TIMEOUT)
                except Exception:
                    logger.debug("CNN Fear & Greed 略過", exc_info=True)
                live_px = None
                try:
                    live_px = round(float((live or {}).get("price") or (live or {}).get("close") or 0), 0)
                except (TypeError, ValueError):
                    live_px = None
                memo_key = (
                    "market",
                    str(self.db_path),
                    as_of,
                    live_px,
                    str((us_press or {}).get("us_session") or ""),
                    str((us_press or {}).get("fetched_at") or ""),
                    bool((us_press or {}).get("_press_miss")),
                )
                now = time.monotonic()
                hit = _PAGE_HTML_CACHE.get(memo_key)
                if hit and (now - float(hit[0])) < _PAGE_HTML_TTL_SEC:
                    return hit[1]
                # 文字先出；美股／CNN／盤後卡子逾時不准吃掉整頁預算。
                html = format_taiwan_market_page_html(
                    self.db_path, live=live, snap=snap, us_snap=us_press
                )
                lag = lag_line_for_phone(fresh)
                if lag and lag not in html:
                    html = lag + "\n" + html
                from market_session_cards import assemble_session_cards

                bundle: dict = {
                    "us": {"session": "", "cards": [], "missing": []},
                    "tx": {"card": None, "missing": True},
                    "fear": None,
                    "notes": [],
                }
                try:
                    with ThreadPoolExecutor(max_workers=1) as card_ex:
                        card_f = card_ex.submit(
                            lambda: assemble_session_cards(
                                us_snap=us_press,
                                cnn_fear=(us_press or {}).get("cnn_fear"),
                            )
                        )
                        got = card_f.result(timeout=10)
                        if isinstance(got, dict):
                            bundle = got
                except Exception:
                    logger.debug("大盤盤後卡略過（不擋文字）", exc_info=True)
                notes = (bundle or {}).get("notes") or []
                if notes:
                    from tg_layout import html_escape

                    html = html + "\n" + "\n".join(html_escape(str(n)) for n in notes)
                packed = (html, live, bundle)
                _PAGE_HTML_CACHE[memo_key] = (now, packed)
                if len(_PAGE_HTML_CACHE) > 32:
                    oldest = min(_PAGE_HTML_CACHE.items(), key=lambda kv: float(kv[1][0]))
                    _PAGE_HTML_CACHE.pop(oldest[0], None)
                return packed

            html, live_quote, card_bundle = await asyncio.wait_for(
                asyncio.to_thread(_build), timeout=_MARKET_PAGE_TIMEOUT
            )
        except asyncio.TimeoutError:
            logger.warning("大盤專頁逾時 db=%s", self.db_path)
            await _end_wait()
            # 教具改走「波浪位階」；大盤逾時只回文字，不准再拖三張圖
            await message.reply_text(
                "大盤讀取逾時，請稍後再按一次。位階圖請按「波浪位階」。",
                reply_markup=self._keyboard(),
            )
            return
        except Exception:
            logger.exception("大盤專頁失敗")
            await _end_wait()
            await message.reply_text(PHONE_BUSY, reply_markup=self._keyboard())
            return
        # 表頭＋環境觀察＋燈號同一則；超長從加權指數之前切開。
        parts = chunk_telegram_html(html, reflow=True, cut_before="加權指數")
        if not parts:
            await _end_wait()
            await message.reply_text(
                "大盤資料暫時讀不到，請稍後再試。",
                reply_markup=self._keyboard(),
            )
            return
        try:
            uid_m = self._uid_from_message(message)
            for i, part in enumerate(parts):
                # 主鍵盤已在 market_cmd 入口釘好；末則改掛「波浪位階」快捷鈕（想看再點）
                kb = self._market_wave_entry_keyboard() if i == len(parts) - 1 else None
                await message.reply_html(
                    part, disable_web_page_preview=True, reply_markup=kb
                )
            if uid_m:
                try:
                    self._mark_menu_layout_ok(uid_m)
                except Exception:
                    pass
            await _end_wait()
            # 遠／近／超近改走「波浪位階」／飆大空白；大盤只留環境文字＋盤後卡
            await self._send_market_session_cards(
                message,
                card_bundle,
                uid=uid_m,
                wait_h=None,
            )
        except Exception as e:
            logger.exception("大盤 HTML 送出失敗")
            plain = html.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", "")
            await message.reply_text(
                f"大盤顯示失敗，改純文字：\n{plain[:3500]}",
                reply_markup=self._keyboard(),
            )
        finally:
            await _end_wait()
            _ = own_wait

    @staticmethod
    def _market_wave_entry_keyboard():
        """大盤頁圖下：波浪位階（位階＋遠／近／超近三張）快捷入口。"""
        return InlineKeyboardMarkup(
            [[InlineKeyboardButton(MARKET_WAVE_ENTRY_LABEL, callback_data=MARKET_WAVE_ENTRY_CB)]]
        )

    @staticmethod
    def _session_card_face(kind: str) -> str:
        return {
            "us": "美股走勢圖",
            "tx": "台指電子盤圖",
            "fear": "恐懼與貪婪指數圖",
        }.get(kind, "大盤附圖")

    def _paint_session_card_file(self, path: str, kind: str, spec: dict) -> str:
        from market_session_cards import paint_session_job

        return paint_session_job(path, kind, spec or {})

    def send_market_session_cards_to_chat(
        self, chat_id: str, bundle, *, uid: str = ""
    ) -> int:
        """同步寄出大盤附圖（06:30 早報）。順序：美股→台指電子盤→恐懼貪婪。"""
        from config import skip_chart_warmup
        from market_session_cards import session_card_jobs

        if skip_chart_warmup() or not bundle or not chat_id:
            return 0
        uid = str(uid or chat_id or "0")
        os.makedirs(self.charts_dir, exist_ok=True)
        sent = 0
        for kind, spec in session_card_jobs(bundle):
            path = self._scratch_chart_path(self.charts_dir, "MKT", kind, uid)
            heading = str((spec or {}).get("heading") or "")
            try:
                drawn = self._paint_session_card_file(path, kind, spec)
            except Exception:
                logger.exception("早報走勢圖失敗 %s", kind)
                drawn = ""
            if not drawn or not self._market_landscape_chart_ok(drawn):
                why = self._chart_reject_reason(drawn)
                self._send_plain(
                    chat_id, f"{self._session_card_face(kind)}這次畫不出來：{why}"
                )
                continue
            try:
                send_path = self._prepare_lookup_album_photo(drawn)
                self._send_photo(chat_id, send_path, caption=heading[:1024])
                sent += 1
            except Exception:
                logger.exception("早報走勢圖送出失敗 %s", kind)
                self._send_plain(
                    chat_id, f"{self._session_card_face(kind)}這次畫不出來，請稍後再試。"
                )
        return sent

    async def _send_market_session_cards(
        self, message, bundle, *, uid: str = "", wait_h=None
    ) -> None:
        """文字之後：美股四大 → 台指電子盤 → 恐懼與貪婪。沒有官方走勢的卡已在文字裡說明。

        wait_h：沿用大盤 LOADING；每張附圖前改階段文案，不准長沉默。
        """
        from config import skip_chart_warmup
        from market_session_cards import session_card_jobs

        if skip_chart_warmup() or not bundle:
            return
        uid = uid or self._uid_from_message(message)
        os.makedirs(self.charts_dir, exist_ok=True)
        phase_now = {
            "us": "美股走勢圖",
            "tx": "台指電子盤圖",
            "fear": "恐懼與貪婪圖",
        }
        status_msg = wait_h[0] if wait_h else None
        own_wait = False
        if status_msg is None and session_card_jobs(bundle):
            wait_h = await self._start_plain_wait(
                message,
                text_fn=lambda s: self._wait_bubble(
                    "大盤進行中",
                    s,
                    now="美股・台指・恐懼貪婪",
                    rest="對照圖",
                    fill_sec=25.0,
                ),
            )
            status_msg = wait_h[0] if wait_h else None
            own_wait = True
        t0 = time.monotonic()
        try:
            for kind, spec in session_card_jobs(bundle):
                if status_msg is not None:
                    elapsed = int(time.monotonic() - t0)
                    await self._safe_edit_text(
                        status_msg,
                        self._wait_bubble(
                            "大盤進行中",
                            elapsed,
                            now=phase_now.get(kind, self._session_card_face(kind)),
                            rest="對照圖",
                            fill_sec=25.0,
                        ),
                        parse_mode="HTML",
                    )
                path = self._scratch_chart_path(self.charts_dir, "MKT", kind, uid)
                heading = str((spec or {}).get("heading") or "")
                try:
                    from wayne_navigator import submit_mpl_paint

                    drawn = await asyncio.wait_for(
                        asyncio.wrap_future(
                            submit_mpl_paint(
                                lambda p=path, k=kind, s=spec: self._paint_session_card_file(
                                    p, k, s
                                )
                            )
                        ),
                        timeout=_CHART_RENDER_TIMEOUT,
                    )
                except Exception:
                    logger.exception("大盤走勢圖失敗 %s", kind)
                    drawn = ""
                if not drawn or not self._market_landscape_chart_ok(drawn):
                    why = self._chart_reject_reason(drawn)
                    await message.reply_text(
                        f"{self._session_card_face(kind)}這次畫不出來：{why}"
                    )
                    continue
                try:
                    send_path = self._prepare_lookup_album_photo(drawn)
                    with open(send_path, "rb") as f:
                        await message.reply_photo(
                            photo=f,
                            caption=heading[:1024],
                            reply_markup=None,
                        )
                except Exception:
                    logger.exception("大盤走勢圖送出失敗 %s", kind)
                    await message.reply_text(
                        f"{self._session_card_face(kind)}這次畫不出來，請稍後再試。"
                    )
        finally:
            if own_wait and wait_h is not None:
                await self._stop_plain_wait(*wait_h)

    @staticmethod
    def _market_teach_trio_caps() -> tuple:
        """大盤加權教具固定三張：遠／近／超近（外圍另送）。"""
        return (
            ("far_path", "遠窗"),
            ("near_path", "近窗"),
            ("micro_path", "超近窗"),
        )

    def _market_teach_path_ok(self, path: str) -> bool:
        p = str(path or "").strip()
        return bool(
            p
            and os.path.isfile(p)
            and self._png_looks_ok(p, min_bytes=8_000, min_w=480, min_h=280)
        )

    def _merge_market_teach_kit(self, primary: dict, fallback: dict) -> dict:
        """活畫缺哪張就用已存檔補；不准因近窗有了就整包跳過遠／超近。"""
        out = dict(primary or {})
        fb = dict(fallback or {})
        for key in ("far_path", "near_path", "micro_path", "us_path"):
            if self._market_teach_path_ok(out.get(key)):
                continue
            alt = str(fb.get(key) or "").strip()
            if self._market_teach_path_ok(alt):
                out[key] = alt
        for key in ("thesis", "as_of", "slot_id"):
            if not str(out.get(key) or "").strip() and str(fb.get(key) or "").strip():
                out[key] = fb.get(key)
        return out

    async def _send_market_teach_one(
        self,
        message,
        path: str,
        *,
        caption: str,
        label: str = "",
    ) -> bool:
        """單張教具送出；轉檔失敗改原檔再試一次。遠窗失敗不准默默跳過。"""
        if not self._market_teach_path_ok(path):
            return False
        last_err = None
        for attempt in range(2):
            try:
                send_path = path
                if attempt == 0:
                    try:
                        send_path = self._prepare_lookup_album_photo(path)
                    except Exception as e:
                        last_err = e
                        send_path = path
                if not send_path or not os.path.isfile(send_path):
                    send_path = path
                with open(send_path, "rb") as f:
                    await message.reply_photo(
                        photo=f,
                        caption=str(caption or "")[:900],
                        reply_markup=None,
                        read_timeout=60,
                        write_timeout=90,
                        connect_timeout=20,
                    )
                return True
            except Exception as e:
                last_err = e
                logger.exception(
                    "大盤教具單張送出失敗 label=%s attempt=%s", label, attempt
                )
        if last_err:
            logger.warning("大盤教具單張放棄 label=%s err=%s", label, last_err)
        return False

    async def _send_market_teach_trio_album(
        self,
        message,
        items: list,
        *,
        caption: str = "",
        ladder_line: str = "",
    ) -> tuple:
        """遠→近→超近逐張送（每張標第N張）。回傳 (成功數, 失敗標籤)。

        不用相簿：相簿失敗時舊邏輯會從近窗起跳，話筒看起來缺遠窗、順序錯。
        """
        if not items:
            return 0, []
        sent = 0
        failed = []
        intro = str(caption or "").strip()
        # 三張都標查詢當下（台北）；從 intro 抽一行，避免休市齊檔只有第1張有戳
        q_line = ""
        for ln in intro.splitlines():
            if ln.startswith("查詢 ") and "台北" in ln:
                q_line = ln.strip()
                break
        if not q_line:
            try:
                from zoneinfo import ZoneInfo

                q_line = (
                    f"查詢 {datetime.now(ZoneInfo('Asia/Taipei')).strftime('%m/%d %H:%M')}"
                    "（台北）"
                )
            except Exception:
                q_line = ""
        ladder_lines = [
            ln.strip()
            for ln in str(ladder_line or "").splitlines()
            if ln.strip()
        ][:3]
        for i, (_key, label, path) in enumerate(items):
            n = i + 1
            # 三張配文各寫重點：遠＝大結構一條；近／超近不重貼整段層級
            if i == 0:
                bits = [f"第1張・遠窗・大結構"]
                if intro:
                    bits.append(intro)
                elif q_line:
                    bits.append(q_line)
                    bits.extend(ladder_lines[:2])
            elif i == 1:
                bits = [f"第2張・近窗・日盤日K＋量"]
                if q_line:
                    bits.append(q_line)
                try:
                    from observe_manual import caption_disclaimer_bit

                    _cap_bit = caption_disclaimer_bit()
                except Exception:
                    _cap_bit = "試標・非買訊・對質未過閘"
                bits.append(f"同層級・{_cap_bit}")
            else:
                bits = [f"第3張・超近窗・上60下30"]
                if q_line:
                    bits.append(q_line)
                now_bit = ""
                for ln in ladder_lines:
                    if "落在「" in ln:
                        # 從「落在「X」・…」抽出 X
                        m = re.search(r"落在「([^」]+)」", ln)
                        if m:
                            now_bit = m.group(1)
                            break
                try:
                    from observe_manual import caption_disclaimer_bit

                    _cap_bit = caption_disclaimer_bit()
                except Exception:
                    _cap_bit = "試標・非買訊・對質未過閘"
                if now_bit:
                    bits.append(f"落在「{now_bit}」・細浪①～⑤・{_cap_bit}")
                else:
                    bits.append(f"細浪①～⑤・對齊縮圖閃折・{_cap_bit}")
            ok = await self._send_market_teach_one(
                message, path, caption="\n".join(bits)[:900], label=label
            )
            if ok:
                sent += 1
            else:
                failed.append(label)
                # 第1張遠窗失敗：立刻停，不准接著丟近／超近假裝順序對
                if i == 0:
                    break
        return sent, failed

    async def _retry_market_far_paint(self, *, pack: dict | None = None) -> str:
        """遠窗缺檔時單獨重渲一次（不准整包 trio 重畫）。

        有傳 pack 就沿用（同口 tip／as_of），不准再 prep 吃掉逾時預算。
        逾時＝整段渲染預算，不准再砍成 60s（開機／盤中負載下 prep+渲常 >60s）。
        """
        try:
            from biaoke_level_learn import (
                _paint_dir,
                _render_twii_far_dark,
                _sparse_slot_id,
                prepare_wave_live_pack,
            )
            from wayne_navigator import submit_mpl_paint

            live_pack = dict(pack) if isinstance(pack, dict) and pack else None

            def _one():
                from datetime import datetime
                from zoneinfo import ZoneInfo

                dt = datetime.now(ZoneInfo("Asia/Taipei"))
                if live_pack is not None:
                    p = dict(live_pack)
                else:
                    # 單張遠窗補渲走同一 prep：官方落後也要疊今日加權，不准畫到昨日收
                    p = dict(prepare_wave_live_pack(self.db_path, now=dt) or {})
                p.pop("_prep_now", None)
                slot = _sparse_slot_id(dt, force=True) or f"force-{dt.strftime('%Y%m%d')}"
                out = os.path.join(_paint_dir(self.db_path), f"{slot}-far.png")
                return _render_twii_far_dark(self.db_path, out, p) or ""

            fut = submit_mpl_paint(_one)
            got = await _await_lookup_paint(fut, float(_CHART_RENDER_TIMEOUT))
            return str(got or "")
        except asyncio.TimeoutError:
            logger.warning(
                "大盤遠窗單張重渲逾時 budget=%.0fs", float(_CHART_RENDER_TIMEOUT)
            )
            return ""
        except Exception:
            logger.exception("大盤遠窗單張重渲失敗")
            return ""
    async def _retry_market_micro_paint(self, *, pack: dict | None = None) -> str:
        """超近窗缺檔時單獨重渲一次（庫內 60 分優先，不准整包重畫）。"""
        try:
            from biaoke_level_learn import (
                _paint_dir,
                _render_twii_super_near_dark,
                _sparse_slot_id,
                prepare_wave_live_pack,
            )
            from wayne_navigator import submit_mpl_paint

            def _one():
                from datetime import datetime
                from zoneinfo import ZoneInfo

                dt = datetime.now(ZoneInfo("Asia/Taipei"))
                live = dict(pack or {}) if isinstance(pack, dict) and pack else {}
                if not live:
                    live = dict(prepare_wave_live_pack(self.db_path, now=dt) or {})
                live.pop("_prep_now", None)
                slot = _sparse_slot_id(dt, force=True) or f"force-{dt.strftime('%Y%m%d')}"
                out = os.path.join(_paint_dir(self.db_path), f"{slot}-micro.png")
                return _render_twii_super_near_dark(self.db_path, out, live) or ""

            fut = submit_mpl_paint(_one)
            got = await _await_lookup_paint(
                fut, float(min(90.0, _CHART_RENDER_TIMEOUT))
            )
            return str(got or "")
        except Exception:
            logger.exception("大盤超近單張重渲失敗")
            return ""

    async def _send_market_wave_charts(
        self,
        message,
        *,
        uid: str = "",
        pack_task=None,
        pack: dict | None = None,
        wait_title: str = "大盤圖進行中",
    ) -> None:
        """大盤專頁附圖：暗底遠／近／超近（第1→2→3）。

        加速：tip 同口且三窗 PNG 齊 → 磁碟／記憶快取直送（跳過 force 活畫）。
        否則 force 重渲；prep-once 共用 pack；遠→近→超近單 Agg，送第 N 張時 paint 第 N+1。
        遠窗必到；缺就單張重渲，仍缺則白話停。外圍不准 trio 順手畫。
        pack：波浪鍵流水線已過關的同口包；有傳就用，不准再另抓漂價。
        wait_title：波浪位階鍵傳「波浪位階進行中」；其他入口維持「大盤圖進行中」。
        """
        from wave_status_face import FOOTER as _WS_FOOTER

        from config import skip_chart_warmup

        if skip_chart_warmup():
            if pack_task is not None and not pack_task.done():
                pack_task.cancel()
            return
        title = str(wait_title or "").strip() or "大盤圖進行中"
        # 三窗連畫常超過 120s；過預估仍續跳秒，不准倒數框先消失、圖卻還在畫
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                title, s, now="第1張遠窗", rest="近／超近窗", fill_sec=25.0
            ),
            max_elapsed=360.0,
            overtime_keep=True,
        )
        fail_msg = "大盤教具圖這次畫不出來，請稍後再試。"
        uid = uid or self._uid_from_message(message)
        sent = 0
        try:
            from biaoke_level_learn import (
                compute_teach_tip_snapshot,
                ensure_teach_tip_preflight,
                latest_teach_kit,
                paint_open_day_hypothesis,
                prepare_wave_live_pack,
                remember_wave_kit_paths,
                run_teach_trio_preflight_pipeline,
                teach_kit_reusable_for_phone,
                teach_tip_snapshots_match,
                _wave_now_ladder,
            )
            from wayne_navigator import submit_mpl_paint

            stored: dict = {}
            try:
                stored = await asyncio.to_thread(latest_teach_kit, self.db_path) or {}
            except Exception:
                logger.exception("大盤讀教具路徑略過")
                stored = {}

            # prep-once：波浪鍵已傳 pack → 同口；否則跑流水線／舊 pack_task
            if isinstance(pack, dict) and pack:
                pack = dict(pack)
            else:
                pack = {}
                try:
                    if pack_task is not None:
                        pack = await pack_task or {}
                        pack_task = None
                    else:
                        pipe = await asyncio.to_thread(
                            run_teach_trio_preflight_pipeline, self.db_path
                        )
                        if not (pipe or {}).get("ok"):
                            bits = "、".join(
                                str(b)
                                for b in ((pipe or {}).get("fail_bits") or [])[:3]
                                if b
                            )
                            await message.reply_text(
                                "大盤教具出圖前檢查未過（"
                                + (bits or "加權／費半／電子盤")
                                + "），這次先不送圖，請稍後再按一次。"
                            )
                            return
                        pack = (pipe or {}).get("pack") or {}
                except Exception:
                    logger.exception("波浪 prep pack 略過")
                    pack = {}
                    if pack_task is not None and not pack_task.done():
                        pack_task.cancel()
                        pack_task = None
            if not isinstance(pack, dict):
                pack = {}

            paint_lock = getattr(self, "_market_teach_paint_lock", None)
            if paint_lock is None:
                paint_lock = asyncio.Lock()
                self._market_teach_paint_lock = paint_lock

            async def _paint_panel(panel: str) -> dict:
                # 只鎖渲圖；送圖不准持這把鎖（雙人可交錯送、單 worker 仍串畫）
                async with paint_lock:
                    fut = submit_mpl_paint(
                        lambda p=panel: paint_open_day_hypothesis(
                            self.db_path,
                            force=True,
                            panels=p,
                            pack=pack or None,
                        )
                    )
                    return await _await_lookup_paint(
                        fut, float(_CHART_RENDER_TIMEOUT)
                    )

            kit: dict = {}
            far_painted: dict = {}
            near_painted: dict = {}
            micro_painted: dict = {}
            thesis = str(pack.get("thesis") or stored.get("thesis") or "").strip()
            as_of = str(pack.get("chart_as_of") or stored.get("as_of") or "").strip()
            want_as = str(pack.get("chart_as_of") or "").replace("-", "")[:8]
            want_tip: dict = {}
            try:
                want_tip = compute_teach_tip_snapshot(self.db_path, pack) or {}
            except Exception:
                logger.exception("大盤現況 tip 略過")
                want_tip = {}
            # 出圖前硬閘：加權／費半／電子盤 tip 對不上官方＝先不畫，不准靠眼睛抓錯圖
            try:
                pre = ensure_teach_tip_preflight(self.db_path, pack) or {}
                if want_tip and pre.get("tip"):
                    want_tip = dict(pre["tip"])
                if pre.get("sox_degraded"):
                    logger.warning(
                        "大盤教具費半官方收暫缺，降級出圖 fails=%s",
                        pre.get("fails"),
                    )
                if not pre.get("ok"):
                    fails = pre.get("fails") or []
                    bits: list = []
                    for f in fails[:3]:
                        if not f:
                            continue
                        code = str((f or {}).get("code") or "")
                        detail = str((f or {}).get("detail") or "")
                        # 不准把 Python 語法／traceback 甩上話筒
                        if (
                            "f-string" in detail
                            or "SyntaxError" in detail
                            or ".py, line" in detail
                            or "Traceback" in detail
                        ):
                            bits.append("行情模組異常")
                            logger.error(
                                "stamp preflight 模組異常 code=%s detail=%s",
                                code,
                                detail[:200],
                            )
                        elif detail:
                            bits.append(detail[:48])
                        elif code:
                            bits.append(code)
                    bit = "、".join(bits)
                    await message.reply_text(
                        "大盤教具白底戳對不上官方收（"
                        + (bit or "加權／費半／電子盤")
                        + "），這次先不送圖，請稍後再按一次。"
                    )
                    return
            except Exception:
                logger.exception("大盤 stamp preflight 略過")

            def _stored_asof_ok() -> bool:
                """存檔 as_of 不得落後 pack 顯示日；落後＝舊圖，不准回退。"""
                got = str(stored.get("as_of") or "").replace("-", "")[:8]
                if want_as and len(want_as) == 8 and got and len(got) == 8:
                    return got >= want_as
                if want_as and len(want_as) == 8 and not got:
                    return False
                return True

            def _stored_reuse_ok() -> bool:
                """as_of 夠新還不夠：費半／電子盤／加權 tip 一口要對得上，不准混舊戳。"""
                if not _stored_asof_ok():
                    return False
                got_tip = stored.get("teach_tip") if isinstance(stored, dict) else None
                if not isinstance(got_tip, dict) or not got_tip:
                    return False
                if not want_tip:
                    return False
                return bool(teach_tip_snapshots_match(want_tip, got_tip))

            # 層級一句用同一 pack，不准再 _build_live_pack
            ladder_line = ""
            ladder_now = ""
            try:
                ladder = _wave_now_ladder(pack or {"thesis": thesis})
                ladder_now = str(ladder.get("now") or "").strip()
                bits_l = []
                if ladder.get("one_line"):
                    bits_l.append(str(ladder["one_line"]).strip())
                if ladder.get("now_line"):
                    bits_l.append(str(ladder["now_line"]).strip())
                ladder_line = "\n".join(bits_l).strip()
                if not ladder_line and thesis:
                    ladder_line = thesis[:180]
            except Exception:
                logger.exception("大盤層級一句略過")
                ladder_line = ""
                ladder_now = ""

            try:
                from zoneinfo import ZoneInfo

                q_wall = datetime.now(ZoneInfo("Asia/Taipei")).strftime("%m/%d %H:%M")
            except Exception:
                q_wall = ""
            # 遠窗配文：查詢戳＋現在走到／落在（最多兩行）；近／超近各自短配文
            intro_bits: list = []
            if q_wall:
                intro_bits.append(f"查詢 {q_wall}（台北）")
            # 位階／題旨已在文字頁；圖說只留查詢戳＋一行警語，不重複灌字
            intro_bits.append(_WS_FOOTER)
            trio_cap = "\n".join(intro_bits)[:900]
            trio_caps = self._market_teach_trio_caps()
            label_by_key = {k: lab for k, lab in trio_caps}

            # 加速：tip 同口＋三窗 PNG 齊 → 磁碟／記憶快取直送，跳過 force 活畫
            # 題旨改口（橫台第五波等）即使 tip 同口也要重畫，不准送舊臉
            reuse = teach_kit_reusable_for_phone(
                stored,
                want_tip,
                db_path=self.db_path,
                want_thesis=str(thesis or ""),
            )
            if reuse.get("ok"):
                if wait_h and wait_h[0] is not None:
                    await self._safe_edit_text(
                        wait_h[0],
                        self._wait_bubble(
                            title,
                            0,
                            now="快取三窗直送",
                            rest="",
                            fill_sec=8.0,
                        ),
                        parse_mode="HTML",
                    )
                cache_items = [
                    (
                        "far_path",
                        label_by_key.get("far_path", "遠窗"),
                        str(reuse.get("far_path") or ""),
                    ),
                    (
                        "near_path",
                        label_by_key.get("near_path", "近窗"),
                        str(reuse.get("near_path") or ""),
                    ),
                    (
                        "micro_path",
                        label_by_key.get("micro_path", "超近窗"),
                        str(reuse.get("micro_path") or ""),
                    ),
                ]
                sent_n, failed_labs = await self._send_market_teach_trio_album(
                    message,
                    cache_items,
                    caption=trio_cap,
                    ladder_line=ladder_line,
                )
                sent = int(sent_n or 0)
                if sent <= 0:
                    await message.reply_text(fail_msg)
                elif failed_labs:
                    try:
                        await message.reply_text(
                            "大盤教具應一次三張（遠／近／超近），這次缺："
                            f"{'、'.join(failed_labs)}。"
                            "請稍後再按一次波浪位階。"
                        )
                    except Exception:
                        pass
                else:
                    remember_wave_kit_paths(
                        self.db_path,
                        {
                            "far_path": reuse.get("far_path"),
                            "near_path": reuse.get("near_path"),
                            "micro_path": reuse.get("micro_path"),
                            "thesis": reuse.get("thesis") or thesis,
                            "as_of": reuse.get("as_of") or as_of,
                            "teach_tip": want_tip,
                        },
                        tip=want_tip,
                    )
                return

            # paint_lock 只包在 _paint_panel／近超近 await；reply_photo 在鎖外
            if True:
                # 1) 先畫遠窗（硬閘）
                far_timed_out = False
                try:
                    far_painted = await _paint_panel("far")
                except asyncio.TimeoutError:
                    logger.warning(
                        "大盤遠窗活畫逾時 budget=%.0fs", float(_CHART_RENDER_TIMEOUT)
                    )
                    far_painted = {}
                    far_timed_out = True
                except Exception:
                    logger.exception("大盤遠窗活畫略過")
                    far_painted = {}
                far_path = str((far_painted or {}).get("far_path") or "")
                if str((far_painted or {}).get("error") or "") == "stamp_preflight":
                    await message.reply_text(
                        "大盤教具出圖前檢查未過（白底戳日／價），先不送。"
                        "請稍後再按一次波浪位階。"
                    )
                    return
                if far_painted:
                    thesis = str(far_painted.get("thesis") or thesis)[:180]
                    as_of = str(far_painted.get("as_of") or as_of)
                if not self._market_teach_path_ok(far_path) and _stored_reuse_ok():
                    far_path = str(stored.get("far_path") or "")
                if not self._market_teach_path_ok(far_path):
                    # 活畫已逾時：單 worker 上那刀還在跑；再 submit 補渲會排到後面
                    # 再燒一整段預算，話筒更晚才空窗失敗。跳過補渲，直接請再按。
                    if far_timed_out:
                        logger.warning(
                            "大盤遠窗活畫逾時，跳過補渲以免疊單 worker"
                        )
                    else:
                        if wait_h and wait_h[0] is not None:
                            await self._safe_edit_text(
                                wait_h[0],
                                self._wait_bubble(
                                    "大盤圖進行中",
                                    0,
                                    now="補畫遠窗",
                                    rest="近／超近窗",
                                    fill_sec=20.0,
                                ),
                                parse_mode="HTML",
                            )
                        # 沿用同口 pack，逾時預算給滿，不准再 prep 吃掉時間
                        async with paint_lock:
                            far2 = await self._retry_market_far_paint(pack=pack)
                        if self._market_teach_path_ok(far2):
                            far_path = far2
                if not self._market_teach_path_ok(far_path):
                    if far_timed_out:
                        await message.reply_text(
                            "大盤教具第1張遠窗畫太久逾時（上費半／中加權／下量），"
                            "先不送近窗以免順序錯。請稍後再按一次波浪位階。"
                        )
                    else:
                        await message.reply_text(
                            "大盤教具第1張遠窗這次沒好（上費半／中加權／下量），"
                            "先不送近窗以免順序錯。請稍後再按一次波浪位階。"
                        )
                    return
                # 2) 開近窗 paint，同時送遠窗（送圖在 paint_lock 外）
                async with paint_lock:
                    near_fut = submit_mpl_paint(
                        lambda: paint_open_day_hypothesis(
                            self.db_path,
                            force=True,
                            panels="near",
                            pack=pack or None,
                        )
                    )
                if wait_h and wait_h[0] is not None:
                    await self._safe_edit_text(
                        wait_h[0],
                        self._wait_bubble(
                            "大盤圖進行中",
                            0,
                            now="送出遠窗・畫近窗",
                            rest="超近窗",
                            fill_sec=18.0,
                        ),
                        parse_mode="HTML",
                    )
                ok_far = await self._send_market_teach_one(
                    message,
                    far_path,
                    caption="\n".join(
                        [f"第1張・遠窗・大結構", trio_cap]
                    )[:900],
                    label=label_by_key.get("far_path", "遠窗"),
                )
                if ok_far:
                    sent += 1
                else:
                    await message.reply_text(
                        "大盤教具第1張遠窗送不出，先不送近／超近。請稍後再按一次。"
                    )
                    return

                async with paint_lock:
                    try:
                        near_painted = await _await_lookup_paint(
                            near_fut, float(_CHART_RENDER_TIMEOUT)
                        )
                    except asyncio.TimeoutError:
                        logger.warning("大盤近窗活畫逾時")
                        near_painted = {}
                    except Exception:
                        logger.exception("大盤近窗活畫略過")
                        near_painted = {}
                    # 3) 開超近 paint（仍在鎖內提交），送近窗在鎖外
                    micro_fut = submit_mpl_paint(
                        lambda: paint_open_day_hypothesis(
                            self.db_path,
                            force=True,
                            panels="micro",
                            pack=pack or None,
                        )
                    )
                near_path = str((near_painted or {}).get("near_path") or "")
                near_err = str((near_painted or {}).get("error") or "")
                # stamp 不過＝官方柱戳日／價沒對上；不准默默改送舊圖充當現況
                if near_err.startswith("stamp_preflight"):
                    near_path = ""
                elif not self._market_teach_path_ok(near_path) and _stored_reuse_ok():
                    near_path = str(stored.get("near_path") or "")

                missing = []
                if self._market_teach_path_ok(near_path):
                    if wait_h and wait_h[0] is not None:
                        await self._safe_edit_text(
                            wait_h[0],
                            self._wait_bubble(
                                "大盤圖進行中",
                                0,
                                now="送出近窗・畫超近",
                                rest="",
                                fill_sec=15.0,
                            ),
                            parse_mode="HTML",
                        )
                    near_bits = ["第2張・近窗日K"]
                    if q_wall:
                        near_bits.append(f"查詢 {q_wall}（台北）")
                    near_bits.append(_WS_FOOTER)
                    ok_near = await self._send_market_teach_one(
                        message,
                        near_path,
                        caption="\n".join(near_bits)[:900],
                        label=label_by_key.get("near_path", "近窗"),
                    )
                    if ok_near:
                        sent += 1
                    else:
                        missing.append(label_by_key.get("near_path", "近窗"))
                elif near_err.startswith("stamp_preflight"):
                    missing.append("近窗（官方柱戳日／價沒對上）")
                else:
                    missing.append(label_by_key.get("near_path", "近窗"))

                async with paint_lock:
                    try:
                        micro_painted = await _await_lookup_paint(
                            micro_fut, float(_CHART_RENDER_TIMEOUT)
                        )
                    except asyncio.TimeoutError:
                        logger.warning("大盤超近活畫逾時")
                        micro_painted = {}
                    except Exception:
                        logger.exception("大盤超近活畫略過")
                        micro_painted = {}
                micro_path = str((micro_painted or {}).get("micro_path") or "")
                micro_err = str((micro_painted or {}).get("error") or "")
                if micro_err.startswith("stamp_preflight"):
                    micro_path = ""
                elif not self._market_teach_path_ok(micro_path) and _stored_reuse_ok():
                    micro_path = str(stored.get("micro_path") or "")
                if not self._market_teach_path_ok(micro_path):
                    # stamp 不過不准重試舊 tip；其他失敗才單張重渲一次
                    if not micro_err.startswith("stamp_preflight"):
                        if wait_h and wait_h[0] is not None:
                            await self._safe_edit_text(
                                wait_h[0],
                                self._wait_bubble(
                                    "大盤圖進行中",
                                    0,
                                    now="超近窗重畫",
                                    rest="",
                                    fill_sec=20.0,
                                ),
                                parse_mode="HTML",
                            )
                        async with paint_lock:
                            retry_micro = await self._retry_market_micro_paint(
                                pack=pack
                            )
                        if self._market_teach_path_ok(retry_micro):
                            micro_path = retry_micro

                if self._market_teach_path_ok(micro_path):
                    micro_bits = ["第3張・超近窗 60分／30分"]
                    if q_wall:
                        micro_bits.append(f"查詢 {q_wall}（台北）")
                    micro_bits.append(_WS_FOOTER)
                    ok_micro = await self._send_market_teach_one(
                        message,
                        micro_path,
                        caption="\n".join(micro_bits)[:900],
                        label=label_by_key.get("micro_path", "超近窗"),
                    )
                    if ok_micro:
                        sent += 1
                    else:
                        missing.append(label_by_key.get("micro_path", "超近窗"))
                elif micro_err.startswith("stamp_preflight"):
                    missing.append("超近窗（官方柱戳日／價沒對上）")
                else:
                    missing.append(label_by_key.get("micro_path", "超近窗"))

                oral_path = ""
                for painted in (far_painted, near_painted, micro_painted):
                    if isinstance(painted, dict) and painted.get("oral_path"):
                        oral_path = str(painted.get("oral_path") or "")
                        break
                if not oral_path:
                    oral_path = str(
                        (stored or {}).get("oral_path")
                        or ((pack or {}).get("key_levels") or {}).get("_oral_path")
                        or ""
                    )
                kit = {
                    "far_path": far_path,
                    "near_path": near_path,
                    "micro_path": micro_path,
                    "oral_path": oral_path,
                    "thesis": thesis,
                    "as_of": as_of,
                    "teach_tip": want_tip,
                }
                if sent >= 3 and self._market_teach_path_ok(far_path):
                    try:
                        remember_wave_kit_paths(
                            self.db_path, kit, tip=want_tip
                        )
                    except Exception:
                        logger.debug("波浪三窗記憶快取略過", exc_info=True)

            if sent <= 0:
                await message.reply_text(fail_msg)
            elif missing:
                try:
                    await message.reply_text(
                        f"大盤教具應一次三張（遠／近／超近），這次缺：{'、'.join(missing)}。"
                        "請稍後再按一次波浪位階。"
                    )
                except Exception:
                    pass
            # oral-path 示意圖已停用（2026-11-11 定版拿掉）
            _ = kit  # 路徑已送；保留合併語意給後續擴充
        except Exception:
            logger.exception("大盤教具圖失敗")
            await message.reply_text(fail_msg)
        finally:
            if pack_task is not None and not pack_task.done():
                pack_task.cancel()
            await self._stop_plain_wait(*wait_h)

    async def _send_market_kline(self, message, *, live=None, uid: str = "") -> None:
        """相容舊名：大盤加權圖改走暗底遠／近／超近，不再畫淺底日K。"""
        await self._send_market_wave_charts(message, uid=uid or self._uid_from_message(message))

    async def _send_market_vol_zone(self, message, *, uid: str = "") -> None:
        """相容舊名：大量區已併進暗底教具；這裡不再另送淺底圖（避免重複）。"""
        return

    def _enter_biaoke_chat(self, message, uid: str = "") -> None:
        uid = str(uid or self._uid_from_message(message) or "")
        if not uid:
            return
        actor = self._actor_key(message, uid=uid)
        try:
            from biaoke_brain import PENDING as BIAOKE_PENDING
        except Exception:
            BIAOKE_PENDING = "biaoke:chat"
        self._pending[actor] = BIAOKE_PENDING

    async def _send_biaoke_page(self, message, *, ask: str = "", uid: str = "") -> None:
        """飆大＝這顆對話腦的即時窗口。問句在這邊彙整。資料庫沒寫過的檔也套官方 K。不進海選。

        空白進場也先出 LOADING；失敗一定有錯誤句；generation 過期不准晚送。
        """
        from biaoke_brain import answer_biaoke
        from biaoke_desk import format_biaoke_html

        uid = str(uid or self._uid_from_message(message) or "")
        actor = self._actor_key(message, uid=uid)
        op_kind = "biaoke"
        q = (ask or "").strip()
        # begin 清舊等待後立刻 LOADING；layout／hist 等 DB 工作放後面。
        gen = await self._begin_actor_op(actor, op_kind)
        wait_h = (None, None, None)
        delivered = False
        cancelled = False
        mark_read = False
        chart_task = None
        if not hasattr(self, "_biaoke_hist") or self._biaoke_hist is None:
            self._biaoke_hist = {}

        async def _stop_wait() -> None:
            nonlocal wait_h
            wh = wait_h
            wait_h = (None, None, None)
            await self._stop_plain_wait(
                *wh, actor=actor, kind=op_kind, gen=gen
            )

        try:
            wait_h = await self._start_plain_wait(
                message,
                text_fn=lambda s: self._biaoke_progress_text(
                    s, current="chart" if q else "reply"
                ),
                actor=actor,
                kind=op_kind,
                gen=gen,
            )
            self._enter_biaoke_chat(message, uid)
            # 進飆大會掛離開鍵：不准標主選單 layout_ok（否則大盤／資金跳過重掛）
            if uid:
                try:
                    self._invalidate_menu_layout(uid)
                except Exception:
                    pass
            hist = list(self._biaoke_hist.get(actor) or [])
            if not self._actor_op_alive(actor, op_kind, gen):
                cancelled = True
                return
            if q:
                picker = []
                try:
                    from biaoke_brain import format_stock_picker_html, stock_picker_hits

                    picker = await asyncio.to_thread(stock_picker_hits, self.db_path, q)
                except Exception:
                    logger.exception("飆大撞名選擇器略過")
                    picker = []
                if picker:
                    if not self._actor_op_alive(actor, op_kind, gen):
                        cancelled = True
                        return
                    await _stop_wait()
                    html = format_stock_picker_html(picker)
                    await message.reply_html(
                        html,
                        disable_web_page_preview=True,
                        reply_markup=self._biaoke_hits_keyboard(picker),
                    )
                    delivered = True
                    await self._show_biaoke_leave_key(message, uid)
                    return
                # 問類股／怎麼做：多檔建議圖；單檔名才走一張結構圖
                try:
                    from biaoke_advisor import is_field_advice_ask

                    field_advice = bool(is_field_advice_ask(q))
                except Exception:
                    field_advice = False
                html = await asyncio.to_thread(answer_biaoke, self.db_path, q, hist, uid)
                if not self._actor_op_alive(actor, op_kind, gen):
                    cancelled = True
                    return
                # 問類股時文字也補「建議怎麼做＋憑據」
                if field_advice:
                    try:
                        from biaoke_advisor import format_action_advice_html

                        adv = await asyncio.to_thread(
                            format_action_advice_html, self.db_path, q
                        )
                        if adv and "該怎麼做" not in (html or "") and "建議怎麼做" not in (
                            html or ""
                        ):
                            html = (html or "") + ("\n\n" if html else "") + adv
                    except Exception:
                        logger.exception("飆大類股建議文字略過")
                bucket = list(self._biaoke_hist.get(actor) or [])
                plain = re.sub(r"<[^>]+>", "", html)
                bucket.append({"ask": q, "answer": plain[:900]})
                del bucket[:-16]
                self._biaoke_hist[actor] = bucket  # 觸發落盤（list.append 不會）
                mark_read = True
            else:
                html = ""
                field_advice = False
                try:
                    # 空白鍵主述與波浪同層：先補公開文，不准讀多天前 corpus 當現況
                    from biaoke_level_learn import _ensure_teach_biaoke_posts_fresh

                    await asyncio.to_thread(
                        _ensure_teach_biaoke_posts_fresh, self.db_path
                    )
                except Exception:
                    logger.exception("飆大空白鍵補公開文略過")
                try:
                    from biaoke_digest import format_latest_focus, take_unread_digest

                    html = await asyncio.to_thread(take_unread_digest, uid, self.db_path)
                    if not html:
                        html = await asyncio.to_thread(format_latest_focus, self.db_path)
                except Exception:
                    logger.exception("飆大進場摘要略過")
                    html = ""
                if not self._actor_op_alive(actor, op_kind, gen):
                    cancelled = True
                    return
                if html:
                    mark_read = True
                else:
                    try:
                        html = format_biaoke_html(q)
                    except Exception:
                        logger.exception("飆大進場底稿失敗")
                        html = ""
            # 對話不要再切成 18 字講義行；Telegram 自己會折。
            parts = chunk_telegram_html(html, reflow=False)
            if parts and mark_read:
                try:
                    from biaoke_digest import mark_biaoke_read

                    mark_biaoke_read(uid, self.db_path)
                except Exception:
                    pass
            kb = self._biaoke_hub_markup(q)
            if not self._actor_op_alive(actor, op_kind, gen):
                cancelled = True
                return
            if not parts:
                await message.reply_text(
                    "飆大讀取失敗。", reply_markup=self._biaoke_reply_menu(uid)
                )
                delivered = True
                return
            from biaoke_chain import split_lead_detail

            lead_html, detail_html = split_lead_detail(
                "\n\n".join(parts) if len(parts) == 1 else html
            )
            if lead_html and detail_html:
                parts = [lead_html, *chunk_telegram_html(detail_html, reflow=False)]
            n = len(parts)
            for i, part in enumerate(parts):
                if not self._actor_op_alive(actor, op_kind, gen):
                    cancelled = True
                    return
                markup = kb if i == n - 1 else None
                await message.reply_html(
                    part,
                    disable_web_page_preview=True,
                    reply_markup=markup,
                )
            delivered = True
            # 文字已出：先收文字階段 LOADING，再進出圖進度（帶 已完成/總檔數）。
            await _stop_wait()
            if not self._actor_op_alive(actor, op_kind, gen):
                cancelled = True
                return
            # 空白鍵：口語＋關卡＋消化白話；附遠／近／外圍教具圖（不是個股藍字名單）。
            # 類股問句：多檔改名單＋按檔鈕；單檔問句仍一張結構圖。
            try:
                if not q:
                    await self._send_biaoke_teach_charts(
                        message, uid, actor=actor, kind=op_kind, gen=gen
                    )
                elif field_advice:
                    await self._send_biaoke_advice_charts(
                        message,
                        uid,
                        ask=q,
                        actor=actor,
                        kind=op_kind,
                        gen=gen,
                        spoken_html=html or "",
                    )
                else:
                    await self._send_biaoke_structure_chart(
                        message, q, uid, actor=actor, kind=op_kind, gen=gen
                    )
            except asyncio.CancelledError:
                cancelled = True
                return
            except Exception:
                logger.exception("飆大出圖階段失敗")
            if self._actor_op_alive(actor, op_kind, gen):
                # 內容／大盤用 Inline；離開鈕用 ReplyKeyboard 另發（Telegram edit 換不了兩排）。
                await self._show_biaoke_leave_key(message, uid)
        except asyncio.CancelledError:
            cancelled = True
            logger.info("飆大頁取消 ask=%s", (ask or "")[:40])
        except Exception:
            logger.exception("飆大頁失敗 ask=%s", (ask or "")[:40])
            if self._actor_op_alive(actor, op_kind, gen) and not delivered:
                try:
                    await message.reply_text(
                        PHONE_BUSY, reply_markup=self._biaoke_reply_menu(uid)
                    )
                    delivered = True
                except Exception:
                    logger.exception("飆大失敗提示送出失敗")
            elif not self._actor_op_alive(actor, op_kind, gen):
                cancelled = True
        finally:
            await _stop_wait()
            # 讀秒收掉後一定要有下文：成功已 delivered；取消／失敗都要一句，
            # 不准「讀秒消失、圖與字都沒有」。
            if delivered:
                pass
            elif cancelled or not self._actor_op_alive(actor, op_kind, gen):
                try:
                    await message.reply_text(
                        "這則已中斷，請再打一次。",
                        reply_markup=self._biaoke_reply_menu(uid),
                    )
                except Exception:
                    logger.exception("飆大中斷提示送出失敗")
            else:
                try:
                    await message.reply_text(
                        PHONE_BUSY, reply_markup=self._biaoke_reply_menu(uid)
                    )
                except Exception:
                    logger.exception("飆大補送失敗提示仍失敗")

    @staticmethod
    def _biaoke_advice_asof() -> str:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo("Asia/Taipei")).strftime("%Y-%m-%d")

    def _store_biaoke_advice_sess(
        self, actor: str, targets: list, *, ask: str = "", uid: str = ""
    ) -> dict:
        """按人存多檔結構圖會話；換名單就整份換掉，不准混另一人。"""
        if not isinstance(getattr(self, "_biaoke_advice_sess", None), dict):
            self._biaoke_advice_sess = {}
        key = str(actor or "")
        asof = self._biaoke_advice_asof()
        by_sid = {}
        order = []
        for t in targets or []:
            sid = str((t or {}).get("sid") or "").strip()
            if not sid or sid in by_sid:
                continue
            by_sid[sid] = dict(t)
            order.append(sid)
        sess = {
            "asof": asof,
            "ask": str(ask or ""),
            "uid": str(uid or ""),
            "targets": by_sid,
            "order": order,
            "warm": {},
        }
        if key:
            self._biaoke_advice_sess[key] = sess
        return sess

    def _biaoke_advice_caption(self, target: dict) -> str:
        sid = str((target or {}).get("sid") or "")
        name = str((target or {}).get("name") or sid)
        do = str((target or {}).get("do") or "")
        how = str((target or {}).get("how") or "")
        evidence = str((target or {}).get("evidence") or "")
        basis = str((target or {}).get("basis") or "")
        return (
            f"{name} {sid}\n"
            f"該怎麼做：{do}。{how}\n"
            f"憑據：{basis}；官方{evidence}"
        )[:900]

    async def _render_biaoke_advice_chart(
        self, uid: str, target: dict
    ) -> tuple:
        """渲一檔建議結構圖到每人獨立 scratch；回 (path, fail_reason)。"""
        sid = str((target or {}).get("sid") or "").strip()
        if not sid:
            return "", "無代號"
        name = str((target or {}).get("name") or sid)
        tip = f"{name} {sid}"
        os.makedirs(self.charts_dir, exist_ok=True)
        path = self._scratch_chart_path(self.charts_dir, sid, "biaoke-adv", uid)
        try:
            from biaoke_chart import build_biaoke_structure_chart
            from wayne_navigator import submit_mpl_paint

            built = await asyncio.wait_for(
                asyncio.wrap_future(
                    submit_mpl_paint(
                        lambda: build_biaoke_structure_chart(
                            self.db_path,
                            sid,
                            path,
                            name=name,
                            ask=tip,
                            uid=uid,
                        )
                    )
                ),
                timeout=_CHART_RENDER_TIMEOUT,
            )
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            logger.warning("飆大建議結構圖逾時 sid=%s", sid)
            return "", "產圖逾時"
        except Exception:
            logger.exception("飆大建議結構圖失敗 sid=%s", sid)
            return "", "產圖失敗"
        png = str((built or {}).get("path") or "")
        if not png or not self._png_looks_ok(
            png, min_bytes=24_000, min_w=800, min_h=500
        ):
            return "", "圖檔不合格或官方柱不足"
        return png, ""

    def _biaoke_advice_warm_get(self, actor: str, sid: str):
        sess = (getattr(self, "_biaoke_advice_sess", None) or {}).get(str(actor or ""))
        if not isinstance(sess, dict):
            return None
        if str(sess.get("asof") or "") != self._biaoke_advice_asof():
            return None
        warm = sess.get("warm") or {}
        hit = warm.get(str(sid or ""))
        return hit if isinstance(hit, dict) else None

    def _biaoke_advice_warm_put(self, actor: str, sid: str, entry: dict) -> None:
        sess = (getattr(self, "_biaoke_advice_sess", None) or {}).get(str(actor or ""))
        if not isinstance(sess, dict):
            return
        warm = sess.setdefault("warm", {})
        warm[str(sid)] = dict(entry or {})

    async def _prewarm_biaoke_advice_charts(
        self, actor: str, uid: str, targets: list
    ) -> None:
        """背景預渲名單內結構圖；只寫快取，不准上傳。"""
        for t in targets or []:
            sid = str((t or {}).get("sid") or "").strip()
            if not sid:
                continue
            if self._biaoke_advice_warm_get(actor, sid):
                continue
            try:
                png, reason = await self._render_biaoke_advice_chart(uid, t)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("飆大建議圖預渲失敗 sid=%s", sid)
                self._biaoke_advice_warm_put(
                    actor, sid, {"ok": False, "reason": "產圖失敗"}
                )
                continue
            if png:
                self._biaoke_advice_warm_put(
                    actor,
                    sid,
                    {
                        "ok": True,
                        "path": png,
                        "caption": self._biaoke_advice_caption(t),
                    },
                )
            else:
                self._biaoke_advice_warm_put(
                    actor, sid, {"ok": False, "reason": reason or "產圖失敗"}
                )

    async def _deliver_biaoke_advice_chart(
        self,
        message,
        uid: str,
        target: dict,
        *,
        actor: str = "",
    ) -> None:
        """按一檔才送該檔結構圖；有預渲就直接送，否則 LOADING 再渲。"""
        actor = str(actor or self._actor_key(message, uid=uid) or "")
        sid = str((target or {}).get("sid") or "").strip()
        if not sid:
            return
        name = str((target or {}).get("name") or sid)
        warm = self._biaoke_advice_warm_get(actor, sid)
        png = ""
        cap = self._biaoke_advice_caption(target)
        wait_h = (None, None, None)
        if warm and warm.get("ok") and warm.get("path"):
            png = str(warm.get("path") or "")
            if warm.get("caption"):
                cap = str(warm.get("caption"))
        need_render = not (
            png and self._png_looks_ok(png, min_bytes=24_000, min_w=800, min_h=500)
        )
        if need_render:
            # 不 begin_actor_op：不准為按一檔取消其他人／其他檔的預渲。
            wait_h = await self._start_plain_wait(
                message,
                text_fn=lambda s: self._biaoke_progress_text(
                    s, current="chart", done=0, total=1
                ),
            )
            try:
                try:
                    chat = getattr(message, "chat", None)
                    if chat is not None and hasattr(chat, "send_action"):
                        await chat.send_action("upload_photo")
                except Exception:
                    pass
                png, reason = await self._render_biaoke_advice_chart(uid, target)
                if png:
                    self._biaoke_advice_warm_put(
                        actor,
                        sid,
                        {"ok": True, "path": png, "caption": cap},
                    )
                else:
                    try:
                        await message.reply_text(
                            f"{name} {sid} 結構圖略過：{reason or '產圖失敗'}",
                            reply_markup=self._biaoke_reply_menu(uid),
                        )
                    except Exception:
                        logger.exception("飆大略過提示送出失敗 sid=%s", sid)
                    return
            finally:
                await self._stop_plain_wait(*wait_h)
        try:
            with open(png, "rb") as f:
                await message.reply_photo(
                    photo=f,
                    caption=cap[:900],
                    reply_markup=self._biaoke_reply_menu(uid),
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("飆大建議結構圖送出失敗 sid=%s", sid)
            try:
                await message.reply_text(
                    f"{name} {sid} 結構圖略過：送出失敗",
                    reply_markup=self._biaoke_reply_menu(uid),
                )
            except Exception:
                logger.exception("飆大略過提示送出失敗 sid=%s", sid)

    def _fresh_biaoke_far_kit(self) -> dict:
        """已存遠窗夠新就直接送：同加權日、20 分內、畫在他最新一則之後，
        且費半／電子盤 tip 對得上牆鐘（不准隔晨沿用 16:00 費半舊收／假盤中）。"""
        try:
            from zoneinfo import ZoneInfo

            from biaoke_level_learn import (
                _twii_chart_as_of,
                latest_teach_kit,
                teach_stored_kit_fresh_for_phone,
            )

            kit = latest_teach_kit(self.db_path) or {}
            far = str(kit.get("far_path") or "")
            created = str(kit.get("created_at") or "")[:19]
            if not far or not os.path.isfile(far) or len(created) < 16:
                return {}
            if not self._png_looks_ok(far, min_bytes=8_000, min_w=480, min_h=280):
                return {}
            tz = ZoneInfo("Asia/Taipei")
            made = datetime.fromisoformat(created).replace(tzinfo=tz)
            now = datetime.now(tz)
            if not (0 <= (now - made).total_seconds() <= _BIAOKE_FAR_FRESH_S):
                return {}
            want_as = str(_twii_chart_as_of(self.db_path) or "").replace("-", "")[:8]
            got_as = str(kit.get("as_of") or "").replace("-", "")[:8]
            if len(want_as) == 8 and (len(got_as) != 8 or got_as < want_as):
                return {}
            # 只核加權 as_of 會漏：費半停周五、電子盤仍寫盤中 16:00
            tip_gate = teach_stored_kit_fresh_for_phone(
                kit,
                self.db_path,
                pack={"query_at": now.isoformat()},
            )
            if not tip_gate.get("ok"):
                logger.info(
                    "飆大遠窗新鮮檔略過 tip reason=%s",
                    tip_gate.get("reason"),
                )
                return {}
            import sqlite3

            con = sqlite3.connect(self.db_path, timeout=5)
            try:
                row = con.execute(
                    "SELECT MAX(REPLACE(date,'-','') || ' ' || COALESCE(time,'')) "
                    "FROM biaoke_posts WHERE COALESCE(kind,'') != 'bystander'"
                ).fetchone()
            finally:
                con.close()
            last_post = str((row or [""])[0] or "")
            if len(last_post) >= 14 and made.strftime("%Y%m%d %H:%M") < last_post[:14]:
                return {}
            return kit
        except Exception:
            logger.debug("飆大遠窗新鮮檔判斷略過", exc_info=True)
            return {}

    async def _biaoke_far_paint_shared(self) -> dict:
        """兩人同按飆大只跑一次遠窗活畫；逾時不取消，下一按接同一份。"""
        fut = getattr(self, "_biaoke_far_inflight", None)
        if fut is None or fut.done():
            from biaoke_level_learn import paint_open_day_hypothesis

            fut = asyncio.ensure_future(
                asyncio.to_thread(
                    paint_open_day_hypothesis, self.db_path, force=True, panels="far"
                )
            )
            self._biaoke_far_inflight = fut
        return await fut

    async def _send_biaoke_teach_charts(
        self,
        message,
        uid: str,
        *,
        actor: str = "",
        kind: str = "",
        gen: int = 0,
    ) -> None:
        """空白按飆大：只送遠窗一張（上費半／下加權），加速出圖。

        近／超近改走「波浪位階」鍵一次三張。不准再附外圍第4張。不是買訊。
        """
        if actor and kind and not self._actor_op_alive(actor, kind, gen):
            return
        try:
            from biaoke_level_learn import latest_teach_kit, paint_open_day_hypothesis
        except Exception:
            logger.exception("飆大教具模組略過")
            return
        kit: dict = {}
        fail_why = ""
        stale_note = ""
        fresh = await asyncio.to_thread(self._fresh_biaoke_far_kit)
        if fresh:
            kit = fresh
        else:
            wait_h = await self._start_plain_wait(
                message,
                text_fn=lambda s: self._biaoke_progress_text(s, current="far"),
                actor=actor,
                kind=kind,
                gen=gen,
                max_elapsed=_BIAOKE_FAR_PAINT_TIMEOUT,
            )
            try:
                # 補官方柱／夜盤／飆大文都在 paint 內（Render 單核常 >120s）；兩人同按共用一次
                painted = await asyncio.wait_for(
                    asyncio.shield(self._biaoke_far_paint_shared()),
                    timeout=_BIAOKE_FAR_PAINT_TIMEOUT,
                )
                if painted and painted.get("ok"):
                    kit = {
                        "far_path": str(painted.get("far_path") or ""),
                        "oral_path": str(painted.get("oral_path") or ""),
                        "thesis": str(painted.get("thesis") or "")[:180],
                        "wait_struct": str(painted.get("wait_struct") or "")[:240],
                        "slot_id": str(painted.get("slot_id") or ""),
                        "as_of": str(painted.get("as_of") or ""),
                    }
                else:
                    err = str((painted or {}).get("error") or (painted or {}).get("skipped") or "")
                    fail_why = "官方柱戳日沒對上" if err.startswith("stamp_preflight") else (err or "畫圖失敗")
            except asyncio.TimeoutError:
                logger.warning("飆大遠窗活畫逾時 %.0fs", _BIAOKE_FAR_PAINT_TIMEOUT)
                fail_why = "補官方資料逾時"
            except Exception:
                logger.exception("飆大遠窗活畫略過")
                fail_why = "畫圖失敗"
            finally:
                await self._stop_plain_wait(*wait_h, actor=actor, kind=kind, gen=gen)
        if not str(kit.get("far_path") or "").strip():
            try:
                from zoneinfo import ZoneInfo as _Tz

                from biaoke_level_learn import (
                    _twii_chart_as_of,
                    teach_stored_kit_fresh_for_phone,
                )

                stored = await asyncio.to_thread(latest_teach_kit, self.db_path) or {}
                # 存檔 as_of 不得落後加權官方日；費半／電子盤 tip 也要過，
                # 不准活畫失敗就沿用隔夜 16:00 舊戳當現況。
                want_as = ""
                try:
                    want_as = str(_twii_chart_as_of(self.db_path) or "").replace(
                        "-", ""
                    )[:8]
                except Exception:
                    want_as = ""
                got_as = str(stored.get("as_of") or "").replace("-", "")[:8]
                asof_ok = True
                if want_as and len(want_as) == 8 and got_as and len(got_as) == 8:
                    asof_ok = got_as >= want_as
                    if not asof_ok:
                        logger.info(
                            "飆大教具 fallback 略過：存檔 as_of=%s < 加權=%s",
                            got_as,
                            want_as,
                        )
                tip_ok = False
                if asof_ok and stored.get("far_path"):
                    wall = datetime.now(_Tz("Asia/Taipei"))
                    tip_gate = await asyncio.to_thread(
                        teach_stored_kit_fresh_for_phone,
                        stored,
                        self.db_path,
                        pack={"query_at": wall.isoformat()},
                    )
                    tip_ok = bool(tip_gate.get("ok"))
                    if not tip_ok:
                        logger.info(
                            "飆大教具 fallback 略過 tip reason=%s",
                            tip_gate.get("reason"),
                        )
                        if not fail_why:
                            fail_why = "存檔戳日已過期"
                if asof_ok and tip_ok:
                    kit = stored
            except Exception:
                logger.exception("讀飆大教具路徑略過")
                kit = {}
            stamp = str(kit.get("created_at") or "").replace("T", " ")[5:16]
            if kit.get("far_path") and stamp:
                stale_note = f"（{fail_why or '這次沒重畫'}，先送 {stamp} 已畫好的遠窗）"
        if actor and kind and not self._actor_op_alive(actor, kind, gen):
            return
        path = str(kit.get("far_path") or "").strip()
        if (
            not path
            or not os.path.isfile(path)
            or not self._png_looks_ok(path, min_bytes=8_000, min_w=480, min_h=280)
        ):
            try:
                await message.reply_text(
                    f"大盤遠窗圖這次沒出：{fail_why or '沒有今天的圖'}。"
                    "可按「波浪位階」重畫三窗。",
                    reply_markup=self._biaoke_reply_menu(uid),
                )
            except Exception:
                logger.exception("飆大遠窗缺圖提示送出失敗")
            return
        thesis = str(kit.get("thesis") or "").strip()
        wait_struct = str(kit.get("wait_struct") or "").strip()
        ladder_line = ""
        try:
            from biaoke_level_learn import _build_live_pack, _wave_now_ladder

            # 活畫成功優先用 painted 題旨；否則才另建 pack（與波浪鍵對齊）
            pack_for_ladder: dict = {}
            if thesis or kit.get("as_of"):
                pack_for_ladder = {
                    "thesis": thesis,
                    "wait_struct": wait_struct,
                    "chart_as_of": str(kit.get("as_of") or ""),
                }
            else:
                pack_for_ladder = (
                    await asyncio.to_thread(_build_live_pack, self.db_path) or {}
                )
            if not str(pack_for_ladder.get("thesis") or "").strip():
                live = await asyncio.to_thread(_build_live_pack, self.db_path) or {}
                pack_for_ladder = dict(pack_for_ladder or {})
                pack_for_ladder["thesis"] = str(live.get("thesis") or thesis)
                if not pack_for_ladder.get("chart_as_of"):
                    pack_for_ladder["chart_as_of"] = str(
                        live.get("chart_as_of") or kit.get("as_of") or ""
                    )
                if not pack_for_ladder.get("wait_struct"):
                    pack_for_ladder["wait_struct"] = str(
                        live.get("wait_struct") or wait_struct
                    )
            ladder = _wave_now_ladder(pack_for_ladder or {"thesis": thesis})
            bits_l = []
            if ladder.get("one_line"):
                bits_l.append(str(ladder["one_line"]).strip())
            if ladder.get("now_line"):
                bits_l.append(str(ladder["now_line"]).strip())
            ladder_line = "\n".join(bits_l).strip()
            if not thesis:
                thesis = str((pack_for_ladder or {}).get("thesis") or "").strip()
            if not wait_struct:
                wait_struct = str(
                    (pack_for_ladder or {}).get("wait_struct") or ""
                ).strip()
        except Exception:
            logger.exception("教具層級一句略過")
            ladder_line = ""
        try:
            from observe_manual import caption_disclaimer_bit

            _fbit = caption_disclaimer_bit()
        except Exception:
            _fbit = "試標・非買訊・對質未過閘"
        bits = [f"遠窗・上費半／下加權・{_fbit}", "近／超近請按「波浪位階」"]
        if stale_note:
            bits.insert(1, stale_note)
        if ladder_line:
            bits.extend(ln.strip() for ln in ladder_line.splitlines() if ln.strip())
        elif thesis:
            bits.append(thesis[:160])
        if wait_struct:
            bits.append(wait_struct[:160])
        cap = "\n".join(bits)[:900]
        kb = self._biaoke_reply_menu(uid)
        try:
            try:
                chat = getattr(message, "chat", None)
                if chat is not None and hasattr(chat, "send_action"):
                    await chat.send_action("upload_photo")
            except Exception:
                pass
            sent = False
            for attempt in range(2):
                try:
                    with open(path, "rb") as f:
                        await message.reply_photo(
                            photo=f,
                            caption=cap[:900],
                            reply_markup=kb,
                            read_timeout=60,
                            write_timeout=60,
                        )
                    sent = True
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if type(exc).__name__ == "TimedOut":
                        # 大圖上傳常回 TimedOut 但已送達；不重送免得兩張
                        logger.warning("飆大遠窗圖 TimedOut 視同已送達")
                        sent = True
                        break
                    logger.exception("飆大遠窗圖送出失敗 attempt=%s", attempt + 1)
            if not sent:
                await message.reply_text(
                    "大盤遠窗圖送出失敗（Telegram 上傳），請再按一次飆大。",
                    reply_markup=kb,
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("飆大遠窗圖送出略過")
        # oral-path 示意圖已停用（2026-11-11 定版拿掉）：空白飆大也不再補送

    async def _send_biaoke_advice_charts(
        self,
        message,
        uid: str,
        *,
        ask: str = "",
        actor: str = "",
        kind: str = "",
        gen: int = 0,
        spoken_html: str = "",
    ) -> None:
        """類股／空白進飆大：多檔只送名單＋按檔鈕；沒按不出圖。單檔仍直接出。

        背景可預渲進每人快取，但不准在未按前 upload_photo。
        """
        actor = str(actor or self._actor_key(message, uid=uid) or "")
        kind = str(kind or "biaoke")
        targets: list = []
        try:
            from biaoke_advisor import advice_chart_targets

            targets = await asyncio.to_thread(
                advice_chart_targets,
                self.db_path,
                ask or "",
                spoken_html=spoken_html or "",
            )
        except Exception:
            logger.exception("飆大建議檔清單略過")
            return
        targets = [t for t in (targets or []) if str((t or {}).get("sid") or "")]
        if not targets:
            return
        if gen and not self._actor_op_alive(actor, kind, gen):
            return
        self._store_biaoke_advice_sess(actor, targets, ask=ask, uid=uid)
        # 單檔：沒有「洗版」問題，仍直接出一張（沿用 submit_mpl_paint）。
        if len(targets) == 1:
            await self._deliver_biaoke_advice_chart(
                message, uid, targets[0], actor=actor
            )
            return
        # 多檔：文字名單＋Inline 鈕；不准一次自動送全部結構圖。
        list_html = self._biaoke_advice_charts_list_html(targets)
        kb = self._biaoke_advice_charts_keyboard(targets)
        try:
            await message.reply_html(
                list_html,
                disable_web_page_preview=True,
                reply_markup=kb,
            )
        except Exception:
            logger.exception("飆大建議名單送出失敗")
            return
        # 背景預渲：只寫快取，不送圖；離開／換鍵會 cancel。
        try:
            task = asyncio.create_task(
                self._prewarm_biaoke_advice_charts(actor, uid, targets)
            )
            self._track_actor_bg(actor, task)
        except Exception:
            logger.exception("飆大建議圖預渲排程略過")

    async def _send_biaoke_structure_chart(
        self,
        message,
        ask: str,
        uid: str,
        *,
        actor: str = "",
        kind: str = "",
        gen: int = 0,
    ) -> None:
        """飆大視窗才附量價／連點圖。不是介紹圖、不是決策卡。

        點了個股就出該檔第④顆眼睛。波浪字不把個股問句改成加權圖。
        """
        q = (ask or "").strip()
        if not q:
            return
        actor = str(actor or self._actor_key(message, uid=uid) or "")
        kind = str(kind or "biaoke")
        if gen and not self._actor_op_alive(actor, kind, gen):
            return
        hits: list = []
        try:
            from biaoke_brain import resolve_stock

            hits = await asyncio.to_thread(resolve_stock, self.db_path, q) or []
        except Exception:
            logger.exception("飆大結構圖對檔略過")
            hits = []
        if gen and not self._actor_op_alive(actor, kind, gen):
            return
        sid = str((hits[0] or {}).get("stock_id") or "") if hits else ""
        if not sid:
            try:
                from biaoke_wave import is_twii_plain_ask, is_wave_question

                if is_wave_question(q) or is_twii_plain_ask(q):
                    await self._send_biaoke_twii_degree_chart(message, uid)
            except Exception:
                logger.exception("飆大加權位階圖判斷略過")
            return
        name = str(hits[0].get("stock_name") or sid)
        prog = {"done": 0, "total": 1}
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._biaoke_progress_text(
                s, current="chart", done=prog["done"], total=prog["total"]
            ),
            actor=actor,
            kind=kind,
            gen=gen,
        )
        os.makedirs(self.charts_dir, exist_ok=True)
        path = self._scratch_chart_path(self.charts_dir, sid, "biaoke", uid)
        try:
            try:
                chat = getattr(message, "chat", None)
                if chat is not None and hasattr(chat, "send_action"):
                    await chat.send_action("upload_photo")
            except Exception:
                pass
            try:
                from biaoke_chart import build_biaoke_structure_chart
                from wayne_navigator import submit_mpl_paint

                built = await asyncio.wait_for(
                    asyncio.wrap_future(
                        submit_mpl_paint(
                            lambda: build_biaoke_structure_chart(
                                self.db_path,
                                sid,
                                path,
                                name=name,
                                ask=q,
                                uid=uid,
                            )
                        )
                    ),
                    timeout=_CHART_RENDER_TIMEOUT,
                )
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                logger.warning("飆大結構圖逾時 sid=%s", sid)
                try:
                    await message.reply_text(
                        f"{name} {sid} 結構圖略過：產圖逾時",
                        reply_markup=self._biaoke_reply_menu(uid),
                    )
                except Exception:
                    pass
                return
            except Exception:
                logger.exception("飆大結構圖失敗 sid=%s", sid)
                try:
                    await message.reply_text(
                        f"{name} {sid} 結構圖略過：產圖失敗",
                        reply_markup=self._biaoke_reply_menu(uid),
                    )
                except Exception:
                    pass
                return
            if gen and not self._actor_op_alive(actor, kind, gen):
                # 讀秒會在 finally 收掉；不准無圖又無字（話筒以為當機）。
                try:
                    await message.reply_text(
                        f"{name} {sid} 結構圖略過：已中斷，請再打一次",
                        reply_markup=self._biaoke_reply_menu(uid),
                    )
                except Exception:
                    pass
                return
            png = str((built or {}).get("path") or "")
            if not png or not self._png_looks_ok(
                png, min_bytes=24_000, min_w=800, min_h=500
            ):
                try:
                    await message.reply_text(
                        f"{name} {sid} 結構圖略過：圖檔不合格或官方柱不足",
                        reply_markup=self._biaoke_reply_menu(uid),
                    )
                except Exception:
                    pass
                return
            cap = str((built or {}).get("caption") or "飆大結構圖")
            try:
                with open(png, "rb") as f:
                    await message.reply_photo(
                        photo=f,
                        caption=cap[:900],
                        reply_markup=self._biaoke_reply_menu(uid),
                    )
            except Exception:
                logger.exception("飆大結構圖送出失敗")
            prog["done"] = 1
        finally:
            await self._stop_plain_wait(
                *wait_h, actor=actor, kind=kind, gen=gen
            )

    async def _send_biaoke_twii_degree_chart(self, message, uid: str) -> None:
        """問大盤位階才附加權官方日K＋他自己的轉折線。不數段。"""
        os.makedirs(self.charts_dir, exist_ok=True)
        path = self._scratch_chart_path(self.charts_dir, "TWII", "biaoke-wave", uid)
        try:
            chat = getattr(message, "chat", None)
            if chat is not None and hasattr(chat, "send_action"):
                await chat.send_action("upload_photo")
        except Exception:
            pass
        try:
            from biaoke_wave import build_twii_degree_chart
            from wayne_navigator import submit_mpl_paint

            built = await asyncio.wait_for(
                asyncio.wrap_future(
                    submit_mpl_paint(build_twii_degree_chart, self.db_path, path)
                ),
                timeout=_CHART_RENDER_TIMEOUT,
            )
        except asyncio.TimeoutError:
            logger.warning("飆大加權位階圖逾時")
            return
        except Exception:
            logger.exception("飆大加權位階圖失敗")
            return
        png = str((built or {}).get("path") or "")
        if not png or not self._png_looks_ok(png, min_bytes=12_000, min_w=600, min_h=360):
            return
        cap = str((built or {}).get("caption") or "加權位階圖")
        try:
            with open(png, "rb") as f:
                await message.reply_photo(
                    photo=f,
                    caption=cap[:900],
                    reply_markup=self._biaoke_reply_menu(uid),
                )
        except Exception:
            logger.exception("飆大加權位階圖送出失敗")

    async def _send_biaoke_origin_charts(self, message, ask: str, uid: str) -> None:
        """飆大視窗才帶他的公開附圖。一般查股兩張圖不走這裡。社團不送。"""
        q = (ask or "").strip()
        if not q:
            return
        try:
            from biaoke_brain import is_market_question, resolve_stock
            from biaoke_wave import is_twii_plain_ask, is_wave_question

            if is_wave_question(q) or is_twii_plain_ask(q):
                return
            if is_market_question(q) and not resolve_stock(self.db_path, q):
                return
            else:
                hits = await asyncio.to_thread(resolve_stock, self.db_path, q)
        except Exception:
            logger.exception("飆大原文附圖對檔略過")
            return
        if not hits:
            return
        sid = str(hits[0].get("stock_id") or "")
        if not sid:
            return
        try:
            from biaoke_charts import pick_charts

            rows = pick_charts(sid, limit=2, public_only=True, hold=False)
        except Exception:
            logger.exception("飆大原文附圖索引略過")
            return
        kb = self._biaoke_reply_menu(uid)
        sent = 0
        for row in rows:
            url = str(row.get("url") or "").strip()
            if not url or "profile/" in url:
                continue
            cap = (
                f"{row.get('date') or ''} {row.get('note') or '他的附圖'}。"
                "公開附圖對官方日K看第4顆。不是買訊。"
            ).strip()
            try:
                await message.reply_photo(
                    photo=url,
                    caption=cap[:900],
                    reply_markup=kb,
                )
                sent += 1
            except Exception:
                logger.debug("飆大原文附圖送出略過 url=%s", url, exc_info=True)
            if sent >= 2:
                break

    async def market_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """大盤專頁：指數／廣度／regime；落後 fuse_end 時有界補現貨／法人／美股／夜盤。"""
        uid = str(update.effective_user.id)
        wait_h = await self._start_plain_wait(
            update.message,
            text_fn=lambda s: self._wait_bubble(
                "大盤進行中",
                s,
                now="讀指數",
                rest="盤後對照圖",
                fill_sec=20.0,
            ),
        )
        try:
            await self._enter_main_menu(update.message, uid)
            await self._send_market_page(update.message, wait_h=wait_h)
        except Exception:
            await self._stop_plain_wait(*wait_h)
            raise

    async def pipeline_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """流水線觀測：分層對質（環境／主題／候選／進場閘／帳簿）；非買訊。

        第一則必須 LOADING；讀庫進 to_thread，不准在 LOADING 前 touch DB。
        """
        uid = str(update.effective_user.id)
        message = update.message
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "流水線觀測進行中", s, now="對質各層", rest="推送頁面", fill_sec=18.0
            ),
        )
        try:
            await self._pin_reply_menu(message)
        except Exception:
            pass
        delivered = False
        try:
            try:
                self._touch_user(
                    uid, getattr(update.effective_user, "first_name", "") or ""
                )
            except Exception:
                pass
            try:
                await self._enter_main_menu(message, uid)
            except Exception:
                logger.exception("流水線進主選單失敗，仍組頁")

            def _build() -> str:
                from pipeline_observe import (
                    build_pipeline_observe,
                    format_pipeline_observe_html,
                )

                payload = build_pipeline_observe(self.db_path, uid=uid)
                return format_pipeline_observe_html(payload)

            try:
                html = await asyncio.wait_for(
                    asyncio.to_thread(_build), timeout=45.0
                )
            except asyncio.TimeoutError:
                html = (
                    "流水線觀測逾時。"
                    "資料庫忙或對質太慢，稍後再按「流水線」。"
                )
            except Exception:
                logger.exception("流水線觀測組頁失敗")
                html = "流水線觀測失敗。稍後再試或改按各層原鈕核對。"
            if not (html or "").strip():
                html = "目前組不出流水線觀測（基準日或庫異常）。"
            await self._stop_plain_wait(*wait_h)
            await message.reply_html(
                html, reply_markup=self._reply_menu(uid), disable_web_page_preview=True
            )
            delivered = True
        finally:
            if not delivered:
                try:
                    await self._stop_plain_wait(*wait_h)
                except Exception:
                    pass

    def _wave4_hub_keyboard(self):
        return InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("打代號／股名", callback_data="w4:ask")],
                [
                    InlineKeyboardButton(
                        "實質十檔（最優）", callback_data="w4:list:0"
                    )
                ],
            ]
        )

    def _wave4_hits_keyboard(self, hits):
        """次級四浪撞名選擇器：點了仍出四浪卡，不准跳查股兩張圖。"""
        rows = []
        pair = []
        for h in (hits or [])[:8]:
            c = str(h.get("stock_id") or "").strip()
            n = str(h.get("stock_name") or "").strip()
            if not c:
                continue
            label = f"{c} {n}".strip()[:16] or c
            pair.append(InlineKeyboardButton(label, callback_data=f"w4:q:{c}"))
            if len(pair) == 2:
                rows.append(pair)
                pair = []
        if pair:
            rows.append(pair)
        rows.append(
            [InlineKeyboardButton("回次級四浪", callback_data="w4:hub")]
        )
        return InlineKeyboardMarkup(rows) if rows else None

    def _wave4_page_keyboard(self, rows, *, page: int, has_next: bool):
        kb = []
        for r in rows or []:
            sid = str(r.get("stock_id") or "").strip()
            name = str(r.get("stock_name") or "").strip()
            if not sid:
                continue
            label = f"{sid} {name}".strip()[:22] or sid
            kb.append(
                [InlineKeyboardButton(label, callback_data=f"w4:q:{sid}")]
            )
        nav = []
        if int(page) > 0:
            nav.append(
                InlineKeyboardButton(
                    "◀ 上一頁", callback_data=f"w4:list:{int(page) - 1}"
                )
            )
        if has_next:
            nav.append(
                InlineKeyboardButton(
                    "下一頁 ▶", callback_data=f"w4:list:{int(page) + 1}"
                )
            )
        if nav:
            kb.append(nav)
        kb.append(
            [
                InlineKeyboardButton("打代號／股名", callback_data="w4:ask"),
                InlineKeyboardButton("回選單", callback_data="w4:hub"),
            ]
        )
        return InlineKeyboardMarkup(kb) if kb else self._wave4_hub_keyboard()

    async def wave4_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """次級四浪：按後兩路＝打代號確認／實質十檔翻頁；觀察非買訊。

        第一則必須 LOADING；盤中距離用現價（B）。
        """
        uid = str(update.effective_user.id)
        message = update.message
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "次級四浪進行中", s, now="選路徑", rest="兩路入口", fill_sec=8.0
            ),
        )
        try:
            await self._pin_reply_menu(message)
        except Exception:
            pass
        delivered = False
        try:
            try:
                self._touch_user(
                    uid, getattr(update.effective_user, "first_name", "") or ""
                )
            except Exception:
                pass
            try:
                await self._enter_main_menu(message, uid)
            except Exception:
                logger.exception("次級四浪進主選單失敗，仍組頁")
            from focus_wave4_desk import format_wave4_hub_html, get_wave4_desk_cached

            html = format_wave4_hub_html()
            await self._stop_plain_wait(*wait_h)
            await message.reply_html(
                html,
                reply_markup=self._wave4_hub_keyboard(),
                disable_web_page_preview=True,
            )
            delivered = True
            # 預熱母體快取，實質十檔按下去更快（失敗不擋話筒）
            try:
                asyncio.create_task(
                    asyncio.to_thread(get_wave4_desk_cached, self.db_path)
                )
            except Exception:
                pass
        finally:
            if not delivered:
                try:
                    await self._stop_plain_wait(*wait_h)
                except Exception:
                    pass

    async def _wave4_send_media_group(
        self, message, charts: list, *, caption0: str = ""
    ) -> bool:
        """實質十檔／單檔附圖；1 張 reply_photo，2–10 張相簿，失敗改逐張。"""
        paths = [
            str(c.get("path") or "")
            for c in (charts or [])
            if c.get("path") and os.path.isfile(str(c.get("path")))
        ]
        if not paths:
            return False
        try:
            from telegram import InputFile, InputMediaPhoto

            async def _cell(path: str) -> str:
                low = str(path).lower()
                if low.endswith((".jpg", ".jpeg", ".album.jpg", ".png")):
                    return await asyncio.to_thread(
                        self._prepare_lookup_album_photo, path
                    )
                return path

            send_paths = [
                p
                for p in await asyncio.gather(*[_cell(p) for p in paths[:10]])
                if p and os.path.isfile(p)
            ]
            if not send_paths:
                return False
            cap0 = (caption0 or (charts[0].get("caption") if charts else "") or "")[
                :1024
            ]

            async def _one_photo(path: str, cap: str) -> bool:
                try:
                    with open(path, "rb") as fh:
                        fname = os.path.basename(path)
                        if not fname.lower().endswith((".jpg", ".jpeg", ".png")):
                            fname = (os.path.splitext(fname)[0] or "wave4") + ".jpg"
                        await message.reply_photo(
                            photo=InputFile(fh, filename=fname),
                            caption=(cap or "")[:1024] or None,
                            read_timeout=60,
                            write_timeout=90,
                            connect_timeout=20,
                        )
                    return True
                except Exception:
                    logger.exception("次級四浪單張結構圖失敗 path=%s", path)
                    return False

            # Telegram 相簿硬限制 2–10；單檔必須走 reply_photo
            if len(send_paths) == 1:
                return await _one_photo(send_paths[0], cap0)

            async def _album(caption: str) -> bool:
                handles = []
                try:
                    media = []
                    for i, send_path in enumerate(send_paths):
                        fh = open(send_path, "rb")
                        handles.append(fh)
                        fname = os.path.basename(send_path)
                        if not fname.lower().endswith((".jpg", ".jpeg", ".png")):
                            fname = (os.path.splitext(fname)[0] or "wave4") + ".jpg"
                        file_obj = InputFile(fh, filename=fname)
                        if i == 0 and caption:
                            media.append(
                                InputMediaPhoto(media=file_obj, caption=caption)
                            )
                        else:
                            media.append(InputMediaPhoto(media=file_obj))
                    await message.reply_media_group(
                        media=media,
                        read_timeout=60,
                        write_timeout=90,
                        connect_timeout=20,
                    )
                    return True
                finally:
                    for fh in handles:
                        try:
                            fh.close()
                        except Exception:
                            pass

            try:
                if await _album(cap0):
                    return True
            except Exception:
                logger.exception("次級四浪附圖相簿失敗，改無說明再試")
            if cap0:
                try:
                    if await _album(""):
                        return True
                except Exception:
                    logger.exception("次級四浪附圖相簿無說明仍失敗，改逐張")
            sent = 0
            for i, sp in enumerate(send_paths):
                cap = cap0 if i == 0 else ""
                if await _one_photo(sp, cap):
                    sent += 1
            return sent > 0
        except Exception:
            logger.exception("次級四浪附圖相簿失敗")
            return False

    async def _wave4_send_page(self, message, uid: str, page: int = 0):
        """實質十檔：先推名單，再逐張出次級四浪圖（不是結構圖；單檔才兩張）。"""
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "次級四浪進行中",
                s,
                now="掃實質十檔",
                rest="先推名單再逐張出圖",
                fill_sec=28.0,
            ),
        )
        delivered = False
        try:

            def _list_only():
                from focus_wave4_desk import (
                    format_wave4_page_html,
                    get_wave4_desk_cached,
                    intervene_page,
                    overlay_live_on_rows,
                )
                from phone_data_fresh import ensure_desk_fresh, lag_line_for_phone

                fresh = ensure_desk_fresh(
                    self.db_path, budget_sec=45.0, heal_us=True
                )
                payload = get_wave4_desk_cached(self.db_path, force=True)
                rows, pages, has_next = intervene_page(payload, int(page))
                live_rows, live = overlay_live_on_rows(rows, self.db_path)
                html = format_wave4_page_html(
                    payload,
                    live_rows,
                    page=int(page),
                    pages=pages,
                    live=live,
                )
                lag = lag_line_for_phone(fresh)
                if lag and lag not in html:
                    html = lag + "\n" + html
                return html, live_rows, has_next

            try:
                html, live_rows, has_next = await asyncio.wait_for(
                    asyncio.to_thread(_list_only), timeout=100.0
                )
            except asyncio.TimeoutError:
                await self._stop_plain_wait(*wait_h)
                await message.reply_html(
                    "次級四浪逾時。稍後再按「實質十檔」。",
                    reply_markup=self._wave4_hub_keyboard(),
                    disable_web_page_preview=True,
                )
                return
            except Exception:
                logger.exception("次級四浪十檔名單失敗")
                await self._stop_plain_wait(*wait_h)
                await message.reply_html(
                    "次級四浪十檔失敗。稍後再試。",
                    reply_markup=self._wave4_hub_keyboard(),
                    disable_web_page_preview=True,
                )
                return
            await self._stop_plain_wait(*wait_h)
            await message.reply_html(
                html or "目前組不出實質十檔。觀察非買訊。",
                reply_markup=self._wave4_page_keyboard(
                    live_rows, page=int(page), has_next=bool(has_next)
                ),
                disable_web_page_preview=True,
            )
            delivered = True
            # 名單先到；圖逐張渲＋送，不准整頁十張渲完才一次丟（話筒會以為故障）
            rows = list(live_rows or [])
            if not rows:
                return
            chart_dir = os.path.join(
                getattr(self, "charts_dir", "data/charts") or "data/charts",
                "wave4",
                str(uid or "x"),
            )
            tag = f"p{int(page)}"
            n = len(rows)
            try:
                await message.reply_text(
                    f"開始出次級四浪圖（共{n}張，不是結構圖；單檔才一次兩張）。"
                )
            except Exception:
                pass
            sent = 0
            from focus_wave4_desk import paint_wave4_chart

            for i, r in enumerate(rows):
                sid = str((r or {}).get("stock_id") or "").strip()
                if not sid:
                    continue
                name = str((r or {}).get("stock_name") or sid)
                room = float((r or {}).get("room_to_w4_pct") or 0)
                live = "・現" if (r or {}).get("live_px") else ""
                cap = (
                    f"{sid} {name} 距{room:.0f}%{live}"
                    f"（{i+1}/{n}・觀察非買訊）"
                )[:200]

                def _paint_one(_sid=sid):
                    return paint_wave4_chart(
                        _sid,
                        db_path=self.db_path,
                        out_dir=chart_dir,
                        tag=tag,
                    )

                path = ""
                for attempt in range(2):
                    try:
                        path = await asyncio.wait_for(
                            asyncio.to_thread(_paint_one), timeout=45.0
                        )
                    except Exception:
                        logger.exception(
                            "次級四浪十檔出圖失敗 sid=%s attempt=%s",
                            sid,
                            attempt + 1,
                        )
                        path = ""
                    if path and os.path.isfile(str(path)):
                        break
                    if attempt == 0:
                        try:
                            await message.reply_text(
                                f"{sid} {name} 出圖失敗，重試一次…"
                            )
                        except Exception:
                            pass
                if not path or not os.path.isfile(str(path)):
                    try:
                        await message.reply_text(
                            f"{sid} {name} 兩次都畫不出，略過這檔；可稍後再按或改打單檔。"
                        )
                    except Exception:
                        pass
                    continue
                ok = await self._wave4_send_media_group(
                    message,
                    [
                        {
                            "stock_id": sid,
                            "stock_name": name,
                            "path": str(path),
                            "caption": cap,
                        }
                    ],
                    caption0=cap,
                )
                if ok:
                    sent += 1
            if sent <= 0:
                try:
                    await message.reply_text(
                        "這頁次級四浪圖沒送出，稍後再按下一頁或改打單檔。"
                    )
                except Exception:
                    pass
            elif sent < n:
                try:
                    await message.reply_text(
                        f"這頁出了 {sent}/{n} 張次級四浪圖，其餘略過；失敗檔可再按或改打單檔。"
                    )
                except Exception:
                    pass
        finally:
            if not delivered:
                try:
                    await self._stop_plain_wait(*wait_h)
                except Exception:
                    pass

    async def _wave4_send_one(self, message, uid: str, stock_id: str):
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "次級四浪進行中",
                s,
                now="查這檔＋兩張圖",
                rest="次級四浪圖＋結構圖",
                fill_sec=36.0,
            ),
        )
        delivered = False
        try:

            def _build():
                from focus_wave4_desk import (
                    apply_live_close,
                    find_wave4_row,
                    format_wave4_one_html,
                    get_wave4_desk_cached,
                    paint_wave4_one_pair,
                    row_from_wave4_paint_meta,
                )
                from live_quote import fetch_lookup_quote, is_live_merge_window

                payload = get_wave4_desk_cached(self.db_path)
                row = find_wave4_row(payload, stock_id)
                live = False
                chart_dir = os.path.join(
                    getattr(self, "charts_dir", "data/charts") or "data/charts",
                    "wave4",
                    str(uid or "x"),
                )
                # 打代號＝試畫；不准只因不在實質十檔／母體名單就回「不符合五段」
                charts, paint_meta = paint_wave4_one_pair(
                    stock_id,
                    db_path=self.db_path,
                    out_dir=chart_dir,
                    stock_name=str((row or {}).get("stock_name") or stock_id),
                    tag="one",
                    header_style="B",
                )
                if not charts:
                    return (
                        f"<b>次級四浪・{stock_id}</b>\n"
                        "這檔目前畫不出次級四浪五波結構（官方柱不夠或結構不過）。"
                        "觀察非買訊；可改打別檔或看實質十檔。",
                        False,
                        [],
                    )
                if row is None and isinstance(paint_meta, dict):
                    row = row_from_wave4_paint_meta(paint_meta)
                if row is None:
                    row = {
                        "stock_id": stock_id,
                        "stock_name": stock_id,
                        "close": 0,
                        "wave4": 0,
                        "wave3_low": 0,
                        "room_to_w4_pct": 0,
                        "above_w4_low": True,
                        "bucket": "watch",
                        "why_zh": "打代號試畫（觀察非買訊）",
                    }
                if is_live_merge_window():
                    try:
                        rt = (
                            fetch_lookup_quote(
                                stock_id, row.get("market") or "", str(self.db_path)
                            )
                            or {}
                        )
                        px = float(rt.get("close") or 0)
                        if px > 0:
                            row = apply_live_close(row, px)
                            live = True
                    except Exception:
                        pass
                return format_wave4_one_html(row, live=live), True, charts

            try:
                html, ok, charts = await asyncio.wait_for(
                    asyncio.to_thread(_build), timeout=120.0
                )
            except asyncio.TimeoutError:
                html, ok, charts = "次級四浪查這檔逾時。稍後再試。", False, []
            except Exception:
                logger.exception("次級四浪單檔失敗")
                html, ok, charts = "次級四浪查這檔失敗。", False, []
            await self._stop_plain_wait(*wait_h)
            kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "實質十檔", callback_data="w4:list:0"
                        ),
                        InlineKeyboardButton("再查一檔", callback_data="w4:ask"),
                    ],
                    [InlineKeyboardButton("回選單", callback_data="w4:hub")],
                ]
            )
            # 有文無圖：缺檔先寫進主文（第二則提示若失敗仍看得到）；不准沉默
            chart_file_ok = bool(charts) and any(
                os.path.isfile(str((c or {}).get("path") or "")) for c in (charts or [])
            )
            if ok and not chart_file_ok:
                html = (
                    f"{html}\n\n"
                    f"（{stock_id} 結構圖這次沒出，稍後再打一次代號。）"
                )
            await message.reply_html(
                html, reply_markup=kb, disable_web_page_preview=True
            )
            chart_ok = False
            if charts:
                cap0 = str((charts[0] or {}).get("caption") or "") or (
                    f"{stock_id} 次級四浪＋結構（觀察非買訊）"
                )
                chart_ok = await self._wave4_send_media_group(
                    message,
                    charts,
                    caption0=cap0,
                )
            if ok and not chart_ok:
                # 附圖空／送失敗：重渲一輪再送；仍失敗才請使用者再打
                try:
                    await message.reply_text(
                        f"{stock_id} 附圖沒送出，正在重試一次…"
                    )
                except Exception:
                    pass
                try:

                    def _retry_pair():
                        from focus_wave4_desk import paint_wave4_one_pair

                        ch, _meta = paint_wave4_one_pair(
                            stock_id,
                            db_path=self.db_path,
                            out_dir=os.path.join(
                                getattr(self, "charts_dir", "data/charts")
                                or "data/charts",
                                "wave4",
                                str(uid or "x"),
                            ),
                            stock_name=stock_id,
                            tag="one_retry",
                            header_style="B",
                        )
                        return ch

                    charts2 = await asyncio.wait_for(
                        asyncio.to_thread(_retry_pair), timeout=120.0
                    )
                    if charts2:
                        cap0 = str((charts2[0] or {}).get("caption") or "") or (
                            f"{stock_id} 次級四浪＋結構（觀察非買訊）"
                        )
                        chart_ok = await self._wave4_send_media_group(
                            message,
                            charts2,
                            caption0=cap0,
                        )
                except Exception:
                    logger.exception("次級四浪單檔附圖重試失敗")
                if not chart_ok:
                    try:
                        await message.reply_text(
                            f"{stock_id} 附圖兩次都沒送出，請稍後再打一次代號。"
                        )
                    except Exception:
                        pass
            delivered = True
        finally:
            if not delivered:
                try:
                    await self._stop_plain_wait(*wait_h)
                except Exception:
                    pass

    async def _handle_wave4_callback(self, q, uid: str, data: str):
        message = q.message
        actor = self._pending_actor(message, uid=uid)
        try:
            await q.answer()
        except Exception:
            pass
        if data == "w4:hub":
            from focus_wave4_desk import format_wave4_hub_html

            self._pending.pop(actor, None)
            await message.reply_html(
                format_wave4_hub_html(),
                reply_markup=self._wave4_hub_keyboard(),
                disable_web_page_preview=True,
            )
            return
        if data == "w4:ask":
            self._pending[actor] = "wave4:ask"
            await message.reply_html(
                "請打<b>代號</b>或<b>股名</b>（同音／打不準會列出請你點確認）。"
                "觀察非買訊。",
                reply_markup=self._reply_menu(uid),
                disable_web_page_preview=True,
            )
            return
        if data.startswith("w4:list:"):
            self._pending.pop(actor, None)
            try:
                page = int(data.split(":")[-1])
            except ValueError:
                page = 0
            await self._wave4_send_page(message, uid, page=max(0, page))
            return
        if data.startswith("w4:q:"):
            self._pending.pop(actor, None)
            sid = data.split(":", 2)[-1].strip()
            if sid:
                await self._wave4_send_one(message, uid, sid)
            return

    async def combo_screen_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """綜合篩選：機構式串節點（流水線／連買等各關）；非買訊、不准合成總分榜。

        第一則必須 LOADING；讀庫進 to_thread，不准在 LOADING 前 touch DB。
        """
        uid = str(update.effective_user.id)
        message = update.message
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "綜合篩選進行中", s, now="串各節點", rest="推送頁面", fill_sec=18.0
            ),
        )
        try:
            await self._pin_reply_menu(message)
        except Exception:
            pass
        delivered = False
        try:
            try:
                self._touch_user(
                    uid, getattr(update.effective_user, "first_name", "") or ""
                )
            except Exception:
                pass
            try:
                await self._enter_main_menu(message, uid)
            except Exception:
                logger.exception("綜合篩選進主選單失敗，仍組頁")

            def _build() -> str:
                from phone_data_fresh import ensure_desk_fresh, lag_line_for_phone
                from pipeline_observe import (
                    build_combo_screen,
                    format_combo_screen_html,
                )

                fresh = ensure_desk_fresh(
                    self.db_path, budget_sec=55.0, heal_us=True
                )
                payload = build_combo_screen(self.db_path, uid=uid)
                html = format_combo_screen_html(payload)
                lag = lag_line_for_phone(fresh)
                if lag and lag not in html:
                    html = lag + "\n" + html
                return html

            try:
                html = await asyncio.wait_for(
                    asyncio.to_thread(_build), timeout=90.0
                )
            except asyncio.TimeoutError:
                html = (
                    "綜合篩選逾時。"
                    "資料庫忙或節點對質太慢，稍後再按「綜合篩選」。"
                )
            except Exception:
                logger.exception("綜合篩選組頁失敗")
                html = "綜合篩選失敗。稍後再試或改按流水線／連買等各節點原鈕核對。"
            if not (html or "").strip():
                html = "目前組不出綜合篩選（基準日或庫異常）。"
            await self._stop_plain_wait(*wait_h)
            await message.reply_html(
                html, reply_markup=self._reply_menu(uid), disable_web_page_preview=True
            )
            delivered = True
        finally:
            if not delivered:
                try:
                    await self._stop_plain_wait(*wait_h)
                except Exception:
                    pass

    async def flow_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """資金輪動：第一個 await 必須是 LOADING；結束一定有內容或清楚中文原因。

        不准在 LOADING 前 cancel／讀庫（同 #503／#505）。resolve／format 全進
        to_thread＋逾時，避免 event loop 被 sqlite busy 卡住、逾時永不觸發。
        """
        uid = str(update.effective_user.id)
        message = update.message
        # 進度泡泡絕不可掛 ReplyKeyboard；且必須先於 enter_main_menu／cancel／DB／touch。
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "資金輪動進行中", s, now="讀產業資金", rest="推送頁面", fill_sec=20.0
            ),
        )
        # LOADING 已出：釘鍵盤，刪進度泡泡時不必先回主選單。
        try:
            await self._pin_reply_menu(message)
        except Exception:
            pass
        delivered = False
        empty_zh = (
            "目前沒有可顯示的資金輪動資料。"
            "盤後融合寫入產業法人後再按一次「資金輪動」。"
        )
        try:
            try:
                self._touch_user(
                    uid, getattr(update.effective_user, "first_name", "") or ""
                )
            except Exception:
                pass
            # begin／清 pending 放 LOADING 之後；本則 wait 未 register，不會被自己消掉。
            # 進選單失敗不准改噴鎖句當第一則——LOADING 已出，繼續讀頁。
            try:
                await self._enter_main_menu(message, uid)
            except Exception:
                logger.exception("資金輪動進主選單失敗，仍讀頁面")
            from money_flow import format_flow_html, resolve_flow_as_of, sector_flow_ready

            def _build_flow_html() -> str:
                # 按鈕路徑先盡力補齊現貨／法人到 fuse_end；不重算產業輪動（會拖 10s+）。
                try:
                    from phone_data_fresh import ensure_desk_fresh, lag_line_for_phone

                    fresh = ensure_desk_fresh(
                        self.db_path, budget_sec=55.0, heal_us=True
                    )
                except Exception:
                    fresh = None
                as_of, lag = resolve_flow_as_of(self.db_path)
                lag_note = lag or ""
                extra = lag_line_for_phone(fresh) if fresh else ""
                if extra and extra not in lag_note:
                    lag_note = (lag_note + ("\n" if lag_note else "")) + extra
                if as_of and not sector_flow_ready(self.db_path, as_of):
                    lag_note = (lag_note + ("\n" if lag_note else "")) + (
                        "<i>今日資金輪動尚未寫入（盤後融合後會有）；"
                        "以下可能是前一交易日快取。</i>"
                    )
                body = format_flow_html(self.db_path, user_id=uid) or ""
                if lag_note and lag_note not in body:
                    body = lag_note + "\n" + body
                return body.strip()

            html = await asyncio.wait_for(
                asyncio.to_thread(_build_flow_html),
                timeout=_FLOW_HTML_TIMEOUT,
            )
            if not html:
                html = empty_zh
            await self._stop_plain_wait(*wait_h)
            wait_h = (None, None, None)
            parts = chunk_telegram_html(html, reflow=True) or [html or empty_zh]
            for i, part in enumerate(parts):
                try:
                    kb = self._keyboard(uid) if i == len(parts) - 1 else None
                    await message.reply_html(
                        part, disable_web_page_preview=True, reply_markup=kb
                    )
                except Exception:
                    logger.exception("資金輪動 HTML 送出失敗，改純文字")
                    await message.reply_text(
                        "資金輪動內容送出失敗，請稍後再按一次「資金輪動」。",
                        reply_markup=self._keyboard(uid),
                    )
                    delivered = True
                    return
            if uid:
                try:
                    self._mark_menu_layout_ok(uid)
                except Exception:
                    pass
            delivered = True
        except asyncio.TimeoutError:
            logger.warning("資金輪動逾時，改送精簡版")
            await self._stop_plain_wait(*wait_h)
            wait_h = (None, None, None)
            from trading_calendar import is_tw_equity_session

            if is_tw_equity_session():
                hint = "資金輪動載入逾時（盤中即時較慢），請 30 秒後再按一次「資金輪動」。"
            else:
                hint = "資金輪動載入逾時，請稍後再按一次「資金輪動」。"
            await message.reply_text(hint, reply_markup=self._keyboard())
            delivered = True
        except Exception:
            logger.exception("資金輪動失敗")
            await self._stop_plain_wait(*wait_h)
            wait_h = (None, None, None)
            await message.reply_text(PHONE_BUSY, reply_markup=self._keyboard())
            delivered = True
        finally:
            await self._stop_plain_wait(*wait_h)
            if not delivered:
                try:
                    await message.reply_text(
                        "資金輪動這次沒送出內容，請稍後再按一次「資金輪動」。",
                        reply_markup=self._keyboard(),
                    )
                except Exception:
                    logger.exception("資金輪動補送失敗提示仍失敗")

    async def _send_portfolio(self, message, uid: str):
        """持股＝手記真實買入，不是觀察、也不是 AI 模擬倉。有出場提醒先短喊再清單。"""
        holdings = get_user_portfolio(self.db_path, uid)
        try:
            alert = self.portfolio_engine.format_holdings_protect_alert_html(holdings)
        except Exception:
            logger.exception("持股出場提醒組句失敗")
            alert = ""
        if alert:
            await message.reply_html(alert, disable_web_page_preview=True)
        mine = self.portfolio_engine.format_holdings_html(holdings)
        parts = chunk_telegram_html(mine, reflow=True)
        for i, part in enumerate(parts):
            kb = self._portfolio_keyboard(holdings) if i == len(parts) - 1 else None
            await message.reply_html(part, reply_markup=kb, disable_web_page_preview=True)

    async def _send_watch(self, message, uid: str, edit: bool = False):
        from wayne_db import get_user_watchlist

        rows = get_user_watchlist(self.db_path, uid)
        html, kb = self._render_watch(rows)
        if edit and message is not None and hasattr(message, "edit_text"):
            try:
                await message.edit_text(
                    html,
                    parse_mode="HTML",
                    reply_markup=kb,
                    disable_web_page_preview=True,
                )
                return
            except Exception:
                logger.exception("觀察清單原地更新失敗，改發新訊息")
        if message is not None and hasattr(message, "reply_html"):
            await message.reply_html(html, reply_markup=kb, disable_web_page_preview=True)
            return
        raise RuntimeError("觀察清單沒有可回覆的訊息")

    async def _cb_answer(self, q, text: str) -> None:
        try:
            await q.answer((text or "")[:200])
        except Exception:
            logger.exception("callback answer 失敗")

    async def _remove_watch_clicked(self, q, code: str) -> None:
        """按「刪」：寫庫後更新清單。失敗不要落到「請打南亞」。"""
        uid = str(q.from_user.id)
        try:
            try:
                removed = remove_from_watchlist(self.db_path, uid, code)
            except Exception:
                logger.exception("觀察刪除寫庫失敗 code=%s uid=%s", code, uid)
                await self._cb_answer(q, "刪除沒寫進庫，請再按一次")
                msg = q.message
                if msg is not None and hasattr(msg, "reply_text"):
                    await msg.reply_text("刪除沒寫進庫，請再按一次「刪」。")
                return
            await self._cb_answer(q, f"已刪除 {code}" if removed else "這檔不在觀察裡")
            try:
                await self._send_watch(q.message, uid, edit=True)
                return
            except Exception:
                logger.exception("觀察清單刪除後更新失敗 code=%s", code)
            msg = q.message
            notice = f"已從觀察刪除 {code}" if removed else f"{code} 不在觀察裡"
            if msg is not None and hasattr(msg, "reply_text"):
                await msg.reply_text(notice)
                return
            chat = getattr(msg, "chat", None) if msg is not None else None
            chat_id = getattr(msg, "chat_id", None) if msg is not None else None
            if chat_id is None and chat is not None:
                chat_id = getattr(chat, "id", None)
            if chat_id is None:
                chat_id = q.from_user.id
            bot = q.get_bot()
            await bot.send_message(chat_id=chat_id, text=notice)
        except Exception:
            logger.exception("觀察刪除流程失敗 code=%s", code)
            await self._cb_answer(q, "刪除沒做成，請再按一次")

    async def _prompt_pick(self, message, uid: str, purpose: str):
        from wayne_db import get_user_watchlist

        hints = {
            "card": "看這檔：請先打代號（例 2330、0050、00631L、00981A）或點觀察清單。上市／上櫃／興櫃一律高低溫度卡、結構圖、大量撐壓圖、當天走勢；介紹圖在圖下可點。",
            "chips": "籌碼：請先選一檔。打名稱或代號，或點下面觀察清單。",
            "fund": "價值基本面：請先選一檔。打名稱或代號，或點下面觀察清單。",
            "industry": "產業說明：請先選一檔。會送一張圖卡。同業＝同一產業鏈才比；主題鏈已教過檔另標。",
            "buy": "記買入：請先選一檔，或直接打「2330 1 500」（代號 張數 價格）。",
        }
        rows = get_user_watchlist(self.db_path, uid)
        prefix = {"card": "k", "chips": "h", "fund": "f", "industry": "n", "buy": "b"}.get(purpose, "k")
        kb = []
        for r in rows[:8]:
            c = str(r.get("stock_code") or "")
            n = str(r.get("stock_name") or "")
            if c:
                kb.append([InlineKeyboardButton(f"{c} {n}".strip()[:22], callback_data=f"{prefix}:{c}")])
        self._pending[self._pending_actor(message, uid=uid)] = purpose
        await message.reply_html(hints[purpose], reply_markup=InlineKeyboardMarkup(kb))

    async def portfolio_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        uid = str(update.effective_user.id)
        wait_h = await self._start_plain_wait(
            update.message,
            text_fn=lambda s: self._wait_bubble(
                "持股進行中", s, now="讀手記", rest="推送清單", fill_sec=12.0
            ),
        )
        try:
            await self._enter_main_menu(update.message, uid)
            await self._send_portfolio(update.message, uid)
        finally:
            await self._stop_plain_wait(*wait_h)

    async def watch_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        uid = str(update.effective_user.id)
        wait_h = await self._start_plain_wait(
            update.message,
            text_fn=lambda s: self._wait_bubble(
                "觀察進行中", s, now="讀清單", rest="推送清單", fill_sec=12.0
            ),
        )
        try:
            await self._enter_main_menu(update.message, uid)
            await self._send_watch(update.message, uid)
        finally:
            await self._stop_plain_wait(*wait_h)

    async def card_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        args = context.args or []
        if not args:
            await update.message.reply_text("用法：/card 2330")
            return
        await self._reply_card(update, args[0])

    async def chips_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        args = context.args or []
        uid = str(update.effective_user.id)
        if not args:
            last = self._last_card.get(uid)
            if last:
                await self._send_chips_to(update.message, last, uid)
                return
            await self._prompt_pick(update.message, uid, "chips")
            return
        await self._send_chips_to(update.message, args[0].strip(), uid)

    async def _send_chips_to(self, message, code: str, uid: str = ""):
        code = str(code or "").strip()
        uid = uid or self._uid_from_message(message)
        hits = lookup_stocks(self.db_path, code)
        em = self._hit_is_emerging(code, hits)
        if em:
            await message.reply_html(
                self._em_no_listed_html(code, hits),
                reply_markup=self._hub_keyboard(code, em=True),
                disable_web_page_preview=True,
            )
            return
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble("籌碼圖進行中", s, now="法人張數", fill_sec=20.0),
        )
        try:
            from chips import try_chips_memo
            from wayne_navigator import submit_mpl_paint

            _chips_out = self._scratch_chart_path(self.charts_dir, code, "chips", uid)
            chip_img = ""
            try:
                chip_img = await asyncio.to_thread(
                    try_chips_memo, code, self.db_path, _chips_out
                )
            except Exception:
                chip_img = ""
            if not chip_img:
                try:
                    chip_img = await asyncio.wait_for(
                        asyncio.wrap_future(
                            submit_mpl_paint(
                                generate_chips_image, code, self.db_path, _chips_out
                            )
                        ),
                        timeout=_LOOKUP_PNG_TIMEOUT,
                    )
                except asyncio.TimeoutError:
                    await message.reply_text(
                        "籌碼圖逾時，請再點一次",
                        reply_markup=self._hub_keyboard(code, em=em),
                    )
                    return
            if chip_img:
                try:
                    send_path = self._prepare_lookup_album_photo(chip_img)
                    with open(send_path, "rb") as f:
                        await message.reply_photo(
                            photo=f,
                            caption="籌碼（張）",
                            reply_markup=self._hub_keyboard(code, em=em),
                        )
                except Exception:
                    await message.reply_text(
                        "籌碼圖送出失敗", reply_markup=self._hub_keyboard(code, em=em)
                    )
            else:
                await message.reply_html(
                    "查無籌碼", reply_markup=self._hub_keyboard(code, em=em)
                )
        finally:
            await self._stop_plain_wait(*wait_h)

    async def fund_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        args = context.args or []
        uid = str(update.effective_user.id)
        if not args:
            last = self._last_card.get(uid)
            if last:
                await self._send_fund_to(update.message, last, uid=uid)
                return
            await self._prompt_pick(update.message, uid, "fund")
            return
        await self._send_fund_to(update.message, args[0].strip(), uid=uid)

    async def _send_fund_to(self, message, code: str, uid: str = ""):
        from fundamentals import format_fundamentals_html

        # 按鈕／指令路徑只讀庫，不跑全市場 sync（那會卡死整機；交給盤後流水線）。
        # 價值三圖＝總覽／月營收／季報；只吃官方欄，不准造假。
        # 三張渲圖偏慢：先出等待泡泡＋同人同鈕防連按（對齊籌碼／產業）。
        # uid 必須由 callback 的 from_user 傳入；不准吃 bot 身分互蓋圖。
        code = str(code or "").strip()
        hits = lookup_stocks(self.db_path, code)
        uid = str(uid or self._uid_from_message(message) or "0")
        em = self._hit_is_emerging(code, hits)
        if em:
            await message.reply_html(
                self._em_no_listed_html(code, hits),
                reply_markup=self._hub_keyboard(code, em=True),
                disable_web_page_preview=True,
            )
            return
        if hits:
            code = str(hits[0].get("stock_id") or code).strip()
        actor = self._actor_key(message, uid=uid)
        if not self._trade_slot_try_begin(actor, "value_fund"):
            await message.reply_text(
                "價值三圖進行中，請稍候完成後再按。",
                reply_markup=self._hub_keyboard(code, em=em),
            )
            return
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "價值三圖進行中", s, now="總覽／月／季", fill_sec=40.0
            ),
        )

        def _paint():
            from value_fund_panels import render_value_fund_panels

            return render_value_fund_panels(
                code, self.db_path, self.charts_dir, uid=uid
            )

        try:
            painted = None
            try:
                painted = await asyncio.to_thread(_paint)
            except Exception:
                logger.exception("價值三圖失敗 code=%s", code)
                painted = None
            paths = list((painted or {}).get("paths") or [])
            # 點開＝全螢幕橫圖；caption 提示打橫看（Pro Max 橫拿最清楚）
            caps = ("價值・總覽", "價值・月營收", "價值・季報")
            tip = "｜點開打橫看"
            sent = 0
            blank_n = 0
            for i, pth in enumerate(paths):
                if not pth or not os.path.isfile(pth):
                    continue
                if not self._png_looks_ok(pth, min_h=400):
                    blank_n += 1
                    continue
                try:
                    send_path = self._prepare_lookup_album_photo(pth)
                    with open(send_path, "rb") as f:
                        await message.reply_photo(
                            photo=f,
                            caption=(
                                f"{html_escape(code)}　"
                                f"{caps[i] if i < len(caps) else '價值'}"
                                f"{tip if i == 0 else ''}"
                            ),
                            reply_markup=self._hub_keyboard(code, em=em)
                            if i == len(paths) - 1
                            else None,
                        )
                    sent += 1
                except Exception:
                    logger.exception("價值圖送出失敗 code=%s i=%s", code, i)
            if sent:
                return
            if blank_n:
                await message.reply_text(
                    f"{code} 價值圖空白／未畫完，請再按一次。",
                    reply_markup=self._hub_keyboard(code, em=em),
                )
                return
            html = await asyncio.to_thread(format_fundamentals_html, code, self.db_path)
            await message.reply_html(
                html, reply_markup=self._hub_keyboard(code, em=em), disable_web_page_preview=True
            )
        finally:
            await self._stop_plain_wait(*wait_h)
            self._trade_slot_end(actor, "value_fund")

    async def industry_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        args = context.args or []
        uid = str(update.effective_user.id)
        if not args:
            last = self._last_card.get(uid)
            if last:
                await self._send_industry(update.message, last, uid)
                return
            await self._prompt_pick(update.message, uid, "industry")
            return
        await self._send_industry(update.message, args[0].strip(), uid)

    async def _send_industry(self, message, code: str, uid: str = ""):
        from industry_brief import format_industry_html
        from industry_card import render_industry_png

        code = str(code).strip()
        hits = lookup_stocks(self.db_path, code)
        em = self._hit_is_emerging(code, hits)
        uid = str(uid or self._uid_from_message(message) or "0")
        png_path = self._scratch_chart_path(self.charts_dir, code, "industry", uid)
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble("產業圖進行中", s, now="產業卡", fill_sec=20.0),
        )

        def _build():
            return render_industry_png(code, self.db_path, png_path, allow_fetch=True, max_fetch=1)

        try:
            try:
                out = await asyncio.to_thread(_build)
            except Exception:
                logger.exception("產業說明圖失敗 code=%s", code)
                out = ""
            if out and os.path.isfile(out):
                try:
                    send_path = self._prepare_lookup_album_photo(out)
                    with open(send_path, "rb") as f:
                        await message.reply_photo(
                            photo=f,
                            caption=f"{html_escape(code)}　產業",
                            reply_markup=self._hub_keyboard(code, em=em),
                        )
                    return
                except Exception:
                    logger.exception("產業圖送出失敗 code=%s", code)
            try:
                html = await asyncio.to_thread(format_industry_html, code, self.db_path)
            except Exception:
                logger.exception("產業說明失敗 code=%s", code)
                html = PHONE_BUSY
            await message.reply_html(
                html, reply_markup=self._hub_keyboard(code, em=em), disable_web_page_preview=True
            )
        finally:
            await self._stop_plain_wait(*wait_h)

    async def why_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """舊版三條槓／why：已拿掉。舊客戶端還會送 /why，不能靜默。"""
        await update.message.reply_text(
            "請直接打代號或股名看圖，不必再點原因。",
            reply_markup=self._keyboard(),
        )

    async def _dispatch_intent(
        self,
        message,
        uid: str,
        text: str,
        *,
        update=None,
        context=None,
    ) -> bool:
        hit = parse_intent(text)
        if hit is None:
            return False
        kind = hit.kind
        if kind == "biaoke":
            await self._send_biaoke_page(
                message, ask=hit.query or hit.code, uid=uid
            )
            return True
        code = str(hit.code or "").strip()
        hits = []
        if code:
            hits = lookup_stocks(self.db_path, code)
            if hits:
                code = str(hits[0]["stock_id"])
            else:
                code = ""
        if not code and hit.query:
            hits = lookup_stocks(self.db_path, hit.query)
            if hits_need_picker(hits):
                await message.reply_html(
                    self._hits_list_html(hits),
                    reply_markup=self._hits_keyboard(hits),
                    disable_web_page_preview=True,
                )
                return True
            if len(hits) == 1:
                code = str(hits[0]["stock_id"])
        if not code and kind in NEEDS_STOCK:
            code = str(self._last_card.get(uid) or "").strip()
        if kind in NEEDS_STOCK and not code:
            await message.reply_html(
                "這句要帶一檔才出得了正確資料。請打代號，例如 <code>2330</code>、<code>00631L</code>；"
                "或先查一檔再問。",
                disable_web_page_preview=True,
            )
            return True
        await self._run_intent_kind(
            message, uid, kind, code, update=update, context=context
        )
        return True

    async def _run_intent_kind(
        self,
        message,
        uid: str,
        kind: str,
        code: str,
        *,
        update=None,
        context=None,
    ) -> None:
        from types import SimpleNamespace

        code = str(code or "").strip()
        if kind in ("lookup", "card"):
            if kind == "card":
                await self._send_decision_card_quick(message, code, uid)
            else:
                await self._send_card_to(message, code, uid)
            return
        if kind == "sell":
            await message.reply_html(sell_honest_html(), disable_web_page_preview=True)
            await self._send_card_to(message, code, uid)
            return
        if kind == "no_cost":
            await message.reply_html(no_cost_honest_html(), disable_web_page_preview=True)
            await self._send_chips_to(message, code, uid)
            return
        if kind == "chips":
            await self._send_chips_to(message, code, uid)
            return
        if kind == "industry":
            await self._send_industry(message, code, uid)
            return
        if kind == "fund":
            await self._send_fund_to(message, code, uid=uid)
            return
        user = getattr(message, "from_user", None)
        upd = update if update is not None else SimpleNamespace(
            message=message, effective_user=user
        )
        ctx = context if context is not None else SimpleNamespace(args=[])
        if kind == "market":
            await self.market_cmd(upd, ctx)
            return
        if kind == "biaoke":
            await self._send_biaoke_page(message, ask="", uid=uid)
            return
        if kind == "flow":
            await self.flow_cmd(upd, ctx)
            return
        if kind == "screen":
            await self.screen_cmd(upd, ctx)
            return
        if kind == "emerging_screen":
            await self.emerging_screen_cmd(upd, ctx)
            return
        if kind == "portfolio":
            await self.portfolio_cmd(upd, ctx)
            return
        if kind == "watch":
            await self.watch_cmd(upd, ctx)
            return
        if kind == "daytrade":
            await self.daytrade_cmd(upd, ctx)
            return
        if kind == "overnight":
            await self.overnight_cmd(upd, ctx)
            return
        if kind == "pressure":
            await self.pressure_cmd(upd, ctx)
            return
        if kind == "leave_zero":
            await self.leave_zero_cmd(upd, ctx)
            return
        if kind == "dongzhu":
            await self.dongzhu_cmd(upd, ctx, code=code)
            return
        if kind == "streak":
            await self.streak_cmd(upd, ctx)
            return
        if kind == "ai":
            await self._send_ai_desk_view(message, uid)
            return
        if kind == "help":
            return
        if kind == "report":
            await self.report_cmd(upd, ctx)
            return
        await self._send_card_to(message, code, uid)

    async def buy_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        args = context.args or []
        uid = str(update.effective_user.id)
        if len(args) < 3:
            await update.message.reply_text(
                "請輸入：代號 張數 價格\n例如：2330 1 500\n"
                "或先按「記買入」再打價格：68.5",
                reply_markup=self._keyboard(),
            )
            return
        code, lots, price = self._parse_buy_text(" ".join(args), uid=uid)
        if not code:
            code, lots, price = args[0], float(args[1]), float(args[2])
        hits = lookup_stocks(self.db_path, code)
        name = hits[0]["stock_name"] if hits else code
        msg = await asyncio.to_thread(record_buy, self.db_path, uid, code, name, lots, price)
        await update.message.reply_text(msg, reply_markup=self._keyboard())

    async def sell_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        args = context.args or []
        uid = str(update.effective_user.id)
        actor = self._actor_key(update.message, uid=uid)
        if len(args) < 3:
            self._pending[actor] = "sell"
            await update.message.reply_text(
                "請輸入：代號 張數 價格\n例如：2330 1 520\n"
                "或持股按「賣出」再打價格：72（全賣）",
                reply_markup=self._keyboard(),
            )
            return
        code, lots, price = self._parse_sell_text(" ".join(args), uid=uid)
        if not code:
            code, lots, price = args[0], float(args[1]), float(args[2])
        msg = await asyncio.to_thread(record_sell, self.db_path, uid, code, lots, price)
        await update.message.reply_text(msg, reply_markup=self._keyboard())

    async def report_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        uid = str(update.effective_user.id)
        self._touch_user(uid, getattr(update.effective_user, "first_name", "") or "")
        await self._begin_issue_report(update.message, uid)

    async def _begin_issue_report(self, message, uid: str) -> None:
        actor = await self._enter_main_menu(message, uid)
        self._pending[actor] = "report"
        await message.reply_html(
            "<b>回報問題</b>\n"
            "請用<b>文字</b>或<b>截圖</b>說：哪裡怪、哪顆按鈕、哪一檔。\n"
            "會記下來並轉給偉權。不用給程式密鑰、不用給機器人密碼。\n"
            "要取消請按其他按鈕。",
            disable_web_page_preview=True,
        )

    def _notify_owner_issue(self, rec: dict) -> None:
        from issue_reports import format_owner_notice_html

        if not self.token or not self.chat_id:
            return
        if str(rec.get("user_id") or "") == str(self.chat_id):
            return
        try:
            import requests

            self._send_html(self.chat_id, format_owner_notice_html(rec))
            fid = str(rec.get("photo_file_id") or "").strip()
            if fid:
                requests.post(
                    f"https://api.telegram.org/bot{self.token}/sendPhoto",
                    json={
                        "chat_id": self.chat_id,
                        "photo": fid,
                        "caption": f"回報 #{rec.get('id')}",
                    },
                    timeout=20,
                )
        except Exception:
            logger.exception("回報轉偉權失敗")

    async def _commit_issue_report(
        self, message, uid: str, *, body: str = "", photo_file_id: str = ""
    ) -> None:
        from issue_reports import save_issue_report

        name = ""
        user = getattr(message, "from_user", None)
        if user is not None:
            name = getattr(user, "first_name", "") or ""
        try:
            rec = await asyncio.to_thread(
                save_issue_report,
                self.db_path,
                uid,
                display_name=name,
                body=body,
                photo_file_id=photo_file_id,
            )
        except ValueError:
            actor = self._actor_key(message, uid=uid)
            self._pending[actor] = "report"
            await message.reply_html("請打幾個字或傳一張截圖。要取消請按其他按鈕。")
            return
        except Exception:
            logger.exception("回報寫入失敗")
            await message.reply_text("這則沒記下，請再傳一次，或按其他按鈕取消。")
            return
        await message.reply_html(
            f"已記下（#{html_escape(rec.get('id'))}）。偉權會看到，之後對照修正。"
        )
        await asyncio.to_thread(self._notify_owner_issue, rec)

    async def on_photo(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = update.message
        if msg is None:
            return
        if await self._reject_stranger(update):
            return
        uid = str(getattr(update.effective_user, "id", "") or "")
        if not uid:
            return
        token = _ACTIVE_PHONE_UID.set(uid)
        try:
            actor = self._actor_key(msg, uid=uid)
            self._touch_user(uid, getattr(update.effective_user, "first_name", "") or "")
            photos = getattr(msg, "photo", None) or []
            fid = str(getattr(photos[-1], "file_id", "") or "") if photos else ""
            cap = str(getattr(msg, "caption", "") or "")
            async with self._pending_lock(actor):
                if self._pending.get(actor) != "report":
                    return
                self._pending.pop(actor, None)
            await self._commit_issue_report(
                msg, uid, body=cap or "（截圖）", photo_file_id=fid
            )
        finally:
            _ACTIVE_PHONE_UID.reset(token)

    async def on_document(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        msg = update.message
        if msg is None:
            return
        if await self._reject_stranger(update):
            return
        doc = getattr(msg, "document", None)
        mime = str(getattr(doc, "mime_type", "") or "")
        if not mime.startswith("image/"):
            return
        uid = str(getattr(update.effective_user, "id", "") or "")
        if not uid:
            return
        token = _ACTIVE_PHONE_UID.set(uid)
        try:
            actor = self._actor_key(msg, uid=uid)
            self._touch_user(uid, getattr(update.effective_user, "first_name", "") or "")
            fid = str(getattr(doc, "file_id", "") or "")
            cap = str(getattr(msg, "caption", "") or "")
            async with self._pending_lock(actor):
                if self._pending.get(actor) != "report":
                    return
                self._pending.pop(actor, None)
            await self._commit_issue_report(
                msg, uid, body=cap or "（截圖）", photo_file_id=fid
            )
        finally:
            _ACTIVE_PHONE_UID.reset(token)

    async def on_text(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        *,
        spoken: str | None = None,
    ):
        if not update.message:
            return
        if await self._reject_stranger(update):
            return
        raw_msg = spoken if spoken is not None else (update.message.text or "")
        # 空白保留格先認：strip 會吞全形空白，否則像當機、也進不到後面 SLOT 分支。
        if _is_menu_slot_press(raw_msg):
            return
        raw = raw_msg.strip()
        if not raw:
            return
        text = _normalize_menu_text(raw)
        if not text:
            return
        uid = str(update.effective_user.id)
        token = _ACTIVE_PHONE_UID.set(uid)
        try:
            await self._on_text_bound(update, context, raw=raw, text=text, uid=uid)
        finally:
            _ACTIVE_PHONE_UID.reset(token)

    def _skip_handler_busy_ack(self, update, err) -> bool:
        """並行 /menu＋資金輪動時，error handler 不准搶先噴 PHONE_BUSY。"""
        if isinstance(err, asyncio.CancelledError) or type(err).__name__ in (
            "CancelledError",
            "ConcurrentUpdateError",
            "TimedOut",
            "NetworkError",
            "RetryAfter",
            "Conflict",
        ):
            return True
        msg = getattr(update, "effective_message", None) if update else None
        raw = str(getattr(msg, "text", "") or "")
        text = _normalize_menu_text(raw)
        low = text.lower().lstrip("/")
        if low in ("menu", "start", "flow", "screen"):
            return True
        if text in MENU_BTN_FLOW_ALIASES or text in ("選單", "主選單"):
            return True
        if text in MENU_BTN_SCREEN_ALIASES:
            return True
        return False

    def _heavy_job_blocks_phone(self) -> bool:
        """重活窗進行中？只讀小 JSON，不碰行情／出圖（防 web OOM）。"""
        try:
            from busy_window_notice import is_busy_window_active

            return bool(is_busy_window_active(db_path=self.db_path))
        except Exception:
            return False

    @staticmethod
    def _phone_allowed_during_heavy_job(text: str) -> bool:
        """重活時仍准開機／回主選單／備份；其餘重鈕先擋。"""
        t = (text or "").strip()
        low = t.lower().lstrip("/")
        if low in ("start", "開始", "menu", "備份", "backup") or t in (
            "備份",
            "私人備份",
            "選單",
            "主選單",
        ):
            return True
        if t in (MENU_BTN_BACK_MAIN, MENU_BTN_BACK_STEP):
            return True
        return False

    async def _on_text_bound(self, update, context, *, raw, text, uid: str):
        actor = self._actor_key(update.message, uid=uid)
        # 重開後重放崩潰前舊訊：作廢，不准晚跑海選／飆大。
        if self._message_is_preboot_replay(update.message):
            logger.info(
                "略過重開前舊訊 uid=%s text=%s", uid, (text or "")[:24]
            )
            try:
                await update.message.reply_text(
                    PHONE_STALE_REPLAY, reply_markup=self._reply_menu(uid)
                )
            except Exception:
                pass
            return
        # 早報／融合／DC 重活：推播提示之外，話筒重鈕也擋，避免跟排程搶記憶體。
        if self._heavy_job_blocks_phone() and not self._phone_allowed_during_heavy_job(
            text
        ):
            try:
                await update.message.reply_text(
                    PHONE_HEAVY_JOB, reply_markup=self._reply_menu(uid)
                )
            except Exception:
                pass
            return
        if text in MENU_BTN_FLOW_ALIASES or text.lower().lstrip("/") == "flow":
            logger.info("主選單：資金輪動 uid=%s", uid)
            self._pending.pop(actor, None)
            # 第一則必須是 LOADING：不准先 touch DB／cancel／鎖句。
            await self.flow_cmd(update, context)
            return
        if text in MENU_BTN_PIPELINE_ALIASES or text.lower().lstrip("/") in (
            "pipeline",
            "observe",
        ):
            logger.info("主選單：流水線觀測 uid=%s", uid)
            self._pending.pop(actor, None)
            await self.pipeline_cmd(update, context)
            return
        if text in MENU_BTN_COMBO_SCREEN_ALIASES or text.lower().lstrip("/") in (
            "combo",
            "combo_screen",
            "screen_combo",
        ):
            logger.info("主選單：綜合篩選 uid=%s", uid)
            self._pending.pop(actor, None)
            await self.combo_screen_cmd(update, context)
            return
        if text in MENU_BTN_WAVE4_ALIASES or text.lower().lstrip("/") in (
            "wave4",
            "secondary_w4",
            "w4",
        ):
            logger.info("主選單：次級四浪（已撤鍵） uid=%s", uid)
            self._pending.pop(actor, None)
            await update.message.reply_text(
                MENU_WAVE4_RETIRED_TEXT, reply_markup=self._reply_menu(uid)
            )
            return
        # 第三排空白保留格＝忽略，不准當指令。
        if (update.message.text or "") == MENU_BTN_SLOT:
            return
        if text in MENU_BTN_SCREEN_ALIASES or text.lower().lstrip("/") == "screen":
            logger.info("主選單：海選 uid=%s", uid)
            self._pending.pop(actor, None)
            # 第一則必須是 LOADING：不准先 touch DB／cancel／鎖句（同資金輪動）。
            await self.screen_cmd(update, context)
            return
        if text.lower().lstrip("/") in ("start", "開始"):
            self._clear_actor_menu_state(actor)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.start_cmd(update, context)
            return
        if text in ("備份", "私人備份") or text.lower().lstrip("/") == "backup":
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.backup_cmd(update, context)
            return
        if is_phone_code_query(text):
            self._pending.pop(actor, None)
            await self.code_cmd(update, context)
            return
        if text == MENU_BTN_BACK_MAIN:
            if str(self._pending.get(actor) or "") in ("biaoke:ask", "biaoke:chat"):
                await self._leave_biaoke(update.message, uid)
            elif str(self._pending.get(actor) or "") == "dongzhu":
                await self._leave_dongzhu(update.message, uid)
            else:
                await self._restore_main_menu(update.message, uid)
            return
        if text in MENU_BTN_LEAVE_BIAOKE_ALIASES:
            await self._leave_biaoke(update.message, uid)
            return
        if text in MENU_BTN_LEAVE_DONGZHU_ALIASES:
            await self._leave_dongzhu(update.message, uid)
            return
        if text in (MENU_BTN_STREAK, "連買區域", "外資連買區域"):
            logger.info("主選單：連買區 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.streak_cmd(update, context)
            return
        if text in MENU_COMPACT_ALIASES or text in MENU_FULL_ALIASES:
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self._force_reply_menu(update.message, uid)
            return
        if text in ("選單", "主選單") or text.lower().lstrip("/") == "menu":
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.menu_cmd(update, context)
            return
        if text in ("說明", "幫助") or text.lower().lstrip("/") == "help":
            self._pending.pop(actor, None)
            return
        if text == "圖文":
            self._pending.pop(actor, None)
            return
        if text == "選股":
            self._pending.pop(actor, None)
            await update.message.reply_text(
                "請按主選單的海選。",
                reply_markup=self._keyboard(uid),
            )
            return
        if text in MENU_BTN_BIAOKE_ALIASES or text.lower().lstrip("/") in ("biaoke", "biaoda"):
            logger.info("主選單：飆客 uid=%s", uid)
            # 先進對話 pending（即使後面出圖失敗／被 mock）；_send_biaoke_page 內再 begin generation。
            self._enter_biaoke_chat(update.message, uid)
            await self._send_biaoke_page(update.message, uid=uid)
            return
        if text in MENU_BTN_MARKET_ALIASES or text.lower().lstrip("/") == "market":
            logger.info("主選單：台股大盤 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.market_cmd(update, context)
            return
        if text in MENU_BTN_WAVE_STATUS_ALIASES:
            logger.info("主選單：波浪位階 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.wave_status_cmd(update, context)
            return
        if text in MENU_BTN_CHONG_ALIASES:
            logger.info("主選單：沖區 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.chong_zone_cmd(update, context)
            return
        if text == "當沖":
            # 隱藏入口：打字仍可叫出（主選單已改波浪位階／沖區）
            logger.info("打字：當沖 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.daytrade_cmd(update, context)
            return
        if text in ("隔日沖", "隔沖", "隔日"):
            logger.info("打字：隔日沖 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.overnight_cmd(update, context)
            return
        if text in MENU_BTN_PRESSURE_ALIASES:
            logger.info("主選單：壓撐觀察 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.pressure_cmd(update, context)
            return
        if text in MENU_BTN_LEAVE_ZERO_ALIASES or leave_zero_pick_from_text(text):
            logger.info("主選單：剛脫離零 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.leave_zero_cmd(update, context)
            return
        if text in MENU_BTN_DONGZHU_ALIASES:
            logger.info("主選單：洞燭先機 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.dongzhu_cmd(update, context)
            return
        if text in MENU_BTN_UNDERVALUE_ALIASES:
            logger.info("主選單：低估名單 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self._send_undervalue_view(update.message, uid)
            return
        if text in ("AI模擬倉", "模擬倉", "AI倉"):
            logger.info("主選單：模擬倉已關閉 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self._send_ai_desk_view(update.message, uid)
            return
        if text in MENU_BTN_CARD_ALIASES:
            logger.info("主選單：刷新 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.decision_card_btn(update, context)
            return
        if text in MENU_BTN_WINRATE_ALIASES:
            logger.info("主選單：勝率買點 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.winrate_cmd(update, context)
            return
        if text in ("興櫃", "興櫃海選", "興櫃名單"):
            logger.info("主選單：興櫃海選 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.emerging_screen_cmd(update, context)
            return
        if text in ("持股", "持倉"):
            logger.info("主選單：持股 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.portfolio_cmd(update, context)
            return
        if text in ("成交", "成交紀錄", "我的成交"):
            logger.info("主選單：成交 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self._send_trade_journal(update.message, uid, review=False)
            return
        if text in ("復盤", "我的復盤"):
            logger.info("主選單：復盤 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self._send_trade_journal(update.message, uid, review=True)
            return
        if text in MENU_BTN_WATCH_ALIASES:
            logger.info("主選單：加入觀察 uid=%s", uid)
            self._pending.pop(actor, None)
            await self._cancel_actor_ops(actor, dismiss=True)
            await self.watch_cmd(update, context)
            return
        if text in ("原因",) or text.lower().lstrip("/") == "why":
            logger.info("主選單：原因 uid=%s", uid)
            self._pending.pop(actor, None)
            await self.why_cmd(update, context)
            return
        if text in (MENU_BTN_REPORT, "回報問題", "狀況回覆", "狀況"):
            logger.info("主選單：回報 uid=%s", uid)
            await self.report_cmd(update, context)
            return
        if text == "系統狀態":
            await update.message.reply_html(
                "WayneBot 雲端新版運作中。請用訊息下方按鈕操作。",
                reply_markup=self._keyboard(),
            )
            return
        # 主選單兩排都已路由：這才 touch DB，不准擋第一則 LOADING。
        self._touch_user(uid, getattr(update.effective_user, "first_name", "") or "")
        async with self._pending_lock(actor):
            pending = self._pending.get(actor, "")
            if pending.startswith("fbuy:"):
                handled = await self._handle_buy_streak(
                    update.message, uid, pending, text, actor=actor
                )
                if handled:
                    return
            if pending == "screen:uni":
                handled = await self._handle_screen_pick(
                    update.message, uid, text, actor=actor
                )
                if handled:
                    return
            if pending == "report":
                self._pending.pop(actor, None)
                await self._commit_issue_report(
                    update.message, uid, body=raw, photo_file_id=""
                )
                return
            if pending in ("biaoke:ask", "biaoke:chat"):
                # 飆大視窗：股名／股號走飆大完全體＋主庫，不改走查股兩張圖。
                self._pending[actor] = "biaoke:chat"
                await self._send_biaoke_page(
                    update.message, ask=raw or text, uid=uid
                )
                return
            if pending == "dongzhu":
                self._pending[actor] = "dongzhu"
                await self._send_dongzhu_hold(update.message, raw or text)
                return
            if pending == "wave4:ask":
                # 代號／股名就是要查的（同飆大）；主選單鈕已在 pending 前處理。
                # 不准再用 _text_escapes_pending：那會把四碼代號當逃出，
                # 十檔後按「打代號」再打 2383 就跳去查股／像無法查詢。
                q = (raw or text or "").strip()
                hits = await asyncio.to_thread(lookup_stocks, self.db_path, q)
                if hits_need_picker(hits):
                    self._pending[actor] = "wave4:ask"
                    await update.message.reply_html(
                        "有多檔相近，請點確認（次級四浪）：\n"
                        + self._hits_list_html(hits),
                        reply_markup=self._wave4_hits_keyboard(hits),
                        disable_web_page_preview=True,
                    )
                    return
                if len(hits) == 1:
                    self._pending.pop(actor, None)
                    code = str(hits[0].get("stock_id") or "")
                    await self._wave4_send_one(update.message, uid, code)
                    return
                self._pending[actor] = "wave4:ask"
                await update.message.reply_text(
                    "找不到這檔。請再打代號或股名；同音會列出請你點。",
                    reply_markup=self._reply_menu(uid),
                )
                return
            pending = self._pending.pop(actor, "")
            if pending in ("card", "dcard", "chips", "fund", "industry", "watch"):
                handled = await self._handle_pending_pick(
                    update.message, uid, pending, text, actor=actor
                )
                if handled:
                    return
            if pending == "sell" or pending.startswith("sell:"):
                code = pending.split(":", 1)[1] if pending.startswith("sell:") else ""
                held_lots = self._held_lots_for(uid, code) if code else None
                parsed_code, lots, price = self._parse_sell_text(
                    text, code, held_lots=held_lots, uid=uid
                )
                if parsed_code is None:
                    if not _text_escapes_pending(text):
                        self._pending[actor] = pending or "sell"
                        if held_is_odd_lot_only(held_lots):
                            hint = _sell_holdings_prompt(code or "代號", held_lots)
                        else:
                            hint = (
                                "請輸入：價格（全賣）　例如：72\n或：張數 價格　例如：1 72\n"
                                "也可：代號 張數 價格　例如：2330 1 520"
                            )
                        await update.message.reply_text(
                            hint,
                            reply_markup=self._keyboard(),
                        )
                        return
                else:
                    msg = await asyncio.to_thread(
                        record_sell, self.db_path, uid, parsed_code, lots, price
                    )
                    await update.message.reply_text(msg, reply_markup=self._keyboard())
                    return
            if pending == "buy" or pending.startswith("buy:"):
                code = pending.split(":", 1)[1] if pending.startswith("buy:") else ""
                parsed_code, lots, price = self._parse_buy_text(text, code, uid=uid)
                if parsed_code is None:
                    if not _text_escapes_pending(text):
                        self._pending[actor] = pending or "buy"
                        held_lots = self._held_lots_for(uid, code) if code else None
                        if code:
                            hint = _buy_holdings_prompt(code, held_lots)
                        else:
                            hint = (
                                "請輸入：價格（1張）　例如：68.5\n或：張數 價格　例如：2 68.5\n"
                                "也可：代號 張數 價格　例如：2330 1 500"
                            )
                        await update.message.reply_text(
                            hint,
                            reply_markup=self._keyboard(),
                        )
                        return
                else:
                    hits = lookup_stocks(self.db_path, parsed_code)
                    name = hits[0]["stock_name"] if hits else parsed_code
                    msg = await asyncio.to_thread(
                        record_buy, self.db_path, uid, parsed_code, name, lots, price
                    )
                    await update.message.reply_text(msg, reply_markup=self._keyboard())
                    return
        logger.info("收到文字 uid=%s 字數=%s", uid, len(text))
        try:
            # 一般功能：代號／股名出兩張圖卡（一則相簿）。沒按飆大就不進 overlay。
            handled = await self._dispatch_intent(
                update.message, uid, text, update=update, context=context
            )
            if handled:
                return
            hits = await asyncio.to_thread(lookup_stocks, self.db_path, text)
            if hits_need_picker(hits):
                await update.message.reply_html(
                    self._hits_list_html(hits),
                    reply_markup=self._hits_keyboard(hits),
                    disable_web_page_preview=True,
                )
                return
            if len(hits) == 1:
                code = str(hits[0]["stock_id"])
                logger.info("名稱查詢命中 %s -> %s", text, code)
                await self._reply_card(update, code)
                return
            await update.message.reply_text(
                "找不到這檔。請打代號或名稱。撞名或國字打不準會列出相近的請你點。",
                reply_markup=self._keyboard(),
            )
        except Exception:
            logger.exception("查詢失敗")
            await update.message.reply_text(
                "查詢失敗。雲端可能還沒有日K，或出圖逾時。請先按 /start，稍後再試。",
                reply_markup=self._keyboard(),
            )

    async def on_voice(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        """語音／音檔（麥克風）→ 聽寫 → 同一條 on_text。人在飆大視窗就回飆大，不必打字。"""
        if not update.message:
            return
        if await self._reject_stranger(update):
            return
        uid = str(getattr(update.effective_user, "id", "") or "")
        token = _ACTIVE_PHONE_UID.set(uid)
        try:
            await self._on_voice_bound(update, context)
        finally:
            _ACTIVE_PHONE_UID.reset(token)

    async def _on_voice_bound(self, update, context):
        from voice_stt import (
            STT_MAX_BYTES,
            STT_MAX_SEC,
            audio_suffix,
            heard_html,
            stt_configured,
            stt_missing_html,
            transcribe_audio,
        )

        if not stt_configured():
            await update.message.reply_html(
                stt_missing_html(), disable_web_page_preview=True
            )
            return
        voice = update.message.voice or update.message.audio
        if voice is None:
            return
        duration = int(getattr(voice, "duration", 0) or 0)
        if duration > STT_MAX_SEC:
            await update.message.reply_html(
                f"這段語音超過 {STT_MAX_SEC} 秒。請講短一點再傳，例如「2330 為什麼漲」。"
            )
            return
        wait = await update.message.reply_text("正在聽…")
        tmp = None
        try:
            tg_file = await context.bot.get_file(voice.file_id)
            suffix = audio_suffix(voice)
            fd, tmp = tempfile.mkstemp(suffix=suffix)
            os.close(fd)
            await tg_file.download_to_drive(tmp)
            if os.path.getsize(tmp) > STT_MAX_BYTES:
                try:
                    await wait.delete()
                except Exception:
                    pass
                await update.message.reply_html("這段語音太大。請講短一點再傳。")
                return
            text = await asyncio.to_thread(transcribe_audio, tmp)
        except Exception:
            logger.exception("voice stt failed")
            try:
                await wait.delete()
            except Exception:
                pass
            await update.message.reply_html(PHONE_BUSY, reply_markup=self._keyboard())
            return
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        try:
            await wait.delete()
        except Exception:
            pass
        if not text:
            await update.message.reply_html("沒聽清楚。請再講一次，或直接打字。")
            return
        await update.message.reply_html(
            heard_html(text), disable_web_page_preview=True
        )
        await self.on_text(update, context, spoken=text)

    async def _handle_pending_pick(
        self, message, uid: str, pending: str, text: str, *, actor: str = ""
    ) -> bool:
        actor = actor or self._pending_actor(message, uid=uid)
        hits = lookup_stocks(self.db_path, text.split()[0].strip())
        if not hits:
            self._pending[actor] = pending
            await message.reply_text(
                "找不到這檔。請打代號或名稱。撞名或國字打不準會列出相近的請你點。",
                reply_markup=self._keyboard(),
            )
            return True
        if hits_need_picker(hits):
            self._pending[actor] = pending
            await message.reply_html(
                self._hits_list_html(hits),
                reply_markup=self._hits_keyboard(hits),
                disable_web_page_preview=True,
            )
            return True
        code = hits[0]["stock_id"]
        name = hits[0].get("stock_name") or code
        if pending == "watch":
            add_to_watchlist(self.db_path, uid, code, name)
            join_bit = ""
            try:
                from wayne_db import format_watch_join_md, get_user_watchlist, parse_watch_join_ymd

                for wr in get_user_watchlist(self.db_path, uid) or []:
                    if str(wr.get("stock_code") or "") == str(code):
                        jy = parse_watch_join_ymd(wr.get("created_at"))
                        if jy:
                            join_bit = f"　加入日 {format_watch_join_md(jy)}"
                        break
            except Exception:
                join_bit = ""
            await message.reply_text(
                f"已加入觀察 {code} {name}{join_bit}",
                reply_markup=self._keyboard(),
            )
            return True
        if pending == "card":
            await self._send_card_to(message, code, uid)
            return True
        if pending == "dcard":
            await self._send_decision_card_quick(message, code, uid)
            return True
        if pending == "chips":
            # 與圖下「籌碼」同一路：興櫃擋、逾時回句、uid 暫存分開
            await self._send_chips_to(message, code, uid=uid)
            return True
        if pending == "fund":
            # Q29：價值入口一律三張圖（總覽／月／季），不准只回文字總覽
            await self._send_fund_to(message, code, uid=uid)
            return True
        if pending == "industry":
            await self._send_industry(message, code, uid)
            return True
        return False

    def _undervalue_pick_keyboard(
        self,
        picks: list,
        *,
        as_of: str = "",
        page_i: int = 0,
        page_n: int = 1,
    ):
        """D3：上一頁／頁碼／下一頁＋本頁代號查股。"""
        from tg_layout import stock_btn_label
        from undervalue_card import CARDS_PER_PAGE, _order_rows

        rows = []
        ymd = str(as_of or "").replace("-", "")[:8]
        n_pages = max(1, int(page_n or 1))
        idx = max(0, min(int(page_i or 0), n_pages - 1))
        if n_pages > 1 and len(ymd) == 8:
            prev_i = (idx - 1) % n_pages
            next_i = (idx + 1) % n_pages
            rows.append(
                [
                    InlineKeyboardButton(
                        "◀ 上一頁", callback_data=f"uv:page:{ymd}:{prev_i}"
                    ),
                    InlineKeyboardButton(
                        f"{idx + 1}/{n_pages}", callback_data="noop:uv"
                    ),
                    InlineKeyboardButton(
                        "下一頁 ▶", callback_data=f"uv:page:{ymd}:{next_i}"
                    ),
                ]
            )
        ordered = _order_rows(picks) if picks else []
        page_rows = ordered[idx * CARDS_PER_PAGE : (idx + 1) * CARDS_PER_PAGE]
        line = []
        for p in page_rows:
            if not isinstance(p, dict):
                continue
            sid = str(p.get("stock_id") or "").strip()
            if not sid:
                continue
            mk = str(p.get("mark") or "")
            if mk == "star":
                mark = "★"
            elif mk == "emerging":
                mark = "⚠️"
            else:
                mark = "☆"
            lab = f"{mark}{stock_btn_label(sid, str(p.get('name') or ''))}"
            line.append(InlineKeyboardButton(lab[:28], callback_data=f"k:{sid}"))
            if len(line) >= 2:
                rows.append(line)
                line = []
        if line:
            rows.append(line)
        if not rows:
            return self._keyboard()
        return InlineKeyboardMarkup(rows)

    def _uv_cache(self) -> dict:
        cache = getattr(self, "_uv_page_cache", None)
        if cache is None:
            cache = {}
            self._uv_page_cache = cache
        return cache

    async def _send_undervalue_view(self, message, uid: str):
        """讀融合後低估名單快取，渲 D3 多頁，先送第 1 頁＋翻頁鈕。不是買訊。"""
        from undervalue_card import render_undervalue_pages
        from undervalue_sync import (
            empty_note_for_button,
            load_picks,
            load_run,
            resolve_button_as_of,
            run_is_current,
            run_undervalue_sync,
        )

        self._touch_user(uid)
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "低估名單進行中", s, now="讀名單", rest="出圖", fill_sec=20.0
            ),
        )
        try:
            as_of = await asyncio.to_thread(resolve_button_as_of, self.db_path) or ""
            picks = (
                await asyncio.to_thread(load_picks, self.db_path, as_of)
                if as_of
                else []
            )
            run = (
                await asyncio.to_thread(load_run, self.db_path, as_of) if as_of else None
            )
            # 最新日缺 success／缺列 → 補掃一次（融合後漏掃的根因）
            if as_of and (not picks or not run_is_current(run)):
                try:
                    await asyncio.to_thread(
                        run_undervalue_sync,
                        self.db_path,
                        skip_if_done=False,
                        notify=False,
                    )
                except Exception:
                    logger.exception("低估名單現場補掃略過")
                as_of = (
                    await asyncio.to_thread(resolve_button_as_of, self.db_path) or as_of
                )
                picks = (
                    await asyncio.to_thread(load_picks, self.db_path, as_of)
                    if as_of
                    else []
                )
            note = (
                await asyncio.to_thread(empty_note_for_button, self.db_path, as_of)
                if as_of
                else "盤後還沒算完（融合後掃描）"
            )
            actor = self._actor_key(message, uid=uid)
            out_dir = os.path.join(
                self.charts_dir, f"uv_{uid or '0'}_{actor}".replace("/", "_")
            )

            def _paint() -> list:
                return render_undervalue_pages(
                    picks,
                    out_dir,
                    as_of=as_of or None,
                    empty_note=note if not picks else None,
                    prefix="uv",
                    db_path=self.db_path,
                )

            paths = await asyncio.to_thread(_paint)
            self._uv_cache()[actor] = {
                "as_of": str(as_of or ""),
                "paths": list(paths),
                "picks": list(picks or []),
            }
            n_star = sum(1 for p in picks if str(p.get("mark") or "") == "star")
            n_watch = sum(1 for p in picks if str(p.get("mark") or "") == "watch")
            n_em = sum(1 for p in picks if str(p.get("mark") or "") == "emerging")
            page_n = max(1, len(paths))
            cap = (
                f"低估名單 {as_of}　★{n_star}☆{n_watch}"
                f"{'⚠️' + str(n_em) if n_em else ''}"
                f"　1/{page_n}頁（估值≠買訊）"
                if as_of
                else "低估名單（估值≠買訊）"
            )
            kb = (
                self._undervalue_pick_keyboard(
                    picks, as_of=as_of, page_i=0, page_n=page_n
                )
                if picks
                else self._keyboard()
            )
            with open(paths[0], "rb") as f:
                await message.reply_photo(
                    photo=f,
                    caption=cap,
                    reply_markup=kb,
                )
        except Exception:
            logger.exception("低估名單出圖失敗")
            await message.reply_text(PHONE_BUSY, reply_markup=self._keyboard())
        finally:
            await self._stop_plain_wait(*wait_h)

    async def _handle_undervalue_page_callback(self, q, uid: str, data: str) -> None:
        """uv:page:{as_of}:{idx} → 送該頁 PNG＋導覽鍵盤。"""
        parts = str(data or "").split(":")
        # uv:page:YYYYMMDD:idx
        if len(parts) < 4:
            try:
                await q.answer()
            except Exception:
                pass
            return
        as_of = parts[2].strip()
        try:
            idx = int(parts[3])
        except (TypeError, ValueError):
            idx = 0
        actor = self._actor_key(q.message, uid=uid)
        cached = (self._uv_cache().get(actor) or {})
        paths = list(cached.get("paths") or [])
        picks = list(cached.get("picks") or [])
        if str(cached.get("as_of") or "") != as_of or not paths or not picks:
            from undervalue_card import render_undervalue_pages
            from undervalue_sync import load_picks

            picks = await asyncio.to_thread(load_picks, self.db_path, as_of) or []
            out_dir = os.path.join(
                self.charts_dir, f"uv_{uid or '0'}_{actor}".replace("/", "_")
            )

            def _paint() -> list:
                return render_undervalue_pages(
                    picks,
                    out_dir,
                    as_of=as_of or None,
                    prefix="uv",
                    db_path=self.db_path,
                )

            paths = await asyncio.to_thread(_paint)
            self._uv_cache()[actor] = {
                "as_of": as_of,
                "paths": list(paths),
                "picks": list(picks),
            }
        page_n = max(1, len(paths))
        idx = max(0, min(idx, page_n - 1))
        try:
            await q.answer(f"{idx + 1}/{page_n}")
        except Exception:
            pass
        png = paths[idx]
        if not png or not os.path.isfile(png):
            return
        n_star = sum(1 for p in picks if str(p.get("mark") or "") == "star")
        n_watch = sum(1 for p in picks if str(p.get("mark") or "") == "watch")
        n_em = sum(1 for p in picks if str(p.get("mark") or "") == "emerging")
        cap = (
            f"低估名單 {as_of}　★{n_star}☆{n_watch}"
            f"{'⚠️' + str(n_em) if n_em else ''}"
            f"　{idx + 1}/{page_n}頁（估值≠買訊）"
        )
        kb = self._undervalue_pick_keyboard(
            picks, as_of=as_of, page_i=idx, page_n=page_n
        )
        with open(png, "rb") as f:
            await q.message.reply_photo(photo=f, caption=cap, reply_markup=kb)

    async def _send_ai_desk_view(self, message, uid: str):
        """模擬倉已關；舊 callback／測試 mock 仍可呼叫，不准再開操盤。"""
        del uid
        await self._reply_ai_desk_retired(message)

    async def _send_ai_evolve(self, message, uid: str):
        del uid
        await self._reply_ai_desk_retired(message)

    async def _run_ai_now(self, message, uid: str):
        del uid
        await self._reply_ai_desk_retired(message)

    def _quote_header_html(
        self,
        code: str,
        live_quote=None,
        hits: list | None = None,
    ) -> str:
        """看這檔開頭：現價／漲跌／盤中或收盤時間。熱訊用粗體（Telegram 不能指定紅字）。"""
        code = str(code or "").strip()
        if hits is None:
            hits = lookup_stocks(self.db_path, code)
        name = ""
        mkt = ""
        if hits:
            code = str(hits[0].get("stock_id") or code)
            name = str(hits[0].get("stock_name") or "")
            mkt = str(hits[0].get("market") or "")
        try:
            from stock_links import html_stock_anchor

            title = html_stock_anchor(code, name, self.db_path)
        except Exception:
            title = f"{html_escape(code)} {html_escape(name)}".strip()
        from tg_layout import html_move, html_qty, price_change
        from wayne_db import listing_is_emerging

        rt = live_quote
        db_hit = hits[0] if hits else None
        emerging = listing_is_emerging(db_hit) if db_hit else False
        if not emerging:
            emerging = str(mkt or "").strip().upper() in ("EM", "EMERGING", "ESB", "興櫃")
        if rt is None:
            try:
                from live_quote import fetch_lookup_quote

                rt = fetch_lookup_quote(code, mkt, self.db_path, db_hit=db_hit)
            except Exception:
                logger.exception("現價查詢失敗 code=%s", code)
        if rt:
            vol = int(rt.get("volume") or 0)
            t = str(rt.get("update_time") or "").strip()
            chg = rt.get("change")
            if chg is None:
                chg = price_change(rt.get("close"), rt.get("pct_change"), rt.get("yesterday_close"))
            from tg_layout import headline_lines, html_price, kv_html_compact
            from live_quote import format_quote_clock_line, lookup_price_label

            price_label = lookup_price_label(rt, emerging=emerging)
            rows = [
                title,
                kv_html_compact(price_label, html_price(rt.get("close"))),
                kv_html_compact("漲跌", html_move(chg, rt.get("pct_change"))),
            ]
            if vol > 0:
                rows.append(kv_html_compact("成交", html_qty(vol, signed=False)))
            if t:
                rows.append(
                    html_escape(
                        format_quote_clock_line(
                            t, source=str(rt.get("source") or ""), emerging=emerging
                        )
                    )
                )
            return headline_lines(*rows)
        close = hits[0].get("close") if hits else None
        pct = hits[0].get("pct_change") if hits else None
        quote_date = str(hits[0].get("quote_date") or "") if hits else ""
        from config import taipei_now
        from live_quote import is_lookup_trading_day
        from trading_calendar import format_trading_date_zh
        from tg_layout import headline_lines, html_price, kv_html_compact

        today = taipei_now().strftime("%Y%m%d")
        if is_lookup_trading_day() and quote_date and quote_date < today:
            return headline_lines(
                title,
                "<i>盤中報價暫時無法取得，請稍後再試（不顯示過期庫內價）。</i>",
            )
        if close is not None:
            if quote_date:
                label = f"庫內收盤（{format_trading_date_zh(quote_date)}）"
            else:
                label = "庫內收盤"
            if quote_date and quote_date < today:
                note = (
                    f"<i>以下為 {format_trading_date_zh(quote_date)} 官方收盤"
                    f"（非交易日或盤後已融合）。</i>"
                )
            else:
                note = "<i>即時報價暫時沒接到，以下圖用庫內日K。</i>"
            return headline_lines(
                title,
                kv_html_compact(label, html_price(close)),
                kv_html_compact("漲跌", html_move(price_change(close, pct), pct)),
                note,
            )
        return title

    def _prefetch_mis_quote(self, code: str, hits: list | None = None):
        from live_quote import fetch_lookup_quote, is_live_merge_window, is_lookup_trading_day

        if not is_lookup_trading_day():
            return None
        # 非合併窗（台北 16:30 後／08:50 前）MIS 不會併進日K，不准空等擋出圖。
        if not is_live_merge_window():
            return None
        mkt = ""
        db_hit = hits[0] if hits else None
        if hits:
            mkt = str(hits[0].get("market") or "")
        elif code:
            h = lookup_stocks(self.db_path, code)
            if h:
                db_hit = h[0]
            mkt = str(h[0].get("market") or "") if h else ""
        return fetch_lookup_quote(code, mkt, self.db_path, db_hit=db_hit)

    async def _reply_card(self, update: Update, code: str):
        uid = str(update.effective_user.id)
        await self._send_card_to(update.message, code, uid)

    async def _reply_lookup_photo(
        self,
        message,
        send_path: str,
        *,
        caption: str = "",
        markup=None,
        kind: str = "",
        code: str = "",
        raw_fallback_path: str = "",
        parse_mode: str | None = "HTML",
        caption_is_html: bool = False,
    ) -> bool:
        """查股送圖：TimedOut 當已送達，不准再重送（假逾時會連出多張高低卡）。

        NetworkError／RetryAfter 最多再試一次；HTML／鍵盤失敗才降級，不再用 TimedOut 洗三輪。
        """
        if not send_path or not os.path.exists(send_path):
            return False
        from portrait_chart_v2 import (
            FILE_ID_CACHE,
            RATE_LIMIT_GATE,
            SAFE_PARSE_MODE,
            content_signature,
            file_id_cache_key,
            guard_public_group_no_club_leak,
            is_public_chat_type,
            parse_retry_after_seconds,
            sanitize_telegram_caption,
            validate_telegram_photo_spec,
        )

        chat = getattr(message, "chat", None)
        raw_type = getattr(chat, "type", "") if chat is not None else ""
        chat_type = raw_type if isinstance(raw_type, str) else ""
        if caption_is_html and parse_mode == "HTML":
            html_cap = sanitize_telegram_caption(caption or "", already_html=True)
        elif caption and parse_mode == "HTML":
            html_cap = sanitize_telegram_caption(caption)
        else:
            html_cap = caption or ""
        html_cap = guard_public_group_no_club_leak(
            html_cap,
            is_public_chat=is_public_chat_type(chat_type),
            source_tag=str(kind or ""),
        )
        if parse_mode == "HTML":
            parse_mode = SAFE_PARSE_MODE
        raw_path = raw_fallback_path or send_path
        img_bytes = b""
        try:
            with open(send_path, "rb") as fh:
                img_bytes = fh.read()
        except Exception:
            img_bytes = b""
        spec = validate_telegram_photo_spec(img_bytes) if img_bytes else {}
        session_kind = "intraday" if "intraday" in os.path.basename(send_path) else "close"
        cache_key = file_id_cache_key(
            code,
            session_kind=session_kind,
            as_of="",
            content_sig=content_signature(img_bytes) if img_bytes else os.path.basename(send_path),
        )
        cached_id = FILE_ID_CACHE.get(cache_key)
        wait = RATE_LIMIT_GATE.remaining_cooldown()
        if wait > 0:
            await asyncio.sleep(wait)

        async def _once(path: str, cap: str, *, mode: str | None, mk, photo_id: str = "") -> Tuple[str, Any]:
            """回傳 (ok／timedout／retry／fail, 例外或 None)。"""
            try:
                kwargs = {
                    "caption": (cap or "")[:1024],
                    "reply_markup": mk,
                    # 高低卡／介紹大圖：寫／讀逾時要夠，不准短預設把第 1／2 張丟成 TimedOut
                    "read_timeout": 90.0,
                    "write_timeout": 120.0,
                    "connect_timeout": 30.0,
                }
                if mode:
                    kwargs["parse_mode"] = mode
                sent = None
                if photo_id:
                    kwargs["photo"] = photo_id
                    sent = await message.reply_photo(**kwargs)
                elif spec.get("use_document") and hasattr(message, "reply_document"):
                    with open(path, "rb") as f:
                        kwargs.pop("photo", None)
                        sent = await message.reply_document(document=f, **kwargs)
                else:
                    with open(path, "rb") as f:
                        kwargs["photo"] = f
                        sent = await message.reply_photo(**kwargs)
                try:
                    photos = getattr(sent, "photo", None) or []
                    fid = ""
                    if photos:
                        fid = str(getattr(photos[-1], "file_id", "") or "")
                    if not fid:
                        fid = str(getattr(getattr(sent, "document", None), "file_id", "") or "")
                    if fid:
                        FILE_ID_CACHE.set(cache_key, fid)
                except Exception:
                    pass
                return "ok", None
            except Exception as exc:
                name = type(exc).__name__
                if name == "TimedOut":
                    return "timedout", exc
                if name == "RetryAfter":
                    return "retry_after", exc
                if name == "NetworkError":
                    return "network", exc
                return "fail", exc

        outcome, err = await _once(send_path, html_cap, mode=parse_mode, mk=markup, photo_id=cached_id or "")
        if outcome == "ok":
            logger.info(
                "送圖成功 kind=%s code=%s bytes=%s",
                kind,
                code,
                os.path.getsize(send_path),
            )
            return True
        if outcome == "timedout":
            # Telegram 常已收下大圖，客戶端才 TimedOut；重送＝連出多張同卡。
            logger.warning(
                "送圖 TimedOut 視同已送達 kind=%s code=%s（不重送）",
                kind,
                code,
            )
            return True
        if outcome == "retry_after":
            sec = parse_retry_after_seconds(err)
            RATE_LIMIT_GATE.record_retry_after(sec)
            await asyncio.sleep(RATE_LIMIT_GATE.remaining_cooldown() or sec)
            outcome, err = await _once(send_path, html_cap, mode=parse_mode, mk=markup, photo_id=cached_id or "")
            if outcome in ("ok", "timedout"):
                logger.info("送圖成功(RetryAfter後) kind=%s code=%s", kind, code)
                return True
            if outcome != "fail":
                logger.error("送圖失敗 kind=%s path=%s after RetryAfter", kind, send_path)
                return False
        if outcome == "network":
            await asyncio.sleep(1.0)
            outcome, err = await _once(send_path, html_cap, mode=parse_mode, mk=markup, photo_id=cached_id or "")
            if outcome in ("ok", "timedout"):
                logger.info("送圖成功(NetworkError後) kind=%s code=%s", kind, code)
                return True
            if outcome != "fail":
                # 仍是網路層：不准再降級重送，避免已送達又多出一張。
                logger.error("送圖失敗 kind=%s path=%s after NetworkError", kind, send_path)
                return False

        # 只有明確內容／鍵盤錯誤才降級；TimedOut／Network 不准走這條。
        if caption_is_html:
            from wave_caption_html import html_to_plain

            plain = html_to_plain(caption)[:1024]
        else:
            plain = str(caption or "")[:200]
        for path, cap, mk in (
            (raw_path, plain, markup),
            (raw_path, str(code or kind or "")[:64], None),
        ):
            if not path or not os.path.exists(path):
                continue
            outcome, err = await _once(path, cap, mode=None, mk=mk)
            if outcome in ("ok", "timedout"):
                logger.info("送圖成功(降級) kind=%s code=%s", kind, code)
                return True
            if outcome in ("network", "retry_after"):
                break
        logger.error("送圖失敗 kind=%s path=%s", kind, send_path)
        return False

    async def _send_decision_card_quick(self, message, code: str, uid: str = "", *, skip_wait_msg: bool = False):
        """盤中快捷：MIS 現價 + 高低決策卡（不重跑導航／籌碼，較快）。"""
        code = str(code).strip()
        uid = uid or self._uid_from_message(message)
        hits = lookup_stocks(self.db_path, code)
        if hits and hits[0].get("close") is None:
            await self._send_card_to(message, code, uid)
            return
        is_em = self._hit_is_emerging(code, hits)
        hub = self._hub_keyboard(code, em=is_em)
        actor = self._actor_key(message, uid=uid)
        wait_msg = None
        if not skip_wait_msg:
            try:
                wait_msg = await message.reply_text(
                    self._wait_bubble(
                        "決策卡進行中", 0, now="現價", rest="出圖", fill_sec=20.0
                    ),
                    parse_mode="HTML",
                )
                self._track_lookup_fade(actor, wait_msg, "wait")
            except Exception:
                wait_msg = None
        live_rt = None
        try:
            live_rt = await asyncio.wait_for(
                asyncio.to_thread(self._prefetch_mis_quote, code, hits),
                timeout=self._lookup_quote_budget(code, hits),
            )
        except Exception:
            live_rt = None
        header_msg = None
        lookup_faded = False
        mkt_note = ""
        # 大盤結構提示改背景，不擋第一行現價
        async def _mkt_hint():
            nonlocal mkt_note
            try:
                from taiwan_market import analyze_taiwan_market

                snap = await asyncio.to_thread(analyze_taiwan_market, self.db_path, db_only=True, page_light=True)
                if snap.get("ok"):
                    fr = int(snap.get("falling_risk") or 0)
                    rp = str(snap.get("regime_plus") or "")
                    if fr >= 60 or rp in ("trend_down", "trend_up_late"):
                        hint = "大盤結構偏弱，少追。" if fr >= 60 else "多頭末端，少追。"
                        mkt_note = f"<i>⚠️ {hint}</i>\n"
                        if header_msg is not None and hasattr(header_msg, "edit_text"):
                            try:
                                header = mkt_note + await asyncio.to_thread(
                                    self._quote_header_html, code, live_rt, hits
                                )
                                await header_msg.edit_text(
                                    header, parse_mode="HTML", disable_web_page_preview=True
                                )
                            except Exception:
                                pass
            except Exception:
                pass

        hint_task = asyncio.create_task(_mkt_hint())
        try:
            header = mkt_note + await asyncio.to_thread(
                self._quote_header_html, code, live_rt, hits
            )
            header_msg = await message.reply_html(header, disable_web_page_preview=True)
            self._track_lookup_fade(actor, header_msg, "header")
        except Exception:
            logger.exception("決策卡現價列失敗 code=%s", code)
        if skip_wait_msg:
            wait_msg = None
        try:
            from wayne_navigator import NavigatorEngine, render_decision_card_png

            def _build_card():
                engine = NavigatorEngine(self.db_path)
                card = engine.get_decision_card(
                    code, lookback=20, merge_live=True, live_quote=live_rt
                )
                if isinstance(card, dict):
                    try:
                        from broker_points import attach_main_cost

                        attach_main_cost(card, self.db_path, fetch=False)
                    except Exception:
                        pass
                    card.pop("_ohlc", None)
                return card

            card = await asyncio.wait_for(asyncio.to_thread(_build_card), timeout=_CARD_BUILD_TIMEOUT)
            if card.get("error"):
                await message.reply_html(
                    f"⚠️ {html_escape(card.get('error'))}",
                    reply_markup=hub,
                    disable_web_page_preview=True,
                )
                return
            os.makedirs(self.charts_dir, exist_ok=True)
            from wayne_navigator import submit_mpl_paint

            _dcard_path = self._scratch_chart_path(self.charts_dir, code, "dcard", uid)
            card_path = await asyncio.wait_for(
                asyncio.wrap_future(
                    submit_mpl_paint(render_decision_card_png, card, _dcard_path)
                ),
                timeout=_LOOKUP_PNG_TIMEOUT,
            )
            sent = False
            if card_path and os.path.exists(card_path):
                live_note = ""
                if card.get("is_live"):
                    clock_line = str(card.get("query_clock") or "")
                    if not clock_line:
                        from decision_card_signals import format_card_query_stamp

                        _, clock_line = format_card_query_stamp(
                            is_live=True,
                            latest_date=card.get("latest_date"),
                            generated_at=card.get("generated_at"),
                            quote_source=str(card.get("quote_source") or ""),
                            listing=str(card.get("listing") or ""),
                            stock_id=str(card.get("stock_id") or code or ""),
                        )
                    live_note = f"（{clock_line}）" if clock_line else "（盤中即時）"
                with open(card_path, "rb") as f:
                    await message.reply_photo(
                        photo=f,
                        caption=_decision_card_photo_caption(card, code, live_note),
                        parse_mode="HTML",
                        reply_markup=hub,
                    )
                sent = True
                await self._dismiss_lookup_fades(actor)
                lookup_faded = True
            if not sent:
                from wayne_navigator import generate_decision_card

                html = await asyncio.to_thread(generate_decision_card, code, self.db_path)
                await message.reply_html(html, reply_markup=hub, disable_web_page_preview=True)
                await self._dismiss_lookup_fades(actor)
                lookup_faded = True
            self._remember_card(uid, code)
        except asyncio.TimeoutError:
            logger.exception("決策卡快捷逾時 code=%s", code)
            await message.reply_html(
                "決策卡產製逾時，請再按一次「決策卡」或打代號重試。",
                reply_markup=hub,
                disable_web_page_preview=True,
            )
        except Exception:
            logger.exception("決策卡快捷失敗 code=%s", code)
            await message.reply_text("決策卡失敗，請稍後再試。", reply_markup=hub)
        finally:
            if hint_task is not None and not hint_task.done():
                hint_task.cancel()
            await self._magic_dismiss(wait_msg)
            if not lookup_faded:
                await self._dismiss_lookup_fades(actor, roles={"ack", "wait"})

    async def _send_exit_dual_chart(self, message, code: str, uid: str = ""):
        """查股圖下「出場雙情勢」：頂→底→彈＋破位／反壓／買觀察地板。

        永遠不是買訊、不自動賣、不報個股段號。短逾時；失敗只回暫略，不准擋查股。
        """
        code = str(code or "").strip()
        uid = uid or self._uid_from_message(message)
        hits = lookup_stocks(self.db_path, code)
        hub = self._hub_keyboard(code, em=self._hit_is_emerging(code, hits))
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "出場雙情勢進行中",
                s,
                now="破位／反壓／獲利地板",
                rest="非買訊・不自動賣",
                fill_sec=30.0,
            ),
        )
        _ed_timeout = float(os.getenv("WAYNE_EXIT_DUAL_TIMEOUT", "40"))
        path = ""
        cap = "出場雙情勢暫略。不是買訊。"
        try:
            from exit_dual_scenario import (
                buy_watch_overlay,
                classify_exit_dual,
                format_exit_dual_caption,
                render_exit_dual_png,
                with_session_bar,
                load_daily_bars,
            )
            from wayne_navigator import submit_mpl_paint

            out = self._scratch_chart_path(self.charts_dir, code, "exitdual", uid)

            def _render():
                bars = with_session_bar(
                    self.db_path, code, load_daily_bars(self.db_path, code)
                )
                snap = classify_exit_dual(
                    self.db_path, code, bars=bars, merge_session=False
                )
                buy = buy_watch_overlay(self.db_path, code, bars=bars)
                res = render_exit_dual_png(
                    self.db_path,
                    code,
                    out,
                    snap=snap,
                    bars=bars,
                    show_buy_watch=True,
                    merge_session=False,
                )
                caption = format_exit_dual_caption(snap, buy=buy)
                return res, caption

            res, caption = await asyncio.wait_for(
                asyncio.wrap_future(submit_mpl_paint(_render)),
                timeout=max(12.0, _ed_timeout),
            )
            if isinstance(res, dict) and res.get("ok") and res.get("path"):
                path = str(res["path"])
                cap = str(caption or cap)[:900]
            else:
                path = ""
                note = ""
                if isinstance(res, dict):
                    note = str(res.get("note") or "")
                cap = f"出場雙情勢暫略｜{note or '無狀態'}。不是買訊。"
        except asyncio.TimeoutError:
            path = ""
            cap = "出場雙情勢暫略（逾時）。不是買訊。"
            logger.warning("出場雙情勢逾時 code=%s", code)
        except Exception:
            path = ""
            cap = "出場雙情勢暫略。不是買訊。"
            logger.exception("出場雙情勢失敗 code=%s", code)
        try:
            if path and self._png_looks_ok(path, min_bytes=12_000, min_w=400, min_h=350):
                send_path = self._prepare_lookup_album_photo(path, "exitdual")
                ok = await self._reply_lookup_photo(
                    message,
                    send_path,
                    caption=str(cap or "出場雙情勢（非買訊・不自動賣）")[:900],
                    markup=hub,
                    kind="exitdual",
                    code=code,
                    raw_fallback_path=path,
                )
                if not ok:
                    await message.reply_text(
                        str(cap or "出場雙情勢暫略。不是買訊。"), reply_markup=hub
                    )
            else:
                await message.reply_text(
                    str(cap or "出場雙情勢暫略。不是買訊。"), reply_markup=hub
                )
        except Exception:
            logger.exception("出場雙情勢送出失敗 code=%s", code)
            try:
                await message.reply_text("出場雙情勢暫略。不是買訊。", reply_markup=hub)
            except Exception:
                pass
        finally:
            await self._stop_plain_wait(*wait_h)

    async def _send_scenario_forecast(self, message, code: str, uid: str = ""):
        """查股圖下「情境預估」：VEGAS／下降壓／前高＋樞紐浪號／虛線(3)(4)(5)。

        永遠不是買訊。僅此子鈕可標浪情境（其他鈕仍守 §12）。短逾時；
        失敗只回暫略，不准擋查股四張／主選單（A+B+C）。
        """
        code = str(code or "").strip()
        uid = uid or self._uid_from_message(message)
        hits = lookup_stocks(self.db_path, code)
        hub = self._hub_keyboard(code, em=self._hit_is_emerging(code, hits))
        # 立刻進度文案（對 C 長沉默）
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "情境預估進行中",
                s,
                now="隧道／浪號／虛線路徑",
                rest="不保證・不是買訊",
                fill_sec=35.0,
            ),
        )
        # 短逾時：不准拖垮 Render（對 A）
        _sf_timeout = float(os.getenv("WAYNE_SCENARIO_FORECAST_TIMEOUT", "45"))
        path = ""
        cap = "情境預估暫略。不是買訊。"
        meta: dict = {}
        try:
            from wayne_navigator import NavigatorEngine, submit_mpl_paint
            from scenario_forecast_chart import render_scenario_forecast

            out = self._scratch_chart_path(self.charts_dir, code, "scenario", uid)
            # 與查股圖一二三四同源：盤中決策卡真報價疊縮圖末日 K／趨勢。
            live_rt = None
            try:
                live_rt = await asyncio.to_thread(
                    self._prefetch_mis_quote, code, hits
                )
            except Exception:
                live_rt = None

            def _build_card():
                try:
                    card = NavigatorEngine(self.db_path).get_decision_card(
                        code, lookback=20, merge_live=True, live_quote=live_rt
                    )
                    if isinstance(card, dict):
                        card.pop("_ohlc", None)
                        if card.get("error"):
                            return None
                    return card if isinstance(card, dict) else None
                except Exception:
                    return None

            # 盤中／盤後雙軌：同一次查詢只抓一份快照，文字、圖、自檢共用；結構鎖 T-1
            snap = None
            sf_notice = ""
            try:
                from intraday_dual_track import build_snapshot

                is_em_sf = self._hit_is_emerging(code, hits)
                sf_mode, snap = await asyncio.to_thread(
                    build_snapshot, code, self.db_path, emerging=is_em_sf
                )
                if sf_mode.live and snap is None:
                    from intraday_dual_track import fallback_notice

                    sf_notice = fallback_notice(self.db_path, code)
            except Exception:
                snap = None
                logger.debug("盤中快照略過 code=%s", code, exc_info=True)
            # 建卡在 paint 外：暖 memo 命中就不佔單一 paint worker（重活日少互搶）
            card = None if snap is not None else await asyncio.to_thread(_build_card)
            from scenario_forecast_chart import try_scenario_forecast_memo

            warm = None if (snap is not None or sf_notice) else try_scenario_forecast_memo(
                code, self.db_path, out, card=card
            )
            if warm and warm[0] and self._png_looks_ok(
                warm[0], min_bytes=18_000, min_w=400, min_h=400
            ):
                path, cap, meta = warm[0], warm[1], warm[2]
            else:

                def _render():
                    from portrait_chart_v2 import render_telegram_concise_chart

                    ssot_mode = "intraday" if snap is not None else "close"
                    try:
                        cpath, ccap, cmeta = render_telegram_concise_chart(
                            code,
                            db_path=self.db_path,
                            out_png=out,
                            mode=ssot_mode,
                        )
                    except Exception:
                        cpath, ccap, cmeta = "", "", {}
                    if cpath:
                        return cpath, ccap, cmeta
                    return render_scenario_forecast(
                        code, self.db_path, out, card=card, snapshot=snap, notice=sf_notice
                    )

                path, cap, meta = await asyncio.wait_for(
                    asyncio.wrap_future(submit_mpl_paint(_render)),
                    timeout=max(12.0, _sf_timeout),
                )
        except asyncio.TimeoutError:
            path = ""
            cap = "情境預估暫略（逾時）。不是買訊。"
            logger.warning("情境預估逾時 code=%s", code)
        except Exception:
            path = ""
            cap = "情境預估暫略。不是買訊。"
            logger.exception("情境預估失敗 code=%s", code)
        try:
            # 靜默落檔（按了才記；失敗不擋送圖／主選單）
            try:
                from button_silent_verify import snapshot_scenario_forecast

                snapshot_scenario_forecast(
                    self.db_path, code, meta if isinstance(meta, dict) else {}
                )
            except Exception:
                pass
            if path and self._png_looks_ok(path, min_bytes=18_000, min_w=400, min_h=400):
                send_path = self._prepare_lookup_album_photo(path, "scenario")
                cap_html = str((meta or {}).get("caption_html") or "") if isinstance(meta, dict) else ""
                from portrait_chart_v2 import (
                    guard_public_group_no_club_leak,
                    is_public_chat_type,
                    sanitize_telegram_caption,
                )

                chat = getattr(message, "chat", None)
                raw_type = getattr(chat, "type", "") if chat is not None else ""
                chat_type = raw_type if isinstance(raw_type, str) else ""
                send_cap = cap_html or str(cap or "情境預估（不保證・不是買訊）")[:900]
                send_cap = sanitize_telegram_caption(send_cap, already_html=bool(cap_html))
                send_cap = guard_public_group_no_club_leak(
                    send_cap,
                    is_public_chat=is_public_chat_type(chat_type),
                    source_tag="scenario",
                )
                ok = await self._reply_lookup_photo(
                    message,
                    send_path,
                    caption=send_cap,
                    markup=self._scenario_live_markup(hub, code),
                    kind="scenario",
                    code=code,
                    raw_fallback_path=path,
                    caption_is_html=True,
                )
                if not ok:
                    await message.reply_text(str(cap or "情境預估暫略。不是買訊。"), reply_markup=hub)
            else:
                await message.reply_text(str(cap or "情境預估暫略。不是買訊。"), reply_markup=hub)
        except Exception:
            logger.exception("情境預估送出失敗 code=%s", code)
            try:
                await message.reply_text("情境預估暫略。不是買訊。", reply_markup=hub)
            except Exception:
                pass
        finally:
            await self._stop_plain_wait(*wait_h)

    async def _send_intro_glance_to(self, message, code: str, uid: str = ""):
        """圖下「介紹圖」可點：只產／送介紹圖，不准重跑整套查股自動相簿。"""
        code = str(code or "").strip()
        uid = uid or self._uid_from_message(message)
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "介紹圖進行中", s, now="介紹圖", fill_sec=45.0
            ),
        )
        hits = lookup_stocks(self.db_path, code)
        is_em = self._hit_is_emerging(code, hits)
        hub = self._hub_keyboard(code, em=is_em)
        live_rt = await asyncio.to_thread(self._prefetch_mis_quote, code, None)
        fund_task = self._schedule_lookup_fund_ensure(code)
        try:
            from chip_tape import build_tape
            from wayne_navigator import (
                NavigatorEngine,
                render_first_glance_png,
                submit_mpl_paint,
                try_glance_memo,
            )

            def _build():
                engine = NavigatorEngine(self.db_path)
                card = engine.get_decision_card(
                    code, lookback=20, merge_live=True, live_quote=live_rt
                )
                ohlc = card.pop("_ohlc", None) if isinstance(card, dict) else None
                tape = {}
                try:
                    tape = (
                        build_tape(
                            self.db_path,
                            code,
                            merge_live=True,
                            live_quote=live_rt,
                        )
                        or {}
                    )
                except Exception:
                    tape = {}
                return card, ohlc, tape

            card, ohlc, tape = await asyncio.wait_for(
                asyncio.to_thread(_build), timeout=_CARD_BUILD_TIMEOUT
            )
            if not isinstance(card, dict) or card.get("error"):
                await message.reply_html(
                    f"⚠️ {html_escape((card or {}).get('error') or '介紹圖暫時讀不到')}",
                    reply_markup=hub,
                    disable_web_page_preview=True,
                )
                return
            self._cache_lookup_ctx(uid, code, ohlc)
            self._remember_card(uid, code)
            os.makedirs(self.charts_dir, exist_ok=True)
            glance_path = self._scratch_chart_path(
                self.charts_dir, code, "glance", uid
            )
            fund_ok = False
            if fund_task is not None:
                try:
                    await fund_task
                    fund_ok = True
                except Exception:
                    fund_ok = False
            warm = try_glance_memo(
                code,
                card,
                tape if isinstance(tape, dict) else {},
                glance_path,
                self.db_path,
                fundamentals_ready=fund_ok,
            )
            path = warm if warm and self._png_looks_ok(warm) else ""
            if not path:
                fut = submit_mpl_paint(
                    lambda: render_first_glance_png(
                        code,
                        card,
                        tape,
                        glance_path,
                        self.db_path,
                        ohlc=ohlc,
                        fundamentals_ready=fund_ok,
                    )
                )
                path = await _await_lookup_paint(
                    fut,
                    _LOOKUP_PNG_TIMEOUT,
                    path_hint=glance_path,
                    looks_ok=self._png_looks_ok,
                )
            if not path or not self._png_looks_ok(path):
                await message.reply_html(
                    "介紹圖產出失敗，請再點一次。",
                    reply_markup=hub,
                    disable_web_page_preview=True,
                )
                return
            cap = _glance_photo_caption(
                _stock_caption_name(card, code) or code, card
            )
            send_path = self._prepare_lookup_album_photo(path, "glance")
            ok = await self._reply_lookup_photo(
                message,
                send_path,
                caption=cap,
                markup=hub,
                kind="glance",
                code=code,
                raw_fallback_path=path,
            )
            if not ok:
                await message.reply_text("介紹圖送出失敗", reply_markup=hub)
        except asyncio.TimeoutError:
            logger.warning("介紹圖逾時 code=%s", code)
            try:
                await message.reply_text("介紹圖逾時，請再點一次。", reply_markup=hub)
            except Exception:
                pass
        except Exception:
            logger.exception("介紹圖送出失敗 code=%s", code)
            try:
                await message.reply_text("介紹圖暫無法出，請再點一次。", reply_markup=hub)
            except Exception:
                pass
        finally:
            await self._stop_plain_wait(*wait_h)

    async def _send_navigation_chart(self, message, code: str, uid: str = ""):
        """按需產 180 日高低導航（重用剛查過的 _ohlc，免重跑決策卡）。"""
        code = str(code or "").strip()
        uid = uid or self._uid_from_message(message)
        wait_h = await self._start_plain_wait(
            message,
            text_fn=lambda s: self._wait_bubble(
                "導航圖進行中", s, now="180日高低", fill_sec=30.0
            ),
        )
        hits = lookup_stocks(self.db_path, code)
        hub = self._hub_keyboard(code, em=self._hit_is_emerging(code, hits))
        ohlc = self._get_lookup_ohlc(uid, code)
        if ohlc is None or getattr(ohlc, "empty", True):
            from wayne_navigator import NavigatorEngine

            live_rt = await asyncio.to_thread(self._prefetch_mis_quote, code, None)

            def _reload():
                engine = NavigatorEngine(self.db_path)
                card = engine.get_decision_card(
                    code, lookback=20, merge_live=True, live_quote=live_rt
                )
                ctx = card.pop("_ohlc", None) if isinstance(card, dict) else None
                return ctx

            ohlc = await asyncio.wait_for(asyncio.to_thread(_reload), timeout=_CARD_BUILD_TIMEOUT)
            self._cache_lookup_ctx(uid, code, ohlc)
        if ohlc is None or getattr(ohlc, "empty", True):
            await self._stop_plain_wait(*wait_h)
            await message.reply_html(
                f"⚠️ {html_escape(code)} 尚無足夠日K，無法出導航圖。",
                reply_markup=hub,
                disable_web_page_preview=True,
            )
            return
        os.makedirs(self.charts_dir, exist_ok=True)
        chart_path = self._scratch_chart_path(self.charts_dir, code, "nav", uid)
        try:
            from wayne_navigator import generate_chart, submit_mpl_paint

            path = await asyncio.wait_for(
                asyncio.wrap_future(
                    submit_mpl_paint(
                        generate_chart,
                        code,
                        "",
                        self.db_path,
                        chart_path,
                        ohlc,
                        already_normalized=True,
                    )
                ),
                timeout=_CHART_RENDER_TIMEOUT,
            )
        except asyncio.TimeoutError:
            path = ""
            logger.warning("導航圖逾時 code=%s", code)
        except Exception:
            path = ""
            logger.exception("導航圖失敗 code=%s", code)
        try:
            if not path or not self._chart_png_looks_ok(path):
                await message.reply_html(
                    "導航圖產出失敗，請再打一次代號。",
                    reply_markup=hub,
                    disable_web_page_preview=True,
                )
                return
            cap = (
                "高低導航圖：實心＝當日觸發；空心＝接近。高點紫／低點綠。"
                "買點＝藍▲紅框；止穩◆＝觀察非買；橘六角「觀察」＝外資預警（還在測試・非買）。"
                "不是買訊。"
            )
            send_path = self._prepare_lookup_album_photo(path, "nav")
            ok = await self._reply_lookup_photo(
                message,
                send_path,
                caption=cap,
                markup=hub,
                kind="nav",
                code=code,
                raw_fallback_path=path,
            )
            if not ok:
                await message.reply_html(
                    "導航圖送出失敗。", reply_markup=hub, disable_web_page_preview=True
                )
        finally:
            await self._stop_plain_wait(*wait_h)

    async def _send_etf_category_pick(self, message, phrase: str, uid: str = ""):
        """分類詞還沒打完：先讓人點主動／被動／配息型，再列出成交量較大的幾檔。"""
        phrase = str(phrase or "").strip()
        if not phrase:
            await message.reply_text("請再打一次主動、被動或配息型。", reply_markup=self._keyboard())
            return
        hits = lookup_stocks(self.db_path, phrase)
        if hits_need_picker(hits):
            await message.reply_html(
                self._hits_list_html(hits),
                reply_markup=self._hits_keyboard(hits),
                disable_web_page_preview=True,
            )
            return
        if len(hits) == 1:
            await self._send_card_to(message, str(hits[0].get("stock_id") or phrase), uid)
            return
        await message.reply_text(
            "找不到這個 ETF 分類。可打主動、被動、配息型、月配、高股息。",
            reply_markup=self._keyboard(),
        )

    async def _send_card_to(self, message, code: str, uid: str = ""):
        code = str(code).strip()
        actor = self._actor_key(message, uid=uid or self._uid_from_message(message))
        lock = self._lookup_locks.setdefault(actor, asyncio.Lock())
        # 原子搶鎖：不准 locked() 後 await 再 acquire（concurrent_updates 會雙開查股）
        try:
            await asyncio.wait_for(lock.acquire(), timeout=0.05)
        except asyncio.TimeoutError:
            await message.reply_text("上一檔還在出圖，請稍候再查。")
            return
        wait_msg = None
        early_ensure = None
        early_fund = None
        try:
            # 官方量補洞跟「送進度泡泡／查代號」同時開始，第 2 張出去前能先跑完。
            early_ensure = self._schedule_lookup_vol_ensure(code)
            # 營收／季報 ensure 與 MIS／官方量重疊；介紹圖不准再同步卡 10 秒以上。
            early_fund = self._schedule_lookup_fund_ensure(code)
            try:
                wait_msg = await message.reply_text(
                    self._chart_progress_text(0, current="quote"),
                    parse_mode="HTML",
                )
                self._track_lookup_fade(actor, wait_msg, "wait")
            except Exception:
                wait_msg = None
            try:
                chat = getattr(message, "chat", None)
                if chat is not None and hasattr(chat, "send_action"):
                    await chat.send_action("typing")
            except Exception:
                pass
            hits = []
            for _attempt in range(3):
                try:
                    hits = await asyncio.to_thread(lookup_stocks, self.db_path, code)
                    break
                except Exception as exc:
                    # boot 建索引／法人回填時 SQLite 可能 locked；重試後仍失敗才丟給使用者。
                    msg = str(exc).lower()
                    locked = "locked" in msg or "busy" in msg
                    logger.warning(
                        "查股 lookup 失敗 code=%s attempt=%s locked=%s err=%s",
                        code,
                        _attempt + 1,
                        locked,
                        exc,
                    )
                    if _attempt >= 2 or not locked:
                        await self._magic_dismiss(wait_msg)
                        await message.reply_text(
                            "查詢暫時卡住（雲端剛醒或資料庫忙碌）。請先按 /start，稍後再試。",
                            reply_markup=self._keyboard(),
                        )
                        return
                    await asyncio.sleep(0.4 * (_attempt + 1))
            if hits and (
                hits[0].get("category_choice")
                or (
                    hits[0].get("category")
                    and str(hits[0].get("stock_id") or "") != code
                )
            ):
                if hits_need_picker(hits) or hits[0].get("category_choice"):
                    await self._magic_dismiss(wait_msg)
                    await message.reply_html(
                        self._hits_list_html(hits),
                        reply_markup=self._hits_keyboard(hits),
                        disable_web_page_preview=True,
                    )
                    return
            if hits and hits[0].get("close") is None:
                await self._magic_dismiss(wait_msg)
                h = hits[0]
                try:
                    from stock_links import html_stock_anchor

                    title = html_stock_anchor(h["stock_id"], h.get("stock_name") or "", self.db_path)
                except Exception:
                    title = f"{html_escape(h['stock_id'])} {html_escape(h.get('stock_name') or '')}"
                mkt_raw = (h.get("market") or "").strip().upper()
                mkt = html_escape(h.get("market") or "")
                is_em = mkt_raw in ("EM", "EMERGING", "興櫃")
                uid_em = uid or self._uid_from_message(message)
                self._remember_card(uid_em, str(h.get("stock_id") or code))
                if is_em:
                    body = self._em_no_listed_html(str(h.get("stock_id") or code), [h])
                else:
                    body = (
                        f"{title}\n這是上市櫃股票（市場 {mkt or 'TW'}），"
                        "但<strong>雲端這台機器還沒有日K資料</strong>，所以暫時不能出決策卡。"
                        "請等行情庫下載完成後再打一次代號。"
                    )
                try:
                    await message.reply_html(
                        body,
                        reply_markup=self._hub_keyboard(h["stock_id"], em=is_em),
                        disable_web_page_preview=True,
                    )
                except Exception:
                    logger.exception("無日K提示失敗 code=%s", code)
                    await message.reply_text(
                        f"{h.get('stock_id') or code} 還沒有日K，請稍後再打一次代號。"
                    )
                return
            await self._send_card_to_locked(
                message,
                code,
                uid,
                actor,
                hits,
                wait_msg=wait_msg,
                ensure_task=early_ensure,
                fund_task=early_fund,
            )
            early_ensure = None
            early_fund = None
        finally:
            if early_ensure is not None and not early_ensure.done():
                early_ensure.cancel()
            if early_fund is not None and not early_fund.done():
                early_fund.cancel()
            lock.release()

    def _schedule_lookup_vol_ensure(self, code: str, stock_name: str = ""):
        """查股一進代號就補官方量。沒有真月表就不填。回傳的 task 可給出圖接走。"""
        from vol_zone_chart import (
            ensure_official_volume_window,
            lookup_vol_ensure_days,
        )

        sid = str(code or "").strip()
        days = lookup_vol_ensure_days()
        name = str(stock_name or "").strip() or sid

        async def _run():
            if not sid:
                return {}
            try:
                return await asyncio.to_thread(
                    ensure_official_volume_window,
                    sid,
                    self.db_path,
                    days=days,
                    stock_name=name,
                )
            except Exception:
                logger.exception("查股提早 ensure 失敗 code=%s", sid)
                return {}

        return asyncio.create_task(_run())

    def _schedule_lookup_fund_ensure(self, code: str):
        """查股一進代號就補月營收／季報。與 MIS／官方量重疊；介紹圖只等結果、不重抓。"""
        from fundamentals import ensure_stock_fundamentals

        sid = str(code or "").strip()

        async def _run():
            if not sid:
                return {}
            try:
                return await asyncio.to_thread(
                    ensure_stock_fundamentals, self.db_path, sid
                )
            except Exception:
                logger.exception("查股提早 fundamentals ensure 失敗 code=%s", sid)
                return {}

        return asyncio.create_task(_run())

    async def _send_card_to_locked(
        self,
        message,
        code: str,
        uid: str,
        actor: str,
        hits: list,
        wait_msg=None,
        ensure_task=None,
        fund_task=None,
    ):
        lookup_faded = False
        sent_any = False
        gap_msg = None
        struct_prep_task = None
        vol_zone_task = None
        is_em = self._hit_is_emerging(code, hits)
        progress_stop = asyncio.Event()
        progress_task = None
        op_t0 = time.monotonic()
        # 先進度／typing，再等 MIS；不然盤中現價 1～2s 泡泡停在 0 秒像當掉。
        self._op_state_map()[actor] = {"sent": [], "current": "quote", "t0": op_t0}
        # 營收 ensure 與 MIS／官方量重疊；沒提早開就在這裡補開。
        if fund_task is None:
            fund_task = self._schedule_lookup_fund_ensure(code)
        if wait_msg is None:
            try:
                wait_msg = await message.reply_text(
                    self._chart_progress_text(0, current="quote"),
                    parse_mode="HTML",
                )
                self._track_lookup_fade(actor, wait_msg, "wait")
            except Exception:
                wait_msg = None
        try:
            chat = getattr(message, "chat", None)
            if chat is not None and hasattr(chat, "send_action"):
                await chat.send_action("typing")
        except Exception:
            pass

        async def _progress_tick():
            # 硬上限：逾時不准 silently dismiss 當成功（#721 後仍見 LOADING 消了第 4 張沒到）。
            # 改寫成「逾時仍在出圖」並繼續 tick；真正收泡泡只在 finally 有結果或明確錯誤之後。
            max_elapsed = float(getattr(self, "_WAIT_MAX_ELAPSED_S", 120.0) or 120.0)
            while not progress_stop.is_set():
                if wait_msg is None:
                    break
                st = self._op_state_map().get(actor) or {}
                elapsed = int(time.monotonic() - op_t0)
                overtime = elapsed >= max_elapsed
                await self._safe_edit_text(
                    wait_msg,
                    self._chart_progress_text(
                        elapsed,
                        sent=st.get("sent") or [],
                        current=str(st.get("current") or ""),
                        overtime=overtime,
                    ),
                    parse_mode="HTML",
                )
                try:
                    chat = getattr(message, "chat", None)
                    if chat is not None and hasattr(chat, "send_action"):
                        await asyncio.wait_for(chat.send_action("typing"), timeout=1.0)
                except Exception:
                    pass
                tick_gap = 5.0 if overtime else 1.0
                try:
                    await asyncio.wait_for(progress_stop.wait(), timeout=tick_gap)
                    break
                except asyncio.TimeoutError:
                    continue

        if wait_msg is not None:
            progress_task = asyncio.create_task(_progress_tick())

        news_stats = None
        live_rt = None

        async def _fetch_news():
            try:
                from stock_news import fetch_stock_news_stats

                name0 = ""
                if hits:
                    name0 = str(hits[0].get("stock_name") or "")
                return await asyncio.wait_for(
                    asyncio.to_thread(
                        fetch_stock_news_stats, self.db_path, code, name0
                    ),
                    timeout=5.0,
                )
            except Exception:
                return None

        async def _fetch_mis():
            # 興櫃也抓現價（櫃買當日行情表／Yahoo .TWO）；不准再用上市櫃 MIS 空結果略過。
            # 興櫃預算見 _LOOKUP_EMERGING_QUOTE_TIMEOUT，不准跟上市櫃 2 秒一起砍。
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(self._prefetch_mis_quote, code, hits),
                    timeout=(
                        _LOOKUP_EMERGING_QUOTE_TIMEOUT
                        if is_em
                        else _LOOKUP_MIS_TIMEOUT
                    ),
                )
            except Exception:
                return None

        news_task = asyncio.create_task(_fetch_news())
        # 官方量：進查股就補（_send_card_to 已先開）。結構只等這份真柱，不等大量區選窗。
        # 不准造假量。大量區 prepare 在旁邊跑，不擋住第 3 張。
        from vol_zone_chart import (
            ensure_official_volume_window,
            lookup_vol_ensure_days,
        )

        _vol_ensure_name = ""
        if hits:
            _vol_ensure_name = str(hits[0].get("stock_name") or "").strip()
        _vol_ensure_days = lookup_vol_ensure_days()
        t_ensure0 = time.monotonic()
        _struct_phase = {"phase": "volfill"}
        _gap_box = {"msg": None}

        if ensure_task is None:

            async def _run_vol_ensure():
                """paint 外補官方量；例外吞掉後仍回空 dict。"""
                try:
                    return await asyncio.to_thread(
                        ensure_official_volume_window,
                        code,
                        self.db_path,
                        days=_vol_ensure_days,
                        stock_name=_vol_ensure_name or code,
                    )
                except Exception:
                    logger.exception("查股提早 ensure 失敗 code=%s", code)
                    return {}

            ensure_task = asyncio.create_task(_run_vol_ensure())

        async def _await_vol_ensure(*, label: str = "struct") -> None:
            """補官方量在 paint 外等完；不准造假量／挖洞。"""
            await ensure_task
            logger.info(
                "查股階段 vol_ensure done %.1fs code=%s label=%s",
                time.monotonic() - t_ensure0,
                code,
                label,
            )

        async def _set_struct_phase(phase: str) -> None:
            _struct_phase["phase"] = phase
            msg = _gap_box.get("msg")
            if msg is None:
                return

            async def _edit() -> None:
                try:
                    await msg.edit_text(self._struct_gap_line(phase))
                except Exception:
                    pass

            asyncio.create_task(_edit())

        async def _run_struct_bars():
            """ensure 完就整理官方柱，給第 3 張。不跑除權息補抓、不選大量區。"""
            stats: dict = {}
            try:
                await _await_vol_ensure(label="struct_bars")
                if ensure_task.done() and not ensure_task.cancelled():
                    got = ensure_task.result()
                    if isinstance(got, dict):
                        stats = got
            except asyncio.CancelledError:
                return None
            except Exception:
                logger.exception("查股結構等官方量失敗 code=%s", code)
                stats = {}
            await _set_struct_phase("bars")
            from vol_zone_chart import prepare_lookup_structure_bars

            try:
                return await asyncio.to_thread(
                    prepare_lookup_structure_bars,
                    code,
                    _vol_ensure_name or code,
                    self.db_path,
                    vol_ensure=stats,
                )
            except Exception:
                logger.exception("查股結構柱失敗 code=%s", code)
                return None

        async def _run_vol_zone_prep():
            """第 4 張的選區／除權息。跟結構出圖平行，不准擋第 3 張。"""
            if struct_prep_task is None:
                return None
            try:
                bars_pack = await struct_prep_task
            except asyncio.CancelledError:
                return None
            except Exception:
                logger.exception("查股大量區等結構柱失敗 code=%s", code)
                return None
            if not isinstance(bars_pack, dict) or bars_pack.get("work") is None:
                return None
            from vol_zone_chart import prepare_volume_zone

            try:
                return await asyncio.to_thread(
                    prepare_volume_zone,
                    code,
                    _vol_ensure_name or code,
                    self.db_path,
                    preloaded_work=bars_pack.get("work"),
                    known_ensure=bars_pack.get("vol_ensure") or {},
                )
            except Exception:
                logger.exception("查股大量區 prepare 失敗 code=%s", code)
                return None

        # 1c-2g：建卡（讀高低卡）當下不准疊結構／大量區 prepare——會跟
        # get_decision_card 搶記憶體把行程 OOM→502。ensure 仍與 MIS 並行。
        # 卡建完再開 prepare，與高低卡 paint 重疊即可。
        live_rt = await _fetch_mis()
        st0 = self._op_state_map().setdefault(actor, {"sent": [], "current": "table", "t0": op_t0})
        st0["current"] = "table"

        def _news_ready():
            if not news_task.done():
                return None
            try:
                return news_task.result()
            except Exception:
                return None

        news_stats = _news_ready()
        hub = self._hub_keyboard(code, em=is_em, news=news_stats)

        async def send_photo(path, caption, markup=None, *, kind: str = ""):
            nonlocal sent_any, lookup_faded
            min_h = 900 if kind == "chart" else 500
            if not self._png_looks_ok(path, min_h=min_h):
                logger.warning(
                    "略過殘缺圖 kind=%s code=%s size=%s",
                    kind,
                    code,
                    os.path.getsize(path) if path and os.path.exists(path) else 0,
                )
                return False
            send_path = path
            low = str(path).lower()
            if not low.endswith((".jpg", ".jpeg")):
                # 查股直出 JPEG、副檔名仍可能 .png：魔術字已是 JPEG 就不再 prepare。
                is_jpeg = False
                try:
                    with open(path, "rb") as fh:
                        is_jpeg = fh.read(3) == b"\xff\xd8\xff"
                except OSError:
                    is_jpeg = False
                if not is_jpeg:
                    send_path = self._prepare_lookup_album_photo(path, kind)
            ok = await self._reply_lookup_photo(
                message,
                send_path,
                caption=caption,
                markup=markup,
                kind=kind,
                code=code,
                raw_fallback_path=path,
            )
            if ok:
                sent_any = True
                if not lookup_faded:
                    lookup_faded = True
                    await self._dismiss_lookup_fades(actor, roles={"ack", "header"})
            return ok

        hub_on = False

        async def _reply_visible(text, *, html=False, markup=None) -> bool:
            nonlocal sent_any
            attempts = ((html, markup), (html, None), (False, None))
            for use_html, mk in attempts:
                try:
                    if use_html:
                        await message.reply_html(
                            text, reply_markup=mk, disable_web_page_preview=True
                        )
                    else:
                        await message.reply_text(str(text)[:3500], reply_markup=mk)
                    sent_any = True
                    return True
                except Exception:
                    continue
            try:
                await message.reply_text(f"{code} 查詢結果送不出，請再打一次代號。")
                sent_any = True
                return True
            except Exception:
                logger.exception("查股可見回覆失敗 code=%s", code)
                return False

        async def _clear_wait() -> None:
            nonlocal wait_msg
            if wait_msg is not None:
                await self._magic_dismiss(wait_msg)
                wait_msg = None

        try:
            from chip_tape import build_tape
            from wayne_navigator import (
                NavigatorEngine,
                render_decision_card_png,
                render_first_glance_png,
            )
            def _build_card():
                engine = NavigatorEngine(self.db_path)
                card = engine.get_decision_card(
                    code, lookback=20, merge_live=True, live_quote=live_rt
                )
                if isinstance(card, dict):
                    try:
                        from broker_points import attach_main_cost

                        attach_main_cost(card, self.db_path, fetch=False)
                    except Exception:
                        pass
                    if news_stats and news_stats.get("label"):
                        card["news_label"] = str(news_stats.get("label") or "")
                ohlc = card.pop("_ohlc", None) if isinstance(card, dict) else None
                return card, ohlc

            def _build_tape():
                try:
                    return build_tape(
                        self.db_path,
                        code,
                        merge_live=True,
                        live_quote=live_rt,
                    ) or {}
                except Exception:
                    return {}

            tape_task = asyncio.create_task(asyncio.to_thread(_build_tape))
            t0 = time.monotonic()
            card, ohlc = await asyncio.wait_for(
                asyncio.to_thread(_build_card), timeout=_CARD_BUILD_TIMEOUT
            )
            logger.info("看這檔 card %.1fs code=%s", time.monotonic() - t0, code)
            if card.get("error"):
                tape_task.cancel()
                ensure_task.cancel()
                if struct_prep_task is not None:
                    struct_prep_task.cancel()
                if vol_zone_task is not None:
                    vol_zone_task.cancel()
                await _reply_visible(
                    f"⚠️ {html_escape(card.get('error'))}",
                    html=True,
                    markup=hub,
                )
                return
            # 卡已在手：這才開結構／大量區 prepare（與後續 paint 重疊）
            if struct_prep_task is None:
                struct_prep_task = asyncio.create_task(_run_struct_bars())
            if vol_zone_task is None:
                vol_zone_task = asyncio.create_task(_run_vol_zone_prep())
            os.makedirs(self.charts_dir, exist_ok=True)
            uid_key = uid or self._uid_from_message(message)
            try:
                from portrait_chart_v2 import render_telegram_concise_chart
                from wayne_navigator import submit_mpl_paint

                ssot_out = self._scratch_chart_path(self.charts_dir, code, "ssot5a", uid_key)

                def _paint_ssot():
                    return render_telegram_concise_chart(
                        code, db_path=self.db_path, out_png=ssot_out, mode="close"
                    )

                ssot_path, ssot_cap, _ssot_meta = await asyncio.wait_for(
                    asyncio.wrap_future(submit_mpl_paint(_paint_ssot)),
                    timeout=20.0,
                )
                if ssot_path:
                    await send_photo(ssot_path, (ssot_cap or "精簡單圖")[:1024], markup=hub, kind="ssot")
                    hub_on = True
            except Exception:
                logger.debug("統一精簡單圖略過 code=%s", code, exc_info=True)
            glance_path = self._scratch_chart_path(self.charts_dir, code, "glance", uid_key)
            card_path_f = self._scratch_chart_path(self.charts_dir, code, "card", uid_key)
            ohlc = ohlc if ohlc is not None else card.get("_ohlc")
            if isinstance(card, dict):
                card.pop("_ohlc", None)
            self._cache_lookup_ctx(uid_key, code, ohlc)

            # 下行／出場提醒：不需報持股；常查股就看得到。不准發明下跌機率％。
            try:
                from lookup_risk_face import build_lookup_risk_html

                risk_html = build_lookup_risk_html(
                    self.db_path, card if isinstance(card, dict) else None, code=code
                )
            except Exception:
                logger.exception("查股風險臉失敗 code=%s", code)
                risk_html = ""
            if risk_html:
                await _reply_visible(risk_html, html=True)

            ns = _news_ready()
            if ns is not None:
                news_stats = ns
                hub = self._hub_keyboard(code, em=is_em, news=news_stats)
            glance_cap = ""
            card_cap = _stock_caption_name(card, code)
            try:
                from sanchi_clocks import append_sanchi_to_caption

                card_cap = append_sanchi_to_caption(card_cap, card)
            except Exception:
                pass
            struct_path_f = self._scratch_chart_path(self.charts_dir, code, "struct", uid_key)
            vol_path_f = self._scratch_chart_path(self.charts_dir, code, "vol", uid_key)
            intrad_path_f = self._scratch_chart_path(
                self.charts_dir, code, "intraday", uid_key
            )
            struct_face = [
                "結構圖（非買訊）　買點只認藍▲紅框　止穩◆＝觀察　橘六角觀察＝外資預警（還在測試・非買）"
            ]
            vol_face = ["大量撐壓圖。"]
            intrad_face = ["當天走勢（開→收・非買訊）"]

            # 結構 paint 閉包吃預先 prepare 的 pack（由 _struct_item 填入）
            _struct_pack_box: list = [None]
            _vol_pack_box: list = [None]
            # 第 5 張分時：paint 外預抓，與 1–4 張重疊（興櫃拉網常 >10s，不准占 worker）
            _intrad_prep_box: list = [None]

            async def _run_intraday_prep():
                from intraday_open_close_chart import prepare_lookup_intraday_series

                asof = ""
                if isinstance(card, dict):
                    asof = str(
                        card.get("latest_date") or card.get("as_of") or ""
                    ).replace("-", "")[:8]
                try:
                    return await asyncio.to_thread(
                        prepare_lookup_intraday_series,
                        code,
                        _stock_caption_name(card, code),
                        self.db_path,
                        card=card if isinstance(card, dict) else None,
                        hits=hits,
                        asof_ymd=asof or None,
                        # 盤中常尚無今日日收列（6442）；prep 就要帶 live，不准等 paint 才發現 official-miss
                        live_quote=live_rt if isinstance(live_rt, dict) else None,
                    )
                except Exception:
                    logger.exception("查股當天走勢 prep 失敗 code=%s", code)
                    return None, "", ""

            intrad_prep_task = asyncio.create_task(_run_intraday_prep())

            def _render_struct():
                from three_in_one_chart import render_lookup_structure_result

                path, cap = render_lookup_structure_result(
                    code,
                    _stock_caption_name(card, code),
                    self.db_path,
                    struct_path_f,
                    card=card,
                    pack=_struct_pack_box[0],
                    live_quote=live_rt if isinstance(live_rt, dict) else None,
                )
                if cap:
                    struct_face[0] = cap
                return path

            def _render_vol():
                from vol_zone_chart import render_lookup_vol_result

                # 選區只吃官方原柱；縮圖末日 K／量可疊決策卡盤中真報價（與圖一二同源）。
                # 預先 prepare 的 pack 在 paint 外完成，畫布不再重抓月表。
                zone_pack = _vol_pack_box[0]
                if isinstance(zone_pack, dict):
                    zone_pack = dict(zone_pack)
                    zone_pack["out"] = vol_path_f
                else:
                    zone_pack = None
                path, cap = render_lookup_vol_result(
                    code,
                    _stock_caption_name(card, code),
                    self.db_path,
                    vol_path_f,
                    card=card,
                    pack=zone_pack,
                )
                if cap:
                    vol_face[0] = cap
                return path

            def _render_intraday():
                from intraday_open_close_chart import render_lookup_intraday_result

                # 跟前四張同一交易日：優先吃高低卡 latest_date／as_of
                asof = ""
                if isinstance(card, dict):
                    asof = str(
                        card.get("latest_date") or card.get("as_of") or ""
                    ).replace("-", "")[:8]
                prep = _intrad_prep_box[0]
                series = ymd_p = mkt_p = None
                if isinstance(prep, tuple) and len(prep) >= 3:
                    series, ymd_p, mkt_p = prep[0], prep[1], prep[2]
                path, cap = render_lookup_intraday_result(
                    code,
                    _stock_caption_name(card, code),
                    self.db_path,
                    intrad_path_f,
                    card=card if isinstance(card, dict) else None,
                    hits=hits,
                    live_quote=live_rt if isinstance(live_rt, dict) else None,
                    asof_ymd=asof or None,
                    series=series,
                    series_ymd=ymd_p or None,
                    series_market=mkt_p or None,
                )
                if cap:
                    intrad_face[0] = cap
                return path or ""

            kind_labels = {
                "glance": "介紹圖",
                "card": "高低溫度卡",
                "struct": "結構圖",
                "vol": "大量撐壓圖",
                "intraday": "當天走勢圖",
            }
            render_plan_kinds = ("card", "struct", "vol", "intraday")
            sent_kinds: list[str] = []
            ready_items: list = []
            # LAB-ONLY 五張掛鉤編排（預設關）：W3 起漲買／相對高點賣；phone_sync=blocked
            # 真畫在 wayne_navigator／vol_zone／biaoke／intraday 的 _maybe_lab_lookup_marks
            # 見 docs/expert_notes/飆客/decade_lab/phone_lookup_mark_hook_map.md
            try:
                from scripts.decade_lab_lookup_mark_flags import lab_marks_allowed

                if lab_marks_allowed():
                    # 過閘後才准在各 paint 路徑開 glyph；此處不改預設畫面
                    pass
            except Exception:
                pass

            from wayne_navigator import submit_mpl_paint

            def _looks_ok_for_kind(kind: str, path: str) -> bool:
                # 當天走勢＝橫式（對齊大盤 landscape）；不准用直式 min_h=900 整張丟掉。
                if kind == "intraday":
                    return self._market_landscape_chart_ok(path)
                if kind in ("chart", "struct", "vol", "three"):
                    return self._chart_png_looks_ok(path)
                return self._png_looks_ok(path)

            async def _render_one(kind, fn, timeout_s, *, path_hint: str = "") -> str:
                attempts = 2
                path = ""
                for attempt in range(attempts):
                    try:
                        # 單一 paint worker：雙人同時查／壓撐並行時不准互踩 FreeType
                        # 排隊時間不准算進逾時（見 _await_lookup_paint）
                        fut = submit_mpl_paint(fn)
                        path = await _await_lookup_paint(
                            fut,
                            timeout_s,
                            path_hint=path_hint,
                            looks_ok=lambda p, k=kind: _looks_ok_for_kind(k, p),
                        )
                    except asyncio.TimeoutError:
                        logger.warning("看這檔 %s 逾時 code=%s attempt=%s", kind, code, attempt + 1)
                        if path_hint and _looks_ok_for_kind(kind, path_hint):
                            return path_hint
                        return ""
                    except Exception:
                        logger.exception("看這檔 %s 產圖失敗 code=%s", kind, code)
                        return ""
                    if not _looks_ok_for_kind(kind, path):
                        logger.warning(
                            "殘缺圖重試 kind=%s code=%s attempt=%s size=%s",
                            kind,
                            code,
                            attempt + 1,
                            os.path.getsize(path) if path and os.path.exists(path) else 0,
                        )
                        path = ""
                        continue
                    return path
                return path

            async def _render_ready(kind, fn, timeout_s, caption, markup):
                png = await _render_one(kind, fn, timeout_s)
                if not png:
                    return None
                return (kind, png, caption, markup)

            st = self._op_state_map().setdefault(actor, {"sent": [], "current": "card"})
            st["current"] = "card"
            st["sent"] = []
            logger.info("查股階段 current=card sent=[] code=%s", code)

            async def _bump_progress(current: str) -> None:
                """階段一切換就改 LOADING；不准等下一秒 tick 才動（高低卡已出時尤甚）。"""
                st_b = self._op_state_map().setdefault(
                    actor, {"sent": list(sent_kinds), "current": current, "t0": op_t0}
                )
                st_b["current"] = current
                st_b["sent"] = list(sent_kinds)
                if wait_msg is None:
                    return
                elapsed = int(time.monotonic() - op_t0)
                max_el = float(getattr(self, "_WAIT_MAX_ELAPSED_S", 120.0) or 120.0)
                await self._safe_edit_text(
                    wait_msg,
                    self._chart_progress_text(
                        elapsed,
                        sent=st_b.get("sent") or [],
                        current=current,
                        overtime=elapsed >= max_el,
                    ),
                    parse_mode="HTML",
                )

            # 高低卡不需 tape：卡建完立刻開渲，跟抓 tape 重疊。
            # 官方量窗 ensure：進查股就與 MIS／建卡並行（見上方 ensure_task）；結構 prepare 在 paint 外。
            # 順序鎖死：旗艦卡 → 高低溫度卡 → 結構圖 → 大量撐壓圖 → 當天走勢。一次一張、好了就送。
            # 介紹圖改圖下可點（不進自動相簿；要舊行為設 WAYNE_LOOKUP_AUTO_GLANCE=1）。
            # 完整圖下鈕只掛最後一張當天走勢；中間張不附鍵盤。
            card_queued = asyncio.Event()
            glance_queued = asyncio.Event()
            struct_queued = asyncio.Event()  # 結構已進 paint／memo；大量區不准搶在結構前
            vol_queued = asyncio.Event()

            # 卡建完後名稱可能比 hits 準；只更新字串，不准重開 ensure（已在跑／memo）。
            _vol_ensure_name = _stock_caption_name(card, code) or _vol_ensure_name

            async def _card_item():
                """先 submit 再放行結構排隊；await 完才回傳要送的高低卡。

                同人連查同指紋：短 TTL memo 命中就複製，不佔 paint 佇列。
                排隊時間不准算進逾時；逾時後若 card_path_f 已寫完仍送，不准默默丟第 1 張。
                """
                from wayne_navigator import try_decision_card_memo

                warm = try_decision_card_memo(card, card_path_f)
                if warm and self._png_looks_ok(warm):
                    card_queued.set()
                    return ("card", warm, card_cap, None)
                attempts = 2
                path = ""
                for attempt in range(attempts):
                    try:
                        fut = submit_mpl_paint(
                            lambda: render_decision_card_png(card, card_path_f)
                        )
                        card_queued.set()
                        path = await _await_lookup_paint(
                            fut,
                            _LOOKUP_PNG_TIMEOUT,
                            path_hint=card_path_f,
                            looks_ok=self._png_looks_ok,
                        )
                    except asyncio.TimeoutError:
                        card_queued.set()
                        logger.warning(
                            "看這檔 card 逾時 code=%s attempt=%s", code, attempt + 1
                        )
                        if self._png_looks_ok(card_path_f):
                            return ("card", card_path_f, card_cap, None)
                        return None
                    except Exception:
                        card_queued.set()
                        logger.exception("看這檔 card 產圖失敗 code=%s", code)
                        return None
                    if not self._png_looks_ok(path):
                        logger.warning(
                            "殘缺圖重試 kind=card code=%s attempt=%s size=%s",
                            code,
                            attempt + 1,
                            os.path.getsize(path) if path and os.path.exists(path) else 0,
                        )
                        path = ""
                        continue
                    return ("card", path, card_cap, None)
                return None

            async def _await_fund_ensure() -> bool:
                """paint／memo 前等營收 ensure；失敗仍放行（介紹可畫舊指紋）。"""
                if fund_task is None:
                    return False
                t0 = time.monotonic()
                try:
                    await fund_task
                    logger.info(
                        "查股階段 fund_ensure done %.1fs code=%s",
                        time.monotonic() - t0,
                        code,
                    )
                    return True
                except asyncio.CancelledError:
                    return False
                except Exception:
                    logger.exception("查股 fund_ensure await 失敗 code=%s", code)
                    return False

            async def _glance_item():
                """僅 WAYNE_LOOKUP_AUTO_GLANCE=1 或圖下可點路徑會用。

                同人連查同指紋：短 TTL memo 命中就複製，不佔 paint 佇列。
                排隊時間不准算進逾時；逾時後若 glance_path 已寫完仍送。
                營收 ensure 已在進查股時與 MIS 重疊；這裡只等結果，不准再同步重抓。
                """
                from wayne_navigator import try_glance_memo

                fund_ok = await _await_fund_ensure()
                warm = try_glance_memo(
                    code,
                    card,
                    tape if isinstance(tape, dict) else {},
                    glance_path,
                    self.db_path,
                    fundamentals_ready=fund_ok,
                )
                if warm and self._png_looks_ok(warm):
                    glance_queued.set()
                    return ("glance", warm, glance_cap, None)
                attempts = 2
                path = ""
                for attempt in range(attempts):
                    try:
                        fut = submit_mpl_paint(
                            lambda: render_first_glance_png(
                                code,
                                card,
                                tape,
                                glance_path,
                                self.db_path,
                                ohlc=ohlc,
                                fundamentals_ready=fund_ok,
                            )
                        )
                        glance_queued.set()
                        path = await _await_lookup_paint(
                            fut,
                            _LOOKUP_PNG_TIMEOUT,
                            path_hint=glance_path,
                            looks_ok=self._png_looks_ok,
                        )
                    except asyncio.TimeoutError:
                        glance_queued.set()
                        logger.warning(
                            "看這檔 glance 逾時 code=%s attempt=%s", code, attempt + 1
                        )
                        if self._png_looks_ok(glance_path):
                            return ("glance", glance_path, glance_cap, None)
                        return None
                    except Exception:
                        glance_queued.set()
                        logger.exception("看這檔 glance 產圖失敗 code=%s", code)
                        return None
                    if not self._png_looks_ok(path):
                        logger.warning(
                            "殘缺圖重試 kind=glance code=%s attempt=%s size=%s",
                            code,
                            attempt + 1,
                            os.path.getsize(path) if path and os.path.exists(path) else 0,
                        )
                        path = ""
                        continue
                    return ("glance", path, glance_cap, None)
                return None

            async def _struct_item():
                # 官方柱與卡重疊；paint 前等 glance_queued（自動略介紹時一開始就 set）。
                # 同指紋短 TTL：memo 命中不佔 paint／Agg（與卡／大量區同規）。
                try:
                    try:
                        await asyncio.wait_for(
                            glance_queued.wait(), timeout=_LOOKUP_PNG_TIMEOUT
                        )
                    except asyncio.TimeoutError:
                        glance_queued.set()
                    try:
                        _struct_pack_box[0] = await struct_prep_task
                    except asyncio.CancelledError:
                        _struct_pack_box[0] = None
                    except Exception:
                        logger.exception("查股結構 prep await 失敗 code=%s", code)
                        _struct_pack_box[0] = None
                    from three_in_one_chart import try_lookup_structure_memo

                    warm_path, warm_cap = try_lookup_structure_memo(
                        code,
                        _stock_caption_name(card, code),
                        self.db_path,
                        struct_path_f,
                        card=card,
                        pack=_struct_pack_box[0],
                        live_quote=live_rt if isinstance(live_rt, dict) else None,
                    )
                    if warm_path and self._chart_png_looks_ok(warm_path):
                        if warm_cap:
                            struct_face[0] = warm_cap
                        return (
                            "struct",
                            warm_path,
                            struct_face[0] if struct_face and struct_face[0] else "結構圖（非買訊）",
                            None,
                        )
                    await _set_struct_phase("paint")
                    png = await _render_one(
                        "struct",
                        _render_struct,
                        _LOOKUP_PNG_TIMEOUT,
                        path_hint=struct_path_f,
                    )
                    cap = struct_face[0] if struct_face and struct_face[0] else "結構圖（非買訊）"
                    if not png:
                        return None
                    return ("struct", png, cap, None)
                finally:
                    # 放行大量區 paint（失敗也要放，不准卡死第 4／5 張）
                    struct_queued.set()

            async def _vol_item():
                # prep 可與介紹重疊；paint 必須等結構已進佇列／memo，不准搶掉介紹／結構。
                # 同指紋短 TTL：memo 命中不佔 paint 佇列（現價指紋變了會 miss）。
                try:
                    try:
                        await asyncio.wait_for(
                            struct_queued.wait(), timeout=_LOOKUP_PNG_TIMEOUT
                        )
                    except asyncio.TimeoutError:
                        struct_queued.set()
                    try:
                        _vol_pack_box[0] = await vol_zone_task
                    except asyncio.CancelledError:
                        _vol_pack_box[0] = None
                    except Exception:
                        logger.exception("查股大量區 prep await 失敗 code=%s", code)
                        _vol_pack_box[0] = None
                    from vol_zone_chart import try_lookup_vol_memo

                    zone_pack = _vol_pack_box[0]
                    if isinstance(zone_pack, dict):
                        zone_pack = dict(zone_pack)
                        zone_pack["out"] = vol_path_f
                        warm = try_lookup_vol_memo(
                            zone_pack,
                            vol_path_f,
                            card=card,
                            with_nav_signals=True,
                            lookup_portrait=False,
                            with_parallel_channel=True,
                            with_ma5_ma10=True,
                            db_path=self.db_path,
                        )
                        if warm and warm[0] and self._chart_png_looks_ok(warm[0]):
                            if warm[1]:
                                vol_face[0] = warm[1]
                            return ("vol", warm[0], vol_face[0], None)
                    png = await _render_one(
                        "vol", _render_vol, _LOOKUP_PNG_TIMEOUT, path_hint=vol_path_f
                    )
                    cap = vol_face[0] if vol_face and vol_face[0] else "大量撐壓圖。"
                    if not png:
                        return None
                    return ("vol", png, cap, None)
                finally:
                    # 放行第 5 張排隊（失敗／取消也要放，不准卡死）
                    vol_queued.set()

            async def _intraday_item():
                """第 5 張：等第 4 張已進 paint／memo，再串行渲當天走勢；失敗略過不准擋 1–4。

                分時抓取已在 paint 外與 1–4 重疊；這裡只等 prep＋paint。
                """
                try:
                    await asyncio.wait_for(
                        vol_queued.wait(), timeout=_LOOKUP_PNG_TIMEOUT
                    )
                except asyncio.TimeoutError:
                    vol_queued.set()
                try:
                    _intrad_prep_box[0] = await intrad_prep_task
                except asyncio.CancelledError:
                    _intrad_prep_box[0] = None
                except Exception:
                    logger.exception("查股當天走勢 prep await 失敗 code=%s", code)
                    _intrad_prep_box[0] = None
                png = await _render_one(
                    "intraday",
                    _render_intraday,
                    _LOOKUP_PNG_TIMEOUT,
                    path_hint=intrad_path_f,
                )
                if not png:
                    return None
                cap = (
                    intrad_face[0]
                    if intrad_face and intrad_face[0]
                    else "當天走勢（開→收・非買訊）"
                )
                return ("intraday", png, cap, None)

            flag_path_f = self._scratch_chart_path(self.charts_dir, code, "flagship", uid_key)

            async def _flagship_item():
                """第 1 張旗艦卡：chromium 渲，不佔 mpl paint worker；失敗／逾時略過不擋後面。"""
                from cross_card_risk import build_cross_card_risk_state
                from lookup_flagship_card_html import render_flagship_png

                c = card if isinstance(card, dict) else {}
                risk_state = build_cross_card_risk_state(
                    c,
                    exit_snap=c.get("exit_snap") if isinstance(c.get("exit_snap"), dict) else None,
                    scenario_audit=(
                        c.get("scenario_audit") if isinstance(c.get("scenario_audit"), dict) else None
                    ),
                )
                asof = str(c.get("latest_date") or c.get("as_of") or "").replace("-", "")[:8]
                t0f = time.monotonic()
                try:
                    path = await asyncio.wait_for(
                        asyncio.to_thread(
                            render_flagship_png,
                            code,
                            flag_path_f,
                            db_path=self.db_path,
                            as_of=asof or None,
                            live_close=c.get("close"),
                            live_pct=c.get("change_pct"),
                            card_risk=risk_state,
                        ),
                        timeout=_LOOKUP_FLAGSHIP_TIMEOUT,
                    )
                except Exception as exc:
                    logger.warning("查股旗艦卡略過 code=%s err=%r", code, exc)
                    return None
                logger.info("查股旗艦卡 %.1fs code=%s", time.monotonic() - t0f, code)
                if not self._png_looks_ok(path):
                    return None
                return ("flagship", path, "", None)

            flag_task = (
                asyncio.create_task(_flagship_item())
                if _lookup_flagship_enabled(code)
                else None
            )
            card_render_task = asyncio.create_task(_card_item())
            try:
                tape = await tape_task
            except Exception:
                tape = {}
            if not isinstance(tape, dict):
                tape = {}

            # 等高低卡進 queue 再放行結構（Event；不准只靠 sleep(0) 賭排程）
            try:
                await asyncio.wait_for(card_queued.wait(), timeout=_LOOKUP_PNG_TIMEOUT)
            except asyncio.TimeoutError:
                card_queued.set()
            glance_task = None
            if _lookup_auto_glance_enabled():
                # 舊路徑：介紹仍自動 paint／送（測試／緊急回退）
                glance_task = asyncio.create_task(_glance_item())
            else:
                # 預設：介紹改圖下可點；立刻放行結構，不准空佔 paint worker
                glance_queued.set()
            # 結構提早跑 ensure（已在 ensure_task）；paint 等 glance_queued
            struct_task = asyncio.create_task(_struct_item())
            # 大量區 prep 可重疊；paint 等 struct_queued（不准搶結構 worker）
            vol_task = asyncio.create_task(_vol_item())
            # 當天走勢等 vol_queued（paint 進佇列／memo）後再開，不准搶大量區 worker
            intrad_task = asyncio.create_task(_intraday_item())
            async def _prep_for_send(path: str, kind: str) -> str:
                """JPEG 魔術字＋容量合格直接送；真 PNG 才 to_thread 轉碼。"""
                if not path or not os.path.isfile(path):
                    return path
                try:
                    with open(path, "rb") as fh:
                        is_jpeg = fh.read(3) == b"\xff\xd8\xff"
                    sz = os.path.getsize(path)
                except OSError:
                    is_jpeg = False
                    sz = 0
                if is_jpeg and 0 < sz <= _LOOKUP_TG_MAX_BYTES - 64:
                    return path
                return await asyncio.to_thread(
                    self._prepare_lookup_album_photo, path, kind
                )

            async def _send_kind_item(item, *, hub_mk=None, retry_label: str = "") -> bool:
                """送一張；失敗再試一次。不准高低卡／介紹 silently 略過。"""
                nonlocal sent_any
                if not item:
                    return False
                kind, path, caption, _mk = item
                prep = await _prep_for_send(path, kind)
                ok = await send_photo(prep or path, caption, hub_mk, kind=kind)
                if ok:
                    sent_any = True
                    if kind not in sent_kinds:
                        sent_kinds.append(kind)
                    ready_items.append(item)
                    return True
                logger.warning(
                    "查股%s送出失敗，重試 code=%s kind=%s",
                    retry_label or kind,
                    code,
                    kind,
                )
                ok2 = await send_photo(prep or path, caption, hub_mk, kind=kind)
                if ok2:
                    sent_any = True
                    if kind not in sent_kinds:
                        sent_kinds.append(kind)
                    ready_items.append(item)
                    return True
                return False

            if flag_task is not None:
                await _bump_progress("flagship")
                flag_item = await flag_task
                if flag_item:
                    await _send_kind_item(flag_item, retry_label="旗艦卡")
                await _bump_progress("card")
            card_item = await card_render_task
            if not card_item:
                # 逾時後 worker 可能已寫完；先救檔，再降載重渲（不准 silently 沒第 1 張）
                if self._png_looks_ok(card_path_f):
                    card_item = ("card", card_path_f, card_cap, None)
                    logger.warning("查股第1張逾時救檔 code=%s", code)
                else:
                    logger.warning("查股第1張 paint 空，重試 code=%s", code)
                    card_item = await _card_item()
            await _send_kind_item(card_item, retry_label="第1張")
            # 高低卡已出：若還在補官方量就明示，不准長沉默只跳秒
            if not ensure_task.done():
                await _bump_progress("volfill")
                # 第1張後就先寫結構等待句；CI／單 worker 排隊時結構可能先完，
                # 後面那窗會錯過 reply_text。
                if _gap_box.get("msg") is None and not struct_task.done():
                    try:
                        gap_msg = await message.reply_text(
                            self._struct_gap_line(
                                str(_struct_phase.get("phase") or "volfill")
                            )
                        )
                        _gap_box["msg"] = gap_msg
                    except Exception:
                        logger.exception(
                            "查股結構等待句（第1張後）失敗 code=%s", code
                        )
            else:
                await _bump_progress("struct")
            await asyncio.sleep(0)

            glance_send_task = None
            if glance_task is not None:
                t_glance0 = time.monotonic()
                glance_item = await glance_task
                logger.info(
                    "查股階段 glance done %.1fs code=%s ok=%s ensure_done=%s",
                    time.monotonic() - t_glance0,
                    code,
                    bool(glance_item),
                    ensure_task.done(),
                )
                if not glance_item:
                    if self._png_looks_ok(glance_path):
                        glance_item = ("glance", glance_path, glance_cap, None)
                        logger.warning("查股介紹圖逾時救檔 code=%s", code)
                    else:
                        logger.warning("查股介紹圖 paint 空，重試 code=%s", code)
                        glance_item = await _glance_item()

                async def _send_glance_if_any():
                    await _send_kind_item(glance_item, retry_label="介紹圖")

                glance_send_task = asyncio.create_task(_send_glance_if_any())

            if not ensure_task.done() or str(_struct_phase.get("phase") or "") == "volfill":
                await _bump_progress("volfill")
            else:
                await _bump_progress("struct")
            await asyncio.sleep(0)
            # 進度在上：再補一句，不准空白乾等結構。第1張後若已寫過就不重複。
            if _gap_box.get("msg") is None and not struct_task.done():
                try:
                    gap_msg = await message.reply_text(
                        self._struct_gap_line(str(_struct_phase.get("phase") or ""))
                    )
                    _gap_box["msg"] = gap_msg
                except Exception:
                    gap_msg = None
                    logger.exception("查股結構等待句失敗 code=%s", code)
            t_struct0 = time.monotonic()
            struct_item = await struct_task
            logger.info(
                "查股階段 struct done %.1fs code=%s ok=%s",
                time.monotonic() - t_struct0,
                code,
                bool(struct_item),
            )
            if glance_send_task is not None:
                await glance_send_task

            async def _send_struct_if_any():
                await _send_kind_item(struct_item, retry_label="第2張")

            # 送結構時同步等大量區 paint
            struct_send_task = asyncio.create_task(_send_struct_if_any())
            t_vol0 = time.monotonic()
            vol_item = await vol_task
            logger.info(
                "查股階段 vol done %.1fs code=%s ok=%s",
                time.monotonic() - t_vol0,
                code,
                bool(vol_item),
            )
            await struct_send_task
            if gap_msg is not None:
                await self._delete_message(gap_msg)
                gap_msg = None
                _gap_box["msg"] = None

            await _bump_progress("vol")
            await asyncio.sleep(0)

            async def _send_vol_if_any() -> None:
                if vol_item:
                    # 大量區：不附完整圖下鈕（鈕改掛當天走勢）
                    await _send_kind_item(vol_item, retry_label="第3張")
                    return
                if "struct" in sent_kinds or "card" in sent_kinds:
                    # paint／memo 空：降載再試一次（仍單 worker；不准 silently 沒大量區）
                    logger.warning("查股大量區 paint 空，降載重試 code=%s", code)
                    await _bump_progress("vol")
                    retry = await _render_one(
                        "vol", _render_vol, _LOOKUP_PNG_TIMEOUT, path_hint=vol_path_f
                    )
                    vol_queued.set()
                    if retry:
                        cap = vol_face[0] if vol_face and vol_face[0] else "大量撐壓圖。"
                        await _send_kind_item(
                            ("vol", retry, cap, None), retry_label="第3張"
                        )

            # 送大量區時同步等當天走勢 paint（體感加速；畫質不變、不准真並行 Agg）
            vol_send_task = asyncio.create_task(_send_vol_if_any())
            await _bump_progress("intraday")
            await asyncio.sleep(0)
            try:
                intrad_item = await intrad_task
            except Exception:
                logger.exception("查股當天走勢 await 失敗 code=%s", code)
                intrad_item = None
            await vol_send_task
            logger.info(
                "查股階段 intrad done code=%s ok=%s",
                code,
                bool(intrad_item),
            )
            if not intrad_item and (
                "vol" in sent_kinds or "struct" in sent_kinds or "card" in sent_kinds
            ):
                # paint 空再試一次（有真路徑才會出；仍無則下面文字補 hub）
                logger.warning("查股當天走勢 paint 空，重試 code=%s", code)
                retry5 = await _render_one(
                    "intraday",
                    _render_intraday,
                    _LOOKUP_PNG_TIMEOUT,
                    path_hint=intrad_path_f,
                )
                if retry5:
                    cap5 = (
                        intrad_face[0]
                        if intrad_face and intrad_face[0]
                        else "當天走勢（開→收・非買訊）"
                    )
                    intrad_item = ("intraday", retry5, cap5, None)
            if intrad_item:
                ok5 = await _send_kind_item(
                    intrad_item, hub_mk=hub, retry_label="第4張"
                )
                if ok5:
                    hub_on = True
            elif "vol" in sent_kinds or "struct" in sent_kinds or "card" in sent_kinds:
                # 當天走勢可缺（盤前／無分時）；hub 改由下面文字補
                logger.info("查股當天走勢略過（無真路徑或 paint 空）code=%s", code)

            try:
                gc.collect()
            except Exception:
                pass

            st = self._op_state_map().setdefault(
                actor, {"sent": list(sent_kinds), "current": "struct"}
            )
            st["sent"] = list(sent_kinds)

            # hub 已掛當天走勢＝完成；缺則文字補 hub。缺自動核心張必須明示（介紹不計）
            core_kinds = ("card", "struct", "vol")
            miss_core = [
                kind_labels[k] for k in core_kinds if k not in sent_kinds
            ]
            if sent_any and not hub_on:
                if "intraday" in sent_kinds or all(k in sent_kinds for k in core_kinds):
                    done_txt = html_escape(_stock_caption_name(card, code) or code)
                else:
                    done_txt = (
                        f"已送 {len([k for k in sent_kinds if k in core_kinds])}"
                        f"/{len(core_kinds)} 張"
                        f"（缺：{'、'.join(miss_core)}）。請再打一次代號補圖。"
                    )
                await _reply_visible(done_txt, html=True, markup=hub)
                hub_on = True
            elif sent_any and miss_core:
                # 當天走勢已掛 hub，但核心張有缺（含高低卡）→ 一定講清楚
                await _reply_visible(
                    f"缺：{'、'.join(miss_core)}。請再打一次代號補圖。",
                    html=True,
                    markup=None,
                )
            elif not sent_any:
                from wayne_navigator import generate_decision_card

                html = await asyncio.to_thread(generate_decision_card, code, self.db_path)
                await _reply_visible(
                    f"圖片產出失敗，改送文字版（{html_escape(code)}）。\n{html}",
                    html=True,
                    markup=hub,
                )
                if not lookup_faded:
                    lookup_faded = True
                    await self._dismiss_lookup_fades(actor)
        except asyncio.TimeoutError:
            logger.exception("看這檔出圖逾時 code=%s", code)
            if not sent_any:
                await _reply_visible(
                    "圖產製逾時（雲端較慢或剛醒機）。請再打一次代號；若仍卡住請回報。",
                    html=True,
                    markup=hub,
                )
            else:
                await _reply_visible(
                    "後面的圖逾時。可用下面按鈕繼續。", html=True, markup=hub
                )
        except Exception:
            logger.exception("看這檔出圖失敗 code=%s", code)
            if not sent_any:
                try:
                    from wayne_navigator import generate_decision_card

                    html = await asyncio.to_thread(generate_decision_card, code, self.db_path)
                except Exception:
                    html = f"查詢 {html_escape(code)} 失敗。"
                await _reply_visible(html, html=True, markup=hub)
        finally:
            progress_stop.set()
            if progress_task is not None:
                progress_task.cancel()
            for _pend in (struct_prep_task, vol_zone_task):
                if _pend is not None and not _pend.done():
                    _pend.cancel()
            try:
                if "intrad_prep_task" in locals() and intrad_prep_task is not None and not intrad_prep_task.done():
                    intrad_prep_task.cancel()
            except Exception:
                pass
            try:
                if "intrad_task" in locals() and intrad_task is not None and not intrad_task.done():
                    intrad_task.cancel()
            except Exception:
                pass
            if gap_msg is not None:
                await self._delete_message(gap_msg)
                gap_msg = None
            await _clear_wait()
            fade_roles = {"ack", "wait"}
            if sent_any:
                fade_roles.add("header")
            await self._dismiss_lookup_fades(actor, roles=fade_roles)
            if not sent_any:
                await _reply_visible(f"{code} 卡片沒送出，請再打一次代號。")
            self._op_state_map().pop(actor, None)
        uid = uid or self._uid_from_message(message)
        self._remember_card(uid, code)

    async def _send_lookup_album(self, message, items: list) -> bool:
        """（舊）介紹圖＋高低溫度卡一次送成相簿。現況改逐張 reply_photo；介紹圖圖下可點。"""
        if len(items) < 2:
            return False
        try:
            from telegram import InputFile, InputMediaPhoto

            ok_items = []
            for kind, path, caption, _markup in items:
                if not path or not os.path.isfile(path):
                    continue
                ok_items.append((kind, path, caption))
            if len(ok_items) < 2:
                return False

            async def _cell(path: str) -> str:
                low = str(path).lower()
                if low.endswith(".album.jpg") or low.endswith(".jpg") or low.endswith(".jpeg"):
                    return path
                return await asyncio.to_thread(self._prepare_album_cell, path)

            send_paths = [
                p
                for p in await asyncio.gather(*[_cell(path) for _kind, path, _cap in ok_items])
                if p and os.path.isfile(p)
            ]
            if len(send_paths) < 2:
                return False
            name_cap = ""
            for _kind, _path, cap in ok_items:
                if str(cap or "").strip():
                    name_cap = str(cap).strip()
                    break

            async def _post(caption: str) -> None:
                handles = []
                try:
                    media = []
                    for i, send_path in enumerate(send_paths):
                        fh = open(send_path, "rb")
                        handles.append(fh)
                        fname = os.path.basename(send_path)
                        if not fname.lower().endswith((".jpg", ".jpeg", ".png")):
                            fname = (os.path.splitext(fname)[0] or "photo") + ".jpg"
                        file_obj = InputFile(fh, filename=fname)
                        if i == 0 and caption:
                            media.append(
                                InputMediaPhoto(media=file_obj, caption=caption[:1024])
                            )
                        else:
                            media.append(InputMediaPhoto(media=file_obj))
                    await message.reply_media_group(
                        media=media,
                        read_timeout=45,
                        write_timeout=60,
                        connect_timeout=20,
                    )
                finally:
                    for fh in handles:
                        try:
                            fh.close()
                        except Exception:
                            pass

            try:
                await _post(name_cap)
                logger.info("送相簿成功 n=%s", len(send_paths))
                return True
            except Exception:
                logger.exception("送相簿失敗，改無說明再試")
            if name_cap:
                await _post("")
                logger.info("送相簿成功(無說明) n=%s", len(send_paths))
                return True
            return False
        except Exception:
            logger.exception("送相簿失敗，改逐張")
            return False

    async def on_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        q = update.callback_query
        uid = str(q.from_user.id)
        if await self._reject_stranger(update):
            return
        self._touch_user(uid, getattr(q.from_user, "first_name", "") or "")
        if self._message_is_preboot_replay(getattr(q, "message", None)):
            logger.info("略過重開前舊 callback uid=%s data=%s", uid, (q.data or "")[:40])
            try:
                await q.answer("雲端剛重開，請再按一次", show_alert=False)
            except Exception:
                pass
            return
        token = _ACTIVE_PHONE_UID.set(uid)
        try:
            await self._on_callback_bound(update, context, q, uid)
        finally:
            _ACTIVE_PHONE_UID.reset(token)

    async def _on_callback_bound(self, update, context, q, uid: str):
        data = q.data or ""
        # 重活窗：圖下鈕／翻頁也擋（除 noop／分類提示），防跟排程搶記憶體。
        if self._heavy_job_blocks_phone() and not (
            data.startswith("cat:") or data.startswith("noop")
        ):
            try:
                await q.answer(PHONE_HEAVY_JOB[:200], show_alert=True)
            except Exception:
                pass
            return
        if data.startswith("cat:") or data.startswith("noop"):
            hints = {
                "revenue_cross": "優先看：營收轉強 × 量價突破",
                "leave_zero": "剛離零：獲利格剛離零且趨勢向上（按表；未確認紅箭頭低點不算）",
                "ma60_lower": "紅箭確認：20／60低首觸＋MA60帶＋振幅下半收（已過關可進場）",
                "golden_buy": "還在零：60低超跌且趨勢向上（只觀察，不是今天必買）",
                "select_01": "周帶量：短線轉強且趨勢向上，靠近20日高少追",
                "select_02": "站上季線：昨收在季線下、今日站上；空頭反彈不進",
                "select_03": "止跌：月低附近有人接、量沒死；空頭反彈不進",
                "day_trade": "當沖：盤中節奏，不是黃金買點",
                "overnight": "隔日沖：盤中節奏，不是黃金買點",
            }
            await q.answer(hints.get(data.split(":", 1)[-1], "分類標記")[:200])
            return
        if data.startswith("wr:"):
            from winrate_buypoint import parse_next_page_callback

            nxt = parse_next_page_callback(data)
            try:
                await q.answer("下一個 15 檔")
            except Exception:
                pass
            if nxt is None:
                return
            await self._run_winrate_buypoint(q.message, offset=int(nxt))
            return
        if data.startswith("uv:page:"):
            await self._handle_undervalue_page_callback(q, uid, data)
            return
        if data.startswith("w4:"):
            await self._handle_wave4_callback(q, uid, data)
            return
        if data.startswith("lz:"):
            try:
                await q.answer()
            except Exception:
                pass
            await self._run_leave_zero_now(q.message)
            return
        if data.startswith("ps:"):
            tag = data[3:].strip()
            try:
                await q.answer("壓撐觀察")
            except Exception:
                pass
            await self._run_pressure_support(q.message, tag)
            return
        if data.startswith("psk:"):
            rest = data[4:].strip()
            parts = rest.split(":", 1)
            code = (parts[0] if parts else "").strip()
            tag = (parts[1] if len(parts) > 1 else "").strip()
            try:
                await q.answer("壓力區三張")
            except Exception:
                pass
            if code:
                await self._send_pressure_stock_trio(q.message, code, tag)
            return
        if data.startswith("rw:"):
            await self._remove_watch_clicked(q, data[3:].strip())
            return
        if data.startswith("fb:"):
            await self._handle_buy_streak_callback(q, uid, data)
            return
        if data.startswith("pg:"):
            await q.answer()
            return
        if data.startswith("sc:"):
            await self._handle_screen_pick_callback(q, uid, data)
            return
        if data.startswith("bkdk:"):
            sid = data[5:].strip()
            await q.answer("官方日K")
            if not sid:
                return
            self._enter_biaoke_chat(q.message, uid)
            ask = "現在波浪位階" if sid == "TWII" else sid
            await self._send_biaoke_structure_chart(q.message, ask, uid)
            return
        if data.startswith("bkq:"):
            sid = data[4:].strip()
            await q.answer("問飆大")
            if not sid:
                return
            self._enter_biaoke_chat(q.message, uid)
            await self._send_biaoke_page(q.message, ask=sid, uid=uid)
            return
        if data.startswith("bkac:"):
            sid = data[5:].strip()
            await q.answer("結構圖")
            if not sid:
                return
            actor = self._actor_key(q.message, uid=uid)
            self._enter_biaoke_chat(q.message, uid)
            sess = (getattr(self, "_biaoke_advice_sess", None) or {}).get(actor) or {}
            target = dict((sess.get("targets") or {}).get(sid) or {})
            if not target:
                target = {"sid": sid, "name": sid}
                try:
                    from biaoke_brain import resolve_stock

                    hits = await asyncio.to_thread(resolve_stock, self.db_path, sid) or []
                    if hits:
                        target["name"] = str(hits[0].get("stock_name") or sid)
                except Exception:
                    logger.exception("飆大按檔出圖對名略過 sid=%s", sid)
            # 只送這一檔；不准一次重送名單全部圖。
            await self._deliver_biaoke_advice_chart(
                q.message, uid, target, actor=actor
            )
            return
        if data.startswith("bk:"):
            kind = data[3:]
            if kind == "leave":
                await q.answer("離開飆大")
                await self._leave_biaoke(q.message, uid)
                return
            if kind == "see":
                await q.answer("怎麼觀察")
                await self._send_biaoke_page(q.message, ask="怎麼觀察", uid=uid)
                return
            if kind == "yend":
                await q.answer("去年年底")
                await self._send_biaoke_page(q.message, ask="去年年底", uid=uid)
                return
            if kind == "ask":
                await q.answer("查個股")
                from biaoke_brain import CHAT_HINT

                self._enter_biaoke_chat(q.message, uid)
                await q.message.reply_html(
                    CHAT_HINT,
                    disable_web_page_preview=True,
                    reply_markup=self._biaoke_hub_markup(""),
                )
                return
            if kind == "mkt":
                await q.answer("台股大盤")
                await self._enter_main_menu(q.message, uid)
                await self._send_market_page(q.message)
                return
            await q.answer()
            return
        if data == "em:go":
            await q.answer("興櫃海選開始")
            await self._run_emerging_screening(q.message)
            return
        if data.startswith("f:"):
            await q.answer("價值三圖")
            uid = str(q.from_user.id)
            await self._send_fund_to(q.message, data[2:].strip(), uid=uid)
            return
        await q.answer()
        if data == "hx":
            try:
                await q.message.delete()
            except Exception:
                try:
                    await q.edit_message_text("·")
                except Exception:
                    pass
            return
        if data.startswith("?:"):
            return
        if data.startswith("w:"):
            code = data[2:]
            uid = str(q.from_user.id)
            add_to_watchlist(self.db_path, uid, code, code)
            hits = lookup_stocks(self.db_path, code)
            em = self._hit_is_emerging(code, hits)
            join_bit = ""
            try:
                from wayne_db import format_watch_join_md, get_user_watchlist, parse_watch_join_ymd

                for wr in get_user_watchlist(self.db_path, uid) or []:
                    if str(wr.get("stock_code") or "") == str(code):
                        jy = parse_watch_join_ymd(wr.get("created_at"))
                        if jy:
                            join_bit = f"加入日 {html_escape(format_watch_join_md(jy))}。"
                        break
            except Exception:
                join_bit = ""
            await q.message.reply_html(
                f"已加入<b>觀察</b> {html_escape(code)}（自選，還不是持股）。"
                + (f"{join_bit}" if join_bit else "")
                + "要記真實買入請按「記買入」。",
                reply_markup=self._hub_keyboard(code, em=em),
            )
            return
        if data.startswith("g:"):
            uid = str(q.from_user.id)
            await self._send_navigation_chart(q.message, data[2:].strip(), uid)
            return
        if data == MARKET_WAVE_ENTRY_CB:
            from types import SimpleNamespace

            try:
                await q.answer("波浪位階")
            except Exception:
                pass
            await self.wave_status_cmd(
                SimpleNamespace(
                    message=q.message,
                    effective_message=q.message,
                    effective_user=q.from_user,
                    callback_query=q,
                ),
                context,
            )
            return
        if data.startswith("sf:"):
            # 情境預估：獨立附加；失敗只回暫略，不准擋查股／主選單
            uid = str(q.from_user.id)
            try:
                await self._send_scenario_forecast(q.message, data[3:].strip(), uid)
            except Exception:
                logger.exception("情境預估 callback 失敗")
                try:
                    await q.message.reply_text(
                        "情境預估暫略。不是買訊。",
                        reply_markup=self._keyboard(),
                    )
                except Exception:
                    pass
            return
        if data.startswith("ed:"):
            # 出場雙情勢：查股圖下再叫；非買訊、不自動賣；失敗只回暫略
            uid = str(q.from_user.id)
            try:
                await self._send_exit_dual_chart(q.message, data[3:].strip(), uid)
            except Exception:
                logger.exception("出場雙情勢 callback 失敗")
                try:
                    await q.message.reply_text(
                        "出場雙情勢暫略。不是買訊。",
                        reply_markup=self._keyboard(),
                    )
                except Exception:
                    pass
            return
        if data.startswith("d:") or data.startswith("r:"):
            uid = str(q.from_user.id)
            await self._send_decision_card_quick(q.message, data[2:].strip(), uid)
            await self._keep_dongzhu_shell(q.message, uid)
            return
        if data.startswith("e:"):
            uid = str(q.from_user.id)
            await self._send_etf_category_pick(q.message, data[2:].strip(), uid)
            return
        if data.startswith("dzq:"):
            sid = data[4:].strip()
            await q.answer("能不能留")
            if not sid:
                return
            actor = self._actor_key(q.message, uid=uid)
            self._pending[actor] = "dongzhu"
            await self._send_dongzhu_hold(q.message, sid)
            return
        if data.startswith("rel:"):
            sid = data[4:].strip()
            await q.answer("連動族群")
            if not sid:
                return
            actor = self._actor_key(q.message, uid=uid)
            self._pending[actor] = "dongzhu"
            ok = await self._send_dongzhu_ripple(q.message, sid)
            if not ok:
                await q.message.reply_text(
                    f"{sid} 還沒掛 A/B 級 CONCEPT 主題，無法連動族群。",
                    reply_markup=self._dongzhu_reply_menu(uid),
                )
            return
        if data.startswith("dzt:"):
            # dzt:CONCEPT_CODE:sid
            rest = data[4:].strip()
            await q.answer("切換主題")
            parts = rest.split(":")
            if len(parts) < 2:
                return
            concept_code = parts[0].strip()
            sid = parts[-1].strip()
            if not concept_code or not sid:
                return
            actor = self._actor_key(q.message, uid=uid)
            self._pending[actor] = "dongzhu"
            await self._send_dongzhu_ripple(
                q.message, sid, concept_code=concept_code
            )
            return
        if data.startswith("k:"):
            uid = str(q.from_user.id)
            code = data[2:].strip()
            actor = self._actor_key(q.message, uid=uid)
            pending_k = str(self._pending.get(actor) or "")
            if pending_k == "dongzhu":
                await self._send_dongzhu_hold(q.message, code)
                return
            # 次級四浪打代號後點舊名單「看這檔」→ 仍走四浪卡，不准跳查股四張
            if pending_k == "wave4:ask":
                self._pending.pop(actor, None)
                try:
                    await self._wave4_send_one(q.message, uid, code)
                except Exception:
                    logger.exception("callback 次級四浪失敗")
                    try:
                        await q.message.reply_text(
                            f"{code} 次級四浪出圖失敗，請再打一次代號。"
                        )
                    except Exception:
                        pass
                return
            try:
                await self._send_card_to(q.message, code, uid)
            except Exception:
                logger.exception("callback 查股失敗")
                try:
                    await q.message.reply_text(
                        f"{code} 出圖失敗，請再打一次代號。"
                    )
                except Exception:
                    pass
            return
        if data.startswith("ys:"):
            uid = str(q.from_user.id)
            code = data[3:].strip()
            await q.message.reply_html(sell_honest_html(), disable_web_page_preview=True)
            await self._send_card_to(q.message, code, uid)
            return
        if data.startswith("yw:"):
            uid = str(q.from_user.id)
            kind = data[3:].strip()
            await self._run_intent_kind(q.message, uid, kind, "")
            return
        if data.startswith("h:"):
            await self._send_chips_to(q.message, data[2:].strip(), str(q.from_user.id))
            return
        if data.startswith("n:"):
            uid = str(q.from_user.id)
            await self._send_industry(q.message, data[2:].strip(), str(q.from_user.id))
            await self._keep_dongzhu_shell(q.message, uid)
            return
        if data.startswith("i:"):
            uid = str(q.from_user.id)
            # 介紹圖／介紹卡＝只出介紹圖；不准重跑整套查股自動相簿
            await self._send_intro_glance_to(q.message, data[2:].strip(), uid)
            await self._keep_dongzhu_shell(q.message, uid)
            return
        if data.startswith("b:"):
            uid = str(q.from_user.id)
            code = data[2:].strip()
            actor = self._actor_key(q.message, uid=uid)
            self._pending[actor] = f"buy:{code}"
            lots = self._held_lots_for(uid, code)
            await q.message.reply_text(
                _buy_holdings_prompt(code, lots),
                reply_markup=self._keyboard(),
            )
            return
        if data.startswith("x:"):
            uid = str(q.from_user.id)
            code = data[2:].strip()
            actor = self._actor_key(q.message, uid=uid)
            self._pending[actor] = f"sell:{code}"
            lots = self._held_lots_for(uid, code)
            await q.message.reply_text(
                _sell_holdings_prompt(code, lots),
                reply_markup=self._keyboard(),
            )
            return
        if data == "tj:trades":
            await self._send_trade_journal(q.message, str(q.from_user.id), review=False)
            return
        if data == "tj:review":
            await self._send_trade_journal(q.message, str(q.from_user.id), review=True)
            return
        if data == "ai_view":
            await self._send_ai_desk_view(q.message, str(q.from_user.id))
            return
        if data == "ai_run":
            await self._run_ai_now(q.message, str(q.from_user.id))
            return
        if data == "ai_evolve":
            await self._send_ai_evolve(q.message, str(q.from_user.id))
            return
        if data == "screen":
            await self._start_screen_pick(q.message, str(q.from_user.id))
        elif data == "daytrade":
            await self._run_trade_bucket(
                q.message,
                bucket_key="day_trade",
                live_bucket="daytrade",
                title="⚡ 當沖候選（盤中）",
                subtitle="盤中節奏名單，不是黃金買點、不是記買入建議。下面的＋3%、＋6%、均價停損，是用收盤乘比例的推算，不是現價、不是成交價。對不上現價的不列。",
                topic="daytrade",
                status_text="⚡ 當沖查詢中（盤中現價複核）…",
                menu_label="當沖",
                loader=self.screener.screen_daytrade,
            )
        elif data == "overnight":
            await self._run_trade_bucket(
                q.message,
                bucket_key="overnight",
                live_bucket="overnight",
                title="⚡ 隔日沖候選（盤中即時）",
                subtitle="盤中節奏名單，不是黃金買點。只列此刻漲幅≥2.5%；對不上現價的不列。尾盤區間、開高、+7%是用收盤乘比例的推算，不是現價、不是成交價。現價旁小字＝報價時間。",
                topic="overnight",
                status_text="⚡ 隔日沖查詢中（盤中現價複核）…",
                menu_label="隔日沖",
                loader=self.screener.screen_overnight,
            )
        elif data == "portfolio":
            await self._send_portfolio(q.message, str(q.from_user.id))
        elif data == "watch":
            await self._send_watch(q.message, str(q.from_user.id))
        elif data in ("card", "chips", "fund", "industry", "buy"):
            await self._prompt_pick(q.message, str(q.from_user.id), data)
        elif data == "sell":
            uid = str(q.from_user.id)
            actor = self._actor_key(q.message, uid=uid)
            self._pending[actor] = "sell"
            await q.message.reply_text("請輸入：代號 張數 價格\n例如：2330 1 520", reply_markup=self._keyboard())

    async def _notify_phones_updated(self, app) -> None:
        """新版上線才跟偉權／哥哥說已更新。同一 SHA／同一口語不重送。"""
        sha = phone_git_sha()
        try:
            from phone_update import phone_update_note

            note = phone_update_note()
        except Exception:
            note = ""
        if not should_notify_phone_update(sha, note=note):
            return
        uids = [str(u).strip() for u in allowed_telegram_uids() if str(u).strip()]
        if not uids:
            return
        text = phone_update_notice(sha, note=note or None)
        n = 0
        for uid in uids:
            try:
                chat_id = int(uid) if str(uid).isdigit() else uid
                await app.bot.send_message(chat_id=chat_id, text=text)
                n += 1
            except Exception:
                logger.exception("已更新通知失敗 uid 略")
        if n:
            try:
                remember_notified_sha(sha, note=note)
            except Exception:
                logger.exception("已更新 SHA 沒寫成")

    def run_polling(self):
        if not TELEGRAM_AVAILABLE:
            logger.error("未安裝 python-telegram-bot")
            return
        if not self.token:
            logger.error("缺少 TELEGRAM_BOT_TOKEN")
            return
        if skip_telegram_polling():
            logger.info("WAYNE_SKIP_POLLING／Cursor Cloud：拒絕啟動 getUpdates 輪詢")
            return
        async def _heartbeat_loop():
            """在事件迴圈裡跳，迴圈卡死心跳就變舊，/health 才抓得到。"""
            from ops_watchdog import HEARTBEAT_POLLING, record_heartbeat

            while True:
                try:
                    await asyncio.to_thread(record_heartbeat, self.db_path, HEARTBEAT_POLLING, "run_polling")
                except Exception:
                    logger.debug("輪詢心跳失敗", exc_info=True)
                await asyncio.sleep(60)

        def _start_loop_stall_watch(loop) -> None:
            """背景執行緒戳事件迴圈：卡住就寫警告，心跳不再被假活蓋掉。"""

            def _watch():
                while True:
                    time.sleep(45)
                    if loop.is_closed():
                        return
                    try:
                        done = threading.Event()

                        def _mark():
                            done.set()

                        loop.call_soon_threadsafe(_mark)
                        if not done.wait(timeout=12.0):
                            logger.error(
                                "Telegram 事件迴圈卡住超過 12s（查股／排程可能同步阻塞主迴圈）"
                            )
                    except Exception:
                        logger.debug("事件迴圈探針失敗", exc_info=True)

            threading.Thread(target=_watch, name="tg-loop-watch", daemon=True).start()

        async def _on_start(app):
            try:
                asyncio.create_task(_heartbeat_loop())
            except Exception:
                logger.exception("輪詢心跳啟動失敗")
            try:
                _start_loop_stall_watch(asyncio.get_running_loop())
            except Exception:
                logger.exception("事件迴圈探針啟動失敗")
            try:
                from wayne_db import ensure_core_schema

                await asyncio.to_thread(ensure_core_schema, self.db_path)
            except Exception:
                logger.exception("核心 schema 預熱失敗")
            try:
                if not skip_chart_warmup():
                    from wayne_navigator import prewarm_card_fonts, submit_mpl_paint

                    await asyncio.wrap_future(submit_mpl_paint(prewarm_card_fonts))
            except Exception:
                logger.exception("字型預熱失敗")
            try:
                from industry_fine import ensure_fine_industry_table
                from tpex_industry_chain import apply_tpex_overlay

                def _boot_industry(path=self.db_path):
                    ensure_fine_industry_table(path)
                    apply_tpex_overlay(path, force=True)

                await asyncio.to_thread(_boot_industry)
            except Exception:
                logger.exception("櫃買產業鏈 overlay 失敗")
            try:
                await app.bot.set_my_commands(
                    [BotCommand(name, desc) for name, desc in TELEGRAM_BOT_COMMANDS]
                )
                await app.bot.set_chat_menu_button(menu_button=MenuButtonCommands())
            except Exception:
                logger.exception("set_my_commands 失敗")
            try:
                n_orphan = await self._reclaim_progress_orphans(app.bot)
                if n_orphan:
                    logger.info("開機清掉 LOADING 殘框 %s 則", n_orphan)
            except Exception:
                logger.exception("開機清 LOADING 殘框失敗")
            try:
                # 前一進程 crash 留下的 busy_window_notice.json 會永久擋查股；開機一律清。
                from busy_window_notice import clear_busy_notices, reclaim_stale_busy_notices

                stats = clear_busy_notices(db_path=getattr(self, "db_path", "") or "")
                if int(stats.get("deleted") or 0) or stats.get("kinds"):
                    logger.info(
                        "開機清掉 busy 殘閘 deleted=%s kinds=%s",
                        stats.get("deleted"),
                        stats.get("kinds"),
                    )
                stale = reclaim_stale_busy_notices(
                    db_path=getattr(self, "db_path", "") or ""
                )
                if stale.get("reclaimed"):
                    logger.info(
                        "開機清 stale busy reason=%s",
                        stale.get("reason"),
                    )
            except Exception:
                logger.exception("開機清 busy 殘閘失敗")
            try:
                from tg_message_ttl import install_bot_hooks

                install_bot_hooks(app.bot, db_path=getattr(self, "db_path", "") or "")
            except Exception:
                logger.exception("tg_message_ttl Bot hook 失敗")
            try:
                await self._notify_phones_updated(app)
            except Exception:
                logger.exception("手機已更新通知失敗")

        app = (
            Application.builder()
            .token(self.token)
            .concurrent_updates(True)
            .connect_timeout(30.0)
            .read_timeout(60.0)
            .write_timeout(120.0)
            .pool_timeout(30.0)
            .get_updates_connect_timeout(30.0)
            .get_updates_read_timeout(60.0)
            .get_updates_write_timeout(30.0)
            .get_updates_pool_timeout(30.0)
            .post_init(_on_start)
            .build()
        )
        app.add_handler(CommandHandler("start", self._wrap_cmd(self.start_cmd)))
        app.add_handler(CommandHandler("menu", self._wrap_cmd(self.menu_cmd)))
        app.add_handler(CommandHandler("backup", self._wrap_cmd(self.backup_cmd)))
        app.add_handler(CommandHandler("code", self._wrap_cmd(self.code_cmd)))
        app.add_handler(CommandHandler("why", self._wrap_cmd(self.why_cmd)))
        app.add_handler(CommandHandler("market", self._wrap_cmd(self.market_cmd)))
        app.add_handler(CommandHandler("help", self._wrap_cmd(self.help_cmd)))
        app.add_handler(CommandHandler("screen", self._wrap_cmd(self.screen_cmd)))
        app.add_handler(CommandHandler("daytrade", self._wrap_cmd(self.daytrade_cmd)))
        app.add_handler(CommandHandler("overnight", self._wrap_cmd(self.overnight_cmd)))
        app.add_handler(CommandHandler("pressure", self._wrap_cmd(self.pressure_cmd)))
        app.add_handler(CommandHandler("portfolio", self._wrap_cmd(self.portfolio_cmd)))
        app.add_handler(CommandHandler("watch", self._wrap_cmd(self.watch_cmd)))
        app.add_handler(CommandHandler("flow", self._wrap_cmd(self.flow_cmd)))
        app.add_handler(CommandHandler("pipeline", self._wrap_cmd(self.pipeline_cmd)))
        app.add_handler(CommandHandler("card", self._wrap_cmd(self.card_cmd)))
        app.add_handler(CommandHandler("chips", self._wrap_cmd(self.chips_cmd)))
        app.add_handler(CommandHandler("fund", self._wrap_cmd(self.fund_cmd)))
        app.add_handler(CommandHandler("industry", self._wrap_cmd(self.industry_cmd)))
        app.add_handler(CommandHandler("buy", self._wrap_cmd(self.buy_cmd)))
        app.add_handler(CommandHandler("sell", self._wrap_cmd(self.sell_cmd)))
        app.add_handler(CallbackQueryHandler(self.on_callback))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.on_text))
        app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, self.on_voice))
        app.add_handler(MessageHandler(filters.PHOTO, self.on_photo))
        app.add_handler(MessageHandler(filters.Document.IMAGE, self.on_document))

        async def _on_error(update, context):
            err = getattr(context, "error", None)
            # 回主選單／換鍵 cancel、並行 /menu＋資金輪動：不准搶先噴鎖句。
            if self._skip_handler_busy_ack(update, err):
                logger.info("Telegram handler 已取消／略過: %s", type(err).__name__)
                return
            logger.exception("Telegram handler 失敗: %s", err)
            q = getattr(update, "callback_query", None) if update else None
            if q is not None:
                try:
                    await q.answer("這步沒做成，請再按一次", show_alert=False)
                except Exception:
                    pass
                msg = q.message
                if msg is not None and hasattr(msg, "reply_text"):
                    try:
                        await msg.reply_text("這步沒做成。請再按一次該按鈕，不必打股名。")
                    except Exception:
                        pass
                return
            msg = getattr(update, "effective_message", None) if update else None
            if msg:
                uid = ""
                try:
                    user = getattr(update, "effective_user", None) if update else None
                    uid = str(getattr(user, "id", "") or "")
                except Exception:
                    uid = ""
                try:
                    if uid and telegram_uid_allowed(uid):
                        await msg.reply_text(PHONE_BUSY)
                    else:
                        await msg.reply_text(
                            "處理失敗。請先按 /start，再打南亞或 2330。"
                        )
                except Exception:
                    pass

        app.add_error_handler(_on_error)
        logger.info("Telegram polling 啟動")
        import asyncio

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
        try:
            # True：重開後作廢崩潰前佇列（海選／飆大不准晚送）；使用者再按一次即可。
            # 另有 _message_is_preboot_replay／generation token 雙保險。
            app.run_polling(drop_pending_updates=True)
        except Exception as e:
            # python-telegram-bot 的 InvalidToken 訊息會含完整 token，不可寫進 Render Logs
            if type(e).__name__ == "InvalidToken" or "InvalidToken" in type(e).__name__:
                logger.error(
                    "TELEGRAM_BOT_TOKEN 被 Telegram 拒絕。"
                    "請到 BotFather 重發，整段貼到 Render → Environment → TELEGRAM_BOT_TOKEN"
                    "（不要加引號、不要空白或換行），存檔後 Manual Deploy。"
                    "不要把 token 貼到聊天，也不要截圖 Logs。"
                )
                raise SystemExit(1) from None
            raise


if __name__ == "__main__":
    # Render 若 Start Command 仍是 python bot_servers.py，改走 main.run_web（含 /health）
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    from main import run_web

    run_web()
