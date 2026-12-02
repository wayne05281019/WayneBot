#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""波浪練習鑽：他點過的大盤／台積位 → 官方柱對質（＋五件叠／黃 TE）。

硬邊界見 decade_lab/wave_practice_protocol_*.json。
個股不數浪；phone_sync blocked；非買訊。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "docs" / "expert_notes" / "飆客" / "decade_lab"
DB_DEFAULT = ROOT / "data" / "wayne_market.db"
PROTOCOL = LAB / "wave_practice_protocol_20261203.json"
TAIPEI = ZoneInfo("Asia/Taipei")
THRUST_PCT = 0.8
TOL_FRAC = 0.0015  # 0.15% 觸及容差


def _now() -> str:
    return datetime.now(TAIPEI).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _ymd(raw: Any) -> str:
    t = str(raw or "").replace("-", "")[:8]
    return t if len(t) == 8 and t.isdigit() else ""


def _num(x: Any) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def load_protocol(path: Path = PROTOCOL) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def load_index_bars(con: sqlite3.Connection, symbol: str = "TWII") -> List[Dict[str, float]]:
    rows = con.execute(
        """
        SELECT date, open, high, low, close, COALESCE(volume,0)
        FROM index_daily WHERE symbol=? ORDER BY date
        """,
        (symbol,),
    ).fetchall()
    out = []
    for d, o, h, l, c, v in rows:
        day = _ymd(d)
        if not day or _num(c) <= 0:
            continue
        out.append(
            {
                "date": day,
                "open": _num(o),
                "high": _num(h) or _num(c),
                "low": _num(l) or _num(c),
                "close": _num(c),
                "volume": _num(v),
            }
        )
    return out


def load_stock_bars(con: sqlite3.Connection, sid: str) -> List[Dict[str, float]]:
    rows = con.execute(
        """
        SELECT date, open, high, low, close, COALESCE(volume,0)
        FROM daily_quotes WHERE stock_id=? ORDER BY date
        """,
        (sid,),
    ).fetchall()
    out = []
    for d, o, h, l, c, v in rows:
        day = _ymd(d)
        if not day or _num(c) <= 0:
            continue
        out.append(
            {
                "date": day,
                "open": _num(o),
                "high": _num(h),
                "low": _num(l),
                "close": _num(c),
                "volume": _num(v),
            }
        )
    return out


def bars_for_symbol(con: sqlite3.Connection, symbol: str) -> List[Dict[str, float]]:
    if symbol in ("TWII", "TX"):
        # TX 用 futures regular close 近似；缺則退 TWII
        if symbol == "TX":
            rows = con.execute(
                """
                SELECT date, open, high, low, close, COALESCE(volume,0)
                FROM futures_daily
                WHERE symbol='TX' AND session='regular'
                ORDER BY date
                """
            ).fetchall()
            out = []
            for d, o, h, l, c, v in rows:
                day = _ymd(d)
                if day and _num(c) > 0:
                    out.append(
                        {
                            "date": day,
                            "open": _num(o),
                            "high": _num(h),
                            "low": _num(l),
                            "close": _num(c),
                            "volume": _num(v),
                        }
                    )
            if out:
                return out
        return load_index_bars(con, "TWII")
    return load_stock_bars(con, symbol)


def confront_level(
    bars: Sequence[Dict[str, float]],
    *,
    level: float,
    from_day: str = "",
    window: int = 20,
) -> Dict[str, Any]:
    """點名後窗：高低是否觸及 level。"""
    if level <= 0 or not bars:
        return {"verdict": "skip", "reason": "bad_level"}
    start_i = 0
    if from_day:
        for i, b in enumerate(bars):
            if b["date"] >= from_day:
                start_i = i
                break
    else:
        start_i = max(0, len(bars) - window)
    end_i = min(len(bars), start_i + window)
    if start_i >= len(bars):
        return {"verdict": "pending", "reason": "no_bars_after"}
    tol = level * TOL_FRAC
    touched = False
    close_beyond = False
    first_touch = ""
    for b in bars[start_i:end_i]:
        if b["low"] <= level + tol and b["high"] >= level - tol:
            touched = True
            if not first_touch:
                first_touch = b["date"]
        if b["close"] <= level + tol and b["close"] >= level - tol:
            close_beyond = True
        # 守位／失守語意另由 role 解讀；此處只記觸及
    if end_i - start_i < 3 and not touched:
        verdict = "pending"
    elif touched and close_beyond:
        verdict = "hit"
    elif touched:
        verdict = "partial"
    else:
        verdict = "miss"
    last = bars[min(end_i, len(bars)) - 1]
    return {
        "verdict": verdict,
        "first_touch": first_touch or None,
        "window_from": bars[start_i]["date"],
        "window_to": last["date"],
        "last_close": last["close"],
        "level": level,
        "tol": round(tol, 4),
    }


def next_day_thrust(bars: Sequence[Dict[str, float]], day: str) -> Optional[float]:
    for i, b in enumerate(bars):
        if b["date"] == day and i + 1 < len(bars):
            c0, c1 = b["close"], bars[i + 1]["close"]
            if c0 > 0 and c1 > 0:
                return (c1 / c0 - 1.0) * 100.0
    return None


