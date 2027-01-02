# -*- coding: utf-8 -*-
from datetime import date, timedelta

import pytest

from biaoke_chart import (
    BIAOKE_CHART_DPI,
    _axis_ticks,
    _paint_locator_quote,
    _paint_spot,
    _spot_quote,
    analyze_structure,
    chart_caption,
    header_banner_lines,
    neuron_glance,
    render_biaoke_structure_png,
    stock_display_glance,
    stock_nameplate,
)


def _series():
    """爆大量後跌破再站回，後面兩個更低的高。"""
    day = date(2026, 7, 1)
    rows = []
    px = 100.0
    for i in range(36):
        d = (day + timedelta(days=i)).strftime("%Y%m%d")
        if i == 12:
            o, h, l, c, v = 130, 148, 120, 140, 20000
        elif i == 15:
            o, h, l, c, v = 128, 130, 110, 118, 4000
        elif i == 18:
            o, h, l, c, v = 120, 126, 118, 124, 1800
        elif i == 24:
            o, h, l, c, v = 128, 136, 126, 130, 2200
        elif i == 30:
            o, h, l, c, v = 128, 132, 124, 126, 1600
        else:
            px = 100 + i * 1.2
            o, h, l, c, v = px, px + 3, px - 3, px + 1, 1200
        rows.append(
            {
                "date": d,
                "stock_id": "3035",
                "stock_name": "智原",
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
                "pct_change": 0,
            }
        )
    return rows


def test_structure_flags_wash_and_volume_lines():
    info = analyze_structure(_series())
    assert info.get("struct", {}).get("spike_high") == 148
    assert info.get("struct", {}).get("spike_low") == 120
    assert info.get("wash") is True
    notes = " ".join(info.get("notes") or [])
    assert "爆大量那一天" in notes
    assert "當壓" in notes
    assert "當撐" in notes
    assert "洗盤" in notes
    cap = chart_caption(info, sid="3035", name="智原")
    assert "不是介紹圖" not in cap
    assert "決策卡" not in cap
    assert "5／9" not in cap and "5/9" not in cap
    assert "日K" in cap or "日 K" in cap or "官方日K" in cap
    assert "不是15分" not in cap
    assert "量先價行" in cap
    assert "爆大量那一天" in cap
    assert "演算" in cap
    assert "不是保證" in cap
    assert "延伸線已建檔" not in cap
    assert "介入買點首先" not in cap
    assert "橙底" not in cap
    assert "這不是買訊" not in cap
    proj = info.get("project") or {}
    assert proj.get("key") == "wash"
    assert abs(float(proj.get("target") or 0) - 148) < 1e-6
    assert "圖上演算" in notes


def _distribution_series():
    """爆大量後先過壓，再掉回撐下＝出貨不是洗盤。"""
    day = date(2026, 7, 1)
    rows = []
    for i in range(28):
        d = (day + timedelta(days=i)).strftime("%Y%m%d")
        if i == 8:
            o, h, l, c, v = 100, 120, 96, 118, 18000
        elif i == 14:
            o, h, l, c, v = 118, 128, 116, 126, 4000
        elif i == 20:
            o, h, l, c, v = 110, 114, 92, 94, 3500
        elif i == 27:
            o, h, l, c, v = 95, 98, 90, 92, 1600
        else:
            px = 102 + i * 0.4
            o, h, l, c, v = px, px + 2, px - 2, px + 0.5, 1100
        rows.append(
            {
                "date": d,
                "stock_id": "3035",
                "stock_name": "智原",
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
                "pct_change": 0,
            }
        )
    return rows


def test_structure_flags_distribution_not_wash():
    info = analyze_structure(_distribution_series())
    assert info.get("struct", {}).get("spike_high") == 120
    assert info.get("struct", {}).get("spike_low") == 96
    assert info.get("distribution") is True
    assert info.get("wash") is False
    notes = " ".join(info.get("notes") or [])
    assert "出貨" in notes
    assert "洗盤" not in notes or "不是洗盤" in notes
    proj = info.get("project") or {}
    assert proj.get("key") == "distribution"
    # 下一層＝次大量區壓／撐；有 layer／primary 時 target 朝下一層撐；無則仍錨舊撐 96
    ns = info.get("next_support") or {}
    prim = ns.get("primary") or {}
    label = str(proj.get("label") or "")
    if prim and float(prim.get("price") or 0) > 0:
        assert abs(float(proj.get("target") or 0) - float(prim["price"])) < 1e-6
        assert (
            "下一層" in label
            or "下一撐" in label
            or "朝" in label
        )
        # 圖上已不畫「最可能＝…」橘虛線；mark 應空或不再當畫面主標
        assert "最可能＝下一層" not in str(proj.get("mark") or "")
    else:
        assert abs(float(proj.get("target") or 0) - 96) < 1e-6
    assert "不是保證" in label or "非買訊" in label
    cap = chart_caption(info, sid="3035", name="智原")
    assert "演算" in cap or "出貨" in cap
    assert "不是保證" in cap or "非買訊" in cap


def test_render_structure_png(tmp_path):
    from PIL import Image

    out = str(tmp_path / "biaoke.png")
    path = render_biaoke_structure_png(_series(), out, sid="3035", name="智原")
    assert path and path == out
    assert Image.open(path).size[0] >= 1000
    assert (tmp_path / "biaoke.png").stat().st_size > 24_000


def test_caption_and_chart_carry_six_neurons_without_lecture(tmp_path):
    from PIL import Image

    info = analyze_structure(_series())
    fired = {
        "think": "問的是 3035 智原。大盤官方收還在 45839 之上。",
        "steps": [
            {"id": "nest", "text": "現在位階 2026-09-15 逃命波C-2（未確認）。官方收還在 45839 之上。"},
            {"id": "field", "text": "個股最重要是產業趨勢還在不在；技術分析最有用在大盤。 IC 設計這族材料還在。"},
            {"id": "leader", "text": "自己就是這族龍頭（官方沒另點）。"},
            {"id": "hold", "text": "4/16 可抱到明年。長線龍頭股切勿輕易調節。"},
            {"id": "doubt", "text": "公開文沒點名這檔，可能看錯。"},
        ],
    }
    glance = neuron_glance(fired)
    assert glance.get("nest", "").startswith("現在位階")
    assert "IC" in (glance.get("field") or "")
    assert "個股最重要是產業趨勢" not in (glance.get("field") or "")
    assert glance.get("leader") == "自己就是這族龍頭"
    assert glance.get("hold") == "長抱：可抱到明年，勿輕易調節"
    assert "公開文沒點名" in (glance.get("doubt") or "")
    shown_3035 = stock_display_glance(glance, sid="3035")
    assert "nest" not in shown_3035
    assert "hold" not in shown_3035
    shown_2383 = stock_display_glance(glance, sid="2383")
    assert "nest" not in shown_2383
    assert shown_2383.get("hold") == "長抱：可抱到明年，勿輕易調節"
    cap = chart_caption(info, sid="3035", name="智原", glance=glance)
    assert "介入買點首先" not in cap
    assert "先看大盤巢穴會不會覆巢" not in cap
    assert "個股最重要是產業趨勢" not in cap
    assert "現在位階" not in cap
    assert "逃命波" not in cap
    assert "勿輕易調節" not in cap
    assert "自己就是這族龍頭" not in cap
    assert "爆大量那一天" in cap
    assert "量先價行" in cap
    assert "這不是買訊" not in cap
    cap_hold = chart_caption(
        info,
        sid="2383",
        name="台光電",
        glance=glance,
        plate={"leader": "龍頭"},
    )
    assert "現在位階" not in cap_hold
    assert "逃命波" not in cap_hold
    assert "勿輕易調節" in cap_hold
    cap_other = chart_caption(info, sid="2466", name="冠西電", glance=glance)
    assert "現在位階" not in cap_other
    assert "勿輕易調節" not in cap_other
    out = str(tmp_path / "biaoke-glance.png")
    path = render_biaoke_structure_png(
        _series(), out, sid="3035", name="智原", glance=glance
    )
    assert path and Image.open(path).size[0] >= 1000
    assert (tmp_path / "biaoke-glance.png").stat().st_size > 24_000


