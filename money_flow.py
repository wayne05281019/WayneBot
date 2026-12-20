"""每日資金移動：用庫裡三大法人張數，不抓分點（分點量大，不能先打崩日 K）。

盤後資金輪動＝同一交易日、依 ISIN 產業把外資＋投信＋自營張數加總，
對照前一交易日 delta。這是佈局參考，不是分點、也不是論壇輪動故事。
"""
from __future__ import annotations

import sqlite3
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

try:
    from config import get_db_path
except Exception:
    def get_db_path():
        return "data/wayne_market.db"

_LIVE_SECTOR_CACHE: Dict[str, Any] = {}
_LIVE_SECTOR_TTL = 45.0
_FLOW_HTML_CACHE: Dict[Tuple[Any, ...], Tuple[float, str]] = {}
_FLOW_HTML_TTL = 45.0
_FLOW_HTML_LOCK = threading.Lock()
# 法人有料日掃全表 GROUP BY，暖呼叫必須 memo，否則資金頁 memo 測永遠破 50ms
_CHIP_DATE_CACHE: Dict[Tuple[str, int], Tuple[float, str]] = {}
_CHIP_DATE_TTL = 45.0
_CHIP_DATE_LOCK = threading.Lock()


def clear_flow_html_cache() -> None:
    with _FLOW_HTML_LOCK:
        _FLOW_HTML_CACHE.clear()
    with _CHIP_DATE_LOCK:
        _CHIP_DATE_CACHE.clear()


def ensure_sector_flow_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daily_sector_flow (
            date TEXT NOT NULL,
            industry TEXT NOT NULL,
            stock_n INTEGER DEFAULT 0,
            volume INTEGER DEFAULT 0,
            turnover_k REAL DEFAULT 0,
            foreign_net INTEGER DEFAULT 0,
            trust_net INTEGER DEFAULT 0,
            dealer_net INTEGER DEFAULT 0,
            three_net INTEGER DEFAULT 0,
            prev_three_net INTEGER DEFAULT 0,
            three_delta INTEGER DEFAULT 0,
            avg_pct REAL DEFAULT 0,
                top_buy_id TEXT DEFAULT '',
                top_buy_name TEXT DEFAULT '',
                top_buy_three INTEGER DEFAULT 0,
                top_sell_id TEXT DEFAULT '',
                top_sell_name TEXT DEFAULT '',
                top_sell_three INTEGER DEFAULT 0,
            PRIMARY KEY (date, industry)
        );
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sector_flow_date ON daily_sector_flow(date);")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(daily_sector_flow)")}
    for name, spec in (
        ("stock_n", "INTEGER DEFAULT 0"),
        ("volume", "INTEGER DEFAULT 0"),
        ("turnover_k", "REAL DEFAULT 0"),
        ("three_net", "INTEGER DEFAULT 0"),
        ("prev_three_net", "INTEGER DEFAULT 0"),
        ("three_delta", "INTEGER DEFAULT 0"),
        ("avg_pct", "REAL DEFAULT 0"),
        ("top_buy_id", "TEXT DEFAULT ''"),
        ("top_buy_name", "TEXT DEFAULT ''"),
        ("top_buy_three", "INTEGER DEFAULT 0"),
        ("top_sell_id", "TEXT DEFAULT ''"),
        ("top_sell_name", "TEXT DEFAULT ''"),
        ("top_sell_three", "INTEGER DEFAULT 0"),
    ):
        if name not in cols:
            conn.execute(f"ALTER TABLE daily_sector_flow ADD COLUMN {name} {spec}")


def _latest_date(conn: sqlite3.Connection, db_path: str = "", now=None) -> str:
    path = db_path or ""
    if path:
        as_of, _ = resolve_flow_as_of(path, now=now)
        if as_of:
            return str(as_of).replace("-", "")
    row = conn.execute("SELECT MAX(date) FROM daily_quotes").fetchone()
    return str(row[0] or "").replace("-", "")


def latest_chip_quote_date(db_path: str, *, min_nonzero: int = 0) -> str:
    """最近一個「法人淨額有料」的交易日（非0列數達門檻）。

    現貨日 K 可能先齊、法人欄仍全 0；資金輪動必須跟法人日，不准跟空殼現貨日。
    """
    from import_health import MIN_CHIPS_NONZERO

    path = str(db_path or "").strip()
    need = int(min_nonzero) if min_nonzero > 0 else int(MIN_CHIPS_NONZERO)
    if not path:
        return ""
    key = (path, need)
    ts_now = time.monotonic()
    with _CHIP_DATE_LOCK:
        hit = _CHIP_DATE_CACHE.get(key)
        if hit and (ts_now - float(hit[0])) < _CHIP_DATE_TTL:
            return str(hit[1] or "")
    out = ""
    try:
        conn = sqlite3.connect(path, timeout=15.0)
        try:
            conn.execute("PRAGMA busy_timeout=5000;")
            rows = conn.execute(
                """
                SELECT REPLACE(CAST(date AS TEXT),'-','') AS d,
                       SUM(
                         CASE WHEN (ABS(COALESCE(foreign_net,0))
                                    +ABS(COALESCE(trust_net,0))
                                    +ABS(COALESCE(dealer_net,0)))>0
                              THEN 1 ELSE 0 END
                       ) AS nz
                FROM daily_quotes
                GROUP BY d
                HAVING nz >= ?
                ORDER BY d DESC
                LIMIT 1
                """,
                (need,),
            ).fetchone()
            out = str(rows[0] or "").replace("-", "")[:8] if rows else ""
        finally:
            conn.close()
    except sqlite3.Error:
        out = ""
    with _CHIP_DATE_LOCK:
        _CHIP_DATE_CACHE[key] = (time.monotonic(), out)
        if len(_CHIP_DATE_CACHE) > 16:
            oldest = min(_CHIP_DATE_CACHE.items(), key=lambda kv: float(kv[1][0]))
            _CHIP_DATE_CACHE.pop(oldest[0], None)
    return out


def resolve_flow_as_of(db_path: str, now=None) -> Tuple[str, Optional[str]]:
    """
    資金輪動基準日：現貨齊日 ∩ 法人有料日；缺法人不准用空殼現貨日冒充輪動。
    回傳 (yyyymmdd, 若落後於應顯示日則附說明 HTML)。
    """
    from config import taipei_now
    from import_health import count_markets, latest_complete_quote_date, sides_complete
    from trading_calendar import (
        format_trading_date_zh,
        fuse_end_trading_date,
        tw_post_cash_pre_fuse,
        tw_session_phase,
    )

    now = now or taipei_now()
    cap = fuse_end_trading_date(now)
    complete = latest_complete_quote_date(db_path, now=now) or ""
    lag: Optional[str] = None

    tw_cap, two_cap, total_cap = count_markets(db_path, cap)
    if sides_complete(tw_cap, two_cap) and int(total_cap or 0) > 0:
        quote_as = cap
    else:
        quote_as = complete or cap

    if quote_as > cap:
        quote_as = cap

    chip_as = latest_chip_quote_date(db_path)
    # 資金頁內容日＝法人有料日；現貨齊但法人空 → 退到 chip_as 並標失真／落後
    as_of = quote_as
    if chip_as and quote_as and chip_as < quote_as:
        as_of = chip_as
        lag = (
            f"<i>現貨齊到 {format_trading_date_zh(quote_as)}，"
            f"但法人淨額停在 {format_trading_date_zh(chip_as)}；"
            f"輪動／買賣超只認法人日，不准用空殼現貨日排出 0 張假排名。</i>"
        )
    elif not chip_as and quote_as:
        as_of = quote_as
        lag = (
            f"<i>現貨日 {format_trading_date_zh(quote_as)} 法人淨額不足；"
            f"資金輪動內容不可用，請等盤後法人寫進庫。</i>"
        )
    else:
        as_of = chip_as or quote_as

    if as_of > cap:
        as_of = cap

    phase = tw_session_phase(now)
    today = now.strftime("%Y%m%d")
    if lag is None and cap > as_of and phase in ("after", "open"):
        lag = (
            f"<i>應顯示 {format_trading_date_zh(cap)} 收盤，"
            f"目前僅有 {format_trading_date_zh(as_of)} 資料（盤後更新中或尚未寫入）。</i>"
        )
    elif lag is None and tw_post_cash_pre_fuse(now) and as_of and as_of < today:
        # 13:30～16:30：cap 常＝昨＝as_of，舊 lag 不出；仍要說清楚盤後未齊。
        lag = (
            f"<i>現貨已收；法人／產業輪動仍截至 {format_trading_date_zh(as_of)} 完整日"
            f"（約 16:30 盤後匯入後換今日）。不是當下盤後定稿。</i>"
        )

    return as_of, lag


