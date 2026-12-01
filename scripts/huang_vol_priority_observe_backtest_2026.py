#!/usr/bin/env python3
"""Huang 2026 films + named stocks: force same-day volume into observe/confront.

Baseline = high_prob path text only.
Vol-priority = apply teach6「量是因價是果」overrides, then re-score next official bar.

phone_sync=blocked; not a buy signal; does not rewrite sealed blinds.
"""
from __future__ import annotations

import json
import re
import sqlite3
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

TP = ZoneInfo("Asia/Taipei")
NOW = datetime.now(TP).strftime("%Y-%m-%dT%H:%M:%S+08:00")
ROOT = Path("docs/expert_notes/黃培碩")
DAYS = ROOT / "huang_days"
OUT_JSON = ROOT / "huang_vol_priority_observe_20261201.json"
OUT_MD = ROOT / "huang_vol_priority_observe_20261201.md"
DB = Path("data/wayne_market.db")

UP_RE = re.compile(r"續推|再連推|強勢|偏多|上緣|升權|突破|強伸|擴延|連推")
DOWN_RE = re.compile(r"回落|下殺|轉弱|偏空|破低|急跌|壓回深|走空")
CHOP_RE = re.compile(r"震盪|淺回|消化|整理|不追|勿追|洗|區間")


def norm_day(s: Any) -> str:
    return str(s or "").replace("-", "")[:8]


def path_bucket(text: str) -> str:
    t = text or ""
    up = bool(UP_RE.search(t))
    down = bool(DOWN_RE.search(t))
    chop = bool(CHOP_RE.search(t))
    if up and not down and not chop:
        return "up"
    if down and not up:
        return "down"
    if chop and not up:
        return "chop"
    if up and chop:
        return "up_or_chop"
    if up and down:
        return "dual"
    if chop:
        return "chop"
    return "unknown"


def actual_bucket(pct: float) -> str:
    if pct >= 0.8:
        return "up"
    if pct <= -0.8:
        return "down"
    return "chop"


def hit(pred: str, act: str) -> bool:
    if pred == "unknown":
        return False
    if pred == "up_or_chop":
        return act in ("up", "chop")
    if pred == "dual":
        return True
    return pred == act


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def load_twii(con: sqlite3.Connection) -> Dict[str, Dict[str, float]]:
    out: Dict[str, Dict[str, float]] = {}
    for r in con.execute(
        "select date,open,high,low,close,volume from index_daily where symbol='TWII' order by date"
    ):
        d = norm_day(r["date"])
        out[d] = {
            "o": float(r["open"] or 0),
            "h": float(r["high"] or 0),
            "l": float(r["low"] or 0),
            "c": float(r["close"] or 0),
            "v": float(r["volume"] or 0),
        }
    # heal flat/missing Dec volume via FMTQIK when possible
    try:
        from official_snapshots import fetch_fmtqik_rwd

        for month in ("20260101", "20260201", "20260301", "20260401", "20260501", "20260601",
                      "20260701", "20260801", "20260901", "20261001", "20261101", "20261201"):
            for row in fetch_fmtqik_rwd(month) or []:
                d = norm_day(row.get("date"))
                c = float(row.get("close") or 0)
                v = float(row.get("volume") or 0)
                if not d or c <= 0:
                    continue
                cur = out.get(d) or {"o": c, "h": c, "l": c, "c": c, "v": 0.0}
                if cur.get("v", 0) <= 0 and v > 0:
                    cur["v"] = v
                if cur.get("h", 0) <= cur.get("l", 0) and row.get("high"):
                    cur["o"] = float(row.get("open") or c)
                    cur["h"] = float(row.get("high") or c)
                    cur["l"] = float(row.get("low") or c)
                    cur["c"] = c
                out[d] = cur
    except Exception as e:
        print("fmtqik_heal_skip", type(e).__name__, e)
    return out


