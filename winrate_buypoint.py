# -*- coding: utf-8 -*-
"""勝率買點：盤後 leave_zero（藍▲紅框）名單＋21:00 推播＋隔日盤中篩。

訊號只認壓力圖藍▲紅框＝leave_zero（剛離零），不含還在零。
不准改黃金買點公式。盤中未收不當官方收。時區 Asia/Taipei。
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Set, Tuple

logger = logging.getLogger(__name__)

# 一頁出圖：預熱高低卡可平行；paint（壓區＋卡）必須串行，不准搶 FreeType。
_PAGE_PREPARE_WORKERS = 8
# 盤後日圖快取：同 SCAN_KIND＋as_of＋代號可跨人／跨次重用（內容相同）。
# 整頁加速靠這份快取，不靠畫布執行緒重疊。
_PAIR_CACHE_DIRNAME = "wr_pair_cache"

PAGE_SIZE = 15
EMPTY_MSG = "今天無勝率買點股票出現"
NEXT_PAGE_LABEL = "下一個 15 檔"
BTN_LABEL = "勝率買點"
CALLBACK_PREFIX = "wr:"
# 掃版本：圖上今日藍▲紅框＝leave_zero_from_quote_df 且 _nav_trade_marks 最後一根仍畫買點。
# 舊版 screen_leave_zero_pick／只認公式不認出圖，會推「公式剛離零但圖被 watch／賣點剝掉紅框」的檔。
# ex5＝buy_exclude_v5（#481 結構＋當天額＜500萬；拿掉 live near_h20）＋**AI 生態系 ONLY**。
# 換鍵→roster_is_current 失敗→按鈕／開機 catch-up 強制重掃（同 #484 教訓）。
SCAN_KIND = "card_lz_paint_ex5"
# 靜默對質 kind（與 button_silent_verify／live_judge 對齊；勝率不准混海選／剛脫離零）
KIND_ROSTER = "winrate_buypoint"
KIND_FILTER = "winrate_filter"
KIND_NON_AI_CTRL = "winrate_non_ai_ctrl"  # 非 AI 生態系靜默對照；不進推播／按鈕
# pipeline_runs 鍵前綴；換鍵＝今日可再推一次（#472 晚於 21:00 上線後補掃）
PIPELINE_KEY_PREFIX = "winrate-bp"

try:
    from config import get_db_path
except Exception:  # pragma: no cover

    def get_db_path():
        return os.getenv("WAYNE_DB_PATH") or os.getenv("DB_PATH") or "data/wayne_market.db"


def ensure_winrate_table(db_path: str = None) -> None:
    path = db_path or get_db_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS winrate_buypoint_roster (
                as_of TEXT NOT NULL,
                stock_id TEXT NOT NULL,
                stock_name TEXT DEFAULT '',
                pick_close REAL,
                profit_pct REAL,
                quote_source TEXT DEFAULT '',
                created_at TEXT DEFAULT '',
                PRIMARY KEY (as_of, stock_id)
            );
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_winrate_roster_asof "
            "ON winrate_buypoint_roster(as_of);"
        )
        conn.commit()
    finally:
        conn.close()


def _ymd(raw: Any) -> str:
    return str(raw or "").replace("-", "").strip()[:8]


def save_winrate_roster(
    db_path: str,
    as_of: str,
    rows: Sequence[Dict[str, Any]],
) -> int:
    """同一日同一規則只留一列；空名單也落檔（sentinel），隔日按鈕才找得到基準日。"""
    day = _ymd(as_of)
    if not day:
        return 0
    ensure_winrate_table(db_path)
    from config import taipei_now

    stamp = taipei_now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("DELETE FROM winrate_buypoint_roster WHERE as_of=?", (day,))
        n = 0
        seen: set[str] = set()
        for it in rows or []:
            if not isinstance(it, dict):
                continue
            sid = str(it.get("stock_id") or it.get("code") or "").strip()
            if not sid or sid in seen or sid == "__empty__":
                continue
            seen.add(sid)
            name = str(it.get("stock_name") or it.get("name") or "")
            close = it.get("close")
            if close is None:
                close = it.get("pick_close")
            try:
                close_f = float(close) if close is not None else None
            except (TypeError, ValueError):
                close_f = None
            profit = it.get("profit_pct")
            if profit is None:
                profit = it.get("profit")
            try:
                profit_f = float(profit) if profit is not None else None
            except (TypeError, ValueError):
                profit_f = None
            src = _tag_scan_source(it.get("quote_source") or "")
            conn.execute(
                """
                INSERT OR REPLACE INTO winrate_buypoint_roster(
                    as_of, stock_id, stock_name, pick_close, profit_pct,
                    quote_source, created_at
                ) VALUES (?,?,?,?,?,?,?)
                """,
                (day, sid, name, close_f, profit_f, src, stamp),
            )
            n += 1
        if n == 0:
            conn.execute(
                """
                INSERT OR REPLACE INTO winrate_buypoint_roster(
                    as_of, stock_id, stock_name, pick_close, profit_pct,
                    quote_source, created_at
                ) VALUES (?,?,?,?,?,?,?)
                """,
                (day, "__empty__", "", None, None, _tag_scan_source("empty"), stamp),
            )
        conn.commit()
        return n
    finally:
        conn.close()


def load_winrate_roster(db_path: str, as_of: str) -> List[Dict[str, Any]]:
    day = _ymd(as_of)
    if not day:
        return []
    ensure_winrate_table(db_path)
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT as_of, stock_id, stock_name, pick_close, profit_pct, quote_source
            FROM winrate_buypoint_roster
            WHERE as_of=? AND stock_id != '__empty__'
            ORDER BY stock_id
            """,
            (day,),
        ).fetchall()
    finally:
        conn.close()
    out: List[Dict[str, Any]] = []
    for as_of_v, sid, name, close, profit, src in rows:
        out.append(
            {
                "as_of": str(as_of_v or day),
                "stock_id": str(sid or ""),
                "stock_name": str(name or ""),
                "pick_close": close,
                "close": close,
                "profit_pct": profit,
                "quote_source": str(src or ""),
            }
        )
    # AI 生態系 ONLY（生技／醫療／傳產／非 AI 刪）；按鈕／推播／翻頁同一套
    try:
        from winrate_ai_priority import filter_winrate_rows_ai_only

        return filter_winrate_rows_ai_only(out, db_path)
    except Exception:
        return out