def catch_up_quotes_to_cap(db_path: str, now=None) -> str:
    """Release／重 deploy 後庫可能只到昨天；盤後按資金時主動補到 fuse 上限。"""
    from config import taipei_now
    from import_health import clear_complete_date_cache, latest_complete_quote_date
    from trading_calendar import fuse_end_trading_date

    now = now or taipei_now()
    cap = fuse_end_trading_date(now)
    complete = latest_complete_quote_date(db_path, now=now) or ""
    if complete >= cap:
        return complete
    try:
        from main_runner import MainRunner

        clear_complete_date_cache(db_path)
        MainRunner(db_path=db_path).run_daily_increment(notify=False)
        from money_flow import recompute_sector_flow

        recompute_sector_flow(db_path, cap)
        clear_complete_date_cache(db_path)
    except Exception:
        import logging

        logging.getLogger(__name__).exception("盤後補齊失敗 cap=%s", cap)
    return latest_complete_quote_date(db_path, now=now) or complete


def _prev_quote_date(conn: sqlite3.Connection, ymd: str) -> str:
    from trading_calendar import is_trading_weekday, normalize_ymd

    ymd = normalize_ymd(ymd)
    cur = ymd
    for _ in range(12):
        row = conn.execute(
            "SELECT MAX(date) FROM daily_quotes WHERE date < ?",
            (cur,),
        ).fetchone()
        prev = normalize_ymd(row[0] if row else "")
        if not prev:
            return ""
        if is_trading_weekday(prev):
            return prev
        cur = prev
    return ""


def _industry_expr() -> str:
    return """
        CASE
            WHEN TRIM(COALESCE(u.industry, '')) != '' THEN TRIM(u.industry)
            ELSE '未分類'
        END
    """


def _not_etf_clause() -> str:
    return """
        AND length(q.stock_id)=4
        AND COALESCE(u.asset_type, '') NOT LIKE 'ETF%'
        AND TRIM(COALESCE(u.industry, '')) NOT IN ('ETF', '指數投資證券', '存託憑證')
    """


def compute_sector_rows(conn: sqlite3.Connection, ymd: str) -> List[Dict[str, Any]]:
    """依產業加總當日三大法人張數與價量。"""
    ymd = str(ymd or "").replace("-", "")
    if not ymd:
        return []
    prev = _prev_quote_date(conn, ymd)
    conn.row_factory = sqlite3.Row
    ind = _industry_expr()
    etf = _not_etf_clause()
    agg = conn.execute(
        f"""
        SELECT {ind} AS industry,
               COUNT(*) AS stock_n,
               SUM(q.volume) AS volume,
               SUM(q.turnover_k) AS turnover_k,
               SUM(q.foreign_net) AS foreign_net,
               SUM(q.trust_net) AS trust_net,
               SUM(q.dealer_net) AS dealer_net,
               SUM(q.foreign_net+q.trust_net+q.dealer_net) AS three_net,
               AVG(q.pct_change) AS avg_pct
        FROM daily_quotes q
        LEFT JOIN stock_universe u ON u.stock_id = q.stock_id
        WHERE q.date=? {etf}
        GROUP BY 1
        HAVING COUNT(*) >= 2
        """,
        (ymd,),
    ).fetchall()
    prev_map: Dict[str, int] = {}
    if prev:
        for r in conn.execute(
            f"""
            SELECT {ind} AS industry,
                   SUM(q.foreign_net+q.trust_net+q.dealer_net) AS three_net
            FROM daily_quotes q
            LEFT JOIN stock_universe u ON u.stock_id = q.stock_id
            WHERE q.date=? {etf}
            GROUP BY 1
            """,
            (prev,),
        ):
            prev_map[str(r["industry"])] = int(r["three_net"] or 0)
    tops = conn.execute(
        f"""
        SELECT {ind} AS industry, q.stock_id, q.stock_name,
               (q.foreign_net+q.trust_net+q.dealer_net) AS three_net
        FROM daily_quotes q
        LEFT JOIN stock_universe u ON u.stock_id = q.stock_id
        WHERE q.date=? {etf}
        """,
        (ymd,),
    ).fetchall()
    by_ind: Dict[str, List[Tuple[int, str, str]]] = {}
    for r in tops:
        industry = str(r["industry"])
        three = int(r["three_net"] or 0)
        by_ind.setdefault(industry, []).append(
            (three, str(r["stock_id"]), str(r["stock_name"] or ""))
        )
    rows: List[Dict[str, Any]] = []
    for r in agg:
        industry = str(r["industry"])
        three = int(r["three_net"] or 0)
        prev_n = int(prev_map.get(industry, 0))
        items = list(by_ind.get(industry) or [])
        buys = sorted(items, key=lambda x: (x[0], x[1]), reverse=True)[:3]
        sells = sorted(items, key=lambda x: (x[0], x[1]))[:3]
        buy_id = buys[0][1] if buys else ""
        buy_name = buys[0][2] if buys else ""
        buy_three = int(buys[0][0]) if buys else 0
        sell_id = sells[0][1] if sells else ""
        sell_name = sells[0][2] if sells else ""
        sell_three = int(sells[0][0]) if sells else 0
        rows.append(
            {
                "date": ymd,
                "industry": industry,
                "stock_n": int(r["stock_n"] or 0),
                "volume": int(r["volume"] or 0),
                "turnover_k": float(r["turnover_k"] or 0),
                "foreign_net": int(r["foreign_net"] or 0),
                "trust_net": int(r["trust_net"] or 0),
                "dealer_net": int(r["dealer_net"] or 0),
                "three_net": three,
                "prev_three_net": prev_n,
                "three_delta": three - prev_n,
                "avg_pct": float(r["avg_pct"] or 0),
                "top_buy_id": buy_id,
                "top_buy_name": buy_name,
                "top_buy_three": int(buy_three or 0),
                "top_sell_id": sell_id,
                "top_sell_name": sell_name,
                "top_sell_three": int(sell_three or 0),
                "top_buys": [
                    {"stock_id": sid, "stock_name": nm, "three_net": int(n)}
                    for n, sid, nm in buys
                ],
                "top_sells": [
                    {"stock_id": sid, "stock_name": nm, "three_net": int(n)}
                    for n, sid, nm in sells
                ],
            }
        )
    rows.sort(key=lambda x: x["three_net"], reverse=True)
    return rows


def sector_flow_ready(db_path: str, ymd: str) -> bool:
    """daily_sector_flow 已有當日資料時略過重算。"""
    ymd = str(ymd or "").replace("-", "")
    if not ymd:
        return False
    conn = sqlite3.connect(db_path or get_db_path())
    try:
        n = conn.execute(
            "SELECT COUNT(*) FROM daily_sector_flow WHERE date=?",
            (ymd,),
        ).fetchone()[0]
        return int(n or 0) >= 3
    finally:
        conn.close()


