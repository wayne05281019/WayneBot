"""查股下行／高檔回檔觀察臉。

使用者常查股、不報持股：把「該小心＋高檔／回檔帶」做進查股顯眼處。
只認：作者公開如何賣、官方隔夜／費半／台指電子夜、卡片既有獲利％與高低標。
不准發明「幾天內下跌機率 XX%」或未過閘「最多漲到 X」。
黃回測 §14b 才練浪頂耗盡→回檔／反彈帶；過閘前話筒只用已驗證規則＋事實帶。
§11 全過後必須升級本模組／持股／大盤提醒力道（huang_master_consolidate §14b）；不准學完仍弱提醒。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("WayneBot.LookupRiskFace")


def _f(*vals: Any) -> Optional[float]:
    for v in vals:
        try:
            if v is None or v == "":
                continue
            return float(v)
        except (TypeError, ValueError):
            continue
    return None


def _env_bits(db_path: str) -> Dict[str, Any]:
    """隔夜＋夜盤官方片段。缺就空。"""
    out: Dict[str, Any] = {
        "regime": "unknown",
        "sox_pct": None,
        "sox_chg": None,
        "dji_pct": None,
        "dji_chg": None,
        "spx_pct": None,
        "spx_chg": None,
        "ixic_pct": None,
        "ixic_chg": None,
        "vix": None,
        "worst_pct": None,
        "worst_chg": None,
        "worst_name": "",
        "alert": False,
        "night_line": "",
        "label": "",
    }
    us: Dict[str, Any] = {}
    try:
        from us_overnight import (
            classify_us_regime,
            effective_sox_pct,
            index_worst_pct,
            load_us_overnight,
            refresh_us_for_market_page,
            regime_face_label,
            should_alert_us_drop,
        )
        from taiwan_market import resolve_market_as_of

        as_of = resolve_market_as_of(db_path, None)
        # 與大盤頁同一刷新：不准只吃過期 us_overnight 列把費半方向寫反
        us = {}
        if as_of:
            try:
                us = refresh_us_for_market_page(db_path, as_of) or {}
            except Exception:
                us = {}
            if us.get("_press_miss") or us.get("_fallback") or not us.get("ok"):
                cached = load_us_overnight(db_path, as_of) or {}
                if cached:
                    us = cached
        if us and not us.get("_press_miss"):
            regime = str(us.get("regime") or classify_us_regime(us) or "unknown")
            out["regime"] = regime
            out["sox_pct"] = effective_sox_pct(us)
            out["sox_chg"] = _f(us.get("sox_chg"))
            out["dji_pct"] = _f(us.get("dji_pct"))
            out["dji_chg"] = _f(us.get("dji_chg"))
            out["spx_pct"] = _f(us.get("spx_pct"))
            out["spx_chg"] = _f(us.get("spx_chg"))
            out["ixic_pct"] = _f(us.get("ixic_pct"))
            out["ixic_chg"] = _f(us.get("ixic_chg"))
            out["vix"] = _f(us.get("vix"), us.get("vix_px"))
            out["worst_pct"] = index_worst_pct(us)
            out["worst_name"] = _worst_cash_name(us)
            wname = out["worst_name"]
            if wname == "道瓊":
                out["worst_chg"] = out["dji_chg"]
            elif wname == "標普":
                out["worst_chg"] = out["spx_chg"]
            elif wname == "那指":
                out["worst_chg"] = out["ixic_chg"]
            out["alert"] = bool(should_alert_us_drop(us))
            out["label"] = str(regime_face_label(us) or "")
    except Exception:
        logger.debug("查股風險臉美股略過", exc_info=True)
    try:
        from taiwan_market import format_sox_tx_te_night_oneline

        out["night_line"] = (
            format_sox_tx_te_night_oneline(db_path, us_snap=us or None) or ""
        ).strip()
    except Exception:
        logger.debug("查股風險臉夜盤一句略過", exc_info=True)
    return out


def _worst_cash_name(us: Dict[str, Any]) -> str:
    """現金三大最弱那根的中文名；缺就空。"""
    legs = (
        ("道瓊", _f(us.get("dji_pct"))),
        ("標普", _f(us.get("spx_pct"))),
        ("那指", _f(us.get("ixic_pct"))),
    )
    named = [(n, p) for n, p in legs if p is not None]
    if not named:
        return ""
    return min(named, key=lambda x: x[1])[0]


def _move_bit(name: str, pct: Optional[float], chg: Optional[float] = None) -> str:
    """％＋點（有點才括號）；缺％不上。"""
    if pct is None:
        return ""
    bit = f"{name}{pct:+.2f}%"
    if chg is not None:
        bit += f"（{chg:+.0f}點）" if abs(chg) >= 10 else f"（{chg:+.2f}點）"
    return bit


def env_regime_driver_bits(env: Dict[str, Any]) -> List[str]:
    """環境列要用「驅動偏空／逆風」的真漲跌幅＋點數，不准只掛溫和費半假裝對得上。

    指數真弱→最弱美指；僅 VIX 過閘→先寫 VIX；費半一律現金方向（可正可負）。
    費半大漲不能解釋「偏空」——標籤另由 regime_face_label 對齊。
    """
    bits: List[str] = []
    worst = _f(env.get("worst_pct"))
    wchg = _f(env.get("worst_chg"))
    wname = str(env.get("worst_name") or "").strip() or "美指最弱"
    vix = _f(env.get("vix"))
    regime = str(env.get("regime") or "")
    # caution＝VIX≥18；risk_off＝VIX≥25（與 classify_us_regime 對齊）
    vix_gate = vix is not None and (
        (regime == "risk_off" and vix >= 25)
        or (regime == "caution" and vix >= 18)
        or (regime not in ("ok", "unknown") and vix >= 18)
        or bool(env.get("alert") and vix >= 18)
    )
    if worst is not None and worst < 0:
        bits.append(_move_bit(wname, worst, wchg))
    if vix_gate:
        bits.append(f"VIX {vix:.1f}")
    elif worst is not None:
        # 指數未弱仍寫最弱腳（含正％＋點），避免只剩費半對不上標籤
        bits.append(_move_bit(wname, worst, wchg))
    sox = _f(env.get("sox_pct"))
    if sox is not None:
        bits.append(_move_bit("費半", sox, _f(env.get("sox_chg"))))
    return bits


def _card_px(card: Dict[str, Any]) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """現價／當日高／近窗參考高（有才回）。"""
    close = _f(card.get("close"), card.get("last_close"), card.get("price"))
    high = _f(card.get("high"), card.get("day_high"))
    ref_hi = _f(
        card.get("hold_prior_new_high"),
        card.get("cal60_high"),
        card.get("hi20"),
        card.get("high_20"),
    )
    return close, high, ref_hi


def high_zone_observe_bits(card: Dict[str, Any]) -> List[str]:
    """高檔／回檔觀察事實句（非預測頂價）。"""
    bits: List[str] = []
    close, day_hi, ref_hi = _card_px(card)
    gain = _f(card.get("gain_pct"), card.get("profit_pct"), card.get("profit"))
    hl = str(card.get("hl") or card.get("hl_tag") or "").strip()
    streak = card.get("k20_high_streak")
    try:
        streak_n = int(streak) if streak is not None else 0
    except (TypeError, ValueError):
        streak_n = 0

    if gain is not None:
        if gain >= 25:
            bits.append(f"相對60低已＋{gain:.1f}%（高檔浮盈區・回檔風險升高）")
        elif gain >= 15:
            bits.append(f"相對60低已＋{gain:.1f}%（進入常見給回觀察區）")
        elif gain >= 10:
            bits.append(f"相對60低＋{gain:.1f}%（開始留意高檔節奏）")

    if "20高" in hl or "K20高" in hl or streak_n >= 1:
        bit = "貼近／觸及20日高"
        if streak_n >= 1:
            bit += f"連{streak_n}日"
        bit += "＝作者如何賣觀察窗"
        bits.append(bit)

    if close is not None and ref_hi is not None and ref_hi > 0:
        dist = (ref_hi - close) / ref_hi * 100.0
        if dist <= 3.0:
            bits.append(f"距近窗高{ref_hi:.2f}剩{dist:.1f}%（靠近前高／耗盡觀察）")
        elif dist <= 8.0:
            bits.append(f"距近窗高{ref_hi:.2f}約{dist:.1f}%（回檔／續攻分歧帶）")

    if close is not None and day_hi is not None and day_hi > 0 and close < day_hi:
        give = (day_hi - close) / day_hi * 100.0
        if give >= 1.5:
            bits.append(f"今日高{day_hi:.2f}→現{close:.2f}已回{give:.1f}%（當日給回）")

    st = str(card.get("hold_prior_state") or "").strip()
    if st == "broke":
        bits.append("前波低點線已破（持有風險升高・非買訊）")
    elif st:
        bits.append(f"前波狀態{st}")

    stance = str(card.get("stance") or "").strip()
    if stance and ("別追" in stance or "漲多" in stance or "熱度" in stance):
        bits.append(stance)
    return bits


def lookup_risk_level(card: Optional[Dict[str, Any]], env: Optional[Dict[str, Any]] = None) -> str:
    """silent｜observe｜watch｜alert。"""
    card = card or {}
    env = env or {}
    act = str(card.get("sell_action") or "").strip()
    if act in ("直接減碼", "準備減碼"):
        return "alert"
    if env.get("alert") or str(env.get("regime") or "") == "risk_off":
        return "alert"
    if str(env.get("regime") or "") == "caution":
        return "watch"
    sox = _f(env.get("sox_pct"))
    if sox is not None and sox <= -1.2:
        return "watch"
    gain = _f(card.get("gain_pct"), card.get("profit_pct"), card.get("profit"))
    hl = str(card.get("hl") or card.get("hl_tag") or "")
    if gain is not None and gain >= 20:
        return "watch"
    if "20高" in hl or "K20高" in hl:
        return "watch"
    kind = str(card.get("stance_kind") or "")
    if kind == "avoid":
        return "watch"
    if high_zone_observe_bits(card):
        return "observe"
    return "silent"


def build_lookup_risk_html(
    db_path: str,
    card: Optional[Dict[str, Any]],
    *,
    code: str = "",
) -> str:
    """查股第一則顯眼提醒。silent 回空；有料才出。不是買訊、不是機率％。"""
    from tg_layout import html_escape

    if not card or card.get("error"):
        return ""
    try:
        from sell_discipline import attach_sell, sell_note_short

        if not str(card.get("sell_action") or "").strip():
            attach_sell(card)
    except Exception:
        pass

    env = _env_bits(db_path)
    level = lookup_risk_level(card, env)
    if level == "silent":
        return ""

    # 中等密度・結論置頂（2026-12-02 使用者點頭）
    titles = {
        "alert": "出場／下行",
        "watch": "小心＋高檔",
        "observe": "高檔／回檔",
    }
    title = titles.get(level, "小心")
    sid = str(code or card.get("stock_id") or card.get("stock_code") or "").strip()
    stance = str(card.get("stance") or "").strip()
    tip = ""
    if stance and ("別追" in stance or "漲多" in stance):
        tip = "　今天別追"
    head = f"<b>⚠ {html_escape(title)}</b>"
    if sid:
        head += f"　<code>{html_escape(sid)}</code>"
    head += f"{html_escape(tip)}（非買訊）"
    lines: List[str] = [head]

    act = str(card.get("sell_action") or "").strip()
    note = ""
    try:
        from sell_discipline import sell_note_short

        note = str(sell_note_short(card) or "").strip()
    except Exception:
        note = ""
    if act:
        lines.append(
            f"<b>出場</b>　{html_escape(act)}"
            + (f"　{html_escape(note)}" if note else "")
        )

    zone = high_zone_observe_bits(card)
    if zone:
        # 先降風險：事實帶壓成一行｜分隔，不准長前言
        compact = "｜".join(z.replace("（", "（") for z in zone[:4])
        lines.append(f"先降風險：{html_escape(compact)}")

    regime = str(env.get("regime") or "unknown")
    if regime in ("risk_off", "caution") or env.get("alert"):
        lab = str(env.get("label") or "")
        bit = lab or ("大盤逆風" if regime == "risk_off" else "隔夜偏空")
        drivers = env_regime_driver_bits(env)
        if drivers:
            bit = f"{bit}　{'　'.join(drivers)}"
        lines.append(f"<b>環境</b>　{html_escape(bit)}")

    night = str(env.get("night_line") or "").strip()
    if night:
        # 夜盤一句已含標籤；過長就保留原句
        lines.append(html_escape(night))

    if regime in ("risk_off", "caution") or env.get("alert") or zone:
        lines.append("覆巢之下：好股票也先降風險。")
    lines.append("（事實觀察；未過閘不報假頂價／假跌幾％）")

    return "\n".join(lines)


def market_risk_head_line(db_path: str, *, us_snap: Optional[Dict[str, Any]] = None) -> str:
    """大盤頁頭加強：逆風／大跌才出；平常空。"""
    try:
        from us_overnight import (
            effective_sox_pct,
            load_us_overnight,
            regime_face_label,
            should_alert_us_drop,
        )
        from taiwan_market import resolve_market_as_of

        us = us_snap if isinstance(us_snap, dict) else None
        if not us:
            as_of = resolve_market_as_of(db_path, None)
            us = load_us_overnight(db_path, as_of) or {}
        if not us or not should_alert_us_drop(us):
            return ""
        lab = regime_face_label(us) or "大盤逆風"
        sox = effective_sox_pct(us)
        bit = lab
        if sox is not None:
            bit = f"{lab}　費半{float(sox):+.2f}%"
        return f"⚠下行環境　{bit}　有持股先想減風險（非買訊）"
    except Exception:
        logger.debug("大盤風險頭略過", exc_info=True)
        return ""
