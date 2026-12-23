# -*- coding: utf-8 -*-
"""AUDIT-LIVE-TERMINAL-V2：唯讀抽測線上 /terminal-v2，不寫庫、不改正式實碼。

實際 endpoint（核實 terminal_v2_api.handle_request）：
  GET /health
  GET /api/v2/chart-payload?symbol={sid}&tf=60m&mode=auto
沒有 /api/terminal-v2/stock/{symbol} 這條路由。
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

TAIPEI = timezone(timedelta(hours=8))
BASE = "https://waynebot-service.onrender.com"
PAUSE_S = 0.4
TIMEOUT_S = 45

# 本階段交付 20 檔總表；清單涵蓋權值／記憶體／PQC／QKD／低軌／機器人／處置／興櫃／強弱／大盤。
SYMBOLS = (
    "TWII", "2330", "2317", "2408", "8374", "2049", "2374", "4576", "8996", "2466",
    "7717", "8046", "1260", "5205", "7750", "4585", "2359", "2365", "2382", "3231",
)

ENUM_LEAK = re.compile(
    r"\b(PARABOLIC_RUN|V_TOP|HS_TOP|H_AND_S|HEAD_AND_SHOULDERS|BOX_[A-Z0-9_]+|"
    r"DISPOSITION_RANGE|LIQUIDITY_FROZEN|EX_RIGHTS_RESET|INSUFFICIENT_DATA|"
    r"WAVE_[0-9A-Z_]+|BOTTOM_REBOUND|BREAKOUT_READY)\b"
)
FAKE_PROB = re.compile(r"(機率|勝率|把握)[^。；\n]{0,12}\d{1,3}\s*%|\d{1,3}\s*%\s*(機率|勝率|把握)")
ELIM_HIT = ("條件未符", "未確認")
INDEX_SIDS = {"TWII", "OTC", "TWOII"}


def _now() -> datetime:
    return datetime.now(TAIPEI)


def _hhmm(now: datetime) -> int:
    return now.hour * 60 + now.minute


def _in_session_d_window(now: datetime) -> bool:
    if now.weekday() >= 5:
        return False
    return 9 * 60 + 5 <= _hhmm(now) <= 13 * 60 + 30


def _get(url: str) -> Tuple[int, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "WayneBot-live-terminal-audit/v2", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            raw = resp.read()
            text = raw.decode("utf-8", errors="replace")
            try:
                return int(resp.status), json.loads(text)
            except json.JSONDecodeError:
                return int(resp.status), {"_non_json": text[:400]}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            return int(exc.code), json.loads(body)
        except json.JSONDecodeError:
            return int(exc.code), {"error": body[:400]}
    except Exception as exc:
        return 0, {"error": str(exc)}


def _num(v: Any) -> Optional[float]:
    try:
        if v is None or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _ymd(v: Any) -> str:
    s = str(v or "").replace("-", "").replace("/", "")[:8]
    return s if len(s) == 8 and s.isdigit() else ""


def _walk_texts(obj: Any, skip_keys: set) -> List[str]:
    out: List[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in skip_keys:
                continue
            out.extend(_walk_texts(v, skip_keys))
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_walk_texts(item, skip_keys))
    elif isinstance(obj, str):
        out.append(obj)
    return out


def _last_same_day_bar(bars: List[Dict[str, Any]], day: str) -> Optional[Dict[str, Any]]:
    if not day:
        return bars[-1] if bars else None
    same = [b for b in bars if _ymd(b.get("trade_date")) == day]
    return same[-1] if same else None


def _vol(bar: Optional[Dict[str, Any]]) -> Optional[float]:
    if not bar:
        return None
    for key in ("volume", "est_volume", "v"):
        n = _num(bar.get(key))
        if n is not None:
            return n
    ohlc = bar.get("ohlc_raw") or bar.get("ohlc_adj") or {}
    return _num(ohlc.get("v"))


def audit_one(sid: str, body: Dict[str, Any], http: int, now: datetime) -> Dict[str, Any]:
    issues: List[Dict[str, Any]] = []
    pres = body.get("presentation") or {}
    header = pres.get("header") or {}
    verdict = pres.get("verdict") or {}
    payload = body.get("payload") or {}
    daily = payload.get("bars_daily") or []
    bars_60 = payload.get("bars_60m") or []
    as_of = _ymd(body.get("as_of_date") or header.get("as_of_date") or (payload.get("meta") or {}).get("as_of_date"))
    intra = str(body.get("intraday_status") or "")
    price = _num(header.get("price_raw"))
    primary = str(verdict.get("primary_name_zh") or verdict.get("primary_code") or "—")
    has_min = bool(bars_60) and intra not in ("missing", "unavailable_frozen")

    last_d = daily[-1] if daily else None
    d_vol = _vol(last_d)
    d_close = _num((last_d or {}).get("ohlc_raw", {}).get("c")) if last_d else None
    if d_close is None and last_d:
        d_close = _num((last_d.get("ohlc_adj") or {}).get("c"))
    d_day = _ymd((last_d or {}).get("trade_date"))

    last_60 = _last_same_day_bar(bars_60, d_day or as_of)
    v60 = _vol(last_60)

    # A：日K今日量>0 但 60m 最新當日柱量==0（有分K才比；缺分K歸 F）
    if d_vol is not None and d_vol > 0 and last_60 is not None and v60 is not None and v60 == 0:
        issues.append({
            "code": "A",
            "type": "盤中分K量0矛盾",
            "detail": f"日K量={d_vol:g}（{d_day or as_of}）但 60m 當日最新柱量=0 ts={last_60.get('timestamp') or last_60.get('trade_date')}",
        })

    # B：主判／次候選出現某型態，刪去表同時寫同一型態未確認／條件未符
    claimed: List[Tuple[str, str]] = []
    pc = str(verdict.get("primary_code") or "")
    pn = str(verdict.get("primary_name_zh") or "")
    if pc or pn:
        claimed.append((pc, pn or pc))
    for alt in pres.get("alternatives") or []:
        claimed.append((str(alt.get("code") or ""), str(alt.get("name") or alt.get("code") or "")))
    for row in pres.get("elim_rows") or []:
        reasons = [str(x) for x in (row.get("reject_reasons") or [])]
        if not any(any(tag in r for tag in ELIM_HIT) for r in reasons):
            continue
        code = str(row.get("code") or "")
        name = str(row.get("name") or "")
        for cc, nn in claimed:
            if (cc and code and cc == code) or (nn and name and nn == name):
                issues.append({
                    "code": "B",
                    "type": "文案自相矛盾",
                    "detail": f"主判／次候選「{nn or cc}」({cc}) 同時在刪去表「{name or code}」({code}) 理由={reasons}",
                })
                break

    # C：空方目標>現價、多方目標<現價、失效距現價>25%（非同價）
    tv = pres.get("targets_view") or {}
    direction = str(verdict.get("direction") or (pres.get("three_lines") or {}).get("direction") or "")
    for row in tv.get("rows") or []:
        tgt = _num(row.get("target_px"))
        if price is None or tgt is None or abs(tgt - price) < 1e-9:
            continue
        status = str(row.get("status") or "")
        if direction == "bear" and tgt > price:
            issues.append({
                "code": "C",
                "type": "三線與距離失真",
                "detail": f"空方目標 {tgt:g} > 現價 {price:g}（{row.get('label')} status={status}）",
            })
        if direction != "bear" and tgt < price:
            issues.append({
                "code": "C",
                "type": "三線與距離失真",
                "detail": f"多方目標 {tgt:g} < 現價 {price:g}（{row.get('label')} status={status}）",
            })
    for row in (pres.get("three_lines") or {}).get("rows") or []:
        if row.get("key") not in ("invalidation", "defense_invalidation"):
            continue
        px = _num(row.get("px_adj"))
        dist = _num(row.get("dist_pct"))
        if price is None or px is None or abs(px - price) < 1e-9:
            continue
        if dist is not None and abs(dist) > 25:
            issues.append({
                "code": "C",
                "type": "三線與距離失真",
                "detail": f"失效價 {px:g} 距現價 {price:g} 為 {dist:g}%（>{25}% 且非同價）",
            })

    # D：盤中 09:05–13:30 非即時／現價<=0／與日K收盤差幅異常
    quote_mode = str(body.get("quote_mode") or header.get("quote_mode") or "")
    in_win = _in_session_d_window(now)
    if in_win and quote_mode and quote_mode != "intraday_live" and sid not in INDEX_SIDS:
        # 興櫃凍結本來就不是即時分K來源，仍算「非即時」但標註市場
        mkt = str(header.get("market") or "")
        issues.append({
            "code": "D",
            "type": "報價異常或停滯",
            "detail": f"盤中窗內 quote_mode={quote_mode}（market={mkt} intraday_status={intra}）",
        })
    if in_win and sid in INDEX_SIDS and quote_mode and quote_mode != "intraday_live":
        issues.append({
            "code": "D",
            "type": "報價異常或停滯",
            "detail": f"盤中窗內指數 quote_mode={quote_mode}",
        })
    if price is not None and price <= 0:
        issues.append({"code": "D", "type": "報價異常或停滯", "detail": f"現價={price}"})
    if price is not None and d_close is not None and d_close > 0:
        gap = abs(price / d_close - 1.0) * 100.0
        cap = 5.0 if sid in INDEX_SIDS else 10.5
        # 盤中現價對「同一日」日K收才比；若日K末日是昨日，用昨收比漲跌停
        same_session = d_day == now.strftime("%Y%m%d")
        if same_session and gap > cap:
            issues.append({
                "code": "D",
                "type": "報價異常或停滯",
                "detail": f"現價 {price:g} 與日K收 {d_close:g} 差 {gap:.2f}%（門檻 {cap:g}% 日={d_day}）",
            })
        elif (not same_session) and in_win and gap > cap:
            issues.append({
                "code": "D",
                "type": "報價異常或停滯",
                "detail": f"現價 {price:g} 與日K末日收 {d_close:g}（{d_day}）差 {gap:.2f}%",
            })

    # E：只掃右卡給人看的字，不掃 primary_code／quick_read.now 機器碼
    skip = {
        "primary_code", "code", "schema", "quote_mode", "match_status", "direction",
        "key", "role", "basis", "trigger_mode", "status", "level", "prev", "now",
        "reason", "suppressed_reason",
    }
    texts = _walk_texts({
        "quick_read": (pres.get("quick_read") or {}).get("text"),
        "why_chain": pres.get("why_chain"),
        "discipline_1line": (pres.get("discipline_1line") or {}).get("text"),
        "conditional_scenarios": (pres.get("conditional_scenarios") or {}).get("lines"),
        "regime_banner": pres.get("regime_banner"),
        "alternatives": [a.get("name") for a in (pres.get("alternatives") or [])],
        "elim_rows": [(r.get("name"), r.get("reject_reasons")) for r in (pres.get("elim_rows") or [])],
        "verdict_name": verdict.get("primary_name_zh"),
        "health_warnings": [w.get("text") for w in (pres.get("health_warnings") or [])],
        "status_cells": [(c.get("label"), c.get("value"), c.get("note")) for c in (pres.get("status_cells") or [])],
        "three_lines_notes": [(r.get("label"), r.get("note"), r.get("merged_text")) for r in (pres.get("three_lines") or {}).get("rows") or []],
        "targets_anchor": [r.get("anchor_note") for r in tv.get("rows") or []],
        "ladder": [r.get("label") for r in pres.get("support_ladder") or []],
    }, skip)
    blob = "｜".join(texts)
    for m in ENUM_LEAK.finditer(blob):
        issues.append({"code": "E", "type": "呈現層紅線外洩", "detail": f"英文枚舉外洩 {m.group(1)}"})
    for m in FAKE_PROB.finditer(blob):
        issues.append({"code": "E", "type": "呈現層紅線外洩", "detail": f"假機率文案「{m.group(0)}」"})
    for line in (pres.get("conditional_scenarios") or {}).get("lines") or []:
        if "%" in str(line) and not re.search(r"等比例", str(line)):
            issues.append({"code": "E", "type": "呈現層紅線外洩", "detail": f"條件劇本含％：{line}"})

    # F：分K覆蓋缺口
    if intra in ("missing", "unavailable_frozen") or not bars_60:
        issues.append({
            "code": "F",
            "type": "分K覆蓋缺口",
            "detail": f"intraday_status={intra or 'empty'} bars_60m={len(bars_60)}",
        })
    elif intra == "stale_prev_day":
        issues.append({
            "code": "F",
            "type": "分K覆蓋缺口",
            "detail": f"分K只到前一日 as_of={as_of} last60={_ymd((bars_60[-1] or {}).get('trade_date'))}",
        })

    if http != 200:
        issues.append({"code": "D", "type": "報價異常或停滯", "detail": f"HTTP {http} error={body.get('error')}"})

    return {
        "symbol": sid,
        "http": http,
        "price": price,
        "primary": primary,
        "direction": direction,
        "quote_mode": quote_mode,
        "intraday_status": intra,
        "has_minute": has_min,
        "as_of": as_of,
        "daily_vol": d_vol,
        "bar60_vol": v60,
        "issues": issues,
        "codes": sorted({i["code"] for i in issues}),
    }


def _fmt_price(n: Optional[float]) -> str:
    if n is None:
        return "—"
    if n >= 1000:
        return f"{n:,.2f}".rstrip("0").rstrip(".")
    return f"{n:g}"


def main() -> int:
    now = _now()
    print(f"=== AUDIT-LIVE-TERMINAL-V2 {now.strftime('%Y-%m-%d %H:%M:%S')} Asia/Taipei ===")
    print(f"base={BASE}")
    print("endpoint=/api/v2/chart-payload?symbol={{sid}}&tf=60m&mode=auto  （無 /api/terminal-v2/stock/{{symbol}}）")
    print(f"n={len(SYMBOLS)} pause={PAUSE_S}s 唯讀 GET，不寫庫")
    print()

    h_code, health = _get(BASE + "/health")
    print("【1】/health 摘要")
    if not isinstance(health, dict):
        print(f"HTTP {h_code} 無法解析")
        health = {}
    sha = health.get("git_sha") or health.get("commit") or "—"
    status = health.get("status") or ("healthy" if health.get("ok") else "—")
    print(f"HTTP {h_code}  status={status}  serving={health.get('serving')}  ok={health.get('ok')}")
    print(f"git_sha={sha}")
    print(f"last_hygiene_ok={health.get('last_hygiene_ok')}  last_hygiene_at={health.get('last_hygiene_at')}")
    print(f"db_ok={health.get('db_ok')}  polling_alive={health.get('polling_alive')}  disk_ok={health.get('disk_ok')}")
    print()

    rows: List[Dict[str, Any]] = []
    for i, sid in enumerate(SYMBOLS):
        url = f"{BASE}/api/v2/chart-payload?symbol={sid}&tf=60m&mode=auto"
        code, body = _get(url)
        if not isinstance(body, dict):
            body = {"error": "non-object"}
        rows.append(audit_one(sid, body, code, now))
        if i + 1 < len(SYMBOLS):
            time.sleep(PAUSE_S)

    print("【2】20 檔體檢總表")
    print(f"{'代號':<8}{'現價':>10}  {'主判':<16}{'分K':<6}{'異常'}")
    print("-" * 72)
    for r in rows:
        codes = ",".join(r["codes"]) if r["codes"] else "—"
        minute = "有" if r["has_minute"] else "無"
        print(f"{r['symbol']:<8}{_fmt_price(r['price']):>10}  {str(r['primary'])[:16]:<16}{minute:<6}{codes}")
    print()

    by: Dict[str, List[str]] = {k: [] for k in "ABCDEF"}
    for r in rows:
        for iss in r["issues"]:
            by[iss["code"]].append(f"{r['symbol']}  {iss['type']}  {iss['detail']}")

    labels = {
        "A": "盤中分K量0矛盾",
        "B": "文案自相矛盾",
        "C": "三線與距離失真",
        "D": "報價異常或停滯",
        "E": "呈現層紅線外洩",
        "F": "分K覆蓋缺口",
    }
    print("【3】異常明細（A~F）")
    for k in "ABCDEF":
        items = by[k]
        print(f"\n[{k}. {labels[k]}]  {len(items)} 筆")
        if not items:
            print("  （無）")
            continue
        for line in items:
            print(f"  - {line}")

    have_m = [r["symbol"] for r in rows if r["has_minute"]]
    miss_m = [r["symbol"] for r in rows if not r["has_minute"]]
    print("\n【F 覆蓋統計】")
    print(f"有分K（{len(have_m)}）：{', '.join(have_m) or '—'}")
    print(f"缺分K（{len(miss_m)}）：{', '.join(miss_m) or '—'}")
    print(f"\n抽測結束 {datetime.now(TAIPEI).strftime('%Y-%m-%d %H:%M:%S')} Asia/Taipei")
    return 0


if __name__ == "__main__":
    sys.exit(main())