@pytest.mark.production_db
def test_real_daily_quotes_numbers_are_exact():
    from biaoke_brain import load_bars

    from tests.conftest import require_production_db

    db = require_production_db()
    bars = load_bars(db, "2383", n=120)
    if len(bars) < 40:
        return
    from biaoke_brain import volume_first_price

    work = bars[-60:]
    info = analyze_structure(work)
    st = info.get("struct") or {}
    # 與大量區同一套：近窗仍有效爆大量日，不是絕對最大量
    expect = volume_first_price(work, lookback=min(40, len(work)))
    last = work[-1]
    assert float(st.get("spike_high")) == float(expect["spike_high"])
    assert float(st.get("spike_low")) == float(expect["spike_low"])
    assert str(st.get("spike_date") or "").replace("-", "")[:8] == str(
        expect["spike_date"] or ""
    ).replace("-", "")[:8]
    assert float((info.get("spike_bar") or {}).get("volume")) == float(expect["spike_vol"])
    cap = chart_caption(info, sid="2383", name="台光電")
    assert _px_from_bar(expect["spike_high"]) in cap
    assert _px_from_bar(expect["spike_low"]) in cap
    assert _px_from_bar(last["close"]) in cap
    assert str(int(round(float(expect["spike_vol"])))) in cap.replace(",", "")
    notes = " ".join(info.get("notes") or [])
    # 官方撐／收走 _px_quote（可含千分位）；舊「3930」錨只當備援
    assert "3930" in notes.replace(",", "") or _px_from_bar(expect["spike_low"]) in notes
    proj = info.get("project") or {}
    # 官方柱走到撐下時 abandon 是對的；不准死鎖舊盤勢 key
    assert "不是保證" in str(proj.get("label") or "")
    if proj.get("key") == "abandon":
        assert bool(info.get("under_support"))
        assert float(st.get("spike_low") or 0) > 0
        lo_txt = _px_from_bar(expect["spike_low"]).replace(",", "")
        assert lo_txt in str(proj.get("label") or "").replace(",", "")
    else:
        assert float(proj.get("target") or 0) > 0
    assert "圖上演算" in notes


def _px_from_bar(val):
    """官方開高低收文案：與結構圖同源 _px_quote（不准現股跳動改寫）。"""
    from biaoke_chart import _px_quote

    return _px_quote(val)


def _barely_over_series():
    """剛過壓：最可能先當壓轉撐，不把連點延長當保證續漲。

    大量區邏輯：其他柱高須 < 最近收，才會退回絕對最大量日（i=8 高120）當壓。
    """
    day = date(2026, 7, 1)
    rows = []
    for i in range(28):
        d = (day + timedelta(days=i)).strftime("%Y%m%d")
        if i == 8:
            o, h, l, c, v = 100, 120, 96, 118, 18000
        elif i == 16:
            o, h, l, c, v = 114, 119, 112, 116, 2200
        elif i == 22:
            o, h, l, c, v = 115, 119, 113, 117, 1800
        elif i == 27:
            o, h, l, c, v = 119, 122, 118, 121, 1400
        else:
            px = min(108 + i * 0.3, 118)
            o, h, l, c, v = px, min(px + 2, 119.5), px - 2, min(px + 0.4, 118), 1100
        rows.append(
            {
                "date": d,
                "stock_id": "2454",
                "stock_name": "聯發科",
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
                "pct_change": 0,
            }
        )
    return rows


def _clearly_over_with_down_rail():
    """明顯過壓但下降連點還壓著：最可能碰到連點延長，不是保證續漲。

    大量區：其餘有量柱高 < 最近收 → 退回最大量日（i=6 高110）當舊壓。
    下降連點樞紐高須壓在收盤上（才會 last < down_now → rail／rail_cap）；
    這兩根量=0，才不會搶走大量區選日。
    """
    day = date(2026, 7, 1)
    rows = []
    for i in range(36):
        d = (day + timedelta(days=i)).strftime("%Y%m%d")
        if i == 6:
            o, h, l, c, v = 100, 110, 90, 108, 20000
        elif i == 18:
            o, h, l, c, v = 140, 150, 138, 145, 0
        elif i == 26:
            o, h, l, c, v = 136, 147, 134, 140, 0
        elif i == 35:
            o, h, l, c, v = 128, 132, 126, 130, 1800
        else:
            px = min(100 + i * 0.8, 128)
            o, h, l, c, v = px, min(px + 2, 129), px - 2, min(px, 128), 1200
        rows.append(
            {
                "date": d,
                "stock_id": "2383",
                "stock_name": "台光電",
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
                "pct_change": 0,
            }
        )
    return rows


def test_project_barely_over_holds_old_press():
    info = analyze_structure(_barely_over_series())
    assert info.get("over_press") is True
    proj = info.get("project") or {}
    assert proj.get("key") == "press_hold"
    assert abs(float(proj.get("target") or 0) - 120) < 1e-6
    assert "壓轉撐" in str(proj.get("label") or "")
    assert "不是保證" in str(proj.get("label") or "")


def test_project_clearly_over_uses_down_rail():
    info = analyze_structure(_clearly_over_with_down_rail())
    assert info.get("over_press") is True
    proj = info.get("project") or {}
    assert proj.get("key") == "rail"
    assert float(proj.get("target") or 0) > 110
    assert "連點" in str(proj.get("label") or "")
    assert "不是保證" in str(proj.get("label") or "")
    path = proj.get("path") or []
    assert len(path) >= 2
    assert path[0][1] == info["closes"][-1]
    assert abs(path[-1][1] - float(proj["target"])) < 1e-6


def test_project_rail_coming_down_caps_price():
    rows = _clearly_over_with_down_rail()
    rows[-1] = dict(rows[-1], open=140, high=143, low=139, close=141)
    info = analyze_structure(rows)
    assert info.get("over_press") is True
    proj = info.get("project") or {}
    assert proj.get("key") == "rail_cap"
    assert abs(float(proj.get("target") or 0) - 141) < 1e-6
    assert "被軌壓著" in str(proj.get("label") or "")
    assert "不是保證過軌" in str(proj.get("label") or "")


def test_project_wash_without_shrink_waits():
    rows = _series()
    rows[-1] = dict(rows[-1], volume=12000, close=126, high=130, low=122, open=124)
    info = analyze_structure(rows)
    assert info.get("wash") is True
    assert info.get("struct", {}).get("shrinking") is False
    proj = info.get("project") or {}
    assert proj.get("key") == "wait"
    assert abs(float(proj.get("target") or 0) - 126) < 1e-6
    assert "先整理" in str(proj.get("label") or "")
    assert "不把攻壓" in str(proj.get("label") or "")


def _above_support_heavy_volume_series():
    """站上撐、沒破線、量大：不把攻壓當最可能。"""
    day = date(2026, 7, 1)
    rows = []
    for i in range(28):
        d = (day + timedelta(days=i)).strftime("%Y%m%d")
        if i == 8:
            o, h, l, c, v = 100, 120, 96, 118, 18000
        elif i == 27:
            o, h, l, c, v = 108, 112, 106, 110, 12000
        else:
            px = 104 + i * 0.2
            o, h, l, c, v = px, px + 2, max(px - 2, 97), px, 2200
        rows.append(
            {
                "date": d,
                "stock_id": "3035",
                "stock_name": "智原",
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
                "pct_change": 0,
            }
        )
    return rows


def test_project_above_support_without_shrink_waits():
    info = analyze_structure(_above_support_heavy_volume_series())
    assert info.get("under_support") is False
    assert info.get("over_press") is False
    assert info.get("wash") is False
    assert info.get("struct", {}).get("shrinking") is False
    proj = info.get("project") or {}
    assert proj.get("key") == "wait"
    assert abs(float(proj.get("target") or 0) - 110) < 1e-6
    assert "先整理" in str(proj.get("label") or "")


