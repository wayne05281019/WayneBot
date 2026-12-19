# -*- coding: utf-8 -*-
"""Phase 3 配額平衡歷史切片盲測。每刀只餵 df[:T] 與 ex_date<=T 的前復權。"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from elliott_wave_engine import analyze_wave_structure
from headless_core import attach_headless
from phase3_eval import (
    QUOTA_CLASSES,
    SHADOW_CODES,
    balanced_pick,
    baseline_levels,
    classify_quota,
    collect_targets,
    fingerprint,
    future_frame,
    horizon_scores,
    launch_allowed,
    negative_prices,
    primary_key,
    recommend_shadow,
    shadow_false_positive,
    slice_frame,
    unexplained_flip,
    ymd,
)
from wave_core_guard import get_effective_volume, load_market_regime_context
from wave_price_basis import build_pit_adjusted_ohlc

DB = ROOT / "data" / "wayne_market.db"
OUT_JSON = ROOT / "artifacts" / "phase3_blind_report.json"
OUT_MD = ROOT / "artifacts" / "phase3_blind_report.md"
CORE = ("2330", "2317", "2408", "7717", "8046", "TWII")
PER_CLASS = 12
FORWARD = 20


def _load(symbol: str) -> pd.DataFrame:
    con = sqlite3.connect(str(DB))
    try:
        if symbol == "TWII":
            frame = pd.read_sql_query(
                "SELECT date, open, high, low, close, volume FROM index_daily WHERE symbol='TWII' AND close>0 ORDER BY date",
                con,
            )
        elif symbol == "1260":
            frame = pd.read_sql_query(
                "SELECT date, open, high, low, close, volume FROM emerging_quotes WHERE stock_id='1260' ORDER BY date",
                con,
            )
        else:
            frame = pd.read_sql_query(
                "SELECT date, open, high, low, close, volume FROM daily_quotes WHERE stock_id=? ORDER BY date",
                con,
                params=(symbol,),
            )
    finally:
        con.close()
    frame["date"] = frame["date"].map(ymd)
    for col in ("open", "high", "low", "close", "volume"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    return frame.dropna(subset=["close"]).reset_index(drop=True)


def _events(symbol: str) -> List[Dict[str, Any]]:
    if symbol in ("TWII", "1260"):
        return []
    con = sqlite3.connect(str(DB))
    try:
        rows = con.execute(
            "SELECT stock_id, ex_date, kind, close_before, ref_price, factor, source FROM ex_rights WHERE stock_id=?",
            (symbol,),
        ).fetchall()
    finally:
        con.close()
    return [
        {"stock_id": r[0], "ex_date": ymd(r[1]), "kind": r[2], "close_before": r[3], "ref_price": r[4], "factor": r[5], "source": r[6]}
        for r in rows
    ]


def _disposition_days() -> Dict[str, List[tuple]]:
    con = sqlite3.connect(str(DB))
    try:
        rows = con.execute("SELECT stock_id, start_ymd, end_ymd FROM disposition_notices").fetchall()
    finally:
        con.close()
    out: Dict[str, List[tuple]] = {}
    for sid, start, end in rows:
        out.setdefault(str(sid), []).append((ymd(start), ymd(end)))
    return out


def _pit(frame: pd.DataFrame, events: List[Dict[str, Any]], as_of: str) -> pd.DataFrame:
    cut = slice_frame(frame, as_of).tail(400).reset_index(drop=True)
    known = [e for e in events if ymd(e.get("ex_date")) <= ymd(as_of)]
    adj = build_pit_adjusted_ohlc(cut, known, as_of_date=as_of)
    out = cut.copy()
    for col in ("open", "high", "low", "close"):
        out[col] = pd.to_numeric(adj[f"adj_{col}"], errors="coerce")
    return out.dropna(subset=["close"]).reset_index(drop=True)


def _evaluate(symbol: str, frame: pd.DataFrame, events: List[Dict[str, Any]], as_of: str, *, disposition: bool) -> Dict[str, Any]:
    raw = slice_frame(frame, as_of).tail(400).reset_index(drop=True)
    known = [e for e in events if ymd(e.get("ex_date")) <= ymd(as_of)]
    pit = _pit(frame, events, as_of)
    market = "EM" if symbol == "1260" else ("TWII" if symbol == "TWII" else "TWSE")
    vol = get_effective_volume(pit, -1, market_type="EM" if symbol == "1260" else "TWSE")
    lots = float(pit["volume"].iloc[-1]) if symbol == "1260" else None
    res = analyze_wave_structure(raw, symbol, symbol, bars60=None, ex_rights_rows=known)
    attach_headless(
        res, raw, minute_bars=None, market=market,
        disposition=disposition, ex_rights=False, emerging_lots=lots, ex_rights_rows=known,
    )
    match = getattr(res, "state_match", {}) or {}
    levels = getattr(res, "level_contract", {}) or {}
    scan_rows = match.get("elim_rows") or []
    return {
        "symbol": symbol,
        "as_of": ymd(as_of),
        "close": float(pit["close"].iloc[-1]),
        "mode": getattr(res, "mode", None),
        "direction": match.get("direction") or getattr(res, "direction", None),
        "primary": match.get("primary_code"),
        "primary_key": primary_key(res),
        "defense": levels.get("defense_level"),
        "invalidation": levels.get("invalidation_level"),
        "targets": collect_targets(res),
        "vol_reliable": bool(vol.get("vol_reliable")),
        "nonwave": getattr(res, "nonwave_state", None),
        "role": getattr(res, "structure_role", None),
        "launch_confirmed": launch_allowed(res),
        "vol_tag": match.get("vol_tag"),
        "near_miss": match.get("near_miss"),
        "alternatives": match.get("alternatives") or [],
        "shadow_hits": [r for r in scan_rows if r.get("code") in SHADOW_CODES],
        "baseline": baseline_levels(pit),
        "fingerprint": fingerprint(res),
        "negative": negative_prices(collect_targets(res)),
    }


def _candidates(frames, events, disp) -> List[Dict[str, Any]]:
    rows = []
    symbols = list(CORE) + ["1260", "2313", "6213"]
    for symbol in symbols:
        frame = frames[symbol]
        dates = list(frame["date"])
        for i in range(80, len(dates) - 2, 7):
            as_of = dates[i]
            pit = slice_frame(frame, as_of)
            windows = disp.get(symbol) or []
            in_disp = any(a <= as_of <= b for a, b in windows)
            ex_near = any(0 <= _sessions_between(dates, e["ex_date"], as_of) <= 5 for e in events.get(symbol, []))
            thin = symbol == "1260" and float(frame["volume"].iloc[i]) < 20
            exception = in_disp or ex_near or thin
            quota = classify_quota(pit, exception=exception)
            if quota is None:
                continue
            if symbol != "1260" and as_of < "20210101":
                continue
            rows.append({"symbol": symbol, "as_of": as_of, "quota": quota, "disposition": in_disp})
    return rows


def _sessions_between(dates: List[str], start: str, end: str) -> int:
    start, end = ymd(start), ymd(end)
    if start > end:
        return 99
    return sum(1 for d in dates if start <= d <= end) - 1


def _ensure_years(picked: List[Dict[str, Any]], candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    years = {str(r["as_of"])[:4] for r in picked}
    for year in ("2022", "2024"):
        if year in years:
            continue
        extra = next((c for c in candidates if str(c["as_of"]).startswith(year)), None)
        if extra and extra not in picked:
            picked.append(extra)
    have = {r["symbol"] for r in picked}
    for symbol in list(CORE) + ["1260"]:
        if symbol in have:
            continue
        extra = next((c for c in candidates if c["symbol"] == symbol), None)
        if extra and extra not in picked:
            picked.append(extra)
    return picked


def main() -> None:
    disp = _disposition_days()
    symbols = list(CORE) + ["1260", "2313", "6213"]
    frames = {s: _load(s) for s in symbols}
    events = {s: _events(s) for s in symbols}
    candidates = _candidates(frames, events, disp)
    picked = _ensure_years(balanced_pick(candidates, PER_CLASS), candidates)
    regime = load_market_regime_context(str(DB))
    results = []
    leaks = 0
    negatives = 0
    launch_bad = 0
    guard_bad = 0
    flips = 0
    pairs = 0
    flip_pairs = []
    shadow_stats = {code: {"n": 0, "false": 0} for code in SHADOW_CODES}
    defense_rows = []
    launch_rows = []
    baseline_launch = []
    all_decline = []
    for item in picked:
        symbol, as_of = item["symbol"], item["as_of"]
        frame = frames[symbol]
        got = _evaluate(symbol, frame, events[symbol], as_of, disposition=bool(item.get("disposition")))
        # 篡改 T 之後的 K 棒，再切回 T，輸出必須相同。
        mutated = frame.copy()
        later = mutated["date"].map(ymd) > as_of
        if later.any():
            mutated.loc[later, "high"] = mutated.loc[later, "high"] * 1.8
            mutated.loc[later, "close"] = mutated.loc[later, "close"] * 1.8
            mutated.loc[later, "volume"] = mutated.loc[later, "volume"] * 9
        again = _evaluate(symbol, mutated, events[symbol], as_of, disposition=bool(item.get("disposition")))
        if again["fingerprint"] != got["fingerprint"]:
            leaks += 1
        if got["negative"]:
            negatives += 1
        if got["role"] == "CANDIDATE" and got["launch_confirmed"]:
            launch_bad += 1
        if symbol == "1260" and (got["vol_reliable"] or got["nonwave"] != "LIQUIDITY_FROZEN"):
            guard_bad += 1
        dates = list(frame["date"])
        idx = dates.index(as_of)
        keys = []
        closes = []
        for back in (2, 1, 0):
            day = dates[idx - back]
            prev = _evaluate(symbol, frame, events[symbol], day, disposition=bool(item.get("disposition")))
            keys.append(prev["primary_key"])
            closes.append(prev["close"])
        for i in range(1, 3):
            pairs += 1
            if unexplained_flip(keys[i - 1], keys[i], closes[i - 1], closes[i], got.get("defense")):
                flips += 1
                flip_pairs.append({
                    "symbol": symbol,
                    "as_of": as_of,
                    "prev_key": keys[i - 1],
                    "key": keys[i],
                    "prev_close": closes[i - 1],
                    "close": closes[i],
                })
        fut = future_frame(frame, as_of, FORWARD)
        bull = str(got.get("direction") or "") != "bear"
        scores = horizon_scores(got["close"], fut, bull=bull) if len(fut) else {}
        alert = (not got["vol_reliable"]) or got["nonwave"] in (
            "LIQUIDITY_FROZEN", "APPROACHING_UP_BREAKDOWN", "APPROACHING_DOWN_BREAKOUT", "PANIC_CAPITULATION",
        ) or (got.get("defense") and got["close"] < float(got["defense"]))
        decline = {}
        if len(fut):
            for h in (5, 10, 20):
                piece = fut.head(h)
                decline[str(h)] = None if piece.empty else float(piece["low"].min()) / got["close"] - 1.0
        if decline.get("20") is not None:
            all_decline.append(decline["20"])
        if alert and decline:
            defense_rows.append({"symbol": symbol, "as_of": as_of, "decline": decline})
        if got["launch_confirmed"] and scores:
            launch_rows.append({"symbol": symbol, "as_of": as_of, "scores": scores})
        if got["close"] >= float(got["baseline"]["high20"]) and scores:
            baseline_launch.append({"symbol": symbol, "as_of": as_of, "scores": scores})
        if len(fut) >= 10:
            fut_close = float(fut["close"].iloc[9])
            for hit in got["shadow_hits"]:
                code = hit.get("code")
                flag = shadow_false_positive(str(hit.get("direction") or ""), got["close"], fut_close)
                if code in shadow_stats and flag is not None:
                    shadow_stats[code]["n"] += 1
                    shadow_stats[code]["false"] += int(flag)
        got["quota"] = item["quota"]
        got["forward_bars"] = int(len(fut))
        got["scores"] = scores
        got["market_regime_context"] = regime
        results.append(got)

    def _avg(rows, path):
        vals = []
        for row in rows:
            cur = row
            for key in path:
                cur = None if cur is None else cur.get(key)
            if cur is not None:
                vals.append(float(cur))
        return None if not vals else sum(vals) / len(vals)

    shadow_out = {}
    for code, row in shadow_stats.items():
        n = row["n"]
        shadow_out[code] = {
            "n": n,
            "false": row["false"],
            "false_positive_rate": None if n == 0 else row["false"] / n,
        }
    quota_counts = {name: sum(1 for r in results if r["quota"] == name) for name in QUOTA_CLASSES}
    years = sorted({str(r["as_of"])[:4] for r in results})
    report = {
        "slices": len(results),
        "years": years,
        "quota": quota_counts,
        "assertions": {
            "lookahead_leaks": leaks,
            "negative_targets": negatives,
            "candidate_confirmed_launch": launch_bad,
            "emerging_guard_breaks": guard_bad,
        },
        "anti_flap": {
            "pairs": pairs,
            "unexplained_flips": flips,
            "rate": None if pairs == 0 else flips / pairs,
            "unexplained_flip_pairs": flip_pairs,
        },
        "baseline_launch_rows": [
            {"symbol": row["symbol"], "as_of": row["as_of"], "mfe_20": ((row.get("scores") or {}).get("20") or {}).get("mfe")}
            for row in baseline_launch
        ],
        "defense_value": {
            "n": len(defense_rows),
            "alert_decline_20": _avg(defense_rows, ("decline", "20")),
            "all_decline_20": None if not all_decline else sum(all_decline) / len(all_decline),
        },
        "launch": {
            "n": len(launch_rows),
            "mfe_20": _avg(launch_rows, ("scores", "20", "mfe")),
            "mae_20": _avg(launch_rows, ("scores", "20", "mae")),
            "baseline_n": len(baseline_launch),
            "baseline_mfe_20": _avg(baseline_launch, ("scores", "20", "mfe")),
            "baseline_mae_20": _avg(baseline_launch, ("scores", "20", "mae")),
        },
        "shadow": shadow_out,
        "shadow_advice": recommend_shadow(shadow_out),
        "rows": results,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# Phase 3 盲測摘要",
        "",
        f"切片 {report['slices']}，年度 {', '.join(years)}。",
        f"配額 {quota_counts}。",
        f"未來函數洩漏 {leaks}，負價 {negatives}，候選誤確認 {launch_bad}，1260 護欄退化 {guard_bad}。",
        f"無故翻盤 {flips}/{pairs}。",
        f"啟動樣本 {len(launch_rows)}，20 日 MFE {report['launch']['mfe_20']}，MAE {report['launch']['mae_20']}。對照組啟動 {len(baseline_launch)}，MFE {report['launch']['baseline_mfe_20']}，MAE {report['launch']['baseline_mae_20']}。",
        f"警戒後 20 日回檔 {report['defense_value']['alert_decline_20']}，全體切片 {report['defense_value']['all_decline_20']}。",
        f"Shadow 建議保留 {report['shadow_advice']['keep_shadow']}，刪除 {report['shadow_advice']['drop']}。",
        "",
    ]
    OUT_MD.write_text("\n".join(lines), encoding="utf-8")
    print(OUT_JSON)
    print(json.dumps({k: report[k] for k in ("slices", "years", "quota", "assertions", "anti_flap", "launch", "shadow_advice")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
