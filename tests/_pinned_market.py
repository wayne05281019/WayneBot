# -*- coding: utf-8 -*-
"""production_db 測試釘死固定歷史日：CI 每天換新庫，不准讓盤勢（暴跌／反轉）滾掉斷言。"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

PIN_YMD = "20261204"


def pinned_twii_pack(db_path: str, out: str, pin: str = PIN_YMD) -> Optional[Dict[str, Any]]:
    """加權官方柱截到 pin 日的大量區 pack；不帶 db_path，不補抓、不讀尖端命名軌。"""
    from vol_zone_chart import (
        load_official_ohlc,
        lookup_vol_ensure_days,
        official_work,
        prepare_volume_zone,
    )

    raw = load_official_ohlc("TWII", db_path, lookup_vol_ensure_days() + 60)
    if raw is None or raw.empty:
        return None
    raw = raw[raw["date"].astype(str).str.replace("-", "").str[:8] <= pin]
    work = official_work(raw)
    return prepare_volume_zone("TWII", "加權", None, out, preloaded_work=work)


def render_pinned_market_vol_zone(db_path: str, out: str, pin: str = PIN_YMD) -> Tuple[str, str]:
    """同 build_market_vol_zone_chart 的開關（平行軌＋五日十日、不疊導航），只是柱截到 pin 日。"""
    from vol_zone_chart import render_volume_zone_result

    pack = pinned_twii_pack(db_path, out, pin)
    if not pack:
        return "", ""
    return render_volume_zone_result(
        "TWII",
        "加權",
        db_path=None,
        save_path=out,
        pack=pack,
        with_nav_signals=False,
        lookup_portrait=False,
        with_parallel_channel=True,
        with_ma5_ma10=True,
    )