def latest_roster_as_of(db_path: str) -> str:
    ensure_winrate_table(db_path)
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT MAX(as_of) FROM winrate_buypoint_roster"
        ).fetchone()
    finally:
        conn.close()
    return _ymd(row[0] if row else "")


def _tag_scan_source(raw: str) -> str:
    src = str(raw or "").strip()
    if src.startswith(f"{SCAN_KIND}|"):
        return src
    return f"{SCAN_KIND}|{src or 'daily'}"


def roster_marked(db_path: str, as_of: str) -> bool:
    """當日已掃過（含空名單）就算有檔。"""
    day = _ymd(as_of)
    if not day:
        return False
    ensure_winrate_table(db_path)
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT 1 FROM winrate_buypoint_roster WHERE as_of=? LIMIT 1",
            (day,),
        ).fetchone()
        return bool(row)
    finally:
        conn.close()


def roster_is_current(db_path: str, as_of: str) -> bool:
    """當日名單已是現行掃版本（藍▲＝card_lz）。舊版／缺檔＝False → 應重掃。"""
    day = _ymd(as_of)
    if not day:
        return False
    ensure_winrate_table(db_path)
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT quote_source FROM winrate_buypoint_roster WHERE as_of=? LIMIT 1",
            (day,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return False
    return str(row[0] or "").startswith(f"{SCAN_KIND}|")


def pipeline_run_key(as_of: str) -> str:
    day = _ymd(as_of) or "none"
    return f"{PIPELINE_KEY_PREFIX}-{day}"


def _chart_paints_buy_mark_today(profit_df, card: Optional[Dict[str, Any]]) -> bool:
    """壓力區／導航出圖最後一根是否畫藍▲紅框（含 card 剝 watch／no／賣點）。"""
    if profit_df is None or len(profit_df) < 2:
        return False
    try:
        from wayne_navigator import _nav_trade_marks

        use_card = card if isinstance(card, dict) and not card.get("error") else None
        buy_is, _sell_i = _nav_trade_marks(profit_df, use_card)
        last = len(profit_df) - 1
        return last in {int(i) for i in (buy_is or [])}
    except Exception:
        return False


def scan_winrate_leave_zero(
    db_path: str,
    *,
    as_of: Optional[str] = None,
) -> Tuple[str, List[Dict[str, Any]]]:
    """盤後官方母體：上市／上櫃／興櫃，今日收盤圖會畫藍▲紅框者。

    1) 柱公式＝leave_zero_from_quote_df（與導航買點標同一條；含雙綠脫離）
    2) 出圖＝_nav_trade_marks 最後一根仍留買點（watch／no／直接減碼會剝紅框→不准進名單）
    3) 另套 buy_exclude（與剛脫離零／導航藍▲ paint 同一套）：鎖跌停／結構破底／量縮／當天額等
    4) AI 生態系＋電機機械＋光電 ONLY（生技／醫療／傳產刪）
    不准改黃金買點本身。盤中未收不當收。最後一根 date 必須＝as_of。
    """
    from decision_card_signals import (
        cal60_low_close_at,
        profit_pct_cal60_series,
    )
    from leave_zero_layers import PRODUCT_WINRATE, today_hit_from_quote_df
    from screening_engine import ScreeningEngine
    from universe import is_screen_equity
    from wayne_navigator import NavigatorEngine, frame_for_cal60_profit

    engine = ScreeningEngine(db_path)
    day = _ymd(as_of) or _ymd(engine.get_latest_trading_date())
    if not day:
        return "", []
    frames, em_ids = engine._load_profit_scan_frames(day)
    em_ids = em_ids or set()
    types: Dict[str, str] = {}
    try:
        conn = sqlite3.connect(db_path)
        try:
            types = {
                str(sid): str(atype or "")
                for sid, atype in conn.execute(
                    "SELECT stock_id, asset_type FROM stock_universe"
                )
            }
        finally:
            conn.close()
    except Exception:
        types = {}

    try:
        nav = NavigatorEngine(db_path)
    except Exception:
        nav = None

    cleaned: List[Dict[str, Any]] = []
    # 全市場掃與話筒同進程：每 N 檔讓出 GIL，避免 21:00 拖死查股／輪詢心跳。
    _yield_every = 25
    _scanned = 0
    for sid, df in (frames or {}).items():
        _scanned += 1
        if _scanned % _yield_every == 0:
            try:
                import time as _time

                _time.sleep(0.01)
            except Exception:
                pass
        sid = str(sid or "").strip()
        if not sid or df is None or len(df) < 2:
            continue
        name = ""
        try:
            name = str(df["stock_name"].iloc[-1] or "")
        except Exception:
            name = ""
        if not is_screen_equity(sid, name, types.get(sid)):
            continue
        last_day = _ymd(df["date"].iloc[-1] if "date" in df.columns else "")
        # 興櫃／上市櫃一律要求最後一根＝基準日，避免 em_as_of 落後時拿舊日當今日。
        if last_day != day:
            continue
        try:
            profit_df = frame_for_cal60_profit(df, db_path)
        except Exception:
            profit_df = df
        if not today_hit_from_quote_df(profit_df, flags=PRODUCT_WINRATE):
            continue
        card: Dict[str, Any] = {}
        if nav is not None:
            try:
                card = (
                    nav.get_decision_card(
                        sid, lookback=20, merge_live=False, live_quote=None
                    )
                    or {}
                )
            except Exception:
                card = {}
        if not _chart_paints_buy_mark_today(profit_df, card):
            continue
        if isinstance(card, dict) and not card.get("error"):
            name = str(card.get("stock_name") or card.get("name") or name or sid)
        try:
            profits = profit_pct_cal60_series(profit_df)
            profit_f = float(profits.iloc[-1])
        except Exception:
            profit_f = None
        try:
            close_f = float(df["close"].iloc[-1] or 0)
        except Exception:
            continue
        if close_f <= 0:
            continue
        try:
            floor = float(cal60_low_close_at(profit_df, -1) or 0)
        except Exception:
            floor = 0.0
        src = "emerging_quotes" if sid in em_ids else "daily_quotes"
        cleaned.append(
            {
                "stock_id": sid,
                "stock_name": name,
                "close": close_f,
                "pick_close": close_f,
                "profit_pct": profit_f,
                "cal60_low": floor,
                "quote_source": src,
                "_live_skipped": False,
            }
        )
    # 雙保險：導航 paint 已走 buy_exclude；名單再濾一次
    try:
        from buy_exclude import filter_leave_zero_rows

        cleaned = filter_leave_zero_rows(cleaned, frames or {}, db_path=db_path)
    except Exception:
        pass
    # AI 生態系 ONLY：非 AI（生技／醫療／傳產等）刪除不推；對照臂靜默記
    try:
        from winrate_ai_priority import partition_winrate_ai_rows

        ai_rows, non_ai = partition_winrate_ai_rows(cleaned, db_path)
        if non_ai:
            try:
                silent_remember_non_ai_ctrl(db_path, day, non_ai)
            except Exception:
                logger.debug("勝率非 AI 對照落檔略過", exc_info=True)
        cleaned = ai_rows
    except Exception:
        cleaned.sort(key=lambda r: str(r.get("stock_id") or ""))
    return day, cleaned


def ensure_winrate_roster(
    db_path: str,
    *,
    as_of: Optional[str] = None,
    force: bool = False,
) -> Tuple[str, List[Dict[str, Any]]]:
    """基準日 roster 缺檔或掃版本舊 → 用最新官方收重掃 leave_zero（藍▲）再建檔。"""
    day = _ymd(as_of)
    if not day:
        try:
            from import_health import latest_complete_quote_date

            day = _ymd(latest_complete_quote_date(db_path))
        except Exception:
            day = ""
    if not day:
        return "", []
    if not force and roster_is_current(db_path, day):
        return day, load_winrate_roster(db_path, day)
    day2, rows = scan_winrate_leave_zero(db_path, as_of=day)
    if not day2:
        return "", []
    save_winrate_roster(db_path, day2, rows)
    try:
        silent_remember_roster(db_path, day2, rows)
    except Exception:
        logger.debug("勝率買點 ensure 靜默落檔略過", exc_info=True)
    return day2, load_winrate_roster(db_path, day2)


def page_slice(
    rows: Sequence[Dict[str, Any]],
    offset: int = 0,
    *,
    limit: int = PAGE_SIZE,
) -> Tuple[List[Dict[str, Any]], int, bool]:
    """回傳 (本頁列, 正規化 offset, 是否還有下一頁)。"""
    total = len(rows or [])
    off = max(0, int(offset or 0))
    if off >= total and total > 0:
        off = max(0, total - (total % limit or limit))
    chunk = list(rows[off : off + limit])
    has_next = (off + limit) < total
    return chunk, off, has_next


def next_page_callback(offset: int) -> str:
    return f"{CALLBACK_PREFIX}n:{max(0, int(offset))}"


def parse_next_page_callback(data: str) -> Optional[int]:
    raw = str(data or "").strip()
    if not raw.startswith(f"{CALLBACK_PREFIX}n:"):
        return None
    try:
        return max(0, int(raw.split(":", 2)[2]))
    except (TypeError, ValueError, IndexError):
        return None


def should_apply_intraday_filter(*, as_of: str, now=None) -> bool:
    """隔日盤中才篩；同基準日盤後重看＝全名單。"""
    from config import taipei_now
    from live_quote import is_live_merge_window

    day = _ymd(as_of)
    if not day:
        return False
    now = now or taipei_now()
    today = now.strftime("%Y%m%d")
    if today <= day:
        return False
    return bool(is_live_merge_window(now=now))


def _still_leave_zero_live(
    db_path: str,
    sid: str,
    *,
    live_price: float,
    frames: Dict[str, Any],
) -> bool:
    """現價複核：買點（leave_zero）仍在。買點消失＝False。"""
    from decision_card_signals import (
        cal60_low_close_at,
        card_alerts_for_df,
        leave_zero_screen_ok,
        profit_pct_cal60_series,
    )

    df = frames.get(sid)
    if df is None or len(df) < 2:
        return False
    try:
        from wayne_navigator import frame_for_cal60_profit

        profit_df = frame_for_cal60_profit(df, db_path)
        profits = profit_pct_cal60_series(profit_df)
        floor = float(cal60_low_close_at(profit_df, -1) or 0)
        official_pt = float(profits.iloc[-1])
        _ya, ta_off = card_alerts_for_df(profit_df)
    except Exception:
        return False
    if floor <= 0 or live_price <= 0:
        return False
    live_profit = round((float(live_price) - floor) / floor * 100.0, 1)
    today_alert = "60低" if float(live_price) <= floor * 1.005 else "No"
    ok, _ = leave_zero_screen_ok(
        official_pt,
        live_profit,
        yest_alert=ta_off,
        today_alert=today_alert,
    )
    return bool(ok)


_EMERGING_QUOTE_SOURCES = frozenset(
    {"tpex_esb_live", "tpex_esb", "tpex_esb_openapi"}
)


def _quote_source_is_emerging(src: str) -> bool:
    """掃檔標成 emerging_quotes（含 SCAN_KIND| 前綴）才算興櫃柱，不是上市櫃日 K。"""
    parts = [p.strip() for p in str(src or "").split("|") if p.strip()]
    return "emerging_quotes" in parts


def _emerging_ids(db_path: str, rows: Sequence[Dict[str, Any]]) -> Set[str]:
    """名單裡走興櫃日表的代號。quote_source 已標的不再查庫。"""
    out: Set[str] = set()
    rest: List[str] = []
    for row in rows or []:
        sid = str((row or {}).get("stock_id") or "").strip()
        if not sid:
            continue
        if _quote_source_is_emerging(str((row or {}).get("quote_source") or "")):
            out.add(sid)
        else:
            rest.append(sid)
    if not rest:
        return out
    conn = sqlite3.connect(db_path)
    try:
        ph = ",".join("?" * len(rest))
        try:
            for sid, mt in conn.execute(
                f"SELECT stock_id, market_type FROM stock_universe "
                f"WHERE stock_id IN ({ph})",
                rest,
            ):
                if str(mt or "").upper() in ("EM", "EMERGING", "ESB"):
                    out.add(str(sid))
        except sqlite3.OperationalError:
            pass
        daily: Dict[str, int] = {}
        em: Dict[str, int] = {}
        try:
            for sid, n in conn.execute(
                f"SELECT stock_id, COUNT(*) FROM daily_quotes "
                f"WHERE stock_id IN ({ph}) GROUP BY stock_id",
                rest,
            ):
                daily[str(sid)] = int(n or 0)
        except sqlite3.OperationalError:
            pass
        try:
            for sid, n in conn.execute(
                f"SELECT stock_id, COUNT(*) FROM emerging_quotes "
                f"WHERE stock_id IN ({ph}) GROUP BY stock_id",
                rest,
            ):
                em[str(sid)] = int(n or 0)
        except sqlite3.OperationalError:
            pass
        for sid in rest:
            if sid in out:
                continue
            if daily.get(sid, 0) < 5 and em.get(sid, 0) >= 5:
                out.add(sid)
    finally:
        conn.close()
    return out


def _load_emerging_close_frames(
    db_path: str, codes: Sequence[str], as_of: str
) -> Dict[str, Any]:
    """興櫃複核柱：emerging_quotes 收到基準日為止。不含當日未收，也不讀 daily_quotes。"""
    from datetime import datetime, timedelta

    ids = [str(c).strip() for c in codes if str(c).strip()]
    day = _ymd(as_of)
    if not ids or not day:
        return {}
    try:
        import pandas as pd
    except Exception:
        return {}
    try:
        lo = (datetime.strptime(day, "%Y%m%d") - timedelta(days=90)).strftime("%Y%m%d")
    except ValueError:
        lo = ""
    conn = sqlite3.connect(db_path)
    try:
        ph = ",".join("?" * len(ids))
        params: List[Any] = list(ids) + [day]
        extra = ""
        if lo:
            extra = " AND REPLACE(date,'-','') >= ?"
            params.append(lo)
        try:
            df = pd.read_sql_query(
                f"""
                SELECT stock_id, date, open, high, low, close, volume, turnover_k
                FROM emerging_quotes
                WHERE stock_id IN ({ph})
                  AND REPLACE(date,'-','') <= ?{extra}
                ORDER BY stock_id, date
                """,
                conn,
                params=params,
            )
        except Exception:
            return {}
    finally:
        conn.close()
    if df is None or df.empty:
        return {}
    df["date"] = df["date"].astype(str).str.replace("-", "", regex=False)
    out: Dict[str, Any] = {}
    for sid, g in df.groupby("stock_id"):
        g = g.reset_index(drop=True)
        if str(g["date"].iloc[-1] or "")[:8] != day:
            continue
        out[str(sid)] = g
    return out


def _fetch_emerging_official_quotes(codes: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """興櫃現價只認櫃買官方日均價。沒有均價就不填，不准改問上市櫃 MIS。"""
    ids = [str(c).strip() for c in codes if str(c).strip()]
    if not ids:
        return {}
    try:
        from live_quote import fetch_emerging_tpex_quote
    except Exception:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for sid in ids:
        try:
            rt = fetch_emerging_tpex_quote(sid) or {}
        except Exception:
            continue
        src = str(rt.get("source") or "")
        if src not in _EMERGING_QUOTE_SOURCES:
            continue
        raw = rt.get("avg_price")
        if raw is None:
            raw = rt.get("close")
        try:
            px = float(raw)
        except (TypeError, ValueError):
            continue
        if px <= 0:
            continue
        out[sid] = {
            "price": px,
            "close": px,
            "source": src,
            "emerging": True,
            "yesterday_close": rt.get("yesterday_close"),
            "update_time": rt.get("update_time") or "",
        }
    return out


def filter_intraday_from_roster(
    db_path: str,
    roster: Sequence[Dict[str, Any]],
    *,
    quotes: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """昨盤後勝率名單 → 買點仍在且現價更低才留；買點消失就不出現。

    興櫃用自己的官方日均價與 emerging_quotes 複核，產業篩沿用名單（AI 生態系）。
    沒有興櫃真報價就略過該檔，不准拿上市櫃價填。
    """
    rows = [r for r in (roster or []) if isinstance(r, dict) and str(r.get("stock_id") or "").strip()]
    if not rows:
        return []
    from screening_engine import ScreeningEngine

    engine = ScreeningEngine(db_path)
    as_of = _ymd(rows[0].get("as_of")) or _ymd(engine.get_latest_trading_date())
    em_ids = _emerging_ids(db_path, rows)
    listed_codes = [
        str(r["stock_id"]).strip()
        for r in rows
        if str(r["stock_id"]).strip() not in em_ids
    ]
    em_codes = [str(r["stock_id"]).strip() for r in rows if str(r["stock_id"]).strip() in em_ids]
    frames: Dict[str, Any] = {}
    if listed_codes:
        frames.update(engine._load_close_frames(listed_codes, as_of) or {})
    if em_codes:
        frames.update(_load_emerging_close_frames(db_path, em_codes, as_of))
    if quotes is None:
        live_quotes: Dict[str, Dict[str, Any]] = {}
        if listed_codes:
            try:
                from midday_review import fetch_mis_batch

                live_quotes.update(fetch_mis_batch(listed_codes, db_path) or {})
            except Exception:
                pass
        if em_codes:
            live_quotes.update(_fetch_emerging_official_quotes(em_codes))
    else:
        live_quotes = {}
        for sid, q in (quotes or {}).items():
            if sid in em_ids:
                src = str((q or {}).get("source") or "")
                if src not in _EMERGING_QUOTE_SOURCES and not (q or {}).get("emerging"):
                    continue
            if q:
                live_quotes[str(sid)] = q
        missing_em = [sid for sid in em_codes if sid not in live_quotes]
        if missing_em:
            live_quotes.update(_fetch_emerging_official_quotes(missing_em))
    out: List[Dict[str, Any]] = []
    for row in rows:
        sid = str(row.get("stock_id") or "").strip()
        try:
            pick_close = float(row.get("pick_close") if row.get("pick_close") is not None else row.get("close"))
        except (TypeError, ValueError):
            continue
        if pick_close <= 0:
            continue
        q = (live_quotes or {}).get(sid) or {}
        raw_px = q.get("price") if q.get("price") is not None else q.get("close")
        if raw_px is None:
            continue
        try:
            price = float(raw_px)
        except (TypeError, ValueError):
            continue
        if price <= 0 or price >= pick_close:
            continue
        if not _still_leave_zero_live(db_path, sid, live_price=price, frames=frames):
            continue
        item = dict(row)
        item["live_price"] = price
        item["close"] = price
        out.append(item)
    return out


def apply_suggest_paint(
    db_path: str,
    rows: Sequence[Dict[str, Any]],
    *,
    as_of: str = "",
) -> List[Dict[str, Any]]:
    """建議哪檔過閘篩（vol_own_mid）：命中才進推薦，可多檔；空則退回原列。

    roster 落檔仍是完整 AI leave_zero；本函式只改話筒／推播／AI 建議臉。
    不准改 leave_zero 公式、不准硬標優先 1～2 檔。
    """
    try:
        from winrate_volzone_filter_verify import paint_suggest_rows

        painted, _meta = paint_suggest_rows(db_path, rows, as_of=as_of)
        return list(painted)
    except Exception:
        logger.debug("勝率建議篩略過，退回整包", exc_info=True)
        return list(rows or [])


def resolve_button_rows(
    db_path: str,
    *,
    now=None,
    quotes: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[str, List[Dict[str, Any]], str]:
    """按鈕按下：回 (as_of, rows, mode)。mode＝full|filter|empty。

    優先用最新完整官方收基準日；當日 roster 缺／掃版本舊就當場補掃再建檔。
    回傳列已套建議哪檔過閘篩（空命中退回整包）。
    """
    complete = ""
    try:
        from import_health import latest_complete_quote_date

        complete = _ymd(latest_complete_quote_date(db_path))
    except Exception:
        complete = ""
    as_of = complete or latest_roster_as_of(db_path)
    if not as_of:
        return "", [], "empty"
    if complete and not roster_is_current(db_path, complete):
        as_of, roster = ensure_winrate_roster(db_path, as_of=complete)
    else:
        roster = load_winrate_roster(db_path, as_of)
    if not as_of:
        return "", [], "empty"
    if should_apply_intraday_filter(as_of=as_of, now=now):
        filtered = filter_intraday_from_roster(db_path, roster, quotes=quotes)
        return as_of, apply_suggest_paint(db_path, filtered, as_of=as_of), "filter"
    return as_of, apply_suggest_paint(db_path, roster, as_of=as_of), "full"


def _pair_cache_dir(charts_dir: str, as_of: str) -> str:
    day = _ymd(as_of)
    return os.path.join(
        charts_dir or ".",
        _PAIR_CACHE_DIRNAME,
        SCAN_KIND,
        day or "none",
    )


def _cache_pair_paths(cache_dir: str, stock_id: str) -> Tuple[str, str]:
    sid = str(stock_id or "").strip()
    return (
        os.path.join(cache_dir, f"{sid}_vz.jpg"),
        os.path.join(cache_dir, f"{sid}_card.jpg"),
    )


def cached_winrate_pair(charts_dir: str, as_of: str, stock_id: str) -> Tuple[str, str]:
    """同基準日磁碟快取（壓力區＋高低卡）。兩張都在才算命中，命中不准再畫。"""
    day = _ymd(as_of)
    sid = str(stock_id or "").strip()
    if not day or not sid:
        return "", ""
    vz, card = _cache_pair_paths(_pair_cache_dir(charts_dir, day), sid)
    if _cache_file_ok(vz) and _cache_file_ok(card, min_bytes=8_000):
        return vz, card
    return "", ""


async def chain_roster_slots(
    count: int,
    load: Callable[[int], Awaitable[Any]],
    send: Callable[[int, Any], Awaitable[None]],
) -> None:
    """勝率名單：一檔 paint 完才開始下一檔 paint；下一檔 load 與上一檔送圖重疊。

    後面的代號不准排在「上一檔畫完＋傳完」之後才開始準備。不准兩檔同時 paint
    （load 必須在上一檔 load 結束後才啟動）。
    """
    n = int(count or 0)
    if n <= 0:
        return
    pending: Optional[asyncio.Task] = asyncio.ensure_future(load(0))
    for i in range(n):
        item = await pending
        pending = asyncio.ensure_future(load(i + 1)) if i + 1 < n else None
        await send(i, item)


def _cache_file_ok(path: str, *, min_bytes: int = 20_000) -> bool:
    try:
        return bool(path) and os.path.isfile(path) and os.path.getsize(path) >= int(min_bytes)
    except OSError:
        return False


def _copy_into(src: str, dest: str) -> str:
    if not src or not os.path.isfile(src):
        return ""
    if os.path.abspath(src) == os.path.abspath(dest):
        return dest
    parent = os.path.dirname(dest)
    if parent:
        os.makedirs(parent, exist_ok=True)
    try:
        shutil.copy2(src, dest)
        return dest if os.path.isfile(dest) else src
    except Exception:
        return src


def warm_winrate_cards(
    db_path: str,
    rows: Sequence[Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """平行預熱高低卡（掃完／出圖前）。掃版過程 memo 可能被擠掉，這裡補回本頁。"""
    from wayne_navigator import NavigatorEngine

    items = [
        str(r.get("stock_id") or "").strip()
        for r in (rows or [])
        if isinstance(r, dict) and str(r.get("stock_id") or "").strip()
    ]
    if not items:
        return {}

    def _one(sid: str) -> Tuple[str, Dict[str, Any]]:
        try:
            eng = NavigatorEngine(db_path)
            card = eng.get_decision_card(
                sid, lookback=20, merge_live=False, live_quote=None
            ) or {}
            if isinstance(card, dict):
                card.pop("_ohlc", None)
                if card.get("error"):
                    return sid, {}
                return sid, card
        except Exception:
            logger.exception("勝率買點預熱高低卡失敗 code=%s", sid)
        return sid, {}

    out: Dict[str, Dict[str, Any]] = {}
    workers = max(1, min(_PAGE_PREPARE_WORKERS, len(items)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for sid, card in pool.map(_one, items):
            out[sid] = card if isinstance(card, dict) else {}
    return out


def render_page_pairs(
    db_path: str,
    rows: Sequence[Dict[str, Any]],
    *,
    charts_dir: str = "",
    uid: str = "winrate",
    as_of: str = "",
    reuse_cache: bool = True,
) -> List[Tuple[str, str, str]]:
    """一頁（≤15）壓力區＋高低卡：快取重用；冷路徑串行 paint。

    回傳與 rows 同序的 (vz_path, card_path, caption_name)；失敗格空字串。
    同 as_of＋SCAN_KIND 的官方日圖跨人共用磁碟快取；uid 只影響工作檔名，不拆內容。
    """
    from vol_zone_chart import (
        prepare_volume_zone,
        render_volume_zone_result,
        try_lookup_vol_memo,
    )
    from wayne_navigator import (
        render_decision_card_png,
        run_mpl_paint,
        try_decision_card_memo,
    )

    charts = charts_dir or os.path.join(os.path.dirname(db_path) or ".", "charts")
    os.makedirs(charts, exist_ok=True)
    safe_uid = str(uid or "winrate").replace("/", "_")[:32]
    day = _ymd(as_of) or _ymd((rows[0] or {}).get("as_of") if rows else "")
    cache_dir = _pair_cache_dir(charts, day) if day else ""
    if cache_dir:
        os.makedirs(cache_dir, exist_ok=True)
    # 盤中：不准吃／寫當日收盤磁碟快取（會假即時）；休市仍走 wr_pair_cache 加速
    live_on = False
    try:
        from live_quote import is_live_merge_window

        live_on = bool(is_live_merge_window())
    except Exception:
        live_on = False
    use_disk = bool(reuse_cache and cache_dir and not live_on)

    jobs: List[Dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            jobs.append({"sid": "", "name": "", "skip": True})
            continue
        sid = str(row.get("stock_id") or "").strip()
        name = str(row.get("stock_name") or row.get("name") or "")
        if not sid:
            jobs.append({"sid": "", "name": name, "skip": True})
            continue
        vz_work = os.path.join(charts, f"{sid}_wr_vz_{safe_uid}.jpg")
        card_work = os.path.join(charts, f"{sid}_wr_card_{safe_uid}.jpg")
        cvz = ccard = ""
        if use_disk:
            cvz, ccard = _cache_pair_paths(cache_dir, sid)
        jobs.append(
            {
                "sid": sid,
                "name": name,
                "vz_work": vz_work,
                "card_work": card_work,
                "cache_vz": cvz,
                "cache_card": ccard,
                "skip": False,
            }
        )
    if not jobs:
        return []

    out: List[Tuple[str, str, str]] = [("", "", "")] * len(jobs)
    need_idx: List[int] = []
    for i, job in enumerate(jobs):
        if job.get("skip"):
            out[i] = ("", "", str(job.get("name") or ""))
            continue
        cvz, ccard = job["cache_vz"], job["cache_card"]
        if (
            use_disk
            and _cache_file_ok(cvz)
            and _cache_file_ok(ccard, min_bytes=8_000)
        ):
            vpath = _copy_into(cvz, job["vz_work"])
            cpath = _copy_into(ccard, job["card_work"])
            out[i] = (vpath, cpath, job["name"] or job["sid"])
        else:
            need_idx.append(i)

    if not need_idx:
        return out

    # 冷路徑串行 paint：壓力區與高低卡不准執行緒重疊搶 FreeType
    #（#489 曾讓「下一檔壓區∥上一檔卡」互踩，查股上詮／大立光等同業列多的圖較易中）。
    # 整頁加速靠磁碟 wr_pair_cache（休市）＋ memo；盤中疊價不准寫進日快取。
    from wayne_navigator import NavigatorEngine

    eng = NavigatorEngine(db_path)
    for i in need_idx:
        job = jobs[i]
        sid = job["sid"]
        card: Dict[str, Any] = {}
        try:
            card = eng.get_decision_card(
                sid,
                lookback=20,
                merge_live=bool(live_on),
                live_quote=None,
            ) or {}
            if isinstance(card, dict):
                card.pop("_ohlc", None)
                if card.get("error"):
                    card = {}
            else:
                card = {}
        except Exception:
            logger.exception("勝率買點高低卡失敗 code=%s", sid)
            card = {}
        name = str(
            (card.get("stock_name") or card.get("name") or job["name"] or sid)
            if card
            else (job["name"] or sid)
        )
        vpath = ""
        try:
            # 補官方量／180 日訊號在 paint worker 外：不准一檔大量區的網路抓取占住
            # 唯一畫布執行緒，把下一檔的圖卡在後面越等越久。
            pack = prepare_volume_zone(
                sid,
                name,
                db_path,
                job["vz_work"],
            )
            warm_vz = try_lookup_vol_memo(
                pack,
                job["vz_work"],
                card=card or None,
                db_path=db_path,
            )
            if warm_vz and warm_vz[0]:
                vpath = str(warm_vz[0] or "")
            else:
                nav_signal_work = None
                if pack:
                    try:
                        from wayne_navigator import _load_ohlc

                        nav_signal_work = _load_ohlc(sid, db_path, 180)
                    except Exception:
                        logger.debug(
                            "勝率買點導航柱預載略過 code=%s", sid, exc_info=True
                        )
                        nav_signal_work = None
                vpath, _cap = run_mpl_paint(
                    render_volume_zone_result,
                    sid,
                    name,
                    db_path,
                    job["vz_work"],
                    card=card or None,
                    with_nav_signals=True,
                    with_ma5_ma10=True,  # 與查股／壓撐同一新臉（5／10／月／季）
                    pack=pack,
                    nav_signal_work=nav_signal_work,
                )
        except Exception:
            logger.exception("勝率買點壓力區失敗 code=%s", sid)
            vpath = ""
        cpath = ""
        if card:
            try:
                cpath = try_decision_card_memo(card, job["card_work"]) or ""
                if not cpath:
                    cpath = str(
                        run_mpl_paint(
                            render_decision_card_png, card, job["card_work"]
                        )
                        or ""
                    )
            except Exception:
                logger.exception("勝率買點決策卡 PNG 失敗 code=%s", sid)
                cpath = ""
        # 盤中即時臉不准寫進日快取（會毒跨人／下一次假收）
        if use_disk and not (isinstance(card, dict) and card.get("is_live")):
            if _cache_file_ok(vpath):
                _copy_into(vpath, job["cache_vz"])
            if _cache_file_ok(cpath, min_bytes=8_000):
                _copy_into(cpath, job["cache_card"])
        out[i] = (str(vpath or ""), cpath, name)
    return out


def render_stock_pair(
    db_path: str,
    stock_id: str,
    stock_name: str = "",
    *,
    charts_dir: str = "",
    uid: str = "winrate",
    as_of: str = "",
    reuse_cache: bool = True,
) -> Tuple[str, str, str]:
    """壓力區間圖＋高低溫度卡。回 (vol_path, card_path, caption_name)。"""
    pairs = render_page_pairs(
        db_path,
        [{"stock_id": stock_id, "stock_name": stock_name, "as_of": as_of}],
        charts_dir=charts_dir,
        uid=uid,
        as_of=as_of,
        reuse_cache=reuse_cache,
    )
    if not pairs:
        return "", "", ""
    return pairs[0]


def pair_gap_html(
    stock_id: str,
    stock_name: str = "",
    *,
    is_last: bool,
    has_volume: bool,
    has_card: bool,
) -> str:
    """兩張圖都沒畫出來、又不是最後一檔時，補一句這檔略過。"""
    if is_last or has_volume or has_card:
        return ""
    from html import escape as html_escape

    sid = str(stock_id or "").strip()
    name = str(stock_name or "").strip()
    label = html_escape(name or sid)
    return f"<b>{html_escape(sid)}</b> {label}　這檔略過"


def header_html(as_of: str, total: int, *, mode: str = "full", offset: int = 0) -> str:
    from html import escape as html_escape

    day = _ymd(as_of)
    day_disp = f"{day[4:6]}/{day[6:8]}" if len(day) == 8 else day
    if total <= 0:
        return EMPTY_MSG
    start = int(offset) + 1
    end = min(int(offset) + PAGE_SIZE, total)
    # 話筒臉＝apply_suggest_paint 後（可少於完整 leave_zero）；靜默凍仍是整包。
    if mode == "filter":
        mode_note = "隔日盤中篩・建議篩後（現價更低）・藍▲紅框還在才動手"
    elif mode == "morning":
        mode_note = "06:30 早報・大量撐壓圖（藍▲紅框）・要買看這＋箭頭還在"
    else:
        # 話筒執行臉：剛離零母體收成 AI 生態系＋圖上藍▲紅框仍在的子集
        mode_note = "剛離零可執行子集（AI＋藍▲紅框）・要買看這"
    return (
        f"<b>勝率買點</b>　基準日 {html_escape(day_disp)}　"
        f"{start}–{end}/{total}　<i>{html_escape(mode_note)}</i>"
    )


def silent_remember_roster(db_path: str, as_of: str = "", rows: Optional[Sequence[Dict[str, Any]]] = None) -> int:
    """盤後勝率名單靜默凍進 live_judge（官方柱）。空名單不算。失敗吞掉。不准改買訊。"""
    day = _ymd(as_of)
    items = list(rows) if rows is not None else load_winrate_roster(db_path, day)
    if not day:
        day = latest_roster_as_of(db_path)
    if not day or not items:
        return 0
    payload: List[Dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        sid = str(it.get("stock_id") or it.get("code") or "").strip()
        if not sid or sid == "__empty__":
            continue
        row = dict(it)
        row["stock_id"] = sid
        row["bucket_key"] = KIND_ROSTER
        row["why"] = "leave_zero"
        payload.append(row)
    if not payload:
        return 0
    try:
        from judge_tape import remember_rows

        return int(
            remember_rows(
                db_path,
                KIND_ROSTER,
                payload,
                as_of=day,
                pick="rule",
                src="winrate",
            )
            or 0
        )
    except Exception:
        return 0


def _roster_ohlcv_map(
    db_path: str, roster_day: str, sids: Sequence[str]
) -> Dict[str, Dict[str, float]]:
    """訊號日官方開高低收＋量。盤中篩當日柱未收時用來湊齊落檔。"""
    day = _ymd(roster_day)
    want = [str(s).strip() for s in sids if str(s or "").strip()]
    out: Dict[str, Dict[str, float]] = {}
    if not db_path or not day or not want or not os.path.isfile(db_path):
        return out
    try:
        conn = sqlite3.connect(db_path, timeout=8.0)
        try:
            marks = ",".join("?" * len(want))
            rows = conn.execute(
                f"""
                SELECT stock_id, open, high, low, close, volume
                FROM daily_quotes
                WHERE REPLACE(CAST(date AS TEXT),'-','')=? AND stock_id IN ({marks})
                """,
                [day, *want],
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        return out
    for sid, o, h, l, c, v in rows:
        code = str(sid or "").strip()
        if not code:
            continue
        try:
            bar = {
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(c),
                "volume": float(v),
            }
        except (TypeError, ValueError):
            continue
        out[code] = bar
    return out


def silent_remember_filter(
    db_path: str,
    *,
    roster_as_of: str,
    kept: Sequence[Dict[str, Any]],
    filter_as_of: str = "",
) -> int:
    """隔日盤中篩結果靜默凍：只記仍在且現價更低的真代號。失敗吞掉。

    盤中 filter 日官方柱未收：用訊號日（roster）官方開高低收＋量湊齊落檔，
    close／px 仍用現價（live_price）。不准假數、不准改買訊。
    """
    day = _ymd(filter_as_of)
    if not day:
        try:
            from config import taipei_today_str

            day = _ymd(taipei_today_str())
        except Exception:
            day = ""
    roster_day = _ymd(roster_as_of)
    payload: List[Dict[str, Any]] = []
    for it in kept or []:
        if not isinstance(it, dict):
            continue
        sid = str(it.get("stock_id") or it.get("code") or "").strip()
        if not sid:
            continue
        row = dict(it)
        row["stock_id"] = sid
        row["bucket_key"] = KIND_FILTER
        row["src_as_of"] = roster_day
        row["why"] = "leave_zero_still"
        if row.get("live_price") is not None and row.get("close") is None:
            row["close"] = row.get("live_price")
        payload.append(row)
    if not day or not payload:
        return 0
    # 盤中未收不當收：filter 日可能沒完整柱 → 貼訊號日官方 OHLCV
    if roster_day:
        bars = _roster_ohlcv_map(
            db_path, roster_day, [str(r.get("stock_id") or "") for r in payload]
        )
        for row in payload:
            bar = bars.get(str(row.get("stock_id") or "")) or {}
            if not bar:
                continue
            for key in ("open", "high", "low", "volume"):
                if row.get(key) is None and bar.get(key) is not None:
                    row[key] = bar[key]
            if row.get("close") is None and bar.get("close") is not None:
                row["close"] = bar["close"]
    try:
        from judge_tape import remember_rows

        return int(
            remember_rows(
                db_path,
                KIND_FILTER,
                payload,
                as_of=day,
                pick=roster_day or "rule",
                src="winrate_filter",
            )
            or 0
        )
    except Exception:
        return 0


def silent_remember_non_ai_ctrl(
    db_path: str,
    as_of: str,
    rows: Sequence[Dict[str, Any]],
) -> int:
    """非 AI 生態系靜默對照（live 已刪不推）。空不算。失敗吞掉。不准改買訊。"""
    day = _ymd(as_of)
    payload: List[Dict[str, Any]] = []
    for it in rows or []:
        if not isinstance(it, dict):
            continue
        sid = str(it.get("stock_id") or it.get("code") or "").strip()
        if not sid or sid == "__empty__":
            continue
        row = dict(it)
        row["stock_id"] = sid
        row["bucket_key"] = KIND_NON_AI_CTRL
        row["why"] = "non_ai_ctrl"
        payload.append(row)
    if not day or not payload:
        return 0
    try:
        from judge_tape import remember_rows

        return int(
            remember_rows(
                db_path,
                KIND_NON_AI_CTRL,
                payload,
                as_of=day,
                pick="rule",
                src="winrate_non_ai",
            )
            or 0
        )
    except Exception:
        return 0