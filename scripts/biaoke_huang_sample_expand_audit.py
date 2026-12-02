#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""前500有效樣本不足：漏斗量化＋補樣槓桿試算（非買訊）。

根因對齊實測：
- 庫深日K 自 20231201 起 ≈526 根（飆大發文起始回補）
- 近一年前巨量門檻稀＋去重≥5 砍事件
- 新上市／轉上市未接興櫃史 → short fail
- 同檔低+高雙區事件稀；沉澱定義過寬（幾乎全樣）

本腳本只量化「各槓桿能多拿多少可對質樣」，不准改黃金買點／話筒。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from scripts.biaoke_bottom_vol_observe_screen import YEAR_LOOKBACK, load_bars, year_grade_floor
from scripts.biaoke_huang_top300_five_vol_study import (
    FWD,
    THRUST_PCT,
    _num,
    _summarize_fwd,
    _ymd,
    build_top300,
    fwd_ret,
    key_k_on_explode,
    morph_double_bottom,
)
from scripts.biaoke_vol_position_return_backtest import position_zone

TAIPEI = ZoneInfo("Asia/Taipei")
ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "docs" / "expert_notes" / "飆客" / "decade_lab"
DB_DEFAULT = ROOT / "data" / "wayne_market.db"


def _now() -> str:
    return datetime.now(TAIPEI).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def stitch_listed_with_emerging(
    con: sqlite3.Connection, sid: str, listed: Sequence[Dict[str, float]]
) -> Tuple[List[Dict[str, float]], Dict[str, Any]]:
    """新上市柱短：興櫃史接上市（官方表；日期不重疊才接）。"""
    rows = con.execute(
        """
        SELECT date, open, high, low, close, volume, turnover_k
        FROM emerging_quotes WHERE stock_id=?
        ORDER BY date
        """,
        (sid,),
    ).fetchall()
    em: List[Dict[str, float]] = []
    for d, o, h, l, c, v, t in rows:
        day = _ymd(d)
        if not day or _num(c) <= 0:
            continue
        em.append(
            {
                "date": day,
                "open": _num(o),
                "high": _num(h),
                "low": _num(l),
                "close": _num(c),
                "volume": _num(v),
                "turnover_k": _num(t),
            }
        )
    if not em:
        return list(listed), {"stitched": False, "em_n": 0, "listed_n": len(listed)}
    listed_days = {b["date"] for b in listed}
    first_listed = min(listed_days) if listed_days else "99999999"
    prefix = [b for b in em if b["date"] < first_listed and b["date"] not in listed_days]
    out = prefix + list(listed)
    return out, {
        "stitched": bool(prefix),
        "em_n": len(em),
        "prefix_n": len(prefix),
        "listed_n": len(listed),
        "joined_n": len(out),
    }


