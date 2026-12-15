"""產業說明圖卡：深底、大字、產業鏈小框、同鏈比價表。話筒文字氣泡太擠時改送這張。"""
from __future__ import annotations

import os
from typing import Any, Dict, List

from industry_brief import (
    attach_fine_industry,
    chain_flow_overlay,
    flow_story_lines,
    format_bijia_cells,
    format_month_zh,
    industry_card_spec,
    industry_snapshot,
    peer_note_line,
    _vs_peer,
)
from industry_fine import chip_color, peer_chip_tags

try:
    from config import get_charts_dir, get_db_path
except Exception:
    def get_db_path():
        return "data/wayne_market.db"

    def get_charts_dir():
        return os.path.join("data", "charts")


def _card_font(size: int, *, bold: bool = False):
    """與高低卡／介紹卡同一套 NotoSansTC 字重；不准落到 load_default。"""
    from PIL import ImageFont

    from wayne_navigator import _WEIGHT_BOLD, _WEIGHT_TEXT, _weight_font_path

    path = _weight_font_path(_WEIGHT_BOLD if bold else _WEIGHT_TEXT)
    if path:
        return ImageFont.truetype(path, size)
    # 備援仍吃系統 Noto CJK，不准 Pillow 點陣預設字
    for cand in (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    ):
        try:
            return ImageFont.truetype(cand, size, index=0)
        except Exception:
            continue
    raise RuntimeError("產業卡缺少 NotoSansTC／NotoSansCJK 字型")


def _blend(a, b, t: float):
    t = 0.0 if t < 0 else 1.0 if t > 1 else t
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def _lighten(rgb, amt: float = 0.18):
    return _blend(rgb, (255, 255, 255), amt)


def _darken(rgb, amt: float = 0.18):
    return _blend(rgb, (0, 0, 0), amt)


def _ink_box(font, text: str):
    bbox = font.getbbox(str(text or ""))
    return bbox[0], bbox[1], bbox[2], bbox[3]


def centered_text_xy(font, text: str, box) -> tuple:
    """ImageDraw.text 原點：讓真實墨水框的中心對上 box 幾何中心。"""
    x0, y0, x1, y1 = box
    l, t, r, b = _ink_box(font, text)
    tw, th = r - l, b - t
    return x0 + (x1 - x0 - tw) / 2.0 - l, y0 + (y1 - y0 - th) / 2.0 - t


def _chip_wh(font, tag: str, *, pad_x: int = None, height: int = 46) -> tuple:
    l, _t, r, _b = _ink_box(font, tag)
    if pad_x is None:
        pad_x = max(18, int(round(height * 18 / 46.0)))
    return int(round((r - l) + pad_x * 2)), height


def _chips_one_row_w(tags: List[str], font, *, height: int, gap: int = 12) -> float:
    if not tags:
        return 0.0
    total = 0.0
    for i, tag in enumerate(tags):
        w, _h = _chip_wh(font, tag, height=height)
        total += w + (gap if i else 0)
    return total


def pick_chip_font(tags: List[str], avail: float, *, base_size: int = 26, base_h: int = 48):
    """標籤太長就縮字，盡量同一列。看得清楚就好，不要下一行只剩一顆短標。"""
    tags = [str(t) for t in (tags or []) if str(t)]
    min_size = max(10, int(round(base_size * 18 / 26.0)))
    step = max(1, int(round(2 * base_size / 26.0)))
    gap = max(4, int(round(12 * base_h / 48.0)))
    floor_h = max(int(round(base_h * 32 / 48.0)), 1)
    if not tags:
        return _card_font(base_size, bold=True), base_h, 1
    for size in range(int(base_size), min_size - 1, -step):
        font = _card_font(size, bold=True)
        h = max(floor_h, int(round(base_h * size / float(base_size))))
        if _chips_one_row_w(tags, font, height=h, gap=gap) <= float(avail) + 0.5:
            return font, h, 1
    return (
        _card_font(min_size, bold=True),
        max(floor_h, int(round(base_h * min_size / float(base_size)))),
        0,
    )


def draw_fine_chip(im, box, text: str, bg, bd, fg, font) -> None:
    """膠囊小框：外光＋陰影＋垂直漸層＋內高光，文字用 mm 錨點上下左右居中。"""
    from PIL import Image, ImageChops, ImageDraw, ImageFilter

    x0, y0, x1, y1 = (int(round(v)) for v in box)
    w, h = max(8, x1 - x0), max(8, y1 - y0)
    rad = h / 2.0
    pad = 10
    layer = Image.new("RGBA", (w + pad * 2, h + pad * 2), (0, 0, 0, 0))

    glow = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    ImageDraw.Draw(glow).rounded_rectangle(
        (pad - 2, pad - 1, pad + w + 2, pad + h + 3),
        radius=rad + 2,
        fill=bd + (70,),
    )
    layer.alpha_composite(glow.filter(ImageFilter.GaussianBlur(3.0)))

    sh = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle(
        (pad, pad + 4, pad + w, pad + h + 4),
        radius=rad,
        fill=(0, 0, 0, 140),
    )
    layer.alpha_composite(sh.filter(ImageFilter.GaussianBlur(2.4)))

    body = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    bd_draw = ImageDraw.Draw(body)
    for yy in range(h):
        t = yy / max(h - 1, 1)
        col = _blend(_lighten(bg, 0.38), _darken(bg, 0.22), t) + (255,)
        bd_draw.line([(pad, pad + yy), (pad + w - 1, pad + yy)], fill=col)
    mask = Image.new("L", layer.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (pad, pad, pad + w, pad + h), radius=rad, fill=255
    )
    body.putalpha(mask)
    layer.alpha_composite(body)

    gloss = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    gh = max(8, int(h * 0.42))
    ImageDraw.Draw(gloss).rounded_rectangle(
        (pad + 2, pad + 2, pad + w - 2, pad + gh),
        radius=max(4, rad - 4),
        fill=(255, 255, 255, 22),
    )
    r, g, b, a = gloss.split()
    gloss = Image.merge("RGBA", (r, g, b, ImageChops.multiply(a, mask)))
    layer.alpha_composite(gloss)

    ink = ImageDraw.Draw(layer)
    inner = (pad, pad, pad + w, pad + h)
    ink.rounded_rectangle(inner, radius=rad, outline=_lighten(bd, 0.12) + (255,), width=2)
    ink.rounded_rectangle(
        (pad + 2, pad + 2, pad + w - 2, pad + h - 2),
        radius=max(2, rad - 2),
        outline=(255, 255, 255, 55),
        width=1,
    )
    cx = pad + w / 2.0
    cy = pad + h / 2.0 + 2  # CJK 視覺中心略低於 em 盒中線
    ink.text((cx, cy), text, font=font, fill=fg + (255,), anchor="mm")

    dest = (x0 - pad, y0 - pad)
    if im.mode != "RGBA":
        rgba = im.convert("RGBA")
        rgba.alpha_composite(layer, dest)
        im.paste(rgba.convert(im.mode))
    else:
        im.alpha_composite(layer, dest)