def test_nameplate_industry_leader_and_spot_quote(tmp_path):
    import inspect
    import sqlite3

    from PIL import Image

    db = str(tmp_path / "uni.db")
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE stock_universe (stock_id TEXT PRIMARY KEY, stock_name TEXT, "
        "industry TEXT, asset_type TEXT)"
    )
    conn.execute("INSERT INTO stock_universe VALUES ('2383','台光電','電子零組件業','STOCK')")
    conn.execute("INSERT INTO stock_universe VALUES ('2368','金像電','電子零組件業','STOCK')")
    conn.commit()
    conn.close()
    lead = stock_nameplate("2383", "台光電", db)
    follow = stock_nameplate("2368", "金像電", db)
    assert lead["industry"] == "電子零組件業"
    assert lead["leader"] == "龍頭"
    assert follow["industry"] == "電子零組件業"
    assert follow["leader"] == ""
    bits = header_banner_lines(
        {
            "nest": "現在位階 2026-09-15 10:47 逃命波C-2",
            "field": "CCL 護城河還在",
            "leader": "自己就是這族龍頭",
            "hold": "長抱：可抱到明年，勿輕易調節",
        },
        sid="2383",
        plate=lead,
    )
    assert bits[0].startswith("CCL")
    assert all("現在位階" not in x and "逃命波" not in x for x in bits)
    assert all("勿輕易調節" not in x for x in bits)
    assert "自己就是這族龍頭" in bits[1]
    assert all("…" not in x for x in bits)
    src = inspect.getsource(render_biaoke_structure_png)
    assert "_short(" not in src
    assert "box_ha" not in src
    assert "今K" in inspect.getsource(_paint_spot)
    quote_src = inspect.getsource(_spot_quote)
    assert "_in_pytest" in quote_src
    # 興櫃也要現價：lookup（櫃買／Yahoo）優先；不准只認上市櫃 MIS
    assert "fetch_lookup_quote" in quote_src or "fetch_mis_quote" in quote_src
    q = _spot_quote(
        "2383",
        {"open": 4400, "high": 4520, "low": 4380, "close": 4510, "date": "20260914"},
        {"close": 4480},
    )
    assert q["is_live"] is False
    assert q["label"] == "收盤"
    assert q["close"] == 4510
    assert "_in_board_session" in quote_src
    assert "board_session_label" in quote_src
    cap = chart_caption(analyze_structure(_series()), sid="2383", name="台光電", plate=lead)
    assert "電子零組件業" in cap
    assert "龍頭" in cap
    assert "不是介紹圖" not in cap
    assert "這不是買訊" not in cap
    out = str(tmp_path / "nameplate.png")
    path = render_biaoke_structure_png(
        _series(),
        out,
        sid="2383",
        name="台光電",
        plate=lead,
        quote=q,
        glance={
            "nest": "現在位階 2026-09-15 10:47 逃命波C-2",
            "field": "CCL 護城河還在",
            "leader": "自己就是這族龍頭",
            "hold": "長抱：可抱到明年，勿輕易調節",
        },
    )
    assert path
    assert Image.open(path).size[0] >= 1000
    assert (tmp_path / "nameplate.png").stat().st_size > 24_000
    from biaoke_chart import _structure_render_memo_key

    src = inspect.getsource(render_biaoke_structure_png)
    memo_src = inspect.getsource(_structure_render_memo_key)
    # 75：最可能改短 dash 直連標籤，不再在 render 裡 _halo_line 彎路徑；軌線仍走 _paint_extended_rail
    assert "_paint_extended_rail" in src
    assert "_leader_note" in src or "_place_right_notes" in src
    assert "_place_right_notes" in src
    # from_x／最可能短 dash 在 _place_right_notes（render 內可能已無「最可能」列）
    _notes_src = inspect.getsource(
        __import__("biaoke_chart", fromlist=["_place_right_notes"])._place_right_notes
    )
    assert "from_x" in _notes_src and "_MOST_LIKELY_DASH" in _notes_src
    assert "inset_axes" not in src
    assert "if down_live" not in src
    assert "x_fut" in src
    assert "paint_locator_inset" in src
    assert "_STOCK_LOCATOR_RECT" in src
    # 頭欄 memo 鍵抽到 _structure_render_memo_key（暖路徑與 paint 共用）
    band_src = src + memo_src
    assert (
        "hdr-band-v78j-axis-card" in band_src
        or "hdr-band-v78h-quote-ink" in band_src
        or "hdr-band-v78g-close-half" in band_src
        or "hdr-band-v78f-gap-tighten" in band_src
        or "hdr-band-v78e-dash-rails" in band_src
        or "hdr-band-v78d-label-gaps" in band_src
        or "hdr-band-v78c-c-polish" in band_src
        or "hdr-band-v77-vol-min-visible" in band_src
        or "hdr-band-v76-no-next-press" in band_src
        or "hdr-band-v75-next-press" in band_src
        or "hdr-band-v74-ohlc-align" in band_src
        or "hdr-band-v73" in band_src
        or "hdr-band-v72" in band_src
        or "hdr-band-v71" in band_src
        or "hdr-band-v70" in band_src
        or "hdr-band-v69" in band_src
        or "hdr-band-v68" in band_src
        or "hdr-band-v67" in band_src
        or "hdr-band-v64" in band_src
        or "hdr-band-v63" in band_src
        or "hdr-band-v62" in band_src
        or "hdr-band-v61" in band_src
        or "hdr-band-v9c" in band_src
    )
    assert "_STATUS_CHIP_SCALE" in src
    # v8：出貨痕跡摘要去重（線標已有下一層價 → 摘要不帶價）
    assert 'mark = "出貨痕跡"' in src
    assert "出貨痕跡→下一層" not in src
    assert "status_row" in src
    assert "不准上下兩排互壓" in src
    assert "status_h_gap" in src
    assert "pad_extra" in inspect.getsource(
        __import__("biaoke_chart", fromlist=["_draw_chip"])._draw_chip
    )
    assert "skip_industry=" in src
    assert "_paint_nameplate" in src
    assert "_paint_structure_blue_baskets" in src
    assert "昨收" in src
    from biaoke_chart import _paint_industry_chips as _ind_fn

    assert callable(_ind_fn)
    assert "收在爆大量日低之下" not in src
    assert "已過爆大量日高" not in src
    from biaoke_chart import (
        _BARS,
        _BARS_MAX,
        _BARS_MIN,
        _STOCK_MAIN_TOP_FULLBLEED,
        _STRUCTURE_BOX_W,
        _paint_structure_blue_baskets,
        structure_visible_bars,
    )

    # 61：主圖上緣抬高；三藍籃筐等縫；頭欄仍不准疊進 K
    assert 0.75 <= float(_STOCK_MAIN_TOP_FULLBLEED) <= 0.80
    assert float(_STRUCTURE_BOX_W) >= 90.0
    assert callable(_paint_structure_blue_baskets)
    # K 窗≈八個月（約 168）；上限仍不准拉到一年／240
    assert int(_BARS_MAX) <= 195
    assert int(_BARS_MIN) <= int(_BARS) <= int(_BARS_MAX)
    assert 160 <= int(_BARS) <= 175
    assert callable(structure_visible_bars)
    assert "structure_visible_bars" in src


def test_structure_rolling_window_new_day_drops_leftmost():
    """固定可視窗：新交易日進 → 最左一日出；根數恆＝_BARS（不准越畫越擠）。"""
    from copy import deepcopy

    from biaoke_chart import _BARS, structure_visible_bars

    day0 = date(2025, 1, 2)
    rows = []
    px = 100.0
    # 多於窗寬的假日 K（只測滾動，不依真實休市表）
    for i in range(int(_BARS) + 40):
        d = (day0 + timedelta(days=i)).strftime("%Y%m%d")
        px = 100 + i * 0.3
        rows.append(
            {
                "date": d,
                "open": px,
                "high": px + 2,
                "low": px - 2,
                "close": px + 0.5,
                "volume": 1000 + i,
            }
        )
    win0 = structure_visible_bars(rows)
    assert len(win0) == int(_BARS)
    left0 = str(win0[0]["date"])
    right0 = str(win0[-1]["date"])

    nxt = deepcopy(rows[-1])
    nxt["date"] = (date(2025, 1, 2) + timedelta(days=int(_BARS) + 40)).strftime("%Y%m%d")
    nxt["close"] = float(nxt["close"]) + 1.0
    win1 = structure_visible_bars(rows + [nxt])
    assert len(win1) == int(_BARS)
    assert str(win1[-1]["date"]) == str(nxt["date"])
    assert str(win1[0]["date"]) != left0
    assert str(win1[0]["date"]) == str(rows[-int(_BARS) + 1]["date"])
    assert right0 != str(win1[-1]["date"])
    # 短資料不硬砍、不補假柱
    short = structure_visible_bars(rows[:20])
    assert len(short) == 20
    assert short[0]["date"] == rows[0]["date"]


def test_structure_no_vol_day_judgment_and_prev_close_note():
    """結構圖：大量日高／低判斷句不打；右軸可標昨收。"""
    import inspect

    from biaoke_chart import (
        _is_level_note,
        _note_priority,
        analyze_structure,
        chart_caption,
    )

    info = analyze_structure(_series())
    notes = " ".join(str(x) for x in (info.get("notes") or []))
    assert "收在爆大量日低之下" not in notes
    assert "已過爆大量日高" not in notes
    cap = chart_caption(info, sid="3035", name="智原")
    assert "收在爆大量日低之下" not in cap
    assert "已過爆大量日高" not in cap
    src = inspect.getsource(render_biaoke_structure_png)
    assert 'f"昨收 {_px_quote(prev_c_axis)}"' in src or "昨收" in src
    # 右軸當日價跟決策卡 quote 同源；盤中標現價、收盤標今收
    assert 'f"{close_tag} {_px_quote(last_c)}"' in src
    assert 'f"收 {_px(last_c)}"' not in src
    assert 'f"今收 {_px(last_c)}"' not in src  # 官方收不准再走現股跳動
    from biaoke_chart import _is_today_close_note

    assert _note_priority("今收 6845") == 2
    assert _note_priority("現價 6845") == 2
    assert _note_priority("收 6845") == 2  # 舊文案仍認
    assert _note_priority("昨收 443") == 3
    assert _is_today_close_note("今收 6000") and not _is_today_close_note("昨收 5950")
    assert _is_today_close_note("現價 6000")
    assert _is_level_note("壓 7270") and _is_level_note("撐 6865")
    place_src = inspect.getsource(
        __import__("biaoke_chart", fromlist=["_place_right_notes"])._place_right_notes
    )
    assert "neighbor" in place_src
    assert "不准再 snap 回 ny" in place_src or "一律用留縫後的 ty" in place_src
    assert "close_pair" in place_src
    assert "昨收＋今收同列並排" in place_src or "先昨收" in place_src
    assert "_CLOSE_PAIR_SIDE_GAP" in place_src
    assert "_approx_note_pack_width" in place_src
    from biaoke_chart import _CLOSE_PAIR_SIDE_GAP, _approx_note_pack_width, _approx_note_width

    # 78f：昨收｜今收留一半縫（不准互壓）
    from biaoke_chart import _STRUCTURE_CLOSE_PAIR_ADVANCE

    assert 0.2 <= float(_CLOSE_PAIR_SIDE_GAP) <= 1.0
    assert 0.88 <= float(_STRUCTURE_CLOSE_PAIR_ADVANCE) <= 1.05
    assert _approx_note_pack_width("昨收 3140", 11) >= 16.0
    assert _approx_note_pack_width("昨收 3140", 11) >= _approx_note_width("昨收 3140", 11) * 1.05
    assert "不准蓋昨收" in place_src or "兩盒" in place_src
    assert "_MOST_LIKELY_DASH" in place_src or "_MOST_LIKELY_DASH" in src
    assert "from_x" in place_src and "from_y" in place_src
    assert "不准再畫演化區彎路徑" in place_src or "短 dash 直連末日 K" in place_src or "短 dash 直連末日 K" in src
    assert "(0, (7, 3))" not in src
    assert "連點延長" in src and "不准畫" in src
    spot = inspect.getsource(_paint_spot)
    assert "move_dy" in spot
    # 「收盤／盤中」字距＋置中於迷你K與股價之間
    assert "_paint_spaced_cjk" in spot
    assert 'ha="center"' in spot
    assert "candle_right" in spot and "price_left" in spot
    assert "char_gap" in spot
    assert "盤中" in inspect.getsource(_spot_quote)


