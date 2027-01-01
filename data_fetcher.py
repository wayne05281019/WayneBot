# ==============================================================================
# WayneBot 全市場量化決策系統升級：模組一【數據與行情核心】
# 檔案名稱：data_fetcher.py
# 核心職責：歷史庫管理、盤中 MIS 毫秒報價、歷史盤中無縫拼接、每日增量更新、暴風眼初篩漏斗
# ==============================================================================

import os
import sys
import time
import json
import zipfile
import shutil
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import requests
import pandas as pd

try:
    from config import get_cache_dir, get_db_path, get_github_release_url, taipei_now
except Exception:
    def taipei_now():
        return datetime.now(ZoneInfo("Asia/Taipei"))

    def get_db_path():
        return os.getenv("WAYNE_DB_PATH") or os.getenv("DB_PATH") or "data/wayne_market.db"

    def get_cache_dir():
        return os.getenv("WAYNE_CACHE_DIR") or "waynebot_cache"

    def get_github_release_url():
        return os.getenv("GITHUB_RELEASE_URL") or ""

# 飆大公開文起始週（第一則 2023-12-04）。歷史日K從這天前一個交易週起補，已齊的日子不重抓。
BIAOKE_QUOTE_BACKFILL_START = "20231201"
# 有效回補交易日預算與掃描安全上限分開：休市／週末不扣預算。
HISTORICAL_BACKFILL_MAX_SCAN_DAYS = 45
HISTORICAL_BACKFILL_MAX_EMPTY_FETCHES = 20


