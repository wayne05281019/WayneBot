import re
from types import SimpleNamespace

from wave_caption_html import (
    CAPTION_LIMIT,
    build_wave_html_caption,
    html_to_plain,
    ladder_items,
)


def _res(**kw):
    base = dict(
        mode="IMPULSE_BULL",
        title_badge="推動浪架構成立（第4浪整理）",
        targets={"4-b確認": 705.0, "前高確認": 739.0, "W5_0.618x": 819.7, "W5_1.00x": 919.0},
        fib_levels={"W4回測 0.382": 615.6, "W4回測 0.500": 577.5},
        invalidation_price=575.0,
        plan=SimpleNamespace(
            period="洗盤／換手觀察期", trail_stop=615.6, trail_name="W4回測 0.382",
            up_lines=["站上 705.0 → 防守移至 705.0", "進場仍看高低卡買點"],
            down_lines=["收破 615.6 → 減碼防守"],
        ),
        wave4_state=SimpleNamespace(label="失敗C"),
        pattern=None,
        main_force=None,
        vol_support_price=None,
        vol_support_date="",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _ladder_prices(text):
    return [float(x) for x in re.findall(r"<code>\s*([\d.]+)</code> ──", text)]


def test_caption_layout_and_order():
    cap = build_wave_html_caption("7717", "萊德光電-KY", _res(), price=682.0, chg_pct=-6.06, vol_lots=1942)
    lines = cap.split("\n")
    assert lines[0] == "<b>7717 萊德光電-KY｜波浪結構與雙劇本階梯</b>"
    assert lines[1] == "狀態：<code>推動浪架構成立（第4浪整理）</code>｜<code>失敗C</code>"
    assert lines[2] == "週期：<b>洗盤／換手觀察期</b>（收盤 <code>682.0</code> 元｜<code>-6.06%</code>｜<code>1,942</code> 張）"
    assert "<b>【關鍵價位階梯（由高至低）】</b>" in lines
    px = _ladder_prices(cap)
    assert px == sorted(px, reverse=True)
    assert "<b><code> 682.0</code> ── 當前收盤 ◀</b>" in cap
    assert "615.6</code> ── W4回測 0.382／原防守" in cap
    assert "🟢 <b>主劇本</b>：站上 705.0 → 防守移至 705.0" in cap
    assert "🟠 <b>備用劇本</b>：收破 615.6 → 減碼防守" in cap
    assert lines[-1] == "滾動推論・非買訊｜進場仍看高低卡買點"


def test_escape_dynamic_text():
    cap = build_wave_html_caption("1<2", "A&B", _res(title_badge="<x>"), price=10.0, chg_pct=0.0, vol_lots=None)
    assert "1&lt;2 A&amp;B" in cap and "&lt;x&gt;" in cap
    assert "<x>" not in cap
    assert "張" not in cap.split("\n")[2]
    assert html_to_plain(cap).startswith("1<2 A&B｜")


def test_caption_within_limit_and_keeps_close():
    many = {f"T{i}": 700.0 + i * 7.3 for i in range(40)}
    cap = build_wave_html_caption("7717", "名" * 20, _res(targets=many), price=682.0, chg_pct=1.0, vol_lots=1)
    assert len(cap) <= CAPTION_LIMIT
    assert "當前收盤 ◀" in cap
    assert cap.endswith("進場仍看高低卡買點")


def test_vol_support_yields_to_structural_within_02pct():
    items = ladder_items(_res(vol_support_price=616.5, vol_support_date="11/24"), 682.0)
    assert not any("爆量" in lab for _, lab, _ in items)
    items = ladder_items(_res(vol_support_price=640.0, vol_support_date="11/24"), 682.0)
    assert (640.0, "爆量撐（11/24）", False) in items
    items = ladder_items(_res(vol_support_price=700.0, vol_support_date="11/24"), 682.0)
    assert any(lab == "爆量壓（11/24）" for _, lab, _ in items)


def test_close_merges_with_same_price_level():
    items = ladder_items(_res(), 705.0)
    assert (705.0, "4-b確認／當前收盤", True) in items


def test_bear_mode_swaps_primary():
    cap = build_wave_html_caption("2324", "仁寶", _res(mode="IMPULSE_BEAR"), price=24.2, chg_pct=-1.0, vol_lots=5)
    assert "🟢 <b>主劇本</b>：收破 615.6" in cap


def test_dual_scenario_pivot_emphasized():
    dual = SimpleNamespace(
        enabled=True, pivot_price=654.0,
        primary=SimpleNamespace(condition_text="守穩 654.0 續看 705.0"),
        alternate=SimpleNamespace(condition_text="破 654.0 下看 615.6"),
    )
    cap = build_wave_html_caption("7717", "萊德", _res(dual_scenario=dual), price=682.0, chg_pct=0.0, vol_lots=1)
    assert "<b><code> 654.0</code> ── 劇本分界 ◀</b>" in cap
    assert "主劇本</b>：守穩 654.0 續看 705.0" in cap


def test_ladder_marks_reached_bear_targets():
    from types import SimpleNamespace

    from wave_caption_html import ladder_items

    res = SimpleNamespace(mode="IMPULSE_BEAR", targets={"前低測試": 29.3, "W5延伸": 22.39}, fib_levels={},
                          plan=None, dual_scenario=None, invalidation_price=37.9, vol_support_price=None)
    labs = dict((v, lab) for v, lab, _ in ladder_items(res, 24.2))
    assert labs[29.3] == "▼已破 前低測試" and labs[22.39] == "W5延伸"