def _norm_ymd(value: Any) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())[:8]


def sector_flow_missing_dates(
    db_path: str,
    dates: Sequence[str],
) -> List[str]:
    """回傳 daily_quotes 有列、但 daily_sector_flow 還沒有的日期。"""
    want = []
    for raw in dates or []:
        day = _norm_ymd(raw)
        if day and day not in want:
            want.append(day)
    if not want:
        return []
    conn = sqlite3.connect(db_path, timeout=30.0)
    try:
        conn.execute("PRAGMA busy_timeout=30000;")
        ensure_sector_flow_table(conn)
        have = set()
        try:
            have = {
                _norm_ymd(r[0])
                for r in conn.execute("SELECT DISTINCT date FROM daily_sector_flow")
            }
        except sqlite3.Error:
            have = set()
        quote_days = {
            _norm_ymd(r[0])
            for r in conn.execute("SELECT DISTINCT date FROM daily_quotes")
        }
    finally:
        conn.close()
    return [day for day in want if day in quote_days and day not in have]


def recompute_sector_flow(
    db_path: str = None,
    ymd: str = None,
    lookback: int = 8,
    dates: Optional[Sequence[str]] = None,
) -> int:
    """把指定交易日或最近幾個交易日的產業輪動寫進 daily_sector_flow。

    ymd 當上限，不是只寫那一天。dates 有值時只重算那些日期，同日重跑先刪再寫。
    """
    path = db_path or get_db_path()
    conn = sqlite3.connect(path, timeout=30.0)
    conn.execute("PRAGMA busy_timeout=30000;")
    ensure_sector_flow_table(conn)
    if dates is not None:
        wanted = []
        for raw in dates:
            day = _norm_ymd(raw)
            if day and day not in wanted:
                wanted.append(day)
        dates = wanted
    else:
        cap = str(ymd).replace("-", "") if ymd else ""
        if not cap:
            as_of, _ = resolve_flow_as_of(path)
            cap = str(as_of or "").replace("-", "")
        if cap:
            rows = conn.execute(
                """
                SELECT DISTINCT date AS d FROM daily_quotes
                WHERE date <= ?
                ORDER BY d DESC LIMIT ?
                """,
                (cap, int(lookback)),
            ).fetchall()
        else:
            rows = []
        if not rows:
            rows = conn.execute(
                "SELECT DISTINCT date AS d FROM daily_quotes ORDER BY d DESC LIMIT ?",
                (int(lookback),),
            ).fetchall()
        dates = [str(r[0]) for r in rows]
    written = 0
    try:
        for d in dates:
            sector_rows = compute_sector_rows(conn, d)
            conn.execute("DELETE FROM daily_sector_flow WHERE date=?", (d,))
            for r in sector_rows:
                conn.execute(
                    """
                    INSERT INTO daily_sector_flow (
                        date, industry, stock_n, volume, turnover_k,
                        foreign_net, trust_net, dealer_net, three_net,
                        prev_three_net, three_delta, avg_pct,
                        top_buy_id, top_buy_name, top_buy_three,
                        top_sell_id, top_sell_name, top_sell_three
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        r["date"], r["industry"], r["stock_n"], r["volume"], r["turnover_k"],
                        r["foreign_net"], r["trust_net"], r["dealer_net"], r["three_net"],
                        r["prev_three_net"], r["three_delta"], r["avg_pct"],
                        r["top_buy_id"], r["top_buy_name"], r["top_buy_three"],
                        r["top_sell_id"], r["top_sell_name"], r["top_sell_three"],
                    ),
                )
                written += 1
        conn.commit()
    finally:
        conn.close()
    return written


def sector_flow_maps(db_path: str, ymd: str) -> Dict[str, Any]:
    """海選標籤用：流入前三產業、流出前三產業；剛輪到＝今天才進流入前三。"""
    conn = sqlite3.connect(db_path)
    rows = compute_sector_rows(conn, ymd)
    prev = _prev_quote_date(conn, ymd)
    prev_inflow: Dict[str, int] = {}
    if prev:
        prev_rows = compute_sector_rows(conn, prev)
        prev_pos = [r for r in prev_rows if int(r["three_net"]) > 0][:3]
        prev_inflow = {r["industry"]: i + 1 for i, r in enumerate(prev_pos)}
    conn.close()
    inflow = [r for r in rows if int(r["three_net"]) > 0][:3]
    outflow = sorted([r for r in rows if int(r["three_net"]) < 0], key=lambda x: x["three_net"])[:3]
    just_rows: List[Dict[str, Any]] = []
    just: Dict[str, int] = {}
    if prev:
        for i, r in enumerate(inflow):
            ind = r["industry"]
            was_in = ind in prev_inflow
            was_out = int(r.get("prev_three_net") or 0) <= 0
            if (not was_in) or was_out:
                just[ind] = i + 1
                just_rows.append(r)
    return {
        "inflow": {r["industry"]: i + 1 for i, r in enumerate(inflow)},
        "outflow": {r["industry"]: i + 1 for i, r in enumerate(outflow)},
        "inflow_rows": inflow,
        "outflow_rows": outflow,
        "just_rotated": just,
        "just_rotated_rows": just_rows,
        "prev_date": prev or "",
    }


def annotate_items_with_sector_flow(db_path: str, ymd: str, items: List[Dict[str, Any]]) -> None:
    """海選名單寫產業鏈標籤。證交所輪動只留在資金頁。"""
    if not items:
        return
    annotate_screen_results(db_path, ymd, {"_": items})


def annotate_screen_results(db_path: str, ymd: str, results: Dict[str, Any]) -> None:
    """個股輪動標走產業鏈／點名族，不准把證交所半導體業貼到光通訊檔。資金頁粗組另算。"""
    lists = [lst for lst in (results or {}).values() if isinstance(lst, list) and lst]
    if not lists:
        return
    ids = []
    seen = set()
    for lst in lists:
        for item in lst:
            sid = str(item.get("stock_id") or item.get("code") or "").strip()
            if sid and sid not in seen:
                seen.add(sid)
                ids.append(sid)
    if not ids:
        return
    del ymd
    from industry_fine import CACHE_DAYS, load_cached_fine_industry, membership_face

    fine = load_cached_fine_industry(db_path, ids, max_age_days=CACHE_DAYS)
    conn = sqlite3.connect(db_path)
    try:
        for lst in lists:
            for item in lst:
                sid = str(item.get("stock_id") or item.get("code") or "").strip()
                if not sid:
                    continue
                rec = fine.get(sid) or {}
                mem = membership_face(
                    sid,
                    finest=str(rec.get("finest") or ""),
                    chain=str(rec.get("chain") or ""),
                )
                if mem:
                    item["industry"] = mem
                else:
                    item["industry"] = industry_of(conn, sid)
                item.pop("sector_inflow", None)
                item.pop("sector_outflow", None)
                item.pop("sector_just_rotated", None)
                item.pop("sector_flow_label", None)
    finally:
        conn.close()


def industry_flow_from_maps(maps: Optional[Dict[str, Any]], industry: str, stamp: str) -> str:
    """資金頁證交所粗組仍用這句。個股查股不准走這條。"""
    ind = str(industry or "").strip()
    if not maps or not ind or ind in {"ETF", "未分類"}:
        return ""
    just = maps.get("just_rotated") or {}
    inflow = maps.get("inflow") or {}
    outflow = maps.get("outflow") or {}
    if ind in just:
        core = f"{ind}剛輪進"
    elif ind in inflow:
        core = f"{ind}在流入前段"
    elif ind in outflow:
        core = f"{ind}在流出前段"
    else:
        return ""
    mark = str(stamp or "").strip()
    if mark:
        return f"官方法人 overlay：{core}（截至 {mark}）。"
    return f"官方法人 overlay：{core}。"


def industry_flow_overlay(db_path: str, industry: str = "", ymd: str = "", *, stock_id: str = "") -> str:
    """個股這句＝本鏈法人＋佔比進出，與產業卡／洞燭同一套。不是證交所半導體業。"""
    del industry
    sid = str(stock_id or "").strip()
    if not db_path or not sid:
        return ""
    try:
        from industry_brief import stock_flow_overlay

        return stock_flow_overlay(sid, db_path, ymd=ymd)
    except Exception:
        return ""


def industry_flows_for_stocks(
    db_path: str,
    stock_ids: Iterable[str],
    ymd: str = "",
) -> Dict[str, str]:
    """觀察／持股／AI倉與查股同一套本鏈資金句。ETF 省略。"""
    ids = [str(s or "").strip() for s in (stock_ids or []) if str(s or "").strip()]
    if not db_path or not ids:
        return {}
    out: Dict[str, str] = {}
    for sid in ids:
        if sid in out:
            continue
        note = industry_flow_overlay(db_path, ymd=ymd, stock_id=sid)
        if note:
            out[sid] = note
    return out


def industry_flow_tag(note: str) -> str:
    raw = str(note or "")
    if "資金流入" in raw or "佔比在升" in raw:
        return "資金流入"
    if "資金流出" in raw or "佔比在退" in raw:
        return "資金流出"
    if "買超佔比還在" in raw:
        return "佔比還在"
    if "剛輪進" in raw:
        return "剛輪進"
    if "流出前段" in raw:
        return "流出前段"
    if "流入前段" in raw:
        return "流入前段"
    return ""


def attach_industry_flow(card: Dict[str, Any], db_path: str, *, ymd: str = "") -> Dict[str, Any]:
    """寫入 card['industry_flow']。不准改溫度、stance、買賣格。"""
    if not isinstance(card, dict) or card.get("error") or card.get("etf_kind"):
        return card
    if str(card.get("industry_flow") or "").strip():
        return card
    note = industry_flow_overlay(
        db_path, str(card.get("industry") or ""), ymd, stock_id=str(card.get("stock_id") or "")
    )
    if note:
        card["industry_flow"] = note
    return card


def just_rotated_names_in_results(
    results: Optional[Dict[str, Any]],
    keys: Optional[List[str]] = None,
) -> List[str]:
    """早報／海選名單裡、資金剛輪到的族群短名（去重、有真標才回）。"""
    names: List[str] = []
    seen = set()
    for key, lst in (results or {}).items():
        if keys is not None and key not in keys:
            continue
        if not isinstance(lst, list):
            continue
        for item in lst:
            if not isinstance(item, dict) or not item.get("sector_just_rotated"):
                continue
            raw = str(item.get("sector_flow_label") or "")
            name = raw.split("·", 1)[-1].strip() if "·" in raw else _sector_short_name(item.get("industry") or "")
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    return names


def industry_of(conn: sqlite3.Connection, stock_id: str) -> str:
    row = conn.execute(
        "SELECT industry FROM stock_universe WHERE stock_id=?",
        (str(stock_id),),
    ).fetchone()
    ind = str(row[0] or "").strip() if row else ""
    return ind or "未分類"


def _yahoo(sid, name, db_path: str = None) -> str:
    from tg_layout import html_escape

    try:
        from stock_links import html_stock_anchor

        return html_stock_anchor(sid, name, db_path)
    except Exception:
        return f"{html_escape(sid)} {html_escape(name)}".strip()


def _flow_fine_map(db_path: str, stock_ids: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """資金頁一次讀齊產業鏈（櫃買蓋其他桶後）；沒抓到就不標，不准自造。"""
    ids = [str(s or "").strip() for s in (stock_ids or []) if str(s or "").strip()]
    if not db_path or not ids:
        return {}
    try:
        from industry_fine import load_cached_fine_industry

        return load_cached_fine_industry(db_path, ids, max_age_days=30) or {}
    except Exception:
        return {}


def _flow_stock_title(
    sid: str,
    name: str,
    db_path: str = None,
    fine_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> str:
    """資金頁個股標題：與查股／籌碼同一套 listing_industry_face（含跨族／最細標）。"""
    del fine_map  # face 自己讀庫；參數留給呼叫端批次相容
    return _yahoo(sid, name, db_path)


_SECTOR_SHORT = {
    "金融保險業": "金融",
    "半導體業": "半導體",
    "電子零組件業": "電子零組件",
    "電腦及週邊設備業": "電腦",
    "通信網路業": "通信",
    "光電業": "光電",
    "鋼鐵工業": "鋼鐵",
    "建材營造業": "營建",
    "生技醫療業": "生技",
    "航運業": "航運",
    "塑膠工業": "塑膠",
}


def _sector_short_name(industry: str) -> str:
    ind = str(industry or "").strip()
    if ind in _SECTOR_SHORT:
        return _SECTOR_SHORT[ind]
    if ind.endswith("業") and len(ind) > 2:
        return ind[:-1]
    return ind or "產業"


def sector_theme_headline(row: Dict[str, Any]) -> str:
    """盤中／盤後最強族標題（對齊 CaryBot「金融扮演撐盤要角」）。"""
    short = _sector_short_name(str(row.get("industry") or ""))
    if str(row.get("mode") or "") == "live":
        avg = float(row.get("avg_pct") or 0)
        if avg >= 0.3:
            return f"{short}扮演撐盤要角"
        if avg >= 0.05:
            return f"{short}盤中走強"
        return f"{short}盤中偏弱"
    three = int(row.get("three_net") or 0)
    avg = float(row.get("avg_pct") or 0)
    if three > 0 and avg >= 0.2:
        return f"{short}扮演撐盤要角"
    if three > 0:
        return f"{short}法人買超居首"
    if three < 0 and avg <= -0.3:
        return f"{short}賣壓偏重"
    return f"{short}資金動向"


def _liquid_stock_meta(conn: sqlite3.Connection, *, limit: int = 120) -> Dict[str, Dict[str, Any]]:
    """近一日高成交現股母體（供盤中 MIS 掃描，不寫庫）。"""
    ind_expr = _industry_expr()
    etf = _not_etf_clause()
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        f"""
        SELECT q.stock_id, q.stock_name, {ind_expr} AS industry, q.turnover_k
        FROM daily_quotes q
        LEFT JOIN stock_universe u ON u.stock_id = q.stock_id
        WHERE q.date = (
            SELECT MAX(date) FROM daily_quotes
        )
        {etf}
          AND COALESCE(q.turnover_k, 0) >= 30000
        ORDER BY q.turnover_k DESC
        LIMIT ?
        """,
        (int(limit),),
    ).fetchall()
    out: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        sid = str(r["stock_id"])
        out[sid] = {
            "stock_id": sid,
            "stock_name": str(r["stock_name"] or sid),
            "industry": str(r["industry"] or "未分類"),
            "turnover_k": float(r["turnover_k"] or 0),
        }
    return out


def compute_live_sector_rows(db_path: str, now=None) -> List[Dict[str, Any]]:
    """盤中最強族：MIS 即時均漲 × 量權重聚合（不寫庫、不用盤後法人）。

    按鈕路徑要快：只抓流動性前 40 檔（單批 MIS）、短逾時；失敗就略過盤中主題。
    """
    import time as _time

    from live_quote import is_live_merge_window

    if not is_live_merge_window(now):
        return []
    cache_key = str(db_path or get_db_path())
    cached = _LIVE_SECTOR_CACHE.get(cache_key)
    if cached and (_time.time() - float(cached.get("ts") or 0)) < _LIVE_SECTOR_TTL:
        return list(cached.get("rows") or [])
    from midday_review import fetch_mis_batch

    conn = sqlite3.connect(db_path)
    try:
        # 單批 40 檔即可估族內均漲；120 檔會連打 3 次 MIS 把資金頁拖到逾時。
        meta = _liquid_stock_meta(conn, limit=40)
    finally:
        conn.close()
    if not meta:
        return []
    live = fetch_mis_batch(list(meta.keys()), db_path, timeout=4.0)
    if not live:
        return []
    buckets: Dict[str, Dict[str, Any]] = {}
    for sid, q in live.items():
        info = meta.get(sid)
        if not info:
            continue
        px = float(q.get("close") or q.get("price") or 0)
        if px <= 0:
            continue
        pct = float(q.get("pct") or 0)
        vol = float(q.get("volume") or 0)
        if vol <= 0:
            vol = 1.0
        turn = px * vol
        ind = str(info["industry"])
        b = buckets.setdefault(
            ind,
            {
                "industry": ind,
                "mode": "live",
                "three_net": 0,
                "sample_n": 0,
                "turn_sum": 0.0,
                "yest_turn": 0.0,
                "pct_sum": 0.0,
                "up_n": 0,
            },
        )
        b["sample_n"] += 1
        b["turn_sum"] += turn
        b["yest_turn"] = float(b.get("yest_turn") or 0) + float(info.get("turnover_k") or 0)
        b["pct_sum"] += pct * turn
        if pct > 0:
            b["up_n"] += 1
    yest_all = sum(float(b.get("yest_turn") or 0) for b in buckets.values())
    live_all = sum(float(b.get("turn_sum") or 0) for b in buckets.values())
    rows: List[Dict[str, Any]] = []
    for b in buckets.values():
        if int(b["sample_n"]) < 3:
            continue
        turn_sum = float(b["turn_sum"] or 0)
        avg_pct = round(float(b["pct_sum"]) / turn_sum, 2) if turn_sum > 0 else 0.0
        yest_turn = float(b.get("yest_turn") or 0)
        share_yest = round(100.0 * yest_turn / yest_all, 2) if yest_all > 0 else 0.0
        share_live = round(100.0 * turn_sum / live_all, 2) if live_all > 0 else 0.0
        rows.append(
            {
                "industry": b["industry"],
                "mode": "live",
                "three_net": 0,
                "avg_pct": avg_pct,
                "sample_n": int(b["sample_n"]),
                "up_ratio": round(int(b["up_n"]) / int(b["sample_n"]), 2),
                "share_yest": share_yest,
                "share_live": share_live,
                "share_chg": round(share_live - share_yest, 2),
                "_live_meta": meta,
                "_live_quotes": live,
            }
        )
    rows.sort(key=lambda x: (float(x["avg_pct"]), int(x["sample_n"])), reverse=True)
    _LIVE_SECTOR_CACHE[cache_key] = {"ts": _time.time(), "rows": rows}
    return rows


def peek_live_sector_rows(db_path: str = None) -> List[Dict[str, Any]]:
    """只讀盤中族群快取，不打 MIS。跑馬燈用，避免大盤頁多等 4 秒。"""
    import time as _time

    cache_key = str(db_path or get_db_path())
    cached = _LIVE_SECTOR_CACHE.get(cache_key)
    if cached and (_time.time() - float(cached.get("ts") or 0)) < _LIVE_SECTOR_TTL:
        return list(cached.get("rows") or [])
    return []


def sector_representative_stocks_live(
    db_path: str,
    industry: str,
    *,
    meta: Dict[str, Dict[str, Any]],
    live_quotes: Dict[str, Dict[str, Any]],
    ymd: str,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    """盤中族內代表股：今日漲幅 + 獲利% + 量能。"""
    conn = sqlite3.connect(db_path)
    picks: List[Dict[str, Any]] = []
    try:
        for sid, q in live_quotes.items():
            info = meta.get(sid)
            if not info or str(info.get("industry")) != str(industry):
                continue
            px = float(q.get("close") or q.get("price") or 0)
            if px <= 0:
                continue
            pct = float(q.get("pct") or 0)
            vol = float(q.get("volume") or 0)
            gain = _gain_pct_cal60(conn, sid, ymd)
            score = pct * 25.0 + max(0.0, gain) + px * max(vol, 1.0) / 500000.0
            picks.append(
                {
                    "stock_id": sid,
                    "stock_name": str(q.get("name") or info.get("stock_name") or sid),
                    "pct_change": round(pct, 2),
                    "gain_pct": round(gain, 1),
                    "volume": vol,
                    "score": score,
                }
            )
    finally:
        conn.close()
    picks.sort(key=lambda x: (x["score"], x["pct_change"], x["gain_pct"]), reverse=True)
    return picks[: int(limit)]


def _gain_pct_cal60(conn: sqlite3.Connection, stock_id: str, ymd: str) -> float:
    """獲利％＝近 60 曆日收盤低（與高低卡同一套 frame_for_cal60_profit）。

    只抓最近 90 根，不要整份日 K（一族上百檔會把資金頁卡死）。
    必須帶 stock_id＋OHLC；大額除權用官方還原（#435），小額除息近窗跟卡一樣用未還原。
    不准只抓 close 讓 6669 假顯 0.x%。
    """
    rows = conn.execute(
        """
        SELECT stock_id, date, open, high, low, close, volume
        FROM daily_quotes
        WHERE stock_id=? AND date <= ?
        ORDER BY date DESC
        LIMIT 90
        """,
        (str(stock_id), str(ymd).replace("-", "")),
    ).fetchall()
    if len(rows) < 2:
        return 0.0
    import pandas as pd

    from decision_card_signals import profit_pct_cal60_series
    from wayne_navigator import frame_for_cal60_profit

    df = pd.DataFrame(
        list(reversed(rows)),
        columns=["stock_id", "date", "open", "high", "low", "close", "volume"],
    )
    try:
        db_path = ""
        try:
            db_path = str(conn.execute("PRAGMA database_list").fetchone()[2] or "")
        except Exception:
            db_path = ""
        if not db_path:
            from config import get_db_path

            db_path = get_db_path()
        profit_df = frame_for_cal60_profit(df, db_path, lookback=20)
        return float(profit_pct_cal60_series(profit_df).iloc[-1])
    except (TypeError, ValueError, IndexError):
        return 0.0


def sector_representative_stocks(
    conn: sqlite3.Connection,
    ymd: str,
    industry: str,
    *,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    """族內代表股：法人買超 + 獲利% + 成交額加權（非 Cary 熱力圖）。"""
    ymd = str(ymd or "").replace("-", "")
    ind_expr = _industry_expr()
    etf = _not_etf_clause()
    conn.row_factory = sqlite3.Row
    raw = conn.execute(
        f"""
        SELECT q.stock_id, q.stock_name, q.close, q.pct_change, q.volume, q.turnover_k,
               q.foreign_net, q.trust_net, q.dealer_net,
               (q.foreign_net+q.trust_net+q.dealer_net) AS three_net
        FROM daily_quotes q
        LEFT JOIN stock_universe u ON u.stock_id = q.stock_id
        WHERE q.date=? AND {ind_expr}=? {etf}
        """,
        (ymd, str(industry)),
    ).fetchall()
    cheap = []
    for r in raw:
        three = int(r["three_net"] or 0)
        turn = float(r["turnover_k"] or 0)
        cheap.append((three + turn / 50000.0, r))
    cheap.sort(key=lambda x: x[0], reverse=True)
    picks: List[Dict[str, Any]] = []
    for _, r in cheap[: max(int(limit) * 3, 15)]:
        sid = str(r["stock_id"])
        three = int(r["three_net"] or 0)
        turn = float(r["turnover_k"] or 0)
        gain = _gain_pct_cal60(conn, sid, ymd)
        score = three + turn / 50000.0 + max(0.0, gain) * 50.0
        picks.append(
            {
                "stock_id": sid,
                "stock_name": str(r["stock_name"] or sid),
                "three_net": three,
                "gain_pct": round(gain, 1),
                "pct_change": float(r["pct_change"] or 0),
                "score": score,
            }
        )
    picks.sort(key=lambda x: (x["score"], x["three_net"], x["gain_pct"]), reverse=True)
    return picks[: int(limit)]


def format_sector_theme_brief(
    db_path: str,
    ymd: str,
    top_row: Dict[str, Any],
    *,
    mode: str = "",
    fine_map: Optional[Dict[str, Dict[str, Any]]] = None,
    after_cash: bool = False,
) -> str:
    """盤中／盤後最強族 + 族內代表股（Telegram HTML）。"""
    from tg_layout import html_metrics_tight, pct_text, qty_text, section

    live_mode = mode == "live" or str(top_row.get("mode") or "") == "live"
    if live_mode:
        if float(top_row.get("avg_pct") or 0) <= 0:
            return ""
        meta = top_row.get("_live_meta") or {}
        quotes = top_row.get("_live_quotes") or {}
        reps = sector_representative_stocks_live(
            db_path,
            str(top_row["industry"]),
            meta=meta,
            live_quotes=quotes,
            ymd=ymd,
        )
        if not reps:
            return ""
        fmap = dict(fine_map or {})
        need = [r["stock_id"] for r in reps if str(r["stock_id"]) not in fmap]
        if need:
            fmap.update(_flow_fine_map(db_path, need))
        headline = sector_theme_headline(top_row)
        if after_cash:
            headline = (
                str(headline or "")
                .replace("盤中走強", "走強")
                .replace("盤中偏弱", "偏弱")
            )
        n = int(top_row.get("sample_n") or 0)
        avg = float(top_row.get("avg_pct") or 0)
        theme_lab = "當日最強族" if after_cash else "盤中最強族"
        sample_lab = f"收盤後快照 {n} 檔" if after_cash else f"盤中 {n} 檔"
        lines = [
            f"<b>{theme_lab}｜{headline}</b>",
            f"<i>{top_row['industry']}　均漲 {avg:+.2f}%（{sample_lab}）</i>",
        ]
        for i, r in enumerate(reps, start=1):
            title = _flow_stock_title(r["stock_id"], r["stock_name"], db_path, fmap)
            lines.append(
                f"{i}. {title}\n"
                + html_metrics_tight(
                    f"獲利 {r['gain_pct']:.1f}%",
                    pct_text(r["pct_change"]),
                )
            )
        return section(*lines)

    if int(top_row.get("three_net") or 0) <= 0:
        return ""
    conn = sqlite3.connect(db_path)
    try:
        reps = sector_representative_stocks(conn, ymd, str(top_row["industry"]))
    finally:
        conn.close()
    if not reps:
        return ""
    fmap = dict(fine_map or {})
    need = [r["stock_id"] for r in reps if str(r["stock_id"]) not in fmap]
    if need:
        fmap.update(_flow_fine_map(db_path, need))
    headline = sector_theme_headline(top_row)
    three = int(top_row["three_net"])
    lines = [
        f"<b>盤後最強族｜{headline}</b>",
        f"<i>{top_row['industry']}</i>",
        html_metrics_tight("法人", qty_text(three)),
    ]
    for i, r in enumerate(reps, start=1):
        title = _flow_stock_title(r["stock_id"], r["stock_name"], db_path, fmap)
        lines.append(
            f"{i}. {title}\n"
            + html_metrics_tight(
                f"獲利 {r['gain_pct']:.1f}%",
                qty_text(int(r["three_net"])),
            )
        )
    return section(*lines)


def _sector_entry(
    r: Dict[str, Any],
    db_path: str = None,
    fine_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> str:
    """一族用＝＝產業名＝＝當標題；前幾名個股統一細項標法。"""
    from tg_layout import html_escape, html_metrics_tight, qty_text, pct_text

    three = int(r["three_net"])
    name = html_escape(r["industry"])
    lines = [
        f"＝＝{name}＝＝",
        html_metrics_tight(qty_text(three), pct_text(r["avg_pct"])),
    ]
    d = int(r.get("three_delta") or 0)
    lines.append("較前日　持平" if d == 0 else f"較前日　{html_metrics_tight(qty_text(d))}")
    if three < 0:
        picks = list(r.get("top_sells") or [])
        if not picks and r.get("top_sell_id"):
            picks = [
                {
                    "stock_id": r.get("top_sell_id") or "",
                    "stock_name": r.get("top_sell_name") or "",
                    "three_net": int(r.get("top_sell_three") or 0),
                }
            ]
        # 賣超榜只列真賣超（three_net＜0）；族淨賣但個股全買／近零時不准裝賣超。
        picks = [p for p in picks if int(p.get("three_net") or 0) < 0]
        head = "前幾名賣超"
    else:
        picks = list(r.get("top_buys") or [])
        if not picks and r.get("top_buy_id"):
            picks = [
                {
                    "stock_id": r.get("top_buy_id") or "",
                    "stock_name": r.get("top_buy_name") or "",
                    "three_net": int(r.get("top_buy_three") or 0),
                }
            ]
        head = "前幾名買超"
    picks = [p for p in picks if str(p.get("stock_id") or "").strip()][:3]
    if picks:
        lines.append(head)
        for i, p in enumerate(picks, start=1):
            sid = str(p.get("stock_id") or "").strip()
            sname = str(p.get("stock_name") or "")
            lots = int(p.get("three_net") or 0)
            title = _flow_stock_title(sid, sname, db_path, fine_map)
            lines.append(f"{i}. {title}\n{html_metrics_tight(qty_text(lots))}")
    return "\n".join(lines)


def _flow_stock_lines(items: List[str]) -> List[str]:
    """檔與檔緊貼；藍連結＋橘數字已夠分，不再多空一行。"""
    return [bit for bit in items if bit]


def _price_strong_chip_out_bridge(
    theme_industry: str,
    outflow_rows: Sequence[Dict[str, Any]],
    *,
    live_reps: Optional[Sequence[Dict[str, Any]]] = None,
) -> str:
    """價強（均漲／短線熱）卻法人賣超時加一句橋；不准假數、不是買訊。"""
    from tg_layout import html_escape, section

    ind = str(theme_industry or "").strip()
    if not ind:
        return ""
    out_row = next(
        (r for r in list(outflow_rows or []) if str(r.get("industry") or "") == ind),
        None,
    )
    if not out_row:
        return ""
    three = int(out_row.get("three_net") or 0)
    if three >= 0:
        return ""
    short = _sector_short_name(ind)
    lines = [
        f"<b>價漲錢出｜{html_escape(short)}</b>",
        "<i>均漲／短線熱可與法人賣超並存；撐盤≠法人方向，不是買訊。</i>",
    ]
    sell_ids = {
        str(p.get("stock_id") or "").strip()
        for p in list(out_row.get("top_sells") or [])
        if int(p.get("three_net") or 0) < 0 and str(p.get("stock_id") or "").strip()
    }
    hit: List[str] = []
    for r in list(live_reps or []):
        sid = str(r.get("stock_id") or "").strip()
        if sid and sid in sell_ids:
            name = str(r.get("stock_name") or sid)
            hit.append(f"{html_escape(name)}（{html_escape(sid)}）漲但法人賣超")
        if len(hit) >= 2:
            break
    lines.extend(hit)
    return section(*lines)


def format_live_share_section(
    rows: List[Dict[str, Any]], *, after_cash: bool = False
) -> str:
    """盤中／收盤後快照成交佔比升／降。不是三大法人。"""
    from tg_layout import section

    up = [r for r in rows if float(r.get("share_chg") or 0) >= 0.3]
    down = [r for r in rows if float(r.get("share_chg") or 0) <= -0.3]
    up.sort(key=lambda r: float(r.get("share_chg") or 0), reverse=True)
    down.sort(key=lambda r: float(r.get("share_chg") or 0))
    share_lab = "當日成交佔比" if after_cash else "盤中成交佔比"

    def _line(r: Dict[str, Any]) -> str:
        short = _sector_short_name(str(r.get("industry") or ""))
        yest = float(r.get("share_yest") or 0)
        now = float(r.get("share_live") or 0)
        chg = float(r.get("share_chg") or 0)
        return f"{short}　昨 {yest:.1f}% → {now:.1f}%（{chg:+.1f}pt）"

    bits: List[str] = []
    if up[:3]:
        bits.append(
            section(
                f"<b>{share_lab}升（不是法人）</b>",
                *[ _line(r) for r in up[:3] ],
            )
        )
    if down[:3]:
        bits.append(
            section(
                f"<b>{share_lab}降（不是法人）</b>",
                *[ _line(r) for r in down[:3] ],
            )
        )
    if not bits:
        return ""
    from tg_layout import join_dashed

    return join_dashed(*bits)


def format_sector_rotation_html(
    db_path: str = None,
    yyyymmdd: str = None,
    now=None,
    lag: Optional[str] = None,
) -> str:
    from tg_layout import kv_compact, section, join_dashed, title_line

    path = db_path or get_db_path()
    conn = sqlite3.connect(path, timeout=30.0)
    conn.execute("PRAGMA busy_timeout=10000;")
    resolved, resolved_lag = resolve_flow_as_of(path, now=now)
    ymd_in = None
    if yyyymmdd:
        ymd_in = str(yyyymmdd).replace("-", "")
        # 早上海選可能帶昨日 as_of；庫裡已有更新完整日時標題跟 fuse 上限
        ymd = resolved if resolved and resolved > ymd_in else ymd_in
        lag = lag if lag is not None else resolved_lag
    else:
        ymd, lag = resolved, (lag if lag is not None else resolved_lag)
    if not ymd:
        conn.close()
        return ""
    rows = compute_sector_rows(conn, ymd)
    if not rows and ymd_in and ymd != ymd_in:
        ymd = ymd_in
        rows = compute_sector_rows(conn, ymd)
    conn.close()
    if not rows:
        return ""
    top_row = rows[0]
    chip_abs = sum(abs(int(r["three_net"])) for r in rows)
    from trading_calendar import format_trading_date_zh

    ymd_s = format_trading_date_zh(ymd)
    inflow = [r for r in rows if int(r["three_net"]) > 0][:3]
    outflow = sorted([r for r in rows if int(r["three_net"]) < 0], key=lambda x: x["three_net"])[:3]
    accel = sorted(rows, key=lambda x: int(x["three_delta"]), reverse=True)
    accel = [r for r in accel if int(r["three_delta"]) > 0 and int(r["three_net"]) > 0][:3]

    sid_pool: List[str] = []
    for pack in (inflow, outflow, accel, [top_row]):
        for r in pack:
            for key in ("top_buys", "top_sells"):
                for p in list(r.get(key) or []):
                    sid = str(p.get("stock_id") or "").strip()
                    if sid:
                        sid_pool.append(sid)
            for key in ("top_buy_id", "top_sell_id"):
                sid = str(r.get(key) or "").strip()
                if sid:
                    sid_pool.append(sid)
    fine_map = _flow_fine_map(path, sid_pool)

    from config import taipei_now
    from trading_calendar import tw_post_cash_pre_fuse

    press_now = now or taipei_now()
    after_cash = bool(tw_post_cash_pre_fuse(press_now))
    today = press_now.strftime("%Y%m%d")
    if after_cash and ymd and ymd < today:
        # 不准標題寫「盤後」定稿感；日期＋未匯入要一眼可讀。
        blocks = [title_line("資金輪動", ymd_s, "今日盤後尚未匯入")]
    else:
        blocks = [title_line("盤後資金輪動", ymd_s, "")]
    if lag:
        blocks.append(lag)
    # 中等密度：單位／用途併一行，少兩行分隔噪音（2026-12-02 點頭）
    blocks.append(
        "單位：張＝證交所產業別三大法人合計（非分點）｜對照大盤輪動，個股同業看產業卡（不是個股同業鏈）"
    )
    if chip_abs == 0:
        blocks.append("當日法人張數加總為 0，先等盤後法人寫進庫再看輪動。")
        return join_dashed(*blocks)
    theme = ""
    live_rows: List[Dict[str, Any]] = []
    try:
        from live_quote import is_live_merge_window

        if is_live_merge_window(press_now):
            live_rows = compute_live_sector_rows(path, now=press_now) or []
            if live_rows:
                theme = format_sector_theme_brief(
                    path,
                    ymd,
                    live_rows[0],
                    mode="live",
                    fine_map=fine_map,
                    after_cash=after_cash,
                )
    except Exception:
        import logging

        logging.getLogger(__name__).debug("盤中最強族略過", exc_info=True)
    if not theme and int(top_row.get("three_net") or 0) > 0:
        theme = format_sector_theme_brief(
            path, ymd, top_row, mode="post", fine_map=fine_map
        )
    if theme:
        blocks.append(theme)
        # 價強錢出：live／盤後最強族若同時在法人流出前三，加橋接句（不准假數）。
        theme_ind = ""
        live_reps: List[Dict[str, Any]] = []
        if live_rows:
            theme_ind = str(live_rows[0].get("industry") or "")
            try:
                meta = live_rows[0].get("_live_meta") or {}
                quotes = live_rows[0].get("_live_quotes") or {}
                live_reps = sector_representative_stocks_live(
                    path,
                    theme_ind,
                    meta=meta,
                    live_quotes=quotes,
                    ymd=ymd,
                )
            except Exception:
                live_reps = []
        elif int(top_row.get("three_net") or 0) > 0:
            theme_ind = str(top_row.get("industry") or "")
        bridge = _price_strong_chip_out_bridge(
            theme_ind, outflow, live_reps=live_reps
        )
        if bridge:
            blocks.append(bridge)
    live_share = ""
    try:
        if live_rows:
            live_share = format_live_share_section(live_rows, after_cash=after_cash)
    except Exception:
        live_share = ""
    if live_share:
        blocks.append(live_share)
    if inflow:
        blocks.append(
            section(
                "<b>資金流入（法人買超最多的 3 族）</b>",
                *_flow_stock_lines(
                    [_sector_entry(r, path, fine_map) for r in inflow]
                ),
            )
        )
    if outflow:
        blocks.append(
            section(
                "<b>資金流出（法人賣超最多的 3 族）</b>",
                *_flow_stock_lines(
                    [_sector_entry(r, path, fine_map) for r in outflow]
                ),
            )
        )
    # 較前日加碼：略過已在流入前三的族（部分重疊也去重，不准整段再印）。
    inflow_inds = {str(r.get("industry") or "") for r in inflow}
    accel_extra = [
        r for r in accel if str(r.get("industry") or "") not in inflow_inds
    ]
    if accel_extra:
        blocks.append(
            section(
                "<b>較前日加碼</b>",
                *_flow_stock_lines(
                    [_sector_entry(r, path, fine_map) for r in accel_extra]
                ),
            )
        )
    return join_dashed(*blocks)


def _top(conn: sqlite3.Connection, ymd: str, col: str, desc: bool, limit: int = 6) -> List[sqlite3.Row]:
    """個股法人排行：與產業輪動同一套擋 ETF／存託，不准 0050 進買賣超榜。"""
    order = "DESC" if desc else "ASC"
    conn.row_factory = sqlite3.Row
    etf = _not_etf_clause()
    return conn.execute(
        f"""
        SELECT q.stock_id, q.stock_name, q.market, q.close, q.pct_change, q.volume,
               q.foreign_net, q.trust_net, q.dealer_net,
               (q.foreign_net+q.trust_net+q.dealer_net) AS three_net
        FROM daily_quotes q
        LEFT JOIN stock_universe u ON u.stock_id = q.stock_id
        WHERE q.date=? {etf}
        ORDER BY q.{col} {order}
        LIMIT ?
        """,
        (ymd, limit),
    ).fetchall()


def _quotes_for(conn: sqlite3.Connection, ymd: str, sids: List[str]) -> Dict[str, sqlite3.Row]:
    if not sids:
        return {}
    conn.row_factory = sqlite3.Row
    q = ",".join("?" * len(sids))
    rows = conn.execute(
        f"""
        SELECT stock_id, stock_name, close, pct_change, volume,
               foreign_net, trust_net, dealer_net
        FROM daily_quotes WHERE date=? AND stock_id IN ({q})
        """,
        [ymd, *sids],
    ).fetchall()
    return {str(r["stock_id"]): r for r in rows}


def _verdict(pct: float, three: int, foreign: int) -> str:
    if pct < 0 and three > 0:
        return "當日虧但法人買超，資金還在進，可對照紀律再等"
    if pct < 0 and foreign > 0 and three <= 0:
        return "價跌外資買、其他法人對沖，先看外資連買會不會續"
    if pct < 0 and three < 0:
        return "價跌且法人賣超，短線等資金回來機率較低"
    if pct > 0 and three > 0:
        return "價漲法人續買"
    if pct > 0 and three < 0:
        return "價漲法人賣，像在出貨或避險"
    return "法人近乎平"


def format_flow_html(
    db_path: str = None,
    user_id: str = "",
    yyyymmdd: str = None,
    now=None,
) -> str:
    """盤後資金輪動＋當日三大法人排行；不含持股／觀察（各走自己的選單）。"""
    del user_id
    path = db_path or get_db_path()
    lag = None
    if yyyymmdd:
        ymd = str(yyyymmdd).replace("-", "")
    else:
        ymd, lag = resolve_flow_as_of(path, now=now)
    if not ymd:
        return "⚠️ 還沒有日 K，無法看資金輪動。"
    memo_key = (str(path), str(ymd), str(lag or ""))
    ts_now = time.monotonic()
    with _FLOW_HTML_LOCK:
        hit = _FLOW_HTML_CACHE.get(memo_key)
        if hit and (ts_now - float(hit[0])) < _FLOW_HTML_TTL:
            return hit[1]

    conn = sqlite3.connect(path, timeout=30.0)
    conn.execute("PRAGMA busy_timeout=10000;")

    from import_health import audit_import
    from stock_links import html_named
    from tg_layout import kv_compact, section, join_dashed, title_line, html_metrics_tight, qty_text, pct_text
    from trading_calendar import format_trading_date_zh

    from import_health import MIN_CHIPS_NONZERO

    health = audit_import(path, ymd, history=False)
    cover = f"上市 {health['tw']}　上櫃 {health['two']}"
    if health.get("problems"):
        cover += "　⚠️ " + "；".join(health["problems"])
    else:
        cover += "　開盤日兩邊都齊"
    chips_nz = int(health.get("chips_nonzero") or 0)
    chips_ok = chips_nz >= int(MIN_CHIPS_NONZERO)

    def line(r, col: str, rank: int) -> str:
        n = int(r[col] or 0)
        pct = float(r["pct_change"] or 0)
        title = _flow_stock_title(r["stock_id"], r["stock_name"], path, fine_map)
        return f"{rank}. {title}\n{html_metrics_tight(qty_text(n), pct_text(pct))}"

    if chips_ok:
        buy_f = _top(conn, ymd, "foreign_net", True)
        sell_f = _top(conn, ymd, "foreign_net", False)
        buy_t = _top(conn, ymd, "trust_net", True)
        etf = _not_etf_clause()
        hot = conn.execute(
            f"""
            SELECT q.stock_id, q.stock_name, q.pct_change, q.volume, q.foreign_net, q.trust_net, q.dealer_net,
                   (q.foreign_net+q.trust_net+q.dealer_net) AS three_net
            FROM daily_quotes q
            LEFT JOIN stock_universe u ON u.stock_id = q.stock_id
            WHERE q.date=? AND length(q.stock_id)=4 AND q.volume>=3000 AND ABS(q.pct_change)>=1.5
              {etf}
            ORDER BY ABS(q.foreign_net) DESC LIMIT 6
            """,
            (ymd,),
        ).fetchall()
    else:
        buy_f, sell_f, buy_t, hot = [], [], [], []
    sid_pool = []
    for pack in (buy_f, sell_f, buy_t, hot):
        for r in pack:
            sid_pool.append(str(r["stock_id"]))
    fine_map = _flow_fine_map(path, sid_pool) if sid_pool else {}
    conn.close()

    ymd_s = format_trading_date_zh(ymd)
    rotation = format_sector_rotation_html(path, ymd, now=now, lag=lag) if chips_ok else ""
    blocks = []
    # 輪動段自己已帶 lag；這裡不准再貼一次變成兩段相同提醒。
    if lag and (not rotation or lag not in rotation):
        blocks.append(lag)
    if rotation:
        blocks.append(rotation)
    elif not chips_ok:
        blocks.append(
            f"<b>法人未入庫</b>：{ymd_s} 法人非0僅 {chips_nz}，"
            "不顯示輪動／買賣超排名（避免 0 張假榜）。"
        )
    blocks.extend(
        [
            title_line("個股資金", ymd_s, ""),
            section(
                kv_compact("覆蓋", cover),
                kv_compact("單位", "張（三大法人，非分點）"),
                kv_compact("產業鏈", "個股標題＝產業鏈／點名族；下面輪動表＝證交所產業別，不是同業比價"),
            ),
        ]
    )
    if not chips_ok:
        blocks.append("法人欄空：個股買賣超排名略過。")
        html = join_dashed(*blocks)
        with _FLOW_HTML_LOCK:
            _FLOW_HTML_CACHE[memo_key] = (time.monotonic(), html)
        return html
    blocks.append(
        section(
            "<b>" + html_named("外資") + "買超</b>",
            *_flow_stock_lines([line(r, "foreign_net", i) for i, r in enumerate(buy_f, start=1)]),
        )
    )
    blocks.append(
        section(
            "<b>" + html_named("外資") + "賣超</b>",
            *_flow_stock_lines([line(r, "foreign_net", i) for i, r in enumerate(sell_f, start=1)]),
        )
    )
    trust_rows = [r for r in buy_t if int(r["trust_net"] or 0) > 0][:6]
    blocks.append(
        section(
            "<b>" + html_named("投信") + "買超</b>",
            *_flow_stock_lines([line(r, "trust_net", i) for i, r in enumerate(trust_rows, start=1)]),
        )
    )
    if hot:
        bits = []
        for i, r in enumerate(hot, start=1):
            three = int(r["three_net"] or 0)
            title = _flow_stock_title(r["stock_id"], r["stock_name"], path, fine_map)
            bits.append(
                f"{i}. {title}\n"
                + html_metrics_tight(
                    f"量 {qty_text(int(r['volume']), signed=False)}",
                    pct_text(r["pct_change"]),
                    f"法人 {qty_text(three)}",
                )
            )
        blocks.append(section("<b>短線熱（量大＋波動，對照當沖／隔日沖節奏，不是買訊）</b>", *_flow_stock_lines(bits)))

    html = join_dashed(*blocks)
    with _FLOW_HTML_LOCK:
        _FLOW_HTML_CACHE[memo_key] = (time.monotonic(), html)
        if len(_FLOW_HTML_CACHE) > 24:
            oldest = min(_FLOW_HTML_CACHE.items(), key=lambda kv: float(kv[1][0]))
            _FLOW_HTML_CACHE.pop(oldest[0], None)
    return html