def scan_events(
    bars: Sequence[Dict[str, float]],
    *,
    lookback: int,
    dedup: int,
    floor_mode: str = "year_grade",
    sediment_frac: float = 0.65,
) -> Dict[str, Any]:
    """回傳漏斗計數＋事件列。floor_mode: year_grade | p85 | p80。"""
    funnel = {
        "bars_n": len(bars),
        "reject_short": 0,
        "reject_no_floor": 0,
        "vol_hits": 0,
        "dedup_skip": 0,
        "zone_skip": 0,
        "emitted": 0,
    }
    if len(bars) < 130:
        funnel["reject_short"] = 1
        return {"ok": False, "reason": "short", "funnel": funnel, "events": []}

    window = bars[-lookback:] if len(bars) >= lookback else bars
    vols = [b["volume"] for b in window]
    if floor_mode == "year_grade":
        floor, ymax = year_grade_floor(vols)
    else:
        clean = [v for v in vols if v > 0]
        if len(clean) < 80:
            funnel["reject_no_floor"] = 1
            return {"ok": False, "reason": "no_vol_floor", "funnel": funnel, "events": []}
        vs = sorted(clean)
        p = 0.85 if floor_mode == "p85" else 0.80
        floor = vs[min(len(vs) - 1, int(len(vs) * p))]
        ymax = vs[-1]
    if floor <= 0:
        funnel["reject_no_floor"] = 1
        return {"ok": False, "reason": "no_vol_floor", "funnel": funnel, "events": []}

    events: List[Dict[str, Any]] = []
    start = max(60, len(bars) - lookback)
    end = len(bars) - 10
    last_emit = -10**9
    for i in range(start, end):
        if bars[i]["volume"] < floor:
            continue
        funnel["vol_hits"] += 1
        if i - last_emit < dedup:
            funnel["dedup_skip"] += 1
            continue
        win60 = bars[max(0, i - 59) : i + 1]
        win120 = bars[max(0, i - 119) : i + 1]
        low60 = min(b["low"] for b in win60 if b["low"] > 0)
        high120 = max(b["high"] for b in win120 if b["high"] > 0)
        c = bars[i]["close"]
        if low60 <= 0 or high120 <= 0 or c <= 0:
            funnel["zone_skip"] += 1
            continue
        dist_lo = (c - low60) / low60 * 100.0
        dist_hi = (high120 - c) / high120 * 100.0
        zone = position_zone(dist_lo, dist_hi)
        sediment_ok = False
        for j in range(i + 5, min(i + 11, len(bars))):
            if bars[j]["volume"] < bars[i]["volume"] * sediment_frac:
                sediment_ok = True
                break
        # 嚴沉澱：爆後5–10日量 < 近20日中位
        prior = [b["volume"] for b in bars[max(0, i - 20) : i] if b["volume"] > 0]
        med20 = statistics.median(prior) if len(prior) >= 10 else None
        sediment_strict = False
        if med20 and med20 > 0:
            for j in range(i + 5, min(i + 11, len(bars))):
                if bars[j]["volume"] < med20 * 0.85:
                    sediment_strict = True
                    break
        r1 = fwd_ret(bars, i, 1)
        thrust = r1 is not None and r1 >= THRUST_PCT
        events.append(
            {
                "date": bars[i]["date"],
                "zone": zone,
                "keyk": key_k_on_explode(bars, i, floor),
                "sediment_5_10": sediment_ok,
                "sediment_strict": sediment_strict,
                "fwd": {f"h{h}": fwd_ret(bars, i, h) for h in FWD},
                "thrust_next": thrust,
                "morph": morph_double_bottom(bars[: i + 1], win=40),
            }
        )
        funnel["emitted"] += 1
        last_emit = i
    return {
        "ok": True,
        "floor": floor,
        "ymax": ymax,
        "funnel": funnel,
        "events": events,
    }


def _hit(rows: List[Dict[str, Any]]) -> Optional[float]:
    xs = [float((r.get("fwd") or {}).get("h5")) for r in rows if (r.get("fwd") or {}).get("h5") is not None]
    if not xs:
        return None
    return round(sum(1 for v in xs if v > 0) / len(xs), 4)


