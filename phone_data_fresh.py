# -*- coding: utf-8 -*-
"""話筒各鈕共用：交易資料必須連到最新開市日（未開盤才准停在上一完整日）。

涵蓋：上市／上櫃／興櫃日K、三大法人、加權、台指／電子日夜盤、美股四大現金指數。
不准靜默用過期柱當「現在」。缺資料要標落後，並在時限內嘗試補齊。
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger("WayneBot.PhoneDataFresh")


def _ymd(raw: Any) -> str:
    s = str(raw or "").replace("-", "").replace("/", "")[:8]
    return s if len(s) == 8 and s.isdigit() else ""


def desk_freshness(db_path: str, *, now=None) -> Dict[str, Any]:
    """回傳各源最新日與是否落後 fuse_end（盤後應齊的完整日）。"""
    from config import taipei_now
    from import_health import latest_complete_emerging_date, latest_complete_quote_date
    from money_flow import latest_chip_quote_date
    from trading_calendar import (
        format_trading_date_zh,
        fuse_end_trading_date,
        tw_session_phase,
    )

    press = now or taipei_now()
    fuse = _ymd(fuse_end_trading_date(press))
    quote = _ymd(latest_complete_quote_date(db_path, now=press) or "")
    chip = _ymd(latest_chip_quote_date(db_path) or "")
    em = ""
    try:
        em = _ymd(latest_complete_emerging_date(db_path, now=press) or "")
    except Exception:
        em = ""
    phase = tw_session_phase(press)
    # 盤中／開盤前：fuse 常＝昨完整日；落後＝quote < fuse
    # 盤後 after：應追上 fuse
    quote_lag = bool(fuse and quote and quote < fuse)
    chip_lag = bool(quote and chip and chip < quote) or (
        bool(fuse and chip and chip < fuse and phase in ("after", "open"))
    )
    gaps: List[str] = []
    if quote_lag:
        gaps.append(
            f"現貨完整日 {format_trading_date_zh(quote)}＜應齊 {format_trading_date_zh(fuse)}"
        )
    if chip_lag:
        ref = quote or fuse
        gaps.append(
            f"法人有料日 {format_trading_date_zh(chip) if chip else '無'}"
            f"＜現貨 {format_trading_date_zh(ref)}"
        )
    if em and quote and em < quote:
        gaps.append(
            f"興櫃 {format_trading_date_zh(em)}＜現貨 {format_trading_date_zh(quote)}"
        )
    lag_html = ""
    if gaps:
        lag_html = "<i>" + "；".join(gaps) + "。正在／待盤後補齊，不准當最新定稿。</i>"
    return {
        "ok": not gaps,
        "fuse_cap": fuse,
        "quote_as": quote,
        "chip_as": chip,
        "emerging_as": em,
        "phase": phase,
        "quote_lag": quote_lag,
        "chip_lag": chip_lag,
        "gaps": gaps,
        "lag_html": lag_html,
    }


def ensure_desk_fresh(
    db_path: str,
    *,
    now=None,
    budget_sec: float = 90.0,
    heal_quotes: bool = True,
    heal_chips: bool = True,
    heal_us: bool = True,
) -> Dict[str, Any]:
    """按鈕入口：若落後 fuse_end，在時限內補現貨／法人／美股。失敗仍回 freshness。"""
    from config import taipei_now
    from trading_calendar import iter_tw_open_days

    press = now or taipei_now()
    t0 = time.monotonic()
    snap = desk_freshness(db_path, now=press)
    actions: List[str] = []

    def _left() -> float:
        return float(budget_sec) - (time.monotonic() - t0)

    fuse = snap.get("fuse_cap") or ""
    quote = snap.get("quote_as") or ""

    if heal_quotes and snap.get("quote_lag") and fuse and _left() > 20:
        try:
            from data_fetcher import DataFetcher

            fetcher = DataFetcher(db_path)
            start = quote or fuse
            days = iter_tw_open_days(start, fuse)
            # 含 start 若該日 thin 也要重抓
            for d in days:
                if _left() < 15:
                    actions.append("quote_budget")
                    break
                try:
                    n = int(fetcher.update_daily_market_data(d, skip_repair=True) or 0)
                    actions.append(f"quote:{d}:{n}")
                except Exception as e:
                    actions.append(f"quote_err:{d}:{type(e).__name__}")
                    logger.warning("補現貨失敗 %s: %s", d, e)
            try:
                from import_health import clear_complete_date_cache

                clear_complete_date_cache(db_path)
            except Exception:
                pass
        except Exception as e:
            actions.append(f"quote_setup_err:{type(e).__name__}")
            logger.warning("補現貨啟動失敗: %s", e)

    snap2 = desk_freshness(db_path, now=press)
    quote2 = snap2.get("quote_as") or quote
    fuse2 = snap2.get("fuse_cap") or fuse

    if heal_chips and (snap2.get("chip_lag") or snap.get("chip_lag")) and _left() > 10:
        try:
            from chips import update_chips_for_date

            chip0 = _ymd(snap2.get("chip_as") or snap.get("chip_as") or "")
            start = chip0 or quote2
            end = quote2 or fuse2
            if start and end and start <= end:
                for d in iter_tw_open_days(start, end):
                    if _left() < 8:
                        actions.append("chip_budget")
                        break
                    try:
                        n = int(update_chips_for_date(db_path, d) or 0)
                        actions.append(f"chip:{d}:{n}")
                    except Exception as e:
                        actions.append(f"chip_err:{d}:{type(e).__name__}")
            try:
                from money_flow import clear_flow_html_cache

                clear_flow_html_cache()
            except Exception:
                pass
        except Exception as e:
            actions.append(f"chip_setup_err:{type(e).__name__}")
            logger.warning("補法人失敗: %s", e)

    if heal_us and _left() > 5:
        try:
            from taiwan_market import resolve_market_as_of
            from us_overnight import refresh_us_for_market_page

            as_of = resolve_market_as_of(db_path, None) or fuse2 or quote2
            if as_of:
                us = refresh_us_for_market_page(db_path, as_of) or {}
                actions.append(
                    f"us:{as_of}:{us.get('regime') or us.get('ok')}"
                )
        except Exception as e:
            actions.append(f"us_err:{type(e).__name__}")
            logger.debug("補美股略過: %s", e)

    # 夜盤／期貨：台指＋電子都補到現金基準對應的最新夜盤標籤
    if _left() > 5:
        try:
            from taiwan_market import resolve_futures_night, resolve_market_as_of

            as_of = resolve_market_as_of(db_path, None) or fuse2
            if as_of:
                for sym in ("TX", "TE"):
                    if _left() < 3:
                        break
                    resolve_futures_night(db_path, as_of, symbol=sym, now=press)
                actions.append(f"fut_night:{as_of}")
        except Exception as e:
            actions.append(f"fut_err:{type(e).__name__}")
            logger.debug("補夜盤略過: %s", e)

    final = desk_freshness(db_path, now=press)
    final["actions"] = actions
    final["elapsed_sec"] = round(time.monotonic() - t0, 2)
    final["healed"] = bool(actions)
    return final


def lag_line_for_phone(fresh: Optional[Dict[str, Any]]) -> str:
    """話筒一行落後說明（HTML 已 escape 友善的 <i>）。"""
    if not fresh:
        return ""
    return str(fresh.get("lag_html") or "").strip()