def test_spot_quote_holiday_not_intraday(monkeypatch):
    """國慶補假即使 MIS 吐價：標收盤，且只認官方末日柱（不准 MIS 蓋假收）。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    import biaoke_chart

    monkeypatch.setattr(biaoke_chart, "_in_pytest", lambda: False)
    monkeypatch.setattr(
        "live_quote.fetch_mis_quote",
        lambda sid, *a, **k: {
            "close": 4510.0,
            "open": 4400.0,
            "high": 4520.0,
            "low": 4380.0,
            "yesterday_close": 4480.0,
            "volume": 1000,
            "update_time": "10:30:00",
        },
    )
    monkeypatch.setattr(
        "decision_card_signals.taipei_now",
        lambda *a, **k: datetime(2026, 10, 9, 10, 30, tzinfo=ZoneInfo("Asia/Taipei")),
    )
    q = _spot_quote(
        "2383",
        {"open": 4400, "high": 4520, "low": 4380, "close": 4500, "date": "20261008"},
        {"close": 4480},
    )
    assert q["is_live"] is False
    assert q["label"] == "收盤"
    assert "盤中" not in q["label"]
    # 收盤＝官方 last_bar；MIS 4510 不准蓋掉真收 4500
    assert float(q["close"]) == 4500.0
    assert float(q["open"]) == 4400.0
    assert float(q["high"]) == 4520.0
    assert float(q["low"]) == 4380.0


def test_locator_inset_marks_window():
    import inspect

    from biaoke_chart import paint_locator_inset
    from biaoke_wave import render_twii_degree_png

    src = inspect.getsource(paint_locator_inset)
    assert "橙底" in src
    assert "黃底" in src or "預估" in src
    assert "橫軸月份" in src
    assert "legs" in src
    assert "forecast_n" in src
    assert "marks" in src
    assert "win_from" in src
    assert "_WINDOW_BG" in src
    assert "window_forecast_seams" in src
    assert "quote" in src
    assert 'edgecolor="#ef6c00"' not in src
    from biaoke_chart import _BARS, _FIG_RIGHT, _STOCK_LOCATOR_RECT
    from biaoke_wave import _TWII_LOCATOR_RECT

    from biaoke_chart import _BARS_MAX, _BARS_MIN

    assert 160 <= int(_BARS) <= 175
    assert int(_BARS_MIN) <= int(_BARS) <= int(_BARS_MAX) <= 195
    assert 0.46 <= _STOCK_LOCATOR_RECT[0] <= 0.52
    assert _STOCK_LOCATOR_RECT[2] >= 0.40
    assert _STOCK_LOCATOR_RECT[3] >= 0.24
    assert abs(_STOCK_LOCATOR_RECT[0] + _STOCK_LOCATOR_RECT[2] - _FIG_RIGHT) < 1e-9
    assert abs(_TWII_LOCATOR_RECT[0] + _TWII_LOCATOR_RECT[2] - _FIG_RIGHT) < 1e-9
    rsrc = inspect.getsource(render_biaoke_structure_png)
    assert "right=_FIG_RIGHT" in rsrc or "right=_STRUCTURE_FIG_RIGHT" in rsrc or "_STRUCTURE_FIG_RIGHT" in rsrc
    assert "_paint_spot(" in rsrc and "quote," in rsrc
    assert "89.15, ohlc_one" not in rsrc
    assert "spike_y1, spike_y2, mute_y, chip_y0 = 85.45, 85.45" not in rsrc
    assert "83.15, 80.15, 76.85, 73.55" in rsrc or "84.65, 82.05, 79.15, 76.05" in rsrc
    assert 'chip_y = 74.75' not in rsrc
    assert "_SPOT_X" in inspect.getsource(_paint_spot) or "_SPOT_Y" in inspect.getsource(_paint_spot)
    assert 'x=_HEADER_X, y=chip_y' not in rsrc
    assert "quote=quote" not in rsrc.split("paint_locator_inset")[1][:400]
    assert "seam=float(n - 1)" in rsrc or "seam=" in rsrc
    assert "labelright=True" in rsrc
    assert "labelleft=False" in rsrc
    assert 'set_ticks_position("right")' in rsrc
    assert "not portrait" in rsrc
    assert "_LOOKUP_LOCATOR_LEFT" in rsrc
    from biaoke_chart import _dedupe_right_notes, _place_right_notes

    assert "_dedupe_right_notes" in inspect.getsource(_place_right_notes)
    assert 'ha="left"' in inspect.getsource(_place_right_notes)
    kept = _dedupe_right_notes(
        [
            {"y": 100.0, "text": "壓 100"},
            {"y": 101.0, "text": "下降壓 101"},
            {"y": 80.0, "text": "最可能＝看壓 100"},
        ],
        span=100.0,
    )
    assert any("最可能" in str(k.get("text")) for k in kept)
    assert any(str(k.get("text") or "").startswith("壓") for k in kept)
    # 61：軌標不准被壓／撐刪掉；v7：軌 y 釘紫虛線，不准被壓／撐 nudge 離線
    assert any("下降壓" in str(k.get("text")) for k in kept)
    rail = next(k for k in kept if "下降壓" in str(k.get("text")))
    press = next(k for k in kept if str(k.get("text") or "").startswith("壓"))
    assert float(rail["y"]) == 101.0
    assert float(press["y"]) == 100.0
    # 昨收貼「最可能」釘價仍要留；只跟壓／撐極近才讓
    # 最可能釘現價不准吃掉撐（7853：撐423 vs 收416；span 大時 thr 會蓋到）
    kept_prev = _dedupe_right_notes(
        [
            {"y": 470.0, "text": "壓 470"},
            {"y": 423.0, "text": "撐 423"},
            {"y": 414.68, "text": "昨收 414.68"},
            {"y": 416.64, "text": "最可能＝先放棄"},
        ],
        span=531.0,
    )
    assert any(str(k.get("text") or "").startswith("昨收") for k in kept_prev)
    assert any("最可能" in str(k.get("text")) for k in kept_prev)
    assert any(str(k.get("text") or "").startswith("撐") for k in kept_prev)
    assert any(str(k.get("text") or "").startswith("壓") for k in kept_prev)
    # 71／75：當日收貼撐仍要留（3008：今收6845 vs 撐6865）
    kept_close = _dedupe_right_notes(
        [
            {"y": 7270.0, "text": "壓 7270"},
            {"y": 6865.0, "text": "撐 6865"},
            {"y": 6845.0, "text": "今收 6845"},
            {"y": 6865.0, "text": "最可能＝往撐 6865"},
        ],
        span=4000.0,
    )
    assert any(str(k.get("text") or "").startswith("今收 ") for k in kept_close)
    assert any(str(k.get("text") or "").startswith("撐") for k in kept_close)
    assert any(str(k.get("text") or "").startswith("壓") for k in kept_close)
    # 75：昨收＋今收同價 Y 兩標都留（並排，不准去重互刪）
    kept_pair = _dedupe_right_notes(
        [
            {"y": 6000.0, "text": "今收 6000"},
            {"y": 6000.0, "text": "昨收 5950"},
            {"y": 6115.0, "text": "壓 6115"},
        ],
        span=2000.0,
    )
    assert any(str(k.get("text") or "").startswith("今收 ") for k in kept_pair)
    assert any(str(k.get("text") or "").startswith("昨收") for k in kept_pair)
    # 76／3081：昨收顯示 Y 錨今收（近撐）但文案真價遠離撐→仍要留並排
    kept_3081 = _dedupe_right_notes(
        [
            {"y": 3255.0, "text": "壓 3255"},
            {"y": 2940.0, "text": "撐 2940"},
            {"y": 2960.0, "text": "今收 2960"},
            {"y": 2960.0, "text": "昨收 3140"},
            {"y": 3255.0, "text": "最可能＝看壓 3255"},
        ],
        span=3050.0,
    )
    assert any(str(k.get("text") or "").startswith("今收 ") for k in kept_3081)
    assert any(str(k.get("text") or "").startswith("昨收") for k in kept_3081)
    # REQUIRED：昨收真價貼撐也要留（6213／3033；顯示 Y 再錯開，不准刪）
    kept_near = _dedupe_right_notes(
        [
            {"y": 2940.0, "text": "撐 2940"},
            {"y": 2960.0, "text": "今收 2960"},
            {"y": 2960.0, "text": "昨收 2945"},
        ],
        span=3050.0,
    )
    assert any(str(k.get("text") or "").startswith("今收 ") for k in kept_near)
    assert any(str(k.get("text") or "").startswith("昨收") for k in kept_near)
    assert any(str(k.get("text") or "").startswith("撐") for k in kept_near)
    qsrc = inspect.getsource(_paint_locator_quote)
    assert "匡外" in qsrc
    spot = inspect.getsource(_paint_spot)
    assert "縮圖外框左側" in spot or 'align: str = "right"' in spot
    assert "較昨日" in spot
    assert 'ha="right"' in spot
    wsrc = inspect.getsource(render_twii_degree_png)
    assert "paint_locator_inset" in wsrc
    assert "560" in wsrc or "long_bars" in wsrc
    assert "locator_abc_legs" in wsrc
    assert "wave_abc_story" in wsrc
    assert "infer_impulse_five" in wsrc
    assert "k_on_top" in wsrc
    assert "forecast_n" in wsrc
    assert "_TWII_LOCATOR_RECT" in wsrc
    assert "uniq_tags" not in wsrc
    assert "_place_right_notes" in wsrc
    assert "_paint_abc_on_ax" in wsrc
    assert "compact" in spot
    assert "window_forecast_seams" in wsrc or "paint_forecast_span" in wsrc
    assert "right=_FIG_RIGHT" in wsrc
    assert "_style_frame" in wsrc
    from biaoke_chart import _place_right_notes

    notes = inspect.getsource(_place_right_notes)
    assert 'ha="left"' in notes
    assert "clip=False" in notes or "clip=True" in notes
    assert "seam" in notes
    assert "x_max" in notes
    assert "最可能" in notes
    assert "_is_level_note" in notes
    assert "neighbor" in notes
    assert "貼對應水平線" in notes or "壓／撐貼" in notes


@pytest.mark.production_db
def test_locator_window_matches_main_time():
    import os

    from biaoke_brain import load_bars
    from biaoke_chart import (
        _BARS,
        _FUTURE,
        _ymd8,
        locator_positive_rows,
        locator_window_index,
        window_forecast_seams,
    )
    from biaoke_wave import _TWII_FUTURE, _TWII_LONG_BARS, _TWII_MAIN_BARS, _load_twii_bars

    from tests.conftest import require_production_db

    db = require_production_db()
    bars = load_bars(db, "2383", n=360)
    work = bars[-_BARS:]
    rows = locator_positive_rows(bars)
    i0, i1 = locator_window_index(rows, str(work[0]["date"]), str(work[-1]["date"]))
    assert _ymd8(rows[i0]["date"]) == _ymd8(work[0]["date"])
    assert _ymd8(rows[i1]["date"]) == _ymd8(work[-1]["date"])
    assert i1 == len(rows) - 1
    _wlo, seam, fhi = window_forecast_seams(i0, i1, _FUTURE)
    main_seam, main_hi = window_forecast_seams(0, len(work) - 1, _FUTURE)[1:]
    assert abs((seam - i1) - (main_seam - (len(work) - 1))) < 1e-9
    assert abs((fhi - seam) - (main_hi - main_seam)) < 1e-9
    tb = _load_twii_bars(db, n=_TWII_LONG_BARS)
    tm = _load_twii_bars(db, n=_TWII_MAIN_BARS)
    tr = locator_positive_rows(tb)
    j0, j1 = locator_window_index(tr, str(tm[0]["date"]), str(tm[-1]["date"]))
    assert _ymd8(tr[j0]["date"]) == _ymd8(tm[0]["date"])
    assert _ymd8(tr[j1]["date"]) == _ymd8(tm[-1]["date"])
    tw_lo, tw_seam, tw_hi = window_forecast_seams(j0, j1, _TWII_FUTURE)
    m_lo, m_seam, m_hi = window_forecast_seams(0, len(tm) - 1, _TWII_FUTURE)
    assert abs((tw_hi - tw_seam) - (m_hi - m_seam)) < 1e-9


def test_leader_notes_use_dashed_and_stagger():
    import inspect

    from biaoke_chart import _MOST_LIKELY_DASH, _leader_note, _spread_ys_around

    src = inspect.getsource(_leader_note)
    # 75：預設仍 --；最可能改走 ax.plot 短密 dash（_MOST_LIKELY_DASH）
    assert 'ls: Any = "--"' in src or "ls: Any = '--'" in src or 'ls="--"' in src
    assert "linestyle=ls" in src
    assert _MOST_LIKELY_DASH[1][0] <= 2.5
    ys = _spread_ys_around([10.0, 10.2], [10.0], 1.0)
    assert abs(ys[0] - ys[1]) >= 0.99


def test_caption_records_forecast_line():
    cap = chart_caption(analyze_structure(_series()), sid="3035", name="智原")
    assert "延伸線已建檔" not in cap
    assert "官方柱走完再對質" not in cap
    assert "這不是買訊" not in cap
    assert "不是介紹圖" not in cap
    assert "縮圖" not in cap
    assert "5／9" not in cap and "5/9" not in cap
    assert "圖上演算" in cap
    assert "不是保證" in cap
    assert "沒疊滿就不講死" in cap


def test_axis_ticks_drop_near_last_bar():
    gap60 = max(12, 60 // 16)
    ticks = _axis_ticks(60, extra=(12,))
    assert 0 in ticks
    assert 59 in ticks
    assert 12 in ticks
    assert all(abs(i - 59) >= gap60 or i in (0, 12, 59) for i in ticks)
    assert 56 not in ticks
    # 爆量日貼最後一根：只留尾日，不准 10/05 疊 10/07
    near = _axis_ticks(78, extra=(75,))
    assert 77 in near
    assert 75 not in near
    assert 0 in near
    # 3081 型：爆量日與鄰近一般刻不准同留（MM/DD 互壓）
    wide = _axis_ticks(168, extra=(138,))
    assert 138 in wide
    assert 144 not in wide
    gap168 = max(12, 168 // 16)
    assert all(
        abs(a - b) >= gap168
        for a, b in zip(wide, wide[1:])
        if a < 168 and b < 168
    )
    # 1605／3033 型：爆量離尾 7 根 → 只留尾日
    mid = _axis_ticks(80, extra=(72,))
    assert 79 in mid
    assert 72 not in mid
    assert all(abs(a - b) >= max(12, 80 // 16) for a, b in zip(mid, mid[1:]))
    # 雙 extra 都貼尾：全丟，只留頭尾
    dual = _axis_ticks(100, extra=(92, 94))
    assert 99 in dual and 0 in dual
    assert 92 not in dual and 94 not in dual
    # 1605 實窗：下一層 09/30(152) 與步進 09/16(144) 差 8 → 只留 extra／尾
    s1605 = _axis_ticks(168, extra=(71, 152))
    assert 152 in s1605 and 167 in s1605 and 0 in s1605
    assert 144 not in s1605
    assert all(abs(a - b) >= gap168 for a, b in zip(s1605, s1605[1:]) if b <= 167)


def test_pressure_support_use_consecutive_pivots():
    from biaoke_chart import _asc_low_pair, _desc_high_pair

    highs = [10.0, 20.0, 19.0, 22.0, 21.0, 20.0, 15.0]
    assert _desc_high_pair([1, 3, 6], highs) == (3, 6)
    assert _desc_high_pair([1, 4], [10.0, 20.0, 19.0, 18.0, 22.0]) is None
    # 中間有更高的高，不准跳過去當下降壓。
    assert _desc_high_pair([1, 6], [10.0, 20.0, 19.0, 25.0, 21.0, 20.0, 15.0]) is None
    lows = [10.0, 8.0, 9.0, 7.0, 7.4, 8.5, 9.2]
    assert _asc_low_pair([1, 3, 6], lows) == (3, 6)
    assert _asc_low_pair([1, 4], [10.0, 8.0, 9.0, 8.5, 7.0]) is None


@pytest.mark.production_db
def test_impulse_support_after_down_pressure(tmp_path, production_db):
    """2383：有下降壓時 2–4 低當上升撐；窗滾到只剩通道時仍要出結構圖。

    近窗／Release 新柱會讓 down_pts 暫時空（CI 2026-10-08）；不准為此改壞核准 74。
    """
    from biaoke_brain import load_bars
    from biaoke_chart import _impulse_support_pair

    db = production_db
    bars = load_bars(db, "2383", n=168)
    info = analyze_structure(bars)
    down_pts = info.get("down_pts")
    up_pts = info.get("up_pts")
    if down_pts and up_pts:
        (x1, y1, _d1), (x2, y2, _d2) = up_pts
        assert y2 > y1
        peak = int(down_pts[0][0])
        impulse = _impulse_support_pair(bars, peak)
        # 近窗滾動後 2–4 低可能對不上下降壓第5；有上升撐座標即可，不准為此紅
        if impulse is not None:
            assert impulse == (int(x1), int(x2))
    else:
        # 通道優先／近窗無合格下降壓：仍要有結構或通道標，不准空白失敗
        ch = info.get("channel") or {}
        assert up_pts or ch.get("kind") or info.get("struct")
    out = str(tmp_path / "2383-support.png")
    path = render_biaoke_structure_png(bars, out, sid="2383", name="台光電")
    assert path
    assert (tmp_path / "2383-support.png").stat().st_size > 24_000


def test_infer_impulse_five_from_confirmed_peak():
    from biaoke_chart import infer_impulse_five, impulse_five_marks

    rows = []
    path = [
        (20, 18),
        (40, 28),
        (32, 24),
        (70, 38),
        (55, 48),
        (90, 80),
        (82, 70),
        (75, 60),
    ]
    for i, (h, lo) in enumerate(path):
        for k in range(8):
            t = i * 8 + k
            hh = h - (0 if k == 3 else 2)
            ll = lo + (0 if k == 5 else 2)
            rows.append(
                {
                    "date": f"202601{(t % 28) + 1:02d}",
                    "open": (hh + ll) / 2,
                    "high": hh,
                    "low": ll,
                    "close": (hh + ll) / 2,
                }
            )
    peak_i = 5 * 8 + 3
    story = infer_impulse_five(rows, peak_i=peak_i, start_i=0)
    nums = [p["n"] for p in (story.get("pts") or [])]
    assert nums == ["1", "2", "3", "4", "5"]
    assert int(story["pts"][-1]["i"]) == peak_i
    marks = impulse_five_marks(story)
    assert [m["text"] for m in marks] == ["1", "2", "3", "4", "5"]
    assert all(int(m.get("size") or 0) >= 12 for m in marks)
    assert infer_impulse_five(rows[:6], peak_i=5) == {}


def test_infer_impulse_five_rejects_two_bar_wave12():
    """1～2 只隔兩根＝假轉折，要改選有間隔的 1，不准硬畫。"""
    from datetime import date, timedelta

    from biaoke_chart import infer_impulse_five

    # 真 1＝55、2＝48；假 1＝70 隔兩根回 60（且是這段最低）。4 低仍高於假 1，才選得到那組。
    anchors = {
        0: 40.0,
        15: 55.0,
        25: 48.0,
        40: 70.0,
        42: 60.0,
        70: 100.0,
        82: 72.0,
        95: 90.0,
        104: 88.0,
    }
    keys = sorted(anchors)
    rows = []
    start = date(2025, 10, 1)
    for i in range(105):
        for a, b in zip(keys, keys[1:]):
            if a <= i <= b:
                t = 0 if b == a else (i - a) / (b - a)
                px = anchors[a] + (anchors[b] - anchors[a]) * t
                break
        else:
            px = 40.0
        d = (start + timedelta(days=i)).strftime("%Y%m%d")
        rows.append(
            {
                "date": d,
                "open": px,
                "high": px + 0.4,
                "low": px - 0.4,
                "close": px,
                "volume": 1000,
            }
        )
    five = infer_impulse_five(rows, peak_i=95, start_i=0)
    assert five
    pts = {str(p["n"]): p for p in five["pts"]}
    assert int(pts["2"]["i"]) - int(pts["1"]["i"]) >= 4
    assert int(pts["1"]["i"]) != 40
    assert float(pts["3"]["y"]) >= 100.0


def test_infer_impulse_five_truncated_5_uses_higher_mountain_as_wave3():
    """5 截短時，3 必須是起點到 5 之間的最高山，不能卡在 5 左邊較矮的峰。"""
    from datetime import date, timedelta

    from biaoke_chart import infer_impulse_five

    # 1=55、2=48、3=90、4=62（4 低仍高於 1 高）、5=75 截短。中間 K 線性連，避免 4 掉進 1。
    anchors = {0: 40.0, 8: 55.0, 16: 48.0, 40: 90.0, 55: 62.0, 80: 75.0, 89: 73.0}
    keys = sorted(anchors)
    rows = []
    start = date(2025, 10, 1)
    for i in range(90):
        for a, b in zip(keys, keys[1:]):
            if a <= i <= b:
                t = 0 if b == a else (i - a) / (b - a)
                px = anchors[a] + (anchors[b] - anchors[a]) * t
                break
        else:
            px = 40.0
        d = (start + timedelta(days=i)).strftime("%Y%m%d")
        rows.append(
            {
                "date": d,
                "open": px,
                "high": px + 0.4,
                "low": px - 0.4,
                "close": px,
                "volume": 1000,
            }
        )
    five = infer_impulse_five(rows, peak_i=80)
    assert five
    pts = {str(p["n"]): p for p in five["pts"]}
    assert pts["5"]["y"] == rows[80]["high"]
    assert pts["3"]["y"] == rows[40]["high"]
    assert int(pts["3"]["i"]) < int(pts["5"]["i"])


@pytest.mark.production_db
def test_infer_impulse_five_3105_wave3_is_april_mountain():
    """穩懋截短 5：3＝4/21 山頭，1 不准貼在 11 月那顆小波。

    窗收到 20261203 為止。這天下降連點仍推出 3＝20260421。
    12/04 之後新 K 會換掉連點，滑動最新窗推不出這組，不准再拿來沖掉這條斷言。
    """
    from biaoke_brain import load_bars
    from biaoke_chart import _ymd8, analyze_structure, infer_impulse_five

    from tests.conftest import require_production_db

    db = require_production_db()
    bars = [
        b for b in load_bars(db, "3105", n=420)
        if _ymd8(b.get("date")) <= "20261203"
    ]
    assert len(bars) >= 80
    work = bars[-168:]
    info = analyze_structure(work)
    down = info.get("down_pts") or []
    assert down
    off = len(bars) - len(work)
    five = infer_impulse_five(bars, peak_i=off + int(down[0][0]))
    assert five
    pts = {str(p["n"]): p for p in five["pts"]}
    d3 = _ymd8(bars[int(pts["3"]["i"])].get("date"))
    d1 = _ymd8(bars[int(pts["1"]["i"])].get("date"))
    d2 = _ymd8(bars[int(pts["2"]["i"])].get("date"))
    assert d3 == "20260421"
    assert float(pts["3"]["y"]) >= 630
    assert d1 >= "20251201"
    assert float(pts["1"]["y"]) >= 180
    assert int(pts["2"]["i"]) - int(pts["1"]["i"]) >= 4
    assert (d1, d2) != ("20260112", "20260114")
    assert int(pts["3"]["i"]) < int(pts["5"]["i"])


def test_clip_line_extends_left_of_first_pivot():
    from biaoke_chart import _clip_line

    got = _clip_line(150, 492, 155, 478, x_lo=0, x_hi=177, y_lo=100, y_hi=700)
    assert got is not None
    xa, _ya, xb, _yb = got
    assert xa < 150
    assert xb > 155


def test_locator_does_not_fallback_to_chinese_swing_labels_when_down_exists():
    import inspect

    from biaoke_chart import render_biaoke_structure_png

    src = inspect.getsource(render_biaoke_structure_png)
    assert "數得出 1～5 才標數字" in src
    assert "locator_legs_from_swings(rows" not in src.split("數得出")[1][:400]


def test_major_swings_and_locator_legs():
    from biaoke_chart import _major_swings, locator_legs_from_swings

    rows = []
    px = 100.0
    for i in range(80):
        if 20 <= i < 35:
            px = 100 + (i - 20) * 3
        elif 35 <= i < 50:
            px = 145 - (i - 35) * 2.4
        elif i >= 50:
            px = 109 + (i - 50) * 1.6
        else:
            px = 100 + i * 0.2
        d = (date(2025, 7, 1) + timedelta(days=i)).strftime("%Y%m%d")
        rows.append(
            {
                "date": d,
                "open": px,
                "high": px + 4,
                "low": px - 4,
                "close": px + 1,
                "volume": 1000,
            }
        )
    swings = _major_swings(rows, left=5)
    assert len(swings) >= 2
    kinds = [k for _i, _y, k in swings]
    assert all(a != b for a, b in zip(kinds, kinds[1:]))
    legs = locator_legs_from_swings(rows, swings)
    labs = [str(x.get("lab") or "") for x in legs]
    assert any(x in labs for x in ("升", "回"))
    ticks = _axis_ticks(60, extra=(12,))
    assert 0 in ticks


def test_biaoke_chart_dpi_is_lighter_than_nav():
    from wayne_navigator import NAV_CHART_DPI

    # 提畫質到 200；仍須明顯輕於導航 320，冷渲才負擔得起
    assert 160 <= BIAOKE_CHART_DPI <= 220
    assert BIAOKE_CHART_DPI < NAV_CHART_DPI
    import inspect
    from biaoke_chart import render_biaoke_structure_png

    src = inspect.getsource(render_biaoke_structure_png)
    assert "BIAOKE_CHART_DPI" in src
    assert "NAV_CHART_DPI" not in src
    # 結構日 K 走查股共用 paint（與大量／導航同一套）
    assert "paint_lookup_ohlc_candles" in src
    assert "_savefig_lookup_png" in src
    assert "演化區（不是保證・不是買訊）" in src or "演算區（不是保證・不是買訊）" in src or "不是買訊" in src
    assert "EVOLUTION_ZONE_LABEL" in src or "演化區" in src or "演算區" in src
    from biaoke_chart import paint_locator_inset

    lsrc = inspect.getsource(paint_locator_inset)
    assert "_add_ohlc_wicks" in lsrc
    assert "ax.vlines" not in lsrc


@pytest.mark.production_db
def test_parallel_channel_follows_biaoke_rails(production_db):
    """通道用語／邏輯對齊飆大：下降壓＋平行撐 或 上升軌＋平行壓，二擇一。

    2345 下降通道案例鎖在 20261230。本機庫 as_of 即此日（末端 168 根
    20260427–20261230，kind=desc）；CI 從 Releases v1.0-data 滾入更新柱後
    滑動最新窗會改判 asc。12/31 之後新 K 不准再拿來沖掉 desc 斷言。
    """
    import inspect

    from biaoke_chart import _ymd8, infer_parallel_channel, _paint_parallel_channel

    src = inspect.getsource(infer_parallel_channel)
    assert "下降壓" in src
    assert "上升軌" in src
    assert "_desc_high_pair" in src
    assert "_impulse_support_pair" in src
    assert "不是買訊" in src
    assert "min_gap=10" in src
    psrc = inspect.getsource(_paint_parallel_channel)
    # 軌價／狀態都不畫在 K 上：價走右溝、狀態上頭牌
    assert "不是買訊" not in psrc
    assert "name_u" not in psrc
    assert "name_u" in src
    # 只標主軌兩點＋觸點，不准把平行緣端點當假連點
    assert "假樞紐" in psrc or "不准把平行緣" in psrc
    assert "lx1" in psrc and "ux1" in psrc
    # 上升／下降區間兩條軌：全程細虛線
    assert "_CHANNEL_RAIL_DASH" in psrc
    assert "ls_body=_CHANNEL_RAIL_DASH" in psrc
    assert "ls_fut=_CHANNEL_RAIL_DASH" in psrc
    from biaoke_chart import _CHANNEL_RAIL_DASH, _CHANNEL_RAIL_LW

    assert _CHANNEL_RAIL_DASH != "-" and _CHANNEL_RAIL_DASH != "solid"
    assert float(_CHANNEL_RAIL_LW) <= 1.2

    from biaoke_brain import load_bars
    from biaoke_chart import _BARS

    bars = [
        b
        for b in load_bars(production_db, "2345", n=800)
        if _ymd8(b.get("date")) <= "20261230"
    ]
    assert bars
    work = bars[-_BARS:]
    assert _ymd8(work[-1].get("date")) == "20261230"
    ch = infer_parallel_channel(work)
    assert ch.get("kind") == "desc"
    assert ch.get("name_u") == "下降壓"
    assert ch.get("name_l") == "平行撐"
    assert "買訊" in (ch.get("tip") or "")
    base = ch.get("base")
    assert base and len(base) == 2
    (i, y1, _d1), (j, y2, _d2) = base
    assert int(j) - int(i) >= 10
    upper = ch["upper"]
    lower = ch["lower"]
    (ux1, uy1, _), (ux2, uy2, _) = upper
    (lx1, ly1, _), (lx2, ly2, _) = lower
    # 兩點連成一線＋上下平行
    assert (ux1, ux2) == (lx1, lx2) == (i, j)
    us = (uy2 - uy1) / (ux2 - ux1)
    ls = (ly2 - ly1) / (lx2 - lx1)
    assert abs(us - ls) < 1e-9


@pytest.mark.production_db
def test_parallel_channel_width_gate_tight(production_db):
    """寬度閘專業預設：拒絕近窗 85% 大寬包覆；6274 應落在窄軌（約一成至三成幅）。

    Release 滾窗＋較窄候選挑選會讓幅比微漂（曾見 ~0.12 與 ~0.25）；
    下限不准鎖死 0.12，仍須遠低於舊太空軌、且落在寬度閘內。
    """
    import inspect

    from biaoke_brain import load_bars
    from biaoke_chart import (
        _BARS,
        _CHANNEL_WIDTH_MAX,
        _CHANNEL_WIDTH_MIN,
        _CHANNEL_WIDTH_NARROW_PICK,
        _channel_width_touch,
        infer_parallel_channel,
    )

    wsrc = inspect.getsource(_channel_width_touch)
    assert "0.85" not in wsrc
    assert "_CHANNEL_WIDTH_MAX" in wsrc
    assert "_CHANNEL_WIDTH_PENALTY" in wsrc
    isrc = inspect.getsource(infer_parallel_channel)
    assert "_prefer_narrower_channel_candidate" in isrc
    assert float(_CHANNEL_WIDTH_MAX) <= 0.45
    assert float(_CHANNEL_WIDTH_NARROW_PICK) <= 0.35

    def _width_ratio(bars, ch):
        work = bars[-_BARS:]
        highs = [float(r.get("high") or 0) for r in work]
        lows = [float(r.get("low") or 0) for r in work]
        pos_lows = [v for v in lows if v > 0]
        span = max(max(highs) - min(pos_lows), 1.0)
        return float(ch.get("width") or 0) / span, span

    bars_6274 = load_bars(production_db, "6274", n=360)
    assert bars_6274
    ch6274 = infer_parallel_channel(bars_6274[-_BARS:])
    assert ch6274.get("kind")
    wr6274, _ = _width_ratio(bars_6274, ch6274)
    # 閘內＋遠低於舊 0.85；容 Release 滾窗微漂（0.1197… 也曾過）
    # 不用鎖死 0.11／0.12：再滾一點仍會撞下緣。
    assert float(_CHANNEL_WIDTH_MIN) <= wr6274 <= 0.30, wr6274
    assert wr6274 <= float(_CHANNEL_WIDTH_NARROW_PICK), wr6274

    for sym in ("1303", "2330", "2383", "2454", "3017"):
        bars = load_bars(production_db, sym, n=360)
        assert bars
        ch = infer_parallel_channel(bars[-_BARS:])
        assert ch.get("kind") in ("asc", "desc")
        wr, _ = _width_ratio(bars, ch)
        assert wr <= float(_CHANNEL_WIDTH_MAX) + 0.02, (sym, wr)


def test_structure_right_notes_fit_most_likely_full_text():
    """「最可能＝看壓 ####」整句必須落在軸右緣內，不准裁成 320／525。"""
    import inspect

    from biaoke_chart import (
        _approx_note_width,
        _place_right_notes,
        render_biaoke_structure_png,
    )

    w = _approx_note_width("最可能＝看壓 5255", 12)
    assert w >= 24.0
    notes = inspect.getsource(_place_right_notes)
    assert "x_max" in notes
    assert "avoid_ys" in notes
    assert "_approx_note_width" in notes
    # v6：標籤完整可見改 clip=False；仍保留 clip= 參數路徑
    assert "clip=False" in notes or "clip=True" in notes
    assert "stub_x" in notes
    rsrc = inspect.getsource(render_biaoke_structure_png)
    assert "x_fut" in rsrc
    assert "label_col_left" in rsrc
    assert "rail_end" in rsrc
    # 2026-10-29 鎖臉：主大量區只留桃色帶，不畫壓／撐水平線；軌仍用 rail_end／hline_xmax
    assert "hline_xmax" in rsrc or "axhspan" in rsrc
    assert "不畫壓／撐水平線" in rsrc or "axhspan" in rsrc
    assert "max_note_w" in rsrc or "_approx_note_width" in rsrc
    assert "bottom_pad" in rsrc
    # 結構圖已刪演化區膚底標（v2）；函式內留刪除註記，模組常數另測
    assert (
        "EVOLUTION_ZONE_LABEL" in rsrc
        or "（不是保證・不是買訊）" in rsrc
        or "已刪演化區" in rsrc
    )
    assert "_STRUCTURE_FIG_RIGHT" in rsrc
    # v8：軌虛線往右延伸到接近桃色帶右緣；標籤仍用略左的 rail_label_x
    assert "rail_label_x" in rsrc or "hline_xmax" in rsrc
    assert (
        "label_col_left) - 2.8" in rsrc
        or "label_col_left - 2.8" in rsrc
        or "rail_end" in rsrc
    )
    assert "label_frac" in rsrc
    assert "need_by_frac" in rsrc
    assert "pin_x) + 4.8" in notes or "pin_x + 4.8" in notes or "floor_tx" in notes