def load_stock_series(con: sqlite3.Connection, sid: str) -> Dict[str, Dict[str, float]]:
    out: Dict[str, Dict[str, float]] = {}
    for r in con.execute(
        "select date,open,high,low,close,volume from daily_quotes where stock_id=? order by date",
        (sid,),
    ):
        d = norm_day(r["date"])
        out[d] = {
            "o": float(r["open"] or 0),
            "h": float(r["high"] or 0),
            "l": float(r["low"] or 0),
            "c": float(r["close"] or 0),
            "v": float(r["volume"] or 0),
        }
    return out


def twse_day(sid: str, ymd: str) -> Optional[Dict[str, float]]:
    url = (
        "https://www.twse.com.tw/exchangeReport/STOCK_DAY"
        f"?response=json&date={ymd}&stockNo={sid}"
    )
    try:
        with urllib.request.urlopen(url, timeout=12) as resp:
            j = json.loads(resp.read().decode())
    except Exception:
        return None
    data = j.get("data") or []
    if not data:
        return None
    # last row of month may not be ymd; find matching ROC date
    want = f"{int(ymd[:4])-1911}/{ymd[4:6]}/{ymd[6:8]}"
    row = None
    for r in data:
        if r and r[0] == want:
            row = r
            break
    if row is None:
        row = data[-1]
        if not row or not str(row[0]).endswith(f"/{ymd[4:6]}/{ymd[6:8]}"):
            return None

    def fnum(x: str) -> float:
        return float(str(x).replace(",", "") or 0)

    # STOCK_DAY: date, vol_shares, turnover, open, high, low, close, change, transactions
    shares = fnum(row[1])
    return {
        "o": fnum(row[3]),
        "h": fnum(row[4]),
        "l": fnum(row[5]),
        "c": fnum(row[6]),
        "v": shares / 1000.0,  # 張
    }