def _wrap_px(text: str, font, max_w: float) -> List[str]:
    raw = str(text or "")
    if not raw:
        return [""]
    out: List[str] = []
    cur = ""
    for ch in raw:
        trial = cur + ch
        if font.getlength(trial) <= max_w:
            cur = trial
        else:
            if cur:
                out.append(cur)
            cur = ch
    if cur:
        out.append(cur)
    k = 0
    while k < len(out):
        cur = out[k]
        starts_punct = bool(cur) and cur[0] in "。、；：），,．"
        orphan = bool(cur.strip()) and (len(cur.strip()) <= 2 or starts_punct)
        if orphan and k > 0:
            joined = out[k - 1] + cur
            if font.getlength(joined) <= max_w or starts_punct:
                out[k - 1] = joined
                out.pop(k)
                k = max(0, k - 1)
                continue
            if len(out[k - 1]) >= 2:
                out[k] = out[k - 1][-1] + cur
                out[k - 1] = out[k - 1][:-1]
        k += 1
    # 下一行只剩一到兩個字＝浪費。能從上一行借就借到至少三字。
    while len(out) >= 2:
        last = out[-1].strip()
        prev = out[-2]
        if len(last) >= 3 or len(prev) <= 3:
            break
        out[-1] = prev[-1] + out[-1]
        out[-2] = prev[:-1]
    return out or [""]


_LISTING_WORDS = ("上市", "上櫃", "興櫃")

# 1080 是排版底圖；×2 用原像素畫字，送相簿再拉到 Telegram 寬+高上限。
INDUSTRY_BASE_W = 1080
INDUSTRY_PX_SCALE = 3


def name_listing_layout(font, names, *, avail: float = None) -> dict:
    """名稱欄＝最長股名的格數×本表最寬字；上市／上櫃／興櫃固定兩格，左緣同一條線。"""
    names = [str(n or "") for n in names]
    n_chars = max((len(n) for n in names), default=0)

    def _cell(f) -> float:
        chars = set("　國銀華系統傳動所羅門精銳上下櫃興")
        for n in names:
            chars.update(n)
        widths = [float(f.getlength(ch)) for ch in chars if ch]
        space = float(f.getlength("　") or 0)
        return max(widths + [space, 32.0])

    def _metrics(f):
        cell = _cell(f)
        longest = max((float(f.getlength(n)) for n in names), default=0.0)
        name_w = max(cell * n_chars, longest) + cell * 0.7
        listing_w = max(cell * 2.0, max(float(f.getlength(s)) for s in _LISTING_WORDS))
        gap = cell * 0.55
        return cell, name_w, listing_w, gap

    cell, name_w, listing_w, gap = _metrics(font)
    used = font
    ellipsis = False
    if avail is not None and name_w + gap + listing_w > float(avail) + 0.5:
        try:
            start = int(getattr(font, "size", 32) or 32)
        except (TypeError, ValueError):
            start = 32
        picked = None
        min_size = max(12, int(round(start * 22 / 32.0)))
        for size in range(start, min_size - 1, -1):
            f = _card_font(size)
            cell, name_w, listing_w, gap = _metrics(f)
            if name_w + gap + listing_w <= float(avail) + 0.5:
                picked = (f, cell, name_w, listing_w, gap)
                break
        if picked:
            used, cell, name_w, listing_w, gap = picked
        else:
            used = _card_font(min_size)
            cell, name_w, listing_w, gap = _metrics(used)
            name_w = max(0.0, float(avail) - gap - listing_w)
            ellipsis = True
    return {
        "font": used,
        "cell": float(cell),
        "name_chars": int(n_chars),
        "name_w": float(name_w),
        "listing_w": float(listing_w),
        "gap": float(gap),
        "ellipsis": ellipsis,
    }


def left_mid_xy(font, text: str, x: float, y0: float, y1: float) -> tuple:
    """左緣對齊：墨水最左貼 x，垂直置中。不用置中函式，避免短名把上市拉走。"""
    l, t, r, b = _ink_box(font, str(text or ""))
    ty = y0 + ((y1 - y0) - (b - t)) / 2.0 - t
    return x - l, ty


def _concept_star_tags(db_path: str, row: Dict[str, Any]) -> List[str]:
    """同業列只留概念星號。鏈上的「電子上游／LED」不每列再印一次。"""
    out: List[str] = []
    sid = str(row.get("stock_id") or "")
    try:
        from theme_consensus import concepts_for_stock

        for c in concepts_for_stock(db_path, sid)[:2]:
            name = str(c.get("concept_name") or c.get("concept_code") or "").strip()
            if not name:
                continue
            star = name if name.startswith("★") else f"★{name}"
            if star not in out:
                out.append(star)
    except Exception:
        pass
    for raw in list(row.get("extra_tags") or []):
        name = str(raw or "").strip()
        if not name:
            continue
        star = name if name.startswith("★") else f"★{name}"
        if star not in out:
            out.append(star)
    return out


def _overlay_close(snap: Dict[str, Any], close: float, asof: str) -> None:
    """直立卡把這檔收盤對到指定日，倍數跟著同一季 EPS 重算。"""
    bij = snap.get("bijia") or {}
    rows = list(bij.get("rows") or [])
    mine = next((r for r in rows if r.get("is_mine")), None)
    eps = float(mine.get("eps_sum") or 0) if mine else 0.0
    if not mine or eps <= 0:
        return
    mine["close"] = float(close)
    from industry_brief import annualized_quarter_multiple

    my_mult = annualized_quarter_multiple(float(close), eps, 1)
    mine["mult"] = my_mult
    if asof:
        bij["close_date"] = str(asof)
    med = bij.get("mult_med")
    med_s = f"{float(med):.0f}" if med is not None else "—"
    if med is not None and my_mult >= float(med) * 1.08:
        bij["read"] = f"本族群年化本益比（近季×4） {my_mult:.0f}倍　中位 {med_s}　相對貴"
        bij["flag"] = "dear"
        bij["flag_text"] = "已偏貴"
    elif med is not None and my_mult <= float(med) * 0.92:
        bij["read"] = f"本族群年化本益比（近季×4） {my_mult:.0f}倍　中位 {med_s}　相對便宜"
    else:
        bij["read"] = f"本族群年化本益比（近季×4） {my_mult:.0f}倍　中位 {med_s}"


def _flow_lines(snap: Dict[str, Any]) -> List[str]:
    as_of = snap["as_of"]
    try:
        from trading_calendar import format_trading_date_zh

        as_s = format_trading_date_zh(as_of) or (as_of or "—")
    except Exception:
        as_s = f"{as_of[:4]}/{as_of[4:6]}/{as_of[6:]}" if len(str(as_of or "")) == 8 else (as_of or "—")
    try:
        from decision_card_signals import format_produced_clock

        produced = format_produced_clock(
            stock_id=str(snap.get("stock_id") or ""),
            listing=str(snap.get("listing") or ""),
        )
    except Exception:
        produced = ""
    three = int(snap["three_net"] or 0)
    flow_story, streak_line = flow_story_lines(snap)
    overlay = chain_flow_overlay(snap).rstrip("。")
    sign = "+" if three > 0 else ""
    lines = [f"基準日：{as_s}"]
    if produced:
        lines.append(f"產出：{produced}")
    lines.extend(
        [
            f"本族群法人超：{sign}{three:,}張",
            "這是本族群加總，不是這檔成交量",
            overlay or flow_story,
        ]
    )
    extra = str(snap.get("share_line") or "").strip()
    if extra and extra.rstrip("。") not in (overlay or flow_story):
        lines.append(extra.rstrip("。"))
    if streak_line:
        lines.append(streak_line)
    return lines