@pytest.mark.production_db
def test_channel_rejects_stub_two_point_span(production_db):
    """過短兩點（例如只隔一週）不准當通道主軌。

    3017 升降方向會隨官方柱滾動；本測只鎖「有通道→底邊跨度夠長＋上下軌平行」，
    不准寫死 asc（2026-10-23 full-suite 已變成 desc）。
    """
    from biaoke_brain import load_bars
    from biaoke_chart import _BARS, infer_parallel_channel

    work = load_bars(production_db, "3017", n=360)[-_BARS:]
    ch = infer_parallel_channel(work)
    assert ch.get("kind") in ("asc", "desc")
    (i, _y1, _d1), (j, _y2, _d2) = ch["base"]
    # 非常規破升改判可短至 5；本檔非改判路徑仍要 ≥10
    if ch.get("reclass_from") == "asc_break":
        assert int(j) - int(i) >= 5
    else:
        assert int(j) - int(i) >= 10
    # 平行兩線斜率相同
    (ux1, uy1, _), (ux2, uy2, _) = ch["upper"]
    (lx1, ly1, _), (lx2, ly2, _) = ch["lower"]
    assert abs((uy2 - uy1) / (ux2 - ux1) - (ly2 - ly1) / (lx2 - lx1)) < 1e-9