def med_vol(series: Dict[str, Dict[str, float]], day: str, n: int = 20) -> Optional[float]:
    keys = sorted(k for k in series if k < day and series[k].get("v", 0) > 0)
    if not keys:
        return None
    vals = [series[k]["v"] for k in keys[-n:]]
    if not vals:
        return None
    vals = sorted(vals)
    return vals[len(vals) // 2]


def day_pct(series: Dict[str, Dict[str, float]], day: str) -> Optional[float]:
    keys = sorted(series)
    if day not in series:
        return None
    i = keys.index(day)
    if i == 0:
        return None
    c0 = series[keys[i - 1]]["c"]
    c1 = series[day]["c"]
    if c0 <= 0 or c1 <= 0:
        return None
    return (c1 - c0) / c0 * 100.0


def next_day(keys: List[str], day: str) -> Optional[str]:
    later = [k for k in keys if k > day]
    return later[0] if later else None


def extract_named(j: dict) -> List[str]:
    cues = ((j.get("wave_def_draw") or {}).get("huang_diff") or {}).get("huang_cues_zh") or ""
    ids = re.findall(r"(?<!\d)(\d{4})(?!\d)", cues)
    # drop obvious non-tickers used as levels in cues (3000 etc still may be stocks; keep 4-digit TWSE style)
    out = []
    for s in ids:
        if s.startswith("0") and s not in {"0050", "0056", "00878"}:
            continue
        out.append(s)
    # unique preserve order
    seen = set()
    uniq = []
    for s in out:
        if s not in seen:
            seen.add(s)
            uniq.append(s)
    return uniq


def vol_priority_market_pred(
    base: str,
    vol_ratio: Optional[float],
    day_ret: Optional[float],
) -> Tuple[str, str]:
    """Return (pred, rule_id)."""
    if vol_ratio is None or day_ret is None:
        return base, "no_vol"
    # climax thrust: large vol + strong up → must keep extend branch (anti only-chop)
    if vol_ratio >= 1.4 and day_ret >= 0.8:
        if base == "chop":
            return "up_or_chop", "HP-TEACH-VOL-CAUSE+THRUST-EXTEND"
        if base == "unknown":
            return "up_or_chop", "HP-TEACH-VOL-CAUSE"
        return base if base in ("up", "up_or_chop", "dual") else "up_or_chop", "HP-TEACH-VOL-CAUSE"
    # heavy down volume → next day down or chop, not naked up
    if vol_ratio >= 1.4 and day_ret <= -0.8:
        if base == "up":
            return "up_or_chop", "HP-TEACH-VOL-CAUSE-DOWNTHRUST"
        return base if base != "unknown" else "down", "HP-TEACH-VOL-CAUSE-DOWNTHRUST"
    # dry-up bounce: up day but vol weak → fade / chop weight
    if vol_ratio is not None and vol_ratio <= 0.7 and day_ret >= 0.5:
        if base == "up":
            return "chop", "HP-TEACH-VOL-DRY-UP"
        return base, "HP-TEACH-VOL-DRY-UP-KEEP"
    return base, "vol_no_override"


def vol_priority_stock_pred(
    base_from_market: str,
    vol_ratio: Optional[float],
    day_ret: Optional[float],
) -> Tuple[str, str]:
    """Named stock next-day path under volume-first observe."""
    # climax print: huge vol + near-limit up → next day chop/digest high-prob
    if vol_ratio is not None and day_ret is not None:
        if vol_ratio >= 1.8 and day_ret >= 7.0:
            return "up_or_chop", "STOCK-VOL-CLIMAX-KEEP-EXTEND"
        if vol_ratio >= 1.5 and day_ret >= 0.8:
            return "up_or_chop", "STOCK-VOL-THRUST-KEEP-EXTEND"
        if vol_ratio >= 1.5 and day_ret <= -7.0:
            return "down", "STOCK-VOL-CAPITULATION"
        if vol_ratio <= 0.7 and day_ret >= 5.0:
            return "chop", "STOCK-VOL-DRY-RALLY-FADE"
    # fallback: market vol-priority bucket
    return base_from_market if base_from_market != "unknown" else "chop", "STOCK-FOLLOW-MKT"


def main() -> None:
    con = connect()
    twii = load_twii(con)
    twii_keys = sorted(twii)
    stock_cache: Dict[str, Dict[str, Dict[str, float]]] = {}

    mkt_rows = []
    stock_rows = []

    for p in sorted(DAYS.glob("2026*.json")):
        day = p.stem
        j = json.loads(p.read_text(encoding="utf-8"))
        fc = j.get("forecast_for_next") or {}
        if not fc:
            continue
        hp = path_bucket((fc.get("high_prob") or {}).get("path_zh") or "")
        # volume from day file quant if present else series
        qp = (j.get("quant") or {}).get("vol_price") or {}
        vol = float(qp.get("vol") or 0) or float((twii.get(day) or {}).get("v") or 0)
        vol_ma = float(qp.get("vol_ma20") or 0)
        if vol_ma <= 0:
            mv = med_vol(twii, day, 20)
            vol_ma = float(mv or 0)
        vol_ratio = (vol / vol_ma) if vol_ma > 0 and vol > 0 else None
        day_ret = day_pct(twii, day)
        nxt = norm_day(fc.get("target_day")) or next_day(twii_keys, day)
        if not nxt or nxt not in twii or day not in twii:
            continue
        # next pct vs today close
        c0 = twii[day]["c"]
        c1 = twii[nxt]["c"]
        if c0 <= 0 or c1 <= 0:
            continue
        nxt_pct = (c1 - c0) / c0 * 100.0
        act = actual_bucket(nxt_pct)
        vol_pred, rule = vol_priority_market_pred(hp, vol_ratio, day_ret)
        mkt_rows.append(
            {
                "day": day,
                "next": nxt,
                "base": hp,
                "vol_pred": vol_pred,
                "rule": rule,
                "vol_ratio": None if vol_ratio is None else round(vol_ratio, 3),
                "day_ret": None if day_ret is None else round(day_ret, 3),
                "next_pct": round(nxt_pct, 3),
                "actual": act,
                "base_hit": hit(hp, act),
                "vol_hit": hit(vol_pred, act),
                "deep": j.get("_deep_status"),
            }
        )

        # named stocks from Huang cues that day
        for sid in extract_named(j)[:12]:
            if sid not in stock_cache:
                stock_cache[sid] = load_stock_series(con, sid)
            series = stock_cache[sid]
            if day not in series:
                # try heal 1201-like gaps lightly for known actives once
                healed = twse_day(sid, day) if day >= "20261201" else None
                if healed:
                    series[day] = healed
                else:
                    continue
            sk = sorted(series)
            snxt = next_day(sk, day)
            if not snxt or snxt not in series:
                continue
            sv = series[day]["v"]
            sm = med_vol(series, day, 20)
            sratio = (sv / sm) if sm and sm > 0 and sv > 0 else None
            sret = day_pct(series, day)
            sc0, sc1 = series[day]["c"], series[snxt]["c"]
            if sc0 <= 0 or sc1 <= 0:
                continue
            spct = (sc1 - sc0) / sc0 * 100.0
            sact = actual_bucket(spct)
            # baseline for stock: reuse market high_prob bucket (film-day narrative)
            s_vol_pred, s_rule = vol_priority_stock_pred(vol_pred, sratio, sret)
            stock_rows.append(
                {
                    "day": day,
                    "next": snxt,
                    "stock_id": sid,
                    "base": hp,
                    "vol_pred": s_vol_pred,
                    "rule": s_rule,
                    "vol_ratio": None if sratio is None else round(sratio, 3),
                    "day_ret": None if sret is None else round(sret, 3),
                    "next_pct": round(spct, 3),
                    "actual": sact,
                    "base_hit": hit(hp, sact),
                    "vol_hit": hit(s_vol_pred, sact),
                }
            )

    def summarize(rows: List[dict], label: str) -> dict:
        n = len(rows)
        if n == 0:
            return {"label": label, "n": 0}
        bh = sum(1 for r in rows if r["base_hit"])
        vh = sum(1 for r in rows if r["vol_hit"])
        both = sum(1 for r in rows if r["base_hit"] and r["vol_hit"])
        only_vol = sum(1 for r in rows if r["vol_hit"] and not r["base_hit"])
        only_base = sum(1 for r in rows if r["base_hit"] and not r["vol_hit"])
        rules = Counter(r["rule"] for r in rows)
        return {
            "label": label,
            "n": n,
            "base_hit": bh,
            "vol_hit": vh,
            "base_rate": round(bh / n, 4),
            "vol_rate": round(vh / n, 4),
            "lift_pp": round((vh - bh) / n * 100, 2),
            "only_vol_saves": only_vol,
            "only_base_keeps": only_base,
            "both_hit": both,
            "rule_counts": dict(rules),
        }

    mkt_sum = summarize(mkt_rows, "twii_next_day")
    # focus subset: days where vol_ratio available and extreme
    mkt_extreme = [r for r in mkt_rows if (r.get("vol_ratio") or 0) >= 1.4 or (r.get("vol_ratio") or 99) <= 0.7]
    mkt_ext_sum = summarize(mkt_extreme, "twii_vol_extreme_days")
    stock_sum = summarize(stock_rows, "named_stocks_next_day")
    # climax subset
    stock_clim = [r for r in stock_rows if r.get("rule") == "STOCK-VOL-CLIMAX-DIGEST"]
    stock_clim_sum = summarize(stock_clim, "stock_climax_digest_rule")

    # per-stock top lifts
    by_sid: Dict[str, List[dict]] = defaultdict(list)
    for r in stock_rows:
        by_sid[r["stock_id"]].append(r)
    per_stock = []
    for sid, rows in by_sid.items():
        if len(rows) < 8:
            continue
        s = summarize(rows, sid)
        per_stock.append(s)
    per_stock.sort(key=lambda x: (-x.get("lift_pp", -999), -x.get("n", 0)))

    helps = (mkt_sum.get("lift_pp") or 0) > 0 or (stock_sum.get("lift_pp") or 0) > 0
    overall_zh = (
        f"大盤隔日 n={mkt_sum['n']}：基線命中 {mkt_sum['base_rate']} → 量優先 {mkt_sum['vol_rate']} "
        f"（{mkt_sum['lift_pp']:+}pp）；點名個股 n={stock_sum['n']}：{stock_sum['base_rate']} → "
        f"{stock_sum['vol_rate']}（{stock_sum['lift_pp']:+}pp）。"
        + ("有幫助，可留量優先觀察軌。" if helps else "整體未抬升，暫不取代現況；極端量子集另看。")
    )

    out = {
        "as_of_taipei": NOW,
        "phone_sync": "blocked",
        "buy_signal": False,
        "method_zh": (
            "今年黃日課 forecast_for_next 高機率路徑為基線；"
            "強制併當日官方量／近20日中位量比＋當日漲跌，套教學6量因價果／高潮消化／弱量反彈規則後重對隔日官方收。"
            "個股＝當日 cues 點名代號。不改封印盲寫、非買訊。"
        ),
        "overall_zh": overall_zh,
        "helps": helps,
        "market": mkt_sum,
        "market_vol_extreme": mkt_ext_sum,
        "stocks": stock_sum,
        "stocks_climax_rule": stock_clim_sum,
        "per_stock_n_ge_8_top": per_stock[:15],
        "sample_market_saves": [r for r in mkt_rows if r["vol_hit"] and not r["base_hit"]][:12],
        "sample_stock_saves": [r for r in stock_rows if r["vol_hit"] and not r["base_hit"]][:12],
    }
    OUT_JSON.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    md = [
        "# 黃片／點名個股・當日量優先觀察回測（2026）",
        "",
        f"- as_of：{NOW} Asia/Taipei",
        "- phone_sync：blocked；非買訊；不改封印盲寫",
        "",
        "## 做法",
        out["method_zh"],
        "",
        "## 結論",
        overall_zh,
        "",
        "## 大盤隔日",
        f"- n={mkt_sum['n']} 基線 {mkt_sum['base_rate']} → 量優先 {mkt_sum['vol_rate']}（{mkt_sum['lift_pp']:+}pp）",
        f"- 極端量子集 n={mkt_ext_sum.get('n',0)}：{mkt_ext_sum.get('base_rate')} → {mkt_ext_sum.get('vol_rate')}（{mkt_ext_sum.get('lift_pp')}pp）",
        "",
        "## 點名個股隔日",
        f"- n={stock_sum['n']} 基線 {stock_sum['base_rate']} → 量優先 {stock_sum['vol_rate']}（{stock_sum['lift_pp']:+}pp）",
        f"- 高潮消化規則子集 n={stock_clim_sum.get('n',0)}：{stock_clim_sum.get('base_rate')} → {stock_clim_sum.get('vol_rate')}（{stock_clim_sum.get('lift_pp')}pp）",
        "",
        "## 個股 n≥8 抬升前段",
        "| sid | n | base | vol | lift_pp |",
        "|---|---|---|---|---|",
    ]
    for s in per_stock[:12]:
        md.append(
            f"| {s['label']} | {s['n']} | {s['base_rate']} | {s['vol_rate']} | {s['lift_pp']:+} |"
        )
    md += ["", "非買訊", ""]
    OUT_MD.write_text("\n".join(md), encoding="utf-8")

    # agent status touch
    (ROOT / "huang_agent_status.md").write_text(
        f"""# 現在正在做什麼（畫面標記）

更新：{NOW} Asia/Taipei

**主線：** 黃片＋點名個股「當日量優先觀察」回測 → {overall_zh}
**phone_sync=blocked**

非買訊
""",
        encoding="utf-8",
    )
    print(overall_zh)
    print("market", mkt_sum)
    print("market_extreme", mkt_ext_sum)
    print("stocks", stock_sum)
    print("climax", stock_clim_sum)
    print("top_stocks", per_stock[:8])


if __name__ == "__main__":
    main()
