"""經典技術型態庫（第三層路由）：只在日K找不到標準波浪、也不屬底部 A-B-C 反彈時才啟動。

11 類：W底／三重底／頭肩底／碗公底（圓弧底）／杯柄、M頭／三重頂／頭肩頂、
三角收斂（對稱／上升／下降）、多空旗型、上升／下降楔形。
每一型都給頸線（或軌道線）、1.0x 等幅測距目標、防守、失效線與兩階段狀態（醞釀中／已確認）。
只描述結構，不產生買訊。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from elliott_wave_engine import fmt_px
from wave_confirm_60m import zigzag

Line = Tuple[Tuple[int, float], Tuple[int, float]]

# 80/20：低頻型態只進刪去表，不搶主判。
SHADOW_PATTERNS = frozenset({
    "ROUNDING_TOP", "ROUNDING_BOTTOM", "CUP_HANDLE", "FLAG_BULL", "FLAG_BEAR",
    "ISLAND_BOTTOM", "ISLAND_TOP", "COMPOUND_HNS_B", "COMPOUND_HNS_T",
    "DIAMOND_TOP", "DIAMOND_BOTTOM", "BROADENING", "CHANNEL", "N_UP", "N_DOWN",
})
ENABLED_PATTERNS_V1 = frozenset({
    "DOUBLE_BOTTOM", "DOUBLE_TOP", "TRIPLE_BOTTOM", "TRIPLE_TOP",
    "HS_BOTTOM", "HS_TOP", "BROKEN_BOTTOM", "BROKEN_TOP",
    "V_BOTTOM", "V_TOP", "TRI_SYM", "TRI_ASC", "TRI_DESC",
    "WEDGE_FALLING", "WEDGE_RISING", "BOX_RANGE",
    "BOX_ACCUMULATION", "BOX_CONTINUATION", "BOX_DISTRIBUTION",
    "GAP_BREAKAWAY", "GAP_MEASURING", "GAP_EXHAUSTION",
})

BOTTOM_NOTE = "底部型態：右腳／柄部須量縮；突破頸線須帶量（>5日均量1.3倍）；突破後防回測頸線洗盤，收盤不破才算站穩，跌破右腳／柄底則型態失效"
TOP_NOTE = "頂部型態：右頭／右肩量價背離；跌破頸線不需放量即成立；反抽頸線不過須嚴格減碼或停損"
MID_NOTE = "收斂／旗型／楔形：整理期量能應遞減；三角於總長 2/3～3/4 處表態最佳，拖至尖端防假突破"


@dataclass
class ChartPattern:
    code: str
    name: str
    side: str  # bull / bear / both
    confirmed: bool
    neck: float
    target: float
    defense: Tuple[float, str]
    invalidation: float
    points: List[Tuple[int, float, str]] = field(default_factory=list)
    lines: List[Tuple[Line, str]] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    last_idx: int = 0
    alt_target: Optional[float] = None
    context: List[Tuple[int, float, str]] = field(default_factory=list)
    price_confirmed: bool = False
    vol_confirmed: Any = False
    phase: str = ""
    role: str = "core"


def point_kind(label: str) -> str:
    """上軌、頂、起跌是高點；下軌、底、起漲是低點。不靠價格在區間的上下四分位猜。"""
    text = str(label or "")
    if any(k in text for k in ("下軌", "起漲")) or ("底" in text and "頂" not in text):
        return "L"
    if any(k in text for k in ("上軌", "頂", "起跌", "高")):
        return "H"
    return "L" if "低" in text else "H"


def _pv(df: pd.DataFrame, look: int = 120) -> Tuple[List[Tuple[int, float, str]], int]:
    seg = df.tail(look)
    off = len(df) - len(seg)
    rows = [{"h": float(h), "l": float(lo)} for h, lo in zip(seg["high"], seg["low"])]
    rng = [(r["h"] - r["l"]) / max(float(c), 1e-6) for r, c in zip(rows, seg["close"])]
    pct = max(0.05, 2.5 * float(np.median(rng)))
    return [(i + off, p, k) for i, p, k in zigzag(rows, pct)], off


def _near(a: float, b: float, tol: float) -> bool:
    return abs(a - b) <= tol * max(abs(a), abs(b), 1e-6)


def _line_at(line: Line, x: float) -> float:
    (x0, y0), (x1, y1) = line
    return y0 + (y1 - y0) * (x - x0) / max(x1 - x0, 1)


def _vol(df: pd.DataFrame, i0: int, i1: int) -> float:
    v = df["volume"].astype(float).values[max(0, i0): max(i0 + 1, i1)]
    return float(v.mean()) if len(v) else 0.0


def _mk_reversal(df, code, name, bull, neck, extreme, right, pts, last_idx, neck_line=None) -> ChartPattern:
    c = float(df["close"].iloc[-1])
    n = len(df)
    neck_now = _line_at(neck_line, n - 1) if neck_line else neck
    height = (neck - extreme) if bull else (extreme - neck)
    target = neck_now + height if bull else neck_now - height
    confirmed = c > neck_now if bull else c < neck_now
    if confirmed:
        defense = (neck_now, "頸線")
    else:
        # 空頭未跌破頸線前，防守在右頭／右肩高（現價上方），不能先放在下方頸線。
        defense = (right[1], right[0])
    lines = [((neck_line or ((pts[0][0], neck), (n - 1, neck))), "頸線")]
    return ChartPattern(
        code, name, "bull" if bull else "bear", confirmed, round(neck_now, 2), round(target, 2),
        (round(defense[0], 2), defense[1]), round(extreme, 2), pts, lines,
        [BOTTOM_NOTE if bull else TOP_NOTE], last_idx,
    )


def _at_extreme(df: pd.DataFrame, extreme: float, bull: bool, look: int = 120) -> bool:
    """底部型態須在前段低檔區、頭部型態須在前段高檔區（距 120 日極值 10% 內）。"""
    seg = df.tail(look)
    if bull:
        return extreme <= float(seg["low"].min()) * 1.10
    return extreme >= float(seg["high"].max()) * 0.90


def _double_triple(df, pv, bull: bool) -> Optional[ChartPattern]:
    kind_ext, kind_mid = ("L", "H") if bull else ("H", "L")
    n = len(df)
    ext = [p for p in pv if p[2] == kind_ext]
    if len(ext) < 2 or ext[-1][0] < n - 25:
        return None
    for count in (3, 2):
        if len(ext) < count:
            continue
        legs = ext[-count:]
        if any(b[0] - a[0] < 6 for a, b in zip(legs, legs[1:])):
            continue
        if bull and legs[-1][1] < legs[0][1] * 0.995:
            # 右腳只允許貼著左腳的小幅破底。中腳必須貼左腳，三腳都留在 pts。深跌不當破底翻。
            peers = legs[:-1]
            if not all(_near(legs[0][1], x[1], 0.03) for x in peers):
                continue
            if not _near(legs[0][1], legs[-1][1], 0.03):
                continue
            mids = [p for p in pv if p[2] == kind_mid and legs[0][0] < p[0] < legs[-1][0]]
            neck = max((m[1] for m in mids), default=legs[0][1] * 1.06)
            foot = legs[-1][1]
            if abs(neck - foot) <= max(neck, 1) * 0.01:
                neck = foot * 1.04
            if count == 3:
                pts = [
                    (legs[0][0], legs[0][1], f"左腳 {fmt_px(legs[0][1])}"),
                    (legs[1][0], legs[1][1], f"中腳 {fmt_px(legs[1][1])}"),
                    (legs[-1][0], foot, f"右腳 {fmt_px(foot)}"),
                ]
            else:
                pts = [(legs[0][0], legs[0][1], f"左腳 {fmt_px(legs[0][1])}"), (legs[-1][0], foot, f"右腳 {fmt_px(foot)}")]
            inv = round(foot * 0.97, 2)
            target = round(neck + (neck - foot), 2)
            return ChartPattern(
                "BROKEN_BOTTOM", "破底翻觀察（高風險）", "bull", False, round(neck, 2), target,
                (round(foot, 2), "減分價"), inv, pts,
                [(((legs[-1][0], neck), (n - 1, neck)), "頸線")],
                [
                    f"右腳 {fmt_px(foot)} 跌破左腳 {fmt_px(legs[0][1])}，未確認；"
                    f"減分價 {fmt_px(foot)}、失效價 {fmt_px(inv)}，1.0x 目標 {fmt_px(target)}"
                ],
                legs[-1][0],
            )
        if not all(_near(legs[0][1], x[1], 0.03) for x in legs[1:]):
            continue
        if not bull and legs[-1][1] > legs[0][1] * 1.01:
            continue
        mids = [p for p in pv if p[2] == kind_mid and legs[0][0] < p[0] < legs[-1][0]]
        if len(mids) < count - 1:
            continue
        neck = max(m[1] for m in mids) if bull else min(m[1] for m in mids)
        extreme = min(x[1] for x in legs) if bull else max(x[1] for x in legs)
        depth = (neck - extreme) / max(extreme, 1e-6) if bull else (extreme - neck) / max(neck, 1e-6)
        if depth < 0.06 or not _at_extreme(df, extreme, bull):
            continue
        if bull:
            code, name = ("TRIPLE_BOTTOM", "三重底") if count == 3 else ("DOUBLE_BOTTOM", "W底（雙重底）")
            labs = ["左腳", "中腳", "右腳"][-count:] if count == 3 else ["左腳", "右腳"]
        else:
            code, name = ("TRIPLE_TOP", "三重頂") if count == 3 else ("DOUBLE_TOP", "M頭（雙重頂）")
            labs = ["左頭", "中頭", "右頭"][-count:] if count == 3 else ["左頭", "右頭"]
        pts = [(p[0], p[1], f"{lab} {fmt_px(p[1])}") for p, lab in zip(legs, labs)]
        right = ("右腳低點" if bull else "右頭高點", legs[-1][1])
        return _mk_reversal(df, code, name, bull, neck, extreme, right, pts, legs[-1][0])
    return None


def _head_shoulders(df, pv, bull: bool) -> Optional[ChartPattern]:
    kind_ext, kind_mid = ("L", "H") if bull else ("H", "L")
    n = len(df)
    ext = [p for p in pv if p[2] == kind_ext]
    if len(ext) < 3 or ext[-1][0] < n - 25:
        return None
    ls, hd, rs = ext[-3:]
    s = 1.0 if bull else -1.0
    if not (s * hd[1] < s * ls[1] * (0.97 if bull else 1.03) and s * hd[1] < s * rs[1] * (0.97 if bull else 1.03)):
        return None
    if not _near(ls[1], rs[1], 0.08):
        return None
    m1 = [p for p in pv if p[2] == kind_mid and ls[0] < p[0] < hd[0]]
    m2 = [p for p in pv if p[2] == kind_mid and hd[0] < p[0] < rs[0]]
    if not m1 or not m2 or not _at_extreme(df, hd[1], bull):
        return None
    a = max(m1, key=lambda p: s * p[1])
    b = max(m2, key=lambda p: s * p[1])
    neck_line: Line = ((a[0], a[1]), (b[0], b[1]))
    neck_head = _line_at(neck_line, hd[0])
    code, name = ("HS_BOTTOM", "頭肩底") if bull else ("HS_TOP", "頭肩頂")
    pts = [
        (ls[0], ls[1], f"左肩 {fmt_px(ls[1])}"),
        (hd[0], hd[1], f"頭 {fmt_px(hd[1])}"),
        (rs[0], rs[1], f"右肩 {fmt_px(rs[1])}"),
    ]
    right = ("右肩低點" if bull else "右肩高點", rs[1])
    return _mk_reversal(df, code, name, bull, neck_head, hd[1], right, pts, rs[0], neck_line=neck_line)


def _rounding_bottom(df) -> Optional[ChartPattern]:
    n = len(df)
    for win in (80, 60, 45):
        if n < win + 2:
            continue
        seg = df.tail(win)
        lo = seg["low"].astype(float).values
        hi = seg["high"].astype(float).values
        cl = seg["close"].astype(float).values
        v = seg["volume"].astype(float).values
        k = int(np.argmin(lo))
        if not 0.3 * win <= k <= 0.7 * win:
            continue
        rim = float(hi[: max(3, win // 5)].max())
        bottom = float(lo[k])
        if (rim - bottom) / rim < 0.12 or cl[-1] < rim * 0.92:
            continue
        xs = np.arange(win, dtype=float)
        coef = np.polyfit(xs, cl, 2)
        fit = np.polyval(coef, xs)
        ss_res = float(((cl - fit) ** 2).sum())
        ss_tot = float(((cl - cl.mean()) ** 2).sum()) or 1.0
        if coef[0] <= 0 or 1 - ss_res / ss_tot < 0.6:
            continue
        t = win // 3
        vl, vm, vr = v[:t].mean(), v[t: 2 * t].mean(), v[2 * t:].mean()
        if not (vl > vm * 1.2 and vr > vm * 1.05):
            continue
        if not _at_extreme(df, bottom, True):
            continue
        off = n - win
        rim_i = off + int(np.argmax(hi[: max(3, win // 5)]))
        pts = [(rim_i, rim, f"碗緣 {fmt_px(rim)}"), (off + k, bottom, f"碗底 {fmt_px(bottom)}")]
        c = float(cl[-1])
        confirmed = c > rim
        right_lo = float(lo[-10:].min())
        defense = (rim, "頸線") if confirmed else (right_lo, "右側低點")
        return ChartPattern(
            "ROUNDING_BOTTOM", "碗公底（圓弧底）", "bull", confirmed, round(rim, 2), round(rim + (rim - bottom), 2),
            (round(defense[0], 2), defense[1]), round(bottom, 2), pts, [(((rim_i, rim), (n - 1, rim)), "碗緣頸線")],
            [BOTTOM_NOTE, f"量能左高 {vl:,.0f}／中縮 {vm:,.0f}／右溫和放大 {vr:,.0f}（張）"], n - 1,
        )
    return None


def _cup_handle(df, pv) -> Optional[ChartPattern]:
    n = len(df)
    hs = [p for p in pv if p[2] == "H"]
    if len(hs) < 2:
        return None
    for j in range(len(hs) - 1, 0, -1):
        hr = hs[j]
        if hr[0] < n - 20:
            break
        for i in range(j - 1, -1, -1):
            hl = hs[i]
            if hr[0] - hl[0] < 15 or not _near(hl[1], hr[1], 0.05):
                continue
            lows = df["low"].astype(float).values
            b_i = hl[0] + int(np.argmin(lows[hl[0]: hr[0] + 1]))
            bottom = float(lows[b_i])
            rim = max(hl[1], hr[1])
            depth = (rim - bottom) / rim
            if not 0.12 <= depth <= 0.5:
                continue
            if hr[0] >= n - 3:
                continue
            h_lo_i = hr[0] + 1 + int(np.argmin(lows[hr[0] + 1:]))
            h_lo = float(lows[h_lo_i])
            if (hr[1] - h_lo) > 0.5 * (hr[1] - bottom) or n - 1 - hr[0] > 15:
                continue
            if _vol(df, hr[0] + 1, n) >= _vol(df, b_i, hr[0] + 1):
                continue
            c = float(df["close"].iloc[-1])
            confirmed = c > rim
            pts = [
                (hl[0], hl[1], f"左杯緣 {fmt_px(hl[1])}"), (b_i, bottom, f"杯底 {fmt_px(bottom)}"),
                (hr[0], hr[1], f"右杯緣 {fmt_px(hr[1])}"), (h_lo_i, h_lo, f"柄底 {fmt_px(h_lo)}"),
            ]
            defense = (rim, "頸線") if confirmed else (h_lo, "柄底")
            return ChartPattern(
                "CUP_HANDLE", "杯柄型態", "bull", confirmed, round(rim, 2), round(rim + (rim - bottom), 2),
                (round(defense[0], 2), defense[1]), round(bottom, 2), pts,
                [(((hl[0], rim), (n - 1, rim)), "杯緣頸線")],
                [BOTTOM_NOTE, "柄部回檔未深於杯身漲幅 50% 且量縮"], h_lo_i,
            )
    return None


def _fit_line(pts: Sequence[Tuple[int, float, str]]) -> Line:
    xs = np.array([p[0] for p in pts], dtype=float)
    ys = np.array([p[1] for p in pts], dtype=float)
    k, b = np.polyfit(xs, ys, 1)
    return ((int(xs[0]), float(k * xs[0] + b)), (int(xs[-1]), float(k * xs[-1] + b)))


def _rail_broke(hs, ls) -> bool:
    """下軌跌破與上軌假突破／真突破都算軌道破位。"""
    broke_down = any(
        ls[i][1] < min(p[1] for p in ls[:i]) * 0.995 for i in range(1, len(ls))
    ) if len(ls) >= 2 else False
    broke_up = any(
        hs[i][1] > max(p[1] for p in hs[:i]) * 1.005 for i in range(1, len(hs))
    ) if len(hs) >= 2 else False
    return broke_down or broke_up


def _converge_late(df, n, prog, broke, vol_reliable: bool):
    vol_now = _vol(df, n - 3, n)
    vol_base = _vol(df, max(0, n - 15), n - 3)
    if vol_reliable:
        thin = vol_base > 0 and vol_now < vol_base
        late = prog >= 0.75 or broke or (prog >= 0.66 and not thin)
    else:
        thin = False
        late = prog >= 0.75 or broke
    return late, thin


TRIANGLE_NAMES = {"TRI_SYM": "對稱三角收斂", "TRI_ASC": "上升三角", "TRI_DESC": "下降三角"}
TRIANGLE_PHASE_SUFFIX = {"tri_watch": "（觀察中・尚未突破確認）", "tri_late": "（觀察中・表態未確認）"}
TRIANGLE_PHASE_NOTES = {
    "tri_watch": "價格仍在上下軌之間收斂，尚未突破確認",
    "tri_late": "價格已離開軌道，但條件不足，暫不確認表態",
}
TRIANGLE_REJECT = "軌道走法不符三角"


def triangle_name(code: str, phase: str = "") -> str:
    """三角型態對內對外共用同一個名稱，未確認時名稱直接帶觀察狀態。"""
    return TRIANGLE_NAMES.get(code, code) + TRIANGLE_PHASE_SUFFIX.get(str(phase or ""), "")


def _triangle_code(ku: float, kl: float, flat: float) -> str:
    if abs(ku) <= flat and kl > flat:
        return "TRI_ASC"
    if abs(kl) <= flat and ku < -flat:
        return "TRI_DESC"
    if ku < -flat and kl > flat:
        return "TRI_SYM"
    return ""


def _converging(df, pv, vol_reliable: bool = True) -> Optional[ChartPattern]:
    """三角收斂（對稱／上升／下降）與上升／下降楔形：最後 5 個轉折、兩軌收斂。"""
    n = len(df)
    tail = pv[-5:]
    if len(tail) < 5 or tail[0][0] < n - 60 or tail[-1][0] < n - 15:
        return None
    hs = [p for p in tail if p[2] == "H"]
    ls = [p for p in tail if p[2] == "L"]
    if len(hs) < 2 or len(ls) < 2:
        return None
    up, lo = _fit_line(hs), _fit_line(ls)
    x0 = tail[0][0]
    w0 = _line_at(up, x0) - _line_at(lo, x0)
    w1 = _line_at(up, n - 1) - _line_at(lo, n - 1)
    if w0 <= 0 or w1 <= 0 or w1 > 0.65 * w0:
        return None
    mid = float(df["close"].iloc[-1]) or 1.0
    ku = (up[1][1] - up[0][1]) / max(up[1][0] - up[0][0], 1) / mid
    kl = (lo[1][1] - lo[0][1]) / max(lo[1][0] - lo[0][0], 1) / mid
    flat = 0.0008
    c = float(df["close"].iloc[-1])
    u_now, l_now = _line_at(up, n - 1), _line_at(lo, n - 1)
    apex_den = (ku - kl) * mid
    apex = x0 + w0 / -apex_den if apex_den < 0 else n + 60
    prog = (n - 1 - x0) / max(apex - x0, 1)
    when = f"目前在總長 {prog * 100:.0f}% 處" + ("（2/3～3/4 最佳表態區）" if 0.66 <= prog <= 0.75 else "")
    lines = [(up, "上軌"), (lo, "下軌")]
    hi_n = lo_n = 0
    named_pts = []
    for i, p in enumerate(tail):
        if i == 0 and p[2] == "L":
            role = "起漲底"
        elif i == 0 and p[2] == "H":
            role = "起跌頂"
        elif p[2] == "H":
            hi_n += 1
            role = f"上軌{hi_n}"
        else:
            lo_n += 1
            role = f"下軌{lo_n}"
        named_pts.append((p[0], p[1], f"{role} {fmt_px(p[1])}"))
    pts = named_pts
    broke = _rail_broke(hs, ls)
    late, thin = _converge_late(df, n, prog, broke, vol_reliable)
    if ku < -flat and kl < -flat:
        start_hi = max(p[1] for p in hs)
        confirmed = c > u_now and not late
        cp = ChartPattern(
            "WEDGE_FALLING", "下降楔形" if not late else "下降楔形（未確認）", "bull", confirmed, round(u_now, 2), round(start_hi, 2),
            (round(u_now if confirmed else l_now, 2), "上軌" if confirmed else "下軌"), round(min(p[1] for p in ls), 2),
            pts, lines, [MID_NOTE, f"突破上緣看漲，目標回測楔形起跌高點 {fmt_px(start_hi)}；{when}"], tail[-1][0],
        )
        if late:
            cp.notes.append("逼近末端或軌道已破，楔形不標已確認")
        return cp
    if ku > flat and kl > flat:
        start_lo = min(p[1] for p in ls)
        confirmed = c < l_now and not late
        cp = ChartPattern(
            "WEDGE_RISING", "上升楔形" if not late else "上升楔形（未確認）", "bear", confirmed, round(l_now, 2), round(start_lo, 2),
            (round(l_now, 2), "下軌"), round(max(p[1] for p in hs), 2),
            pts, lines, [MID_NOTE, f"跌破下緣看跌，目標回測楔形起漲低點 {fmt_px(start_lo)}；{when}"], tail[-1][0],
        )
        if late:
            cp.notes.append("逼近末端或軌道已破，楔形不標已確認")
        return cp
    code = _triangle_code(ku, kl, flat)
    if not code:
        return None
    name = TRIANGLE_NAMES[code]
    # 圖上每軌只畫最後兩個實際轉折點。
    rail_hs, rail_ls = hs[-2:], ls[-2:]
    rail_lo = float(rail_ls[1][1])
    rising = rail_lo > float(rail_ls[0][1])
    top_px, bot_px = max(p[1] for p in hs), min(p[1] for p in ls)
    if broke:
        # 只有起始點被穿越、其後兩軌仍是同一種三角時，改用圖上這兩軌重算；否則淘汰，不對外當主型態。
        up = ((rail_hs[0][0], float(rail_hs[0][1])), (rail_hs[1][0], float(rail_hs[1][1])))
        lo = ((rail_ls[0][0], float(rail_ls[0][1])), (rail_ls[1][0], rail_lo))
        lines = [(up, "上軌"), (lo, "下軌")]
        ku = (up[1][1] - up[0][1]) / max(up[1][0] - up[0][0], 1) / mid
        kl = (lo[1][1] - lo[0][1]) / max(lo[1][0] - lo[0][0], 1) / mid
        u_now, l_now = _line_at(up, n - 1), _line_at(lo, n - 1)
        x0 = min(up[0][0], lo[0][0])
        w0 = _line_at(up, x0) - _line_at(lo, x0)
        top_px, bot_px = max(p[1] for p in rail_hs), min(p[1] for p in rail_ls)
        if _triangle_code(ku, kl, flat) != code or w0 <= 0 or u_now <= l_now or up[1][1] < rail_lo:
            return ChartPattern(
                code, f"{name}（不成立）", "both", False, round(up[1][1], 2), round(up[1][1], 2),
                (round(rail_lo, 2), "下軌低點"), round(bot_px, 2), pts, lines, [TRIANGLE_REJECT], tail[-1][0],
                phase="rejected",
            )
        apex_den = (ku - kl) * mid
        apex = x0 + w0 / -apex_den if apex_den < 0 else n + 60
        prog = (n - 1 - x0) / max(apex - x0, 1)
        when = f"目前在總長 {prog * 100:.0f}% 處" + ("（2/3～3/4 最佳表態區）" if 0.66 <= prog <= 0.75 else "")
    if c > u_now:
        conf, side, neck, tgt, dfn = True, "bull", u_now, u_now + w0, (u_now, "上軌")
        inv_px = bot_px
    elif c < l_now:
        # 下破後，型態失效線在上方（上軌／高點），不准拿頸線下方的低點當「站回失效」。
        conf, side, neck, tgt, dfn = True, "bear", l_now, l_now - w0, (l_now, "下軌")
        inv_px = top_px
    else:
        # 上升下軌的防守不得低於圖上下軌已墊高的終點（最近一個實際低點）。
        guard = (rail_lo, "下軌低點") if rising and (broke or l_now < rail_lo) and rail_lo < c else (l_now, "下軌")
        conf, side, neck, tgt, dfn = False, "both", u_now, u_now + w0, guard
        inv_px = bot_px
    phase = "tri_confirmed"
    if late or not conf:
        conf = False
        phase = "tri_watch" if side == "both" else "tri_late"
        name = triangle_name(code, phase)
    cp = ChartPattern(
        code, name, side, conf, round(neck, 2), round(tgt, 2), (round(dfn[0], 2), dfn[1]),
        round(inv_px, 2), pts, lines,
        [MID_NOTE, f"三角最寬處 {fmt_px(w0)}；{when}"], tail[-1][0], phase=phase,
    )
    if not conf:
        cp.alt_target = round((dfn[0] if side == "both" else l_now) - w0, 2)
        cp.notes.append(TRIANGLE_PHASE_NOTES[phase])
    if broke:
        cp.notes.append("起始轉折曾被穿越，軌道改由之後的實際轉折點畫出")
    if late:
        if vol_reliable:
            cp.notes.append(f"總長 {prog * 100:.0f}% 處，量能{'不足' if not thin else '未達確認'}，不標已確認")
        else:
            cp.notes.append(f"總長 {prog * 100:.0f}% 處，量能不可比，不套縮量確認")
    return cp


def _flag(df) -> Optional[ChartPattern]:
    n = len(df)
    if n < 30:
        return None
    c = df["close"].astype(float).values
    h = df["high"].astype(float).values
    lo = df["low"].astype(float).values
    for bull in (True, False):
        win = range(max(10, n - 16), n - 5)
        j = max(win, key=lambda k: c[k]) if bull else min(win, key=lambda k: c[k])
        base = range(max(0, j - 10), j - 2)
        if not base:
            continue
        i = min(base, key=lambda k: c[k]) if bull else max(base, key=lambda k: c[k])
        mv = (c[j] - c[i]) / c[i]
        if (mv < 0.15) if bull else (mv > -0.15):
            continue
        pole = abs(c[j] - c[i])
        fh, fl = float(h[j + 1:].max()), float(lo[j + 1:].min())
        retr = (c[j] - fl) / pole if bull else (fh - c[j]) / pole
        if retr > 0.5 or retr < 0:
            continue
        if (bull and fh > float(h[j]) * 1.02) or (not bull and fl < float(lo[j]) * 0.98):
            continue
        if _vol(df, j + 1, n) >= 0.8 * _vol(df, i, j + 1):
            continue
        cl = float(c[-1])
        brk = float(h[j + 1: n - 1].max()) if bull else float(lo[j + 1: n - 1].min())
        confirmed = cl > brk if bull else cl < brk
        tgt = brk + pole if bull else brk - pole
        name = "多頭旗型" if bull else "空頭旗型"
        pts = [(i, float(c[i]), f"旗桿起 {fmt_px(float(c[i]))}"), (j, float(c[j]), f"旗桿頂 {fmt_px(float(c[j]))}" if bull else f"旗桿底 {fmt_px(float(c[j]))}")]
        dfn = (brk, "旗面突破點") if confirmed else ((fl, "旗面低點") if bull else (fh, "旗面高點"))
        return ChartPattern(
            "FLAG_BULL" if bull else "FLAG_BEAR", name, "bull" if bull else "bear", confirmed, round(brk, 2), round(tgt, 2),
            (round(dfn[0], 2), dfn[1]), round(fl if bull else fh, 2), pts,
            [(((j + 1, brk), (n - 1, brk)), "旗面突破點")],
            [MID_NOTE, f"旗面量縮、回撤旗桿 {retr * 100:.0f}%（≤50%）；目標＝突破點 ± 旗桿 {fmt_px(pole)}"], n - 1,
        )
    return None


def _box_range(df) -> Optional[ChartPattern]:
    n = len(df)
    if n < 40:
        return None
    hi = df["high"].astype(float).values[-40:]
    lo = df["low"].astype(float).values[-40:]
    cl = float(df["close"].iloc[-1])
    top, bot = float(hi.max()), float(lo.min())
    if bot <= 0:
        return None
    span = (top - bot) / bot
    if span < 0.04 or span > 0.12:
        return None
    if int((hi >= top * 0.985).sum()) < 2 or int((lo <= bot * 1.015).sum()) < 2:
        return None
    if not bot < cl < top:
        return None
    off = n - 40
    return ChartPattern(
        "BOX_RANGE", "區間箱型", "both", False, round(top, 2), round(top, 2),
        (round(bot, 2), "箱底"), round(bot * 0.98, 2),
        [(off + int(np.argmin(lo)), bot, f"箱底 {fmt_px(bot)}"), (off + int(np.argmax(hi)), top, f"箱頂 {fmt_px(top)}")],
        [(((off, top), (n - 1, top)), "箱頂"), (((off, bot), (n - 1, bot)), "箱底")],
        ["內部 W-X-Y", "過前高不追，目標縮至區間上緣"], n - 1,
        alt_target=round(bot, 2),
    )


def _rounding_top(df, vol_reliable: bool = True) -> Optional[ChartPattern]:
    """與圓弧底同一套：多視窗、開口向下且 R²≥0.6、高檔、量能、左前 1/5 低點當 rim。"""
    if not vol_reliable:
        return None
    n = len(df)
    for win in (80, 60, 45):
        if n < win + 2:
            continue
        seg = df.tail(win)
        hi = seg["high"].astype(float).values
        lo = seg["low"].astype(float).values
        cl = seg["close"].astype(float).values
        v = seg["volume"].astype(float).values
        k = int(np.argmax(hi))
        if not 0.3 * win <= k <= 0.7 * win:
            continue
        edge = max(3, win // 5)
        rim = float(lo[:edge].min())
        peak = float(hi[k])
        if peak <= 0 or (peak - rim) / peak < 0.12 or cl[-1] > rim * 1.04:
            continue
        if not _at_extreme(df, peak, False):
            continue
        xs = np.arange(win, dtype=float)
        coef = np.polyfit(xs, cl, 2)
        fit = np.polyval(coef, xs)
        ss_res = float(((cl - fit) ** 2).sum())
        ss_tot = float(((cl - cl.mean()) ** 2).sum()) or 1.0
        if coef[0] >= 0 or 1 - ss_res / ss_tot < 0.6:
            continue
        t = win // 3
        vl, vm, vr = float(v[:t].mean()), float(v[t: 2 * t].mean()), float(v[2 * t:].mean())
        if not (vl > vm * 1.2 and vr > vm * 1.05):
            continue
        off = n - win
        rim_i = off + int(np.argmin(lo[:edge]))
        right_hi = float(hi[-edge:].max())
        c = float(cl[-1])
        confirmed = c < rim
        defense = (rim, "頸線") if confirmed else (right_hi, "右弧高點")
        return ChartPattern(
            "ROUNDING_TOP", "圓弧頂", "bear", confirmed, round(rim, 2), round(rim - (peak - rim), 2),
            (round(defense[0], 2), defense[1]), round(peak, 2),
            [(rim_i, rim, f"左緣低 {fmt_px(rim)}"), (off + k, peak, f"圓弧頂 {fmt_px(peak)}")],
            [(((rim_i, rim), (n - 1, rim)), "圓弧頂頸線")],
            [TOP_NOTE, f"量能左高 {vl:,.0f}／中縮 {vm:,.0f}／右溫和放大 {vr:,.0f}（張）"], n - 1,
        )
    return None


def _v_reversal(df) -> Optional[ChartPattern]:
    n = len(df)
    if n < 60:
        return None
    lo = df["low"].astype(float).values
    hi = df["high"].astype(float).values
    cl = df["close"].astype(float).values
    k = n - 8 + int(np.argmin(lo[-8:-1]))
    if k < 6 or k != int(np.argmin(lo[-60:])) + (n - 60):
        return None
    left = float(hi[k - 3:k].max())
    right = float(cl[-1])
    bot = float(lo[k])
    drop = (left - bot) / left if left else 0
    if drop < 0.15 or (right - bot) < 0.8 * (left - bot) or (n - 1 - k) > 4:
        return None
    return ChartPattern(
        "V_BOTTOM", "V轉底", "bull", right > left, round(left, 2), round(left + (left - bot), 2),
        (round(bot, 2), "極值"), round(bot * 0.97, 2),
        [(k, bot, "V轉底")], [], [BOTTOM_NOTE], n - 1,
    )


def _gaps(df) -> Optional[ChartPattern]:
    """跳空離開再跳空回來，中間那一段才算島。"""
    n = len(df)
    if n < 12:
        return None
    hi = df["high"].astype(float).values
    lo = df["low"].astype(float).values
    cl = float(df["close"].iloc[-1])
    start = max(2, n - 20)
    for i in range(start, n - 3):
        if lo[i - 1] > hi[i] * 1.012:
            for j in range(i + 1, min(n, i + 6)):
                if lo[j] > hi[j - 1] * 1.012 and cl >= lo[j]:
                    bot = float(lo[i:j].min())
                    neck = float(min(lo[i - 1], lo[j]))
                    return ChartPattern(
                        "ISLAND_BOTTOM", "島狀反轉底", "bull", cl > neck, round(neck, 2), round(neck + (neck - bot), 2),
                        (round(bot, 2), "島底"), round(bot * 0.98, 2),
                        [(i, bot, "島底")], [(((i - 1, neck), (j, neck)), "島狀頸線")],
                        [BOTTOM_NOTE, "跳空離開後再跳空回來"], n - 1,
                    )
        if hi[i - 1] < lo[i] * 0.988:
            for j in range(i + 1, min(n, i + 6)):
                if hi[j] < lo[j - 1] * 0.988 and cl <= hi[j]:
                    peak = float(hi[i:j].max())
                    neck = float(max(hi[i - 1], hi[j]))
                    return ChartPattern(
                        "ISLAND_TOP", "島狀反轉頂", "bear", cl < neck, round(neck, 2), round(neck - (peak - neck), 2),
                        (round(peak, 2), "島頂"), round(peak * 1.02, 2),
                        [(i, peak, "島頂")], [(((i - 1, neck), (j, neck)), "島狀頸線")],
                        [TOP_NOTE, "跳空離開後再跳空回來"], n - 1,
                    )
    return None


def _diamond_or_broad(df) -> Optional[ChartPattern]:
    n = len(df)
    if n < 30:
        return None
    hi = df["high"].astype(float).values[-30:]
    lo = df["low"].astype(float).values[-30:]
    spans = [float(hi[a:b].max() - lo[a:b].min()) for a, b in ((0, 10), (10, 20), (20, 30))]
    if min(spans) <= 0:
        return None
    off = n - 30
    top = float(hi.max())
    bot = float(lo.min())
    diamond = (spans[1] > spans[0] * 1.3) and (spans[1] > spans[2] * 1.3)
    broadening = (spans[2] > spans[1] * 1.15) and (spans[1] > spans[0] * 1.15)
    if diamond:
        code, name = "DIAMOND_TOP", "鑽石頂"
    elif broadening:
        code, name = "BROADENING", "擴散喇叭"
    else:
        return None
    c = float(df["close"].iloc[-1])
    if c > top:
        side, confirmed = "bull", True
    elif c < bot:
        side, confirmed = "bear", True
    else:
        side, confirmed = "both", False
    return ChartPattern(
        code, name, side, confirmed, round((top + bot) / 2, 2), round(bot if side != "bull" else top, 2),
        (round(bot, 2), "下軌"), round(bot * 0.98, 2),
        [(off + int(np.argmax(hi)), top, "上軌極值"), (off + int(np.argmin(lo)), bot, "下軌極值")],
        [(((off, top), (n - 1, float(hi[-1]))), "上軌"), (((off, bot), (n - 1, float(lo[-1]))), "下軌")],
        [TOP_NOTE], n - 1,
    )


def _compound_neck(pv, tail, bull: bool) -> float:
    """頸線用肩與頭之間的反向轉折，不用肩部極值。"""
    opp = "H" if bull else "L"
    spans = []
    for a, b in ((tail[1][0], tail[2][0]), (tail[2][0], tail[3][0])):
        lo, hi = (a, b) if a < b else (b, a)
        mids = [p for i, p, k in pv if k == opp and lo < i < hi]
        if mids:
            spans.append(sum(mids) / len(mids))
    if spans:
        neck = sum(spans) / len(spans)
    else:
        left = [p for _, p in tail[:2]]
        right = [p for _, p in tail[3:]]
        if not left or not right:
            return 0.0
        neck = (min(left) + min(right)) / 2 if bull else (max(left) + max(right)) / 2
    if neck != neck or neck < 0:
        return 0.0
    return neck


def _compound_hns(df, pv, bull: bool) -> Optional[ChartPattern]:
    kind = "L" if bull else "H"
    pts = [(i, p) for i, p, k in pv if k == kind]
    if len(pts) < 5:
        return None
    tail = pts[-5:]
    prices = [p for _, p in tail]
    head_at = prices.index(min(prices) if bull else max(prices))
    if head_at != 2:
        return None
    head = prices[2]
    left, right = prices[:2], prices[3:]
    if bull and (min(left) <= head or min(right) <= head):
        return None
    if not bull and (max(left) >= head or max(right) >= head):
        return None
    if abs(left[0] - left[1]) / max(abs(head), 1) > 0.04:
        return None
    if abs(right[0] - right[1]) / max(abs(head), 1) > 0.04:
        return None
    neck = _compound_neck(pv, tail, bull)
    code = "COMPOUND_HNS_B" if bull else "COMPOUND_HNS_T"
    name = "複合頭肩底" if bull else "複合頭肩頂"
    height = abs(neck - head)
    target = neck + height if bull else neck - height
    return ChartPattern(
        code, name, "bull" if bull else "bear", False, round(neck, 2), round(target, 2),
        (round(head, 2), "頭部"), round(head, 2),
        [(tail[2][0], head, "頭"), (tail[1][0], left[1], "左肩"), (tail[3][0], right[0], "右肩")],
        [(((tail[0][0], neck), (tail[4][0], neck)), "複合頸線")],
        [BOTTOM_NOTE if bull else TOP_NOTE], len(df) - 1,
    )


def _atr14(df: pd.DataFrame) -> float:
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    prev = close.shift(1)
    tr = pd.concat([(high - low), (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    return float(tr.tail(14).mean()) if len(df) else 0.0


def _spring_depth_cap(atr: float, price: float) -> float:
    if price <= 0:
        return 0.03
    return float(min(0.06, max(0.03, 1.5 * atr / price)))


def _spring_break(df: pd.DataFrame, *, bull: bool, vol_reliable: bool = True, disposition: bool = False, emerging_lots: Optional[float] = None) -> Optional[ChartPattern]:
    """破底翻／破頭翻。深度上限 clamp(1.5×ATR14/價, 3%, 6%)。A 量縮或 B 爆量長影。"""
    if df is None or len(df) < 25:
        return None
    if emerging_lots is not None and emerging_lots < 20:
        return None
    price = float(df["low" if bull else "high"].iloc[-12:].min() if bull else df["high"].iloc[-12:].max())
    atr = _atr14(df)
    cap = _spring_depth_cap(atr, price)
    window = df.iloc[-25:]
    if bull:
        prior = float(window["low"].iloc[:-8].min())
        poke_at = int(np.argmin(window["low"].astype(float).to_numpy()[-8:]))
        poke_idx = len(df) - 8 + poke_at
        poke = float(df["low"].iloc[poke_idx])
        depth = (prior - poke) / prior if prior else 0.0
        reclaimed = float(df["close"].iloc[-1]) >= prior
        holds = bool((df["close"].astype(float).iloc[-2:] >= prior).all())
        wick = float(df["close"].iloc[poke_idx] - df["low"].iloc[poke_idx]) >= (float(df["high"].iloc[poke_idx]) - float(df["low"].iloc[poke_idx])) * 0.45
    else:
        prior = float(window["high"].iloc[:-8].max())
        poke_at = int(np.argmax(window["high"].astype(float).to_numpy()[-8:]))
        poke_idx = len(df) - 8 + poke_at
        poke = float(df["high"].iloc[poke_idx])
        depth = (poke - prior) / prior if prior else 0.0
        reclaimed = float(df["close"].iloc[-1]) <= prior
        holds = bool((df["close"].astype(float).iloc[-2:] <= prior).all())
        wick = float(df["high"].iloc[poke_idx] - df["close"].iloc[poke_idx]) >= (float(df["high"].iloc[poke_idx]) - float(df["low"].iloc[poke_idx])) * 0.45
    if depth <= 0:
        return None
    if depth > cap:
        if depth <= cap + 0.01:
            return ChartPattern(
                "BROKEN_BOTTOM" if bull else "BROKEN_TOP",
                "破底翻" if bull else "破頭翻",
                "bull" if bull else "bear",
                False, prior, prior, (poke, "刺破過深"), poke,
                [(poke_idx, poke, "刺破低" if bull else "刺破高")], [], ["深度超上限"],
                len(df) - 1, price_confirmed=False, vol_confirmed=False, phase="rejected",
            )
        return None
    vol = df["volume"].astype(float)
    # 基準均量只取刺穿棒之前的 20 根，刺穿棒與其後的量不得混入。
    prior_vol = vol.iloc[max(0, poke_idx - 20):poke_idx]
    base = float(prior_vol.mean() or 0) if len(prior_vol) else 0.0
    poke_vol = float(vol.iloc[poke_idx])
    dry = base > 0 and poke_vol < base * 0.7
    climax = base > 0 and poke_vol > base * 1.5 and wick
    if disposition or not vol_reliable:
        vol_flag: Any = "skipped_disposition"
        price_ok = True
    else:
        price_ok = dry or climax
        vol_flag = bool(price_ok)
    if not price_ok:
        return None
    phase = "spring_confirmed" if reclaimed and holds else ("spring_watch" if reclaimed else "poke")
    if phase == "poke":
        return None
    neck = prior
    code = "BROKEN_BOTTOM" if bull else "BROKEN_TOP"
    return ChartPattern(
        code, "破底翻" if bull else "破頭翻", "bull" if bull else "bear",
        phase == "spring_confirmed", neck,
        neck + abs(neck - poke) if bull else neck - abs(poke - neck),
        (poke, "刺破極值"), poke,
        [(poke_idx, poke, "刺破低" if bull else "刺破高")], [],
        [BOTTOM_NOTE if bull else TOP_NOTE, phase],
        len(df) - 1, price_confirmed=phase == "spring_confirmed", vol_confirmed=vol_flag, phase=phase,
    )


def _v_top(df: pd.DataFrame) -> Optional[ChartPattern]:
    """V 頂：左低搜尋放寬，要有長上影或量能，確認後防守移到頸線。"""
    n = len(df)
    if n < 40:
        return None
    for span in (24, 36, 48):
        if n < span + 15:
            continue
        seg = df.iloc[-span:]
        tip_at = int(np.argmax(seg["high"].astype(float).to_numpy()))
        if tip_at < 4 or tip_at > span - 5:
            continue
        tip = float(seg["high"].iloc[tip_at])
        left = float(seg["low"].iloc[:tip_at].min())
        right = float(seg["close"].iloc[-1])
        if tip <= 0 or (tip - left) / tip < 0.08:
            continue
        if right > tip * 0.97:
            continue
        bar = seg.iloc[tip_at]
        upper = float(bar["high"] - max(bar["open"], bar["close"]))
        lower = float(min(bar["open"], bar["close"]) - bar["low"])
        vol = float(bar["volume"])
        base = float(seg["volume"].astype(float).mean() or 0)
        # 長上影要明顯長過下影，量能也要放大。開收同價的 1% 高低帶不算。
        if upper < max(lower * 1.5, float(bar["close"]) * 0.015):
            continue
        if not (base > 0 and vol > base * 1.3):
            continue
        neck = (left + right) / 2.0
        confirmed = right < neck
        defense = neck if confirmed else tip
        return ChartPattern(
            "V_TOP", "V型頂", "bear", confirmed, neck, neck - (tip - neck),
            (defense, "頸線" if confirmed else "尖頂"), tip,
            [(n - span + tip_at, tip, "尖頂")], [], [TOP_NOTE], n - 1,
            price_confirmed=confirmed, vol_confirmed=bool(base > 0 and vol > base),
        )
    return None


def _wide_box(df: pd.DataFrame) -> Optional[ChartPattern]:
    """位階箱。振幅上限 25%，至少 20 根，上下各觸及 2 次。"""
    if df is None or len(df) < 20:
        return None
    seg = df.iloc[-40:]
    top = float(seg["high"].max())
    bot = float(seg["low"].min())
    if bot <= 0:
        return None
    span = (top - bot) / bot
    if span < 0.04 or span > 0.25:
        return None
    hi_touch = int((seg["high"].astype(float) >= top * 0.99).sum())
    lo_touch = int((seg["low"].astype(float) <= bot * 1.01).sum())
    if hi_touch < 2 or lo_touch < 2:
        return None
    close = float(seg["close"].iloc[-1])
    pos = (close - bot) / max(top - bot, 1e-9)
    if pos <= 0.33:
        code, name, side = "BOX_ACCUMULATION", "低檔箱", "bull"
    elif pos >= 0.67:
        code, name, side = "BOX_DISTRIBUTION", "高檔箱", "bear"
    else:
        code, name, side = "BOX_CONTINUATION", "中繼箱", "both"
    return ChartPattern(
        code, name, side, False, (top + bot) / 2.0, top if side != "bear" else bot,
        (bot if side != "bear" else top, "箱緣"), bot if side != "bear" else top,
        [], [], [MID_NOTE], len(df) - 1, price_confirmed=False, vol_confirmed=False,
    )


def _gap_kind(df: pd.DataFrame) -> Optional[ChartPattern]:
    """突破／測量／竭盡。島狀反轉仍留給 _gaps，這裡不搶那個代碼。"""
    if df is None or len(df) < 15:
        return None
    prev_high = float(df["high"].iloc[-2])
    prev_low = float(df["low"].iloc[-2])
    prev = float(df["close"].iloc[-2])
    today_high = float(df["high"].iloc[-1])
    today_low = float(df["low"].iloc[-1])
    if prev <= 0:
        return None
    if today_low > prev_high:
        bull = True
        gap = (today_low - prev_high) / prev
    elif today_high < prev_low:
        bull = False
        gap = (prev_low - today_high) / prev
    else:
        return None
    if abs(gap) < 0.02:
        return None
    op = float(df["open"].iloc[-1])
    vol = df["volume"].astype(float)
    base = float(vol.iloc[-10:-1].mean() or 0)
    last = float(vol.iloc[-1])
    close = float(df["close"].iloc[-1])
    back = (bull and close < op) or ((not bull) and close > op)
    climax = base > 0 and last > base * 1.8
    if back and climax:
        code, name = "GAP_EXHAUSTION", "竭盡缺口"
        confirmed = True
    elif abs(gap) >= 0.04:
        code, name = "GAP_BREAKAWAY", "突破缺口"
        confirmed = True
    else:
        code, name = "GAP_MEASURING", "測量缺口"
        confirmed = False
    target = op + abs(op - prev) if bull else op - abs(op - prev)
    if target <= 0:
        return None
    return ChartPattern(
        code, name, "bull" if bull else "bear", confirmed, prev, target,
        (prev, "缺口沿"), prev if bull else op,
        [], [], ["缺口"], len(df) - 1, price_confirmed=confirmed, vol_confirmed=bool(base and last > base),
    )


def _elim_row(cp: ChartPattern, *, eligible: bool, reasons: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "code": cp.code,
        "name": cp.name,
        "direction": cp.side,
        "role": "shadow_only" if cp.code in SHADOW_PATTERNS else cp.role,
        "tier": "shadow_only" if cp.code in SHADOW_PATTERNS else "core_v1",
        "neckline": cp.neck,
        "confirm": cp.neck,
        "phase": cp.phase,
        "position_ok": eligible,
        "price_confirmed": bool(cp.price_confirmed or cp.confirmed),
        "vol_confirmed": cp.vol_confirmed,
        "defense_level": cp.defense[0] if cp.defense else None,
        "invalidation_level": cp.invalidation,
        "target_1x": cp.target,
        "reject_reasons": list(reasons or ([] if eligible else ["shadow_only"])),
    }


def _collect_hits(df: pd.DataFrame, pv, vol_reliable: bool = True, disposition: bool = False, emerging_lots: Optional[float] = None) -> List[ChartPattern]:
    """scan_patterns_v1 與 detect_chart_pattern 共用的唯一候選清單；順序即同分時的優先序。"""
    makers = [
        lambda: _head_shoulders(df, pv, True), lambda: _head_shoulders(df, pv, False),
        lambda: _double_triple(df, pv, True), lambda: _double_triple(df, pv, False),
        lambda: _converging(df, pv, vol_reliable),
        lambda: _box_range(df), lambda: _v_reversal(df), lambda: _v_top(df),
        lambda: _wide_box(df), lambda: _gap_kind(df),
        lambda: _spring_break(df, bull=True, vol_reliable=vol_reliable, disposition=disposition, emerging_lots=emerging_lots),
        lambda: _spring_break(df, bull=False, vol_reliable=vol_reliable, disposition=disposition, emerging_lots=emerging_lots),
        lambda: _rounding_top(df, vol_reliable), lambda: _rounding_bottom(df) if vol_reliable else None,
        lambda: _cup_handle(df, pv) if vol_reliable else None, lambda: _flag(df) if vol_reliable else None,
        lambda: _gaps(df), lambda: _diamond_or_broad(df),
        lambda: _compound_hns(df, pv, True), lambda: _compound_hns(df, pv, False),
    ]
    hits: List[ChartPattern] = []
    for fn in makers:
        try:
            cp = fn()
        except (ValueError, IndexError, np.linalg.LinAlgError, TypeError):
            cp = None
        if cp is not None:
            hits.append(cp)
    return hits


def _is_shadow(cp: ChartPattern) -> bool:
    return cp.code in SHADOW_PATTERNS or cp.code not in ENABLED_PATTERNS_V1


def _primary_hit(hits: Sequence[ChartPattern]) -> Optional[ChartPattern]:
    """主型態唯一排序：剔除 shadow 與淘汰列後，已確認優先、其次最近；同分取清單順序在前者。"""
    core = [cp for cp in hits if not _is_shadow(cp) and cp.phase != "rejected"]
    return max(core, key=lambda p: (p.confirmed, p.last_idx)) if core else None


def scan_patterns_v1(df: pd.DataFrame, vol_reliable: bool = True, disposition: bool = False, emerging_lots: Optional[float] = None) -> Dict[str, Any]:
    """核心與 shadow 一起掃。shadow 進刪去表，不進 primary。"""
    empty = {"primary": None, "alternatives": [], "elim_rows": [], "near_miss": [], "vol_tag": None, "failed": False, "post_break": False}
    if df is None or len(df) < 40:
        return empty
    pv, _ = _pv(df)
    hits = _collect_hits(df, pv, vol_reliable, disposition, emerging_lots)
    rows = []
    core = []
    near = []
    for cp in hits:
        shadow = _is_shadow(cp)
        rejected = cp.phase == "rejected"
        why = TRIANGLE_REJECT if cp.code in TRIANGLE_NAMES else "深度超上限"
        reasons = ["shadow_only"] if shadow else ([why] if rejected else [])
        rows.append(_elim_row(cp, eligible=not shadow and not rejected, reasons=reasons))
        if shadow or rejected:
            if cp.phase == "rejected" and not near:
                near.append({"code": cp.code, "miss": 1, "reason": why})
            continue
        core.append(cp)
    primary = None
    alts = []
    primary_code = None
    best = _primary_hit(hits)
    if best is not None:
        primary_code = best.code
        primary = _elim_row(best, eligible=True)
        alts = [_elim_row(p, eligible=True) for p in core if p is not best][:2]
    for row in rows:
        reasons = list(row.get("reject_reasons") or [])
        if not row.get("price_confirmed") and "unconfirmed" not in reasons:
            reasons.append("unconfirmed")
        if row.get("vol_confirmed") is False and "volume" not in reasons:
            reasons.append("volume")
        if not row.get("position_ok") and "position" not in reasons:
            reasons.append("position")
        if row.get("code") != primary_code and "not_primary" not in reasons:
            reasons.append("not_primary")
        if not reasons:
            reasons.append("primary")
        row["reject_reasons"] = reasons
    if primary is not None and (primary.get("tier") == "shadow_only" or primary.get("code") in SHADOW_PATTERNS):
        primary = None
    if primary is not None:
        primary["reject_reasons"] = next((list(r["reject_reasons"]) for r in rows if r.get("code") == primary.get("code")), ["primary"])
    for alt in alts:
        alt["reject_reasons"] = next((list(r["reject_reasons"]) for r in rows if r.get("code") == alt.get("code")), ["not_primary"])
    vol_tag = None
    if len(df) >= 6:
        vol = df["volume"].astype(float)
        if float(vol.iloc[-5:-1].mean() or 0) > float(vol.iloc[-15:-5].mean() or 1) * 1.8 and float(df["close"].iloc[-1]) < float(df["close"].iloc[-5]):
            vol_tag = "POST_SURGE_DIGEST"
    return {
        "primary": primary,
        "alternatives": alts,
        "elim_rows": rows,
        "near_miss": near[:1],
        "vol_tag": vol_tag,
        "failed": False,
        "post_break": False,
    }


def detect_chart_pattern(df: pd.DataFrame, vol_reliable: bool = True) -> Optional[ChartPattern]:
    """回 scan_patterns_v1 主型態的完整物件；沒有主型態回 None（交給第四層黃金比例箱型）。

    vol_reliable=False（處置分盤中）：量縮是撮合制度造成，旗型／杯柄／圓弧底這類以量縮為要件的型態不判。
    """
    if df is None or len(df) < 40:
        return None
    pv, _ = _pv(df)
    best = _primary_hit(_collect_hits(df, pv, vol_reliable))
    if best is None:
        return None
    first = min((int(p[0]) for p in best.points), default=10**9)
    best.context = [(int(i), float(y), str(k)) for i, y, k in pv if int(i) < first][-6:]
    return best