class DataFetcher:
    def __init__(
        self,
        db_path: str = None,
        github_release_url: str = None,
        cache_dir: str = None,
        **kwargs,
    ):
        """
        初始化行情核心引擎
        :param db_path: SQLite 資料庫路徑
        :param github_release_url: GitHub Release 歷史庫 zip 下載連結 (0秒開機用)
        """
        self.db_path = os.path.abspath(db_path or get_db_path())
        self.cache_dir = os.path.abspath(cache_dir or get_cache_dir())
        os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
        os.makedirs(self.cache_dir, exist_ok=True)
        self.github_release_url = github_release_url or get_github_release_url() or (
            "https://github.com/wayne05281019/WayneBot/releases/download/v1.0-data/waynebot_production_complete.zip"
        )
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Accept": "application/json,text/javascript,*/*;q=0.8",
            "Referer": "https://www.tpex.org.tw/web/stock/aftertrading/otc_quotes_no1430/stk_wn1430.php",
        })
        
        # 確保資料庫就緒（0 秒開機機制）
        self._ensure_database_ready()

    # --------------------------------------------------------------------------
    # 1. 0 秒開機：資料庫存在性檢查與雲端 Release 自動下載解壓
    # --------------------------------------------------------------------------
    def _ensure_database_ready(self):
        """檢查本地資料庫，若不存在則自動自 GitHub Release 串流下載解壓"""
        if os.path.exists(self.db_path) and os.path.getsize(self.db_path) > 1024 * 1024:
            self._optimize_db_settings()
            return

        print(f"📦 未偵測到本地歷史資料庫，準備自 GitHub Release 下載：{self.github_release_url}")
        zip_temp_path = self.db_path + ".temp.zip"
        try:
            resp = self.session.get(self.github_release_url, stream=True, timeout=60)
            if resp.status_code == 200:
                with open(zip_temp_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            f.write(chunk)
                
                extract_dir = os.path.dirname(self.db_path) or "."
                with zipfile.ZipFile(zip_temp_path, 'r') as zip_ref:
                    zip_ref.extractall(extract_dir)
                self._adopt_extracted_database(extract_dir)
                if os.path.exists(zip_temp_path):
                    os.remove(zip_temp_path)
                print(f"✅ 歷史庫下載並解壓完成：{self.db_path}")
            else:
                print(f"⚠️ 下載失敗 (HTTP {resp.status_code})，建立全新空白資料庫結構。")
                self._init_empty_database()
        except Exception as e:
            print(f"⚠️ 雲端下載異常：{e}，建立全新空白資料庫結構。")
            if os.path.exists(zip_temp_path):
                os.remove(zip_temp_path)
            self._init_empty_database()

        self._optimize_db_settings()

    def _adopt_extracted_database(self, extract_dir: str) -> None:
        """zip 內檔名可能是 wayne_trading.db，對齊到正式路徑。"""
        if os.path.exists(self.db_path) and os.path.getsize(self.db_path) > 1024 * 1024:
            return
        found = None
        for root, _dirs, files in os.walk(extract_dir):
            for name in files:
                if name.endswith(".db") and not name.endswith(("-wal", "-shm")):
                    candidate = os.path.join(root, name)
                    if os.path.getsize(candidate) > 1024 * 1024:
                        found = candidate
                        break
            if found:
                break
        if found and os.path.abspath(found) != os.path.abspath(self.db_path):
            os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
            shutil.copy2(found, self.db_path)
            print(f"✅ 已採用解壓資料庫 {found} → {self.db_path}")

    def _optimize_db_settings(self):
        """啟用 SQLite WAL 模式與效能調優"""
        try:
            conn = self.get_db_connection()
            cursor = conn.cursor()
            cursor.execute("PRAGMA journal_mode = WAL;")
            cursor.execute("PRAGMA synchronous = NORMAL;")
            conn.commit()
            conn.close()
        except Exception:
            pass

    def _init_empty_database(self):
        """初始化標準資料庫架構與索引"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS daily_quotes (
            date TEXT NOT NULL,
            stock_id TEXT NOT NULL,
            stock_name TEXT NOT NULL,
            market TEXT NOT NULL,
            open REAL NOT NULL,
            high REAL NOT NULL,
            low REAL NOT NULL,
            close REAL NOT NULL,
            volume INTEGER NOT NULL,
            turnover_k REAL NOT NULL,
            pct_change REAL NOT NULL,
            avg_price REAL NOT NULL,
            foreign_net INTEGER DEFAULT 0,
            trust_net INTEGER DEFAULT 0,
            dealer_net INTEGER DEFAULT 0,
            PRIMARY KEY (date, stock_id)
        );
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_stock_date ON daily_quotes(stock_id, date);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_date ON daily_quotes(date);")
        conn.commit()
        conn.close()

    def get_db_connection(self) -> sqlite3.Connection:
        """取得 SQLite 連線"""
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        try:
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("PRAGMA journal_size_limit=67108864")
        except sqlite3.Error:
            pass
        return conn

    def _guard_quote_pct(self, records: list) -> list:
        """寫入前用相鄰真實收盤核對漲跌幅。缺值或與收盤嚴重背離且無官方參考價吻合時重算。"""
        if not records:
            return records
        sids = sorted({str(q.get("stock_id") or "") for q in records if q.get("stock_id")})
        if not sids:
            return records
        day = "".join(ch for ch in str(records[0].get("date") or "") if ch.isdigit())[:8]
        prev_close: Dict[str, float] = {}
        official_ref: Dict[str, float] = {}
        conn = None
        try:
            conn = self.get_db_connection()
            qmarks = ",".join("?" * len(sids))
            for sid, close in conn.execute(
                f"""
                SELECT stock_id, close FROM daily_quotes
                WHERE stock_id IN ({qmarks}) AND replace(date,'-','') < ? AND close > 0
                AND replace(date,'-','') = (
                    SELECT MAX(replace(date,'-','')) FROM daily_quotes d2
                    WHERE d2.stock_id = daily_quotes.stock_id
                      AND replace(d2.date,'-','') < ? AND d2.close > 0
                )
                """,
                (*sids, day, day),
            ):
                try:
                    prev_close[str(sid)] = float(close)
                except (TypeError, ValueError):
                    continue
            try:
                for sid, ref, src in conn.execute(
                    f"""
                    SELECT stock_id, ref_price, ifnull(source,'')
                    FROM ex_rights
                    WHERE stock_id IN ({qmarks}) AND replace(ex_date,'-','')=?
                      AND COALESCE(ref_price,0) > 0 AND ifnull(source,'') != 'heuristic_gap'
                    """,
                    (*sids, day),
                ):
                    official_ref[str(sid)] = float(ref)
            except sqlite3.Error:
                official_ref = {}
        except sqlite3.Error:
            return records
        finally:
            if conn is not None:
                conn.close()
        out = []
        for q in records:
            row = dict(q)
            sid = str(row.get("stock_id") or "")
            try:
                close = float(row.get("close") or 0)
            except (TypeError, ValueError):
                out.append(row)
                continue
            prev = prev_close.get(sid)
            if not prev or prev <= 0 or close <= 0:
                out.append(row)
                continue
            calc = round((close - prev) / prev * 100.0, 2)
            raw_pct = row.get("pct_change")
            missing = raw_pct is None or raw_pct == ""
            try:
                stored = None if missing else float(raw_pct)
            except (TypeError, ValueError):
                stored = None
                missing = True
            diverged = stored is not None and abs(calc) < 3.0 and abs(stored) > 10.0
            if missing or diverged:
                ref = official_ref.get(sid)
                official_ok = False
                if ref and ref > 0 and stored is not None:
                    expected = (close - ref) / ref * 100.0
                    official_ok = abs(stored - expected) <= 0.2
                if not official_ok:
                    logger = __import__("logging").getLogger("WayneBot.DataFetcher")
                    logger.warning(
                        "pct_change 重算 %s %s stored=%s calc=%s prev=%s close=%s",
                        sid, day, stored, calc, prev, close,
                    )
                    row["pct_change"] = calc
            out.append(row)
        return out

    # --------------------------------------------------------------------------
    # 2. 標的過濾與數值清洗共用工具
    # --------------------------------------------------------------------------
    @staticmethod
    def is_valid_target(stock_id: str, stock_name: str) -> bool:
        try:
            from universe import is_tradable
            return is_tradable(stock_id, stock_name)
        except Exception:
            sid = str(stock_id).strip()
            if len(sid) == 4 and sid.isdigit():
                return True
            if sid.startswith("00") or "KY" in str(stock_name):
                return True
            return False

    @staticmethod
    def safe_stock_name(stock_id: str, stock_name: str) -> str:
        """官方名才寫庫。MIS／表格把整列或 <p> 塞進名稱時改存代號，不要把 HTML 當股名。"""
        try:
            from universe import name_or_sid

            return name_or_sid(stock_name, stock_id)
        except Exception:
            s = str(stock_name or "").strip()
            if s.startswith("[") or "<p" in s or "style=" in s:
                return str(stock_id or "").strip()
            return s or str(stock_id or "").strip()

    @staticmethod
    def clean_num(val, is_float: bool = True):
        if val is None:
            return 0.0 if is_float else 0
        s = str(val).replace(",", "").replace("+", "").replace("X", "").strip()
        if s in ["--", "-", "", "N/A", "null", "None"]:
            return 0.0 if is_float else 0
        try:
            return float(s) if is_float else int(float(s))
        except Exception:
            return 0.0 if is_float else 0

    @staticmethod
    def coerce_avg_price(
        avg_p,
        close_p,
        low_p,
        high_p,
        volume_shares,
        turnover_ntd,
    ) -> float:
        """均價：有欄位用欄位；缺欄或誤吃到成交股數時改算 成交金額÷股數。"""
        try:
            close = float(close_p or 0)
        except (TypeError, ValueError):
            close = 0.0
        try:
            low = float(low_p or close or 0)
        except (TypeError, ValueError):
            low = close
        try:
            high = float(high_p or close or 0)
        except (TypeError, ValueError):
            high = close
        try:
            shares = float(volume_shares or 0)
        except (TypeError, ValueError):
            shares = 0.0
        try:
            turnover = float(turnover_ntd or 0)
        except (TypeError, ValueError):
            turnover = 0.0
        computed = round(turnover / shares, 2) if shares > 0 and turnover > 0 else close
        try:
            avg = float(avg_p or 0)
        except (TypeError, ValueError):
            avg = 0.0
        if avg <= 0:
            return computed
        # 櫃買 wn1430 已無「均價」欄，舊 fallback 索引 7 其實是成交股數
        if shares > 0 and abs(avg - shares) <= max(1.0, shares * 0.001):
            return computed
        band_lo = min(low, close) * 0.5 if min(low, close) > 0 else 0.0
        band_hi = max(high, close) * 2.0 if max(high, close) > 0 else avg
        if band_lo > 0 and (avg < band_lo or avg > band_hi):
            return computed
        return round(avg, 2)

    def repair_bad_avg_prices(self, since: str = "20260801") -> dict:
        """修正櫃買歷史列：wn1430 無均價欄時誤把成交股數寫進 avg_price。"""
        since = str(since or "").replace("-", "")[:8]
        conn = self.get_db_connection()
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT date, stock_id, open, high, low, close, volume, turnover_k, avg_price
            FROM daily_quotes
            WHERE market='TWO' AND replace(date,'-','') >= ?
              AND volume > 0 AND turnover_k > 0 AND close > 0
            """,
            (since,),
        ).fetchall()
        fixed = 0
        for r in rows:
            vol_lots = int(r["volume"] or 0)
            shares = vol_lots * 1000
            turnover_ntd = float(r["turnover_k"] or 0) * 1000.0
            new_avg = self.coerce_avg_price(
                r["avg_price"],
                r["close"],
                r["low"],
                r["high"],
                shares,
                turnover_ntd,
            )
            old_avg = float(r["avg_price"] or 0)
            if abs(new_avg - old_avg) < 0.005:
                continue
            conn.execute(
                "UPDATE daily_quotes SET avg_price=? WHERE date=? AND stock_id=?",
                (new_avg, r["date"], r["stock_id"]),
            )
            fixed += 1
        conn.commit()
        conn.close()
        if fixed:
            print(f"🔧 均價修復：{fixed} 筆（自 {since} 起櫃買）")
        return {"fixed": fixed, "since": since}

    # --------------------------------------------------------------------------
    # 3. 盤中 MIS 毫秒級即時報價（支援單檔與批次 20~50 檔）
    # --------------------------------------------------------------------------
    def get_realtime_quotes(self, stock_ids: list) -> dict:
        """
        抓取台股盤中即時報價 (TWSE MIS 毫秒級 API)
        :param stock_ids: 股票代號清單，例如 ['2330', '6415', '0050']
        :return: 以 stock_id 為鍵的即時行情字典
        """
        if not stock_ids:
            return {}

        # 1. 查詢標的所屬市場 (TWSE tse / TPEx otc)
        conn = self.get_db_connection()
        placeholders = ",".join(["?"] * len(stock_ids))
        query = f"SELECT stock_id, market, stock_name FROM daily_quotes WHERE stock_id IN ({placeholders}) GROUP BY stock_id;"
        df_market = pd.read_sql_query(query, conn, params=stock_ids)
        conn.close()

        market_map = {}
        for _, row in df_market.iterrows():
            market_map[row["stock_id"]] = (row["market"], row["stock_name"])

        # 2. 組合 MIS API 查詢字串 (ex_ch=tse_2330.tw|otc_6415.tw)
        from live_quote import mis_ex_ch

        channel_list = []
        for sid in stock_ids:
            m_info = market_map.get(sid, ("TW", sid))
            channel_list.append(mis_ex_ch(sid, m_info[0]))

        results = {}
        # 每次最多查詢 40 檔，避免超出 URL 長度限制
        chunk_size = 40
        for i in range(0, len(channel_list), chunk_size):
            chunk = channel_list[i:i + chunk_size]
            ex_ch_str = "|".join(chunk)
            ts = int(time.time() * 1000)
            url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={ex_ch_str}&json=1&delay=0&_={ts}"

            try:
                resp = self.session.get(url, timeout=5)
                if resp.status_code != 200:
                    continue
                data = resp.json()
                msg_array = data.get("msgArray", [])

                for item in msg_array:
                    sid = item.get("c")
                    sname = item.get("n")
                    yesterday_close = self.clean_num(item.get("y"))
                    from live_quote import _last_price

                    current_price = _last_price(item, yesterday_close)

                    open_p = self.clean_num(item.get("o")) or current_price
                    high_p = self.clean_num(item.get("h")) or current_price
                    low_p = self.clean_num(item.get("l")) or current_price
                    
                    # 累積成交量（張）
                    vol_sheets = self.clean_num(item.get("v"), is_float=False)

                    # 漲跌幅計算
                    pct_change = 0.0
                    if yesterday_close > 0 and current_price > 0:
                        pct_change = round(((current_price - yesterday_close) / yesterday_close) * 100.0, 2)

                    results[sid] = {
                        "stock_id": sid,
                    "stock_name": self.safe_stock_name(sid, sname),
                        "current_price": current_price,
                        "open": open_p,
                        "high": high_p,
                        "low": low_p,
                        "yesterday_close": yesterday_close,
                        "volume": vol_sheets,
                        "pct_change": pct_change,
                        "update_time": item.get("t", ""),
                        "is_realtime": True
                    }
            except Exception as e:
                print(f"⚠️ 盤中報價抓取異常 ({chunk[0]}...): {e}")

        return results

    # --------------------------------------------------------------------------
    # 4. 歷史與盤中實時動態無縫拼接（K線量化決策核心）
    # --------------------------------------------------------------------------
    def get_combined_history(self, stock_id: str, days: int = 120, include_today_realtime: bool = True) -> pd.DataFrame:
        """
        取得個股歷史日 K 資料，並於盤中自動無縫拼接今日即時價量
        :param stock_id: 股票代號
        :param days: 抓取天數 (預設 120 天，足夠計算 60MA/Hi120 等量化指標)
        :param include_today_realtime: 是否在開盤期間拼接今日實時行情
        :return: 包含完整指標欄位的 Pandas DataFrame
        """
        conn = self.get_db_connection()
        query = """
        SELECT date, stock_id, stock_name, market, open, high, low, close, volume, turnover_k, pct_change, avg_price, foreign_net, trust_net, dealer_net
        FROM daily_quotes 
        WHERE stock_id = ? 
        ORDER BY date DESC 
        LIMIT ?;
        """
        df = pd.read_sql_query(query, conn, params=(stock_id, days))
        conn.close()

        if df.empty:
            return pd.DataFrame()

        # 依照日期由舊至新排序
        df = df.sort_values("date").reset_index(drop=True)

        # 判斷是否需要拼接今日盤中數據
        if include_today_realtime:
            from universe import prefer_display_stock_name

            now = taipei_now()
            today_str = now.strftime("%Y%m%d")
            latest_db_date = str(df["date"].iloc[-1])

            # 若資料庫最新日期小於今天（代表今天尚未收盤增量入庫）
            if latest_db_date < today_str:
                now_time = now.time()
                # 僅在台股盤中或收盤前段 (09:00 ~ 15:30) 進行拼接
                is_trading_hour = (now_time >= datetime.strptime("09:00", "%H:%M").time()) and \
                                  (now_time <= datetime.strptime("15:30", "%H:%M").time())

                if is_trading_hour:
                    rt_map = self.get_realtime_quotes([stock_id])
                    if stock_id in rt_map and rt_map[stock_id]["current_price"] > 0:
                        rt = rt_map[stock_id]
                        today_row = {
                            "date": today_str,
                            "stock_id": stock_id,
                            "stock_name": prefer_display_stock_name(
                                df["stock_name"].iloc[-1],
                                rt.get("stock_name"),
                                stock_id,
                            ),
                            "market": df["market"].iloc[-1],
                            "open": rt["open"],
                            "high": rt["high"],
                            "low": rt["low"],
                            "close": rt["current_price"],
                            "volume": rt["volume"],
                            "turnover_k": round(rt["volume"] * rt["current_price"], 2), # 盤中估算千元額
                            "pct_change": rt["pct_change"],
                            "avg_price": rt["current_price"],
                            "foreign_net": 0,
                            "trust_net": 0,
                            "dealer_net": 0
                        }
                        df = pd.concat([df, pd.DataFrame([today_row])], ignore_index=True)

        return df

    # --------------------------------------------------------------------------
    # 5. 三層智慧漏斗：開盤前「暴風眼 150 檔候選池」快篩
    # --------------------------------------------------------------------------
    def get_storm_eye_candidates(self, 
                                 lookback_days: int = 20, 
                                 min_avg_volume: int = 1000, 
                                 min_avg_turnover_k: float = 30000.0,
                                 pool_limit: int = 150) -> list:
        """
        第一層智慧漏斗：篩選過去 20 日具備高動能與充沛流動性的「暴風眼候選池」
        :param lookback_days: 評估天數 (預設 20 日)
        :param min_avg_volume: 日均量門檻 (預設 1,000 張)
        :param min_avg_turnover_k: 日均額門檻 (預設 30,000 千元 = 3,000 萬)
        :param pool_limit: 候選池容量上限 (預設 150 檔)
        :return: 候選標的 stock_id 清單
        """
        conn = self.get_db_connection()
        query = f"""
        WITH recent_dates AS (
            SELECT DISTINCT date FROM daily_quotes ORDER BY date DESC LIMIT {lookback_days}
        ),
        pool_stats AS (
            SELECT 
                stock_id,
                stock_name,
                market,
                AVG(volume) as avg_vol,
                AVG(turnover_k) as avg_turnover,
                MAX(close) as max_c,
                AVG(close) as avg_c
            FROM daily_quotes
            WHERE date IN (SELECT date FROM recent_dates)
            GROUP BY stock_id
            HAVING AVG(volume) >= ? AND AVG(turnover_k) >= ?
        )
        SELECT stock_id, stock_name, market, avg_vol, avg_turnover
        FROM pool_stats
        ORDER BY avg_turnover DESC
        LIMIT ?;
        """
        df = pd.read_sql_query(query, conn, params=(min_avg_volume, min_avg_turnover_k, pool_limit))
        conn.close()

        if df.empty:
            return []

        candidates = df["stock_id"].tolist()
        return candidates

    def _get_json_retry(self, url: str, tries: int = 5):
        last = None
        for i in range(max(1, int(tries))):
            try:
                resp = self.session.get(url, timeout=60)
                if resp.status_code != 200:
                    last = f"HTTP {resp.status_code}"
                elif not resp.content:
                    last = "empty body"
                else:
                    return resp.json()
            except Exception as e:
                last = e
            time.sleep(1.25 * (i + 1))
        print(f"⚠️ JSON 抓取失敗 {url.split('?')[0]}：{last}")
        return None

    def _parse_tpex_payload(self, payload, target_date: str) -> list:
        """把櫃買 JSON 收成現股／KY／ETF 列。欄名去空白（官方常寫『收盤 』）。"""
        if not payload:
            return []
        raw_rows, fields = [], []
        if isinstance(payload, dict):
            raw_rows = payload.get("aaData") or []
            if not raw_rows:
                best = None
                for tb in payload.get("tables") or []:
                    title = str(tb.get("title") or "")
                    rows = tb.get("data") or []
                    if not rows or "管理" in title:
                        continue
                    score = len(rows)
                    if "不含定價" in title or "不含權證" in title:
                        score += 20000
                    elif "上櫃股票每日收盤" in title:
                        score += 15000
                    elif "上櫃" in title or "收盤" in title:
                        score += 5000
                    # 上櫃股票行情常把權證全塞進來（上萬列），不要當成最佳表
                    if len(rows) > 4000:
                        score -= 8000
                    if best is None or score > best[0]:
                        best = (score, rows, tb.get("fields") or [])
                if best:
                    raw_rows, fields = best[1], best[2]
        if not raw_rows:
            return []
        fields = [str(n).replace("\u3000", " ").strip() for n in fields]
        idx = {n: i for i, n in enumerate(fields)}

        def col(row, name, fallback_i):
            i = idx.get(name)
            if i is None:
                i = fallback_i
            if i is None or i >= len(row):
                return 0
            return row[i]

        out = []
        for r in raw_rows:
            if not r or len(r) < 7:
                continue
            sid = str(col(r, "代號", 0)).strip()
            sname = self.safe_stock_name(sid, str(col(r, "名稱", 1)).strip())
            if not self.is_valid_target(sid, sname):
                continue
            close_p = self.clean_num(col(r, "收盤", 2), True)
            diff = self.clean_num(col(r, "漲跌", 3), True)
            open_p = self.clean_num(col(r, "開盤", 4), True)
            high_p = self.clean_num(col(r, "最高", 5), True)
            low_p = self.clean_num(col(r, "最低", 6), True)
            has_avg_col = "均價" in idx
            avg_p = self.clean_num(col(r, "均價", None), True) if has_avg_col else 0.0
            volume_shares = self.clean_num(col(r, "成交股數", 7), False)
            turnover_ntd = self.clean_num(col(r, "成交金額(元)", 8), True)
            if turnover_ntd <= 0:
                turnover_ntd = self.clean_num(col(r, "成交金額", 8), True)
            if close_p <= 0:
                # 官方 ---- 沒有收盤。最後買／賣價不是收盤，不准寫成已知價。
                continue
            ref_p = close_p - diff if close_p > 0 else 0.0
            pct = round((diff / ref_p * 100.0), 2) if ref_p > 0 else 0.0
            avg_p = self.coerce_avg_price(
                avg_p, close_p, low_p, high_p, volume_shares, turnover_ntd
            )
            out.append({
                "date": target_date, "stock_id": sid, "stock_name": sname,
                "market": "TWO", "open": open_p, "high": high_p, "low": low_p, "close": close_p,
                "volume": int(volume_shares // 1000),
                "turnover_k": round(turnover_ntd / 1000.0, 2),
                "pct_change": pct, "avg_price": avg_p,
            })
        return out

    def _tpex_date_status(self, payload, target_date: str) -> str:
        """ok＝日期對得上；empty 尚未判；mismatch＝官方回了別天（假日常誤回最新日）。"""
        if not isinstance(payload, dict):
            return "unknown"
        raw = str(payload.get("date") or "")
        digits = "".join(ch for ch in raw if ch.isdigit())
        if len(digits) == 8:
            return "ok" if digits == target_date else "mismatch"
        if len(digits) >= 16:
            a, b = digits[:8], digits[8:16]
            if a <= target_date <= b:
                return "ok"
            return "mismatch"
        return "unknown"

    def _fetch_tpex_daily(self, target_date: str) -> list:
        """櫃買收盤。優先「不含定價／權證」官方表（wn1430），再退回 dailyQuotes。"""
        target_date = str(target_date or "").replace("-", "")[:8]
        yyyy, mm, dd = target_date[:4], target_date[4:6], target_date[6:]
        roc = f"{int(yyyy) - 1911}/{mm}/{dd}"
        urls = [
            # 上櫃股票每日收盤行情(不含定價)，產業=所有證券(不含權證、牛熊證) — 與櫃買官網同一頁
            f"https://www.tpex.org.tw/web/stock/aftertrading/otc_quotes_no1430/stk_wn1430_result.php?l=zh-tw&d={roc}&o=json&se=EW",
            f"https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date={yyyy}/{mm}/{dd}&id=&response=json",
            f"https://www.tpex.org.tw/web/stock/aftertrading/daily_close_quotes/stk_quote_result.php?l=zh-tw&d={roc}&o=json",
        ]
        best_map = {}
        matched_empty = False
        for i, url in enumerate(urls):
            payload = self._get_json_retry(url, tries=5)
            if not payload:
                continue
            st = self._tpex_date_status(payload, target_date)
            if st == "mismatch":
                print(f"⚠️ 櫃買回了別天（要 {target_date} 得到 {payload.get('date')}），略過 {url.split('?')[0]}")
                continue
            parsed = self._parse_tpex_payload(payload, target_date)
            if st == "ok" and not parsed:
                if not best_map:
                    matched_empty = True
                    break
                continue
            for row in parsed:
                best_map.setdefault(row["stock_id"], row)
            # wn1430 已齊就不要再打 dailyQuotes（歷史日常斷線，且會拖慢回補）
            if len(best_map) >= 400:
                break
        best = list(best_map.values())
        if matched_empty and len(best) < 400:
            self._tpex_status = "empty"
            return []
        if len(best) >= 400:
            self._tpex_status = "ok"
        elif not best:
            self._tpex_status = "empty"
        else:
            self._tpex_status = "thin"
        return best

    def _parse_twse_close_rows(self, raw_rows, target_date: str) -> tuple:
        """MI_INDEX 收盤表 → (行情列, 無 OHLC 停市列)。漲停鎖死／薄量單價也要留下。"""
        records = []
        halts = []
        for r in raw_rows or []:
            if len(r) < 11:
                continue
            sid, sname, vol_raw, _tx_cnt, turnover_raw, open_raw, high_raw, low_raw, close_raw, sign_raw, diff_raw = r[:11]
            sname = self.safe_stock_name(sid, sname)
            if not self.is_valid_target(sid, sname):
                continue
            volume_shares = self.clean_num(vol_raw, is_float=False)
            turnover_ntd = self.clean_num(turnover_raw, is_float=True)
            open_p = self.clean_num(open_raw, is_float=True)
            high_p = self.clean_num(high_raw, is_float=True)
            low_p = self.clean_num(low_raw, is_float=True)
            close_p = self.clean_num(close_raw, is_float=True)
            diff = self.clean_num(diff_raw, is_float=True)
            if "-" in str(sign_raw) or "跌" in str(sign_raw):
                diff = -abs(diff)
            elif "+" in str(sign_raw) or "漲" in str(sign_raw):
                diff = abs(diff)
            if close_p <= 0:
                # 官方 -- 沒有收盤。不准用昨收冒充今天。
                halts.append(
                    (
                        str(sid).strip(),
                        str(sname).strip(),
                        int(volume_shares // 1000),
                    )
                )
                continue
            ref_p = close_p - diff if close_p > 0 else 0.0
            pct = round((diff / ref_p * 100.0), 2) if ref_p > 0 else 0.0
            avg_p = round(turnover_ntd / volume_shares, 2) if volume_shares > 0 else close_p
            records.append({
                "date": target_date, "stock_id": str(sid).strip(), "stock_name": str(sname).strip(),
                "market": "TW", "open": open_p, "high": high_p, "low": low_p, "close": close_p,
                "volume": int(volume_shares // 1000), "turnover_k": round(turnover_ntd / 1000.0, 2),
                "pct_change": pct, "avg_price": avg_p,
            })
        return records, halts

    def _fill_tw_halts(self, records: list, halts: list, target_date: str) -> list:
        """官方 -- 沒有收盤。不准用昨收冒充今天已知價。"""
        del target_date
        if halts:
            print(f"⚠️ 略過 {len(halts)} 檔上市無官方收盤，不上庫")
        return records

    def _is_equity_id(self, stock_id: str, stock_name: str = "") -> bool:
        sid = str(stock_id or "").strip()
        name = str(stock_name or "")
        try:
            from universe import classify_target

            kind, ok = classify_target(sid, name)
            return bool(ok) and kind in ("STOCK", "KY")
        except Exception:
            return len(sid) == 4 and sid.isdigit()

    def _equity_ids_on_date(self, yyyymmdd: str) -> set:
        ds = str(yyyymmdd or "").replace("-", "")[:8]
        conn = self.get_db_connection()
        try:
            has_uni = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_universe'"
            ).fetchone()
            if has_uni:
                rows = conn.execute(
                    """
                    SELECT q.stock_id, COALESCE(u.stock_name, q.stock_name), COALESCE(u.asset_type, '')
                    FROM daily_quotes q
                    LEFT JOIN stock_universe u ON u.stock_id = q.stock_id
                    WHERE replace(q.date,'-','')=?
                    """,
                    (ds,),
                ).fetchall()
                ids = set()
                for sid, name, asset in rows:
                    if str(asset or "").upper() in ("STOCK", "KY") or self._is_equity_id(sid, name):
                        ids.add(str(sid).strip())
                return ids
            rows = conn.execute(
                "SELECT stock_id, stock_name FROM daily_quotes WHERE replace(date,'-','')=?",
                (ds,),
            ).fetchall()
            return {str(sid).strip() for sid, name in rows if self._is_equity_id(sid, name)}
        finally:
            conn.close()

    def _list_missing_equities(self, yyyymmdd: str, ref_date: str) -> list:
        """完整日裡有、這天沒有的現股／KY（1470 薄量、2454 漲停鎖死這類）。"""
        want = self._equity_ids_on_date(ref_date)
        have = self._equity_ids_on_date(yyyymmdd)
        return sorted(want - have)

    def _upsert_quote_dicts(self, records: list) -> int:
        if not records:
            return 0
        records = self._guard_quote_pct(records)
        fetched_at = taipei_now().replace(tzinfo=None).isoformat(timespec="seconds")
        rows = []
        for q in records:
            rows.append((
                q["date"], q["stock_id"], q.get("stock_name") or "", q.get("market") or "TW",
                q["open"], q["high"], q["low"], q["close"],
                int(q.get("volume") or 0), float(q.get("turnover_k") or 0),
                float(q.get("pct_change") or 0), float(q.get("avg_price") or q["close"]),
                int(q.get("foreign_net") or 0), int(q.get("trust_net") or 0), int(q.get("dealer_net") or 0),
                str(q.get("source") or "patch_missing"), fetched_at,
            ))
        try:
            from quote_integrity import filter_trusted_quote_tuples

            rows, dropped = filter_trusted_quote_tuples(rows)
            if dropped:
                print(f"⚠️ 補列略過 {dropped} 筆無官方開高低收")
        except Exception:
            return 0
        if not rows:
            return 0
        conn = self.get_db_connection()
        cur = conn.cursor()
        cur.executemany(
            """
            INSERT INTO daily_quotes
            (date, stock_id, stock_name, market, open, high, low, close, volume, turnover_k, pct_change, avg_price, foreign_net, trust_net, dealer_net, source, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(date, stock_id) DO UPDATE SET
                stock_name=excluded.stock_name,
                market=excluded.market,
                open=excluded.open,
                high=excluded.high,
                low=excluded.low,
                close=excluded.close,
                volume=excluded.volume,
                turnover_k=excluded.turnover_k,
                pct_change=excluded.pct_change,
                avg_price=excluded.avg_price,
                source=excluded.source,
                fetched_at=excluded.fetched_at;
            """,
            rows,
        )
        conn.commit()
        conn.close()
        return len(rows)

    def _markets_for_ids(self, ref_date: str, ids: set) -> set:
        ds = str(ref_date or "").replace("-", "")[:8]
        if not ids:
            return set()
        conn = self.get_db_connection()
        qmarks = ",".join("?" * len(ids))
        rows = conn.execute(
            f"""
            SELECT stock_id, market FROM daily_quotes
            WHERE replace(date,'-','')=? AND stock_id IN ({qmarks})
            """,
            [ds, *list(ids)],
        ).fetchall()
        out = set()
        seen = set()
        for sid, market in rows:
            seen.add(str(sid))
            m = str(market or "").upper()
            if m in ("TWO", "OTC", "ROCO"):
                out.add("TWO")
            else:
                out.add("TW")
        miss = [str(s) for s in ids if str(s) not in seen]
        if miss:
            mq = ",".join("?" * len(miss))
            try:
                uni = conn.execute(
                    f"SELECT stock_id, market_type FROM stock_universe WHERE stock_id IN ({mq})",
                    miss,
                ).fetchall()
            except Exception:
                uni = []
            for sid, market in uni:
                m = str(market or "").upper()
                if m in ("TWO", "OTC", "ROCO", "TPEX"):
                    out.add("TWO")
                else:
                    out.add("TW")
                seen.add(str(sid))
            still = [s for s in miss if s not in seen]
            if still:
                out.update({"TW", "TWO"})
        conn.close()
        if not out:
            out.update({"TW", "TWO"})
        return out

    def _upsert_named_quotes(self, target_date: str, want: set, ref_date: str = "") -> int:
        if not want:
            return 0
        sides = self._markets_for_ids(ref_date or target_date, want)
        tw_records = []
        if "TW" in sides:
            tw_url = (
                f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
                f"?date={target_date}&type=ALLBUT0999&response=json"
            )
            tw_halts = []
            try:
                resp = self.session.get(tw_url, timeout=40)
                if resp.status_code == 200:
                    data = resp.json()
                    raw_rows = []
                    for table in data.get("tables", []):
                        if "收盤行情" in table.get("title", ""):
                            raw_rows = table.get("data", [])
                            break
                    if not raw_rows and "data9" in data:
                        raw_rows = data["data9"]
                    parsed, tw_halts = self._parse_twse_close_rows(raw_rows, target_date)
                    tw_records = parsed
            except Exception as e:
                print(f"⚠️ 缺檔補列上市抓取異常 {target_date}：{e}")
            tw_records = self._fill_tw_halts(tw_records, tw_halts, target_date)
        two_records = []
        if "TWO" in sides:
            try:
                two_records = self._fetch_tpex_daily(target_date) or []
            except Exception as e:
                print(f"⚠️ 缺檔補列上櫃抓取異常 {target_date}：{e}")
        picked = []
        for q in list(tw_records) + list(two_records):
            if str(q.get("stock_id") or "").strip() in want:
                picked.append(q)
        n = self._upsert_quote_dicts(picked)
        if n:
            print(f"🩹 {target_date} 補齊缺檔 {n}：{sorted(want)[:12]}")
        return n

    def patch_missing_equity_quotes(self, lookback: int = 20) -> list:
        """完整日已齊時，仍把當天缺的現股／KY 從官方日報補上（不整日覆蓋）。"""
        try:
            from import_health import latest_complete_quote_date

            ref = latest_complete_quote_date(self.db_path)
        except Exception:
            ref = ""
        if not ref:
            conn = self.get_db_connection()
            row = conn.execute(
                "SELECT replace(date,'-','') FROM daily_quotes ORDER BY date DESC LIMIT 1"
            ).fetchone()
            conn.close()
            ref = str(row[0]) if row else ""
        if not ref:
            return []
        conn = self.get_db_connection()
        dates = [
            str(r[0]).replace("-", "")[:8]
            for r in conn.execute(
                """
                SELECT replace(date,'-','') AS d FROM daily_quotes
                GROUP BY d ORDER BY d DESC LIMIT ?
                """,
                (max(3, int(lookback or 20)),),
            )
        ]
        conn.close()
        dates = [d for d in dates if len(d) == 8]
        patched = []
        for ds in sorted(dates):
            if ds == ref:
                continue
            missing = self._list_missing_equities(ds, ref)
            if not missing:
                continue
            n = self._upsert_named_quotes(ds, set(missing), ref_date=ref)
            if n:
                patched.append({"date": ds, "n": n, "ids": missing[:12]})
            time.sleep(0.25)
        return patched

    # --------------------------------------------------------------------------
    # 6. 每日 16:30 增量更新閉環（自動排程調用）
    # --------------------------------------------------------------------------
    def update_daily_market_data(
        self,
        target_date: str = None,
        *,
        skip_chips: bool = False,
        skip_repair: bool = False,
    ) -> int:
        """
        每日盤後抓取當日上市櫃 2,358 檔行情與三大法人買賣超，並以切片解包寫入 SQLite
        :param target_date: 指定日期 YYYYMMDD，若無則預設今天
        :param skip_chips: 歷史回補只要 OHLC 時略過三大法人
        :param skip_repair: 略過寫庫後全表均價掃描（歷史日會掃到現況列）
        :return: 成功寫入筆數
        """
        if not target_date:
            try:
                from config import taipei_today_str
                target_date = taipei_today_str()
            except Exception:
                target_date = taipei_now().strftime("%Y%m%d")

        print(f"🔄 啟動 {target_date} 盤後增量更新流程...")

        # 1. 抓取上市行情 (TWSE MI_INDEX)
        tw_records = []
        tw_halts = []
        tw_status = "error"
        tw_url = f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={target_date}&type=ALLBUT0999&response=json"
        try:
            resp = self.session.get(tw_url, timeout=40)
            if resp.status_code == 200:
                data = resp.json()
                stat = str(data.get("stat") or "")
                if "沒有符合" in stat or "很抱歉" in stat:
                    tw_status = "empty"
                else:
                    tw_status = "ok"
                raw_rows = []
                for table in data.get("tables", []):
                    if "收盤行情" in table.get("title", ""):
                        raw_rows = table.get("data", [])
                        break
                if not raw_rows and "data9" in data:
                    raw_rows = data["data9"]
                elif not raw_rows and "data8" in data:
                    raw_rows = data["data8"]

                parsed, tw_halts = self._parse_twse_close_rows(raw_rows, target_date)
                tw_records.extend(parsed)
        except Exception as e:
            print(f"⚠️ 上市增量抓取異常：{e}")

        tw_records = self._fill_tw_halts(tw_records, tw_halts, target_date)

        two_records = self._fetch_tpex_daily(target_date)
        tpex_status = getattr(self, "_tpex_status", "ok" if two_records else "empty")
        attempt = 0
        while tw_status == "ok" and len(tw_records) >= 800 and len(two_records) < 600 and attempt < 12:
            attempt += 1
            print(f"🔁 {target_date} 繼續補齊櫃買：本輪 {len(two_records)} 檔，第 {attempt} 次")
            time.sleep(1.2 * attempt)
            extra = self._fetch_tpex_daily(target_date)
            if len(extra) > len(two_records):
                two_records = extra
            tpex_status = getattr(self, "_tpex_status", "ok" if two_records else "empty")

        if tw_status == "empty" and tpex_status == "empty" and not tw_records and not two_records:
            conn = self.get_db_connection()
            cur = conn.cursor()
            cur.execute("DELETE FROM daily_quotes WHERE replace(date,'-','')=?", (target_date,))
            gone = cur.rowcount
            conn.commit()
            conn.close()
            if gone:
                print(f"📭 {target_date} 證交所與櫃買皆無收盤，已刪殘列 {gone}")
            else:
                print(f"📭 {target_date} 非交易日（兩邊官方都沒有行情）。")
            return 0

        existing_tw, existing_two, _existing_n = self._market_counts_for_date(target_date)
        try:
            from import_health import should_commit_quote_fetch, sides_complete
        except Exception:
            should_commit_quote_fetch = None
            sides_complete = None
        new_tw, new_two = len(tw_records), len(two_records)
        commit_ok = True
        if should_commit_quote_fetch is not None:
            commit_ok = should_commit_quote_fetch(
                existing_tw=existing_tw,
                existing_two=existing_two,
                new_tw=new_tw,
                new_two=new_two,
            )
        elif new_tw >= 800 and new_two < 600:
            commit_ok = False
        if not commit_ok:
            try:
                from config import fuse_end_date
                cap = fuse_end_date()
            except Exception:
                cap = target_date
            complete_existing = False
            if sides_complete is not None:
                complete_existing = sides_complete(existing_tw, existing_two)
            else:
                complete_existing = existing_tw >= 800 and existing_two >= 600
            if target_date > cap and (existing_tw or existing_two) and not complete_existing:
                conn = self.get_db_connection()
                cur = conn.cursor()
                cur.execute("DELETE FROM daily_quotes WHERE replace(date,'-','')=?", (target_date,))
                gone = cur.rowcount
                conn.commit()
                conn.close()
                print(
                    f"⏰ {target_date} 未到台灣 16:30（證交所 13:30／盤後 14:30、櫃買 15:00），"
                    f"先補已收盤交易日；本輪上市 {new_tw} 上櫃 {new_two}，撤回 {gone} 列"
                )
            else:
                print(
                    f"🔁 {target_date} 繼續補齊：本輪上市 {new_tw} 上櫃 {new_two}"
                    f"（庫內上市 {existing_tw} 上櫃 {existing_two}）"
                )
            return 0

        # 三大法人（欄位對齊 chips.py，避免舊 T86 錯欄）
        tw_t86 = {}
        two_t86 = {}
        if not skip_chips:
            try:
                from chips import fetch_chips_for_date
                merged = fetch_chips_for_date(self.session, target_date)
                tw_t86 = merged
                two_t86 = merged
            except Exception as e:
                print(f"❌ 法人籌碼未達全市場，行情仍寫入、籌碼不算成功：{e}")

        # 4. 組合並寫入資料庫（末兩欄是溯源，出現可疑數字時要查得出哪來的）
        fetched_at = taipei_now().replace(tzinfo=None).isoformat(timespec="seconds")
        tw_records = self._guard_quote_pct(tw_records)
        two_records = self._guard_quote_pct(two_records)
        all_records = []
        for q in tw_records:
            inst = tw_t86.get(q["stock_id"], {"foreign_net": 0, "trust_net": 0, "dealer_net": 0})
            all_records.append((
                q["date"], q["stock_id"], q["stock_name"], q["market"],
                q["open"], q["high"], q["low"], q["close"],
                q["volume"], q["turnover_k"], q["pct_change"], q["avg_price"],
                inst["foreign_net"], inst["trust_net"], inst["dealer_net"],
                "twse", fetched_at,
            ))

        for q in two_records:
            inst = two_t86.get(q["stock_id"], {"foreign_net": 0, "trust_net": 0, "dealer_net": 0})
            all_records.append((
                q["date"], q["stock_id"], q["stock_name"], q["market"],
                q["open"], q["high"], q["low"], q["close"],
                q["volume"], q["turnover_k"], q["pct_change"], q["avg_price"],
                inst["foreign_net"], inst["trust_net"], inst["dealer_net"],
                "tpex", fetched_at,
            ))

        if all_records:
            raw_n = len(all_records)
            try:
                from quote_integrity import filter_trusted_quote_tuples

                all_records, dropped = filter_trusted_quote_tuples(all_records)
                if dropped:
                    print(f"⚠️ {target_date} 略過 {dropped} 筆不可信 OHLC（平盤假K／欄位異常）")
                if raw_n >= 500 and not all_records:
                    print(
                        f"❌ {target_date} 過濾後 0/{raw_n} 筆可寫庫——疑似欄位索引或過濾邏輯異常，本輪不寫入"
                    )
                    return 0
            except Exception as e:
                print(f"⚠️ {target_date} 行情完整性過濾失敗，本輪不寫庫：{e}")
                return 0
        if all_records:
            conn = self.get_db_connection()
            cursor = conn.cursor()
            cursor.executemany("""
            INSERT INTO daily_quotes
            (date, stock_id, stock_name, market, open, high, low, close, volume, turnover_k, pct_change, avg_price, foreign_net, trust_net, dealer_net, source, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(date, stock_id) DO UPDATE SET
                stock_name=excluded.stock_name,
                market=excluded.market,
                open=excluded.open,
                high=excluded.high,
                low=excluded.low,
                close=excluded.close,
                volume=excluded.volume,
                turnover_k=excluded.turnover_k,
                pct_change=excluded.pct_change,
                avg_price=excluded.avg_price,
                foreign_net=CASE WHEN excluded.foreign_net=0 AND daily_quotes.foreign_net!=0
                    THEN daily_quotes.foreign_net ELSE excluded.foreign_net END,
                trust_net=CASE WHEN excluded.trust_net=0 AND daily_quotes.trust_net!=0
                    THEN daily_quotes.trust_net ELSE excluded.trust_net END,
                dealer_net=CASE WHEN excluded.dealer_net=0 AND daily_quotes.dealer_net!=0
                    THEN daily_quotes.dealer_net ELSE excluded.dealer_net END,
                source=excluded.source,
                fetched_at=excluded.fetched_at;
            """, all_records)
            conn.commit()
            if not skip_chips and tw_t86:
                try:
                    from chips import upsert_daily_inst_detail

                    upsert_daily_inst_detail(conn, target_date, tw_t86)
                    conn.commit()
                except Exception as e:
                    print(f"⚠️ {target_date} 法人買賣明細入庫失敗，日K已寫入：{e}")
            conn.close()
            print(f"✅ {target_date} 增量更新成功：寫入 {len(all_records)} 筆 (上市: {len(tw_records)}, 上櫃: {len(two_records)})")
            if not skip_repair:
                try:
                    from quote_integrity import ensure_quote_integrity

                    scrub = ensure_quote_integrity(self.db_path)
                    if any(int(v or 0) for v in scrub.values()):
                        print(f"🧹 {target_date} 寫庫後清假：{scrub}")
                except Exception:
                    pass
                try:
                    from import_health import audit_import
                    health = audit_import(self.db_path, target_date)
                    if health.get("problems"):
                        print(f"⚠️ 匯入檢查 {target_date}：{health['problems']} tw={health['tw']} two={health['two']} chips={health['chips_nonzero']}")
                    else:
                        print(f"匯入檢查 OK {target_date} 上市{health['tw']} 上櫃{health['two']} 法人非0 {health['chips_nonzero']}")
                except Exception:
                    pass
                try:
                    rep = self.repair_bad_avg_prices(since=target_date)
                    if int(rep.get("fixed") or 0):
                        print(f"🔧 均價修復 {rep['fixed']} 筆")
                except Exception as e:
                    print(f"⚠️ 均價修復略過：{e}")
            return len(all_records)
        else:
            print(f"⚠️ {target_date} 非交易日或尚無行情資料。")
            return 0

    def _market_counts_for_date(self, target_date: str) -> tuple:
        try:
            from import_health import count_markets
            return count_markets(self.db_path, target_date)
        except Exception:
            conn = self.get_db_connection()
            cur = conn.cursor()
            row = cur.execute(
                """
                SELECT
                    SUM(CASE WHEN market IN ('TW','TSE') THEN 1 ELSE 0 END),
                    SUM(CASE WHEN market IN ('TWO','OTC','ROCO') THEN 1 ELSE 0 END),
                    COUNT(*)
                FROM daily_quotes WHERE replace(date,'-','')=?
                """,
                (str(target_date).replace("-", "")[:8],),
            ).fetchone()
            conn.close()
            return int(row[0] or 0), int(row[1] or 0), int(row[2] or 0)

    def _prev_closes_for_date(self, target_date: str) -> dict:
        """上一交易日收盤，供無量日補列。沒有官方昨收就不補。"""
        ymd = str(target_date or "").replace("-", "")[:8]
        if len(ymd) != 8:
            return {}
        conn = self.get_db_connection()
        try:
            prev = conn.execute(
                """
                SELECT MAX(replace(date,'-','')) FROM daily_quotes
                WHERE replace(date,'-','') < ?
                """,
                (ymd,),
            ).fetchone()
            prev_d = str(prev[0] or "") if prev else ""
            if len(prev_d) != 8:
                return {}
            return {
                str(sid): float(close or 0)
                for sid, close in conn.execute(
                    """
                    SELECT stock_id, close FROM daily_quotes
                    WHERE replace(date,'-','')=? AND close > 0
                    """,
                    (prev_d,),
                )
            }
        finally:
            conn.close()

    def fill_missing_market_days(self, end_date: str = None, max_days: int = 15) -> dict:
        """從資料庫最新交易日的隔天補到「可融合收盤」當日（假日自動略過）。"""
        try:
            from config import fuse_end_date
            cap = fuse_end_date()
        except Exception:
            cap = taipei_now().strftime("%Y%m%d")
        end_date = str(end_date or cap).replace("-", "")[:8]
        if end_date > cap:
            print(f"⏰ 未到台灣 16:30，先補到 {cap}（{end_date} 等櫃買收盤後再抓）")
            end_date = cap
        conn = self.get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT MAX(date) FROM daily_quotes;")
        row = cur.fetchone()
        conn.close()
        latest = str(row[0]).replace("-", "") if row and row[0] else ""
        filled, skipped = [], []
        if not latest:
            n = self.update_daily_market_data(end_date)
            return {"from": "", "to": end_date, "filled": [end_date] if n else [], "skipped": []}
        start = datetime.strptime(latest, "%Y%m%d") + timedelta(days=1)
        end = datetime.strptime(end_date, "%Y%m%d")
        if start > end:
            thin = self._refill_thin_days(end_date, lookback=25, min_rows=1500)
            holes = self.refill_coverage_holes(lookback=25)
            missing = self.patch_missing_equity_quotes(lookback=20)
            paired = self.sync_paired_markets()
            cal = self._fill_missing_weekdays(end_date, lookback=40, min_rows=1500)
            filled = list(thin)
            for ds in holes:
                if ds not in filled:
                    filled.append(ds)
            for ds in cal:
                if ds not in filled:
                    filled.append(ds)
            return {
                "from": latest, "to": end_date, "filled": filled, "skipped": [],
                "note": "已是最新", "refilled_thin": thin, "coverage_holes": holes,
                "missing_equities": missing,
                "calendar_gaps": cal,
                "paired": paired,
            }
        days = 0
        d = start
        while d <= end and days < max_days:
            ds = d.strftime("%Y%m%d")
            days += 1
            if d.weekday() >= 5:
                skipped.append(ds)
                d += timedelta(days=1)
                continue
            n = int(self.update_daily_market_data(ds) or 0)
            if n > 50:
                filled.append(ds)
            else:
                skipped.append(ds)
            time.sleep(0.35)
            d += timedelta(days=1)
        thin = self._refill_thin_days(end_date, lookback=25, min_rows=1500)
        for ds in thin:
            if ds not in filled:
                filled.append(ds)
        holes = self.refill_coverage_holes(lookback=25)
        for ds in holes:
            if ds not in filled:
                filled.append(ds)
        cal = self._fill_missing_weekdays(end_date, lookback=40, min_rows=1500)
        for ds in cal:
            if ds not in filled:
                filled.append(ds)
        missing = self.patch_missing_equity_quotes(lookback=20)
        paired = self.sync_paired_markets()
        return {
            "from": latest,
            "to": end_date,
            "filled": filled,
            "skipped": skipped,
            "refilled_thin": thin,
            "coverage_holes": holes,
            "missing_equities": missing,
            "calendar_gaps": cal,
            "paired": paired,
        }

    def _quote_rows_on_date(self, yyyymmdd: str) -> int:
        ds = str(yyyymmdd or "").replace("-", "")[:8]
        if len(ds) != 8:
            return 0
        conn = self.get_db_connection()
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM daily_quotes WHERE replace(date,'-','')=?",
                (ds,),
            ).fetchone()
            return int(row[0] or 0) if row else 0
        finally:
            conn.close()

    def fill_historical_market_days(
        self,
        start_date: str = BIAOKE_QUOTE_BACKFILL_START,
        end_date: str = None,
        max_days: int = 40,
        sleep_s: float = 0.85,
        min_rows: int = 1500,
        skip_chips: bool = True,
        max_scan_days: int = None,
        max_empty_fetches: int = None,
    ) -> dict:
        """從發文起始把官方上市櫃日K往回補。已齊的交易日不重抓，假日略過。不 commit db。

        max_days＝有效回補交易日預算：只有成功寫入（>50 列）才遞減。
        週末預先跳過、國定假／官方整日 0 列不扣預算。曆日掃描與連續空抓有安全上限。
        """
        start_date = str(start_date or BIAOKE_QUOTE_BACKFILL_START).replace("-", "")[:8]
        try:
            from config import fuse_end_date

            cap = str(fuse_end_date() or "").replace("-", "")[:8]
        except Exception:
            cap = taipei_now().strftime("%Y%m%d")
        if len(cap) != 8:
            cap = taipei_now().strftime("%Y%m%d")
        end_date = str(end_date or cap).replace("-", "")[:8]
        if end_date > cap:
            end_date = cap
        empty = {
            "from": start_date,
            "to": end_date,
            "filled": [],
            "skipped": [],
            "already": [],
            "pending": 0,
            "fetched": 0,
            "budget_used": 0,
            "scanned": 0,
            "stopped": "",
        }
        if len(start_date) != 8 or len(end_date) != 8:
            empty["note"] = "日期無效"
            return empty
        if start_date > end_date:
            empty["note"] = "已齊或無需回補"
            return empty
        filled, skipped, already = [], [], []
        fetched = 0
        budget = max(1, int(max_days))
        budget_used = 0
        scanned = 0
        empty_streak = 0
        stopped = ""
        scan_cap = max(
            1,
            int(
                max_scan_days
                if max_scan_days is not None
                else HISTORICAL_BACKFILL_MAX_SCAN_DAYS
            ),
        )
        empty_cap = max(
            1,
            int(
                max_empty_fetches
                if max_empty_fetches is not None
                else HISTORICAL_BACKFILL_MAX_EMPTY_FETCHES
            ),
        )
        d = datetime.strptime(start_date, "%Y%m%d")
        end = datetime.strptime(end_date, "%Y%m%d")
        while d <= end:
            if scanned >= scan_cap:
                stopped = "scan_cap"
                break
            if budget_used >= budget:
                stopped = "budget"
                break
            scanned += 1
            ds = d.strftime("%Y%m%d")
            if d.weekday() >= 5:
                skipped.append(ds)
                d += timedelta(days=1)
                continue
            have = self._quote_rows_on_date(ds)
            if have >= int(min_rows):
                already.append(ds)
                empty_streak = 0
                d += timedelta(days=1)
                continue
            fetched += 1
            try:
                n = int(
                    self.update_daily_market_data(
                        ds, skip_chips=bool(skip_chips), skip_repair=True
                    )
                    or 0
                )
            except Exception as e:
                print(f"⚠️ 歷史日K {ds} 抓取異常：{e}")
                n = 0
            if n > 50:
                filled.append(ds)
                budget_used += 1
                empty_streak = 0
            else:
                skipped.append(ds)
                empty_streak += 1
                if empty_streak >= empty_cap:
                    stopped = "empty_cap"
                    delay = max(0.0, float(sleep_s))
                    if delay:
                        time.sleep(delay)
                    d += timedelta(days=1)
                    break
            delay = max(0.0, float(sleep_s))
            if delay:
                time.sleep(delay)
            d += timedelta(days=1)
        pending = 0
        if d <= end:
            conn = self.get_db_connection()
            try:
                have = {
                    str(r[0]).replace("-", "")[:8]
                    for r in conn.execute(
                        """
                        SELECT replace(date,'-','') FROM daily_quotes
                        WHERE replace(date,'-','') >= ? AND replace(date,'-','') <= ?
                        GROUP BY replace(date,'-','')
                        HAVING COUNT(*) >= ?
                        """,
                        (d.strftime("%Y%m%d"), end_date, int(min_rows)),
                    )
                }
            finally:
                conn.close()
            walk = d
            while walk <= end:
                if walk.weekday() < 5 and walk.strftime("%Y%m%d") not in have:
                    pending += 1
                walk += timedelta(days=1)
        print(
            f"📦 歷史日K {start_date}→{end_date} 本輪補 {len(filled)} 日"
            f" 已齊 {len(already)} 略過 {len(skipped)} 尚餘約 {pending} 個交易日"
            f" scanned={scanned} stopped={stopped or 'done'}"
        )
        return {
            "from": start_date,
            "to": end_date,
            "filled": filled,
            "skipped": skipped,
            "already": already,
            "pending": pending,
            "fetched": fetched,
            "budget_used": budget_used,
            "scanned": scanned,
            "stopped": stopped,
        }

    def sync_paired_markets(self, min_tw: int = 800, min_two: int = 600) -> list:
        """上市有開盤的日子，上櫃一定要同一天進庫；缺邊就整日重抓。"""
        try:
            from import_health import list_coverage_issues
            issues = list_coverage_issues(self.db_path, min_tw=min_tw, min_two=min_two)
        except Exception as e:
            print(f"⚠️ 開盤日配對檢查失敗：{e}")
            return []
        filled = []
        for item in issues:
            ds = item.get("date")
            if not ds:
                continue
            print(f"🔁 開盤日缺邊 {ds}：{item.get('problems')}")
            got = int(self.update_daily_market_data(ds) or 0)
            if got > 50:
                filled.append(ds)
            time.sleep(0.4)
        return filled

    def _list_missing_weekday_dates(self, end_date: str, lookback: int = 40, min_rows: int = 1500) -> list:
        """平日整日沒列或檔數過少。最新日已在也不准跳過中間洞（9/24 有、9/22 沒有）。"""
        end_date = str(end_date or "").replace("-", "")[:8]
        if len(end_date) != 8 or not end_date.isdigit():
            return []
        try:
            cur = datetime.strptime(end_date, "%Y%m%d")
        except ValueError:
            return []
        want: list = []
        lim = max(3, int(lookback))
        while len(want) < lim:
            if cur.weekday() < 5:
                want.append(cur.strftime("%Y%m%d"))
            cur -= timedelta(days=1)
            if cur.year < 2020:
                break
        want.reverse()
        conn = self.get_db_connection()
        try:
            rows = conn.execute(
                """
                SELECT replace(date,'-','') AS d, COUNT(*) AS n
                FROM daily_quotes
                WHERE replace(date,'-','') >= ? AND replace(date,'-','') <= ?
                GROUP BY d
                """,
                (want[0], want[-1]),
            ).fetchall() if want else []
        finally:
            conn.close()
        have = {str(d): int(n or 0) for d, n in rows}
        return [d for d in want if have.get(d, 0) < int(min_rows)]

    def _fill_missing_weekdays(self, end_date: str, lookback: int = 40, min_rows: int = 1500) -> list:
        holes = self._list_missing_weekday_dates(end_date, lookback=lookback, min_rows=min_rows)
        filled = []
        for ds in holes:
            got = int(self.update_daily_market_data(ds) or 0)
            if got > 50:
                filled.append(ds)
            time.sleep(0.35)
        return filled

    def _refill_thin_days(self, end_date: str, lookback: int = 25, min_rows: int = 1500) -> list:
        """已有日期但檔數偏少、或上市／上櫃一邊缺，就整日重抓。開盤日兩邊都要有。"""
        end_date = str(end_date or "").replace("-", "")[:8]
        conn = self.get_db_connection()
        cur = conn.cursor()
        cur.execute(
            """
            SELECT replace(date,'-','') AS d,
                   COUNT(*) AS n,
                   SUM(CASE WHEN market IN ('TW','TSE') THEN 1 ELSE 0 END) AS tw,
                   SUM(CASE WHEN market IN ('TWO','OTC','ROCO') THEN 1 ELSE 0 END) AS two
            FROM daily_quotes
            WHERE replace(date,'-','') <= ?
            GROUP BY replace(date,'-','')
            ORDER BY d DESC
            LIMIT ?;
            """,
            (end_date, int(lookback) + 8),
        )
        rows = cur.fetchall()
        conn.close()
        filled = []
        for date, n, tw, two in rows:
            ds = str(date)
            try:
                wd = datetime.strptime(ds, "%Y%m%d").weekday()
            except Exception:
                continue
            if wd >= 5:
                continue
            thin = int(n or 0) < int(min_rows)
            unbalanced = (int(tw or 0) >= 800 and int(two or 0) < 600) or (
                int(two or 0) >= 600 and int(tw or 0) < 800
            )
            if not thin and not unbalanced:
                continue
            got = int(self.update_daily_market_data(ds) or 0)
            if got > 50:
                filled.append(ds)
            time.sleep(0.35)
        return filled

    def _list_coverage_hole_dates(self, lookback: int = 25) -> list:
        """最新日有現股／KY、更早也出現過，中間某日卻缺列。

        達輝-KY 9/2、9/3 這種薄量／無量日曾被濾掉，整日檔數仍過門檻，
        _refill_thin_days 不會重抓。
        """
        lookback = max(3, int(lookback or 25))
        conn = self.get_db_connection()
        try:
            dates = [
                str(r[0])
                for r in conn.execute(
                    """
                    SELECT replace(date,'-','') AS d
                    FROM daily_quotes
                    GROUP BY d
                    ORDER BY d DESC
                    LIMIT ?
                    """,
                    (lookback,),
                )
            ]
            dates = sorted(d for d in dates if len(d) == 8)
            if len(dates) < 3:
                return []
            oldest = dates[0]
            latest = dates[-1]
            by_date = {d: set() for d in dates}
            has_uni = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_universe'"
            ).fetchone()
            if has_uni:
                rows = conn.execute(
                    """
                    SELECT replace(q.date,'-','') AS d, q.stock_id
                    FROM daily_quotes q
                    JOIN stock_universe u ON u.stock_id = q.stock_id
                    WHERE replace(q.date,'-','') >= ?
                      AND u.asset_type IN ('STOCK', 'KY')
                    """,
                    (oldest,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT replace(date,'-','') AS d, stock_id
                    FROM daily_quotes
                    WHERE replace(date,'-','') >= ?
                      AND length(stock_id) = 4
                      AND stock_id GLOB '[0-9][0-9][0-9][0-9]'
                    """,
                    (oldest,),
                ).fetchall()
            for d, sid in rows:
                ds = str(d)
                if ds in by_date:
                    by_date[ds].add(str(sid))
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()

        latest_ids = by_date.get(latest) or set()
        if not latest_ids:
            return []
        holes = []
        seen_before = set()
        for ds in dates:
            today_ids = by_date.get(ds) or set()
            if ds != latest:
                missing = (latest_ids & seen_before) - today_ids
                if missing:
                    holes.append(ds)
            seen_before |= today_ids
        return holes

    def refill_coverage_holes(self, lookback: int = 25, sleep_s: float = 0.4) -> list:
        """缺列交易日整日重抓，讓冷門／KY 薄量與無量日補回 20 日表。"""
        holes = self._list_coverage_hole_dates(lookback=lookback)
        holes = sorted(holes)[-8:]
        filled = []
        for ds in holes:
            print(f"🔁 個股缺列 {ds}，整日重抓（冷門／KY 薄量或無量日）")
            got = int(self.update_daily_market_data(ds) or 0)
            if got > 50:
                filled.append(ds)
            time.sleep(max(0.0, float(sleep_s)))
        return filled

    def repair_quote_coverage(self, min_rows: int = 1800, sleep_s: float = 0.4) -> dict:
        """核對開盤日覆蓋：檔數過少的交易日重抓；空白平日試抓（假日會得到 0 並略過）。

        daily_quotes 欄位意義（張＝股/1000）：
        date 開盤日 YYYYMMDD；stock_id 四碼代號；open/high/low/close 當日價；
        volume 成交張數；turnover_k 成交金額千元；pct_change 漲跌％；
        foreign_net/trust_net/dealer_net 外資／投信／自營買賣超（張，正買負賣）。
        決策卡表頭 10/20/60 日高低＝近 N 根「收盤」最高／最低。
        格子「獲利」＝相對最新日往前 60 個日曆日的收盤最低（與表頭 60 根低不同）。
        量單位與法人一律為張。
        """
        conn = self.get_db_connection()
        cur = conn.cursor()
        cur.execute(
            """
            SELECT date, COUNT(*) n,
                   SUM(CASE WHEN market IN ('TW','TSE') THEN 1 ELSE 0 END) tw,
                   SUM(CASE WHEN market IN ('TWO','OTC','ROCO') THEN 1 ELSE 0 END) two
            FROM daily_quotes GROUP BY date ORDER BY date
            """
        )
        rows = cur.fetchall()
        conn.close()
        if not rows:
            return {"thin": [], "filled": [], "holiday_or_empty": [], "still_thin": []}
        thin = []
        for d, n, tw, two in rows:
            if int(n or 0) < int(min_rows) or (int(tw or 0) >= 800 and int(two or 0) < 600) or (
                int(two or 0) >= 600 and int(tw or 0) < 800
            ):
                thin.append(str(d))
        have = {str(d) for d, *_rest in rows}
        start = datetime.strptime(str(rows[0][0]), "%Y%m%d")
        end = datetime.strptime(str(rows[-1][0]), "%Y%m%d")
        gaps = []
        d = start
        while d <= end:
            ds = d.strftime("%Y%m%d")
            if d.weekday() < 5 and ds not in have:
                gaps.append(ds)
            d += timedelta(days=1)
        filled, empty = [], []
        for ds in thin + gaps:
            n = int(self.update_daily_market_data(ds) or 0)
            if n > 50:
                filled.append(ds)
            elif ds in gaps:
                empty.append(ds)
            time.sleep(sleep_s)
        conn = self.get_db_connection()
        still = conn.execute(
            """
            SELECT date, COUNT(*) n,
                   SUM(CASE WHEN market IN ('TW','TSE') THEN 1 ELSE 0 END) tw,
                   SUM(CASE WHEN market IN ('TWO','OTC','ROCO') THEN 1 ELSE 0 END) two
            FROM daily_quotes GROUP BY date
            HAVING n < ? OR (tw >= 800 AND two < 600) OR (two >= 600 AND tw < 800)
            ORDER BY date
            """,
            (int(min_rows),),
        ).fetchall()
        conn.close()
        return {
            "thin_before": thin,
            "weekday_gaps_tried": gaps,
            "filled": filled,
            "holiday_or_empty": empty,
            "still_thin": [(str(a), int(b), int(c or 0), int(d or 0)) for a, b, c, d in still],
        }


# ==============================================================================
# 單元測試與沙盒驗收入口 (Sandbox Test Suite)
# ==============================================================================
if __name__ == "__main__":
    print("=" * 70)
    print("🧪 啟動 data_fetcher.py 沙盒全功能驗證測試")
    print("=" * 70)

    # 1. 實例化 Fetcher
    fetcher = DataFetcher(db_path="waynebot_history.db")

    # 2. 測試第一層智慧漏斗（暴風眼 150 檔候選池）
    print("\n🔍 【測試 1】暴風眼 150 檔候選池初篩：")
    storm_pool = fetcher.get_storm_eye_candidates(lookback_days=20, min_avg_volume=1000, min_avg_turnover_k=30000.0, pool_limit=150)
    print(f"  • 篩選出暴風眼高動能標的 : {len(storm_pool)} 檔")
    print(f"  • 候選池前 10 檔抽樣    : {storm_pool[:10]}")
    assert len(storm_pool) > 0, "❌ 暴風眼候選池為空！"

    # 3. 測試盤中 MIS 毫秒報價
    print("\n⚡ 【測試 2】MIS 毫秒即時報價測試 (抽樣 5 檔)：")
    test_sids = ["2330", "0050", "00631L", "6415", "5274"]
    rt_quotes = fetcher.get_realtime_quotes(test_sids)
    for sid, q in rt_quotes.items():
        print(f"  • [{sid}] {q['stock_name']:<8} | 現價: {q['current_price']:>7.1f} | 漲跌幅: {q['pct_change']:>+6.2f}% | 成交量: {q['volume']:>6} 張")
    assert len(rt_quotes) > 0, "❌ 即時報價抓取失敗！"

    # 4. 測試歷史與盤中實時動態無縫拼接
    print("\n🔗 【測試 3】歷史 K 線與盤中動態無縫拼接測試 (以 2330 台積電為例)：")
    df_combined = fetcher.get_combined_history("2330", days=10, include_today_realtime=True)
    print(df_combined[["date", "stock_id", "stock_name", "close", "volume", "pct_change"]].to_string(index=False))
    assert not df_combined.empty, "❌ 歷史與即時拼接失敗！"

    print("\n" + "=" * 70)
    print("🎉 data_fetcher.py 沙盒測試全部通過！可安心替換至根目錄。")
    print("=" * 70)


TaiwanMarketFetcher = DataFetcher
