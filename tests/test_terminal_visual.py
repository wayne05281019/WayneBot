# -*- coding: utf-8 -*-
"""無頭瀏覽器：2408／7717 終端要畫出波浪，編碼庫要收齊中文名稱與公式。"""
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

pytestmark = pytest.mark.production_db

_PATTERNS = (
    "W底／雙重底", "三重底", "頭肩底", "複合頭肩底", "圓弧底", "杯柄", "V轉底", "島狀反轉底",
    "M頭／雙重頂", "三重頂", "頭肩頂", "複合頭肩頂", "圓弧頂", "鑽石頂", "擴散喇叭", "倒V頂",
    "島狀反轉頂", "對稱三角", "上升三角", "下降三角", "引導楔形", "終結楔形",
    "多頭旗型", "空頭旗型", "區間箱型", "破底翻觀察",
)
_WAVES = (
    "多頭五浪推動", "延伸浪", "失敗第五浪", "空頭五浪主跌", "大浪(2)回測", "底部 A-B-C 反彈",
    "三波段修正 A-B-C", "B波量縮假跌破後穿頭", "引導楔形", "終結楔形", "黃金分割箱型",
    "爆量區間防線", "除權息跳空豁免", "經典型態",
)
_SUBS = ("鋸齒修正", "一般平台", "擴張平台", "奔走平台", "雙鋸齒", "收斂三角", "五小波", "雙三複合", "三三複合")
_W4 = ("標準 A-B-C", "失敗 C", "收斂三角 4-a～4-e", "3-3-5 平台", "測底已撤")
_TOKEN = "visual-gate"


def _latest_trade_day(db_path: str, sid: str) -> str:
    """畫布只畫已收盤柱；16:30 前庫裡若已有今日列，仍以 fuse_end 日為準。"""
    import sqlite3

    from trading_calendar import fuse_end_trading_date

    con = sqlite3.connect(db_path)
    try:
        row = con.execute(
            "SELECT MAX(date) FROM daily_quotes WHERE stock_id=?",
            (sid,),
        ).fetchone()
        if not (row and row[0]):
            row = con.execute(
                "SELECT MAX(date) FROM emerging_quotes WHERE stock_id=?",
                (sid,),
            ).fetchone()
    finally:
        con.close()
    raw = str((row or [""])[0] or "").replace("-", "")[:8]
    cap = str(fuse_end_trading_date() or "").replace("-", "")[:8]
    if raw and cap and raw > cap:
        return cap
    return raw


def _audit(page, tf=None):
    page.wait_for_function(
        """(tf) => {
          const n = document.getElementById('audit');
          if (!n || !n.textContent || n.textContent.length < 3) return false;
          let a;
          try { a = JSON.parse(n.textContent); } catch (e) { return false; }
          if (a.sid && a.sid !== location.pathname.split('/').filter(Boolean).pop()) return false;
          if (tf && a.chartTf !== tf) return false;
          return (a.mainBars || 0) > 0;
        }""",
        arg=tf,
        timeout=15000,
    )
    return json.loads(page.locator("#audit").inner_text())


def _shot(page, name: str) -> None:
    import os
    import shutil

    folder = os.path.join(os.path.dirname(os.path.dirname(__file__)), "artifacts", "flagship_verify")
    os.makedirs(folder, exist_ok=True)
    os.makedirs("/opt/cursor/artifacts", exist_ok=True)
    dest = os.path.join(folder, name)
    page.screenshot(path=dest)
    shutil.copy2(dest, os.path.join("/opt/cursor/artifacts", name))


def test_terminal_canvas_and_catalog(production_db, monkeypatch, tmp_path):
    import shutil

    from playwright.sync_api import sync_playwright

    import main

    copy = tmp_path / "wayne_market.db"
    shutil.copy2(production_db, copy)
    monkeypatch.setenv("WAYNE_DB_PATH", str(copy))
    monkeypatch.delenv("DB_PATH", raising=False)
    monkeypatch.setenv("LIVE_TERMINAL_TOKEN", _TOKEN)
    monkeypatch.setenv("WAYNE_SKIP_POLLING", "1")
    from live_scenario_terminal import build_init

    build_init(str(copy), "2408")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), main.HealthHandler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                page = browser.new_page(viewport={"width": 1600, "height": 1200})
                for sid in ("2408", "7717", "1260"):
                    url = f"http://127.0.0.1:{port}/live/terminal/{sid}?tf=D&mag=60#{_TOKEN}"
                    page.goto(url, wait_until="domcontentloaded", timeout=15000)
                    daily = _audit(page, "D")
                    latest = _latest_trade_day(str(copy), sid)
                    title = page.locator("#name").inner_text()
                    assert "nan" not in title.lower(), (sid, title)
                    if sid == "1260":
                        assert title.startswith("富味鄉"), title
                    assert daily["last"] == latest, (sid, daily["last"], latest)
                    assert "定格" in daily["stamp"], (sid, daily["stamp"])
                    assert daily["stamp"].count(":") <= 1, (sid, daily["stamp"])
                    assert "broken_defense" not in daily["banner"]
                    assert "bear_exhaustion" not in daily["banner"]
                    if sid == "7717":
                        assert daily["flash"] != "broken_defense"
                    for tf in ("1", "15", "30", "60"):
                        page.goto(
                            f"http://127.0.0.1:{port}/live/terminal/{sid}?tf={tf}&mag={tf}#{_TOKEN}",
                            wait_until="domcontentloaded",
                            timeout=15000,
                        )
                        got = _audit(page, tf)
                        assert got["mainBars"] >= 5, (sid, tf, got["mainBars"])
                        assert got["magBars"] >= 5, (sid, tf, got["magBars"])
                        assert got["main"]["ink"] > 0, (sid, tf, "main")
                        assert got["mag"]["ink"] > 0, (sid, tf, "mag")
                        assert got["main"]["gold"] + got["main"]["blue"] > 0, (sid, tf, "main-wave")
                        assert got["mag"]["gold"] + got["mag"]["blue"] > 0, (sid, tf, "mag-wave")
                        _shot(page, f"terminal-{sid}-tf{tf}.png")
                    page.goto(
                        f"http://127.0.0.1:{port}/live/terminal/{sid}?tf=D&mag=30&lib=1#{_TOKEN}",
                        wait_until="domcontentloaded",
                        timeout=15000,
                    )
                    opened = _audit(page, "D")
                    assert opened["libOn"] is True
                    text = opened["libText"]
                    assert opened["catalog"] >= 21 + 14 + 9 + 5
                    for name in _PATTERNS + _WAVES + _SUBS + _W4:
                        assert name in text, (sid, name)
                    assert "測幅" in text and "確認" in text
                    _shot(page, f"terminal-{sid}-lib.png")
            finally:
                browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
