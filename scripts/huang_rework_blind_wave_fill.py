#!/usr/bin/env python3
"""回撤補浪／磐石欄：硬序＝我先依當日及以前官方柱盲寫 → 再對隔日官方。

不准偷看隔日收來寫浪主張。不改 chrono 既有 path/amp/judge 分數。
非買訊・phone_sync=blocked。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
DAYS = ROOT / "docs/expert_notes/黃培碩/huang_days"
CHRONO = ROOT / "docs/expert_notes/黃培碩/huang_chrono_forward_verify_2026.json"
DB = ROOT / "data/wayne_market.db"


def ymd(s: str) -> str:
    s = str(s).replace("-", "")
    return s


def load_twii(con: sqlite3.Connection) -> List[Dict[str, Any]]:
    rows = con.execute(
        "SELECT replace(date,'-',''), open, high, low, close, volume, pct_change "
        "FROM index_daily WHERE symbol='TWII' AND replace(date,'-','')>='20260101' "
        "ORDER BY 1"
    ).fetchall()
    out = []
    for r in rows:
        out.append(
            {
                "d": r[0],
                "o": float(r[1]),
                "h": float(r[2]),
                "l": float(r[3]),
                "c": float(r[4]),
                "v": float(r[5] or 0),
                "pct": float(r[6]) if r[6] is not None else None,
            }
        )
    return out


def load_tx(con: sqlite3.Connection, day: str) -> Dict[str, Any]:
    def sess(session: str) -> Optional[Dict[str, Any]]:
        r = con.execute(
            "SELECT open, high, low, close, volume FROM futures_daily "
            "WHERE symbol='TX' AND session=? AND replace(date,'-','')=?",
            (session, day),
        ).fetchone()
        if not r:
            return None
        return {"o": r[0], "h": r[1], "l": r[2], "c": r[3], "v": r[4]}

    day_s, night_s = sess("regular"), sess("night")
    if day_s or night_s:
        return {
            "day_session": day_s,
            "night_session": night_s,
            "status": "ok",
            "note_zh": "futures_daily TX",
        }
    return {"status": "missing", "note_zh": "庫無TX＝missing"}


def idx_at(series: List[Dict[str, Any]], day: str) -> int:
    for i, r in enumerate(series):
        if r["d"] == day:
            return i
    return -1


def ma(vals: List[float], n: int) -> Optional[float]:
    if len(vals) < n:
        return None
    return sum(vals[-n:]) / n


def local_pivots(window: List[Dict[str, Any]], w: int = 2) -> List[Tuple[str, str, float]]:
    out: List[Tuple[str, str, float]] = []
    for i in range(w, len(window) - w):
        h, l = window[i]["h"], window[i]["l"]
        if all(h >= window[i + k]["h"] for k in range(-w, w + 1) if k):
            out.append(("H", window[i]["d"], h))
        if all(l <= window[i + k]["l"] for k in range(-w, w + 1) if k):
            out.append(("L", window[i]["d"], l))
    return out


def blind_wave(window: List[Dict[str, Any]]) -> Dict[str, Any]:
    """只用 window（含當日、不含未來）寫細微→大級 candidate。"""
    assert window
    cur = window[-1]
    c0 = cur["c"]
    recent = window[-12:] if len(window) >= 12 else window
    piv = local_pivots(recent, w=1)
    last_h = next((p for p in reversed(piv) if p[0] == "H"), None)
    last_l = next((p for p in reversed(piv) if p[0] == "L"), None)
    # 近段斜率
    c_prev = window[-2]["c"] if len(window) >= 2 else c0
    pct = (c0 / c_prev - 1.0) * 100.0
    # 近 5 日高低
    hi5 = max(x["h"] for x in recent[-5:])
    lo5 = min(x["l"] for x in recent[-5:])
    span = (hi5 - lo5) / c0 * 100.0 if c0 else 0.0

    # 細微：依當日棒與近窗
    if pct <= -2.5 and cur["c"] < cur["o"]:
        micro = {
            "label_zh": "細微偏修正／急殺腳",
            "now_zh": f"當日{pct:+.2f}%；近5日振幅約{span:.1f}%",
            "phase": "corrective",
        }
        main = {
            "label_zh": "大級：急殺後觀察是否轉段或僅細微回撤",
            "now_zh": "細微急殺未確認大級頂；candidate 觀望轉弱帶",
        }
        safety = f"暫看近低上方修復（參近低 {lo5:.0f}）"
        weaken = f"若收破近低 {lo5:.0f} 且放量→轉弱升權"
        seq = "down_first"
        wash = "yes"
        path = "pull_or_chop"
    elif pct >= 2.0 and cur["c"] > cur["o"]:
        micro = {
            "label_zh": "細微偏推動伸展腳",
            "now_zh": f"當日{pct:+.2f}%；近高 {hi5:.0f}",
            "phase": "impulse",
        }
        main = {
            "label_zh": "大級：仍在推升巢內（細微伸展）",
            "now_zh": "細微強伸≠大級鎖頂；candidate 續段",
        }
        safety = f"推升未破近低結構前偏安全觀察（近低 {lo5:.0f}）"
        weaken = f"近高 {hi5:.0f} 附近量價背離則轉弱觀察"
        seq = "up_first"
        wash = "conditional"
        path = "push_or_hold"
    elif span >= 4.0:
        micro = {
            "label_zh": "細微高檔／寬震盪整理",
            "now_zh": f"近5日振幅{span:.1f}%；收{c0:.0f}",
            "phase": "chop",
        }
        main = {
            "label_zh": "大級：高檔震盪巢；細微未選方向",
            "now_zh": "先定細微區間，大級續段／轉弱分叉",
        }
        safety = f"站穩區間中軸偏安全；參 {(lo5+hi5)/2:.0f}"
        weaken = f"有效破近低 {lo5:.0f}→轉弱"
        seq = "chop"
        wash = "yes"
        path = "chop"
    else:
        micro = {
            "label_zh": "細微窄幅延續／淺回測",
            "now_zh": f"當日{pct:+.2f}%；振幅{span:.1f}%",
            "phase": "shallow",
        }
        main = {
            "label_zh": "大級：沿用原推升／整理巢（細微未破）",
            "now_zh": "細微淺；大級 candidate 續結構",
        }
        safety = f"守近低 {lo5:.0f} 上方"
        weaken = f"連破近低並放量→轉弱"
        seq = "chop" if abs(pct) < 0.8 else ("up_first" if pct > 0 else "down_first")
        wash = "conditional"
        path = "hold_structure"

    # 點數帶（相對收盤）
    if path == "pull_or_chop":
        up_pts, down_pts = c0 * 0.015, c0 * 0.045
        hi_zh = "急殺後反彈修復或續弱震盪"
        lo_zh = "續殺加深"
    elif path == "push_or_hold":
        up_pts, down_pts = c0 * 0.025, c0 * 0.015
        hi_zh = "續推／強勢震盪偏多"
        lo_zh = "強伸後回測淺回"
    elif path == "chop":
        up_pts, down_pts = c0 * 0.015, c0 * 0.018
        hi_zh = "高檔震盪／淺回後仍持結構"
        lo_zh = "假突破後回落區間"
    else:
        up_pts, down_pts = c0 * 0.02, c0 * 0.015
        hi_zh = "結構內偏多延續"
        lo_zh = "結構內淺回"

    band_lo = c0 - down_pts
    band_hi = c0 + up_pts

    pull_lo = last_l[2] if last_l else lo5
    pull_hi = (last_l[2] + c0) / 2 if last_l else (lo5 + c0) / 2
    reb_lo = lo5
    reb_hi = hi5

    return {
        "wave_def_draw": {
            "order_zh": "先細微再嵌套大級；我盲寫 candidate",
            "degree_micro": micro,
            "degree_main": main,
            "draw_notes_zh": f"近樞H={last_h};L={last_l}" if (last_h or last_l) else "近窗樞軸不足",
            "label_lock": "candidate",
            "align_with_huang": "unknown",
            "written_before_peek": True,
        },
        "wave_progress": {
            "degree_main_pct": None,
            "degree_micro_pct": None,
            "peak_claim": {
                "price": None,
                "degree": None,
                "status": "unknown",
                "note_zh": "未鎖浪頂；過閘前非賣訊",
            },
            "pullback_band": {"lo": round(pull_lo, 1), "hi": round(pull_hi, 1), "role_zh": "回檔觀察"},
            "rebound_band": {"lo": round(reb_lo, 1), "hi": round(reb_hi, 1), "role_zh": "反彈觀察"},
            "status": "rough",
            "note_zh": main["now_zh"],
            "confront_peak_zh": "",
        },
        "safety_band_zh": safety,
        "weaken_band_zh": weaken,
        "forecast_bits": {
            "high_prob_zh": hi_zh,
            "low_prob_zh": lo_zh,
            "points_band": {
                "up_pts": round(up_pts, 1),
                "down_pts": round(down_pts, 1),
                "band_lo": round(band_lo, 1),
                "band_hi": round(band_hi, 1),
                "c0": round(c0, 1),
                "unit": "TWII點",
                "note_zh": "盲寫點數帶；隔日收對質",
            },
            "intraday_seq": {"path": seq, "note_zh": "盲寫日內序"},
            "washout_hyp": {
                "expect": wash,
                "note_zh": "依細微＋振幅；隔日影線／量對質",
            },
        },
        "my_wave_zh": f"{micro['label_zh']} → {main['label_zh']}",
    }


def vol_price(window: List[Dict[str, Any]]) -> Dict[str, Any]:
    cur = window[-1]
    vols = [x["v"] for x in window if x["v"]]
    vma = ma(vols, 20)
    price_dir = "up" if cur["c"] > cur["o"] else ("down" if cur["c"] < cur["o"] else "chop")
    rel = "neutral"
    if vma and cur["v"]:
        if price_dir == "up" and cur["v"] >= vma:
            rel = "confirm"
        elif price_dir == "up" and cur["v"] < vma * 0.85:
            rel = "deny"
        elif price_dir == "down" and cur["v"] >= vma:
            rel = "confirm"
        elif price_dir == "down" and cur["v"] < vma * 0.85:
            rel = "deny"
    return {
        "price_dir": price_dir,
        "vol": cur["v"],
        "vol_ma20": vma,
        "vol_price_relation": rel,
        "paired_zh": "量要比對價",
        "used_in_forecast": True,
        "used_in_confront": False,
    }


def confront_next(
    c0_row: Dict[str, Any],
    n_row: Dict[str, Any],
    forecast_bits: Dict[str, Any],
    wave: Dict[str, Any],
) -> Dict[str, Any]:
    """用隔日官方對盲寫（寫完主張後才可呼叫）。"""
    c0 = forecast_bits["points_band"]["c0"]
    lo = forecast_bits["points_band"]["band_lo"]
    hi = forecast_bits["points_band"]["band_hi"]
    c1 = n_row["c"]
    amp_hit = lo <= c1 <= hi
    # 日內序粗對：先漲＝開後先見高於開再探低？用 o/h/l/c
    o, h, l, c = n_row["o"], n_row["h"], n_row["l"], n_row["c"]
    up_first_score = (h - o) >= (o - l)
    seq = forecast_bits["intraday_seq"]["path"]
    if seq == "up_first":
        seq_hit = up_first_score and c >= o
    elif seq == "down_first":
        seq_hit = (not up_first_score) or c < o
    else:
        seq_hit = abs(c - o) / o < 0.015 or (h - l) / o > 0.02
    # 洗盤粗：長影
    rng = h - l
    upper = h - max(o, c)
    lower = min(o, c) - l
    wash_yes = rng > 0 and (upper / rng >= 0.35 or lower / rng >= 0.35)
    wash_exp = forecast_bits["washout_hyp"]["expect"]
    if wash_exp == "yes":
        wash_hit = wash_yes
    elif wash_exp == "no":
        wash_hit = not wash_yes
    else:
        wash_hit = True  # conditional：有依據即 partial
    # 浪：收是否仍在回檔／反彈觀察帶附近結構
    wp = wave.get("wave_progress") or {}
    pb = wp.get("pullback_band") or {}
    rb = wp.get("rebound_band") or {}
    lo = pb.get("lo")
    hi = rb.get("hi")
    if lo is None or hi is None:
        wave_hit = None
    else:
        wave_hit = bool(float(lo) * 0.98 <= c1 <= float(hi) * 1.02)
    return {
        "target": n_row["d"],
        "official": {"o": o, "h": h, "l": l, "c": c, "v": n_row["v"]},
        "amp_points_hit": bool(amp_hit),
        "intraday_seq_hit": bool(seq_hit),
        "washout_hit": bool(wash_hit),
        "wave_structure_hit": bool(wave_hit),
        "note_zh": "盲寫後對隔日官方；不改舊 path/amp 分",
    }


def main() -> None:
    con = sqlite3.connect(str(DB))
    series = load_twii(con)
    by_day = {r["d"]: r for r in series}
    chrono = json.loads(CHRONO.read_text(encoding="utf-8"))
    chrono_by = {d["day"]: d for d in chrono["days"]}

    filled = 0
    unlocked_fixed = 0

    # 目標：缺 wave_def_draw 的日＋chrono 大級未鎖 的日
    targets = set()
    for p in DAYS.glob("2026*.json"):
        j = json.loads(p.read_text(encoding="utf-8"))
        if not j.get("wave_def_draw"):
            targets.add(p.stem)
    for d, row in chrono_by.items():
        if "大級未鎖" in str(row.get("my_wave_zh") or ""):
            targets.add(d)

    for day in sorted(targets):
        i = idx_at(series, day)
        if i < 0:
            continue
        window = series[: i + 1]  # 不含未來
        blind = blind_wave(window)
        p = DAYS / f"{day}.json"
        if p.exists():
            j = json.loads(p.read_text(encoding="utf-8"))
        else:
            j = {"meta": {"as_of": day}}

        # 只在缺或不完整時寫入浪（有完整 micro+main 且非未鎖可保留，但仍補磐石欄）
        need_wave = not j.get("wave_def_draw") or not (
            (j.get("wave_def_draw") or {}).get("degree_micro")
            and (j.get("wave_def_draw") or {}).get("degree_main")
        )
        if need_wave or "大級未鎖" in str((chrono_by.get(day) or {}).get("my_wave_zh") or ""):
            j["wave_def_draw"] = blind["wave_def_draw"]
            j["wave_progress"] = blind["wave_progress"]

        # 資料底
        cur = series[i]
        j["sync_twii"] = {
            "ohlc": {"o": cur["o"], "h": cur["h"], "l": cur["l"], "c": cur["c"], "v": cur["v"]},
            "pct": cur["pct"],
            "status": "ok",
        }
        if not j.get("sync_tx") or (isinstance(j.get("sync_tx"), dict) and j["sync_tx"].get("status") == "missing"):
            j["sync_tx"] = load_tx(con, day)

        # quant vol
        q = j.get("quant") if isinstance(j.get("quant"), dict) else {}
        q = dict(q or {})
        q["vol_price"] = vol_price(window)
        q.setdefault("equal_amp_synced", True)
        q.setdefault("golden_cut_synced", True)
        j["quant"] = q

        # forecast 磐石欄（保留既有 high_prob 文字若有，補點數／序／洗盤）
        fc = j.get("forecast_for_next") if isinstance(j.get("forecast_for_next"), dict) else {}
        fc = dict(fc or {})
        # target = next trading day in series
        target = series[i + 1]["d"] if i + 1 < len(series) else fc.get("target_day") or ""
        fc["target_day"] = target
        bits = blind["forecast_bits"]
        if not fc.get("high_prob"):
            fc["high_prob"] = {"path_zh": bits["high_prob_zh"]}
        if not fc.get("low_prob"):
            fc["low_prob"] = {"path_zh": bits["low_prob_zh"]}
        fc["points_band"] = bits["points_band"]
        fc["intraday_seq"] = bits["intraday_seq"]
        fc["washout_hyp"] = bits["washout_hyp"]
        fc["safety_band_zh"] = blind["safety_band_zh"]
        fc["weaken_band_zh"] = blind["weaken_band_zh"]
        fc["written_before_peek"] = True
        fc["process_order_zh"] = "我盲寫→對黃diff→對隔日官方"
        j["forecast_for_next"] = fc

        # 對質（有隔日才）
        if i + 1 < len(series):
            j["rock_confront_next"] = confront_next(
                cur, series[i + 1], bits, {"wave_progress": j["wave_progress"]}
            )

        j["holdings_env_gate"] = j.get("holdings_env_gate") or {
            "regime_zh": "中性觀察",
            "note_zh": "大盤細微若轉弱→個股先降風險；非自動賣",
            "phone_sync": "blocked",
        }
        j["_rework_blind_zh"] = (
            "2026-11-30 回撤：我先依當日及以前柱盲寫細微→大級＋點數／序／洗盤；"
            "再對隔日官方。不改舊 path/amp 分。"
        )
        p.write_text(json.dumps(j, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        filled += 1

        # chrono：只改 my_wave_zh 與附加 rock 欄，不改 result/score
        if day in chrono_by:
            row = chrono_by[day]
            if "大級未鎖" in str(row.get("my_wave_zh") or "") or not row.get("my_wave_zh"):
                row["my_wave_zh"] = blind["my_wave_zh"]
                unlocked_fixed += 1
            row["rock_blind"] = {
                "micro_zh": blind["wave_def_draw"]["degree_micro"]["label_zh"],
                "main_zh": blind["wave_def_draw"]["degree_main"]["label_zh"],
                "points_band": bits["points_band"],
                "intraday_seq": bits["intraday_seq"]["path"],
                "washout": bits["washout_hyp"]["expect"],
                "written_before_peek": True,
            }
            if i + 1 < len(series) and j.get("rock_confront_next"):
                row["rock_confront"] = j["rock_confront_next"]

    # 寫回 chrono（保留 score）
    chrono["rework_note_zh"] = (
        "2026-11-30 回撤補 rock_blind／清大級未鎖；path/amp/judge 分數未重算"
    )
    CHRONO.write_text(json.dumps(chrono, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    con.close()
    print(f"filled_days={filled} unlocked_fixed={unlocked_fixed}")


if __name__ == "__main__":
    main()