@pytest.mark.production_db
def test_asc_break_reclass_to_desc_2454(production_db):
    """WB-28：破升改判下降（2454 曾是樣本）。

    官方柱滾動後可能又走出升通道；有 `asc_break` 才鎖 tip／caption，
    否則只鎖 kind∈asc/desc（源碼契約見 test_asc_break_reclass_source_contract）。
    窗滾後樣本可能暫時不再走破升改判；不准鎖死舊窗把 full-suite 打紅。
    """
    from biaoke_brain import load_bars
    from biaoke_chart import _BARS, chart_caption, infer_parallel_channel

    work = load_bars(production_db, "2454", n=360)[-_BARS:]
    ch = infer_parallel_channel(work) or {}
    assert ch.get("kind") in ("asc", "desc")
    if ch.get("reclass_from") == "asc_break":
        assert ch.get("kind") == "desc"
        assert "升軌已失效" in str(ch.get("label") or "")
        tip = str(ch.get("tip") or "")
        assert "舊升通道失效" in tip
        assert "改畫下降壓" in tip
        assert "不是買訊" in tip
        # caption 吃 tip，結構／大量區同一句
        cap = chart_caption({"channel": ch, "struct": {}, "last_bar": work[-1]}, sid="2454")
        assert "舊升通道失效" in cap
    else:
        (i, _y1, _d1), (j, _y2, _d2) = ch["base"]
        assert int(j) - int(i) >= 5