def _us_anchor_line(theme: str) -> str:
    try:
        from us_sector_anchors import anchor_line

        return anchor_line(theme)
    except Exception:
        return "美股雙錨點：這組報價暫缺"


def _group_chip_contrast(db_path: str, sid: str, theme: str, as_of: str) -> str:
    """個股法人淨額對上本族群。算不出就空字串，不准填假張數。"""
    if not db_path or not sid or not theme:
        return ""
    try:
        import sqlite3

        from industry_fine import TAUGHT_GROUPS

        ids = [str(x) for x in (TAUGHT_GROUPS.get(theme) or ()) if str(x) != str(sid)]
        if not ids:
            return ""
        day = str(as_of or "").replace("-", "")[:8]
        con = sqlite3.connect(db_path, timeout=4)
        try:
            if len(day) == 8:
                own = con.execute(
                    """
                    SELECT COALESCE(foreign_net,0)+COALESCE(trust_net,0)+COALESCE(dealer_net,0)
                    FROM daily_quotes
                    WHERE stock_id=? AND replace(CAST(date AS TEXT),'-','')<=?
                    ORDER BY date DESC LIMIT 10
                    """,
                    (sid, day),
                ).fetchall()
                dates = con.execute(
                    """
                    SELECT replace(CAST(date AS TEXT),'-','')
                    FROM daily_quotes
                    WHERE stock_id=? AND replace(CAST(date AS TEXT),'-','')<=?
                    ORDER BY date DESC LIMIT 6
                    """,
                    (sid, day),
                ).fetchall()
            else:
                own = con.execute(
                    """
                    SELECT COALESCE(foreign_net,0)+COALESCE(trust_net,0)+COALESCE(dealer_net,0)
                    FROM daily_quotes WHERE stock_id=? ORDER BY date DESC LIMIT 10
                    """,
                    (sid,),
                ).fetchall()
                dates = con.execute(
                    """
                    SELECT replace(CAST(date AS TEXT),'-','')
                    FROM daily_quotes WHERE stock_id=? ORDER BY date DESC LIMIT 6
                    """,
                    (sid,),
                ).fetchall()
            if not own:
                return ""
            day_net = float(own[0][0] or 0)
            d10 = sum(float(r[0] or 0) for r in own)
            gsum = 0.0
            g_day = day_net
            sell_run = 0
            qmarks = ",".join("?" * len(ids))
            for i, (d,) in enumerate(dates):
                row = con.execute(
                    f"""
                    SELECT COALESCE(SUM(COALESCE(foreign_net,0)+COALESCE(trust_net,0)+COALESCE(dealer_net,0)),0)
                    FROM daily_quotes
                    WHERE stock_id IN ({qmarks}) AND replace(CAST(date AS TEXT),'-','')=?
                    """,
                    (*ids, d),
                ).fetchone()
                tot = float(row[0] or 0) if row else 0.0
                gsum += tot
                if i == 0:
                    g_day = tot + day_net
                if i == sell_run and tot < 0:
                    sell_run += 1
        finally:
            con.close()
    except Exception:
        return ""
    if day_net > 0 and gsum < 0:
        own_bit = "本股逆勢吸金"
    elif day_net < 0 and gsum > 0:
        own_bit = "本股逆勢失血"
    elif (day_net >= 0) == (gsum >= 0):
        own_bit = "本股與族群同向"
    else:
        own_bit = "本股走勢與族群相反"
    flow = "流出" if gsum < 0 else "流入"
    verb = "賣超" if gsum < 0 else "買超"
    return (
        f"{own_bit}（本股當日{day_net:+,.0f}張）"
        f"｜當日族群法人超 {g_day:+,.0f}張｜近 6 日累計{verb} {gsum:+,.0f}張"
    )


