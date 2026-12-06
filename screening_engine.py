# ==============================================================================
# WayneBot 全市場量化決策系統升級：模組二 - 即時選股與價位精算核心
# 檔案路徑：screening_engine.py
# 核心功能：
#   1. 海選：周帶量、站上季線、止跌（不再列雙綠／半年高／兩年高；同條件整檔不推）
#   2. 當沖動能專區（盤中複核；+3%／+6%／均價停損是收盤乘比例的推算）
#   3. 隔日沖精選專區（盤中複核；尾盤區間／開高／+7%是收盤乘比例的推算）
#   4. S 級籌碼濾網（投信連買 + 5MA向上勾角）
#   5. 中小型股流動性雙防護（日量 >= 1,000張 且 日額 >= 3,000萬）
# ==============================================================================

import copy
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from typing import Dict, List, Any, Optional, Sequence, Set, Tuple
import pandas as pd
import numpy as np

# 剛脫離零：盤中不准對兩千檔打 MIS；官方候選／非盤中結果短快取。
_LEAVE_ZERO_PICK_TTL_SEC = 45.0
_LEAVE_ZERO_PICK_LOCK = threading.Lock()
_LEAVE_ZERO_PICK_CACHE: Dict[Tuple[Any, ...], Tuple[float, List[Dict[str, Any]]]] = {}
_LEAVE_ZERO_OFFICIAL_TTL_SEC = 45.0
_LEAVE_ZERO_OFFICIAL_CACHE: Dict[Tuple[Any, ...], Tuple[float, List[Dict[str, Any]]]] = {}


def clear_leave_zero_pick_cache() -> None:
    with _LEAVE_ZERO_PICK_LOCK:
        _LEAVE_ZERO_PICK_CACHE.clear()
        _LEAVE_ZERO_OFFICIAL_CACHE.clear()



try:
    from config import get_db_path
except Exception:
    def get_db_path():
        return os.getenv("WAYNE_DB_PATH") or os.getenv("DB_PATH") or "data/wayne_market.db"


def _remember_live_judges(
    db_path: str,
    kind: str,
    rows: Optional[Sequence[Dict[str, Any]]],
    *,
    as_of: str = "",
    pick: str = "",
) -> None:
    """當下判斷默默落檔。失敗略過，不准影響原功能。"""
    try:
        from judge_tape import remember_rows

        remember_rows(db_path, kind, rows, as_of=as_of, pick=pick)
    except Exception:
        pass


