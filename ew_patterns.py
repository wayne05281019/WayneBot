"""艾略特波浪全型態庫：只吃轉折點陣列 [(idx, price), ...]（高低交錯），不碰繪圖、不產生買訊。

推動／驅動浪：延長浪、失敗第五浪、引導楔形、終結楔形。
修正浪：單／雙重／三重鋸齒、標準／擴散／奔走平台、五種三角（對稱／上升／下降／屏障／擴散）、
雙重三／三重三複合橫盤。三角只准出現在浪 4、B 浪、X 浪，浪 2 一律不認三角。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from elliott_wave_engine import fmt_px

Pt = Tuple[int, float]


@dataclass
class CorrectionInfo:
    code: str
    name: str
    detail: str
    thrust_target: Optional[float] = None
    in_progress: bool = False


@dataclass
class DiagonalInfo:
    kind: str  # LEADING / ENDING
    name: str
    detail: str
    overlap: bool


def _legs(pts: Sequence[Pt]) -> List[float]:
    return [abs(pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1)]


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def detect_extension(pts: Sequence[Pt]) -> Optional[str]:
    """(0)…(3) 或 (0)…(5)：某推動浪 ≥ 其他推動浪 1.618 倍 → 延長浪（內部可拆成 9 浪）。"""
    if len(pts) < 4:
        return None
    lg = _legs(pts)
    imp = {1: lg[0], 3: lg[2]}
    if len(pts) >= 6:
        imp[5] = lg[4]
    for k, v in imp.items():
        others = [x for j, x in imp.items() if j != k]
        if others and all(v >= 1.618 * o for o in others if o > 0):
            ratio = v / max(others)
            return f"第{k}浪延長（為其他推動浪最長者 {ratio:.2f} 倍，內部可拆 9 浪結構）"
    return None


def detect_truncation(pts: Sequence[Pt], bull: bool = True) -> bool:
    """(0)…(5)：第 5 浪未過第 3 浪極值即反轉 ＝ 失敗第五浪。"""
    if len(pts) < 6:
        return False
    p3, p5 = pts[3][1], pts[5][1]
    return p5 < p3 if bull else p5 > p3


def _slope(a: Pt, b: Pt) -> float:
    return (b[1] - a[1]) / max(b[0] - a[0], 1)


def detect_diagonal(pts: Sequence[Pt], bull: bool = True, after_trend: bool = False) -> Optional[DiagonalInfo]:
    """六點 (0)…(5) 楔形：3 越 1、5 越 3、浪 4 與浪 1 重疊、浪幅遞減、兩軌收斂。

    after_trend＝前段已有同向大段走勢 → 終結楔形；否則（起轉第一段）→ 引導楔形。
    """
    if len(pts) != 6:
        return None
    s = 1.0 if bull else -1.0
    p = [s * v for _, v in pts]
    if not (p[1] > p[0] and p[0] < p[2] < p[1] and p[3] > p[1] and p[2] < p[4] < p[3] and p[5] > p[3]):
        return None
    overlap = p[4] < p[1]
    if not overlap:
        return None
    w1, w3, w5 = p[1] - p[0], p[3] - p[2], p[5] - p[4]
    if not (w3 < w1 and w5 < w3):
        return None
    up = _slope(pts[1], pts[3]) * s
    lo = _slope(pts[2], pts[4]) * s
    if not up < lo:
        return None
    if after_trend:
        return DiagonalInfo(
            "ENDING", "終結楔形（3-3-3-3-3）",
            f"浪4與浪1重疊、浪幅 {fmt_px(w1)}→{fmt_px(w3)}→{fmt_px(w5)} 遞減；趨勢竭盡、嚴防劇烈反轉回楔形起點 {fmt_px(pts[0][1])}",
            True,
        )
    return DiagonalInfo(
        "LEADING", "引導楔形（5-3-5-3-5 或 3-3-3-3-3）",
        f"起轉第一段允許浪4與浪1重疊（豁免一般重疊鐵律）；浪幅 {fmt_px(w1)}→{fmt_px(w3)}→{fmt_px(w5)} 收斂",
        True,
    )


def _flat_or_zigzag(pts: Sequence[Pt]) -> CorrectionInfo:
    a, b, c = _legs(pts)[:3]
    r = b / a if a > 0 else 0.0
    cr = c / a if a > 0 else 0.0
    down = pts[1][1] < pts[0][1]
    beyond_a = (pts[3][1] < pts[1][1]) if down else (pts[3][1] > pts[1][1])
    if r < 0.9:
        return CorrectionInfo(
            "ZIGZAG", "單鋸齒（5-3-5）", f"B 回撤 A {_pct(r)}（<90%），C 為 A 的 {cr:.2f} 倍"
        )
    if r <= 1.05:
        return CorrectionInfo(
            "FLAT_REGULAR", "標準平台（3-3-5）",
            f"B 回撤 A {_pct(r)}（90%～105%），C 為 A 的 {cr:.2f} 倍、落點貼近 A 浪終點",
        )
    if beyond_a:
        tag = "" if (r <= 1.382 and 1.0 <= cr <= 1.618) else "（比例超出標準帶，僅結構相符）"
        return CorrectionInfo(
            "FLAT_EXPANDED", "擴散平台（3-3-5）",
            f"B 穿過 A 起點（回撤 {_pct(r)}），C 破 A 浪終點、為 A 的 {cr:.2f} 倍{tag}",
        )
    return CorrectionInfo(
        "FLAT_RUNNING", "奔走平台（3-3-5）",
        f"B 穿過 A 起點（回撤 {_pct(r)}），C 未破 A 浪終點即止步（{cr:.2f} 倍）→ 主趨勢極強",
    )


def _triangle(pts: Sequence[Pt]) -> Optional[CorrectionInfo]:
    """五段 A-B-C-D-E（或四段進行中）：A-C-E 一側、B-D 另一側；收斂或擴散。"""
    lg = _legs(pts)
    if len(lg) < 4:
        return None
    contracting = all(lg[i] < lg[i - 1] * 1.02 for i in range(1, len(lg)))
    expanding = all(lg[i] > lg[i - 1] * 0.98 for i in range(1, len(lg)))
    if not (contracting or expanding):
        return None
    ace = [pts[i] for i in range(1, len(pts), 2)]
    bd = [pts[i] for i in range(2, len(pts), 2)]
    if len(ace) < 2 or len(bd) < 2:
        return None
    mid = abs(pts[0][1]) or 1.0
    k_ace = _slope(ace[0], ace[-1]) / mid
    k_bd = _slope(bd[0], bd[-1]) / mid
    flat = 0.0015
    down_first = pts[1][1] < pts[0][1]
    hi_k, lo_k = (k_bd, k_ace) if down_first else (k_ace, k_bd)
    width = lg[0]
    if expanding and not contracting:
        code, name = "TRI_EXPANDING", "擴散三角（喇叭型）"
    elif abs(k_bd) <= flat:
        code, name = "TRI_BARRIER", "屏障三角（B-D 水平邊）"
    elif abs(hi_k) <= flat and lo_k > 0:
        code, name = "TRI_ASC", "上升收斂三角"
    elif abs(lo_k) <= flat and hi_k < 0:
        code, name = "TRI_DESC", "下降收斂三角"
    elif hi_k < 0 < lo_k:
        code, name = "TRI_SYM", "對稱收斂三角"
    else:
        return None
    done = len(lg) >= 5
    end = pts[-1][1] if done else None
    tgt = None
    if end is not None:
        tgt = end + width if down_first else end - width
    seg = "A-B-C-D-E" if done else "A-B-C-D（待 E）"
    det = f"{seg}，三角最寬處 {fmt_px(width)}"
    if tgt is not None:
        det += f"；E 浪結束後噴出目標 {fmt_px(tgt)}（E 終點 ± 最寬處）"
    return CorrectionInfo(code, f"{name}（3-3-3-3-3）", det, tgt, not done)


def classify_correction(pts: Sequence[Pt], position: str = "4") -> CorrectionInfo:
    """修正浪內部結構。pts＝修正起點起算的高低交錯轉折；position＝所在浪位（2／4／B／X／prior）。"""
    n_leg = len(pts) - 1
    if n_leg <= 0:
        return CorrectionInfo("NONE", "未成段", "轉折不足")
    if n_leg == 1:
        return CorrectionInfo("SINGLE", "單段折返（A 浪進行中）", "僅一段，尚無法分型", in_progress=True)
    if n_leg == 2:
        a, b = _legs(pts)
        r = b / a if a > 0 else 0.0
        hint = "平台雛形" if r >= 0.9 else "鋸齒雛形"
        return CorrectionInfo("AB", f"A-B 完成（C 浪進行中・{hint}）", f"B 回撤 A {_pct(r)}", in_progress=True)
    tri_ok = position not in ("2",)
    if n_leg in (4, 5):
        tri = _triangle(pts)
        if tri is not None:
            if tri_ok:
                return tri
            return CorrectionInfo(
                "COMBO_SIDEWAYS", "複合橫盤（浪2不認三角）", f"{n_leg} 段收斂橫盤，但三角不准出現在浪2", in_progress=n_leg == 4
            )
    if n_leg == 3:
        return _flat_or_zigzag(pts)
    if n_leg == 4:
        return CorrectionInfo(
            "COMBO_X", "A-B-C 後 X 浪（複合修正進行中）", "第一組三段已走完，X 浪連接中", in_progress=True
        )
    if n_leg == 7:
        w = _flat_or_zigzag(pts[:4])
        y = _flat_or_zigzag(pts[4:])
        down = pts[1][1] < pts[0][1]
        progress = (pts[7][1] < pts[3][1]) if down else (pts[7][1] > pts[3][1])
        if w.code == "ZIGZAG" and y.code == "ZIGZAG" and progress:
            return CorrectionInfo("DOUBLE_ZIGZAG", "雙重鋸齒（W-X-Y）", f"W：{w.name}；Y：{y.name}；Y 越過 W 終點")
        return CorrectionInfo("DOUBLE_THREE", "雙重三（W-X-Y 複合橫盤）", f"W：{w.name}；Y：{y.name}")
    if n_leg == 11:
        parts = [_flat_or_zigzag(pts[i : i + 4]) for i in (0, 4, 8)]
        if all(p.code == "ZIGZAG" for p in parts):
            return CorrectionInfo("TRIPLE_ZIGZAG", "三重鋸齒（W-X-Y-X-Z）", "三組鋸齒以兩個 X 浪串接")
        return CorrectionInfo("TRIPLE_THREE", "三重三（W-X-Y-X-Z 複合橫盤）", "平台／鋸齒／三角以兩個 X 浪串接")
    return CorrectionInfo("COMBO", f"複合修正（{n_leg} 段）", "段數不屬標準型，以複合修正看待")


def is_bear_five(pts: Sequence[Pt]) -> bool:
    """高起六點 (0)…(5) 是否符合空頭推動：3 破 1、5 破 3、4 不回到 1、3 非最短。"""
    if len(pts) != 6:
        return False
    p = [-v for _, v in pts]
    if not (p[1] > p[0] and p[2] < p[1] and p[3] > p[1] and p[4] < p[3] and p[4] > p[1] and p[5] > p[3]):
        return False
    w1, w3, w5 = p[1] - p[0], p[3] - p[2], p[5] - p[4]
    return w3 >= min(w1, w5)