def render_industry_png(
    stock_id: str,
    db_path: str = None,
    save_path: str = None,
    *,
    allow_fetch: bool = False,
    max_fetch: int = 1,
    px_scale: int = None,
    hide_banner: bool = False,
    close_override: float = None,
    close_asof: str = "",
) -> str:
    from PIL import Image, ImageDraw

    path = db_path or get_db_path()
    snap = attach_fine_industry(
        industry_snapshot(path, stock_id), path, allow_fetch=allow_fetch, max_fetch=max_fetch
    )
    if close_override:
        _overlay_close(snap, float(close_override), close_asof)
    sid = str(snap["stock_id"])
    name = str(snap["stock_name"] or sid)
    listing = str(snap.get("listing") or "").strip()
    name_disp = f"{name}　{listing}" if listing else name
    charts = get_charts_dir()
    os.makedirs(charts, exist_ok=True)
    out = save_path or os.path.join(charts, f"{sid}_industry.png")

    scale = INDUSTRY_PX_SCALE if px_scale is None else int(px_scale)

    def ipx(n: float) -> int:
        return int(round(n * scale))

    W = ipx(INDUSTRY_BASE_W)
    pad_x = ipx(48)
    max_w = W - pad_x * 2
    from lookup_capsule import PORTRAIT_HEADER as _PH

    title_f = _card_font(ipx(_PH["name_pt"]), bold=True)
    head_f = _card_font(ipx(26 if hide_banner else 34), bold=True)
    body_f = _card_font(ipx(26 if hide_banner else 32))
    # 話筒直立卡 1080×1920（9:16）。字級不縮，只收行距。
    line_h = ipx(30 if hide_banner else 32)
    head_h = ipx(36 if hide_banner else 38)
    CHIP_H = ipx(32 if hide_banner else 48)
    CHIP_GAP = ipx(8 if hide_banner else 12)
    CHIP_BASE = ipx(22 if hide_banner else 26)

    BG = (12, 18, 28)
    CARD = (22, 34, 48)
    CARD_EDGE = (78, 118, 158)
    CARD_INNER = (40, 58, 78)
    TEXT = (236, 242, 248)
    HEAD = (132, 208, 255)
    MUTED = (168, 186, 204)
    spec = industry_card_spec(snap)
    tags0 = list(spec["tags"])
    clean_theme = ""
    try:
        from industry_fine import TAUGHT_GROUPS

        blob = " ".join(str(t) for t in list(snap.get("extra_tags") or []) + [spec.get("theme_layer") or ""])
        for key in TAUGHT_GROUPS:
            if key and key in blob:
                clean_theme = key
                break
    except Exception:
        clean_theme = ""
    if clean_theme:
        tags0 = [t for t in tags0 if clean_theme not in str(t)]
        tags0.append(f"★{clean_theme}")
    items: List[tuple] = []
    if not hide_banner:
        items.append(("banner", sid, name, tags0))
    if snap.get("is_etf"):
        from universe import etf_card_kind_label

        kind = etf_card_kind_label(snap.get("asset_type") or "", sid)
        kind_txt = f"{kind} ETF" if kind else "ETF／指數商品"
        items.append(("h", f"這檔是{kind_txt}"))
        items.append(("p", "沒有單一公司的產業面。進場仍先看高低卡。成分股現在不畫。"))
    else:
        ind = snap["industry"] or "未分類（母體還沒寫到產業）"
        theme = clean_theme or str(spec.get("theme_layer") or "").strip()
        extras_now = [str(t).strip() for t in list(snap.get("extra_tags") or []) if str(t).strip()]
        if extras_now:
            theme = clean_theme or theme or extras_now[0]
            n_mem, n_tw, n_two = 0, 0, 0
            try:
                from industry_fine import TAUGHT_GROUPS
                import sqlite3 as _sql

                members = []
                for x in (TAUGHT_GROUPS.get(theme) or ()):
                    if isinstance(x, (tuple, list)):
                        members.append(str(x[0]))
                    else:
                        members.append(str(x))
                n_mem = len(members)
                if members and path:
                    _c = _sql.connect(path, timeout=4)
                    try:
                        q = ",".join("?" * len(members))
                        for (mkt,) in _c.execute(
                            f"SELECT market_type FROM stock_universe WHERE stock_id IN ({q})",
                            members,
                        ):
                            lab = str(mkt or "")
                            if lab in ("TW", "twse", "上市"):
                                n_tw += 1
                            elif lab in ("TWO", "tpex", "上櫃"):
                                n_two += 1
                    finally:
                        _c.close()
            except Exception:
                n_mem = n_mem or 0
            roster = f"★{theme}（{n_mem}家現股"
            if n_tw or n_two:
                roster += f"：上市{n_tw}／上櫃{n_two}"
            roster += "，不含ETF）"
            items.append(("h", "★ 主比對族群"))
            items.append(("p", roster))
            items.append(("p", f"本卡營收、毛利、年化本益比與法人動向，全部以此 {n_mem or '這'} 家{theme}族群為唯一對照基準。"))
            items.append(("h", "官方分類"))
            items.append(("kv", "官方產業別", ind))
            fines_top = [
                str(t).strip()
                for t in list(snap.get("fine_tags") or [])
                if str(t).strip() and str(t).strip() not in extras_now
            ]
            if fines_top:
                items.append(("kv", "官方細鏈", "、".join(fines_top)))
        else:
            items.append(("h", "這檔是什麼"))
            items.append(("kv", "官方產業別", ind))
        chain = spec["chain"]
        if chain and not extras_now:
            items.append(("kv", "產業鏈", chain))
        if theme and not extras_now:
            items.append(("kv", "主題鏈", theme))
        # CONCEPT 純度徽章（掛在產業鏈旁；不取代 CMoney 三層／同鏈比價）
        try:
            from theme_consensus import concepts_for_stock

            concept_badges = []
            for c in concepts_for_stock(path, sid)[:4]:
                cname = str(c.get("concept_name") or c.get("concept_code") or "").strip()
                grade = str(c.get("purity_grade") or "").upper()
                if not cname:
                    continue
                concept_badges.append(f"{cname}({grade})" if grade else cname)
            if concept_badges:
                items.append(("kv", "概念主題", "、".join(concept_badges)))
        except Exception:
            pass
        if not extras_now:
            items.append(("kv", "同業", spec["peer_lab"]))
        if tags0 and not extras_now:
            items.append(("muted", spec["copy_src"]))
            items.append(("muted", spec["copy_rule"]))
        elif not extras_now and snap.get("peer_source") == "none":
            items.append(("muted", spec["copy_none"]))

        mlabel = str(snap.get("month_label") or "").strip()
        if not mlabel:
            month = str(snap.get("month") or "")
            mlabel = format_month_zh(month) if len(month) >= 6 else (month or "—")
        items.append(("h", "營收" if extras_now else "營收看同業"))
        items.append(("kv", "月營收", mlabel))
        if snap["my_yoy"] is not None:
            items.append(("kv", "這檔年增", f"{snap['my_yoy']:+.1f}%"))
            if snap["my_mom"] is not None:
                items.append(("kv", "這檔月增", f"{snap['my_mom']:+.1f}%"))
            if snap["yoy_med"] is not None:
                items.append(
                    ("kv", "族群中位年增", f"{snap['yoy_med']:+.1f}%（{snap['yoy_n']}家有月報）")
                )
            items.append(("p", _vs_peer(snap["my_yoy"], snap["yoy_med"], "%")))
        else:
            if listing == "興櫃":
                items.append(("p", "興櫃月營收：櫃買 OpenAPI＋觀測站 rotc；季報走 ajax_t163sb04。沒官方列就不顯示。"))
            else:
                items.append(("p", "這檔還沒有月營收列"))
                latest_m = str(snap.get("latest_month") or "")
                if latest_m:
                    items.append(("muted", f"市場已有{format_month_zh(latest_m)}，這檔尚未公告。"))
        if snap.get("vol") is not None and snap.get("vol_med") is not None and float(snap["vol_med"] or 0) > 0:
            ratio = float(snap["vol"]) / float(snap["vol_med"])
            vol_s = f"{int(round(float(snap['vol']))):,}張　族群中位 {int(round(float(snap['vol_med']))):,}張（量比 {ratio:.1f}）"
            if int(snap.get("vol_em_n") or 0):
                vol_s += f"；含興櫃{int(snap['vol_em_n'])}家日均量"
            items.append(("kv", "量比", vol_s))
        if snap["my_gm"] is not None:
            season_s = str(snap.get("season_label") or "").strip() or f"{snap['year']}Q{snap['season']}"
            items.append(("kv", "季報", season_s))
            items.append(("kv", "這檔毛利率", f"{snap['my_gm']:.1f}%"))
            if snap["gm_med"] is not None:
                items.append(("kv", "族群中位毛利率", f"{snap['gm_med']:.1f}%"))
            items.append(("p", _vs_peer(snap["my_gm"], snap["gm_med"], "pt")))
        else:
            items.append(("p", "這檔還沒有季報列"))

        bijia = snap.get("bijia") or {}
        items.append(("h", "族群比價" if extras_now else "本族群比價"))
        if bijia.get("ok") and bijia.get("rows"):
            scope = str(bijia.get("scope") or bijia.get("chain") or "")
            theme_tags = [str(t).strip() for t in list(snap.get("extra_tags") or []) if str(t).strip()]
            if theme_tags:
                scope = f"★{theme_tags[0]}"
            items.append(("kv", "範圍", scope))
            n_pos = int(bijia.get("peer_n") or 0)
            shown = len(list(bijia.get("rows") or []))
            items.append(("kv", "基準", "近1季EPS × 4（年化）"))
            cd = str(bijia.get("close_date") or "")
            if len(cd) == 8:
                items.append(("kv", "收盤日", f"{cd[:4]}/{cd[4:6]}/{cd[6:]}"))
            elif cd:
                items.append(("kv", "收盤日", cd))
            items.append(("bijia_head",))
            lag_mine = str(bijia.get("flag") or "") == "lag"
            bijia_rows = sorted(
                list(bijia["rows"]),
                key=lambda r: float((r or {}).get("mult") or 0),
                reverse=True,
            )
            for r in bijia_rows:
                items.append(
                    (
                        "bijia_row",
                        format_bijia_cells(r),
                        bool(r.get("is_mine")),
                        lag_mine and bool(r.get("is_mine")),
                    )
                )
            if n_pos:
                items.append(("p", f"依年化本益比由高到低列出前 {shown} 檔（共 {n_pos} 家有正EPS年化倍數）"))
            if bijia.get("read"):
                items.append(("p", str(bijia["read"])))
            flag = str(bijia.get("flag") or "")
            flag_text = str(bijia.get("flag_text") or "").strip()
            if flag and flag_text:
                items.append(("bijia_flag", flag, flag_text))
        else:
            items.append(("muted", str(bijia.get("note") or "本族群比價不足").strip()))

        chip_line = _group_chip_contrast(path, sid, clean_theme, str(snap.get("as_of") or ""))
        items.append(("h", "本族群產業狀況簡述"))
        for ln in _flow_lines(snap):
            if chip_line and "本族群法人超" in ln:
                continue
            if chip_line and ln.startswith("這是本族群加總"):
                continue
            if "：" in ln:
                lab, _, val = ln.partition("：")
                if lab and val and "：" not in val:
                    items.append(("kv", lab, val))
                    continue
            items.append(("p", ln))
        if chip_line:
            items.append(("p", chip_line))
        items.append(("p", _us_anchor_line(clean_theme)))

        rank = list(snap.get("yoy_rank") or [])
        if not rank and (snap["stronger"] or snap["weaker"]):
            rank = list(snap["stronger"] or []) + list(snap["weaker"] or [])
            rank.sort(key=lambda r: float(r.get("yoy") or 0), reverse=True)
        if rank or snap.get("my_yoy") is not None:
            items.append(("h", "月營收年增排行"))
            if snap.get("my_yoy") is not None and not any(r.get("is_mine") for r in rank):
                rank = [{
                    "stock_id": sid,
                    "stock_name": name_disp,
                    "yoy": float(snap["my_yoy"]),
                    "listing": listing,
                    "is_mine": True,
                }] + rank
                rank.sort(key=lambda r: float(r.get("yoy") or 0), reverse=True)
            med = snap.get("yoy_med")
            placed = False
            for r in rank:
                yoy = float(r.get("yoy") or 0)
                if med is not None and not placed and yoy < float(med):
                    items.append(("rule", f"族群中位 {float(med):+.1f}%"))
                    placed = True
                mark = "▶ " if r.get("is_mine") or str(r.get("stock_id")) == sid else ""
                items.append(
                    (
                        "peer_inline",
                        str(r["stock_id"]),
                        mark + str(r["stock_name"]),
                        str(r.get("listing") or "").strip(),
                        yoy,
                        [] if r.get("is_mine") else _concept_star_tags(path, r),
                        bool(r.get("is_mine") or str(r.get("stock_id")) == sid),
                    )
                )
            if med is not None and not placed:
                items.append(("rule", f"族群中位 {float(med):+.1f}%"))
    def _chip_row_h(tags: List[str], start_x: float, max_right: float) -> int:
        if not tags:
            return 0
        avail = max(float(ipx(40)), float(max_right) - float(start_x))
        _font, h, rows = pick_chip_font(tags, avail, base_size=CHIP_BASE, base_h=CHIP_H)
        if rows == 1:
            return h + ipx(10)
        x = start_x
        n_rows = 1
        for tag in tags:
            w, _h = _chip_wh(_font, tag, height=h)
            if x > start_x and x + w > max_right:
                x = start_x
                n_rows += 1
            x += w + CHIP_GAP
        return n_rows * (h + ipx(10))

    # 同鏈比價表欄位（右緣對齊數字；名稱用最長股名，上市／上櫃預留同寬格）
    BIJIA_MARK_W = ipx(72)
    BIJIA_SID_W = ipx(100)
    BIJIA_CLOSE_W = ipx(100)
    BIJIA_EPS_W = ipx(120)
    # 「價/近季EPS」比舊「價/EPS」長，右欄加寬免得表頭裁切／疊字
    BIJIA_MULT_W = ipx(248)
    BIJIA_HEAD_H = ipx(44 if hide_banner else 88)
    BIJIA_ROW_H = ipx(38 if hide_banner else 34)
    x0_b = pad_x
    x_sid_b = x0_b + BIJIA_MARK_W
    x_name_b = x_sid_b + BIJIA_SID_W
    x_mult_r_b = pad_x + max_w
    x_eps_r_b = x_mult_r_b - BIJIA_MULT_W
    x_close_r_b = x_eps_r_b - BIJIA_EPS_W
    bijia_name_right = x_close_r_b - BIJIA_CLOSE_W - ipx(12)
    bijia_names = [str((it[1] or {}).get("name") or "") for it in items if it[0] == "bijia_row"]
    bijia_lay = name_listing_layout(
        body_f, bijia_names, avail=max(float(ipx(80)), bijia_name_right - x_name_b)
    )
    bijia_nf = bijia_lay["font"]
    x_listing_b = x_name_b + bijia_lay["name_w"] + bijia_lay["gap"]
    peer_names = [str(it[2] or "") for it in items if it[0] == "peer_inline"]
    peer_nf = _card_font(ipx(28), bold=True) if hide_banner else body_f
    peer_lay = name_listing_layout(peer_nf if hide_banner else body_f, peer_names)
    if not hide_banner:
        peer_nf = peer_lay["font"]
    sid_w = body_f.getlength("0000") + peer_lay["gap"]
    peer_list_x = pad_x + sid_w + peer_lay["name_w"] + peer_lay["gap"]
    peer_chip_x = peer_list_x + peer_lay["listing_w"] + peer_lay["gap"]
    MINE_BG = (36, 64, 88)
    LAG_BG = (255, 214, 10)       # 高反差黃
    LAG_FG = (12, 14, 18)         # 近黑字
    DEAR_BG = (200, 36, 56)       # 高反差紅
    DEAR_FG = (255, 245, 245)
    LAG_ROW_BG = (72, 58, 8)      # 這檔列：深琥珀底
    LAG_ROW_FG = (255, 230, 80)   # 這檔列：亮黃字

    y = ipx(12 if hide_banner else 36)
    measured: List[tuple] = []
    for item in items:
        kind = item[0]
        if kind == "banner":
            h = ipx(78) + ipx(72)
            measured.append((kind, item, h))
            y += h
        elif kind == "peer_inline":
            tags = item[5]
            pct = f"{item[4]:+.1f}%"
            pct_w = body_f.getlength(pct)
            chip_right = pad_x + max_w - pct_w - ipx(16)
            h = max(line_h, _chip_row_h(tags, peer_chip_x, chip_right) or line_h)
            measured.append((kind, item, h + ipx(4 if hide_banner else 4)))
            y += h + ipx(4 if hide_banner else 4)
        elif kind == "bijia_head":
            measured.append((kind, item, BIJIA_HEAD_H))
            y += BIJIA_HEAD_H
        elif kind == "bijia_row":
            measured.append((kind, item, BIJIA_ROW_H + ipx(6)))
            y += BIJIA_ROW_H + ipx(6)
        elif kind == "bijia_flag":
            measured.append((kind, item, BIJIA_ROW_H + ipx(16)))
            y += BIJIA_ROW_H + ipx(16)
        elif kind == "kv":
            lab, val = item[1], item[2]
            avail = max(float(ipx(80)), max_w - body_f.getlength(lab) - ipx(28))
            wraps = _wrap_px(val, body_f, avail)
            h = max(line_h, len(wraps) * line_h)
            measured.append((kind, item, h))
            y += h
        elif kind == "rule":
            measured.append((kind, item, line_h + ipx(20)))
            y += line_h + ipx(20)
        elif kind == "h":
            measured.append((kind, item, head_h + ipx(10)))
            y += head_h + ipx(10)
        else:
            wraps = _wrap_px(item[1], body_f, max_w)
            h = len(wraps) * line_h
            measured.append((kind, item, h))
            y += h

    if hide_banner:
        BG = (15, 23, 42)
        padded: List[tuple] = []
        seen_h = False
        for kind, item, h in measured:
            if kind == "h" and seen_h:
                padded.append(("secgap", None, ipx(18)))
            if kind == "h":
                seen_h = True
            padded.append((kind, item, h + (ipx(8) if kind == "peer_inline" else 0)))
        measured = padded
        y = ipx(16) + sum(h for _k, _i, h in measured) + ipx(36)
    H = y + ipx(28 if hide_banner else 36)
    im = Image.new("RGBA", (W, H), BG + (255,))
    dr = ImageDraw.Draw(im)
    cy = ipx(16 if hide_banner else 42)
    if hide_banner:
        sim = cy
        box = None
        boxes = []
        for kind, _item, h in measured:
            if kind == "secgap":
                if box:
                    box[1] = sim + ipx(10)
                    boxes.append(box)
                    box = None
                sim += h
                continue
            if kind == "h":
                if box:
                    box[1] = sim + ipx(8)
                    boxes.append(box)
                box = [sim - ipx(4), None]
            sim += h
        if box:
            box[1] = sim + ipx(12)
            boxes.append(box)
        edge = (148, 163, 184, 255)
        for y0, y1 in boxes:
            dr.rounded_rectangle(
                (ipx(12), max(0, y0), W - ipx(12), y1),
                radius=ipx(16),
                fill=(30, 41, 59, 255),
            )
            dr.rounded_rectangle(
                (ipx(12), max(0, y0), W - ipx(12), y1),
                radius=ipx(16),
                outline=edge,
                width=1,
            )
    else:
        dr.rounded_rectangle(
            (ipx(18), ipx(14), W - ipx(18), H - ipx(14)), radius=ipx(30), fill=CARD + (255,)
        )
        dr.rounded_rectangle(
            (ipx(18), ipx(14), W - ipx(18), H - ipx(14)),
            radius=ipx(30),
            outline=CARD_EDGE + (255,),
            width=max(1, ipx(2)),
        )
        dr.rounded_rectangle(
            (ipx(22), ipx(18), W - ipx(22), H - ipx(18)),
            radius=ipx(26),
            outline=CARD_INNER + (180,),
            width=max(1, ipx(1)),
        )

    def _chips_at(x0: float, mid_y: float, tags: List[str], max_right: float) -> float:
        """mid_y＝列的垂直中線；小框貼齊這條中線。太長先縮字再換行。"""
        avail = max(float(ipx(40)), float(max_right) - float(x0))
        font, chip_h, _rows = pick_chip_font(tags, avail, base_size=CHIP_BASE, base_h=CHIP_H)
        x = x0
        y = mid_y - chip_h / 2.0
        row_bottom = y + chip_h
        for tag in tags:
            w, h = _chip_wh(font, tag, height=chip_h)
            if x > x0 and x + w > max_right:
                x = x0
                y = row_bottom + ipx(10)
            if str(tag).startswith("★"):
                bg, bd, fg = (251, 191, 36), (15, 23, 42), (15, 23, 42)
            else:
                bg, bd, fg = chip_color(tag)
            draw_fine_chip(im, (x, y, x + w, y + h), tag, bg, bd, fg, font)
            x += w + CHIP_GAP
            row_bottom = max(row_bottom, y + h)
        return row_bottom if tags else mid_y + CHIP_H / 2.0

    def _text_mid_y(font, text: str, y_top: float) -> float:
        l, t, r, b = _ink_box(font, text)
        return y_top + (t + b) / 2.0

    price_stop = W - pad_x
    for kind, item, _h in measured:
        if kind == "secgap":
            cy += _h
            continue
        if kind == "banner":
            kicker_y = cy
            name_txt = f"{item[1]} {item[2]}"
            name_box_h = ipx(58)
            nx, ny = centered_text_xy(
                title_f, name_txt, (pad_x, cy, pad_x + title_f.getlength(name_txt) + ipx(2), cy + name_box_h)
            )
            dr.text((nx, ny), name_txt, font=title_f, fill=(248, 250, 252, 255))
            theme = next((str(t) for t in item[3] if str(t).startswith("★")), "")
            if theme:
                badge_f = _card_font(ipx(_PH["badge_pt"]), bold=True)
                bw = int(badge_f.getlength(theme) + ipx(20))
                bh = ipx(_PH["badge_h_px"])
                bx = int(nx + title_f.getlength(name_txt) + ipx(16))
                by = int(ny + ipx(6))
                dr.rounded_rectangle((bx, by, bx + bw, by + bh), radius=ipx(10), fill=(251, 191, 36, 255))
                dr.text((bx + ipx(14), by + ipx(6)), theme, font=badge_f, fill=(15, 23, 42, 255))
            _line2_y = None
            try:
                import sqlite3 as _sql

                _c = _sql.connect(path, timeout=4)
                try:
                    _bars = _c.execute(
                        """
                        SELECT date, open, high, low, close FROM daily_quotes
                        WHERE stock_id=? AND close>0 ORDER BY date DESC LIMIT 2
                        """,
                        (sid,),
                    ).fetchall()
                    _src = "daily_quotes"
                    if not _bars:
                        _bars = _c.execute(
                            """
                            SELECT date, open, high, low, close FROM emerging_quotes
                            WHERE stock_id=? AND close>0 ORDER BY date DESC LIMIT 2
                            """,
                            (sid,),
                        ).fetchall()
                        _src = "emerging_quotes"
                finally:
                    _c.close()
                if _bars:
                    _c0 = float(_bars[0][4])
                    _p0 = float(_bars[1][4]) if len(_bars) > 1 else _c0
                    _chg = _c0 - _p0
                    _pct = (_chg / _p0 * 100.0) if _p0 else 0.0
                    _tone = (34, 229, 132, 255) if _chg < 0 else (255, 92, 108, 255)
                    _pxf = _card_font(ipx(_PH["price_pt"]), bold=True)
                    _sf = _card_font(ipx(20), bold=True)
                    _pt = f"{_c0:.1f}"
                    _day = str(_bars[0][0]).replace("-", "")[:8]
                    _st = f"{'▼' if _chg < 0 else '▲'} {abs(_chg):.2f} ({_pct:+.2f}%)"
                    from decision_card_signals import format_card_query_stamp

                    _ds, _cs = format_card_query_stamp(
                        is_live=False,
                        latest_date=_day,
                        quote_source=_src,
                        stock_id=sid,
                    )
                    _stamp = f"{_ds} {_cs}".strip()
                    _tw = _pxf.getlength(_pt)
                    _rx = W - pad_x - _tw
                    _ky = kicker_y
                    _body_r = _rx - ipx(4)
                    _body_l = _body_r - ipx(14)
                    _wick = (_body_l + _body_r) / 2.0
                    dr.line(
                        [(_wick, _ky + ipx(2)), (_wick, _ky + ipx(44))],
                        fill=_tone,
                        width=max(2, ipx(2)),
                    )
                    dr.rectangle((_body_l, _ky + ipx(12), _body_r, _ky + ipx(36)), fill=_tone)
                    dr.text((_rx, _ky), _pt, font=_pxf, fill=_tone)
                    _combo = f"{_st} ｜ {_stamp}"
                    _cf = _card_font(ipx(_PH["chg_pt"]), bold=True)
                    _line2_y = _ky + ipx(46)
                    dr.text(
                        (W - pad_x - _cf.getlength(_combo), _line2_y),
                        _combo,
                        font=_cf,
                        fill=_tone,
                    )
                    price_stop = W - pad_x - _sf.getlength(_combo) - ipx(16)
            except Exception:
                pass
            cy += name_box_h
            fine = ""
            for t in item[3]:
                if not str(t).startswith("★"):
                    fine = str(t)
            line2 = "｜".join(
                p for p in (listing, str(snap.get("industry") or ""), fine, "產業說明") if p
            )
            sub_f = _card_font(ipx(_PH["sub_pt"]), bold=True)
            # 副標與右側漲跌同一條水平基準線。
            if _line2_y is None:
                cy += ipx(36)
                sub_y = cy
                cy += ipx(44)
            else:
                sub_y = _line2_y
                cy = max(cy, sub_y + ipx(32))
            dr.text((pad_x, sub_y), line2, font=sub_f, fill=(203, 213, 225, 255))
        elif kind == "h":
            cy += ipx(10)
            label_h = str(item[1] or "")
            if label_h.startswith("★"):
                hx, hy = centered_text_xy(
                    head_f, label_h, (pad_x, cy, pad_x + head_f.getlength(label_h) + ipx(4), cy + head_h - ipx(6))
                )
                dr.text((hx, hy), label_h, font=head_f, fill=(251, 191, 36, 255))
                cy += head_h
                continue
            bar_y0 = cy + ipx(10)
            bar_y1 = cy + head_h - ipx(16)
            dr.rounded_rectangle(
                (pad_x, bar_y0, pad_x + ipx(8), bar_y1),
                radius=ipx(4),
                fill=HEAD + (255,),
            )
            hx, hy = centered_text_xy(
                head_f, item[1], (pad_x + ipx(20), cy, pad_x + ipx(20) + head_f.getlength(item[1]) + ipx(4), cy + head_h - ipx(6))
            )
            dr.text((hx, hy), item[1], font=head_f, fill=HEAD + (255,))
            cy += head_h
        elif kind == "rule":
            cy += ipx(10)
            label = str(item[1] or "")
            mid = cy + line_h / 2.0
            tw = body_f.getlength(label)
            dr.text((pad_x, mid - line_h / 2.0), label, font=body_f, fill=(251, 191, 36, 255))
            dr.line(
                [(pad_x + tw + ipx(18), mid), (pad_x + max_w, mid)],
                fill=(251, 191, 36, 255),
                width=max(2, ipx(2)),
            )
            cy += line_h + ipx(10)
        elif kind == "peer_inline":
            sid = str(item[1] or "")
            name = str(item[2] or "")
            listing = str(item[3] or "").strip()
            pct = f"{item[4]:+.1f}%"
            tags = item[5]
            is_mine = bool(item[6]) if len(item) > 6 else False
            if is_mine:
                dr.rounded_rectangle(
                    (pad_x - ipx(8), cy, pad_x + max_w + ipx(8), cy + line_h),
                    radius=ipx(8),
                    fill=(72, 58, 8, 255),
                )
            y0, y1 = cy, cy + line_h
            sid_x = pad_x
            name_x = pad_x + sid_w
            sx, sy = left_mid_xy(body_f, sid, sid_x, y0, y1)
            dr.text((sx, sy), sid, font=body_f, fill=TEXT + (255,))
            nx, ny = left_mid_xy(peer_nf, name, name_x, y0, y1)
            name_fill = ((255, 230, 80, 255) if is_mine else TEXT + (255,))
            dr.text((nx, ny), name, font=peer_nf, fill=name_fill)
            if listing:
                lx2, ly2 = left_mid_xy(peer_nf, listing, peer_list_x, y0, y1)
                dr.text((lx2, ly2), listing, font=peer_nf, fill=MUTED + (255,))
            pct_font = _card_font(ipx(30), bold=True) if hide_banner else body_f
            pct_w = pct_font.getlength(pct)
            px, py = left_mid_xy(pct_font, pct, pad_x + max_w - pct_w, y0, y1)
            try:
                pct_color = ((251, 113, 133) if float(item[4]) >= 0 else (52, 211, 153)) + (255,)
            except (TypeError, ValueError):
                pct_color = TEXT + (255,)
            if tags:
                mid = (y0 + y1) / 2.0
                end_y = _chips_at(
                    peer_chip_x,
                    mid,
                    tags,
                    pad_x + max_w - pct_w - ipx(16),
                )
                dr.text((px, py), pct, font=pct_font, fill=pct_color)
                cy = max(cy + line_h, end_y + ipx(8 if hide_banner else 10))
            else:
                dr.text((px, py), pct, font=pct_font, fill=pct_color)
                cy += line_h
        elif kind == "bijia_head":
            # 欄：標記 | 代號 | 名稱 | 上市／上櫃 | 收盤 | EPS | 價/近季EPS（≠證交所本益）
            x0 = x0_b
            x_sid = x_sid_b
            x_name = x_name_b
            x_mult_r = x_mult_r_b
            x_eps_r = x_eps_r_b
            x_close_r = x_close_r_b

            def _col(label: str, x_left: float, x_right: float, *, right: bool = False, font=None):
                font = font or body_f
                if right:
                    tw = font.getlength(label)
                    tx, ty = left_mid_xy(font, label, x_right - tw, cy, cy + BIJIA_HEAD_H)
                else:
                    tx, ty = left_mid_xy(font, label, x_left, cy, cy + BIJIA_HEAD_H)
                dr.text((tx, ty), label, font=font, fill=MUTED + (255,))

            _col("", x0, x_sid)
            _col("代號", x_sid, x_name)
            _col("名稱", x_name, x_listing_b, font=bijia_nf)
            _col("市場", x_listing_b, x_listing_b + bijia_lay["listing_w"], font=bijia_nf)
            _col("收盤", x_close_r - BIJIA_CLOSE_W, x_close_r, right=True)
            _col("EPS", x_eps_r - BIJIA_EPS_W, x_eps_r, right=True)
            # 表頭：同鏈年化本益比（近季×4），拆兩行避免壓到收盤／EPS
            # 表頭語意仍是同鏈年化本益比（近季×4）。畫面上寫年化本益比、近1季×4。
            hdr_f = _card_font(ipx(22), bold=True)
            for i, lab in enumerate(("年化本益比", "近1季×4")):
                tw = hdr_f.getlength(lab)
                dr.text(
                    (x_mult_r - tw, cy + ipx(6) + i * ipx(32)),
                    lab,
                    font=hdr_f,
                    fill=MUTED + (255,),
                )
            dr.line(
                [(pad_x, cy + BIJIA_HEAD_H - ipx(6)), (pad_x + max_w, cy + BIJIA_HEAD_H - ipx(6))],
                fill=CARD_INNER + (255,),
                width=max(1, ipx(1)),
            )
            cy += BIJIA_HEAD_H
        elif kind == "bijia_row":
            cells = item[1]
            is_mine = bool(item[2])
            lag_hi = bool(item[3]) if len(item) > 3 else False
            row_top = cy
            row_bot = cy + BIJIA_ROW_H
            if is_mine:
                bg = LAG_ROW_BG
                dr.rounded_rectangle(
                    (pad_x - ipx(8), row_top, pad_x + max_w + ipx(8), row_bot),
                    radius=ipx(12),
                    fill=bg + (255,),
                )
            x0 = x0_b
            x_sid = x_sid_b
            x_name = x_name_b
            x_mult_r = x_mult_r_b
            x_eps_r = x_eps_r_b
            x_close_r = x_close_r_b
            if is_mine:
                fill = LAG_ROW_FG
            else:
                fill = TEXT

            def _draw_left(txt: str, x_left: float, x_right: float, font=None):
                font = font or body_f
                raw = str(txt or "")
                limit = max(float(ipx(20)), x_right - x_left - ipx(4))
                if font.getlength(raw) > limit:
                    while len(raw) > 1 and font.getlength(raw + "…") > limit:
                        raw = raw[:-1]
                    raw = raw + "…"
                tx, ty = left_mid_xy(font, raw, x_left, row_top, row_bot)
                dr.text((tx, ty), raw, font=font, fill=fill + (255,))

            def _draw_right(txt: str, x_left: float, x_right: float):
                tw = body_f.getlength(txt)
                tx, ty = left_mid_xy(body_f, txt, x_right - tw, row_top, row_bot)
                dr.text((tx, ty), txt, font=body_f, fill=fill + (255,))

            _draw_left(cells.get("mark") or "", x0, x_sid)
            _draw_left(cells.get("sid") or "", x_sid, x_name)
            _draw_left(
                cells.get("name") or "",
                x_name,
                x_name + bijia_lay["name_w"] + ipx(4),
                font=bijia_nf,
            )
            old_fill = fill
            fill = MUTED
            _draw_left(
                cells.get("listing") or "",
                x_listing_b,
                x_listing_b + bijia_lay["listing_w"] + ipx(4),
                font=bijia_nf,
            )
            fill = old_fill
            _draw_right(cells.get("close") or "", x_close_r - BIJIA_CLOSE_W, x_close_r)
            _draw_right(cells.get("eps") or "", x_eps_r - BIJIA_EPS_W, x_eps_r)
            _draw_right(cells.get("mult") or "", x_mult_r - BIJIA_MULT_W, x_mult_r)
            cy += BIJIA_ROW_H + ipx(6)
        elif kind == "bijia_flag":
            flag, text = item[1], item[2]
            bar_h = BIJIA_ROW_H + ipx(8)
            if flag == "lag":
                bg, fg = LAG_BG, LAG_FG
            else:
                bg, fg = DEAR_BG, DEAR_FG
            dr.rounded_rectangle(
                (pad_x - ipx(8), cy, pad_x + max_w + ipx(8), cy + bar_h),
                radius=ipx(14),
                fill=bg + (255,),
            )
            # 黑／白字置中，字級略大
            flag_f = head_f
            wraps = _wrap_px(str(text), flag_f, max_w - ipx(24)) or [str(text)]
            # 單行優先；過長縮成兩行仍置中
            block_h = len(wraps) * (head_h - ipx(10))
            y0 = cy + (bar_h - block_h) / 2.0
            for ln in wraps[:2]:
                tw = flag_f.getlength(ln)
                tx, ty = centered_text_xy(
                    flag_f, ln, (pad_x + (max_w - tw) / 2.0, y0, pad_x + (max_w + tw) / 2.0, y0 + head_h - ipx(10))
                )
                dr.text((tx, ty), ln, font=flag_f, fill=fg + (255,))
                y0 += head_h - ipx(10)
            cy += bar_h + ipx(8)
        elif kind == "kv":
            lab, val = item[1], item[2]
            avail = max(float(ipx(80)), max_w - body_f.getlength(lab) - ipx(28))
            wraps = _wrap_px(val, body_f, avail) or [val]
            lx, ly = centered_text_xy(
                body_f, lab, (pad_x, cy, pad_x + body_f.getlength(lab) + ipx(2), cy + line_h)
            )
            dr.text((lx, ly), lab, font=body_f, fill=MUTED + (255,))
            for ln in wraps:
                ln_w = body_f.getlength(ln)
                px, py = centered_text_xy(
                    body_f, ln, (pad_x + max_w - ln_w, cy, pad_x + max_w, cy + line_h)
                )
                dr.text((px, py), ln, font=body_f, fill=TEXT + (255,))
                cy += line_h
        else:
            fill = MUTED if kind == "muted" else TEXT
            for ln in _wrap_px(item[1], body_f, max_w):
                tx, ty = centered_text_xy(
                    body_f, ln, (pad_x, cy, pad_x + body_f.getlength(ln) + ipx(2), cy + line_h)
                )
                dr.text((tx, ty), ln, font=body_f, fill=fill + (255,))
                cy += line_h
    if not hide_banner:
        target_h = ipx(1920)
        if im.height != target_h:
            canvas = Image.new("RGBA", (W, target_h), BG + (255,))
            if im.height <= target_h:
                canvas.paste(im, (0, 0))
            else:
                ratio = target_h / float(im.height)
                fitted = im.resize(
                    (max(1, int(round(W * ratio))), target_h),
                    Image.Resampling.LANCZOS,
                )
                canvas.paste(fitted, ((W - fitted.width) // 2, 0))
            im = canvas
    im.convert("RGB").save(
        out, "JPEG", quality=88, optimize=False, subsampling=0
    )
    return out

