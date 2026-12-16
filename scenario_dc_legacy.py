# -*- coding: utf-8 -*-
"""舊版白底 DC 平行推演。主圖渲染不呼叫。
舊測試仍可從 scenario_forecast_chart 取這些函式；載入時補上主模組已有的名稱。
"""
from __future__ import annotations

def infer_dc_wave_scenario(
    rows: Sequence[Dict[str, Any]],
    ladders: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """大級別浪階定稿：長窗 degree zigzag；abc 與衝動分軌；未轉折不凍 (3)。

    規則見 docs/dc-wave-drawing-logic-year-corpus.md。僅情境預估；不是買訊。
    附加 ``mine_wave``＝我估結構閘（擴延／前端傾斜）；三鍋分標。
    """
    rows = list(rows or [])
    n = len(rows)
    empty: Dict[str, Any] = {}
    if n < _MIN_BARS:
        return empty
    highs = [float(r.get("high") or 0) for r in rows]
    lows = [float(r.get("low") or 0) for r in rows]
    last = float(rows[-1].get("close") or 0)
    if last <= 0:
        return empty
    zz = _alternating_zigzag(
        highs,
        lows,
        left=int(_WAVE_LEFT),
        min_bars=int(_WAVE_MIN_BARS),
        min_pct=float(_WAVE_MIN_PCT),
    )
    fine = _alternating_zigzag(highs, lows, left=5, min_bars=6, min_pct=0.05)
    if len(zz) < 2 and len(fine) < 3:
        return empty
    ladder_lv = sorted(
        {float(x.get("price") or 0) for x in (ladders or []) if float(x.get("price") or 0) > 0}
    )

    def _pack(
        start: Dict[str, Any],
        confirmed: List[Dict[str, Any]],
        projected: List[Dict[str, Any]],
        abc: List[Dict[str, Any]],
        *,
        next_cycle: Optional[List[Dict[str, Any]]] = None,
        state: str = "",
        bubble: str = "",
        desc_press: Optional[Dict[str, Any]] = None,
        deadline: Optional[Dict[str, Any]] = None,
        zones: Optional[List[Dict[str, Any]]] = None,
        wedge: Optional[Dict[str, Any]] = None,
        future_bars: Optional[float] = None,
        leg_bars: Optional[Dict[str, float]] = None,
        proj_durs: Optional[Dict[str, float]] = None,
    ) -> Dict[str, Any]:
        next_cycle = list(next_cycle or [])
        path_done: List[Tuple[float, float]] = [
            (float(start["i"]), float(start["price"]))
        ]
        for c in confirmed:
            path_done.append((float(c["i"]), float(c["price"])))
        path_proj: List[Tuple[float, float]] = []
        if projected:
            if next_cycle and abc:
                path_proj.append((float(abc[-1]["i"]), float(abc[-1]["price"])))
            else:
                path_proj.append(path_done[-1])
            # DC 週線可遷移（新唐 186465869）：波3 先過已走 (1) 前高，再中繼，再到 (3)
            # 不准直跳終點、也不准抄單檔 800 絕對價
            path_proj.extend(
                _dc_w3_climb_waypoints(
                    confirmed, projected, last=last, x_now=float(n - 1)
                )
            )
            for c in projected:
                path_proj.append((float(c["i"]), float(c["price"])))
        conf_labs = [c["label"] for c in confirmed]
        proj_labs = [c["label"] for c in projected]
        if not bubble:
            if abc and not projected:
                bubble = "情境預估・試標／推論：完成浪後修正 abc（樞紐重算・不保證・不是買訊）"
                state = state or "abc"
            elif abc and next_cycle:
                bubble = "情境預估・試標／推論：abc 後虛線新一輪（不保證・不是買訊）"
                state = state or "abc_next"
            elif conf_labs and proj_labs:
                bubble = (
                    f"情境預估・試標／推論：已標{''.join(conf_labs)}，虛線{''.join(proj_labs)}"
                    f"（不保證・不是買訊）"
                )
                state = state or "partial"
            else:
                bubble = "情境預估・試標／推論：上升浪骨架（不保證・不是買訊）"
                state = state or "partial"
        # 無顯式 future_bars：從投影最遠 x 推（仍非固定 72）
        fut = future_bars
        if fut is None:
            x_now = float(n - 1)
            far = x_now
            for c in projected:
                try:
                    far = max(far, float(c.get("i") or 0))
                except Exception:
                    pass
            fut = _clamp_future_bars(far - x_now + 8.0)
        else:
            fut = _clamp_future_bars(float(fut))
        out = {
            "start": start,
            "confirmed": confirmed,
            "projected": projected,
            "abc": abc,
            "path_done": path_done,
            "path_proj": path_proj,
            "bubble": bubble,
            "state": state,
            "labels": conf_labs + [a["label"] for a in abc] + proj_labs,
            "next_cycle": next_cycle,
            "desc_press": dict(desc_press or {}),
            "deadline": dict(deadline or {}),
            "zones": list(zones or []),
            "wedge": dict(wedge or {}),
            "future_bars": float(fut),
            "leg_bars": dict(leg_bars or {}),
            "proj_durs": dict(proj_durs or {}),
            # DC 視覺臉鍋戳：同學軌；不准當「他說／飆預測」
            "pot": "dc_peer",
            "source": "dc_scenario_visual",
            "not_biaoke": True,
            "phone_forbid_as_his": True,
            "not_buy_signal": True,
        }
        return _attach_mine_wave_gate(out)

    # ----- 候選：大級別衝動 -----
    work = list(zz)
    if work and work[0]["kind"] == "H":
        i0 = int(work[0]["i"])
        if i0 > 0:
            j = min(range(i0), key=lambda k: lows[k])
            work = [{"i": j, "kind": "L", "price": float(lows[j])}] + work

    def _impulse_from(work_zz):
        """大級別衝動：允許跨中間樞紐塌縮成 L→max(H)→L。

        DC 新唐類：細 zigzag 會在大 (1) 裡塞中段高低，只看相鄰
        L-H-L 會把真 (1)(2) 拆碎或誤判破起點。可遷移：同一對起迄低點
        之間取最高峰為 (1)，再找其後最低合格 (2)。
        """
        best_local = None
        best_sc = -1.0
        zz = list(work_zz or [])
        n_zz = len(zz)
        for i in range(n_zz):
            if zz[i]["kind"] != "L":
                continue
            start_p = zz[i]
            for k in range(i + 2, n_zz):
                if zz[k]["kind"] != "L":
                    continue
                w2 = zz[k]
                mid = zz[i + 1 : k]
                hs = [p for p in mid if p["kind"] == "H"]
                if not hs:
                    continue
                w1 = max(hs, key=lambda p: float(p["price"]))
                if float(w1["price"]) <= float(start_p["price"]) * 1.01:
                    continue
                if float(w2["price"]) >= float(w1["price"]) * 0.995:
                    continue
                # (2) 不可破 (1) 起點（標準衝動）
                if float(w2["price"]) < float(start_p["price"]) * 0.998:
                    continue
                # (2) 須在 (1) 峰之後
                if float(w2["i"]) <= float(w1["i"]):
                    continue
                span = float(w2["i"]) - float(start_p["i"])
                if span < 12:
                    continue
                amp_pct = (float(w1["price"]) - float(start_p["price"])) / max(
                    float(start_p["price"]), 1e-9
                )
                if amp_pct < 0.06:
                    continue
                confirmed: List[Dict[str, Any]] = [
                    _wave_node(
                        "(1)",
                        w1["i"],
                        w1["price"],
                        "H",
                        projected=False,
                        date=_bar_date(rows, w1["i"]),
                    ),
                    _wave_node(
                        "(2)",
                        w2["i"],
                        w2["price"],
                        "L",
                        projected=False,
                        date=_bar_date(rows, w2["i"]),
                    ),
                ]
                # (2) 之後的相鄰段：若已走出完整 (3)(4)／軟 (3)
                after = [p for p in zz[k + 1 :] if float(p["i"]) > float(w2["i"])]
                soft_w3 = None
                w3 = after[0] if after and after[0]["kind"] == "H" else None
                w4 = after[1] if len(after) > 1 and after[1]["kind"] == "L" else None
                w5 = after[2] if len(after) > 2 and after[2]["kind"] == "H" else None
                # 跨樞紐時 (3) 取 (2) 後最高峰（未確認回撤前僅 soft）
                post_hs = [p for p in after if p["kind"] == "H"]
                if (
                    w3
                    and float(w3["price"]) > float(w1["price"]) * 1.002
                    and w4
                    and float(w4["price"]) < float(w3["price"]) * 0.998
                    and float(w4["price"]) > float(start_p["price"])
                ):
                    confirmed.append(
                        _wave_node(
                            "(3)",
                            w3["i"],
                            w3["price"],
                            "H",
                            projected=False,
                            date=_bar_date(rows, w3["i"]),
                        )
                    )
                    confirmed.append(
                        _wave_node(
                            "(4)",
                            w4["i"],
                            w4["price"],
                            "L",
                            projected=False,
                            date=_bar_date(rows, w4["i"]),
                        )
                    )
                    if w5 and float(w5["price"]) > float(w3["price"]) * 1.001:
                        len1 = float(w1["price"]) - float(start_p["price"])
                        len3 = float(w3["price"]) - float(w2["price"])
                        len5 = float(w5["price"]) - float(w4["price"])
                        if len3 + 1e-9 >= min(len1, len5):
                            confirmed.append(
                                _wave_node(
                                    "(5)",
                                    w5["i"],
                                    w5["price"],
                                    "H",
                                    projected=False,
                                    date=_bar_date(rows, w5["i"]),
                                )
                            )
                elif post_hs:
                    peak3 = max(post_hs, key=lambda p: float(p["price"]))
                    if float(peak3["price"]) > float(w1["price"]) * 1.002:
                        soft_w3 = peak3
                    elif float(peak3["price"]) > float(w2["price"]) * 1.05:
                        # 未過 (1) 的早段反彈：仍可當 soft 抬高 (3) 下限
                        soft_w3 = peak3
                last_i = float(confirmed[-1]["i"])
                span_frac = span / float(max(n, 1))
                recency = (last_i / float(max(n - 1, 1))) ** 1.5
                # 偏好更大級別幅度；略罰過遠的舊段
                score = amp_pct * (0.5 + 4.0 * span_frac) * (0.4 + 1.6 * recency)
                score *= 1.0 + 0.1 * float(len(confirmed))
                # 同窗多組時，(2) 越靠近現在越好（活躍段）
                score *= 0.85 + 0.15 * (float(w2["i"]) / float(max(n - 1, 1)))
                if score > best_sc:
                    best_sc = score
                    best_local = {
                        "start": start_p,
                        "confirmed": confirmed,
                        "soft_w3": soft_w3,
                        "score": score,
                        "span": span,
                        "amp": amp_pct,
                    }
        return best_local

    impulse = _impulse_from(work)

    # ----- 候選：大頂後 abc（僅當其後沒有更強的新衝動）-----
    abc_cand = None
    use = zz if len(zz) >= 2 else fine
    hi_piv = [p for p in use if p["kind"] == "H"]
    if hi_piv:
        peak = max(hi_piv, key=lambda p: p["price"])
        if float(peak["price"]) >= max(highs) * 0.92:
            after = [p for p in fine if p["i"] > peak["i"]]
            abc_nodes: List[Dict[str, Any]] = []
            for i in range(len(after) - 2):
                a, b, c = after[i], after[i + 1], after[i + 2]
                if a["kind"] == "L" and b["kind"] == "H" and c["kind"] == "L":
                    # 修正要夠深
                    if (
                        c["price"] < peak["price"] * 0.70
                        and c["price"] <= a["price"] * 1.05
                        and b["price"] < peak["price"] * 0.98
                    ):
                        abc_nodes = [a, b, c]
                        break
            if abc_nodes:
                c = abc_nodes[2]
                post_hs = [p for p in use if p["kind"] == "H" and p["i"] > c["i"]]
                broke_peak = any(p["price"] > peak["price"] * 1.01 for p in post_hs)
                # 自 c 起是否已走出新衝動（3529：(Y) 後 (1)(2)）
                post_work = [p for p in fine if p["i"] >= c["i"]]
                if post_work and post_work[0]["kind"] != "L":
                    post_work = [c] + [p for p in post_work if p["i"] > c["i"]]
                new_imp = _impulse_from(post_work) if len(post_work) >= 3 else None
                b_px = float(abc_nodes[1]["price"])
                ci = int(c["i"])
                post_max = max(highs[ci:]) if ci < n else float(c["price"])
                # 反彈未過 (b)→修正主敘（3661）；過 (b)／續推→(Y) 後新循環（3529）
                recovered_past_b = post_max >= b_px * 0.98
                strong_new = bool(
                    new_imp
                    and recovered_past_b
                    and new_imp["amp"] >= 0.15
                    and float(new_imp["confirmed"][0]["price"]) > float(c["price"]) * 1.12
                )
                # 若大頂其實是衝動的 (3)（其後有 (4)），優先衝動
                peak_is_w3 = bool(
                    impulse
                    and any(
                        c0["label"] == "(3)"
                        and abs(float(c0["i"]) - float(peak["i"])) < 1.5
                        for c0 in impulse["confirmed"]
                    )
                )
                if peak_is_w3:
                    pass
                elif strong_new and new_imp:
                    abc_cand = {"force_new_imp": new_imp}
                elif not broke_peak:
                    pre_ls = [p for p in use if p["kind"] == "L" and p["i"] < peak["i"]]
                    if pre_ls:
                        st = pre_ls[-1]
                    else:
                        ii = max(0, int(peak["i"]) - 20)
                        st = {
                            "i": ii,
                            "price": float(min(lows[ii : int(peak["i"]) + 1] or [lows[0]])),
                            "kind": "L",
                        }
                    abc_cand = {
                        "start": st,
                        "peak": peak,
                        "abc_nodes": abc_nodes,
                        "new_imp": new_imp,
                    }

    # 決策：完整衝動含 (3)(4) > abc（未過 b）> 自 c 新衝動 > 一般衝動
    chosen = None
    mode = "impulse"
    if (
        impulse
        and any(c["label"] == "(4)" for c in impulse["confirmed"])
        and impulse["span"] >= 60
    ):
        chosen = impulse
        mode = "impulse"
    elif abc_cand:
        mode = "abc"
    elif impulse:
        chosen = impulse
        mode = "impulse"
    else:
        return empty

    # abc 候選若其實已 strong_new，改走新衝動（在建立 abc_cand 時已濾；此處處理僅 new_imp）
    if mode == "abc" and abc_cand and abc_cand.get("force_new_imp"):
        chosen = abc_cand["force_new_imp"]
        mode = "impulse"

    if mode == "abc" and abc_cand:
        peak = abc_cand["peak"]
        st = abc_cand["start"]
        confirmed = [
            _wave_node(
                "(v)",
                peak["i"],
                peak["price"],
                "H",
                projected=False,
                date=_bar_date(rows, peak["i"]),
            )
        ]
        abc = [
            _wave_node(
                lab,
                p["i"],
                p["price"],
                p["kind"],
                projected=False,
                date=_bar_date(rows, p["i"]),
            )
            for lab, p in zip(("a", "b", "c"), abc_cand["abc_nodes"])
        ]
        b_node = abc[1] if len(abc) > 1 else None
        c_node = abc[2] if len(abc) > 2 else None
        press_vb = (
            _wave_desc_press_vb(rows, confirmed[0], b_node) if b_node else {}
        )
        deadline = (
            _deadline_after_c(rows, float(c_node["i"]), bars=18) if c_node else {}
        )
        zones: List[Dict[str, Any]] = []
        if c_node:
            cp = float(c_node["price"])
            zones.append(
                {
                    "lo": cp * 0.97,
                    "hi": cp * 1.04,
                    "kind": "ok",
                    "label": f"滿足 {_fmt_px(cp)}",
                }
            )
        dl_lab = str((deadline or {}).get("label") or "").strip()
        bubble = (
            f"情境預估：下降壓(v)–(b)"
            + (f"；{dl_lab}前站上才轉多敘事" if dl_lab else "")
            + "（不保證・不是買訊）"
        )
        fut_abc = _dc_abc_future_bars(
            abc, peak=confirmed[0] if confirmed else None, deadline=deadline, n=n
        )
        return _pack(
            {
                "i": float(st["i"]),
                "price": float(st["price"]),
                "kind": "L",
                "date": _bar_date(rows, st["i"]),
            },
            confirmed,
            [],
            abc,
            state="abc",
            bubble=bubble,
            desc_press=press_vb,
            deadline=deadline,
            zones=zones,
            future_bars=fut_abc,
            leg_bars=_confirmed_leg_bars(
                {
                    "i": float(st["i"]),
                    "price": float(st["price"]),
                    "kind": "L",
                },
                confirmed + abc,
            ),
        )

    assert chosen is not None
    confirmed = list(chosen["confirmed"])
    start_p = chosen["start"]
    start = {
        "i": float(start_p["i"]),
        "price": float(start_p["price"]),
        "kind": "L",
        "date": _bar_date(rows, start_p["i"]),
    }
    # 年線級 (1)：同價再測改釘首峰；起點移到首峰前低
    start, confirmed = _retarget_first_equal_peak(
        work, start, confirmed, lows, rows
    )
    # 可遷移：同一 (1)(2) 下，起點改釘 (1) 前、仍不破 (2) 規則的最低 L
    # （避免中段較高 L 搶成起點，DC 新唐類真起點常是大行情前的更低）
    try:
        w1n = next(c for c in confirmed if c.get("label") == "(1)")
        w2n = next(c for c in confirmed if c.get("label") == "(2)")
        w1i, w1px = float(w1n["i"]), float(w1n["price"])
        w2px = float(w2n["price"])
        better = [
            p
            for p in work
            if p.get("kind") == "L"
            and float(p["i"]) < w1i
            and w2px >= float(p["price"]) * 0.998
            and w1px > float(p["price"]) * 1.01
        ]
        if better:
            low_p = min(better, key=lambda p: float(p["price"]))
            if float(low_p["price"]) < float(start["price"]) * 0.995:
                start = {
                    "i": float(low_p["i"]),
                    "price": float(low_p["price"]),
                    "kind": "L",
                    "date": _bar_date(rows, low_p["i"]),
                }
    except Exception:
        pass
    # (2) 撐帶：長下影不釘極值
    for idx, node in enumerate(confirmed):
        if node.get("label") == "(2)" and node.get("kind") == "L":
            snapped = _snap_support_band_price(
                rows, float(node["i"]), float(node["price"])
            )
            confirmed[idx] = dict(node)
            confirmed[idx]["price"] = float(snapped)
    amp1 = float(confirmed[0]["price"]) - float(start["price"])
    projected: List[Dict[str, Any]] = []
    have = {c["label"] for c in confirmed}
    x_now = max(float(confirmed[-1]["i"]), float(n - 1))
    # 前修正跨度（Y／深低前的下降）：短 (1) 時拉長 (3) 時間對稱
    prior_corr = 0.0
    try:
        si = int(round(float(start["i"])))
        if 2 <= si < n:
            pre_peak_i = max(range(0, si), key=lambda k: highs[k])
            prior_corr = float(si - int(pre_peak_i))
    except Exception:
        prior_corr = 0.0
    proj_xs, fut_imp, proj_durs = _dc_project_impulse_xs(
        start,
        confirmed,
        x_now=x_now,
        n=n,
        prior_corr_bars=prior_corr,
    )
    # 樂觀參考軸頂：深 (2)（回撤≥50% amp1）允許看到 1.618～2.618 延伸，
    # 否則舊 1.35×(1) 會把未來滿足點壓成「像只標過去近高」。可遷移，非抄單檔價。
    n2 = next((c for c in confirmed if c["label"] == "(2)"), None)
    deep_w2 = False
    if n2 and amp1 > 0:
        retr = (float(confirmed[0]["price"]) - float(n2["price"])) / max(amp1, 1e-9)
        deep_w2 = retr >= 0.50
    y_cap = max(float(confirmed[0]["price"]) * 1.35, last * 1.45)
    y_cap = max(y_cap, float(confirmed[0]["price"]) + amp1 * 1.618)
    if deep_w2:
        # (3) 看×2.618；(5) 需再高一截（DC 週線 (5)＞(3)）。×3＝可遷移上限帶，非抄 800。
        y_cap = max(
            y_cap,
            float(start["price"]) + amp1 * 2.618,
            float(n2["price"]) + amp1 * 1.618,
            float(confirmed[0]["price"]) * 1.618,
            float(confirmed[0]["price"]) * 2.618,
            float(confirmed[0]["price"]) * 3.0,
        )
    if ladder_lv:
        y_cap = max(y_cap, max(ladder_lv) * 1.05)
    soft_w3 = chosen.get("soft_w3")
    zones = []
    wedge: Dict[str, Any] = {}
    if "(3)" not in have:
        y3_default = float(confirmed[0]["price"]) + min(
            amp1 * 1.618, float(confirmed[0]["price"]) * 0.35
        )
        if deep_w2 and n2:
            # 樂觀 (3)：DC 週線常見過 (1) 後看 (1)×1.618～2.618 帶
            # （新唐圖 (1)≈228 →×2.618≈598，對他針腳 619 同帶；不准寫死 619）
            y3_default = max(
                y3_default,
                float(n2["price"]) + amp1 * 1.618,
                float(confirmed[0]["price"]) * 1.618,
                float(confirmed[0]["price"]) * 2.618,
            )
        y3 = _pick_ladder_above(
            ladder_lv,
            float(confirmed[0]["price"]),
            default=y3_default,
        )
        if soft_w3:
            y3 = max(y3, float(soft_w3["price"]) * 1.02)
        y3 = max(y3, float(confirmed[0]["price"]) * 1.05)
        y3 = min(y3, y_cap)
        projected.append(
            _wave_node(
                "(3)",
                float(proj_xs.get("(3)", x_now + 24)),
                y3,
                "H",
                projected=True,
                date="估",
            )
        )
    if "(4)" not in have:
        src3 = next((c for c in confirmed + projected if c["label"] == "(3)"), None)
        src2 = next((c for c in confirmed if c["label"] == "(2)"), None)
        src1 = next((c for c in confirmed if c["label"] == "(1)"), None)
        if src3 and src2:
            # 可遷移：優先落在 (4) 滿足區（(1) 鄰＋0.5～0.618），不盲釘 0.382 單點
            y4 = float(src3["price"]) - 0.50 * (
                float(src3["price"]) - float(src2["price"])
            )
            if src1:
                z_lo, z_hi = _wave4_fulfill_band(
                    float(src1["price"]),
                    float(src2["price"]),
                    float(src3["price"]),
                )
                if z_hi > z_lo > 0:
                    y4 = min(max(y4, z_lo), z_hi)
                    zones.append(
                        {
                            "lo": float(z_lo),
                            "hi": float(z_hi),
                            "kind": "ok",
                            "label": f"{_fmt_px(z_hi)}/{_fmt_px(z_lo)}",
                        }
                    )
            y4 = max(y4, float(start["price"]) * 1.02)
            projected.append(
                _wave_node(
                    "(4)",
                    float(proj_xs.get("(4)", x_now + 36)),
                    y4,
                    "L",
                    projected=True,
                    date="估",
                )
            )
    if "(5)" not in have:
        src3 = next((c for c in confirmed + projected if c["label"] == "(3)"), None)
        src4 = next((c for c in confirmed + projected if c["label"] == "(4)"), None)
        src2 = next((c for c in confirmed if c["label"] == "(2)"), None)
        if src3 and src4:
            y5_default = float(src3["price"]) + min(
                amp1 * 0.8, float(src3["price"]) * 0.15
            )
            if deep_w2:
                # 樂觀 (5)：常 ≥ (3)，可再延伸約 0.618～1.0× amp1
                y5_default = max(
                    y5_default,
                    float(src3["price"]) + amp1 * 0.618,
                    float(src4["price"]) + amp1,
                )
            y5 = _pick_ladder_above(
                ladder_lv,
                float(src3["price"]),
                default=y5_default,
            )
            y5 = max(y5, float(src3["price"]) * 1.03)
            y5 = min(y5, y_cap * 1.02)
            # 已走 (3)(4)：終端楔形 (5) 對齊 (3) 上沿帶（1450–1530）
            if "(3)" in have and "(4)" in have:
                blo, bhi = _ending_fifth_band(float(src3["price"]))
                in_band = [lv for lv in ladder_lv if blo <= float(lv) <= bhi]
                if in_band:
                    y5 = float(max(in_band))
                elif y5 > bhi * 1.01:
                    y5 = float(bhi)
                else:
                    y5 = float(min(max(y5, blo), bhi))
                zones.append(
                    {
                        "lo": float(blo),
                        "hi": float(bhi),
                        "kind": "tgt",
                        "label": f"{_fmt_px(blo)}/{_fmt_px(bhi)}",
                    }
                )
            projected.append(
                _wave_node(
                    "(5)",
                    float(proj_xs.get("(5)", x_now + 48)),
                    y5,
                    "H",
                    projected=True,
                    date="估",
                )
            )
    # 楔形雙軌：上 (1)(3)、下 (2)(4)
    n1 = next((c for c in confirmed if c["label"] == "(1)"), None)
    n2 = next((c for c in confirmed if c["label"] == "(2)"), None)
    n3 = next((c for c in confirmed + projected if c["label"] == "(3)"), None)
    n4 = next((c for c in confirmed + projected if c["label"] == "(4)"), None)
    if n1 and n2 and n3 and n4:
        wedge = {
            "upper": (
                float(n1["i"]),
                float(n1["price"]),
                float(n3["i"]),
                float(n3["price"]),
            ),
            "lower": (
                float(n2["i"]),
                float(n2["price"]),
                float(n4["i"]),
                float(n4["price"]),
            ),
        }
    # (2) 撐帶灰區
    if n2:
        bp = float(n2["price"])
        zones.append(
            {
                "lo": bp * 0.985,
                "hi": bp * 1.035,
                "kind": "sup",
                "label": f"撐 {_fmt_px(bp)}",
            }
        )
    # 若投影點超出初估 future，以實際最遠點重算
    if projected:
        far = max(float(p["i"]) for p in projected)
        fut_imp = _clamp_future_bars(max(fut_imp, far - float(n - 1) + max(
            float((proj_durs or {}).get("(5)") or (proj_durs or {}).get("(3)") or 14) * 0.35,
            8.0,
        )))
    return _pack(
        start,
        confirmed,
        projected,
        [],
        state="partial",
        zones=zones,
        wedge=wedge,
        future_bars=fut_imp,
        leg_bars=_confirmed_leg_bars(start, confirmed),
        proj_durs=proj_durs,
    )



def _dc_w3_climb_waypoints(
    confirmed: Sequence[Dict[str, Any]],
    projected: Sequence[Dict[str, Any]],
    *,
    last: float,
    x_now: float,
) -> List[Tuple[float, float]]:
    """未走 (3) 爬升中繼：先過 (1) 前高，再約 0.382 中繼（DC 週線針腳語意）。

    對照 CMoney 2590523／186465869 新唐週線：222→290/300→(3)。
    可遷移＝過前高＋比例中繼；不是抄 619／800。
    """
    n1 = next((c for c in confirmed if str(c.get("label") or "") == "(1)"), None)
    n3 = next((c for c in projected if str(c.get("label") or "") == "(3)"), None)
    if not n1 or not n3:
        return []
    try:
        y1 = float(n1["price"])
        y3 = float(n3["price"])
        x3 = float(n3["i"])
        x0 = float(x_now)
        last_px = float(last or 0)
    except Exception:
        return []
    if y3 <= y1 * 1.02 or x3 <= x0 + 1.0:
        return []
    span = x3 - x0
    out: List[Tuple[float, float]] = []
    if last_px < y1 * 0.995:
        out.append((x0 + 0.28 * span, y1))
    y_mid = y1 + 0.382 * (y3 - y1)
    if y_mid > y1 * 1.02 and y_mid < y3 * 0.98:
        out.append((x0 + 0.55 * span, float(y_mid)))
    return out


def _optimistic_fallback_levels(rows: Sequence[Dict[str, Any]], last: float) -> List[float]:
    """無前高階梯時的樂觀參考階（全檔通用；不是買訊）。

    優先近窗歷史高（仍高於現價）；否則用現價×1.05／1.12／1.20。
    查每一支都要有可讀未來路徑時的後備，不准特判單一股號。
    """
    last = float(last or 0)
    if last <= 0:
        return []
    highs = [float(r.get("high") or 0) for r in (rows or []) if float(r.get("high") or 0) > 0]
    out: List[float] = []
    if highs:
        peak = float(max(highs))
        if peak > last * 1.002:
            out.append(round(peak, 4))
        # 次高：近窗高點裡略低於峰、仍高於現價
        below = sorted({round(h, 4) for h in highs if last * 1.002 < h < peak * 0.995})
        for h in below[-2:]:
            if h not in out:
                out.append(h)
    if len(out) < 2:
        for m in (1.05, 1.12, 1.20):
            lv = round(last * m, 4)
            if lv > last * 1.002 and lv not in out:
                out.append(lv)
            if len(out) >= 3:
                break
    return sorted(out)[:3]


def infer_scenario_paths(
    rows: Sequence[Dict[str, Any]],
    ladders: Sequence[Dict[str, Any]],
    *,
    n_bars: Optional[int] = None,
    max_paths: int = 3,
) -> List[Dict[str, Any]]:
    """相位 1.5：2～3 條淺色虛線情境階梯（現價附近→最近前高→下一階）。

    全檔共用：上市／上櫃／興櫃同一入口。無浪或 abc 完成無投影時走這裡；
    連前高階梯也沒有時改樂觀後備階，不准右半空白。
    """
    rows = list(rows or [])
    n = int(n_bars if n_bars is not None else len(rows))
    if n < _MIN_BARS or not rows:
        return []
    last = float(rows[-1].get("close") or 0)
    if last <= 0:
        return []
    levels = sorted(
        {
            round(float(x.get("price") or 0), 4)
            for x in (ladders or [])
            if float(x.get("price") or 0) > last * 1.002
        }
    )
    if not levels:
        levels = _optimistic_fallback_levels(rows, last)
    if not levels:
        return []
    use = levels[:3]
    pacings = (
        (3.0, 5.0, 5.0),
        (2.0, 4.0, 4.5),
        (1.5, 3.0, 3.5),
    )
    n_paths = max(1, min(int(max_paths), 3, len(use) + 1))
    if len(use) == 1:
        n_paths = min(2, n_paths)
    else:
        n_paths = min(3, max(2, n_paths))
    out: List[Dict[str, Any]] = []
    x0 = float(n - 1)
    for pi in range(n_paths):
        pace = pacings[min(pi, len(pacings) - 1)]
        depth = min(len(use), 1 + pi if len(use) > 1 else 1)
        if len(use) >= 2 and pi == n_paths - 1:
            depth = len(use)
        rung_prices = [last] + use[:depth]
        pts: List[Tuple[float, float]] = [(x0, last)]
        x = x0
        steps_meta: List[Dict[str, Any]] = []
        prev = last
        for si, yp in enumerate(rung_prices[1:], start=1):
            dx = float(pace[min(si - 1, len(pace) - 1)])
            x_h = x + dx
            pts.append((x_h, prev))
            pts.append((x_h, float(yp)))
            gap = float(yp) - float(prev)
            gap_pct = (gap / max(prev, 1e-9)) * 100.0
            steps_meta.append(
                {
                    "from": float(prev),
                    "to": float(yp),
                    "low": float(min(prev, yp)),
                    "high": float(max(prev, yp)),
                    "gap": float(gap),
                    "gap_pct": float(gap_pct),
                    "x": float(x_h),
                    "label": (
                        f"{_fmt_px(prev)}→{_fmt_px(yp)}"
                        f"（+{_fmt_px(gap)}／{gap_pct:.1f}%）"
                    ),
                }
            )
            x = x_h
            prev = float(yp)
        pts.append((x + 1.2, prev))
        out.append(
            {
                "id": pi + 1,
                "points": pts,
                "steps": steps_meta,
                "color": _PATH_COLORS[min(pi, len(_PATH_COLORS) - 1)],
                "tip": "情境階梯（不保證・不是買訊）",
            }
        )
    return out


def dodge_label_ys(
    anchors: Sequence[Tuple[float, float, str]],
    *,
    min_gap: float,
) -> List[Tuple[float, float, str]]:
    """標籤 y 自動避讓：同側由低到高推開，避免互壓。"""
    items = [(float(x), float(y), str(t)) for x, y, t in (anchors or []) if t]
    if not items:
        return []
    items.sort(key=lambda t: (t[1], t[0]))
    gap = max(float(min_gap), 1e-9)
    placed: List[Tuple[float, float, str]] = []
    last_y = None
    for x, y, t in items:
        yy = y
        if last_y is not None and yy < last_y + gap:
            yy = last_y + gap
        placed.append((x, yy, t))
        last_y = yy
    return placed


def build_scenario_meta(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    rows = list(rows or [])
    closes = [float(r.get("close") or 0) for r in rows]
    last = float(closes[-1] or 0) if closes else 0.0
    meta: Dict[str, Any] = {
        "vegas": {},
        "desc_press": {},
        "ladders": [],
        "paths": [],
        "wave": {},
        "caption_bits": [],
    }
    e12 = _ema(closes, 12) if len(closes) >= 12 else []
    e144 = _ema(closes, 144) if len(closes) >= 144 else []
    e169 = _ema(closes, 169) if len(closes) >= 169 else []
    e576 = _ema(closes, 576) if len(closes) >= 576 else []
    e676 = _ema(closes, 676) if len(closes) >= 676 else []
    if e144 and e169 and last > 0:
        st = _tunnel_stance(last, e144[-1], e169[-1])
        meta["vegas"] = {
            "stance": st,
            "ema12": float(e12[-1]) if e12 else None,
            "ema144": float(e144[-1]),
            "ema169": float(e169[-1]),
            "ema576": float(e576[-1]) if e576 else None,
            "ema676": float(e676[-1]) if e676 else None,
        }
        meta["caption_bits"].append(f"隧道{st}")
    press = infer_desc_press(rows)
    if press:
        meta["desc_press"] = press
        meta["caption_bits"].append(str(press.get("pos") or "下降壓"))
    ladders = infer_prior_high_ladders(rows, max_n=3)
    if ladders:
        meta["ladders"] = ladders
        meta["caption_bits"].append(
            "候選 " + "／".join(_fmt_px(x["price"]) for x in ladders)
        )
    wave = infer_dc_wave_scenario(rows, ladders)
    if wave:
        meta["wave"] = wave
        labs = "".join(wave.get("labels") or [])
        if labs:
            meta["caption_bits"].append(f"浪號{labs}")
        if wave.get("bubble"):
            meta["caption_bits"].append("情境預估／不保證")
    # 有未走投影時以浪虛線為主，少畫階梯避互壓。
    # 完成 abc／無 projected 時仍疊樂觀階梯，避免右半空白「像只標過去」。
    has_proj = bool(wave and (wave.get("projected") or wave.get("path_proj")))
    if not has_proj:
        paths = infer_scenario_paths(rows, ladders, n_bars=len(rows), max_paths=3)
        if paths:
            meta["paths"] = paths
            meta["caption_bits"].append(f"情境階梯{len(paths)}條")
    meta["_series"] = {
        "e12": e12,
        "e144": e144,
        "e169": e169,
        "e576": e576,
        "e676": e676,
    }
    return meta


def chart_note_lines(wave: Dict[str, Any]) -> str:
    """圖頂說明：走法＋已走／修正／未走轉折點位。永遠不是買訊。"""
    wave = wave or {}

    def _px(node: Dict[str, Any]) -> str:
        try:
            return _fmt_px(float(node.get("price")))
        except Exception:
            return ""

    def _groups(nodes: Sequence[Dict[str, Any]], head: str) -> List[str]:
        bits = []
        for node in nodes or []:
            lab = str(node.get("label") or "").strip()
            px = _px(node)
            if not lab or not px:
                continue
            bits.append(f"{lab} {px}")
        lines = []
        for i in range(0, len(bits), 3):
            chunk = "　".join(bits[i : i + 3])
            lines.append(f"{head} {chunk}" if i == 0 else f"　　 {chunk}")
        return lines

    def _path_mode() -> str:
        pm = str(wave.get("path_mode") or "").strip()
        if pm in ("impulse", "abc", "mixed"):
            return pm
        state = str(wave.get("state") or "").strip()
        if state == "abc":
            return "abc"
        if state == "abc_next":
            return "mixed"
        has_abc = bool(wave.get("abc"))
        has_proj = bool(wave.get("projected"))
        if has_abc and has_proj:
            return "mixed"
        if has_abc and not has_proj:
            return "abc"
        return "impulse"

    mode_key = _path_mode()
    mode = {"impulse": "衝動浪", "abc": "修正浪", "mixed": "衝動後修正"}.get(
        mode_key, ""
    )
    lines = ["情境預估" + (f"：{mode}" if mode else "")]
    lines.extend(_groups(list(wave.get("confirmed") or []), "已走"))
    if mode_key != "impulse":
        lines.extend(_groups(list(wave.get("abc") or []), "修正"))
    lines.extend(_groups(list(wave.get("projected") or []), "未走"))
    lines.append("不保證・不是買訊")
    return "\n".join(line for line in lines if line)


def format_scenario_caption(sid: str, name: str, meta: Dict[str, Any]) -> str:
    sid = str(sid or "").strip()
    name = str(name or "").strip()
    # 代號與股名中間要空格；股名缺／誤成代號時不准黏成 13031303。
    if name and name != sid:
        head = f"{sid} {name}　情境預估・試標／推論（不保證・不是買訊）"
    else:
        head = f"{sid}　情境預估・試標／推論（不保證・不是買訊）"
    bits = [str(b) for b in (meta or {}).get("caption_bits") or [] if b]
    wave = (meta or {}).get("wave") or {}
    # D.C 日對質寫入的說法模板（dc_sf_rules）；讀不到就用預設。不准當買訊。
    narr_suffix = ""
    try:
        from dc_scenario_silent_verify import load_rules
        from config import get_db_path

        rules = load_rules(str(get_db_path() or ""))
        tmpl = rules.get("narrative_template") or {}
        if isinstance(tmpl, dict) and tmpl.get("suffix"):
            narr_suffix = str(tmpl.get("suffix") or "").strip()
        method_words = list((tmpl or {}).get("method_words") or []) if isinstance(tmpl, dict) else []
    except Exception:
        narr_suffix = ""
        method_words = []
    if wave.get("bubble"):
        # 圖說優先用浪情境句；仍硬釘不是買訊。方法詞只補已經畫得出來的。
        body = str(wave["bubble"])
        try:
            from dc_scenario_silent_verify import method_clause

            extra = method_clause(body, wave, method_words)
            if extra:
                body = body.rstrip("。") + extra
        except Exception:
            pass
        if narr_suffix and narr_suffix not in body:
            body = body.rstrip("。") + "；" + narr_suffix
        if "不是買訊" not in body:
            body += "。不是買訊"
        return head + "\n" + body
    if bits:
        extra = f"；{narr_suffix}" if narr_suffix else ""
        return head + "\n" + "；".join(bits) + extra + "。濾網／候選不是買訊。"
    if narr_suffix:
        return head + "\n" + narr_suffix
    return head + "\n隧道／下降壓／浪號情境；不是買訊。"


def _paint_bw_candles(
    ax,
    xs: Sequence[float],
    opens: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
) -> None:
    """DC 底圖：上＝白心黑框、下＝實心黑（不准紅綠搶浪線）。"""
    ink = "#111111"
    for i, x in enumerate(xs):
        o, h, lo, c = float(opens[i]), float(highs[i]), float(lows[i]), float(closes[i])
        ax.plot([x, x], [lo, h], color=ink, lw=0.65, solid_capstyle="round", zorder=2)
        body_lo, body_hi = min(o, c), max(o, c)
        height = max(body_hi - body_lo, (h - lo) * 0.015 + 1e-6)
        up = c >= o
        ax.add_patch(
            Rectangle(
                (x - 0.32, body_lo),
                0.64,
                height,
                facecolor="#ffffff" if up else ink,
                edgecolor=ink,
                linewidth=0.75,
                zorder=3,
            )
        )


def _paint_gray_volume(ax, xs, vols, ups) -> float:
    """低飽和灰階量柱（不准紅綠）。"""
    vmax = max(float(v) for v in vols) if vols else 1.0
    vmax = max(vmax, 1.0)
    for i, x in enumerate(xs):
        v = float(vols[i] or 0)
        ax.add_patch(
            Rectangle(
                (x - 0.32, 0.0),
                0.64,
                v,
                facecolor=_VOL_UP if ups[i] else _VOL_DN,
                edgecolor="none",
                alpha=0.72,
                zorder=2,
            )
        )
    ax.set_ylim(0, vmax * 1.15)
    return vmax