def five_cross_from_flags(
    *,
    wave: bool,
    morph: bool,
    vol: bool,
    keyk: bool,
    fractal: bool,
) -> Dict[str, Any]:
    bits = {
        "wave": wave,
        "morph": morph,
        "vol": vol,
        "keyk": keyk,
        "fractal": fractal,
    }
    n = sum(1 for v in bits.values() if v)
    return {"bits": bits, "n": n, "is_cross": n >= 3 and wave}


def run_drill(con: sqlite3.Connection, protocol: Dict[str, Any]) -> Dict[str, Any]:
    seeds = list(protocol.get("seed_levels_recent") or [])
    rows = []
    counts = {"hit": 0, "partial": 0, "miss": 0, "pending": 0, "skip": 0}
    for seed in seeds:
        sym = str(seed.get("symbol") or "TWII")
        level = _num(seed.get("level"))
        bars = bars_for_symbol(con, sym)
        # 預設從種子來源日附近開始；無則近 40 根
        from_day = ""
        src = str(seed.get("source") or "")
        if "20261130" in src or "202611" in src:
            from_day = "20261120"
        elif "202612" in src:
            from_day = "20261201"
        elif "wave_forward" in src:
            from_day = "20261120"
        conf = confront_level(bars, level=level, from_day=from_day, window=25)
        # 黃 TE：若最近一根在窗內且敘事可能 chop — 用窗末日隔日 thrust 作示意
        thrust = None
        te_flag = False
        if bars:
            # 找 first_touch 或 window_from 的隔日
            anchor = conf.get("first_touch") or conf.get("window_from") or ""
            thrust = next_day_thrust(bars, str(anchor)) if anchor else None
            te_flag = thrust is not None and thrust >= THRUST_PCT
        # 練習五件：波浪位本身＝wave；其餘需口播叠才真交叉 — 種子列先標 wave-only
        cross = five_cross_from_flags(
            wave=True, morph=False, vol=("2330" == sym), keyk=False, fractal=False
        )
        verdict = str(conf.get("verdict") or "skip")
        counts[verdict] = counts.get(verdict, 0) + 1
        rows.append(
            {
                "symbol": sym,
                "level": level,
                "role_zh": seed.get("role_zh"),
                "source": seed.get("source"),
                "confront": conf,
                "huang_next_day_pct": thrust,
                "huang_thrust_extend_cue": te_flag,
                "five_cross": cross,
                "stock_wave_blocked": sym not in ("TWII", "TX", "2330"),
            }
        )

    decided = counts["hit"] + counts["partial"] + counts["miss"]
    hit_like = counts["hit"] + counts["partial"]
    return {
        "as_of_taipei": _now(),
        "phone_sync": "blocked",
        "buy_signal": False,
        "WAVE_NEURONS_MATCH": False,
        "protocol_ref": str(PROTOCOL.name),
        "n_seeds": len(seeds),
        "counts": counts,
        "decided_n": decided,
        "hit_or_partial_rate": (hit_like / decided) if decided else None,
        "gate_n20": decided >= 20,
        "replace": False,
        "note_zh": "種子練習窗；n≥20 且贏現況才談替換；個股不數浪",
        "rows": rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DB_DEFAULT))
    ap.add_argument("--protocol", default=str(PROTOCOL))
    ap.add_argument(
        "--out-json",
        default=str(LAB / f"wave_practice_drill_{datetime.now(TAIPEI).strftime('%Y%m%d')}.json"),
    )
    args = ap.parse_args()
    proto = load_protocol(Path(args.protocol))
    con = sqlite3.connect(args.db)
    try:
        out = run_drill(con, proto)
    finally:
        con.close()
    out["forbid"] = proto.get("forbid")
    out["allow"] = proto.get("allow")
    path = Path(args.out_json)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    latest = LAB / "wave_practice_drill_latest.json"
    latest.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    md = [
        "# 波浪練習鑽（種子）",
        "",
        f"- as_of：{out['as_of_taipei']}",
        f"- decided={out['decided_n']} hit|partial rate={out['hit_or_partial_rate']}",
        f"- gate_n20={out['gate_n20']} replace={out['replace']} WAVE_NEURONS_MATCH=false",
        "- phone_sync=blocked；個股不數浪",
        "",
        "| symbol | level | verdict | next_day% | TE cue |",
        "|---|---:|---|---:|---|",
    ]
    for r in out["rows"]:
        c = r["confront"]
        md.append(
            f"| {r['symbol']} | {r['level']} | {c.get('verdict')} | "
            f"{r.get('huang_next_day_pct')} | {r.get('huang_thrust_extend_cue')} |"
        )
    md += ["", "非買訊", ""]
    md_path = LAB / "wave_practice_drill_latest.md"
    md_path.write_text("\n".join(md), encoding="utf-8")
    (LAB / "wave_practice_protocol_20261203.md").write_text(
        "\n".join(
            [
                "# 波浪練習定義",
                "",
                f"- as_of：{proto.get('as_of_taipei')}",
                f"- 准練：{', '.join(proto['allow']['symbols'])}",
                "- 不准：個股 5／9；發明新價；混勝率；寫回買訊",
                "",
                "## 步驟",
                "",
                *[f"- {s}" for s in proto.get("drill_steps_zh") or []],
                "",
                "非買訊；WAVE_NEURONS_MATCH=false",
                "",
            ]
        ),
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "wrote": str(path),
                "decided_n": out["decided_n"],
                "counts": out["counts"],
                "gate_n20": out["gate_n20"],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
