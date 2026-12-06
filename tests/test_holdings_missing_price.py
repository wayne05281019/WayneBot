"""Q6：持股缺報價不准用成本冒充現價／假 0% 浮盈。"""
from __future__ import annotations

from pathlib import Path

from portfolio_engine import PortfolioEngine


def test_format_holdings_marks_missing_price(tmp_path: Path, monkeypatch):
    db = str(tmp_path / "wayne_market.db")
    eng = PortfolioEngine(db)
    monkeypatch.setattr(eng, "load_quotes_for", lambda ids, overlay=None: overlay or {})
    html = eng.format_holdings_html(
        [{"stock_code": "9999", "stock_name": "缺價測", "shares": 1.0, "cost_price": 50.0}],
        quotes_map={},
    )
    assert "缺報價" in html
    assert "浮盈" in html
    # 不准出現用成本算出的假 0.0%
    assert "+0.0%" not in html and "＋0.0%" not in html


def test_portfolio_summary_skips_fake_zero_pnl(tmp_path: Path):
    import sqlite3

    db = str(tmp_path / "wayne_market.db")
    eng = PortfolioEngine(db)
    eng.ensure_user_exists("u1")
    conn = sqlite3.connect(db)
    conn.execute(
        """
        INSERT OR REPLACE INTO user_positions
        (user_id, stock_id, stock_name, shares, cost_price, highest_price,
         buy_date, warning_days, strategy_type)
        VALUES ('u1', '9999', '缺價測', 1000, 50.0, 50.0, '20260101', 0, 'manual')
        """
    )
    conn.commit()
    conn.close()
    summary = eng.get_portfolio_summary("u1", quotes_map={})
    pos = summary["positions"][0]
    assert pos.get("price_missing") is True
    assert pos.get("current_price") is None
    assert pos.get("pnl_pct") is None
    assert pos.get("unrealized_pnl") is None