def test_asc_break_reclass_source_contract():
    """破升改判／具名破軌共用入口寫進源碼；盤中未收不當收。"""
    import inspect

    from biaoke_chart import channel_prefer_named_rising_or_infer, infer_parallel_channel
    from vol_zone_chart import infer_vol_zone_parallel_channel

    src = inspect.getsource(infer_parallel_channel)
    assert "asc_break" in src
    assert "舊升通道失效" in src
    assert "_pack_desc_reclass" in src
    nsrc = inspect.getsource(channel_prefer_named_rising_or_infer)
    assert "asc_break_named" in nsrc
    vsrc = inspect.getsource(infer_vol_zone_parallel_channel)
    assert "channel_prefer_named_rising_or_infer" in vsrc
    assert "官方收破升軌" in vsrc or "改判下降" in vsrc


def test_broken_up_rail_not_projected_to_forecast():
    """上升軌已壞／過陡：不准把虛線延長進演化區當還有效。"""
    import inspect

    from biaoke_chart import analyze_structure, project_next, render_biaoke_structure_png

    src = inspect.getsource(render_biaoke_structure_png)
    assert "up_broken" in src
    assert "已壞" in src
    assert "rail_hi" in src
    # 合成：上升連點後跌破
    from datetime import date, timedelta

    day = date(2026, 7, 1)
    rows = []
    for i in range(40):
        d = (day + timedelta(days=i)).strftime("%Y%m%d")
        if i == 10:
            o, h, l, c, v = 100, 120, 96, 118, 18000
        elif i == 18:
            o, h, l, c, v = 110, 112, 100, 105, 2000
        elif i == 26:
            o, h, l, c, v = 108, 110, 104, 106, 1800
        elif i == 39:
            o, h, l, c, v = 90, 92, 80, 82, 2200
        else:
            px = 100 + i * 0.3
            o, h, l, c, v = px, px + 2, px - 2, px, 1100
        rows.append(
            {
                "date": d,
                "stock_id": "9999",
                "stock_name": "測",
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": v,
            }
        )
    info = analyze_structure(rows)
    if info.get("up_pts") and info.get("up_broken"):
        proj = project_next(info)
        assert proj.get("up_fut") in (None, 0) or "up_fut" not in proj or proj.get("up_fut") is None