def summarize_lever(name: str, stock_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_zone: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    ok = fail = 0
    stitch_n = 0
    zero_ev = 0
    lo_hi_1 = lo_beats_1 = 0
    for row in stock_rows:
        if not row.get("ok"):
            fail += 1
            continue
        ok += 1
        if row.get("stitch", {}).get("stitched"):
            stitch_n += 1
        evs = row.get("events") or []
        if not evs:
            zero_ev += 1
        for e in evs:
            by_zone[e["zone"]].append(e)
        lows = [e for e in evs if e["zone"] == "low"]
        highs = [e for e in evs if e["zone"] == "high"]
        if lows and highs:
            lm = statistics.median(
                [float(e["fwd"]["h5"]) for e in lows if e.get("fwd", {}).get("h5") is not None]
            ) if any(e.get("fwd", {}).get("h5") is not None for e in lows) else None
            hm = statistics.median(
                [float(e["fwd"]["h5"]) for e in highs if e.get("fwd", {}).get("h5") is not None]
            ) if any(e.get("fwd", {}).get("h5") is not None for e in highs) else None
            if lm is not None and hm is not None:
                lo_hi_1 += 1
                if lm > hm:
                    lo_beats_1 += 1
    low_mid = by_zone.get("low", []) + by_zone.get("mid", [])
    sed = [e for z in by_zone.values() for e in z if e.get("sediment_5_10")]
    sed_s = [e for z in by_zone.values() for e in z if e.get("sediment_strict")]
    nosed = [e for z in by_zone.values() for e in z if not e.get("sediment_5_10")]
    return {
        "lever": name,
        "stocks_ok": ok,
        "stocks_fail": fail,
        "stitched_stocks": stitch_n,
        "zero_event_stocks": zero_ev,
        "n_events": sum(len(v) for v in by_zone.values()),
        "n_low": len(by_zone.get("low", [])),
        "n_mid": len(by_zone.get("mid", [])),
        "n_high": len(by_zone.get("high", [])),
        "fwd_h5": {
            "low": _summarize_fwd(by_zone.get("low", [])),
            "mid": _summarize_fwd(by_zone.get("mid", [])),
            "high": _summarize_fwd(by_zone.get("high", [])),
            "sediment_loose": _summarize_fwd(sed),
            "sediment_strict": _summarize_fwd(sed_s),
            "no_sediment_loose": _summarize_fwd(nosed),
        },
        "hit_h5": {
            "low": _hit(by_zone.get("low", [])),
            "mid": _hit(by_zone.get("mid", [])),
            "high": _hit(by_zone.get("high", [])),
        },
        "te_rate_low_mid": (
            round(sum(1 for e in low_mid if e.get("thrust_next")) / len(low_mid), 4) if low_mid else None
        ),
        "stock_lo_vs_hi_ge1": {
            "comparable_n": lo_hi_1,
            "low_beats_rate": round(lo_beats_1 / lo_hi_1, 4) if lo_hi_1 else None,
        },
        "funnel_sum": {
            "vol_hits": sum(int((r.get("funnel") or {}).get("vol_hits") or 0) for r in stock_rows),
            "dedup_skip": sum(int((r.get("funnel") or {}).get("dedup_skip") or 0) for r in stock_rows),
            "emitted": sum(int((r.get("funnel") or {}).get("emitted") or 0) for r in stock_rows),
        },
    }


def run_audit(con: sqlite3.Connection, *, top_n: int = 500, include_em: int = 30) -> Dict[str, Any]:
    uni = build_top300(con, n=top_n)
    ids = [(r["stock_id"], r["name"], r["market"], "mcap_top") for r in uni["rows"]]
    for r in uni["emerging_observe_pool"][:include_em]:
        ids.append((r["stock_id"], r["name"], "EM", "em_proxy"))

    levers = [
        ("baseline_y250_dedup5", {"lookback": YEAR_LOOKBACK, "dedup": 5, "floor_mode": "year_grade", "stitch": False}),
        ("stitch_em_y250_dedup5", {"lookback": YEAR_LOOKBACK, "dedup": 5, "floor_mode": "year_grade", "stitch": True}),
        ("full_depth_dedup5", {"lookback": 520, "dedup": 5, "floor_mode": "year_grade", "stitch": True}),
        ("full_depth_dedup3", {"lookback": 520, "dedup": 3, "floor_mode": "year_grade", "stitch": True}),
        ("full_depth_dedup1", {"lookback": 520, "dedup": 1, "floor_mode": "year_grade", "stitch": True}),
        ("full_depth_p85_dedup5", {"lookback": 520, "dedup": 5, "floor_mode": "p85", "stitch": True}),
    ]

    need_backfill: List[Dict[str, Any]] = []
    lever_out: Dict[str, Any] = {}

    for lever_name, cfg in levers:
        rows_out: List[Dict[str, Any]] = []
        for sid, name, market, tag in ids:
            bars = load_bars(con, sid, lookback=600)
            stitch_meta: Dict[str, Any] = {"stitched": False}
            if market == "EM" and len(bars) < 130:
                erows = con.execute(
                    """
                    SELECT date, open, high, low, close, volume, turnover_k
                    FROM emerging_quotes WHERE stock_id=?
                    ORDER BY date DESC LIMIT 600
                    """,
                    (sid,),
                ).fetchall()
                bars = [
                    {
                        "date": _ymd(d),
                        "open": _num(o),
                        "high": _num(h),
                        "low": _num(l),
                        "close": _num(c),
                        "volume": _num(v),
                        "turnover_k": _num(t),
                    }
                    for d, o, h, l, c, v, t in reversed(erows)
                ]
            if cfg["stitch"] and tag == "mcap_top" and len(bars) < 200:
                bars, stitch_meta = stitch_listed_with_emerging(con, sid, bars)
            # load_bars may already be long enough; still try stitch if short
            if cfg["stitch"] and tag == "mcap_top" and not stitch_meta.get("stitched") and len(bars) < 200:
                bars, stitch_meta = stitch_listed_with_emerging(con, sid, bars)

            sc = scan_events(
                bars,
                lookback=int(cfg["lookback"]),
                dedup=int(cfg["dedup"]),
                floor_mode=str(cfg["floor_mode"]),
            )
            if lever_name == "baseline_y250_dedup5" and not sc.get("ok"):
                need_backfill.append(
                    {
                        "stock_id": sid,
                        "name": name,
                        "market": market,
                        "tag": tag,
                        "reason": sc.get("reason"),
                        "bars_n": len(bars),
                        "remedy_zh": (
                            "接興櫃史再掃"
                            if tag == "mcap_top" and sc.get("reason") == "short"
                            else (
                                "興櫃官方柱補齊≥130"
                                if market == "EM"
                                else "官方日K回補（現庫自20231201）"
                            )
                        ),
                    }
                )
            rows_out.append(
                {
                    "ok": sc.get("ok"),
                    "reason": sc.get("reason"),
                    "funnel": sc.get("funnel"),
                    "events": sc.get("events") or [],
                    "stitch": stitch_meta,
                    "stock_id": sid,
                }
            )
        lever_out[lever_name] = summarize_lever(lever_name, rows_out)

    base_n = lever_out["baseline_y250_dedup5"]["n_events"]
    lifts = {
        k: {
            "n_events": v["n_events"],
            "delta_events": v["n_events"] - base_n,
            "stocks_ok": v["stocks_ok"],
            "n_low": v["n_low"],
            "lo_hi_cmp_ge1": (v.get("stock_lo_vs_hi_ge1") or {}).get("comparable_n"),
            "te_rate_low_mid": v.get("te_rate_low_mid"),
        }
        for k, v in lever_out.items()
    }

    plan = {
        "as_of_taipei": _now(),
        "phone_sync": "blocked",
        "buy_signal": False,
        "not_buy_signal": True,
        "db_depth_zh": "daily_quotes 自 20231201（BIAOKE_QUOTE_BACKFILL_START）；中位約522根，無法憑空變出更早柱",
        "sample_loss_zh": [
            "近一年前巨量門檻本來就稀 → 有效事件少是設計不是漏跑",
            "去重≥5：vol_hits 遠大於 emitted",
            "同檔要同時有低位+高位事件才可比 → 嚴閘幾乎沒樣",
            "沉澱 0.65× 過寬 → 幾乎全樣 sediment，分流失效",
            "新上市／興櫃短柱 → short fail；有興櫃史未接上市是可補的洞",
        ],
        "raise_n_levers_zh": [
            "A. 上市短柱接興櫃官方史（不造假）",
            "B. 掃窗用滿庫深≈520 根（floor 仍用近窗 year_grade／分位）",
            "C. 去重敏感性：5／3／1 分軌並記，主結論仍報 dedup5",
            "D. 沉澱改嚴（對近20日中位）才有對照組",
            "E. 母體可擴到流動性門檻全市場，但市值前500主敘事與流動池分軌",
            "F. 要 n≫現況：官方回補 20231201 以前日K（TWSE/TPEx）；現腳本預設起點鎖發文日",
            "G. 波浪練習：從 biaoke_posts／他點名位再抽 TWII／TX／2330 位，往 n≥20 收",
        ],
        "missing_data_remedy_zh": [
            "短柱上市：stitch emerging_quotes→daily_quotes（本 audit 已量化）",
            "興櫃 short：排程補 emerging_quotes 至≥130 開市日",
            "更長歷史：另開官方回補 start<20231201（須明確標來源日；與飆大語料窗分開）",
            "指數／台積波浪位：挖公開文點價＋index_daily／2330 官方柱對質",
            "不准：均價推成本、未收當收、假柱、改買訊",
        ],
        "gate_zh": "分軌對質；n≥20 且贏該軌現況才談替換；WAVE／phone_sync 仍 blocked",
        "need_backfill_baseline": need_backfill,
        "lifts_vs_baseline": lifts,
        "levers": lever_out,
    }
    return plan


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DB_DEFAULT))
    ap.add_argument("--top-n", type=int, default=500)
    ap.add_argument("--include-em", type=int, default=30)
    ap.add_argument(
        "--out-json",
        default=str(LAB / f"biaoke_huang_sample_expand_audit_{datetime.now(TAIPEI).strftime('%Y%m%d')}.json"),
    )
    ap.add_argument(
        "--out-md",
        default=str(LAB / f"biaoke_huang_sample_expand_audit_{datetime.now(TAIPEI).strftime('%Y%m%d')}.md"),
    )
    args = ap.parse_args()
    db = Path(args.db)
    if not db.is_file():
        print(f"missing db {db}")
        return 2
    con = sqlite3.connect(str(db))
    try:
        payload = run_audit(con, top_n=args.top_n, include_em=args.include_em)
    finally:
        con.close()

    out_json = Path(args.out_json)
    out_md = Path(args.out_md)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (LAB / "biaoke_huang_sample_expand_audit_latest.json").write_text(
        out_json.read_text(encoding="utf-8"), encoding="utf-8"
    )

    lifts = payload["lifts_vs_baseline"]
    lines = [
        "# 有效樣本不足：漏斗＋補樣槓桿（前500）",
        "",
        f"- as_of：{payload['as_of_taipei']}",
        f"- 庫深：{payload['db_depth_zh']}",
        "- phone_sync：blocked；非買訊",
        "",
        "## 為什麼有效 n 不夠",
        "",
    ]
    for s in payload["sample_loss_zh"]:
        lines.append(f"- {s}")
    lines += ["", "## 怎麼提高有效樣本", ""]
    for s in payload["raise_n_levers_zh"]:
        lines.append(f"- {s}")
    lines += ["", "## 尚未取得的數據怎麼補", ""]
    for s in payload["missing_data_remedy_zh"]:
        lines.append(f"- {s}")
    lines += [
        "",
        "## 槓桿試算（vs baseline）",
        "",
        "| lever | events | Δ | ok檔 | low事件 | 同檔低vs高可比 | TE率 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for k, row in lifts.items():
        lines.append(
            f"| {k} | {row['n_events']} | {row['delta_events']:+d} | {row['stocks_ok']} | {row['n_low']} | {row['lo_hi_cmp_ge1']} | {row['te_rate_low_mid']} |"
        )
    lines += [
        "",
        f"- baseline short／缺柱需補：{len(payload['need_backfill_baseline'])} 檔",
        f"- 閘：{payload['gate_zh']}",
        "",
        "非買訊",
        "",
    ]
    out_md.write_text("\n".join(lines), encoding="utf-8")
    (LAB / "biaoke_huang_sample_expand_audit_latest.md").write_text("\n".join(lines), encoding="utf-8")
    print(
        json.dumps(
            {
                "wrote": str(out_json),
                "lifts": lifts,
                "need_backfill_n": len(payload["need_backfill_baseline"]),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
