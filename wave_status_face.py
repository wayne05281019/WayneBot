# -*- coding: utf-8 -*-
"""波浪位階話筒面：每次查詢以最新官方柱（盤中疊最新柱）滾動重算。

只講三件事：目前浪級與位階、回測防守與上方壓力關卡、結構翻轉條件。
價位只取他點過的位、試標位、官方柱算得出的近窗高低與月線；不補新價。
離現價太遠的舊位自動不列；他的題旨落後開市日時降成「僅供對照」。非買訊。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence

# 離現價超過這個比例的舊位＝已走遠，不再佔關卡欄
LEVEL_BAND = 0.12
# 兩個位相差在這個比例內視為同一關，留來源較可信者
_DEDUPE_PCT = 0.003
FOOTER = "滾動推論・非買訊"

_SRC_RANK = {"他點": 0, "官方": 1, "試標": 2}


def _ymd(v: Any) -> str:
    s = re.sub(r"\D", "", str(v or ""))
    return s[:8] if len(s) >= 8 else ""


def _md(ymd: str) -> str:
    y = _ymd(ymd)
    return f"{int(y[4:6])}/{int(y[6:8])}" if y else ""


def _px(v: float) -> str:
    return f"{float(v):,.0f}"


def _f(v: Any) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x > 0 else None


def _candidate_levels(pack: Dict[str, Any], bars: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for row in ((pack or {}).get("pred_levels") or {}).get("tw") or []:
        lv = _f((row or {}).get("level"))
        if lv is None:
            continue
        src = "試標" if row.get("sync_levels") or str(row.get("tag") or "") == "試標" else "他點"
        out.append({"level": lv, "src": src, "md": str(row.get("ref_md") or "")})
    for k, v in ((pack or {}).get("key_levels") or {}).items():
        if str(k).startswith("claim_"):
            lv = _f(v)
            if lv is not None:
                out.append({"level": lv, "src": "他點", "md": ""})
    tail = list(bars or [])[-20:]
    if len(tail) >= 5:
        hi_bar = max(tail, key=lambda b: _f(b.get("high")) or 0.0)
        lo_bar = min(tail, key=lambda b: _f(b.get("low")) or float("inf"))
        hi, lo = _f(hi_bar.get("high")), _f(lo_bar.get("low"))
        if hi:
            out.append({"level": hi, "src": "官方", "md": _md(hi_bar.get("date")), "kind": "近20日高"})
        if lo:
            out.append({"level": lo, "src": "官方", "md": _md(lo_bar.get("date")), "kind": "近20日低"})
    closes = [c for c in (_f(b.get("close")) for b in list(bars or [])[-20:]) if c]
    if len(closes) >= 20:
        out.append({"level": sum(closes) / len(closes), "src": "官方", "md": "", "kind": "月線"})
    return out


def _dedupe(levels: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    keep: List[Dict[str, Any]] = []
    for row in sorted(levels, key=lambda r: (_SRC_RANK.get(r["src"], 9), r["level"])):
        if any(abs(row["level"] - k["level"]) <= k["level"] * _DEDUPE_PCT for k in keep):
            continue
        keep.append(row)
    return keep


def _level_tag(row: Dict[str, Any]) -> str:
    if row.get("kind"):
        return f"{row['kind']}{(' ' + row['md']) if row.get('md') else ''}"
    if row["src"] == "他點":
        return f"他{row['md']}點" if row.get("md") else "他點"
    return "試標"


def split_levels(
    levels: List[Dict[str, Any]], close: float, *, band: float = LEVEL_BAND, per_side: int = 2
) -> Dict[str, List[Dict[str, Any]]]:
    """依現價重分上下：上方＝壓力、下方＝支撐；超出 band 的舊位不列。"""
    near = [r for r in _dedupe(levels) if abs(r["level"] - close) <= close * band]
    above = sorted((r for r in near if r["level"] > close * 1.0005), key=lambda r: r["level"])
    below = sorted((r for r in near if r["level"] < close * 0.9995), key=lambda r: -r["level"])
    return {"resist": above[:per_side], "support": below[:per_side]}


def _trend_phrase(bars: Sequence[Dict[str, Any]], close: float) -> str:
    closes = [c for c in (_f(b.get("close")) for b in bars) if c]
    if len(closes) < 25:
        return ""
    ma20 = sum(closes[-20:]) / 20.0
    ma20_prev = sum(closes[-25:-5]) / 20.0
    if close < ma20 and ma20 < ma20_prev:
        return "月線下・月線下彎，偏空整理"
    if close > ma20 and ma20 > ma20_prev:
        return "月線上・月線上揚，偏多"
    if close < ma20:
        return "月線下，弱勢震盪"
    return "月線上，強勢震盪"


def _thesis_line(db_path: str, pack: Dict[str, Any], as_of: str) -> str:
    thesis = str((pack or {}).get("thesis") or "").strip()
    if not thesis:
        return ""
    thesis = re.sub(r"（預估）|\(預估\)", "", thesis).replace("｜", "・").strip("・ ")
    if len(thesis) > 30:
        thesis = thesis[:30] + "…"
    t_as = _ymd((pack or {}).get("thesis_as_of"))
    lag = 0
    if t_as and as_of and t_as < as_of:
        try:
            from phone_narrative_freshness import _open_days_between

            lag = _open_days_between(db_path, t_as, as_of)
        except Exception:
            lag = 0
    who = f"他 {_md(t_as)} 說" if t_as else "他說"
    if lag >= 1:
        return f"{who}：{thesis}\n落後 {lag} 開市日，僅供對照"
    return f"{who}：{thesis}"


def rolling_wave_status(
    db_path: str,
    pack: Dict[str, Any],
    *,
    bars: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    if bars is None:
        from biaoke_level_learn import _twii_bars_for_teach

        bars = _twii_bars_for_teach(db_path, 80, pack)
    bars = [b for b in (bars or []) if _f((b or {}).get("close"))]
    if len(bars) < 2:
        return {"ok": False}
    last, prev = bars[-1], bars[-2]
    close = float(last["close"])
    prev_c = _f(prev.get("close")) or close
    as_of = _ymd(last.get("date"))
    live = int(last.get("live_session") or 0) == 1
    sides = split_levels(_candidate_levels(pack, bars), close)
    s1 = sides["support"][0] if sides["support"] else None
    s2 = sides["support"][1] if len(sides["support"]) > 1 else None
    r1 = sides["resist"][0] if sides["resist"] else None
    return {
        "ok": True,
        "as_of": as_of,
        "live": live,
        "close": close,
        "chg_pct": (close / prev_c - 1.0) * 100.0 if prev_c else 0.0,
        "trend": _trend_phrase(bars, close),
        "resist": sides["resist"],
        "support": sides["support"],
        "s1": s1,
        "s2": s2,
        "r1": r1,
        "thesis_line": _thesis_line(db_path, pack, as_of),
        "turn_note": str((pack or {}).get("turn_note") or "").strip(),
    }


def _ladder_lines(st: Dict[str, Any]) -> List[str]:
    rows: List[str] = []
    for i, r in reversed(list(enumerate(st["resist"]))):
        rows.append(f"壓力{i + 1}　<code>{_px(r['level']):>7}</code>　{_level_tag(r)}")
    rows.append(f"現價　　<code>{_px(st['close']):>7}</code>")
    for i, r in enumerate(st["support"]):
        rows.append(f"支撐{i + 1}　<code>{_px(r['level']):>7}</code>　{_level_tag(r)}")
    return rows


def _flip_lines(st: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    r1, s1, s2 = st.get("r1"), st.get("s1"), st.get("s2")
    if r1:
        out.append(f"· 收盤站上 {_px(r1['level'])} → 才算轉強")
    if s1:
        tail = f" → 下看 {_px(s2['level'])}" if s2 else " → 再找下一層"
        out.append(f"· 收盤跌破 {_px(s1['level'])}{tail}")
    rail = re.search(r"降軌[^\d]*([\d,]{5,})", st.get("turn_note") or "")
    if rail:
        out.append(f"· 降軌約 {rail.group(1)}：過軌才像扭轉")
    return out


def format_wave_status_html(
    db_path: str,
    pack: Dict[str, Any],
    *,
    bars: Optional[Sequence[Dict[str, Any]]] = None,
) -> str:
    st = rolling_wave_status(db_path, pack, bars=bars)
    if not st.get("ok"):
        return ""
    stamp = "盤中" if st["live"] else "收盤"
    head = (
        f"<b>波浪位階</b>｜{_md(st['as_of'])} 加權{stamp} "
        f"{_px(st['close'])}（{st['chg_pct']:+.2f}%）"
    )
    now_bits: List[str] = []
    if st["trend"]:
        now_bits.append(st["trend"])
    s1, r1 = st.get("s1"), st.get("r1")
    if s1 and r1:
        now_bits.append(f"夾在 {_px(s1['level'])}～{_px(r1['level'])} 之間")
        dn = (st["close"] / s1["level"] - 1.0) * 100.0
        up = (r1["level"] / st["close"] - 1.0) * 100.0
        now_bits.append(f"距下關 {dn:.1f}%｜距上關 {up:.1f}%")
    elif s1:
        now_bits.append(f"上方近窗無關卡，下關 {_px(s1['level'])}")
    elif r1:
        now_bits.append(f"下方近窗無關卡，上關 {_px(r1['level'])}")
    if st["thesis_line"]:
        now_bits.append(st["thesis_line"])
    blocks = [head, "", "<b>【目前浪級與位階】</b>", *now_bits]
    ladder = _ladder_lines(st)
    if len(ladder) > 1:
        blocks += ["", "<b>【回測防守與上方壓力關卡】</b>", *ladder]
    flips = _flip_lines(st)
    if flips:
        blocks += ["", "<b>【結構翻轉條件】</b>", *flips]
    blocks += ["", f"<i>{FOOTER}</i>"]
    return "\n".join(blocks)


def format_market_stance_html(
    db_path: str, *, bars: Optional[Sequence[Dict[str, Any]]] = None
) -> str:
    """台股大盤頁的「大盤位階」兩行：只用官方柱（月線／近20日高低），不混他的題旨。"""
    st = rolling_wave_status(db_path, {}, bars=bars)
    if not st.get("ok") or not (st["trend"] or st.get("s1") or st.get("r1")):
        return ""
    lines = [f"<b>大盤位階</b>　{st['trend'] or '震盪'}"]
    bits = []
    if st.get("r1"):
        bits.append(f"上關 <code>{_px(st['r1']['level'])}</code> {_level_tag(st['r1'])}")
    if st.get("s1"):
        bits.append(f"下關 <code>{_px(st['s1']['level'])}</code> {_level_tag(st['s1'])}")
    lines += bits
    return "\n".join(lines)


_NOTE_DONE_RE = re.compile(r"已破|已穿|已走完|已到")
_NOTE_JUNK_RE = re.compile(r"・?試標／推論|｜≠[^｜]*")


def roll_right_notes(
    notes: Sequence[Dict[str, Any]], now_px: Optional[float], *, band: float = LEVEL_BAND
) -> List[Dict[str, Any]]:
    """圖右欄位標：已破／已走完的舊標不畫；離現價太遠的不畫；去掉長尾註記。"""
    out: List[Dict[str, Any]] = []
    for n in notes or []:
        text = str((n or {}).get("text") or "")
        if _NOTE_DONE_RE.search(text):
            continue
        y = _f((n or {}).get("y"))
        if now_px and y and abs(y - now_px) > now_px * band:
            continue
        row = dict(n)
        row["text"] = _NOTE_JUNK_RE.sub("", text).strip("・｜ ")
        out.append(row)
    return out


_HEADER_DROP_RE = re.compile(
    r"^(≠自動|奇數日微白底|上下軸不同|薄黃帶＋≤2注意位|量改看近窗|不補低點|"
    r"B低點不補|非買訊|試標・推論／非他原文・非買訊・對質未過閘|(當令|現在|此刻|今)[＝：].*)$"
)


_NUM_RE = re.compile(r"(\d{1,3}(?:,\d{3})+|\d{4,6})(?:\.\d+)?")


def hide_done_level_artists(ax) -> int:
    """整張圖最後一關：已破／已穿／已走完的位標連同同價水平線一起藏起來。"""
    hidden = 0
    for t in list(getattr(ax, "texts", []) or []):
        raw = t.get_text()
        if not _NOTE_DONE_RE.search(raw):
            continue
        t.set_visible(False)
        hidden += 1
        m = _NUM_RE.search(raw)
        if not m:
            continue
        lv = float(m.group(1).replace(",", ""))
        for ln in list(getattr(ax, "lines", []) or []):
            try:
                ys = [float(y) for y in ln.get_ydata()]
            except (TypeError, ValueError):
                continue
            if len(ys) >= 2 and all(abs(y - lv) <= lv * 0.0008 for y in ys):
                ln.set_visible(False)
    return hidden


def clean_header_text(s: str, *, with_footer: bool = True) -> str:
    """圖頭／圖尾說明列：去重複段、去教具內部用語，結尾只留一次「滾動推論・非買訊」。"""
    raw = str(s or "")
    if "｜" not in raw:
        return raw
    segs: List[str] = []
    seen = set()
    for seg in raw.split("｜"):
        if seg.strip() in (FOOTER, "非買訊・滾動推論"):
            continue
        t = re.sub(
            r"[；;、]\s*(非買訊|≠自動|B低點不補|不補低點)(?=[；;、]|$)", "", seg.strip()
        ).strip("；; ")
        t = re.sub(r"[：:]\s*(此刻|當令|現在)＝.*$", "", t).strip()
        if not t or _HEADER_DROP_RE.match(t):
            continue
        key = re.sub(r"\s+", "", t)
        if key in seen:
            continue
        seen.add(key)
        segs.append(t)
    had_disclaimer = "非買訊" in raw and with_footer
    if not segs:
        return FOOTER if had_disclaimer else ""
    return "｜".join(segs + ([FOOTER] if had_disclaimer else []))