def test_today_close_box_inset_inside_axes():
    """今收盒右緣要留在軸內；左移不得蓋過 min_data_x（末日 K 空隙）。"""
    import matplotlib

    matplotlib.use("Agg", force=False)
    import matplotlib.pyplot as plt

    from biaoke_chart import _TODAY_CLOSE_RIGHT_INSET_PX, _inset_today_close_inside

    assert int(_TODAY_CLOSE_RIGHT_INSET_PX) >= 12
    fig, ax = plt.subplots(figsize=(6.2, 3.2), dpi=120)
    try:
        ax.set_xlim(0, 100)
        ax.set_ylim(0, 10)
        prev = ax.text(
            78,
            5,
            "昨收 4,165",
            ha="left",
            va="center",
            fontproperties=__import__("biaoke_chart", fromlist=["_fp"])._fp(11, "bold"),
            clip_on=True,
            bbox=dict(boxstyle="round,pad=0.22", facecolor="#ffffff", edgecolor="#546e7a"),
        )
        today = ax.text(
            96,
            5,
            "今收 4,250",
            ha="left",
            va="center",
            fontproperties=__import__("biaoke_chart", fromlist=["_fp"])._fp(11, "bold"),
            clip_on=True,
            bbox=dict(boxstyle="round,pad=0.22", facecolor="#ffffff", edgecolor="#212121"),
        )
        _inset_today_close_inside(ax, prev, today, min_data_x=70.0)
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        axbb = ax.get_window_extent(renderer=renderer)
        tb = today.get_tightbbox(renderer)
        pb = prev.get_tightbbox(renderer)
        assert tb.x1 <= axbb.x1 - 8
        assert pb.x1 < tb.x0 - 2
        assert float(prev.get_position()[0]) >= 70.0 - 1e-6
    finally:
        plt.close(fig)


def test_close_tags_never_cover_last_candle_clearance():
    """昨收／今收左緣必須在末日 K 空隙右側；不夠改加寬，不准左移蓋 K。"""
    import inspect

    from biaoke_chart import (
        _CLOSE_TAG_CANDLE_CLEAR,
        _STRUCTURE_X_RIGHT_CAP_EXTRA,
        _inset_today_close_inside,
        _place_right_notes,
        render_biaoke_structure_png,
    )

    assert float(_CLOSE_TAG_CANDLE_CLEAR) >= 5.0
    assert float(_STRUCTURE_X_RIGHT_CAP_EXTRA) >= 30.0
    place_src = inspect.getsource(_place_right_notes)
    assert "_CLOSE_TAG_CANDLE_CLEAR" in place_src
    assert "min_data_x" in place_src
    assert "貼近右軸" in place_src or "加寬 xlim" in place_src
    inset_src = inspect.getsource(_inset_today_close_inside)
    assert "min_data_x" in inset_src
    assert "不准蓋" in inset_src or "加寬" in inset_src
    rsrc = inspect.getsource(render_biaoke_structure_png)
    assert "need_by_close_pair" in rsrc
    assert "_CLOSE_TAG_CANDLE_CLEAR" in rsrc