class ScreeningEngine:
    def __init__(self, db_path: str = None):
        self.db_path = db_path or get_db_path()
        self._ex_by_sid: Optional[Dict[str, List[Dict[str, Any]]]] = None

    def _get_connection(self) -> sqlite3.Connection:
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        return sqlite3.connect(self.db_path)

    def get_latest_trading_date(self) -> str:
        """海選基準日：庫裡最後完整收盤日（跳週末；假日／颱風停市無齊庫則往前）。"""
        try:
            from trading_calendar import resolve_screen_as_of

            resolved = resolve_screen_as_of(self.db_path)
            if resolved:
                return resolved
        except Exception:
            pass
        try:
            from import_health import latest_complete_quote_date

            complete = latest_complete_quote_date(self.db_path)
            if complete:
                return complete
        except Exception:
            pass
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT date AS d,
                       SUM(CASE WHEN market IN ('TW','TSE') THEN 1 ELSE 0 END) AS tw,
                       SUM(CASE WHEN market IN ('TWO','OTC','ROCO') THEN 1 ELSE 0 END) AS two
                FROM daily_quotes
                WHERE date IN (
                    SELECT d FROM (
                        SELECT DISTINCT date AS d FROM daily_quotes
                        ORDER BY date DESC
                        LIMIT 15
                    )
                )
                GROUP BY date
                ORDER BY d DESC
                """
            )
            from import_health import sides_complete
            from trading_calendar import is_trading_weekday

            for raw, tw, two in cursor.fetchall():
                d = str(raw or "").replace("-", "")[:8]
                if d and is_trading_weekday(d) and sides_complete(tw, two):
                    return d
            # 不准退回未齊 weekday／MAX(date)／牆上今天（半套日會污染海選）
            return ""

    def load_market_data(self, target_date: Optional[str] = None, min_volume: int = 1000, min_turnover_k: float = 30000.0) -> Dict[str, pd.DataFrame]:
        """
        載入全市場數據並執行「流動性第一層過濾」：
        - 門檻：當日成交量 >= 1,000 張 且 成交金額 >= 3,000 萬元 (turnover_k >= 30,000)
        - 只收股票／KY（與連買、資金表同一母體）；ETF／槓桿／反向不進海選
        - 僅對通過流動性之標的載入回溯 120~480 日歷史 K 線，確保毫秒級運算效能
        """
        conn = self._get_connection()
        if not target_date:
            target_date = self.get_latest_trading_date()

        query_candidates = """
        SELECT q.stock_id, q.stock_name, q.market, q.close, q.volume, q.turnover_k, q.pct_change, q.avg_price, q.foreign_net, q.trust_net, q.dealer_net
        FROM daily_quotes q
        LEFT JOIN stock_universe u ON u.stock_id = q.stock_id
        WHERE q.date = ?
          AND q.volume >= ?
          AND q.turnover_k >= ?
          AND q.close > 0
          AND UPPER(COALESCE(u.asset_type, 'STOCK')) IN ('STOCK', 'KY')
          AND UPPER(COALESCE(u.market_type, '')) NOT IN ('EM', 'EMERGING');
        """
        df_candidates = pd.read_sql_query(
            query_candidates, conn, params=(target_date, min_volume, min_turnover_k)
        )
        valid_sids = df_candidates['stock_id'].tolist()

        if not valid_sids:
            conn.close()
            return {}

        floor_row = conn.execute(
            """
            SELECT MIN(d) FROM (
                SELECT DISTINCT date AS d FROM daily_quotes
                WHERE date <= ?
                ORDER BY date DESC
                LIMIT 500
            )
            """,
            (target_date,),
        ).fetchone()
        date_floor = floor_row[0] if floor_row and floor_row[0] else None

        placeholders = ",".join("?" * len(valid_sids))
        query_history = f"""
        SELECT date, stock_id, stock_name, market, open, high, low, close, volume, turnover_k, pct_change, avg_price, foreign_net, trust_net, dealer_net
        FROM daily_quotes
        WHERE stock_id IN ({placeholders})
          AND date <= ?
          {"AND date >= ?" if date_floor else ""}
        ORDER BY stock_id, date ASC;
        """
        params = list(valid_sids) + [target_date]
        if date_floor:
            params.append(date_floor)
        df_all = pd.read_sql_query(query_history, conn, params=params)
        conn.close()

        # 依 stock_id 分組
        stock_dfs = {sid: group.reset_index(drop=True) for sid, group in df_all.groupby('stock_id')}
        return stock_dfs

    def _scale_ex_map(self) -> Dict[str, List[Dict[str, Any]]]:
        """海選整輪共用官方除權息列，不准每檔重打庫。"""
        if self._ex_by_sid is not None:
            return self._ex_by_sid
        out: Dict[str, List[Dict[str, Any]]] = {}
        try:
            conn = sqlite3.connect(self.db_path, timeout=15.0)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """SELECT stock_id, ex_date, kind, close_before, ref_price, right_plus_div, source
                   FROM ex_rights WHERE kind!=''"""
            ).fetchall()
            conn.close()
            from ex_rights import is_scale_ex

            for r in rows:
                item = dict(r)
                if not is_scale_ex(item):
                    continue
                sid = str(item.get("stock_id") or "")
                if sid:
                    out.setdefault(sid, []).append(item)
        except sqlite3.OperationalError:
            out = {}
        self._ex_by_sid = out
        return self._ex_by_sid

    def calculate_indicators(self, df: pd.DataFrame) -> Dict[str, Any]:
        """計算單一標的之關鍵量化與均線指標"""
        if len(df) < 5:
            return {}

        close_series = df['close']
        high_series = df['high']
        low_series = df['low']
        vol_series = df['volume']
        trust_series = df['trust_net']

        # 均線計算（同一條 rolling 只算一次）
        ma5_s = close_series.rolling(5).mean()
        ma5 = ma5_s.iloc[-1]
        ma5_prev = ma5_s.iloc[-2] if len(df) >= 6 else ma5
        ma20 = close_series.rolling(20).mean().iloc[-1] if len(df) >= 20 else ma5
        ma60_s = close_series.rolling(60, min_periods=20).mean()
        ma60 = ma60_s.iloc[-1] if len(df) >= 20 else ma20
        ma60_prev = ma60_s.iloc[-2] if len(df) >= 21 else ma60
        
        # 量能指標 Q60R (當日量 / 60日均量)
        vol_ma60 = vol_series.rolling(60).mean().iloc[-1] if len(df) >= 60 else vol_series.mean()
        latest_vol = vol_series.iloc[-1]
        q60r = round(latest_vol / vol_ma60, 2) if vol_ma60 > 0 else 1.0

        # 歷史高低點
        # Hi5: 前 5 日最高價（不含今日）
        hi5 = high_series.iloc[-6:-1].max() if len(df) >= 6 else high_series.iloc[:-1].max()
        # Hi120: 前 120 日最高價
        hi120 = high_series.iloc[-121:-1].max() if len(df) >= 121 else high_series.iloc[:-1].max()
        # Hi480: 前 480 日最高價（兩年大底）
        hi480 = high_series.iloc[-481:-1].max() if len(df) >= 481 else high_series.iloc[:-1].max()

        close_win20 = close_series.iloc[-20:] if len(close_series) >= 20 else close_series
        hi20_close = float(close_win20.max()) if len(close_win20) else 0.0

        # 20日與60日最低點
        low20 = low_series.iloc[-21:-1].min() if len(df) >= 21 else low_series.iloc[:-1].min()
        low60 = low_series.iloc[-61:-1].min() if len(df) >= 61 else low_series.iloc[:-1].min()

        # D20: 距離 20 日低點幅度 (%)
        latest_close = close_series.iloc[-1]
        latest_open = df['open'].iloc[-1]
        latest_high = df['high'].iloc[-1]
        latest_low = df['low'].iloc[-1]
        latest_avg = df['avg_price'].iloc[-1]
        pct_change = df['pct_change'].iloc[-1]
        turnover_k = df['turnover_k'].iloc[-1]

        d20 = round((latest_close - low20) / low20 * 100.0, 2) if (low20 and low20 > 0) else 0.0
        dist_h20 = round((latest_close - hi20_close) / hi20_close * 100.0, 2) if hi20_close else 0.0
        chase_warning = bool(hi20_close > 0 and latest_close >= hi20_close * 0.985)
        try:
            from decision_card_signals import TEMP_ATH_WATCH, compute_card_temperature

            h20_w = float(high_series.tail(20).max()) if len(high_series) else 0.0
            l20_w = float(low_series.tail(20).min()) if len(low_series) else 0.0
            h60_w = float(high_series.tail(60).max()) if len(high_series) else 0.0
            l60_w = float(low_series.tail(60).min()) if len(low_series) else 0.0
            bias_m = ((float(latest_close) - float(ma20)) / float(ma20) * 100.0) if ma20 else 0.0
            temp_n = compute_card_temperature(
                float(latest_close),
                h20_w,
                l20_w,
                bias_m,
                high60=h60_w,
                low60=l60_w,
                ma60=float(ma60 or 0),
            )
            near_ath = bool(
                (hi120 and float(latest_close) >= float(hi120) * 0.998)
                or (hi480 and float(latest_close) >= float(hi480) * 0.998)
            )
            if near_ath and temp_n >= TEMP_ATH_WATCH:
                chase_warning = True
        except Exception:
            pass
        prev_close = close_series.iloc[-2] if len(df) >= 2 else latest_close
        prev_d20 = round((prev_close - low20) / low20 * 100.0, 2) if (low20 and low20 > 0) else 0.0

        # 5MA 向上勾角判定
        ma5_hook_up = bool(ma5 > ma5_prev and latest_close > ma5)

        # 投信連買判定（近 2 日投信淨買超 > 0）
        trust_consecutive_buy = False
        if len(trust_series) >= 2:
            trust_consecutive_buy = bool(trust_series.iloc[-1] > 0 and trust_series.iloc[-2] > 0)

        # S 級標籤（投信連買 + 5MA向上勾角）
        is_s_tier = bool(trust_consecutive_buy and ma5_hook_up)

        return {
            "stock_id": df['stock_id'].iloc[-1],
            "stock_name": df['stock_name'].iloc[-1],
            "market": df['market'].iloc[-1],
            "close": latest_close,
            "open": latest_open,
            "high": latest_high,
            "low": latest_low,
            "volume": int(latest_vol),
            "turnover_k": turnover_k,
            "avg_price": latest_avg if latest_avg > 0 else latest_close,
            "pct_change": pct_change,
            "q60r": q60r,
            "ma5": round(ma5, 2),
            "ma20": round(ma20, 2),
            "ma60": round(float(ma60), 2) if pd.notna(ma60) else 0.0,
            "ma60_prev": round(float(ma60_prev), 2) if pd.notna(ma60_prev) else 0.0,
            "hi5": hi5,
            "hi20_close": hi20_close,
            "dist_h20": dist_h20,
            "chase_warning": chase_warning,
            "hi120": hi120,
            "hi480": hi480,
            "low20": low20,
            "low60": low60,
            "d20": d20,
            "prev_d20": prev_d20,
            "ma5_hook_up": ma5_hook_up,
            "trust_consecutive_buy": trust_consecutive_buy,
            "is_s_tier": is_s_tier,
            "prev_close": prev_close,
            "foreign_net": int(df['foreign_net'].iloc[-1]),
            "trust_net": int(df['trust_net'].iloc[-1]),
            "dealer_net": int(df['dealer_net'].iloc[-1]),
            "quote_date": (
                str(df["date"].iloc[-1] or "").replace("-", "")[:8]
                if "date" in df.columns
                else ""
            ),
            "ex_close_inside": _ex_close_inside_flag(
                self.db_path,
                str(df["stock_id"].iloc[-1] or ""),
                df,
                float(latest_close),
                cache=self._scale_ex_map(),
            ),
        }


    def execute_all_strategies(self, stock_dfs: Dict[str, pd.DataFrame]) -> Dict[str, List[Dict[str, Any]]]:
        """對所有通過流動性檢驗的標的執行 CaryBot 四大選股與動能定價"""
        res_sel_01 = []
        res_sel_02 = []
        res_sel_03 = []
        res_day_trade = []
        res_overnight = []
        res_leave_zero = []
        res_ma60_lower = []
        res_golden_buy = []
        res_half_year_high = []

        for sid, df in stock_dfs.items():
            info = self.calculate_indicators(df)
            if not info:
                continue
            if _is_half_year_high_break(info):
                enriched = _enrich_decision_fields(df, info)
                enriched["pattern"] = _pattern_tag(enriched)
                if _screen_trend_up_ok(enriched):
                    res_half_year_high.append(enriched)
                continue
            if _skip_long_term_high_push(info):
                continue
            info = _enrich_decision_fields(df, info)
            info["pattern"] = _pattern_tag(info)
            # 整份海選不收空頭：下坡、月K走空／整理、空頭反彈不進任何桶。
            layout_ok = _screen_trend_up_ok(info)

            c = info["close"]
            o = info["open"]
            pct = info["pct_change"]
            q = info["q60r"]
            hi5 = info["hi5"]
            hi120 = info["hi120"]
            hi480 = info["hi480"]
            d20 = info["d20"]
            prev_d20 = info["prev_d20"]
            ma5_hook = info["ma5_hook_up"]
            avg_p = _avg_price_for_safety(info)
            prev_close = info.get("prev_close") or c

            # ------------------------------------------------------------------
            # CaryBot Select 01: 周帶量突破 (5日高 + Q60R > 2.0)
            # ------------------------------------------------------------------
            if layout_ok and hi5 and c >= hi5 and q >= 2.0 and pct > 0.5:
                res_sel_01.append(info)

            # Select 02: 站上季線（昨收在季線下、今日站上）。不是追半年高。
            ma60 = info.get("ma60") or 0
            ma60_prev = info.get("ma60_prev") or ma60
            on_ma60 = False
            if (
                layout_ok
                and ma60 > 0
                and prev_close < ma60_prev
                and c >= ma60
                and pct > 0
                and q >= 1.0
            ):
                res_sel_02.append(info)
                on_ma60 = True

            # Select 03: 止跌＝月低附近有人接、量沒死。不用季低，避免跌很久才彈。
            if (
                layout_ok
                and not on_ma60
                and not info.get("chase_warning")
                and pct > 0
                and q >= 1.0
                and info.get("low20")
                and c <= float(info["low20"]) * 1.06
                and (ma5_hook or c >= o)
            ):
                res_sel_03.append(info)

            # 重點觀察（golden_buy／還在零）：60低 + 獲利≈0 + 月乖離超跌。
            # 觀察不是買。不走 layout_ok：那條要收盤≥月線，月乖離<-10% 必然互斥，桶會永遠空。
            if _golden_buy_ok(info):
                golden = dict(info)
                golden["golden_buy"] = True
                res_golden_buy.append(golden)

            # 黃金買點（leave_zero）＝高低卡獲利剛離 60 曆日低。
            # 不走 layout_ok：那條擋「貼近20日低」且要收盤≥月線，會把相對最低濾掉。
            # 量熱或昨收高低格還在 20 低，才算有人接；空頭／破底／月K走空不進桶。
            if len(df) >= 5:
                from decision_card_signals import calc_volume_rank

                vols = df["volume"].to_numpy(dtype=float)
                closes = df["close"].to_numpy(dtype=float)
                turns = (
                    df["turnover_k"].to_numpy(dtype=float)
                    if "turnover_k" in df.columns
                    else None
                )
                window_n = min(120, len(vols))
                rank = calc_volume_rank(
                    vols[-window_n:],
                    120,
                    closes=closes[-window_n:],
                    turnovers=turns[-window_n:] if turns is not None else None,
                )
                leave_l20 = prev_d20 <= 2.0 and d20 >= 2.0
                vol_hot = leave_l20 or rank <= 20 or q >= 2.0
                close_s = df["close"].astype(float)
                l20c = close_s.rolling(20, min_periods=5).min()
                yest_l20 = float(l20c.iloc[-2]) if len(l20c) >= 2 else 0.0
                yest_hl_low = bool(yest_l20 > 0 and float(info["prev_close"]) <= yest_l20 * 1.002)
                sid_s = str(info.get("stock_id") or "")
                if (
                    _leave_zero_profit_ok(df, info)
                    and (vol_hot or yest_hl_low)
                    and _leave_zero_trend_ok(info)
                    and not _leave_zero_at_short_high(info)
                    and len(sid_s) == 4
                    and sid_s.isdigit()
                ):
                    item = dict(info)
                    item["profit"] = float(info.get("profit_pct") or 0)
                    item["vol_rank_120"] = rank
                    item["leave_l20"] = leave_l20 or yest_hl_low
                    try:
                        from hold_prior_wave import stamp_buy_gate

                        stamp_buy_gate(item, df)
                    except Exception:
                        pass
                    res_leave_zero.append(item)

            # 紅箭確認（ma60_lower）＝已過關代理；與 leave_zero 並列進場。
            # 未過確認的低點首觸不當買。不改 leave_zero 公式。
            if len(df) >= 60:
                try:
                    from buy_exclude import should_exclude_buy
                    from red_arrow_quant import PRODUCT_ENTRY, nav_low_ma60_lower_mask

                    if PRODUCT_ENTRY and bool(nav_low_ma60_lower_mask(df).iloc[-1]):
                        last_i = len(df) - 1
                        # §13 第3輪可換：A2 加 R3c 外資壓力日濾網（不改 ma60_lower 公式）
                        a2_ok = True
                        try:
                            from multi_track_env_gates import keep_a2_red_arrow

                            qday = (
                                str(df["date"].iloc[last_i] or "").replace("-", "")[:8]
                                if "date" in df.columns
                                else ""
                            )
                            mkt = str(
                                (info or {}).get("market")
                                or (info or {}).get("market_type")
                                or ""
                            )
                            a2_ok = bool(
                                keep_a2_red_arrow(self.db_path, qday, market=mkt)
                            )
                        except Exception:
                            a2_ok = True
                        if a2_ok and not should_exclude_buy(df, last_i):
                            item = dict(info)
                            item["ma60_lower"] = True
                            item["entry_stage"] = "buy"
                            item["bucket_key"] = "ma60_lower"
                            try:
                                from hold_prior_wave import stamp_buy_gate

                                stamp_buy_gate(item, df)
                            except Exception:
                                pass
                            res_ma60_lower.append(item)
                except Exception:
                    pass

            # ------------------------------------------------------------------
            # 當沖動能專區：量能放大 (Q60R >= 2.0)、5MA 向上、振幅 2.0%~8.0%
            # ------------------------------------------------------------------
            if layout_ok and q >= 2.0 and ma5_hook and 2.0 <= pct <= 8.5:
                day_trade_item = dict(info)
                day_trade_item["entry_price"] = c
                day_trade_item["target_1"] = round(c * 1.03, 2)   # +3% 第一停利
                day_trade_item["target_2"] = round(c * 1.06, 2)   # +6% 第二衝頂
                day_trade_item["stop_loss"] = round(avg_p, 2)     # 均價停損
                day_trade_item["ratio_plan"] = "day_trade"
                raw_avg = _raw_official_avg(df)
                if raw_avg is not None:
                    day_trade_item["avg_price_official"] = raw_avg
                res_day_trade.append(day_trade_item)

            # ------------------------------------------------------------------
            # 隔日沖精選專區：尾盤強勢實體紅K (收盤>開盤1.8%)、量比 Q60R >= 1.8
            # ------------------------------------------------------------------
            if layout_ok and q >= 1.8 and c >= o * 1.018 and c > info["ma20"] and pct >= 2.5:
                overnight_item = dict(info)
                overnight_item["buy_range"] = f"{round(c * 0.992, 2)} ~ {c}"
                overnight_item["target_gap"] = f"{round(c * 1.035, 2)} ~ {round(c * 1.048, 2)}" # +3.5%~+4.8%
                overnight_item["target_max"] = round(c * 1.07, 2) # +7% 衝頂價
                overnight_item["defense_price"] = round(min(o, avg_p), 2) # 保本防守價
                overnight_item["ratio_plan"] = "overnight"
                res_overnight.append(overnight_item)

        # 排序：少追排最後。佈局桶按 60 日低獲利低→高（剛離基準在前）。
        # 當沖／隔日沖仍看量比與 S 級，那是盤中節奏不是 60 日獲利。
        def _nprofit(x):
            try:
                v = x.get("profit")
                if v is None:
                    v = x.get("profit_pct")
                return float(v or 0)
            except (TypeError, ValueError):
                return 0.0

        layout_sort = lambda x: (
            1 if x.get("chase_warning") else 0,
            _nprofit(x),
        )
        session_sort = lambda x: (
            0 if x.get("chase_warning") else 1,
            1 if x.get("is_s_tier", False) else 0,
            x.get("q60r", 0.0),
        )
        res_sel_01.sort(key=layout_sort)
        res_sel_02.sort(key=layout_sort)
        res_sel_03.sort(key=layout_sort)
        res_day_trade.sort(key=session_sort, reverse=True)
        res_overnight.sort(key=session_sort, reverse=True)
        res_leave_zero.sort(
            key=lambda x: (
                1 if x.get("chase_warning") else 0,
                0 if x.get("leave_l20") else 1,
                _nprofit(x),
            )
        )
        res_ma60_lower.sort(
            key=lambda x: (
                1 if x.get("chase_warning") else 0,
                _nprofit(x),
            )
        )

        res_golden_buy.sort(
            key=lambda x: (
                1 if x.get("chase_warning") else 0,
                float(x.get("bias_monthly") or 0),
                _nprofit(x),
            )
        )
        res_half_year_high.sort(key=layout_sort)

        raw = {
            "select_01": res_sel_01,
            "select_02": res_sel_02,
            "select_03": res_sel_03,
            "half_year_high": res_half_year_high,
            "leave_zero": res_leave_zero,
            "ma60_lower": res_ma60_lower,
            "golden_buy": res_golden_buy,
            "day_trade": res_day_trade,
            "overnight": res_overnight,
        }
        return {key: stamp_entry_stars(rows, key) for key, rows in raw.items()}

    @staticmethod
    def _row_for_bot(item: Dict[str, Any]) -> Dict[str, Any]:
        out = dict(item)
        out["code"] = str(item.get("stock_id") or "")
        out["name"] = item.get("stock_name") or ""
        out["score"] = int(round(float(item.get("q60r") or 0) * 10))
        return out

    def _enrich_session_trade_rows(
        self,
        session_rows: List[Dict[str, Any]],
        target_date: str,
        bucket_key: str = "",
    ) -> List[Dict[str, Any]]:
        """把 screen_sessions 桶資料補上昨收行情，供當沖／隔日沖盤中複核。"""
        if not session_rows:
            return []
        codes = [str(r.get("stock_id") or "").strip() for r in session_rows]
        codes = [c for c in codes if c]
        if not codes:
            return []
        conn = self._get_connection()
        placeholders = ",".join("?" * len(codes))
        df = pd.read_sql_query(
            f"""
            SELECT stock_id, stock_name, close, volume, turnover_k, pct_change,
                   foreign_net, trust_net, dealer_net, avg_price
            FROM daily_quotes
            WHERE date = ? AND stock_id IN ({placeholders})
            """,
            conn,
            params=[target_date] + codes,
        )
        conn.close()
        by_id = {str(r["stock_id"]): r.to_dict() for _, r in df.iterrows()}
        out: List[Dict[str, Any]] = []
        for sr in session_rows:
            sid = str(sr.get("stock_id") or "").strip()
            if not sid:
                continue
            q = by_id.get(sid) or {}
            # 目標日官方收優先：不准舊 session pick_close 配今日漲跌％（話筒價錯）。
            # 無目標日柱才退回海選當日 pick_close。
            official_close = q.get("close")
            pick_close = sr.get("pick_close")
            close_v = official_close if official_close is not None else pick_close
            item: Dict[str, Any] = {
                "stock_id": sid,
                "stock_name": sr.get("stock_name") or q.get("stock_name") or "",
                "close": close_v,
                "hi20_close": sr.get("hi20_close"),
                "entry_price": sr.get("entry_price"),
                "defense_price": sr.get("defense_price"),
                "chase_warning": bool(sr.get("chase_warning")),
            }
            for key in (
                "volume",
                "turnover_k",
                "pct_change",
                "foreign_net",
                "trust_net",
                "dealer_net",
                "avg_price",
            ):
                if q.get(key) is not None:
                    item[key] = q[key]
            if bucket_key in ("day_trade", "overnight"):
                try:
                    close_f = float(item.get("close") or 0)
                except (TypeError, ValueError):
                    close_f = 0.0
                if close_f > 0:
                    item["ratio_plan"] = bucket_key
                    # 推算＋3%／＋6%／切入要以目標日官方收，不准鎖死舊 pick。
                    if official_close is not None:
                        item["entry_price"] = close_f
                    try:
                        avg_v = float(item.get("avg_price") or 0)
                    except (TypeError, ValueError):
                        avg_v = 0.0
                    if avg_v > 0:
                        item["avg_price_official"] = avg_v
            out.append(item)
        return out

    def _session_as_of_fresh_enough(self, session_as_of: str, target_date: str) -> bool:
        """海選桶空白回退：只准目標日或上一開市日，不准隔很多天舊名單。"""
        ta = str(target_date or "").replace("-", "")[:8]
        sa = str(session_as_of or "").replace("-", "")[:8]
        if not ta or not sa or len(ta) != 8 or len(sa) != 8:
            return False
        if sa == ta:
            return True
        try:
            from tw_holidays import previous_tw_trading_day

            prev = previous_tw_trading_day(ta, self.db_path)
        except Exception:
            prev = ""
        return bool(prev) and sa == str(prev).replace("-", "")[:8]

    def _load_bucket_rows_fresh(
        self, bucket_key: str, target_date: str
    ) -> List[Dict[str, Any]]:
        """讀目標日桶；無則只回退上一開市日，過舊當空。"""
        from screen_sessions import latest_bucket_as_of, load_bucket_rows

        target = str(target_date or "").replace("-", "")[:8]
        rows = load_bucket_rows(self.db_path, bucket_key, target)
        if rows:
            return rows
        latest = latest_bucket_as_of(self.db_path, bucket_key)
        if latest and self._session_as_of_fresh_enough(latest, target):
            return load_bucket_rows(self.db_path, bucket_key, latest)
        return []

    def trade_bucket_cache_ready(
        self, bucket_key: str, target_date: Optional[str] = None
    ) -> bool:
        """當沖／隔日沖可否讀該桶新鮮海選（目標日或上一開市日）。"""
        from screen_sessions import latest_bucket_as_of

        target = str(target_date or self.get_latest_trading_date() or "").replace("-", "")[
            :8
        ]
        bucket = str(bucket_key or "").strip()
        if not target or not bucket:
            return False
        latest = latest_bucket_as_of(self.db_path, bucket)
        return bool(latest and self._session_as_of_fresh_enough(latest, target))

    def leave_zero_cache_ready(self, target_date: Optional[str] = None) -> bool:
        """剛離零可否讀新鮮海選桶（目標日或上一開市日有 leave_zero／golden_buy）。"""
        return self.trade_bucket_cache_ready(
            "leave_zero", target_date
        ) or self.trade_bucket_cache_ready("golden_buy", target_date)

    def _screen_trade_bucket_from_cache(
        self, bucket_key: str, target_date: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        target_date = target_date or self.get_latest_trading_date()
        rows = self._load_bucket_rows_fresh(bucket_key, str(target_date or ""))
        if not rows:
            _remember_live_judges(self.db_path, bucket_key, [], as_of=str(target_date or ""))
            return []
        enriched = self._enrich_session_trade_rows(rows, target_date, bucket_key)
        bot_rows = [self._row_for_bot(x) for x in enriched]
        _remember_live_judges(self.db_path, bucket_key, bot_rows, as_of=str(target_date or ""))
        return bot_rows

    def screen_daytrade(self, target_date: Optional[str] = None) -> List[Dict[str, Any]]:
        """主選單當沖：只讀海選快取 + 盤中 MIS 複核，不跑全市場掃描。"""
        target_date = target_date or self.get_latest_trading_date()
        return self._screen_trade_bucket_from_cache("day_trade", target_date)

    def screen_overnight(self, target_date: Optional[str] = None) -> List[Dict[str, Any]]:
        """主選單隔日沖：只讀海選快取 + 盤中 MIS 複核，不跑全市場掃描。"""
        target_date = target_date or self.get_latest_trading_date()
        return self._screen_trade_bucket_from_cache("overnight", target_date)

    def screen_pressure_support(
        self, tag: str, target_date: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """主選單壓撐觀察：三標籤自選；只觀察不是買訊。官方收、未收不當收。"""
        from pressure_support_watch import screen_pressure_support as _screen

        as_of = str(target_date or self.get_latest_trading_date() or "").replace("-", "")[:8]
        rows = _screen(self.db_path, tag, as_of=as_of)
        bot_rows = [self._row_for_bot(x) for x in rows]
        try:
            _remember_live_judges(
                self.db_path,
                f"pressure_{str(tag or '').strip()}",
                bot_rows,
                as_of=as_of,
            )
        except Exception:
            pass
        return bot_rows

    def _load_close_frames(
        self, codes: Sequence[str], as_of: str
    ) -> Dict[str, pd.DataFrame]:
        """讀候選檔最近約 90 曆日官方收（含 as_of），不寫入、不補未收盤。"""
        codes = [str(c).strip() for c in codes if str(c).strip()]
        if not codes:
            return {}
        as_of = str(as_of or "").replace("-", "")[:8]
        lo = ""
        if as_of:
            try:
                lo = (datetime.strptime(as_of, "%Y%m%d") - timedelta(days=90)).strftime(
                    "%Y%m%d"
                )
            except ValueError:
                lo = ""
        conn = self._get_connection()
        placeholders = ",".join("?" * len(codes))
        params: List[Any] = list(codes)
        extra = ""
        if as_of:
            extra += " AND REPLACE(date,'-','') <= ?"
            params.append(as_of)
        if lo:
            extra += " AND REPLACE(date,'-','') >= ?"
            params.append(lo)
        df = pd.read_sql_query(
            f"""
            SELECT stock_id, date, open, high, low, close, volume, turnover_k
            FROM daily_quotes
            WHERE stock_id IN ({placeholders}){extra}
            ORDER BY stock_id, date
            """,
            conn,
            params=params,
        )
        conn.close()
        if df is None or df.empty:
            return {}
        df["date"] = df["date"].astype(str).str.replace("-", "", regex=False)
        out: Dict[str, pd.DataFrame] = {}
        for sid, g in df.groupby("stock_id"):
            out[str(sid)] = g.reset_index(drop=True)
        return out

    def _load_profit_scan_frames(
        self, as_of: str
    ) -> Tuple[Dict[str, pd.DataFrame], Set[str]]:
        """剛脫離零名單：上市櫃＋興櫃 90 曆日官方收。興櫃撞號用 emerging_quotes。"""
        as_of = str(as_of or "").replace("-", "")[:8]
        if not as_of:
            return {}, set()
        lo = ""
        try:
            lo = (datetime.strptime(as_of, "%Y%m%d") - timedelta(days=90)).strftime(
                "%Y%m%d"
            )
        except ValueError:
            lo = ""
        conn = self._get_connection()
        frames: Dict[str, pd.DataFrame] = {}
        em_ids: Set[str] = set()

        def _window_sql(table: str, hi: str) -> Tuple[str, List[Any]]:
            extra = " AND REPLACE(date,'-','') <= ?"
            params: List[Any] = [hi]
            if lo:
                extra += " AND REPLACE(date,'-','') >= ?"
                params.append(lo)
            sql = f"""
            SELECT stock_id, stock_name, date, open, high, low, close, volume, turnover_k
            FROM {table}
            WHERE close > 0{extra}
            ORDER BY stock_id, date
            """
            return sql, params

        try:
            sql, params = _window_sql("daily_quotes", as_of)
            df = pd.read_sql_query(sql, conn, params=params)
        except Exception:
            df = pd.DataFrame()
        if df is not None and not df.empty:
            df["date"] = df["date"].astype(str).str.replace("-", "", regex=False)
            for sid, g in df.groupby("stock_id"):
                g = g.reset_index(drop=True)
                if str(g["date"].iloc[-1] or "")[:8] != as_of:
                    continue
                frames[str(sid)] = g
        em_as_of = ""
        try:
            from emerging_quotes import ensure_emerging_table

            ensure_emerging_table(self.db_path)
            row = conn.execute(
                "SELECT MAX(REPLACE(date,'-','')) FROM emerging_quotes "
                "WHERE REPLACE(date,'-','') <= ?",
                (as_of,),
            ).fetchone()
            em_as_of = str(row[0] or "").replace("-", "")[:8] if row and row[0] else ""
        except Exception:
            em_as_of = ""
        # 興櫃窗上緣用 as_of（與上市櫃同一基準日）。不准用落後的 em_as_of
        # 當「今日」去判 leave_zero，否則勝率會把舊日藍▲當成今日推播。
        if em_as_of:
            try:
                sql, params = _window_sql("emerging_quotes", as_of)
                edf = pd.read_sql_query(sql, conn, params=params)
            except Exception:
                edf = pd.DataFrame()
            if edf is not None and not edf.empty:
                edf["date"] = edf["date"].astype(str).str.replace("-", "", regex=False)
                for sid, g in edf.groupby("stock_id"):
                    g = g.reset_index(drop=True)
                    if str(g["date"].iloc[-1] or "")[:8] != as_of:
                        continue
                    key = str(sid)
                    frames[key] = g
                    em_ids.add(key)
        conn.close()
        return frames, em_ids

    def screen_leave_zero_now(
        self, target_date: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """主選單剛離零：海選黃金買點＋重點觀察快取，盤中現價複核獲利剛離零。

        未收盤柱只活在記憶體，不准寫進 daily_quotes。
        """
        from decision_card_signals import (
            cal60_low_close_at,
            card_alerts_for_df,
            leave_zero_screen_ok,
            profit_pct_cal60_series,
        )
        from live_quote import is_live_merge_window
        from universe import is_screen_equity

        as_of = str(target_date or self.get_latest_trading_date() or "").replace("-", "")[:8]
        # 與當沖同一閘：空白回退只准目標日／上一開市日，不准隔很多天舊離零名單。
        lz_rows = self._load_bucket_rows_fresh("leave_zero", as_of)
        gb_rows = self._load_bucket_rows_fresh("golden_buy", as_of)
        by_id: Dict[str, Dict[str, Any]] = {}
        lz_ids = set()
        for sr in lz_rows:
            sid = str(sr.get("stock_id") or "").strip()
            if not sid or not is_screen_equity(sid, str(sr.get("stock_name") or "")):
                continue
            lz_ids.add(sid)
            by_id[sid] = sr
        live_on = bool(is_live_merge_window())
        if live_on:
            for sr in gb_rows:
                sid = str(sr.get("stock_id") or "").strip()
                if not sid or sid in by_id:
                    continue
                if not is_screen_equity(sid, str(sr.get("stock_name") or "")):
                    continue
                by_id[sid] = sr
        if not by_id:
            _remember_live_judges(self.db_path, "leave_zero", [], as_of=as_of)
            return []
        codes = list(by_id.keys())
        frames = self._load_close_frames(codes, as_of)
        quotes: Dict[str, Dict[str, Any]] = {}
        live_skipped = False
        if live_on:
            try:
                from midday_review import fetch_mis_batch

                quotes = fetch_mis_batch(codes, self.db_path) or {}
            except Exception:
                quotes = {}
            if not quotes:
                live_skipped = True
        out: List[Dict[str, Any]] = []
        for sid, sr in by_id.items():
            df = frames.get(sid)
            if df is None or len(df) < 2:
                continue
            try:
                from wayne_navigator import frame_for_cal60_profit

                profit_df = frame_for_cal60_profit(df, self.db_path)
                profits = profit_pct_cal60_series(profit_df)
                floor = float(cal60_low_close_at(profit_df, -1) or 0)
                official_pt = float(profits.iloc[-1])
                official_py = float(profits.iloc[-2]) if len(profits) >= 2 else 99.0
                ya, ta_off = card_alerts_for_df(profit_df)
            except Exception:
                continue
            last_close = float(df["close"].iloc[-1] or 0)
            last_vol = 0.0
            item: Dict[str, Any] = {
                "stock_id": sid,
                "stock_name": sr.get("stock_name") or "",
                "chase_warning": bool(sr.get("chase_warning")),
                "cal60_low": floor,
                "close": last_close,
                "yest_profit_pct": official_pt if live_on and not live_skipped else official_py,
            }
            try:
                vols = df["volume"].astype(float)
                base = (
                    float(vols.iloc[-61:-1].mean())
                    if len(vols) >= 61
                    else float(vols.iloc[:-1].mean())
                    if len(vols) > 1
                    else 0.0
                )
                last_vol = float(vols.iloc[-1] or 0)
                item["volume"] = int(last_vol)
                item["q60r"] = (last_vol / base) if base > 0 else 0.0
            except Exception:
                item["q60r"] = 0.0
            if live_on and not live_skipped:
                q = quotes.get(sid) or {}
                raw_px = q.get("price") if q.get("price") is not None else q.get("close")
                if raw_px is None or floor <= 0:
                    continue
                price = float(raw_px)
                live_profit = round((price - floor) / floor * 100.0, 1)
                today_alert = "60低" if price <= floor * 1.005 else "No"
                ok, _reason = leave_zero_screen_ok(
                    official_pt,
                    live_profit,
                    yest_alert=ta_off,
                    today_alert=today_alert,
                )
                if not ok:
                    continue
                yest_c = q.get("yesterday_close")
                pct = None
                try:
                    if yest_c:
                        pct = (price - float(yest_c)) / float(yest_c) * 100.0
                except (TypeError, ValueError, ZeroDivisionError):
                    pct = q.get("pct")
                live_vol = int(q.get("volume") or 0)
                if live_vol > 0:
                    item["volume"] = live_vol
                    if item.get("q60r") and last_vol > 0:
                        item["q60r"] = item["q60r"] * (live_vol / last_vol)
                item["profit"] = live_profit
                item["profit_pct"] = live_profit
                item["live"] = {
                    "price": price,
                    "change": q.get("change"),
                    "pct": pct,
                    "update_time": q.get("update_time", ""),
                    "yesterday_close": yest_c,
                }
            else:
                if sid not in lz_ids:
                    continue
                ok, _reason = leave_zero_screen_ok(
                    official_py,
                    official_pt,
                    yest_alert=ya,
                    today_alert=ta_off,
                )
                if not ok:
                    continue
                item["profit"] = official_pt
                item["profit_pct"] = official_pt
                if live_skipped:
                    item["_live_skipped"] = True
            out.append(item)
        out.sort(
            key=lambda x: (
                1 if x.get("chase_warning") else 0,
                float(x.get("profit_pct") if x.get("profit_pct") is not None else 99),
                -(float(x.get("q60r") or 0)),
            )
        )
        bot_rows = [self._row_for_bot(x) for x in stamp_entry_stars(out, "leave_zero")]
        _remember_live_judges(self.db_path, "leave_zero", bot_rows, as_of=as_of)
        return bot_rows

    def screen_leave_zero_pick(
        self, target_date: Optional[str] = None, *, pick: str = "0"
    ) -> List[Dict[str, Any]]:
        """剛脫離零：昨獲利貼零、今離開 0。掃高低卡（含興櫃），不改海選黃金買點公式。未收盤不寫庫。"""
        del pick
        from live_quote import is_live_merge_window

        as_of = str(target_date or self.get_latest_trading_date() or "").replace("-", "")[:8]
        live_on = bool(is_live_merge_window())
        cache_key = (str(self.db_path), as_of, "0", False)
        # 盤中現價會變，不准快取最終名單；只快取非盤中窗。
        if not live_on:
            now = time.monotonic()
            with _LEAVE_ZERO_PICK_LOCK:
                hit = _LEAVE_ZERO_PICK_CACHE.get(cache_key)
                if hit and (now - float(hit[0])) < _LEAVE_ZERO_PICK_TTL_SEC:
                    return copy.deepcopy(hit[1])
        rows = self._screen_leave_zero_from_profit(
            target_date,
            days_ago=0,
            mode="ago",
            star_key="leave_zero",
        )
        if not live_on:
            with _LEAVE_ZERO_PICK_LOCK:
                _LEAVE_ZERO_PICK_CACHE[cache_key] = (time.monotonic(), copy.deepcopy(rows))
                if len(_LEAVE_ZERO_PICK_CACHE) > 16:
                    oldest = min(
                        _LEAVE_ZERO_PICK_CACHE.items(), key=lambda kv: float(kv[1][0])
                    )
                    _LEAVE_ZERO_PICK_CACHE.pop(oldest[0], None)
        return rows

    def _screen_leave_zero_from_profit(
        self,
        target_date: Optional[str],
        *,
        days_ago: int,
        mode: str,
        star_key: str,
        frames: Optional[Dict[str, pd.DataFrame]] = None,
        em_ids: Optional[Set[str]] = None,
    ) -> List[Dict[str, Any]]:
        """全市場高低卡獲利序列：剛脫離零＝今天這根是實綠第一天離零。含興櫃。"""
        from decision_card_signals import (
            cal60_low_close_at,
            profit_pct_cal60_series,
        )
        from live_quote import is_live_merge_window
        from universe import is_screen_equity

        as_of = str(target_date or self.get_latest_trading_date() or "").replace("-", "")[:8]
        pick = "z" if str(mode or "") == "zero" else str(int(days_ago or 0))
        if frames is None:
            frames, em_ids = self._load_profit_scan_frames(as_of)
        em_ids = em_ids or set()
        if not frames:
            _remember_live_judges(
                self.db_path, "leave_zero", [], as_of=as_of, pick=pick
            )
            return []
        types: Dict[str, str] = {}
        try:
            conn = self._get_connection()
            types = {
                str(sid): str(atype or "")
                for sid, atype in conn.execute(
                    "SELECT stock_id, asset_type FROM stock_universe"
                )
            }
            conn.close()
        except Exception:
            types = {}
        codes: List[str] = []
        names: Dict[str, str] = {}
        for sid, df in frames.items():
            name = ""
            try:
                name = str(df["stock_name"].iloc[-1] or "")
            except Exception:
                name = ""
            if not is_screen_equity(sid, name, types.get(sid)):
                continue
            codes.append(sid)
            names[sid] = name
        if not codes:
            _remember_live_judges(
                self.db_path, "leave_zero", [], as_of=as_of, pick=pick
            )
            return []
        # 盤中只對「官方柱已過剛離零閘」的候選打 MIS，不准對全市場兩千檔逐批。
        live_on = bool(is_live_merge_window())
        out: List[Dict[str, Any]] = []
        n_ago = int(days_ago or 0)
        ex_cache = self._scale_ex_map() if str(mode or "") == "ago" else None
        official_key = (
            str(self.db_path),
            as_of,
            str(mode or ""),
            int(days_ago or 0),
            str(star_key or ""),
        )
        official_hit = None
        now_m = time.monotonic()
        with _LEAVE_ZERO_PICK_LOCK:
            hit = _LEAVE_ZERO_OFFICIAL_CACHE.get(official_key)
            if hit and (now_m - float(hit[0])) < _LEAVE_ZERO_OFFICIAL_TTL_SEC:
                official_hit = copy.deepcopy(hit[1])
        if official_hit is not None:
            out = official_hit
        else:
            for sid in codes:
                df = frames.get(sid)
                if df is None or len(df) < 2:
                    continue
                try:
                    from wayne_navigator import frame_for_cal60_profit

                    profit_df = frame_for_cal60_profit(df, self.db_path)
                    profits = profit_pct_cal60_series(profit_df)
                    floor = float(cal60_low_close_at(profit_df, -1) or 0)
                    official_pt = float(profits.iloc[-1])
                except Exception:
                    continue
                if mode == "ago" and not _leave_zero_left_n_ago(profits, n_ago, df=df):
                    continue
                last_close = float(df["close"].iloc[-1] or 0)
                prev_close = float(df["close"].iloc[-2] or 0) if len(df) >= 2 else last_close
                try:
                    ma20 = float(
                        pd.to_numeric(df["close"], errors="coerce")
                        .rolling(20, min_periods=5)
                        .mean()
                        .iloc[-1]
                        or 0
                    )
                except Exception:
                    ma20 = 0.0
                try:
                    last_vol_chk = float(df["volume"].iloc[-1] or 0)
                except Exception:
                    last_vol_chk = 0.0
                if not _leave_zero_radar_row_ok(
                    close=last_close,
                    prev_close=prev_close,
                    ma20=ma20,
                    volume=last_vol_chk,
                ):
                    continue
                last_vol = 0.0
                leave_date = as_of
                if n_ago > 0 and len(df) >= n_ago + 1:
                    leave_date = str(df["date"].iloc[-(n_ago + 1)] or "")[:8] or as_of
                try:
                    hi20 = float(pd.to_numeric(df["close"], errors="coerce").iloc[-20:].max() or 0)
                except Exception:
                    hi20 = 0.0
                item: Dict[str, Any] = {
                    "stock_id": sid,
                    "stock_name": names.get(sid) or "",
                    "chase_warning": bool(hi20 > 0 and last_close >= hi20 * 0.985),
                    "cal60_low": floor,
                    "close": last_close,
                    "leave_days": n_ago,
                    "src_as_of": leave_date,
                    "quote_source": "emerging_quotes" if sid in em_ids else "daily_quotes",
                    "bias_monthly": (
                        round((last_close - ma20) / ma20 * 100.0, 1) if ma20 > 0 else 0.0
                    ),
                    "ma20": ma20,
                }
                try:
                    vols = df["volume"].astype(float)
                    base = (
                        float(vols.iloc[-61:-1].mean())
                        if len(vols) >= 61
                        else float(vols.iloc[:-1].mean())
                        if len(vols) > 1
                        else 0.0
                    )
                    last_vol = float(vols.iloc[-1] or 0)
                    item["volume"] = int(last_vol)
                    item["q60r"] = (last_vol / base) if base > 0 else 0.0
                    if "turnover_k" in df.columns:
                        item["turnover_k"] = float(df["turnover_k"].iloc[-1] or 0)
                except Exception:
                    item["q60r"] = 0.0
                if not _leave_zero_pick_ok(mode, official_pt):
                    continue
                item["profit"] = official_pt
                item["profit_pct"] = official_pt
                if mode == "ago":
                    info = _leave_zero_now_trend_info(
                        df,
                        last_close=None,
                        stock_id=sid,
                        db_path=self.db_path,
                        cache=ex_cache if ex_cache is not None else self._scale_ex_map(),
                    )
                    info["stock_id"] = sid
                    ok = bool(info) and _leave_zero_trend_ok(info)
                    item["trend_up_now"] = bool(ok)
                    item["trend_now_label"] = "趨勢已向上" if ok else "趨勢還沒向上"
                    for key in ("ma20", "ma60", "low20", "d20", "monthly_stage_kind"):
                        if key in info:
                            item[key] = info[key]
                try:
                    from hold_prior_wave import stamp_buy_gate

                    stamp_buy_gate(item, df)
                except Exception:
                    pass
                # 買點排除層（勝率／剛脫離零共用）：不改 leave_zero 公式本體
                try:
                    from buy_exclude import should_exclude_buy

                    if should_exclude_buy(
                        profit_df,
                        quote_source=str(item.get("quote_source") or ""),
                    ):
                        continue
                except Exception:
                    pass
                out.append(item)
            with _LEAVE_ZERO_PICK_LOCK:
                _LEAVE_ZERO_OFFICIAL_CACHE[official_key] = (
                    time.monotonic(),
                    copy.deepcopy(out),
                )
                if len(_LEAVE_ZERO_OFFICIAL_CACHE) > 16:
                    oldest = min(
                        _LEAVE_ZERO_OFFICIAL_CACHE.items(),
                        key=lambda kv: float(kv[1][0]),
                    )
                    _LEAVE_ZERO_OFFICIAL_CACHE.pop(oldest[0], None)
        if live_on and out:
            # 先按官方欄排序，再只對前段打 MIS（避免候選變多時一次打百檔）
            if mode == "zero":
                out.sort(
                    key=lambda x: (
                        float(x.get("bias_monthly") or 0),
                        -float(x.get("turnover_k") or 0),
                    )
                )
            else:
                out.sort(
                    key=lambda x: (
                        0 if x.get("trend_up_now") else 1,
                        1 if x.get("chase_warning") else 0,
                        float(
                            x.get("profit_pct")
                            if x.get("profit_pct") is not None
                            else 99
                        ),
                        -(float(x.get("q60r") or 0)),
                    )
                )
            listed = [
                str(x.get("stock_id") or "")
                for x in out
                if str(x.get("stock_id") or "") not in em_ids
            ]
            listed = [c for c in listed if c][: int(LEAVE_ZERO_MIS_CAP)]
            mis_ids = set(listed)
            quotes: Dict[str, Dict[str, Any]] = {}
            try:
                from midday_review import fetch_mis_batch

                if listed:
                    quotes = fetch_mis_batch(listed, self.db_path) or {}
            except Exception:
                quotes = {}
            em_codes = [
                str(x.get("stock_id") or "")
                for x in out
                if str(x.get("stock_id") or "") in em_ids
            ]
            em_codes = [c for c in em_codes if c]
            em_quotes: Dict[str, Dict[str, Any]] = {}
            if em_codes:
                try:
                    from winrate_buypoint import _fetch_emerging_official_quotes

                    em_quotes = _fetch_emerging_official_quotes(em_codes) or {}
                except Exception:
                    em_quotes = {}
            live_cache = (
                ex_cache if ex_cache is not None else self._scale_ex_map()
            )
            if not quotes:
                for item in out:
                    if str(item.get("stock_id") or "") not in em_ids:
                        item["_live_skipped"] = True
            kept: List[Dict[str, Any]] = []
            for item in out:
                sid = str(item.get("stock_id") or "")
                if not sid:
                    continue
                if sid in em_ids:
                    verdict = _apply_leave_zero_live_quote(
                        item,
                        em_quotes.get(sid) or {},
                        mode=mode,
                        frames=frames,
                        db_path=self.db_path,
                        ex_cache=live_cache,
                    )
                    if verdict == "drop":
                        continue
                    if verdict == "unused":
                        item["_emerging_live_unused"] = True
                    else:
                        item.pop("_emerging_live_unused", None)
                    kept.append(item)
                    continue
                if not quotes or sid not in mis_ids:
                    if quotes and sid not in mis_ids:
                        continue
                    kept.append(item)
                    continue
                verdict = _apply_leave_zero_live_quote(
                    item,
                    quotes.get(sid) or {},
                    mode=mode,
                    frames=frames,
                    db_path=self.db_path,
                    ex_cache=live_cache,
                )
                if verdict == "drop":
                    continue
                if verdict == "unused":
                    item["_live_skipped"] = True
                kept.append(item)
            out = kept
        if mode == "zero":
            out.sort(
                key=lambda x: (
                    float(x.get("bias_monthly") or 0),
                    -float(x.get("turnover_k") or 0),
                )
            )
        else:
            out.sort(
                key=lambda x: (
                    0 if x.get("trend_up_now") else 1,
                    1 if x.get("chase_warning") else 0,
                    float(x.get("profit_pct") if x.get("profit_pct") is not None else 99),
                    -(float(x.get("q60r") or 0)),
                )
            )
        if LEAVE_ZERO_RADAR_CAP:
            out = out[: int(LEAVE_ZERO_RADAR_CAP)]
        bot_rows = [self._row_for_bot(x) for x in stamp_entry_stars(out, star_key)]
        _remember_live_judges(
            self.db_path, "leave_zero", bot_rows, as_of=as_of, pick=pick
        )
        return bot_rows

    def run_emerging_screening(
        self, target_date: Optional[str] = None, sync: bool = False
    ) -> Dict[str, Any]:
        """興櫃獨立海選：只跑黃金買點／重點觀察。不寫進上市櫃海選桶。"""
        from emerging_quotes import (
            emerging_date_count,
            load_emerging_frames,
            sync_emerging_quotes,
        )

        if sync or emerging_date_count(self.db_path) < 20:
            sync_emerging_quotes(self.db_path)
        dfs = load_emerging_frames(self.db_path, target_date)
        raw = self.execute_all_strategies(dfs) if dfs else {}
        as_of = str(target_date or "")
        if not as_of and dfs:
            as_of = str(next(iter(dfs.values()))["date"].iloc[-1] or "").replace("-", "")[:8]
        return {
            "leave_zero": list(raw.get("leave_zero") or []),
            "ma60_lower": list(raw.get("ma60_lower") or []),
            "golden_buy": list(raw.get("golden_buy") or []),
            "as_of": as_of,
            "universe": "EM",
            "n": len(dfs),
        }

    def run_full_screening(self, target_date: Optional[str] = None) -> Dict[str, Any]:
        return execute_full_screening(self.db_path, target_date)


ENTRY_STAR_N = 5
LEAVE_ZERO_STAR_N = ENTRY_STAR_N
LEAVE_ZERO_RADAR_CAP = 8
# 盤中 MIS 只打官方候選前段；話筒只列 8 檔，留足 live 被濾掉的餘裕。不准兩千檔全打。
LEAVE_ZERO_MIS_CAP = 64

_BUCKET_FROM_LABEL = {
    "黃金買點": "leave_zero",
    "買點": "leave_zero",
    "紅箭確認": "ma60_lower",
    "紅箭買點": "ma60_lower",
    "重點觀察": "golden_buy",
    "還在零": "golden_buy",
    "優先看": "revenue_cross",
    "周帶量": "select_01",
    "半年高": "half_year_high",
    "站上季線": "select_02",
    "止跌": "select_03",
    "當沖": "day_trade",
    "隔日沖": "overnight",
    "剛離零": "leave_zero",
    "剛脫離零": "leave_zero",
    "獲利為零": "golden_buy",
    "脫離1": "leave_zero",
    "脫離2": "leave_zero",
    "脫離3": "leave_zero",
    "剛離1": "leave_zero",
    "剛離2": "leave_zero",
    "剛離3": "leave_zero",
}

_STAR_BASE = {
    "leave_zero": 3,
    "ma60_lower": 3,
    "golden_buy": 1,
    "revenue_cross": 2,
    "select_03": 2,
    "select_02": 2,
    "select_01": 1,
    "half_year_high": 1,
    "day_trade": 2,
    "overnight": 2,
}


def _profit_num(item: Dict[str, Any]) -> Optional[float]:
    for key in ("profit_pct", "profit"):
        raw = item.get(key)
        if raw is None or raw == "":
            continue
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None
    return None


def bucket_key_of(
    item: Optional[Dict[str, Any]] = None,
    bucket_key: str = "",
    bucket_label: str = "",
) -> str:
    key = str(bucket_key or "").strip()
    if key:
        return key
    lab = str(bucket_label or "").strip()
    for name, mapped in _BUCKET_FROM_LABEL.items():
        if lab == name or lab.startswith(name):
            return mapped
    row = item or {}
    if row.get("golden_buy"):
        return "golden_buy"
    return str(row.get("bucket_key") or "").strip()


def entry_star_count(
    item: Optional[Dict[str, Any]] = None,
    bucket_key: str = "",
    bucket_label: str = "",
) -> int:
    """海選切入星：0～5。滿五星＝黃金買點按表該買，不靠投信連買或輪動進。

    重點觀察不是買訊，最高四星。少追／流出／逆風／高β不能滿五星。
    剛離／脫離名單：還沒向上最高兩星。四星＝趨勢已向上、獲利還在 0～5%、沒少追沒破線。
    """
    row = item or {}
    key = bucket_key_of(row, bucket_key, bucket_label)
    n = int(_STAR_BASE.get(key, 1))
    profit = _profit_num(row)
    if profit is not None:
        if 0.0 < profit <= 3.0:
            n += 1
        elif profit > 8.0:
            n -= 1
    if row.get("is_s_tier"):
        n += 1
    if row.get("sector_inflow"):
        n += 1
    if row.get("leave_l20"):
        n += 1
    if row.get("revenue_hot") and key != "revenue_cross":
        n += 1
    if row.get("both_sessions"):
        n += 1
    if row.get("chase_warning"):
        n -= 2
    if row.get("beta_downweighted"):
        n -= 1
    if row.get("sector_outflow"):
        n -= 1
    if row.get("us_risk_off"):
        n -= 1
    if row.get("us_peer_headwind"):
        n -= 1
    if str(row.get("buy_gate") or "") == "no" or str(row.get("hold_prior_state") or "") == "broke":
        n = min(n, 2)
    n = max(0, min(ENTRY_STAR_N, n))
    if key == "leave_zero":
        table_ok = (
            not row.get("chase_warning")
            and not row.get("sector_outflow")
            and not row.get("us_risk_off")
            and not row.get("beta_downweighted")
            and str(row.get("buy_gate") or "") != "no"
            and str(row.get("hold_prior_state") or "") != "broke"
            and profit is not None
            and 0.0 < profit <= 5.0
        )
        trend_known = "trend_up_now" in row
        trend_up = bool(row.get("trend_up_now"))
        broke = (
            str(row.get("buy_gate") or "") == "no"
            or str(row.get("hold_prior_state") or "") == "broke"
        )
        if table_ok and (not trend_known or trend_up):
            return ENTRY_STAR_N
        if trend_known and not trend_up:
            return min(n, 2)
        if (
            (not trend_known or trend_up)
            and profit is not None
            and 0.0 < profit <= 5.0
            and not row.get("chase_warning")
            and not broke
        ):
            return 4
        return min(n, 2)
    return min(n, 2)


def entry_star_glyphs(n: int) -> str:
    filled = max(0, min(ENTRY_STAR_N, int(n)))
    return "★" * filled + "☆" * (ENTRY_STAR_N - filled)


def stamp_entry_stars(
    rows: List[Dict[str, Any]], bucket_key: str = ""
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for row in rows or []:
        item = dict(row)
        key = str(bucket_key or item.get("bucket_key") or "").strip()
        if key:
            item["bucket_key"] = key
        n = entry_star_count(item, bucket_key=key)
        item["entry_stars"] = n
        item["buy_star"] = n >= ENTRY_STAR_N
        out.append(item)
    return out


def mark_leave_zero_stars(
    rows: List[Dict[str, Any]], n: int = LEAVE_ZERO_STAR_N
) -> List[Dict[str, Any]]:
    """相容舊名：改打 0～5 星，不再用名次只標五檔。"""
    del n
    return stamp_entry_stars(rows, "leave_zero")


def merge_entry_stage_rows(
    results: Dict[str, List[Dict[str, Any]]],
    *,
    buy_cap: int = 8,
    watch_cap: int = 8,
) -> List[Dict[str, Any]]:
    """畫面一欄兩個標。計算端 leave_zero／golden_buy 仍分開；同檔重疊只留買點。"""
    buy = stamp_entry_stars(list(results.get("leave_zero") or []), "leave_zero")
    watch = stamp_entry_stars(list(results.get("golden_buy") or []), "golden_buy")
    if buy_cap:
        buy = buy[: int(buy_cap)]
    if watch_cap:
        watch = watch[: int(watch_cap)]
    seen = set()
    out: List[Dict[str, Any]] = []
    for raw in buy:
        if not isinstance(raw, dict):
            continue
        sid = str(raw.get("stock_id") or raw.get("code") or "").strip()
        item = dict(raw)
        item["entry_stage"] = "buy"
        item["entry_stage_label"] = "剛離零" if str(item.get("buy_gate") or "") == "no" else "買點"
        if sid:
            seen.add(sid)
        out.append(item)
    for raw in watch:
        if not isinstance(raw, dict):
            continue
        sid = str(raw.get("stock_id") or raw.get("code") or "").strip()
        if sid and sid in seen:
            continue
        item = dict(raw)
        item["entry_stage"] = "watch"
        item["entry_stage_label"] = "還在零"
        item["golden_buy"] = True
        if sid:
            seen.add(sid)
        out.append(item)
    return out


def _is_half_year_high_break(info: Dict[str, Any]) -> bool:
    """收盤創約 120 交易日新高（半年高）且帶量。"""
    try:
        c = float(info.get("close") or 0)
        hi120 = float(info.get("hi120") or 0)
        q = float(info.get("q60r") or 0)
        pct = float(info.get("pct_change") or 0)
    except (TypeError, ValueError):
        return False
    return hi120 > 0 and c >= hi120 and q >= 2.5 and pct >= 3.0


def _skip_long_term_high_push(info: Dict[str, Any]) -> bool:
    """兩年高整檔不進其他海選桶（半年高改獨立分類）。"""
    try:
        c = float(info.get("close") or 0)
        hi480 = float(info.get("hi480") or 0)
        q = float(info.get("q60r") or 0)
        pct = float(info.get("pct_change") or 0)
    except (TypeError, ValueError):
        return False
    break480 = hi480 > 0 and c >= hi480
    return bool(break480 and q >= 3.0 and pct >= 4.0)


def _ex_close_inside_flag(
    db_path: str,
    stock_id: str,
    bars: Any,
    close: float,
    *,
    cache: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> bool:
    """收還在最近一次官方除息／除權當日高低裡。"""
    sid = str(stock_id or "").strip()
    if not sid:
        return False
    try:
        from ex_rights import bar_ymd, close_inside_ex_bar, latest_scale_ex, load_scale_ex_events, official_scale_events

        events = (
            list((cache or {}).get(sid) or [])
            if cache is not None
            else (load_scale_ex_events(sid, db_path) if db_path else [])
        )
        events = official_scale_events(events)
        last = ""
        try:
            if bars is not None and hasattr(bars, "iloc") and "date" in getattr(bars, "columns", []):
                last = bar_ymd(bars["date"].iloc[-1])
        except (TypeError, ValueError, KeyError, IndexError):
            last = ""
        ev = latest_scale_ex(events, last)
        if not ev:
            return False
        return close_inside_ex_bar(bars, ev.get("ex_date"), close)
    except Exception:
        return False


def html_escape(val) -> str:
    return (
        str(val if val is not None else "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _regime_label(item: Dict[str, Any]) -> str:
    """海選旁的格局標籤（依收盤相對月／季線與月低）。"""
    try:
        c = float(item.get("close") or 0)
        ma20 = float(item.get("ma20") or 0)
        ma60 = float(item.get("ma60") or 0)
        low20 = float(item.get("low20") or 0)
        d20 = float(item.get("d20") or 0)
    except (TypeError, ValueError):
        return "整理格局"
    # 官方除息／除權當日高低裡的收＝息差，不准當破底／貼20低
    ex_inside = bool(item.get("ex_close_inside"))
    if (not ex_inside) and low20 and c > 0 and c <= low20 * 1.008:
        return "弱勢破底"
    if (not ex_inside) and d20 <= 1.2:
        return "貼近20日低"
    if ma20 and ma60 and c >= ma20 and ma20 >= ma60:
        return "多頭排列"
    if ma20 and ma60 and c <= ma20 and ma20 <= ma60:
        return "空頭排列"
    if ma20 and c >= ma20:
        return "站上月線"
    if ma20 and c < ma20:
        return "月線下整理"
    return "整理格局"


def _cal60_low_close(df: pd.DataFrame, idx: int = -1) -> float:
    """與決策卡同一條：該日往前 60 曆日收盤最低。"""
    from decision_card_signals import cal60_low_close_at

    return cal60_low_close_at(df, idx)


def _enrich_decision_fields(df: pd.DataFrame, info: Dict[str, Any]) -> Dict[str, Any]:
    """對齊高低決策卡：獲利、月乖離、60低（邏輯層，不動出圖色票）。"""
    from decision_card_signals import cal60_profit_bundle, profit_floor_at
    from wayne_navigator import frame_for_cal60_profit

    out = dict(info)
    dbp = out.get("_db_path") or get_db_path()
    try:
        profit_df = frame_for_cal60_profit(df, dbp)
    except Exception:
        profit_df = df
    close_s = df["close"].astype(float)
    c = float(out.get("close") or 0)
    l60 = float(close_s.rolling(60, min_periods=20).min().iloc[-1] or 0)
    floors, profits = cal60_profit_bundle(profit_df)
    cal60 = float(floors[-1]) if len(floors) else 0.0
    floor = profit_floor_at(profit_df, cal60_lows=floors)
    ma20 = float(out.get("ma20") or 0)
    out["low_60_close"] = round(l60, 4) if l60 else 0.0
    out["cal60_low"] = round(cal60, 4) if cal60 else 0.0
    out["profit_floor"] = round(floor, 4) if floor else 0.0
    out["profit_pct"] = round(float(profits.iloc[-1]), 1) if len(profits) else 0.0
    out["bias_monthly"] = round((c - ma20) / ma20 * 100.0, 1) if ma20 > 0 else 0.0
    out["at_60_low"] = bool(l60 > 0 and c <= l60 * 1.005)
    try:
        from decision_card_signals import monthly_stage_from_ohlc

        mk, lab, short = monthly_stage_from_ohlc(df["date"].tolist(), close_s.tolist())
        out["monthly_stage_kind"] = mk
        out["monthly_stage"] = lab
        out["monthly_stage_short"] = short
    except Exception:
        out.setdefault("monthly_stage_kind", "")
    return out


def _pattern_tag(info: Dict[str, Any]) -> str:
    """型態三分：上坡／箱型／下坡（下坡不碰）。"""
    regime = _regime_label(info)
    try:
        c = float(info.get("close") or 0)
        ma20 = float(info.get("ma20") or 0)
        ma60 = float(info.get("ma60") or 0)
        ma60_prev = float(info.get("ma60_prev") or ma60)
        d20 = float(info.get("d20") or 0)
        ma5_hook = bool(info.get("ma5_hook_up"))
    except (TypeError, ValueError):
        return "箱型"
    if regime in ("空頭排列", "弱勢破底", "月線下整理"):
        return "下坡"
    if ma60 > 0 and ma20 > 0 and c < ma20 and ma20 < ma60 and ma60 <= ma60_prev * 1.001:
        return "下坡"
    if ma20 > 0 and c < ma20 * 0.985 and d20 <= 2.5:
        return "下坡"
    if (
        ma20 > 0
        and ma60 > 0
        and c >= ma20
        and ma20 >= ma60
        and (ma5_hook or c >= ma20 * 1.008)
    ):
        return "上坡"
    if regime in ("多頭排列", "站上月線") and ma5_hook:
        return "上坡"
    return "箱型"


def _is_downtrend_no_touch(info: Dict[str, Any]) -> bool:
    return _pattern_tag(info) == "下坡"


def _golden_buy_ok(info: Dict[str, Any]) -> bool:
    """重點觀察（golden_buy／還在零）：60低 + 獲利≈0 + 月乖離 < -10%。

    觀察不是買。海選不要再套 _screen_trend_up_ok（收盤≥月線）；那條跟超跌互斥。
    """
    if not info.get("at_60_low"):
        return False
    try:
        from decision_card_signals import close_gap_broken, ma_matches_price

        profit = float(info.get("profit_pct") if info.get("profit_pct") is not None else 99)
        bias = float(info.get("bias_monthly") if info.get("bias_monthly") is not None else 0)
        close = float(info.get("close") or 0)
    except (TypeError, ValueError):
        return False
    if not (-1.5 <= profit <= 2.5):
        return False
    if bias >= -10.0:
        return False
    if not ma_matches_price(close, info.get("ma20")):
        return False
    if close_gap_broken(info.get("prev_close"), close):
        return False
    sid = str(info.get("stock_id") or "")
    return len(sid) == 4 and sid.isdigit()


def _yesterday_profit_pct(df: pd.DataFrame, db_path: str = None) -> float:
    """昨收獲利%，對齊決策卡前一列（60 曆日低）。"""
    from decision_card_signals import profit_pct_cal60_series
    from wayne_navigator import frame_for_cal60_profit

    if len(df) < 2:
        return 99.0
    try:
        profit_df = frame_for_cal60_profit(df, db_path or get_db_path())
    except Exception:
        profit_df = df
    profits = profit_pct_cal60_series(profit_df)
    return float(profits.iloc[-2])


def _leave_zero_profit_ok(df: pd.DataFrame, info: Dict[str, Any]) -> bool:
    """黃金買點獲利條件：寬共核（實綠／雙綠／≤5%；leave_zero_layers.PRODUCT_SCREEN）。"""
    from decision_card_signals import card_alerts_for_df
    from leave_zero_layers import PRODUCT_SCREEN, core_hit

    try:
        pt = float(info.get("profit_pct") if info.get("profit_pct") is not None else 99)
        py = _yesterday_profit_pct(df)
    except (TypeError, ValueError):
        return False
    ya, ta = card_alerts_for_df(df)
    ok, _reason = core_hit(py, pt, yest_alert=ya, today_alert=ta, flags=PRODUCT_SCREEN)
    return ok


def _leave_zero_radar_row_ok(
    *,
    close: float,
    prev_close: float,
    ma20: float,
    volume: float,
) -> bool:
    """剛脫離零品質閘：有量、均線跟得上現價、不是缺列跳空。不改海選公式。"""
    from decision_card_signals import close_gap_broken, ma_matches_price

    try:
        if float(volume or 0) <= 0:
            return False
    except (TypeError, ValueError):
        return False
    if not ma_matches_price(close, ma20):
        return False
    if close_gap_broken(prev_close, close):
        return False
    return True


def _leave_zero_pick_ok(mode: str, profit_pct: float) -> bool:
    """獲利為零＝獲利欄仍是 0.0%。剛離＝那天剛離零、現在不是 0 就列出（不卡 5%）。"""
    from decision_card_signals import is_profit_display_zero

    try:
        profit = float(profit_pct)
    except (TypeError, ValueError):
        return False
    if mode == "zero":
        return is_profit_display_zero(profit)
    if mode in ("ago", "band"):
        return not is_profit_display_zero(profit)
    return False


def _leave_zero_left_n_ago(
    profits: pd.Series, days_ago: int, df=None
) -> bool:
    """N 個交易日前那一根是高低卡第一天離零（實綠：昨獲利貼零、今離開 0）。不卡海選 5%。

    鎖 B（leave_zero_layers.PRODUCT_RADAR）：不吃雙綠／K20低反彈。df 只為舊呼叫相容。
    """
    from leave_zero_layers import PRODUCT_RADAR, core_hit

    n = int(days_ago or 0)
    if n < 0 or profits is None or len(profits) < n + 2:
        return False
    try:
        prev = float(profits.iloc[-(n + 2)])
        left = float(profits.iloc[-(n + 1)])
    except (TypeError, ValueError, IndexError):
        return False
    ok, _reason = core_hit(prev, left, flags=PRODUCT_RADAR)
    return ok


def _screen_trend_up_ok(info: Dict[str, Any], *, block_monthly_side: bool = False) -> bool:
    """整份海選共用：必須不是空頭。下坡、月K走空、空頭反彈不進桶。

    黃金買點另擋月K整理（block_monthly_side=True）。其餘桶允許多頭排列下的箱型突破。
    """
    if _is_downtrend_no_touch(info):
        return False
    regime = _regime_label(info)
    if regime in ("空頭排列", "弱勢破底", "月線下整理", "貼近20日低"):
        return False
    mk = str(info.get("monthly_stage_kind") or "")
    if mk == "down":
        return False
    if block_monthly_side and mk == "side":
        return False
    try:
        c = float(info.get("close") or 0)
        ma20 = float(info.get("ma20") or 0)
        ma60 = float(info.get("ma60") or 0)
    except (TypeError, ValueError):
        return False
    if ma20 <= 0 or c < ma20:
        return False
    if mk == "up":
        return True
    # 月K資料不足或整理：只收多頭排列（收盤≥月線≥季線），不要只站上月線的空頭反彈。
    if regime == "多頭排列":
        return True
    return bool(ma60 > 0 and ma20 >= ma60)


def _leave_zero_at_short_high(info: Dict[str, Any]) -> bool:
    """剛離零當天若已貼 5 高，是短彈不是相對最低。

    不用 20 高／chase_warning：底部盤整剛離零的第一根常常就是這段的 20 日收盤高。
    """
    try:
        c = float(info.get("close") or 0)
        hi5 = float(info.get("hi5") or 0)
    except (TypeError, ValueError):
        return False
    return bool(hi5 > 0 and c >= hi5)


def _leave_zero_trend_ok(info: Dict[str, Any]) -> bool:
    """黃金買點趨勢：擋空頭／破底／月K走空或整理；允許多頭回檔貼 20 低。

    站上月線才收、或把貼 20 低當下坡，會把相對最低濾掉。
    空頭排列（月線＜季線）與跌破前波低（弱勢破底）仍不收。
    不用整份海選的 _is_downtrend_no_touch：那條把月線下＋貼 20 低標成下坡。
    """
    regime = _regime_label(info)
    if regime in ("空頭排列", "弱勢破底"):
        return False
    mk = str(info.get("monthly_stage_kind") or "")
    if mk == "down":
        return False
    if mk == "side":
        return False
    try:
        ma20 = float(info.get("ma20") or 0)
        ma60 = float(info.get("ma60") or 0)
    except (TypeError, ValueError):
        return False
    if ma20 <= 0:
        return False
    if ma60 > 0 and ma20 < ma60:
        return False
    return True


def _leave_zero_now_trend_info(
    df: pd.DataFrame,
    *,
    last_close: Optional[float] = None,
    stock_id: str = "",
    db_path: str = "",
    cache: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """剛離1–3「現在」趨勢欄：同一條 _leave_zero_trend_ok，不改海選公式。資料不足＝還沒過關。"""
    if df is None or len(df) < 5:
        return {}
    close_s = pd.to_numeric(df["close"], errors="coerce")
    if last_close is not None:
        try:
            close_s = close_s.copy()
            close_s.iloc[-1] = float(last_close)
        except (TypeError, ValueError):
            pass
    low_s = (
        pd.to_numeric(df["low"], errors="coerce")
        if "low" in df.columns
        else close_s
    )
    c = float(close_s.iloc[-1] or 0)
    ma20 = float(close_s.rolling(20, min_periods=5).mean().iloc[-1] or 0)
    ma60 = (
        float(close_s.rolling(60, min_periods=20).mean().iloc[-1] or 0)
        if len(df) >= 20
        else ma20
    )
    if len(low_s) >= 21:
        low20 = float(low_s.iloc[-21:-1].min() or 0)
    elif len(low_s) > 1:
        low20 = float(low_s.iloc[:-1].min() or 0)
    else:
        low20 = 0.0
    d20 = round((c - low20) / low20 * 100.0, 2) if low20 > 0 else 0.0
    info: Dict[str, Any] = {
        "close": c,
        "ma20": ma20,
        "ma60": ma60,
        "low20": low20,
        "d20": d20,
    }
    try:
        from decision_card_signals import monthly_stage_from_ohlc

        dates = df["date"].astype(str).str.replace("-", "", regex=False).tolist()
        mk, _lab, _short = monthly_stage_from_ohlc(dates, close_s.tolist())
        info["monthly_stage_kind"] = mk
    except Exception:
        info["monthly_stage_kind"] = ""
    sid = str(stock_id or "").strip()
    if not sid:
        try:
            sid = str(df["stock_id"].iloc[-1] or "")
        except Exception:
            sid = ""
    info["ex_close_inside"] = _ex_close_inside_flag(
        db_path, sid, df, c, cache=cache
    )
    return info


def _apply_leave_zero_live_quote(
    item: Dict[str, Any],
    quote: Optional[Dict[str, Any]],
    *,
    mode: str,
    frames: Dict[str, pd.DataFrame],
    db_path: str,
    ex_cache,
) -> str:
    """盤中用這一檔自己的真報價再對剛離零。回 keep／drop／unused。

    unused＝沒有可用報價，呼叫端維持昨收官方獲利。不准把別的市場價填進來。
    """
    q = quote or {}
    raw_px = q.get("price") if q.get("price") is not None else q.get("close")
    try:
        floor = float(item.get("cal60_low") or 0)
    except (TypeError, ValueError):
        floor = 0.0
    if raw_px is None or floor <= 0:
        return "unused"
    try:
        price = float(raw_px)
    except (TypeError, ValueError):
        return "unused"
    if price <= 0:
        return "unused"
    live_profit = round((price - floor) / floor * 100.0, 1)
    if not _leave_zero_pick_ok(mode, live_profit):
        return "drop"
    yest_c = q.get("yesterday_close")
    pct = None
    try:
        if yest_c:
            pct = (price - float(yest_c)) / float(yest_c) * 100.0
    except (TypeError, ValueError, ZeroDivisionError):
        pct = q.get("pct")
    live_vol = int(q.get("volume") or 0)
    last_vol = float(item.get("volume") or 0)
    if live_vol > 0:
        item["volume"] = live_vol
        if item.get("q60r") and last_vol > 0:
            item["q60r"] = float(item["q60r"]) * (live_vol / last_vol)
    item["profit"] = live_profit
    item["profit_pct"] = live_profit
    item["live"] = {
        "price": price,
        "change": q.get("change"),
        "pct": pct,
        "update_time": q.get("update_time", ""),
        "yesterday_close": yest_c,
    }
    sid = str(item.get("stock_id") or "")
    try:
        hi20 = float(
            pd.to_numeric(frames[sid]["close"], errors="coerce").iloc[-20:].max() or 0
        )
    except Exception:
        hi20 = 0.0
    if hi20 > 0:
        item["chase_warning"] = bool(price >= hi20 * 0.985)
    if mode == "ago":
        df = frames.get(sid)
        if df is not None:
            info = _leave_zero_now_trend_info(
                df,
                last_close=price,
                stock_id=sid,
                db_path=db_path,
                cache=ex_cache,
            )
            info["stock_id"] = sid
            ok = bool(info) and _leave_zero_trend_ok(info)
            item["trend_up_now"] = bool(ok)
            item["trend_now_label"] = "趨勢已向上" if ok else "趨勢還沒向上"
            for key in ("ma20", "ma60", "low20", "d20", "monthly_stage_kind"):
                if key in info:
                    item[key] = info[key]
    return "keep"


def _pct_str(pct) -> str:
    try:
        p = float(pct)
    except (TypeError, ValueError):
        return ""
    return f"+{p:.2f}%" if p > 0 else f"{p:.2f}%"


def _raw_official_avg(df) -> Optional[float]:
    """日 K 均價欄。沒有官方均價就不要用收盤補。"""
    try:
        raw = float(df["avg_price"].iloc[-1] or 0)
    except (TypeError, ValueError, KeyError, IndexError):
        return None
    if raw != raw or raw <= 0:
        return None
    return raw


def _avg_price_for_safety(item: Dict[str, Any]) -> float:
    """停損／防守價用均價；庫裡若誤存成交股數則改算 turnover÷volume。"""
    try:
        avg_p = float(item.get("avg_price") or 0)
    except (TypeError, ValueError):
        avg_p = 0.0
    try:
        close = float(item.get("close") or 0)
    except (TypeError, ValueError):
        close = 0.0
    try:
        vol_lots = int(item.get("volume") or 0)
    except (TypeError, ValueError):
        vol_lots = 0
    try:
        turnover_k = float(item.get("turnover_k") or 0)
    except (TypeError, ValueError):
        turnover_k = 0.0
    computed = round(turnover_k / vol_lots, 2) if vol_lots > 0 and turnover_k > 0 else close
    if avg_p <= 0:
        return computed
    shares = vol_lots * 1000
    if shares > 0 and abs(avg_p - shares) <= max(1.0, shares * 0.001):
        return computed
    try:
        low = float(item.get("low") or close or 0)
        high = float(item.get("high") or close or 0)
    except (TypeError, ValueError):
        low, high = close, close
    band_lo = min(low, close) * 0.5 if min(low, close) > 0 else 0.0
    band_hi = max(high, close) * 2.0 if max(high, close) > 0 else avg_p
    if band_lo > 0 and (avg_p < band_lo or avg_p > band_hi):
        return computed
    return avg_p


def _px_str(close) -> str:
    from tg_layout import html_face

    if close is None or close == "":
        return "—"
    try:
        v = float(close)
    except (TypeError, ValueError):
        return html_escape(close)
    if v >= 100:
        s = f"{v:.1f}".rstrip("0").rstrip(".")
    else:
        s = f"{v:.2f}"
    return html_face(s)


def _hot(text: str) -> str:
    """數字／％走橘等寬；Telegram 不能指定任意紅色。"""
    from tg_layout import html_face

    return html_face(text)


def _flag(text: str) -> str:
    """注意標（剛輪到／少追／S級）：不能上紅色，用 🔴＋粗體。"""
    return f"🔴<b>{html_escape(text)}</b>"


def _pct_html(pct) -> str:
    s = _pct_str(pct)
    return _hot(s) if s else "—"


def _q_html(q) -> str:
    if q is None or q == "":
        return "—"
    try:
        v = float(q)
        shown = f"{v:.2f}×"
        return _hot(shown) if v >= 2 else html_escape(shown)
    except (TypeError, ValueError):
        return html_escape(str(q))


def _chip_plain(item: Dict[str, Any]) -> str:
    def _n(key: str) -> str:
        try:
            v = int(item.get(key) or 0)
        except (TypeError, ValueError):
            return "0"
        return f"{v:+,}"

    return f"外資{_n('foreign_net')}張　投信{_n('trust_net')}張　自營{_n('dealer_net')}張"


def _chip_html(item: Dict[str, Any]) -> str:
    return html_escape(_chip_plain(item))


def _item_has_chip_fields(item: Dict[str, Any]) -> bool:
    """法人欄有寫進 item 才准畫；缺欄不准印成 +0張假數。"""
    return any(k in (item or {}) for k in ("foreign_net", "trust_net", "dealer_net"))


def hydrate_screen_results_quotes(
    results: Dict[str, Any],
    db_path: str,
    as_of: str,
) -> Dict[str, Any]:
    """screen_sessions 只存價／進出場；出卡前補當日官方量／漲跌／金額／法人。

    缺量不准印 0張；缺法人欄不准印 +0張。只補缺／None，不覆蓋已有真數。
    """
    ymd = str(as_of or "").replace("-", "")[:8]
    path = str(db_path or "").strip()
    if not results or not path or len(ymd) != 8:
        return results
    codes: List[str] = []
    seen: set = set()
    for rows in results.values():
        if not isinstance(rows, list):
            continue
        for it in rows:
            if not isinstance(it, dict):
                continue
            sid = str(it.get("stock_id") or it.get("code") or "").strip()
            if not sid or sid in seen:
                continue
            seen.add(sid)
            codes.append(sid)
    if not codes:
        return results
    by_id: Dict[str, Dict[str, Any]] = {}
    try:
        conn = sqlite3.connect(path, timeout=30)
        try:
            placeholders = ",".join("?" * len(codes))
            rows = conn.execute(
                f"""
                SELECT stock_id, volume, turnover_k, pct_change, avg_price,
                       foreign_net, trust_net, dealer_net
                FROM daily_quotes
                WHERE date=? AND stock_id IN ({placeholders})
                """,
                [ymd] + codes,
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        logger = __import__("logging").getLogger(__name__)
        logger.exception("海選出卡補日K失敗 as_of=%s", ymd)
        return results
    for row in rows:
        sid = str(row[0] or "").strip()
        if not sid:
            continue
        by_id[sid] = {
            "volume": row[1],
            "turnover_k": row[2],
            "pct_change": row[3],
            "avg_price": row[4],
            "foreign_net": row[5],
            "trust_net": row[6],
            "dealer_net": row[7],
        }
    quote_keys = (
        "volume",
        "turnover_k",
        "pct_change",
        "avg_price",
        "foreign_net",
        "trust_net",
        "dealer_net",
    )
    for rows in results.values():
        if not isinstance(rows, list):
            continue
        for it in rows:
            if not isinstance(it, dict):
                continue
            sid = str(it.get("stock_id") or it.get("code") or "").strip()
            q = by_id.get(sid)
            if not q:
                continue
            for key in quote_keys:
                if it.get(key) is not None:
                    continue
                if q.get(key) is None:
                    continue
                it[key] = q[key]
            if not str(it.get("quote_date") or "").strip():
                it["quote_date"] = ymd
    return results


def _card_kv(label: str, value_html: str) -> str:
    """海選／興櫃卡兩字標籤欄固定寬，值從同一直欄起（單位跟在值後）。"""
    from tg_layout import pad_label

    return f"{pad_label(str(label or ''), 4)}　{value_html}"


def _ratio_plan_kind(item: Dict[str, Any]) -> str:
    """只有當沖／隔日沖才有收盤乘比例。別的桶沒有這段。"""
    kind = str(item.get("ratio_plan") or "").strip()
    if kind in ("day_trade", "overnight"):
        return kind
    if item.get("buy_range") is not None or item.get("target_max") is not None:
        return "overnight"
    if item.get("target_1") is not None or item.get("entry_price") is not None:
        return "day_trade"
    return ""


def _official_close_for_ratio(item: Dict[str, Any]) -> Optional[float]:
    try:
        close = float(item.get("close") or 0)
    except (TypeError, ValueError):
        return None
    if close <= 0:
        return None
    return close


def _official_avg_for_ratio(item: Dict[str, Any]) -> Optional[float]:
    """均價停損只認官方均價。沒有就不算、不留白。"""
    if "avg_price_official" in item:
        raw = item.get("avg_price_official")
    else:
        raw = item.get("avg_price")
    try:
        avg_p = float(raw or 0)
        close = float(item.get("close") or 0)
    except (TypeError, ValueError):
        return None
    if avg_p != avg_p or close != close or avg_p <= 0 or close <= 0:
        return None
    try:
        vol_lots = int(item.get("volume") or 0)
    except (TypeError, ValueError):
        vol_lots = 0
    shares = vol_lots * 1000
    if shares > 0 and abs(avg_p - shares) <= max(1.0, shares * 0.001):
        return None
    if avg_p < close * 0.5 or avg_p > close * 2.0:
        return None
    return round(avg_p, 2)


def _ratio_px_plain(close) -> str:
    """推算價純文字（給 plain／再交給 html_face）。"""
    try:
        v = float(close)
    except (TypeError, ValueError):
        return ""
    if v <= 0:
        return ""
    if v >= 100:
        return f"{v:.1f}".rstrip("0").rstrip(".")
    return f"{v:.2f}"


def _safety_plan_plain(item: Dict[str, Any]) -> List[str]:
    """當沖／隔日沖：用收盤乘比例的推算。沒有官方收就不算、不留白。"""
    kind = _ratio_plan_kind(item)
    if not kind:
        return []
    close = _official_close_for_ratio(item)
    if close is None:
        return []
    lines = ["用收盤乘比例的推算，不是成交價"]
    if kind == "day_trade":
        lines.append(f"+3%　{_ratio_px_plain(round(close * 1.03, 2))}")
        lines.append(f"+6%　{_ratio_px_plain(round(close * 1.06, 2))}")
        avg_p = _official_avg_for_ratio(item)
        if avg_p is not None:
            lines.append(f"均價停損　{_ratio_px_plain(avg_p)}")
        return lines
    lo = _ratio_px_plain(round(close * 0.992, 2))
    hi = _ratio_px_plain(close)
    lines.append(f"尾盤區間　{lo}～{hi}")
    gap_lo = _ratio_px_plain(round(close * 1.035, 2))
    gap_hi = _ratio_px_plain(round(close * 1.048, 2))
    lines.append(f"開高　{gap_lo}～{gap_hi}")
    lines.append(f"+7%　{_ratio_px_plain(round(close * 1.07, 2))}")
    return lines


def _safety_plan_html(item: Dict[str, Any]) -> List[str]:
    from tg_layout import html_face

    out = []
    for line in _safety_plan_plain(item):
        if "　" in line:
            label, rest = line.split("　", 1)
            # 區間用 ～ 切開，各自上橘等寬；不要整段再 escape 一次。
            if "～" in rest:
                parts = rest.split("～")
                out.append(
                    f"{html_escape(label)}　"
                    + "～".join(html_face(p) for p in parts)
                )
            else:
                out.append(f"{html_escape(label)}　{html_face(rest)}")
        else:
            out.append(html_escape(line))
    return out


def _stock_card_html(
    item: Dict[str, Any],
    idx: int,
    *,
    show_line_link: bool = False,
    bucket_label: str = "",
) -> str:
    from tg_layout import html_qty_tight
    from line_share_format import _line_profit_value, _line_stance_pair, _quote_md

    sid = str(item.get("stock_id") or item.get("code") or "")
    sname = str(item.get("stock_name") or item.get("name") or "")
    try:
        from stock_links import html_stock_anchor

        stock_title = html_stock_anchor(sid, sname)
    except Exception:
        stock_title = f"{html_escape(sid)} {html_escape(sname)}"
    regime = html_escape(_regime_label(item))
    stance_title, explain = _line_stance_pair(item)
    geju_left = html_escape(
        str(item.get("entry_stage_label") or bucket_label or "").strip()
    ) or regime
    close_s = _px_str(item.get("close"))
    # 缺 volume／None＝尚未補日K，不准印 0張假數；有欄才格式化（含真 0）。
    if "volume" not in item or item.get("volume") is None:
        vol_html = "—"
    else:
        try:
            vol = int(item.get("volume") or 0)
        except (TypeError, ValueError):
            vol = 0
        vol_html = html_qty_tight(vol, signed=False)
    notices: List[str] = []
    if item.get("both_sessions"):
        notices.append(_hot("雙時段"))
    if item.get("chase_warning"):
        notices.append(_flag("少追"))
    if item.get("is_s_tier"):
        notices.append(_flag("S級"))
    if item.get("leave_l20"):
        notices.append(_hot("20低脫離"))
    if item.get("trend_now_label"):
        if item.get("trend_up_now"):
            notices.append(_hot("趨勢已向上"))
        else:
            notices.append(html_escape("趨勢還沒向上"))
    if item.get("revenue_hot"):
        notices.append(_hot("營收轉強"))
    if item.get("golden_buy") and not item.get("entry_stage"):
        notices.append(_hot("還在零"))
    if item.get("at_60_low") and not item.get("golden_buy"):
        notices.append(_hot("60低"))
    if item.get("beta_downweighted"):
        notices.append(html_escape("高β已降權"))
    if item.get("sector_inflow"):
        notices.append(_flag(str(item.get("sector_flow_label") or "輪動進")))
    elif item.get("sector_outflow"):
        notices.append(html_escape(str(item.get("sector_flow_label") or "輪動出")))
    if item.get("us_peer_headwind"):
        notices.append(_hot("費半逆風"))
    if item.get("us_risk_off"):
        notices.append(_hot("隔夜逆風"))
    elif item.get("us_caution"):
        notices.append(html_escape("隔夜偏空"))
    if item.get("buy_gate") == "no":
        notices.append(_flag(str(item.get("buy_gate_note") or "低點線破了，現在不要買")))
    # 剛脫離零＝結論置頂中等密度（2026-12-02 點頭）：價＋星同行，格局／先等併一行；注意／興櫃複核仍保留
    _lz = str(bucket_label or item.get("entry_stage_label") or "")
    if "剛脫離零" in _lz or "剛離零" in _lz:
        card_label = str(item.get("entry_stage_label") or bucket_label or "")
        stamped = item.get("entry_stars")
        try:
            n_star = int(stamped) if stamped is not None and stamped != "" else None
        except (TypeError, ValueError):
            n_star = None
        if n_star is None:
            n_star = entry_star_count(
                item,
                bucket_key=str(item.get("bucket_key") or ""),
                bucket_label=card_label,
            )
        stars = entry_star_glyphs(n_star)
        px_bit = close_s
        pct = item.get("pct_change")
        try:
            if pct is not None and pct != "":
                px_bit = f"{close_s}（{float(pct):+.2f}%）"
        except (TypeError, ValueError):
            pass
        live = item.get("live")
        if live:
            try:
                from trade_live import format_trade_live_line

                live_line = format_trade_live_line(live)
                if live_line:
                    # 盤中現價優先壓在價位位
                    px_bit = live_line
            except Exception:
                pass
        bits = [geju_left or "剛脫離零"]
        if stance_title:
            st = stance_title.replace("今天先看表，", "").replace("今天", "").strip()
            if "先等" in st or "別追" in st:
                bits.append("先等" if "先等" in st else st[:6])
            elif st:
                bits.append(st[:8])
        note = str(explain or "").strip()
        if "偏空" in note or "日線" in note:
            gbit = ""
            for key in ("profit", "profit_pct", "gain_pct"):
                raw = item.get(key)
                if raw is None or raw == "":
                    continue
                try:
                    gbit = f"（獲利{float(raw):+.1f}%）"
                    break
                except (TypeError, ValueError):
                    continue
            bits.append(f"日線偏空{gbit}" if "偏空" in note else note[:12])
        body = [
            f"<b>{idx}.</b> {stock_title}　{stars}　{px_bit}",
            "　" + "｜".join(x for x in bits if x),
        ]
        if vol_html and vol_html != "—":
            q = _q_html(item.get("q60r"))
            body.append(f"　量 {vol_html}" + (f"　{q}" if q and q != "—" else ""))
        if notices:
            body.append("　" + "　".join(notices))
        if item.get("_emerging_live_unused"):
            body.append(html_escape("尚未用興櫃現價複核。"))
        return "\n".join(body)
    to_k = item.get("turnover_k")
    try:
        from fundamentals import format_yi

        to_s = format_yi(float(to_k), unit=False) if to_k is not None else ""
    except (TypeError, ValueError):
        to_s = ""
    card_label = str(item.get("entry_stage_label") or bucket_label or "")
    stamped = item.get("entry_stars")
    try:
        n_star = int(stamped) if stamped is not None and stamped != "" else None
    except (TypeError, ValueError):
        n_star = None
    if n_star is None:
        n_star = entry_star_count(
            item,
            bucket_key=str(item.get("bucket_key") or ""),
            bucket_label=card_label,
        )
    stars = entry_star_glyphs(n_star)
    body = [
        f"<b>{idx}.</b> {stock_title}　{stars}",
    ]
    live = item.get("live")
    if live:
        try:
            from trade_live import format_trade_live_line

            live_line = format_trade_live_line(live)
            if live_line:
                body.append(live_line)
        except Exception:
            pass
    body.append(_card_kv("格局", geju_left))
    if stance_title:
        if item.get("chase_warning") or "別追" in stance_title:
            body.append(_flag(stance_title))
        else:
            body.append(_hot(stance_title))
    note = str(explain or "").strip()
    if note and stance_title and note.startswith(stance_title):
        note = note[len(stance_title) :].lstrip("。").strip()
    if note:
        body.append(html_escape(note))
    body.extend(
        [
            _card_kv(
                "收盤",
                f"{close_s}　漲跌　{_pct_html(item.get('pct_change'))}",
            ),
            _card_kv(
                "量能",
                f"{vol_html}　量比　{_q_html(item.get('q60r'))}",
            ),
        ]
    )
    if to_s:
        body.append(_card_kv("金額", f"<code>{html_escape(to_s)}</code>"))
    chip_day = "近一日"
    md = _quote_md(item)
    if md:
        chip_day = f"近一日　{md}"
    try:
        from decision_card_signals import ma_matches_price

        show_ma = ma_matches_price(item.get("close"), item.get("ma20")) and (
            not item.get("ma60") or ma_matches_price(item.get("close"), item.get("ma60"))
        )
    except Exception:
        show_ma = True
    if show_ma:
        body.append(
            _card_kv(
                "均線",
                f"月{_px_str(item.get('ma20'))}　季{_px_str(item.get('ma60'))}",
            )
        )
    try:
        from wayne_db import payload_is_emerging

        show_chips = not payload_is_emerging(item)
    except Exception:
        show_chips = True
    # 缺法人欄不准印 +0張；hydrate 後有欄才畫
    if show_chips and _item_has_chip_fields(item):
        body.append(_card_kv("法人", f"{html_escape(chip_day)}　{_chip_html(item)}"))
    pat = str(item.get("pattern") or "")
    if pat:
        body.append(_card_kv("型態", html_escape(pat)))
    if notices:
        body.append(_card_kv("注意", "　".join(notices)))
    try:
        from screen_fund_annotate import fund_side_note_from_item

        fund_note = fund_side_note_from_item(item)
    except Exception:
        fund_note = ""
    if fund_note:
        # 顯示旁註：官方 YoY／毛利；缺就不印，不准假「—」。
        body.append(_card_kv("基本", html_escape(fund_note)))
    profit_val = _line_profit_value(item)
    if profit_val:
        body.append(_card_kv("獲利", html_escape(profit_val)))
    if item.get("_emerging_live_unused"):
        # 盤中興櫃無櫃買現價可複核時：獲利仍昨收官方，標清楚不准看成已複核。
        body.append(html_escape("尚未用興櫃現價複核。"))
    try:
        from decision_card_signals import leave_zero_trade_plan

        if str(item.get("buy_gate") or "") == "no":
            cut_in, cut_out = "", ""
        else:
            cut_in, cut_out = leave_zero_trade_plan(
                close=item.get("close"),
                hi20_close=item.get("hi20_close"),
                bucket_label=str(item.get("entry_stage_label") or bucket_label or ""),
                entry_stage=str(item.get("entry_stage") or ""),
            )
    except Exception:
        cut_in, cut_out = "", ""
    if cut_in:
        body.append(html_escape(cut_in))
    if cut_out:
        body.append(html_escape(cut_out))
    rank_val = None
    if live and live.get("vol_rank_120") is not None:
        rank_val = int(live["vol_rank_120"])
    elif item.get("vol_rank_120"):
        rank_val = int(item["vol_rank_120"])
    if rank_val is not None:
        rank_s = f"第{rank_val}名"
        if live and live.get("vol_rank_120") is not None:
            rank_s = f"第{rank_val}名（盤中即時）"
        # 兩字標「量榜」＝近120日量排名；舊「120量」三字會把標籤欄撐歪
        body.append(
            _card_kv(
                "量榜",
                _hot(rank_s) if rank_val <= 20 else html_escape(rank_s),
            )
        )
    plan = _safety_plan_html(item)
    if plan:
        body.extend(plan)
    return f"<blockquote>{chr(10).join(body)}</blockquote>"


def _compact_line(item: Dict[str, Any]) -> str:
    from tg_layout import html_qty

    sid = str(item.get("stock_id") or item.get("code") or "")
    sname = str(item.get("stock_name") or item.get("name") or "")
    q = item.get("q60r")
    q_s = ""
    try:
        q_s = f"{float(q):.2f}×" if q is not None and q != "" else ""
    except (TypeError, ValueError):
        q_s = str(q or "")
    pct = _pct_html(item.get("pct_change"))
    hot = "　".join(
        t
        for t, on in (
            (_hot("雙時段"), item.get("both_sessions")),
            (_flag("少追"), item.get("chase_warning")),
            (_flag("S級"), item.get("is_s_tier")),
            (_hot("20低脫離"), item.get("leave_l20")),
            (_hot("營收轉強"), item.get("revenue_hot")),
            (_flag(str(item.get("sector_flow_label") or "輪動進")), item.get("sector_inflow")),
            (_hot("費半逆風"), item.get("us_peer_headwind")),
            (_hot("隔夜逆風"), item.get("us_risk_off")),
        )
        if on
    )
    extra = f"　{hot}" if hot else ""
    plan_bits = [html_escape(bit) for bit in _safety_plan_plain(item)]
    plan = ("　" + "　".join(plan_bits)) if plan_bits else ""
    try:
        from stock_links import html_stock_anchor

        title = html_stock_anchor(sid, sname)
    except Exception:
        title = f"{html_escape(sid)} {html_escape(sname)}"
    try:
        n_star = int(item["entry_stars"]) if item.get("entry_stars") not in (None, "") else None
    except (TypeError, ValueError):
        n_star = None
    if n_star is None:
        n_star = entry_star_count(item, bucket_key=str(item.get("bucket_key") or ""))
    stars = entry_star_glyphs(n_star)
    from tg_layout import html_price, join_sections, kv_html, section

    rows = [
        kv_html("型態", html_escape(_regime_label(item))),
        kv_html("收盤", f"{html_price(item.get('close'))}　{pct}"),
        kv_html("成交量", html_qty(item.get("volume"), signed=False)),
    ]
    if q_s:
        rows.append(kv_html("60量比", html_escape(q_s)))
    if extra:
        rows.append(kv_html("標記", extra.strip()))
    body = section(*rows)
    if plan:
        body = join_sections(body, plan.strip())
    return f"{title}　{stars}\n{body}"


# 海選畫面（早報＋手動）：黃金買點＋紅箭確認（ma60_lower 已過關）。
# 周帶量／半年高／站上季線／止跌／優先看仍計算，不是買訊、不進海選卡片。
# 當沖／隔日沖改主選單單獨查。未過確認的紅箭頭不當買。
_ENTRY_HINT = "買點＝剛離零可切入；還在零＝觀察不是買"
_MA60_LOWER_HINT = "20／60低首觸＋MA60帶＋振幅下半收（已過關可進場）"
SCREEN_PUSH_SPECS = (
    ("leave_zero", "🌱", "黃金買點", _ENTRY_HINT, 8, False),
    ("ma60_lower", "🔺", "紅箭確認", _MA60_LOWER_HINT, 8, False),
)
MORNING_PUSH_SPECS = (
    ("leave_zero", "🌱", "黃金買點", _ENTRY_HINT, 8, False),
    ("ma60_lower", "🔺", "紅箭確認", _MA60_LOWER_HINT, 8, False),
)
MORNING_LAYOUT_KEYS = tuple(s[0] for s in MORNING_PUSH_SPECS)
EMERGING_PUSH_SPECS = (
    ("leave_zero", "🌱", "黃金買點", "興櫃官方日均價；買點＝剛離零；還在零＝觀察不是買", 8, False),
    ("ma60_lower", "🔺", "紅箭確認", "興櫃官方日均價；" + _MA60_LOWER_HINT, 8, False),
)

LINE_TRADE_POINTER = (
    "＝＝短線（不在晨間海選）＝＝\n"
    "當沖、隔日沖名單改在 Telegram 主選單按「沖區」再選，或直接打字「當沖」「隔日沖」"
    "（同樣是昨收掃描；卡片上的＋3%／＋6%／＋7%／均價停損是用收盤乘比例的推算）。"
)


def _screen_push_cap(key: str) -> Optional[int]:
    """晨間推播／海選佈局桶上限；規格寫 8，先前沒套到 payload。"""
    for spec in SCREEN_PUSH_SPECS:
        if spec[0] == key:
            cap = spec[4]
            return int(cap) if cap else None
    return None


def drop_non_equity_picks(
    results: Dict[str, Any],
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """推播／落庫前再擋一次 ETF。計算端漏網或舊快取重送都不進名單。"""
    from universe import is_screen_equity

    types: Dict[str, str] = {}
    if db_path:
        try:
            conn = sqlite3.connect(db_path)
            types = {
                str(sid): str(atype or "")
                for sid, atype in conn.execute("SELECT stock_id, asset_type FROM stock_universe")
            }
            conn.close()
        except Exception:
            types = {}
    out = dict(results)
    for key, items in list(out.items()):
        if not isinstance(items, list):
            continue
        kept: List[Any] = []
        for it in items:
            if not isinstance(it, dict):
                kept.append(it)
                continue
            sid = str(it.get("stock_id") or it.get("code") or "").strip()
            name = str(it.get("stock_name") or it.get("name") or "")
            if is_screen_equity(sid, name, types.get(sid)):
                kept.append(it)
        out[key] = kept
    return out


def format_screening_payload(
    results: Dict[str, List[Dict[str, Any]]],
    target_date: str,
    *,
    morning: bool = False,
    market_html: str = "",
    title: str = "WayneBot 海選",
    specs: Optional[Sequence] = None,
    db_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """每個分類一則訊息；標題由左邊小動圖 + 分類名的貼紙呈現。

    morning=True：06:30 早報只出黃金買點＋紅箭確認。
    手動海選同一欄。還在零只觀察、不單獨成桶。周帶量等仍計算、不進畫面。
    黃金買點沒檔也留欄（寫今日沒有）。
    market_html：有內容時插在第一則當大盤狀況。
    db_path：有庫時出卡前補官方 YoY／毛利旁註（只顯示，不改選股）。
    """
    results = drop_non_equity_picks(results)
    path = str(db_path or "").strip()
    if path:
        try:
            from screen_fund_annotate import hydrate_screen_results_fund_notes

            hydrate_screen_results_fund_notes(results, path)
        except Exception:
            pass
    payload: List[Dict[str, Any]] = []
    specs = list(specs) if specs is not None else list(
        MORNING_PUSH_SPECS if morning else SCREEN_PUSH_SPECS
    )
    first = True
    outlook = str(market_html or "").strip()
    if outlook:
        payload.append(
            {
                "mark_key": "market",
                "screen_pack_id": "",
                "line_pack_id": "",  # 舊鍵，等同 screen_pack_id
                "mark_label": "大盤狀況",
                "mark_hint": "美股＋台指期夜盤＋連動",
                "html": outlook,
                "picks": [],
            }
        )
        first = False
    for key, emoji, label, subtitle, cap, skip_empty in specs:
        if key == "golden_buy" and any(s[0] == "leave_zero" for s in specs):
            continue
        if key == "leave_zero":
            items = merge_entry_stage_rows(
                results, buy_cap=int(cap or 8), watch_cap=int(cap or 8)
            )
        else:
            items = stamp_entry_stars(results.get(key) or [], key)
            if cap:
                items = items[: int(cap)]
        if skip_empty and not items:
            continue
        n_buy = sum(
            1
            for it in items
            if str(it.get("entry_stage") or "") == "buy"
            and str(it.get("buy_gate") or "") != "no"
        )
        n_watch = sum(1 for it in items if str(it.get("entry_stage") or "") == "watch")
        count_bit = (
            f"買點 {n_buy}　還在零 {n_watch}"
            if key == "leave_zero"
            else f"共 {len(items)} 檔"
        )
        head = f"＝＝{html_escape(label)}｜{html_escape(subtitle)}＝＝"
        if first:
            from trading_calendar import format_trading_date_zh
            from tg_layout import headline_lines

            as_of_label = format_trading_date_zh(target_date)
            head = headline_lines(
                f"<b>{html_escape(title)}</b>　{html_escape(as_of_label)}",
                head,
                count_bit,
            )
            # 三尺時間：早報只一行；查股／手動海選仍完整四行（不改公式）
            if morning:
                try:
                    from sanchi_clocks import sanchi_morning_one_line_html

                    head = head + "\n" + sanchi_morning_one_line_html()
                except Exception:
                    pass
            elif key == "leave_zero":
                try:
                    from sanchi_clocks import sanchi_note_html

                    head = head + "\n" + sanchi_note_html()
                except Exception:
                    pass
            first = False
        else:
            head = f"{head}　{count_bit}"
        part: Dict[str, Any] = {
            "mark_key": key,
            "screen_pack_id": str(key or ""),
            "line_pack_id": str(key or ""),  # 舊鍵
            "mark_label": f"{label} · {len(items)}檔",
            "mark_hint": subtitle,
        }
        if not items:
            part["html"] = head + "\n<i>今日無符合條件標的</i>"
            part["picks"] = []
            payload.append(part)
            continue
        cards = [
            _stock_card_html(
                it,
                n + 1,
                show_line_link=False,
                bucket_label=str(it.get("entry_stage_label") or label),
            )
            for n, it in enumerate(items)
        ]
        part["html"] = head + "\n" + "\n".join(cards)
        part["picks"] = [
            (str(it.get("stock_id") or "").strip(), str(it.get("stock_name") or "").strip())
            for it in items
            if str(it.get("stock_id") or "").strip()
        ]
        payload.append(part)

    if not payload:
        from trading_calendar import format_trading_date_zh

        payload.append(
            {
                "html": (
                    f"<b>WayneBot 海選</b>　{html_escape(format_trading_date_zh(target_date))}\n"
                    "<i>今日無符合條件標的</i>"
                )
            }
        )
    return payload


def format_screening_sections(results: Dict[str, List[Dict[str, Any]]], target_date: str) -> List[str]:
    return [p["html"] for p in format_screening_payload(results, target_date)]


SHARE_SEP = "────────────────"


def _date_slash(target_date: str) -> str:
    d = str(target_date or "").replace("-", "")
    if len(d) == 8 and d.isdigit():
        try:
            from trading_calendar import format_trading_date_zh

            return format_trading_date_zh(d)
        except Exception:
            return f"{d[:4]}/{d[4:6]}/{d[6:]}"
    return str(target_date or "")


def _yahoo_web(sid: str, db_path: Optional[str] = None) -> str:
    sid = str(sid or "").strip()
    if not sid:
        return ""
    try:
        from stock_links import yahoo_urls

        web, _mobile = yahoo_urls(sid, db_path)
        return web
    except Exception:
        return f"https://tw.stock.yahoo.com/quote/{sid}.TW"


def split_line_share_chunks(text: str, limit: int = 3500) -> List[str]:
    """超過約 3500 字就在區隔線切開，每則標好轉寄稿 1/2。"""
    text = (text or "").strip()
    if not text:
        return []
    parts = [p for p in text.split("\n" + SHARE_SEP + "\n") if p.strip()]
    packed: List[str] = []
    buf: List[str] = []
    size = 0
    for p in parts:
        extra = len(p) + (0 if not buf else len("\n" + SHARE_SEP + "\n"))
        if buf and size + extra > limit:
            packed.append(("\n" + SHARE_SEP + "\n").join(buf))
            buf = [p]
            size = len(p)
        else:
            buf.append(p)
            size += extra
    if buf:
        packed.append(("\n" + SHARE_SEP + "\n").join(buf))
    hard: List[str] = []
    for block in packed:
        if len(block) <= limit:
            hard.append(block)
            continue
        for i in range(0, len(block), limit):
            hard.append(block[i : i + limit])
    n = len(hard)
    out: List[str] = []
    for i, body in enumerate(hard, 1):
        if n == 1:
            out.append(body)
        else:
            out.append(f"{i}/{n}\n{body}")
    return out


def _share_notices_plain(item: Dict[str, Any]) -> List[str]:
    bits: List[str] = []
    if item.get("both_sessions"):
        bits.append("雙時段")
    if item.get("chase_warning"):
        bits.append("少追")
    if item.get("is_s_tier"):
        bits.append("S級")
    if item.get("leave_l20"):
        bits.append("20低脫離")
    if item.get("revenue_hot"):
        bits.append("營收轉強")
    if item.get("golden_buy"):
        bits.append("還在零")
    if item.get("at_60_low"):
        bits.append("60低")
    if item.get("sector_inflow"):
        bits.append(str(item.get("sector_flow_label") or "輪動進"))
    elif item.get("sector_outflow"):
        bits.append(str(item.get("sector_flow_label") or "輪動出"))
    if item.get("us_peer_headwind"):
        bits.append("費半逆風")
    if item.get("us_risk_off"):
        bits.append("隔夜逆風")
    elif item.get("us_caution"):
        bits.append("隔夜偏空")
    if item.get("buy_gate") == "no":
        bits.append(str(item.get("buy_gate_note") or "低點線破了，現在不要買"))
    return bits


# 舊名 LINE_BUCKET_TITLES：實際是話筒／海選桶中文（見 screen_buckets）
from screen_buckets import BUCKET_TITLE as LINE_BUCKET_TITLES

BUCKET_TITLES = LINE_BUCKET_TITLES


def _share_bucket_block(
    results: Dict[str, List[Dict[str, Any]]],
    key: str,
    title: str,
    db_path: Optional[str] = None,
) -> str:
    from line_share_format import format_line_bucket_body, line_bucket_header

    del title
    us_regime = results.get("_us_regime") if isinstance(results, dict) else ""
    if key == "leave_zero":
        items = merge_entry_stage_rows(
            results,
            buy_cap=_screen_push_cap("leave_zero") or 8,
            watch_cap=_screen_push_cap("leave_zero") or 8,
        )
        if not items:
            return f"{line_bucket_header(key, 0)}\n今日沒有符合高低卡條件的檔"
        return format_line_bucket_body(
            [it for it in items if isinstance(it, dict)], key, db_path
        )
    items = results.get(key) or []
    cap = _screen_push_cap(key)
    if cap:
        items = items[:cap]
    if not items:
        if key in ("day_trade", "overnight") and us_regime == "risk_off":
            return f"{line_bucket_header(key, 0)}\n隔夜逆風：當沖／隔日沖今日不列"
        return ""
    dict_items = [it for it in items if isinstance(it, dict)]
    if not dict_items:
        return ""
    return format_line_bucket_body(dict_items, key, db_path)


def format_line_share_packs(
    results: Dict[str, List[Dict[str, Any]]],
    target_date: str,
    us_plain: str = "",
    session_plain: str = "",
    db_path: Optional[str] = None,
    us_snap: Optional[Dict[str, Any]] = None,
    *,
    morning: bool = False,
    now: Optional[datetime] = None,
) -> List[Dict[str, str]]:
    """Telegram 話筒海選純文字分段（函式名 line_share 是舊稱，產品已不傳 LINE）。

    夜盤、黃金買點（買點才切入；還在零只觀察、不單獨成桶）、短線說明（當沖改主選單查）。
    """
    specs_layout = [
        ("leave_zero", "黃金買點　買點才切入；還在零只觀察"),
    ]
    if morning:
        specs_layout = [pair for pair in specs_layout if pair[0] in MORNING_LAYOUT_KEYS]
    tw_bits: List[str] = []
    try:
        from tw_holidays import closed_tw_session, holiday_banner_lines

        tw_bits = holiday_banner_lines(closed_tw_session(now, db_path))
    except Exception:
        tw_bits = []
    head = "\n".join(
        [
            f"WayneBot 海選　{_date_slash(target_date)}",
            *tw_bits,
            session_plain or "昨收名單。量化輔助，不是立即下單。",
        ]
    )
    night = ""
    if us_snap is not None:
        try:
            from us_overnight import format_night_plain

            night = format_night_plain(us_snap, now=now)
        except Exception:
            night = ""
    if not night and us_plain:
        night = "＝＝夜盤判斷＝＝\n" + us_plain
    if not night:
        night = "＝＝夜盤判斷＝＝\n這次沒接到美股數字"

    both_bits = []
    seen_both = set()
    try:
        from screen_sessions import BUCKETS as _SCREEN_BUCKETS
    except Exception:
        _SCREEN_BUCKETS = (
            "leave_zero", "golden_buy", "revenue_cross", "select_01", "select_02",
            "select_03", "day_trade", "overnight",
        )
    for key in _SCREEN_BUCKETS:
        for it in results.get(key) or []:
            if not isinstance(it, dict):
                continue
            if not it.get("both_sessions"):
                continue
            sid = str(it.get("stock_id") or it.get("code") or "")
            if not sid or sid in seen_both:
                continue
            seen_both.add(sid)
            name = str(it.get("stock_name") or it.get("name") or "")
            from line_share_format import line_stock_headline

            both_bits.append(line_stock_headline(len(both_bits) + 1, sid, name, db_path))
    both = ""
    if both_bits:
        both = "＝＝雙時段＝＝　晚間台股＋今早都在\n" + "\n".join(both_bits)

    layout_parts = [_share_bucket_block(results, k, t, db_path) for k, t in specs_layout]
    layout_parts = [p for p in layout_parts if p]
    if both:
        layout_parts.insert(0, both)
    if not layout_parts:
        layout_parts = ["今日沒有黃金買點／佈局名單"]

    foot = "（WayneBot　量化輔助，不是立即下單）"
    bodies = {
        "night": ("\n" + SHARE_SEP + "\n").join([head, "＝＝夜盤判斷＝＝", night, foot]),
        "layout": ("\n" + SHARE_SEP + "\n").join([head, "＝＝黃金買點與佈局＝＝", *layout_parts, foot]),
        "trade": ("\n" + SHARE_SEP + "\n").join([head, LINE_TRADE_POINTER, foot]),
    }
    # night 已含 ＝＝夜盤判斷＝＝ 時不要重疊標題
    if night.startswith("＝＝夜盤判斷"):
        bodies["night"] = ("\n" + SHARE_SEP + "\n").join([head, night, foot])
    packs = []
    for pid, label, title in (
        ("night", "夜盤", "夜盤判斷"),
        ("layout", "黃金買點", "黃金買點與佈局"),
        ("trade", "短線", "短線說明"),
    ):
        packs.append(
            {
                "id": pid,
                "label": label,
                "title": title,
                "text": bodies[pid].strip(),
            }
        )
    return packs


def format_line_share_text(
    results: Dict[str, List[Dict[str, Any]]],
    target_date: str,
    us_plain: str = "",
    session_plain: str = "",
    db_path: Optional[str] = None,
    us_snap: Optional[Dict[str, Any]] = None,
    *,
    morning: bool = False,
    now: Optional[datetime] = None,
) -> str:
    """三段稿接成一則，給測試與存檔。"""
    packs = format_line_share_packs(
        results,
        target_date,
        us_plain=us_plain,
        session_plain=session_plain,
        db_path=db_path,
        us_snap=us_snap,
        morning=morning,
        now=now,
    )
    return ("\n" + SHARE_SEP + "\n").join(p["text"] for p in packs).strip()


# ------------------------------------------------------------------------------
# 機器人與外部呼叫總入口（徹底修復 Telegram 報錯之核心介面）
# ------------------------------------------------------------------------------
def _postprocess_screen(
    db_path: str, target_date: str, results: Dict[str, Any], apply_us: bool = True
) -> Dict[str, Any]:
    """產業輪動標籤；早上海選才套美股收盤過濾。"""
    try:
        from money_flow import annotate_screen_results

        annotate_screen_results(db_path, target_date, results)
    except Exception:
        pass
    snap: Dict[str, Any] = {}
    if not apply_us:
        return snap
    try:
        from us_overnight import apply_us_overnight, refresh_us_overnight

        snap = refresh_us_overnight(db_path, target_date) or {}
        apply_us_overnight(results, snap)
    except Exception:
        pass
    return snap


def _resolve_screen_as_of_ymd(db_path: str) -> str:
    as_of = ""
    try:
        from trading_calendar import resolve_screen_as_of

        as_of = str(resolve_screen_as_of(db_path) or "").replace("-", "")[:8]
    except Exception:
        as_of = ""
    if not as_of:
        try:
            from import_health import latest_complete_quote_date

            as_of = str(latest_complete_quote_date(db_path) or "").replace("-", "")[:8]
        except Exception:
            as_of = ""
    return as_of


def _is_db_locked_error(exc: BaseException) -> bool:
    msg = str(exc or "").lower()
    return "database is locked" in msg or "database is busy" in msg


def _assemble_screening_from_results(
    path: str,
    as_of: str,
    results: Dict[str, Any],
    *,
    morning: bool = False,
    light: bool = False,
    from_cache: bool = True,
) -> Dict[str, Any]:
    """把 results 組成話筒／早報用的 screening dict（不重掃）。"""
    results = drop_non_equity_picks(results, path)
    for key, rows in list(results.items()):
        if isinstance(rows, list) and not str(key).startswith("_"):
            results[key] = stamp_entry_stars(rows, key)
    # sessions 瘦列無量／法人；出卡前補當日官方柱，不准印 0張／+0張假數
    try:
        results = hydrate_screen_results_quotes(results, path, as_of)
    except Exception:
        logger = __import__("logging").getLogger(__name__)
        logger.exception("海選出卡補日K略過 as_of=%s", as_of)
    # 出卡前補官方 YoY／毛利旁註（只顯示，不改桶選）
    try:
        from screen_fund_annotate import hydrate_screen_results_fund_notes

        hydrate_screen_results_fund_notes(results, path)
    except Exception:
        logger = __import__("logging").getLogger(__name__)
        logger.exception("海選出卡補基本面旁註略過")
    outlook = ""
    if not light:
        try:
            from money_flow import just_rotated_names_in_results
            from taiwan_market import format_screen_market_outlook_html

            rot_keys = list(MORNING_LAYOUT_KEYS) if morning else None
            outlook = format_screen_market_outlook_html(
                path,
                as_of,
                snap=None,
                us_snap=None,
                rotated_names=just_rotated_names_in_results(results, rot_keys),
            )
            try:
                from dongzhu_screen import rotation_screen_block

                rot = rotation_screen_block(path)
                if rot:
                    outlook = (outlook + "\n" if outlook else "") + rot
            except Exception:
                pass
        except Exception:
            outlook = ""
    payload = format_screening_payload(
        results, as_of, morning=bool(morning), market_html=outlook, db_path=path
    )
    report_parts = []
    if outlook:
        report_parts.append(outlook)
    report_parts.extend(p["html"] for p in payload if p.get("mark_key") != "market")
    return {
        "status": "success",
        "date": as_of,
        "as_of": as_of,
        "total_scanned": sum(
            len(v or []) for v in results.values() if isinstance(v, list)
        ),
        "results": results,
        "message": "\n\n".join(report_parts),
        "payload": payload,
        "sections": [p["html"] for p in payload],
        "daytrade": list(results.get("day_trade") or []),
        "overnight": list(results.get("overnight") or []),
        "major_alerts": [],
        "from_cache": bool(from_cache),
        "light": bool(light),
    }


def ensure_morning_session_from_cache(
    db_path: str = None,
    as_of: str = "",
    *,
    apply_us: bool = True,
    light: bool = True,
) -> Optional[Dict[str, Any]]:
    """06:30／早報：若只有 evening 快取、沒有 morning 列，升成 morning 再組 payload。

    根因：晚間全掃寫 evening 後，早報 `_screening_surviving_oom` 直接讀快取推播，
    卻沒寫 session=morning → 話筒早報有名單，但 12:45 比價／morning 專用路徑看不到桶
    （桶算了沒進 morning＝未顯示）。空名單仍不算有記；這裡只複製已有真代號列。
    優先看／周帶量等仍只靜默，不改 SCREEN_PUSH_SPECS。
    """
    path = db_path or get_db_path()
    as_of = str(as_of or "").replace("-", "")[:8] or _resolve_screen_as_of_ymd(path)
    if not as_of:
        return None
    from screen_sessions import (
        load_session_results,
        save_screen_session,
        screen_session_has_session_data,
    )

    morning_rows = load_session_results(path, as_of, "morning") or {}
    if any(morning_rows.values()):
        return _assemble_screening_from_results(
            path, as_of, morning_rows, morning=True, light=light, from_cache=True
        )
    evening_rows = load_session_results(path, as_of, "evening") or {}
    if not any(evening_rows.values()):
        return None
    # 深拷貝 list，避免改到呼叫端／evening 原列
    results: Dict[str, Any] = {}
    for key, rows in evening_rows.items():
        if isinstance(rows, list):
            results[key] = [dict(it) if isinstance(it, dict) else it for it in rows]
        else:
            results[key] = rows
    if apply_us:
        try:
            _postprocess_screen(path, as_of, results, apply_us=True)
        except Exception:
            pass
    try:
        save_screen_session(path, as_of, "morning", results)
    except Exception:
        logger = __import__("logging").getLogger(__name__)
        logger.exception("evening→morning 升寫失敗 as_of=%s", as_of)
        return None
    if not screen_session_has_session_data(path, as_of, "morning"):
        # 全空桶：save 寫 0 列；仍回組裝結果給早報（今日無符合也要能寄）
        pass
    return _assemble_screening_from_results(
        path, as_of, results, morning=True, light=light, from_cache=True
    )


def load_cached_full_screening(
    db_path: str = None, *, light: bool = False
) -> Optional[Dict[str, Any]]:
    """手動海選快路徑：有當日 morning／evening 快照就組 payload，不准重掃全市場。

    空快照回 None（呼叫端再走 build_and_cache_full_screening）。
    不准假資料；只讀已落檔的 screen_sessions。
    DB locked 時短重試，避免誤判成無快取去全掃。

    light=True：跳過盤面展望／洞燭輪動（那兩段常 6s+，鎖庫時會把話筒 ticker 凍住）。
    手動海選優先 light，名單照出；展望有就加、沒有也不擋出卡。
    """
    path = db_path or get_db_path()
    as_of = _resolve_screen_as_of_ymd(path)
    if not as_of:
        return None

    results: Dict[str, Any] = {}
    last_locked: Optional[BaseException] = None
    for attempt in range(4):
        try:
            from screen_sessions import load_session_results, screen_session_has_data

            if not screen_session_has_data(path, as_of):
                return None
            results = load_session_results(path, as_of, "morning") or {}
            if not any(results.values()):
                results = load_session_results(path, as_of, "evening") or {}
            if not any(results.values()):
                return None
            last_locked = None
            break
        except Exception as exc:
            if _is_db_locked_error(exc) and attempt < 3:
                last_locked = exc
                time.sleep(0.35 * (attempt + 1))
                continue
            if _is_db_locked_error(exc):
                logger = __import__("logging").getLogger(__name__)
                logger.warning("讀海選快取仍 database locked，改走建檔：%s", exc)
            return None
    if last_locked is not None or not any(results.values()):
        return None

    return _assemble_screening_from_results(
        path, as_of, results, morning=False, light=light, from_cache=True
    )


_FULL_SCREEN_BUILD_LOCK = threading.Lock()


def screen_cache_ready(db_path: str = None) -> bool:
    """最新完整日是否已有 screen_sessions（便宜 SELECT，給手動海選決定要不要全掃）。"""
    path = db_path or get_db_path()
    as_of = _resolve_screen_as_of_ymd(path)
    if not as_of:
        return False
    try:
        from screen_sessions import screen_session_has_data

        return bool(screen_session_has_data(path, as_of))
    except Exception:
        return False


def build_and_cache_full_screening(db_path: str = None) -> Dict[str, Any]:
    """手動海選補建：全掃並強制寫入 screen_sessions（morning），下次／自動推可讀快取。

    session 必須非空，否則 execute_full_screening 不會 save_screen_session。
    全市場掃全域鎖：catch_up 與手動海選不准雙開把 DB 鎖死。
    鎖外先讀 light 快取；等鎖時 sleep 放 GIL，避免把話筒 event loop 凍住。
    """
    path = db_path or get_db_path()
    cached = load_cached_full_screening(path, light=True)
    if cached:
        return cached
    # 等鎖期間持續睡短覺放 GIL，並重試 light 快取（另一線可能剛寫完）。
    waited = 0.0
    while not _FULL_SCREEN_BUILD_LOCK.acquire(timeout=0.2):
        waited += 0.2
        cached = load_cached_full_screening(path, light=True)
        if cached:
            return cached
        if waited >= 600.0:
            logger = __import__("logging").getLogger(__name__)
            logger.warning("海選建檔等鎖超過 10 分鐘，放棄")
            return {
                "status": "error",
                "as_of": _resolve_screen_as_of_ymd(path) or "",
                "results": {},
                "payload": [],
                "message": "海選建檔忙碌中",
            }
        time.sleep(0.05)
    try:
        cached = load_cached_full_screening(path, light=True)
        if cached:
            return cached
        as_of = _resolve_screen_as_of_ymd(path) or None
        return execute_full_screening(
            path, target_date=as_of, apply_us=True, session="morning"
        )
    finally:
        _FULL_SCREEN_BUILD_LOCK.release()


def execute_full_screening(
    db_path: str = None,
    target_date: Optional[str] = None,
    apply_us: bool = True,
    session: str = "",
) -> Dict[str, Any]:
    """
    全市場量化選股總入口函式：
    供 bot_servers.py、main_runner.py 及 Telegram 指令直接調用
    """
    engine = ScreeningEngine(db_path=db_path or get_db_path())
    if not target_date:
        target_date = engine.get_latest_trading_date()

    stock_dfs = engine.load_market_data(target_date=target_date, min_volume=1000, min_turnover_k=30000.0)

    if not stock_dfs:
        return {
            "status": "empty",
            "date": target_date,
            "as_of": target_date,
            "message": f"⚠️ 查無 {target_date} 之有效交易行情或無標的通過流動性檢驗（日量>=1,000張且日額>=3,000萬）。",
            "results": {},
            "daytrade": [],
            "overnight": [],
            "major_alerts": [],
            "revenue_cross": [],
        }

    results = engine.execute_all_strategies(stock_dfs)
    try:
        from fundamentals import hot_revenue_names
        hot_ids = {h["stock_id"] for h in hot_revenue_names(engine.db_path, limit=80)}
    except Exception:
        hot_ids = set()
    breakout = []
    for key in ("select_01", "select_02", "day_trade"):
        breakout.extend(results.get(key) or [])
    seen = set()
    revenue_cross = []
    for item in breakout:
        sid = str(item.get("stock_id") or "")
        if sid in seen or sid not in hot_ids:
            continue
        if not _screen_trend_up_ok(item):
            continue
        if int(item.get("trust_net") or 0) < 0 and int(item.get("foreign_net") or 0) < 0:
            continue
        seen.add(sid)
        revenue_cross.append(engine._row_for_bot(item))
    results["revenue_cross"] = revenue_cross
    for item in results.get("leave_zero") or []:
        if str(item.get("stock_id") or "") in hot_ids:
            item["revenue_hot"] = True
    results["leave_zero"] = results.get("leave_zero") or []
    us_snap = _postprocess_screen(engine.db_path, target_date, results, apply_us=apply_us)
    mkt_snap: Dict[str, Any] = {}
    if session == "morning":
        try:
            from taiwan_market import analyze_taiwan_market, apply_market_weights

            mkt_snap = analyze_taiwan_market(engine.db_path, target_date)
            results = apply_market_weights(results, mkt_snap, db_path=engine.db_path)
        except Exception:
            mkt_snap = {}

    results = drop_non_equity_picks(results, engine.db_path)
    try:
        from official_snapshots import drop_paused_daytrade

        results = drop_paused_daytrade(results, engine.db_path)
    except Exception:
        pass

    # 先落 screen_sessions／screen_picks，再跑 snapshot_button_lists。
    # 靜默各軌可鎖庫數十分鐘；若先跑會擋住海選名單寫入，話筒並發也會 database is locked。
    if session in ("evening", "morning"):
        try:
            from screen_sessions import mark_both_sessions, overlap_ids, save_screen_session

            save_screen_session(engine.db_path, target_date, session, results)
            if session == "morning":
                both = overlap_ids(engine.db_path, target_date)
                mark_both_sessions(results, both)
        except Exception:
            pass

    if session == "morning" or not session:
        try:
            from screen_review import save_screen_picks

            for key, rows in list(results.items()):
                if isinstance(rows, list) and not str(key).startswith("_"):
                    results[key] = stamp_entry_stars(rows, key)
            save_screen_picks(engine.db_path, target_date, results)
        except Exception:
            pass

    if session in ("evening", "morning"):
        try:
            from judge_tape import snapshot_button_lists

            snapshot_button_lists(engine.db_path, target_date)
        except Exception:
            pass

    is_morning = session == "morning"
    outlook = ""
    try:
        from money_flow import just_rotated_names_in_results
        from taiwan_market import format_screen_market_outlook_html

        rot_keys = list(MORNING_LAYOUT_KEYS) if is_morning else None
        outlook = format_screen_market_outlook_html(
            engine.db_path,
            target_date,
            snap=mkt_snap or None,
            us_snap=us_snap if apply_us else None,
            rotated_names=just_rotated_names_in_results(results, rot_keys),
        )
        try:
            from dongzhu_screen import rotation_screen_block

            rot = rotation_screen_block(engine.db_path)
            if rot:
                outlook = (outlook + "\n" if outlook else "") + rot
        except Exception:
            pass
    except Exception:
        outlook = ""
    payload = format_screening_payload(
        results,
        target_date,
        morning=is_morning,
        market_html=outlook,
        db_path=engine.db_path,
    )
    report_parts = []
    if outlook:
        report_parts.append(outlook)
    report_parts.extend(p["html"] for p in payload if p.get("mark_key") != "market")
    report_text = "\n\n".join(report_parts)
    daytrade = [engine._row_for_bot(x) for x in results.get("day_trade") or []]
    overnight = [engine._row_for_bot(x) for x in results.get("overnight") or []]
    major_alerts = []
    for item in (results.get("select_02") or [])[:8]:
        if int(item.get("trust_net") or 0) < -200 or int(item.get("foreign_net") or 0) < -800:
            major_alerts.append({
                "code": item.get("stock_id"),
                "name": item.get("stock_name"),
                "reason": "突破後法人轉賣超",
            })

    return {
        "status": "success",
        "date": target_date,
        "as_of": target_date,
        "total_scanned": len(stock_dfs),
        "results": results,
        "message": report_text,
        "payload": payload,
        "sections": [p["html"] for p in payload],
        "daytrade": daytrade,
        "overnight": overnight,
        "major_alerts": major_alerts,
    }


# 舊程式用 screening_engine.run_full_screening，維持這個模組屬性。
run_full_screening = execute_full_screening


# ------------------------------------------------------------------------------
# 單元測試入口（可直接在 Colab / 本機獨立執行驗證）
# ------------------------------------------------------------------------------
if __name__ == "__main__":
    print("=" * 70)
    print("🧪 正在執行 screening_engine.py 獨立單元測試...")
    print("=" * 70)

    # 檢查是否存在資料庫
    test_db = "waynebot_history.db"
    if not os.path.exists(test_db):
        print(f"⚠️ 找不到 {test_db}，請確保歷史資料庫存在於同目錄。")
    else:
        output = run_full_screening(db_path=test_db)
        print(f"✅ 狀態: {output.get('status')}")
        print(f"📅 最新交易日: {output.get('date')}")
        print(f"📊 通過流動性篩選總檔數: {output.get('total_scanned')} 檔")
        print("\n" + "=" * 70)
        print("📱 產出之 Telegram 戰報預覽：")
        print("=" * 70)
        print(output.get("message"))
