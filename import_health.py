# -*- coding: utf-8 -*-
"""盤後匯入健康檢查：上市／上櫃必須同一開盤日都進庫，並核對法人與財報快照。"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_HEALTH_RO_TIMEOUT_S = 0.4
_HEALTH_BUSY_MS = 400

MIN_TW = 800
MIN_TWO = 600
# 櫃買興櫃 OpenAPI 全日約 360（含無成交停價列）。半套 ~250 不准當齊、不准停補。
MIN_EM = 300
MIN_EM_MONTHLY = 200  # t187ap05_R 同期約 360；介紹卡讀 monthly_revenue.market=EM
MIN_CHIPS_NONZERO = 100  # total 夠多時法人非0不能是 0


def increment_health_ok(health: Dict[str, Any]) -> bool:
    """盤後融合是否達標：該有的數字絕不能是 0，且上市／上櫃／興櫃都要過門檻。"""
    if not health:
        return False
    return not increment_health_failures(health)


def emerging_monthly_gate_month(latest_month: str, today_ymd: str = "") -> str:
    """興櫃月營收完整性要對的年月：對齊上市櫃 10 號前寬限。

    上市／上櫃 NAS 常在月初先公告，把庫內 MAX(yyyymm) 推到上曆月；
    興櫃同期往往還沒整期。10 號前只要求 expected_latest_revenue_month，
    不准用搶先的 MAX 硬卡盤後融合。
    """
    latest = str(latest_month or "").replace("-", "")[:6]
    expected = expected_latest_revenue_month(today_ymd)
    if latest and latest > expected:
        return expected
    return latest or expected


def emerging_monthly_revenue_failure(
    *,
    monthly_n: int,
    em_monthly_n: int,
    latest_month: str = "",
    today_ymd: str = "",
    em_monthly_latest: str = "",
) -> str:
    """月營收永遠不擋 fuse／不進 incomplete 原因（固定回空）。

    使用者鎖死：月營收＝靜態補齊；十月十號前抓不全沒關係，每天公式續抓到滿。
    不准因月營收未滿標 incomplete、推提醒、或擋盤後融合。保留函式簽名給舊測試／呼叫端。
    """
    _ = (monthly_n, em_monthly_n, latest_month, today_ymd, em_monthly_latest)
    return ""


def increment_health_failures(health: Dict[str, Any], cap: str = "") -> List[str]:
    """回傳盤後未達標原因（給 CI／日誌）；只認日 K／興櫃日／法人。

    月營收不進這份清單（靜態補齊，不擋 fuse、不推提醒）。
    """
    label = str(cap or health.get("date") or "").strip()
    reasons: List[str] = []
    if not health:
        return ["無匯入健康資料"]
    total = int(health.get("total") or 0)
    tw = int(health.get("tw") or 0)
    two = int(health.get("two") or 0)
    em = int(health.get("em") or 0)
    chips = int(health.get("chips_nonzero") or 0)
    if total == 0:
        reasons.append(f"{label} 日 K 合計為 0")
    if tw == 0:
        reasons.append(f"{label} 上市為 0")
    if two == 0:
        reasons.append(f"{label} 上櫃為 0")
    if em < MIN_EM:
        reasons.append(f"{label} 興櫃 {em}/{MIN_EM} 未齊")
    if total >= 800 and chips < MIN_CHIPS_NONZERO:
        reasons.append(f"{label} 法人非0僅 {chips}（<{MIN_CHIPS_NONZERO}）")
    if total > 0 and tw > 0 and two > 0 and not sides_complete(tw, two):
        reasons.append(f"{label} 上市 {tw}/{MIN_TW} 上櫃 {two}/{MIN_TWO} 未齊")
    return reasons
MIN_TOTAL = 1500
_COMPLETE_DATE_CACHE: Dict[str, Any] = {}


def clear_complete_date_cache(db_path: str = "") -> None:
    if db_path:
        _COMPLETE_DATE_CACHE.pop(str(db_path), None)
    else:
        _COMPLETE_DATE_CACHE.clear()


def _health_readonly_uri(db_path: str) -> str:
    raw = str(db_path or "")
    if raw == ":memory:" or raw.startswith(":memory:"):
        return raw
    if raw.startswith("file:"):
        if "mode=" not in raw:
            raw = raw + ("&" if "?" in raw else "?") + "mode=ro"
        return raw
    return Path(raw).resolve().as_uri() + "?mode=ro"


def connect_health_readonly(
    db_path: str, timeout: float = _HEALTH_RO_TIMEOUT_S
) -> sqlite3.Connection:
    """/health 唯讀短逾時：mode=ro、timeout=0.4、busy_timeout=400、query_only。"""
    uri = _health_readonly_uri(db_path)
    if uri == ":memory:" or uri.startswith(":memory:"):
        con = sqlite3.connect(uri, timeout=timeout)
    else:
        con = sqlite3.connect(uri, uri=True, timeout=timeout)
    con.execute(f"PRAGMA busy_timeout={int(_HEALTH_BUSY_MS)}")
    con.execute("PRAGMA query_only=ON")
    return con


def db_liveness_ok(db_path: str, min_bytes: int = 1) -> bool:
    """健檢／開機閘：檔在＋SQLite 檔頭＋SELECT 1（短 busy_timeout）。

    不准在 /health／/live 熱路徑跑 PRAGMA quick_check——340MB 庫可卡 5～30 秒，
    Render 5 秒健檢超時會整段重開，海選 LOADING 停在中途秒數。
    完整 quick_check 留給開機背景／救庫。
    """
    path = str(db_path or "").strip()
    if not path or not os.path.isfile(path):
        return False
    try:
        if os.path.getsize(path) < int(min_bytes):
            return False
    except OSError:
        return False
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return False
    if not head.startswith(b"SQLite format 3"):
        return False
    try:
        conn = connect_health_readonly(path)
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
        return True
    except sqlite3.Error:
        return False


def db_quick_check_ok(db_path: str, min_bytes: int = 1_000_000) -> bool:
    """PRAGMA quick_check；損壞庫會讓基準日／資金輪動全亂。

    重、可卡數十秒——只准開機背景／救庫用，不准塞進 /health。
    """
    path = str(db_path or "").strip()
    if not path or not os.path.isfile(path):
        return False
    try:
        if os.path.getsize(path) < int(min_bytes):
            return False
    except OSError:
        return False
    try:
        conn = sqlite3.connect(path, timeout=5.0)
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            row = conn.execute("PRAGMA quick_check").fetchone()
        finally:
            conn.close()
        return bool(row) and str(row[0]).lower() == "ok"
    except sqlite3.DatabaseError:
        return False


def sides_complete(tw: int, two: int, min_tw: int = MIN_TW, min_two: int = MIN_TWO) -> bool:
    return int(tw or 0) >= int(min_tw) and int(two or 0) >= int(min_two)


def should_commit_quote_fetch(
    *,
    existing_tw: int,
    existing_two: int,
    new_tw: int,
    new_two: int,
) -> bool:
    """半套日（上市齊、上櫃 0）不能寫進庫，也不能覆蓋已經齊的完整日。"""
    if sides_complete(new_tw, new_two):
        return True
    return False


def count_markets(db_path: str, yyyymmdd: str) -> Tuple[int, int, int]:
    yyyymmdd = str(yyyymmdd or "").replace("-", "")[:8]
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    row = cur.execute(
        """
        SELECT
            SUM(CASE WHEN market IN ('TW','TSE') THEN 1 ELSE 0 END),
            SUM(CASE WHEN market IN ('TWO','OTC','ROCO') THEN 1 ELSE 0 END),
            COUNT(*)
        FROM daily_quotes
        WHERE date=?
        """,
        (yyyymmdd,),
    ).fetchone()
    conn.close()
    return int(row[0] or 0), int(row[1] or 0), int(row[2] or 0)


def latest_complete_emerging_date(
    db_path: str,
    *,
    min_em: int = MIN_EM,
    now=None,
    cap: Optional[str] = None,
) -> Optional[str]:
    """興櫃全日已進庫的最新開市日（列數 ≥ MIN_EM），不晚於 fuse_end。

    上市櫃未齊時，興櫃官方日若已齊，查股／大量區仍可用這日（不准卡死在昨收）。
    """
    from trading_calendar import fuse_end_trading_date, is_trading_weekday, normalize_ymd

    if cap:
        cap = normalize_ymd(cap)
    if not cap or len(cap) != 8:
        cap = fuse_end_trading_date(now)
    path = str(db_path or "").strip()
    if not path or not os.path.isfile(path):
        return None
    need = max(int(min_em or 0), int(MIN_EM))
    try:
        conn = sqlite3.connect(path, timeout=15.0)
        try:
            rows = conn.execute(
                """
                SELECT REPLACE(CAST(date AS TEXT), '-', '') AS d, COUNT(*) AS n
                FROM emerging_quotes
                GROUP BY d
                ORDER BY d DESC
                LIMIT 40
                """
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    for d_raw, n in rows:
        d = normalize_ymd(d_raw)
        if not d or d > cap:
            continue
        if not is_trading_weekday(d):
            continue
        if int(n or 0) >= need:
            return d
    return None


def latest_complete_quote_date(
    db_path: str,
    min_tw: int = MIN_TW,
    min_two: int = MIN_TWO,
    now=None,
    cap: Optional[str] = None,
) -> Optional[str]:
    """海選／決策用的基準日：上市＋上櫃同一天都進庫、週一～五、且不晚於上限。

    預設上限＝fuse_end（16:30 前不算今日）。觀察清單等盤後顯示可傳 cap＝今日（13:30 後）。
    """
    from trading_calendar import fuse_end_trading_date, is_trading_weekday, normalize_ymd

    if cap:
        cap = normalize_ymd(cap)
    if not cap or len(cap) != 8:
        cap = fuse_end_trading_date(now)
    stamp = None
    try:
        st = os.stat(db_path)
        stamp = (st.st_mtime_ns, st.st_size, min_tw, min_two, cap)
        hit = _COMPLETE_DATE_CACHE.get(db_path)
        if hit and hit[0] == stamp:
            return hit[1]
    except OSError:
        stamp = None
    path = str(db_path or "").strip()
    if not path:
        return None
    if path not in (":memory:",) and not path.startswith(":memory:") and not path.startswith("file:"):
        if not os.path.isfile(path):
            return None
    conn = connect_health_readonly(path)
    try:
        rows = conn.execute(
            """
            SELECT date AS d,
                   SUM(CASE WHEN market IN ('TW','TSE') THEN 1 ELSE 0 END) AS tw,
                   SUM(CASE WHEN market IN ('TWO','OTC','ROCO') THEN 1 ELSE 0 END) AS two
            FROM daily_quotes
            WHERE date IN (
                SELECT d FROM (
                    SELECT DISTINCT date AS d FROM daily_quotes
                    ORDER BY date DESC
                    LIMIT 40
                )
            )
            GROUP BY date
            ORDER BY d DESC
            """
        ).fetchall()
    finally:
        conn.close()
    found = None
    for date, tw, two in rows:
        d = normalize_ymd(date)
        if not d or d > cap:
            continue
        if not is_trading_weekday(d):
            continue
        if sides_complete(tw, two, min_tw=min_tw, min_two=min_two):
            found = d
            break
    if stamp is not None:
        _COMPLETE_DATE_CACHE[db_path] = (stamp, found)
    return found


def list_coverage_issues(
    db_path: str,
    min_tw: int = MIN_TW,
    min_two: int = MIN_TWO,
    min_total: int = MIN_TOTAL,
) -> List[Dict[str, Any]]:
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    rows = cur.execute(
        """
        SELECT date AS d,
               COUNT(*) AS n,
               SUM(CASE WHEN market IN ('TW','TSE') THEN 1 ELSE 0 END) AS tw,
               SUM(CASE WHEN market IN ('TWO','OTC','ROCO') THEN 1 ELSE 0 END) AS two
        FROM daily_quotes
        GROUP BY date
        ORDER BY d
        """
    ).fetchall()
    conn.close()
    out = []
    for date, n, tw, two in rows:
        tw_i, two_i, n_i = int(tw or 0), int(two or 0), int(n or 0)
        problems = []
        if n_i < min_total:
            problems.append(f"待補全日 {n_i}")
        if tw_i >= min_tw and two_i < min_two:
            problems.append(f"待補上櫃 {two_i}（上市 {tw_i}）")
        if two_i >= min_two and tw_i < min_tw:
            problems.append(f"待補上市 {tw_i}（上櫃 {two_i}）")
        if problems:
            out.append({"date": str(date), "tw": tw_i, "two": two_i, "total": n_i, "problems": problems})
    return out


def list_zero_row_weekday_gaps(
    db_path: str,
    *,
    start: str = "",
    end: str = "",
    limit: int = 0,
) -> List[Dict[str, Any]]:
    """歷史窗內工作日整日 0 列（GROUP BY 看不到的缺日）。週末不列入。

    只讀盤點；不把國定假當成薄日去觸發重抓。窗＝庫內 MIN/MAX(date)，可覆寫。
    """
    from datetime import timedelta

    from trading_calendar import is_trading_weekday, normalize_ymd

    path = str(db_path or "").strip()
    if not path:
        return []
    conn = sqlite3.connect(path)
    try:
        span = conn.execute(
            "SELECT MIN(date), MAX(date) FROM daily_quotes"
        ).fetchone()
        have_rows = conn.execute(
            "SELECT DISTINCT date FROM daily_quotes"
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    lo = normalize_ymd(start) or normalize_ymd((span or [None, None])[0])
    hi = normalize_ymd(end) or normalize_ymd((span or [None, None])[1])
    if not lo or not hi or lo > hi:
        return []
    present = {normalize_ymd(r[0]) for r in have_rows if r and r[0]}
    present.discard("")
    out: List[Dict[str, Any]] = []
    cur = datetime.strptime(lo, "%Y%m%d")
    last = datetime.strptime(hi, "%Y%m%d")
    cap = max(0, int(limit or 0))
    while cur <= last:
        ds = cur.strftime("%Y%m%d")
        if is_trading_weekday(ds) and ds not in present:
            out.append({"date": ds, "tw": 0, "two": 0, "total": 0, "kind": "zero_row_weekday"})
        cur += timedelta(days=1)
    return out[:cap] if cap else out


def audit_import(db_path: str, yyyymmdd: str = None, *, history: bool = True) -> Dict[str, Any]:
    """盤後匯入健康。history=False 略過全日覆蓋掃描，給資金頁封面用。"""
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.execute("PRAGMA busy_timeout=10000;")
    cur = conn.cursor()
    if not yyyymmdd:
        row = cur.execute("SELECT MAX(date) FROM daily_quotes").fetchone()
        yyyymmdd = str(row[0] or "").replace("-", "")
    else:
        yyyymmdd = str(yyyymmdd).replace("-", "")
    tw = cur.execute(
        "SELECT COUNT(*) FROM daily_quotes WHERE date=? AND market IN ('TW','TSE')",
        (yyyymmdd,),
    ).fetchone()[0]
    two = cur.execute(
        "SELECT COUNT(*) FROM daily_quotes WHERE date=? AND market IN ('TWO','OTC','ROCO')",
        (yyyymmdd,),
    ).fetchone()[0]
    total = cur.execute("SELECT COUNT(*) FROM daily_quotes WHERE date=?", (yyyymmdd,)).fetchone()[0]
    chip_n = cur.execute(
        """SELECT COUNT(*) FROM daily_quotes
           WHERE date=? AND (ABS(foreign_net)+ABS(trust_net)+ABS(dealer_net))>0""",
        (yyyymmdd,),
    ).fetchone()[0]
    try:
        em = cur.execute(
            "SELECT COUNT(*) FROM emerging_quotes WHERE date=?",
            (yyyymmdd,),
        ).fetchone()[0]
    except sqlite3.OperationalError:
        em = 0
    try:
        m_n = cur.execute("SELECT COUNT(*), MAX(yyyymm) FROM monthly_revenue").fetchone()
        # 不准 MAX(year), MAX(season) 各自取——會拼出不存在的 2026Q4。
        q_latest = cur.execute(
            "SELECT year, season FROM quarterly_income ORDER BY year DESC, season DESC LIMIT 1"
        ).fetchone()
        q_count = cur.execute("SELECT COUNT(*) FROM quarterly_income").fetchone()
        q_n = (
            int(q_count[0] or 0) if q_count else 0,
            int(q_latest[0]) if q_latest else 0,
            int(q_latest[1]) if q_latest else 0,
        )
    except sqlite3.OperationalError:
        m_n, q_n = (0, ""), (0, 0, 0)
    em_monthly_n = 0
    em_monthly_latest = ""
    em_monthly_head_n = 0
    em_monthly_head = ""
    try:
        latest_month_probe = str(m_n[1] or "")
        gate_ym = emerging_monthly_gate_month(latest_month_probe, yyyymmdd)
        if gate_ym:
            em_monthly_n = int(
                cur.execute(
                    "SELECT COUNT(*) FROM monthly_revenue WHERE market=? AND yyyymm=?",
                    ("EM", gate_ym),
                ).fetchone()[0]
                or 0
            )
            em_monthly_latest = gate_ym
        if latest_month_probe and latest_month_probe != gate_ym:
            em_monthly_head = latest_month_probe
            em_monthly_head_n = int(
                cur.execute(
                    "SELECT COUNT(*) FROM monthly_revenue WHERE market=? AND yyyymm=?",
                    ("EM", latest_month_probe),
                ).fetchone()[0]
                or 0
            )
        elif latest_month_probe:
            em_monthly_head = latest_month_probe
            em_monthly_head_n = int(em_monthly_n or 0)
        elif not gate_ym:
            row_em = cur.execute(
                "SELECT COUNT(*), MAX(yyyymm) FROM monthly_revenue WHERE market=?",
                ("EM",),
            ).fetchone()
            em_monthly_n = int(row_em[0] or 0)
            em_monthly_latest = str(row_em[1] or "")
            em_monthly_head = em_monthly_latest
            em_monthly_head_n = int(em_monthly_n or 0)
    except sqlite3.OperationalError:
        em_monthly_n, em_monthly_latest = 0, ""
        em_monthly_head_n, em_monthly_head = 0, ""
    try:
        x_n = cur.execute(
            "SELECT COUNT(*), MAX(CASE WHEN factor>0 THEN ex_date END) FROM ex_rights"
        ).fetchone()
    except sqlite3.OperationalError:
        x_n = (0, "")
    try:
        em_depth = int(
            cur.execute("SELECT COUNT(DISTINCT date) FROM emerging_quotes").fetchone()[0]
            or 0
        )
    except sqlite3.OperationalError:
        em_depth = 0
    conn.close()
    problems: List[str] = []
    if total == 0:
        problems.append(f"{yyyymmdd} 沒有日 K（休市或匯入失敗）")
    if tw >= MIN_TW and two < MIN_TWO:
        problems.append(f"待補上櫃 {two}/{MIN_TWO}（上市 {tw}）")
    if two >= MIN_TWO and tw < MIN_TW:
        problems.append(f"待補上市 {tw}/{MIN_TW}（上櫃 {two}）")
    if int(em or 0) < MIN_EM:
        problems.append(f"待補興櫃 {int(em or 0)}/{MIN_EM}")
    if total >= 800 and chip_n < 100:
        problems.append(f"待補法人（非0僅 {chip_n}）")
    latest_month = str(m_n[1] or "")
    # 月營收只記狀態、不進 problems／不擋 today_ok（靜態補齊；不准提醒／incomplete）
    monthly_note = monthly_revenue_status(int(m_n[0] or 0), latest_month, today_ymd=yyyymmdd)
    try:
        from fundamentals import filing_month_coverage

        cover = filing_month_coverage(db_path, previous_calendar_month(yyyymmdd))
        monthly_note = dict(monthly_note or {})
        monthly_note["coverage"] = cover
        if cover.get("thin"):
            # 連假漏抓訊號：只記狀態，仍不擋 fuse；排程／查股 ensure 會續補
            monthly_note["thin_filing"] = True
            monthly_note["label"] = (
                str(monthly_note.get("label") or "")
                + f"；本檔期列數偏薄 {cover.get('n')}/{cover.get('prev_n')}"
            ).lstrip("；")
    except Exception:
        pass
    if int(x_n[0] or 0) < 50:
        problems.append("待補除權息")
    # today_ok＝日資料閘（上市／上櫃／興櫃日 K＋法人）；月營收／除權息不卡 fuse
    day_ok = increment_health_ok(
        {
            "date": yyyymmdd,
            "tw": int(tw or 0),
            "two": int(two or 0),
            "em": int(em or 0),
            "total": int(total or 0),
            "chips_nonzero": int(chip_n or 0),
        }
    )
    # problems 仍可含除權息等軟缺，但今天日資料齊＝today_ok（月營收永不拉垮）
    today_ok = day_ok
    hist = list_coverage_issues(db_path) if history else []
    return {
        "date": yyyymmdd,
        "tw": int(tw or 0),
        "two": int(two or 0),
        "em": int(em or 0),
        "em_days": int(em_depth or 0),
        "total": int(total or 0),
        "chips_nonzero": int(chip_n or 0),
        "monthly_n": int(m_n[0] or 0),
        "latest_month": latest_month,
        "monthly_note": monthly_note,
        "em_monthly_n": int(em_monthly_n or 0),
        "em_monthly_latest": em_monthly_latest or "",
        "em_monthly_head_n": int(em_monthly_head_n or 0),
        "em_monthly_head": em_monthly_head or "",
        "income_n": int(q_n[0] or 0),
        "latest_quarter": f"{q_n[1]}Q{q_n[2]}" if q_n[1] else "",
        "ex_rights_n": int(x_n[0] or 0),
        "latest_ex": x_n[1] or "",
        "ok": today_ok,
        "today_ok": today_ok,
        "problems": problems,
        "history_issues": hist,
        "history_issue_n": len(hist),
    }


def expected_latest_revenue_month(today_ymd: str = "") -> str:
    """依法次月 10 日前應公布的最新月。10 號前健康檢查不把「還沒整期換檔」當缺資料。

    已先公告的個股（例如緯穎 8 月營收 9/8 就上公開資訊觀測站）不走這條期限，
    由 fundamentals.fetch_mops_monthly_filings 每天對 NAS 彙總表補入。
    """
    raw = _audit_today(today_ymd)
    y, m, d = int(raw[:4]), int(raw[4:6]), int(raw[6:8])
    m -= 2 if d < 11 else 1
    while m <= 0:
        m += 12
        y -= 1
    return f"{y:04d}{m:02d}"


def previous_calendar_month(today_ymd: str = "") -> str:
    raw = _audit_today(today_ymd)
    y, m = int(raw[:4]), int(raw[4:6])
    m -= 1
    if m <= 0:
        m = 12
        y -= 1
    return f"{y:04d}{m:02d}"


def _audit_today(today_ymd: str = "") -> str:
    raw = str(today_ymd or "").replace("-", "")[:8]
    if len(raw) != 8 or not raw.isdigit():
        return datetime.now().strftime("%Y%m%d")
    return raw


def monthly_revenue_status(
    monthly_n: int,
    latest_month: str,
    *,
    today_ymd: str = "",
) -> Dict[str, Any]:
    """月營收要分「庫真的沒抓」跟「官方還沒公布」，不能天天喊待補。"""
    expected = expected_latest_revenue_month(today_ymd)
    prev = previous_calendar_month(today_ymd)
    latest = str(latest_month or "").replace("-", "")[:6]
    if int(monthly_n or 0) < 200:
        return {
            "ok": False,
            "missing": True,
            "unpublished": False,
            "expected": expected,
            "latest": latest,
            "problem": "待補月營收（庫內列數不足）",
            "label": "待補月營收（庫內列數不足）",
        }
    if latest and latest < prev:
        return {
            "ok": True,
            "missing": False,
            "unpublished": True,
            "expected": expected,
            "latest": latest,
            "problem": "",
            "label": f"{latest}（官方尚未公布 {prev}）",
        }
    return {
        "ok": True,
        "missing": False,
        "unpublished": False,
        "expected": expected,
        "latest": latest,
        "problem": "",
        "label": f"{latest or '—'}（已跟上官方）",
    }


def quote_lineage(db_path: str, days: int = 5) -> Dict[str, Any]:
    """最近幾個交易日的日K是哪個來源、哪一輪寫進來的。

    出現可疑數字時，沒有這個就只能猜是官方資料錯、還是我們某條補齊路徑寫壞。
    舊列（加欄位之前寫的）source 為空，這裡照實回報而不假裝知道。
    """
    path = str(db_path or "").strip()
    if not path or not os.path.isfile(path):
        return {"ok": False, "reason": "資料庫不存在", "days": []}
    try:
        conn = sqlite3.connect(path)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(daily_quotes)")}
        if "source" not in cols or "fetched_at" not in cols:
            conn.close()
            return {"ok": False, "reason": "尚未升級溯源欄位", "days": []}
        rows = conn.execute(
            """
            SELECT replace(date,'-','') AS d,
                   COALESCE(NULLIF(source,''),'(未記錄)') AS src,
                   COUNT(*) AS n,
                   MAX(fetched_at) AS last_fetch
            FROM daily_quotes
            WHERE replace(date,'-','') IN (
                SELECT replace(date,'-','') FROM daily_quotes
                GROUP BY replace(date,'-','')
                ORDER BY replace(date,'-','') DESC
                LIMIT ?
            )
            GROUP BY d, src
            ORDER BY d DESC, src
            """,
            (max(1, int(days)),),
        ).fetchall()
        conn.close()
    except sqlite3.Error as exc:
        return {"ok": False, "reason": str(exc), "days": []}

    by_day: Dict[str, Dict[str, Any]] = {}
    for d, src, n, last_fetch in rows:
        entry = by_day.setdefault(str(d), {"date": str(d), "sources": {}, "last_fetch": ""})
        entry["sources"][str(src)] = int(n or 0)
        if str(last_fetch or "") > entry["last_fetch"]:
            entry["last_fetch"] = str(last_fetch or "")
    return {"ok": True, "days": [by_day[k] for k in sorted(by_day, reverse=True)]}


def _schema_health_safe(db_path: str) -> Dict[str, Any]:
    try:
        from db_migrations import schema_health

        return schema_health(db_path)
    except Exception as exc:
        return {"ok": False, "reason": str(exc)}


def inventory_payload(db_path: str) -> Dict[str, Any]:
    """給 Render /inventory 對表：哪些日要補、財報／除權息／母體有幾列。"""
    if not db_quick_check_ok(db_path):
        return {
            "ok": False,
            "error": "database disk image is malformed",
            "latest_complete": "",
            "as_of": "",
        }
    health = audit_import(db_path)
    complete = latest_complete_quote_date(db_path)
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    tables = [r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY 1")]
    counts: Dict[str, int] = {}
    for t in (
        "daily_quotes",
        "emerging_quotes",
        "monthly_revenue",
        "quarterly_income",
        "ex_rights",
        "stock_universe",
        "technical_indicators",
        "daily_sector_flow",
    ):
        if t in tables:
            counts[t] = int(cur.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] or 0)
        else:
            counts[t] = 0
    span = cur.execute(
        "SELECT MIN(date), MAX(date), COUNT(DISTINCT date) FROM daily_quotes"
    ).fetchone() if "daily_quotes" in tables else ("", "", 0)
    em_day = ""
    em_day_n = 0
    if "emerging_quotes" in tables:
        try:
            em_row = cur.execute(
                "SELECT date, COUNT(*) FROM emerging_quotes GROUP BY date ORDER BY date DESC LIMIT 1"
            ).fetchone()
            if em_row:
                em_day = str(em_row[0] or "")
                em_day_n = int(em_row[1] or 0)
        except sqlite3.Error:
            em_day, em_day_n = "", 0
    em_m_n = int(health.get("em_monthly_n") or 0)
    em_m_latest = str(health.get("em_monthly_latest") or "")
    conn.close()
    gaps = health.get("history_issues") or []
    zero_row_gaps = list_zero_row_weekday_gaps(db_path, start=span[0] or "", end=span[1] or "")
    disk: Dict[str, Any] = {"path": str(db_path or ""), "bytes": 0, "mb": 0.0}
    try:
        nbytes = int(os.path.getsize(db_path))
        disk = {
            "path": str(db_path or ""),
            "bytes": nbytes,
            "mb": round(nbytes / (1024 * 1024), 1),
        }
    except OSError:
        pass
    today_ok = bool(health.get("today_ok") if "today_ok" in health else health.get("ok"))
    return {
        "ok": today_ok,
        "today_ok": today_ok,
        "history_ok": int(health.get("history_issue_n") or 0) == 0,
        "disk": disk,
        "latest_complete": complete or "",
        "as_of": health.get("date") or "",
        "quotes": {
            "rows": counts.get("daily_quotes") or 0,
            "days": int(span[2] or 0),
            "from": span[0] or "",
            "to": span[1] or "",
            "tw": int(health.get("tw") or 0),
            "two": int(health.get("two") or 0),
            "em": int(health.get("em") or 0),
            "total": int(health.get("total") or 0),
            "chips_nonzero": int(health.get("chips_nonzero") or 0),
        },
        "emerging_quotes": {
            "rows": counts.get("emerging_quotes") or 0,
            "latest_date": em_day,
            "latest_n": em_day_n,
            "days": int(health.get("em_days") or 0),
        },
        "monthly_revenue": {
            "rows": counts.get("monthly_revenue") or 0,
            "latest": health.get("latest_month") or "",
            "em_rows": em_m_n,
            "em_latest": em_m_latest,
            "em_head_rows": int(health.get("em_monthly_head_n") or 0),
            "em_head": str(health.get("em_monthly_head") or ""),
        },
        "quarterly_income": {"rows": counts.get("quarterly_income") or 0, "latest": health.get("latest_quarter") or ""},
        "ex_rights": {"rows": counts.get("ex_rights_n") or counts.get("ex_rights") or 0, "latest": health.get("latest_ex") or ""},
        "stock_universe": {"rows": counts.get("stock_universe") or 0},
        "daily_sector_flow": {"rows": counts.get("daily_sector_flow") or 0},
        "tables": tables,
        "schema": _schema_health_safe(db_path),
        "lineage": quote_lineage(db_path),
        "gap_n": int(health.get("history_issue_n") or 0),
        "gaps": [{"date": x.get("date"), "tw": x.get("tw"), "two": x.get("two"), "total": x.get("total")} for x in gaps[:50]],
        "zero_row_weekday_gap_n": len(zero_row_gaps),
        "zero_row_weekday_gaps": [
            {"date": x.get("date"), "tw": x.get("tw"), "two": x.get("two"), "total": x.get("total")}
            for x in zero_row_gaps[:50]
        ],
        "fill": health.get("problems") or [],
    }


def release_publish_blockers(
    db_path: str,
    cap: str = None,
    min_quote_rows: int = 100000,
) -> List[str]:
    """盤後 zip 能不能蓋掉舊 Release：今天兩邊齊、法人、月營收、除權息都要在。"""
    try:
        from config import fuse_end_date

        cap = str(cap or fuse_end_date() or "").replace("-", "")[:8]
    except Exception:
        cap = str(cap or "").replace("-", "")[:8]
    inv = inventory_payload(db_path)
    quotes = inv.get("quotes") or {}
    reasons: List[str] = []
    if int(quotes.get("rows") or 0) < int(min_quote_rows):
        reasons.append(f"日K總列 {quotes.get('rows') or 0} 太少（<{min_quote_rows}）")
    complete = str(inv.get("latest_complete") or "")
    if not complete:
        reasons.append("沒有上市＋上櫃都齊的交易日")
    elif cap and complete < cap:
        reasons.append(f"基準日 {complete} 還沒到可融合日 {cap}，舊包不能蓋")
    if int(quotes.get("chips_nonzero") or 0) < 800:
        reasons.append(f"法人非0僅 {quotes.get('chips_nonzero') or 0}")
    monthly_n = int((inv.get("monthly_revenue") or {}).get("rows") or 0)
    if monthly_n < 200:
        reasons.append("月營收未進庫")
    ex_n = int((inv.get("ex_rights") or {}).get("rows") or 0)
    if ex_n < 100:
        reasons.append("除權息未進庫")
    return reasons


def can_publish_release(db_path: str, cap: str = None) -> Dict[str, Any]:
    inv = inventory_payload(db_path)
    reasons = release_publish_blockers(db_path, cap=cap)
    return {
        "ok": not reasons,
        "reasons": reasons,
        "latest_complete": inv.get("latest_complete") or "",
        "gap_n": int(inv.get("gap_n") or 0),
        "quotes": inv.get("quotes") or {},
        "monthly_revenue": inv.get("monthly_revenue") or {},
        "ex_rights": inv.get("ex_rights") or {},
        "daily_sector_flow": inv.get("daily_sector_flow") or {},
    }


def format_audit_plain(health: Dict[str, Any]) -> str:
    """人話報告：先講今天日資料正不正常；月營收只報標籤、不當故障／不提醒。"""
    date = health.get("date") or ""
    today_ok = bool(health.get("today_ok") if "today_ok" in health else increment_health_ok(health))
    day_reasons = [] if today_ok else increment_health_failures(health, cap=str(date))
    head = "今天正常" if today_ok else "今天異常"
    lines = [
        f"盤後匯入 {date}：{head}。上市 {health.get('tw')}　上櫃 {health.get('two')}　興櫃 {health.get('em', 0)}　合計 {health.get('total')}",
    ]
    month_note = health.get("monthly_note") or monthly_revenue_status(
        int(health.get("monthly_n") or 0),
        str(health.get("latest_month") or ""),
        today_ymd=str(date),
    )
    lines.append(
        f"法人非0 {health.get('chips_nonzero')}　月營收 {health.get('monthly_n')}　{month_note.get('label')}"
        f"　季報 {health.get('income_n')}（{health.get('latest_quarter')}）"
        f"　除權息 {health.get('ex_rights_n')}（{health.get('latest_ex')}）"
    )
    # 月營收永不進「今天真的缺」（靜態補齊；不准提醒）
    soft = [p for p in (health.get("problems") or []) if "月營收" not in str(p)]
    if day_reasons:
        lines.append("今天真的缺：" + "；".join(day_reasons))
    elif soft:
        lines.append("其他待補（不擋融合）：" + "；".join(soft))
    n = int(health.get("history_issue_n") or 0)
    if n:
        sample = health.get("history_issues") or []
        bits = [f"{x['date']} 上市{x['tw']}/上櫃{x['two']}" for x in sample[:6]]
        lines.append(f"舊日缺邊 {n} 日（不影響今天是否齊）：" + "、".join(bits))
    else:
        lines.append("歷史開盤日上市／上櫃兩邊都齊。")
    return "\n".join(lines)


def verify_increment_import(db_path: str, cap: str = None) -> Dict[str, Any]:
    """盤後 increment 跑完後的硬性關卡（CI／排程）。該有的數字為 0 一律不通過。

    檢查當日上市／上櫃／興櫃／合計／法人等非零門檻；Release zip 完整性另由 can_publish_release 關卡負責。
    """
    try:
        from config import fuse_end_date
    except Exception:
        fuse_end_date = lambda: ""  # type: ignore

    cap = str(cap or fuse_end_date() or "").replace("-", "")[:8]
    health = audit_import(db_path, cap) if cap else audit_import(db_path)
    reasons: List[str] = list(increment_health_failures(health, cap=cap))

    return {
        "ok": not reasons,
        "cap": cap,
        "reasons": reasons,
        "health": health,
    }
